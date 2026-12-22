"""The Library Map: the library as a radial node graph, a view (``library_map``) beside the tree.

Both read the same store and share one selection (``LibraryApi.select`` and the
``library.selection`` event; ``_syncing`` keeps the two from echoing each other). The layout is
:mod:`.radial`; this module draws it and turns gestures into the same store calls as the tree.

**Drawing.** Nodes are painted :class:`MapNode` items (no widgets), cached with
``DeviceCoordinateCache``, with less detail as you zoom out (thumbnail, then the label, then a dot),
like the Node Editor's items (``hood/graph_items.py``). Wires are :class:`MapWire` items under the
nodes: hierarchy wires solid and curved along the rings, a clone's extra placements curved across
the map, smart bin (and Unsorted) wires dashed in the bin's colour. Pan and zoom follow the Node
Editor's ``GraphView``: the wheel zooms under the mouse; middle drag, Space + drag or Alt + drag on
empty space pans.

**Gestures.**

* Click selects (Ctrl/Shift add); double-click a board opens it, a bin focuses it (it becomes the
  centre); Backspace (or Up) goes back up.
* The ± on a bin folds or unfolds it (stored, see ``radial.fold_rows``); a folded bin shows how
  much it holds. "+N more" on a smart bin or Unsorted lists the rest; picking one selects it in the
  library (the Library panel shows it).
* Drag a node onto a bin: a board moves there from the bin it hangs from on the map (from Unsorted:
  it is filed); Ctrl clones it instead (places it in that bin too). A bin moves into the bin; onto
  the library (the root) it moves to the top level. Onto Unsorted, a board leaves the bin it hangs
  from. Refusals (a bin into itself, a board into a smart bin) show as a toast.
* Drag a node onto empty space: it stays where you dropped it (a pin, stored in ``map_pos``; when
  focused on a bin the pins are kept apart, keyed ``"<focus>:<node>"``). Unpinned children follow
  a dragged bin.
* Drag a board out of the map (past the view's edge) and it becomes the same drag as the tree's
  (``LIBRARY_MIME``): drop it on a canvas for the Open / Import / Apply menu.
* Select a hierarchy (or clone) wire from a bin to a board and press Delete: that placement goes
  (the board's last one sends it to Unsorted; the board stays in the library).
* Right-click: the tree's menu (built by a Library panel's ``build_menu``, a hidden one if none is
  shown), plus Focus, Fold / Unfold and Lay Out Again.
* Keys: F frames the selection, A frames everything, L lays out again (clears the pins), M shows
  the minimap, Ctrl+Z undoes the last library change. Library boards and bins dragged from the tree
  can be dropped on a bin here, too.

**Refresh.** ``library.changed`` rebuilds after a short debounce, keeping the camera and the
selection. What is already on screen keeps its place (``radial.layout``'s ``keep``) as long as it
hangs from the same parent; only what is new (revealed, added, moved elsewhere) is laid out, around
its parent. L, or focusing, lays everything out afresh.
"""

from __future__ import annotations

import json
import logging
import math
from typing import Any, Callable

from PySide6.QtCore import QMimeData, QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import (QColor, QDrag, QFont, QFontMetricsF, QImage, QKeySequence, QPainter, QPainterPath,
                           QPainterPathStroker, QPen, QPixmap)
from PySide6.QtWidgets import (QGraphicsItem, QGraphicsScene, QGraphicsView, QHBoxLayout, QLabel, QMenu,
                               QStyleOptionGraphicsItem, QToolButton, QVBoxLayout, QWidget)

from pixelref.plugin_api import CommandError

from . import radial as R
from .model import LIBRARY_MIME, PLACE_TEXT, Node, library_items, place_pixmap
from .store import LibraryError

log = logging.getLogger(__name__)

VIEW = "library_map"
DEBOUNCE_MS = 120
POPUP_LIMIT = 200  # boards a "+N more" list shows

BG = QColor(27, 30, 37)
BODY = QColor(40, 45, 56)
BODY_SELECTED = QColor(52, 60, 76)
BORDER = QColor(70, 78, 94)
SELECTED = QColor("#3d8ef0")
TEXT = QColor(218, 224, 235)
MUTED = QColor(138, 147, 163)
MISSING = QColor("#d27b7b")
ROOT_COLOR = QColor("#c9a86a")
BIN_COLOR = QColor("#7f8aa0")
SMART_COLOR = QColor("#b48ce0")
UNSORTED_COLOR = QColor("#8a93a3")
WIRE = QColor(96, 106, 126)
CLONE_WIRE = QColor("#d9a35b")
SIZES: dict[str, tuple[float, float]] = {
    "root": (160.0, 46.0), "bin": (150.0, 36.0), "smart": (150.0, 36.0), "unsorted": (150.0, 36.0),
    "board": (128.0, 98.0),
}
THUMB_H = 74.0
BUTTON = 16.0  # the ± button


def _color(text: str | None, default: QColor) -> QColor:
    color = QColor(text) if text else QColor()
    return color if color.isValid() else QColor(default)


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" + ("" if n == 1 else "s")


# ---- Items -----------------------------------------------------------------------------------------------

class MapNode(QGraphicsItem):
    """One node: the library (or the focused bin), a bin, a smart bin, Unsorted or a board."""

    def __init__(self, view: "LibraryMap", node_id: str, kind: str) -> None:
        super().__init__()
        self.map = view
        self.id = node_id
        self.kind = kind
        self.title = ""
        self.color = QColor(BIN_COLOR)
        self.icon = ""
        self.missing = False
        self.folded = False
        self.foldable = False
        self.hidden = 0
        self.more = 0
        self.file: str | None = None
        self.place = ""  # where a board's file is kept (model.PLACES)
        self.pinned = False
        self.thumb: QPixmap | None = None
        self._thumb_tried = False
        w, h = SIZES[kind]
        self.w, self.h = w, h
        # No ItemSendsGeometryChanges: a Python itemChange per flag and move costs seconds on 5k
        # nodes; the map bends the wires of what it drags itself (LibraryMap.dragged).
        self.setFlags(QGraphicsItem.ItemIsMovable | QGraphicsItem.ItemIsSelectable)
        self.setCacheMode(QGraphicsItem.DeviceCoordinateCache)
        self.setAcceptHoverEvents(True)
        self.setZValue(2.0 if kind != "board" else 1.0)

    def set_info(self, title: str, color: QColor, icon: str = "", missing: bool = False, folded: bool = False,
                 foldable: bool = False, hidden: int = 0, more: int = 0, file: str | None = None,
                 place: str = "") -> None:
        if file != self.file:
            self.thumb, self._thumb_tried = None, False
        self.prepareGeometryChange()
        self.title, self.color, self.icon, self.missing, self.place = title, color, icon, missing, place
        self.folded, self.foldable, self.hidden, self.more, self.file = folded, foldable, hidden, more, file
        self.update()

    def tip(self) -> str:
        tip = self.title
        if kind_text := {"smart": "Smart bin", "unsorted": "Boards in no bin"}.get(self.kind):
            tip += f"\n{kind_text}"
        if self.place:
            tip += f"\n{PLACE_TEXT[self.place]}"
        if self.missing:
            tip += "\nMissing: its file isn't there"
        if self.folded and self.hidden:
            tip += f"\nFolded: {_plural(self.hidden, 'item')} inside"
        return tip

    # ---- Geometry -------------------------------------------------------------------------

    def body(self) -> QRectF:
        return QRectF(-self.w / 2, -self.h / 2, self.w, self.h)

    def fold_rect(self) -> QRectF | None:
        if not self.foldable:
            return None
        return QRectF(self.w / 2 - BUTTON - 6, -BUTTON / 2, BUTTON, BUTTON)

    def more_rect(self) -> QRectF | None:
        if not self.more:
            return None
        text = f"+{self.more} more"
        width = QFontMetricsF(self._font(11)).horizontalAdvance(text) + 14
        return QRectF(-width / 2, self.h / 2 + 4, width, 16)

    def boundingRect(self) -> QRectF:  # noqa: N802
        rect = self.body().adjusted(-4, -4, 4, 4)
        if self.more:
            rect = rect.united(self.more_rect().adjusted(-2, -2, 2, 2))
        if self.folded and self.hidden:
            rect = rect.adjusted(0, -12, 12, 0)
        return rect

    def shape(self) -> QPainterPath:
        path = QPainterPath()
        path.addRoundedRect(self.body(), 8, 8)
        if self.more:
            path.addRect(self.more_rect())
        return path

    @staticmethod
    def _font(size: float, bold: bool = False) -> QFont:
        font = QFont()
        font.setPointSizeF(size)
        font.setBold(bold)
        return font

    # ---- Painting -------------------------------------------------------------------------

    def _load_thumb(self) -> None:
        self._thumb_tried = True
        if self.file is None or self.missing:
            return
        data = self.map.thumbnail(self.id, self.file)
        if not data:
            return
        image = QImage.fromData(data)
        if not image.isNull():
            self.thumb = QPixmap.fromImage(image.scaled(int(self.w * 2), int(THUMB_H * 2), Qt.KeepAspectRatio,
                                                        Qt.SmoothTransformation))

    def paint(self, painter: QPainter, option: QStyleOptionGraphicsItem, widget: Any = None) -> None:
        lod = option.levelOfDetailFromTransform(painter.worldTransform())
        selected = self.isSelected()
        accent = QColor(self.color)
        body = self.body()
        if lod < 0.12:  # a dot
            painter.setPen(Qt.NoPen)
            painter.setBrush(SELECTED if selected else (MISSING if self.missing else accent))
            r = min(self.w, self.h) / 2
            painter.drawEllipse(QPointF(0, 0), r, r)
            return
        painter.setRenderHint(QPainter.Antialiasing, True)
        outline = QPainterPath()
        radius = self.h / 2 if self.kind in ("root",) else 7.0
        outline.addRoundedRect(body, radius, radius)
        painter.setPen(Qt.NoPen)
        painter.setBrush(BODY_SELECTED if selected else BODY)
        painter.drawPath(outline)
        if self.kind == "board":
            self._paint_board(painter, lod, body, outline)
        else:
            self._paint_bin(painter, lod, body, outline, accent)
        # Outline: selection, missing, the kind's colour.
        if selected:
            pen = QPen(SELECTED, 2.2)
        elif self.missing:
            pen = QPen(MISSING, 2.0)
        elif self.kind in ("smart", "unsorted"):
            pen = QPen(accent, 1.4, Qt.DashLine)
        elif self.kind == "root":
            pen = QPen(accent, 1.8)
        else:
            pen = QPen(BORDER, 1.0)
        painter.setPen(pen)
        painter.setBrush(Qt.NoBrush)
        painter.drawPath(outline)
        if self.pinned and lod >= 0.4:
            painter.setPen(Qt.NoPen)
            painter.setBrush(MUTED)
            painter.drawEllipse(QPointF(body.left() + 6, body.top() + 6), 2.2, 2.2)
        self._paint_badges(painter, lod, body, accent)

    def _paint_board(self, painter: QPainter, lod: float, body: QRectF, outline: QPainterPath) -> None:
        label = QRectF(body.left() + 6, body.bottom() - 22, body.width() - 12, 20)
        if lod >= 0.35:
            if not self._thumb_tried:
                self._load_thumb()
            area = QRectF(body.left() + 4, body.top() + 4, body.width() - 8, THUMB_H - 4)
            painter.save()
            painter.setClipPath(outline)
            painter.fillRect(area, QColor(22, 25, 31))
            if self.thumb is not None:
                size = self.thumb.size().scaled(int(area.width()), int(area.height()), Qt.KeepAspectRatio)
                target = QRectF(0, 0, size.width(), size.height())
                target.moveCenter(area.center())
                painter.drawPixmap(target, self.thumb, QRectF(self.thumb.rect()))
            else:
                painter.setPen(MISSING if self.missing else MUTED)
                painter.setFont(self._font(8))
                painter.drawText(area, Qt.AlignCenter, "missing" if self.missing else "no preview")
            painter.restore()
        else:
            label = body.adjusted(6, 0, -6, 0)
        painter.setPen(MISSING if self.missing else TEXT)
        font = self._font(9 if lod >= 0.35 else 14)
        painter.setFont(font)
        text = QFontMetricsF(font).elidedText(self.title, Qt.ElideRight, label.width())
        painter.drawText(label, Qt.AlignCenter, text)

    def _paint_bin(self, painter: QPainter, lod: float, body: QRectF, outline: QPainterPath, accent: QColor) -> None:
        painter.save()
        painter.setClipPath(outline)
        painter.fillRect(QRectF(body.left(), body.top(), 5, body.height()), accent)
        painter.restore()
        left = body.left() + 12
        if self.icon and lod >= 0.4:
            try:
                from pixelref.ui.icons import icon_pixmap

                pixmap = icon_pixmap(self.icon, 14, accent.name())
                painter.drawPixmap(QPointF(left, -7), pixmap)
                left += 18
            except Exception:  # noqa: BLE001 - an unknown icon name draws nothing
                pass
        right = body.right() - (BUTTON + 10 if self.foldable else 8)
        font = self._font(10 if self.kind == "root" else 9, bold=self.kind in ("root", "bin"))
        if lod < 0.35:
            font.setPointSizeF(13)
        painter.setFont(font)
        painter.setPen(TEXT)
        rect = QRectF(left, body.top(), right - left, body.height())
        text = QFontMetricsF(font).elidedText(self.title, Qt.ElideRight, rect.width())
        painter.drawText(rect, Qt.AlignVCenter | Qt.AlignLeft, text)
        button = self.fold_rect()
        if button is not None and lod >= 0.35:
            painter.setPen(QPen(MUTED, 1.2))
            painter.setBrush(QColor(30, 34, 42))
            painter.drawEllipse(button)
            c = button.center()
            painter.drawLine(QPointF(c.x() - 4, c.y()), QPointF(c.x() + 4, c.y()))
            if self.folded:
                painter.drawLine(QPointF(c.x(), c.y() - 4), QPointF(c.x(), c.y() + 4))

    def _paint_badges(self, painter: QPainter, lod: float, body: QRectF, accent: QColor) -> None:
        if lod < 0.25:
            return
        small = 8 if lod >= 0.35 else 11
        if self.place:
            corner = QRectF(body.right() - 15, body.top() + 2, 13, 13)
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(20, 22, 27, 215))
            painter.drawRoundedRect(corner, 3, 3)
            painter.drawPixmap(corner.adjusted(1.5, 1.5, -1.5, -1.5).toRect(), place_pixmap(self.place, 10))
        if self.folded and self.hidden:
            text = str(self.hidden)
            font = self._font(small, bold=True)
            width = max(18.0, QFontMetricsF(font).horizontalAdvance(text) + 10)
            badge = QRectF(body.right() - width / 2 - 2, body.top() - 10, width, 16)
            painter.setPen(Qt.NoPen)
            painter.setBrush(accent.darker(130))
            painter.drawRoundedRect(badge, 8, 8)
            painter.setPen(TEXT)
            painter.setFont(font)
            painter.drawText(badge, Qt.AlignCenter, text)
        more = self.more_rect()
        if more is not None:
            painter.setPen(QPen(accent, 1.0))
            painter.setBrush(QColor(30, 34, 42))
            painter.drawRoundedRect(more, 8, 8)
            painter.setPen(TEXT)
            painter.setFont(self._font(small))
            painter.drawText(more, Qt.AlignCenter, f"+{self.more} more")

    # ---- Events ---------------------------------------------------------------------------

    def hoverEnterEvent(self, event: Any) -> None:  # noqa: N802
        self.setToolTip(self.tip())  # here, not per rebuild: 5k tooltips cost a fifth of a second
        super().hoverEnterEvent(event)


class MapWire(QGraphicsItem):
    """A wire: hierarchy (``bin``/``place``/``unsorted``), a clone's extra placement or a smart match."""

    def __init__(self, view: "LibraryMap", edge: R.Edge, src: MapNode, dst: MapNode) -> None:
        super().__init__()
        self.map = view
        self.edge = edge
        self.src = src
        self.dst = dst
        self.color = QColor(WIRE)
        self.hovered = False
        self._path = QPainterPath()
        self._shape: QPainterPath | None = None
        self.setFlag(QGraphicsItem.ItemIsSelectable, edge.kind in R.PLACEMENT_EDGES)
        self.setAcceptHoverEvents(edge.kind in R.PLACEMENT_EDGES)
        self.setZValue(-1.0 if edge.kind in (R.SMART_EDGE, R.CLONE_EDGE) else 0.0)
        self.update_path()

    def update_path(self) -> None:
        self.prepareGeometryChange()
        self._path = wire_path(self.edge.kind, self.src.pos(), self.dst.pos(), self.map.centre())
        self._shape = None

    def boundingRect(self) -> QRectF:  # noqa: N802
        return self._path.boundingRect().adjusted(-4, -4, 4, 4)

    def shape(self) -> QPainterPath:
        if self._shape is None:
            stroker = QPainterPathStroker()
            stroker.setWidth(10.0)
            self._shape = stroker.createStroke(self._path)
        return self._shape

    def paint(self, painter: QPainter, option: QStyleOptionGraphicsItem, widget: Any = None) -> None:
        lod = option.levelOfDetailFromTransform(painter.worldTransform())
        kind = self.edge.kind
        color = QColor(self.color)
        width = 1.6
        style = Qt.SolidLine
        if kind == R.CLONE_EDGE:
            width = 1.6
        elif kind in (R.SMART_EDGE, R.UNSORTED_EDGE):
            style = Qt.DashLine
            width = 1.2
            color.setAlpha(170 if kind == R.SMART_EDGE else 100)
        if self.isSelected():
            color, width = QColor(SELECTED), width + 1.4
        elif self.hovered:
            color, width = color.lighter(140), width + 0.8
        painter.setRenderHint(QPainter.Antialiasing, lod >= 0.15)
        pen = QPen(color, width / max(lod, 0.05) if lod < 0.5 else width, style, Qt.RoundCap)
        painter.setPen(pen)
        painter.setBrush(Qt.NoBrush)
        painter.drawPath(self._path)

    def hoverEnterEvent(self, event: Any) -> None:  # noqa: N802
        self.hovered = True
        self.setToolTip(f"{self.src.title} holds {self.dst.title}\nSelect and press Delete to take it out of this bin")
        self.update()
        super().hoverEnterEvent(event)

    def hoverLeaveEvent(self, event: Any) -> None:  # noqa: N802
        self.hovered = False
        self.update()
        super().hoverLeaveEvent(event)


def wire_path(kind: str, a: QPointF, b: QPointF, centre: QPointF) -> QPainterPath:
    """Hierarchy wires curve along the rings (out from the centre at each end); clone and smart wires
    bow towards the centre, so they read as crossing the map rather than as branches."""
    path = QPainterPath(a)
    va, vb = a - centre, b - centre
    ra, rb = math.hypot(va.x(), va.y()), math.hypot(vb.x(), vb.y())
    if kind in (R.BIN_EDGE, R.PLACE_EDGE, R.UNSORTED_EDGE):
        mid = (ra + rb) / 2
        ang_b = math.atan2(vb.y(), vb.x())
        ang_a = math.atan2(va.y(), va.x()) if ra > 1.0 else ang_b
        c1 = centre + QPointF(mid * math.cos(ang_a), mid * math.sin(ang_a))
        c2 = centre + QPointF(mid * math.cos(ang_b), mid * math.sin(ang_b))
        if rb < ra:  # a pinned child inside its parent: a plain curve
            c1, c2 = a + (b - a) * 0.33, a + (b - a) * 0.66
        path.cubicTo(c1, c2, b)
    else:
        middle = (a + b) / 2
        control = centre + (middle - centre) * 0.45
        path.quadTo(control, b)
    return path


# ---- The view --------------------------------------------------------------------------------------------

class MapView(QGraphicsView):
    def __init__(self, owner: "LibraryMap") -> None:
        super().__init__(owner.gscene, owner)
        self.owner = owner
        self.setRenderHint(QPainter.Antialiasing, True)
        self.setViewportUpdateMode(QGraphicsView.MinimalViewportUpdate)
        self.setDragMode(QGraphicsView.RubberBandDrag)
        self.setTransformationAnchor(QGraphicsView.AnchorUnderMouse)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setBackgroundBrush(BG)
        self.setAcceptDrops(True)
        self.setSceneRect(QRectF(-1e6, -1e6, 2e6, 2e6))
        self._pan: QPointF | None = None
        self.space = False

    # ---- Navigation (as the Node Editor's GraphView) ------------------------------------------

    def wheelEvent(self, event: Any) -> None:  # noqa: N802
        factor = 1.0015 ** event.angleDelta().y()
        scale = self.transform().m11() * factor
        if 0.01 <= scale <= 4.0:
            self.scale(factor, factor)
        self.viewport().update()

    def mousePressEvent(self, event: Any) -> None:  # noqa: N802
        empty = self.itemAt(event.position().toPoint()) is None
        if event.button() == Qt.MiddleButton or (event.button() == Qt.LeftButton and (
                self.space or (event.modifiers() & Qt.AltModifier and empty))):
            self._pan = event.position()
            self.setCursor(Qt.ClosedHandCursor)
            return
        if event.button() == Qt.LeftButton and self.owner.press(event):
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: Any) -> None:  # noqa: N802
        if self._pan is not None:
            delta = event.position() - self._pan
            self._pan = event.position()
            self.horizontalScrollBar().setValue(int(self.horizontalScrollBar().value() - delta.x()))
            self.verticalScrollBar().setValue(int(self.verticalScrollBar().value() - delta.y()))
            self.viewport().update()
            return
        if self.owner.move(event):
            return
        super().mouseMoveEvent(event)
        self.owner.dragged()

    def mouseReleaseEvent(self, event: Any) -> None:  # noqa: N802
        if self._pan is not None:
            self._pan = None
            self.unsetCursor()
            return
        super().mouseReleaseEvent(event)
        self.owner.release(event)

    def mouseDoubleClickEvent(self, event: Any) -> None:  # noqa: N802
        if self.owner.double_click(self.mapToScene(event.position().toPoint())):
            return
        super().mouseDoubleClickEvent(event)

    def contextMenuEvent(self, event: Any) -> None:  # noqa: N802
        self.owner.context_menu(self.mapToScene(event.pos()), event.globalPos())

    def event(self, event: Any) -> bool:
        if event.type() == event.Type.ShortcutOverride and self.owner.owns_key(event):
            event.accept()
            return True
        return super().event(event)

    def keyPressEvent(self, event: Any) -> None:  # noqa: N802
        if event.key() == Qt.Key_Space and not event.isAutoRepeat():
            self.space = True
            self.setCursor(Qt.OpenHandCursor)
            return
        if not self.owner.key(event):
            super().keyPressEvent(event)

    def keyReleaseEvent(self, event: Any) -> None:  # noqa: N802
        if event.key() == Qt.Key_Space and not event.isAutoRepeat():
            self.space = False
            self.unsetCursor()
            return
        super().keyReleaseEvent(event)

    # ---- Drops from the tree ----------------------------------------------------------------

    def _drop_target(self, event: Any) -> MapNode | None:
        return self.owner.target_at(self.mapToScene(event.position().toPoint()))

    def dragEnterEvent(self, event: Any) -> None:  # noqa: N802
        if library_items(event.mimeData()):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event: Any) -> None:  # noqa: N802
        if library_items(event.mimeData()) and self._drop_target(event) is not None:
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event: Any) -> None:  # noqa: N802
        target = self._drop_target(event)
        items = library_items(event.mimeData())
        if target is None or not items:
            event.ignore()
            return
        copy = bool(event.modifiers() & Qt.ControlModifier) or event.dropAction() == Qt.CopyAction
        event.acceptProposedAction()
        QTimer.singleShot(0, lambda: self.owner.drop_items(items, target.id, copy))

    def drawForeground(self, painter: QPainter, rect: QRectF) -> None:  # noqa: N802
        self.owner.paint_overlay(painter)


class LibraryMap(QWidget):
    """The Library Map tile."""

    KEYS = (Qt.Key_F, Qt.Key_A, Qt.Key_L, Qt.Key_M, Qt.Key_Backspace, Qt.Key_Delete, Qt.Key_Up)

    def __init__(self, ui: Any, api: Any, state: dict[str, Any] | None = None) -> None:
        super().__init__()
        self.ui = ui
        self.api = api
        state = state or {}
        self.focus_stack: list[str] = [str(f) for f in state.get("focus", []) if f]
        self.minimap = bool(state.get("minimap", False))
        self.items: dict[str, MapNode] = {}
        self.wires: list[MapWire] = []
        self.wires_of: dict[str, list[MapWire]] = {}
        self.layout_: R.Layout | None = None
        self.tree: R.LibraryTree | None = None
        self.keep: dict[str, tuple[float, float]] = {}
        self.keep_parents: dict[str, str] = {}
        self._syncing = False
        self._building = False
        self._framed = False
        self._press: dict[str, Any] | None = None
        self._menu_panel: Any = None
        self.on_error: Callable[[str], None] = self._toast_error
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(DEBOUNCE_MS)
        self._timer.timeout.connect(self.rebuild)

        self.gscene = QGraphicsScene(self)
        self.gscene.setItemIndexMethod(QGraphicsScene.BspTreeIndex)
        self.gscene.selectionChanged.connect(self._on_scene_selection)
        self.view = MapView(self)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self._toolbar())
        layout.addWidget(self.view, 1)
        self.message = QLabel("", self.view)
        self.message.setAlignment(Qt.AlignCenter)
        self.message.setStyleSheet("color: #8a93a3; background: transparent;")
        self.message.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.message.hide()
        self.rebuild()

    # ---- Toolbar ---------------------------------------------------------------------------

    def _button(self, text: str, tip: str, fn: Callable[[], Any]) -> QToolButton:
        button = QToolButton(self)
        button.setText(text)
        button.setToolTip(tip)
        button.setAutoRaise(True)
        button.setFocusPolicy(Qt.NoFocus)
        button.clicked.connect(lambda _c=False: fn())
        return button

    def _toolbar(self) -> QWidget:
        bar = QWidget(self)
        row = QHBoxLayout(bar)
        row.setContentsMargins(4, 2, 4, 2)
        row.setSpacing(2)
        self.up_button = self._button("Up", "Back up a level (Backspace)", self.go_up)
        row.addWidget(self.up_button)
        self.crumbs = QLabel("", bar)
        self.crumbs.setStyleSheet("color: #aeb4bf; padding-left: 4px;")
        row.addWidget(self.crumbs, 1)
        row.addWidget(self._button("Frame", "Frame everything (A); F frames the selection", self.frame))
        row.addWidget(self._button("Lay Out", "Lay the map out again, clearing what you placed by hand (L)",
                                   self.relayout))
        row.addWidget(self._button("Minimap", "Show or hide the overview (M)", self.toggle_minimap))
        return bar

    def _update_crumbs(self) -> None:
        names = ["Library"]
        try:
            store = self.api.store
            names += [(store.get_bin(f) or {}).get("name", "?") for f in self.focus_stack]
        except CommandError:
            pass
        self.crumbs.setText("  ›  ".join(names))
        self.up_button.setEnabled(bool(self.focus_stack))

    def save_state(self) -> dict[str, Any]:
        return {"focus": list(self.focus_stack), "minimap": self.minimap}

    # ---- Library -------------------------------------------------------------------------

    @property
    def focus(self) -> str | None:
        return self.focus_stack[-1] if self.focus_stack else None

    def lib(self) -> Any:
        return self.ui.service("library_ui") if self.ui is not None else None

    def thumbnail(self, board_id: str, file: str) -> bytes | None:
        lib = self.lib()
        try:
            return lib.thumbnail(board_id, file) if lib is not None else None
        except Exception:  # noqa: BLE001
            return None

    def _toast_error(self, text: str) -> None:
        lib = self.lib()
        if lib is not None:
            lib.error(text)
        else:
            log.warning("%s", text)

    def store(self) -> Any:
        try:
            return self.api.store
        except CommandError as exc:
            self.message.setText(f"The board library isn't available:\n{exc}")
            return None

    def writable(self) -> bool:
        store = self.store()
        return store is not None and not store.read_only

    def pin_key(self, node: str) -> str:
        return node if self.focus is None else f"{self.focus}:{node}"

    def pins(self, store: Any) -> dict[str, tuple[float, float]]:
        prefix = f"{self.focus}:" if self.focus else None
        result = {}
        for key, pos in store.get_map_pos().items():
            if prefix is None and ":" not in key:
                result[key] = pos
            elif prefix is not None and key.startswith(prefix):
                result[key[len(prefix):]] = pos
        return result

    def centre(self) -> QPointF:
        root = self.items.get(self.layout_.root) if self.layout_ is not None else None
        return root.pos() if root is not None else QPointF(0, 0)

    # ---- Building ----------------------------------------------------------------------------

    def schedule(self) -> None:
        self._timer.start()

    def rebuild(self) -> None:
        self._timer.stop()
        store = self.store()
        if store is None:
            self._clear()
            self.message.show()
            self._place_message()
            return
        self.message.hide()
        if self.focus is not None and store.get_bin(self.focus) is None:
            self.focus_stack = [f for f in self.focus_stack if store.get_bin(f) is not None]
            self.keep.clear()
        tree = R.build_tree(store, getattr(self.api, "smart_matches", None))
        if self.focus is not None and tree.kind(self.focus) != "bin":
            self.focus_stack.clear()
        pins = self.pins(store)
        result = R.layout(tree, SIZES, store.folded(), self.focus, pins, self.keep, self.keep_parents)
        self.tree, self.layout_ = tree, result
        bins = {row["id"]: row for row in store.bins()}
        shown_boards = [n for n, k in result.kinds.items() if k == "board"]
        boards = self._board_rows(store, shown_boards)
        self._building = True
        try:
            for node in [n for n in self.items if n not in result.kinds or self.items[n].kind != result.kinds[n]]:
                self.gscene.removeItem(self.items.pop(node))
            for wire in self.wires:
                self.gscene.removeItem(wire)
            self.wires, self.wires_of = [], {}
            for node, kind in result.kinds.items():
                item = self.items.get(node)
                if item is None:
                    item = MapNode(self, node, kind)
                    self.gscene.addItem(item)
                    self.items[node] = item
                self._describe(item, node, kind, result, bins, boards)
                item.pinned = node in pins
                x, y = result.positions[node]
                item.setPos(x, y)
            for edge in result.edges:
                src, dst = self.items.get(edge.src), self.items.get(edge.dst)
                if src is None or dst is None:
                    continue
                wire = MapWire(self, edge, src, dst)
                if edge.kind == R.SMART_EDGE:
                    wire.color = QColor(src.color)
                elif edge.kind == R.UNSORTED_EDGE:
                    wire.color = QColor(UNSORTED_COLOR)
                elif edge.kind == R.CLONE_EDGE:
                    wire.color = QColor(CLONE_WIRE)
                self.gscene.addItem(wire)
                self.wires.append(wire)
                self.wires_of.setdefault(edge.src, []).append(wire)
                self.wires_of.setdefault(edge.dst, []).append(wire)
        finally:
            self._building = False
        self.keep = {n: (i.pos().x(), i.pos().y()) for n, i in self.items.items()}
        self.keep_parents = dict(result.parent)
        self._update_crumbs()
        self.sync_selection(self.api.selection)
        if not self._framed and self.view.viewport().width() > 0:
            self._framed = True
            QTimer.singleShot(0, self.frame)

    def _board_rows(self, store: Any, ids: list[str]) -> dict[str, dict[str, Any]]:
        rows: dict[str, dict[str, Any]] = {}
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            marks = ",".join("?" * len(chunk))
            for row in store.conn.execute(f"SELECT id, name, path, missing FROM boards WHERE id IN ({marks})", chunk):
                rows[row[0]] = {"id": row[0], "name": row[1], "path": row[2], "missing": row[3]}
        return rows

    def _describe(self, item: MapNode, node: str, kind: str, result: R.Layout, bins: dict[str, dict[str, Any]],
                  boards: dict[str, dict[str, Any]]) -> None:
        folded = node in result.folded
        hidden = result.hidden.get(node, 0)
        more = result.more.get(node, 0)
        if kind == "board":
            row = boards.get(node, {})
            file = None
            if row and not row.get("missing"):
                path = self.api.resolve(row.get("path", ""))
                file = str(path) if path is not None else None
            item.set_info(row.get("name") or node[:8], QColor(BIN_COLOR), missing=bool(row.get("missing")), file=file,
                          place="library" if self.api.is_own(file) else "file")
        elif kind == "unsorted":
            title = "Unsorted" + (f" ({self.tree.unsorted_total})" if self.tree and not folded else "")
            item.set_info(title, QColor(UNSORTED_COLOR), folded=folded, foldable=True, hidden=hidden, more=more)
        elif node == R.ROOT:
            item.set_info("Library", QColor(ROOT_COLOR))
        else:
            row = bins.get(node, {})
            default = SMART_COLOR if kind == "smart" else (ROOT_COLOR if kind == "root" else BIN_COLOR)
            foldable = kind == "bin" and bool(self.tree.sub_bins.get(node) or self.tree.boards_in.get(node))
            item.set_info(row.get("name", "?"), _color(row.get("color"), default), icon=row.get("icon") or "",
                          folded=folded, foldable=foldable, hidden=hidden, more=more)

    def _clear(self) -> None:
        self.gscene.clear()
        self.items.clear()
        self.wires, self.wires_of = [], {}
        self.layout_ = None

    def _place_message(self) -> None:
        self.message.setGeometry(self.view.rect())

    def resizeEvent(self, event: Any) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._place_message()
        if not self._framed and self.items:
            self._framed = True
            QTimer.singleShot(0, self.frame)

    def nodes_moved(self, nodes: Any) -> None:
        """Bend the wires of nodes that moved (every wire when the centre moved)."""
        nodes = set(nodes)
        if self.layout_ is not None and self.layout_.root in nodes:
            wires = self.wires
        else:
            wires = list({id(w): w for n in nodes for w in self.wires_of.get(n, ())}.values())
        for wire in wires:
            wire.update_path()

    def dragged(self) -> None:
        """After the view moved the dragged nodes."""
        if self._press is not None and self._press.get("start"):
            self.nodes_moved(self._press["start"])

    # ---- Selection shared with the tree ------------------------------------------------------

    def selected_nodes(self) -> list[MapNode]:
        return [i for i in self.gscene.selectedItems() if isinstance(i, MapNode)]

    def selected_wires(self) -> list[MapWire]:
        return [i for i in self.gscene.selectedItems() if isinstance(i, MapWire)]

    def _on_scene_selection(self) -> None:
        if self._syncing or self._building:
            return
        ids = [i.id for i in self.selected_nodes() if i.kind in ("board", "bin", "smart")
               or (i.kind == "root" and i.id != R.ROOT)]
        if ids or not self.selected_wires():
            self._syncing = True
            try:
                self.api.select(ids)
            finally:
                self._syncing = False

    def sync_selection(self, ids: list[str] | None) -> None:
        """Select the nodes of ``ids`` (from ``library.selection``), without echoing it back."""
        if self._syncing:
            return
        wanted = set(ids or ())
        self._syncing = True
        try:
            for node, item in self.items.items():
                on = node in wanted
                if item.isSelected() != on:
                    item.setSelected(on)
        finally:
            self._syncing = False
        self.viewport_update()

    def viewport_update(self) -> None:
        self.view.viewport().update()

    # ---- Mouse --------------------------------------------------------------------------------

    def node_at(self, scene_pos: QPointF, exclude: set[str] | frozenset[str] = frozenset()) -> MapNode | None:
        for item in self.gscene.items(scene_pos):
            if isinstance(item, MapNode) and item.id not in exclude:
                return item
        return None

    def target_at(self, scene_pos: QPointF, exclude: set[str] | frozenset[str] = frozenset()) -> MapNode | None:
        """A node things can be dropped on: a bin, the root, Unsorted or a smart bin (it refuses)."""
        item = self.node_at(scene_pos, exclude)
        return item if item is not None and item.kind != "board" else None

    def press(self, event: Any) -> bool:
        scene_pos = self.view.mapToScene(event.position().toPoint())
        item = self.node_at(scene_pos)
        self._press = None
        if item is None:
            return False
        local = item.mapFromScene(scene_pos)
        button = item.fold_rect()
        if button is not None and button.adjusted(-3, -3, 3, 3).contains(local):
            self.toggle_fold(item.id)
            return True
        more = item.more_rect()
        if more is not None and more.contains(local):
            self.show_more(item.id, event.globalPosition().toPoint())
            return True
        self._press = {"item": item, "scene": scene_pos, "start": None, "moved": False, "external": False}
        return False

    def move(self, event: Any) -> bool:
        press = self._press
        if press is None or not (event.buttons() & Qt.LeftButton):
            return False
        if press["start"] is None:
            press["start"] = {i.id: QPointF(i.pos()) for i in self.selected_nodes() or [press["item"]]}
        press["moved"] = True
        if not self.view.viewport().rect().contains(event.position().toPoint()) and not press["external"]:
            boards = [i for i in self.selected_nodes() if i.kind in ("board", "bin", "smart")]
            if any(i.kind == "board" for i in boards):
                press["external"] = True
                self._restore(press)
                self.start_external_drag(boards)
                self._press = None
                return True
        return False

    def _restore(self, press: dict[str, Any]) -> None:
        self._building = True
        try:
            for node, pos in (press.get("start") or {}).items():
                if node in self.items:
                    self.items[node].setPos(pos)
        finally:
            self._building = False
        self.nodes_moved(press.get("start") or {})

    def release(self, event: Any) -> None:
        press, self._press = self._press, None
        if press is None or not press["moved"] or not press["start"]:
            return
        moved = [n for n, pos in press["start"].items() if n in self.items and self.items[n].pos() != pos]
        if not moved:
            return
        scene_pos = self.view.mapToScene(event.position().toPoint())
        target = self.target_at(scene_pos, exclude=set(moved))
        copy = bool(event.modifiers() & Qt.ControlModifier)
        if target is not None:
            self._restore(press)
            self.drop_nodes(moved, target.id, copy)
        else:
            self.pin(moved)

    def double_click(self, scene_pos: QPointF) -> bool:
        item = self.node_at(scene_pos)
        if item is None:
            return False
        if item.kind == "board":
            board = item.id
            QTimer.singleShot(0, lambda: self._run("library.open", board))  # after the click
            return True
        if item.kind == "bin":
            self.focus_on(item.id)
            return True
        if item.kind == "root" and self.focus_stack:
            self.go_up()
            return True
        if item.kind == "unsorted":
            self.toggle_fold(item.id)
            return True
        return False

    # ---- Actions ------------------------------------------------------------------------------

    def _run(self, command: str, *args: Any) -> Any:
        if self.ui is not None:
            return self.ui.app.run_command(command, *args)
        return self.api.session.run(command, *args)

    def _batch(self, label: str, work: Callable[[Any], Any]) -> bool:
        store = self.store()
        if store is None:
            return False
        try:
            with store.batch(label):
                work(store)
            return True
        except (LibraryError, CommandError) as exc:
            self.on_error(str(exc))
            return False

    def source_bin(self, board: str) -> str | None:
        """The bin a board node hangs from on the map (None: Unsorted)."""
        if self.layout_ is None or self.tree is None:
            return None
        parent = self.layout_.parent.get(board)
        return parent if parent in self.tree.bins else None

    def drop_nodes(self, nodes: list[str], target: str, copy: bool = False) -> bool:
        """Map nodes dropped on ``target``: as the tree's drops (boards move from the bin they hang
        from, or clone with ``copy``; bins move)."""
        kinds = self.layout_.kinds if self.layout_ is not None else {}
        items = [{"kind": "board" if kinds.get(n) == "board" else "bin", "id": n,
                  "from": self.source_bin(n) if kinds.get(n) == "board" else None}
                 for n in nodes if kinds.get(n) in ("board", "bin", "smart")]
        return self.drop_items(items, target, copy)

    def drop_items(self, items: list[dict[str, Any]], target: str, copy: bool = False) -> bool:
        if not items:
            return False
        kind = self.tree.kind(target) if self.tree is not None else "bin"
        if self.layout_ is not None and target == self.layout_.root and target != R.ROOT:
            kind = "bin"  # the focused bin
        boards = [i for i in items if i["kind"] == "board"]
        bins = [i for i in items if i["kind"] == "bin"]
        label = "Place boards" if copy else ("Move bins" if bins and not boards else "Move boards")

        def work(store: Any) -> None:
            if kind == "bin":
                for item in boards:
                    source = item.get("from")
                    if copy or source is None:
                        store.place(item["id"], target)
                    elif source != target:
                        store.move(item["id"], source, target)
                for item in bins:
                    if item["id"] != target:
                        store.move_bin(item["id"], target)
            elif kind == "smart":
                raise LibraryError("A smart bin fills itself from its search: boards and bins can't be put in it")
            elif kind == "unsorted" and not copy:
                for item in boards:
                    if item.get("from"):
                        store.unplace(item["id"], item["from"])
            elif kind == "root":
                for item in bins:
                    store.move_bin(item["id"], None)

        changed = self._batch(label, work)
        if changed:
            self.rebuild()
        return changed

    def pin(self, nodes: list[str]) -> None:
        """Keep these nodes where they are now (``map_pos``)."""
        positions = {n: self.items[n].pos() for n in nodes if n in self.items}
        if not positions or not self.writable():
            for n, pos in positions.items():
                self.keep[n] = (pos.x(), pos.y())
            return
        self._batch("Move map node", lambda s: [s.set_map_pos(self.pin_key(n), p.x(), p.y())
                                                for n, p in positions.items()])
        for n, pos in positions.items():
            self.keep[n] = (pos.x(), pos.y())
            self.items[n].pinned = True
            self.items[n].update()

    def delete_wires(self, wires: list[MapWire] | None = None) -> int:
        """Take the boards of these placement wires out of their bins (the last one: to Unsorted)."""
        pairs = [(w.edge.dst, w.edge.src) for w in (wires if wires is not None else self.selected_wires())
                 if w.edge.kind in R.PLACEMENT_EDGES]
        if not pairs:
            return 0
        if self._batch("Remove from bin", lambda s: [s.unplace(board, bin_id) for board, bin_id in pairs]):
            self.rebuild()
            return len(pairs)
        return 0

    def toggle_fold(self, node: str, fold: bool | None = None) -> None:
        if self.layout_ is None or node not in self.layout_.kinds:
            return
        if fold is None:
            fold = node not in self.layout_.folded
        depth = 1 if node == R.UNSORTED else self.layout_.depth.get(node, 1)
        rows = R.fold_rows(node, depth, fold)
        if self._batch("Fold bin" if fold else "Unfold bin", lambda s: [s.set_folded(r, on) for r, on in rows]):
            self.rebuild()

    def focus_on(self, bin_id: str) -> None:
        if self.tree is not None and self.tree.kind(bin_id) != "bin":
            return
        if bin_id == self.focus:
            return
        self.focus_stack.append(bin_id)
        self._refocus()

    def go_up(self) -> None:
        if not self.focus_stack:
            return
        self.focus_stack.pop()
        self._refocus()

    def _refocus(self) -> None:
        self.keep.clear()
        self.keep_parents.clear()
        self.rebuild()
        self.frame()

    def relayout(self) -> None:
        """Lay out again: clear the pins of this level and what was kept on screen."""
        store = self.store()
        if store is not None and not store.read_only:
            keys = [self.pin_key(n) for n in self.pins(store)]
            if keys:
                self._batch("Lay out map again", lambda s: s.clear_map_pos(keys))
        self.keep.clear()
        self.keep_parents.clear()
        self.rebuild()
        self.frame()

    def toggle_minimap(self) -> None:
        self.minimap = not self.minimap
        self.viewport_update()

    def frame(self, nodes: list[str] | None = None) -> None:
        items = [self.items[n] for n in (nodes or []) if n in self.items] or list(self.items.values())
        if not items:
            return
        rect = QRectF()
        for item in items:
            rect = rect.united(item.sceneBoundingRect())
        rect = rect.adjusted(-60, -60, 60, 60)
        self.view.fitInView(rect, Qt.KeepAspectRatio)
        scale = self.view.transform().m11()
        if scale > 1.5:
            self.view.resetTransform()
            self.view.scale(1.5, 1.5)
            self.view.centerOn(rect.center())
        elif scale < 0.01:
            self.view.resetTransform()
            self.view.scale(0.01, 0.01)
            self.view.centerOn(rect.center())
        self.viewport_update()

    def frame_selection(self) -> None:
        self.frame([i.id for i in self.selected_nodes()])

    def undo(self) -> None:
        label = self._run("library.undo")
        if self.ui is not None:
            self.ui.status(f"Library: undid {label}" if label else "Library: nothing to undo")

    # ---- "+N more" ----------------------------------------------------------------------------

    def rest_of(self, node: str) -> tuple[list[dict[str, Any]], int]:
        """The boards a smart bin (or Unsorted) holds beyond its wires: (up to POPUP_LIMIT rows, all)."""
        store = self.store()
        if store is None or self.tree is None:
            return [], 0
        if node == R.UNSORTED:
            shown = len(self.tree.unsorted)
            total = store.unsorted_count(days=None)
            rows = store.unsorted(limit=POPUP_LIMIT, offset=shown, days=None)
            return rows, max(0, total - shown)
        matches = getattr(self.api, "smart_matches", None)
        if matches is None:
            return [], 0
        shown = len(self.tree.smart.get(node, ([], 0))[0])
        try:
            ids, total = matches(node, shown + POPUP_LIMIT)
        except Exception as exc:  # noqa: BLE001
            self.on_error(str(exc))
            return [], 0
        rows = [store.get_board(b) for b in list(ids)[shown:]]
        return [r for r in rows if r], max(0, int(total) - shown)

    def build_more_menu(self, node: str) -> QMenu:
        menu = QMenu(self)
        rows, total = self.rest_of(node)
        for row in rows:
            action = menu.addAction(row.get("name") or row["id"][:8], lambda b=row["id"]: self.pick(b))
            action.setData(row["id"])
            if row.get("missing"):
                action.setToolTip("Missing")
        if total > len(rows):
            menu.addSeparator()
            menu.addAction(f"…and {total - len(rows)} more (search in the Library)").setEnabled(False)
        if not rows:
            menu.addAction("Nothing more").setEnabled(False)
        return menu

    def show_more(self, node: str, global_pos: Any) -> None:
        self.build_more_menu(node).exec(global_pos)

    def pick(self, board: str) -> None:
        """A board picked from a "+N more" list: select it (the Library panel shows it)."""
        lib = self.lib()
        if lib is not None and self.ui is not None and not self.ui.app.panels.is_shown("library"):
            lib.show_board(board)
        else:
            self.api.select([board])
        if board in self.items:
            self.frame([board])

    # ---- Drag out to a canvas -------------------------------------------------------------------

    def drag_mime(self, nodes: list[MapNode]) -> QMimeData:
        """The tree's drag (``LIBRARY_MIME`` plus the boards' files as text) for these nodes."""
        items, lines = [], []
        store = self.store()
        for node in nodes:
            kind = "board" if node.kind == "board" else "bin"
            items.append({"kind": kind, "id": node.id, "from": self.source_bin(node.id) if kind == "board" else None,
                          "name": node.title})
            if kind == "board":
                row = store.get_board(node.id) if store is not None else None
                file = self.api.resolve(row["path"]) if row else None
                lines.append(file.as_posix() if file is not None else node.title)
        mime = QMimeData()
        mime.setData(LIBRARY_MIME, json.dumps({"items": items}).encode("utf-8"))
        mime.setText("\n".join(lines) or " ".join(i["name"] for i in items))
        return mime

    def start_external_drag(self, nodes: list[MapNode]) -> None:
        drag = QDrag(self.view)
        drag.setMimeData(self.drag_mime(nodes))
        try:
            from .ui import _drag_pixmap

            label = nodes[0].title if len(nodes) == 1 else _plural(len(nodes), "item")
            drag.setPixmap(_drag_pixmap(self.view, label))
        except Exception:  # noqa: BLE001
            pass
        drag.exec(Qt.MoveAction | Qt.CopyAction, Qt.MoveAction)

    # ---- Context menu ---------------------------------------------------------------------------

    def _panel(self) -> Any:
        lib = self.lib()
        if lib is None:
            return None
        if lib.panels:
            return lib.panels[0]
        if self._menu_panel is None:
            from .ui import LibraryPanel

            self._menu_panel = LibraryPanel(lib)  # never shown: it only builds the tree's menu
            self._menu_panel.setParent(self, Qt.Widget)
            self._menu_panel.hide()
        return self._menu_panel

    def tree_nodes(self, items: list[MapNode]) -> list[Node]:
        """Tree rows standing in for map nodes, for the tree's menu (a board's parent is the bin it
        hangs from here, so Remove from Bin takes it out of that one)."""
        store = self.store()
        nodes = []
        for item in items:
            if item.kind == "board":
                parent_id = self.source_bin(item.id)
                parent = Node("bin", parent_id) if parent_id else Node("unsorted")
                row = (store.get_board(item.id) if store is not None else None) or {"name": item.title}
                nodes.append(Node("board", item.id, parent, row))
            elif item.kind in ("bin", "smart") or (item.kind == "root" and item.id != R.ROOT):
                row = (store.get_bin(item.id) if store is not None else None) or {"name": item.title}
                nodes.append(Node("bin", item.id, None, row))
            elif item.kind == "unsorted":
                nodes.append(Node("unsorted"))
        return nodes

    def build_menu(self, items: list[MapNode]) -> QMenu:
        panel = self._panel()
        nodes = self.tree_nodes(items)
        if panel is not None:
            menu = panel.build_menu(nodes)
            for action in menu.actions():  # the tree edits names in place; here, ask for one
                if action.text() == "Rename" and len(items) == 1:
                    action.triggered.disconnect()
                    action.triggered.connect(lambda _c=False, i=items[0]: self.rename(i))
        else:
            menu = QMenu(self)
            boards = [i for i in items if i.kind == "board"]
            if boards:
                menu.addAction("Open", lambda: self._run("library.open", boards[0].id))
                menu.addAction("Import into Board", lambda: self._run("library.import_into", boards[0].id))
                held = [w for i in boards for w in self.wires_of.get(i.id, ())
                        if w.edge.kind == R.PLACE_EDGE and w.dst is i]
                if held:
                    menu.addAction("Remove from Bin", lambda: self.delete_wires(held))
        first = items[0] if items else None
        menu.addSeparator()
        if first is not None and first.kind == "bin":
            menu.addAction("Focus", lambda: self.focus_on(first.id))
        if first is not None and first.foldable:
            menu.addAction("Unfold" if first.folded else "Fold", lambda: self.toggle_fold(first.id))
        if self.focus_stack:
            menu.addAction("Up a Level", self.go_up)
        menu.addAction("Lay Out Again", self.relayout).setShortcut(QKeySequence("L"))
        return menu

    def rename(self, item: MapNode) -> None:
        name = self._run("ui.prompt_dialog", "Name:", "Rename", item.title)
        if not name or not name.strip():
            return
        if item.kind == "board":
            self._run("library.board_set", item.id, name.strip())
        else:
            self._run("library.bin_set", item.id, name.strip())

    def context_menu(self, scene_pos: QPointF, global_pos: Any) -> None:
        item = self.node_at(scene_pos)
        if item is not None and not item.isSelected():
            self.gscene.clearSelection()
            item.setSelected(True)
        items = self.selected_nodes() if item is not None else []
        self.build_menu(items).exec(global_pos)

    # ---- Keys -----------------------------------------------------------------------------------

    def owns_key(self, event: Any) -> bool:
        mods = event.modifiers() & ~Qt.KeypadModifier
        if event.matches(QKeySequence.Undo):
            return True
        return event.key() in self.KEYS and mods in (Qt.NoModifier, Qt.ShiftModifier)

    def key(self, event: Any) -> bool:
        if event.matches(QKeySequence.Undo):
            self.undo()
            return True
        mods = event.modifiers() & ~Qt.KeypadModifier
        if mods not in (Qt.NoModifier, Qt.ShiftModifier):
            return False
        k = event.key()
        if k == Qt.Key_F:
            self.frame_selection()
        elif k == Qt.Key_A:
            self.frame()
        elif k == Qt.Key_L:
            self.relayout()
        elif k == Qt.Key_M:
            self.toggle_minimap()
        elif k in (Qt.Key_Backspace, Qt.Key_Up):
            self.go_up()
        elif k == Qt.Key_Delete:
            self.delete_wires()
        else:
            return False
        return True

    # ---- Minimap ----------------------------------------------------------------------------------

    def paint_overlay(self, painter: QPainter) -> None:
        if not self.minimap or not self.items:
            return
        view = self.view
        bounds = QRectF()
        for item in self.items.values():
            bounds = bounds.united(item.sceneBoundingRect())
        if bounds.isEmpty():
            return
        painter.save()
        painter.resetTransform()
        box = QRectF(0, 0, 180, 140)
        box.moveBottomRight(QPointF(view.viewport().width() - 10, view.viewport().height() - 10))
        painter.setPen(QPen(QColor(255, 255, 255, 50), 1))
        painter.setBrush(QColor(20, 24, 32, 220))
        painter.drawRoundedRect(box, 6, 6)
        scale = min((box.width() - 12) / bounds.width(), (box.height() - 12) / bounds.height())
        ox = box.left() + 6 + (box.width() - 12 - bounds.width() * scale) / 2
        oy = box.top() + 6 + (box.height() - 12 - bounds.height() * scale) / 2

        def to_map(r: QRectF) -> QRectF:
            return QRectF(ox + (r.left() - bounds.left()) * scale, oy + (r.top() - bounds.top()) * scale,
                          max(1.5, r.width() * scale), max(1.5, r.height() * scale))

        painter.setPen(Qt.NoPen)
        for item in self.items.values():
            painter.setBrush(SELECTED if item.isSelected() else (MISSING if item.missing else item.color))
            painter.drawRect(to_map(item.sceneBoundingRect()))
        visible = view.mapToScene(view.viewport().rect()).boundingRect()
        painter.setBrush(Qt.NoBrush)
        painter.setPen(QPen(QColor(255, 255, 255, 160), 1))
        painter.drawRect(to_map(visible).intersected(box))
        painter.restore()


# ---- Registration ----------------------------------------------------------------------------------------

def activate_map_ui(ui: Any, api: Any) -> list[LibraryMap]:
    """Register the Library Map view type, its events and its Window menu entry."""
    from pixelref.plugin_api.ui import ViewType

    maps: list[LibraryMap] = []

    def make(_tile: str, state: dict[str, Any]) -> LibraryMap:
        view = LibraryMap(ui, api, state)
        maps.append(view)
        return view

    def dispose(widget: Any) -> None:
        if widget in maps:
            maps.remove(widget)

    def changed(_event: Any) -> None:
        for view in list(maps):
            view.schedule()

    def selection(event: Any) -> None:
        ids = list((event.payload or {}).get("ids", []))
        for view in list(maps):
            view.sync_selection(ids)

    ui.view_type(ViewType(id=VIEW, title="Library Map", icon="nodes", factory=make, dispose=dispose,
                          save_state=lambda w: w.save_state(), placement="split", min_width=280, min_height=200))
    ui.on("library.changed", changed)
    ui.on("library.selection", selection)
    ui.provide_service("library_maps", maps)

    def open_map() -> str | None:
        """Open the Library Map (or focus it when it is open)."""
        tiles = ui.wm.tiles_of_type(VIEW)
        if tiles:
            ui.app.run_command("wm.focus", tile=tiles[0])
            return tiles[0]
        return ui.app.run_command("wm.open_view", VIEW)

    ui.command("open_map", open_map, label=None, undoable=False, echo=False)
    ui.action("library.open_map", "library.open_map", "Library Map", icon="nodes", category="Window",
              keywords="library map node graph bins boards mind map radial")
    ui.menu("canvas", "library.open_map", path="Window", group="window.extras", order=31)
    return maps
