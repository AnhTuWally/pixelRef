"""Boards made in the library (``library.new_board``): saved in its own folder and filed at once, copied
into the backups, restored from them, and added back when the database is older than they are.

Every test uses a library in a temporary folder; the user's real library is never touched.
"""

from __future__ import annotations

import os
import time
from pathlib import Path
from datetime import datetime
from unittest import mock

from PySide6.QtWidgets import QMessageBox

from harness import raises, tmp_dir
from test_library import library_session
from test_library_ui import _action, app_with_library, library_panel, settle

from pixelref.builtins.library import backup as bk
from pixelref.core.errors import CommandError
from pixelref.core.scene_file import board_id_of, read_board_id


def _age(path, seconds: float) -> None:
    when = time.time() - seconds
    os.utime(path, (when, when))


def _edit(session, name: str) -> None:
    session.scene.create_node("annotation_rect", name, attrs={"translate": [10, 20]})
    session.save_file()


def test_a_new_board_is_saved_filed_and_open_in_one_undo_step():
    session, api = library_session()
    try:
        art = session.run("library.bin_new", "Art")
        info = session.run("library.new_board", "Knight: ref/1", "Art")
        path = api.boards_folder() / "Knight- ref-1.pxref"
        assert path.is_file() and info["file"] == path.as_posix() and info["exists"] and info["stamped"]
        assert info["name"] == "Knight: ref/1" and info["bins"] == [art]
        assert session.scene_path == path and not session.unsaved
        assert read_board_id(path) == info["id"] == board_id_of(session.scene)
        _edit(session, "Box")  # later saves go to the same file and entry
        assert len(api.store.boards()) == 1
        assert session.run("library.undo") == "New board"
        assert api.store.boards() == [] and path.is_file(), "undo never deletes a board file"
    finally:
        session.shutdown()


def test_names_never_collide_or_break_on_windows():
    session, api = library_session()
    try:
        names = [session.run("library.new_board", n)["file"].rsplit("/", 1)[1] for n in (None, None, "con", "..", "a. ")]
        assert names == ["New Board.pxref", "New Board 2.pxref", "_con.pxref", "Board.pxref", "a.pxref"]
        assert len(api.store.unsorted()) == 5
    finally:
        session.shutdown()


def test_it_works_with_the_hooks_and_auto_add_off():
    session, api = library_session(headless_hooks=False, auto_add_on_save=False)
    try:
        info = session.run("library.new_board", "Quiet")
        assert [b["id"] for b in api.store.unsorted()] == [info["id"]]
    finally:
        session.shutdown()


def test_a_refused_new_board_leaves_the_open_board_alone():
    folder = tmp_dir() / "library"
    session, api = library_session(folder)
    other, _ = library_session(folder, excluded_folders=f'["{folder.as_posix()}"]')
    try:
        session.scene.create_node("annotation_rect", "Keep")
        smart = session.run("library.bin_new", "Heroes", smart_query="#hero")
        with raises(CommandError):
            session.run("library.new_board", "x", smart)
        with raises(CommandError):
            session.run("library.new_board", "x", "No such bin")
        with mock.patch.object(api.store, "read_only", True):
            with raises(CommandError):
                session.run("library.new_board", "x")
        with raises(CommandError):
            other.run("library.new_board", "x")
        assert session.scene.has("Keep") and not api.boards_folder().exists()
    finally:
        other.shutdown()
        session.shutdown()


def test_backups_copy_changed_boards_once_and_restore_brings_one_back():
    session, api = library_session()
    try:
        info = session.run("library.new_board", "Safe")
        path = api.boards_folder() / "Safe.pxref"
        _edit(session, "First")
        _age(path, 100)
        assert session.run("library.backup")["boards"] == {"copied": 1, "unchanged": 0, "failed": 0}
        assert session.run("library.backup")["boards"] == {"copied": 0, "unchanged": 1, "failed": 0}
        first = path.read_bytes()
        _edit(session, "Second")
        assert api.backup_boards(wait=True, min_age=3600)["copied"] == 0, "copied less than an hour ago"
        assert not list(api.backups_folder().rglob("*.pxref")), "a folder scan never takes a copy for a board"
        oldest = session.run("library.board_backups", info["id"])[-1]["name"]

        session.run("library.restore_board", info["id"], oldest)
        assert path.read_bytes() == first
        assert len(session.run("library.board_backups", info["id"])) == 2, "the replaced version was copied first"
        path.unlink()
        assert session.run("library.restore_board", info["id"])["exists"] and b"Second" in path.read_bytes()

        outside = session.save_file(tmp_dir() / "outside.pxref")
        with raises(CommandError):
            session.run("library.restore_board", str(outside))
    finally:
        session.shutdown()


def test_a_damaged_board_never_replaces_its_good_copies_and_old_copies_are_pruned():
    session, api = library_session()
    try:
        info = session.run("library.new_board", "Safe")
        path = api.boards_folder() / "Safe.pxref"
        good = path.read_bytes()
        for days in range(60, 0, -1):
            _age(path, days * 86400)
            bk.copy_board(path, info["id"], api.backups_folder())
        _age(path, 0)
        assert api.backup_boards(wait=True)["copied"] == 1
        copies = bk.list_board_copies(api.backups_folder(), info["id"])
        assert 7 <= len(copies) <= bk.COPY_LAST + bk.COPY_DAYS + bk.COPY_WEEKS
        assert copies[0].time.date() == datetime.now().date()
        path.write_bytes(b"")
        assert api.backup_boards(wait=True)["failed"] == 1
        assert session.run("library.restore_board", info["id"])["exists"] and path.read_bytes() == good
    finally:
        session.shutdown()


def test_boards_newer_than_a_restored_or_lost_database_are_added_back():
    folder = tmp_dir() / "library"
    session, api = library_session(folder)
    try:
        gone = session.run("library.new_board", "Gone")["id"]
        session.run("library.remove", gone)
        before = session.run("library.backup")["name"]
        later = session.run("library.new_board", "Later")["id"]
        session.run("library.restore", before)
        assert [b["id"] for b in api.store.boards()] == [later], "the removed board stays removed"
    finally:
        session.shutdown()
    for path in folder.glob("library.sqlite*"):
        path.unlink()
    for path in api.backups_folder().glob("library-*"):
        path.unlink()
    session, api = library_session(folder)
    try:
        assert {b["id"] for b in api.store.boards()} == {gone, later}, "nothing else knows them any more"
    finally:
        session.shutdown()


def test_the_panel_makes_a_board_in_the_selected_bin_and_shows_it():
    with app_with_library() as (h, api, lib):
        art = api.store.new_bin("Art")
        panel = library_panel(h, lib)
        panel.reload()
        panel._select_keys([("bin", art)])
        panel.new_button.click()
        settle()
        (board,) = api.store.boards()
        assert api.store.bins_of(board["id"]) == [art] and panel.selected_board_ids() == [board["id"]]
        assert api.is_own(h.session.scene_path) and not h.session.unsaved
        # Resolved, as the list is: Windows may give the temp folder by its short name (RUNNER~1).
        assert str(Path(h.session.scene_path).resolve()) in h.service("files").recent_files()

        _action(panel.build_menu([]), "New Board").trigger()
        settle()
        assert len(api.store.boards()) == 2 and len(api.store.unsorted()) == 1

        api.backup_boards(wait=True)
        path = api.resolve(board["path"])
        path.unlink()
        api.store.touch(board["id"], missing=1)
        panel.reload()
        panel.reveal(board["id"])
        _action(panel.build_menu(panel.selected_nodes()), "Restore from Backup").trigger()
        assert path.is_file() and not api.store.get_board(board["id"])["missing"]


def test_unsaved_changes_are_asked_about_once_and_cancel_makes_nothing():
    with app_with_library() as (h, api, lib):
        h.run("create_node", "annotation_rect", "Mine")
        assert h.session.unsaved
        with mock.patch.object(QMessageBox, "question", return_value=QMessageBox.Cancel) as ask:
            assert lib.new_board() is None
        assert ask.call_count == 1 and h.session.scene.has("Mine") and api.store.boards() == []
        assert not list(api.boards_folder().glob("*.pxref"))
        with mock.patch.object(QMessageBox, "question", return_value=QMessageBox.Discard) as ask:
            assert lib.new_board() is not None
        assert ask.call_count == 1 and not h.session.scene.has("Mine") and len(api.store.boards()) == 1

