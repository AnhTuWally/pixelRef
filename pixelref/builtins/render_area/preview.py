"""Seeing a render before exporting it, and getting to the export quickly.

* :class:`RenderPreview`: a window showing the render itself (exactly what Export writes) at 100%,
  one image pixel per screen pixel, or fitted to the window. Drag to pan; it re-renders on its own
  while the board changes.
* :class:`AreaButtons`: *Preview*, *100%* and *Export* buttons above each render area's top-right
  corner, at a fixed screen size, so the export is one click away at any zoom.
"""

from __future__ import annotations

from typing import Any, Callable

from PySide6.QtCore import QPoint, QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (QButtonGroup, QDialog, QHBoxLayout, QLabel, QPushButton, QScrollArea, QVBoxLayout,
                               QWidget)

from pixelref.plugin_api import CommandError
from pixelref.plugin_api.ui import HANDLED, InputHandler, PointerEvent, theme

REFRESH_MS = 400  # how often an open preview checks whether the board changed
CHECKER = 8  # px: the checkerboard behind transparent renders


def checkered(image: QImage) -> QPixmap:
    """``image`` over a grey checkerboard, so transparent parts show as such."""
    out = QPixmap(image.size())
    painter = QPainter(out)
    light, dark = QColor(200, 200, 200), QColor(150, 150, 150)
    for y in range(0, image.height(), CHECKER):
        for x in range(0, image.width(), CHECKER):
            painter.fillRect(x, y, CHECKER, CHECKER, light if (x // CHECKER + y // CHECKER) % 2 == 0 else dark)
    painter.drawImage(0, 0, image)
    painter.end()
    return out


class PanArea(QScrollArea):
    """A scroll area you can also drag around with the mouse."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._last: QPoint | None = None
        self.setAlignment(Qt.AlignCenter)
        self.setWidgetResizable(False)
        self.viewport().setCursor(Qt.OpenHandCursor)

    def mousePressEvent(self, event: Any) -> None:  # noqa: N802
        if event.button() == Qt.LeftButton:
            self._last = event.position().toPoint()
            self.viewport().setCursor(Qt.ClosedHandCursor)
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: Any) -> None:  # noqa: N802
        if self._last is not None:
            pos = event.position().toPoint()
            delta = pos - self._last
            self._last = pos
            self.horizontalScrollBar().setValue(self.horizontalScrollBar().value() - delta.x())
            self.verticalScrollBar().setValue(self.verticalScrollBar().value() - delta.y())
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: Any) -> None:  # noqa: N802
        if self._last is not None:
            self._last = None
            self.viewport().setCursor(Qt.OpenHandCursor)
            return
        super().mouseReleaseEvent(event)


class RenderPreview(QDialog):
    """The render of one area, at 100% or fitted. Re-renders while the board changes."""

    def __init__(self, ui: Any, name: str, render: Callable[[str], QImage], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.ui = ui
        self.name = name
        self._render = render
        self.image: QImage | None = None
        self.fit = False
        self._seen_revision: int | None = None
        self.setWindowFlag(Qt.Window, True)
        self.setAttribute(Qt.WA_DeleteOnClose, False)
        self.resize(960, 640)

        bar = QHBoxLayout()
        self.info = QLabel(self)
        bar.addWidget(self.info, 1)
        self.actual = QPushButton("100%", self)
        self.actual.setToolTip("Actual size: one pixel of the render per screen pixel")
        self.fitted = QPushButton("Fit", self)
        self.fitted.setToolTip("Fit the whole render in the window")
        group = QButtonGroup(self)
        for button in (self.actual, self.fitted):
            button.setCheckable(True)
            group.addButton(button)
            bar.addWidget(button)
        self.actual.setChecked(True)
        self.actual.clicked.connect(lambda: self.set_fit(False))
        self.fitted.clicked.connect(lambda: self.set_fit(True))
        refresh = QPushButton("Refresh", self)
        refresh.clicked.connect(lambda: self.refresh(force=True))
        bar.addWidget(refresh)
        self.export = QPushButton("Export Render…", self)
        self.export.setDefault(True)
        self.export.clicked.connect(self._export)
        bar.addWidget(self.export)

        self.area = PanArea(self)
        self.label = QLabel()
        self.label.setAlignment(Qt.AlignCenter)
        self.area.setWidget(self.label)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.addLayout(bar)
        layout.addWidget(self.area, 1)

        self.timer = QTimer(self)
        self.timer.setInterval(REFRESH_MS)
        self.timer.timeout.connect(self.refresh)
        self.timer.start()

    # ---- Rendering -------------------------------------------------------------------------

    def refresh(self, force: bool = False) -> None:
        """Render again when the board changed since the last render (or always, ``force``)."""
        session = self.ui.session
        if not session.scene.has(self.name):
            self.timer.stop()
            self.close()
            return
        revision = session.scene.revision
        if not force and revision == self._seen_revision:
            return
        if not force and (not self.isVisible() or self.ui.canvas.interacting):
            return  # not while a drag is in progress: once it ends
        self._seen_revision = revision
        try:
            self.image = self._render(self.name)
        except CommandError as exc:
            self.info.setText(str(exc))
            return
        title = str(session.scene.get_node(self.name).attrs.get("title", "")) or self.name
        self.setWindowTitle(f"Render Preview · {title}")
        self.show_image()

    def set_fit(self, fit: bool) -> None:
        self.fit = fit
        self.actual.setChecked(not fit)
        self.fitted.setChecked(fit)
        self.show_image()

    def show_image(self) -> None:
        if self.image is None:
            return
        pixmap = checkered(self.image)
        ratio = self.devicePixelRatioF() or 1.0
        if self.fit:
            room = self.area.viewport().size() * ratio
            pixmap = pixmap.scaled(max(1, room.width() - 2), max(1, room.height() - 2), Qt.KeepAspectRatio,
                                   Qt.SmoothTransformation)
            shown = pixmap.width() / max(1, self.image.width())
        else:
            shown = 1.0
        # One pixmap pixel per physical screen pixel (on a HiDPI screen too).
        pixmap.setDevicePixelRatio(ratio)
        self.label.setPixmap(pixmap)
        self.label.resize(pixmap.deviceIndependentSize().toSize())
        self.info.setText(f"{self.image.width()} × {self.image.height()} px   ·   showing at {shown * 100:.0f}%")

    def resizeEvent(self, event: Any) -> None:  # noqa: N802
        super().resizeEvent(event)
        if self.fit:
            self.show_image()

    def _export(self) -> None:
        self.ui.session.selection.set([self.name])
        self.ui.app.run_command("render_area.export_dialog")


# ---- Buttons on the board ------------------------------------------------------------------------

BUTTON_H = 22.0
BUTTON_GAP = 4.0
BUTTONS = (("preview", "Preview", "See the render at 100% before exporting"),
           ("actual", "100%", "Zoom the view so the area shows at its export size"),
           ("export", "Export", "Export this render area as an image"))


def _button_font() -> QFont:
    font = QFont()
    font.setPixelSize(11)
    font.setBold(True)
    return font


class AreaButtons(InputHandler):
    """Preview / 100% / Export buttons above each render area's top-right corner (screen-sized)."""

    def __init__(self, ui: Any, items: Callable[[], list[Any]], actions: dict[str, Callable[[str], None]]) -> None:
        self.ui = ui
        self.items = items
        self.actions = actions
        self.hovered: tuple[str, str] | None = None
        self.pressed = False

    def buttons(self, view: Any) -> list[tuple[QRectF, str, str]]:
        """(rect in the viewport, area name, button key) for every visible area wide enough on screen."""
        metrics = QFontMetricsF(_button_font())
        widths = [metrics.horizontalAdvance(text) + 16.0 for _key, text, _tip in BUTTONS]
        total = sum(widths) + BUTTON_GAP * (len(widths) - 1)
        out = []
        for item in self.items():
            if not item.isVisible() or not view.display.shows(item.node_name):
                continue
            try:
                rect = item.content_rect()
                left = view.to_viewport(item.mapToScene(rect.topLeft()))
                right = view.to_viewport(item.mapToScene(rect.topRight()))
            except RuntimeError:
                continue
            if right.x() - left.x() < total + 8.0:
                continue  # too small on screen: the buttons would cover the title tab
            x = right.x() - total
            y = right.y() - BUTTON_H - 4.0
            for (key, _text, _tip), width in zip(BUTTONS, widths):
                out.append((QRectF(x, y, width, BUTTON_H), item.node_name, key))
                x += width + BUTTON_GAP
        return out

    def button_at(self, view: Any, pos: QPointF) -> tuple[str, str] | None:
        for rect, name, key in reversed(self.buttons(view)):
            if rect.contains(pos):
                return name, key
        return None

    def paint(self, view: Any, painter: QPainter) -> None:
        if not view.display.show_overlays:
            return
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setFont(_button_font())
        texts = {key: text for key, text, _tip in BUTTONS}
        for rect, name, key in self.buttons(view):
            hot = self.hovered == (name, key)
            fill = QColor(theme.ACCENT) if hot else QColor(30, 34, 42, 225)
            painter.setPen(QPen(QColor(255, 255, 255, 60), 1.0))
            painter.setBrush(fill)
            painter.drawRoundedRect(rect, 4.0, 4.0)
            painter.setPen(QColor(255, 255, 255))
            painter.drawText(rect, Qt.AlignCenter, texts[key])

    def hover(self, e: PointerEvent) -> None:
        hit = self.button_at(e.view, e.pos)
        if hit != self.hovered:
            self.hovered = hit
            e.view.viewport().update()
            tips = {key: tip for key, _text, tip in BUTTONS}
            if hit is not None:
                self.ui.status(tips[hit[1]])
        if hit is not None:
            e.set_cursor(Qt.PointingHandCursor)

    def leave(self, view: Any) -> None:
        if self.hovered is not None:
            self.hovered = None
            view.viewport().update()

    def pointer(self, e: PointerEvent) -> str | None:
        if e.kind in ("move", "release") and self.pressed:
            if e.kind == "release":
                self.pressed = False
            return HANDLED  # the click that pressed a button ends here too
        if e.kind not in ("press", "double") or e.button != Qt.LeftButton:
            return None
        hit = self.button_at(e.view, e.pos)
        if hit is None:
            return None
        self.pressed = True
        name, key = hit
        if e.kind == "press":
            # After the click is over: the action may open a window or a dialog.
            QTimer.singleShot(0, lambda: self.actions[key](name))
        return HANDLED
