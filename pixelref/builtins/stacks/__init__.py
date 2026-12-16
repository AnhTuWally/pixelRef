"""Document stacks (``doc_stack``): headless node type, layout orchestration, and commands."""
from __future__ import annotations

import math
from collections.abc import Callable
from typing import Any

from pixelref.builtins.stacks import doc_io
from pixelref.builtins.stacks.layout import (
    ALIGNS,
    CHROMES,
    DEFAULT_GAP,
    DEFAULT_ROW_HEIGHT,
    DEFAULT_WIDTH,
    DIRECTIONS,
    FIT_MODES,
    MIN_ROW_HEIGHT,
    MIN_WIDTH,
    STACK,
    Measurer,
    reflow_stack,
    stack_bounds,
    stack_children,
)
from pixelref.plugin_api import (
    CAP_COLORABLE,
    CAP_CONTENT,
    Attr,
    CommandError,
    NodeType,
    StyleProfile,
    xform,
)
from pixelref.plugin_api.contracts import UngroupHandler


def _compute_local_bounds(_session: Any, node: Any) -> list[float]:
    return stack_bounds(node.attrs)


STACK_TYPE = NodeType(
    name=STACK,
    inherits="canvas_node",
    label="Document Stack",
    category="Layout",
    capabilities=frozenset({CAP_CONTENT, CAP_COLORABLE}),
    color_attr="color",
    quick_attrs=("direction", "chrome", "width", "gap", "padding", "align", "fit_children", "color", "fill_opacity", "collapsed"),
    doc="Modular visual document stack arranging Markdown, code, text, images, and nested rows.",
    attrs=(
        Attr("direction", "enum", "vertical", choices=DIRECTIONS, group="Stack",
             doc="Arrange children top-to-bottom (vertical) or left-to-right (horizontal)."),
        Attr("chrome", "enum", "seamless", choices=CHROMES, group="Appearance",
             doc="Visual framing style: seamless, rail, card, or page."),
        Attr("title", "string", "", group="Stack",
             doc="Optional header title shown when show_header is enabled or in card/page chrome."),
        Attr("show_header", "bool", False, group="Appearance",
             doc="Show the stack header bar even in seamless or rail chrome."),
        Attr("width", "float", DEFAULT_WIDTH, minimum=MIN_WIDTH, maximum=4000.0, step=10.0, group="Layout",
             doc="Target column width for vertical stacks (and width-fitted horizontal rows)."),
        Attr("row_height", "float", DEFAULT_ROW_HEIGHT, minimum=MIN_ROW_HEIGHT, maximum=2400.0, step=10.0, group="Layout",
             doc="Target row height for height-fitted horizontal strips."),
        Attr("gap", "float", DEFAULT_GAP, minimum=0.0, maximum=200.0, step=2.0, group="Layout",
             doc="Spacing between consecutive items in the stack."),
        Attr("padding", "float", 0.0, minimum=0.0, maximum=160.0, step=2.0, group="Appearance",
             doc="Extra inner margin around stacked items."),
        Attr("align", "enum", "stretch", choices=ALIGNS, group="Layout",
             doc="Cross-axis alignment for items narrower/shorter than the stack."),
        Attr("fit_children", "enum", "width", choices=FIT_MODES, group="Layout",
             doc="Automatically fit child widths/heights when reflowing."),
        Attr("color", "color", [33, 38, 48], group="Appearance",
             doc="Surface/accent color used by rail, card, and page chrome modes."),
        Attr("fill_opacity", "float", 0.9, minimum=0.0, maximum=1.0, step=0.05, group="Appearance",
             doc="Opacity of the card or page background fill."),
        Attr("collapsed", "bool", False, group="Stack",
             doc="Collapse the stack into a compact title pill."),
        Attr("computed_size", "float2", [DEFAULT_WIDTH, 120.0], hidden=True, omit_default=True, group="Internal"),
        Attr("auto_row", "bool", False, hidden=True, omit_default=True, group="Internal"),
    ),
    compute={"local_bounds": _compute_local_bounds},
)


def _is_ancestor(scene: Any, candidate_ancestor: str, node_name: str) -> bool:
    cur: str | None = node_name
    seen: set[str] = set()
    while cur and cur not in seen:
        seen.add(cur)
        if cur == candidate_ancestor:
            return True
        if not scene.has(cur):
            return False
        cur = scene.get_node(cur).parent
    return False


def _place_child_at_index(session: Any, stack_name: str, child_name: str, index: int) -> int:
    scene = session.scene
    if child_name == stack_name or _is_ancestor(scene, child_name, stack_name):
        raise CommandError(f"Cannot insert {child_name!r} inside {stack_name!r} (cycle)")
    ordered = stack_children(scene, stack_name)
    remaining = [c for c in ordered if c != child_name]
    idx = len(remaining) if index < 0 else max(0, min(index, len(remaining)))

    child_node = scene.get_node(child_name)
    if child_node.parent == stack_name and child_name in ordered and ordered.index(child_name) == idx:
        return idx

    if idx == 0:
        session.run("move_nodes", [child_name], parent=stack_name, place="into")
    elif idx >= len(remaining):
        session.run("move_nodes", [child_name], parent=stack_name, place="end")
    else:
        session.run("move_nodes", [child_name], parent=stack_name, anchor=remaining[idx - 1], place="below")
    return idx


def _selected_stacks(session: Any, names: list[str] | None = None) -> list[str]:
    scene = session.scene
    pool = names if names is not None else list(session.selection.names)
    return [n for n in pool if scene.has(n) and scene.get_node(n).node_type == STACK]


def _parent_stack_of(scene: Any, name: str) -> str | None:
    if not scene.has(name):
        return None
    p = scene.get_node(name).parent
    if p and scene.has(p) and scene.get_node(p).node_type == STACK:
        return p
    return None


def _stack_depth(scene: Any, name: str) -> int:
    d = 0
    cur = scene.get_node(name).parent if scene.has(name) else None
    seen: set[str] = set()
    while cur and cur not in seen and scene.has(cur):
        seen.add(cur)
        d += 1
        cur = scene.get_node(cur).parent
    return d


def _world_matrix_of(session: Any, name: str) -> xform.Matrix:
    return xform.Matrix.from_list(session.compute(name, "world_matrix"))


def _node_world_rect(session: Any, name: str, measurer: Measurer | None = None) -> list[float]:
    scene = session.scene
    node = scene.get_node(name)
    if node.node_type == STACK:
        lb = stack_bounds(node.attrs)
    elif measurer is not None:
        lb = measurer(node) or session.local_bounds(name) or [0.0, 0.0, 120.0, 48.0]
    else:
        lb = session.local_bounds(name) or [0.0, 0.0, 120.0, 48.0]
    wm = _world_matrix_of(session, name)
    r = wm.map_rect(lb)
    return [float(r[0]), float(r[1]), max(1.0, float(r[2])), max(1.0, float(r[3]))]


def _world_to_parent_translate(session: Any, node_name: str, target_parent: str | None, world_rect_xy: tuple[float, float]) -> list[float]:
    """Compute local ``translate`` so ``node_name`` stays near ``world_rect_xy`` under ``target_parent``."""
    scene = session.scene
    node = scene.get_node(node_name)
    lb = stack_bounds(node.attrs) if node.node_type == STACK else (session.local_bounds(node_name) or [0.0, 0.0, 120.0, 48.0])
    lm = xform.local_matrix(node.attrs)
    cur_local_tl = lm.map_rect(lb)
    old_tr = list(node.attrs.get("translate", [0.0, 0.0]))
    offset_x = float(cur_local_tl[0]) - float(old_tr[0])
    offset_y = float(cur_local_tl[1]) - float(old_tr[1])

    if target_parent and scene.has(target_parent):
        inv = _world_matrix_of(session, target_parent).inverted()
        px, py = inv.map(world_rect_xy[0], world_rect_xy[1])
    else:
        px, py = world_rect_xy[0], world_rect_xy[1]
    return [round(px - offset_x, 2), round(py - offset_y, 2)]


class StacksService:
    """Keeps all ``doc_stack`` containers laid out after scene edits."""

    def __init__(self, session: Any) -> None:
        self.session = session
        self._measurer: Measurer | None = None
        self._defer_tidy: Callable[[], bool] | None = None
        self._in_tidy = False
        self._seen_revision = -1
        self._unreg_tidy: Any = None

    def set_measurer(self, measurer: Measurer | None) -> None:
        self._measurer = measurer

    def set_defer_tidy(self, pred: Callable[[], bool] | None) -> None:
        self._defer_tidy = pred

    def install(self) -> None:
        self._unreg_tidy = self.session.commands.on_tidy(self.tidy)

    def uninstall(self) -> None:
        if self._unreg_tidy is not None:
            if hasattr(self._unreg_tidy, "dispose"):
                self._unreg_tidy.dispose()
            else:
                self._unreg_tidy()
            self._unreg_tidy = None
        self._measurer = None
        self._defer_tidy = None

    def _unwrap_degenerate_auto_rows(self) -> None:
        scene = self.session.scene
        auto_rows = [
            name for name, node in list(scene.nodes.items())
            if node.node_type == STACK and bool(node.attrs.get("auto_row", False))
        ]
        auto_rows.sort(key=lambda n: _stack_depth(scene, n), reverse=True)
        for row_name in auto_rows:
            if not scene.has(row_name):
                continue
            children = stack_children(scene, row_name)
            if len(children) > 1:
                continue
            parent = scene.get_node(row_name).parent
            if len(children) == 1:
                lone = children[0]
                if parent and scene.has(parent) and scene.get_node(parent).node_type == STACK:
                    p_order = stack_children(scene, parent)
                    row_idx = p_order.index(row_name) if row_name in p_order else len(p_order)
                    _place_child_at_index(self.session, parent, lone, row_idx)
                else:
                    wr = _node_world_rect(self.session, lone, self._measurer)
                    new_tr = _world_to_parent_translate(self.session, lone, parent, (wr[0], wr[1]))
                    self.session.run("move_nodes", [lone], parent=parent, place="into" if parent else "end")
                    self.session.run("set_attrs", lone, {"translate": new_tr})
            self.session.run("delete", [row_name])

    def tidy(self, force: bool = False) -> None:
        scene = self.session.scene
        if self._in_tidy:
            return
        if not force and self._defer_tidy is not None and self._defer_tidy():
            return
        if not force and scene.revision == self._seen_revision:
            return
        stacks = [name for name, n in scene.nodes.items() if n.node_type == STACK]
        if not stacks:
            self._seen_revision = scene.revision
            return

        self._in_tidy = True
        try:
            self._unwrap_degenerate_auto_rows()
            stacks = [name for name, n in scene.nodes.items() if n.node_type == STACK]
            if stacks:
                stacks.sort(key=lambda n: _stack_depth(scene, n), reverse=True)
                for sname in stacks:
                    if scene.has(sname):
                        reflow_stack(self.session, sname, measurer=self._measurer)
        finally:
            self._seen_revision = self.session.scene.revision
            self._in_tidy = False


def activate(ctx: Any) -> None:
    session = ctx.session
    scene = session.scene
    ctx.register_node_type(STACK_TYPE)
    service = StacksService(session)
    service.install()
    ctx.track(service.uninstall)
    ctx.provide_service("stacks", service)

    ctx.contribute(
        "style.profiles",
        StyleProfile(
            STACK,
            colors=("color",),
            choices={"chrome": CHROMES, "direction": DIRECTIONS},
        ),
    )
    ctx.contribute(
        "grouping.ungroup",
        UngroupHandler(STACK, "Unstack", lambda n: f"Unstacked {n} stack{'s' if n != 1 else ''}"),
    )

    ctx.context_key(
        "stacks.selected",
        lambda: bool(_selected_stacks(session)),
    )
    ctx.context_key(
        "stacks.child_selected",
        lambda: any(_parent_stack_of(session.scene, n) is not None for n in session.selection.names),
    )

    # ---- Commands ----------------------------------------------------------------

    def create_cmd(
        x: float = 0.0,
        y: float = 0.0,
        direction: str = "vertical",
        chrome: str = "seamless",
        title: str = "",
        width: float = DEFAULT_WIDTH,
        gap: float = DEFAULT_GAP,
        with_markdown: bool = True,
    ) -> str:
        d = direction if direction in DIRECTIONS else "vertical"
        c = chrome if chrome in CHROMES else "seamless"
        w = max(MIN_WIDTH, float(width))
        fit = "height" if d == "horizontal" else "width"
        align = "start" if d == "horizontal" else "stretch"
        stack_name = session.run(
            "create_node",
            STACK,
            "Stack",
            translate=[round(float(x), 2), round(float(y), 2)],
            direction=d,
            chrome=c,
            title=str(title or ""),
            width=round(w, 2),
            gap=max(0.0, float(gap)),
            fit_children=fit,
            align=align,
        )
        md_name = None
        if with_markdown:
            md_name = session.run("markdown.create", "", translate=[0.0, 0.0], width=w)
            _place_child_at_index(session, stack_name, md_name, 0)
        reflow_stack(session, stack_name, measurer=service._measurer)
        session.selection.set([md_name if md_name else stack_name])
        return stack_name

    def wrap_cmd(
        names: list[str] | None = None,
        direction: str = "vertical",
        chrome: str = "seamless",
        title: str = "",
    ) -> str:
        pool = list(names) if names is not None else list(session.selection.names)
        items = [n for n in pool if scene.has(n) and scene.get_node(n).node_type != "link"]
        if not items:
            raise CommandError("Select one or more items to wrap in a stack")

        item_set = set(items)
        filtered: list[str] = []
        for n in items:
            anc = scene.get_node(n).parent
            skip = False
            while anc and scene.has(anc):
                if anc in item_set:
                    skip = True
                    break
                anc = scene.get_node(anc).parent
            if not skip:
                filtered.append(n)
        items = filtered or items

        parents = {scene.get_node(n).parent for n in items}
        common_parent = next(iter(parents)) if len(parents) == 1 else None

        w_rects = {n: _node_world_rect(session, n, service._measurer) for n in items}
        d = direction if direction in DIRECTIONS else "vertical"
        if d == "horizontal":
            items.sort(key=lambda n: (round(w_rects[n][0], 1), round(w_rects[n][1], 1)))
        else:
            items.sort(key=lambda n: (round(w_rects[n][1], 1), round(w_rects[n][0], 1)))

        min_wx = min(w_rects[n][0] for n in items)
        min_wy = min(w_rects[n][1] for n in items)
        max_w = max(w_rects[n][2] for n in items)
        avg_h = sum(w_rects[n][3] for n in items) / max(1, len(items))

        if common_parent and scene.has(common_parent):
            inv = _world_matrix_of(session, common_parent).inverted()
            lx, ly = inv.map(min_wx, min_wy)
        else:
            lx, ly = min_wx, min_wy

        stack_w = max(MIN_WIDTH, min(1200.0, max(max_w, 420.0 if max_w >= 400.0 else DEFAULT_WIDTH)))
        row_h = max(MIN_ROW_HEIGHT, min(600.0, avg_h))
        fit = "height" if d == "horizontal" else "width"
        align = "start" if d == "horizontal" else "stretch"
        c = chrome if chrome in CHROMES else "seamless"

        slot_in_parent = -1
        if common_parent and scene.has(common_parent) and scene.get_node(common_parent).node_type == STACK:
            parent_order = stack_children(scene, common_parent)
            indices = [parent_order.index(n) for n in items if n in parent_order]
            slot_in_parent = min(indices) if indices else len(parent_order)

        stack_name = session.run(
            "create_node",
            STACK,
            "Stack",
            translate=[round(lx, 2), round(ly, 2)],
            direction=d,
            chrome=c,
            title=str(title or ""),
            width=round(stack_w, 2),
            row_height=round(row_h, 2),
            fit_children=fit,
            align=align,
        )
        if common_parent and scene.has(common_parent):
            if scene.get_node(common_parent).node_type == STACK:
                _place_child_at_index(session, common_parent, stack_name, slot_in_parent)
            else:
                session.run("move_nodes", [stack_name], parent=common_parent, place="end")

        session.run("move_nodes", items, parent=stack_name, place="into")
        reflow_stack(session, stack_name, measurer=service._measurer)
        if common_parent and scene.has(common_parent) and scene.get_node(common_parent).node_type == STACK:
            reflow_stack(session, common_parent, measurer=service._measurer)
        session.selection.set([stack_name])
        return stack_name

    def insert_cmd(stack_name: str, node_name: str, index: int = -1) -> int:
        if not scene.has(stack_name) or scene.get_node(stack_name).node_type != STACK:
            raise CommandError(f"Expected doc_stack, got {stack_name!r}")
        if not scene.has(node_name):
            raise CommandError(f"Unknown node {node_name!r}")
        idx = _place_child_at_index(session, stack_name, node_name, int(index))
        reflow_stack(session, stack_name, measurer=service._measurer)
        return idx

    def remove_cmd(
        node_name: str,
        new_parent: str | None = None,
        world_pos: list[float] | tuple[float, float] | None = None,
    ) -> None:
        if not scene.has(node_name):
            raise CommandError(f"Unknown node {node_name!r}")
        old_parent = scene.get_node(node_name).parent
        if world_pos is not None:
            wx, wy = float(world_pos[0]), float(world_pos[1])
        else:
            wr = _node_world_rect(session, node_name, service._measurer)
            wx, wy = wr[0], wr[1]

        target_parent = new_parent
        if target_parent is None and old_parent and scene.has(old_parent):
            target_parent = scene.get_node(old_parent).parent

        new_tr = _world_to_parent_translate(session, node_name, target_parent, (wx, wy))
        session.run("move_nodes", [node_name], parent=target_parent, place="end")
        session.run("set_attrs", node_name, {"translate": new_tr})
        if old_parent and scene.has(old_parent) and scene.get_node(old_parent).node_type == STACK:
            reflow_stack(session, old_parent, measurer=service._measurer)

    def reorder_cmd(stack_name: str, child_name: str, index: int) -> int:
        if not scene.has(stack_name) or scene.get_node(stack_name).node_type != STACK:
            raise CommandError(f"Expected doc_stack, got {stack_name!r}")
        if not scene.has(child_name) or scene.get_node(child_name).parent != stack_name:
            raise CommandError(f"{child_name!r} is not a direct child of {stack_name!r}")
        idx = _place_child_at_index(session, stack_name, child_name, int(index))
        reflow_stack(session, stack_name, measurer=service._measurer)
        return idx

    def move_step_cmd(delta: int = -1, names: list[str] | None = None) -> bool:
        pool = list(names) if names is not None else list(session.selection.names)
        if not pool:
            return False
        moved = False
        step = -1 if int(delta) < 0 else 1
        for child_name in pool:
            parent = _parent_stack_of(scene, child_name)
            if not parent:
                continue
            order = stack_children(scene, parent)
            if child_name not in order:
                continue
            cur_idx = order.index(child_name)
            new_idx = max(0, min(len(order) - 1, cur_idx + step))
            if new_idx != cur_idx:
                _place_child_at_index(session, parent, child_name, new_idx)
                reflow_stack(session, parent, measurer=service._measurer)
                moved = True
        if moved:
            session.selection.set(pool)
        return moved

    def split_row_cmd(target_child: str, incoming_node: str, side: str = "right") -> str:
        if not scene.has(target_child) or not scene.has(incoming_node):
            raise CommandError("Target and incoming nodes must both exist")
        if target_child == incoming_node:
            raise CommandError("Cannot split a node with itself")
        parent = _parent_stack_of(scene, target_child)
        if not parent:
            raise CommandError(f"{target_child!r} is not inside a stack")

        order_side = "left" if side == "left" else "right"
        parent_node = scene.get_node(parent)
        if parent_node.attrs.get("direction") == "horizontal":
            row_order = stack_children(scene, parent)
            t_idx = row_order.index(target_child) if target_child in row_order else len(row_order)
            ins_idx = t_idx if order_side == "left" else t_idx + 1
            _place_child_at_index(session, parent, incoming_node, ins_idx)
            reflow_stack(session, parent, measurer=service._measurer)
            gp = _parent_stack_of(scene, parent)
            if gp:
                reflow_stack(session, gp, measurer=service._measurer)
            return parent

        outer_order = stack_children(scene, parent)
        slot_idx = outer_order.index(target_child) if target_child in outer_order else len(outer_order)
        outer_w = max(MIN_WIDTH, float(parent_node.attrs.get("width", DEFAULT_WIDTH)))
        outer_gap = max(0.0, float(parent_node.attrs.get("gap", DEFAULT_GAP)))

        row_name = session.run(
            "create_node",
            STACK,
            "Row",
            translate=[0.0, 0.0],
            direction="horizontal",
            chrome="seamless",
            width=outer_w,
            gap=outer_gap,
            fit_children="width",
            align="start",
            auto_row=True,
        )
        _place_child_at_index(session, parent, row_name, slot_idx)
        pair = [incoming_node, target_child] if order_side == "left" else [target_child, incoming_node]
        session.run("move_nodes", pair, parent=row_name, place="into")
        reflow_stack(session, row_name, measurer=service._measurer, target_width=outer_w)
        reflow_stack(session, parent, measurer=service._measurer)
        return row_name

    def chain_cmd(anchor_node: str, incoming_node: str, side: str = "below") -> str:
        if not scene.has(anchor_node) or not scene.has(incoming_node):
            raise CommandError("Both nodes must exist to chain")
        if anchor_node == incoming_node:
            raise CommandError("Cannot chain a node with itself")

        anchor_parent = _parent_stack_of(scene, anchor_node)
        if anchor_parent:
            if side in ("left", "right"):
                return split_row_cmd(anchor_node, incoming_node, side=side)
            order = stack_children(scene, anchor_parent)
            idx = order.index(anchor_node) if anchor_node in order else len(order)
            ins_idx = idx if side == "above" else idx + 1
            _place_child_at_index(session, anchor_parent, incoming_node, ins_idx)
            reflow_stack(session, anchor_parent, measurer=service._measurer)
            return anchor_parent

        if scene.get_node(anchor_node).node_type == STACK:
            ins_idx = 0 if side in ("above", "left") else len(stack_children(scene, anchor_node))
            _place_child_at_index(session, anchor_node, incoming_node, ins_idx)
            reflow_stack(session, anchor_node, measurer=service._measurer)
            return anchor_node

        a_rect = _node_world_rect(session, anchor_node, service._measurer)
        parent = scene.get_node(anchor_node).parent
        if parent and scene.has(parent):
            lx, ly = _world_matrix_of(session, parent).inverted().map(a_rect[0], a_rect[1])
        else:
            lx, ly = a_rect[0], a_rect[1]

        is_horiz = side in ("left", "right")
        direction = "horizontal" if is_horiz else "vertical"
        pair = [incoming_node, anchor_node] if side in ("above", "left") else [anchor_node, incoming_node]
        stack_w = max(DEFAULT_WIDTH if a_rect[2] < 480.0 else a_rect[2], MIN_WIDTH)
        fit = "height" if is_horiz else "width"
        align = "start" if is_horiz else "stretch"
        stack_name = session.run(
            "create_node",
            STACK,
            "Stack",
            translate=[round(lx, 2), round(ly, 2)],
            direction=direction,
            chrome="seamless",
            width=round(stack_w, 2),
            row_height=max(MIN_ROW_HEIGHT, round(a_rect[3], 2)),
            fit_children=fit,
            align=align,
        )
        if parent and scene.has(parent):
            session.run("move_nodes", [stack_name], parent=parent, place="end")
        session.run("move_nodes", pair, parent=stack_name, place="into")
        reflow_stack(session, stack_name, measurer=service._measurer)
        return stack_name

    def insert_markdown_after_cmd(node_name: str, initial_text: str = "") -> str:
        if not scene.has(node_name):
            raise CommandError(f"Unknown node {node_name!r}")
        parent = _parent_stack_of(scene, node_name)
        width = float(scene.get_node(node_name).attrs.get("width", DEFAULT_WIDTH))
        if parent and scene.get_node(parent).attrs.get("direction") == "vertical":
            order = stack_children(scene, parent)
            idx = order.index(node_name) + 1 if node_name in order else len(order)
            md_name = session.run("markdown.create", str(initial_text or ""), translate=[0.0, 0.0], width=width)
            _place_child_at_index(session, parent, md_name, idx)
            reflow_stack(session, parent, measurer=service._measurer)
        elif parent:
            gp = _parent_stack_of(scene, parent)
            target_stack = gp or parent
            order = stack_children(scene, target_stack)
            anchor = parent if gp else node_name
            idx = order.index(anchor) + 1 if anchor in order else len(order)
            md_name = session.run("markdown.create", str(initial_text or ""), translate=[0.0, 0.0], width=width)
            _place_child_at_index(session, target_stack, md_name, idx)
            reflow_stack(session, target_stack, measurer=service._measurer)
        else:
            md_name = session.run("markdown.create", str(initial_text or ""), translate=[0.0, 0.0], width=width)
            chain_cmd(node_name, md_name, side="below")
        session.selection.set([md_name])
        return md_name

    def collapse_cmd(name: str | None = None, state: bool | None = None) -> bool:
        targets = [name] if name else _selected_stacks(session)
        if not targets:
            raise CommandError("Select a stack to collapse or expand")
        last_val = False
        for sname in targets:
            if not scene.has(sname) or scene.get_node(sname).node_type != STACK:
                continue
            cur = bool(scene.get_node(sname).attrs.get("collapsed", False))
            new_val = (not cur) if state is None else bool(state)
            session.run("set_attrs", sname, {"collapsed": new_val})
            reflow_stack(session, sname, measurer=service._measurer)
            parent = _parent_stack_of(scene, sname)
            if parent:
                reflow_stack(session, parent, measurer=service._measurer)
            last_val = new_val
        return last_val

    def reflow_cmd(name: str | None = None) -> None:
        if name is not None:
            # Resizing used to stretch the stack, and everything in it, out of shape: undo that here.
            scale = [float(v) for v in scene.get_node(name).attrs.get("scale", [1.0, 1.0])] if scene.has(name) else []
            if len(scale) == 2 and abs(abs(scale[0]) - abs(scale[1])) > 1e-4:
                session.run("set_attrs", name, {"scale": [math.copysign(scale[1], scale[0]), scale[1]]})
            reflow_stack(session, name, measurer=service._measurer)
            return
        stacks = [n for n, node in scene.nodes.items() if node.node_type == STACK]
        stacks.sort(key=lambda n: _stack_depth(scene, n), reverse=True)
        for sname in stacks:
            if scene.has(sname):
                reflow_stack(session, sname, measurer=service._measurer)

    def set_attrs_cmd(attrs: dict[str, Any], names: list[str] | None = None) -> None:
        targets = _selected_stacks(session, names)
        if not targets:
            raise CommandError("No doc_stack selected")
        if len(targets) == 1:
            session.run("set_attrs", targets[0], dict(attrs))
        else:
            session.run("set_attrs_many", {n: dict(attrs) for n in targets})
        for sname in targets:
            reflow_stack(session, sname, measurer=service._measurer)

    def export_markdown_cmd(stack_name: str, path: str, copy_images: bool = True) -> str:
        return doc_io.export_markdown(session, stack_name, path, copy_images=copy_images)

    def import_markdown_cmd(
        source: str,
        translate: list[float] | None = None,
        is_file: bool = True,
        chrome: str = "seamless",
        width: float = DEFAULT_WIDTH,
    ) -> str:
        return doc_io.import_markdown(
            session,
            source,
            translate=translate,
            is_file=is_file,
            chrome=chrome,
            width=width,
            measurer=service._measurer,
        )

    def create_pages_cmd(
        stack_name: str,
        paper: str = "A4",
        orientation: str = "portrait",
        margin: float = 40.0,
    ) -> list[str]:
        return doc_io.create_pages(session, stack_name, paper=paper, orientation=orientation, margin=margin)

    ctx.command("create", create_cmd, undoable=True, doc="Create a new document stack (with an initial Markdown block).")
    ctx.command("wrap", wrap_cmd, undoable=True, doc="Wrap selected items into a seamless document stack.")
    ctx.command("insert", insert_cmd, undoable=True, doc="Insert an item into a stack at a given visual index.")
    ctx.command("remove", remove_cmd, undoable=True, doc="Detach an item out of a stack.")
    ctx.command("reorder", reorder_cmd, undoable=True, doc="Move a stack child to a new visual index.")
    ctx.command("move_step", move_step_cmd, undoable=True, doc="Move a selected stack child up or down one slot.")
    ctx.command("split_row", split_row_cmd, undoable=True, doc="Split an item in a stack into a side-by-side horizontal row.")
    ctx.command("chain", chain_cmd, undoable=True, doc="Magnetically chain two items into a seamless stack.")
    ctx.command("insert_markdown_after", insert_markdown_after_cmd, undoable=True, doc="Insert a new Markdown block below the given block.")
    ctx.command("collapse", collapse_cmd, undoable=True, doc="Collapse or expand a document stack.")
    ctx.command("reflow", reflow_cmd, undoable=True, doc="Reflow one or all document stacks.")
    ctx.command("set_attrs", set_attrs_cmd, undoable=True, doc="Update attributes on selected document stacks and reflow.")
    ctx.command("export_markdown", export_markdown_cmd, undoable=False, doc="Export a document stack to a Markdown file.")
    ctx.command("import_markdown", import_markdown_cmd, undoable=True, doc="Import a Markdown file or string as a document stack.")
    ctx.command("create_pages", create_pages_cmd, undoable=True, doc="Generate print/PDF page frames covering a document stack.")


def activate_ui(ui: Any) -> None:
    from .ui import activate_ui as _activate

    _activate(ui)
