"""The online video item: a poster on the board, with its title and a play badge.

Playing it is the player's job (``player.py``): the board only ever holds this
poster, an ordinary item that zooms, rotates and exports like any other.
"""

from __future__ import annotations

import logging
from typing import Any, Callable

from PySide6.QtCore import QPointF, QRect, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QImage, QLinearGradient, QPainter, QPainterPath, QPen, QPolygonF
from PySide6.QtWidgets import QGraphicsItem

from pixelref.plugin_api.ui import NodeItemMixin

from . import format_time, node_size

log = logging.getLogger(__name__)

# Attributes the item shows by itself (NodeTypeUI.live_attrs): changing them keeps the item, and the
# video keeps playing.
LIVE_ATTRS = frozenset({"start", "bookmarks"})


class WebVideoItem(NodeItemMixin, QGraphicsItem):
    """An online video at rest: its poster, title and a play badge."""

    def __init__(self, node_name: str, provider: str, video_id: str, start: int = 0, title: str = "",
                 aspect: float = 16.0 / 9.0, poster: QImage | None = None, embeddable: bool = True,
                 bookmarks: list[float] | None = None) -> None:
        super().__init__()
        self._init_node(node_name, "webvideo", None)
        self.cache_key: Any = None
        self.provider = provider
        self.video_id = video_id
        self.start = int(start or 0)
        self.bookmarks: list[float] = sorted(float(t) for t in bookmarks or [])
        self.title = title
        self.embeddable = bool(embeddable)
        self._size = node_size(aspect)
        self._poster = poster if poster is not None and not poster.isNull() else None
        self.playing = False
        # Called with the item when it moves or its start / bookmarks change, and with None when it
        # is discarded (the player follows, redraws its timeline, or closes).
        self.geometry_listeners: list[Callable[["WebVideoItem | None"], None]] = []
        self.setFlag(QGraphicsItem.ItemIsSelectable, True)
        self.setFlag(QGraphicsItem.ItemIsMovable, True)
        self.setFlag(QGraphicsItem.ItemSendsGeometryChanges, True)

    def update_live_attrs(self, attrs: dict[str, Any]) -> None:
        """The start time or bookmarks changed (an edit or an undo) while the item stays."""
        start = int(attrs.get("start", 0) or 0)
        bookmarks = sorted(float(t) for t in attrs.get("bookmarks", []) or [])
        if start != self.start or bookmarks != self.bookmarks:
            self.start, self.bookmarks = start, bookmarks
            self.update()
            self._notify_geometry()

    def stop_movie(self) -> None:
        """The item is being rebuilt or discarded (same hook as a movie): close its player."""
        self._notify_geometry(discarded=True)

    def _notify_geometry(self, discarded: bool = False) -> None:
        for listener in list(self.geometry_listeners):
            try:
                listener(None if discarded else self)
            except Exception:  # noqa: BLE001
                log.exception("online video geometry listener failed")
        if discarded:
            self.geometry_listeners.clear()

    def set_playing(self, playing: bool) -> None:
        if self.playing != playing:
            self.playing = playing
            self.update()

    # ---- QGraphicsItem ------------------------------------------------------------------

    def boundingRect(self) -> QRectF:
        return QRectF(0.0, 0.0, self._size[0], self._size[1])

    def itemChange(self, change, value):  # noqa: ANN001
        if change in (QGraphicsItem.ItemPositionHasChanged, QGraphicsItem.ItemTransformHasChanged,
                      QGraphicsItem.ItemVisibleHasChanged):
            if change == QGraphicsItem.ItemPositionHasChanged:
                self._notify_moved()
            self._notify_geometry()
        return super().itemChange(change, value)

    def paint_content(self, painter: QPainter, option, widget=None) -> None:  # noqa: ANN001
        rect = self.boundingRect()
        painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.fillRect(rect, QColor("#111216"))
        if self._poster is not None:
            painter.drawImage(rect, self._poster, cover_source(self._poster.width(), self._poster.height(), rect))
        else:
            painter.setPen(QColor("#606878"))
            painter.drawText(rect.adjusted(12, 12, -12, -12), Qt.AlignCenter | Qt.TextWordWrap,
                             "YouTube video" if self.provider == "youtube" else "Vimeo video")
        if self.playing:
            return  # the player covers it; this shows only for the moment it opens
        self._paint_title(painter, rect)
        self._paint_badge(painter, rect)
        self._paint_marks(painter, rect)

    def _paint_title(self, painter: QPainter, rect: QRectF) -> None:
        if not self.title:
            return
        band = QRectF(rect.left(), rect.top(), rect.width(), min(rect.height(), 56.0))
        shade = QLinearGradient(band.topLeft(), band.bottomLeft())
        shade.setColorAt(0.0, QColor(0, 0, 0, 170))
        shade.setColorAt(1.0, QColor(0, 0, 0, 0))
        painter.fillRect(band, shade)
        font = QFont(painter.font())
        font.setPixelSize(15)
        painter.setFont(font)
        painter.setPen(QColor("#f2f2f2"))
        text = painter.fontMetrics().elidedText(self.title, Qt.ElideRight, int(rect.width() - 24))
        painter.drawText(band.adjusted(12, 8, -12, 0), Qt.AlignLeft | Qt.AlignTop, text)

    def _paint_badge(self, painter: QPainter, rect: QRectF) -> None:
        radius = max(10.0, min(34.0, min(rect.width(), rect.height()) * 0.12))
        center = rect.center()
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(0, 0, 0, 150) if self.embeddable else QColor(60, 60, 60, 170))
        painter.drawEllipse(center, radius, radius)
        painter.setBrush(QColor("#ffffff"))
        r = radius * 0.42
        triangle = QPolygonF([center + QPointF(-r * 0.7, -r), center + QPointF(-r * 0.7, r), center + QPointF(r, 0.0)])
        path = QPainterPath()
        path.addPolygon(triangle)
        painter.drawPath(path)
        if not self.embeddable:  # a small arrow: this one opens in the browser
            painter.setPen(QPen(QColor("#ffffff"), max(1.5, radius * 0.08)))
            corner = center + QPointF(radius * 0.95, -radius * 0.95)
            painter.drawLine(corner - QPointF(radius * 0.35, -radius * 0.35), corner)

    def _paint_marks(self, painter: QPainter, rect: QRectF) -> None:
        """Bottom-left: where it starts and how many bookmarks it has."""
        parts = []
        if self.start:
            parts.append(f"▶ {format_time(self.start)}")
        if self.bookmarks:
            parts.append(f"◆ {len(self.bookmarks)}")
        if not parts:
            return
        font = QFont(painter.font())
        font.setPixelSize(13)
        painter.setFont(font)
        text = "   ".join(parts)
        width = painter.fontMetrics().horizontalAdvance(text) + 16
        chip = QRectF(rect.left() + 10, rect.bottom() - 32, width, 22)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(0, 0, 0, 170))
        painter.drawRoundedRect(chip, 5, 5)
        painter.setPen(QColor("#f2f2f2"))
        painter.drawText(chip, Qt.AlignCenter, text)


def cover_source(width: int, height: int, target: QRectF) -> QRectF:
    """The part of a ``width`` × ``height`` image that fills ``target`` without stretching (centred).
    YouTube's posters are 4:3 with black bars around a 16:9 picture: this crops the bars away."""
    if width <= 0 or height <= 0 or target.width() <= 0 or target.height() <= 0:
        return QRectF(0, 0, max(0, width), max(0, height))
    want = target.width() / target.height()
    have = width / height
    if have > want:
        w = height * want
        return QRectF((width - w) / 2.0, 0.0, w, float(height))
    h = width / want
    return QRectF(0.0, (height - h) / 2.0, float(width), h)


def upright_screen_rect(view: Any, item: QGraphicsItem) -> QRect | None:
    """Where ``item`` is on ``view``'s viewport, when it shows there upright and unflipped (a web
    page can't be rotated or mirrored); None otherwise."""
    transform = item.sceneTransform() * view.transform()
    if abs(transform.m12()) > 1e-6 or abs(transform.m21()) > 1e-6:
        return None
    if transform.m11() <= 0 or transform.m22() <= 0:
        return None
    polygon = view.mapFromScene(item.mapToScene(item.boundingRect()))
    return polygon.boundingRect()
