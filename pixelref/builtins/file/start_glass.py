"""What the start panel stands in front of: a board's own picture, blurred into a glow around the panel.

It fades out towards the edges of the view, where the board's background stays to be seen. Another
picture (:meth:`Backdrop.show`) fades in over the one there is. Without any picture it glows in the
colours of the glass.
"""

from __future__ import annotations

import time
from typing import Callable

from PySide6.QtCore import QObject, QPointF, QRect, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QImage, QPainter, QPixmap, QRadialGradient

from pixelref.plugin_api.ui import glass

FADE_SECONDS = 0.28
SMALL = 6  # the pictures are kept this many times smaller than the view while they are made
STRENGTH = 0.9  # of the glow around the panel


class Backdrop(QObject):
    def __init__(self, parent: QObject, changed: Callable[[], None]) -> None:
        super().__init__(parent)
        self.changed = changed  # called when it has to be painted again
        self.image: QImage | None = None
        self.size = QSize()
        self._now: tuple[QPixmap, QPixmap] | None = None  # the glow, and the same through the panel's glass
        self._before: tuple[QPixmap, QPixmap] | None = None
        self._since = 0.0
        self._ticker = QTimer(self)
        self._ticker.setInterval(16)
        self._ticker.timeout.connect(self._tick)

    def show(self, image: QImage | None, fade: bool = True) -> None:
        if self._now is not None and image is self.image:
            return
        self.image = image
        self._before = self._now if fade else None
        self._make()
        self._since = time.monotonic()
        if self._before is not None:
            self._ticker.start()
        self.changed()

    def resize(self, size: QSize) -> None:
        if size != self.size:
            self.size = QSize(size)
            self.refresh()

    def refresh(self) -> None:
        """Make it again: the view's size or the look of the glass changed."""
        self._before = None
        self._ticker.stop()
        if self._now is not None:
            self._make()
            self.changed()

    def clear(self) -> None:
        self._ticker.stop()
        self._now = self._before = self.image = None

    def paint(self, painter: QPainter) -> None:
        for (glow, _glass), opacity in self._layers():
            painter.setOpacity(opacity)
            painter.drawPixmap(0, 0, glow)
        painter.setOpacity(1.0)

    def paint_panel(self, painter: QPainter, panel: QRect, radius: float) -> None:
        """The panel itself; ``panel`` is its place in the view."""
        area = QRectF(QRect(-panel.topLeft(), self.size))
        for (_glow, seen), opacity in self._layers():
            painter.setOpacity(opacity)
            glass.paint_sheet(painter, QRectF(0, 0, panel.width(), panel.height()), seen, area, radius)
        painter.setOpacity(1.0)

    def _layers(self) -> list[tuple[tuple[QPixmap, QPixmap], float]]:
        if self._now is None:
            return []
        if self._before is None:
            return [(self._now, 1.0)]
        t = min(1.0, (time.monotonic() - self._since) / FADE_SECONDS)
        return [(self._before, 1.0), (self._now, t * t * (3 - 2 * t))]

    def _tick(self) -> None:
        if time.monotonic() - self._since >= FADE_SECONDS:
            self._ticker.stop()
            self._before = None
        self.changed()

    def _make(self) -> None:
        size = QSize(max(1, self.size.width() // SMALL), max(1, self.size.height() // SMALL))
        small = self._blurred(size) if self.image is not None else self._aurora(size)
        seen = glass.tinted(QPixmap(small), glass.look.light)
        light = small.toImage().convertToFormat(QImage.Format_ARGB32_Premultiplied)  # (with transparency)
        painter = QPainter(light)  # gone at the edges of the view
        painter.setCompositionMode(QPainter.CompositionMode_DestinationIn)
        mask = QRadialGradient(QPointF(0, 0), 1.0)
        for at, value in ((0.0, 1.0), (0.45, 0.92), (0.72, 0.45), (0.9, 0.1), (1.0, 0.0)):
            mask.setColorAt(at, QColor(0, 0, 0, round(255 * STRENGTH * value)))
        painter.translate(size.width() / 2, size.height() / 2)
        painter.scale(size.width() * 0.56, size.height() * 0.6)
        painter.fillRect(QRectF(-1, -1, 2, 2), mask)
        painter.end()
        glow = QPixmap.fromImage(light.scaled(self.size, Qt.IgnoreAspectRatio, Qt.SmoothTransformation))
        self._now = (glow, seen)

    def _blurred(self, size: QSize) -> QPixmap:
        picture = self.image.scaled(size, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
        picture = picture.copy(QRect((picture.width() - size.width()) // 2, (picture.height() - size.height()) // 2,
                                     size.width(), size.height()))
        for part in (3, 9, 5, 2):  # step by step: that averages every pixel
            picture = picture.scaled(max(2, size.width() // part), max(2, size.height() // part),
                                     Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
        result = QPixmap(size)
        result.fill(glass.SOLID)
        painter = QPainter(result)
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        painter.drawImage(QRectF(result.rect()), picture)
        painter.fillRect(result.rect(), QColor(6, 8, 16, 70))
        painter.end()
        return result

    @staticmethod
    def _aurora(size: QSize) -> QPixmap:
        result = QPixmap(size)
        result.fill(glass.SOLID)
        painter = QPainter(result)
        w, h = size.width(), size.height()
        for x, y, reach, color, strength in (
                (0.26, 0.30, 0.50, glass.look.edge, 105), (0.76, 0.66, 0.52, glass.look.highlight, 125),
                (0.62, 0.18, 0.34, glass.mixed(glass.look.edge, glass.look.highlight, 0.5), 80)):
            center = QPointF(w * x, h * y)
            light = QRadialGradient(center, w * reach)
            for at, value in ((0.0, 1.0), (0.4, 0.55), (1.0, 0.0)):
                light.setColorAt(at, glass.alpha(color, round(strength * value)))
            painter.fillRect(result.rect(), light)
        painter.end()
        return result


def fitted(image: QImage, size: QSize, ratio: float) -> QPixmap:
    """All of ``image`` in a frame of ``size``, with itself blurred beside it instead of black bars."""
    pixels = size * ratio
    result = QPixmap(pixels)
    painter = QPainter(result)
    painter.setRenderHint(QPainter.SmoothPixmapTransform)
    soft = image.scaled(pixels, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
    x, y = (soft.width() - pixels.width()) // 2, (soft.height() - pixels.height()) // 2
    soft = soft.copy(x, y, pixels.width(), pixels.height()).scaled(8, 5, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
    painter.drawImage(QRectF(result.rect()), soft)
    painter.fillRect(result.rect(), QColor(8, 10, 18, 110))
    whole = image.scaled(pixels, Qt.KeepAspectRatio, Qt.SmoothTransformation)
    painter.drawImage((pixels.width() - whole.width()) // 2, (pixels.height() - whole.height()) // 2, whole)
    painter.end()
    result.setDevicePixelRatio(ratio)
    return result


def style(sheet: str) -> str:
    """``sheet`` with the colours of the glass for ``@edge`` and ``@fill``."""
    for name, color in (("@edge", glass.look.edge), ("@fill", glass.look.fill)):
        sheet = sheet.replace(name, f"{color.red()}, {color.green()}, {color.blue()}")
    return sheet


def rounded(picture: QPixmap, radius: float) -> QPixmap:
    ratio = picture.devicePixelRatio()
    result = QPixmap(picture.size())
    result.setDevicePixelRatio(ratio)
    result.fill(Qt.transparent)
    painter = QPainter(result)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.setPen(Qt.NoPen)
    painter.setBrush(Qt.black)
    rect = QRectF(0, 0, picture.width() / ratio, picture.height() / ratio)
    painter.drawRoundedRect(rect, radius, radius)
    painter.setCompositionMode(QPainter.CompositionMode_SourceIn)
    painter.drawPixmap(0, 0, picture)
    painter.end()
    return result
