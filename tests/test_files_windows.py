"""Several windows and the switcher: one board is only ever open in one window, boards move between
windows with their unsaved changes, and the windows of a session come back together."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from unittest import mock

from harness import APP, make, tmp_dir
from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

import pixelref.builtins.file as file_plugin
from pixelref.builtins.file import panel as panel_module
from pixelref.builtins.file import windows as win
from pixelref.builtins.file import workspace as ws
from test_workspace import _board, _boards, _clear, _closed, _current, _dirty


def _folder() -> Path:
    return file_plugin.RecoveryService.recovery_dir() / "windows"


def _window(child: bool = False, record: str = ""):
    """A pixelRef window as the program starts it."""
    if child:
        os.environ[ws.CHILD_ENV] = "1"
    if record:
        os.environ[win.ID_ENV] = record
    try:
        h = make()
        h.service("recovery").resume_enabled = True
        h.service("recovery").resume()
        return h
    finally:
        os.environ.pop(ws.CHILD_ENV, None)
        os.environ.pop(win.ID_ENV, None)


def _drain(*_harnesses) -> None:
    for _ in range(6):
        APP.processEvents()


class Session:
    """The windows of one test; windows started by the program are made in this process."""

    def __init__(self) -> None:
        self.open: list = []
        self.started: list[str] = []

    def __enter__(self) -> "Session":
        _clear()
        for leftover in _folder().glob("*.json"):
            leftover.unlink()
        self.real = panel_module.spawn_board_window
        panel_module.spawn_board_window = lambda window_id: self.started.append(window_id) or True
        return self

    def window(self, **options):
        h = _window(**options)
        self.open.append(h)
        return h

    def show_started(self):
        """The window the program asked for last."""
        return self.window(child=True, record=self.started.pop())

    def __exit__(self, *_exc) -> None:
        panel_module.spawn_board_window = self.real
        for h in reversed(self.open):
            _clear(h)
            h.close()
        _clear()


def _two(session, names=("a", "b", "c")):
    """The first window with boards a and b, a second one with c. b is current in the first."""
    folder = tmp_dir()
    h = session.window()
    paths = [_board(h, folder, n) for n in names]
    h.run("file.open_in_new_window", paths[-1])
    h2 = session.show_started()
    h.run("file.switch_to", paths[-2])
    return h, h2, paths


# ---- records ----------------------------------------------------------------------------------------


def test_a_windows_record_is_validated_and_a_bad_board_is_left_out():
    good = {"version": 1, "id": "x", "pid": 5, "boards": [{"path": "/a.pxref", "used": 3}, {"path": 7}, "no"],
            "active": "/gone.pxref", "geometry": [1, 2, "3", 4]}
    record = win.parse_record(good)
    assert [b["path"] for b in record["boards"]] == ["/a.pxref"] and record["boards"][0]["name"] == "a"
    assert record["active"] is None and record["geometry"] is None and not record["main"]
    for bad in (None, [], {}, {"version": 2, "id": "x"}, {"version": 1, "id": 4}):
        assert win.parse_record(bad) is None


def test_a_window_that_never_came_up_counts_as_gone_after_a_while():
    registry = win.WindowRegistry(tmp_dir() / "windows", "me", lambda _pid, _token: True)
    window_id = registry.create([{"path": "/a.pxref"}], "/a.pxref")
    assert [r["id"] for r in registry.others()] == [window_id] and not registry.gone()
    record = json.loads(registry.file(window_id).read_text(encoding="utf-8"))
    record["started"] = time.time_ns() - int((win.STARTING_S + 1) * 1e9)
    win.write_json(registry.file(window_id), record)
    assert not registry.others() and [r["id"] for r in registry.gone()] == [window_id]


def test_a_reused_process_number_is_not_mistaken_for_a_window():
    registry = win.WindowRegistry(tmp_dir() / "windows", "me", lambda _pid, _token: True)
    registry.mark_starting({"id": "ghost", "boards": [{"path": "/a.pxref"}], "active": None})
    record = {**json.loads(registry.file("ghost").read_text(encoding="utf-8")), "pid": 4}
    win.write_json(registry.file("ghost"), record)
    assert not registry.others(), "the process runs, but nobody answers as that window"


# ---- moving boards ----------------------------------------------------------------------------------


def test_open_in_new_window_moves_the_board_with_its_unsaved_changes():
    with Session() as session:
        folder = tmp_dir()
        h = session.window()
        a, b = _board(h, folder, "a"), _board(h, folder, "b")
        _dirty(h, a)
        assert h.run("file.open_in_new_window")
        assert h.service("files").open_files_list() == [b] and _current(h) == b, "gone from here"
        assert not h.service("files").closed_boards(), "on its way, not closed"
        h2 = session.show_started()
        assert _current(h2) == a and h2.session.unsaved and len(h2.nodes_of("image")) == 2
        assert Path(a).read_text(encoding="utf-8").count('"edit"') == 0, "and the file is untouched"
        assert not h.run("file.open_in_new_window"), "the only board of a window needs no other window"
        assert not session.started


def test_a_board_open_in_another_window_is_shown_there_and_never_opened_twice():
    with Session() as session:
        h, h2, (a, b, c) = _two(session)
        _board(h2, tmp_dir(), "d")
        assert _current(h2) != c
        for command in ("file.open_path", "file.switch_to", "file.reopen"):
            h2.run("file.cycle")
            assert not h.run(command, c)
            _drain()
            assert c not in h.service("files").open_files_list() and _current(h2) == c, command
        assert "another window" in h.app.status_text()


def test_saving_over_a_board_that_is_open_elsewhere_is_refused():
    with Session() as session:
        h, h2, (a, b, c) = _two(session)
        before = Path(c).read_bytes()
        try:
            h.run("file.save_to", c, interactive=False)
            raise AssertionError("it was saved")
        except AssertionError:
            raise
        except Exception as exc:  # noqa: BLE001  (a command error wrapping the refusal)
            assert "another board" in str(exc)
        assert Path(c).read_bytes() == before


def test_boards_move_between_windows_both_ways():
    with Session() as session:
        h, h2, (a, b, c) = _two(session)
        _dirty(h, a)
        window2 = h2.service("files").windows.id
        assert h.run("file.move_to_window", a, window2)
        _drain()
        assert h.service("files").open_files_list() == [b] and _current(h2) == a and h2.session.unsaved
        assert h.service("files").windows.bring_here(a)
        _drain()
        assert _current(h) == a and h.session.unsaved and len(h.nodes_of("image")) == 2
        assert h2.service("files").open_files_list() == [c] and not h.service("files").closed_boards()


def test_an_untitled_board_moves_to_a_new_window():
    with Session() as session:
        h = session.window()
        a = _board(h, tmp_dir(), "a")
        h.run("file.new")
        h.add_image("draft", 0, 0)
        h.session.mark_unsaved()
        assert h.run("file.open_in_new_window")
        h2 = session.show_started()
        assert h2.session.scene_path is None and len(h2.nodes_of("image")) == 1 and h2.session.unsaved
        assert [x["name"] for x in _boards(h2)] == ["Untitled"] and [x["path"] for x in _boards(h)] == [a]


# ---- closing windows, and coming back ----------------------------------------------------------------


def test_closing_one_window_of_several_puts_its_boards_in_the_closed_list():
    with Session() as session:
        h, h2, (a, b, c) = _two(session)
        h2.add_image("edit", 5, 5)
        h2.session.mark_unsaved()
        assert h2.app.request_close()
        assert _closed(h) == {c: True} and not h.service("files").windows.others()
        assert h.app.request_close()
        h3 = session.window()
        assert h3.service("files").open_files_list() == [a, b] and not session.started, "that window doesn't return"
        h3.run("file.reopen", c)
        assert h3.session.unsaved and len(h3.nodes_of("image")) == 2


def test_quit_all_closes_every_window_and_the_next_launch_brings_them_back():
    with Session() as session:
        h, h2, (a, b, c) = _two(session)
        h2.add_image("edit", 5, 5)
        h2.session.mark_unsaved()
        _dirty(h, a)
        h2.window.setGeometry(140, 130, 1300, 700)
        assert h.run("file.quit_all")
        _drain()
        assert h.app.closed and h2.app.closed
        h3 = session.window()
        assert h3.service("files").open_files_list() == [a, b] and _current(h3) == a and h3.session.unsaved
        assert not h3.service("files").closed_boards() and len(session.started) == 1
        assert h3.app.active_view().notice_text() is None, "nothing to answer"
        h4 = session.show_started()
        assert _current(h4) == c and h4.session.unsaved and len(h4.nodes_of("image")) == 2
        assert h4.window.geometry().getRect() == (140, 130, 1300, 700), "in its place"


def test_the_first_window_can_be_closed_and_the_other_one_takes_over():
    with Session() as session:
        h, h2, (a, b, c) = _two(session)
        assert h.app.request_close()
        assert _closed(h2) == {a: False, b: False}
        h2.service("files").windows.check()
        assert h2.app.request_close()
        h3 = session.window()
        assert h3.service("files").open_files_list() == [c] and _current(h3) == c and not session.started


def test_a_crashed_window_loses_nothing():
    with Session() as session:
        h, h2, (a, b, c) = _two(session)
        h2.add_image("edit", 5, 5)
        h2.session.mark_unsaved()
        assert h2.service("recovery").autosave()
        token = h2.service("recovery").token
        h.service("recovery").store.alive = lambda _pid, other: other != token  # h2's process is gone
        h.service("files").windows.check()
        assert _closed(h) == {c: True}, "while the first window runs: its boards are in the Closed list"
        assert "closed unexpectedly" in h.app.active_view()._toast["text"]


def test_after_a_crash_of_everything_the_other_window_comes_back_without_being_offered():
    with Session() as session:
        h, h2, (a, b, c) = _two(session)
        h2.add_image("edit", 5, 5)
        h2.session.mark_unsaved()
        assert h2.service("recovery").autosave()
        for old in (h, h2):  # both processes end here: nothing they do later may count
            old.service("files").windows.leave(keep_record=True)
            record = _folder() / f"{old.service('files').windows.id}.json"
            win.write_json(record, {**win.read_json(record), "quit": False})
            file_plugin.rs.unregister_owner(old.service("recovery").token)
        (file_plugin.RecoveryService.recovery_dir() / "workspace.lock").unlink(missing_ok=True)
        h3 = session.window()
        assert not h3.service("recovery").offer(), "c belongs to the window that comes back"
        h4 = session.show_started()
        assert _current(h4) == c and h4.session.unsaved


# ---- the Files panel -----------------------------------------------------------------------------------


def test_the_panel_marks_unsaved_boards_and_keeps_the_marks_when_the_list_changes():
    h = make()
    try:
        _clear(h)
        folder = tmp_dir()
        h.service("files").restore_workspace()
        a, b = _board(h, folder, "a"), _board(h, folder, "b")
        panel = h.service("files_panel").panels[0]
        _dirty(h, a)
        row = next(r for r in panel.rows if r.path == a)
        assert row.active and row.unsaved and panel_module.ACCENT in row.styleSheet(), "both can be seen"
        h.run("file.switch_to", b)
        c = _board(h, folder, "c")  # rebuilds the list
        marks = {r.path: r.unsaved for r in panel.rows}
        assert marks == {a: True, b: False, c: False} and panel.save_all.text() == "Save All (1)"
        h.run("file.close", a)
        assert [r.path for r in panel.closed_rows] == [a] and panel.closed_rows[0].unsaved
        assert "CLOSED" in panel.headers[-1].text() and "1 unsaved" in panel.headers[-1].text()
        panel.toggle_closed()
        assert not panel.closed_rows
        panel.toggle_closed()
        panel.closed_rows[0].clicked.emit(a, None)
        _drain()
        assert _current(h) == a and h.session.unsaved
    finally:
        _clear(h)
        h.close()


def test_the_panel_lists_the_other_windows_and_follows_them():
    with Session() as session:
        h, h2, (a, b, c) = _two(session)
        h.service("files").windows.check()
        panel = h.service("files_panel").panels[0]
        assert [r.path for r in panel.other_rows] == [c] and "WINDOW 2" in [x.text().split(" \u00b7")[0]
                                                                             for x in panel.headers]
        h2.add_image("edit", 5, 5)
        h2.session.mark_unsaved()
        h2.service("files").windows.publish()
        h.service("files").windows.check()
        assert panel.other_rows[0].unsaved
        texts = [x.text() for x in panel.other_rows[0].build_menu().actions()]
        assert texts[:2] == ["Show in Its Window", "Move to This Window"]
        moves = next(x for x in panel.rows[0].build_menu().actions() if x.text() == "Move to Window")
        assert [x.text() for x in moves.menu().actions()] == ["Window 2"]


# ---- the switcher ---------------------------------------------------------------------------------------


def _switcher(h):
    return h.service("board_switcher").current()


def test_the_switcher_goes_back_to_the_last_board_and_steps_on():
    h = make()
    try:
        _clear(h)
        folder = tmp_dir()
        a, b, c = (_board(h, folder, n) for n in "abc")
        h.run("file.switch_to", a)
        h.run("file.switcher")
        popup = _switcher(h)
        assert [x["path"] for x in popup.boards] == [a, c, b], "last used first"
        assert popup.index == 1
        popup.accept()
        _drain()
        assert _current(h) == c and _switcher(h) is None
        h.run("file.switcher")
        h.run("file.switcher")  # Ctrl+Tab again while it is open
        assert _switcher(h).index == 2
        QTest.keyClick(_switcher(h), Qt.Key_Escape)
        _drain()
        assert _current(h) == c and _switcher(h) is None, "Escape changes nothing"
        h.run("file.switcher", -1)
        assert _switcher(h).index == 2, "backwards: the one not used for longest"
        QTest.keyClick(_switcher(h), Qt.Key_Tab, Qt.ControlModifier)
        assert _switcher(h).index == 0
        QTest.keyClick(_switcher(h), Qt.Key_Backtab, Qt.ControlModifier | Qt.ShiftModifier)
        assert _switcher(h).index == 2
        QTest.keyClick(_switcher(h), Qt.Key_Return)
        _drain()
        assert _current(h) == b
    finally:
        _clear(h)
        h.close()


def test_letting_go_of_ctrl_switches_and_a_click_chooses():
    h = make()
    try:
        _clear(h)
        folder = tmp_dir()
        a, b = _board(h, folder, "a"), _board(h, folder, "b")
        h.run("file.switcher")
        popup = _switcher(h)
        popup.held = True
        popup.keyReleaseEvent(QKeyEvent(QEvent.KeyRelease, Qt.Key_Control, Qt.NoModifier))
        _drain()
        assert _current(h) == a
        h.run("file.switcher")
        popup = _switcher(h)
        popup.grab()  # paints without a fault
        QTest.mouseClick(popup, Qt.LeftButton, Qt.NoModifier, QPointF(popup.cards[1].center()).toPoint())
        _drain()
        assert _current(h) == b
    finally:
        _clear(h)
        h.close()


def test_a_quick_ctrl_tab_goes_to_the_board_before_and_does_not_stay_open():
    h = make()
    try:
        _clear(h)
        folder = tmp_dir()
        a, b = _board(h, folder, "a"), _board(h, folder, "b")
        h.window.show()
        h.view.setFocus()
        _drain()
        # Ctrl is up again before the pop-up first looks (the offscreen platform would go on saying it is held).
        with mock.patch.object(QApplication, "queryKeyboardModifiers", return_value=Qt.NoModifier):
            for expected in (a, b):
                QTest.keyClick(h.view, Qt.Key_Tab, Qt.ControlModifier)
                deadline = time.monotonic() + 3
                while (_switcher(h) is not None or _current(h) != expected) and time.monotonic() < deadline:
                    QTest.qWait(20)
                assert _switcher(h) is None and _current(h) == expected
    finally:
        _clear(h)
        h.close()


def test_a_full_disk_while_reopening_loses_nothing():
    h = make()
    real = file_plugin.write_json
    try:
        _clear(h)
        folder = tmp_dir()
        a, _b = _board(h, folder, "a"), _board(h, folder, "b")
        _dirty(h, a)
        h.run("file.close", a)

        file_plugin.write_json = lambda *_args: False  # what it answers on a full disk
        assert h.run("file.reopen", a)
        assert h.session.unsaved and len(h.nodes_of("image")) == 2, "with the changes, not the saved version"
        assert h.service("recovery").snapshot_of(a) is not None
    finally:
        file_plugin.write_json = real
        _clear(h)
        h.close()


def test_the_switcher_reaches_boards_of_other_windows():
    with Session() as session:
        h, h2, (a, b, c) = _two(session)
        _board(h2, tmp_dir(), "d")
        h.run("file.switcher")
        popup = _switcher(h)
        assert [title for title, _boards_ in popup.groups] == ["This window", "Window 2"]
        popup.index = [x["path"] for x in popup.boards].index(c)
        popup.accept()
        _drain()
        assert _current(h2) == c and _current(h) == b
