"""Sub-canvases: a card on the board that holds a board of its own; double-click to go in."""

from __future__ import annotations

from PySide6.QtCore import QPointF, Qt

from harness import APP, make, tmp_dir


def _board(h):
    h.add_image("A", 0, 0)
    h.add_image("B", 300, 0)
    h.add_image("C", 0, 400)
    h.select(["A", "B"])
    card = h.run("subcanvas.collapse")
    h.refresh()
    return card


def _levels(h):
    return h.service("subcanvas.levels")


def _drawn(h, name, view=None):
    """Whether a view (default: Main) draws a node: other views may be on other boards."""
    item = h.item(name)
    view = view or h.view
    return item.isVisible() and not item.ghosted and view.display.shows(name)


def _card_point(h, card):
    corner = h.item(card).scene_content_rect().topLeft()
    return h.vp(corner.x() + 20, corner.y() + 20)


def test_collapse_puts_the_selection_on_a_card_in_place_and_undoes_in_one_step():
    h = make()
    try:
        card = _board(h)
        assert h.type_of(card) == "subcanvas"
        assert h.parent_of("A") == card and h.parent_of("B") == card and h.parent_of("C") is None
        assert h.sel() == [card]
        # The card sits where the items were (centred on them); they keep their layout inside.
        x, y = h.attr(card, "translate")
        assert (x + 110, y + 32) == (250.0, 50.0), (x, y)
        assert h.corners("A")[0] == (0.0, 0.0) and h.corners("B")[0] == (300.0, 0.0)
        # On the board only the card shows.
        assert h.item(card).isVisible() and not h.item("A").isVisible() and h.item("C").isVisible()
        h.undo()
        h.refresh()
        assert not h.has(card) and h.parent_of("A") is None and h.item("A").isVisible()
    finally:
        h.close()


def test_double_click_goes_inside_and_u_comes_back_out():
    h = make()
    try:
        card = _board(h)
        levels = _levels(h)
        h.select([])
        h.mouse("double", _card_point(h, card))
        APP.processEvents()
        assert levels.level == card and h.run("subcanvas.level") == card
        assert _drawn(h, "A") and _drawn(h, "B")
        assert not _drawn(h, "C"), "the root board's other items are hidden inside"
        assert not _drawn(h, card)
        # Members are clicked, box-selected and dragged as usual.
        h.click(h.vp(50, 50))
        APP.processEvents()
        assert h.sel() == ["A"], h.sel()
        h.run("select.all")
        assert set(h.sel()) == {"A", "B"}, h.sel()
        h.select([])
        h.drag(h.vp(350, 50), h.vp(380, 70))
        h.refresh()
        assert h.parent_of("B") == card and h.corners("B")[0] == (330.0, 20.0)
        # A click where the card is (now ghosted) picks what lies there inside, never the card.
        h.select([])
        h.click(_card_point(h, card))
        APP.processEvents()
        assert h.sel() == ["A"]
        h.key(Qt.Key_U)
        assert levels.level is None
        assert h.sel() == [card], "going up selects the card you came out of"
        assert _drawn(h, "C") and not _drawn(h, "A") and _drawn(h, card)
        # Enter with the card selected goes in; Esc with nothing selected comes out.
        h.key(Qt.Key_Return)
        assert levels.level == card
        h.select([])
        h.key(Qt.Key_Escape)
        assert levels.level is None and h.sel() == [card]
    finally:
        h.close()


def test_each_level_keeps_its_own_camera():
    h = make()
    try:
        card = _board(h)
        levels = _levels(h)
        h.view.set_camera([1000.0, 1000.0], 0.5, 0.0)
        root_camera = h.view.camera()
        levels.enter(card)
        h.view.set_camera([150.0, 50.0], 2.0, 0.0)
        levels.up()
        assert h.view.camera()["center"] == root_camera["center"] and h.view.camera()["zoom"] == 0.5
        levels.enter(card)
        assert h.view.camera()["center"] == [150.0, 50.0] and h.view.camera()["zoom"] == 2.0
    finally:
        h.close()


def test_nested_sub_canvases_and_the_breadcrumb():
    h = make()
    try:
        outer = _board(h)
        levels = _levels(h)
        levels.enter(outer)
        h.select(["B"])
        inner = h.run("subcanvas.collapse", None, "Inner")
        h.refresh()
        assert h.parent_of(inner) == outer and h.parent_of("B") == inner
        h.select([])
        h.mouse("double", _card_point(h, inner))
        APP.processEvents()
        assert levels.level == inner
        assert _drawn(h, "B") and not _drawn(h, "A") and not _drawn(h, "C")
        assert not _drawn(h, inner) and not _drawn(h, outer)
        crumb = h.app.input.handlers()
        breadcrumb = next(x for x in crumb if type(x).__name__ == "Breadcrumb")
        assert [t for t, _b in breadcrumb.segments(h.view)] == ["Board", "Sub-canvas", "Inner"]
        h.grab()  # paints the breadcrumb, which lays out its hit areas
        hits = breadcrumb._hits[id(h.view)]
        assert [b for _r, b in hits] == [None, outer]
        # One level at a time with U…
        h.key(Qt.Key_U)
        assert levels.level == outer and h.sel() == [inner]
        # …or straight to the root board from the breadcrumb.
        levels.enter(inner)
        h.grab()
        rect = breadcrumb._hits[id(h.view)][0][0]
        h.click(rect.center().toPoint())
        APP.processEvents()
        assert levels.level is None and h.sel() == [outer], (levels.level, h.sel())
    finally:
        h.close()


def test_what_is_made_inside_lands_on_the_open_board():
    h = make()
    try:
        card = _board(h)
        _levels(h).enter(card)
        h.add_image("D", 600, 0)
        assert h.parent_of("D") == card, "a new node goes on the sub-canvas being worked in"
        assert h.corners("D")[0] == (600.0, 0.0), "where it was made"
        assert h.undo_label() and h.parent_of("D") == card
        h.undo()
        h.refresh()
        assert not h.has("D"), "made and moved in one undo step"
        h.select(["A"])
        h.trigger("clipboard.copy")
        h.trigger("clipboard.paste")
        h.refresh()
        pasted = h.sel()
        assert pasted and all(h.parent_of(n) == card for n in pasted), [(n, h.parent_of(n)) for n in pasted]
        # A link between members stays a root node: links follow their ends.
        link = h.run("links.connect", "A", "B")
        assert h.parent_of(link) is None
    finally:
        h.close()


def test_links_end_at_the_card_and_leave_the_level_as_a_stub():
    h = make()
    try:
        card = _board(h)
        link = h.run("links.connect", "C", "A")
        h.refresh()
        item = h.item(link)
        assert item.isVisible() and item.route_points(), "a link into a closed card is drawn to the card"
        st = item.sceneTransform()
        end = st.map(item.route_points()[-1])
        card_rect = h.item(card).scene_content_rect().adjusted(-12, -12, 12, 12)
        assert card_rect.contains(end), (end, card_rect)
        _levels(h).enter(card)
        h.refresh()
        points = item.route_points()
        assert points, "inside, the link still shows, as a stub leaving the board"
        start = item.sceneTransform().map(points[0])
        a = h.item("A").scene_content_rect()
        assert start.y() > a.bottom(), "the stub leaves toward C, which is below"
        # A link between two root items isn't drawn inside.
        other = h.run("links.connect", "C", card)
        h.refresh()
        assert _levels(h).level == card, "selecting the new link doesn't leave the level"
        assert not h.item(other).route_points()
    finally:
        h.close()


def test_dragging_items_onto_a_card_puts_them_inside():
    h = make()
    try:
        card = _board(h)
        h.add_image("D", 600, 400)
        h.select(["D"])
        x, y = h.attr(card, "translate")
        # Drag D so its middle lands on the card.
        h.drag(h.vp(700, 450), h.vp(x + 110, y + 32))
        h.refresh()
        assert h.parent_of("D") == card, h.parent_of("D")
        assert h.sel() == [card]
        # It goes to the right of what was there, not on top of it.
        d = h.item("D")
        assert d.scene_content_rect().left() >= h.item("B").scene_content_rect().right(), h.corners("D")
        h.undo()
        h.refresh()
        assert h.parent_of("D") is None, "the move and the drop undo together"
        # Alt: just move.
        h.select(["D"])
        h.drag(h.vp(700, 450), h.vp(x + 110, y + 32), modifiers=Qt.AltModifier)
        h.refresh()
        assert h.parent_of("D") is None
    finally:
        h.close()


def test_expand_puts_the_contents_back_on_the_board():
    h = make()
    try:
        card = _board(h)
        h.select([card])
        assert h.app.actions.get("grouping.ungroup").text() == "Expand Sub-canvas"
        h.trigger("grouping.ungroup")
        h.refresh()
        assert not h.has(card) and h.parent_of("A") is None
        assert h.corners("A")[0] == (0.0, 0.0) and h.item("A").isVisible()
        assert set(h.sel()) == {"A", "B"}
    finally:
        h.close()


def test_the_level_falls_back_when_its_sub_canvas_goes_away():
    h = make()
    try:
        card = _board(h)
        levels = _levels(h)
        levels.enter(card)
        h.run("delete", [card])
        h.refresh()
        assert levels.level is None and h.item("C").isVisible()
        h.undo()
        h.refresh()
        levels.enter(card)
        h.undo()  # the collapse itself
        h.refresh()
        assert levels.level is None and h.item("A").isVisible() and h.item("C").isVisible()
    finally:
        h.close()


def test_picking_something_inside_from_elsewhere_goes_to_its_board():
    h = make()
    try:
        card = _board(h)
        levels = _levels(h)
        h.select(["A"])  # as the Outliner or Find would
        assert levels.level == card and h.item("A").isVisible() and h.item("A").isSelected()
        h.select(["C"])
        assert levels.level is None and h.item("C").isSelected()
        h.select([])
        assert levels.level is None, "clearing the selection stays put"
    finally:
        h.close()


def test_backdrops_take_in_only_what_shares_their_board():
    h = make()
    try:
        card = _board(h)
        # A root backdrop over where the sub-canvas's contents lie (in scene space) takes nothing from it.
        h.run("backdrops.create", -50, -50, 700, 300, "Root")
        h.refresh()
        assert h.parent_of("A") == card and h.parent_of("B") == card
        # Inside, a backdrop wraps members and lets them go again, all on the sub-canvas's board.
        _levels(h).enter(card)
        backdrop = h.run("backdrops.wrap", ["A"], 24.0, "Inside")
        h.refresh()
        assert h.parent_of(backdrop) == card and h.parent_of("A") == backdrop
        h.run("backdrops.release", ["A"])
        assert h.parent_of("A") == card
        h.run("backdrops.settle", ["B"])
        assert h.parent_of("B") == card
    finally:
        h.close()


def test_a_saved_board_keeps_its_sub_canvases():
    h = make()
    try:
        card = _board(h)
        _levels(h).enter(card)
        path = tmp_dir() / "nested.pxref"
        assert h.save_to(path)
        h.open(path)
        h.refresh()
        assert _levels(h).level is None, "which level is open isn't saved"
        assert h.type_of(card) == "subcanvas" and h.parent_of("A") == card
        assert h.item(card).isVisible() and not h.item("A").isVisible()
    finally:
        h.close()


def test_new_sub_canvas_is_an_empty_card():
    h = make()
    try:
        card = h.run("subcanvas.add", "Moodboard", 100.0, 100.0)
        h.refresh()
        assert h.attr(card, "title") == "Moodboard" and h.run("subcanvas.contents", card) == []
        assert h.item(card).scene_content_rect().center() == QPointF(100.0, 100.0)
        _levels(h).enter(card)
        assert _levels(h).level == card
    finally:
        h.close()


def _second_view(h):
    h.app.run_command("wm.focus", tile="Main")
    h.app.run_command("wm.split", "v")
    tile = h.app.run_command("wm.open_view", "canvas", title="Second")
    h.app.run_command("wm.focus", tile="Main")
    APP.processEvents()
    return h.app.views[tile]


def test_each_view_goes_in_on_its_own_unless_their_cameras_are_linked():
    h = make()
    try:
        card = _board(h)
        link = h.run("links.connect", "C", "A")
        second = _second_view(h)
        levels = _levels(h)
        h.select([])
        h.mouse("double", _card_point(h, card))
        APP.processEvents()
        h.refresh()
        assert levels.level_of(h.view) == card and levels.level_of(second) is None
        # Main draws the sub-canvas's board; the other view still the root board.
        assert _drawn(h, "A") and not _drawn(h, "C") and not _drawn(h, card)
        assert _drawn(h, "C", second) and _drawn(h, card, second) and not _drawn(h, "A", second)
        # Select All picks what the active view draws (the link shows there, as a stub).
        h.run("select.all")
        assert set(h.sel()) == {"A", "B", link}, h.sel()
        # The link is drawn per view: to the card on the root board, as a stub leaving the sub-canvas.
        states = h.item(link)._states
        assert set(states) == {card, None}
        assert states[None]["_ends"] == ("C", card), states[None]["_ends"]
        assert states[card]["_ends"] == (None, "A"), states[card]["_ends"]
        h.grab()  # paints both routes without trouble
        second.grab()
        # Going up in Main leaves the other view alone.
        h.select([])
        h.key(Qt.Key_U)
        assert levels.level_of(h.view) is None and levels.level_of(second) is None
        # Linked cameras: the views go in and out together.
        h.app.run_command("views.link", "Main", second.view_name)
        levels.enter(card, h.view)
        h.refresh()
        assert levels.level_of(second) == card
        assert _drawn(h, "A", second) and not _drawn(h, "C", second)
        assert h.item(link)._states[card]["_ends"] == (None, "A")
        levels.up(view=second)
        assert levels.level_of(h.view) is None and levels.level_of(second) is None
    finally:
        h.close()


def test_new_content_goes_to_the_board_of_the_active_view():
    h = make()
    try:
        card = _board(h)
        second = _second_view(h)
        levels = _levels(h)
        levels.enter(card, h.view)
        h.add_image("D", 600, 0)
        assert h.parent_of("D") == card
        h.app.run_command("wm.focus", tile=second.view_name)
        APP.processEvents()
        assert levels.level is None
        h.add_image("E", 600, 300)
        assert h.parent_of("E") is None, "the active view is on the root board"
    finally:
        h.close()
