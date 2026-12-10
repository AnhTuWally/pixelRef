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
        self.display = display  # an OCIO Display snapshot (ocio plugin), or None for plain sRGB
        self.input_space = ""
        self.lut: Any = None  # the OCIO Lut the image is shown through (its own or the board's)
        self.cdl: Any = None  # the OCIO Cdl it is graded with first (its ``cdl`` attribute)
        self.info = decode.info_of(source)
        if display is not None:
            path = source if isinstance(source, str) else ""
            found = getattr(self.info, "format", None)
            if not path and found is not None:  # embedded: name it by its format for the defaults
                path = "embedded" + next((e for e, m in formats.EXTS.items() if m == found.mime), "")
            self.input_space = display.input_for(colorspace_of(attrs), path)
            self.lut = display.lut_for(*lut_of(attrs))
            grade_of = getattr(display, "grade_of", None)
            if grade_of is not None:
                self.cdl = grade_of(attrs.get("cdl"), str(attrs.get("grade_space", "") or ""))
        self._scaled: QSize | None = None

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
        array = decode.FLOATS.get(self.source, layer)
        target = self._scaled if self._scaled is not None and self._scaled.isValid() else self.size()
        # At least the target size: the image plugin smooths the rest (``shrink``).
        reduced = decode.box_reduce(array, target.width(), target.height())
        # The float pixels were kept (FLOATS): a view, look or grade change only re-applies.
        with perf.span("color.reapply" if decode.FLOATS.reads == reads else "exr.view"):
            pixels = decode.view_transform(reduced, self.exposure, self.gamma, self.channel,
                                           self.display, self.input_space, self.lut, self.cdl)
        return decode.to_qimage(pixels)
