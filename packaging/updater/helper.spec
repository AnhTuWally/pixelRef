# PyInstaller spec for the update helper: a small, separate one-folder app.
#
#     python packaging/build_exe.py            (builds this first, then bundles it into the app)
#
# Output: dist/pixelref-updater/
#     pixelref-updater.exe    activates a staged update after pixelRef has exited (helper_main.py)
#     _internal/              its own Python runtime and the Qt-free update code
#
# It is copied by the app into <install>/.pixelref-update/helper/<id>/ and run from there, so it must not
# share a single file with the app it replaces: its own Python, its own DLLs. It needs no Qt, no pip and no
# plugins, so those are excluded; it imports only pixelref.core.updates (reached by import analysis).

import sys
from pathlib import Path

ROOT = Path(SPECPATH).resolve().parents[1]  # noqa: F821  (SPECPATH is set by PyInstaller)

EXCLUDES = [
    "PySide6", "shiboken6", "pip", "tkinter", "turtle", "idlelib", "test", "unittest", "pydoc", "numpy", "PIL",
    "setuptools", "pkg_resources", "distutils",
]

a = Analysis(  # noqa: F821
    [str(ROOT / "packaging" / "updater" / "helper_main.py")],
    pathex=[str(ROOT)],
    excludes=EXCLUDES,
    noarchive=False,
)
pyz = PYZ(a.pure)  # noqa: F821

icon = ROOT / "pixelref" / "resources" / "logo.ico"
icon_args = {"icon": str(icon)} if icon.is_file() else {}


def version_resource(description: str):
    """Windows version resource so the helper binary carries publisher and product metadata."""
    import re

    from PyInstaller.utils.win32.versioninfo import (
        FixedFileInfo,
        StringFileInfo,
        StringStruct,
        StringTable,
        VarFileInfo,
        VarStruct,
        VSVersionInfo,
    )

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
    helper_args = {**icon_args, "version": version_resource("pixelRef update helper")}
else:
    helper_args = icon_args

exe = EXE(  # noqa: F821
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="pixelref-updater",
    console=True,  # stdout carries the JSON result; the app starts it detached, without a window
    upx=False,
    **helper_args,
)
coll = COLLECT(  # noqa: F821
    exe, a.binaries, a.datas, name="pixelref-updater", upx=False,
)
