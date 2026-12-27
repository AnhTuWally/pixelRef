"""The canvas right-click menu as rings: categories around the pointer, their entries further out.

It shows an ordinary :class:`CommandSearchMenu` (the one the menu registry builds), so plugins add to
it without knowing about it. Eight sectors sit at fixed directions (:data:`SECTORS`), whatever is
selected, so that a direction can be learned. Pointing at a sector opens its entries as the next ring
outward, and so on; entries that don't fit in a ring wait one ring further, behind *More*.

A right click opens it, and it stays open for clicking. Typing searches every command: the hub shows
what was typed and the rings the matches, best first from the top. A label beside the entry pointed
at gives its full name, its shortcut and, for a match, where it lives.

The glass is a picture of what is under the menu, taken when it opens: blurred through the face of a
piece, clearer and bent along its edge. It is lit from the top left, and a light follows the pointer.

Angles are in degrees, clockwise from straight up.
"""

from __future__ import annotations

import logging
import math
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Callable, Iterator

from PySide6.QtCore import QEvent, QEventLoop, QPoint, QPointF, QRect, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import (
    QAction, QBrush, QColor, QCursor, QFont, QFontMetricsF, QGuiApplication, QIcon, QKeySequence, QLinearGradient,
    QPainter, QPainterPath, QPen, QPixmap, QRadialGradient, QTransform,
)
from PySide6.QtWidgets import QMenu, QWidget, QWidgetAction

from .command_search import CommandSearchMenu, _clean
from .glass import composited, look, mixed, photograph, shine, tinted
from .glass import alpha as _alpha
from .icons import icon

logger = logging.getLogger(__name__)

HUB = 31.0  # radius of the middle
RINGS = ((35.0, 102.0), (105.0, 161.0), (164.0, 219.0), (222.0, 275.0), (278.0, 329.0), (332.0, 381.0))
RADIUS = 420  # half the size of the window that holds the rings
ENTRY_WIDTH = 74.0  # the room an entry gets along its ring
MOVED = 5.0  # pointer travel before the menu reacts to it
BEYOND = 22.0  # how far outside the last ring a pointer still points at it
OPEN_SECONDS = 0.13  # how long a piece takes to come out
FAN_SECONDS = 0.09  # and how much later the last piece of a ring starts than the first
FLASH_MS = 90  # the chosen piece lights up this long before the menu closes
# A pointer on its way across the rings changes nothing it passes over: what is open closes only where
# the pointer moves less than SETTLED pixels in SETTLE_MS (or where it clicks).
SETTLE_MS = 90
SETTLED = 12.0
MATCHES = 18  # what the first two rings hold

TEXT = QColor("#ffffff")
DISABLED = QColor("#a9b6c3")
ICON = 16  # pixels
BEVEL = 4.0  # the width of a piece's edge, where the glass bends what is behind it
BEND = 0.86
LIGHT = 105.0  # how far the light at the pointer reaches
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
    pieces: list[QPainterPath] = field(default_factory=list)  # the outlines of its entries, kept as well
    lit: dict[int, QPixmap] = field(default_factory=dict)  # entries drawn as pointed at

    def index_at(self, angle: float) -> int | None:
        index = int(((angle - self.start) % 360.0) // self.step)
        return index if index < len(self.entries) else None

    def middle(self, index: int) -> float:
        return self.start + (index + 0.5) * self.step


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
        self.chosen: QAction | None = None
        self.help_action: QAction | None = None
        self.searching = False
        self.query = ""
        self._home = self.rings[0]  # the categories, for when the search is cleared
        self._start = QPointF(self.center)  # where the pointer was when the menu opened
        self._moved = False
        self._pressed = False
        self._last = QPointF(self.center)
        self._passing: tuple[int, int] | None = None  # the entry a travelling pointer is over
        self._settle_from = QPointF(self.center)
        self._settle = QTimer(self)
        self._settle.setSingleShot(True)
        self._settle.setInterval(SETTLE_MS)
        self._settle.timeout.connect(lambda: self.point_at(self._last))
        self._flash = QTimer(self)
        self._flash.setSingleShot(True)
        self._flash.setInterval(FLASH_MS)
        self._flash.timeout.connect(self.close)
        self._flashed = 0.0  # when it began
        self._screen = QRectF()  # the usable screen, in the menu's coordinates
        self._glass = QPixmap()
        self._bent = QPixmap()  # the clearer picture seen in the edges
        self._backdrop: QPixmap | None = None  # drawn behind everything when windows can't be see-through
        self._loop: QEventLoop | None = None
        self._ticker = QTimer(self)
        self._ticker.setInterval(16)
        self._ticker.timeout.connect(self._tick)

    # ---- Opening & closing ---------------------------------------------------------------------

    def exec(self, global_pos: QPoint, search: bool = False) -> None:
        """Show the menu around ``global_pos`` until something is chosen or it is dismissed; the
        outcome is in ``chosen`` or ``help_action``. ``search``: the hub asks for text from the start
        (typing works either way)."""
        self.searching = search
        self.popup(global_pos)
        self._loop = QEventLoop()
        self._loop.exec()
        self._loop = None

    def popup(self, global_pos: QPoint) -> None:
        screen = QGuiApplication.screenAt(global_pos) or self.parentWidget().screen()
        usable = screen.availableGeometry()
        center = QPoint(*(self._inside(value, low, size) for value, low, size in (
            (global_pos.x(), usable.x(), usable.width()), (global_pos.y(), usable.y(), usable.height()))))
        corner = center - QPoint(RADIUS, RADIUS)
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
        sharp = photograph(area, screen, self.parentWidget().window())

        def resized(picture: QPixmap, *sizes: int) -> QPixmap:
            for size in sizes:  # step by step: that averages every pixel
                picture = picture.scaled(size, size, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
            return picture

        small = resized(sharp, RADIUS // 2)
        small.setDevicePixelRatio(1.0)
        self._bent = tinted(resized(small, RADIUS), 1.2 * look.light)
        self._glass = tinted(resized(small, RADIUS // 4, round(RADIUS * (0.1 + 0.15 * look.clear)), RADIUS // 4, RADIUS),
                             look.light)
        self._backdrop = None if composited() else sharp

    def hideEvent(self, event: Any) -> None:  # noqa: N802
        super().hideEvent(event)
        self._ticker.stop()
        self._settle.stop()
        self._flash.stop()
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
        if radius > RINGS[last][1] + BEYOND:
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
        if self._flash.isActive():
            return
        pos = event.position()
        if not self._moved:
            travel = pos - self._start
            if math.hypot(travel.x(), travel.y()) < MOVED:
                return
            self._moved = True
        self._move_light(pos)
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

    def _move_light(self, pos: QPointF) -> None:
        for at in (self._last, pos):
            self.update(QRectF(at.x() - LIGHT, at.y() - LIGHT, LIGHT * 2, LIGHT * 2).toAlignedRect())
        self._last = pos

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
        if self._flash.isActive():
            return
        self._pressed = self._moved = True
        self.point_at(event.position())

    def mouseReleaseEvent(self, event: Any) -> None:  # noqa: N802
        if self._flash.isActive():
            return
        pressed, self._pressed = self._pressed, False
        if not pressed:
            return  # the end of a click that began before the menu was there
        if self._settle.isActive():
            self.point_at(event.position())
        offset = event.position() - self.center
        if math.hypot(offset.x(), offset.y()) < HUB:
            if event.button() != Qt.LeftButton:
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
        self._settle.stop()
        self._passing = None
        self._flashed = time.monotonic()
        self._flash.start()  # closes the menu
        self._ticker.start()
        self.update()

    # ---- Keyboard ------------------------------------------------------------------------------

    def event(self, event: Any) -> bool:
        if event.type() == QEvent.ShortcutOverride:  # letters are for the search, not for shortcuts
            event.accept()
            return True
        return super().event(event)

    def keyPressEvent(self, event: Any) -> None:  # noqa: N802
        if self._flash.isActive():
            return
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
        if not self._flash.isActive() and all(self._is_out(ring) for ring in self.rings):
            self._ticker.stop()
        self.update()

    @staticmethod
    def _is_out(ring: Ring) -> bool:
        return time.monotonic() - ring.opened > OPEN_SECONDS + FAN_SECONDS

    def _progress(self, level: int, index: int) -> float:
        """How far a piece has come out, 0 to 1. A ring fans out from the piece straight ahead of what
        opened it, and the categories from the top."""
        ring = self.rings[level]
        since = time.monotonic() - ring.opened
        if since > OPEN_SECONDS + FAN_SECONDS:
            return 1.0
        count = len(ring.entries)
        if level == 0:
            order = min(index, count - index)
        else:
            towards = self.rings[level - 1].middle(ring.opener)
            order = abs((ring.middle(index) - towards + 180.0) % 360.0 - 180.0) / ring.step
        furthest = count / 2 if level == 0 else max(1.0, count - 1.0)
        t = (since - FAN_SECONDS * min(1.0, order / furthest)) / OPEN_SECONDS
        return 1.0 - (1.0 - max(0.0, min(1.0, t))) ** 3

    def _wedge(self, inner: float, outer: float, start: float, end: float, inset: float = 0.0) -> QPainterPath:
        """A piece of a ring with rounded corners, with the same gap in pixels to its neighbours at both
        edges. ``inset``: that much smaller on every side."""
        gap, corner = 1.5 + inset, max(1.5, 5.0 - inset)
        inner, outer = inner + inset, outer - inset
        c = self.center

        def turn(pixels: float, radius: float) -> float:
            return math.degrees(pixels / radius)

        path = QPainterPath()
        box = QRectF(c.x() - outer, c.y() - outer, outer * 2, outer * 2)
        first, last = start + turn(gap, outer), end - turn(gap, outer)
        round_off = turn(corner, outer)
        path.arcMoveTo(box, 90.0 - first - round_off)
        path.arcTo(box, 90.0 - first - round_off, -(last - first - 2 * round_off))
        path.quadTo(polar(c, outer, last), polar(c, outer - corner, end - turn(gap, outer - corner)))
        box = QRectF(c.x() - inner, c.y() - inner, inner * 2, inner * 2)
        near_first, near_last = start + turn(gap, inner), end - turn(gap, inner)
        round_off = turn(corner, inner)
        path.lineTo(polar(c, inner + corner, end - turn(gap, inner + corner)))
        path.quadTo(polar(c, inner, near_last), polar(c, inner, near_last - round_off))
        path.arcTo(box, 90.0 - near_last + round_off, near_last - near_first - 2 * round_off)
        path.quadTo(polar(c, inner, near_first), polar(c, inner + corner, start + turn(gap, inner + corner)))
        path.lineTo(polar(c, outer - corner, start + turn(gap, outer - corner)))
        path.quadTo(polar(c, outer, first), polar(c, outer, first + turn(corner, outer)))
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
        levels = range(len(self.rings))
        for level in reversed(levels):  # a new ring grows out from under the last
            self._draw_layer(painter, level, 0)
            if level < len(self.path):
                with self._coming_out(painter, level, self.path[level]):
                    self._draw_lit(painter, level, self.path[level])
        if self._passing is not None:
            level, index = self._passing
            ring = self.rings[level]
            start = ring.start + index * ring.step
            wedge = self._wedge(*RINGS[level], start, start + ring.step)
            painter.fillPath(wedge, _alpha(look.edge, 26))
            painter.strokePath(wedge, QPen(_alpha(look.edge, 150), 1.0))
        self._draw_light(painter)
        for level in levels:  # after all the glass: long names reach a little past their piece
            self._draw_layer(painter, level, 1)
        self._draw_hub(painter)
        if self._flash.isActive():
            self._draw_flash(painter)
        else:
            self._draw_readout(painter)

    @contextmanager
    def _coming_out(self, painter: QPainter, level: int, index: int) -> Iterator[None]:
        """Draws what is inside as far as that piece has come out."""
        shown = self._progress(level, index)
        painter.save()
        if shown < 1.0:
            painter.setOpacity(shown)
            size = 0.8 + 0.2 * shown
            painter.translate(self.center)
            painter.scale(size, size)
            painter.translate(-self.center)
            painter.setRenderHint(QPainter.SmoothPixmapTransform, False)  # not seen in motion, and slow
        yield
        painter.restore()

    def _draw_flash(self, painter: QPainter) -> None:
        """The chosen piece lights up, and a ring of light runs outward from it."""
        level, index = len(self.path) - 1, self.path[-1]
        gone = min(1.0, (time.monotonic() - self._flashed) * 1000 / FLASH_MS)
        piece = self._pieces(level)[index]
        painter.fillPath(piece, QColor(255, 255, 255, round(190 * (1 - gone * 0.7))))
        for width, value in ((12.0, 40), (6.0, 80), (2.0, 230)):
            painter.strokePath(piece, QPen(_alpha(look.edge, value), width))
        ring = self.rings[level]
        spread = ring.step * (0.5 + 1.5 * gone)
        painter.setPen(QPen(_alpha(look.edge, round(220 * (1 - gone))), 3.0, Qt.SolidLine, Qt.RoundCap))
        self._arc(painter, RINGS[level][1] + 3 + 9 * gone, ring.middle(index) - spread, spread * 2)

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
        corner = self.center - QPointF(half, half)
        if self._is_out(ring):
            painter.drawPixmap(corner, ring.layers[which])
            return
        for index in range(len(ring.entries)):
            if self._progress(level, index) <= 0.0:
                continue
            with self._coming_out(painter, level, index):
                start = ring.start + index * ring.step
                painter.setClipPath(self._slice(start, start + ring.step, half * 1.5))
                painter.drawPixmap(corner, ring.layers[which])

    def _slice(self, start: float, end: float, reach: float) -> QPainterPath:
        """Everything in the directions between two angles."""
        path = QPainterPath(self.center)
        for angle in (start, (start + end) / 2, end):
            path.lineTo(polar(self.center, reach, angle))
        path.closeSubpath()
        return path

    def _glass_brush(self) -> QBrush:
        glass = QBrush(self._glass)
        glass.setTransform(QTransform.fromScale(2.0, 2.0))  # kept at half size
        return glass

    def _bent_brush(self) -> QBrush:
        """The picture for the edges: drawn in towards the middle, as a lens would."""
        bent = QBrush(self._bent)
        c = self.center
        bent.setTransform(QTransform.fromScale(2.0, 2.0) * QTransform.fromTranslate(-c.x(), -c.y())
                          * QTransform.fromScale(BEND, BEND) * QTransform.fromTranslate(c.x(), c.y()))
        return bent

    def _shine(self, radius: float, strength: float = 1.0) -> QLinearGradient:
        """The light on an edge ``radius`` from the middle: from the top left, a little coming back."""
        reach = QPointF(radius, radius) * 0.72
        return shine(self.center - reach, self.center + reach, strength)

    def _pieces(self, level: int) -> list[QPainterPath]:
        ring = self.rings[level]
        if not ring.pieces:
            starts = [ring.start + index * ring.step for index in range(len(ring.entries))]
            ring.pieces = [self._wedge(*RINGS[level], start, start + ring.step) for start in starts]
        return ring.pieces

    def _draw_glass(self, painter: QPainter, level: int) -> None:
        pieces = QPainterPath()
        for piece in self._pieces(level):
            pieces.addPath(piece)
        painter.save()  # the shadow, which falls on the ring outside this one too
        painter.translate(0, 4)
        for width in (14.0, 10.0, 6.5, 3.0):
            painter.strokePath(pieces, QPen(QColor(0, 0, 0, 30), width, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        painter.restore()
        glass = self._glass_brush()
        for index in range(len(self.rings[level].entries)):
            self._draw_piece(painter, level, index, glass)
        # Reflections: two soft streaks lying across the whole wheel.
        reach = QPointF(RADIUS, RADIUS) * 0.7
        streaks = QLinearGradient(self.center - reach, self.center + reach)
        for at, alpha in ((0.0, 0), (0.22, 10), (0.36, 40), (0.365, 8), (0.42, 4), (0.56, 0), (0.6, 20),
                          (0.64, 26), (0.645, 3), (1.0, 0)):
            streaks.setColorAt(at, QColor(214, 240, 255, alpha))
        painter.fillPath(pieces, streaks)

    def _draw_lit(self, painter: QPainter, level: int, index: int) -> None:
        """The entry pointed at, drawn once and then kept."""
        ring = self.rings[level]
        box = self._pieces(level)[index].controlPointRect().adjusted(-6, -6, 6, 6).toAlignedRect()
        if index not in ring.lit:
            ratio = self.devicePixelRatioF()
            lit = QPixmap(box.size() * ratio)
            lit.setDevicePixelRatio(ratio)
            lit.fill(Qt.transparent)
            on_lit = QPainter(lit)
            on_lit.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
            on_lit.translate(-box.topLeft())
            self._draw_piece(on_lit, level, index, self._glass_brush(), on=True)
            on_lit.end()
            ring.lit[index] = lit
        painter.drawPixmap(box.topLeft(), ring.lit[index])

    def _draw_light(self, painter: QPainter) -> None:
        """The light at the pointer, on the glass and brighter in its edges."""
        if not self._moved:
            return
        painter.save()
        reached = QRectF(self._last.x() - LIGHT, self._last.y() - LIGHT, LIGHT * 2, LIGHT * 2)
        painter.setClipRect(reached, Qt.IntersectClip)
        face, edge = (QRadialGradient(self._last, LIGHT) for _ in range(2))
        for gradient, alpha in ((face, 34), (edge, 230)):
            gradient.setColorAt(0.0, _alpha(mixed(look.edge, QColor("white"), 0.75), alpha))
            gradient.setColorAt(0.45, _alpha(mixed(look.edge, QColor("white"), 0.45), alpha // 3))
            gradient.setColorAt(1.0, _alpha(look.edge, 0))
        for level in range(len(self.rings)):
            if not self._is_out(self.rings[level]):
                continue
            for piece in self._pieces(level):
                if piece.controlPointRect().intersects(reached):
                    painter.fillPath(piece, face)
                    painter.strokePath(piece, QPen(QBrush(edge), 1.3))
        painter.restore()

    def _draw_piece(self, painter: QPainter, level: int, index: int, glass: QBrush, on: bool = False) -> None:
        ring = self.rings[level]
        entry = ring.entries[index]
        inner, outer = RINGS[level]
        start = ring.start + index * ring.step
        wedge = self._wedge(inner, outer, start, start + ring.step)
        face = self._wedge(inner, outer, start, start + ring.step, BEVEL)
        on = on and entry.enabled
        painter.fillPath(wedge, self._bent_brush())
        painter.fillPath(face, glass)
        if look.veil:
            painter.fillPath(wedge, QColor(9, 14, 27, look.veil))
        tint = look.fill if on else look.edge
        sheen = QRadialGradient(self.center, outer)
        low = inner / outer
        sheen.setColorAt(low, _alpha(tint, 60 if on else 4))
        sheen.setColorAt(low + (1 - low) * 0.72, _alpha(tint, 105 if on else 12))
        sheen.setColorAt(1.0, _alpha(tint, 175 if on else 40))
        painter.fillPath(wedge, sheen)
        if on:
            for width, alpha in ((9.0, 26), (5.0, 50), (2.5, 90)):  # glow
                painter.strokePath(wedge, QPen(_alpha(look.highlight, alpha), width))
        painter.strokePath(face, QPen(QBrush(self._shine(outer, 0.3)), 1.0))
        painter.strokePath(wedge, QPen(QBrush(self._shine(outer)), 1.2))
        if entry.enabled:
            # The bright rim; its broken end is what gives the rings their machine look.
            painter.setPen(QPen(_alpha(QColor("white") if on else look.edge, 240 if on else 190), 2.0, Qt.SolidLine,
                                Qt.FlatCap))
            self._arc(painter, outer - 1.5, start + ring.step * 0.14, ring.step * (0.72 if on else 0.3))
        if entry.divided and index and not on and ring is not self._home:
            painter.setPen(QPen(_alpha(look.highlight, 200), 2.0))
            edge = start if not self._reversed(ring) else start + ring.step
            painter.drawLine(polar(self.center, inner + 6, edge), polar(self.center, inner + 18, edge))
        if entry.leads_on and ring is not self._home:  # (every category leads on)
            # In the corner, clear of the name.
            self._draw_chevron(painter, start + ring.step * 0.8, outer - 7, QColor("white") if on else look.highlight)

    def _draw_labels(self, painter: QPainter, level: int) -> None:
        ring = self.rings[level]
        inner, outer = RINGS[level]
        radius = (inner + outer) / 2 + (2 if level == 0 else 0)
        for index in range(len(ring.entries)):
            self._draw_label(painter, level, index, polar(self.center, radius, ring.middle(index)))

    @staticmethod
    def _reversed(ring: Ring) -> bool:
        return math.sin(math.radians(ring.start + ring.step * len(ring.entries) / 2)) < -0.01

    def _draw_chevron(self, painter: QPainter, angle: float, radius: float, color: QColor) -> None:
        tip = polar(self.center, radius + 2, angle)
        path = QPainterPath(polar(self.center, radius - 2, angle - math.degrees(5 / radius)))
        path.lineTo(tip)
        path.lineTo(polar(self.center, radius - 2, angle + math.degrees(5 / radius)))
        painter.strokePath(path, QPen(color, 1.6, Qt.SolidLine, Qt.FlatCap))

    def _draw_label(self, painter: QPainter, level: int, index: int, at: QPointF) -> None:
        ring = self.rings[level]
        entry = ring.entries[index]
        inner, outer = RINGS[level]
        home, step = ring.step == 45.0, ring.step
        color = TEXT if entry.enabled else DISABLED
        font = QFont(self.font())
        font.setPixelSize(12 if ring is self._home else 11)
        font.setWeight(QFont.Bold if home else QFont.DemiBold)
        # The level room at this place, clear of the bright edges: across a ring at its sides, along it
        # at the top and bottom.
        angle = math.radians(ring.middle(index))
        sine, cosine = max(abs(math.sin(angle)), 0.01), max(abs(math.cos(angle)), 0.01)
        along = math.radians(step) * (inner + outer) / 2
        line = 20.0  # the height that must fit as well
        room = min((outer - inner - 2 * BEVEL - line * cosine) / sine, (along - 2 * BEVEL - line * sine) / cosine)
        widest = 60.0 if home else min(ENTRY_WIDTH - 6, along - 6)
        for width, count, size in ((min(room, widest), 2, 0), (widest, 2, 0), (widest, 3, 10)):
            if size:
                font.setPixelSize(size)
            metrics = QFontMetricsF(font)
            lines = _lines(entry.text, metrics, width, count)
            if " ".join(lines) == " ".join(entry.text.split()):
                break  # all of it fits
        height = metrics.height() * 0.85
        has_icon = entry.icon is not None and not entry.icon.isNull()
        above = ICON + 1.0 if has_icon else 0.0
        tall = above + height * len(lines)
        y = at.y() - tall / 2
        # A soft shade in the glass behind the name and its icon.
        wide = max(metrics.horizontalAdvance(line) for line in lines)
        shade = QRadialGradient(QPointF(0, 0), 1.0)
        for stop, alpha in ((0.0, 120), (0.55, 84), (1.0, 0)):
            shade.setColorAt(stop, QColor(3, 7, 16, alpha))
        painter.save()
        start = ring.start + step * index
        painter.setClipPath(self._wedge(inner, outer, start, start + step, 1.0))
        painter.translate(at)
        painter.scale(max(wide, 34.0) * 0.5 + 16, tall / 2 + 12)
        painter.fillRect(QRectF(-1, -1, 2, 2), shade)
        painter.restore()
        if has_icon:
            place = QPointF(round(at.x()) - ICON / 2, round(y))
            picture = _icon_picture(entry.icon, color, self.devicePixelRatioF())
            dark = _icon_picture(entry.icon, QColor(0, 4, 12), self.devicePixelRatioF(), always=True)
            painter.setOpacity(0.55)
            painter.drawPixmap(place + QPointF(0, 1), dark)
            painter.setOpacity(1.0)
            painter.drawPixmap(place, picture)
            y += above
        action = entry.action
        if action is not None and action.isCheckable() and action.isChecked():
            painter.setPen(Qt.NoPen)
            for dot, alpha in ((4.5, 70), (2.5, 255)):
                painter.setBrush(_alpha(look.edge, alpha))
                painter.drawEllipse(QPointF(at.x() + 14, y - 14), dot, dot)
        painter.setFont(font)
        for line in lines:
            box = QRectF(at.x() - widest / 2 - 6, y, widest + 12, height)
            painter.setPen(QColor(0, 4, 12, 150 if entry.enabled else 70))
            for shift in (QPointF(0, 1), QPointF(0.7, 0.4), QPointF(-0.7, 0.4)):
                painter.drawText(box.translated(shift), Qt.AlignCenter | Qt.TextDontClip, line)
            painter.setPen(color)
            painter.drawText(box, Qt.AlignCenter | Qt.TextDontClip, line)
            y += height

    def _draw_hub(self, painter: QPainter) -> None:
        shown = self._progress(0, 0)
        radius = HUB * (0.6 + 0.4 * shown)
        c = self.center
        disc = QPainterPath()
        disc.addEllipse(c, radius, radius)
        painter.setOpacity(shown)
        painter.fillPath(disc, self._bent_brush())
        dome = QRadialGradient(c, radius, c - QPointF(radius, radius) * 0.3)  # dark in the middle, for the text
        dome.setColorAt(0.0, QColor(10, 16, 30, 190))
        dome.setColorAt(0.7, QColor(6, 9, 18, 185))
        dome.setColorAt(1.0, QColor(20, 60, 84, 70))
        painter.fillPath(disc, dome)
        painter.setPen(QPen(_alpha(look.edge, 14), 1.0))  # scanlines
        for n in range(int(-radius) + 3, int(radius), 3):
            half = math.sqrt(max(0.0, radius * radius - n * n)) - 2
            painter.drawLine(QPointF(c.x() - half, c.y() + n), QPointF(c.x() + half, c.y() + n))
        painter.setBrush(Qt.NoBrush)
        painter.setPen(QPen(QBrush(self._shine(radius)), 1.4))
        painter.drawEllipse(c, radius, radius)
        gloss = QPainterPath()  # the reflection a dome has near its top
        gloss.addEllipse(QPointF(c.x(), c.y() - radius * 0.52), radius * 0.7, radius * 0.38)
        shine = QLinearGradient(c.x(), c.y() - radius * 0.92, c.x(), c.y() - radius * 0.14)
        shine.setColorAt(0.0, QColor(226, 246, 255, 80))
        shine.setColorAt(1.0, QColor(226, 246, 255, 0))
        painter.fillPath(gloss, shine)
        if self.path:  # the rim turns to where the pointer went
            angle = self.rings[0].middle(self.path[0])
            painter.setPen(QPen(look.highlight, 3.0, Qt.SolidLine, Qt.FlatCap))
            self._arc(painter, radius - 1, angle - 22, 44)
        else:
            painter.setPen(QPen(look.edge, 2.0, Qt.SolidLine, Qt.FlatCap))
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
        painter.setPen(look.highlight if nothing else QColor("white") if typed else look.edge)
        icon("search", (look.highlight if nothing else look.edge).name()).paint(
            painter, QRect(round(c.x()) - 6, round(c.y()) - 17, 12, 12))
        # What was typed last stays visible.
        visible = metrics.elidedText(text, Qt.ElideLeft if typed else Qt.ElideRight, room)
        painter.drawText(QRectF(c.x() - HUB, c.y() - 4, HUB * 2, 14), Qt.AlignCenter, visible)
        if self.searching:
            half = min(room, metrics.horizontalAdvance(visible)) / 2
            painter.setPen(QPen(look.highlight, 1.5))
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
        painter.fillPath(shape.translated(0, 3), QColor(0, 0, 0, 80))
        painter.fillPath(shape, self._glass_brush())
        painter.fillPath(shape, QColor(6, 9, 18, 120))
        shine = QLinearGradient(box.topLeft(), box.bottomLeft())
        shine.setColorAt(0.0, QColor(226, 246, 255, 46))
        shine.setColorAt(0.5, QColor(226, 246, 255, 8))
        shine.setColorAt(1.0, QColor(226, 246, 255, 0))
        painter.fillPath(shape, shine)
        painter.strokePath(shape, QPen(_alpha(look.edge, 130), 1.0))
        painter.fillRect(QRectF(box.left(), box.top(), 2.5, height), look.highlight)
        line = QRectF(box.left() + 10, box.top() + 3, width - 20, 17)
        painter.setFont(font)
        painter.setPen(QColor("white") if entry.enabled else DISABLED)
        painter.drawText(line, Qt.AlignVCenter | Qt.AlignLeft, entry.text)
        painter.setFont(small)
        painter.setPen(look.edge)
        painter.drawText(line, Qt.AlignVCenter | Qt.AlignRight, shortcut)
        if note:
            painter.setPen(QColor("#8fa3b5"))
            painter.drawText(line.translated(0, 15), Qt.AlignVCenter | Qt.AlignLeft, note)


def _icon_picture(source: QIcon, color: QColor, ratio: float, always: bool = False) -> QPixmap:
    """``source`` in ``color``. One that has colours of its own (a swatch, a thumbnail) keeps them,
    unless ``always``."""
    picture = source.pixmap(QSize(ICON, ICON), ratio)
    if not always:
        few = picture.toImage().scaled(4, 4, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
        pixels = [few.pixelColor(x, y) for x in range(4) for y in range(4)]
        if any(pixel.alpha() > 24 and pixel.hsvSaturation() > 70 for pixel in pixels):
            return picture
    painter = QPainter(picture)
    painter.setCompositionMode(QPainter.CompositionMode_SourceIn)
    painter.fillRect(QRectF(0, 0, ICON, ICON), color)
    painter.end()
    return picture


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
