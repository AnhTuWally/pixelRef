"""Board library store: ids and prefixes, bins and clones, trash, Unsorted paging, undo, read-only."""

from __future__ import annotations

import time
import uuid

from harness import real_disk_sync, tmp_dir


def store(read_only=False, path=None):
    from pixelref.builtins.library.store import LibraryStore

    return LibraryStore(path or tmp_dir() / "library.sqlite", read_only=read_only)


def raises(exc_type, fn, *args, **kwargs):
    try:
        fn(*args, **kwargs)
    except exc_type as exc:
        return exc
    raise AssertionError(f"{fn.__name__} did not raise {exc_type.__name__}")


def test_ids_are_uuid4_and_resolve_by_case_hyphens_or_prefix():
    from pixelref.builtins.library.store import AmbiguousIdError, LibraryError, NotFoundError

    lib = store()
    a = lib.add_board("/b/a.pxref", "3F2B8C1E-9A4D-4E7B-B6A1-0C5D2E8F7A90", stamped=True)
    b = lib.add_board("/b/b.pxref", "3f2b8c99-0000-4000-8000-000000000000")
    c = lib.add_board("/b/c.pxref")
    assert a == "3f2b8c1e-9a4d-4e7b-b6a1-0c5d2e8f7a90"
    assert uuid.UUID(c).version == 4 and str(uuid.UUID(c)) == c
    assert lib.resolve_id(a.upper()) == a
    assert lib.resolve_id(a.replace("-", "")) == a
    assert lib.resolve_id("3f2b8c1e9a") == a  # a prefix past the first hyphen
    assert lib.resolve_id("3F2B8C9") == b
    err = raises(AmbiguousIdError, lib.resolve_id, "3f2b8c")
    assert sorted(err.matches) == sorted([a, b]) and a in str(err)
    raises(NotFoundError, lib.resolve_id, "ffffffff")
    raises(NotFoundError, lib.resolve_id, "not-an-id")
    raises(LibraryError, lib.resolve_id, "3f2")  # too short
    raises(LibraryError, lib.add_board, "/b/d.pxref", "1234")  # not a uuid4
    raises(LibraryError, lib.add_board, "/b/d.pxref", str(uuid.uuid1()))
    raises(LibraryError, lib.add_board, "/b/e.pxref", a)  # already there
    assert lib.find_board_by_path("/b/b.pxref")["id"] == b
    assert lib.get_board(a)["stamped"] == 1 and lib.get_board(c)["stamped"] == 0
    bin_id = lib.new_bin("Chars")
    assert lib.resolve_id(bin_id[:8], kind="bin") == bin_id
    raises(NotFoundError, lib.resolve_id, bin_id[:8])  # boards only by default


def test_clones_one_board_in_two_bins_renamed_once():
    lib = store()
    board = lib.add_board("/b/dragon.pxref")
    chars, refs = lib.new_bin("Characters"), lib.new_bin("Refs")
    assert lib.place(board, chars) and lib.place(board, refs)
    assert not lib.place(board, chars)  # already there
    lib.update_board(board, name="Dragon")
    assert [r["name"] for r in lib.children(chars)["boards"]] == ["Dragon"]
    assert [r["name"] for r in lib.children(refs)["boards"]] == ["Dragon"]
    assert lib.bins_of(board) == [chars, refs]
    assert lib.unsorted_count() == 0
    lib.move(board, refs, chars)  # already in chars: the refs placement just goes
    assert lib.bins_of(board) == [chars]


def test_bins_form_a_strict_tree():
    from pixelref.builtins.library.store import LibraryError

    lib = store()
    top = lib.new_bin("Top")
    mid = lib.new_bin("Mid", parent=top)
    leaf = lib.new_bin("Leaf", parent=mid)
    for target in (top, mid, leaf):
        raises(LibraryError, lib.move_bin, top, target)
    lib.move_bin(leaf, None)
    assert [b["name"] for b in lib.children()["bins"]] == ["Top", "Leaf"]
    smart = lib.new_bin("Heroes", kind="smart", query="#hero")
    raises(LibraryError, lib.new_bin, "Inside", parent=smart)
    raises(LibraryError, lib.place, lib.add_board("/b/x.pxref"), smart)
    raises(LibraryError, lib.new_bin, "Empty", kind="smart")


def test_delete_bin_keeps_boards_and_untrash_restores_every_placement():
    lib = store()
    top = lib.new_bin("Top")
    sub = lib.new_bin("Sub", parent=top)
    other = lib.new_bin("Other")
    cloned, only_top, only_sub = (lib.add_board(f"/b/{n}.pxref") for n in ("cloned", "top", "sub"))
    lib.place(cloned, top)
    lib.place(cloned, other)
    lib.place(only_top, top)
    lib.place(only_sub, sub)
    lib.set_tags(sub, ["wip"])
    lib.set_folded(sub)
    before = lib.export_data()

    trash_id = lib.delete_bin(top)
    assert lib.get_bin(top) is None and lib.get_bin(sub) is None
    assert len(lib.boards()) == 3  # never removes boards
    assert lib.bins_of(cloned) == [other]
    assert {b["id"] for b in lib.unsorted()} == {only_top, only_sub}
    [entry] = lib.trash_list()
    assert entry["kind"] == "bin" and entry["counts"]["bins"] == 2 and entry["counts"]["placements"] == 3

    lib.untrash(trash_id)
    assert lib.export_data() == before
    assert lib.trash_list() == []


def test_remove_board_unplace_and_untrash():
    lib = store()
    bin_id = lib.new_bin("Bin")
    board = lib.add_board("/b/a.pxref")
    lib.place(board, bin_id)
    lib.set_tags(board, ["#Hero", "hero", " x "])
    assert lib.tags_of(board) == ["Hero", "x"]
    before = lib.export_data()
    trash_id = lib.remove_board(board)
    assert lib.get_board(board) is None and lib.children(bin_id)["boards"] == []
    lib.untrash(trash_id)
    assert lib.export_data() == before

    placement_trash = lib.unplace(board, bin_id)
    assert lib.unsorted_count() == 1  # its last placement sends it to Unsorted
    lib.untrash(placement_trash)
    assert lib.bins_of(board) == [bin_id]


def test_purge_trash_after_30_days():
    lib = store()
    lib.remove_board(lib.add_board("/b/a.pxref"))
    assert lib.purge_trash(now=time.time() + 29 * 86400) == 0
    assert lib.purge_trash(now=time.time() + 31 * 86400) == 1
    assert lib.trash_list() == []


def test_unsorted_pages_stay_fast_with_5000_boards():
    lib = store()
    now = time.time()
    with lib.bulk("Many"):
        for i in range(5000):
            lib.add_board(f"/b/{i}.pxref", opened=now - i * 60)
    filed = lib.new_bin("Filed")
    lib.place(lib.find_board_by_path("/b/0.pxref")["id"], filed)
    assert lib.unsorted_count() == 4999
    start = time.perf_counter()
    first = lib.unsorted(limit=200)
    late = lib.unsorted(limit=200, offset=4800)
    count = lib.unsorted_count()
    assert time.perf_counter() - start < 6.0
    assert len(first) == 200 and len(late) == 199 and count == 4999
    assert first[0]["path"] == "/b/1.pxref"  # last opened first
    assert [b["opened"] for b in first] == sorted((b["opened"] for b in first), reverse=True)


def test_older_than_60_days_moves_to_older_and_reopening_brings_it_back():
    lib = store()
    now = time.time()
    fresh = lib.add_board("/b/fresh.pxref", opened=now - 86400)
    stale = lib.add_board("/b/stale.pxref", opened=now - 61 * 86400)
    assert [b["id"] for b in lib.unsorted(now=now)] == [fresh]
    assert [b["id"] for b in lib.unsorted(older=True, now=now)] == [stale]
    assert lib.unsorted_count(now=now) == 1 and lib.unsorted_count(older=True, now=now) == 1
    assert lib.unsorted_count(days=None) == 2
    lib.touch(stale, opened=now)
    assert [b["id"] for b in lib.unsorted(now=now)] == [stale, fresh]
    assert not lib.can_undo() or lib.undo_label() != "Board seen"  # touching is not undoable


def test_dismiss_ignores_by_id_and_path():
    lib = store()
    stamped = lib.add_board("/b/a.pxref", str(uuid.uuid4()), stamped=True)
    unstamped = lib.add_board("/b/old.pxref")
    lib.dismiss(stamped)
    lib.dismiss(unstamped)
    assert lib.boards() == [] and lib.unsorted_count(days=None) == 0
    assert lib.is_ignored(stamped)
    assert lib.is_ignored(path="/b/old.pxref")  # an unstamped board gets a new id each time
    assert not lib.is_ignored(str(uuid.uuid4()), "/b/new.pxref")
    lib.add_board("/b/a.pxref", stamped)  # adding it on purpose stops ignoring it
    assert not lib.is_ignored(stamped)


def test_excluded_folders_are_never_added():
    from pixelref.builtins.library.store import ExcludedPathError

    lib = store()
    recovery = tmp_dir() / "recovery"
    lib.excluded_folders = [str(recovery)]
    raises(ExcludedPathError, lib.add_board, recovery / "x.pxref")
    raises(ExcludedPathError, lib.add_board, recovery / "deep" / "x.pxref")
    board = lib.add_board(recovery.parent / "recovery-not" / "x.pxref")
    raises(ExcludedPathError, lib.relink, board, recovery / "x.pxref")


def test_undo_reverts_the_last_actions_and_keeps_50():
    from pixelref.builtins.library.store import UNDO_LIMIT

    lib = store()
    board = lib.add_board("/b/a.pxref")
    bin_id = lib.new_bin("Bin")
    start = lib.export_data()
    lib.place(board, bin_id)
    lib.update_board(board, name="Renamed", note="hello")
    lib.set_tags(board, ["a", "b"])
    lib.remove_board(board)
    assert lib.undo() == "Remove board"
    assert lib.get_board(board)["name"] == "Renamed" and lib.trash_list() == []
    assert lib.undo() == "Set tags" and lib.tags_of(board) == []
    assert lib.undo() == "Edit board" and lib.get_board(board)["name"] == "a"
    lib.touch(board, opened=123.0)  # book-keeping in between is kept
    assert lib.undo() == "Place board"
    expected = {**start, "boards": [{**start["boards"][0], "opened": 123.0}]}
    assert lib.export_data() == expected

    for i in range(UNDO_LIMIT + 10):
        lib.update_board(board, note=str(i))
    undone = 0
    while lib.undo():
        undone += 1
    assert undone == UNDO_LIMIT
    assert lib.get_board(board)["note"] == "9"


def test_listener_and_change_counter():
    lib = store()
    seen = []
    lib.add_listener(seen.append)
    count = lib.change_count
    lib.new_bin("A")
    lib.add_board("/b/a.pxref")
    assert seen == ["New bin", "Add board"]
    assert lib.change_count == count + 2
    lib.undo()
    assert lib.change_count == count + 3  # never goes back


def test_failed_action_changes_nothing():
    lib = store()
    board = lib.add_board("/b/a.pxref")
    before = lib.export_data()
    count = lib.change_count

    def boom():
        with lib.bulk("Broken"):
            lib.new_bin("Half")
            raise RuntimeError("crash")

    raises(RuntimeError, boom)
    assert lib.export_data() == before and lib.change_count == count
    assert lib.get_board(board) is not None


def test_map_positions_and_folds():
    lib = store()
    bin_id = lib.new_bin("Bin")
    lib.set_map_pos(bin_id, 10, 20.5)
    lib.set_map_pos("root", 0, 0)
    assert lib.get_map_pos(bin_id) == {bin_id: (10.0, 20.5)}
    lib.clear_map_pos([bin_id])
    assert list(lib.get_map_pos()) == ["root"]
    lib.set_folded(bin_id)
    assert lib.folded() == {bin_id}
    lib.set_folded(bin_id, False)
    assert lib.folded() == set()


def test_second_instance_is_read_only():
    from pixelref.builtins.library.store import ReadOnlyError, acquire_writer

    path = tmp_dir() / "library.sqlite"
    writer = store(path=path)
    lock = acquire_writer(path)
    assert lock is not None
    assert acquire_writer(path) is None  # a second instance doesn't get to write
    board = writer.add_board("/b/a.pxref")
    reader = store(read_only=True, path=path)
    assert reader.get_board(board)["path"] == "/b/a.pxref"
    raises(ReadOnlyError, reader.add_board, "/b/b.pxref")
    raises(ReadOnlyError, reader.new_bin, "x")
    raises(ReadOnlyError, reader.undo)
    assert not reader.can_undo()
    lock.release()
    again = acquire_writer(path)
    assert again is not None
    again.release()
    reader.close()
    writer.close()


def test_the_disk_confirms_every_library_change():
    with real_disk_sync():
        lib = store()
        assert lib.conn.execute("PRAGMA synchronous").fetchone()[0] == 2, "FULL (tests elsewhere switch it off)"
