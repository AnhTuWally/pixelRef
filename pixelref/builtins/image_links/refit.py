"""Fitting a linked image's new picture where the old one showed (no Qt, no scene)."""

from __future__ import annotations

from typing import Any

from pixelref.plugin_api import crop as crop_geom, xform

TOLERANCE = 1e-3  # rounding of stored values, relative


def _near(a: list[float], b: list[float]) -> bool:
    return all(abs(x - y) <= TOLERANCE * max(1e-6, abs(x), abs(y)) for x, y in zip(a, b))


def _pair(frame: Any, key: str) -> list[float] | None:
    value = frame.get(key) if isinstance(frame, dict) else None
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        return None
    try:
        pair = [float(v) for v in value]
    except (TypeError, ValueError):
        return None
    return pair if min(pair) > 0 else None


def frame_size(attrs: dict[str, Any], shown: list[float]) -> list[float]:
    """The frame the image is fitted into, [w, h] in the parent's units (before rotation).

    ``source_frame`` remembers it from the last fit, so pictures of different shapes don't shrink
    the image a little each time. Resized by hand since: the frame is resized alike. Cropped
    since: what shows now is the frame."""
    _tx, _ty, sx, sy, _r, _px, _py = xform.transform_values(attrs)
    scale = [abs(sx), abs(sy)]
    frame = attrs.get("source_frame")
    size, was, part = _pair(frame, "size"), _pair(frame, "scale"), _pair(frame, "shown")
    if size is None or was is None or part is None or not _near(part, shown):
        return [shown[0] * scale[0], shown[1] * scale[1]]
    if _near(was, scale):
        return size
    return [size[0] * scale[0] / was[0], size[1] * scale[1] / was[1]]


def refit(attrs: dict[str, Any], old: tuple[float, float], new: tuple[float, float]) -> dict[str, Any]:
    """The attributes that show a ``new``-sized picture in place of an ``old``-sized one: the same
    part of it (the crop in proportion), all of that part inside the image's frame, about the same
    centre, with its rotation, flips and stretch kept."""
    old, new = (float(old[0]), float(old[1])), (float(new[0]), float(new[1]))
    if old == new or min(old + new) <= 0:
        return {}
    fx, fy = new[0] / old[0], new[1] / old[1]
    crop = attrs.get("crop")
    new_crop = crop_geom.scale_crop(crop, fx, fy)
    before = crop_geom.crop_bounds(crop, old) or [0.0, 0.0, *old]
    after = crop_geom.crop_bounds(new_crop, new) or [0.0, 0.0, *new]
    tx, ty, sx, sy, rotation, px, py = xform.transform_values(attrs)
    if not sx or not sy:
        return {}
    size = frame_size(attrs, before[2:])
    k = min(size[0] / (after[2] * abs(sx)), size[1] / (after[3] * abs(sy)))
    nsx, nsy = round(sx * k, 6), round(sy * k, 6)
    npx, npy = round(px * fx, 3), round(py * fy, 3)
    centre = xform.compose(tx, ty, sx, sy, rotation, px, py).map(before[0] + before[2] / 2, before[1] + before[3] / 2)
    placed = xform.compose(0.0, 0.0, nsx, nsy, rotation, npx, npy).map(after[0] + after[2] / 2,
                                                                        after[1] + after[3] / 2)
    values: dict[str, Any] = {
        "translate": [round(centre[0] - placed[0], 3) + 0.0, round(centre[1] - placed[1], 3) + 0.0],
        "scale": [nsx, nsy],
        "source_frame": {"size": [round(v, 4) for v in size], "scale": [abs(nsx), abs(nsy)],
                         "shown": [round(v, 4) for v in after[2:]]},
    }
    if crop is not None:
        values["crop"] = new_crop
    if px or py:
        values["pivot"] = [npx, npy]
    return values
