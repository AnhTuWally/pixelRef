"""One magnet drag in a view: solving, the springs that make jumps feel physical, and the drawing.

The Select tool owns the drag (and the timer that animates it); this does the rest:

- :meth:`MagnetMove.solve` says where the magnet puts the selection (per axis, or nothing);
- :meth:`MagnetMove.show` turns the target into what is drawn: when what holds the selection
  changes (a catch, a hop, a break, Ctrl), the item springs from where it was instead of jumping;
- :meth:`MagnetMove.paint` draws the field: gap bands on the neighbours' facing edges, the gap
  that holds the item (flashing as it catches) with its size, and short guides for lined-up edges.
"""

from __future__ import annotations

import time
from typing import Any, Callable

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QPainter, QPen

from pixelref.plugin_api.ui import theme

from .field import Detent, MagnetDrag, Spring, faces, rect_at, usable_gaps

FLASH_S = 0.15  # a catch flashes the gap that holds the item for this long
BAND_ALPHA = 170  # the nearest gap band at full strength; further gaps are fainter


class MagnetMove:
    def __init__(self, api: Any, drag: MagnetDrag, view: Any, now: Callable[[], float] = time.monotonic) -> None:
        self.api = api
        self.drag = drag
        self.view = view
        self.now = now
        self.springs = (Spring(), Spring())
        self.target = (0.0, 0.0)
        self.mode: Any = None  # what decided the last position: when it changes, the springs take the jump
        self.caught_at = -1.0
        self.held = (None, None)
        self.on = False

    # ---- Where the selection goes -------------------------------------------------------------

    def solve(self, dx: float, dy: float, on: bool, lock: str | None) -> tuple[float | None, float | None]:
        """The magnet's offsets for a raw move of (dx, dy): None on an axis it has no say on."""
        self.on = on
        if not on:
            self.drag.release()
            self.held = (None, None)
            return None, None
        view = self.view
        out = self.drag.solve(dx, dy, self.api.capture(view), self.api.reach(view), self.api.lean(), lock)
        held = self.drag.signature
        if any(h is not None and h != was for h, was in zip(held, self.held)):
            self.caught_at = self.now()
        self.held = held
        return out

    def show(self, dx: float, dy: float, mode: Any) -> tuple[float, float]:
        """Where to draw the selection for a target offset (dx, dy): the springs smooth over jumps.

        *mode* is everything else that decides the position (grid on, magnet on…): any change in it,
        or in what holds the selection, counts as a jump."""
        mode = (mode, self.drag.signature)
        if self.api.reduced_motion:
            for spring in self.springs:
                spring.stop()
        elif self.mode is not None and mode != self.mode:
            for spring, old, new in zip(self.springs, self.target, (dx, dy)):
                spring.kick(new - old)
        self.mode = mode
        self.target = (dx, dy)
        return self.shown()

    def shown(self) -> tuple[float, float]:
        return self.target[0] + self.springs[0].value, self.target[1] + self.springs[1].value

    def step(self, dt: float) -> None:
        for spring in self.springs:
            spring.step(min(dt, 1.0 / 30.0))

    @property
    def animating(self) -> bool:
        if self.api.reduced_motion:
            return False
        return not all(s.settled for s in self.springs) or self.now() - self.caught_at < FLASH_S

    def finish(self) -> tuple[float, float]:
        """The drag ends: no more springing, the selection lands on its target."""
        for spring in self.springs:
            spring.stop()
        return self.target

    # ---- Drawing --------------------------------------------------------------------------------

    def status(self) -> str:
        held = [h for h in self.held if h is not None]
        if not held:
            return ""
        beside = [h for h in held if h.kind == "beside"]
        if beside:
            return f" · magnet {beside[0].gap:g} px"
        return " · magnet aligned"

    def paint(self, view: Any, painter: QPainter, dx: float, dy: float) -> None:
        if view is not self.view or not self.on:
            return
        drag = self.drag
        moving = rect_at(drag.moving, dx, dy)
        reach = self.api.reach(view)
        capture = self.api.capture(view)
        gaps = usable_gaps(drag.gaps, capture)
        flash = 0.0
        if not self.api.reduced_motion:
            flash = max(0.0, 1.0 - (self.now() - self.caught_at) / FLASH_S)
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, True)
        for index, side, distance in faces(moving, drag.others, reach):
            # The field wakes up quickly as you come near, then strengthens more slowly.
            proximity = max(0.0, min(1.0, 1.0 - distance / reach)) ** 0.5
            self._paint_bands(view, painter, drag.others[index], side, [g for g in gaps if g <= distance + 0.5],
                              proximity)
        for axis, detent in enumerate(self.held):
            if detent is not None:
                self._paint_held(view, painter, axis, detent, moving, flash)
        for index in {h.neighbour for h in self.held if h is not None}:
            self._paint_neighbour(view, painter, drag.others[index])
        painter.restore()

    def _vp_rect(self, view: Any, rect: tuple[float, float, float, float]) -> QRectF:
        a = view.to_viewport(QPointF(rect[0], rect[1]))
        b = view.to_viewport(QPointF(rect[2], rect[3]))
        return QRectF(a, b).normalized()

    def _paint_bands(self, view: Any, painter: QPainter, rect: tuple[float, float, float, float], side: str,
                     gaps: list[float], proximity: float) -> None:
        """Ripples outside a neighbour's face: one thin band per gap, fading out with distance and size."""
        if proximity <= 0.0:
            return
        r = self._vp_rect(view, rect)
        zoom = self.api._zoom(view)
        biggest = max(gaps) if gaps else 0.0
        for rank, gap in enumerate(gaps):
            alpha = BAND_ALPHA * proximity * (1.0 - 0.6 * (gap / biggest if biggest else 0.0))
            color = QColor(theme.ACCENT)
            color.setAlpha(int(max(0.0, min(255.0, alpha * (1.6 if gap == 0 else 1.0)))))
            painter.setPen(QPen(color, 2.0 if gap == 0 else 1.5, Qt.SolidLine, Qt.FlatCap))
            g = gap * zoom
            if side == "right":
                painter.drawLine(QPointF(r.right() + g, r.top()), QPointF(r.right() + g, r.bottom()))
            elif side == "left":
                painter.drawLine(QPointF(r.left() - g, r.top()), QPointF(r.left() - g, r.bottom()))
            elif side == "bottom":
                painter.drawLine(QPointF(r.left(), r.bottom() + g), QPointF(r.right(), r.bottom() + g))
            else:
                painter.drawLine(QPointF(r.left(), r.top() - g), QPointF(r.right(), r.top() - g))
        if biggest > 0.0:  # a soft wash over the whole field, so the zone reads as an area
            wash = QColor(theme.ACCENT)
            wash.setAlpha(int(36 * proximity))
            g = biggest * zoom
            area = {
                "right": QRectF(r.right(), r.top(), g, r.height()),
                "left": QRectF(r.left() - g, r.top(), g, r.height()),
                "bottom": QRectF(r.left(), r.bottom(), r.width(), g),
                "top": QRectF(r.left(), r.top() - g, r.width(), g),
            }[side]
            painter.fillRect(area, wash)

    def _paint_held(self, view: Any, painter: QPainter, axis: int, detent: Detent,
                    moving: tuple[float, float, float, float], flash: float) -> None:
        """The gap that holds the selection, lit up (brighter as it catches), with its size; or a guide."""
        other = self.drag.others[detent.neighbour]
        color = QColor(theme.ACCENT)
        if detent.kind == "aligned":  # a short dashed guide spanning both items
            lo = min(moving[1 - axis], other[1 - axis])
            hi = max(moving[3 - axis], other[3 - axis])
            mine = {"min": moving[axis], "max": moving[axis + 2], "mid": (moving[axis] + moving[axis + 2]) / 2.0}
            line = mine[detent.edge]
            a, b = ((line, lo), (line, hi)) if axis == 0 else ((lo, line), (hi, line))
            pen = QPen(color, 1.0 + flash, Qt.DashLine)
            painter.setPen(pen)
            painter.drawLine(view.to_viewport(QPointF(*a)), view.to_viewport(QPointF(*b)))
            return
        # Beside: fill the gap between the two facing edges, over the stretch where they overlap.
        mine_edge = moving[axis + 2] if detent.edge == "max" else moving[axis]
        g0, g1 = sorted((mine_edge, detent.line))
        o0 = max(moving[1 - axis], other[1 - axis])
        o1 = min(moving[3 - axis], other[3 - axis])
        if o1 < o0:  # only nearly side by side: span the gap between them instead
            o0, o1 = sorted((o1, o0))
        rect = (g0, o0, g1, o1) if axis == 0 else (o0, g0, o1, g1)
        r = self._vp_rect(view, rect)
        fill = QColor(color)
        fill.setAlpha(int(70 + 110 * flash))
        if r.width() < 2.0 or r.height() < 2.0:  # touching (gap 0): a bold line instead of an area
            painter.setPen(QPen(fill.lighter(110), 2.5 + 2.0 * flash, Qt.SolidLine, Qt.RoundCap))
            if axis == 0:
                painter.drawLine(QPointF(r.center().x(), r.top()), QPointF(r.center().x(), r.bottom()))
            else:
                painter.drawLine(QPointF(r.left(), r.center().y()), QPointF(r.right(), r.center().y()))
        else:
            painter.fillRect(r, fill)
        self._paint_pill(painter, r.center(), f"{detent.gap:g} px", flash)

    def _paint_pill(self, painter: QPainter, centre: QPointF, text: str, flash: float) -> None:
        font = QFont(painter.font())
        font.setPointSizeF(max(7.0, font.pointSizeF() * 0.85))
        font.setBold(True)
        metrics = QFontMetricsF(font)
        w = metrics.horizontalAdvance(text) + 10.0
        h = metrics.height() + 2.0
        scale = 1.0 + 0.15 * flash  # a small pop as it catches
        box = QRectF(centre.x() - w * scale / 2.0, centre.y() - h * scale / 2.0, w * scale, h * scale)
        painter.setPen(Qt.NoPen)
        painter.setBrush(theme.ACCENT)
        painter.drawRoundedRect(box, box.height() / 2.0, box.height() / 2.0)
        painter.setFont(font)
        painter.setPen(QColor("white"))
        painter.drawText(box, Qt.AlignCenter, text)

    def _paint_neighbour(self, view: Any, painter: QPainter, rect: tuple[float, float, float, float]) -> None:
        """A faint outline on the item that holds the selection: you can see who you're stuck to."""
        color = QColor(theme.ACCENT)
        color.setAlpha(120)
        painter.setPen(QPen(color, 1.0))
        painter.setBrush(Qt.NoBrush)
        painter.drawRect(self._vp_rect(view, rect).adjusted(-1.5, -1.5, 1.5, 1.5))
