"""Colour maths for the style randomizer: no Qt, deterministic given a ``random.Random``.

* OKLab / OKLCH (Björn Ottosson) for perceptual distance and for walking the hue circle.
* WCAG 2 relative luminance and contrast ratio for readability.
* Machado, Oliveira & Fernandes (2009) matrices to simulate protan, deutan and tritan
  vision, so two styles that only differ in a hue a colour-blind viewer can't see are caught.
"""

from __future__ import annotations

import math
import random
from typing import Iterable, Sequence

RGB = tuple[int, int, int]

WHITE: RGB = (255, 255, 255)
BLACK: RGB = (0, 0, 0)
TEXT_CONTRAST = 4.5  # WCAG AA, normal text
GRAPHIC_CONTRAST = 3.0  # WCAG 1.4.11, non-text: shapes, borders, strokes
DISTINCT = 0.12  # OKLab distance two styles' colours should keep
CVD_DISTINCT = 0.07  # … and under simulated colour-blind vision
GOLDEN_ANGLE = 137.50776405003785

# Severity 1.0, applied to linear RGB.
CVD_MATRICES = {
    "protan": ((0.152286, 1.052583, -0.204868), (0.114503, 0.786281, 0.099216), (-0.003882, -0.048116, 1.051998)),
    "deutan": ((0.367322, 0.860646, -0.227968), (0.280085, 0.672501, 0.047413), (-0.011820, 0.042940, 0.968881)),
    "tritan": ((1.255528, -0.076749, -0.178779), (-0.078411, 0.930809, 0.147602), (0.004733, 0.691367, 0.303900)),
}


def rgb(value: Iterable[float]) -> RGB:
    """The first three channels of ``value`` as ints 0-255."""
    r, g, b = list(value)[:3]
    return (int(round(r)), int(round(g)), int(round(b)))


def _to_linear(channel: float) -> float:
    c = channel / 255.0
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def _from_linear(value: float) -> float:
    value = min(1.0, max(0.0, value))
    c = value * 12.92 if value <= 0.0031308 else 1.055 * value ** (1 / 2.4) - 0.055
    return c * 255.0


def linear(color: Iterable[float]) -> tuple[float, float, float]:
    r, g, b = rgb(color)
    return (_to_linear(r), _to_linear(g), _to_linear(b))


def luminance(color: Iterable[float]) -> float:
    """WCAG relative luminance, 0 (black) to 1 (white)."""
    r, g, b = linear(color)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a: Iterable[float], b: Iterable[float]) -> float:
    """WCAG contrast ratio, 1 to 21."""
    la, lb = luminance(a), luminance(b)
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


def _lab_from_linear(r: float, g: float, b: float) -> tuple[float, float, float]:
    l_ = 0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b
    m_ = 0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b
    s_ = 0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b
    l_, m_, s_ = (math.copysign(abs(v) ** (1 / 3), v) for v in (l_, m_, s_))
    return (0.2104542553 * l_ + 0.7936177850 * m_ - 0.0040720468 * s_,
            1.9779984951 * l_ - 2.4285922050 * m_ + 0.4505937099 * s_,
            0.0259040371 * l_ + 0.7827717662 * m_ - 0.8086757660 * s_)


def oklab(color: Iterable[float]) -> tuple[float, float, float]:
    return _lab_from_linear(*linear(color))


def oklch_to_linear(lightness: float, chroma: float, hue: float) -> tuple[float, float, float]:
    a, b = chroma * math.cos(math.radians(hue)), chroma * math.sin(math.radians(hue))
    l_ = (lightness + 0.3963377774 * a + 0.2158037573 * b) ** 3
    m_ = (lightness - 0.1055613458 * a - 0.0638541728 * b) ** 3
    s_ = (lightness - 0.0894841775 * a - 1.2914855480 * b) ** 3
    return (4.0767416621 * l_ - 3.3077115913 * m_ + 0.2309699292 * s_,
            -1.2684380046 * l_ + 2.6097574011 * m_ - 0.3413193965 * s_,
            -0.0041960863 * l_ - 0.7034186147 * m_ + 1.7076147010 * s_)


def oklch(lightness: float, chroma: float, hue: float) -> RGB | None:
    """sRGB for an OKLCH colour, or None when it is outside the sRGB gamut."""
    channels = oklch_to_linear(lightness, chroma, hue)
    if any(c < -0.001 or c > 1.001 for c in channels):
        return None
    return rgb(_from_linear(c) for c in channels)


def distance(a: Iterable[float], b: Iterable[float]) -> float:
    """Perceptual distance (OKLab, Euclidean): ~0.02 is barely visible, 0.12+ clearly different."""
    la, lb = oklab(a), oklab(b)
    return math.dist(la, lb)


def simulate(color: Iterable[float], kind: str) -> RGB:
    """``color`` as seen with protanopia, deuteranopia or tritanopia."""
    lin = linear(color)
    matrix = CVD_MATRICES[kind]
    return rgb(_from_linear(sum(row[i] * lin[i] for i in range(3))) for row in matrix)


def cvd_distance(a: Iterable[float], b: Iterable[float]) -> float:
    """The smallest distance between ``a`` and ``b`` across the three colour-blind simulations."""
    return min(distance(simulate(a, kind), simulate(b, kind)) for kind in CVD_MATRICES)


def text_on(fill: Iterable[float]) -> RGB:
    """Black or white text for ``fill``: white when it reaches 4.5:1, else the stronger one.

    One of the two always reaches 4.5:1 (the worst case is ~4.58:1)."""
    if contrast(fill, WHITE) >= TEXT_CONTRAST:
        return WHITE
    return BLACK if contrast(fill, BLACK) >= contrast(fill, WHITE) else WHITE


def border_for(fill: Iterable[float], background: Iterable[float], color: Sequence[int] | None = None,
               width: float = 2.0) -> tuple[RGB, float]:
    """A border that separates ``fill`` from ``background``.

    When the fill reaches 3:1 on the background, ``color``/``width`` (the current border) stay;
    otherwise white or black, whichever stands out more on the background, at least 2 wide."""
    if contrast(fill, background) >= GRAPHIC_CONTRAST:
        return (rgb(color) if color is not None else text_on(fill), float(width))
    edge = WHITE if contrast(WHITE, background) >= contrast(BLACK, background) else BLACK
    return edge, max(2.0, float(width))


# Lightness/chroma bands: vivid but not neon, light and dark enough to vary between sets.
BANDS = ((0.62, 0.17), (0.70, 0.15), (0.52, 0.16), (0.78, 0.13), (0.44, 0.14), (0.84, 0.10), (0.36, 0.11),
         (0.92, 0.07), (0.28, 0.10))  # the last two: for mid-grey boards, where little else reaches 3:1


def candidates(rng: random.Random, hues: int = 36) -> list[RGB]:
    """In-gamut colours around the hue circle in each band, from a random starting hue."""
    start = rng.uniform(0.0, 360.0)
    found: list[RGB] = []
    for band, (lightness, chroma) in enumerate(BANDS):
        for step in range(hues):
            hue = (start + step * GOLDEN_ANGLE + band * 17.0) % 360.0
            color = None
            c = chroma
            while color is None and c > 0.03:  # pull chroma in until it fits sRGB
                color = oklch(lightness, c, hue)
                c -= 0.02
            if color is not None and color not in found:
                found.append(color)
    return found


def readable_on(color: Iterable[float], background: Iterable[float], min_contrast: float) -> bool:
    return contrast(color, background) >= min_contrast


def pick_colors(n: int, avoid: Sequence[Iterable[float]] = (), background: Iterable[float] = (23, 25, 29),
                rng: random.Random | None = None, min_contrast: float = GRAPHIC_CONTRAST
                ) -> list[tuple[RGB, float, float]]:
    """``n`` colours, each as far as possible from ``avoid`` and the earlier picks.

    Returns ``(color, distance, cvd_distance)``: the nearest distance to what it had to avoid
    (``inf`` when there was nothing), normal and colour-blind. Colours need ``min_contrast``
    on ``background``; the requirement is lowered only if nothing in the palette reaches it."""
    rng = rng or random.Random()
    pool = candidates(rng)
    background = rgb(background)
    readable = [c for c in pool if readable_on(c, background, min_contrast)]
    floor = min_contrast
    while not readable and floor > 1.0:
        floor -= 0.5
        readable = [c for c in pool if readable_on(c, background, floor)]
    pool = readable or pool
    used = [rgb(c) for c in avoid]
    picks: list[tuple[RGB, float, float]] = []
    for _ in range(max(0, int(n))):
        scored = []
        for color in pool:
            near = min((distance(color, u) for u in used), default=math.inf)
            near_cvd = min((cvd_distance(color, u) for u in used), default=math.inf)
            # Plain distance leads; being apart for colour-blind viewers too is a bonus.
            score = min(near, 1.0) + 0.5 * min(near_cvd, 1.0)
            scored.append((score, color, near, near_cvd))
        scored.sort(key=lambda s: s[0], reverse=True)
        best = scored[0][0]
        # Some variety: any of the colours nearly as good as the best.
        top = [s for s in scored if s[0] >= best * 0.92 - 1e-9][:6] if math.isfinite(best) else scored[:12]
        _score, color, near, near_cvd = rng.choice(top)
        picks.append((color, near, near_cvd))
        used.append(color)
        pool = [c for c in pool if c != color] or pool
    return picks
