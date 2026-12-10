"""Qt side of the colour picker."""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, QTimer, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPen
from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QVBoxLayout, QWidget

from pixelref.plugin_api import CommandError
from pixelref.plugin_api.ui import HANDLED, PointerEvent, Tool, cursor_pos_in, paint, theme
from pixelref.plugin_api.ui import widgets as w

LOUPE_PIXELS = 11  # sampled pixels per side (odd, so one is centred)
LOUPE_CELL = 9  # on-screen size of each magnified pixel


def rgb_text(color: QColor) -> str:
    return f"rgb({color.red()}, {color.green()}, {color.blue()})"


def hsv_text(color: QColor) -> str:
    """HSV in the usual units: hue in degrees, saturation and value in percent."""
    hue = max(0, color.hsvHue())  # -1 for greys
    return f"hsv({hue}, {round(color.hsvSaturationF() * 100)}%, {round(color.valueF() * 100)}%)"


COLOR_FORMATS = {"hex": lambda c: c.name().upper(), "rgb": rgb_text, "hsv": hsv_text}


def paint_loupe(painter: QPainter, image: QImage, pos: QPoint, width: int, height: int, color: QColor,
                source: str = "") -> None:
    """Magnifier next to ``pos``: enlarged pixels of ``image`` (a picture of the area
    ``width`` × ``height``, at its device pixel ratio), the centre one outlined, plus a
    swatch and hex/RGB/HSV readout of ``color`` and, under it, ``source`` (the image's stored
    value, see ``ColorApi.sample_text``)."""
    ratio = image.devicePixelRatio() or 1.0
    n, cell = LOUPE_PIXELS, LOUPE_CELL
    size = n * cell
    cx, cy = int(pos.x() * ratio), int(pos.y() * ratio)
    patch = image.copy(QRect(cx - n // 2, cy - n // 2, n, n))
    patch.setDevicePixelRatio(1.0)
    label = f"{color.name().upper()}   {rgb_text(color)}   {hsv_text(color)}"
    metrics = painter.fontMetrics()
    label_h = metrics.height() + 12
    panel_w = max(size, metrics.horizontalAdvance(label) + 40, metrics.horizontalAdvance(source) + 20)
    source_h = metrics.height() + 8 if source else 0
    # Keep the loupe on screen: flip to the other side of the cursor near edges.
    x, y = pos.x() + 22, pos.y() + 22
    if x + panel_w > width - 4:
        x = pos.x() - 22 - panel_w
    if y + size + label_h + source_h + 4 > height - 4:
        y = pos.y() - 22 - size - label_h - source_h - 4
    # A panel wider (or taller) than the room on either side must not be flipped off-screen.
    x, y = max(4, x), max(4, y)
    painter.save()
    painter.setRenderHint(QPainter.SmoothPixmapTransform, False)
    painter.setRenderHint(QPainter.Antialiasing, False)
    frame = QRectF(x, y, size, size)
    painter.fillRect(frame, QColor("#0d0e11"))
    painter.drawImage(frame, patch)
    painter.setPen(QPen(QColor(0, 0, 0, 45), 1))
    for i in range(1, n):
        painter.drawLine(QPointF(x + i * cell, y), QPointF(x + i * cell, y + size))
        painter.drawLine(QPointF(x, y + i * cell), QPointF(x + size, y + i * cell))
    centre = QRectF(x + (n // 2) * cell, y + (n // 2) * cell, cell, cell)
    painter.setBrush(Qt.NoBrush)
    painter.setPen(QPen(QColor("#000000"), 3))
    painter.drawRect(centre)
    painter.setPen(QPen(QColor("#ffffff"), 1))
    painter.drawRect(centre)
    painter.setRenderHint(QPainter.Antialiasing, True)
    painter.setPen(QPen(theme.ACCENT, 1.5))
    painter.drawRect(frame)
    pill = QRectF(x, y + size + 4, panel_w, label_h)
    painter.setPen(QPen(theme.ACCENT, 1.0))
    painter.setBrush(QColor(20, 24, 32, 235))
    painter.drawRoundedRect(pill, 5, 5)
    swatch = QRectF(pill.left() + 7, pill.top() + 5, label_h - 10, label_h - 10)
    painter.setPen(QPen(QColor("#ffffff"), 1))
    painter.setBrush(color)
    painter.drawRoundedRect(swatch, 3, 3)
    painter.setPen(theme.TEXT_LIGHT)
    painter.drawText(pill.adjusted(swatch.width() + 14, 0, -6, 0), Qt.AlignVCenter | Qt.AlignLeft, label)
    if source:
        line = QRectF(x, pill.bottom() + 2, panel_w, source_h)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(20, 24, 32, 215))
        painter.drawRoundedRect(line, 4, 4)
        painter.setPen(theme.TEXT_LIGHT)
        painter.drawText(line.adjusted(8, 0, -6, 0), Qt.AlignVCenter | Qt.AlignLeft, source)
    painter.restore()


class PickTool(Tool):
    id = "color_picker"
    title = "Pick"
    icon = "pick"
    tooltip = "Sample a color to the clipboard (I)"
    keywords = "eyedropper sample colour color picker"
    shortcuts = ("I",)
    action_text = "Color Picker"
    order = 50.0
    cursor = Qt.CrossCursor
    show_selection = False
    drawing_session = "continue"
    options_title = "Pick a color"
    hint = "Click to pick the color shown in the loupe · it becomes the brush color · Esc to cancel"
    SAMPLE_DELAY = 40  # ms of rest before the image's stored value under the cursor is read

    def __init__(self, ui: Any) -> None:
        super().__init__(ui)
        self.snapshots: dict[int, QImage] = {}
        self.pos: QPoint | None = None
        self.pos_view: Any = None
        self.panels: list[Any] = []
        self.return_to: str | None = None
        self._refresh = QTimer()
        self._refresh.setSingleShot(True)
        self._refresh.timeout.connect(self.refresh_snapshots)
        # The image pixel under the cursor (name, x, y) and its stored value (ocio.sample).
        self.under: tuple[str, int, int] | None = None
        self.sample: dict[str, Any] | None = None
        self.picked_sample: dict[str, Any] | None = None
        self._sampler = QTimer()
        self._sampler.setSingleShot(True)
        self._sampler.timeout.connect(self.read_sample)

    # ---- The image's own value under the cursor (colour management) ------------------------

    def image_pixel(self, item: Any, view: Any, pos: QPointF) -> tuple[str, int, int] | None:
        """(image node, x, y) of the image pixel under a viewport position, or None."""
        import math

        name = getattr(item, "node_name", None)
        if not name or not hasattr(item, "crop_rect"):
            return None
        if self.ui.canvas.nodes.get(name, {}).get("type") != "image":
            return None
        local = item.mapFromScene(view.to_scene(pos))
        if not item.crop_rect().contains(local):
            return None
        return name, math.floor(local.x()), math.floor(local.y())

    def track(self, under: tuple[str, int, int] | None) -> None:
        if under == self.under:
            return
        self.under = under
        if under is None:
            self.sample = None
            self._sampler.stop()
        else:
            self._sampler.start(self.SAMPLE_DELAY)

    def read_sample(self) -> None:
        color = self.ui.session.services.get("color")
        found = None
        if self.under is not None and color is not None and hasattr(color, "sample"):
            name, x, y = self.under
            scene = self.ui.session.scene
            if scene.has(name):
                try:
                    found = color.sample(scene.get_node(name), x, y)
                except Exception:  # noqa: BLE001  (a picker readout never gets in the way)
                    found = None
        self.sample = found
        self.update_live(self.color_at(self.pos_view, self.pos) if self.pos is not None and self.pos_view is not None
                         else None)
        if self.pos_view is not None:
            self.pos_view.viewport().update()

    def sample_text(self, found: dict[str, Any] | None = None) -> str:
        found = self.sample if found is None else found
        color = self.ui.session.services.get("color")
        if not found or color is None:
            return ""
        return color.sample_text(found)


    # ---- Snapshot of what the canvas shows -------------------------------------------------

    def refresh_snapshots(self) -> None:
        self.snapshots = {}
        for view in self.app.views.values():
            if view.isVisible():
                self.snapshots[id(view)] = view.grab_clean()
                view.viewport().update()
        if self.pos is not None and self.pos_view is not None:
            self.update_live(self.color_at(self.pos_view, self.pos))

    def schedule_refresh(self, *_args: Any) -> None:
        if self.app.tools.active is self:
            self._refresh.start(30)

    def color_at(self, view: Any, pos: QPoint) -> QColor:
        """Colour of the canvas pixel under a viewport position."""
        image = self.snapshots.get(id(view))
        if image is None or image.isNull():
            image = view.grab_clean(QRect(pos.x(), pos.y(), 1, 1))
            return image.pixelColor(0, 0) if not image.isNull() else QColor()
        ratio = image.devicePixelRatio() or 1.0
        x = min(max(0, int(pos.x() * ratio)), image.width() - 1)
        y = min(max(0, int(pos.y() * ratio)), image.height() - 1)
        return image.pixelColor(x, y)

    # ---- Lifecycle -----------------------------------------------------------------------

    def activate(self, **args: Any) -> None:
        previous = self.app.tools.previous_id
        self.return_to = previous if previous and previous != self.id else None
        self.refresh_snapshots()
        self.pos, self.pos_view = None, None
        for view in self.app.views.values():
            pos = cursor_pos_in(view)
            if pos is not None:
                self.pos, self.pos_view = pos, view
        self.refresh_panels()

    def deactivate(self) -> None:
        self.snapshots = {}
        self.pos = None
        self.pos_view = None
        self.track(None)

    def leave(self, view: Any) -> None:
        if self.pos_view is view:
            self.pos = None
            self.track(None)
            self.update_live(None)
            view.viewport().update()

    # ---- Input ---------------------------------------------------------------------------

    def hover(self, e: PointerEvent) -> None:
        self.pos = e.pos.toPoint()
        self.pos_view = e.view
        self.track(self.image_pixel(e.item, e.view, QPointF(e.pos)))
        self.update_live(self.color_at(e.view, self.pos))
        e.view.viewport().update()

    def pointer(self, e: PointerEvent) -> str | None:
        if e.kind == "press" and e.button == Qt.LeftButton:
            under = self.image_pixel(e.item, e.view, QPointF(e.pos))
            if under != self.under or self._sampler.isActive():
                self.under = under
                self.read_sample()
            self.picked(self.color_at(e.view, e.pos.toPoint()))
            return HANDLED
        if e.kind in ("move", "release", "double"):
            return HANDLED if e.button == Qt.LeftButton or e.kind == "move" else None
        return None

    def picked(self, color: QColor) -> None:
        if not color.isValid():
            return
        self.picked_sample = self.sample if self.app.tools.active is self else None
        source = self.sample_text(self.picked_sample)
        brush = self.ui.service("brush")
        hex_value = color.name().upper()
        QApplication.clipboard().setText(hex_value)
        brush.set_color(color)
        brush.add_recent(color)
        active = self.app.tools.active is self
        previous = self.app.tools.get(self.return_to) if active and self.return_to else None
        if previous is not None and getattr(previous, "uses_brush_color", False):
            # Straight back to drawing, now with the picked colour.
            self.app.tools.activate(previous.id)
            message = f"Picked {hex_value} · copied · {previous.title} now draws in this color"
        else:
            self.refresh_panels()
            target = brush.tool()
            owner = f"{target.title}'s color" if target is not None else "the brush color"
            message = f"Picked {hex_value} · copied · now {owner}"
        self.ui.toast(message, color)
        self.ui.status(f"{message}  ·  {rgb_text(color)}  ·  {hsv_text(color)}"
                       + (f"  ·  stored {source}" if source else ""))

    # ---- Painting ------------------------------------------------------------------------

    def banner(self, view: Any) -> str | None:
        return "◉  Pick a color · click to pick what's in the loupe — it becomes the brush color   —   Esc to cancel"

    def paint_overlay(self, view: Any, painter: QPainter) -> None:
        """Magnifier next to the cursor (see :func:`paint_loupe`)."""
        if not view.display.show_overlays:
            text = self.banner(view)
            if text:
                paint.paint_banner(painter, view.viewport().width(), text)
        pos, image = self.pos, self.snapshots.get(id(view))
        if pos is None or self.pos_view is not view or image is None or image.isNull():
            return
        viewport = view.viewport()
        paint_loupe(painter, image, pos, viewport.width(), viewport.height(), self.color_at(view, pos),
                    self.sample_text())

    # ---- Options panel ----------------------------------------------------------------------

    def options_panel(self, parent: QWidget) -> QWidget:
        panel = QWidget(parent)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        brush = self.ui.service("brush")
        panel.live_swatch = w.make_tool_button("", "Color under the cursor", parent=panel)
        panel.live_label = QLabel("Hover over the canvas…", panel)
        panel.live_label.setObjectName("hexLabel")
        layout.addWidget(w.hrow(panel, QLabel("Under cursor", panel), panel.live_swatch, panel.live_label))
        panel.live_detail = QLabel("", panel)
        panel.live_detail.setObjectName("pathLabel")
        layout.addWidget(panel.live_detail)
        panel.current_swatch = w.make_tool_button("", "Picked color (the brush color)", parent=panel)
        panel.current_label = QLabel("", panel)
        panel.current_label.setObjectName("hexLabel")
        layout.addWidget(w.hrow(panel, QLabel("Picked", panel), panel.current_swatch, panel.current_label))
        panel.current_detail = QLabel("", panel)
        panel.current_detail.setObjectName("pathLabel")
        panel.current_detail.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(panel.current_detail)
        panel.copy_buttons = {}
        for key, tip in (("hex", "Copy the hex code (#RRGGBB)"), ("rgb", "Copy as rgb(r, g, b)"),
                         ("hsv", "Copy as hsv(hue°, saturation %, value %)"),
                         ("float", "Copy the picked image pixel's stored value (r, g, b, in its own "
                                   "colour space: linear for EXR and HDR images)")):
            button = w.make_tool_button(key.upper(), tip, width=44, parent=panel)
            button.clicked.connect(lambda _checked=False, k=key: self.copy_color(k))
            panel.copy_buttons[key] = button
        panel.copy_btn = panel.copy_buttons["hex"]
        layout.addWidget(w.hrow(panel, QLabel("Copy", panel), *panel.copy_buttons.values(), None))
        panel.screen_btn = QPushButton("Pick from screen…", panel)
        panel.screen_btn.setObjectName("toolBtn")
        panel.screen_btn.setFocusPolicy(Qt.NoFocus)
        panel.screen_btn.setToolTip("Pick a color anywhere on your screens, outside pixelRef too (Ctrl+Alt+I)")
        panel.screen_btn.clicked.connect(lambda: self.app.run_command("color_picker.pick_screen"))
        layout.addWidget(panel.screen_btn)
        usage = QLabel("Click the canvas to pick. The color is copied and becomes the color of the drawing "
                       "tool you came from (each tool keeps its own).", panel)
        usage.setObjectName("pathLabel")
        usage.setWordWrap(True)
        layout.addWidget(usage)
        panel.apply_btn = QPushButton("Apply to selection", panel)
        panel.apply_btn.setObjectName("toolBtn")
        panel.apply_btn.setFocusPolicy(Qt.NoFocus)
        panel.apply_btn.clicked.connect(self.apply_to_selection)
        layout.addWidget(panel.apply_btn)
        panel.recent_row = brush.make_recent_row(panel)
        layout.addWidget(panel.recent_row)
        self.panels.append(panel)
        panel.destroyed.connect(lambda *_a, p=panel: p in self.panels and self.panels.remove(p))
        self.refresh_panels()
        return panel

    def colorable_selection(self) -> list[str]:
        session = self.ui.session
        return [n for n in session.selection.names if session.scene.has(n)
                and session.types.has_capability(session.scene.get_node(n).node_type, "colorable")]

    def refresh_panels(self, *_args: Any) -> None:
        brush = self.ui.service("brush")
        color = brush.color
        targets = self.colorable_selection()
        for panel in list(self.panels):
            try:
                w.swatch(panel.current_swatch, color)
                panel.current_label.setText(color.name().upper())
                source = self.sample_text(self.picked_sample)
                panel.current_detail.setText(f"{rgb_text(color)}   {hsv_text(color)}"
                                             + (f"\nStored: {source}" if source else ""))
                panel.copy_buttons["float"].setEnabled(self.picked_sample is not None)
                panel.apply_btn.setVisible(bool(targets))
                panel.apply_btn.setText(f"Apply {color.name().upper()} to selection ({len(targets)})")
            except RuntimeError:
                self.panels.remove(panel)

    def update_live(self, color: QColor | None) -> None:
        for panel in list(self.panels):
            try:
                if color is None or not color.isValid():
                    w.swatch(panel.live_swatch, QColor(0, 0, 0, 0))
                    panel.live_label.setText("Hover over the canvas…")
                    panel.live_detail.setText("")
                else:
                    w.swatch(panel.live_swatch, color)
                    panel.live_label.setText(color.name().upper())
                    source = self.sample_text()
                    panel.live_detail.setText(f"{rgb_text(color)}   {hsv_text(color)}"
                                              + (f"\nStored: {source}" if source else ""))
            except RuntimeError:
                self.panels.remove(panel)

    def copy_color(self, fmt: str = "hex") -> str:
        """Copy the picked colour as hex, rgb(…) or hsv(…)."""
        color = self.ui.service("brush").color
        if fmt == "float":
            if self.picked_sample is None:
                raise CommandError("Pick an image pixel first (its stored value is what Float copies)")
            text = ", ".join(f"{v:.6g}" for v in self.picked_sample["value"][:3])
            QApplication.clipboard().setText(text)
            self.ui.toast(f"Copied {text} ({self.picked_sample['space']})", color)
            return text
        text = COLOR_FORMATS[fmt](color)
        QApplication.clipboard().setText(text)
        self.ui.toast(f"Copied {text}", color)
        return text

    def apply_to_selection(self) -> None:
        brush = self.ui.service("brush")
        names = self.colorable_selection()
        if not names:
            return
        if self.app.run_command("color_picker.apply_color", brush.rgb(), names) is not None:
            self.ui.toast(f"Applied {brush.color.name().upper()} to {len(names)} item(s)", brush.color)


def activate_picker_ui(ui: Any) -> None:
    from .screen import ScreenPicker

    tool = PickTool(ui)
    ui.register_tool(tool)

    def screen_failed(message: str) -> None:
        ui.status(message)
        ui.toast(message)

    def screen_picked(color: QColor | None) -> None:
        if color is None:
            ui.status("Screen pick cancelled")
            tool.update_live(None)
        else:
            tool.picked(color)

    picker = ScreenPicker(screen_picked, tool.update_live, screen_failed)
    ui.track(picker.close)

    def pick_screen() -> bool:
        """Pick a colour anywhere on the screen, outside pixelRef too (Ctrl+Alt+I); Esc cancels."""
        if not picker.start():
            return False
        ui.status("Pick a color from the screen · click to pick · Esc to cancel")
        return True

    def copy_color(fmt: str = "hex") -> str:
        """Copy the picked colour as "hex" (#RRGGBB), "rgb" (rgb(r, g, b)), "hsv" (hsv(h, s%, v%)) or
        "float" (the picked image pixel's stored value in its own colour space, e.g. linear EXR values)."""
        if fmt not in COLOR_FORMATS and fmt != "float":
            raise CommandError(f"Unknown colour format '{fmt}' ({', '.join(COLOR_FORMATS)})")
        return tool.copy_color(fmt)

    ui.command("pick_screen", pick_screen, alias="pick_screen_color", undoable=False)
    ui.command("copy_color", copy_color, undoable=False)
    ui.action("color_picker.pick_screen", "color_picker.pick_screen", "Pick Color from Screen", icon="pick",
              keywords="eyedropper sample colour color screen desktop outside other app", category="Tools")
    ui.bind("Ctrl+Alt+I", "color_picker.pick_screen")
    ui.menu("canvas", "color_picker.pick_screen", path="Tools", group="tools", order=100,
            when="selection.count == 0")  # after the tool list
    ui.on_ui("camera.changed", tool.schedule_refresh)
    ui.on_ui("canvas.refreshed", tool.schedule_refresh)
    ui.on_ui("ui.selection_changed", tool.refresh_panels)
    ui.track(tool._refresh.stop)
    ui.track(tool._sampler.stop)
    brush = ui.service("brush")
    brush.changed.connect(tool.refresh_panels)
    ui.track(lambda: brush.changed.disconnect(tool.refresh_panels))
