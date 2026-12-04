"""Pose history: each item remembers the poses it left; the trail of ghosts restores them."""

from __future__ import annotations

import tempfile
from pathlib import Path

from harness import approx, make
from PySide6.QtCore import QPoint, Qt


def poses(h, name: str = "Img") -> list[dict]:
    return h.run("pose_history.get", name)


def translates(h, name: str = "Img") -> list:
    return [entry["pose"]["translate"] for entry in poses(h, name)]


def test_moves_log_the_pose_they_left_newest_first():
    h = make()
    try:
        h.add_image("Img", 0, 0, w=100, h=50)
        h.select(["Img"])
        assert poses(h) == []
        h.drag(h.vp(50, 25), h.vp(110, 25))
        h.drag(h.vp(110, 25), h.vp(110, 85))
        assert h.attr("Img", "translate") == [60, 60], h.attr("Img", "translate")
        assert translates(h) == [[60, 0], [0, 0]], translates(h)
        assert poses(h)[0]["label"] == "Move"
    finally:
        h.close()


def test_rotate_flip_and_a_nudge_burst_add_one_pose_each():
    h = make()
    try:
        h.add_image("Img", 0, 0, w=100, h=50)
        h.select(["Img"])
        h.trigger("transform.rotate_cw")
        h.trigger("transform.flip_h")
        for _ in range(4):
            h.trigger("transform.nudge_right")
        h.end_coalesced()
        entries = poses(h)
        assert len(entries) == 3, entries
        assert entries[2]["pose"].get("rotate", 0) == 0  # the first one: before the rotation
        assert approx(entries[1]["pose"]["rotate"], 90, 0.01)
    finally:
        h.close()


def test_undo_and_redo_leave_the_history_alone():
    h = make()
    try:
        h.add_image("Img", 0, 0, w=100, h=50)
        h.select(["Img"])
        h.drag(h.vp(50, 25), h.vp(110, 25))
        h.undo()
        assert h.attr("Img", "translate") == [0, 0]
        assert translates(h) == [[0, 0]]
        h.redo()
        assert translates(h) == [[0, 0]]
        # After an undo the next change logs the pose it really left.
        h.undo()
        h.trigger("transform.rotate_cw")
        assert len(poses(h)) == 2 and poses(h)[0]["pose"]["translate"] == [0, 0]
    finally:
        h.close()


def test_restoring_is_one_undo_step_and_logs_the_pose_left():
    h = make()
    try:
        h.add_image("Img", 0, 0, w=100, h=50)
        h.select(["Img"])
        h.drag(h.vp(50, 25), h.vp(110, 25))   # 0,0 -> 60,0
        h.drag(h.vp(110, 25), h.vp(110, 85))  # 60,0 -> 60,60
        h.run("pose_history.restore", "Img", 1)  # back to 0,0
        assert h.attr("Img", "translate") == [0, 0]
        assert h.undo_label() == "Restore pose"
        assert translates(h) == [[60, 60], [60, 0]], translates(h)
        h.undo()
        assert h.attr("Img", "translate") == [60, 60]
    finally:
        h.close()


def test_history_is_saved_and_survives_a_rename():
    h = make()
    try:
        h.add_image("Img", 0, 0, w=100, h=50)
        h.add_image("Gone", 300, 0, w=50, h=50)
        h.select(["Img"])
        h.drag(h.vp(50, 25), h.vp(110, 25))
        h.select(["Gone"])
        h.trigger("transform.rotate_cw")
        h.run("rename", "Img", "Renamed")
        h.run("delete", ["Gone"])
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "board.pxref"
            assert h.save_to(path)
            items = h.saved_json(path)["plugins"]["pose_history"]["items"]
            assert len(items) == 1, items  # the deleted node's history is dropped
            h.run("new_scene")
            assert not h.has("Renamed")
            assert h.open(path)
        assert translates(h, "Renamed") == [[0, 0]]
    finally:
        h.close()


def test_the_trail_shows_and_a_click_on_a_ghost_restores():
    h = make()
    try:
        h.add_image("Img", 0, 0, w=100, h=50)
        h.select(["Img"])
        h.drag(h.vp(50, 25), h.vp(250, 25))  # 0,0 -> 200,0
        assert h.trigger("pose_history.toggle") is not False
        h.grab()  # painting the ghosts, badges and path
        h.mouse("move", h.vp(20, 10), buttons=Qt.NoButton)  # over the ghost, away from its badge
        h.grab()  # with the hover label
        h.click(h.vp(20, 10))
        assert h.attr("Img", "translate") == [0, 0], h.attr("Img", "translate")
        assert h.sel() == ["Img"]
        assert translates(h) == [[200, 0]]
        h.key(Qt.Key_Escape)
        h.click(h.vp(250, 25))  # the trail is hidden: a click there doesn't restore
        assert h.attr("Img", "translate") == [0, 0]
    finally:
        h.close()


def test_a_click_on_the_item_itself_is_not_taken_by_a_ghost():
    h = make()
    try:
        h.add_image("Img", 0, 0, w=100, h=50)
        h.select(["Img"])
        h.drag(h.vp(50, 25), h.vp(80, 25))  # overlaps where it was
        h.trigger("pose_history.toggle")
        h.drag(h.vp(90, 40), h.vp(90, 140))  # inside both the item and the ghost: moves the item
        assert h.attr("Img", "translate") == [30, 100], h.attr("Img", "translate")
    finally:
        h.close()


def test_the_inspector_lists_poses():
    h = make()
    try:
        h.add_image("Img", 0, 0, w=100, h=50)
        h.select(["Img"])
        h.drag(h.vp(50, 25), h.vp(110, 25))
        h.refresh()
        section = h.section("pose_history")
        assert section is not None and section.rows_layout.count() == 1
    finally:
        h.close()


def test_alt_z_toggles_the_trail_and_badges_that_share_a_centre_spread_out():
    h = make()
    try:
        h.add_image("Img", 0, 0, w=100, h=50)
        h.select(["Img"])
        h.trigger("transform.rotate_cw")
        h.trigger("transform.rotate_cw")  # two poses rotated about the same centre
        h.key(Qt.Key_Z, Qt.AltModifier)
        assert "Pose history" in h.app.status_text(), h.app.status_text()
        h.grab()
        # Badge 1 sits on the shared centre, badge 2 just to its right: it restores the unrotated pose.
        h.click(h.vp(50, 25) + QPoint(21, 0))
        assert approx(h.attr("Img", "rotate") or 0.0, 0.0, 0.01), h.attr("Img", "rotate")
        h.key(Qt.Key_Z, Qt.AltModifier)  # hidden again
        assert not h.app.actions.specs["pose_history.toggle"].checked()
    finally:
        h.close()
