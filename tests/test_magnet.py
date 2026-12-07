"""The magnet: dragged items snap edge to edge with nearby items, at the gaps you choose."""

from __future__ import annotations

from harness import APP, approx, make
from PySide6.QtCore import QPoint, Qt
from PySide6.QtWidgets import QCheckBox, QComboBox, QLineEdit

from pixelref.builtins.magnet import parse_gaps
from pixelref.builtins.magnet.field import (
    AxisMagnet,
    MagnetDrag,
    Spring,
    candidates,
    faces,
    usable_gaps,
)

CTRL = Qt.ControlModifier
SHIFT = Qt.ShiftModifier
FREE = Qt.NoModifier


def magnet_on(h, on: bool = True, reduced_motion: bool = True) -> None:
    h.run("magnet.set_enabled", on)
    h.run("magnet.set_gaps", "0, 10, 20")
    h.run("magnet.set_strength", "normal")
    h.run("magnet.set_reduced_motion", reduced_motion)
    h.run("snap.set_enabled", False)


def drag(h, start: QPoint, end: QPoint, mods=None, steps: int = 6) -> None:
    """Press without modifiers, then move with *mods* (one, or a list with one per step)."""
    h.mouse("press", start)
    for i in range(1, steps + 1):
        point = start + (end - start) * (i / steps)
        m = mods[i - 1] if isinstance(mods, list) else (mods or FREE)
        h.mouse("move", point, buttons=Qt.LeftButton, modifiers=m)
    h.mouse("release", end)


def two_images(h) -> None:
    """A at 0..100 × 0..50, and B beside it at 200..300 × 0..50."""
    h.add_image("A", 0, 0, w=100, h=50)
    h.add_image("B", 200, 0, w=100, h=50)
    h.select(["A"])


# ---- The physics, without Qt -------------------------------------------------------------------


def test_gaps_parse_and_prune_by_zoom():
    assert parse_gaps("20, 10px, 0, 10") == [0.0, 10.0, 20.0]
    assert parse_gaps("5 15") == [5.0, 15.0]
    for bad in ("x", "-4", "5000"):
        try:
            parse_gaps(bad)
        except ValueError:
            continue
        raise AssertionError(f"{bad!r} should be refused")
    assert usable_gaps([0, 10, 20], 6.0) == [0, 10, 20]  # at 100%: all three
    assert usable_gaps([0, 10, 20], 12.0) == [0, 20]  # zoomed out to 50%: 0 and 20, never a mush


def test_candidates_beside_and_aligned():
    moving = (0.0, 0.0, 100.0, 50.0)
    others = [(200.0, 0.0, 300.0, 50.0)]
    x = candidates(moving, others, [0.0, 10.0], 0, 0.0, 50.0)
    beside = sorted(d.offset for d in x if d.kind == "beside")
    # My right edge 0 or 10 left of 200 (100, 90); my left edge 0 or 10 right of 300 (300, 310).
    assert beside == [90.0, 100.0, 300.0, 310.0], beside
    aligned = sorted(d.offset for d in x if d.kind == "aligned")
    assert aligned == [200.0, 200.0, 200.0], aligned  # left to left, right to right, centre to centre
    # Far away along the other axis: nothing at all.
    assert candidates(moving, others, [0.0], 0, 500.0, 50.0) == []


def test_catch_lean_hold_and_break_away():
    moving = (0.0, 0.0, 100.0, 50.0)
    detents = candidates(moving, [(200.0, 0.0, 300.0, 50.0)], [10.0], 0, 0.0, 50.0)
    m = AxisMagnet()
    capture = 6.0
    assert m.solve(50.0, detents, capture) == 50.0 and m.held is None  # far away: under the cursor
    leaned = m.solve(80.0, detents, capture)  # 10 from the detent at 90: in the outer field
    assert 80.0 < leaned < 80.0 + 10.0 * 0.25 + 1e-9 and m.leaning is not None and m.held is None
    assert m.solve(85.0, detents, capture) == 90.0 and m.held is not None  # within 6: caught
    assert m.solve(80.0, detents, capture) == 90.0  # 10 away: still held (sticky: lets go at 12)
    assert m.solve(77.0, detents, capture) != 90.0 and m.held is None  # 13 away: broke away


def test_pushing_through_hops_one_detent_at_a_time_without_flicker():
    moving = (0.0, 0.0, 100.0, 50.0)
    detents = candidates(moving, [(200.0, 0.0, 300.0, 50.0)], [0.0, 10.0, 20.0], 0, 0.0, 50.0)
    detents = [d for d in detents if d.kind == "beside" and d.offset < 150]  # 80, 90, 100
    m = AxisMagnet()
    capture = 6.0
    shown = [m.solve(raw, detents, capture) for raw in (79.0, 84.0, 85.0, 86.0, 85.0, 86.0, 88.0)]
    # Caught at 80; at the midpoint (85) it stays put either way; only clearly nearer 90 does it hop.
    assert shown == [80.0, 80.0, 80.0, 80.0, 80.0, 80.0, 90.0], shown
    assert m.solve(97.0, detents, capture) == 100.0  # and on to touching


def test_faces_point_at_the_selection():
    others = [(200.0, 0.0, 300.0, 50.0)]
    assert faces((90.0, 0.0, 190.0, 50.0), others, 30.0) == [(0, "left", 10.0)]
    assert faces((310.0, 0.0, 410.0, 50.0), others, 30.0) == [(0, "right", 10.0)]
    assert faces((200.0, 60.0, 300.0, 90.0), others, 30.0) == [(0, "bottom", 10.0)]
    assert faces((0.0, 0.0, 100.0, 50.0), others, 30.0) == []  # 100 away: out of reach


def test_spring_settles_quickly_with_a_small_overshoot():
    s = Spring()
    s.kick(10.0)  # the target jumped 10: the item starts 10 behind (a leftover of -10)
    overshoot, t = 0.0, 0.0
    while t < 0.3:
        s.step(1 / 120)
        overshoot = max(overshoot, s.value)  # past the target
        t += 1 / 120
        if t >= 0.15:
            assert abs(s.value) < 0.5, (t, s.value)
    assert 0.1 < overshoot < 1.2, overshoot  # a little bounce: the "clack", not a wobble
    assert s.settled


def test_axis_lock_keeps_the_magnet_off_the_other_axis():
    drag_ = MagnetDrag((0.0, 0.0, 100.0, 50.0), [(200.0, 0.0, 300.0, 50.0)], [10.0])
    mx, my = drag_.solve(88.0, 2.0, 6.0, 60.0, lock="h")
    assert mx == 90.0 and my is None


# ---- Dragging in the app -----------------------------------------------------------------------


def test_drag_snaps_ten_pixels_beside_and_undoes_in_one_step():
    h = make()
    try:
        magnet_on(h)
        two_images(h)
        drag(h, h.vp(50, 25), h.vp(138, 28))  # +88, +3: right edge at 188, 2 from the 10 px gap
        assert h.attr("A", "translate") == [90, 0], h.attr("A", "translate")
        assert h.attr("B", "translate") == [200, 0]
        assert h.undo_label() == "Move"
        h.undo()
        assert h.attr("A", "translate") == [0, 0]
    finally:
        magnet_on(h, False)
        h.close()


def test_ctrl_moves_freely_and_letting_go_catches_again():
    h = make()
    try:
        magnet_on(h)
        two_images(h)
        drag(h, h.vp(50, 25), h.vp(138, 28), [FREE, FREE, FREE, FREE, CTRL, CTRL])
        moved = h.attr("A", "translate")
        assert approx(moved[0], 88, 1.0) and approx(moved[1], 3, 1.0), moved
        h.undo()
        drag(h, h.vp(50, 25), h.vp(138, 28), [FREE, FREE, CTRL, CTRL, CTRL, FREE])
        assert h.attr("A", "translate") == [90, 0], h.attr("A", "translate")
    finally:
        magnet_on(h, False)
        h.close()


def test_the_magnet_beats_the_grid_on_its_axis_and_the_grid_does_the_other():
    h = make()
    try:
        magnet_on(h)
        h.run("snap.set_enabled", True)
        h.run("canvas_background.set", grid_size=64)
        two_images(h)
        drag(h, h.vp(50, 25), h.vp(138, 55))  # +88, +30: x sticks 10 px from B; y: bottom 80 → 64
        assert h.attr("A", "translate") == [90, 14], h.attr("A", "translate")
    finally:
        magnet_on(h, False)
        h.close()


def test_shift_lock_with_the_magnet():
    h = make()
    try:
        magnet_on(h)
        two_images(h)
        drag(h, h.vp(50, 25), h.vp(138, 45), SHIFT)  # +88, +20: locked horizontal, then caught
        assert h.attr("A", "translate") == [90, 0], h.attr("A", "translate")
    finally:
        magnet_on(h, False)
        h.close()


def test_letting_go_mid_spring_saves_the_snapped_place():
    h = make()
    try:
        magnet_on(h, reduced_motion=False)
        two_images(h)
        drag(h, h.vp(50, 25), h.vp(138, 28))  # catching starts a spring; the release comes at once
        assert h.attr("A", "translate") == [90, 0], h.attr("A", "translate")
        tool = h.app.tools.active
        assert tool.timer is None or not tool.timer.isActive(), "nothing springs after the drop"
    finally:
        magnet_on(h, False)
        h.close()


def test_a_held_drag_draws_the_field():
    h = make()
    try:
        magnet_on(h)
        two_images(h)
        start, end = h.vp(50, 25), h.vp(138, 28)
        h.mouse("press", start)
        for i in range(1, 7):
            h.mouse("move", start + (end - start) * (i / 6), buttons=Qt.LeftButton)
        tool = h.app.tools.active
        mm = tool.op["own"]["magnet"]
        assert mm.held[0] is not None and mm.held[0].gap == 10.0, mm.held
        assert "magnet 10 px" in mm.status()
        h.view.viewport().repaint()  # paints the bands, the lit gap and its label without error
        h.mouse("release", end)
    finally:
        magnet_on(h, False)
        h.close()


def test_canvas_panel_row_stays_in_sync():
    h = make()
    try:
        magnet_on(h, False)
        h.run("select", clear=True)
        h.refresh()
        row = h.inspector.findChild(object, "canvasRow_magnet")
        assert row is not None, "the Canvas panel shows the Magnet row"
        check = row.findChild(QCheckBox, "magnetEnabled")
        gaps = row.findChild(QLineEdit, "magnetGaps")
        strength = row.findChild(QComboBox, "magnetStrength")
        assert not check.isChecked() and gaps.text() == "0, 10, 20" and not gaps.isEnabled()
        check.click()
        assert h.service("magnet").enabled and h.app.actions.get("magnet.toggle").isChecked()
        gaps.setText("5, 15")
        gaps.editingFinished.emit()
        assert h.run("magnet.gaps") == [5.0, 15.0]
        gaps.setText("nonsense")
        gaps.editingFinished.emit()
        assert h.run("magnet.gaps") == [5.0, 15.0] and gaps.text() == "5, 15", "a typo keeps the gaps in use"
        strength.setCurrentIndex(strength.findData("strong"))
        assert h.service("magnet").strength == "strong"
        h.trigger("magnet.toggle")  # the action shows in the row
        assert not check.isChecked()
        h.run("magnet.set_strength", "gentle")  # so does a script
        assert strength.currentData() == "gentle"
        h.session.plugins.set_enabled("magnet", False)
        APP.processEvents()
        assert h.inspector.findChild(object, "canvasRow_magnet") is None
        h.session.plugins.set_enabled("magnet", True)
        assert h.inspector.findChild(object, "canvasRow_magnet") is not None
    finally:
        h.session.settings.remove("plugins/disabled")
        h.session.settings.remove("plugins/enabled")
        magnet_on(h, False)
        h.close()


def test_the_magnet_is_on_until_you_turn_it_off():
    h = make()
    try:
        h.session.settings.remove("plugins/magnet/enabled")  # a profile that never chose
        assert h.service("magnet").enabled
        h.run("magnet.toggle")
        assert h.service("magnet").enabled is False  # and the choice sticks
    finally:
        magnet_on(h, False)
        h.close()


def test_commands_work_headless():
    from pixelref.core.session import Session

    session = Session().start()
    assert session.run("magnet.set_gaps", "0, 8") == [0.0, 8.0]
    assert session.run("magnet.set_strength", "strong") == "strong"
    session.run("magnet.set_gaps", "0, 10, 20")
    session.run("magnet.set_strength", "normal")
