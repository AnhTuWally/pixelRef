"""Making EXRs transparent by looking and clicking: channel thumbnails and the pick tool.

* ``channel_image``: one channel of a matte layer as a small picture (white = where the matte is),
  for the EXR View section's buttons and, tinted, for the tool's hover preview.
* ``MattePickTool`` (*Image → Make Transparent…*): hovering an EXR tints what a click would make
  transparent (the matte channel under the cursor); clicking does it, Shift+click brings it back.
"""

from __future__ import annotations

import math
from collections import OrderedDict
from typing import Any

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QIcon, QImage, QPainter, QPixmap, QPolygonF, QTransform
from PySide6.QtWidgets import QToolButton

from pixelref.plugin_api.ui import HANDLED, PointerEvent, Tool

from . import decode, matte

THUMB = QSize(72, 44)
PREVIEW_MAX = 1024  # longest side of the hover preview
REMOVE_TINT = QColor(255, 64, 160)  # what a click makes transparent
RESTORE_TINT = QColor(80, 220, 120)  # what a Shift+click brings back
_IMAGES: OrderedDict[tuple, QImage] = OrderedDict()
_IMAGES_KEPT = 48


def channel_image(source: Any, info: Any, layer_name: str, role: str, longest: int,
                  tint: QColor | None = None) -> QImage | None:
    """A channel of a layer (``role``: r g b a) as an image at most ``longest`` pixels on its long
    side: grey (white = 1), or ``tint`` with the channel as its opacity. None when unreadable."""
    import numpy as np

    layer = decode.layer_table(info).get(layer_name)
    if layer is None:
        return None
    key = (decode.source_id(source), layer, role, longest, tint.rgba() if tint is not None else None)
    found = _IMAGES.get(key)
    if found is not None:
        _IMAGES.move_to_end(key)
        return found
    try:
        array = decode.FLOATS.get(source, layer)
    except Exception:  # noqa: BLE001  (no OpenEXR / numpy, a damaged file)
        return None
    height, width = array.shape[:2]
    scale = min(1.0, longest / max(width, height))
    reduced = decode.box_reduce(array, max(1, int(width * scale)), max(1, int(height * scale)))
    values = np.clip(np.nan_to_num(reduced[..., "rgba".index(role)].astype(np.float32)), 0.0, 1.0)
    rows, cols = values.shape
    if tint is None:
        pixels = np.ascontiguousarray((values * 255.0 + 0.5).astype(np.uint8))
        image = QImage(pixels.data, cols, rows, cols, QImage.Format_Grayscale8).copy()
    else:
        alpha = values * 0.55  # see-through: the image stays readable under the tint
        out = np.empty((rows, cols, 4), np.uint8)
        for index, part in enumerate((tint.red(), tint.green(), tint.blue())):
            out[..., index] = (part * alpha + 0.5).astype(np.uint8)
        out[..., 3] = (alpha * 255.0 + 0.5).astype(np.uint8)
        out = np.ascontiguousarray(out)
        image = QImage(out.data, cols, rows, cols * 4, QImage.Format_RGBA8888_Premultiplied).copy()
    _IMAGES[key] = image
    while len(_IMAGES) > _IMAGES_KEPT:
        _IMAGES.popitem(last=False)
    return image


def checkerboard(size: QSize, cell: int = 6) -> QImage:
    image = QImage(size, QImage.Format_RGB32)
    painter = QPainter(image)
    for y in range(0, size.height(), cell):
        for x in range(0, size.width(), cell):
            light = (x // cell + y // cell) % 2 == 0
            painter.fillRect(x, y, cell, cell, QColor(150, 150, 150) if light else QColor(100, 100, 100))
    painter.end()
    return image


def transparent_preview(channel: QImage, size: QSize) -> QImage:
    """What a removed matte channel looks like: a checkerboard where it is white (transparent),
    dark where it is black (kept), centred in ``size``."""
    import numpy as np

    grey = channel.convertToFormat(QImage.Format_Grayscale8)
    rows, cols = grey.height(), grey.width()
    values = np.frombuffer(grey.constBits(), np.uint8, grey.sizeInBytes()).reshape(rows, grey.bytesPerLine())
    kept = np.ascontiguousarray(255 - values[:, :cols])  # opacity of the dark "kept" layer
    mask = np.zeros((rows, cols, 4), np.uint8)
    mask[..., :3] = (kept.astype(np.uint16) * 40 // 255).astype(np.uint8)[..., None]  # premultiplied dark grey
    mask[..., 3] = kept
    mask = np.ascontiguousarray(mask)
    overlay = QImage(mask.data, cols, rows, cols * 4, QImage.Format_RGBA8888_Premultiplied).copy()
    out = QImage(size, QImage.Format_RGB32)
    out.fill(QColor(30, 30, 30))
    painter = QPainter(out)
    x, y = (size.width() - cols) // 2, (size.height() - rows) // 2
    painter.drawImage(x, y, checkerboard(QSize(cols, rows)))
    painter.drawImage(x, y, overlay)
    painter.end()
    return out


class ChannelButton(QToolButton):
    """A matte channel as a picture: checked = that part of the image is transparent."""

    def __init__(self, role: str, parent: Any) -> None:
        super().__init__(parent)
        self.role = role
        self.setCheckable(True)
        self.setToolButtonStyle(Qt.ToolButtonTextUnderIcon)
        self.setIconSize(THUMB)
        self.setText(matte.ROLE_LABELS[role])
        self.setCursor(Qt.PointingHandCursor)
        self.setStyleSheet("QToolButton:checked { border: 2px solid rgb(255, 64, 160); border-radius: 3px; }")

    def show_channel(self, image: QImage | None, layer: str, checked: bool) -> None:
        pixmap = QPixmap(THUMB)
        pixmap.fill(QColor(30, 30, 30))
        if image is not None:
            painter = QPainter(pixmap)
            fitted = image.scaled(THUMB, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            painter.drawImage((THUMB.width() - fitted.width()) // 2, (THUMB.height() - fitted.height()) // 2, fitted)
            painter.end()
            if checked:  # a checkerboard where it becomes transparent
                pixmap = QPixmap.fromImage(transparent_preview(fitted, THUMB))
        self.setIcon(QIcon(pixmap))
        self.setChecked(checked)
        what = f"{decode.layer_label(layer)} {matte.ROLE_LABELS[self.role].lower()}"
        self.setToolTip(f"The white of {what} is transparent (click to bring it back)" if checked
                        else f"Make the white of {what} transparent")


def image_pixel(ui: Any, item: Any, view: Any, pos: QPointF) -> tuple[str, int, int] | None:
    """(image node, x, y) of the image pixel under a viewport position, or None."""
    name = getattr(item, "node_name", None)
    if not name or not hasattr(item, "crop_rect") or ui.canvas.nodes.get(name, {}).get("type") != "image":
        return None
    local = item.mapFromScene(view.to_scene(pos))
    if not item.crop_rect().contains(local):
        return None
    return name, math.floor(local.x()), math.floor(local.y())


class MattePickTool(Tool):
    id = "exr.matte_pick"
    title = "Make Transparent"
    action_text = "Make Transparent (EXR)"
    icon = "pick"
    tooltip = "Click the parts of an EXR to make transparent (from its matte layers)"
    keywords = "matte transparent alpha backdrop remove background exr holdout"
    kind = "momentary"
    hidden = True  # started from the right-click menu or the EXR View section
    cursor = Qt.PointingHandCursor
    show_selection = False
    hint = "Click what should become transparent · Shift+click brings it back · Enter or Esc when done"

    def __init__(self, ui: Any) -> None:
        super().__init__(ui)
        self.api = ui.session.services.require("exr")
        # What the cursor is over: (node, layer, role, transparent already), or None.
        self.under: tuple[str, str, str, bool] | None = None

    def activate(self, **args: Any) -> None:
        self.under = None

    def deactivate(self) -> None:
        self.under = None
        self.app.update_views()

    def banner(self, view: Any) -> str | None:
        if self.under is None:
            return "Make transparent: hover the image to see a matte · click to remove it · Shift+click to bring it back"
        name, layer, role, already = self.under
        what = matte.describe(layer, [role])
        if already:
            return f"Transparent ({what}) · Shift+click to bring it back · Enter when done"
        return f"Click to make the highlighted part transparent ({what}) · Enter when done"

    # ---- Input ---------------------------------------------------------------------------

    def _current(self, name: str) -> tuple[str, frozenset[str]]:
        attrs = self.ui.session.scene.get_node(name).attrs
        roles = matte.removed(str(attrs.get("matte_channels", "") or ""), bool(attrs.get("matte_invert", False)))
        return str(attrs.get("matte_layer", "") or ""), roles or frozenset()

    def _track(self, e: PointerEvent) -> None:
        restore = bool(e.modifiers & Qt.ShiftModifier)
        found = None
        under = image_pixel(self.ui, e.item, e.view, QPointF(e.pos))
        if under is not None:
            name, x, y = under
            node = self.ui.session.scene.get_node(name)
            source = self.api.source(node)
            info = self.api.info(node) if source is not None else None
            if info is not None:
                layer_now, roles_now = self._current(name)
                picked = matte.pick(source, info, x, y, layer_now or None, roles_now, restore)
                if picked is not None:
                    layer, role = picked
                    found = (name, layer, role, layer == layer_now and role in roles_now)
        if found != self.under:
            self.under = found
            self.app.update_views()

    def hover(self, e: PointerEvent) -> None:
        self._track(e)

    def pointer(self, e: PointerEvent) -> str | None:
        if e.kind == "press" and e.button == Qt.LeftButton:
            self._track(e)
            restore = bool(e.modifiers & Qt.ShiftModifier)
            if self.under is None:
                self.ui.status("Nothing to make transparent here: the matte layers are empty at this pixel")
                return HANDLED
            name, layer, role, already = self.under
            if restore and not already:
                self.ui.status(f"{matte.describe(layer, [role])} isn't transparent")
                return HANDLED
            self.app.run_command("exr.toggle_transparent", name, layer, role, not restore)
            self.under = (name, layer, role, not restore)
            self.app.update_views()
            return HANDLED
        if e.kind in ("move", "release", "double"):
            return HANDLED if e.button == Qt.LeftButton or e.kind == "move" else None
        return None

    def key(self, e: Any) -> str | None:
        if e.kind == "press" and e.key in (Qt.Key_Return, Qt.Key_Enter):
            self.app.tools.activate(self.app.tools.default_id)
            return HANDLED
        return None

    # ---- Drawing ---------------------------------------------------------------------------

    def paint_overlay(self, view: Any, painter: QPainter) -> None:
        if self.under is None:
            return
        name, layer, role, already = self.under
        item = self.ui.canvas.item(name)
        node = self.ui.session.scene.get_node(name) if self.ui.session.scene.has(name) else None
        if item is None or node is None:
            return
        source = self.api.source(node)
        info = self.api.info(node) if source is not None else None
        if info is None:
            return
        image = channel_image(source, info, layer, role, PREVIEW_MAX, RESTORE_TINT if already else REMOVE_TINT)
        if image is None:
            return
        full = item.full_rect()
        st = item.sceneTransform()
        corners = [view.to_viewport(st.map(p)) for p in (full.topLeft(), full.topRight(), full.bottomRight(),
                                                          full.bottomLeft())]
        target = QPolygonF([QPointF(p) for p in corners])
        unit = QPolygonF([QPointF(0, 0), QPointF(image.width(), 0), QPointF(image.width(), image.height()),
                          QPointF(0, image.height())])
        transform = QTransform()
        if not QTransform.quadToQuad(unit, target, transform):
            return
        crop = item.crop_rect()
        sx, sy = image.width() / max(1e-6, full.width()), image.height() / max(1e-6, full.height())
        clip = QRectF((crop.x() - full.x()) * sx, (crop.y() - full.y()) * sy, crop.width() * sx, crop.height() * sy)
        painter.save()
        painter.setTransform(transform, True)
        painter.setClipRect(clip)
        painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
        painter.drawImage(0, 0, image)
        painter.restore()

