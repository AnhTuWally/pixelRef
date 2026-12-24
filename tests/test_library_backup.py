"""Board library safety: backups and retention, JSON round trip, recovery, migrations, rebuild."""

from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import datetime, timedelta
from pathlib import Path

from harness import tmp_dir


def raises(exc_type, fn, *args, **kwargs):
    try:
        fn(*args, **kwargs)
    except exc_type as exc:
        return exc
    raise AssertionError(f"{fn.__name__} did not raise {exc_type.__name__}")


def filled(path: Path, boards: int = 3):
    """A library with bins, a clone, tags, a dismissed board, trash and map data."""
    from pixelref.builtins.library.store import LibraryStore

    lib = LibraryStore(path)
    ids = [lib.add_board(f"/boards/b{i}.pxref", str(uuid.uuid4()), stamped=True) for i in range(boards)]
    top = lib.new_bin("Characters", color="#ff0000", icon="star", note="main cast")
    sub = lib.new_bin("Heroes", parent=top)
    lib.new_bin("Hero search", kind="smart", query="#hero")
    lib.place(ids[0], top)
    lib.place(ids[0], sub)  # a clone
    lib.place(ids[1], sub)
    lib.set_tags(ids[0], ["hero", "dragon"])
    lib.set_tags(top, ["cast"])
    lib.update_board(ids[1], note="the villain")
    lib.set_map_pos(top, 1.5, -2.25)
    lib.set_folded(sub)
    lib.dismiss(lib.add_board("/boards/junk.pxref"))
    return lib, ids, top, sub


def test_backup_passes_its_check_and_writes_a_json_export():
    from pixelref.builtins.library import backup as bk

    folder = tmp_dir()
    lib, ids, _, _ = filled(folder / "library.sqlite")
    assert bk.changed_since_backup(lib)
    info = bk.backup(lib, folder / "backups", now=datetime(2026, 12, 15, 10, 30, 0))
    assert info.path.name == "library-20261215-103000.sqlite"
    assert bk.check_file(info.path)
    assert not Path(str(info.path) + "-wal").exists()
    assert info.counts()["boards"] == len(ids)
    exported = json.loads(info.json_path.read_text(encoding="utf-8"))
    assert exported["format"] == "pixelref-library" and exported["tables"] == lib.export_data()
    assert not bk.changed_since_backup(lib)
    lib.new_bin("Later")
    assert bk.changed_since_backup(lib)
    second = bk.backup(lib, folder / "backups", now=datetime(2026, 12, 15, 10, 30, 0))
    assert second.path.name == "library-20261215-103000-2.sqlite"
    assert [b.path for b in bk.list_backups(folder / "backups")] == [second.path, info.path], "newest first"


def test_retention_keeps_10_then_daily_for_7_days_then_weekly_for_8_weeks():
    from pixelref.builtins.library.backup import retention

    now = datetime(2026, 12, 15, 12, 0)
    times = [now - timedelta(hours=3 * i) for i in range(8 * 24 * 12)]  # every 3 h for ~12 weeks
    doomed = retention(times, now)
    kept = sorted(set(times) - doomed, reverse=True)
    assert kept[:10] == sorted(times, reverse=True)[:10]
    for day in range(7):
        newest = max(t for t in times if (now.date() - t.date()).days == day)
        assert newest in kept
    for week in range(8):
        newest = max(t for t in times if (now.date() - t.date()).days // 7 == week)
        assert newest in kept
    assert all((now.date() - t.date()).days < 56 for t in kept)
    assert len(kept) <= 10 + 7 + 8
    assert retention(times[:5], now) == set()  # a few backups are all kept
    assert retention([now + timedelta(days=3)] + times[:20], now) <= set(times)  # future ones stay


def test_prune_deletes_files_by_the_rule():
    from pixelref.builtins.library import backup as bk

    folder = tmp_dir()
    lib, _, _, _ = filled(folder / "library.sqlite")
    now = datetime(2026, 12, 15, 12, 0)
    bk.backup(lib, folder / "b", now=now, prune_old=False)
    real = bk.list_backups(folder / "b")[0]
    stamp = real.path.stem.replace(now.strftime("%Y%m%d"), "{0}").replace(now.strftime("%Y-%m-%d"), "{1}")
    for day in range(1, 30):  # only their names matter
        then = now - timedelta(days=day)
        for source in (real.path, real.json_path):
            (folder / "b" / (stamp.format(then.strftime("%Y%m%d"), then.strftime("%Y-%m-%d")) + source.suffix)).touch()
    assert len(bk.list_backups(folder / "b")) == 30
    deleted = bk.prune(folder / "b", now)
    left = bk.list_backups(folder / "b")
    assert len(left) == 13 and len(deleted) == 17  # days 0-9, then the newest of weeks 2, 3 and 4
    assert all(b.json_path.exists() for b in left)
    assert not any(p.with_suffix(".json").exists() for p in deleted)


def test_json_export_then_import_into_an_empty_library_is_identical():
    from pixelref.builtins.library import backup as bk
    from pixelref.builtins.library.store import LibraryStore

    folder = tmp_dir()
    lib, ids, top, _ = filled(folder / "a.sqlite")
    lib.remove_board(ids[2])  # something in the trash too
    path = bk.export_json(lib, folder / "export.json")
    fresh = LibraryStore(folder / "b.sqlite")
    bk.import_json(fresh, path)
    assert fresh.export_data() == lib.export_data()
    assert fresh.trash_list()[0]["item_id"] == ids[2]

    other = LibraryStore(folder / "c.sqlite")
    mine = other.new_bin("Mine")
    bk.import_json(other, path, merge=True)
    assert other.get_bin(mine) and other.get_bin(top) and len(other.boards()) == 2
    bk.import_json(other, path)  # replace: only the export is left
    assert other.get_bin(mine) is None and other.export_data()["bins"] == lib.export_data()["bins"]


def _corrupt_page(path: Path, index_name: str) -> None:
    conn = sqlite3.connect(str(path))
    page_size = conn.execute("PRAGMA page_size").fetchone()[0]
    root = conn.execute("SELECT rootpage FROM sqlite_master WHERE name=?", (index_name,)).fetchone()[0]
    conn.close()
    with open(path, "r+b") as handle:
        handle.seek((root - 1) * page_size)
        handle.write(b"\xa5" * page_size)


def test_damaged_database_is_set_aside_and_comes_back_from_the_backup():
    from pixelref.builtins.library import backup as bk

    folder = tmp_dir()
    db = folder / "library.sqlite"
    lib, ids, top, sub = filled(db, boards=5)
    bk.backup(lib, folder / "backups", now=datetime(2026, 12, 14, 9, 0))
    wanted = lib.export_data()
    lib.close()
    with open(db, "r+b") as handle:  # the header is gone: nothing can be rescued
        handle.write(b"garbage!" * 16)
    damaged_bytes = db.read_bytes()

    store, report = bk.open_or_recover(db, folder / "backups", now=datetime(2026, 12, 15, 8, 0))
    assert report.status == "recovered" and report.source == "backup"
    assert report.backup_time == datetime(2026, 12, 14, 9, 0)
    assert report.damaged_path == folder / "library.damaged-20261215-080000.sqlite"
    assert report.damaged_path.read_bytes() == damaged_bytes  # kept, never deleted
    assert store.export_data() == wanted
    assert store.quick_check() == ["ok"]
    assert "backup of 2026-12-14" in report.summary() and str(report.damaged_path) in report.summary()
    assert not list(folder.glob("*.rescued-*")) and not list(folder.glob("library-rescue-*"))


def test_damaged_database_uses_the_rescued_rows_when_they_hold_more():
    from pixelref.builtins.library import backup as bk

    folder = tmp_dir()
    db = folder / "library.sqlite"
    lib, ids, _, _ = filled(db, boards=2)
    bk.backup(lib, folder / "backups", now=datetime(2026, 12, 1, 9, 0))  # an older, smaller backup
    for i in range(40):
        lib.add_board(f"/boards/new{i}.pxref")
    wanted = lib.export_data()
    lib.close()
    assert not Path(str(db) + "-wal").exists()
    _corrupt_page(db, "boards_opened")  # an index page: the table rows stay readable

    store, report = bk.open_or_recover(db, folder / "backups", now=datetime(2026, 12, 15, 8, 0))
    assert report.status == "recovered" and report.source == "rescued", report
    assert report.damaged_path.exists()
    assert report.rescued_counts["boards"] == 42 and report.backup_counts["boards"] == 2
    assert store.export_data() == wanted
    assert store.quick_check(full=True) == ["ok"]


def test_healthy_and_new_libraries_open_normally():
    from pixelref.builtins.library import backup as bk

    folder = tmp_dir()
    store, report = bk.open_or_recover(folder / "library.sqlite", folder / "backups")
    assert report.status == "new"
    store.add_board("/b/a.pxref")
    store.close()
    store, report = bk.open_or_recover(folder / "library.sqlite", folder / "backups")
    assert report.status == "ok" and len(store.boards()) == 1
    store.close()


def test_newer_schema_is_refused_and_left_untouched():
    from pixelref.builtins.library import backup as bk
    from pixelref.builtins.library.store import LibraryStore, SchemaTooNewError

    folder = tmp_dir()
    db = folder / "library.sqlite"
    LibraryStore(db).close()
    conn = sqlite3.connect(str(db))
    conn.execute("PRAGMA user_version=99")
    conn.close()
    before = db.read_bytes()
    err = raises(SchemaTooNewError, bk.open_or_recover, db, folder / "backups")
    assert "newer pixelRef" in str(err)
    raises(SchemaTooNewError, LibraryStore, db, read_only=True)
    assert db.read_bytes() == before
    assert sorted(p.name for p in folder.iterdir()) == ["library.sqlite"]  # nothing set aside or backed up


def test_failed_migration_rolls_back_after_a_backup():
    from pixelref.builtins.library import backup as bk
    from pixelref.builtins.library.store import MIGRATIONS, LibraryStore, MigrationError

    folder = tmp_dir()
    db = folder / "library.sqlite"
    lib = LibraryStore(db)
    board = lib.add_board("/b/a.pxref")
    lib.close()

    def bad_step(conn):
        conn.execute("ALTER TABLE boards ADD COLUMN rating INTEGER")
        conn.execute("CREATE TABLE extra(x)")
        raise RuntimeError("step failed")

    def backup_first(path, version):
        bk.backup_file(path, folder / "backups")

    raises(MigrationError, LibraryStore, db, before_migrate=backup_first, migrations=[*MIGRATIONS, bad_step])
    [taken] = bk.list_backups(folder / "backups")
    assert bk.check_file(taken.path) and taken.counts()["boards"] == 1
    lib = LibraryStore(db)
    assert lib.conn.execute("PRAGMA user_version").fetchone()[0] == 1
    assert "rating" not in lib.get_board(board)
    assert lib.conn.execute("SELECT 1 FROM sqlite_master WHERE name='extra'").fetchone() is None
    lib.close()

    def good_step(conn):
        conn.execute("ALTER TABLE boards ADD COLUMN rating INTEGER")

    upgraded = LibraryStore(db, before_migrate=backup_first, migrations=[*MIGRATIONS, good_step])
    assert upgraded.conn.execute("PRAGMA user_version").fetchone()[0] == 2
    assert upgraded.get_board(board)["rating"] is None
    assert len(bk.list_backups(folder / "backups")) == 2
    upgraded.close()


def test_rebuild_from_folders_then_restore_organisation_from_the_json_export():
    from pixelref.builtins.library import backup as bk
    from pixelref.builtins.library.store import LibraryStore

    folder = tmp_dir()
    boards_dir = folder / "boards"
    (boards_dir / "deep").mkdir(parents=True)
    (boards_dir / "recovery").mkdir()

    def write(path: Path, board_id: str | None) -> None:
        data = {"board": {"id": board_id}} if board_id else {"version": 1}
        path.write_text(json.dumps(data), encoding="utf-8")

    def read_board_id(path: Path):
        return json.loads(path.read_text(encoding="utf-8")).get("board", {}).get("id")

    lib = LibraryStore(folder / "library.sqlite")
    a = lib.add_board(str(boards_dir / "a.pxref"), str(uuid.uuid4()), stamped=True)
    b = lib.add_board(str(boards_dir / "deep" / "b.pxref"), str(uuid.uuid4()), stamped=True)
    old = lib.add_board(str(boards_dir / "old.pxref"))  # saved before ids: tracked by path
    write(boards_dir / "a.pxref", a)
    write(boards_dir / "deep" / "b.pxref", b)
    write(boards_dir / "old.pxref", None)
    write(boards_dir / "recovery" / "a.pxref", a)  # a recovery snapshot keeps the id: never added
    bin_id = lib.new_bin("Refs")
    child = lib.new_bin("Kids", parent=bin_id)
    lib.place(a, bin_id)
    lib.place(a, child)
    lib.place(old, child)
    lib.set_tags(a, ["hero"])
    lib.set_tags(child, ["kids"])
    lib.update_board(b, note="note b", name="Bee")
    export = bk.export_json(lib, folder / "export.json")
    wanted = lib.export_data()
    lib.close()
    for path in folder.glob("library.sqlite*"):
        path.unlink()

    fresh = LibraryStore(folder / "library.sqlite")
    fresh.excluded_folders = [str(boards_dir / "recovery")]
    report = bk.rebuild_from_folders(fresh, [boards_dir], read_board_id)
    assert report["found"] == 3 and report["added"] == 3
    assert fresh.unsorted_count(days=None) == 3 and fresh.bins() == []
    assert fresh.get_board(a)["stamped"] == 1 and fresh.get_board(b)
    for path in folder.glob("library.sqlite*"):
        fresh.close()
        path.unlink(missing_ok=True)

    fresh = LibraryStore(folder / "library.sqlite")
    fresh.excluded_folders = [str(boards_dir / "recovery")]
    report = bk.rebuild_from_folders(fresh, [boards_dir], read_board_id, json_export=export)
    assert report["bins"] == 2 and report["placements"] == 3 and report["tags"] == 2
    assert fresh.get_board(old)["stamped"] == 0  # the unstamped board got its id back by path
    got = fresh.export_data()
    for table in ("bins", "placements", "tags", "map_pos", "map_folded"):
        assert got[table] == wanted[table], table
    strip = lambda rows: [{k: v for k, v in r.items() if k not in ("added", "opened")} for r in rows]  # noqa: E731
    assert strip(got["boards"]) == strip(wanted["boards"])
    assert all(board["added"] == next(w["added"] for w in wanted["boards"] if w["id"] == board["id"])
               for board in got["boards"])
    assert fresh.unsorted_count(days=None) == 1  # b sat in no bin
    assert not fresh.can_undo()  # a rebuild is not one of the undoable actions
    fresh.close()


def _rebuild_files(folder: Path):
    def write(path: Path, board_id: str | None) -> None:
        data = {"board": {"id": board_id}} if board_id else {"version": 1}
        path.write_text(json.dumps(data), encoding="utf-8")

    def read_board_id(path: Path):
        return json.loads(path.read_text(encoding="utf-8")).get("board", {}).get("id")

    return write, read_board_id


def test_rebuild_skips_boards_dismissed_by_path_and_restores_the_dismissals():
    from pixelref.builtins.library import backup as bk
    from pixelref.builtins.library.store import LibraryStore

    folder = tmp_dir()
    boards_dir = folder / "boards"
    boards_dir.mkdir()
    write, read_board_id = _rebuild_files(folder)
    lib = LibraryStore(folder / "library.sqlite")
    junk = lib.add_board(str(boards_dir / "junk.pxref"))  # no id in its file: dismissed by path
    write(boards_dir / "junk.pxref", None)
    write(boards_dir / "keep.pxref", None)
    lib.add_board(str(boards_dir / "keep.pxref"))
    lib.dismiss(junk)
    export = bk.export_json(lib, folder / "export.json")
    lib.close()
    for path in folder.glob("library.sqlite*"):
        path.unlink()

    fresh = LibraryStore(folder / "library.sqlite")
    report = bk.rebuild_from_folders(fresh, [boards_dir], read_board_id, json_export=export)
    assert report["added"] == 1
    assert [b["path"] for b in fresh.boards()] == [str(boards_dir / "keep.pxref")]
    assert fresh.is_ignored(junk) and fresh.is_ignored(path=str(boards_dir / "junk.pxref"))
    fresh.close()


def test_rebuild_reports_a_second_file_with_the_same_id_as_a_duplicate():
    from pixelref.builtins.library import backup as bk
    from pixelref.builtins.library.store import LibraryStore

    folder = tmp_dir()
    boards_dir = folder / "boards"
    boards_dir.mkdir()
    write, read_board_id = _rebuild_files(folder)
    board_id = str(uuid.uuid4())
    write(boards_dir / "a.pxref", board_id)
    write(boards_dir / "z-copy.pxref", board_id)  # sorts last: must not take the entry over
    lib = LibraryStore(folder / "library.sqlite")
    report = bk.rebuild_from_folders(lib, [boards_dir], read_board_id)
    assert report["found"] == 2 and report["added"] == 1 and report["relinked"] == 0
    assert lib.get_board(board_id)["path"] == str(boards_dir / "a.pxref")
    assert report["duplicates"] == [{"board_id": board_id, "path": str(boards_dir / "a.pxref"),
                                     "other": str(boards_dir / "z-copy.pxref")}]
    (boards_dir / "a.pxref").unlink()  # its own file gone: the other file is where it lives now
    report = bk.rebuild_from_folders(lib, [boards_dir], read_board_id)
    assert report["relinked"] == 1 and not report["duplicates"]
    assert lib.get_board(board_id)["path"] == str(boards_dir / "z-copy.pxref")
    lib.close()


def test_a_failing_quick_check_closes_the_store_before_recovery():
    from pixelref.builtins.library import backup as bk
    from pixelref.builtins.library.store import LibraryStore

    folder = tmp_dir()
    db = folder / "library.sqlite"
    LibraryStore(db).close()
    events: list[str] = []
    real_close, real_recover = LibraryStore.close, bk._recover

    def quick_check(self, full=False):
        raise sqlite3.DatabaseError("database disk image is malformed")

    def close(self):
        events.append("close")
        real_close(self)

    def recover(*args, **kwargs):
        events.append("recover")
        return real_recover(*args, **kwargs)

    from unittest import mock

    with mock.patch.object(LibraryStore, "quick_check", quick_check), \
            mock.patch.object(LibraryStore, "close", close), mock.patch.object(bk, "_recover", recover):
        store, report = bk.open_or_recover(db, folder / "backups")
    assert events[:2] == ["close", "recover"] and report.status == "recovered"
    store.close()


def test_second_instance_opens_read_only():
    from pixelref.builtins.library import backup as bk
    from pixelref.builtins.library.store import ReadOnlyError

    folder = tmp_dir()
    first, report, lock = bk.open_library(folder / "library.sqlite", folder / "backups")
    assert report.status == "new" and lock is not None
    first.add_board("/b/a.pxref")
    second, report2, lock2 = bk.open_library(folder / "library.sqlite", folder / "backups")
    assert report2.status == "read_only" and lock2 is None and second.read_only
    assert len(second.boards()) == 1
    raises(ReadOnlyError, second.add_board, "/b/b.pxref")
    bk.backup(second, folder / "backups")  # a read-only store can still be copied
    second.close()
    first.close()
    lock.release()
