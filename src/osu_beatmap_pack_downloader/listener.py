"""Callback interface that DownloadManager pushes events through. The CLI used
to print() these events directly; now the GUI (or any other consumer) can
implement DownloadListener and react in its own thread/widget model.
"""
from __future__ import annotations


class DownloadListener:
    """Hooks fired by DownloadManager. All methods are no-ops by default so
    subclasses only override the ones they care about. Implementations MUST be
    thread-safe — methods are called from worker threads."""

    def on_pack_queued(self, pack_num: int) -> None:
        pass

    def on_pack_start(self, pack_num: int, url: str, total_size: int) -> None:
        pass

    def on_pack_progress(
        self, pack_num: int, downloaded: int, total: int, speed_mbps: float
    ) -> None:
        pass

    def on_pack_complete(
        self,
        pack_num: int,
        success: bool,
        file_path: str | None,
        error: str | None = None,
    ) -> None:
        pass

    def on_pack_skipped(self, pack_num: int, reason: str) -> None:
        pass

    def on_pack_cancelled(self, pack_num: int) -> None:
        pass

    def on_all_complete(self, results: dict) -> None:
        pass


class NullListener(DownloadListener):
    """Default no-op listener used when DownloadManager is given listener=None."""
    pass
