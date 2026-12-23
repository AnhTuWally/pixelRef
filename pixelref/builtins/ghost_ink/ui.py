"""The Ghost pen: a tool that draws fading strokes, their overlay, and relaying them on a shared board."""

from __future__ import annotations

import math
from typing import Any

from PySide6.QtCore import QPointF, Qt, QTimer
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen

from pixelref.plugin_api import Attr
from pixelref.plugin_api.ui import HANDLED, InputHandler, PointerEvent, Tool

SEND_MS = 30        # relay new points this often while drawing
REPAINT_MS = 40     # repaint while anything fades
HIT_PIXELS = 8.0    # right-click this close to a stroke to keep it
LOCAL = "me"        # owner of strokes drawn here when not on a shared board


def activate_ghost_ui(ui: Any) -> None:
    session = ui.session
    app = ui.app
    strokes = session.services.get("ghost_ink")
    state: dict[str, Any] = {"drawing": None, "unsent": [], "sent": set()}

    def collab() -> Any:
        service = session.services.get("collab")
        live = service.live if service is not None else None
        return live if live is not None and live.active else None

    def me() -> str:
        live = collab()
        return live.peer_id if live is not None else LOCAL

    def my_color() -> str:
        live = collab()
        if live is not None:
            return live.color
        service = session.services.get("collab")
        if service is not None:
            return service.board().color
        return "#e07a5f"

    def level_id() -> str:
        sub = session.services.get("subcanvas")
        level = getattr(sub, "level", None) if sub is not None else None
        scene = session.scene
        return scene.nodes[level].id if level and level in scene.nodes else ""

    # ---- Repainting while strokes fade --------------------------------------------------------

    repaint = QTimer()
    repaint.setInterval(REPAINT_MS)

    def tick() -> None:
        flush()
        alive = strokes.prune()
        app.update_views()
        if not alive and state["drawing"] is None:
            repaint.stop()

    repaint.timeout.connect(tick)
    ui.track(repaint.stop)

    def wake() -> None:
        if not repaint.isActive():
            repaint.start()

    # ---- Relaying ---------------------------------------------------------------------------------

    def send(kind: str, data: dict[str, Any]) -> None:
        live = collab()
        if live is not None:
            live.relay("ghost", dict(data, kind=kind))

    def flush() -> None:
        key = state["drawing"]
        if key is not None and state["unsent"]:
            send("points", {"key": key, "points": state["unsent"]})
            state["unsent"] = []

    def received(channel: str, peer_id: str, data: dict[str, Any]) -> None:
        if channel != "ghost":
            return
        kind = data.get("kind")
        key = f"{peer_id}/{data.get('key', '')}"
        if kind == "begin":
            peer = collab().peers.get(peer_id, {}) if collab() is not None else {}
            strokes.begin(peer_id, str(peer.get("color") or "#3d9be9"), float(data.get("width", 3)),
                          str(data.get("level", "")), list(data.get("point") or [0, 0]), key=key)
        elif kind == "points":
            strokes.extend(key, [list(p) for p in data.get("points") or []])
        elif kind == "end":
            strokes.end(key)
        elif kind == "clear":
            strokes.clear(peer_id)
        elif kind == "drop":  # someone kept a stroke as a real one: its ghost goes
            owner, original = str(data.get("owner", "")), str(data.get("key", ""))
            strokes.take(original if owner == me() else f"{owner}/{original}")
        wake()

    def attach(live: Any) -> None:
        live.relayed.connect(received)
        live.changed.connect(forget_departed)

    def forget_departed() -> None:
        live = collab()
        owners = {s["owner"] for s in strokes.strokes.values()}
        for owner in owners:
            if owner != LOCAL and (live is None or owner not in live.peers):
                strokes.clear(owner)
        app.update_views()

    service = session.services.get("collab")
    if service is not None:
        service.listeners.append(attach)
        if service.live is not None:
            attach(service.live)

    # ---- Drawing ---------------------------------------------------------------------------------

    def paint(view: Any, painter: QPainter) -> None:
        if not strokes.strokes:
            return
        level = level_id()
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, True)
        transform = view.viewportTransform()
        scale = math.hypot(transform.m11(), transform.m12())
        for key, stroke in list(strokes.strokes.items()):
            if stroke["level"] != level or not stroke["points"]:
                continue
            opacity = strokes.opacity(key)
            if opacity <= 0:
                continue
            path = QPainterPath(view.to_viewport(QPointF(*stroke["points"][0])))
            for point in stroke["points"][1:]:
                path.lineTo(view.to_viewport(QPointF(*point)))
            color = QColor(stroke["color"])
            width = max(1.5, stroke["width"] * scale)
            glow = QColor(color)
            glow.setAlphaF(0.22 * opacity)
            painter.setPen(QPen(glow, width + 8, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            painter.drawPath(path)
            line = QColor(color)
            line.setAlphaF(0.8 * opacity)
            painter.setPen(QPen(line, width, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            painter.drawPath(path)
        painter.restore()

    ui.overlay(paint, order=58)  # under people's cursors (60)

    class GhostPen(Tool):
        id = "ghost_pen"
        title = "Ghost pen"
        action_text = "Ghost Pen (Fading Suggestion)"
        icon = "ghost"
        tooltip = "Ghost pen (Alt+G) · draw a suggestion that fades away · right-click a stroke to keep it"
        keywords = "ghost ink suggest point fade laser pointer sketch collaborate"
        shortcuts = ("Alt+G",)
        order = 31.0
        cursor = Qt.CrossCursor
        option_specs = (
            Attr("thickness", "float", 4.0, minimum=1.0, maximum=60.0, step=0.5, precision=1, unit="px",
                 label="Width", doc="On screen, whatever the zoom"),
        )
        hint = "Drag to draw a fading suggestion · right-click one to keep it · Esc clears yours"

        def __init__(self, ui_: Any) -> None:
            super().__init__(ui_)
            self.last: Any = None

        @property
        def busy(self) -> bool:
            return state["drawing"] is not None

        def banner(self, view: Any) -> str | None:
            return "👻  Ghost pen · strokes fade after a few seconds   —   right-click to keep · Esc clears"

        def cancel(self) -> bool:
            if state["drawing"] is not None:
                finish()
                return True
            if clear_mine():
                return True
            return False

        def pointer(self, e: PointerEvent) -> str | None:
            if e.kind == "press" and e.button == Qt.RightButton:
                return HANDLED if keep_at(e) else None
            if e.kind == "press" and e.button == Qt.LeftButton:
                zoom = max(e.view.zoom_level(), 1e-6)
                width = float(self.options.get("thickness")) / zoom
                point = [round(e.scene_pos.x(), 2), round(e.scene_pos.y(), 2)]
                level = level_id()
                key = strokes.begin(me(), my_color(), width, level, point)
                state["drawing"], state["unsent"] = key, []
                self.last = e.pos
                send("begin", {"key": key, "width": width, "level": level, "point": point})
                wake()
                return HANDLED
            if state["drawing"] is None:
                return None
            if e.kind == "move":
                if math.hypot(e.pos.x() - self.last.x(), e.pos.y() - self.last.y()) >= 1.5:
                    point = [round(e.scene_pos.x(), 2), round(e.scene_pos.y(), 2)]
                    strokes.extend(state["drawing"], [point])
                    state["unsent"].append(point)
                    self.last = e.pos
                return HANDLED
            if e.kind == "release":
                finish()
                return HANDLED
            return HANDLED

    def finish() -> None:
        key = state["drawing"]
        if key is None:
            return
        flush()
        strokes.end(key)
        send("end", {"key": key})
        state["drawing"] = None
        wake()

    def clear_mine() -> bool:
        if not strokes.clear(me()):
            return False
        send("clear", {})
        app.update_views()
        return True

    def keep_at(e: PointerEvent) -> bool:
        """Right-click on a ghost stroke (anyone's): make it a real pen stroke."""
        level = level_id()
        best, best_distance = None, HIT_PIXELS
        for key, stroke in strokes.strokes.items():
            if stroke["level"] != level:
                continue
            for point in stroke["points"]:
                where = e.view.to_viewport(QPointF(*point))
                distance = math.hypot(where.x() - e.pos.x(), where.y() - e.pos.y())
                if distance < best_distance:
                    best, best_distance = key, distance
        if best is None:
            return False
        stroke = strokes.take(best)
        owner = stroke["owner"]
        original = best.split("/", 1)[1] if owner not in (me(), LOCAL) else best
        send("drop", {"owner": owner if owner != LOCAL else me(), "key": original})
        color = QColor(stroke["color"])
        points = stroke["points"] if len(stroke["points"]) > 1 else stroke["points"] * 2
        app.run_command("pen.add_stroke", points, None, [color.red(), color.green(), color.blue()],
                        stroke["width"], 0.5)
        ui.status("Kept the ghost stroke as a pen stroke")
        app.update_views()
        return True

    tool = GhostPen(ui)
    ui.register_tool(tool)

    class Keeper(InputHandler):
        """Right-click keeps a stroke whichever tool is active."""

        def pointer(self, e: PointerEvent) -> str | None:
            if e.kind == "press" and e.button == Qt.RightButton and strokes.strokes and keep_at(e):
                return HANDLED
            return None

    ui.input_handler(Keeper(), 910)  # above navigation (900), which turns a right-click into the menu
    ui.command("clear_mine", clear_mine, undoable=False)
