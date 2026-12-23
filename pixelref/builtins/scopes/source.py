"""The pixels the scopes look at: the selected images, as the board shows them.

Each image is read at a decoded level near ``MAX_SIDE`` pixels on its long side (its crop
only), which is plenty for statistics and cheap to analyse. A level that is already
decoded for drawing is used when it is sharp enough; otherwise that level is decoded now
(a reduced-size decode, much cheaper than the full image).

EXR images are decoded through the colour-managed display (the OCIO plugin), so their
pixels here are already display-referred, exactly like any other image's. An image's effect
stack is run on the sample (see ``PixelSource``), so a grade or a grayscale shows in the scopes.

The CIE xy diagram also wants the colours an HDR image really holds, which the 8-bit display
picture can't give (it is clipped to the display's gamut): ``PixelSource.xyz`` reads the
stored float pixels of EXR / HDR images and takes them, unclipped, from the image's own input
colour space (and its grade) to CIE XYZ. Images Qt reads, and images with an effect stack,
have none: the diagram plots their display pixels.
"""

from __future__ import annotations

import math
from collections import OrderedDict
from functools import lru_cache
from typing import Any

from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QImage, QPixmap

from .lazy_numpy import np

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

    def __init__(self, effects: Any = None, services: Any = None) -> None:
        self._cache: OrderedDict[tuple, np.ndarray] = OrderedDict()
        self._xyz: OrderedDict[tuple, np.ndarray | None] = OrderedDict()
        self.effects = effects
        self.services = services  # name -> service (the session's), for the exr and color plugins

    def clear(self) -> None:
        self._cache.clear()
        self._xyz.clear()

    def _service(self, name: str) -> Any:
        return self.services(name) if callable(self.services) else None

    def _float_file(self, node: Any, item: Any) -> Any:
        """The HDR file (path or embedded bytes) an image shows, or the file of the frame a
        sequence shows; None when it isn't an EXR / HDR picture."""
        exr = self._service("exr")
        if exr is None or node is None:
            return None
        if node.node_type == "image":
            return exr.source(node) if exr.is_exr(node) else None
        if node.node_type != "sequence":
            return None
        from pixelref.builtins.exr import FLOAT_EXTS

        frame = getattr(item, "file_frame", None)
        sequences = self._service("sequences")
        try:
            number = frame() if frame is not None else None
        except RuntimeError:
            return None
        found = sequences.frame_file(node.attrs, number) if sequences is not None and number is not None else None
        return str(found) if found is not None and found.suffix.lower() in FLOAT_EXTS and found.is_file() else None

    def stored(self, name: str, item: Any, node: Any) -> Any:
        """A function giving the stored colours of a picture as N×3 CIE XYZ (see :meth:`xyz`), or None
        when it has none to give (an 8-bit image or sequence). Nothing is read until it is called."""
        if node is None:
            return None
        if node.node_type == "movie" or not hasattr(item, "crop_rect"):
            if not hasattr(item, "frame_image"):
                return None
        elif self._float_file(node, item) is None:
            return None
        return lambda: self.xyz(name, item, node)

    def stored_key(self, item: Any, node: Any) -> tuple:
        """What the stored colours of a picture depend on beyond its display pixels (its colour
        attributes, the colour settings, the frame shown), cheaply, for the scopes' signatures."""
        color = self._service("color")
        attrs = node.attrs if node is not None else {}
        frame = getattr(item, "file_frame", None) or getattr(item, "frame_colour", None)
        try:
            shown = frame() if frame is not None else None
        except RuntimeError:
            shown = None
        display = color.display() if color is not None else None
        return (shown, display.key if display is not None else (),
                *(repr(attrs.get(key)) for key in ("colorspace", "cdl", "grade_space", "exposure", "exr_layer",
                                                   "channel")))

    def xyz(self, name: str, item: Any, node: Any) -> np.ndarray | None:
        """N×3 CIE XYZ (D65, unclipped) of the colours a picture stores (at most about ``MAX_SIDE``
        across, transparent pixels left out), or None when there are none to give:

        - an EXR / HDR image, or the EXR / HDR frame a sequence shows: its float pixels (crop, exposure)
          from its input colour space and through its grade (None when it shows a single channel);
        - a movie: the frame shown, in the primaries and transfer its video stream is tagged with.

        Pictures with an effect stack drawn have none: the effects run on the display picture."""
        if node is None or (self.effects is not None and self.effects(name)):
            return None
        if node.node_type == "movie" or not hasattr(item, "crop_rect"):
            return self._movie_xyz(item)
        color = self._service("color")
        attrs = color.effective_attrs(name, node.attrs) if color is not None else node.attrs
        try:
            source = self._float_file(node, item)
            if source is None:
                return None
            crop = item.crop_rect()
            return scene_xyz(source, attrs, color.display_for(attrs) if color is not None else None,
                             (crop.x(), crop.y(), crop.width(), crop.height()), self._xyz)
        except RuntimeError:  # the item was deleted meanwhile
            return None

    def _movie_xyz(self, item: Any) -> np.ndarray | None:
        frame = getattr(item, "frame_image", None)
        tags = getattr(item, "frame_colour", None)
        try:
            image = frame() if frame is not None else None
            primaries, transfer = tags() if tags is not None else ("Undefined", "Unknown")
        except RuntimeError:  # the item was deleted meanwhile
            return None
        if image is None or image.isNull():
            return None
        key = ("movie", image.cacheKey(), primaries, transfer)
        if key in self._xyz:
            self._xyz.move_to_end(key)
            return self._xyz[key]
        rgba = _rgba_array(_shrunk(image))
        found = video_xyz(rgba[..., :3][rgba[..., 3] > 0], primaries, transfer)
        self._xyz[key] = found
        while len(self._xyz) > CACHE_SIZE:
            self._xyz.popitem(last=False)
        return found

    def _picture(self, item: Any, crop_long_side: float) -> tuple[QPixmap, float, Any]:
        """(pixmap, its scale relative to the image's full size, identity) of a level of the
        item sharp enough for ``MAX_SIDE`` pixels across its crop.

        A sequence is an image item whose handle is the frame on screen, so it reads like any
        image; while it plays, a level already decoded for drawing is used rather than
        decoding another one on every frame."""
        handle = getattr(item, "handle", None)
        if handle is None or getattr(handle, "failed", False):
            pixmap = item.pixmap()  # animations and placeholders: the frame being shown
            return pixmap, 1.0, ("pixmap", pixmap.cacheKey())
        wanted = 0
        if crop_long_side > MAX_SIDE:
            wanted = min(handle.max_level, int(math.floor(math.log2(crop_long_side / MAX_SIDE))))
        decoded = [level for level in handle.levels if level <= wanted]
        level = max(decoded) if decoded else wanted
        if not decoded and handle.levels and _playing(item):
            level = min(handle.levels)  # the sharpest one drawn: no decoding while it plays
        pixmap = handle.picture_now(level)
        full = handle.size.width() or 1
        return pixmap, pixmap.width() / full, (handle.key, level)

    def rgba(self, name: str, item: Any) -> np.ndarray | None:
        """H×W×4 uint8 pixels of an image item's crop (at most about ``MAX_SIDE`` across), or None.
        A movie gives the frame it shows (it has no crop)."""
        if not hasattr(item, "crop_rect"):
            return self._movie_rgba(name, item)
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
        self._remember(key, array)
        return array

    def _movie_rgba(self, name: str, item: Any) -> np.ndarray | None:
        frame = getattr(item, "frame_image", None)
        try:
            image = frame() if frame is not None else None
        except RuntimeError:  # the item was deleted meanwhile
            return None
        if image is None or image.isNull():
            return None
        effects = self.effects(name) if self.effects is not None else None
        key = (name, ("frame", image.cacheKey()), effects[0] if effects else None)
        cached = self._cache.get(key)
        if cached is not None:
            self._cache.move_to_end(key)
            return cached
        full_width = image.width()
        image = _shrunk(image)
        if effects:
            image = effects[1](image, image.width() / max(1, full_width))
        array = _rgba_array(image)
        self._remember(key, array)
        return array

    def _remember(self, key: tuple, array: np.ndarray) -> None:
        self._cache[key] = array
        while len(self._cache) > CACHE_SIZE:
            self._cache.popitem(last=False)


def _playing(item: Any) -> bool:
    playing = getattr(item, "is_playing", None)
    try:
        return bool(playing()) if callable(playing) else False
    except RuntimeError:
        return False


# ---- Scene colours (CIE XYZ of HDR images) --------------------------------------------------------

@lru_cache(maxsize=None)  # a function, not a constant: numpy isn't imported until it is needed
def linear_709_to_xyz() -> np.ndarray:
    """Linear Rec.709 / sRGB primaries, D65 white, to CIE XYZ (Y of white = 1)."""
    return np.array([[0.4124564, 0.3575761, 0.1804375],
                     [0.2126729, 0.7151522, 0.0721750],
                     [0.0193339, 0.1191920, 0.9503041]])


def _to_linear_709(display: Any, input_space: str, cdl: Any) -> Any:
    """The OCIO CPU processor from ``input_space`` (``cdl`` graded first) to the config's linear
    Rec.709, or None when the config has no such space."""
    from pixelref.builtins.ocio import config as cfg

    config = display.config
    target = cfg.first_space(config, cfg.LINEAR_709_NAMES, False)
    if not target or not input_space:
        return None
    import PyOpenColorIO as ocio

    proc = cfg.get_processor(config, ocio.ColorSpaceTransform(src=input_space, dst=target), display.context)
    return cfg.with_cdl(config, proc, input_space, cdl, display.context).getDefaultCPUProcessor()


def scene_xyz(source: Any, attrs: dict[str, Any], display: Any, crop: tuple[float, float, float, float],
              cache: OrderedDict | None = None) -> np.ndarray | None:
    """N×3 CIE XYZ of the stored pixels of HDR image ``source`` (see ``PixelSource.xyz``): ``attrs``
    its (effective) attributes, ``display`` the OCIO display it is shown through (None: colour
    management off, the pixels are linear Rec.709) and ``crop`` (x, y, w, h) in image pixels."""
    from pixelref.builtins.exr import decode
    from pixelref.builtins.exr.reader import ExrReader, cdl_of, colorspace_of, context_of, view_of

    if source is None:
        return None
    layer_name, exposure, _gamma, channel = view_of(attrs)
    if channel != "rgb":
        return None  # one channel as grey: no colour to plot
    key = (decode.source_id(source), layer_name, exposure, colorspace_of(attrs), cdl_of(attrs), context_of(attrs),
           display.key if display is not None else (), tuple(round(v) for v in crop))
    if cache is not None and key in cache:
        cache.move_to_end(key)
        return cache[key]
    found = None
    try:
        reader = ExrReader(source, attrs, display)  # resolves the input colour space and grade as drawn
        layer = decode.resolve_layer(reader.info, layer_name) if reader.info is not None else None
        if layer is not None:
            found = _layer_xyz(reader.floats(layer), crop, exposure, display, reader)
    except Exception:  # noqa: BLE001  (no OpenEXR / OCIO, a damaged file, a space OCIO can't convert)
        found = None
    if cache is not None:
        cache[key] = found
        while len(cache) > CACHE_SIZE:
            cache.popitem(last=False)
    return found


def _layer_xyz(array: Any, crop: tuple[float, float, float, float], exposure: float, display: Any,
               reader: Any) -> np.ndarray | None:
    from pixelref.builtins.exr import decode

    height, width = array.shape[:2]
    x, y, w, h = crop
    left, top = max(0, math.floor(x)), max(0, math.floor(y))
    right, bottom = min(width, math.ceil(x + w)), min(height, math.ceil(y + h))
    if right <= left or bottom <= top:
        return None
    part = array[top:bottom, left:right]
    part = decode.box_reduce(part, MAX_SIDE, MAX_SIDE) if max(part.shape[:2]) > MAX_SIDE else part
    data = np.nan_to_num(np.asarray(part, dtype=np.float32), nan=0.0, posinf=65504.0, neginf=-65504.0)
    alpha = data[..., 3]
    covered = alpha > 1e-6
    rgb = data[..., :3][covered] / alpha[covered][:, None]  # EXR colour is premultiplied
    rgb *= float(2.0 ** exposure)
    if display is not None:
        proc = _to_linear_709(display, reader.input_space, reader.cdl)
        if proc is None:
            return None
        rgba = np.ones((len(rgb), 4), dtype=np.float32)
        rgba[:, :3] = rgb
        rgba = np.ascontiguousarray(rgba.reshape(1, -1, 4))
        proc.applyRGBA(rgba)
        rgb = rgba.reshape(-1, 4)[:, :3]
    return np.asarray(rgb, dtype=np.float64) @ linear_709_to_xyz().T


# ---- Video frames ---------------------------------------------------------------------------------

# Primaries (R, G, B) of the colour spaces video streams are tagged with (Qt's QVideoFrameFormat names), D65.
VIDEO_PRIMARIES = {
    "BT709": ((0.640, 0.330), (0.300, 0.600), (0.150, 0.060)),
    "BT601": ((0.630, 0.340), (0.310, 0.595), (0.155, 0.070)),  # SMPTE 170M (525-line)
    "AdobeRgb": ((0.640, 0.330), (0.210, 0.710), (0.150, 0.060)),
    "BT2020": ((0.708, 0.292), (0.170, 0.797), (0.131, 0.046)),
}
D65 = (0.3127, 0.3290)


def rgb_to_xyz_matrix(primaries: tuple, white: tuple = D65) -> np.ndarray:
    """The 3×3 matrix taking linear RGB with ``primaries`` ((x, y) of R, G, B) and ``white`` to XYZ."""
    columns = np.array([[x / y, 1.0, (1.0 - x - y) / y] for x, y in primaries]).T
    wx, wy = white
    scale = np.linalg.solve(columns, np.array([wx / wy, 1.0, (1.0 - wx - wy) / wy]))
    return columns * scale


def video_xyz(rgb: np.ndarray, primaries: str, transfer: str) -> np.ndarray:
    """N×3 CIE XYZ of N×3 uint8 video RGB (as Qt decodes a frame) in the stream's ``primaries``.

    Qt converts the stream's YUV to RGB with its matrix but keeps its primaries, so those decide
    where the colours fall. The values are decoded with the display curve of SDR video (BT.1886,
    gamma 2.4; or the gamma the stream names); Qt tone-maps HDR video (PQ, HLG) to sRGB-encoded
    SDR when it makes the frame, so those decode with the sRGB curve."""
    values = np.asarray(rgb, dtype=np.float64) / 255.0
    if transfer == "Linear":
        linear = values
    elif transfer in ("ST2084", "STD_B67"):
        linear = np.where(values <= 0.04045, values / 12.92, ((values + 0.055) / 1.055) ** 2.4)
    else:
        gamma = {"Gamma22": 2.2, "Gamma28": 2.8}.get(transfer, 2.4)
        linear = values ** gamma
    matrix = rgb_to_xyz_matrix(VIDEO_PRIMARIES.get(primaries, VIDEO_PRIMARIES["BT709"]))
    return linear @ matrix.T
