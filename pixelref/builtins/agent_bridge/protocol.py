"""The Agent Board's wire format, and a client that needs neither Qt nor a running plugin.

The running pixelRef (the ``agent_bridge`` plugin) listens on a local socket that only this user can
reach. Each request is one connection carrying one line of JSON::

    {"token": "<hex>", "op": "board.add", "args": {...}}

and is answered with one line::

    {"ok": true, "result": ...}        or        {"ok": false, "error": "what went wrong"}

The token is a random 32-byte hex string written to ``token_path()`` (readable only by the user) each
time the listener starts, so a process has to be able to read the user's files to talk to pixelRef.
The MCP server (``python -m pixelref mcp --agent-socket …``) and the hook commands
(``python -m pixelref agent-hook …``) use :func:`request`; it is plain Python, quick to import.
"""

from __future__ import annotations

import hashlib
import json
import os
import socket as _socket
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

MAX_MESSAGE = 4 << 20  # 4 MiB, both ways
SOCKET_ENV = "PIXELREF_AGENT_SOCKET"  # another socket path (tests; a second copy run side by side)
_PIPE_PREFIX = "\\\\.\\pipe\\"


class BridgeUnavailable(Exception):
    """pixelRef isn't running, the Agent Board bridge is switched off, or it didn't answer in time."""


class BridgeTimeout(BridgeUnavailable):
    """pixelRef took the request but didn't answer in time: it may still carry it out."""


def is_windows_pipe(address: str | None = None) -> bool:
    """Whether ``address`` refers to a Windows named pipe (always True on ``win32``)."""
    _ = address
    return sys.platform == "win32"


def pipe_path(address: str) -> str:
    """The Windows named-pipe device path for ``address`` (matches ``QLocalServer.listen``)."""
    if address.startswith(_PIPE_PREFIX):
        return address
    return _PIPE_PREFIX + address


_own_address = ""  # this process's bridge, when another pixelRef already had the usual address


def use_address(address: str) -> None:
    """What :func:`socket_path` returns in this process ("": the usual address again)."""
    global _own_address
    _own_address = address


def is_listening(address: str) -> bool:
    """Whether some process listens on ``address`` (nothing is sent to it)."""
    if sys.platform == "win32":
        import ctypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        if kernel32.WaitNamedPipeW(ctypes.c_wchar_p(pipe_path(address)), 1):
            return True
        return ctypes.get_last_error() != 2  # ERROR_FILE_NOT_FOUND: no such pipe (else: it is busy)
    try:
        with _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM) as sock:
            sock.settimeout(0.5)
            sock.connect(address)
        return True
    except _socket.timeout:
        return True
    except OSError:  # no socket file, or one left by a crashed pixelRef
        return False


def socket_path() -> str:
    """The bridge's socket for this user and copy of pixelRef (next to the single-instance socket)."""
    if _own_address:
        return _own_address
    if os.environ.get(SOCKET_ENV):
        return os.environ[SOCKET_ENV]
    from pixelref.ui.single_instance import server_name  # plain Python: no Qt import

    if sys.platform == "win32":
        return f"{server_name()}-agent"
    return str(Path(tempfile.gettempdir()) / f"{server_name()}-agent.sock")


def token_path(socket: str | None = None) -> str:
    """The file holding the bridge's token: next to the socket file (or in tempdir for a pipe)."""
    address = socket or socket_path()
    if sys.platform == "win32":
        if address.startswith(_PIPE_PREFIX):
            name = address[len(_PIPE_PREFIX):]
            digest = hashlib.sha1(name.encode("utf-8")).hexdigest()[:16]
            return str(Path(tempfile.gettempdir()) / f"pixelref-agent-{digest}.token")
        if "\\" not in address and "/" not in address:
            return str(Path(tempfile.gettempdir()) / f"{address}.token")
    return address + ".token"


def read_token(socket: str | None = None) -> str:
    address = socket or socket_path()
    try:
        return Path(token_path(address)).read_text(encoding="utf-8").strip()
    except OSError as exc:
        if is_listening(address):
            raise BridgeUnavailable(
                f"pixelRef is running, but its token file ({token_path(address)}) can't be read, so its board can't be "
                "used. Ask the user to restart pixelRef, or to switch the Agent Board plugin off and on") from exc
        raise BridgeUnavailable("pixelRef isn't running with the Agent Board switched on") from exc


def encode(message: dict[str, Any]) -> bytes:
    return (json.dumps(message, ensure_ascii=False, default=str) + "\n").encode("utf-8")


def decode(data: bytes) -> dict[str, Any]:
    """One line of JSON; anything else becomes ``{}``."""
    try:
        message = json.loads(data.decode("utf-8").strip() or "{}")
    except (UnicodeDecodeError, json.JSONDecodeError):
        return {}
    return message if isinstance(message, dict) else {}


def _request_pipe(address: str, payload: bytes, timeout: float) -> bytearray:
    """Send ``payload`` over a Windows named pipe and read one line within ``timeout`` seconds."""
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    GENERIC_READ = 0x80000000
    GENERIC_WRITE = 0x40000000
    OPEN_EXISTING = 3
    INVALID_HANDLE_VALUE = wintypes.HANDLE(-1).value
    ERROR_FILE_NOT_FOUND = 2
    ERROR_PIPE_BUSY = 231
    ERROR_BROKEN_PIPE = 109
    ERROR_NO_DATA = 232
    ERROR_PIPE_NOT_CONNECTED = 233

    kernel32.WaitNamedPipeW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD]
    kernel32.WaitNamedPipeW.restype = wintypes.BOOL
    kernel32.CreateFileW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    ]
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.WriteFile.argtypes = [
        wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p,
    ]
    kernel32.WriteFile.restype = wintypes.BOOL
    kernel32.PeekNamedPipe.argtypes = [
        wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(wintypes.DWORD),
        ctypes.POINTER(wintypes.DWORD),
    ]
    kernel32.PeekNamedPipe.restype = wintypes.BOOL
    kernel32.ReadFile.argtypes = [
        wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p,
    ]
    kernel32.ReadFile.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    name = pipe_path(address)
    deadline = time.monotonic() + timeout
    handle = INVALID_HANDLE_VALUE
    while True:
        handle = kernel32.CreateFileW(name, GENERIC_READ | GENERIC_WRITE, 0, None, OPEN_EXISTING, 0, None)
        if handle != INVALID_HANDLE_VALUE:
            break
        err = ctypes.get_last_error()
        if err == ERROR_FILE_NOT_FOUND:
            raise BridgeUnavailable("pixelRef isn't running with the Agent Board switched on")
        left_ms = int((deadline - time.monotonic()) * 1000)
        if err != ERROR_PIPE_BUSY or left_ms <= 0:
            raise BridgeUnavailable(f"pixelRef can't be reached (WinError {err})")
        kernel32.WaitNamedPipeW(name, max(1, min(left_ms, 100)))

    try:
        written = wintypes.DWORD(0)
        view = memoryview(payload)
        while view:
            chunk = bytes(view)
            if not kernel32.WriteFile(handle, chunk, len(chunk), ctypes.byref(written), None):
                err = ctypes.get_last_error()
                raise BridgeUnavailable(f"pixelRef can't be reached (WinError {err})")
            view = view[written.value:]

        buffer = bytearray()
        avail = wintypes.DWORD(0)
        read_n = wintypes.DWORD(0)
        read_buf = ctypes.create_string_buffer(65536)
        poll_s = 0.0005
        while not buffer.endswith(b"\n"):
            if not kernel32.PeekNamedPipe(handle, None, 0, None, ctypes.byref(avail), None):
                err = ctypes.get_last_error()
                if err in (ERROR_BROKEN_PIPE, ERROR_NO_DATA) or (
                        err == ERROR_PIPE_NOT_CONNECTED and buffer.endswith(b"\n")):
                    break
                raise BridgeUnavailable(f"pixelRef can't be reached (WinError {err})")
            if avail.value == 0:
                if time.monotonic() >= deadline:
                    raise BridgeTimeout(f"pixelRef didn't answer within {timeout:g} s")
                time.sleep(poll_s)
                poll_s = min(poll_s * 2.0, 0.005)
                continue
            poll_s = 0.0005
            to_read = min(avail.value, 65536)
            if not kernel32.ReadFile(handle, read_buf, to_read, ctypes.byref(read_n), None):
                err = ctypes.get_last_error()
                if err in (ERROR_BROKEN_PIPE, ERROR_NO_DATA) or (
                        err == ERROR_PIPE_NOT_CONNECTED and buffer.endswith(b"\n")):
                    break
                raise BridgeUnavailable(f"pixelRef can't be reached (WinError {err})")
            if read_n.value == 0:
                break
            buffer.extend(read_buf.raw[:read_n.value])
            if len(buffer) > MAX_MESSAGE:
                raise BridgeUnavailable("pixelRef's answer was too large")
        return buffer
    finally:
        kernel32.CloseHandle(handle)


def request(op: str, args: dict[str, Any] | None = None, socket: str | None = None, timeout: float = 2.0
            ) -> dict[str, Any]:
    """Send one request to the running pixelRef and return its reply.

    The reply is ``{"ok": True, "result": ...}`` or ``{"ok": False, "error": "..."}`` (an op that
    refused or failed). Raises :class:`BridgeUnavailable` when nothing answers within ``timeout``
    seconds: pixelRef isn't running, the plugin is off, or the token file is missing (which it says).
    """
    path = socket or socket_path()
    token = read_token(path)
    payload = encode({"token": token, "op": op, "args": args or {}})
    if sys.platform == "win32":
        buffer = _request_pipe(path, payload, timeout)
    else:
        if not os.path.exists(path):
            raise BridgeUnavailable("pixelRef isn't running with the Agent Board switched on")
        deadline = time.monotonic() + timeout
        buffer = None
        sent = False
        try:
            with _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM) as sock:
                sock.settimeout(timeout)
                sock.connect(path)
                sock.sendall(payload)
                sent = True
                buffer = bytearray()
                while not buffer.endswith(b"\n"):
                    left = deadline - time.monotonic()
                    if left <= 0:
                        raise BridgeTimeout(f"pixelRef didn't answer within {timeout:g} s")
                    sock.settimeout(left)
                    chunk = sock.recv(65536)
                    if not chunk:
                        break
                    buffer.extend(chunk)
                    if len(buffer) > MAX_MESSAGE:
                        raise BridgeUnavailable("pixelRef's answer was too large")
        except BridgeUnavailable:
            raise
        except _socket.timeout as exc:
            if buffer is not None and sent:
                raise BridgeTimeout(f"pixelRef didn't answer within {timeout:g} s") from exc
            raise BridgeUnavailable(f"pixelRef can't be reached: {exc}") from exc
        except OSError as exc:
            raise BridgeUnavailable(f"pixelRef can't be reached: {exc}") from exc
    reply = decode(bytes(buffer or b""))
    if "ok" not in reply:
        raise BridgeUnavailable("pixelRef closed the connection without answering")
    return reply


def call(op: str, args: dict[str, Any] | None = None, socket: str | None = None, timeout: float = 2.0) -> Any:
    """:func:`request`, returning the result and raising ``RuntimeError`` with the bridge's message
    when the op refused or failed."""
    reply = request(op, args, socket, timeout)
    if not reply.get("ok"):
        raise RuntimeError(str(reply.get("error") or "pixelRef refused the request"))
    return reply.get("result")
