"""How references between nodes survive Duplicate and Copy/Paste.

A copy keeps the same topology as what was copied: a reference from one copied node to another
copied node points at the copy (A→B duplicated together becomes A2→B2). A reference to a node that
wasn't copied stays on the original, when it exists where the copy lands.

Plugins whose nodes refer to others refine this through the ``scene.copy_rules`` extension point.
A contribution is an object with (both optional):

* ``companions(session, names: set[str], ids: set[str]) -> list[str]``: more nodes to copy along
  (the links between copied elements). ``names``/``ids``: everything being copied, descendants
  included.
* ``prepare(session, node, attrs: dict, ids: set[str]) -> None``: adjust a copy's attributes
  (``attrs``, already a copy of ``node``'s) before its references are remapped. ``ids``: the ids of
  every node being copied.
"""

from __future__ import annotations

import uuid
from typing import Any, Iterable

POINT = "scene.copy_rules"


def _rules(session: Any) -> list[Any]:
    return list(session.extensions.contributions(POINT))


def subtree(scene: Any, roots: Iterable[str]) -> list[str]:
    """``roots`` and all their descendants (each once)."""
    seen: dict[str, None] = {}
    for root in roots:
        if scene.has(root):
            seen.setdefault(root)
            for name in scene.descendants(root):
                seen.setdefault(name)
    return list(seen)


def companions(session: Any, roots: list[str]) -> list[str]:
    """Nodes that go along with copying ``roots`` (not already among them or below them)."""
    scene = session.scene
    names = set(subtree(scene, roots))
    ids = {scene.nodes[n].id for n in names}
    extra: dict[str, None] = {}
    for rule in _rules(session):
        fn = getattr(rule, "companions", None)
        if fn is None:
            continue
        for name in fn(session, names, ids) or ():
            if scene.has(name) and name not in names:
                extra.setdefault(name)
    return scene.top_level(list(extra)) if extra else []


def prepare(session: Any, node: Any, attrs: dict[str, Any], ids: set[str]) -> None:
    for rule in _rules(session):
        fn = getattr(rule, "prepare", None)
        if fn is not None:
            fn(session, node, attrs, ids)


def placed(session: Any, names: list[str]) -> None:
    """Tell the rules that copies (``names``, descendants included) were placed on this board."""
    if not names:
        return
    for rule in _rules(session):
        fn = getattr(rule, "placed", None)
        if fn is not None:
            fn(session, list(names))


def new_ids(scene: Any, names: Iterable[str]) -> dict[str, str]:
    """A fresh id for each node about to be copied: {old id: new id}."""
    return {scene.nodes[name].id: str(uuid.uuid4()) for name in names}


def remap(scene: Any, node_type: str, attrs: dict[str, Any], dynamic: dict[str, Any] | None,
          id_map: dict[str, str]) -> None:
    """Point a copy's references (``attrs``, changed in place, before the node is created) at the
    copies (``id_map``). A reference to something that wasn't copied is kept while it exists in
    ``scene``, and cleared when it doesn't (a paste into another board)."""
    for key, value in list(attrs.items()):
        spec = scene.types.attr(node_type, key) if node_type in scene.types else None
        if spec is None and dynamic:
            spec = dynamic.get(key)
        kind = spec.type if spec is not None else None
        if kind == "node_ref" and value:
            attrs[key] = id_map.get(value) or (value if value in scene.by_id else "")
        elif kind == "node_refs" and isinstance(value, list):
            attrs[key] = [id_map.get(ref, ref) for ref in value if ref in id_map or ref in scene.by_id]
        elif key == "on_click" and isinstance(value, list):
            attrs[key] = _remap_steps(value, id_map)


def _remap_steps(value: Any, id_map: dict[str, str]) -> Any:
    """Click-action steps name nodes by id anywhere in their arguments."""
    if isinstance(value, str):
        return id_map.get(value, value)
    if isinstance(value, list):
        return [_remap_steps(item, id_map) for item in value]
    if isinstance(value, dict):
        return {key: _remap_steps(item, id_map) for key, item in value.items()}
    return value
