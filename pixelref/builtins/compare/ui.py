"""Qt side of the Compare Viewer: canvas item rendering, wipe math, difference composite, and interactive controls."""

from __future__ import annotations

import math
from typing import Any

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QFontMetrics,
    QImage,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QPolygonF,
)
from PySide6.QtWidgets import QGraphicsItem

from pixelref.plugin_api import crop as crop_geom
from pixelref.plugin_api.contracts import PaletteButton
from pixelref.plugin_api.ui import HANDLED, InputHandler, NodeItemMixin, PointerEvent, theme, widgets as w
from . import COMPARE_TYPE_NAME, frame_size, input_sizes

BLEND_COMPOSITION = {
    "normal": QPainter.CompositionMode_SourceOver,
    "multiply": QPainter.CompositionMode_Multiply,
    "screen": QPainter.CompositionMode_Screen,
    "overlay": QPainter.CompositionMode_Overlay,
    "add": QPainter.CompositionMode_Plus,
    "difference": QPainter.CompositionMode_Difference,
    "darken": QPainter.CompositionMode_Darken,
    "lighten": QPainter.CompositionMode_Lighten,
}
DIVIDER_WIDTH = 2.0
MAX_COMPOSITE_PIXELS = 16_000_000  # offscreen composite cap, so zooming in can't exhaust memory
BACKGROUND = QColor(20, 21, 24)
# One input drawn into a composite: pixmap, source crop, where it lands, how it blends, opacity.
Layer = tuple[QPixmap, "QRectF | None", QRectF, QPainter.CompositionMode, float]


def _painter_scale(painter: QPainter) -> float:
    """Device pixels per local unit for what the painter is drawing (zoom x screen DPR)."""
    t = painter.worldTransform()
    scale = math.sqrt(abs(t.m11() * t.m22() - t.m12() * t.m21())) or 1.0
    device = painter.device()
    ratio = float(device.devicePixelRatioF()) if device is not None else 1.0
    return scale * max(ratio, 1.0)


def composite_image(rect: QRectF, layers: list[Layer], scale: float) -> QImage:
    """Draw the layers, in order and each with its own blend mode, into a transparent image of `rect`.

    The image has `scale` pixels per local unit, lowered to no finer than the sharpest input
    (more pixels than the sources hold add nothing) and to MAX_COMPOSITE_PIXELS.
    Areas no layer covers stay transparent, so the caller's frame background shows there.
    """
    native = 0.0
    for pix, crop, dest, _mode, _opacity in layers:
        src_w = crop.width() if crop is not None else pix.width()
        if dest.width() > 0:
            native = max(native, src_w / dest.width())
    scale = min(scale, native) if native > 0 else scale
    area = rect.width() * rect.height() * scale * scale
    if area > MAX_COMPOSITE_PIXELS:
        scale *= math.sqrt(MAX_COMPOSITE_PIXELS / area)
    w_px = max(1, int(math.ceil(rect.width() * scale)))
    h_px = max(1, int(math.ceil(rect.height() * scale)))
    sx, sy = w_px / max(rect.width(), 1e-6), h_px / max(rect.height(), 1e-6)

    image = QImage(w_px, h_px, QImage.Format_ARGB32_Premultiplied)
    image.fill(Qt.transparent)
    p = QPainter(image)
    p.setRenderHint(QPainter.SmoothPixmapTransform, True)
    for pix, crop, dest, mode, opacity in layers:
        target = QRectF((dest.left() - rect.left()) * sx, (dest.top() - rect.top()) * sy,
                        dest.width() * sx, dest.height() * sy)
        p.setCompositionMode(mode)
        p.setOpacity(max(0.0, min(1.0, opacity)))
        p.drawPixmap(target, pix, crop if crop is not None else QRectF(pix.rect()))
    p.end()
    return image


def calculate_wipe_geometry(rect: QRectF, wipe_pos: float, wipe_angle_deg: float) -> tuple[QPainterPath, QPointF, QPointF, QPointF]:
    """Calculate clip path for Image B, divider line endpoints, and center handle position."""
    w = rect.width()
    h = rect.height()
    cx = rect.center().x()
    cy = rect.center().y()

    rad = math.radians(wipe_angle_deg)
    nx = math.cos(rad)
    ny = math.sin(rad)
    dx = -math.sin(rad)
    dy = math.cos(rad)

    proj = abs(w * nx) + abs(h * ny)
    dist = (wipe_pos - 0.5) * proj

    px = cx + dist * nx
    py = cy + dist * ny
    center_pt = QPointF(px, py)

    span = math.hypot(w, h) * 2.5
    p1 = QPointF(px - dx * span, py - dy * span)
    p2 = QPointF(px + dx * span, py + dy * span)

    # Polygon encompassing the B half
    p3 = QPointF(p2.x() + nx * span, p2.y() + ny * span)
    p4 = QPointF(p1.x() + nx * span, p1.y() + ny * span)

    poly_path = QPainterPath()
    poly_path.addPolygon(QPolygonF([p1, p2, p3, p4]))
    poly_path.closeSubpath()

    rect_path = QPainterPath()
    rect_path.addRect(rect)
    clipped_b = poly_path.intersected(rect_path)

    return clipped_b, p1, p2, center_pt


class CompareViewerItem(NodeItemMixin, QGraphicsItem):
    """Draws an A/B image comparison node with wipe, difference, mix, and toggle modes."""

    def __init__(self, node_name: str, session: Any, canvas: Any) -> None:
        super().__init__()
        self._init_node(node_name, COMPARE_TYPE_NAME, None)
        self.setFlag(QGraphicsItem.ItemIsSelectable, True)
        self.setFlag(QGraphicsItem.ItemIsMovable, True)
        self.setFlag(QGraphicsItem.ItemSendsGeometryChanges, True)
        self.session = session
        self.canvas = canvas
        self.attrs: dict[str, Any] = {}

    def apply_attrs(self, attrs: dict[str, Any]) -> None:
        self.prepareGeometryChange()
        self.attrs = dict(attrs)
        self.update()

    def itemChange(self, change: Any, value: Any) -> Any:  # noqa: N802
        if change == QGraphicsItem.ItemPositionHasChanged:
            self._notify_moved()
        return super().itemChange(change, value)

    def _get_image_data(self, ref_id: str) -> tuple[QPixmap | None, QRectF | None]:
        if not ref_id:
            return None, None
        name = self.session.scene.name_of_id(ref_id)
        if not name:
            return None, None

        # Check canvas items for an already instantiated item
        item = self.canvas.items.get(name)
        if item is not None and hasattr(item, "pixmap"):
            pix = item.pixmap()
            if pix and not pix.isNull():
                crop = getattr(item, "_crop", None)
                return pix, crop

        # Fallback to resolving directly from node
        try:
            node = self.session.scene.get_node(name)
        except Exception:
            return None, None

        # Through the image cache: the same decode (colour management, EXRs…) as on the board.
        cache = self.session.services.get("image_cache")
        if cache is not None and node.node_type == "image":
            pix, _key = cache.load(cache.color_attrs(name, node.attrs))
            if pix is not None and not pix.isNull():
                box = crop_geom.crop_bounds(node.attrs.get("crop"))
                return pix, (QRectF(*box) if box else None)

        asset_id = str(node.attrs.get("asset", "") or "")
        if asset_id:
            asset = self.session.scene.get_asset(asset_id)
            if asset is not None:
                pix = QPixmap()
                pix.loadFromData(asset.data)
                box = crop_geom.crop_bounds(node.attrs.get("crop"))
                crop_rect = QRectF(*box) if box else None
                return pix, crop_rect

        path = str(node.attrs.get("path", "") or "")
        if path:
            resolved = self.session.resolve_path(path)
            pix = QPixmap(str(resolved))
            if not pix.isNull():
                box = crop_geom.crop_bounds(node.attrs.get("crop"))
                crop_rect = QRectF(*box) if box else None
                return pix, crop_rect

        return None, None

    def content_rect(self) -> QRectF:
        w, h = frame_size(input_sizes(self.session, self.attrs), str(self.attrs.get("fit_mode", "fit")))
        return QRectF(0.0, 0.0, w, h)

    def boundingRect(self) -> QRectF:  # noqa: N802
        return self.content_rect().adjusted(-20.0, -20.0, 20.0, 20.0)

    def shape(self) -> QPainterPath:
        path = QPainterPath()
        path.addRect(self.content_rect())
        return path

    def pill_rect(self) -> QRectF:
        """Top-right toggle pill [ A | B ] (compact)."""
        rect = self.content_rect()
        return QRectF(rect.right() - 58.0, rect.top() + 8.0, 50.0, 20.0)

    def _place_image(self, frame_rect: QRectF, pix: QPixmap, crop: QRectF | None,
                     offset: tuple[float, float] = (0.0, 0.0)) -> QRectF:
        """Where an input image is drawn inside the frame, per fit_mode (centered)."""
        src_w = float(crop.width() if crop is not None else pix.width())
        src_h = float(crop.height() if crop is not None else pix.height())
        fit_mode = self.attrs.get("fit_mode", "fit")
        ox, oy = offset

        if src_w <= 0 or src_h <= 0:
            return frame_rect

        if fit_mode == "stretch":
            return frame_rect.translated(ox, oy)

        if fit_mode == "one_to_one":
            return QRectF(
                frame_rect.center().x() - src_w / 2.0 + ox,
                frame_rect.center().y() - src_h / 2.0 + oy,
                src_w, src_h,
            )

        scale_w = frame_rect.width() / src_w
        scale_h = frame_rect.height() / src_h
        scale = min(scale_w, scale_h) if fit_mode == "fit" else max(scale_w, scale_h)

        final_w = src_w * scale
        final_h = src_h * scale
        return QRectF(
            frame_rect.center().x() - final_w / 2.0 + ox,
            frame_rect.center().y() - final_h / 2.0 + oy,
            final_w, final_h,
        )

    def paint_content(self, painter: QPainter, _option: Any, _widget: Any = None) -> None:
        rect = self.content_rect()
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setRenderHint(QPainter.SmoothPixmapTransform, True)

        pix_a, crop_a = self._get_image_data(str(self.attrs.get("input_a", "") or ""))
        pix_b, crop_b = self._get_image_data(str(self.attrs.get("input_b", "") or ""))

        # If neither input is connected, show an informative placeholder card
        if pix_a is None and pix_b is None:
            self._paint_placeholder(painter, rect)
            return

        # Frame background
        painter.fillRect(rect, BACKGROUND)

        # Both images are placed in the shared frame the same way; only B gets the manual offset.
        off_b = self.attrs.get("offset_b", [0.0, 0.0])
        rect_a = self._place_image(rect, pix_a, crop_a) if pix_a is not None else rect
        rect_b = (self._place_image(rect, pix_b, crop_b, (float(off_b[0]), float(off_b[1])))
                  if pix_b is not None else rect)

        # Nothing (1:1, fill, offsets) may spill outside the frame.
        painter.save()
        frame_clip = QPainterPath()
        frame_clip.addRect(rect)
        painter.setClipPath(frame_clip)

        def draw_img(p: QPainter, pix: QPixmap, crop: QRectF | None, dest: QRectF) -> None:
            src = crop if crop is not None else QRectF(pix.rect())
            p.drawPixmap(dest, pix, src)

        mode = self.attrs.get("mode", "wipe")

        if mode == "wipe":
            # 1. Base Image A
            if pix_a is not None:
                draw_img(painter, pix_a, crop_a, rect_a)

            # 2. Clipped Image B
            wipe_pos = max(0.0, min(1.0, float(self.attrs.get("wipe_pos", 0.5))))
            wipe_angle = float(self.attrs.get("wipe_angle", 0.0))
            clip_b, p1, p2, center_handle = calculate_wipe_geometry(rect, wipe_pos, wipe_angle)

            if pix_b is not None:
                painter.save()
                painter.setClipPath(clip_b, Qt.IntersectClip)
                painter.fillRect(rect, BACKGROUND)  # hide A where B's letterbox is empty
                draw_img(painter, pix_b, crop_b, rect_b)
                painter.restore()

            # 3. Divider Line
            div_col = w.color_from(self.attrs.get("divider_color", [255, 255, 255]))
            painter.setPen(QPen(div_col, DIVIDER_WIDTH))
            painter.drawLine(p1, p2)

        elif mode == "overlay":
            # B is blended onto A offscreen, so the blend sees only the two images (not the canvas).
            blend = str(self.attrs.get("blend_mode", "normal"))
            b_opacity = max(0.0, min(1.0, float(self.attrs.get("b_opacity", 1.0))))
            layers: list[Layer] = []
            if pix_a is not None:
                layers.append((pix_a, crop_a, rect_a, QPainter.CompositionMode_SourceOver, 1.0))
            if pix_b is not None:
                b_mode = BLEND_COMPOSITION.get(blend, QPainter.CompositionMode_SourceOver)
                layers.append((pix_b, crop_b, rect_b, b_mode, b_opacity))
            image = composite_image(rect, layers, _painter_scale(painter))

            badge = f"{blend.capitalize()} {int(round(b_opacity * 100))}%"
            gain = int(max(1.0, min(10.0, float(self.attrs.get("gain", 1.0)))))
            if blend == "difference" and gain > 1:
                # Brighten faint differences by adding the image onto itself.
                once = image.copy()
                p_gain = QPainter(image)
                p_gain.setCompositionMode(QPainter.CompositionMode_Plus)
                for _ in range(gain - 1):
                    p_gain.drawImage(0, 0, once)
                p_gain.end()
                badge += f" ×{gain}"

            painter.drawImage(rect, image)
            self._draw_mode_badge(painter, rect, badge)

        elif mode == "toggle":
            active = self.attrs.get("active_input", "a")
            if active == "b" and pix_b is not None:
                draw_img(painter, pix_b, crop_b, rect_b)
            elif pix_a is not None:
                draw_img(painter, pix_a, crop_a, rect_a)

        painter.restore()  # frame clip

        # Handle drawn unclipped so it stays whole at the frame's edges
        if mode == "wipe":
            self._draw_wipe_handle(painter, center_handle, div_col)

        # Draw compact [ A | B ] toggle pill in top-right corner only in toggle mode
        if mode == "toggle":
            self._draw_toggle_pill(painter)

        # Outer border
        painter.setPen(QPen(QColor(60, 64, 76, 160), 1.0))
        painter.setBrush(Qt.NoBrush)
        painter.drawRect(rect)

    def _draw_wipe_handle(self, painter: QPainter, pos: QPointF, color: QColor) -> None:
        """Draw circular grab handle with arrows ◀ ▶."""
        painter.save()
        radius = 13.0
        # Shadow / outer disc
        painter.setPen(QPen(color, 2.0))
        painter.setBrush(QBrush(QColor(24, 26, 32, 230)))
        painter.drawEllipse(pos, radius, radius)

        # Arrows indicator
        painter.setPen(QPen(color, 1.8, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        # Left arrow <
        painter.drawLine(QPointF(pos.x() - 2.5, pos.y()), QPointF(pos.x() - 6.5, pos.y() - 3.5))
        painter.drawLine(QPointF(pos.x() - 2.5, pos.y()), QPointF(pos.x() - 6.5, pos.y() + 3.5))
        # Right arrow >
        painter.drawLine(QPointF(pos.x() + 2.5, pos.y()), QPointF(pos.x() + 6.5, pos.y() - 3.5))
        painter.drawLine(QPointF(pos.x() + 2.5, pos.y()), QPointF(pos.x() + 6.5, pos.y() + 3.5))
        painter.restore()

    def _draw_mode_badge(self, painter: QPainter, rect: QRectF, text: str) -> None:
        """Draw mode tag in top-left corner."""
        painter.save()
        font = QFont("sans-serif", 9, QFont.Bold)
        painter.setFont(font)
        text_w = QFontMetrics(font).horizontalAdvance(text)
        badge_rect = QRectF(rect.left() + 10.0, rect.top() + 10.0, max(95.0, text_w + 20.0), 24.0)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(20, 24, 30, 200))
        painter.drawRoundedRect(badge_rect, 4.0, 4.0)

        painter.setPen(QPen(QColor("#70b0ff")))
        painter.drawText(badge_rect, Qt.AlignCenter, text)
        painter.restore()

    def _draw_toggle_pill(self, painter: QPainter) -> None:
        """Draw compact interactive [ A | B ] toggle pill in top-right corner."""
        painter.save()
        pill = self.pill_rect()
        active = self.attrs.get("active_input", "a")

        # Container pill
        painter.setPen(QPen(QColor(70, 75, 90, 180), 1.0))
        painter.setBrush(QColor(18, 20, 25, 220))
        painter.drawRoundedRect(pill, 3.0, 3.0)

        half_w = pill.width() / 2.0
        rect_a = QRectF(pill.left(), pill.top(), half_w, pill.height())
        rect_b = QRectF(pill.left() + half_w, pill.top(), half_w, pill.height())

        font = QFont("sans-serif", 8, QFont.Bold)
        painter.setFont(font)

        if active == "a":
            # A lit up
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor("#3a82f7"))
            painter.drawRoundedRect(rect_a.adjusted(1, 1, 0, -1), 2.5, 2.5)
            painter.setPen(QColor("#ffffff"))
            painter.drawText(rect_a, Qt.AlignCenter, "A")
            painter.setPen(QColor(140, 145, 160))
            painter.drawText(rect_b, Qt.AlignCenter, "B")
        else:
            # B lit up
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor("#f59e0b"))
            painter.drawRoundedRect(rect_b.adjusted(0, 1, -1, -1), 2.5, 2.5)
            painter.setPen(QColor(140, 145, 160))
            painter.drawText(rect_a, Qt.AlignCenter, "A")
            painter.setPen(QColor("#ffffff"))
            painter.drawText(rect_b, Qt.AlignCenter, "B")

        painter.restore()

    def _paint_placeholder(self, painter: QPainter, rect: QRectF) -> None:
        """Placeholder card when no images are connected."""
        painter.fillRect(rect, QColor(26, 28, 34))
        painter.setPen(QPen(QColor(80, 85, 100), 1.5, Qt.DashLine))
        painter.setBrush(Qt.NoBrush)
        painter.drawRoundedRect(rect.adjusted(6, 6, -6, -6), 6.0, 6.0)

        # A/B icon disc
        cx, cy = rect.center().x(), rect.center().y()
        disc_rect = QRectF(cx - 28, cy - 48, 56, 56)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(42, 48, 62))
        painter.drawEllipse(disc_rect)

        font_large = QFont("sans-serif", 13, QFont.Bold)
        painter.setFont(font_large)
        painter.setPen(QColor(110, 180, 255))
        painter.drawText(disc_rect, Qt.AlignCenter, "A | B")

        # Title
        font_title = QFont("sans-serif", 11, QFont.Bold)
        painter.setFont(font_title)
        painter.setPen(QColor(220, 225, 235))
        painter.drawText(QRectF(rect.left(), cy + 18, rect.width(), 24), Qt.AlignCenter, "Compare Viewer")

        # Subtitle
        font_sub = QFont("sans-serif", 9)
        painter.setFont(font_sub)
        painter.setPen(QColor(140, 145, 160))
        painter.drawText(
            QRectF(rect.left() + 20, cy + 44, rect.width() - 40, 40),
            Qt.AlignCenter | Qt.TextWordWrap,
            "Select 2 images and press Ctrl+Alt+B\nor set Input A & Input B in the Inspector",
        )


class CompareWipeGrabber(InputHandler):
    """Interactive drag handle for the wipe divider line, A/B pill toggles, and hotkeys."""

    HANDLE_REACH = 16.0  # px radius for handle hit test

    def __init__(self, ui: Any) -> None:
        self.ui = ui
        self.dragging: dict[str, Any] | None = None

    def _target_item_at(self, view: Any, e: PointerEvent) -> tuple[CompareViewerItem | None, QPointF | None]:
        for item in list(self.ui.canvas.items.values()):
            if isinstance(item, CompareViewerItem) and item.isVisible() and item.attrs.get("mode") == "wipe":
                rect = item.content_rect()
                wipe_pos = max(0.0, min(1.0, float(item.attrs.get("wipe_pos", 0.5))))
                wipe_angle = float(item.attrs.get("wipe_angle", 0.0))
                _clip, _p1, _p2, handle_pt = calculate_wipe_geometry(rect, wipe_pos, wipe_angle)

                # Distance in screen viewport pixels for consistent hit testing at any zoom
                scene_pt = item.sceneTransform().map(handle_pt)
                vp_pt = view.to_viewport(scene_pt)
                dist = math.hypot(e.pos.x() - vp_pt.x(), e.pos.y() - vp_pt.y())
                if dist <= self.HANDLE_REACH:
                    return item, handle_pt
        return None, None

    def _pill_target_at(self, e: PointerEvent) -> tuple[CompareViewerItem | None, str]:
        """Detect click on [ A | B ] toggle pill only when in toggle mode."""
        for item in list(self.ui.canvas.items.values()):
            if isinstance(item, CompareViewerItem) and item.isVisible() and item.attrs.get("mode") == "toggle":
                local_pos = item.mapFromScene(e.scene_pos)
                pill = item.pill_rect()
                if pill.contains(local_pos):
                    half_w = pill.width() / 2.0
                    return item, "a" if local_pos.x() <= pill.left() + half_w else "b"
        return None, ""

    def _align_target_at(self, e: PointerEvent) -> CompareViewerItem | None:
        """The topmost overlay viewer under the pointer (where Alt+drag lines B up on A)."""
        hits = [item for item in self.ui.canvas.items.values()
                if isinstance(item, CompareViewerItem) and item.isVisible()
                and item.attrs.get("mode") == "overlay"
                and item.content_rect().contains(item.mapFromScene(e.scene_pos))]
        return max(hits, key=lambda item: item.zValue(), default=None)

    def _drag_offset(self, e: PointerEvent) -> str:
        """Alt+drag: move Image B inside the viewer (Shift keeps it to one axis)."""
        drag = self.dragging
        item = drag["item"]
        if e.kind == "move":
            local = item.mapFromScene(e.scene_pos)
            dx = local.x() - drag["press_local"].x()
            dy = local.y() - drag["press_local"].y()
            if e.modifiers & Qt.ShiftModifier:
                if abs(dx) >= abs(dy):
                    dy = 0.0
                else:
                    dx = 0.0
            x0, y0 = drag["start_offset"]
            # Only the item's copy changes while dragging; the scene gets one command on release.
            item.attrs["offset_b"] = [round(x0 + dx, 2), round(y0 + dy, 2)]
            item.update()
        elif e.kind == "release":
            self.dragging = None
            final = [float(v) for v in item.attrs.get("offset_b", [0.0, 0.0])]
            if final != drag["start_offset"]:
                self.ui.session.run("set_attrs", item.node_name, {"offset_b": final})
        return HANDLED

    def _set_active_input(self, item: CompareViewerItem, choice: str) -> None:
        """Switch active input and trigger canvas update."""
        item.attrs["active_input"] = choice
        self.ui.session.scene.set_attr(item.node_name, "active_input", choice)
        item.update()

    def hover(self, e: PointerEvent) -> None:
        if self.dragging is not None:
            return

        if e.modifiers & Qt.AltModifier and self._align_target_at(e) is not None:
            e.cursor = Qt.SizeAllCursor
            return

        # Check pill hover
        item_pill, _ = self._pill_target_at(e)
        if item_pill is not None:
            e.cursor = Qt.PointingHandCursor
            return

        # Check wipe handle hover
        item, _pt = self._target_item_at(e.view, e)
        if item is not None:
            angle = float(item.attrs.get("wipe_angle", 0.0)) % 180.0
            if 45.0 <= angle <= 135.0:
                e.cursor = Qt.SplitVCursor
            else:
                e.cursor = Qt.SplitHCursor

    def pointer(self, e: PointerEvent) -> str | None:
        if e.kind == "press" and e.button == Qt.LeftButton:
            # 1. Check A/B pill click
            pill_item, choice = self._pill_target_at(e)
            if pill_item is not None:
                self._set_active_input(pill_item, choice)
                return HANDLED

            # 2. Alt+drag inside an overlay viewer lines B up on A
            if e.modifiers & Qt.AltModifier:
                align_item = self._align_target_at(e)
                if align_item is not None:
                    self.dragging = {
                        "kind": "offset",
                        "item": align_item,
                        "start_offset": [float(v) for v in align_item.attrs.get("offset_b", [0.0, 0.0])],
                        "press_local": align_item.mapFromScene(e.scene_pos),
                    }
                    return HANDLED

            # 3. Check wipe handle click
            item, handle_pt = self._target_item_at(e.view, e)
            if item is not None:
                self.dragging = {
                    "item": item,
                    "start_pos": float(item.attrs.get("wipe_pos", 0.5)),
                    "current_pos": float(item.attrs.get("wipe_pos", 0.5)),
                    "start_angle": float(item.attrs.get("wipe_angle", 0.0)),
                    "current_angle": float(item.attrs.get("wipe_angle", 0.0)),
                    "press_local": item.mapFromScene(e.scene_pos),
                }
                return HANDLED

            # 4. If in toggle mode, clicking inside viewer flips between A and B
            for cand in self.ui.canvas.items.values():
                if isinstance(cand, CompareViewerItem) and cand.attrs.get("mode") == "toggle":
                    local_pos = cand.mapFromScene(e.scene_pos)
                    if cand.content_rect().contains(local_pos):
                        cur = cand.attrs.get("active_input", "a")
                        nxt = "b" if cur == "a" else "a"
                        self._set_active_input(cand, nxt)
                        return HANDLED

        if self.dragging is None:
            return None
        if self.dragging.get("kind") == "offset":
            return self._drag_offset(e)

        item = self.dragging["item"]
        rect = item.content_rect()

        if e.kind == "move":
            local_pos = item.mapFromScene(e.scene_pos)
            w = rect.width()
            h = rect.height()
            if w <= 0 or h <= 0:
                return HANDLED

            if e.modifiers & Qt.ShiftModifier:
                # Rotate angle live with mouse position
                cx, cy = rect.center().x(), rect.center().y()
                angle = math.degrees(math.atan2(local_pos.y() - cy, local_pos.x() - cx))
                if e.modifiers & Qt.ControlModifier:
                    # Snap to nearest 15 degrees
                    angle = round(angle / 15.0) * 15.0
                angle_val = round(angle, 1)
                self.dragging["current_angle"] = angle_val
                item.attrs["wipe_angle"] = angle_val
                self.ui.session.scene.set_attr(item.node_name, "wipe_angle", angle_val)
            else:
                # Slide position along projection axis
                rad = math.radians(float(item.attrs.get("wipe_angle", 0.0)))
                nx, ny = math.cos(rad), math.sin(rad)
                proj = abs(w * nx) + abs(h * ny)
                delta_x = local_pos.x() - self.dragging["press_local"].x()
                delta_y = local_pos.y() - self.dragging["press_local"].y()
                delta_proj = delta_x * nx + delta_y * ny
                new_pos = max(0.0, min(1.0, self.dragging["start_pos"] + delta_proj / max(proj, 1.0)))
                if e.modifiers & Qt.ControlModifier:
                    # Snap to 25%, 50%, 75%
                    snaps = (0.0, 0.25, 0.5, 0.75, 1.0)
                    nearest = min(snaps, key=lambda s: abs(s - new_pos))
                    if abs(nearest - new_pos) < 0.05:
                        new_pos = nearest
                pos_val = round(new_pos, 4)
                self.dragging["current_pos"] = pos_val
                item.attrs["wipe_pos"] = pos_val
                self.ui.session.scene.set_attr(item.node_name, "wipe_pos", pos_val)

            item.update()
            return HANDLED

        if e.kind == "release":
            final_pos = self.dragging.get("current_pos", self.dragging["start_pos"])
            final_angle = self.dragging.get("current_angle", self.dragging["start_angle"])
            node_name = item.node_name
            self.dragging = None
            try:
                self.ui.session.run("set_attrs", node_name, {"wipe_pos": final_pos, "wipe_angle": final_angle})
            except Exception:
                pass
            return HANDLED

        return None


# The Inspector's Compare section: always-shown rows, then each mode's own rows.
SECTION_COMMON = ("mode",)  # after the A and B images, shown by name
SECTION_BY_MODE = {
    "wipe": ("wipe_pos", "wipe_angle", "divider_color"),
    "overlay": ("blend_mode", "b_opacity", "gain"),
    "toggle": ("active_input",),
}
SECTION_ALIGNMENT = ("fit_mode", "offset_b")


class CompareSection(w.InspectorSection):
    """Only the selected viewer's mode's settings (the generated Attributes list shows them all)."""

    def __init__(self, ui: Any, parent: Any) -> None:
        from PySide6.QtWidgets import QLabel, QPushButton

        super().__init__("compare", "Compare", parent)
        self.ui = ui
        self._name: str | None = None
        self._updating = False
        self.editors: dict[str, Any] = {}
        # The inputs are node ids underneath: show whose they are (they're set by Compare or Swap).
        self.inputs = {key: QLabel(self.body) for key in ("input_a", "input_b")}
        self.form.addRow("A", self.inputs["input_a"])
        self.form.addRow("B", self.inputs["input_b"])
        self.swap = QPushButton("Swap A ↔ B", self.body)
        self.swap.clicked.connect(self._swap)
        self.form.addRow("", self.swap)
        specs = self.specs = ui.session.types.attrs(COMPARE_TYPE_NAME)
        names = [*SECTION_COMMON, *(n for rows in SECTION_BY_MODE.values() for n in rows), *SECTION_ALIGNMENT]
        for name in names:
            spec = specs[name]
            editor = w.editor_for(spec, self.body)
            w.bind_edits(ui.app, editor, lambda value, n=name: self._commit(n, value), f"Set {spec.nice_name.lower()}")
            self.editors[name] = editor
            self.form.addRow(w.attr_label(ui.session, spec, editor, COMPARE_TYPE_NAME, False, self.body), editor)

    def _commit(self, name: str, value: Any) -> None:
        if not self._updating and self._name is not None:
            self.ui.app.run_command("set_attr", self._name, name, value)

    def _swap(self) -> None:
        if self._name is not None:
            self.ui.app.run_command("compare.swap_inputs", self._name)

    def refresh(self, info: Any) -> None:
        self._name = info.names[0]
        mode = info.attrs.get("mode", "wipe")
        scene = self.ui.session.scene
        for key, label in self.inputs.items():
            ref = str(info.attrs.get(key) or "")
            label.setText((scene.name_of_id(ref) if ref else None) or "—")
        self._updating = True
        try:
            for name, editor in self.editors.items():
                editor.write(info.attrs.get(name, self.specs[name].default))
        finally:
            self._updating = False
        for rows_mode, rows in SECTION_BY_MODE.items():
            for name in rows:
                shown = rows_mode == mode and (name != "gain" or info.attrs.get("blend_mode") == "difference")
                self.form.setRowVisible(self.editors[name], shown)
        # Moving B (offset_b) only means something where B lies on A.
        self.form.setRowVisible(self.editors["offset_b"], mode == "overlay")


def activate_compare_ui(ui: Any) -> None:
    from pixelref.plugin_api.contracts import InspectorSection

    session = ui.session
    canvas = ui.canvas

    def factory(_cv: Any, node: dict[str, Any]) -> CompareViewerItem:
        item = CompareViewerItem(node["name"], session, canvas)
        item.apply_attrs(node.get("attrs", {}))
        return item

    ui.node_ui(
        COMPARE_TYPE_NAME,
        factory=factory,
        label="Compare Viewer",
        icon="split_right",
        badge=("#70b0ff", "C"),
    )

    ui.contribute("inspector.sections", InspectorSection(
        key="compare", title="Compare", order=41,
        applies=lambda info: info.single and info.node.get("type") == COMPARE_TYPE_NAME,
        build=lambda parent, _inspector: CompareSection(ui, parent)))

    # Interactive handle grabber and shortcuts
    grabber = CompareWipeGrabber(ui)
    ui.input_handler(grabber, 605)

    # Palette & Menu Actions
    ui.action(
        "compare.compare_selected",
        "compare.compare_selected",
        "Compare Selected Images (A/B Wipe)",
        icon="split_right",
        keywords="compare wipe difference mix ab nuke natron",
        category="Tools",
    )
    ui.action(
        "compare.create",
        "compare.create",
        "Create Compare Viewer",
        icon="split_right",
        keywords="compare viewer ab wipe",
        category="Create",
    )
    ui.action(
        "compare.toggle_active",
        "compare.toggle_active",
        "Toggle A/B Active Input",
        icon="eye",
        keywords="toggle ab compare blink",
        category="Tools",
    )
    ui.action(
        "compare.swap_inputs",
        "compare.swap_inputs",
        "Swap Compare Inputs (A ↔ B)",
        icon="refresh",
        keywords="swap reverse compare ab",
        category="Tools",
    )

    # Shortcuts
    ui.bind("Ctrl+Alt+B", "compare.compare_selected", scope="canvas")
    ui.bind("\\", "compare.toggle_active", scope="canvas")

    # Context Menus
    ui.menu("canvas", "compare.compare_selected", path="Image", group="item", order=60, when="selection.count > 1")
    ui.menu("canvas", "compare.create", path="Add", group="add.layout", order=3, when="selection.count == 0")

    # Tool palette button
    ui.contribute("palette.buttons", PaletteButton("compare.compare_selected", "Compare", "split_right", order=35.0))
