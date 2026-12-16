"""Build the standalone pixelRef folder and check that it really works.

    python packaging/build_exe.py              build dist/pixelRef/, smoke-test it, zip it for release
    python packaging/build_exe.py --test-only  smoke-test (and zip) an existing build
    ... --installer                            fail if the Windows installer can't be built

On Windows, when Inno Setup 6 is installed, it also builds the per-user installer
(dist/pixelRef-v<version>-windows-x64-setup.exe, from packaging/installer/pixelref.iss).

Needs PyInstaller (``pip install -r packaging/requirements-build.txt``).

The smoke test runs the *built* executables, not this Python, because the
things most likely to break only break when frozen:

* the built-in plugins are found and activate (they're imported by name);
* the bundled pip runs (``pixelref-cli --run-pip``);
* a package installs into pixelRef's folder and imports (offline, from a
  wheel the test builds), the way the Plugins window does it;
* standard library modules pixelRef itself never imports are there for
  packages installed later;
* plugin signing works (``cryptography`` is bundled): a key is made, a plugin
  signed and its signature verified with ``pixelref-cli plugin``.
"""

from __future__ import annotations

import base64
import hashlib
import os
import platform
import re
import subprocess
import sys
import tempfile
import textwrap
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "dist" / "pixelRef"
EXE_SUFFIX = ".exe" if sys.platform == "win32" else ""


def build() -> None:
    try:
        import PyInstaller  # noqa: F401
    except ImportError:
        raise SystemExit("PyInstaller is missing: pip install -r packaging/requirements-build.txt") from None
    # The update helper first: the app's spec bundles dist/pixelref-updater/ into dist/pixelRef/_internal/updater/.
    for spec, work in (("updater/helper.spec", "pyinstaller-helper"), ("pixelref.spec", "pyinstaller")):
        subprocess.run([sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean",
                        "--distpath", str(ROOT / "dist"), "--workpath", str(ROOT / "build" / work),
                        str(ROOT / "packaging" / spec)], check=True, cwd=ROOT)


def app_version() -> str:
    return re.search(r'__version__\s*=\s*"([^"]+)"', (ROOT / "pixelref" / "__init__.py").read_text(encoding="utf-8"))[1]


def package_all(installer_required: bool = False) -> None:
    """The release zip and the Windows installer, side by side: both only read dist/pixelRef/, and
    compressing it is most of what is left of a build."""
    sys.path.insert(0, str(ROOT))
    from pixelref.core.updates.inventory import write_inventory

    # First, as it goes into both: the release's file-ownership list, what an update may replace.
    write_inventory(DIST, app_version())
    installer = start_installer(installer_required)
    try:
        package()
    except BaseException:
        if installer is not None:
            installer.kill()
        raise
    if installer is not None:
        finish_installer(installer)


def package() -> Path:
    """Zip dist/pixelRef/ as dist/pixelRef-v<version>-<os>-<arch>.zip, ready for a GitHub release."""
    version = app_version()
    system = {"win32": "windows", "darwin": "macos"}.get(sys.platform, "linux")
    arch = {"amd64": "x64", "x86_64": "x64", "arm64": "arm64", "aarch64": "arm64"}.get(platform.machine().lower(), platform.machine().lower())
    target = DIST.parent / f"pixelRef-v{version}-{system}-{arch}.zip"
    target.unlink(missing_ok=True)
    # Level 6, not 9: nearly three times faster for a zip 0.4% larger.
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        archive.write(DIST, DIST.name)
        for path in sorted(DIST.rglob("*")):
            archive.write(path, path.relative_to(DIST.parent).as_posix() + ("/" if path.is_dir() else ""))
    print(f"Release zip: {target} ({target.stat().st_size / 1e6:.0f} MB)")
    return target


def find_iscc() -> Path | None:
    """Inno Setup's compiler: ISCC on PATH, or where its installer puts it."""
    import shutil

    found = shutil.which("ISCC") or shutil.which("iscc")
    if found:
        return Path(found)
    for base in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles"), os.environ.get("LOCALAPPDATA")):
        for folder in ("Inno Setup 6", r"Programs\Inno Setup 6"):
            candidate = Path(base or "") / folder / "ISCC.exe"
            if base and candidate.is_file():
                return candidate
    return None


def installer_path() -> Path:
    return DIST.parent / f"pixelRef-v{app_version()}-windows-x64-setup.exe"


def start_installer(required: bool = False) -> subprocess.Popen | None:
    """Start building the per-user Windows installer (Inno Setup 6); ``finish_installer`` waits for it.
    Skipped, with a note, when Inno Setup isn't installed, unless ``required`` (--installer)."""
    if sys.platform != "win32":
        return None
    iscc = find_iscc()
    if iscc is None:
        message = "Inno Setup 6 (ISCC.exe) not found: no installer built. Get it from https://jrsoftware.org/isinfo.php"
        if required:
            raise SystemExit(f"FAILED: {message}")
        print(message)
        return None
    installer_path().unlink(missing_ok=True)  # never mistake an earlier build's for this one's
    return subprocess.Popen([str(iscc), "/Q", f"/DAppVersion={app_version()}", f"/DSourceDir={DIST}",
                             f"/DOutputDir={DIST.parent}", str(ROOT / "packaging" / "installer" / "pixelref.iss")],
                            cwd=ROOT)


def finish_installer(process: subprocess.Popen) -> Path:
    if process.wait() != 0:
        raise SystemExit(f"FAILED: Inno Setup exited with code {process.returncode}")
    target = installer_path()
    if not target.is_file():
        raise SystemExit(f"FAILED: Inno Setup finished but {target} is missing")
    print(f"Installer: {target} ({target.stat().st_size / 1e6:.0f} MB)")
    return target


def smoke_test_shell(env: dict) -> None:
    """``pixelref-cli shell status`` runs frozen (the installer calls ``shell register`` the same way)."""
    if sys.platform != "win32":
        return
    cli = DIST / f"pixelref-cli{EXE_SUFFIX}"
    result = subprocess.run([str(cli), "shell", "status"], capture_output=True, text=True, env=env,
                            encoding="utf-8", errors="replace", timeout=120)
    if result.returncode != 0 or not result.stdout.strip():
        raise SystemExit(f"FAILED: pixelref-cli shell status:\n{result.stdout}{result.stderr}")
    print(f"shell integration: {result.stdout.strip().splitlines()[0]}")


def make_wheel(folder: Path, name: str, version: str, code: str) -> Path:
    module = name.replace("-", "_")
    info = f"{module}-{version}.dist-info"
    files = {
        f"{module}/__init__.py": code,
        f"{info}/METADATA": f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n",
        f"{info}/WHEEL": "Wheel-Version: 1.0\nGenerator: pixelref-build\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
    }
    record = []
    for path, text in files.items():
        digest = base64.urlsafe_b64encode(hashlib.sha256(text.encode()).digest()).rstrip(b"=").decode()
        record.append(f"{path},sha256={digest},{len(text.encode())}")
    files[f"{info}/RECORD"] = "\n".join(record + [f"{info}/RECORD,,"]) + "\n"
    wheel = folder / f"{module}-{version}-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        for path, text in files.items():
            archive.writestr(path, text)
    return wheel


def smoke_test_helper(work: Path, env: dict) -> None:
    """The update helper must be bundled, run on its own, and find its install from where it sits."""
    import json
    import shutil

    bundled = DIST / "_internal" / "updater"
    name = f"pixelref-updater{EXE_SUFFIX}"
    if not (bundled / name).is_file() or not (bundled / "_internal").is_dir():
        raise SystemExit(f"FAILED: the update helper is not bundled in the app ({bundled / name} is missing, or it has no "
                         "runtime of its own). Build with packaging/build_exe.py, which builds packaging/updater/helper.spec first.")

    def helper(exe: Path, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run([str(exe), *args], capture_output=True, text=True, env=env, cwd=exe.parent,
                              encoding="utf-8", errors="replace", timeout=120)

    # Run in place, outside any install: it has no root (and refuses if disabled).
    sys.path.insert(0, str(ROOT))
    from pixelref.core.updates.install import ASSISTED_INSTALL_ENABLED

    refused = helper(bundled / name, "activate", "a" * 32)
    if ASSISTED_INSTALL_ENABLED:
        if refused.returncode != 2 or "not inside an installation" not in refused.stdout:
            raise SystemExit(f"FAILED: helper activate outside install should be refused:\n{refused.stdout}{refused.stderr}")
    else:
        if refused.returncode != 3 or "disabled" not in refused.stdout:
            raise SystemExit(f"FAILED: helper activate should be refused while installing is disabled:\n{refused.stdout}{refused.stderr}")
    # Copied where the app puts it, it derives its install from its own location and `recover` has nothing to do.
    folder = work / "install" / ".pixelref-update" / "helper" / ("b" * 32)
    shutil.copytree(bundled, folder)
    recovered = helper(folder / name, "recover")
    result = json.loads(recovered.stdout.strip().splitlines()[-1]) if recovered.stdout.strip() else {}
    if recovered.returncode != 0 or result.get("state") != "IDLE":
        raise SystemExit(f"FAILED: helper recover:\n{recovered.stdout}{recovered.stderr}")
    status = "allows in-app install" if ASSISTED_INSTALL_ENABLED else "refuses to install while disabled"
    print(f"5/6 update helper: bundled, runs on its own, finds its install, {status}")


def smoke_test() -> None:
    cli = DIST / f"pixelref-cli{EXE_SUFFIX}"
    app = DIST / f"pixelRef{EXE_SUFFIX}"
    for exe in (cli, app):
        if not exe.is_file():
            raise SystemExit(f"Missing {exe}: build first")
    work = Path(tempfile.mkdtemp(prefix="pixelref-smoke-"))
    env = dict(os.environ, PIXELREF_PACKAGES_DIR=str(work / "packages"), PIP_NO_INDEX="1",
               QT_QPA_PLATFORM="offscreen", PYTHONIOENCODING="utf-8")
    env.pop("PYTHONPATH", None)

    def run(*args: str) -> str:
        result = subprocess.run([str(cli), *args], capture_output=True, text=True, env=env, cwd=work,
                                encoding="utf-8", errors="replace", timeout=600)
        if result.returncode != 0:
            raise SystemExit(f"FAILED: pixelref-cli {' '.join(args)}\n{result.stdout}\n{result.stderr}")
        return result.stdout

    print("1/6 bundled pip:", run("--run-pip", "--version").strip())

    wheel = make_wheel(work, "pixelref-smoke", "1.0.0", "MESSAGE = 'installed and imported'\n")
    script = work / "smoke.py"
    script.write_text(textwrap.dedent(f"""
        import importlib, sys
        active = [p["id"] for p in pxcmd.list_plugins() if p["status"] == "active"]
        assert len(active) > 20, active
        print("plugins active:", len(active))
        result = pxcmd.packages.install_file({str(wheel)!r})
        assert result["ok"], result
        import pixelref_smoke
        print("package:", pixelref_smoke.MESSAGE, "from", pixelref_smoke.__file__)
        for name in ("ctypes", "unittest", "xml.dom.minidom", "sqlite3", "concurrent.futures",
                     "multiprocessing", "email.mime.text", "decimal", "csv", "zoneinfo"):
            importlib.import_module(name)
        print("stdlib: ok")
        # EXR support is bundled: decode a real EXR with the frozen OpenEXR + numpy. GammaChart.exr is
        # from the OpenEXR test images (https://openexr.com/en/latest/test_images/index.html,
        # openexr-images/TestImages/GammaChart.exr; source and licence in tests/data/README.md):
        # 800x800, RGB half float, PXR24.
        import numpy, OpenEXR
        with OpenEXR.File({str(ROOT / "tests" / "data" / "GammaChart.exr")!r}, separate_channels=True) as exr:
            channels = exr.channels()
            assert set(channels) == {{"R", "G", "B"}}, sorted(channels)
            green = channels["G"].pixels
            assert green.shape == (800, 800) and green.dtype == numpy.float16, (green.shape, green.dtype)
            assert float(green.min()) == 0.0 and float(green.max()) == 1.0
        print("exr: ok (OpenEXR", OpenEXR.__version__ + ", numpy", numpy.__version__ + ")")
        # OCIO is bundled too and on by default: its built-in config must load and process pixels.
        import PyOpenColorIO as ocio
        config = ocio.Config.CreateFromFile("ocio://default")
        display = config.getDefaultDisplay()
        transform = ocio.DisplayViewTransform(src="scene_linear", display=display, view=config.getDefaultView(display))
        pixel = numpy.array([[[0.18, 0.18, 0.18, 1.0]]], numpy.float32)
        config.getProcessor(transform).getDefaultCPUProcessor().applyRGBA(pixel)
        assert 0.0 < float(pixel[0, 0, 0]) < 1.0, pixel
        print("ocio: ok (OpenColorIO", ocio.__version__ + ")")
        print("frozen:", getattr(sys, "frozen", False))
    """), encoding="utf-8")
    print("2/6 batch mode + package install:")
    print(textwrap.indent(run("--batch", str(script)).strip(), "    "))

    # The real UI kernel (offscreen): catches Qt libraries the spec left out by mistake.
    ui_script = work / "smoke_ui.py"
    ui_script.write_text(textwrap.dedent(f"""
        from pathlib import Path
        from PySide6.QtGui import QColor, QImage, QImageReader
        from PySide6.QtNetwork import QNetworkAccessManager  # images dragged in from browsers
        from pixelref.ui import create_app

        formats = {{bytes(f).decode() for f in QImageReader.supportedImageFormats()}}
        missing = {{"png", "jpg", "gif", "webp", "tiff", "bmp", "ico", "svg"}} - formats
        assert not missing, missing
        png = Path({str(work)!r}) / "red.png"
        image = QImage(40, 30, QImage.Format_ARGB32)
        image.fill(QColor(200, 0, 0))
        assert image.save(str(png))
        app = create_app([], persist_layout=False, load_user_files=False)
        app.session.run("import_image", str(png))
        app.canvas.refresh(force=True)
        rendered = app.canvas.render_items(app.canvas.content_items())
        assert rendered.pixelColor(10, 10) == QColor(200, 0, 0), rendered.pixelColor(10, 10)
        QNetworkAccessManager()
        from pixelref.builtins.help import guide_path
        assert guide_path() is not None, "Getting Started board (onboard.pxref) is not bundled"
        print("ui: canvas renders, image formats:", ", ".join(sorted(formats)))
        # Online videos play in Qt WebEngine: its process, resources and locales must be bundled.
        import time
        from PySide6.QtWidgets import QApplication
        from pixelref.builtins.webvideo.player import make_web_view
        web, loaded, found = make_web_view(None), [], []
        web.loadFinished.connect(loaded.append)
        # Vimeo's player page holds its iframe in the HTML itself: counted even without a network.
        web.load_video("vimeo", "76979871")
        web.show()
        deadline = time.time() + 30
        while not loaded and time.time() < deadline:
            QApplication.processEvents()
            time.sleep(0.02)
        assert loaded == [True], f"Qt WebEngine didn't load the video player page: {{loaded}}"
        web.page().runJavaScript("document.querySelectorAll('iframe').length", 0, found.append)
        while not found and time.time() < deadline:
            QApplication.processEvents()
            time.sleep(0.02)
        assert found == [1], found
        print("ui: Qt WebEngine loads the online video player")
    """), encoding="utf-8")
    print("3/6 UI kernel (offscreen):")
    print(textwrap.indent(run("--batch", str(ui_script)).strip(), "    "))

    plugin = work / "signed" / "smoke_plugin"
    plugin.mkdir(parents=True)
    (plugin / "plugin.toml").write_text('id = "smoke_plugin"\nname = "Smoke"\nlicense = "MIT"\n'
                                        '[author]\nname = "Smoke test"\n[source]\nhomepage = "https://example.com"\n',
                                        encoding="utf-8")
    (plugin / "__init__.py").write_text("def activate(ctx):\n    pass\n", encoding="utf-8")
    run("plugin", "keygen", str(work / "smoke.pem"), "--name", "Smoke test")
    run("plugin", "sign", str(plugin), "--key", str(work / "smoke.pem"))
    print("4/6 plugin signing:", run("plugin", "verify", str(plugin), "--publisher",
                                     str(work / "smoke.pub.toml")).strip())

    smoke_test_helper(work, env)

    debug = [f.name for f in (DIST / "_internal" / "PySide6").rglob("*.debug.*")]
    if debug:
        raise SystemExit(f"FAILED: Qt debug files are in the build (see packaging/pixelref.spec): {debug}")
    size = sum(f.stat().st_size for f in DIST.rglob("*") if f.is_file())
    print(f"6/6 build size: {size / 1e6:.0f} MB in {DIST}")
    print("Smoke test passed.")


def main(argv: list[str]) -> int:
    if "--test-only" not in argv:
        build()
    smoke_test()
    smoke_test_shell(dict(os.environ))
    package_all(installer_required="--installer" in argv)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
