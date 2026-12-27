"""The pop-up: a slider, the colour pairs, and the two colours for one's own."""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPen
from PySide6.QtWidgets import (
    QAbstractButton, QButtonGroup, QGridLayout, QHBoxLayout, QLabel, QPushButton, QSlider, QVBoxLayout, QWidget,
)

from pixelref.plugin_api.ui import color_dialog, glass


class Swatch(QAbstractButton):
    """A little pane in two colours: the light on its edge and the highlight in it."""

    def __init__(self, text: str, edge: Any, highlight: Any, parent: QWidget) -> None:
        super().__init__(parent)
        self.setText(text)
        self.edge, self.highlight = QColor(edge), QColor(highlight)
        self.setCheckable(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setAttribute(Qt.WA_Hover, True)

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(84, 34)

    def paintEvent(self, _event: Any) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        rect = QRectF(self.rect()).adjusted(1.5, 1.5, -1.5, -1.5)
        lit = self.isChecked() or self.underMouse() or self.hasFocus()
        fill = QLinearGradient(rect.topLeft(), rect.bottomRight())
        fill.setColorAt(0.0, glass.alpha(self.highlight, 150 if self.isChecked() else 70))
        fill.setColorAt(1.0, glass.alpha(self.highlight, 90 if self.isChecked() else 30))
        painter.setBrush(fill)
        painter.setPen(QPen(glass.alpha(self.edge, 240 if lit else 110), 1.6 if self.isChecked() else 1.0))
        painter.drawRoundedRect(rect, 6, 6)
        painter.setPen(Qt.NoPen)
        for n, color in enumerate((self.edge, self.highlight)):
            painter.setBrush(color)
            painter.drawEllipse(QPointF(rect.left() + 11 + n * 8, rect.center().y()), 5, 5)
        painter.setPen(QColor("white"))
        painter.drawText(rect.adjusted(27, 0, -3, 0), Qt.AlignVCenter | Qt.AlignLeft, self.text())


class ColourButton(QPushButton):
    """Opens the colour picker; what is picked shows at once, and Cancel takes it back."""

    def __init__(self, text: str, which: str, panel: "GlassPanel") -> None:
        super().__init__(text, panel)
        self.which = which
        self.panel = panel
        self.clicked.connect(self.pick)

    def pick(self) -> None:
        before = QColor(getattr(glass.look, self.which))
        dialog = color_dialog.create(self.panel, before, self.text())
        dialog.currentColorChanged.connect(lambda color: glass.look.set(**{self.which: color}))
        chosen = dialog.currentColor() if dialog.exec() else before
        glass.look.set(**{self.which: chosen})
        self.panel.save_colours()

    def paintEvent(self, event: Any) -> None:  # noqa: N802
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(QPen(QColor(255, 255, 255, 120), 1.0))
        painter.setBrush(getattr(glass.look, self.which))
        painter.drawEllipse(QPointF(self.width() - 15, self.height() / 2), 6, 6)


class GlassPanel(QWidget):
    def __init__(self, app: Any, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.app = app
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 12)
        layout.setSpacing(8)

        head = QHBoxLayout()
        head.addWidget(QLabel("Strength", self))
        head.addStretch(1)
        self.value = QLabel("", self)
        head.addWidget(self.value)
        layout.addLayout(head)
        self.slider = QSlider(Qt.Horizontal, self)
        self.slider.setRange(0, 100)
        self.slider.setPageStep(10)
        self.slider.setAccessibleName("Glass strength")
        self.slider.setToolTip("How much of the board shows through menus and panels")
        self.slider.valueChanged.connect(self._slid)
        layout.addWidget(self.slider)
        ends = QHBoxLayout()
        for text, align in (("Solid", Qt.AlignLeft), ("Clear", Qt.AlignRight)):
            label = QLabel(text, self)
            label.setObjectName("mutedLabel")
            ends.addWidget(label, 1, align)
        layout.addLayout(ends)

        grid = QGridLayout()
        grid.setSpacing(6)
        self.group = QButtonGroup(self)
        self.group.setExclusive(False)  # none is lit for one's own colours
        self.swatches: dict[str, Swatch] = {}
        for n, (name, pair) in enumerate(glass.PRESETS.items()):
            swatch = self.swatches[name] = Swatch(name, *pair, self)
            swatch.clicked.connect(lambda _c=False, name=name: self._preset(name))
            self.group.addButton(swatch)
            grid.addWidget(swatch, n // 3, n % 3)
        layout.addLayout(grid)

        row = QHBoxLayout()
        row.setSpacing(6)
        self.edge = ColourButton("Edges", "edge", self)
        self.edge.setToolTip("The light on the edges of the glass")
        self.highlight = ColourButton("Highlight", "highlight", self)
        self.highlight.setToolTip("What the pointer is on")
        self.reset = QPushButton("Reset", self)
        self.reset.setToolTip("The glass as it came")
        self.reset.clicked.connect(lambda: self.app.run_command("glass_look.reset"))
        for button in (self.edge, self.highlight, self.reset):
            row.addWidget(button, 1)
        layout.addLayout(row)
        layout.addStretch(1)

        self._save = QTimer(self)  # the slider is saved where it comes to rest
        self._save.setSingleShot(True)
        self._save.setInterval(300)
        self._save.timeout.connect(self._save_strength)
        glass.look.changed.connect(self.refresh)
        self.refresh()

    def refresh(self) -> None:
        look = glass.look
        self.slider.blockSignals(True)
        self.slider.setValue(look.strength)
        self.slider.blockSignals(False)
        self.value.setText(f"{look.strength}%")
        colours = (look.edge.name(), look.highlight.name())
        for name, swatch in self.swatches.items():
            swatch.setChecked(glass.PRESETS[name] == colours)
        self.edge.update()
        self.highlight.update()

    def _slid(self, value: int) -> None:
        glass.look.set(strength=value)
        self._save.start()

    def _save_strength(self) -> None:
        self.app.run_command("glass_look.strength", glass.look.strength)

    def _preset(self, name: str) -> None:
        self.app.run_command("glass_look.preset", name)
        self.refresh()  # (clicking the one that is lit would switch it off)

    def save_colours(self) -> None:
        self.app.run_command("glass_look.colours", glass.look.edge.name(), glass.look.highlight.name())

    def hideEvent(self, event: Any) -> None:  # noqa: N802
        super().hideEvent(event)
        if self._save.isActive():
            self._save.stop()
            self._save_strength()
