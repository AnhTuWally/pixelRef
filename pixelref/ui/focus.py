"""Bars that stay out of the way.

``WhileNear`` keeps something on screen while the mouse is on it (a tile header's buttons).
``EdgeBar`` is a bar of the window layout that Focus mode takes out of it: the bar is then hidden, and
floats over the board while the mouse is at its edge. Floating, it never resizes the canvas.
"""

from __future__ import annotations

from typing import Any, Callable

from PySide6.QtCore import QEvent, QObject, Qt, QTimer
from PySide6.QtWidgets import QApplication, QWidget

POLL_MS = 150
MISSES = 2  # checks in a row without the mouse before it goes: crossing a gap doesn't lose it


class WhileNear(QObject):
    """Calls ``gone`` once the mouse has left ``widgets``. It stays while a menu is open, a button is
    held, or something in one of them has the keyboard (a name being typed)."""

    def __init__(self, parent: QObject, widgets: list[QWidget], gone: Callable[[], None]) -> None:
        super().__init__(parent)
        self.widgets = widgets
        self.gone = gone
        self._misses = 0
        self._timer = QTimer(self)
        self._timer.setInterval(POLL_MS)
        self._timer.timeout.connect(self.check)

    def start(self) -> None:
        self._misses = 0
        self._timer.start()

    def stop(self) -> None:
        self._timer.stop()

    def near(self) -> bool:
        if any(widget.underMouse() for widget in self.widgets):
            return True
        if QApplication.activePopupWidget() is not None or QApplication.mouseButtons() != Qt.NoButton:
            return True
        focused = QApplication.focusWidget()
        return focused is not None and any(widget.isAncestorOf(focused) for widget in self.widgets)

    def check(self) -> None:
        self._misses = 0 if self.near() else self._misses + 1
        if self._misses >= MISSES:
            self.stop()
            self.gone()


class EdgeBar(QObject):
    """``bar``, a child of ``host`` along its ``side``; ``put_back`` returns it to the host's layout."""

    STRIP = 4  # pixels along the edge that bring the bar up

    def __init__(self, host: QWidget, bar: QWidget, side: str, put_back: Callable[[], Any]) -> None:
        super().__init__(host)
        self.host = host
        self.bar = bar
        self.side = side
        self.put_back = put_back
        self.wanted = True  # whether the bar shows at all (a view can hide its header, Present its panels)
        self.floating = False
        self.strip = QWidget(host)
        self.strip.setObjectName("edgeStrip")
        self.strip.hide()
        self.strip.installEventFilter(self)
        host.installEventFilter(self)
        self._near = WhileNear(self, [bar, self.strip], self._gone)

    def set_wanted(self, wanted: bool) -> None:
        self.wanted = wanted
        self._apply()

    def set_floating(self, floating: bool) -> None:
        if floating == self.floating:
            return
        self.floating = floating
        if floating:
            layout = self.host.layout()
            if layout is not None:
                layout.removeWidget(self.bar)
            self.bar.hide()
        else:
            self._near.stop()
            self.put_back()
        self._apply()

    def set_side(self, side: str) -> None:
        self.side = side
        self._place()

    def _apply(self) -> None:
        if not self.floating:
            self.strip.hide()
            self.bar.setVisible(self.wanted)
            return
        if not self.wanted:
            self._gone()
        self._place()  # before it shows: anywhere else it could come up under the mouse
        self.strip.setVisible(self.wanted)

    def _place(self) -> None:
        if not self.floating:
            return
        width, height = self.host.width(), self.host.height()
        for widget, thick in ((self.strip, self.STRIP),
                              (self.bar, self.bar.height() if self.side in ("top", "bottom") else self.bar.width())):
            if self.side in ("top", "bottom"):
                widget.setGeometry(0, 0 if self.side == "top" else height - thick, width, thick)
            else:
                widget.setGeometry(0 if self.side == "left" else width - thick, 0, thick, height)
        self.strip.raise_()
        if not self.bar.isHidden():
            self.bar.raise_()

    def reveal(self) -> None:
        if self.floating and self.wanted:
            self.bar.show()
            self._place()
            self._near.start()

    def _gone(self) -> None:
        if self.floating:
            self._near.stop()
            self.bar.hide()

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:  # noqa: N802
        kind = event.type()
        if kind == QEvent.Enter:
            if obj is self.strip:
                self.reveal()
        elif kind == QEvent.Resize and obj is self.host:
            self._place()
        return False
