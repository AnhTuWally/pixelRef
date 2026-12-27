"""The glass of the pop-up surfaces: the ring menu, the list menu, floating panels, pop-ups, messages.

Glass is a picture of what is behind a surface, blurred and dimmed (:func:`tinted`), with light on its
edges. A :class:`Sheet` gives a widget such a background: a pop-up window photographs the screen as it
opens, a panel lying over the board asks the views below for their picture and asks again once they
have changed and come to rest. The widget's own background must be transparent (see ``theme``).

How clear it is and the colours of its light are the user's (:data:`look`, the ``glass_look`` plugin).

Where colour is judged (the colour picker) there is no glass: tinted surroundings would mislead.
"""

from __future__ import annotations

import ctypes
import time
from typing import Any

from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, QRect, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QBrush, QColor, QGuiApplication, QImage, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap, QTransform,
)
from PySide6.QtWidgets import QMenu, QWidget

SOLID = QColor(12, 16, 26)
# What shows through the glass is dimmed, most where it is brightest (DIM), then multiplied by GLASS, and
# HAZE is added. However bright the board is, the names stay readable; however dark, the glass still
# stands out from it.
DIM = 0.62
GLASS = QColor(182, 190, 208)
HAZE = QColor(13, 19, 31)

SMALL = 5  # a sheet's picture is kept at one fifth of its size
AROUND = 400  # how much more than itself a menu photographs: it grows while searching
BESIDE = 80  # and a panel over the board, for while it is dragged
QUICK = 0.006  # seconds: a picture that took longer is not taken again in the middle of a drag
REST_MS = 120  # a panel looks again when the board has been still this long

# Name -> the light on the edges, and the colour of what is pointed at.
PRESETS = {
    "Neon": ("#22e6ff", "#ff2e88"),
    "Ocean": ("#5ab4ff", "#2f6fed"),
    "Violet": ("#c09cff", "#8b3dff"),
    "Ember": ("#ffb454", "#f0562b"),
    "Mint": ("#5cf2b8", "#12a37a"),
    "Mono": ("#dfe8f2", "#6b7d92"),
}
STRENGTH = 50


def luminance(color: QColor) -> float:
    parts = (c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
             for c in (color.redF(), color.greenF(), color.blueF()))
    return sum(weight * part for weight, part in zip((0.2126, 0.7152, 0.0722), parts))


def mixed(color: QColor, other: QColor, share: float) -> QColor:
    return QColor(*(round(a + (b - a) * share) for a, b in zip(color.getRgb()[:3], other.getRgb()[:3])))


def _until(color: QColor, towards: QColor, enough: Any) -> QColor:
    """``color``, moved ``towards`` another only as far as it takes."""
    for step in range(21):
        result = mixed(color, towards, step / 20)
        if enough(luminance(result)):
            return result
    return towards


class Look(QObject):
    """How the glass looks, everywhere. ``changed`` is emitted after :meth:`set`."""

    changed = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.strength = STRENGTH  # how much shows through: 0 solid, 100 clear
        self.edge, self.highlight = (QColor(name) for name in PRESETS["Neon"])

    def set(self, strength: int | None = None, edge: Any = None, highlight: Any = None) -> None:
        if strength is not None:
            self.strength = max(0, min(100, int(strength)))
        if edge is not None:  # (both are also written with, on dark: never too dark to read)
            self.edge = _until(QColor(edge), QColor("white"), lambda light: light >= 0.18)
        if highlight is not None:
            self.highlight = _until(QColor(highlight), QColor("white"), lambda light: light >= 0.10)
        self.changed.emit()

    @property
    def fill(self) -> QColor:
        """The highlight as a ground for white text."""
        return _until(self.highlight, QColor("black"), lambda light: light <= 0.30)

    @property
    def shade(self) -> int:
        """How dark a sheet is on top of the glass (alpha), for the text on it."""
        if self.strength <= STRENGTH:
            return round(255 - 137 * self.strength / STRENGTH)
        return round(118 - 60 * (self.strength - STRENGTH) / (100 - STRENGTH))

    @property
    def veil(self) -> int:
        """The same for the rings, which have a shade behind each name already."""
        return round(255 * (1 - min(1.0, self.strength / STRENGTH)))

    @property
    def clear(self) -> float:
        """0 up to the usual strength, then up to 1: the glass gets lighter and blurs less."""
        return max(0.0, (self.strength - STRENGTH) / (100 - STRENGTH))

    @property
    def light(self) -> float:
        return 1.0 + 0.25 * self.clear


look = Look()


def alpha(color: QColor, value: int) -> QColor:
    return QColor(color.red(), color.green(), color.blue(), value)


def composited() -> bool:
    """False on an X11 desktop without a compositor, where a see-through window would be black."""
    if QGuiApplication.platformName() != "xcb":
        return True
    try:
        x11 = ctypes.CDLL("libX11.so.6")
        x11.XOpenDisplay.restype = ctypes.c_void_p
        x11.XInternAtom.restype = ctypes.c_ulong
        x11.XInternAtom.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
        x11.XGetSelectionOwner.restype = ctypes.c_ulong
        x11.XGetSelectionOwner.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        x11.XDefaultScreen.argtypes = x11.XCloseDisplay.argtypes = [ctypes.c_void_p]
        display = x11.XOpenDisplay(None)
        if not display:
            return True
        try:
            name = f"_NET_WM_CM_S{x11.XDefaultScreen(display)}".encode()
            return bool(x11.XGetSelectionOwner(display, x11.XInternAtom(display, name, 0)))
        finally:
            x11.XCloseDisplay(display)
    except (OSError, AttributeError):
        return True


def photograph(area: QRect, screen: Any, window: QWidget | None) -> QPixmap:
    """The screen at ``area`` (global coordinates); where it may not be read, ``window`` there."""
    ratio = screen.devicePixelRatio()
    sharp = QPixmap(area.size() * ratio)
    sharp.setDevicePixelRatio(ratio)
    sharp.fill(SOLID)
    shot = QPixmap()
    seen = area.intersected(screen.geometry())
    if QGuiApplication.platformName() in ("xcb", "windows"):
        local = seen.topLeft() - screen.geometry().topLeft()
        shot = screen.grabWindow(0, local.x(), local.y(), seen.width(), seen.height())
    if shot.isNull() and window is not None:  # elsewhere only our own window (macOS would ask the user)
        seen = area.intersected(QRect(window.mapToGlobal(QPoint(0, 0)), window.size()))
        if not seen.isEmpty():
            shot = window.grab(QRect(window.mapFromGlobal(seen.topLeft()), seen.size()))
    if not shot.isNull():
        painter = QPainter(sharp)
        painter.drawPixmap(QRectF(seen.translated(-area.topLeft())), shot, QRectF(shot.rect()))
        painter.end()
    return sharp


def tinted(picture: QPixmap, light: float = 1.0) -> QPixmap:
    """``picture`` as seen through the glass: stronger colours, less light."""
    painter = QPainter(picture)
    painter.setCompositionMode(QPainter.CompositionMode_SoftLight)
    painter.drawPixmap(0, 0, QPixmap(picture))
    painter.end()
    dimmer = picture.toImage().convertToFormat(QImage.Format_RGB32)
    dimmer.invertPixels()
    painter.begin(dimmer)
    painter.fillRect(dimmer.rect(), QColor(255, 255, 255, round(255 * (1 - DIM))))
    painter.end()
    painter.begin(picture)
    painter.setCompositionMode(QPainter.CompositionMode_Multiply)
    painter.drawImage(0, 0, dimmer)
    painter.fillRect(picture.rect(), QColor(*(min(255, round(c * light)) for c in GLASS.getRgb()[:3])))
    painter.setCompositionMode(QPainter.CompositionMode_Plus)
    painter.fillRect(picture.rect(), HAZE)
    painter.end()
    return picture


def frosted(picture: QPixmap, width: int, height: int) -> QPixmap:
    """The glass for an area of ``width`` x ``height``, :data:`SMALL` times smaller than it."""
    blur = round(SMALL * (4 - 2.4 * look.clear))
    for part in (2, SMALL, blur, SMALL * 2, SMALL):  # step by step: that averages every pixel
        if part == 2 and picture.width() <= width // 2:
            continue  # came small already
        picture = picture.scaled(max(1, width // part), max(1, height // part), Qt.IgnoreAspectRatio,
                                 Qt.SmoothTransformation)
    picture.setDevicePixelRatio(1.0)
    return tinted(picture)


def shine(start: QPointF, end: QPointF, strength: float = 1.0) -> QLinearGradient:
    """The light on an edge: from the top left (``start``), a little coming back."""
    light = QLinearGradient(start, end)
    for at, value in ((0.0, 230), (0.3, 90), (0.55, 26), (0.8, 44), (1.0, 120)):
        light.setColorAt(at, QColor(226, 246, 255, round(value * strength)))
    return light


def paint_sheet(painter: QPainter, rect: QRectF, glass: QPixmap | None, area: QRectF, radius: float = 8.0) -> None:
    """A piece of glass at ``rect``. ``glass`` is the picture behind it (:func:`frosted`), which covers
    ``area``; both in the painter's coordinates."""
    painter.save()
    painter.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
    edge = rect.adjusted(0.5, 0.5, -0.5, -0.5)
    shape = QPainterPath()
    shape.addRoundedRect(edge, radius, radius)
    painter.fillPath(shape, SOLID)
    if glass is not None and not glass.isNull() and not area.isEmpty():
        painter.setClipPath(shape)
        painter.drawPixmap(area, glass, QRectF(glass.rect()))
        painter.setClipping(False)
    painter.fillPath(shape, QColor(7, 10, 19, look.shade))
    sheen = QLinearGradient(edge.topLeft(), QPointF(edge.left(), edge.top() + min(90.0, edge.height())))
    sheen.setColorAt(0.0, QColor(214, 240, 255, 30))
    sheen.setColorAt(1.0, QColor(214, 240, 255, 0))
    painter.fillPath(shape, sheen)
    inside = QPainterPath()
    inside.addRoundedRect(edge.adjusted(2, 2, -2, -2), max(1.0, radius - 2), max(1.0, radius - 2))
    painter.strokePath(inside, QPen(QBrush(shine(edge.topLeft(), edge.bottomRight(), 0.22)), 1.0))
    painter.strokePath(shape, QPen(alpha(look.edge, 46), 1.0))
    painter.strokePath(shape, QPen(QBrush(shine(edge.topLeft(), edge.bottomRight(), 0.7)), 1.0))
    # The bright piece of rim that the rings have too.
    painter.setPen(QPen(alpha(look.edge, 200), 2.0, Qt.SolidLine, Qt.FlatCap))
    left = edge.left() + radius + 4
    painter.drawLine(QPointF(left, edge.top() + 0.5), QPointF(left + min(46.0, edge.width() * 0.3), edge.top() + 0.5))
    painter.restore()


class Sheet(QObject):
    """Paints glass behind ``widget``. ``over_board``: canvas views lie behind it, in its parent (a
    view, its viewport, or what holds several; it may move to another); else it is a window of its own, and the screen is behind it."""

    over_board = False  # (also here: a widget being deleted still sends events, when self is empty)

    def __init__(self, widget: QWidget, over_board: bool = False, radius: float = 8.0,
                 movable: bool = False) -> None:
        super().__init__(widget)
        self.widget = widget
        self.over_board = over_board
        self.radius = radius
        self.movable = movable  # a window that can be dragged: it photographs the whole screen
        self._took = 0.0
        self._glass: QPixmap | None = None
        self._area = QRect()  # what the picture covers: global coordinates, or the board's
        self._corners: QPixmap | None = None  # a window's corners show what was behind them
        self._drawn: QPixmap | None = None
        self._drawn_for: Any = None  # the size and place it was drawn for
        self._watched: list[Any] = []
        self._rest = QTimer(self)
        self._rest.setSingleShot(True)
        self._rest.timeout.connect(self.refresh)
        look.changed.connect(self._redraw)
        widget.setProperty("glass", True)
        widget.installEventFilter(self)

    def eventFilter(self, _obj: QObject, event: QEvent) -> bool:  # noqa: N802
        kind = event.type()
        if kind == QEvent.Paint:
            self._paint()
        elif kind == QEvent.Show:
            self.refresh()  # (a window is sent this just before it appears)
        elif self.over_board and kind in (QEvent.Move, QEvent.Resize):
            if self._took < QUICK and not self._area.contains(self.widget.geometry()):
                self.refresh()
            else:
                self._rest.start(REST_MS)
        return False

    def look_again(self) -> None:
        """What is behind changed: once it is at rest, take a new picture."""
        if self.widget.isVisible():
            self._rest.start(REST_MS)

    def _redraw(self) -> None:
        self._drawn = None
        self.widget.update()

    def refresh(self) -> None:
        started = time.perf_counter()
        if self.over_board:
            self._look_at_board()
        else:
            self._look_at_screen()
        self._took = time.perf_counter() - started
        self._redraw()

    def _look_at_screen(self) -> None:
        window = self.widget
        place = QRect(window.pos(), window.size())
        screen = QGuiApplication.screenAt(place.center()) or window.screen()
        self._area = screen.geometry() if self.movable else (
            place.adjusted(-AROUND, -AROUND, AROUND, AROUND).intersected(screen.geometry()))
        if self._area.isEmpty():
            self._glass = None
            return
        parent = window.parentWidget()
        sharp = photograph(self._area, screen, parent.window() if parent is not None else None)
        self._corners = sharp
        self._glass = frosted(sharp, self._area.width(), self._area.height())

    def _look_at_board(self) -> None:
        from .canvas.view import CanvasView

        board = self.widget.parentWidget()
        if board is None:
            return
        area = self.widget.geometry().adjusted(-BESIDE, -BESIDE, BESIDE, BESIDE).intersected(board.rect())
        if area.isEmpty():
            return
        picture = QPixmap(max(1, area.width() // SMALL), max(1, area.height() // SMALL))
        picture.fill(SOLID)
        painter = QPainter(picture)
        above = next((w for w in (board, board.parentWidget()) if isinstance(w, CanvasView)), None)
        for view in [above] if above is not None else board.findChildren(CanvasView):
            if not view.isVisible():
                continue
            if view not in self._watched:
                self._watched = [v for v in self._watched if _alive(v)] + [view]
                view.camera_changed.connect(self.look_again)
                view.app.canvas.scene.content_changed.connect(self.look_again)
            port = view.viewport()
            corner = port.mapTo(board, QPoint(0, 0)) if above is None else port.pos() - board.mapTo(above, QPoint(0, 0))
            place = QRect(corner, port.size())
            seen = area.intersected(place)
            if not seen.isEmpty():
                part = view.render_part(seen.translated(-place.topLeft()), 1 / SMALL)
                painter.drawImage(QRectF((seen.x() - area.x()) / SMALL, (seen.y() - area.y()) / SMALL,
                                         seen.width() / SMALL, seen.height() / SMALL), part)
        painter.end()
        self._area = area
        self._glass = frosted(picture, area.width(), area.height())

    def _paint(self) -> None:
        widget = self.widget
        origin = widget.mapToGlobal(QPoint(0, 0)) if not self.over_board else widget.pos()
        area = self._area.translated(-origin)
        ratio = widget.devicePixelRatioF()
        # Drawn once and kept: a panel is painted again with every frame of the board under it.
        state = (widget.size(), area, ratio)
        if self._drawn is None or self._drawn_for != state:
            self._drawn = QPixmap(widget.size() * ratio)
            self._drawn.setDevicePixelRatio(ratio)
            self._drawn.fill(Qt.transparent)
            painter = QPainter(self._drawn)
            if self._corners is not None:
                painter.drawPixmap(area.topLeft(), self._corners)
            paint_sheet(painter, QRectF(widget.rect()), self._glass, QRectF(area), self.radius)
            painter.end()
            self._drawn_for = state
        painter = QPainter(widget)
        painter.drawPixmap(0, 0, self._drawn)
        painter.end()


def _alive(view: Any) -> bool:
    try:
        view.isVisible()
    except RuntimeError:
        return False
    return True


def glass_menu(menu: QMenu) -> None:
    """Glass for ``menu``, called when it is first styled, or before, which saves styling it
    twice (sub-menus come by themselves)."""
    if menu.property("glass"):
        return
    Sheet(menu)
    if menu.testAttribute(Qt.WA_WState_Polished):
        menu.style().unpolish(menu)  # the style sheet's rules for glass menus apply from now on
        menu.style().polish(menu)
