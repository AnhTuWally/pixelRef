"""Tutorial series validation, board generation, TTS, video recording and editing."""

from __future__ import annotations

import os
import sys
from pathlib import Path

if sys.platform == "win32":
    os.environ.setdefault("QT_QPA_FONTDIR", os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts"))

ROOT = Path(__file__).resolve().parents[2]
TUTORIALS_DIR = ROOT / "docs" / "tutorials"
EPISODES_DIR = TUTORIALS_DIR / "episodes"
BOARDS_DIR = TUTORIALS_DIR / "boards"
IMAGES_DIR = TUTORIALS_DIR / "images"
ASSETS_DIR = TUTORIALS_DIR / "assets"
BUILD_DIR = ROOT / "build" / "tutorials"

MANIFEST_PATH = TUTORIALS_DIR / "series_manifest.yaml"
PRONUNCIATION_PATH = TUTORIALS_DIR / "pronunciation.yaml"
