"""The glass behind the list menu, floating panels and messages: it shows the board, and keeps up with it."""

from __future__ import annotations

import time

from harness import make
from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, Qt
from PySide6.QtGui import QColor, QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFrame, QMenu

from pixelref.ui import glass


def _until(done, seconds: float = 5.0) -> bool:
    end = time.monotonic() + seconds
    while not done():
        if time.monotonic() > end:
            return False
        QTest.qWait(10)
    return True


def _middle(h) -> tuple[float, float]:
    center = h.item("Img").sceneBoundingRect().center()
    return center.x(), center.y()


def _redness(picture) -> int:
    pixel = picture.toImage().pixelColor(picture.width() // 2, picture.height() // 2)
    return pixel.red() - pixel.blue()


def test_a_part_of_the_board_is_the_same_part_with_and_without_tiles():
    h = make()
    try:
        h.add_image("Img", 0, 0, w=400, h=400)
        view = h.view
        view.set_camera(_middle(h), zoom=1.0)
        middle = view.viewport().rect().center()
        plain = view.uses_tiles
        for tiles in (False, True):
            view.uses_tiles = lambda tiles=tiles: tiles
            part = view.render_part(QRect(middle - QPoint(50, 50), middle + QPoint(49, 49)), 0.2)
            assert (part.width(), part.height()) == (20, 20)
            seen, wanted = part.pixelColor(10, 10), view.render_frame(False).pixelColor(middle)
            assert abs(seen.red() - wanted.red()) < 12 and seen != QColor(*view.background_spec().color), tiles
        view.uses_tiles = plain
    finally:
        h.close()


def test_a_floating_panel_shows_the_board_behind_it_and_follows_it():
    h = make()
    try:
        h.add_image("Img", 0, 0, w=900, h=900)
        h.view.set_camera(_middle(h), zoom=1.0)
        h.run("panels.set_mode", "outliner", "floating")
        card = h.app.panels.cards["outliner"]
        assert card.property("glass") and _until(lambda: card.glass._glass is not None)
        card.glass.refresh()
        over = _redness(card.glass._glass)
        h.view.set_camera((9000.0, 0.0), zoom=1.0)
        assert _until(lambda: abs(_redness(card.glass._glass) - over) > 20), "it looks again once the board rests"
    finally:
        h.close()


def test_every_menu_and_submenu_gets_glass_once():
    h = make()
    try:
        plain = QMenu(h.window)  # as any plugin makes one
        plain.addAction("One")
        sub = plain.addMenu("More")
        sub.addAction("Two")
        for menu in (plain, sub, h.app.build_context_menu(h.view)):
            for _ in range(2):
                menu.popup(QPoint(20, 20))
                QTest.qWait(20)
                assert menu.property("glass") and len(
                    menu.findChildren(glass.Sheet, options=Qt.FindDirectChildrenOnly)) == 1
                menu.close()
    finally:
        h.close()


def test_a_message_has_glass_and_its_buttons_still_work():
    h = make()
    try:
        ran = []
        h.view.show_toast("Changed", None, 0, [("Reload", lambda: ran.append(1))])
        assert h.view._toast["glass"] is not None
        h.view.render_frame()
        assert h.view._press_toast(h.view._toast["hits"][0][0].center())
        assert ran == [1] and h.view._toast is None
    finally:
        h.close()


def test_the_quick_edit_bar_shows_what_is_behind_it():
    h = make()
    try:
        h.add_image("Big", 0, 0, w=2400, h=2400)
        h.add_image("Img", 0, 0, w=100, h=60)
        h.view.set_camera((0.0, 0.0), zoom=1.0)
        h.select(["Img"])
        assert _until(lambda: any(b.isVisible() for b in h.view.findChildren(QFrame, "quickEditBar")))
        bar = h.view.findChild(QFrame, "quickEditBar")
        bar.glass.refresh()
        board = h.view.render_frame(False).pixelColor(bar.geometry().center() - h.view.viewport().pos())
        assert board != QColor(*h.view.background_spec().color), "it lies over the picture"
        assert _redness(bar.glass._glass) * (board.red() - board.blue()) > 0, "and has its colour"
    finally:
        h.close()


def test_glass_follows_its_widget_to_another_view():
    h = make()
    try:
        bar = QFrame()
        sheet = glass.Sheet(bar, over_board=True)
        sheet.refresh()  # nothing behind it yet
        assert sheet._glass is None
        bar.setParent(h.view.viewport())
        bar.setGeometry(20, 20, 200, 40)
        bar.show()
        assert sheet._glass is not None and h.view in sheet._watched
    finally:
        h.close()


def test_a_popup_panel_is_dragged_by_its_title():
    h = make()
    try:
        popup = h.app.panels.popup("outliner", QPoint(100, 100))
        before, title = popup.pos(), popup.header.title
        start = title.rect().center()
        QTest.mousePress(title, Qt.LeftButton, pos=start)
        end = QPointF(title.mapToGlobal(start) + QPoint(60, 40))
        QApplication.sendEvent(title, QMouseEvent(QEvent.MouseMove, QPointF(start), end, Qt.LeftButton,
                                                  Qt.LeftButton, Qt.NoModifier))
        assert popup.pos() - before == QPoint(60, 40)
        QTest.mouseRelease(title, Qt.LeftButton, pos=start)
        assert popup.isVisible()
        popup.close()
    finally:
        h.close()
