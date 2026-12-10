"""Qt side of render areas: the frame item, its resize points, the Render Area tool, and the export.

On the board a render area draws a tinted frame with a title tab above its top-left corner
("Title · 1920 × 1080"). Only the tab and the border pick it, so clicks inside reach what it holds.
Off screen (exports, thumbnails) it draws only its background colour: that is what fills the
rendered image behind the contents.

Exporting renders the area and what it holds, nothing else on the board, into an image of exactly
its resolution. Image items pick the decoded level that matches the scale, so a large render gets
the source pixels.
"""

from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Any

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QImage, QPainter, QPainterPath, QPainterPathStroker, \
    QPen, QTransform
from PySide6.QtWidgets import QApplication, QFileDialog, QGraphicsItem, QHBoxLayout, QInputDialog, QPushButton

from pixelref.plugin_api import Attr, CommandError
from pixelref.plugin_api.contracts import InspectorSection, PaletteButton
from pixelref.plugin_api.ui import HANDLED, NodeItemMixin, PointerEvent, Tool, theme, view_for
from pixelref.plugin_api.ui import widgets as w

from . import DEFAULT_RESOLUTION, HORIZONTAL, ORIENTATIONS, PRESET_LABELS, PRESETS, RENDER_AREA, VERTICAL, \
    fit_aspect, orientation_of, preset_size, resolution
from .preview import AreaButtons, RenderPreview

CORNERS = ("tl", "tr", "br", "bl")
EDGES = ("tm", "mr", "bm", "ml")
OPPOSITE = {"tl": "br", "tr": "bl", "br": "tl", "bl": "tr", "tm": "bm", "bm": "tm", "ml": "mr", "mr": "ml"}
MIN_HIT = 10.0  # border pick width (board units)
TAB_FACTOR = 1.6  # tab height = title size × this
SNAP_MARGIN_PX = 4.0
FORMATS = "PNG (*.png);;JPEG (*.jpg *.jpeg);;TIFF (*.tif *.tiff)"
OPAQUE_SUFFIXES = (".jpg", ".jpeg")
LAST_DIR = "last_dir"


def local_handle_points(r: QRectF) -> dict[str, QPointF]:
    cx, cy = r.center().x(), r.center().y()
    return {"tl": r.topLeft(), "tr": r.topRight(), "br": r.bottomRight(), "bl": r.bottomLeft(),
            "tm": QPointF(cx, r.top()), "bm": QPointF(cx, r.bottom()), "ml": QPointF(r.left(), cy),
            "mr": QPointF(r.right(), cy)}


# ---- The item ------------------------------------------------------------------------------------


class RenderAreaItem(NodeItemMixin, QGraphicsItem):
    """A frame with a title tab. What it holds are child items drawn above it."""

    in_exports = False  # "Export as Image" leaves the frame out (its own export draws the background)

    def __init__(self, node_name: str) -> None:
        super().__init__()
        self._init_node(node_name, RENDER_AREA, None)
        self._size = QPointF(*DEFAULT_RESOLUTION)
        self.title = "Render"
        self.title_size = 24.0
        self.color = QColor(230, 120, 70)
        self.fill_opacity = 0.18
        self.background = QColor(24, 24, 24)
        self.transparent = False
        self.px_size = DEFAULT_RESOLUTION
        self.setFlag(QGraphicsItem.ItemIsSelectable, True)
        self.setFlag(QGraphicsItem.ItemIsMovable, True)
        self.setFlag(QGraphicsItem.ItemSendsGeometryChanges, True)

    def apply_attrs(self, attrs: dict[str, Any]) -> None:
        self.prepareGeometryChange()
        size = attrs.get("size", DEFAULT_RESOLUTION)
        self._size = QPointF(max(1.0, float(size[0])), max(1.0, float(size[1])))
        self.title = str(attrs.get("title", "Render"))
        self.title_size = max(4.0, float(attrs.get("title_size", 24.0)))
        self.color = w.color_from(attrs.get("color", [230, 120, 70]))
        self.fill_opacity = max(0.0, min(1.0, float(attrs.get("fill_opacity", 0.18))))
        self.background = w.color_from(attrs.get("background", [24, 24, 24]))
        self.transparent = bool(attrs.get("transparent", False))
        self.px_size = resolution(attrs)
        self.update()

    @property
    def aspect(self) -> float:
        return self.px_size[0] / self.px_size[1]

    def label(self) -> str:
        size = f"{self.px_size[0]} × {self.px_size[1]}"
        return f"{self.title}  ·  {size}" if self.title else size

    # ---- Geometry -------------------------------------------------------------------------

    def content_rect(self) -> QRectF:
        return QRectF(0.0, 0.0, self._size.x(), self._size.y())

    def _tab_font(self) -> QFont:
        font = QFont()
        font.setPixelSize(max(1, int(round(self.title_size))))
        font.setBold(True)
        return font

    def tab_rect(self) -> QRectF:
        """The title tab, above the frame's top-left corner (never wider than the frame)."""
        height = self.title_size * TAB_FACTOR
        width = QFontMetricsF(self._tab_font()).horizontalAdvance(self.label()) + self.title_size * 1.2
        return QRectF(0.0, -height, min(width, self._size.x()), height)

    def boundingRect(self) -> QRectF:
        pad = MIN_HIT / 2.0 + 1.0
        return self.content_rect().united(self.tab_rect()).adjusted(-pad, -pad, pad, pad)

    def shape(self) -> QPainterPath:
        """The tab and the border: the body lets clicks through to the contents."""
        border = QPainterPath()
        border.addRect(self.content_rect())
        stroker = QPainterPathStroker()
        stroker.setWidth(MIN_HIT)
        path = stroker.createStroke(border)
        path.addRect(self.tab_rect())
        return path

    def set_rect_size(self, width: float, height: float) -> None:
        self.prepareGeometryChange()
        self._size = QPointF(max(1.0, float(width)), max(1.0, float(height)))
        self.update()
        self._notify_moved()

    def commit_values(self) -> dict[str, Any]:
        values = self.transform_attrs()
        values["size"] = [round(self._size.x(), 3), round(self._size.y(), 3)]
        return values

    def itemChange(self, change, value):  # noqa: ANN001
        if change == QGraphicsItem.ItemPositionHasChanged:
            self._notify_moved()
        return super().itemChange(change, value)

    # ---- Painting -------------------------------------------------------------------------

    def paint_content(self, painter: QPainter, option, widget=None) -> None:  # noqa: ANN001
        rect = self.content_rect()
        if view_for(widget) is None:
            # Exports and thumbnails: the render's background only, no frame.
            if not self.transparent:
                painter.fillRect(rect, self.background)
            return
        painter.setRenderHint(QPainter.Antialiasing, True)
        if not self.transparent:
            painter.fillRect(rect, self.background)
        tint = QColor(self.color)
        tint.setAlphaF(self.fill_opacity * (0.35 if not self.transparent else 1.0))
        painter.fillRect(rect, tint)
        edge = QColor(self.color)
        edge.setAlpha(220)
        pen = QPen(edge, 2.0)
        pen.setCosmetic(True)
        painter.setPen(pen)
        painter.setBrush(Qt.NoBrush)
        painter.drawRect(rect)
        tab = self.tab_rect()
        path = QPainterPath()
        radius = tab.height() / 4.0
        path.addRoundedRect(tab.adjusted(0.0, 0.0, 0.0, radius), radius, radius)
        clip = QPainterPath()
        clip.addRect(tab)
        painter.setPen(Qt.NoPen)
        painter.setBrush(self.color)
        painter.drawPath(path.intersected(clip))
        font = self._tab_font()
        painter.setFont(font)
        painter.setPen(QColor(20, 24, 32) if self.color.lightnessF() > 0.6 else QColor(255, 255, 255))
        pad = self.title_size * 0.6
        text_rect = tab.adjusted(pad, 0.0, -pad, 0.0)
        elided = QFontMetricsF(font).elidedText(self.label(), Qt.ElideRight, max(1.0, text_rect.width()))
        painter.drawText(text_rect, Qt.AlignVCenter | Qt.AlignLeft, elided)


# ---- Resize points ---------------------------------------------------------------------------


class RenderAreaHandles:
    """Corners and edges resize the frame in its resolution's shape (Alt: from the centre).
    Its contents stay where they are on the board."""

    node_type = RENDER_AREA
    labels = {"render_area_resize": "Resize render area"}

    def build(self, gizmo: Any, view: Any, item: Any, g: dict[str, Any]) -> None:
        st = item.sceneTransform()
        for name, point in local_handle_points(item.content_rect()).items():
            g["handles_vp"][name] = view.to_viewport(st.map(point))
        return None

    def hit(self, gizmo: Any, view: Any, g: dict[str, Any], pos: QPointF) -> str | None:
        for name in CORNERS + EDGES:
            point = g["handles_vp"].get(name)
            if point is not None and math.hypot(pos.x() - point.x(), pos.y() - point.y()) <= gizmo.HANDLE_HIT:
                return name
        return ""  # no rotate zone: a render area stays upright

    def start(self, gizmo: Any, handle: str, g: dict[str, Any], item: Any) -> str | None:
        return "render_area_resize" if handle in CORNERS + EDGES else None

    def drag(self, gizmo: Any, op: dict[str, Any], m: QPointF, modifiers: Any, view: Any) -> None:
        item, s0, l0, _parent_inv, _rotation = op["targets"][0]
        start = op["start_rect"]
        ratio = item.aspect
        m_local = s0.inverted()[0].map(m)
        handle = op["handle"]
        about_center = bool(modifiers & Qt.AltModifier)
        points = local_handle_points(start)
        anchor = start.center() if about_center else points[OPPOSITE[handle]]
        x, y = m_local.x(), m_local.y()
        k = 2.0 if about_center else 1.0
        if handle in CORNERS:
            # Project the pointer onto the frame's diagonal: dragging in shrinks, out grows.
            width, height = abs(x - anchor.x()) * k, abs(y - anchor.y()) * k
            dw, dh = ratio, 1.0
            height = max(1e-6, (width * dw + height * dh) / (dw * dw + dh * dh))
            width = height * ratio
            sx = 1.0 if x >= anchor.x() else -1.0
            sy = 1.0 if y >= anchor.y() else -1.0
            if about_center:
                rect = QRectF(anchor.x() - width / 2.0, anchor.y() - height / 2.0, width, height)
            else:
                rect = QRectF(anchor, QPointF(anchor.x() + sx * width, anchor.y() + sy * height))
        elif handle in ("tm", "bm"):
            height = abs(y - anchor.y()) * k
            width = height * ratio
            top = anchor.y() - height / 2.0 if about_center else (anchor.y() if y >= anchor.y() else anchor.y() - height)
            rect = QRectF(start.center().x() - width / 2.0, top, width, height)
        else:
            width = abs(x - anchor.x()) * k
            height = width / ratio
            left = anchor.x() - width / 2.0 if about_center else (anchor.x() if x >= anchor.x() else anchor.x() - width)
            rect = QRectF(left, start.center().y() - height / 2.0, width, height)
        rect = rect.normalized()
        rect.setWidth(max(1.0, rect.width()))
        rect.setHeight(max(1.0, rect.height()))
        item.set_rect_size(rect.width(), rect.height())
        # Local (0, 0) is the top-left corner: move the origin there, and counter-move the contents
        # (children move with their parent) so they stay put on the board.
        item.set_local_transform(QTransform.fromTranslate(rect.left(), rect.top()) * l0)
        starts = op.setdefault("child_starts", {child: child.pos() for child in item.childItems()
                                                if isinstance(child, NodeItemMixin)})
        dx, dy = rect.left() - start.left(), rect.top() - start.top()
        for child, pos in starts.items():
            child.setPos(pos.x() - dx, pos.y() - dy)
        px_w, px_h = item.px_size
        gizmo.ui.status(f"Render area {rect.width():.0f} × {rect.height():.0f} on the board  →  "
                        f"{px_w} × {px_h} px  (Alt: from centre)")

    def paint(self, gizmo: Any, view: Any, painter: QPainter, g: dict[str, Any]) -> bool:
        painter.setPen(QPen(theme.ACCENT, 1.5))
        painter.setBrush(QColor("#ffffff"))
        for name, point in g["handles_vp"].items():
            size = 5.0 if name in CORNERS else 4.0
            painter.drawEllipse(point, size, size)
        return True


# ---- The Render Area tool ------------------------------------------------------------------------


def drag_box(start: QPointF, end: QPointF, ratio: float) -> QRectF:
    """The frame a drag from ``start`` to ``end`` makes, in the resolution's shape."""
    dx, dy = end.x() - start.x(), end.y() - start.y()
    width, height = fit_aspect(dx, dy, ratio, cover=True)
    x = start.x() if dx >= 0 else start.x() - width
    y = start.y() if dy >= 0 else start.y() - height
    return QRectF(x, y, width, height)


class RenderAreaTool(Tool):
    """Drag a box: a render area appears in the chosen resolution's shape, and what lies inside joins it.
    A click drops one at 1:1 (as many board units as pixels)."""

    id = "render_area"
    title = "Render Area"
    action_text = "Render Area Tool"
    icon = "camera"
    tooltip = "Draw a render area · it exports what it holds as one image"
    keywords = "render area export image contact sheet resolution frame review"
    order = 29.0
    hidden = True  # started by the Render Area action (the palette button runs it)
    cursor = Qt.CrossCursor
    gizmo = "handles"
    hint = "Drag to draw a render area · click to drop one at 1:1 · Esc / V to finish"
    options_title = "New render areas"
    option_specs = (
        Attr("preset", "enum", PRESET_LABELS[0], choices=PRESET_LABELS, label="Resolution",
             doc="Resolution of new render areas (change it later in the Attribute Editor)"),
        Attr("orientation", "enum", HORIZONTAL, choices=ORIENTATIONS, label="Orientation",
             doc="Horizontal: wide; vertical: tall"),
    )

    def __init__(self, ui: Any) -> None:
        super().__init__(ui)
        self.op: dict[str, Any] | None = None

    def resolution(self) -> tuple[int, int]:
        label = str(self.options.get("preset"))
        orientation = str(self.options.get("orientation"))
        orientation = orientation if orientation in ORIENTATIONS else HORIZONTAL
        return preset_size(label if label in PRESET_LABELS else PRESET_LABELS[0], orientation)

    @property
    def busy(self) -> bool:
        return self.op is not None

    def cancel(self) -> bool:
        if self.op is not None:
            self.op = None
            self.app.update_views()
            return True
        return False

    def banner(self, view: Any) -> str | None:
        px_w, px_h = self.resolution()
        return f"▭  Render Area · {px_w} × {px_h} · drag to draw one, click to drop one   —   Esc / V to finish"

    def pointer(self, e: PointerEvent) -> str | None:
        if e.kind == "press" and e.button == Qt.LeftButton:
            self.op = {"start": e.scene_pos, "end": e.scene_pos, "view": e.view}
            return HANDLED
        if self.op is None:
            return None
        if e.kind == "move":
            self.op["end"] = e.view.to_scene(e.pos)
            e.view.viewport().update()
            return HANDLED
        if e.kind == "release":
            op, self.op = self.op, None
            view = op["view"]
            view.viewport().update()
            px_w, px_h = self.resolution()
            margin = SNAP_MARGIN_PX / max(view.zoom_level(), 1e-6)
            a, b = view.to_viewport(op["start"]), view.to_viewport(op["end"])
            if math.hypot(a.x() - b.x(), a.y() - b.y()) > 8.0:
                rect = drag_box(op["start"], op["end"], px_w / px_h)
                self.app.run_command("render_area.create", rect.x(), rect.y(), rect.width(), rect.height(),
                                     px_w, px_h, margin=margin)
            else:
                self.app.run_command("render_area.create", op["start"].x(), op["start"].y(), None, None,
                                     px_w, px_h, margin=margin)
            return HANDLED
        return None

    def paint_overlay(self, view: Any, painter: QPainter) -> None:
        if self.op is None or self.op["view"] is not view:
            return
        px_w, px_h = self.resolution()
        rect = drag_box(self.op["start"], self.op["end"], px_w / px_h)
        box = QRectF(view.to_viewport(rect.topLeft()), view.to_viewport(rect.bottomRight())).normalized()
        color = QColor(230, 120, 70)
        painter.setPen(QPen(color, 1.5, Qt.DashLine))
        fill = QColor(color)
        fill.setAlphaF(0.15)
        painter.setBrush(fill)
        painter.drawRect(box)
        painter.setPen(color)
        painter.drawText(box.topLeft() + QPointF(4.0, -6.0), f"{px_w} × {px_h}")


# ---- Rendering -------------------------------------------------------------------------------


def render_area_image(canvas: Any, item: RenderAreaItem, opaque: bool = False) -> QImage:
    """The area and what it holds, nothing else on the board, at exactly its resolution.

    ``opaque`` (JPEG): the background is filled in even when the area is transparent."""
    canvas.flush_pending()
    px_w, px_h = item.px_size
    image = QImage(px_w, px_h, QImage.Format_ARGB32_Premultiplied)
    if image.isNull():
        raise CommandError(f"Not enough memory for a {px_w} × {px_h} image")
    image.fill(QColor(item.background) if opaque else QColor(0, 0, 0, 0))
    source = item.mapRectToScene(item.content_rect())
    with canvas.isolated_render([item], final=True):
        painter = QPainter(image)
        try:
            painter.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform
                                   | QPainter.TextAntialiasing)
            canvas.scene.render(painter, QRectF(0.0, 0.0, px_w, px_h), source, Qt.IgnoreAspectRatio)
        finally:
            painter.end()
    tag = getattr(canvas, "tag_output", None)
    return tag(image) if tag is not None else image


def file_stem(title: str) -> str:
    """A file name from an area's title (characters file systems refuse become _)."""
    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", title).strip(" .")
    return stem or "render"


def activate_render_area_ui(ui: Any) -> None:
    canvas = ui.canvas
    session = ui.session
    scene = session.scene
    app = ui.app

    def factory(_canvas: Any, node: dict[str, Any]) -> RenderAreaItem:
        item = RenderAreaItem(node["name"])
        item.apply_attrs(node.get("attrs", {}))
        return item

    def describe(_name: str, node: dict[str, Any]) -> list[str]:
        px_w, px_h = resolution(node.get("attrs", {}))
        count = len(node.get("children", []))
        return [f"{px_w} × {px_h} px", f"{count} item{'s' if count != 1 else ''}"]

    def rename(name: str) -> None:
        current = str(scene.get_node(name).attrs.get("title", ""))
        text, ok = QInputDialog.getText(app.main_window(), "Render area title", "Title:", text=current)
        if ok:
            app.run_command("set_attr", f"{name}.title", text)

    def edit_title(view: Any, item: Any, scene_pos: QPointF | None = None) -> bool:
        """Double-click the title tab: rename the area."""
        if not isinstance(item, RenderAreaItem) or item.locked:
            return False
        if scene_pos is not None and not item.tab_rect().contains(item.mapFromScene(scene_pos)):
            return False
        rename(item.node_name)
        return True

    ui.declare_extension_point("render_area.png_chunks",
                               "Data added to a render area's PNG renders: a callable(area name, PNG path) returning "
                               "[(4-byte chunk type, payload bytes)] (a private chunk type, e.g. b\"pxIN\")")
    ui.declare_extension_point("render_area.export_formats",
                               "More file types a render area exports to: (suffix like \".pxref\", label, "
                               "callable(area name, path)). Export Render offers them, and export_to hands "
                               "a path with that suffix to the callable instead of rendering an image")
    ui.node_ui(RENDER_AREA, factory=factory, label="Render Area", icon="camera", badge=("#e67846", "R"),
               describe=describe, double_click=edit_title)
    tool = RenderAreaTool(ui)
    ui.register_tool(tool)
    ui.contribute("gizmo.handles", RenderAreaHandles())

    # ---- Which areas a command is about ------------------------------------------------------------

    def selected_areas() -> list[str]:
        return list(canvas.cached("render_area.selected", lambda: [
            n for n in session.selection.names if scene.has(n) and scene.get_node(n).node_type == RENDER_AREA]))

    def areas_of(nodes: Any) -> list[str]:
        if nodes is None:
            names = selected_areas()
        else:
            names = [scene.resolve(n) for n in ([nodes] if isinstance(nodes, str) else nodes)]
        found = [n for n in names if scene.has(n) and scene.get_node(n).node_type == RENDER_AREA]
        if not found:
            raise CommandError("Select a render area")
        return found

    def item_of(name: str) -> RenderAreaItem:
        canvas.flush_pending()
        item = canvas.item(name)
        if not isinstance(item, RenderAreaItem):
            raise CommandError(f"'{name}' is not on the canvas")
        return item

    ui.context_key("render_area.selected", lambda: bool(selected_areas()))

    # ---- Export ------------------------------------------------------------------------------------

    def export_to(node: str, path: str) -> list[int]:
        """Render one area to an image file (PNG, JPEG or TIFF, from the extension). Returns [w, h]."""
        name = areas_of([node])[0]
        target = Path(path)
        if not target.suffix:
            target = target.with_suffix(".png")
        for suffix, _label, writer in extra_formats():
            if target.suffix.lower() == suffix:
                writer(name, str(target))
                return list(resolution(scene.get_node(name).attrs))
        image = render_area_image(canvas, item_of(name), opaque=target.suffix.lower() in OPAQUE_SUFFIXES)
        if target.suffix.lower() in OPAQUE_SUFFIXES:
            image = image.convertToFormat(QImage.Format_RGB32)
        if not image.save(str(target)):
            raise CommandError(f"Could not write {target}")
        if target.suffix.lower() == ".png":
            # Other plugins add data about the render (templates: the inputs it was made with), as
            # private PNG chunks: "render_area.png_chunks" contributions, (area name, the file's path)
            # → [(kind, bytes)].
            chunks = [chunk for provider in ui.contributions("render_area.png_chunks")
                      for chunk in (provider(name, str(target)) or [])]
            if chunks:
                from pixelref.core import png_meta

                data = target.read_bytes()
                for kind, payload in chunks:
                    data = png_meta.insert_chunk(data, kind, payload)
                png_meta.write_atomic(target, data)
        return [image.width(), image.height()]

    def extra_formats() -> list[tuple[str, str, Any]]:
        return [(str(suffix).lower(), str(label), writer)
                for suffix, label, writer in ui.contributions("render_area.export_formats")]

    def file_filter() -> str:
        return FORMATS + "".join(f";;{label} (*{suffix})" for suffix, label, _writer in extra_formats())

    def export_folder(folder: str, nodes: Any = None, suffix: str = ".png") -> list[str]:
        """Render areas (default: the selected ones) into a folder, one file per area named by its title."""
        directory = Path(folder)
        directory.mkdir(parents=True, exist_ok=True)
        suffix = suffix if suffix.startswith(".") else "." + suffix
        written: list[str] = []
        used: set[str] = set()
        for name in areas_of(nodes):
            stem = file_stem(str(scene.get_node(name).attrs.get("title", "")) or name)
            candidate, counter = stem, 2
            while candidate.lower() in used:
                candidate, counter = f"{stem} {counter}", counter + 1
            used.add(candidate.lower())
            path = directory / f"{candidate}{suffix}"
            export_to(name, str(path))
            written.append(str(path))
        return written

    def copy_image(node: str | None = None) -> list[int]:
        """Put one area's render (default: the selected one) on the clipboard."""
        name = areas_of(node if node is None else [node])[0]
        image = render_area_image(canvas, item_of(name))
        QApplication.clipboard().setImage(image)
        return [image.width(), image.height()]

    def start_dir() -> str:
        saved = str(ui.settings.value(LAST_DIR, "", type=str) or "")
        if saved and Path(saved).is_dir():
            return saved
        if session.scene_path is not None:
            return str(Path(session.scene_path).parent)
        return str(Path.home())

    def export_dialog() -> None:
        """Ask where to save, then render the selected areas (one: a file; several: a folder)."""
        try:
            names = areas_of(None)
        except CommandError:
            ui.status("Select a render area to export")
            return
        if len(names) == 1:
            title = str(scene.get_node(names[0]).attrs.get("title", "")) or names[0]
            default = Path(start_dir()) / f"{file_stem(title)}.png"
            path, _filter = QFileDialog.getSaveFileName(app.main_window(), "Export Render", str(default),
                                                      file_filter())
            if not path:
                return
            ui.settings.setValue(LAST_DIR, str(Path(path).parent))
            size = app.run_command("render_area.export_to", names[0], path)  # reports its own errors
            if size is not None:
                ui.status(f"Exported {Path(path).name} ({size[0]} × {size[1]})")
            return
        folder = QFileDialog.getExistingDirectory(app.main_window(), f"Export {len(names)} Renders to Folder",
                                                  start_dir())
        if not folder:
            return
        ui.settings.setValue(LAST_DIR, folder)
        written = app.run_command("render_area.export_folder", folder, names)
        if written is not None:
            ui.status(f"Exported {len(written)} renders to {folder}")

    def copy_selected() -> None:
        size = app.run_command("render_area.copy_image")  # reports its own errors
        if size is not None:
            ui.status(f"Copied the render ({size[0]} × {size[1]})")

    def make() -> None:
        """Wrap the selection in a render area, or start the Render Area tool."""
        names = [n for n in session.selection.names if scene.has(n)]
        if not names or selected_areas():
            app.tools.activate("render_area")
            ui.status(tool.hint)
            return
        px_w, px_h = tool.resolution()
        app.run_command("render_area.wrap", None, px_w, px_h)

    # ---- Preview and true size --------------------------------------------------------------------

    previews: dict[str, RenderPreview] = {}

    def preview(node: str | None = None) -> RenderPreview:
        """Open (or bring forward) the preview window of an area (default: the selected one)."""
        name = areas_of(node if node is None else [node])[0]
        window = previews.get(name)
        if window is None:
            window = RenderPreview(ui, name, lambda n: render_area_image(canvas, item_of(n)), app.main_window())
            previews[name] = window
        window.show()
        window.raise_()
        window.activateWindow()
        window.refresh(force=True)
        return window

    def view_actual_size(node: str | None = None) -> float:
        """Zoom the active view so the area shows at its export size (one pixel of the render per
        screen pixel), centred on it. Returns the zoom level."""
        name = areas_of(node if node is None else [node])[0]
        view = app.active_view()
        if view is None:
            raise CommandError("No canvas view to zoom")
        item = item_of(name)
        board = item.mapRectToScene(item.content_rect())
        ratio = view.devicePixelRatioF() or 1.0
        zoom = item.px_size[0] / max(1e-6, board.width()) / ratio
        view.set_camera(center=[board.center().x(), board.center().y()], zoom=zoom)
        ui.status(f"Showing {item.label()} at 100% (its export size)")
        return view.zoom_level()

    def selected_or_status(fn: Any) -> Any:
        def run(name: str | None = None) -> None:
            try:
                fn(name)
            except CommandError as exc:
                ui.status(str(exc))
        return run

    def export_one(name: str) -> None:
        session.selection.set([name])
        export_dialog()

    ui.command("preview", lambda node=None: preview(node).name, undoable=False)
    ui.command("view_actual_size", view_actual_size, undoable=False)
    ui.command("preview_selected", selected_or_status(preview), undoable=False, echo=False)
    ui.command("actual_size_selected", selected_or_status(view_actual_size), undoable=False, echo=False)

    buttons = AreaButtons(ui, lambda: list(canvas.cached("render_area.items", lambda: [
        i for i in canvas.items.values() if isinstance(i, RenderAreaItem)])), {
        "preview": selected_or_status(preview),
        "actual": selected_or_status(view_actual_size),
        "export": export_one,
    })
    def close_previews() -> None:
        for window in previews.values():
            window.timer.stop()
            window.close()
            window.deleteLater()
        previews.clear()

    ui.track(close_previews)  # the plugin turned off (or the app closing): its windows go too
    ui.overlay(buttons.paint, order=40.5)
    ui.input_handler(buttons, 625)  # above the page tabs (620), the gizmo (600) and the active tool (500)

    def render_image(node: str, max_side: int = 0) -> QImage:
        """One area's render as a QImage (for other plugins: thumbnails, previews). ``max_side``
        (0: full size) scales it down to fit that many pixels."""
        image = render_area_image(canvas, item_of(areas_of([node])[0]))
        if max_side and max(image.width(), image.height()) > max_side:
            image = image.scaled(max_side, max_side, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        return image

    ui.command("render_image", render_image, undoable=False, echo=False)
    ui.command("export_to", export_to, undoable=False)
    ui.command("export_folder", export_folder, undoable=False)
    ui.command("copy_image", copy_image, undoable=False)
    ui.command("export_dialog", export_dialog, undoable=False, echo=False)
    ui.command("copy_selected", copy_selected, undoable=False, echo=False)
    ui.command("make", make, undoable=False, echo=False)
    ui.command("rename_selected", lambda: [rename(n) for n in selected_areas()[:1]], undoable=False, echo=False)

    # ---- Actions and menus -------------------------------------------------------------------------

    ui.action("render_area.make", "render_area.make", "Render Area", icon="camera", category="Create",
              keywords="render area export image contact sheet resolution frame review")
    ui.action("render_area.export", "render_area.export_dialog", "Export Render…", icon="export", category="File",
              keywords="render area export image png jpeg contact sheet resolution")
    ui.action("render_area.copy", "render_area.copy_selected", "Copy Render", icon="copy", category="Edit",
              keywords="render area clipboard image contact sheet")
    ui.action("render_area.preview", "render_area.preview_selected", "Preview Render", icon="eye", category="View",
              keywords="render area preview 100% actual size true size export check")
    ui.action("render_area.actual_size", "render_area.actual_size_selected", "View Render Area at 100%",
              icon="zoom_in", category="View",
              keywords="render area 100% actual size true size pixels zoom export")
    ui.bind("Ctrl+Alt+E", "render_area.export")

    def selected_orientation() -> str | None:
        found = {orientation_of(scene.get_node(n).attrs) for n in selected_areas()}
        return found.pop() if len(found) == 1 else None

    def turn(orientation: str | None) -> None:
        names = selected_areas()
        if names:
            app.run_command("render_area.set_orientation", names, orientation)

    ui.command("make_horizontal", lambda: turn(HORIZONTAL), undoable=False, echo=False)
    ui.command("make_vertical", lambda: turn(VERTICAL), undoable=False, echo=False)
    ui.command("turn_selected", lambda: turn(None), undoable=False, echo=False)
    ui.action("render_area.horizontal", "render_area.make_horizontal", "Horizontal", category="Arrange",
              keywords="render area orientation landscape wide", checked=lambda: selected_orientation() == HORIZONTAL)
    ui.action("render_area.vertical", "render_area.make_vertical", "Vertical", category="Arrange",
              keywords="render area orientation portrait tall", checked=lambda: selected_orientation() == VERTICAL)
    ui.action("render_area.turn", "render_area.turn_selected", "Turn Render Area (Horizontal / Vertical)",
              icon="rotate_cw", category="Arrange", keywords="render area orientation landscape portrait rotate")
    ui.action("render_area.rename", "render_area.rename_selected", "Rename Render Area…", icon="text",
              category="Edit", keywords="render area title name")
    ui.menu("canvas", "render_area.export", path="File/Export", group="file.export.doc", order=1)
    ui.menu("canvas", "render_area.make", path="Add", group="add.layout", order=2, when="selection.count == 0")
    ui.menu("canvas", "render_area.make", path="Organize", group="organize.wrap", order=2,
            when=lambda: bool(session.selection.names) and not selected_areas())
    # Selected areas: the most used entries at the top level of the right-click menu as well.
    for order, key in ((5.6, "render_area.export"), (5.7, "render_area.preview")):  # just above the sub-menu
        ui.menu("canvas", key, group="item", order=order, when="render_area.selected")
    for order, key in enumerate(("render_area.export", "render_area.preview", "render_area.actual_size",
                                 "render_area.copy", "render_area.rename",
                                 "render_area.horizontal", "render_area.vertical")):
        ui.menu("canvas", key, path="Render Area", group="render_area", order=order, when="render_area.selected")
    ui.place_submenu("canvas", "Render Area", "item", 6, icon="camera")
    ui.contribute("palette.buttons", PaletteButton("render_area.make", "Render", "camera", order=33))

    # ---- Attribute Editor: resolution presets and export -------------------------------------------

    CUSTOM = "custom"
    choices = ((CUSTOM, "Custom"),) + tuple((label, label) for label, _w, _h in PRESETS)

    class RenderSection(w.InspectorSection):
        def __init__(self, parent: Any) -> None:
            super().__init__("render_area", "Render", parent)
            self.names: list[str] = []
            self.preset = w.make_combo(choices, self.body)
            self.preset.setToolTip("Set the output resolution from a preset (the frame takes its shape)")
            self.preset.activated.connect(self._on_preset)
            self.form.addRow("Preset", self.preset)
            self.orientation = w.make_combo(((HORIZONTAL, "Horizontal"), (VERTICAL, "Vertical")), self.body)
            self.orientation.setToolTip("Horizontal: wide; vertical: tall (width and height swap)")
            self.orientation.activated.connect(self._on_orientation)
            self.form.addRow("Orientation", self.orientation)
            row = QHBoxLayout()
            for text, command in (("Preview…", "render_area.preview_selected"),
                                  ("View at 100%", "render_area.actual_size_selected"),
                                  ("Export…", "render_area.export_dialog")):
                button = QPushButton(text, self.body)
                button.clicked.connect(lambda _checked=False, c=command: app.run_command(c))
                row.addWidget(button)
            self.form.addRow(row)

        def refresh(self, info: Any) -> None:
            self.names = [n for n in info.names if scene.has(n)]
            sizes = {resolution(scene.get_node(n).attrs) for n in self.names}
            current = CUSTOM
            if len(sizes) == 1:
                size = next(iter(sizes))
                current = next((label for label, pw, ph in PRESETS
                                if sorted((pw, ph)) == sorted(size)), CUSTOM)
            self.preset.blockSignals(True)
            w.set_combo(self.preset, current)
            self.preset.blockSignals(False)
            orientations = {orientation_of(scene.get_node(n).attrs) for n in self.names}
            self.orientation.blockSignals(True)
            w.set_combo(self.orientation, orientations.pop() if len(orientations) == 1 else HORIZONTAL)
            self.orientation.blockSignals(False)

        def _on_preset(self, _index: int) -> None:
            label = self.preset.currentData()
            if label != CUSTOM and self.names:
                app.run_command("render_area.set_resolution", self.names, preset=label)

        def _on_orientation(self, _index: int) -> None:
            if self.names:
                app.run_command("render_area.set_orientation", self.names, self.orientation.currentData())

    ui.contribute("inspector.sections", InspectorSection(
        key="render_area", title="Render", order=20, generic=True,
        applies=lambda info: bool(info.nodes) and all(n.get("type") == RENDER_AREA for n in info.nodes),
        build=lambda parent, _inspector: RenderSection(parent)))
