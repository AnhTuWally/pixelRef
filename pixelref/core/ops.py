"""Changes to a scene as id-keyed operations: capture, apply, invert, compare.

Collaboration, the edit trail and (later) history all need "what changed" in a
form that survives the trip to another machine. Scene events name nodes by
*name* (which can differ between copies) and carry no old values, and undo
restores whole snapshots, so instead this module keeps a **state**: a plain,
id-keyed picture of every node::

    {"nodes": {id: {"type", "name", "parent" (id or None), "attrs", "dynamic"?}},
     "children": {parent id or "": [child ids, back to front]}}

and compares two states into an **op batch**: a list of JSON-ready dicts.

``{"op": "create", "id", "type", "name", "parent", "index", "attrs", "dynamic"?}``
    A new node (parents come before their children in a batch).
``{"op": "delete", "id", "subtree": [states, parents first, each with "id" and "index"]}``
    A node removed with all its descendants (only the top-most is listed).
``{"op": "attrs", "id", "changes": {key: {"o": old, "n": new}}}``
    ``"o"`` is missing when the attribute was added, ``"n"`` when it was removed.
``{"op": "dynamic", "id", "changes": {key: {"o": spec, "n": spec}}}``
    Per-node attribute specs added, changed or removed.
``{"op": "rename", "id", "o": old name, "n": new name}``
``{"op": "reparent", "id", "o": old parent id, "n": new parent id}``
``{"op": "order", "parent": id or None, "o": [ids], "n": [ids]}``
    A parent's children were put in a different order.

Every op holds what is needed to undo it, so ``invert(batch)`` is exact.
Nothing here imports Qt.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Iterable

from .attributes import Attr
from .scene import SceneGraph
from .values import fast_copy

Op = dict[str, Any]
State = dict[str, Any]

_ROOT = ""  # key of the root list in state["children"]


# ---- States ------------------------------------------------------------------------------


def node_state(scene: SceneGraph, name: str) -> dict[str, Any]:
    node = scene.nodes[name]
    parent_id = scene.nodes[node.parent].id if node.parent else None
    entry: dict[str, Any] = {
        "type": node.node_type,
        "name": node.name,
        "parent": parent_id,
        "attrs": fast_copy(node.attrs),
    }
    if node.dynamic:
        entry["dynamic"] = {key: attr.to_dict() for key, attr in node.dynamic.items()}
    return entry


def _children_state(scene: SceneGraph) -> dict[str, list[str]]:
    children: dict[str, list[str]] = {_ROOT: [scene.nodes[n].id for n in scene.roots]}
    for node in scene.nodes.values():
        if node.children:
            children[node.id] = [scene.nodes[c].id for c in node.children]
    return children


def capture(scene: SceneGraph) -> State:
    """The whole scene as a state."""
    return {
        "nodes": {node.id: node_state(scene, node.name) for node in scene.nodes.values()},
        "children": _children_state(scene),
    }


def _key(parent: str | None) -> str:
    return parent or _ROOT


def _depth(nodes: dict[str, Any], node_id: str) -> int:
    depth = 0
    parent = nodes[node_id]["parent"]
    while parent is not None and parent in nodes:
        depth += 1
        parent = nodes[parent]["parent"]
    return depth


# ---- Comparing ------------------------------------------------------------------------------


def diff_states(old: State, new: State) -> list[Op]:
    """The ops that turn ``old`` into ``new``."""
    old_nodes, new_nodes = old["nodes"], new["nodes"]
    old_children, new_children = old["children"], new["children"]
    ops: list[Op] = []

    created = [i for i in new_nodes if i not in old_nodes]
    removed = {i for i in old_nodes if i not in new_nodes}

    # Creates, parents first, each at its final index among its siblings.
    created.sort(key=lambda i: _depth(new_nodes, i))
    for node_id in created:
        entry = new_nodes[node_id]
        siblings = new_children.get(_key(entry["parent"]), [])
        op: Op = {
            "op": "create", "id": node_id, "type": entry["type"], "name": entry["name"],
            "parent": entry["parent"], "index": siblings.index(node_id) if node_id in siblings else None,
            "attrs": fast_copy(entry["attrs"]),
        }
        if entry.get("dynamic"):
            op["dynamic"] = fast_copy(entry["dynamic"])
        ops.append(op)

    # Changes to nodes that exist on both sides.
    for node_id, before in old_nodes.items():
        after = new_nodes.get(node_id)
        if after is None or after is before:  # the same dict: unchanged (Tracker reuses them)
            continue
        if before["parent"] != after["parent"]:
            ops.append({"op": "reparent", "id": node_id, "o": before["parent"], "n": after["parent"]})
        if before["name"] != after["name"]:
            ops.append({"op": "rename", "id": node_id, "o": before["name"], "n": after["name"]})
        dyn = _dict_changes(before.get("dynamic") or {}, after.get("dynamic") or {})
        if dyn:
            ops.append({"op": "dynamic", "id": node_id, "changes": dyn})
        changes = _dict_changes(before["attrs"], after["attrs"])
        if changes:
            ops.append({"op": "attrs", "id": node_id, "changes": changes})

    # Child order: what the creates, deletes and reparents above would leave,
    # compared with the real new order.
    for key in (set(old_children) | set(new_children)) if old_children is not new_children else ():
        target = new_children.get(key, [])
        if key != _ROOT and key not in new_nodes:
            continue
        before_list = old_children.get(key, [])
        if key != _ROOT and key in removed:
            continue
        if before_list == target:
            continue
        expected = [i for i in before_list if i in new_nodes and new_nodes[i]["parent"] == (key or None)]
        staying = set(expected)
        for position, node_id in enumerate(target):  # arrivals left to right: each index is valid when inserted
            if node_id not in staying:
                expected.insert(min(position, len(expected)), node_id)
        if expected != target:
            ops.append({"op": "order", "parent": key or None, "o": list(before_list), "n": list(target)})

    # Deletes last: only the top-most removed node, carrying its subtree.
    for node_id in old_nodes:
        if node_id not in removed:
            continue
        parent = old_nodes[node_id]["parent"]
        if parent is not None and parent in removed:
            continue
        ops.append({"op": "delete", "id": node_id, "subtree": _subtree(old, node_id)})
    return ops


def _subtree(state: State, node_id: str) -> list[dict[str, Any]]:
    nodes, children = state["nodes"], state["children"]
    out: list[dict[str, Any]] = []
    stack = [node_id]
    while stack:
        current = stack.pop(0)
        entry = fast_copy(nodes[current])
        entry["id"] = current
        siblings = children.get(_key(entry["parent"]), [])
        entry["index"] = siblings.index(current) if current in siblings else None
        out.append(entry)
        stack.extend(children.get(current, []))
    return out


def _dict_changes(before: dict[str, Any], after: dict[str, Any]) -> dict[str, dict[str, Any]]:
    changes: dict[str, dict[str, Any]] = {}
    for key, value in after.items():
        if key not in before:
            changes[key] = {"n": fast_copy(value)}
        elif before[key] != value:
            changes[key] = {"o": fast_copy(before[key]), "n": fast_copy(value)}
    for key, value in before.items():
        if key not in after:
            changes[key] = {"o": fast_copy(value)}
    return changes


# ---- Inverting ------------------------------------------------------------------------------


def invert(batch: list[Op]) -> list[Op]:
    """The batch that undoes ``batch`` (applied after it)."""
    out: list[Op] = []
    for op in reversed(batch):
        kind = op["op"]
        if kind == "create":
            entry = {k: fast_copy(v) for k, v in op.items() if k not in ("op",)}
            out.append({"op": "delete", "id": op["id"], "subtree": [entry]})
        elif kind == "delete":
            for entry in op["subtree"]:
                created: Op = {"op": "create", "id": entry["id"], "type": entry["type"], "name": entry["name"],
                               "parent": entry["parent"], "index": entry.get("index"),
                               "attrs": fast_copy(entry["attrs"])}
                if entry.get("dynamic"):
                    created["dynamic"] = fast_copy(entry["dynamic"])
                out.append(created)
        elif kind in ("attrs", "dynamic"):
            changes = {}
            for key, change in op["changes"].items():
                flipped = {}
                if "n" in change:
                    flipped["o"] = fast_copy(change["n"])
                if "o" in change:
                    flipped["n"] = fast_copy(change["o"])
                changes[key] = flipped
            out.append({"op": kind, "id": op["id"], "changes": changes})
        elif kind in ("rename", "reparent"):
            out.append({"op": kind, "id": op["id"], "o": op["n"], "n": op["o"]})
        elif kind == "order":
            out.append({"op": "order", "parent": op["parent"], "o": list(op["n"]), "n": list(op["o"])})
    return out


# ---- Applying -------------------------------------------------------------------------------


class ApplyReport:
    """What happened while applying: ops that could not apply (their node is gone)."""

    def __init__(self) -> None:
        self.skipped: list[Op] = []
        self.touched: set[str] = set()

    def __repr__(self) -> str:
        return f"ApplyReport(skipped={len(self.skipped)}, touched={len(self.touched)})"


def apply_ops(scene: SceneGraph, batch: Iterable[Op], only_if_current: bool = False) -> ApplyReport:
    """Apply a batch to ``scene`` through ``SceneGraph`` methods.

    Ops whose node no longer exists are skipped (reported), so a batch made
    against a slightly different copy still applies what it can. With
    ``only_if_current`` an attribute is only changed while it still holds the
    op's old value (undo in a shared session: someone else's later change wins).
    Names are kept unique: a clash gets a ``_1``-style suffix.
    """
    report = ApplyReport()
    for op in batch:
        kind = op["op"]
        try:
            if kind == "create":
                _apply_create(scene, op, report)
            elif kind == "delete":
                name = scene.by_id.get(op["id"])
                if name is None:
                    report.skipped.append(op)
                    continue
                parent = scene.nodes[name].parent
                scene.delete_node(name)
                if parent is not None:
                    report.touched.add(scene.nodes[parent].id)
                report.touched.add(op["id"])
            elif kind == "attrs":
                _apply_attrs(scene, op, report, only_if_current)
            elif kind == "dynamic":
                _apply_dynamic(scene, op, report)
            elif kind == "rename":
                name = scene.by_id.get(op["id"])
                if name is None:
                    report.skipped.append(op)
                    continue
                if only_if_current and name != op["o"]:
                    continue
                if name != op["n"]:
                    scene.rename_node(name, scene.unique_name(op["n"]) if op["n"] in scene.nodes else op["n"])
                report.touched.add(op["id"])
            elif kind == "reparent":
                name = scene.by_id.get(op["id"])
                parent = scene.by_id.get(op["n"]) if op["n"] is not None else None
                if name is None or (op["n"] is not None and parent is None):
                    report.skipped.append(op)
                    continue
                if parent is not None and (parent == name or scene.is_descendant(parent, name)):
                    report.skipped.append(op)
                    continue
                if scene.nodes[name].parent != parent:
                    scene.reparent(name, parent)
                report.touched.add(op["id"])
            elif kind == "order":
                _apply_order(scene, op, report)
            else:
                report.skipped.append(op)
        except Exception:  # noqa: BLE001 - one bad op must not stop the rest
            report.skipped.append(op)
    return report


def _apply_create(scene: SceneGraph, op: Op, report: ApplyReport) -> None:
    if op["id"] in scene.by_id:
        report.skipped.append(op)
        return
    parent = None
    if op.get("parent") is not None:
        parent = scene.by_id.get(op["parent"])
        if parent is None:
            report.skipped.append(op)
            return
    dynamic = {key: Attr.from_dict(key, spec) for key, spec in (op.get("dynamic") or {}).items()}
    name = op["name"] if op["name"] not in scene.nodes else scene.unique_name(op["name"])
    scene.create_node(op["type"], name, parent=parent, attrs=fast_copy(op.get("attrs") or {}),
                      node_id=op["id"], index=op.get("index"), strict=False, dynamic=dynamic)
    report.touched.add(op["id"])


def _apply_attrs(scene: SceneGraph, op: Op, report: ApplyReport, only_if_current: bool) -> None:
    name = scene.by_id.get(op["id"])
    if name is None:
        report.skipped.append(op)
        return
    node = scene.nodes[name]
    values: dict[str, Any] = {}
    removed: list[str] = []
    for key, change in op["changes"].items():
        if only_if_current:
            current = node.attrs.get(key, _MISSING)
            if current != change.get("o", _MISSING):
                continue
        if "n" in change:
            values[key] = fast_copy(change["n"])
        else:
            removed.append(key)
    for key in list(removed):
        spec = scene.attr_spec(node, key)
        if spec is not None and not spec.computed:
            # A sparse attribute back at its default is stored as "absent": setting the default removes it.
            values[key] = spec.default_value()
            removed.remove(key)
    if values:
        scene.set_attrs(name, values, strict=False)
    if removed:
        for key in removed:
            node.attrs.pop(key, None)
            scene.emit("node.attr_changed", {"name": name, "attr": key, "value": None})
        scene._node_changed(name)  # noqa: SLF001 - same package
    report.touched.add(op["id"])


def _apply_dynamic(scene: SceneGraph, op: Op, report: ApplyReport) -> None:
    name = scene.by_id.get(op["id"])
    if name is None:
        report.skipped.append(op)
        return
    node = scene.nodes[name]
    for key, change in op["changes"].items():
        if "n" in change:
            node.dynamic[key] = Attr.from_dict(key, change["n"])
        else:
            node.dynamic.pop(key, None)
    scene.revision += 1
    scene._node_changed(name)  # noqa: SLF001
    report.touched.add(op["id"])


def _apply_order(scene: SceneGraph, op: Op, report: ApplyReport) -> None:
    parent_name = None
    if op["parent"] is not None:
        parent_name = scene.by_id.get(op["parent"])
        if parent_name is None:
            report.skipped.append(op)
            return
    siblings = scene.siblings_list(parent_name)
    present = set(siblings)
    wanted = [scene.by_id[i] for i in op["n"] if i in scene.by_id and scene.by_id[i] in present]
    # Siblings the op doesn't know about (made by someone else meanwhile) keep their slots.
    if wanted and [n for n in siblings if n in set(wanted)] != wanted:
        scene.restack(wanted)
    if op["parent"] is not None:
        report.touched.add(op["parent"])


_MISSING = object()


# ---- Fingerprints -------------------------------------------------------------------------


def state_hash(state_or_scene: State | SceneGraph) -> str:
    """A fingerprint of the document's content: equal on two copies that match."""
    state = capture(state_or_scene) if isinstance(state_or_scene, SceneGraph) else state_or_scene
    text = json.dumps(state, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def batch_assets(batch: Iterable[Op], scene: SceneGraph | None = None) -> set[str]:
    """Asset ids a batch's created or changed nodes refer to (to fetch the ones missing)."""
    found: set[str] = set()

    def scan(node_type: str | None, attrs: dict[str, Any], dynamic: dict[str, Any] | None) -> None:
        for key, value in attrs.items():
            if not isinstance(value, str) or len(value) != 40:
                continue
            if key == "asset" or _is_asset_attr(scene, node_type, key, dynamic):
                found.add(value)

    for op in batch:
        kind = op["op"]
        if kind == "create":
            scan(op["type"], op.get("attrs") or {}, op.get("dynamic"))
        elif kind == "delete":
            for entry in op["subtree"]:
                scan(entry["type"], entry["attrs"], entry.get("dynamic"))
        elif kind == "attrs":
            node_type = None
            if scene is not None and op["id"] in scene.by_id:
                node_type = scene.nodes[scene.by_id[op["id"]]].node_type
            scan(node_type, {k: c["n"] for k, c in op["changes"].items() if "n" in c}, None)
    return found


def _is_asset_attr(scene: SceneGraph | None, node_type: str | None, key: str,
                   dynamic: dict[str, Any] | None) -> bool:
    if dynamic and isinstance(dynamic.get(key), dict) and dynamic[key].get("type") == "asset":
        return True
    if scene is None or node_type is None or node_type not in scene.types:
        return False
    spec = scene.types.attr(node_type, key)
    return spec is not None and spec.type == "asset"


# ---- Tracking a live scene ------------------------------------------------------------------


class Tracker:
    """Keeps a state of a live scene and reports what changed since the last look.

    ``changes()`` costs about as much as the nodes that changed: a node is read
    again only when its ``SceneGraph.node_revisions`` entry moved, its name changed
    or it is a different ``Node`` object than last time (a whole-scene load or an
    undo restore builds new ones). Unchanged nodes keep the *same* state dict, so
    ``diff_states`` skips them by identity. ``sync()`` accepts the scene as it is
    now without reporting anything (after applying someone else's batch).
    """

    def __init__(self, scene: SceneGraph) -> None:
        self.scene = scene
        self._seen: dict[str, Any] = {}  # node id -> the Node object last read
        self.state: State = capture(scene)
        self._seen = {node.id: node for node in scene.nodes.values()}
        self._mark()

    def _mark(self) -> None:
        self._revision = self.scene.revision
        self._structure = self.scene.structure_revision

    def _current(self) -> State:
        scene = self.scene
        old = self.state["nodes"]
        seen = self._seen
        revisions = scene.node_revisions
        last = self._revision
        nodes: dict[str, Any] = {}
        fresh: dict[str, Any] = {}
        for name, node in scene.nodes.items():
            node_id = node.id
            fresh[node_id] = node
            before = old.get(node_id)
            if (before is not None and seen.get(node_id) is node and before["name"] == name
                    and revisions.get(name, -1) <= last):
                nodes[node_id] = before
            else:
                nodes[node_id] = node_state(scene, name)
        self._seen = fresh
        children = self.state["children"]
        if scene.structure_revision > self._structure or len(nodes) != len(old):
            children = _children_state(scene)
        return {"nodes": nodes, "children": children}

    def changes(self) -> list[Op]:
        if self.scene.revision == self._revision:
            return []
        current = self._current()
        batch = diff_states(self.state, current)
        self.state = current
        self._mark()
        return batch

    def sync(self) -> None:
        if self.scene.revision != self._revision:
            self.state = self._current()
        self._mark()
