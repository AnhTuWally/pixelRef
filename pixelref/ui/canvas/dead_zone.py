"""A click's dead zone, and what you see of it.

A press on an item or a handle only becomes a drag once the pointer has travelled
:func:`~pixelref.ui.canvas.input.drag_threshold` screen pixels, so a wobble while
clicking moves nothing. While you hold a press inside the zone a ring around the
press point fills as you near its edge (the "tension"); crossing it pops the ring
outwards and fades it, the moment the item comes free.
"""

from __future__ import annotations

import math
from typing import Any

from PySide6.QtCore import QEasingCurve, QPointF, QRectF, Qt, QVariantAnimation
from PySide6.QtGui import QColor, QPainter, QPen

from .input import drag_threshold

POP_MS = 260  # how long the "came free" ring takes to grow and fade
POP_GROWTH = 1.8  # how far it grows, times the dead zone's radius
SHOW_AFTER = 0.15  # the ring stays hidden for the first part of the zone, so a still click shows nothing


class DeadZone:
    """One press's dead zone: ``press`` it, ask ``holds`` on every move, ``release`` at the end."""

    def __init__(self, scale: float = 1.0) -> None:
        self.view: Any = None
        self.origin: QPointF | None = None  # viewport pixels, while the press is still inside the zone
        self.scale = scale
        self.radius = 0.0
        self.progress = 0.0  # 0 at the press point .. 1 at the zone's edge
        self._pop_at: QPointF | None = None
        self._pop_view: Any = None
        self._pop_t = 0.0
        self._anim: QVariantAnimation | None = None

    @property
    def armed(self) -> bool:
        """Whether the press is still inside the zone: a click so far, not a drag."""
        return self.origin is not None

    def press(self, view: Any, pos: QPointF) -> None:
        self.view = view
        self.origin = QPointF(pos)
        self.radius = float(drag_threshold(view.app)) * self.scale
        self.progress = 0.0

    def holds(self, pos: QPointF) -> bool:
        """Whether a move to *pos* stays inside the zone (ignore it). The first move out pops the ring."""
        if self.origin is None:
            return False
        d = pos - self.origin
        distance = math.hypot(d.x(), d.y())
        if distance < self.radius:
            progress = distance / self.radius if self.radius else 1.0
            if abs(progress - self.progress) > 0.01:
                self.progress = progress
                self._update(self.view)
            return True
        self._pop(self.view, self.origin)
        self.origin = None
        return False

    def release(self) -> None:
        """The press ended (or was cancelled) inside the zone: a click. The ring just goes."""
        if self.origin is not None and self.view is not None:
            self.origin = None
            self._update(self.view)
        self.origin = None

    # ---- Seeing it ----------------------------------------------------------------------------

    def paint(self, view: Any, painter: QPainter) -> None:
        if not getattr(view.display, "show_overlays", True):
            return
        from ..theme import ACCENT

        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setBrush(Qt.NoBrush)
        if self.origin is not None and view is self.view and self.progress > SHOW_AFTER:
            # Fade in over the first part of the zone, so tiny wobbles stay quiet.
            fade = min(1.0, (self.progress - SHOW_AFTER) / (1.0 - SHOW_AFTER) * 2.0)
            box = QRectF(self.origin.x() - self.radius, self.origin.y() - self.radius,
                         2 * self.radius, 2 * self.radius)
            span = -int(360 * 16 * self.progress)  # clockwise from the top
            painter.setPen(_halo(3.0, 0.35 * fade))  # dark under the strokes, so they read on any image
            painter.drawEllipse(box)
            painter.setPen(_halo(4.0, 0.5 * fade))
            painter.drawArc(box, 90 * 16, span)
            track = QColor(ACCENT)
            track.setAlphaF(0.35 * fade)
            painter.setPen(QPen(track, 1.0))
            painter.drawEllipse(box)
            fill = QColor(ACCENT)
            fill.setAlphaF(fade)
            pen = QPen(fill, 2.0)
            pen.setCapStyle(Qt.RoundCap)
            painter.setPen(pen)
            painter.drawArc(box, 90 * 16, span)
        if self._pop_at is not None and view is self._pop_view:
            t = self._pop_t
            r = self.radius * (1.0 + (POP_GROWTH - 1.0) * t)
            width = 2.0 * (1.0 - t) + 0.5
            painter.setPen(_halo(width + 2.0, 0.4 * (1.0 - t)))
            painter.drawEllipse(self._pop_at, r, r)
            color = QColor(ACCENT)
            color.setAlphaF(0.9 * (1.0 - t))
            painter.setPen(QPen(color, width))
            painter.drawEllipse(self._pop_at, r, r)
        painter.restore()

    def _pop(self, view: Any, at: QPointF) -> None:
        if self._anim is not None:
            self._anim.stop()
        self._pop_at, self._pop_view, self._pop_t = QPointF(at), view, 0.0
        anim = QVariantAnimation()
        anim.setStartValue(0.0)
        anim.setEndValue(1.0)
        anim.setDuration(POP_MS)
        anim.setEasingCurve(QEasingCurve.OutCubic)
        anim.valueChanged.connect(lambda value: self._step(float(value)))
        anim.finished.connect(self._done)
        self._anim = anim
        anim.start()

    def _step(self, t: float) -> None:
        self._pop_t = t
        self._update(self._pop_view)

    def _done(self) -> None:
        view = self._pop_view
        self._pop_at = self._pop_view = self._anim = None
        self._update(view)

    @staticmethod
    def _update(view: Any) -> None:
        if view is None:
            return
        try:
            view.viewport().update()
        except RuntimeError:  # the view was closed
            pass


def _halo(width: float, alpha: float) -> QPen:
    pen = QPen(QColor(0, 0, 0, int(255 * max(0.0, min(1.0, alpha)))), width)
    pen.setCapStyle(Qt.RoundCap)
    return pen
