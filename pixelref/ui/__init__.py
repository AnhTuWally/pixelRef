"""The pixelRef desktop application (PySide6).

``python -m pixelref`` (or ``python -m pixelref.ui``) starts it; pass a
``.pxref`` file to open it, or images, movies and other files to put on a board.
See ``pixelref.ui.app.App`` for the kernel UI and ``pixelref/builtins`` for the
plugins that provide every feature.
"""

from __future__ import annotations

import contextlib
import gc
import logging
import os
import shutil
import sys
import threading
from collections import deque
from pathlib import Path
from typing import Any, Callable, Iterator

from .. import __version__ as APP_VERSION
from .. import tempdirs
from ..core import paths
from ..core.scene_file import SCENE_EXTS

MODAL_POLL_MS = 200  # how often files waiting for a dialog to close look again


@contextlib.contextmanager
def _quiet_start() -> Iterator[None]:
    """No garbage collection while the app is built, and none of what was built afterwards.

    Starting makes a few hundred thousand objects that stay for the whole run (modules, plugins, actions,
    widgets). Collecting while they are made finds next to nothing, and later every full collection would
    walk all of them again: a pause in the middle of a pan. ``gc.freeze`` leaves them out of that. Boards
    are opened after this, so what they use is collected as usual.
    """
    was_enabled = gc.isenabled()
    gc.disable()
    try:
        yield
        gc.freeze()
    finally:
        from . import collector

        if was_enabled and not collector.installed():  # (else it collects, on the main thread)
            gc.enable()


def _skip_feature_scan() -> None:
    """Keep PySide from reading the source of every module imported after it (~90 ms of a start).

    Its import hook looks for the word "PySide6" in each module's source, to decide whether the module may
    use ``from __feature__ import …`` (snake_case methods). Without sources, as in the standalone pixelRef,
    it takes every module as one that may; answer that here too. pixelRef doesn't use those features.
    """
    try:
        from shibokensupport import feature
    except ImportError:  # moved in another PySide version: starting just takes a little longer
        return
    if hasattr(feature, "_mod_uses_pyside"):
        feature._mod_uses_pyside = lambda _module: True


def create_app(argv: list[str] | None = None, persist_layout: bool = True, plugin_paths: tuple = (),
               load_user_files: bool = True, trusted_plugin_paths: tuple = (),
               settings: Any = None, interactive: bool = True):  # noqa: ANN201
    """Create the session and the App (without entering the Qt event loop). ``settings``: where
    preferences are read and written (default: the user's own). ``interactive=False``: for a command
    that shows no window (see ``App.interactive``)."""
    from PySide6.QtWidgets import QApplication

    _skip_feature_scan()
    from ..core.session import Session
    from .app import App
    from .icons import app_icon
    from .settings import QtSettings

    if QApplication.instance() is None:
        # Online videos play in Qt WebEngine, loaded only when one is first played: it needs
        # OpenGL contexts shared from before the application exists.
        from PySide6.QtCore import QCoreApplication, Qt

        QCoreApplication.setAttribute(Qt.AA_ShareOpenGLContexts)
    qapp = QApplication.instance() or QApplication(list(argv or sys.argv))
    qapp.setApplicationName("pixelRef")
    qapp.setApplicationVersion(APP_VERSION)
    qapp.setOrganizationName("pixelRef")
    if sys.platform == "linux":
        qapp.setDesktopFileName("pixelref")  # packaging/linux/pixelref.desktop: Wayland finds the icon through it
    qapp.setWindowIcon(app_icon())
    session = Session(settings=settings if settings is not None else QtSettings(), plugin_paths=tuple(Path(p) for p in plugin_paths),
                      trusted_plugin_paths=tuple(Path(p) for p in trusted_plugin_paths),
                      user_plugin_dir=_user_plugin_dir())
    _move_legacy_plugins(session)
    data_dir = _data_dir()
    if data_dir is not None:  # violations the plugin activity monitor notices are kept here too
        session.plugins.monitor.log_path = data_dir / "plugin-activity.jsonl"
    session.start()
    return App(session, persist_layout=persist_layout, load_user_files=load_user_files, interactive=interactive)


def _data_dir() -> Path | None:
    from PySide6.QtCore import QStandardPaths

    if (portable := paths.portable()) is not None:
        return portable.local_data
    base = QStandardPaths.writableLocation(QStandardPaths.AppDataLocation)
    return Path(base) if base else None


def _user_plugin_dir() -> Path | None:
    """The user plugin folder: ``Documents/pixelRef/plugins``, beside ``boards`` (the portable data
    folder's ``data/plugins`` in portable mode)."""
    if (portable := paths.portable()) is not None:
        return portable.local_data / "plugins"
    from PySide6.QtCore import QStandardPaths

    base = QStandardPaths.writableLocation(QStandardPaths.DocumentsLocation) or str(Path.home() / "Documents")
    return Path(base) / "pixelRef" / "plugins"


def _legacy_user_plugin_dir() -> Path | None:
    """Where user plugins lived before they moved to Documents (Qt's AppDataLocation + ``/plugins``)."""
    if paths.portable() is not None:
        return None
    from PySide6.QtCore import QStandardPaths

    base = QStandardPaths.writableLocation(QStandardPaths.AppDataLocation)
    return Path(base) / "plugins" if base else None


def _move_legacy_plugins(session: Any) -> None:
    """Move plugins from the old AppData folder to the new one, once, keeping their approvals."""
    old, new = _legacy_user_plugin_dir(), session.plugins.user_dir
    if old is None or new is None or new.exists() or not old.is_dir():
        return
    try:
        if not any(old.iterdir()):
            return
        new.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(old), str(new))  # a rename when both are on the same drive
    except OSError:
        return  # left where it was; the user can still add it in Window → Plugins… → Sources
    move_plugin_grants(session.plugins.trust, old, new)


def move_plugin_grants(trust: Any, old: Path, new: Path) -> None:
    """Point approvals of plugins under ``old`` at the same folders under ``new``. Safe: an approval
    still holds only while the plugin's files match the digest recorded when it was approved."""
    grants = trust.grants()
    changed = False
    for grant in grants.values():
        try:
            rel = Path(grant.path).relative_to(old)
        except ValueError:
            continue
        grant.path = str(new / rel)
        changed = True
    if changed:
        trust._save_grants(grants)


def _sweep_temp_folders() -> None:
    """Delete the icon folders that pixelRefs which were killed or crashed left in the temp folder."""
    _removed, problems = tempdirs.sweep((tempdirs.UI,))
    for problem in problems:
        logging.getLogger(__name__).warning("An old temporary folder could not be deleted: %s", problem)


def run(argv: list[str] | None = None) -> int:
    from PySide6.QtWidgets import QApplication

    from . import single_instance

    argv = list(sys.argv if argv is None else argv)
    if _forward_to_running(argv):
        return 0
    if sys.platform == "win32" and not getattr(sys, "frozen", False):
        # From source: give the process its own taskbar identity so Windows shows the pixelRef logo
        # instead of python.exe's icon. The standalone pixelRef.exe has its own icon and is left to
        # Windows' default identity (its exe path), which is what Start menu and pinned taskbar
        # shortcuts to it carry too, so the running window groups with them.
        try:
            import ctypes

            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("pixelRef.pixelRef")
        except (AttributeError, OSError):
            pass
    plugin_paths = []
    trusted_paths = []
    file_args: list[str] = []
    args = iter(argv[1:])
    for arg in args:
        if arg == "--plugin-path":  # plugins there still need approving in Window → Plugins…
            plugin_paths.append(next(args, ""))
        elif arg == "--trust-plugin-path":  # trusted for this run (plugin development)
            trusted_paths.append(next(args, ""))
        elif arg == single_instance.NEW_INSTANCE_FLAG:
            continue
        elif arg and (Path(arg).suffix or Path(arg).is_dir()):  # checked once the plugins are loaded
            file_args.append(arg)
    with _quiet_start():
        app = create_app(argv, plugin_paths=tuple(p for p in plugin_paths if p),
                         trusted_plugin_paths=tuple(p for p in trusted_paths if p))
    restored = False
    recovery = app.session.services.get("recovery")
    if recovery is not None:
        # Session Resume (if turned on) reopens the last workspace; offer() is the separate
        # crash-recovery safety net, which still applies either way (and asks only once).
        restored = recovery.resume()
        restored = recovery.offer() or restored
    if not _open_at_start(app, file_args, restored) and not restored:
        # The very first launch opens the Getting Started guide (once, ever); Help → Getting Started reopens it.
        onboarding = app.session.services.get("onboarding")
        if onboarding is not None:
            onboarding.show_first_run()
    if not single_instance.wants_new_instance(argv):
        _listen_for_files(app)
    threading.Thread(target=_sweep_temp_folders, name="temp-sweep", daemon=True).start()
    return QApplication.instance().exec()


def _open_at_start(app: Any, args: list[str], restored: bool) -> bool:
    """Open the files of the command line: the first board, then everything else onto a board.
    ``restored``: the last session is open. False when there was nothing to open."""
    boards, files = _sort_files(app, args)
    board = boards[0] if boards and boards[0].exists() else None
    opened: Any = True
    if board is not None:
        if restored:
            # The file that was double-clicked still opens, beside the restored workspace.
            opened = app.run_command("file.open_path", str(board))
        else:  # through File's open path so it lands in Recent and gets framed
            opened = app.run_command("file.open_path", str(board), False)
    if files and not opened:
        _say_left_out(app, board)
    elif files:
        new_window = restored and board is None and app.session.services.require("file_imports").in_new_window
        _add_files(app, files, new_window=new_window, after_board=restored or board is not None)
    return board is not None or bool(files)


def _sort_files(app: Any, args: list[str]) -> tuple[list[Path], list[str]]:
    """(boards, absolute paths of what goes onto a board: files, folders and sequence patterns)."""
    boards = [Path(a) for a in args if _openable(app, Path(a)) and not Path(a).is_dir()]
    others = [os.path.abspath(a) for a in args if Path(a) not in boards]
    imports = app.session.services.require("file_imports")
    files = [p for p in others if imports.accepts(p)]
    taken = set(files)
    refused = [Path(p).name for p in others if p not in taken]
    if refused:
        app.set_status(f"pixelRef can't open {', '.join(refused[:3])}")
    return boards, files


def _say_left_out(app: Any, board: Path) -> None:
    """The board was cancelled or failed: the files named with it don't belong on the one still open."""
    app.set_status(f"{board.name} wasn't opened, so the other files weren't added")


class _HandOvers:
    """Files waiting to be opened, one step at a time and in order.

    A hand-over can arrive while a dialog is up (the event loop runs in there): "save changes?" before
    another board opens, say. Opening anything then would change the board the question is about, so
    everything waits until no dialog is open and the step before it is done."""

    def __init__(self, app: Any) -> None:
        self.app = app
        self.steps: deque[Callable[[], None]] = deque()
        self.busy = False
        self.scheduled = False

    def add(self, step: Callable[[], None]) -> None:
        """Do ``step`` after what is waiting already (now, if nothing is)."""
        self.steps.append(step)
        if not self.scheduled:
            self._next()

    def add_next(self, step: Callable[[], None]) -> None:
        """Do ``step`` before anything else that waits, once the event loop has come round."""
        self.steps.appendleft(step)
        self._schedule(0)

    def _schedule(self, ms: int) -> None:
        if self.scheduled:
            return
        from PySide6.QtCore import QTimer

        self.scheduled = True
        QTimer.singleShot(ms, self._wake)

    def _wake(self) -> None:
        self.scheduled = False
        self._next()

    def _next(self) -> None:
        from PySide6.QtWidgets import QApplication

        if self.app.closed:
            self.steps.clear()
        if self.busy or not self.steps:
            return  # the running step looks at the queue when it is done
        if QApplication.activeModalWidget() is not None:
            self._schedule(MODAL_POLL_MS)
            return
        self.busy = True
        try:
            self.steps.popleft()()
        finally:
            self.busy = False
            if self.steps:
                self._schedule(0)


def _hand_overs(app: Any) -> _HandOvers:
    queue = getattr(app, "hand_overs", None)
    if queue is None:
        queue = app.hand_overs = _HandOvers(app)
    return queue


def _add_files(app: Any, files: list[str], new_window: bool, after_board: bool = False) -> None:
    """Put files on the open board, or on an untitled one in a new window. ``after_board``: a board
    was just opened; wait until its view is in place, since the files go to the view's centre."""
    from ..builtins.file.panel import spawn_window
    from ..builtins.file.workspace import is_child_window

    if new_window and not is_child_window():
        files = app.session.services.require("file_imports").for_new_window(files)
        if not files:
            return  # more frames of a sequence that has its window already
        try:
            spawn_window(*files)
            return
        except OSError as exc:
            print(f"pixelRef: {exc}", file=sys.stderr)
    if not after_board:
        app.run_command("file.add_files", files)
        return
    _hand_overs(app).add_next(lambda: app.run_command("file.add_files", files))


def _openable(app: Any, path: Path) -> bool:
    foreign = {e for o in app.session.extensions.contributions("file.openers") for e in o.extensions}
    return path.suffix.lower() in SCENE_EXTS or path.suffix.lower() in foreign


def _forward_to_running(argv: list[str]) -> bool:
    """Hand files from the command line to a pixelRef that's already running. True when it took them."""
    from . import single_instance

    if single_instance.wants_new_instance(argv) or any(a.startswith("--") for a in argv[1:]):
        return False
    return single_instance.forward([a for a in argv[1:] if _worth_forwarding(a)])


def _worth_forwarding(arg: str) -> bool:
    """A file, a folder or a sequence pattern (shot.####.exr). What it holds is for the running
    pixelRef to judge: no plugins are loaded here."""
    path = Path(arg)
    if not arg or path.is_dir():
        return bool(arg)
    if not path.suffix:
        return False
    if path.is_file():
        return True
    from ..builtins.sequence.seqscan import is_pattern

    return is_pattern(arg) and path.parent.is_dir()


def _listen_for_files(app: Any) -> None:
    """Become the pixelRef that later launches hand their files to (see single_instance)."""
    from . import single_instance

    listener = single_instance.Listener(lambda paths: open_forwarded(app, paths))
    if listener.start():
        app.single_instance = listener  # kept alive with the app


def open_forwarded(app: Any, paths: list[str]) -> None:
    """Files another launch handed over (a .pxRef double-clicked in Explorer while pixelRef runs).
    The first board follows File → Open on Double-Click (this window, or a new one); any others open
    in new windows. Everything else goes together, onto the open board or one in a new window. The
    window comes to the front either way, and an open dialog is answered first (see _HandOvers)."""
    _bring_to_front(app)
    _hand_overs(app).add(lambda: _open_forwarded(app, paths))


def _open_forwarded(app: Any, paths: list[str]) -> None:
    from ..builtins.file.panel import spawn_window

    boards, files = _sort_files(app, paths)
    boards = [p for p in boards if p.is_file()]
    opened: Any = True  # whether the board meant for this window is in it
    new_window = app.session.services.require("file_imports").in_new_window
    for index, path in enumerate(boards):
        if index == 0 and not new_window:
            opened = app.run_command("file.open_path", str(path))
            continue
        if app.session.services.require("files").windows.show_if_open(str(path)):
            continue  # it has a window already
        try:
            spawn_window(str(path))
        except OSError as exc:
            if index == 0:
                opened = app.run_command("file.open_path", str(path))
            print(f"pixelRef: {exc}", file=sys.stderr)
    if files and not opened:
        _say_left_out(app, boards[0])
    elif files:
        _add_files(app, files, new_window=new_window, after_board=bool(boards))


def _bring_to_front(app: Any) -> None:
    from PySide6.QtCore import Qt

    window = app.main_window()
    if window is None:
        return
    if window.windowState() & Qt.WindowMinimized:
        window.setWindowState(window.windowState() & ~Qt.WindowMinimized)
    window.show()
    window.raise_()
    window.activateWindow()


def main() -> None:
    raise SystemExit(run())
