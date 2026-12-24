"""Swap: the arrange.swap command, and swap mode (drag an item into another's socket and hold)."""

from __future__ import annotations

from PySide6.QtCore import QPointF, Qt

from harness import APP, approx, make, raises
from pixelref.plugin_api import CommandError


def _centre(h, name):
    x, y, w, hh = h.session.world_bounds(name)
    return (x + w / 2.0, y + hh / 2.0)


def _close(a, b, tol=0.5):
    return approx(a[0], b[0], tol) and approx(a[1], b[1], tol)


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


def _gesture(h, mode=True):
    """The gesture on a test clock, ticked by hand; in swap mode unless ``mode=False``."""
    gesture = h.service("swap.gesture")
    if mode:
        h.trigger("swap.mode")
        assert gesture.active
    clock = Clock()
    gesture._now = clock
    gesture.timer.stop()  # the test ticks it, on its own clock
    gesture.timer.start = lambda *a: None
    return gesture, clock


def _two(h):
    h.add_image("A", 0, 0, w=200, h=100)
    h.add_image("B", 400, 0, w=300, h=150, scale=[1.0, 1.0], rotate=15.0)
    h.refresh()


def _hold_over(h, gesture, clock, start, end, hold_s=0.6):
    """Drag from start to end (scene points), then hold still there."""
    h.drag(h.vp(*start), h.vp(*end), release=False)
    gesture.tick()
    clock.t += hold_s
    gesture.tick()


def test_swap_command_trades_centres_and_keeps_each_items_shape():
    h = make()
    try:
        _two(h)
        a, b = _centre(h, "A"), _centre(h, "B")
        scale_b, rotate_b = h.attr("B", "scale"), h.attr("B", "rotate")
        h.select(["A", "B"])
        assert h.app.actions.get("arrange.swap").isEnabled()
        assert sorted(h.run("arrange.swap")) == ["A", "B"]
        assert _close(_centre(h, "A"), b) and _close(_centre(h, "B"), a)
        assert h.attr("B", "scale") == scale_b and h.attr("B", "rotate") == rotate_b
        h.undo()
        assert _close(_centre(h, "A"), a) and _close(_centre(h, "B"), b), "one undo step puts both back"
        h.add_image("C", 0, 400)
        with raises(CommandError):
            h.run("arrange.swap", ["A", "B", "C"])
        with raises(CommandError):
            h.run("arrange.swap", ["A"])
    finally:
        h.close()


def _socket(h):
    """B's swap socket: its centre (scene)."""
    return h.item("B").scene_content_rect().center().toTuple()


def test_resting_in_the_socket_arms_and_release_swaps():
    h = make()
    try:
        _two(h)
        gesture, clock = _gesture(h)
        a, b = _centre(h, "A"), _centre(h, "B")
        socket = _socket(h)
        h.select(["A"])
        h.drag(h.vp(100, 50), h.vp(*socket), release=False)
        gesture.tick()
        assert gesture.target == "B" and gesture.entered_at is not None and not gesture.armed
        clock.t += 0.2
        gesture.tick()
        assert 0.3 < gesture.progress() < 1.0, gesture.progress()
        h.grab()  # the socket and its ring paint
        clock.t += 0.3
        gesture.tick()
        assert gesture.armed and h.app.canvas.drop_claim == "swap"
        h.grab()  # the armed badge, glow and arrow paint
        h.mouse("release", h.vp(*socket))
        h.refresh()
        assert _close(_centre(h, "A"), b), (_centre(h, "A"), b)
        assert _close(_centre(h, "B"), a), "B goes where A was before the drag, not where it was dropped"
        assert h.app.canvas.drop_claim is None and not gesture.armed
        gesture.finish_slide()
        assert _close(h.item("B").scene_content_rect().center().toTuple(), a, 1.0), "the slide ends at home"
        h.undo()
        assert _close(_centre(h, "A"), a) and _close(_centre(h, "B"), b), "move and swap undo together"
    finally:
        h.close()


def test_holding_on_the_item_away_from_its_socket_just_stacks():
    h = make()
    try:
        _two(h)
        gesture, clock = _gesture(h)
        b = _centre(h, "B")
        h.select(["A"])
        _hold_over(h, gesture, clock, (100, 50), (450, 40), hold_s=2.0)  # on B, near its corner
        assert gesture.target == "B", "the socket shows"
        assert gesture.entered_at is None and not gesture.armed, "but only the socket swaps"
        h.grab()  # the empty socket paints
        h.mouse("release", h.vp(450, 40))
        h.refresh()
        assert _close(_centre(h, "B"), b), "B stays put"
        assert _close(_centre(h, "A"), (450, 40)), "A stays where it was dropped, on top of B"
    finally:
        h.close()


def test_a_quick_pass_through_the_socket_just_moves():
    h = make()
    try:
        _two(h)
        gesture, clock = _gesture(h)
        b = _centre(h, "B")
        socket = _socket(h)
        h.select(["A"])
        h.drag(h.vp(100, 50), h.vp(*socket), release=False)
        gesture.tick()
        clock.t += 0.1
        gesture.tick()
        h.mouse("release", h.vp(*socket))
        h.refresh()
        assert _close(_centre(h, "B"), b), "B stays put"
        assert _close(_centre(h, "A"), socket)
    finally:
        h.close()


def test_leaving_the_socket_disarms():
    h = make()
    try:
        _two(h)
        gesture, clock = _gesture(h)
        b = _centre(h, "B")
        socket = _socket(h)
        h.select(["A"])
        _hold_over(h, gesture, clock, (100, 50), socket)
        assert gesture.armed
        h.mouse("move", h.vp(socket[0] - 3, socket[1] + 3), buttons=Qt.LeftButton)  # a wobble stays in
        gesture.tick()
        assert gesture.armed
        h.mouse("move", h.vp(450, 40), buttons=Qt.LeftButton)  # still on B, out of the socket
        gesture.tick()
        assert gesture.target == "B" and not gesture.armed and h.app.canvas.drop_claim is None
        clock.t += 1.0
        gesture.tick()
        assert not gesture.armed, "it arms only in the socket"
        h.mouse("move", h.vp(*socket), buttons=Qt.LeftButton)  # back in: the hold starts again
        gesture.tick()
        assert not gesture.armed
        clock.t += 0.5
        gesture.tick()
        assert gesture.armed
        h.mouse("move", h.vp(300, 400), buttons=Qt.LeftButton)  # off B altogether
        gesture.tick()
        assert not gesture.armed and gesture.target is None and h.app.canvas.drop_claim is None
        h.mouse("release", h.vp(300, 400))
        h.refresh()
        assert _close(_centre(h, "B"), b)
    finally:
        h.close()


def test_dragging_several_items_never_arms():
    h = make()
    try:
        _two(h)
        h.add_image("C", 0, 300)
        gesture, clock = _gesture(h)
        h.select(["A", "C"])
        _hold_over(h, gesture, clock, (100, 50), _socket(h))
        assert not gesture.armed and gesture.target is None
        h.mouse("release", h.vp(*_socket(h)))
    finally:
        h.close()


def test_outside_swap_mode_drags_never_swap():
    h = make()
    try:
        _two(h)
        gesture, clock = _gesture(h, mode=False)
        assert not gesture.active
        b = _centre(h, "B")
        socket = _socket(h)
        h.select(["A"])
        _hold_over(h, gesture, clock, (100, 50), socket, hold_s=2.0)
        assert gesture.target is None and not gesture.armed, "no socket, no ring"
        h.mouse("release", h.vp(*socket))
        h.refresh()
        assert _close(_centre(h, "B"), b) and _close(_centre(h, "A"), socket), "a plain move"
    finally:
        h.close()


def test_swap_mode_toggles_and_esc_leaves_it():
    h = make()
    try:
        gesture = h.service("swap.gesture")
        action = h.app.actions.get("swap.mode")
        h.trigger("swap.mode")
        assert gesture.active and action.isChecked()
        h.grab()  # the banner paints
        h.trigger("swap.mode")
        assert not gesture.active and not action.isChecked()
        h.trigger("swap.mode")
        h.key(Qt.Key_Escape)
        assert not gesture.active, "Esc leaves swap mode"
    finally:
        h.close()


def test_the_pointer_is_followed_even_when_the_item_lags_it():
    """Snapping or an axis lock can keep the item from following the pointer exactly:
    the socket goes by the pointer itself."""
    h = make()
    try:
        _two(h)
        gesture, clock = _gesture(h)
        socket = _socket(h)
        h.select(["A"])
        h.drag(h.vp(100, 50), h.vp(300, 300), release=False)  # A ends up off B
        gesture.tick()
        assert gesture.target is None
        gesture._watch.pos = QPointF(h.vp(*socket))  # the pointer is on B's socket; A lags behind
        gesture.tick()
        assert gesture.target == "B" and gesture.entered_at is not None
        h.mouse("release", h.vp(300, 300))
    finally:
        h.close()


def test_an_armed_swap_beats_dropping_into_a_card():
    h = make()
    try:
        h.add_image("A", 0, 0)
        h.add_image("B", 300, 0)
        h.select(["A", "B"])
        card = h.run("subcanvas.collapse")
        h.add_image("D", 600, 400)
        h.refresh()
        gesture, clock = _gesture(h)
        card_centre, d = _centre(h, card), _centre(h, "D")
        h.select(["D"])
        _hold_over(h, gesture, clock, d, card_centre)
        assert gesture.target == card and gesture.armed
        h.mouse("release", h.vp(*card_centre))
        h.refresh()
        assert h.scene.get_node("D").parent is None, "swapped, not dropped inside"
        assert _close(_centre(h, "D"), card_centre) and _close(_centre(h, card), d)
    finally:
        h.close()


def test_slide_is_visual_only():
    h = make()
    try:
        _two(h)
        gesture, _clock = _gesture(h)
        before = h.attr("A", "translate")
        gesture.slide([("A", QPointF(80.0, -40.0))])
        shown = h.item("A").scene_content_rect().center().toTuple()
        assert _close(shown, (180.0, 10.0), 1.0), "it starts away from its place (100, 50)"
        APP.processEvents()
        gesture.finish_slide()
        h.app.canvas.commit_dirty()
        assert h.attr("A", "translate") == before, "the slide never writes to the document"
    finally:
        h.close()


def test_after_release_both_items_end_up_swapped_on_screen():
    """No forced refresh: the canvas updates and the slide runs as they do in the app."""
    from PySide6.QtTest import QTest

    h = make()
    try:
        _two(h)
        gesture, clock = _gesture(h)
        a, b = _centre(h, "A"), _centre(h, "B")
        h.select(["A"])
        _hold_over(h, gesture, clock, (100, 50), _socket(h))
        assert gesture.armed
        h.mouse("release", h.vp(*_socket(h)))
        QTest.qWait(500)  # the slide (and the canvas catching up) runs to its end
        assert _close(_centre(h, "A"), b) and _close(_centre(h, "B"), a)
        shown_a = h.item("A").scene_content_rect().center().toTuple()
        shown_b = h.item("B").scene_content_rect().center().toTuple()
        assert _close(shown_a, b, 1.0), ("A is drawn where the document has it", shown_a, b)
        assert _close(shown_b, a, 1.0), ("B is drawn where A was", shown_b, a)
    finally:
        h.close()


def _grouped(h):
    """G: a group of A1 and A2 (side by side); B: a picture of its own."""
    h.add_image("A1", 0, 0, w=120, h=100)
    h.add_image("A2", 130, 0, w=120, h=100)
    h.add_image("B", 500, 0, w=300, h=150)
    group = h.run("grouping.group", ["A1", "A2"])
    h.refresh()
    return group


def test_swap_command_swaps_a_group_as_a_unit():
    h = make()
    try:
        group = _grouped(h)
        g, b = _centre(h, group), _centre(h, "B")
        a1 = _centre(h, "A1")
        h.run("arrange.swap", [group, "B"])
        assert _close(_centre(h, group), b) and _close(_centre(h, "B"), g)
        moved = (_centre(h, "A1")[0] - a1[0], _centre(h, "A1")[1] - a1[1])
        assert _close(moved, (b[0] - g[0], b[1] - g[1])), "the members move with their group"
        assert h.scene.get_node("A1").parent == group, "still grouped"
    finally:
        h.close()


def test_dragging_a_group_into_a_pictures_socket_swaps_them():
    h = make()
    try:
        group = _grouped(h)
        gesture, clock = _gesture(h)
        g, b = _centre(h, group), _centre(h, "B")
        h.select([group])
        a1 = h.item("A1").scene_content_rect().center().toTuple()  # press on a member: the group moves
        socket = _socket(h)
        h.drag(h.vp(*a1), h.vp(*socket), release=False)
        gesture.tick()
        assert gesture.dragged == group and gesture.target == "B"
        clock.t += 0.6
        gesture.tick()
        assert gesture.armed
        h.mouse("release", h.vp(*socket))
        h.refresh()
        assert _close(_centre(h, group), b) and _close(_centre(h, "B"), g)
        h.undo()
        assert _close(_centre(h, group), g) and _close(_centre(h, "B"), b)
    finally:
        h.close()


def test_dragging_a_picture_into_a_groups_socket_swaps_with_the_whole_group():
    h = make()
    try:
        group = _grouped(h)
        gesture, clock = _gesture(h)
        g, b = _centre(h, group), _centre(h, "B")
        h.select(["B"])
        socket = h.item(group).scene_content_rect().center().toTuple()  # between A1 and A2
        h.drag(h.vp(*_socket(h)), h.vp(*socket), release=False)
        gesture.tick()
        assert gesture.target == group, gesture.target
        clock.t += 0.6
        gesture.tick()
        assert gesture.armed
        h.grab()  # the group's "Swap with" tag paints
        h.mouse("release", h.vp(*socket))
        h.refresh()
        assert _close(_centre(h, "B"), g) and _close(_centre(h, group), b)
    finally:
        h.close()


def test_an_open_groups_members_swap_on_their_own():
    h = make()
    try:
        group = _grouped(h)
        gesture, clock = _gesture(h)
        h.select(["A1"])  # inside the group (it opens)
        h.refresh()
        assert h.item(group).editing
        a1, a2 = _centre(h, "A1"), _centre(h, "A2")
        _hold_over(h, gesture, clock, a1, h.item("A2").scene_content_rect().center().toTuple())
        assert gesture.dragged == "A1" and gesture.target == "A2" and gesture.armed
        h.mouse("release", h.vp(*a2))
        h.refresh()
        assert _close(_centre(h, "A1"), a2) and _close(_centre(h, "A2"), a1)
        assert h.scene.get_node("A1").parent == group
    finally:
        h.close()


def test_a_picked_group_is_tagged_and_its_members_outlined():
    h = make()
    try:
        group = _grouped(h)
        h.add_image("C", 0, 300, w=200, h=100)
        h.refresh()
        h.select(["C"])
        single = h.grab()
        h.select([group])
        tagged = h.grab()
        # The tag sits just above the group's top-left corner, in the group lavender.
        corner = h.vp(0, 0)
        found = any(_lavender(tagged.pixelColor(corner.x() + dx, corner.y() - dy))
                    for dx in range(4, 60, 3) for dy in range(8, 22, 2))
        assert found, "a lavender group tag above the group"
        c = h.vp(0, 300)
        assert not any(_lavender(single.pixelColor(c.x() + dx, c.y() - dy))
                       for dx in range(4, 60, 3) for dy in range(8, 22, 2)), "single pictures get no tag"
    finally:
        h.close()


def _lavender(color):
    return abs(color.red() - 178) < 30 and abs(color.green() - 168) < 30 and abs(color.blue() - 240) < 30
