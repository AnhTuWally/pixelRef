"""``.cube`` LUT files (Resolve / Adobe format) read and applied with numpy (no OCIO, no Qt).

The *LUT* effect's fallback: it reads LUTs with OCIO when that is installed (as
board and image LUTs are), and with this when it isn't, or for the ``.cube``
files OCIO refuses (``LUT_IN_VIDEO_RANGE``). The picture's display pixels (0…1)
go through the LUT, a 3D one with trilinear interpolation, a 1D one with linear
interpolation per channel, or Resolve's 1D shaper then 3D table (both sizes in
one file, the 1D rows first). Understood: ``TITLE``, ``LUT_1D_SIZE``,
``LUT_3D_SIZE``, ``DOMAIN_MIN``, ``DOMAIN_MAX``, ``LUT_1D_INPUT_RANGE`` /
``LUT_3D_INPUT_RANGE``, ``LUT_IN_VIDEO_RANGE`` / ``LUT_OUT_VIDEO_RANGE`` (legal
range, 64…940 of 1023, mapped to and from full range) and ``#`` comments. In a
3D table red changes fastest.
"""

from __future__ import annotations

import os
import threading
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any

MAX_3D = 256  # a bigger table is surely not a LUT (256³ × 3 floats is already 200 MB)
MAX_1D = 65536
CACHED = 8  # parsed LUTs kept
VIDEO_LOW, VIDEO_HIGH = 64.0 / 1023.0, 940.0 / 1023.0  # legal (video) range of 10-bit code values


@dataclass(frozen=True)
class CubeLut:
    title: str
    size: int
    dimensions: int  # 1 or 3 (of ``table``: a shaper + 3D file is 3)
    table: Any = field(repr=False)  # float32: (size, 3) for 1D, (size, size, size, 3) [b, g, r] for 3D
    domain_min: tuple[float, float, float] = (0.0, 0.0, 0.0)
    domain_max: tuple[float, float, float] = (1.0, 1.0, 1.0)
    shaper: Any = field(default=None, repr=False)  # float32 (n, 3): Resolve's 1D shaper before the 3D table
    shaper_min: tuple[float, float, float] = (0.0, 0.0, 0.0)
    shaper_max: tuple[float, float, float] = (1.0, 1.0, 1.0)
    video_in: bool = False  # LUT_IN_VIDEO_RANGE: inputs are legal range
    video_out: bool = False  # LUT_OUT_VIDEO_RANGE: outputs are legal range

    def apply(self, rgb: Any) -> Any:
        """``rgb`` (…×3 floats) through the LUT; returns a new float32 array."""
        return apply(self, rgb)


def _numbers(parts: list[str], count: int, where: str) -> list[float]:
    if len(parts) != count:
        raise ValueError(f"{where}: expected {count} number{'s' if count != 1 else ''}, found {len(parts)}")
    try:
        return [float(p) for p in parts]
    except ValueError:
        raise ValueError(f"{where}: not a number: {' '.join(parts)}") from None


def parse(text: str, name: str = "LUT") -> CubeLut:
    """A :class:`CubeLut` from the text of a ``.cube`` file. Raises ``ValueError`` saying which
    line is wrong."""
    import numpy as np

    title = ""
    size_1d = size_3d = 0
    domain_min, domain_max = [0.0, 0.0, 0.0], [1.0, 1.0, 1.0]
    ranges: dict[str, list[float]] = {}  # LUT_1D_INPUT_RANGE / LUT_3D_INPUT_RANGE: (low, high)
    video_in = video_out = False
    rows: list[list[float]] = []
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        where = f"{name} line {number}"
        head, _, rest = line.partition(" ")
        keyword = head.upper()
        if keyword == "TITLE":
            title = rest.strip().strip('"')
        elif keyword in ("LUT_1D_SIZE", "LUT_3D_SIZE"):
            value = _numbers(rest.split(), 1, where)[0]
            if value != int(value) or value < 2:
                raise ValueError(f"{where}: {keyword} must be a whole number of at least 2")
            if keyword == "LUT_1D_SIZE":
                size_1d = int(value)
            else:
                size_3d = int(value)
        elif keyword == "DOMAIN_MIN":
            domain_min = _numbers(rest.split(), 3, where)
        elif keyword == "DOMAIN_MAX":
            domain_max = _numbers(rest.split(), 3, where)
        elif keyword in ("LUT_1D_INPUT_RANGE", "LUT_3D_INPUT_RANGE"):
            ranges[keyword[4:6]] = _numbers(rest.split(), 2, where)
        elif keyword == "LUT_IN_VIDEO_RANGE":
            video_in = True
        elif keyword == "LUT_OUT_VIDEO_RANGE":
            video_out = True
        elif head[:1].isalpha():
            continue  # a keyword of another flavour: nothing for us
        else:
            rows.append(_numbers(line.split(), 3, where))
    if not size_1d and not size_3d:
        raise ValueError(f"{name}: no LUT_1D_SIZE or LUT_3D_SIZE (not a .cube LUT?)")
    if size_3d > MAX_3D or size_1d > MAX_1D:
        raise ValueError(f"{name}: the table is too big")
    shaped = bool(size_1d and size_3d)  # Resolve: a 1D shaper, then the 3D table
    expected = (size_1d if not size_3d or shaped else 0) + (size_3d ** 3 if size_3d else 0)
    if len(rows) != expected:
        detail = f" (the {size_1d}-row 1D shaper, then the 3D table)" if shaped else ""
        raise ValueError(f"{name}: {len(rows)} table rows, expected {expected}{detail}")
    # A single table takes either input range; a shaper file has one for each part.
    main = ranges.get("3D") if shaped else (ranges.get("3D") or ranges.get("1D"))
    if main:
        domain_min, domain_max = [main[0]] * 3, [main[1]] * 3
    shaper_range = ranges.get("1D", [0.0, 1.0]) if shaped else [0.0, 1.0]
    for low, high in [*zip(domain_min, domain_max), tuple(shaper_range)]:
        if high <= low:
            raise ValueError(f"{name}: DOMAIN_MAX must be above DOMAIN_MIN")
    table = np.asarray(rows, dtype=np.float32)
    shaper = None
    if shaped:
        shaper, table = table[:size_1d], table[size_1d:]
    if size_3d:
        table = table.reshape(size_3d, size_3d, size_3d, 3)  # [b][g][r]: red changes fastest
    return CubeLut(title, size_3d or size_1d, 3 if size_3d else 1, table,
                   tuple(domain_min), tuple(domain_max), shaper,  # type: ignore[arg-type]
                   (shaper_range[0],) * 3, (shaper_range[1],) * 3, video_in, video_out)


_cache: OrderedDict[tuple, CubeLut] = OrderedDict()
_cache_lock = threading.Lock()


def load(path: str) -> CubeLut:
    """The ``.cube`` file at ``path`` (``$VARS`` and ``~`` expanded), parsed once per
    (modification time, size). Raises ``ValueError`` (missing, unreadable or malformed)."""
    from .config import expand_path, file_stamp

    resolved = expand_path(path)
    stamp = file_stamp(resolved) if resolved else None
    if stamp is None:
        raise ValueError(f"LUT not found: {path}")
    key = (resolved, stamp)
    with _cache_lock:
        lut = _cache.get(key)
        if lut is not None:
            _cache.move_to_end(key)
            return lut
    try:
        with open(resolved, encoding="utf-8", errors="replace") as handle:
            text = handle.read()
    except OSError as exc:
        raise ValueError(f"Couldn't read the LUT {path}: {exc}") from exc
    lut = parse(text, os.path.basename(resolved))
    with _cache_lock:
        _cache[key] = lut
        while len(_cache) > CACHED:
            _cache.popitem(last=False)
    return lut


def apply(lut: CubeLut, rgb: Any) -> Any:
    """``rgb`` (…×3) through ``lut``: a new float32 array (inputs outside the domain are clamped).
    Legal-range input is stretched to full range first, the shaper applied, the table, then
    the output squeezed back to legal range when the file says so."""
    import numpy as np

    rgb = np.asarray(rgb, dtype=np.float32)
    if lut.video_in:
        rgb = (rgb - VIDEO_LOW) / (VIDEO_HIGH - VIDEO_LOW)
    if lut.shaper is not None:
        low = np.asarray(lut.shaper_min, dtype=np.float32)
        high = np.asarray(lut.shaper_max, dtype=np.float32)
        x = np.clip((rgb - low) / (high - low), 0.0, 1.0)
        grid = np.linspace(0.0, 1.0, len(lut.shaper), dtype=np.float32)
        rgb = np.stack([np.interp(x[..., c], grid, lut.shaper[:, c]) for c in range(3)], axis=-1)
    out = _table(lut, rgb)
    if lut.video_out:
        out = out * (VIDEO_HIGH - VIDEO_LOW) + VIDEO_LOW
    return out.astype(np.float32, copy=False)


def _table(lut: CubeLut, rgb: Any) -> Any:
    """``rgb`` through the main table (1D or 3D) over its domain."""
    import numpy as np

    rgb = np.asarray(rgb, dtype=np.float32)
    low = np.asarray(lut.domain_min, dtype=np.float32)
    high = np.asarray(lut.domain_max, dtype=np.float32)
    x = np.clip((rgb - low) / (high - low), 0.0, 1.0)
    last = lut.size - 1
    if lut.dimensions == 1:
        grid = np.linspace(0.0, 1.0, lut.size, dtype=np.float32)
        out = np.empty_like(x)
        for channel in range(3):
            out[..., channel] = np.interp(x[..., channel], grid, lut.table[:, channel])
        return out
    pos = x * last
    base = np.minimum(np.floor(pos).astype(np.intp), last - 1)
    frac = pos - base
    r0, g0, b0 = base[..., 0], base[..., 1], base[..., 2]
    r1, g1, b1 = r0 + 1, g0 + 1, b0 + 1
    fr, fg, fb = frac[..., 0:1], frac[..., 1:2], frac[..., 2:3]
    t = lut.table
    c00 = t[b0, g0, r0] * (1 - fr) + t[b0, g0, r1] * fr
    c10 = t[b0, g1, r0] * (1 - fr) + t[b0, g1, r1] * fr
    c01 = t[b1, g0, r0] * (1 - fr) + t[b1, g0, r1] * fr
    c11 = t[b1, g1, r0] * (1 - fr) + t[b1, g1, r1] * fr
    c0 = c00 * (1 - fg) + c10 * fg
    c1 = c01 * (1 - fg) + c11 * fg
    return (c0 * (1 - fb) + c1 * fb).astype(np.float32, copy=False)
