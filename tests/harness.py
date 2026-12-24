"""Shared test setup: a headless pixelRef App and small helpers.

Importing this module configures Qt for tests (offscreen platform, test-mode
standard paths, INI settings in a temporary folder) before anything else
touches Qt.
"""

from __future__ import annotations

import atexit
import contextlib
import gc
import json
import os
import sqlite3
import sys
import tempfile
import unittest
import weakref
from pathlib import Path
from typing import Any

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if os.name == "nt":  # the offscreen platform finds no fonts there by itself: every letter is a wide box
    os.environ.setdefault("QT_QPA_FONTDIR", os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts"))
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from pixelref import tempdirs  # noqa: E402


def _remove_tmp() -> None:
    """At exit, however the tests ended (short of being killed): delete this run's folder. Windows deletes no
    file that is open and no process's current folder, so those are let go first. What stays is reported."""
    os.chdir(_START_FOLDER)
    for connection in list(_CONNECTIONS):  # of what a failed or stopped test didn't close
        with contextlib.suppress(sqlite3.Error):
            connection.close()
    with contextlib.suppress(NameError, RuntimeError):  # not made yet, or gone already (see below)
        SETTINGS.sync()
    gc.collect()
    for problem in _TMP.remove():
        print(f"WARNING: a temporary test folder could not be deleted: {problem}", file=sys.stderr, flush=True)
    if _TMP.kept:
        print(f"Kept ({tempdirs.KEEP_VARIABLE}): {TMP}", file=sys.stderr, flush=True)


def _sweep_tmp() -> None:
    removed, problems = tempdirs.sweep()
    if removed:
        print(f"Deleted {len(removed)} old temporary folder(s) of test runs that were stopped", file=sys.stderr)
    for problem in problems:
        print(f"WARNING: an old temporary folder could not be deleted: {problem}", file=sys.stderr)


_START_FOLDER = os.getcwd()
_CONNECTIONS: weakref.WeakSet[sqlite3.Connection] = weakref.WeakSet()
_sweep_tmp()
_TMP = tempdirs.TempFolder(tempdirs.TESTS)
TMP = _TMP.path
# Registered before Qt is imported, so it runs after Qt's own exit code, which writes SETTINGS to their file
# (and would make the folder again). A tool that imported Qt first gets the other order: hence the sync().
atexit.register(_remove_tmp)

from PySide6.QtCore import QAbstractAnimation, QEvent, QObject, QPoint, QPointF, QSettings, QStandardPaths, Qt  # noqa: E402
from PySide6.QtGui import QColor, QImage, QMouseEvent, QWheelEvent  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

if os.name == "nt":  # GitHub's temp path is a shortened one (C:\Users\RUNNER~1\...), and the app shows full ones
    TMP = TMP.resolve()
# Never the real Agent Board address, which a pixelRef the developer has open may be listening on (and
# which tests run from its Agent panel inherit). Set here so that no test file can forget it.
os.environ["PIXELREF_AGENT_SOCKET"] = str(TMP / "agent.sock")
# Nor the developer's own agent boards, transcripts and studio colour setup.
os.environ["PIXELREF_AGENT_BOARDS_DIR"] = str(TMP / "agent-boards")
os.environ["CLAUDE_CONFIG_DIR"] = str(TMP / "claude")
os.environ["ANTIGRAVITY_CONFIG_DIR"] = str(TMP / "antigravity")
for _var in ("PIXELREF_AGENT_PROJECT", "PIXELREF_AGENT_SESSION", "OCIO", "PIXELREF_COLOR_PRESETS"):
    os.environ.pop(_var, None)
# The app shares some folders in the system's temp folder between its windows (agent snapshots, sockets):
# tests, and the programs they start, get their own. (Not on macOS: its temp paths are already nearly as
# long as a socket's may be.)
if sys.platform != "darwin":
    tempfile.tempdir = str(TMP)
    for _var in ("TEMP", "TMP", "TMPDIR"):
        os.environ[_var] = str(TMP)
# Qt's test-mode folders (recovery snapshots, app data) live under $HOME/.qttest on Linux and macOS:
# give each test process its own home, so test runs side by side (run_tests.py -j) never see each
# other's files and none are left in the user's real home. Fonts and other caches keep their real
# folders. (Windows: see _own_standard_paths.)
if os.name == "posix" and not os.environ.get("PIXELREF_TEST_REAL_HOME"):
    _REAL_HOME = Path.home()
    for _var, _sub in (("XDG_CACHE_HOME", ".cache"), ("XDG_CONFIG_HOME", ".config"), ("XDG_DATA_HOME", ".local/share")):
        os.environ.setdefault(_var, str(_REAL_HOME / _sub))
    (TMP / "home").mkdir(exist_ok=True)
    os.environ["HOME"] = str(TMP / "home")
# Tests never touch the user's real Python package folder (core.packages).
os.environ["PIXELREF_PACKAGES_DIR"] = str(TMP / "python")
os.environ["PIXELREF_DISABLE_UPDATE_CHECK"] = "1"  # no automatic network check in tests
os.environ["PIXELREF_DISABLE_AUTO_SHARE"] = "1"  # opening a board in tests never starts sharing it
QStandardPaths.setTestModeEnabled(True)  # recovery files etc. go to a test location


def _own_standard_paths() -> None:
    """Windows: Qt asks the system for its folders, so $HOME can't move them, and its test-mode ones
    (%LOCALAPPDATA%/qttest) are shared by every test process and never emptied. Put them in TMP."""
    real = QStandardPaths.writableLocation

    def writable(kind: Any) -> str:
        path = real(kind)
        _, found, rest = path.partition("/qttest")
        return f"{TMP.as_posix()}/qttest/{kind.name}{rest}" if found else path

    QStandardPaths.writableLocation = staticmethod(writable)


if os.name == "nt":
    _own_standard_paths()


class _FastConnection(sqlite3.Connection):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        _CONNECTIONS.add(self)

    def execute(self, sql: str, *args: Any) -> sqlite3.Cursor:
        if not _REAL_SYNC and sql.lower().startswith("pragma synchronous="):
            sql = "PRAGMA synchronous=OFF"
        done = super().execute(sql, *args)
        if not _REAL_SYNC and sql.lower().startswith("pragma journal_mode="):  # and those that keep the default
            super().execute("PRAGMA synchronous=OFF")
        return done


# The app makes the disk confirm its important writes, so that a power cut can't lose them. No test can cut
# the power, and on a hard disk that waiting was most of the suite's time: tests skip it, except inside
# real_disk_sync(), where they check that the app asks for it.
_REAL_SYNC: list[bool] = []
_fsync, _sqlite_connect = os.fsync, sqlite3.connect
os.fsync = lambda fd: _fsync(fd) if _REAL_SYNC else None
sqlite3.connect = lambda *args, **kwargs: _sqlite_connect(*args, **{"factory": _FastConnection, **kwargs})


@contextlib.contextmanager
def real_disk_sync():
    _REAL_SYNC.append(True)
    try:
        yield
    finally:
        _REAL_SYNC.pop()


QSettings.setDefaultFormat(QSettings.IniFormat)
QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, str(TMP / "settings"))
APP = QApplication.instance() or QApplication([])
APP.setApplicationName("pixelRef")
APP.setOrganizationName("pixelRef")
# What every test starts from. Restoring the workspace and the magnet are on for a profile that never chose;
# the tests that are not about them run as if the user had turned them off (the ones that are about them set
# or clear these themselves).
_BASE_SETTINGS = {"plugins/file/workspace_restore": "empty", "plugins/magnet/enabled": False}


class _WriteLater(QObject):
    """Qt writes changed settings to their file on the next round of events, and each write waits for the
    disk (0.1 s on a hard disk). With this filter they are written only when synced, or at exit."""

    def eventFilter(self, _settings: QObject, event: QEvent) -> bool:  # noqa: N802
        return event.type() == QEvent.UpdateRequest


# The settings of every App the harness starts. Tests read and change them through this object too: a
# temporary QSettings() sees the same values, but writes the file when it goes.
SETTINGS = QSettings()
_WRITE_LATER = _WriteLater()
SETTINGS.installEventFilter(_WRITE_LATER)


def reset_settings() -> None:
    SETTINGS.clear()
    for key, value in _BASE_SETTINGS.items():
        SETTINGS.setValue(key, value)


def app_settings() -> Any:
    from pixelref.core import paths
    from pixelref.ui.settings import QtSettings

    if paths.portable() is not None:  # it has a settings file of its own
        return QtSettings()
    settings = QtSettings.__new__(QtSettings)  # making another QSettings would write the file
    settings._qsettings = SETTINGS
    return settings


reset_settings()
# The offscreen platform's clipboard crashes Qt at interpreter exit if it still holds data
# (a PySide/Qt issue, not pixelRef's: the windows platform is fine), so empty it first.
atexit.register(lambda: QApplication.clipboard().clear())


def make_png(name: str, w: int, h: int, color: str = "#c04040") -> Path:
    path = TMP / name
    image = QImage(w, h, QImage.Format_ARGB32)
    image.fill(QColor(color))
    image.save(str(path))
    return path


def make_wheel(folder: Path, name: str, version: str, code: str = "VALUE = 1\n") -> Path:
    """A minimal pure-Python wheel (installs offline with pip)."""
    import base64
    import hashlib
    import zipfile

    module = name.replace("-", "_")
    info = f"{module}-{version}.dist-info"
    files = {
        f"{module}/__init__.py": code,
        f"{info}/METADATA": f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n",
        f"{info}/WHEEL": "Wheel-Version: 1.0\nGenerator: pixelref-tests\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
    }
    record = []
    for path, text in files.items():
        digest = base64.urlsafe_b64encode(hashlib.sha256(text.encode()).digest()).rstrip(b"=").decode()
        record.append(f"{path},sha256={digest},{len(text.encode())}")
    files[f"{info}/RECORD"] = "\n".join(record + [f"{info}/RECORD,,"]) + "\n"
    folder.mkdir(parents=True, exist_ok=True)
    wheel = folder / f"{module}-{version}-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        for path, text in files.items():
            archive.writestr(path, text)
    return wheel


def make_gif(name: str, w: int, h: int, colors: list[tuple[int, int, int]], delay_cs: int = 10) -> Path:
    """An animated GIF with one solid-colour frame per entry of ``colors`` (at most 4).

    Pixels are written as literal LZW codes with a clear code every two codes, so
    the code width stays at 3 bits (a valid, if uncompressed, GIF).
    """
    import struct

    palette = list(dict.fromkeys(colors))[:4]
    palette += [(0, 0, 0)] * (4 - len(palette))
    clear, end = 4, 5

    def lzw(index: int) -> bytes:
        codes = []
        for i in range(w * h):
            if i % 2 == 0:
                codes.append(clear)
            codes.append(index)
        codes.append(end)
        bits, value, out = 0, 0, bytearray()
        for code in codes:
            value |= code << bits
            bits += 3
            while bits >= 8:
                out.append(value & 0xFF)
                value >>= 8
                bits -= 8
        if bits:
            out.append(value & 0xFF)
        blocks = bytearray([2])  # minimum code size
        for start in range(0, len(out), 255):
            chunk = out[start:start + 255]
            blocks += bytes([len(chunk)]) + chunk
        return bytes(blocks + b"\x00")

    data = bytearray(b"GIF89a" + struct.pack("<HHBBB", w, h, 0xF1, 0, 0))
    for r, g, b in palette:
        data += bytes([r, g, b])
    data += b"\x21\xFF\x0BNETSCAPE2.0\x03\x01\x00\x00\x00"  # loop forever
    for color in colors:
        data += b"\x21\xF9\x04\x00" + struct.pack("<H", delay_cs) + b"\x00\x00"
        data += b"\x2C" + struct.pack("<HHHHB", 0, 0, w, h, 0)
        data += lzw(palette.index(color))
    data += b"\x3B"
    path = TMP / name
    path.write_bytes(bytes(data))
    return path


@contextlib.contextmanager
def raises(exc_type: type[BaseException], text: str = ""):
    """``with raises(CommandError, "locked"): ...``: fails unless the block raises ``exc_type`` with
    ``text`` in its message. Like ``pytest.raises``, for tests that must run without pytest
    (run_tests.py, CI)."""
    try:
        yield
    except exc_type as exc:
        assert text in str(exc), f"{text!r} is not in {exc!r}"
        return
    raise AssertionError(f"{exc_type.__name__} was not raised")


def skip(reason: str) -> None:
    """Skip the running test (an optional dependency is missing): reported as SKIP, not as a pass.
    ``unittest.SkipTest`` is what both run_tests.py and pytest understand."""
    raise unittest.SkipTest(reason)


def needs(condition: Any, reason: str):
    """``@needs(pty_proc.available(), "...")``: skip the test unless ``condition`` holds."""
    return lambda test: test if condition else unittest.skip(reason)(test)


@contextlib.contextmanager
def isolated():
    """Around every test (run_tests.py and conftest.py): what it changed in the settings, the environment
    and the current folder, or left for Qt to delete, never reaches the next one."""
    folder, environment = os.getcwd(), dict(os.environ)
    try:
        yield
    finally:
        flush_deleted()  # also what tests closed without the harness
        os.chdir(folder)
        if dict(os.environ) != environment:
            os.environ.clear()
            os.environ.update(environment)
        reset_settings()


def tmp_dir() -> Path:
    return Path(tempfile.mkdtemp(dir=TMP))


def approx(a: float, b: float, tol: float = 0.05) -> bool:
    return abs(a - b) <= tol


def corners_close(a: list, b: list, tol: float = 0.05) -> bool:
    return len(a) == len(b) and all(approx(p[0], q[0], tol) and approx(p[1], q[1], tol) for p, q in zip(a, b))


class Headless:
    """A session without a window, for tests of commands and data: it starts in 0.1 s, the whole app in 0.6.
    Only what doesn't depend on the canvas or a panel (``make()`` has the same methods and the rest)."""

    def __init__(self) -> None:
        from pixelref.core.session import Session

        self.session = Session(make_current=False).start()

    # ---- Scene ----------------------------------------------------------------------------

    @property
    def scene(self) -> Any:
        return self.session.scene

    def run(self, command: str, *args: Any, **kwargs: Any) -> Any:
        return self.session.run(command, *args, **kwargs)

    def service(self, name: str) -> Any:
        return self.session.services.get(name)

    def attrs(self, name: str) -> dict[str, Any]:
        return self.scene.nodes[name].attrs

    def attr(self, name: str, key: str) -> Any:
        return self.scene.nodes[name].attrs.get(key)

    def has(self, name: str) -> bool:
        return self.scene.has(name)

    def parent_of(self, name: str) -> str | None:
        return self.scene.nodes[name].parent

    def type_of(self, name: str) -> str:
        return self.scene.nodes[name].node_type

    def nodes_of(self, node_type: str) -> list[str]:
        return [n.name for n in self.scene.iter_nodes() if n.node_type == node_type]

    def node_types(self) -> list[str]:
        return [n.node_type for n in self.scene.iter_nodes()]

    def create(self, node_type: str, name: str, parent: str | None = None, **attrs: Any) -> str:
        created = self.run("create_node", node_type, name, parent=parent, attrs=attrs)
        self.refresh()
        return created

    def add_image(self, name: str, x: float, y: float, w: int = 200, h: int = 100, **attrs: Any) -> str:
        path = make_png(f"{name}.png", w, h)
        parent = attrs.pop("parent", None)
        return self.create("image", name, parent=parent, path=path.as_posix(), translate=[x, y], **attrs)

    def refresh(self) -> None:
        pass  # nothing is drawn

    # ---- Selection & undo -----------------------------------------------------------------

    def sel(self) -> list[str]:
        return list(self.session.selection.names)

    def select(self, names: list[str]) -> None:
        self.run("select", list(names)) if names else self.run("select", clear=True)

    def undo(self) -> None:
        self.session.run("undo")

    def redo(self) -> None:
        self.session.run("redo")

    def undo_label(self) -> str:
        return self.session.undo.stack.undo_label()

    # ---- Teardown ---------------------------------------------------------------------------

    def close(self) -> None:
        self.session.shutdown()


class Harness(Headless):
    """One running App (its own session) with the default Board workspace showing."""

    def __init__(self, plugin_paths: tuple = (), only: Any = None, fresh_panels: bool = True,
                 trusted: bool = True) -> None:
        """``plugin_paths`` are trusted for the run (like --trust-plugin-path) unless ``trusted=False``."""
        from pixelref.ui import create_app

        if fresh_panels:  # every test starts with the default panel layout
            SETTINGS.remove("panels")
        work = tmp_dir()
        os.chdir(work)
        self.work = work
        paths = {"trusted_plugin_paths" if trusted else "plugin_paths": plugin_paths}
        self.app = create_app([], persist_layout=False, load_user_files=False, settings=app_settings(), **paths)
        self.session = self.app.session
        self.window = self.app.wm.primary_window()
        self.window.resize(1400, 860)
        self.window.show()
        # Offscreen the window is exposed after one round of events; QTest's wait sleeps in steps.
        for _ in range(20):
            APP.processEvents()
            handle = self.window.windowHandle()
            if handle is not None and handle.isExposed():
                break
        else:
            QTest.qWaitForWindowExposed(self.window)
        self.reset_view()

    # ---- Views --------------------------------------------------------------------------

    @property
    def view(self) -> Any:
        return self.app.views["Main"]

    def reset_view(self) -> None:
        self.app.run_command("wm.focus", tile="Main")
        self.view.set_camera([0.0, 0.0], 1.0, 0.0)
        self.view.centerOn(0.0, 0.0)

    def vp(self, x: float, y: float) -> QPoint:
        return self.view.to_viewport(QPointF(x, y)).toPoint()

    # ---- Scene ----------------------------------------------------------------------------

    def trigger(self, action: str) -> Any:
        return self.app.trigger(action)

    def refresh(self) -> None:
        self.app.canvas.refresh(force=True)
        APP.processEvents()
        wait_for_images()

    def item(self, name: str) -> Any:
        return self.app.canvas.item(name)

    def corners(self, name: str) -> list[tuple[float, float]]:
        return [(round(p.x(), 3), round(p.y(), 3)) for p in self.item(name).scene_polygon()]

    # ---- Selection & undo -----------------------------------------------------------------

    def select(self, names: list[str]) -> None:
        super().select(names)
        APP.processEvents()

    def undo(self) -> None:
        self.app.run_command("undo")

    def redo(self) -> None:
        self.app.run_command("redo")

    # ---- Tools ------------------------------------------------------------------------------

    def tool(self) -> str | None:
        return self.app.tools.active_id

    def set_tool(self, tool_id: str) -> None:
        self.app.tools.activate(tool_id)
        APP.processEvents()

    def gizmo(self) -> dict[str, Any]:
        return self.service("gizmo").gizmo(self.view) or {}

    # ---- Panels -------------------------------------------------------------------------------

    @property
    def inspector(self) -> Any:
        return self.service("inspector").panel()

    @property
    def outliner(self) -> Any:
        return self.service("outliner").panel()

    @property
    def palette(self) -> Any:
        return self.service("tool_palette").palette()

    def section(self, key: str) -> Any:
        return self.inspector.section(key)

    def tool_panel(self, tool_id: str) -> Any:
        return self.palette.option_panels.get(tool_id)

    # ---- Input ----------------------------------------------------------------------------------

    def mouse(self, kind: str, pos: QPoint, button: Any = Qt.LeftButton, buttons: Any = None,
              modifiers: Any = Qt.NoModifier) -> None:
        viewport = self.view.viewport()
        event_type = {"press": QEvent.MouseButtonPress, "move": QEvent.MouseMove,
                      "release": QEvent.MouseButtonRelease, "double": QEvent.MouseButtonDblClick}[kind]
        if buttons is None:
            buttons = Qt.NoButton if kind == "release" else button
        if kind == "move":
            button = Qt.NoButton
        event = QMouseEvent(event_type, QPointF(pos), QPointF(viewport.mapToGlobal(pos)), button, buttons, modifiers)
        QApplication.sendEvent(viewport, event)

    def drag(self, start: QPoint, end: QPoint, modifiers: Any = Qt.NoModifier, steps: int = 6,
             release: bool = True) -> None:
        self.mouse("press", start, modifiers=modifiers)
        for i in range(1, steps + 1):
            point = start + (end - start) * (i / steps)
            self.mouse("move", point, buttons=Qt.LeftButton, modifiers=modifiers)
        if release:
            self.mouse("release", end, modifiers=modifiers)

    def click(self, pos: QPoint, modifiers: Any = Qt.NoModifier) -> None:
        self.mouse("press", pos, modifiers=modifiers)
        self.mouse("release", pos, modifiers=modifiers)

    def wheel(self, pos: QPoint, steps: int = 1, modifiers: Any = Qt.NoModifier) -> None:
        viewport = self.view.viewport()
        event = QWheelEvent(
            QPointF(pos),
            QPointF(viewport.mapToGlobal(pos)),
            QPoint(),
            QPoint(0, 120 * steps),
            Qt.NoButton,
            modifiers,
            Qt.NoScrollPhase,
            False,
        )
        QApplication.sendEvent(viewport, event)

    def scribble(self, x0: float, y0: float, length: float = 120, steps: int = 12, amplitude: float = 0.0) -> None:
        import math

        self.mouse("press", self.vp(x0, y0))
        for i in range(1, steps + 1):
            x = x0 + length * i / steps
            y = y0 + amplitude * math.sin(i / steps * math.pi * 2)
            self.mouse("move", self.vp(x, y), buttons=Qt.LeftButton)
        self.mouse("release", self.vp(x0 + length, y0))

    def key(self, key: Any, modifiers: Any = Qt.NoModifier, widget: Any = None) -> None:
        target = widget or self.view
        target.setFocus()
        QTest.keyClick(target, key, modifiers)
        APP.processEvents()

    def drop(self, scene_pos: QPointF, mime: Any) -> list[str]:
        return self.service("ingest").ingest("Drop", mime, scene_pos, self.view)

    def end_coalesced(self) -> None:
        self.app.canvas.end_coalesced()

    def grab(self, clean: bool = False) -> QImage:
        # render_frame, not viewport().grab(): an OpenGL viewport's grab isn't reliable.
        frame = self.view.render_frame(overlays=not clean)
        if wait_for_images():  # images decode in the background: draw again with their pixels
            frame = self.view.render_frame(overlays=not clean)
        return frame

    # ---- Files ------------------------------------------------------------------------------

    def save_to(self, path: Path) -> bool:
        return bool(self.run("file.save_to", str(path)))

    def open(self, path: Path) -> bool:
        ok = bool(self.run("file.open_path", str(path), confirm=False))
        self.refresh()
        self.reset_view()
        return ok

    def saved_json(self, path: Path) -> dict[str, Any]:
        return json.loads(path.read_text(encoding="utf-8"))

    # ---- Teardown ---------------------------------------------------------------------------

    def close(self) -> None:
        if self.app.closed:
            return
        self.session.mark_saved()
        self.app.close(force=True)
        APP.processEvents()
        flush_deleted()


def finish_glide(h: Harness) -> None:
    """Take the camera glide straight to its end (a fixed wait can be too short on a busy machine)."""
    APP.processEvents()
    glide = h.view._animation
    if glide is not None and glide.state() == QAbstractAnimation.Running:
        glide.setCurrentTime(glide.duration())
    APP.processEvents()


def flush_deleted() -> None:
    """Delete what ``deleteLater`` queued. Without a running event loop ``processEvents`` never does:
    every closed App's windows and panels would stay alive, and each later test would pay for
    delivering events to all of them (the suite got slower with every test it ran)."""
    QApplication.sendPostedEvents(None, QEvent.DeferredDelete)


def wait_for_images() -> bool:
    """Deliver the image levels being decoded in the background; True if there were any."""
    from pixelref.builtins.image.source import DECODER

    waited = False
    while DECODER.busy:
        waited = True
        DECODER.wait()
        APP.processEvents()
    return waited


def make(**options: Any) -> Harness:
    return Harness(**options)


def headless() -> Headless:
    return Headless()


def agent_begin(bridge: Any, args: dict[str, Any]) -> dict[str, Any]:
    """Begin an agent conversation and show its agent board (beginning alone leaves the open board)."""
    begun = bridge.handle("session.begin", args)
    bridge.handle("board.open", {"session": args["session_id"]})
    record = bridge.sessions[args["session_id"]]
    node = bridge.session.scene.get_node(record["section"])
    title = str(node.attrs.get("title", "")).removeprefix("● ")
    return {**begun, "board": record["board"], "section": {"id": node.id, "name": node.name, "title": title}}
