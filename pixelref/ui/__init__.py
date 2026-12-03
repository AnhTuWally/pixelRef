"""The pixelRef desktop application (PySide6).

``python -m pixelref`` (or ``python -m pixelref.ui``) starts it; pass a
``.pxref`` file to open it. See ``pixelref.ui.app.App`` for the kernel UI and
``pixelref/builtins`` for the plugins that provide every feature.
"""

from __future__ import annotations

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
    base = _data_dir()
    return base / "plugins" if base else None


def run(argv: list[str] | None = None) -> int:
    from PySide6.QtWidgets import QApplication

    argv = list(sys.argv if argv is None else argv)
    if sys.platform == "win32":
        # Give the process its own taskbar identity so Windows shows the
        # pixelRef logo instead of python.exe's icon.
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
    foreign = {e for o in app.session.extensions.contributions("file.openers") for e in o.extensions}
    scene_args = [p for p in scene_args if p.suffix.lower() in SCENE_EXTS or p.suffix.lower() in foreign]
    if not restored and scene_args and scene_args[0].exists():
        if scene_args[0].suffix.lower() in SCENE_EXTS:
            app.run_command("open_scene", str(scene_args[0]))
        else:  # through File's open path so it lands in Recent and gets framed
            app.run_command("file.open_path", str(scene_args[0]), False)
    elif not restored:
        # The very first launch opens the Getting Started guide (once, ever); Help → Getting Started reopens it.
        onboarding = app.session.services.get("onboarding")
        if onboarding is not None:
            onboarding.show_first_run()
    return QApplication.instance().exec()


def main() -> None:
    raise SystemExit(run())
