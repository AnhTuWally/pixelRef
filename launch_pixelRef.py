"""Set up the virtual environment (if needed) and launch pixelRef.

    python launch_pixelRef.py [scene.pxref]

First run creates .venv next to this script and installs requirements.txt
into it. Later runs just detect the venv already has what it needs and
launch the GUI straight away. Any arguments are forwarded to
``python -m pixelref``.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
VENV_DIR = ROOT / ".venv"
REQUIREMENTS = ROOT / "requirements.txt"

if sys.platform == "win32":
    VENV_PYTHON = VENV_DIR / "Scripts" / "python.exe"
else:
    VENV_PYTHON = VENV_DIR / "bin" / "python"


def venv_python() -> Path:
    if not VENV_DIR.exists():
        print(f"Creating virtual environment in {VENV_DIR} ...")
        subprocess.run([sys.executable, "-m", "venv", str(VENV_DIR)], check=True)
    return VENV_PYTHON


def deps_installed(python: Path) -> bool:
    """Whether PySide6 is completely installed for the Python the venv runs (False: not sure).

    A system upgrade can leave the venv's packages in the folder of the Python before it. pip writes
    a package's RECORD last, so an interrupted install has none."""
    if sys.platform == "win32":
        site = VENV_DIR / "Lib" / "site-packages"
    else:
        site = VENV_DIR / "lib" / python.resolve().name / "site-packages"  # e.g. python3.14
    return python.exists() and all(
        (site / package / "__init__.py").is_file() and any(site.glob(f"{dist}-*.dist-info/RECORD"))
        for package, dist in (("PySide6", "[Pp]y[Ss]ide6_[Ee]ssentials"), ("shiboken6", "shiboken6")))


def deps_satisfied(python: Path) -> bool:
    # Looking for the files takes no time; starting a second Python to import them delayed every launch.
    if deps_installed(python):
        return True
    result = subprocess.run(
        [str(python), "-c", "import PySide6"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return result.returncode == 0


def install_deps(python: Path) -> None:
    print("Installing requirements ...")
    subprocess.run(
        [str(python), "-m", "pip", "install", "-r", str(REQUIREMENTS)], check=True
    )


def main() -> int:
    python = venv_python()
    if not deps_satisfied(python):
        install_deps(python)

    result = subprocess.run([str(python), "-m", "pixelref", *sys.argv[1:]], cwd=ROOT)
    return result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
