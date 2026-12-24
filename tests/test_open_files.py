"""Opening images, movies, sequences, models and Markdown from the command line or another launch:
file.add_files, the startup and hand-over paths in pixelref.ui, and the file.importers types."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any
from unittest import mock

from harness import APP, approx, make, make_png, raises, skip, tmp_dir
from PySide6.QtCore import QMimeData, QPointF, QUrl
from PySide6.QtGui import QColor, QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QDialog, QMessageBox

from pixelref import ui as pixelref_ui
from pixelref.builtins.file import RESUME_STATE_SETTING, importing, panel
from pixelref.builtins.file.workspace import CHILD_ENV
from pixelref.builtins.movie import SUPPORTED_MOVIE_EXTS
from pixelref.plugin_api import CommandError
from pixelref.ui import single_instance

OBJ = "v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n"


class Clock:
    """Time that only moves when told to (hand-overs are grouped by how close together they are)."""

    def __init__(self, h: Any) -> None:
        self.time = 1000.0
        h.service("file_imports").now = lambda: self.time

    def later(self, seconds: float) -> None:
        self.time += seconds


def _png(folder: Path, name: str, w: int = 48, h: int = 24) -> Path:
    path = folder / name
    image = QImage(w, h, QImage.Format_RGB32)
    image.fill(QColor("#4070a0"))
    assert image.save(str(path), "PNG" if path.suffix == ".png" else "JPG")
    return path


def _frames(folder: Path, frames: range, ext: str = ".jpg", stem: str = "shot.") -> list[Path]:
    """Numbered files. The render formats are just named so: their first frame is never decoded here."""
    out = []
    for n in frames:
        path = folder / f"{stem}{n:04d}{ext}"
        if ext in (".jpg", ".png"):
            _png(folder, path.name)
        else:
            path.write_bytes(b"not really")
        out.append(path)
    return out


def _file(folder: Path, name: str, content: str | bytes = b"\0" * 32) -> Path:
    path = folder / name
    path.write_bytes(content.encode() if isinstance(content, str) else content)
    return path


def _kinds(folder: Path) -> dict[str, Path]:
    return {"image": _png(folder, "photo.png"), "movie": _file(folder, "clip.mov"),
            "model3d": _file(folder, "tri.obj", OBJ), "markdown": _file(folder, "notes.md", "# Title\n\nText\n")}


def _needs_movies() -> None:
    """The movie plugin takes no files where Qt Multimedia can't load (Linux without libva, as in CI)."""
    try:
        import PySide6.QtMultimedia  # noqa: F401
    except ImportError as exc:
        skip(f"needs Qt Multimedia: {exc}")


def _add(h: Any, *paths: Any) -> list[str]:
    names = h.run("file.add_files", [str(p) for p in paths])
    APP.processEvents()
    h.app.canvas.refresh(force=True)
    return names


def _rect(h: Any, name: str) -> Any:
    return h.app.canvas.scene_bounds([h.item(name)])


def _roots(h: Any) -> list[str]:
    return [n.name for n in h.scene.iter_nodes() if n.parent is None]


def _centre_in_view(h: Any, name: str) -> bool:
    return h.view.viewport().rect().contains(h.view.to_viewport(_rect(h, name).center()).toPoint())


class Spawned:
    """Stands in for new windows: records the files each would have been given."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, ...]] = []

    def __enter__(self) -> "Spawned":
        self._real = panel.spawn_window
        panel.spawn_window = lambda *paths: self.calls.append(paths) or True
        return self

    def __exit__(self, *_exc: Any) -> None:
        panel.spawn_window = self._real


class Answer:
    """Answers "save changes?" with a button, after running ``during`` (what happens meanwhile)."""

    def __init__(self, button: Any, during: Any = None) -> None:
        self.button, self.during = button, during

    def __enter__(self) -> "Answer":
        self._real = QMessageBox.question
        QMessageBox.question = staticmethod(self._ask)
        return self

    def _ask(self, *_args: Any, **_kw: Any) -> Any:
        during, self.during = self.during, None
        if during is not None:
            during()
        return self.button

    def __exit__(self, *_exc: Any) -> None:
        QMessageBox.question = self._real


def _drain(h: Any) -> None:
    """Let the waiting hand-overs be done."""
    queue = h.app.hand_overs
    for _ in range(500):
        if not (queue.steps or queue.scheduled):
            break
        QTest.qWait(20)
    assert not queue.steps and not queue.scheduled
    APP.processEvents()


def _board(h: Any, path: Path, item: str) -> Path:
    h.run("new_scene")
    h.run("rect.create", 0, 0, 60, 40, item)
    assert h.save_to(path)
    h.run("new_scene")
    return path


# ---- Kinds and boards --------------------------------------------------------------------------


def _new_board(h: Any) -> None:
    """An empty board, as after a start, without starting the app again for each case."""
    h.run("new_scene")
    h.view.clear_notice()
    h.service("file_imports").forget()
    assert not h.scene.nodes and not h.session.unsaved and not h.session.undo.can_undo()


def test_each_kind_starts_a_clean_untitled_board():
    _needs_movies()
    folder = tmp_dir()
    h = make()
    try:
        for kind, path in _kinds(folder).items():
            _new_board(h)
            h.view.set_camera([5000.0, 5000.0], 1.0, 0.0)
            before = h.view.camera()["zoom"]
            names = _add(h, path)
            assert len(names) == 1 and _roots(h) == names, kind
            assert h.session.scene_path is None and not h.session.unsaved, kind
            assert not h.session.undo.can_undo(), kind
            assert h.sel() == names, kind
            assert _centre_in_view(h, names[0]) and h.view.camera()["zoom"] != before, f"{kind}: framed"
            h.run("set_transform", names[0], translate=[5.0, 5.0], relative=True)
            assert h.session.unsaved, f"{kind}: a later edit counts as usual"
    finally:
        h.close()


def test_files_join_a_board_with_content_in_one_undo_step():
    _needs_movies()
    kinds = _kinds(tmp_dir())
    h = make()
    try:
        old = h.add_image("Old", 300, 0)
        h.view.set_camera([40.0, 60.0], 1.0, 0.0)
        camera = h.view.camera()
        steps = len(h.session.undo.stack)
        names = _add(h, *kinds.values())
        assert len(names) == 4 and sorted(_roots(h)) == sorted([old, *names])
        assert [h.type_of(n) for n in names] == ["image", "movie", "model3d", "annotation_markdown"]
        assert sorted(h.sel()) == sorted(names)
        assert h.view.camera() == camera, "the view stays put"
        assert len(h.session.undo.stack) == steps + 1 and h.session.unsaved
        rects = sorted((_rect(h, n) for n in names), key=lambda r: r.left())
        assert all(a.right() <= b.left() + 0.1 for a, b in zip(rects, rects[1:])), "side by side"
        assert approx((rects[0].left() + rects[-1].right()) / 2.0, h.view.center().x(), 1.5)
        assert h.app.status_text() == "Added 1 image, 1 movie, 1 3D Object, 1 markdown note"
        h.undo()
        assert _roots(h) == [old]
    finally:
        h.close()


def test_images_follow_the_embed_setting():
    folder = tmp_dir()
    path = _png(folder, "photo.png")
    h = make()
    try:
        assert h.attr(_add(h, path)[0], "asset")
        h.service("image_storage").embed_new = False
        name = _add(h, path)[0]
        assert not h.attr(name, "asset") and h.session.resolve_path(h.attr(name, "path")) == path
    finally:
        h.service("image_storage").embed_new = True
        h.close()


def test_an_editable_png_adds_its_scene():
    out = tmp_dir() / "board.png"
    h = make()
    try:
        h.run("rect.create", 0, 0, 60, 40, "Box")
        h.run("rect.create", 100, 0, 60, 40, "Box2")
        h.refresh()
        h.select([])
        h.run("export.render", str(out), embed_scene=True)
    finally:
        h.close()
    h = make()
    try:
        names = _add(h, out)
        assert sorted(names) == ["Box", "Box2"] and not h.nodes_of("image")
        assert sorted(h.sel()) == ["Box", "Box2"] and not h.session.unsaved
    finally:
        h.close()


def test_a_folder_adds_what_it_holds():
    _needs_movies()
    folder = tmp_dir()
    _kinds(folder)
    _file(folder, "readme.txt", "no")
    (folder / "inner").mkdir()
    _png(folder / "inner", "deep.png")
    h = make()
    try:
        assert len(_add(h, folder)) == 4
        empty = tmp_dir()
        with raises(CommandError):
            h.run("file.add_files", [str(empty)])
    finally:
        h.close()


def test_unsupported_files_and_disabled_plugins():
    _needs_movies()
    folder = tmp_dir()
    kinds = _kinds(folder)
    text = _file(folder, "readme.txt", "no")
    h = make()
    try:
        with raises(CommandError):
            h.run("file.add_files", [str(text), str(folder / "gone.png")])
        assert not h.scene.nodes and not h.session.unsaved
        assert len(_add(h, text, kinds["image"])) == 1
        assert "can't open readme.txt" in h.app.status_text()
        imports = h.service("file_imports")
        assert imports.accepts(kinds["movie"])
        h.session.plugins.set_enabled("movie", False)
        assert not imports.accepts(kinds["movie"])
        with raises(CommandError):
            h.run("file.add_files", [str(kinds["movie"])])
    finally:
        h.session.settings.remove("plugins/disabled")
        h.close()


def test_one_bad_file_does_not_lose_the_other_kinds():
    _needs_movies()
    folder = tmp_dir()
    h = make()
    try:
        movies = h.service("movies")
        movies.create_row = lambda *_a: (_ for _ in ()).throw(CommandError("bad movie"))
        names = _add(h, _file(folder, "clip.mov"), _png(folder, "photo.png"))
        assert [h.type_of(n) for n in names] == ["image"] and "bad movie" in h.app.status_text()
        h.run("set_attr", names[0], "opacity", 0.5)
        assert h.session.unsaved
        steps = len(h.session.undo.stack)
        with raises(CommandError):
            h.run("file.add_files", [str(folder / "clip.mov")])
        assert len(h.session.undo.stack) == steps
    finally:
        h.close()


def test_dropping_several_images_on_an_empty_board_still_adds_them_all():
    h = make()
    try:
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(str(make_png(f"drop_{c}.png", 40, 40))) for c in "abc"])
        assert len(h.drop(QPointF(0, 0), mime)) == 3
    finally:
        h.close()


# ---- Sequences -----------------------------------------------------------------------------------


def test_patterns_and_several_frames_make_one_sequence():
    folder = tmp_dir()
    files = _frames(folder, range(1, 6))
    h = make()
    try:
        for paths in ([folder / "shot.####.jpg"], [folder / "shot.%04d.jpg"], files[1:3], [folder],
                      [folder / "shot.####.jpg", files[0], folder / "shot.%04d.jpg"]):
            _new_board(h)
            names = _add(h, *paths)
            assert [h.type_of(n) for n in names] == ["sequence"], paths
            assert (h.attr(names[0], "first"), h.attr(names[0], "last")) == (1, 5), paths
            assert h.view.notice_text() is None
        with raises(CommandError):
            h.run("file.add_files", [str(folder / "other.####.jpg")])
    finally:
        h.close()


def test_one_render_frame_opens_the_whole_sequence():
    folder = tmp_dir()
    h = make()
    try:
        for ext in (".exr", ".dpx"):
            files = _frames(folder, range(1001, 1005), ext)
            _new_board(h)
            names = _add(h, files[2], _png(folder, "photo.png"))
            assert sorted(h.type_of(n) for n in names) == ["image", "sequence"], ext
            assert (h.attr(names[0], "first"), h.attr(names[0], "last")) == (1001, 1004)
            assert h.view.notice_text() is None and not h.session.unsaved
        lone = _file(tmp_dir(), "beauty.0001.exr")  # nothing beside it: a still
        _new_board(h)
        assert [h.type_of(n) for n in _add(h, lone)] == ["image"]
    finally:
        h.close()


def test_with_detection_off_frames_are_stills():
    folder = tmp_dir()
    exr = _frames(folder, range(1001, 1005), ".exr")
    jpg = _frames(folder, range(1, 4))
    h = make()
    try:
        h.run("sequence.set_detect", False)
        names = _add(h, exr[0], jpg[0], jpg[1])
        assert [h.type_of(n) for n in names] == ["image"] * 3 and h.view.notice_text() is None
        assert [h.type_of(n) for n in _add(h, folder / "shot.####.exr")] == ["sequence"], "asked for by name"
    finally:
        h.run("sequence.set_detect", True)
        h.close()


def _accept(h: Any) -> None:
    """Click the button of the notice in the corner."""
    notice = h.view._notice
    (_label, callback), = notice["actions"]
    h.view.clear_notice()
    callback()
    h.refresh()


def test_one_photo_frame_opens_as_a_still_and_offers_the_sequence():
    folder = tmp_dir()
    files = _frames(folder, range(1, 7))
    h = make()
    try:
        h.run("rect.create", 500, 0, 60, 40, "Box")
        still, = _add(h, files[2])
        assert h.type_of(still) == "image"
        assert h.view._notice["actions"][0][0] == "Open as sequence (6 frames)"
        h.run("set_transform", still, translate=[70.0, 30.0], rotate=10.0, scale=[2.0, 2.0])
        h.refresh()
        h.create("annotation_text", "Note", parent=still, text="here", translate=[4.0, 4.0])
        corners, order, steps = h.corners(still), _roots(h), len(h.session.undo.stack)
        _accept(h)
        assert not h.has(still) or h.type_of(still) == "sequence"
        sequence, = h.nodes_of("sequence")
        assert h.corners(sequence) == corners and h.parent_of("Note") == sequence
        assert _roots(h).index(sequence) == order.index(still)
        assert (h.attr(sequence, "first"), h.attr(sequence, "last")) == (1, 6) and h.sel() == [sequence]
        assert len(h.session.undo.stack) == steps + 1
        h.undo()
        assert h.type_of(still) == "image" and not h.nodes_of("sequence") and h.parent_of("Note") == still
    finally:
        h.close()


def test_accepting_the_offer_after_the_still_or_its_board_is_gone():
    files = _frames(tmp_dir(), range(1, 4))
    h = make()
    try:
        h.run("rect.create", 500, 0, 60, 40, "Box")
        still, = _add(h, files[0])
        h.run("delete", [still])
        steps = len(h.session.undo.stack)
        _accept(h)
        assert _roots(h) == ["Box"] and len(h.session.undo.stack) == steps
        assert h.app.status_text() == "The image is no longer on this board"

        _add(h, files[0])
        (_label, callback), = h.view._notice["actions"]
        h.service("file_imports")._last = float("-inf")
        h.run("new_scene")
        assert h.view.notice_text() is None, "it was about the other board"
        h.run("rect.create", 0, 0, 60, 40, files[0].stem)
        callback()
        assert not h.nodes_of("sequence") and len(h.scene.nodes) == 1
    finally:
        h.close()


def test_the_offer_leaves_a_waiting_question_alone():
    files = _frames(tmp_dir(), range(1, 4))
    h = make()
    try:
        h.app.notice("Unsaved changes to a.pxref", [("Recover", None)])
        _add(h, files[0])
        assert h.view.notice_text() == "Unsaved changes to a.pxref"
        assert h.view._toast["actions"][0][0] == "Open as sequence (3 frames)"
        h.view.clear_notice()
        clock = Clock(h)
        _add(h, files[0])
        clock.later(60)
        _add(h, files[1])
        assert h.view.notice_text() == "shot.####.jpg has 3 numbered frames", "ours is replaced, also later"
    finally:
        h.close()


# ---- Hand-overs a moment apart ---------------------------------------------------------------------


def test_files_handed_over_one_by_one_line_up():
    _needs_movies()
    folder = tmp_dir()
    h = make()
    try:
        clock = Clock(h)
        a, = _add(h, _png(folder, "a.png"))
        assert not h.session.unsaved
        clock.later(1.5)
        b, = _add(h, _png(folder, "b.png", 80, 60))
        assert h.session.unsaved and len(h.session.undo.stack) == 1, "a normal edit of the board a started"
        clock.later(1.5)
        c, = _add(h, _file(folder, "c.mov"))
        rects = [_rect(h, n) for n in (a, b, c)]
        for left, right in zip(rects, rects[1:]):
            assert approx(right.left(), left.right() + importing.GAP, 1.5)
            assert approx(right.center().y(), rects[0].center().y(), 1.5)
        clock.later(3.0)
        d, = _add(h, _png(folder, "d.png"))
        assert approx(_rect(h, d).center().x(), h.view.center().x(), 1.5), "later: the view's centre again"
        h.undo()
        h.undo()
        h.undo()
        assert _roots(h) == [a]
    finally:
        h.close()


def test_frames_handed_over_one_by_one_give_one_sequence():
    folder = tmp_dir()
    files = _frames(folder, range(1001, 1009), ".exr")
    h = make()
    try:
        clock = Clock(h)
        name, = _add(h, files[0])
        for path in files[1:]:  # longer than a burst in all, never between two
            clock.later(1.5)
            assert _add(h, path) == []
        assert _add(h, folder / "shot.%04d.exr") == []
        assert _roots(h) == [name] and not h.session.unsaved
        clock.later(5.0)
        assert len(_add(h, files[0])) == 1, "later it is asked for again"
        h.undo()
        h.run("delete", [name])
        assert len(_add(h, files[1])) == 1, "the sequence is gone: nothing to leave out"
    finally:
        h.close()


def test_photo_frames_handed_over_one_by_one_share_one_offer():
    files = _frames(tmp_dir(), range(1, 6))
    h = make()
    try:
        clock = Clock(h)
        stills = []
        for path in files[:3]:
            stills += _add(h, path)
            clock.later(0.5)
        assert [h.type_of(n) for n in stills] == ["image"] * 3
        _accept(h)
        assert len(h.nodes_of("sequence")) == 1 and not h.nodes_of("image")
        assert _add(h, files[3]) == [], "its sequence is here now"
    finally:
        h.close()


# ---- The command line and other launches -------------------------------------------------------------


def test_starting_with_files():
    _needs_movies()
    folder = tmp_dir()
    kinds = _kinds(folder)
    h = make()
    try:
        assert not pixelref_ui._open_at_start(h.app, [], False)
        assert not pixelref_ui._open_at_start(h.app, [str(folder / "gone.png")], False)
        h.run("rect.create", 0, 0, 60, 40, "Box")
        board = folder / "board.pxref"
        h.save_to(board)
        h.run("new_scene")
        assert pixelref_ui._open_at_start(h.app, [str(p) for p in kinds.values()], False)
        assert len(_roots(h)) == 4 and h.session.scene_path is None and not h.session.unsaved
        h.run("new_scene")
        with Spawned() as spawned:  # a board first, wherever it stands; the files join it
            h.run("file.set_open_pref", "new")
            assert pixelref_ui._open_at_start(h.app, [str(kinds["image"]), str(board)], False)
            APP.processEvents()
        assert h.session.scene_path == board and h.has("Box") and len(h.nodes_of("image")) == 1
        assert h.session.unsaved and spawned.calls == []
    finally:
        h.run("file.set_open_pref", "current")
        h.close()


def test_starting_with_files_after_the_session_was_restored():
    _needs_movies()
    kinds = _kinds(tmp_dir())
    args = [str(kinds["image"]), str(kinds["movie"])]
    h = make()
    try:
        h.run("rect.create", 0, 0, 60, 40, "Restored")
        with Spawned() as spawned:
            assert pixelref_ui._open_at_start(h.app, args, True)
            APP.processEvents()
            assert len(_roots(h)) == 3 and spawned.calls == []
            h.run("file.set_open_pref", "new")
            assert pixelref_ui._open_at_start(h.app, args, True)
            APP.processEvents()
            assert len(_roots(h)) == 3 and spawned.calls == [tuple(args)]
    finally:
        h.run("file.set_open_pref", "current")
        h.close()


def test_handed_over_files_follow_the_file_opening_preference():
    _needs_movies()
    folder = tmp_dir()
    kinds = _kinds(folder)
    paths = [str(p) for p in kinds.values()] + [str(_file(folder, "readme.txt", "no"))]
    h = make()
    try:
        h.run("rect.create", 0, 0, 60, 40, "Box")
        with Spawned() as spawned:
            pixelref_ui.open_forwarded(h.app, paths)
            assert len(_roots(h)) == 5 and spawned.calls == []
            h.run("file.set_open_pref", "new")
            pixelref_ui.open_forwarded(h.app, paths)
            assert len(_roots(h)) == 5 and spawned.calls == [tuple(paths[:4])], "one window for all"
            pixelref_ui.open_forwarded(h.app, paths[4:])
            assert len(spawned.calls) == 1 and "readme.txt" in h.app.status_text()
            board = folder / "board.pxref"
            h.save_to(board)
            pixelref_ui.open_forwarded(h.app, [str(board)])
            assert len(spawned.calls) == 1, "open here already: a board is never open twice"
            h.run("file.close")
            pixelref_ui.open_forwarded(h.app, [str(board)])
            assert spawned.calls[1:] == [(str(board),)], "boards too"
    finally:
        h.run("file.set_open_pref", "current")
        h.close()


def test_frames_handed_over_one_by_one_open_one_new_window():
    folder = tmp_dir()
    files = [str(p) for p in _frames(folder, range(1001, 1005), ".exr")]
    h = make()
    try:
        clock = Clock(h)
        h.run("file.set_open_pref", "new")
        with Spawned() as spawned:
            for path in files:
                pixelref_ui.open_forwarded(h.app, [path])
                clock.later(1.5)
            assert spawned.calls == [(files[0],)]
            clock.later(5.0)
            pixelref_ui.open_forwarded(h.app, [files[1]])
            assert len(spawned.calls) == 2
    finally:
        h.run("file.set_open_pref", "current")
        h.close()


def test_what_is_handed_to_a_running_pixelref():
    folder = tmp_dir()
    png = _png(folder, "a.png")
    worth = pixelref_ui._worth_forwarding
    assert worth(str(png)) and worth(str(folder)) and worth(str(folder / "shot.####.exr"))
    assert worth(str(folder / "shot.%04d.exr"))
    assert not worth("") and not worth(str(folder / "gone.png")) and not worth("--flag")
    assert not worth(str(folder / "nowhere" / "shot.####.exr"))


def test_spawn_window_takes_several_files():
    seen = []
    real = panel.subprocess.Popen
    panel.subprocess.Popen = lambda args, **_kw: seen.append(args)
    try:
        assert panel.spawn_window("a.png", "b c.mov")
    finally:
        panel.subprocess.Popen = real
    assert seen[0][1:] == ["-m", "pixelref", "a.png", "b c.mov"]


def test_importers_cover_the_types_the_plugins_read():
    _needs_movies()
    h = make()
    try:
        exts = {e for i in h.session.extensions.contributions("file.importers") for e in i.extensions()}
        assert {".png", ".exr", ".dpx", ".obj", ".md", *SUPPORTED_MOVIE_EXTS} <= exts
        assert not exts & {".pxref", ".pur"}, "those replace the board: file.openers"
    finally:
        h.close()


# ---- Dialogs, cancelled boards and the order of hand-overs ----------------------------------------------


def test_a_board_from_outside_opens_without_asking_and_the_edited_one_stays_open():
    folder = tmp_dir()
    photo = _png(folder, "photo.png")
    h = make()
    try:
        new, old = _board(h, folder / "new.pxref", "New"), _board(h, folder / "old.pxref", "Old")
        h.open(old)
        h.run("rect.create", 100, 0, 60, 40, "Edit")
        with Answer(QMessageBox.Cancel):
            pixelref_ui.open_forwarded(h.app, [str(new)])
            pixelref_ui.open_forwarded(h.app, [str(photo)])
            _drain(h)
        assert h.session.scene_path == new.resolve() and h.has("New") and len(h.nodes_of("image")) == 1
        h.run("file.switch_to", str(old))
        assert h.has("Edit") and h.session.unsaved and not h.nodes_of("image")
    finally:
        h.close()


def test_hand_overs_wait_for_an_open_dialog_in_order():
    _needs_movies()
    folder = tmp_dir()
    photo, movie = _png(folder, "photo.png"), _file(folder, "clip.mov")
    h = make()
    try:
        board = _board(h, folder / "board.pxref", "Box")
        dialog = QDialog(h.window)
        dialog.setModal(True)
        dialog.show()
        for paths in ([board, photo], [movie]):
            pixelref_ui.open_forwarded(h.app, [str(p) for p in paths])
        QTest.qWait(pixelref_ui.MODAL_POLL_MS * 2 + 50)
        assert not h.scene.nodes and h.session.scene_path is None
        dialog.close()
        _drain(h)
        assert h.session.scene_path == board and h.session.undo.stack.labels() == ["Open files"] * 2
        assert len(h.nodes_of("image")) == len(h.nodes_of("movie")) == 1
    finally:
        h.close()


def test_waiting_hand_overs_are_dropped_when_the_app_closes():
    photo = _png(tmp_dir(), "photo.png")
    h = make()
    dialog = QDialog()
    try:
        dialog.setModal(True)
        dialog.show()
        pixelref_ui.open_forwarded(h.app, [str(photo)])
        queue = h.app.hand_overs
        assert len(queue.steps) == 1
        h.close()
        dialog.close()
        QTest.qWait(pixelref_ui.MODAL_POLL_MS + 100)
        assert not queue.steps and not queue.scheduled and not h.scene.nodes
    finally:
        dialog.close()
        h.close()


def test_a_hand_over_right_after_the_start_waits_for_the_files_of_the_start():
    folder = tmp_dir()
    photo = _png(folder, "photo.png")
    h = make()
    try:
        second, first = _board(h, folder / "second.pxref", "B"), _board(h, folder / "first.pxref", "A")
        with Answer(QMessageBox.Save):
            assert pixelref_ui._open_at_start(h.app, [str(first), str(photo)], False)
            pixelref_ui.open_forwarded(h.app, [str(second)])
            _drain(h)
        assert h.session.scene_path == second.resolve() and not h.nodes_of("image")
        h.run("file.switch_to", str(first))
        assert len(h.nodes_of("image")) == 1, "the photo is on the board it was started with"
    finally:
        h.close()


def test_files_stay_out_when_their_board_failed():
    folder = tmp_dir()
    photo = str(_png(folder, "photo.png"))
    h = make()
    try:
        bad = str(_file(folder, "bad.pxref", "not a board"))
        h.run("rect.create", 0, 0, 60, 40, "Mine")
        with mock.patch.object(QMessageBox, "critical") as told:
            assert pixelref_ui._open_at_start(h.app, [bad, photo], False)
        assert told.call_count == 1
        APP.processEvents()
        assert _roots(h) == ["Mine"] and "bad.pxref wasn't opened" in h.app.status_text()
    finally:
        h.close()


# ---- Session Resume after a quick look --------------------------------------------------------------------


def _quick_look(h: Any, path: Path) -> None:
    h.service("recovery").resume()
    assert pixelref_ui._open_at_start(h.app, [str(path)], False)
    APP.processEvents()
    assert not h.session.unsaved


def _resumed(h: Any) -> Any:
    h.service("recovery").resume_enabled = True
    return h


def _reset_resume(h: Any) -> None:
    h.service("recovery").purge_all()
    settings = h.service("recovery").ui.settings
    for key in (RESUME_STATE_SETTING, "workspace_manifest", "session_resume"):
        settings.remove(key)
    settings.setValue("workspace_restore", "empty")  # the tests' baseline


def test_a_quick_look_comes_back_at_the_next_launch():
    photo = _png(tmp_dir(), "photo.png")
    h = _resumed(make())
    h2 = None
    try:
        _quick_look(h, photo)
        assert h.app.request_close()
        h2 = make()
        assert h2.service("recovery").resume()
        h2.refresh()
        assert len(h2.nodes_of("image")) == 1 and h2.session.scene_path is None
        assert not h2.session.unsaved, "there is still nothing to save"
        assert h2.app.request_close()
        h2 = make()
        assert h2.service("recovery").resume() and len(h2.nodes_of("image")) == 1, "and again"
        h2.run("set_transform", h2.nodes_of("image")[0], translate=[5.0, 5.0], relative=True)
        assert h2.session.unsaved
    finally:
        _reset_resume(h2 or h)
        h.close()
        if h2 is not None:
            h2.close()


def test_a_quick_look_in_a_new_window_leaves_the_main_windows_session_alone():
    folder = tmp_dir()
    photo = _png(folder, "photo.png")
    h = _resumed(make())
    h2 = None
    try:
        h.service("recovery").resume()
        h.run("rect.create", 0, 0, 60, 40, "Box")
        h.save_to(folder / "board.pxref")
        os.environ[CHILD_ENV] = "1"
        child = make()
        try:
            _quick_look(child, photo)
            assert child.app.request_close()
        finally:
            child.close()
            os.environ.pop(CHILD_ENV, None)
        assert not h.service("files").closed_boards(), "it was only looked at: nothing is kept"
        assert h.app.request_close()
        h2 = make()
        assert h2.service("recovery").resume(), "the main window's board comes back"
        assert h2.session.scene_path.resolve() == (folder / "board.pxref").resolve()
    finally:
        os.environ.pop(CHILD_ENV, None)
        _reset_resume(h2 or h)
        h.close()
        if h2 is not None:
            h2.close()


# ---- Other details --------------------------------------------------------------------------------------


def test_the_standalone_executable_gets_only_the_files():
    seen = []
    real = panel.subprocess.Popen
    panel.subprocess.Popen = lambda args, **_kw: seen.append(args)
    sys.frozen = True
    try:
        panel.spawn_window("a.png")
    finally:
        del sys.frozen
        panel.subprocess.Popen = real
    assert seen == [[sys.executable, "a.png"]]


def test_thousands_of_frames_list_their_folder_once():
    folder = tmp_dir()
    files = []
    for n in range(1001, 1301):
        files.append(folder / f"shot.{n}.exr")
        files.append(folder / f"photo{n}_{n % 7}.jpg")
    for path in files:
        path.touch()
    h = make()
    listed = []
    listdir, scan = os.listdir, importing.seqscan.scan
    try:
        imports = h.service("file_imports")
        os.listdir = lambda *a: listed.append(a) or listdir(*a)
        importing.seqscan.scan = lambda p: listed.append(p) or scan(p)
        for call in (lambda: imports.classify(files), lambda: imports.for_new_window([str(p) for p in files])):
            listed.clear()
            assert call()
            assert len(listed) <= 2, len(listed)
        assert len(imports.for_new_window([str(p) for p in files])) == 300, "the sequence has its window"
    finally:
        os.listdir, importing.seqscan.scan = listdir, scan
        h.close()


def test_the_listing_finds_the_frames_a_scan_finds():
    folder = tmp_dir()
    for name in ("a.0998.png", "a.1000.png", "A.1001.PNG", "a.10000.png", "f8.png", "f9.png", "f10.png", "f010.png",
                 "v1.0001.png", "still.png"):
        (folder / name).touch()
    disk = importing.Disk()
    for pattern in ("a.####.png", "a.#.png", "f#.png", "f###.png", "v1.####.png", "v#.png", "a.1###.png"):
        path = str(folder / pattern)
        assert disk.scan(path) == importing.seqscan.scan(path), pattern


def test_files_are_handed_over_under_the_name_they_were_given():
    folder = tmp_dir()
    _png(folder, "photo.png").rename(folder / "abc123")
    link = folder / "link.png"
    try:
        link.symlink_to(folder / "abc123")
    except OSError:
        skip("no right to make symbolic links on this Windows")
    sent = []
    names = ("_send_unix", "_send_pipe")
    real = [getattr(single_instance, n) for n in names]
    try:
        for name in names:
            setattr(single_instance, name, lambda _address, payload, *_a: sent.extend(single_instance.decode(payload)))
        os.chdir(folder)
        assert single_instance.forward(["link.png"])
    finally:
        for name, fn in zip(names, real):
            setattr(single_instance, name, fn)
    assert len(sent) == 1 and Path(sent[0]).name == "link.png" and os.path.isabs(sent[0])


def test_a_version_number_is_not_a_frame_number():
    folder = tmp_dir()
    for stem in ("comp_v", "V", "shot_v003.1", "rev"):
        _frames(folder, range(1, 4), ".exr", stem)
    h = make()
    try:
        for name, kind in (("comp_v0003.exr", "image"), ("V0001.exr", "image"), ("shot_v003.10002.exr", "sequence"),
                           ("rev0001.exr", "sequence")):
            h.run("new_scene")
            h.view.clear_notice()
            assert [h.type_of(n) for n in _add(h, folder / name)] == [kind], name
            assert (h.view.notice_text() is not None) == (kind == "image"), name
        h.run("new_scene")
        _add(h, folder / "comp_v0003.exr")
        _accept(h)
        assert len(h.nodes_of("sequence")) == 1
        h.run("new_scene")
        names = _add(h, folder / "comp_v0001.exr", folder / "comp_v0002.exr")
        assert [h.type_of(n) for n in names] == ["sequence"], "several at once: as a drop does"
    finally:
        h.close()
