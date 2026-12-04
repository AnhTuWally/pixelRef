"""Proving you may join, and who you are (no Qt).

**May join:** the manager's app knows two secrets: the session token (written in the lock file
next to the board, so anyone who can read the shared folder knows it) and the current share-code
secret. A joiner proves it knows one of them, plus the optional password, without sending them:
both sides pick a random nonce and exchange ``HMAC-SHA256(key, server nonce | client nonce |
role)``. The connection is TLS with a pinned certificate on top of that.

**Who you are:** the OS account (``core.identity``). When ``pyspnego`` is installed and both
computers are on a Windows domain (or have Kerberos), the joiner also runs a Negotiate handshake
and the manager's app learns the account from the domain itself: ``verified``. Otherwise the
account is as reported by the joiner's app.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
from typing import Any, Callable


def nonce() -> str:
    return secrets.token_hex(16)


def join_key(secret: str, password: str = "") -> bytes:
    return hashlib.sha256(f"pixelref-collab\0{secret}\0{password}".encode("utf-8")).digest()


def proof(key: bytes, server_nonce: str, client_nonce: str, role: str) -> str:
    message = f"{server_nonce}|{client_nonce}|{role}".encode("utf-8")
    return hmac.new(key, message, hashlib.sha256).hexdigest()


def check(key: bytes, server_nonce: str, client_nonce: str, role: str, given: str) -> bool:
    return hmac.compare_digest(proof(key, server_nonce, client_nonce, role), str(given or ""))


# ---- Negotiate (Kerberos / Windows domain) ---------------------------------------------------------


def negotiate_available() -> bool:
    try:
        import spnego  # noqa: F401
    except ImportError:
        return False
    return True


class NegotiateClient:
    """The joiner's side: produces tokens for the manager's app until it is satisfied."""

    def __init__(self, service: str = "host", hostname: str = "", factory: Callable[..., Any] | None = None) -> None:
        if factory is None:
            import spnego

            factory = spnego.client
        self._context = factory(hostname=hostname or None, service=service, protocol="negotiate")

    def step(self, token_in: str | None) -> str | None:
        raw = base64.b64decode(token_in) if token_in else None
        out = self._context.step(raw)
        return base64.b64encode(out).decode("ascii") if out else None


class NegotiateServer:
    """The manager's side: checks tokens and finally names the account the domain vouches for."""

    def __init__(self, factory: Callable[..., Any] | None = None) -> None:
        if factory is None:
            import spnego

            factory = spnego.server
        self._context = factory(protocol="negotiate")

    def step(self, token_in: str) -> str | None:
        out = self._context.step(base64.b64decode(token_in))
        return base64.b64encode(out).decode("ascii") if out else None

    @property
    def complete(self) -> bool:
        return bool(getattr(self._context, "complete", False))

    @property
    def account(self) -> tuple[str, str]:
        """(domain, user) of the verified account, e.g. ("STUDIO", "tom")."""
        principal = str(getattr(self._context, "client_principal", "") or "")
        if "\\" in principal:
            domain, user = principal.split("\\", 1)
        elif "@" in principal:
            user, realm = principal.split("@", 1)
            domain = realm.split(".")[0].upper()
        else:
            domain, user = "", principal
        return domain, user
