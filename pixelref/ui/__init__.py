"""The pixelRef desktop application (PySide6).

``python -m pixelref`` (or ``python -m pixelref.ui``) starts it; pass a
``.pxref`` file to open it. See ``pixelref.ui.app.App`` for the kernel UI and
``pixelref/builtins`` for the plugins that provide every feature.
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path
from typing import Any

from .. import __version__ as APP_VERSION
from ..core import paths
from ..core.scene_file import SCENE_EXTS


def create_app(argv: list[str] | None = None, persist_layout: bool = True, plugin_paths: tuple = (),
               load_user_files: bool = True, trusted_plugin_paths: tuple = (),
               settings: Any = None):  # noqa: ANN201
    """Create the session and the App (without entering the Qt event loop). ``settings``: where
    preferences are read and written (default: the user's own)."""
    from PySide6.QtWidgets import QApplication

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
    qapp.setWindowIcon(app_icon())
    session = Session(settings=settings if settings is not None else QtSettings(), plugin_paths=tuple(Path(p) for p in plugin_paths),
                      trusted_plugin_paths=tuple(Path(p) for p in trusted_plugin_paths),
                      user_plugin_dir=_user_plugin_dir())
    _move_legacy_plugins(session)
    data_dir = _data_dir()
    if data_dir is not None:  # violations the plugin activity monitor notices are kept here too
        session.plugins.monitor.log_path = data_dir / "plugin-activity.jsonl"
    session.start()
    return App(session, persist_layout=persist_layout, load_user_files=load_user_files)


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
    scene_args: list[Path] = []
    args = iter(argv[1:])
    for arg in args:
        if arg == "--plugin-path":  # plugins there still need approving in Window → Plugins…
            plugin_paths.append(next(args, ""))
        elif arg == "--trust-plugin-path":  # trusted for this run (plugin development)
            trusted_paths.append(next(args, ""))
        elif arg == single_instance.NEW_INSTANCE_FLAG:
            continue
        elif Path(arg).suffix:  # scene or a plugin-opened board; checked once the plugins are loaded
            scene_args.append(Path(arg))
    app = create_app(argv, plugin_paths=tuple(p for p in plugin_paths if p),
                     trusted_plugin_paths=tuple(p for p in trusted_paths if p))
    restored = False
    recovery = app.session.services.get("recovery")
    if recovery is not None:
        # Session Resume (if turned on) reopens the last workspace; offer() is the separate
        # crash-recovery safety net, which still applies either way (and asks only once).
        restored = recovery.resume()
        restored = recovery.offer() or restored
    scene_args = [p for p in scene_args if _openable(app, p)]
    if scene_args and scene_args[0].exists():
        if restored:
            # The file that was double-clicked still opens, after the restored workspace (asking
            # about unsaved changes there first).
            app.run_command("file.open_path", str(scene_args[0]))
        elif scene_args[0].suffix.lower() in SCENE_EXTS:
            app.run_command("open_scene", str(scene_args[0]))
        else:  # through File's open path so it lands in Recent and gets framed
            app.run_command("file.open_path", str(scene_args[0]), False)
    elif not restored:
        # The very first launch opens the Getting Started guide (once, ever); Help → Getting Started reopens it.
        onboarding = app.session.services.get("onboarding")
        if onboarding is not None:
            onboarding.show_first_run()
    if not single_instance.wants_new_instance(argv):
        _listen_for_files(app)
    return QApplication.instance().exec()


def _openable(app: Any, path: Path) -> bool:
    foreign = {e for o in app.session.extensions.contributions("file.openers") for e in o.extensions}
    return path.suffix.lower() in SCENE_EXTS or path.suffix.lower() in foreign


def _forward_to_running(argv: list[str]) -> bool:
    """Hand files from the command line to a pixelRef that's already running. True when it took them."""
    from . import single_instance

    if single_instance.wants_new_instance(argv) or any(a.startswith("--") for a in argv[1:]):
        return False
    files = [a for a in argv[1:] if Path(a).suffix and Path(a).is_file()]
    return single_instance.forward(files)


def _listen_for_files(app: Any) -> None:
    """Become the pixelRef that later launches hand their files to (see single_instance)."""
    from . import single_instance

    listener = single_instance.Listener(lambda paths: open_forwarded(app, paths))
    if listener.start():
        app.single_instance = listener  # kept alive with the app


def open_forwarded(app: Any, paths: list[str]) -> None:
    """Files another launch handed over (a .pxRef double-clicked in Explorer while pixelRef runs).
    The first one follows File → Open on Double-Click (this window, or a new one); any others open
    in new windows. The window comes to the front either way."""
    from ..builtins.file.panel import open_preference, spawn_window

    files = [Path(p) for p in paths if Path(p).is_file() and _openable(app, Path(p))]
    _bring_to_front(app)
    for index, path in enumerate(files):
        if index == 0 and open_preference(app.settings) != "new":
            app.run_command("file.open_path", str(path))
            continue
        try:
            spawn_window(str(path))
        except OSError as exc:
            app.run_command("file.open_path", str(path)) if index == 0 else None
            print(f"pixelRef: {exc}", file=sys.stderr)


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
