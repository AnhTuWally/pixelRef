"""Dragging a big selection as one picture (pixelref/ui/canvas/lift.py)."""

from __future__ import annotations

from contextlib import contextmanager

from harness import APP, make, make_png, wait_for_images
from PySide6.QtCore import QPoint, Qt

COUNT = 160


@contextmanager
def board():
    h = make()
    try:
        path = str(make_png("lift.png", 60, 40))
        with h.app.canvas.batch():
            names = [h.run("import_image", path, [i % 20 * 80 - 780, i // 20 * 60 - 200]) for i in range(COUNT)]
        h.refresh()
        wait_for_images()
        h.select(names)
        APP.processEvents()
        yield h, names
    finally:
        h.close()


def _at(h, name):
    point = h.item(name).scene_content_rect().center()
    return h.vp(point.x(), point.y())


def _grab(h):
    APP.processEvents()
    return h.view.viewport().grab().toImage()


def _places(h, names):
    return [tuple(h.run("get_attr", f"{n}.translate")) for n in names]


def _spot(h, name):
    return _grab(h).pixelColor(_at(h, name))


def test_a_big_selection_moves_as_one_picture_and_lands_once():
    with board() as (h, names):
        canvas = h.app.canvas
        before, start = _places(h, names), _at(h, names[70])
        item = h.item(names[70])
        pos = item.pos()
        red = _spot(h, names[70])
        steps = h.session.revision
        h.drag(start, start + QPoint(37, 23), release=False)
        assert canvas.lift is not None and item.pos() == pos, "the items wait where they were"
        shown = _grab(h)
        assert shown.pixelColor(start + QPoint(37, 23)) == red, "the picture is where the mouse is"
        assert canvas.lift_offset(names[70]).x() == 37.0
        h.mouse("release", start + QPoint(37, 23))
        assert canvas.lift is None and not item.lifted
        assert _places(h, names) == [(x + 37.0, y + 23.0) for x, y in before]
        assert h.session.revision == steps + 1, "one undo step"
        assert _spot(h, names[70]) == red and _spot(h, names[66]) == red
        h.undo()
        assert _places(h, names) == before and _spot(h, names[70]) == red


def test_a_few_items_move_for_real():
    with board() as (h, names):
        h.select(names[:10])
        start = _at(h, names[5])
        pos = h.item(names[5]).pos()
        h.drag(start, start + QPoint(30, 20), release=False)
        assert h.app.canvas.lift is None and h.item(names[5]).pos() != pos
        h.mouse("release", start + QPoint(30, 20))


def test_dragged_back_to_the_start_changes_nothing():
    with board() as (h, names):
        before, start = _places(h, names), _at(h, names[70])
        red = _spot(h, names[70])
        steps = h.session.revision
        h.drag(start, start + QPoint(40, 40), release=False)
        _grab(h)
        h.mouse("move", start, buttons=Qt.LeftButton)
        h.mouse("release", start)
        assert _places(h, names) == before and h.session.revision == steps
        assert _spot(h, names[70]) == red, "and they are drawn again"


def test_what_interrupts_a_drag_finds_the_items_where_they_are_shown():
    with board() as (h, names):
        canvas = h.app.canvas
        before, start, end = _places(h, names), _at(h, names[70]), QPoint(40, 20)
        moved = [(x + 40.0, y + 20.0) for x, y in before]

        # A command that commits the canvas (a script, a shared board)
        h.drag(start, start + end, release=False)
        canvas.flush_pending()
        assert canvas.lift is None and _places(h, names) == moved
        h.mouse("release", start + end)
        assert _places(h, names) == moved
        h.undo()
        assert _places(h, names) == before

        # Another tool
        h.drag(start, start + end, release=False)
        h.set_tool("pen")
        assert canvas.lift is None and h.item(names[0]).pos().x() == before[0][0] + 40.0
        h.set_tool("select")
        canvas.end_interaction("Move")
        h.undo()

        # A move that may not happen (someone else holds an item)
        h.select(names)
        h.drag(start, start + end, release=False)
        canvas.veto_interaction()
        h.mouse("release", start + end)
        APP.processEvents()
        assert canvas.lift is None and _places(h, names) == before
        assert h.item(names[70]).pos().x() == before[70][0] and not h.item(names[70]).lifted


def test_exports_and_zooms_during_the_drag_show_the_items():
    with board() as (h, names):
        start = _at(h, names[70])
        red = _spot(h, names[70])
        h.drag(start, start + QPoint(20, 10), release=False)
        image = h.app.canvas.render_items([h.item(names[70])])
        assert image.pixelColor(30, 20) == red, "a render that isn't a view's has every item"
        h.view.zoom_by(2.0, around_cursor=False)
        rect = h.item(names[70]).scene_content_rect().translated(h.app.canvas.lift_offset(names[70]))
        assert _grab(h).pixelColor(h.vp(rect.center().x(), rect.center().y())) == red
        h.mouse("release", start + QPoint(20, 10))


def test_a_link_between_two_dragged_items_goes_along():
    with board() as (h, names):
        h.run("select", [names[70], names[73]])
        h.run("links.connect_selection")
        h.run("select", [names[0], names[159]])
        h.refresh()
        links = [n for n, node in h.app.canvas.nodes.items() if node["type"] == "link"]
        assert len(links) == 1
        h.select(names)
        start = _at(h, names[110])  # not on the link
        h.drag(start, start + QPoint(20, 10), release=False)
        assert h.item(links[0]).lifted
        h.mouse("release", start + QPoint(20, 10))
        assert not h.item(links[0]).lifted
