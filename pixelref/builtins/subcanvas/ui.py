"""Qt side of sub-canvases: the card, going in and out, the breadcrumb and dropping onto a card.

**Levels.** Each view has a level: the sub-canvas it shows (None: the root board). Views whose
cameras are linked share it. An item stays visible in Qt while some view's level draws it (its
innermost sub-canvas is that level) or holds it open; each view then leaves out what its own level
doesn't draw through ``display.hidden`` (``canvas.view_hidden``). A level's card and whatever holds
it, drawn by no view, are *ghosted* (``NodeItemMixin.ghosted``): kept visible so their children
show, but neither drawn nor picked. Links keep one route per level in use (``links.contexts``).
Each view remembers its camera per level; new content goes to the active view's level.

**In and out.** Double-click a card, ``Enter`` with a card selected, or pick something inside one
(Outliner, Find): the level follows the selection. ``U``, ``Esc`` with nothing selected, or a
breadcrumb segment go back up, selecting the card you came out of.
"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QPainter, QPainterPath, QPen, QPolygonF
from PySide6.QtWidgets import QGraphicsItem, QInputDialog

from pixelref.plugin_api import CAP_BOARD
from pixelref.plugin_api.contracts import PaletteButton
from pixelref.plugin_api.ui import (HANDLED, InputHandler, KeyEvent, NodeItemMixin, PointerEvent, fold, theme,
                                   widgets)

from . import CARD_SIZE, SUBCANVAS

ROOT_TITLE = "Board"


def _color(value: Any) -> QColor:
    return widgets.color_from(value or [120, 110, 200])


# ---- The card -------------------------------------------------------------------------------------


class SubcanvasItem(NodeItemMixin, QGraphicsItem):
    """A compact card: an icon, the title and how many items the sub-canvas holds."""

    RADIUS = 10.0

    def __init__(self, node_name: str) -> None:
        super().__init__()
        self._init_node(node_name, SUBCANVAS, None)
        self._title = "Sub-canvas"
        self._color = _color(None)
        self._count = 0
        self.setFlag(QGraphicsItem.ItemIsSelectable, True)
        self.setFlag(QGraphicsItem.ItemIsMovable, True)
        self.setFlag(QGraphicsItem.ItemSendsGeometryChanges, True)

    def apply_node(self, node: dict[str, Any]) -> None:
        attrs = node.get("attrs", {})
        self._title = str(attrs.get("title") or "").strip() or node["name"]
        self._color = _color(attrs.get("color"))
        self._count = len(node.get("children", []))
        self.update()

    @property
    def stands_in_for_contents(self) -> bool:
        """Closed, links to what it holds end at the card (``links.ui.stand_in_for``)."""
        return not self.ghosted

    # ---- Geometry ---------------------------------------------------------------------------------

    def content_rect(self) -> QRectF:
        return QRectF(0.0, 0.0, *CARD_SIZE)

    def boundingRect(self) -> QRectF:
        return self.content_rect().adjusted(-2.0, -2.0, 2.0, 2.0)

    def shape(self) -> QPainterPath:
        path = QPainterPath()
        path.addRoundedRect(self.content_rect(), self.RADIUS, self.RADIUS)
        return path

    def itemChange(self, change, value):  # noqa: ANN001
        if change == QGraphicsItem.ItemPositionHasChanged:
            self._notify_moved()
        return super().itemChange(change, value)

    # ---- Painting ---------------------------------------------------------------------------------

    def paint_content(self, painter: QPainter, option, widget=None) -> None:  # noqa: ANN001
        painter.setRenderHint(QPainter.Antialiasing, True)
        rect = self.content_rect()
        w, h = rect.width(), rect.height()
        body = QColor(32, 35, 42, 240)
        edge = QColor(self._color)
        painter.setPen(QPen(edge, 2.0))
        painter.setBrush(body)
        painter.drawRoundedRect(rect.adjusted(1.0, 1.0, -1.0, -1.0), self.RADIUS, self.RADIUS)
        # Left: a tinted tile with two stacked boards (a board within a board).
        tile = QRectF(8.0, 8.0, h - 16.0, h - 16.0)
        fill = QColor(self._color)
        fill.setAlpha(200)
        painter.setPen(Qt.NoPen)
        painter.setBrush(fill)
        painter.drawRoundedRect(tile, 7.0, 7.0)
        ink = QColor(255, 255, 255, 235) if self._color.lightnessF() < 0.72 else QColor(20, 24, 32, 235)
        s = tile.width() / 16.0
        painter.setPen(QPen(ink, 1.6))
        painter.setBrush(Qt.NoBrush)
        painter.drawRoundedRect(QRectF(tile.left() + 3 * s, tile.top() + 3 * s, 7 * s, 6 * s), 1.5, 1.5)
        painter.setBrush(ink)
        painter.drawRoundedRect(QRectF(tile.left() + 6.5 * s, tile.top() + 7.5 * s, 6.5 * s, 5.5 * s), 1.5, 1.5)
        # Middle: title and count.
        left = tile.right() + 10.0
        chevron = 22.0
        text_w = max(1.0, w - left - chevron - 6.0)
        title_font = QFont()
        title_font.setPixelSize(15)
        title_font.setBold(True)
        painter.setFont(title_font)
        painter.setPen(QColor(236, 238, 242))
        title = QFontMetricsF(title_font).elidedText(self._title, Qt.ElideRight, text_w)
        painter.drawText(QRectF(left, 10.0, text_w, h / 2.0 - 8.0), Qt.AlignLeft | Qt.AlignVCenter, title)
        small = QFont()
        small.setPixelSize(12)
        painter.setFont(small)
        painter.setPen(QColor(160, 166, 178))
        count = f"{self._count} item{'s' if self._count != 1 else ''}"
        painter.drawText(QRectF(left, h / 2.0, text_w, h / 2.0 - 10.0), Qt.AlignLeft | Qt.AlignVCenter, count)
        # Right: a chevron, "there's more inside".
        painter.setPen(QPen(QColor(edge.red(), edge.green(), edge.blue(), 220), 2.2, Qt.SolidLine, Qt.RoundCap,
                            Qt.RoundJoin))
        cx, cy = w - chevron / 2.0 - 6.0, h / 2.0
        painter.drawPolyline(QPolygonF([QPointF(cx - 3.0, cy - 6.0), QPointF(cx + 3.0, cy), QPointF(cx - 3.0, cy + 6.0)]))


class CardHandles:
    """A card is moved, not scaled or rotated: no handles, just the outline."""

    node_type = SUBCANVAS

    def build(self, gizmo: Any, view: Any, item: Any, g: dict[str, Any]) -> None:
        g["handles_vp"] = {}
        g.pop("rotate_vp", None)
        return None

    def hit(self, gizmo: Any, view: Any, g: dict[str, Any], pos: QPointF) -> str:
        return ""  # no handles

    def paint(self, gizmo: Any, view: Any, painter: QPainter, g: dict[str, Any]) -> bool:
        painter.setPen(QPen(theme.ACCENT, 1.5))
        painter.setBrush(Qt.NoBrush)
        painter.drawPolygon(QPolygonF(g["corners_vp"]))
        return True


# ---- The level --------------------------------------------------------------------------------------


class Levels:
    """Which board each view shows, and the rules that make the items follow.

    Each view has its own level (views whose cameras are linked share it). An item is kept visible
    (in Qt) while some view's level shows it or holds it; each view then leaves out, through its
    ``display.hidden``, whatever its own level doesn't draw. While every view is on the same board
    that is just the level's holders, which are ghosted anyway."""

    def __init__(self, ui: Any) -> None:
        self.ui = ui
        self.app = ui.app
        self.canvas = ui.canvas
        self.session = ui.session
        self.scene = ui.session.scene
        self.service = ui.service("subcanvas")
        self._levels: dict[str, str | None] = {}  # view name -> level (missing: the root board)
        self._paths: dict[str, list[str]] = {}  # view name -> boards down to its level (to fall back)
        self._cameras: dict[tuple[str, str], dict[str, Any]] = {}  # (view, level id) -> camera
        self._board_types: dict[str, bool] = {}
        self._boards_key: Any = None
        self._boards: dict[str, str | None] = {}
        self._holders: dict[Any, frozenset[str]] = {}
        self._in_use: list[str | None] = [None]
        self._bounds: dict[Any, QRectF] = {}
        self._bounds_key: Any = None
        self._follow_pending = False
        self._hidden_key: Any = None
        self._hidden: dict[Any, frozenset[str]] = {}

    # ---- Levels per view --------------------------------------------------------------------------

    def active_view(self) -> Any:
        return self.app.active_view()

    def level_of(self, view: Any) -> str | None:
        return self._levels.get(view.view_name) if view is not None else None

    @property
    def level(self) -> str | None:
        """The level of the active view (where commands and new content go)."""
        return self.level_of(self.active_view())

    def in_use(self) -> list[str | None]:
        """The levels some view shows, the active view's first."""
        return self._in_use

    def _update_in_use(self) -> None:
        active = self.level
        views = [v for v in self.app.views.values()]
        found = [active] + [self.level_of(v) for v in views]
        self._in_use = list(dict.fromkeys(found))

    # ---- Fast lookups (rules run for every item on every refresh) --------------------------------

    def _is_board_type(self, node_type: str) -> bool:
        known = self._board_types.get(node_type)
        if known is None:
            known = self._board_types[node_type] = self.session.types.has_capability(node_type, CAP_BOARD)
        return known

    def _check_cache(self) -> None:
        key = (self.scene.structure_revision, id(self.canvas.nodes))
        if key != self._boards_key:
            self._boards_key = key
            self._boards = {}
            self._board_types = {}
            self._holders = {}

    def board_of(self, name: str) -> str | None:
        """The innermost sub-canvas holding ``name`` (from the canvas's snapshot of the nodes)."""
        self._check_cache()
        if name in self._boards:
            return self._boards[name]
        nodes = self.canvas.nodes
        walked = [name]  # nodes whose board is the one found (none of them a board but the first)
        current = (nodes.get(name) or {}).get("parent")
        found: str | None = None
        while current:
            node = nodes.get(current)
            if node is None:
                break
            if self._is_board_type(node["type"]):
                found = current
                break
            if current in self._boards:
                found = self._boards[current]
                break
            walked.append(current)
            current = node.get("parent")
        for each in walked:
            self._boards[each] = found
        return found

    def holders(self, level: str | None) -> frozenset[str]:
        """A level and everything holding it: kept visible for their children, but not drawn."""
        self._check_cache()
        found = self._holders.get(level)
        if found is None:
            names = set()
            current = level
            nodes = self.canvas.nodes
            while current and current not in names:
                names.add(current)
                current = (nodes.get(current) or {}).get("parent")
            found = self._holders[level] = frozenset(names)
        return found

    def drawn(self, name: str, level: str | None) -> bool:
        """Whether a view on ``level`` draws ``name``: it is on that board."""
        return self.board_of(name) == level

    def shows(self, name: str) -> bool:
        """Kept visible in Qt: some view draws it or needs it for what it draws."""
        return any(self.drawn(name, lv) or name in self.holders(lv) for lv in self._in_use)

    def ghosts(self, name: str) -> bool:
        """Held open by some view but drawn by none (the sub-canvas being worked in, what holds it)."""
        if len(self._in_use) == 1 and self._in_use[0] is None:
            return False
        return any(name in self.holders(lv) for lv in self._in_use) and \
            not any(self.drawn(name, lv) for lv in self._in_use)

    def install(self, item: Any, node: dict[str, Any]) -> None:
        """canvas.item_hooks: what no view's board shows is hidden; what holds a board is ghosted.
        Links are left alone: they follow their ends (to a card, or out of the board)."""
        if getattr(item, "shown_by_its_ends", False):
            return
        name = node["name"]
        prior = getattr(item, "visible_rule", None)
        prior_ghost = getattr(item, "ghost_rule", None)

        def visible() -> bool:
            if not self.shows(name):
                return False
            return bool(prior()) if prior is not None else True

        def ghost() -> bool:
            return self.ghosts(name) or (bool(prior_ghost()) if prior_ghost is not None else False)

        item.visible_rule = visible
        item.ghost_rule = ghost

    def view_hidden(self, view: Any) -> set[str]:
        """canvas.view_hidden: what this view's board doesn't draw, of what other views keep visible
        (worked out once per level and canvas update: views on the same board share it)."""
        level = self.level_of(view)
        if len(self._in_use) == 1:
            return set(self.holders(level))
        key = (self.canvas.epoch, tuple(self._in_use))
        if key != self._hidden_key:
            self._hidden_key = key
            self._hidden = {}
        found = self._hidden.get(level)
        if found is None:
            on_any = self.service.on_any_board
            found = self._hidden[level] = frozenset(
                name for name, item in self.canvas.items.items()
                if item.isVisible() and not self.drawn(name, level) and not on_any(name))
        return set(found)

    # ---- Changing level --------------------------------------------------------------------------

    def _id(self, level: str | None) -> str:
        if level is None or not self.scene.has(level):
            return ""
        return str(self.scene.get_node(level).id)

    def _group(self, view: Any) -> list[Any]:
        """A view and the views whose cameras are linked to it: they go in and out together."""
        return [view] + [v for v in self.app.linked_views(view) if v is not view]

    def set_level(self, view: Any, level: str | None, focus: str | None = None) -> None:
        """Show the board of ``level`` (None: the root board) in ``view`` and the views linked to it.
        ``focus``: a node the camera keeps in view when there is no camera to go back to."""
        if view is None:
            return
        if level is not None and (not self.scene.has(level) or not self.service.is_board(level)):
            level = None
        group = [v for v in self._group(view) if self.level_of(v) != level]
        if not group:
            return
        for each in group:
            self._cameras[(each.view_name, self._id(self.level_of(each)))] = each.camera()
            self._levels[each.view_name] = level
            self._paths[each.view_name] = self.service.path(level)
        self._apply()
        for each in group:
            camera = self._cameras.get((each.view_name, self._id(level)))
            if camera is not None:
                each.set_camera(**camera)
            else:
                self._show_board(each, focus)
            each.viewport().update()
        self.app.events.emit("subcanvas.level_changed", {"level": level, "views": [v.view_name for v in group]})

    def _apply(self) -> None:
        """The levels changed: items, the views' hidden sets and link routes follow."""
        self._update_in_use()
        self.service.level = self.level
        self.canvas.refresh_visibility()  # also re-routes links and updates every view's hidden set
        self.app.update_views()
        self.app.actions.refresh_states()

    def _show_board(self, view: Any, focus: str | None) -> None:
        """No camera to go back to: keep the camera if the board is in view, else bring it in."""
        if focus is not None and self.canvas.item(focus) is not None:
            rect = self.canvas.item(focus).scene_content_rect()
        else:
            rect = self.canvas.scene_bounds([i for i in self.canvas.visible_content_items()
                                             if view.display.shows(i.node_name)])
        level = self.level_of(view)
        if rect.isNull() or not rect.isValid():
            if level is not None and self.canvas.item(level) is not None:
                center = self.canvas.item(level).scene_content_rect().center()
                view.set_camera(center=[center.x(), center.y()])
            return
        visible = view.visible_scene_rect()
        if visible.contains(rect):
            return
        if rect.width() <= visible.width() * 0.9 and rect.height() <= visible.height() * 0.9:
            view.set_camera(center=[rect.center().x(), rect.center().y()])
        else:
            view.fit_rect(rect)

    def enter(self, card: str, view: Any = None) -> bool:
        if not self.scene.has(card) or self.scene.get_node(card).node_type != SUBCANVAS:
            return False
        view = view or self.active_view()
        self.session.selection.clear()
        self.set_level(view, card)
        self.ui.status(f"Inside {self.service.title(card)} · U or Esc to go back up")
        return True

    def up(self, to: str | None | object = ..., view: Any = None) -> bool:
        """Go up one level (or to the board ``to``) in a view (default: the active one), selecting the
        card the way back came out of."""
        view = view or self.active_view()
        level = self.level_of(view)
        if level is None:
            return False
        path = self.service.path(level)
        target = (path[-2] if len(path) > 1 else None) if to is ... else to
        # The card on the target board that leads to where we were.
        came_from = path[path.index(target) + 1] if target in path else path[0]
        self.set_level(view, target, focus=came_from)  # type: ignore[arg-type]
        if self.scene.has(came_from):
            self.session.run("select", [came_from])
        where = self.service.title(target) if isinstance(target, str) else ROOT_TITLE
        self.ui.status(f"Back on {where}")
        return True

    # ---- Following the document, the views and the selection ------------------------------------

    def after_command(self, _command: Any, _result: Any, _error: Any) -> None:
        if self._follow_pending:
            self.follow_selection()

    def replaced(self, event: Any) -> None:
        """Another board was opened (or a new one made): every view starts on its root board."""
        payload = getattr(event, "payload", event) or {}
        if payload.get("reason") == "undo":
            return
        self._cameras.clear()
        self._levels.clear()
        self._paths.clear()
        self._update_in_use()
        self.service.level = None

    def focus_changed(self, _event: Any = None) -> None:
        """Commands and new content follow the active view's board; links route for it first."""
        before = self._in_use
        self._update_in_use()
        self.service.level = self.level
        if len(self._in_use) > 1 and self._in_use != before:
            self.canvas.refresh_visibility()
        self.app.actions.refresh_states()

    def view_removed(self, event: Any) -> None:
        payload = getattr(event, "payload", event) or {}
        name = payload.get("name")
        if self._levels.pop(name, None) is not None:
            self._paths.pop(name, None)
            self._apply()

    def validate(self, _event: Any = None) -> None:
        """A view's level went away (deleted, expanded, undone): it falls back to the nearest board left."""
        for name, level in list(self._levels.items()):
            view = self.app.views.get(name)
            if level is None or view is None:
                continue
            if self.scene.has(level) and self.service.is_board(level):
                self._paths[name] = self.service.path(level)
                continue
            path = self._paths.get(name, [])
            fallback = next((b for b in reversed(path[:-1]) if self.scene.has(b) and self.service.is_board(b)), None)
            self.set_level(view, fallback)

    def follow_selection(self, _event: Any = None) -> None:
        """Picking something on another board (Outliner, Find, a script) takes the active view there.
        Not mid-command: what a command selects may still be moved onto the open board (paste)."""
        if self.session.commands.depth > 0:
            self._follow_pending = True
            return
        self._follow_pending = False
        names = [n for n in self.session.selection.names if self.scene.has(n) and not self.service.on_any_board(n)]
        if not names:
            return
        boards = [self.service.board_of(n) for n in names]
        view = self.active_view()
        if self.level_of(view) in boards:
            return
        self.set_level(view, boards[0])

    # ---- Links (the links.contexts provider) -----------------------------------------------------

    def keys(self) -> list[str | None]:
        return self._in_use

    def key_for(self, view: Any) -> str | None:
        return self.level_of(view)

    def stand_in(self, level: str | None, item: Any) -> tuple[str, Any] | None:
        """How a view on ``level`` draws a link's end at ``item``: as itself (None), at the closed card
        holding it, as a stub leaving the board toward it, or not at all (the card being worked in)."""
        name = getattr(item, "node_name", None)
        if name is None or self.drawn(name, level) or self.service.on_any_board(name):
            return None
        if name in self.holders(level):
            return "none", None
        for ancestor in self.scene.ancestors(name) if self.scene.has(name) else []:
            if self.drawn(ancestor, level):
                card = self.canvas.item(ancestor)
                return ("item", card) if card is not None else ("none", None)
        point = self._outside_point(level, item)
        return ("point", point) if point is not None else ("none", None)

    def _outside_point(self, level: str | None, item: Any) -> QPointF | None:
        """The edge of the board of ``level`` (its contents, padded), toward ``item``."""
        key = (self.canvas.epoch, tuple(self._in_use))
        if key != self._bounds_key:
            self._bounds_key = key
            self._bounds = {}
        bounds = self._bounds.get(level)
        if bounds is None:
            bounds = self._bounds[level] = self.canvas.scene_bounds(
                [i for i in self.canvas.visible_content_items() if self.drawn(i.node_name, level)])
        if bounds.isNull():
            return None
        pad = 60.0
        box = bounds.adjusted(-pad, -pad, pad, pad)
        try:
            toward = item.mapToScene(item.content_rect().center())
        except RuntimeError:
            return None
        x = min(max(toward.x(), box.left()), box.right())
        y = min(max(toward.y(), box.top()), box.bottom())
        if box.contains(toward):  # it sits behind the board: go out the nearest side
            sides = [(toward.x() - box.left(), QPointF(box.left(), y)), (box.right() - toward.x(), QPointF(box.right(), y)),
                     (toward.y() - box.top(), QPointF(x, box.top())), (box.bottom() - toward.y(), QPointF(x, box.bottom()))]
            return min(sides, key=lambda s: s[0])[1]
        return QPointF(x, y)


# ---- The breadcrumb -----------------------------------------------------------------------------------


class Breadcrumb(InputHandler):
    """``Board › Shot 010 › Refs`` at the top left of each view while inside a sub-canvas; click to go there.
    Also takes Enter on a selected card."""

    HEIGHT = 26.0
    PAD = 10.0
    SEP = "  ›  "

    def __init__(self, ui: Any, levels: Levels) -> None:
        self.ui = ui
        self.levels = levels
        self._hits: dict[int, list[tuple[QRectF, str | None]]] = {}
        self._hover: tuple[int, int] | None = None

    @staticmethod
    def font() -> QFont:
        font = QFont()
        font.setPixelSize(12)
        font.setBold(True)
        return font

    def segments(self, view: Any) -> list[tuple[str, str | None]]:
        service = self.levels.service
        return [(ROOT_TITLE, None)] + [(service.title(b), b) for b in service.path(self.levels.level_of(view))]

    def layout(self, view: Any) -> tuple[QRectF, list[tuple[QRectF, str, str | None]]]:
        metrics = QFontMetricsF(self.font())
        sep = metrics.horizontalAdvance(self.SEP)
        x = self.PAD
        parts = []
        segments = self.segments(view)
        for index, (text, board) in enumerate(segments):
            width = metrics.horizontalAdvance(text) + 12.0
            parts.append((QRectF(x, 0.0, width, self.HEIGHT), text, board))
            x += width + (sep if index < len(segments) - 1 else 0.0)
        box = QRectF(0.0, 0.0, x + self.PAD, self.HEIGHT + 8.0)
        placed = fold.first_uncovered(view, [box.translated(10.0, 10.0)])
        dx, dy = placed.left(), placed.top() + 4.0
        return placed, [(r.translated(dx, dy), t, b) for r, t, b in parts]

    def paint(self, view: Any, painter: QPainter) -> None:
        level = self.levels.level_of(view)
        if level is None:
            self._hits.pop(id(view), None)
            return
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, True)
        # A tinted frame around the view: you are inside something.
        card = self.ui.canvas.item(level)
        tint = QColor(card._color) if isinstance(card, SubcanvasItem) else QColor(theme.ACCENT)
        tint.setAlpha(150)
        painter.setPen(QPen(tint, 3.0))
        painter.setBrush(Qt.NoBrush)
        painter.drawRect(QRectF(view.viewport().rect()).adjusted(1.5, 1.5, -1.5, -1.5))
        box, parts = self.layout(view)
        painter.setPen(QPen(tint, 1.2))
        painter.setBrush(QColor(24, 27, 33, 230))
        painter.drawRoundedRect(box, 8.0, 8.0)
        painter.setFont(self.font())
        hits = []
        sep_color = QColor(140, 146, 160)
        for index, (rect, text, board) in enumerate(parts):
            current = index == len(parts) - 1
            hovered = self._hover == (id(view), index) and not current
            if hovered:
                painter.setPen(Qt.NoPen)
                painter.setBrush(QColor(255, 255, 255, 30))
                painter.drawRoundedRect(rect, 5.0, 5.0)
            painter.setPen(QColor(240, 242, 246) if current else QColor(theme.ACCENT) if hovered else QColor(180, 186, 198))
            painter.drawText(rect, Qt.AlignCenter, text)
            if not current:
                painter.setPen(sep_color)
                painter.drawText(QRectF(rect.right(), rect.top(), QFontMetricsF(self.font()).horizontalAdvance(self.SEP),
                                        rect.height()), Qt.AlignCenter, self.SEP.strip())
                hits.append((rect, board))
        self._hits[id(view)] = hits
        painter.restore()

    def _at(self, view: Any, pos: QPointF) -> tuple[int, str | None] | None:
        for index, (rect, board) in enumerate(self._hits.get(id(view), [])):
            if rect.contains(pos):
                return index, board
        return None

    def hover(self, e: PointerEvent) -> None:
        found = self._at(e.view, e.pos) if self.levels.level_of(e.view) is not None else None
        hover = (id(e.view), found[0]) if found is not None else None
        if hover != self._hover:
            self._hover = hover
            e.view.viewport().update()
        if found is not None:
            e.cursor = Qt.PointingHandCursor

    def pointer(self, e: PointerEvent) -> str | None:
        if (self.levels.level_of(e.view) is None or e.kind not in ("press", "double", "release")
                or e.button != Qt.LeftButton):
            return None
        found = self._at(e.view, e.pos)
        if found is None:
            return None
        if e.kind == "press":
            self.levels.up(found[1], view=e.view)
        return HANDLED

    def key(self, e: KeyEvent) -> str | None:
        """Enter with one sub-canvas selected (Select tool) goes inside. Not a key binding: a shortcut
        for Return would take the key from every tool that finishes with it (crop)."""
        if e.kind != "press" or e.key not in (Qt.Key_Return, Qt.Key_Enter) or e.auto_repeat:
            return None
        if e.modifiers & ~Qt.KeypadModifier or self.ui.app.tools.active_id != "select":
            return None
        names = self.ui.session.selection.names
        scene = self.ui.session.scene
        if len(names) != 1 or not scene.has(names[0]) or scene.get_node(names[0]).node_type != SUBCANVAS:
            return None
        return HANDLED if self.levels.enter(names[0], e.view) else None

    def leave(self, view: Any) -> None:
        if self._hover is not None:
            self._hover = None
            view.viewport().update()


# ---- Dropping onto a card ---------------------------------------------------------------------------


class DropOnCard:
    """While the selection is dragged over a closed card, light it up; on release, move it inside."""

    def __init__(self, ui: Any) -> None:
        self.ui = ui

    def dragging(self) -> bool:
        tool = self.ui.app.tools.active
        op = getattr(tool, "op", None)
        canvas = self.ui.canvas
        return bool(op) and op.get("kind") == "move" and canvas.interacting and not canvas.drop_claim

    def target(self, names: list[str], view: Any = None) -> str | None:
        """The card the dragged ``names`` are over: their middle is on it, or they cover its middle."""
        view = view or self.ui.app.active_view()
        canvas, scene = self.ui.canvas, self.ui.session.scene
        cards = [item for item in canvas.items_of(SubcanvasItem)
                 if item.node_type == SUBCANVAS and item.isVisible() and not item.ghosted]
        if not cards:  # asked on every frame of a drag: most boards have none
            return None
        moving = [n for n in scene.top_level(names) if canvas.item(n) is not None]
        if not moving:
            return None
        bounds = QRectF()
        for name in moving:
            bounds = bounds.united(canvas.item(name).scene_content_rect().translated(canvas.lift_offset(name)))
        dragged = set(moving)
        for item in cards:
            name = item.node_name
            if name in dragged:
                continue
            if view is not None and not view.display.shows(name):
                continue
            if dragged.intersection(scene.ancestors(name)):
                continue
            card = item.scene_content_rect()
            if card.contains(bounds.center()) or bounds.contains(card.center()):
                return name
        return None

    def paint(self, view: Any, painter: QPainter) -> None:
        if not view.display.show_overlays or not self.dragging():
            return
        card = self.target(self.ui.session.selection.names, view)
        item = self.ui.canvas.item(card) if card else None
        if item is None:
            return
        green = QColor(80, 200, 130)
        painter.setPen(QPen(green, 3.0))
        painter.setBrush(Qt.NoBrush)
        painter.drawPolygon(QPolygonF([view.to_viewport(p) for p in item.scene_polygon()]))
        text = f"+ Into {self.ui.service('subcanvas').title(card)}"
        font = QFont()
        font.setPixelSize(12)
        font.setBold(True)
        painter.setFont(font)
        metrics = QFontMetricsF(font)
        anchor = view.to_viewport(item.scene_content_rect().bottomLeft())
        box = QRectF(anchor.x(), anchor.y() + 6.0, metrics.horizontalAdvance(text) + 14.0, metrics.height() + 6.0)
        painter.setPen(Qt.NoPen)
        painter.setBrush(green)
        painter.drawRoundedRect(box, 5.0, 5.0)
        painter.setPen(QColor(16, 20, 26))
        painter.drawText(box, Qt.AlignCenter, text)

    def after_edit(self, label: str, names: list[str]) -> None:
        """canvas interaction handler: a move ended over a card (Alt: just move)."""
        from PySide6.QtWidgets import QApplication

        if label != "Move" or QApplication.keyboardModifiers() & Qt.AltModifier or self.ui.canvas.drop_claim:
            return  # Alt: just move; claimed: something else (a swap) takes this drop
        session = self.ui.session
        moved = [n for n in session.selection.names if session.scene.has(n)]
        card = self.target(moved)
        if card is None:
            return
        taken = self.ui.run("subcanvas.move_into", card, moved)
        session.selection.set([card])
        title = self.ui.service("subcanvas").title(card)
        self.ui.status(f"Moved {len(taken)} item{'s' if len(taken) != 1 else ''} into {title}")


# ---- Wiring ---------------------------------------------------------------------------------------------


def activate_subcanvas_ui(ui: Any) -> None:
    canvas = ui.canvas
    session = ui.session
    levels = Levels(ui)
    ui.provide_service("subcanvas.levels", levels)

    def factory(_canvas: Any, node: dict[str, Any]) -> SubcanvasItem:
        item = SubcanvasItem(node["name"])
        item.apply_node(node)
        return item

    def post_sync(item: Any, node: dict[str, Any]) -> None:
        if isinstance(item, SubcanvasItem):
            item.apply_node(node)

    def describe(_name: str, node: dict[str, Any]) -> list[str]:
        count = len(node.get("children", []))
        return [f"{count} item{'s' if count != 1 else ''}"]

    def double_click(view: Any, item: Any) -> bool:
        return isinstance(item, SubcanvasItem) and levels.enter(item.node_name, view)

    ui.node_ui(SUBCANVAS, factory=factory, post_sync=post_sync, label="Sub-canvas", icon="subcanvas",
               badge=("#786ec8", "S"), describe=describe, double_click=double_click)
    ui.contribute("canvas.item_hooks", levels.install)
    ui.contribute("gizmo.handles", CardHandles())
    ui.contribute("links.contexts", levels)
    ui.contribute("canvas.view_hidden", levels.view_hidden)
    ui.on_ui("focus.changed", levels.focus_changed)
    ui.on_ui("view.removed", levels.view_removed)
    ui.on_ui("canvas.refreshed", levels.validate)
    ui.on("selection.changed", levels.follow_selection)
    ui.on("document.replaced", levels.replaced)
    ui.track(session.commands.on_after(levels.after_command))
    ui.context_key("subcanvas.inside", lambda: levels.level is not None)

    breadcrumb = Breadcrumb(ui, levels)
    ui.input_handler(breadcrumb, 900)
    ui.overlay(breadcrumb.paint, order=95, during_lift=True)

    drop = DropOnCard(ui)
    ui.overlay(drop.paint, order=42.5, during_lift=True)
    ui.track(canvas.add_interaction_handler(drop.after_edit))

    # ---- Commands -----------------------------------------------------------------------------------

    def enter(name: str | None = None) -> bool:
        """Go inside a sub-canvas (default: the selected one)."""
        if name is None:
            chosen = [n for n in session.selection.names
                      if session.scene.has(n) and session.scene.get_node(n).node_type == SUBCANVAS]
            if len(chosen) != 1:
                ui.status("Select a sub-canvas to go inside")
                return False
            name = chosen[0]
        return levels.enter(session.scene.resolve(name))

    def up() -> bool:
        """Go back up to the board that holds this sub-canvas."""
        return levels.up()

    def top() -> bool:
        """Go back to the root board."""
        return levels.up(None)

    def level() -> str | None:
        """The sub-canvas being worked in (None: the root board)."""
        return levels.level

    def collapse() -> None:
        """Put the selection on a new sub-canvas, in its place."""
        card = ui.app.run_command("subcanvas.collapse")
        if card:
            ui.status("Collapsed into a sub-canvas · double-click it to go inside")

    def new_dialog() -> None:
        """Ask for a title and add an empty sub-canvas in the middle of the view."""
        title, ok = QInputDialog.getText(ui.app.main_window(), "New Sub-canvas", "Title:", text="Sub-canvas")
        if not ok:
            return
        view = ui.app.active_view()
        center = view.visible_scene_rect().center() if view is not None else QPointF()
        ui.app.run_command("subcanvas.add", title.strip() or "Sub-canvas", center.x(), center.y())

    def escape() -> bool:
        """Esc with nothing selected goes up a level."""
        if levels.level is None or session.selection.names:
            return False
        if getattr(ui.app.tools.active, "op", None):
            return False
        return levels.up()

    ui.command("enter", enter, undoable=False)
    ui.command("up", up, undoable=False)
    ui.command("top", top, undoable=False)
    ui.command("level", level, undoable=False, echo=False)
    ui.command("collapse_ui", collapse, undoable=False, echo=False)
    ui.command("new_dialog", new_dialog, undoable=False, echo=False)
    ui.escape_handler(escape, order=100)

    ui.action("subcanvas.collapse", "subcanvas.collapse_ui", "Collapse to Sub-canvas",
              keywords="subnet sub-network nest board inside container group page", category="Create",
              icon="subcanvas")
    ui.action("subcanvas.new", "subcanvas.new_dialog", "New Sub-canvas…",
              keywords="subnet sub-network nested board empty container page", category="Create", icon="subcanvas")
    ui.action("subcanvas.enter", "subcanvas.enter", "Enter Sub-canvas", keywords="dive inside open go into subnet",
              category="View", icon="subcanvas")
    ui.action("subcanvas.up", "subcanvas.up", "Up One Level", keywords="exit leave back out parent subnet",
              category="View", icon="subcanvas")
    ui.action("subcanvas.top", "subcanvas.top", "Back to Board", keywords="exit leave root top subnet",
              category="View", icon="subcanvas")
    ui.bind("Ctrl+Alt+S", "subcanvas.collapse")
    ui.bind("Ctrl+Alt+N", "subcanvas.new")
    ui.bind("U", "subcanvas.up", when="subcanvas.inside", scope="canvas")
    ui.menu("canvas", "subcanvas.enter", group="item", order=5.4, when="subcanvas.selected")
    ui.menu("canvas", "subcanvas.collapse", path="Organize", group="organize.wrap", order=0, when="selection.count > 0")
    ui.menu("canvas", "subcanvas.new", path="Add", group="add.layout", order=0, when="selection.count == 0")
    ui.menu("canvas", "subcanvas.up", group="create", order=10, when="subcanvas.inside && selection.count == 0")
    ui.contribute("palette.buttons", PaletteButton("subcanvas.new", "Sub-canvas", "subcanvas", order=31))
