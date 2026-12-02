"""Fold buttons: one look and one behaviour for collapsing things on the canvas.

An element that can fold something away (a backdrop its contents, an element the branch its links
lead to) shows a small round **−** button while it is hovered or selected; the button stays while
the pointer travels to it. Once collapsed it shows a **+N** badge (N: what it hides) for as long as
it stays collapsed. A click on either toggles. The buttons are drawn over the canvas at a fixed size
on screen, so they are as easy to see and hit at any zoom, and keep clear of widgets floating over
the canvas (the quick-edit bar, the minimap).

A plugin subclasses :class:`FoldButtons`, says what can fold and where its button goes, and
registers it as an input handler and an overlay (``install``).
"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QPainter, QPen
from PySide6.QtWidgets import QWidget

from .. import theme
from .input import HANDLED, InputHandler, PointerEvent

SIZE = 18.0  # the button's height (viewport pixels)
GAP = 14.0  # between the element's edge and the button: clear of the gizmo's edge handles
ALONG = 14.0  # off a side's midpoint (where the edge handle, the rotate handle and links are)
CORRIDOR = 12.0  # the button stays while the pointer is this close to the element or the button
MAX_SELECTED = 20  # a bigger selection shows no "−" buttons (they would crowd the board)
MIN_ELEMENT_PX = 8.0  # an element smaller than this on screen shows no button


def button_font() -> QFont:
    font = QFont()
    font.setPixelSize(11)
    font.setBold(True)
    return font


def button_width(label: str) -> float:
    return max(SIZE, QFontMetricsF(button_font()).horizontalAdvance(label) + 10.0)


def paint_button(painter: QPainter, rect: QRectF, collapsed: bool, label: str, over: bool) -> None:
    """A "+N" badge (collapsed) or a "−" button (expanded)."""
    radius = rect.height() / 2.0
    if collapsed:
        painter.setPen(QPen(QColor(0, 0, 0, 110), 1.0))
        painter.setBrush(theme.ACCENT.lighter(115) if over else theme.ACCENT)
        painter.drawRoundedRect(rect, radius, radius)
        painter.setFont(button_font())
        painter.setPen(QColor("#ffffff"))
        painter.drawText(rect, Qt.AlignCenter, label)
        return
    painter.setPen(QPen(theme.ACCENT, 1.2))
    painter.setBrush(theme.ACCENT if over else QColor(20, 22, 27, 220))
    painter.drawRoundedRect(rect, radius, radius)
    painter.setPen(QPen(QColor("#ffffff"), 1.6, Qt.SolidLine, Qt.RoundCap))
    center = rect.center()
    painter.drawLine(QPointF(center.x() - 4.0, center.y()), QPointF(center.x() + 4.0, center.y()))


def on_side(box: QRectF, side: str, width: float) -> QRectF:
    """Just outside one side of a viewport box, off the side's midpoint."""
    if side == "right":
        return QRectF(box.right() + GAP, box.center().y() + ALONG, width, SIZE)
    if side == "left":
        return QRectF(box.left() - GAP - width, box.center().y() + ALONG, width, SIZE)
    if side == "bottom":
        return QRectF(box.center().x() + ALONG, box.bottom() + GAP, width, SIZE)
    return QRectF(box.center().x() + ALONG, box.top() - GAP - SIZE, width, SIZE)


def floating_widgets(view: Any) -> list[QRectF]:
    """Widgets floating over the canvas (the quick-edit bar, the minimap), in viewport pixels."""
    viewport = view.viewport()
    offset = QPointF(viewport.geometry().topLeft())
    found = []
    for widget in view.findChildren(QWidget, options=Qt.FindDirectChildrenOnly):
        if widget is viewport or not widget.isVisible() or widget.objectName().startswith("qt_scrollarea"):
            continue
        found.append(QRectF(widget.geometry()).translated(-offset).adjusted(-4.0, -4.0, 4.0, 4.0))
    return found


def first_uncovered(view: Any, rects: list[QRectF]) -> QRectF:
    """The first of ``rects`` no floating widget covers; else the first, stepped beside what covers it."""
    try:
        covers = floating_widgets(view)
    except RuntimeError:
        covers = []
    for rect in rects:
        if not any(c.intersects(rect) for c in covers):
            return rect
    rect = rects[0]
    block = next(c for c in covers if c.intersects(rect))
    for x in (block.right() + 2.0, block.left() - 2.0 - rect.width()):
        moved = QRectF(x, rect.top(), rect.width(), rect.height())
        if not any(c.intersects(moved) for c in covers):
            return moved
    return rect


class FoldButtons(InputHandler):
    """The fold buttons of one kind of element. Subclasses fill in the element-specific parts."""

    status_collapse = "Click to collapse"
    status_expand = "Click to expand"

    def __init__(self, ui: Any) -> None:
        self.ui = ui
        self.hovered: tuple[Any, str] | None = None  # (view, element) showing its "−" button
        self.over: tuple[Any, str] | None = None  # (view, element) whose button is under the pointer

    # ---- To fill in ------------------------------------------------------------------------

    def can_fold(self, name: str) -> bool:
        """Whether ``name`` has something to fold away now (it gets a "−" button)."""
        raise NotImplementedError

    def is_collapsed(self, name: str) -> bool:
        raise NotImplementedError

    def collapsed(self) -> list[str]:
        """The collapsed elements (each shows its "+N" badge)."""
        raise NotImplementedError

    def count(self, name: str) -> int:
        """How many things a collapsed element hides."""
        raise NotImplementedError

    def toggle(self, name: str) -> None:
        raise NotImplementedError

    def hovered_element(self, e: PointerEvent) -> str | None:
        """The element the pointer is over, for the "−" button (default: the item under it)."""
        return getattr(e.item, "node_name", None)

    def place(self, view: Any, name: str, box: QRectF, width: float) -> QRectF:
        """Where the button goes, given the element's box (viewport pixels). Default: right of it."""
        return first_uncovered(view, [on_side(box, "right", width), on_side(box, "left", width)])

    # ---- Geometry --------------------------------------------------------------------------

    def label(self, name: str) -> str:
        return f"+{self.count(name)}" if self.is_collapsed(name) else "−"

    def box(self, view: Any, name: str) -> QRectF | None:
        """The element on screen (viewport pixels), or None when it isn't shown."""
        item = self.ui.canvas.item(name)
        if item is None or not item.isVisible() or not view.display.shows(name):
            return None
        try:
            return view.mapFromScene(item.scene_content_rect()).boundingRect().toRectF()
        except RuntimeError:  # replaced by a refresh
            return None

    def button_rect(self, view: Any, name: str) -> QRectF | None:
        box = self.box(view, name)
        if box is None or max(box.width(), box.height()) < MIN_ELEMENT_PX:
            return None
        if not box.adjusted(-60.0, -60.0, 60.0, 60.0).intersects(QRectF(view.viewport().rect())):
            return None
        return self.place(view, name, box, button_width(self.label(name)))

    def candidates(self, view: Any) -> list[str]:
        """Collapsed elements, selected ones that can fold, and the hovered one."""
        names = list(self.collapsed())
        selected = self.ui.session.selection.names
        if len(selected) <= MAX_SELECTED:
            names.extend(n for n in selected if n not in names and self.ui.session.scene.has(n) and self.can_fold(n))
        if self.hovered is not None and self.hovered[0] is view and self.hovered[1] not in names:
            names.append(self.hovered[1])
        return names

    def at(self, view: Any, pos: QPointF) -> str | None:
        if not view.display.show_overlays or self.ui.canvas.interacting:
            return None
        for name in reversed(self.candidates(view)):
            rect = self.button_rect(view, name)
            if rect is not None and rect.adjusted(-2.0, -2.0, 2.0, 2.0).contains(pos):
                return name
        return None

    def corridor(self, view: Any, name: str) -> QRectF | None:
        """The element, its button and the space between: hovering any of it keeps the button."""
        box, rect = self.box(view, name), self.button_rect(view, name)
        if box is None or rect is None:
            return None
        return box.united(rect).adjusted(-CORRIDOR, -CORRIDOR, CORRIDOR, CORRIDOR)

    # ---- Input -----------------------------------------------------------------------------

    def _set(self, hovered: tuple[Any, str] | None, over: tuple[Any, str] | None) -> None:
        if hovered == self.hovered and over == self.over:
            return
        for entry in (self.hovered, hovered, self.over, over):
            if entry is not None:
                entry[0].viewport().update()
        self.hovered, self.over = hovered, over

    def hover(self, e: PointerEvent) -> None:
        name = self.at(e.view, e.pos)
        if name is not None:
            self._set(self.hovered, (e.view, name))
            e.set_cursor(Qt.PointingHandCursor)
            self.ui.status(self.status_expand if self.is_collapsed(name) else self.status_collapse)
            return
        wanted = None
        if not self.ui.canvas.interacting:
            element = self.hovered_element(e)
            if element and self.can_fold(element) and not self.is_collapsed(element):
                wanted = (e.view, element)
            elif self.hovered is not None and self.hovered[0] is e.view:
                corridor = self.corridor(e.view, self.hovered[1])  # on the way to the button
                if corridor is not None and corridor.contains(e.pos):
                    wanted = self.hovered
        self._set(wanted, None)

    def pointer(self, e: PointerEvent) -> str | None:
        if e.kind not in ("press", "double") or e.button != Qt.LeftButton or e.modifiers:
            return None
        name = self.at(e.view, e.pos)
        if name is None:
            return None
        if e.kind == "press":
            self.toggle(name)
        self._set(None, None)
        return HANDLED

    def leave(self, view: Any) -> None:
        if (self.hovered and self.hovered[0] is view) or (self.over and self.over[0] is view):
            self._set(None, None)

    # ---- Painting --------------------------------------------------------------------------

    def paint(self, view: Any, painter: QPainter) -> None:
        if not view.display.show_overlays:
            return
        names = self.candidates(view)
        if not names:
            return
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, True)
        for name in names:
            rect = self.button_rect(view, name)
            if rect is None:
                continue
            over = self.over is not None and self.over[0] is view and self.over[1] == name
            paint_button(painter, rect, self.is_collapsed(name), self.label(name), over)
        painter.restore()

    def install(self, ui: Any, priority: float, order: float) -> None:
        ui.input_handler(self, priority)
        ui.overlay(self.paint, order=order)
