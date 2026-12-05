"""Windows integration: open ``.pxref`` files with pixelRef and add Start menu and desktop shortcuts.

Everything is written for the current user only (HKCU and the user's own Start menu and desktop
folders), so no administrator rights are needed. The same code runs from the installer
(``pixelref-cli shell register``), from the first-launch offer and from Help → Windows Integration….

What was written is recorded under ``HKCU\\Software\\pixelRef\\ShellIntegration`` so that
:func:`unregister` removes exactly that and :func:`refresh_if_moved` can follow a copy that was moved
to another folder. Pinning to the taskbar is left to the user: Windows doesn't let apps do it.
"""

from __future__ import annotations

import os
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

EXTENSION = ".pxref"
PROG_ID = "pixelRef.Scene"
PROG_ID_NAME = "pixelRef Board"
APP_NAME = "pixelRef"
EXE_NAME = "pixelRef.exe"
SHORTCUT_NAME = "pixelRef.lnk"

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


# ---- Shortcuts -------------------------------------------------------------------------------------

_PS_SHORTCUT = (
    "$s = (New-Object -ComObject WScript.Shell).CreateShortcut($env:PXR_LNK); "
    "$s.TargetPath = $env:PXR_TARGET; $s.WorkingDirectory = $env:PXR_DIR; "
    "$s.IconLocation = $env:PXR_TARGET + ',0'; $s.Description = 'pixelRef reference board'; $s.Save()"
)


def make_shortcut(lnk: Path, target: Path) -> None:
    """Write a .lnk to ``target`` (through Windows Script Host; values go in the environment, so
    no path is ever parsed as PowerShell)."""
    lnk.parent.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, PXR_LNK=str(lnk), PXR_TARGET=str(target), PXR_DIR=str(target.parent))
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                             "-Command", _PS_SHORTCUT], env=env, capture_output=True, text=True, timeout=30,
                            creationflags=flags)
    if result.returncode != 0 or not lnk.is_file():
        raise OSError(f"Couldn't create the shortcut {lnk}: {(result.stderr or result.stdout).strip()}")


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


def register(exe: Path, *, start_menu: bool = True, desktop: bool = False, layout: Layout | None = None,
             shortcut: ShortcutMaker = make_shortcut) -> Status:
    """Make .pxref files open with ``exe`` and add the shortcuts asked for. Safe to repeat: it
    rewrites everything for the new path and removes a desktop shortcut that's no longer wanted."""
    if not IS_WINDOWS:
        raise OSError("Windows integration is only available on Windows.")
    layout = layout or Layout()
    exe = Path(exe)
    classes = layout.classes_key
    command = open_command(exe)
    icon = f'"{exe}",0'

    _set(f"{classes}\\{EXTENSION}", None, PROG_ID)
    _set(f"{classes}\\{EXTENSION}", "Content Type", "application/x-pixelref")
    _set(f"{classes}\\{EXTENSION}", "PerceivedType", "document")
    _set(f"{classes}\\{EXTENSION}\\OpenWithProgids", PROG_ID, "")

    _set(f"{classes}\\{PROG_ID}", None, PROG_ID_NAME)
    _set(f"{classes}\\{PROG_ID}", "FriendlyTypeName", PROG_ID_NAME)
    _set(f"{classes}\\{PROG_ID}\\DefaultIcon", None, icon)
    _set(f"{classes}\\{PROG_ID}\\shell", None, "open")
    _set(f"{classes}\\{PROG_ID}\\shell\\open", "FriendlyAppName", APP_NAME)
    _set(f"{classes}\\{PROG_ID}\\shell\\open\\command", None, command)

    app_key = f"{classes}\\Applications\\{EXE_NAME}"
    _set(app_key, "FriendlyAppName", APP_NAME)
    _set(f"{app_key}\\DefaultIcon", None, icon)
    _set(f"{app_key}\\SupportedTypes", EXTENSION, "")
    _set(f"{app_key}\\shell\\open\\command", None, command)

    # Record first, so that a failed shortcut still leaves something unregister() can clean up.
    _set(layout.state_key, "Exe", str(exe))
    errors: list[str] = []
    for wanted, folder, flag in ((start_menu, layout.start_menu_dir, "StartMenu"),
                                 (desktop, layout.desktop_dir, "Desktop")):
        lnk = folder / SHORTCUT_NAME if folder else None
        if wanted and lnk is not None:
            try:
                shortcut(lnk, exe)
                _set(layout.state_key, flag, "1")
            except (OSError, subprocess.SubprocessError) as exc:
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
    _delete_tree(f"{classes}\\Applications\\{EXE_NAME}")
    _delete_tree(layout.state_key)
    if layout.notify:
        _notify_assoc_changed()
    return status(layout)


def refresh_if_moved(exe: Path | None = None, layout: Layout | None = None,
                     shortcut: ShortcutMaker = make_shortcut) -> bool:
    """When this copy was registered from another folder (it was moved, or the zip was unpacked
    somewhere new), point everything at the running exe. Returns True when something was rewritten.
    Never raises: it runs at every start."""
    try:
        exe = exe or current_exe()
        if exe is None or not IS_WINDOWS:
            return False
        state = status(layout, exe)
        if not state.registered or state.current or Path(state.exe).is_file():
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
