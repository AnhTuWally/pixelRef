"""Arrows and lines: ``annotation_line`` nodes (arrows) with the Arrow tool, and
``annotation_segment`` nodes (plain straight lines, never arrowheads) with the Line tool."""

from __future__ import annotations

from typing import Any

from pixelref.plugin_api import CAP_COLORABLE, CAP_CONTENT, CAP_ERASABLE, Attr, CommandError, NodeType

LINE_STYLES = ("solid", "dash", "dot", "dashdot", "none")
CAP_STYLES = ("round", "square", "flat")
MARKERS = ("none", "dot", "bar")
TAPERS = ("none", "end", "start", "both")  # which end(s) thin out


def _bounds(_session: Any, node: Any) -> list[float]:
    start = node.attrs.get("start", [0.0, 0.0])
    end = node.attrs.get("end", [100.0, 0.0])
    left, top = min(start[0], end[0]), min(start[1], end[1])
    return [float(left), float(top), float(abs(end[0] - start[0])) or 1.0, float(abs(end[1] - start[1])) or 1.0]


def _segment_bounds(_session: Any, node: Any) -> list[float]:
    points = node.attrs.get("points") or [[0.0, 0.0], [100.0, 0.0]]
    xs, ys = [float(p[0]) for p in points], [float(p[1]) for p in points]
    return [min(xs), min(ys), (max(xs) - min(xs)) or 1.0, (max(ys) - min(ys)) or 1.0]


LINE_TYPE = NodeType(
    name="annotation_line",
    inherits="canvas_node",
    label="Arrow",
    color_attr="color",
    capabilities=frozenset({CAP_CONTENT, CAP_ERASABLE, CAP_COLORABLE}),
    compute={"local_bounds": _bounds},
    attrs=(
        Attr("start", "float2", [0.0, 0.0], group="Line"),
        Attr("end", "float2", [100.0, 0.0], group="Line"),
        Attr("color", "color", [255, 0, 0], group="Stroke"),
        Attr("thickness", "float", 2.0, minimum=0.5, soft_min=0.5, soft_max=40.0, step=0.5, precision=1, unit="px",
             group="Stroke"),
        Attr("stroke_style", "enum", "solid", choices=LINE_STYLES, group="Stroke"),
        Attr("arrow", "flag", 0, group="Line", doc="Arrowhead at the end point"),
        Attr("arrow_start", "flag", 0, group="Line", doc="Arrowhead at the start point"),
    ),
    quick_attrs=("color", "thickness", "stroke_style", "arrow_start", "arrow"),
)

SEGMENT_TYPE = NodeType(
    name="annotation_segment",
    inherits="canvas_node",
    label="Line",
    color_attr="color",
    capabilities=frozenset({CAP_CONTENT, CAP_ERASABLE, CAP_COLORABLE}),
    compute={"local_bounds": _segment_bounds},
    attrs=(
        Attr("points", "points", [[0.0, 0.0], [100.0, 0.0]], group="Line",
             doc="Corner points [[x, y], …] in local space: two for a straight line, more for a polyline"),
        Attr("extend", "flag", 0, label="Infinite", group="Line",
             doc="Extend the line past both ends across the whole view (a guide; perspective lines)"),
        Attr("measure", "flag", 0, group="Line", doc="Show the line's length (and angle) beside it"),
        Attr("measure_unit", "flag", 0, group="Line",
             doc="Other measured lines show their length as a multiple of this line's"),
        Attr("color", "color", [255, 0, 0], group="Stroke"),
        Attr("thickness", "float", 2.0, minimum=0.5, soft_min=0.5, soft_max=40.0, step=0.5, precision=1, unit="px",
             group="Stroke"),
        Attr("stroke_style", "enum", "solid", choices=LINE_STYLES, group="Stroke"),
        Attr("cap", "enum", "round", choices=CAP_STYLES, group="Stroke", doc="How the line's ends are shaped"),
        Attr("start_marker", "enum", "none", choices=MARKERS, group="Stroke", doc="A dot or bar on the first point"),
        Attr("end_marker", "enum", "none", choices=MARKERS, group="Stroke", doc="A dot or bar on the last point"),
        Attr("taper", "enum", "none", choices=TAPERS, group="Stroke",
             doc="Thin the line out towards its end, its start or both (drawn solid)"),
        Attr("outline", "flag", 0, group="Stroke", doc="A contrasting border so the line shows on any image"),
        Attr("outline_color", "color", [0, 0, 0], group="Stroke"),
    ),
    quick_attrs=("color", "thickness", "stroke_style", "taper", "outline", "extend", "measure"),
)

# The attributes the Line tool's options carry over to new lines.
SEGMENT_STYLE = ("color", "thickness", "stroke_style", "cap", "start_marker", "end_marker", "taper", "outline",
                 "outline_color", "extend", "measure")


def activate(ctx: Any) -> None:
    ctx.register_node_type(LINE_TYPE)
    ctx.register_node_type(SEGMENT_TYPE)
    session = ctx.session

    def create_line(x1: float, y1: float, x2: float, y2: float, name: str = "Arrow", arrow: int = 1,
                    arrow_start: int = 0, **attrs: Any) -> str:
        """Create a line from (x1, y1) to (x2, y2); an arrowhead at the end by default."""
        final = session.scene.unique_name(name)
        values = {
            "translate": [round(float(x1), 3), round(float(y1), 3)],
            "start": [0.0, 0.0],
            "end": [round(float(x2) - float(x1), 3), round(float(y2) - float(y1), 3)],
            "arrow": int(bool(arrow)), "arrow_start": int(bool(arrow_start)), **attrs,
        }
        session.scene.create_node("annotation_line", final, attrs=values)
        session.selection.set([final])
        return final

    def create_polyline(points: list[Any], **attrs: Any) -> str:
        """Create a Line through ``points`` ([[x, y], …], scene space, at least two): straight
        segments corner to corner, never arrowheads. Extra keywords set its other attributes."""
        pts = [(float(p[0]), float(p[1])) for p in points]
        if len(pts) < 2:
            raise CommandError("A line needs at least two points")
        x0, y0 = pts[0]
        values = {key: value for key, value in attrs.items() if key not in ("arrow", "arrow_start", "angle_step")}
        values["translate"] = [round(x0, 3), round(y0, 3)]
        values["points"] = [[round(x - x0, 3), round(y - y0, 3)] for x, y in pts]
        final = session.scene.unique_name("Line")
        session.scene.create_node("annotation_segment", final, attrs=values)
        session.selection.set([final])
        return final

    def create_plain_line(x1: float, y1: float, x2: float, y2: float, **attrs: Any) -> str:
        """Create a plain straight line from (x1, y1) to (x2, y2): a Line, which has no arrowheads."""
        return create_polyline([[x1, y1], [x2, y2]], **attrs)

    ctx.command("create", create_line, alias="create_arrow", label="Draw Arrow")
    ctx.command("line", create_plain_line, alias="create_line", label="Draw Line")
    ctx.command("polyline", create_polyline, alias="create_polyline", label="Draw Polyline")


def activate_ui(ui: Any) -> None:
    from .ui import activate_arrow_ui

    activate_arrow_ui(ui)
