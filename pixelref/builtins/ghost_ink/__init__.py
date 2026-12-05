"""Ghost ink: strokes that point at something and then fade away.

A stroke lives only in memory and on screen: it stays ``hold`` seconds after the pen lifts, then
fades over ``fade`` seconds and is gone. Nothing is written to the board, so there is no undo
step, snapshot content or edit-trail entry. On a shared board each stroke is relayed as it is
drawn (``ghost`` channel: begin, points, end, clear) and drawn in its author's colour.

``GhostStrokes`` is the headless model (with an injectable clock, for tests); ``ui.py`` draws
it, adds the Ghost pen tool and relays strokes.
"""

from __future__ import annotations

import itertools
import time
from typing import Any, Callable

HOLD_SECONDS = 3.0
FADE_SECONDS = 1.5
_ids = itertools.count(1)


class GhostStrokes:
    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self.clock = clock
        self.hold = HOLD_SECONDS
        self.fade = FADE_SECONDS
        self.strokes: dict[str, dict[str, Any]] = {}  # key -> stroke

    def begin(self, owner: str, color: str, width: float, level: str, point: list[float],
              key: str | None = None) -> str:
        key = key or f"{owner}:{next(_ids)}"
        self.strokes[key] = {"owner": owner, "color": color, "width": float(width), "level": level,
                             "points": [list(point)], "ended": None}
        return key

    def extend(self, key: str, points: list[list[float]]) -> None:
        stroke = self.strokes.get(key)
        if stroke is not None and stroke["ended"] is None:
            stroke["points"].extend(list(p) for p in points)

    def end(self, key: str) -> None:
        stroke = self.strokes.get(key)
        if stroke is not None and stroke["ended"] is None:
            stroke["ended"] = self.clock()

    def clear(self, owner: str) -> list[str]:
        gone = [k for k, s in self.strokes.items() if s["owner"] == owner]
        for key in gone:
            del self.strokes[key]
        return gone

    def opacity(self, key: str) -> float:
        """1 while drawn and for ``hold`` seconds after, then down to 0 over ``fade`` seconds."""
        stroke = self.strokes.get(key)
        if stroke is None:
            return 0.0
        if stroke["ended"] is None:
            return 1.0
        age = self.clock() - stroke["ended"]
        if age <= self.hold:
            return 1.0
        return max(0.0, 1.0 - (age - self.hold) / max(self.fade, 1e-6))

    def prune(self) -> bool:
        """Forget faded strokes. True while anything is still on screen."""
        for key in [k for k in self.strokes if self.opacity(k) <= 0.0]:
            del self.strokes[key]
        return bool(self.strokes)

    def take(self, key: str) -> dict[str, Any] | None:
        """Remove a stroke (it was kept as a real one)."""
        return self.strokes.pop(key, None)


def activate(ctx: Any) -> None:
    strokes = GhostStrokes()
    settings = ctx.settings
    strokes.hold = float(settings.value("hold_seconds", HOLD_SECONDS) or HOLD_SECONDS)
    strokes.fade = float(settings.value("fade_seconds", FADE_SECONDS) or FADE_SECONDS)
    ctx.provide_service("ghost_ink", strokes)


def activate_ui(ui: Any) -> None:
    from .ui import activate_ghost_ui

    activate_ghost_ui(ui)
