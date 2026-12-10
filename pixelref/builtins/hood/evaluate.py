"""Connections and the evaluator that keeps driven values up to date.

A connection is an ``attr_connection`` data node: ``source`` + ``source_plug`` drive ``target`` +
``target_plug`` (node ids, so renames never break it). Being nodes, connections are saved, undone,
copied and merged like everything else.

The evaluator listens to the scene's ``node.attr_changed`` events and only *collects* what changed
(a set of (node id, attribute) pairs). It writes nothing from inside the event: ``flush`` does
that, at the end of every command (a tidy hook, so the driven values land in the same undo step as
the edit that caused them), after loads and undo, and, in the app, once per frame during live
edits. A flush visits the dirty plugs in dependency order (a rank per plug from a topological sort
of the connection graph), converts each value, and writes only the targets whose value differs.
With no connections and no utility nodes the event handler returns at once.

Attributes a connection drives are guarded: a direct write that would change them raises a
``SceneError`` naming the driver (``scene.attr_guards``); the evaluator's own writes pass.
"""

from __future__ import annotations

import heapq
from dataclasses import dataclass, field
from typing import Any, Callable

from pixelref.plugin_api import Attr, NodeType, SceneError, differs, perf

from . import plugs as P
from .utility import UTILITY_NAMES, evaluate as evaluate_utility, inputs_of

CONNECTION = "attr_connection"
# Attributes of a node (and of its ancestors) its computed world_* / bounds values depend on.
DEPENDS = frozenset({"translate", "rotate", "scale", "pivot", "visibility", "opacity", "locked"})
MAX_STEPS = 200_000

CONNECTION_TYPE = NodeType(
    name=CONNECTION,
    inherits="dg_node",
    label="Connection",
    attrs=(
        Attr("source", "node_ref", "", group="Connection", doc="The node whose plug drives"),
        Attr("source_plug", "string", "", group="Connection", doc="The driving plug's path (opacity, translate.x…)"),
        Attr("target", "node_ref", "", group="Connection", doc="The driven node"),
        Attr("target_plug", "string", "", group="Connection", doc="The driven plug's path"),
        Attr("enabled", "bool", True, group="Connection", doc="Off: the target keeps its value and can be edited"),
    ),
    doc="A live attribute connection: the source plug drives the target plug (Node Editor)",
)


@dataclass
class Conn:
    name: str
    source: str  # node id
    source_plug: str
    target: str
    target_plug: str
    enabled: bool
    skey: str = ""
    ssub: tuple[str, ...] = ()
    tkey: str = ""
    tsub: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        self.skey, self.ssub = P.split(self.source_plug)
        self.tkey, self.tsub = P.split(self.target_plug)


@dataclass
class Index:
    conns: list[Conn] = field(default_factory=list)
    names: set[str] = field(default_factory=set)
    by_source: dict[tuple[str, str], list[Conn]] = field(default_factory=dict)
    by_target: dict[tuple[str, str], list[Conn]] = field(default_factory=dict)  # (id, key) -> conns
    computed: list[Conn] = field(default_factory=list)
    utilities: set[str] = field(default_factory=set)  # utility node ids in the scene
    rank: dict[tuple[str, str], int] = field(default_factory=dict)
    cyclic: set[tuple[str, str]] = field(default_factory=set)


def _edges(index: Index, scene: Any) -> dict[tuple[str, str], set[tuple[str, str]]]:
    """Plug graph: connections, plus each utility node's inputs → outputs."""
    graph: dict[tuple[str, str], set[tuple[str, str]]] = {}
    for conn in index.conns:
        graph.setdefault((conn.source, conn.skey), set()).add((conn.target, conn.tkey))
    for uid in index.utilities:
        name = scene.name_of_id(uid)
        if name is None:
            continue
        node = scene.nodes[name]
        ins = inputs_of(node.node_type)
        outs = [k for k in node.attrs if k not in ins]
        for i in ins:
            for o in outs:
                graph.setdefault((uid, i), set()).add((uid, o))
    return graph


def _ranks(graph: dict[tuple[str, str], set[tuple[str, str]]]) -> tuple[dict[tuple[str, str], int], set]:
    indeg: dict[tuple[str, str], int] = {}
    for src, targets in graph.items():
        indeg.setdefault(src, 0)
        for t in targets:
            indeg[t] = indeg.get(t, 0) + 1
    rank: dict[tuple[str, str], int] = {}
    frontier = [k for k, d in indeg.items() if d == 0]
    level = 0
    while frontier:
        nxt = []
        for k in frontier:
            rank[k] = level
            for t in graph.get(k, ()):
                indeg[t] -= 1
                if indeg[t] == 0:
                    nxt.append(t)
        frontier = nxt
        level += 1
    cyclic = {k for k in indeg if k not in rank}
    for k in cyclic:
        rank[k] = level
    return rank, cyclic


class Evaluator:
    def __init__(self, session: Any) -> None:
        self.session = session
        self.scene = session.scene
        self._index: Index | None = None
        self._dirty: set[tuple[str, str]] = set()
        self._writing = 0
        self._flushing = False
        self.errors: dict[str, str] = {}  # connection name -> why it couldn't write
        self.write_count = 0
        self.listeners: list[Callable[[set[str]], None]] = []  # called with the node names written

    # ---- Index ----------------------------------------------------------------------------

    def invalidate(self) -> None:
        self._index = None

    def index(self) -> Index:
        if self._index is not None:
            return self._index
        scene = self.scene
        index = Index()
        for node in scene.iter_nodes():
            kind = node.node_type
            if kind == CONNECTION:
                a = node.attrs
                conn = Conn(node.name, str(a.get("source") or ""), str(a.get("source_plug") or ""),
                            str(a.get("target") or ""), str(a.get("target_plug") or ""), bool(a.get("enabled", True)))
                index.conns.append(conn)
                index.names.add(node.name)
            elif kind in UTILITY_NAMES:
                index.utilities.add(node.id)
        for conn in index.conns:
            if not conn.enabled:
                continue
            index.by_source.setdefault((conn.source, conn.skey), []).append(conn)
            index.by_target.setdefault((conn.target, conn.tkey), []).append(conn)
            source_name = scene.name_of_id(conn.source)
            if source_name is not None:
                spec = scene.attr_spec(scene.nodes[source_name], conn.skey)
                if spec is not None and spec.computed:
                    index.computed.append(conn)
        index.rank, index.cyclic = _ranks(_edges(index, scene))
        self._index = index
        return index

    # ---- Events ---------------------------------------------------------------------------

    def on_attr_changed(self, event: Any) -> None:
        payload = event.payload
        name = payload.get("name")
        node = self.scene.nodes.get(name)
        if node is None:
            return
        kind = node.node_type
        if kind == CONNECTION:
            self._index = None
            self._dirty.add((node.id, "__connection__"))
            return
        attr = payload.get("attr")
        if kind in UTILITY_NAMES:
            self._dirty.add((node.id, attr))
            return
        index = self._index if self._index is not None else (self.index() if self._has_any() else None)
        if index is None:
            return
        key = (node.id, attr)
        if key in index.by_source:
            self._dirty.add(key)
        if index.computed:
            self._dirty_computed(index, name, attr)

    def _has_any(self) -> bool:
        """Cheap test before building an index: any connection or utility node at all?"""
        if self._known_empty_revision == self.scene.structure_revision:
            return False
        for node in self.scene.nodes.values():
            if node.node_type == CONNECTION or node.node_type in UTILITY_NAMES:
                return True
        self._known_empty_revision = self.scene.structure_revision
        return False

    _known_empty_revision = -1

    def _dirty_computed(self, index: Index, name: str, attr: str) -> None:
        scene = self.scene
        relevant = attr in DEPENDS
        for conn in index.computed:
            source = scene.name_of_id(conn.source)
            if source is None:
                continue
            if source == name:
                self._dirty.add((conn.source, conn.skey))
            elif relevant and source in scene.nodes and name in scene.ancestors(source):
                self._dirty.add((conn.source, conn.skey))
            elif conn.skey in ("local_bounds", "world_bounds") and name in scene.nodes and source in scene.ancestors(name):
                self._dirty.add((conn.source, conn.skey))

    def on_structure(self, event: Any) -> None:
        """Nodes created, deleted, renamed or moved: connections may have changed."""
        kind = event.event_type
        if kind == "node.created":
            node_type = (event.payload.get("node") or {}).get("type")
            if node_type == CONNECTION or node_type in UTILITY_NAMES:
                self._index = None
                self._known_empty_revision = -1
            return
        if kind == "node.reparented":
            if self._index is not None and self._index.computed:
                for conn in self._index.computed:
                    self._dirty.add((conn.source, conn.skey))
            return
        self._index = None  # deleted / renamed / loaded / cleared

    # ---- Guard ----------------------------------------------------------------------------

    def guard(self, node: Any, key: str, value: Any) -> None:
        if self._writing or node.node_type == CONNECTION:
            return
        if self._index is None and not self._has_any():
            return
        drivers = self.index().by_target.get((node.id, key))
        if not drivers:
            return
        spec = self.scene.attr_spec(node, key)
        current = node.attrs.get(key, spec.default_value() if spec is not None else None)
        for conn in drivers:
            try:
                old = P.extract(self.session, node.name, key, conn.tsub, current, spec)
                new = P.extract(self.session, node.name, key, conn.tsub, value, spec)
            except SceneError:
                continue
            if differs(old, new, 1e-9):
                raise SceneError(f"'{node.name}.{conn.target_plug}' is driven by {self.describe_source(conn)}: "
                                 "break the connection first (Node Editor, or hood.disconnect)")

    def describe_source(self, conn: Conn) -> str:
        name = self.scene.name_of_id(conn.source)
        return f"'{name}.{conn.source_plug}'" if name else "a deleted node"

    # ---- Queries --------------------------------------------------------------------------

    def driver(self, name: str, path: str) -> Conn | None:
        """The connection driving a plug (or a part of it, or a whole it is part of)."""
        node = self.scene.get_node(name)
        key, sub = P.split(path)
        for conn in self.index().by_target.get((node.id, key), ()):
            if not conn.tsub or not sub or conn.tsub == sub:
                return conn
        return None

    def driven_keys(self, name: str) -> set[str]:
        node = self.scene.nodes.get(name)
        if node is None:
            return set()
        if self._index is None and not self._has_any():
            return set()
        return {key for (uid, key) in self.index().by_target if uid == node.id}

    def connections_of(self, name: str) -> list[Conn]:
        node_id = self.scene.get_node(name).id
        return [c for c in self.index().conns if node_id in (c.source, c.target)]

    # ---- Evaluation -----------------------------------------------------------------------

    def mark_all(self) -> None:
        index = self.index()
        for conn in index.conns:
            if conn.enabled:
                self._dirty.add((conn.source, conn.skey))
        for uid in index.utilities:
            name = self.scene.name_of_id(uid)
            if name is not None:
                for key in inputs_of(self.scene.nodes[name].node_type)[:1]:
                    self._dirty.add((uid, key))

    def mark(self, name: str, key: str) -> None:
        node = self.scene.nodes.get(name)
        if node is not None:
            self._dirty.add((node.id, key))

    @property
    def pending(self) -> bool:
        return bool(self._dirty)

    def flush(self) -> set[str]:
        """Write every value the dirty plugs drive, in dependency order. Returns the names written."""
        if self._flushing or not self._dirty:
            return set()
        self._flushing = True
        written: set[str] = set()
        try:
            with perf.span("hood.flush"):
                self._run(written)
        finally:
            self._flushing = False
        if written:
            for listener in list(self.listeners):
                listener(written)
        return written

    def _run(self, written: set[str]) -> None:
        scene = self.scene
        heap: list[tuple[int, int, str, str]] = []
        queued: set[tuple[str, str]] = set()
        counter = 0
        steps = 0
        while True:
            if self._dirty:
                index = self.index()
                for item in self._dirty:
                    if item[1] == "__connection__" or item in queued:
                        continue
                    queued.add(item)
                    counter += 1
                    heapq.heappush(heap, (index.rank.get(item, 0), counter, item[0], item[1]))
                self._dirty.clear()
            if not heap:
                break
            steps += 1
            if steps > MAX_STEPS:
                heap.clear()
                break
            _rank, _n, uid, key = heapq.heappop(heap)
            queued.discard((uid, key))
            name = scene.name_of_id(uid)
            if name is None:
                continue
            node = scene.nodes[name]
            if node.node_type in UTILITY_NAMES and key in inputs_of(node.node_type):
                self._compute_utility(node, written)
            for conn in self.index().by_source.get((uid, key), ()):
                self._propagate(conn, written)

    def _compute_utility(self, node: Any, written: set[str]) -> None:
        outputs = evaluate_utility(node.node_type, node.attrs)
        for key, value in (outputs or {}).items():
            spec = self.scene.attr_spec(node, key)
            if spec is None:
                continue
            try:
                value = P.validate_for(spec, value)
            except SceneError:
                continue
            if differs(node.attrs.get(key), value, 1e-12):
                self.scene.set_attr(node.name, key, value, strict=False)
                self.write_count += 1
                written.add(node.name)

    def _propagate(self, conn: Conn, written: set[str]) -> None:
        scene = self.scene
        session = self.session
        source = scene.name_of_id(conn.source)
        target = scene.name_of_id(conn.target)
        if source is None or target is None:
            return
        try:
            sspec = P.plug_spec(session, source, conn.source_plug)
            tspec = P.plug_spec(session, target, conn.target_plug)
            fn, reason = P.converter(sspec.attr, tspec.attr)
            if fn is None:
                raise SceneError(reason)
            part = P.validate_for(tspec.attr, fn(P.read(session, source, conn.source_plug)))
            live = P.live_plug(session, target, conn.target_plug)
            if live is not None:
                if differs(live.read(target), part, 1e-9):
                    live.write(target, part)
                    self.write_count += 1
                self.errors.pop(conn.name, None)
                return
            node = scene.nodes[target]
            key_spec = scene.attr_spec(node, conn.tkey)
            whole = P.whole_value(session, target, conn.tkey)
            new = P.inject(session, target, conn.tkey, conn.tsub, whole, part, key_spec)
            if not differs(whole, new, 1e-9):
                self.errors.pop(conn.name, None)
                return
            self._writing += 1
            try:
                scene.set_attr(target, conn.tkey, new)
            finally:
                self._writing -= 1
            self.write_count += 1
            written.add(target)
            self.errors.pop(conn.name, None)
        except SceneError as exc:
            self.errors[conn.name] = str(exc)

    def evaluate_all(self) -> set[str]:
        self.mark_all()
        return self.flush()

    # ---- Cycles ---------------------------------------------------------------------------

    def path_between(self, start: tuple[str, str], goal: tuple[str, str]) -> list[tuple[str, str]] | None:
        """A path start → … → goal in the plug graph (None: unreachable)."""
        graph = _edges(self.index(), self.scene)
        previous: dict[tuple[str, str], tuple[str, str] | None] = {start: None}
        frontier = [start]
        while frontier:
            nxt = []
            for item in frontier:
                if item == goal:
                    path = [item]
                    while previous[path[-1]] is not None:
                        path.append(previous[path[-1]])  # type: ignore[arg-type]
                    return list(reversed(path))
                for t in graph.get(item, ()):
                    if t not in previous:
                        previous[t] = item
                        nxt.append(t)
            frontier = nxt
        return None
