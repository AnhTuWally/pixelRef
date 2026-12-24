"""Board library safety UI: the Backups window, the recovery dialog at startup, Recently Removed,
Rebuild from Folders, the duplicate-ID prompt and the File ▸ Library menu.

Every test uses a library in a temporary folder; the user's real library is never touched. Questions
(confirmations, file pickers) are answered by replacing the window's ask methods.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import uuid
from datetime import datetime
from pathlib import Path
from unittest import mock


from harness import APP, SETTINGS, make, tmp_dir

from pixelref.core.scene_file import board_id_of, read_board_id


def settle() -> None:
    for _ in range(3):
        APP.processEvents()


@contextlib.contextmanager
def app_with_library(folder: Path | None = None):
    """The app with a library in ``folder`` (a new temporary one by default; temp boards allowed)."""
    folder = folder or tmp_dir() / "library"
    old = os.environ.get("PIXELREF_LIBRARY_DIR")
    os.environ["PIXELREF_LIBRARY_DIR"] = str(folder)
    SETTINGS.setValue("plugins/library/exclude_temp", False)
    h = make()
    try:
        settle()
        yield h, h.service("library"), h.service("library_safety")
    finally:
        h.close()
        SETTINGS.remove("plugins/library")
        if old is None:
            os.environ.pop("PIXELREF_LIBRARY_DIR", None)
        else:
            os.environ["PIXELREF_LIBRARY_DIR"] = old


def board_file(folder: Path, name: str, board_id: str | None = None) -> Path:
    path = folder / f"{name}.pxref"
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {"board": {"id": board_id}} if board_id else {}
    data["nodes"] = [{"name": "Box", "type": "annotation_rect", "attrs": {"translate": [0, 0]}}]
    path.write_text(json.dumps(data))
    return path


def filled_library(folder: Path, boards: int = 3) -> list[str]:
    """A closed library in ``folder`` with boards, a bin, a tag and one backup (of 2026-12-14 09:00)."""
    from pixelref.builtins.library import backup as bk
    from pixelref.builtins.library.store import LibraryStore

    folder.mkdir(parents=True, exist_ok=True)
    store = LibraryStore(folder / "library.sqlite")
    ids = [store.add_board(f"/boards/b{i}.pxref", str(uuid.uuid4()), stamped=True) for i in range(boards)]
    art = store.new_bin("Art")
    store.place(ids[0], art)
    store.set_tags(ids[0], ["hero"])
    bk.backup(store, folder / "backups", now=datetime(2026, 12, 14, 9, 0))
    store.close()
    return ids


# ---- Backups window --------------------------------------------------------------------------------------


def test_backups_window_lists_backups_and_backs_up_now():
    with app_with_library() as (h, api, safety):
        store = api.store
        for i in range(2):
            store.add_board(f"/x/b{i}.pxref")
        store.new_bin("Art")
        window = safety.show_backups()
        assert window.isVisible() and window.rows() == []
        assert window.back_up_now() is not None
        rows = window.rows()
        assert len(rows) == 1 and rows[0][1:] == ("2", "1", "✓"), rows
        assert "Backed up as library-" in window.result.text()
        store.add_board("/x/b2.pxref")
        window.back_up_now()
        assert [r[1] for r in window.rows()] == ["3", "2"], "newest first (also within one second)"
        assert window.buttons["restore"].isEnabled()
        with mock.patch("pixelref.builtins.library.backup_ui.QDesktopServices.openUrl", return_value=True) as opened:
            assert window.open_folder()
        assert Path(opened.call_args[0][0].toLocalFile()) == api.backups_folder()


def test_restore_asks_backs_up_the_current_library_first_and_restores():
    with app_with_library() as (h, api, safety):
        store = api.store
        first = store.add_board("/x/first.pxref")
        window = safety.show_backups()
        window.back_up_now()
        store.add_board("/x/second.pxref")
        window.refresh()
        window.list.setCurrentItem(window.list.topLevelItem(0))
        with mock.patch.object(window, "confirm", return_value=False) as asked:
            assert window.restore() is None
        assert asked.called and len(store.boards()) == 2, "cancelled: nothing changes"
        with mock.patch.object(window, "confirm", return_value=True) as asked:
            result = window.restore()
        assert "backup of the current library is taken first" in asked.call_args[0][1]
        assert [b["id"] for b in store.boards()] == [first]
        before = result["backup"]
        assert before in [Path(b["path"]).name for b in api.backups()], "the library before is a backup now"
        assert len(window.rows()) == 2 and before in window.result.text()


def test_export_then_import_json_replace_and_merge():
    with app_with_library() as (h, api, safety):
        store = api.store
        kept = store.add_board("/x/kept.pxref")
        window = safety.show_backups()
        export = tmp_dir() / "export.json"
        with mock.patch.object(window, "pick_export_path", return_value=str(export)):
            assert window.export_json() == export.as_posix()
        assert export.is_file()
        extra = store.add_board("/x/extra.pxref")
        with mock.patch.object(window, "pick_import_path", return_value=str(export)), \
                mock.patch.object(window, "ask_import_mode", return_value=None):
            assert window.import_json() is None and len(store.boards()) == 2, "cancelled"
        with mock.patch.object(window, "pick_import_path", return_value=str(export)), \
                mock.patch.object(window, "ask_import_mode", return_value="merge"):
            window.import_json()
        assert {b["id"] for b in store.boards()} == {kept, extra}, "merge removes nothing"
        assert "Merged" in window.result.text()
        with mock.patch.object(window, "pick_import_path", return_value=str(export)), \
                mock.patch.object(window, "ask_import_mode", return_value="replace"):
            result = window.import_json()
        assert [b["id"] for b in store.boards()] == [kept], "replace: exactly the export"
        assert result["backup"] and window.rows(), "backed up first"


def test_check_library_shows_the_result():
    with app_with_library() as (h, api, safety):
        assert safety.recovery is None, "a brand-new library: no dialog"
        window = safety.show_backups()
        assert window.check()["ok"] and "passed" in window.result.text()
        with mock.patch.object(api.store, "quick_check", return_value=["row 3 missing from index"]):
            assert not window.check()["ok"]
        assert "row 3 missing" in window.result.text()


def test_rebuild_from_folders_runs_and_reports():
    with app_with_library() as (h, api, safety):
        store = api.store
        root = tmp_dir() / "boards"
        hero_id = str(uuid.uuid4())
        board_file(root, "hero", hero_id)
        board_file(root / "sub", "plain")
        art = store.new_bin("Art")
        hero = store.add_board((root / "hero.pxref").as_posix(), hero_id, stamped=True)
        store.place(hero, art)
        export = tmp_dir() / "organisation.json"
        api.export(str(export))
        for board in store.boards():  # the library loses its boards and bins
            store.remove_board(board["id"])
        store.delete_bin(art)
        window = safety.show_backups()
        safety.ask_rebuild = lambda: ([str(root)], str(export))
        result = safety.rebuild_from_folders()
        assert result["found"] == 2 and result["added"] == 2
        assert {b["path"].rsplit("/", 1)[-1] for b in store.boards()} == {"hero.pxref", "plain.pxref"}
        assert [b["name"] for b in store.bins()] == ["Art"] and store.bins_of(hero_id), "organisation is back"
        assert "found 2 boards" in window.result.text() and result["backup"] in window.result.text()
        safety.ask_rebuild = lambda: None
        assert safety.rebuild_from_folders() is None


def test_rebuild_dialog_starts_with_the_newest_backups_json_export():
    from pixelref.builtins.library.backup_ui import RebuildDialog

    with app_with_library() as (h, api, safety):
        api.store.add_board("/x/a.pxref")
        newest = api.backup()
        seen = {}

        def fake_exec(dialog):
            seen["json"] = dialog.json.text()
            dialog.add_folder("/some/folder")
            dialog.add_folder("/some/folder")
            seen["folders"] = dialog.folder_list()
            return 1

        with mock.patch.object(RebuildDialog, "exec", fake_exec):
            answer = safety._ask_rebuild()
        assert Path(seen["json"]) == Path(newest["path"]).with_suffix(".json")
        assert answer == (["/some/folder"], seen["json"]) and seen["folders"] == ["/some/folder"]


# ---- Recovery at startup ----------------------------------------------------------------------------------


def test_a_damaged_library_shows_the_recovery_dialog_with_a_way_to_the_backups():
    folder = tmp_dir() / "library"
    filled_library(folder, boards=4)
    db = folder / "library.sqlite"
    with open(db, "r+b") as handle:  # the header is gone: the backup wins
        handle.write(b"garbage!" * 16)
    with app_with_library(folder) as (h, api, safety):
        dialog = safety.recovery
        assert dialog is not None and dialog.isVisible()
        text = dialog.label.text()
        assert "damaged" in text and "backup of 2026-12-14 09:00" in text and "library.damaged-" in text
        assert len(api.store.boards()) == 4
        dialog.open_backups()
        assert not dialog.isVisible() and safety.backups_window.isVisible()


def test_a_missing_library_file_with_backups_offers_to_restore_the_newest():
    folder = tmp_dir() / "library"
    ids = filled_library(folder, boards=3)
    for suffix in ("", "-wal", "-shm"):
        Path(str(folder / "library.sqlite") + suffix).unlink(missing_ok=True)
    with app_with_library(folder) as (h, api, safety):
        dialog = safety.recovery
        assert dialog is not None and dialog.isVisible() and dialog.backup is not None
        assert "wasn't found" in dialog.label.text() and "3 boards, 1 bin" in dialog.label.text()
        assert api.store.boards() == []
        dialog.restore()
        assert sorted(b["id"] for b in api.store.boards()) == sorted(ids)


def test_a_healthy_or_brand_new_library_shows_no_dialog():
    folder = tmp_dir() / "library"
    filled_library(folder)
    with app_with_library(folder) as (h, api, safety):
        assert safety.recovery is None and len(api.store.boards()) == 3


# ---- Recently Removed ------------------------------------------------------------------------------------


def test_recently_removed_lists_and_restores():
    with app_with_library() as (h, api, safety):
        store = api.store
        board = store.add_board("/x/knight.pxref")
        art = store.new_bin("Art")
        store.place(board, art)
        store.remove_board(board)
        store.delete_bin(art)
        window = safety.show_trash()
        rows = window.rows()
        assert [r[:2] for r in rows] == [("Bin", "Art"), ("Board", "knight")], rows
        assert "1 bin" in rows[0][3] and "1 board" in rows[1][3]
        assert not window.restore_button.isEnabled()
        window.list.topLevelItem(1).setSelected(True)
        assert window.restore_button.isEnabled()
        assert window.restore() == [board]
        assert store.get_board(board) is not None and window.rows() == [rows[0]]
        store.remove_board(board)
        settle()
        assert len(window.rows()) == 2, "the window follows library changes"


# ---- Two files with the same id ---------------------------------------------------------------------------


def test_the_duplicate_prompt_gives_the_open_copy_its_own_id_on_its_next_save():
    with app_with_library() as (h, api, safety):
        session = h.session
        folder = tmp_dir()
        session.scene.create_node("annotation_rect", "Box", attrs={"translate": [0, 0]})
        original = session.save_file(folder / "original.pxref")
        board_id = board_id_of(session.scene)
        assert api.store.get_board(board_id) is not None
        copy = folder / "copy.pxref"
        shutil.copyfile(original, copy)
        with mock.patch.object(h.app, "notice", wraps=h.app.notice) as notice:
            session.open_file(copy)
            settle()
        text, actions = notice.call_args[0][:2]
        assert "copy.pxref" in text and "same ID" in text and "original.pxref" in text
        assert [label for label, _ in actions] == ["Give It a New ID", "Ignore"]
        assert h.view.notice_text() == text
        assert not session.unsaved
        actions[0][1]()  # Give It a New ID
        new_id = board_id_of(session.scene)
        assert new_id and new_id != board_id and session.unsaved, "a new id, to be saved"
        assert read_board_id(copy) == board_id, "the file is unchanged until it is saved"
        entry = api.store.get_board(board_id)
        assert entry["path"] == original.as_posix(), "the library entry stays on the original"
        session.save_file()
        assert read_board_id(copy) == new_id
        added = api.store.get_board(new_id)
        assert added is not None and added["path"] == copy.as_posix(), "the copy is a library board of its own"
        assert api.store.get_board(board_id)["path"] == original.as_posix()


def test_give_new_id_needs_the_copy_to_be_open_and_adds_it_even_without_auto_add():
    with app_with_library() as (h, api, safety):
        session = h.session
        folder = tmp_dir()
        original = session.save_file(folder / "a.pxref")
        assert safety.separate_copy({"other": (folder / "elsewhere.pxref").as_posix()}) is None
        SETTINGS.setValue("plugins/library/auto_add_on_save", False)
        copy = folder / "b.pxref"
        shutil.copyfile(original, copy)
        session.open_file(copy)
        new_id = safety.separate_copy({"other": copy.as_posix()})
        session.save_file()
        assert api.store.get_board(new_id)["path"] == copy.as_posix()


# ---- Menu and actions ------------------------------------------------------------------------------------


def test_the_file_library_menu_and_command_palette_actions():
    with app_with_library() as (h, api, safety):
        for key in ("library.show_panel", "library.backups", "library.recently_removed", "library.rebuild_index",
                    "library.locate_missing", "library.rebuild_folders"):
            assert key in h.app.actions, key
        menu = h.app.menus.build("canvas")
        file_menu = next(a.menu() for a in menu.actions() if a.menu() and a.text().replace("&", "") == "File")
        library = next(a.menu() for a in file_menu.actions() if a.menu() and a.text() == "Library")
        texts = [a.text() for a in library.actions() if not a.isSeparator()]
        assert texts[0] == "Board Library" and "Library Backups…" in texts and "Recently Removed (Library)…" in texts
        assert texts[-3:] == ["Rebuild Library Search Index", "Locate Missing Library Boards…",
                              "Rebuild Library from Folders…"]
        assert sum(a.isSeparator() for a in library.actions()) == 2
        h.app.trigger("library.backups")
        assert safety.backups_window.isVisible()
        h.app.trigger("library.recently_removed")
        assert safety.trash_window.isVisible()
        with mock.patch.object(h.service("library_ui"), "reindex") as reindex:
            h.app.trigger("library.rebuild_index")
        assert reindex.called
