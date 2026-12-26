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
from .art import ensure_cookie_assets, ensure_tutorial_assets
from .exr_art import ensure_aov_pack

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
        "Switch boards in the Files panel  ·  Ctrl+Tab  ·  Ctrl+Shift+1 / 2 / 3",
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


def _add_exr(
    h: Any,
    path: Path,
    x: float,
    y: float,
    width: float,
    *,
    name: str | None = None,
    layer: str = "",
    colorspace: str = "",
    exposure: float = 0.0,
    embed: bool = True,
) -> str:
    from PySide6.QtGui import QImage

    node = h.run("image.import_image", str(path), [x, y], name, embed, False)
    img_w = max(1, QImage(str(path)).width())
    # Fall back to EXR header size when QImage doesn't decode EXR directly
    if img_w <= 1:
        from pixelref.core.imagesize import file_exr_info

        info = file_exr_info(str(path))
        img_w = max(1, info.size[0]) if info and info.size else 1024
    factor = width / float(img_w)
    h.run("set_attr", node, "scale", [factor, factor])
    view_updates: dict[str, Any] = {}
    if layer:
        view_updates["layer"] = layer
    if colorspace:
        view_updates["colorspace"] = colorspace
    if exposure != 0.0:
        view_updates["exposure"] = exposure
    if view_updates:
        h.run("exr.set_view", [node], **view_updates)
    return node


def _setup_ocio_acescg(h: Any) -> None:
    h.run(
        "ocio.set",
        mode="ocio",
        config="ocio://default",
        display="sRGB - Display",
        view="ACES 2.0 - SDR 100 nits (Rec.709)",
        look="",
        input="ACEScg",
    )
    h.run("ocio.save_with_board", True)


def _build_wf01(h: Any, assets: dict[str, Path], out_dir: Path = BOARDS_DIR) -> tuple[Path, Path, Path, Path]:
    """Build wf01_start.pxref, wf01_basic.pxref, wf01_template.pxref, and wf01_aov_grid.pxref."""
    out_dir.mkdir(parents=True, exist_ok=True)
    pack = ensure_aov_pack()
    copper_exr = pack["copper_v003"]

    start_path = out_dir / "wf01_start.pxref"
    basic_path = out_dir / "wf01_basic.pxref"
    template_path = out_dir / "wf01_template.pxref"
    grid_path = out_dir / "wf01_aov_grid.pxref"

    # --- 1. Starter board: clean OCIO workspace ready to draw a Render Area ---
    h.run("file.new")
    h.refresh()
    _setup_ocio_acescg(h)

    banner = h.run(
        "create_node",
        "annotation_rect",
        "Starter_Banner",
        attrs={
            "translate": [40, 20],
            "size": [1440, 120],
            "fill_color": [36, 40, 52],
            "fill_opacity": 0.92,
            "stroke_color": [230, 120, 70],
            "thickness": 3,
            "corner_radius": 18,
        },
    )
    h.run("set_attr", banner, "locked", 1)
    _add_note(
        h,
        "Starter_Title",
        "Asset Look Dev Contact Sheet  ·  Starter Workspace",
        72,
        40,
        width=1340,
        scale=1.55,
        color=[255, 224, 138],
        bold=True,
    )
    _add_note(
        h,
        "Starter_Hint",
        "OCIO enabled (ACEScg → ACES 2.0)  ·  Draw a 1920×1080 Render Area below & drop orb_copper_v003.exr",
        72,
        90,
        width=1360,
        scale=1.1,
        color=[220, 225, 236],
    )
    _add_exr(h, copper_exr, 44, 185, 640, name="Starter_Copper_EXR")
    h.refresh()
    h.run("select", clear=True)
    h.run("navigation.frame_all")
    h.refresh()
    h.run("file.save_to", str(start_path))

    # --- 1b. Simple Lookdev Render & Template Starter (1920x1080 Lookdev_AOV_Sheet left half) ---
    h.run("file.new")
    h.refresh()
    _setup_ocio_acescg(h)

    b_area = h.run("render_area.create", 0, 0, 1920, 1080, 1920, 1080, title="Lookdev_AOV_Sheet")
    h.run("set_attr", b_area, "background", [22, 24, 30])
    h.refresh()

    b_header = h.run(
        "create_node",
        "annotation_text",
        "Slate_Header",
        attrs={
            "text": "LOOKDEV REVIEW  ·  Copper Orb  ·  v003  ·  Maya Lin",
            "translate": [44.0, 32.0],
            "scale": [1.0, 1.0],
            "font_size": 28.0,
            "bold": True,
            "color": [248, 245, 240],
        },
    )
    h.run(
        "create_node",
        "annotation_text",
        "Badge_OCIO",
        attrs={
            "text": "OCIO  ·  ACEScg → ACES 2.0 (sRGB Display)  ·  Data AOVs locked to Raw",
            "translate": [44.0, 78.0],
            "scale": [1.0, 1.0],
            "font_size": 16.0,
            "color": [168, 230, 207],
        },
    )
    b_beauty = _add_exr(h, copper_exr, 44.0, 132.0, 992.0, name="slot_beauty", layer="", colorspace="")
    h.run(
        "create_node",
        "annotation_text",
        "Label_Beauty",
        attrs={
            "text": "BEAUTY  ·  RGBA (ACEScg)",
            "translate": [44.0, 704.0],
            "scale": [1.0, 1.0],
            "font_size": 18.0,
            "bold": True,
            "color": [228, 232, 240],
        },
    )
    b_notes = h.run(
        "create_node",
        "annotation_text",
        "Slate_Notes",
        attrs={
            "text": "Lathed copper + right Macbeth chart · brushed anisotropic specular & horizontal relief",
            "translate": [44.0, 754.0],
            "scale": [1.0, 1.0],
            "text_width": 992.0,
            "font_size": 19.0,
            "color": [205, 210, 222],
        },
    )
    h.refresh()
    h.run("backdrops.settle", [b_header, "Badge_OCIO", b_beauty, "Label_Beauty", b_notes])
    h.refresh()
    h.run("select", clear=True)
    h.run("navigation.frame_all")
    h.refresh()
    h.run("file.save_to", str(basic_path))

    # --- 2. Main Reusable Multi-AOV Template Board (1920x1080) ---
    h.run("file.new")
    h.refresh()
    _setup_ocio_acescg(h)

    area = h.run("render_area.create", 0, 0, 1920, 1080, 1920, 1080, title="Lookdev_AOV_Sheet")
    h.run("set_attr", area, "background", [22, 24, 30])
    h.refresh()

    header = h.run(
        "create_node",
        "annotation_text",
        "Slate_Header",
        attrs={
            "text": "LOOKDEV REVIEW  ·  Copper Orb  ·  v003  ·  Maya Lin",
            "translate": [44.0, 32.0],
            "scale": [1.0, 1.0],
            "font_size": 28.0,
            "bold": True,
            "color": [248, 245, 240],
        },
    )
    h.run(
        "create_node",
        "annotation_text",
        "Badge_OCIO",
        attrs={
            "text": "OCIO  ·  ACEScg → ACES 2.0 (sRGB Display)  ·  Data AOVs locked to Raw",
            "translate": [44.0, 78.0],
            "scale": [1.0, 1.0],
            "font_size": 16.0,
            "color": [168, 230, 207],
        },
    )

    # Hero Beauty slot (992x558, <= 1024x576 source so zero LOW RES badge)
    slot_beauty = _add_exr(h, copper_exr, 44.0, 132.0, 992.0, name="slot_beauty", layer="", colorspace="")
    h.run(
        "create_node",
        "annotation_text",
        "Label_Beauty",
        attrs={
            "text": "BEAUTY  ·  RGBA (ACEScg)",
            "translate": [44.0, 704.0],
            "scale": [1.0, 1.0],
            "font_size": 18.0,
            "bold": True,
            "color": [228, 232, 240],
        },
    )
    notes = h.run(
        "create_node",
        "annotation_text",
        "Slate_Notes",
        attrs={
            "text": "Lathed copper + right Macbeth chart · brushed anisotropic specular & horizontal relief",
            "translate": [44.0, 754.0],
            "scale": [1.0, 1.0],
            "text_width": 992.0,
            "font_size": 19.0,
            "color": [205, 210, 222],
        },
    )

    # Static sRGB 24-patch Macbeth ColorChecker reference for quick side-by-side colour checking
    macbeth_node = _add_exr(h, pack["macbeth_chart"], 44.0, 824.0, 270.0, name="Macbeth_Ref")
    h.run(
        "create_node",
        "annotation_text",
        "Macbeth_Label",
        attrs={
            "text": "MACBETH COLORCHECKER  ·  COLOUR CHECK\nCompare 3D studio chart (ACEScg → ACES 2.0) vs sRGB ref",
            "translate": [332.0, 842.0],
            "scale": [1.0, 1.0],
            "text_width": 700.0,
            "font_size": 16.0,
            "color": [196, 204, 220],
        },
    )

    # 2x2 AOV Tiles (384x216 each, right column)
    slot_diffuse = _add_exr(h, copper_exr, 1076.0, 132.0, 384.0, name="slot_diffuse", layer="diffuse", colorspace="")
    h.run(
        "create_node",
        "annotation_text",
        "Label_Diffuse",
        attrs={
            "text": "DIFFUSE  ·  diffuse (ACEScg)",
            "translate": [1076.0, 358.0],
            "scale": [1.0, 1.0],
            "font_size": 15.0,
            "bold": True,
            "color": [215, 220, 230],
        },
    )

    slot_specular = _add_exr(h, copper_exr, 1492.0, 132.0, 384.0, name="slot_specular", layer="specular", colorspace="")
    h.run(
        "create_node",
        "annotation_text",
        "Label_Specular",
        attrs={
            "text": "SPECULAR  ·  specular (ACEScg)",
            "translate": [1492.0, 358.0],
            "scale": [1.0, 1.0],
            "font_size": 15.0,
            "bold": True,
            "color": [215, 220, 230],
        },
    )

    slot_normal = _add_exr(h, copper_exr, 1076.0, 422.0, 384.0, name="slot_normal", layer="normal", colorspace="Raw")
    h.run(
        "create_node",
        "annotation_text",
        "Label_Normal",
        attrs={
            "text": "NORMAL  ·  normal (Raw)",
            "translate": [1076.0, 648.0],
            "scale": [1.0, 1.0],
            "font_size": 15.0,
            "bold": True,
            "color": [168, 230, 207],
        },
    )

    slot_depth = _add_exr(
        h, copper_exr, 1492.0, 422.0, 384.0, name="slot_depth", layer="Z", colorspace="Raw", exposure=-2.5
    )
    h.run(
        "create_node",
        "annotation_text",
        "Label_Depth",
        attrs={
            "text": "Z-DEPTH  ·  Z (Raw · -2.5 EV)",
            "translate": [1492.0, 648.0],
            "scale": [1.0, 1.0],
            "font_size": 15.0,
            "bold": True,
            "color": [168, 230, 207],
        },
    )

    # Static lookdev pipeline checklist card (unticked)
    h.run(
        "create_node",
        "annotation_rect",
        "Checklist_Card",
        attrs={
            "translate": [1076.0, 720.0],
            "size": [800.0, 250.0],
            "fill_color": [30, 33, 42],
            "fill_opacity": 0.95,
            "stroke_color": [64, 70, 86],
            "thickness": 2.0,
            "corner_radius": 12.0,
        },
    )
    h.run(
        "create_node",
        "annotation_text",
        "Checklist_Text",
        attrs={
            "text": (
                "AOV COLOUR & TEMPLATE RULES\n"
                "• Colour passes (Beauty, Diffuse, Specular): Input = Auto → ACEScg\n"
                "• Data passes (Normal, Z-Depth): Input locked to Raw (no tone-map)\n"
                "• Macbeth ColorChecker: verify neutral grey ramp & ACES 2.0 primaries\n"
                "• Z-Depth slot pre-baked at -2.5 EV for vivid foreground-to-wall falloff"
            ),
            "translate": [1100.0, 742.0],
            "scale": [1.0, 1.0],
            "text_width": 752.0,
            "font_size": 16.0,
            "color": [186, 194, 210],
        },
    )
    h.run(
        "create_node",
        "annotation_text",
        "Footer_Badge",
        attrs={
            "text": "pixelRef Asset Look Dev Contact Sheet  ·  Built with Render Areas + EXR View + OCIO",
            "translate": [44.0, 1030.0],
            "scale": [1.0, 1.0],
            "font_size": 14.0,
            "color": [132, 140, 158],
        },
    )

    h.refresh()
    # Settle all leaf nodes inside the render area
    to_settle = [n for n in [
        header, "Badge_OCIO", slot_beauty, "Label_Beauty", notes,
        macbeth_node, "Macbeth_Label",
        slot_diffuse, "Label_Diffuse", slot_specular, "Label_Specular",
        slot_normal, "Label_Normal", slot_depth, "Label_Depth",
        "Checklist_Card", "Checklist_Text", "Footer_Badge",
    ]]
    h.run("backdrops.settle", to_settle)
    h.run("reorder", ["Checklist_Card"], "back")
    h.refresh()

    h.run(
        "templates.make",
        area,
        {
            slot_beauty: {"field": "Beauty", "fit": "contain", "anchor": "center", "upscale": "warn", "lock": False},
            slot_diffuse: {"field": "Diffuse", "fit": "contain", "anchor": "center", "upscale": "warn", "lock": False},
            slot_specular: {"field": "Specular", "fit": "contain", "anchor": "center", "upscale": "warn", "lock": False},
            slot_normal: {"field": "Normal", "fit": "contain", "anchor": "center", "upscale": "warn", "lock": False},
            slot_depth: {"field": "Depth", "fit": "contain", "anchor": "center", "upscale": "warn", "lock": False},
        },
        {
            header: {
                "text": "LOOKDEV REVIEW  ·  {{Asset}}  ·  {{Version}}  ·  {{Artist}}",
                "samples": {"Asset": "Copper Orb", "Version": "v003", "Artist": "Maya Lin"},
            },
            notes: "Notes",
        },
        {},
    )
    h.refresh()
    h.run("select", clear=True)
    h.run("navigation.frame_all")
    h.refresh()
    h.run("file.save_to", str(template_path))

    # --- 3. Bonus B: Dynamic AOV Grid Template Board (1920x760) ---
    h.run("file.new")
    h.refresh()
    _setup_ocio_acescg(h)

    g_area = h.run("render_area.create", 0, 0, 1920, 760, 1920, 760, title="AOV_Grid_Sheet")
    h.run("set_attr", g_area, "background", [22, 24, 30])
    h.refresh()

    g_header = h.run(
        "create_node",
        "annotation_text",
        "Grid_Header",
        attrs={
            "text": "AOV BREAKDOWN  ·  Copper Orb  ·  v003",
            "translate": [44.0, 36.0],
            "scale": [1.0, 1.0],
            "font_size": 28.0,
            "bold": True,
            "color": [248, 245, 240],
        },
    )
    h.run(
        "create_node",
        "annotation_text",
        "Grid_Sub",
        attrs={
            "text": "Dynamic AOV Grid  ·  Repeat as a grid accepts any number of AOVs with per-tile layer, colorspace & exposure",
            "translate": [44.0, 82.0],
            "scale": [1.0, 1.0],
            "font_size": 16.0,
            "color": [168, 230, 207],
        },
    )

    grid_specs = [
        ("Beauty (ACEScg)", "", "", 0.0),
        ("Diffuse (ACEScg)", "diffuse", "", 0.0),
        ("Specular (ACEScg)", "specular", "", 0.0),
        ("Normal (Raw)", "normal", "Raw", 0.0),
        ("Z-Depth (Raw -2.5 EV)", "Z", "Raw", -2.5),
    ]
    g_imgs: list[str] = []
    g_caps: list[str] = []
    for idx, (cap_text, layer, cs, exp) in enumerate(grid_specs):
        gx = 44.0 + idx * 372.0
        gy = 175.0
        img_node = _add_exr(
            h, copper_exr, gx, gy, 344.0, name=f"grid_aov_{idx + 1}", layer=layer, colorspace=cs, exposure=exp
        )
        cap_node = h.run(
            "create_node",
            "annotation_text",
            f"grid_cap_{idx + 1}",
            attrs={
                "text": cap_text,
                "translate": [gx, gy + 214.0],
                "scale": [1.0, 1.0],
                "font_size": 16.0,
                "bold": True,
                "color": [224, 228, 238],
            },
        )
        g_imgs.append(img_node)
        g_caps.append(cap_node)

    h.run(
        "create_node",
        "annotation_text",
        "Grid_Footer",
        attrs={
            "text": "Fill from aov_grid_shot.json via Load Inputs… or `python -m pixelref render wf01_aov_grid.pxref --inputs aov_grid_shot.json`",
            "translate": [44.0, 680.0],
            "scale": [1.0, 1.0],
            "font_size": 15.0,
            "color": [140, 148, 165],
        },
    )

    h.refresh()
    h.run("backdrops.settle", [g_header, "Grid_Sub", "Grid_Footer", *g_imgs, *g_caps])
    h.refresh()
    h.run(
        "templates.make",
        g_area,
        {},
        {g_header: {"text": "AOV BREAKDOWN  ·  {{Shot}}", "samples": {"Shot": "Copper Orb  ·  v003"}}},
        {"AOVs": {"nodes": g_imgs, "captions": g_caps, "fit": "contain", "anchor": "center", "upscale": "warn"}},
    )
    h.refresh()
    h.run("select", clear=True)
    h.run("navigation.frame_all")
    h.refresh()
    h.run("file.save_to", str(grid_path))

    return start_path, basic_path, template_path, grid_path


def _build_ep04(h: Any, assets: dict[str, Path], out_dir: Path = BOARDS_DIR) -> tuple[Path]:
    """Episode 4: a deliberately messy moodboard (scattered, overlapping, mixed sizes) to tidy with Arrange."""
    out_dir.mkdir(parents=True, exist_ok=True)
    messy_path = out_dir / "ep04_messy.pxref"

    h.run("file.new")
    h.refresh()
    # (node name, x, y, width, tilt): clumped, overlapping and mixed sizes, one straggler far out.
    # Tilts stay small: Arrange keeps rotation and there is no straighten-only reset.
    layout = [
        ("study_pastel_clouds", 80, 140, 620, -1.5),
        ("photo_poodle", 520, 40, 360, 1.5),
        ("study_cosy_teacup", 430, 420, 300, -1.0),
        ("photo_fennec", 980, 260, 520, 1.0),
        ("study_starry_frog", 150, 640, 380, 1.2),
        ("photo_brown_poodle", 1300, 20, 260, -1.2),
        ("mascot_pixel_cat", 760, 700, 420, -0.8),
        ("photo_red_poodle", 1420, 560, 330, 1.5),
        ("photo_tiger", 2050, 980, 560, -1.0),
    ]
    for key, x, y, width, tilt in layout:
        _add_picture(h, assets[key.removeprefix("photo_")], x, y, width, rotate=tilt)
    h.refresh()
    h.run("select", clear=True)
    h.run("navigation.frame_all")
    h.refresh()
    h.run("file.save_to", str(messy_path))
    return (messy_path,)


def _build_ep05(h: Any, assets: dict[str, Path], out_dir: Path = BOARDS_DIR) -> tuple[Path]:
    """Episode 5: a Cluedo-style mystery corkboard (Who / What / Where) for notes, arrows, doodles & redactions."""
    out_dir.mkdir(parents=True, exist_ok=True)
    study_path = out_dir / "ep05_study.pxref"
    cluedo_dir = ASSETS_DIR / "cluedo"

    h.run("file.new")
    h.refresh()

    # Left column (WHO?): Lady Scarlet & Professor Plum
    _add_picture(h, cluedo_dir / "Lady_Scarlet.png", 80, 120, 460, rotate=0.0)
    _add_picture(h, cluedo_dir / "Professor_Plum.png", 80, 560, 460, rotate=0.0)

    # Middle column (WHAT?): Brass Candlestick & Iron Wrench
    _add_picture(h, cluedo_dir / "Brass_Candlestick.png", 640, 120, 460, rotate=0.0)
    _add_picture(h, cluedo_dir / "Iron_Wrench.png", 640, 560, 460, rotate=0.0)

    # Right column (WHERE?): The Library & The Conservatory
    _add_picture(h, cluedo_dir / "The_Library.png", 1200, 120, 460, rotate=0.0)
    _add_picture(h, cluedo_dir / "The_Conservatory.png", 1200, 560, 460, rotate=0.0)

    # Unlocked protected witness tag below The Conservatory for Pixelate (X)
    h.run(
        "create_node",
        "annotation_text",
        "Witness_Tag",
        attrs={
            "text": "PROTECTED WITNESS · Clara Vance · Case 05",
            "translate": [1200.0, 935.0],
            "font_size": 19.0,
            "color": [255, 224, 138],
            "background_color": [45, 38, 56, 240],
            "padding": 10.0,
            "corner_radius": 8.0,
        },
    )

    h.refresh()
    h.run("select", clear=True)
    h.run("navigation.frame_all")
    h.refresh()
    h.run("file.save_to", str(study_path))
    return (study_path,)


def _build_ep06(h: Any, assets: dict[str, Path], out_dir: Path = BOARDS_DIR) -> tuple[Path]:
    """Episode 6: comic page prep — a 1-point perspective street alley and a front-on hero turnaround."""
    out_dir.mkdir(parents=True, exist_ok=True)
    comic_path = out_dir / "ep06_comic.pxref"
    comic_dir = ASSETS_DIR / "comic"

    h.run("file.new")
    h.refresh()

    # Left: 1-point perspective alley (840 x 630); Right: front-on hero sheet (480 x 640)
    _add_picture(h, comic_dir / "Comic_Alley.png", 80, 120, 840, rotate=0.0)
    _add_picture(h, comic_dir / "Hero_Sheet.png", 1000, 120, 480, rotate=0.0)

    h.refresh()
    h.run("select", clear=True)
    h.run("navigation.frame_all")
    h.refresh()
    h.run("file.save_to", str(comic_path))
    return (comic_path,)


def _build_ep07(h: Any, assets: dict[str, Path], out_dir: Path = BOARDS_DIR) -> tuple[Path]:
    """Episode 7: a Christmas cookie box with a board inside every tin. Five designs are finished
    sub-canvases, the gingerbread house is still loose, and the gold star cookie is in the reindeer's tin."""
    out_dir.mkdir(parents=True, exist_ok=True)
    start_path = out_dir / "ep07_cookie_start.pxref"
    hol = ASSETS_DIR / "holiday"
    ensure_cookie_assets()

    def _tag(name: str, text: str, x: float, y: float, size: float = 17.0, *, dark: bool = False) -> str:
        return h.run("create_node", "annotation_text", name, attrs={
            "text": text,
            "translate": [x, y],
            "font_size": size,
            "color": [245, 248, 252] if dark else [45, 38, 56],
            "background_color": [45, 52, 64, 235] if dark else [255, 224, 138, 245],
            "padding": 10.0,
            "corner_radius": 8.0,
        })

    h.run("file.new")
    h.refresh()

    # The finished tins, three to a row. The empty slot for the gingerbread house is the middle of the
    # framed board, which is where New Sub-canvas puts its card.
    red, green, gold, blue = [198, 66, 82], [62, 142, 104], [214, 158, 62], [74, 138, 196]
    tins = [
        ("Snowflakes", 42.0, 0.0, blue, [("holiday/Cookie_Snowflake.png", 0, 0, 440)], "Pale blue icing, silver pearls"),
        ("Fir Trees", 292.0, 0.0, green, [("holiday/Cookie_Tree.png", 0, 0, 440)], "Pistachio icing, extra sprinkles"),
        ("Baubles", 542.0, 0.0, red, [("holiday/Cookie_Bauble.png", 0, 0, 440)], "Raspberry icing, zigzag piping"),
        ("Reindeer", 42.0, 84.0, gold,
         [("holiday/Reindeer_Sticker.gif", 0, 0, 440), ("holiday/Gold_Star.png", 250, -14, 130)],
         "Reindeer: very innocent face"),
        ("Snowmen", 292.0, 84.0, blue, [("holiday/Snowman_Portrait_Final.png", 0, 0, 520)], "Marshmallow snow family"),
    ]
    for title, x, y, color, pictures, note in tins:
        card = h.run("subcanvas.add", title, x + 110.0, y + 32.0)
        h.run("set_attr", card, "color", color)
        names = [_add_picture(h, ASSETS_DIR / rel, x + px, y + py, w) for rel, px, py, w in pictures]
        h.refresh()
        # Find fits the whole tin in view: the reindeer's note sits to the left, clear of the Enter keycap.
        note_dx = -470.0 if title == "Reindeer" else 20.0
        names.append(_tag(f"{card}_Note", note, x + note_dx, y + 590.0, 20.0, dark=True))
        h.run("subcanvas.move_into", card, names)
        h.refresh()

    # Header and tonight's list (locked: they are scenery).
    garland = _add_picture(h, hol / "Fairy_Lights_Garland.gif", -40, -262, 720)
    h.run("set_attr", garland, "locked", 1)
    _add_note(h, "Box_Title", "Christmas Cookie Box  ·  one to go", 90, -126, width=560.0, scale=1.6,
              color=[255, 232, 168], bold=True)
    todo = _tag("Tonight_List", "Tonight:\n☑ Five cookie designs\n☐ The gingerbread house\n☐ Find the gold star!", 42, 323, 21.0)
    h.run("set_attr", todo, "locked", 1)

    for n, name in enumerate(("Cookie_Snowflake", "Cookie_Tree", "Cookie_Bauble")):  # a taste of what's in the tins
        cookie = h.run("image.import_image", str(hol / f"{name}.png"), [414.0 + n * 122.0, 324.0], f"Decor_{n + 1}", None, False)
        h.run("set_attr", cookie, "scale", [0.25, 0.25])
        h.run("set_attr", cookie, "locked", 1)

    # The gingerbread house, all loose. The two cat pictures stay clear of the rest (they get their own tin).
    _add_picture(h, hol / "Cabin_Sketch_WIP.png", 790, -250, 320, rotate=-3.0)
    _add_picture(h, hol / "Snow_Flicker_Ref.gif", 1075, -190, 190, rotate=4.0)
    _add_picture(h, hol / "Cat_Nap_Sketch.png", 790, 70, 200, rotate=2.0)
    _add_picture(h, hol / "Cat_Santa_Hat.png", 800, 262, 200, rotate=-3.0)
    _tag("House_Note", "Barley-sugar windows\nSugar cat needs a tiny hat\nGold star on the roof!", 1081, 40, 15.0)
    biscuits = _add_picture(h, hol / "Ref_Gingerbread_Textures.png", 1075, 200, 190, rotate=-4.0)
    h.run("rename", biscuits, "Gingerbread_Ref")

    h.refresh()
    h.run("select", clear=True)
    h.run("navigation.frame_all")
    h.refresh()
    h.run("file.save_to", str(start_path))
    return (start_path,)


def _build_wf02(h: Any, assets: dict[str, Path], out_dir: Path = BOARDS_DIR) -> tuple[Path, Path]:
    """Workflow 02: Holiday Commission Kanban & Info System (start board + blank starter template)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    start_path = out_dir / "wf02_holiday_start.pxref"
    template_path = out_dir / "wf02_kanban_template.pxref"
    hol_dir = ASSETS_DIR / "holiday"

    def _build_chrome() -> dict[str, str]:
        h.run("file.new")
        h.refresh()

        # Decorative festive header (locked animated GIFs + title banner)
        g_left = _add_picture(h, hol_dir / "Fairy_Lights_Garland.gif", 20, -145, 640)
        h.run("set_attr", g_left, "locked", 1)
        g_right = _add_picture(h, hol_dir / "Fairy_Lights_Garland.gif", 1320, -145, 640)
        h.run("set_attr", g_right, "locked", 1)
        reindeer = _add_picture(h, hol_dir / "Reindeer_Sticker.gif", 1985, -190, 215)
        h.run("set_attr", reindeer, "locked", 1)

        _add_note(
            h,
            "Studio_Title",
            "Holiday Commission Studio  ·  Dec 2026",
            690,
            -110,
            width=600.0,
            scale=1.55,
            color=[255, 232, 168],
            bold=True,
            locked=True,
        )

        # 4 locked festive Kanban columns
        cols = {}
        col_specs = [
            ("Col_Inbox",     20.0,   "1 · Inbox / Wish List",   [128, 134, 144]),
            ("Col_Painting",  575.0,  "2 · Painting Workshop",   [46, 134, 222]),
            ("Col_Waiting",   1130.0, "3 · Waiting on Client",   [166, 58, 75]),
            ("Col_Delivered", 1685.0, "4 · Wrapped & Delivered", [46, 111, 82]),
        ]
        for base_name, x, title, color in col_specs:
            bd = h.run(
                "backdrops.create",
                x, 40.0, 510.0, 1020.0,
                title=title,
                base_name=base_name,
                color=color,
                title_size=24.0,
                fill_opacity=0.22,
            )
            h.run("set_attr", bd, "locked", 1)
            cols[base_name] = bd

        dock = h.run(
            "backdrops.create",
            1130.0, 1100.0, 510.0, 275.0,
            title="Client DMs & Feedback",
            base_name="Dock_Client_DMs",
            color=[116, 94, 138],
            title_size=20.0,
            fill_opacity=0.20,
        )
        h.run("set_attr", dock, "locked", 1)
        cols["Dock_Client_DMs"] = dock
        return cols

    # 1) Build wf02_holiday_start.pxref (exact Beat 2 starting state)
    _build_chrome()

    # Supporting card 1: XMAS-05 in Inbox (Frost Slate)
    nut_img = _add_picture(h, hol_dir / "Nutcracker_Tag_Ref.png", 62, 168, 165)
    nut_note = h.run(
        "create_node",
        "annotation_text",
        "XMAS05_Note",
        attrs={
            "text": "Client: Clara\nHoliday gift-tag set\nDue: Dec 21",
            "translate": [244.0, 180.0],
            "font_size": 17.0,
            "color": [245, 248, 252],
            "background_color": [45, 52, 64, 235],
            "padding": 10.0,
            "corner_radius": 8.0,
        },
    )
    h.refresh()
    xmas05 = h.run(
        "backdrops.wrap",
        [nut_img, nut_note],
        20.0,
        "XMAS-05 · Nutcracker Gift Tags",
        base_name="Card_XMAS05",
        color=[128, 134, 144],
        title_size=18.0,
    )
    h.run("set_attr", xmas05, "tags", ["inbox"])

    # Supporting card 2: XMAS-03 in Wrapped & Delivered (Evergreen, collapsed pill)
    snow_img = _add_picture(h, hol_dir / "Snowman_Portrait_Final.png", 1720, 170, 290)
    snow_note = h.run(
        "create_node",
        "annotation_text",
        "XMAS03_Note",
        attrs={
            "text": "Delivered Dec 10\n300 DPI print PNG sent!",
            "translate": [1720.0, 400.0],
            "font_size": 16.0,
            "color": [238, 252, 244],
            "background_color": [36, 74, 56, 235],
            "padding": 8.0,
            "corner_radius": 8.0,
        },
    )
    h.refresh()
    xmas03 = h.run(
        "backdrops.wrap",
        [snow_img, snow_note],
        18.0,
        "XMAS-03 · Snowman Family Portrait",
        base_name="Card_XMAS03",
        color=[46, 111, 82],
        title_size=18.0,
    )
    h.run("set_attr", xmas03, "tags", ["done"])
    h.run("backdrops.collapse", [xmas03], True)

    # Client DM screenshot sitting cleanly inside the Client DMs dock
    _add_picture(h, hol_dir / "Client_DM_Feedback.png", 1155, 1152, 460)

    # Hero Commission loose pile (XMAS-04) scattered in lower Inbox ready to wrap with K!
    _add_picture(h, hol_dir / "Cabin_Sketch_WIP.png", 48, 500, 220, rotate=-2.0)
    _add_picture(h, hol_dir / "Snow_Flicker_Ref.gif", 282, 508, 180, rotate=1.5)
    _add_picture(h, hol_dir / "Ref_Gingerbread_Textures.png", 52, 695, 155, rotate=1.5)
    h.run(
        "create_node",
        "annotation_text",
        "XMAS04_Raw_Notes",
        attrs={
            "text": "Warmer fairy lights in windows\nTiny Santa hat on sleeping cat\nExport 300 DPI print PNG",
            "translate": [212.0, 695.0],
            "font_size": 10.8,
            "color": [45, 38, 56],
            "background_color": [255, 224, 138, 245],
            "padding": 7.0,
            "corner_radius": 8.0,
        },
    )
    h.run(
        "create_node",
        "annotation_text",
        "XMAS04_Raw_Links",
        attrs={
            "text": "Refs: https://cozyrefs.example/winter-cabin\nFile: cabin_v03.psd",
            "translate": [52.0, 880.0],
            "font_size": 14.0,
            "color": [235, 242, 255],
            "background_color": [46, 52, 68, 240],
            "padding": 9.0,
            "corner_radius": 8.0,
        },
    )

    h.refresh()
    h.run("select", clear=True)
    h.run("navigation.frame_all")
    h.refresh()
    h.run("file.save_to", str(start_path))

    # 2) Build wf02_kanban_template.pxref (clean reusable holiday starter template)
    _build_chrome()
    tmpl_note = h.run(
        "create_node",
        "annotation_text",
        "Sample_Links",
        attrs={
            "text": "Brief & Links:\n- Reference URL (Ctrl+K)\n- Project file path (Ctrl+click)",
            "translate": [68.0, 172.0],
            "font_size": 16.0,
            "color": [235, 242, 255],
            "background_color": [46, 52, 68, 240],
            "padding": 10.0,
            "corner_radius": 8.0,
        },
    )
    tmpl_chk = h.run(
        "create_node",
        "annotation_text",
        "Sample_Checklist",
        attrs={
            "text": "☐ Sketch approved\n☐ Colour pass\n☐ Export final PNG",
            "translate": [68.0, 295.0],
            "font_size": 16.0,
            "color": [45, 38, 56],
            "background_color": [255, 224, 138, 245],
            "padding": 10.0,
            "corner_radius": 8.0,
        },
    )
    h.refresh()
    sample_card = h.run(
        "backdrops.wrap",
        [tmpl_note, tmpl_chk],
        20.0,
        "SAMPLE · Duplicate Me (Ctrl+D)",
        base_name="Card_Sample",
        color=[106, 126, 148],
        title_size=18.0,
    )
    h.run("set_attr", sample_card, "tags", ["inbox"])
    h.refresh()
    h.run("select", clear=True)
    h.run("navigation.frame_all")
    h.refresh()
    h.run("file.save_to", str(template_path))

    return (start_path, template_path)


def _build_ep08(h: Any, assets: dict[str, Path], out_dir: Path = BOARDS_DIR) -> tuple[Path]:
    """Episode 8: a Storybook Character & World Mind-Map with a distant finale node."""
    out_dir.mkdir(parents=True, exist_ok=True)
    board_path = out_dir / "ep08_mindmap_start.pxref"
    hol = ASSETS_DIR / "holiday"

    h.run("file.new")
    h.refresh()

    _add_note(h, "Map_Title", "Storybook World Mind-Map", 40, -140, width=480.0, scale=1.5,
              color=[255, 224, 138], bold=True)

    # Central hero
    hero = _add_picture(h, ASSETS_DIR / "study_starry_frog.png", 360, 120, 320)
    # Supporting props & ideas around the hero
    teacup = _add_picture(h, ASSETS_DIR / "study_cosy_teacup.png", -40, 20, 240)
    clouds = _add_picture(h, ASSETS_DIR / "study_pastel_clouds.png", 820, 10, 260)
    cat = _add_picture(h, ASSETS_DIR / "mascot_pixel_cat.png", -20, 330, 220)
    ears = _add_picture(h, ASSETS_DIR / "photo_fennec.jpg", 320, 480, 240)

    # Sticky notes
    h.run("create_node", "annotation_text", "Note_Setting", attrs={
        "text": "Setting:\nCosy starlit pond\n& floating tea clouds",
        "translate": [820.0, 310.0],
        "font_size": 17.0,
        "color": [45, 38, 56],
        "background_color": [168, 230, 207, 245],
        "padding": 12.0,
        "corner_radius": 8.0,
    })
    h.run("create_node", "annotation_text", "Note_Palette", attrs={
        "text": "Mood:\nWarm lantern gold\n+ lavender sky",
        "translate": [650.0, 480.0],
        "font_size": 17.0,
        "color": [45, 38, 56],
        "background_color": [205, 180, 219, 245],
        "padding": 12.0,
        "corner_radius": 8.0,
    })
    h.run("create_node", "annotation_text", "Note_Quest", attrs={
        "text": "Story Quest:\nFind the glowing cabin\nbefore midnight!",
        "translate": [360.0, -30.0],
        "font_size": 17.0,
        "color": [45, 38, 56],
        "background_color": [255, 224, 138, 245],
        "padding": 12.0,
        "corner_radius": 8.0,
    })

    # Distant finale node far to the right, pre-linked to Hero_Frog for off-screen jump demo
    finale = _add_picture(h, hol / "Cabin_Final_Glowing.png", 2600, 110, 420)
    h.refresh()
    h.run("links.connect", hero, finale, "Link_Quest", routing="curved", color=[255, 180, 162],
          thickness=3.0, label="Journey's End")

    h.refresh()
    h.run("select", clear=True)
    h.run("navigation.frame_all")
    h.refresh()
    h.run("file.save_to", str(board_path))
    return (board_path,)


def _build_ep09(h: Any, assets: dict[str, Path], out_dir: Path = BOARDS_DIR) -> tuple[Path]:
    """Episode 9: Colour Palettes, Value Checks & Non-Destructive Effects."""
    out_dir.mkdir(parents=True, exist_ok=True)
    board_path = out_dir / "ep09_colour_start.pxref"
    hol = ASSETS_DIR / "holiday"

    h.run("file.new")
    h.refresh()

    _add_note(h, "Study_Title", "Colour & Value Study Board", 40, -110, width=480.0, scale=1.5,
              color=[255, 224, 138], bold=True)

    _add_picture(h, hol / "Cabin_Final_Glowing.png", 40, 20, 520)
    _add_picture(h, hol / "Snowman_Portrait_Final.png", 1020, 20, 360)
    _add_picture(h, ASSETS_DIR / "study_cosy_teacup.png", 1020, 420, 260)
    _add_picture(h, ASSETS_DIR / "study_pastel_clouds.png", 640, 420, 280)

    h.run("create_node", "annotation_text", "Study_Notes", attrs={
        "text": "Colour Check:\n• Extract 5 key swatches\n• Check light vs shadow values\n• Test edges & posterize",
        "translate": [40.0, 450.0],
        "font_size": 18.0,
        "color": [45, 38, 56],
        "background_color": [255, 224, 138, 245],
        "padding": 12.0,
        "corner_radius": 8.0,
    })

    h.refresh()
    h.run("select", clear=True)
    h.run("navigation.frame_all")
    h.refresh()
    h.run("file.save_to", str(board_path))
    return (board_path,)


def _build_ep10(h: Any, assets: dict[str, Path], out_dir: Path = BOARDS_DIR) -> tuple[Path]:
    """Episode 10: Sketch-to-Final Illustration Polish Board (Always-on-Top, Ghost Mode & A/B Compare)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    board_path = out_dir / "ep10_paint_start.pxref"
    hol = ASSETS_DIR / "holiday"

    h.run("file.new")
    h.refresh()

    _add_note(h, "Paint_Title", "Sketch vs. Final Polish", 40, -110, width=460.0, scale=1.5,
              color=[160, 210, 219], bold=True)

    _add_picture(h, hol / "Cabin_Sketch_WIP.png", 40, 20, 480)
    _add_picture(h, hol / "Cabin_Final_Glowing.png", 580, 20, 480)
    _add_picture(h, ASSETS_DIR / "comic" / "Hero_Sheet.png", 1120, 20, 340)

    h.run("create_node", "annotation_text", "Paint_Checklist", attrs={
        "text": "Polish Pass:\n☐ Pin board on top (Ctrl+T)\n☐ Ghost Mode trace (Ctrl+G)\n☐ A/B Wipe WIP vs Final",
        "translate": [40.0, 440.0],
        "font_size": 18.0,
        "color": [45, 38, 56],
        "background_color": [168, 230, 207, 245],
        "padding": 12.0,
        "corner_radius": 8.0,
    })

    h.refresh()
    h.run("select", clear=True)
    h.run("navigation.frame_all")
    h.refresh()
    h.run("file.save_to", str(board_path))
    return (board_path,)


def _build_ep11(h: Any, assets: dict[str, Path], out_dir: Path = BOARDS_DIR) -> tuple[Path]:
    """Episode 11: Animated GIFs, Videos, YouTube Study & 3D Reference Models."""
    out_dir.mkdir(parents=True, exist_ok=True)
    board_path = out_dir / "ep11_motion3d_start.pxref"
    hol = ASSETS_DIR / "holiday"

    h.run("file.new")
    h.refresh()

    _add_note(h, "Board_Title", "Motion, Video & 3D Study Board", 40, -110, width=540.0, scale=1.5,
              color=[255, 180, 162], bold=True)

    # Animated GIFs
    _add_picture(h, ASSETS_DIR / "photo_cat.gif", 40, 20, 340)
    _add_picture(h, hol / "Reindeer_Sticker.gif", 420, 20, 300)

    # 3D reference model (Loomis Head) — upper right, plenty of room above YouTube card
    head = h.run("model3d.create_primitive", "loomis_head", [960.0, 140.0], "Loomis_Head")
    h.run("set_attr", head, "scale", [1.35, 1.35])

    # Online video (Bob Ross YouTube study card with embedded poster) — well below Loomis_Head
    poster_path = ASSETS_DIR / "yt_lLWEXRAnQd0_poster.jpg"
    poster_bytes = poster_path.read_bytes() if poster_path.exists() else b""
    webvideos = h.session.services.get("webvideos")
    if webvideos is not None:
        yt = webvideos.create(
            "https://youtu.be/lLWEXRAnQd0?si=IDzWY_NH1wKxBeaS",
            780.0,
            560.0,
            title="Bob Ross - Joy of Painting",
            poster=poster_bytes,
        )
    else:
        yt = h.run("webvideo.add_url", "https://youtu.be/lLWEXRAnQd0?si=IDzWY_NH1wKxBeaS",
                   translate=[780.0, 560.0], title="Bob Ross - Joy of Painting")
    print("ep11 webvideo node:", yt)

    # Tips note
    h.run("create_node", "annotation_text", "Study_Tips", attrs={
        "text": "Motion & 3D Shortcuts:\n• K — Play / Pause GIF or movie\n• , / . — Step 1 frame back / forward\n• Ctrl+V — Paste YouTube or Vimeo link\n• 3D Head — Presets & Shading modes",
        "translate": [40.0, 390.0],
        "font_size": 17.0,
        "color": [45, 38, 56],
        "background_color": [255, 224, 138, 245],
        "padding": 12.0,
        "corner_radius": 8.0,
    })

    h.refresh()
    h.run("select", clear=True)
    h.run("navigation.frame_all")
    h.refresh()
    h.run("file.save_to", str(board_path))
    return (board_path,)


BUILDERS = {
    "ep01": _build_ep01,
    "ep02": _build_ep02,
    "ep03": _build_ep03,
    "ep04": _build_ep04,
    "ep05": _build_ep05,
    "ep06": _build_ep06,
    "ep07": _build_ep07,
    "ep08": _build_ep08,
    "ep09": _build_ep09,
    "ep10": _build_ep10,
    "ep11": _build_ep11,
    "wf01": _build_wf01,
    "wf02": _build_wf02,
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
    if ep_id in (None, "wf01"):
        ensure_aov_pack(force=force_assets)
    outputs: list[Path] = []
    try:
        for tid in targets:
            outputs.extend(BUILDERS[tid](h, assets, out_dir or BOARDS_DIR))
    finally:
        h.close()
    return outputs
