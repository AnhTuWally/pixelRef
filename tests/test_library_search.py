"""Board library search: the query engine, ``api.search`` / ``smart_matches``, the content index (search
inside boards, FTS5 and its plain-table fallback), Rebuild index, inherited tags and File by disk folder.

Every test uses a library in a temporary folder; the user's real library is never touched.
"""

from __future__ import annotations

import time
from pathlib import Path

from harness import raises, tmp_dir

from pixelref.builtins.library import query as q
from pixelref.builtins.library.cache import CACHE_NAME, LibraryCache, document_of_file
from pixelref.builtins.library.store import LibraryStore
from pixelref.core.errors import CommandError
from pixelref.core.scene_file import board_id_of
from pixelref.core.settings import MemorySettings

DAY = 86400.0


def library_session(folder: Path | None = None, **settings):
    from pixelref.core.session import Session

    values = {"location": str(folder or tmp_dir() / "library"), "headless_hooks": True, "exclude_temp": False,
              **settings}
    store = MemorySettings()
    for key, value in values.items():
        store.setValue(f"plugins/library/{key}", value)
    session = Session(settings=store, make_current=False).start()
    return session, session.services.get("library")


def saved_board(session, name: str, folder: Path | None = None, **content) -> tuple[Path, str]:
    """A saved board holding a rect (tags, note, metadata) and a text element."""
    session.run("new_scene")
    session.scene.create_node("annotation_rect", content.get("rect", "Box"), attrs={
        "translate": [10, 20], "tags": content.get("tags", []), "note": content.get("note", ""),
        "metadata": content.get("metadata", {})})
    if content.get("text"):
        session.scene.create_node("annotation_text", "Words", attrs={"translate": [0, 0], "text": content["text"]})
    path = session.save_file((folder or tmp_dir()) / f"{name}.pxref")
    return path, board_id_of(session.scene)


def ids(hits: list[q.Hit]) -> list[str]:
    return [h.id for h in hits]


# ---- The pure engine ----------------------------------------------------------------------------------


def board(board_id: str, name: str, **fields) -> q.BoardFields:
    values = {"path": f"/refs/{name}.pxref", "note": "", "color": "", "opened": time.time(), "missing": False,
              "placed": False, "tags": (), "inherited": (), "bins": (), **fields}
    return q.BoardFields(id=board_id, name=name, **values)


class FakeContent:
    """A content source over a dict of documents (counts the documents it was asked for)."""

    def __init__(self, docs: dict[str, str]) -> None:
        self.docs = docs
        self.generation = 0
        self.asked: list[str] = []

    def like(self, needle: str) -> set[str]:
        return {k for k, v in self.docs.items() if needle.casefold() in v.casefold()}

    def documents(self, board_ids=None) -> dict[str, str]:
        wanted = list(self.docs) if board_ids is None else list(board_ids)
        self.asked += wanted
        return {k: self.docs[k] for k in wanted if k in self.docs}

    def indexed(self) -> set[str]:
        return set(self.docs)


def test_queries_parse_into_find_terms_with_their_scope():
    terms = q.parse('dragon lib:#hero in:"warm light" -in:#done -lib:note:old bin:art in:missing:')
    seen = [(t.scope, t.term.field, t.term.key, t.term.value, t.negate) for t in terms]
    assert seen == [(None, None, "", "dragon", False), ("lib", "tag", "", "hero", False),
                    ("in", None, "", "warm light", False), ("in", "tag", "", "done", True),
                    ("lib", "note", "", "old", True), (None, "meta", "bin", "art", False)], \
        "in:missing: means nothing inside a board and is dropped"
    assert terms[5].lib_only and not terms[5].looks_inside
    assert q.parse("type:image")[0].content_only and q.parse("shot:010")[0].content_only
    assert not q.parse("") and not q.parse("   ")


def test_library_fields_names_paths_notes_tags_and_inherited_tags():
    index = q.LibraryIndex([
        board("a", "Dragon sheet", tags=("hero",), note="Scales and wings"),
        board("b", "Castle", inherited=("hero", "env"), bins=("environments", "art"), placed=True),
        board("c", "Forest", path="/refs/env/forest.pxref", color="#e0605e"),
    ])
    assert ids(q.search(index, "dragon")) == ["a"]
    assert ids(q.search(index, "#hero")) == ["a", "b"], "own tags score above tags from a bin"
    assert ids(q.search(index, "lib:#env")) == ["b"], "a tag on a bin (or its parents) is inherited"
    assert ids(q.search(index, "note:wings")) == ["a"]
    assert ids(q.search(index, "path:/env/")) == ["c"]
    assert ids(q.search(index, "bin:art")) == ["b"] and ids(q.search(index, "unsorted:")) == ["a", "c"]
    assert ids(q.search(index, "-#hero")) == ["c"], "only exclusions: everything else matches"
    assert ids(q.search(index, "color:red")) == ["c"] and ids(q.search(index, "color:")) == ["c"]
    assert ids(q.search(index, '"dragon sheet"')) == ["a"]
    hit = q.search(index, "wings")[0]
    assert hit.fields == ("note",) and "wings" in hit.snippet


def test_missing_unsorted_opened_and_id_keys():
    now = time.time()
    index = q.LibraryIndex([
        board("aaaa-1", "Old", opened=now - 90 * DAY),
        board("bbbb-2", "New", opened=now - DAY, missing=True, placed=True),
    ])
    assert ids(q.search(index, "missing:", now=now)) == ["bbbb-2"]
    assert ids(q.search(index, "missing:no", now=now)) == ["aaaa-1"]
    assert ids(q.search(index, "opened:7d", now=now)) == ["bbbb-2"]
    assert ids(q.search(index, "-opened:60d", now=now)) == ["aaaa-1"]
    assert ids(q.search(index, "opened:2w", now=now)) == ["bbbb-2"]
    assert ids(q.search(index, "unsorted:no", now=now)) == ["bbbb-2"]
    assert ids(q.search(index, "id:aaaa", now=now)) == ["aaaa-1"]


def test_in_lib_and_plain_terms_look_in_the_right_places():
    index = q.LibraryIndex([board("a", "Dragon"), board("b", "Castle"), board("c", "Moat")])
    content = FakeContent({
        "b": "n\tBox\nt\tdragon\nx\tA dragon sleeps on the tower",
        "c": "n\tBox\no\tfix the moat\nm\tshot\t010",
    })
    assert ids(q.search(index, "dragon", content)) == ["a", "b"], "plain: the library's fields and contents"
    assert ids(q.search(index, "lib:dragon", content)) == ["a"]
    assert ids(q.search(index, "in:dragon", content)) == ["b"]
    assert ids(q.search(index, "in:#dragon", content)) == ["b"] and not q.search(index, "lib:#dragon", content)
    assert ids(q.search(index, "shot:010", content)) == ["c"], "metadata looks inside boards"
    assert ids(q.search(index, "dragon -in:#dragon", content)) == ["a"]
    hit = q.search(index, "in:sleeps", content)[0]
    assert "contents:text" in hit.fields and "sleeps" in hit.snippet
    assert "Contents: text" in q.describe(hit)
    content.asked.clear()
    q.search(index, "in:moat", content)
    assert content.asked == ["c"], "only the documents the SQL pre-filter found are read"


# ---- The plugin: search, smart bins, the content index -------------------------------------------------


def test_api_search_and_smart_matches_with_inherited_tags():
    session, api = library_session()
    try:
        store = api.store
        chars = store.new_bin("Characters")
        heroes = store.new_bin("Heroes", chars)
        store.set_tags(chars, ["character"])
        knight, ogre, tree = store.add_board("/x/knight.pxref"), store.add_board("/x/ogre.pxref"), \
            store.add_board("/x/tree.pxref")
        store.place(knight, heroes)
        store.set_tags(ogre, ["character", "done"])
        smart = api.bin_new("All characters", smart_query="#character -lib:#done")
        assert api.search("#character") == [ogre, knight], "the ogre's own tag outranks the knight's inherited one"
        assert api.smart_matches(smart) == ([knight], 1)
        assert api.smart_matches(smart, limit=0)[1] == 1
        assert api.smart_matches(chars) == ([], 0), "a plain bin isn't a smart bin"
        store.set_tags(heroes, ["character"])
        store.place(tree, heroes)
        assert set(api.smart_matches(smart)[0]) == {knight, tree}, "results follow library changes"
        assert api.search("nothing-like-this") == [] and api.search("") == []
        found = session.run("library.find", "#character")
        assert [f["id"] for f in found][0] == ogre and set(found[0]) == {"id", "name", "score", "fields", "snippet"}
        assert api.search("#character", limit=1) == [ogre]
        with raises(CommandError):
            session.run("library.bin_set", smart, query="  ")
    finally:
        session.shutdown()


def test_saving_a_board_indexes_its_tags_and_text_and_skips_an_unchanged_file():
    session, api = library_session()
    try:
        path, board_id = saved_board(session, "Dragons", tags=["wyvern"], note="green scales",
                                     metadata={"shot": "010"}, text="Here be dragons")
        cache = api.cache
        assert cache.revision(board_id) is not None and board_id in cache.indexed()
        assert api.search("in:#wyvern") == [board_id]
        assert api.search("in:dragons") == [board_id] and api.search("in:scales") == [board_id]
        assert api.search("shot:010") == [board_id] and api.search("type:annotation_text") == [board_id]
        assert api.search("lib:wyvern") == [], "contents aren't library fields"
        assert "Here be dragons" in api.explain(board_id, "in:be dragons")
        # Opening it again: the file hasn't changed, so it isn't indexed again.
        before = cache.generation
        session.run("open_scene", path.as_posix())
        assert cache.generation == before, "unchanged since it was indexed"
        # A change and a save index it again.
        session.scene.create_node("annotation_rect", "Moat", attrs={"translate": [0, 0], "tags": ["water"]})
        session.save_file(path)
        assert api.search("in:#water") == [board_id] and api.search("in:#wyvern") == [board_id]
    finally:
        session.shutdown()


def test_excluded_and_headless_boards_are_not_indexed():
    session, api = library_session(headless_hooks=False)
    try:
        saved_board(session, "Quiet", tags=["secret"])
        assert not api.is_open
    finally:
        session.shutdown()


def test_the_content_index_falls_back_to_a_plain_table_without_fts5():
    folder = tmp_dir()
    plain = LibraryCache(folder, fts=False)
    plain.put_content("b1", "n\tBox\nx\tThe Dragon sleeps 50%_off", "1:1")
    assert plain.content_kind == "plain"
    assert plain.like("dragon") == {"b1"} and plain.like("50%_") == {"b1"} and plain.like("5%x") == set()
    assert plain.documents(["b1"])["b1"].startswith("n\tBox")
    plain.put_content("b1", "n\tCastle", "1:2")
    assert plain.like("dragon") == set() and plain.revision("b1") == "1:2", "replaced, not added"
    plain.forget_content("b1")
    assert plain.indexed() == set()
    plain.close()
    fts = LibraryCache(tmp_dir())
    fts.put_content("b2", "x\tThe Dragon sleeps", None)
    assert fts.content_kind in ("trigram", "fts5") and fts.like("ragon") == {"b2"}
    fts.close()
    # The whole plugin on the fallback.
    LibraryCache.use_fts = False
    session, api = library_session()
    try:
        _path, board_id = saved_board(session, "Plain", tags=["wyvern"])
        assert api.cache.content_kind == "plain" and api.search("in:#wyvern") == [board_id]
    finally:
        LibraryCache.use_fts = True
        session.shutdown()


def test_rebuild_index_covers_boards_never_opened_without_decoding_images():
    maker, _api = library_session()
    folder = tmp_dir()
    try:
        path, board_id = saved_board(maker, "Never", folder, tags=["griffin"], text="claws and feathers")
        maker.scene.create_node("annotation_rect", "Second", attrs={"translate": [0, 0]})
    finally:
        maker.shutdown()
    session, api = library_session()
    try:
        session.run("library.add", path.as_posix())
        assert api.search("in:#griffin") == [], "added, never opened: not indexed yet"
        from unittest import mock

        with mock.patch("pixelref.core.scene_file.base64.b64decode", side_effect=AssertionError("decoded")):
            result = session.run("library.reindex", None, True)
        assert result["indexed"] == 1 and result["done"] == 1 and not result["running"]
        assert api.search("in:#griffin") == [board_id] and api.search("in:feathers") == [board_id]
        again = session.run("library.reindex", None, True)
        assert again["skipped"] == 1 and again["indexed"] == 0, "unchanged files are skipped"
        forced = session.run("library.reindex", [board_id], True, True)
        assert forced["indexed"] == 1
        assert "griffin" in document_of_file(path, session.types)
    finally:
        session.shutdown()


def test_reindex_runs_on_a_thread_with_its_own_connection():
    session, api = library_session()
    try:
        path, board_id = saved_board(session, "Threaded", tags=["roc"])
        api.cache.forget_content(board_id)
        api.reindex_state = {"running": False}
        started = session.run("library.reindex")
        assert started["total"] == 1
        deadline = time.monotonic() + 10
        while api.reindex_state.get("running") and time.monotonic() < deadline:
            time.sleep(0.01)
        assert not api.reindex_state["running"] and api.reindex_state["indexed"] == 1
        assert api.search("in:#roc") == [board_id], "the main connection sees what the thread wrote"
    finally:
        session.shutdown()


def test_a_damaged_cache_is_rebuilt_and_the_library_is_untouched():
    folder = tmp_dir() / "library"
    session, api = library_session(folder)
    try:
        path, board_id = saved_board(session, "Damaged", tags=["kraken"])
        assert api.search("in:#kraken") == [board_id]
        api.cache.close()
        library = (folder / "library.sqlite").read_bytes()
        (folder / CACHE_NAME).write_bytes(b"not a database at all" * 200)
        assert api.cache.indexed() == set() and api.cache.rebuilt == 1, "replaced by an empty cache"
        assert api.search("in:#kraken") == [], "searches see the new cache (its generation moved)"
        assert api.store.get_board(board_id) is not None
        assert (folder / "library.sqlite").read_bytes()[:100] == library[:100]
        session.run("library.reindex", None, True)
        assert api.search("in:#kraken") == [board_id], "Rebuild index fills it again"
    finally:
        session.shutdown()


def test_board_set_and_bin_set_take_palette_colours():
    session, api = library_session()
    try:
        board_id = api.store.add_board("/x/a.pxref")
        bin_id = api.bin_new("Art")
        info = session.run("library.board_set", board_id, color="red", icon="flag", note="a note")
        assert info["color"] == q.COLORS["red"] and info["icon"] == "flag" and info["note"] == "a note"
        assert session.run("library.bin_set", bin_id, color="#ABCDEF")["color"] == "#abcdef"
        assert session.run("library.board_set", board_id, color="")["color"] == ""
        with raises(CommandError):
            session.run("library.board_set", board_id, color="sparkly")
        assert api.search("note:note") == [board_id]
        api.store.undo()
        assert api.store.get_board(board_id)["color"] == q.COLORS["red"], "one undo step per change"
    finally:
        session.shutdown()


def test_file_by_disk_folder_mirrors_folders_in_one_undo_step():
    session, api = library_session()
    root = tmp_dir() / "refs"
    try:
        files = {}
        for rel in ("chars/knight", "chars/ogre", "env/forest", "env/caves/deep"):
            path = root / f"{rel}.pxref"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("{}")
            files[rel] = api.store.add_board(str(path))
        art = api.bin_new("refs")  # an existing bin of the same name is reused
        result = session.run("library.file_by_folder")
        store = api.store
        assert result["filed"] == 4
        names = {b["id"]: b["name"] for b in store.bins()}
        assert sorted(names.values()) == ["caves", "chars", "env", "refs"] and art in names
        chars = next(i for i, n in names.items() if n == "chars")
        assert store.get_bin(chars)["parent"] == art
        assert store.bins_of(files["chars/knight"]) == [chars]
        caves = next(i for i, n in names.items() if n == "caves")
        assert store.bins_of(files["env/caves/deep"]) == [caves]
        assert store.unsorted_count(None) == 0
        assert store.undo() == "File by disk folder"
        assert store.unsorted_count(None) == 4 and [b["name"] for b in store.bins()] == ["refs"]
    finally:
        session.shutdown()


def test_search_in_5000_boards_is_fast():
    folder = tmp_dir()
    store = LibraryStore(folder / "library.sqlite")
    cache = LibraryCache(folder)
    now = time.time()
    bins = [store.new_bin(f"Bin {i}") for i in range(20)]
    store.set_tags(bins[3], ["hero"])
    with store.batch("many"):
        board_ids = [store.add_board(f"/refs/set{i % 50}/board{i}.pxref", opened=now - i * 600) for i in range(5000)]
        for i, board_id in enumerate(board_ids):
            if i % 3 == 0:
                store.place(board_id, bins[i % 20])
            if i % 7 == 0:
                store.set_tags(board_id, ["wip"])
    cache.put_many((b, f"n\tBox {i}\nt\ttag{i % 100}\nx\tsome words about dragon{i % 13} and more text", None)
                   for i, b in enumerate(board_ids))
    index = q.LibraryIndex.from_store(store)
    cold = time.perf_counter()
    q.LibraryIndex.from_store(store)
    build = time.perf_counter() - cold
    timings = {}
    for query in ("board12", "#hero", "in:dragon7 -lib:#wip", "dragon3", "#tag5 -bin:7", "path:set4 opened:7d"):
        start = time.perf_counter()
        hits = q.search(index, query, cache)
        timings[query] = time.perf_counter() - start
        assert hits, query
    store.close()
    cache.close()
    assert build < 0.15, f"reading 5000 boards took {build * 1000:.0f} ms"
    slow = {k: round(v * 1000) for k, v in timings.items() if v > 0.15}
    assert not slow, f"slow searches (ms): {slow}"
