"""Pose history on the canvas (Alt+Z): an onion-skin trail of where the selected item has been.

Each past pose is drawn as a tinted, see-through copy of the item (older ones fainter), joined
to the item by a dotted path, with a numbered badge (1 = the pose before the last change).
Hover a ghost to see what moved it and when; click it to put the item back there.
"""

from __future__ import annotations

import math
import time
from typing import Any

from PySide6.QtCore import QElapsedTimer, QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPainterPath, QPen, QPolygonF, QTransform
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QStyleOptionGraphicsItem, QVBoxLayout, QWidget

from pixelref.plugin_api import xform
from pixelref.plugin_api.contracts import InspectorSection, SelectionInfo
from pixelref.plugin_api.ui import (
    HANDLED, InputHandler, PointerEvent, parent_scene_transform, theme, to_qtransform, widgets as w)

GHOST_TINT = QColor(120, 190, 255)
THUMB_MAX = 384  # longest side of the cached picture ghosts are drawn from
BADGE_R = 9.0
SWEEP_MS = 260


def ago(t: float, now: float | None = None) -> str:
    seconds = max(0.0, (time.time() if now is None else now) - float(t or 0.0))
    if seconds < 45:
        return "just now"
    for size, unit in ((86400, "day"), (3600, "hour"), (60, "min")):
        if seconds >= size:
            n = int(round(seconds / size))
            return f"{n} {unit}{'s' if n != 1 and unit != 'min' else ''} ago"
    return "just now"


def ghost_transform(item: Any, pose: dict[str, Any]) -> QTransform:
    """Item → scene transform the item would have in ``pose`` (same parent)."""
    return to_qtransform(xform.local_matrix(pose) if pose else xform.IDENTITY) * parent_scene_transform(item)


def activate_pose_history_ui(ui: Any) -> None:
    app = ui.app
    canvas = ui.canvas
    session = ui.session
    history = ui.service("pose_history")
    state: dict[str, Any] = {"shown": False, "hover": None, "press": None, "sweep": None}
    thumbs: dict[str, QImage | None] = {}

    # ---- What is shown -------------------------------------------------------------------

    def target() -> tuple[str, Any, list[dict[str, Any]]] | None:
        names = session.selection.names
        if len(names) != 1 or not session.scene.has(names[0]):
            return None
        item = canvas.item(names[0])
        if item is None or not item.isVisible():
            return None
        entries = history.entries(names[0])
        return (names[0], item, entries) if entries else None

    def ghosts(view: Any) -> list[dict[str, Any]]:
        """Each past pose, newest first: its transform and its outline in viewport pixels."""
        found = target()
        if found is None:
            return []
        name, item, entries = found
        rect = item.content_rect()
        to_view = view.viewportTransform()
        out: list[dict[str, Any]] = []
        for index, entry in enumerate(entries):
            scene_t = ghost_transform(item, entry["pose"])
            polygon = (scene_t * to_view).map(QPolygonF(rect))
            center = (scene_t * to_view).map(rect.center())
            # Poses that share a centre (a rotation or flip in place) get badges side by side.
            badge = QPointF(center)
            while any(math.hypot(badge.x() - g["badge"].x(), badge.y() - g["badge"].y()) < 2 * BADGE_R
                      for g in out):
                badge += QPointF(2 * BADGE_R + 3, 0)
            out.append({"index": index, "entry": entry, "scene_t": scene_t, "polygon": polygon,
                        "center": center, "badge": badge, "name": name, "item": item})
        return out

    def update_views() -> None:
        for view in app.views.values():
            view.viewport().update()

    # ---- The ghost picture: the item's own content, tinted, rendered once ----------------

    def thumb(name: str, item: Any) -> QImage | None:
        if name in thumbs:
            return thumbs[name]
        rect = item.content_rect()
        image = None
        if rect.width() > 0 and rect.height() > 0:
            scale = min(1.0, THUMB_MAX / max(rect.width(), rect.height()))
            size = (max(1, math.ceil(rect.width() * scale)), max(1, math.ceil(rect.height() * scale)))
            image = QImage(size[0], size[1], QImage.Format_ARGB32_Premultiplied)
            image.fill(Qt.transparent)
            painter = QPainter(image)
            try:
                painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
                painter.scale(scale, scale)
                painter.translate(-rect.topLeft())
                option = QStyleOptionGraphicsItem()
                option.exposedRect = rect
                item.paint_content(painter, option, None)
                painter.resetTransform()
                painter.setCompositionMode(QPainter.CompositionMode_SourceAtop)
                tint = QColor(GHOST_TINT)
                tint.setAlpha(110)
                painter.fillRect(image.rect(), tint)
            except Exception:  # noqa: BLE001 — an item that can't paint offscreen gets an outline only
                image = None
            finally:
                painter.end()
        thumbs[name] = image
        return image

    def forget_thumbs(_event: Any = None) -> None:
        thumbs.clear()

    # ---- Painting ------------------------------------------------------------------------

    def paint_ghost(view: Any, painter: QPainter, ghost: dict[str, Any], opacity: float, hovered: bool) -> None:
        item, rect = ghost["item"], ghost["item"].content_rect()
        image = thumb(ghost["name"], item)
        painter.save()
        painter.setTransform(ghost["scene_t"] * view.viewportTransform(), False)
        painter.setOpacity(opacity)
        if image is not None:
            painter.drawImage(rect, image)
        else:
            fill = QColor(GHOST_TINT)
            fill.setAlpha(60)
            painter.fillRect(rect, fill)
        painter.restore()
        painter.save()
        color = QColor(theme.ACCENT if hovered else GHOST_TINT)
        color.setAlphaF(0.95 if hovered else 0.35 + 0.4 * opacity)
        pen = QPen(color, 2.0 if hovered else 1.0, Qt.SolidLine if hovered else Qt.DashLine)
        pen.setCosmetic(True)
        painter.setPen(pen)
        painter.setBrush(Qt.NoBrush)
        painter.drawPolygon(ghost["polygon"])
        painter.restore()

    def paint_badge(painter: QPainter, center: QPointF, number: int, hovered: bool) -> None:
        painter.setPen(QPen(QColor(255, 255, 255, 220), 1.2))
        painter.setBrush(theme.ACCENT if hovered else QColor(40, 70, 110, 230))
        painter.drawEllipse(center, BADGE_R, BADGE_R)
        font = QFont(painter.font())
        font.setBold(True)
        font.setPointSizeF(max(6.0, font.pointSizeF() * 0.8))
        painter.setFont(font)
        painter.setPen(QColor("#ffffff"))
        painter.drawText(QRectF(center.x() - BADGE_R, center.y() - BADGE_R, 2 * BADGE_R, 2 * BADGE_R),
                         Qt.AlignCenter, str(number))

    def paint_label(view: Any, painter: QPainter, ghost: dict[str, Any]) -> None:
        entry = ghost["entry"]
        lines = [f"{ghost['index'] + 1} · before {entry['label']} · {ago(entry['t'])}", "Click to put it back here"]
        metrics = painter.fontMetrics()
        width = max(metrics.horizontalAdvance(line) for line in lines) + 16
        line_h = metrics.height() + 2
        box = QRectF(ghost["badge"].x() + BADGE_R + 6, ghost["badge"].y() - line_h, width, line_h * 2 + 8)
        viewport = view.viewport()
        if box.right() > viewport.width() - 4:
            box.moveRight(ghost["badge"].x() - BADGE_R - 6)
        painter.setPen(QPen(theme.ACCENT, 1.0))
        painter.setBrush(theme.PANEL_BG)
        painter.drawRoundedRect(box, 5, 5)
        for i, line in enumerate(lines):
            painter.setPen(theme.TEXT_LIGHT if i == 0 else theme.MUTED)
            painter.drawText(QRectF(box.x() + 8, box.y() + 4 + i * line_h, width - 16, line_h),
                             Qt.AlignVCenter | Qt.AlignLeft, line)

    def paint(view: Any, painter: QPainter) -> None:
        paint_sweep(view, painter)
        if not state["shown"]:
            return
        trail = ghosts(view)
        if not trail:
            return
        hover = state["hover"]
        hovered = hover[1] if hover is not None and hover[0] is view else None
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, True)
        count = len(trail)
        for ghost in reversed(trail):  # oldest first: the newest draws on top
            age = ghost["index"] / max(1, count - 1) if count > 1 else 0.0
            opacity = 0.45 - 0.33 * age
            if ghost["index"] == hovered:
                opacity = 0.75
            paint_ghost(view, painter, ghost, opacity, ghost["index"] == hovered)
        # The path in time order: oldest → … → newest → where the item is now.
        item = trail[0]["item"]
        now = view.viewportTransform().map(item.sceneTransform().map(item.content_rect().center()))
        path = QPainterPath(trail[-1]["center"])
        for ghost in reversed(trail[:-1]):
            path.lineTo(ghost["center"])
        path.lineTo(now)
        pen = QPen(QColor(255, 255, 255, 170), 1.5, Qt.DotLine)
        pen.setCosmetic(True)
        painter.setPen(pen)
        painter.setBrush(Qt.NoBrush)
        painter.drawPath(path)
        painter.setPen(Qt.NoPen)
        painter.setBrush(theme.ACCENT)
        painter.drawEllipse(now, 4.0, 4.0)
        for ghost in reversed(trail):
            paint_badge(painter, ghost["badge"], ghost["index"] + 1, ghost["index"] == hovered)
        if hovered is not None and hovered < count:
            paint_label(view, painter, trail[hovered])
        painter.restore()

    # ---- The restore sweep: a ghost gliding from where the item was to where it lands ------

    sweep_timer = QTimer()
    sweep_timer.setInterval(16)
    clock = QElapsedTimer()

    def tick() -> None:
        if clock.elapsed() >= SWEEP_MS:
            sweep_timer.stop()
            state["sweep"] = None
        update_views()

    sweep_timer.timeout.connect(tick)
    ui.track(sweep_timer.stop)

    def start_sweep(name: str, item: Any, before: QTransform, after: QTransform) -> None:
        state["sweep"] = {"name": name, "item": item, "from": before, "to": after}
        clock.start()
        sweep_timer.start()

    def paint_sweep(view: Any, painter: QPainter) -> None:
        sweep = state["sweep"]
        if sweep is None or canvas.item(sweep["name"]) is not sweep["item"]:
            return
        t = min(1.0, clock.elapsed() / SWEEP_MS)
        ease = 1.0 - (1.0 - t) ** 3
        a, b = sweep["from"], sweep["to"]
        mix = QTransform(*(x + (y - x) * ease for x, y in zip(
            (a.m11(), a.m12(), a.m21(), a.m22(), a.dx(), a.dy()),
            (b.m11(), b.m12(), b.m21(), b.m22(), b.dx(), b.dy()))))
        item = sweep["item"]
        image = thumb(sweep["name"], item)
        painter.save()
        painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
        painter.setTransform(mix * view.viewportTransform(), False)
        painter.setOpacity(0.6 * (1.0 - t))
        if image is not None:
            painter.drawImage(item.content_rect(), image)
        pen = QPen(theme.ACCENT, 2.0)
        pen.setCosmetic(True)
        painter.setPen(pen)
        painter.setBrush(Qt.NoBrush)
        painter.drawRect(item.content_rect())
        painter.restore()

    # ---- Commands ------------------------------------------------------------------------

    def restore(index: int, name: str | None = None) -> None:
        found = target() if name is None else None
        name = name or (found[0] if found else None)
        if name is None:
            return
        item = canvas.item(name)
        before = item.sceneTransform() if item is not None else None
        app.run_command("pose_history.restore", name, index)
        item = canvas.item(name)
        if item is not None and before is not None:
            canvas.flush_pending(handlers=False)
            start_sweep(name, item, before, item.sceneTransform())
        state["hover"] = None
        update_views()

    def toggle() -> bool:
        """Show or hide the selected item's pose history (Alt+Z): ghosts of where it has been."""
        if not state["shown"] and target() is None:
            ui.status("No pose history: move, rotate, scale or flip a single selected item first")
            return False
        state["shown"] = not state["shown"]
        state["hover"] = None
        forget_thumbs()
        update_views()
        if state["shown"]:
            ui.status("Pose history · click a ghost to put the item back · Alt+Z or Esc to hide")
        return state["shown"]

    def escape() -> bool:
        if not state["shown"]:
            return False
        state["shown"] = False
        state["hover"] = None
        update_views()
        return True

    # ---- Pointer -------------------------------------------------------------------------

    def hit(view: Any, pos: QPointF) -> int | None:
        trail = ghosts(view)
        if not trail:
            return None
        for ghost in trail:  # badges first: they stay reachable when ghosts overlap the item
            if math.hypot(pos.x() - ghost["badge"].x(), pos.y() - ghost["badge"].y()) <= BADGE_R + 2:
                return ghost["index"]
        item = trail[0]["item"]
        live = view.viewportTransform().map(item.sceneTransform().map(QPolygonF(item.content_rect())))
        if live.containsPoint(pos, Qt.OddEvenFill):
            return None  # the item itself keeps its clicks
        for ghost in trail:
            if ghost["polygon"].containsPoint(pos, Qt.OddEvenFill):
                return ghost["index"]
        return None

    class Clicks(InputHandler):
        def hover(self, e: PointerEvent) -> None:
            if not state["shown"]:
                return
            index = hit(e.view, e.pos)
            hover = None if index is None else (e.view, index)
            if hover != state["hover"]:
                state["hover"] = hover
                e.view.viewport().update()
            if index is not None:
                e.set_cursor(Qt.PointingHandCursor)

        def pointer(self, e: PointerEvent) -> str | None:
            if e.kind == "press":
                if not state["shown"] or e.button != Qt.LeftButton:
                    return None
                index = hit(e.view, e.pos)
                if index is None:
                    return None
                state["press"] = (e.view, index)
                return HANDLED
            if state["press"] is None:
                return None  # not our press: double-clicks and stray releases go on to the tools
            if e.kind == "release":
                press, state["press"] = state["press"], None
                if press[0] is e.view and hit(e.view, e.pos) == press[1]:
                    restore(press[1])
                return HANDLED
            return HANDLED  # moves while pressed on a ghost

        def leave(self, view: Any) -> None:
            if state["hover"] is not None and state["hover"][0] is view:
                state["hover"] = None
                view.viewport().update()

    # ---- Inspector -----------------------------------------------------------------------

    class HistorySection(w.InspectorSection):
        def __init__(self, parent: QWidget) -> None:
            super().__init__("pose_history", "Pose history", parent)
            self._name: str | None = None
            self.rows = QWidget(self.body)
            self.rows_layout = QVBoxLayout(self.rows)
            self.rows_layout.setContentsMargins(0, 0, 0, 0)
            self.rows_layout.setSpacing(2)
            self.form.addRow(self.rows)
            buttons = QWidget(self.body)
            row = QHBoxLayout(buttons)
            row.setContentsMargins(0, 0, 0, 0)
            self.show_btn = QPushButton("Show trail (Alt+Z)", buttons)
            self.show_btn.clicked.connect(lambda: app.trigger("pose_history.toggle"))
            self.clear_btn = QPushButton("Clear", buttons)
            self.clear_btn.clicked.connect(self._clear)
            row.addWidget(self.show_btn)
            row.addWidget(self.clear_btn)
            self.form.addRow(buttons)

        def _clear(self) -> None:
            if self._name and session.scene.has(self._name):
                app.run_command("pose_history.clear", self._name)

        def refresh(self, info: SelectionInfo) -> None:
            self.show_names(info.names)

        def show_names(self, names: list[str]) -> None:
            self._name = names[0]
            while self.rows_layout.count():
                child = self.rows_layout.takeAt(0).widget()
                if child is not None:
                    child.deleteLater()
            entries = history.entries(self._name)
            now = time.time()
            for index, entry in enumerate(entries[:8]):
                line = QWidget(self.rows)
                layout = QHBoxLayout(line)
                layout.setContentsMargins(0, 0, 0, 0)
                label = QLabel(f"{index + 1}. before {entry['label']} · {ago(entry['t'], now)}", line)
                label.setStyleSheet(f"color: {theme.MUTED.name()};")
                button = QPushButton("Restore", line)
                button.clicked.connect(lambda _=False, i=index, n=self._name: restore(i, n))
                layout.addWidget(label, 1)
                layout.addWidget(button)
                self.rows_layout.addWidget(line)
            if not entries:
                empty = QLabel("Nothing yet: moves, rotations, scales and flips appear here.", self.rows)
                empty.setWordWrap(True)
                empty.setStyleSheet(f"color: {theme.MUTED.name()};")
                self.rows_layout.addWidget(empty)
            elif len(entries) > 8:
                more = QLabel(f"… and {len(entries) - 8} older (show the trail to see them all)", self.rows)
                more.setStyleSheet(f"color: {theme.MUTED.name()};")
                self.rows_layout.addWidget(more)
            self.clear_btn.setEnabled(bool(entries))
            self.show_btn.setEnabled(bool(entries))

    sections: list[HistorySection] = []

    def build_section(parent: QWidget, _inspector: Any) -> HistorySection:
        section = HistorySection(parent)
        sections.append(section)
        section.destroyed.connect(lambda *_: section in sections and sections.remove(section))
        return section

    def history_changed() -> None:
        forget_thumbs()
        names = session.selection.names
        for section in list(sections):
            try:
                if section._name and names == [section._name]:
                    section.show_names([section._name])
            except RuntimeError:  # the widget is gone
                sections.remove(section)
        update_views()

    history.listeners.append(history_changed)
    ui.track(lambda: history_changed in history.listeners and history.listeners.remove(history_changed))

    # ---- Registration --------------------------------------------------------------------

    ui.command("toggle", toggle, undoable=False)
    ui.action("pose_history.toggle", "pose_history.toggle", "Pose History", icon="history",
              keywords="time machine ghost trail onion skin previous position transform restore undo",
              category="View", checked=lambda: state["shown"])
    ui.bind("Alt+Z", "pose_history.toggle")
    ui.menu("canvas", "pose_history.toggle", path="View/Overlays", group="view.overlays", order=3)
    ui.input_handler(Clicks(), 630)  # above render-area buttons (625), the gizmo (600) and the tools (500)
    ui.overlay(paint, order=45)  # under the gizmo (50)
    ui.escape_handler(escape, order=10)
    ui.on("document.changed", forget_thumbs)
    ui.on("document.replaced", forget_thumbs)
    ui.contribute("inspector.sections", InspectorSection(
        key="pose_history", title="Pose history", order=97, generic=True, collapsed=True,
        applies=lambda info: info.single and session.scene.has(info.names[0]),
        build=build_section))
