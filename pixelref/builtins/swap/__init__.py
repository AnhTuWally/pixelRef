"""Swap mode: drag one item into another's swap socket and hold to trade their places.

Swapping happens only in *swap mode* (Alt+S, Arrange ▸ Swap Mode; Esc or Alt+S again to leave),
so ordinary drags never swap anything. In swap mode, while a single item is dragged with the Select tool over another item, a small round ⇄
*socket* shows at that item's centre. Resting the pointer inside the socket fills a ring around
it; once it is full the other item is *armed*: it pulses, the socket becomes a solid ⇄ badge
and a dashed ghost shows where it will go. Letting go then swaps the two (``arrange.swap``:
each centre goes where the other's was) and both slide into place.

Only the socket swaps: dropping anywhere else on the item is an ordinary move (pictures stacked
on top of each other stay stacked), and leaving the socket before letting go disarms it.

Qt sends no mouse moves while the pointer is still, so a timer ticks through the drag. The
pointer is the one the view last saw move (an event filter on its viewport): the dragged item
can lag it or jump (snapping, an axis lock). The swap runs inside the move's undo step:
one Ctrl+Z puts both items back.
"""

from __future__ import annotations

import math
import time
from typing import Any, Callable

from PySide6.QtCore import QEasingCurve, QEvent, QObject, QPointF, QRectF, Qt, QTimer, QVariantAnimation
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen, QPolygonF

DWELL_MS = 450  # how long to rest in the socket before the swap arms
SOCKET_RADIUS = 22.0  # screen pixels; smaller on items too small on screen to hold it
SOCKET_MIN_RADIUS = 12.0
SOCKET_LEAVE = 1.35  # once in, the pointer may drift this much further before it counts as out
SOCKET_FADE_MS = 150  # the socket fades in as the pointer reaches an item
POP_MS = 220  # the badge's pop when the swap arms
SLIDE_MS = 280
TICK_MS = 16

ACCENT = QColor(255, 186, 72)  # warm amber: unlike the green "join/into" drops it stands aside for


class PointerWatch(QObject):
    """Remembers where the pointer last moved over one view's viewport (viewport pixels)."""

    def __init__(self) -> None:
        super().__init__()
        self.pos: QPointF | None = None

    def eventFilter(self, _watched: QObject, event: QEvent) -> bool:  # noqa: N802
        if event.type() == QEvent.MouseMove:
            self.pos = QPointF(event.position())
        return False


class SwapGesture:
    def __init__(self, ui: Any, now: Callable[[], float] = time.monotonic) -> None:
        self.ui = ui
        self._now = now
        self.active = False  # swap mode: only then do drags swap
        self.listeners: list[Callable[[], None]] = []  # told when swap mode turns on or off
        self.timer = QTimer()
        self.timer.setInterval(TICK_MS)
        self.timer.timeout.connect(self.tick)
        self._slide: QVariantAnimation | None = None
        self._watch = PointerWatch()
        self._watched: Any = None  # the viewport the watch is installed on
        self.reset()

    # ---- Swap mode --------------------------------------------------------------------------

    def set_active(self, on: bool) -> None:
        on = bool(on)
        if on == self.active:
            return
        self.active = on
        if not on:
            self._disarm()
        for listener in list(self.listeners):
            listener()
        self._repaint_all()

    def _repaint_all(self) -> None:
        for view in list(getattr(self.ui.app, "views", {}).values()):
            try:
                view.viewport().update()
            except (RuntimeError, AttributeError):
                pass

    @property
    def dwell_s(self) -> float:
        try:
            ms = int(self.ui.settings.value("dwell_ms", DWELL_MS) or DWELL_MS)
        except (TypeError, ValueError):
            ms = DWELL_MS
        return max(100, ms) / 1000.0

    # ---- State ------------------------------------------------------------------------------

    def reset(self) -> None:
        self._unwatch()
        self.dragged: str | None = None
        self.view: Any = None
        self.press: QPointF | None = None  # where the dragged item was grabbed (scene)
        self.start_centre: tuple[float, float] | None = None  # its centre before the drag (world)
        self.start_rect: QRectF | None = None  # its outline before the drag (scene)
        self.target: str | None = None
        self.target_since = 0.0  # when the pointer reached the target (the socket fades in)
        self.entered_at: float | None = None  # when the pointer went into its socket (None: outside)
        self.armed_at: float | None = None
        self.pointer: QPointF | None = None  # the pointer now (scene)

    @property
    def armed(self) -> bool:
        return self.armed_at is not None and self.target is not None

    def progress(self) -> float:
        if self.target is None or self.entered_at is None:
            return 0.0
        if self.armed:
            return 1.0
        return min(1.0, (self._now() - self.entered_at) / self.dwell_s)

    def _disarm(self) -> None:
        if self.armed and self.ui.canvas.drop_claim == "swap":
            self.ui.canvas.drop_claim = None
        self.target = None
        self.entered_at = None
        self.armed_at = None

    # ---- The drag ---------------------------------------------------------------------------

    def interaction(self, event: str) -> None:
        """canvas interaction listener: a drag began, ended or was cancelled."""
        if event == "begin":
            self.finish_slide()
            self.reset()
            if self.active:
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
        op = self._move_op() if self.active else None
        if op is None:
            if self.target is not None:
                self._disarm()
                self._repaint()
            return
        canvas, session = self.ui.canvas, self.ui.session
        if self.dragged is None:
            pressed = getattr(op.get("item"), "node_name", None)
            moving = session.scene.top_level(session.selection.names)
            name = moving[0] if len(moving) == 1 else None
            # What moves is the selection: the pressed item, or the group it belongs to.
            if (name is None or pressed is None or not session.scene.has(pressed)
                    or (pressed != name and name not in session.scene.ancestors(pressed))
                    or not self._eligible(name)):
                self.timer.stop()  # several items, or one that can't swap: a plain move
                return
            rect = session.world_bounds(name)  # the model: still where the drag started
            if rect is None:
                self.timer.stop()
                return
            self.dragged, self.view, self.press = name, op["view"], QPointF(op["press"])
            self.start_centre = (rect[0] + rect[2] / 2.0, rect[1] + rect[3] / 2.0)
            self.start_rect = QRectF(*rect)  # not the item's: Qt may have moved it already
            self._watch_view(self.view)
        item = canvas.item(self.dragged)
        if item is None:
            self._disarm()
            return
        try:
            moved = item.scene_content_rect().center() - self.start_rect.center()
        except RuntimeError:  # replaced by a refresh
            return
        seen = self._watch.pos
        self.pointer = self.view.to_scene(seen) if seen is not None else self.press + moved
        target = self.target_at(self.pointer)
        now = self._now()
        if target != self.target:
            self._disarm()
            if target is not None:
                self.target, self.target_since = target, now
        if self.target is None:
            self._repaint()
            return
        socket = self.socket()
        if socket is None:
            self._disarm()
            self._repaint()
            return
        centre, radius = socket
        here = self.view.to_viewport(self.pointer)
        distance = math.hypot(here.x() - centre.x(), here.y() - centre.y())
        inside = distance <= radius * (SOCKET_LEAVE if self.entered_at is not None else 1.0)
        if not inside:
            if self.armed and canvas.drop_claim == "swap":
                canvas.drop_claim = None
            self.entered_at = self.armed_at = None  # out of the socket: a plain drop again
        else:
            if self.entered_at is None:
                self.entered_at = now
            if not self.armed and now - self.entered_at >= self.dwell_s:
                self.armed_at = now
                canvas.drop_claim = "swap"
        self._repaint()

    def socket(self) -> tuple[QPointF, float] | None:
        """The target's swap socket: its centre and radius, in the view's pixels."""
        item = self.ui.canvas.item(self.target) if self.target else None
        if item is None or self.view is None:
            return None
        try:
            box = QPolygonF([self.view.to_viewport(p) for p in item.scene_polygon()]).boundingRect()
            centre = self.view.to_viewport(item.scene_content_rect().center())
        except RuntimeError:
            return None
        radius = min(SOCKET_RADIUS, 0.3 * min(box.width(), box.height()))
        return centre, max(SOCKET_MIN_RADIUS, radius)

    def _watch_view(self, view: Any) -> None:
        self._unwatch()
        try:
            viewport = view.viewport()
            viewport.installEventFilter(self._watch)
        except RuntimeError:
            return
        self._watched = viewport

    def _unwatch(self) -> None:
        watched, self._watched = getattr(self, "_watched", None), None
        if watched is not None:
            try:
                watched.removeEventFilter(self._watch)
            except RuntimeError:
                pass
        if hasattr(self, "_watch"):
            self._watch.pos = None

    def _eligible(self, name: str) -> bool:
        """Unlocked, visible canvas content, or a closed group (it moves as one)."""
        session = self.ui.session
        node_type = session.scene.get_node(name).node_type
        if not session.types.is_canvas(node_type):
            return False
        if session.types.has_capability(node_type, "container") and not self._is_closed_group(name):
            return False  # a plain container: its members are picked one by one
        if session.compute(name, "world_locked") or not session.compute(name, "world_visibility"):
            return False
        return session.world_bounds(name) is not None

    def _is_closed_group(self, name: str) -> bool:
        """A group picked as a whole (clicks on its members pick it), not one opened to work inside."""
        item = self.ui.canvas.item(name)
        return bool(getattr(item, "captures_children", False)) and not getattr(item, "editing", False)

    def is_group(self, name: str | None) -> bool:
        if not name:
            return False
        session = self.ui.session
        return session.types.has_capability(session.scene.get_node(name).node_type, "container")

    def target_at(self, point: QPointF) -> str | None:
        """The item to swap with under ``point`` (scene): the front-most one, other than the dragged one.
        A closed group counts across its whole box, gaps between its members included (its socket
        is at the box's centre, which may fall between them)."""
        view, scene = self.view, self.ui.session.scene
        dragged = self.dragged
        for qitem in view.scene().items(point, Qt.IntersectsItemBoundingRect, Qt.DescendingOrder):
            name = getattr(qitem, "node_name", None)
            if name is None or not scene.has(name) or self.ui.canvas.item(name) is not qitem:
                continue
            if not self._is_closed_group(name) and not qitem.contains(qitem.mapFromScene(point)):
                continue  # only its bounding box is there, not the item itself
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
        """What a click there would pick: content inside content (a note on an image) swaps as the
        item it's on, and a member of a closed group as the group."""
        session = self.ui.session
        for ancestor in session.scene.ancestors(name):
            node_type = session.scene.get_node(ancestor).node_type
            if not session.types.is_canvas(node_type):
                break
            if session.types.has_capability(node_type, "container") and not self._is_closed_group(ancestor):
                break  # an open group or a plain container: its members stand on their own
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
        """Draw each item ``offset`` away from where the document has it, then glide it there.

        Home is read from the document at every step, never from the item: the canvas may not
        have caught up with the swap yet when the slide starts (its refresh comes a moment later)."""
        self.finish_slide()
        canvas, session = self.ui.canvas, self.ui.session
        names = [(name, QPointF(offset)) for name, offset in slides if canvas.item(name) is not None]
        if not names:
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
                for name, offset in names:
                    item = canvas.item(name)  # the current one: a refresh may have replaced it
                    rect = session.world_bounds(name) if session.scene.has(name) else None
                    if item is None or rect is None:
                        continue
                    try:
                        goal = _centre(rect) + offset * (1.0 - t)
                        shift = goal - item.scene_content_rect().center()
                        item.setPos(item.pos() + self._local_offset(item, shift))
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
        if not self.active or not view.display.show_overlays:
            return
        self._paint_banner(view, painter)
        if view is not self.view or self.target is None or self.pointer is None:
            return
        socket = self.socket()
        if socket is None:
            return
        centre, radius = socket
        now = self._now()
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        try:
            if self.is_group(self.target):
                self._paint_group_tag(view, painter)
            if self.armed:
                self._paint_armed(view, painter, now - self.armed_at, centre, radius)
            else:
                fade = min(1.0, (now - self.target_since) / (SOCKET_FADE_MS / 1000.0))
                self._paint_socket(painter, centre, radius, fade, self.entered_at is not None, self.progress())
        except RuntimeError:  # an item went away mid-paint
            pass
        finally:
            painter.restore()

    def _paint_socket(self, painter: QPainter, centre: QPointF, radius: float, fade: float, inside: bool,
                      progress: float) -> None:
        """An empty socket (dashed rim) to aim for; inside it, it lights up and the ring fills."""
        if inside:
            radius *= 1.12
        box = QRectF(centre.x() - radius, centre.y() - radius, 2 * radius, 2 * radius)
        painter.setBrush(QColor(16, 20, 26, int((170 if inside else 120) * fade)))
        if inside:
            painter.setPen(QPen(QColor(255, 255, 255, int(60 * fade)), 4.0))
        else:
            rim = QColor(ACCENT)
            rim.setAlpha(int(200 * fade))
            pen = QPen(rim, 2.0, Qt.DashLine, Qt.RoundCap)
            pen.setDashPattern([2.5, 2.5])
            painter.setPen(pen)
        painter.drawEllipse(box)
        if inside and progress > 0.0:
            painter.setPen(QPen(ACCENT, 4.0, Qt.SolidLine, Qt.RoundCap))
            painter.setBrush(Qt.NoBrush)
            painter.drawArc(box, 90 * 16, -int(round(360 * 16 * progress)))  # clockwise from 12 o'clock
        glyph = QColor(ACCENT) if inside else QColor(255, 255, 255)
        glyph.setAlpha(int((255 if inside else 190) * fade))
        self._glyph(painter, centre, glyph, int(radius * 0.8))

    def _paint_armed(self, view: Any, painter: QPainter, since: float, centre: QPointF, radius: float) -> None:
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
        self._arrow(painter, centre, view.to_viewport(self.start_rect.center()))
        # The socket, filled: a badge popping in.
        t = min(1.0, since / (POP_MS / 1000.0))
        scale = 1.12 + 0.4 * math.sin(math.pi * t) * (1.0 - t * 0.4)
        radius *= scale
        painter.setPen(QPen(QColor(16, 20, 26, 200), 2.0))
        painter.setBrush(ACCENT)
        painter.drawEllipse(centre, radius, radius)
        self._glyph(painter, centre, QColor(16, 20, 26), int(radius * 0.8))

    def _paint_group_tag(self, view: Any, painter: QPainter) -> None:
        """Swapping with a group: say so (the group's own tag style), above its top-left corner."""
        item = self.ui.canvas.item(self.target)
        if item is None:
            return
        box = QPolygonF([view.to_viewport(p) for p in item.scene_polygon()]).boundingRect()
        try:
            from pixelref.builtins.grouping.ui import paint_group_tag
        except ImportError:
            return
        count = len(self.ui.session.scene.get_node(self.target).children)
        paint_group_tag(painter, box.topLeft(), f"Swap with {self.target} · {count} item{'s' if count != 1 else ''}")

    def _paint_banner(self, view: Any, painter: QPainter) -> None:
        """Swap mode is on: say so, and how to use it, at the top of the view."""
        tool = self.ui.app.tools.active
        below_tool = bool(tool is not None and tool.banner(view))  # the tool's own banner is there
        text = "⇄  Swap mode · drag an item into another's socket and hold · Esc to leave"
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        font = QFont(painter.font())
        font.setPixelSize(12)
        font.setBold(True)
        painter.setFont(font)
        width = painter.fontMetrics().horizontalAdvance(text) + 28
        height = painter.fontMetrics().height() + 12
        top = 10.0 + (height + 8 if below_tool else 0.0)
        box = QRectF((view.viewport().width() - width) / 2.0, top, width, height)
        painter.setPen(QPen(ACCENT, 1.2))
        painter.setBrush(QColor(28, 24, 16, 235))
        painter.drawRoundedRect(box, 6, 6)
        painter.setPen(ACCENT)
        painter.drawText(box, Qt.AlignCenter, text)
        painter.restore()

    @staticmethod
    def _arrow(painter: QPainter, start: QPointF, end: QPointF) -> None:
        dx, dy = end.x() - start.x(), end.y() - start.y()
        length = math.hypot(dx, dy)
        if length < 60.0:
            return
        # Bow to one side, so it reads as a hop rather than a line through the dragged item.
        start = QPointF(start.x() + dx / length * 26.0, start.y() + dy / length * 26.0)  # past the badge
        dx, dy = end.x() - start.x(), end.y() - start.y()
        length = math.hypot(dx, dy)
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

    def escape() -> bool:
        """Esc leaves swap mode (a drag in progress is cancelled first, by the tool)."""
        if not gesture.active or canvas.interacting:
            return False
        set_mode(False)
        return True

    ui.escape_handler(escape, order=-10)

    def set_mode(on: bool | None = None) -> bool:
        """Turn swap mode on or off (default: flip it). In swap mode, drag an item into another's
        ⇄ socket and hold to swap their places; outside it, drags never swap."""
        gesture.set_active(not gesture.active if on is None else bool(on))
        ui.status("Swap mode: drag an item into another's ⇄ socket and hold · Esc to leave"
                  if gesture.active else "Left swap mode")
        ui.app.actions.refresh_states()
        return gesture.active

    ui.command("mode", set_mode, undoable=False, echo=False)
    ui.action("swap.mode", "swap.mode", "Swap Mode", category="Arrange", icon="swap",
              keywords="swap exchange trade places drag drop hold gesture mode",
              tip="Drag an item into another's ⇄ socket and hold to swap their places (Esc to leave)",
              checked=lambda: gesture.active)
    ui.bind("Alt+S", "swap.mode")
    # Shown like the rest of Arrange: with two or more items selected, or with nothing selected on a
    # board of two or more. With one item selected (or a near-empty board) the Arrange sub-menu hides.
    ui.menu("canvas", "swap.mode", path="Arrange", group="a5", order=100,
            when=lambda: (len(ui.session.selection.names) >= 2
                          or (not ui.session.selection.names and len(ui.session.scene.nodes) >= 2)))
    ui.track(lambda: gesture.set_active(False))
