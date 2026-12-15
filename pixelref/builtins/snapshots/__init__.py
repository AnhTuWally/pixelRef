"""Snapshots: safe points to come back to, taken on purpose and stored inside the board file.

A snapshot is the board's items as they were (the undo-snapshot form: node JSON without image
bytes), zlib-compressed, plus who took it (the OS account), when, an optional label, the image
ids it needs and a small picture of the board for the panel. Images are not copied: the file's
asset table is shared with the live board, and an image deleted from the board is still saved
while a snapshot needs it (``SceneGraph.asset_keepers``).

The list lives in the scene's ``"snapshots"`` file section. Sections are not part of undo
snapshots, so undo never takes a snapshot away; restoring one is a single undoable step that
changes the board to match it (``core.ops``), after first taking a "Before restoring" snapshot.
"""

from __future__ import annotations

import base64
import time
import uuid
import zlib
from pathlib import Path
from typing import Any, Callable

from pixelref.core import ops
from pixelref.core.identity import Identity, current_identity
from pixelref.core.scene import SceneGraph
from pixelref.core.scene_file import snapshot_copy
from pixelref.plugin_api import CommandError

KEY = "snapshots"
VERSION = 1


def _encode(text: str) -> str:
    return base64.b64encode(zlib.compress(text.encode("utf-8"), 6)).decode("ascii")


def _decode(blob: str) -> str:
    return zlib.decompress(base64.b64decode(blob)).decode("utf-8")


class Snapshots:
    """The board's snapshots (newest last in the file, newest first from ``list()``)."""

    def __init__(self, session: Any) -> None:
        self.session = session
        self.listeners: list[Callable[[], None]] = []
        # Set by the UI: () -> thumbnail section dict ({"mime", "data", …}) or None.
        self.thumbnail_provider: Callable[[], dict[str, Any] | None] | None = None
        # Who takes snapshots here (a collaboration session may set the verified identity).
        self.identity: Callable[[], Identity] = current_identity
        # Collaboration routes snapshot changes through the shared session when set:
        # (action, payload) -> result, or None to act locally.
        self.relay: Callable[[str, dict[str, Any]], Any] | None = None
        self._exporting = False
        session.scene.asset_keepers.append(self._kept_assets)

    # ---- Storage ----------------------------------------------------------------------------

    def _items(self) -> list[dict[str, Any]]:
        section = self.session.scene.sections.get(KEY)
        items = section.get("items") if isinstance(section, dict) else None
        return items if isinstance(items, list) else []

    def _store(self, items: list[dict[str, Any]], dirty: bool = True) -> None:
        sections = self.session.scene.sections
        if items:
            sections[KEY] = {"version": VERSION, "items": items}
        else:
            sections.pop(KEY, None)
        if dirty:
            self.session.mark_unsaved()
        self._notify()

    def _notify(self) -> None:
        for callback in list(self.listeners):
            callback()

    def _kept_assets(self) -> list[str]:
        if self._exporting:
            return []
        found: list[str] = []
        for item in self._items():
            found.extend(a for a in item.get("assets", ()) if isinstance(a, str))
        return found

    def _find(self, snapshot: str) -> dict[str, Any]:
        items = self._items()
        for item in items:
            if item.get("id") == snapshot:
                return item
        # Also accept a label, or a 1-based position in the newest-first list.
        for item in reversed(items):
            if item.get("label") and item.get("label") == snapshot:
                return item
        if str(snapshot).isdigit() and 1 <= int(snapshot) <= len(items):
            return list(reversed(items))[int(snapshot) - 1]
        raise CommandError(f"No snapshot '{snapshot}'")

    # ---- Queries ------------------------------------------------------------------------------

    def summaries(self) -> list[dict[str, Any]]:
        """Snapshots, newest first: ``{"id", "label", "author", "t", "size", "auto", "has_thumbnail"}``."""
        return [{
            "id": item.get("id"), "label": item.get("label", ""), "author": item.get("author") or {},
            "t": item.get("t", 0.0), "size": int(item.get("size", 0)), "auto": bool(item.get("auto")),
            "has_thumbnail": bool(item.get("thumbnail")),
        } for item in reversed(self._items())]

    def thumbnail(self, snapshot: str) -> dict[str, Any] | None:
        return self._find(snapshot).get("thumbnail")

    def usage(self) -> dict[str, int]:
        """Bytes the snapshots add to the file: their layouts and pictures, and the images only
        they still need (deleted from the board since)."""
        scene = self.session.scene
        layout = sum(len(item.get("data", "")) + len((item.get("thumbnail") or {}).get("data", ""))
                     for item in self._items())
        on_board = set(scene.referenced_assets())
        only_kept = {a for a in self._kept_assets() if a not in on_board and a in scene.assets}
        return {"count": len(self._items()), "layout": layout,
                "images": sum(scene.assets[a].size for a in only_kept), "image_count": len(only_kept)}

    def state(self, snapshot: str) -> SceneGraph:
        """The snapshot's board as a separate scene (to compare or preview)."""
        item = self._find(snapshot)
        staging = SceneGraph(types=self.session.types)
        self.session.format.load_into_scene(staging, _decode(item["data"]), keep_assets=True)
        return staging

    # ---- Changes --------------------------------------------------------------------------------

    def take(self, label: str = "", auto: bool = False) -> dict[str, Any]:
        """Take a snapshot of the board as it is now. Returns its summary."""
        session = self.session
        scene = session.scene
        text = session.format.dumps(scene, include_assets=False)
        thumbnail = None
        if self.thumbnail_provider is not None:
            try:
                thumbnail = self.thumbnail_provider()
            except Exception:  # noqa: BLE001 - a picture is a nicety; never fail the snapshot
                thumbnail = None
        blob = _encode(text)
        item = {
            "id": uuid.uuid4().hex, "label": str(label or "").strip(), "author": self.identity().to_dict(),
            "t": round(time.time(), 3), "data": blob, "size": len(blob),
            "assets": scene.referenced_assets(), "hash": ops.state_hash(scene), "auto": bool(auto),
        }
        if thumbnail:
            item["thumbnail"] = thumbnail
        if self.relay is not None and self.relay("take", {"item": item}) is not None:
            return self._summary(item)
        self.add(item)
        return self._summary(item)

    def add(self, item: dict[str, Any]) -> None:
        """Store a snapshot made elsewhere (a collaborator's)."""
        items = [i for i in self._items() if i.get("id") != item.get("id")]
        items.append(item)
        self._store(items)

    @staticmethod
    def _summary(item: dict[str, Any]) -> dict[str, Any]:
        return {"id": item["id"], "label": item["label"], "t": item["t"], "size": item["size"],
                "author": item["author"]}

    def restore(self, snapshot: str) -> dict[str, Any]:
        """Change the board to match a snapshot (one undo step). A "Before restoring" snapshot of
        the board as it was is taken first, so the restore can be taken back any time later."""
        item = self._find(snapshot)
        if self.relay is not None and self.relay("restore", {"id": item["id"]}) is False:
            raise CommandError("On this board only the manager restores snapshots")
        name = item.get("label") or time.strftime("%d %b %H:%M", time.localtime(item.get("t", 0)))
        self.take(f"Before restoring '{name}'", auto=True)
        target = self.state(item["id"])
        scene = self.session.scene
        batch = ops.diff_states(ops.capture(scene), ops.capture(target))
        report = ops.apply_ops(scene, batch)
        return {"snapshot": item["id"], "label": item.get("label", ""), "changes": len(batch),
                "skipped": len(report.skipped)}

    def rename(self, snapshot: str, label: str) -> str:
        item = self._find(snapshot)
        if self.relay is not None and self.relay("rename", {"id": item["id"], "label": label}) is not None:
            return label
        items = self._items()
        for entry in items:
            if entry.get("id") == item["id"]:
                entry["label"] = str(label or "").strip()
        self._store(items)
        return label

    def delete(self, snapshot: str) -> int:
        """Delete a snapshot (frees images only it still needed, from the next save). Returns how
        many are left."""
        item = self._find(snapshot)
        if self.relay is not None and self.relay("delete", {"id": item["id"]}) is not None:
            return len(self._items())
        self.remove(item["id"])
        return len(self._items())

    def remove(self, snapshot_id: str) -> None:
        self._store([i for i in self._items() if i.get("id") != snapshot_id])

    def replace_all(self, items: list[dict[str, Any]]) -> None:
        """Take over another copy's list (joining a shared board)."""
        self._store(list(items), dirty=False)

    # ---- Clean copies ----------------------------------------------------------------------------

    def export_clean(self, path: str, keep_edit_trail: bool = False) -> str:
        """Save a copy of the board without snapshots (and, unless kept, without the edit trail):
        for sending to someone outside the project. The open board is not changed."""
        session = self.session
        scene = session.scene
        target = Path(path)
        if target.suffix.lower() not in (".pxref",):
            target = target.with_suffix(".pxref")
        removed = {KEY: scene.sections.pop(KEY, None)}
        if not keep_edit_trail:
            removed["edit_trail"] = scene.sections.pop("edit_trail", None)
        self._exporting = True
        try:
            snapshot = snapshot_copy(session.format, scene, target)  # a board of its own: a new board id
        finally:
            self._exporting = False
            for key, value in removed.items():
                if value is not None:
                    scene.sections[key] = value
        snapshot.write(target)
        return target.as_posix()


def activate(ctx: Any) -> None:
    snapshots = Snapshots(ctx.session)
    ctx.provide_service("snapshots", snapshots)
    ctx.track(lambda: snapshots._kept_assets in ctx.session.scene.asset_keepers  # noqa: SLF001
              and ctx.session.scene.asset_keepers.remove(snapshots._kept_assets))  # noqa: SLF001
    ctx.on("document.replaced", lambda _e: snapshots._notify())  # noqa: SLF001 - a new list was loaded
    ctx.command("take", snapshots.take, alias="take_snapshot", undoable=False, echo=False)
    ctx.command("list", snapshots.summaries, alias="snapshots", undoable=False, echo=False)
    ctx.command("restore", snapshots.restore, alias="restore_snapshot", label="Restore snapshot")
    ctx.command("rename", snapshots.rename, undoable=False)
    ctx.command("delete", snapshots.delete, alias="delete_snapshot", undoable=False)
    ctx.command("usage", snapshots.usage, undoable=False, echo=False)
    ctx.command("export_clean", snapshots.export_clean, alias="export_clean_copy", undoable=False)


def activate_ui(ui: Any) -> None:
    from .ui import activate_snapshots_ui

    activate_snapshots_ui(ui)


