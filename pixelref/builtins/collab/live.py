"""A shared board, from one app's point of view.

Everyone is a collaborator and edits the board directly. One of them is also the **manager**:
their app writes the ``.pxref`` and relays edits between everyone (``role == "manager"``); the
others are ``"member"``. Being manager is a role, handed over in one click; this module doesn't
care who it is beyond who listens and who connects.

How an edit travels
    Each app reads its own changes after every undo step (``core.ops.Tracker``). The manager's
    app gives its changes the next sequence number at once and sends them to everyone. A
    member's app keeps the change it already shows, sends it, and holds it as *pending* until it
    comes back numbered. Batches from others are applied in number order; a member re-applies its
    pending batches on top, so its screen matches what the manager will have once they arrive.
    Batches that arrive while an undo step is open (someone is dragging) wait until it closes.

Undo
    ``CollabUndo`` replaces the snapshot undo while shared: each person undoes their own batches
    (``ops.invert``), and only where nobody changed the values since.

Images travel as their own frames before the batch that needs them.
"""

from __future__ import annotations

import json
import secrets
import time
from pathlib import Path
from typing import Any, Callable

from PySide6.QtCore import QObject, QTimer, Signal

from pixelref.core import ops
from pixelref.core.identity import Identity, current_identity
from pixelref.core.scene import Asset
from pixelref.core.scene_file import snapshot_copy

from . import auth, livelock, sharecode
from .net import Channel, Listener, local_addresses
from .protocol import PROTOCOL
from .tls import make_credentials

HASH_EVERY = 20  # batches between drift checks
HOLD_SECONDS = 5.0  # a hold nobody renews (its holder froze or dropped) lets go after this
LOCK_WATCH_MS = 2000  # members re-read the live lock this often while the manager is gone
PALETTE = ["#e07a5f", "#3d9be9", "#81b29a", "#f2cc8f", "#c77dff", "#ef476f", "#06d6a0", "#ffd166", "#118ab2"]


def color_for(identity: Identity) -> str:
    digest = sum(ord(ch) for ch in identity.account.lower())
    return PALETTE[digest % len(PALETTE)]


class CollabUndo:
    """Undo/redo of your own batches on a shared board (installed as ``UndoManager.override``)."""

    def __init__(self, live: "LiveBoard") -> None:
        self.live = live
        self.done: list[tuple[str, list[dict[str, Any]]]] = []    # (label, batch) you made
        self.undone: list[tuple[str, list[dict[str, Any]]]] = []  # (label, batch that undid one)
        self.mode: str | None = None

    def can_undo(self) -> bool:
        return bool(self.done)

    def can_redo(self) -> bool:
        return bool(self.undone)

    def undo_label(self) -> str:
        return self.done[-1][0] if self.done else ""

    def redo_label(self) -> str:
        return self.undone[-1][0] if self.undone else ""

    def pushed(self, label: str, batch: list[dict[str, Any]]) -> None:
        """A batch of yours went out: what undo takes back (or redo, after an undo)."""
        if self.mode == "undo":
            self.undone.append((label, batch))
        elif self.mode == "redo":
            self.done.append((label, batch))
        else:
            self.done.append((label, batch))
            self.undone.clear()

    def _step(self, source: list, mode: str) -> str | None:
        if not source:
            return None
        label, batch = source.pop()
        session = self.live.session
        self.mode = mode
        try:
            with session.undo.chunk(f"{mode.title()} {label}".strip()):
                report = ops.apply_ops(session.scene, ops.invert(batch), only_if_current=True)
        finally:
            self.mode = None
        session.notify_changed(mode)
        if report.skipped or not report.touched:
            self.live.notice(f"Part of '{label}' was changed by someone else since, so it was left as it is")
        return label

    def undo(self) -> str | None:
        return self._step(self.done, "undo")

    def redo(self) -> str | None:
        return self._step(self.undone, "redo")


class LiveBoard(QObject):
    """One app's part in a shared board (manager or member). Signals for the UI:
    ``changed`` (peers, role, holds…), ``ended(reason)``, ``noticed(text)``, ``relayed(channel,
    peer id, payload)``."""

    changed = Signal()
    ended = Signal(str)
    noticed = Signal(str)
    relayed = Signal(str, str, dict)
    hold_refused = Signal(str)       # peer id of whoever holds what you tried to move
    manager_lost = Signal(str, bool)  # name of the manager who left, whether you may take over
    saved = Signal(str)               # name of whoever asked for the save

    def __init__(self, session: Any, identity: Identity | None = None, display: str = "",
                 color: str = "") -> None:
        super().__init__()
        self.session = session
        self.identity = identity or current_identity()
        self.display = display or self.identity.user
        self.color = color or color_for(self.identity)
        self.role: str | None = None
        self.peer_id = ""
        self.peers: dict[str, dict[str, Any]] = {}
        self.tracker: ops.Tracker | None = None
        self.undo = CollabUndo(self)
        self.board_path: Path | None = None
        self.password = ""
        self.strict = False
        self.allow: list[str] = []
        # (client factory, server factory) for Negotiate; None: pyspnego's own (tests pass fakes)
        self.negotiate_factories: tuple[Any, Any] = (None, None)
        self._negotiator: Any = None
        self._connect_host = ""
        self._queue: list[tuple[dict[str, Any], bytes]] = []
        self._flush_timer = QTimer(self)
        self._flush_timer.setInterval(80)
        self._flush_timer.timeout.connect(self._flush)
        # manager
        self.listener: Listener | None = None
        self.channels: dict[str, Channel] = {}
        self.credentials = None
        self.port = 0
        self.token = ""
        self.code_secret = ""
        self.lock: dict[str, Any] | None = None
        self.seq = 0
        self._known_assets: dict[str, set[str]] = {}  # peer id -> asset ids it has
        # member
        self.link: Channel | None = None
        self.via_code = False
        self.pending: list[dict[str, Any]] = []
        self.cseq = 0
        self.last_seq = 0
        self._incoming_assets: dict[str, Asset] = {}
        self._manager_assets: set[str] = set()
        self._joined: Callable[[bool, str], None] | None = None
        self._unsubscribe: list[Any] = []  # Disposables of the session events
        # soft locks: node id -> peer id holding it (a drag in progress)
        self.holds: dict[str, str] = {}
        self.my_holds: list[str] = []
        self._hold_times: dict[str, float] = {}
        # saving: the manager's app saves with this (the UI swaps in File > Save's own path)
        self.save_now: Callable[[], Any] = self._default_save
        self._save_requester = ""
        self._heartbeat = QTimer(self)
        self._heartbeat.setInterval(int(livelock.HEARTBEAT_SECONDS * 1000))
        self._heartbeat.timeout.connect(self._beat)
        # the manager left: members wait (watching the lock) for someone to take over
        self.orphaned = False
        self.manager_count = 0
        self._lock_watch = QTimer(self)
        self._lock_watch.setInterval(LOCK_WATCH_MS)
        self._lock_watch.timeout.connect(self._watch_lock)
        self._carry: list[dict[str, Any]] = []  # pending edits to send again after reconnecting
        self._connecting = False

    # ---- Shared plumbing ----------------------------------------------------------------------

    @property
    def active(self) -> bool:
        return self.role is not None

    @property
    def is_manager(self) -> bool:
        return self.role == "manager"

    def notice(self, text: str) -> None:
        self.noticed.emit(text)

    def _services(self) -> tuple[Any, Any]:
        services = self.session.services
        return services.get("edit_trail"), services.get("snapshots")

    def _begin(self, role: str) -> None:
        for unsubscribe in self._unsubscribe:  # switching roles (a hand-off): start clean
            unsubscribe.dispose()
        self.role = role
        self.orphaned = False
        self._lock_watch.stop()
        self.tracker = ops.Tracker(self.session.scene)
        self.session.undo.override = self.undo
        self.session.save_guard = self._guard_save
        trail, snapshots = self._services()
        if trail is not None:
            trail.capture_local = False
            trail.sync()
        if snapshots is not None:
            snapshots.relay = self._snapshot_relay
        on = self.session.events.on
        self._unsubscribe = [on("revision.changed", self._on_revision),
                             on("document.replaced", self._on_replaced),
                             on("scene.saved", self._on_scene_saved)]
        self._flush_timer.start()
        if role == "manager" and self.lock is not None:
            self._heartbeat.start()
        else:
            self._heartbeat.stop()

    def _stop_local(self, reason: str) -> None:
        if self.role is None:
            return
        self.role = None
        self.orphaned = False
        self._flush_timer.stop()
        self._heartbeat.stop()
        self._lock_watch.stop()
        for unsubscribe in self._unsubscribe:
            unsubscribe.dispose()
        self._unsubscribe = []
        if self.session.undo.override is self.undo:
            self.session.undo.override = None
        if self.session.save_guard == self._guard_save:
            self.session.save_guard = None
        trail, snapshots = self._services()
        if trail is not None:
            trail.capture_local = True
            trail.sync()
        if snapshots is not None:
            snapshots.relay = None
        self.peers.clear()
        self.holds.clear()
        self.my_holds = []
        self.ended.emit(reason)
        self.changed.emit()

    def _on_revision(self, event: Any) -> None:
        if event.payload.get("event") != "checkpoint" or self.tracker is None:
            return
        batch = self.tracker.changes()
        if batch:
            self._local_batch(batch, str(event.payload.get("label") or ""))
        self._flush()

    def _on_replaced(self, event: Any) -> None:
        reason = event.payload.get("reason")
        if reason in ("open", "new") and self.active:
            self.leave("the board was closed")
            return
        if self.tracker is not None and reason == "undo":  # a cancelled drag put the board back
            batch = self.tracker.changes()
            if batch:
                self._local_batch(batch, "Cancel")
        self._flush()

    def _local_batch(self, batch: list[dict[str, Any]], label: str) -> None:
        kind = self.undo.mode
        self.undo.pushed(label, batch)
        if self.is_manager:
            self._sequence(self.peer_id, batch, label, kind, cseq=None)
        else:
            self.cseq += 1
            message = {"t": "batch", "cseq": self.cseq, "ops": batch, "label": label, "kind": kind}
            self.pending.append(message)
            self._send_assets_for(batch)
            if self.link is not None:
                self.link.send(message)

    def _record_trail(self, author: str, batch: list[dict[str, Any]], when: float, label: str,
                      kind: str | None) -> None:
        trail, _snapshots = self._services()
        if trail is None:
            return
        peer = self.peers.get(author) or {}
        who = Identity.from_dict(peer.get("identity") or {"user": "unknown"})
        trail.record(batch, who, when=when, label=label, override={"undo": "undone", "redo": "redone"}.get(kind or ""))
        trail.sync()

    def _apply(self, batch: list[dict[str, Any]]) -> ops.ApplyReport:
        report = ops.apply_ops(self.session.scene, batch)
        return report

    def _after_apply(self) -> None:
        if self.tracker is not None:
            self.tracker.sync()
        trail, _snapshots = self._services()
        if trail is not None:
            trail.sync()
        self.session.notify_changed("collab")
        self.session.mark_unsaved()

    def _can_apply_now(self) -> bool:
        return not self.session.undo.in_chunk

    def _flush(self) -> None:
        while self._queue and self._can_apply_now():
            message, blob = self._queue.pop(0)
            self._dispatch(message, blob)
        if self.is_manager and self._hold_times:
            self._expire_holds()

    # ---- Soft locks (holding items while dragging them) ----------------------------------------------

    def holder(self, node_id: str) -> dict[str, Any] | None:
        """The person (peer entry) holding a node, unless it is you or nobody."""
        peer_id = self.holds.get(node_id)
        if not peer_id or peer_id == self.peer_id:
            return None
        return self.peers.get(peer_id)

    def hold(self, node_ids: list[str]) -> dict[str, Any] | None:
        """You started dragging these: hold them. Returns who already holds one, if anybody."""
        if not self.active:
            return None
        for node_id in node_ids:
            other = self.holder(node_id)
            if other is not None:
                return other
        self.my_holds = list(node_ids)
        if not node_ids:
            return None
        if self.is_manager:
            self._grant(self.peer_id, self.my_holds)
        elif self.link is not None:
            self.link.send({"t": "hold", "ids": self.my_holds})
        return None

    def renew_hold(self) -> None:
        """Still dragging (called while the drag goes on)."""
        if not self.my_holds or not self.active:
            return
        if self.is_manager:
            now = time.monotonic()
            for node_id in self.my_holds:
                if self.holds.get(node_id) == self.peer_id:
                    self._hold_times[node_id] = now
        elif self.link is not None:
            self.link.send({"t": "hold", "ids": self.my_holds})

    def release(self) -> None:
        """The drag ended or was cancelled."""
        if not self.my_holds or not self.active:
            self.my_holds = []
            return
        self.my_holds = []
        if self.is_manager:
            self._release_peer(self.peer_id)
        elif self.link is not None:
            self.link.send({"t": "release"})

    def _grant(self, peer_id: str, node_ids: list[str]) -> None:
        taken = [i for i in node_ids if self.holds.get(i) not in (None, peer_id)]
        if taken:
            by = self.holds[taken[0]]
            if peer_id == self.peer_id:
                self.hold_refused.emit(by)
            elif peer_id in self.channels:
                self.channels[peer_id].send({"t": "hold_refused", "by": by})
            return
        now = time.monotonic()
        changed = False
        for node_id in node_ids:
            changed = changed or self.holds.get(node_id) != peer_id
            self.holds[node_id] = peer_id
            self._hold_times[node_id] = now
        if changed:
            self._send_holds()

    def _release_peer(self, peer_id: str) -> None:
        gone = [i for i, holder in self.holds.items() if holder == peer_id]
        for node_id in gone:
            del self.holds[node_id]
            self._hold_times.pop(node_id, None)
        if gone:
            self._send_holds()

    def _expire_holds(self) -> None:
        now = time.monotonic()
        stale = [i for i, t in self._hold_times.items() if now - t > HOLD_SECONDS]
        for node_id in stale:
            self.holds.pop(node_id, None)
            self._hold_times.pop(node_id, None)
        if stale:
            self._send_holds()

    def _send_holds(self) -> None:
        self._broadcast({"t": "holds", "holds": self.holds})
        self.changed.emit()

    def _on_hold(self, message: dict[str, Any], _blob: bytes) -> None:
        if self.is_manager:
            self._grant(message["_from"], [str(i) for i in message.get("ids") or []])

    def _on_release(self, message: dict[str, Any], _blob: bytes) -> None:
        if self.is_manager:
            self._release_peer(message["_from"])

    def _on_holds(self, message: dict[str, Any], _blob: bytes) -> None:
        self.holds = dict(message.get("holds") or {})
        self.changed.emit()

    def _on_hold_refused(self, message: dict[str, Any], _blob: bytes) -> None:
        self.hold_refused.emit(str(message.get("by") or ""))

    # ---- Saving ------------------------------------------------------------------------------------

    def _default_save(self) -> Any:
        if self.session.scene_path is None:
            return None
        return self.session.save_file(self.session.scene_path)

    def _guard_save(self, target: Path) -> Path | None:
        """``Session.save_guard`` while shared: the manager's app writes the shared file; anyone
        else's Save asks it to; saving somewhere else writes a private copy."""
        shared = self.board_path or self.session.scene_path
        is_shared_file = shared is not None and Path(target).resolve() == Path(shared).resolve()
        if self.is_manager:
            if self.lock is not None and self.board_path is not None \
                    and not livelock.still_mine(self.board_path, self.lock):
                self._lost_management()
                from pixelref.core.errors import SceneError

                raise SceneError("Someone else manages this board now; your app no longer saves it")
            if self.board_path is None or is_shared_file:
                return None
        elif is_shared_file:
            if self.link is None:
                from pixelref.core.errors import SceneError

                raise SceneError("Nobody manages this board right now, so it can't be saved. "
                                 "Become the manager, or use Save As for a copy of your own.")
            self.link.send({"t": "save_request"})
            return Path(target)
        snapshot = snapshot_copy(self.session.format, self.session.scene, target)  # a copy: a board id of its own
        snapshot.write(Path(target))
        self.notice(f"Saved a copy: {Path(target).name} (the shared board is unchanged)")
        return Path(target)

    def _on_save_request(self, message: dict[str, Any], _blob: bytes) -> None:
        if not self.is_manager:
            return
        sender = message["_from"]
        if self.strict:
            self.channels[sender].send({"t": "notice", "text": "Only the manager saves this board"})
            return
        self._save_requester = sender
        try:
            path = self.save_now()
        except Exception as exc:  # noqa: BLE001
            path = None
            self.notice(f"Save failed: {exc}")
        finally:
            self._save_requester = ""
        if path is None and sender in self.channels:
            self.channels[sender].send({"t": "notice", "text": "The manager's board isn't saved to a file yet"})

    def _on_scene_saved(self, event: Any) -> None:
        if not self.is_manager or event.payload.get("collab"):
            return
        by = self._save_requester or self.peer_id
        self._broadcast({"t": "saved", "by": by, "path": event.payload.get("path", "")})
        self.saved.emit(self._name(by))

    def _on_saved(self, message: dict[str, Any], _blob: bytes) -> None:
        if self.is_manager:
            return
        self.session.mark_saved()
        self.session.events.emit("scene.saved", {"path": str(message.get("path") or ""), "collab": True})
        self.saved.emit(self._name(str(message.get("by") or "")))

    def _on_notice(self, message: dict[str, Any], _blob: bytes) -> None:
        self.notice(str(message.get("text") or ""))

    def _name(self, peer_id: str) -> str:
        peer = self.peers.get(peer_id)
        return peer["display"] if peer else "someone"

    # ---- The manager role ---------------------------------------------------------------------------

    def _publish_people(self) -> None:
        """Manager: write who is on the board into the live lock, so people opening the board (or
        seeing it in their list of live boards) know who they would join."""
        if not self.is_manager or self.lock is None or self.board_path is None:
            return
        people = [p["display"] for p in self.peers.values() if p.get("manager")]
        people += [p["display"] for p in self.peers.values() if not p.get("manager")]
        livelock.update(self.board_path, self.lock, people=people)

    def _beat(self) -> None:
        if self.is_manager and self.lock is not None and self.board_path is not None:
            if not livelock.heartbeat(self.board_path, self.lock):
                self._lost_management()

    def _lost_management(self) -> None:
        """The lock names someone else now (we were cut off and they took over): stop saving and
        join them."""
        if not self.is_manager or self.board_path is None:
            return
        path = self.board_path
        self.notice("Someone else manages this board now: joining them (your app no longer saves it)")
        self._shutdown_hub("another manager took over")
        self.lock = None
        self.role = "member"
        self._rejoin(path)

    def _shutdown_hub(self, reason: str) -> None:
        self._heartbeat.stop()
        for channel in list(self.channels.values()):
            channel.close(reason)
        self.channels.clear()
        if self.listener is not None:
            self.listener.close()
            self.listener = None

    def make_manager(self, peer_id: str) -> None:
        """Hand the manager role to someone (they must be able to write the board's folder)."""
        if not self.is_manager:
            raise RuntimeError("Only the manager can hand the role over")
        peer = self.peers.get(peer_id)
        if peer is None or peer_id == self.peer_id:
            raise RuntimeError("Pick someone else on the board")
        if not peer.get("can_manage"):
            raise RuntimeError(f"{peer['display']} can't write to the board's folder (or joined with a code)")
        try:
            self.save_now()
        except Exception as exc:  # noqa: BLE001
            self.notice(f"Saving before the hand-off failed: {exc}")
        self.channels[peer_id].send({"t": "become_manager", "count": int((self.lock or {}).get("manager_count", 0))})

    def _on_become_manager(self, message: dict[str, Any], _blob: bytes) -> None:
        """The manager handed the role to us: start managing, then tell them where we are."""
        if self.is_manager or self.board_path is None:
            return
        path = self.board_path
        old_link, self.link = self.link, None
        carry = list(self.pending)
        self.pending.clear()
        self.role = None
        try:
            self.host(path, port=0, password=self.password, expected_count=int(message.get("count", 0)),
                      takeover=True)
        except (OSError, RuntimeError) as exc:
            self.link = old_link
            self.role = "member"
            self.notice(f"Couldn't take over: {exc}")
            return
        for item in carry:  # already on our screen; now they are simply part of our board
            del item
        if old_link is not None:
            old_link.send({"t": "moved"})
            old_link.close("handed over")
        self.save_now()
        self.notice("You are now the manager of this board")

    def _on_moved(self, message: dict[str, Any], _blob: bytes) -> None:
        """Manager: the new manager is up; tell everyone to follow, then follow ourselves."""
        if self.is_manager:
            path = self.board_path
            self._broadcast({"t": "follow"})
            self._shutdown_hub("handed over")
            self.lock = None
            self.role = "member"
            if path is not None:
                self._rejoin(path)

    def _on_follow(self, _message: dict[str, Any], _blob: bytes) -> None:
        if self.is_manager or self.board_path is None:
            return
        self._rejoin(self.board_path)

    def _rejoin(self, path: Path) -> None:
        """Connect to whoever the lock names now, keeping our unsent edits to send again."""
        self._carry = self._carry + list(self.pending)
        self.pending.clear()
        self.holds.clear()
        link, self.link = self.link, None
        if link is not None:
            link.closed.disconnect()
            link.close("following the new manager")
        self.orphaned = True
        self._lock_watch.start()
        self._watch_lock()

    def _watch_lock(self) -> None:
        """While orphaned: has someone taken over? Then join them."""
        if not self.orphaned or self.board_path is None or self.link is not None:
            return
        lock = livelock.read(self.board_path)
        if not livelock.is_fresh(lock) or int(lock.get("manager_count", 0)) <= self.manager_count:
            return
        self.manager_count = int(lock.get("manager_count", 0))
        self._reconnect(lock)

    def _reconnect(self, lock: dict[str, Any]) -> None:
        self._carry = self._carry + list(self.pending)  # edits made while nobody managed
        self.pending.clear()
        self._join_key = auth.join_key(str(lock["token"]), self.password)
        self._join_board = self.board_path
        self._joined = self._rejoined
        self._connecting = True
        self._reasons = []
        self._try_hosts(self._reachable(list(lock.get("addresses") or []), lock), int(lock["port"]),
                        str(lock["fingerprint"]))

    def _rejoined(self, ok: bool, reason: str) -> None:
        if not ok:
            self.notice(f"Couldn't reach the new manager: {reason}")
            return
        manager = next((p["display"] for p in self.peers.values() if p.get("manager")), "someone")
        self.notice(f"{manager} is now the manager")
        carry, self._carry = self._carry, []
        for message in carry:  # our edits the old manager never confirmed: apply and send again
            ops.apply_ops(self.session.scene, message["ops"])
            self._after_apply()
            self.cseq += 1
            again = dict(message, cseq=self.cseq)
            self.pending.append(again)
            self._send_assets_for(again["ops"])
            if self.link is not None:
                self.link.send(again)

    def can_take_over(self) -> bool:
        return (self.orphaned and self.board_path is not None and not self.via_code
                and livelock.can_write(self.board_path.parent))

    def become_manager(self) -> bool:
        """The manager left: take over (the first click wins). Saves straight away."""
        if not self.can_take_over():
            return False
        lock = livelock.read(self.board_path)
        if livelock.is_fresh(lock) and int(lock.get("manager_count", 0)) > self.manager_count:
            self._watch_lock()  # someone was quicker: join them
            return False
        expected = int(lock.get("manager_count", 0)) if lock else None
        self.role = None
        try:
            self.host(self.board_path, port=0, password=self.password, expected_count=expected,
                      takeover=True)
        except (OSError, RuntimeError) as exc:
            self.role = "member"
            self.notice(f"Couldn't take over: {exc}")
            self._watch_lock()
            return False
        self._carry = []
        try:
            self.save_now()
        except Exception as exc:  # noqa: BLE001
            self.notice(f"Saving failed: {exc}")
        self.notice("You are now the manager of this board (saved)")
        return True

    # ---- Starting a shared board (manager) -------------------------------------------------------

    def host(self, board_path: str | Path | None = None, port: int = 0, password: str = "",
             expected_count: int | None = None, takeover: bool = False) -> dict[str, Any]:
        """Share the open board: listen for joiners and (with a path) write the live lock.
        ``takeover``: we were a member and become the manager (a hand-off or Become manager)."""
        if self.active and not takeover:
            raise RuntimeError("This board is already shared")
        self.password = password
        self.credentials = make_credentials()
        self.listener = Listener(self.credentials, self)
        self.listener.joined.connect(self._on_join)
        self.listener.failed.connect(
            lambda why: self.notice(f"Someone tried to join but the secure connection failed: {why}"))
        self.port = self.listener.listen(port)
        self.token = secrets.token_hex(16)
        self.code_secret = sharecode.new_secret()
        self.peer_id = "p" + secrets.token_hex(4)
        self.board_path = Path(board_path) if board_path else None
        if self.board_path is not None:
            info = {"manager": self.identity.to_dict(), "display": self.display, "addresses": local_addresses(),
                    "port": self.port, "fingerprint": self.credentials.fingerprint, "token": self.token,
                    "password": bool(password), "protocol": PROTOCOL}
            self.lock = livelock.claim(self.board_path, info, expected_count, at_least=self.manager_count)
            if self.lock is None:
                self.listener.close()
                self.listener = None
                raise RuntimeError("Someone else started managing this board at the same moment")
            self.manager_count = int(self.lock.get("manager_count", 0))
        self.seq = 0
        self.channels.clear()
        self._known_assets.clear()
        self.peers = {self.peer_id: self._peer_entry(self.identity, self.display, self.color, manager=True,
                                                     can_manage=True, via_code=False)}
        self._begin("manager")
        self._publish_people()
        self.changed.emit()
        return {"port": self.port, "fingerprint": self.credentials.fingerprint, "token": self.token}

    def share_code(self, host: str | None = None) -> str:
        if not self.is_manager or self.credentials is None:
            raise RuntimeError("Only the manager's app makes share codes")
        address = host or next((a for a in local_addresses() if a != "127.0.0.1"), "127.0.0.1")
        return sharecode.ShareCode(address, self.port, self.code_secret, self.credentials.fingerprint[:8]).text()

    def new_share_code(self) -> str:
        """A new code; codes given out before stop working."""
        self.code_secret = sharecode.new_secret()
        return self.share_code()

    @staticmethod
    def _peer_entry(identity: Identity, display: str, color: str, manager: bool, can_manage: bool,
                    via_code: bool) -> dict[str, Any]:
        return {"identity": identity.to_dict(), "display": display, "color": color, "manager": manager,
                "can_manage": can_manage, "via_code": via_code, "level": None}

    def _on_join(self, channel: Channel) -> None:
        server_nonce = auth.nonce()
        channel.info = {"nonce": server_nonce, "state": "challenge"}
        channel.message.connect(lambda m, b, c=channel: self._from_member(c, m, b))
        channel.closed.connect(lambda reason, c=channel: self._member_left(c, reason))
        channel.send({"t": "challenge", "nonce": server_nonce, "password": bool(self.password),
                      "protocol": PROTOCOL, "negotiate": self._can_negotiate(), "strict": self.strict})

    def _keys(self) -> dict[str, bytes]:
        return {"token": auth.join_key(self.token, self.password),
                "code": auth.join_key(self.code_secret, self.password)}

    def _from_member(self, channel: Channel, message: dict[str, Any], blob: bytes) -> None:
        state = channel.info.get("state")
        kind = message.get("t")
        if state == "negotiate":
            if kind == "negotiate":
                self._negotiate_step(channel, str(message.get("token") or ""))
            else:
                channel.abort("expected the account check")
            return
        if state == "challenge":
            if kind != "hello":
                channel.abort("expected hello")
                return
            self._hello(channel, message)
            return
        peer_id = channel.info.get("peer")
        if not peer_id:
            return
        if kind in ("batch", "asset") and not self._can_apply_now():
            self._queue.append((dict(message, _from=peer_id), blob))
            return
        self._dispatch(dict(message, _from=peer_id), blob)

    def _hello(self, channel: Channel, message: dict[str, Any]) -> None:
        via_code = bool(message.get("via_code"))
        key = self._keys()["code" if via_code else "token"]
        if not auth.check(key, channel.info["nonce"], str(message.get("nonce", "")), "member",
                          str(message.get("proof", ""))):
            channel.send({"t": "refused", "reason": "wrong password or expired invitation"})
            channel.close("refused")
            return
        channel.info.update(hello=message, key=key)
        token = message.get("negotiate")
        if token and self._can_negotiate():
            try:
                channel.info["negotiate"] = auth.NegotiateServer(factory=self.negotiate_factories[1])
            except Exception:  # noqa: BLE001  (no domain here: the account stays as reported)
                self._admit(channel, None)
                return
            channel.info["state"] = "negotiate"
            self._negotiate_step(channel, str(token))
            return
        self._admit(channel, None)

    # Verifying the account: Negotiate (Kerberos / NTLM) inside the TLS connection, when both apps
    # have pyspnego. The domain names the account; it is used instead of the reported one.

    def _can_negotiate(self) -> bool:
        return any(self.negotiate_factories) or auth.negotiate_available()

    def _negotiate_step(self, channel: Channel, token: str) -> None:
        server = channel.info["negotiate"]
        try:
            out = server.step(token)
        except Exception:  # noqa: BLE001  (a failed handshake: not verified)
            self._admit(channel, None)
            return
        if server.complete:
            self._admit(channel, server.account)
        elif out:
            channel.send({"t": "negotiate", "token": out})
        else:
            self._admit(channel, None)

    def _admit(self, channel: Channel, verified: tuple[str, str] | None) -> None:
        """Let a joiner in (or refuse them by this board's rules) once we know who they are."""
        message = channel.info.pop("hello")
        key = channel.info.pop("key")
        channel.info.pop("negotiate", None)
        via_code = bool(message.get("via_code"))
        identity = Identity.from_dict(message.get("identity") or {}).with_verified(False)
        if verified is not None and verified[1]:
            domain, user = verified
            identity = Identity(user=user, domain=domain or identity.domain, sid=identity.sid,
                                machine=identity.machine, verified=True)
        if self.strict and not identity.verified:
            channel.send({"t": "refused", "reason": "this board only accepts accounts verified by the domain"})
            channel.close("refused")
            return
        if self.allow and identity.account.lower() not in {a.lower() for a in self.allow} \
                and identity.user.lower() not in {a.lower() for a in self.allow}:
            channel.send({"t": "refused", "reason": f"{identity.account} is not on this board's list"})
            channel.close("refused")
            return
        peer_id = "p" + secrets.token_hex(4)
        channel.info.update(state="member", peer=peer_id)
        self.channels[peer_id] = channel
        self.peers[peer_id] = self._peer_entry(identity, str(message.get("display") or identity.user),
                                               str(message.get("color") or color_for(identity)), manager=False,
                                               can_manage=bool(message.get("can_write")) and not via_code,
                                               via_code=via_code)
        scene = self.session.scene
        snapshot = self.session.format.snapshot(scene)
        for asset_id, name, mime, _size, data in snapshot.assets:
            channel.send({"t": "asset", "id": asset_id, "mime": mime, "name": name}, data)
        self._known_assets[peer_id] = {a[0] for a in snapshot.assets}
        channel.send({"t": "welcome", "you": peer_id, "seq": self.seq, "peers": self.peers,
                      "manager_count": self.manager_count,
                      "proof": auth.proof(key, channel.info["nonce"], str(message.get("nonce", "")), "manager"),
                      "board": snapshot.payload, "path": self.board_path.as_posix() if self.board_path else ""})
        self._broadcast({"t": "peers", "peers": self.peers}, exclude=peer_id)
        self.changed.emit()
        self.notice(f"{self.peers[peer_id]['display']} joined")
        self._publish_people()

    def _member_left(self, channel: Channel, reason: str) -> None:
        peer_id = channel.info.get("peer")
        if not peer_id or peer_id not in self.channels:
            return
        del self.channels[peer_id]
        self._known_assets.pop(peer_id, None)
        self._release_peer(peer_id)
        peer = self.peers.pop(peer_id, None)
        if self.is_manager:
            self._broadcast({"t": "peers", "peers": self.peers})
            self.changed.emit()
            if peer:
                self.notice(f"{peer['display']} left")
            self._publish_people()

    def _broadcast(self, message: dict[str, Any], blob: bytes = b"", exclude: str | None = None) -> None:
        for peer_id, channel in list(self.channels.items()):
            if peer_id != exclude:
                channel.send(message, blob)

    def _sequence(self, author: str, batch: list[dict[str, Any]], label: str, kind: str | None,
                  cseq: int | None) -> None:
        """Manager: number a batch (already applied here) and send it to everyone."""
        self.seq += 1
        when = round(time.time(), 1)
        self._send_assets_to_members(batch)
        message = {"t": "batch", "seq": self.seq, "author": author, "ops": batch, "label": label, "kind": kind,
                   "when": when}
        if cseq is not None:
            message["cseq"] = cseq
        self._broadcast(message)
        self._record_trail(author, batch, when, label, kind)
        if self.seq % HASH_EVERY == 0:
            self._broadcast({"t": "hash", "seq": self.seq, "hash": ops.state_hash(self.session.scene)})

    def _send_assets_to_members(self, batch: list[dict[str, Any]]) -> None:
        needed = ops.batch_assets(batch, self.session.scene)
        if not needed:
            return
        scene = self.session.scene
        for peer_id, channel in self.channels.items():
            known = self._known_assets.setdefault(peer_id, set())
            for asset_id in needed - known:
                asset = scene.assets.get(asset_id)
                if asset is not None:
                    channel.send({"t": "asset", "id": asset_id, "mime": asset.mime, "name": asset.name}, asset.data)
                    known.add(asset_id)

    # ---- Joining a shared board (member) ---------------------------------------------------------

    def join(self, host: str | list[str], port: int, fingerprint: str, secret: str, via_code: bool = False,
             password: str = "", done: Callable[[bool, str], None] | None = None,
             board_path: str | Path | None = None) -> None:
        """Connect to the manager's app; ``done(ok, reason)`` is called once it is settled."""
        if self.active:
            raise RuntimeError("Already on a shared board")
        hosts = self._reachable([host] if isinstance(host, str) else list(host))
        self.via_code = via_code
        self.password = password
        self._joined = done
        self._join_key = auth.join_key(secret, password)
        self._join_board = Path(board_path) if board_path else None
        self._connecting = True
        self._reasons = []
        self._try_hosts(hosts, int(port), fingerprint)

    def _reachable(self, hosts: list[str], lock: dict[str, Any] | None = None) -> list[str]:
        """The manager's addresses worth trying from here. Loopback reaches only this computer, so
        it is tried only when the manager's app runs here (or nothing else is known)."""
        here = lock is None or str((lock.get("manager") or {}).get("machine", "")).lower() in ("", self.identity.machine.lower())
        outside = [h for h in hosts if not h.startswith("127.")]
        loopback = [h for h in hosts if h.startswith("127.")]
        return outside + loopback if here or not outside else outside

    def _try_hosts(self, hosts: list[str], port: int, fingerprint: str) -> None:
        if not hosts:
            reasons = getattr(self, "_reasons", [])
            self._reasons = []
            self._join_failed("; ".join(reasons) if reasons else "could not reach the manager")
            return
        host, rest = hosts[0], hosts[1:]
        self._connect_host = host
        channel = Channel(parent=self)
        self.link = channel
        self._client_nonce = auth.nonce()

        def closed(reason: str, c: Channel = channel) -> None:
            if self.link is not c:
                return
            if self._connecting:  # never got in: try the next address
                self.link = None
                self._last_reason = reason
                self._reasons = getattr(self, "_reasons", []) + [f"{host}: {reason}"]
                self._try_hosts(rest, port, fingerprint)
            else:
                self._manager_gone(reason)

        channel.closed.connect(closed)
        channel.message.connect(self._from_manager)
        channel.connect_to(host, port, fingerprint)

    def _join_failed(self, reason: str) -> None:
        self.link = None
        self._connecting = False
        callback, self._joined = self._joined, None
        if callback is not None:
            callback(False, reason)

    def _from_manager(self, message: dict[str, Any], blob: bytes) -> None:
        kind = message.get("t")
        if kind == "challenge":
            self.strict = bool(message.get("strict"))
            from pixelref.builtins.collab.livelock import can_write

            can_manage = bool(self._join_board) and can_write(self._join_board.parent)
            first_token = None
            self._negotiator = None
            if message.get("negotiate") and self._can_negotiate():
                try:
                    self._negotiator = auth.NegotiateClient(hostname=self._connect_host,
                                                            factory=self.negotiate_factories[0])
                    first_token = self._negotiator.step(None)
                except Exception:  # noqa: BLE001  (no domain ticket: join as reported)
                    self._negotiator, first_token = None, None
            self.link.send({"t": "hello", "protocol": PROTOCOL, "identity": self.identity.to_dict(),
                            "negotiate": first_token,
                            "display": self.display, "color": self.color, "via_code": self.via_code,
                            "can_write": can_manage, "nonce": self._client_nonce,
                            "proof": auth.proof(self._join_key, message["nonce"], self._client_nonce, "member")})
            self._server_nonce = message["nonce"]
            return
        if kind == "negotiate":
            out = None
            if self._negotiator is not None:
                try:
                    out = self._negotiator.step(str(message.get("token") or ""))
                except Exception:  # noqa: BLE001
                    out = None
            self.link.send({"t": "negotiate", "token": out or ""})
            return
        if kind == "refused":
            self._last_reason = str(message.get("reason") or "refused")
            if self.link is not None:
                link, self.link = self.link, None
                link.abort(self._last_reason)
            self._join_failed(self._last_reason)
            return
        if kind == "welcome":
            if not auth.check(self._join_key, self._server_nonce, self._client_nonce, "manager",
                              str(message.get("proof", ""))):
                self.link.abort("the manager's app could not prove it knows the invitation")
                return
            self._welcome(message)
            return
        if kind in ("batch", "asset", "state") and not self._can_apply_now():
            self._queue.append((message, blob))
            return
        self._dispatch(message, blob)

    def _welcome(self, message: dict[str, Any]) -> None:
        session = self.session
        self.peer_id = str(message["you"])
        self.peers = dict(message.get("peers") or {})
        self.last_seq = int(message.get("seq", 0))
        self.manager_count = max(self.manager_count, int(message.get("manager_count", 0)))
        self._connecting = False
        self.undo.done.clear()
        self.undo.undone.clear()
        self._load_board(message["board"])
        if self._join_board is not None:
            session.scene_path = self._join_board
        self.board_path = self._join_board
        self._begin("member")
        callback, self._joined = self._joined, None
        self.changed.emit()
        if callback is not None:
            callback(True, "")

    def _load_board(self, payload: dict[str, Any]) -> None:
        session = self.session
        session.format.load_into_scene(session.scene, json.dumps(payload), keep_assets=False)
        session.scene.assets.update(self._incoming_assets)
        self._manager_assets |= set(self._incoming_assets)
        self._incoming_assets.clear()
        session.undo.reset()
        session.selection.clear()
        session.events.emit("document.replaced", {"reason": "collab"})
        session.mark_saved()

    def _send_assets_for(self, batch: list[dict[str, Any]]) -> None:
        if self.link is None:
            return
        scene = self.session.scene
        for asset_id in ops.batch_assets(batch, scene) - self._manager_assets:
            asset = scene.assets.get(asset_id)
            if asset is not None:
                self.link.send({"t": "asset", "id": asset_id, "mime": asset.mime, "name": asset.name}, asset.data)
                self._manager_assets.add(asset_id)

    def _manager_gone(self, reason: str) -> None:
        """The connection to the manager's app ended. Members who opened the board from its
        folder keep working and wait for someone to become manager; code joiners stop."""
        self.link = None
        if self.board_path is None or self.via_code or self.orphaned:
            self.pending.clear()
            self._stop_local(f"The manager's app is gone ({reason})")
            return
        manager = next((p["display"] for p in self.peers.values() if p.get("manager")), "The manager")
        self._carry = list(self.pending)
        self.pending.clear()
        self.peers = {pid: p for pid, p in self.peers.items() if pid == self.peer_id}
        self.holds.clear()
        self.orphaned = True
        self._lock_watch.start()
        self.changed.emit()
        self.manager_lost.emit(manager, self.can_take_over())

    # ---- Messages after joining ------------------------------------------------------------------

    def _dispatch(self, message: dict[str, Any], blob: bytes) -> None:
        kind = message.get("t")
        handler = getattr(self, f"_on_{kind}", None)
        if handler is not None:
            handler(message, blob)

    def _on_asset(self, message: dict[str, Any], blob: bytes) -> None:
        asset_id = str(message.get("id", ""))
        scene = self.session.scene
        if self.role is None and not self.is_manager:  # still joining: keep until the board arrives
            self._incoming_assets[asset_id] = Asset(data=blob, mime=str(message.get("mime", "")),
                                                    name=str(message.get("name", "")))
            return
        if asset_id not in scene.assets:
            stored = scene.add_asset(blob, str(message.get("mime", "")), str(message.get("name", "")))
            if stored != asset_id:
                return
        if self.is_manager:
            sender = message.get("_from")
            self._known_assets.setdefault(sender, set()).add(asset_id)
        else:
            self._manager_assets.add(asset_id)

    def _on_batch(self, message: dict[str, Any], _blob: bytes) -> None:
        batch = message.get("ops") or []
        label = str(message.get("label") or "")
        kind = message.get("kind")
        if self.is_manager:  # a member's edit: apply, number, send to all
            sender = message["_from"]
            self._apply(batch)
            self._after_apply()
            self._sequence(sender, batch, label, kind, cseq=message.get("cseq"))
            return
        self.last_seq = int(message.get("seq", self.last_seq))
        author = str(message.get("author", ""))
        if author == self.peer_id and self.pending and self.pending[0].get("cseq") == message.get("cseq"):
            self.pending.pop(0)  # ours, already on screen
        else:
            self._apply(batch)
            for mine in self.pending:  # ours come after theirs at the manager too
                ops.apply_ops(self.session.scene, mine["ops"])
            self._after_apply()
        self._record_trail(author, batch, float(message.get("when") or time.time()), label, kind)

    def _on_peers(self, message: dict[str, Any], _blob: bytes) -> None:
        self.peers = dict(message.get("peers") or {})
        self.changed.emit()

    def _on_hash(self, message: dict[str, Any], _blob: bytes) -> None:
        if self.pending or int(message.get("seq", -1)) != self.last_seq:
            return
        if ops.state_hash(self.session.scene) != message.get("hash") and self.link is not None:
            self.link.send({"t": "resync"})

    def _on_resync(self, message: dict[str, Any], _blob: bytes) -> None:
        if not self.is_manager:
            return
        channel = self.channels.get(message.get("_from"))
        if channel is None:
            return
        snapshot = self.session.format.snapshot(self.session.scene)
        known = self._known_assets.setdefault(message["_from"], set())
        for asset_id, name, mime, _size, data in snapshot.assets:
            if asset_id not in known:
                channel.send({"t": "asset", "id": asset_id, "mime": mime, "name": name}, data)
                known.add(asset_id)
        channel.send({"t": "state", "seq": self.seq, "board": snapshot.payload})

    def _on_state(self, message: dict[str, Any], _blob: bytes) -> None:
        if self.is_manager:
            return
        session = self.session
        assets = dict(session.scene.assets)
        session.format.load_into_scene(session.scene, json.dumps(message["board"]), keep_assets=False)
        for asset_id, asset in assets.items():  # the manager only sent the ones we lacked
            session.scene.assets.setdefault(asset_id, asset)
        self.pending.clear()
        self.last_seq = int(message.get("seq", self.last_seq))
        session.selection.prune()
        session.events.emit("document.replaced", {"reason": "collab"})
        self._after_apply()

    def _on_relay(self, message: dict[str, Any], _blob: bytes) -> None:
        channel = str(message.get("channel", ""))
        payload = message.get("data") or {}
        sender = str(message.get("from") or message.get("_from") or "")
        if self.is_manager:
            self._broadcast({"t": "relay", "channel": channel, "from": sender, "data": payload},
                            exclude=sender)
        if sender != self.peer_id:
            self.relayed.emit(channel, sender, payload)

    def _on_snapshot(self, message: dict[str, Any], _blob: bytes) -> None:
        _trail, snapshots = self._services()
        if snapshots is None:
            return
        action = message.get("action")
        if self.is_manager:
            if self.strict and action in ("rename", "delete"):
                channel = self.channels.get(message.get("_from"))
                if channel is not None:
                    channel.send({"t": "notice", "text": "Only the manager renames or deletes snapshots"})
                return
            self._snapshot_apply(snapshots, action, message)
            self._broadcast({k: v for k, v in message.items() if k != "_from"})
            return
        self._snapshot_apply(snapshots, action, message)

    @staticmethod
    def _snapshot_apply(snapshots: Any, action: str, message: dict[str, Any]) -> None:
        relay, snapshots.relay = snapshots.relay, None
        try:
            if action == "take":
                snapshots.add(message["item"])
            elif action == "delete":
                snapshots.remove(message["id"])
            elif action == "rename":
                items = snapshots._items()  # noqa: SLF001
                for entry in items:
                    if entry.get("id") == message["id"]:
                        entry["label"] = str(message.get("label") or "")
                snapshots._store(items)  # noqa: SLF001
        finally:
            snapshots.relay = relay

    def _snapshot_relay(self, action: str, payload: dict[str, Any]) -> Any:
        """Snapshots taken, renamed or deleted here go to everyone (through the manager). In strict
        mode only the manager restores, renames or deletes them (False: refused)."""
        if action == "restore":
            return False if self.strict and not self.is_manager else None
        if self.strict and not self.is_manager and action in ("rename", "delete"):
            from pixelref.plugin_api import CommandError

            raise CommandError("On this board only the manager renames or deletes snapshots")
        message = dict(payload, t="snapshot", action=action)
        if self.is_manager:
            _trail, snapshots = self._services()
            self._snapshot_apply(snapshots, action, message)
            self._broadcast(message)
            return True
        if self.link is not None:
            self.link.send(message)
            return True
        return None

    # ---- Sending things that are not edits -------------------------------------------------------

    def relay(self, channel: str, data: dict[str, Any]) -> None:
        """Send something passing (cursors, ghost ink) to everyone else."""
        if not self.active:
            return
        message = {"t": "relay", "channel": channel, "from": self.peer_id, "data": data}
        if self.is_manager:
            self._broadcast(message)
        elif self.link is not None:
            self.link.send(message)

    # ---- Leaving -----------------------------------------------------------------------------------

    def leave(self, reason: str = "left") -> None:
        if self.is_manager:
            for channel in list(self.channels.values()):
                channel.send({"t": "bye", "reason": reason})
                channel.close(reason)
            self.channels.clear()
            if self.listener is not None:
                self.listener.close()
                self.listener = None
            if self.lock is not None and self.board_path is not None:
                livelock.release(self.board_path, self.lock)
                self.lock = None
        elif self.link is not None:
            link, self.link = self.link, None
            link.close(reason)
        self.pending.clear()
        self._queue.clear()
        self._stop_local(reason)

    def _on_bye(self, message: dict[str, Any], _blob: bytes) -> None:
        if not self.is_manager:
            reason = str(message.get("reason") or "left")
            link, self.link = self.link, None
            if link is not None:
                link.closed.disconnect()
                link.close(reason)
            self._manager_gone(reason)
