"""What the Node Editor shows: the graph set, and the nodes, wires and stubs derived from it.

The editor never mirrors the whole board by itself. It shows an explicit **graph set**: the ids of
the nodes the user put there (Graph selected, Add selected, Inputs/Outputs, Show all, Tab-create,
expanding a stub or a container, or Follow selection). Everything else is derived:

* **Wires** draw only when both ends are shown. A connection to a node outside the set is a
  **stub** on the port with a count; expanding the stub adds those nodes. Nothing hides silently.
* ``attr_connection`` nodes are never nodes: they are the wires. ``link`` elements are nodes (they
  are things on the board); their ends are reference wires.
* **Facet** nodes (each effect of a stack, an image's colour transform) follow their owner.
* A **container** (group, sub-canvas…) in the set shows collapsed unless expanded: its members
  are hidden and their wires end on the container instead. **Diving** into a container shows only
  what is inside it (breadcrumbs go back out).
* **Filters** hide categories of nodes and kinds of wires; they never change the set.

The state (set, positions, display levels, filters, expanded containers, scope) is view state:
saved with the board (scene plugin data ``hood``), never an undo step. This module is headless.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from pixelref.plugin_api.contracts import PlugSpec

from . import plugs as P
from .evaluate import CONNECTION
from .facets import COLOUR_ATTRS, facet_plug_paths
from .utility import UTILITY_NAMES

KEY = "hood"
CATEGORIES = ("board", "data", "utility", "effects", "colour")
WIRES = ("connections", "references", "hierarchy")
DEFAULT_FILTERS = {"board": True, "data": True, "utility": True, "effects": True, "colour": True,
                   "connections": True, "references": False, "hierarchy": False}
LARGE = 150  # graphing more than this asks first


@dataclass
class VNode:
    key: str  # a node id, or "<owner id>|<facet key>"
    owner: str  # the real node's id
    name: str  # the real node's name
    title: str
    type_label: str
    category: str  # board, container, data, utility, time, effect, colour, link
    plugs: list[PlugSpec]
    facet: str = ""
    container: bool = False
    hidden_children: int = 0
    parent_key: str = ""


@dataclass
class VEdge:
    kind: str  # conn, ref, chain, hier
    src: str
    src_plug: str
    dst: str
    dst_plug: str
    conn: str = ""
    enabled: bool = True
    error: str = ""
    label: str = ""

    @property
    def key(self) -> str:
        return f"{self.kind}:{self.conn or ''}:{self.src}.{self.src_plug}>{self.dst}.{self.dst_plug}"


@dataclass
class Stub:
    node: str
    plug: str
    side: str  # "in": something outside drives / feeds this plug; "out": it drives something outside
    others: list[str] = field(default_factory=list)  # node ids outside the graph


@dataclass
class GraphState:
    members: list[str] = field(default_factory=list)
    positions: dict[str, list[float]] = field(default_factory=dict)
    levels: dict[str, int] = field(default_factory=dict)
    expanded: list[str] = field(default_factory=list)
    filters: dict[str, bool] = field(default_factory=lambda: dict(DEFAULT_FILTERS))
    follow: bool = False
    scope: str = ""
    bookmarks: dict[str, dict[str, Any]] = field(default_factory=dict)
    # Compound plugs (translate, color, crop…) shown expanded into components, per node key.
    compounds: dict[str, list[str]] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {"members": list(self.members), "positions": {k: [round(v[0], 1), round(v[1], 1)]
                                                             for k, v in self.positions.items()},
                "levels": dict(self.levels), "expanded": list(self.expanded), "filters": dict(self.filters),
                "follow": self.follow, "scope": self.scope, "bookmarks": dict(self.bookmarks),
                "compounds": {k: list(v) for k, v in self.compounds.items() if v}}

    @classmethod
    def from_dict(cls, data: Any) -> "GraphState":
        state = cls()
        if not isinstance(data, dict):
            return state
        state.members = [str(m) for m in data.get("members") or [] if isinstance(m, str)]
        state.positions = {str(k): [float(v[0]), float(v[1])] for k, v in (data.get("positions") or {}).items()
                           if isinstance(v, (list, tuple)) and len(v) == 2}
        state.levels = {str(k): int(v) for k, v in (data.get("levels") or {}).items() if v in (1, 2, 3)}
        state.expanded = [str(m) for m in data.get("expanded") or []]
        state.filters = {**DEFAULT_FILTERS, **{k: bool(v) for k, v in (data.get("filters") or {}).items()
                                               if k in DEFAULT_FILTERS}}
        state.follow = bool(data.get("follow", False))
        state.scope = str(data.get("scope") or "")
        state.bookmarks = dict(data.get("bookmarks") or {})
        state.compounds = {str(k): [str(a) for a in v] for k, v in (data.get("compounds") or {}).items()
                           if isinstance(v, list) and v}
        return state

    def snapshot(self) -> dict[str, Any]:
        """What a bookmark keeps."""
        return {"members": list(self.members), "positions": dict(self.positions), "levels": dict(self.levels),
                "expanded": list(self.expanded), "scope": self.scope,
                "compounds": {k: list(v) for k, v in self.compounds.items() if v}}

    def restore(self, data: dict[str, Any]) -> None:
        other = GraphState.from_dict({**self.to_dict(), **data})
        self.members, self.positions, self.levels = other.members, other.positions, other.levels
        self.expanded, self.scope = other.expanded, other.scope
        self.compounds = other.compounds


def category_of(session: Any, node: Any) -> str:
    kind = node.node_type
    if kind == "time":
        return "time"
    if kind in UTILITY_NAMES:
        return "utility"
    if kind == "link":
        return "link"
    types = session.types
    if kind not in types:
        return "data"
    category = types.category(kind)
    if category == "container":
        return "container"
    if category == "dg":
        return "data"
    return "board"


def filter_group(category: str) -> str:
    """The filter switch a node category answers to."""
    return {"board": "board", "container": "board", "link": "board", "data": "data", "utility": "utility",
            "time": "utility", "effect": "effects", "colour": "colour"}.get(category, "board")


@dataclass
class Graph:
    nodes: dict[str, VNode] = field(default_factory=dict)
    edges: list[VEdge] = field(default_factory=list)
    stubs: list[Stub] = field(default_factory=list)
    scope_path: list[tuple[str, str]] = field(default_factory=list)  # [(id, name)] outermost first


class GraphModel:
    """Builds the visible graph from a ``GraphState`` and the scene."""

    def __init__(self, session: Any, hood: Any) -> None:
        self.session = session
        self.hood = hood
        self.state = GraphState()

    # ---- Population -----------------------------------------------------------------------

    @property
    def scene(self) -> Any:
        return self.session.scene

    def ids(self, names: list[str]) -> list[str]:
        scene = self.scene
        return [scene.nodes[n].id for n in names if n in scene.nodes and scene.nodes[n].node_type != CONNECTION]

    def graphable(self) -> list[str]:
        return [n.id for n in self.scene.iter_nodes() if n.node_type != CONNECTION]

    def set_members(self, ids: list[str]) -> None:
        self.state.members = list(dict.fromkeys(ids))

    def add(self, ids: list[str]) -> list[str]:
        added = [i for i in ids if i not in self.state.members]
        self.state.members.extend(dict.fromkeys(added))
        return added

    def remove(self, ids: list[str]) -> None:
        gone = set(ids)
        self.state.members = [m for m in self.state.members if m not in gone]

    def neighbours(self, ids: list[str], direction: str = "both") -> list[str]:
        """Nodes wired to ``ids``: upstream ("in"), downstream ("out") or both; references count."""
        scene = self.scene
        wanted = set(ids)
        found: list[str] = []
        for conn in self.hood.evaluator.index().conns:
            if direction in ("in", "both") and conn.target in wanted:
                found.append(conn.source)
            if direction in ("out", "both") and conn.source in wanted:
                found.append(conn.target)
        for uid in ids:
            name = scene.name_of_id(uid)
            if name is None:
                continue
            if direction in ("in", "both"):
                found.extend(self._refs_of(name))
            if direction in ("out", "both"):
                found.extend(self._referrers(uid))
        return [f for f in dict.fromkeys(found) if scene.name_of_id(f) and f not in wanted]

    def _refs_of(self, name: str) -> list[str]:
        node = self.scene.nodes[name]
        out = []
        for key, spec in P.node_specs(self.session, name).items():
            if spec.type == "node_ref" and node.attrs.get(key):
                out.append(str(node.attrs[key]))
            elif spec.type == "node_refs":
                out.extend(str(v) for v in node.attrs.get(key) or [])
        return out

    def _referrers(self, uid: str) -> list[str]:
        out = []
        for node in self.scene.iter_nodes():
            if node.node_type == CONNECTION:
                continue
            for key, value in node.attrs.items():
                if value == uid or (isinstance(value, list) and uid in value):
                    spec = self.scene.attr_spec(node, key)
                    if spec is not None and spec.type in ("node_ref", "node_refs"):
                        out.append(node.id)
                        break
        return out

    def follow_selection(self) -> None:
        ids = self.ids(self.session.selection.names)
        self.set_members(ids + self.neighbours(ids))

    def expand(self, uid: str) -> None:
        name = self.scene.name_of_id(uid)
        if name is None:
            return
        if uid not in self.state.expanded:
            self.state.expanded.append(uid)
        self.add(self.ids(self.scene.get_node(name).children))

    def collapse(self, uid: str) -> None:
        self.state.expanded = [e for e in self.state.expanded if e != uid]

    def dive(self, uid: str) -> None:
        name = self.scene.name_of_id(uid)
        if name is None:
            return
        self.state.scope = uid
        self.add([uid])
        if uid not in self.state.expanded:
            self.state.expanded.append(uid)
        self.add(self.ids(self.scene.get_node(name).children))

    def up(self) -> None:
        name = self.scene.name_of_id(self.state.scope) if self.state.scope else None
        parent = self.scene.get_node(name).parent if name else None
        self.state.scope = self.scene.get_node(parent).id if parent else ""

    def prune(self) -> None:
        """Forget members, positions and the scope of nodes that no longer exist."""
        scene = self.scene
        self.state.members = [m for m in self.state.members if scene.name_of_id(m)]
        alive = set(self.state.members)
        self.state.positions = {k: v for k, v in self.state.positions.items() if k.split("|", 1)[0] in alive}
        self.state.compounds = {k: v for k, v in self.state.compounds.items() if k.split("|", 1)[0] in alive and v}
        if self.state.scope and not scene.name_of_id(self.state.scope):
            self.state.scope = ""

    # ---- Building -------------------------------------------------------------------------

    def build(self) -> Graph:
        session, scene, state = self.session, self.scene, self.state
        graph = Graph()
        filters = state.filters
        members = [m for m in state.members if scene.name_of_id(m)]
        member_set = set(members)
        scope_name = scene.name_of_id(state.scope) if state.scope else None
        if scope_name is not None:
            chain = [scope_name, *scene.ancestors(scope_name)]
            graph.scope_path = [(scene.get_node(n).id, n) for n in reversed(chain)]
        expanded = set(state.expanded)

        # Which key each member shows as: itself, or the collapsed container holding it.
        shown_as: dict[str, str] = {}
        for uid in members:
            name = scene.name_of_id(uid)
            node = scene.nodes[name]
            if node.node_type == CONNECTION:
                continue
            ancestors = scene.ancestors(name)
            if scope_name is not None and name != scope_name and scope_name not in ancestors:
                continue
            if scope_name is not None and name == scope_name:
                continue  # the scope is the breadcrumb, not a node
            if not filters.get(filter_group(category_of(session, node)), True):
                continue
            target = uid
            for ancestor in reversed(ancestors):  # outermost first
                if scope_name is not None and (ancestor == scope_name or ancestor in scene.ancestors(scope_name)):
                    continue
                aid = scene.nodes[ancestor].id
                if aid in member_set and aid not in expanded:
                    target = aid
                    break
            shown_as[uid] = target

        shown = set(shown_as.values())
        for uid in shown:
            name = scene.name_of_id(uid)
            node = scene.nodes[name]
            category = category_of(session, node)
            plugs = P.plugs(session, name)
            container = category == "container" or bool(node.children)
            hidden = sum(1 for m, s in shown_as.items() if s == uid and m != uid)
            if filters.get("colour", True) and category == "board":
                facet_paths = facet_plug_paths(session, name)
                plugs = [p for p in plugs if P.split(p.path)[0] not in facet_paths]
            graph.nodes[uid] = VNode(key=uid, owner=uid, name=name, title=name,
                                     type_label=session.types.label(node.node_type) if node.node_type in session.types
                                     else node.node_type, category=category, plugs=plugs,
                                     container=container and uid not in expanded,
                                     hidden_children=hidden)
            if category in ("board", "container"):
                for facet in P.facets(session):
                    group = "effects" if facet.id == "effects" else "colour" if facet.id == "colour" else facet.id
                    if not filters.get(group, True):
                        continue
                    for fnode in facet.nodes(session, name):
                        key = f"{uid}|{fnode.key}"
                        graph.nodes[key] = VNode(key=key, owner=uid, name=name, title=fnode.title,
                                                 type_label=facet.title, category="effect" if fnode.kind == "effect"
                                                 else "colour" if fnode.kind == "colour" else fnode.kind or "data",
                                                 plugs=list(fnode.plugs), facet=fnode.key, parent_key=uid)

        self._edges(graph, shown_as)
        return graph

    def _key_for_plug(self, graph: Graph, uid: str, path: str, shown_as: dict[str, str]) -> str | None:
        """The shown node a plug of ``uid`` is drawn on (a facet node for facet plugs)."""
        base = shown_as.get(uid)
        if base is None:
            return None
        if base != uid:
            return base  # collapsed into a container
        key, sub = P.split(path)
        if key == "effects" and len(sub) == 2:
            facet_key = f"{uid}|fx:{sub[0]}"
            return facet_key if facet_key in graph.nodes else uid
        if not sub and key in COLOUR_ATTRS:
            facet_key = f"{uid}|colour"
            if facet_key in graph.nodes and any(p.path == path for p in graph.nodes[facet_key].plugs):
                return facet_key
        return uid

    def _edges(self, graph: Graph, shown_as: dict[str, str]) -> None:
        session, scene, filters = self.session, self.scene, self.state.filters
        evaluator = self.hood.evaluator
        stubs: dict[tuple[str, str, str], Stub] = {}

        def stub(node: str, plug: str, side: str, other: str) -> None:
            entry = stubs.setdefault((node, plug, side), Stub(node, plug, side))
            if other not in entry.others:
                entry.others.append(other)

        if filters.get("connections", True):
            for conn in evaluator.index().conns:
                src = self._key_for_plug(graph, conn.source, conn.source_plug, shown_as)
                dst = self._key_for_plug(graph, conn.target, conn.target_plug, shown_as)
                if src is None and dst is None:
                    continue
                if src is None:
                    stub(dst, conn.target_plug, "in", conn.source)  # type: ignore[arg-type]
                    continue
                if dst is None:
                    stub(src, conn.source_plug, "out", conn.target)
                    continue
                label = ""
                if src != conn.source or dst != conn.target:
                    sn, tn = scene.name_of_id(conn.source), scene.name_of_id(conn.target)
                    label = f"{sn}.{conn.source_plug} → {tn}.{conn.target_plug}"
                graph.edges.append(VEdge("conn", src, conn.source_plug if src == conn.source or "|" in src else "",
                                         dst, conn.target_plug if dst == conn.target or "|" in dst else "",
                                         conn=conn.name, enabled=conn.enabled,
                                         error=evaluator.errors.get(conn.name, ""), label=label))
        if filters.get("references", False):
            for uid, vnode in list(graph.nodes.items()):
                if vnode.facet or shown_as.get(uid) != uid:
                    continue
                for plug in vnode.plugs:
                    if plug.attr.type not in ("node_ref", "node_refs") or plug.path == P.SELF:
                        continue
                    value = scene.nodes[vnode.name].attrs.get(plug.path)
                    refs = [value] if isinstance(value, str) and value else list(value or []) if isinstance(value, list) else []
                    for ref in refs:
                        if not scene.name_of_id(ref):
                            continue
                        src = shown_as.get(ref)
                        if src is None:
                            stub(uid, plug.path, "in", ref)
                        else:
                            graph.edges.append(VEdge("ref", src, P.SELF if src == ref else "", uid, plug.path))
        for key, vnode in graph.nodes.items():
            if vnode.facet:
                graph.edges.append(VEdge("chain", key, "", vnode.parent_key, ""))
        if filters.get("hierarchy", False):
            for uid, vnode in graph.nodes.items():
                if vnode.facet:
                    continue
                parent = scene.nodes[vnode.name].parent
                if parent is None:
                    continue
                pid = scene.nodes[parent].id
                if pid in graph.nodes:
                    graph.edges.append(VEdge("hier", pid, "", uid, ""))
        graph.stubs = list(stubs.values())

    # ---- Layout ---------------------------------------------------------------------------

    def auto_layout(self, graph: Graph, sizes: dict[str, tuple[float, float]], only: set[str] | None = None,
                    origin: tuple[float, float] = (0.0, 0.0), gap: tuple[float, float] = (80.0, 28.0)) -> None:
        """Layered left-to-right layout by the wires, ordered to reduce crossings (barycentres).
        ``only``: lay out just these nodes (others keep their place)."""
        keys = [k for k in graph.nodes if only is None or k in only]
        if not keys:
            return
        wanted = set(keys)
        preds: dict[str, set[str]] = {k: set() for k in keys}
        succs: dict[str, set[str]] = {k: set() for k in keys}
        for edge in graph.edges:
            if edge.src in wanted and edge.dst in wanted and edge.src != edge.dst and edge.kind != "hier":
                preds[edge.dst].add(edge.src)
                succs[edge.src].add(edge.dst)
        layer: dict[str, int] = {}
        visiting: set[str] = set()

        def depth(k: str) -> int:
            if k in layer:
                return layer[k]
            if k in visiting:
                return 0
            visiting.add(k)
            value = 1 + max((depth(p) for p in preds[k]), default=-1)
            visiting.discard(k)
            layer[k] = value
            return value

        for k in keys:
            depth(k)
        columns: dict[int, list[str]] = {}
        for k in keys:
            columns.setdefault(layer[k], []).append(k)
        order: dict[str, float] = {}
        for index, k in enumerate(columns.get(0, [])):
            order[k] = float(index)
        for col in sorted(columns)[1:]:
            def bary(k: str) -> float:
                ps = [order[p] for p in preds[k] if p in order]
                return sum(ps) / len(ps) if ps else 1e6
            columns[col].sort(key=bary)
            for index, k in enumerate(columns[col]):
                order[k] = float(index)
        # One backward sweep to straighten sources by what they feed.
        for col in sorted(columns, reverse=True)[1:]:
            def bary_out(k: str) -> float:
                ss = [order[s] for s in succs[k] if s in order]
                return sum(ss) / len(ss) if ss else order.get(k, 0.0)
            columns[col].sort(key=bary_out)
            for index, k in enumerate(columns[col]):
                order[k] = float(index)
        x = origin[0]
        for col in sorted(columns):
            width = max(sizes.get(k, (200.0, 60.0))[0] for k in columns[col])
            y = origin[1]
            for k in columns[col]:
                self.state.positions[k] = [x, y]
                y += sizes.get(k, (200.0, 60.0))[1] + gap[1]
            x += width + gap[0]
