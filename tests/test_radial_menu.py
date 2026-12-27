"""The canvas right-click menu as rings: what goes where, pointing, searching, the setting."""

from __future__ import annotations

import time

from harness import make
from PySide6.QtCore import QEvent, QPoint, QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QIcon, QMouseEvent, QPixmap
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from pixelref.ui import glass
from pixelref.ui import radial_menu as rm


def pump_until(done, seconds: float = 5.0) -> bool:
    end = time.monotonic() + seconds
    while not done():
        if time.monotonic() > end:
            return False
        QTest.qWait(10)
    return True


def _menu(h) -> rm.RadialMenu:
    return rm.RadialMenu(h.app.build_context_menu(h.view), h.view, h.app.actions.key_of)


def _where(menu, level: int, text: str) -> QPointF:
    ring = menu.rings[level]
    index = next(i for i, e in enumerate(ring.entries) if e.text == text)
    return rm.polar(menu.center, sum(rm.RINGS[level]) / 2, ring.middle(index))


def _send(menu, kind, pos: QPointF, button=Qt.NoButton) -> None:
    QApplication.sendEvent(menu, QMouseEvent(kind, pos, QPointF(menu.mapToGlobal(pos.toPoint())), button,
                                             Qt.NoButton, Qt.NoModifier))


def _all_actions(entries) -> set[str]:
    found = set()
    for entry in entries:
        found |= _all_actions(entry.children()) if entry.leads_on else {entry.text}
    return found


def test_every_menu_entry_is_in_the_rings_and_directions_stay():
    h = make()
    try:
        h.add_image("Img", 0, 0, w=100, h=50)

        def leaves(menu):
            return {path_action[1] for path_action in menu._entries if path_action[0] != "All commands"}

        for names, item, create in (([], None, "Add"), (["Img"], "Image", "Effects")):
            h.select(names)
            source = h.app.build_context_menu(h.view)
            ring = rm.sectors(source, h.app.actions.key_of)
            titles = [e.text for e in ring]
            assert len(ring) == 8 and [titles[i] for i in (0, 2, 4, 6)] == ["View", "Edit", "Select", "File"], titles
            assert titles[1] == create and (item is None or titles[7] == item), titles
            expected = {rm._clean(a.text().split("\t")[0]) for a in leaves(source) if a.isVisible()}
            assert not expected - _all_actions(ring), expected - _all_actions(ring)
    finally:
        h.close()


def test_long_menus_continue_one_ring_further_out():
    entries = [rm.Entry(str(n)) for n in range(30)]
    shown = rm.split_overflow(entries, 12)
    assert len(shown) == 12 and shown[-1].text == "More"
    assert shown[:-1] + shown[-1].entries == entries
    assert rm.split_overflow(entries[:12], 12) == entries[:12]


def test_pointing_outward_opens_rings_and_the_middle_closes_them():
    h = make()
    try:
        h.add_image("Img", 0, 0, w=100, h=50)
        h.select(["Img"])
        menu = _menu(h)
        menu.point_at(_where(menu, 0, "Arrange"))
        menu.point_at(_where(menu, 1, "Transform"))
        assert len(menu.rings) == 3
        menu.point_at(_where(menu, 2, "Flip Horizontal"))
        assert menu.current().text == "Flip Horizontal" and len(menu.rings) == 3
        menu.point_at(_where(menu, 0, "File"))
        assert len(menu.rings) == 2 and menu.current().text == "File"
        menu.point_at(QPointF(menu.center))
        assert len(menu.rings) == 1 and menu.current() is None
        menu.point_at(rm.polar(menu.center, 400, 0))
        assert menu.current() is None, "far outside: nothing"
        menu.grab()  # paints without errors
    finally:
        h.close()


def test_rings_turn_to_stay_on_the_screen():
    h = make()
    try:
        menu = _menu(h)
        menu._screen = QRectF(rm.RADIUS - 220, 0, 2000, 2000)  # little room on the left
        menu.point_at(_where(menu, 0, "File"))
        menu.go(1, next(i for i, e in enumerate(menu.rings[1].entries) if e.text == "More"))
        ring = menu.rings[2]
        for n in range(len(ring.entries)):
            assert menu._screen.contains(rm.polar(menu.center, sum(rm.RINGS[2]) / 2, ring.middle(n))), n
    finally:
        h.close()


def _during_popup(h, act) -> dict:
    """Run ``act(menu)`` once the ring menu is open; what it returned is in ["result"]."""
    seen: dict = {}

    def look():
        popup = QApplication.activePopupWidget()
        if popup is None:
            QTimer.singleShot(20, look)
            return
        seen["popup"] = popup
        try:
            seen["result"] = act(popup)
        finally:
            popup.close()

    QTimer.singleShot(20, look)
    return seen


def test_click_leaves_it_open_and_typing_searches():
    h = make()
    try:
        h.add_image("Img", 0, 0, w=100, h=50)
        h.refresh()
        at = h.view.to_viewport(QPointF(50, 25)).toPoint()

        def act(menu):
            QTest.keyClicks(menu, "rotate clockwise")
            QTest.keyClick(menu, Qt.Key_Return)

        seen = _during_popup(h, act)
        h.mouse("press", at, Qt.RightButton)
        h.mouse("release", at, Qt.RightButton)
        assert isinstance(seen["popup"], rm.RadialMenu)
        assert h.attr("Img", "rotate") == 90.0
    finally:
        h.close()


def test_a_straight_flick_on_edit_lands_on_copy_and_never_on_delete():
    h = make()
    try:
        h.add_image("Img", 0, 0, w=100, h=50)
        h.select(["Img"])
        menu = _menu(h)
        menu.point_at(_where(menu, 0, "Edit"))
        menu.point_at(rm.polar(menu.center, sum(rm.RINGS[1]) / 2, 90))
        assert menu.current().text == "Copy"
        names = [e.text for e in menu.rings[1].entries]
        assert names[0] == "Delete" and names.index("Copy") > 2, names
        # In every sector, straight on is the middle of an entry, not the line between two.
        for index in range(8):
            menu.go(0, index)
            ring, angle = menu.rings[1], menu.rings[0].middle(index)
            ahead = ring.index_at(angle)
            assert ahead is not None and abs((ring.middle(ahead) - angle + 180) % 360 - 180) < 0.01, index
    finally:
        h.close()


def test_crossing_a_neighbour_on_the_way_out_keeps_the_ring_open():
    h = make()
    try:
        h.add_image("Img", 0, 0, w=100, h=50)
        h.select(["Img"])
        menu = _menu(h)
        _send(menu, QEvent.MouseMove, rm.polar(menu.center, 60, 90))
        assert menu.current().text == "Edit"
        ring = menu.rings[1]
        _send(menu, QEvent.MouseMove, rm.polar(menu.center, 85, 45))  # over Effects, moving outward
        assert menu.rings[1] is ring and menu.current().text == "Edit"
        _send(menu, QEvent.MouseMove, rm.polar(menu.center, 125, 40))
        assert menu.rings[1] is ring and menu.path[0] == 2 and len(menu.path) == 2
        _send(menu, QEvent.MouseMove, rm.polar(menu.center, 60, 90))
        _send(menu, QEvent.MouseMove, rm.polar(menu.center, 85, 45))
        assert pump_until(lambda: menu.current().text == "Effects", 1.0), "staying there opens it"
    finally:
        h.close()


def test_moving_straight_across_reaches_the_other_side_of_an_open_ring():
    h = make()
    try:
        h.add_image("Img", 0, 0, w=100, h=50)
        h.select(["Img"])
        menu = _menu(h)

        def across(start: QPointF, end: QPointF) -> None:
            for n in range(1, 13):
                _send(menu, QEvent.MouseMove, start + (end - start) * (n / 12))

        # Two rings: from Paste over Edit, the middle and File to Delete on the other side.
        _send(menu, QEvent.MouseMove, rm.polar(menu.center, 60, 90))
        _send(menu, QEvent.MouseMove, _where(menu, 1, "Paste"))
        ring = menu.rings[1]
        across(_where(menu, 1, "Paste"), _where(menu, 1, "Delete"))
        assert menu.rings[1] is ring and menu.current().text == "Delete"

        # Three rings: over the entries of the second and the first.
        _send(menu, QEvent.MouseMove, _where(menu, 0, "File"))
        assert pump_until(lambda: menu.current() and menu.current().text == "File", 1.0)
        for text in ("More", "Preferences"):
            _send(menu, QEvent.MouseMove, _where(menu, len(menu.rings) - 1, text))
        third = menu.rings[3]
        names = [e.text for e in third.entries]
        across(_where(menu, 3, names[0]), _where(menu, 3, names[-1]))
        # (Entries of the third ring that were passed may have opened a fourth: that closes on arrival.)
        assert pump_until(lambda: menu.current().text == names[-1], 1.0)
        assert menu.rings[3] is third

        # Whatever the way: every entry of the ring is reached from every other.
        for first in names:
            for last in names:
                menu.point_at(_where(menu, 3, first))
                across(_where(menu, 3, first), _where(menu, 3, last))
                menu.point_at(_where(menu, 3, last))  # (settled)
                assert menu.rings[3] is third and menu.current().text == last, (first, last)
                assert len(menu.path) == 4, (first, last)

        # On the way nothing is chosen, and stopping in the middle goes back to the categories.
        _send(menu, QEvent.MouseMove, _where(menu, 0, "View"))
        assert menu.rings[3] is third and menu.current().text == "Preferences"
        menu.grab()
        _send(menu, QEvent.MouseMove, QPointF(menu.center))
        assert pump_until(lambda: len(menu.rings) == 1, 1.0)
    finally:
        h.close()


def test_leaving_the_wheel_and_coming_back_continues_where_it_was():
    h = make()
    try:
        h.add_image("Img", 0, 0, w=100, h=50)
        h.select(["Img"])
        menu = _menu(h)
        _send(menu, QEvent.MouseMove, _where(menu, 0, "Edit"))
        outside = rm.polar(menu.center, 300, 90)
        _send(menu, QEvent.MouseMove, outside)
        _send(menu, QEvent.MouseMove, _where(menu, 1, "Rename…"))
        assert menu.current().text == "Rename…" and len(menu.path) == 2
        menu.show()
        _send(menu, QEvent.MouseButtonPress, outside, Qt.LeftButton)
        _send(menu, QEvent.MouseButtonRelease, outside, Qt.LeftButton)
        assert not menu.isVisible() and menu.chosen is None  # a click outside dismisses
    finally:
        h.close()


def test_menus_are_deleted_after_use():
    from pixelref.ui.command_search import CommandSearchMenu

    h = make()
    try:
        for _ in range(3):
            _during_popup(h, lambda _menu: None)
            h.mouse("press", QPoint(200, 200), Qt.RightButton)
            h.mouse("release", QPoint(200, 200), Qt.RightButton)
        assert pump_until(lambda: not [c for c in h.view.children()
                                       if isinstance(c, (CommandSearchMenu, rm.RadialMenu))])
    finally:
        h.close()


def test_searching_happens_in_the_rings():
    h = make()
    try:
        menu = _menu(h)
        home = menu.rings[0]
        QTest.keyClicks(menu, "zoom")
        assert menu.query == "zoom" and len(menu.rings[0].entries) == 8
        best = menu.current()
        assert best is not None and "Zoom" in best.text and best.where, best
        assert best.action is menu.menu.matches("zoom")[0][1]
        menu.grab()
        menu.point_at(QPointF(menu.center))  # the pointer resting in the middle doesn't lose the best match
        assert menu.current() is best
        menu.point_at(_where(menu, 0, "More"))  # the rest is one ring further out
        assert len(menu.rings) == 2 and menu.rings[1].entries
        QTest.keyClicks(menu, "qqq")
        assert not menu.rings[0].entries and menu.current() is None
        for key in (Qt.Key_Right, Qt.Key_Up, Qt.Key_Down, Qt.Key_Return):
            QTest.keyClick(menu, key)
        menu.point_at(rm.polar(menu.center, 60, 0))
        menu.grab()  # "no match" paints without errors
        QTest.keyClick(menu, Qt.Key_Backspace)
        assert menu.query == "zoomqq"
        QTest.keyClick(menu, Qt.Key_Escape)
        assert menu.query == "" and menu.rings == [home]
    finally:
        h.close()


def test_right_drag_pans_however_long_the_button_was_held():
    h = make()
    try:
        before = h.view.center()
        h.mouse("press", QPoint(200, 200), Qt.RightButton)
        QTest.qWait(400)
        assert QApplication.activePopupWidget() is None, "only a click opens the menu"
        for n in range(1, 5):
            h.mouse("move", QPoint(200 + n * 10, 200), buttons=Qt.RightButton)
        assert QApplication.activePopupWidget() is None
        h.mouse("release", QPoint(240, 200), Qt.RightButton)
        assert h.view.center() != before
    finally:
        h.close()


def test_the_list_menu_can_be_chosen_and_is_remembered():
    from pixelref.ui.command_search import CommandSearchMenu

    h = make()
    try:
        assert h.app.actions.get("navigation.radial_menu").isChecked()
        assert h.run("navigation.radial_menu") is False
        assert h.app.settings.value("plugins/navigation/radial_menu", None, bool) is False
        seen = _during_popup(h, lambda _menu: None)
        h.mouse("press", QPoint(200, 200), Qt.RightButton)
        h.mouse("release", QPoint(200, 200), Qt.RightButton)
        assert isinstance(seen["popup"], CommandSearchMenu)
    finally:
        h.close()


def _contrast(one: QColor, other: QColor) -> float:
    def light(color: QColor) -> float:
        parts = (c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
                 for c in (color.redF(), color.greenF(), color.blueF()))
        return sum(weight * part for weight, part in zip((0.2126, 0.7152, 0.0722), parts))

    high, low = sorted((light(one), light(other)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def test_names_stay_readable_on_glass_over_any_board():
    make().close()
    for name in ("white", "#c0c0c0", "#808080", "yellow", "cyan", "magenta", "#1a1b1f", "black"):
        picture = QPixmap(20, 20)
        picture.fill(QColor(name))
        pane = glass.tinted(picture).toImage().pixelColor(9, 9)
        assert _contrast(rm.TEXT, pane) >= 4.5, (name, pane.name())
        assert _contrast(rm.DISABLED, pane) >= 2.5, (name, pane.name())


def test_the_light_follows_the_pointer_without_redrawing_the_glass():
    h = make()
    try:
        menu = _menu(h)
        menu.popup(h.view.mapToGlobal(h.view.rect().center()))
        assert pump_until(lambda: not menu._ticker.isActive())
        one = _where(menu, 0, "Edit")
        _send(menu, QEvent.MouseMove, one)
        assert pump_until(lambda: not menu._ticker.isActive())
        before, kept = menu.grab().toImage(), menu.rings[0].layers
        assert kept is not None
        _send(menu, QEvent.MouseMove, one + QPointF(14, 0))
        after = menu.grab().toImage()
        assert menu.current().text == "Edit" and before != after
        assert menu.rings[0].layers is kept
        menu.close()
    finally:
        h.close()


def test_icons_are_as_bright_as_the_names_and_swatches_keep_their_colour():
    make().close()
    grey, swatch = QPixmap(16, 16), QPixmap(16, 16)
    grey.fill(QColor("#9aa0aa"))
    swatch.fill(QColor("#e04040"))
    assert rm._icon_picture(QIcon(grey), rm.TEXT, 1.0).toImage().pixelColor(8, 8) == rm.TEXT
    assert rm._icon_picture(QIcon(grey), rm.DISABLED, 1.0).toImage().pixelColor(8, 8) == rm.DISABLED
    assert rm._icon_picture(QIcon(swatch), rm.TEXT, 1.0).toImage().pixelColor(8, 8) == QColor("#e04040")


def test_a_ring_fans_out_and_the_chosen_piece_flashes_before_it_closes():
    h = make()
    try:
        h.add_image("Img", 0, 0, w=100, h=50)
        h.select(["Img"])
        menu = _menu(h)
        menu.popup(h.view.mapToGlobal(h.view.rect().center()))
        menu.point_at(_where(menu, 0, "Edit"))
        ring = menu.rings[1]
        names = [e.text for e in ring.entries]
        ring.opened = time.monotonic() - rm.OPEN_SECONDS / 2
        assert menu._progress(1, names.index("Copy")) > menu._progress(1, names.index("Delete"))
        ring.opened = 0.0
        assert menu._progress(1, names.index("Delete")) == 1.0
        menu.point_at(_where(menu, 1, "Copy"))
        menu.choose(menu.current())
        assert menu.chosen.text() and menu.isVisible() and menu._flash.isActive()
        _send(menu, QEvent.MouseMove, _where(menu, 1, "Delete"))
        assert menu.current().text == "Copy", "the choice is made"
        assert pump_until(lambda: not menu.isVisible())
    finally:
        h.close()
