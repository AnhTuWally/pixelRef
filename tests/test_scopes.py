"""Colour scopes: the analysis maths (numpy only) and the Scopes panel following the selection."""

from __future__ import annotations

from harness import APP, QTest, make, raises, skip

from pixelref.core.errors import CommandError

try:
    import numpy as np
except ImportError:  # pragma: no cover - numpy ships with pixelRef
    np = None


def _need_numpy() -> None:
    if np is None:
        skip("numpy isn't installed")


def _solid(r: int, g: int, b: int, a: int = 255, size: int = 8):
    image = np.zeros((size, size, 4), np.uint8)
    image[...] = (r, g, b, a)
    return image


# ---- Analysis ---------------------------------------------------------------------------------


def test_histogram_hue_and_vectorscope_of_pure_red():
    _need_numpy()
    from pixelref.builtins.scopes import analysis as an

    rgb = an.pixels(_solid(255, 0, 0))
    hist = an.histogram(rgb)
    assert hist["r"].argmax() == 255 and hist["g"].argmax() == 0 and hist["b"].argmax() == 0
    assert hist["luma"].argmax() == int(0.2126 * 256)
    hue, sat, val = an.hsv(rgb)
    assert float(hue[0]) == 0.0 and float(sat[0]) == 1.0 and float(val[0]) == 1.0
    assert an.hue_histogram(rgb).argmax() == 0
    counts, colour = an.vectorscope(rgb, size=64)
    y, x = np.unravel_index(counts.argmax(), counts.shape)
    fx, fy = an.vectorscope_point((1.0, 0.0, 0.0))
    assert (x, y) == (int(fx * 64), int(fy * 64))
    assert y < 32 and x < 32, "red sits up and to the left of centre"
    assert colour[y, x].tolist() == [1.0, 0.0, 0.0]


def test_grey_ramp_is_neutral_flat_and_diagonal():
    _need_numpy()
    from pixelref.builtins.scopes import analysis as an

    ramp = np.zeros((4, 256, 4), np.uint8)
    ramp[..., :3] = np.arange(256, dtype=np.uint8)[None, :, None]
    ramp[..., 3] = 255
    rgb = an.pixels(ramp)
    hist = an.histogram(rgb)
    assert hist["luma"].min() == hist["luma"].max() == 4, "every level once per row"
    counts, _colour = an.vectorscope(rgb, size=64)
    assert counts[32, 32] == counts.sum(), "greys have no chroma"
    assert an.hue_histogram(rgb).sum() == 0, "greys have no hue"
    image, mask = an.image_rgb(ramp)
    wave = an.waveform(image, mask, columns=256, rows=256)
    assert wave.shape == (1, 256, 256)
    assert [int(wave[0, :, x].argmax()) for x in (0, 128, 255)] == [0, 128, 255]
    parade = an.waveform(image, mask, columns=16, rows=16, parade=True)
    assert parade.shape == (3, 16, 16) and parade.sum() == 3 * 4 * 256
    tones = an.tone_split(rgb)
    assert all(abs(tones[k] - 1 / 3) < 0.01 for k in ("shadows", "midtones", "highlights"))


def test_transparent_pixels_are_left_out():
    _need_numpy()
    from pixelref.builtins.scopes import analysis as an

    image = _solid(0, 255, 0)
    image[:4] = (255, 0, 0, 0)  # transparent red: not counted
    rgb = an.pixels(image)
    assert len(rgb) == 32 and an.histogram(rgb)["r"][255] == 0
    _rgb, mask = an.image_rgb(image)
    assert int(an.waveform(_rgb, mask).sum()) == 32


def test_palette_finds_the_dominant_colours_and_their_shares():
    _need_numpy()
    from pixelref.builtins.scopes import analysis as an

    image = np.zeros((20, 20, 4), np.uint8)
    image[..., 3] = 255
    image[:15] = (200, 30, 30, 255)
    image[15:] = (20, 40, 180, 255)
    image[15:, :2] = (22, 42, 182, 255)  # nearly the same blue: joins its cluster
    palette = an.palette(an.pixels(image), count=4)
    assert len(palette) == 2
    (red, red_share), (blue, blue_share) = palette
    assert red == (200, 30, 30) and abs(red_share - 0.75) < 1e-6
    assert abs(blue[2] - 180) <= 2 and abs(blue_share - 0.25) < 1e-6
    assert an.palette(an.pixels(_solid(0, 0, 0, a=0))) == []


def test_chromaticity_puts_primaries_on_their_gamut_corners_and_greys_on_white():
    _need_numpy()
    from pixelref.builtins.scopes import analysis as an

    colours = np.array([[1, 0, 0], [0, 1, 0], [0, 0, 1], [0.5, 0.5, 0.5], [0, 0, 0]], dtype=np.float32)
    x, y, mask = an.xy(colours)
    for index, corner in enumerate(an.GAMUTS["sRGB"]):
        assert abs(x[index] - corner[0]) < 1e-3 and abs(y[index] - corner[1]) < 1e-3
    assert abs(x[3] - an.WHITE_D65[0]) < 1e-3 and abs(y[3] - an.WHITE_D65[1]) < 1e-3
    assert mask.tolist() == [True, True, True, True, False], "black has no chromaticity"
    counts, colour = an.chromaticity(colours, width=80)
    assert counts.shape == (90, 80) and counts.sum() == 4
    reds = np.argwhere((colour[..., 0] == 1.0) & (counts == 1))
    assert len(reds) == 1
    row, col = reds[0]
    assert abs((col + 0.5) / 80 * an.XY_WIDTH - 0.64) <= an.XY_WIDTH / 80
    assert abs((1 - (row + 0.5) / 90) * an.XY_HEIGHT - 0.33) <= an.XY_HEIGHT / 90
    field = an.xy_field(40)
    assert field.shape == (45, 40, 4) and field[..., 3].min() == 255
    # Every sRGB corner lies inside the spectral locus, and so does white.
    from PySide6.QtCore import QPointF, Qt
    from PySide6.QtGui import QPolygonF

    locus = QPolygonF([QPointF(*p) for p in an.LOCUS])
    for point in (*an.GAMUTS["sRGB"], an.WHITE_D65):  # P3 red lies on the locus itself
        assert locus.containsPoint(QPointF(*point), Qt.OddEvenFill), point


def test_density_picture_shows_every_counted_cell():
    _need_numpy()
    from pixelref.builtins.scopes import analysis as an

    counts = np.array([[0, 1], [10, 10000]])
    picture = an.density_rgba(counts, (1.0, 0.5, 0.0))
    assert picture.shape == (2, 2, 4) and picture.dtype == np.uint8
    assert picture[0, 0, 3] == 0 and picture[0, 1, 3] > 0
    assert picture[0, 1, 3] < picture[1, 0, 3] <= picture[1, 1, 3] == 255
    assert picture[1, 1, :3].tolist() == [255, 127, 0]


# ---- The panel -------------------------------------------------------------------------------------


def _panel(h):
    from pixelref.builtins.scopes.widgets import ScopesPanel

    widget = h.app.panels.mains.get("scopes")
    assert isinstance(widget, ScopesPanel), widget
    return widget


def _settle(h) -> None:
    APP.processEvents()
    QTest.qWait(160)  # the debounce
    APP.processEvents()


def test_panel_follows_the_selection_and_switches_modes():
    _need_numpy()
    h = make()
    try:
        h.add_image("Red", 0, 0, w=64, h=32)
        h.add_image("Blue", 100, 0, w=48, h=48)
        assert h.app.panels.mode("scopes") == "hidden", "hidden until asked for"
        assert h.run("scopes.toggle") == "floating", "floats the first time"
        _settle(h)
        panel = _panel(h)
        assert panel.isVisible() and panel.samples.empty
        assert "No image" in panel.status.text()
        h.select(["Red", "Blue"])
        _settle(h)
        assert panel.samples.names == ["Red", "Blue"]
        assert panel.status.text().startswith("2 images")
        hist = panel.data()["hist"]
        assert hist["r"].argmax() == 0xC0, "make_png fills #c04040"
        for mode in ("waveform", "vector", "hue", "chromaticity"):
            panel.set_mode(mode)
            assert panel.data(), mode
            panel.view.grab()  # paints without errors
        assert h.session.settings.value("plugins/scopes/mode") == "chromaticity"
        panel.set_mode("hue")
        assert panel.data()["palette"][0][0] == (0xC0, 0x40, 0x40)
        h.run("scopes.show", "histogram")
        assert panel.mode == "histogram"
        h.select([])
        _settle(h)
        assert panel.samples.empty and not panel.data()
        assert h.run("scopes.toggle") == "hidden"
        with raises(CommandError, "mode must be one of"):
            h.run("scopes.show", "nope")
    finally:
        h.close()


def test_scopes_follow_a_crop():
    _need_numpy()
    h = make()
    try:
        h.add_image("Photo", 0, 0, w=100, h=50)
        h.run("scopes.toggle")
        h.select(["Photo"])
        _settle(h)
        panel = _panel(h)
        assert panel.samples.images[0].shape[:2] == (50, 100)
        h.run("set_attr", "Photo", "crop", [10, 5, 40, 20])
        h.refresh()
        _settle(h)
        assert panel.samples.images[0].shape[:2] == (20, 40)
    finally:
        h.close()


# ---- Scope nodes --------------------------------------------------------------------------------------


def _wait_nodes(h) -> None:
    h.refresh()
    for _ in range(3):
        QTest.qWait(10)
        APP.processEvents()


def test_scope_node_shows_the_images_linked_to_it():
    _need_numpy()
    from pixelref.builtins.scopes.node_ui import ScopeNodeItem

    h = make()
    try:
        h.add_image("Red", 0, 0, w=64, h=32)
        h.add_image("Green", 0, 200, w=40, h=40)
        h.select(["Red"])
        scope = h.run("scopes.add")
        _wait_nodes(h)
        assert h.type_of(scope) == "scope" and h.sel() == [scope]
        assert h.run("scopes.sources", scope) == ["Red"]
        assert h.attr(scope, "translate")[0] > 64, "placed to the right of the image"
        item = h.item(scope)
        assert isinstance(item, ScopeNodeItem)
        assert item.scope.data["hist"]["r"].argmax() == 0xC0
        assert item.header == "Histogram · Red"
        # A link drawn by hand, the other way round, adds an image (pooled).
        h.run("links.connect", scope, "Green")
        _wait_nodes(h)
        assert h.run("scopes.sources", scope) == ["Red", "Green"]
        assert h.item(scope).header == "Histogram · Red +1"
        assert int(h.item(scope).scope.data["count"]) > 64 * 32
        # A mode change keeps the item and recomputes.
        h.run("set_attr", scope, "mode", "vector")
        _wait_nodes(h)
        assert h.item(scope).scope.data.get("_mode") == "vector" and "picture" in h.item(scope).scope.data
        for mode in ("waveform", "hue", "chromaticity", "histogram"):
            h.run("set_attr", scope, "mode", mode)
            _wait_nodes(h)
            assert h.item(scope).scope.data.get("_mode") == mode, mode
        h.grab()  # paints on the canvas without errors
        # Deleting the links empties it.
        h.run("delete", h.nodes_of("link"))
        _wait_nodes(h)
        assert h.run("scopes.sources", scope) == []
        assert not h.item(scope).scope.data and "Link an image" in h.item(scope).scope.message
        h.undo()
        _wait_nodes(h)
        assert h.run("scopes.sources", scope) == ["Red", "Green"]
    finally:
        h.close()


def test_scope_node_links_to_groups_saves_and_cycles_modes():
    _need_numpy()
    from pixelref.builtins.scopes.node_ui import ScopeNodeItem

    h = make()
    try:
        h.add_image("A", 0, 0, w=30, h=30)
        h.add_image("B", 50, 0, w=30, h=30)
        group = h.run("grouping.group", ["A", "B"])
        h.refresh()
        scope = h.run("scopes.add", group, mode="hue")
        _wait_nodes(h)
        assert h.run("scopes.sources", scope) == ["A", "B"]
        assert h.attr(scope, "mode") == "hue" and h.item(scope).scope.data["palette"]
        assert h.item(scope).header == "Hue · A +1"
        h.run("set_attr", scope, "title", "Grade")
        _wait_nodes(h)
        assert h.item(scope).header == "Hue · Grade"
        # Double-click cycles the mode.
        item = h.item(scope)
        assert h.app.canvas.node_uis["scope"].double_click(h.view, item)
        assert h.attr(scope, "mode") == "chromaticity"
        assert h.app.canvas.node_uis["scope"].double_click(h.view, h.item(scope))
        assert h.attr(scope, "mode") == "histogram", "the last mode wraps round to the first"
        path = h.work / "scoped.pxref"
        assert h.save_to(path)
        assert h.open(path)
        _wait_nodes(h)
        assert h.type_of(scope) == "scope" and h.run("scopes.sources", scope) == ["A", "B"]
        assert isinstance(h.item(scope), ScopeNodeItem) and h.item(scope).scope.data
        with raises(CommandError, "Select an image"):
            h.run("scopes.add", [])
        with raises(CommandError, "isn't a scope"):
            h.run("scopes.sources", "A")
    finally:
        h.close()


def test_scope_node_resizes_from_its_handles():
    _need_numpy()
    from pixelref.builtins.scopes.nodes import DEFAULT_SIZE, MIN_SIZE

    h = make()
    try:
        h.add_image("Photo", 0, 0, w=40, h=40)
        scope = h.run("scopes.add", "Photo")
        h.run("set_attr", scope, "translate", [0.0, 100.0])
        _wait_nodes(h)
        h.select([scope])
        x, y = 0.0, 100.0
        w, hh = DEFAULT_SIZE
        h.drag(h.vp(x + w, y + hh), h.vp(x + w + 100, y + hh + 50))  # bottom-right handle
        APP.processEvents()
        assert h.attr(scope, "size") == [w + 100, hh + 50], h.attr(scope, "size")
        assert h.attr(scope, "scale") == [1.0, 1.0], "resized, not scaled"
        h.drag(h.vp(x, y + (hh + 50) / 2), h.vp(x + 2000, y + (hh + 50) / 2))  # left edge past the right
        APP.processEvents()
        size = h.attr(scope, "size")
        assert size[0] == MIN_SIZE[0] and size[1] == hh + 50
        assert abs(h.attr(scope, "translate")[0] - (x + w + 100 - MIN_SIZE[0])) < 0.01
    finally:
        h.close()


def test_scopes_see_the_effects_drawn_on_an_image():
    _need_numpy()
    h = make()
    try:
        h.add_image("Photo", 0, 0, w=64, h=32)  # #c04040
        scope = h.run("scopes.add", "Photo")
        h.run("scopes.toggle")
        h.select(["Photo"])
        _settle(h)
        _wait_nodes(h)
        panel = _panel(h)

        def peaks() -> tuple[int, int, int]:
            hist = panel.data()["hist"]
            return int(hist["r"].argmax()), int(hist["g"].argmax()), int(hist["b"].argmax())

        def node_peaks() -> tuple[int, int, int]:
            hist = h.item(scope).scope.data["hist"]
            return int(hist["r"].argmax()), int(hist["g"].argmax()), int(hist["b"].argmax())

        assert peaks() == node_peaks() == (0xC0, 0x40, 0x40)
        h.run("effects.add", "grayscale", ["Photo"])
        _settle(h)
        _wait_nodes(h)
        r, g, b = peaks()
        assert r == g == b and 0x40 < r < 0xC0, "grayscale: one grey level"
        assert node_peaks() == (r, g, b), "the scope node sees the effect too"
        h.run("effects.mute", ["Photo"], on=True)
        _settle(h)
        _wait_nodes(h)
        assert peaks() == node_peaks() == (0xC0, 0x40, 0x40), "muted effects aren't drawn"
        h.run("effects.mute", ["Photo"], on=False)
        h.run("effects.show", False)
        _settle(h)
        _wait_nodes(h)
        assert peaks() == (0xC0, 0x40, 0x40), "Show Effects off"
        h.run("effects.show", True)
        _settle(h)
        _wait_nodes(h)
        assert peaks()[0] == peaks()[1], "and back on"
    finally:
        h.close()


def test_chromaticity_of_xyz_plots_colours_outside_srgb():
    _need_numpy()
    from pixelref.builtins.scopes import analysis as an
    from pixelref.builtins.scopes.source import linear_709_to_xyz
    from pixelref.builtins.scopes.widgets import Samples, chromaticity

    # Rec.2020 green, as linear Rec.709: a negative red and blue, which 8-bit pixels can't hold.
    green = np.array([[-0.5876, 1.1329, -0.1006]]) @ linear_709_to_xyz().T
    x, y, mask = an.xy_of_xyz(green)
    assert mask[0] and abs(x[0] - 0.170) < 2e-3 and abs(y[0] - 0.797) < 2e-3
    samples = Samples(images=[_solid(0, 255, 0, size=2), _solid(0, 255, 0, size=2)], names=["Hdr", "Png"],
                      xyz=[lambda: np.repeat(green, 4, axis=0), None])
    shown, _colour, used = chromaticity(samples, use_stored=False)
    assert used == 0 and len(np.nonzero(shown)[0]) == 1, "as shown: both at the sRGB green corner"
    counts, _colour, used = chromaticity(samples)
    assert used == 1
    height, width = counts.shape
    rows, cols = np.nonzero(counts)
    spots = sorted(((c + 0.5) / width * an.XY_WIDTH, (1 - (r + 0.5) / height) * an.XY_HEIGHT) for r, c in zip(rows, cols))
    assert len(spots) == 2 and counts.sum() == 8
    assert abs(spots[0][1] - 0.797) < 0.01, "the stored colour: at the Rec.2020 corner"
    assert abs(spots[1][1] - 0.600) < 0.01, "the PNG's display pixels: at the sRGB corner"


def test_hdr_images_plot_their_stored_colours_in_their_input_space():
    _need_numpy()
    import importlib.util

    if not all(importlib.util.find_spec(m) for m in ("PyOpenColorIO", "OpenEXR")):
        skip("needs PyOpenColorIO and OpenEXR")
    import OpenEXR
    from harness import TMP

    from pixelref.builtins.scopes import analysis as an

    rgba = np.zeros((16, 16, 4), "f")
    rgba[..., 1] = 1.0  # pure ACEScg (AP1) green: x 0.165, y 0.830 (D60), about 0.159, 0.839 adapted to D65
    rgba[..., 3] = 1.0
    path = TMP / "scopes_ap1_green.exr"
    OpenEXR.File({"compression": OpenEXR.ZIP_COMPRESSION, "type": OpenEXR.scanlineimage},
                 {"RGBA": rgba}).write(str(path))
    h = make()
    try:
        api = h.service("color")
        for pref in ("mode", "config", "display", "view", "look", "input", "lut", "rules", "context"):
            api.prefs.remove(pref)
        api._prefs = None
        api.changed()
        h.run("ocio.set", mode="ocio")
        name = h.run("image.import_image", path.as_posix(), [0.0, 0.0], embed=False)
        h.run("exr.set_view", [name], colorspace="ACEScg")
        h.refresh()
        h.run("scopes.toggle")
        h.select([name])
        _settle(h)
        panel = _panel(h)
        stored = panel.samples.xyz[0]()
        assert stored is not None and stored.shape == (256, 3)
        x, y, _mask = an.xy_of_xyz(stored[:1])
        assert abs(x[0] - 0.159) < 3e-3 and abs(y[0] - 0.839) < 3e-3, (x, y)
        panel.set_mode("chromaticity")
        assert panel.data()["plotted"] == 256 and panel.data()["stored"] == 1
        assert panel.status.text().endswith("· stored colours")
        panel.xy_source_combo.setCurrentIndex(1)  # As shown
        assert panel.options["xy_source"] == "shown" and panel.data()["stored"] == 0
        assert panel.status.text().endswith("· as shown")
        panel.xy_source_combo.setCurrentIndex(0)
        assert panel.data()["stored"] == 1
        h.run("exr.set_view", [name], channel="luma")
        _settle(h)
        assert panel.samples.xyz[0]() is None, "one channel as grey: the display pixels"
        assert panel.status.text().endswith("as shown (no stored colours)")
        h.run("ocio.set", mode="builtin")
        h.run("exr.set_view", [name], channel="rgb")
        h.refresh()
        _settle(h)
        x, y, _mask = an.xy_of_xyz(panel.samples.xyz[0]()[:1])
        assert abs(x[0] - 0.300) < 3e-3 and abs(y[0] - 0.600) < 3e-3, "colour management off: linear Rec.709"
        panel.set_mode("histogram")  # the mode is a setting: leave it as the other tests expect
    finally:
        h.close()


# ---- Sequences and movies -----------------------------------------------------------------------------


def _wait_frames(h, ms: int = 150) -> None:
    """Let the throttled frame refresh run (at most FRAME_RATE a second). No canvas refresh:
    that rebuilds the items, and a rebuilt sequence starts again at its first frame."""
    QTest.qWait(ms)
    APP.processEvents()


def test_scope_node_follows_the_frame_of_an_image_sequence():
    _need_numpy()
    from PySide6.QtGui import QColor, QImage

    from harness import tmp_dir

    h = make()
    try:
        folder = tmp_dir()
        colours = {1: "#ff0000", 2: "#00ff00", 3: "#0000ff"}
        for frame, colour in colours.items():
            image = QImage(48, 24, QImage.Format_RGB32)
            image.fill(QColor(colour))
            image.save(str(folder / f"shot.{frame:04d}.png"))
        seq = h.run("sequence.import_sequence", str(folder / "shot.####.png"), [0.0, 0.0])
        h.select([seq])
        scope = h.run("scopes.add")
        _wait_nodes(h)
        assert h.run("scopes.sources", scope) == [seq]
        hist = h.item(scope).scope.data["hist"]
        assert hist["r"].argmax() == 255 and hist["g"].argmax() == 0, "frame 1 is red"
        for frame, channel in ((2, "g"), (3, "b"), (1, "r")):
            h.item(seq).go_to_frame(frame)
            _wait_frames(h)
            hist = h.item(scope).scope.data["hist"]
            assert hist[channel].argmax() == 255, (frame, channel)
            others = [c for c in "rgb" if c != channel]
            assert all(hist[c].argmax() == 0 for c in others), (frame, channel)
        # Inside a linked group, a sequence counts like an image.
        group = h.run("group", [seq])
        h.run("delete", h.nodes_of("link"))
        h.run("links.connect", group, scope)
        _wait_nodes(h)
        assert h.run("scopes.sources", scope) == [seq]
    finally:
        h.close()


class _FakeMovie:
    """Just what the scopes read from a movie item: the frame on screen."""

    animated = True

    def __init__(self, image) -> None:
        self.image = image

    def frame_image(self):
        return self.image


def test_movie_frames_are_read_whole_and_shrunk():
    _need_numpy()
    from PySide6.QtGui import QColor, QImage

    from pixelref.builtins.scopes.source import MAX_SIDE, PixelSource

    source = PixelSource()
    image = QImage(1024, 256, QImage.Format_RGB32)
    image.fill(QColor("#00ff00"))
    movie = _FakeMovie(image)
    rgba = source.rgba("Clip", movie)
    assert rgba.shape == (MAX_SIDE // 4, MAX_SIDE, 4)
    assert (rgba[..., 1] == 255).all() and (rgba[..., 0] == 0).all()
    assert source.rgba("Clip", movie) is rgba, "the same frame comes from the cache"
    other = QImage(64, 64, QImage.Format_RGB32)
    other.fill(QColor("#0000ff"))
    movie.image = other
    assert source.rgba("Clip", movie)[0, 0, 2] == 255, "a new frame is read again"
    movie.image = None
    assert source.rgba("Clip", movie) is None, "no frame yet: nothing to show"


def test_scope_node_shows_a_playing_movie():
    _need_numpy()
    from test_movie import _tiny_real_video, _wait_until

    h = make()
    try:
        path = _tiny_real_video("ScopeClip.mp4")
        clip = h.create("movie", "Clip", path=path.as_posix(), translate=[0.0, 0.0])
        movie = h.item(clip)
        assert _wait_until(lambda: movie.frame_image() is not None), "the clip should decode"
        h.select([clip])
        scope = h.run("scopes.add")
        _wait_nodes(h)
        movie = h.item(clip)  # rebuilt by the refresh
        assert _wait_until(lambda: movie.frame_image() is not None)
        assert h.run("scopes.sources", scope) == [clip]
        assert _wait_until(lambda: bool(h.item(scope).scope.data)), "the scope shows the frame"
        assert int(h.item(scope).scope.data["count"]) == 32 * 24
        assert h.item(scope).header == "Histogram · Clip"
        # Stepping to another frame recomputes the scope.
        before = h.item(scope).signature
        h.select([clip])
        h.run("playback.go_to_frame", 4)
        assert _wait_until(lambda: h.item(scope).signature != before), "the scope follows the frame"
    finally:
        h.close()


def test_panel_follows_a_selected_sequence_and_movie():
    _need_numpy()
    from PySide6.QtGui import QColor, QImage

    from harness import tmp_dir
    from test_movie import _tiny_real_video, _wait_until

    h = make()
    try:
        folder = tmp_dir()
        for frame, colour in {1: "#ff0000", 2: "#00ff00", 3: "#0000ff"}.items():
            image = QImage(48, 24, QImage.Format_RGB32)
            image.fill(QColor(colour))
            image.save(str(folder / f"shot.{frame:04d}.png"))
        seq = h.run("sequence.import_sequence", str(folder / "shot.####.png"), [0.0, 0.0])
        path = _tiny_real_video("PanelClip.mp4")
        clip = h.create("movie", "Clip", path=path.as_posix(), translate=[200.0, 0.0])
        h.run("scopes.toggle")
        h.select([seq])
        _settle(h)
        panel = _panel(h)
        assert panel.samples.names == [seq]
        assert panel.data()["hist"]["r"].argmax() == 255, "frame 1 is red"
        for frame, channel in ((2, "g"), (3, "b")):
            h.item(seq).go_to_frame(frame)
            _settle(h)
            assert panel.data()["hist"][channel].argmax() == 255, (frame, channel)
        # A movie: the frame on screen, followed when it changes.
        movie = h.item(clip)
        assert _wait_until(lambda: movie.frame_image() is not None), "the clip should decode"
        h.select([clip])
        assert _wait_until(lambda: panel.samples.names == [clip]), "the panel shows the movie"
        assert panel.status.text().startswith("1 image")
        before = panel.samples.images[0]
        h.run("playback.go_to_frame", 4)
        assert _wait_until(lambda: panel.samples.images[0] is not before), "the panel follows the frame"
    finally:
        h.close()


# ---- Stored colours of sequences and movies -----------------------------------------------------------


def test_video_frames_are_read_in_their_stream_primaries():
    _need_numpy()
    from PySide6.QtGui import QColor, QImage

    from pixelref.builtins.scopes import analysis as an
    from pixelref.builtins.scopes.source import PixelSource, video_xyz

    green = np.array([[0, 255, 0]], np.uint8)
    for primaries, corner in (("BT709", (0.300, 0.600)), ("BT2020", (0.170, 0.797)), ("Undefined", (0.300, 0.600))):
        x, y, _mask = an.xy_of_xyz(video_xyz(green, primaries, "BT709"))
        assert abs(x[0] - corner[0]) < 1e-3 and abs(y[0] - corner[1]) < 1e-3, primaries
    x, y, _mask = an.xy_of_xyz(video_xyz(np.array([[200, 200, 200]], np.uint8), "BT2020", "ST2084"))
    assert abs(x[0] - 0.3127) < 1e-3 and abs(y[0] - 0.3290) < 1e-3, "greys stay on the white point"

    class Movie(_FakeMovie):
        tags = ("BT2020", "BT709")

        def frame_colour(self):
            return self.tags

    image = QImage(32, 16, QImage.Format_RGB32)
    image.fill(QColor("#00ff00"))
    movie = Movie(image)
    source = PixelSource()

    class Node:
        node_type = "movie"
        attrs: dict = {}

    stored = source.stored("Clip", movie, Node())
    assert callable(stored)
    x, y, _mask = an.xy_of_xyz(stored()[:1])
    assert abs(y[0] - 0.797) < 1e-3, "a Rec.2020 video's green is Rec.2020 green"
    movie.tags = ("BT709", "BT709")
    x, y, _mask = an.xy_of_xyz(stored()[:1])
    assert abs(y[0] - 0.600) < 1e-3, "retagged: read again"


def test_real_movie_frames_carry_their_colour_tags():
    _need_numpy()
    from test_movie import _tiny_real_video, _wait_until

    h = make()
    try:
        clip = h.create("movie", "Clip", path=_tiny_real_video("TagClip.mp4").as_posix(), translate=[0.0, 0.0])
        movie = h.item(clip)
        assert _wait_until(lambda: movie.frame_image() is not None), "the clip should decode"
        primaries, transfer = movie.frame_colour()
        assert isinstance(primaries, str) and isinstance(transfer, str) and "_" not in primaries
        h.run("scopes.toggle")
        h.select([clip])
        assert _wait_until(lambda: h.app.panels.mains["scopes"].samples.names == [clip])
        panel = _panel(h)
        stored = panel.samples.xyz[0]()
        assert stored is not None and len(stored) == 32 * 24
    finally:
        h.close()


def test_exr_sequences_plot_the_stored_colours_of_the_frame_shown():
    _need_numpy()
    import importlib.util

    if not all(importlib.util.find_spec(m) for m in ("PyOpenColorIO", "OpenEXR")):
        skip("needs PyOpenColorIO and OpenEXR")
    import OpenEXR

    from harness import tmp_dir
    from pixelref.builtins.scopes import analysis as an

    folder = tmp_dir()
    for frame, channel in ((1, 1), (2, 0)):  # frame 1: Rec.2020 green, frame 2: Rec.2020 red
        rgba = np.zeros((8, 16, 4), "f")
        rgba[..., channel] = 1.0
        rgba[..., 3] = 1.0
        OpenEXR.File({"compression": OpenEXR.ZIP_COMPRESSION, "type": OpenEXR.scanlineimage},
                     {"RGBA": rgba}).write(str(folder / f"plate.{frame:04d}.exr"))
    h = make()
    try:
        api = h.service("color")
        for pref in ("mode", "config", "display", "view", "look", "input", "lut", "rules", "context"):
            api.prefs.remove(pref)
        api._prefs = None
        api.changed()
        h.run("ocio.set", mode="ocio")
        seq = h.run("sequence.import_sequence", str(folder / "plate.####.exr"), [0.0, 0.0])
        h.run("exr.set_view", [seq], colorspace="Linear Rec.2020")
        h.refresh()
        h.run("scopes.toggle")
        h.select([seq])
        _settle(h)
        panel = _panel(h)
        panel.set_mode("chromaticity")

        def corner() -> tuple[float, float]:
            x, y, _mask = an.xy_of_xyz(panel.samples.xyz[0]()[:1])
            return round(float(x[0]), 3), round(float(y[0]), 3)

        assert corner() == (0.170, 0.797), corner()
        assert panel.data()["stored"] == 1
        h.item(seq).go_to_frame(2)
        _settle(h)
        assert corner() == (0.708, 0.292), "the scope follows the frame's file"
        scope = h.run("scopes.add", seq, mode="chromaticity")
        _wait_nodes(h)
        assert h.item(scope).scope.data["stored"] == 1
        h.run("set_attr", scope, "xy_source", "shown")
        _wait_nodes(h)
        assert h.item(scope).scope.data["stored"] == 0, "the scope node's switch"
        panel.set_mode("histogram")
    finally:
        h.close()
