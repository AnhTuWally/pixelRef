# PyInstaller spec for the standalone pixelRef build (one folder, not one file).
#
#     python packaging/build_exe.py            (wraps: pyinstaller packaging/pixelref.spec)
#
# Output: dist/pixelRef/
#     pixelRef.exe        the app (windowed)
#     pixelref-cli.exe    the same app with a console: --batch scripts, and
#                         --run-pip for the package manager (pip needs stdout)
#     _internal/          Python, Qt and pixelRef, shared by both
#
# Choices (see docs/packaging.md):
# * one folder: a one-file exe unpacks itself to a temp folder on every launch
#   (slow starts, antivirus false positives);
# * the whole standard library is bundled: packages installed later from the
#   Plugins window (numpy…) import stdlib modules pixelRef itself never uses;
# * pip is bundled (with its certificates) for the package manager, as plain
#   files rather than inside the archive (its vendored distlib needs that);
# * Qt modules pixelRef doesn't use are left out (most of PySide6's size). Qt WebEngine is
#   kept (with the Qt Quick, QML, WebChannel and Positioning modules it is built on): online
#   video nodes play in it (builtins/webvideo).
# * OpenEXR, numpy and OpenColorIO are bundled (requirements.txt) so EXR images show out of the
#   box, through OCIO (the default colour view).

import importlib.util
import pkgutil
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs, collect_submodules

ROOT = Path(SPECPATH).resolve().parent  # noqa: F821  (SPECPATH is set by PyInstaller)

# Never bundled: GUI toolkits and dev tools a reference board doesn't need.
STDLIB_SKIP = {
    "tkinter", "turtle", "turtledemo", "idlelib", "test", "lib2to3", "ensurepip", "venv", "pydoc_data",
    "antigravity", "this", "__phello__", "_tkinter", "sqlite3.test", "msilib",
}
QT_EXCLUDES = [
    f"PySide6.{name}" for name in (
        # QtMultimedia / QtMultimediaWidgets are kept: the movie plugin plays video with them.
        # QtWebEngineCore / QtWebEngineWidgets are kept for online videos (webvideo plugin), and with
        # them what they are built on: QtQml, QtQuick, QtQuickWidgets, QtPositioning, QtWebChannel.
        "Qt3DAnimation", "Qt3DCore", "Qt3DExtras", "Qt3DInput", "Qt3DLogic", "Qt3DRender", "QtBluetooth",
        "QtCharts", "QtDataVisualization", "QtDesigner", "QtGraphs", "QtHelp", "QtHttpServer", "QtLocation",
        "QtNfc", "QtPdf", "QtPdfWidgets",
        "QtQuick3D", "QtQuickControls2", "QtRemoteObjects", "QtScxml",
        "QtSensors", "QtSerialBus", "QtSerialPort", "QtSpatialAudio", "QtSql", "QtStateMachine", "QtSvgWidgets",
        "QtTest", "QtTextToSpeech", "QtUiTools", "QtWebEngineQuick",
        "QtWebSockets", "QtWebView", "QtXml", "QtAxContainer",
    )
]


def stdlib_modules() -> list[str]:
    """Every standard library module that exists on this machine (minus STDLIB_SKIP)."""
    names = []
    for top in sorted(sys.stdlib_module_names):
        if top in STDLIB_SKIP:
            continue
        try:
            spec = importlib.util.find_spec(top)
        except (ImportError, ValueError):
            continue
        if spec is None:
            continue  # e.g. posix-only modules on Windows
        names.append(top)
        if spec.submodule_search_locations:
            for info in pkgutil.walk_packages(spec.submodule_search_locations, prefix=top + "."):
                parts = info.name.split(".")
                if any(p in ("test", "tests", "idle_test") or info.name in STDLIB_SKIP for p in parts):
                    continue
                names.append(info.name)
    return names


hiddenimports = (
    collect_submodules("pixelref")  # plugins are imported by name at runtime
    + collect_submodules("pip")
    # EXR and OCIO support ship with the app: the exr and ocio plugins import these lazily (inside
    # functions), so name them. Imath is a module of the OpenEXR wheel that OpenEXR's compiled
    # module imports when it loads: no import statement shows it to PyInstaller.
    + ["OpenEXR", "Imath", "numpy", "PyOpenColorIO"]
    # Online videos import Qt WebEngine (and QtQuick, see webvideo/items.py) when one is first played.
    + ["PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets", "PySide6.QtQuick"]
    # The Agent panel's terminal (builtins/agent_panel) talks to its web page through QWebChannel.
    + ["PySide6.QtWebChannel"]
    + stdlib_modules()
)
datas = (
    collect_data_files("pixelref", includes=["**/*.toml", "**/*.png", "**/*.ico", "**/*.svg"])
    # the Agent panel's terminal page (xterm.js, its licences), the agent's instructions and the user
    # guides: only those files, so no other .js/.css/.html/.md/.txt under pixelref is swept in
    + collect_data_files("pixelref", includes=["builtins/agent_panel/terminal/**/*",
                                               "builtins/agent_panel/README.md",
                                               "builtins/agent_bridge/README.md",
                                               "builtins/agent_bridge/agent_instructions.txt"])
    + collect_data_files("pip")  # certificates (cacert.pem) and vendored data
    # the Getting Started board (builtins/help looks for it under _internal/examples/scenes)
    + [(str(ROOT / "examples" / "scenes" / "onboard.pxref"), "examples/scenes")]
    # the guides the Help browser and `pixelref-cli docs` / `mcp` search (core.docs looks under _internal/docs)
    + [(str(path), "docs") for path in sorted((ROOT / "docs").glob("*.md"))]
    + [(str(path), "docs/images") for path in sorted((ROOT / "docs" / "images").glob("*.webp"))]
)

# The update helper (built first by build_exe.py from packaging/updater/helper.spec): shipped as plain files
# under _internal/updater/, copied out by the app when an update is installed (core/updates/flow.py).
# Without it the app still builds and runs; it just reports installing as unavailable, and build_exe.py's
# smoke test fails so a release without it is never made.
# Not on Linux, where pixelRef only says that an update exists.
HELPER = ROOT / "dist" / "pixelref-updater"
if HELPER.is_dir() and sys.platform != "linux":
    datas += [(str(path), str(Path("updater") / path.relative_to(HELPER).parent))
              for path in sorted(HELPER.rglob("*")) if path.is_file()]

# Linux: libva for systems without it; packaging/launcher.py loads it only there.
if sys.platform == "linux":
    for name in ("libva.so.2", "libva-drm.so.2"):
        found = [Path(folder) / name for folder in ("/usr/lib64", "/usr/lib/x86_64-linux-gnu", "/usr/lib")
                 if (Path(folder) / name).is_file()]
        if not found:
            raise SystemExit(f"{name} is missing: install libva (on Debian and Ubuntu, libva2 and libva-drm2)")
        datas.append((str(found[0]), "fallback"))

a = Analysis(  # noqa: F821
    [str(ROOT / "packaging" / "launcher.py")],
    pathex=[str(ROOT)],
    # OpenColorIO's own library on Windows: PyOpenColorIO/bin/OpenColorIO_2_6.dll, which the package's
    # __init__ adds to the DLL search path at run time, so PyInstaller's dependency scan of
    # PyOpenColorIO.pyd doesn't find it. Collected keeping the bin/ folder __init__ looks in.
    # (Elsewhere the library sits next to the module and is found.)
    binaries=collect_dynamic_libs("PyOpenColorIO") if sys.platform == "win32" else [],
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=QT_EXCLUDES + sorted(STDLIB_SKIP),
    # pip as plain files on disk: its vendored distlib can't find its resources
    # inside PyInstaller's archive ("Unable to locate finder for 'pip._vendor.distlib'").
    module_collection_mode={"pip": "py"},
    noarchive=False,
)
# Qt libraries that come along with plugins pixelRef never loads: the software
# OpenGL fallback, the virtual keyboard, Qt PDF (the PDF image-format plugin) and
# Qt's own translations (the UI is English), except Qt WebEngine's locale files,
# which it needs to start. Qt Quick/QML stay: Qt WebEngine is built on them.
# Qt WebEngine's *.debug.pak / *.debug.bin (about 80 MB on Windows) are read only by debug builds of Qt.
# The smoke test in build_exe.py runs the real UI to catch a mistake here.
DROP_BINARIES = ("opengl32sw", "qt6pdf", "qt6virtualkeyboard", "qtvirtualkeyboardplugin", "qpdf")
# Linux: libraries that must come from the user's system, because its graphics driver and display
# server use them too. The build machine is old on purpose, and its older copies would stop newer
# drivers from loading. From the AppImage project's list of libraries to leave out:
# https://github.com/AppImageCommunity/pkg2appimage/blob/master/excludelist
SYSTEM_LIBS = tuple(name + ".so" for name in (
    "libstdc++", "libgcc_s", "libgl", "libegl", "libglx", "libgldispatch", "libopengl", "libglapi", "libgbm",
    "libdrm", "libx11", "libx11-xcb", "libxcb", "libxcb-dri2", "libxcb-dri3", "libwayland-client", "libasound",
    "libfontconfig", "libfreetype", "libexpat", "libz", "libva", "libva-drm", "libva-x11",
))
if sys.platform == "linux":
    DROP_BINARIES += SYSTEM_LIBS + ("libqt6pdf", "libqt6virtualkeyboard", "libqtvirtualkeyboardplugin", "libqpdf")


def is_qt_debug_file(entry) -> bool:
    path = entry[0].replace("\\", "/").lower()
    return path.startswith("pyside6/") and path.endswith((".debug.pak", ".debug.bin"))


def wanted_binary(entry) -> bool:
    if entry[0].startswith("fallback/"):
        return True
    name = Path(entry[0]).name.lower()
    return not name.startswith(DROP_BINARIES) and not is_qt_debug_file(entry)


a.binaries = [entry for entry in a.binaries if wanted_binary(entry)]


def wanted_data(entry) -> bool:
    path = entry[0].replace("\\", "/")
    translations = path.startswith(("PySide6/translations/", "PySide6/Qt/translations/"))
    return (not translations or "/qtwebengine_locales/" in path) and not is_qt_debug_file(entry)


a.datas = [entry for entry in a.datas if wanted_data(entry)]
pyz = PYZ(a.pure)  # noqa: F821

icon = ROOT / "pixelref" / "resources" / "logo.ico"
icon_args = {"icon": str(icon)} if icon.is_file() else {}


def version_resource(description: str):
    """The Windows version resource: Properties → Details, and the name "Open with" shows."""
    import re

    from PyInstaller.utils.win32.versioninfo import (FixedFileInfo, StringFileInfo, StringStruct, StringTable,
                                                     VarFileInfo, VarStruct, VSVersionInfo)

    text = (ROOT / "pixelref" / "__init__.py").read_text(encoding="utf-8")
    version = re.search(r'__version__\s*=\s*"([^"]+)"', text)[1]
    numbers = tuple((list(map(int, re.findall(r"\d+", version)[:3])) + [0, 0, 0, 0])[:4])
    return VSVersionInfo(
        ffi=FixedFileInfo(filevers=numbers, prodvers=numbers),
        kids=[StringFileInfo([StringTable("040904B0", [
            StringStruct("CompanyName", "pixelRef"),
            StringStruct("FileDescription", description),
            StringStruct("FileVersion", version),
            StringStruct("ProductName", "pixelRef"),
            StringStruct("ProductVersion", version),
            StringStruct("LegalCopyright", "pixelRef contributors"),
        ])]), VarFileInfo([VarStruct("Translation", [0x0409, 1200])])],
    )


if sys.platform == "win32":
    app_args = {**icon_args, "version": version_resource("pixelRef")}
    cli_args = {**icon_args, "version": version_resource("pixelRef command line")}
else:
    app_args = cli_args = icon_args

app_exe = EXE(  # noqa: F821
    pyz, a.scripts, [], exclude_binaries=True, name="pixelRef", console=False, upx=False, **app_args,
)
cli_exe = EXE(  # noqa: F821
    pyz, a.scripts, [], exclude_binaries=True, name="pixelref-cli", console=True, upx=False, **cli_args,
)
coll = COLLECT(  # noqa: F821
    app_exe, cli_exe, a.binaries, a.datas, name="pixelRef", upx=False,
)
