"""Qt side of Magnifier: live lens items, magnified capture renderer, callout connectors, handles & UI."""
from __future__ import annotations

import math
from contextlib import nullcontext
from typing import Any

from PySide6.QtCore import QLineF, QPoint, QPointF, QRect, QRectF, QSizeF, QTimer, Qt
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QFontMetrics,
    QImage,
    QPainter,
    QPainterPath,
    QPainterPathStroker,
    QPen,
    QPolygonF,
    QTransform,
)
from PySide6.QtWidgets import (
    QCheckBox,
    QGraphicsItem,
    QLabel,
    QLineEdit,
    QStyle,
    QStyleOptionGraphicsItem,
)

from pixelref.plugin_api import CommandError
from pixelref.plugin_api.contracts import InspectorSection, PaletteButton, SelectionInfo
from pixelref.plugin_api.ui import (
    NodeItemMixin,
    icon,
    rendering_for,
    theme,
    view_for,
    widgets as w,
)

from . import (
    CONNECTORS,
    DEFAULT_GAP,
    DEFAULT_INPUT_SIZE,
    DEFAULT_MULTIPLIER,
    DEFAULT_OUTPUT_SIZE,
    INPUT_TYPE,
    MAX_INPUT_SIZE,
    MAX_MULTIPLIER,
    MIN_INPUT_SIZE,
    MIN_MULTIPLIER,
    MULTIPLIER_STEPS,
    OUTPUT_TYPE,
    SAMPLINGS,
    SHAPES,
)

color_from = w.color_from

INPUT_LIVE_ATTRS = frozenset({"size", "shape", "border_color", "border_width", "label"})
OUTPUT_LIVE_ATTRS = frozenset({
    "input_ref",
    "multiplier",
    "size",
    "shape",
    "connector",
    "sampling",
    "show_badge",
    "border_color",
    "border_width",
    "background",
    "label",
})

SHAPE_CHOICES = (("rect", "Rectangle"), ("circle", "Circle / Ellipse"))
CONNECTOR_CHOICES = (("callout", "Callout lines"), ("line", "Center line"), ("none", "None"))
SAMPLING_CHOICES = (("smooth", "Smooth"), ("pixel", "Crisp pixel + grid"))

CORNERS = ("tl", "tr", "br", "bl")
EDGES = ("tm", "mr", "bm", "ml")
OPPOSITE = {"tl": "br", "tr": "bl", "br": "tl", "bl": "tr", "tm": "bm", "bm": "tm", "ml": "mr", "mr": "ml"}

_RENDERING_MAGNIFIER = False
_MAX_INTERACTIVE_SIDE = 2048
_MAX_FINAL_SIDE = 4096


# ---- Connector geometry (pure math) -------------------------------------------------------------


def _local_handle_points(r: QRectF) -> dict[str, QPointF]:
    cx, cy = r.center().x(), r.center().y()
    return {
        "tl": r.topLeft(),
        "tr": r.topRight(),
        "br": r.bottomRight(),
        "bl": r.bottomLeft(),
        "tm": QPointF(cx, r.top()),
        "bm": QPointF(cx, r.bottom()),
        "ml": QPointF(r.left(), cy),
        "mr": QPointF(r.right(), cy),
    }


def _cross(o: QPointF, a: QPointF, b: QPointF) -> float:
    return (a.x() - o.x()) * (b.y() - o.y()) - (a.y() - o.y()) * (b.x() - o.x())


def circle_tangents(
    c1: QPointF,
    rx1: float,
    ry1: float,
    c2: QPointF,
    rx2: float,
    ry2: float,
) -> list[tuple[QPointF, QPointF]]:
    """Compute external tangent segments between two homothetic ellipses (or circles).

    Returns ``[]`` if one ellipse contains or nearly encloses the other.
    """
    rx1, ry1 = max(1e-3, float(rx1)), max(1e-3, float(ry1))
    rx2, ry2 = max(1e-3, float(rx2)), max(1e-3, float(ry2))
    sx = 1.0 / rx1
    sy = 1.0 / ry1
    p1 = QPointF(c1.x() * sx, c1.y() * sy)
    p2 = QPointF(c2.x() * sx, c2.y() * sy)
    r1 = 1.0
    r2 = 0.5 * (rx2 * sx + ry2 * sy)
    vx, vy = p2.x() - p1.x(), p2.y() - p1.y()
    dist = math.hypot(vx, vy)
    if dist <= abs(r2 - r1) + 1e-3:
        return []
    base = math.atan2(vy, vx)
    cos_a = max(-1.0, min(1.0, (r1 - r2) / dist))
    alpha = math.acos(cos_a)
    segs: list[tuple[QPointF, QPointF]] = []
    for sign in (1.0, -1.0):
        ang = base + sign * alpha
        ca, sa = math.cos(ang), math.sin(ang)
        q1 = QPointF(c1.x() + rx1 * ca, c1.y() + ry1 * sa)
        q2 = QPointF(c2.x() + rx2 * ca, c2.y() + ry2 * sa)
        segs.append((q1, q2))
    return segs


def _poly_contains(poly: list[QPointF], pt: QPointF) -> bool:
    if len(poly) < 3:
        return False
    signs = [_cross(poly[i], poly[(i + 1) % len(poly)], pt) for i in range(len(poly))]
    return all(s >= -1e-6 for s in signs) or all(s <= 1e-6 for s in signs)


def rect_callout_lines(pts1: list[QPointF], pts2: list[QPointF]) -> list[tuple[QPointF, QPointF]]:
    """Compute the two outer convex-hull callout bridge lines between two quads."""
    if len(pts1) < 4 or len(pts2) < 4:
        return []
    c1 = QPointF(sum(p.x() for p in pts1) / len(pts1), sum(p.y() for p in pts1) / len(pts1))
    c2 = QPointF(sum(p.x() for p in pts2) / len(pts2), sum(p.y() for p in pts2) / len(pts2))
    if _poly_contains(pts2, c1) or _poly_contains(pts1, c2):
        return []

    tagged: list[tuple[float, float, int, QPointF]] = []
    for grp, pts in ((1, pts1), (2, pts2)):
        for p in pts:
            tagged.append((p.x(), p.y(), grp, p))
    tagged.sort(key=lambda t: (t[0], t[1]))

    lower: list[tuple[int, QPointF]] = []
    for _x, _y, grp, p in tagged:
        while len(lower) >= 2 and _cross(lower[-2][1], lower[-1][1], p) <= 1e-6:
            lower.pop()
        lower.append((grp, p))

    upper: list[tuple[int, QPointF]] = []
    for _x, _y, grp, p in reversed(tagged):
        while len(upper) >= 2 and _cross(upper[-2][1], upper[-1][1], p) <= 1e-6:
            upper.pop()
        upper.append((grp, p))

    hull = lower[:-1] + upper[:-1]
    if len(hull) < 3:
        return []

    bridges: list[tuple[QPointF, QPointF]] = []
    for i in range(len(hull)):
        g_a, p_a = hull[i]
        g_b, p_b = hull[(i + 1) % len(hull)]
        if g_a != g_b:
            bridges.append((p_a, p_b) if g_a == 1 else (p_b, p_a))
    if len(bridges) != 2:
        return []
    return bridges


def boundary_line_for_ellipse(c1: QPointF, rx1: float, ry1: float, c2: QPointF, rx2: float, ry2: float) -> tuple[QPointF, QPointF] | None:
    vx, vy = c2.x() - c1.x(), c2.y() - c1.y()
    d = math.hypot(vx, vy)
    if d < 1e-3:
        return None
    ang = math.atan2(vy, vx)
    p1 = QPointF(c1.x() + rx1 * math.cos(ang), c1.y() + ry1 * math.sin(ang))
    p2 = QPointF(c2.x() - rx2 * math.cos(ang), c2.y() - ry2 * math.sin(ang))
    if math.hypot(p2.x() - p1.x(), p2.y() - p1.y()) < 1.0:
        return None
    return (p1, p2)


def boundary_line_for_poly(poly1: list[QPointF], poly2: list[QPointF]) -> tuple[QPointF, QPointF] | None:
    c1 = QPointF(sum(p.x() for p in poly1) / len(poly1), sum(p.y() for p in poly1) / len(poly1))
    c2 = QPointF(sum(p.x() for p in poly2) / len(poly2), sum(p.y() for p in poly2) / len(poly2))
    seg = QLineF(c1, c2)
    if seg.length() < 1e-3:
        return None

    def first_hit(poly: list[QPointF], fallback: QPointF) -> QPointF:
        for i in range(len(poly)):
            edge = QLineF(poly[i], poly[(i + 1) % len(poly)])
            res, pt = seg.intersects(edge)
            if res == QLineF.BoundedIntersection:
                return pt
        return fallback

    p1 = first_hit(poly1, c1)
    p2 = first_hit(poly2, c2)
    if _poly_contains(poly2, c1) or _poly_contains(poly1, c2):
        return None
    return (p1, p2)


# ---- Shared painting helpers -------------------------------------------------------------------


def _device_scale(painter: QPainter) -> float:
    t = painter.worldTransform()
    scale = max(math.hypot(t.m11(), t.m12()), math.hypot(t.m21(), t.m22()))
    device = painter.device()
    ratio = float(device.devicePixelRatioF()) if device is not None else 1.0
    return max(0.05, scale * max(ratio, 1.0))


def _aperture_path(rect: QRectF, shape: str) -> QPainterPath:
    path = QPainterPath()
    if shape == "circle":
        path.addEllipse(rect)
    else:
        path.addRect(rect)
    return path


def _draw_label_pill(painter: QPainter, text: str, top_left: QPointF, bg: QColor, fg: QColor) -> None:
    clean = text.strip()
    if not clean:
        return
    font = QFont()
    font.setPointSizeF(9.5)
    font.setWeight(QFont.DemiBold)
    fm = QFontMetrics(font)
    tw = fm.horizontalAdvance(clean)
    th = fm.height()
    pill = QRectF(top_left.x(), top_left.y(), tw + 12.0, th + 4.0)
    painter.setPen(Qt.NoPen)
    painter.setBrush(bg)
    painter.drawRoundedRect(pill, 4.0, 4.0)
    painter.setFont(font)
    painter.setPen(fg)
    painter.drawText(pill, Qt.AlignCenter, clean)


# ---- Canvas Items ------------------------------------------------------------------------------


class MagnifierInputItem(NodeItemMixin, QGraphicsItem):
    """Movable board capture region feeding one or more ``MagnifierOutputItem`` viewers."""

    MIN_HIT_WIDTH = 10.0

    def __init__(self, node_name: str, listener: Any = None, controller: MagnifierController | None = None) -> None:
        QGraphicsItem.__init__(self)
        self._init_node(node_name, INPUT_TYPE, listener)
        self._controller = controller
        self._hovered = False
        self._size = QPointF(*DEFAULT_INPUT_SIZE)
        self._shape = "rect"
        self._border_color = QColor(90, 175, 255)
        self._border_width = 2.0
        self._label = ""
        self.setAcceptHoverEvents(True)
        self.setFlag(QGraphicsItem.ItemIsSelectable, True)
        self.setFlag(QGraphicsItem.ItemIsMovable, True)
        self.setFlag(QGraphicsItem.ItemSendsGeometryChanges, True)

    def apply_attrs(self, attrs: dict[str, Any]) -> None:
        self.prepareGeometryChange()
        size = attrs.get("size", DEFAULT_INPUT_SIZE)
        self._size = QPointF(max(MIN_INPUT_SIZE, float(size[0])), max(MIN_INPUT_SIZE, float(size[1])))
        self._shape = str(attrs.get("shape", "rect"))
        if self._shape not in SHAPES:
            self._shape = "rect"
        self._border_color = color_from(attrs.get("border_color", [90, 175, 255]))
        self._border_width = max(0.5, float(attrs.get("border_width", 2.0)))
        self._label = str(attrs.get("label", "") or "")
        self.update()
        if self._controller is not None:
            self._controller.on_input_moved_or_changed(self.node_name)

    def update_live_attrs(self, attrs: dict[str, Any]) -> None:
        self.apply_attrs(attrs)

    def content_rect(self) -> QRectF:
        return QRectF(0.0, 0.0, self._size.x(), self._size.y())

    def set_rect_size(self, width: float, height: float) -> None:
        self.prepareGeometryChange()
        self._size = QPointF(max(MIN_INPUT_SIZE, float(width)), max(MIN_INPUT_SIZE, float(height)))
        self.update()
        self._notify_moved()
        if self._controller is not None:
            self._controller.on_input_moved_or_changed(self.node_name)

    def commit_values(self) -> dict[str, Any]:
        vals = dict(self.transform_attrs())
        vals["size"] = [round(self._size.x(), 2), round(self._size.y(), 2)]
        return vals

    def boundingRect(self) -> QRectF:
        pad = max(self._border_width, self.MIN_HIT_WIDTH) * 0.5 + 18.0
        return self.content_rect().adjusted(-pad, -pad, pad, pad)

    def shape(self) -> QPainterPath:
        return _aperture_path(self.content_rect(), self._shape)

    def hoverEnterEvent(self, event) -> None:  # noqa: ANN001
        self._hovered = True
        self.update()
        super().hoverEnterEvent(event)

    def hoverLeaveEvent(self, event) -> None:  # noqa: ANN001
        self._hovered = False
        self.update()
        super().hoverLeaveEvent(event)

    def itemChange(self, change: QGraphicsItem.GraphicsItemChange, value: Any) -> Any:
        if change == QGraphicsItem.ItemPositionHasChanged:
            self._notify_moved()
            if self._controller is not None:
                self._controller.on_input_moved_or_changed(self.node_name)
        return super().itemChange(change, value)

    def paint_content(self, painter: QPainter, _option: Any, _widget: Any = None) -> None:
        if _RENDERING_MAGNIFIER:
            return
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, True)
        rect = self.content_rect()
        path = _aperture_path(rect, self._shape)

        tint = QColor(self._border_color)
        tint.setAlpha(28 if (self.isSelected() or self._hovered) else 10)
        painter.setBrush(tint)
        pen_w = self._border_width
        pen = QPen(self._border_color, pen_w, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
        painter.setPen(pen)
        painter.drawPath(path)

        # Crisp corner / cardinal reticle marks inside the aperture edge
        tick = min(10.0, rect.width() * 0.18, rect.height() * 0.18)
        if self._shape == "rect" and tick >= 3.0:
            hi = QPen(QColor(255, 255, 255, 190), max(1.0, pen_w * 0.65))
            painter.setPen(hi)
            for cx, cy, sx, sy in (
                (rect.left(), rect.top(), 1, 1),
                (rect.right(), rect.top(), -1, 1),
                (rect.right(), rect.bottom(), -1, -1),
                (rect.left(), rect.bottom(), 1, -1),
            ):
                painter.drawLine(QPointF(cx, cy), QPointF(cx + sx * tick, cy))
                painter.drawLine(QPointF(cx, cy), QPointF(cx, cy + sy * tick))

        if self._label:
            _draw_label_pill(
                painter,
                self._label,
                QPointF(rect.left(), rect.top() - 22.0),
                QColor(20, 24, 32, 210),
                QColor(235, 242, 252),
            )
        painter.restore()


class MagnifierOutputItem(NodeItemMixin, QGraphicsItem):
    """Magnified Output viewer rendering everything inside its linked Input capture region."""

    def __init__(self, node_name: str, canvas: Any, controller: MagnifierController | None = None) -> None:
        QGraphicsItem.__init__(self)
        self._init_node(node_name, OUTPUT_TYPE, canvas)
        self._canvas = canvas
        self._controller = controller
        self._size = QPointF(*DEFAULT_OUTPUT_SIZE)
        self._input_ref = ""
        self._multiplier = DEFAULT_MULTIPLIER
        self._shape = "rect"
        self._connector = "callout"
        self._sampling = "smooth"
        self._show_badge = True
        self._border_color = QColor(90, 175, 255)
        self._border_width = 2.0
        self._bg_color = QColor(24, 26, 32)
        self._label = ""
        self._hovered = False

        self._cache_key: tuple[Any, ...] | None = None
        self._cache_image: QImage | None = None
        self._cache_cap_scale = 1.0
        self._capture_dirty_rev = 0

        self.setAcceptHoverEvents(True)
        self.setFlag(QGraphicsItem.ItemIsSelectable, True)
        self.setFlag(QGraphicsItem.ItemIsMovable, True)
        self.setFlag(QGraphicsItem.ItemSendsGeometryChanges, True)

    def apply_attrs(self, attrs: dict[str, Any]) -> None:
        self.prepareGeometryChange()
        size = attrs.get("size", DEFAULT_OUTPUT_SIZE)
        self._size = QPointF(max(MIN_INPUT_SIZE, float(size[0])), max(MIN_INPUT_SIZE, float(size[1])))
        self._input_ref = str(attrs.get("input_ref") or "")
        self._multiplier = max(MIN_MULTIPLIER, min(MAX_MULTIPLIER, float(attrs.get("multiplier", DEFAULT_MULTIPLIER))))
        self._shape = str(attrs.get("shape", "rect"))
        if self._shape not in SHAPES:
            self._shape = "rect"
        self._connector = str(attrs.get("connector", "callout"))
        if self._connector not in CONNECTORS:
            self._connector = "callout"
        self._sampling = str(attrs.get("sampling", "smooth"))
        if self._sampling not in SAMPLINGS:
            self._sampling = "smooth"
        self._show_badge = bool(attrs.get("show_badge", True))
        self._border_color = color_from(attrs.get("border_color", [90, 175, 255]))
        self._border_width = max(0.5, float(attrs.get("border_width", 2.0)))
        self._bg_color = color_from(attrs.get("background", [24, 26, 32]))
        self._label = str(attrs.get("label", "") or "")
        self.invalidate_capture()
        if self._controller is not None:
            self._controller.on_output_changed(self.node_name)

    def update_live_attrs(self, attrs: dict[str, Any]) -> None:
        self.apply_attrs(attrs)

    def content_rect(self) -> QRectF:
        return QRectF(0.0, 0.0, self._size.x(), self._size.y())

    def set_rect_size(self, width: float, height: float) -> None:
        self.prepareGeometryChange()
        self._size = QPointF(max(MIN_INPUT_SIZE, float(width)), max(MIN_INPUT_SIZE, float(height)))
        self.invalidate_capture()
        self._notify_moved()
        if self._controller is not None:
            self._controller.on_output_changed(self.node_name)

    def commit_values(self) -> dict[str, Any]:
        vals = dict(self.transform_attrs())
        vals["size"] = [round(self._size.x(), 2), round(self._size.y(), 2)]
        return vals

    def invalidate_capture(self) -> None:
        self._capture_dirty_rev += 1
        self._cache_image = None
        self._cache_key = None
        self.update()

    def boundingRect(self) -> QRectF:
        pad = max(self._border_width, 4.0) * 0.5 + 18.0
        return self.content_rect().adjusted(-pad, -pad, pad, pad)

    def shape(self) -> QPainterPath:
        return _aperture_path(self.content_rect(), self._shape)

    def hoverEnterEvent(self, event) -> None:  # noqa: ANN001
        self._hovered = True
        self.update()
        super().hoverEnterEvent(event)

    def hoverLeaveEvent(self, event) -> None:  # noqa: ANN001
        self._hovered = False
        self.update()
        super().hoverLeaveEvent(event)

    def itemChange(self, change: QGraphicsItem.GraphicsItemChange, value: Any) -> Any:
        if change == QGraphicsItem.ItemPositionHasChanged:
            self._notify_moved()
            if self._controller is not None:
                self._controller.on_output_changed(self.node_name)
        return super().itemChange(change, value)

    def linked_input_item(self) -> MagnifierInputItem | None:
        if not self._input_ref:
            return None
        session = getattr(self._canvas, "session", None)
        if session is None:
            return None
        inp_name = session.scene.name_of_id(self._input_ref)
        if not inp_name:
            return None
        it = self._canvas.item(inp_name)
        return it if isinstance(it, MagnifierInputItem) else None

    @staticmethod
    def _effective_opacity(item: QGraphicsItem) -> float:
        op = 1.0
        cur: QGraphicsItem | None = item
        while cur is not None:
            op *= float(cur.opacity())
            cur = cur.parentItem()
        return max(0.0, min(1.0, op))

    def _captured_items(self, area: QRectF) -> list[QGraphicsItem]:
        """The visible board items touching ``area`` (scene coordinates), bottom to top.

        Captures run inside a paint, where the scene's region lookups (``items(rect)``) leave out
        every item already drawn in the same pass: Qt marks those with the flag its lookups use to
        skip duplicates. Only the unfiltered list is complete there, so the area is tested here.
        """
        return [
            it for it in self._canvas.scene.items(Qt.AscendingOrder)
            if it.sceneBoundingRect().intersects(area)  # first: it rules out nearly everything
            and not isinstance(it, (MagnifierInputItem, MagnifierOutputItem, _MagnifierConnectorItem))
            and it.isVisible()
            and not (it.flags() & QGraphicsItem.ItemHasNoContents)
        ]

    @staticmethod
    def _native_texel_density(items: list[QGraphicsItem]) -> float:
        density = 1.0
        for it in items:
            if hasattr(it, "image_size"):  # images: one local unit is one source pixel
                t = it.sceneTransform()
                sx, sy = math.hypot(t.m11(), t.m12()), math.hypot(t.m21(), t.m22())
                if sx > 1e-4 and sy > 1e-4:
                    density = max(density, 1.0 / sx, 1.0 / sy)
                continue
            pix = getattr(it, "_pixmap", None)
            if pix is not None and not pix.isNull():
                br = it.boundingRect()
                t = it.sceneTransform()
                sx = math.hypot(t.m11(), t.m12())
                sy = math.hypot(t.m21(), t.m22())
                if br.width() > 0 and br.height() > 0 and sx > 1e-4 and sy > 1e-4:
                    density = max(density, pix.width() / (br.width() * sx), pix.height() / (br.height() * sy))
        return max(1.0, min(8.0, density))

    def _render_capture(self, out_scale: float, view: Any = None) -> tuple[QImage | None, float]:
        """The magnified picture and its scale; ``view`` is the canvas view it is drawn for, if any."""
        global _RENDERING_MAGNIFIER
        input_item = self.linked_input_item()
        if input_item is None or _RENDERING_MAGNIFIER:
            return None, 1.0

        in_rect = input_item.content_rect()
        in_w, in_h = max(1.0, in_rect.width()), max(1.0, in_rect.height())
        out_rect = self.content_rect()
        out_w, out_h = max(1.0, out_rect.width()), max(1.0, out_rect.height())

        rendering_final = bool(getattr(self._canvas, "rendering_final", False))
        in_scene_t = input_item.sceneTransform()
        inv_t, ok = in_scene_t.inverted()
        if not ok:
            return None, 1.0

        capture_area = in_scene_t.mapRect(in_rect)

        if self._sampling == "pixel":
            cap_density = self._native_texel_density(self._captured_items(capture_area))
            cap_density = min(cap_density, 1024.0 / max(in_w, in_h))
            img_w = max(1, int(round(in_w * cap_density)))
            img_h = max(1, int(round(in_h * cap_density)))
        else:
            max_side = _MAX_FINAL_SIDE if rendering_final else _MAX_INTERACTIVE_SIDE
            desired_scale = max(1.0, out_scale)
            max_scale = max_side / max(out_w, out_h)
            px_scale = min(desired_scale, max_scale)
            img_w = max(1, int(math.ceil(out_w * px_scale)))
            img_h = max(1, int(math.ceil(out_h * px_scale)))
            cap_density = img_w / in_w

        # The whole scene transform: a parent (group) can move, rotate or scale the Input too.
        in_tr = tuple(round(v, 4) for v in (in_scene_t.m11(), in_scene_t.m12(), in_scene_t.m21(),
                                            in_scene_t.m22(), in_scene_t.dx(), in_scene_t.dy()))
        key = (
            self._capture_dirty_rev,
            id(view) if view is not None else None,  # views can hide different nodes
            in_tr,
            round(in_w, 2),
            round(in_h, 2),
            img_w,
            img_h,
            self._sampling,
            (self._bg_color.red(), self._bg_color.green(), self._bg_color.blue()),
        )
        if not rendering_final and self._cache_image is not None and self._cache_key == key:
            return self._cache_image, self._cache_cap_scale

        image = QImage(img_w, img_h, QImage.Format_ARGB32_Premultiplied)
        # Fill with board background color when available so transparent edges match canvas naturally.
        app = getattr(self._canvas, "app", None)
        bg = QColor(*app.background_spec().color) if app is not None and hasattr(app, "background_spec") else self._bg_color
        image.fill(bg)

        local_to_img = QTransform.fromScale(img_w / in_w, img_h / in_h)
        world_to_img = inv_t * local_to_img

        _RENDERING_MAGNIFIER = True
        painter = QPainter(image)
        try:
            if self._sampling == "smooth":
                painter.setRenderHints(
                    QPainter.Antialiasing | QPainter.SmoothPixmapTransform | QPainter.TextAntialiasing,
                    True,
                )
            else:
                painter.setRenderHint(QPainter.SmoothPixmapTransform, False)
                painter.setRenderHint(QPainter.Antialiasing, False)

            # Items get no widget here, so name the view: they apply its display filters, and images
            # ask for the resolution the magnified picture needs.
            with rendering_for(view) if view is not None else nullcontext():
                for it in self._captured_items(capture_area):
                    eff_op = self._effective_opacity(it)
                    if eff_op <= 1e-4:
                        continue
                    painter.save()
                    painter.setOpacity(eff_op)
                    painter.setTransform(it.sceneTransform() * world_to_img, False)
                    opt = QStyleOptionGraphicsItem()
                    opt.state = QStyle.State_None
                    opt.exposedRect = it.boundingRect()
                    it.paint(painter, opt, None)
                    painter.restore()
        finally:
            painter.end()
            _RENDERING_MAGNIFIER = False

        if not rendering_final:
            self._cache_image = image
            self._cache_key = key
            self._cache_cap_scale = cap_density
        return image, cap_density

    def paint_content(self, painter: QPainter, _option: Any, widget: Any = None) -> None:
        if _RENDERING_MAGNIFIER:
            return
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, True)
        rect = self.content_rect()
        path = _aperture_path(rect, self._shape)

        out_scale = _device_scale(painter)
        captured, _cap_density = self._render_capture(out_scale, view_for(widget))

        painter.save()
        painter.setClipPath(path)
        if captured is not None and not captured.isNull():
            painter.setRenderHint(QPainter.SmoothPixmapTransform, self._sampling == "smooth")
            painter.drawImage(rect, captured)

            # Crisp pixel grid when zoomed deep enough in pixel mode
            if self._sampling == "pixel" and captured.width() > 0 and captured.height() > 0:
                px_w = rect.width() / captured.width()
                px_h = rect.height() / captured.height()
                if min(px_w, px_h) * out_scale >= 6.0 and captured.width() <= 256 and captured.height() <= 256:
                    grid_pen = QPen(QColor(255, 255, 255, 36), 0.0)
                    grid_pen.setCosmetic(True)
                    painter.setPen(grid_pen)
                    for ix in range(1, captured.width()):
                        x = rect.left() + ix * px_w
                        painter.drawLine(QPointF(x, rect.top()), QPointF(x, rect.bottom()))
                    for iy in range(1, captured.height()):
                        y = rect.top() + iy * px_h
                        painter.drawLine(QPointF(rect.left(), y), QPointF(rect.right(), y))
        else:
            painter.fillRect(rect, self._bg_color)
            painter.setPen(QColor(150, 160, 178))
            painter.drawText(rect, Qt.AlignCenter, "No linked Input")
        painter.restore()

        # Frame border
        pen = QPen(self._border_color, self._border_width, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.NoBrush)
        painter.drawPath(path)

        # Compact magnification badge in bottom-right corner
        if self._show_badge and rect.width() >= 56.0 and rect.height() >= 36.0:
            mult_text = f"{self._multiplier:g}×"
            font = QFont()
            font.setPointSizeF(9.5)
            font.setWeight(QFont.DemiBold)
            fm = QFontMetrics(font)
            bw = fm.horizontalAdvance(mult_text) + 12.0
            bh = fm.height() + 4.0
            margin = 8.0 if self._shape == "rect" else max(8.0, min(rect.width(), rect.height()) * 0.14)
            badge = QRectF(rect.right() - bw - margin, rect.bottom() - bh - margin, bw, bh)
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(18, 22, 30, 205))
            painter.drawRoundedRect(badge, 4.0, 4.0)
            painter.setFont(font)
            painter.setPen(QColor(235, 242, 252))
            painter.drawText(badge, Qt.AlignCenter, mult_text)

        if self._label:
            _draw_label_pill(
                painter,
                self._label,
                QPointF(rect.left(), rect.top() - 22.0),
                QColor(20, 24, 32, 210),
                QColor(235, 242, 252),
            )
        painter.restore()


class _MagnifierConnectorItem(QGraphicsItem):
    """Non-interactive callout frustum / line drawn between Input and Output items."""

    def __init__(self, canvas: Any, output_name: str) -> None:
        super().__init__()
        self._canvas = canvas
        self._output_name = output_name
        self.setAcceptedMouseButtons(Qt.NoButton)
        self.setFlag(QGraphicsItem.ItemIsSelectable, False)
        self.setFlag(QGraphicsItem.ItemIsMovable, False)
        self.setZValue(-0.05)
        # Kept, not computed on demand: Qt's item index files an item under its bounds, so they may only
        # change after prepareGeometryChange(). Following the pair live changed them behind Qt's back
        # (deleting a partner emptied them), which left a dangling pointer in the index: a crash.
        self._bounds = QRectF()

    def _pair(self) -> tuple[MagnifierInputItem, MagnifierOutputItem] | None:
        out_it = self._canvas.item(self._output_name)
        if not isinstance(out_it, MagnifierOutputItem):
            return None
        in_it = out_it.linked_input_item()
        if in_it is None:
            return None
        return in_it, out_it

    def _measure(self) -> QRectF:
        pair = self._pair()
        if pair is None:
            return QRectF()
        in_it, out_it = pair
        r1 = in_it.sceneTransform().mapRect(in_it.content_rect())
        r2 = out_it.sceneTransform().mapRect(out_it.content_rect())
        return r1.united(r2).adjusted(-8.0, -8.0, 8.0, 8.0)

    def sync_bounds(self) -> None:
        """Follow the pair if it moved (or lost a partner); repaints only then."""
        bounds = self._measure()
        if bounds != self._bounds:
            self.prepareGeometryChange()
            self._bounds = bounds
            self.update()
            if bounds.isNull():  # the Input is gone: the Output still shows its last picture
                out_it = self._canvas.item(self._output_name)
                if isinstance(out_it, MagnifierOutputItem):
                    out_it.invalidate_capture()

    def sync(self) -> None:
        self.sync_bounds()
        pair = self._pair()
        if pair is not None:
            self.setZValue(min(pair[0].zValue(), pair[1].zValue()) - 0.05)
        self.update()

    def boundingRect(self) -> QRectF:
        return QRectF(self._bounds)

    def paint(self, painter: QPainter, _option: Any, _widget: Any = None) -> None:
        if _RENDERING_MAGNIFIER:
            return
        pair = self._pair()
        if pair is None:
            return
        in_it, out_it = pair
        if not in_it.isVisible() or not out_it.isVisible() or out_it._connector == "none":
            return

        r1 = in_it.content_rect()
        r2 = out_it.content_rect()
        t1 = in_it.sceneTransform()
        t2 = out_it.sceneTransform()

        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, True)
        col = QColor(out_it._border_color)
        pen = QPen(QColor(col.red(), col.green(), col.blue(), 195), max(1.0, out_it._border_width * 0.75))
        pen.setStyle(Qt.DashLine if out_it._connector == "callout" else Qt.SolidLine)

        if out_it._shape == "circle":
            c1 = t1.map(r1.center())
            c2 = t2.map(r2.center())
            rx1 = 0.5 * r1.width() * math.hypot(t1.m11(), t1.m12())
            ry1 = 0.5 * r1.height() * math.hypot(t1.m21(), t1.m22())
            rx2 = 0.5 * r2.width() * math.hypot(t2.m11(), t2.m12())
            ry2 = 0.5 * r2.height() * math.hypot(t2.m21(), t2.m22())
            if out_it._connector == "callout":
                segs = circle_tangents(c1, rx1, ry1, c2, rx2, ry2)
                if len(segs) == 2:
                    fill_poly = QPolygonF([segs[0][0], segs[0][1], segs[1][1], segs[1][0]])
                    painter.setPen(Qt.NoPen)
                    painter.setBrush(QColor(col.red(), col.green(), col.blue(), 18))
                    painter.drawPolygon(fill_poly)
                    painter.setPen(pen)
                    for a, b in segs:
                        painter.drawLine(a, b)
            else:
                line = boundary_line_for_ellipse(c1, rx1, ry1, c2, rx2, ry2)
                if line is not None:
                    painter.setPen(pen)
                    painter.drawLine(line[0], line[1])
        else:
            p1 = [t1.map(r1.topLeft()), t1.map(r1.topRight()), t1.map(r1.bottomRight()), t1.map(r1.bottomLeft())]
            p2 = [t2.map(r2.topLeft()), t2.map(r2.topRight()), t2.map(r2.bottomRight()), t2.map(r2.bottomLeft())]
            if out_it._connector == "callout":
                segs = rect_callout_lines(p1, p2)
                if len(segs) == 2:
                    fill_poly = QPolygonF([segs[0][0], segs[0][1], segs[1][1], segs[1][0]])
                    painter.setPen(Qt.NoPen)
                    painter.setBrush(QColor(col.red(), col.green(), col.blue(), 18))
                    painter.drawPolygon(fill_poly)
                    painter.setPen(pen)
                    for a, b in segs:
                        painter.drawLine(a, b)
            else:
                line = boundary_line_for_poly(p1, p2)
                if line is not None:
                    painter.setPen(pen)
                    painter.drawLine(line[0], line[1])
        painter.restore()


# ---- Controller: live frame tracking, connectors & post-interaction sync -------------------------


class MagnifierController:
    """Maintains connector overlays, invalidates Outputs when content changes, and syncs interactions."""

    def __init__(self, ui: Any, service: Any) -> None:
        self.ui = ui
        self.session = ui.session
        self.canvas = ui.canvas
        self.service = service
        self._connectors: dict[str, _MagnifierConnectorItem] = {}
        self._pending_outputs: set[str] = set()
        self._flush_scheduled = False

    def _outputs(self) -> list[MagnifierOutputItem]:
        return [it for it in self.canvas.items.values() if isinstance(it, MagnifierOutputItem)]

    def sync_connectors(self) -> None:
        alive = {it.node_name for it in self._outputs()}
        for gone in [k for k in self._connectors if k not in alive]:
            conn = self._connectors.pop(gone)
            if conn.scene() is not None:
                self.canvas.scene.removeItem(conn)
        for name in alive:
            conn = self._connectors.get(name)
            if conn is None:
                conn = _MagnifierConnectorItem(self.canvas, name)
                self._connectors[name] = conn
                self.canvas.scene.addItem(conn)
            elif conn.scene() is None:
                self.canvas.scene.addItem(conn)
            conn.sync()

    def cleanup(self) -> None:
        for conn in self._connectors.values():
            if conn.scene() is not None:
                self.canvas.scene.removeItem(conn)
        self._connectors.clear()

    def on_input_moved_or_changed(self, input_name: str) -> None:
        for out_name in self.service.linked_outputs(input_name):
            out_it = self.canvas.item(out_name)
            if isinstance(out_it, MagnifierOutputItem):
                out_it.invalidate_capture()
            conn = self._connectors.get(out_name)
            if conn is not None:
                conn.sync()

    def on_output_changed(self, output_name: str) -> None:
        conn = self._connectors.get(output_name)
        if conn is not None:
            conn.sync()

    def on_scene_changed(self, rects: list[QRectF]) -> None:
        if _RENDERING_MAGNIFIER or not rects:
            return
        outputs = self._outputs()
        if not outputs:
            return
        for conn in self._connectors.values():  # a moved parent (group) moves a partner without telling it
            conn.sync_bounds()
        # Outputs are never part of a capture. Their own repaints must not count as a change under an
        # Input they overlap: each refresh would ask for the next one, forever.
        own = [it.sceneBoundingRect() for it in outputs]
        rects = [r for r in rects if not any(
            abs(r.x() - o.x()) < 1.5 and abs(r.y() - o.y()) < 1.5
            and abs(r.width() - o.width()) < 1.5 and abs(r.height() - o.height()) < 1.5 for o in own)]
        if not rects:
            return
        for out_it in outputs:
            in_it = out_it.linked_input_item()
            if in_it is None:
                continue
            in_rect = in_it.sceneTransform().mapRect(in_it.content_rect())
            if any(r.intersects(in_rect) for r in rects):
                self._pending_outputs.add(out_it.node_name)

        if self._pending_outputs and not self._flush_scheduled:
            self._flush_scheduled = True
            QTimer.singleShot(0, self._flush_dirty_outputs)

    def _flush_dirty_outputs(self) -> None:
        self._flush_scheduled = False
        pending, self._pending_outputs = self._pending_outputs, set()
        for name in pending:
            out_it = self.canvas.item(name)
            if isinstance(out_it, MagnifierOutputItem):
                out_it.invalidate_capture()

    def after_edit(self, _label: str, committed: list[str]) -> None:
        if not committed:
            return
        self.service.tidy(force=True)
        scene = self.session.scene
        for name, node in scene.nodes.items():
            if node.node_type in (INPUT_TYPE, OUTPUT_TYPE):
                it = self.canvas.item(name)
                if it is not None:
                    if hasattr(it, "update_live_attrs"):
                        it.update_live_attrs(node.attrs)
                    self.canvas.apply_node_transform(it, node.attrs)
        self.sync_connectors()


# ---- Inputs covered by other items ---------------------------------------------------------------


class CoveredInputs:
    """Keeps an Input reachable when something is stacked over it: with the Select tool its outline
    shows through and takes clicks, while clicks inside it still reach what covers it."""

    GRAB = 6  # viewport pixels either side of the outline

    def __init__(self, ui: Any) -> None:
        self.ui = ui
        self.canvas = ui.canvas

    def _active(self) -> bool:
        tool = self.ui.tools.active  # drawing tools use the item under the pointer: leave them alone
        return tool is not None and tool.gizmo == "full"

    @staticmethod
    def _covers(it: Any, view: Any) -> bool:
        return (isinstance(it, NodeItemMixin) and it.is_content and it.isVisible() and not it.ghosted
                and view.display.shows(it.node_name))

    def _usable(self, it: Any, view: Any) -> bool:
        return (isinstance(it, MagnifierInputItem) and self._covers(it, view)
                and bool(it.flags() & QGraphicsItem.ItemIsSelectable))  # not locked, not in a closed group

    @staticmethod
    def _band(path: QPainterPath, width: float) -> QPainterPath:
        stroker = QPainterPathStroker()
        stroker.setWidth(width)
        return stroker.createStroke(path)

    def pick(self, view: Any, pos: QPoint) -> Any:
        """``canvas.pickers``: the covered Input whose outline is at a viewport position."""
        if not self._active():
            return None
        near = QRect(pos.x() - self.GRAB, pos.y() - self.GRAB, 2 * self.GRAB + 1, 2 * self.GRAB + 1)
        covered = False
        for it in view.items(near):  # top to bottom
            if self._usable(it, view):
                if not covered:
                    return None  # in the open: picked as usual
                outline = (it.sceneTransform() * view.viewportTransform()).map(it.shape())
                if self._band(outline, 2.0 * self.GRAB).contains(QPointF(pos)):
                    return it
            covered = covered or self._covers(it, view)
        return None

    def _covered(self, view: Any) -> list[MagnifierInputItem]:
        found = []
        for item in self.canvas.items.values():
            if not self._usable(item, view):
                continue
            edge = self._band(item.mapToScene(item.shape()), 1.0)
            for it in self.canvas.scene.items(edge, Qt.IntersectsItemShape, Qt.DescendingOrder):
                if it is item:
                    break
                if self._covers(it, view):
                    found.append(item)
                    break
        return found

    def paint(self, view: Any, painter: QPainter) -> None:
        if not self._active():
            return
        key = ("magnifier.covered", frozenset(view.display.hidden))
        for item in self.canvas.cached(key, lambda: self._covered(view)):
            if item.isSelected():
                continue  # its handles are shown
            color = QColor(item._border_color)
            color.setAlpha(170)
            painter.setBrush(Qt.NoBrush)
            painter.setPen(QPen(color, 1.5, Qt.DashLine))
            painter.drawPath((item.sceneTransform() * view.viewportTransform()).map(item.shape()))


# ---- Interactive Corner/Edge Handles (with live partner preview) -------------------------------


class MagnifierHandles:
    """8-handle resize (with Shift square/circle & Alt centered) syncing partner preview live."""

    labels = {"magnifier_resize": "Resize magnifier"}

    def __init__(self, controller: MagnifierController, node_type: str) -> None:
        self._controller = controller
        self.node_type = node_type  # the gizmo looks providers up by it

    def build(self, _gizmo: Any, view: Any, item: Any, g: dict[str, Any]) -> None:
        if not isinstance(item, (MagnifierInputItem, MagnifierOutputItem)):
            return None
        g["rect"] = True
        st = item.sceneTransform()
        rect = item.content_rect()
        for name, point in _local_handle_points(rect).items():
            g["handles_vp"][name] = view.to_viewport(st.map(point))
        return None

    def start(self, _gizmo: Any, handle: str, _g: dict[str, Any], item: Any) -> str | None:
        if isinstance(item, (MagnifierInputItem, MagnifierOutputItem)) and handle in CORNERS + EDGES:
            return "magnifier_resize"
        return None

    def drag(self, gizmo: Any, op: dict[str, Any], m: QPointF, modifiers: Any, _view: Any) -> None:
        item, s0, l0, _parent_inv, _rotation = op["targets"][0]
        start = op["start_rect"]
        m_local = s0.inverted()[0].map(m)
        handle = op["handle"]
        points = _local_handle_points(start)
        about_center = bool(modifiers & Qt.AltModifier)
        anchor = start.center() if about_center else points[OPPOSITE[handle]]
        x, y = m_local.x(), m_local.y()
        if handle in CORNERS and modifiers & Qt.ShiftModifier:
            side = max(abs(x - anchor.x()), abs(y - anchor.y()))
            x = anchor.x() + math.copysign(side, (x - anchor.x()) or 1.0)
            y = anchor.y() + math.copysign(side, (y - anchor.y()) or 1.0)
        if handle in ("tm", "bm"):
            top, bottom = (2 * anchor.y() - y, y) if about_center else (anchor.y(), y)
            rect = QRectF(QPointF(start.left(), top), QPointF(start.right(), bottom)).normalized()
        elif handle in ("ml", "mr"):
            left, right = (2 * anchor.x() - x, x) if about_center else (anchor.x(), x)
            rect = QRectF(QPointF(left, start.top()), QPointF(right, start.bottom())).normalized()
        else:
            corner_a = QPointF(2 * anchor.x() - x, 2 * anchor.y() - y) if about_center else anchor
            rect = QRectF(corner_a, QPointF(x, y)).normalized()

        # An Output can't be smaller than its Input's smallest size, magnified.
        least = MIN_INPUT_SIZE * (item._multiplier if isinstance(item, MagnifierOutputItem) else 1.0)
        # At the smallest size the anchor (opposite side, or the center) still stays where it is.
        for side, low, high, place in ((rect.width(), rect.left(), anchor.x(), rect.moveLeft),
                                       (rect.height(), rect.top(), anchor.y(), rect.moveTop)):
            if side < least:
                before = low < high - 1e-9  # the dragged side lies before the anchor
                place(high - least * (0.5 if about_center else 1.0 if before else 0.0))
        rect.setSize(rect.size().expandedTo(QSizeF(least, least)))
        item.set_rect_size(rect.width(), rect.height())
        item.set_local_transform(QTransform.fromTranslate(rect.left(), rect.top()) * l0)

        # Live preview on the linked partner while dragging
        service = self._controller.service
        canvas = self._controller.canvas
        scene = self._controller.session.scene
        if isinstance(item, MagnifierInputItem):
            for out_name in service.linked_outputs(item.node_name):
                out_it = canvas.item(out_name)
                if isinstance(out_it, MagnifierOutputItem) and scene.has(out_name):
                    m_val = out_it._multiplier
                    self._resize_about_center(out_it, rect.width() * m_val, rect.height() * m_val)
                    canvas.mark_dirty(out_it)
            gizmo.ui.status(f"Magnifier Input {rect.width():.0f} × {rect.height():.0f}px")
        elif isinstance(item, MagnifierOutputItem):
            in_it = item.linked_input_item()
            if in_it is not None:
                m_val = max(MIN_MULTIPLIER, item._multiplier)
                nw = max(MIN_INPUT_SIZE, rect.width() / m_val)
                nh = max(MIN_INPUT_SIZE, rect.height() / m_val)
                self._resize_about_center(in_it, nw, nh)
                canvas.mark_dirty(in_it)
            gizmo.ui.status(f"Magnifier Output {rect.width():.0f} × {rect.height():.0f}px ({item._multiplier:g}×)")

    @staticmethod
    def _resize_about_center(item: MagnifierInputItem | MagnifierOutputItem, width: float, height: float) -> None:
        old = item.content_rect().center()
        placed = item.local_transform()  # with the position, which transform() leaves out
        item.set_rect_size(width, height)
        new = item.content_rect().center()
        item.set_local_transform(QTransform.fromTranslate(old.x() - new.x(), old.y() - new.y()) * placed)

    def paint(self, _gizmo: Any, _view: Any, painter: QPainter, g: dict[str, Any]) -> bool:
        painter.setPen(QPen(theme.ACCENT, 1.2))
        painter.setBrush(Qt.NoBrush)
        painter.drawPolygon(QPolygonF(g["corners_vp"]))
        painter.drawLine(g["top_mid_vp"], g["rotate_vp"])
        painter.setPen(QPen(theme.ACCENT, 1.5))
        painter.setBrush(QColor("#ffffff"))
        for name, point in g["handles_vp"].items():
            size = 5.0 if name in CORNERS else 4.0
            painter.drawEllipse(point, size, size)
        painter.drawEllipse(g["rotate_vp"], 5.0, 5.0)
        return True


# ---- Inspector Section -------------------------------------------------------------------------


class MagnifierSection(w.InspectorSection):
    """Attribute Editor section shown when Magnifier Input or Output nodes are selected."""

    def __init__(self, ui: Any, service: Any, parent: Any) -> None:
        super().__init__("magnifier", "Magnifier", parent)
        self.ui = ui
        self.service = service
        self._updating = False
        self._names: list[str] = []
        body = self.body

        self.mult_spin = w.make_spin(
            body, minimum=MIN_MULTIPLIER, maximum=MAX_MULTIPLIER, step=0.5, default=DEFAULT_MULTIPLIER,
            soft_range=(1.0, 16.0),
        )
        self.mult_spin.setDecimals(2)
        self.mult_spin.setSuffix("×")
        quick_btns = []
        for mv in (2, 3, 4, 6, 8):
            btn = w.make_tool_button(f"{mv}×", f"Set {mv}× magnification", width=34, parent=body)
            btn.clicked.connect(lambda _c=False, m=float(mv): self._set_mult(m))
            quick_btns.append(btn)

        self.shape_combo = w.make_combo(SHAPE_CHOICES, body)
        self.conn_combo = w.make_combo(CONNECTOR_CHOICES, body)
        self.samp_combo = w.make_combo(SAMPLING_CHOICES, body)
        self._border_col = QColor(90, 175, 255)
        self.color_btn = w.make_tool_button("", "Magnifier outline color", width=32, parent=body)
        self.width_spin = w.make_spin(body, minimum=0.5, maximum=24.0, step=0.5, default=2.0, soft_range=(0.5, 8.0))
        self.width_spin.setDecimals(1)
        self.badge_check = QCheckBox("Show multiplier badge", body)
        self.label_edit = QLineEdit(body)
        self.label_edit.setPlaceholderText("Optional caption")
        self.info_label = QLabel("", body)
        self.partner_btn = w.make_tool_button("Select Partner", "Select the linked Input/Output frame", width=110, parent=body)

        form = self.form
        form.addRow("Multiplier", self.mult_spin)
        form.addRow("Presets", w.hrow(body, *quick_btns))
        form.addRow("Shape", self.shape_combo)
        form.addRow("Connector", self.conn_combo)
        form.addRow("Sampling", self.samp_combo)
        form.addRow("Outline", w.hrow(body, self.color_btn, QLabel("Width", body), self.width_spin))
        form.addRow("Label", self.label_edit)
        form.addRow("", self.badge_check)
        form.addRow("Sizes", self.info_label)
        form.addRow("", self.partner_btn)

        self.mult_spin.editingFinished.connect(lambda: self._set_mult(round(self.mult_spin.value(), 2)))
        w.bind_edits(ui.app, self.mult_spin, lambda _v: self._set_mult(round(self.mult_spin.value(), 2)), "Multiplier", commit=False)
        self.shape_combo.currentIndexChanged.connect(lambda _i: self._set({"shape": self.shape_combo.currentData()}))
        self.conn_combo.currentIndexChanged.connect(lambda _i: self._set({"connector": self.conn_combo.currentData()}))
        self.samp_combo.currentIndexChanged.connect(lambda _i: self._set({"sampling": self.samp_combo.currentData()}))
        self.color_btn.clicked.connect(self._pick_color)
        self.width_spin.editingFinished.connect(lambda: self._set({"border_width": round(self.width_spin.value(), 2)}))
        w.bind_edits(ui.app, self.width_spin, lambda _v: self._set({"border_width": round(self.width_spin.value(), 2)}), "Border width", commit=False)
        self.badge_check.toggled.connect(lambda on: self._set({"show_badge": on}))
        self.label_edit.editingFinished.connect(lambda: self._set({"label": self.label_edit.text().strip()}))
        self.partner_btn.clicked.connect(lambda: ui.app.run_command("magnifier.select_partner"))

    def _set_mult(self, value: float) -> None:
        if self._updating or not self._names:
            return
        self.ui.app.run_command("magnifier.set_multiplier", value, self._names)

    def _set(self, updates: dict[str, Any]) -> None:
        if self._updating or not self._names:
            return
        self.ui.app.run_command("magnifier.set_attrs", updates, self._names)

    def _pick_color(self) -> None:
        def live(color: QColor) -> None:
            self._border_col = color
            w.swatch(self.color_btn, self._border_col)
            self._set({"border_color": w.rgb(color)})

        w.pick_color_live(self.ui.app, self.window(), self._border_col, "Magnifier color", live, "Magnifier color")

    def refresh(self, info: SelectionInfo) -> None:
        self._names = [n["name"] for n in info.nodes if n["type"] in (INPUT_TYPE, OUTPUT_TYPE)]
        pairs = self.service.resolve_pairs(self._names)
        scene = self.ui.session.scene
        self._updating = True
        try:
            if not pairs:
                self.info_label.setText("")
                return
            inp_name, out_name = pairs[0]
            out_attrs = scene.get_node(out_name).attrs if scene.has(out_name) else {}
            in_attrs = scene.get_node(inp_name).attrs if inp_name and scene.has(inp_name) else {}

            self.mult_spin.setValue(float(out_attrs.get("multiplier", DEFAULT_MULTIPLIER)))
            w.set_combo(self.shape_combo, out_attrs.get("shape", "rect"))
            w.set_combo(self.conn_combo, out_attrs.get("connector", "callout"))
            w.set_combo(self.samp_combo, out_attrs.get("sampling", "smooth"))
            self._border_col = w.color_from(out_attrs.get("border_color", [90, 175, 255]))
            w.swatch(self.color_btn, self._border_col)
            self.width_spin.setValue(float(out_attrs.get("border_width", 2.0)))
            self.badge_check.setChecked(bool(out_attrs.get("show_badge", True)))
            self.label_edit.setText(str(out_attrs.get("label", "") or ""))

            in_sz = in_attrs.get("size", DEFAULT_INPUT_SIZE)
            out_sz = out_attrs.get("size", DEFAULT_OUTPUT_SIZE)
            self.info_label.setText(
                f"In {float(in_sz[0]):.0f}×{float(in_sz[1]):.0f} → Out {float(out_sz[0]):.0f}×{float(out_sz[1]):.0f}"
            )
            self.partner_btn.setEnabled(bool(inp_name))
        finally:
            self._updating = False


# ---- Plugin UI Registration --------------------------------------------------------------------


def activate_ui(ui: Any) -> None:
    session = ui.session
    scene = session.scene
    canvas = ui.canvas
    app = ui.app
    service = session.services.require("magnifier")

    controller = MagnifierController(ui, service)
    service.set_defer_tidy(lambda: bool(canvas.interacting))
    ui.track(lambda: service.set_defer_tidy(None))
    ui.track(controller.cleanup)

    def in_factory(doc: Any, node: dict[str, Any]) -> MagnifierInputItem:
        it = MagnifierInputItem(node["name"], doc, controller)
        it.apply_attrs(node.get("attrs", {}))
        return it

    def out_factory(doc: Any, node: dict[str, Any]) -> MagnifierOutputItem:
        it = MagnifierOutputItem(node["name"], doc, controller)
        it.apply_attrs(node.get("attrs", {}))
        return it

    def describe_in(_name: str, node: dict[str, Any]) -> list[str]:
        attrs = node.get("attrs", {})
        sz = attrs.get("size", DEFAULT_INPUT_SIZE)
        return [str(attrs.get("shape", "rect")).capitalize(), f"{float(sz[0]):.0f}×{float(sz[1]):.0f}"]

    def describe_out(_name: str, node: dict[str, Any]) -> list[str]:
        attrs = node.get("attrs", {})
        return [f"{float(attrs.get('multiplier', DEFAULT_MULTIPLIER)):g}×", str(attrs.get("sampling", "smooth"))]

    def double_click(_view: Any, item: Any) -> bool:
        if isinstance(item, (MagnifierInputItem, MagnifierOutputItem)) and not item.locked:
            app.run_command("magnifier.select_partner", item.node_name)
            return True
        return False

    ui.node_ui(
        INPUT_TYPE,
        factory=in_factory,
        label="Magnifier Input",
        icon="magnifier",
        badge=("#5aafff", "I"),
        describe=describe_in,
        double_click=double_click,
        live_attrs=INPUT_LIVE_ATTRS,
    )
    ui.node_ui(
        OUTPUT_TYPE,
        factory=out_factory,
        label="Magnifier Output",
        icon="magnifier",
        badge=("#5aafff", "O"),
        describe=describe_out,
        double_click=double_click,
        live_attrs=OUTPUT_LIVE_ATTRS,
    )

    for node_type in (INPUT_TYPE, OUTPUT_TYPE):
        ui.contribute("gizmo.handles", MagnifierHandles(controller, node_type))
    covered = CoveredInputs(ui)
    ui.contribute("canvas.pickers", covered.pick)
    ui.overlay(covered.paint, order=5.0)
    ui.track(canvas.add_interaction_handler(controller.after_edit))

    def _disconnect_scene() -> None:
        try:
            canvas.scene.changed.disconnect(conn_on_scene)
        except (RuntimeError, TypeError):
            pass

    conn_on_scene = canvas.scene.changed.connect(controller.on_scene_changed)
    ui.track(_disconnect_scene)
    ui.on_ui("canvas.refreshed", lambda _e=None: controller.sync_connectors())

    ui.contribute(
        "inspector.sections",
        InspectorSection(
            "magnifier",
            "Magnifier",
            30.8,
            lambda info: bool(info.nodes) and all(n["type"] in (INPUT_TYPE, OUTPUT_TYPE) for n in info.nodes),
            lambda parent, _i: MagnifierSection(ui, service, parent),
        ),
    )

    # ---- UI Commands, Actions, Shortcut & Menus --------------------------------

    def add_magnifier() -> dict[str, str]:
        sel = [n for n in session.selection.names if scene.has(n)]
        if len(sel) == 1 and scene.get_node(sel[0]).node_type not in (INPUT_TYPE, OUTPUT_TYPE):
            wb = session.world_bounds(sel[0])
            if wb and len(wb) == 4:
                iw = max(64.0, min(220.0, wb[2] * 0.35))
                ih = max(64.0, min(220.0, wb[3] * 0.35))
                x = wb[0] + (wb[2] - iw) * 0.5
                y = wb[1] + (wb[3] - ih) * 0.5
                out_x = wb[0] + wb[2] + DEFAULT_GAP
                out_y = wb[1] + (wb[3] - ih * DEFAULT_MULTIPLIER) * 0.5
                pair = app.run_command("magnifier.create", x, y, iw, ih, DEFAULT_MULTIPLIER, "rect", "callout", "smooth", [out_x, out_y])
                canvas.refresh(force=True)
                return pair

        pos = app.scene_pos_for_new_content()
        pair = app.run_command("magnifier.create", pos.x(), pos.y())
        canvas.refresh(force=True)
        return pair

    def toggle_shape() -> None:
        pairs = service.resolve_pairs()
        if not pairs:
            return
        cur = str(scene.get_node(pairs[0][1]).attrs.get("shape", "rect"))
        nxt = "circle" if cur == "rect" else "rect"
        app.run_command("magnifier.set_attrs", {"shape": nxt})

    def cycle_connector() -> None:
        pairs = service.resolve_pairs()
        if not pairs:
            return
        cur = str(scene.get_node(pairs[0][1]).attrs.get("connector", "callout"))
        idx = CONNECTORS.index(cur) if cur in CONNECTORS else 0
        nxt = CONNECTORS[(idx + 1) % len(CONNECTORS)]
        app.run_command("magnifier.set_attrs", {"connector": nxt})

    def toggle_sampling() -> None:
        pairs = service.resolve_pairs()
        if not pairs:
            return
        cur = str(scene.get_node(pairs[0][1]).attrs.get("sampling", "smooth"))
        nxt = "pixel" if cur == "smooth" else "smooth"
        app.run_command("magnifier.set_attrs", {"sampling": nxt})

    ui.command("add", add_magnifier, undoable=False, echo=False)
    ui.command("zoom_in", lambda: app.run_command("magnifier.step_multiplier", 1), undoable=False, echo=False)
    ui.command("zoom_out", lambda: app.run_command("magnifier.step_multiplier", -1), undoable=False, echo=False)
    ui.command("toggle_shape", toggle_shape, undoable=False, echo=False)
    ui.command("cycle_connector", cycle_connector, undoable=False, echo=False)
    ui.command("toggle_sampling", toggle_sampling, undoable=False, echo=False)

    a = ui.action
    a("magnifier.add", "magnifier.add", "Add Magnifier", icon="magnifier",
      keywords="magnifier loupe zoom inspect lens crop output", category="Create")
    a("magnifier.zoom_in", "magnifier.zoom_in", "Increase Magnification", icon="zoom_in",
      keywords="magnifier zoom multiplier increase up", category="Magnifier")
    a("magnifier.zoom_out", "magnifier.zoom_out", "Decrease Magnification", icon="zoom_out",
      keywords="magnifier zoom multiplier decrease down", category="Magnifier")
    a("magnifier.toggle_shape", "magnifier.toggle_shape", "Toggle Rectangle / Circle", icon="rect",
      keywords="magnifier shape rectangle circle", category="Magnifier")
    a("magnifier.cycle_connector", "magnifier.cycle_connector", "Cycle Connector Style", icon="link",
      keywords="magnifier callout line connector", category="Magnifier")
    a("magnifier.toggle_sampling", "magnifier.toggle_sampling", "Toggle Smooth / Crisp Pixel", icon="eye",
      keywords="magnifier sampling smooth pixel grid", category="Magnifier")
    a("magnifier.select_partner", "magnifier.select_partner", "Select Partner Frame", icon="magnifier",
      keywords="magnifier input output partner", category="Magnifier")

    ui.bind("Shift+M", "magnifier.add")
    ui.menu("canvas", "magnifier.add", path="Add", group="add.layout", order=3.0, when="selection.count == 0")

    for order, key in enumerate((
        "magnifier.zoom_in",
        "magnifier.zoom_out",
        "magnifier.toggle_shape",
        "magnifier.cycle_connector",
        "magnifier.toggle_sampling",
        "magnifier.select_partner",
    )):
        ui.menu("canvas", key, path="Magnifier", group="magnifier", order=order, when="magnifier.selected")
    ui.place_submenu("canvas", "Magnifier", "item", 1.7, icon="magnifier", when="magnifier.selected")

    ui.contribute("palette.buttons", PaletteButton("magnifier.add", "Magnifier", "magnifier", order=32.5))
