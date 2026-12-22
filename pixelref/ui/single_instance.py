"""One pixelRef per user and copy: a file opened from Explorer while pixelRef runs opens in that window.

The first pixelRef started (not a New Window child, see ``file.workspace.CHILD_ENV``) listens on a local
socket (a named pipe on Windows). A later launch that was given files first tries to hand them over
(:func:`forward`) and exits when that worked; when nothing is listening it starts normally. The
client side is plain Python, so it runs before Qt and the plugins load: handing over is quick.

``--new-instance`` (or the New Window child marker) skips the hand-over.
"""

from __future__ import annotations

import getpass
import hashlib
import json
import os
import socket
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Callable

NEW_INSTANCE_FLAG = "--new-instance"
CHILD_ENV = "PIXELREF_WORKSPACE_CHILD"  # = builtins.file.workspace.CHILD_ENV (repeated: no Qt import here)
MAX_MESSAGE = 1 << 20


def server_name() -> str:
    """A name per user and per copy of pixelRef: two copies (an installed one and a portable one,
    or source and standalone) keep their own windows and settings apart."""
    try:
        user = getpass.getuser()
    except Exception:  # noqa: BLE001
        user = os.environ.get("USERNAME") or os.environ.get("USER") or "user"
    copy = "source"
    if getattr(sys, "frozen", False):
        from ..core.paths import launch_executable

        program = launch_executable().resolve()
        # An AppImage is one file, and other versions may sit beside it: the file is the copy.
        copy = str(program if program != Path(sys.executable).resolve() else program.parent)
    digest = hashlib.sha1(f"{user}|{os.path.normcase(copy)}".encode("utf-8")).hexdigest()[:12]
    return f"pixelRef-{digest}"


def listen_address(name: str | None = None) -> str:
    """What QLocalServer.listen() is given: the bare name on Windows (\\\\.\\pipe\\<name>), an
    absolute socket path elsewhere (so the Python client finds the same file)."""
    name = name or server_name()
    if sys.platform == "win32":
        return name
    return str(Path(tempfile.gettempdir()) / name)


def wants_new_instance(argv: list[str]) -> bool:
    return NEW_INSTANCE_FLAG in argv[1:] or bool(os.environ.get(CHILD_ENV))


def encode(paths: list[str]) -> bytes:
    return (json.dumps({"open": [str(p) for p in paths]}) + "\n").encode("utf-8")


def decode(data: bytes) -> list[str]:
    try:
        message = json.loads(data.decode("utf-8").strip() or "{}")
    except (UnicodeDecodeError, json.JSONDecodeError):
        return []
    paths = message.get("open") if isinstance(message, dict) else None
    return [p for p in paths if isinstance(p, str)] if isinstance(paths, list) else []


def forward(paths: list[str], name: str | None = None, timeout: float = 1.5) -> bool:
    """Send ``paths`` to a running pixelRef. True when it was received (this process may exit)."""
    if not paths:
        return False
    # Absolute, but as given: a link's target may have another name (or no extension), and a mapped
    # drive would become its network path.
    return send(encode([os.path.abspath(p) for p in paths]), name, timeout)


def send(payload: bytes, name: str | None = None, timeout: float = 1.5) -> bool:
    """Send one message to whoever listens as ``name``. True when it was received."""
    address = listen_address(name)
    deadline = time.monotonic() + timeout
    while True:
        try:
            if sys.platform == "win32":
                _send_pipe(address, payload, max(0.0, deadline - time.monotonic()))
            else:
                _send_unix(address, payload, timeout)
            _allow_foreground()
            return True
        except FileNotFoundError:
            return False  # nobody is listening
        except OSError:
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.05)  # the pipe is busy with another client: try again


def is_listening(name: str) -> bool:
    """Whether somebody listens as ``name``. It needs nothing from them, so it never waits for a busy
    one: two windows may ask each other at the same moment."""
    address = listen_address(name)
    try:
        if sys.platform == "win32":
            with open(rf"\\.\pipe\{address}", "wb", buffering=0):
                return True
        if not os.path.exists(address):
            return False
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(0.2)
            sock.connect(address)
            return True
    except (FileNotFoundError, ConnectionRefusedError):
        return False
    except OSError:
        return True  # it is there, with more callers than it takes at once


def _send_pipe(name: str, payload: bytes, timeout: float) -> None:
    """Write to a named pipe. Qt's pipes have no buffer: a write ends when the other side reads it. One
    that is busy (or is itself sending to us) must not hold us up for ever, so an unread message is
    taken back after ``timeout`` seconds and TimeoutError raised."""
    import _winapi

    handle = _winapi.CreateFile(rf"\\.\pipe\{name}", _winapi.GENERIC_WRITE, 0, _winapi.NULL,
                                _winapi.OPEN_EXISTING, _winapi.FILE_FLAG_OVERLAPPED, _winapi.NULL)
    try:
        write, _error = _winapi.WriteFile(handle, payload, overlapped=True)
        if _winapi.WaitForMultipleObjects([write.event], False, int(timeout * 1000)) != _winapi.WAIT_OBJECT_0:
            write.cancel()
        written, error = write.GetOverlappedResult(True)  # it may have been read just before the cancel
        if error or written != len(payload):
            raise TimeoutError(f"{name} did not read the message")
    finally:
        _winapi.CloseHandle(handle)


def _send_unix(path: str, payload: bytes, timeout: float) -> None:
    if not os.path.exists(path):
        raise FileNotFoundError(path)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(timeout)
        try:
            sock.connect(path)
        except ConnectionRefusedError as exc:  # a stale socket file from a crashed pixelRef
            raise FileNotFoundError(path) from exc
        sock.sendall(payload)


def _allow_foreground() -> None:
    """Explorer made this process the foreground one; let the running pixelRef come to the front."""
    if sys.platform != "win32":
        return
    try:
        import ctypes

        ASFW_ANY = -1
        ctypes.windll.user32.AllowSetForegroundWindow(ASFW_ANY)
    except (AttributeError, OSError):
        pass


class Listener:
    """The receiving side, in the running pixelRef. ``on_paths`` is called on the GUI thread with
    what ``parse`` makes of a message (nothing: the message is ignored)."""

    def __init__(self, on_paths: Callable[[Any], Any], name: str | None = None,
                 parse: Callable[[bytes], Any] = decode) -> None:
        from PySide6.QtCore import QCoreApplication
        from PySide6.QtNetwork import QLocalServer

        self.on_paths = on_paths
        self.parse = parse
        self.address = listen_address(name)
        # Owned by the application, so it never outlives it (a parentless one crashes at exit).
        self.server = QLocalServer(QCoreApplication.instance())
        self.buffers: dict[Any, bytearray] = {}
        self.server.newConnection.connect(self._accept)

    def start(self) -> bool:
        from PySide6.QtNetwork import QLocalServer

        if sys.platform != "win32":
            QLocalServer.removeServer(self.address)  # a socket file left by a crashed pixelRef
        return self.server.listen(self.address)

    def close(self) -> None:
        self.server.close()
        self.server.deleteLater()

    def _accept(self) -> None:
        while self.server.hasPendingConnections():
            conn = self.server.nextPendingConnection()
            if conn is None:
                break
            self.buffers[conn] = bytearray()
            conn.readyRead.connect(lambda c=conn: self._read(c))
            conn.disconnected.connect(lambda c=conn: self._finish(c))
            self._read(conn)

    def _read(self, conn: Any) -> None:
        buffer = self.buffers.get(conn)
        if buffer is None:
            return
        buffer.extend(bytes(conn.readAll()))
        if len(buffer) > MAX_MESSAGE:
            self.buffers.pop(conn, None)
            conn.abort()
        elif buffer.endswith(b"\n"):
            self._finish(conn)

    def _finish(self, conn: Any) -> None:
        buffer = self.buffers.pop(conn, None)
        if buffer is None:
            return
        conn.deleteLater()
        paths = self.parse(bytes(buffer))
        if paths:
            self.on_paths(paths)
