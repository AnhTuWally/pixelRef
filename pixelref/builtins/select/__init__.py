"""The Select tool and selection outlines."""

from __future__ import annotations

import inspect
import time
from typing import Any

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen, QPolygonF, QTransform
from PySide6.QtWidgets import QApplication, QGraphicsItem, QInputDialog

from pixelref.plugin_api import CommandError

from pixelref.plugin_api.ui import (
    DEFAULT,
    DRAG_THRESHOLD_SETTING,
    HANDLED,
    DeadZone,
    NodeItemMixin,
    PointerEvent,
    Tool,
    drag_threshold,
    theme,
)


class SelectTool(Tool):
    id = "select"
    title = "Select"
    action_text = "Select Tool"
    icon = "select"
    tooltip = "Select / transform (V)"
    keywords = "pointer move cursor"
    shortcuts = ("V",)
    order = 0.0
    kind = "persistent"
    gizmo = "full"

    def __init__(self, ui: Any) -> None:
        super().__init__(ui)
        self.op: dict[str, Any] | None = None
        self.hover_item: Any = None
        self.zone = DeadZone()  # a press on an item moves nothing until it leaves this
        self.timer: QTimer | None = None  # animates the magnet's springs while a drag needs it
        self._last_tick = 0.0

    @property
    def busy(self) -> bool:
        return self.op is not None

    def cancel(self) -> bool:
        if self.op is not None and self.op["kind"] == "rubber":
            self.op = None
            self.ui.app.set_selection_live(False)
            return True
        return False

    def deactivate(self) -> None:
        self.ui.canvas.land_lift()  # another tool mid-drag: the selection stays where it got to
        self.op = None
        self._stop_timer()
        self.zone.release()
        self.ui.app.set_selection_live(False)
        self.hover_item = None

    def pointer(self, e: PointerEvent) -> str | None:
        canvas = self.ui.canvas
        if e.kind == "press":
            if e.button != Qt.LeftButton or e.alt:
                return None
            item = e.item
            if item is not None and getattr(item, "editing", False) and not item.captures_children:
                return DEFAULT  # clicks inside a note being edited place the text cursor
            if item is not None and item.flags() & QGraphicsItem.ItemIsSelectable:
                if e.shift:
                    self.ui.app.run_command("select", [item.node_name], toggle=True)
                    return HANDLED
                # A picker's choice (canvas.pickers) lies under another item, which Qt would select and move.
                clicked = item
                whole = None if e.ctrl or item.isSelected() else self._selected_whole(item)
                if whole is not None:
                    item = whole  # a drag moves the selected whole; a click still picks the part
                grabbed = item is not e.view.top_item_at(e.pos.toPoint())
                if grabbed and (e.ctrl or not item.isSelected()):
                    self.ui.app.run_command("select", [item.node_name], toggle=e.ctrl)
                canvas.begin_interaction()
                # "armed": a press, not yet a move; it becomes one once the pointer leaves the dead zone.
                self.op = {"kind": "move", "view": e.view, "press": e.scene_pos, "item": item, "grabbed": grabbed,
                           "clicked": clicked}
                self.zone.press(e.view, e.pos)
                return HANDLED if grabbed else DEFAULT
            additive = bool(e.modifiers & (Qt.ControlModifier | Qt.ShiftModifier))
            initial = set(canvas.selected_canvas_items()) if additive else set()
            if not additive and self.ui.session.selection.names:
                self.ui.app.run_command("select", clear=True)
            self.op = {"kind": "rubber", "origin": e.pos, "rect": QRectF(), "initial": initial, "view": e.view}
            self.ui.app.set_selection_live(True)  # panels follow the band at intervals, not per mouse move
            return HANDLED
        op = self.op
        if e.kind == "move":
            if op is None:
                return None
            if op["kind"] == "move":
                if self.zone.holds(e.pos):
                    return HANDLED  # a hand's wobble during a click: the item stays put
                # Out of the zone: Qt moves from the press point, so the item catches up with no lag.
                snapping, magnet = self._snap_modes(e.ctrl)
                if "own" not in op:  # the start state, kept so we can take the move over from Qt at any point
                    op["own"] = self._start_snap_move(e.view)
                    op["taken"] = False
                    # Where the selection was, drawn as a ghost until you let go (a copy: the cache changes).
                    op["ghost"] = QPainterPath(_outline_paths(self.ui, e.view)[0])
                    if op["own"] is not None and canvas.can_lift(len(op["own"]["targets"])):
                        op["taken"] = True
                        canvas.lift_items([target[0] for target in op["own"]["targets"]])
                if op["own"] is None:
                    return HANDLED if op["grabbed"] else DEFAULT
                if not op["taken"]:
                    if not (snapping or magnet or e.shift or op["grabbed"]):
                        return DEFAULT  # a plain move: Qt moves the items
                    op["taken"] = True  # snapping or an axis lock: we move them, for the rest of the drag
                self._snap_move(op, e.scene_pos - op["press"], snapping, e.shift, magnet)
                e.view.viewport().update()
                return HANDLED
            rect = QRectF(op["origin"], e.pos).normalized()
            op["rect"] = rect
            canvas.select_items(e.view.content_items_in(rect) | op["initial"])
            e.view.viewport().update()
            return HANDLED
        if e.kind == "release":
            if op is None:
                return None
            self.op = None
            if op["kind"] == "move":
                self._land(op)
                canvas.end_interaction("Move")
                done = HANDLED if op["grabbed"] else DEFAULT  # Qt never saw a grabbed item's press
                if self.zone.armed:  # never moved: a click, so it selects just the clicked item, as a still click does
                    self.zone.release()
                    self._click(op["clicked"], e, part=op["clicked"] is not op["item"])
                    return done  # Qt still needs the release, to let go of the item
                if "own" in op:  # clear the ghost (and any guides)
                    e.view.viewport().update()
                return done
            self.ui.app.set_selection_live(False)
            e.view.viewport().update()
            return HANDLED
        if e.kind == "double":
            if e.button != Qt.LeftButton:
                return None
            item = e.item
            if item is None:
                return None
            node_ui = canvas.node_ui(item.node_type)
            if node_ui is not None and node_ui.double_click is not None:
                handler = node_ui.double_click
                try:  # handlers may take the clicked point: (view, item, scene_pos)
                    takes_pos = len(inspect.signature(handler).parameters) >= 3
                except (TypeError, ValueError):
                    takes_pos = False
                result = handler(e.view, item, e.scene_pos) if takes_pos else handler(e.view, item)
                if result == "default":
                    return DEFAULT
                if result:
                    return HANDLED
            return None
        return None

    @staticmethod
    def _selected_whole(item: Any) -> Any:
        """The selected item around ``item`` that moves as one when dragged by its parts (a stack), if any."""
        parent = item.parentItem()
        while parent is not None:
            if getattr(parent, "drags_by_parts", False) and parent.isSelected():
                return parent
            parent = parent.parentItem()
        return None

    def _click(self, item: Any, e: PointerEvent, part: bool = False) -> None:
        """A press that wobbled inside the dead zone counts as a click: Qt only treats a release at the
        exact press point as one, so do what it would: within a selection, select just the clicked item."""
        if not part and (e.ctrl or not item.isSelected()):
            return
        if self.ui.session.selection.names != [item.node_name]:
            self.ui.app.run_command("select", [item.node_name])

    # ---- Snapped moves (the snap plugin) -------------------------------------------------

    def _snap_modes(self, ctrl: bool) -> tuple[bool, bool]:
        """Whether this move snaps to the grid, and to nearby items (the magnet).

        Ctrl is the free move: with either on, it turns both off. With both off, it turns the grid on."""
        snap = self.ui.service("snap")
        mag = self.ui.service("magnet")
        grid_on = snap is not None and snap.enabled
        magnet_on = mag is not None and mag.enabled
        if grid_on or magnet_on:
            return grid_on and not ctrl, magnet_on and not ctrl
        return snap is not None and ctrl, False

    def _start_snap_move(self, view: Any = None) -> dict[str, Any] | None:
        """Move the selection ourselves (not Qt) so the whole selection snaps as one."""
        targets = self.ui.canvas.transform_targets()
        if not targets:
            return None
        bounds = QRectF()
        moving = []
        for item in targets:
            bounds = bounds.united(item.scene_content_rect())
            parent = item.parentItem()
            parent_inv = parent.sceneTransform().inverted()[0] if parent is not None else QTransform()
            moving.append((item, item.sceneTransform(), parent_inv))
        magnet = None
        mag = self.ui.service("magnet")
        if mag is not None and mag.enabled and view is not None:
            start = (bounds.left(), bounds.top(), bounds.right(), bounds.bottom())
            magnet = mag.begin(view, start, self._neighbour_rects(view, targets))
        return {"targets": moving, "bounds": bounds, "guides": ([], []), "axis": None, "magnet": magnet}

    def _neighbour_rects(self, view: Any, targets: list[Any]) -> list[tuple[float, float, float, float]]:
        """What the magnet can stick to: the other visible items beside the selection (same parent)."""
        moving = set(targets)
        parents = {item.parentItem() for item in targets}
        selected = self.ui.session.selection.name_set
        shows = view.display.shows
        rects = []
        for item in self.ui.canvas.content_items():
            try:
                if (item in moving or item.node_name in selected or item.parentItem() not in parents
                        or not item.isVisible() or getattr(item, "ghosted", False) or not shows(item.node_name)):
                    continue
                r = item.scene_content_rect()
            except RuntimeError:  # replaced by a refresh
                continue
            if r.width() > 0.0 or r.height() > 0.0:
                rects.append((r.left(), r.top(), r.right(), r.bottom()))
        return rects

    def _snap_move(self, op: dict[str, Any], delta: QPointF, snapping: bool, lock: bool = False,
                   magnet: bool = False) -> None:
        """Move the selection by *delta* from where it started: snapped (to the grid, or by the magnet to
        nearby items), and with *lock* along one axis."""
        state = op["own"]
        snap = self.ui.service("snap")
        b = state["bounds"]
        dx, dy = delta.x(), delta.y()
        axis = ("h" if abs(dx) >= abs(dy) else "v") if lock else None  # the way you've moved further
        if axis == "h":
            dy = 0.0
        elif axis == "v":
            dx = 0.0
        view = op["view"]  # snap to the grid lines (and at the distances) this view shows
        mm = state.get("magnet")
        mx, my = mm.solve(dx, dy, magnet, axis) if mm is not None else (None, None)
        guides: tuple[list[float], list[float]] = ([], [])
        if snapping and snap is not None:  # the grid, on any axis the magnet leaves alone
            gx, gy = snap.delta((b.left(), b.top(), b.width(), b.height()), dx, dy, view)
            dx = gx if mx is None else mx
            dy = gy if my is None else my
            if axis == "h":  # snapping must not push the selection off its axis
                dy = 0.0
            elif axis == "v":
                dx = 0.0
            guides = ([x for x in (b.left() + dx, b.right() + dx)
                       if axis != "v" and mx is None and snap.on_grid(x, view)],
                      [y for y in (b.top() + dy, b.bottom() + dy)
                       if axis != "h" and my is None and snap.on_grid(y, view)])
        else:
            dx = dx if mx is None else mx
            dy = dy if my is None else my
        state["guides"] = guides
        state["axis"] = axis
        if mm is not None:
            self._place(state, *mm.show(dx, dy, (snapping, magnet)))
            if mm.animating:
                self._start_timer()
        else:
            self._place(state, dx, dy)
        x, y = b.left() + dx, b.top() + dy
        snapped = " · snapped to grid" if snapping and (mx is None or my is None) else ""
        stuck = mm.status() if mm is not None else ""
        locked = {"h": " · locked horizontal", "v": " · locked vertical"}.get(axis, "")
        free = "Ctrl moves freely" if (mm is not None or snapping) else "Ctrl flips snapping"
        self.ui.status(f"Move to {x:.0f}, {y:.0f}{locked}{snapped}{stuck} · Shift locks an axis · {free}")

    def _place(self, state: dict[str, Any], dx: float, dy: float) -> None:
        """Show the selection moved by (dx, dy) from where the drag started."""
        if self.ui.canvas.lift is not None:
            self.ui.canvas.move_lift(dx, dy)
            return
        shift = QTransform.fromTranslate(dx, dy)
        for item, s0, parent_inv in state["targets"]:
            try:
                item.set_local_transform(s0 * shift * parent_inv)
            except RuntimeError:  # the item was replaced by a refresh
                pass

    def _land(self, op: dict[str, Any]) -> None:
        """The drag ends: a springing selection lands on its target, so that is what is saved."""
        self._stop_timer()
        state = op.get("own") if op.get("taken") else None
        mm = state.get("magnet") if state else None
        if mm is not None:
            self._place(state, *mm.finish())

    # ---- The magnet's springs -------------------------------------------------------------------

    def _start_timer(self) -> None:
        if self.timer is None:
            self.timer = QTimer()
            self.timer.setInterval(16)
            self.timer.timeout.connect(self._tick)
        if not self.timer.isActive():
            self._last_tick = time.monotonic()
            self.timer.start()

    def _stop_timer(self) -> None:
        if self.timer is not None:
            self.timer.stop()

    def _tick(self) -> None:
        """A frame of the magnet's springs: the selection settles where it is going."""
        op = self.op
        state = op.get("own") if op is not None and op.get("taken") else None
        mm = state.get("magnet") if state else None
        if mm is None:
            self._stop_timer()
            return
        now = time.monotonic()
        mm.step(now - self._last_tick)
        self._last_tick = now
        self._place(state, *mm.shown())
        try:
            op["view"].viewport().update()
        except RuntimeError:
            pass
        if not mm.animating:
            self._stop_timer()

    def hover(self, e: PointerEvent) -> None:
        hovered = e.item
        if hovered is not self.hover_item:
            self.hover_item = hovered
            e.view.viewport().update()

    def leave(self, view: Any) -> None:
        if self.hover_item is not None:
            self.hover_item = None
            view.viewport().update()

    def paint_overlay(self, view: Any, painter: QPainter) -> None:
        self.zone.paint(view, painter)
        op = self.op
        if op is not None and op["kind"] == "rubber" and op["view"] is view and not op["rect"].isEmpty():
            painter.setPen(QPen(theme.ACCENT, 1.0))
            painter.setBrush(theme.RUBBER_FILL)
            painter.drawRect(op["rect"].adjusted(0.5, 0.5, -0.5, -0.5))
            return
        if op is not None and op["kind"] == "move" and op.get("ghost") is not None:
            self._paint_ghost(view, painter, op["ghost"])
        if op is not None and op.get("taken"):
            mm = op["own"].get("magnet")
            if mm is not None:
                mm.paint(view, painter, *mm.shown())
            self._paint_axis(view, painter, op["own"])
            self._paint_guides(view, painter, op["own"]["guides"])
            return
        hovered = self.hover_item
        if hovered is None or op is not None or not view.display.show_overlays:
            return
        if self.ui.canvas.is_outlined(hovered):
            return
        try:
            outline_fn = getattr(hovered, "outline_path", None)
            scene_path = outline_fn() if outline_fn is not None else None
            if scene_path is not None:
                polygon = None
            else:
                polygon = QPolygonF([view.to_viewport(p) for p in hovered.scene_polygon()])
        except RuntimeError:  # the item was replaced by a refresh
            self.hover_item = None
            return
        painter.setPen(QPen(QColor(61, 142, 240, 140), 1.0, Qt.DashLine))
        painter.setBrush(Qt.NoBrush)
        if polygon is not None:
            painter.drawPolygon(polygon)
        elif scene_path is not None:
            painter.save()
            painter.setTransform(view.viewportTransform(), False)
            pen = QPen(QColor(61, 142, 240, 140), 1.0, Qt.DashLine)
            pen.setCosmetic(True)
            painter.setPen(pen)
            painter.drawPath(scene_path)
            painter.restore()


    def _paint_ghost(self, view: Any, painter: QPainter, path: QPainterPath) -> None:
        """The selection's outline where the move started: a faint dashed ghost."""
        if path.isEmpty():
            return
        painter.save()
        painter.setTransform(view.viewportTransform(), False)
        painter.setBrush(Qt.NoBrush)
        color = QColor(theme.MUTED)
        color.setAlpha(170)
        pen = QPen(color, 1.0, Qt.DashLine)
        pen.setCosmetic(True)
        painter.setPen(pen)
        painter.drawPath(path)
        painter.restore()

    def _paint_axis(self, view: Any, painter: QPainter, state: dict[str, Any]) -> None:
        """The line a locked move slides along: through the selection's starting centre, across the view."""
        axis = state.get("axis")
        if axis is None:
            return
        centre = view.to_viewport(state["bounds"].center())
        size = view.viewport().rect()
        painter.setPen(QPen(theme.ACCENT, 1.0, Qt.DashLine))
        if axis == "h":
            painter.drawLine(QPointF(0.0, centre.y()), QPointF(size.width(), centre.y()))
        else:
            painter.drawLine(QPointF(centre.x(), 0.0), QPointF(centre.x(), size.height()))

    def _paint_guides(self, view: Any, painter: QPainter, guides: tuple[list[float], list[float]]) -> None:
        """The grid lines the moving selection snapped to, across the view."""
        xs, ys = guides
        if not xs and not ys:
            return
        size = view.viewport().rect()
        painter.setPen(QPen(theme.ACCENT, 1.0, Qt.DashLine))
        for x in xs:
            vx = view.to_viewport(QPointF(x, 0.0)).x()
            painter.drawLine(QPointF(vx, 0.0), QPointF(vx, size.height()))
        for y in ys:
            vy = view.to_viewport(QPointF(0.0, y)).y()
            painter.drawLine(QPointF(0.0, vy), QPointF(size.width(), vy))


def _hidden_key(view: Any) -> Any:
    """What a view's filters hide, as a cache key (None when it shows everything)."""
    hidden = view.display.hidden
    return frozenset(hidden) if hidden else None


def _outline_paths(ui: Any, view: Any) -> tuple[QPainterPath, QPainterPath]:
    """The outlines of the selection in scene coordinates: (unlocked, locked) items."""
    canvas = ui.canvas

    def build() -> tuple[QPainterPath, QPainterPath]:
        free, locked = QPainterPath(), QPainterPath()
        shows = view.display.shows
        plain = NodeItemMixin.scene_polygon
        for item in canvas.outline_items():
            if not shows(item.node_name):
                continue
            target = locked if item.locked else free
            outline_path = getattr(item, "outline_path", None)  # e.g. links: their path, in scene space
            path = outline_path() if outline_path is not None else None
            if path is not None:
                target.addPath(path)
                continue
            line = item.outline_line()
            if line is not None:
                target.moveTo(line[0])
                target.lineTo(line[1])
                continue
            if type(item).scene_polygon is plain:
                # The content rect through the item's scene transform, in one call: a closed polygon.
                target.addPolygon(item.mapToScene(item.content_rect()))
                target.closeSubpath()
                continue
            polygon = item.scene_polygon()
            polygon.append(polygon[0])
            target.addPolygon(polygon)
        return free, locked

    return canvas.cached(("select.outlines", _hidden_key(view)), build)


def paint_outlines(ui: Any, view: Any, painter: QPainter) -> None:
    tool = ui.tools.active
    if tool is not None and not tool.show_selection:
        return
    # The outlines are kept as two paths in scene coordinates (rebuilt when the selection or an item
    # changes) and drawn through the camera with a cosmetic pen: a frame of a pan or zoom then costs
    # two draw calls, not a transform and a draw call per selected item.
    free, locked = _outline_paths(ui, view)
    if free.isEmpty() and locked.isEmpty():
        return
    painter.save()
    painter.setWorldTransform(view.viewportTransform(), True)
    painter.setBrush(Qt.NoBrush)
    if not free.isEmpty():
        lift = ui.canvas.lift
        path = free if lift is None else free.translated(lift.offset)
        pen = QPen(theme.ACCENT, 1.0)
        pen.setCosmetic(True)
        painter.setPen(pen)
        painter.drawPath(path)
    if not locked.isEmpty():
        pen = QPen(theme.MUTED, 1.0, Qt.DashLine)
        pen.setCosmetic(True)
        painter.setPen(pen)
        painter.drawPath(locked)
    painter.restore()


def activate_ui(ui: Any) -> None:
    ui.register_tool(SelectTool(ui))
    ui.overlay(lambda view, painter: paint_outlines(ui, view, painter), order=40, during_lift=True)
    canvas = ui.canvas

    def selectable_items() -> list[Any]:
        view = ui.app.active_view()
        shown = view.display.shows if view is not None else (lambda _name: True)
        return [item for item in canvas.content_items() if not item.locked and item.isVisible()
                and not item.ghosted and shown(item.node_name) and not _covered_by_compound(item)]

    def select_all() -> list[str]:
        """Select every visible, unlocked item."""
        names = [item.node_name for item in selectable_items()]
        ui.run("select", names)
        ui.status(f"Selected {len(names)} item(s)")
        return names

    def invert_selection() -> list[str]:
        """Select every selectable item that isn't selected, and deselect the rest."""
        current = set(ui.session.selection.names)
        names = [item.node_name for item in selectable_items() if item.node_name not in current]
        ui.run("select", names)
        return names

    ui.command("all", select_all, alias="select_all", undoable=False)
    ui.command("invert", invert_selection, alias="invert_selection", undoable=False)
    ui.action("select.all", "select.all", "Select All", keywords="everything", category="Edit",
              icon="select_all")
    ui.action("select.invert", "select.invert", "Invert Selection", keywords="reverse opposite", category="Edit",
              icon="invert")
    ui.bind("Ctrl+A", "select.all")
    ui.bind("Ctrl+Shift+I", "select.invert")
    ui.menu("canvas", "select.all", group="select", order=0, when="selection.count == 0")
    # With a selection, everything about selecting more (or other) things is one sub-menu.
    ui.menu("canvas", "select.invert", path="Select", group="select.pick", order=0, when="selection.count > 0")
    ui.place_submenu("canvas", "Select", "transform", 30, icon="select_all")

    def set_drag_threshold(pixels: int) -> int:
        """How far (screen pixels) a press on an item or handle must travel before it moves anything;
        0 uses the system's drag distance. A bigger dead zone stops a wobbly click from nudging things."""
        pixels = int(pixels)
        if not 0 <= pixels <= 100:
            raise CommandError("The drag threshold is 0 (system default) to 100 pixels")
        ui.app.settings.setValue(DRAG_THRESHOLD_SETTING, pixels)
        now = drag_threshold(ui.app)
        ui.status(f"Drag threshold: {now} px" + (" (system default)" if pixels == 0 else ""))
        return now

    def choose_drag_threshold() -> int | None:
        """Ask how far a press must travel before it moves anything."""
        current = int(ui.app.settings.value(DRAG_THRESHOLD_SETTING, 0) or 0)
        pixels, ok = QInputDialog.getInt(
            ui.app.main_window(), "Drag threshold",
            "Pixels the pointer must move before a press on an item\nor handle moves it (0 = system default, "
            f"{QApplication.startDragDistance()} px):", current, 0, 100)
        if not ok:
            return None
        return ui.app.run_command("select.set_drag_threshold", pixels)

    ui.command("set_drag_threshold", set_drag_threshold, undoable=False)
    ui.command("choose_drag_threshold", choose_drag_threshold, undoable=False, echo=False)
    ui.action("select.drag_threshold", "select.choose_drag_threshold", "Drag Threshold…",
              keywords="dead zone accidental move nudge click wobble jitter sensitivity", category="Preferences",
              icon="settings")
    ui.menu("canvas", "select.drag_threshold", path="File/Preferences", group="file.input", order=0)

    def on_selection(_event: Any) -> None:
        names = ui.session.selection.names
        if len(names) == 1 and canvas.nodes.get(names[0], {}).get("type") == "image":
            ui.status("Drag corners to scale (Shift: free, Alt: from center) · drag outside a corner to rotate")
        elif len(names) > 1:
            ui.status(f"{len(names)} items selected")

    ui.on_ui("ui.selection_changed", on_selection)


def _covered_by_compound(item: Any) -> bool:
    parent = item.parentItem()
    while parent is not None:
        if getattr(parent, "captures_children", False):
            return True
        parent = parent.parentItem()
    return False
