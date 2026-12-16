"""Windows integration (pixelref.core.winshell) and the single-instance hand-over (ui.single_instance).

The registry tests write under a scratch key in HKCU (removed afterwards), never the real
Software\\Classes, and the shortcuts go to temporary folders through a fake shortcut maker. Off Windows
they run against an in-memory stand-in for winreg."""

from __future__ import annotations

import contextlib
import os
import re
import sys
import uuid
from pathlib import Path
from unittest import mock

from harness import skip

from pixelref.core import winshell
from pixelref.ui import single_instance


class FakeWinreg:
    """The part of ``winreg`` winshell uses, in memory: keys and value names ignore case, creating a key
    creates its parents, and a key with subkeys can't be deleted."""

    HKEY_CURRENT_USER = object()
    KEY_READ, KEY_WRITE, KEY_SET_VALUE, REG_SZ = 1, 2, 4, 1

    def __init__(self) -> None:
        self.keys: dict[str, dict[str, str]] = {}

    @contextlib.contextmanager
    def _key(self, path: str):
        yield path.lower()

    def CreateKeyEx(self, _root, path: str, _reserved: int = 0, _access: int = 0):  # noqa: ANN001, ANN201, N802
        parts = path.lower().split("\\")
        for i in range(len(parts)):
            self.keys.setdefault("\\".join(parts[:i + 1]), {})
        return self._key(path)

    def OpenKey(self, _root, path: str, _reserved: int = 0, _access: int = 0):  # noqa: ANN001, ANN201, N802
        if path.lower() not in self.keys:
            raise FileNotFoundError(path)
        return self._key(path)

    def _subkeys(self, key: str) -> list[str]:
        return [k[len(key) + 1:] for k in self.keys if k.startswith(key + "\\") and "\\" not in k[len(key) + 1:]]

    def SetValueEx(self, key: str, name: str, _reserved: int, _kind: int, value: str) -> None:  # noqa: N802
        self.keys[key][name.lower()] = value

    def QueryValueEx(self, key: str, name: str) -> tuple[str, int]:  # noqa: N802
        if name.lower() not in self.keys[key]:
            raise FileNotFoundError(name)
        return self.keys[key][name.lower()], self.REG_SZ

    def DeleteValue(self, key: str, name: str) -> None:  # noqa: N802
        if self.keys[key].pop(name.lower(), None) is None:
            raise FileNotFoundError(name)

    def EnumKey(self, key: str, index: int) -> str:  # noqa: N802
        subkeys = self._subkeys(key)
        if index >= len(subkeys):
            raise OSError("no more data")
        return subkeys[index]

    def QueryInfoKey(self, key: str) -> tuple[int, int, int]:  # noqa: N802
        return len(self._subkeys(key)), len(self.keys[key]), 0

    def DeleteKey(self, _root, path: str) -> None:  # noqa: ANN001, N802
        if self._subkeys(path.lower()):
            raise PermissionError(path)
        del self.keys[path.lower()]


@contextlib.contextmanager
def scratch_layout(tmp_path: Path):
    """A winshell Layout under a scratch HKCU key and temporary folders, removed afterwards. Off Windows
    the registry is a FakeWinreg. Plain Python, so run_tests.py and pytest both run it."""
    if sys.platform != "win32":
        fake = FakeWinreg()
        with mock.patch.object(winshell, "_winreg", lambda: fake), mock.patch.object(winshell, "IS_WINDOWS", True):
            yield from _scratch_layout(tmp_path)
    else:
        yield from _scratch_layout(tmp_path)


def _scratch_layout(tmp_path: Path):
    root = rf"Software\pixelRefTest-{uuid.uuid4().hex[:8]}"
    lay = winshell.Layout(classes_key=rf"{root}\Classes", state_key=rf"{root}\State",
                          start_menu_dir=tmp_path / "start", desktop_dir=tmp_path / "desktop", notify=False)
    try:
        yield lay
    finally:
        winshell._delete_tree(root)


def fake_shortcut(lnk: Path, target: Path) -> None:
    lnk.parent.mkdir(parents=True, exist_ok=True)
    lnk.write_text(str(target), encoding="utf-8")


def test_register_writes_association_and_shortcuts(tmp_path: Path) -> None:
    with scratch_layout(tmp_path) as layout:
        exe = tmp_path / "app" / "pixelRef.exe"
        state = winshell.register(exe, start_menu=True, desktop=True, layout=layout, shortcut=fake_shortcut)
        classes = layout.classes_key
        assert winshell._get(rf"{classes}\.pxref") == winshell.PROG_ID
        assert winshell._get(rf"{classes}\{winshell.PROG_ID}\shell\open\command") == f'"{exe}" "%1"'
        assert winshell._get(rf"{classes}\{winshell.PROG_ID}\DefaultIcon") == f'"{exe}",0'
        assert winshell._get(rf"{classes}\Applications\pixelRef.exe", "FriendlyAppName") == "pixelRef"
        assert (layout.start_menu_dir / "pixelRef.lnk").read_text(encoding="utf-8") == str(exe)
        assert (layout.desktop_dir / "pixelRef.lnk").is_file()
        assert state.registered and state.start_menu and state.desktop and state.current
        assert state.owner_prog_id == winshell.PROG_ID


def test_reregister_drops_unwanted_desktop_shortcut(tmp_path: Path) -> None:
    with scratch_layout(tmp_path) as layout:
        exe = tmp_path / "pixelRef.exe"
        winshell.register(exe, desktop=True, layout=layout, shortcut=fake_shortcut)
        state = winshell.register(exe, desktop=False, layout=layout, shortcut=fake_shortcut)
        assert not (layout.desktop_dir / "pixelRef.lnk").exists()
        assert state.start_menu and not state.desktop


def test_unregister_removes_everything(tmp_path: Path) -> None:
    with scratch_layout(tmp_path) as layout:
        exe = tmp_path / "pixelRef.exe"
        winshell.register(exe, desktop=True, layout=layout, shortcut=fake_shortcut)
        state = winshell.unregister(layout)
        assert not state.registered
        assert winshell._get(rf"{layout.classes_key}\.pxref") == ""
        assert winshell._get(rf"{layout.classes_key}\{winshell.PROG_ID}") == ""
        assert not (layout.start_menu_dir / "pixelRef.lnk").exists()
        assert not (layout.desktop_dir / "pixelRef.lnk").exists()


def test_unregister_keeps_another_apps_mapping(tmp_path: Path) -> None:
    with scratch_layout(tmp_path) as layout:
        winshell.register(tmp_path / "pixelRef.exe", start_menu=False, layout=layout, shortcut=fake_shortcut)
        winshell._set(rf"{layout.classes_key}\.pxref", None, "Other.App")
        winshell.unregister(layout)
        assert winshell._get(rf"{layout.classes_key}\.pxref") == "Other.App"


def test_failed_shortcut_still_registers_and_reports(tmp_path: Path) -> None:
    with scratch_layout(tmp_path) as layout:
        def broken(_lnk: Path, _target: Path) -> None:
            raise OSError("no shell")

        try:
            winshell.register(tmp_path / "pixelRef.exe", layout=layout, shortcut=broken)
            raise AssertionError("the shortcut's error must reach the caller")
        except OSError as exc:
            assert "no shell" in str(exc)
        state = winshell.status(layout, tmp_path / "pixelRef.exe")
        assert state.registered and not state.start_menu


def test_refresh_follows_a_moved_copy_only(tmp_path: Path) -> None:
    with scratch_layout(tmp_path) as layout:
        old = tmp_path / "old" / "pixelRef.exe"
        new = tmp_path / "new" / "pixelRef.exe"
        winshell.register(old, layout=layout, shortcut=fake_shortcut)
        old.parent.mkdir()
        old.write_bytes(b"")  # the old copy still exists: it keeps the registration
        assert not winshell.refresh_if_moved(new, layout, shortcut=fake_shortcut)
        old.unlink()  # moved away: follow it
        assert winshell.refresh_if_moved(new, layout, shortcut=fake_shortcut)
        assert winshell.status(layout, new).current
        assert not winshell.refresh_if_moved(new, layout, shortcut=fake_shortcut)  # nothing more to do


# ---- "Open with" for media files -------------------------------------------------------------------

def progids(layout: winshell.Layout, ext: str) -> str:
    return rf"{layout.classes_key}\{ext}\OpenWithProgids"


def key_exists(path: str) -> bool:
    winreg = winshell._winreg()
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path):
            return True
    except OSError:
        return False


def media_listed(layout: winshell.Layout, ext: str) -> bool:
    return (winshell._has_value(progids(layout, ext), winshell.MEDIA_PROG_ID)
            and winshell._has_value(rf"{layout.classes_key}\Applications\pixelRef.exe\SupportedTypes", ext))


def test_register_lists_media_types_without_becoming_the_default(tmp_path: Path) -> None:
    with scratch_layout(tmp_path) as layout:
        exe = tmp_path / "pixelRef.exe"
        classes = layout.classes_key
        winshell._set(rf"{classes}\.png", None, "Other.Png")
        winshell.register(exe, layout=layout, shortcut=fake_shortcut)
        assert winshell._get(rf"{classes}\{winshell.MEDIA_PROG_ID}\shell\open\command") == f'"{exe}" "%1"'
        assert winshell._get(rf"{classes}\{winshell.MEDIA_PROG_ID}\DefaultIcon") == f'"{exe}",0'
        for ext in winshell.MEDIA_EXTS:
            assert media_listed(layout, ext), ext
            if ext != ".png":
                assert not winshell._has_value(rf"{classes}\{ext}", ""), ext  # no default value written
        assert winshell._get(rf"{classes}\.png") == "Other.Png"


def test_unregister_removes_only_our_media_entries(tmp_path: Path) -> None:
    with scratch_layout(tmp_path) as layout:
        classes = layout.classes_key
        winshell._set(rf"{classes}\.png", None, "Other.Png")           # another app's default
        winshell._set(progids(layout, ".mov"), "Other.Mov", "")        # another app's "Open with" entry
        winshell._set(rf"{classes}\.exr\ShellEx", None, "{handler}")   # another app's subkey
        winshell.register(tmp_path / "pixelRef.exe", layout=layout, shortcut=fake_shortcut)
        winshell._set(rf"{classes}\.obj", None, winshell.MEDIA_PROG_ID)  # the user's own choice: never deleted
        winshell.unregister(layout)
        for ext in winshell.MEDIA_EXTS:
            assert not winshell._has_value(progids(layout, ext), winshell.MEDIA_PROG_ID), ext
            assert key_exists(rf"{classes}\{ext}") == (ext in (".png", ".mov", ".exr", ".obj")), ext
        assert winshell._get(rf"{classes}\.png") == "Other.Png" and not key_exists(progids(layout, ".png"))
        assert winshell._has_value(progids(layout, ".mov"), "Other.Mov")
        assert winshell._get(rf"{classes}\.exr\ShellEx") == "{handler}"
        assert winshell._get(rf"{classes}\.obj") == winshell.MEDIA_PROG_ID
        assert not key_exists(rf"{classes}\{winshell.MEDIA_PROG_ID}")
        assert not key_exists(rf"{classes}\Applications\pixelRef.exe")


def test_refresh_adds_missing_media_types_and_leaves_shortcuts(tmp_path: Path) -> None:
    with scratch_layout(tmp_path) as layout:
        exe = tmp_path / "pixelRef.exe"
        with mock.patch.object(winshell, "_register_media"):  # set up by a version without them
            winshell.register(exe, desktop=True, layout=layout, shortcut=fake_shortcut)
        assert not any(media_listed(layout, ext) for ext in winshell.MEDIA_EXTS)
        (layout.desktop_dir / "pixelRef.lnk").unlink()  # the user deleted it: it stays deleted

        def no_shortcuts(_lnk: Path, _target: Path) -> None:
            raise AssertionError("shortcuts must be left alone")

        assert winshell.refresh_if_moved(exe, layout, shortcut=no_shortcuts)
        assert all(media_listed(layout, ext) for ext in winshell.MEDIA_EXTS)
        assert not (layout.desktop_dir / "pixelRef.lnk").exists() and winshell.status(layout, exe).desktop
        assert not winshell.refresh_if_moved(exe, layout, shortcut=no_shortcuts)  # nothing more to do
        winshell._delete_value(progids(layout, ".exr"), winshell.MEDIA_PROG_ID)  # a type a later version adds
        assert winshell.refresh_if_moved(exe, layout, shortcut=no_shortcuts) and media_listed(layout, ".exr")


def test_refresh_leaves_media_types_of_other_registrations_alone(tmp_path: Path) -> None:
    with scratch_layout(tmp_path) as layout:
        other = tmp_path / "other" / "pixelRef.exe"
        mine = tmp_path / "mine" / "pixelRef.exe"
        assert not winshell.refresh_if_moved(mine, layout, shortcut=fake_shortcut)  # nothing registered
        other.parent.mkdir()
        other.write_bytes(b"")
        with mock.patch.object(winshell, "_register_media"):
            winshell.register(other, layout=layout, shortcut=fake_shortcut)
        assert not winshell.refresh_if_moved(mine, layout, shortcut=fake_shortcut)
        assert not any(media_listed(layout, ext) for ext in winshell.MEDIA_EXTS)
        assert winshell.status(layout, mine).exe == str(other)


def test_refresh_never_raises(tmp_path: Path) -> None:
    with scratch_layout(tmp_path) as layout:
        exe = tmp_path / "pixelRef.exe"
        with mock.patch.object(winshell, "_register_media"):
            winshell.register(exe, layout=layout, shortcut=fake_shortcut)
        with mock.patch.object(winshell, "_set", side_effect=PermissionError("locked")):
            assert not winshell.refresh_if_moved(exe, layout, shortcut=fake_shortcut)


def test_media_types_match_the_plugins() -> None:
    from pixelref.builtins.exr import FLOAT_EXTS
    from pixelref.builtins.image import SUPPORTED_IMAGE_EXTS
    from pixelref.builtins.markdown.ui import MD_EXTS
    from pixelref.builtins.model3d import SUPPORTED_MODEL_EXTS
    from pixelref.builtins.movie import SUPPORTED_MOVIE_EXTS

    assert len(winshell.MEDIA_EXTS) == len(set(winshell.MEDIA_EXTS))
    assert set(winshell.MEDIA_EXTS) == (set(SUPPORTED_IMAGE_EXTS) | set(FLOAT_EXTS) | set(SUPPORTED_MOVIE_EXTS)
                                        | set(SUPPORTED_MODEL_EXTS) | set(MD_EXTS))


def test_media_types_match_the_installer() -> None:
    root = Path(__file__).resolve().parents[1]
    entries = []
    for line in (root / "packaging" / "installer" / "pixelref.iss").read_text(encoding="utf-8").splitlines():
        if line.startswith("Root: HKCU;"):
            fields = dict(re.findall(r'(\w+): ("(?:[^"]|"")*"|[^;]+)', line))
            entries.append({k: v.strip().removeprefix('"').removesuffix('"') for k, v in fields.items()})
    classes = "Software\\Classes\\"
    exts = sorted(winshell.MEDIA_EXTS)

    listed = [e for e in entries if e.get("ValueName") == winshell.MEDIA_PROG_ID]
    assert sorted(e["Subkey"] for e in listed) == [rf"{classes}{ext}\OpenWithProgids" for ext in exts]
    assert all(e["Flags"] == "uninsdeletevalue uninsdeletekeyifempty" for e in listed)

    supported = [e["ValueName"] for e in entries if e["Subkey"].endswith(r"Applications\pixelRef.exe\SupportedTypes")]
    assert sorted(supported) == sorted([winshell.EXTENSION, *exts])

    # The types' own keys: no value is written, and they come before their OpenWithProgids, because
    # uninstalling runs the entries backwards and the key is only empty once that one is gone.
    subkeys = [e["Subkey"] for e in entries]
    for ext in exts:
        own = [e for e in entries if e["Subkey"] == classes + ext]
        assert len(own) == 1, ext
        assert own[0]["ValueType"] == "none" and own[0]["Flags"] == "uninsdeletekeyifempty", ext
        assert "ValueName" not in own[0] and "ValueData" not in own[0], ext
        assert subkeys.index(classes + ext) < subkeys.index(rf"{classes}{ext}\OpenWithProgids"), ext

    # The ProgID itself: the same values register() writes.
    written: dict[tuple[str, str], str] = {}
    with mock.patch.object(winshell, "_set", lambda key, name, value: written.update({(key, name or ""): value})):
        winshell._write_prog_id("Software\\Classes", winshell.MEDIA_PROG_ID, winshell.MEDIA_PROG_ID_NAME,
                                Path("APP/pixelRef.exe"))
    exe = str(Path("APP/pixelRef.exe"))
    installed = {(e["Subkey"], e["ValueName"]): e["ValueData"].replace('""', '"').replace(r"{app}\pixelRef.exe", exe)
                 for e in entries if e["Subkey"].startswith(classes + winshell.MEDIA_PROG_ID)}
    assert installed == written
    root_entry = next(e for e in entries if e["Subkey"] == classes + winshell.MEDIA_PROG_ID)
    assert root_entry["Flags"] == "uninsdeletekey"


def test_not_registered_when_running_from_source() -> None:
    assert winshell.current_exe() is None  # the tests run from source


# ---- Single instance -------------------------------------------------------------------------------

def test_message_round_trip() -> None:
    assert single_instance.decode(single_instance.encode(["a.pxref", "b c.pxref"])) == ["a.pxref", "b c.pxref"]
    assert single_instance.decode(b"not json") == []
    assert single_instance.decode(b'{"open": [1, "x.pxref"]}') == ["x.pxref"]


def test_new_instance_requests() -> None:
    with mock.patch.dict(os.environ):
        os.environ.pop(single_instance.CHILD_ENV, None)
        assert not single_instance.wants_new_instance(["pixelref", "a.pxref"])
        assert single_instance.wants_new_instance(["pixelref", "--new-instance", "a.pxref"])
        os.environ[single_instance.CHILD_ENV] = "1"
        assert single_instance.wants_new_instance(["pixelref", "a.pxref"])


def test_child_env_matches_file_workspace() -> None:
    from pixelref.builtins.file.workspace import CHILD_ENV

    assert single_instance.CHILD_ENV == CHILD_ENV


def test_forward_without_a_listener_returns_false() -> None:
    assert not single_instance.forward(["x.pxref"], name=f"pixelRef-test-{uuid.uuid4().hex[:8]}", timeout=0.2)


def test_forward_reaches_listener(tmp_path: Path) -> None:
    import threading

    from PySide6.QtCore import QCoreApplication, QDeadlineTimer
    from PySide6.QtWidgets import QApplication

    QApplication.instance() or QApplication([])

    name = f"pixelRef-test-{uuid.uuid4().hex[:8]}"
    received: list[list[str]] = []
    listener = single_instance.Listener(received.append, name=name)
    assert listener.start()
    board = tmp_path / "board.pxref"
    board.write_text("{}", encoding="utf-8")
    result: list[bool] = []
    sender = threading.Thread(target=lambda: result.append(single_instance.forward([str(board)], name=name)))
    sender.start()
    deadline = QDeadlineTimer(5000)
    while not received and not deadline.hasExpired():
        QCoreApplication.processEvents()
    sender.join(5)
    listener.close()
    assert result == [True]
    assert received == [[os.path.abspath(board)]]


def test_cli_is_routed_from_the_entry_point() -> None:
    """``pixelref-cli shell …`` is what the installer runs: it must reach winshell.cli."""
    import subprocess

    root = Path(__file__).resolve().parents[1]
    result = subprocess.run([sys.executable, "-m", "pixelref", "shell", "--help"], capture_output=True, text=True,
                            cwd=root, timeout=60)
    assert result.returncode == 0 and "register" in result.stdout, result.stdout + result.stderr
    if sys.platform == "win32":  # from source there is no pixelRef.exe: refused, nothing written
        result = subprocess.run([sys.executable, "-m", "pixelref", "shell", "register"], capture_output=True,
                                text=True, cwd=root, timeout=60)
        assert result.returncode == 2 and "pixelRef.exe" in result.stderr


def test_winshell_and_installer_avoid_powershell_and_hidden_exec() -> None:
    """Antivirus heuristic guard: no hidden powershell / ExecutionPolicy Bypass / runhidden shortcuts."""
    root = Path(__file__).resolve().parents[1]
    ws_src = (root / "pixelref" / "core" / "winshell.py").read_text(encoding="utf-8")
    for forbidden in ("powershell", "ExecutionPolicy", "WScript.Shell", "import subprocess"):
        assert forbidden.lower() not in ws_src.lower(), forbidden

    # Verify COM CLSID_ShellLink GUID layout (little-endian Data1/Data2/Data3 + big-endian Data4)
    g = winshell._guid("00021401-0000-0000-C000-000000000046")
    assert g.Data1 == 0x00021401 and g.Data2 == 0 and g.Data3 == 0
    assert list(g.Data4) == [0xC0, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x46]
    assert bytes(g) == bytes.fromhex("0114020000000000c000000000000046")

    iss_src = (root / "packaging" / "installer" / "pixelref.iss").read_text(encoding="utf-8")
    assert "runhidden" not in iss_src.lower()
    assert "[UninstallRun]" not in iss_src
    for required in ("[Icons]", "[Registry]", r"Software\pixelRef\ShellIntegration", "pixelRef.Scene", "SolidCompression=no"):
        assert required in iss_src, required


def test_make_shortcut_creates_real_lnk(tmp_path: Path) -> None:
    if sys.platform != "win32":
        skip("Windows COM shortcut")
    exe = tmp_path / "app" / "pixelRef.exe"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"")
    lnk = tmp_path / "links" / "pixelRef.lnk"
    winshell.make_shortcut(lnk, exe)
    assert lnk.is_file() and lnk.read_bytes().startswith(b"\x4c\x00\x00\x00")
