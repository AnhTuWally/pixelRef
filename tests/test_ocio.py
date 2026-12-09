"""Colour management (the ocio plugin): configs, displays, the EXR view through OCIO, the
settings' sources (board, preferences, $OCIO, built-in) and the Colour panel."""

from __future__ import annotations

import importlib.util
import os

from harness import APP, TMP, make, skip
from test_exr import _red, _wait_decoded, _write_exr

HAVE_OCIO = all(importlib.util.find_spec(m) is not None for m in ("PyOpenColorIO", "numpy", "OpenEXR"))


def _fresh(h):
    """The harness's app with the ocio preferences cleared (they persist between tests)."""
    api = h.service("color")
    for name in ("mode", "config", "display", "view", "look", "input", "lut", "lut_mode", "lut_space",
                 "presets", "recent_luts", "show_tags"):
        api.prefs.remove(name)
    api._prefs = None
    api.changed()
    return api


def _reference(red: float, input_space: str, view: str = "") -> int:
    """What OCIO itself makes of the test EXR's pixel (``red``, 0, 0) on the built-in config's
    default display: its 8-bit red."""
    import numpy as np
    import PyOpenColorIO as ocio

    config = ocio.Config.CreateFromFile("ocio://default")
    display = config.getDefaultDisplay()
    transform = ocio.DisplayViewTransform(src=input_space, display=display,
                                          view=view or config.getDefaultView(display))
    pixel = np.zeros((1, 1, 4), np.float32)
    pixel[..., 0] = red
    pixel[..., 3] = 1.0
    config.getProcessor(transform).getDefaultCPUProcessor().applyRGBA(pixel)
    return int(np.clip(pixel[0, 0, 0] * 255.0 + 0.5, 0, 255))


def test_ocio_is_on_by_default():
    h = make()
    try:
        api = _fresh(h)
        assert api.settings()["mode"] == "ocio", "EXRs show through OCIO unless you switch it off"
        if HAVE_OCIO:
            assert api.display() is not None, api.error
            if not os.environ.get("OCIO"):
                assert api.config_spec(api.settings()) == "ocio://default"
        else:
            assert api.display() is None and "isn't installed" in api.error, "falls back to the built-in view"
        assert h.session.run("packages.needed") == {}, "its packages are optional: never installed unasked"
        assert h.app.actions.get("ocio.install") is not None
    finally:
        _fresh(h)
        h.close()


def test_display_snapshot_from_the_builtin_config():
    if not HAVE_OCIO:
        skip("needs PyOpenColorIO, OpenEXR and numpy")
    from pixelref.builtins.ocio import config as cfg

    display = cfg.make_display(cfg.BUILTIN, "nope", "nope", "nope", "nope")
    config = display.config
    assert display.display == config.getDefaultDisplay(), "unknown names fall back to the config's defaults"
    assert display.view == config.getDefaultView(display.display)
    assert display.look == "" and display.input == ""
    assert display.input_for("ACEScg") == "ACEScg"
    assert display.input_for("nope", "") == cfg.scene_linear(config)
    raw = cfg.make_display(cfg.BUILTIN, view="Raw")
    assert raw.key != display.key
    assert raw.processor("ACEScg") is raw.processor("ACEScg"), "processors are cached"
    looks = cfg.looks(config)
    if looks:
        looked = cfg.make_display(cfg.BUILTIN, look=looks[0])
        assert looked.look == looks[0] and looked.key != display.key
        assert looked.processor("ACEScg") is not None
    try:
        cfg.load_config(str(TMP / "missing.ocio"))
        raise AssertionError("a missing config should raise")
    except ValueError as exc:
        assert "not found" in str(exc)


def test_exr_view_through_ocio():
    if not HAVE_OCIO:
        skip("needs PyOpenColorIO, OpenEXR and numpy")
    from pixelref.builtins.exr.reader import ExrReader
    from pixelref.builtins.ocio import config as cfg

    path = _write_exr("ocio_view.exr")
    display = cfg.make_display(cfg.BUILTIN, input="ACEScg")
    assert _red(ExrReader(str(path), {}, display).read()) == _reference(0.18, "ACEScg")
    raw = cfg.make_display(cfg.BUILTIN, view="Raw")
    assert _red(ExrReader(str(path), {"colorspace": "ACEScg"}, raw).read()) == 46, "Raw: the linear value as is"
    assert _red(ExrReader(str(path), {}, None).read()) == 118, "no display: the built-in sRGB curve"
    alpha = ExrReader(str(path), {"channel": "a"}, display).read()
    assert (alpha.pixel(0, 0) & 0xFFFFFF) == 0xFFFFFF, "alpha is shown raw"


def test_board_switches_to_ocio_and_back():
    if not HAVE_OCIO:
        skip("needs PyOpenColorIO, OpenEXR and numpy")
    h = make()
    try:
        api = _fresh(h)
        h.run("ocio.set", mode="builtin")
        path = _write_exr("ocio_board.exr")
        name = h.run("image.import_image", path.as_posix(), [0.0, 0.0], embed=False)
        h.refresh()
        assert _red(_wait_decoded(h, name).pixmap().toImage()) == 118
        h.run("ocio.set", mode="ocio", input="ACEScg")
        h.refresh()
        assert api.display() is not None
        assert _red(_wait_decoded(h, name).pixmap().toImage()) == _reference(0.18, "ACEScg")
        h.run("ocio.set", view="Raw")
        h.refresh()
        assert _red(_wait_decoded(h, name).pixmap().toImage()) == 46
        h.run("exr.set_view", [name], colorspace="ACES2065-1")
        assert h.attr(name, "colorspace") == "ACES2065-1"
        try:
            h.run("exr.set_view", [name], colorspace="nope")
            raise AssertionError("an unknown colour space should be refused")
        except Exception as exc:  # noqa: BLE001
            assert "no colour space" in str(exc)
        h.run("exr.reset_view", [name])
        assert "colorspace" not in h.attrs(name)
        h.run("ocio.set", mode="builtin")
        h.refresh()
        assert _red(_wait_decoded(h, name).pixmap().toImage()) == 118
        info = h.run("ocio.info")
        assert info["source"] == "preferences" and info["mode"] == "builtin"
        try:
            h.run("ocio.set", display="nope")
            raise AssertionError("an unknown display should be refused")
        except Exception as exc:  # noqa: BLE001
            assert "No display" in str(exc)
    finally:
        _fresh(h)  # later tests expect the default (built-in) view
        h.close()


def test_settings_saved_with_the_board_win_and_round_trip():
    if not HAVE_OCIO:
        skip("needs PyOpenColorIO, OpenEXR and numpy")
    h = make()
    try:
        api = _fresh(h)
        h.run("ocio.set", mode="ocio", view="Raw")
        assert h.run("ocio.save_with_board", True)
        h.run("ocio.set", input="ACEScg")  # goes to the board now
        assert api.preferences()["input"] == "", "the preferences are left alone"
        assert api.settings()["input"] == "ACEScg"
        target = TMP / "ocio_board.pxref"
        assert h.save_to(target)
        saved = h.saved_json(target)
        assert "ocio" in str(saved), "the colour settings are in the file"
        h.undo()
        assert api.settings()["input"] == "", "board changes are undoable"
        h.run("ocio.save_with_board", False)
        h.run("ocio.set", mode="builtin")
        assert h.open(target)
        assert api.saved_with_scene() and api.settings()["mode"] == "ocio"
        assert api.display() is not None and api.display().view == "Raw"
    finally:
        _fresh(h)  # later tests expect the default (built-in) view
        h.close()


def test_missing_config_falls_back_and_env_var_is_used():
    if not HAVE_OCIO:
        skip("needs PyOpenColorIO, OpenEXR and numpy")
    h = make()
    previous = os.environ.get("OCIO")
    try:
        api = _fresh(h)
        h.scene.set_plugin_data("ocio", {"mode": "ocio", "config": str(TMP / "gone" / "config.ocio")})
        api.changed()
        display = api.display()
        assert display is not None, "a board's missing config falls back instead of failing"
        assert "not found" in api.error and display.config_spec == "ocio://default"
        h.scene.set_plugin_data("ocio", None)
        os.environ["OCIO"] = "ocio://studio-config-latest"
        api._prefs = None
        api.changed()
        assert api.settings()["mode"] == "ocio", "$OCIO turns colour management on"
        assert api.display().config_spec == "ocio://studio-config-latest"
    finally:
        if previous is None:
            os.environ.pop("OCIO", None)
        else:
            os.environ["OCIO"] = previous
        h.scene.set_plugin_data("ocio", None)
        _fresh(h)
        h.close()


def test_open_a_config_file_with_the_file_dialog():
    if not HAVE_OCIO:
        skip("needs PyOpenColorIO, OpenEXR and numpy")
    import PyOpenColorIO as ocio
    from PySide6.QtWidgets import QFileDialog

    good = TMP / "picked" / "studio.ocio"
    good.parent.mkdir(parents=True, exist_ok=True)
    good.write_text(ocio.Config.CreateFromFile("ocio://default").serialize(), encoding="utf-8")
    bad = TMP / "picked" / "broken.ocio"
    bad.write_text("not: [a config", encoding="utf-8")
    h = make()
    chooser = QFileDialog.getOpenFileName
    seen: dict[str, str] = {}

    def choose(path):
        def fake(_parent, _title, folder, _filter):
            seen["folder"] = folder
            return (str(path), "") if path else ("", "")
        QFileDialog.getOpenFileName = staticmethod(fake)

    try:
        api = _fresh(h)
        choose(good)
        assert h.run("ocio.pick_config") == os.path.normpath(str(good))
        settings = api.settings()
        assert settings["mode"] == "ocio", "opening a config turns OCIO on"
        assert settings["config"] == os.path.normpath(str(good))
        assert api.display() is not None and api.display().config_spec == settings["config"]
        assert not api.error
        choose(bad)
        assert h.run("ocio.pick_config") == "", "a file that isn't a config is refused"
        assert seen["folder"] == str(good.parent), "the dialog opens next to the config in use"
        assert api.settings()["config"] == os.path.normpath(str(good)), "and the config in use is kept"
        choose(None)
        assert h.run("ocio.pick_config") == "", "cancelled"
        assert api.settings()["config"] == os.path.normpath(str(good))
        h.select([])
        APP.processEvents()
        from pixelref.builtins.ocio.ui import ColorPanel

        panel = h.inspector.findChildren(ColorPanel)[0]
        assert panel.config.currentData() == os.path.normpath(str(good)), "the panel lists the opened file"
        assert panel.browse.isVisibleTo(panel), "the Browse… button is next to the config"
    finally:
        QFileDialog.getOpenFileName = chooser
        api.prefs.remove("last_config_dir")
        _fresh(h)
        h.close()


def test_colour_panel_shows_when_nothing_is_selected():
    h = make()
    try:
        api = _fresh(h)
        h.select([])
        APP.processEvents()
        from pixelref.builtins.ocio.ui import ColorPanel

        panels = h.inspector.findChildren(ColorPanel)
        assert panels, "the Colour panel is in the empty Attribute Editor"
        panel = panels[0]
        assert panel.mode.currentData() == api.settings()["mode"]
        if HAVE_OCIO:
            panel.mode.setCurrentIndex(panel.mode.findData("ocio"))
            assert api.settings()["mode"] == "ocio"
            APP.processEvents()
            assert panel.view.count() > 1 and panel.display.count() >= 1
            panel.view.setCurrentIndex(panel.view.findData("Raw"))
            assert api.settings()["view"] == "Raw"
    finally:
        _fresh(h)  # later tests expect the default (built-in) view
        h.close()


# ---- LUTs, presets, the input colour space's source, the colour button ---------------------------------


def _write_cube(name: str, fn, size: int = 9):
    """A 3D .cube in TMP mapping (r, g, b) → fn(r, g, b) (red changes fastest)."""
    lines = [f'TITLE "{name}"', f"LUT_3D_SIZE {size}"]
    for b in range(size):
        for g in range(size):
            for r in range(size):
                out = fn(r / (size - 1), g / (size - 1), b / (size - 1))
                lines.append(" ".join(f"{max(0.0, min(1.0, v)):.6f}" for v in out))
    path = TMP / "luts" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _warm(r, g, b):
    return (r * 1.2 + 0.05, g * 0.9, b * 0.6)


def _cool(r, g, b):
    return (r * 0.5, g, b * 1.3 + 0.1)


def _lut_reference(red: float, input_space: str, lut, mode: str, lut_space: str = "") -> int:
    """OCIO's own answer, step by step: the view (or the conversion to ``lut_space``), then the LUT."""
    import numpy as np
    import PyOpenColorIO as ocio

    config = ocio.Config.CreateFromFile("ocio://default")
    pixel = np.zeros((1, 1, 4), np.float32)
    pixel[..., 0] = red
    pixel[..., 3] = 1.0
    if mode == "replace_view":
        first = ocio.ColorSpaceTransform(src=input_space, dst=lut_space)
    else:
        display = config.getDefaultDisplay()
        first = ocio.DisplayViewTransform(src=input_space, display=display, view=config.getDefaultView(display))
    config.getProcessor(first).getDefaultCPUProcessor().applyRGBA(pixel)
    ocio.ClearAllCaches()  # the file may have been edited since OCIO last read it
    file = ocio.FileTransform(src=str(lut), interpolation=ocio.INTERP_BEST)
    config.getProcessor(file).getDefaultCPUProcessor().applyRGBA(pixel)
    return int(np.clip(pixel[0, 0, 0] * 255.0 + 0.5, 0, 255))


def test_luts_after_and_instead_of_the_view():
    if not HAVE_OCIO:
        skip("needs PyOpenColorIO, OpenEXR and numpy")
    from pixelref.builtins.exr.reader import ExrReader
    from pixelref.builtins.ocio import config as cfg

    path = str(_write_exr("ocio_lut.exr"))
    warm, cool = _write_cube("warm.cube", _warm), _write_cube("cool.cube", _cool)
    plain = cfg.make_display(cfg.BUILTIN, input="ACEScg")
    after = cfg.make_display(cfg.BUILTIN, input="ACEScg", lut=str(warm))
    assert after.lut is not None and not after.lut_error and after.key != plain.key
    assert _red(ExrReader(path, {}, after).read()) == _lut_reference(0.18, "ACEScg", warm, "after_view")
    assert _red(ExrReader(path, {}, after).read()) != _red(ExrReader(path, {}, plain).read())
    instead = cfg.make_display(cfg.BUILTIN, input="ACEScg", lut=str(warm), lut_mode="replace_view",
                               lut_space="sRGB - Texture")
    assert _red(ExrReader(path, {}, instead).read()) == \
        _lut_reference(0.18, "ACEScg", warm, "replace_view", "sRGB - Texture")
    # An image can turn the board's LUT off, or use its own.
    assert _red(ExrReader(path, {"lut": "none"}, after).read()) == _red(ExrReader(path, {}, plain).read())
    assert _red(ExrReader(path, {"lut": str(cool)}, after).read()) == \
        _lut_reference(0.18, "ACEScg", cool, "after_view")
    # LUTs that can't be used are left out, with the reason.
    missing = cfg.make_display(cfg.BUILTIN, lut=str(TMP / "luts" / "gone.cube"))
    assert missing.lut is None and "not found" in missing.lut_error
    no_space = cfg.make_display(cfg.BUILTIN, lut=str(warm), lut_mode="replace_view")
    assert no_space.lut is None and "colour space" in no_space.lut_error
    broken = TMP / "luts" / "broken.cube"
    broken.write_text("LUT_3D_SIZE 2\n0 0 0\n", encoding="utf-8")
    assert cfg.make_display(cfg.BUILTIN, lut=str(broken)).lut is None
    lut, error = after.resolve_lut(str(broken))
    assert lut is None and error


def test_board_lut_commands_reload_and_old_boards():
    if not HAVE_OCIO:
        skip("needs PyOpenColorIO, OpenEXR and numpy")
    import time

    h = make()
    try:
        api = _fresh(h)
        warm = _write_cube("board_warm.cube", _warm)
        path = _write_exr("ocio_board_lut.exr")
        name = h.run("image.import_image", path.as_posix(), [0.0, 0.0], embed=False)
        h.run("ocio.set", mode="builtin")
        h.run("ocio.set", input="ACEScg", lut=str(warm))
        assert api.settings()["mode"] == "ocio", "choosing a LUT turns OCIO on"
        h.refresh()
        warm_red = _lut_reference(0.18, "ACEScg", warm, "after_view")
        assert _red(_wait_decoded(h, name).pixmap().toImage()) == warm_red
        assert h.run("ocio.info")["lut_used"] == os.path.normpath(str(warm))
        # Per image: no LUT.
        h.run("exr.set_view", [name], lut="none")
        h.refresh()
        assert _red(_wait_decoded(h, name).pixmap().toImage()) == _reference(0.18, "ACEScg")
        h.run("exr.reset_view", [name])
        assert "lut" not in h.attrs(name)
        # An edited LUT file shows after a reload.
        time.sleep(0.05)
        _write_cube("board_warm.cube", _cool)
        h.run("ocio.reload")
        h.refresh()
        assert _red(_wait_decoded(h, name).pixmap().toImage()) == _lut_reference(0.18, "ACEScg", warm, "after_view")
        assert _red(_wait_decoded(h, name).pixmap().toImage()) != warm_red
        # Refused: a missing file, a replace_view LUT without its colour space, an unknown mode.
        for kwargs, words in (({"lut": str(TMP / "luts" / "gone.cube")}, "not found"),
                              ({"lut_mode": "replace_view"}, "colour space"),
                              ({"lut_mode": "sideways"}, "lut_mode")):
            try:
                h.run("ocio.set", **kwargs)
                raise AssertionError(f"{kwargs} should be refused")
            except Exception as exc:  # noqa: BLE001
                assert words in str(exc), exc
        try:
            h.run("exr.set_view", [name], lut=str(TMP / "luts" / "gone.cube"))
            raise AssertionError("a missing LUT file should be refused")
        except Exception as exc:  # noqa: BLE001
            assert "not found" in str(exc)
        h.run("ocio.set", lut_mode="replace_view", lut_space="sRGB - Texture")
        assert api.display().lut.mode == "replace_view"
        h.run("ocio.set", lut="")
        assert api.display().lut is None
        # A board saved before LUTs existed opens with none.
        h.scene.set_plugin_data("ocio", {"mode": "ocio", "view": "Raw"})
        api.changed()
        assert api.settings()["lut"] == "" and api.settings()["lut_mode"] == "after_view"
        assert api.display() is not None and api.display().lut is None and not api.error
    finally:
        h.scene.set_plugin_data("ocio", None)
        _fresh(h)
        h.close()


def test_colour_presets():
    if not HAVE_OCIO:
        skip("needs PyOpenColorIO, OpenEXR and numpy")
    import json

    h = make()
    previous = os.environ.get("PIXELREF_COLOR_PRESETS")
    try:
        api = _fresh(h)
        names = [p["name"] for p in h.run("ocio.presets")]
        assert names[:3] == ["sRGB curve", "ACES (default view)", "Raw"]
        if not os.environ.get("OCIO"):
            assert h.run("ocio.info")["preset"] == "ACES (default view)", "the defaults match the ACES preset"
        h.run("ocio.preset_apply", "Raw")
        assert api.display().view == "Raw" and h.run("ocio.info")["preset"] == "Raw"
        h.run("ocio.preset_apply", "sRGB curve")
        assert api.settings()["mode"] == "builtin"
        assert h.run("ocio.preset_cycle") == "ACES (default view)", "cycling goes to the next one"
        assert h.run("ocio.preset_cycle", -1) == "sRGB curve"
        # A view of the config's own that no preset names: custom.
        h.run("ocio.preset_apply", "ACES (default view)")
        config = api.config()
        other = [v for v in config.getViews(api.display().display) if v not in ("Raw", api.display().view)][0]
        h.run("ocio.set", view=other)
        assert h.run("ocio.info")["preset"] == ""
        warm = _write_cube("preset_warm.cube", _warm)
        h.run("ocio.set", lut=str(warm))
        h.run("ocio.preset_save", "Warm review")
        assert h.run("ocio.info")["preset"] == "Warm review"
        h.run("ocio.preset_apply", "Raw")
        assert api.settings()["lut"] == "", "an OCIO preset without a LUT turns it off"
        h.run("ocio.preset_apply", "Warm review")
        assert api.settings()["lut"] == str(warm) and api.display().view == other
        try:
            h.run("ocio.preset_delete", "Raw")
            raise AssertionError("a built-in preset can't be deleted")
        except Exception as exc:  # noqa: BLE001
            assert "can't be deleted" in str(exc)
        h.run("ocio.preset_delete", "Warm review")
        assert "Warm review" not in [p["name"] for p in h.run("ocio.presets")]
        studio = TMP / "studio_presets.json"
        studio.write_text(json.dumps({"presets": {"Show": {"config": "ocio://default", "view": "Raw"},
                                                  "Raw": {"config": "ocio://default"}}}), encoding="utf-8")
        os.environ["PIXELREF_COLOR_PRESETS"] = str(studio)
        presets = {p["name"]: p for p in h.run("ocio.presets")}
        assert presets["Show"]["source"] == "studio" and presets["Raw"]["source"] == "studio", \
            "the studio's presets come in, and replace built-ins of the same name"
        h.run("ocio.preset_apply", "Show")
        assert api.display().view == "Raw" and h.run("ocio.info")["preset"] == "Show"
    finally:
        if previous is None:
            os.environ.pop("PIXELREF_COLOR_PRESETS", None)
        else:
            os.environ["PIXELREF_COLOR_PRESETS"] = previous
        _fresh(h)
        h.close()


def test_where_the_input_colour_space_comes_from():
    if not HAVE_OCIO:
        skip("needs PyOpenColorIO, OpenEXR and numpy")
    from pixelref.builtins.ocio import config as cfg

    display = cfg.make_display(cfg.BUILTIN)
    assert display.input_source("ACEScg", "a.exr") == ("ACEScg", "image")
    name, reason = display.input_source("", "shot.exr")
    assert name == "ACES2065-1" and reason == "rule:EXR", "the built-in config's file rule for .exr"
    assert display.input_source("", "")[1] == "scene_linear"
    boarded = cfg.make_display(cfg.BUILTIN, input="ACEScg")
    assert boarded.input_source("", "shot.exr") == ("ACEScg", "board")
    assert "EXR" in cfg.describe_source("rule:EXR") and "board" in cfg.describe_source("board")
    groups = cfg.colorspaces_by_family(display.config)
    assert sum(len(v) for v in groups.values()) == len(cfg.colorspaces(display.config))


def test_colour_button_lut_effect_and_tags():
    if not HAVE_OCIO:
        skip("needs PyOpenColorIO, OpenEXR and numpy")
    import numpy as np
    from PySide6.QtGui import QColor, QImage
    from PySide6.QtWidgets import QToolButton

    from pixelref.builtins.ocio import LUT_EFFECT, cube
    from pixelref.builtins.ocio.ui import lut_effect

    h = make()
    try:
        api = _fresh(h)
        APP.processEvents()
        buttons = [b for b in h.app.main_window().findChildren(QToolButton) if b.property("colorButton")]
        assert buttons, "every canvas tile header has the colour button"
        assert buttons[0].maximumWidth() <= 170, "it never widens the tile header"
        h.run("ocio.preset_apply", "Raw")
        assert buttons[0].text() == "Raw"
        assert "View: Raw" in buttons[0].toolTip()
        warm = _write_cube("button_warm.cube", _warm)
        h.run("ocio.set", lut=str(warm))
        assert "+LUT" in buttons[0].text() and "LUT: button_warm.cube" in buttons[0].toolTip()
        buttons[0].menu().aboutToShow.emit()
        titles = [a.text() for a in buttons[0].menu().actions()]
        assert "Raw" in titles and "Colour Settings…" in titles
        # The LUT effect: a picture's colours through the .cube, alpha kept.
        image = QImage(4, 2, QImage.Format_ARGB32)
        image.fill(QColor(200, 100, 50, 128))
        graded = lut_effect(image, {"path": str(warm)}, None)
        expected = cube.load(str(warm)).apply(np.array([[200, 100, 50]], np.float32) / 255.0)[0]
        got = graded.pixelColor(1, 1)
        assert abs(got.red() - expected[0] * 255) <= 1 and abs(got.blue() - expected[2] * 255) <= 1
        assert got.alpha() == 128
        assert lut_effect(image, {"path": str(TMP / "luts" / "gone.cube")}, None) is image, "a missing LUT: as is"
        before = LUT_EFFECT.resolved({"path": str(warm)})["_file"]
        import time

        time.sleep(0.05)
        _write_cube("button_warm.cube", _cool, size=5)
        assert LUT_EFFECT.resolved({"path": str(warm)})["_file"] != before, "an edited file changes the effect's key"
        assert "lut" in h.service("effects").types(), "the LUT effect is an effect type"
        # Colour tags: off by default, on with the switch; drawn over the canvas, never into renders.
        exr = _write_exr("ocio_tag.exr")
        name = h.run("image.import_image", exr.as_posix(), [0.0, 0.0], embed=False)
        h.refresh()
        from pixelref.builtins.ocio.ui import ColorTags

        tags = next(fn.__self__ for _order, fn in h.app.overlay_painters()
                    if isinstance(getattr(fn, "__self__", None), ColorTags))
        assert tags.text_for(name) == "", "off by default"
        assert h.run("ocio.toggle_tags") is True
        assert tags.text_for(name).startswith("ACES2065-1"), tags.text_for(name)
        h.run("exr.set_view", [name], colorspace="ACEScg")
        assert tags.text_for(name).startswith("ACEScg"), "follows the image's settings"
        h.run("ocio.toggle_tags")
    finally:
        _fresh(h)
        h.close()
