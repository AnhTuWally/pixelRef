"""Linked images: several images sharing one picture, each with its own look."""

from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy
from pathlib import Path

from harness import APP, ROOT, TMP, headless, make, make_png, raises

from pixelref.core.crop import scale_crop
from pixelref.core.errors import CommandError
from pixelref.core.xform import local_matrix

PACK = ROOT / "docs" / "tutorials" / "assets" / "aov_pack"
JADE, COPPER = PACK / "orb_jade_v002.exr", PACK / "orb_copper_v003.exr"


@contextmanager
def app():
    """A pixelRef that is closed again: one left open slows down and confuses every test after it."""
    h = make()
    try:
        yield h
    finally:
        h.close()


@contextmanager
def no_window():
    h = headless()
    try:
        yield h
    finally:
        h.close()


def png(name: str, w: int, h: int) -> str:
    return make_png(name, w, h, "#20a040").as_posix()


def paths(h, names):
    return {Path(h.attr(n, "path")).name for n in names}


def linked(h, count=3, **attrs):
    names = [h.add_image("a", 0, 0, 200, 100, **attrs)]
    for index in range(1, count):
        names.append(h.create("image", f"a{index}", path=h.attr(names[0], "path"), translate=[index * 300.0, 0.0],
                              **attrs))
    h.run("image_links.link", names)
    return names


def rect(h, name):
    """Where an image shows in its parent: [x, y, w, h]."""
    h.refresh()
    box = [round(v, 1) for v in local_matrix(h.attrs(name)).map_rect(h.session.local_bounds(name))]
    return [v + 0.0 for v in box]


def board(h):
    """Every node with its attributes."""
    return {n.name: deepcopy(n.attrs) for n in h.scene.iter_nodes()}


def aov_sheet(h):
    """The user's board: a template field and five passes of the same EXR, linked."""
    area = h.run("render_area.create", 0, 0, None, None, 1200, 800, title="Sheet")
    probe = h.run("import_image", str(COPPER))
    layers = h.run("exr.layers", probe)
    h.run("delete", [probe])
    names = []
    for index in range(6):
        layer = layers[index % len(layers)]
        names.append(h.create("image", f"pass{index}", path=COPPER.as_posix(), scale=[0.2, 0.2],
                              translate=[20.0 + 190.0 * index, 100.0], exr_layer=layer, exposure=index * 0.5))
    h.run("backdrops.settle", names)
    h.run("templates.make", area, {names[0]: "Render"})
    return area, names


# ---- Sync -------------------------------------------------------------------------------------


def test_filling_a_template_updates_every_linked_image_in_one_step():
    with app() as h:
        area, names = aov_sheet(h)
        h.select(names)
        h.run("image_links.link")
        assert sorted(h.run("image_links.members", names[3])) == names
        looks = {n: (h.attr(n, "exr_layer"), h.attr(n, "exposure"), h.attr(n, "translate"), h.attr(n, "scale"))
                 for n in names}
        before = board(h)
        h.app.run_command("templates.fill", {"Render": str(JADE)})
        assert paths(h, names) == {JADE.name}
        assert {n: (h.attr(n, "exr_layer"), h.attr(n, "exposure"), h.attr(n, "translate"), h.attr(n, "scale"))
                for n in names[1:]} == {n: looks[n] for n in names[1:]}
        h.undo()
        assert board(h) == before, "one undo takes the whole update back"
        h.redo()
        assert paths(h, names) == {JADE.name}
        h.app.run_command("templates.reset")
        assert paths(h, names) == {COPPER.name}


def test_any_member_drives_the_others():
    with no_window() as h:
        names = linked(h)
        new = png("li_new.png", 200, 100)
        h.run("set_attr", f"{names[2]}.path", new)
        assert paths(h, names) == {"li_new.png"}
        h.run("image_storage.embed", [names[1]])
        assert len({h.attr(n, "asset") for n in names}) == 1 and h.attr(names[0], "asset")


def test_writing_the_same_picture_again_changes_nothing():
    with no_window() as h:
        names = linked(h)
        new = png("li_again.png", 200, 100)
        old = h.attr(names[0], "path")
        h.session.undo.begin("Both")
        h.run("set_attr", f"{names[1]}.path", new)
        h.run("set_attrs", names[0], {"path": h.attr(names[0], "path"), "asset": ""})
        h.session.undo.end()
        assert paths(h, names) == {"li_again.png"}

        def both():
            h.scene.set_attrs(names[1], {"path": old})
            h.scene.set_attrs(names[0], {"path": new, "asset": ""})  # a slot placed again: no change

        h.session.commands.register("test_both", both)
        h.run("test_both")
        assert {h.attr(n, "path") for n in names} == {old}


def test_scripts_writing_the_scene_directly_are_followed():
    with no_window() as h:
        names = linked(h)
        h.scene.set_attr(names[1], "path", png("li_script.png", 200, 100))
        h.session.notify_changed("script")
        assert paths(h, names) == {"li_script.png"}


def test_a_wired_picture_is_kept_and_named():
    with no_window() as h:
        names = linked(h)
        other = h.add_image("driver", 0, 500)
        h.run("hood.connect", f"{other}.path", f"{names[1]}.path")
        seen = []
        h.service("image_links").on_refused.append(seen.append)
        new = png("li_wired.png", 200, 100)
        h.run("set_attr", f"{names[0]}.path", new)
        assert h.attr(names[2], "path") == new, "the others are updated"
        assert Path(h.attr(names[1], "path")).name == "driver.png" and list(seen[-1]) == [names[1]]


def test_a_missing_layer_is_reported():
    with app() as h:
        area, names = aov_sheet(h)
        h.run("image_links.link", names)
        seen = []
        h.service("image_links").on_missing_layer.append(seen.append)
        h.run("set_attr", f"{names[0]}.path", str(JADE))
        assert seen == [], "the same layers: nothing to say"
        h.run("set_attr", f"{names[0]}.path", png("li_plain.png", 64, 64))
        assert {n for n, _layer in seen[-1]} == {n for n in names if h.attr(n, "exr_layer")}


# ---- Refit ---------------------------------------------------------------------------------------


def test_a_bigger_picture_fills_the_same_place():
    with app() as h:
        names = linked(h)
        places = [rect(h, n) for n in names]
        h.run("set_attr", f"{names[0]}.path", png("li_big.png", 800, 400))
        assert [rect(h, n) for n in names[1:]] == places[1:]


def test_another_shape_and_back_does_not_shrink():
    with app() as h:
        names = linked(h, rotate=30.0, scale=[-1.0, 1.0], pivot=[40.0, 10.0], crop=[20.0, 10.0, 160.0, 80.0])
        start = {k: h.attr(names[1], k) for k in ("translate", "scale", "rotate", "crop", "pivot")}
        place = rect(h, names[1])
        wide, square = h.attr(names[0], "path"), png("li_square.png", 100, 100)
        for _ in range(3):
            h.run("set_attr", f"{names[0]}.path", square)
            now = rect(h, names[1])
            assert h.attr(names[1], "crop") == [10.0, 10.0, 80.0, 80.0]
            for axis in (0, 1):  # about the same centre
                assert abs(now[axis] + now[axis + 2] / 2 - place[axis] - place[axis + 2] / 2) < 0.2
            assert h.attr(names[1], "scale")[0] < 0 < h.attr(names[1], "scale")[1]
            h.run("set_attr", f"{names[0]}.path", wide)
        for key, value in start.items():
            now = h.attr(names[1], key)
            pairs = zip(now, value) if isinstance(value, list) else [(now, value)]
            assert all(abs(a - b) < 0.02 for a, b in pairs), (key, now, value)


def test_resized_by_hand_in_between():
    with app() as h:
        names = linked(h)
        wide, square = h.attr(names[0], "path"), png("li_square2.png", 100, 100)
        h.run("set_attr", f"{names[0]}.path", square)
        assert rect(h, names[1])[2:] == [100.0, 100.0]
        h.run("set_attr", f"{names[1]}.scale", [2.0, 2.0])
        h.run("set_attr", f"{names[0]}.path", wide)
        assert rect(h, names[1])[2:] == [400.0, 200.0], "twice as big, as the user made it"
        assert rect(h, names[2])[2:] == [200.0, 100.0]


def test_scaled_crops():
    assert scale_crop(None, 2, 2) is None
    assert scale_crop([1, 2, 3, 4], 2, 3) == [2.0, 6.0, 6.0, 12.0]
    assert scale_crop([[0, 0], [10, 0, 8, 0, 12, 2], [10, 10]], 2, 3) == [
        [0.0, 0.0], [20.0, 0.0, 16.0, 0.0, 24.0, 6.0], [20.0, 30.0]]
    hole = {"contours": [{"points": [[0, 0], [9, 0], [9, 9]]}, {"points": [[1, 1], [2, 1], [2, 2]], "subtract": True}]}
    scaled = scale_crop(hole, 2, 2)["contours"]
    assert scaled[0]["points"][1] == [18.0, 0.0] and scaled[1] == {
        "points": [[2.0, 2.0], [4.0, 2.0], [4.0, 4.0]], "subtract": True}


# ---- Copying, deleting ------------------------------------------------------------------------------


def test_duplicate_linked_and_plain_duplicate():
    with app() as h:
        a = h.add_image("solo", 0, 0)
        h.select([a])
        h.app.trigger("image_links.duplicate")
        copy = h.sel()[0]
        assert h.run("image_links.members", a) == [a, copy] and h.attr(copy, "translate") == [24.0, 24.0]
        second = h.run("image_links.duplicate", [copy])[0]
        assert h.attr(second, "source_image") == h.scene.get_node(a).id, "always the root"
        plain = h.run("clipboard.duplicate", [copy])[0]
        assert h.run("image_links.members", plain) == [] and len(h.run("image_links.members", a)) == 3
        with raises(CommandError):
            h.run("image_links.duplicate", [h.create("annotation_text", "t", text="x")])


def test_a_whole_set_copied_is_a_set_of_its_own():
    with no_window() as h:
        names = linked(h)
        copies = h.run("clipboard.duplicate", names)
        assert sorted(h.run("image_links.members", copies[0])) == sorted(copies)
        h.run("set_attr", f"{copies[1]}.path", png("li_copyset.png", 200, 100))
        assert paths(h, copies) == {"li_copyset.png"} and paths(h, names) == {"a.png"}


def test_images_in_groups_are_linked():
    with no_window() as h:
        a, b = h.add_image("ga", 0, 0), h.add_image("gb", 300, 0)
        h.select([a, b])
        h.run("grouping.group")
        group = h.parent_of(a)
        copy = h.run("image_links.duplicate", [group])[0]
        inside = [n for n in h.scene.descendants(copy)]
        assert {tuple(h.run("image_links.members", n)) for n in (a, b)} == {(a, inside[0]), (b, inside[1])}


def test_the_root_going_away():
    with no_window() as h:
        names = linked(h, 4)
        h.run("delete", [names[0]])
        rest = names[1:]
        assert h.run("image_links.members", rest[0]) == rest
        h.run("image_links.unlink", [rest[0]])
        assert h.run("image_links.members", rest[1]) == rest[1:]
        h.run("set_attr", f"{rest[1]}.path", png("li_rest.png", 100, 100))
        assert Path(h.attr(rest[0], "path")).name == "a.png" and paths(h, rest[1:]) == {"li_rest.png"}
        h.run("delete", [rest[1]])
        assert not h.attr(rest[2], "source_image") and h.attr(rest[2], "source_frame") is None, "alone: a plain image"
        h.undo()
        assert h.run("image_links.members", rest[1]) == rest[1:]


def test_linking_moves_an_image_between_sets():
    with no_window() as h:
        first = linked(h)
        x, y = h.add_image("x", 0, 500), h.add_image("y", 300, 500)
        h.run("image_links.link", [x, y])
        h.run("image_links.link", [first[0]], source=x)  # the first set's root
        assert set(h.run("image_links.members", x)) == {x, y, first[0]}
        assert h.run("image_links.members", first[1]) == first[1:]
        assert paths(h, [first[0]]) == {"x.png"} and paths(h, first[1:]) == {"a.png"}


def test_save_reopen_copy_to_another_board_and_import():
    with no_window() as h:
        names = linked(h)
        path = TMP / "li_board.pxref"
        h.run("save_scene", str(path))
        h.run("open_scene", str(path))
        assert h.run("image_links.members", names[0]) == names
        h.run("set_attr", f"{names[1]}.path", png("li_reopened.png", 200, 100))
        assert paths(h, names) == {"li_reopened.png"}
        h.run("new_scene")
        for _ in range(2):
            h.run("import_scene", str(path))
        sets = h.service("image_links").sets()
        assert sorted(len(n) for n in sets.values()) == [3, 3], "each import is its own set"


def test_cut_and_paste_of_a_set():
    with no_window() as h:
        names = linked(h)
        from pixelref.builtins.clipboard import instantiate, serialize_subtrees

        payload = serialize_subtrees(h.session, names, True)
        lone = serialize_subtrees(h.session, [names[1]], True)
        h.run("new_scene")
        h.session.commands.register("test_paste", lambda data: instantiate(h.session, data))
        pasted = h.run("test_paste", payload)
        assert sorted(h.run("image_links.members", pasted[0])) == sorted(pasted)
        assert h.run("image_links.members", h.run("test_paste", lone)[0]) == []


# ---- Templates -----------------------------------------------------------------------------------------


def test_a_linked_copy_of_a_field_is_not_a_field():
    with app() as h:
        area, names = aov_sheet(h)
        copy = h.run("image_links.duplicate", [names[0]])[0]
        assert not [k for k in h.attrs(copy) if k.startswith("tpl_")]
        assert h.run("templates.fields")[0]["nodes"] == [names[0]]
        h.run("templates.fill", {"Render": str(JADE)})
        assert paths(h, [names[0], copy]) == {JADE.name}


def test_two_fields_never_share_a_picture():
    with app() as h:
        area, names = aov_sheet(h)
        h.run("image_links.link", names[:3])
        h.run("templates.make", area, {names[0]: "Render", names[1]: "Other"})
        members = sorted(h.run("image_links.members", names[0]))
        assert members == [names[0], names[2]], "the field there was stays linked"
        with raises(CommandError):
            h.run("image_links.link", names[:2])


def test_grid_cells_stay_apart():
    with app() as h:
        area = h.run("render_area.create", 0, 0, None, None, 800, 400, title="Grid")
        cells = [h.add_image(f"cell{i}", 20 + i * 210, 20, 200, 100) for i in range(3)]
        h.run("backdrops.settle", cells)
        h.run("image_links.link", cells)
        h.run("templates.make", area, {}, {}, {"Views": {"nodes": cells}})
        assert h.run("image_links.members", cells[0]) == []
        h.run("templates.fill", {"Views": [png("li_g1.png", 200, 100), png("li_g2.png", 200, 100)]})
        shown = [n for n in h.nodes_of("image")]
        assert paths(h, shown) == {"li_g1.png", "li_g2.png"}
        with raises(CommandError):
            h.run("image_links.link", shown)


def test_batch_export_shows_each_sheets_picture():
    with app() as h:
        area, names = aov_sheet(h)
        h.run("image_links.link", names)
        h.refresh()
        before = h.session.serialize()
        seen = []
        export = h.session.commands.get("render_area.export_to")
        original = export.fn
        object.__setattr__(export, "fn", lambda *a, **k: (seen.append(paths(h, names)), original(*a, **k))[1])
        try:
            files = h.run("templates.export_batch", [{"Render": str(JADE)}, {"Render": str(COPPER)}],
                          str(TMP / "li_out"))
        finally:
            object.__setattr__(export, "fn", original)
        assert len(files) == 2 and seen == [{JADE.name}, {COPPER.name}]
        assert h.session.serialize() == before


# ---- On screen -------------------------------------------------------------------------------------------


def test_attribute_editor_and_overlay():
    from pixelref.builtins.image_links.ui import LinkRows, linked_marks

    with app() as h:
        names = linked(h)
        h.select([names[0]])
        h.refresh()
        row = h.inspector.findChild(LinkRows)
        assert row is not None and not row.isHidden() and "3 images" in row.label.text()
        assert linked_marks(h.session, h.service("image_links").sets()) == [([names[0]], names[1:])]
        h.view.grab()
        row.select_btn.click()
        APP.processEvents()
        assert h.sel() == names
        h.select([names[0]])
        row = h.inspector.findChild(LinkRows)
        row.unlink_btn.click()
        APP.processEvents()
        assert h.run("image_links.members", names[1]) == names[1:]
