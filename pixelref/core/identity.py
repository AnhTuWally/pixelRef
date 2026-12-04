"""Who is using this copy of pixelRef: the operating-system account.

Edits are attributed to the account the person is signed in to the computer
with, not to a name they type. On Windows that is ``DOMAIN\\user`` and the
account's SID (read with ``ctypes``, no pywin32); elsewhere the username, uid
and host name.

``verified`` says whether someone else checked it: an identity read locally is
only *reported* (``False``). A collaboration host that confirmed it through a
Windows/Kerberos handshake marks it ``True``.
"""

from __future__ import annotations

import getpass
import os
import socket
import sys
from dataclasses import asdict, dataclass, replace
from typing import Any


@dataclass(frozen=True)
class Identity:
    user: str                 # account name, without the domain
    domain: str = ""          # Windows domain or computer name; "" elsewhere
    sid: str = ""             # Windows SID, or "uid:<n>" on POSIX
    machine: str = ""         # host name of the computer
    verified: bool = False

    @property
    def account(self) -> str:
        """How the account is written: ``DOMAIN\\user`` on Windows, ``user`` elsewhere."""
        return f"{self.domain}\\{self.user}" if self.domain else self.user

    @property
    def key(self) -> tuple[str, str, str]:
        """What makes two identities the same account (not the machine or verification)."""
        return (self.domain.lower(), self.user.lower(), self.sid)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Identity":
        return cls(
            user=str(data.get("user", "") or "unknown"),
            domain=str(data.get("domain", "") or ""),
            sid=str(data.get("sid", "") or ""),
            machine=str(data.get("machine", "") or ""),
            verified=bool(data.get("verified", False)),
        )

    def with_verified(self, verified: bool) -> "Identity":
        return replace(self, verified=verified)


_CACHED: Identity | None = None


def current_identity(refresh: bool = False) -> Identity:
    """The account this process runs as (cached)."""
    global _CACHED
    if _CACHED is None or refresh:
        _CACHED = _windows_identity() if sys.platform == "win32" else _posix_identity()
    return _CACHED


def _machine() -> str:
    try:
        return socket.gethostname()
    except OSError:
        return os.environ.get("COMPUTERNAME", "") or os.environ.get("HOSTNAME", "")


def _posix_identity() -> Identity:
    try:
        import pwd

        uid = os.getuid()
        user = pwd.getpwuid(uid).pw_name
        sid = f"uid:{uid}"
    except (ImportError, KeyError, AttributeError):
        user, sid = _fallback_user(), ""
    return Identity(user=user, domain="", sid=sid, machine=_machine())


def _fallback_user() -> str:
    try:
        return getpass.getuser()
    except Exception:  # noqa: BLE001 - getpass raises various errors without a login name
        return "unknown"


def _windows_identity() -> Identity:  # pragma: no cover - exercised on Windows only
    domain, user = "", ""
    try:
        import ctypes
        from ctypes import wintypes

        secur32 = ctypes.WinDLL("secur32", use_last_error=True)
        name_sam_compatible = 2
        size = wintypes.ULONG(0)
        secur32.GetUserNameExW(name_sam_compatible, None, ctypes.byref(size))
        buffer = ctypes.create_unicode_buffer(size.value or 256)
        if secur32.GetUserNameExW(name_sam_compatible, buffer, ctypes.byref(size)):
            full = buffer.value
            if "\\" in full:
                domain, user = full.split("\\", 1)
            else:
                user = full
    except Exception:  # noqa: BLE001
        pass
    if not user:
        user = os.environ.get("USERNAME", "") or _fallback_user()
        domain = os.environ.get("USERDOMAIN", "")
    return Identity(user=user, domain=domain, sid=_windows_sid(), machine=_machine())


def _windows_sid() -> str:  # pragma: no cover - Windows only
    try:
        import ctypes
        from ctypes import wintypes

        advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        token = wintypes.HANDLE()
        token_query = 0x0008
        if not advapi32.OpenProcessToken(kernel32.GetCurrentProcess(), token_query, ctypes.byref(token)):
            return ""
        try:
            token_user = 1
            size = wintypes.DWORD(0)
            advapi32.GetTokenInformation(token, token_user, None, 0, ctypes.byref(size))
            buffer = ctypes.create_string_buffer(size.value)
            if not advapi32.GetTokenInformation(token, token_user, buffer, size, ctypes.byref(size)):
                return ""
            sid_pointer = ctypes.cast(buffer, ctypes.POINTER(ctypes.c_void_p))[0]
            text = wintypes.LPWSTR()
            if not advapi32.ConvertSidToStringSidW(ctypes.c_void_p(sid_pointer), ctypes.byref(text)):
                return ""
            value = text.value or ""
            kernel32.LocalFree(text)
            return value
        finally:
            kernel32.CloseHandle(token)
    except Exception:  # noqa: BLE001
        return ""
