"""EXR mattes: an image's alpha built from a layer of its file (``exr.set_matte``), applied to the
linear values before the view, on screen, in render-area exports, in templates and headless."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

from harness import APP, TMP, make, skip

from pixelref.builtins.image.source import DECODER

HAVE_EXR = all(importlib.util.find_spec(m) is not None for m in ("OpenEXR", "numpy"))
GREY = 128  # the rectangle behind the image (sRGB 8-bit)


def _needs_exr() -> None:
    if not HAVE_EXR:
        skip("needs OpenEXR and numpy")


def _write_matte_exr(name: str, width: int = 1920, height: int = 1080, shift: int = 0) -> Path:
    """A render with a beauty (RGBA, premultiplied; a strip of half alpha) and a ``matte_backdrop``
    layer: red 1 on the backdrop and 0 on the "character" (a box in the middle, with soft edges),
    green 1 on a floor band at the bottom."""
    import numpy as np
    import OpenEXR

    ys, xs = np.mgrid[0:height, 0:width].astype("f")
    rgba = np.empty((height, width, 4), "f")
    rgba[..., 0] = 0.05 + 1.5 * xs / width
    rgba[..., 1] = 0.02 + 0.8 * ys / height
    rgba[..., 2] = 0.3
    rgba[..., 3] = 1.0
    rgba[:, : width // 10, 3] = 0.5  # a half-covered strip at the left
    rgba[..., :3] *= rgba[..., 3:4]
    left, right = width // 4 + shift, 3 * width // 4 + shift
    edge = np.clip(np.minimum(xs - left, right - xs) / 16.0, 0.0, 1.0)  # 0 outside → 1 inside, soft
    inside = np.where((ys > height // 5) & (ys < 4 * height // 5), edge, 0.0)
    backdrop = (1.0 - inside).astype("f")
    floor = (ys > 0.9 * height).astype("f")
    path = TMP / name
    OpenEXR.File({"compression": OpenEXR.ZIP_COMPRESSION, "type": OpenEXR.scanlineimage},
                 {"RGBA": rgba, "matte_backdrop.R": backdrop, "matte_backdrop.G": floor,
                  "matte_backdrop.B": np.zeros_like(floor)}).write(str(path))
    return path


def _read_exr(path: Path):
    import numpy as np
    import OpenEXR

    with OpenEXR.File(str(path), separate_channels=True) as exr:
        channels = exr.parts[0].channels
        beauty = np.stack([channels[c].pixels for c in "RGBA"], axis=-1).astype("f")
        matte = np.stack([channels[f"matte_backdrop.{c}"].pixels for c in "RGB"], axis=-1).astype("f")
    return beauty, matte


def _srgb(linear):
    import numpy as np

    linear = np.clip(linear, 0.0, 1.0)
    return np.where(linear <= 0.0031308, linear * 12.92, 1.055 * np.power(linear, 1.0 / 2.4) - 0.055)


def _expected_over_grey(beauty, alpha):
    """numpy's answer: the beauty's colour through the built-in sRGB view, premultiplied by
    ``alpha`` and laid over the grey rectangle (8-bit)."""
    import numpy as np

    a = beauty[..., 3:4]
    colour = np.where(a > 1e-6, beauty[..., :3] / np.where(a > 1e-6, a, 1.0), beauty[..., :3])
    premult = np.clip(_srgb(colour) * alpha[..., None] * 255.0 + 0.5, 0, 255).astype(np.uint8)
    alpha8 = np.clip(alpha * 255.0 + 0.5, 0, 255).astype(np.uint8)
    return premult + GREY * (1.0 - alpha8[..., None] / 255.0)


def _rgba_array(image):
    import numpy as np
    from PySide6.QtGui import QImage

    image = image.convertToFormat(QImage.Format_RGBA8888)
    data = np.frombuffer(image.constBits(), np.uint8, image.sizeInBytes())
    return data.reshape(image.height(), image.bytesPerLine() // 4, 4)[:, : image.width()].copy()


def make_builtin():
    """An app showing EXRs through the built-in sRGB view (numpy can check it exactly)."""
    h = make()
    if h.service("color") is not None:
        h.run("ocio.set", mode="builtin")
    return h


def _wait(h, name: str):
    item = h.item(name)
    h.view.viewport().repaint()
    APP.processEvents()
    DECODER.wait()
    APP.processEvents()
    return item


def _sheet(h, path: Path, width: int = 1920, height: int = 1080) -> tuple[str, str]:
    """A render area holding a flat grey rectangle with the EXR in front of it."""
    area = h.run("render_area.create", 0, 0, None, None, width, height, title="matte")
    grey = [GREY, GREY, GREY]
    h.create("annotation_rect", "grey", parent=area, size=[float(width), float(height)], fill_color=grey,
             fill_opacity=1.0, stroke_color=grey, translate=[0.0, 0.0])
    image = h.create("image", "beauty", parent=area, path=path.as_posix(), translate=[0.0, 0.0])
    return area, image


# ---- The maths (numpy) ---------------------------------------------------------------------------------


def test_matte_expressions_parse_or_are_refused():
    from pixelref.builtins.exr.decode import parse_matte

    assert parse_matte("r") == (0.0, (1.0, 0.0, 0.0, 0.0))
    assert parse_matte("1 - r - g") == (1.0, (-1.0, -1.0, 0.0, 0.0))
    assert parse_matte("0.3*r + 0.7g + b*0.5") == (0.0, (0.3, 0.7, 0.5, 0.0))
    for bad in ("", "rg", "x", "2*", "r**2", "1-r-", "red"):
        try:
            parse_matte(bad)
            raise AssertionError(f"{bad!r} should be refused")
        except ValueError:
            pass


def test_apply_matte_multiplies_or_replaces_premultiplied_alpha():
    if not HAVE_EXR:
        skip("needs numpy")
    import numpy as np

    from pixelref.builtins.exr.decode import apply_matte

    rgba = np.array([[[0.4, 0.2, 0.1, 0.5], [2.0, 1.0, 0.0, 1.0]]], "f")  # premultiplied
    matte = np.array([[[1.0, 0.0, 0.0, 1.0], [0.25, 0.5, 0.0, 1.0]]], "f")
    out = apply_matte(rgba, matte, "r", invert=True)
    assert np.allclose(out[0, 0], 0.0) and np.allclose(out[0, 1], rgba[0, 1] * 0.75)
    out = apply_matte(rgba, matte, "1-r-g")  # max(0, 1 - r - g)
    assert np.allclose(out[0, 0], 0.0) and np.allclose(out[0, 1], rgba[0, 1] * 0.25)
    out = apply_matte(rgba, matte, "r", mode="replace")
    assert np.allclose(out[0, 0], [0.8, 0.4, 0.2, 1.0]), "replace keeps the colour, alpha becomes the matte"
    assert np.allclose(rgba[0, 0], [0.4, 0.2, 0.1, 0.5]), "the input (a cached layer) is untouched"


def test_reader_applies_the_matte_before_the_view_and_caches_it():
    _needs_exr()
    import numpy as np

    from pixelref.builtins.exr import decode
    from pixelref.builtins.exr.reader import ExrReader

    path = _write_matte_exr("reader_matte.exr", 64, 32)
    beauty, matte = _read_exr(path)
    attrs = {"matte_layer": "matte_backdrop", "matte_channels": "r", "matte_invert": True}
    reads = decode.FLOATS.reads
    first = _rgba_array(ExrReader(str(path), attrs).read())
    expected = np.clip(beauty[..., 3] * (1.0 - matte[..., 0]), 0, 1)
    assert np.abs(first[..., 3].astype(int) - np.round(expected * 255)).max() <= 1
    ExrReader(str(path), {**attrs, "exposure": 2.0}).read()
    assert decode.FLOATS.reads == reads + 2, "beauty and matte layer read once; the view re-applies"
    plain = _rgba_array(ExrReader(str(path), {}).read())
    assert (plain[..., 3] == np.round(beauty[..., 3] * 255)).all(), "no matte: the image's own alpha"
    replaced = _rgba_array(ExrReader(str(path), {**attrs, "matte_mode": "replace"}).read())
    assert (replaced[..., 3] == np.round((1.0 - matte[..., 0]) * 255)).all()
    missing = _rgba_array(ExrReader(str(path), {**attrs, "matte_layer": "nope"}).read())
    assert (missing == plain).all(), "a missing matte layer leaves the image as it is"


# ---- Commands, files, undo ------------------------------------------------------------------------------


def test_set_matte_is_validated_sparse_undoable_and_saved():
    _needs_exr()
    h = make_builtin()
    try:
        path = _write_matte_exr("cmd_matte.exr", 64, 32)
        name = h.run("image.import_image", path.as_posix(), [0.0, 0.0], embed=False)
        h.refresh()
        assert not any(k.startswith("matte_") for k in h.attrs(name)), "nothing stored until set"
        h.run("exr.set_matte", [name], layer="matte_backdrop", invert=True)
        assert (h.attr(name, "matte_layer"), h.attr(name, "matte_channels"), h.attr(name, "matte_invert")) == \
            ("matte_backdrop", "r", True), "a layer alone mattes with its red channel"
        assert "matte_mode" not in h.attrs(name)
        h.run("exr.set_matte", [name], channels="1 -  r-g", mode="replace")
        assert h.attr(name, "matte_channels") == "1 - r-g" and h.attr(name, "matte_mode") == "replace"
        h.undo()
        assert h.attr(name, "matte_channels") == "r" and "matte_mode" not in h.attrs(name)
        for kwargs, message in (({"channels": "1-x"}, "Bad matte"), ({"mode": "add"}, "mode must be one of"),
                                ({"layer": "nope"}, "no EXR layer 'nope'")):
            try:
                h.run("exr.set_matte", [name], **kwargs)
                raise AssertionError(f"{kwargs} should be refused")
            except Exception as exc:  # noqa: BLE001
                assert message in str(exc), (message, str(exc))
        board = TMP / "matte_board.pxref"
        assert h.save_to(board)
        saved = next(n for n in h.saved_json(board)["nodes"] if n["name"] == name)["attrs"]
        assert {k: v for k, v in saved.items() if k.startswith("matte_")} == \
            {"matte_layer": "matte_backdrop", "matte_channels": "r", "matte_invert": True}
        h.run("exr.clear_matte", [name])
        assert not any(k.startswith("matte_") for k in h.attrs(name)), "cleared: sparse again"
        assert h.open(board) and h.attr(name, "matte_channels") == "r"
    finally:
        h.close()


def test_the_exr_view_section_sets_the_matte():
    _needs_exr()
    h = make_builtin()
    try:
        path = _write_matte_exr("section_matte.exr", 64, 32)
        name = h.run("image.import_image", path.as_posix(), [0.0, 0.0], embed=False)
        h.refresh()
        h.select([name])
        APP.processEvents()
        section = h.section("exr_view")
        assert [section.matte_layer.itemText(i) for i in range(section.matte_layer.count())] == \
            ["matte_backdrop", "RGBA"], "matte-like layers first"
        section.matte_layer.setCurrentIndex(1)
        assert "matte_channels" not in h.attrs(name), "looking at a layer changes nothing"
        section.matte_layer.setCurrentIndex(0)
        section.matte_buttons[0].click()
        assert h.attr(name, "matte_layer") == "matte_backdrop" and h.attr(name, "matte_channels") == "1-r"
        section.matte_mode.setCurrentIndex(1)
        assert h.attr(name, "matte_mode") == "replace"
    finally:
        h.close()


# ---- The acceptance test: a render area export against numpy ---------------------------------------------


def test_exported_render_area_shows_the_backdrop_grey_and_the_character_beauty():
    _needs_exr()
    import numpy as np
    from PySide6.QtGui import QImage

    h = make_builtin()
    try:
        path = _write_matte_exr("accept_matte.exr")
        area, image = _sheet(h, path)
        h.run("exr.set_matte", [image], layer="matte_backdrop", channels="r", invert=True)
        _wait(h, image)
        out = TMP / "accept_matte.png"
        assert h.run("render_area.export_to", area, str(out)) == [1920, 1080]
        got = _rgba_array(QImage(str(out)))[..., :3].astype(float)
        beauty, matte = _read_exr(path)
        alpha = np.clip(beauty[..., 3] * (1.0 - matte[..., 0]), 0.0, 1.0)
        expected = _expected_over_grey(beauty, alpha)
        assert np.abs(got - expected).max() <= 2, np.abs(got - expected).max()
        assert (got[10, 1000] == GREY).all(), "the backdrop shows the grey"
        centre = _expected_over_grey(beauty, np.ones_like(alpha))[540, 960]
        assert np.abs(got[540, 960] - centre).max() <= 1, "the character keeps the beauty"

        # The AOV version: alpha = a * max(0, 1 - r - g): the floor goes too.
        h.run("exr.set_matte", [image], channels="1-r-g", invert=False)
        _wait(h, image)
        h.run("render_area.export_to", area, str(out))
        got = _rgba_array(QImage(str(out)))[..., :3].astype(float)
        alpha = beauty[..., 3] * np.clip(1.0 - matte[..., 0] - matte[..., 1], 0.0, 1.0)
        assert np.abs(got - _expected_over_grey(beauty, alpha)).max() <= 2
    finally:
        h.close()


def test_the_colour_view_never_touches_the_matte():
    _needs_exr()
    import numpy as np

    h = make()  # OCIO on (the default view tone-maps the colour)
    try:
        if h.service("color") is None or not h.run("ocio.info")["available"]:
            skip("needs OpenColorIO")
        assert h.run("ocio.info")["mode"] == "ocio"
        path = _write_matte_exr("ocio_matte.exr", 64, 32)
        name = h.run("image.import_image", path.as_posix(), [0.0, 0.0], embed=False)
        h.run("exr.set_matte", [name], layer="matte_backdrop", invert=True)
        h.run("exr.set_view", [name], exposure=3.0)
        h.refresh()
        shown = _rgba_array(_wait(h, name).pixmap().toImage())
        beauty, matte = _read_exr(path)
        alpha = np.round(np.clip(beauty[..., 3] * (1.0 - matte[..., 0]), 0, 1) * 255)
        assert np.abs(shown[..., 3].astype(int) - alpha).max() <= 1
    finally:
        h.close()


# ---- Templates and headless rendering ----------------------------------------------------------------------


def test_a_template_field_keeps_its_matte_and_inputs_override_it():
    _needs_exr()
    h = make_builtin()
    try:
        first, second = _write_matte_exr("tpl_a.exr", 64, 32), _write_matte_exr("tpl_b.exr", 64, 32, shift=4)
        area, image = _sheet(h, first, 64, 32)
        h.run("exr.set_matte", [image], layer="matte_backdrop", invert=True)
        h.run("templates.make", area, {image: "Plate"}, {})
        assert h.attr(image, "tpl_view") == {"matte_layer": "matte_backdrop", "matte_channels": "r",
                                             "matte_invert": True}
        h.run("templates.fill", {"Plate": second.as_posix()})
        assert (h.attr(image, "matte_layer"), h.attr(image, "matte_invert")) == ("matte_backdrop", True), \
            "a replaced image keeps the slot's matte"
        h.run("templates.fill", {"Plate": {"image": second.as_posix(), "matte_channels": "1-r-g",
                                           "matte_invert": False, "matte_mode": "replace"}})
        assert (h.attr(image, "matte_channels"), h.attr(image, "matte_mode")) == ("1-r-g", "replace")
        assert not h.attr(image, "matte_invert")
        assert h.attr(image, "tpl_resolved")["sources"]["matte_channels"] == "inputs"
        for bad, message in (({"matte_channels": "r+"}, "Plate.matte_channels"),
                             ({"matte_mode": "add"}, "Plate.matte_mode: 'add' is not one of"),
                             ({"matte_invert": "yes"}, "Plate.matte_invert: expected true or false")):
            try:
                h.run("templates.fill", {"Plate": {"image": second.as_posix(), **bad}})
                raise AssertionError(f"{bad} should fail")
            except Exception as exc:  # noqa: BLE001
                assert message in str(exc), (message, str(exc))
    finally:
        h.close()


def test_pixelref_render_applies_the_matte_headless():
    _needs_exr()
    import numpy as np
    from PySide6.QtGui import QImage

    h = make_builtin()
    board = TMP / "render_matte" / "board.pxref"
    board.parent.mkdir(exist_ok=True)
    try:
        plate = _write_matte_exr("render_plate.exr", 320, 180)
        area, image = _sheet(h, plate, 320, 180)
        h.run("exr.set_matte", [image], layer="matte_backdrop", invert=True)
        h.run("templates.make", area, {image: "Plate"}, {})
        assert h.save_to(board)
    finally:
        h.close()
    inputs = board.parent / "shot.json"
    inputs.write_text(json.dumps({"Plate": {"image": plate.as_posix(), "matte_channels": "1-r-g",
                                            "matte_invert": False}}))
    repo = Path(__file__).resolve().parents[1]
    done = subprocess.run([sys.executable, "-m", "pixelref", "render", str(board), "--inputs", str(inputs),
                           "--out", str(board.parent / "out")],
                          cwd=repo, capture_output=True, text=True, timeout=180,
                          env={**os.environ, "QT_QPA_PLATFORM": "offscreen"})
    assert done.returncode == 0, done.stderr
    got = _rgba_array(QImage(str(board.parent / "out" / "shot.png")))[..., :3].astype(float)
    beauty, matte = _read_exr(plate)
    assert (got[5, 160] == GREY).all(), "the backdrop is transparent headless too"
    assert (got[170, 160] == GREY).all(), "and the floor (the inputs' 1-r-g)"
    alpha = beauty[..., 3] * np.clip(1.0 - matte[..., 0] - matte[..., 1], 0.0, 1.0)
    covered = alpha > 0.99
    assert covered.any() and (np.abs(got - GREY).max(axis=-1)[covered] > 0).mean() > 0.9, \
        "the character shows the beauty"


# ---- Making transparent by clicking (thumbnails and the pick tool) ----------------------------------------


def test_removal_sets_map_to_and_from_matte_expressions():
    from pixelref.builtins.exr import matte

    assert matte.expression_for(["g", "r"]) == "1-r-g" and matte.expression_for([]) == ""
    assert matte.removed("1-r-g") == {"r", "g"} and matte.removed("") == frozenset()
    assert matte.removed("r", invert=True) == {"r"}, "the first version's inverted r is a removal too"
    assert matte.removed("0.5*r") is None and matte.removed("r") is None, "anything else is custom"
    assert matte.describe("matte_backdrop", {"g", "r"}) == "matte_backdrop red and green"
    assert [matte.matte_score(n) < 99 for n in ("matte_backdrop", "albedo", "spec/holdout", "normal")] == \
        [True, False, True, False]


def test_picking_finds_the_matte_under_a_pixel_and_never_the_aovs():
    _needs_exr()
    from pixelref.builtins.exr import decode, matte

    path = _write_matte_exr("pick_matte.exr", 64, 32)
    info = decode.info_of(str(path))
    assert matte.default_layer(info) == "matte_backdrop"
    assert matte.pick(str(path), info, 2, 2) == ("matte_backdrop", "r"), "the backdrop"
    floor = matte.picks(str(path), info, 32, 31)
    assert floor == [("matte_backdrop", "r"), ("matte_backdrop", "g")], "the floor is inside the backdrop"
    assert matte.pick(str(path), info, 32, 31, "matte_backdrop", {"r"}) == ("matte_backdrop", "g"), \
        "a click goes on to the matte not yet transparent"
    assert matte.pick(str(path), info, 32, 31, "matte_backdrop", {"r", "g"}, restore=True) == \
        ("matte_backdrop", "r"), "Shift+click brings back the strongest one that is"
    assert matte.pick(str(path), info, 32, 16) is None, "the character: no matte there"


def test_make_transparent_and_toggle_build_the_matte_and_undo():
    _needs_exr()
    h = make_builtin()
    try:
        path = _write_matte_exr("toggle_matte.exr", 64, 32)
        name = h.run("image.import_image", path.as_posix(), [0.0, 0.0], embed=False)
        h.run("exr.make_transparent", name, "matte_backdrop", ["r", "g"])
        assert (h.attr(name, "matte_layer"), h.attr(name, "matte_channels")) == ("matte_backdrop", "1-r-g")
        h.run("exr.toggle_transparent", name, "matte_backdrop", "r")
        assert h.attr(name, "matte_channels") == "1-g"
        h.run("exr.toggle_transparent", name, "matte_backdrop", "g", False)
        assert "matte_channels" not in h.attrs(name) and "matte_layer" not in h.attrs(name), "opaque: sparse"
        h.undo()
        assert h.attr(name, "matte_channels") == "1-g"
        try:
            h.run("exr.make_transparent", name, "matte_backdrop", "rx")
            raise AssertionError("an unknown channel should be refused")
        except Exception as exc:  # noqa: BLE001
            assert "r, g, b, a" in str(exc)
    finally:
        h.close()


def test_the_section_shows_matte_channels_as_pictures_to_click():
    _needs_exr()
    h = make_builtin()
    try:
        path = _write_matte_exr("thumbs_matte.exr", 64, 32)
        name = h.run("image.import_image", path.as_posix(), [0.0, 0.0], embed=False)
        h.refresh()
        h.select([name])
        APP.processEvents()
        section = h.section("exr_view")
        assert section.matte_layer.currentData() == "matte_backdrop", "the likeliest matte layer is offered"
        shown = [b.role for b in section.matte_buttons if not b.isHidden()]
        assert shown == ["r", "g", "b"] and not section.matte_channels.isVisible()
        section.matte_buttons[0].click()
        assert h.attr(name, "matte_channels") == "1-r" and h.attr(name, "matte_layer") == "matte_backdrop"
        APP.processEvents()
        assert section.matte_buttons[0].isChecked() and "matte_backdrop red" in section.matte_summary.text()
        section.matte_buttons[1].click()
        assert h.attr(name, "matte_channels") == "1-r-g"
        h.run("exr.set_matte", [name], channels="0.5*r")
        APP.processEvents()
        assert "Custom matte" in section.matte_summary.text() and section.advanced.isChecked()
    finally:
        h.close()


def test_the_pick_tool_makes_what_is_clicked_transparent():
    _needs_exr()
    from PySide6.QtCore import Qt

    h = make_builtin()
    try:
        path = _write_matte_exr("tool_matte.exr", 400, 200)
        name = h.create("image", "plate", path=path.as_posix(), translate=[0.0, 0.0])
        h.select([name])
        h.run("exr.start_make_transparent")
        assert h.tool() == "exr.matte_pick"
        tool = h.app.tools.active
        h.click(h.vp(200, 100))  # the character
        assert "matte_channels" not in h.attrs(name), "nothing to remove on the character"
        h.click(h.vp(10, 10))  # the backdrop
        assert (h.attr(name, "matte_layer"), h.attr(name, "matte_channels")) == ("matte_backdrop", "1-r")
        h.click(h.vp(200, 195))  # the floor
        assert h.attr(name, "matte_channels") == "1-r-g"
        h.click(h.vp(10, 10), Qt.ShiftModifier)  # bring the backdrop back
        assert h.attr(name, "matte_channels") == "1-g"
        assert tool.under is not None and tool.under[1:3] == ("matte_backdrop", "r")
    finally:
        h.close()
