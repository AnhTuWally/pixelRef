"""Moving the selection: Shift locks the move to one axis."""

from __future__ import annotations

from harness import approx, make
from PySide6.QtCore import QPoint, Qt

SHIFT = Qt.ShiftModifier


def drag(h, start: QPoint, end: QPoint, mods=None, steps: int = 6) -> None:
    """Press without modifiers (Shift+click toggles the selection), then move with *mods* per step."""
    h.mouse("press", start)
    for i in range(1, steps + 1):
        point = start + (end - start) * (i / steps)
        m = mods[i - 1] if isinstance(mods, list) else (mods or Qt.NoModifier)
        h.mouse("move", point, buttons=Qt.LeftButton, modifiers=m)
    h.mouse("release", end)


def snap_on(h, on: bool = True) -> None:
    h.run("snap.set_enabled", on)
    h.run("canvas_background.set", grid_size=64)


def test_shift_locks_to_the_axis_you_moved_further():
    h = make()
    try:
        h.add_image("Img", 0, 0, w=100, h=50)
        h.select(["Img"])
        drag(h, h.vp(50, 25), h.vp(110, 45), SHIFT)  # +60, +20: horizontal
        assert h.attr("Img", "translate") == [60, 0], h.attr("Img", "translate")
        assert h.undo_label() == "Move"
        drag(h, h.vp(110, 25), h.vp(120, 75), SHIFT)  # +10, +50: vertical
        assert h.attr("Img", "translate") == [60, 50], h.attr("Img", "translate")
        h.undo()
        assert h.attr("Img", "translate") == [60, 0]
        assert h.session.selection.names == ["Img"]  # Shift on the moves never toggled the selection
    finally:
        h.close()


def test_shift_partway_through_a_drag_takes_over_without_a_jump():
    h = make()
    try:
        h.add_image("Img", 0, 0, w=100, h=50)
        h.select(["Img"])
        free = Qt.NoModifier
        drag(h, h.vp(50, 25), h.vp(110, 45), [free, free, free, SHIFT, SHIFT, SHIFT])
        assert h.attr("Img", "translate") == [60, 0], h.attr("Img", "translate")
        # Letting go of Shift goes back to a free move from the same drag.
        drag(h, h.vp(110, 25), h.vp(150, 35), [SHIFT, SHIFT, SHIFT, free, free, free])
        moved = h.attr("Img", "translate")
        assert approx(moved[0], 100, 1.0) and approx(moved[1], 10, 1.0), moved
    finally:
        h.close()


def test_axis_lock_with_snapping_keeps_the_other_axis():
    h = make()
    try:
        h.add_image("Img", 0, 0, w=100, h=50)
        snap_on(h)
        h.select(["Img"])
        drag(h, h.vp(50, 25), h.vp(110, 60), SHIFT)  # +60, +35: horizontal, and the left edge snaps to 64
        assert h.attr("Img", "translate") == [64, 0], h.attr("Img", "translate")
    finally:
        snap_on(h, False)
        h.close()


def test_plain_drag_moves_freely():
    h = make()
    try:
        h.add_image("Img", 0, 0, w=100, h=50)
        h.select(["Img"])
        drag(h, h.vp(50, 25), h.vp(110, 45))
        moved = h.attr("Img", "translate")
        assert approx(moved[0], 60, 1.0) and approx(moved[1], 20, 1.0), moved
    finally:
        h.close()


def test_a_ghost_outline_shows_where_the_selection_started():
    h = make()
    try:
        h.add_image("Img", 0, 0, w=100, h=50)
        h.select(["Img"])
        h.drag(h.vp(50, 25), h.vp(110, 85), release=False)
        tool = h.app.tools.active
        ghost = tool.op["ghost"].boundingRect()
        assert approx(ghost.left(), 0, 0.01) and approx(ghost.top(), 0, 0.01), ghost
        assert approx(ghost.width(), 100, 0.01) and approx(ghost.height(), 50, 0.01), ghost
        h.grab()  # painting the ghost mid-move
        h.mouse("release", h.vp(110, 85))
        assert tool.op is None and h.attr("Img", "translate") == [60, 60]
    finally:
        h.close()


def test_a_wobble_while_clicking_does_not_move():
    h = make()
    try:
        h.add_image("Img", 0, 0, w=100, h=50)
        h.select(["Img"])
        before = h.undo_label()
        drag(h, h.vp(50, 25), h.vp(53, 27), steps=3)  # a few pixels: inside the dead zone
        assert h.attr("Img", "translate") == [0, 0], h.attr("Img", "translate")
        assert h.undo_label() == before  # nothing moved, so no Move to undo
    finally:
        h.close()


def test_a_wobbly_click_in_a_selection_selects_just_that_item():
    h = make()
    try:
        h.add_image("A", 0, 0, w=100, h=50)
        h.add_image("B", 300, 0, w=100, h=50)
        h.select(["A", "B"])
        drag(h, h.vp(50, 25), h.vp(52, 26), steps=2)
        assert h.session.selection.names == ["A"], h.session.selection.names
        assert h.attr("A", "translate") == [0, 0]
    finally:
        h.close()


def test_leaving_the_dead_zone_moves_with_no_lag():
    h = make()
    try:
        h.add_image("Img", 0, 0, w=100, h=50)
        h.select(["Img"])
        drag(h, h.vp(50, 25), h.vp(90, 25), steps=8)  # the first steps are inside the dead zone
        moved = h.attr("Img", "translate")
        assert approx(moved[0], 40, 1.0) and approx(moved[1], 0, 1.0), moved  # the full distance, not less
    finally:
        h.close()
