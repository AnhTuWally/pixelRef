"""Windows integration (pixelref.core.winshell) and the single-instance hand-over (ui.single_instance).

The registry tests write under a scratch key in HKCU (removed afterwards), never the real
Software\\Classes, and the shortcuts go to temporary folders through a fake shortcut maker."""

from __future__ import annotations

import contextlib
import os
import sys
import uuid
from pathlib import Path
from unittest import mock

from harness import skip

from pixelref.core import winshell
from pixelref.ui import single_instance


@contextlib.contextmanager
def scratch_layout(tmp_path: Path):
    """A winshell Layout under a scratch HKCU key and temporary folders, removed afterwards.
    Skips the test off Windows (the registry). Plain Python, so run_tests.py and pytest both run it."""
    if sys.platform != "win32":
        skip("Windows registry")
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
    assert received == [[str(board.resolve())]]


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
