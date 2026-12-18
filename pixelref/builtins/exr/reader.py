"""``ExrReader``: what the image plugin's ``ImageHandle`` reads EXRs with.

It quacks like the parts of ``QImageReader`` that ``open_handle`` and
``ImageHandle.decode`` use (see ``builtins/image/source.py``), so EXR images
get the same background decoding, levels and memory budget as every other
image. ``setScaledSize`` is honoured: a level is box-filtered from the float
pixels before the view transform, so a zoomed-out EXR costs little.
"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QSize
from PySide6.QtGui import QImage, QImageIOHandler

from pixelref.plugin_api import perf

from . import decode, formats


def view_of(attrs: dict[str, Any]) -> tuple[str, float, float, str]:
    """(layer, exposure, gamma, channel) of a node's attributes, with defaults."""
    try:
        exposure = float(attrs.get("exposure", 0.0) or 0.0)
    except (TypeError, ValueError):
        exposure = 0.0
    try:
        gamma = float(attrs.get("gamma", 1.0) or 1.0)
    except (TypeError, ValueError):
        gamma = 1.0
    channel = str(attrs.get("channel", "rgb") or "rgb")
    return (str(attrs.get("exr_layer", "") or ""), exposure, gamma, channel if channel in decode.CHANNELS else "rgb")


def matte_of(attrs: dict[str, Any]) -> tuple:
    """The node's matte as (layer, expression, invert, mode), () when it has none (no
    ``matte_channels``) or the expression can't be read: the image keeps its own alpha."""
    expression = str(attrs.get("matte_channels", "") or "").strip()
    if not expression:
        return ()
    try:
        decode.parse_matte(expression)
    except ValueError:
        return ()
    mode = str(attrs.get("matte_mode", "") or "multiply")
    return (str(attrs.get("matte_layer", "") or ""), expression, bool(attrs.get("matte_invert", False)),
            mode if mode in decode.MATTE_MODES else "multiply")


def colorspace_of(attrs: dict[str, Any]) -> str:
    """The node's OCIO input colour space ("" = the board default / the config's file rules)."""
    return str(attrs.get("colorspace", "") or "")


def lut_of(attrs: dict[str, Any]) -> tuple[str, str, str]:
    """The node's (lut, lut_mode, lut_space): lut "" = the board's LUT, "none" = no LUT."""
    return (str(attrs.get("lut", "") or ""), str(attrs.get("lut_mode", "") or "after_view"),
            str(attrs.get("lut_space", "") or ""))


def cdl_of(attrs: dict[str, Any]) -> tuple:
    """The node's grade, for keys: (its ``cdl`` attribute as text, ``grade_space``), () for none."""
    cdl = attrs.get("cdl")
    return (repr(cdl), str(attrs.get("grade_space", "") or "")) if cdl else ()


def context_of(attrs: dict[str, Any]) -> tuple:
    """The extra OCIO context variables the image is shown with (``_context``), for keys."""
    context = attrs.get("_context")
    return (tuple(sorted((str(k), str(v)) for k, v in context.items())),) if isinstance(context, dict) else ()


class ExrReader:
    def __init__(self, source: Any, attrs: dict[str, Any], display: Any = None) -> None:
        self.source = source  # a file path (str) or the embedded bytes
        self.layer_name, self.exposure, self.gamma, self.channel = view_of(attrs)
        self.matte = matte_of(attrs)  # (layer, expression, invert, mode) or ()
        self.display = display  # an OCIO Display snapshot (ocio plugin), or None for plain sRGB
        self.input_space = ""  # the colour space of the float pixels handed to the view
        self.file_space = ""  # the input colour space the file's pixels are in (as resolved)
        # A film frame (DPX, Cineon) whose input colour space is itself an encoding (LogC, ACEScct,
        # Raw…) is read as its code values, not through pixelRef's own curve.
        self.encoded = False
        # Pixels in an encoded colour space (log, video…; any format) are taken by OCIO from
        # ``file_space`` to scene_linear once, which then is ``input_space``: exposure, channel,
        # luminance, the linear-light downscale and scopes all work on linear light.
        self.converted = False
        self.lut: Any = None  # the OCIO Lut the image is shown through (its own or the board's)
        self.cdl: Any = None  # the OCIO Cdl it is graded with first (its ``cdl`` attribute)
        self.info = decode.info_of(source)
        if display is not None:
            path = source if isinstance(source, str) else ""
            found = getattr(self.info, "format", None)
            if not path and found is not None:  # embedded: name it by its format for the defaults
                path = "embedded" + next((e for e, m in formats.EXTS.items() if m == found.mime), "")
            transfer = found.transfer if found is not None else "linear"
            hdr_input = getattr(display, "hdr_input", None)
            if hdr_input is not None:
                self.file_space, _reason, self.encoded = hdr_input(colorspace_of(attrs), path, transfer)
            else:
                self.file_space = display.input_for(colorspace_of(attrs), path)
            self.input_space = self.file_space
            space_kind = getattr(display, "space_kind", None)
            if space_kind is not None and space_kind(self.file_space) == "encoded":
                from pixelref.builtins.ocio.config import scene_linear

                linear = scene_linear(display.config)
                if linear and linear != self.file_space:
                    self.converted, self.input_space = True, linear
            self.lut = display.lut_for(*lut_of(attrs))
            grade_of = getattr(display, "grade_of", None)
            if grade_of is not None:
                self.cdl = grade_of(attrs.get("cdl"), str(attrs.get("grade_space", "") or ""))
        self._scaled: QSize | None = None

    def floats(self, layer: Any) -> Any:
        """The layer's float pixels (``decode.FLOATS``), premultiplied, in ``input_space``: pixels
        in an encoded colour space are converted to scene_linear once and kept that way (see
        ``converted``); a film frame's code values are read as they are (``encoded``)."""
        return decode.FLOATS.get(self.source, layer, self._convert())

    def _convert(self) -> tuple:
        """``FloatCache.get``'s ``convert`` for this image: () for pixels used as stored."""
        if not self.encoded and not self.converted:
            return ()
        display, space, codes, converted = self.display, self.file_space, self.encoded, self.converted

        def linearise(rgba: Any) -> Any:
            import numpy as np

            if not codes:  # stored premultiplied (as an EXR): the curve works on the real colour
                alpha = rgba[..., 3:4]
                np.divide(rgba[..., :3], alpha, out=rgba[..., :3], where=alpha > 1e-6)
            if converted:
                rgba = display.to_scene_linear(rgba, space)
            rgba[..., :3] *= rgba[..., 3:4]  # premultiplied, as every float layer is
            return rgba

        key = ("codes" if codes else "stored", display.cache_id, space if converted else "", display.context,
               display.generation)
        return key, linearise, codes

    def matted(self, layer: Any) -> Any:
        """The layer's float pixels (``floats``) with the alpha built from the node's matte
        (``matte_of``), from the matte layer's linear values as stored: the colour transform never
        touches it. The plain ``floats`` when there is no matte, or its layer is missing or another
        size. Kept in ``decode.FLOATS`` (every level of the image is made from it)."""
        array = self.floats(layer)
        if not self.matte:
            return array
        matte_name, expression, invert, mode = self.matte
        matte_layer = decode.layer_table(self.info).get(matte_name)
        if matte_layer is None:
            return array
        convert = self._convert()
        key = (decode.source_id(self.source), layer, convert[0] if convert else (), matte_layer, self.matte)

        def build() -> Any:
            matte = decode.FLOATS.get(self.source, matte_layer)
            if matte.shape[:2] != array.shape[:2]:
                return array
            return decode.apply_matte(array, matte, expression, invert, mode)

        return decode.FLOATS.derived(key, build)

    # ---- QImageReader, the parts ImageHandle uses -------------------------------------------

    def canRead(self) -> bool:  # noqa: N802
        return self.info is not None and decode.resolve_layer(self.info, self.layer_name) is not None

    def size(self) -> QSize:
        size = self.info.size if self.info is not None else None
        return QSize(*size) if size else QSize()

    def transformation(self) -> Any:
        return QImageIOHandler.Transformation.TransformationNone

    def supportsOption(self, option: Any) -> bool:  # noqa: N802
        return option == QImageIOHandler.ImageOption.ScaledSize

    def setAutoTransform(self, _on: bool) -> None:  # noqa: N802
        pass

    def setQuality(self, _quality: int) -> None:  # noqa: N802
        pass

    def setScaledSize(self, size: QSize) -> None:  # noqa: N802
        self._scaled = QSize(size)

    def read(self) -> QImage:
        if self.info is None:
            return QImage()
        layer = decode.resolve_layer(self.info, self.layer_name)
        if layer is None:
            return QImage()
        reads = decode.FLOATS.reads
        array = self.matted(layer)
        target = self._scaled if self._scaled is not None and self._scaled.isValid() else self.size()
        # At least the target size: the image plugin smooths the rest (``shrink``).
        reduced = decode.box_reduce(array, target.width(), target.height())
        # The float pixels were kept (FLOATS): a view, look or grade change only re-applies.
        with perf.span("color.reapply" if decode.FLOATS.reads == reads else "exr.view"):
            pixels = decode.view_transform(reduced, self.exposure, self.gamma, self.channel,
                                           self.display, self.input_space, self.lut, self.cdl)
        return decode.to_qimage(pixels)
