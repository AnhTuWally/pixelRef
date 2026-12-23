"""Qt side of grouping: groups act as one item on the canvas.

A click on anything in a group picks the group: it selects, moves, scales and
copies as a unit. Double-click a group to go inside and pick a member (the
group stays open while something in it is selected); Esc goes back out to the
group. Groups with ``pick_members`` on are plain containers instead: their
members are picked directly.

So a picked group never passes for a single picture, groups wear their own colour (the
lavender of their outliner badge): a selected group gets a "Group · N items" tag and a dashed
outline round each member; hovering one shows the tag; an open group gets a dashed frame and
an "Inside …" tag.
"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QPainter, QPainterPath, QPen, QPolygonF
from PySide6.QtWidgets import QGraphicsItem

from pixelref.plugin_api.ui import ContainerItem, NodeItemMixin

GROUP_BADGE = QColor("#8f86c4")  # the outliner's group badge
GROUP_LINE = QColor(178, 168, 240)  # the same lavender, light enough to read on any picture
GROUP_TEXT = QColor(20, 18, 32)


class GroupItem(NodeItemMixin, QGraphicsItem):
    """A group: draws nothing itself and is hit-tested on the union of its members."""

    captures_children = True
    opens_for_selection = True

    def __init__(self, node_name: str) -> None:
        super().__init__()
        self._init_node(node_name, "group", None)
        self._editing = False
        self._shape_cache: QPainterPath | None = None
        # childrenBoundingRect() walks every descendant, and Qt asks for the bounds
        # often, so nested groups were cubic in depth without this cache.
        self._bounds_cache: QRectF | None = None
        self.setFlag(QGraphicsItem.ItemIsSelectable, True)
        self.setFlag(QGraphicsItem.ItemIsMovable, True)
        self.setFlag(QGraphicsItem.ItemSendsGeometryChanges, True)
        self.setFlag(QGraphicsItem.ItemHasNoContents, True)

    @property
    def editing(self) -> bool:
        """True while the group is open (something inside it is selected)."""
        return self._editing

    def set_editing(self, editing: bool) -> None:
        self._editing = bool(editing)

    def children_changed(self) -> None:
        self._shape_cache = None
        if self._bounds_cache is None:
            # Not read since it was last invalidated, so the ancestors were invalidated
            # then too (reading theirs would have refilled this one).
            return
        self.prepareGeometryChange()  # reads the old bounds, so clear the cache after
        self._bounds_cache = None
        parent = self.parentItem()
        if isinstance(parent, NodeItemMixin) and hasattr(parent, "children_changed"):
            parent.children_changed()  # type: ignore[attr-defined]

    def content_rect(self) -> QRectF:
        rect = QRectF()
        for child in self.childItems():
            if child.isVisible():
                inner = child.content_rect() if isinstance(child, NodeItemMixin) else child.boundingRect()
                if not inner.isNull():
                    rect = rect.united(child.mapRectToParent(inner))
        return rect if rect.isValid() else QRectF(0.0, 0.0, 1.0, 1.0)

    def boundingRect(self) -> QRectF:
        if self._bounds_cache is None:
            self._bounds_cache = self.childrenBoundingRect()
        return QRectF(self._bounds_cache)

    def shape(self) -> QPainterPath:
        if self._shape_cache is None:
            path = QPainterPath()
            path.setFillRule(Qt.WindingFill)
            for child in self.childItems():
                if child.isVisible():
                    path.addPath(child.mapToParent(child.shape()))
            self._shape_cache = path
        return self._shape_cache

    def itemChange(self, change, value):  # noqa: ANN001
        if change == QGraphicsItem.ItemPositionHasChanged:
            self._notify_moved()
        return super().itemChange(change, value)


def paint_group_tag(painter: QPainter, anchor: QPointF, text: str, alpha: float = 1.0) -> QRectF:
    """A lavender tag sitting just above ``anchor`` (viewport), left-aligned to it: a "G" badge
    and ``text``. Returns where it was drawn."""
    font = QFont(painter.font())
    font.setPixelSize(11)
    font.setBold(True)
    metrics = QFontMetricsF(font)
    height = metrics.height() + 6.0
    badge = height - 6.0
    width = metrics.horizontalAdvance(text) + badge + 16.0
    box = QRectF(anchor.x(), anchor.y() - height - 6.0, width, height)
    painter.save()
    painter.setRenderHint(QPainter.Antialiasing)
    painter.setFont(font)
    painter.setOpacity(painter.opacity() * alpha)
    painter.setPen(Qt.NoPen)
    painter.setBrush(GROUP_LINE)
    painter.drawRoundedRect(box, 4.0, 4.0)
    mark = QRectF(box.left() + 3.0, box.top() + 3.0, badge, badge)
    painter.setBrush(GROUP_TEXT)
    painter.drawRoundedRect(mark, 2.5, 2.5)
    painter.setPen(GROUP_LINE)
    painter.drawText(mark, Qt.AlignCenter, "G")
    painter.setPen(GROUP_TEXT)
    painter.drawText(box.adjusted(badge + 8.0, 0.0, -4.0, 0.0), Qt.AlignVCenter | Qt.AlignLeft, text)
    painter.restore()
    return box


def member_at(view: Any, group: GroupItem, scene_pos: QPointF) -> str | None:
    """The member of ``group`` (one level down) drawn at ``scene_pos``."""
    for hit in view.scene().items(scene_pos, Qt.IntersectsItemShape, Qt.DescendingOrder, view.transform()):
        node = hit
        while node is not None and not isinstance(node, NodeItemMixin):
            node = node.parentItem()
        if node is None or node is group or not node.is_content or not node.isVisible():
            continue
        if not view.display.shows(node.node_name):
            continue
        while node is not None and node.parentItem() is not group:
            node = node.parentItem()
        if node is not None:
            return node.node_name
    return None


def activate_grouping_ui(ui: Any) -> None:
    canvas = ui.canvas
    session = ui.session

    def group_factory(_canvas: Any, node: dict[str, Any]) -> Any:
        # Toggling pick_members recreates the item, so it can swap classes.
        if node.get("attrs", {}).get("pick_members"):
            return ContainerItem(node["name"], node["type"])
        return GroupItem(node["name"])

    def group_post_sync(item: Any, _node: dict[str, Any]) -> None:
        if isinstance(item, GroupItem):
            item.children_changed()

    def describe(_name: str, node: dict[str, Any]) -> list[str]:
        count = len(node.get("children", []))
        return [f"{count} item{'s' if count != 1 else ''}"]

    def enter_group(view: Any, item: Any, scene_pos: QPointF | None = None) -> bool:
        """Double-click: go inside the group and pick the member under the pointer."""
        if not isinstance(item, GroupItem) or item.locked:
            return False
        member = member_at(view, item, scene_pos) if scene_pos is not None else None
        if member is None:
            children = [c.node_name for c in item.childItems() if isinstance(c, NodeItemMixin) and c.isVisible()]
            member = children[-1] if children else None
        if member is None:
            return False
        ui.app.run_command("select", [member])
        ui.status(f"Inside {item.node_name} · Esc to go back to the group")
        return True

    ui.node_ui("group", factory=group_factory, label="Group", icon="layer", badge=("#8f86c4", "G"),
               post_sync=group_post_sync, describe=describe, double_click=enter_group)

    def select_parent_group() -> bool:
        """Esc inside a group selects the group again."""
        parents = []
        for name in session.selection.names:
            parent = canvas.nodes.get(name, {}).get("parent")
            if parent and canvas.nodes.get(parent, {}).get("type") == "group":
                parents.append(parent)
        if not parents:
            return False
        ui.app.run_command("select", list(dict.fromkeys(parents)))
        return True

    ui.escape_handler(select_parent_group, order=20)

    def members(item: GroupItem) -> list[Any]:
        return [c for c in item.childItems() if isinstance(c, NodeItemMixin) and c.isVisible()]

    def top_left(view: Any, item: Any, pad: float = 0.0) -> QPointF:
        polygon = item.sceneTransform().map(QPolygonF(item.content_rect().adjusted(-pad, -pad, pad, pad)))
        box = QPolygonF([view.to_viewport(p) for p in polygon]).boundingRect()
        return box.topLeft()

    def count_text(item: GroupItem) -> str:
        count = len(canvas.nodes.get(item.node_name, {}).get("children", []))
        return f"{item.node_name} · {count} item{'s' if count != 1 else ''}"

    def paint_groups(view: Any, painter: QPainter) -> None:
        """Groups look like groups: tagged and outlined when picked, framed when open."""
        if not view.display.show_overlays:
            return
        pad = 6.0 / max(view.zoom_level(), 1e-6)
        dashed = QPen(GROUP_LINE, 1.2, Qt.DashLine)
        dashed.setDashPattern([4.0, 3.0])
        painter.setBrush(Qt.NoBrush)
        # Open groups: a dashed frame, and a tag saying whose inside this is.
        for item in canvas.open_compounds():
            try:
                if not item.isVisible() or not view.display.shows(item.node_name):
                    continue
                polygon = item.sceneTransform().map(QPolygonF(item.content_rect().adjusted(-pad, -pad, pad, pad)))
                painter.setPen(dashed)
                painter.setBrush(Qt.NoBrush)
                painter.drawPolygon(QPolygonF([view.to_viewport(p) for p in polygon]))
                paint_group_tag(painter, top_left(view, item, pad), f"Inside {item.node_name} · Esc to leave")
            except RuntimeError:
                continue
        # Picked groups: the tag, and each member outlined so you can see what moves with it.
        selected = session.selection.name_set
        for item in canvas.cached("grouping.selected", lambda: [
                found for name in session.selection.names if isinstance(found := canvas.item(name), GroupItem)]):
            if item.editing or not item.isVisible() or not view.display.shows(item.node_name):
                continue
            try:
                painter.setPen(dashed)
                painter.setBrush(Qt.NoBrush)
                for member in members(item):
                    painter.drawPolygon(QPolygonF([view.to_viewport(p) for p in member.scene_polygon()]))
                paint_group_tag(painter, top_left(view, item), count_text(item))
            except RuntimeError:
                continue
        # A hovered group: just the tag, fainter, before you click.
        hovered = getattr(ui.app.tools.active, "hover_item", None)
        if isinstance(hovered, GroupItem) and hovered.node_name not in selected and not hovered.editing:
            try:
                if hovered.isVisible() and view.display.shows(hovered.node_name):
                    paint_group_tag(painter, top_left(view, hovered), count_text(hovered), alpha=0.7)
            except RuntimeError:
                pass

    ui.overlay(paint_groups, order=41)
