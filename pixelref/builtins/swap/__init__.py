"""Hold to swap: drag one item onto another and hold still to trade their places.

While a single item is dragged with the Select tool and the pointer rests on another item, a
ring fills around the pointer. Once it is full the other item is *armed*: it pulses, a ⇄ badge
replaces the ring and a dashed ghost shows where it will go. Letting go then swaps the two
(``arrange.swap``: each centre goes where the other's was) and both slide into place. Moving
on before the ring is full, or off the item after, makes it an ordinary move again.

Qt sends no mouse moves while the pointer is still, so a timer ticks through the drag. The
pointer is followed through the dragged item itself (where it was grabbed, plus how far it has
moved), which also works for drags made by tests. The swap runs inside the move's undo step:
one Ctrl+Z puts both items back.
"""

from __future__ import annotations

import math
import time
from typing import Any, Callable

from PySide6.QtCore import QEasingCurve, QPointF, QRectF, Qt, QTimer, QVariantAnimation
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen, QPolygonF

DWELL_MS = 450  # how long to hold still before the swap arms
STILL_PX = 6.0  # how far (screen pixels) the pointer may wander while holding still
RING_DELAY_MS = 120  # the ring shows only after this, so quick drags across items never flash it
RING_RADIUS = 17.0
POP_MS = 220  # the badge's pop when the swap arms
SLIDE_MS = 280
TICK_MS = 16

ACCENT = QColor(255, 186, 72)  # warm amber: unlike the green "join/into" drops it stands aside for


class SwapGesture:
    def __init__(self, ui: Any, now: Callable[[], float] = time.monotonic) -> None:
        self.ui = ui
        self._now = now
        self.timer = QTimer()
        self.timer.setInterval(TICK_MS)
        self.timer.timeout.connect(self.tick)
        self._slide: QVariantAnimation | None = None
        self._slide_items: list[tuple[str, QPointF]] = []
        self.reset()

    # ---- Settings ---------------------------------------------------------------------------

    @property
    def enabled(self) -> bool:
        return bool(self.ui.settings.value("enabled", True, type=bool))

    def set_enabled(self, on: bool) -> None:
        self.ui.settings.setValue("enabled", bool(on))
        if not on:
            self._disarm()

    @property
    def dwell_s(self) -> float:
        try:
            ms = int(self.ui.settings.value("dwell_ms", DWELL_MS) or DWELL_MS)
        except (TypeError, ValueError):
            ms = DWELL_MS
        return max(100, ms) / 1000.0

    # ---- State ------------------------------------------------------------------------------

    def reset(self) -> None:
        self.dragged: str | None = None
        self.view: Any = None
        self.press: QPointF | None = None  # where the dragged item was grabbed (scene)
        self.start_centre: tuple[float, float] | None = None  # its centre before the drag (world)
        self.start_rect: QRectF | None = None  # its outline before the drag (scene)
        self.target: str | None = None
        self.rest: QPointF | None = None  # where the pointer settled over the target (viewport)
        self.rest_at = 0.0
        self.armed_at: float | None = None
        self.pointer: QPointF | None = None  # the pointer now (scene)

    @property
    def armed(self) -> bool:
        return self.armed_at is not None and self.target is not None

    def progress(self) -> float:
        if self.target is None:
            return 0.0
        if self.armed:
            return 1.0
        return min(1.0, (self._now() - self.rest_at) / self.dwell_s)

    def _disarm(self) -> None:
        if self.armed and self.ui.canvas.drop_claim == "swap":
            self.ui.canvas.drop_claim = None
        self.target = None
        self.rest = None
        self.armed_at = None

    # ---- The drag ---------------------------------------------------------------------------

    def interaction(self, event: str) -> None:
        """canvas interaction listener: a drag began, ended or was cancelled."""
        if event == "begin":
            self.finish_slide()
            self.reset()
            if self.enabled:
                self.timer.start()
            return
        self.timer.stop()
        view = self.view
        self.reset()
        if view is not None:
            try:
                view.viewport().update()
            except RuntimeError:
                pass

    def _move_op(self) -> dict[str, Any] | None:
        tool = self.ui.app.tools.active
        op = getattr(tool, "op", None)
        if not op or op.get("kind") != "move" or "own" not in op or not self.ui.canvas.interacting:
            return None  # not (yet) a move: a click still in its dead zone, a resize, a band…
        return op

    def tick(self) -> None:
        """Follow the drag: find the item under the pointer, time the hold, arm the swap."""
        op = self._move_op() if self.enabled else None
        if op is None:
            if self.target is not None:
                self._disarm()
                self._repaint()
            return
        canvas, session = self.ui.canvas, self.ui.session
        if self.dragged is None:
            item = op.get("item")
            name = getattr(item, "node_name", None)
            moving = session.scene.top_level(session.selection.names)
            if name is None or moving != [name] or not self._eligible(name):
                self.timer.stop()  # several items, or one that can't swap: a plain move
                return
            rect = session.world_bounds(name)  # the model: still where the drag started
            if rect is None:
                self.timer.stop()
                return
            self.dragged, self.view, self.press = name, op["view"], QPointF(op["press"])
            self.start_centre = (rect[0] + rect[2] / 2.0, rect[1] + rect[3] / 2.0)
            self.start_rect = QRectF(*rect)  # not the item's: Qt may have moved it already
        item = canvas.item(self.dragged)
        if item is None:
            self._disarm()
            return
        try:
            moved = item.scene_content_rect().center() - self.start_rect.center()
        except RuntimeError:  # replaced by a refresh
            return
        self.pointer = self.press + moved
        target = self.target_at(self.pointer)
        here = self.view.to_viewport(self.pointer)
        now = self._now()
        if target != self.target:
            self._disarm()
            if target is not None:
                self.target, self.rest, self.rest_at = target, here, now
        elif target is not None and not self.armed:
            if math.hypot(here.x() - self.rest.x(), here.y() - self.rest.y()) > STILL_PX:
                self.rest, self.rest_at = here, now  # still moving: start the hold again
            elif now - self.rest_at >= self.dwell_s:
                self.armed_at = now
                canvas.drop_claim = "swap"
        self._repaint()

    def _eligible(self, name: str) -> bool:
        api = self.ui.service("transform")
        try:
            return api is not None and api.targets([name], minimum=1) == [name]
        except Exception:  # noqa: BLE001  (CommandError: locked, hidden, a container)
            return False

    def target_at(self, point: QPointF) -> str | None:
        """The item to swap with under ``point`` (scene): the front-most one, other than the dragged one."""
        view, scene = self.view, self.ui.session.scene
        dragged = self.dragged
        for qitem in view.scene().items(point, Qt.IntersectsItemShape, Qt.DescendingOrder):
            name = getattr(qitem, "node_name", None)
            if name is None or not scene.has(name) or self.ui.canvas.item(name) is not qitem:
                continue
            name = self._outer(name)
            if name == dragged:
                continue
            if dragged in scene.ancestors(name) or name in scene.ancestors(dragged):
                continue
            if not qitem.isVisible() or getattr(qitem, "ghosted", False) or not view.display.shows(name):
                continue
            if not self._eligible(name):
                continue
            return name
        return None

    def _outer(self, name: str) -> str:
        """Content inside content (a note on an image) swaps as the item it's on."""
        session = self.ui.session
        for ancestor in session.scene.ancestors(name):
            node_type = session.scene.get_node(ancestor).node_type
            if not session.types.is_canvas(node_type) or session.types.has_capability(node_type, "container"):
                break
            name = ancestor
        return name

    def _repaint(self) -> None:
        if self.view is not None:
            try:
                self.view.viewport().update()
            except RuntimeError:
                self.view = None

    # ---- Release ----------------------------------------------------------------------------

    def after_edit(self, label: str, _names: list[str]) -> None:
        """canvas interaction handler: the drag ended armed, so swap (in the move's undo step)."""
        if label != "Move" or not self.armed or self.ui.canvas.drop_claim != "swap":
            return
        a, b, origin = self.dragged, self.target, self.start_centre
        session = self.ui.session
        if not (session.scene.has(a) and session.scene.has(b)):
            return
        before_a, before_b = session.world_bounds(a), session.world_bounds(b)
        self.ui.run("arrange.swap", [a, b], origin=origin)
        if session.commands.exists("backdrops.settle"):  # it stood aside: settle both at their new places
            try:
                self.ui.run("backdrops.settle", [a, b])
            except Exception:  # noqa: BLE001  (never lose the swap over a membership problem)
                pass
        after_a, after_b = session.world_bounds(a), session.world_bounds(b)
        self.ui.status(f"Swapped {self._title(a)} ⇄ {self._title(b)}")
        if None not in (before_a, before_b, after_a, after_b):
            slides = [(a, _centre(before_a) - _centre(after_a)), (b, _centre(before_b) - _centre(after_b))]
            QTimer.singleShot(0, lambda: self.slide(slides))  # once the canvas shows where they ended up

    def _title(self, name: str) -> str:
        node = self.ui.session.scene.get_node(name)
        return str(node.attrs.get("title") or node.attrs.get("label") or name)

    # ---- Slide into place (visual only: the document already has them swapped) --------------

    def slide(self, slides: list[tuple[str, QPointF]]) -> None:
        """Draw each item ``offset`` away from where it is, then glide it home."""
        self.finish_slide()
        canvas = self.ui.canvas
        items = []
        for name, offset in slides:
            item = canvas.item(name)
            if item is not None:
                items.append((item, QPointF(item.pos()), self._local_offset(item, offset)))
        if not items:
            return
        animation = QVariantAnimation()
        animation.setStartValue(0.0)
        animation.setEndValue(1.0)
        animation.setDuration(SLIDE_MS)
        animation.setEasingCurve(QEasingCurve.OutBack)

        def place(t: float) -> None:
            was = canvas.syncing
            canvas.syncing = True  # a visual offset, not an edit: nothing to commit
            try:
                for item, home, offset in items:
                    try:
                        item.setPos(home + offset * (1.0 - t))
                    except RuntimeError:
                        pass
            finally:
                canvas.syncing = was

        animation.valueChanged.connect(lambda v: place(float(v)))
        animation.finished.connect(lambda: place(1.0))
        self._slide = animation
        self._place = place
        place(0.0)
        animation.start()

    @staticmethod
    def _local_offset(item: Any, offset: QPointF) -> QPointF:
        """A world offset in the item's parent's space (pos is in its parent's coordinates)."""
        parent = item.parentItem()
        if parent is None:
            return QPointF(offset)
        origin = parent.mapFromScene(QPointF(0.0, 0.0))
        return parent.mapFromScene(offset) - origin

    def finish_slide(self) -> None:
        animation, self._slide = self._slide, None
        if animation is not None:
            animation.stop()
            self._place(1.0)

    # ---- Overlay ----------------------------------------------------------------------------

    def paint(self, view: Any, painter: QPainter) -> None:
        if view is not self.view or self.target is None or self.pointer is None:
            return
        if not view.display.show_overlays:
            return
        now = self._now()
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        try:
            if self.armed:
                self._paint_armed(view, painter, now - self.armed_at)
            else:
                held = now - self.rest_at
                fade = min(1.0, max(0.0, (held - RING_DELAY_MS / 1000.0) / 0.1))
                if fade > 0.0:
                    self._paint_ring(painter, view.to_viewport(self.pointer), self.progress(), fade)
        except RuntimeError:  # an item went away mid-paint
            pass
        finally:
            painter.restore()

    def _paint_ring(self, painter: QPainter, centre: QPointF, progress: float, fade: float) -> None:
        box = QRectF(centre.x() - RING_RADIUS, centre.y() - RING_RADIUS, 2 * RING_RADIUS, 2 * RING_RADIUS)
        painter.setBrush(QColor(16, 20, 26, int(150 * fade)))
        painter.setPen(QPen(QColor(255, 255, 255, int(55 * fade)), 4.0))
        painter.drawEllipse(box)
        arc = QColor(ACCENT)
        arc.setAlpha(int(255 * fade))
        painter.setPen(QPen(arc, 4.0, Qt.SolidLine, Qt.RoundCap))
        painter.setBrush(Qt.NoBrush)
        painter.drawArc(box, 90 * 16, -int(round(360 * 16 * progress)))  # clockwise from 12 o'clock
        self._glyph(painter, centre, QColor(255, 255, 255, int(200 * fade)), 13)

    def _paint_armed(self, view: Any, painter: QPainter, since: float) -> None:
        canvas = self.ui.canvas
        target = canvas.item(self.target)
        dragged = canvas.item(self.dragged)
        if target is None or dragged is None:
            return
        pulse = 0.5 + 0.5 * math.sin(since * 2 * math.pi * 2.2)
        # The target, glowing.
        polygon = QPolygonF([view.to_viewport(p) for p in target.scene_polygon()])
        glow = QColor(ACCENT)
        glow.setAlpha(int(40 + 40 * pulse))
        painter.setBrush(glow)
        painter.setPen(QPen(ACCENT, 2.0 + 1.5 * pulse))
        painter.drawPolygon(polygon)
        # Where it will go: a dashed ghost of the dragged item's old place, and an arrow to it.
        ghost = QPolygonF([view.to_viewport(p) for p in _rect_points(self.start_rect)])
        painter.setBrush(Qt.NoBrush)
        dash = QPen(ACCENT, 1.6, Qt.DashLine)
        dash.setDashPattern([5, 4])
        painter.setPen(dash)
        painter.drawPolygon(ghost)
        start = view.to_viewport(target.scene_content_rect().center())
        end = view.to_viewport(self.start_rect.center())
        self._arrow(painter, start, end)
        # The badge, popping in.
        t = min(1.0, since / (POP_MS / 1000.0))
        scale = 1.0 + 0.45 * math.sin(math.pi * t) * (1.0 - t * 0.4)
        centre = view.to_viewport(self.pointer)
        radius = RING_RADIUS * scale
        painter.setPen(QPen(QColor(16, 20, 26, 200), 2.0))
        painter.setBrush(ACCENT)
        painter.drawEllipse(centre, radius, radius)
        self._glyph(painter, centre, QColor(16, 20, 26), int(14 * scale))

    @staticmethod
    def _arrow(painter: QPainter, start: QPointF, end: QPointF) -> None:
        dx, dy = end.x() - start.x(), end.y() - start.y()
        length = math.hypot(dx, dy)
        if length < 24.0:
            return
        # Bow to one side, so it reads as a hop rather than a line through the dragged item.
        nx, ny = -dy / length, dx / length
        bend = min(80.0, length * 0.25)
        control = QPointF((start.x() + end.x()) / 2 + nx * bend, (start.y() + end.y()) / 2 + ny * bend)
        path = QPainterPath(start)
        path.quadTo(control, end)
        painter.setBrush(Qt.NoBrush)
        painter.setPen(QPen(ACCENT, 2.2, Qt.SolidLine, Qt.RoundCap))
        painter.drawPath(path)
        tx, ty = end.x() - control.x(), end.y() - control.y()
        tl = math.hypot(tx, ty) or 1.0
        tx, ty = tx / tl, ty / tl
        head = QPolygonF([end, QPointF(end.x() - 10 * tx + 5 * ty, end.y() - 10 * ty - 5 * tx),
                          QPointF(end.x() - 10 * tx - 5 * ty, end.y() - 10 * ty + 5 * tx)])
        painter.setPen(Qt.NoPen)
        painter.setBrush(ACCENT)
        painter.drawPolygon(head)

    @staticmethod
    def _glyph(painter: QPainter, centre: QPointF, color: QColor, size: int) -> None:
        font = QFont()
        font.setPixelSize(max(6, size))
        font.setBold(True)
        painter.setFont(font)
        painter.setPen(color)
        box = QRectF(centre.x() - 20, centre.y() - 20, 40, 40)
        painter.drawText(box, Qt.AlignCenter, "⇄")


def _centre(rect: list[float]) -> QPointF:
    return QPointF(rect[0] + rect[2] / 2.0, rect[1] + rect[3] / 2.0)


def _rect_points(rect: QRectF) -> list[QPointF]:
    return [rect.topLeft(), rect.topRight(), rect.bottomRight(), rect.bottomLeft()]


def activate_ui(ui: Any) -> None:
    canvas = ui.canvas
    gesture = SwapGesture(ui)
    ui.provide_service("swap.gesture", gesture)

    canvas.interaction_listeners.append(gesture.interaction)
    ui.track(lambda: gesture.interaction in canvas.interaction_listeners
             and canvas.interaction_listeners.remove(gesture.interaction))
    ui.track(canvas.add_interaction_handler(gesture.after_edit))
    ui.track(gesture.timer.stop)
    ui.track(gesture.finish_slide)
    ui.overlay(gesture.paint, order=43)

    def toggle() -> bool:
        """Turn hold-to-swap on or off: drag an item onto another and hold still to swap their places."""
        gesture.set_enabled(not gesture.enabled)
        ui.status(f"Hold to swap {'on' if gesture.enabled else 'off'}: drag an item onto another and hold still")
        ui.app.actions.refresh_states()
        return gesture.enabled

    ui.command("toggle", toggle, undoable=False, echo=False)
    ui.action("swap.toggle", "swap.toggle", "Hold to Swap While Dragging", category="Arrange", icon="swap",
              keywords="swap exchange trade places drag drop hold gesture",
              tip="Drag an item onto another and hold still: a ring fills, and letting go swaps their places",
              checked=lambda: gesture.enabled)
    ui.menu("canvas", "swap.toggle", path="View", group="view.behaviour", order=1)
