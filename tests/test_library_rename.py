"""Boards kept in the library's own folder and boards saved elsewhere: telling them apart, and renaming
the file with the board (undo, taken names, open boards with unsaved changes, other windows)."""

from __future__ import annotations

import os
from pathlib import Path
from unittest import mock

from harness import raises, tmp_dir
from PySide6.QtCore import Qt
from test_files_windows import Session, _drain
from test_library import library_session
from test_library_ui import app_with_library, library_panel, settle

from pixelref.builtins.library.model import PLACE_ROLE
from pixelref.core.errors import CommandError
from pixelref.core.scene_file import read_board_id


def _files(api) -> list[str]:
    return sorted(p.name for p in api.boards_folder().glob("*.pxref"))


def test_renaming_a_library_board_renames_its_file_and_undo_puts_both_back():
    session, api = library_session()
    try:
        info = session.run("library.new_board", "Knight")
        renamed = session.run("library.board_set", info["id"], "Hero: final")
        assert _files(api) == ["Hero- final.pxref"] and renamed["name"] == "Hero: final" and renamed["exists"]
        assert Path(renamed["file"]).name == "Hero- final.pxref"
        assert session.scene_path.name == "Hero- final.pxref", "the open board follows"
        session.save_file()
        assert _files(api) == ["Hero- final.pxref"] and len(api.store.boards()) == 1
        assert session.run("library.undo") == "Edit board"
        back = session.run("library.info", info["id"])
        assert _files(api) == ["Knight.pxref"] and back["name"] == "Knight" and back["exists"]
        assert session.scene_path.name == "Knight.pxref"
    finally:
        session.shutdown()


def test_a_taken_name_gets_a_number_and_changing_only_the_case_works():
    session, api = library_session()
    try:
        first = session.run("library.new_board", "Knight")
        second = session.run("library.new_board", "Dragon")
        before = Path(first["file"]).read_bytes()
        session.run("library.board_set", second["id"], "Knight")
        assert _files(api) == ["Knight 2.pxref", "Knight.pxref"] and Path(first["file"]).read_bytes() == before
        session.run("library.board_set", first["id"], "KNIGHT")
        assert "KNIGHT.pxref" in _files(api) and len(_files(api)) == 2
        session.run("library.board_set", first["id"], note="only a note")
        assert "KNIGHT.pxref" in _files(api)
    finally:
        session.shutdown()


def test_a_file_saved_elsewhere_keeps_its_name():
    session, api = library_session()
    try:
        file = tmp_dir() / "client.pxref"
        session.run("save_scene", str(file))
        info = session.run("library.add", str(file))
        after = session.run("library.board_set", info["id"], "My name for it")
        assert file.is_file() and after["name"] == "My name for it" and Path(after["file"]) == file
    finally:
        session.shutdown()


def test_a_file_that_cannot_be_renamed_changes_nothing():
    session, api = library_session()
    try:
        info = session.run("library.new_board", "Knight")
        with mock.patch.object(os, "rename", side_effect=PermissionError("locked")):
            with raises(CommandError):
                session.run("library.board_set", info["id"], "Hero")
        assert session.run("library.info", info["id"])["name"] == "Knight" and _files(api) == ["Knight.pxref"]
        with mock.patch.object(api.store, "update_board", side_effect=RuntimeError("database")):
            with raises(Exception):
                session.run("library.board_set", info["id"], "Hero")
        assert _files(api) == ["Knight.pxref"], "the file has its name back"
    finally:
        session.shutdown()


def test_undo_when_the_old_name_was_taken_meanwhile_still_finds_the_file():
    session, api = library_session()
    try:
        info = session.run("library.new_board", "Knight")
        session.run("library.board_set", info["id"], "Hero")
        other = api.boards_folder() / "Knight.pxref"
        other.write_text("something else", encoding="utf-8")
        session.run("library.undo")
        back = session.run("library.info", info["id"])
        assert back["name"] == "Knight" and back["exists"] and Path(back["file"]).name == "Hero.pxref"
        assert other.read_text(encoding="utf-8") == "something else"
    finally:
        session.shutdown()


def test_an_open_board_is_renamed_with_its_unsaved_changes_colour_and_place_in_the_lists():
    with app_with_library() as (h, api, lib):
        info = lib.new_board()
        old = Path(info["file"]).resolve()
        files = h.service("files")
        h.run("file.set_color", str(old), "green")
        h.run("file.open_path", str(old))  # puts it in Recent Files
        h.run("create_node", "annotation_rect", "Mine")
        assert h.service("recovery").autosave(background=False)
        h.run("library.board_set", info["id"], "Hero")
        new = str(old.with_name("Hero.pxref"))
        [row] = [b for b in files.open_boards() if not b["draft"]]
        assert row["path"] == new and row["name"] == "Hero" and row["unsaved"] and row["active"]
        assert h.session.unsaved and h.session.scene.has("Mine") and "Hero" in h.window.windowTitle()
        assert files.file_color(new) == "green" and new in files.recent_files()
        recovery = h.service("recovery")
        assert recovery.snapshot_of(new) is not None and recovery.snapshot_of(str(old)) is None
        assert h.run("file.save") and not old.exists() and "Mine" in Path(new).read_text(encoding="utf-8")
        assert read_board_id(Path(new)) == info["id"] and len(api.store.boards()) == 1


def test_a_closed_board_with_unsaved_changes_keeps_them_when_it_is_renamed():
    with app_with_library() as (h, api, lib):
        info = lib.new_board()
        h.run("create_node", "annotation_rect", "Mine")
        h.run("file.close")
        h.run("library.board_set", info["id"], "Hero")
        [closed] = h.service("files").closed_boards()
        assert closed["unsaved"] and Path(closed["path"]).name == "Hero.pxref"
        assert h.run("file.reopen") and h.session.scene.has("Mine") and h.session.scene_path.name == "Hero.pxref"


def test_a_board_open_in_another_window_follows_the_new_name():
    with Session() as session:
        h = session.window()
        folder = tmp_dir()
        a = folder / "a.pxref"
        h.save_to(a)
        h.run("file.new")
        h.save_to(folder / "b.pxref")
        h.run("file.open_in_new_window", str(a))
        h2 = session.show_started()
        h2.add_image("edit", 5, 5)
        h2.session.mark_unsaved()
        os.rename(a, folder / "c.pxref")
        h.service("files").renamed(str(a), str(folder / "c.pxref"))
        _drain()
        assert h2.session.scene_path.name == "c.pxref" and h2.session.unsaved
        assert h2.run("file.save") and not a.exists()


def test_the_panels_show_where_a_board_is_kept():
    with app_with_library() as (h, api, lib):
        own = lib.new_board()
        file = tmp_dir() / "client.pxref"
        h.run("file.new")
        assert h.save_to(file)
        panel = library_panel(h, lib)
        settle()
        places = {}
        for node in panel.model.walk():
            index = panel.model.index_of(node)
            if node.kind == "bin" or node.kind == "unsorted":
                panel.model.fetchMore(index)
        for node in panel.model.walk():
            if node.kind == "board":
                index = panel.model.index_of(node)
                places[node.id] = (index.data(PLACE_ROLE), index.data(Qt.ToolTipRole))
        assert places[own["id"]][0] == "library" and "Kept in the library" in places[own["id"]][1]
        [other] = [v for k, v in places.items() if k != own["id"]]
        assert other[0] == "file" and "outside the library" in other[1]
        rows = {Path(r.path).name: r for r in h.service("files_panel").panels[0].rows}
        assert not rows[Path(own["file"]).name].place.isHidden()
        assert rows[Path(own["file"]).name].folder.text() == "Board Library"
        assert rows["client.pxref"].place.isHidden() and str(file.parent.name) in rows["client.pxref"].folder.text()
