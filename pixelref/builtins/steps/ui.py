"""Qt side of steps: the marker item, its tail handle and the Step tool."""

from __future__ import annotations

import math
from typing import Any

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QIcon, QPainter, QPainterPath, QPen, QPixmap, QPolygonF, QTransform
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QGraphicsItem, QHBoxLayout, QPushButton,
                               QVBoxLayout, QWidget)

from pixelref.plugin_api import Attr
from pixelref.plugin_api.ui import HANDLED, NodeItemMixin, PointerEvent, Tool, theme
from pixelref.plugin_api.ui import widgets as _widgets

from . import DEFAULT_SET, LABEL_STYLES, SHAPES, STEP_TYPE, STYLE_ATTRS, label_for

color_from = _widgets.color_from
DEFAULTS = {spec.name: spec.default for spec in STEP_TYPE.attrs}
MIN_TAIL = 2.0  # local units: a shorter tail is no tail


def marker_path(radius: float, shape: str, tail: QPointF) -> QPainterPath:
    """The marker's outline, centred on (0, 0), with a pointer to ``tail`` when it's outside."""
    path = QPainterPath()
    box = QRectF(-radius, -radius, 2 * radius, 2 * radius)
    if shape == "square":
        path.addRect(box)
    elif shape == "rounded":
        path.addRoundedRect(box, radius * 0.4, radius * 0.4)
    else:
        path.addEllipse(box)
    length = math.hypot(tail.x(), tail.y())
    if length > radius + MIN_TAIL:
        # A wedge from the marker's centre to the tip, its base as wide as ~0.9 r.
        nx, ny = -tail.y() / length, tail.x() / length
        half = radius * 0.45
        wedge = QPainterPath()
        wedge.addPolygon(QPolygonF([QPointF(nx * half, ny * half), tail, QPointF(-nx * half, -ny * half)]))
        wedge.closeSubpath()
        path = path.united(wedge)
    return path


def paint_marker(painter: QPainter, values: dict[str, Any]) -> None:
    """Draw a marker from attribute ``values`` (any missing ones are the defaults)."""
    v = {**DEFAULTS, **values}
    radius = max(1.0, float(v["radius"]))
    tail = QPointF(float(v["tail"][0]), float(v["tail"][1]))
    path = marker_path(radius, str(v["shape"]), tail)
    painter.setRenderHint(QPainter.Antialiasing, True)
    painter.setRenderHint(QPainter.TextAntialiasing, True)
    border = float(v["border"])
    painter.setPen(QPen(color_from(v["border_color"]), border, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
                   if border > 0 else Qt.NoPen)
    painter.setBrush(color_from(v["fill_color"]))
    painter.drawPath(path)
    text = label_for(int(v["number"]), str(v["label_style"]))
    font = QFont(painter.font())
    font.setBold(True)
    # Lay out at a fixed size and scale the painter: pixel sizes are whole numbers.
    font.setPixelSize(100)
    metrics = QFontMetricsF(font)
    width = max(1.0, metrics.horizontalAdvance(text))
    height = metrics.ascent() * 0.72  # cap height, roughly
    # Capitals half the marker's height; long labels shrink to fit its width.
    scale = min(radius / height, radius * 1.45 / width)
    painter.save()
    painter.scale(scale, scale)
    painter.setFont(font)
    painter.setPen(color_from(v["text_color"]))
    painter.drawText(QPointF(-width / 2.0, height / 2.0), text)
    painter.restore()


class StepItem(NodeItemMixin, QGraphicsItem):
    def __init__(self, node_name: str) -> None:
        super().__init__()
        self._init_node(node_name, "annotation_step", None)
        self._values: dict[str, Any] = dict(DEFAULTS)
        self._path = QPainterPath()
        self.setFlag(QGraphicsItem.ItemIsSelectable, True)
        self.setFlag(QGraphicsItem.ItemIsMovable, True)
        self.setFlag(QGraphicsItem.ItemSendsGeometryChanges, True)

    def apply_attrs(self, attrs: dict[str, Any]) -> None:
        self.prepareGeometryChange()
        self._values = {name: attrs.get(name, default) for name, default in DEFAULTS.items()}
        self._path = marker_path(self.radius(), str(self._values["shape"]), self.tail())
        self.update()

    def radius(self) -> float:
        return max(1.0, float(self._values["radius"]))

    def tail(self) -> QPointF:
        tail = self._values["tail"]
        return QPointF(float(tail[0]), float(tail[1]))

    def set_tail(self, point: QPointF) -> None:
        self.prepareGeometryChange()
        if math.hypot(point.x(), point.y()) <= self.radius() + MIN_TAIL:
            point = QPointF(0.0, 0.0)
        self._values["tail"] = [round(point.x(), 3), round(point.y(), 3)]
        self._path = marker_path(self.radius(), str(self._values["shape"]), point)
        self.update()
        self._notify_moved()

    def commit_values(self) -> dict[str, Any]:
        values = self.transform_attrs()
        values["tail"] = list(self._values["tail"])
        return values

    def content_rect(self) -> QRectF:
        r = self.radius()
        return QRectF(-r, -r, 2 * r, 2 * r).united(QRectF(self.tail(), self.tail()).adjusted(-0.5, -0.5, 0.5, 0.5))

    def boundingRect(self) -> QRectF:
        pad = float(self._values["border"]) / 2.0 + 1.0
        return self._path.boundingRect().adjusted(-pad, -pad, pad, pad)

    def shape(self) -> QPainterPath:
        return self._path

    def itemChange(self, change, value):  # noqa: ANN001
        if change == QGraphicsItem.ItemPositionHasChanged:
            self._notify_moved()
        return super().itemChange(change, value)

    def paint_content(self, painter: QPainter, option, widget=None) -> None:  # noqa: ANN001
        paint_marker(painter, self._values)


class StepHandles:
    """A selected step has one handle, for its pointer (like ShareX): at the pointer's
    tip, or on the marker's edge to pull one out. The size is an attribute, so
    there are no scale or rotate handles to crowd a small marker."""

    node_type = "annotation_step"
    labels = {"step_tail": "Edit step pointer"}
    PULL_OFFSET = 7.0  # viewport pixels outside the marker's edge

    def build(self, gizmo: Any, view: Any, item: Any, g: dict[str, Any]) -> None:
        st = item.sceneTransform()
        tail = item.tail()
        g["step_has_tail"] = bool(tail.x() or tail.y())
        if g["step_has_tail"]:
            point = view.to_viewport(st.map(tail))
        else:
            # Bottom-right on the edge, a little outside it.
            center = view.to_viewport(st.map(QPointF(0.0, 0.0)))
            edge = view.to_viewport(st.map(QPointF(item.radius() * 0.7071, item.radius() * 0.7071)))
            direction = edge - center
            length = math.hypot(direction.x(), direction.y()) or 1.0
            point = edge + direction / length * self.PULL_OFFSET
        g["handles_vp"] = {"tail": point}

    def hit(self, gizmo: Any, view: Any, g: dict[str, Any], pos: QPointF) -> str | None:
        point = g["handles_vp"].get("tail")
        if point is not None and math.hypot(pos.x() - point.x(), pos.y() - point.y()) <= gizmo.HANDLE_HIT:
            return "tail"
        return ""  # nothing else: no scale handles or rotate zones

    def start(self, gizmo: Any, handle: str, g: dict[str, Any], item: Any) -> str | None:
        return "step_tail" if handle == "tail" else None

    def cursor(self, gizmo: Any, handle: str, g: dict[str, Any], view: Any) -> Any:
        return Qt.SizeAllCursor if handle == "tail" else None

    def drag(self, gizmo: Any, op: dict[str, Any], m: QPointF, modifiers: Any, view: Any) -> None:
        item, s0, _l0, _parent_inv, _rotation = op["targets"][0]
        item.set_tail(s0.inverted()[0].map(m))
        gizmo.ui.status("Step pointer · drop the tip on the marker to remove it")

    def paint(self, gizmo: Any, view: Any, painter: QPainter, g: dict[str, Any]) -> bool:
        point = g["handles_vp"].get("tail")
        if point is None:
            return True
        painter.setPen(QPen(theme.ACCENT, 1.5))
        if g.get("step_has_tail"):
            painter.setBrush(QColor("#ffffff"))
            painter.drawEllipse(point, 5.0, 5.0)
        else:  # a smaller, filled "pull me" point
            painter.setBrush(theme.ACCENT)
            painter.drawEllipse(point, 4.0, 4.0)
        return True


def board_key(session: Any) -> Any:
    """Which board the tool's "last set" belongs to: its board id, else the scene object."""
    try:
        from pixelref.core.scene_file import board_id_of

        return board_id_of(session.scene) or id(session.scene)
    except Exception:  # noqa: BLE001
        return id(session.scene)


def swatch_icon(style: dict[str, Any], number: int = 1, size: int = 18) -> QIcon:
    """A small marker in a set's style, for the set dropdown."""
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.transparent)
    painter = QPainter(pixmap)
    painter.translate(size / 2.0, size / 2.0)
    radius = size / 2.0 - 1.5
    painter.scale(radius / max(1.0, float(style.get("radius", 16.0))), radius / max(1.0, float(style.get("radius", 16.0))))
    paint_marker(painter, {**style, "number": number, "tail": [0.0, 0.0]})
    painter.end()
    return QIcon(pixmap)


class StepTool(Tool):
    id = "step"
    title = "Step"
    action_text = "Step Tool"
    icon = "step"
    tooltip = "Numbered steps (N) · click to place the next number, drag to point at something · Shift+N: new set"
    keywords = "number counter marker badge sequence callout set"
    shortcuts = ("N",)
    order = 26.0
    cursor = Qt.CrossCursor
    gizmo = "handles"
    uses_brush_color = True
    color_option = "fill_color"
    creates = "annotation_step"
    option_specs = (
        Attr("fill_color", "color", DEFAULTS["fill_color"], label="Fill"),
        Attr("text_color", "color", DEFAULTS["text_color"], label="Text"),
        Attr("radius", "float", DEFAULTS["radius"], minimum=4.0, maximum=1000.0, soft_min=6.0, soft_max=80.0,
             step=1.0, precision=1, unit="px", label="Size"),
        Attr("label_style", "enum", "number", choices=LABEL_STYLES, label="Style"),
        Attr("shape", "enum", "circle", choices=SHAPES, label="Shape"),
        Attr("border_color", "color", DEFAULTS["border_color"], label="Border"),
        Attr("border", "float", DEFAULTS["border"], minimum=0.0, soft_min=0.0, soft_max=12.0, step=0.5,
             precision=1, unit="px", label="Border width"),
        Attr("vary_label", "bool", False, label="Vary label style", hidden=True,
             doc="New sets and Re-roll may also change the label style (1 / A / a / I)"),
    )
    options_title = "Step options"
    hint = "Click to place the next step · drag to give it a pointer · Shift+N: new set · Esc / V to finish"

    def __init__(self, ui: Any) -> None:
        super().__init__(ui)
        self.op: dict[str, Any] | None = None
        self._hover: tuple[Any, QPointF] | None = None
        self.active_set = DEFAULT_SET
        self.pending: dict[str, Any] | None = None  # a new set with no marker yet
        self._last: dict[Any, str] = {}  # board → the set used last there
        self._syncing = False
        self._panel: Any = None
        self.options.watch(self._option_changed)

    # ---- Sets -----------------------------------------------------------------------------

    @property
    def session(self) -> Any:
        return self.app.session

    def sets(self) -> list[dict[str, Any]]:
        return list(self.session.run("steps.sets"))

    def set_info(self, set_id: str) -> dict[str, Any] | None:
        return next((s for s in self.sets() if s["id"] == set_id), None)

    def style_options(self) -> dict[str, Any]:
        return {k: v for k, v in self.options.as_dict().items() if k in STYLE_ATTRS}

    def _load_style(self, style: dict[str, Any]) -> None:
        self._syncing = True
        try:
            self.options.update({k: v for k, v in style.items() if k in self.options.specs})
        finally:
            self._syncing = False

    def choose_set(self, set_id: str) -> None:
        """Make ``set_id`` the set new markers go in (its style becomes the tool's options)."""
        if self.pending is not None and self.pending["id"] != set_id:
            self.pending = None
        self.active_set = set_id
        info = self.set_info(set_id)
        if info is not None:
            self._load_style(info["style"])
        elif self.pending is not None:
            self._load_style(self.pending["style"])
        elif set_id == DEFAULT_SET:
            self._load_style({k: v for k, v in self.options.defaults().items() if k in STYLE_ATTRS})
        self.refresh_panel()

    def _selected_set(self) -> str | None:
        scene = self.session.scene
        for name in self.session.selection.names:
            if scene.has(name) and scene.get_node(name).node_type == "annotation_step":
                return str(scene.get_node(name).attrs.get("set", "") or "")
        return None

    def pick_initial_set(self) -> str:
        """The selected marker's set, else the set used last on this board, else the default set."""
        selected = self._selected_set()
        if selected is not None:
            return selected
        last = self._last.get(board_key(self.session))
        if last is not None and self.set_info(last) is not None:
            return last
        return DEFAULT_SET

    def new_set(self, vary_label: bool | None = None) -> dict[str, Any] | None:
        """Start a new set: a random readable style, kept until its first marker is placed."""
        vary = bool(self.options.get("vary_label")) if vary_label is None else bool(vary_label)
        base = self.style_options()
        info = self.app.run_command("steps.new_set", vary_label=vary, base=base, avoid=[base])
        if not info:
            return None
        self.pending = dict(info)
        self.active_set = info["id"]
        self._load_style(info["style"])
        self.refresh_panel()
        self.ui.status(info.get("warning") or f"New step set {info['name']} · click to place its first step")
        return info

    def reroll(self, vary_label: bool | None = None) -> None:
        """A new random style for the active set (a new set's, before it has markers, too)."""
        vary = bool(self.options.get("vary_label")) if vary_label is None else bool(vary_label)
        if self.pending is not None and self.pending["id"] == self.active_set:
            keep = self.pending
            info = self.app.run_command("steps.new_set", vary_label=vary, base=self.style_options(),
                                        avoid=[self.style_options()])
            if info:
                self.pending = {**info, "id": keep["id"], "name": keep["name"]}
                self._load_style(info["style"])
                self.ui.status(info.get("warning") or f"Set {keep['name']} re-rolled")
            self.refresh_panel()
            return
        if self.set_info(self.active_set) is None:
            self.ui.status("Place a step first, or start a new set (Shift+N)")
            return
        result = self.app.run_command("steps.reroll_set", self.active_set, vary_label=vary)
        if result:
            self._load_style(result["style"])
            self.ui.status(result.get("warning") or "Set style re-rolled · Ctrl+Z to go back")
        self.refresh_panel()

    def _option_changed(self, name: str, value: Any) -> None:
        if name == "vary_label":
            self.options.save_defaults(["vary_label"])  # remembered
            return
        if self._syncing or name not in STYLE_ATTRS:
            return
        if self.pending is not None and self.pending["id"] == self.active_set:
            self.pending["style"][name] = value
            self.refresh_panel()
            return
        if self.set_info(self.active_set) is not None:
            # The set owns its style: changing the tool's style restyles the set.
            self.app.run_command("steps.restyle_set", self.active_set, **{name: value})
            self.refresh_panel()

    # ---- Panel ----------------------------------------------------------------------------

    def options_panel(self, parent: QWidget) -> QWidget:
        panel = QWidget(parent)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        row = QHBoxLayout()
        row.setSpacing(4)
        combo = QComboBox(panel)
        combo.setToolTip("The number set new steps go in; each set counts on its own")
        combo.activated.connect(lambda index: self.choose_set(str(combo.itemData(index) or "")))
        new = QPushButton("New set", panel)
        new.setToolTip("Start a new number set with its own random style (Shift+N)")
        new.clicked.connect(lambda: self.new_set(self._shift_once()))
        reroll = QPushButton("Re-roll", panel)
        reroll.setToolTip("A new random style for this set (Shift+click: label style too, once)")
        reroll.clicked.connect(lambda: self.reroll(self._shift_once()))
        row.addWidget(combo, 1)
        row.addWidget(new)
        row.addWidget(reroll)
        layout.addLayout(row)
        vary = QCheckBox("Vary label style", panel)
        vary.setToolTip("New sets and Re-roll may also change the label style (1 / A / a / I)")
        vary.setChecked(bool(self.options.get("vary_label")))
        vary.toggled.connect(lambda on: self.options.set("vary_label", bool(on)))
        self.options.watch(lambda name, value: name == "vary_label" and vary.isChecked() != bool(value)
                           and vary.setChecked(bool(value)))
        layout.addWidget(vary)
        brush = self.ui.service("brush")
        names = [n for n, spec in self.options.specs.items() if not spec.hidden]
        if brush is not None:
            layout.addWidget(brush.make_tool_panel(self, panel))
        else:
            from pixelref.ui.fields import options_form

            layout.addWidget(options_form(self, panel, names))
        panel.set_combo = combo  # type: ignore[attr-defined]
        panel.new_button = new  # type: ignore[attr-defined]
        panel.reroll_button = reroll  # type: ignore[attr-defined]
        panel.vary_check = vary  # type: ignore[attr-defined]
        self._panel = panel
        self.refresh_panel()
        return panel

    @staticmethod
    def _shift_once() -> bool | None:
        """Shift+click: include the optional variants (label style) this once."""
        return True if QApplication.keyboardModifiers() & Qt.ShiftModifier else None

    def refresh_panel(self) -> None:
        panel = self._panel
        if panel is None:
            return
        try:
            combo = panel.set_combo
            combo.blockSignals(True)
            combo.clear()
        except RuntimeError:  # the panel was deleted
            self._panel = None
            return
        entries = self.sets()
        if self.pending is not None and all(s["id"] != self.pending["id"] for s in entries):
            entries.append({"id": self.pending["id"], "name": self.pending["name"], "count": 0, "next": 1,
                            "style": self.pending["style"]})
        if not any(s["id"] == DEFAULT_SET for s in entries):
            entries.insert(0, {"id": DEFAULT_SET, "name": "1", "count": 0, "next": 1,
                               "style": self.style_options() if self.active_set == DEFAULT_SET else
                               {k: v for k, v in self.options.defaults().items() if k in STYLE_ATTRS}})
        for entry in entries:
            count = entry["count"]
            text = f"Set {entry['name']} · {count} step{'s' if count != 1 else ''}" if count else f"Set {entry['name']} · new"
            combo.addItem(swatch_icon(entry["style"]), text, entry["id"])
        index = combo.findData(self.active_set)
        combo.setCurrentIndex(max(0, index))
        combo.blockSignals(False)

    # ---- Lifecycle ------------------------------------------------------------------------

    @property
    def busy(self) -> bool:
        return self.op is not None

    def activate(self, **args: Any) -> None:
        self.pending = None
        self.choose_set(self.pick_initial_set())

    def cancel(self) -> bool:
        if self.op is not None:
            self.op = None
            return True
        return False

    def deactivate(self) -> None:
        self._hover = None
        if self.pending is not None:  # a new set never used is dropped
            self.pending = None
            self.active_set = DEFAULT_SET if self.set_info(self.active_set) is None else self.active_set

    def selection_changed(self) -> None:
        """Selecting a marker makes its set the active one."""
        selected = self._selected_set()
        if selected is not None and selected != self.active_set:
            self.choose_set(selected)

    def claims_key(self, key: int, modifiers: Qt.KeyboardModifiers) -> bool:
        return key == Qt.Key_N and bool(modifiers & Qt.ShiftModifier) and not (
            modifiers & (Qt.ControlModifier | Qt.AltModifier | Qt.MetaModifier))

    def key(self, e: Any) -> str | None:
        if e.kind == "press" and self.claims_key(e.key, e.modifiers):
            if not e.auto_repeat:
                self.new_set()
                for view in self.app.views.values():
                    view.viewport().update()
            return HANDLED
        return None

    def next_number(self) -> int:
        if self.pending is not None and self.pending["id"] == self.active_set:
            return 1
        return int(self.app.session.run("steps.next_number", self.active_set))

    def set_name(self) -> str:
        if self.pending is not None and self.pending["id"] == self.active_set:
            return str(self.pending["name"])
        info = self.set_info(self.active_set)
        return str(info["name"]) if info else "1"

    def banner(self, view: Any) -> str | None:
        label = label_for(self.next_number(), str(self.options.get("label_style")))
        return (f"Step · set {self.set_name()} · click to place {label}"
                "  (drag to point at something · Shift+N: new set)   —   Esc / V to finish")

    def hover(self, e: PointerEvent) -> None:
        self._hover = (e.view, e.scene_pos)
        e.view.viewport().update()

    def leave(self, view: Any) -> None:
        if self._hover is not None and self._hover[0] is view:
            self._hover = None
            view.viewport().update()

    def place_options(self) -> dict[str, Any]:
        options = {k: v for k, v in self.options.as_dict().items() if k != "vary_label"}
        options["set"] = self.active_set
        if self.pending is not None and self.pending["id"] == self.active_set:
            options["set_name"] = self.pending["name"]
        return options

    def placed(self) -> None:
        self.pending = None
        self._last[board_key(self.session)] = self.active_set
        self.refresh_panel()

    def pointer(self, e: PointerEvent) -> str | None:
        if e.kind == "press" and e.button == Qt.LeftButton:
            self.op = {"press": e.scene_pos, "end": e.scene_pos, "view": e.view}
            return HANDLED
        if self.op is None:
            return None
        if e.kind == "move":
            self.op["end"] = e.view.to_scene(e.pos)
            self._hover = None
            e.view.viewport().update()
            return HANDLED
        if e.kind == "release":
            op, self.op = self.op, None
            view = op["view"]
            press, end = op["press"], view.to_scene(e.pos)
            options = self.place_options()
            a, b = view.to_viewport(press), view.to_viewport(end)
            if math.hypot(a.x() - b.x(), a.y() - b.y()) > 6.0:
                # Dragged: the marker sits where the drag ended, its tail points where it began.
                made = self.app.run_command("steps.create", end.x(), end.y(),
                                            tail=[round(press.x() - end.x(), 3), round(press.y() - end.y(), 3)],
                                            **options)
            else:
                made = self.app.run_command("steps.create", press.x(), press.y(), **options)
            if made:
                self.placed()
            self._hover = (view, end)
            view.viewport().update()
            return HANDLED
        return None

    def paint_overlay(self, view: Any, painter: QPainter) -> None:
        if self.op is not None and self.op["view"] is view:
            center, tail = self.op["end"], self.op["press"] - self.op["end"]
        elif self._hover is not None and self._hover[0] is view:
            center, tail = self._hover[1], QPointF(0.0, 0.0)
        else:
            return
        values = {**self.options.as_dict(), "number": self.next_number(), "tail": [tail.x(), tail.y()]}
        painter.save()
        painter.setOpacity(0.55 if self.op is None else 0.85)
        painter.setTransform(QTransform.fromTranslate(center.x(), center.y()) * view.viewportTransform(), True)
        paint_marker(painter, values)
        painter.restore()


def activate_steps_ui(ui: Any) -> None:
    session = ui.session
    canvas = ui.canvas

    def factory(_canvas: Any, node: dict[str, Any]) -> StepItem:
        item = StepItem(node["name"])
        item.apply_attrs(node.get("attrs", {}))
        return item

    ui.node_ui("annotation_step", factory=factory, label="Step", icon="step", badge=("#eb4034", "N"))
    tool = StepTool(ui)
    ui.register_tool(tool)
    ui.contribute("gizmo.handles", StepHandles())

    def selected_steps() -> bool:
        return any(canvas.nodes.get(n, {}).get("type") == "annotation_step" for n in session.selection.names)

    def is_active() -> bool:
        return ui.app.tools.active_id == tool.id

    def on_selection(_event: Any) -> None:
        if is_active():
            tool.selection_changed()

    def on_document(_event: Any) -> None:
        if is_active():
            tool.refresh_panel()

    ui.on_ui("ui.selection_changed", on_selection)
    ui.on("document.changed", on_document)

    def selected_set() -> str | None:
        return tool._selected_set()  # noqa: SLF001

    def reroll_selected() -> Any:
        """Re-roll the style of the selected steps' sets."""
        scene = session.scene
        touched: list[str] = []
        for name in session.selection.names:
            if scene.has(name) and scene.get_node(name).node_type == "annotation_step":
                set_id = str(scene.get_node(name).attrs.get("set", "") or "")
                if set_id not in touched:
                    touched.append(set_id)
        warnings = []
        for set_id in touched:
            result = ui.app.run_command("steps.reroll_set", set_id,
                                        vary_label=bool(tool.options.get("vary_label")))
            if result and result.get("warning"):
                warnings.append(result["warning"])
        if warnings:
            ui.status(warnings[-1])
        if is_active() and selected_set() is not None:
            tool.choose_set(selected_set())
        return touched

    def move_to_new_set() -> Any:
        """Move the selected steps to a new set with its own style."""
        set_id = ui.app.run_command("steps.move_to_set", None, None,
                                    vary_label=bool(tool.options.get("vary_label")))
        if set_id is not None and is_active():
            tool.choose_set(set_id)
        return set_id

    ui.context_key("steps.selected", selected_steps)
    ui.action("steps.renumber", "steps.renumber", "Renumber Steps", keywords="number count order sequence fix gaps set",
              category="Edit", icon="step")
    ui.menu("canvas", "steps.renumber", group="item", order=45, when="steps.selected")
    ui.command("reroll_selected", reroll_selected, label="Re-roll Set Style")
    ui.command("move_to_new_set", move_to_new_set, label="Move to New Set")
    ui.action("steps.reroll_selected", "steps.reroll_selected", "Re-roll Set Style",
              keywords="random style colour color set vary", category="Edit", icon="step")
    ui.action("steps.move_to_new_set", "steps.move_to_new_set", "Move to New Set",
              keywords="number set split sequence", category="Edit", icon="step")
    ui.menu("canvas", "steps.reroll_selected", group="item", order=46, when="steps.selected")
    ui.menu("canvas", "steps.move_to_new_set", group="item", order=47, when="steps.selected")
