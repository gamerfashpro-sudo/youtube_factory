"""Three preview pictures of a moment, so it can be judged without downloading it."""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPixmap
from PySide6.QtWidgets import QWidget

from youtube_factory.services.analyzer import format_time
from youtube_factory.ui.fonts import font
from youtube_factory.ui.icons import paint_icon
from youtube_factory.ui.motion import with_alpha
from youtube_factory.ui.theme import theme

GAP = 6
HEIGHT = 86


class FrameStrip(QWidget):
    """A row of frames with their time stamps. A missing frame is drawn as a quiet placeholder."""

    def __init__(self, slots: int = 3, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._pixmaps: list[QPixmap | None] = [None] * slots
        self._times: list[float] = [0.0] * slots
        self._loading = False
        self.setFixedHeight(HEIGHT)
        self.setMinimumWidth(120)

    def set_times(self, times: list[float]) -> None:
        self._times = list(times)[: len(self._pixmaps)]
        self._times += [0.0] * (len(self._pixmaps) - len(self._times))
        self.update()

    def set_frame(self, slot: int, path: str | None) -> None:
        if 0 <= slot < len(self._pixmaps):
            pix = QPixmap(path) if path else QPixmap()
            self._pixmaps[slot] = None if pix.isNull() else pix
            self.update()

    def set_loading(self, loading: bool) -> None:
        self._loading = loading
        self.update()

    def has_frames(self) -> bool:
        return any(p is not None for p in self._pixmaps)

    def frames_count(self) -> int:
        return sum(p is not None for p in self._pixmaps)

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt override
        pal = theme.p
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        n = len(self._pixmaps)
        cell_w = (self.width() - GAP * (n - 1)) / n
        for i, pix in enumerate(self._pixmaps):
            rect = QRectF(i * (cell_w + GAP), 0, cell_w, self.height())
            clip = QPainterPath()
            clip.addRoundedRect(rect, 10, 10)
            p.save()
            p.setClipPath(clip)
            if pix is None:
                p.fillRect(rect, pal.track)
                alpha = 90 if self._loading else 150
                size = 22.0
                icon_rect = QRectF(
                    rect.center().x() - size / 2, rect.center().y() - size / 2, size, size
                )
                paint_icon(p, "image", icon_rect, with_alpha(pal.muted, alpha), 1.5)
            else:
                scaled = pix.scaled(
                    int(rect.width()),
                    int(rect.height()),
                    Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                    Qt.TransformationMode.SmoothTransformation,
                )
                dx = (scaled.width() - rect.width()) / 2
                dy = (scaled.height() - rect.height()) / 2
                p.drawPixmap(QPointF(rect.left() - dx, rect.top() - dy), scaled)
                self._paint_stamp(p, rect, format_time(self._times[i]))
            p.restore()
            p.setPen(with_alpha(QColor(255, 255, 255), 28 if pal.dark else 60))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(rect.adjusted(0.5, 0.5, -0.5, -0.5), 10, 10)

    @staticmethod
    def _paint_stamp(p: QPainter, rect: QRectF, text: str) -> None:
        p.setFont(font(11, "medium"))
        metrics = p.fontMetrics()
        w = metrics.horizontalAdvance(text) + 12
        pill = QRectF(rect.left() + 6, rect.bottom() - 22, w, 17)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(8, 6, 20, 175))
        p.drawRoundedRect(pill, 8, 8)
        p.setPen(QColor(255, 255, 255, 235))
        p.drawText(pill, Qt.AlignmentFlag.AlignCenter, text)
