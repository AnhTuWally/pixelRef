"""Qt side of linked images: menu entries and keys, the marks on the board, the Attribute Editor row."""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import QLabel, QPushButton, QVBoxLayout, QWidget

from pixelref.plugin_api.contracts import InspectorRows, SelectionInfo
from pixelref.plugin_api.ui import widgets as w

LINK_COLOR = QColor(38, 166, 154)  # teal: not selection blue, area orange or template purple


class LinkRows(QWidget):
    """"Shared picture · 6 images", with Select all and Unlink; hidden for an image that isn't linked."""

    def __init__(self, ui: Any, links: Any, parent: QWidget) -> None:
        super().__init__(parent)
        self.links = links
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        self.label = QLabel("", self)
        self.label.setObjectName("fieldCaption")
        self.label.setToolTip("Replace the picture on one of them and all of them show the new one")
        self.select_btn = QPushButton("Select all", self)
        self.select_btn.setToolTip("Select every image that shares this picture")
        self.unlink_btn = QPushButton("Unlink", self)
        self.unlink_btn.setToolTip("Give this image a picture of its own (it keeps what it shows)")
        for key, button in (("image_links.select", self.select_btn), ("image_links.unlink", self.unlink_btn)):
            button.setObjectName("toolBtn")
            button.clicked.connect(lambda _checked=False, k=key: ui.app.trigger(k))
        layout.addWidget(self.label)
        layout.addWidget(w.hrow(self, self.select_btn, self.unlink_btn))

    def refresh(self, info: SelectionInfo) -> None:
        name = info.names[0] if len(info.names) == 1 else None
        count = len(self.links.members(name)) if name and self.links.scene.has(name) else 0
        self.label.setText(f"Shared picture · {count} images")
        self.setVisible(count > 1)


def linked_marks(session: Any, sets: dict[str, list[str]]) -> list[tuple[list[str], list[str]]]:
    """(the selected images, the others) of each of ``sets`` (``ImageLinks.sets``) with an image selected."""
    if not sets:
        return []
    selected = session.selection.name_set
    if not any(session.scene.has(n) and session.scene.get_node(n).node_type == "image" for n in selected):
        return []
    out = []
    for names in sets.values():
        picked = [n for n in names if n in selected]
        if picked and len(names) > 1:
            out.append((picked, [n for n in names if n not in selected]))
    return out


def paint_links(ui: Any, links: Any, view: Any, painter: QPainter) -> None:
    """Outline the images that share the selected one's picture, and say how many there are (on
    screen only: overlays are never exported)."""
    if not view.display.show_overlays:
        return
    canvas = ui.canvas
    marks = canvas.cached("image_links.marks", lambda: linked_marks(
        ui.session, canvas.cached_scene("image_links.sets", links.sets)))
    if not marks:
        return

    def screen_polygon(name: str) -> Any:
        item = canvas.items.get(name)
        if item is None or not item.isVisible() or not view.display.shows(name):
            return None
        try:
            return view.viewportTransform().map(item.mapToScene(item.content_rect()))
        except RuntimeError:
            return None

    font = QFont()
    font.setPixelSize(11)
    font.setBold(True)
    painter.save()
    painter.setFont(font)
    for picked, others in marks:
        painter.setPen(QPen(LINK_COLOR, 1.5, Qt.DashLine))
        painter.setBrush(Qt.NoBrush)
        for name in others:
            polygon = screen_polygon(name)
            if polygon is not None:
                painter.drawPolygon(polygon)
        polygon = screen_polygon(picked[-1])
        if polygon is None:
            continue
        rect = polygon.boundingRect()
        text = f"Linked · {len(picked) + len(others)}"
        width = painter.fontMetrics().horizontalAdvance(text) + 12
        if rect.width() < width + 12:
            continue
        box = QRectF(rect.right() - width - 8, rect.bottom() - 25, width, 17)  # clear of the buttons at the top
        painter.setPen(Qt.NoPen)
        painter.setBrush(LINK_COLOR)
        painter.drawRoundedRect(box, 4, 4)
        painter.setPen(QColor(255, 255, 255))
        painter.drawText(box, Qt.AlignCenter, text)
    painter.restore()


def activate_links_ui(ui: Any) -> None:
    session = ui.session
    links = session.services.require("image_links")

    # ---- Messages: after the command's own, which would replace them at once --------------------

    def say(text: str) -> None:
        QTimer.singleShot(0, lambda: ui.status(text))

    def missing_layer(found: list[tuple[str, str]]) -> None:
        name, layer = found[0]
        more = f" (and {len(found) - 1} more linked image{'s' if len(found) > 2 else ''})" if len(found) > 1 else ""
        say(f"The new picture has no '{layer}' layer: '{name}' shows its main image instead{more}")

    def refused(found: dict[str, str]) -> None:
        name = next(iter(found))
        say(f"'{name}' kept its picture: {found[name]}")

    for listeners, callback in ((links.on_missing_layer, missing_layer), (links.on_refused, refused)):
        listeners.append(callback)
        ui.track(lambda ls=listeners, cb=callback: cb in ls and ls.remove(cb))

    # ---- Actions ---------------------------------------------------------------------------------

    def images() -> list[str]:
        return [n for n in session.selection.names if ui.canvas.nodes.get(n, {}).get("type") == "image"]

    def has_linked() -> bool:
        linked = {n for names in links.sets().values() if len(names) > 1 for n in names}
        return any(n in linked for n in images())

    a = ui.action
    a("image_links.duplicate", "image_links.duplicate", "Duplicate Linked",
      keywords="copy clone instance reference shared same picture", category="Edit", icon="duplicate")
    a("image_links.link", "image_links.link", "Link to Source",
      keywords="share same picture instance aov passes template", category="Image", icon="link")
    a("image_links.select", "image_links.select", "Select Linked",
      keywords="shared same picture instances", category="Image", icon="select_all")
    a("image_links.unlink", "image_links.unlink", "Unlink", keywords="independent own picture instance",
      category="Image", icon="unlink")
    ui.bind("Alt+D", "image_links.duplicate")
    ui.menu("canvas", "image_links.duplicate", path="Image", group="image_links", order=0, when=lambda: bool(images()))
    ui.menu("canvas", "image_links.link", path="Image", group="image_links", order=1, when=lambda: len(images()) > 1)
    ui.menu("canvas", "image_links.select", path="Image", group="image_links", order=2, when=has_linked)
    ui.menu("canvas", "image_links.unlink", path="Image", group="image_links", order=3, when=has_linked)

    ui.overlay(lambda view, painter: paint_links(ui, links, view, painter), order=42)
    ui.contribute("inspector.rows", InspectorRows("image", 45, lambda parent, _i: LinkRows(ui, links, parent)))
