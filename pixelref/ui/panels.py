"""Panels: Tools, Outliner, Attribute Editor — always at hand, outside the tiling layout.

A panel is a widget a plugin registers with :class:`PanelType`. Each panel has
a *mode*, chosen by the user and remembered:

* ``docked``   — a section of the **sidebar** next to the tiling area of the
  main window (the same in every workspace; drag its edge to resize, Tab hides).
* ``floating`` — a **card floating over the canvas**: drag its title to move
  it, its corner to resize, collapse it to its title.
* ``hidden``   — not on screen.

Docked panels can share one section of the sidebar: its title row shows a tab for each, and one
of them is in front. The user decides which: drag a panel's title onto another section, or use
the right-click menu (``panels.tab_with``). Only Outliner and Files start out together.

The **panel tabs** on the window's edge (next to the sidebar) show every panel:
click one to show or hide it, right-click for its modes.

Whatever the mode, a panel can **pop up** on demand (``Alt+T`` tools,
``Alt+O`` outliner, ``Alt+A`` / ``Alt+Enter`` attribute editor): at the
cursor, or next to the selection. A pop-up closes when you click back on the
canvas or press Esc; its pin button turns the panel into a floating card.

Workspaces whose ``window_style`` has ``"panels": false`` (Present)
show neither the sidebar nor floating cards — pop-ups still work there.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable

from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, QRect, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QCursor, QGuiApplication, QPainter
from PySide6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QScrollArea,
    QSplitter,
    QToolButton,
    QVBoxLayout,
    QWidget,
)
from shiboken6 import isValid

from ..core.extensions import Disposable
from .focus import EdgeBar
from .glass import Sheet, glass_menu
from .icons import ICON_COLOR, icon, icon_pixmap, toggle_icon
from .widgets import WindowDrag

if TYPE_CHECKING:
    from .app import App

logger = logging.getLogger(__name__)

MODES = ("docked", "floating", "hidden")
QWIDGETSIZE_MAX = 16777215
SIDEBAR_DEFAULT_WIDTH = 300
SIDEBAR_MIN_WIDTH = 220
SIDEBAR_MAX_WIDTH = 640
DEFAULT_SIDE = "right"


@dataclass
class PanelType:
    """A panel a plugin offers (see the module docstring)."""

    id: str
    title: str
    factory: Callable[[QWidget | None], QWidget]  # parent -> the panel widget; called once per host
    icon: str = ""
    color: str = ""  # accent of its header and tab, so each panel is recognisable at a glance
    order: float = 50.0  # top to bottom in the sidebar
    default_mode: str = "docked"
    dispose: Callable[[QWidget], None] | None = None
    popup_keys: tuple[str, ...] = ()  # default keys that pop the panel up
    popup_anchor: str = "cursor"  # "cursor" or "selection"
    popup_size: tuple[int, int] = (320, 440)
    popup_closes_on: tuple[str, ...] = ()  # UI events that close the pop-up (tools: "tool.changed")
    float_size: tuple[int, int] = (300, 380)
    stretch: int = 1  # share of the sidebar's height (0: as tall as its content needs, see max_share)
    keywords: str = ""
    plugin: str | None = None
    max_share: float = 0.4  # with stretch=0: the most of the sidebar's height its content gets
    tab_group: str = ""  # starts out sharing a sidebar section with the panels of this group
    on_edge: bool = True  # False: its tab is on the window edge only while it is open (else behind "⋯")
    listed: bool = True  # False: never on the window edge, for panels opened from the board itself


def _tool_button(icon_name: str, tip: str, parent: QWidget) -> QToolButton:
    button = QToolButton(parent)
    button.setObjectName("tileHeaderButton")
    button.setIcon(icon(icon_name, "#8a93a3"))
    button.setIconSize(QSize(14, 14))
    button.setToolTip(tip)
    button.setFocusPolicy(Qt.NoFocus)
    button.setAutoRaise(True)
    return button


def panel_color(ptype: PanelType) -> str:
    return ptype.color or ICON_COLOR


class PanelHeader(QFrame):
    """Title row shared by sidebar sections, floating cards and pop-ups: a chevron
    (collapse), the panel's icon and a stripe in its colour, its title, buttons."""

    def __init__(self, ptype: PanelType, parent: QWidget) -> None:
        super().__init__(parent)
        self.setObjectName("tileHeader")
        self.setFixedHeight(26)
        if ptype.color:
            self.setStyleSheet(f"#tileHeader {{ border-left: 3px solid {ptype.color}; }}")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(4, 0, 2, 0)
        layout.setSpacing(4)
        self.arrow = QLabel(self)
        self.arrow.setFixedSize(12, 12)
        self.icon_label = QLabel(self)
        self.icon_label.setFixedSize(16, 16)
        if ptype.icon:
            self.icon_label.setPixmap(icon_pixmap(ptype.icon, 16, panel_color(ptype)))
        self.title = QLabel(ptype.title, self)
        self.title.setObjectName("tileTitle")
        layout.addWidget(self.arrow)
        layout.addWidget(self.icon_label)
        layout.addWidget(self.title)
        self.tabs: dict[str, QToolButton] = {}  # shown instead of the title when panels share the section
        self._tab_row = QHBoxLayout()
        self._tab_row.setSpacing(0)
        layout.addLayout(self._tab_row)
        layout.addStretch(1)
        self.buttons = layout
        self.set_arrow(False)

    def set_arrow(self, collapsed: bool) -> None:
        self.arrow.setPixmap(icon_pixmap("chevron_right" if collapsed else "chevron_down", 12, "#8a93a3"))

    def set_tabs(self, manager: "PanelManager", types: list[PanelType], front: str) -> None:
        """A tab for each of ``types`` (two or more), ``front`` lit; with fewer, the plain title."""
        ids = [t.id for t in types] if len(types) > 1 else []
        if ids != list(self.tabs):
            for button in self.tabs.values():
                self._tab_row.removeWidget(button)
                button.hide()
                button.deleteLater()
            self.tabs = {}
            for ptype in types if ids else []:
                button = QToolButton(self)
                button.setObjectName("panelTab")
                button.setCheckable(True)
                button.setFocusPolicy(Qt.NoFocus)
                button.setCursor(Qt.PointingHandCursor)
                button.setIcon(icon(ptype.icon or "window", panel_color(ptype)))
                button.setIconSize(QSize(14, 14))
                button.setText(ptype.title)
                button.setAccessibleName(ptype.title)
                button.setToolTip(f"{ptype.title}\nDrag it to another section, or right-click, to rearrange the tabs")
                button.installEventFilter(manager.drag)
                button.setProperty("panel", ptype.id)
                button.clicked.connect(lambda _c=False, p=ptype.id: manager.tab_clicked(p))
                button.setContextMenuPolicy(Qt.CustomContextMenu)
                button.customContextMenuRequested.connect(
                    lambda pos, p=ptype.id, b=button: manager.rail is not None and manager.rail.show_menu(p, b, pos))
                self._tab_row.addWidget(button)
                self.tabs[ptype.id] = button
            self.icon_label.setVisible(not ids)
            self.title.setVisible(not ids)
        for panel_id, button in self.tabs.items():
            button.setChecked(panel_id == front)
        self.fit_tabs()

    def fit_tabs(self) -> None:
        """Icons and names if they fit, else names only, else a name just for the tab in front."""
        if not self.tabs:
            return
        room = self.width() - 24 - sum(b.sizeHint().width() + 4 for b in self.findChildren(QToolButton)
                                       if b.objectName() == "tileHeaderButton")
        for behind in (Qt.ToolButtonTextBesideIcon, Qt.ToolButtonTextOnly, Qt.ToolButtonIconOnly):
            for button in self.tabs.values():
                button.setToolButtonStyle(Qt.ToolButtonTextOnly if behind == Qt.ToolButtonTextOnly else
                                          Qt.ToolButtonTextBesideIcon if button.isChecked() else behind)
            if sum(button.sizeHint().width() for button in self.tabs.values()) <= room:
                return

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return QSize(0, super().minimumSizeHint().height())  # the tabs adapt to the sidebar's width

    def resizeEvent(self, event) -> None:  # noqa: ANN001, N802
        super().resizeEvent(event)
        self.fit_tabs()

    def add_button(self, icon_name: str, tip: str, callback: Callable[[], None]) -> QToolButton:
        button = _tool_button(icon_name, tip, self)
        button.clicked.connect(lambda _checked=False: callback())
        self.buttons.addWidget(button)
        return button


# ---- Sidebar ---------------------------------------------------------------------------------------


class PanelSection(QFrame):
    """One docked panel in the sidebar: a collapsible header over the panel."""

    def __init__(self, manager: "PanelManager", ptype: PanelType) -> None:
        super().__init__(None)
        self.manager = manager
        self.ptype = ptype
        self.setObjectName("panelSection")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.header = PanelHeader(ptype, self)
        self.header.setCursor(Qt.PointingHandCursor)
        self.header.setToolTip("Click to collapse or expand · drag onto another section to share it as tabs")
        self.header.setProperty("panel", ptype.id)
        self.header.installEventFilter(manager.drag)
        self.header.setContextMenuPolicy(Qt.CustomContextMenu)
        self.header.customContextMenuRequested.connect(
            lambda pos: manager.rail is not None and manager.rail.show_menu(ptype.id, self.header, pos))
        self.header.add_button("float", "Float over the canvas", lambda: manager.set_mode(ptype.id, "floating"))
        self.header.add_button("close", "Hide (its tab on the window edge brings it back)",
                               lambda: manager.set_mode(ptype.id, "hidden"))
        self.header.mouseReleaseEvent = self._header_released  # type: ignore[method-assign]
        layout.addWidget(self.header)
        self.body = QWidget(self)
        self.body_layout = QVBoxLayout(self.body)
        self.body_layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.body, 1)
        self.widget: QWidget | None = None
        self._content_height = -1
        if ptype.stretch == 0:  # follows its content: watch for it growing and shrinking
            self.body.installEventFilter(self)
        self.set_collapsed(ptype.id in manager.collapsed)

    @property
    def slot(self) -> str:
        """What its height is remembered under: the tabs of a section share one height."""
        return self.manager.slot(self.ptype.id)

    @property
    def stretch(self) -> int:
        """Its share of the sidebar: the largest among its tabs, so changing tabs moves nothing."""
        return max((t.stretch for t in self.manager.tab_members(self.ptype.id)), default=self.ptype.stretch)

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:  # noqa: N802
        if event.type() == QEvent.LayoutRequest and obj is self.body and self.widget is not None:
            height = self.widget.sizeHint().height()
            if height != self._content_height:
                self._content_height = height
                if self.manager.sidebar is not None and not self.collapsed:
                    self.manager.sidebar.reflow()
        return super().eventFilter(obj, event)

    def set_widget(self, widget: QWidget) -> None:
        if self.widget is widget:
            return
        self.widget = widget
        widget.setParent(self.body)
        self.body_layout.addWidget(widget)
        widget.show()

    def take_widget(self) -> QWidget | None:
        widget, self.widget = self.widget, None
        if widget is not None:
            self.body_layout.removeWidget(widget)
        return widget

    @property
    def collapsed(self) -> bool:
        return not self.body.isVisibleTo(self)

    def set_collapsed(self, collapsed: bool) -> None:
        self.body.setVisible(not collapsed)
        self.header.set_arrow(collapsed)
        self.setMaximumHeight(self.header.height() if collapsed else QWIDGETSIZE_MAX)

    def _header_released(self, event) -> None:  # noqa: ANN001
        if event.button() == Qt.LeftButton and self.header.rect().contains(event.position().toPoint()):
            self.manager.set_collapsed(self.ptype.id, not self.collapsed)


class PanelDrag(QObject):
    """Dragging a docked panel by its title or tab: onto another section they become tabs of one
    section; below the title row of its own shared section, it gets a section of its own."""

    def __init__(self, manager: "PanelManager") -> None:
        super().__init__()
        self.manager = manager
        self._start: QPoint | None = None
        self._active = False
        self._drop: tuple[str, str | None] | None = None  # (panel, target; None: its own section)
        self._hint: QLabel | None = None

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:  # noqa: N802
        kind = event.type()
        if kind == QEvent.MouseButtonPress and event.button() == Qt.LeftButton:
            self._start = event.globalPosition().toPoint()
        elif kind == QEvent.MouseMove and self._start is not None:
            position = event.globalPosition().toPoint()
            if not self._active and (position - self._start).manhattanLength() >= QApplication.startDragDistance():
                self._active = True
            if self._active:
                self._move(str(obj.property("panel")), position)
                return True
        elif kind == QEvent.MouseButtonRelease and self._start is not None and event.button() == Qt.LeftButton:
            active, drop = self._active, self._drop
            self.cancel()
            if active:
                if isinstance(obj, QAbstractButton):
                    obj.setDown(False)
                if drop is not None:  # later: the title being dragged may go away
                    QTimer.singleShot(0, lambda: self.manager.app.run_command("panels.tab_with", *drop))
                return True
        return False

    def cancel(self) -> None:
        self._start, self._active, self._drop = None, False, None
        if self._hint is not None:
            self._hint.hide()

    def _move(self, panel_id: str, position: QPoint) -> None:
        sidebar = self.manager.sidebar
        self._drop = None
        if sidebar is None:
            return
        if self._hint is None or not isValid(self._hint) or self._hint.parent() is not sidebar:
            self._hint = QLabel(sidebar)
            self._hint.setObjectName("panelDropHint")
            self._hint.setAlignment(Qt.AlignCenter)
            self._hint.setWordWrap(True)
            self._hint.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        types = self.manager.types
        for target, section in sidebar.sections.items():
            local = section.mapFromGlobal(position)
            if not section.isVisible() or not section.rect().contains(local):
                continue
            members = [t.id for t in self.manager.tab_members(target)]
            if panel_id not in members:
                self._drop = (panel_id, target)
                names = " + ".join(types[m].title for m in (*members, panel_id))
                self._hint.setText(f"Share as tabs:\n{names}")
            elif len(members) > 1 and local.y() > section.header.height():
                self._drop = (panel_id, None)
                self._hint.setText(f"{types[panel_id].title}:\na section of its own")
            break
        if self._drop is None:
            self._hint.hide()
            return
        self._hint.setGeometry(QRect(section.mapTo(sidebar, QPoint(0, 0)), section.size()))
        self._hint.show()
        self._hint.raise_()


class Sidebar(QFrame):
    """The panel column of the main window (outside the tiling area)."""

    def __init__(self, manager: "PanelManager") -> None:
        super().__init__(None)
        self.manager = manager
        self.setObjectName("panelSidebar")
        self.setMinimumWidth(SIDEBAR_MIN_WIDTH)
        self.setMaximumWidth(SIDEBAR_MAX_WIDTH)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.splitter = QSplitter(Qt.Vertical, self)
        self.splitter.setChildrenCollapsible(False)
        self.splitter.splitterMoved.connect(lambda *_a: manager.remember_section_sizes())
        self._fitted: dict[str, int] = {}  # the height each content-sized section was last given
        layout.addWidget(self.splitter, 1)
        layout.addStretch(0)  # takes the leftover height once fit_collapsed caps the splitter
        self.sections: dict[str, PanelSection] = {}

    def set_sections(self, sections: list[PanelSection]) -> None:
        for index, section in enumerate(sections):
            if self.splitter.indexOf(section) != index:
                self.splitter.insertWidget(index, section)
            section.show()
        self.sections = {s.ptype.id: s for s in sections}
        for index, section in enumerate(sections):
            self.splitter.setStretchFactor(index, section.stretch)
        self.distribute()
        self.fit_collapsed()

    def fit_collapsed(self) -> None:
        """With every section collapsed, shrink the splitter to its headers so they sit at the top
        (left alone, the splitter spreads the spare height above and below them, centring them)."""
        sections = [s for s in self.sections.values() if self.splitter.indexOf(s) >= 0 and not s.isHidden()]
        if sections and all(s.collapsed for s in sections):
            height = sum(s.maximumHeight() for s in sections) + self.splitter.handleWidth() * (len(sections) - 1)
            self.splitter.setMaximumHeight(height)
        else:
            self.splitter.setMaximumHeight(QWIDGETSIZE_MAX)

    def distribute(self) -> None:
        """Remembered section heights, else: content-sized sections first, the rest by stretch."""
        sections = [s for s in self.sections.values() if self.splitter.indexOf(s) >= 0 and not s.isHidden()]
        sections.sort(key=lambda s: self.splitter.indexOf(s))
        total = self.splitter.height()
        if not sections or total < 100:
            return
        stored = self.manager.section_sizes()
        sized = {s.ptype.id: self.content_height(s, total) for s in sections if s.stretch == 0}
        others = [s for s in sections if s.stretch]
        if stored and all(s.slot in stored for s in others):
            sized.update({s.ptype.id: int(stored[s.slot]) for s in others})
        else:
            rest = max(0, total - sum(sized.values()))
            weights = sum(s.stretch for s in others) or 1
            sized.update({s.ptype.id: rest * s.stretch // weights for s in others})
        sizes = [sized[s.ptype.id] for s in sections]
        self.splitter.setSizes(sizes)
        self.reflow()

    def content_height(self, section: PanelSection, total: int) -> int:
        """The height of a content-sized section (``stretch=0``): what the user dragged it to, else
        what its content needs, up to its ``max_share`` of the sidebar."""
        dragged = self.manager.dragged_heights().get(section.ptype.id)
        content = section.widget.sizeHint().height() if section.widget is not None else 0
        want = int(dragged) if dragged else section.header.height() + content + 1
        limit = total if dragged else int(total * section.ptype.max_share)
        return max(section.minimumSizeHint().height(), min(want, limit))

    def dragged_sections(self) -> dict[str, int]:
        """The content-sized sections whose height isn't the one they were given: the user dragged them."""
        sizes = self.splitter.sizes()
        out = {}
        for panel_id, given in self._fitted.items():
            section = self.sections.get(panel_id)
            index = self.splitter.indexOf(section) if section is not None else -1
            if index >= 0 and not section.collapsed and not section.isHidden() and sizes[index] != given:
                out[panel_id] = sizes[index]
        return out

    def reflow(self, opened: PanelSection | None = None) -> None:
        """Give content-sized sections the height they need, shrink collapsed sections' slots to their
        headers and share the freed height among the open
        ones (the splitter keeps a slot's size when its widget's maximum shrinks, leaving a gap).
        ``opened``, a section just expanded, gets its remembered height back from the others."""
        widgets = [self.splitter.widget(i) for i in range(self.splitter.count())]
        sizes = self.splitter.sizes()
        total = sum(sizes)
        if total <= 0:
            return
        fixed: dict[int, int] = {}
        content: dict[int, int] = {}
        for index, widget in enumerate(widgets):
            if widget.isHidden():
                fixed[index] = 0
            elif isinstance(widget, PanelSection) and widget.collapsed:
                fixed[index] = widget.maximumHeight()
            elif isinstance(widget, PanelSection) and widget.stretch == 0:
                content[index] = self.content_height(widget, total)
        free = [i for i in range(len(widgets)) if i not in fixed and i not in content]
        if free:
            fixed.update(content)
        elif content:  # nothing else is open: they share the whole height
            free = list(content)
        else:
            return  # all collapsed: fit_collapsed pins them to the top
        spare = max(0, total - sum(fixed.values()))
        index = widgets.index(opened) if opened is not None and opened in widgets else -1
        if index in free and len(free) > 1:
            stored = self.manager.section_sizes().get(opened.slot)
            want = int(stored) if stored else min(total // 3, opened.header.height() + (
                opened.widget.sizeHint().height() if opened.widget is not None else 0))
            fixed[index] = max(opened.minimumSizeHint().height(), min(want, spare // 2))
            free.remove(index)
            spare -= fixed[index]
        weights = [max(1, sizes[i]) for i in free]
        shares = [spare * w // sum(weights) for w in weights]
        shares[-1] += spare - sum(shares)
        fixed.update(zip(free, shares))
        self.splitter.setSizes([fixed[i] for i in range(len(widgets))])
        applied = self.splitter.sizes()
        self._fitted = {widgets[i].ptype.id: applied[i] for i in content if i not in free}

    def resizeEvent(self, event) -> None:  # noqa: ANN001, N802
        first = event.oldSize().height() < 100 <= event.size().height()
        super().resizeEvent(event)
        if first:
            self.distribute()
        elif event.oldSize().height() != event.size().height():
            self.reflow()  # the splitter scales every section: content-sized ones keep their height


# ---- Floating cards ------------------------------------------------------------------------------------


class _Grip(QWidget):
    """Bottom-right resize handle of a floating card."""

    def __init__(self, card: "FloatCard") -> None:
        super().__init__(card)
        self.card = card
        self.setFixedSize(14, 14)
        self.setCursor(Qt.SizeFDiagCursor)
        self._start: tuple[QPointF, QSize] | None = None

    def paintEvent(self, _event) -> None:  # noqa: ANN001, N802
        from PySide6.QtGui import QColor, QPainter

        painter = QPainter(self)
        painter.setPen(QColor("#5a6272"))
        for offset in (4, 8, 12):
            painter.drawLine(self.width() - 1, self.height() - offset, self.width() - offset, self.height() - 1)

    def mousePressEvent(self, event) -> None:  # noqa: ANN001, N802
        self._start = (event.globalPosition(), self.card.size())

    def mouseMoveEvent(self, event) -> None:  # noqa: ANN001, N802
        if self._start is not None:
            start, size = self._start
            delta = event.globalPosition() - start
            self.card.resize(max(200, int(size.width() + delta.x())), max(80, int(size.height() + delta.y())))
            self.card.clamp()

    def mouseReleaseEvent(self, _event) -> None:  # noqa: ANN001, N802
        self._start = None
        self.card.manager.remember_card(self.card)


class FloatCard(QFrame):
    """A panel floating over the tiling area of the main window."""

    def __init__(self, manager: "PanelManager", ptype: PanelType, area: QWidget) -> None:
        super().__init__(area)
        self.manager = manager
        self.ptype = ptype
        self.setObjectName("floatCard")
        self.glass = Sheet(self, over_board=True)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(1, 1, 1, 1)
        layout.setSpacing(0)
        self.header = PanelHeader(ptype, self)
        self.header.setCursor(Qt.SizeAllCursor)
        self.header.setToolTip("Drag to move · double-click to collapse")
        self.header.add_button(f"dock_{manager.side}", "Dock in the sidebar",
                               lambda: manager.set_mode(ptype.id, "docked"))
        self.header.add_button("close", "Hide (its tab on the window edge brings it back)",
                               lambda: manager.set_mode(ptype.id, "hidden"))
        self.header.mousePressEvent = self._press  # type: ignore[method-assign]
        self.header.mouseMoveEvent = self._move  # type: ignore[method-assign]
        self.header.mouseReleaseEvent = self._release  # type: ignore[method-assign]
        self.header.mouseDoubleClickEvent = lambda _e: self.set_collapsed(not self.collapsed)  # type: ignore
        layout.addWidget(self.header)
        self.body = QWidget(self)
        self.body_layout = QVBoxLayout(self.body)
        self.body_layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.body, 1)
        self.grip = _Grip(self)
        self.widget: QWidget | None = None
        self._drag: QPointF | None = None
        self._expanded_height = ptype.float_size[1]
        geometry = manager.card_geometry(ptype.id)
        if geometry:
            self.setGeometry(QRect(*geometry[:4]))
            self._expanded_height = max(80, geometry[3])
        else:
            index = sorted(manager.types).index(ptype.id) if ptype.id in manager.types else 0
            self.setGeometry(QRect(12 + 24 * index, 12 + 24 * index, *ptype.float_size))
        self.set_collapsed(ptype.id in manager.collapsed_cards)

    def set_widget(self, widget: QWidget) -> None:
        if self.widget is widget:
            return
        self.widget = widget
        widget.setParent(self.body)
        self.body_layout.addWidget(widget)
        widget.show()

    def take_widget(self) -> QWidget | None:
        widget, self.widget = self.widget, None
        if widget is not None:
            self.body_layout.removeWidget(widget)
        return widget

    @property
    def collapsed(self) -> bool:
        return not self.body.isVisibleTo(self)

    def set_collapsed(self, collapsed: bool) -> None:
        if collapsed and not self.collapsed:
            self._expanded_height = self.height()
        self.body.setVisible(not collapsed)
        self.grip.setVisible(not collapsed)
        self.header.set_arrow(collapsed)
        self.resize(self.width(), self.header.height() + 2 if collapsed else self._expanded_height)
        self.manager.set_card_collapsed(self.ptype.id, collapsed)
        self.clamp()

    def resizeEvent(self, event) -> None:  # noqa: ANN001, N802
        super().resizeEvent(event)
        self.grip.move(self.width() - self.grip.width() - 1, self.height() - self.grip.height() - 1)
        self.grip.raise_()

    def clamp(self) -> None:
        area = self.parentWidget()
        if area is None:
            return
        x = max(0, min(self.x(), area.width() - min(self.width(), 80)))
        y = max(0, min(self.y(), area.height() - self.header.height()))
        if (x, y) != (self.x(), self.y()):
            self.move(x, y)

    def _press(self, event) -> None:  # noqa: ANN001
        if event.button() == Qt.LeftButton:
            self._drag = event.globalPosition() - QPointF(self.pos())
            self.raise_()

    def _move(self, event) -> None:  # noqa: ANN001
        if self._drag is not None:
            self.move((event.globalPosition() - self._drag).toPoint())
            self.clamp()

    def _release(self, _event) -> None:  # noqa: ANN001
        if self._drag is not None:
            self._drag = None
            self.manager.remember_card(self)


# ---- Panel tabs -------------------------------------------------------------------------------------


class PanelTab(QAbstractButton):
    """A vertical tab on the window edge: the panel's icon and its name, read top to bottom."""

    WIDTH = 26
    ICON_HEIGHT = 32

    def __init__(self, ptype: PanelType, rail: "PanelRail") -> None:
        super().__init__(rail)
        self.ptype = ptype
        self.rail = rail
        self.icon_only = False
        self.setCheckable(True)
        self.setFocusPolicy(Qt.NoFocus)
        self.setCursor(Qt.PointingHandCursor)
        self.setAttribute(Qt.WA_Hover, True)

    def set_icon_only(self, icon_only: bool) -> None:
        if icon_only != self.icon_only:
            self.icon_only = icon_only
            self.updateGeometry()
            self.update()

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(self.WIDTH, self.ICON_HEIGHT if self.icon_only else self.full_height())

    def full_height(self) -> int:
        return 8 + 16 + 8 + self.fontMetrics().horizontalAdvance(self.ptype.title) + 10

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return self.sizeHint()

    def paintEvent(self, _event) -> None:  # noqa: ANN001, N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        rect = self.rect()
        checked, hover = self.isChecked(), self.underMouse()
        if checked or hover:
            painter.fillRect(rect, QColor("#1c2230" if checked else "#1d2027"))
        accent = QColor(panel_color(self.ptype))
        if checked:  # a bar on the side facing the panels
            x = 0 if self.rail.side == "right" else rect.width() - 3
            painter.fillRect(QRectF(x, 3, 3, rect.height() - 6), accent)
        else:
            accent.setAlpha(170 if hover else 120)
        painter.drawPixmap(QPointF((rect.width() - 16) / 2, 8),
                           icon_pixmap(self.ptype.icon or "window", 16, accent.name(QColor.HexArgb)))
        if self.icon_only:
            return
        painter.setPen(QColor("#d5e8ff" if checked else "#c8cdd8" if hover else "#7d8594"))
        metrics = self.fontMetrics()
        # Rotated a quarter turn clockwise: the text reads top to bottom, centred in the tab.
        painter.translate(rect.width() / 2 - (metrics.ascent() - metrics.descent()) / 2, 8 + 16 + 8)
        painter.rotate(90)
        painter.drawText(QPointF(0, 0), self.ptype.title)


class PanelRail(QFrame):
    """The column of panel tabs on the window edge, beside the sidebar. Closed panels' tabs show
    only their icon, open ones also their name; if even that is too tall the tabs scroll
    (mouse wheel), so they never set the window's minimum height."""

    def __init__(self, manager: "PanelManager") -> None:
        super().__init__(None)
        self.manager = manager
        self.setObjectName("panelRail")
        self.setFixedWidth(PanelTab.WIDTH + 1)
        self.side = manager.side
        self.setProperty("side", self.side)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.scroll = QScrollArea(self)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        # By name: a bare "background: transparent" reaches the tabs' tooltips too (black on black).
        self.scroll.setStyleSheet("#railTabs { background: transparent; }")
        outer.addWidget(self.scroll)
        content = QWidget()
        content.setObjectName("railTabs")
        self.scroll.setWidget(content)
        self._layout = QVBoxLayout(content)
        self._layout.setContentsMargins(0, 4, 0, 4)
        self._layout.setSpacing(2)
        self.tabs: dict[str, PanelTab] = {}
        self.rebuild()

    def set_side(self, side: str) -> None:
        if side != self.side:
            self.side = side
            self.setProperty("side", side)
            self.style().unpolish(self)
            self.style().polish(self)
            self.update()

    def rebuild(self) -> None:
        while self._layout.count():
            item = self._layout.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
        self.tabs = {}
        app = self.manager.app
        for ptype in self.manager.ordered():
            tab = PanelTab(ptype, self)
            keys = ", ".join(ptype.popup_keys)
            tab.base_tip = (f"<b>{ptype.title}</b><br>Click to show or hide it"
                            + (f"<br>{keys} pops it up anywhere" if keys else "")
                            + "<br>Right-click: docked, floating, pop-up only or in a tab")
            tab.clicked.connect(lambda _c=False, p=ptype.id: app.run_command("panels.toggle", p))
            tab.setContextMenuPolicy(Qt.CustomContextMenu)
            tab.customContextMenuRequested.connect(lambda pos, p=ptype.id, t=tab: self.show_menu(p, t, pos))
            self._layout.addWidget(tab)
            self.tabs[ptype.id] = tab
        self.more = QToolButton(self)
        self.more.setObjectName("tileHeaderButton")
        self.more.setText("⋯")
        self.more.setFixedSize(PanelTab.WIDTH, 24)
        self.more.setFocusPolicy(Qt.NoFocus)
        self.more.setToolTip("More panels")
        self.more.setAccessibleName("More panels")
        self.more.clicked.connect(self.show_more)
        self._layout.addWidget(self.more)
        self._layout.addStretch(1)
        self.refresh()

    def refresh(self) -> None:
        for panel_id, tab in self.tabs.items():
            if panel_id not in self.manager.types:  # its plugin was just switched off: rebuilt in a moment
                tab.hide()
                continue
            tab.setChecked(self.manager.is_open(panel_id))
            others = [t.title for t in self.manager.tab_members(panel_id) if t.id != panel_id]
            shared = f"<br>Shares a section with {', '.join(others)}" \
                if others and self.manager.mode(panel_id) == "docked" else ""
            tab.setToolTip(tab.base_tip + shared)
            tab.setVisible(self.manager.types[panel_id].listed and panel_id not in self.put_away())
        self.more.setVisible(bool(self.put_away()))
        self.fit()

    def put_away(self) -> list[str]:
        """The panels behind the "⋯" button: closed, and not kept on the edge."""
        manager = self.manager
        return [p for p in self.tabs if p in manager.types and manager.types[p].listed and manager.mode(p) == "hidden"
                and not manager.on_edge(p)]

    def more_menu(self) -> QMenu:
        menu = QMenu(self.more)
        for panel_id in self.put_away():
            ptype = self.manager.types[panel_id]
            menu.addAction(icon(ptype.icon or "window", panel_color(ptype)), ptype.title,
                           lambda p=panel_id: self.manager.app.run_command("panels.toggle", p))
        return menu

    def show_more(self) -> None:
        self.more_menu().exec(self.more.mapToGlobal(QPoint(0, self.more.height())))

    def fit(self) -> None:
        """Closed panels' tabs show only their icon (the name is in the tooltip); open ones keep
        their name. Not tied to the window height, so every platform and font gives the same rail."""
        for tab in self.tabs.values():
            tab.set_icon_only(not tab.isChecked())

    def resizeEvent(self, event) -> None:  # noqa: ANN001, N802
        super().resizeEvent(event)
        self.fit()

    def show_menu(self, panel_id: str, tab: QWidget, pos: QPoint) -> None:
        actions = self.manager.app.actions
        menu = QMenu(tab)
        menu.addAction(actions.get(f"panels.popup.{panel_id}"))
        menu.addSeparator()
        for mode in MODES:
            menu.addAction(actions.get(f"panels.mode.{panel_id}.{mode}"))
        self.manager.fill_tabs_menu(menu, panel_id)
        keep = menu.addAction("Keep on the Window Edge", lambda: self.manager.set_on_edge(
            panel_id, not self.manager.on_edge(panel_id)))
        keep.setCheckable(True)
        keep.setChecked(self.manager.on_edge(panel_id))
        menu.addSeparator()
        other = "left" if self.manager.side == "right" else "right"
        menu.addAction(icon(f"dock_{other}"), f"Move the Panels to the {other.title()}",
                       lambda: self.manager.app.run_command("panels.set_side", other))
        menu.exec(tab.mapToGlobal(pos))


# ---- Pop-ups ------------------------------------------------------------------------------------------------


class PanelPopup(QFrame):
    """A panel shown on demand next to the cursor or the selection."""

    def __init__(self, manager: "PanelManager", ptype: PanelType, owner: QWidget | None) -> None:
        super().__init__(owner, Qt.Tool | Qt.FramelessWindowHint)
        self.manager = manager
        self.ptype = ptype
        self.setObjectName("panelPopup")
        self.glass = Sheet(self, movable=True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, False)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(1, 1, 1, 1)
        layout.setSpacing(0)
        self.header = PanelHeader(ptype, self)
        self.header.arrow.hide()
        self.header.setCursor(Qt.SizeAllCursor)
        self.header.setToolTip("Drag to move")
        WindowDrag(self.header, self)
        self.header.add_button("pin", "Keep it open: float it over the canvas",
                               lambda: manager.pin_popup(ptype.id))
        self.header.add_button("close", "Close (Esc)", self.close)
        layout.addWidget(self.header)
        self.widget = ptype.factory(self)
        layout.addWidget(self.widget, 1)
        self.resize(*ptype.popup_size)

    def keyPressEvent(self, event) -> None:  # noqa: ANN001, N802
        if event.key() == Qt.Key_Escape:
            self.close()
            return
        super().keyPressEvent(event)

    def closeEvent(self, event) -> None:  # noqa: ANN001, N802
        super().closeEvent(event)
        self.manager.popup_closed(self)


_MOUSE_PRESS, _POLISH = QEvent.MouseButtonPress, QEvent.Polish  # (enum attribute lookups are slow per event)


class _OutsideClickFilter(QObject):
    """Closes the open pop-up when the user clicks in a main window outside it. Being the one that
    sees every widget anyway, it also gives each menu its glass, a plugin's and a text field's too."""

    def __init__(self, manager: "PanelManager") -> None:
        super().__init__()
        self.manager = manager

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:  # noqa: N802
        # Sees every event of the application: test the cheap condition first.
        if event.type() == _POLISH and isinstance(obj, QMenu):
            glass_menu(obj)
        if self.manager.open_popup is not None and event.type() == _MOUSE_PRESS:
            popup = self.manager.open_popup
            if isinstance(obj, QWidget):
                window = obj.window()
                if window is not popup and not popup.isAncestorOf(obj) and window in self.manager.app_windows():
                    popup.close()
        return False


# ---- The manager --------------------------------------------------------------------------------------------


class PanelManager:
    """Owns panel types, their modes and where their widgets live."""

    def __init__(self, app: "App") -> None:
        self.app = app
        self.settings = app.settings.scoped("panels")
        self.types: dict[str, PanelType] = {}
        self.mains: dict[str, QWidget] = {}  # the docked/floating instance of each panel
        self.sections: dict[str, PanelSection] = {}
        self.cards: dict[str, FloatCard] = {}
        self.popups: dict[str, PanelPopup] = {}
        self._popup_hooks: dict[str, list[Disposable]] = {}
        self.open_popup: PanelPopup | None = None
        self.window: Any = None  # the main OutputWindow
        self.sidebar: Sidebar | None = None
        self.rail: PanelRail | None = None
        self.rail_edge: EdgeBar | None = None
        self._hidden_before: bool | None = None  # hidden_all when Focus mode began
        self.hidden_all = False
        self.window_allows = True
        self._modes: dict[str, str] = self._json("modes", {})
        self._fronts: dict[str, str] = self._json("fronts", {})  # tab group -> its panel in front
        self._groups: dict[str, str] = self._json("groups", {})  # panel -> the tab group the user put it in
        self.drag = PanelDrag(self)
        self.collapsed: set[str] = set(self._json("collapsed", []))
        self.collapsed_cards: set[str] = set(self._json("collapsed_cards", []))
        self._filter = _OutsideClickFilter(self)
        QApplication.instance().installEventFilter(self._filter)
        self._updating = False
        self._width_applied = False

    # ---- Settings helpers ---------------------------------------------------------------

    def _json(self, key: str, default: Any) -> Any:
        raw = self.settings.value(key, "")
        if not raw:
            return default
        try:
            return json.loads(raw)
        except (TypeError, ValueError):
            return default

    def _store(self, key: str, value: Any) -> None:
        self.settings.setValue(key, json.dumps(value))

    @property
    def side(self) -> str:
        side = str(self.settings.value("side", DEFAULT_SIDE) or DEFAULT_SIDE)
        return side if side in ("left", "right") else DEFAULT_SIDE

    @property
    def width(self) -> int:
        try:
            value = int(self.settings.value("width", SIDEBAR_DEFAULT_WIDTH))
        except (TypeError, ValueError):
            value = SIDEBAR_DEFAULT_WIDTH
        return max(SIDEBAR_MIN_WIDTH, min(SIDEBAR_MAX_WIDTH, value))

    def section_sizes(self) -> dict[str, int]:
        return self._json("section_sizes", {})

    def dragged_heights(self) -> dict[str, int]:
        """Heights the user gave content-sized sections; without one they follow their content."""
        return self._json("dragged_heights", {})

    def remember_section_sizes(self) -> None:
        if self.sidebar is None:
            return
        sizes = dict(self.section_sizes())
        for section in self.sidebar.sections.values():
            if not section.collapsed:
                sizes[section.slot] = section.height()
        self._store("section_sizes", sizes)
        dragged = self.sidebar.dragged_sections()
        if dragged:
            self._store("dragged_heights", {**self.dragged_heights(), **dragged})

    def card_geometry(self, panel_id: str) -> list[int] | None:
        value = self._json("cards", {}).get(panel_id)
        return [int(v) for v in value] if isinstance(value, list) and len(value) == 4 else None

    def remember_card(self, card: FloatCard) -> None:
        cards = self._json("cards", {})
        height = card.height() if not card.collapsed else card._expanded_height
        cards[card.ptype.id] = [card.x(), card.y(), card.width(), height]
        self._store("cards", cards)

    def set_card_collapsed(self, panel_id: str, collapsed: bool) -> None:
        (self.collapsed_cards.add if collapsed else self.collapsed_cards.discard)(panel_id)
        self._store("collapsed_cards", sorted(self.collapsed_cards))

    # ---- Registration -----------------------------------------------------------------------

    def register(self, ptype: PanelType) -> Disposable:
        if ptype.id in self.types:
            raise ValueError(f"Panel '{ptype.id}' is already registered")
        self.types[ptype.id] = ptype
        disposables = self._register_actions(ptype)
        self.update()
        self._refresh_bar()

        def remove() -> None:
            for disposable in reversed(disposables):
                disposable.dispose()
            if self.types.get(ptype.id) is not ptype:
                return
            self._drop_instances(ptype.id)
            del self.types[ptype.id]
            self.update()
            self._refresh_bar()

        return Disposable(remove)

    def _refresh_bar(self) -> None:
        """The panel tabs are built per panel type: rebuild them when the set changes."""
        if self.rail is not None:
            self.rail.rebuild()

    def _register_actions(self, ptype: PanelType) -> list[Disposable]:
        app = self.app
        a = app.actions.define
        items = [
            a(f"panels.popup.{ptype.id}", "panels.popup", f"{ptype.title}…", args=(ptype.id,), icon_name=ptype.icon,
              keywords=f"{ptype.keywords} panel pop up show open", category="Window", plugin=ptype.plugin),
            a(f"panels.toggle.{ptype.id}", "panels.toggle", f"Show {ptype.title}", args=(ptype.id,),
              icon_name=ptype.icon, keywords=f"{ptype.keywords} panel hide show",
              category="Window", checked=lambda p=ptype.id: self.mode(p) != "hidden" and not self.is_behind(p), plugin=ptype.plugin),
        ]
        for mode, label in (("docked", "Docked in Sidebar"), ("floating", "Floating over Canvas"),
                            ("hidden", "Hidden (Pop-up Only)")):
            items.append(a(f"panels.mode.{ptype.id}.{mode}", "panels.set_mode", label, args=(ptype.id, mode),
                           category="hidden", group=f"panels.mode.{ptype.id}",
                           checked=lambda p=ptype.id, m=mode: self.mode(p) == m, plugin=ptype.plugin))
        for key in ptype.popup_keys:
            items.append(app.keymap.bind(key, f"panels.popup.{ptype.id}", plugin=ptype.plugin))
        return items

    def _drop_instances(self, panel_id: str) -> None:
        ptype = self.types[panel_id]
        for hook in self._popup_hooks.pop(panel_id, []):
            hook.dispose()
        popup = self.popups.pop(panel_id, None)
        if popup is not None:
            if self.open_popup is popup:
                self.open_popup = None
            self._dispose_widget(ptype, popup.widget)
            popup.hide()
            popup.deleteLater()
        section = self.sections.pop(panel_id, None)
        card = self.cards.pop(panel_id, None)
        for host in (section, card):
            if host is not None:
                host.take_widget()
                host.hide()
                host.setParent(None)
                host.deleteLater()
        widget = self.mains.pop(panel_id, None)
        if widget is not None:
            self._dispose_widget(ptype, widget)
            widget.hide()
            widget.setParent(None)
            widget.deleteLater()

    @staticmethod
    def _dispose_widget(ptype: PanelType, widget: QWidget) -> None:
        if ptype.dispose is not None:
            try:
                ptype.dispose(widget)
            except Exception:  # noqa: BLE001
                logger.exception("Disposing panel %s failed", ptype.id)

    # ---- Modes ---------------------------------------------------------------------------------

    def ordered(self) -> list[PanelType]:
        return sorted(self.types.values(), key=lambda p: (p.order, p.id))

    def mode(self, panel_id: str) -> str:
        ptype = self.types.get(panel_id)
        default = ptype.default_mode if ptype is not None else "docked"
        mode = self._modes.get(panel_id, default)
        return mode if mode in MODES else default

    def set_mode(self, panel_id: str, mode: str) -> None:
        if panel_id not in self.types:
            raise KeyError(panel_id)
        if mode not in MODES:
            raise ValueError(f"mode must be one of {', '.join(MODES)}")
        self._modes[panel_id] = mode
        self._store("modes", self._modes)
        if mode != "hidden":
            self.hidden_all = False
        if mode == "docked":
            self._bring_to_front(panel_id)
        self.update()
        self.app.actions.refresh_states()

    # ---- Tabs: docked panels sharing a section -----------------------------------------------------

    def group(self, panel_id: str) -> str:
        """The tab group a panel is in ("": none)."""
        ptype = self.types.get(panel_id)
        return self._groups.get(panel_id, ptype.tab_group if ptype is not None else "")

    def on_edge(self, panel_id: str) -> bool:
        """Whether its tab stays on the window edge while it is closed."""
        return bool(self._json("on_edge", {}).get(panel_id, self.types[panel_id].on_edge))

    def set_on_edge(self, panel_id: str, keep: bool) -> None:
        self._store("on_edge", {**self._json("on_edge", {}), panel_id: bool(keep)})
        if self.rail is not None:
            self.rail.refresh()

    def tab_with(self, panel_id: str, target: str | None) -> None:
        """Dock ``panel_id`` as a tab in ``target``'s section, or (None) in a section of its own."""
        if target is None:
            self._groups[panel_id] = ""
        elif target == panel_id:
            raise ValueError("A panel can't share a section with itself")
        else:
            group = self.group(target)
            if not group:
                taken = {self.group(t) for t in self.types} | set(self._groups.values())
                group = next(name for n in range(len(taken) + 1) if (name := f"{target}:{n}") not in taken)
                self._groups[target] = group
            self._groups[panel_id] = group
            self._modes[target] = "docked"
        self._store("groups", self._groups)
        self.set_mode(panel_id, "docked")

    def fill_tabs_menu(self, menu: QMenu, panel_id: str) -> None:
        """Which section the panel is in: share another's as a tab, or have its own."""
        docked = self.mode(panel_id) == "docked"
        mine = [t.id for t in self.tab_members(panel_id)] if docked else [panel_id]
        sub = menu.addMenu("Share a Section With")
        for ptype in self.ordered():
            if self.mode(ptype.id) != "docked" or ptype.id in mine or self.is_behind(ptype.id):
                continue
            names = " + ".join(t.title for t in self.tab_members(ptype.id))
            sub.addAction(icon(ptype.icon or "window"), names,
                          lambda t=ptype.id: self.app.run_command("panels.tab_with", panel_id, t))
        sub.setEnabled(not sub.isEmpty())
        if len(mine) > 1:
            menu.addAction("Give It a Section of Its Own",
                           lambda: self.app.run_command("panels.tab_with", panel_id, None))

    def tab_members(self, panel_id: str) -> list[PanelType]:
        """The docked panels sharing ``panel_id``'s sidebar section, itself included."""
        ptype = self.types.get(panel_id)
        if ptype is None:
            return []
        group = self.group(panel_id)
        if not group:
            return [ptype]
        return [t for t in self.ordered() if self.group(t.id) == group and self.mode(t.id) == "docked"]

    def slot(self, panel_id: str) -> str:
        return f"tabs:{self.group(panel_id)}" if len(self.tab_members(panel_id)) > 1 else panel_id

    def front(self, panel_id: str) -> str:
        """The panel in front in ``panel_id``'s section (itself when it shares with none)."""
        members = [t.id for t in self.tab_members(panel_id)]
        if not members:
            return panel_id
        chosen = self._fronts.get(self.group(panel_id), "")
        return chosen if chosen in members else members[0]

    def is_behind(self, panel_id: str) -> bool:
        """Docked, but another tab of its section is in front of it."""
        return self.mode(panel_id) == "docked" and self.front(panel_id) != panel_id

    def _bring_to_front(self, panel_id: str) -> None:
        members = self.tab_members(panel_id)
        if len(members) < 2:
            return
        self._fronts[self.group(panel_id)] = panel_id
        self._store("fronts", self._fronts)
        for ptype in members:  # asked for: not just its title
            self.collapsed.discard(ptype.id)
            if ptype.id in self.sections:
                self.sections[ptype.id].set_collapsed(False)
        self._store("collapsed", sorted(self.collapsed))

    def activate(self, panel_id: str) -> None:
        """Bring a docked panel in front of the other tabs of its section."""
        self._bring_to_front(panel_id)
        self.update()
        self.app.actions.refresh_states()

    def raise_tab(self, panel_id: str) -> bool:
        """Bring a panel forward if it is on screen but behind another tab. True if it was."""
        if self.hidden_all or not self.window_allows or not self.is_behind(panel_id):
            return False
        self.activate(panel_id)
        return True

    def tab_clicked(self, panel_id: str) -> None:
        """A tab in a section's title row: to the front; the one in front folds, like a plain title."""
        section = self.sections.get(panel_id)
        if self.is_behind(panel_id) or section is None:
            self.activate(panel_id)
            return
        section.header.tabs[panel_id].setChecked(True)
        self.set_collapsed(panel_id, not section.collapsed)

    def set_collapsed(self, panel_id: str, collapsed: bool) -> None:
        section = self.sections.get(panel_id)
        shared = [t.id for t in self.tab_members(panel_id)] or [panel_id]
        for member in shared:
            if member in self.sections:
                self.sections[member].set_collapsed(collapsed)
        if self.sidebar is not None:
            self.sidebar.fit_collapsed()
            self.sidebar.reflow(opened=None if collapsed else section)
        (self.collapsed.update if collapsed else self.collapsed.difference_update)(shared)
        self._store("collapsed", sorted(self.collapsed))

    def toggle_all(self) -> bool:
        """Hide/show the sidebar and floating cards (Tab). Returns True if they are now shown."""
        self.hidden_all = not self.hidden_all
        self.update()
        return not self.hidden_all

    def set_side(self, side: str) -> None:
        if side not in ("left", "right"):
            raise ValueError("side must be 'left' or 'right'")
        self.settings.setValue("side", side)
        self.update()

    def set_width(self, width: int) -> int:
        width = max(SIDEBAR_MIN_WIDTH, min(SIDEBAR_MAX_WIDTH, int(width)))
        self.settings.setValue("width", width)
        self._apply_width()
        return width

    def sidebar_width(self) -> int:
        return self.sidebar.width() if self.sidebar is not None and self.sidebar.isVisible() else 0

    def is_open(self, panel_id: str) -> bool:
        """Whether the panel is meant to be on screen (its tab is lit)."""
        return self.mode(panel_id) != "hidden" and not self.is_behind(panel_id) and not self.hidden_all and self.window_allows

    def is_shown(self, panel_id: str) -> bool:
        """Whether the panel is visible in the main window (docked or floating)."""
        widget = self.mains.get(panel_id)
        return widget is not None and widget.isVisible()

    # ---- The main window ---------------------------------------------------------------------------

    def app_windows(self) -> list[QWidget]:
        wm = self.app.wm
        return list(wm.windows.values()) + list(wm.floating_windows.values())

    def attach_window(self, window: Any) -> None:
        """Called when the primary output window is created."""
        self.window = window
        self.sidebar = Sidebar(self)
        # In the window before any panel goes in: the panels are then styled once, where they
        # live, instead of again for the whole sidebar when it joins the (style-sheeted) window.
        self.sidebar.hide()
        window.body.insertWidget(0 if self.side == "left" else window.body.count(), self.sidebar)
        self.rail = PanelRail(self)
        self.rail.setParent(window.middle)
        self.rail_edge = EdgeBar(window.middle, self.rail, self.side, self.update)
        window.body.splitterMoved.connect(lambda *_a: self._on_body_splitter_moved())
        area_filter = self._area_filter()
        window.area.installEventFilter(area_filter)
        window.body.installEventFilter(area_filter)
        self.update()

    def _area_filter(self) -> QObject:
        manager = self

        class AreaFilter(QObject):
            def eventFilter(self, obj: QObject, event: QEvent) -> bool:  # noqa: N802
                if event.type() == QEvent.Resize:
                    if manager.window is not None and obj is manager.window.body:
                        if not manager._width_applied:
                            manager._apply_width()
                    else:
                        for card in manager.cards.values():
                            card.clamp()
                return False

        self._area_filter_obj = AreaFilter()
        return self._area_filter_obj

    def detach_window(self) -> None:
        for panel_id in list(self.types):
            self._drop_instances(panel_id)
        if self.sidebar is not None:
            self.sidebar.hide()
            self.sidebar.setParent(None)
            self.sidebar.deleteLater()
        if self.rail is not None:
            self.rail.hide()
            self.rail.setParent(None)
            self.rail.deleteLater()
        self.sidebar = None
        self.rail = None
        self.rail_edge = None
        self.window = None
        self._width_applied = False

    def set_window_allows(self, allowed: bool) -> None:
        if allowed != self.window_allows:
            self.window_allows = allowed
            self.update()

    def set_focus_mode(self, on: bool) -> None:
        """Focus mode puts every panel away; leaving it brings back what was on screen, whatever
        Tab or a panel's key did meanwhile."""
        if on:
            self._hidden_before, self.hidden_all = self.hidden_all, True
        elif self._hidden_before is not None:
            self.hidden_all, self._hidden_before = self._hidden_before, None
        if self.rail_edge is not None:
            self.rail_edge.set_floating(on)
        self.update()

    def _main_widget(self, ptype: PanelType) -> QWidget:
        widget = self.mains.get(ptype.id)
        if widget is None:
            widget = ptype.factory(None)
            self.mains[ptype.id] = widget
        return widget

    def update(self) -> None:
        """Put every panel where its mode says (called after any change)."""
        if self.window is None or self._updating:
            return
        self._updating = True
        try:
            self._update()
        finally:
            self._updating = False

    def _update(self) -> None:
        window = self.window
        show = self.window_allows and not self.hidden_all
        docked: list[PanelSection] = []
        for ptype in self.ordered():
            mode = self.mode(ptype.id)
            # A hidden panel is built the first time it's shown (most start hidden: Find, Pages, Help).
            widget = self._main_widget(ptype) if mode in ("docked", "floating") else self.mains.get(ptype.id)
            section = self.sections.get(ptype.id)
            card = self.cards.get(ptype.id)
            if mode == "docked":
                if card is not None and card.widget is widget:
                    card.take_widget()
                if section is None:
                    section = self.sections[ptype.id] = PanelSection(self, ptype)
                    if self.sidebar is not None:  # in place (hidden) before its panel goes in: styled once
                        section.hide()
                        self.sidebar.splitter.addWidget(section)
                section.set_widget(widget)
                if self.front(ptype.id) == ptype.id:
                    section.header.set_tabs(self, self.tab_members(ptype.id), ptype.id)
                    docked.append(section)
                else:
                    section.hide()
            elif mode == "floating":
                if section is not None and section.widget is widget:
                    section.take_widget()
                if card is None:
                    card = self.cards[ptype.id] = FloatCard(self, ptype, window.area)
                card.set_widget(widget)
            elif widget is not None:
                for host in (section, card):
                    if host is not None and host.widget is widget:
                        host.take_widget()
                widget.hide()
                widget.setParent(None)
            if section is not None and mode != "docked":
                section.hide()  # a docked section is shown by sidebar.set_sections once it has a parent: showing it earlier flashes a stray window
            if card is not None:
                card.setVisible(mode == "floating" and show)
                if card.isVisible():
                    card.raise_()
                    card.clamp()
        # A shared section stays in the place of its first panel, whichever is in front.
        docked.sort(key=lambda s: self.tab_members(s.ptype.id)[0].order)
        sidebar = self.sidebar
        if sidebar is not None:
            for section in list(sidebar.sections.values()):
                if section not in docked:
                    section.hide()
            sidebar.set_sections(docked)
            body = window.body
            area_index = body.indexOf(window.area)
            current = body.indexOf(sidebar)
            left = self.side == "left"
            if current < 0 or (left and current > area_index) or (not left and current < area_index):
                body.insertWidget(0 if left else body.count(), sidebar)
            body.setCollapsible(body.indexOf(sidebar), False)
            body.setCollapsible(body.indexOf(window.area), False)
            sidebar.setVisible(bool(docked) and show)
            self._apply_width()
        rail = self.rail
        if rail is not None:  # the tabs sit on the window's outer edge, beyond the sidebar
            if not self.rail_edge.floating:
                row = window.middle.layout()
                if row.indexOf(rail) >= 0:
                    row.removeWidget(rail)
                row.insertWidget(0 if self.side == "left" else row.count(), rail)
            rail.set_side(self.side)
            self.rail_edge.set_side(self.side)
            self.rail_edge.set_wanted(self.window_allows)
            rail.refresh()

    def _apply_width(self) -> None:
        if self.window is None or self.sidebar is None or not self.sidebar.isVisible():
            return
        body = self.window.body
        body.setStretchFactor(body.indexOf(self.window.area), 1)
        body.setStretchFactor(body.indexOf(self.sidebar), 0)
        total = sum(body.sizes()) or body.width()
        width = self.width
        if total < width + 200:  # the window isn't laid out yet; its first resize applies it
            return
        self._width_applied = True
        index = body.indexOf(self.sidebar)
        sizes = [width, max(1, total - width)] if index == 0 else [max(1, total - width), width]
        body.setSizes(sizes)

    def _on_body_splitter_moved(self) -> None:
        if self.sidebar is not None and self.sidebar.isVisible():
            self.settings.setValue("width", self.sidebar.width())

    def raise_cards(self) -> None:
        for card in self.cards.values():
            if card.isVisible():
                card.raise_()

    # ---- Pop-ups ----------------------------------------------------------------------------------

    def popup(self, panel_id: str, at: QPoint | None = None) -> PanelPopup:
        ptype = self.types[panel_id]
        if self.open_popup is not None and self.open_popup.ptype.id != panel_id:
            self.open_popup.close()
        popup = self.popups.get(panel_id)
        if popup is None:
            popup = self.popups[panel_id] = PanelPopup(self, ptype, self.window)
            popup.setStyleSheet(self.app.stylesheet)
            # Unsubscribed in _drop_instances: the pop-up is deleted with its panel type.
            self._popup_hooks[panel_id] = [
                self.app.events.on(event, lambda _e, p=popup: p.isVisible() and p.close())
                for event in ptype.popup_closes_on
            ]
        position = at if at is not None else self._popup_position(ptype, popup)
        popup.move(self._fit_on_screen(position, popup.size()))
        self.open_popup = popup
        popup.show()
        popup.raise_()
        popup.activateWindow()
        return popup

    def _popup_position(self, ptype: PanelType, popup: QWidget) -> QPoint:
        cursor = QCursor.pos()
        if ptype.popup_anchor == "selection":
            view = self.app.active_view()
            items = self.app.canvas.outline_items() if view is not None else []
            if view is not None and items:
                bounds = self.app.canvas.scene_bounds(items)
                polygon = view.mapFromScene(bounds)
                rect = polygon.boundingRect()
                right = view.viewport().mapToGlobal(QPoint(rect.right() + 16, rect.top()))
                left = view.viewport().mapToGlobal(QPoint(rect.left() - 16 - popup.width(), rect.top()))
                screen = QGuiApplication.screenAt(right) or QGuiApplication.primaryScreen()
                if screen is not None and right.x() + popup.width() > screen.availableGeometry().right():
                    return left
                return right
        return QPoint(cursor.x() + 12, cursor.y() + 12)

    @staticmethod
    def _fit_on_screen(position: QPoint, size: QSize) -> QPoint:
        screen = QGuiApplication.screenAt(position) or QGuiApplication.primaryScreen()
        if screen is None:
            return position
        area = screen.availableGeometry()
        x = max(area.left(), min(position.x(), area.right() - size.width()))
        y = max(area.top(), min(position.y(), area.bottom() - size.height()))
        return QPoint(x, y)

    def popup_closed(self, popup: PanelPopup) -> None:
        if self.open_popup is popup:
            self.open_popup = None

    def pin_popup(self, panel_id: str) -> None:
        """Turn a pop-up into a floating card where it is."""
        popup = self.popups.get(panel_id)
        geometry = None
        if popup is not None and self.window is not None:
            top_left = self.window.area.mapFromGlobal(popup.pos())
            geometry = [top_left.x(), top_left.y(), popup.width(), popup.height()]
            popup.close()
        if geometry is not None:
            cards = self._json("cards", {})
            cards[panel_id] = geometry
            self._store("cards", cards)
            card = self.cards.get(panel_id)
            if card is not None:
                card.setGeometry(QRect(*geometry))
        self.set_mode(panel_id, "floating")

    # ---- Menus ---------------------------------------------------------------------------------------

    def fill_menu(self, menu: QMenu) -> None:
        """Window ▸ Panels: each panel's mode, pop-up, and the sidebar side."""
        actions = self.app.actions
        for ptype in self.ordered():
            sub = menu.addMenu(icon(ptype.icon) if ptype.icon else icon("window"), ptype.title)
            sub.addAction(actions.get(f"panels.popup.{ptype.id}"))
            sub.addSeparator()
            for mode in MODES:
                sub.addAction(actions.get(f"panels.mode.{ptype.id}.{mode}"))
        menu.addSeparator()
        menu.addAction(actions.get("panels.toggle_all"))
        right = menu.addAction(toggle_icon("dock_right"), "Sidebar on the Right", lambda: self.app.run_command(
            "panels.set_side", "left" if self.side == "right" else "right"))
        right.setCheckable(True)
        right.setChecked(self.side == "right")

    def shutdown(self) -> None:
        QApplication.instance().removeEventFilter(self._filter)
        for popup in list(self.popups.values()):
            popup.hide()
