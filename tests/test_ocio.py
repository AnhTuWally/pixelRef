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
                 "apply_view_to", "lut_on_display", "presets", "recent_luts", "show_tags", "rules", "context"):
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
    assert display.input_source("ACES2065-1", "a.exr") == ("ACES2065-1", "image")
    # The built-in configs' rule maps every .exr to ACES2065-1; renders are ACEScg, so it's skipped.
    assert display.input_source("", "shot.exr") == ("ACEScg", "render")
    assert "scene_linear" in cfg.describe_source("render")
    assert display.input_source("", "")[1] == "scene_linear"
    boarded = cfg.make_display(cfg.BUILTIN, input="Linear Rec.709 (sRGB)")
    assert boarded.input_source("", "shot.exr") == ("Linear Rec.709 (sRGB)", "board")
    ruled = cfg.make_display(cfg.BUILTIN, input="Linear Rec.709 (sRGB)",
                             rules=[{"pattern": "*.exr", "colorspace": "ACES2065-1"}])
    assert ruled.input_source("", "shot.exr") == ("ACES2065-1", "board_rule:*.exr"), "a board rule brings AP0 back"
    assert "EXR" in cfg.describe_source("rule:EXR") and "board" in cfg.describe_source("board")
    groups = cfg.colorspaces_by_family(display.config)
    assert sum(len(v) for v in groups.values()) == len(cfg.colorspaces(display.config))


STUDIO_CONFIG = """ocio_profile_version: 2
roles: {default: lin, scene_linear: lin}
file_rules:
  - !<Rule> {name: Plates, colorspace: plog, pattern: "*_plog*", extension: "*"}
  - !<Rule> {name: Renders, colorspace: lin2, pattern: "*", extension: "exr"}
  - !<Rule> {name: Default, colorspace: lin}
displays:
  srgb:
    - !<View> {name: show, colorspace: out, looks: showlook}
    - !<View> {name: plain, colorspace: out}
    - !<View> {name: either, colorspace: out, looks: "showlook | other"}
looks:
  - !<Look> {name: showlook, process_space: lin, transform: !<ExponentTransform> {value: [2, 2, 2, 1]}}
  - !<Look> {name: other, process_space: lin, transform: !<MatrixTransform> {matrix: [2, 0, 0, 0, 0, 2, 0, 0, 0, 0, 2, 0, 0, 0, 0, 1]}}
colorspaces:
  - !<ColorSpace> {name: lin}
  - !<ColorSpace> {name: lin2, to_scene_reference: !<MatrixTransform> {matrix: [0.5, 0, 0, 0, 0, 0.5, 0, 0, 0, 0, 0.5, 0, 0, 0, 0, 1]}}
  - !<ColorSpace> {name: plog, to_scene_reference: !<LogAffineTransform> {base: 2, log_side_slope: [0.1, 0.1, 0.1], log_side_offset: [0.5, 0.5, 0.5], direction: inverse}}
  - !<ColorSpace> {name: out}
"""


def _studio_config() -> str:
    """A small studio config (a file, so its rules are always followed): file rules for plates
    (``*_plog*`` → a log space) and EXRs (→ ``lin2``), and a view that carries a show look."""
    path = TMP / "ocio" / "studio.ocio"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(STUDIO_CONFIG, encoding="utf-8")
    return path.as_posix()


def test_config_file_rules_beat_the_board_default_for_every_format():
    """One order for EXRs and the images Qt reads: own, board rule, config file rule, board
    default. A studio config's .exr rule is followed (only the built-in configs' is skipped)."""
    if not HAVE_OCIO:
        skip("needs PyOpenColorIO, OpenEXR and numpy")
    from pixelref.builtins.ocio import config as cfg

    spec = _studio_config()
    display = cfg.make_display(spec, input="lin")
    assert display.input_source("", "/s/beauty.exr") == ("lin2", "rule:Renders"), "a studio .exr rule is followed"
    assert display.input_source("", "/s/a_plog.dpx") == ("plog", "rule:Plates")
    assert display.image_input("", "/s/a_plog.tif", {"float": True}) == ("plog", "rule:Plates")
    # Only the catch-all Default rule matches: the board default.
    assert display.input_source("", "/s/a.dpx") == ("lin", "board")
    assert display.image_input("", "/s/a.tif", {"float": True}) == ("lin", "board")
    ruled = cfg.make_display(spec, input="lin", rules=[{"pattern": "*.exr", "colorspace": "plog"}])
    assert ruled.input_source("", "/s/beauty.exr") == ("plog", "board_rule:*.exr"), "board rules come first"
    assert display.input_source("lin", "/s/beauty.exr") == ("lin", "image"), "the image's own wins"


def test_a_look_goes_on_top_of_the_views_own_looks():
    """OCIO's looks override replaces a view's looks; the board's look is added after them."""
    if not HAVE_OCIO:
        skip("needs PyOpenColorIO, OpenEXR and numpy")
    from pixelref.builtins.ocio import config as cfg

    spec = _studio_config()
    config = cfg.load_config(spec)
    assert cfg.combined_looks(config, "srgb", "show", "other") == "showlook, other"
    assert cfg.combined_looks(config, "srgb", "show", "showlook") == "showlook", "not twice"
    assert cfg.combined_looks(config, "srgb", "plain", "other") == "other"
    assert cfg.combined_looks(config, "srgb", "either", "other") == "showlook, other | other"

    def shown(view: str, look: str = "") -> float:
        return cfg.make_display(spec, "srgb", view, look=look).processor("lin", None).applyRGB([0.25] * 3)[0]

    assert abs(shown("show") - 0.0625) < 1e-4, "the view's show look squares"
    assert abs(shown("show", "other") - 0.125) < 1e-4, "show look, then the board's look (×2)"
    assert abs(shown("plain", "other") - 0.5) < 1e-4


def test_hdr_displays_are_marked_and_warned_about():
    """The board is drawn SDR: HDR displays (PQ, EDR) come last, marked, with a warning."""
    if not HAVE_OCIO:
        skip("needs PyOpenColorIO, OpenEXR and numpy")
    from pixelref.builtins.ocio import config as cfg
    from pixelref.builtins.ocio.ui import ColorPanel, button_parts, chain_text

    config = cfg.load_config(cfg.BUILTIN)
    ordered = cfg.displays_sdr_first(config)
    hdr = [name for name, is_hdr in ordered if is_hdr]
    assert sorted(hdr) == ["Display P3 HDR - Display", "Rec.2100-PQ - Display", "ST2084-P3-D65 - Display"], hdr
    assert [is_hdr for _n, is_hdr in ordered] == sorted(is_hdr for _n, is_hdr in ordered), "SDR first"
    assert len(ordered) == len(cfg.displays(config))
    assert not cfg.is_hdr_display(cfg.load_config(_studio_config()), "srgb"), "no encoding: SDR"
    h = make()
    try:
        api = _fresh(h)
        assert h.run("ocio.info")["hdr_display"] is False
        assert "HDR" not in button_parts(api)[1]
        h.run("ocio.set", display="Rec.2100-PQ - Display")
        assert h.run("ocio.info")["hdr_display"] is True
        assert " HDR" in button_parts(api)[1], button_parts(api)
        assert "HDR screen" in chain_text(api), chain_text(api)
        h.select([])
        APP.processEvents()
        panel = h.inspector.findChildren(ColorPanel)[0]
        panel.refresh()
        assert "HDR screen" in panel.status.text(), panel.status.text()
        labels = [panel.display.itemText(i) for i in range(panel.display.count())]
        assert "Rec.2100-PQ - Display (HDR)" in labels and "sRGB - Display" in labels, labels
        assert panel.display.currentData() == "Rec.2100-PQ - Display"
        h.run("ocio.set", display="sRGB - Display")
        panel.refresh()
        assert "HDR" not in panel.status.text()
    finally:
        _fresh(h)
        h.close()


def test_baked_luts_match_the_transform_and_luma_follows_the_primaries():
    if not HAVE_OCIO:
        skip("needs PyOpenColorIO, OpenEXR and numpy")
    import numpy as np
    import PyOpenColorIO as ocio

    from pixelref.builtins.ocio import config as cfg

    display = cfg.make_display(cfg.BUILTIN)
    config = display.config
    proc = config.getProcessor(ocio.DisplayViewTransform(src="sRGB Encoded Rec.709 (sRGB)",
                                                         display=display.display, view=display.view))
    # On the grid points the baked LUT is the transform exactly (the setData order is right).
    steps = np.linspace(0.0, 1.0, cfg.BAKE_SIZE, dtype=np.float32)[::8]
    r, g, b = np.meshgrid(steps, steps, steps, indexing="ij")
    points = np.ascontiguousarray(np.stack([r.ravel(), g.ravel(), b.ravel()], 1).reshape(1, -1, 3))
    want, got = points.copy(), points.copy()
    proc.getDefaultCPUProcessor().applyRGB(want)
    cfg.bake(proc).getDefaultCPUProcessor().applyRGB(got)
    assert np.abs(want - got).max() < 1e-5, np.abs(want - got).max()
    # Luma weights from the space's primaries, not the config's one set of coefficients.
    assert list(np.round(display.luma_coefs(), 4)) == [0.2722, 0.6741, 0.0537], "ACEScg (AP1)"
    assert list(np.round(display.luma_coefs("ACES2065-1"), 4)) == [0.344, 0.7282, -0.0721], "AP0"
    assert list(np.round(display.luma_coefs("ACEScct"), 4)) == [0.2126, 0.7152, 0.0722], "log: the config's"
    studio = cfg.make_display(_studio_config())
    assert studio.luma_coefs("lin") == cfg.default_luma(studio.config), "no aces_interchange role"


def test_exposure_scales_light_even_for_log_tagged_images():
    """A float image tagged with a log space is taken to scene_linear once (kept so), so exposure
    doubles light, not log codes; switching between log spaces reads nothing from disk."""
    if not HAVE_OCIO:
        skip("needs PyOpenColorIO, OpenEXR and numpy")
    import numpy as np
    import PyOpenColorIO as ocio

    from pixelref.builtins.exr import decode

    cct = (0.4135884, 0.35, 0.3)  # ACEScct: 0.4136 is 0.18 linear
    path = _uniform_pfm("log_tagged.pfm", cct)
    h = make()
    try:
        api = _fresh(h)
        name = h.run("image.import_image", path.as_posix(), [0.0, 0.0], embed=False)
        h.run("exr.set_view", [name], colorspace="ACEScct", exposure=1.0)
        config = api.display().config

        def expected(space: str, stops: float) -> list[int]:
            pixel = np.array([[list(cct)]], np.float32)
            to_linear = config.getProcessor(ocio.ColorSpaceTransform(src=space, dst="ACEScg"))
            to_linear.getDefaultCPUProcessor().applyRGB(pixel)
            pixel *= 2.0 ** stops
            api.display().processor("ACEScg", None).applyRGB(pixel)
            return [int(v) for v in np.clip(pixel[0, 0] * 255.0 + 0.5, 0, 255)]

        got = _pixels(_shown(h, name).pixmap().toImage())[12, 24, :3].tolist()
        assert all(abs(a - b) <= 1 for a, b in zip(got, expected("ACEScct", 1.0))), (got, expected("ACEScct", 1.0))
        # The picker still reads the value the file stores (log), in the image's colour space.
        found = h.run("ocio.sample", name, 3, 4)
        assert found["space"] == "ACEScct" and abs(found["value"][0] - cct[0]) < 1e-4, found
        assert abs(found["linear"][0] - 0.18) < 2e-3, found
        # Another log space: converted again from the kept stored pixels, no file read.
        reads = decode.FLOATS.reads
        h.run("exr.set_view", [name], colorspace="ACEScc")
        got = _pixels(_shown(h, name).pixmap().toImage())[12, 24, :3].tolist()
        assert decode.FLOATS.reads == reads, "switching log spaces reads nothing"
        assert all(abs(a - b) <= 1 for a, b in zip(got, expected("ACEScc", 1.0))), got
        # A linear space: exposure as before.
        h.run("exr.set_view", [name], colorspace="ACEScg")
        got = _pixels(_shown(h, name).pixmap().toImage())[12, 24, :3].tolist()
        assert all(abs(a - b) <= 1 for a, b in zip(got, expected("ACEScg", 1.0))), got
    finally:
        _fresh(h)
        h.close()


def test_raw_film_frames_pass_through_untouched():
    """A DPX set to Raw (data) is read as code values and shown as they are: no curve, no view."""
    if not HAVE_OCIO:
        skip("needs PyOpenColorIO, OpenEXR and numpy")
    import numpy as np

    from pixelref.builtins.exr import formats

    code = np.zeros((24, 48, 3), np.int64)
    code[...] = np.linspace(95, 900, 48).astype(int)[None, :, None]
    path = TMP / "hdr" / "plate_raw.dpx"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(formats.write_dpx(code))
    h = make()
    try:
        _fresh(h)
        name = h.run("image.import_image", path.as_posix(), [0.0, 0.0], embed=False)
        h.run("exr.set_view", [name], colorspace="Raw")
        got = _pixels(_shown(h, name).pixmap().toImage())[..., :3]
        want = np.clip(code / 1023.0 * 255.0 + 0.5, 0, 255).astype(np.int16)
        assert np.abs(got - want).max() <= 1, np.abs(got - want).max()
    finally:
        _fresh(h)
        h.close()


def test_log_plates_reach_ocio_as_code_values():
    """A DPX whose input colour space is an encoding (ACEScct here) goes to OCIO as its code
    values, not through the Cineon curve first; a linear input space still gets the curve."""
    if not HAVE_OCIO:
        skip("needs PyOpenColorIO, OpenEXR and numpy")
    import numpy as np

    from pixelref.builtins.exr import formats

    code = np.zeros((24, 48, 3), np.int64)
    code[...] = np.linspace(95, 900, 48).astype(int)[None, :, None]
    path = TMP / "hdr" / "plate_cct.dpx"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(formats.write_dpx(code))
    raw = formats.read(path.read_bytes(), encoded=True)
    assert np.allclose(raw[..., :3], code / 1023.0, atol=1e-6) and np.all(raw[..., 3] == 1.0)
    h = make()
    try:
        api = _fresh(h)
        name = h.run("image.import_image", path.as_posix(), [0.0, 0.0], embed=False)
        h.refresh()
        found = h.run("ocio.image_color", name)
        assert found["input"] == "Linear Rec.709 (sRGB)" and "Cineon curve undone first" in found["text"], found
        h.run("exr.set_view", [name], colorspace="ACEScct")
        found = h.run("ocio.image_color", name)
        assert found["input"] == "ACEScct" and "code values to OCIO" in found["text"], found["text"]
        # What OCIO itself makes of the code values, straight from ACEScct through the view.
        want = np.ascontiguousarray(raw.copy())
        api.display().processor("ACEScct", None).applyRGBA(want)
        want = np.clip(want * 255.0 + 0.5, 0, 255).astype(np.int16)
        want[..., 3] = 255
        got = _pixels(_shown(h, name).pixmap().toImage())
        assert _opaque_diff(got, want) <= 1, _opaque_diff(got, want)
        # The picker reads the stored code value; its linear value is OCIO's.
        sample = h.run("ocio.sample", name, 47, 0)
        assert sample["space"] == "ACEScct" and abs(sample["value"][0] - 900 / 1023) < 1e-4, sample
        # A linear input space: the Cineon curve first, as before.
        h.run("exr.set_view", [name], colorspace="ACEScg")
        assert "Cineon curve undone first" in h.run("ocio.image_color", name)["text"]
    finally:
        _fresh(h)
        h.close()


def test_lut_effect_reads_luts_as_board_luts_do():
    """The LUT effect goes through OCIO (every format it reads, tetrahedral: the same pixels as a
    board LUT), and falls back to pixelRef's .cube reader for the cubes OCIO refuses."""
    if not HAVE_OCIO:
        skip("needs PyOpenColorIO, OpenEXR and numpy")
    import numpy as np
    import PyOpenColorIO as ocio
    from PySide6.QtGui import QColor, QImage

    from pixelref.builtins.ocio import cube
    from pixelref.builtins.ocio.ui import effect_lut, lut_effect

    folder = TMP / "luts"
    folder.mkdir(parents=True, exist_ok=True)
    spi = folder / "square.spi1d"  # a format only OCIO reads
    spi.write_text("Version 1\nFrom 0.0 1.0\nLength 256\nComponents 1\n{\n"
                   + "\n".join(f"{(i / 255) ** 2}" for i in range(256)) + "\n}\n", encoding="utf-8")
    shaped = folder / "shaped.cube"  # Resolve: 1D shaper then 3D
    rows3 = "\n".join(f"{(r / 16) ** 2} {(g / 16) ** 2} {(b / 16) ** 2}"
                      for b in range(17) for g in range(17) for r in range(17))
    shaped.write_text("LUT_1D_SIZE 64\nLUT_3D_SIZE 17\n" + "\n".join(f"{(i / 63) ** 0.5} " * 3 for i in range(64))
                      + "\n" + rows3 + "\n", encoding="utf-8")
    video = folder / "video.cube"  # OCIO refuses LUT_IN_VIDEO_RANGE
    video.write_text("LUT_3D_SIZE 17\nLUT_IN_VIDEO_RANGE\n" + rows3 + "\n", encoding="utf-8")
    rgb = np.array([[0.2, 0.5, 0.9], [0.05, 0.3, 0.7]], np.float32)
    for path in (spi, shaped):
        want = rgb.copy()
        ocio.Config.CreateRaw().getProcessor(ocio.FileTransform(src=str(path), interpolation=ocio.INTERP_BEST)
                                             ).getDefaultCPUProcessor().applyRGB(want)
        assert np.allclose(effect_lut(str(path))(rgb), want, atol=1e-6), path.name
    assert np.allclose(effect_lut(str(video))(rgb), cube.load(str(video)).apply(rgb), atol=1e-6), "the fallback"
    image = QImage(4, 2, QImage.Format_ARGB32)
    image.fill(QColor(200, 100, 50, 128))
    got = lut_effect(image, {"path": str(spi)}, None).pixelColor(1, 1)
    assert abs(got.red() - round((200 / 255) ** 2 * 255)) <= 1 and got.alpha() == 128, got.getRgb()
    try:
        effect_lut(str(folder / "nonsense.3dl"))
        raise AssertionError("a missing LUT should raise")
    except ValueError as exc:
        assert "not found" in str(exc)


def test_grade_fields_are_folded_until_wanted():
    if not HAVE_OCIO:
        skip("needs PyOpenColorIO, OpenEXR and numpy")
    h = make()
    try:
        _fresh(h)
        h.add_image("Plain", 0, 0)
        h.add_image("Graded", 300, 0)
        h.run("ocio.set_grade", ["Graded"], slope=[1.2, 1.0, 1.0])
        h.select(["Plain"])
        rows = h.section("image_color").grade
        rows.ui.settings.remove("grade_open")

        def open_() -> bool:
            return all(rows.form.isRowVisible(row) for row in rows.rows)

        h.select([])
        h.select(["Plain"])
        assert rows.form.isRowVisible(rows.heading) and not open_()
        h.select(["Graded"])
        assert open_(), "it has a grade: show it"
        rows.heading.click()
        assert not open_() and "on" in rows.heading.text(), "folded, but it says there is one"
        h.select(["Plain"])
        assert not open_()
        h.run("ocio.set_grade", ["Plain"], sat=0.5)
        h.refresh()
        assert open_(), "it got a grade"
        h.run("ocio.clear_grade", ["Plain"])
        h.refresh()
        assert open_(), "never folds under the cursor"
        h.select(["Graded"])
        h.select(["Plain"])
        assert not open_()
        rows.heading.click()
        h.select(["Graded"])
        h.select(["Plain"])
        assert open_(), "the user's choice stays"
    finally:
        h.section("image_color").grade.ui.settings.remove("grade_open")
        h.close()


def test_colour_button_lut_effect_and_tags():
    if not HAVE_OCIO:
        skip("needs PyOpenColorIO, OpenEXR and numpy")
    import numpy as np
    from PySide6.QtCore import QEvent, QPoint
    from PySide6.QtGui import QColor, QHelpEvent, QImage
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

        def tip() -> str:  # worked out when it is about to show
            APP.sendEvent(buttons[0], QHelpEvent(QEvent.ToolTip, QPoint(2, 2), QPoint(2, 2)))
            return buttons[0].toolTip()

        assert "View: Raw" in tip()
        warm = _write_cube("button_warm.cube", _warm)
        h.run("ocio.set", lut=str(warm))
        assert "+LUT" in buttons[0].text() and "LUT: button_warm.cube" in tip()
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
        assert tags.text_for(name).startswith("ACEScg"), tags.text_for(name)
        h.run("exr.set_view", [name], colorspace="ACES2065-1")
        assert tags.text_for(name).startswith("ACES2065-1"), "follows the image's settings"
        h.run("ocio.toggle_tags")
    finally:
        _fresh(h)
        h.close()


# ---- Every image: colour roles (scene / display) --------------------------------------------------


BAKED = 2  # 8/16-bit pixels go through a baked 3D LUT: within 2 levels of OCIO's exact transform


def _shown(h, name: str):
    """The item of ``name`` once the canvas caught up with the last change, decoded."""
    h.refresh()  # the canvas rebuilds items whose attributes or colour keys changed
    return _wait_decoded(h, name)


def _write_picture(name: str, fmt: str = "PNG", deep: bool = False):
    """A 48×24 picture with a colour ramp and a half-transparent corner, saved under TMP."""
    from PySide6.QtGui import QColor, QImage

    image = QImage(48, 24, QImage.Format_RGBA64 if deep else QImage.Format_ARGB32)
    for y in range(24):
        for x in range(48):
            image.setPixelColor(x, y, QColor(int(x * 255 / 47), int(y * 255 / 23), (x * 7 + y * 13) % 256,
                                             128 if x < 6 and y < 6 else 255))
    path = TMP / "pictures" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    assert image.save(str(path), fmt, 100), path
    return path


def _pixels(image):
    """Straight RGBA8 numpy pixels of a QImage."""
    import numpy as np
    from PySide6.QtGui import QImage

    image = image.convertToFormat(QImage.Format_RGBA8888)
    w, h = image.width(), image.height()
    rows = np.frombuffer(image.constBits(), np.uint8, count=image.bytesPerLine() * h).reshape(h, -1)
    return rows[:, :w * 4].reshape(h, w, 4).astype(np.int16)


def _through(source, steps):
    """8-bit straight RGBA ``source`` (numpy) through OCIO CPU processors, as 8-bit, alpha kept."""
    import numpy as np

    work = np.ascontiguousarray(source.astype(np.float32) / 255.0)
    for cpu in steps:
        cpu.applyRGBA(work)
    out = np.clip(work * 255.0 + 0.5, 0, 255).astype(np.int16)
    out[..., 3] = source[..., 3]
    return out


def _opaque_diff(got, want):
    """Largest colour difference over the opaque pixels (half-transparent ones lose precision when
    premultiplied for drawing)."""
    import numpy as np

    opaque = want[..., 3] == 255
    return int(np.abs(got[..., :3] - want[..., :3])[opaque].max())


def test_display_images_look_the_same_until_asked():
    """With OCIO on (ACES, an sRGB display) PNGs and JPEGs decode exactly as without colour
    management, through the very same handles."""
    if not HAVE_OCIO:
        skip("needs PyOpenColorIO, OpenEXR and numpy")
    png = _write_picture("plain.png")
    jpg = _write_picture("plain.jpg", "JPG")
    h = make()
    try:
        api = _fresh(h)
        names = [h.run("image.import_image", p.as_posix(), [i * 60.0, 0.0], embed=False) for i, p in enumerate((png, jpg))]
        h.refresh()
        cache = h.service("image_cache")
        managed = {n: (_shown(h, n).handle.key, _pixels(h.item(n).pixmap().toImage())) for n in names}
        for name in names:
            assert len(managed[name][0]) == 2, "no colour key: the handle it has without colour management"
            found = h.run("ocio.image_color", name)
            assert found["role"] == "display" and not found["managed"], found
            assert "shown as is" in found["text"], found["text"]
        assert cache.color_info(h.session.scene.get_node(names[0]).attrs) == \
            {"ext": ".png", "mime": "image/png", "float": False, "deep": False, "icc": None}
        h.run("ocio.set", mode="builtin")
        for name in names:
            plain = _pixels(_shown(h, name).pixmap().toImage())
            assert (plain == managed[name][1]).all(), f"{name}: same pixels with colour management off"
    finally:
        _fresh(h)
        h.close()


def test_display_images_follow_the_display_and_opt_in_luts():
    if not HAVE_OCIO:
        skip("needs PyOpenColorIO, OpenEXR and numpy")
    import PyOpenColorIO as ocio
    from PySide6.QtGui import QImage

    png = _write_picture("display.png")
    source = _pixels(QImage(str(png)))
    config = ocio.Config.CreateFromFile("ocio://default")
    to_p3 = config.getProcessor(ocio.ColorSpaceTransform(src="sRGB - Display", dst="Display P3 - Display"))
    warm = _write_cube("display_warm.cube", _warm)
    warm_cpu = config.getProcessor(ocio.FileTransform(src=str(warm), interpolation=ocio.INTERP_BEST))
    h = make()
    try:
        api = _fresh(h)
        name = h.run("image.import_image", png.as_posix(), [0.0, 0.0], embed=False)
        h.refresh()
        h.run("ocio.set", display="Display P3 - Display")
        got = _pixels(_shown(h, name).pixmap().toImage())
        want = _through(source, [to_p3.getDefaultCPUProcessor()])
        assert _opaque_diff(got, want) <= BAKED, "converted from sRGB to Display P3 (no tone mapping)"
        assert _opaque_diff(got, source) > 3, "a visible change"
        assert "converted to Display P3 - Display" in h.run("ocio.image_color", name)["text"]
        h.run("ocio.set", lut=str(warm))
        assert _opaque_diff(_pixels(_shown(h, name).pixmap().toImage()), want) <= BAKED, \
            "the board's LUT grades scene images only"
        h.run("ocio.set", lut_on_display=True)
        want = _through(source, [to_p3.getDefaultCPUProcessor(), warm_cpu.getDefaultCPUProcessor()])
        assert _opaque_diff(_pixels(_shown(h, name).pixmap().toImage()), want) <= BAKED, "…until asked"
        h.run("ocio.set", lut_on_display=False, display="sRGB - Display")
        h.run("ocio.set_image_color", [name], lut=str(warm))
        want = _through(source, [warm_cpu.getDefaultCPUProcessor()])
        assert _opaque_diff(_pixels(_shown(h, name).pixmap().toImage()), want) <= BAKED, "its own LUT applies"
        assert h.run("ocio.image_color", name)["text"].endswith("graded by display_warm.cube"),             "nothing to convert on an sRGB display: only the LUT"
        h.run("ocio.set", view="Raw")
        h.run("ocio.set_image_color", [name], lut="")
        assert h.run("ocio.image_color", name)["managed"] is False, "Raw: shown as is"
    finally:
        _fresh(h)
        h.close()


def test_scene_role_goes_through_the_view_everywhere():
    """A PNG set to Scene (or every image, with "Apply view to: All images") goes through the
    view and LUT, at every level and in exports."""
    if not HAVE_OCIO:
        skip("needs PyOpenColorIO, OpenEXR and numpy")
    import PyOpenColorIO as ocio
    from PySide6.QtGui import QImage

    png = _write_picture("scene.png")
    source = _pixels(QImage(str(png)))
    config = ocio.Config.CreateFromFile("ocio://default")
    display = config.getDefaultDisplay()
    view = config.getDefaultView(display)
    texture = "sRGB Encoded Rec.709 (sRGB)"
    viewed = config.getProcessor(ocio.DisplayViewTransform(src=texture, display=display, view=view))
    warm = _write_cube("scene_warm.cube", _warm)
    warm_cpu = config.getProcessor(ocio.FileTransform(src=str(warm), interpolation=ocio.INTERP_BEST))
    h = make()
    try:
        api = _fresh(h)
        name = h.run("image.import_image", png.as_posix(), [0.0, 0.0], embed=False)
        other = h.run("image.import_image", png.as_posix(), [80.0, 0.0], embed=False)
        h.refresh()
        h.run("ocio.set_image_color", [name], role="scene")
        found = h.run("ocio.image_color", name)
        assert found["role"] == "scene" and found["input"] == texture and found["input_reason"] == "texture", found
        want = _through(source, [viewed.getDefaultCPUProcessor()])
        got = _pixels(_shown(h, name).pixmap().toImage())
        assert _opaque_diff(got, want) <= BAKED, "through the ACES view from sRGB texture"
        assert _opaque_diff(_pixels(h.item(other).pixmap().toImage()), source) == 0, "the other stays as is"
        # A smaller level is shrunk from the managed one (or read and managed): never unmanaged.
        handle = h.item(name).handle
        small = _pixels(handle.picture_now(1).toImage())
        assert abs(int(small[..., 0].mean()) - int(got[..., 0].mean())) <= 3
        # Exports and the compare viewer use the same pixels as the canvas.
        out = TMP / "pictures" / "scene_export.png"
        h.run("export.render", str(out), [name], opaque=True)
        assert _opaque_diff(_pixels(QImage(str(out))), got) <= BAKED
        # The board's LUT (after the view) grades it; set back to Auto it is a display image again.
        h.run("ocio.set", lut=str(warm))
        want = _through(source, [viewed.getDefaultCPUProcessor(), warm_cpu.getDefaultCPUProcessor()])
        assert _opaque_diff(_pixels(_shown(h, name).pixmap().toImage()), want) <= BAKED
        h.run("ocio.set", lut="")
        h.run("ocio.set_image_color", [name], role="auto")
        assert h.run("ocio.image_color", name)["role"] == "display"
        h.run("ocio.set", apply_view_to="all")
        for node in (name, other):
            found = h.run("ocio.image_color", node)
            assert found["role"] == "scene" and found["role_reason"] == "board", found
            assert _opaque_diff(_pixels(_shown(h, node).pixmap().toImage()),
                                _through(source, [viewed.getDefaultCPUProcessor()])) <= BAKED
        h.run("ocio.set_image_color", [other], role="display")
        assert h.run("ocio.image_color", other)["role"] == "display", "an image's own role wins"
        assert api.role_counts() == {"scene": 1, "display": 1}
        with_role = h.session.scene.get_node(other).attrs
        assert with_role.get("color_role") == "display"
        h.undo()
        assert "color_role" not in h.session.scene.get_node(other).attrs, "one undo step, sparse attributes"
    finally:
        _fresh(h)
        h.close()


def test_roles_by_format_and_old_boards():
    if not HAVE_OCIO:
        skip("needs PyOpenColorIO, OpenEXR and numpy")
    from pixelref.builtins.ocio import config as cfg

    display = cfg.make_display(cfg.BUILTIN)
    eight = {"ext": ".png", "float": False, "deep": False}
    assert display.role_of("", eight) == ("display", "format")
    assert display.role_of("", {"ext": ".png", "float": False, "deep": True}) == ("display", "format"), \
        "16-bit PNG/TIFF are finished pictures too"
    assert display.role_of("", {"ext": ".tif", "float": True, "deep": True}) == ("scene", "float")
    assert display.role_of("scene", eight) == ("scene", "image")
    assert display.role_of("display", {"float": True}) == ("display", "image")
    everything = cfg.make_display(cfg.BUILTIN, apply_view_to="all")
    assert everything.role_of("", eight) == ("scene", "board")
    assert everything.role_of("display", eight) == ("display", "image")
    assert display.image_input("", "x.png", {"float": True}) == (cfg.scene_linear(display.config), "scene_linear")
    # Two different transforms baked for 8-bit pixels stay two processors (OCIO's own processor
    # cache can't tell in-memory LUTs of one size apart).
    import numpy as np

    pixel = np.array([[[200, 100, 50, 255]]], np.uint8)
    outs = []
    for target in ("Display P3 - Display", "Rec.1886 Rec.709 - Display"):
        out = pixel.copy()
        cfg.display_processor(display, "sRGB - Display", target, None, "u8").applyRGBA(out)
        outs.append(out.ravel().tolist())
    assert outs[0] != outs[1], outs
    deep = _write_picture("deep.png", deep=True)
    h = make()
    try:
        api = _fresh(h)
        name = h.run("image.import_image", deep.as_posix(), [0.0, 0.0], embed=False)
        info = h.service("image_cache").color_info(h.session.scene.get_node(name).attrs)
        assert info["deep"] and not info["float"], info
        # Boards saved with the colour attributes the exr plugin used load and apply unchanged.
        exr = _write_exr("ocio_old_board.exr")
        old = h.run("image.import_image", exr.as_posix(), [100.0, 0.0], embed=False)
        h.refresh()
        h.run("exr.set_view", [old], colorspace="ACEScg")
        assert h.session.scene.get_node(old).attrs["colorspace"] == "ACEScg"
        assert _red(_shown(h, old).pixmap().toImage()) == _reference(0.18, "ACEScg")
        types = h.session.types
        assert types.attr("image", "color_role") is not None and types.attr("image", "colorspace") is not None
        section = None
        h.select([name])
        section = h.section("image_color")
        assert section is not None and "Display image" in section.why.text(), section.why.text()
        h.select([old])
        section = h.section("image_color")
        assert section.form.isRowVisible(section.colorspace) and not section.form.isRowVisible(section.role)
    finally:
        _fresh(h)
        h.close()


def _tagged_picture(name: str, space: str, fmt: str = "PNG"):
    """``_write_picture``'s picture tagged with a named QColorSpace (its embedded ICC profile)."""
    from PySide6.QtGui import QColorSpace, QImage

    image = QImage(str(_write_picture("untagged_" + name))).convertToFormat(QImage.Format_ARGB32)
    image.setColorSpace(QColorSpace(getattr(QColorSpace.NamedColorSpace, space)))
    path = TMP / "pictures" / name
    assert image.save(str(path), fmt, 100), path
    return path


def test_wide_profiles_reach_ocio_unclipped():
    """A scene picture whose profile no OCIO space matches (ProPhoto) is made linear Rec.2020 as
    float by Qt, then OCIO: not 8-bit sRGB first, which clips its saturated colours."""
    if not HAVE_OCIO:
        skip("needs PyOpenColorIO, OpenEXR and numpy")
    import numpy as np
    from PySide6.QtGui import QImage

    from pixelref.builtins.ocio import config as cfg
    from pixelref.builtins.ocio.imaging import convert_profile

    path = _tagged_picture("icc_prophoto.png", "ProPhotoRgb")
    h = make()
    try:
        api = _fresh(h)
        name = h.run("image.import_image", path.as_posix(), [0.0, 0.0], embed=False)
        h.run("ocio.set_image_color", [name], role="scene")
        found = h.run("ocio.image_color", name)
        assert found["input"] == "Linear Rec.2020" and found["input_reason"].startswith("profile_wide:"), found
        assert "made linear Rec.2020 (as float) by Qt first" in found["text"], found["text"]
        assert "made sRGB first" not in found["text"]
        # What Qt and OCIO make of it: Qt to linear Rec.2020 (float), OCIO through the view.
        wide = convert_profile(QImage(str(path)), cfg.QT_LINEAR_2020).convertToFormat(QImage.Format_RGBA32FPx4)
        rgba = np.frombuffer(wide.constBits(), np.float32, count=wide.width() * wide.height() * 4).reshape(
            wide.height(), wide.width(), 4).copy()
        alpha = rgba[..., 3].copy()
        api.display().processor("Linear Rec.2020", None).applyRGBA(rgba)
        want = np.clip(rgba * 255.0 + 0.5, 0, 255).astype(np.int16)
        want[..., 3] = np.round(alpha * 255.0)
        got = _pixels(_shown(h, name).pixmap().toImage())
        assert _opaque_diff(got, want) <= 1, _opaque_diff(got, want)
        # The picker: the stored value under the profile's name, its linear value through Rec.2020.
        sample = h.run("ocio.sample", name, 47, 0)
        assert sample["space"] == found["profile"] and sample["linear"] is not None, sample
    finally:
        _fresh(h)
        h.close()


def test_linear_8_16_bit_input_runs_the_exact_transform():
    if not HAVE_OCIO:
        skip("needs PyOpenColorIO, OpenEXR and numpy")
    import numpy as np

    from pixelref.builtins.ocio import config as cfg

    display = cfg.make_display(cfg.BUILTIN)
    # 16-bit pixels tagged linear: the exact transform, not a 65³ LUT that loses the shadows.
    ramp = np.zeros((1, 512, 4), np.uint16)
    ramp[0, :, :3] = np.linspace(0, 1300, 512).astype(np.uint16)[:, None]  # the bottom 2 %
    ramp[..., 3] = 65535
    got = ramp.copy()
    cfg.processor(display, "Linear Rec.709 (sRGB)", None, "u16").applyRGBA(got)
    exact = (ramp / 65535.0).astype(np.float32)
    cfg.processor(display, "Linear Rec.709 (sRGB)", None, "f32").applyRGBA(exact)
    error = np.abs(got[..., :3].astype(np.float64) - np.clip(exact[..., :3], 0, 1) * 65535.0).max()
    assert error < 4, f"{error:.0f} 16-bit levels off (a baked 65³ LUT: about 410)"


def test_embedded_profiles_convert_only_when_they_should():
    if not HAVE_OCIO:
        skip("needs PyOpenColorIO, OpenEXR and numpy")
    from PySide6.QtGui import QColorSpace, QImage

    from pixelref.builtins.ocio import config as cfg

    srgb = QColorSpace(QColorSpace.NamedColorSpace.SRgb)
    h = make()
    try:
        api = _fresh(h)
        files = {"p3": _tagged_picture("icc_p3.png", "DisplayP3"), "p3jpg": _tagged_picture("icc_p3.jpg", "DisplayP3", "JPG"),
                 "srgb": _tagged_picture("icc_srgb.png", "SRgb"), "plain": _write_picture("icc_plain.png"),
                 "adobe": _tagged_picture("icc_adobe.png", "AdobeRgb")}
        names = {k: h.run("image.import_image", p.as_posix(), [0.0, 0.0], embed=False) for k, p in files.items()}
        h.refresh()
        raw = {k: _pixels(QImage(str(p))) for k, p in files.items()}
        # sRGB-tagged and untagged pictures: untouched, the same decode as without colour management.
        for k in ("srgb", "plain"):
            item = _shown(h, names[k])
            assert len(item.handle.key) == 2 and _opaque_diff(_pixels(item.pixmap().toImage()), raw[k]) == 0, k
        # A Display P3 picture on the sRGB display: Qt's own conversion, visibly different from its raw pixels.
        for k in ("p3", "p3jpg"):
            want = _pixels(QImage(str(files[k])).convertedToColorSpace(srgb))
            got = _pixels(_shown(h, names[k]).pixmap().toImage())
            assert _opaque_diff(got, want) <= 1 and _opaque_diff(got, raw[k]) > 20, k
        found = h.run("ocio.image_color", names["p3"])
        assert found["profile"] == "Display P3" and found["output"] == "sRGB - Display", found
        assert "embedded profile Display P3" in found["text"] and "converted to sRGB - Display" in found["text"]
        from pixelref.builtins.ocio.ui import ColorTags

        tags = next(fn.__self__ for _order, fn in h.app.overlay_painters()
                    if isinstance(getattr(fn, "__self__", None), ColorTags))
        h.run("ocio.toggle_tags")
        try:
            assert tags.text_for(names["p3"]) == "Display P3 → sRGB - Display", tags.text_for(names["p3"])
            assert tags.text_for(names["srgb"]) == "", "nothing done: no tag"
        finally:
            h.run("ocio.toggle_tags")
        # On the Display P3 display it is the display's own: shown as is.
        h.run("ocio.set", display="Display P3 - Display")
        item = _shown(h, names["p3"])
        assert len(item.handle.key) == 2 and _opaque_diff(_pixels(item.pixmap().toImage()), raw["p3"]) == 0
        assert "the display's own" in h.run("ocio.image_color", names["p3"])["text"]
        # A display Qt can't describe (HDR): Qt to sRGB, then OCIO on to the display.
        h.run("ocio.set", display="Rec.2100-PQ - Display")
        display = api.display()
        to_pq = cfg.display_processor(display, "sRGB - Display", cfg.view_colorspace(display.config, display.display,
                                      display.view), None, "f32")
        want = _through(_pixels(QImage(str(files["p3"])).convertedToColorSpace(srgb)), [to_pq])
        assert _opaque_diff(_pixels(_shown(h, names["p3"]).pixmap().toImage()), want) <= BAKED
        # A scene picture takes its profile's colour space as input.
        h.run("ocio.set", display="sRGB - Display")
        h.run("ocio.set_image_color", [names["adobe"]], role="scene")
        found = h.run("ocio.image_color", names["adobe"])
        assert found["input"] == "Gamma 2.2 Encoded AdobeRGB" and found["input_reason"] == "profile:Adobe RGB", found
        assert "embedded profile Adobe RGB" in found["text"]
        want = _through(raw["adobe"], [api.display().processor("Gamma 2.2 Encoded AdobeRGB", None)])
        assert _opaque_diff(_pixels(_shown(h, names["adobe"]).pixmap().toImage()), want) <= BAKED
        # Its own input colour space still wins.
        h.run("ocio.set_image_color", [names["adobe"]], colorspace="sRGB Encoded Rec.709 (sRGB)")
        assert h.run("ocio.image_color", names["adobe"])["input_reason"] == "image"
        # Colour management off: as is, the profile only named.
        h.run("ocio.set", mode="builtin")
        assert "embedded profile Display P3 (not converted)" in h.run("ocio.image_color", names["p3"])["text"]
    finally:
        _fresh(h)
        h.close()


def test_unreadable_profiles_are_taken_as_srgb():
    if not HAVE_OCIO:
        skip("needs PyOpenColorIO, OpenEXR and numpy")
    import zlib

    from test_iccread import png_with_chunk

    from pixelref.builtins.ocio import config as cfg

    bogus = bytearray(200)
    bogus[36:40] = b"acsp"  # looks like a profile, isn't one Qt can use
    path = TMP / "pictures" / "icc_bogus.png"
    path.write_bytes(png_with_chunk(_write_picture("icc_bogus_src.png").read_bytes(), b"iCCP",
                                    b"bogus\x00\x00" + zlib.compress(bytes(bogus))))
    h = make()
    try:
        _fresh(h)
        name = h.run("image.import_image", path.as_posix(), [0.0, 0.0], embed=False)
        h.refresh()
        found = h.run("ocio.image_color", name)
        assert not found["managed"] and "can't be read" in found["text"], found
        display = cfg.make_display(cfg.BUILTIN)
        info = {"ext": ".png", "float": False, "deep": False,
                "icc": {"name": "Display P3", "primaries": "DciP3D65", "transfer": "SRgb", "gamma": 0.0,
                        "srgb": False, "valid": True, "digest": "x"}}
        assert display.image_plan("", "", "x.png", info).qt_to == cfg.QT_SRGB
        assert display.image_plan("scene", "", "x.png", info).input == "sRGB Encoded P3-D65"
    finally:
        _fresh(h)
        h.close()


def _uniform_pfm(name: str, rgb=(2.5, 0.18, 0.05)):
    """A 48×24 PFM of one linear colour, saved under TMP."""
    import numpy as np

    from pixelref.builtins.exr import formats

    pixels = np.zeros((24, 48, 3), np.float32)
    pixels[...] = rgb
    path = TMP / "hdr" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(formats.write_pfm(pixels))
    return path


def test_hdr_and_film_formats_show_through_the_view():
    if not HAVE_OCIO:
        skip("needs PyOpenColorIO, OpenEXR and numpy")
    import numpy as np

    from pixelref.builtins.exr import decode, formats

    rgb = np.zeros((24, 48, 3), np.float32)
    rgb[..., 0] = np.linspace(0.0, 4.0, 48)[None, :]
    rgb[..., 1] = 0.18
    rgb[..., 2] = np.linspace(0.0, 1.0, 24)[:, None]
    code = np.zeros((24, 48, 3), np.int64)
    code[...] = np.linspace(95, 900, 48).astype(int)[None, :, None]
    files = {"ramp.hdr": formats.write_hdr(rgb), "ramp.pfm": formats.write_pfm(rgb),
             "ramp.dpx": formats.write_dpx(code), "ramp.cin": formats.write_cineon(code)}
    h = make()
    try:
        api = _fresh(h)
        for file_name, data in files.items():
            path = TMP / "hdr" / file_name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            for embed in (False, True):
                name = h.run("image.import_image", path.as_posix(), [0.0, 0.0], embed=embed)
                h.refresh()
                found = h.run("ocio.image_color", name)
                assert found["role"] == "scene" and found["input"] == "Linear Rec.709 (sRGB)", (file_name, found)
                assert found["input_reason"] == "format" and found.get("kind") in found["text"], found["text"]
                want = decode.view_transform(formats.read(data), display=api.display(),
                                             input_space="Linear Rec.709 (sRGB)").astype(np.int16)
                got = _pixels(_shown(h, name).pixmap().toImage())
                assert _opaque_diff(got, want) <= 1, (file_name, embed)
        # A file rule or the image's own input colour space still wins.
        h.run("exr.set_view", [name], colorspace="ACEScg")
        assert h.run("ocio.image_color", name)["input"] == "ACEScg"
        # Exposure works on them as on EXRs.
        h.run("exr.set_view", [name], exposure=1.0)
        # Colour management off: the built-in sRGB view.
        h.run("ocio.set", mode="builtin")
        want = decode.view_transform(formats.read(files["ramp.cin"]), exposure=1.0).astype(np.int16)
        assert _opaque_diff(_pixels(_shown(h, name).pixmap().toImage()), want) <= 1
    finally:
        _fresh(h)
        h.close()


def test_picker_reads_the_stored_value():
    if not HAVE_OCIO:
        skip("needs PyOpenColorIO, OpenEXR and numpy")
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    h = make()
    try:
        _fresh(h)
        hdr = h.run("image.import_image", _uniform_pfm("pick.pfm").as_posix(), [0.0, 0.0], embed=False)
        png = h.run("image.import_image", _write_picture("pick.png").as_posix(), [0.0, 200.0], embed=True)
        h.refresh()
        _shown(h, hdr)
        found = h.run("ocio.sample", hdr, 3, 4)
        assert found["space"] == "Linear Rec.709 (sRGB)" and found["float"], found
        assert [round(v, 4) for v in found["value"]] == [2.5, 0.18, 0.05, 1.0], found
        assert found["linear_space"] == "ACEScg" and abs(found["linear"][0] - 1.5962) < 1e-3, found
        found = h.run("ocio.sample", png, 47, 0)  # top-right: red 255, green 0
        assert found["space"] == "sRGB" and found["value"][:2] == [1.0, 0.0], found
        # The picker shows it under the cursor, next to what the board shows, and copies it.
        h.select([])
        h.set_tool("color_picker")
        panel = h.tool_panel("color_picker")
        h.mouse("move", h.vp(0, 0), buttons=Qt.NoButton)
        QTest.qWait(120)
        assert "Stored: Linear Rec.709 (sRGB) 2.500 0.180 0.050" in panel.live_detail.text(), panel.live_detail.text()
        assert "ACEScg 1.596" in panel.live_detail.text()
        h.click(h.vp(0, 0))
        h.set_tool("color_picker")
        assert h.run("color_picker.copy_color", "float") == "2.5, 0.18, 0.05"
        assert QApplication.clipboard().text() == "2.5, 0.18, 0.05"
        h.mouse("move", h.vp(-500, -500), buttons=Qt.NoButton)
        QTest.qWait(120)
        assert "Stored" not in panel.live_detail.text(), "off the image: no stored value"
    finally:
        _fresh(h)
        h.close()


def test_exports_carry_the_display_profile_and_compare_follows():
    if not HAVE_OCIO:
        skip("needs PyOpenColorIO, OpenEXR and numpy")
    import numpy as np
    from PySide6.QtGui import QImage

    from pixelref.builtins.image.iccread import read_icc

    h = make()
    try:
        api = _fresh(h)
        a = h.run("image.import_image", _write_picture("out_a.png").as_posix(), [0.0, 0.0], embed=False)
        b = h.run("image.import_image", _write_picture("out_b.png").as_posix(), [200.0, 0.0], embed=False)
        h.refresh()
        _shown(h, a)
        _shown(h, b)
        viewer = h.run("compare.create", 0.0, 300.0, a, b)
        h.refresh()
        out = TMP / "exports"
        out.mkdir(parents=True, exist_ok=True)
        h.run("export.render", str(out / "srgb.png"), [a], embed_scene=False)
        assert read_icc(out / "srgb.png") is None and api.output_profile() == "", "sRGB exports stay as they were"
        before = _pixels(h.app.canvas.render_items([h.item(viewer)]))
        h.run("ocio.set", display="Display P3 - Display")
        h.refresh()
        _shown(h, a)
        _shown(h, b)
        assert api.output_profile() == "Display P3 - Display"
        for file_name, embed in (("p3.png", False), ("p3.jpg", False), ("p3_scene.png", True)):
            h.run("export.render", str(out / file_name), [a], embed_scene=embed)
            assert QImage(str(out / file_name)).colorSpace().description() == "Display P3", file_name
        # Read back through its profile, the P3 export looks like the sRGB one.
        from PySide6.QtGui import QColorSpace

        back = QImage(str(out / "p3.png")).convertedToColorSpace(QColorSpace(QColorSpace.NamedColorSpace.SRgb))
        # (two 8-bit conversions: a few levels near black, where the sRGB curve is steepest)
        diff = np.abs(_pixels(back)[..., :3] - _pixels(QImage(str(out / "srgb.png")))[..., :3])
        assert int(diff.max()) <= 6 and float(diff.mean()) < 0.6, (int(diff.max()), float(diff.mean()))
        # The compare viewer shows the same managed pixels as the board.
        after = _pixels(h.app.canvas.render_items([h.item(viewer)]))
        assert int(np.abs(after - before).max()) > 20, "compare follows the display"
        # Colour management off: no profile.
        h.run("ocio.set", mode="builtin")
        h.run("export.render", str(out / "off.png"), [a], embed_scene=False)
        assert read_icc(out / "off.png") is None
    finally:
        _fresh(h)
        h.close()


def _cdl_processor(config, source: str, space: str, slope=(1, 1, 1), offset=(0, 0, 0), power=(1, 1, 1), sat=1.0):
    """OCIO's own CDL for pixels in ``source``, graded in ``space`` ("" = in place)."""
    import PyOpenColorIO as ocio

    grade = ocio.CDLTransform(slope=list(slope), offset=list(offset), power=list(power), sat=sat)
    grade.setStyle(ocio.CDL_NO_CLAMP)
    group = ocio.GroupTransform()
    if space:
        group.appendTransform(ocio.ColorSpaceTransform(src=source, dst=space))
    group.appendTransform(grade)
    if space:
        group.appendTransform(ocio.ColorSpaceTransform(src=space, dst=source))
    return config.getProcessor(group)


def test_cdl_grades_scene_and_display_images():
    """A CDL grades before the view: scene images in the config's color_timing space (ACEScct),
    display images in their own values; EXRs and PNGs alike; no grade changes nothing."""
    if not HAVE_OCIO:
        skip("needs PyOpenColorIO, OpenEXR and numpy")
    import PyOpenColorIO as ocio
    from PySide6.QtGui import QImage

    from pixelref.builtins.ocio import config as cfg

    config = ocio.Config.CreateFromFile("ocio://default")
    assert cfg.grade_space(config) == "ACEScct", "the ACES configs grade in ACEScct (color_timing)"
    assert cfg.cdl_from({"slope": [1, 1, 1], "sat": 1}) is None, "an identity CDL is no grade"
    assert cfg.cdl_from({"slope": 2}).slope == (2.0, 2.0, 2.0), "one number is all three channels"
    assert cfg.cdl_from("nonsense") is None and cfg.cdl_from({"power": [-1, 1, 1]}).power[0] == 0.0
    warm = {"slope": [1.2, 1.0, 0.85], "offset": [0.02, 0.0, -0.01], "power": [1.0, 1.05, 1.0], "sat": 0.8}
    exr = _write_exr("graded.exr")
    png = _write_picture("graded.png")
    source = _pixels(QImage(str(png)))
    h = make()
    try:
        api = _fresh(h)
        h.run("ocio.set", input="ACEScg")
        e = h.run("image.import_image", exr.as_posix(), [0.0, 0.0], embed=False)
        p = h.run("image.import_image", png.as_posix(), [300.0, 0.0], embed=False)
        h.refresh()
        plain_exr = _red(_shown(h, e).pixmap().toImage())
        plain_png = _shown(h, p).handle.key
        assert len(plain_png) == 2, "no grade: the handle it has without colour management"

        h.run("ocio.set_grade", [e, p], slope=warm["slope"], offset=warm["offset"], power=warm["power"],
              sat=warm["sat"])
        assert h.session.scene.get_node(e).attrs["cdl"] == warm
        # The EXR: 0.18 ACEScg graded in ACEScct, then the view.
        display = config.getDefaultDisplay()
        view = ocio.DisplayViewTransform(src="ACEScg", display=display, view=config.getDefaultView(display))
        import numpy as np

        pixel = np.array([[[0.18, 0.0, 0.0, 1.0]]], np.float32)
        _cdl_processor(config, "ACEScg", "ACEScct", **warm).getDefaultCPUProcessor().applyRGBA(pixel)
        config.getProcessor(view).getDefaultCPUProcessor().applyRGBA(pixel)
        want = int(np.clip(pixel[0, 0, 0] * 255.0 + 0.5, 0, 255))
        got = _red(_shown(h, e).pixmap().toImage())
        assert abs(got - want) <= 1 and got != plain_exr, (got, want, plain_exr)
        found = h.run("ocio.image_color", e)
        assert found["grade"]["space"] == "ACEScct" and "CDL slope 1.2 1 0.85" in found["text"], found["text"]

        # The PNG (a display image, sRGB display): graded in its own values, nothing else.
        got = _pixels(_shown(h, p).pixmap().toImage())
        want = _through(source, [_cdl_processor(config, "sRGB - Display", "", **warm).getDefaultCPUProcessor()])
        assert _opaque_diff(got, want) <= BAKED and _opaque_diff(got, source) > 3
        found = h.run("ocio.image_color", p)
        assert found["managed"] and found["grade"]["space"] == "" and "shown as is" not in found["text"], found

        # Graded in a space of your choosing; then from a .cc file; then cleared.
        h.run("ocio.set_grade", [p], space="Linear Rec.709 (sRGB)")
        got = _pixels(_shown(h, p).pixmap().toImage())
        want = _through(source, [_cdl_processor(config, "sRGB - Display", "Linear Rec.709 (sRGB)",
                                                **warm).getDefaultCPUProcessor()])
        assert _opaque_diff(got, want) <= BAKED
        cc = TMP / "grade.cc"
        cc.write_text('<ColorCorrection id="shot010"><SOPNode><Slope>1.1 1 1</Slope><Offset>0 0 0</Offset>'
                      '<Power>1 1 1</Power></SOPNode><SatNode><Saturation>0.5</Saturation></SatNode>'
                      '</ColorCorrection>', encoding="utf-8")
        h.run("ocio.set_grade", [p], file=str(cc))
        assert h.session.scene.get_node(p).attrs["cdl"] == {"slope": [1.1, 1.0, 1.0], "offset": [0.0, 0.0, 0.0],
                                                             "power": [1.0, 1.0, 1.0], "sat": 0.5}
        # The Colour section shows the grade, and an edit there is one grade command.
        h.select([p])
        h.refresh()
        rows = h.section("image_color").grade
        assert rows.name == p and rows.sat.read() == 0.5 and rows.fields["slope"][0].read() == 1.1
        rows.fields["offset"][2].write(0.05)
        rows._commit("offset")
        assert h.session.scene.get_node(p).attrs["cdl"]["offset"] == [0.0, 0.0, 0.05]
        assert h.session.scene.get_node(p).attrs["cdl"]["sat"] == 0.5, "the other values stay"
        h.undo()
        h.run("ocio.clear_grade", [e, p])
        assert "cdl" not in h.session.scene.get_node(p).attrs and not h.session.scene.get_node(p).attrs.get(
            "grade_space")
        assert _shown(h, p).handle.key == plain_png and _red(_shown(h, e).pixmap().toImage()) == plain_exr
        h.undo()
        assert h.session.scene.get_node(p).attrs["cdl"]["sat"] == 0.5, "undoable"
        try:
            h.run("ocio.set_grade", [p], slope="red")
            raise AssertionError("a bad slope should be refused")
        except Exception as exc:  # noqa: BLE001
            assert "three numbers" in str(exc)
    finally:
        _fresh(h)
        h.close()


def test_backdrops_pass_their_look_to_the_images_inside():
    """A backdrop's grade and LUT go to the images inside it that set none of their own: on
    joining, on leaving, through nested backdrops (the nearest wins), and for EXRs and PNGs alike."""
    if not HAVE_OCIO:
        skip("needs PyOpenColorIO, OpenEXR and numpy")
    from PySide6.QtGui import QImage

    warm_cube = _write_cube("backdrop_warm.cube", _warm)
    cool_cube = _write_cube("backdrop_cool.cube", _cool)
    exr = _write_exr("backdrop.exr")
    png = _write_picture("backdrop.png")
    source = _pixels(QImage(str(png)))
    h = make()
    try:
        _fresh(h)
        h.run("ocio.set", input="ACEScg")
        e = h.run("image.import_image", exr.as_posix(), [0.0, 0.0], embed=False)
        p = h.run("image.import_image", png.as_posix(), [300.0, 0.0], embed=False)
        h.refresh()
        plain_exr, plain_png = _red(_shown(h, e).pixmap().toImage()), _shown(h, p).handle.key
        graded = {"slope": [1.3, 1.0, 0.8]}

        shot = h.run("backdrops.wrap", [e, p], title="Shot 010")
        assert h.session.scene.get_node(e).parent == shot
        h.run("ocio.set_grade", [shot], slope=graded["slope"])
        assert h.session.scene.get_node(shot).attrs["cdl"]["slope"] == [1.3, 1.0, 0.8]
        assert "cdl" not in h.session.scene.get_node(e).attrs, "the images themselves don't change"
        graded_exr = _red(_shown(h, e).pixmap().toImage())
        assert graded_exr != plain_exr, "the EXR inside takes the backdrop's grade"
        graded_png = _pixels(_shown(h, p).pixmap().toImage())
        assert _opaque_diff(graded_png, source) > 3, "so does the PNG"
        found = h.run("ocio.image_color", p)
        assert found["grade_from"] == "backdrop “Shot 010”", found
        assert "from backdrop “Shot 010”" in found["text"], found["text"]

        # The same grade set on the image itself gives the same pixels (same colour key).
        h.run("ocio.set_grade", [p], slope=graded["slope"])
        assert _opaque_diff(_pixels(_shown(h, p).pixmap().toImage()), graded_png) == 0
        h.run("ocio.set_grade", [p], slope=[1.0, 1.0, 1.0])  # an identity grade is no grade: inherits again
        assert "cdl" not in h.session.scene.get_node(p).attrs

        # Its own setting wins: a LUT on the backdrop, "none" on the PNG.
        h.run("ocio.set_image_color", [shot], lut=str(warm_cube))
        assert os.path.basename(h.run("ocio.image_color", e)["lut"]) == "backdrop_warm.cube"
        assert "backdrop_warm.cube (from backdrop" in h.run("ocio.image_color", e)["text"]
        h.run("ocio.set_image_color", [p], lut="none")
        assert h.run("ocio.image_color", p)["lut"] == "", "an image can opt out of the backdrop's LUT"
        try:
            h.run("ocio.set_image_color", [shot], role="scene")
            raise AssertionError("a backdrop has no role")
        except Exception as exc:  # noqa: BLE001
            assert "not a role" in str(exc)

        # Nested: the nearest backdrop with a grade wins; the LUT still comes from the outer one.
        inner = h.run("backdrops.wrap", [e], title="Plate")
        assert h.session.scene.get_node(inner).parent == shot
        h.run("ocio.set_grade", [inner], sat=0.0)
        found = h.run("ocio.image_color", e)
        assert found["grade"]["sat"] == 0.0 and found["grade_from"] == "backdrop “Plate”", found
        assert found["lut_from"] == "backdrop “Shot 010”"
        assert h.run("ocio.image_color", p)["grade"]["slope"] == [1.3, 1.0, 0.8], "its sibling keeps the outer grade"

        # Leaving the backdrops leaves the look behind.
        h.run("backdrops.release", [e])
        h.run("backdrops.release", [e])
        assert h.session.scene.get_node(e).parent is None
        assert _red(_shown(h, e).pixmap().toImage()) == plain_exr
        assert h.run("ocio.image_color", e)["grade"] is None
        h.run("backdrops.adopt", shot, [e])
        assert _red(_shown(h, e).pixmap().toImage()) != plain_exr, "joining again takes it again"

        # Clearing the backdrop's look recolours what's inside; undo brings it back.
        h.run("ocio.clear_grade", [shot])
        h.run("ocio.set_image_color", [shot, p], lut="")
        assert _shown(h, p).handle.key == plain_png, "no look left: the PNG is as it was"
        h.undo()
        h.undo()
        assert h.run("ocio.image_color", p)["grade"]["slope"] == [1.3, 1.0, 0.8]

        # The Colour section of a backdrop: its LUT and grade, no role or input.
        h.select([shot])
        h.refresh()
        section = h.section("image_color")
        assert section.grade.name == shot and section.grade.fields["slope"][0].read() == 1.3
        assert section.form.isRowVisible(section.lut) and not section.form.isRowVisible(section.role)
        assert "2 images inside" in section.why.text(), section.why.text()

        # Colour tags say the image is graded.
        from pixelref.builtins.ocio.ui import ColorTags

        tags = next(fn.__self__ for _order, fn in h.app.overlay_painters()
                    if isinstance(getattr(fn, "__self__", None), ColorTags))
        h.run("ocio.toggle_tags")
        try:
            assert "CDL" in tags.text_for(p) and "CDL" in tags.text_for(e), (tags.text_for(p), tags.text_for(e))
        finally:
            h.run("ocio.toggle_tags")
    finally:
        _fresh(h)
        h.close()


def test_board_rules_pick_input_and_role_by_file_name():
    """Board rules: a file-name pattern sets the input colour space and / or role, before the
    board's default and the config's file rules; the first match wins and an image's own setting
    still wins. Saved with the board; edited in the Colour Rules dialog."""
    if not HAVE_OCIO:
        skip("needs PyOpenColorIO, OpenEXR and numpy")
    from pixelref.builtins.ocio import config as cfg

    rule = cfg.Rule("*_cct.*", "ACEScct")
    assert rule.matches("D:/shots/a/plate_cct.exr") and rule.matches("plate_CCT.EXR"), "case-insensitive"
    assert not rule.matches("cct.exr") and not rule.matches("")
    folder = cfg.Rule("plates/*", role="scene")
    assert folder.matches("D:\\work\\plates\\x.png") and not folder.matches("D:/work/other/x.png")
    assert cfg.parse_rules('[{"pattern": "*.x"}, {"colorspace": "ACEScg"}, "junk"]') == (), "incomplete rules drop"
    assert cfg.parse_rules("not json") == ()

    exr = _write_exr("plate_cct.exr")
    other = _write_exr("plate_other.exr")
    png = _write_picture("concept_scene.png")
    h = make()
    try:
        api = _fresh(h)
        h.run("ocio.set", input="ACEScg")
        e = h.run("image.import_image", exr.as_posix(), [0.0, 0.0], embed=False)
        o = h.run("image.import_image", other.as_posix(), [0.0, 200.0], embed=False)
        p = h.run("image.import_image", png.as_posix(), [300.0, 0.0], embed=False)
        h.refresh()
        before = _red(_shown(h, e).pixmap().toImage())
        assert h.run("ocio.image_color", p)["role"] == "display"

        h.run("ocio.set_rules", [{"pattern": "*_cct.*", "colorspace": "ACEScct"},
                                 {"pattern": "*_scene.*", "role": "scene"},
                                 {"pattern": "plate_*", "colorspace": "Linear Rec.2020"}])
        assert [r["pattern"] for r in h.run("ocio.rules")] == ["*_cct.*", "*_scene.*", "plate_*"]
        found = h.run("ocio.image_color", e)
        assert found["input"] == "ACEScct", "the first matching rule wins"
        assert "board rule \u201c*_cct.*\u201d" in found["text"], found["text"]
        assert _red(_shown(h, e).pixmap().toImage()) == _reference(0.18, "ACEScct") != before
        assert h.run("ocio.image_color", o)["input"] == "Linear Rec.2020", "before the board's default input"
        found = h.run("ocio.image_color", p)
        assert found["role"] == "scene" and "board rule \u201c*_scene.*\u201d" in found["text"], found["text"]

        h.run("ocio.set_image_color", [e], colorspace="ACEScg")
        assert h.run("ocio.image_color", e)["input"] == "ACEScg", "an image's own setting wins"
        h.run("ocio.set_image_color", [p], role="display")
        assert h.run("ocio.image_color", p)["role"] == "display"

        for bad, words in (([{"pattern": "*.x", "colorspace": "Nope"}], "no colour space"),
                           ([{"pattern": "*.x", "role": "other"}], "scene or display"),
                           ([{"colorspace": "ACEScg"}], "needs a pattern"), ("[1", "must be a list")):
            try:
                h.run("ocio.set_rules", bad)
                raise AssertionError(f"{bad!r} should be refused")
            except Exception as exc:  # noqa: BLE001
                assert words in str(exc), (bad, exc)

        # Saved with the board (and undoable there), like the other colour settings.
        h.run("ocio.save_with_board", True)
        assert "*_cct.*" in h.session.scene.plugin_data["ocio"]["rules"]
        h.run("ocio.set_rules", [])
        assert h.run("ocio.rules") == [] and h.run("ocio.image_color", o)["input"] == "ACEScg"
        h.undo()
        assert len(h.run("ocio.rules")) == 3, "undone"

        # The dialog: the board's rules as rows; OK applies what the rows say.
        from pixelref.builtins.ocio.rules_ui import RulesDialog

        from pixelref.builtins.ocio.ui import ColorPanel

        h.select([])
        h.refresh()
        dialog = RulesDialog(h.inspector.findChildren(ColorPanel)[0].ui)
        assert [r["pattern"] for r in dialog.rules()] == ["*_cct.*", "*_scene.*", "plate_*"]
        dialog.table.selectRow(2)
        dialog.move(-1)
        assert [r["pattern"] for r in dialog.rules()] == ["*_cct.*", "plate_*", "*_scene.*"]
        row = dialog.add()
        dialog.table.cellWidget(row, 0).setText("*.dpx")
        dialog.table.cellWidget(row, 2).set_value("ACEScct")
        dialog.table.selectRow(0)
        dialog.remove()
        dialog.apply()
        dialog.deleteLater()
        assert h.run("ocio.rules") == [{"pattern": "plate_*", "colorspace": "Linear Rec.2020"},
                                       {"pattern": "*_scene.*", "role": "scene"},
                                       {"pattern": "*.dpx", "colorspace": "ACEScct"}]
        assert h.run("ocio.image_color", e)["input"] == "ACEScg", "still its own"
    finally:
        _fresh(h)
        h.close()


def test_context_variables_resolve_per_shot_luts():
    """OCIO context variables: the board's ($SHOT…) resolve a LUT path per shot; a backdrop's
    override them for the images inside it (the nearest wins); EXRs and PNGs alike."""
    if not HAVE_OCIO:
        skip("needs PyOpenColorIO, OpenEXR and numpy")
    from pixelref.builtins.ocio import config as cfg

    assert cfg.context_pairs({"SHOT": "010", "bad name": "x", "EMPTY": ""}) == (("SHOT", "010"),)
    assert cfg.expand_path("/luts/$SHOT/${SEQ}_x.cube", {"SHOT": "010", "SEQ": "ab"}).replace("\\", "/") \
        .endswith("/luts/010/ab_x.cube")
    warm = _write_cube("shots/lut_010.cube", _warm)
    cool = _write_cube("shots/lut_020.cube", _cool)
    pattern = str(warm.parent / "lut_$SHOT.cube")
    exr = _write_exr("shot_plate.exr")
    png = _write_picture("shot_ref.png")
    h = make()
    try:
        _fresh(h)
        h.run("ocio.set", input="ACEScg", lut_on_display=True)
        e = h.run("image.import_image", exr.as_posix(), [0.0, 0.0], embed=False)
        e2 = h.run("image.import_image", exr.as_posix(), [0.0, 300.0], embed=False)
        p = h.run("image.import_image", png.as_posix(), [300.0, 0.0], embed=False)
        h.refresh()
        h.run("ocio.set_context", SHOT="010")
        h.run("ocio.set", lut=pattern)
        assert h.run("ocio.context") == {"SHOT": "010"}
        assert h.service("color").error == "", h.service("color").error
        assert os.path.basename(h.run("ocio.image_color", e)["lut"]) == "lut_010.cube"
        want_warm = _lut_reference(0.18, "ACEScg", warm, "after_view")
        assert abs(_red(_shown(h, e).pixmap().toImage()) - want_warm) <= 1

        shot = h.run("backdrops.wrap", [e, p], title="Shot 020")
        h.run("ocio.set_context", nodes=[shot], SHOT="020")
        assert h.session.scene.get_node(shot).attrs["ocio_context"] == {"SHOT": "020"}
        assert h.run("ocio.context", [e]) == {"SHOT": "020"}, "the backdrop's wins over the board's"
        assert os.path.basename(h.run("ocio.image_color", e)["lut"]) == "lut_020.cube"
        want_cool = _lut_reference(0.18, "ACEScg", cool, "after_view")
        assert want_cool != want_warm
        assert abs(_red(_shown(h, e).pixmap().toImage()) - want_cool) <= 1, "the EXR inside: shot 020's LUT"
        assert abs(_red(_shown(h, e2).pixmap().toImage()) - want_warm) <= 1, "the one outside: still 010's"
        assert os.path.basename(h.run("ocio.image_color", p)["lut"]) == "lut_020.cube", "PNGs too"

        # Nested: an inner backdrop adds its own variables; the nearest wins a shared name.
        inner = h.run("backdrops.wrap", [e], title="Plate")
        h.run("ocio.set_context", nodes=[inner], SEQ="ab")
        assert h.run("ocio.context", [e]) == {"SHOT": "020", "SEQ": "ab"}
        h.run("ocio.set_context", nodes=[inner], SHOT="010")
        assert os.path.basename(h.run("ocio.image_color", e)["lut"]) == "lut_010.cube"
        assert abs(_red(_shown(h, e).pixmap().toImage()) - want_warm) <= 1

        # Removing variables; refusing images; a missing shot LUT is reported, not fatal.
        h.run("ocio.set_context", {}, nodes=[inner])
        assert "ocio_context" not in h.session.scene.get_node(inner).attrs
        try:
            h.run("ocio.set_context", nodes=[e2], SHOT="030")
            raise AssertionError("context variables go on backdrops")
        except Exception as exc:  # noqa: BLE001
            assert "backdrops" in str(exc)
        h.run("ocio.set_context", SHOT="999")
        assert "lut_999.cube" in h.service("color").error and h.run("ocio.image_color", e2)["lut"] == ""
        assert os.path.basename(h.run("ocio.image_color", e)["lut"]) == "lut_020.cube", "inside: still 020"
        h.run("ocio.set_context", {})
        assert h.run("ocio.context") == {}
    finally:
        _fresh(h)
        h.close()


def test_plugins_contribute_presets_and_rules():
    """Studio plugins add colour presets (color.presets) and board rules (color.rules): shown as
    theirs, after the board's own rules; gone with the plugin."""
    if not HAVE_OCIO:
        skip("needs PyOpenColorIO, OpenEXR and numpy")
    exr = _write_exr("studio_cct.exr")
    h = make()
    try:
        _fresh(h)
        extensions = h.session.extensions
        presets = extensions.contribute("color.presets", lambda: {"Show (Raw)": {"mode": "ocio", "view": "Raw", "apply_view_to": "all"}},
                                        plugin="show_tools")
        rules = extensions.contribute("color.rules", [{"pattern": "*_cct.*", "colorspace": "ACEScct"},
                                                      {"pattern": "*.exr", "colorspace": "Linear Rec.2020"}],
                                      plugin="show_tools")
        broken = extensions.contribute("color.rules", lambda: 1 / 0, plugin="broken")
        try:
            found = {p["name"]: p for p in h.run("ocio.presets")}
            assert found["Show (Raw)"]["source"] == "plugin:show_tools", found["Show (Raw)"]
            h.run("ocio.preset_apply", "Show (Raw)")
            assert h.service("color").display().view == "Raw" and h.service("color").current_preset() == "Show (Raw)"
            h.run("ocio.preset_apply", "ACES (default view)")

            e = h.run("image.import_image", exr.as_posix(), [0.0, 0.0], embed=False)
            assert h.run("ocio.rules") == [{"pattern": "*_cct.*", "colorspace": "ACEScct", "source": "show_tools"},
                                           {"pattern": "*.exr", "colorspace": "Linear Rec.2020",
                                            "source": "show_tools"}]
            assert h.run("ocio.image_color", e)["input"] == "ACEScct"
            h.run("ocio.set_rules", [{"pattern": "studio_*", "colorspace": "ACEScg"}])
            assert h.run("ocio.image_color", e)["input"] == "ACEScg", "the board's own rules come first"
            assert h.run("ocio.rules")[0] == {"pattern": "studio_*", "colorspace": "ACEScg"}
            h.run("ocio.set_rules", [])
            assert h.run("ocio.rules")[0]["source"] == "show_tools", "set_rules leaves the plugins' alone"
        finally:
            for item in (presets, rules, broken):
                item.dispose()
        assert "Show (Raw)" not in {p["name"] for p in h.run("ocio.presets")}, "gone with the plugin"
        assert h.run("ocio.rules") == []
    finally:
        _fresh(h)
        h.close()


def test_context_fields_in_the_colour_panel_and_backdrop_section():
    if not HAVE_OCIO:
        skip("needs PyOpenColorIO, OpenEXR and numpy")
    from pixelref.builtins.ocio.rules_ui import context_text, parse_context
    from pixelref.builtins.ocio.ui import ColorPanel

    assert parse_context("SHOT=010, $SEQ = ab\nEMPTY=") == {"SHOT": "010", "SEQ": "ab", "EMPTY": ""}
    assert context_text({"SEQ": "ab", "SHOT": "010"}) == "SEQ=ab, SHOT=010"
    for bad in ("SHOT", "1X=2"):
        try:
            parse_context(bad)
            raise AssertionError(f"{bad!r} should be refused")
        except ValueError:
            pass
    h = make()
    try:
        _fresh(h)
        h.run("ocio.set_context", SHOT="010")
        h.select([])
        h.refresh()
        panel = h.inspector.findChildren(ColorPanel)[0]
        panel._shown = None
        panel.refresh()
        assert panel.context_label.text() == "SHOT=010" and panel.form.isRowVisible(panel.context_row)
        image = h.add_image("ctx_img", 0, 0)
        shot = h.run("backdrops.wrap", [image], title="Shot")
        h.select([shot])
        h.refresh()
        section = h.section("image_color")
        assert section.form.isRowVisible(section.context) and section.context.text() == ""
        section.context.setText("SHOT=020, SEQ=ab")
        section.context.editingFinished.emit()
        assert h.session.scene.get_node(shot).attrs["ocio_context"] == {"SEQ": "ab", "SHOT": "020"}
        assert h.run("ocio.context", [image]) == {"SEQ": "ab", "SHOT": "020"}
        section.context.setText("nonsense")
        section.context.editingFinished.emit()
        assert h.session.scene.get_node(shot).attrs["ocio_context"] == {"SEQ": "ab", "SHOT": "020"}, "kept"
        assert section.context.text() == "SEQ=ab, SHOT=020", "put back"
        h.select([image])
        h.refresh()
        assert not h.section("image_color").form.isRowVisible(h.section("image_color").context), "images: no field"
    finally:
        _fresh(h)
        h.close()


def test_view_changes_reapply_instead_of_decoding_again():
    """A view (or grade) change puts the stored pixels through the new colour: the file isn't
    decoded again, and the result matches a fresh decode within a level."""
    if not HAVE_OCIO:
        skip("needs PyOpenColorIO, OpenEXR and numpy")
    from pixelref.builtins.exr import decode
    from pixelref.builtins.image.ui import STORED

    exr = _write_exr("reapply.exr")
    png = _write_picture("reapply.png")
    h = make()
    try:
        _fresh(h)
        h.run("ocio.set", input="ACEScg")
        e = h.run("image.import_image", exr.as_posix(), [0.0, 0.0], embed=False)
        p = h.run("image.import_image", png.as_posix(), [300.0, 0.0], embed=False)
        h.refresh()
        _shown(h, e).pixmap()
        _shown(h, p).pixmap()
        h.run("ocio.set_grade", [p], slope=[1.1, 1.0, 1.0])  # an sRGB PNG on an sRGB view: managed once graded
        h.refresh()
        _shown(h, p).pixmap()
        float_reads, stored_reads = decode.FLOATS.reads, STORED.reads
        h.run("ocio.set", view="Raw")
        h.run("ocio.clear_grade", [p])
        h.run("ocio.set_grade", [p], slope=[1.0, 1.0, 1.0001])
        h.refresh()
        raw_exr, raw_png = _pixels(_shown(h, e).pixmap().toImage()), _pixels(_shown(h, p).pixmap().toImage())
        h.run("ocio.set_grade", [p], slope=[1.2, 1.0, 0.9])
        h.refresh()
        graded_png = _pixels(_shown(h, p).pixmap().toImage())
        assert decode.FLOATS.reads == float_reads, "the EXR's float pixels were kept"
        assert STORED.reads == stored_reads, "the PNG wasn't decoded again"
        # The same as decoding afresh.
        STORED.clear()
        decode.FLOATS.clear()
        h.run("ocio.set_grade", [p], slope=[1.0, 1.0, 1.0001])
        h.refresh()
        assert STORED.reads > stored_reads
        assert _opaque_diff(_pixels(_shown(h, p).pixmap().toImage()), raw_png) <= 1
        assert _opaque_diff(_pixels(_shown(h, e).pixmap().toImage()), raw_exr) <= 1
        assert _opaque_diff(graded_png, raw_png) > 1, "the grade showed"
    finally:
        _fresh(h)
        h.close()
