"""The Library Map's radial layout: pure Python, no Qt, so it is fast to test and to run on 5k boards.

**The tree.** :class:`LibraryTree` is a snapshot of the library (``build_tree`` reads it from a
store in a handful of queries): the bins in order, each bin's boards, each board's placements oldest
first, the first page of Unsorted and what every smart bin matches now.

**Positions follow the tree.** The root (the library, or the focused bin) sits at the centre and
each depth is a ring around it. Every node gets an angular slice of its parent's slice, sized by how
many visible leaves it holds, and sits in the middle of it, so a subtree never leaves its parent's
slice. A bin's boards stand in columns of up to ``MAX_ROWS`` boards going outwards (a column is one
leaf), so a bin holding hundreds of boards doesn't make its ring hundreds of boards around. Ring
radii grow outwards: each ring is at least a node apart from the one inside it (and its rows), and
big enough that its nodes fit their slices (the arc of a slice is at least the node's size plus a gap).

**Clones are placed once**, under the first of their placements (oldest first) that is shown. Their
other shown placements become ``clone`` edges, so the layout stays a tree.

**Folding.** A folded bin hides everything under it and reports how much (``Layout.hidden``).
Folds are stored as bin ids; a bin that starts folded (deeper than ``OPEN_DEPTH`` levels below the
root, and Unsorted) and was unfolded by hand is stored as ``OPEN_PREFIX + id``.

**Smart bins and Unsorted** sit on the outermost ring, so their dashed wires cross inward without
breaking up the hierarchy. A smart bin's wires go to the boards it matches (at most what the caller
gave, the rest is ``Layout.more``); a match that isn't shown wires to the nearest shown node holding
it (its folded bin, or Unsorted). Unfolded, Unsorted shows its first page of boards one ring further
out, with "+N more" for the rest.

**Pins and kept positions.** ``pinned`` (placed by hand, stored) and ``keep`` (positions already on
screen that should not move) override the computed ones. A node without one follows its nearest
pinned ancestor: it keeps its computed offset from it, so dragging a bin carries its subtree and a
newly revealed child appears around its parent wherever the parent is. With ``keep_parents`` a kept
position only holds while the node still hangs from the same parent (a board moved to another bin is
laid out again there). Laying out again (L) is the caller's job: it clears the pins.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

ROOT = "library"
UNSORTED = "unsorted"
OPEN_PREFIX = "open:"
OPEN_DEPTH = 2          # bins deeper than this (below the root) start folded
SMART_LIMIT = 50        # wires a smart bin (or Unsorted) draws at most
RING_GAP = 70.0         # between two rings, beyond the nodes' own sizes
NODE_GAP = 24.0         # between two nodes on a ring
ROW_GAP = 16.0          # between two rows of a bin's boards
LEAF_ROW = 8            # boards per row before a bin's boards take another row
MAX_ROWS = 5
DEFAULT_SIZES: dict[str, tuple[float, float]] = {
    "root": (150.0, 48.0), "bin": (150.0, 38.0), "smart": (150.0, 38.0), "unsorted": (150.0, 38.0),
    "board": (128.0, 100.0),
}

# Edge kinds: hierarchy (bin -> sub-bin, bin -> board: a placement; Unsorted -> board), a clone's
# extra placement, and a smart bin's match.
BIN_EDGE, PLACE_EDGE, UNSORTED_EDGE, CLONE_EDGE, SMART_EDGE = "bin", "place", "unsorted", "clone", "smart"
PLACEMENT_EDGES = (PLACE_EDGE, CLONE_EDGE)


@dataclass
class LibraryTree:
    """A snapshot of the library for the map."""

    bins: dict[str, dict[str, Any]] = field(default_factory=dict)  # id -> {"parent", "kind"}, in order
    boards_in: dict[str, list[str]] = field(default_factory=dict)  # bin -> boards, in order
    bins_of: dict[str, list[str]] = field(default_factory=dict)  # board -> bins, oldest placement first
    unsorted: list[str] = field(default_factory=list)  # the first page of Unsorted
    unsorted_total: int = 0
    smart: dict[str, tuple[list[str], int]] = field(default_factory=dict)  # smart bin -> (matches, total)
    sub_bins: dict[str | None, list[str]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.sub_bins:
            self.index()

    def index(self) -> None:
        """(Re)build ``sub_bins`` from ``bins``."""
        self.sub_bins = {}
        for bin_id, row in self.bins.items():
            parent = row.get("parent")
            self.sub_bins.setdefault(parent if parent in self.bins else None, []).append(bin_id)

    def kind(self, node: str) -> str:
        if node == ROOT:
            return "root"
        if node == UNSORTED:
            return "unsorted"
        if node in self.bins:
            return "smart" if self.bins[node].get("kind") == "smart" else "bin"
        return "board"

    def parent_of(self, bin_id: str) -> str | None:
        parent = self.bins.get(bin_id, {}).get("parent")
        return parent if parent in self.bins else None


@dataclass
class Edge:
    kind: str
    src: str
    dst: str


@dataclass
class Layout:
    positions: dict[str, tuple[float, float]]
    edges: list[Edge]
    root: str
    parent: dict[str, str]             # shown node -> its parent in the layout
    kinds: dict[str, str]              # shown node -> root, bin, smart, unsorted, board
    depth: dict[str, int]              # shown node -> its ring
    folded: set[str]                   # shown bins (and Unsorted) that are folded
    hidden: dict[str, int]             # folded node -> how many bins and boards it hides
    more: dict[str, int]               # smart bin / Unsorted -> matches beyond the wires drawn
    computed: dict[str, tuple[float, float]] = field(default_factory=dict)  # before pins
    radii: list[float] = field(default_factory=list)
    spans: dict[str, tuple[float, float]] = field(default_factory=dict)  # node -> its angular slice

    def children(self, node: str) -> list[str]:
        return [n for n, p in self.parent.items() if p == node]


def build_tree(store: Any, smart_matches: Callable[[str, int], tuple[list[str], int]] | None = None,
               unsorted_limit: int = SMART_LIMIT, smart_limit: int = SMART_LIMIT) -> LibraryTree:
    """Read a :class:`LibraryTree` from a ``LibraryStore`` (a few queries, whatever the size)."""
    conn = store.conn
    bins = {row["id"]: {"parent": row["parent"], "kind": row["kind"]} for row in store.bins()}
    boards_in: dict[str, list[str]] = {}
    for bin_id, board_id in conn.execute("SELECT bin_id, board_id FROM placements ORDER BY sort, rowid"):
        boards_in.setdefault(bin_id, []).append(board_id)
    bins_of: dict[str, list[str]] = {}
    for bin_id, board_id in conn.execute("SELECT bin_id, board_id FROM placements ORDER BY added, rowid"):
        bins_of.setdefault(board_id, []).append(bin_id)
    unsorted = [row["id"] for row in store.unsorted(limit=unsorted_limit, days=None)]
    total = store.unsorted_count(days=None)
    smart: dict[str, tuple[list[str], int]] = {}
    for bin_id, row in bins.items():
        if row["kind"] != "smart":
            continue
        matches: tuple[list[str], int] = ([], 0)
        if smart_matches is not None:
            try:
                ids, count = smart_matches(bin_id, smart_limit)
                matches = (list(ids)[:smart_limit], int(count))
            except Exception:  # noqa: BLE001 - a broken search draws no wires, never breaks the map
                matches = ([], 0)
        smart[bin_id] = matches
    return LibraryTree(bins=bins, boards_in=boards_in, bins_of=bins_of, unsorted=unsorted,
                       unsorted_total=total, smart=smart)


def is_folded(node: str, depth: int, stored: Iterable[str] | set[str]) -> bool:
    """Whether a shown bin (or Unsorted) at ``depth`` below the root is folded."""
    stored = stored if isinstance(stored, (set, frozenset)) else set(stored)
    if node in stored:
        return True
    if OPEN_PREFIX + node in stored:
        return False
    return node == UNSORTED or depth > OPEN_DEPTH


def fold_rows(node: str, depth: int, fold: bool) -> list[tuple[str, bool]]:
    """The ``(row, present)`` writes to ``map_folded`` that make ``node`` folded (or not)."""
    default = node == UNSORTED or depth > OPEN_DEPTH
    return [(node, fold), (OPEN_PREFIX + node, not fold and default)]


def leaf_rows(count: int) -> int:
    """How many rows (outwards) a bin's ``count`` boards stand in."""
    return max(1, min(MAX_ROWS, math.ceil(count / LEAF_ROW)))


def _size(sizes: Mapping[str, tuple[float, float]] | None, node: str, kind: str) -> float:
    w, h = (sizes or {}).get(node) or (sizes or {}).get(kind) or DEFAULT_SIZES[kind]
    return max(w, h)


def layout(tree: LibraryTree, sizes: Mapping[str, tuple[float, float]] | None = None,
           folded: Iterable[str] = (), focus: str | None = None,
           pinned: Mapping[str, tuple[float, float]] | None = None,
           keep: Mapping[str, tuple[float, float]] | None = None,
           keep_parents: Mapping[str, str] | None = None) -> Layout:
    """Lay the tree out around ``focus`` (a bin; None: the whole library). See the module docstring."""
    stored = set(folded)
    root = focus if focus in tree.bins and tree.kind(focus) == "bin" else ROOT
    kinds: dict[str, str] = {root: "root"}
    parent: dict[str, str] = {}
    depth: dict[str, int] = {root: 0}
    order: list[str] = [root]          # parents before children
    children: dict[str, list[str]] = {root: []}
    folded_shown: set[str] = set()
    hidden: dict[str, int] = {}
    more: dict[str, int] = {}
    edges: list[Edge] = []

    def add(node: str, under: str, kind: str, edge: str) -> None:
        kinds[node] = kind
        parent[node] = under
        depth[node] = depth[under] + 1
        children.setdefault(under, []).append(node)
        children.setdefault(node, [])
        order.append(node)
        edges.append(Edge(edge, under, node))

    # 1. The bins shown, breadth first; which are open (their contents shown).
    open_bins: list[str] = [root] if root != ROOT else []
    queue = [root]
    i = 0
    while i < len(queue):
        node = queue[i]
        i += 1
        for sub in tree.sub_bins.get(node if node != ROOT else None, []):
            kind = tree.kind(sub)
            add(sub, node, kind, BIN_EDGE)
            if kind == "smart":
                continue
            if is_folded(sub, depth[sub], stored):
                folded_shown.add(sub)
                hidden[sub] = _hidden_count(tree, sub)
            else:
                open_bins.append(sub)
                queue.append(sub)
    if root == ROOT:
        add(UNSORTED, root, "unsorted", BIN_EDGE)
        if is_folded(UNSORTED, 1, stored):
            folded_shown.add(UNSORTED)
            hidden[UNSORTED] = tree.unsorted_total
    open_set = set(open_bins)

    # 2. Boards: each under the first of its shown placements; the other shown ones are clones.
    primary: dict[str, str] = {}
    for bin_id in open_bins:
        for board in tree.boards_in.get(bin_id, ()):
            home = primary.get(board)
            if home is None:
                home = next((b for b in tree.bins_of.get(board, (bin_id,)) if b in open_set), bin_id)
                primary[board] = home
            if home == bin_id:
                add(board, bin_id, "board", PLACE_EDGE)
    for bin_id in open_bins:
        for board in tree.boards_in.get(bin_id, ()):
            if primary.get(board) != bin_id:
                edges.append(Edge(CLONE_EDGE, bin_id, board))
    if root == ROOT and UNSORTED not in folded_shown:
        for board in tree.unsorted:
            if board not in kinds:
                add(board, UNSORTED, "board", UNSORTED_EDGE)
        if tree.unsorted_total > len(tree.unsorted):
            more[UNSORTED] = tree.unsorted_total - len(tree.unsorted)

    # 3. Smart wires, to each match or the nearest shown node holding it.
    unsorted_set = set(tree.unsorted)
    for smart_id in (n for n in order if kinds[n] == "smart"):
        ids, total = tree.smart.get(smart_id, ([], 0))
        if total > len(ids):
            more[smart_id] = total - len(ids)
        seen: set[str] = set()
        for board in ids:
            target = _shown_holder(tree, board, kinds, unsorted_set)
            if target is not None and target not in seen:
                seen.add(target)
                edges.append(Edge(SMART_EDGE, smart_id, target))

    # 4. Rings: the hierarchy's depth; smart bins and Unsorted on the outermost ring, Unsorted's
    # boards one further out.
    outer = [n for n in order if kinds[n] in ("smart", "unsorted")]
    if outer:
        inner_max = max((d for n, d in depth.items()
                         if kinds[n] not in ("smart", "unsorted") and parent.get(n) != UNSORTED), default=0)
        ring_outer = max([inner_max + 1] + [depth[n] for n in outer])
        for n in outer:
            depth[n] = ring_outer
        for n in children.get(UNSORTED, ()):
            depth[n] = ring_outer + 1

    # 5. Angular slices by visible leaf weight (children before parents for the weights). A bin's
    # boards stand in columns of up to ``rows`` (outwards), so a full bin doesn't blow up its ring.
    columns: dict[str, list[list[str]]] = {}
    row_of: dict[str, int] = {}
    for node in order:
        boards = [k for k in children.get(node, ()) if kinds[k] == "board"]
        if boards:
            rows = leaf_rows(len(boards))
            columns[node] = [boards[i:i + rows] for i in range(0, len(boards), rows)]
            for i, board in enumerate(boards):
                row_of[board] = i % rows
    weight: dict[str, float] = {}
    for node in reversed(order):
        kids = [k for k in children.get(node, ()) if kinds[k] != "board"]
        weight[node] = max(1.0, sum(weight[k] for k in kids) + len(columns.get(node, ())))
    if UNSORTED in weight and root == ROOT:
        # Unsorted's boards are on the outermost rings, where there is room: it takes at most a
        # quarter of the circle, so the bins keep theirs.
        others = sum(weight[k] for k in children[root] if k != UNSORTED)
        weight[UNSORTED] = max(1.0, min(weight[UNSORTED], others / 3))
    span: dict[str, tuple[float, float]] = {root: (-math.pi / 2, 1.5 * math.pi)}
    for node in order:
        units: list[tuple[list[str], float]] = [([k], weight[k]) for k in children.get(node, ())
                                                if kinds[k] != "board"]
        units += [(column, 1.0) for column in columns.get(node, ())]
        if not units:
            continue
        start, end = span[node]
        total = sum(w for _, w in units)
        at = start
        for members, w in units:
            share = (end - start) * w / total
            for member in members:
                span[member] = (at, at + share)
            at += share

    # 6. Radii: a ring clears the ring inside (and its rows), and every node fits its slice's arc.
    rings = max(depth.values())
    extent = [0.0] * (rings + 1)
    deep = [0] * (rings + 1)  # extra rows on a ring
    need = [0.0] * (rings + 1)
    for node in order:
        d = depth[node]
        size = _size(sizes, node, kinds[node])
        extent[d] = max(extent[d], size)
        deep[d] = max(deep[d], row_of.get(node, 0))
        if d:
            a, b = span[node]
            need[d] = max(need[d], (size + NODE_GAP) / max(b - a, 1e-6))
    radii = [0.0] * (rings + 1)
    for d in range(1, rings + 1):
        inside = radii[d - 1] + deep[d - 1] * (extent[d - 1] + ROW_GAP)
        radii[d] = max(inside + (extent[d - 1] + extent[d]) / 2 + RING_GAP, need[d])

    computed: dict[str, tuple[float, float]] = {root: (0.0, 0.0)}
    for node in order[1:]:
        a, b = span[node]
        angle = (a + b) / 2
        d = depth[node]
        r = radii[d] + row_of.get(node, 0) * (extent[d] + ROW_GAP)
        computed[node] = (r * math.cos(angle), r * math.sin(angle))

    # 7. Pins, then kept positions; the rest follow their nearest fixed ancestor.
    positions: dict[str, tuple[float, float]] = {}
    fixed = {n: pos for n, pos in (keep or {}).items()
             if keep_parents is None or keep_parents.get(n) == parent.get(n)}
    fixed.update(pinned or {})
    for node in order:
        if node in fixed:
            positions[node] = (float(fixed[node][0]), float(fixed[node][1]))
            continue
        up = parent.get(node)
        if up is None:
            positions[node] = computed[node]
            continue
        px, py = positions[up]
        cx, cy = computed[up]
        x, y = computed[node]
        positions[node] = (px + x - cx, py + y - cy)

    return Layout(positions=positions, edges=edges, root=root, parent=parent, kinds=kinds, depth=depth,
                  folded=folded_shown, hidden=hidden, more=more, computed=computed, radii=radii, spans=span)


def _hidden_count(tree: LibraryTree, bin_id: str) -> int:
    """The bins under a folded bin and the distinct boards filed anywhere in it."""
    boards: set[str] = set()
    bins = 0
    stack = [bin_id]
    while stack:
        node = stack.pop()
        boards.update(tree.boards_in.get(node, ()))
        subs = tree.sub_bins.get(node, [])
        bins += len(subs)
        stack.extend(subs)
    return bins + len(boards)


def _shown_holder(tree: LibraryTree, board: str, kinds: Mapping[str, str], unsorted: set[str]) -> str | None:
    """The board itself if shown, else the nearest shown bin holding it (or Unsorted)."""
    if board in kinds:
        return board
    places = tree.bins_of.get(board)
    if not places:
        return UNSORTED if UNSORTED in kinds else None
    for bin_id in places:
        node: str | None = bin_id
        while node is not None:
            if node in kinds:
                return node
            node = tree.parent_of(node)
    return None
