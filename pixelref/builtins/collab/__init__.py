"""Shared boards: several people editing one board live over the local network.

Everyone edits the board directly; one person, the manager, has the app that writes the file
(and relays edits). See ``live.py`` for how edits travel, ``livelock.py`` for how opening a
board from a shared folder finds its manager, and ``sharecode.py`` for joining without the file.

Commands (``collab.*``): ``share`` (start sharing the open board), ``join_code`` (join with a
share code), ``share_code`` (show the code), ``leave``, ``status``, ``make_manager``,
``become_manager``.

Opening a board (``opened``): a fresh live lock beside it means someone manages it now, so the
UI asks Join / Read-only copy; no lock (or a stale one) and "Share boards I open" on (it is off
by default) means this app becomes its manager. A read-only copy can't be saved over the shared file while the lock is
fresh.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pixelref.core.errors import SceneError
from pixelref.plugin_api import CommandError

from . import livelock, sharecode


class CollabService:
    def __init__(self, ctx: Any) -> None:
        self.ctx = ctx
        self.session = ctx.session
        self.live: Any = None
        self.listeners: list[Any] = []
        # set by the UI: the live-boards scanner, the status-bar menu and its refresh (headless: none)
        self.scanner: Any = None
        self.live_menu: Any = None
        self.refresh_live: Any = lambda: None

    def _settings(self) -> Any:
        return self.ctx.settings

    def board(self) -> Any:
        """The LiveBoard (made on first use: it needs Qt's event loop)."""
        if self.live is None:
            from pixelref.core.identity import current_identity

            from .live import LiveBoard, color_for

            identity = current_identity()
            settings = self._settings()
            display = str(settings.value("display_name", "") or "") or identity.user
            color = str(settings.value("color", "") or "") or color_for(identity)
            self.live = LiveBoard(self.session, identity, display, color)
            for listener in self.listeners:
                listener(self.live)
        return self.live

    # ---- Commands -------------------------------------------------------------------------------

    def share(self, port: int | None = None, password: str = "") -> dict[str, Any]:
        """Share the open board: others can join by opening it from the shared folder, or with a code."""
        live = self.board()
        if live.active:
            raise CommandError("This board is already shared")
        path = self.session.scene_path
        if port is None:
            port = int(self._settings().value("port", 47821) or 0)
        settings = self._settings()
        live.strict = bool(settings.value("strict", False, type=bool))
        live.allow = [a.strip() for a in str(settings.value("allow", "") or "").replace(";", ",").split(",")
                      if a.strip()]
        try:
            info = live.host(path, port=port, password=password)
        except (OSError, RuntimeError) as exc:
            raise CommandError(str(exc)) from exc
        return dict(info, code=live.share_code())

    def share_code(self, renew: bool = False) -> str:
        live = self.board()
        if not live.is_manager:
            raise CommandError("Only the manager's app has a share code")
        return live.new_share_code() if renew else live.share_code()

    def join_code(self, code: str, password: str = "", done: Any = None) -> str:
        """Join a shared board with a share code (connects in the background; ``done(ok, reason)``)."""
        try:
            parsed = sharecode.parse(code)
        except ValueError as exc:
            raise CommandError(str(exc)) from exc
        live = self.board()
        if live.active:
            raise CommandError("Leave the shared board you are on first")
        live.join(parsed.host, parsed.port, parsed.fingerprint, parsed.secret, via_code=True, password=password,
                  done=done)
        return f"{parsed.host}:{parsed.port}"

    def join_lock(self, path: str, password: str = "", done: Any = None) -> bool:
        """Join the manager named in a board's live lock. False when there is no fresh lock."""
        lock = livelock.read(path)
        if not livelock.is_fresh(lock):
            return False
        live = self.board()
        live.manager_count = int(lock.get("manager_count", 0))
        addresses = live._reachable(list(lock.get("addresses") or []), lock)  # noqa: SLF001
        live.join(addresses, int(lock["port"]), str(lock["fingerprint"]), str(lock["token"]), via_code=False,
                  password=password, done=done, board_path=path)
        return True

    def leave(self) -> None:
        if self.live is not None and self.live.active:
            self.live.leave("left")

    # ---- Opening a board from a (shared) folder ----------------------------------------------------

    def share_opened(self) -> bool:
        """Whether opening a board nobody manages starts sharing it (off unless turned on: sharing
        starts from the status bar's "Start sharing" or File > Collaborate)."""
        return bool(self._settings().value("share_opened", False, type=bool))

    def lock_for(self, path: Any) -> dict[str, Any] | None:
        """The fresh live lock of a board someone else manages, if any."""
        if path is None:
            return None
        lock = livelock.read(path)
        if not livelock.is_fresh(lock):
            return None
        if self.live is not None and self.live.is_manager and self.live.lock is not None \
                and lock.get("claim") == self.live.lock.get("claim"):
            return None
        return lock

    def opened(self, path: Any, share: bool = True) -> str:
        """After a board was opened: "join" (someone manages it: offer to join), "managing" (we
        started sharing it) or "" (nothing to do). ``share=False`` never starts sharing."""
        if path is None or (self.live is not None and self.live.active):
            return ""
        if self.lock_for(path) is not None:
            return "join"
        if not share or not self.share_opened() or not livelock.can_write(Path(path).parent):
            return ""
        try:
            self.share()
        except CommandError:
            # Someone opened it at the same moment and claimed it first: join them instead.
            return "join" if self.lock_for(path) is not None else ""
        return "managing"

    def read_only_copy(self, path: Any) -> None:
        """Keep the opened board as a private copy: saving over the shared file is refused while
        someone manages it (Save As writes elsewhere)."""
        target = Path(path).resolve()
        subscriptions: list[Any] = []

        def guard(save_to: Path) -> Path | None:
            if Path(save_to).resolve() == target and self.lock_for(target) is not None:
                raise SceneError("Someone is managing this board right now: use Save As for your copy")
            return None

        def forget(_event: Any = None) -> None:
            if self.session.save_guard is guard:
                self.session.save_guard = None
            for subscription in subscriptions:
                subscription.dispose()
            subscriptions.clear()

        self.session.save_guard = guard
        subscriptions.append(self.session.events.on("scene.opened", forget))
        subscriptions.append(self.session.events.on(
            "document.replaced", lambda e: forget() if e.payload.get("reason") == "new" else None))

    # ---- The manager role --------------------------------------------------------------------------

    def make_manager(self, person: str) -> str:
        """Hand the manager role to someone on the board (by name, account or id)."""
        live = self.board()
        if not live.is_manager:
            raise CommandError("Only the manager can hand the role over")
        wanted = person.lower()
        for peer_id, peer in live.peers.items():
            names = (peer_id.lower(), str(peer["display"]).lower(), str(peer["identity"].get("user", "")).lower())
            if wanted in names:
                try:
                    live.make_manager(peer_id)
                except RuntimeError as exc:
                    raise CommandError(str(exc)) from exc
                return str(peer["display"])
        raise CommandError(f"Nobody called {person!r} is on this board")

    def become_manager(self) -> bool:
        """Take over a board whose manager left (the first one to click wins)."""
        live = self.board()
        if not live.can_take_over():
            raise CommandError("You can't manage this board (it isn't waiting for a manager, you joined "
                               "with a code, or you can't write to its folder)")
        return live.become_manager()

    def status(self) -> dict[str, Any]:
        live = self.live
        if live is None or not live.active:
            return {"shared": False}
        return {"shared": True, "role": live.role, "me": live.peer_id, "waiting_for_manager": live.orphaned,
                "people": [{"id": pid, "name": p["display"], "account": p["identity"].get("user"),
                            "manager": p["manager"]} for pid, p in live.peers.items()]}


def activate(ctx: Any) -> None:
    service = CollabService(ctx)
    ctx.provide_service("collab", service)
    ctx.command("share", service.share, undoable=False)
    ctx.command("share_code", service.share_code, undoable=False, echo=False)
    ctx.command("join_code", service.join_code, undoable=False)
    ctx.command("leave", service.leave, undoable=False)
    ctx.command("status", service.status, undoable=False, echo=False)
    ctx.command("make_manager", service.make_manager, undoable=False)
    ctx.command("become_manager", service.become_manager, undoable=False)
    ctx.track(service.leave)


def activate_ui(ui: Any) -> None:
    from .ui import activate_collab_ui

    activate_collab_ui(ui)
