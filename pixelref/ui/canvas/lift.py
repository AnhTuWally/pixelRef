"""Dragging a big selection as one picture.

Moving thousands of items on every mouse move takes a quarter of a second: each one reports its move,
and every tile under them is drawn again. Instead they are *lifted*: the views draw the board without
them, once, and them as one picture (per view) that follows the mouse. The items themselves move once,
when the lift lands: at the end of the drag, or before anything else reads or saves what they hold
(see ``CanvasDocument.land_lift``).
"""

from __future__ import annotations

import math
import time
from typing import Any, Iterable

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QImage, QPainter

from .items import lifted_pass, rendering_for

LIFT_MIN = 150  # fewer items than this move for real: fast enough, and everything can follow them live
MARGIN = 0.5  # how far past the view the picture reaches, in views: what a drag brings in is already there
MAX_PIXELS = 24_000_000
REDRAW_S = 0.25  # at most this often for pixels that changed meanwhile (an image that finished loading)


class _Picture:
    def __init__(self, image: QImage, area: QRectF, zoom: float, stamp: float, cost: float) -> None:
        self.image = image
        self.area = area  # in scene coordinates, where the items were lifted
        self.zoom = zoom
        self.stamp = stamp
        self.cost = cost
        self.stale = False


class Lift:
    def __init__(self, targets: Iterable[Any], followers: Iterable[Any]) -> None:
        self.targets = list(targets)  # what moves; what they hold and links between them go along
        self.offset = QPointF()
        self.items: set[Any] = set()
        stack = [*self.targets, *followers]
        while stack:
            item = stack.pop()
            if item not in self.items:
                self.items.add(item)
                stack.extend(item.childItems())
        self._pictures: dict[Any, _Picture] = {}
        self._mark(True)

    def _mark(self, lifted: bool) -> None:
        for item in self.items:
            try:
                item.lifted = lifted
            except RuntimeError:  # replaced meanwhile
                pass

    def release(self) -> None:
        """The items are drawn on the board again."""
        self._mark(False)
        self._pictures.clear()

    def place(self) -> None:
        """Move the items themselves to where they are drawn."""
        if self.offset.isNull():
            return
        for item in self.targets:
            try:
                delta, parent = self.offset, item.parentItem()
                if parent is not None:  # the same distance in the parent's coordinates
                    inverse = parent.sceneTransform().inverted()[0]
                    delta = inverse.map(self.offset) - inverse.map(QPointF())
                item.setPos(item.pos() + delta)
            except RuntimeError:  # replaced meanwhile
                pass

    def touch(self) -> None:
        """Something on the board changed: a lifted item may look different now."""
        for picture in self._pictures.values():
            picture.stale = True

    def paint(self, view: Any, painter: QPainter) -> None:
        shown = view.visible_scene_rect().translated(-self.offset)  # the part of the picture on screen
        picture = self._pictures.get(view)
        now = time.monotonic()
        if (picture is None or not picture.area.contains(shown)
                or ((picture.stale or picture.zoom != view.zoom_level())
                    and now - picture.stamp > max(REDRAW_S, 10.0 * picture.cost))):
            picture = self._pictures[view] = self._draw(view, shown)
        painter.save()
        transform = view.viewportTransform()
        ratio = picture.image.devicePixelRatio()
        if picture.zoom == view.zoom_level() and transform.m11() == transform.m22() == picture.zoom:
            # Pixel for pixel, as the board's tiles are drawn.
            at = transform.map(picture.area.topLeft() + self.offset)
            painter.resetTransform()
            painter.drawImage(QPointF(round(at.x() * ratio) / ratio, round(at.y() * ratio) / ratio), picture.image)
        else:
            painter.setWorldTransform(transform, True)
            painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
            painter.drawImage(picture.area.translated(self.offset), picture.image,
                              QRectF(0, 0, picture.image.width(), picture.image.height()))
        painter.restore()

    def _draw(self, view: Any, shown: QRectF) -> _Picture:
        start = time.perf_counter()
        zoom, ratio = view.zoom_level(), view.devicePixelRatioF()
        scale = zoom * ratio
        margin = MARGIN
        while margin > 0.05 and (shown.width() * shown.height() * scale * scale * (1 + 2 * margin) ** 2) > MAX_PIXELS:
            margin /= 2
        dx, dy = shown.width() * margin, shown.height() * margin
        area = shown.adjusted(-dx, -dy, dx, dy)
        image = QImage(max(1, int(area.width() * scale) + 1), max(1, int(area.height() * scale) + 1),
                       QImage.Format_ARGB32_Premultiplied)
        image.fill(Qt.transparent)
        # On the pixel grid the board's tiles are drawn on: edges look the same lifted and landed.
        area = QRectF(math.floor(area.x() * scale) / scale, math.floor(area.y() * scale) / scale,
                      image.width() / scale, image.height() / scale)
        painter = QPainter(image)
        painter.setRenderHints(view.renderHints(), True)
        with rendering_for(view), lifted_pass():
            view.scene().render(painter, QRectF(0, 0, image.width(), image.height()), area, Qt.IgnoreAspectRatio)
        painter.end()
        image.setDevicePixelRatio(ratio)
        return _Picture(image, area, zoom, time.monotonic(), time.perf_counter() - start)
