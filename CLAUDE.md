# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

**osu-beatmap-pack-downloader** is a Tkinter desktop GUI for downloading osu! beatmap packs from packs.ppy.sh. It ships as a single Windows .exe via PyInstaller — end users do not install Python or `uv`. The codebase is GUI-only; there is no CLI argparse layer.

## Entry Point

`src/osu_beatmap_pack_downloader/app.py:main` — the `osu-downloader` script entry point in `pyproject.toml`. Launching it opens the GUI.

```bash
uv run osu-downloader     # dev mode
```

## Architecture

The package has four small modules. Keep responsibilities tight:

| Module | Responsibility |
|---|---|
| `core.py` | `DownloadManager` (threaded download engine) and `ConfigManager` (JSON state). No console I/O, no GUI imports. Pushes events through a `DownloadListener`. |
| `listener.py` | `DownloadListener` ABC + `NullListener` no-op default. Decouples the engine from any specific frontend. |
| `paths.py` | Resolves `%APPDATA%\osu-beatmap-pack-downloader\` for config/log, `~/Downloads/osu_packs\` as default download dir, and `sys._MEIPASS`-aware bundled-asset paths for PyInstaller frozen mode. |
| `app.py` | Tkinter GUI, `TkListener`, `TkLogHandler`, first-run dialog, settings dialog, system tray (pystray). `main()` lives here. |
| `pyinstaller_entry.py` (repo root) | Bootstrap script for the frozen build. PyInstaller treats its entry script as bare `__main__`, so we need this thin wrapper for the relative imports inside `app.py` to resolve. Dev mode (`uv run osu-downloader`) ignores it and uses the `pyproject.toml` script entry directly. |

### `DownloadManager` — `core.py`

Threaded with `concurrent.futures.ThreadPoolExecutor`; each worker pulls pack numbers off `queue.Queue`. Per-worker `requests.Session` with `urllib3.Retry` (3 attempts, exponential backoff for 429/5xx) and connection pooling.

**Listener events** (called from worker threads — implementations must be thread-safe):
- `on_pack_queued/start/progress/complete/skipped/cancelled/all_complete`

**Control events**:
- `cancel()` — sets `cancel_event`; chunk loop and inter-pack sleep both check it.
- `pause(pack_num)` / `resume(pack_num)` — per-pack `threading.Event` (set = running, clear = paused). The chunk loop calls `pause_evt.wait()` before each chunk.
- `is_paused(pack_num)` / `get_progress_snapshot()` — read-only inspection.

### `ConfigManager` — `core.py`

JSON-backed at `paths.config_path()` (= `%APPDATA%\osu-beatmap-pack-downloader\config.json`). The full schema:

```json
{
  "download_dir": "<user-confirmed path>",
  "threads": 3,
  "chunk_size": 8192,
  "delay": true,
  "resume": true,
  "bandwidth_limit": null,
  "completed_packs": [],
  "failed_packs": [],
  "gui": {
    "window_geometry": "1100x700+200+100",
    "last_range_start": 1,
    "last_range_end": 100,
    "minimize_to_tray": true,
    "log_panel_visible": true
  }
}
```

`get_gui(key, default)` / `set_gui(key, value)` are the only API the GUI should use to touch the `gui` block.

### URL pattern detection

`_get_download_urls()` in `core.py` returns three URL patterns per pack; each is tried in order, with HEAD-then-stream-GET. 404 → next pattern. All three fail → pack marked failed.

### Threading model with the GUI

```
GUI thread (Tk mainloop)
  ↑ root.after(100, drain) ─────── queue.Queue ────────┐
                                                        │
DownloadManagerThread (background)                     │
  └── start_downloads()                                │
        └── ThreadPoolExecutor → workers ─── TkListener.on_*  ──┘
                                              TkLogHandler.emit ─┘
```

Worker callbacks never touch widgets. They put `(kind, payload)` tuples into the GUI's `queue.Queue`, which the main thread drains on each `after()` tick and applies to widgets.

### Frozen vs dev path resolution

`paths.bundled_asset(rel)` returns `sys._MEIPASS/rel` when `sys.frozen` is set (inside the .exe), otherwise `<repo_root>/rel`. This is how `assets/icon.ico` is found in both modes.

## Dependencies

Runtime (`pyproject.toml`):
- `requests`, `urllib3` — HTTP
- `pystray`, `pillow` — system tray icon

Dev:
- `pyinstaller` — release builds

Tkinter is stdlib (Python 3.13's bundled tk).

## Common commands

```bash
# Dev setup
uv sync

# Run GUI from source
uv run osu-downloader

# Build the Windows .exe locally
uv run pyinstaller osu-downloader.spec
# → dist/osu-downloader.exe

# Add a runtime dep
uv add <package>

# Add a dev dep
uv add --dev <package>
```

## State Management

| File | Path | Purpose |
|---|---|---|
| `config.json` | `%APPDATA%\osu-beatmap-pack-downloader\` | Persistent settings, completed/failed pack lists, window geometry |
| `osu_downloader.log` | `%APPDATA%\osu-beatmap-pack-downloader\` | Full log history (all levels) |
| Beatmap packs | User-chosen `download_dir` (default `~/Downloads/osu_packs\`) | Final `.zip`/`.7z` files |
| `*.part` | In `download_dir` | Partial downloads, used for resume; never auto-deleted |

The legacy CLI used to write `osu_downloader_config.json` and `osu_downloader.log` next to the working directory — those names are still in `.gitignore` for back-compat but are no longer used.

## Building releases

`osu-downloader.spec` is the PyInstaller config. Key choices:
- Entry is `pyinstaller_entry.py` (NOT `app.py`) — running `app.py` as bare `__main__` breaks relative imports.
- `console=False` — no flashing console window on launch. Flip to `True` temporarily when diagnosing a frozen-build crash; the windowed bootloader swallows tracebacks.
- `onefile=True` — one .exe; users get a single file. Trade-off: ~2s first-launch unpack to a temp dir.
- `upx=False` — UPX-packed .exes trip Defender SmartScreen; not worth the size win for unsigned releases.
- `datas=[('assets/icon.ico', 'assets')]` — bundles the icon into `_MEIPASS/assets/`.
- `hiddenimports=collect_submodules('pystray') + collect_submodules('PIL')` — covers their dynamic imports.

The release workflow `.github/workflows/release.yml` triggers on `v*` tag pushes, runs the spec on `windows-latest`, and attaches `dist/osu-downloader.exe` to a GitHub Release. `workflow_dispatch` is also enabled for manual builds (output goes to artifacts, not a Release).

## Making changes

### Engine vs GUI

- A change to **download behaviour** (URL patterns, retry, resume, bandwidth, listener events) → `core.py`. Must remain GUI-agnostic.
- A change to **UI** (widgets, dialogs, layout, tray) → `app.py`.
- A change to **where files live** → `paths.py`.

### Adding a listener event

1. Add the method to `DownloadListener` in `listener.py` (with a no-op default body).
2. Call `self.listener.<method>(...)` from the relevant point in `core.py`.
3. Handle it in `TkListener._put` and the corresponding `_handle_event` branch in `app.py`.

### Adding a config field

1. Add a default in `ConfigManager._load_config` via `cfg.setdefault(...)`.
2. Surface it in `SettingsDialog` (`app.py`) if user-facing.
3. Update the schema table above.

### Bumping the version

Update `__version__` in `src/osu_beatmap_pack_downloader/__init__.py` and `version` in `pyproject.toml`. Tag with the same string (`vX.Y.Z`) to trigger the release workflow.

## Debugging tips

- **Logs:** `%APPDATA%\osu-beatmap-pack-downloader\osu_downloader.log` (DEBUG level on disk, INFO in the GUI log panel).
- **Frozen-build issues:** `console=False` hides tracebacks. Temporarily flip to `console=True` in `osu-downloader.spec`, rebuild, run from a terminal to see what's wrong.
- **Config wedged:** delete `%APPDATA%\osu-beatmap-pack-downloader\config.json` to reset to first-run.
- **Pause stuck:** the per-pack `pause_events` map is keyed by pack number. If a pack was never `add_pack`ed, `pause()` is a no-op. Check via `manager.pause_events`.
