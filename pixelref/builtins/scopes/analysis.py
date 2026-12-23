"""The arithmetic behind the colour scopes, on numpy arrays (no Qt, so it is easy to test).

Every function takes pixels as floats in 0..1 (display-referred: what the board shows).
``pixels`` turns an RGBA8 image into that form and drops transparent pixels.

The waveform needs pixel positions, so it takes the image itself (H×W×3 plus a mask);
the other scopes only need the colours (N×3), so pixels from several images can be pooled.
"""

from __future__ import annotations

import math
from functools import lru_cache
from typing import Any

from .lazy_numpy import np

REC709 = (0.2126, 0.7152, 0.0722)
# Y'CbCr scale factors for the vectorscope (Rec.709): Cb, Cr in -0.5..0.5.
_CB_SCALE = 2.0 * (1.0 - REC709[2])
_CR_SCALE = 2.0 * (1.0 - REC709[0])
SKIN_TONE_DEG = 123.0  # the "I line": where skin of every complexion falls on a vectorscope


# ---- Input -------------------------------------------------------------------------------------


def image_rgb(rgba: Any) -> tuple[np.ndarray, np.ndarray]:
    """(H×W×3 float32 colours in 0..1, H×W bool mask of non-transparent pixels) of an H×W×4
    uint8 image with straight (not premultiplied) alpha."""
    rgba = np.asarray(rgba)
    rgb = rgba[..., :3].astype(np.float32) * (1.0 / 255.0)
    mask = rgba[..., 3] > 0
    return rgb, mask


def pixels(rgba: Any) -> np.ndarray:
    """N×3 float32 colours (0..1) of the non-transparent pixels of an H×W×4 uint8 image."""
    rgb, mask = image_rgb(rgba)
    return rgb[mask]


def subsample(rgb: np.ndarray, limit: int) -> np.ndarray:
    """At most about ``limit`` of the colours, evenly spread (statistics that don't need them all)."""
    step = max(1, len(rgb) // max(1, limit))
    return rgb[::step] if step > 1 else rgb


def luma(rgb: np.ndarray, coefs: tuple[float, float, float] = REC709) -> np.ndarray:
    return rgb[..., 0] * coefs[0] + rgb[..., 1] * coefs[1] + rgb[..., 2] * coefs[2]


def _bin(values: np.ndarray, bins: int) -> np.ndarray:
    return np.clip((values * bins).astype(np.int64), 0, bins - 1)


# ---- Histogram -----------------------------------------------------------------------------------


def histogram(rgb: np.ndarray, coefs: tuple[float, float, float] = REC709, bins: int = 256) -> dict[str, np.ndarray]:
    """Pixel counts per level of red, green, blue and luma (``bins`` levels each)."""
    out = {}
    for index, name in enumerate("rgb"):
        out[name] = np.bincount(_bin(rgb[:, index], bins), minlength=bins)
    out["luma"] = np.bincount(_bin(luma(rgb, coefs), bins), minlength=bins)
    return out


# ---- Waveform ------------------------------------------------------------------------------------


def waveform(rgb: np.ndarray, mask: np.ndarray, coefs: tuple[float, float, float] = REC709,
             columns: int = 256, rows: int = 256, parade: bool = False) -> np.ndarray:
    """Counts of levels per column of the image: C×rows×columns with row 0 = level 0
    (C = 1 for luma, 3 for the R, G, B parade). Each column of the result gathers a
    vertical strip of the image."""
    height, width = mask.shape
    columns = max(1, min(columns, width))
    xs = np.broadcast_to((np.arange(width) * columns // width)[None, :], (height, width))[mask]
    channels = [rgb[..., i][mask] for i in range(3)] if parade else [luma(rgb, coefs)[mask]]
    out = np.zeros((len(channels), rows, columns), dtype=np.int64)
    for index, values in enumerate(channels):
        flat = _bin(values, rows) * columns + xs
        out[index] = np.bincount(flat, minlength=rows * columns).reshape(rows, columns)
    return out


# ---- Vectorscope ----------------------------------------------------------------------------------


def chroma(rgb: Any) -> tuple[np.ndarray, np.ndarray]:
    """(Cb, Cr) of colours (Rec.709 Y'CbCr, each in -0.5..0.5)."""
    rgb = np.asarray(rgb, dtype=np.float32)
    y = luma(rgb, REC709)
    return (rgb[..., 2] - y) / _CB_SCALE, (rgb[..., 0] - y) / _CR_SCALE


def vectorscope(rgb: np.ndarray, size: int = 256, zoom: float = 1.0) -> tuple[np.ndarray, np.ndarray]:
    """(counts size×size, mean colour size×size×3) of colours plotted by chroma: Cb to the
    right, Cr up, neutral grey in the middle. ``zoom`` 2 magnifies the low saturations."""
    cb, cr = chroma(rgb)
    # The epsilon keeps exact greys (chroma off by float rounding, ±1e-8) in the centre cell.
    x = np.clip(np.floor((cb * zoom + 0.5) * size + 1e-4).astype(np.int64), 0, size - 1)
    y = np.clip(np.floor((0.5 - cr * zoom) * size + 1e-4).astype(np.int64), 0, size - 1)
    flat = y * size + x
    counts = np.bincount(flat, minlength=size * size)
    colour = np.stack([np.bincount(flat, weights=rgb[:, i], minlength=size * size) for i in range(3)], axis=-1)
    with np.errstate(invalid="ignore", divide="ignore"):
        colour = np.where(counts[:, None] > 0, colour / np.maximum(counts, 1)[:, None], 0.0)
    return counts.reshape(size, size), colour.reshape(size, size, 3).astype(np.float32)


def vectorscope_point(rgb: tuple[float, float, float], zoom: float = 1.0) -> tuple[float, float]:
    """Where a colour falls on the vectorscope, as fractions of its width and height."""
    cb, cr = chroma(np.array(rgb, dtype=np.float32))
    return float(cb) * zoom + 0.5, 0.5 - float(cr) * zoom


# ---- Hue, saturation, palette -------------------------------------------------------------------------


def hsv(rgb: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(hue in degrees 0..360, saturation 0..1, value 0..1) of N×3 colours."""
    r, g, b = rgb[:, 0], rgb[:, 1], rgb[:, 2]
    maxc = rgb.max(axis=1)
    minc = rgb.min(axis=1)
    delta = maxc - minc
    safe = np.where(delta > 0, delta, 1.0)
    hue = np.where(maxc == r, ((g - b) / safe) % 6.0,
                   np.where(maxc == g, (b - r) / safe + 2.0, (r - g) / safe + 4.0)) * 60.0
    hue = np.where(delta > 0, hue, 0.0)
    sat = np.where(maxc > 0, delta / np.where(maxc > 0, maxc, 1.0), 0.0)
    return hue.astype(np.float32), sat.astype(np.float32), maxc.astype(np.float32)


def hue_histogram(rgb: np.ndarray, bins: int = 360, min_chroma: float = 0.04) -> np.ndarray:
    """How much of each hue there is, weighted by chroma (so greys, which have no
    meaningful hue, count for nothing and vivid colours count most)."""
    hue, _sat, _val = hsv(rgb)
    weight = rgb.max(axis=1) - rgb.min(axis=1)
    weight = np.where(weight >= min_chroma, weight, 0.0)
    index = np.clip((hue / 360.0 * bins).astype(np.int64), 0, bins - 1)
    return np.bincount(index, weights=weight, minlength=bins)


def tone_split(rgb: np.ndarray, coefs: tuple[float, float, float] = REC709) -> dict[str, float]:
    """Shares of shadows (luma < 1/3), midtones and highlights (> 2/3), and the mean saturation."""
    y = luma(rgb, coefs)
    total = max(1, len(y))
    _hue, sat, _val = hsv(rgb)
    return {"shadows": float((y < 1 / 3).sum()) / total,
            "midtones": float(((y >= 1 / 3) & (y <= 2 / 3)).sum()) / total,
            "highlights": float((y > 2 / 3).sum()) / total,
            "saturation": float(sat.mean()) if len(sat) else 0.0}


@lru_cache(maxsize=None)  # a function, not a constant: numpy isn't imported until it is needed
def _srgb_to_xyz_matrix() -> np.ndarray:
    return np.array([[0.4124564, 0.3575761, 0.1804375],
                     [0.2126729, 0.7151522, 0.0721750],
                     [0.0193339, 0.1191920, 0.9503041]])


def srgb_to_xyz(rgb: np.ndarray) -> np.ndarray:
    """CIE XYZ (D65, Y of white = 1) of N×3 sRGB colours in 0..1."""
    rgb = np.asarray(rgb, dtype=np.float64)
    lin = np.where(rgb <= 0.04045, rgb / 12.92, ((rgb + 0.055) / 1.055) ** 2.4)
    return lin @ _srgb_to_xyz_matrix().T


def srgb_to_lab(rgb: np.ndarray) -> np.ndarray:
    """CIE L*a*b* (D65) of N×3 sRGB colours in 0..1."""
    xyz = srgb_to_xyz(rgb) / np.array([0.95047, 1.0, 1.08883])
    f = np.where(xyz > 0.008856, np.cbrt(xyz), 7.787 * xyz + 16.0 / 116.0)
    return np.stack([116.0 * f[:, 1] - 16.0, 500.0 * (f[:, 0] - f[:, 1]), 200.0 * (f[:, 1] - f[:, 2])], axis=1)


def palette(rgb: np.ndarray, count: int = 8, distance: float = 14.0, seeds: int = 512
            ) -> list[tuple[tuple[int, int, int], float]]:
    """The image's dominant colours, most common first: ``[((r, g, b) 0..255, share 0..1)]``.

    Colours are binned 5 bits per channel; the most common bins seed clusters, skipping any
    seed closer than ``distance`` (ΔE in L*a*b*) to one already chosen; every bin then joins
    its nearest cluster. Deterministic and fast (no iterations)."""
    if len(rgb) == 0:
        return []
    q = np.clip((rgb * 31.0 + 0.5).astype(np.int64), 0, 31)
    flat = (q[:, 0] << 10) | (q[:, 1] << 5) | q[:, 2]
    counts = np.bincount(flat, minlength=32768)
    sums = np.stack([np.bincount(flat, weights=rgb[:, i], minlength=32768) for i in range(3)], axis=1)
    used = np.nonzero(counts)[0]
    used = used[np.argsort(-counts[used], kind="stable")]
    colours = sums[used] / counts[used][:, None]
    labs = srgb_to_lab(colours)
    candidates = labs[:seeds]
    nearest_seed = np.full(len(candidates), np.inf)  # distance of each candidate to the closest seed
    chosen: list[int] = []
    while len(chosen) < count * 4:
        free = np.nonzero(nearest_seed >= distance)[0]
        if free.size == 0:
            break
        index = int(free[0])  # the most common bin not near a seed yet
        chosen.append(index)
        nearest_seed = np.minimum(nearest_seed, np.linalg.norm(candidates - candidates[index], axis=1))
    centres = labs[chosen]
    nearest = np.argmin(((labs[:, None, :] - centres[None, :, :]) ** 2).sum(axis=2), axis=1)
    weights = counts[used].astype(np.float64)
    total = weights.sum()
    result = []
    for cluster in range(len(chosen)):
        members = nearest == cluster
        w = weights[members].sum()
        if w <= 0:
            continue
        mean = (colours[members] * weights[members][:, None]).sum(axis=0) / w
        result.append((tuple(int(round(float(c) * 255)) for c in mean), float(w / total)))
    result.sort(key=lambda entry: -entry[1])
    return result[:count]  # type: ignore[return-value]


# ---- Chromaticity (CIE 1931 xy) -----------------------------------------------------------------------------

# The area of the xy plane the diagram shows (every visible colour fits).
XY_WIDTH, XY_HEIGHT = 0.8, 0.9
WHITE_D65 = (0.3127, 0.3290)
# Primaries (R, G, B) of the gamuts drawn on the diagram.
GAMUTS = {
    "sRGB": ((0.640, 0.330), (0.300, 0.600), (0.150, 0.060)),
    "Display P3": ((0.680, 0.320), (0.265, 0.690), (0.150, 0.060)),
    "Rec.2020": ((0.708, 0.292), (0.170, 0.797), (0.131, 0.046)),
}
# The spectral locus (CIE 1931 2° observer), 380–700 nm: the edge of the colours light can have.
LOCUS = (
    (0.1741, 0.0050), (0.1740, 0.0050), (0.1738, 0.0049), (0.1736, 0.0049), (0.1733, 0.0048), (0.1730, 0.0048),
    (0.1726, 0.0048), (0.1721, 0.0048), (0.1714, 0.0051), (0.1703, 0.0058), (0.1689, 0.0069), (0.1669, 0.0086),
    (0.1644, 0.0109), (0.1611, 0.0138), (0.1566, 0.0177), (0.1510, 0.0227), (0.1440, 0.0297), (0.1355, 0.0399),
    (0.1241, 0.0578), (0.1096, 0.0868), (0.0913, 0.1327), (0.0687, 0.2007), (0.0454, 0.2950), (0.0235, 0.4127),
    (0.0082, 0.5384), (0.0039, 0.6548), (0.0139, 0.7502), (0.0389, 0.8120), (0.0743, 0.8338), (0.1142, 0.8262),
    (0.1547, 0.8059), (0.1929, 0.7816), (0.2296, 0.7543), (0.2658, 0.7243), (0.3016, 0.6923), (0.3373, 0.6589),
    (0.3731, 0.6245), (0.4087, 0.5896), (0.4441, 0.5547), (0.4788, 0.5202), (0.5125, 0.4866), (0.5448, 0.4544),
    (0.5752, 0.4242), (0.6029, 0.3965), (0.6270, 0.3725), (0.6482, 0.3514), (0.6658, 0.3340), (0.6801, 0.3197),
    (0.6915, 0.3083), (0.7006, 0.2993), (0.7079, 0.2920), (0.7140, 0.2859), (0.7190, 0.2809), (0.7230, 0.2770),
    (0.7260, 0.2740), (0.7283, 0.2717), (0.7300, 0.2700), (0.7311, 0.2689), (0.7320, 0.2680), (0.7327, 0.2673),
    (0.7334, 0.2666), (0.7344, 0.2656), (0.7347, 0.2653),
)
MIN_LUMINANCE = 0.002  # darker pixels have no meaningful chromaticity (noise in the blacks): left out


def xy_of_xyz(xyz: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(x, y, mask) of N×3 CIE XYZ colours: their chromaticities; ``mask`` marks the colours bright
    enough to have one (pure black has none, nor has a negative luminance)."""
    xyz = np.asarray(xyz, dtype=np.float64)
    total = xyz.sum(axis=-1)
    mask = (xyz[..., 1] >= MIN_LUMINANCE) & (total > 0)
    safe = np.where(total > 0, total, 1.0)
    return xyz[..., 0] / safe, xyz[..., 1] / safe, mask


def xy(rgb: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(x, y, mask) of sRGB colours: CIE 1931 chromaticities; ``mask`` marks the colours bright
    enough to have one (pure black has none)."""
    return xy_of_xyz(srgb_to_xyz(rgb))


def xyz_colours(xyz: np.ndarray) -> np.ndarray:
    """N×3 sRGB colours (0..1) to draw XYZ colours with: their hue and saturation within sRGB,
    at full brightness (a colour outside sRGB shows as the nearest one inside)."""
    lin = np.asarray(xyz, dtype=np.float64) @ np.linalg.inv(_srgb_to_xyz_matrix()).T
    lin = np.clip(lin, 0.0, None)
    lin = lin / np.maximum(lin.max(axis=-1, keepdims=True), 1e-9)
    return np.where(lin <= 0.0031308, lin * 12.92, 1.055 * np.power(lin, 1.0 / 2.4) - 0.055)


def chromaticity(rgb: np.ndarray, width: int = 256, xyz: np.ndarray | None = None
                 ) -> tuple[np.ndarray, np.ndarray]:
    """(counts, mean colour) of colours plotted on the xy diagram: x from 0 to ``XY_WIDTH`` left to
    right, y from ``XY_HEIGHT`` (row 0) down to 0. The grid is square in xy units.

    ``rgb`` are sRGB colours (0..1); ``xyz`` (N×3 CIE XYZ, any range) plots those instead, so
    colours outside sRGB land where they really are (``rgb`` then only colours them, may be None).
    Colours whose xy falls off the diagram (near-black values with a negative channel can land
    anywhere) are left out rather than piled up on its edges."""
    height = round(width * XY_HEIGHT / XY_WIDTH)
    if xyz is None:
        x, y, mask = xy(rgb)
        colours = rgb[mask]
    else:
        x, y, mask = xy_of_xyz(xyz)
        colours = xyz_colours(np.asarray(xyz)[mask]) if rgb is None else rgb[mask]
    shown = (x >= 0.0) & (x < XY_WIDTH) & (y >= 0.0) & (y < XY_HEIGHT)
    colours = colours[shown[mask]]
    x, y = x[mask & shown], y[mask & shown]
    col = np.clip(np.floor(x / XY_WIDTH * width).astype(np.int64), 0, width - 1)
    row = np.clip(np.floor((1.0 - y / XY_HEIGHT) * height).astype(np.int64), 0, height - 1)
    flat = row * width + col
    cells = width * height
    counts = np.bincount(flat, minlength=cells)
    sums = np.stack([np.bincount(flat, weights=colours[:, i], minlength=cells) for i in range(3)], axis=-1)
    mean = np.where(counts[:, None] > 0, sums / np.maximum(counts, 1)[:, None], 0.0)
    return counts.reshape(height, width), mean.reshape(height, width, 3).astype(np.float32)


def xy_field(width: int = 160, brightness: float = 0.32) -> np.ndarray:
    """An RGBA8 picture of the xy plane in its own colours (dimmed), the diagram's backdrop.
    Colours outside sRGB are shown at the nearest colour sRGB has; cut it to the locus to draw."""
    height = round(width * XY_HEIGHT / XY_WIDTH)
    x = (np.arange(width) + 0.5) / width * XY_WIDTH
    y = (1.0 - (np.arange(height) + 0.5) / height) * XY_HEIGHT
    xs, ys = np.meshgrid(x, y)
    ys = np.maximum(ys, 1e-4)
    xyz = np.stack([xs / ys, np.ones_like(xs), (1.0 - xs - ys) / ys], axis=-1)
    lin = xyz @ np.linalg.inv(_srgb_to_xyz_matrix()).T
    lin = np.clip(lin, 0.0, None)
    lin = lin / np.maximum(lin.max(axis=-1, keepdims=True), 1e-6)
    srgb = np.where(lin <= 0.0031308, lin * 12.92, 1.055 * np.power(lin, 1 / 2.4) - 0.055)
    out = np.empty((height, width, 4), dtype=np.uint8)
    out[..., :3] = np.clip(srgb * brightness * 255.0, 0, 255).astype(np.uint8)
    out[..., 3] = 255
    return np.ascontiguousarray(out)


# ---- Drawing helpers ------------------------------------------------------------------------------------


def density(counts: np.ndarray) -> np.ndarray:
    """Counts as brightness 0..1 on a log scale, so a few pixels still show next to many.
    The top 0.5 % is clipped, so one huge spike (a flat background) doesn't dim the rest."""
    counts = np.asarray(counts, dtype=np.float64)
    nonzero = counts[counts > 0]
    if nonzero.size == 0:
        return np.zeros(counts.shape, dtype=np.float32)
    top = max(1.0, float(np.percentile(nonzero, 99.5)))
    return np.clip(np.log1p(counts) / math.log1p(top), 0.0, 1.0).astype(np.float32)


def density_rgba(counts: np.ndarray, tint: Any, floor: float = 0.18) -> np.ndarray:
    """An H×W×4 uint8 (straight alpha) picture of ``counts``: ``tint`` is one (r, g, b) in 0..1
    or an H×W×3 colour per cell. Any cell with a pixel shows at least ``floor`` bright."""
    level = density(counts)
    level = np.where(counts > 0, floor + (1.0 - floor) * level, 0.0)
    tint = np.asarray(tint, dtype=np.float32)
    if tint.ndim == 1:
        tint = np.broadcast_to(tint, level.shape + (3,))
    out = np.empty(level.shape + (4,), dtype=np.uint8)
    out[..., :3] = np.clip(tint * 255.0, 0, 255).astype(np.uint8)
    out[..., 3] = np.clip(level * 255.0, 0, 255).astype(np.uint8)
    return np.ascontiguousarray(out)


def vivid(colour: np.ndarray, value: float = 0.95) -> np.ndarray:
    """Colours brightened to ``value`` with their hue and saturation kept: the vectorscope
    shows where colours are, and dark ones would vanish against its black background."""
    peak = colour.max(axis=-1, keepdims=True)
    scale = np.where(peak > 1e-6, value / np.maximum(peak, 1e-6), 0.0)
    out = colour * scale
    return np.where(peak > 1e-6, out, value)  # pure black shows as grey
