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

import json
import os
import socket as _socket
import tempfile
import time
from pathlib import Path
from typing import Any

MAX_MESSAGE = 4 << 20  # 4 MiB, both ways
SOCKET_ENV = "PIXELREF_AGENT_SOCKET"  # another socket path (tests; a second copy run side by side)


class BridgeUnavailable(Exception):
    """pixelRef isn't running, the Agent Board bridge is switched off, or it didn't answer in time."""


class BridgeTimeout(BridgeUnavailable):
    """pixelRef took the request but didn't answer in time: it may still carry it out."""


def socket_path() -> str:
    """The bridge's socket for this user and copy of pixelRef (next to the single-instance socket)."""
    if os.environ.get(SOCKET_ENV):
        return os.environ[SOCKET_ENV]
    from pixelref.ui.single_instance import server_name  # plain Python: no Qt import

    return str(Path(tempfile.gettempdir()) / f"{server_name()}-agent.sock")


def token_path(socket: str | None = None) -> str:
    """The file holding the bridge's token: the socket's path plus ``.token``."""
    return (socket or socket_path()) + ".token"


def read_token(socket: str | None = None) -> str:
    try:
        return Path(token_path(socket)).read_text(encoding="utf-8").strip()
    except OSError as exc:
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


def request(op: str, args: dict[str, Any] | None = None, socket: str | None = None, timeout: float = 2.0
            ) -> dict[str, Any]:
    """Send one request to the running pixelRef and return its reply.

    The reply is ``{"ok": True, "result": ...}`` or ``{"ok": False, "error": "..."}`` (an op that
    refused or failed). Raises :class:`BridgeUnavailable` when nothing answers within ``timeout``
    seconds: pixelRef isn't running, the plugin is off, or the token file is missing.
    """
    path = socket or socket_path()
    token = read_token(path)
    if not os.path.exists(path):
        raise BridgeUnavailable("pixelRef isn't running with the Agent Board switched on")
    payload = encode({"token": token, "op": op, "args": args or {}})
    deadline = time.monotonic() + timeout
    buffer: bytearray | None = None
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
