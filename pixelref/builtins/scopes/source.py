"""The pixels the scopes look at: the selected images, as the board shows them.

Each image is read at a decoded level near ``MAX_SIDE`` pixels on its long side (its crop
only), which is plenty for statistics and cheap to analyse. A level that is already
decoded for drawing is used when it is sharp enough; otherwise that level is decoded now
(a reduced-size decode, much cheaper than the full image).

EXR images are decoded through the colour-managed display (the OCIO plugin), so their
pixels here are already display-referred, exactly like any other image's. An image's effect
stack is run on the sample (see ``PixelSource``), so a grade or a grayscale shows in the scopes.
"""

from __future__ import annotations

import math
from collections import OrderedDict
from typing import Any

import numpy as np
from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QImage, QPixmap

MAX_SIDE = 512
CACHE_SIZE = 24


def _rgba_array(image: QImage) -> np.ndarray:
    """H×W×4 uint8 straight-alpha pixels of ``image`` (a copy, safe to keep)."""
    image = image.convertToFormat(QImage.Format_RGBA8888)
    width, height, stride = image.width(), image.height(), image.bytesPerLine()
    buffer = np.frombuffer(image.constBits(), dtype=np.uint8, count=stride * height)
    return buffer.reshape(height, stride)[:, :width * 4].reshape(height, width, 4).copy()


def _shrunk(image: QImage) -> QImage:
    longest = max(image.width(), image.height())
    if longest <= MAX_SIDE:
        return image
    return image.scaled(MAX_SIDE, MAX_SIDE, Qt.KeepAspectRatio, Qt.SmoothTransformation)


class PixelSource:
    """Reads (and remembers) the pixels of image items, for the scopes.

    ``effects(name)`` returns ``(recipe key, apply)`` for an image whose effect stack is drawn,
    else None; ``apply(image, pixels_per_unit)`` runs that stack on the sample (sizes such as a
    blur radius are scaled to the sample's resolution), so the scopes see what the board shows."""

    def __init__(self, effects: Any = None) -> None:
        self._cache: OrderedDict[tuple, np.ndarray] = OrderedDict()
        self.effects = effects

    def clear(self) -> None:
        self._cache.clear()

    def _picture(self, item: Any, crop_long_side: float) -> tuple[QPixmap, float, Any]:
        """(pixmap, its scale relative to the image's full size, identity) of a level of the
        item sharp enough for ``MAX_SIDE`` pixels across its crop."""
        handle = getattr(item, "handle", None)
        if handle is None or getattr(handle, "failed", False):
            pixmap = item.pixmap()  # animations and placeholders: the frame being shown
            return pixmap, 1.0, ("pixmap", pixmap.cacheKey())
        wanted = 0
        if crop_long_side > MAX_SIDE:
            wanted = min(handle.max_level, int(math.floor(math.log2(crop_long_side / MAX_SIDE))))
        decoded = [level for level in handle.levels if level <= wanted]
        level = max(decoded) if decoded else wanted
        pixmap = handle.picture_now(level)
        full = handle.size.width() or 1
        return pixmap, pixmap.width() / full, (handle.key, level)

    def rgba(self, name: str, item: Any) -> np.ndarray | None:
        """H×W×4 uint8 pixels of an image item's crop (at most about ``MAX_SIDE`` across), or None."""
        try:
            crop = item.crop_rect()
            pixmap, scale, identity = self._picture(item, max(crop.width(), crop.height()))
        except RuntimeError:  # the item was deleted meanwhile
            return None
        if pixmap.isNull():
            return None
        effects = self.effects(name) if self.effects is not None else None
        key = (name, identity, round(crop.x()), round(crop.y()), round(crop.width()), round(crop.height()),
               effects[0] if effects else None)
        cached = self._cache.get(key)
        if cached is not None:
            self._cache.move_to_end(key)
            return cached
        image = pixmap.toImage()
        rect = QRect(math.floor(crop.x() * scale), math.floor(crop.y() * scale),
                     max(1, math.ceil(crop.width() * scale)), max(1, math.ceil(crop.height() * scale)))
        rect = rect.intersected(image.rect())
        if rect.isEmpty():
            return None
        if rect != image.rect():
            image = image.copy(rect)
        image = _shrunk(image)
        if effects:
            # Sample pixels per image pixel: the effect sizes are in image pixels.
            image = effects[1](image, image.width() / max(1.0, crop.width()))
        array = _rgba_array(image)
        self._cache[key] = array
        while len(self._cache) > CACHE_SIZE:
            self._cache.popitem(last=False)
        return array
