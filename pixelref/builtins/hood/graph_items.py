"""The Node Editor's graphics items: painted nodes with plug rows and ports, wires and stubs.

Nothing here embeds widgets: rows, values and ports are painted, and the editor opens one floating
editor on demand. Node bodies are cached (``DeviceCoordinateCache``) and drawn with less detail as
you zoom out (values go below 0.6, plug rows below 0.35, everything but a flat box below 0.2).
"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QFont, QFontMetricsF, QPainter, QPainterPath, QPainterPathStroker, QPen, QPolygonF
from PySide6.QtWidgets import QGraphicsItem, QStyleOptionGraphicsItem

from . import plugs as P

NODE_W = 210.0
HEADER_H = 26.0
ROW_H = 18.0
GROUP_H = 14.0
PORT_R = 4.5
SNAP = 12.0
NAME_X = 12.0     # where a plug's name starts
EXPANDER_X = 11.0  # the ▸/▾ of a compound plug (translate, color, crop…)
INDENT = 14.0     # components sit under their compound

BG = QColor(30, 34, 42)
BODY = QColor(40, 45, 56)
BODY_SELECTED = QColor(52, 60, 76)
BORDER = QColor(64, 72, 88)
SELECTED = QColor("#3d8ef0")
TEXT = QColor(218, 224, 235)
MUTED = QColor(138, 147, 163)
DRIVEN = QColor(212, 176, 72)
ERROR = QColor(230, 96, 96)
GRID = QColor(255, 255, 255, 10)

CATEGORY = {
    "board": QColor(61, 120, 200),
    "container": QColor(48, 150, 140),
    "link": QColor(90, 130, 170),
    "data": QColor(120, 104, 160),
    "utility": QColor(214, 128, 52),
    "time": QColor(84, 170, 96),
    "effect": QColor(160, 88, 190),
    "colour": QColor(205, 84, 130),
}
FAMILY_COLOR = {
    "number": QColor(120, 196, 255),
    "vector": QColor(110, 220, 190),
    "color": QColor(240, 140, 180),
    "text": QColor(230, 200, 110),
    "ref": QColor(176, 176, 190),
    "any": QColor(150, 150, 150),
}
WIRE = {"conn": QColor(196, 206, 222), "ref": QColor(150, 156, 170), "chain": QColor(150, 110, 190),
        "hier": QColor(90, 100, 118)}


def family(attr: Any) -> str:
    return P.FAMILY.get(attr.type, "any")


def port_color(attr: Any) -> QColor:
    return FAMILY_COLOR.get(family(attr), FAMILY_COLOR["any"])


def draw_port(painter: QPainter, center: QPointF, attr: Any, filled: bool, highlight: bool = False,
              dim: bool = False, partial: bool = False) -> None:
    """A port: shape and colour both say the kind (● number, ○ vector, ◆ colour, ■ reference, ▲ text).
    ``partial``: some of a compound's components are wired (a dot in an open port)."""
    color = QColor(port_color(attr))
    if dim:
        color.setAlpha(60)
    r = PORT_R + (1.5 if highlight else 0.0)
    painter.setPen(QPen(color.lighter(130) if highlight else color, 1.4))
    painter.setBrush(color if filled else QColor(BODY))
    kind = family(attr)
    if kind == "color":
        painter.drawPolygon(QPolygonF([center + QPointF(0, -r), center + QPointF(r, 0), center + QPointF(0, r),
                                       center + QPointF(-r, 0)]))
    elif kind == "ref":
        painter.drawRect(QRectF(center.x() - r * 0.85, center.y() - r * 0.85, r * 1.7, r * 1.7))
    elif kind == "text":
        # Box-centred on the row (a triangle hung from its apex sits visibly low).
        painter.drawPolygon(QPolygonF([center + QPointF(0, -r * 0.85), center + QPointF(r, r * 0.85),
                                       center + QPointF(-r, r * 0.85)]))
    elif kind == "vector":
        painter.setBrush(QColor(BODY))
        painter.drawEllipse(center, r, r)
        if filled:
            painter.setBrush(color)
            painter.drawEllipse(center, r * 0.45, r * 0.45)
    else:
        painter.drawEllipse(center, r, r)
    if partial and not filled:
        painter.setPen(Qt.NoPen)
        painter.setBrush(color)
        painter.drawEllipse(center, r * 0.38, r * 0.38)


def is_component(path: str) -> bool:
    """``translate.x``, ``color.r``: one part of a compound plug."""
    return "." in path and "/" not in path


def is_compound(plug: Any) -> bool:
    return plug.attr.type in P.COMPONENTS and "." not in plug.path and "/" not in plug.path


def format_value(attr: Any, value: Any) -> str:
    if value is None:
        return "—"
    kind = attr.type
    if kind in ("bool", "flag"):
        return "on" if value else "off"
    if kind == "float":
        scale = attr.display_scale or 1.0
        unit = attr.unit or ""
        number = float(value) * scale
        text = f"{number:.3f}".rstrip("0").rstrip(".")
        return f"{text}{(' ' + unit) if unit and unit != '%' else unit}"
    if kind == "int":
        return str(value)
    if kind in ("float2", "rect") and isinstance(value, (list, tuple)):
        return ", ".join(f"{float(v):.4g}" for v in value)
    if kind in ("node_ref",):
        return "linked" if value else "—"
    if kind in ("node_refs", "string_list") and isinstance(value, list):
        return f"{len(value)} item{'s' if len(value) != 1 else ''}"
    if kind in ("color", "color4"):
        return ""
    text = str(value)
    return text if len(text) <= 22 else text[:20] + "…"


class Row:
    __slots__ = ("plug", "y", "group", "value", "driven", "connected_in", "connected_out", "depth", "expander",
                 "partial_in", "partial_out")

    def __init__(self, plug: Any, y: float, group: bool = False) -> None:
        self.plug = plug
        self.y = y
        self.group = group
        self.value: Any = None
        self.driven = ""
        self.connected_in = False
        self.connected_out = False
        self.depth = 0  # 1 for a component under its compound
        self.expander: bool | None = None  # a compound: open (True) or closed (False)
        self.partial_in = False  # some components wired in (or out)
        self.partial_out = False


class NodeItem(QGraphicsItem):
    """One node: a header (category colour, title, type) and a row per shown plug."""

    def __init__(self, editor: Any, vnode: Any) -> None:
        super().__init__()
        self.editor = editor
        self.vnode = vnode
        self.key = vnode.key
        self.level = 2
        self.rows: list[Row] = []
        self.dim = False
        self.hover_port: tuple[str, str] | None = None
        self.drag_state: dict[str, Any] | None = None  # compat info while a wire is dragged
        self.stubs: dict[tuple[str, str], int] = {}
        self.height = HEADER_H
        self.setFlag(QGraphicsItem.ItemIsMovable, True)
        self.setFlag(QGraphicsItem.ItemIsSelectable, True)
        self.setFlag(QGraphicsItem.ItemSendsGeometryChanges, True)
        self.setCacheMode(QGraphicsItem.DeviceCoordinateCache)
        self.setAcceptHoverEvents(True)
        self.setZValue(1.0)

    # ---- Content --------------------------------------------------------------------------

    def set_content(self, vnode: Any, level: int, connected: set[str], values: dict[str, Any],
                    driven: dict[str, str], stubs: dict[tuple[str, str], int], ins: set[str], outs: set[str],
                    open_compounds: set[str] | frozenset[str] = frozenset()) -> None:
        """Lay out the rows. Compound plugs (translate, color, crop…) get an expander: open, their
        components sit indented under them, each with its own ports; closed, wires to a component
        end on the compound's port, which shows a dot."""
        self.prepareGeometryChange()
        self.vnode = vnode
        self.level = level
        self.stubs = stubs
        rows: list[Row] = []
        y = HEADER_H
        if level >= 2:
            # Compounds some of whose components are wired.
            wired_parts: dict[str, set[str]] = {}
            for path in connected:
                if is_component(path):
                    wired_parts.setdefault(path.split(".", 1)[0], set()).add(path)

            def shown(plug: Any) -> bool:
                path = plug.path
                if path == P.SELF:
                    return level >= 3 or path in connected
                if is_component(path):
                    parent = path.split(".", 1)[0]
                    if parent not in open_compounds:
                        return False
                    return level >= 3 or path in connected
                if level >= 3:
                    return True
                return path in connected or path in wired_parts

            visible = [plug for plug in vnode.plugs if shown(plug)]
            # A heading only for groups of two or more shown plugs: "TAGS" over a lone "Tags" row
            # says nothing twice. (Components count with their compound.)
            sizes: dict[str, int] = {}
            if level >= 3:
                for plug in visible:
                    if plug.path != P.SELF and not is_component(plug.path):
                        sizes[plug.group or ""] = sizes.get(plug.group or "", 0) + 1
            last_group = None
            for plug in visible:
                if plug.path == P.SELF:
                    rows.append(Row(plug, y))
                    y += ROW_H
                    continue
                component = is_component(plug.path)
                group = plug.group or ""
                if not component and level >= 3 and group != last_group and group and sizes.get(group, 0) > 1:
                    rows.append(Row(None, y, group=True))
                    rows[-1].value = group
                    y += GROUP_H
                if not component:
                    last_group = group
                row = Row(plug, y)
                row.value = values.get(plug.path)
                row.driven = driven.get(plug.path, "")
                row.connected_in = plug.path in ins
                row.connected_out = plug.path in outs
                if component:
                    row.depth = 1
                elif is_compound(plug):
                    row.expander = plug.path in open_compounds
                    parts = wired_parts.get(plug.path, set())
                    row.partial_in = bool(parts & ins)
                    row.partial_out = bool(parts & outs)
                rows.append(row)
                y += ROW_H
        self.rows = rows
        self.height = y + (6.0 if rows else 0.0)
        self.update()

    def row_for(self, path: str) -> Row | None:
        for row in self.rows:
            if row.plug is not None and row.plug.path == path:
                return row
        return None

    # ---- Geometry -------------------------------------------------------------------------

    def boundingRect(self) -> QRectF:  # noqa: N802
        return QRectF(-PORT_R - 4, -2, NODE_W + 2 * PORT_R + 8, self.height + 4)

    def body_rect(self) -> QRectF:
        return QRectF(0, 0, NODE_W, self.height)

    def port_pos(self, path: str, side: str) -> QPointF:
        """Local position of a plug's port ("in" left, "out" right); the header for "" or a hidden plug."""
        row = self.row_for(path) if path else None
        if row is None and path and is_component(path):  # a closed compound: its port stands in
            row = self.row_for(path.split(".", 1)[0])
        y = row.y + ROW_H / 2 if row is not None else HEADER_H / 2
        return QPointF(0.0 if side == "in" else NODE_W, y)

    def scene_port(self, path: str, side: str) -> QPointF:
        return self.mapToScene(self.port_pos(path, side))

    def port_at(self, local: QPointF, radius: float = SNAP) -> tuple[Any, str] | None:
        """(plug, side) of the port near ``local``."""
        best = None
        best_d = radius
        for row in self.rows:
            if row.plug is None:
                continue
            for side in ("in", "out"):
                if side == "in" and row.plug.direction not in ("in", "both"):
                    continue
                if side == "out" and row.plug.direction not in ("out", "both"):
                    continue
                pos = self.port_pos(row.plug.path, side)
                d = (pos - local).manhattanLength()
                if d < best_d:
                    best, best_d = (row.plug, side), d
        return best

    def row_at(self, local: QPointF) -> Row | None:
        for row in self.rows:
            if row.plug is not None and row.y <= local.y() < row.y + ROW_H and 0 <= local.x() <= NODE_W:
                return row
        return None

    def expander_rect(self, row: Row) -> QRectF:
        return QRectF(EXPANDER_X - 3, row.y, 14, ROW_H)

    def expander_at(self, local: QPointF) -> Row | None:
        """The compound whose ▸/▾ is at ``local``."""
        for row in self.rows:
            if row.expander is not None and self.expander_rect(row).contains(local):
                return row
        return None

    def value_rect(self, row: Row) -> QRectF:
        return QRectF(NODE_W * 0.5, row.y + 1, NODE_W * 0.5 - 10, ROW_H - 2)

    # ---- Painting -------------------------------------------------------------------------

    def paint(self, painter: QPainter, option: QStyleOptionGraphicsItem, widget: Any = None) -> None:
        lod = option.levelOfDetailFromTransform(painter.worldTransform())
        vnode = self.vnode
        accent = CATEGORY.get(vnode.category, CATEGORY["data"])
        body = self.body_rect()
        selected = self.isSelected()
        if self.dim:
            painter.setOpacity(0.28)
        if lod < 0.2:
            painter.setPen(Qt.NoPen)
            painter.setBrush(accent if not selected else SELECTED)
            painter.drawRect(body)
            return
        painter.setRenderHint(QPainter.Antialiasing, True)
        fill = QColor(BODY_SELECTED if selected else BODY)
        outline = QPainterPath()
        outline.addRoundedRect(body, 8, 8)
        painter.setPen(Qt.NoPen)
        painter.setBrush(fill)
        painter.drawPath(outline)
        # Header: one opaque band clipped to the node's outline. (Two overlapping translucent
        # shapes left the rounded top showing through as a half-ellipse seam.)
        painter.save()
        painter.setClipPath(outline)
        a = 210 / 255.0
        head = QColor(round(accent.red() * a + fill.red() * (1 - a)),
                      round(accent.green() * a + fill.green() * (1 - a)),
                      round(accent.blue() * a + fill.blue() * (1 - a)))
        painter.setBrush(head)
        painter.drawRect(QRectF(0, 0, NODE_W, HEADER_H if self.rows else self.height))
        if vnode.facet:  # facet nodes: a stripe says "part of"
            painter.setBrush(QColor(255, 255, 255, 40))
            painter.drawRect(QRectF(0, HEADER_H - 2, NODE_W, 2))
        painter.restore()
        # The border last, so nothing paints over it.
        painter.setPen(QPen(SELECTED if selected else BORDER, 2.0 if selected else 1.0))
        painter.setBrush(Qt.NoBrush)
        painter.drawPath(outline)
        font = QFont(painter.font())
        font.setPointSizeF(9.0)
        font.setBold(True)
        painter.setFont(font)
        painter.setPen(TEXT)
        metrics = QFontMetricsF(font)
        small = QFont(font)
        small.setBold(False)
        small.setPointSizeF(7.5)
        label = vnode.type_label
        if vnode.container and vnode.hidden_children:
            label = f"{label} ▸ {vnode.hidden_children}"
        # The type label takes what it needs (up to 84 px); the title gets the rest.
        label = QFontMetricsF(small).elidedText(label, Qt.ElideRight, 84)
        label_w = QFontMetricsF(small).horizontalAdvance(label)
        title_w = NODE_W - 10 - 10 - label_w - 8
        title = metrics.elidedText(vnode.title, Qt.ElideRight, title_w)
        painter.drawText(QRectF(10, 0, title_w, HEADER_H), Qt.AlignVCenter | Qt.AlignLeft, title)
        painter.setFont(small)
        painter.setPen(QColor(255, 255, 255, 170))
        painter.drawText(QRectF(NODE_W - 10 - label_w, 0, label_w + 1, HEADER_H), Qt.AlignVCenter | Qt.AlignRight,
                         label)
        # Header ports (chain/hierarchy wires, collapsed rows).
        painter.setPen(QPen(QColor(255, 255, 255, 120), 1.2))
        painter.setBrush(QColor(BODY))
        painter.drawEllipse(QPointF(0, HEADER_H / 2), 3.2, 3.2)
        painter.drawEllipse(QPointF(NODE_W, HEADER_H / 2), 3.2, 3.2)
        if lod < 0.35 and self.rows:
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(255, 255, 255, 18))
            painter.drawRect(QRectF(8, HEADER_H + 6, NODE_W - 16, self.height - HEADER_H - 12))
            return
        row_font = QFont(small)
        row_font.setPointSizeF(8.0)
        painter.setFont(row_font)
        row_metrics = QFontMetricsF(row_font)
        show_values = lod >= 0.6
        drag = self.drag_state
        for row in self.rows:
            if row.group:
                painter.setPen(MUTED)
                group_font = QFont(row_font)
                group_font.setPointSizeF(7.0)
                group_font.setCapitalization(QFont.AllUppercase)
                painter.setFont(group_font)
                painter.drawText(QRectF(10, row.y, NODE_W - 20, GROUP_H), Qt.AlignVCenter | Qt.AlignLeft,
                                 str(row.value))
                painter.setFont(row_font)
                continue
            plug = row.plug
            hover = self.hover_port is not None and self.hover_port[0] == plug.path
            if hover:
                painter.setPen(Qt.NoPen)
                painter.setBrush(QColor(255, 255, 255, 16))
                painter.drawRect(QRectF(1, row.y, NODE_W - 2, ROW_H))
            name_color = DRIVEN if row.driven else (MUTED if row.depth else TEXT)
            name_x = NAME_X + (INDENT if row.depth or row.expander is not None else 0.0)
            if row.depth:  # a guide line ties components to their compound
                painter.setPen(QPen(QColor(255, 255, 255, 28), 1.0))
                painter.drawLine(QPointF(EXPANDER_X + 4, row.y), QPointF(EXPANDER_X + 4, row.y + ROW_H))
            if row.expander is not None:
                self._paint_expander(painter, row)
            painter.setPen(name_color)
            name_width = NODE_W * (0.5 if show_values else 0.85) - name_x - 2
            painter.drawText(QRectF(name_x, row.y, name_width, ROW_H), Qt.AlignVCenter | Qt.AlignLeft,
                             row_metrics.elidedText(plug.nice_name, Qt.ElideRight, name_width))
            if show_values and plug.path != P.SELF:
                rect = self.value_rect(row)
                if plug.attr.type in ("color", "color4") and isinstance(row.value, (list, tuple)):
                    swatch = QRectF(rect.right() - 26, rect.top() + 3, 24, rect.height() - 6)
                    painter.setPen(QPen(BORDER, 1))
                    painter.setBrush(QColor(*[int(v) for v in row.value[:3]]))
                    painter.drawRoundedRect(swatch, 2, 2)
                else:
                    painter.setPen(DRIVEN if row.driven else MUTED)
                    painter.drawText(rect, Qt.AlignVCenter | Qt.AlignRight,
                                     row_metrics.elidedText(format_value(plug.attr, row.value), Qt.ElideRight,
                                                            rect.width()))
            for side in ("in", "out"):
                if side == "in" and plug.direction not in ("in", "both"):
                    continue
                if side == "out" and plug.direction not in ("out", "both"):
                    continue
                connected = row.connected_in if side == "in" else row.connected_out
                dim = False
                glow = hover and self.hover_port is not None and self.hover_port[1] == side
                if drag is not None:
                    ok = drag.get((plug.path, side))
                    dim = not ok
                    glow = glow or bool(ok)
                partial = row.partial_in if side == "in" else row.partial_out
                draw_port(painter, self.port_pos(plug.path, side), plug.attr, connected, glow, dim, partial)
                count = self.stubs.get((plug.path, side))
                if count:
                    self._paint_stub(painter, self.port_pos(plug.path, side), side, count)

    def _paint_expander(self, painter: QPainter, row: Row) -> None:
        """▸ closed, ▾ open: a small filled triangle, brighter on hover."""
        rect = self.expander_rect(row)
        c = rect.center()
        s = 3.2
        hover = self.hover_port is not None and self.hover_port == (row.plug.path, "expander")
        painter.setPen(Qt.NoPen)
        painter.setBrush(TEXT if hover else MUTED)
        if row.expander:
            points = [c + QPointF(-s, -s * 0.6), c + QPointF(s, -s * 0.6), c + QPointF(0, s * 0.7)]
        else:
            points = [c + QPointF(-s * 0.6, -s), c + QPointF(-s * 0.6, s), c + QPointF(s * 0.7, 0)]
        painter.drawPolygon(QPolygonF(points))

    def _paint_stub(self, painter: QPainter, port: QPointF, side: str, count: int) -> None:
        direction = -1.0 if side == "in" else 1.0
        end = port + QPointF(direction * 14, 0)
        painter.setPen(QPen(WIRE["conn"], 1.4, Qt.DashLine))
        painter.drawLine(port, end)
        text = f"+{count}"
        rect = QRectF(end.x() + (direction * 2 if side == "out" else -24), end.y() - 7, 22, 14)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(70, 78, 96))
        painter.drawRoundedRect(rect, 7, 7)
        painter.setPen(TEXT)
        painter.drawText(rect, Qt.AlignCenter, text)

    def stub_at(self, local: QPointF) -> tuple[str, str] | None:
        for (path, side), _count in self.stubs.items():
            port = self.port_pos(path, side)
            direction = -1.0 if side == "in" else 1.0
            end = port + QPointF(direction * 14, 0)
            rect = QRectF(end.x() + (direction * 2 if side == "out" else -24), end.y() - 7, 22, 14).adjusted(-3, -3, 3, 3)
            if rect.contains(local):
                return path, side
        return None

    # ---- Events ---------------------------------------------------------------------------

    def itemChange(self, change: Any, value: Any) -> Any:  # noqa: N802
        if change == QGraphicsItem.ItemPositionHasChanged:
            self.editor.node_moved(self)
        return super().itemChange(change, value)

    def hoverMoveEvent(self, event: Any) -> None:  # noqa: N802
        found = self.port_at(event.pos(), 9.0)
        hover = (found[0].path, found[1]) if found else None
        compound = self.expander_at(event.pos()) if found is None else None
        if compound is not None:
            hover = (compound.plug.path, "expander")
        if hover is None:
            row = self.row_at(event.pos())
            hover = (row.plug.path, "") if row is not None else None
        if hover != self.hover_port:
            self.hover_port = hover
            self.update()
        row = self.row_at(event.pos())
        if compound is not None:
            names = ", ".join(c.upper() for c in P.COMPONENTS[compound.plug.attr.type])
            self.setToolTip(f"{'Hide' if compound.expander else 'Show'} {compound.plug.nice_name}'s parts "
                            f"({names}) to wire them one by one\nAlt+click: every compound on this node")
        elif row is not None and row.plug is not None:
            tip = f"{self.vnode.name}.{row.plug.path}  ({row.plug.attr.type}, {row.plug.direction})"
            if row.driven:
                tip += f"\nDriven by {row.driven}"
            if row.plug.attr.doc:
                tip += f"\n{row.plug.attr.doc}"
            self.setToolTip(tip)
        else:
            self.setToolTip(f"{self.vnode.title} — {self.vnode.type_label}")
        super().hoverMoveEvent(event)

    def hoverLeaveEvent(self, event: Any) -> None:  # noqa: N802
        if self.hover_port is not None:
            self.hover_port = None
            self.update()
        super().hoverLeaveEvent(event)


def wire_path(a: QPointF, b: QPointF, style: str = "bezier") -> QPainterPath:
    path = QPainterPath(a)
    if style == "straight":
        path.lineTo(b)
    elif style == "orthogonal":
        mid = (a.x() + b.x()) / 2
        if b.x() < a.x() + 20:
            mid = a.x() + 20
            path.lineTo(QPointF(mid, a.y()))
            path.lineTo(QPointF(mid, (a.y() + b.y()) / 2))
            path.lineTo(QPointF(b.x() - 20, (a.y() + b.y()) / 2))
            path.lineTo(QPointF(b.x() - 20, b.y()))
        else:
            path.lineTo(QPointF(mid, a.y()))
            path.lineTo(QPointF(mid, b.y()))
        path.lineTo(b)
    else:
        dx = max(40.0, abs(b.x() - a.x()) * 0.5)
        path.cubicTo(QPointF(a.x() + dx, a.y()), QPointF(b.x() - dx, b.y()), b)
    return path


class WireItem(QGraphicsItem):
    """A wire between two ports (or a header). Its path is cached and rebuilt when an end moves."""

    def __init__(self, editor: Any, edge: Any, src: NodeItem, dst: NodeItem) -> None:
        super().__init__()
        self.editor = editor
        self.edge = edge
        self.src = src
        self.dst = dst
        self.dim = False
        self.hovered = False
        self._path = QPainterPath()
        self._shape: QPainterPath | None = None
        self.setFlag(QGraphicsItem.ItemIsSelectable, edge.kind == "conn")
        self.setAcceptHoverEvents(True)
        self.setZValue(0.0)
        self.update_path()

    def ends(self) -> tuple[QPointF, QPointF]:
        return self.src.scene_port(self.edge.src_plug, "out"), self.dst.scene_port(self.edge.dst_plug, "in")

    def update_path(self) -> None:
        a, b = self.ends()
        self.prepareGeometryChange()
        self._path = wire_path(a, b, self.editor.wire_style)
        self._shape = None

    def boundingRect(self) -> QRectF:  # noqa: N802
        return self._path.boundingRect().adjusted(-6, -6, 6, 6)

    def shape(self) -> QPainterPath:
        if self._shape is None:
            stroker = QPainterPathStroker()
            stroker.setWidth(10.0)
            self._shape = stroker.createStroke(self._path)
        return self._shape

    def paint(self, painter: QPainter, option: QStyleOptionGraphicsItem, widget: Any = None) -> None:
        lod = option.levelOfDetailFromTransform(painter.worldTransform())
        edge = self.edge
        color = QColor(WIRE.get(edge.kind, WIRE["conn"]))
        if edge.kind == "conn":
            row = self.src.row_for(edge.src_plug)
            if row is not None and row.plug is not None:
                color = QColor(port_color(row.plug.attr))
        if edge.error:
            color = QColor(ERROR)
        width = 2.0 if edge.kind == "conn" else 1.4
        if self.isSelected():
            color = QColor(SELECTED)
            width += 1.0
        elif self.hovered:
            color = color.lighter(135)
            width += 1.0
        if not edge.enabled:
            color.setAlpha(90)
        if self.dim:
            color.setAlpha(40)
        style = Qt.SolidLine
        if edge.kind == "ref" or not edge.enabled:
            style = Qt.DashLine
        elif edge.kind in ("chain", "hier"):
            style = Qt.DotLine
        painter.setRenderHint(QPainter.Antialiasing, lod >= 0.2)
        painter.setPen(QPen(color, width, style, Qt.RoundCap))
        painter.setBrush(Qt.NoBrush)
        painter.drawPath(self._path)

    def hoverEnterEvent(self, event: Any) -> None:  # noqa: N802
        self.hovered = True
        edge = self.edge
        tip = edge.label or f"{self.src.vnode.name}.{edge.src_plug or '·'} → {self.dst.vnode.name}.{edge.dst_plug or '·'}"
        if edge.kind == "ref":
            tip = f"Reference: {self.dst.vnode.name}.{edge.dst_plug} → {self.src.vnode.name}"
        elif edge.kind == "chain":
            tip = f"{self.src.vnode.title} feeds {self.dst.vnode.name}"
        if not edge.enabled:
            tip += "\n(switched off)"
        if edge.error:
            tip += f"\n⚠ {edge.error}"
        if edge.kind == "conn":
            tip += "\nAlt+click or Delete to break"
        self.setToolTip(tip)
        self.update()
        super().hoverEnterEvent(event)

    def hoverLeaveEvent(self, event: Any) -> None:  # noqa: N802
        self.hovered = False
        self.update()
        super().hoverLeaveEvent(event)


class DragWire(QGraphicsItem):
    """The wire following the pointer while connecting."""

    def __init__(self, editor: Any, color: QColor) -> None:
        super().__init__()
        self.editor = editor
        self.color = color
        self.a = QPointF()
        self.b = QPointF()
        self.reverse = False
        self._path = QPainterPath()
        self.setZValue(10.0)

    def set_ends(self, a: QPointF, b: QPointF) -> None:
        self.prepareGeometryChange()
        self.a, self.b = a, b
        self._path = wire_path(b, a, self.editor.wire_style) if self.reverse else wire_path(a, b, self.editor.wire_style)

    def boundingRect(self) -> QRectF:  # noqa: N802
        return self._path.boundingRect().adjusted(-4, -4, 4, 4)

    def paint(self, painter: QPainter, option: Any, widget: Any = None) -> None:
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setPen(QPen(self.color, 2.0, Qt.DashLine, Qt.RoundCap))
        painter.drawPath(self._path)
