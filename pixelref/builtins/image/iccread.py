"""The ICC profile embedded in an image file, read from its header without decoding it.

Colour management needs to know an image's profile before it decodes the
pixels (the profile decides which decoded copy it is), and Qt only tells it
after a full read. This reads it straight from the file:

* PNG: the ``iCCP`` chunk (zlib-compressed); an ``sRGB`` chunk declares sRGB;
* JPEG: the ``APP2 ICC_PROFILE`` segments, joined in order;
* WebP: the ``ICCP`` chunk of an extended (``VP8X``) file;
* TIFF: tag 34675 (either byte order).

Pure Python, any thread. Damaged or truncated headers give ``None``, never an
error.
"""

from __future__ import annotations

import struct
import zlib
from pathlib import Path
from typing import Any

SRGB = b"sRGB-declared"  # returned for a PNG that declares sRGB with its sRGB chunk (no profile)
HEAD_BYTES = 4 * 1024 * 1024  # profiles sit before the pixel data; never read more than this
MAX_PROFILE = 4 * 1024 * 1024


def read_icc(source: Any) -> bytes | None:
    """The ICC profile of an image (a file path or its bytes): the profile's bytes, ``SRGB``
    for a PNG declaring sRGB, or None (no profile, an unknown format or a damaged header)."""
    try:
        data = _head(source)
        if data.startswith(b"\x89PNG\r\n\x1a\n"):
            return _png(data)
        if data.startswith(b"\xff\xd8"):
            return _jpeg(data)
        if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
            return _webp(data)
        if data[:4] in (b"II*\x00", b"MM\x00*"):
            return _tiff(data, source)
    except (OSError, ValueError, struct.error, zlib.error, IndexError):
        return None
    return None


def _head(source: Any) -> bytes:
    if isinstance(source, (bytes, bytearray, memoryview)):
        return bytes(source[:HEAD_BYTES])
    with open(Path(source), "rb") as file:
        return file.read(HEAD_BYTES)


def _png(data: bytes) -> bytes | None:
    pos = 8
    while pos + 8 <= len(data):
        length, kind = struct.unpack(">I4s", data[pos:pos + 8])
        body = data[pos + 8:pos + 8 + length]
        if kind == b"iCCP":
            name_end = body.index(b"\x00")
            if body[name_end + 1] != 0:  # compression method: only zlib exists
                return None
            return _checked(zlib.decompress(body[name_end + 2:]))
        if kind == b"sRGB":
            return SRGB
        if kind in (b"IDAT", b"IEND"):
            return None
        pos += 12 + length
    return None


def _jpeg(data: bytes) -> bytes | None:
    parts: dict[int, bytes] = {}
    count = 0
    pos = 2
    while pos + 4 <= len(data):
        if data[pos] != 0xFF:
            return None
        marker = data[pos + 1]
        if marker == 0xFF:  # fill byte
            pos += 1
            continue
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
            pos += 2
            continue
        if marker in (0xDA, 0xD9):  # start of scan / end: no more headers
            break
        length = struct.unpack(">H", data[pos + 2:pos + 4])[0]
        body = data[pos + 4:pos + 2 + length]
        if marker == 0xE2 and body.startswith(b"ICC_PROFILE\x00") and len(body) > 14:
            parts[body[12]] = body[14:]
            count = body[13]
        pos += 2 + length
    if not parts or (count and len(parts) != count):
        return None
    return _checked(b"".join(parts[i] for i in sorted(parts)))


def _webp(data: bytes) -> bytes | None:
    pos = 12
    while pos + 8 <= len(data):
        kind = data[pos:pos + 4]
        length = struct.unpack("<I", data[pos + 4:pos + 8])[0]
        if kind == b"ICCP":
            return _checked(data[pos + 8:pos + 8 + length])
        if kind in (b"VP8 ", b"VP8L", b"ANIM"):
            return None
        pos += 8 + length + (length & 1)
    return None


def _tiff(data: bytes, source: Any) -> bytes | None:
    """The first IFD's ICC tag. libtiff often writes the IFD after the pixels: read where needed."""
    whole = bytes(source) if isinstance(source, (bytes, bytearray, memoryview)) else None

    def read_at(offset: int, size: int) -> bytes:
        if offset + size <= len(data):
            return data[offset:offset + size]
        if whole is not None:
            return whole[offset:offset + size]
        with open(Path(source), "rb") as file:
            file.seek(offset)
            return file.read(size)

    order = "<" if data[:2] == b"II" else ">"
    offset = struct.unpack(order + "I", data[4:8])[0]
    entries = struct.unpack(order + "H", read_at(offset, 2))[0]
    if entries > 4096:
        return None
    table = read_at(offset + 2, entries * 12)
    for i in range(entries):
        tag, kind, count, value = struct.unpack(order + "HHII", table[i * 12:i * 12 + 12])
        if tag != 34675:
            continue
        if kind not in (1, 7) or count > MAX_PROFILE:  # BYTE or UNDEFINED
            return None
        if count <= 4:
            return _checked(table[i * 12 + 8:i * 12 + 8 + count])
        return _checked(read_at(value, count))
    return None


def _checked(profile: bytes) -> bytes | None:
    """``profile`` if it looks like an ICC profile ("acsp" signature), else None."""
    if len(profile) < 132 or len(profile) > MAX_PROFILE or profile[36:40] != b"acsp":
        return None
    return profile
