# osu! Beatmap Pack Downloader

Desktop GUI for grabbing osu! beatmap packs from `packs.ppy.sh`. Multi-threaded, resumable, with pause/cancel and a system tray.

## Install

[**Download `osu-downloader.exe`**](../../releases) → double-click → pick a save folder.

> Windows may show a SmartScreen warning the first time. Click **More info → Run anyway**.

## Build from source

```bash
git clone https://github.com/<you>/osu-beatmap-pack-downloader.git
cd osu-beatmap-pack-downloader
uv sync
uv run osu-downloader                  # run from source
uv run pyinstaller osu-downloader.spec # build dist/osu-downloader.exe
```

Tag a `v*` release to trigger the GitHub Actions build (`.github/workflows/release.yml`).

## Where files go

| | Path |
|---|---|
| Beatmap packs | Folder you picked on first run (default `~/Downloads/osu_packs/`) |
| Settings + log | `%APPDATA%\osu-beatmap-pack-downloader\` |

---

Unofficial. osu! is © ppy Pty Ltd. Support the game via [osu!supporter](https://osu.ppy.sh/home/support).
