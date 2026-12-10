"""The scope node on the canvas: its item, its resize handles, and keeping it up to date.

The item draws a header (the scope's mode and what it shows) over a ``ScopePainter``. What it
draws is computed here, not stored: after document changes (a link drawn or deleted, a crop,
a mode change) and colour-management changes, every scope node looks up its linked images
again, and recomputes only when their pixels or its own settings changed.
"""

from __future__ import annotations

import weakref
from typing import Any

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen, QTransform
from PySide6.QtWidgets import QGraphicsItem

from pixelref.plugin_api.ui import NodeItemMixin

from . import analysis
from .nodes import DEFAULT_SIZE, MIN_SIZE, MODE_CHOICES, TYPE, linked_images, options
from .widgets import MODES, ScopePainter, Samples, compute

HEADER = 22.0
RADIUS = 6.0
ACCENT = QColor("#e07bd0")
HEADER_BG = QColor("#1b2029")
HEADER_TEXT = QColor("#d5e8ff")
FRAME_RATE = 15  # scope refreshes a second at most, while linked sequences and movies play
LIVE_ATTRS = frozenset({"size", "mode", "histogram_style", "waveform_style", "zoom", "skin_line", "wide_gamuts", "xy_source", "title"})
EMPTY_MESSAGE = "Link an image, sequence or movie\nto this scope (the link tool, W)"
CORNERS = ("tl", "tr", "br", "bl")
EDGES = ("tm", "mr", "bm", "ml")


def _handle_points(r: QRectF) -> dict[str, QPointF]:
    cx, cy = r.center().x(), r.center().y()
    return {"tl": r.topLeft(), "tr": r.topRight(), "br": r.bottomRight(), "bl": r.bottomLeft(),
            "tm": QPointF(cx, r.top()), "bm": QPointF(cx, r.bottom()), "ml": QPointF(r.left(), cy),
            "mr": QPointF(r.right(), cy)}


class ScopeNodeItem(NodeItemMixin, QGraphicsItem):
    """One scope node: a header and the scope, drawn from data the controller gives it."""

    def __init__(self, node_name: str, on_change: Any = None) -> None:
        super().__init__()
        self._init_node(node_name, TYPE, None)
        self.setFlag(QGraphicsItem.ItemIsSelectable, True)
        self.setFlag(QGraphicsItem.ItemIsMovable, True)
        self.setFlag(QGraphicsItem.ItemSendsGeometryChanges, True)
        self.attrs: dict[str, Any] = {}
        self._size = QPointF(*DEFAULT_SIZE)
        self.scope = ScopePainter()
        self.scope.message = "…"
        self.header = ""
        self.signature: Any = None  # of what it shows (the controller skips unchanged scopes)
        self._on_change = on_change

    # ---- Data ------------------------------------------------------------------------------------

    def apply_attrs(self, attrs: dict[str, Any]) -> None:
        self.prepareGeometryChange()
        self.attrs = dict(attrs)
        size = attrs.get("size", DEFAULT_SIZE)
        self._size = QPointF(max(MIN_SIZE[0], float(size[0])), max(MIN_SIZE[1], float(size[1])))
        self.update()

    def update_live_attrs(self, attrs: dict[str, Any]) -> None:
        """A mode, style or size change: keep the item (and what it computed), recompute soon."""
        self.apply_attrs(attrs)
        if self._on_change is not None:
            self._on_change()

    def set_scope(self, signature: Any, data: dict[str, Any], message: str, header: str) -> None:
        self.signature = signature
        self.scope.set(str(self.attrs.get("mode", "histogram")), options(self.attrs), data, message)
        self.header = header
        self.update()

    def mode(self) -> str:
        mode = str(self.attrs.get("mode", "histogram"))
        return mode if mode in MODE_CHOICES else "histogram"

    # ---- Geometry ----------------------------------------------------------------------------------

    def set_scope_size(self, width: float, height: float) -> None:
        self.prepareGeometryChange()
        self._size = QPointF(max(MIN_SIZE[0], float(width)), max(MIN_SIZE[1], float(height)))
        self.update()
        self._notify_moved()

    def commit_values(self) -> dict[str, Any]:
        values = self.transform_attrs()
        values["size"] = [round(self._size.x(), 3), round(self._size.y(), 3)]
        return values

    def content_rect(self) -> QRectF:
        return QRectF(0.0, 0.0, self._size.x(), self._size.y())

    def boundingRect(self) -> QRectF:  # noqa: N802
        return self.content_rect().adjusted(-1.0, -1.0, 1.0, 1.0)

    def shape(self) -> QPainterPath:
        path = QPainterPath()
        path.addRoundedRect(self.content_rect(), RADIUS, RADIUS)
        return path

    def itemChange(self, change: Any, value: Any) -> Any:  # noqa: N802
        if change == QGraphicsItem.ItemPositionHasChanged:
            self._notify_moved()
        return super().itemChange(change, value)

    # ---- Painting ----------------------------------------------------------------------------------

    def paint_content(self, painter: QPainter, _option: Any, widget: Any = None) -> None:
        rect = self.content_rect()
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, True)
        clip = QPainterPath()
        clip.addRoundedRect(rect, RADIUS, RADIUS)
        painter.setClipPath(clip)
        header = QRectF(rect.left(), rect.top(), rect.width(), HEADER)
        painter.fillRect(header, HEADER_BG)
        painter.fillRect(QRectF(rect.left(), rect.top(), 3.0, HEADER), ACCENT)
        font = QFont(painter.font())
        font.setBold(True)
        painter.setFont(font)
        painter.setPen(HEADER_TEXT)
        text = painter.fontMetrics().elidedText(self.header or dict(MODES)[self.mode()], Qt.ElideRight,
                                                int(header.width() - 16))
        painter.drawText(header.adjusted(10, 0, -6, 0), Qt.AlignVCenter | Qt.AlignLeft, text)
        font.setBold(False)
        painter.setFont(font)
        self.scope.mode = self.mode()  # a mode change shows at once in the header; data follows
        if self.scope.data and self.scope.data.get("_mode") != self.scope.mode:
            self.scope.data = {}
        self.scope.paint(painter, QRectF(rect.left(), header.bottom(), rect.width(), rect.height() - HEADER))
        painter.setClipping(False)
        painter.setPen(QPen(QColor(255, 255, 255, 40), 1.0))
        painter.setBrush(Qt.NoBrush)
        painter.drawRoundedRect(rect.adjusted(0.5, 0.5, -0.5, -0.5), RADIUS, RADIUS)
        painter.restore()


class ScopeHandles:
    """Gizmo provider: the corner and edge handles resize a scope instead of scaling it."""

    node_type = TYPE
    labels = {"scope_resize": "Resize scope"}

    def build(self, gizmo: Any, view: Any, item: Any, g: dict[str, Any]) -> None:
        st = item.sceneTransform()
        for name, point in _handle_points(item.content_rect()).items():
            g["handles_vp"][name] = view.to_viewport(st.map(point))
        return None

    def start(self, gizmo: Any, handle: str, g: dict[str, Any], item: Any) -> str | None:
        return "scope_resize" if handle in CORNERS + EDGES else None

    def drag(self, gizmo: Any, op: dict[str, Any], m: QPointF, modifiers: Any, view: Any) -> None:
        item, s0, l0, _parent_inv, _rotation = op["targets"][0]
        start = op["start_rect"]
        local = s0.inverted()[0].map(m)
        handle = op["handle"]
        # The opposite side stays put; the dragged side stops at the minimum size (no flipping).
        left, top, right, bottom = start.left(), start.top(), start.right(), start.bottom()
        if handle[1] == "l":  # handles are named row + column: tl, tm, tr, ml, mr, bl, bm, br
            left = min(local.x(), right - MIN_SIZE[0])
        elif handle[1] == "r":
            right = max(local.x(), left + MIN_SIZE[0])
        if handle[0] == "t":
            top = min(local.y(), bottom - MIN_SIZE[1])
        elif handle[0] == "b":
            bottom = max(local.y(), top + MIN_SIZE[1])
        width, height = right - left, bottom - top
        item.set_scope_size(width, height)
        item.set_local_transform(QTransform.fromTranslate(left, top) * l0)
        gizmo.ui.status(f"Scope {width:.0f} × {height:.0f}")


class FrameFollower:
    """Calls ``callback()`` when an animated item it follows (a sequence, a movie, an animated GIF)
    shows another frame: at most FRAME_RATE times a second, a throttle rather than a debounce,
    so the scopes of something playing keep moving. Items rebuilt after an edit are new items:
    ``follow`` them again (following one twice is harmless)."""

    def __init__(self, callback: Any) -> None:
        self._items: weakref.WeakSet = weakref.WeakSet()
        self._timer = QTimer()
        self._timer.setSingleShot(True)
        self._timer.setInterval(int(1000 / FRAME_RATE))
        self._timer.timeout.connect(callback)

    def _on_frame(self, _item: Any) -> None:
        if not self._timer.isActive():
            self._timer.start()

    def follow(self, item: Any) -> None:
        if not getattr(item, "animated", False) or not hasattr(item, "add_frame_listener") or item in self._items:
            return
        self._items.add(item)
        item.add_frame_listener(self._on_frame)

    def close(self) -> None:
        self._timer.stop()
        for item in list(self._items):
            try:
                item.frame_listeners.remove(self._on_frame)
            except (ValueError, AttributeError, RuntimeError):
                pass
        self._items.clear()


def activate_scope_nodes(ui: Any, source: Any) -> Any:
    """Register the scope node's UI; returns ``refresh_all`` (the caller runs it when pixels change)."""
    app = ui.app
    canvas = ui.canvas
    session = ui.session
    cache: dict[str, tuple[Any, dict[str, Any], str, str]] = {}  # node -> (signature, data, message, header)

    def header_for(attrs: dict[str, Any], mode: str, names: list[str]) -> str:
        title = str(attrs.get("title") or "")
        if not title and names:
            title = names[0] if len(names) == 1 else f"{names[0]} +{len(names) - 1}"
        label = dict(MODES)[mode]
        return f"{label} · {title}" if title else label

    def refresh_one(name: str, item: ScopeNodeItem) -> None:
        attrs = canvas.nodes.get(name, {}).get("attrs", {})
        mode = item.mode()
        opts = options(attrs)
        names, images, xyz = [], [], []
        try:
            linked = linked_images(session.scene, name)
        except Exception:  # noqa: BLE001 - the node went away mid-refresh
            return
        for image in linked:
            image_item = canvas.item(image)
            if image_item is None or not (hasattr(image_item, "crop_rect") or hasattr(image_item, "frame_image")):
                continue
            follow(image_item)
            rgba = source.rgba(image, image_item)
            if rgba is not None:
                names.append(image)
                images.append(rgba)
                xyz.append(source.stored(image, image_item, session.scene.nodes.get(image)))
        header = header_for(attrs, mode, linked)
        signature = (mode, tuple(sorted(opts.items())), tuple(names), tuple(id(a) for a in images),
                     tuple(source.stored_key(canvas.item(n), session.scene.nodes.get(n)) for n in names), header)
        entry = cache.get(name)
        if entry is None or entry[0] != signature:
            data = compute(mode, Samples(images=images, names=names, coefs=analysis.REC709, xyz=xyz), opts)
            if data:
                data["_mode"] = mode
            message = EMPTY_MESSAGE if not linked else "No pixels to show"
            entry = (signature, data, message, header)
            cache[name] = entry
        if item.signature != signature:
            item.set_scope(*entry)

    def refresh_all(_event: Any = None) -> None:
        if getattr(app, "closed", False):
            return
        live = set()
        for name, node in list(canvas.nodes.items()):
            if node.get("type") != TYPE:
                continue
            item = canvas.item(name)
            if isinstance(item, ScopeNodeItem):
                live.add(name)
                refresh_one(name, item)
        for name in list(cache):
            if name not in live:
                del cache[name]

    timer = QTimer()
    timer.setSingleShot(True)
    timer.setInterval(0)
    timer.timeout.connect(refresh_all)
    ui.track(timer.stop)
    ui.track(cache.clear)

    # Sequences and movies: the scopes follow the frame as they play.
    follower = FrameFollower(refresh_all)
    follow = follower.follow
    ui.track(follower.close)

    def schedule(_event: Any = None) -> None:
        timer.start()

    def factory(_canvas: Any, node: dict[str, Any]) -> ScopeNodeItem:
        item = ScopeNodeItem(node["name"], on_change=schedule)
        item.apply_attrs(node.get("attrs", {}))
        entry = cache.get(node["name"])
        if entry is not None and entry[0][0] == item.mode():
            item.set_scope(*entry)  # what it showed before being rebuilt, until the refresh
        schedule()
        return item

    def cycle_mode(_view: Any, item: Any, *_rest: Any) -> bool:
        mode = item.mode()
        following = MODE_CHOICES[(MODE_CHOICES.index(mode) + 1) % len(MODE_CHOICES)]
        app.run_command("set_attr", item.node_name, "mode", following)
        return True

    ui.node_ui(TYPE, factory=factory, label="Scope", icon="channels", badge=("#e07bd0", "S"),
               double_click=cycle_mode, live_attrs=LIVE_ATTRS)
    ui.contribute("gizmo.handles", ScopeHandles())
    ui.on("document.changed", schedule)
    ui.on_ui("canvas.refreshed", schedule)
    return refresh_all
