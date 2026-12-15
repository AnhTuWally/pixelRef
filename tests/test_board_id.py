"""Every board file carries a stable board id (``board`` section): minted on save, kept by
re-saves and recovery, new for Save As and the copies pixelRef makes (packages, editable PNGs)."""

from __future__ import annotations

import base64
import json
import os
import shutil
import uuid
from pathlib import Path

from harness import make, make_png, raises, tmp_dir

from pixelref.core import scene_embed
from pixelref.core.scene import SceneGraph
from pixelref.core.scene_file import (BOARD_KEY, THUMBNAIL_KEY, SceneParser, board_id_of, new_board_id,
                                      read_board_id, read_thumbnail, set_board_id, valid_board_id)
from pixelref.core.scene_merge import copy_scene, extract_subset, merge_scene
from pixelref.core.settings import MemorySettings


def headless():
    from pixelref.core.session import Session

    return Session(settings=MemorySettings(), make_current=False).start()


def _board(session, name: str = "Box") -> None:
    session.scene.create_node("annotation_rect", name, attrs={"translate": [10, 20]})


# ---- Format and helpers ----------------------------------------------------------------------------


def test_new_ids_are_canonical_uuid4():
    board_id = new_board_id()
    assert board_id == str(uuid.UUID(board_id)) and uuid.UUID(board_id).version == 4
    assert board_id == board_id.lower() and board_id.count("-") == 4
    assert new_board_id() != board_id


def test_valid_board_id_normalises_and_rejects_junk():
    board_id = new_board_id()
    assert valid_board_id(board_id) == board_id
    assert valid_board_id(board_id.upper()) == board_id
    assert valid_board_id(board_id.replace("-", "")) == board_id
    assert valid_board_id(f"{{{board_id.upper()}}}") == board_id
    for junk in (None, 42, "", "nope", board_id[:-1], str(uuid.uuid1()), str(uuid.uuid5(uuid.NAMESPACE_DNS, "x")),
                 [board_id], {"id": board_id}):
        assert valid_board_id(junk) is None, junk


def test_board_id_of_and_set_board_id():
    scene = SceneGraph()
    assert board_id_of(scene) is None
    scene.sections[BOARD_KEY] = {"id": "not-a-uuid"}
    assert board_id_of(scene) is None, "a malformed id counts as none"
    scene.sections[BOARD_KEY] = "junk"
    assert board_id_of(scene) is None
    board_id = new_board_id()
    set_board_id(scene, board_id.upper())
    assert board_id_of(scene) == board_id and scene.sections[BOARD_KEY] == {"id": board_id}
    with raises(ValueError):
        set_board_id(scene, "nope")
    assert board_id_of(scene) == board_id


def test_board_section_round_trips_and_is_written_first():
    scene = SceneGraph()
    scene.sections[THUMBNAIL_KEY] = {"mime": "image/png", "data": "QUJD"}
    board_id = new_board_id()
    set_board_id(scene, board_id)
    path = tmp_dir() / "a.pxref"
    SceneParser().snapshot(scene).write(path)
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert list(payload)[:4] == ["pixelref_version", "schema", BOARD_KEY, THUMBNAIL_KEY]
    loaded = SceneGraph()
    SceneParser().load_into_scene(loaded, path.read_text(encoding="utf-8"))
    assert board_id_of(loaded) == board_id and read_board_id(path) == board_id
    assert read_thumbnail(path)["data"] == "QUJD", "the thumbnail is still read from the head"


def test_read_board_id_reads_only_the_head():
    session = headless()
    try:
        # A big thumbnail and a big embedded image: the id is still found, and the rest is never parsed.
        session.scene.sections[THUMBNAIL_KEY] = {"mime": "image/png", "encoding": "base64",
                                                 "data": base64.b64encode(os.urandom(600_000)).decode()}
        asset = session.scene.add_asset(os.urandom(2_000_000), "image/png", "big.png")
        session.scene.create_node("image", "Big", attrs={"asset": asset})
        path = session.save_file(tmp_dir() / "big.pxref")
        board_id = board_id_of(session.scene)
        assert board_id and read_board_id(path) == board_id
        # The file's tail is garbage: a full parse would fail, the head read does not care.
        with open(path, "r+b") as handle:
            handle.seek(-200, os.SEEK_END)
            handle.write(b"\x00garbage" * 25)
        assert read_board_id(path) == board_id
    finally:
        session.shutdown()


def test_read_board_id_is_never_fooled_by_text_elsewhere():
    folder = tmp_dir()
    fake = new_board_id()
    # Only a node's text (after "nodes") mentions a board section.
    scene = SceneGraph()
    SceneParser().snapshot(scene).write(folder / "plain.pxref")
    payload = json.loads((folder / "plain.pxref").read_text(encoding="utf-8"))
    payload["nodes"] = [{"id": "n1", "name": "Note", "type": "annotation_text",
                         "attrs": {"text": json.dumps({"board": {"id": fake}})}}]
    payload["after"] = {"board": {"id": fake}}
    (folder / "nodes.pxref").write_text(json.dumps(payload, indent=2), encoding="utf-8")
    assert read_board_id(folder / "nodes.pxref") is None
    # Inside another top-level section's value (some plugin's data), before the nodes.
    head = {"pixelref_version": "1", "schema": 1, "plugins": {"collab": {"board": {"id": fake}}}, "nodes": []}
    (folder / "plugin.pxref").write_text(json.dumps(head, indent=2), encoding="utf-8")
    assert read_board_id(folder / "plugin.pxref") is None
    # Malformed files and ids.
    for name, text in (("junk.pxref", "not json at all"), ("empty.pxref", ""), ("list.pxref", "[1, 2]"),
                       ("bad.pxref", json.dumps({"schema": 1, "board": {"id": "zzz"}})),
                       ("str.pxref", json.dumps({"schema": 1, "board": fake})),
                       ("cut.pxref", '{"schema": 1, "board": {"id": "' + fake[:10])):
        (folder / name).write_text(text, encoding="utf-8")
        assert read_board_id(folder / name) is None, name
    assert read_board_id(folder / "missing.pxref") is None
    upper = {"schema": 1, "board": {"id": fake.upper().replace("-", "")}, "nodes": []}
    (folder / "upper.pxref").write_text(json.dumps(upper), encoding="utf-8")
    assert read_board_id(folder / "upper.pxref") == fake, "a hand-edited id is read in its canonical form"


# ---- Session.save_file -------------------------------------------------------------------------------


def test_first_save_mints_resave_keeps_and_reload_keeps():
    session = headless()
    try:
        _board(session)
        assert board_id_of(session.scene) is None
        folder = tmp_dir()
        saved = []
        session.events.on("scene.saved", lambda e: saved.append(e.payload))
        path = session.save_file(folder / "a.pxref")
        board_id = board_id_of(session.scene)
        assert board_id and read_board_id(path) == board_id
        assert saved[-1]["board_id"] == board_id, "scene.saved reports the id"
        session.scene.create_node("annotation_rect", "More")
        session.save_file()
        assert read_board_id(path) == board_id, "re-saving to the same file keeps the id"
        opened = []
        session.events.on("scene.opened", lambda e: opened.append(e.payload))
        session.new_document()
        assert board_id_of(session.scene) is None, "a new board has no id until it is saved"
        session.open_file(path)
        assert board_id_of(session.scene) == board_id and opened[-1]["board_id"] == board_id
        session.save_file(path)
        assert read_board_id(path) == board_id
    finally:
        session.shutdown()


def test_save_as_to_another_path_mints_a_new_id():
    session = headless()
    try:
        _board(session)
        folder = tmp_dir()
        a = session.save_file(folder / "a.pxref")
        first = board_id_of(session.scene)
        b = session.save_file(folder / "b")  # the extension is added: still another file
        second = board_id_of(session.scene)
        assert b.name == "b.pxref" and second and second != first
        assert read_board_id(a) == first and read_board_id(b) == second
        session.save_file(b)
        assert read_board_id(b) == second, "re-saving the copy keeps its own id"
        # The same file through another spelling of its path is not a Save As.
        (folder / "sub").mkdir()
        session.save_file(folder / "sub" / ".." / "b.pxref")
        assert board_id_of(session.scene) == second
    finally:
        session.shutdown()


def test_set_board_id_then_save_to_the_same_path_keeps_it():
    session = headless()
    try:
        _board(session)
        path = tmp_dir() / "old.pxref"
        session.save_file(path)
        payload = json.loads(path.read_text(encoding="utf-8"))
        del payload[BOARD_KEY]  # a board saved before ids existed
        path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        session.open_file(path)
        assert board_id_of(session.scene) is None and read_board_id(path) is None
        given = new_board_id()  # e.g. the library's id for this board
        set_board_id(session.scene, given)
        session.save_file(path)
        assert read_board_id(path) == given and board_id_of(session.scene) == given
    finally:
        session.shutdown()


def test_untitled_board_keeps_an_id_it_was_given_and_malformed_ids_are_replaced():
    session = headless()
    try:
        given = new_board_id()
        set_board_id(session.scene, given)
        path = session.save_file(tmp_dir() / "untitled.pxref")
        assert read_board_id(path) == given, "an untitled board's first save keeps its id"
        session.scene.sections[BOARD_KEY] = {"id": "garbage"}
        session.save_file()
        fresh = read_board_id(path)
        assert fresh and fresh != given and board_id_of(session.scene) == fresh
    finally:
        session.shutdown()


def test_a_failed_save_as_leaves_the_id_alone():
    session = headless()
    try:
        _board(session)
        path = session.save_file(tmp_dir() / "a.pxref")
        board_id = board_id_of(session.scene)
        try:
            session.save_file(tmp_dir() / "no" / "such" / "folder" / "b.pxref")
        except OSError:
            pass
        else:
            raise AssertionError("saving into a missing folder fails")
        assert board_id_of(session.scene) == board_id and session.scene_path == path
    finally:
        session.shutdown()


def test_save_scene_command_stamps_headless():
    session = headless()
    try:
        _board(session)
        path = Path(session.run("save_scene", str(tmp_dir() / "cmd.pxref")))
        assert valid_board_id(read_board_id(path)) == board_id_of(session.scene)
    finally:
        session.shutdown()


def test_undo_keeps_the_id():
    session = headless()
    try:
        _board(session)
        session.save_file(tmp_dir() / "a.pxref")
        board_id = board_id_of(session.scene)
        session.run("create_node", "annotation_rect", "Other")
        session.undo.undo()
        assert board_id_of(session.scene) == board_id
    finally:
        session.shutdown()


# ---- Copies pixelRef makes ---------------------------------------------------------------------------


def test_package_copy_gets_its_own_id_and_the_open_board_is_untouched():
    session = headless()
    try:
        image = shutil.copy(make_png("pkg.png", 8, 8), tmp_dir() / "pkg.png")
        session.scene.create_node("image", "Ref", attrs={"path": Path(image).as_posix()})
        board = session.save_file(tmp_dir() / "Board.pxref")
        board_id = board_id_of(session.scene)
        out = tmp_dir()
        session.run("package.save", str(out))
        package_file = out / "Board.pxref"
        package_id = read_board_id(package_file)
        assert package_id and package_id != board_id
        assert board_id_of(session.scene) == board_id and session.scene_path == board
        assert read_board_id(board) == board_id
        session.run("package.save", str(out))
        assert read_board_id(package_file) == package_id, "saving the same package again keeps its id"
        assert copy_scene(session.scene).sections.get(BOARD_KEY) is None
    finally:
        session.shutdown()


def test_export_clean_copy_gets_its_own_id_and_the_open_board_is_untouched():
    session = headless()
    try:
        _board(session)
        board = session.save_file(tmp_dir() / "Board.pxref")
        board_id = board_id_of(session.scene)
        section = session.scene.sections[BOARD_KEY]
        out = Path(session.run("snapshots.export_clean", (tmp_dir() / "clean").as_posix()))
        copy_id = read_board_id(out)
        assert copy_id and copy_id != board_id
        assert session.scene.sections[BOARD_KEY] is section and board_id_of(session.scene) == board_id
        assert read_board_id(board) == board_id and session.scene_path == board
        session.run("snapshots.export_clean", out.as_posix())
        assert read_board_id(out) == copy_id, "exporting to the same file again keeps the copy's id"
    finally:
        session.shutdown()


def test_shared_boards_private_copy_gets_its_own_id():
    from test_collab_manager import close_all, pump, shared_board

    path, (a, b), (_mai, tom) = shared_board("mai", "tom")
    try:
        board_id = read_board_id(path)
        assert board_id and board_id_of(b.scene) == board_id
        copy = path.parent / "mine.pxref"
        assert b.save_file(copy) == copy and b.scene_path == path
        copy_id = read_board_id(copy)
        assert copy_id and copy_id != board_id
        assert board_id_of(b.scene) == board_id and read_board_id(path) == board_id
        assert pump(lambda: not tom.pending)
    finally:
        close_all(b, a)


def test_editable_png_scene_carries_no_board_id():
    session = headless()
    try:
        _board(session)
        session.save_file(tmp_dir() / "a.pxref")
        board_id = board_id_of(session.scene)
        subset, _warnings = extract_subset(session.scene)
        assert board_id_of(subset) is None
        decoded = scene_embed.decode(scene_embed.encode(subset), session.types)
        assert BOARD_KEY not in decoded.sections and board_id not in SceneParser().dumps(subset)
        # Dropped back onto another board, it keeps that board's id.
        target = SceneGraph(session.types)
        mine = new_board_id()
        set_board_id(target, mine)
        merge_scene(target, decoded)
        assert board_id_of(target) == mine
    finally:
        session.shutdown()


def test_import_scene_keeps_the_target_id():
    session = headless()
    try:
        _board(session, "Theirs")
        other = session.save_file(tmp_dir() / "other.pxref")
        other_id = board_id_of(session.scene)
        session.new_document()
        _board(session, "Mine")
        mine_path = session.save_file(tmp_dir() / "mine.pxref")
        mine = board_id_of(session.scene)
        roots = session.run("import_scene", str(other))
        assert roots and board_id_of(session.scene) == mine != other_id
        session.save_file()
        assert read_board_id(mine_path) == mine
    finally:
        session.shutdown()


# ---- Recovery ----------------------------------------------------------------------------------------


def test_recovery_snapshot_keeps_the_id_and_restoring_then_saving_keeps_it():
    h = make()
    try:
        recovery = h.service("recovery")
        recovery.purge_all()
        h.add_image("A", 0, 0)
        path = tmp_dir() / "rec.pxref"
        assert h.save_to(path)
        board_id = board_id_of(h.session.scene)
        assert board_id
        h.add_image("B", 50, 0)
        h.session.mark_unsaved()
        assert recovery.autosave()
        info = recovery.pending(str(path))
        assert info is not None and read_board_id(info["path"]) == board_id, "autosave copies the id"
        assert board_id_of(h.session.scene) == board_id, "autosaving never mints"
        h2 = make()
        try:
            recovery2 = h2.service("recovery")
            assert recovery2.restore(recovery2.pending(str(path)))
            assert board_id_of(h2.session.scene) == board_id
            assert h2.save_to(path)
            assert read_board_id(path) == board_id, "the restored board saved to its file keeps its id"
        finally:
            h2.close()
    finally:
        h.service("recovery").purge_all()
        h.close()
