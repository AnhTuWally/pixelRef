"""Who is where on a shared board: everyone's cursor, selection and drags in progress.

Each app samples its own pointer (in board coordinates), selection and sub-canvas level about
15 times a second and relays them when they change (``presence`` channel; never stored). Others
draw them in that person's colour, only when they look at the same level: a named cursor, an
outline round what they have selected, and a dashed outline where the items they are dragging
are right now (the real move arrives when they let go). Items someone holds get their name tag.
"""

from __future__ import annotations

import time
from typing import Any

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QCursor, QPainter, QPainterPath, QPen, QPolygonF

SEND_MS = 66        # ~15 updates a second, only when something changed
FORGET_SECONDS = 12.0  # a cursor that hasn't moved for this long fades away
FADE_SECONDS = 2.0


class Presence:
    def __init__(self, ui: Any, service: Any) -> None:
        self.ui = ui
        self.app = ui.app
        self.session = ui.session
        self.service = service
        self.others: dict[str, dict[str, Any]] = {}  # peer id -> last presence + "t"
        self._last_sent: dict[str, Any] | None = None
        self.timer = QTimer()
        self.timer.setInterval(SEND_MS)
        self.timer.timeout.connect(self.tick)
        ui.track(self.timer.stop)
        ui.overlay(self.paint, order=60, during_lift=True)  # above the gizmo: people's cursors are on top
        service.listeners.append(self.attach)
        if service.live is not None:
            self.attach(service.live)

    # ---- Sending ----------------------------------------------------------------------------------

    def attach(self, live: Any) -> None:
        live.relayed.connect(self.received)
        live.changed.connect(self.peers_changed)

    def peers_changed(self) -> None:
        live = self.service.live
        if live is None or not live.active:
            self.timer.stop()
            self.others.clear()
            self._last_sent = None
            self.app.update_views()
            return
        if not self.timer.isActive():
            self.timer.start()
        gone = [pid for pid in self.others if pid not in live.peers]
        for pid in gone:
            del self.others[pid]
        self.app.update_views()

    def level_id(self) -> str:
        sub = self.session.services.get("subcanvas")
        level = getattr(sub, "level", None) if sub is not None else None
        scene = self.session.scene
        return scene.nodes[level].id if level and level in scene.nodes else ""

    def sample(self) -> dict[str, Any]:
        scene = self.session.scene
        state: dict[str, Any] = {"level": self.level_id(),
                                 "sel": [scene.nodes[n].id for n in self.session.selection.names if n in scene.nodes]}
        view = self.app.active_view()
        if view is not None:
            pos = view.viewport().mapFromGlobal(QCursor.pos())
            if view.viewport().rect().contains(pos):
                point = view.to_scene(QPointF(pos))
                state["x"], state["y"] = round(point.x(), 1), round(point.y(), 1)
        canvas = self.ui.canvas
        if canvas.interacting:
            drag = {}
            for name in self.session.selection.names:
                item = canvas.item(name) if name in scene.nodes else None
                if item is not None:
                    rect = item.sceneBoundingRect()
                    drag[scene.nodes[name].id] = [round(rect.x(), 1), round(rect.y(), 1),
                                                  round(rect.width(), 1), round(rect.height(), 1)]
            if drag:
                state["drag"] = drag
        return state

    def tick(self) -> None:
        live = self.service.live
        if live is None or not live.active:
            return
        state = self.sample()
        if state != self._last_sent:
            self._last_sent = state
            live.relay("presence", state)
        if self.others:
            self.app.update_views()  # fading cursors

    # ---- Receiving --------------------------------------------------------------------------------

    def received(self, channel: str, peer_id: str, data: dict[str, Any]) -> None:
        if channel != "presence":
            return
        self.others[peer_id] = dict(data, t=time.monotonic())
        self.app.update_views()

    # ---- Drawing ----------------------------------------------------------------------------------

    def paint(self, view: Any, painter: QPainter) -> None:
        live = self.service.live
        if live is None or not live.active:
            return
        level = self.level_id()
        scene = self.session.scene
        by_id = scene.by_id
        now = time.monotonic()
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, True)
        held: dict[str, list[str]] = {}
        for node_id, holder in live.holds.items():
            if holder != live.peer_id:
                held.setdefault(holder, []).append(node_id)
        for peer_id, state in self.others.items():
            peer = live.peers.get(peer_id)
            if peer is None or state.get("level", "") != level:
                continue
            color = QColor(peer.get("color") or "#3d9be9")
            name = str(peer.get("display") or "?")
            for node_id in state.get("sel") or []:
                if node_id in (state.get("drag") or {}):
                    continue
                self._outline(view, painter, by_id.get(node_id), color, Qt.SolidLine, 0.55)
            for rect in (state.get("drag") or {}).values():
                polygon = view.mapFromScene(QRectF(*rect))
                pen = QPen(color, 1.5, Qt.DashLine)
                pen.setCosmetic(True)
                painter.setPen(pen)
                painter.setBrush(Qt.NoBrush)
                painter.drawPolygon(QPolygonF(polygon))
            for node_id in held.get(peer_id, []):
                rect = self._outline(view, painter, by_id.get(node_id), color, Qt.SolidLine, 1.0, width=2.5)
                if rect is not None:
                    self._tag(painter, rect.topLeft() + QPointF(0, -4), f"{name} is moving this", color)
            age = now - float(state.get("t", now))
            if "x" in state and age < FORGET_SECONDS + FADE_SECONDS:
                opacity = 1.0 if age < FORGET_SECONDS else max(0.0, 1 - (age - FORGET_SECONDS) / FADE_SECONDS)
                self._cursor(view, painter, QPointF(state["x"], state["y"]), name, color, opacity)
        painter.restore()

    def _outline(self, view: Any, painter: QPainter, name: str | None, color: QColor, style: Any, alpha: float,
                 width: float = 1.5) -> QRectF | None:
        if not name:
            return None
        item = self.ui.canvas.item(name)
        if item is None or not item.isVisible():
            return None
        polygon = QPolygonF(view.mapFromScene(item.sceneBoundingRect()))
        line = QColor(color)
        line.setAlphaF(alpha)
        pen = QPen(line, width, style)
        pen.setCosmetic(True)
        painter.setPen(pen)
        painter.setBrush(Qt.NoBrush)
        painter.drawPolygon(polygon)
        return polygon.boundingRect()

    @staticmethod
    def _tag(painter: QPainter, bottom_left: QPointF, text: str, color: QColor, opacity: float = 1.0) -> None:
        metrics = painter.fontMetrics()
        box = QRectF(bottom_left.x(), bottom_left.y() - metrics.height() - 4,
                     metrics.horizontalAdvance(text) + 10, metrics.height() + 4)
        painter.setOpacity(opacity)
        painter.setPen(Qt.NoPen)
        painter.setBrush(color)
        painter.drawRoundedRect(box, 4, 4)
        painter.setPen(QColor("#ffffff") if color.lightnessF() < 0.62 else QColor("#111111"))
        painter.drawText(box, Qt.AlignCenter, text)
        painter.setOpacity(1.0)

    def _cursor(self, view: Any, painter: QPainter, scene_point: QPointF, name: str, color: QColor,
                opacity: float) -> None:
        tip = view.to_viewport(scene_point)
        arrow = QPainterPath(tip)
        for dx, dy in ((0, 16), (4.5, 12), (8, 19), (10.5, 18), (7.2, 11), (12, 11)):
            arrow.lineTo(tip + QPointF(dx, dy))
        arrow.closeSubpath()
        painter.setOpacity(opacity)
        painter.setPen(QPen(QColor("#ffffff"), 1.2))
        painter.setBrush(color)
        painter.drawPath(arrow)
        painter.setOpacity(1.0)
        self._tag(painter, tip + QPointF(12, 30), name, color, opacity)
