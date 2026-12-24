"""Board library plugin: the ``library`` service, its hooks on open/save and the library.* commands.

Every test uses a library in a temporary folder (the ``location`` setting); the user's real library is
never touched.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path
from unittest import mock

from harness import raises, tmp_dir

from pixelref.core.errors import CommandError
from pixelref.core.scene_file import BOARD_KEY, board_id_of, read_board_id
from pixelref.core.settings import MemorySettings


def library_session(folder: Path | None = None, **settings):
    """A headless session whose library lives in ``folder`` (a new temporary one by default), with
    the hooks on (headless sessions leave them off) and the temp folder not excluded."""
    from pixelref.core.session import Session

    folder = folder or tmp_dir() / "library"
    values = {"location": str(folder), "headless_hooks": True, "exclude_temp": False, **settings}
    store = MemorySettings()
    for key, value in values.items():
        store.setValue(f"plugins/library/{key}", value)
    session = Session(settings=store, make_current=False).start()
    return session, session.services.get("library")


def _board(session, name: str = "Box") -> None:
    session.scene.create_node("annotation_rect", name, attrs={"translate": [10, 20]})


def _unstamped(path: Path) -> Path:
    """Strip the board id from a saved file (a board saved before ids existed)."""
    payload = json.loads(path.read_text(encoding="utf-8"))
    del payload[BOARD_KEY]
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return path


def _events(session, kind: str) -> list:
    seen: list = []
    session.events.on(kind, lambda e: seen.append(e.payload))
    return seen


def test_the_plugin_is_active_and_its_library_is_where_the_settings_say():
    folder = tmp_dir() / "lib"
    session, api = library_session(folder)
    try:
        assert session.plugins.get("library").active
        assert api.database() == folder / "library.sqlite"
        assert not api.is_open, "the library opens lazily"
        status = session.run("library.status")
        assert status["database"] == (folder / "library.sqlite").as_posix() and not status["read_only"]
        assert api.backups_folder() == folder / "backups"
    finally:
        session.shutdown()


def test_a_headless_session_leaves_the_library_alone_unless_asked():
    session, api = library_session(headless_hooks=False)
    try:
        _board(session)
        session.save_file(tmp_dir() / "quiet.pxref")
        assert not api.is_open, "no hooks headless: a batch save never opens the user's library"
    finally:
        session.shutdown()


def test_saving_adds_the_board_to_unsorted():
    session, api = library_session()
    try:
        changed = _events(session, "library.changed")
        _board(session)
        path = session.save_file(tmp_dir() / "first.pxref")
        board_id = board_id_of(session.scene)
        info = session.run("library.info", board_id)
        assert info["stamped"] and info["exists"] and info["bins"] == []
        assert info["path"] == path.as_posix() and info["name"] == "first"
        assert [b["id"] for b in api.store.unsorted()] == [board_id]
        assert changed, "library.changed is emitted"
    finally:
        session.shutdown()


def test_opening_does_not_add_by_default_but_can():
    folder = tmp_dir()
    session, api = library_session(auto_add_on_save=False)
    try:
        _board(session)
        path = session.save_file(folder / "opened.pxref")
        assert api.store.boards() == [], "auto-add on save switched off"
        session.open_file(path)
        assert api.store.boards() == [], "auto-add on open is off by default"
        session.settings.setValue("plugins/library/auto_add_on_open", True)
        session.open_file(path)
        assert [b["id"] for b in api.store.boards()] == [read_board_id(path)]
    finally:
        session.shutdown()


def test_boards_in_the_recovery_and_excluded_folders_are_never_added_or_healed_from():
    session, api = library_session()
    try:
        recovery = Path(api.excluded_folders()[0])
        assert recovery.name == "recovery"
        recovery.mkdir(parents=True, exist_ok=True)
        _board(session)
        session.save_file(recovery / "autosaved.pxref")
        assert api.store.boards() == []
        # A board in the library, then a copy of it opened from the recovery folder: never healed.
        kept = session.save_file(tmp_dir() / "kept.pxref")
        board_id = board_id_of(session.scene)
        shutil.copyfile(kept, recovery / "kept.pxref")
        kept.unlink()
        session.open_file(recovery / "kept.pxref")
        assert api.store.get_board(board_id)["path"] == kept.as_posix()
        extra = tmp_dir()
        session.settings.set_json("plugins/library/excluded_folders", [str(extra)])
        session.new_document()
        _board(session)
        session.save_file(extra / "scratch.pxref")
        assert len(api.store.boards()) == 1
        with raises(CommandError):
            session.run("library.add", (extra / "scratch.pxref").as_posix())
    finally:
        session.shutdown()


def test_a_moved_board_heals_when_it_is_opened_from_its_new_place():
    session, api = library_session()
    try:
        _board(session)
        old = session.save_file(tmp_dir() / "moving.pxref")
        board_id = board_id_of(session.scene)
        bin_id = session.run("library.bin_new", "Keep")
        session.run("library.place", board_id, bin_id)
        new = tmp_dir() / "renamed.pxref"
        shutil.move(old, new)
        session.new_document()
        session.open_file(new)
        entry = api.store.get_board(board_id)
        assert entry["path"] == new.as_posix() and not entry["missing"]
        assert api.store.bins_of(board_id) == [bin_id], "still filed"
        assert len(api.store.boards()) == 1
    finally:
        session.shutdown()


def test_a_copy_with_the_same_id_is_a_duplicate_and_the_entry_stays():
    session, api = library_session()
    try:
        duplicates = _events(session, "library.duplicate")
        _board(session)
        original = session.save_file(tmp_dir() / "original.pxref")
        board_id = board_id_of(session.scene)
        copy = tmp_dir() / "copy.pxref"
        shutil.copyfile(original, copy)  # a copy made in the file manager
        session.open_file(copy)
        assert api.store.get_board(board_id)["path"] == original.as_posix(), "never moved onto the copy"
        assert len(api.store.boards()) == 1
        assert duplicates and duplicates[-1]["board_id"] == board_id
        assert duplicates[-1]["path"] == original.as_posix() and duplicates[-1]["other"] == copy.as_posix()
        assert api.duplicates[-1]["other"] == copy.as_posix()
        session.save_file(copy)  # saving it keeps its id: still a duplicate
        assert api.store.get_board(board_id)["path"] == original.as_posix() and len(duplicates) == 2
    finally:
        session.shutdown()


def test_the_same_file_through_a_symlink_is_not_a_duplicate():
    session, api = library_session()
    try:
        duplicates = _events(session, "library.duplicate")
        _board(session)
        folder = tmp_dir()
        (folder / "real").mkdir()
        original = session.save_file(folder / "real" / "board.pxref")
        board_id = board_id_of(session.scene)
        link = folder / "link"
        try:
            link.symlink_to(folder / "real", target_is_directory=True)
        except (OSError, NotImplementedError):
            if sys.platform != "win32":
                raise
            import _winapi  # without the right to make symlinks: a junction is the same to the library

            _winapi.CreateJunction(str(folder / "real"), str(link))
        session.new_document()
        session.open_file(link / "board.pxref")
        assert not duplicates and not api.duplicates
        assert len(api.store.boards()) == 1 and api.store.get_board(board_id)["missing"] == 0
        assert original.is_file()
    finally:
        session.shutdown()


def test_an_unstamped_board_gets_the_library_id_only_when_it_is_saved():
    session, api = library_session(auto_add_on_save=False)  # known entries still heal on save
    try:
        _board(session)
        path = session.save_file(tmp_dir() / "old.pxref")
        session.new_document()
        _unstamped(path)
        before = path.read_bytes()
        info = session.run("library.add", path.as_posix())
        board_id = info["id"]
        assert not info["stamped"] and read_board_id(path) is None
        assert path.read_bytes() == before, "adding never writes the board file"
        bin_id = session.run("library.bin_new", "Old boards")
        session.run("library.place", board_id[:8], bin_id)
        session.open_file(path)
        assert board_id_of(session.scene) == board_id, "opening gives the open board the library's id"
        assert not session.unsaved, "and doesn't mark it changed"
        assert path.read_bytes() == before, "opening never writes the file"
        session.save_file(path)
        assert read_board_id(path) == board_id
        entry = api.store.get_board(board_id)
        assert entry["stamped"] == 1 and api.store.bins_of(board_id) == [bin_id]
        assert len(api.store.boards()) == 1
    finally:
        session.shutdown()


def test_an_unstamped_entry_whose_file_got_an_id_elsewhere_takes_that_id():
    folder = tmp_dir() / "lib"
    session, api = library_session(folder, auto_add_on_save=False)
    other, _other_api = library_session(folder, headless_hooks=False)  # the library isn't watching
    try:
        _board(session)
        path = session.save_file(tmp_dir() / "elsewhere.pxref")
        session.new_document()
        _unstamped(path)
        board_id = session.run("library.add", path.as_posix())["id"]
        session.run("library.tag", board_id, "keep, #me")
        other.open_file(path)
        other.save_file(path)  # stamped with a new id by the core
        file_id = read_board_id(path)
        assert file_id and file_id != board_id
        session.open_file(path)
        assert api.store.get_board(board_id) is None
        entry = api.store.get_board(file_id)
        assert entry["stamped"] == 1 and api.store.tags_of(file_id) == ["keep", "me"]
    finally:
        other.shutdown()
        session.shutdown()


def test_a_file_replaced_by_another_board_is_added_and_found_by_its_own_id():
    folder = tmp_dir() / "lib"
    session, api = library_session(folder)
    other, _other_api = library_session(folder, headless_hooks=False)  # the library isn't watching
    try:
        _board(session)
        path = session.save_file(tmp_dir() / "replaced.pxref")
        old_id = board_id_of(session.scene)
        session.new_document()
        _board(other, "Other")
        other.save_file(tmp_dir() / "other.pxref")
        shutil.copyfile(other.scene_path, path)  # another board now lives in that file
        new_id = read_board_id(path)
        assert new_id and new_id != old_id and api.store.get_board(new_id) is None
        assert session.run("library.add", path.as_posix())["id"] == new_id
        assert api.store.get_board(old_id)["missing"] == 1
        assert session.run("library.info", path.as_posix())["id"] == new_id
        assert api.board_id(path.as_posix()) == new_id
        assert session.run("library.add", path.as_posix())["id"] == new_id  # once only
        assert len(api.store.boards()) == 2
    finally:
        other.shutdown()
        session.shutdown()


def test_dismiss_keeps_a_board_from_coming_back_on_save():
    session, api = library_session()
    try:
        _board(session)
        path = session.save_file(tmp_dir() / "noise.pxref")
        board_id = board_id_of(session.scene)
        session.run("library.dismiss", board_id[:6])
        session.save_file(path)
        assert api.store.get_board(board_id) is None and api.store.is_ignored(board_id)
        session.run("library.add", path.as_posix())  # adding it on purpose brings it back
        assert api.store.get_board(board_id) is not None
    finally:
        session.shutdown()


def test_locate_finds_moved_boards_by_id_and_old_boards_by_unique_name():
    session, api = library_session(auto_add_on_save=False)
    try:
        home, elsewhere = tmp_dir(), tmp_dir()
        _board(session)
        stamped = session.save_file(home / "stamped.pxref")
        stamped_id = session.run("library.add", stamped.as_posix())["id"]
        assert stamped_id == board_id_of(session.scene)
        session.new_document()
        _board(session, "Other")
        legacy = _unstamped(session.save_file(home / "legacy.pxref"))
        session.new_document()
        legacy_id = session.run("library.add", legacy.as_posix())["id"]
        session.new_document()
        _board(session, "Third")
        gone = session.save_file(home / "gone.pxref")
        gone_id = session.run("library.add", gone.as_posix())["id"]
        session.new_document()
        (elsewhere / "deep").mkdir()
        shutil.move(stamped, elsewhere / "deep" / "renamed.pxref")
        shutil.move(legacy, elsewhere / "legacy.pxref")
        gone.unlink()
        result = session.run("library.locate", elsewhere.as_posix())
        found = {item["board"]: item["path"] for item in result["found"]}
        assert found == {stamped_id: (elsewhere / "deep" / "renamed.pxref").as_posix(),
                         legacy_id: (elsewhere / "legacy.pxref").as_posix()}
        assert [item["board"] for item in result["not_found"]] == [gone_id]
        assert api.store.get_board(gone_id)["missing"] == 1
        assert api.store.get_board(stamped_id)["path"] == (elsewhere / "deep" / "renamed.pxref").as_posix()
        # Two files of that name: ambiguous, nothing relinked.
        (elsewhere / "legacy.pxref").rename(elsewhere / "x.pxref")
        api.store.touch(legacy_id, path=(home / "legacy.pxref").as_posix())
        (elsewhere / "a").mkdir()
        (elsewhere / "b").mkdir()
        shutil.copyfile(elsewhere / "x.pxref", elsewhere / "a" / "legacy.pxref")
        shutil.move(elsewhere / "x.pxref", elsewhere / "b" / "legacy.pxref")
        result = session.run("library.locate", elsewhere.as_posix(), boards=[legacy_id])
        assert [item["board"] for item in result["ambiguous"]] == [legacy_id]
    finally:
        session.shutdown()


def test_commands_accept_prefixes_names_and_paths():
    session, api = library_session()
    try:
        _board(session)
        path = session.save_file(tmp_dir() / "prefixed.pxref")
        board_id = board_id_of(session.scene)
        bin_id = session.run("library.bin_new", "Characters")
        sub = session.run("library.bin_new", "Heroes", parent="characters")
        assert api.store.get_bin(sub)["parent"] == bin_id
        assert session.run("library.place", board_id[:5], bin_id[:6]) is True
        assert session.run("library.place", board_id.upper().replace("-", ""), "Heroes") is True, "a clone"
        assert sorted(session.run("library.info", path.as_posix())["bins"]) == sorted([bin_id, sub])
        session.run("library.move", board_id[:8], "Heroes", "Characters")
        assert api.store.bins_of(board_id) == [bin_id]
        assert session.run("library.tag", "Characters", ["cast", "#Cast", "main"]) == ["cast", "main"]
        smart = session.run("library.bin_new", "Hero search", smart_query="#hero")
        assert api.store.get_bin(smart)["kind"] == "smart"
        session.run("library.bin_set", "Hero search", color="#ff0000", note="saved search")
        assert api.store.get_bin(smart)["color"] == "#ff0000"
        session.run("library.bin_move", sub, None)
        assert api.store.get_bin(sub)["parent"] is None
        with raises(CommandError):
            session.run("library.info", "zz")  # not an id
        with raises(CommandError):
            session.run("library.place", board_id, "No such bin")
        trash_id = session.run("library.bin_delete", "Characters")
        assert api.store.bins_of(board_id) == []
        assert session.run("library.trash")[0]["id"] == trash_id
        session.run("library.untrash", trash_id)
        assert api.store.bins_of(board_id) == [bin_id]
        assert session.run("library.undo") == "Restore bin"
        assert api.store.bins_of(board_id) == []
        session.run("library.unplace", board_id, sub)  # not there: nothing happens
        assert session.run("library.remove", board_id[:7]) > 0
        assert api.store.get_board(board_id) is None
    finally:
        session.shutdown()


def test_relink_open_and_import_into():
    session, api = library_session()
    try:
        _board(session, "Source")
        path = session.save_file(tmp_dir() / "source.pxref")
        board_id = board_id_of(session.scene)
        moved = tmp_dir() / "moved.pxref"
        shutil.move(path, moved)
        assert not session.run("library.info", board_id)["exists"]
        session.run("library.relink", board_id, moved.as_posix())
        assert session.run("library.info", board_id)["exists"]
        session.new_document()
        _board(session, "Unrelated")
        other = session.save_file(tmp_dir() / "unrelated.pxref")
        with raises(CommandError):
            session.run("library.relink", board_id, other.as_posix())  # that file is another board
        target_id = board_id_of(session.scene)
        roots = session.run("library.import_into", board_id[:6])
        assert roots and board_id_of(session.scene) == target_id, "importing keeps the open board's id"
        session.undo.undo()
        assert not set(roots) & set(session.scene.nodes), "importing is one undo step"
        assert session.run("library.open", board_id) == moved.as_posix()
        assert session.scene_path == moved and board_id_of(session.scene) == board_id
    finally:
        session.shutdown()


def test_paths_are_stored_with_path_roots():
    session, api = library_session()
    try:
        root = tmp_dir()
        session.links.set_root("PROJECT", root)
        (root / "shots").mkdir()
        _board(session)
        path = session.save_file(root / "shots" / "rooted.pxref")
        entry = api.store.get_board(board_id_of(session.scene))
        assert entry["path"] == "${PROJECT}/shots/rooted.pxref"
        assert api.resolve(entry["path"]) == path
        assert session.run("library.info", entry["id"])["exists"]
    finally:
        session.shutdown()


def test_backup_restore_takes_a_backup_first_and_import_export():
    session, api = library_session()
    try:
        _board(session)
        session.save_file(tmp_dir() / "kept.pxref")
        board_id = board_id_of(session.scene)
        first = session.run("library.backup")
        session.run("library.bin_new", "Added later")
        listed = session.run("library.backups")
        assert listed[0]["name"] == first["name"] and listed[0]["ok"] and listed[0]["counts"]["boards"] == 1
        result = session.run("library.restore", first["name"])
        assert api.store.bins() == [], "back to the backup"
        assert result["backup"] != first["name"]
        names = [b["name"] for b in session.run("library.backups")]
        assert result["backup"] in names, "the library as it was is kept in a backup taken first"
        session.run("library.restore", result["backup"])
        assert [b["name"] for b in api.store.bins()] == ["Added later"]
        assert session.run("library.check")["ok"]
        exported = session.run("library.export", (tmp_dir() / "lib.json").as_posix())
        session.run("library.bin_new", "Gone after import")
        imported = session.run("library.import_json", exported)
        assert imported["backup"] and [b["name"] for b in api.store.bins()] == ["Added later"]
        assert api.store.get_board(board_id) is not None
        with raises(CommandError):
            session.run("library.restore", "library-19990101-000000.sqlite")
    finally:
        session.shutdown()


def test_rebuild_from_folders_recreates_entries():
    session, api = library_session()
    try:
        folder = tmp_dir()
        _board(session)
        session.save_file(folder / "one.pxref")
        one = board_id_of(session.scene)
        session.run("library.remove", one)
        report = session.run("library.rebuild", [folder.as_posix()])
        assert report["added"] == 1 and report["backup"]
        assert api.store.get_board(one)["stamped"] == 1
    finally:
        session.shutdown()


def test_sessions_of_one_process_share_the_library_and_selection_events():
    folder = tmp_dir() / "lib"
    a, api_a = library_session(folder)
    b, api_b = library_session(folder)
    try:
        _board(a)
        a.save_file(tmp_dir() / "shared.pxref")
        assert not api_b.read_only and len(api_b.store.boards()) == 1
        changed = _events(b, "library.changed")
        api_a.store.new_bin("From A")
        assert changed, "every session hears the shared store's changes"
        selected = _events(a, "library.selection")
        assert api_a.select(["ABC", "def", "abc"]) == ["abc", "def"]
        assert selected == [{"ids": ["abc", "def"]}]
        api_a.select(["abc", "def"])
        assert len(selected) == 1, "the same selection again is not an event"
    finally:
        a.shutdown()
        b.shutdown()
    assert not api_a.is_open and not api_b.is_open


def test_daily_backup_only_when_changed_and_a_day_old():
    from datetime import datetime, timedelta

    session, api = library_session()
    try:
        _board(session)
        session.save_file(tmp_dir() / "daily.pxref")
        now = datetime.now()
        assert api.daily_backup(now) is not None, "changed and never backed up"
        assert api.daily_backup(now) is None, "nothing changed since"
        api.store.new_bin("Change")
        assert api.daily_backup(now + timedelta(hours=1)) is None, "the last backup is under a day old"
        assert api.daily_backup(now + timedelta(days=1, minutes=1)) is not None
    finally:
        session.shutdown()


def test_without_a_location_commands_say_so():
    from pixelref.core.session import Session

    session = Session(settings=MemorySettings(), make_current=False).start()
    try:
        api = session.services.get("library")
        api.set_data_dir(None)
        with mock.patch.dict(os.environ, {}), \
                mock.patch("pixelref.builtins.library.default_data_dir", return_value=None):
            os.environ.pop("PIXELREF_LIBRARY_DIR", None)
            assert api.folder() is None
            with raises(CommandError):
                session.run("library.status")
    finally:
        session.shutdown()
