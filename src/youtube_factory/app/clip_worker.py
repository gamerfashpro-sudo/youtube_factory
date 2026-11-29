"""Background worker that makes vertical clips one after another."""

from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QThread, Signal

from youtube_factory.services import clipper, tools
from youtube_factory.services.clipper import ClipCancelled, ClipError, ClipRequest

log = logging.getLogger(__name__)


class ClipWorker(QThread):
    preparing = Signal(str, float)  # tool title, 0..1 (first-run download)
    item_started = Signal(int)  # index in the batch
    item_progress = Signal(int, float)
    item_done = Signal(int, str)  # index, file path
    item_failed = Signal(int, str)  # index, error code
    batch_done = Signal(int, int, bool)  # ok, failed, cancelled

    def __init__(
        self,
        requests: list[ClipRequest],
        make_clip: Callable[..., Path] = clipper.make_clip,
        ensure_tools: Callable[..., None] = tools.ensure_tools,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._requests = requests
        self._make_clip = make_clip
        self._ensure_tools = ensure_tools

    def run(self) -> None:
        """Always ends with `batch_done`, whatever goes wrong, so the screen never hangs."""
        state = {"ok": 0, "failed": 0, "cancelled": False, "seen": 0}
        try:
            self._work(state)
        except Exception:  # noqa: BLE001 - a crashed thread would leave the UI waiting forever
            log.exception("The clip worker crashed")
            for i in range(state["seen"], len(self._requests)):
                self.item_failed.emit(i, "unknown")
                state["failed"] += 1
        self.batch_done.emit(state["ok"], state["failed"], state["cancelled"])

    def _work(self, state: dict) -> None:
        try:
            self._ensure_tools(self.preparing.emit, self.isInterruptionRequested)
        except tools.ToolsCancelled:
            state["cancelled"] = True
            return
        except tools.ToolsError as exc:
            for i in range(len(self._requests)):
                self.item_failed.emit(i, exc.code)
            state["failed"] = len(self._requests)
            state["seen"] = len(self._requests)
            return
        for i, req in enumerate(self._requests):
            if self.isInterruptionRequested():
                state["cancelled"] = True
                return
            self.item_started.emit(i)
            try:
                path = self._make_clip(
                    req,
                    lambda f, i=i: self.item_progress.emit(i, f),
                    self.isInterruptionRequested,
                )
            except ClipCancelled:
                state["cancelled"] = True
                return
            except ClipError as exc:
                state["failed"] += 1
                self.item_failed.emit(i, exc.code)
            except Exception:  # noqa: BLE001 - one bad clip must not stop the batch
                log.exception("Clip %s failed", i)
                state["failed"] += 1
                self.item_failed.emit(i, "unknown")
            else:
                state["ok"] += 1
                self.item_done.emit(i, str(path))
            state["seen"] = i + 1
