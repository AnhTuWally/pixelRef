"""Framing for collaboration messages (no Qt).

A frame is::

    total length (4 bytes, big endian) | header length (4 bytes) | header (UTF-8 JSON) | blob

The header is a JSON object with a ``"t"`` (type) key; the blob carries binary data (an
image) without base64. ``Decoder.feed`` takes whatever bytes arrived and returns the complete
frames, so it copes with frames split or joined by TCP.
"""

from __future__ import annotations

import json
import struct
from typing import Any

PROTOCOL = 1
MAX_FRAME = 512 * 1024 * 1024  # one image or a whole board's layout; anything bigger is refused
_HEAD = struct.Struct(">II")


class ProtocolError(Exception):
    pass


def encode(message: dict[str, Any], blob: bytes = b"") -> bytes:
    header = json.dumps(message, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    total = _HEAD.size + len(header) + len(blob)
    if total > MAX_FRAME:
        raise ProtocolError(f"Message too large ({total} bytes)")
    return _HEAD.pack(total, len(header)) + header + bytes(blob)


class Decoder:
    def __init__(self) -> None:
        self._buffer = bytearray()

    def feed(self, data: bytes) -> list[tuple[dict[str, Any], bytes]]:
        self._buffer += data
        frames: list[tuple[dict[str, Any], bytes]] = []
        while len(self._buffer) >= _HEAD.size:
            total, header_size = _HEAD.unpack_from(self._buffer)
            if total > MAX_FRAME or header_size > total - _HEAD.size:
                raise ProtocolError("Malformed frame")
            if len(self._buffer) < total:
                break
            header = bytes(self._buffer[_HEAD.size:_HEAD.size + header_size])
            blob = bytes(self._buffer[_HEAD.size + header_size:total])
            del self._buffer[:total]
            try:
                message = json.loads(header.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise ProtocolError(f"Unreadable message: {exc}") from exc
            if not isinstance(message, dict) or not isinstance(message.get("t"), str):
                raise ProtocolError("A message needs a type")
            frames.append((message, blob))
        return frames
