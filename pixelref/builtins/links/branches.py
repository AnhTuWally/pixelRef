"""Branches: collapse what an element links to (like folding a topic in a mind map).

Links point from their source to their target, so every element has a *branch*: everything reachable
from it by following links forward. Collapsing an element (``links_collapsed``) hides its branch,
with two rules for a board where links form a free graph rather than a tree:

* **Shared items stay.** Something a visible element still links to (from outside the collapsed
  branch) stays visible, so folding one image never hides what another one feeds.
* **Loops stop at the collapsed element.** It never hides itself through a cycle.

Formally: the visible elements are those reachable, without leaving a collapsed element, from the
entry points of the link graph (the elements nothing links to; in a loop nothing enters, its
collapsed members, or all of them when none is collapsed). Elements that take part in no link are
never affected.

Collapsing never touches what it hides. The collapsed element keeps where it was when collapsed
(``links_collapsed_at``); when it moves, by any command or gesture, its hidden branch moves along in
the same undo step, so expanding shows the branch next to it again.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

from pixelref.plugin_api import Attr, CommandError, xform

LINK = "link"
COLLAPSED = "links_collapsed"
ANCHOR = "links_collapsed_at"

ATTRS = (
    Attr(COLLAPSED, "bool", False, group="Links", label="Branch collapsed", hidden=True, omit_default=True,
         doc="Hide what this element links to (its branch); use links.collapse_branch to change it"),
    Attr(ANCHOR, "points", [], group="Links", hidden=True, omit_default=True,
         doc="Where the element was when its branch was last carried along (internal)"),
)


@dataclass
class BranchState:
    """The link graph and what collapsed branches hide, for one scene revision."""

    out: dict[str, list[str]] = field(default_factory=dict)  # element -> elements it links to
    collapsed: list[str] = field(default_factory=list)  # in scene order
    hidden: set[str] = field(default_factory=set)
    owner: dict[str, str] = field(default_factory=dict)  # hidden element -> visible collapsed element
    folded: dict[str, list[str]] = field(default_factory=dict)  # visible collapsed element -> what it hides


def _strongly_connected(nodes: list[str], out: dict[str, list[str]]) -> dict[str, int]:
    """Component index of each node (iterative Tarjan: deep chains can't hit the recursion limit)."""
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    on_stack: set[str] = set()
    stack: list[str] = []
    component: dict[str, int] = {}
    counter = 0
    components = 0
    for start in nodes:
        if start in index:
            continue
        work = [(start, 0)]
        while work:
            node, child = work.pop()
            if child == 0:
                index[node] = low[node] = counter
                counter += 1
                stack.append(node)
                on_stack.add(node)
            targets = out.get(node, [])
            if child < len(targets):
                work.append((node, child + 1))
                target = targets[child]
                if target not in index:
                    work.append((target, 0))
                elif target in on_stack:
                    low[node] = min(low[node], index[target])
                continue
            for target in targets:  # all children done: take their low links
                if target in on_stack:
                    low[node] = min(low[node], low[target])
            if low[node] == index[node]:
                while True:
                    member = stack.pop()
                    on_stack.discard(member)
                    component[member] = components
                    if member == node:
                        break
                components += 1
    return component


def compute(scene: Any) -> BranchState:
    state = BranchState()
    out: dict[str, list[str]] = defaultdict(list)
    incoming: dict[str, list[str]] = defaultdict(list)
    for node in scene.iter_nodes():
        attrs = node.attrs
        if attrs.get(COLLAPSED):
            state.collapsed.append(node.name)
        if node.node_type != LINK:
            continue
        source, target = attrs.get("source"), attrs.get("target")
        if not source or not target:
            continue
        a, b = scene.name_of_id(str(source)), scene.name_of_id(str(target))
        if not a or not b or a == b:
            continue
        if b not in out[a]:
            out[a].append(b)
            incoming[b].append(a)
    state.out = dict(out)
    collapsed = set(state.collapsed)
    if not collapsed:
        return state
    nodes = list(dict.fromkeys([*out, *incoming]))
    component = _strongly_connected(nodes, out)
    entered = {component[b] for b, sources in incoming.items() for a in sources if component[a] != component[b]}
    members: dict[int, list[str]] = defaultdict(list)
    for name in nodes:
        members[component[name]].append(name)
    reached: set[str] = set()
    queue: list[str] = []
    for number, group in members.items():
        if number in entered:
            continue
        entries = [n for n in group if n in collapsed] or group
        reached.update(entries)
        queue.extend(entries)
    while queue:
        name = queue.pop()
        if name in collapsed:
            continue  # its branch is cut here
        for target in out.get(name, []):
            if target not in reached:
                reached.add(target)
                queue.append(target)
    state.hidden = {n for n in nodes if n not in reached}
    for root in state.collapsed:
        if root in state.hidden:
            continue
        folded: list[str] = []
        queue = list(out.get(root, []))
        seen = set(queue)
        while queue:
            name = queue.pop(0)
            if name not in state.hidden:
                continue
            if name not in state.owner:
                state.owner[name] = root
                folded.append(name)
            for target in out.get(name, []):
                if target not in seen:
                    seen.add(target)
                    queue.append(target)
        state.folded[root] = folded
    return state


class Branches:
    """The ``branches`` service: what is hidden, and who stands in for it (cached per scene revision)."""

    def __init__(self, session: Any) -> None:
        self.session = session
        self.scene = session.scene
        self._key: Any = None
        self._state = BranchState()

    @property
    def state(self) -> BranchState:
        key = (id(self.scene.nodes), self.scene.revision)
        if key != self._key:
            self._state = compute(self.scene)
            self._key = key
        return self._state

    def is_hidden(self, name: str) -> bool:
        return name in self.state.hidden

    def owner(self, name: str) -> str | None:
        """The visible collapsed element that hides ``name`` (None: not hidden by a branch)."""
        return self.state.owner.get(name)

    def folded(self, name: str) -> list[str]:
        """What ``name``'s collapsed branch hides (empty when it is expanded or hidden itself)."""
        return list(self.state.folded.get(name, []))

    def has_branch(self, name: str) -> bool:
        return bool(self.state.out.get(name))

    def is_collapsed(self, name: str) -> bool:
        node = self.scene.nodes.get(name)
        return node is not None and bool(node.attrs.get(COLLAPSED))

    def hidden_by(self, name: str) -> str | None:
        """The element (``name`` or an ancestor) that a branch hides, so ``name`` is hidden too."""
        for each in [name, *self.scene.ancestors(name)]:
            if each in self.state.hidden:
                return each
        return None


def _position(session: Any, name: str) -> list[float] | None:
    rect = session.world_bounds(name)
    if rect is None:
        return None
    return [round(float(rect[0]), 6), round(float(rect[1]), 6)]


def _move_by(scene: Any, name: str, dx: float, dy: float) -> None:
    """Shift a node by a world-space vector, whatever its parents' transforms."""
    node = scene.get_node(name)
    inverse = xform.parent_world_matrix(scene, node.parent).inverted()
    if inverse is None:
        return
    x0, y0 = inverse.map(0.0, 0.0)
    x1, y1 = inverse.map(dx, dy)
    translate = node.attrs.get("translate") or [0.0, 0.0]
    scene.set_attr(name, "translate", [round(float(translate[0]) + x1 - x0, 6),
                                       round(float(translate[1]) + y1 - y0, 6)])


def activate_branches(ctx: Any) -> Branches:
    session = ctx.session
    scene = session.scene
    branches = Branches(session)
    ctx.extend_node_type("canvas_node", ATTRS)
    ctx.provide_service("branches", branches)

    def elements(nodes: Any) -> list[str]:
        names = session.selection.names if nodes is None else [
            scene.resolve(n) for n in ([nodes] if isinstance(nodes, str) else nodes)]
        return [n for n in names if scene.get_node(n).node_type != LINK and session.types.is_canvas(
            scene.get_node(n).node_type)]

    def with_branch(nodes: Any) -> list[str]:
        found = [n for n in elements(nodes) if branches.has_branch(n) or branches.is_collapsed(n)]
        if not found:
            raise CommandError("Select something that links to other things")
        return found

    def set_collapsed(name: str, collapsed: bool) -> None:
        if collapsed:
            position = _position(session, name)
            scene.set_attrs(name, {COLLAPSED: True, ANCHOR: [position] if position else []})
        else:
            scene.set_attrs(name, {COLLAPSED: False, ANCHOR: []})

    def drop_hidden_from_selection() -> None:
        state = branches.state
        names = session.selection.names
        kept = [n for n in names if not any(a in state.hidden for a in [n, *scene.ancestors(n)])]
        if len(kept) != len(names):
            session.selection.set(kept)

    def collapse_branch(nodes: Any = None, collapsed: bool | None = None) -> list[str]:
        """Collapse what elements (default: the selection) link to, or expand it again.

        ``collapsed`` forces it; left out, it expands if every one is collapsed and collapses
        otherwise. Something another visible element still links to stays visible, and an element
        never hides itself through a loop. Returns the elements that changed."""
        names = with_branch(nodes)
        if collapsed is None:
            collapsed = not all(branches.is_collapsed(n) for n in names)
        changed = [n for n in names if branches.is_collapsed(n) != bool(collapsed)]
        for name in changed:
            set_collapsed(name, bool(collapsed))
        if collapsed:
            drop_hidden_from_selection()
        return changed

    def collapse_children(nodes: Any = None) -> list[str]:
        """Show what elements link to directly, each with its own branch collapsed. Returns those collapsed."""
        done: list[str] = []
        for name in with_branch(nodes):
            if branches.is_collapsed(name):
                set_collapsed(name, False)
            for child in branches.state.out.get(name, []):
                if branches.has_branch(child) and not branches.is_collapsed(child):
                    set_collapsed(child, True)
                    done.append(child)
        drop_hidden_from_selection()
        return done

    def expand_fully(nodes: Any = None) -> list[str]:
        """Expand elements and everything their branches lead to. Returns the elements expanded."""
        out = branches.state.out
        done: list[str] = []
        queue = list(with_branch(nodes))
        seen = set(queue)
        while queue:
            name = queue.pop(0)
            if branches.is_collapsed(name):
                set_collapsed(name, False)
                done.append(name)
            for target in out.get(name, []):
                if target not in seen:
                    seen.add(target)
                    queue.append(target)
        return done

    def folded(node: str) -> list[str]:
        """What an element's collapsed branch hides (empty when it is expanded)."""
        return branches.folded(scene.resolve(node))

    def reveal(node: str) -> list[str]:
        """Expand the collapsed branches that hide an element. Returns the elements expanded."""
        name = scene.resolve(node)
        done: list[str] = []
        for _ in range(len(scene.nodes) + 1):
            hidden = branches.hidden_by(name)
            if hidden is None:
                break
            root = branches.owner(hidden)
            if root is None or not branches.is_collapsed(root):
                break
            set_collapsed(root, False)
            done.append(root)
        return done

    def carry() -> None:
        """When a collapsed element moved, move what it hides by as much (inside the same undo step)."""
        state = branches.state
        stale = [n.name for n in scene.iter_nodes() if n.attrs.get(ANCHOR) and not n.attrs.get(COLLAPSED)]
        for name in stale:  # expanded some other way (undo, a script): forget the anchor
            scene.set_attr(name, ANCHOR, [])
        moved: list[tuple[str, float, float]] = []
        for root in state.collapsed:
            if not scene.has(root):
                continue
            position = _position(session, root)
            if position is None:
                continue
            anchor = scene.get_node(root).attrs.get(ANCHOR) or []
            if not anchor:
                scene.set_attr(root, ANCHOR, [position])
                continue
            dx, dy = position[0] - float(anchor[0][0]), position[1] - float(anchor[0][1])
            if abs(dx) > 1e-6 or abs(dy) > 1e-6:
                moved.append((root, dx, dy))
        if not moved:
            return
        carried: set[str] = set()
        for root, dx, dy in moved:
            ancestors = set(scene.ancestors(root))
            items = [n for n in scene.top_level(state.folded.get(root, []))
                     if n not in carried and n not in ancestors and root not in scene.ancestors(n)]
            for name in items:
                _move_by(scene, name, dx, dy)
            carried.update(items)
            carried.add(root)
        # Collapsed elements that moved (or rode along inside what moved) start from here.
        for root in state.collapsed:
            if scene.has(root) and (root in carried or carried & set(scene.ancestors(root))):
                position = _position(session, root)
                if position is not None:
                    scene.set_attr(root, ANCHOR, [position])

    ctx.track(session.commands.on_tidy(carry))
    ctx.track(session.context.provide("links.branch_selected", lambda: any(
        scene.has(n) and (branches.has_branch(n) or branches.is_collapsed(n)) for n in session.selection.names)))

    ctx.command("collapse_branch", collapse_branch, label=lambda nodes=None, collapsed=None: (
        "Expand branch" if collapsed is False else "Collapse branch"))
    ctx.command("collapse_children", collapse_children, label="Collapse children")
    ctx.command("expand_fully", expand_fully, label="Fully expand branch")
    ctx.command("reveal", reveal, label="Reveal")
    ctx.command("folded", folded, undoable=False, echo=False)
    return branches
