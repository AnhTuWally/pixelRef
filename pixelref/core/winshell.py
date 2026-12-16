"""Windows integration: open ``.pxref`` files with pixelRef, list it under "Open with" for the media files
a board can hold, and add Start menu and desktop shortcuts.

Everything is written for the current user only (HKCU and the user's own Start menu and desktop
folders), so no administrator rights are needed. The same code runs from the installer
(``pixelref-cli shell register``), from the first-launch offer and from Help → Windows Integration….

What was written is recorded under ``HKCU\\Software\\pixelRef\\ShellIntegration`` so that
:func:`unregister` removes exactly that and :func:`refresh_if_moved` can follow a copy that was moved
to another folder. Pinning to the taskbar is left to the user: Windows doesn't let apps do it.
"""

from __future__ import annotations

import ctypes
import os
import sys
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

EXTENSION = ".pxref"
PROG_ID = "pixelRef.Scene"
PROG_ID_NAME = "pixelRef Board"
APP_NAME = "pixelRef"
EXE_NAME = "pixelRef.exe"
SHORTCUT_NAME = "pixelRef.lnk"

# The media types pixelRef is listed under "Open with" for (never as the default app). The plugins that
# read them own the real lists; core can't import those, so tests/test_winshell.py keeps this one and
# packaging/installer/pixelref.iss in step with them.
MEDIA_PROG_ID = "pixelRef.Media"
MEDIA_PROG_ID_NAME = "pixelRef Media"
MEDIA_EXTS = (
    ".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tif", ".tiff",  # images
    ".exr", ".hdr", ".pic", ".pfm", ".dpx", ".cin",                     # HDR images
    ".mp4", ".mov", ".m4v", ".avi", ".mkv", ".webm", ".wmv",            # movies
    ".obj", ".glb", ".gltf", ".stl", ".ply", ".abc",                    # 3D models
    ".md", ".markdown",                                                 # Markdown
)

IS_WINDOWS = sys.platform == "win32"


def _known_folder(env: str, *parts: str) -> Path | None:
    base = os.environ.get(env)
    return Path(base, *parts) if base else None


def _desktop_dir() -> Path | None:
    """The user's Desktop folder, wherever it was moved (OneDrive and the like)."""
    if IS_WINDOWS:
        try:
            import ctypes
            from ctypes import wintypes

            buf = ctypes.create_unicode_buffer(wintypes.MAX_PATH)
            CSIDL_DESKTOPDIRECTORY = 0x10
            if ctypes.windll.shell32.SHGetFolderPathW(None, CSIDL_DESKTOPDIRECTORY, None, 0, buf) == 0 and buf.value:
                return Path(buf.value)
        except (AttributeError, OSError):
            pass
    return _known_folder("USERPROFILE", "Desktop")


@dataclass
class Layout:
    """Where integration is written. The defaults are the real per-user locations; the tests
    point everything at a scratch registry key and temporary folders."""

    classes_key: str = r"Software\Classes"
    state_key: str = r"Software\pixelRef\ShellIntegration"
    start_menu_dir: Path | None = field(default_factory=lambda: _known_folder(
        "APPDATA", "Microsoft", "Windows", "Start Menu", "Programs"))
    desktop_dir: Path | None = field(default_factory=_desktop_dir)
    notify: bool = True  # tell Explorer that file associations changed


@dataclass(frozen=True)
class Status:
    registered: bool            # pixelRef opens .pxref files (as recorded by us)
    exe: str                    # the exe it's registered to ("" when not registered)
    start_menu: bool
    desktop: bool
    current: bool               # registered to the exe that's running now
    owner_prog_id: str          # what .pxref is mapped to under HKCU\Software\Classes right now

    def describe(self) -> str:
        if not self.registered:
            return "Not set up: .pxRef files don't open with pixelRef, and it isn't in the Start menu."
        parts = [".pxRef files open with pixelRef"]
        if self.start_menu:
            parts.append("Start menu shortcut")
        if self.desktop:
            parts.append("desktop shortcut")
        text = "Set up: " + ", ".join(parts) + "."
        if not self.current:
            text += f"\nRegistered to a different copy: {self.exe}"
        if self.owner_prog_id and self.owner_prog_id != PROG_ID:
            text += f"\n.pxref is currently mapped to {self.owner_prog_id}."
        return text


# ---- The exe ---------------------------------------------------------------------------------------

def current_exe() -> Path | None:
    """The windowed pixelRef.exe of this standalone copy, or None when running from source."""
    if not getattr(sys, "frozen", False):
        return None
    exe = Path(sys.executable).resolve()
    gui = exe.with_name(EXE_NAME)  # pixelref-cli.exe sits next to pixelRef.exe and shares _internal
    return gui if gui.is_file() else exe


def open_command(exe: Path) -> str:
    return f'"{exe}" "%1"'


# ---- Registry helpers --------------------------------------------------------------------------------

def _winreg():  # noqa: ANN202
    import winreg

    return winreg


def _set(path: str, name: str | None, value: str) -> None:
    winreg = _winreg()
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_WRITE) as key:
        winreg.SetValueEx(key, name or "", 0, winreg.REG_SZ, value)


def _get(path: str, name: str | None = None) -> str:
    winreg = _winreg()
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path) as key:
            value, _kind = winreg.QueryValueEx(key, name or "")
            return str(value)
    except OSError:
        return ""


def _has_value(path: str, name: str) -> bool:
    """Whether the value exists (the "Open with" entries are empty strings, which _get can't tell apart)."""
    winreg = _winreg()
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path) as key:
            winreg.QueryValueEx(key, name)
            return True
    except OSError:
        return False


def _delete_value(path: str, name: str) -> None:
    winreg = _winreg()
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_SET_VALUE) as key:
            winreg.DeleteValue(key, name)
    except OSError:
        pass


def _delete_tree(path: str) -> None:
    winreg = _winreg()
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_READ | winreg.KEY_WRITE) as key:
            while True:
                try:
                    child = winreg.EnumKey(key, 0)
                except OSError:
                    break
                _delete_tree(f"{path}\\{child}")
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, path)
    except OSError:
        pass


def _is_empty(path: str) -> bool:
    winreg = _winreg()
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path) as key:
            subkeys, values, _ = winreg.QueryInfoKey(key)
            return subkeys == 0 and values == 0
    except OSError:
        return False


def _notify_assoc_changed() -> None:
    try:
        import ctypes

        SHCNE_ASSOCCHANGED, SHCNF_IDLIST = 0x08000000, 0x0000
        ctypes.windll.shell32.SHChangeNotify(SHCNE_ASSOCCHANGED, SHCNF_IDLIST, None, None)
    except (AttributeError, OSError):
        pass


# ---- Shortcuts (native Windows COM IShellLinkW + IPersistFile) -----------------------------------


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", ctypes.c_uint32),
        ("Data2", ctypes.c_uint16),
        ("Data3", ctypes.c_uint16),
        ("Data4", ctypes.c_ubyte * 8),
    ]


def _guid(text: str) -> _GUID:
    return _GUID.from_buffer_copy(uuid.UUID(text).bytes_le)


_CLSID_SHELL_LINK = _guid("00021401-0000-0000-C000-000000000046")
_IID_ISHELL_LINK_W = _guid("000214F9-0000-0000-C000-000000000046")
_IID_IPERSIST_FILE = _guid("0000010b-0000-0000-C000-000000000046")


def _com_call(ptr: ctypes.c_void_p, index: int, restype: Any, argtypes: list[Any], *args: Any) -> Any:
    vtable = ctypes.c_void_p.from_address(ptr.value).value
    fn_addr = ctypes.c_void_p.from_address(vtable + index * ctypes.sizeof(ctypes.c_void_p)).value
    proto = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)
    return proto(fn_addr)(ptr, *args)


def _check_hr(hr: int, action: str, lnk: Path) -> None:
    if hr < 0:
        raise OSError(f"Couldn't create the shortcut {lnk} ({action}: 0x{hr & 0xFFFFFFFF:08X})")


def make_shortcut(lnk: Path, target: Path) -> None:
    """Write a ``.lnk`` to ``target`` through Windows COM ``IShellLinkW`` + ``IPersistFile``."""
    if not IS_WINDOWS:
        raise OSError("Windows shortcuts are only available on Windows.")
    lnk.parent.mkdir(parents=True, exist_ok=True)
    ole32 = ctypes.WinDLL("ole32")
    ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    ole32.CoInitializeEx.restype = ctypes.c_int32
    ole32.CoUninitialize.argtypes = []
    ole32.CoUninitialize.restype = None
    ole32.CoCreateInstance.argtypes = [
        ctypes.POINTER(_GUID),
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.POINTER(_GUID),
        ctypes.POINTER(ctypes.c_void_p),
    ]
    ole32.CoCreateInstance.restype = ctypes.c_int32

    coinit_apartment = 0x2
    clsctx_inproc_server = 0x1
    rpc_e_changed_mode = -2147417850  # 0x80010106

    hr = int(ole32.CoInitializeEx(None, coinit_apartment))
    should_uninit = hr in (0, 1)
    if hr < 0 and hr != rpc_e_changed_mode:
        _check_hr(hr, "CoInitializeEx", lnk)

    shell_link = ctypes.c_void_p()
    persist_file = ctypes.c_void_p()
    try:
        _check_hr(
            int(ole32.CoCreateInstance(
                ctypes.byref(_CLSID_SHELL_LINK),
                None,
                clsctx_inproc_server,
                ctypes.byref(_IID_ISHELL_LINK_W),
                ctypes.byref(shell_link),
            )),
            "CoCreateInstance",
            lnk,
        )
        _check_hr(int(_com_call(shell_link, 20, ctypes.c_int32, [ctypes.c_wchar_p], str(target))), "SetPath", lnk)
        _check_hr(
            int(_com_call(shell_link, 9, ctypes.c_int32, [ctypes.c_wchar_p], str(target.parent))),
            "SetWorkingDirectory",
            lnk,
        )
        _check_hr(
            int(_com_call(shell_link, 17, ctypes.c_int32, [ctypes.c_wchar_p, ctypes.c_int], str(target), 0)),
            "SetIconLocation",
            lnk,
        )
        _check_hr(
            int(_com_call(shell_link, 7, ctypes.c_int32, [ctypes.c_wchar_p], "pixelRef reference board")),
            "SetDescription",
            lnk,
        )
        _check_hr(
            int(_com_call(
                shell_link,
                0,
                ctypes.c_int32,
                [ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p)],
                ctypes.byref(_IID_IPERSIST_FILE),
                ctypes.byref(persist_file),
            )),
            "QueryInterface(IPersistFile)",
            lnk,
        )
        _check_hr(
            int(_com_call(persist_file, 6, ctypes.c_int32, [ctypes.c_wchar_p, ctypes.c_int], str(lnk), 1)),
            "IPersistFile::Save",
            lnk,
        )
    finally:
        if persist_file.value:
            _com_call(persist_file, 2, ctypes.c_ulong, [])
        if shell_link.value:
            _com_call(shell_link, 2, ctypes.c_ulong, [])
        if should_uninit:
            ole32.CoUninitialize()

    if not lnk.is_file():
        raise OSError(f"Couldn't create the shortcut {lnk}")


ShortcutMaker = Callable[[Path, Path], None]


# ---- Public API ------------------------------------------------------------------------------------

def status(layout: Layout | None = None, exe: Path | None = None) -> Status:
    layout = layout or Layout()
    if not IS_WINDOWS:
        return Status(False, "", False, False, False, "")
    recorded = _get(layout.state_key, "Exe")
    exe = exe or current_exe()
    current = bool(recorded) and exe is not None and os.path.normcase(recorded) == os.path.normcase(str(exe))
    return Status(registered=bool(recorded), exe=recorded,
                  start_menu=_get(layout.state_key, "StartMenu") == "1",
                  desktop=_get(layout.state_key, "Desktop") == "1",
                  current=current,
                  owner_prog_id=_get(f"{layout.classes_key}\\{EXTENSION}"))


def _write_prog_id(classes: str, prog_id: str, name: str, exe: Path) -> None:
    key = f"{classes}\\{prog_id}"
    _set(key, None, name)
    _set(key, "FriendlyTypeName", name)
    _set(f"{key}\\DefaultIcon", None, f'"{exe}",0')
    _set(f"{key}\\shell", None, "open")
    _set(f"{key}\\shell\\open", "FriendlyAppName", APP_NAME)
    _set(f"{key}\\shell\\open\\command", None, open_command(exe))


def _media_keys(classes: str, ext: str) -> tuple[tuple[str, str], tuple[str, str]]:
    """The two (key, value name) entries that list pixelRef under "Open with" for ``ext``."""
    return ((f"{classes}\\{ext}\\OpenWithProgids", MEDIA_PROG_ID),
            (f"{classes}\\Applications\\{EXE_NAME}\\SupportedTypes", ext))


def _register_media(classes: str, exe: Path) -> None:
    """List pixelRef under "Open with" for MEDIA_EXTS. A type's default value (its default app) is
    never written."""
    _write_prog_id(classes, MEDIA_PROG_ID, MEDIA_PROG_ID_NAME, exe)
    for ext in MEDIA_EXTS:
        for key, name in _media_keys(classes, ext):
            _set(key, name, "")


def _media_registered(classes: str, exe: Path) -> bool:
    command = _get(f"{classes}\\{MEDIA_PROG_ID}\\shell\\open\\command")
    return (os.path.normcase(command) == os.path.normcase(open_command(exe))
            and all(_has_value(key, name) for ext in MEDIA_EXTS for key, name in _media_keys(classes, ext)))


def _unregister_media(classes: str) -> None:
    """Remove our "Open with" values, then the keys that leaves empty. Other apps' entries stay."""
    for ext in MEDIA_EXTS:
        ext_key = f"{classes}\\{ext}"
        progids = f"{ext_key}\\OpenWithProgids"
        if not _has_value(progids, MEDIA_PROG_ID):
            continue
        _delete_value(progids, MEDIA_PROG_ID)
        for key in (progids, ext_key):
            if _is_empty(key):
                _delete_tree(key)
    _delete_tree(f"{classes}\\{MEDIA_PROG_ID}")


def register(exe: Path, *, start_menu: bool = True, desktop: bool = False, layout: Layout | None = None,
             shortcut: ShortcutMaker = make_shortcut) -> Status:
    """Make .pxref files open with ``exe``, list it under "Open with" for MEDIA_EXTS and add the
    shortcuts asked for. Safe to repeat: it rewrites everything for the new path and removes a desktop
    shortcut that's no longer wanted."""
    if not IS_WINDOWS:
        raise OSError("Windows integration is only available on Windows.")
    layout = layout or Layout()
    exe = Path(exe)
    classes = layout.classes_key

    _set(f"{classes}\\{EXTENSION}", None, PROG_ID)
    _set(f"{classes}\\{EXTENSION}", "Content Type", "application/x-pixelref")
    _set(f"{classes}\\{EXTENSION}", "PerceivedType", "document")
    _set(f"{classes}\\{EXTENSION}\\OpenWithProgids", PROG_ID, "")

    _write_prog_id(classes, PROG_ID, PROG_ID_NAME, exe)

    app_key = f"{classes}\\Applications\\{EXE_NAME}"
    _set(app_key, "FriendlyAppName", APP_NAME)
    _set(f"{app_key}\\DefaultIcon", None, f'"{exe}",0')
    _set(f"{app_key}\\SupportedTypes", EXTENSION, "")
    _set(f"{app_key}\\shell\\open\\command", None, open_command(exe))

    # Record first, so that a failure below still leaves something unregister() can clean up.
    _set(layout.state_key, "Exe", str(exe))
    _register_media(classes, exe)
    errors: list[str] = []
    for wanted, folder, flag in ((start_menu, layout.start_menu_dir, "StartMenu"),
                                 (desktop, layout.desktop_dir, "Desktop")):
        lnk = folder / SHORTCUT_NAME if folder else None
        if wanted and lnk is not None:
            try:
                shortcut(lnk, exe)
                _set(layout.state_key, flag, "1")
            except OSError as exc:
                errors.append(str(exc))
                _set(layout.state_key, flag, "0")
        else:
            if lnk is not None and _get(layout.state_key, flag) == "1":
                lnk.unlink(missing_ok=True)
            _set(layout.state_key, flag, "0")
    if layout.notify:
        _notify_assoc_changed()
    if errors:
        raise OSError("\n".join(errors))
    return status(layout, exe)


def unregister(layout: Layout | None = None) -> Status:
    """Remove what :func:`register` wrote. .pxref is only unmapped if it still points at pixelRef."""
    if not IS_WINDOWS:
        return status(layout)
    layout = layout or Layout()
    classes = layout.classes_key
    for flag, folder in (("StartMenu", layout.start_menu_dir), ("Desktop", layout.desktop_dir)):
        if _get(layout.state_key, flag) == "1" and folder is not None:
            (folder / SHORTCUT_NAME).unlink(missing_ok=True)
    ext_key = f"{classes}\\{EXTENSION}"
    _delete_value(f"{ext_key}\\OpenWithProgids", PROG_ID)
    if _is_empty(f"{ext_key}\\OpenWithProgids"):
        _delete_tree(f"{ext_key}\\OpenWithProgids")
    if _get(ext_key) == PROG_ID:
        _delete_tree(ext_key)
    _delete_tree(f"{classes}\\{PROG_ID}")
    _unregister_media(classes)
    _delete_tree(f"{classes}\\Applications\\{EXE_NAME}")
    _delete_tree(layout.state_key)
    if layout.notify:
        _notify_assoc_changed()
    return status(layout)


def refresh_if_moved(exe: Path | None = None, layout: Layout | None = None,
                     shortcut: ShortcutMaker = make_shortcut) -> bool:
    """When this copy was registered from another folder (it was moved, or the zip was unpacked
    somewhere new), point everything at the running exe. When this copy is the registered one but lacks
    some of the "Open with" entries (it was set up by an older version and updated in place), add those
    and leave the shortcuts alone. Returns True when something was rewritten.
    Never raises: it runs at every start."""
    try:
        exe = exe or current_exe()
        if exe is None or not IS_WINDOWS:
            return False
        state = status(layout, exe)
        if state.current:
            layout = layout or Layout()
            if _media_registered(layout.classes_key, exe):
                return False
            _register_media(layout.classes_key, exe)
            if layout.notify:
                _notify_assoc_changed()
            return True
        if not state.registered or Path(state.exe).is_file():
            # Not ours to change: another copy that still exists keeps its registration.
            return False
        register(exe, start_menu=state.start_menu, desktop=state.desktop, layout=layout, shortcut=shortcut)
        return True
    except Exception:  # noqa: BLE001
        return False


# ---- Command line: pixelref shell register|unregister|status -------------------------------------

def cli(argv: list[str]) -> int:
    import argparse

    parser = argparse.ArgumentParser(prog="pixelref shell",
                                     description="Set up pixelRef in Windows: open .pxRef files with it, "
                                                 "add Start menu and desktop shortcuts (current user only).")
    sub = parser.add_subparsers(dest="action", required=True)
    reg = sub.add_parser("register", help="open .pxRef files with pixelRef and add shortcuts")
    reg.add_argument("--desktop", action="store_true", help="also add a desktop shortcut")
    reg.add_argument("--no-start-menu", action="store_true", help="don't add a Start menu shortcut")
    reg.add_argument("--exe", help="the pixelRef.exe to register (default: this copy)")
    sub.add_parser("unregister", help="remove everything 'register' added")
    sub.add_parser("status", help="show what is set up")
    args = parser.parse_args(argv)
    if not IS_WINDOWS:
        print("Windows integration is only available on Windows.", file=sys.stderr)
        return 2
    if args.action == "status":
        print(status().describe())
        return 0
    if args.action == "unregister":
        unregister()
        print("Removed pixelRef's file association and shortcuts.")
        return 0
    exe = Path(args.exe).resolve() if args.exe else current_exe()
    if exe is None or not exe.is_file():
        print("Couldn't find pixelRef.exe: pass --exe, or run this from the standalone pixelRef.", file=sys.stderr)
        return 2
    try:
        state = register(exe, start_menu=not args.no_start_menu, desktop=args.desktop)
    except OSError as exc:
        print(f"Set up with problems: {exc}", file=sys.stderr)
        return 1
    print(state.describe())
    return 0
