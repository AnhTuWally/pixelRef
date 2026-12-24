"""Blur and pixelate regions, and numbered step markers."""

from __future__ import annotations

from harness import APP, approx, headless, make
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QImage, QPainter


def _striped_image(h, name: str, x: float, y: float) -> str:
    """A 200×100 image of 10px blue/white stripes (blurring or pixelating it shows)."""
    image = QImage(200, 100, QImage.Format_RGB32)
    image.fill(QColor("white"))
    painter = QPainter(image)
    for i in range(0, 200, 20):
        painter.fillRect(i, 0, 10, 100, QColor("#2060d0"))
    painter.end()
    path = h.work / f"{name}.png"
    image.save(str(path))
    return h.create("image", name, path=path.as_posix(), translate=[x, y])


def _render(h, names: list[str]) -> QImage:
    return h.app.canvas.render_items([h.item(n) for n in names])


def test_blur_and_pixelate_tools_draw_regions():
    h = make()
    try:
        h.set_tool("blur")
        h.drag(h.vp(0, 0), h.vp(100, 50))
        assert h.nodes_of("annotation_blur") and h.tool() == "blur"
        blur = h.sel()[0]
        assert h.attr(blur, "size") == [100.0, 50.0] and h.attr(blur, "radius") == 12.0
        h.set_tool("pixelate")
        h.drag(h.vp(0, 100), h.vp(80, 160), modifiers=Qt.ShiftModifier)  # Shift: square
        pixelate = h.sel()[0]
        assert h.type_of(pixelate) == "annotation_pixelate"
        assert h.attr(pixelate, "size") == [80.0, 80.0]
        # The corner points reshape the region.
        h.drag(h.gizmo()["handles_vp"]["br"].toPoint(), h.vp(120, 200))
        assert h.attr(pixelate, "size") == [120.0, 100.0]
        assert len(h.nodes_of("annotation_pixelate")) == 1
        h.undo()
        assert h.attr(pixelate, "size") == [80.0, 80.0]
    finally:
        h.close()


def test_pixelate_shows_blocks_of_what_is_below():
    h = make()
    try:
        _striped_image(h, "Img", 0, 0)
        region = h.run("redact.pixelate", 0, 0, 100, 100, cell_size=20)
        h.refresh()
        image = _render(h, ["Img", region])
        # Each 20px block is one colour: the average of a blue and a white stripe.
        a, b = image.pixelColor(2, 2), image.pixelColor(17, 17)
        assert a == b, (a.name(), b.name())
        assert 0x70 < a.red() < 0xA0, a.name()
        # Outside the region the stripes are untouched.
        assert image.pixelColor(122, 50).name() == "#2060d0" and image.pixelColor(132, 50).name() == "#ffffff"
        # Moving the image under it changes what it shows.
        h.run("set_attr", "Img", "translate", [10.0, 0.0])
        h.refresh()
        APP.processEvents()
        moved = _render(h, ["Img", region])
        assert moved.pixelColor(12, 2) != image.pixelColor(12, 2) or moved.pixelColor(32, 2) != image.pixelColor(32, 2)
    finally:
        h.close()


def test_blur_softens_what_is_below_and_nothing_else():
    h = make()
    try:
        _striped_image(h, "Img", 0, 0)
        region = h.run("redact.blur", 0, 0, 100, 100, radius=10)
        h.refresh()
        image = _render(h, ["Img", region])
        # Stripes inside become a soft mix; none of them stay pure blue or white.
        middle = [image.pixelColor(x, 50) for x in range(20, 80)]
        assert all(c.name() not in ("#2060d0", "#ffffff") for c in middle)
        assert image.pixelColor(122, 50).name() == "#2060d0"
        # A region over nothing renders nothing (and doesn't fail).
        empty = h.run("redact.blur", 500, 500, 50, 50)
        h.refresh()
        nothing = _render(h, [empty])
        assert {nothing.pixelColor(x, y).rgba() for x in range(0, nothing.width(), 5)
                for y in range(0, nothing.height(), 5)} == {nothing.pixelColor(0, 0).rgba()}
    finally:
        h.close()


def test_regions_above_and_below_each_other_settle():
    h = make()
    try:
        _striped_image(h, "Img", 0, 0)
        low = h.run("redact.blur", 0, 0, 120, 80)
        high = h.run("redact.pixelate", 60, 20, 120, 80)
        h.refresh()
        for _ in range(20):  # overlapping regions must not keep repainting each other
            APP.processEvents()
        before = (h.item(low).revision, h.item(high).revision)
        for _ in range(20):
            APP.processEvents()
        assert (h.item(low).revision, h.item(high).revision) == before
        # The upper one sees the lower one's result.
        assert h.item(low) in h.item(high).find_below()
        assert h.item(high) not in h.item(low).find_below()
    finally:
        h.close()


def test_steps_count_up_and_renumber():
    h = make()
    try:
        h.set_tool("step")
        for x in (0, 60, 120):
            h.click(h.vp(x, 0))
        steps = h.nodes_of("annotation_step")
        assert [h.attr(n, "number") for n in steps] == [1, 2, 3] and h.tool() == "step"
        assert h.attr(steps[0], "translate") == [0.0, 0.0]
        # A drag places the marker where it ends, pointing back to where it began.
        h.drag(h.vp(200, 0), h.vp(260, 80))
        tailed = h.sel()[0]
        assert h.attr(tailed, "number") == 4
        tail = h.attr(tailed, "tail")
        assert approx(tail[0], -60, 1) and approx(tail[1], -80, 1)
        # Its tail point can be moved; dropping it on the marker removes the tail.
        h.drag(h.gizmo()["handles_vp"]["tail"].toPoint(), h.vp(200, 120))
        tail = h.attr(tailed, "tail")
        assert approx(tail[0], -60, 1) and approx(tail[1], 40, 1)
        h.drag(h.gizmo()["handles_vp"]["tail"].toPoint(), h.vp(262, 82))
        assert h.attr(tailed, "tail") == [0.0, 0.0]
        # Without a pointer the handle sits on the edge: pulling it out adds one (like ShareX).
        g = h.gizmo()
        assert list(g["handles_vp"]) == ["tail"], "steps have no scale handles"
        h.drag(g["handles_vp"]["tail"].toPoint(), h.vp(360, 120))
        tail = h.attr(tailed, "tail")
        assert approx(tail[0], 100, 1) and approx(tail[1], 40, 1)
        h.undo()
        assert h.attr(tailed, "tail") == [0.0, 0.0]
        # Deleting one leaves a gap; renumbering closes it.
        h.run("delete", [steps[1]])
        assert h.run("steps.next_number") == 5
        h.run("steps.renumber")
        assert sorted(h.attr(n, "number") for n in h.nodes_of("annotation_step")) == [1, 2, 3]
        assert h.run("steps.next_number") == 4
    finally:
        h.close()


def test_step_labels():
    from pixelref.builtins.steps import label_for

    assert [label_for(n, "number") for n in (1, 12)] == ["1", "12"]
    assert [label_for(n, "upper") for n in (1, 26, 27, 52)] == ["A", "Z", "AA", "AZ"]
    assert label_for(3, "lower") == "c"
    assert [label_for(n, "roman") for n in (4, 9, 14, 1994)] == ["IV", "IX", "XIV", "MCMXCIV"]
    assert label_for(0, "roman") == "0"


# ---- Number sets ----------------------------------------------------------------------------


def _place(h, x: float, y: float = 0.0) -> str:
    h.click(h.vp(x, y))
    return h.sel()[0]


def test_step_sets_count_on_their_own_and_renumber_per_set():
    h = make()
    try:
        h.set_tool("step")
        tool = h.app.tools.get("step")
        first = [_place(h, x) for x in (0, 60)]
        h.key(Qt.Key_N, Qt.ShiftModifier)  # a new set
        assert tool.pending is not None and h.tool() == "step"
        new_id = tool.active_set
        assert new_id and h.run("steps.next_number", new_id) == 1
        second = [_place(h, x, 100) for x in (0, 60, 120)]
        assert [h.attr(n, "number") for n in first] == [1, 2]
        assert [h.attr(n, "number") for n in second] == [1, 2, 3]
        assert {h.attr(n, "set") for n in second} == {new_id} and h.attr(second[0], "set_name") == "2"
        assert h.run("steps.next_number") == 3 and h.run("steps.next_number", new_id) == 4
        # The new set looks different from set 1; its label style stays without the opt-in.
        assert h.attr(second[0], "fill_color") != h.attr(first[0], "fill_color")
        assert h.attr(second[0], "label_style") == h.attr(first[0], "label_style") == "number"
        sets = h.run("steps.sets")
        assert [(s["id"], s["name"], s["count"]) for s in sets] == [("", "1", 2), (new_id, "2", 3)]
        # Renumbering closes gaps in each set on its own.
        h.run("delete", [first[0], second[1]])
        h.run("steps.renumber")
        assert h.attr(first[1], "number") == 1
        assert [h.attr(n, "number") for n in (second[0], second[2])] == [1, 2]
        # The panel lists both sets.
        combo = h.tool_panel("step").set_combo
        assert combo.count() == 2 and "Set 2" in combo.itemText(1)
    finally:
        h.close()


def test_new_set_label_style_only_with_opt_in():
    h = headless()
    try:
        h.run("steps.create", 0, 0)
        styles = set()
        for seed in range(12):
            info = h.run("steps.new_set", seed=seed)
            assert info["style"]["label_style"] == "number"
            assert info["style"]["fill_color"] != [235, 64, 52]
        for seed in range(12):
            styles.add(h.run("steps.new_set", vary_label=True, seed=seed)["style"]["label_style"])
        assert len(styles) > 1
    finally:
        h.close()


def test_restyle_and_reroll_keep_overrides():
    h = headless()
    try:
        a = h.run("steps.create", 0, 0, set="s1", set_name="Fix")
        b = h.run("steps.create", 50, 0, set="s1")
        c = h.run("steps.create", 100, 0, set="s1")
        assert h.attr(b, "set_name") == "Fix" and h.attr(c, "number") == 3
        h.run("set_attr", f"{c}.fill_color", [10, 200, 10])
        assert h.run("steps.set_style", "s1")["fill_color"] == [235, 64, 52]
        assert h.run("steps.restyle_set", "s1", fill_color=[20, 40, 200], shape="square") == 3
        assert h.attr(a, "fill_color") == [20, 40, 200] and h.attr(b, "fill_color") == [20, 40, 200]
        assert h.attr(c, "fill_color") == [10, 200, 10] and h.attr(c, "shape") == "square"
        h.undo()
        assert h.attr(a, "fill_color") == [235, 64, 52]
        result = h.run("steps.reroll_set", "s1", seed=3)
        assert h.attr(a, "fill_color") == result["style"]["fill_color"] != [235, 64, 52]
        assert h.attr(c, "fill_color") == [10, 200, 10]
        assert h.run("steps.rename_set", "s1", "Setup") == "Setup"
        assert {h.attr(n, "set_name") for n in (a, b, c)} == {"Setup"}
    finally:
        h.close()


def test_old_boards_are_the_default_set():
    h = headless()
    try:
        old = h.create("annotation_step", "Old", number=4)
        assert h.attr(old, "set") == "" and h.run("steps.next_number") == 5
        assert [s["name"] for s in h.run("steps.sets")] == ["1"]
    finally:
        h.close()


def test_step_copies_take_next_numbers_or_free_names():
    from pixelref.builtins.clipboard import instantiate, serialize_subtrees

    h = headless()
    try:
        session = h.session
        a = h.run("steps.create", 0, 0, set="s1", set_name="2")
        b = h.run("steps.create", 50, 0, set="s1")
        copies = h.run("duplicate", [a, b])
        assert sorted(h.attr(n, "number") for n in copies) == [3, 4]
        assert {h.attr(n, "set") for n in copies} == {"s1"}
        h.undo()
        # A paste of a set that isn't on this board keeps its numbers; its taken name changes.
        payload = serialize_subtrees(session, [a, b], True)
        for entry in payload["nodes"]:
            entry["attrs"]["set"] = "elsewhere"
        pasted = instantiate(session, payload)
        assert sorted(h.attr(n, "number") for n in pasted) == [1, 2]
        assert {h.attr(n, "set_name") for n in pasted} == {"1"}  # "2" is taken, the default set has no steps
        # Copy/paste on the same board stays in the set, numbered after it.
        payload = serialize_subtrees(session, [a], True)
        again = instantiate(session, payload)
        assert h.attr(again[0], "set") == "s1" and h.attr(again[0], "number") == 3
    finally:
        h.close()


def test_move_to_set_and_vary_style_rerolls_sets():
    h = headless()
    try:
        ones = [h.run("steps.create", x, 0) for x in (0, 50, 100)]
        moved = h.run("steps.move_to_set", [ones[1], ones[2]])
        assert moved and {h.attr(n, "set") for n in ones[1:]} == {moved}
        assert [h.attr(n, "number") for n in ones[1:]] == [1, 2]
        assert h.attr(ones[1], "fill_color") != h.attr(ones[0], "fill_color")
        before = (h.attr(ones[0], "fill_color"), h.attr(ones[1], "fill_color"))
        h.run("steps.create", 0, 100)  # another default-set marker
        h.run("style_vary.vary", [ones[0], ones[1]], seed=5)
        after = (h.attr(ones[0], "fill_color"), h.attr(ones[1], "fill_color"))
        assert after[0] != before[0] and after[1] != before[1] and after[0] != after[1]
        # The whole set changed, not only the selected marker.
        default_set = [n for n in h.nodes_of("annotation_step") if h.attr(n, "set") == ""]
        assert len({tuple(h.attr(n, "fill_color")) for n in default_set}) == 1
        # Into an existing set: its style and the next number.
        h.run("steps.move_to_set", [ones[0]], moved)
        assert h.attr(ones[0], "number") == 3 and h.attr(ones[0], "fill_color") == h.attr(ones[1], "fill_color")
    finally:
        h.close()


def test_colour_blind_fallback_and_many_sets_stay_unique():
    h = headless()
    try:
        h.run("steps.create", 0, 0)
        for i in range(10):
            info = h.run("steps.new_set", seed=i)
            h.run("steps.create", 0, 50 * (i + 1), set=info["id"], set_name=info["name"], **info["style"])
        styles = [s["style"] for s in h.run("steps.sets")]
        keys = {(tuple(s["fill_color"]), s["shape"], tuple(s["border_color"]), s["border"]) for s in styles}
        assert len(keys) == len(styles) == 11
    finally:
        h.close()


def test_step_tool_set_follows_selection_and_drops_unused_set():
    h = make()
    try:
        a = h.run("steps.create", 0, 0, set="s1", set_name="2", fill_color=[30, 90, 200])
        h.run("steps.create", 100, 0)
        h.select([a])
        h.set_tool("step")
        tool = h.app.tools.get("step")
        assert tool.active_set == "s1" and tool.options.get("fill_color") == [30, 90, 200]
        # Changing the tool's style while a set is active restyles the set.
        tool.options.set("shape", "rounded")
        assert h.attr(a, "shape") == "rounded"
        tool.new_set()
        pending = tool.active_set
        h.set_tool("select")
        assert all(s["id"] != pending for s in h.run("steps.sets"))
        h.set_tool("step")
        assert tool.pending is None
    finally:
        h.close()
