"""Colour management of the images Qt reads (PNG, JPEG, TIFF…), on any thread.

The image plugin decodes them as usual and hands each full read here
(``image.color``). Qt first converts an embedded ICC profile (``plan.qt_to``);
then the pixels go through the :class:`~.config.ImagePlan`'s OCIO processor at
their own bit depth (8-bit and 16-bit through a baked 3D LUT, see
``config.bake``; float exactly), alpha left as it is.
"""

from __future__ import annotations

from typing import Any

from .config import Display, ImagePlan

FLOAT_FORMATS: set[Any] = set()  # filled on first use (QImage needs Qt imported)


def _formats() -> tuple[Any, Any, Any]:
    from PySide6.QtGui import QImage

    if not FLOAT_FORMATS:
        FLOAT_FORMATS.update({QImage.Format_RGBX16FPx4, QImage.Format_RGBA16FPx4,
                              QImage.Format_RGBA16FPx4_Premultiplied, QImage.Format_RGBX32FPx4,
                              QImage.Format_RGBA32FPx4, QImage.Format_RGBA32FPx4_Premultiplied})
    return QImage.Format_RGBA8888, QImage.Format_RGBA64, QImage.Format_RGBA32FPx4


def depth_of(image: Any) -> str:
    """``u8``, ``u16`` or ``f32``: the bit depth an image is colour-managed at."""
    _formats()
    if image.format() in FLOAT_FORMATS:
        return "f32"
    return "u16" if image.depth() > 32 else "u8"


def qt_space(spec: tuple) -> Any:
    """A QColorSpace from (primaries, transfer, gamma), Qt's enum names (``config.QT_DISPLAYS``)."""
    from PySide6.QtGui import QColorSpace

    primaries, transfer, gamma = spec
    return QColorSpace(getattr(QColorSpace.Primaries, primaries), getattr(QColorSpace.TransferFunction, transfer),
                       float(gamma))


def convert_profile(image: Any, spec: tuple) -> Any:
    """``image`` (tagged with its embedded profile by Qt's reader) converted to ``spec``'s colour
    space; as it is when it has no usable profile. A linear target is made float (RGBA32FPx4):
    linear light in 8 bits would band, and float keeps colours outside the target's gamut."""
    from PySide6.QtGui import QImage

    source = image.colorSpace()
    if not source.isValid():
        return image
    target = qt_space(spec)
    if source == target:
        return image
    if spec[1] == "Linear":
        return image.convertedToColorSpace(target, QImage.Format_RGBA32FPx4)
    return image.convertedToColorSpace(target)


def apply_plan(image: Any, state: tuple[Display, ImagePlan]) -> Any:
    """``image`` through its plan (straight alpha in, straight alpha out), as a new QImage."""
    import numpy as np

    display, plan = state
    if not plan.managed:
        return image
    if plan.qt_to:
        image = convert_profile(image, plan.qt_to)
    if not plan.ocio:
        return image
    u8, u16, f32 = _formats()
    depth = depth_of(image)
    fmt, dtype = {"u8": (u8, np.uint8), "u16": (u16, np.uint16), "f32": (f32, np.float32)}[depth]
    work = image.convertToFormat(fmt)  # straight (unpremultiplied) RGBA
    width, height = work.width(), work.height()
    channel_bytes = np.dtype(dtype).itemsize
    stride = work.bytesPerLine() // channel_bytes
    pixels = np.frombuffer(work.constBits(), dtype=dtype, count=stride * height).reshape(height, stride)
    rgba = np.array(pixels[:, :width * 4].reshape(height, width, 4), copy=True, order="C")
    alpha = rgba[..., 3].copy()
    display.plan_processor(plan, depth).applyRGBA(rgba)
    rgba[..., 3] = alpha  # views can touch alpha; the board shows it as stored
    if depth == "f32":
        np.clip(rgba, 0.0, 1.0, out=rgba)
    from PySide6.QtGui import QImage

    out = QImage(rgba.data, width, height, width * 4 * channel_bytes, fmt)
    return out.copy()  # detach from the numpy buffer
