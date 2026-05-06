"""Writable-location resolution. Centralises every path decision so the engine
and GUI work the same in `uv run` dev mode and inside a frozen PyInstaller exe.
"""
import os
import sys
from pathlib import Path

APP_NAME = "osu-beatmap-pack-downloader"


def app_data_dir() -> Path:
    """Per-user writable dir. %APPDATA%\\osu-beatmap-pack-downloader on Windows."""
    base = os.environ.get("APPDATA")
    if base:
        root = Path(base)
    else:
        root = Path.home() / "AppData" / "Roaming"
    d = root / APP_NAME
    d.mkdir(parents=True, exist_ok=True)
    return d


def default_download_dir() -> Path:
    return Path.home() / "Downloads" / "osu_packs"


def config_path() -> Path:
    return app_data_dir() / "config.json"


def log_path() -> Path:
    return app_data_dir() / "osu_downloader.log"


def is_frozen() -> bool:
    return getattr(sys, "frozen", False)


def bundled_asset(rel: str) -> Path:
    """Resolve a bundled asset path. Works in dev (repo root) and frozen (_MEIPASS)."""
    if is_frozen():
        base = Path(sys._MEIPASS)
    else:
        base = Path(__file__).resolve().parent.parent.parent
    return base / rel
