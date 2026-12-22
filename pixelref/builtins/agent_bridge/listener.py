"""The receiving end of the Agent Board bridge: a local socket on the GUI thread.

Only the user who runs pixelRef can use it: the socket and its token file are made readable by the
user alone, and every request must carry the token written when the listener started. Requests are
one line of JSON each (see :mod:`.protocol`); ``handler(op, args)`` runs on the GUI thread and its
result (or the error it raised) is sent back as one line.

One address has one listener. Windows would let a second pixelRef listen on the same pipe name, and its
token would replace the first one's, so an address in use is never taken over: the second pixelRef gets
an address of its own (:func:`.protocol.socket_path` then returns it, so its agents use that one).
"""

from __future__ import annotations

import hmac
import logging
import os
import secrets
import sys
from pathlib import Path
from typing import Any, Callable

from . import protocol

logger = logging.getLogger("pixelref.plugin.agent_bridge")


class Listener:
    def __init__(self, handler: Callable[[str, dict[str, Any]], Any], socket: str | None = None) -> None:
        from PySide6.QtCore import QCoreApplication
        from PySide6.QtNetwork import QLocalServer

        self.handler = handler
        self.fixed = socket is not None  # an address the caller chose: refused when in use
        self.address = socket or protocol.socket_path()
        self.token_file = Path(protocol.token_path(self.address))
        self.token = ""
        # Owned by the application, so it never outlives it (a parentless one crashes at exit).
        self.server = QLocalServer(QCoreApplication.instance())
        self.server.setSocketOptions(QLocalServer.UserAccessOption)
        self.buffers: dict[Any, bytearray] = {}
        self.closing: set[Any] = set()
        self.server.newConnection.connect(self._accept)

    def start(self) -> bool:
        from PySide6.QtNetwork import QLocalServer

        if protocol.is_listening(self.address):
            if self.fixed:
                logger.warning("Agent bridge: another pixelRef already listens on %s", self.address)
                return False
            root, suffix = os.path.splitext(self.address)
            self.address = f"{root}-{os.getpid()}{suffix}"
            self.token_file = Path(protocol.token_path(self.address))
            protocol.use_address(self.address)
            logger.info("Agent bridge: another pixelRef is running, so this one listens on %s", self.address)
        if sys.platform != "win32":
            QLocalServer.removeServer(self.address)  # a socket file left by a crashed pixelRef
        if not self.server.listen(self.address):
            logger.warning("Agent bridge can't listen on %s: %s", self.address, self.server.errorString())
            return False
        if sys.platform != "win32":
            try:
                os.chmod(self.address, 0o600)
            except OSError:
                pass
        self.token = secrets.token_hex(32)
        try:
            fd = os.open(self.token_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(self.token)
            if sys.platform != "win32":
                os.chmod(self.token_file, 0o600)
        except OSError as exc:
            logger.warning("Agent bridge can't write its token file %s: %s", self.token_file, exc)
            self.server.close()
            return False
        return True

    def close(self) -> None:
        for conn in list(self.closing):
            self.closing.discard(conn)
            try:
                conn.abort()  # at once: an open connection keeps the address in use
                conn.deleteLater()
            except RuntimeError:
                pass
        if not self.token:  # it never listened: the address and the files there aren't ours
            return
        try:
            self.server.close()
            self.server.deleteLater()
        except RuntimeError:  # the application already deleted it
            pass
        try:
            ours = self.token_file.read_text(encoding="utf-8").strip() == self.token
        except OSError:
            ours = False
        self.token = ""
        if protocol.socket_path() == self.address:
            protocol.use_address("")
        if not ours:  # another pixelRef's by now (an older version takes the address over)
            return
        paths = (self.token_file,) if sys.platform == "win32" else (self.token_file, Path(self.address))
        for path in paths:
            try:
                path.unlink()
            except OSError:
                pass

    # ---- Connections ---------------------------------------------------------------------------

    def _accept(self) -> None:
        while self.server.hasPendingConnections():
            conn = self.server.nextPendingConnection()
            if conn is None:
                break
            self.buffers[conn] = bytearray()
            conn.readyRead.connect(lambda c=conn: self._read(c))
            conn.disconnected.connect(lambda c=conn: self._drop(c))
            self._read(conn)

    def _drop(self, conn: Any) -> None:
        had = self.buffers.pop(conn, None) is not None
        if conn in self.closing:
            self.closing.discard(conn)
            had = True
        if had:
            conn.deleteLater()

    def _finish_later(self, conn: Any) -> None:
        """On Windows, DisconnectNamedPipe() discards unread bytes in the pipe buffer and breaks
        the client with ERROR_PIPE_NOT_CONNECTED (233). Wait for the client to close after reading
        the reply, with a fallback timer in case a client never disconnects."""
        from PySide6.QtCore import QTimer
        from PySide6.QtNetwork import QLocalSocket

        if conn.state() == QLocalSocket.UnconnectedState:
            conn.deleteLater()
            return
        self.closing.add(conn)

        def force_close(c: Any = conn) -> None:
            if c not in self.closing:
                return
            self.closing.discard(c)
            try:
                c.disconnectFromServer()
                c.deleteLater()
            except RuntimeError:
                pass

        QTimer.singleShot(5000, force_close)

    def _read(self, conn: Any) -> None:
        buffer = self.buffers.get(conn)
        if buffer is None:
            return
        buffer.extend(bytes(conn.readAll()))
        if len(buffer) > protocol.MAX_MESSAGE:
            self.buffers.pop(conn, None)
            conn.abort()
            conn.deleteLater()
        elif buffer.endswith(b"\n"):
            self.buffers.pop(conn, None)
            reply = self.answer(protocol.decode(bytes(buffer)))
            conn.write(protocol.encode(reply))
            conn.flush()
            if sys.platform == "win32":
                self._finish_later(conn)
            else:
                conn.disconnectFromServer()
                conn.deleteLater()

    def answer(self, message: dict[str, Any]) -> dict[str, Any]:
        token = str(message.get("token") or "")
        if not self.token or not hmac.compare_digest(token.encode(), self.token.encode()):
            return {"ok": False, "error": "Bad token: this pixelRef didn't issue it"}
        op = str(message.get("op") or "")
        args = message.get("args") if isinstance(message.get("args"), dict) else {}
        try:
            return {"ok": True, "result": self.handler(op, args)}
        except Exception as exc:  # noqa: BLE001  (every failure goes back to the caller as text)
            from pixelref.plugin_api import CommandError

            if not (getattr(exc, "expected", False) or isinstance(exc, CommandError)):
                logger.exception("Agent bridge op %s failed", op)
            return {"ok": False, "error": str(exc) or type(exc).__name__}
