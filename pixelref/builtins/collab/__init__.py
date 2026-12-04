"""Shared boards: several people editing one board live over the local network.

Everyone edits the board directly; one person, the manager, has the app that writes the file
(and relays edits). See ``live.py`` for how edits travel, ``livelock.py`` for how opening a
board from a shared folder finds its manager, and ``sharecode.py`` for joining without the file.

Commands (``collab.*``): ``share`` (start sharing the open board), ``join_code`` (join with a
share code), ``share_code`` (show the code), ``leave``, ``status``.
"""

from __future__ import annotations

from typing import Any

from pixelref.plugin_api import CommandError

from . import livelock, sharecode


class CollabService:
    def __init__(self, ctx: Any) -> None:
        self.ctx = ctx
        self.session = ctx.session
        self.live: Any = None
        self.listeners: list[Any] = []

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
        live.join(list(lock.get("addresses") or []), int(lock["port"]), str(lock["fingerprint"]),
                  str(lock["token"]), via_code=False, password=password, done=done, board_path=path)
        return True

    def leave(self) -> None:
        if self.live is not None and self.live.active:
            self.live.leave("left")

    def status(self) -> dict[str, Any]:
        live = self.live
        if live is None or not live.active:
            return {"shared": False}
        return {"shared": True, "role": live.role, "me": live.peer_id,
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
    ctx.track(service.leave)


def activate_ui(ui: Any) -> None:
    from .ui import activate_collab_ui

    activate_collab_ui(ui)
