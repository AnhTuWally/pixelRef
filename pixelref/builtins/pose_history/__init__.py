"""Pose history: where each item used to be, so a move, rotation, scale or flip can be taken back
long after undo has moved on.

Every undo step that changes an item's transform adds the pose it left to that item's history
(keyed by node id, so renaming keeps it). The history lives beside the document, not in it:
undo and redo don't rewrite it, and restoring a pose is a new undo step. It is written into the
scene's plugin data when the scene is saved and read back when a scene is opened.
"""

from __future__ import annotations

import time
from typing import Any

from pixelref.plugin_api import CommandError, xform

KEY = "pose_history"
LIMIT = 24  # poses kept per item; the oldest go first
TRANSFORM_KEYS = ("translate", "rotate", "scale", "pivot")
TOLERANCE = 1e-6


def pose_of(attrs: dict[str, Any]) -> dict[str, Any]:
    """The transform attributes a node has, copied (only the ones it stores)."""
    pose: dict[str, Any] = {}
    for key in TRANSFORM_KEYS:
        if key in attrs:
            value = attrs[key]
            pose[key] = list(value) if isinstance(value, (list, tuple)) else value
    return pose


def same_pose(a: dict[str, Any], b: dict[str, Any]) -> bool:
    return all(abs(x - y) <= TOLERANCE for x, y in zip(xform.transform_values(a), xform.transform_values(b)))


def _rounded(pose: dict[str, Any]) -> dict[str, Any]:
    def r(v: Any) -> Any:
        if type(v) is float:
            return round(v, 4) + 0.0
        if isinstance(v, (list, tuple)):
            return [r(x) for x in v]
        return round(float(v), 4) + 0.0 if isinstance(v, (int, float)) and not isinstance(v, bool) else v

    return {key: r(value) for key, value in pose.items()}


class PoseHistory:
    """Per-item pose logs, newest first: ``{"pose": {...}, "label": "Move", "t": unix time}``.

    ``label`` is the undo step that moved the item *away* from the pose.
    """

    def __init__(self, session: Any) -> None:
        self.session = session
        self.log: dict[str, list[dict[str, Any]]] = {}
        self.last: dict[str, dict[str, Any]] = {}  # node id -> pose at the last undo step
        self.listeners: list[Any] = []

    # ---- Tracking --------------------------------------------------------------------

    def _tracked(self) -> list[Any]:
        session = self.session
        types = session.types
        return [node for node in session.scene.nodes.values()
                if node.id and types.is_canvas(node.node_type)
                and not types.has_capability(node.node_type, "container")]

    def baseline(self) -> None:
        self.last = {node.id: pose_of(node.attrs) for node in self._tracked()}

    def record(self, label: str) -> None:
        """After an undo step: log the pose each item left."""
        now = time.time()
        changed = False
        last: dict[str, dict[str, Any]] = {}
        for node in self._tracked():
            pose = pose_of(node.attrs)
            last[node.id] = pose
            before = self.last.get(node.id)
            if before is None or same_pose(before, pose):
                continue
            entries = self.log.setdefault(node.id, [])
            entries.insert(0, {"pose": _rounded(before), "label": label or "Transform", "t": now})
            del entries[LIMIT:]
            changed = True
        self.last = last
        if changed:
            self._notify()

    def _notify(self) -> None:
        for callback in list(self.listeners):
            callback()

    def on_revision(self, event: Any) -> None:
        kind = event.payload.get("event")
        if kind == "checkpoint":
            self.record(str(event.payload.get("label") or ""))
        elif kind in ("undo", "redo"):
            self.baseline()  # stepping through undo doesn't write history

    def on_replaced(self, event: Any) -> None:
        reason = event.payload.get("reason")
        if reason == "open":
            self.load(self.session.scene.get_plugin_data(KEY))
        elif reason == "new":
            self.log = {}
        if reason in ("open", "new"):
            self.baseline()
            self._notify()

    # ---- File ------------------------------------------------------------------------

    def load(self, data: Any) -> None:
        self.log = {}
        items = data.get("items") if isinstance(data, dict) else None
        if not isinstance(items, dict):
            return
        for node_id, entries in items.items():
            if not isinstance(entries, list):
                continue
            clean = [{"pose": pose_of(e["pose"]), "label": str(e.get("label") or "Transform"),
                      "t": float(e.get("t") or 0.0)}
                     for e in entries if isinstance(e, dict) and isinstance(e.get("pose"), dict)]
            if clean:
                self.log[str(node_id)] = clean[:LIMIT]

    def before_save(self, session: Any, _path: Any) -> None:
        ids = {node.id for node in session.scene.nodes.values()}
        self.log = {node_id: entries for node_id, entries in self.log.items() if node_id in ids and entries}
        session.scene.set_plugin_data(KEY, {"version": 1, "items": self.log} if self.log else None)

    # ---- Queries & commands ----------------------------------------------------------------

    def _name(self, name: str | None) -> str:
        session = self.session
        if name:
            return session.scene.resolve(name)
        names = session.selection.names
        if len(names) != 1:
            raise CommandError("Select one item")
        return names[0]

    def entries(self, name: str) -> list[dict[str, Any]]:
        """The item's past poses, newest first (empty when it has none)."""
        scene = self.session.scene
        if not scene.has(name):
            return []
        return self.log.get(scene.get_node(name).id, [])

    def get(self, name: str | None = None) -> list[dict[str, Any]]:
        """An item's past poses, newest first: ``{"pose", "label", "t"}`` each."""
        return [dict(entry, pose=dict(entry["pose"])) for entry in self.entries(self._name(name))]

    def restore(self, name: str | None = None, index: int = 0) -> dict[str, Any]:
        """Put an item back in a past pose (0 = the one before its last change). One undo step;
        the pose it leaves joins its history."""
        name = self._name(name)
        scene = self.session.scene
        node = scene.get_node(name)
        entries = self.log.get(node.id, [])
        if not 0 <= index < len(entries):
            raise CommandError(f"{name} has no pose {index} (it has {len(entries)})")
        if self.session.compute(name, "world_locked"):
            raise CommandError(f"{name} is locked")
        entry = entries.pop(index)
        pose = dict(entry["pose"])
        scene.set_attrs(name, pose)
        self._notify()
        return pose

    def clear(self, name: str | None = None) -> int:
        """Forget an item's pose history. Returns how many poses were dropped."""
        node = self.session.scene.get_node(self._name(name))
        dropped = len(self.log.pop(node.id, []))
        if dropped:
            self._notify()
        return dropped


def activate(ctx: Any) -> None:
    history = PoseHistory(ctx.session)
    history.baseline()
    ctx.provide_service("pose_history", history)
    ctx.on("revision.changed", history.on_revision)
    ctx.on("document.replaced", history.on_replaced)
    ctx.contribute("scene.before_save", history.before_save)
    ctx.command("get", history.get, alias="pose_history", undoable=False, echo=False)
    ctx.command("restore", history.restore, alias="restore_pose", label="Restore pose")
    ctx.command("clear", history.clear, undoable=False)


def activate_ui(ui: Any) -> None:
    from .ui import activate_pose_history_ui

    activate_pose_history_ui(ui)
