"""The canvas right-click menu as rings: categories around the pointer, their entries further out.

It shows an ordinary :class:`CommandSearchMenu` (the one the menu registry builds), so plugins add to
it without knowing about it. Eight sectors sit at fixed directions (:data:`SECTORS`), whatever is
selected, so that a direction can be learned. Pointing at a sector opens its entries as the next ring
outward, and so on; entries that don't fit in a ring wait one ring further, behind *More*.

Two ways to use it: a right click leaves it open for clicking, and holding the button opens it for
one press-move-release gesture (letting go chooses). Typing searches every command: the hub shows
what was typed and the rings the matches, best first from the top. A label beside the entry pointed
at gives its full name, its shortcut and, for a match, where it lives. The glass is a blurred picture of what is under the menu, taken when it opens.

Angles are in degrees, clockwise from straight up.
"""

from __future__ import annotations

import ctypes
import logging
import math
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Callable, Iterator

from PySide6.QtCore import QEvent, QEventLoop, QPoint, QPointF, QRect, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import (
    QAction, QBrush, QColor, QCursor, QFont, QFontMetricsF, QGuiApplication, QIcon, QKeySequence, QPainter,
    QPainterPath, QPen, QPixmap, QRadialGradient, QTransform,
)
from PySide6.QtWidgets import QMenu, QWidget, QWidgetAction

from .command_search import CommandSearchMenu, _clean
from .icons import icon

logger = logging.getLogger(__name__)

HUB = 31.0  # radius of the middle
RINGS = ((35.0, 98.0), (101.0, 154.0), (157.0, 209.0), (212.0, 262.0), (265.0, 313.0), (316.0, 362.0))
RADIUS = 400  # half the size of the window that holds the rings
ENTRY_WIDTH = 70.0  # the room an entry gets along its ring
MOVED = 5.0  # pointer travel before the menu reacts to it
BEYOND = 22.0  # how far outside the last ring a pointer still points at it (any distance while holding)
OPEN_SECONDS = 0.12
# A pointer on its way across the rings changes nothing it passes over: what is open closes only where
# the pointer moves less than SETTLED pixels in SETTLE_MS (or where it clicks).
SETTLE_MS = 90
SETTLED = 12.0
MATCHES = 18  # what the first two rings hold

CYAN = QColor("#22e6ff")
MAGENTA = QColor("#ff2e88")
TEXT = QColor("#e6f6ff")
GLASS = QColor(9, 14, 27, 172)
SOLID = QColor(12, 16, 26)

ITEM, EDIT = "Item", "Edit"
# Clockwise from the top: title, icon, the sub-menus and the actions (by key) that belong there. Other
# sub-menus (Image, Text, Page, a plugin's own...) go to Item and other actions to Edit.
SECTORS: tuple[tuple[str, str, tuple[str, ...], tuple[str, ...]], ...] = (
    ("View", "eye", ("View",), ()),
    ("Create", "plus", ("Add", "Effects"), ()),
    (EDIT, "copy", ("More",), ()),
    ("Arrange", "transform", ("Tools", "Transform", "Order", "Organize", "Arrange"), ()),
    ("Select", "select_all", ("Select",), ("select.all", "find.show", "navigation.frame_all")),
    ("App", "window", ("Window", "Scripts", "Help"), ("hood.graph_selected",)),
    ("File", "folder", ("File",), ()),
    (ITEM, "image", (), ()),
)
# The Edit ring from one end to the other (by action key). The middle is where a straight flick lands:
# Copy and Paste sit there and Delete at the far end. Actions not named here come after Duplicate.
EDIT_ORDER = (
    ("clipboard.delete",), ("inspector.edit_attributes", "outliner.rename"),
    ("clipboard.cut", "clipboard.copy", "clipboard.paste", "clipboard.duplicate"), ("",), ("outliner.lock", "outliner.hide"),
)
# Sub-menus whose entries stand in the sector's ring themselves, next to what else is there.
INLINE = ("Tools", "Select")


@dataclass
class Entry:
    text: str
    icon: Any = None  # QIcon
    action: QAction | None = None  # what choosing it triggers (None: it only leads outward)
    submenu: QMenu | None = None
    entries: list["Entry"] = field(default_factory=list)
    divided: bool = False  # a separator stood before it
    where: str = ""  # a search match: the sub-menu it lives in

    @property
    def leads_on(self) -> bool:
        return bool(self.entries) or self.submenu is not None

    @property
    def enabled(self) -> bool:
        return self.leads_on or (self.action is not None and self.action.isEnabled())

    def children(self) -> list["Entry"]:
        if self.submenu is not None:
            self.submenu.aboutToShow.emit()  # some menus are filled when they open
            return menu_entries(self.submenu)
        return self.entries


def menu_entries(menu: QMenu) -> list[Entry]:
    found: list[Entry] = []
    divided = False
    for action in menu.actions():
        if action.isSeparator():
            divided = bool(found)
            continue
        text = _clean(action.text().split("\t")[0])
        if isinstance(action, QWidgetAction) or not action.isVisible() or not text:
            continue
        submenu = action.menu()
        if submenu is not None and not action.isEnabled():
            found.append(Entry(text, action.icon(), action, divided=divided))
        else:
            found.append(Entry(text, action.icon(), None if submenu else action, submenu, divided=divided))
        divided = False
    return found


def sectors(menu: QMenu, key_of: Callable[[QAction], str | None] = lambda _action: None) -> list[Entry]:
    """The first ring: one entry per :data:`SECTORS`, in order, empty ones included."""
    groups: dict[str, list[Entry]] = {title: [] for title, *_rest in SECTORS}
    by_menu = {name: title for title, _icon, menus, _keys in SECTORS for name in menus}
    by_key = {key: title for title, _icon, _menus, keys in SECTORS for key in keys}
    for entry in menu_entries(menu):
        if entry.leads_on:
            groups[by_menu.get(entry.text, ITEM)].append(entry)
        else:
            key = key_of(entry.action) if entry.action is not None else None
            groups[by_key.get(key or "", EDIT)].append(entry)
    ring = []
    for title, icon_name, *_rest in SECTORS:
        group = groups[title]
        if title == EDIT:
            group = _in_edit_order(group, key_of)
        if len(group) == 1 and group[0].leads_on:
            title = group[0].text  # e.g. "Image" instead of "Item"
            group = group[0].children()
        else:
            group = [e for entry in group
                     for e in (entry.children() if entry.leads_on and entry.text in INLINE else [entry])]
        ring.append(Entry(title, icon(icon_name), entries=group))
    return ring


def _in_edit_order(entries: list[Entry], key_of: Callable[[QAction], str | None]) -> list[Entry]:
    places = {key: (block, n) for block, keys in enumerate(EDIT_ORDER) for n, key in enumerate(keys)}

    def place(entry: Entry) -> tuple[int, int]:
        if entry.leads_on:
            return len(EDIT_ORDER), 0
        return places.get(key_of(entry.action) or "", places[""])

    ordered = sorted(entries, key=place)
    for before, entry in zip([None, *ordered], ordered):
        entry.divided = before is not None and place(before)[0] != place(entry)[0]
    return ordered


def split_overflow(entries: list[Entry], room: int) -> list[Entry]:
    """At most ``room`` entries; the rest go behind a last one that leads further out."""
    if len(entries) <= room:
        return entries
    return entries[:room - 1] + [Entry("More", icon("more"), entries=entries[room - 1:])]


def room_in(level: int) -> int:
    inner, outer = RINGS[level]
    return int(math.pi * (inner + outer) / ENTRY_WIDTH)


def polar(center: QPointF, radius: float, angle: float) -> QPointF:
    a = math.radians(angle)
    return QPointF(center.x() + radius * math.sin(a), center.y() - radius * math.cos(a))


@dataclass
class Ring:
    entries: list[Entry]
    start: float  # angle where the first entry begins
    step: float  # each entry's share of the circle
    opened: float = 0.0
    opener: int = 0  # the entry of the ring before it that leads here
    layers: tuple[QPixmap, QPixmap] | None = None  # the drawn glass and names, kept while it is open

    def index_at(self, angle: float) -> int | None:
        index = int(((angle - self.start) % 360.0) // self.step)
        return index if index < len(self.entries) else None

    def middle(self, index: int) -> float:
        return self.start + (index + 0.5) * self.step


def _composited() -> bool:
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


class RadialMenu(QWidget):
    def __init__(self, menu: CommandSearchMenu, parent: QWidget,
                 key_of: Callable[[QAction], str | None] = lambda _action: None) -> None:
        super().__init__(parent, Qt.Popup | Qt.FramelessWindowHint | Qt.NoDropShadowWindowHint)
        self.setObjectName("radialMenu")
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_NoSystemBackground)
        self.setStyleSheet("#radialMenu { background: transparent; }")
        self.setMouseTracking(True)
        self.setCursor(Qt.ArrowCursor)
        self.setFixedSize(RADIUS * 2, RADIUS * 2)
        self.menu = menu
        self.center = QPointF(RADIUS, RADIUS)
        self.caption = next((str(a.property("header_text")) for a in menu.actions()
                             if a.property("is_section_header")), "")
        self.rings: list[Ring] = [Ring(sectors(menu, key_of), -22.5, 45.0)]
        self.path: list[int] = []  # the entry pointed at in each ring
        self.holding = False
        self.chosen: QAction | None = None
        self.help_action: QAction | None = None
        self.searching = False
        self.query = ""
        self._home = self.rings[0]  # the categories, for when the search is cleared
        self._start = QPointF(self.center)  # where the pointer was when the menu opened
        self._moved = False
        self._left_hub = False
        self._pressed = False
        self._last = QPointF(self.center)
        self._passing: tuple[int, int] | None = None  # the entry a travelling pointer is over
        self._settle_from = QPointF(self.center)
        self._settle = QTimer(self)
        self._settle.setSingleShot(True)
        self._settle.setInterval(SETTLE_MS)
        self._settle.timeout.connect(lambda: self.point_at(self._last))
        self._screen = QRectF()  # the usable screen, in the menu's coordinates
        self._glass = QPixmap()
        self._backdrop: QPixmap | None = None  # drawn behind everything when windows can't be see-through
        self._loop: QEventLoop | None = None
        self._ticker = QTimer(self)
        self._ticker.setInterval(16)
        self._ticker.timeout.connect(self._tick)

    # ---- Opening & closing ---------------------------------------------------------------------

    def exec(self, global_pos: QPoint, hold: bool = False, search: bool = False) -> None:
        """Show the menu around ``global_pos`` until something is chosen or it is dismissed; the
        outcome is in ``chosen`` or ``help_action``. ``hold``: the mouse button is down, and letting
        go chooses. ``search``: the hub asks for text from the start (typing works either way)."""
        self.searching = search
        self.popup(global_pos, hold)
        self._loop = QEventLoop()
        self._loop.exec()
        self._loop = None

    def popup(self, global_pos: QPoint, hold: bool = False) -> None:
        screen = QGuiApplication.screenAt(global_pos) or self.parentWidget().screen()
        usable = screen.availableGeometry()
        center = QPoint(*(self._inside(value, low, size) for value, low, size in (
            (global_pos.x(), usable.x(), usable.width()), (global_pos.y(), usable.y(), usable.height()))))
        corner = center - QPoint(RADIUS, RADIUS)
        self.holding = hold
        self._screen = QRectF(usable.translated(-corner))
        self._take_backdrop(screen, QRect(corner, self.size()))
        if center != global_pos:  # near an edge: the pointer comes along, so directions stay true
            QCursor.setPos(screen, center)
            if QCursor.pos() != center:  # not allowed here (Wayland)
                self._start = QPointF(global_pos - corner)
        self.rings[0].opened = time.monotonic()
        self.move(corner)
        self.show()
        self.setFocus(Qt.PopupFocusReason)
        self._ticker.start()

    @staticmethod
    def _inside(value: int, low: int, size: int) -> int:
        margin = min(int(RINGS[1][1]) + 8, size // 2)
        return max(low + margin, min(low + size - margin, value))

    def _take_backdrop(self, screen: Any, area: QRect) -> None:
        """Blur what is under ``area`` (global coordinates) for the glass."""
        ratio = screen.devicePixelRatio()
        sharp = QPixmap(area.size() * ratio)
        sharp.setDevicePixelRatio(ratio)
        sharp.fill(SOLID)
        painter = QPainter(sharp)
        shot = QPixmap()
        seen = area.intersected(screen.geometry())
        if QGuiApplication.platformName() in ("xcb", "windows"):
            local = seen.topLeft() - screen.geometry().topLeft()
            shot = screen.grabWindow(0, local.x(), local.y(), seen.width(), seen.height())
        if shot.isNull():  # elsewhere only our own window may be read (macOS would ask the user)
            window = self.parentWidget().window()
            seen = area.intersected(QRect(window.mapToGlobal(QPoint(0, 0)), window.size()))
            if not seen.isEmpty():
                shot = window.grab(QRect(window.mapFromGlobal(seen.topLeft()), seen.size()))
        if not shot.isNull():
            painter.drawPixmap(QRectF(seen.translated(-area.topLeft())), shot, QRectF(shot.rect()))
        painter.end()
        small = sharp
        for size in (RADIUS // 2, RADIUS // 4, RADIUS // 10):  # shrinking step by step averages every pixel
            small = small.scaled(size, size, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
        self._glass = small.scaled(RADIUS, RADIUS, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
        self._glass.setDevicePixelRatio(1.0)
        self._backdrop = None if _composited() else sharp

    def hideEvent(self, event: Any) -> None:  # noqa: N802
        super().hideEvent(event)
        self._ticker.stop()
        self._settle.stop()
        if self._loop is not None:
            self._loop.quit()

    # ---- Pointing ------------------------------------------------------------------------------

    def search(self, query: str) -> None:
        """Show the commands matching ``query`` in the rings, or the categories when it is empty."""
        self.query = query
        self.searching = True
        self._settle.stop()
        self._passing = None
        self.path = []
        text = query.strip()
        if not text:
            self.rings = [self._home]
        else:
            found = [Entry(_clean(action.text().split("\t")[0]), action.icon(), action, where=where)
                     for where, action in self.menu.matches(text, MATCHES)]
            self.rings = [Ring(split_overflow(found, 8), -22.5, 45.0)]
            self._point_at_best()
        self.update()

    def _point_at_best(self) -> None:
        best = next((n for n, e in enumerate(self.rings[0].entries) if e.enabled and not e.leads_on), None)
        if best is not None:
            self.go(0, best)

    def current(self) -> Entry | None:
        return self.rings[len(self.path) - 1].entries[self.path[-1]] if self.path else None

    def trail(self) -> list[int]:
        """The entries that opened the rings there are, from the first ring outward."""
        return [ring.opener for ring in self.rings[1:]]

    def level_at(self, radius: float) -> int | None:
        """The ring at a distance from the middle: None in the hub and outside of all rings."""
        if radius < HUB:
            return None
        last = len(self.rings) - 1
        if not self.holding and radius > RINGS[last][1] + BEYOND:
            return None
        return next((n for n in range(last) if radius < RINGS[n + 1][0]), last)

    def hit(self, pos: QPointF) -> tuple[int | None, int | None]:
        """The ring at ``pos`` and the entry in it; None for what isn't there."""
        offset = pos - self.center
        level = self.level_at(math.hypot(offset.x(), offset.y()))
        if level is None:
            return None, None
        return level, self.rings[level].index_at(math.degrees(math.atan2(offset.x(), -offset.y())))

    def point_at(self, pos: QPointF) -> None:
        self._settle.stop()
        before = (self.path, len(self.rings)) if self._passing is None else None
        self._passing = None
        offset = pos - self.center
        radius = math.hypot(offset.x(), offset.y())
        if radius < HUB:
            self.path = []
            del self.rings[1:]
            if self.query.strip():
                self._point_at_best()  # what Enter chooses
        else:
            self._left_hub = True
            level, index = self.hit(pos)
            if level is None or index is None:
                # Beside the entries or outside: what is open stays, for when the pointer comes back.
                self.path = self.trail()
            else:
                self.go(level, index)
        if (self.path, len(self.rings)) != before:
            self.update()

    def go(self, level: int, index: int) -> None:
        """Point at an entry of an open ring; one that leads on opens the next ring."""
        path = self.trail()[:level] + [index]
        if self.path == path:
            return
        if level + 1 >= len(self.rings) or self.rings[level + 1].opener != index:
            del self.rings[level + 1:]
            entry = self.rings[level].entries[index]
            if entry.leads_on and level + 1 < len(RINGS):
                self._open_ring(level + 1, entry.children(), index)
        self.path = path
        self.update()

    def _open_ring(self, level: int, entries: list[Entry], opener: int) -> None:
        if not entries:
            return
        towards = self.rings[level - 1].middle(opener)
        room = room_in(level)
        if level + 1 < len(RINGS):
            entries = split_overflow(entries, room)
        step = 360.0 / max(room, len(entries))  # (the last ring has nowhere to continue: it squeezes)
        straight = (len(entries) - 1) // 2  # the entry straight on: never the line between two
        if math.sin(math.radians(towards)) < -0.01:
            entries = entries[::-1]  # on the left, clockwise goes up: read from top to bottom there too
            straight = len(entries) - 1 - straight
        radius = sum(RINGS[level]) / 2
        half = step * (straight + 0.5)

        def hidden(shift: float) -> int:
            first = towards + shift - half + step / 2
            return sum(not self._screen.adjusted(36, 24, -36, -24).contains(
                polar(self.center, radius, first + n * step)) for n in range(len(entries)))

        # Centred on what it belongs to, or turned just enough to stay on the screen.
        shifts = [0.0] + [sign * n * step for n in range(1, int(180 / step) + 1) for sign in (1, -1)]
        shift = 0.0 if self._screen.isNull() else min(shifts, key=hidden)
        self.rings.append(Ring(entries, towards + shift - half, step, time.monotonic(), opener))
        self._ticker.start()

    # ---- Mouse ---------------------------------------------------------------------------------

    def mouseMoveEvent(self, event: Any) -> None:  # noqa: N802
        pos = event.position()
        if not self._moved:
            travel = pos - self._start
            if math.hypot(travel.x(), travel.y()) < MOVED:
                return
            self._moved = True
        self._last = pos
        if not self._closes_rings(pos):
            self.point_at(pos)
            return
        travel = pos - self._settle_from
        if not self._settle.isActive() or math.hypot(travel.x(), travel.y()) > SETTLED:
            self._settle_from = pos
            self._settle.start()
        # Meanwhile nothing is chosen, and the entry passed over is only outlined.
        level, index = self.hit(pos)
        passing = (level, index) if level is not None and index is not None else None
        opened = self.trail()
        if (passing, opened) != (self._passing, self.path):
            self._passing, self.path = passing, opened
            self.update()

    def _closes_rings(self, pos: QPointF) -> bool:
        """Whether pointing at ``pos`` would close a ring that is open."""
        if len(self.rings) == 1:
            return False
        offset = pos - self.center
        if math.hypot(offset.x(), offset.y()) < HUB:
            return True
        level, index = self.hit(pos)
        return (level is not None and index is not None and level < len(self.rings) - 1
                and index != self.rings[level + 1].opener)

    def mousePressEvent(self, event: Any) -> None:  # noqa: N802
        self._pressed = self._moved = True
        self.point_at(event.position())

    def mouseReleaseEvent(self, event: Any) -> None:  # noqa: N802
        held, self.holding = self.holding, False
        pressed, self._pressed = self._pressed, False
        if held:
            if not self._left_hub:
                return  # held and let go in place: stay open for clicking
        elif not pressed:
            return  # the end of a click that began before the menu was there
        if self._settle.isActive():
            self.point_at(event.position())
        offset = event.position() - self.center
        if math.hypot(offset.x(), offset.y()) < HUB:
            if held or event.button() != Qt.LeftButton:
                self.close()
            else:
                self.searching = True
                self.update()
            return
        entry = self.current()
        if entry is None or self.level_at(math.hypot(offset.x(), offset.y())) is None:
            self.close()
        else:
            self.choose(entry)

    def choose(self, entry: Entry) -> None:
        if entry.leads_on or not entry.enabled:
            return
        self.chosen = entry.action
        self.close()

    # ---- Keyboard ------------------------------------------------------------------------------

    def event(self, event: Any) -> bool:
        if event.type() == QEvent.ShortcutOverride:  # letters are for the search, not for shortcuts
            event.accept()
            return True
        return super().event(event)

    def keyPressEvent(self, event: Any) -> None:  # noqa: N802
        key = event.key()
        entry = self.current()
        if key == Qt.Key_Escape:
            if self.query:
                self.search("")
            else:
                self.close()
        elif key == Qt.Key_Backspace:
            if self.query:
                self.search("" if event.modifiers() & Qt.ControlModifier else self.query[:-1])
        elif not self.rings[0].entries and key in (Qt.Key_Left, Qt.Key_Right, Qt.Key_Up, Qt.Key_Down,
                                                   Qt.Key_Return, Qt.Key_Enter):
            pass  # no match: nothing to go to
        elif key in (Qt.Key_Left, Qt.Key_Right):
            level = max(0, len(self.path) - 1)
            count = len(self.rings[level].entries)
            step = 1 if key == Qt.Key_Right else -1
            self.go(level, (self.path[level] + step) % count if self.path else 0)
        elif key == Qt.Key_Up or (key in (Qt.Key_Return, Qt.Key_Enter) and (entry is None or entry.leads_on)):
            if not self.path:
                self.go(0, 0)
            elif len(self.rings) > len(self.path):
                level = len(self.path)
                ahead = self.rings[level].index_at(self.rings[level - 1].middle(self.path[-1]))
                self.go(level, ahead if ahead is not None else 0)
        elif key == Qt.Key_Down:
            if len(self.path) > 1:
                self.go(len(self.path) - 2, self.path[-2])
        elif key in (Qt.Key_Return, Qt.Key_Enter):
            self.choose(entry)
        elif key == Qt.Key_F1:
            if entry is not None and entry.action is not None:
                self.help_action = entry.action
                self.close()
        elif event.text() and event.text().isprintable() and (self.query or event.text().strip()):
            self.search(self.query + event.text())

    # ---- Drawing -------------------------------------------------------------------------------

    def _tick(self) -> None:
        if time.monotonic() - max(ring.opened for ring in self.rings) > OPEN_SECONDS:
            self._ticker.stop()
        self.update()

    @staticmethod
    def _progress(ring: Ring) -> float:
        t = min(1.0, (time.monotonic() - ring.opened) / OPEN_SECONDS)
        return 1.0 - (1.0 - t) ** 3

    def _wedge(self, inner: float, outer: float, start: float, end: float, gap: float = 1.5) -> QPainterPath:
        """A piece of a ring, with the same gap in pixels to its neighbours at both edges."""
        path = QPainterPath()
        out_gap, in_gap = math.degrees(gap / outer), math.degrees(gap / inner)
        c = self.center
        outer_box = QRectF(c.x() - outer, c.y() - outer, outer * 2, outer * 2)
        inner_box = QRectF(c.x() - inner, c.y() - inner, inner * 2, inner * 2)
        path.arcMoveTo(outer_box, 90.0 - start - out_gap)
        path.arcTo(outer_box, 90.0 - start - out_gap, -(end - start - 2 * out_gap))
        path.arcTo(inner_box, 90.0 - end + in_gap, end - start - 2 * in_gap)
        path.closeSubpath()
        return path

    def _arc(self, painter: QPainter, radius: float, start: float, span: float) -> None:
        c = self.center
        painter.drawArc(QRectF(c.x() - radius, c.y() - radius, radius * 2, radius * 2),
                        round((90.0 - start) * 16), round(-span * 16))

    def paintEvent(self, _event: Any) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        if self._backdrop is not None:
            painter.drawPixmap(0, 0, self._backdrop)
        glass = self._glass_brush()
        levels = range(len(self.rings))
        for level in reversed(levels):  # a new ring grows out from under the last
            with self._growing(painter, self.rings[level]):
                self._draw_layer(painter, level, 0)
                if level < len(self.path):
                    self._draw_piece(painter, level, self.path[level], glass, on=True)
        if self._passing is not None:
            level, index = self._passing
            ring = self.rings[level]
            start = ring.start + index * ring.step
            wedge = self._wedge(*RINGS[level], start, start + ring.step)
            painter.fillPath(wedge, _alpha(CYAN, 26))
            painter.strokePath(wedge, QPen(_alpha(CYAN, 150), 1.0))
        for level in levels:  # after all the glass: long names reach a little past their piece
            with self._growing(painter, self.rings[level]):
                self._draw_layer(painter, level, 1)
        self._draw_hub(painter, glass)
        self._draw_readout(painter)

    @contextmanager
    def _growing(self, painter: QPainter, ring: Ring) -> Iterator[None]:
        """Draws what is inside as far as ``ring`` has opened."""
        shown = self._progress(ring)
        painter.save()
        if shown < 1.0:
            painter.setOpacity(shown)
            painter.translate(self.center)
            painter.scale(0.84 + 0.16 * shown, 0.84 + 0.16 * shown)
            painter.translate(-self.center)
            painter.setRenderHint(QPainter.SmoothPixmapTransform, False)  # not seen in motion, and slow
        yield
        painter.restore()

    def _draw_layer(self, painter: QPainter, level: int, which: int) -> None:
        """A ring's glass (0) or names (1). They are drawn once and then kept: a frame only copies
        pictures and draws the pieces pointed at."""
        ring = self.rings[level]
        half = math.ceil(RINGS[level][1]) + 18
        if ring.layers is None:
            ratio = self.devicePixelRatioF()
            layers = []
            for draw in (self._draw_glass, self._draw_labels):
                layer = QPixmap(QSize(half * 2, half * 2) * ratio)
                layer.setDevicePixelRatio(ratio)
                layer.fill(Qt.transparent)
                on_layer = QPainter(layer)
                on_layer.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
                on_layer.translate(QPointF(half, half) - self.center)
                draw(on_layer, level)
                on_layer.end()
                layers.append(layer)
            ring.layers = (layers[0], layers[1])
        painter.drawPixmap(self.center - QPointF(half, half), ring.layers[which])

    def _glass_brush(self) -> QBrush:
        glass = QBrush(self._glass)
        glass.setTransform(QTransform.fromScale(2.0, 2.0))  # kept at half size
        return glass

    def _draw_glass(self, painter: QPainter, level: int) -> None:
        glass = self._glass_brush()
        for index in range(len(self.rings[level].entries)):
            self._draw_piece(painter, level, index, glass)

    def _draw_piece(self, painter: QPainter, level: int, index: int, glass: QBrush, on: bool = False) -> None:
        ring = self.rings[level]
        entry = ring.entries[index]
        inner, outer = RINGS[level]
        start = ring.start + index * ring.step
        wedge = self._wedge(inner, outer, start, start + ring.step)
        on = on and entry.enabled
        painter.fillPath(wedge, glass)
        painter.fillPath(wedge, GLASS)
        sheen = QRadialGradient(self.center, outer)
        low = inner / outer
        tint = MAGENTA if on else CYAN
        sheen.setColorAt(low, _alpha(tint, 26 if on else 6))
        sheen.setColorAt(low + (1 - low) * 0.72, _alpha(tint, 70 if on else 12))
        sheen.setColorAt(1.0, _alpha(tint, 150 if on else 44))
        painter.fillPath(wedge, sheen)
        if on:
            for width, alpha in ((7.0, 34), (3.5, 70)):  # glow
                painter.strokePath(wedge, QPen(_alpha(MAGENTA, alpha), width))
        painter.strokePath(wedge, QPen(_alpha(MAGENTA, 235) if on else _alpha(CYAN, 62), 1.0))
        if entry.enabled:
            # The bright rim; its broken end is what gives the rings their machine look.
            painter.setPen(QPen(_alpha(QColor("white") if on else CYAN, 240 if on else 170), 2.0, Qt.SolidLine,
                                Qt.FlatCap))
            self._arc(painter, outer - 1.5, start + ring.step * 0.12, ring.step * (0.76 if on else 0.42))
        if entry.divided and index and not on and ring is not self._home:
            painter.setPen(QPen(_alpha(MAGENTA, 200), 2.0))
            edge = start if not self._reversed(ring) else start + ring.step
            painter.drawLine(polar(self.center, inner + 6, edge), polar(self.center, inner + 18, edge))
        if entry.leads_on and ring is not self._home:  # (every category leads on)
            # In the corner, clear of the name.
            self._draw_chevron(painter, start + ring.step * 0.8, outer - 7, QColor("white") if on else MAGENTA)

    def _draw_labels(self, painter: QPainter, level: int) -> None:
        ring = self.rings[level]
        inner, outer = RINGS[level]
        radius = (inner + outer) / 2 + (2 if level == 0 else 0)
        for index, entry in enumerate(ring.entries):
            self._draw_label(painter, entry, polar(self.center, radius, ring.middle(index)), inner, outer, ring)

    @staticmethod
    def _reversed(ring: Ring) -> bool:
        return math.sin(math.radians(ring.start + ring.step * len(ring.entries) / 2)) < -0.01

    def _draw_chevron(self, painter: QPainter, angle: float, radius: float, color: QColor) -> None:
        tip = polar(self.center, radius + 2, angle)
        path = QPainterPath(polar(self.center, radius - 2, angle - math.degrees(5 / radius)))
        path.lineTo(tip)
        path.lineTo(polar(self.center, radius - 2, angle + math.degrees(5 / radius)))
        painter.strokePath(path, QPen(color, 1.6, Qt.SolidLine, Qt.FlatCap))

    def _draw_label(self, painter: QPainter, entry: Entry, at: QPointF, inner: float, outer: float,
                    ring: Ring) -> None:
        top, step = ring.step == 45.0, ring.step
        font = QFont(self.font())
        font.setPixelSize(11 if ring is self._home else 10)
        font.setBold(top)
        text = entry.text
        color = TEXT if entry.enabled else QColor("#7d8a99")
        width = 54.0 if top else min(ENTRY_WIDTH - 8, math.radians(step) * (inner + outer) / 2 - 6)
        metrics = QFontMetricsF(font)
        lines = _lines(text, metrics, width, 3)
        height = metrics.height() * 0.85
        has_icon = entry.icon is not None and not entry.icon.isNull()
        y = at.y() - ((16.0 if has_icon else 0.0) + height * len(lines)) / 2
        if has_icon:
            entry.icon.paint(painter, QRect(round(at.x()) - 7, round(y), 14, 14), Qt.AlignCenter,
                             QIcon.Normal if entry.enabled else QIcon.Disabled)
            y += 16.0
        action = entry.action
        if action is not None and action.isCheckable() and action.isChecked():
            painter.setPen(Qt.NoPen)
            for radius, alpha in ((4.5, 70), (2.5, 255)):
                painter.setBrush(_alpha(CYAN, alpha))
                painter.drawEllipse(QPointF(at.x() + 13, y - 13), radius, radius)
        painter.setFont(font)
        painter.setPen(color)
        for line in lines:
            painter.drawText(QRectF(at.x() - width / 2 - 4, y, width + 8, height), Qt.AlignCenter, line)
            y += height

    def _draw_hub(self, painter: QPainter, glass: QBrush) -> None:
        shown = self._progress(self.rings[0])
        radius = HUB * (0.6 + 0.4 * shown)
        c = self.center
        disc = QPainterPath()
        disc.addEllipse(c, radius, radius)
        painter.setOpacity(shown)
        painter.fillPath(disc, glass)
        painter.fillPath(disc, QColor(6, 9, 18, 214))
        painter.setPen(QPen(_alpha(CYAN, 14), 1.0))  # scanlines
        for n in range(int(-radius) + 3, int(radius), 3):
            half = math.sqrt(max(0.0, radius * radius - n * n)) - 2
            painter.drawLine(QPointF(c.x() - half, c.y() + n), QPointF(c.x() + half, c.y() + n))
        painter.setPen(QPen(_alpha(CYAN, 90), 1.0))
        painter.setBrush(Qt.NoBrush)
        painter.drawEllipse(c, radius, radius)
        if self.path:  # the rim turns to where the pointer went
            angle = self.rings[0].middle(self.path[0])
            painter.setPen(QPen(MAGENTA, 3.0, Qt.SolidLine, Qt.FlatCap))
            self._arc(painter, radius - 1, angle - 22, 44)
        else:
            painter.setPen(QPen(CYAN, 2.0, Qt.SolidLine, Qt.FlatCap))
            for angle in (-20, 100, 220):
                self._arc(painter, radius - 1, angle, 40)
        typed = bool(self.query)
        text = self.query if typed else "type…" if self.searching else self.caption.split(" · ")[0] or "Search"
        font = QFont(self.font())
        font.setPixelSize(10)
        font.setBold(True)
        metrics = QFontMetricsF(font)
        room = HUB * 2 - 14
        nothing = typed and not self.rings[0].entries
        painter.setFont(font)
        painter.setPen(MAGENTA if nothing else QColor("white") if typed else CYAN)
        icon("search", (MAGENTA if nothing else CYAN).name()).paint(
            painter, QRect(round(c.x()) - 6, round(c.y()) - 17, 12, 12))
        # What was typed last stays visible.
        visible = metrics.elidedText(text, Qt.ElideLeft if typed else Qt.ElideRight, room)
        painter.drawText(QRectF(c.x() - HUB, c.y() - 4, HUB * 2, 14), Qt.AlignCenter, visible)
        if self.searching:
            half = min(room, metrics.horizontalAdvance(visible)) / 2
            painter.setPen(QPen(MAGENTA, 1.5))
            painter.drawLine(QPointF(c.x() - half, c.y() + 12), QPointF(c.x() + half, c.y() + 12))
        if nothing:
            font.setPixelSize(8)
            painter.setFont(font)
            painter.drawText(QRectF(c.x() - HUB, c.y() + 13, HUB * 2, 10), Qt.AlignCenter, "no match")
        painter.setOpacity(1.0)

    def _draw_readout(self, painter: QPainter) -> None:
        """The label beside the entry pointed at: its full name, shortcut and where it lives."""
        entry = self.current()
        if entry is None or entry.leads_on or entry.action is None:
            return
        level = len(self.path) - 1
        font = QFont(self.font())
        font.setPixelSize(11)
        font.setBold(True)
        small = QFont(self.font())
        small.setPixelSize(10)
        metrics, small_metrics = QFontMetricsF(font), QFontMetricsF(small)
        shortcut = entry.action.shortcut().toString(QKeySequence.NativeText)
        action = entry.action
        state = ("On" if action.isChecked() else "Off") if action.isCheckable() else ""
        note = " · ".join(part for part in (
            entry.where, state if entry.enabled else "Not available now") if part)
        name_width = metrics.horizontalAdvance(entry.text)
        key_width = small_metrics.horizontalAdvance(shortcut) + 12 if shortcut else 0.0
        width = max(name_width + key_width, small_metrics.horizontalAdvance(note)) + 20
        height = 38.0 if note else 23.0
        # Just outside the ring, on the side the entry is on.
        angle = math.radians(self.rings[level].middle(self.path[level]))
        reach = RINGS[max(level, len(self.rings) - 1)][1] + 8
        at = polar(self.center, reach, math.degrees(angle))
        box = QRectF(at.x() - width / 2 + math.sin(angle) * width / 2,
                     at.y() - height / 2 - math.cos(angle) * height / 2, width, height)
        limits = QRectF(self.rect()).adjusted(4, 4, -4, -4)
        if not self._screen.isNull():
            limits = limits.intersected(self._screen)
        box.moveLeft(max(limits.left(), min(limits.right() - width, box.left())))
        box.moveTop(max(limits.top(), min(limits.bottom() - height, box.top())))
        cut = 6.0  # one corner is cut off
        shape = QPainterPath(box.topLeft())
        shape.lineTo(box.right(), box.top())
        shape.lineTo(box.right(), box.bottom() - cut)
        shape.lineTo(box.right() - cut, box.bottom())
        shape.lineTo(box.left(), box.bottom())
        shape.closeSubpath()
        painter.fillPath(shape, QColor(6, 9, 18, 236))
        painter.strokePath(shape, QPen(_alpha(CYAN, 110), 1.0))
        painter.fillRect(QRectF(box.left(), box.top(), 2.5, height), MAGENTA)
        line = QRectF(box.left() + 10, box.top() + 3, width - 20, 17)
        painter.setFont(font)
        painter.setPen(QColor("white") if entry.enabled else QColor("#7d8a99"))
        painter.drawText(line, Qt.AlignVCenter | Qt.AlignLeft, entry.text)
        painter.setFont(small)
        painter.setPen(CYAN)
        painter.drawText(line, Qt.AlignVCenter | Qt.AlignRight, shortcut)
        if note:
            painter.setPen(QColor("#8fa3b5"))
            painter.drawText(line.translated(0, 15), Qt.AlignVCenter | Qt.AlignLeft, note)


def _alpha(color: QColor, alpha: int) -> QColor:
    return QColor(color.red(), color.green(), color.blue(), alpha)


def _lines(text: str, metrics: QFontMetricsF, width: float, count: int) -> list[str]:
    """``text`` in at most ``count`` lines, broken at spaces and cut with an ellipsis where it must be."""
    lines: list[str] = []
    words = text.split()
    while words and len(lines) < count - 1:
        line = words.pop(0)
        while words and metrics.horizontalAdvance(f"{line} {words[0]}") <= width:
            line = f"{line} {words.pop(0)}"
        lines.append(line)
    if words:
        lines.append(" ".join(words))
    return [metrics.elidedText(line, Qt.ElideRight, width) for line in lines]
