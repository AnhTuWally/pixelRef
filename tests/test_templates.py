"""Templates: render areas whose images and texts are fields, filled from a form or JSON."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from PySide6.QtWidgets import QApplication

from harness import TMP, approx, make, make_png

from pixelref.builtins.templates import fit_image, resolve
from pixelref.builtins.templates.ui import FillForm, Segments


def sheet(h):
    """A designed sheet: a 800 × 400 px area (1 unit = 1 px) with a 400 × 400 hero and a caption."""
    area = h.run("render_area.create", 0, 0, None, None, 800, 400, title="Sheet")
    hero = h.add_image("hero", 0, 0, 400, 400)
    cap = h.create("annotation_text", "cap", text="Hero Rifle by J. Tran", translate=[450.0, 20.0])
    h.run("backdrops.settle", [hero, cap])
    h.refresh()
    assert h.parent_of(hero) == area and h.parent_of(cap) == area
    return area, hero, cap


def make_template(h, area, hero, cap):
    return h.run("templates.make", area, {hero: "Hero"}, {cap: {
        "text": "{{Title}} by {{Artist}}", "samples": {"Title": "Hero Rifle", "Artist": "J. Tran"}}})


WIDE = None


def wide_png():
    return str(make_png("tpl_wide.png", 1000, 250, "#20a040"))


def test_fit_math_for_each_mode():
    box = [0.0, 0.0, 400.0, 400.0]
    base = {"anchor": "center", "upscale": "allow", "focus": None}
    contain = fit_image(box, (1000, 250), {**base, "fit": "contain"}, 1.0)
    assert contain["scale"] == [0.4, 0.4] and contain["translate"] == [0.0, 150.0] and contain["crop"] is None
    cover = fit_image(box, (1000, 250), {**base, "fit": "cover"}, 1.0)
    assert cover["scale"] == [1.6, 1.6] and cover["crop"] == [375.0, 0.0, 250.0, 250.0]
    assert cover["low_res"] == [250, 400], "250 source pixels shown 400 wide"
    left = fit_image(box, (1000, 250), {**base, "fit": "cover", "anchor": "left"}, 1.0)
    assert left["crop"][0] == 0.0
    focus = fit_image(box, (1000, 250), {**base, "fit": "cover", "focus": [1.0, 0.5]}, 1.0)
    assert focus["crop"][0] == 750.0, "the focus is clamped inside the image"
    actual = fit_image(box, (1000, 250), {**base, "fit": "actual"}, 2.0)  # 2 output px per board unit
    assert actual["scale"] == [0.5, 0.5] and actual["crop"] == [100.0, 0.0, 800.0, 250.0]
    stretch = fit_image(box, (1000, 250), {**base, "fit": "stretch"}, 1.0)
    assert stretch["scale"] == [0.4, 1.6] and stretch["crop"] is None
    never = fit_image(box, (100, 100), {**base, "fit": "contain", "upscale": "never"}, 1.0)
    assert never["scale"] == [1.0, 1.0] and never["translate"] == [150.0, 150.0] and never["low_res"] is None


def test_the_override_chain_most_specific_wins_and_a_lock_keeps_the_fit():
    values, sources = resolve({}, {}, {}, False)
    assert values["fit"] == "contain" and sources["fit"] == "default"
    values, sources = resolve({"fit": "cover"}, {}, {}, False)
    assert (values["fit"], sources["fit"]) == ("cover", "template")
    values, sources = resolve({"fit": "cover"}, {"fit": "actual"}, {}, False)
    assert (values["fit"], sources["fit"]) == ("actual", "inputs defaults")
    values, sources = resolve({"fit": "cover"}, {"fit": "actual"}, {"fit": "stretch", "anchor": "top"}, False)
    assert (values["fit"], sources["fit"], values["anchor"]) == ("stretch", "inputs", "top")
    values, sources = resolve({"fit": "cover"}, {"fit": "actual"}, {"fit": "stretch"}, True)
    assert (values["fit"], sources["fit"]) == ("cover", "template"), "a locked slot keeps its fit"


def test_make_template_lists_fields_with_their_samples():
    h = make()
    try:
        area, hero, cap = sheet(h)
        assert make_template(h, area, hero, cap) == ["Artist", "Hero", "Title"]
        fields = {f["name"]: f for f in h.run("templates.fields")}
        assert fields["Hero"]["kind"] == "image" and fields["Hero"]["value"] is None
        assert fields["Artist"]["sample"] == "J. Tran" and fields["Title"]["nodes"] == [cap]
        assert h.attr(cap, "text") == "Hero Rifle by J. Tran", "the sheet still looks as designed"
        assert h.attr(hero, "tpl_box") == [0.0, 0.0, 400.0, 400.0]
        h.undo()
        assert not h.run("templates.fields"), "making a template is one undo step"
    finally:
        h.close()


def test_fill_places_images_and_words_and_reset_brings_back_the_design():
    h = make()
    try:
        area, hero, cap = sheet(h)
        make_template(h, area, hero, cap)
        wide = wide_png()
        assert h.run("templates.fill", {"Hero": wide, "Artist": "A. Kim"}) == ["Hero", "Artist"]
        assert h.attr(hero, "translate") == [0.0, 150.0] and h.attr(hero, "scale") == [0.4, 0.4]
        assert h.attr(cap, "text") == "Hero Rifle by A. Kim"
        resolved = h.attr(hero, "tpl_resolved")
        assert resolved["sources"]["fit"] == "default" and resolved["size"] == [1000, 250]
        h.run("templates.fill", {"defaults": {"fit": "cover"}})
        assert h.attr(hero, "crop") == [375.0, 0.0, 250.0, 250.0], "new defaults re-place filled images"
        assert h.attr(hero, "tpl_resolved")["sources"]["fit"] == "inputs defaults"
        h.run("templates.fill", {"Hero": {"image": wide, "fit": "contain"}})
        assert h.attr(hero, "crop") is None and h.attr(hero, "tpl_resolved")["sources"]["fit"] == "inputs"
        h.undo()
        assert h.attr(hero, "crop") == [375.0, 0.0, 250.0, 250.0], "each fill is one undo step"
        h.run("templates.reset")
        assert h.attr(hero, "translate") == [0.0, 0.0] and h.attr(hero, "scale") == [1.0, 1.0]
        assert h.attr(hero, "crop") is None and h.attr(cap, "text") == "Hero Rifle by J. Tran"
        assert h.run("templates.inputs") == {}
    finally:
        h.close()


def test_bad_inputs_change_nothing_and_say_where_the_problem_is():
    h = make()
    try:
        area, hero, cap = sheet(h)
        make_template(h, area, hero, cap)
        wide = wide_png()
        for data, message in (({"Heor": wide}, "Unknown field 'Heor'"),
                              ({"Artist": "B", "Hero": {"image": wide, "fit": "cropp"}}, "Hero.fit: 'cropp'"),
                              ({"Hero": str(TMP / "nope.png")}, "Image not found"),
                              ({"defaults": {"anchor": "middle"}}, "defaults.anchor")):
            try:
                h.run("templates.fill", data)
            except Exception as exc:  # noqa: BLE001
                assert message in str(exc), (message, str(exc))
            else:
                raise AssertionError(f"{data} was accepted")
        assert h.attr(cap, "text") == "Hero Rifle by J. Tran", "a bad value elsewhere changed nothing"
    finally:
        h.close()


def test_locked_slots_and_slot_settings():
    h = make()
    try:
        area, hero, cap = sheet(h)
        make_template(h, area, hero, cap)
        h.run("templates.set_slot", [hero], fit="cover", lock=True)
        h.run("templates.fill", {"Hero": {"image": wide_png(), "fit": "contain"}})
        assert h.attr(hero, "crop") == [375.0, 0.0, 250.0, 250.0], "the lock keeps the template's fit"
        h.run("templates.set_slot", [hero], lock=False)
        assert h.attr(hero, "crop") is None, "unlocked, the inputs' fit applies again"
    finally:
        h.close()


def test_text_fields_keep_their_formatting_and_rename_everywhere():
    h = make()
    try:
        area = h.run("render_area.create", 0, 0, None, None, 400, 200)
        cap = h.create("annotation_text", "cap", text="Shot 010 final", translate=[10.0, 10.0],
                       runs=[{"text": "Shot ", "bold": True}, {"text": "010 final"}])
        h.run("backdrops.settle", [cap])
        segments = Segments([("text", "Shot 010 final")])
        segments.make_field(5, 8, "Shot")
        assert segments.template() == "Shot {{Shot}} final" and segments.samples() == {"Shot": "010"}
        runs = segments.template_runs(h.attr(cap, "runs"))
        assert runs == [{"text": "Shot ", "bold": True}, {"text": "{{Shot}} final"}]
        h.run("templates.make", area, {}, {cap: {"text": segments.template(), "samples": segments.samples(),
                                                  "runs": runs}})
        h.run("templates.fill", {"Shot": "120"})
        assert h.attr(cap, "text") == "Shot 120 final"
        assert h.attr(cap, "runs") == [{"text": "Shot ", "bold": True}, {"text": "120 final"}]
        h.run("templates.rename_field", "Shot", "Shot number")
        assert [f["name"] for f in h.run("templates.fields")] == ["Shot number"]
        assert h.run("templates.inputs") == {"Shot number": "120"}
        try:
            segments.make_field(4, 7, "Overlap")
        except ValueError:
            pass
        else:
            raise AssertionError("a selection across a field is refused")
    finally:
        h.close()


def test_inputs_files_round_trip_with_paths_relative_to_the_file():
    h = make()
    try:
        area, hero, cap = sheet(h)
        make_template(h, area, hero, cap)
        folder = TMP / "tpl_inputs"
        (folder / "renders").mkdir(parents=True, exist_ok=True)
        make_png("tpl_tall.png", 100, 400, "#3050c0").replace(folder / "renders" / "tall.png")
        data = {"defaults": {"fit": "cover"}, "Title": "Tall Thing",
                "Hero": {"image": "renders/tall.png", "anchor": "top"}}
        (folder / "sheet.json").write_text(json.dumps(data), encoding="utf-8")
        h.run("templates.fill_file", str(folder / "sheet.json"))
        assert h.attr(cap, "text") == "Tall Thing by J. Tran"
        assert h.attr(hero, "crop") == [0.0, 0.0, 100.0, 100.0], "cover, keeping the top"
        saved = TMP / "tpl_saved.json"
        h.run("templates.save_inputs", str(saved))
        back = json.loads(saved.read_text(encoding="utf-8"))
        assert back["defaults"] == {"fit": "cover"} and back["Title"] == "Tall Thing"
        assert back["Hero"]["anchor"] == "top" and Path(back["Hero"]["image"]).as_posix().endswith("renders/tall.png")
        h.run("templates.reset")
        h.run("templates.fill_file", str(saved))
        assert h.attr(hero, "crop") == [0.0, 0.0, 100.0, 100.0], "saved inputs fill the same sheet again"
    finally:
        h.close()


def test_save_as_template_and_start_a_new_board_from_it():
    h = make()
    try:
        area, hero, cap = sheet(h)
        make_template(h, area, hero, cap)
        h.app.settings.scoped("plugins/templates").setValue("library_dir", str(TMP / "tpl_library"))
        h.select([area])
        path = h.app.run_command("templates.save_as_template", "Review Sheet")
        assert path and path.endswith("Review Sheet.pxref")
        assert (TMP / "tpl_library" / "Review Sheet.png").is_file(), "a thumbnail for the library"
        h.session.mark_saved()
        assert h.app.run_command("templates.new_from_template", path)
        h.refresh()
        names = {f["name"] for f in h.run("templates.fields")}
        assert names == {"Hero", "Title", "Artist"} and h.session.scene_path is None
        assert len(h.nodes_of("render_area")) == 1
        window = next(w for w in QApplication.topLevelWidgets() if isinstance(w, FillForm) and w.isVisible())
        assert window.isVisible() and set(window.rows) == names
        window.close()
    finally:
        h.close()


def test_the_form_fills_the_board():
    h = make()
    try:
        area, hero, cap = sheet(h)
        make_template(h, area, hero, cap)
        h.app.run_command("templates.fill_form")
        window = next(w for w in QApplication.topLevelWidgets() if isinstance(w, FillForm) and w.isVisible())
        assert set(window.rows) == {"Hero", "Title", "Artist"}
        window._set_image("Hero", wide_png())
        assert h.attr(hero, "scale") == [0.4, 0.4]
        window._set_setting("Hero", "fit", "cover")
        assert h.attr(hero, "crop") == [375.0, 0.0, 250.0, 250.0]
        assert "LOW RES" in window.rows["Hero"]["low"].text()
        window._set_focus("Hero", 0.0, 0.5)
        assert h.attr(hero, "crop")[0] == 0.0
        edit = window.rows["Artist"]["edit"]
        edit.setText("M. Okafor")
        window._typed("Artist")
        window._flush_texts()
        assert h.attr(cap, "text") == "Hero Rifle by M. Okafor"
        h.undo()
        window.sync(force=True)
        assert edit.text() == "", "the form follows undo"
        window.close()
    finally:
        h.close()


# ---- Grids ---------------------------------------------------------------------------------------------


def turntable(h, count=4):
    """A 1000 × 500 area with ``count`` 200 × 200 views in a row, each with a caption under it."""
    area = h.run("render_area.create", 0, 0, None, None, 1000, 500, title="Turn")
    images, captions = [], []
    for i in range(count):
        images.append(h.add_image(f"view{i}", 20 + i * 240, 20, 200, 200))
        captions.append(h.create("annotation_text", f"label{i}", text=f"View {i}", translate=[20.0 + i * 240, 230.0]))
    h.run("backdrops.settle", images + captions)
    h.refresh()
    return area, images, captions


def grid_cells(h, name="Views"):
    return next(f for f in h.run("templates.fields") if f["name"] == name)["cells"]


def test_grid_layout_shrinks_cells_only_when_they_dont_fit():
    from pixelref.builtins.templates import grid_layout

    boxes, k = grid_layout(2, [0, 0, 1000, 300], [200, 200, 240], [20, 20], 4)
    assert k == 1.0 and boxes == [[0.0, 0.0, 200.0, 200.0], [220.0, 0.0, 200.0, 200.0]]
    boxes, k = grid_layout(10, [0, 0, 1000, 300], [200, 200, 240], [20, 20], 4)
    assert k < 1.0 and len(boxes) == 10
    assert all(b[0] + b[2] <= 1000.01 and b[1] + b[3] <= 300.01 for b in boxes), "everything stays inside"
    assert grid_layout(0, [0, 0, 10, 10], [1, 1, 1], [0, 0], 1) == ([], 1.0)


def test_a_grid_repeats_its_cell_for_every_image_and_captions_follow():
    h = make()
    try:
        area, images, captions = turntable(h)
        assert h.run("templates.make", area, {}, {}, {"Views": {"nodes": images, "captions": captions}}) == ["Views"]
        field = next(f for f in h.run("templates.fields") if f["kind"] == "grid")
        assert field["name"] == "Views" and field["sample"] == 4 and field["caption"]
        assert {f["kind"] for f in h.run("templates.fields")} == {"grid"}, "cells are not fields of their own"
        paths = [str(make_png(f"turn{i}.png", 300, 150, "#2080c0")) for i in range(9)]

        h.run("templates.fill", {"Views": [paths[0], {"image": paths[1], "name": "Side"}]})
        cells = grid_cells(h)
        assert len(cells) == 2 and cells[0] == images[0]
        assert all(h.parent_of(c) == area for c in cells), "new cells live in the render area"
        texts = sorted(h.attr(n, "text") for n in h.scene.nodes if h.type_of(n) == "annotation_text")
        assert texts == ["Side", "turn0"], "captions are the names (the file name unless given)"
        assert h.attr(cells[1], "tpl_box") == [260.0, 20.0, 200.0, 200.0], "the designed spacing is kept"

        h.run("templates.fill", {"Views": {"defaults": {"fit": "cover"}, "items": paths}})
        cells = grid_cells(h)
        assert len(cells) == 9
        boxes = [h.attr(c, "tpl_box") for c in cells]
        assert boxes[0][2] < 200 and all(b[0] + b[2] <= 940.01 and b[1] <= 264 for b in boxes), "shrunk to fit"
        assert all(h.attr(c, "tpl_resolved")["settings"]["fit"] == "cover" for c in cells)
        assert h.run("templates.inputs")["Views"]["defaults"] == {"fit": "cover"}

        h.undo()
        assert len(grid_cells(h)) == 2, "one fill is one undo step"
        h.run("templates.reset")
        assert len(grid_cells(h)) == 4
        texts = sorted(h.attr(n, "text") for n in h.scene.nodes if h.type_of(n) == "annotation_text")
        assert texts == ["View 0", "View 1", "View 2", "View 3"], "reset brings back the designed cells"
    finally:
        h.close()


def test_grid_settings_inputs_and_bad_items():
    h = make()
    try:
        area, images, captions = turntable(h, 2)
        h.run("templates.make", area, {}, {}, {"Views": {"nodes": images, "captions": captions}})
        path = str(make_png("turn_a.png", 300, 150, "#c02020"))
        h.run("templates.fill", {"Views": [path, path, path]})
        h.run("templates.set_slot", [grid_cells(h)[2]], fit="stretch")
        assert all(h.attr(c, "tpl_resolved")["settings"]["fit"] == "stretch" for c in grid_cells(h)), \
            "a cell's settings are the grid's"
        before = grid_cells(h)
        for bad, where in (([42], "Views[0]"), ({"items": "x"}, "Views.items"),
                           ([{"image": path, "fit": "zoom"}], "Views[0].fit"), (["missing.png"], "not found")):
            try:
                h.run("templates.fill", {"Views": bad})
                raise AssertionError(f"{bad!r} should fail")
            except Exception as exc:  # noqa: BLE001
                assert where in str(exc), (where, str(exc))
        assert grid_cells(h) == before, "a bad item changes nothing"
        h.run("templates.rename_field", "Views", "Angles")
        assert len(grid_cells(h, "Angles")) == 3
        saved = TMP / "grid_inputs.json"
        h.run("templates.save_inputs", str(saved))
        assert json.loads(saved.read_text())["Angles"] == [path, path, path]
        h.run("templates.fill", {"Angles": []})
        assert len(grid_cells(h, "Angles")) == 1 and h.attr(images[0], "visibility") == 0, "an empty grid hides"
        h.run("templates.fill_file", str(saved))
        assert len(grid_cells(h, "Angles")) == 3
    finally:
        h.close()


def form_order(window):
    """The form's rows top to bottom: section headings and field names."""
    import re

    grid, names = window.grid, []
    for r in range(grid.rowCount()):
        item = grid.itemAtPosition(r, 0)
        if item is not None and item.widget() is not None:
            names.append(re.sub(r"<[^>]+>", "", item.widget().text()))
    return names


def test_the_form_puts_words_first_in_sheet_order_and_keeps_settings_tucked_away():
    h = make()
    try:
        area = h.run("render_area.create", 0, 0, None, None, 800, 400, title="Sheet")
        lower = h.add_image("lower", 0, 250, 300, 150)  # made first, but lower on the sheet
        upper = h.add_image("upper", 450, 0, 300, 150)
        beside = h.add_image("beside", 450, 245, 300, 140)  # a few px higher than Lower, but on its row
        cap = h.create("annotation_text", "cap", text="Hero Rifle", translate=[20.0, 20.0])
        h.run("backdrops.settle", [lower, upper, beside, cap])
        h.refresh()
        h.run("templates.make", area, {lower: "Lower", upper: "Upper", beside: "Beside"}, {cap: "Title"})
        h.app.run_command("templates.fill_form")
        window = next(w for w in QApplication.topLevelWidgets() if isinstance(w, FillForm) and w.isVisible())
        assert form_order(window) == ["WORDS", "Title", "IMAGES", "Upper", "Lower", "Beside"], \
            "words first, then the sheet row by row, left to right"

        row = window.rows["Upper"]
        assert row["fit"].itemText(0).startswith("Template's choice ("), "says what the template does, before a fill"
        assert row["details"].isHidden() and row["summary"].text()
        window._set_image("Upper", wide_png())
        assert row["details"].isHidden(), "filling alone keeps the settings tucked away"
        window._set_setting("Upper", "fit", "cover")
        assert not row["details"].isHidden() and "Fill (crop)" in row["summary"].text(), "a choice stays in view"
        window._set_setting("Upper", "fit", None)
        assert row["details"].isHidden()
        row["more"].setChecked(True)
        assert not row["details"].isHidden(), "⋯ shows them on request"

        actions = [a.text() for a in window.more.menu().actions() if not a.isSeparator()]
        assert actions == ["Load Inputs…", "Save Inputs…", "Reset to Samples", "Bake into Board"]
        window.close()
    finally:
        h.close()


def test_the_form_shows_a_grid_well():
    h = make()
    try:
        area, images, captions = turntable(h, 2)
        h.run("templates.make", area, {}, {}, {"Views": {"nodes": images, "captions": captions}})
        h.app.run_command("templates.fill_form")
        window = next(w for w in QApplication.topLevelWidgets() if isinstance(w, FillForm) and w.isVisible())
        well = window.rows["Views"]["well"]
        assert well.count() == 0 and "sample" in window.rows["Views"]["info"].text()
        folder = TMP / "grid_folder"
        folder.mkdir(exist_ok=True)
        for i in range(3):
            make_png(f"grid_folder/b{i}.png", 64, 64, "#808080")
        well.add_files([str(folder)])
        assert len(grid_cells(h)) == 3
        window.sync(force=True)
        assert well.count() == 3 and well.item(0).text() == "b0"
        well.setCurrentRow(0)
        well.remove_selected()
        assert len(grid_cells(h)) == 2
        window.close()
    finally:
        h.close()


# ---- Batches -------------------------------------------------------------------------------------------


FIELDS = [{"name": "Hero", "kind": "image"}, {"name": "Hero Detail", "kind": "image"},
          {"name": "Views", "kind": "grid"}, {"name": "Title", "kind": "text"}]


def test_sheets_from_spreadsheets_json_and_folders():
    from pixelref.builtins.templates.sheets import (SheetError, file_names, sheets_from_data, sheets_from_folder,
                                                    sheets_from_table)

    rows = "File\thero\tViews\tTitle\nrifle\ta.png\tv1.png; v2.png\tRifle\n\t\t\tPistol\n"
    assert sheets_from_table(rows, FIELDS) == [
        {"file": "rifle", "Hero": "a.png", "Views": ["v1.png", "v2.png"], "Title": "Rifle"}, {"Title": "Pistol"}]
    assert sheets_from_table("Hero,Title\nb.png,\"Sword, long\"\n", FIELDS) == [{"Hero": "b.png",
                                                                               "Title": "Sword, long"}]
    try:
        sheets_from_table("Hero,Colour\nx,y\n", FIELDS)
        raise AssertionError("an unknown column should fail")
    except SheetError as exc:
        assert "'Colour'" in str(exc)
    assert sheets_from_data({"defaults": {"fit": "cover"}, "sheets": [{"Title": "A"}, {"defaults": {"anchor": "top"}}]}) \
        == [{"Title": "A", "defaults": {"fit": "cover"}}, {"defaults": {"fit": "cover", "anchor": "top"}}]

    root = TMP / "batch_folders"
    for sheet, files in {"rifle": ["Hero_v003.png", "hero detail.png", "a_000.png", "a_090.png"],
                         "pistol": ["hero.png"], "empty": []}.items():
        (root / sheet).mkdir(parents=True, exist_ok=True)
        for file in files:
            make_png(f"batch_folders/{sheet}/{file}", 8, 8)
    (root / "rifle" / "Title.txt").write_text("Hero Rifle\n")
    sheets = sheets_from_folder(root, FIELDS)
    assert [s["file"] for s in sheets] == ["pistol", "rifle"], "folders without images are skipped"
    rifle = sheets[1]
    assert rifle["Hero"].endswith("Hero_v003.png") and rifle["Hero Detail"].endswith("hero detail.png")
    assert [Path(p).name for p in rifle["Views"]] == ["a_000.png", "a_090.png"], "the rest go to the grid"
    assert rifle["Title"] == "Hero Rifle"

    names = file_names([{"Title": "A"}, {"Title": "A"}, {"file": "x/y"}, {}], "{{Title}} {{#}}", FIELDS, "Sheet")
    assert names == ["A 01", "A 02", "x_y", "Sheet 04"]


def test_batch_export_renders_every_sheet_and_leaves_the_board_alone():
    from PySide6.QtGui import QImage

    h = make()
    try:
        area, hero, cap = sheet(h)
        make_template(h, area, hero, cap)
        h.run("templates.fill", {"Artist": "Me"})
        steps = h.session.undo.stack.labels()
        red, blue = str(make_png("b_red.png", 400, 400, "#ff0000")), str(make_png("b_blue.png", 400, 400, "#0000ff"))
        sheets = [{"Hero": red, "Title": "Red"}, {"Hero": blue, "Title": "Blue", "file": "second"}]
        out = TMP / "batch_out"
        problems = h.run("templates.check_sheets", sheets + [{"Hero": "nope.png"}])
        assert problems[:2] == [None, None] and "not found" in problems[2]
        try:
            h.run("templates.export_batch", sheets + [{"Hero": "nope.png"}], str(out))
            raise AssertionError("a bad sheet stops the batch")
        except Exception as exc:  # noqa: BLE001
            assert "Sheet 3" in str(exc)
        written = h.run("templates.export_batch", sheets, str(out), ".png", "{{Title}}")
        assert [Path(p).name for p in written] == ["Red.png", "second.png"]
        image = QImage(written[1])
        assert image.size().width() == 800 and image.pixelColor(200, 200).blue() > 200
        assert QImage(written[0]).pixelColor(200, 200).red() > 200
        assert h.attr(cap, "text") == "Hero Rifle by Me", "the board is as it was"
        assert h.session.undo.stack.labels() == steps, "and there's nothing to undo"
    finally:
        h.close()


def load_board(h, path):
    """A .pxref file read into a scratch scene (the harness's board is not touched)."""
    from pixelref.core.scene import SceneGraph
    from pixelref.core.scene_file import SceneParser

    board = SceneGraph(types=h.scene.types, app_version=h.scene.app_version)
    SceneParser().load_into_scene(board, Path(path).read_text(encoding="utf-8"))
    return board


def template_attrs(board):
    """Every template attribute still written on a scratch scene's nodes (defaults included)."""
    return {(n.name, k) for n in board.iter_nodes() for k in n.attrs if k.startswith("tpl_")}


def asset_colour(board, node):
    from PySide6.QtGui import QImage

    image = QImage()
    assert image.loadFromData(board.assets[node.attrs["asset"]].data), "the image is embedded"
    return image.pixelColor(image.width() // 2, image.height() // 2)


def test_batch_export_bakes_sheets_into_plain_boards():
    h = make()
    try:
        area, hero, cap = sheet(h)
        make_template(h, area, hero, cap)
        h.run("templates.fill", {"Artist": "Me"})
        steps = h.session.undo.stack.labels()
        red, blue = str(make_png("k_red.png", 400, 400, "#ff0000")), str(make_png("k_blue.png", 400, 400, "#0000ff"))
        sheets = [{"Hero": red, "Title": "Red"}, {"Hero": blue, "Title": "Blue", "file": "second"}]
        out = TMP / "bake_out"
        written = h.run("templates.export_batch", sheets, str(out), ".pxref", "{{Title}}")
        assert [Path(p).name for p in written] == ["Red.pxref", "second.pxref"]
        for path, colour, title in zip(written, ("red", "blue"), ("Red", "Blue")):
            board = load_board(h, path)
            assert [board.nodes[r].node_type for r in board.roots] == ["render_area"], "just the render area"
            assert template_attrs(board) == set(), "nothing of the template is left"
            image = next(n for n in board.iter_nodes() if n.node_type == "image")
            assert not image.attrs.get("path"), "embedded, not linked"
            assert getattr(asset_colour(board, image), colour)() > 200
            text = next(n for n in board.iter_nodes() if n.node_type == "annotation_text")
            assert text.attrs["text"] == f"{title} by J. Tran"
        assert h.attr(cap, "text") == "Hero Rifle by Me", "the board is as it was"
        assert h.session.undo.stack.labels() == steps, "and there's nothing to undo"
        assert h.run("templates.fields"), "still a template"
    finally:
        h.close()


def test_export_to_dispatches_pxref_and_still_renders_images():
    from PySide6.QtGui import QImage

    h = make()
    try:
        area, hero, cap = sheet(h)
        make_template(h, area, hero, cap)
        green = str(make_png("k_green.png", 400, 400, "#00ff00"))
        h.run("templates.fill", {"Hero": green, "Title": "Green"})
        size = h.run("render_area.export_to", area, str(TMP / "one.pxref"))
        assert size == [800, 400]
        board = load_board(h, TMP / "one.pxref")
        assert template_attrs(board) == set()
        assert asset_colour(board, next(n for n in board.iter_nodes() if n.node_type == "image")).green() > 200
        h.run("render_area.export_to", area, str(TMP / "one.png"))
        assert QImage(str(TMP / "one.png")).width() == 800, "images render as before"
        try:
            h.run("templates.save_baked", hero, str(TMP / "nope.pxref"))
            raise AssertionError("only a render area bakes")
        except Exception as exc:  # noqa: BLE001
            assert "not a render area" in str(exc)
    finally:
        h.close()


def test_a_baked_grid_keeps_its_cells_as_plain_images():
    h = make()
    try:
        area, images, captions = turntable(h)
        h.run("templates.make", area, {}, {}, {"Views": {"nodes": images, "captions": captions}})
        paths = [str(make_png(f"kturn{i}.png", 300, 150, "#2080c0")) for i in range(6)]
        h.run("templates.fill", {"Views": paths})
        path = h.run("templates.save_baked", area, str(TMP / "grid.pxref"))
        board = load_board(h, path)
        assert template_attrs(board) == set()
        assert sum(1 for n in board.iter_nodes() if n.node_type == "image") == 6
        texts = sorted(n.attrs["text"] for n in board.iter_nodes() if n.node_type == "annotation_text")
        assert texts == sorted(Path(p).stem for p in paths)
        assert len(grid_cells(h)) == 6, "the board's template is untouched"
    finally:
        h.close()


def test_bake_in_place_from_the_form():
    h = make()
    try:
        area, hero, cap = sheet(h)
        make_template(h, area, hero, cap)
        h.run("templates.fill", {"Title": "Baked"})
        h.app.run_command("templates.fill_form")
        form = next(w for w in QApplication.topLevelWidgets() if isinstance(w, FillForm) and w.isVisible())
        form._bake()
        assert not form.isVisible(), "the form closes: nothing left to fill"
        assert h.run("templates.fields") == [] and h.attr(cap, "text") == "Baked by J. Tran"
        assert not h.attr(cap, "tpl_text") and not h.attr(hero, "tpl_field")
        h.undo()
        assert h.run("templates.fields"), "undo brings the template back"
    finally:
        h.close()


def test_the_batch_table():
    from pixelref.builtins.templates.batch import BatchDialog

    h = make()
    try:
        area, hero, cap = sheet(h)
        make_template(h, area, hero, cap)
        h.app.run_command("templates.batch_dialog")
        dialog = next(w for w in QApplication.topLevelWidgets() if isinstance(w, BatchDialog) and w.isVisible())
        assert [c["name"] for c in dialog.columns] == ["File name", "Hero", "Title", "Artist"]
        red = str(make_png("t_red.png", 50, 50, "#ff0000"))
        dialog.paste(f"Title\tArtist\tHero\nRifle\tAna\t{red}\nPistol\tBo\t\n")
        assert dialog.sheets() == [{"Title": "Rifle", "Artist": "Ana", "Hero": red}, {"Title": "Pistol", "Artist": "Bo"}]
        dialog.table.setCurrentCell(1, 3)
        dialog.paste("Cy")
        assert dialog.sheets()[1]["Artist"] == "Cy", "pasting plain cells goes from the current cell"
        dialog.drop_files(1, 1, [red])
        assert dialog.sheets()[1]["Hero"] == red
        assert dialog.check() == [None, None] and dialog.export_button.isEnabled()
        dialog.table.item(0, 1).setText("missing.png")
        assert dialog.check()[0] and not dialog.export_button.isEnabled()
        dialog.table.item(0, 1).setText(red)
        dialog.table.setCurrentCell(1, 0)
        dialog.show_row()
        assert h.attr(cap, "text") == "Pistol by Cy"
        h.undo()
        assert h.attr(cap, "text") == "Hero Rifle by J. Tran", "showing a sheet is one undo step"
        saved = TMP / "batch_sheets.json"
        dialog.save(str(saved))
        dialog.table.setRowCount(0)
        dialog.load(str(saved))
        assert len(dialog.sheets()) == 2
        written = dialog.export_all(str(TMP / "batch_table_out"))
        assert len(written) == 2
        dialog.close()
    finally:
        h.close()


def test_fields_are_marked_on_the_board_and_the_marks_can_be_turned_off():
    from pixelref.builtins.templates.ui import field_markers

    h = make()
    try:
        area, hero, cap = sheet(h)
        assert not any(field_markers(h.scene, h.run("templates.fields")).values())
        make_template(h, area, hero, cap)
        marks = field_markers(h.scene, h.run("templates.fields"))
        assert marks["images"] == [(hero, "Hero")] and marks["texts"] == [(cap, ["Title", "Artist"])]
        assert marks["areas"] == {area: 3}, "the area says it's a template, with how many fields"
        on = h.app.actions.get("templates.show_fields")
        assert h.app.run_command("templates.toggle_show_fields") is False
        assert h.app.run_command("templates.toggle_show_fields") is True
        assert on is not None
    finally:
        h.close()


def test_editing_a_template_keeps_its_slots_samples_and_what_it_shows():
    h = make()
    try:
        area, hero, cap = sheet(h)
        make_template(h, area, hero, cap)
        box, sample = h.attr(hero, "tpl_box"), h.attr(hero, "tpl_sample")
        h.run("templates.fill", {"Hero": wide_png(), "Artist": "Ana"})
        assert h.attr(hero, "scale") == [0.4, 0.4]
        h.run("templates.make", area, {hero: {"field": "Beauty", "fit": "cover", "lock": True}}, {cap: {
            "text": "{{Title}} by {{Artist}}", "samples": {"Title": "Hero Rifle", "Artist": "J. Tran"}}})
        assert h.attr(hero, "tpl_box") == box and h.attr(hero, "tpl_sample") == sample, "the slot and sample stay"
        assert h.attr(hero, "tpl_field") == "Beauty" and h.attr(hero, "tpl_lock") is True
        assert h.attr(hero, "crop") == [375.0, 0.0, 250.0, 250.0], "the image shown is placed again by the new fit"
        assert h.attr(cap, "text") == "Hero Rifle by Ana", "filled words stay"

        area2, images, captions = turntable(h, 2)
        h.run("templates.make", area2, {}, {}, {"Views": {"nodes": images, "captions": captions}})
        h.run("templates.fill", {"Views": [wide_png()] * 3})
        first = grid_cells(h)[0]
        h.run("templates.make", area2, {}, {}, {"Angles": {"first": first, "fit": "stretch"}})
        cells = grid_cells(h, "Angles")
        assert len(cells) == 3, "a kept grid keeps what it shows"
        assert all(h.attr(c, "tpl_resolved")["settings"]["fit"] == "stretch" for c in cells)
        h.run("templates.make", area2, {}, {}, {})
        assert not [f for f in h.run("templates.fields") if f["kind"] == "grid"], "left out: no longer a grid"
        assert all(h.scene.has(c) for c in cells), "its cells stay as plain images"
    finally:
        h.close()


def test_copies_outside_a_template_and_stale_grid_data_are_not_fields():
    h = make()
    try:
        area, images, captions = turntable(h, 2)
        h.run("templates.make", area, {}, {}, {"Views": {"nodes": images, "captions": captions}})
        first = images[0]
        outside = h.add_image("copy", 2000, 2000, 50, 50)
        h.run("set_attrs", outside, {k: h.attr(first, k) for k in ("tpl_grid", "tpl_cell", "tpl_box")})
        h.run("set_attrs", images[1], {"tpl_field": "Side", "tpl_grid": h.attr(first, "tpl_grid")})
        fields = {f["name"]: f for f in h.run("templates.fields")}
        assert fields["Views"]["nodes"] == [first], "the copy outside the area isn't the grid"
        assert h.attr(images[1], "tpl_cell") == "Views" and "Side" not in fields, "a cell isn't a field"
        h.run("templates.repair", area)
        assert h.attr(images[1], "tpl_grid") is None, "grid data on a cell that isn't first is cleared"
        assert h.attr(first, "tpl_grid")["name"] == "Views"
    finally:
        h.close()


def test_make_template_lists_the_sheet_top_to_bottom_with_grid_offers_folded_below():
    from pixelref.builtins.templates.ui import MakeTemplateDialog

    h = make()
    seen = {}
    original = MakeTemplateDialog.exec
    try:
        area = h.run("render_area.create", 0, 0, None, None, 1000, 700, title="Turn")
        low = h.add_image("low_left", 20, 250, 300, 400)  # made first, lower on the sheet
        col = h.add_image("column_top", 20, 20, 300, 150)
        high = h.add_image("top_right", 760, 20, 200, 200)
        mid = h.add_image("mid_right", 760, 300, 200, 200)
        cap = h.create("annotation_text", "cap", text="Hero", translate=[400.0, 20.0])
        h.run("backdrops.settle", [low, col, high, mid, cap])
        h.refresh()
        h.run("group", [col, low])  # a tall group around the left column must not pull it into one row
        h.refresh()

        def run(dialog):
            seen["order"] = [r["node"] for r in dialog.rows]
            seen["labels"] = {r["node"]: r["label"].text() for r in dialog.rows}
            seen["names"] = {r["node"]: r["field"].text() for r in dialog.rows}
            seen["offered"] = [g["name"].text() for g in dialog.grids]
            seen["section"] = not dialog.grid_section.isHidden()
            seen["folded"] = dialog.grid_body.isHidden()
            seen["toggle"] = dialog.grid_toggle.text()
            dialog.grid_toggle.setChecked(True)
            seen["opened"] = not dialog.grid_body.isHidden()
            return False

        MakeTemplateDialog.exec = run
        h.app.run_command("templates.make_dialog", area)
        assert seen["order"] == [col, cap, high, low, mid], "the sheet row by row, not the order things were made"
        assert seen["labels"][high] == "Image · top right · top_right.png"
        assert seen["labels"][low] == "Image · middle left · low_left.png"
        assert seen["names"][high] == "top_right", "an image's field is named after its file"
        assert seen["offered"] == ["Images"] and seen["section"], "same-size images are still offered"
        assert seen["folded"] and "1 set" in seen["toggle"], "but folded below the list, saying what's inside"
        assert seen["opened"]
    finally:
        MakeTemplateDialog.exec = original
        h.close()


def test_the_edit_template_dialog_shows_the_current_setup():
    from pixelref.builtins.templates.ui import MakeTemplateDialog

    h = make()
    seen = {}
    original = MakeTemplateDialog.exec
    try:
        area, hero, cap = sheet(h)
        make_template(h, area, hero, cap)
        h.run("templates.set_slot", [hero], fit="cover", upscale="never")
        h.run("templates.fill", {"Hero": wide_png()})
        before = {k: v for k, v in h.attrs(hero).items()}

        def run(dialog):
            seen["title"] = dialog.windowTitle()
            seen["ok"] = dialog.ok.text()
            row = next(r for r in dialog.rows if r["node"] == hero)
            seen["name"], seen["settings"] = row["field"].text(), row["slot"].settings()
            dialog._accept()
            row["field"].setText("Title")
            seen["clash"] = dialog.problem.text()
            return True

        MakeTemplateDialog.exec = run
        h.app.run_command("templates.make_dialog", area)
        assert seen["title"].startswith("Edit Template") and seen["ok"] == "Save Changes"
        assert seen["name"] == "Hero" and seen["settings"] == {"fit": "cover", "anchor": "center",
                                                                 "upscale": "never", "lock": False}
        assert h.attrs(hero) == before, "saving without changes changes nothing"
        assert "Title" in seen["clash"], "a name used twice is caught before saving"
    finally:
        MakeTemplateDialog.exec = original
        h.close()


def test_slots_follow_their_image_when_the_designer_moves_it():
    h = make()
    try:
        area, hero, cap = sheet(h)
        make_template(h, area, hero, cap)
        assert h.attr(hero, "tpl_box") == [0.0, 0.0, 400.0, 400.0]
        h.run("set_attrs", hero, {"translate": [100.0, 0.0], "scale": [0.5, 0.5]})  # the designer moves it
        assert h.attr(hero, "tpl_box") == [100.0, 0.0, 200.0, 200.0], "the slot goes with it"
        h.run("templates.fill", {"Hero": wide_png()})
        assert h.attr(hero, "translate") == [100.0, 75.0] and h.attr(hero, "scale") == [0.2, 0.2], \
            "a filled image fits the moved slot"
        h.run("set_attr", f"{hero}.translate", [150.0, 75.0])  # and a filled one, moved by hand
        assert h.attr(hero, "tpl_box")[:2] == [150.0, 0.0]
        h.run("templates.fill", {"Hero": None})
        assert h.attr(hero, "translate") == [150.0, 0.0], "the sample moved along with the slot"
        h.undo()
        assert h.attr(hero, "tpl_box")[:2] == [150.0, 0.0]
    finally:
        h.close()


# ---- Several templates: shared names, each template's own values ---------------------------------------


def two_layouts(h):
    """Like a horizontal and a vertical contact sheet: two templates with the same fields."""
    made = {}
    for title, x in (("sheet_h", 0.0), ("sheet_v", 2000.0)):
        area = h.run("render_area.create", x, 0, None, None, 800, 400, title=title)
        hero = h.add_image(f"hero_{title}", x, 0, 400, 400)
        cap = h.create("annotation_text", f"cap_{title}", text="Hero Rifle", translate=[x + 450.0, 20.0])
        h.run("backdrops.settle", [hero, cap])
        h.refresh()
        h.run("templates.make", area, {hero: "Hero"}, {cap: "Title"})
        made[title] = (area, hero, cap)
    return made


def test_a_field_name_fills_every_template_and_a_templates_own_value_always_wins():
    h = make()
    try:
        t = two_layouts(h)
        (_ah, hero_h, cap_h), (_av, hero_v, cap_v) = t["sheet_h"], t["sheet_v"]
        h.run("templates.fill", {"Title": "Shared"})
        assert h.attr(cap_h, "text") == h.attr(cap_v, "text") == "Shared", "a field name goes everywhere"
        h.run("templates.fill", {"sheet_v.Title": "Vertical only"})
        assert (h.attr(cap_h, "text"), h.attr(cap_v, "text")) == ("Shared", "Vertical only")
        h.run("templates.fill", {"Title": "Changed"})
        assert (h.attr(cap_h, "text"), h.attr(cap_v, "text")) == ("Changed", "Vertical only"), \
            "the template's own value still wins"
        h.run("templates.fill", {"templates": {"sheet_v": {"Title": None}}})
        assert h.attr(cap_v, "text") == "Changed", "null in a template: back to the shared value"

        wide = wide_png()
        h.run("templates.fill", {"Hero": {"image": wide, "fit": "cover"},
                                 "templates": {"sheet_v": {"defaults": {"fit": "stretch"}}}})
        assert h.attr(hero_h, "tpl_resolved")["settings"]["fit"] == "cover"
        resolved = h.attr(hero_v, "tpl_resolved")
        assert resolved["settings"]["fit"] == "stretch" and resolved["sources"]["fit"] == "sheet_v defaults", \
            "a template's defaults beat the shared item"
        h.run("templates.fill", {"sheet_v.Hero": {"image": wide, "fit": "contain"}})
        assert h.attr(hero_v, "tpl_resolved")["sources"]["fit"] == "sheet_v", "its own item beats its defaults"

        saved = h.run("templates.inputs")
        assert saved["Title"] == "Changed" and saved["Hero"]["fit"] == "cover"
        assert saved["templates"] == {"sheet_v": {"defaults": {"fit": "stretch"},
                                                  "Hero": {"image": wide, "fit": "contain"}}}
        h.run("templates.reset")
        assert h.run("templates.inputs") == {} and h.attr(cap_v, "text") == "Hero Rifle"
        h.run("templates.fill", saved)
        assert h.run("templates.inputs") == saved, "inputs round trip, template sections included"
    finally:
        h.close()


def test_template_names_are_checked_before_anything_changes():
    h = make()
    try:
        t = two_layouts(h)
        for data, message in (({"sheet_x.Title": "a"}, "no template called 'sheet_x'"),
                              ({"templates": {"sheet_x": {}}}, "no template called 'sheet_x'"),
                              ({"sheet_v.Nope": "a"}, "sheet_v has no field 'Nope'"),
                              ({"Nope": 1}, "the templates have: Hero, Title")):
            try:
                h.run("templates.fill", {"Title": "first", **data})
                raise AssertionError(f"{data} should fail")
            except Exception as exc:  # noqa: BLE001
                assert message in str(exc), (message, str(exc))
        assert h.attr(t["sheet_h"][2], "text") == "Hero Rifle", "nothing changed"
        h.run("set_attr", f"{t['sheet_v'][0]}.title", "sheet_h")
        try:
            h.run("templates.fill", {"sheet_h.Title": "a"})
            raise AssertionError("two templates with one title can't be told apart")
        except Exception as exc:  # noqa: BLE001
            assert "two templates are called 'sheet_h'" in str(exc)
    finally:
        h.close()


def test_template_columns_in_spreadsheets_and_the_batch_table():
    from pixelref.builtins.templates.batch import BatchDialog
    from pixelref.builtins.templates.sheets import sheets_from_table

    fields = [{"name": "Title", "kind": "text"}, {"name": "Hero", "kind": "image"}]
    assert sheets_from_table("Title\tsheet_v.Title\nA\tB\n", fields) == [{"Title": "A", "sheet_v.Title": "B"}]
    h = make()
    try:
        t = two_layouts(h)
        h.app.run_command("templates.batch_dialog")
        dialog = next(w for w in QApplication.topLevelWidgets() if isinstance(w, BatchDialog) and w.isVisible())
        dialog.set_sheets([{"Title": "A", "defaults": {"fit": "cover"},
                            "templates": {"sheet_v": {"Title": "A (vertical)"}}}])
        assert any(c["key"] == "sheet_v.Title" for c in dialog.columns), "a column for the template's own value"
        assert dialog.sheets() == [{"Title": "A", "sheet_v.Title": "A (vertical)", "defaults": {"fit": "cover"}}], \
            "nothing is lost on the way through the table"
        written = dialog.export_all(str(TMP / "batch_two_layouts"))
        assert sorted(Path(p).name for p in written) == ["Sheet 01 - sheet_h.png", "Sheet 01 - sheet_v.png"]
        assert h.attr(t["sheet_v"][2], "text") == "Hero Rifle", "the board is left as it was"
        dialog.close()
    finally:
        h.close()


# ---- python -m pixelref render ---------------------------------------------------------------------------


def _render_here(*args: str) -> tuple[int, str]:
    """The render command on the example board, without starting another Python: (exit code, what it said)."""
    import contextlib
    import io

    from pixelref import render_cli

    board = Path(__file__).resolve().parents[1] / "examples" / "templates" / "contact_sheet.pxref"
    with contextlib.redirect_stderr(io.StringIO()) as said:
        code = render_cli.main([str(board), *args])
    return code, said.getvalue()


def test_the_render_command_fills_and_renders_the_example_board():
    import subprocess

    from PySide6.QtGui import QImage

    repo = Path(__file__).resolve().parents[1]
    example = repo / "examples" / "templates"
    out = TMP / "render_cli"
    done = subprocess.run([sys.executable, "-m", "pixelref", "render", str(example / "contact_sheet.pxref"),
                           "--sheets", str(example / "cast.json"), "--out", str(out)],
                          cwd=repo, capture_output=True, text=True, timeout=180,
                          env={**os.environ, "QT_QPA_PLATFORM": "offscreen"})
    assert done.returncode == 0, done.stderr
    names = sorted(p.name for p in out.iterdir())
    assert names == ["morpheus - contact_sheet_h.png", "morpheus - contact_sheet_v.png",
                     "trinity - contact_sheet_h.png", "trinity - contact_sheet_v.png"], names
    image = QImage(str(out / "trinity - contact_sheet_h.png"))
    assert (image.width(), image.height()) == (800, 600), (image.width(), image.height())

    os.chdir(repo)
    code, said = _render_here("--inputs", "examples/templates/trinity.json", "--template", "contact_sheet_v",
                              "--out", str(out / "one"))
    assert code == 0, said
    assert [p.name for p in (out / "one").iterdir()] == ["trinity.png"], \
        "relative paths work from anywhere; --template picks one"

    code, said = _render_here("--inputs", str(example / "trinity.json"), "--template", "nope", "--out", str(out / "bad"))
    assert code == 1 and "No template called 'nope'" in said
    assert not (out / "bad").exists(), "nothing is written when something is wrong"


# ---- EXR view settings from the inputs ------------------------------------------------------------------


def test_inputs_set_how_an_exr_is_shown_and_the_slot_keeps_its_own_view():
    exr = str(Path(__file__).resolve().parent / "data" / "GammaChart.exr")
    h = make()
    try:
        area = h.run("render_area.create", 0, 0, None, None, 800, 400, title="plates")
        hero = h.add_image("hero", 0, 0, 400, 400)
        h.run("backdrops.settle", [hero])
        h.refresh()
        h.run("templates.make", area, {hero: "Hero"}, {})
        defaults = {"exposure": 0.0, "gamma": 1.0, "channel": "rgb"}

        def shown(key: str):  # sparse attributes are absent at their defaults
            value = h.attr(hero, key)
            return defaults[key] if value is None else value

        h.run("templates.fill", {"Hero": {"image": exr, "exposure": 2, "channel": "r"}})
        assert (shown("exposure"), shown("channel")) == (2.0, "r")
        assert h.attr(hero, "tpl_resolved")["sources"]["exposure"] == "inputs"
        assert h.run("templates.inputs")["Hero"] == {"image": exr, "exposure": 2.0, "channel": "r"}

        h.run("templates.fill", {"Hero": exr, "defaults": {"exposure": -1}})
        assert (shown("exposure"), shown("channel")) == (-1.0, "rgb"), "defaults; the rest back"

        h.run("templates.fill", {"Hero": None, "defaults": None})
        assert shown("exposure") == 0.0, "the sample shows with the slot's own view"
        h.run("set_attr", f"{hero}.exposure", 0.5)  # the designer sets the slot's view by hand
        assert h.attr(hero, "tpl_view") == {"exposure": 0.5}
        h.run("templates.fill", {"Hero": exr})
        assert shown("exposure") == 0.5 and h.attr(hero, "tpl_resolved")["sources"]["exposure"] == "template"
        h.run("set_attr", f"{hero}.gamma", 2.2)  # on a filled slot: it becomes the slot's setting
        h.run("templates.fill", {"Hero": {"image": exr, "exposure": 1}})
        assert (shown("exposure"), shown("gamma")) == (1.0, 2.2), "inputs win; the slot keeps gamma"

        for bad, message in (({"exposure": 99}, "Hero.exposure: expected a number from -20 to 20"),
                             ({"channel": "x"}, "Hero.channel: 'x' is not one of"),
                             ({"colorspace": 3}, "Hero.colorspace: expected a name")):
            try:
                h.run("templates.fill", {"Hero": {"image": exr, **bad}})
                raise AssertionError(f"{bad} should fail")
            except Exception as exc:  # noqa: BLE001
                assert message in str(exc), (message, str(exc))
        assert shown("exposure") == 1.0, "nothing changed"
    finally:
        h.close()


# ---- Round trip: a template render carries its inputs ---------------------------------------------------


def test_a_template_render_carries_its_inputs_back_to_the_board():
    from pixelref.builtins.templates.sheets import inputs_from_png

    h = make()
    try:
        t = two_layouts(h)
        area_v = t["sheet_v"][0]
        h.run("templates.fill", {"Title": "Shared", "sheet_v.Title": "Tall"})
        saved = h.run("templates.inputs")
        png = TMP / "round trip - sheet_v.png"
        h.run("render_area.export_to", area_v, str(png))
        found = inputs_from_png(png)
        assert (found["template"], found["inputs"]) == ("sheet_v", saved)

        h.run("templates.reset")
        h.run("templates.fill_file", str(png))
        assert h.run("templates.inputs") == saved and h.attr(t["sheet_v"][2], "text") == "Tall"
        assert h.run("templates.read_sheets", str(png)) == [dict(saved, file="round trip")], \
            "a render read as a sheet: named without its template"

        plain_area = h.run("render_area.create", 5000, 0, None, None, 100, 100, title="plain")
        plain = TMP / "plain.png"
        h.run("render_area.export_to", plain_area, str(plain))
        assert inputs_from_png(plain) is None, "only template renders carry inputs"
        try:
            h.run("templates.fill_file", str(plain))
            raise AssertionError("a PNG without inputs can't fill")
        except Exception as exc:  # noqa: BLE001
            assert "is not a template render" in str(exc)
    finally:
        h.close()


def test_the_render_command_checks_its_colour_options():
    check = ("--inputs", str(Path(__file__).resolve().parents[1] / "examples" / "templates" / "trinity.json"), "--check")
    code, said = _render_here(*check, "--builtin-color")
    assert code == 0 and "built-in linear" in said, said
    code, said = _render_here(*check, "--builtin-color", "--view", "Raw")
    assert code == 2 and "can't be combined" in said


# ---- Clear Template and the grid offer ------------------------------------------------------------------


def test_clear_template_makes_the_area_a_plain_render_area_again():
    h = make()
    try:
        area, images, captions = turntable(h, 3)
        h.run("templates.make", area, {}, {}, {"Views": {"nodes": images, "captions": captions}})
        title = h.create("annotation_text", "title", text="Shot", translate=[600.0, 400.0])
        h.run("backdrops.settle", [title])
        h.run("templates.make", area, {}, {title: "Title"}, {"Views": {"first": images[0]}})
        h.run("templates.fill", {"Title": "SHOT_010", "Views": [str(make_png("clr.png", 300, 150, "#c03020"))]})
        shown = {n: (h.attr(n, "translate"), h.attr(n, "scale"), h.attr(n, "text")) for n in h.scene.descendants(area)}
        h.select([images[0]])  # an item inside the area picks the area
        assert h.run("templates.clear") == [area]
        assert h.run("templates.fields") == []
        for name in h.scene.descendants(area):
            assert not any(k.startswith("tpl_") and v not in (None, "", False, "contain", "center", "warn")
                           for k, v in h.attrs(name).items()), (name, h.attrs(name))
            assert (h.attr(name, "translate"), h.attr(name, "scale"), h.attr(name, "text")) == shown[name], \
                "everything keeps what it shows"
        assert h.attr(area, "tpl_inputs") is None
        assert h.run("templates.clear", [area]) == [], "a plain area: nothing to clear"
        h.undo()
        assert {f["name"] for f in h.run("templates.fields")} == {"Title", "Views"}, "one undo brings it back"
        try:
            h.run("templates.clear", [title])
            raise AssertionError("only render areas can be cleared")
        except Exception as exc:
            assert "not a render area" in str(exc)
    finally:
        h.close()


def test_make_template_only_offers_grids_and_says_how_to_get_one():
    from pixelref.builtins.templates.ui import MakeTemplateDialog

    h = make()
    seen = []
    original = MakeTemplateDialog.exec
    try:
        area = h.run("render_area.create", 0, 0, None, None, 1000, 500, title="Turn")
        a = h.add_image("a", 20, 20, 200, 200)
        b = h.add_image("b", 260, 20, 300, 300)
        h.run("backdrops.settle", [a, b])
        h.refresh()

        def run(dialog):
            seen.append({"grids": [(g["name"].text(), g["check"].isChecked()) for g in dialog.grids],
                         "hint": not dialog.grid_hint.isHidden(), "section": not dialog.grid_section.isHidden()})
            return False

        MakeTemplateDialog.exec = run
        h.app.run_command("templates.make_dialog", area)
        assert seen[-1] == {"grids": [], "hint": True, "section": False}, "different sizes: a hint, no offer"
        h.select([b])
        h.run("select", [a], add=True)
        h.run("arrange.match", "size")
        h.refresh()
        h.app.run_command("templates.make_dialog", area)
        assert seen[-1] == {"grids": [("Images", False)], "hint": False, "section": True}, \
            "same size: offered, but unticked"
        assert h.run("templates.fields") == []
    finally:
        MakeTemplateDialog.exec = original
        h.close()
