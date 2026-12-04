"""Qt side of Lines (``annotation_segment``): the item, its drawing (caps, end markers,
taper, outline), a handle on every point, the Line tool (straight lines, polylines,
angle steps, aiming at vanishing points), and the view overlay that draws infinite
lines' extensions and measurements.

Infinite extensions and measurement labels are drawn over the view, in screen
space, so the line's own bounds stay its points (framing, export and the minimap
are unaffected) and labels stay readable at any zoom.
"""

from __future__ import annotations

import math
import weakref
from typing import Any, Iterator

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QGuiApplication, QPainter, QPainterPath, QPainterPathStroker, QPen, QPolygonF
from PySide6.QtWidgets import QGraphicsItem, QWidget
from shiboken6 import isValid

from pixelref.plugin_api import Attr
from pixelref.plugin_api.ui import HANDLED, NodeItemMixin, PointerEvent, Tool, paint, theme
from pixelref.plugin_api.ui import widgets as _widgets

from . import CAP_STYLES, LINE_STYLES, MARKERS, SEGMENT_STYLE, TAPERS

NODE_TYPE = "annotation_segment"
CAPS = {"round": Qt.RoundCap, "square": Qt.SquareCap, "flat": Qt.FlatCap}
ANGLE_STEPS = ("15", "30", "45", "90")
TAPER_MIN = 0.12  # a tapered end's width, as a fraction of the full width
CLICK_SLOP = 4.0  # viewport px: less movement than this is a click, not a drag

_ITEMS: "weakref.WeakSet[SegmentItem]" = weakref.WeakSet()


# ---- Geometry helpers ------------------------------------------------------------------------


def _length(a: QPointF, b: QPointF) -> float:
    return math.hypot(b.x() - a.x(), b.y() - a.y())


def _unit(a: QPointF, b: QPointF) -> QPointF:
    length = _length(a, b)
    return (b - a) / length if length > 1e-9 else QPointF(1.0, 0.0)


def polyline_length(points: list[QPointF]) -> float:
    return sum(_length(a, b) for a, b in zip(points, points[1:]))


def point_at(points: list[QPointF], fraction: float) -> tuple[QPointF, QPointF]:
    """(point, direction) ``fraction`` of the way along the polyline."""
    remaining = polyline_length(points) * fraction
    for a, b in zip(points, points[1:]):
        seg = _length(a, b)
        if seg >= remaining and seg > 1e-9:
            return a + (b - a) * (remaining / seg), _unit(a, b)
        remaining -= seg
    return QPointF(points[-1]), _unit(points[-2], points[-1])


def snap_angle(origin: QPointF, point: QPointF, step_deg: float) -> QPointF:
    """``point`` turned about ``origin`` to the nearest multiple of ``step_deg``."""
    dx, dy = point.x() - origin.x(), point.y() - origin.y()
    step = math.radians(step_deg)
    angle = round(math.atan2(dy, dx) / step) * step
    length = math.hypot(dx, dy)
    return QPointF(origin.x() + length * math.cos(angle), origin.y() + length * math.sin(angle))


def angle_of(a: QPointF, b: QPointF) -> float:
    """Direction from ``a`` to ``b`` in degrees, counter-clockwise from the right (y up)."""
    return math.degrees(math.atan2(-(b.y() - a.y()), b.x() - a.x())) + 0.0


def taper_factor(mode: str, s: float) -> float:
    """Width at ``s`` (0 = first point, 1 = last), as a fraction of the full width."""
    if mode == "end":
        return 1.0 - (1.0 - TAPER_MIN) * s
    if mode == "start":
        return TAPER_MIN + (1.0 - TAPER_MIN) * s
    if mode == "both":
        return TAPER_MIN + (1.0 - TAPER_MIN) * math.sin(math.pi * s)
    return 1.0


# ---- Drawing ------------------------------------------------------------------------------


def style_from(values: dict[str, Any]) -> dict[str, Any]:
    """A Line's look from its attributes (or the Line tool's options)."""
    return {
        "color": _widgets.color_from(values.get("color", [255, 0, 0])),
        "stroke_style": str(values.get("stroke_style", "solid")),
        "cap": str(values.get("cap", "round")),
        "start_marker": str(values.get("start_marker", "none")),
        "end_marker": str(values.get("end_marker", "none")),
        "taper": str(values.get("taper", "none")),
        "outline": bool(values.get("outline", 0)),
        "outline_color": _widgets.color_from(values.get("outline_color", [0, 0, 0])),
        "extend": bool(values.get("extend", 0)),
        "measure": bool(values.get("measure", 0)),
        "measure_unit": bool(values.get("measure_unit", 0)),
    }


def outline_extra(thickness: float) -> float:
    """How far an outline reaches past the line on each side."""
    return max(1.5, thickness * 0.35)


def marker_reach(kind: str, thickness: float) -> float:
    if kind == "dot":
        return max(3.0, thickness * 1.6)
    if kind == "bar":
        return max(6.0, thickness * 1.8)
    return 0.0


TAPER_SAMPLES = 32  # width samples along the whole line


def taper_path(points: list[QPointF], thickness: float, mode: str, cap: str, extra: float) -> QPainterPath:
    """The outline of a tapered polyline (filled, not stroked): one outline per segment, its
    width sampled along it, joined by round corners."""
    total = polyline_length(points)

    def half_width(walked: float) -> float:
        factor = taper_factor(mode, (walked / total) if total > 1e-9 else 0.0)
        return thickness * factor / 2.0 + extra * max(0.35, factor)  # an outline thins out with the line

    path = QPainterPath()
    path.setFillRule(Qt.WindingFill)
    last = len(points) - 1
    walked = 0.0
    for i in range(last):
        a, b = points[i], points[i + 1]
        seg = _length(a, b)
        d = _unit(a, b)
        n = QPointF(-d.y(), d.x())
        steps = max(1, math.ceil(TAPER_SAMPLES * seg / total)) if total > 1e-9 else 1
        samples = [(a + (b - a) * (k / steps), half_width(walked + seg * k / steps)) for k in range(steps + 1)]
        if cap == "square":  # a square end reaches half its width past the point
            if i == 0:
                samples.insert(0, (a - d * samples[0][1], samples[0][1]))
            if i + 1 == last:
                samples.append((b + d * samples[-1][1], samples[-1][1]))
        left = [p + n * w for p, w in samples]
        right = [p - n * w for p, w in reversed(samples)]
        piece = QPainterPath()
        piece.addPolygon(QPolygonF(left + right))
        piece.closeSubpath()
        path = path.united(piece)
        walked += seg
        if i + 1 < last or cap == "round":  # round corners, and a round last end
            dot = QPainterPath()
            w = half_width(walked)
            dot.addEllipse(b, w, w)
            path = path.united(dot)
    if cap == "round":
        dot = QPainterPath()
        w = half_width(0.0)
        dot.addEllipse(points[0], w, w)
        path = path.united(dot)
    return path


def _marker(painter: QPainter, kind: str, at: QPointF, toward: QPointF, thickness: float, color: QColor,
            extra: float) -> None:
    if kind == "dot":
        radius = marker_reach("dot", thickness) + extra
        painter.setPen(Qt.NoPen)
        painter.setBrush(color)
        painter.drawEllipse(at, radius, radius)
    elif kind == "bar":
        d = _unit(at, toward)
        n = QPointF(-d.y(), d.x()) * marker_reach("bar", thickness)
        painter.setPen(QPen(color, max(1.5, thickness * 0.8) + 2.0 * extra, Qt.SolidLine, Qt.RoundCap))
        painter.setBrush(Qt.NoBrush)
        painter.drawLine(at + n, at - n)


def _paint_pass(painter: QPainter, points: list[QPointF], style: dict[str, Any], thickness: float, color: QColor,
                extra: float, cache: dict[Any, QPainterPath] | None) -> None:
    if style["taper"] != "none":
        key = ("taper", extra)
        path = cache.get(key) if cache is not None else None
        if path is None:
            path = taper_path(points, thickness, style["taper"], style["cap"], extra)
            if cache is not None:
                cache[key] = path
        painter.setPen(Qt.NoPen)
        painter.setBrush(color)
        painter.drawPath(path)
    elif style["stroke_style"] != "none":
        pen_style = paint.PEN_STYLES.get(style["stroke_style"], Qt.SolidLine)
        width = thickness + 2.0 * extra
        pen = QPen(color, width, pen_style, CAPS.get(style["cap"], Qt.RoundCap), Qt.RoundJoin)
        if extra and pen_style != Qt.SolidLine:
            # Dashes are measured in pen widths: keep the outline's dashes under the line's.
            pattern = QPen(color, thickness, pen_style).dashPattern()
            pen.setDashPattern([value * thickness / width for value in pattern])
        painter.setPen(pen)
        painter.setBrush(Qt.NoBrush)
        painter.drawPolyline(QPolygonF(points))
    _marker(painter, style["start_marker"], points[0], points[1], thickness, color, extra)
    _marker(painter, style["end_marker"], points[-1], points[-2], thickness, color, extra)


def paint_segment(painter: QPainter, points: list[QPointF], style: dict[str, Any], thickness: float,
                  cache: dict[Any, QPainterPath] | None = None) -> None:
    """Draw a Line through ``points`` (an outline pass under it when it has one)."""
    if len(points) < 2:
        return
    painter.save()
    painter.setRenderHint(QPainter.Antialiasing, True)
    if style["outline"]:
        _paint_pass(painter, points, style, thickness, style["outline_color"], outline_extra(thickness), cache)
    _paint_pass(painter, points, style, thickness, style["color"], 0.0, cache)
    painter.restore()


# ---- The item -----------------------------------------------------------------------------


class SegmentItem(NodeItemMixin, QGraphicsItem):
    MIN_HIT_WIDTH = 10.0

    def __init__(self, node_name: str) -> None:
        super().__init__()
        self._init_node(node_name, NODE_TYPE, None)
        self._points = [QPointF(0.0, 0.0), QPointF(100.0, 0.0)]
        self._thickness = 2.0
        self.style = style_from({})
        self._cache: dict[Any, QPainterPath] = {}
        self.setFlag(QGraphicsItem.ItemIsSelectable, True)
        self.setFlag(QGraphicsItem.ItemIsMovable, True)
        self.setFlag(QGraphicsItem.ItemSendsGeometryChanges, True)
        _ITEMS.add(self)

    def apply_attrs(self, attrs: dict[str, Any]) -> None:
        self.prepareGeometryChange()
        points = attrs.get("points") or []
        if len(points) < 2:
            points = [[0.0, 0.0], [100.0, 0.0]]
        self._points = [QPointF(float(p[0]), float(p[1])) for p in points]
        self._thickness = max(0.5, float(attrs.get("thickness", 2.0)))
        self.style = style_from(attrs)
        self._cache = {}
        self.update()

    @property
    def thickness(self) -> float:
        return self._thickness

    def points(self) -> list[QPointF]:
        """The corner points, in local coordinates."""
        return [QPointF(p) for p in self._points]

    def scene_points(self) -> list[QPointF]:
        st = self.sceneTransform()
        return [st.map(p) for p in self._points]

    def scene_length(self) -> float:
        return polyline_length(self.scene_points())

    def endpoint(self, which: str) -> QPointF:
        """Local position of the ``"start"`` (first) or ``"end"`` (last) point."""
        return QPointF(self._points[0] if which == "start" else self._points[-1])

    def set_point(self, index: int, point: QPointF) -> None:
        self.prepareGeometryChange()
        self._points[index] = QPointF(point)
        self._cache = {}
        self.update()
        self._notify_moved()

    def commit_values(self) -> dict[str, Any]:
        values = self.transform_attrs()
        values["points"] = [[round(p.x(), 3), round(p.y(), 3)] for p in self._points]
        return values

    def outline_path(self) -> QPainterPath:
        """Selection outline: along the line itself (scene coordinates)."""
        path = QPainterPath()
        path.addPolygon(QPolygonF(self.scene_points()))
        return path

    def content_rect(self) -> QRectF:
        rect = QPolygonF(self._points).boundingRect()
        # Give straight horizontal/vertical lines some extent so the gizmo stays usable.
        pad_w = max(0.0, 1.0 - rect.width()) / 2.0
        pad_h = max(0.0, 1.0 - rect.height()) / 2.0
        return rect.adjusted(-pad_w, -pad_h, pad_w, pad_h)

    def boundingRect(self) -> QRectF:
        reach = max(self._thickness, self.MIN_HIT_WIDTH) / 2.0
        if self.style["cap"] == "square":
            reach = max(reach, self._thickness * 0.75)
        for kind in (self.style["start_marker"], self.style["end_marker"]):
            reach = max(reach, marker_reach(kind, self._thickness) + self._thickness)
        if self.style["outline"]:
            reach += outline_extra(self._thickness)
        pad = reach + 1.0
        return self.content_rect().adjusted(-pad, -pad, pad, pad)

    def shape(self) -> QPainterPath:
        path = QPainterPath()
        path.addPolygon(QPolygonF(self._points))
        stroker = QPainterPathStroker()
        stroker.setWidth(max(self._thickness, self.MIN_HIT_WIDTH))
        stroker.setCapStyle(Qt.RoundCap)
        stroker.setJoinStyle(Qt.RoundJoin)
        return stroker.createStroke(path)

    def itemChange(self, change, value):  # noqa: ANN001
        if change == QGraphicsItem.ItemPositionHasChanged:
            self._notify_moved()
        return super().itemChange(change, value)

    def paint_content(self, painter: QPainter, option, widget=None) -> None:  # noqa: ANN001
        paint_segment(painter, self._points, self.style, self._thickness, self._cache)


def live_items(qscene: Any) -> Iterator[SegmentItem]:
    """The Line items currently in ``qscene``."""
    for item in list(_ITEMS):
        if isValid(item) and item.scene() is qscene:
            yield item


# ---- Vanishing points ------------------------------------------------------------------------


def infinite_rays(qscene: Any) -> list[tuple[QPointF, QPointF]]:
    """(point, direction) of every infinite line's end segments (scene coordinates)."""
    rays = []
    for item in live_items(qscene):
        if item.style["extend"] and item.isVisible():
            pts = item.scene_points()
            rays.append((pts[0], _unit(pts[0], pts[1])))
            if len(pts) > 2:
                rays.append((pts[-1], _unit(pts[-2], pts[-1])))
    return rays


def vanishing_points(qscene: Any) -> list[QPointF]:
    """Where infinite lines meet (each pair that isn't nearly parallel)."""
    rays = infinite_rays(qscene)
    found = []
    min_sin = math.sin(math.radians(0.5))
    for i, (p, d) in enumerate(rays):
        for q, e in rays[i + 1:]:
            cross = d.x() * e.y() - d.y() * e.x()
            if abs(cross) < min_sin:
                continue
            w = q - p
            t = (w.x() * e.y() - w.y() * e.x()) / cross
            found.append(p + d * t)
    return found


def aim_at_vanishing_point(origin: QPointF, point: QPointF, vps: list[QPointF]) -> tuple[QPointF, QPointF | None]:
    """``point`` moved onto the line from ``origin`` through the vanishing point it is
    closest in direction to (towards or away from it); (point, that vanishing point)."""
    if not vps or _length(origin, point) < 1e-9:
        return point, None
    want = _unit(origin, point)
    best, best_cos = None, -1.0
    for vp in vps:
        if _length(origin, vp) < 1e-6:
            continue
        d = _unit(origin, vp)
        cos = abs(d.x() * want.x() + d.y() * want.y())
        if cos > best_cos:
            best, best_cos = vp, cos
    if best is None:
        return point, None
    d = _unit(origin, best)
    t = (point.x() - origin.x()) * d.x() + (point.y() - origin.y()) * d.y()
    return origin + d * t, best


# ---- Handles ------------------------------------------------------------------------------


def angle_step(ui: Any) -> float:
    tool = ui.tools.get("line") if ui is not None else None
    try:
        return float(tool.options.get("angle_step")) if tool is not None else 45.0
    except (TypeError, ValueError):
        return 45.0


class SegmentHandles:
    """A selected Line shows a handle on every point instead of a box."""

    node_type = NODE_TYPE
    labels = {"segment_point": "Move line point"}

    def build(self, gizmo: Any, view: Any, item: Any, g: dict[str, Any]) -> dict[str, Any]:
        st = item.sceneTransform()
        points = [st.map(p) for p in item.points()]
        rect = item.content_rect()
        corners_scene = [st.map(p) for p in (rect.topLeft(), rect.topRight(), rect.bottomRight(), rect.bottomLeft())]
        center = QPointF(sum(p.x() for p in points) / len(points), sum(p.y() for p in points) / len(points))
        return {
            "line": True,
            "targets": [item],
            "single": True,
            "corners_scene": corners_scene,
            "corners_vp": [view.to_viewport(p) for p in corners_scene],
            "center_scene": center,
            "handles_vp": {f"p{i}": view.to_viewport(p) for i, p in enumerate(points)},
        }

    def hit(self, gizmo: Any, view: Any, g: dict[str, Any], pos: QPointF) -> str:
        # Later points win when they overlap, so a zero-length line can be pulled out.
        for name, point in reversed(list(g["handles_vp"].items())):
            if math.hypot(pos.x() - point.x(), pos.y() - point.y()) <= gizmo.HANDLE_HIT + 2.0:
                return name
        return ""

    def start(self, gizmo: Any, handle: str, g: dict[str, Any], item: Any) -> str:
        return "segment_point"

    def cursor(self, gizmo: Any, handle: str, g: dict[str, Any], view: Any) -> Any:
        return Qt.CrossCursor

    def drag(self, gizmo: Any, op: dict[str, Any], m: QPointF, modifiers: Any, view: Any) -> None:
        """Drag one point; Shift snaps the angle to its neighbour (the Line tool's step)."""
        item, s0, _l0, _parent_inv, _rotation = op["targets"][0]
        index = int(op["handle"][1:])
        points = item.points()
        neighbour = s0.map(points[index - 1] if index > 0 else points[1])
        step = angle_step(getattr(gizmo, "ui", None))
        if modifiers & Qt.ShiftModifier:
            m = snap_angle(neighbour, m, step)
        item.set_point(index, s0.inverted()[0].map(m))
        gizmo.ui.status(f"Length {_length(neighbour, m):.0f}px · angle {round(angle_of(neighbour, m))}° "
                        f"(Shift snaps {step:g}°)")

    def paint(self, gizmo: Any, view: Any, painter: QPainter, g: dict[str, Any]) -> bool:
        painter.setPen(QPen(theme.ACCENT, 1.5))
        painter.setBrush(QColor("#ffffff"))
        handles = list(g["handles_vp"].values())
        for i, point in enumerate(handles):
            radius = 5.5 if i in (0, len(handles) - 1) else 4.5
            painter.drawEllipse(point, radius, radius)
        return True


# ---- The Line tool ------------------------------------------------------------------------


class LineTool(Tool):
    """Plain straight lines and polylines (``annotation_segment``, never arrowheads)."""

    id = "line"
    title = "Line"
    action_text = "Line Tool"
    icon = "line"
    tooltip = "Draw straight line (L) · click, click… for a polyline · drag its points to adjust it"
    keywords = "line straight segment polyline guide perspective vanishing measure ruler draw annotation"
    shortcuts = ("L",)
    order = 21.5
    cursor = Qt.CrossCursor
    gizmo = "handles"
    uses_brush_color = True
    color_option = "color"
    width_option = "thickness"
    creates = NODE_TYPE
    option_specs = (
        Attr("color", "color", [255, 64, 64], label="Color"),
        Attr("thickness", "float", 4.0, minimum=0.5, maximum=200.0, soft_min=0.5, soft_max=40.0, step=0.5,
             precision=1, unit="px", label="Width"),
        Attr("stroke_style", "enum", "solid", choices=LINE_STYLES, label="Line"),
        Attr("cap", "enum", "round", choices=CAP_STYLES, label="Ends"),
        Attr("start_marker", "enum", "none", choices=MARKERS, label="Start marker"),
        Attr("end_marker", "enum", "none", choices=MARKERS, label="End marker"),
        Attr("taper", "enum", "none", choices=TAPERS, label="Taper"),
        Attr("outline", "flag", 0, label="Outline"),
        Attr("outline_color", "color", [0, 0, 0], label="Outline color"),
        Attr("extend", "flag", 0, label="Infinite"),
        Attr("measure", "flag", 0, label="Measure"),
        Attr("angle_step", "enum", "45", choices=ANGLE_STEPS, label="Shift snaps (°)"),
    )
    options_title = "Line options"
    hint = ("Drag: a line · click, click…: a polyline (Enter / double-click ends it, Backspace takes a point back) · "
            "Shift snaps the angle · Ctrl aims at vanishing points · Esc / V to finish")

    def __init__(self, ui: Any) -> None:
        super().__init__(ui)
        self.op: dict[str, Any] | None = None

    @property
    def busy(self) -> bool:
        return self.op is not None

    @property
    def step(self) -> float:
        try:
            return float(self.options.get("angle_step"))
        except (TypeError, ValueError):
            return 45.0

    def style_values(self) -> dict[str, Any]:
        values = self.options.as_dict()
        return {key: values[key] for key in SEGMENT_STYLE if key in values}

    # ---- Drawing --------------------------------------------------------------------------

    def _constrain(self, origin: QPointF, point: QPointF, shift: bool, ctrl: bool, view: Any) -> QPointF:
        if ctrl:
            aimed, vp = aim_at_vanishing_point(origin, point, vanishing_points(view.scene()))
            if vp is not None:
                return aimed
        if shift:
            return snap_angle(origin, point, self.step)
        return point

    def _track(self, e: PointerEvent) -> None:
        op = self.op
        point = e.view.to_scene(e.pos)
        op["hover"] = self._constrain(op["points"][-1], point, e.shift, e.ctrl, e.view)
        op["ctrl"] = e.ctrl
        length = _length(op["points"][-1], op["hover"])
        self.ui.status(f"Length {length:.0f}px · angle {round(angle_of(op['points'][-1], op['hover']))}°")
        e.view.viewport().update()

    def pointer(self, e: PointerEvent) -> str | None:
        op = self.op
        if e.kind == "press" and e.button == Qt.LeftButton:
            if op is not None and op["mode"] == "poly" and e.view is op["view"]:
                self._track(e)
                op["points"].append(QPointF(op["hover"]))
                return HANDLED
            self.op = {"mode": "pending", "points": [e.scene_pos], "hover": e.scene_pos, "view": e.view,
                       "press_vp": QPointF(e.pos), "ctrl": False}
            return HANDLED
        if op is None:
            return None
        if e.kind == "double":
            if op["mode"] == "poly":
                self.finish()
            return HANDLED
        if e.kind == "move":
            if op["mode"] == "pending" and _length(op["press_vp"], e.pos) > CLICK_SLOP:
                op["mode"] = "drag"
            self._track(e)
            return HANDLED
        if e.kind == "release":
            if op["mode"] == "drag":
                op["points"].append(QPointF(op["hover"]))
                self.finish()
            elif op["mode"] == "pending":
                op["mode"] = "poly"  # a click: the start of a polyline
                e.view.viewport().update()
            return HANDLED
        return None

    def hover(self, e: PointerEvent) -> None:
        if self.op is not None and self.op["mode"] == "poly" and e.view is self.op["view"]:
            self._track(e)

    def claims_key(self, key: int, modifiers: Qt.KeyboardModifiers) -> bool:
        return self.op is not None and self.op["mode"] == "poly" and key in (Qt.Key_Return, Qt.Key_Enter,
                                                                              Qt.Key_Backspace)

    def key(self, e: Any) -> str | None:
        if e.kind != "press" or self.op is None or self.op["mode"] != "poly":
            return None
        if e.key in (Qt.Key_Return, Qt.Key_Enter):
            self.finish()
            return HANDLED
        if e.key == Qt.Key_Backspace:
            if len(self.op["points"]) > 1:
                self.op["points"].pop()
            else:
                self.op = None
            e.view.viewport().update()
            return HANDLED
        return None

    def cancel(self) -> bool:
        """Esc: a polyline in progress is kept (if it has a segment); a drag is dropped."""
        if self.op is None:
            return False
        if self.op["mode"] == "poly" and len(self.op["points"]) >= 2:
            self.finish()
        else:
            view = self.op["view"]
            self.op = None
            view.viewport().update()
        return True

    def finish(self) -> None:
        op, self.op = self.op, None
        if op is None:
            return
        view = op["view"]
        view.viewport().update()
        points: list[QPointF] = []
        for point in op["points"]:  # drop points that land on the one before (double-click, stray clicks)
            if points and _length(view.to_viewport(points[-1]), view.to_viewport(point)) <= CLICK_SLOP:
                continue
            points.append(point)
        if len(points) >= 2:
            self.app.run_command("arrow.polyline", [[p.x(), p.y()] for p in points], **self.style_values())

    # ---- Look -----------------------------------------------------------------------------

    def banner(self, view: Any) -> str | None:
        if self.op is not None and self.op["mode"] == "poly":
            return "╱  Polyline · click to add points · Enter / double-click / Esc ends it · Backspace takes one back"
        return (f"╱  Line · drag to draw, click-click for a polyline (Shift snaps {self.step:g}°, Ctrl aims at "
                "vanishing points)   —   Esc / V to finish")

    def paint_overlay(self, view: Any, painter: QPainter) -> None:
        op = self.op
        if op is None or op["view"] is not view:
            return
        points = [view.to_viewport(p) for p in op["points"]]
        if op["mode"] != "pending":
            points.append(view.to_viewport(op["hover"]))
        thickness = max(1.0, float(self.options.get("thickness")) * view.zoom_level())
        if len(points) >= 2:
            paint_segment(painter, points, style_from(self.options.as_dict()), thickness)
        if op["mode"] == "poly":
            painter.setPen(QPen(theme.ACCENT, 1.5))
            painter.setBrush(QColor("#ffffff"))
            for point in points[:-1]:
                painter.drawEllipse(point, 3.5, 3.5)
        if op.get("ctrl") or QGuiApplication.keyboardModifiers() & Qt.ControlModifier:
            paint_vanishing_points(view, painter)

    def options_panel(self, parent: QWidget) -> QWidget:
        names = [n for n in self.options.specs if n not in ("color", "thickness")]
        return self.ui.service("brush").make_tool_panel(self, parent, names=names)


def paint_vanishing_points(view: Any, painter: QPainter) -> None:
    area = QRectF(view.viewport().rect())
    painter.save()
    painter.setRenderHint(QPainter.Antialiasing, True)
    painter.setPen(QPen(theme.ACCENT, 1.5))
    painter.setBrush(Qt.NoBrush)
    for vp in vanishing_points(view.scene()):
        point = view.to_viewport(vp)
        if not area.adjusted(-10, -10, 10, 10).contains(point):
            continue
        painter.drawEllipse(point, 6.0, 6.0)
        painter.drawLine(point + QPointF(-10, 0), point + QPointF(10, 0))
        painter.drawLine(point + QPointF(0, -10), point + QPointF(0, 10))
    painter.restore()


# ---- View overlay: infinite extensions and measurements ---------------------------------------


def measure_text(item: SegmentItem, unit: SegmentItem | None) -> str:
    points = item.scene_points()
    length = polyline_length(points)
    text = f"{length:.0f} px"
    if unit is item:
        text = f"1 unit · {text}"
    elif unit is not None:
        unit_length = unit.scene_length()
        if unit_length > 1e-6:
            text = f"×{length / unit_length:.2f} · {text}"
    if len(points) == 2:
        text += f" · {round(angle_of(points[0], points[1]))}°"
    return text


def _scale_of(item: Any) -> float:
    st = item.sceneTransform()
    return math.hypot(st.m11(), st.m12()) or 1.0


def _paint_extension(view: Any, painter: QPainter, item: SegmentItem, points: list[QPointF]) -> None:
    area = QRectF(view.viewport().rect())
    reach = math.hypot(area.width(), area.height())
    thickness = max(1.0, item.thickness * _scale_of(item) * view.zoom_level())
    pen_style = paint.PEN_STYLES.get(item.style["stroke_style"], Qt.SolidLine)
    if item.style["stroke_style"] == "none":
        pen_style = Qt.DashLine
    ends = [(points[0], _unit(points[1], points[0])), (points[-1], _unit(points[-2], points[-1]))]
    passes = [(item.style["color"], thickness)]
    if item.style["outline"]:
        passes.insert(0, (item.style["outline_color"], thickness + 2.0 * outline_extra(thickness)))
    for color, width in passes:
        painter.setPen(QPen(color, width, pen_style, CAPS.get(item.style["cap"], Qt.RoundCap)))
        for start, d in ends:
            far = reach + _length(start, area.center())
            painter.drawLine(start, start + d * far)


def _paint_label(view: Any, painter: QPainter, text: str, points: list[QPointF], offset: float) -> None:
    mid, d = point_at(points, 0.5)
    n = QPointF(-d.y(), d.x())
    if n.y() > 0 or (abs(n.y()) < 1e-6 and n.x() < 0):
        n = -n  # above the line
    font = painter.font()
    font.setPixelSize(11)
    painter.setFont(font)
    metrics = painter.fontMetrics()
    width, height = metrics.horizontalAdvance(text) + 10, metrics.height() + 4
    # Far enough along the normal that the box clears the line, whatever its slope.
    clearance = width / 2.0 * abs(n.x()) + height / 2.0 * abs(n.y())
    anchor = mid + n * (offset + clearance + 4.0)
    box = QRectF(anchor.x() - width / 2.0, anchor.y() - height / 2.0, width, height)
    painter.setPen(Qt.NoPen)
    painter.setBrush(QColor(20, 20, 24, 210))
    painter.drawRoundedRect(box, 4.0, 4.0)
    painter.setPen(QColor("#f2f2f2"))
    painter.drawText(box, Qt.AlignCenter, text)


def paint_segments_overlay(view: Any, painter: QPainter) -> None:
    qscene = view.scene()
    viewport = view.viewport()
    items = [item for item in live_items(qscene)
             if (item.style["extend"] or item.style["measure"]) and item.isVisible() and item.paint_allowed(viewport)]
    if not items:
        return
    unit = next((item for item in live_items(qscene) if item.style["measure_unit"]), None)
    painter.save()
    painter.setRenderHint(QPainter.Antialiasing, True)
    for item in items:
        points = [view.to_viewport(p) for p in item.scene_points()]
        if item.style["extend"]:
            _paint_extension(view, painter, item, points)
    for item in items:
        if item.style["measure"]:
            points = [view.to_viewport(p) for p in item.scene_points()]
            offset = item.thickness * _scale_of(item) * view.zoom_level() / 2.0
            _paint_label(view, painter, measure_text(item, unit), points, offset)
    painter.restore()


def activate_segment_ui(ui: Any) -> None:
    from pixelref.plugin_api.contracts import StrokeStyle

    def factory(_canvas: Any, node: dict[str, Any]) -> SegmentItem:
        item = SegmentItem(node["name"])
        item.apply_attrs(node.get("attrs", {}))
        return item

    ui.node_ui(NODE_TYPE, factory=factory, label="Line", icon="line", badge=("#d27b7b", "L"))
    ui.register_tool(LineTool(ui))
    ui.contribute("gizmo.handles", SegmentHandles())
    ui.contribute("stroke.styles", StrokeStyle(NODE_TYPE, color_attr="color"))
    ui.overlay(paint_segments_overlay, order=40.0)
