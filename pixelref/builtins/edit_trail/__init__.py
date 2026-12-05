"""Edit trail: a paper trail of who edited each item, when, and what kind of edit it was.

No values are kept (that is what snapshots, and later history, are for): an entry is the
account, the time, the kind of edit and a count. The same person making the same kind of edit
on the same item within a minute updates one entry ("moved ×6"), and each item keeps its
``created`` entry plus the last ``LIMIT`` others, so a busy board adds tens of KB.

Changes are read with ``core.ops.Tracker`` after every undo step, so commands, drags, nudges,
undo and snapshot restores are all seen. The trail is stored in the scene's ``"edit_trail"``
file section: not a node attribute, so undo never erases it (undoing is itself recorded).

Section format::

    {"version": 1,
     "users": [{"user", "domain", "sid", "machine", "verified"}, ...],
     "items": {node id: [[user index, unix time, kind, count], ...]}}   # oldest first

A collaboration session records batches itself, with the author the session vouches for:
it sets ``capture_local = False`` and calls ``record()`` and ``sync()``.
"""

from __future__ import annotations

import base64
import json
import time
import zlib
from typing import Any, Callable, Iterable

from pixelref.core import ops
from pixelref.core.identity import Identity, current_identity

KEY = "edit_trail"
VERSION = 1
LIMIT = 50          # entries kept per item besides "created"
MERGE_SECONDS = 60  # same person, same kind of edit, same item: one entry

CREATED_KINDS = ("created", "duplicated", "pasted")
MOVE_KEYS = {"translate", "pivot"}
TRANSFORM_KEYS = {"rotate", "scale", "flip", "flip_h", "flip_v", "skew"}

KIND_TEXT = {
    "created": "created", "duplicated": "duplicated", "pasted": "pasted", "moved": "moved",
    "transformed": "transformed", "cropped": "cropped", "edited": "edited", "renamed": "renamed",
    "reparented": "regrouped", "restacked": "restacked", "restored": "restored from a snapshot",
    "undone": "undone", "redone": "redone",
}


def _attr_kinds(keys: Iterable[str]) -> list[str]:
    kinds: list[str] = []
    for key in keys:
        if key in MOVE_KEYS:
            kind = "moved"
        elif key in TRANSFORM_KEYS:
            kind = "transformed"
        elif key.startswith("crop"):
            kind = "cropped"
        else:
            kind = "edited"
        if kind not in kinds:
            kinds.append(kind)
    return kinds


def batch_kinds(batch: list[dict[str, Any]], label: str = "") -> dict[str, list[str]]:
    """What a batch did to each node: ``{node id: [kinds]}``. ``label`` (the undo step's name)
    tells duplicates, pastes and snapshot restores from plain creates and edits."""
    lowered = (label or "").lower()
    create_kind = "duplicated" if "duplicate" in lowered else "pasted" if "paste" in lowered else "created"
    restoring = "restore snapshot" in lowered
    found: dict[str, list[str]] = {}

    def add(node_id: str, kind: str) -> None:
        kinds = found.setdefault(node_id, [])
        if kind not in kinds:
            kinds.append(kind)

    for op in batch:
        kind = op["op"]
        if kind == "create":
            add(op["id"], "restored" if restoring else create_kind)
        elif kind == "attrs":
            for item in _attr_kinds(op["changes"]):
                add(op["id"], item)
        elif kind == "dynamic":
            add(op["id"], "edited")
        elif kind == "rename":
            add(op["id"], "renamed")
        elif kind == "reparent":
            add(op["id"], "reparented")
        elif kind == "order":
            before = op["o"]
            after = [i for i in op["n"] if i in before]
            kept = [i for i in before if i in after]
            for index, node_id in enumerate(after):
                if index >= len(kept) or kept[index] != node_id:
                    add(node_id, "restacked")
    if restoring:
        for node_id, kinds in found.items():
            found[node_id] = ["restored"]
    return found


class EditTrail:
    def __init__(self, session: Any) -> None:
        self.session = session
        self.tracker = ops.Tracker(session.scene)
        self.identity: Callable[[], Identity] = current_identity
        self.capture_local = True
        self.listeners: list[Callable[[], None]] = []
        self.clock: Callable[[], float] = time.time
        self._snapshot_ids: dict[str, set[str]] = {}  # snapshot id -> node ids in it (cache)

    # ---- Section ---------------------------------------------------------------------------------

    def section(self) -> dict[str, Any]:
        sections = self.session.scene.sections
        data = sections.get(KEY)
        if not isinstance(data, dict) or not isinstance(data.get("items"), dict):
            data = {"version": VERSION, "users": [], "items": {}}
            sections[KEY] = data
        data.setdefault("users", [])
        return data

    def _user_index(self, identity: Identity) -> int:
        users = self.section()["users"]
        for index, entry in enumerate(users):
            known = Identity.from_dict(entry)
            if known.key == identity.key:
                if identity.verified and not known.verified:
                    users[index] = identity.to_dict()  # once verified, say so
                return index
        users.append(identity.to_dict())
        return len(users) - 1

    def _notify(self) -> None:
        for callback in list(self.listeners):
            callback()

    # ---- Recording -------------------------------------------------------------------------------

    def on_revision(self, event: Any) -> None:
        kind = event.payload.get("event")
        if kind not in ("checkpoint", "undo", "redo"):
            return
        if not self.capture_local:
            self.tracker.sync()
            return
        batch = self.tracker.changes()
        if not batch:
            return
        override = {"undo": "undone", "redo": "redone"}.get(kind)
        self.record(batch, self.identity(), label=str(event.payload.get("label") or ""), override=override)

    def on_replaced(self, event: Any) -> None:
        if event.payload.get("reason") in ("open", "new"):
            self.tracker = ops.Tracker(self.session.scene)
            self._snapshot_ids.clear()
            self._notify()

    def sync(self) -> None:
        """Accept the scene as it is without recording (after someone else's batch was applied)."""
        self.tracker.sync()

    def record(self, batch: list[dict[str, Any]], author: Identity, when: float | None = None,
               label: str = "", override: str | None = None) -> None:
        """Add the batch's edits to the trail of every item it touched."""
        kinds = batch_kinds(batch, label)
        if not kinds:
            return
        now = self.clock() if when is None else when
        data = self.section()
        user = self._user_index(author)
        items = data["items"]
        for node_id, node_kinds in kinds.items():
            for kind in ([override] if override else node_kinds):
                self._add(items.setdefault(node_id, []), user, now, kind)
        self._notify()

    @staticmethod
    def _add(entries: list[list[Any]], user: int, now: float, kind: str) -> None:
        last = entries[-1] if entries else None
        if (last is not None and last[0] == user and last[2] == kind and kind not in CREATED_KINDS
                and now - last[1] <= MERGE_SECONDS):
            last[1] = round(now, 1)
            last[3] = int(last[3]) + 1
            return
        entries.append([user, round(now, 1), kind, 1])
        first_is_created = entries[0][2] in CREATED_KINDS
        allowed = LIMIT + (1 if first_is_created else 0)
        if len(entries) > allowed:
            if first_is_created:
                del entries[1:len(entries) - LIMIT]
            else:
                del entries[:len(entries) - LIMIT]

    # ---- Reading ---------------------------------------------------------------------------------

    def entries(self, node: str) -> list[dict[str, Any]]:
        """An item's trail, newest first: ``{"account", "user", "verified", "t", "kind", "text", "count"}``.
        ``node`` is a name or an id."""
        scene = self.session.scene
        node_id = scene.nodes[node].id if node in scene.nodes else node
        data = self.session.scene.sections.get(KEY)
        if not isinstance(data, dict):
            return []
        users = data.get("users") or []
        out = []
        for user, t, kind, count in reversed((data.get("items") or {}).get(node_id, [])):
            who = Identity.from_dict(users[user]) if 0 <= user < len(users) else Identity(user="unknown")
            out.append({"account": who.account, "user": who.to_dict(), "verified": who.verified, "t": t,
                        "kind": kind, "text": KIND_TEXT.get(kind, kind), "count": int(count)})
        return out

    def merged(self, nodes: list[str], limit: int = 30) -> list[dict[str, Any]]:
        """Several items' trails in one list, newest first (each entry names its item)."""
        out = []
        scene = self.session.scene
        for node in nodes:
            name = node if node in scene.nodes else scene.by_id.get(node, node)
            for entry in self.entries(node):
                out.append(dict(entry, item=name))
        out.sort(key=lambda e: e["t"], reverse=True)
        return out[:limit]

    # ---- Saving ----------------------------------------------------------------------------------

    def _ids_in_snapshots(self) -> set[str]:
        section = self.session.scene.sections.get("snapshots")
        items = section.get("items") if isinstance(section, dict) else None
        found: set[str] = set()
        live = set()
        for item in items if isinstance(items, list) else []:
            snapshot_id = item.get("id")
            live.add(snapshot_id)
            if snapshot_id not in self._snapshot_ids:
                try:
                    text = zlib.decompress(base64.b64decode(item["data"])).decode("utf-8")
                    self._snapshot_ids[snapshot_id] = {n.get("id") for n in json.loads(text).get("nodes", [])
                                                       if isinstance(n, dict)}
                except Exception:  # noqa: BLE001 - an unreadable snapshot keeps nothing alive
                    self._snapshot_ids[snapshot_id] = set()
            found |= self._snapshot_ids[snapshot_id]
        for stale in set(self._snapshot_ids) - live:
            del self._snapshot_ids[stale]
        return found

    def before_save(self, session: Any, _path: Any) -> None:
        """Drop the trails of items that are gone, unless a snapshot can bring them back."""
        data = session.scene.sections.get(KEY)
        if not isinstance(data, dict):
            return
        items = data.get("items") or {}
        alive = set(session.scene.by_id) | self._ids_in_snapshots()
        for node_id in [i for i in items if i not in alive]:
            del items[node_id]
        if not items:
            session.scene.sections.pop(KEY, None)


def activate(ctx: Any) -> None:
    trail = EditTrail(ctx.session)
    ctx.provide_service("edit_trail", trail)
    ctx.on("revision.changed", trail.on_revision)
    ctx.on("document.replaced", trail.on_replaced)
    ctx.contribute("scene.before_save", trail.before_save)
    ctx.command("get", lambda node=None: trail.entries(_target(ctx, node)), alias="edit_trail",
                undoable=False, echo=False)


def _target(ctx: Any, node: str | None) -> str:
    from pixelref.plugin_api import CommandError

    if node:
        return ctx.session.scene.resolve(node)
    names = ctx.session.selection.names
    if len(names) != 1:
        raise CommandError("Select one item")
    return names[0]


def activate_ui(ui: Any) -> None:
    from .ui import activate_edit_trail_ui

    activate_edit_trail_ui(ui)
