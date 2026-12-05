"""Share codes: how to reach a shared board without the file (no Qt).

``PXR-AEBA-GBAQ-…``: base32 of a version byte, the IPv4 address, the port, an 8-byte secret
and the first 4 bytes of the certificate's SHA-256 fingerprint, then a check byte so a typo is
caught at once. Pasting it into Join connects directly; the secret lets you in and the
fingerprint makes sure it is really that computer.
"""

from __future__ import annotations

import base64
import hashlib
import ipaddress
import secrets
import struct
from dataclasses import dataclass

VERSION = 1
_LAYOUT = struct.Struct(">B4sH8s4s")  # 19 bytes, then one check byte


def _check(raw: bytes) -> bytes:
    return hashlib.sha256(raw).digest()[:1]


@dataclass(frozen=True)
class ShareCode:
    host: str
    port: int
    secret: str          # hex of 8 bytes
    fingerprint: str     # hex prefix (8 characters) of the certificate fingerprint

    def text(self) -> str:
        raw = _LAYOUT.pack(VERSION, ipaddress.IPv4Address(self.host).packed, self.port,
                           bytes.fromhex(self.secret), bytes.fromhex(self.fingerprint[:8]))
        letters = base64.b32encode(raw + _check(raw)).decode("ascii").rstrip("=")
        return "PXR-" + "-".join(letters[i:i + 4] for i in range(0, len(letters), 4))


def new_secret() -> str:
    return secrets.token_hex(8)


def parse(text: str) -> ShareCode:
    """Read a share code (dashes, spaces and letter case don't matter)."""
    cleaned = "".join(ch for ch in str(text).upper() if ch.isalnum())
    if cleaned.startswith("PXR"):
        cleaned = cleaned[3:]
    padded = cleaned + "=" * (-len(cleaned) % 8)
    try:
        data = base64.b32decode(padded)
        raw, check = data[:-1], data[-1:]
        version, host, port, secret, fingerprint = _LAYOUT.unpack(raw)
    except (ValueError, struct.error) as exc:
        raise ValueError("That is not a pixelRef share code") from exc
    if _check(raw) != check:
        raise ValueError("That share code has a typo: check it letter by letter")
    if version != VERSION:
        raise ValueError("This share code is from a different pixelRef version")
    return ShareCode(str(ipaddress.IPv4Address(host)), port, secret.hex(), fingerprint.hex())
