"""Collapsing branches: hiding what an element links to (mind-map style), on a free link graph."""

from __future__ import annotations

import pytest
from PySide6.QtCore import QPoint, Qt

from harness import make


def headless():
    from pixelref.core.session import Session

    return Session().start()


def _rect(session, name, x, y, w=50, h=50):
    return session.run("rect.create", x, y, w, h, name)


def _hidden(session):
    return sorted(session.services.get("branches").state.hidden)


def test_collapsing_hides_the_branch_but_keeps_shared_items_and_stops_at_loops():
    s = headless()
    a, b, c, d, e = (_rect(s, n, x, 0) for n, x in (("A", 0), ("B", 100), ("C", 200), ("D", 300), ("E", 400)))
    s.run("links.connect", a, b)
    s.run("links.connect", b, c)
    s.run("links.connect", b, e)
    s.run("links.connect", c, a)  # a loop back to A
    s.run("links.connect", d, c)  # D feeds C too
    assert s.run("links.collapse_branch", [a]) == [a]
    assert _hidden(s) == [b, e], "C stays: D still links to it; A never hides itself through the loop"
    assert s.run("links.folded", a) == [b, e]
    assert s.scene.nodes[a].attrs["links_collapsed"] is True
    assert s.run("links.collapse_branch", [a]) == [a], "toggling expands"
    assert _hidden(s) == []
    assert "links_collapsed" not in s.scene.nodes[a].attrs, "expanded leaves nothing in the file"


def test_nested_collapses_are_kept_when_the_outer_one_expands():
    s = headless()
    a, b, c = (_rect(s, n, x, 0) for n, x in (("A", 0), ("B", 100), ("C", 200)))
    s.run("links.connect", a, b)
    s.run("links.connect", b, c)
    s.run("links.collapse_branch", [b])
    s.run("links.collapse_branch", [a])
    assert _hidden(s) == [b, c] and s.run("links.folded", a) == [b, c]
    s.run("links.collapse_branch", [a], False)
    assert _hidden(s) == [c], "B's own collapse is kept"
    s.run("links.collapse_branch", [a], True)
    assert s.run("links.expand_fully", [a]) == [a, b]
    assert _hidden(s) == []


def test_collapse_children_shows_one_level():
    s = headless()
    a, b, c, d = (_rect(s, n, x, 0) for n, x in (("A", 0), ("B", 100), ("C", 200), ("D", 300)))
    s.run("links.connect", a, b)
    s.run("links.connect", a, c)
    s.run("links.connect", b, d)
    s.run("links.collapse_branch", [a])
    assert s.run("links.collapse_children", [a]) == [b], "C links nowhere, so it has nothing to collapse"
    assert _hidden(s) == [d]


def test_a_collapsed_element_carries_its_branch_and_undo_puts_both_back():
    s = headless()
    a, b, c = _rect(s, "A", 0, 0), _rect(s, "B", 100, 0), _rect(s, "C", 100, 300)
    s.run("links.connect", a, b)
    s.run("links.connect", b, c)
    s.run("links.collapse_branch", [a])
    s.run("set_attr", f"{a}.translate", [500.0, 50.0])
    assert s.world_bounds(b) == [600.0, 50.0, 50.0, 50.0]
    assert s.world_bounds(c) == [600.0, 350.0, 50.0, 50.0]
    s.undo.undo()
    assert s.world_bounds(a)[:2] == [0.0, 0.0] and s.world_bounds(b)[:2] == [100.0, 0.0]
    s.run("links.collapse_branch", [a], False)
    s.run("set_attr", f"{a}.translate", [-500.0, 0.0])
    assert s.world_bounds(b)[:2] == [100.0, 0.0], "expanded, moving it moves only itself"


def test_carrying_does_not_double_move_a_nested_collapsed_branch():
    s = headless()
    a, b, c = _rect(s, "A", 0, 0), _rect(s, "B", 100, 0), _rect(s, "C", 200, 0)
    s.run("links.connect", a, b)
    s.run("links.connect", b, c)
    s.run("links.collapse_branch", [b])
    s.run("links.collapse_branch", [a])
    s.run("set_attr", f"{a}.translate", [0.0, 100.0])
    assert s.world_bounds(c)[:2] == [200.0, 100.0]
    s.run("links.collapse_branch", [a], False)
    s.run("set_attr", f"{a}.translate", [0.0, 200.0])
    assert s.world_bounds(c)[:2] == [200.0, 100.0], "B didn't move, so its branch stays"


def test_reveal_expands_what_hides_an_element_and_collapse_deselects_it():
    s = headless()
    a, b, c = (_rect(s, n, x, 0) for n, x in (("A", 0), ("B", 100), ("C", 200)))
    s.run("links.connect", a, b)
    s.run("links.connect", b, c)
    s.run("links.collapse_branch", [b])
    s.selection.set([a, c])
    s.run("links.collapse_branch", [a])
    assert s.selection.names == [a]
    assert s.run("links.reveal", c) == [a, b] and _hidden(s) == []


def test_collapse_needs_something_that_links_onward():
    from pixelref.core.errors import CommandError

    s = headless()
    lone = _rect(s, "Lone", 0, 0)
    with pytest.raises(CommandError):
        s.run("links.collapse_branch", [lone])


def test_the_canvas_hides_the_branch_draws_links_from_the_collapsed_element_and_shows_its_badge():
    h = make()
    try:
        a = h.run("rect.create", 0, 0, 100, 80, "A", fill_opacity=0.5)
        b = h.run("rect.create", 300, 0, 100, 80, "B")
        c = h.run("rect.create", 600, 0, 100, 80, "C")
        out = h.run("rect.create", 300, 300, 100, 80, "Out")
        h.run("links.connect", a, b)
        h.run("links.connect", b, c)
        to_out = h.run("links.connect", b, out)
        h.run("rect.create", 0, 300, 100, 80, "Feeder")
        h.run("links.connect", "Feeder", out)  # Out is shared, so it stays
        h.select([])
        h.refresh()
        buttons = _buttons(h)
        # Hovering A shows its "−" button on the side facing B; clicking it collapses.
        h.mouse("move", h.vp(50, 40), buttons=Qt.NoButton)
        rect = buttons.button_rect(h.view, a)
        assert rect is not None and rect.left() > h.vp(100, 0).x(), "on the right, toward B"
        h.mouse("move", rect.center().toPoint(), buttons=Qt.NoButton)
        h.click(rect.center().toPoint())
        h.refresh()
        assert h.attr(a, "links_collapsed") is True
        assert not h.item(b).isVisible() and not h.item(c).isVisible() and h.item(out).isVisible()
        link = h.item(to_out)
        assert link.isVisible() and link.stood_in("source") and link.end_names() == (a, out)
        assert buttons.label(a) == "+2"
        assert h.undo_label() == "Collapse branch"
        # The badge expands it again.
        badge = buttons.button_rect(h.view, a)
        h.mouse("move", badge.center().toPoint(), buttons=Qt.NoButton)
        h.click(badge.center().toPoint())
        h.refresh()
        assert not h.attr(a, "links_collapsed") and h.item(b).isVisible() and h.item(c).isVisible()
    finally:
        h.close()


def test_dragging_a_collapsed_element_carries_its_branch_in_one_undo_step():
    h = make()
    try:
        a = h.run("rect.create", 0, 0, 100, 80, "A", fill_opacity=0.5)
        b = h.run("rect.create", 300, 0, 100, 80, "B")
        h.run("links.connect", a, b)
        h.run("links.collapse_branch", [a])
        h.select([])
        h.refresh()
        h.drag(h.vp(50, 40), h.vp(50, 240))
        h.refresh()
        assert h.app.session.world_bounds(b)[:2] == [300.0, 200.0]
        h.undo()
        h.refresh()
        assert h.app.session.world_bounds(b)[:2] == [300.0, 0.0] and h.app.session.world_bounds(a)[:2] == [0.0, 0.0]
    finally:
        h.close()


def test_branch_menu_and_find_reveals_a_folded_element():
    h = make()
    try:
        a = h.run("rect.create", 0, 0, 100, 80, "A", fill_opacity=0.5)
        b = h.run("rect.create", 300, 0, 100, 80, "B")
        lone = h.run("rect.create", 0, 300, 100, 80, "Lone")
        h.run("links.connect", a, b)
        h.refresh()
        entries = [e for e in h.app.menus.items if e.menu == "canvas" and e.action == "links.toggle_branch"]
        assert entries and entries[0].path == ("Branch",)
        context = h.app.session.context
        h.select([lone])
        assert not context.evaluate(entries[0].when)
        h.select([a])
        assert context.evaluate(entries[0].when)
        assert h.app.actions.get("links.toggle_branch").text() == "Collapse Branch"
        h.trigger("links.toggle_branch")
        h.refresh()
        h.select([a])
        assert h.app.actions.get("links.toggle_branch").text() == "Expand Branch"
        assert not h.item(b).isVisible()
        h.run("find.locate", b)
        h.refresh()
        assert h.item(b).isVisible() and not h.attr(a, "links_collapsed")
    finally:
        h.close()


def _buttons(h):
    from pixelref.builtins.links.branches_ui import BranchButtons

    for _priority, _serial, handler in h.app.input._handlers:
        if isinstance(handler, BranchButtons):
            return handler
    raise AssertionError("no branch buttons")


def test_the_branch_button_sits_on_the_side_facing_the_targets():
    h = make()
    try:
        a = h.run("rect.create", 0, 0, 100, 80, "A", fill_opacity=0.5)
        h.run("rect.create", 0, 400, 100, 80, "Below")
        h.run("links.connect", a, "Below")
        h.run("links.collapse_branch", [a])
        h.refresh()
        rect = _buttons(h).button_rect(h.view, a)
        assert rect.top() > h.vp(0, 80).y(), "below A, toward its target"
        assert isinstance(rect.center().toPoint(), QPoint)
    finally:
        h.close()


def test_hidden_branch_items_leave_no_stale_pixels():
    """A visibility rule hides items whose own data didn't change: their tiles must still be redrawn."""
    h = make()
    try:
        names = [h.run("rect.create", x, y, 120, 80, n, fill_opacity=1.0, fill_color=[200, 40, 40])
                 for n, x, y in (("Root", 0, 150), ("A", 250, 50), ("B", 250, 250), ("C", 450, 50),
                                 ("Out", 450, 380), ("Feed", 0, 380))]
        root, a, b, c, out, feed = names
        for s, t in ((root, a), (root, b), (a, c), (b, out), (feed, out)):
            h.run("links.connect", s, t)
        h.select([])
        h.refresh()
        h.grab()
        h.run("links.collapse_branch", [root])
        h.select([])
        h.refresh()
        image = h.grab(clean=True)
        background = image.pixelColor(h.vp(-200, -200))
        for x, y in ((310, 90), (310, 290), (510, 90)):
            assert image.pixelColor(h.vp(x, y)) == background, (x, y)
    finally:
        h.close()


def test_the_collapse_button_stays_on_the_way_to_it_and_shows_for_a_selected_element():
    h = make()
    try:
        a = h.run("rect.create", 0, 0, 100, 80, "A", fill_opacity=0.5)
        h.run("rect.create", 0, 400, 100, 80, "Below", fill_opacity=0.5)
        h.run("links.connect", a, "Below")
        h.select([])
        h.refresh()
        buttons = _buttons(h)
        h.mouse("move", h.vp(50, 40), buttons=Qt.NoButton)
        rect = buttons.button_rect(h.view, a)
        assert a in buttons.candidates(h.view)
        # Off the element, in the gap above the button: it stays.
        gap = QPoint(int(rect.center().x()), int(h.vp(0, 80).y() + 6))
        h.mouse("move", gap, buttons=Qt.NoButton)
        assert a in buttons.candidates(h.view), "leaving the element toward the button keeps it"
        h.mouse("move", h.vp(600, -300), buttons=Qt.NoButton)
        assert a not in buttons.candidates(h.view), "far away, it goes"
        h.select([a])
        assert a in buttons.candidates(h.view), "a selected element always shows it"
    finally:
        h.close()


def test_the_collapse_button_keeps_clear_of_the_handles_and_the_quick_edit_bar():
    from PySide6.QtWidgets import QApplication

    h = make()
    try:
        a = h.run("rect.create", 0, 0, 160, 100, "A", fill_opacity=0.5)
        h.run("rect.create", 0, 300, 160, 100, "Below", fill_opacity=0.5)
        h.run("links.connect", a, "Below")
        h.select([a])
        h.refresh()
        for _ in range(5):
            QApplication.processEvents()
        buttons = _buttons(h)
        from pixelref.plugin_api.ui import fold

        floating = fold.floating_widgets(h.view)
        assert floating, "the quick-edit bar is up below the selection"
        rect = buttons.button_rect(h.view, a)
        assert not any(c.intersects(rect) for c in floating), "it moves off the side the bar covers"
        for name, point in h.gizmo()["handles_vp"].items():
            assert not rect.adjusted(-8, -8, 8, 8).contains(point), f"clear of the {name} handle"
        box = h.item(a).sceneBoundingRect()
        element = h.view.mapFromScene(box).boundingRect()
        assert rect.adjusted(-40, -40, 40, 40).intersects(element.toRectF()), "still right next to the element"
    finally:
        h.close()
