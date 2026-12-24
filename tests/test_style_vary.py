"""Vary Style: readable, distinct styles (builtins/style_vary)."""

from __future__ import annotations

import itertools
import itertools
import random

from harness import make

from pixelref.builtins.style_vary import palette, suggest_styles
from pixelref.plugin_api import StyleProfile

DARK, GREY, LIGHT = (23, 25, 29), (128, 128, 128), (255, 255, 255)

MARKER = StyleProfile("marker", colors=("fill",), text_pairs=(("text", "fill"),),
                      borders=(("edge", "edge_width", "fill"),), choices={"shape": ("circle", "rounded", "square")},
                      optional_choices={"label": ("number", "upper", "lower", "roman")})


def test_contrast_matches_wcag():
    assert round(palette.contrast((0, 0, 0), (255, 255, 255)), 2) == 21.0
    assert palette.contrast((10, 20, 30), (10, 20, 30)) == 1.0
    # #767676 on white is the well-known 4.54:1 grey.
    assert round(palette.contrast((0x76, 0x76, 0x76), (255, 255, 255)), 2) == 4.54
    assert round(palette.luminance((255, 255, 255)), 4) == 1.0


def test_text_on_any_fill_reads_at_aa():
    for r, g, b in itertools.product(range(0, 256, 17), repeat=3):
        fill = (r, g, b)
        assert palette.contrast(palette.text_on(fill), fill) >= palette.TEXT_CONTRAST, fill
    assert palette.text_on((20, 20, 120)) == palette.WHITE
    assert palette.text_on((250, 240, 120)) == palette.BLACK


def test_border_only_when_the_fill_blends_into_the_background():
    edge, width = palette.border_for((235, 64, 52), DARK, (255, 255, 255), 2.0)
    assert edge == (255, 255, 255) and width == 2.0  # reads already: kept
    edge, width = palette.border_for((30, 30, 34), DARK, None, 0.0)
    assert palette.contrast(edge, DARK) >= 3.0 and width >= 2.0
    edge, _ = palette.border_for((250, 250, 250), LIGHT, None, 1.0)
    assert edge == palette.BLACK


def test_picked_colors_are_apart_and_readable_on_every_background():
    for background in (DARK, GREY, LIGHT):
        picks = palette.pick_colors(6, background=background, rng=random.Random(4))
        colors = [c for c, _d, _cvd in picks]
        assert len(set(colors)) == 6
        for color in colors:
            assert palette.contrast(color, background) >= 3.0, (background, color)
        # Mid-grey leaves only very light and very dark colours readable: they pack closer.
        apart = palette.DISTINCT if background != GREY else 0.08
        for a, b in itertools.combinations(colors, 2):
            assert palette.distance(a, b) >= apart, (background, a, b)


def test_seeded_results_repeat():
    a = palette.pick_colors(4, rng=random.Random(11))
    b = palette.pick_colors(4, rng=random.Random(11))
    assert a == b
    one = suggest_styles(MARKER, 3, [], DARK, random.Random(5))
    two = suggest_styles(MARKER, 3, [], DARK, random.Random(5))
    assert one == two


def test_suggested_styles_are_readable():
    styles = suggest_styles(MARKER, 5, [{"fill": [235, 64, 52], "shape": "circle"}], DARK, random.Random(1))
    for style in styles:
        assert palette.contrast(style["text"], style["fill"]) >= 4.5
        assert palette.contrast(style["fill"], DARK) >= 3.0 or palette.contrast(style["edge"], DARK) >= 3.0
        assert "label" not in style, "optional attributes only when asked"
    asked = suggest_styles(MARKER, 1, [], DARK, random.Random(1), optional=True)[0]
    assert asked["label"] in MARKER.optional_choices["label"]


def test_colour_blind_collision_forces_another_shape():
    # Red and green differ plainly but collapse together for a deuteranope.
    red, green = (200, 60, 50), (90, 150, 50)
    assert palette.distance(red, green) >= palette.DISTINCT
    assert palette.cvd_distance(red, green) < palette.CVD_DISTINCT * 2
    one_hue = StyleProfile("marker", colors=("fill",), choices={"shape": ("circle", "rounded", "square")})
    rng = random.Random(0)
    # So many circles that no colour is left which a colour-blind viewer can tell from all of them: the shape
    # must differ.
    avoid = [{"fill": list(c), "shape": "circle"} for c in itertools.product((40, 100, 160, 220), repeat=3)]
    collided = 0
    for _ in range(5):
        style = suggest_styles(one_hue, 1, avoid, DARK, rng)[0]
        if any(palette.cvd_distance(style["fill"], a["fill"]) < palette.CVD_DISTINCT for a in avoid):
            collided += 1
            assert style["shape"] != "circle"
    assert collided


def test_many_styles_stay_unique_combinations():
    styles = suggest_styles(MARKER, 14, [], DARK, random.Random(3))
    keys = set()
    for i, style in enumerate(styles):
        clean = {k: v for k, v in style.items() if not k.startswith("_")}
        key = (tuple(clean["fill"]), clean["shape"], tuple(clean["edge"]), clean["edge_width"])
        assert key not in keys, i
        keys.add(key)
        # A style that collides on colour differs in shape from the one it is close to.
        if "_close_to" not in style:
            for j, other in enumerate(styles[:i]):
                if palette.distance(other["fill"], style["fill"]) < palette.DISTINCT:
                    assert other["shape"] != style["shape"], (i, j)
    assert any("_warning" in s for s in suggest_styles(StyleProfile("x", colors=("c",)), 40, [], DARK,
                                                       random.Random(2))), "too many to keep apart: warned"


def test_vary_command_on_a_mixed_selection():
    h = make()
    try:
        rect = h.create("annotation_rect", "Box", stroke_color=[255, 0, 0])
        arrow = h.create("annotation_line", "Arrow", color=[255, 0, 0])
        drawing, s1 = h.run("pen.add_stroke", [[0, 0], [10, 10], [20, 5]], color=[255, 0, 0])
        _drawing, s2 = h.run("pen.add_stroke", [[0, 40], [10, 40], [20, 45]], drawing=drawing, color=[255, 0, 0])
        image = h.add_image("Pic", 300, 0)
        before = h.attr(image, "translate")
        h.select([rect, arrow, drawing, image])
        done = h.run("style_vary.vary", seed=7)
        assert set(done) == {rect, arrow, drawing}
        assert h.attr(rect, "stroke_color") != [255, 0, 0] or h.attr(arrow, "color") != [255, 0, 0]
        assert h.attr(s1, "color") == h.attr(s2, "color"), "a drawing's strokes change together"
        assert h.attr(image, "translate") == before
        bg = h.run("canvas_background.current")["background"]
        assert palette.contrast(h.attr(rect, "stroke_color"), bg) >= 3.0
        h.undo()
        assert h.attr(rect, "stroke_color") == [255, 0, 0] and h.attr(s1, "color") == [255, 0, 0]
        # Two rectangles varied together come out apart from each other.
        other = h.create("annotation_rect", "Box2", stroke_color=[255, 0, 0])
        h.run("style_vary.vary", [rect, other], seed=3)
        assert palette.distance(h.attr(rect, "stroke_color"), h.attr(other, "stroke_color")) >= palette.DISTINCT
        # Nothing variable: an error, no change.
        h.select([image])
        try:
            h.session.run("style_vary.vary")
        except Exception as error:  # noqa: BLE001
            assert "vary" in str(error).lower()
        else:
            raise AssertionError("expected an error")
        suggestion = h.run("style_vary.suggest", "annotation_text", 2, seed=1)
        assert len(suggestion) == 2 and all(palette.contrast(s["color"], bg) >= 4.5 for s in suggestion)
    finally:
        h.close()
