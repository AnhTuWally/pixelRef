"""The magnet's physics, free of Qt: detents, the per-axis catch/hold/break state, and a spring.

Rectangles are ``(left, top, right, bottom)`` in scene units. Each axis is solved on its own:
axis 0 is x (left/right edges), axis 1 is y (top/bottom edges).

A *detent* is an offset of the dragged selection (from where the drag started) at which one of its
edges, or its centre, lines up with a neighbour:

- **beside**: an opposing pair of edges ``gap`` apart (my right edge ``gap`` left of your left edge);
- **aligned**: the same edges (or the centres) level, no gap.

:class:`AxisMagnet` decides, move by move, where the selection should sit along one axis:

- free, far from any detent: exactly under the cursor;
- free, in the outer field (``capture`` .. ``2 × capture`` from a detent): leaning towards it;
- within ``capture`` of a detent: caught, sitting exactly on it;
- caught: it holds until the cursor is ``breakaway`` away, or clearly nearer another detent.

:class:`Spring` turns the jumps that catching and letting go make into a quick, slightly bouncy
settle, so the magnet feels like it has mass.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Iterable, Sequence

Rect = tuple[float, float, float, float]  # left, top, right, bottom

LEAN = 0.25  # in the outer field the item leans up to this share of the way to the detent
LEAN_RANGE = 2.0  # the outer field reaches this many capture radii from a detent
BREAKAWAY = 2.0  # a caught item lets go this many capture radii from its detent
SWITCH_MARGIN = 0.5  # to hop to another detent, be nearer it by this many capture radii
PRUNE = 1.5  # gaps closer than this many capture radii (on screen) are too close to tell apart
NEAR = 1.0  # beside: the items must overlap, or nearly (within *reach*), along the other axis


@dataclass(frozen=True)
class Detent:
    """One place the selection can snap to along an axis."""

    offset: float  # the selection's offset from its start position along the axis
    kind: str  # "beside" or "aligned"
    gap: float  # beside: the gap between the edges; aligned: 0
    neighbour: int  # index into the neighbour list
    line: float  # the scene coordinate of the neighbour's edge (or centre) it lines up with
    edge: str  # which of my edges: "min", "max" or "mid"


def _span(rect: Rect, axis: int) -> tuple[float, float]:
    return (rect[0], rect[2]) if axis == 0 else (rect[1], rect[3])


def _separation(a: tuple[float, float], b: tuple[float, float]) -> float:
    """How far apart two intervals are (0 when they overlap)."""
    return max(0.0, b[0] - a[1], a[0] - b[1])


def usable_gaps(gaps: Iterable[float], capture: float) -> list[float]:
    """The gaps that are far enough apart (in scene units, for this capture radius) to tell apart.

    Smaller gaps win: zoomed out, 0, 10 and 20 become 0 and 20 rather than a mush of three."""
    kept: list[float] = []
    for gap in sorted({max(0.0, float(g)) for g in gaps}):
        if all(abs(gap - k) >= capture * PRUNE for k in kept):
            kept.append(gap)
    return kept


def candidates(moving: Rect, others: Sequence[Rect], gaps: Sequence[float], axis: int,
               other_offset: float, reach: float) -> list[Detent]:
    """Every detent along *axis* for *moving* (its start rect) among *others*.

    *other_offset* is how far the selection has moved along the other axis: whether two items sit
    side by side depends on where the selection is now. *reach* is how far away (on the other axis) a
    neighbour still counts as near.
    """
    lo, hi = _span(moving, axis)
    mid = (lo + hi) / 2.0
    o0, o1 = _span(moving, 1 - axis)
    mine_other = (o0 + other_offset, o1 + other_offset)
    out: list[Detent] = []
    for index, rect in enumerate(others):
        b0, b1 = _span(rect, axis)
        separation = _separation(mine_other, _span(rect, 1 - axis))
        if separation > reach:
            continue  # too far away along the other axis to have anything to do with us
        if separation <= reach * NEAR:
            for gap in gaps:
                out.append(Detent(b0 - gap - hi, "beside", gap, index, b0, "max"))  # me, then a gap, then you
                out.append(Detent(b1 + gap - lo, "beside", gap, index, b1, "min"))  # you, a gap, then me
        out.append(Detent(b0 - lo, "aligned", 0.0, index, b0, "min"))
        out.append(Detent(b1 - hi, "aligned", 0.0, index, b1, "max"))
        out.append(Detent((b0 + b1) / 2.0 - mid, "aligned", 0.0, index, (b0 + b1) / 2.0, "mid"))
    return out


def _rank(detent: Detent, raw: float) -> tuple[float, int]:
    """Nearest first; when two are as near, beside beats aligned (docking beats lining up)."""
    return (round(abs(detent.offset - raw), 6), 0 if detent.kind == "beside" else 1)


@dataclass
class AxisMagnet:
    """Where the selection sits along one axis, given where the cursor would put it."""

    held: Detent | None = None
    leaning: Detent | None = None  # the detent the free item leans towards (for drawing)

    def solve(self, raw: float, detents: Sequence[Detent], capture: float, lean: float = LEAN) -> float:
        """The offset to show for a raw (cursor) offset *raw*. Updates ``held`` and ``leaning``."""
        self.leaning = None
        if capture <= 0.0 or not detents:
            self.held = None
            return raw
        nearest = min(detents, key=lambda d: _rank(d, raw))
        distance = abs(nearest.offset - raw)
        held = self._same(self.held, detents)
        if held is not None:
            if nearest != held and distance <= capture and distance < abs(held.offset - raw) - capture * SWITCH_MARGIN:
                self.held = nearest  # pushed clearly into the next detent: hop, one clack
                return nearest.offset
            if abs(held.offset - raw) <= capture * BREAKAWAY:
                self.held = held  # sticky: it takes a deliberate pull to leave
                return held.offset
            self.held = None  # broke away: fall through and act as a free item
        if distance <= capture:
            self.held = nearest
            return nearest.offset
        if lean > 0.0 and distance <= capture * LEAN_RANGE:
            t = 1.0 - (distance - capture) / (capture * (LEAN_RANGE - 1.0))  # 0 at the field's edge, 1 at capture
            self.leaning = nearest
            return raw + (nearest.offset - raw) * lean * t * t
        return raw

    @staticmethod
    def _same(held: Detent | None, detents: Sequence[Detent]) -> Detent | None:
        """The held detent, if it is still on offer (the list is rebuilt every move)."""
        if held is None:
            return None
        for detent in detents:
            if (detent.neighbour == held.neighbour and detent.kind == held.kind and detent.edge == held.edge
                    and detent.gap == held.gap and abs(detent.line - held.line) < 1e-6):
                return detent
        return None


@dataclass
class Spring:
    """A damped spring pulling ``value`` to 0: the leftover of a jump, settling quickly with a small overshoot.

    ``value`` is added to where the item should be; a jump sets it to (where it was − where it goes)."""

    frequency: float = 9.0  # undamped, in Hz: about 100 ms to settle with the damping below
    damping: float = 0.65  # under 1 overshoots a little: the "clack"
    value: float = 0.0
    velocity: float = 0.0

    def kick(self, jump: float) -> None:
        """The target moved by *jump* in one go: start from where the item was shown."""
        self.value -= jump

    def step(self, dt: float) -> None:
        omega = 2.0 * math.pi * self.frequency
        steps = max(1, int(math.ceil(dt / 0.004)))  # small steps keep it stable at any frame rate
        h = dt / steps
        for _ in range(steps):
            accel = -omega * omega * self.value - 2.0 * self.damping * omega * self.velocity
            self.velocity += accel * h
            self.value += self.velocity * h

    def stop(self) -> None:
        self.value = self.velocity = 0.0

    @property
    def settled(self) -> bool:
        return abs(self.value) < 0.05 and abs(self.velocity) < 1.0


@dataclass
class MagnetDrag:
    """One drag's magnet: the start rect, the neighbours, and both axes' state."""

    moving: Rect
    others: list[Rect]
    gaps: list[float]
    axes: tuple[AxisMagnet, AxisMagnet] = field(default_factory=lambda: (AxisMagnet(), AxisMagnet()))

    def solve(self, dx: float, dy: float, capture: float, reach: float, lean: float = LEAN,
              lock: str | None = None) -> tuple[float | None, float | None]:
        """The offsets the magnet puts the selection at, per axis (None: it has no say on that axis).

        *lock* ("h" or "v") is the Shift axis lock: the magnet only works along the axis you move on."""
        gaps = usable_gaps(self.gaps, capture)
        out: list[float | None] = [None, None]
        raws = (dx, dy)
        for axis in (0, 1):
            magnet = self.axes[axis]
            if (lock == "h" and axis == 1) or (lock == "v" and axis == 0):
                magnet.held = magnet.leaning = None
                continue
            detents = candidates(self.moving, self.others, gaps, axis, raws[1 - axis], reach)
            shown = magnet.solve(raws[axis], detents, capture, lean)
            if magnet.held is not None or magnet.leaning is not None:
                out[axis] = shown
        return out[0], out[1]

    def release(self) -> None:
        for magnet in self.axes:
            magnet.held = magnet.leaning = None

    @property
    def signature(self) -> tuple[Detent | None, Detent | None]:
        """What holds the selection now: when this changes, the item jumps (and the spring takes it)."""
        return self.axes[0].held, self.axes[1].held


def rect_at(rect: Rect, dx: float, dy: float) -> Rect:
    return (rect[0] + dx, rect[1] + dy, rect[2] + dx, rect[3] + dy)


def faces(moving: Rect, others: Sequence[Rect], reach: float) -> list[tuple[int, str, float]]:
    """The neighbour faces that look at the moving rect, within *reach*: (neighbour, side, distance).

    *side* is the neighbour's edge facing the selection: "left", "right", "top" or "bottom"."""
    out = []
    for index, rect in enumerate(others):
        sep_x = _separation((moving[0], moving[2]), (rect[0], rect[2]))
        sep_y = _separation((moving[1], moving[3]), (rect[1], rect[3]))
        if sep_y <= reach * NEAR:  # side by side: the left or right face
            if moving[0] >= rect[2] - 1e-6 and moving[0] - rect[2] <= reach:
                out.append((index, "right", moving[0] - rect[2]))
            elif moving[2] <= rect[0] + 1e-6 and rect[0] - moving[2] <= reach:
                out.append((index, "left", rect[0] - moving[2]))
        if sep_x <= reach * NEAR:  # stacked: the top or bottom face
            if moving[1] >= rect[3] - 1e-6 and moving[1] - rect[3] <= reach:
                out.append((index, "bottom", moving[1] - rect[3]))
            elif moving[3] <= rect[1] + 1e-6 and rect[1] - moving[3] <= reach:
                out.append((index, "top", rect[1] - moving[3]))
    return out
