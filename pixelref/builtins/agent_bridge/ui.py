"""The Agent Board bridge in the app: the listener, the badge on agent items, the context marks
(stale, changed, suggested), focus and snapshot."""

from __future__ import annotations

import os
import tempfile
import time
from pathlib import Path
from typing import Any, Callable

from PySide6.QtCore import QCoreApplication, QEvent, QObject, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPen

from pixelref.plugin_api.ui import theme

from .board import BoardError, as_list, is_session_board_path
from .context import LIST_STATES
from .listener import Listener

SNAPSHOT_MAX_SIDE = 1568  # what a model looks at without scaling it down
SNAPSHOT_MAX_AGE = 3600   # seconds: older snapshots are deleted when a new one is written
MIN_READABLE_SCALE = 0.5  # below this, board text can't be read: a snapshot is cropped instead
MAX_SNAPSHOT_SCALE = 4.0
SNAPSHOT_MARGIN = 24.0    # world units around the nodes of a snapshot
RING_GAP = 3.0            # screen pixels between an item and its context ring
CONTEXT_KEYS = {  # only when free
    "agent.context_add": "Ctrl+Alt+A",
    "agent.context_aside": "Ctrl+Alt+X",
    "agent.add_feedback": "Ctrl+Alt+F",
    "agent.context_decision": "Ctrl+Alt+D",
    "agent.context_idea": "Ctrl+Alt+J",
    "agent.resolve_feedback": "Ctrl+Alt+R",
}
BADGE_W, BADGE_H = 20.0, 14.0
MIN_ITEM_SIDE = 28.0      # items smaller than this on screen get no badge
MIN_BADGE_ITEM = 90.0     # ... and items narrower than this on screen (zoomed out) either
SIZE_BAR_H = 2.5          # the bar along a context row's foot: its share of the window
MARKS_INTERVAL_MS = 4000  # how often transcripts are read and context files checked for changes
STALE_VEIL = QColor(20, 22, 26, 150)  # over stale items: they look dimmed


class AgentBadges:
    """A small "AI" pill in the top-right corner of every item the agent made (``agent_item``),
    except the rows of the Context row's zones (the zone already says whose they are): those get a
    bar along their foot instead, as long as their share of the tokens in the window."""

    def __init__(self, ui: Any) -> None:
        self.ui = ui
        self._revision: Any = None
        self._names: list[str] = []
        self._rows: dict[str, int] = {}      # context rows: tokens in the window
        self._row_max: dict[str, int] = {}   # per zone: its biggest row

    def names(self) -> list[str]:
        scene = self.ui.session.scene
        key = (id(scene), scene.revision)
        if key != self._revision:
            self._names = [n.name for n in scene.iter_nodes() if n.attrs.get("agent_item")]
            self._rows = {}
            for node in scene.iter_nodes():
                if node.attrs.get("agent_kind") in ("read", "change", "agent") and node.parent \
                        and scene.has(node.parent) and scene.get_node(node.parent).attrs.get("agent_zone"):
                    self._rows[node.name] = int(node.attrs.get("agent_live") or 0)
            self._row_max = {}
            for name, live in self._rows.items():
                zone = scene.get_node(name).parent
                self._row_max[zone] = max(self._row_max.get(zone, 0), live)
            self._revision = key
        return self._names

    def paint(self, view: Any, painter: QPainter) -> None:
        if not view.display.show_overlays:
            return
        names = self.names()
        if not names:
            return
        viewport = QRectF(view.viewport().rect())
        canvas = self.ui.canvas
        fill = QColor(theme.ACCENT)
        fill.setAlpha(225)
        font = QFont(painter.font())
        font.setPixelSize(9)
        font.setBold(True)
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setFont(font)
        scene = self.ui.session.scene
        bar = QColor(theme.ACCENT)
        bar.setAlpha(200)
        for name in names:
            item = canvas.item(name)
            if item is None or not item.isVisible():
                continue
            try:
                rect = view.mapFromScene(item.sceneBoundingRect()).boundingRect().toRectF()
            except RuntimeError:  # replaced by a refresh
                continue
            if not rect.intersects(viewport):
                continue
            if name in self._rows:
                zone = scene.get_node(name).parent if scene.has(name) else None
                biggest = self._row_max.get(zone, 0)
                live = self._rows[name]
                if biggest and live and rect.width() >= MIN_ITEM_SIDE:
                    length = max(2.0, (rect.width() - 4.0) * live / biggest)
                    painter.setPen(Qt.NoPen)
                    painter.setBrush(bar)
                    painter.drawRoundedRect(QRectF(rect.left() + 2.0, rect.bottom() - SIZE_BAR_H - 1.0,
                                                   length, SIZE_BAR_H), 1.0, 1.0)
                continue
            if rect.width() < MIN_BADGE_ITEM or rect.height() < MIN_ITEM_SIDE:
                continue
            badge = QRectF(rect.right() - BADGE_W - 4.0, rect.top() + 4.0, BADGE_W, BADGE_H)
            painter.setPen(QColor(0, 0, 0, 110))
            painter.setBrush(fill)
            painter.drawRoundedRect(badge, 4.0, 4.0)
            painter.setPen(QColor(255, 255, 255))
            painter.drawText(badge, Qt.AlignCenter, "AI")
        painter.restore()


class ContextRings:
    """A thin ring around items in the agent's context outside the zones: the accent colour for
    "added", a grey dashed ring for "set aside" (items inside a zone show by where they are)."""

    def __init__(self, ui: Any, bridge: Any) -> None:
        self.ui = ui
        self.bridge = bridge
        self._revision: Any = None
        self._items: list[tuple[str, str]] = []

    def items(self) -> list[tuple[str, str]]:
        scene = self.ui.session.scene
        key = (id(scene), scene.revision)
        if key != self._revision:
            context = self.bridge.context
            self._items = [(n.name, n.attrs["agent_context"]) for n in scene.iter_nodes()
                           if n.attrs.get("agent_context", "none") in ("added", "aside", "decision", "idea")
                           and not context.zone_of(n.name) and not context.is_structural(n.name)]
            self._revision = key
        return self._items

    def paint(self, view: Any, painter: QPainter) -> None:
        if not view.display.show_overlays:
            return
        items = self.items()
        if not items:
            return
        viewport = QRectF(view.viewport().rect())
        canvas = self.ui.canvas
        pens = {
            "added": QPen(QColor(theme.ACCENT), 1.6),
            "decision": QPen(QColor(148, 122, 224), 1.6),
            "idea": QPen(QColor(212, 180, 88), 1.6),
            "aside": QPen(QColor(150, 150, 156), 1.4, Qt.DashLine),
        }
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setBrush(Qt.NoBrush)
        for name, state in items:
            item = canvas.item(name)
            if item is None or not item.isVisible():
                continue
            try:
                rect = view.mapFromScene(item.sceneBoundingRect()).boundingRect().toRectF()
            except RuntimeError:
                continue
            ring = rect.adjusted(-RING_GAP, -RING_GAP, RING_GAP, RING_GAP)
            if not ring.intersects(viewport):
                continue
            painter.setPen(pens.get(state, pens["aside"]))
            painter.drawRoundedRect(ring, 4.0, 4.0)
        painter.restore()


class ContextMarks:
    """What the agent's context says about an item, drawn over it: stale items are dimmed, files
    changed since the agent read them get a "changed" label, and the agent's suggestions a dashed
    ring with "suggested" or "suggest set aside"."""

    def __init__(self, ui: Any) -> None:
        self.ui = ui
        self._revision: Any = None
        self._items: list[tuple[str, bool, bool, str]] = []

    def items(self) -> list[tuple[str, bool, bool, str, str]]:
        """(name, stale, changed, suggestion label, feedback state) of every marked item."""
        scene = self.ui.session.scene
        key = (id(scene), scene.revision)
        if key != self._revision:
            found = []
            for node in scene.iter_nodes():
                attrs = node.attrs
                suggestion = ("suggest set aside" if attrs.get("agent_suggest_aside") else
                              "suggested" if attrs.get("agent_suggest_add") or attrs.get("agent_context") == "suggested"
                              else "")
                stale, changed = bool(attrs.get("agent_stale")), bool(attrs.get("agent_changed"))
                feedback = str(attrs.get("agent_feedback") or "none")
                if feedback == "none":
                    feedback = ""
                if stale or changed or suggestion or feedback:
                    found.append((node.name, stale, changed, suggestion, feedback))
            self._items = found
            self._revision = key
        return self._items

    def paint(self, view: Any, painter: QPainter) -> None:
        if not view.display.show_overlays:
            return
        items = self.items()
        if not items:
            return
        viewport = QRectF(view.viewport().rect())
        canvas = self.ui.canvas
        font = QFont(painter.font())
        font.setPixelSize(9)
        font.setBold(True)
        ring = QPen(QColor(theme.ACCENT), 1.4, Qt.DashLine)
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setFont(font)
        metrics = painter.fontMetrics()
        for name, stale, changed, suggestion, feedback in items:
            item = canvas.item(name)
            if item is None or not item.isVisible():
                continue
            try:
                rect = view.mapFromScene(item.sceneBoundingRect()).boundingRect().toRectF()
            except RuntimeError:
                continue
            if not rect.intersects(viewport):
                continue
            if stale or feedback == "resolved":
                painter.setPen(Qt.NoPen)
                painter.setBrush(STALE_VEIL)
                painter.drawRect(rect)
            if suggestion:
                painter.setPen(ring)
                painter.setBrush(Qt.NoBrush)
                painter.drawRoundedRect(rect.adjusted(-RING_GAP, -RING_GAP, RING_GAP, RING_GAP), 4.0, 4.0)
            fb_label, fb_color = {
                "pending": ("feedback", QColor(229, 192, 123, 235)),
                "sent": ("sent", QColor(145, 165, 190, 210)),
                "resolved": ("resolved", QColor(140, 145, 152, 200)),
            }.get(feedback, ("", QColor()))
            labels = [(text, color) for text, color, on in (
                ("changed", QColor(229, 192, 123, 235), changed),
                (fb_label, fb_color, bool(fb_label)),
                (suggestion, QColor(theme.ACCENT), bool(suggestion))) if on]
            x = rect.left() + 4.0
            for text, color in labels:
                if rect.width() < MIN_ITEM_SIDE:
                    break
                width = metrics.horizontalAdvance(text) + 8.0
                pill = QRectF(x, rect.top() - BADGE_H - 2.0, width, BADGE_H)
                painter.setPen(QColor(0, 0, 0, 110))
                painter.setBrush(color)
                painter.drawRoundedRect(pill, 4.0, 4.0)
                painter.setPen(QColor(20, 22, 26))
                painter.drawText(pill, Qt.AlignCenter, text)
                x += width + 4.0
        painter.restore()


def clean_snapshots(max_age: float | None = SNAPSHOT_MAX_AGE) -> int:
    """Delete board snapshots older than ``max_age`` seconds (all of them for None)."""
    folder = Path(tempfile.gettempdir()) / f"pixelref-agent-{os.getuid() if hasattr(os, 'getuid') else 'user'}"
    if not folder.is_dir():
        return 0
    cutoff = time.time() - max_age if max_age is not None else None
    removed = 0
    for path in folder.glob("snapshot-*.png"):
        try:
            if cutoff is None or path.stat().st_mtime < cutoff:
                path.unlink()
                removed += 1
        except OSError:
            pass
    return removed


def snapshot_folder() -> Path:
    folder = Path(tempfile.gettempdir()) / f"pixelref-agent-{os.getuid() if hasattr(os, 'getuid') else 'user'}"
    folder.mkdir(mode=0o700, exist_ok=True)
    return folder


def activate_agent_bridge_ui(ui: Any) -> None:
    bridge = ui.service("agent_bridge")
    session = ui.session

    # ---- Ops that need the window ----------------------------------------------------------------

    def items_of(refs: Any) -> tuple[list[str], list[Any]]:
        names = [bridge.board.resolve(r) for r in as_list(refs)]
        items = [i for i in (ui.canvas.item(n) for n in names) if i is not None]
        return names, items

    def focus(args: dict[str, Any]) -> dict[str, Any]:
        names, _items = items_of(args.get("nodes"))
        if not names:
            raise BoardError("Give the nodes to frame")
        if not session.commands.exists("frame"):
            raise BoardError("Framing isn't available (the Navigation plugin is switched off)")
        framed = bool(session.run("frame", names))
        return {"framed": names if framed else []}

    def render_region(rect: list[float], scale: float) -> QImage:
        """Everything on the board inside the world rectangle ``rect``, at ``scale`` pixels per unit."""
        canvas = ui.canvas
        canvas.flush_pending(handlers=False)
        image = QImage(max(1, round(rect[2] * scale)), max(1, round(rect[3] * scale)),
                       QImage.Format_ARGB32_Premultiplied)
        image.fill(QColor(*ui.app.background_spec().color))
        with canvas.isolated_render(None, final=False):
            painter = QPainter(image)
            painter.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform | QPainter.TextAntialiasing)
            canvas.scene.render(painter, QRectF(0, 0, image.width(), image.height()), QRectF(*rect))
            painter.end()
        return canvas.tag_output(image)

    def region_snapshot(args: dict[str, Any]) -> tuple[QImage, dict[str, Any]]:
        from .layout import number, rounded

        region = args.get("region")
        if region is not None:
            if not isinstance(region, (list, tuple)) or len(region) != 4:
                raise BoardError("region is [x, y, width, height] in world units (as board_list reports)")
            rect = [number(v, None, "region") for v in region]
            if rect[2] <= 0 or rect[3] <= 0:
                raise BoardError("region needs a width and a height")
        else:
            names, _items = items_of(args.get("nodes"))
            if not names:
                raise BoardError("Those nodes have nothing to show")
            bridge.board.sync()
            box = bridge.layout.union(names)
            rect = [box[0] - SNAPSHOT_MARGIN, box[1] - SNAPSHOT_MARGIN,
                    box[2] + 2 * SNAPSHOT_MARGIN, box[3] + 2 * SNAPSHOT_MARGIN]
        wanted = args.get("scale")
        scale = min(MAX_SNAPSHOT_SCALE, max(0.05, number(wanted, 1.0, "scale")))
        fit = SNAPSHOT_MAX_SIDE / max(rect[2], rect[3])
        info: dict[str, Any] = {"region": rounded(rect)}
        if scale > fit:
            if wanted is None and fit >= MIN_READABLE_SCALE:
                scale = fit  # all of it fits, readable
            else:  # all of it, the text would be unreadable (or the scale was asked for): crop
                if wanted is None:
                    scale = MIN_READABLE_SCALE
                side = SNAPSHOT_MAX_SIDE / scale
                full = list(rect)
                rect = [rect[0], rect[1], min(rect[2], side), min(rect[3], side)]
                info = {"region": rounded(rect), "cropped_from": rounded(full),
                        "note": ("Only the top-left part is shown, so the text stays readable. Ask for the rest "
                                 "with region (world units), or a smaller scale to see all of it as a thumbnail.")}
        info["scale"] = round(scale, 3)
        return render_region(rect, scale), info

    def snapshot(args: dict[str, Any]) -> dict[str, Any]:
        info: dict[str, Any] = {}
        if args.get("nodes") or args.get("region") is not None:
            image, info = region_snapshot(args)
        else:
            view = ui.app.active_view()
            if view is None:
                raise BoardError("No canvas view")
            image = view.render_frame(overlays=True)
            longest = max(image.width(), image.height())
            if longest > SNAPSHOT_MAX_SIDE:
                image = image.scaled(round(image.width() * SNAPSHOT_MAX_SIDE / longest),
                                     round(image.height() * SNAPSHOT_MAX_SIDE / longest),
                                     Qt.KeepAspectRatio, Qt.SmoothTransformation)
        clean_snapshots()
        path = snapshot_folder() / f"snapshot-{time.strftime('%Y%m%d-%H%M%S')}-{time.monotonic_ns() % 100000}.png"
        if not image.save(str(path), "PNG"):
            raise BoardError(f"The snapshot couldn't be saved to {path.as_posix()}")
        return {"path": path.as_posix(), "width": image.width(), "height": image.height(), **info}

    bridge.ui_ops["board.focus"] = focus
    bridge.ui_ops["board.snapshot"] = snapshot
    bridge.sync_geometry = lambda: ui.canvas.flush_pending(handlers=False)

    def report_error(message: str) -> None:
        """A failed save or a board that couldn't be made: say so on the canvas, where the user is
        looking, instead of leaving an empty board. A notice stays until dismissed; when another
        notice is up (the recovery question, or this same one), a toast is shown instead."""
        ui.log.warning("Agent Board: %s", message)
        ui.status(f"Agent Board: {message}")
        view = ui.app.active_view()
        if view is not None and view.notice_text() is None:
            ui.notice(f"Agent Board: {message}", [("OK", None)])
        elif view is not None and view.notice_text() != f"Agent Board: {message}":
            ui.app.report_error("Agent Board", message)

    bridge.report_error = report_error
    ui.contribute("file.unlisted", is_session_board_path)

    def forget_ui() -> None:
        for key in ("board.focus", "board.snapshot"):
            bridge.ui_ops.pop(key, None)
        bridge.sync_geometry = None
        bridge.report_error = None

    ui.track(forget_ui)

    # ---- The listener ----------------------------------------------------------------------------

    listener = Listener(bridge.handle)
    if not ui.app.interactive:
        pass  # the docs and render commands: agents talk to the user's window, never to these
    elif listener.start():
        bridge.listener = listener
    else:
        ui.log.warning("The Agent Board bridge isn't listening")

    def close() -> None:
        if getattr(bridge, "listener", None) is listener:
            bridge.listener = None
        listener.close()

    ui.track(close)
    app = QCoreApplication.instance()
    if app is not None:
        app.aboutToQuit.connect(close)
        ui.track(lambda: _disconnect(app.aboutToQuit, close))

    # ---- Badges ----------------------------------------------------------------------------------

    badges = AgentBadges(ui)
    ui.overlay(badges.paint, order=96)
    rings = ContextRings(ui, bridge)
    ui.overlay(rings.paint, order=95.5)
    marks = ContextMarks(ui)
    ui.overlay(marks.paint, order=95.7)

    def check_files() -> None:
        try:
            bridge.sync_ledgers()
            bridge.refresh_marks()
        except Exception:  # noqa: BLE001  (a hint only; never break the app)
            ui.log.exception("checking the agent's context files failed")

    timer = QTimer()
    timer.setInterval(MARKS_INTERVAL_MS)
    timer.timeout.connect(check_files)
    timer.start()
    ui.track(timer.stop)
    ui.track(lambda: clean_snapshots(None))

    # ---- Context actions -------------------------------------------------------------------------

    def selected_can(state: str) -> bool:
        names = [n for n in session.selection.names if session.scene.has(n)]
        context = bridge.context
        return any(not context.is_structural(n) and session.scene.get_node(n).attrs.get("agent_context", "none")
                   != state for n in names)

    for order, (key, command, text, state, keywords) in enumerate((
            ("agent.context_add", "agent_bridge.context_add", "Add to Agent Context", "added",
             "claude ai agent context include give relevant"),
            ("agent.context_decision", "agent_bridge.context_decision", "Mark as Decision", "decision",
             "claude ai agent decision settled rationale"),
            ("agent.context_idea", "agent_bridge.context_idea", "Park as Idea", "idea",
             "claude ai agent idea parking lot memory"),
            ("agent.context_aside", "agent_bridge.context_aside", "Set Aside from Agent Context", "aside",
             "claude ai agent context exclude irrelevant ignore"),
            ("agent.context_remove", "agent_bridge.context_remove", "Remove from Agent Context", "none",
             "claude ai agent context clear forget"))):
        ui.action(key, command, text, category="Agent", keywords=keywords,
                  enabled=lambda state=state: selected_can(state))
        ui.menu("canvas", key, path="Agent", group="agent.context", order=order,
                when=lambda state=state: selected_can(state))

    def can_add_feedback() -> bool:
        names = [n for n in session.selection.names if session.scene.has(n) and not bridge.context.is_structural(n)]
        return len(names) == 1

    def can_resolve_feedback() -> bool:
        return any(session.scene.has(n) and session.scene.get_node(n).attrs.get("agent_feedback") in ("pending", "sent")
                   for n in session.selection.names)

    def has_ideas() -> bool:
        return is_agent_board() and any(
            n.attrs.get("agent_context") == "idea" and not bridge.context.is_structural(n.name)
            for n in session.scene.iter_nodes())

    ui.action("agent.add_feedback", "agent_bridge.add_feedback", "Add Feedback Note",
              category="Agent", keywords="claude ai agent feedback note comment review anchor",
              enabled=can_add_feedback)
    ui.menu("canvas", "agent.add_feedback", path="Agent", group="agent.feedback", order=0, when=can_add_feedback)
    ui.action("agent.resolve_feedback", "agent_bridge.resolve_feedback", "Resolve Feedback",
              category="Agent", keywords="claude ai agent feedback resolve done dismiss",
              enabled=can_resolve_feedback)
    ui.menu("canvas", "agent.resolve_feedback", path="Agent", group="agent.feedback", order=1,
            when=can_resolve_feedback)
    ui.action("agent.clear_ideas", "agent_bridge.clear_ideas", "Clear Old Ideas",
              category="Agent", keywords="claude ai agent ideas clear prune memory",
              enabled=has_ideas)
    ui.menu("canvas", "agent.clear_ideas", path="Agent", group="agent.feedback", order=2, when=has_ideas)
    def selected_suggestions() -> bool:
        names = [n for n in session.selection.names if session.scene.has(n)]
        return any(bridge.context.is_suggestion(n) for n in names)

    for order, (key, command, text, keywords) in enumerate((
            ("agent.suggestion_accept", "agent_bridge.suggestion_accept", "Accept Agent Suggestion",
             "claude ai agent context suggestion yes take"),
            ("agent.suggestion_dismiss", "agent_bridge.suggestion_dismiss", "Dismiss Agent Suggestion",
             "claude ai agent context suggestion no reject"))):
        ui.action(key, command, text, category="Agent", keywords=keywords, enabled=selected_suggestions)
        ui.menu("canvas", key, path="Agent", group="agent.suggestions", order=order, when=selected_suggestions)
    def selected_cards(check: Callable[[str], bool]) -> bool:
        return any(session.scene.has(n) and check(n) for n in session.selection.names)

    activity = bridge.activity
    card_actions = (
        ("agent.context_expand", "agent_bridge.context_expand", "Expand into Card",
         "claude ai agent context open show full lines diff", activity.can_expand),
        ("agent.context_reread", "agent_bridge.context_reread", "Ask Agent to Read Again",
         "claude ai agent context refresh reread stale", lambda n: activity.file_of_card(n) is not None),
        ("agent.context_related", "agent_bridge.context_related", "Select Cards from the Same File",
         "claude ai agent context related same file find", lambda n: activity.file_of_card(n) is not None),
    )
    def list_zone(name: str) -> str | None:
        context = bridge.context
        zone = name if context.zone_state(name) else context.zone_of(name)
        return zone if zone and context.zone_state(zone) in LIST_STATES else None

    def can_rows(name: str, expanded: bool) -> bool:
        zone = list_zone(name)
        return zone is not None and bool(session.scene.get_node(zone).attrs.get("agent_expanded")) != expanded \
            and (expanded is False or any(not session.scene.get_node(c).attrs.get("visibility", 1)
                                          for c in session.scene.children_of(zone)))

    card_actions += (
        ("agent.context_rows_all", "agent_bridge.context_rows", "Show All Rows",
         "claude ai agent context more list expand rows", lambda n: can_rows(n, True)),
        ("agent.context_rows_fewer", "agent_bridge.context_rows", "Show Fewer Rows",
         "claude ai agent context less list collapse rows", lambda n: can_rows(n, False)),
    )
    for order, (key, command, text, keywords, check) in enumerate(card_actions):
        extra = {"kwargs": {"expanded": key.endswith("_all")}} if key.startswith("agent.context_rows") else {}
        ui.action(key, command, text, category="Agent", keywords=keywords,
                  enabled=lambda check=check: selected_cards(check), **extra)
        ui.menu("canvas", key, path="Agent", group="agent.cards", order=order,
                when=lambda check=check: selected_cards(check))

    def is_agent_board() -> bool:
        meta = session.scene.get_plugin_data("agent_bridge", {}) or {}
        return bool(meta.get("session_id") or meta.get("project_dir"))

    def prompt_save_to_project() -> None:
        from PySide6.QtWidgets import QFileDialog
        from .board import safe_session_stem

        meta = dict(session.scene.get_plugin_data("agent_bridge", {}) or {})
        sid = str(meta.get("session_id") or bridge.current or "")
        record = bridge.sessions.get(sid) or {}
        project = str(meta.get("project_dir") or record.get("project_dir") or "")
        if not project:
            return
        stem = safe_session_stem(str(record.get("name") or sid or "session"))
        suggested = str(Path(project) / f"{stem}.pxref")
        chosen, _ = QFileDialog.getSaveFileName(
            ui.app.main_window(), "Save Session Board to Project", suggested, "pixelRef Boards (*.pxref)")
        if chosen:
            session.run("agent_bridge.save_to_project", chosen)

    ui.action("agent.save_to_project", prompt_save_to_project, "Save Session Board to Project…",
              category="Agent", keywords="claude ai agent board save project git export promote",
              enabled=is_agent_board)
    ui.action("agent.add_to_library", "agent_bridge.add_to_library", "Add Session Board to Library",
              category="Agent", keywords="claude ai agent board library keep promote",
              enabled=lambda: is_agent_board() and bridge.board.library() is not None)
    ui.menu("canvas", "agent.save_to_project", path="Agent", group="agent.promote", order=0, when=is_agent_board)
    ui.menu("canvas", "agent.add_to_library", path="Agent", group="agent.promote", order=1,
            when=lambda: is_agent_board() and bridge.board.library() is not None)

    def can_revert(name: str) -> bool:
        return bool(session.scene.has(name) and session.scene.get_node(name).attrs.get("agent_kind") == "change")

    def ask_agent_to_revert() -> bool:
        panel_svc = ui.service("agent_panel")
        if panel_svc is None or not getattr(panel_svc.controller, "running", False):
            return False
        targets = [n for n in session.selection.names if can_revert(n)]
        if not targets:
            return False
        node = session.scene.get_node(targets[0])
        src = str(node.attrs.get("agent_source") or targets[0])
        prompt = f"Please revert the latest change to {src} shown in my selected Agent changed card."
        panel_svc.controller.write(prompt.encode("utf-8"))
        QTimer.singleShot(200, lambda: panel_svc.controller.write(b"\r") if panel_svc.controller.running else None)
        return True

    ui.action("agent.revert_change", ask_agent_to_revert, "Ask Agent to Revert",
              category="Agent", keywords="claude ai agent revert undo diff change",
              enabled=lambda: selected_cards(can_revert))
    ui.menu("canvas", "agent.revert_change", path="Agent", group="agent.cards", order=len(card_actions),
            when=lambda: selected_cards(can_revert))

    class _ExpandOnDoubleClick(QObject):
        def eventFilter(self, _obj: Any, event: Any) -> bool:  # noqa: N802
            if event.type() == QEvent.MouseButtonDblClick and event.button() == Qt.LeftButton:
                names = [n for n in session.selection.names if session.scene.has(n) and activity.can_expand(n)]
                if len(names) == 1:
                    session.run("agent_bridge.context_expand", names)
                    return True
            return False

    view = ui.app.active_view() if hasattr(ui.app, "active_view") else getattr(ui.app, "view", None)
    if view is not None and hasattr(view, "viewport") and view.viewport() is not None:
        dbl = _ExpandOnDoubleClick(view)
        view.viewport().installEventFilter(dbl)

        def _remove_filter(vp: Any = view.viewport(), flt: Any = dbl) -> None:
            try:
                vp.removeEventFilter(flt)
            except RuntimeError:
                pass

        ui.track(_remove_filter)

    def frame_related(command: Any, result: Any, error: BaseException | None) -> None:
        """Selecting the cards from the same file also frames them."""
        if error is None and result and str(getattr(command, "name", "")).endswith("context_related") \
                and session.commands.exists("frame"):
            QTimer.singleShot(0, lambda: session.run("frame", list(result)))

    ui.track(session.commands.on_after(frame_related))
    for key, sequence in CONTEXT_KEYS.items():
        if not ui.app.keymap.bindings_for_sequence(sequence):
            ui.bind(sequence, key)


def _disconnect(signal: Any, slot: Any) -> None:
    try:
        signal.disconnect(slot)
    except (RuntimeError, TypeError):
        pass
