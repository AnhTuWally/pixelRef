"""The standalone Linux app: how an AppImage names itself, and what the programs it opens inherit."""

from __future__ import annotations

import os
import sys
from contextlib import contextmanager
from pathlib import Path

from harness import tmp_dir
from pixelref.core import paths
from pixelref.ui.single_instance import server_name


@contextmanager
def frozen(executable: Path, **env: str):
    """As if this were the standalone program at ``executable``, with exactly these of its variables."""
    names = ("APPIMAGE", "APPDIR", "LD_LIBRARY_PATH", "LD_LIBRARY_PATH_ORIG", "QT_PLUGIN_PATH", "QML2_IMPORT_PATH")
    saved, real, system = {n: os.environ.pop(n, None) for n in names}, sys.executable, sys.platform
    os.environ.update(env)
    sys.executable, sys.frozen, sys._MEIPASS, sys.platform = str(executable), True, str(executable.parent / "_internal"), "linux"
    try:
        yield
    finally:
        sys.executable, sys.platform = real, system
        del sys.frozen, sys._MEIPASS
        for name, value in saved.items():
            os.environ.pop(name, None)
            if value is not None:
                os.environ[name] = value


def mounted(name: str) -> tuple[Path, Path]:
    root = tmp_dir() / name
    exe = root / "usr" / "lib" / "pixelRef" / "pixelRef"
    exe.parent.mkdir(parents=True)
    exe.touch()
    return root, exe


def test_an_appimage_is_the_same_copy_at_every_start():
    image = tmp_dir() / "pixelRef.AppImage"
    names, other = set(), tmp_dir() / "older.AppImage"
    for mount in ("first", "second"):
        root, exe = mounted(mount)
        with frozen(exe, APPIMAGE=str(image), APPDIR=str(root)):
            assert paths.launch_executable() == image
            names.add(server_name())
    assert len(names) == 1, "a second start must find the window of the first"
    with frozen(exe, APPIMAGE=str(other), APPDIR=str(root)):
        assert server_name() not in names


def test_an_unpacked_copy_started_from_another_appimage_is_itself():
    root, _ = mounted("terminal")
    _, exe = mounted("unpacked")
    with frozen(exe, APPIMAGE="/apps/Terminal.AppImage", APPDIR=str(root)):
        assert paths.launch_executable() == exe
    assert paths.launch_executable() == Path(sys.executable)  # from source


def test_ai_apps_are_given_a_command_that_stays_valid():
    from pixelref.builtins.mcp import server_command

    root, exe = mounted("mount")
    with frozen(exe, APPIMAGE="/apps/pixelRef.AppImage", APPDIR=str(root)):
        assert server_command() == [str(Path("/apps/pixelRef.AppImage")), "mcp"]
    with frozen(exe):
        assert server_command()[0].startswith(str(exe.with_name("pixelref-cli")))


def test_programs_pixelref_opens_do_not_get_its_libraries():
    _, exe = mounted("app")
    inside = str(exe.parent / "_internal")
    with frozen(exe, LD_LIBRARY_PATH=inside, QT_PLUGIN_PATH=inside + "/plugins", QML2_IMPORT_PATH="/usr/lib/qml"):
        paths.release_child_environment()
        assert "LD_LIBRARY_PATH" not in os.environ and "QT_PLUGIN_PATH" not in os.environ
        assert os.environ["QML2_IMPORT_PATH"] == "/usr/lib/qml"  # not ours
    with frozen(exe, LD_LIBRARY_PATH=inside + ":/opt/studio", LD_LIBRARY_PATH_ORIG="/opt/studio"):
        paths.release_child_environment()
        assert os.environ["LD_LIBRARY_PATH"] == "/opt/studio" and "LD_LIBRARY_PATH_ORIG" not in os.environ
