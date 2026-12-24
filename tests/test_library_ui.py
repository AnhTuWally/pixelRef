"""Board library UI: the lazy tree model, the Library panel, drops on the canvas, the thumbnail
cache, the background missing check and the links to the Files and Start panels.

Every test uses a library in a temporary folder; the user's real library is never touched.
"""

from __future__ import annotations

import base64
import contextlib
import json
import os
import threading
import time
from pathlib import Path
from unittest import mock

from PySide6.QtCore import QMimeData, QModelIndex, QPointF, Qt, QUrl

from harness import APP, SETTINGS, make, tmp_dir

from pixelref.builtins.library.cache import CACHE_NAME, LibraryCache
from pixelref.builtins.library.model import COUNT_ROLE, LIBRARY_MIME, LibraryModel
from pixelref.builtins.library.ui import (READ_ONLY_TEXT, MissingChecker, check_missing, find_missing, has_template,
                                          unroot_with)
from pixelref.core.scene_file import board_id_of
from pixelref.core.settings import MemorySettings

DAY = 86400.0


def library_session(folder: Path | None = None):
    """A headless session whose library lives in a temporary folder (hooks on, temp not excluded)."""
    from pixelref.core.session import Session

    store = MemorySettings()
    values = {"location": str(folder or tmp_dir() / "library"), "headless_hooks": True, "exclude_temp": False}
    for key, value in values.items():
        store.setValue(f"plugins/library/{key}", value)
    session = Session(settings=store, make_current=False).start()
    return session, session.services.get("library")


def saved_board(session, name: str, folder: Path | None = None) -> tuple[Path, str]:
    session.run("new_scene")
    session.scene.create_node("annotation_rect", "Box", attrs={"translate": [10, 20]})
    path = session.save_file((folder or tmp_dir()) / f"{name}.pxref")
    return path, board_id_of(session.scene)


def rows(model: LibraryModel, parent: QModelIndex = QModelIndex()) -> list:  # noqa: B008
    return [model.node(model.index(i, 0, parent)) for i in range(model.rowCount(parent))]


def child(model: LibraryModel, kind: str, node_id=None, parent: QModelIndex = QModelIndex()) -> QModelIndex:  # noqa: B008
    for i in range(model.rowCount(parent)):
        index = model.index(i, 0, parent)
        node = model.node(index)
        if node.kind == kind and (node_id is None or node.id == node_id):
            return index
    raise AssertionError(f"no {kind} {node_id} under {model.node(parent).kind}")


def expand(model: LibraryModel, index: QModelIndex) -> QModelIndex:
    if model.canFetchMore(index):
        model.fetchMore(index)
    return index


@contextlib.contextmanager
def app_with_library():
    """The app with a library in a temporary folder (temp boards allowed)."""
    folder = tmp_dir() / "library"
    old = os.environ.get("PIXELREF_LIBRARY_DIR")
    os.environ["PIXELREF_LIBRARY_DIR"] = str(folder)
    SETTINGS.setValue("plugins/library/exclude_temp", False)
    h = make()
    try:
        for _ in range(3):
            APP.processEvents()
        yield h, h.service("library"), h.service("library_ui")
    finally:
        h.close()
        SETTINGS.remove("plugins/library")
        if old is None:
            os.environ.pop("PIXELREF_LIBRARY_DIR", None)
        else:
            os.environ["PIXELREF_LIBRARY_DIR"] = old


def library_panel(h, lib):
    if not lib.panels:
        h.app.run_command("panels.toggle", "library")
        APP.processEvents()
    assert lib.panels, "the panel is shown"
    return lib.panels[0]


def settle() -> None:
    for _ in range(3):
        APP.processEvents()


# ---- The model ---------------------------------------------------------------------------------------


def test_the_tree_shows_bins_then_unsorted_with_older_and_missing_with_counts():
    session, api = library_session()
    try:
        store = api.store
        now = time.time()
        art = store.new_bin("Art")
        sub = store.new_bin("Sketches", art)
        store.new_bin("Later")
        placed = store.add_board("/x/placed.pxref")
        store.place(placed, sub)
        store.add_board("/x/recent.pxref")
        store.add_board("/x/old.pxref", opened=now - 100 * DAY)
        gone = store.add_board("/x/gone.pxref")
        store.touch(gone, missing=1)
        model = LibraryModel(api)
        top = rows(model)
        assert [(n.kind, n.row.get("name")) for n in top[:2]] == [("bin", "Art"), ("bin", "Later")]
        assert [n.kind for n in top[2:]] == ["unsorted", "missing"]
        unsorted = child(model, "unsorted")
        assert unsorted.data() == "Unsorted" and unsorted.data(COUNT_ROLE) == 2  # recent + gone
        assert child(model, "missing").data(COUNT_ROLE) == 1
        assert child(model, "bin", art).data(COUNT_ROLE) == 0 and model.hasChildren(child(model, "bin", art))
        assert not model.hasChildren(child(model, "bin", store.bins()[-1]["id"])), "an empty bin has no arrow"
        assert model.rowCount(child(model, "bin", art)) == 0, "nothing is read before a bin is expanded"
        art_index = expand(model, child(model, "bin", art))
        sub_index = expand(model, child(model, "bin", sub, art_index))
        assert [n.id for n in rows(model, sub_index)] == [placed]
        expand(model, unsorted)
        names = [(n.kind, n.row.get("name")) for n in rows(model, unsorted)]
        assert names[0] == ("older", None), "Older comes first, folded"
        assert sorted(n for _k, n in names[1:]) == ["gone", "recent"]
        older = child(model, "older", None, unsorted)
        assert older.data(COUNT_ROLE) == 1 and model.rowCount(older) == 0
        expand(model, older)
        assert [n.row["name"] for n in rows(model, older)] == ["old"]
        missing = expand(model, child(model, "missing"))
        gone_index = model.index(0, 0, missing)
        assert gone_index.data(Qt.ForegroundRole).name() == "#e07070" and "Missing" in gone_index.data(Qt.ToolTipRole)
    finally:
        session.shutdown()


def test_unsorted_loads_in_pages_and_never_holds_every_row():
    session, api = library_session()
    try:
        store = api.store
        now = time.time()
        with store.bulk("Many"):
            for i in range(5000):
                store.add_board(f"/many/board{i:04}.pxref", opened=now - i)
        started = time.perf_counter()
        model = LibraryModel(api)
        unsorted = child(model, "unsorted")
        assert unsorted.data(COUNT_ROLE) == 5000
        assert model.canFetchMore(unsorted)
        model.fetchMore(unsorted)
        assert model.rowCount(unsorted) <= model.page == 200
        assert model.canFetchMore(unsorted)
        model.fetchMore(unsorted)
        assert model.rowCount(unsorted) == 400
        assert rows(model, unsorted)[0].row["name"] == "board0000", "last opened first"
        assert time.perf_counter() - started < 20.0, "paging 5k boards is quick"
        model.fetch_all(unsorted)
        assert model.rowCount(unsorted) == 5000 and not model.canFetchMore(unsorted)
    finally:
        session.shutdown()


def test_a_board_in_two_bins_is_two_rows_with_the_same_id():
    session, api = library_session()
    try:
        store = api.store
        a, b = store.new_bin("A"), store.new_bin("B")
        board = store.add_board("/x/clone.pxref")
        store.place(board, a)
        store.place(board, b)
        model = LibraryModel(api)
        in_a = rows(model, expand(model, child(model, "bin", a)))
        in_b = rows(model, expand(model, child(model, "bin", b)))
        assert [n.id for n in in_a] == [n.id for n in in_b] == [board]
        assert in_a[0].key != in_b[0].key and in_a[0].source_bin() == a and in_b[0].source_bin() == b
        assert not model.hasChildren(child(model, "unsorted")), "a placed board isn't in Unsorted"
    finally:
        session.shutdown()


def test_drops_move_clone_take_out_and_move_bins():
    session, api = library_session()
    try:
        store = api.store
        errors: list[str] = []
        a, b = store.new_bin("A"), store.new_bin("B")
        sub = store.new_bin("Sub", a)
        board, loose = store.add_board("/x/one.pxref"), store.add_board("/x/loose.pxref")
        store.place(board, a)
        model = LibraryModel(api, on_error=errors.append)
        node = rows(model, expand(model, child(model, "bin", a)))[-1]
        assert node.id == board
        # A plain drag moves the board from A to B.
        assert model.dropMimeData(model.mime_for([node]), Qt.MoveAction, -1, 0, child(model, "bin", b))
        assert store.bins_of(board) == [b]
        model.reload()
        node = rows(model, expand(model, child(model, "bin", b)))[0]
        # Ctrl (Copy) places a clone: in B and in A.
        assert model.dropMimeData(model.mime_for([node]), Qt.CopyAction, -1, 0, child(model, "bin", a))
        assert set(store.bins_of(board)) == {a, b}
        # From Unsorted: placed. Two boards dragged together are one undo step.
        model.reload()
        loose_node = next(n for n in rows(model, expand(model, child(model, "unsorted"))) if n.id == loose)
        node_b = rows(model, expand(model, child(model, "bin", b)))[0]
        sub_index = child(model, "bin", sub, expand(model, child(model, "bin", a)))
        assert model.dropMimeData(model.mime_for([loose_node, node_b]), Qt.MoveAction, -1, 0, sub_index)
        assert store.bins_of(loose) == [sub] and set(store.bins_of(board)) == {a, sub}
        assert store.undo() == "Move boards" and store.bins_of(loose) == [] and set(store.bins_of(board)) == {a, b}
        # Dropping on Unsorted takes the board out of the bin it was dragged from.
        model.reload()
        node_b = rows(model, expand(model, child(model, "bin", b)))[0]
        assert model.dropMimeData(model.mime_for([node_b]), Qt.MoveAction, -1, 0, child(model, "unsorted"))
        assert store.bins_of(board) == [a]
        # Bins: into another bin, never into its own sub-bin (reported, nothing changes), to the root.
        model.reload()
        a_node = model.node(child(model, "bin", a))
        assert not model.dropMimeData(model.mime_for([a_node]), Qt.MoveAction, -1, 0,
                                      child(model, "bin", sub, expand(model, child(model, "bin", a))))
        assert errors and "sub-bins" in errors[-1] and store.get_bin(a)["parent"] is None
        sub_node = model.node(child(model, "bin", sub, child(model, "bin", a)))
        assert model.dropMimeData(model.mime_for([sub_node]), Qt.MoveAction, -1, 0, QModelIndex())
        assert store.get_bin(sub)["parent"] is None
        assert not model.canDropMimeData(model.mime_for([a_node]), Qt.MoveAction, -1, 0, child(model, "missing"))
    finally:
        session.shutdown()


def test_board_files_and_folders_dropped_from_the_os_are_added_into_the_bin():
    session, api = library_session()
    try:
        folder = tmp_dir()
        (folder / "nested").mkdir()
        one, one_id = saved_board(session, "one", folder)
        two, two_id = saved_board(session, "two", folder / "nested")
        api.store.remove_board(one_id)  # saving added them: start from an empty library
        api.store.remove_board(two_id)
        info: list[str] = []
        bin_id = api.store.new_bin("Refs")
        model = LibraryModel(api, on_info=info.append)
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(str(folder))])
        target = child(model, "bin", bin_id)
        assert model.canDropMimeData(mime, Qt.CopyAction, -1, 0, target)
        assert model.dropMimeData(mime, Qt.CopyAction, -1, 0, target)
        assert set(api.store.bins_of(one_id)) == {bin_id} and set(api.store.bins_of(two_id)) == {bin_id}
        assert info == ["Added 2 boards to the library"]
        other = QMimeData()
        other.setUrls([QUrl.fromLocalFile(str(folder / "missing.png"))])
        assert not model.canDropMimeData(other, Qt.CopyAction, -1, 0, target)
    finally:
        session.shutdown()


# ---- Thumbnails and the missing check ---------------------------------------------------------------


def test_the_thumbnail_cache_survives_being_damaged():
    folder = tmp_dir()
    board = folder / "thumb.pxref"
    picture = b"\xff\xd8 not really a jpeg"
    board.write_text(json.dumps({"thumbnail": {"mime": "image/jpeg", "encoding": "base64",
                                               "data": base64.b64encode(picture).decode("ascii")}, "nodes": []}))
    cache = LibraryCache(folder)
    assert cache.thumbnail("id-1", board) == picture
    with mock.patch("pixelref.builtins.library.cache.read_thumbnail", side_effect=AssertionError("re-read")):
        assert cache.thumbnail("id-1", board) == picture, "served from the cache while the file is unchanged"
    cache.close()
    (folder / CACHE_NAME).write_bytes(b"this is not a database" * 100)
    damaged = LibraryCache(folder)
    assert damaged.thumbnail("id-1", board) == picture and damaged.rebuilt == 1
    assert damaged.thumbnail("id-1", board) == picture and damaged.rebuilt == 1
    damaged.close()
    assert not (folder / "library.sqlite").exists(), "only the cache is touched"


def test_the_missing_check_uses_its_own_connection_and_marks_deleted_boards():
    session, api = library_session()
    try:
        path, board_id = saved_board(session, "doomed")
        kept, kept_id = saved_board(session, "kept")
        store = api.store
        assert not store.get_board(board_id)["missing"]
        path.unlink()
        # The checker reads the database itself: it only needs the file and the roots.
        result = find_missing(store.path, unroot_with({}))
        assert result == {board_id: True}
        checker = MissingChecker(api)
        assert checker.run_now() == {board_id: True}
        assert store.get_board(board_id)["missing"] == 1 and store.get_board(kept_id)["missing"] == 0
        assert store.undo_label() != "Missing check", "book-keeping isn't undoable"
        answer, answered = threading.Event(), []
        # A folder that doesn't answer in time (an offline share) counts as missing, without waiting.
        with mock.patch("pixelref.builtins.library.ui.read_board_id",
                        side_effect=lambda p: answered.append(answer.wait(30))):
            assert find_missing(store.path, unroot_with({}), timeout=0.2) == {kept_id: True}
            assert not answered, "it waited for the folder"
            answer.set()
        # Back again: the flag clears.
        path.write_text(kept.read_text(encoding="utf-8").replace(kept_id, board_id), encoding="utf-8")
        assert checker.run_now() == {board_id: False}
    finally:
        session.shutdown()


def test_a_stale_missing_check_result_is_dropped():
    session, api = library_session()
    try:
        path, board_id = saved_board(session, "moving")
        gone, gone_id = saved_board(session, "gone")
        store = api.store
        path.unlink()
        gone.unlink()
        result = check_missing(store.path, unroot_with({}))  # computed in the background...
        assert {k: v[0] for k, v in result.items()} == {board_id: True, gone_id: True}
        moved = path.with_name("moved.pxref")  # ...while one board was healed at another path
        store.touch(board_id, path=api.stored(moved), missing=0)
        MissingChecker(api)._apply(result)  # noqa: SLF001 - what the background thread's signal runs
        assert store.get_board(board_id)["missing"] == 0, "the stale result is not applied"
        assert store.get_board(gone_id)["missing"] == 1
    finally:
        session.shutdown()


# ---- The panel ---------------------------------------------------------------------------------------


def test_panel_selection_syncs_both_ways_and_a_reload_keeps_what_was_open():
    with app_with_library() as (h, api, lib):
        store = api.store
        a = store.new_bin("A")
        board, other = store.add_board("/x/b.pxref"), store.add_board("/x/o.pxref")
        store.place(board, a)
        store.place(other, a)
        clone_bin = store.new_bin("B")
        store.place(board, clone_bin)
        store.add_board("/x/loose.pxref")  # in no bin: Unsorted has something to open
        panel = library_panel(h, lib)
        settle()
        tree, model = panel.tree, panel.model
        a_index = child(model, "bin", a)
        tree.expand(a_index)
        tree.expand(child(model, "bin", clone_bin))
        tree.expand(child(model, "unsorted"))
        settle()
        assert model.rowCount(a_index) == 2
        # From the tree to the library.
        seen: list = []
        h.session.events.on("library.selection", lambda e: seen.append(e.payload["ids"]))
        tree.setCurrentIndex(child(model, "board", other, a_index))
        assert api.selection == [other] and seen == [[other]]
        # From the library (the map) to the tree: every row of the board, clones too; no echo back.
        api.select([board])
        selected = panel.selected_nodes()
        assert [n.id for n in selected] == [board, board] and {n.source_bin() for n in selected} == {a, clone_bin}
        assert seen == [[other], [board]]
        assert panel.detail.board_id == board and "In A, B" == panel.detail.bins.text()
        # A change elsewhere reloads the tree, keeping what was expanded and selected.
        store.new_bin("C")
        settle()
        a_index = child(model, "bin", a)
        assert tree.isExpanded(a_index) and tree.isExpanded(child(model, "bin", clone_bin))
        assert tree.isExpanded(child(model, "unsorted"))
        assert [n.id for n in panel.selected_nodes()] == [board, board]
        assert [n.row["name"] for n in rows(model) if n.kind == "bin"] == ["A", "B", "C"]
        # Ctrl+Z in the panel undoes the library change, not the board's.
        panel.undo()
        settle()
        assert [n.row["name"] for n in rows(model) if n.kind == "bin"] == ["A", "B"]


def test_read_only_library_shows_a_banner_and_disables_changes():
    with app_with_library() as (h, api, lib):
        store = api.store
        store.new_bin("A")
        panel = library_panel(h, lib)
        assert panel.banner.isHidden()
        store.read_only = True
        try:
            panel.reload()
            assert not panel.banner.isHidden() and panel.banner.text() == READ_ONLY_TEXT
            assert not panel.tree.acceptDrops()
            assert not panel.model.flags(child(panel.model, "bin")) & Qt.ItemIsEditable
            menu = panel.build_menu([])
            assert not next(a for a in menu.actions() if a.text().startswith("New Bin")).isEnabled()
        finally:
            store.read_only = False


def test_dropping_a_library_board_on_the_canvas_asks_open_import_or_template():
    with app_with_library() as (h, api, lib):
        h.add_image("Pic", 0, 0, 120, 80)
        path = tmp_dir() / "dropped.pxref"
        assert h.save_to(path)
        board_id = board_id_of(h.session.scene)
        assert api.store.get_board(board_id) is not None, "saving added it"
        h.run("file.new")
        settle()
        panel = library_panel(h, lib)
        unsorted = child(panel.model, "unsorted")
        panel.tree.expand(unsorted)
        node = next(n for n in rows(panel.model, unsorted) if n.id == board_id)
        mime = panel.model.mime_for([node])
        assert mime.hasFormat(LIBRARY_MIME) and mime.hasText()
        ingest = h.service("ingest")
        assert ingest.accepts(mime) and "dropped" in ingest.describe(mime)
        popped: list = []
        lib.pop_drop_menu = lambda view, pos, ids: popped.append((pos, ids))
        assert h.drop(QPointF(500, 300), mime) == [], "nothing is added by the drop itself (no note)"
        settle()
        assert popped == [(QPointF(500, 300), [board_id])]
        assert [k for k, _ in lib.drop_actions([board_id])] == ["open", "import"], "not a template"
        menu = lib.build_drop_menu([board_id], QPointF(500, 300))
        assert menu.defaultAction().data() == "open"
        roots = lib.drop_action("import", [board_id], QPointF(500, 300))
        assert roots and h.session.scene.has(roots[0])
        center = h.item(roots[0]).sceneBoundingRect().center()
        assert abs(center.x() - 500) < 1 and abs(center.y() - 300) < 1, center
        h.undo()
        assert not h.session.scene.has(roots[0]), "Import here is one undo step"
        h.run("new_scene")  # (file.new would ask about the undone import)
        lib.drop_action("open", [board_id], QPointF(0, 0))
        assert Path(h.session.scene_path).resolve() == path.resolve()


def test_apply_as_template_is_offered_only_for_template_boards():
    with app_with_library() as (h, api, lib):
        area = h.run("render_area.create", 0, 0, None, None, 800, 400, title="Sheet")
        cap = h.create("annotation_text", "cap", text="Hero by J. Tran", translate=[450.0, 20.0])
        h.run("backdrops.settle", [cap])
        h.refresh()
        h.run("templates.make", area, {}, {cap: {"text": "{{Title}} by {{Artist}}",
                                                 "samples": {"Title": "Hero", "Artist": "J. Tran"}}})
        path = tmp_dir() / "sheet.pxref"
        assert h.save_to(path)
        board_id = board_id_of(h.session.scene)
        assert has_template(path)
        assert [k for k, _ in lib.drop_actions([board_id])] == ["open", "import", "template"]
        h.run("file.new")
        roots = lib.drop_action("template", [board_id], QPointF(100, 100))
        assert roots and h.type_of(roots[0]) == "render_area"
        assert h.run("templates.fields"), "the template's fields came along"
        plain = tmp_dir() / "plain.json.pxref"
        plain.write_text(json.dumps({"nodes": [{"id": "a", "name": "n", "type": "annotation_text",
                                                "attrs": {"tpl_text": "{{X}}"}}]}))
        assert not has_template(plain), "a field outside a render area isn't a template"


def test_files_panel_rows_offer_show_in_library_and_canvas_ignores_row_drags():
    with app_with_library() as (h, api, lib):
        h.add_image("Pic", 0, 0, 120, 80)
        path = tmp_dir() / "listed.pxref"
        assert h.save_to(path)
        board_id = board_id_of(h.session.scene)
        files_panels = h.service("files_panel").panels
        if not files_panels:
            h.app.run_command("panels.toggle", "files")
            APP.processEvents()
        files = files_panels[0]
        files.refresh()
        row = next(r for r in files.rows if Path(r.path).resolve() == path.resolve())
        menu = row.build_menu()
        show = next(a for a in menu.actions() if a.text() == "Show in Library")
        show.trigger()
        settle()
        assert lib.panels and api.selection == [board_id]
        assert [n.id for n in lib.panels[0].selected_nodes()] == [board_id]
        # A row's drag carries the file's URL (for a bin); on the canvas it still does nothing.
        mime = QMimeData()
        mime.setData("application/x-pixelref-file-row", row.path.encode("utf-8"))
        mime.setUrls([QUrl.fromLocalFile(row.path)])
        before = h.session.scene_path
        assert h.drop(QPointF(0, 0), mime) == []
        settle()
        assert h.session.scene_path == before
        bin_id = api.store.new_bin("Dropped")
        model = lib.panels[0].model
        model.reload()
        assert model.dropMimeData(mime, Qt.CopyAction, -1, 0, child(model, "bin", bin_id))
        assert api.store.bins_of(board_id) == [bin_id]


def test_start_panel_favourites_row_shows_the_chosen_bin_and_is_hidden_when_unset():
    with app_with_library() as (h, api, lib):
        h.add_image("Pic", 0, 0, 120, 80)
        path = tmp_dir() / "fav.pxref"
        assert h.save_to(path)
        board_id = board_id_of(h.session.scene)
        h.run("file.new")
        settle()
        start = h.service("start_panel").panels["Main"]
        start.reload()
        assert start.card_rows() == [] and start.extra_host.isHidden()
        bin_id = api.store.new_bin("Faves")
        api.store.place(board_id, bin_id)
        panel = library_panel(h, lib)
        panel.reload()
        bin_node = panel.model.node(child(panel.model, "bin", bin_id))
        toggle = next(a for a in panel.build_menu([bin_node]).actions() if a.text() == "Show on Start Panel")
        assert not toggle.isChecked()
        toggle.trigger()
        start.reload()
        assert start.card_rows() == [("Favourites · Faves", [str(path.resolve())])]
        assert not start.extra_host.isHidden() and [c.path for c in start.extra_cards] == [str(path.resolve())]
        assert next(a for a in panel.build_menu([bin_node]).actions() if a.text() == "Show on Start Panel").isChecked()
        panel.set_favourites(None)
        start.reload()
        assert start.extra_host.isHidden()


# ---- Organising and search (phase 3) -------------------------------------------------------------------


def _action(menu, text: str):
    for action in menu.actions():
        if action.text().replace("&", "") == text:
            return action
        if action.menu() is not None and action.menu().title() == text:
            return action
    raise AssertionError(f"no '{text}' in {[a.text() for a in menu.actions()]}")


def test_the_search_box_filters_to_matching_boards_and_escape_brings_the_tree_back():
    from PySide6.QtTest import QTest

    with app_with_library() as (h, api, lib):
        store = api.store
        art = store.new_bin("Art")
        dragon, castle = store.add_board("/x/dragon.pxref"), store.add_board("/x/castle.pxref")
        store.place(dragon, art)
        store.update_board(castle, note="a dragon lives in the tower")
        panel = library_panel(h, lib)
        settle()
        panel.tree.expand(child(panel.model, "bin", art))
        settle()
        panel.search.setText("dragon")
        assert panel.model.query == "", "typing is debounced"
        panel.apply_search()
        nodes = rows(panel.model)
        assert [n.id for n in nodes] == [dragon, castle] and all(n.kind == "board" for n in nodes)
        assert not panel.model.canDropMimeData(panel.model.mime_for(nodes[:1]), Qt.MoveAction, -1, 0,
                                               panel.model.index(0, 0)), "no drops into a result list"
        panel.tree.setCurrentIndex(panel.model.index(1, 0))
        assert "note" in panel.detail.match.text() and "dragon lives" in panel.detail.match.text()
        QTest.keyClick(panel.search, Qt.Key_Escape)
        assert panel.search.text() == "" and panel.model.query == ""
        assert panel.tree.isExpanded(child(panel.model, "bin", art)), "the tree is back as it was"
        panel.search.setText("#nothing-at-all")
        panel.apply_search()
        assert panel.model.rowCount() == 0


def test_smart_bin_rows_list_their_matches_and_the_dialog_counts_live():
    with app_with_library() as (h, api, lib):
        store = api.store
        chars = store.new_bin("Characters")
        store.set_tags(chars, ["character"])
        knight, ogre = store.add_board("/x/knight.pxref"), store.add_board("/x/ogre.pxref")
        store.place(knight, chars)
        store.set_tags(ogre, ["character"])
        smart = api.bin_new("All characters", smart_query="#character")
        panel = library_panel(h, lib)
        settle()
        model = panel.model
        index = child(model, "smart", smart)
        assert model.data(index, COUNT_ROLE) == 2 and model.hasChildren(index)
        assert not model.flags(index) & Qt.ItemIsDropEnabled and model.flags(index) & Qt.ItemIsEditable
        expand(model, index)
        assert {n.id for n in rows(model, index)} == {knight, ogre}
        mime = model.mime_for([model.node(child(model, "board", knight, expand(model, child(model, "bin", chars))))])
        assert not model.canDropMimeData(mime, Qt.CopyAction, -1, 0, index), "nothing is filed in a smart bin"
        # The dialog counts the boards as the search is typed.
        from pixelref.builtins.library.ui import SmartBinDialog

        dialog = SmartBinDialog(None, api, "x", "")
        dialog.query.setText("lib:#character -knight")
        assert dialog.update_count() == 1 and "1 board" in dialog.count.text()
        dialog.deleteLater()
        # New Smart Bin… from the menu: a smart bin with that search.
        with mock.patch.object(panel, "ask_smart_bin", return_value=("Ogres", "ogre")):
            _action(panel.build_menu([]), "New Smart Bin…").trigger()
        settle()
        made = [b for b in store.bins() if b["name"] == "Ogres"]
        assert made and made[0]["kind"] == "smart" and api.smart_matches(made[0]["id"]) == ([ogre], 1)
        with mock.patch.object(panel, "ask_smart_bin", return_value=("Knights", "knight")):
            _action(panel.build_menu([model.node(child(model, "smart", smart))]), "Edit Smart Bin…").trigger()
        settle()
        assert store.get_bin(smart)["query"] == "knight" and store.get_bin(smart)["name"] == "Knights"


def test_the_detail_strip_edits_tags_and_notes_of_boards_and_bins():
    with app_with_library() as (h, api, lib):
        store = api.store
        art = store.new_bin("Art")
        store.set_tags(art, ["painting"])
        board = store.add_board("/x/b.pxref")
        store.place(board, art)
        panel = library_panel(h, lib)
        settle()
        art_index = child(panel.model, "bin", art)
        panel.tree.expand(art_index)
        panel.tree.setCurrentIndex(child(panel.model, "board", board, art_index))
        detail = panel.detail
        assert detail.owner == ("board", board) and "#painting" in detail.inherited.text()
        detail.tags.setText("hero, #wip")
        detail.save_tags()
        assert store.tags_of(board) == ["hero", "wip"]
        detail.note.setPlainText("first line\nsecond line")
        detail.save_note()
        assert store.get_board(board)["note"] == "first line\nsecond line"
        assert store.undo_label() == "Edit board", "the note is one undo step"
        settle()
        # A bin: its name, tags and note.
        panel.tree.setCurrentIndex(child(panel.model, "bin", art))
        assert detail.owner == ("bin", art) and not detail.bin_name.isHidden()
        detail.bin_name.setText("Artworks")
        detail._rename_bin()
        detail.note.setPlainText("bin note")
        detail.save_note()
        detail.tags.setText("painting, oil")
        detail.save_tags()
        row = store.get_bin(art)
        assert row["name"] == "Artworks" and row["note"] == "bin note" and store.tags_of(art) == ["oil", "painting"]
        # Typing is saved when another item is shown (flush), not lost.
        panel.tree.setCurrentIndex(child(panel.model, "board", board, child(panel.model, "bin", art)))
        detail.note.setPlainText("typed, then moved on")
        panel.tree.setCurrentIndex(child(panel.model, "bin", art))
        assert store.get_board(board)["note"] == "typed, then moved on"


def test_colour_and_icon_menus_tint_rows_and_undo_in_one_step():
    with app_with_library() as (h, api, lib):
        store = api.store
        art = store.new_bin("Art")
        board = store.add_board("/x/b.pxref")
        store.place(board, art)
        panel = library_panel(h, lib)
        settle()
        model = panel.model
        art_index = child(model, "bin", art)
        expand(model, art_index)
        nodes = [model.node(art_index), model.node(child(model, "board", board, art_index))]
        menu = panel.build_menu(nodes)
        colours = _action(menu, "Colour").menu()
        red = next(a for a in colours.actions() if a.text() == "Red")
        red.trigger()
        settle()
        assert store.get_board(board)["color"] == red.data() and store.get_bin(art)["color"] == red.data()
        art_index = child(model, "bin", art)
        expand(model, art_index)
        tint = model.data(child(model, "board", board, art_index), Qt.BackgroundRole)
        assert tint is not None and tint.alpha() < 255 and tint.name() == red.data()
        icons = _action(panel.build_menu(nodes[:1]), "Icon").menu()
        next(a for a in icons.actions() if a.data() == "flag").trigger()
        assert store.get_bin(art)["icon"] == "flag"
        store.undo()
        store.undo()
        assert store.get_board(board)["color"] == "" and store.get_bin(art)["color"] == "", "one step for both"
        # Tags… on two items at once.
        with mock.patch.object(h.app, "run_command", wraps=h.app.run_command) as run:
            run.side_effect = lambda name, *a, **k: "red, done" if name == "ui.prompt_dialog" else \
                h.session.run(name, *a, **k)
            _action(panel.build_menu(nodes), "Tags…").trigger()
        assert store.tags_of(board) == ["done", "red"] and store.tags_of(art) == ["done", "red"]


def test_file_by_disk_folder_and_rebuild_index_from_the_menus():
    with app_with_library() as (h, api, lib):
        store = api.store
        root = tmp_dir() / "refs"
        made = []
        for rel in ("chars/knight", "env/forest"):
            path = root / f"{rel}.pxref"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"nodes": [{"name": "Box", "type": "annotation_rect",
                                                   "attrs": {"translate": [0, 0], "tags": ["marker"]}}]}))
            made.append(store.add_board(str(path)))
        panel = library_panel(h, lib)
        settle()
        unsorted = panel.model.node(child(panel.model, "unsorted"))
        menu = panel.build_menu([unsorted])
        _action(menu, "Rebuild Search Index").trigger()
        deadline = time.monotonic() + 10
        while api.reindex_state.get("running") and time.monotonic() < deadline:
            APP.processEvents()
            time.sleep(0.01)
        lib._reindex_progress()
        assert panel.progress.isHidden() and set(api.search("in:#marker")) == set(made)
        _action(panel.build_menu([unsorted]), "File by Disk Folder").trigger()
        settle()
        assert sorted(b["name"] for b in store.bins()) == ["chars", "env", "refs"]
        assert store.unsorted_count(None) == 0
        assert [n.row["name"] for n in rows(panel.model) if n.kind == "bin"] == ["refs"]
