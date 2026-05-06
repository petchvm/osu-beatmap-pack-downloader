"""Download engine. Threaded, queue-driven, listener-based — no console I/O.

Owns DownloadManager (the engine) and ConfigManager (JSON state). Logging is
configured by the caller (app.py); this module only grabs a logger instance.
"""
from __future__ import annotations

import concurrent.futures
import copy
import json
import os
import queue
import random
import threading
import time
from pathlib import Path

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from . import paths
from .listener import DownloadListener, NullListener

DEFAULT_CHUNK_SIZE = 8192
DEFAULT_TIMEOUT = 30
DEFAULT_THREADS = 3

import logging
logger = logging.getLogger("osu_downloader")


class _Cancelled(Exception):
    """Raised inside a download when the user requested cancel."""


class DownloadManager:
    """Manages the download queue and workers."""

    def __init__(
        self,
        download_dir,
        max_threads: int = DEFAULT_THREADS,
        chunk_size: int = DEFAULT_CHUNK_SIZE,
        delay: bool = True,
        resume: bool = True,
        bandwidth_limit: float | None = None,
        listener: DownloadListener | None = None,
    ):
        self.download_dir = str(download_dir)
        self.max_threads = max_threads
        self.chunk_size = chunk_size
        self.delay = delay
        self.allow_resume = resume
        self.bandwidth_limit = bandwidth_limit
        self.listener = listener or NullListener()

        os.makedirs(self.download_dir, exist_ok=True)

        self.queue: queue.Queue[int] = queue.Queue()
        self.results: dict[int, dict] = {}
        self.downloads_in_progress: dict[int, bool] = {}
        self.lock = threading.Lock()

        self.total_packs = 0
        self.completed_packs = 0
        self.failed_packs = 0
        self.cancelled_packs = 0
        self.progress_lock = threading.Lock()

        self.pack_status: dict[int, dict] = {}

        self.cancel_event = threading.Event()
        # Per-pack pause events. set() = running, clear() = paused.
        self.pause_events: dict[int, threading.Event] = {}

    # --- public API used by the GUI ---------------------------------------

    def add_pack(self, pack_number: int) -> None:
        with self.lock:
            self.queue.put(pack_number)
            self.total_packs += 1
            self.pack_status[pack_number] = {
                "status": "queued",
                "attempts": 0,
                "url": None,
                "file_path": None,
                "size": 0,
                "downloaded": 0,
                "speed": 0,
            }
            evt = threading.Event()
            evt.set()  # not paused
            self.pause_events[pack_number] = evt
        self.listener.on_pack_queued(pack_number)

    def cancel(self) -> None:
        """Stop everything ASAP. Workers will exit between packs and chunks."""
        self.cancel_event.set()
        # Wake any paused workers so they can see the cancel flag and exit.
        for evt in self.pause_events.values():
            evt.set()

    def pause(self, pack_num: int) -> None:
        evt = self.pause_events.get(pack_num)
        if evt is not None:
            evt.clear()
            with self.lock:
                if pack_num in self.pack_status:
                    self.pack_status[pack_num]["status"] = "paused"
                    self.pack_status[pack_num]["speed"] = 0

    def resume(self, pack_num: int) -> None:
        evt = self.pause_events.get(pack_num)
        if evt is not None:
            evt.set()
            with self.lock:
                if pack_num in self.pack_status:
                    if self.pack_status[pack_num]["status"] == "paused":
                        self.pack_status[pack_num]["status"] = "downloading"

    def is_paused(self, pack_num: int) -> bool:
        evt = self.pause_events.get(pack_num)
        return evt is not None and not evt.is_set()

    def get_progress_snapshot(self) -> dict:
        with self.progress_lock, self.lock:
            return {
                "total": self.total_packs,
                "completed": self.completed_packs,
                "failed": self.failed_packs,
                "cancelled": self.cancelled_packs,
                "pack_status": copy.deepcopy(self.pack_status),
            }

    def start_downloads(self) -> dict:
        logger.info(
            f"Starting {self.max_threads} download threads for {self.total_packs} packs"
        )
        with concurrent.futures.ThreadPoolExecutor(
            max_workers=self.max_threads
        ) as executor:
            futures = [
                executor.submit(self._download_worker)
                for _ in range(min(self.max_threads, self.total_packs))
            ]
            concurrent.futures.wait(futures)

        self.listener.on_all_complete(self.results)
        return self.results

    # --- internals --------------------------------------------------------

    def _download_worker(self) -> None:
        session = self._create_optimized_session()

        while not self.cancel_event.is_set():
            try:
                pack_number = self.queue.get(block=False)
            except queue.Empty:
                return

            with self.lock:
                self.pack_status[pack_number]["status"] = "downloading"
                self.downloads_in_progress[pack_number] = True

            error: str | None = None
            cancelled = False
            try:
                success, url, file_path = self._download_pack(pack_number, session)
            except _Cancelled:
                success, url, file_path = False, None, None
                cancelled = True
            except Exception as e:
                logger.error(f"Worker error on pack #{pack_number}: {e}")
                success, url, file_path = False, None, None
                error = str(e)

            with self.lock:
                self.results[pack_number] = {
                    "success": success,
                    "url": url,
                    "file_path": file_path,
                    "cancelled": cancelled,
                }
                with self.progress_lock:
                    if cancelled:
                        self.cancelled_packs += 1
                        self.pack_status[pack_number]["status"] = "cancelled"
                    elif success:
                        self.completed_packs += 1
                        self.pack_status[pack_number]["status"] = "completed"
                    else:
                        self.failed_packs += 1
                        self.pack_status[pack_number]["status"] = "failed"
                    self.downloads_in_progress.pop(pack_number, None)

            if cancelled:
                self.listener.on_pack_cancelled(pack_number)
            else:
                self.listener.on_pack_complete(
                    pack_number, success, file_path, error
                )

            if self.delay and success and not self.cancel_event.is_set():
                # Interruptible delay: cancel_event.wait returns True if set.
                self.cancel_event.wait(timeout=random.uniform(0.5, 1.5))

    def _download_pack(self, pack_number: int, session: requests.Session):
        possible_urls = self._get_download_urls(pack_number)

        for url in possible_urls:
            filename = self._get_filename_from_url(url, pack_number)
            filepath = os.path.join(self.download_dir, filename)
            if os.path.exists(filepath):
                logger.info(f"Pack #{pack_number} already exists as {filename}. Skipping.")
                self.listener.on_pack_skipped(pack_number, "already exists")
                return True, url, filepath

        for url in possible_urls:
            if self.cancel_event.is_set():
                raise _Cancelled()

            filename = self._get_filename_from_url(url, pack_number)
            filepath = os.path.join(self.download_dir, filename)
            temp_filepath = f"{filepath}.part"

            with self.lock:
                self.pack_status[pack_number]["file_path"] = filepath
                self.pack_status[pack_number]["url"] = url

            resume_size = 0
            if self.allow_resume and os.path.exists(temp_filepath):
                resume_size = os.path.getsize(temp_filepath)
                logger.info(
                    f"Resuming download of pack #{pack_number} from {resume_size} bytes"
                )

            try:
                logger.info(f"Trying URL: {url}")

                headers: dict[str, str] = {}
                if resume_size > 0:
                    headers["Range"] = f"bytes={resume_size}-"

                head_response = session.head(url, allow_redirects=True)

                if head_response.status_code == 404:
                    logger.info(f"URL not found: {url}")
                    continue

                if head_response.status_code not in (200, 206):
                    logger.warning(
                        f"Failed to access URL. HTTP Status: {head_response.status_code}"
                    )
                    continue

                total_size = int(head_response.headers.get("content-length", 0))
                if resume_size > 0 and head_response.status_code == 200:
                    # Server doesn't honour Range — restart from scratch.
                    resume_size = 0
                    if os.path.exists(temp_filepath):
                        os.remove(temp_filepath)
                    headers.pop("Range", None)

                full_size = total_size + resume_size
                with self.lock:
                    self.pack_status[pack_number]["size"] = full_size
                    self.pack_status[pack_number]["downloaded"] = resume_size

                self.listener.on_pack_start(pack_number, url, full_size)

                response = session.get(url, stream=True, headers=headers)
                file_mode = "ab" if resume_size > 0 else "wb"

                with open(temp_filepath, file_mode) as file:
                    start_time = time.time()
                    downloaded = resume_size
                    last_update_time = start_time
                    bytes_since_last_update = 0
                    pause_evt = self.pause_events[pack_number]

                    for chunk in response.iter_content(chunk_size=self.chunk_size):
                        if self.cancel_event.is_set():
                            raise _Cancelled()
                        # Block here while paused. Cancel sets the event so we wake.
                        if not pause_evt.is_set():
                            with self.lock:
                                self.pack_status[pack_number]["speed"] = 0
                                self.pack_status[pack_number]["status"] = "paused"
                            pause_evt.wait()
                            if self.cancel_event.is_set():
                                raise _Cancelled()
                            with self.lock:
                                self.pack_status[pack_number]["status"] = "downloading"
                            # Reset speed-window after a pause so the next sample
                            # doesn't include the paused interval.
                            start_time = time.time()
                            last_update_time = start_time
                            bytes_since_last_update = 0

                        if not chunk:
                            continue

                        file.write(chunk)
                        downloaded += len(chunk)
                        bytes_since_last_update += len(chunk)

                        current_time = time.time()
                        if current_time - last_update_time >= 1.0:
                            elapsed = current_time - last_update_time
                            speed = bytes_since_last_update / elapsed / (1024 * 1024)
                            with self.lock:
                                self.pack_status[pack_number]["downloaded"] = downloaded
                                self.pack_status[pack_number]["speed"] = speed
                            self.listener.on_pack_progress(
                                pack_number, downloaded, full_size, speed
                            )
                            bytes_since_last_update = 0
                            last_update_time = current_time

                        if self.bandwidth_limit:
                            ideal_time = len(chunk) / (
                                self.bandwidth_limit * 1024 * 1024
                            )
                            actual_time = time.time() - start_time
                            if ideal_time > actual_time:
                                # Sleep in small slices so cancel/pause stay responsive.
                                remaining = ideal_time - actual_time
                                self.cancel_event.wait(timeout=remaining)
                                if self.cancel_event.is_set():
                                    raise _Cancelled()

                with self.lock:
                    self.pack_status[pack_number]["downloaded"] = full_size
                self.listener.on_pack_progress(pack_number, full_size, full_size, 0.0)

                os.rename(temp_filepath, filepath)
                logger.info(f"Successfully downloaded Pack #{pack_number}")
                return True, url, filepath

            except _Cancelled:
                raise
            except Exception as e:
                logger.error(
                    f"Error downloading {url} for pack #{pack_number}: {e}"
                )

        logger.error(
            f"Failed to download Pack #{pack_number} after trying all URL patterns."
        )
        return False, None, None

    def _create_optimized_session(self) -> requests.Session:
        session = requests.Session()
        retry_strategy = Retry(
            total=3,
            backoff_factor=1,
            status_forcelist=[429, 500, 502, 503, 504],
        )
        adapter = HTTPAdapter(max_retries=retry_strategy)
        session.mount("http://", adapter)
        session.mount("https://", adapter)
        session.timeout = DEFAULT_TIMEOUT
        session.headers.update({
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.5",
            "Connection": "keep-alive",
            "Upgrade-Insecure-Requests": "1",
            "Cache-Control": "max-age=0",
        })
        return session

    def _get_download_urls(self, pack_number: int) -> list[str]:
        return [
            f"https://packs.ppy.sh/S{pack_number}%20-%20osu%21%20Beatmap%20Pack%20%23{pack_number}.zip",
            f"https://packs.ppy.sh/S{pack_number}%20-%20Beatmap%20Pack%20%23{pack_number}.zip",
            f"https://packs.ppy.sh/S{pack_number}%20-%20Beatmap%20Pack%20%23{pack_number}.7z",
        ]

    def _get_filename_from_url(self, url: str, pack_number: int) -> str:
        if url.endswith(".7z"):
            return f"Beatmap Pack #{pack_number}.7z"
        elif "osu%21" in url:
            return f"osu! Beatmap Pack #{pack_number}.zip"
        else:
            return f"Beatmap Pack #{pack_number}.zip"


_DEFAULT_GUI = {
    "window_geometry": "1100x700+200+100",
    "last_range_start": 1,
    "last_range_end": 100,
    "minimize_to_tray": True,
    "log_panel_visible": True,
}


class ConfigManager:
    """JSON-backed persistent state. Stored at %APPDATA%\\osu-beatmap-pack-downloader\\config.json."""

    def __init__(self, config_file: str | Path | None = None):
        self.config_file = Path(config_file) if config_file else paths.config_path()
        self.config = self._load_config()

    def _load_config(self) -> dict:
        if self.config_file.exists():
            try:
                with open(self.config_file, "r", encoding="utf-8") as f:
                    cfg = json.load(f)
            except Exception as e:
                logger.warning(f"Failed to load config file: {e}")
                cfg = {}
        else:
            cfg = {}

        # Fill in any missing defaults so callers can read keys without KeyError.
        cfg.setdefault("download_dir", str(paths.default_download_dir()))
        cfg.setdefault("threads", DEFAULT_THREADS)
        cfg.setdefault("chunk_size", DEFAULT_CHUNK_SIZE)
        cfg.setdefault("delay", True)
        cfg.setdefault("resume", True)
        cfg.setdefault("bandwidth_limit", None)
        cfg.setdefault("completed_packs", [])
        cfg.setdefault("failed_packs", [])
        gui = cfg.setdefault("gui", {})
        for k, v in _DEFAULT_GUI.items():
            gui.setdefault(k, v)
        return cfg

    def exists_on_disk(self) -> bool:
        return self.config_file.exists()

    def save_config(self) -> None:
        try:
            self.config_file.parent.mkdir(parents=True, exist_ok=True)
            with open(self.config_file, "w", encoding="utf-8") as f:
                json.dump(self.config, f, indent=2)
            logger.info(f"Configuration saved to {self.config_file}")
        except Exception as e:
            logger.error(f"Failed to save config file: {e}")

    def update_downloaded_packs(self, results: dict) -> None:
        for pack_num, result in results.items():
            if result.get("cancelled"):
                continue
            if result["success"]:
                if pack_num not in self.config["completed_packs"]:
                    self.config["completed_packs"].append(pack_num)
            else:
                if pack_num not in self.config["failed_packs"]:
                    self.config["failed_packs"].append(pack_num)
        self.config["completed_packs"].sort()
        self.config["failed_packs"].sort()
        self.save_config()

    def get_gui(self, key: str, default=None):
        return self.config.get("gui", {}).get(key, default)

    def set_gui(self, key: str, value) -> None:
        self.config.setdefault("gui", {})[key] = value
