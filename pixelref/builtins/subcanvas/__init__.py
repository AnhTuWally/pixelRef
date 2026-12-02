"""Sub-canvases: nodes that hold a board of their own (like a sub-network).

On its parent board a sub-canvas is a compact card (its title and how many items it holds). Its
contents are ordinary child nodes, placed in the card's space and hidden until you go inside; then
the view shows only them, with a breadcrumb back out (``ui.py``). The *level* being worked in is
canvas state: it is neither saved nor undone.

Ways in: Collapse to Sub-canvas (the selection moves into a new card, where it was), New Sub-canvas
(an empty card), or dropping things on a card (``move_into``). Expand (Ctrl+Shift+G, through
``grouping.ungroup``) puts the contents back on the parent board.

While a level is open, nodes created on the root board (paste, drop, the drawing tools) land in it
instead: :meth:`SubcanvasService.tidy` runs at the end of each command, inside its undo step.
"""

from __future__ import annotations

from typing import Any

from pixelref.plugin_api import CAP_BOARD, Attr, CommandError, NodeType, xform
from pixelref.plugin_api.contracts import UngroupHandler

SUBCANVAS = "subcanvas"
CARD_SIZE = (220.0, 64.0)
# Not moved into the open level when created: links follow their ends, view markers mark the board.
STAY_ON_ROOT = ("link", "camera")


def card_bounds(_session: Any, _node: Any) -> list[float]:
    return [0.0, 0.0, *CARD_SIZE]


class SubcanvasService:
    """Board bookkeeping shared by the commands and the UI (the ``subcanvas`` service)."""

    def __init__(self, ctx: Any) -> None:
        self.ctx = ctx
        self.session = ctx.session
        self.scene = ctx.session.scene
        self.level: str | None = None  # the sub-canvas being worked in (set by the UI); None: the root board
        self._before: set[str] | None = None

    # ---- Boards ---------------------------------------------------------------------------------

    def is_board(self, name: str | None) -> bool:
        node = self.scene.nodes.get(name) if name else None
        return node is not None and self.session.types.has_capability(node.node_type, CAP_BOARD)

    def board_of(self, name: str) -> str | None:
        """The innermost sub-canvas a node is in (None: the root board)."""
        for ancestor in self.scene.ancestors(name):
            if self.is_board(ancestor):
                return ancestor
        return None

    def path(self, level: str | None) -> list[str]:
        """The sub-canvases from the root board down to ``level`` (empty for the root board)."""
        if level is None or not self.scene.has(level):
            return []
        return [a for a in reversed(self.scene.ancestors(level)) if self.is_board(a)] + [level]

    def on_any_board(self, name: str) -> bool:
        """Links and view markers sit on the root board but belong to no board in particular."""
        node_type = self.scene.get_node(name).node_type
        return any(self.session.types.inherits(node_type, t) for t in STAY_ON_ROOT)

    def title(self, name: str) -> str:
        node = self.scene.nodes.get(name)
        if node is None:
            return name
        return str(node.attrs.get("title") or "").strip() or name

    # ---- New nodes go into the open level -----------------------------------------------------

    def before_command(self, _command: Any) -> None:
        self._before = set(self.scene.nodes) if self.level is not None and self.scene.has(self.level) else None

    def tidy(self) -> None:
        """Move what the command just created on the root board into the open level."""
        before, level = self._before, self.level
        if before is None or level is None or not self.scene.has(level) or not self.is_board(level):
            return
        types = self.session.types
        new = [n for n in self.scene.children_of(None)
               if n not in before and n != level and types.is_canvas(self.scene.get_node(n).node_type)
               and not self.on_any_board(n)]
        if new:
            self.ctx.run("move_nodes", new, level, None, "into")
            self._before = set(self.scene.nodes)


def activate(ctx: Any) -> None:
    session = ctx.session
    scene = session.scene
    ctx.register_node_type(NodeType(
        SUBCANVAS, inherits="canvas_node", label="Sub-canvas",
        capabilities=frozenset({CAP_BOARD}),
        compute={"local_bounds": card_bounds},
        attrs=(
            Attr("title", "string", "Sub-canvas", group="Sub-canvas"),
            Attr("color", "color", [120, 110, 200], group="Sub-canvas"),
        ),
        quick_attrs=("color",),
        doc="A card that holds a board of its own: double-click it to go inside"))
    service = SubcanvasService(ctx)
    ctx.provide_service("subcanvas", service)
    ctx.track(session.commands.on_before(service.before_command))
    ctx.track(session.commands.on_tidy(service.tidy))
    ctx.contribute("grouping.ungroup", UngroupHandler(
        SUBCANVAS, "Expand Sub-canvas",
        done_message=lambda n: f"Expanded: {n} item{'s' if n != 1 else ''} back on the board"))
    ctx.context_key("subcanvas.selected", lambda: len(session.selection.names) == 1
                    and scene.has(session.selection.names[0])
                    and scene.get_node(session.selection.names[0]).node_type == SUBCANVAS)

    def selection_or(nodes: Any) -> list[str]:
        if nodes is None:
            return session.selection.names
        return [scene.resolve(n) for n in ([nodes] if isinstance(nodes, str) else nodes)]

    def subcanvas_named(name: str) -> str:
        final = scene.resolve(name)
        if scene.get_node(final).node_type != SUBCANVAS:
            raise CommandError(f"'{final}' is not a sub-canvas")
        return final

    def world_union(names: list[str]) -> list[float] | None:
        rects = [r for r in (session.world_bounds(n) for n in names) if r is not None]
        if not rects:
            return None
        left = min(r[0] for r in rects)
        top = min(r[1] for r in rects)
        return [left, top, max(r[0] + r[2] for r in rects) - left, max(r[1] + r[3] for r in rects) - top]

    def make_card(parent: str | None, center: tuple[float, float], title: str) -> str:
        inverse = xform.parent_world_matrix(scene, parent).inverted()
        corner = (center[0] - CARD_SIZE[0] / 2.0, center[1] - CARD_SIZE[1] / 2.0)
        x, y = inverse.map(*corner) if inverse is not None else corner
        final = scene.unique_name(title.strip().replace(" ", "_") or "Subcanvas")
        scene.create_node(SUBCANVAS, final, parent=parent,
                          attrs={"translate": [round(x, 3), round(y, 3)], "title": title.strip() or "Sub-canvas"})
        return final

    def collapse(nodes: Any = None, title: str = "Sub-canvas") -> str:
        """Put nodes (default: the selection) on a new sub-canvas, which takes their place on the board.

        Inside, they keep the layout they had. Returns the new sub-canvas."""
        names = [n for n in scene.top_level(selection_or(nodes))
                 if session.types.is_canvas(scene.get_node(n).node_type)]
        if not names:
            raise CommandError("Select what to put on a sub-canvas")
        rect = world_union(names)
        if rect is None:
            raise CommandError("Nothing to put on a sub-canvas")
        parents = {scene.get_node(n).parent for n in names}
        boards = {service.board_of(n) for n in names}
        parent = parents.pop() if len(parents) == 1 else (boards.pop() if len(boards) == 1 else None)
        siblings = list(reversed(scene.children_of(parent)))  # front-most first
        front = min((siblings.index(n) for n in names if n in siblings), default=0)
        card = make_card(parent, (rect[0] + rect[2] / 2.0, rect[1] + rect[3] / 2.0), title)
        order = [n for n in siblings if n not in names]
        order.insert(min(front, len(order)), card)
        scene.restack(list(reversed(order)))
        ctx.run("move_nodes", names, card, None, "end")
        session.selection.set([card])
        return card

    def add(title: str = "Sub-canvas", x: float = 0.0, y: float = 0.0, parent: str | None = None) -> str:
        """An empty sub-canvas centred on the world point (x, y). Returns it."""
        parent_name = scene.resolve(parent) if parent else None
        card = make_card(parent_name, (float(x), float(y)), str(title))
        session.selection.set([card])
        return card

    def move_into(subcanvas: str, nodes: Any = None) -> list[str]:
        """Move nodes (default: the selection) onto a sub-canvas's board, to the right of what is
        already there (where they were, if it is empty). Returns the nodes moved."""
        card = subcanvas_named(subcanvas)
        banned = set(scene.ancestors(card)) | {card}
        names = [n for n in scene.top_level(selection_or(nodes))
                 if n not in banned and session.types.is_canvas(scene.get_node(n).node_type)]
        if not names:
            raise CommandError("Nothing to put on the sub-canvas")
        existing = world_union(scene.children_of(card))
        moving = world_union(names)
        ctx.run("move_nodes", names, card, None, "into")
        if existing is not None and moving is not None:
            gap = 80.0
            dx = existing[0] + existing[2] + gap - moving[0]
            dy = existing[1] - moving[1]
            inverse = xform.world_matrix(scene, card).inverted()
            if inverse is not None:
                ox, oy = inverse.map(0.0, 0.0)
                tx, ty = inverse.map(dx, dy)
                lx, ly = tx - ox, ty - oy
                for name in names:
                    t = scene.get_node(name).attrs.get("translate") or [0.0, 0.0]
                    ctx.run("set_attr", f"{name}.translate", [round(float(t[0]) + lx, 3), round(float(t[1]) + ly, 3)])
        return names

    def contents(subcanvas: str) -> list[str]:
        """What is on a sub-canvas's board, front-most first."""
        return list(reversed(scene.children_of(subcanvas_named(subcanvas))))

    ctx.command("collapse", collapse, label="Collapse to Sub-canvas")
    ctx.command("add", add, label="New Sub-canvas")
    ctx.command("move_into", move_into, label="Move into Sub-canvas")
    ctx.command("contents", contents, undoable=False)


def activate_ui(ui: Any) -> None:
    from .ui import activate_subcanvas_ui

    activate_subcanvas_ui(ui)
