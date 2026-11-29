"""Background worker that fetches preview frames (a few pictures per moment)."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QThread, Signal

from youtube_factory.services import clipper, tools
from youtube_factory.services.clipper import ClipCancelled, ClipError

log = logging.getLogger(__name__)

GIVE_UP_AFTER = 3  # consecutive failures: the network or YouTube is not letting us in


@dataclass(slots=True)
class FrameRequest:
    key: int  # which Short this belongs to (index in the batch)
    url: str
    video_id: str
    times: list[float]


class FrameWorker(QThread):
    preparing = Signal(str, float)  # tool title, 0..1 (first-run download)
    frame_ready = Signal(int, int, str)  # key, slot, file path
    batch_done = Signal(int, int, bool, str)  # frames ok, frames failed, cancelled, error code

    def __init__(
        self,
        requests: list[FrameRequest],
        make_frame: Callable[..., Path] = clipper.make_frame,
        ensure_tools: Callable[..., None] = tools.ensure_tools,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._requests = requests
        self._make_frame = make_frame
        self._ensure_tools = ensure_tools

    def run(self) -> None:
        """Always ends with `batch_done`, whatever goes wrong."""
        state = {"ok": 0, "failed": 0, "cancelled": False, "code": ""}
        try:
            self._work(state)
        except Exception:  # noqa: BLE001 - a crashed thread would leave the screen waiting
            log.exception("The frame worker crashed")
            state["code"] = state["code"] or "unknown"
        self.batch_done.emit(state["ok"], state["failed"], state["cancelled"], state["code"])

    def _work(self, state: dict) -> None:
        try:
            self._ensure_tools(self.preparing.emit, self.isInterruptionRequested)
        except tools.ToolsCancelled:
            state["cancelled"] = True
            return
        except tools.ToolsError as exc:
            state["code"] = exc.code
            return
        streak = 0
        for req in self._requests:
            for slot, t in enumerate(req.times):
                if self.isInterruptionRequested():
                    state["cancelled"] = True
                    return
                try:
                    path = self._make_frame(req.url, req.video_id, t, self.isInterruptionRequested)
                except ClipCancelled:
                    state["cancelled"] = True
                    return
                except ClipError as exc:
                    state["failed"] += 1
                    state["code"] = state["code"] or exc.code
                    streak += 1
                except Exception:  # noqa: BLE001 - one bad frame must not stop the others
                    log.exception("Frame at %.1f s failed", t)
                    state["failed"] += 1
                    state["code"] = state["code"] or "unknown"
                    streak += 1
                else:
                    state["ok"] += 1
                    streak = 0
                    self.frame_ready.emit(req.key, slot, str(path))
                if streak >= GIVE_UP_AFTER:
                    return
