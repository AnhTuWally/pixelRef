"""The Agent panel's assistant: the brown poodle from pixelRef's logo (the one with the magnifying
glass, looking closely at references).

* :class:`MascotAvatar`: a round portrait with the logo's yellow ring and a status badge (mint while
  the agent runs). It bobs while the agent writes, as if talking (``poke``).
* :class:`WelcomeCard`: what the empty terminal shows before the first session: a bigger portrait,
  a hello, and a Start pill.

The portrait is cut from the logo's own artwork (``resources/logo_512.png``), not redrawn.
"""

from __future__ import annotations

import math
from typing import Any, Callable

from PySide6.QtCore import QEasingCurve, QPointF, QRect, QRectF, QSize, Qt, QVariantAnimation
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QLabel, QSizePolicy, QToolButton, QVBoxLayout, QWidget

from pixelref.ui.icons import RESOURCES, icon

LOGO_FILE = RESOURCES / "logo_512.png"
PORTRAIT = QRect(255, 148, 226, 226)  # the brown poodle and its magnifying glass, in logo_512.png
FACE = QRect(292, 192, 170, 170)  # closer in, for small sizes: the face and the magnifying glass
LOGO_YELLOW = "#fde480"
RUNNING_COLOR = "#4cc9a6"
IDLE_COLOR = "#5c6370"
SPARKLES = (("#c58cf0", 0.10, 0.18, 7), ("#f08e6b", 0.86, 0.12, 5), ("#7cc0ff", 0.92, 0.70, 6),
            ("#fde480", 0.06, 0.78, 5))  # (colour, x, y as a share of the card's art box, size)

_portraits: dict[tuple[int, float, tuple[int, int, int, int]], QPixmap] = {}


def portrait(size: int, ratio: float = 1.0, region: QRect = PORTRAIT) -> QPixmap:
    """The poodle's portrait (``region`` of the logo), ``size`` logical pixels square (cached)."""
    key = (size, ratio, region.getRect())
    if key not in _portraits:
        source = QPixmap(str(LOGO_FILE))
        if source.isNull():
            pixmap = QPixmap(round(size * ratio), round(size * ratio))
            pixmap.fill(QColor(LOGO_YELLOW))
        else:
            pixmap = source.copy(region).scaled(round(size * ratio), round(size * ratio),
                                                  Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
        pixmap.setDevicePixelRatio(ratio)
        _portraits[key] = pixmap
    return _portraits[key]


def paint_sparkle(painter: QPainter, centre: QPointF, size: float, colour: QColor) -> None:
    """The logo's four-pointed sparkle."""
    path = QPainterPath()
    path.moveTo(centre.x(), centre.y() - size)
    for dx, dy in ((1, 0), (0, 1), (-1, 0), (0, -1)):
        tip = QPointF(centre.x() + dx * size, centre.y() + dy * size) if dx else \
            QPointF(centre.x(), centre.y() + dy * size)
        path.quadTo(centre, tip)
    painter.setPen(Qt.NoPen)
    painter.setBrush(colour)
    painter.drawPath(path)


class MascotAvatar(QWidget):
    """A round portrait with a yellow ring and a status badge; bobs while the agent writes."""

    BOB_MS = 520
    BOB_PX = 3.0

    def __init__(self, size: int = 30, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.diameter = size
        self.running = False
        self._lift = 0.0
        self.setFixedSize(size + 4, size + 4)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self._bob = QVariantAnimation(self)
        self._bob.setDuration(self.BOB_MS)
        self._bob.setStartValue(0.0)
        self._bob.setEndValue(1.0)
        self._bob.setEasingCurve(QEasingCurve.Linear)
        self._bob.valueChanged.connect(self._on_bob)
        self.set_running(False)

    def set_running(self, running: bool) -> None:
        self.running = bool(running)
        self.setToolTip("Your pixelRef assistant is here and listening" if running else
                        "Your pixelRef assistant is resting: press Start to begin")
        if not running:
            self._bob.stop()
            self._lift = 0.0
        self.update()

    def poke(self) -> None:
        """The agent wrote something: a little hop (one at a time)."""
        if self.running and self._bob.state() != QVariantAnimation.Running and self.isVisible():
            self._bob.start()

    def _on_bob(self, value: Any) -> None:
        self._lift = math.sin(float(value) * math.pi) * self.BOB_PX
        self.update()

    def paintEvent(self, _event: Any) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        d = float(self.diameter)
        box = QRectF(2.0, 2.0 + 0.0, d, d).translated(0, -self._lift * 0.5)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(LOGO_YELLOW))
        painter.drawEllipse(box)
        inner = box.adjusted(2, 2, -2, -2)
        clip = QPainterPath()
        clip.addEllipse(inner)
        painter.save()
        painter.setClipPath(clip)
        art = portrait(round(inner.width()), self.devicePixelRatioF(), FACE)
        painter.drawPixmap(inner.topLeft(), art)
        painter.restore()
        if not self.running:  # resting: a little dimmer
            painter.setBrush(QColor(20, 22, 26, 70))
            painter.drawEllipse(inner)
        badge = QRectF(box.right() - 9, box.bottom() - 9, 10, 10)
        painter.setPen(QPen(QColor("#1a1d24"), 2))
        painter.setBrush(QColor(RUNNING_COLOR if self.running else IDLE_COLOR))
        painter.drawEllipse(badge)
        painter.end()


class WelcomeCard(QWidget):
    """Shown over the empty terminal before the first session: the assistant says hello."""

    def __init__(self, start: Callable[[], Any], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("agentWelcome")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setStyleSheet("#agentWelcome { background: #14161a; border-radius: 10px; }"
                           " #agentWelcome QLabel { background: transparent; }")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 18, 24, 18)
        layout.setSpacing(10)
        layout.addStretch(1)
        self.art = _WelcomeArt(self)
        layout.addWidget(self.art, 0, Qt.AlignHCenter)
        self.title = QLabel("Hi! I'm your pixelRef assistant", self)
        self.title.setObjectName("agentWelcomeTitle")
        font = QFont(self.title.font())
        font.setPointSizeF(font.pointSizeF() + 3)
        font.setBold(True)
        self.title.setFont(font)
        self.title.setStyleSheet("color: #f3f4f7;")
        self.title.setAlignment(Qt.AlignCenter)
        self.title.setWordWrap(True)
        self.text = QLabel("Press Start and I'll help you gather, sort and explain the references on "
                           "your board.", self)
        self.text.setObjectName("agentWelcomeText")
        self.text.setStyleSheet("color: #a9aeb8;")
        self.text.setAlignment(Qt.AlignCenter)
        self.text.setWordWrap(True)
        self.start_button = QToolButton(self)
        self.start_button.setObjectName("agentWelcomeStart")
        self.start_button.setText("Start")
        self.start_button.setIcon(icon("play", "#eafff7"))
        self.start_button.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.start_button.setFocusPolicy(Qt.NoFocus)
        self.start_button.setCursor(Qt.PointingHandCursor)
        self.start_button.setStyleSheet(
            "QToolButton { background: #2a6e58; border: 1px solid #4cc9a6; border-radius: 14px;"
            " color: #eafff7; font-weight: bold; padding: 5px 18px; }"
            "QToolButton:hover { background: #33876b; }"
            "QToolButton:disabled { background: #22262d; border-color: #2c313a; color: #5c6370; }")
        self.start_button.clicked.connect(start)
        self.tip = QLabel("Tip: select cards on the board, then ask me about them.", self)
        self.tip.setObjectName("agentWelcomeTip")
        self.tip.setStyleSheet("color: #6b717c; font-size: 11px;")
        self.tip.setAlignment(Qt.AlignCenter)
        self.tip.setWordWrap(True)
        layout.addWidget(self.title)
        layout.addWidget(self.text)
        layout.addSpacing(4)
        layout.addWidget(self.start_button, 0, Qt.AlignHCenter)
        layout.addSpacing(2)
        layout.addWidget(self.tip)
        layout.addStretch(2)


class _WelcomeArt(QWidget):
    """The big portrait with the logo's sparkles around it."""

    SIZE = 96

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(QSize(self.SIZE + 48, self.SIZE + 16))

    def paintEvent(self, _event: Any) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        w, h = float(self.width()), float(self.height())
        for colour, fx, fy, size in SPARKLES:
            paint_sparkle(painter, QPointF(w * fx, h * fy), size, QColor(colour))
        d = float(self.SIZE)
        box = QRectF((w - d) / 2, (h - d) / 2, d, d)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(LOGO_YELLOW))
        painter.drawEllipse(box)
        inner = box.adjusted(3, 3, -3, -3)
        clip = QPainterPath()
        clip.addEllipse(inner)
        painter.setClipPath(clip)
        painter.drawPixmap(inner.topLeft(), portrait(round(inner.width()), self.devicePixelRatioF()))
        painter.end()
