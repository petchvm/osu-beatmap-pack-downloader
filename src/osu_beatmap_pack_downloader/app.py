"""Tkinter GUI for the osu! beatmap pack downloader.

Threading model:
- DownloadManager runs on a background thread; its workers are spawned by it.
- TkListener (on those threads) and TkLogHandler push events into self.events,
  a queue.Queue owned by the main GUI thread.
- The GUI thread drains the queue every 100ms via root.after() and applies
  every widget change there. No widget is ever touched off-thread.
"""
from __future__ import annotations

import logging
import os
import queue
import re
import subprocess
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, scrolledtext, ttk
from typing import Optional

from . import __version__, paths
from .core import (
    DEFAULT_CHUNK_SIZE,
    DEFAULT_THREADS,
    ConfigManager,
    DownloadManager,
)
from .listener import DownloadListener

logger = logging.getLogger("osu_downloader")

# Status icons rendered in the Action column of the Treeview.
ICON_PAUSE = "⏸"
ICON_RESUME = "▶"
ICON_DONE = "✓"
ICON_FAIL = "✗"
ICON_QUEUED = "·"


# --- Listener / log handler -------------------------------------------------


class TkListener(DownloadListener):
    """Marshals DownloadManager callbacks onto the GUI thread via a queue."""

    def __init__(self, events: queue.Queue):
        self.events = events

    def _put(self, kind: str, **payload):
        self.events.put((kind, payload))

    def on_pack_queued(self, pack_num):
        self._put("queued", pack_num=pack_num)

    def on_pack_start(self, pack_num, url, total_size):
        self._put("start", pack_num=pack_num, url=url, total=total_size)

    def on_pack_progress(self, pack_num, downloaded, total, speed_mbps):
        self._put("progress", pack_num=pack_num, downloaded=downloaded,
                  total=total, speed=speed_mbps)

    def on_pack_complete(self, pack_num, success, file_path, error=None):
        self._put("complete", pack_num=pack_num, success=success,
                  file_path=file_path, error=error)

    def on_pack_skipped(self, pack_num, reason):
        self._put("skipped", pack_num=pack_num, reason=reason)

    def on_pack_cancelled(self, pack_num):
        self._put("cancelled", pack_num=pack_num)

    def on_all_complete(self, results):
        self._put("all_complete", results=results)


class TkLogHandler(logging.Handler):
    """Routes log records into the same GUI event queue."""

    def __init__(self, events: queue.Queue):
        super().__init__()
        self.events = events

    def emit(self, record):
        try:
            msg = self.format(record)
            self.events.put(("log", {"level": record.levelname, "message": msg}))
        except Exception:
            self.handleError(record)


# --- Helpers ----------------------------------------------------------------


def _human_bytes(n: int) -> str:
    if n <= 0:
        return "—"
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.1f} {unit}" if unit != "B" else f"{int(n)} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


def _parse_pack_spec(text: str) -> list[int]:
    """Parse '1,5,9-12' into [1,5,9,10,11,12]. Returns [] for empty/invalid."""
    out: list[int] = []
    if not text.strip():
        return out
    for chunk in text.split(","):
        chunk = chunk.strip()
        if not chunk:
            continue
        if "-" in chunk:
            lo, hi = chunk.split("-", 1)
            out.extend(range(int(lo), int(hi) + 1))
        else:
            out.append(int(chunk))
    return out


def _open_folder(path: str) -> None:
    p = Path(path)
    p.mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32":
        os.startfile(str(p))  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.run(["open", str(p)], check=False)
    else:
        subprocess.run(["xdg-open", str(p)], check=False)


def _load_icon_image():
    """Return a PIL.Image of the bundled icon, or None if unavailable."""
    try:
        from PIL import Image
    except ImportError:
        return None
    icon_file = paths.bundled_asset("assets/icon.ico")
    if not icon_file.exists():
        return None
    try:
        return Image.open(str(icon_file))
    except Exception:
        return None


# --- First-run dialog -------------------------------------------------------


class FirstRunDialog(tk.Toplevel):
    """Asks the user to confirm the download directory before anything writes."""

    def __init__(self, parent, default_dir: str):
        super().__init__(parent)
        self.title("Welcome — osu! Beatmap Pack Downloader")
        self.resizable(False, False)
        # Only mark transient if parent is currently visible. Tk hides transient
        # children whenever their master is withdrawn — and on first run the
        # main window is withdrawn while we wait on this dialog.
        if parent.winfo_viewable():
            self.transient(parent)
        self.grab_set()
        # Force the dialog to the foreground; on some setups (multi-monitor,
        # focused background window) it can otherwise spawn invisible.
        self.attributes("-topmost", True)
        self.after(150, lambda: self.attributes("-topmost", False))
        self.result: Optional[str] = None

        body = ttk.Frame(self, padding=16)
        body.pack(fill="both", expand=True)

        ttk.Label(
            body,
            text="Where should beatmap packs be saved?",
            font=("Segoe UI", 11, "bold"),
        ).pack(anchor="w", pady=(0, 4))
        ttk.Label(
            body,
            text="You can change this later in Settings.",
            foreground="#666",
        ).pack(anchor="w", pady=(0, 12))

        row = ttk.Frame(body)
        row.pack(fill="x")
        self.var = tk.StringVar(value=default_dir)
        entry = ttk.Entry(row, textvariable=self.var, width=50)
        entry.pack(side="left", fill="x", expand=True)
        ttk.Button(row, text="Browse…", command=self._browse).pack(side="left", padx=(6, 0))

        btns = ttk.Frame(body)
        btns.pack(fill="x", pady=(16, 0))
        ttk.Button(btns, text="Continue", command=self._ok).pack(side="right")

        self.bind("<Return>", lambda _e: self._ok())
        self.bind("<Escape>", lambda _e: self._ok())

        # Centre on screen — there's no visible parent to centre on yet.
        self.update_idletasks()
        w, h = self.winfo_width(), self.winfo_height()
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        self.geometry(f"+{(sw - w) // 2}+{(sh - h) // 2}")
        self.lift()
        self.focus_force()
        entry.focus_set()

    def _browse(self):
        d = filedialog.askdirectory(initialdir=self.var.get(), parent=self)
        if d:
            self.var.set(d)

    def _ok(self):
        self.result = self.var.get().strip() or self.var.get()
        self.destroy()


# --- Settings dialog --------------------------------------------------------


class SettingsDialog(tk.Toplevel):
    def __init__(self, parent, config: ConfigManager):
        super().__init__(parent)
        self.title("Settings")
        self.resizable(False, False)
        self.transient(parent)
        self.grab_set()
        self.config_mgr = config
        self.changed = False

        body = ttk.Frame(self, padding=16)
        body.pack(fill="both", expand=True)
        body.columnconfigure(1, weight=1)

        # Download dir
        ttk.Label(body, text="Download folder").grid(row=0, column=0, sticky="w", pady=4)
        self.dir_var = tk.StringVar(value=config.config["download_dir"])
        dir_row = ttk.Frame(body)
        dir_row.grid(row=0, column=1, sticky="ew", pady=4)
        ttk.Entry(dir_row, textvariable=self.dir_var, width=40).pack(side="left", fill="x", expand=True)
        ttk.Button(dir_row, text="Browse…", command=self._browse).pack(side="left", padx=(6, 0))

        # Threads
        ttk.Label(body, text="Concurrent downloads").grid(row=1, column=0, sticky="w", pady=4)
        self.threads_var = tk.IntVar(value=int(config.config["threads"]))
        ttk.Spinbox(body, from_=1, to=10, textvariable=self.threads_var, width=8).grid(row=1, column=1, sticky="w", pady=4)

        # Chunk size
        ttk.Label(body, text="Chunk size (bytes)").grid(row=2, column=0, sticky="w", pady=4)
        self.chunk_var = tk.IntVar(value=int(config.config["chunk_size"]))
        ttk.Combobox(
            body, textvariable=self.chunk_var, width=10,
            values=[4096, 8192, 16384, 32768, 65536],
        ).grid(row=2, column=1, sticky="w", pady=4)

        # Bandwidth limit
        ttk.Label(body, text="Bandwidth limit (MB/s)").grid(row=3, column=0, sticky="w", pady=4)
        bl = config.config.get("bandwidth_limit")
        self.bw_var = tk.StringVar(value="" if bl is None else str(bl))
        ttk.Entry(body, textvariable=self.bw_var, width=10).grid(row=3, column=1, sticky="w", pady=4)
        ttk.Label(body, text="(blank = unlimited)", foreground="#666").grid(row=3, column=1, sticky="e", pady=4)

        # Delay / resume / tray
        self.delay_var = tk.BooleanVar(value=bool(config.config["delay"]))
        ttk.Checkbutton(body, text="Random delay between downloads (recommended)", variable=self.delay_var).grid(row=4, column=0, columnspan=2, sticky="w", pady=2)
        self.resume_var = tk.BooleanVar(value=bool(config.config["resume"]))
        ttk.Checkbutton(body, text="Resume partial downloads", variable=self.resume_var).grid(row=5, column=0, columnspan=2, sticky="w", pady=2)
        self.tray_var = tk.BooleanVar(value=bool(config.get_gui("minimize_to_tray", True)))
        ttk.Checkbutton(body, text="Minimize to system tray on close", variable=self.tray_var).grid(row=6, column=0, columnspan=2, sticky="w", pady=2)

        btns = ttk.Frame(body)
        btns.grid(row=7, column=0, columnspan=2, sticky="e", pady=(16, 0))
        ttk.Button(btns, text="Cancel", command=self.destroy).pack(side="right", padx=(6, 0))
        ttk.Button(btns, text="Save", command=self._save).pack(side="right")

    def _browse(self):
        d = filedialog.askdirectory(initialdir=self.dir_var.get() or str(Path.home()), parent=self)
        if d:
            self.dir_var.set(d)

    def _save(self):
        cfg = self.config_mgr.config
        cfg["download_dir"] = self.dir_var.get().strip() or cfg["download_dir"]
        cfg["threads"] = max(1, min(10, int(self.threads_var.get())))
        cfg["chunk_size"] = int(self.chunk_var.get())
        bw = self.bw_var.get().strip()
        try:
            cfg["bandwidth_limit"] = float(bw) if bw else None
        except ValueError:
            messagebox.showerror("Invalid value", "Bandwidth limit must be a number.", parent=self)
            return
        cfg["delay"] = bool(self.delay_var.get())
        cfg["resume"] = bool(self.resume_var.get())
        self.config_mgr.set_gui("minimize_to_tray", bool(self.tray_var.get()))
        self.config_mgr.save_config()
        self.changed = True
        self.destroy()


# --- Main window ------------------------------------------------------------


COLUMNS = ("pack", "status", "progress", "speed", "size", "action")


class App:
    def __init__(self, root: tk.Tk, config: ConfigManager):
        self.root = root
        self.config = config
        self.events: queue.Queue = queue.Queue()
        self.manager: Optional[DownloadManager] = None
        self.manager_thread: Optional[threading.Thread] = None
        self.tray_icon = None
        self._dragging_iid: Optional[str] = None

        # Hook log records into the GUI queue.
        gui_handler = TkLogHandler(self.events)
        gui_handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%H:%M:%S"))
        gui_handler.setLevel(logging.INFO)
        logger.addHandler(gui_handler)

        root.title(f"osu! Beatmap Pack Downloader v{__version__}")
        root.geometry(config.get_gui("window_geometry", "1100x700+200+100"))
        root.minsize(800, 500)
        try:
            icon_file = paths.bundled_asset("assets/icon.ico")
            if icon_file.exists() and sys.platform == "win32":
                root.iconbitmap(str(icon_file))
        except Exception:
            pass

        self._build_ui()
        self._refresh_status_bar()

        root.protocol("WM_DELETE_WINDOW", self._on_close)
        root.after(100, self._drain_events)

    # --- UI construction ---

    def _build_ui(self):
        # Toolbar
        toolbar = ttk.Frame(self.root, padding=(8, 6))
        toolbar.pack(fill="x")
        self.btn_start = ttk.Button(toolbar, text="Start", command=self._on_start)
        self.btn_pause_all = ttk.Button(toolbar, text="Pause All", command=self._on_pause_all, state="disabled")
        self.btn_resume_all = ttk.Button(toolbar, text="Resume All", command=self._on_resume_all, state="disabled")
        self.btn_cancel = ttk.Button(toolbar, text="Cancel", command=self._on_cancel, state="disabled")
        for b in (self.btn_start, self.btn_pause_all, self.btn_resume_all, self.btn_cancel):
            b.pack(side="left", padx=(0, 6))
        ttk.Separator(toolbar, orient="vertical").pack(side="left", fill="y", padx=8)
        ttk.Button(toolbar, text="Open Folder", command=self._on_open_folder).pack(side="left", padx=(0, 6))
        ttk.Button(toolbar, text="Settings", command=self._on_settings).pack(side="left")

        # Add-to-queue form
        addbar = ttk.Frame(self.root, padding=(8, 4))
        addbar.pack(fill="x")
        ttk.Label(addbar, text="Range:").pack(side="left")
        self.start_var = tk.StringVar(value=str(self.config.get_gui("last_range_start", 1)))
        self.end_var = tk.StringVar(value=str(self.config.get_gui("last_range_end", 100)))
        ttk.Entry(addbar, textvariable=self.start_var, width=7).pack(side="left", padx=(4, 0))
        ttk.Label(addbar, text="–").pack(side="left", padx=2)
        ttk.Entry(addbar, textvariable=self.end_var, width=7).pack(side="left")
        ttk.Button(addbar, text="Add range", command=self._on_add_range).pack(side="left", padx=(6, 12))
        ttk.Label(addbar, text="Specific:").pack(side="left")
        self.specific_var = tk.StringVar()
        ttk.Entry(addbar, textvariable=self.specific_var, width=24).pack(side="left", padx=(4, 6))
        ttk.Button(addbar, text="Add", command=self._on_add_specific).pack(side="left")
        ttk.Separator(addbar, orient="vertical").pack(side="left", fill="y", padx=8)
        ttk.Button(addbar, text="Retry Failed", command=self._on_retry_failed).pack(side="left")
        ttk.Button(addbar, text="Clear Queued", command=self._on_clear_queued).pack(side="left", padx=(6, 0))

        # Treeview + scrollbar
        tree_frame = ttk.Frame(self.root)
        tree_frame.pack(fill="both", expand=True, padx=8, pady=(4, 0))
        self.tree = ttk.Treeview(
            tree_frame, columns=COLUMNS, show="headings", selectmode="browse",
        )
        self.tree.heading("pack", text="Pack #")
        self.tree.heading("status", text="Status")
        self.tree.heading("progress", text="Progress")
        self.tree.heading("speed", text="Speed")
        self.tree.heading("size", text="Size")
        self.tree.heading("action", text="")
        self.tree.column("pack", width=70, anchor="center", stretch=False)
        self.tree.column("status", width=110, anchor="w", stretch=False)
        self.tree.column("progress", width=380, anchor="w", stretch=True)
        self.tree.column("speed", width=90, anchor="e", stretch=False)
        self.tree.column("size", width=90, anchor="e", stretch=False)
        self.tree.column("action", width=40, anchor="center", stretch=False)
        sb = ttk.Scrollbar(tree_frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")

        self.tree.bind("<Button-1>", self._on_tree_click)
        self.tree.bind("<B1-Motion>", self._on_tree_drag)
        self.tree.bind("<ButtonRelease-1>", self._on_tree_release)

        # Log panel
        self.log_visible = bool(self.config.get_gui("log_panel_visible", True))
        log_outer = ttk.Frame(self.root)
        log_outer.pack(fill="both", padx=8, pady=(6, 0))
        log_header = ttk.Frame(log_outer)
        log_header.pack(fill="x")
        self.log_toggle_btn = ttk.Button(log_header, text="▼ Log", width=8, command=self._toggle_log)
        self.log_toggle_btn.pack(side="left")
        self.log_text = scrolledtext.ScrolledText(log_outer, height=8, state="disabled", wrap="none", font=("Consolas", 9))
        if self.log_visible:
            self.log_text.pack(fill="both", expand=False, pady=(4, 0))
        self._update_log_toggle_label()

        # Status bar
        self.status_var = tk.StringVar()
        ttk.Label(self.root, textvariable=self.status_var, anchor="w", padding=(8, 4), relief="sunken").pack(fill="x", side="bottom")

    # --- Action handlers ---

    def _on_add_range(self):
        try:
            lo = int(self.start_var.get())
            hi = int(self.end_var.get())
        except ValueError:
            messagebox.showerror("Invalid range", "Start and end must be integers.", parent=self.root)
            return
        if lo > hi:
            messagebox.showerror("Invalid range", "Start must be ≤ end.", parent=self.root)
            return
        self.config.set_gui("last_range_start", lo)
        self.config.set_gui("last_range_end", hi)
        self._enqueue_packs(range(lo, hi + 1))

    def _on_add_specific(self):
        try:
            packs = _parse_pack_spec(self.specific_var.get())
        except ValueError:
            messagebox.showerror("Invalid input", "Use commas and ranges, e.g. 1,5,9-12.", parent=self.root)
            return
        if not packs:
            return
        self._enqueue_packs(packs)
        self.specific_var.set("")

    def _on_retry_failed(self):
        failed = list(self.config.config.get("failed_packs", []))
        if not failed:
            messagebox.showinfo("No failed packs", "There are no failed packs to retry.", parent=self.root)
            return
        # Drop them from the failed list so they get a clean retry.
        self.config.config["failed_packs"] = []
        self.config.save_config()
        self._enqueue_packs(failed)

    def _on_clear_queued(self):
        if self.manager is not None:
            messagebox.showinfo("Downloads in progress", "Cancel the current run before clearing.", parent=self.root)
            return
        for iid in list(self.tree.get_children("")):
            self.tree.delete(iid)
        self._refresh_status_bar()

    def _enqueue_packs(self, packs):
        if self.manager is not None:
            messagebox.showinfo(
                "Already running",
                "Cancel the current run before adding more packs.",
                parent=self.root,
            )
            return
        completed = set(self.config.config.get("completed_packs", []))
        existing = {int(iid) for iid in self.tree.get_children("")}
        added = 0
        for p in packs:
            if p in completed or p in existing:
                continue
            self.tree.insert(
                "", "end", iid=str(p),
                values=(p, "Queued", "", "", "", ICON_QUEUED),
            )
            existing.add(p)
            added += 1
        self._refresh_status_bar()
        if added == 0:
            messagebox.showinfo(
                "Nothing added",
                "Those packs are already queued or marked completed.",
                parent=self.root,
            )

    def _on_start(self):
        if self.manager is not None:
            return
        queued = [int(iid) for iid in self.tree.get_children("")
                  if self.tree.set(iid, "status") == "Queued"]
        if not queued:
            messagebox.showinfo("Empty queue", "Add some packs first.", parent=self.root)
            return

        cfg = self.config.config
        self.manager = DownloadManager(
            download_dir=cfg["download_dir"],
            max_threads=int(cfg["threads"]),
            chunk_size=int(cfg["chunk_size"]),
            delay=bool(cfg["delay"]),
            resume=bool(cfg["resume"]),
            bandwidth_limit=cfg.get("bandwidth_limit"),
            listener=TkListener(self.events),
        )
        # Honour the user's drag-reordered queue order.
        for p in queued:
            self.manager.add_pack(p)

        self.btn_start.configure(state="disabled")
        self.btn_pause_all.configure(state="normal")
        self.btn_resume_all.configure(state="normal")
        self.btn_cancel.configure(state="normal")

        self.manager_thread = threading.Thread(
            target=self._run_manager, daemon=True, name="DownloadManagerThread",
        )
        self.manager_thread.start()

    def _run_manager(self):
        try:
            self.manager.start_downloads()  # type: ignore[union-attr]
        except Exception as e:
            logger.exception(f"Download manager crashed: {e}")
            self.events.put(("manager_done", {}))
        else:
            self.events.put(("manager_done", {}))

    def _on_pause_all(self):
        if self.manager is None:
            return
        for iid in self.tree.get_children(""):
            status = self.tree.set(iid, "status")
            if status in ("Downloading", "Starting"):
                self.manager.pause(int(iid))

    def _on_resume_all(self):
        if self.manager is None:
            return
        for iid in self.tree.get_children(""):
            if self.tree.set(iid, "status") == "Paused":
                self.manager.resume(int(iid))

    def _on_cancel(self):
        if self.manager is None:
            return
        if not messagebox.askyesno("Cancel?", "Stop all downloads? Partial files will be kept for resume.", parent=self.root):
            return
        self.manager.cancel()

    def _on_open_folder(self):
        _open_folder(self.config.config["download_dir"])

    def _on_settings(self):
        dlg = SettingsDialog(self.root, self.config)
        self.root.wait_window(dlg)
        if dlg.changed:
            self._refresh_status_bar()

    def _toggle_log(self):
        self.log_visible = not self.log_visible
        if self.log_visible:
            self.log_text.pack(fill="both", expand=False, pady=(4, 0))
        else:
            self.log_text.pack_forget()
        self.config.set_gui("log_panel_visible", self.log_visible)
        self._update_log_toggle_label()

    def _update_log_toggle_label(self):
        self.log_toggle_btn.configure(text=("▼ Log" if self.log_visible else "▶ Log"))

    # --- Treeview interaction ---

    def _on_tree_click(self, event):
        region = self.tree.identify("region", event.x, event.y)
        if region != "cell":
            self._dragging_iid = None
            return
        col = self.tree.identify_column(event.x)
        iid = self.tree.identify_row(event.y)
        if not iid:
            return
        # Click on the Action column toggles pause/resume.
        if col == f"#{COLUMNS.index('action') + 1}":
            self._toggle_pack_pause(iid)
            return "break"
        # Otherwise, prepare for a possible drag (only if pack is queued and idle).
        if self.manager is None and self.tree.set(iid, "status") == "Queued":
            self._dragging_iid = iid

    def _on_tree_drag(self, event):
        if not self._dragging_iid:
            return
        target = self.tree.identify_row(event.y)
        if not target or target == self._dragging_iid:
            return
        if self.tree.set(target, "status") != "Queued":
            return
        idx = self.tree.index(target)
        self.tree.move(self._dragging_iid, "", idx)

    def _on_tree_release(self, _event):
        self._dragging_iid = None

    def _toggle_pack_pause(self, iid: str):
        if self.manager is None:
            return
        pack = int(iid)
        status = self.tree.set(iid, "status")
        if status == "Downloading":
            self.manager.pause(pack)
        elif status == "Paused":
            self.manager.resume(pack)

    # --- Event drain (runs on GUI thread) ---

    def _drain_events(self):
        try:
            while True:
                kind, payload = self.events.get_nowait()
                self._handle_event(kind, payload)
        except queue.Empty:
            pass
        self.root.after(100, self._drain_events)

    def _handle_event(self, kind: str, payload: dict):
        if kind == "queued":
            # already inserted by _enqueue_packs
            return
        if kind == "start":
            iid = str(payload["pack_num"])
            if self.tree.exists(iid):
                self.tree.set(iid, "status", "Downloading")
                self.tree.set(iid, "size", _human_bytes(payload["total"]))
                self.tree.set(iid, "action", ICON_PAUSE)
        elif kind == "progress":
            iid = str(payload["pack_num"])
            if not self.tree.exists(iid):
                return
            total = payload["total"] or 1
            pct = (payload["downloaded"] / total) * 100
            bar = self._render_bar(pct)
            self.tree.set(iid, "progress", f"{bar} {pct:5.1f}%")
            self.tree.set(iid, "speed", f"{payload['speed']:.1f} MB/s")
            # Status may drift to Paused when worker enters wait — keep in sync
            # only if currently shown as Downloading (don't clobber a click).
            cur = self.tree.set(iid, "status")
            if cur in ("Starting", "Paused") and self.manager and not self.manager.is_paused(int(iid)):
                self.tree.set(iid, "status", "Downloading")
                self.tree.set(iid, "action", ICON_PAUSE)
        elif kind == "complete":
            iid = str(payload["pack_num"])
            if not self.tree.exists(iid):
                return
            if payload["success"]:
                self.tree.set(iid, "status", "Done")
                self.tree.set(iid, "progress", f"{self._render_bar(100)} 100.0%")
                self.tree.set(iid, "speed", "")
                self.tree.set(iid, "action", ICON_DONE)
            else:
                self.tree.set(iid, "status", "Failed")
                self.tree.set(iid, "speed", "")
                self.tree.set(iid, "action", ICON_FAIL)
            self._refresh_status_bar()
        elif kind == "skipped":
            iid = str(payload["pack_num"])
            if self.tree.exists(iid):
                self.tree.set(iid, "status", "Already saved")
                self.tree.set(iid, "progress", f"{self._render_bar(100)} 100.0%")
                self.tree.set(iid, "action", ICON_DONE)
        elif kind == "cancelled":
            iid = str(payload["pack_num"])
            if self.tree.exists(iid):
                self.tree.set(iid, "status", "Cancelled")
                self.tree.set(iid, "speed", "")
                self.tree.set(iid, "action", "")
        elif kind == "all_complete" or kind == "manager_done":
            results = payload.get("results", {})
            if results and self.manager is not None:
                # Persist to config.
                try:
                    self.config.update_downloaded_packs(results)
                except Exception as e:
                    logger.error(f"Failed to persist results: {e}")
            self.manager = None
            self.btn_start.configure(state="normal")
            self.btn_pause_all.configure(state="disabled")
            self.btn_resume_all.configure(state="disabled")
            self.btn_cancel.configure(state="disabled")
            self._refresh_status_bar()
        elif kind == "log":
            self._append_log(payload["level"], payload["message"])

        # Live status-bar refresh for active downloads.
        if kind in ("progress", "start"):
            self._refresh_status_bar()

    def _render_bar(self, pct: float, width: int = 24) -> str:
        pct = max(0.0, min(100.0, pct))
        filled = int(width * pct / 100)
        return "█" * filled + "░" * (width - filled)

    def _append_log(self, level: str, msg: str):
        self.log_text.configure(state="normal")
        self.log_text.insert("end", f"{msg}\n")
        # Cap log buffer at ~2000 lines.
        line_count = int(self.log_text.index("end-1c").split(".")[0])
        if line_count > 2000:
            self.log_text.delete("1.0", f"{line_count - 2000}.0")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def _refresh_status_bar(self):
        total = len(self.tree.get_children(""))
        done = sum(1 for iid in self.tree.get_children("")
                   if self.tree.set(iid, "status") in ("Done", "Already saved"))
        failed = sum(1 for iid in self.tree.get_children("")
                     if self.tree.set(iid, "status") == "Failed")
        active = 0
        total_speed = 0.0
        if self.manager is not None:
            for iid in self.tree.get_children(""):
                speed_text = self.tree.set(iid, "speed")
                m = re.match(r"([\d.]+)\s*MB/s", speed_text)
                if m:
                    total_speed += float(m.group(1))
                    active += 1

        parts = [
            f"Dir: {self.config.config['download_dir']}",
            f"{self.config.config['threads']} threads",
            f"{done}/{total} done",
        ]
        if failed:
            parts.append(f"{failed} failed")
        if active:
            parts.append(f"Total: {total_speed:.1f} MB/s")
        self.status_var.set("  │  ".join(parts))

    # --- Window close / tray ---

    def _on_close(self):
        if self.config.get_gui("minimize_to_tray", True):
            self._minimize_to_tray()
        else:
            self._quit()

    def _minimize_to_tray(self):
        if self.tray_icon is not None:
            self.root.withdraw()
            return
        try:
            import pystray
        except ImportError:
            self._quit()
            return
        image = _load_icon_image()
        if image is None:
            # No icon → fall back to plain quit. Tray needs an image.
            self._quit()
            return
        menu = pystray.Menu(
            pystray.MenuItem("Show", self._tray_show, default=True),
            pystray.MenuItem("Pause All", self._tray_pause_all),
            pystray.MenuItem("Quit", self._tray_quit),
        )
        self.tray_icon = pystray.Icon("osu-downloader", image, "osu! Beatmap Pack Downloader", menu)
        self.root.withdraw()
        self.tray_icon.run_detached()

    def _tray_show(self, icon=None, item=None):
        self.root.after(0, self._restore_window)

    def _restore_window(self):
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()

    def _tray_pause_all(self, icon=None, item=None):
        self.root.after(0, self._on_pause_all)

    def _tray_quit(self, icon=None, item=None):
        self.root.after(0, self._quit)

    def _quit(self):
        # Persist window state before tearing down.
        try:
            self.config.set_gui("window_geometry", self.root.winfo_geometry())
            self.config.save_config()
        except Exception:
            pass
        if self.manager is not None:
            self.manager.cancel()
        if self.tray_icon is not None:
            try:
                self.tray_icon.stop()
            except Exception:
                pass
            self.tray_icon = None
        self.root.destroy()


# --- Entry point ------------------------------------------------------------


def _setup_logging():
    root_logger = logging.getLogger("osu_downloader")
    root_logger.setLevel(logging.INFO)
    if root_logger.handlers:
        return  # already configured
    fmt = logging.Formatter("%(asctime)s - %(levelname)s - %(message)s")
    fh = logging.FileHandler(paths.log_path(), encoding="utf-8")
    fh.setLevel(logging.DEBUG)
    fh.setFormatter(fmt)
    root_logger.addHandler(fh)


def main() -> int:
    _setup_logging()
    logger.info(f"osu! Beatmap Pack Downloader v{__version__} starting")

    config = ConfigManager()
    first_run = not config.exists_on_disk()

    # Build the root window early so dialogs have a parent.
    root = tk.Tk()
    try:
        # ttk default theme — 'vista' on Windows is the most native-looking.
        style = ttk.Style(root)
        if sys.platform == "win32" and "vista" in style.theme_names():
            style.theme_use("vista")
    except Exception:
        pass

    if first_run:
        root.withdraw()
        dlg = FirstRunDialog(root, str(paths.default_download_dir()))
        root.wait_window(dlg)
        chosen = dlg.result or str(paths.default_download_dir())
        config.config["download_dir"] = chosen
        config.save_config()
        root.deiconify()

    # Make sure the download dir exists so Open Folder works on day one.
    try:
        Path(config.config["download_dir"]).mkdir(parents=True, exist_ok=True)
    except Exception as e:
        logger.warning(f"Could not create download dir {config.config['download_dir']}: {e}")

    App(root, config)
    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
