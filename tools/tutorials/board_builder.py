"""Generate clean, copyright-safe .pxref practice boards for tutorial episodes."""

from __future__ import annotations

import base64
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

from . import ASSETS_DIR, BOARDS_DIR, ROOT
from .art import ensure_tutorial_assets

SAMPLE_ANIMALS = ROOT / "examples" / "scenes" / "animals.pxref"

ANIMAL_NODE_MAP = {
    "fennec": "85120553",
    "cat": "cat-cat-dance",
    "poodle": "Ct2Wgc9X63dUweHXKn4Rxa",
    "leopard": "images",
    "tiger": "tiger_laying_hero_background",
    "jumper": "zPtcQJsjyUG4nLJZ7YN2x6",
    "brown_poodle": "960px-Miniature_Poodle_(Hungary)",
    "red_poodle": "collar-perro-nara-azul-cielo-caniche-frontal",
}


def extract_sample_photos(out_dir: Path | None = None) -> dict[str, Path]:
    """Extract reusable animal study photos from examples/scenes/animals.pxref."""
    target = out_dir or ASSETS_DIR
    target.mkdir(parents=True, exist_ok=True)
    data = json.loads(SAMPLE_ANIMALS.read_text(encoding="utf-8"))
    by_node = {n["name"]: n["attrs"].get("asset") for n in data["nodes"] if n["type"] == "image"}
    files: dict[str, Path] = {}
    for key, node_name in ANIMAL_NODE_MAP.items():
        asset_id = by_node.get(node_name)
        if not asset_id:
            continue
        asset = data["assets"][asset_id]
        ext = Path(asset["name"]).suffix or ".png"
        dest = target / f"photo_{key}{ext}"
        if not dest.exists():
            dest.write_bytes(base64.b64decode(asset["data"]))
        files[key] = dest
    return files


def ensure_all_sample_assets(force: bool = False) -> dict[str, Path]:
    """Ensure both procedural cosy art cards and sample animal photos exist in docs/tutorials/assets/."""
    assets = ensure_tutorial_assets(force=force)
    assets.update(extract_sample_photos(ASSETS_DIR))
    return assets


def _add_picture(h: Any, path: Path, x: float, y: float, width: float, rotate: float = 0.0) -> str:
    from PySide6.QtGui import QImage

    name = h.run("image.import_image", str(path), translate=[x, y], centered=False)
    img_w = max(1, QImage(str(path)).width())
    factor = width / img_w
    h.run("set_attr", name, "scale", [factor, factor])
    if rotate:
        h.run("set_attr", name, "rotate", rotate)
    return name


def _add_note(
    h: Any,
    name: str,
    text: str,
    x: float,
    y: float,
    *,
    width: float = 780.0,
    scale: float = 1.6,
    color: list[int] | None = None,
    bold: bool = False,
    locked: bool = True,
) -> str:
    attrs: dict[str, Any] = {
        "text": text,
        "translate": [x, y],
        "scale": [scale, scale],
        "text_width": width / scale,
        "color": color or [255, 248, 240],
        "bold": bold,
    }
    node = h.run("create_node", "annotation_text", name, attrs=attrs)
    if locked:
        h.run("set_attr", node, "locked", 1)
    return node


def _build_ep01(h: Any, assets: dict[str, Path], out_dir: Path = BOARDS_DIR) -> tuple[Path, Path]:
    """Build ep01_start.pxref and ep01_end.pxref."""
    out_dir.mkdir(parents=True, exist_ok=True)
    start_path = out_dir / "ep01_start.pxref"
    end_path = out_dir / "ep01_end.pxref"

    # --- Start board: cosy 4-item welcome spread ---
    h.run("file.new")
    h.refresh()

    # Soft pastel header card & welcome note (locked so beginners don't bump it)
    card_bg = h.run(
        "create_node",
        "annotation_rect",
        "Welcome_Banner",
        attrs={
            "translate": [40, 20],
            "size": [1080, 120],
            "fill_color": [55, 46, 70],
            "fill_opacity": 0.9,
            "stroke_color": [255, 180, 162],
            "thickness": 4,
            "corner_radius": 22,
        },
    )
    h.run("set_attr", card_bg, "locked", 1)

    _add_note(
        h,
        "Welcome_Title",
        "Cosy Practice Board  ·  Episode 1",
        74,
        40,
        width=980,
        scale=1.7,
        color=[255, 224, 138],
        bold=True,
    )
    _add_note(
        h,
        "Welcome_Hint",
        "Scroll to zoom  ·  Hold Space + drag to glide  ·  Press Shift+F if you ever get lost!",
        74,
        92,
        width=1000,
        scale=1.15,
        color=[235, 228, 245],
    )

    _add_picture(h, assets["fennec"], 60, 190, 480, rotate=-1.5)
    _add_picture(h, assets["study_cosy_teacup"], 590, 185, 460, rotate=1.5)
    _add_picture(h, assets["study_starry_frog"], 80, 560, 440, rotate=1.2)
    _add_picture(h, assets["cat"], 585, 675, 450, rotate=-1.0)

    h.refresh()
    h.run("select", clear=True)
    h.run("navigation.frame_all")
    h.refresh()
    h.run("file.save_to", str(start_path))

    # --- End board: includes two extra pasted/dropped references ---
    _add_picture(h, assets["poodle"], 1120, 185, 440, rotate=2.0)
    _add_picture(h, assets["study_pastel_clouds"], 1110, 625, 470, rotate=-1.5)
    h.refresh()
    h.run("select", clear=True)
    h.run("navigation.frame_all")
    h.refresh()
    h.run("file.save_to", str(end_path))

    return start_path, end_path


def _build_ep02(h: Any, assets: dict[str, Path], out_dir: Path = BOARDS_DIR) -> tuple[Path, Path]:
    """Build ep02_start.pxref and ep02_end.pxref for Episode 2 (move, resize, rotate, crop, lock)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    start_path = out_dir / "ep02_start.pxref"
    end_path = out_dir / "ep02_end.pxref"

    # --- Start board: 5 study images with a few playful quirks to tidy up ---
    h.run("file.new")
    h.refresh()

    card_bg = h.run(
        "create_node",
        "annotation_rect",
        "Welcome_Banner",
        attrs={
            "translate": [40, 20],
            "size": [1260, 120],
            "fill_color": [55, 46, 70],
            "fill_opacity": 0.9,
            "stroke_color": [168, 230, 207],
            "thickness": 4,
            "corner_radius": 22,
        },
    )
    h.run("set_attr", card_bg, "locked", 1)

    _add_note(
        h,
        "Welcome_Title",
        "Cosy Practice Board  ·  Episode 2",
        74,
        40,
        width=1160,
        scale=1.7,
        color=[255, 224, 138],
        bold=True,
    )
    _add_note(
        h,
        "Welcome_Hint",
        "Drag to move  ·  Handles to resize & rotate  ·  C to crop  ·  L to lock  ·  Ctrl+Z to undo",
        74,
        92,
        width=1180,
        scale=1.15,
        color=[235, 228, 245],
    )

    tiger = _add_picture(h, assets["tiger"], 55, 205, 580, rotate=0.0)
    leopard = _add_picture(h, assets["leopard"], 700, 210, 410, rotate=-14.0)
    teacup = _add_picture(h, assets["study_cosy_teacup"], 1170, 230, 280, rotate=1.0)
    fennec = _add_picture(h, assets["fennec"], 85, 650, 470, rotate=0.0)
    frog = _add_picture(h, assets["study_starry_frog"], 630, 650, 410, rotate=-1.5)

    h.refresh()
    h.run("select", clear=True)
    h.run("navigation.frame_all")
    h.refresh()
    h.run("file.save_to", str(start_path))

    # --- End board: straightened, resized, flipped, face-cropped & locked ---
    h.run("set_attr", leopard, "rotate", 0.0)
    h.run("transform.move", -30, -15, nodes=[leopard])
    h.run("transform.scale", 1.38, nodes=[teacup])
    h.run("transform.move", -35, 10, nodes=[teacup])
    h.run("transform.flip", axis="h", nodes=[fennec])
    h.run("crop.set", tiger, [180, 100, 320, 320])
    h.run("transform.move", 90, -10, nodes=[tiger])
    h.run("set_attr", tiger, "locked", 1)
    h.run("set_attr", frog, "locked", 1)

    h.refresh()
    h.run("select", clear=True)
    h.run("navigation.frame_all")
    h.refresh()
    h.run("file.save_to", str(end_path))

    return start_path, end_path


def _build_ep03(h: Any, assets: dict[str, Path], out_dir: Path = BOARDS_DIR) -> tuple[Path, Path, Path]:
    """Build 3 distinct practice boards for Episode 3 (right-click search, panels, switching)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    creatures_path = out_dir / "ep03_start.pxref"
    mood_path = out_dir / "ep03_mood_board.pxref"
    wild_path = out_dir / "ep03_wild_cats.pxref"

    # --- Board 1: Cute Creatures & Pets ---
    h.run("file.new")
    h.refresh()
    card1 = h.run(
        "create_node",
        "annotation_rect",
        "Welcome_Banner",
        attrs={
            "translate": [40, 20],
            "size": [1260, 120],
            "fill_color": [55, 46, 70],
            "fill_opacity": 0.9,
            "stroke_color": [205, 180, 219],
            "thickness": 4,
            "corner_radius": 22,
        },
    )
    h.run("set_attr", card1, "locked", 1)
    _add_note(
        h,
        "Welcome_Title",
        "Board 1  ·  Cute Creatures & Pets",
        74,
        40,
        width=1160,
        scale=1.7,
        color=[205, 180, 219],
        bold=True,
    )
    _add_note(
        h,
        "Welcome_Hint",
        "Right-click & type to search  ·  Ctrl+K  ·  F1 shortcuts  ·  Tab clean canvas",
        74,
        92,
        width=1180,
        scale=1.15,
        color=[235, 228, 245],
    )
    _add_picture(h, assets["poodle"], 60, 200, 440, rotate=-1.5)
    _add_picture(h, assets["brown_poodle"], 555, 205, 420, rotate=1.2)
    _add_picture(h, assets["red_poodle"], 1030, 195, 390, rotate=-1.0)
    _add_picture(h, assets["fennec"], 160, 620, 500, rotate=0.8)
    _add_picture(h, assets["cat"], 740, 610, 450, rotate=-1.2)
    h.refresh()
    h.run("select", clear=True)
    h.run("navigation.frame_all")
    h.refresh()
    h.run("file.save_to", str(creatures_path))

    # --- Board 2: Cosy Mood & Colours ---
    h.run("file.new")
    h.refresh()
    card2 = h.run(
        "create_node",
        "annotation_rect",
        "Welcome_Banner",
        attrs={
            "translate": [40, 20],
            "size": [1260, 120],
            "fill_color": [55, 46, 70],
            "fill_opacity": 0.9,
            "stroke_color": [255, 180, 162],
            "thickness": 4,
            "corner_radius": 22,
        },
    )
    h.run("set_attr", card2, "locked", 1)
    _add_note(
        h,
        "Welcome_Title",
        "Board 2  ·  Cosy Mood & Colours",
        74,
        40,
        width=1160,
        scale=1.7,
        color=[255, 180, 162],
        bold=True,
    )
    _add_note(
        h,
        "Welcome_Hint",
        "Switch boards in the Files panel  ·  Ctrl+Shift+Tab  ·  Ctrl+Shift+1 / 2 / 3",
        74,
        92,
        width=1180,
        scale=1.15,
        color=[235, 228, 245],
    )
    _add_picture(h, assets["study_pastel_clouds"], 60, 205, 520, rotate=-1.0)
    _add_picture(h, assets["study_cosy_teacup"], 640, 205, 450, rotate=1.5)
    _add_picture(h, assets["study_starry_frog"], 120, 625, 460, rotate=1.0)
    _add_picture(h, assets["mascot_pixel_cat"], 650, 620, 450, rotate=-1.5)
    h.refresh()
    h.run("select", clear=True)
    h.run("navigation.frame_all")
    h.refresh()
    h.run("file.save_to", str(mood_path))

    # --- Board 3: Big Cats Study ---
    h.run("file.new")
    h.refresh()
    card3 = h.run(
        "create_node",
        "annotation_rect",
        "Welcome_Banner",
        attrs={
            "translate": [40, 20],
            "size": [1260, 120],
            "fill_color": [55, 46, 70],
            "fill_opacity": 0.9,
            "stroke_color": [255, 224, 138],
            "thickness": 4,
            "corner_radius": 22,
        },
    )
    h.run("set_attr", card3, "locked", 1)
    _add_note(
        h,
        "Welcome_Title",
        "Board 3  ·  Big Cats Study",
        74,
        40,
        width=1160,
        scale=1.7,
        color=[255, 224, 138],
        bold=True,
    )
    _add_note(
        h,
        "Welcome_Hint",
        "Colour-code open boards in Files so you spot the right one in a glance",
        74,
        92,
        width=1180,
        scale=1.15,
        color=[235, 228, 245],
    )
    _add_picture(h, assets["tiger"], 60, 210, 580, rotate=0.0)
    _add_picture(h, assets["leopard"], 700, 210, 460, rotate=1.5)
    _add_picture(h, assets["jumper"], 340, 640, 520, rotate=-1.2)
    h.refresh()
    h.run("select", clear=True)
    h.run("navigation.frame_all")
    h.refresh()
    h.run("file.save_to", str(wild_path))

    return creatures_path, mood_path, wild_path


BUILDERS = {
    "ep01": _build_ep01,
    "ep02": _build_ep02,
    "ep03": _build_ep03,
}


def build_episode_boards(ep_id: str | None = None, force_assets: bool = False,
                         out_dir: Path | None = None) -> list[Path]:
    """Build companion .pxref boards for one episode or all implemented episodes, into ``out_dir``
    (default: the committed docs/tutorials/boards; tests pass a temporary folder)."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    if sys.platform == "win32":
        os.environ.setdefault("QT_QPA_FONTDIR", os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts"))
    tests_dir = str(ROOT / "tests")
    if tests_dir not in sys.path:
        sys.path.insert(0, tests_dir)
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))

    targets = [ep_id] if ep_id else list(BUILDERS)
    unknown = [t for t in targets if t not in BUILDERS]
    if unknown:
        raise ValueError(f"No board builder implemented yet for {unknown}; available: {sorted(BUILDERS)}")

    from harness import Harness

    h = Harness()
    assets = ensure_all_sample_assets(force=force_assets)
    outputs: list[Path] = []
    try:
        for tid in targets:
            outputs.extend(BUILDERS[tid](h, assets, out_dir or BOARDS_DIR))
    finally:
        h.close()
    return outputs
