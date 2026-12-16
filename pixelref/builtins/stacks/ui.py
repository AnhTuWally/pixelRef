"""Qt side of Document Stacks: live measurement, StackItem painter, drop chaining, seam +, inspector."""
from __future__ import annotations

import math
from pathlib import Path
from typing import Any

from PySide6.QtCore import QPointF, QRectF, QTimer, Qt, QVariantAnimation
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetricsF,
    QPainter,
    QPainterPath,
    QPen,
    QTextCharFormat,
    QTextCursor,
    QTextDocument,
    QTextOption,
    QTransform,
)
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QFileDialog,
    QGraphicsItem,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
)
from shiboken6 import isValid

from pixelref.builtins.markdown.items import measure_markdown_attrs
from pixelref.plugin_api import CAP_OVERLAY, CommandError, xform
from pixelref.plugin_api.contracts import InspectorSection, PaletteButton, SelectionInfo
from pixelref.plugin_api.ui import (
    HANDLED,
    FoldButtons,
    InputHandler,
    NodeItemMixin,
    PointerEvent,
    icon,
    theme,
    widgets as w,
)

from . import _is_ancestor, _parent_stack_of
from .layout import (
    ALIGNS,
    CHROMES,
    COLLAPSED_PILL_H,
    DEFAULT_GAP,
    DEFAULT_ROW_HEIGHT,
    DEFAULT_WIDTH,
    DIRECTIONS,
    FIT_MODES,
    HEADER_H,
    MIN_ROW_HEIGHT,
    MIN_WIDTH,
    RAIL_PAD,
    STACK,
    chrome_insets,
    pill_layout,
    stack_bounds,
    stack_children,
)

STACK_LIVE_ATTRS = frozenset({
    "computed_size",
    "width",
    "row_height",
    "gap",
    "padding",
    "chrome",
    "color",
    "fill_opacity",
    "title",
    "show_header",
    "collapsed",
    "direction",
    "align",
    "fit_children",
})

DIRECTION_CHOICES = tuple((d, d.capitalize()) for d in DIRECTIONS)
CHROME_CHOICES = tuple((c, c.capitalize()) for c in CHROMES)
ALIGN_CHOICES = tuple((a, a.capitalize()) for a in ALIGNS)
FIT_CHOICES = (
    ("width", "Fit column width"),
    ("height", "Fit row height"),
    ("shrink", "Shrink oversized only"),
    ("none", "Keep natural size"),
)

_DROP_DETACH_MARGIN = 28.0
_CHAIN_SOCKET_DIST = 22.0
# What stacks when dropped edge to edge. Pictures and shapes are lined up side by side all the time (the
# magnet does it for you), so they only join a stack they are dropped into.
_CHAIN_TYPES = frozenset({STACK, "annotation_markdown", "annotation_code", "annotation_text"})

_JOIN_COLOR = QColor(115, 205, 130)  # the drop puts the item in a stack
_MOVE_COLOR = QColor(91, 165, 250)  # it stays in its stack
_LEAVE_COLOR = QColor(238, 154, 77)  # it comes out
_FLASH_MS = 900
_SPLIT_EDGE_RATIO = 0.18
_SEAM_HIT_HALF = 12.0


def _measure_text_attrs(attrs: dict[str, Any]) -> list[float]:
    doc = QTextDocument()
    font = QFont()
    family = str(attrs.get("font_family", "") or "")
    if family:
        font.setFamily(family)
    font.setPointSizeF(max(1.0, float(attrs.get("font_size", 14.0))))
    font.setBold(bool(attrs.get("bold", False)))
    font.setItalic(bool(attrs.get("italic", False)))
    doc.setDefaultFont(font)
    doc.setPlainText(str(attrs.get("text", "") or ""))
    tw = float(attrs.get("text_width", 0.0) or 0.0)
    if tw > 0.0:
        w = max(40.0, tw)
        doc.setTextWidth(w)
    else:
        doc.setTextWidth(-1)
        w = max(24.0, doc.idealWidth() + 4.0)
    h = max(18.0, doc.size().height())
    return [0.0, 0.0, w, h]


def _measure_code_attrs(attrs: dict[str, Any]) -> list[float]:
    try:
        from pixelref.builtins.code import code_lines
        from pixelref.builtins.code.ui import CodeItem, mono_font
    except Exception:
        w = max(120.0, float(attrs.get("width", 480.0)))
        lines = len(str(attrs.get("code", "")).splitlines()) or 1
        return [0.0, 0.0, w, max(48.0, lines * 18.0 + 24.0)]

    font = mono_font(float(attrs.get("font_size", 13.0)))
    code = "\n".join(code_lines(attrs))
    doc = QTextDocument()
    doc.setDefaultFont(font)
    doc.setPlainText(code)
    metrics = QFontMetricsF(font)
    option = QTextOption()
    wrap = bool(attrs.get("wrap", True))
    option.setWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere if wrap else QTextOption.NoWrap)
    option.setTabStopDistance(metrics.horizontalAdvance(" ") * 4)
    doc.setDefaultTextOption(option)

    numbers = bool(attrs.get("line_numbers", False))
    gutter = (metrics.horizontalAdvance("0") * (len(str(doc.blockCount())) + 1.5)) if numbers else 0.0
    pad = max(0.0, float(attrs.get("padding", 12.0)))
    w_attr = max(CodeItem.MIN_WIDTH, float(attrs.get("width", 480.0)))
    if wrap:
        doc.setTextWidth(max(1.0, w_attr - 2 * pad - gutter))
        width = w_attr
    else:
        doc.setTextWidth(-1)
        width = max(CodeItem.MIN_WIDTH, doc.idealWidth() + 2 * pad + gutter)
    return [0.0, 0.0, width, doc.size().height() + 2 * pad]


def _make_ui_measurer(session: Any, canvas: Any):
    def measure(node: Any) -> list[float] | None:
        ntype = node.node_type
        if ntype == "annotation_markdown":
            return measure_markdown_attrs(node.attrs)
        if ntype == "annotation_text":
            return _measure_text_attrs(node.attrs)
        if ntype == "annotation_code":
            return _measure_code_attrs(node.attrs)
        return None

    return measure


class StackItem(NodeItemMixin, QGraphicsItem):
    """Canvas container rendering ``seamless``, ``rail``, ``card``, ``page``, and collapsed pill."""

    drags_by_parts = True  # while selected, dragging any of its items moves the whole stack (Select tool)

    def __init__(self, node_name: str, listener: Any = None) -> None:
        QGraphicsItem.__init__(self)
        self._init_node(node_name, STACK, listener)
        self.setFlag(QGraphicsItem.ItemIsSelectable, True)
        self.setFlag(QGraphicsItem.ItemIsMovable, True)
        self.setFlag(QGraphicsItem.ItemSendsGeometryChanges, True)
        self.setAcceptHoverEvents(True)
        self._hovered = False
        self._w = DEFAULT_WIDTH
        self._h = 120.0
        self._resized = False  # the width was dragged and isn't saved yet
        self._chrome = "seamless"
        self._direction = "vertical"
        self._title = ""
        self._show_header = False
        self._color_rgb = [33, 38, 48]
        self._fill_opacity = 0.9
        self._collapsed = False
        self._padding = 0.0

    def _has_header(self) -> bool:
        if self._collapsed:
            return True
        if self._chrome in ("card", "page"):
            return self._show_header or bool(self._title.strip())
        return self._show_header

    def apply_attrs(self, attrs: dict[str, Any]) -> None:
        self.prepareGeometryChange()
        self._chrome = str(attrs.get("chrome", "seamless"))
        if self._chrome not in CHROMES:
            self._chrome = "seamless"
        self._direction = str(attrs.get("direction", "vertical"))
        self._title = str(attrs.get("title", "") or "")
        self._show_header = bool(attrs.get("show_header", False))
        col = attrs.get("color", [33, 38, 48])
        if isinstance(col, (list, tuple)) and len(col) >= 3:
            self._color_rgb = [int(col[0]), int(col[1]), int(col[2])]
        self._fill_opacity = max(0.0, min(1.0, float(attrs.get("fill_opacity", 0.9))))
        self._collapsed = bool(attrs.get("collapsed", False))
        self._padding = max(0.0, float(attrs.get("padding", 0.0)))

        b = stack_bounds(attrs)
        self._resized = False
        self._w = max(MIN_WIDTH, float(b[2]))
        self._h = max(COLLAPSED_PILL_H if self._collapsed else 32.0, float(b[3]))

        for ch in self.childItems():
            cname = getattr(ch, "node_name", None)
            if not cname:
                continue
            if self._collapsed:
                ch.setVisible(False)
            elif self._listener is not None and hasattr(self._listener, "nodes"):
                nd = self._listener.nodes.get(cname)
                ch.setVisible(bool(nd["attrs"].get("visibility", True)) if nd else True)
            else:
                ch.setVisible(True)
        self.update()

    def update_live_attrs(self, attrs: dict[str, Any]) -> None:
        self.apply_attrs(attrs)

    def content_rect(self) -> QRectF:
        return self.boundingRect()

    def box_width(self) -> float:
        return self._w

    def min_box_width(self) -> float:
        return MIN_WIDTH

    def set_box_width(self, width: float) -> None:
        w = max(MIN_WIDTH, float(width))
        if abs(w - self._w) > 0.25:
            self.prepareGeometryChange()
            self._w = w
            self._resized = True
            self.update()

    def commit_values(self) -> dict[str, Any]:
        vals = dict(self.transform_attrs())
        if self._resized:  # not on a plain move: a row's or a pill's width isn't the width to lay out with
            vals["width"] = round(self._w, 2)
            if self._direction == "horizontal":
                vals["fit_children"] = "width"  # a row as high as its items ignores the width
        return vals

    def itemChange(self, change: QGraphicsItem.GraphicsItemChange, value: Any) -> Any:
        if change == QGraphicsItem.ItemChildAddedChange and isinstance(value, QGraphicsItem):
            if self._collapsed:
                value.setVisible(False)
        elif change == QGraphicsItem.ItemPositionHasChanged:
            self._notify_moved()
        return super().itemChange(change, value)

    def hoverEnterEvent(self, event) -> None:  # noqa: ANN001
        self._hovered = True
        self.update()
        super().hoverEnterEvent(event)

    def hoverLeaveEvent(self, event) -> None:  # noqa: ANN001
        self._hovered = False
        self.update()
        super().hoverLeaveEvent(event)

    def boundingRect(self) -> QRectF:
        return QRectF(0.0, 0.0, self._w, self._h)

    def shape(self) -> QPainterPath:
        path = QPainterPath()
        rect = self.boundingRect()
        if self._collapsed or not self.childItems():
            path.addRect(rect)
            return path

        # Header drag handle when displayed
        if self._has_header():
            path.addRect(QRectF(0.0, 0.0, self._w, HEADER_H))

        # Left drag spine / rail grip
        if self._chrome == "rail":
            path.addRect(QRectF(0.0, 0.0, max(RAIL_PAD, 14.0), self._h))
        elif self._chrome == "seamless":
            path.addRect(QRectF(0.0, 0.0, min(68.0, self._w * 0.4), 14.0))
            path.addRect(QRectF(0.0, 0.0, 8.0, self._h))
        else:
            # Card / Page outer margin ring passes interior clicks cleanly to children
            margin = max(14.0, self._padding)
            outer = QPainterPath()
            outer.addRect(rect)
            inner_rect = rect.adjusted(margin, margin + (HEADER_H if self._has_header() else 0.0), -margin, -margin)
            if inner_rect.width() > 8.0 and inner_rect.height() > 8.0:
                inner = QPainterPath()
                inner.addRect(inner_rect)
                path.addPath(outer.subtracted(inner))
            else:
                path.addRect(rect)
        return path

    def header_rect(self) -> QRectF | None:
        if not self._has_header():
            return None
        return QRectF(0.0, 0.0, self._w, COLLAPSED_PILL_H if self._collapsed else HEADER_H)

    def _paint_pill(self, painter: QPainter) -> None:
        r = self.boundingRect().adjusted(1.0, 1.0, -1.0, -1.0)
        radius = r.height() * 0.5
        bg = QColor(34, 40, 52, 235)
        border = QColor(95, 160, 240, 210) if (self.isSelected() or self._hovered) else QColor(88, 102, 128, 180)
        painter.setPen(QPen(border, 1.4))
        painter.setBrush(bg)
        painter.drawRoundedRect(r, radius, radius)

        icon("stack").paint(painter, QRectF(r.left() + 12.0, r.center().y() - 8.0, 16.0, 16.0).toRect())

        font = QFont()
        font.setPointSizeF(10.5)
        font.setWeight(QFont.DemiBold)
        painter.setFont(font)
        painter.setPen(QColor(232, 238, 248))
        title = self._title.strip() or "Document Stack"
        text_rect = QRectF(r.left() + 34.0, r.top(), max(20.0, r.width() - 78.0), r.height())
        painter.drawText(text_rect, Qt.AlignVCenter | Qt.AlignLeft, title)

        count = sum(1 for c in self.childItems() if hasattr(c, "node_name"))
        badge_text = str(count)
        badge_rect = QRectF(r.right() - 36.0, r.center().y() - 9.0, 24.0, 18.0)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(91, 155, 240, 65))
        painter.drawRoundedRect(badge_rect, 9.0, 9.0)
        painter.setPen(QColor(170, 206, 250))
        painter.drawText(badge_rect, Qt.AlignCenter, badge_text)

    def paint_content(self, painter: QPainter, _option: Any, _widget: Any = None) -> None:
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, True)

        if self._collapsed:
            self._paint_pill(painter)
            painter.restore()
            return

        r = self.boundingRect()
        selected = self.isSelected()
        hovered = self._hovered

        if self._chrome == "seamless":
            if selected or hovered or not self.childItems():
                pen = QPen(QColor(91, 155, 240, 145 if selected else 75), 1.0, Qt.DashLine)
                painter.setPen(pen)
                painter.setBrush(Qt.NoBrush)
                painter.drawRoundedRect(r.adjusted(0.5, 0.5, -0.5, -0.5), 6.0, 6.0)

                spine_col = QColor(91, 155, 240, 210 if selected else 135)
                painter.setPen(Qt.NoPen)
                painter.setBrush(spine_col)
                painter.drawRoundedRect(QRectF(2.0, 8.0, 3.0, max(16.0, r.height() - 16.0)), 1.5, 1.5)

                grip_rect = QRectF(8.0, 2.0, 36.0, 10.0)
                painter.setBrush(QColor(40, 48, 64, 210))
                painter.drawRoundedRect(grip_rect, 5.0, 5.0)
                painter.setBrush(QColor(190, 210, 240, 200))
                for dx in (14.0, 22.0, 30.0):
                    painter.drawEllipse(QPointF(dx, 7.0), 1.3, 1.3)

        elif self._chrome == "rail":
            spine_col = QColor(91, 155, 240, 215 if selected else 140)
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(self._color_rgb[0], self._color_rgb[1], self._color_rgb[2], int(70 * self._fill_opacity)))
            painter.drawRoundedRect(QRectF(0.0, 0.0, 10.0, r.height()), 5.0, 5.0)
            painter.setBrush(spine_col)
            painter.drawRoundedRect(QRectF(2.5, 6.0, 4.0, max(18.0, r.height() - 12.0)), 2.0, 2.0)

        elif self._chrome == "card":
            alpha = int(255 * self._fill_opacity)
            bg = QColor(self._color_rgb[0], self._color_rgb[1], self._color_rgb[2], alpha)
            border = QColor(110, 170, 250, 210) if selected else QColor(255, 255, 255, 34)
            painter.setPen(QPen(border, 1.3 if selected else 1.0))
            painter.setBrush(bg)
            painter.drawRoundedRect(r.adjusted(0.5, 0.5, -0.5, -0.5), 10.0, 10.0)

        elif self._chrome == "page":
            is_default = (self._color_rgb == [33, 38, 48])
            if is_default:
                bg = QColor(246, 247, 250, int(255 * max(0.85, self._fill_opacity)))
                border = QColor(80, 145, 235, 220) if selected else QColor(186, 194, 210, 220)
            else:
                bg = QColor(self._color_rgb[0], self._color_rgb[1], self._color_rgb[2], int(255 * self._fill_opacity))
                border = QColor(110, 170, 250, 210) if selected else QColor(255, 255, 255, 45)
            painter.setPen(QPen(border, 1.4 if selected else 1.0))
            painter.setBrush(bg)
            painter.drawRoundedRect(r.adjusted(0.5, 0.5, -0.5, -0.5), 4.0, 4.0)

        if self._has_header():
            is_light_page = self._chrome == "page" and self._color_rgb == [33, 38, 48]
            pad_l = 16.0 if self._chrome in ("card", "page") else (max(RAIL_PAD, 16.0) if self._chrome == "rail" else 10.0)
            hdr = QRectF(pad_l, 2.0, max(24.0, r.width() - pad_l - 12.0), HEADER_H - 4.0)
            font = QFont()
            font.setPointSizeF(11.0)
            font.setWeight(QFont.DemiBold)
            painter.setFont(font)
            painter.setPen(QColor(36, 42, 54) if is_light_page else QColor(218, 226, 240))
            label = self._title.strip() or "Document Stack"
            painter.drawText(hdr, Qt.AlignVCenter | Qt.AlignLeft, label)
            painter.setPen(QPen(QColor(0, 0, 0, 22) if is_light_page else QColor(255, 255, 255, 22), 1.0))
            painter.drawLine(QPointF(pad_l, HEADER_H - 1.0), QPointF(r.width() - pad_l, HEADER_H - 1.0))

        painter.restore()


class StackTitleOverlay(QLineEdit):
    """Inline single-line editor anchored to a ``StackItem``'s header bar on double-click."""

    def __init__(self, view: Any, item: StackItem, on_commit, on_done) -> None:
        super().__init__(view.viewport())
        self.view = view
        self.item = item
        self._on_commit = on_commit
        self._on_done = on_done
        self._finished = False

        self.setText(item._title)
        self.selectAll()
        self.setStyleSheet(
            "QLineEdit { background: #1e2430; color: #eef2fa; border: 1.5px solid #5b9bf0; "
            "border-radius: 5px; padding: 2px 8px; font-weight: 600; font-size: 12px; }"
        )
        hdr = item.header_rect() or QRectF(8.0, 2.0, min(280.0, item._w), 26.0)
        scene_r = QRectF(item.mapToScene(hdr.topLeft()), item.mapToScene(hdr.bottomRight())).normalized()
        vp_r = view.mapFromScene(scene_r).boundingRect()
        x = max(8, min(vp_r.x(), view.viewport().width() - 200))
        y = max(8, min(vp_r.y(), view.viewport().height() - 36))
        w_px = max(180, min(420, vp_r.width()))
        self.setGeometry(x, y, w_px, 28)
        self.show()
        self.setFocus()
        self.returnPressed.connect(self.commit)
        self.editingFinished.connect(self.commit)

    def keyPressEvent(self, event) -> None:  # noqa: ANN001
        if event.key() == Qt.Key_Escape:
            self.cancel()
            event.accept()
            return
        super().keyPressEvent(event)

    def commit(self) -> None:
        if self._finished:
            return
        self._finished = True
        text = self.text().strip()
        name = self.item.node_name
        self.hide()
        self.deleteLater()
        self._on_done()
        self._on_commit(name, text)

    def cancel(self) -> None:
        if self._finished:
            return
        self._finished = True
        self.hide()
        self.deleteLater()
        self._on_done()


class StackHandles:
    """Expose left/right resize handles on expanded ``StackItem``s."""

    node_type = STACK  # the gizmo looks providers up by it
    labels = {"stack_width": "Resize stack"}

    def build(self, _gizmo: Any, _view: Any, item: Any, g: dict[str, Any]) -> None:
        if not isinstance(item, StackItem):
            return None
        vp = g["corners_vp"]
        g["handles_vp"].pop("tm", None)
        g["handles_vp"].pop("bm", None)
        if item._collapsed:
            g["handles_vp"].pop("mr", None)
            g["handles_vp"].pop("ml", None)
            return None
        g["handles_vp"]["mr"] = (vp[1] + vp[2]) / 2.0
        g["handles_vp"]["ml"] = (vp[3] + vp[0]) / 2.0
        return None

    def start(self, _gizmo: Any, handle: str, _g: dict[str, Any], item: Any) -> str | None:
        if not isinstance(item, StackItem) or item._collapsed:
            return None
        return "stack_width" if handle in ("ml", "mr") else None

    def drag(self, gizmo: Any, op: dict[str, Any], m: QPointF, _modifiers: Any, _view: Any) -> None:
        item, s0, l0, _parent_inv, _rotation = op["targets"][0]
        start = op["start_rect"]
        m_local = s0.inverted()[0].map(m)
        width = m_local.x() - start.left() if op["handle"] == "mr" else start.right() - m_local.x()
        width = max(item.min_box_width(), width)
        item.set_box_width(width)
        if op["handle"] == "ml":
            shift = start.right() - width - start.left()
            item.set_local_transform(QTransform.fromTranslate(shift, 0.0) * l0)
        item._notify_moved()
        gizmo.ui.status(f"Stack width {width:.0f}px")


class StackFoldButtons(FoldButtons):
    """Hover/selected fold pill toggle on ``doc_stack`` items."""

    status_collapse = "Click to collapse stack into a pill"
    status_expand = "Click to expand stack"

    def can_fold(self, name: str) -> bool:
        node = self.ui.session.scene.nodes.get(name)
        return node is not None and node.node_type == STACK and not bool(node.attrs.get("auto_row", False))

    def is_collapsed(self, name: str) -> bool:
        node = self.ui.session.scene.nodes.get(name)
        return node is not None and bool(node.attrs.get("collapsed", False))

    def collapsed(self) -> list[str]:
        return [
            item.node_name
            for item in self.ui.canvas.items.values()
            if isinstance(item, StackItem) and item._collapsed and item.isVisible()
        ]

    def count(self, name: str) -> int:
        return len(stack_children(self.ui.session.scene, name))

    def toggle(self, name: str) -> None:
        self.ui.app.run_command("stacks.collapse", name, not self.is_collapsed(name))


class StackDropController(InputHandler):
    """Visual drop preview + post-drag stack reorder / insert / split-row / detach / magnetic chain."""

    def __init__(self, ui: Any, service: Any) -> None:
        self.ui = ui
        self.service = service
        self.session = ui.session
        self.canvas = ui.canvas
        self.app = ui.app
        self._flash: tuple[str, float] | None = None  # (stack, strength 1..0) of the last drop into one
        self._flash_anim: QVariantAnimation | None = None
        self._hovered: tuple[Any, str] | None = None  # (view, stack) under the pointer

    def _world_rect(self, name: str) -> QRectF:
        node = self.session.scene.get_node(name)
        if node.node_type == STACK:
            lb = stack_bounds(node.attrs)
        elif self.service._measurer is not None:
            lb = self.service._measurer(node) or self.session.local_bounds(name) or [0.0, 0.0, 120.0, 48.0]
        else:
            lb = self.session.local_bounds(name) or [0.0, 0.0, 120.0, 48.0]
        wm = xform.Matrix.from_list(self.session.compute(name, "world_matrix"))
        r = wm.map_rect(lb)
        return QRectF(float(r[0]), float(r[1]), max(1.0, float(r[2])), max(1.0, float(r[3])))

    def _live_item_world_rect(self, name: str) -> QRectF:
        item = self.canvas.item(name)
        if item is not None:
            try:
                sr = item.sceneBoundingRect()
                if not sr.isEmpty():
                    return sr
            except RuntimeError:
                pass
        return self._world_rect(name)

    def _stack_slot_target(self, stack_name: str, dragged_name: str, drag_rect: QRectF, exclude_self: bool) -> dict[str, Any]:
        scene = self.session.scene
        s_node = scene.get_node(stack_name)
        direction = str(s_node.attrs.get("direction", "vertical"))
        children = [c for c in stack_children(scene, stack_name) if c != dragged_name]
        cx, cy = drag_rect.center().x(), drag_rect.center().y()

        # Check left/right 18% split-row zone when stack is vertical
        if direction == "vertical":
            for child_name in children:
                if not scene.has(child_name):
                    continue
                cr = self._world_rect(child_name)
                if cr.top() - 4.0 <= cy <= cr.bottom() + 4.0:
                    strip = max(14.0, cr.width() * _SPLIT_EDGE_RATIO)
                    if cr.left() <= cx <= cr.left() + strip:
                        return {
                            "kind": "split_row",
                            "target_child": child_name,
                            "dragged": dragged_name,
                            "side": "left",
                            "line": (QPointF(cr.left(), cr.top()), QPointF(cr.left(), cr.bottom())),
                        }
                    if cr.right() - strip <= cx <= cr.right():
                        return {
                            "kind": "split_row",
                            "target_child": child_name,
                            "dragged": dragged_name,
                            "side": "right",
                            "line": (QPointF(cr.right(), cr.top()), QPointF(cr.right(), cr.bottom())),
                        }

        # Standard linear slot ordering along stack axis
        sr = self._world_rect(stack_name)
        pad_l, pad_t, pad_r, pad_b = chrome_insets(s_node.attrs)
        idx = len(children)
        for i, c in enumerate(children):
            cr = self._world_rect(c)
            if direction == "horizontal":
                if cx < cr.center().x():
                    idx = i
                    break
            else:
                if cy < cr.center().y():
                    idx = i
                    break

        if not children:
            if direction == "horizontal":
                lx = sr.left() + pad_l
                line = (QPointF(lx, sr.top() + pad_t), QPointF(lx, sr.bottom() - pad_b))
            else:
                ly = sr.top() + pad_t
                line = (QPointF(sr.left() + pad_l, ly), QPointF(sr.right() - pad_r, ly))
        elif idx == 0:
            cr = self._world_rect(children[0])
            if direction == "horizontal":
                line = (QPointF(cr.left() - 4.0, cr.top()), QPointF(cr.left() - 4.0, cr.bottom()))
            else:
                line = (QPointF(sr.left() + pad_l, cr.top() - 4.0), QPointF(sr.right() - pad_r, cr.top() - 4.0))
        elif idx >= len(children):
            cr = self._world_rect(children[-1])
            if direction == "horizontal":
                line = (QPointF(cr.right() + 4.0, cr.top()), QPointF(cr.right() + 4.0, cr.bottom()))
            else:
                line = (QPointF(sr.left() + pad_l, cr.bottom() + 4.0), QPointF(sr.right() - pad_r, cr.bottom() + 4.0))
        else:
            prev_r = self._world_rect(children[idx - 1])
            next_r = self._world_rect(children[idx])
            if direction == "horizontal":
                mid_x = (prev_r.right() + next_r.left()) * 0.5
                line = (QPointF(mid_x, sr.top() + pad_t), QPointF(mid_x, sr.bottom() - pad_b))
            else:
                mid_y = (prev_r.bottom() + next_r.top()) * 0.5
                line = (QPointF(sr.left() + pad_l, mid_y), QPointF(sr.right() - pad_r, mid_y))

        return {
            "kind": "reorder" if scene.get_node(dragged_name).parent == stack_name else "insert",
            "stack": stack_name,
            "dragged": dragged_name,
            "index": idx,
            "line": line,
        }

    def _overlay(self, node: Any) -> bool:
        """Whether the node lies over other items (a magnifier): dropping it near or on them stacks nothing."""
        return self.session.types.has_capability(node.node_type, CAP_OVERLAY)

    def evaluate_drop(
        self,
        dragged_name: str,
        use_live_item: bool = True,
        alt_bypass: bool = False,
    ) -> dict[str, Any] | None:
        scene = self.session.scene
        if not scene.has(dragged_name):
            return None
        drag_node = scene.get_node(dragged_name)
        if drag_node.node_type == "link":
            return None
        drag_rect = self._live_item_world_rect(dragged_name) if use_live_item else self._world_rect(dragged_name)
        cx, cy = drag_rect.center().x(), drag_rect.center().y()

        cur_parent = _parent_stack_of(scene, dragged_name)
        if cur_parent is not None:
            p_rect = self._world_rect(cur_parent)
            detach_box = p_rect.adjusted(-_DROP_DETACH_MARGIN, -_DROP_DETACH_MARGIN, _DROP_DETACH_MARGIN, _DROP_DETACH_MARGIN)
            if not detach_box.contains(QPointF(cx, cy)):
                return {
                    "kind": "detach",
                    "stack": cur_parent,
                    "dragged": dragged_name,
                    "world_pos": (drag_rect.left(), drag_rect.top()),
                    "rect": drag_rect,
                }
            if alt_bypass:
                return None
            return self._stack_slot_target(cur_parent, dragged_name, drag_rect, exclude_self=True)

        if alt_bypass or self._overlay(drag_node):
            return None

        # Loose node: check if hovering inside an eligible existing non-collapsed doc_stack
        candidates: list[tuple[int, str]] = []
        for sname, snode in scene.nodes.items():
            if snode.node_type != STACK or sname == dragged_name:
                continue
            if _is_ancestor(scene, dragged_name, sname):
                continue
            if bool(snode.attrs.get("collapsed", False)) or not bool(snode.attrs.get("visibility", True)):
                continue
            sr = self._world_rect(sname).adjusted(-10.0, -10.0, 10.0, 10.0)
            if sr.contains(QPointF(cx, cy)):
                # Prefer deeper nested stack (e.g. a card/section inside a board), or non-auto_row
                depth = 0
                cur = snode.parent
                while cur and scene.has(cur):
                    depth += 1
                    cur = scene.get_node(cur).parent
                candidates.append((depth, sname))

        if candidates:
            candidates.sort(key=lambda pair: pair[0], reverse=True)
            chosen_stack = candidates[0][1]
            return self._stack_slot_target(chosen_stack, dragged_name, drag_rect, exclude_self=False)

        if drag_node.node_type not in _CHAIN_TYPES:
            return None

        # Otherwise check 22px magnetic edge midpoint sockets against nearby loose non-link nodes
        best: tuple[float, dict[str, Any]] | None = None
        for cname, cnode in scene.nodes.items():
            if cname == dragged_name or cnode.node_type not in _CHAIN_TYPES:
                continue
            if _parent_stack_of(scene, cname) is not None:
                continue
            if _is_ancestor(scene, dragged_name, cname) or _is_ancestor(scene, cname, dragged_name):
                continue
            if not bool(cnode.attrs.get("visibility", True)):
                continue
            cr = self._world_rect(cname)
            checks = (
                ("below", QPointF(cr.center().x(), cr.bottom()), QPointF(drag_rect.center().x(), drag_rect.top()),
                 (QPointF(cr.left(), cr.bottom()), QPointF(cr.right(), cr.bottom()))),
                ("above", QPointF(cr.center().x(), cr.top()), QPointF(drag_rect.center().x(), drag_rect.bottom()),
                 (QPointF(cr.left(), cr.top()), QPointF(cr.right(), cr.top()))),
                ("right", QPointF(cr.right(), cr.center().y()), QPointF(drag_rect.left(), drag_rect.center().y()),
                 (QPointF(cr.right(), cr.top()), QPointF(cr.right(), cr.bottom()))),
                ("left", QPointF(cr.left(), cr.center().y()), QPointF(drag_rect.right(), drag_rect.center().y()),
                 (QPointF(cr.left(), cr.top()), QPointF(cr.left(), cr.bottom()))),
            )
            for side, p_cand, p_drag, line in checks:
                dist = math.hypot(p_cand.x() - p_drag.x(), p_cand.y() - p_drag.y())
                if dist <= _CHAIN_SOCKET_DIST and (best is None or dist < best[0]):
                    best = (
                        dist,
                        {
                            "kind": "chain",
                            "anchor": cname,
                            "dragged": dragged_name,
                            "side": side,
                            "line": line,
                            "socket": p_cand,
                        },
                    )
        return best[1] if best is not None else None

    # ---- What a drop does, in words and on the canvas -------------------------------------------

    def _shown_stack(self, name: str | None) -> str | None:
        """The stack the user knows ``name`` (a stack) as: a side-by-side row made by a drop is part of the one around it."""
        scene = self.session.scene
        while name and bool(scene.get_node(name).attrs.get("auto_row", False)):
            outer = _parent_stack_of(scene, name)
            if outer is None:
                break
            name = outer
        return name

    def stack_holding(self, name: str) -> str | None:
        return self._shown_stack(_parent_stack_of(self.session.scene, name))

    def _count(self, stack: str) -> int:
        scene = self.session.scene
        return sum(self._count(c) if scene.get_node(c).attrs.get("auto_row", False) else 1
                   for c in stack_children(scene, stack))

    def _title(self, stack: str) -> str:
        title = str(self.session.scene.get_node(stack).attrs.get("title", "") or "").strip()
        return f"\u201c{title}\u201d" if title else "stack"

    def describe_drop(self, intent: dict[str, Any]) -> tuple[str, QColor, str | None]:
        """What letting go now does: (words, color, the item or stack it joins or leaves)."""
        scene = self.session.scene
        kind, dragged = intent["kind"], intent["dragged"]
        if kind == "detach":
            stack = self._shown_stack(intent["stack"])
            return f"Take out of {self._title(stack)}", _LEAVE_COLOR, stack
        if kind == "chain" and scene.get_node(intent["anchor"]).node_type != STACK:
            return f"New stack with {intent['anchor']}", _JOIN_COLOR, intent["anchor"]
        if kind == "split_row":
            stack = self.stack_holding(intent["target_child"])
        else:
            stack = self._shown_stack(intent["anchor"] if kind == "chain" else intent["stack"])
        stays = self.stack_holding(dragged) == stack
        beside = f", beside {intent['target_child']}" if kind == "split_row" else ""
        if stays:
            return f"Move within {self._title(stack)}{beside}", _MOVE_COLOR, stack
        return f"Add to {self._title(stack)}{beside}", _JOIN_COLOR, stack

    def _active_drag_name(self) -> str | None:
        if self.app.tools.active_id != "select" or not self.canvas.interacting or self.canvas.drop_claim:
            return None
        tool = self.app.tools.active
        op = getattr(tool, "op", None)
        if not isinstance(op, dict) or op.get("kind") != "move":
            return None
        zone = getattr(tool, "zone", None)
        if zone is not None and zone.armed:
            return None  # still a click: nothing moves yet
        names = [n for n in self.session.selection.names if self.session.scene.has(n)]
        return names[0] if len(names) == 1 else None

    @staticmethod
    def _viewport_rect(view: Any, rect: QRectF) -> QRectF:
        return QRectF(view.mapFromScene(rect).boundingRect())

    @staticmethod
    def _tinted(color: QColor, alpha: int) -> QColor:
        c = QColor(color)
        c.setAlpha(alpha)
        return c

    def _paint_frame(self, view: Any, painter: QPainter, rect: QRectF, color: QColor, strength: float = 1.0) -> QRectF:
        box = self._viewport_rect(view, rect).adjusted(-5.0, -5.0, 5.0, 5.0)
        painter.setPen(QPen(self._tinted(color, int(235 * strength)), 2.5))
        painter.setBrush(self._tinted(color, int(38 * strength)))
        painter.drawRoundedRect(box, 7.0, 7.0)
        return box

    @staticmethod
    def _paint_label(view: Any, painter: QPainter, text: str, hint: str, anchor: QPointF, color: QColor) -> None:
        """A pill centered above ``anchor`` (viewport), kept inside the view."""
        font = QFont(painter.font())
        font.setPointSizeF(10.5)
        font.setWeight(QFont.DemiBold)
        painter.setFont(font)
        metrics = painter.fontMetrics()
        text_w = metrics.horizontalAdvance(text)
        hint_w = metrics.horizontalAdvance(hint) + 12 if hint else 0
        size = view.viewport().rect()
        w_, h_ = text_w + hint_w + 46.0, metrics.height() + 12.0
        pill = QRectF(anchor.x() - w_ * 0.5, anchor.y() - h_ - 10.0, w_, h_)
        pill.moveLeft(max(8.0, min(pill.left(), size.width() - w_ - 8.0)))
        pill.moveTop(max(8.0, min(pill.top(), size.height() - h_ - 8.0)))
        painter.setPen(QPen(color, 1.5))
        painter.setBrush(QColor(20, 24, 32, 240))
        painter.drawRoundedRect(pill, h_ * 0.5, h_ * 0.5)
        icon("stack").paint(painter, QRectF(pill.left() + 12.0, pill.center().y() - 8.0, 16.0, 16.0).toRect())
        painter.setPen(QColor(238, 243, 250))
        painter.drawText(QRectF(pill.left() + 34.0, pill.top(), text_w + 2.0, h_), Qt.AlignVCenter | Qt.AlignLeft, text)
        if hint:
            painter.setPen(QColor(150, 160, 178))
            painter.drawText(QRectF(pill.left() + 46.0 + text_w, pill.top(), hint_w, h_),
                             Qt.AlignVCenter | Qt.AlignLeft, hint)

    def paint(self, view: Any, painter: QPainter) -> None:
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, True)
        try:
            dragged = self._active_drag_name()
            if dragged:
                self._paint_intent(view, painter, dragged)
            elif not self.canvas.interacting:
                self._paint_membership(view, painter)
                self._paint_flash(view, painter)
        finally:
            painter.restore()

    def _paint_intent(self, view: Any, painter: QPainter, dragged: str) -> None:
        alt = bool(QApplication.keyboardModifiers() & Qt.AltModifier)
        intent = self.evaluate_drop(dragged, use_live_item=True, alt_bypass=alt)
        if intent is None:
            return
        text, color, target = self.describe_drop(intent)
        if target is not None:
            self._paint_frame(view, painter, self._world_rect(target), color)
        if "line" in intent:
            vp0, vp1 = (QPointF(view.mapFromScene(p)) for p in intent["line"])
            painter.setPen(QPen(color, 5.0, Qt.SolidLine, Qt.RoundCap))
            painter.drawLine(vp0, vp1)
            painter.setBrush(color)
            painter.setPen(Qt.NoPen)
            painter.drawEllipse(vp0, 5.5, 5.5)
            painter.drawEllipse(vp1, 5.5, 5.5)
        item = self._viewport_rect(view, self._live_item_world_rect(dragged))
        hint = "Alt: just move it" if color == _JOIN_COLOR else ""
        self._paint_label(view, painter, text, hint, QPointF(item.center().x(), item.top()), color)

    # ---- The frame and tab of a stack: where to grab the whole of it ---------------------------------

    def _framed(self, view: Any) -> list[tuple[str, QRectF, str, bool]]:
        """(stack, scene rect, tab text, selected) of the stacks shown with a frame: the selected ones,
        those holding something selected, and the one under the pointer."""
        if self.app.tools.active_id != "select" or self.canvas.interacting or not view.display.show_overlays:
            return []
        scene = self.session.scene

        def describe(stack: str, selected: bool) -> tuple[str, QRectF, str, bool]:
            title = str(scene.get_node(stack).attrs.get("title", "") or "").strip() or "Stack"
            count = self._count(stack)
            return stack, self._world_rect(stack), f"{title} \u00b7 {count} item{'' if count == 1 else 's'}", selected

        def usable(stack: str | None) -> bool:
            return (stack is not None and scene.has(stack) and view.display.shows(stack)
                    and not bool(scene.get_node(stack).attrs.get("collapsed", False)))

        def find() -> list[tuple[str, QRectF, str, bool]]:
            stacks: dict[str | None, None] = {}
            for name in self.session.selection.names:
                if scene.has(name):
                    stacks[name if scene.get_node(name).node_type == STACK else self.stack_holding(name)] = None
            return [describe(s, True) for s in stacks if usable(s)]

        framed = self.canvas.cached(("stacks.framed", frozenset(view.display.hidden)), find)
        hovered = self._hovered[1] if self._hovered is not None and self._hovered[0] is view else None
        if usable(hovered) and all(hovered != entry[0] for entry in framed):
            framed = [*framed, describe(hovered, False)]
        return framed

    @staticmethod
    def _tab_font(view: Any) -> QFont:
        font = QFont(view.font())
        font.setPointSizeF(9.0)
        font.setWeight(QFont.DemiBold)
        return font

    def _frame_and_tab(self, view: Any, rect: QRectF, text: str) -> tuple[QRectF, QRectF]:
        """The frame and its tab, in viewport coordinates (the tab stays in view while the frame is)."""
        box = self._viewport_rect(view, rect).adjusted(-5.0, -5.0, 5.0, 5.0)
        metrics = QFontMetricsF(self._tab_font(view))
        tab = QRectF(box.left(), box.top() - metrics.height() - 9.0, metrics.horizontalAdvance(text) + 46.0,
                     metrics.height() + 8.0)
        size = view.viewport().rect()
        if box.intersects(QRectF(size)):
            tab.moveLeft(max(min(tab.left(), size.width() - tab.width() - 4.0), 4.0))
            tab.moveTop(max(tab.top(), 4.0))
        return box, tab

    def pick(self, view: Any, pos: Any) -> Any:
        """``canvas.pickers``: the stack whose tab or frame line is at a viewport position."""
        p = QPointF(pos)
        for stack, rect, text, _selected in self._framed(view):
            box, tab = self._frame_and_tab(view, rect, text)
            on_line = box.adjusted(-4.0, -4.0, 4.0, 4.0).contains(p) and not box.adjusted(4.0, 4.0, -4.0, -4.0).contains(p)
            if tab.contains(p) or on_line:
                item = self.canvas.item(stack)
                if item is not None and item.flags() & QGraphicsItem.ItemIsSelectable:
                    return item
        return None

    def hover(self, e: PointerEvent) -> None:
        held = self._hovered[1] if self._hovered is not None and self._hovered[0] is e.view else None
        if self.pick(e.view, e.pos.toPoint()) is not None:
            e.set_cursor(Qt.SizeAllCursor)
            self.ui.status("Drag to move the whole stack, click to select it")
            return
        item = e.view.top_item_at(e.pos.toPoint())
        stack = None
        if item is not None and self.session.scene.has(item.node_name):
            stack = item.node_name if isinstance(item, StackItem) else self.stack_holding(item.node_name)
        elif held is not None and self.session.scene.has(held):
            # In a gap between items, or on the way to the tab: keep what is shown.
            near = self._viewport_rect(e.view, self._world_rect(held)).adjusted(-10.0, -12.0, 10.0, 10.0)
            stack = held if near.contains(e.pos) else None
        if stack != held:
            self._hovered = (e.view, stack) if stack is not None else None
            e.view.viewport().update()

    def leave(self, view: Any) -> None:
        if self._hovered is not None and self._hovered[0] is view:
            self._hovered = None
            if isValid(view):
                view.viewport().update()

    def _paint_membership(self, view: Any, painter: QPainter) -> None:
        for _stack, rect, text, selected in self._framed(view):
            box, tab = self._frame_and_tab(view, rect, text)
            painter.setPen(QPen(self._tinted(_MOVE_COLOR, 190 if selected else 110), 1.5, Qt.DashLine))
            painter.setBrush(Qt.NoBrush)
            painter.drawRoundedRect(box, 7.0, 7.0)
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(38, 70, 112, 240))
            painter.drawRoundedRect(tab, 5.0, 5.0)
            painter.setBrush(QColor(190, 210, 240, 200))  # grip dots: this is something to drag
            for dx in (8.0, 12.0):
                for dy in (-4.0, 0.0, 4.0):
                    painter.drawEllipse(QPointF(tab.left() + dx, tab.center().y() + dy), 1.1, 1.1)
            icon("stack").paint(painter, QRectF(tab.left() + 19.0, tab.center().y() - 7.0, 14.0, 14.0).toRect())
            painter.setFont(self._tab_font(view))
            painter.setPen(QColor(225, 236, 250))
            painter.drawText(tab.adjusted(38.0, 0.0, 0.0, 0.0), Qt.AlignVCenter | Qt.AlignLeft, text)

    # ---- After the drop ---------------------------------------------------------------------------

    def stop_flash(self) -> None:
        self._flash = None
        if self._flash_anim is not None:
            self._flash_anim.stop()

    def _start_flash(self, stack: str) -> None:
        self.stop_flash()
        self._flash = (stack, 1.0)
        if self._flash_anim is None:
            self._flash_anim = QVariantAnimation()
            self._flash_anim.setStartValue(1.0)
            self._flash_anim.setEndValue(0.0)
            self._flash_anim.setDuration(_FLASH_MS)
            self._flash_anim.valueChanged.connect(self._fade_flash)
        self._flash_anim.start()

    def _fade_flash(self, value: Any) -> None:
        if self._flash is not None:
            self._flash = (self._flash[0], float(value)) if float(value) > 0.0 else None
            self.app.update_views()

    def _paint_flash(self, view: Any, painter: QPainter) -> None:
        if self._flash is None or not self.session.scene.has(self._flash[0]):
            return
        stack, strength = self._flash
        if view.display.shows(stack):
            self._paint_frame(view, painter, self._world_rect(stack), _JOIN_COLOR, strength)

    def _confirm(self, dragged: str, before: str | None, new: bool) -> None:
        """Say what the drop did when the item went into or out of a stack."""
        after = self.stack_holding(dragged) if self.session.scene.has(dragged) else None
        if after == before:
            return
        if after is None:
            self.ui.toast("Taken out of the stack")
            return
        self._start_flash(after)
        count = self._count(after)
        what = "Made a new stack" if new else f"Added to {self._title(after)}"
        self.ui.toast(f"{what} \u00b7 {count} items \u00b7 Undo to take it back out")

    def _sync_qt_stack_items(self) -> None:
        scene = self.session.scene
        for name, node in scene.nodes.items():
            if node.node_type != STACK:
                continue
            s_item = self.canvas.item(name)
            if s_item is not None:
                attrs = node.attrs
                if hasattr(s_item, "update_live_attrs"):
                    s_item.update_live_attrs(attrs)
                self.canvas.apply_node_transform(s_item, attrs)
            for cname in scene.children_of(name):
                if not scene.has(cname):
                    continue
                c_item = self.canvas.item(cname)
                # A child that just joined is still placed on the board until the refresh moves it into the
                # stack's item: its new position, relative to the stack, would flash it somewhere else.
                if c_item is not None and s_item is not None and c_item.parentItem() is s_item:
                    c_attrs = scene.get_node(cname).attrs
                    if hasattr(c_item, "update_live_attrs"):
                        c_item.update_live_attrs(c_attrs)
                    self.canvas.apply_node_transform(c_item, c_attrs)

    def after_edit(self, label: str, committed: list[str]) -> None:
        if not committed:
            return
        moved = None
        if label == "Move" and not self.canvas.drop_claim:
            alt = bool(QApplication.keyboardModifiers() & Qt.AltModifier)
            if len(committed) == 1:
                dragged = committed[0]
                intent = self.evaluate_drop(dragged, use_live_item=False, alt_bypass=alt)
                if intent is not None:
                    kind = intent["kind"]
                    new = kind == "chain" and self.session.scene.get_node(intent["anchor"]).node_type != STACK
                    moved = (dragged, self.stack_holding(dragged), new)
                    if kind == "detach":
                        self.session.run("stacks.remove", dragged, None, list(intent["world_pos"]))
                    elif kind == "split_row":
                        self.session.run("stacks.split_row", intent["target_child"], dragged, intent["side"])
                    elif kind == "reorder":
                        self.session.run("stacks.reorder", intent["stack"], dragged, intent["index"])
                    elif kind == "insert":
                        self.session.run("stacks.insert", intent["stack"], dragged, intent["index"])
                    elif kind == "chain":
                        self.session.run("stacks.chain", intent["anchor"], dragged, intent["side"])

        self.service.tidy(force=True)
        self._sync_qt_stack_items()
        if moved is not None:
            self._confirm(*moved)


class StackSeamInserter(InputHandler):
    """Subtle ``+`` seam button inside stacks to append/insert new blocks at any seam."""

    BTN_R = 9.0

    def __init__(self, ui: Any, service: Any) -> None:
        self.ui = ui
        self.service = service
        self.session = ui.session
        self.canvas = ui.canvas
        self.app = ui.app
        self._hover_target: tuple[Any, str, int, QPointF] | None = None  # (view, stack, index, scene_pt)
        self._pressed = False

    def _find_seam(self, view: Any, scene_pos: QPointF) -> tuple[str, int, QPointF] | None:
        if self.app.tools.active_id != "select" or self.canvas.interacting or not view.display.show_overlays:
            return None
        scene = self.session.scene
        sx, sy = scene_pos.x(), scene_pos.y()

        for sname, snode in scene.nodes.items():
            if snode.node_type != STACK or bool(snode.attrs.get("collapsed", False)) or bool(snode.attrs.get("auto_row", False)):
                continue
            if str(snode.attrs.get("direction", "vertical")) != "vertical":
                continue
            if not bool(snode.attrs.get("visibility", True)):
                continue
            wm = xform.Matrix.from_list(self.session.compute(sname, "world_matrix"))
            sb = stack_bounds(snode.attrs)
            sr = wm.map_rect(sb)
            s_left, s_top, s_w, s_h = float(sr[0]), float(sr[1]), float(sr[2]), float(sr[3])
            if sx < s_left - 8.0 or sx > s_left + s_w + 8.0:
                continue
            if sy < s_top - 4.0 or sy > s_top + s_h + 18.0:
                continue

            children = stack_children(scene, sname)
            if not children:
                return (sname, 0, QPointF(s_left + s_w * 0.5, s_top + s_h * 0.5))

            rects: list[QRectF] = []
            for cname in children:
                if not scene.has(cname):
                    continue
                cn = scene.get_node(cname)
                lb = stack_bounds(cn.attrs) if cn.node_type == STACK else (self.session.local_bounds(cname) or [0.0, 0.0, 120.0, 48.0])
                cr = xform.Matrix.from_list(self.session.compute(cname, "world_matrix")).map_rect(lb)
                rects.append(QRectF(float(cr[0]), float(cr[1]), float(cr[2]), float(cr[3])))

            if not rects:
                continue

            seams: list[tuple[int, float]] = [(0, rects[0].top() - 4.0)]
            for idx in range(len(rects) - 1):
                seams.append((idx + 1, (rects[idx].bottom() + rects[idx + 1].top()) * 0.5))
            seams.append((len(rects), rects[-1].bottom() + 6.0))

            for idx, seam_y in seams:
                if abs(sy - seam_y) <= _SEAM_HIT_HALF:
                    return (sname, idx, QPointF(s_left + s_w * 0.5, seam_y))
        return None

    def _button_rect(self, view: Any, scene_pt: QPointF) -> QRectF:
        vp_pt = QPointF(view.mapFromScene(scene_pt))
        return QRectF(vp_pt.x() - self.BTN_R, vp_pt.y() - self.BTN_R, 2 * self.BTN_R, 2 * self.BTN_R)

    def hover(self, e: PointerEvent) -> None:
        prev = self._hover_target
        found = self._find_seam(e.view, e.scene_pos)
        if found is None:
            if prev is not None:
                self._hover_target = None
                if isValid(prev[0]):
                    prev[0].viewport().update()
            return
        stack_name, idx, scene_pt = found
        self._hover_target = (e.view, stack_name, idx, scene_pt)
        btn = self._button_rect(e.view, scene_pt)
        if btn.contains(e.pos):
            e.set_cursor(Qt.PointingHandCursor)
            self.ui.status("Click to insert a block into this stack")
        e.view.viewport().update()

    def leave(self, view: Any) -> None:
        if self._hover_target is not None and self._hover_target[0] is view:
            self._hover_target = None
            if isValid(view):
                view.viewport().update()

    def pointer(self, e: PointerEvent) -> str | None:
        if self._pressed:
            if e.kind == "release":
                self._pressed = False
            return HANDLED
        if e.kind != "press" or e.button != Qt.LeftButton or self._hover_target is None:
            return None
        view, stack_name, idx, scene_pt = self._hover_target
        if view is not e.view:
            return None
        if not self._button_rect(view, scene_pt).contains(e.pos):
            return None
        self._pressed = True
        QTimer.singleShot(0, lambda v=view, s=stack_name, i=idx, g=e.global_pos.toPoint(): self._open_insert_menu(v, s, i, g))
        return HANDLED

    def _open_insert_menu(self, view: Any, stack_name: str, index: int, global_pos: Any) -> None:
        if not self.session.scene.has(stack_name):
            return
        menu = QMenu(view)
        act_md = menu.addAction(icon("markdown"), "Markdown Block")
        act_code = menu.addAction(icon("code"), "Code Block") if self.session.scene.types.get("annotation_code") is not None else None
        act_txt = menu.addAction(icon("text"), "Text Note")
        act_img = menu.addAction(icon("image"), "Image…")
        menu.addSeparator()
        act_row = menu.addAction(icon("stack_row"), "Side-by-Side Row (2 Markdown)")
        act_sec = menu.addAction(icon("stack"), "Nested Section Stack")

        chosen = menu.exec(global_pos)
        if chosen is None:
            return

        w = float(self.session.scene.get_node(stack_name).attrs.get("width", DEFAULT_WIDTH))
        if chosen is act_md:
            md = self.app.run_command("markdown.create", "", translate=[0.0, 0.0], width=w)
            self.app.run_command("stacks.insert", stack_name, md, index)
            self.canvas.refresh(force=True)
            self.session.selection.set([md])
            if self.session.commands.exists("markdown.edit_inline"):
                QTimer.singleShot(0, lambda m=md: self.app.run_command("markdown.edit_inline", m))
        elif chosen is act_code and act_code is not None:
            code_n = self.app.run_command("create_node", "annotation_code", translate=[0.0, 0.0], code="", language="python", width=w)
            self.app.run_command("stacks.insert", stack_name, code_n, index)
            self.canvas.refresh(force=True)
            self.session.selection.set([code_n])
        elif chosen is act_txt:
            txt = self.app.run_command("create_node", "annotation_text", translate=[0.0, 0.0], text="Note", text_width=w)
            self.app.run_command("stacks.insert", stack_name, txt, index)
            self.canvas.refresh(force=True)
            self.session.selection.set([txt])
        elif chosen is act_img:
            path, _ = QFileDialog.getOpenFileName(
                self.app.main_window(),
                "Insert Image into Stack",
                str(self.session.base_dir()),
                "Images (*.png *.jpg *.jpeg *.webp *.bmp *.gif *.exr *.tif *.tiff);;All files (*)",
            )
            if path:
                imgs = self.session.services.get("images")
                if imgs is not None:
                    img_n = imgs.create_from_path(Path(path), 0.0, 0.0, centered=True)
                    self.app.run_command("stacks.insert", stack_name, img_n, index)
                    self.canvas.refresh(force=True)
                    self.session.selection.set([img_n])
        elif chosen is act_row:
            md_l = self.app.run_command("markdown.create", "### Left", translate=[0.0, 0.0], width=w * 0.48)
            md_r = self.app.run_command("markdown.create", "### Right", translate=[0.0, 0.0], width=w * 0.48)
            self.app.run_command("stacks.insert", stack_name, md_l, index)
            self.app.run_command("stacks.split_row", md_l, md_r, "right")
            self.canvas.refresh(force=True)
            self.session.selection.set([md_l])
        elif chosen is act_sec:
            sec = self.app.run_command("stacks.create", 0.0, 0.0, "vertical", "card", "Section", w, DEFAULT_GAP, True)
            self.app.run_command("stacks.insert", stack_name, sec, index)
            self.canvas.refresh(force=True)
            self.session.selection.set([sec])

    def paint(self, view: Any, painter: QPainter) -> None:
        if self._hover_target is None or self._hover_target[0] is not view:
            return
        if not self.app.tools.active_id == "select" or self.canvas.interacting or not view.display.show_overlays:
            return
        _v, sname, _idx, scene_pt = self._hover_target
        if not self.session.scene.has(sname):
            return
        btn = self._button_rect(view, scene_pt)
        wm = xform.Matrix.from_list(self.session.compute(sname, "world_matrix"))
        sr = wm.map_rect(stack_bounds(self.session.scene.get_node(sname).attrs))
        vl = view.mapFromScene(QPointF(float(sr[0]), scene_pt.y())).x()
        vr = view.mapFromScene(QPointF(float(sr[0] + sr[2]), scene_pt.y())).x()
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setPen(QPen(QColor(91, 155, 240, 120), 1.2, Qt.DashLine))
        painter.drawLine(QPointF(vl + 8.0, btn.center().y()), QPointF(btn.left() - 4.0, btn.center().y()))
        painter.drawLine(QPointF(btn.right() + 4.0, btn.center().y()), QPointF(vr - 8.0, btn.center().y()))
        painter.setPen(QPen(QColor(91, 155, 240, 230), 1.4))
        painter.setBrush(QColor(24, 30, 42, 235))
        painter.drawEllipse(btn)
        icon("plus").paint(painter, btn.adjusted(3.0, 3.0, -3.0, -3.0).toRect())
        painter.restore()


class StackSection(w.InspectorSection):
    """Attribute Editor section for ``doc_stack``."""

    def __init__(self, ui: Any, parent: Any) -> None:
        super().__init__("stacks", "Document Stack", parent)
        self.ui = ui
        self._updating = False
        self._names: list[str] = []
        body = self.body

        self.title_edit = QLineEdit(body)
        self.title_edit.setPlaceholderText("Optional section heading")
        self.dir_combo = w.make_combo(DIRECTION_CHOICES, body)
        self.chrome_combo = w.make_combo(CHROME_CHOICES, body)
        self.show_hdr_check = QCheckBox("Show header bar", body)
        self.width_spin = w.make_spin(body, minimum=MIN_WIDTH, maximum=4000.0, step=10.0, default=DEFAULT_WIDTH,
                                      soft_range=(200.0, 1200.0))
        self.row_h_spin = w.make_spin(body, minimum=MIN_ROW_HEIGHT, maximum=2400.0, step=10.0, default=DEFAULT_ROW_HEIGHT,
                                      soft_range=(80.0, 640.0))
        self.gap_spin = w.make_spin(body, minimum=0.0, maximum=200.0, step=2.0, default=DEFAULT_GAP,
                                    soft_range=(0.0, 48.0))
        self.pad_spin = w.make_spin(body, minimum=0.0, maximum=160.0, step=2.0, default=0.0,
                                    soft_range=(0.0, 48.0))
        self.align_combo = w.make_combo(ALIGN_CHOICES, body)
        self.fit_combo = w.make_combo(FIT_CHOICES, body)
        self._color = QColor(33, 38, 48)
        self.color_btn = w.make_tool_button("", "Stack chrome color", width=32, parent=body)
        self.opacity_spin = w.make_spin(body, minimum=0.0, maximum=1.0, step=0.05, default=0.9, soft_range=(0.0, 1.0))
        self.opacity_spin.setDecimals(2)
        self.collapsed_check = QCheckBox("Collapsed pill", body)

        self.reflow_btn = w.make_tool_button("Reflow", "Recalculate stack flow", width=62, parent=body)
        self.export_btn = w.make_tool_button("Export .md…", "Export stack to Markdown file", width=86, parent=body)
        self.pages_btn = w.make_tool_button("Print Pages", "Create PDF print pages over stack", width=84, parent=body)

        form = self.form
        form.addRow("Title", self.title_edit)
        form.addRow("Direction", self.dir_combo)
        form.addRow("Style", self.chrome_combo)
        form.addRow("", self.show_hdr_check)
        form.addRow("Width", self.width_spin)
        form.addRow("Row height", self.row_h_spin)
        form.addRow("Gap", self.gap_spin)
        form.addRow("Padding", self.pad_spin)
        form.addRow("Align", self.align_combo)
        form.addRow("Auto-fit", self.fit_combo)
        form.addRow("Surface", w.hrow(body, self.color_btn, QLabel("Alpha", body), self.opacity_spin))
        form.addRow("", self.collapsed_check)
        form.addRow(w.hrow(body, self.reflow_btn, self.export_btn, self.pages_btn))

        self.title_edit.editingFinished.connect(lambda: self._set({"title": self.title_edit.text().strip()}, "Stack title"))
        self.dir_combo.currentIndexChanged.connect(lambda _i: self._set({"direction": self.dir_combo.currentData()}, "Stack direction"))
        self.chrome_combo.currentIndexChanged.connect(lambda _i: self._set({"chrome": self.chrome_combo.currentData()}, "Stack chrome"))
        self.show_hdr_check.toggled.connect(lambda on: self._set({"show_header": on}, "Stack header"))
        for spin, attr, lbl in (
            (self.width_spin, "width", "Stack width"),
            (self.row_h_spin, "row_height", "Row height"),
            (self.gap_spin, "gap", "Stack gap"),
            (self.pad_spin, "padding", "Stack padding"),
            (self.opacity_spin, "fill_opacity", "Stack opacity"),
        ):
            spin.editingFinished.connect(lambda s=spin, a=attr, lb=lbl: self._set({a: round(s.value(), 2)}, lb))
            w.bind_edits(ui.app, spin, lambda _v, s=spin, a=attr, lb=lbl: self._set({a: round(s.value(), 2)}, lb), lbl, commit=False)
        self.align_combo.currentIndexChanged.connect(lambda _i: self._set({"align": self.align_combo.currentData()}, "Stack align"))
        self.fit_combo.currentIndexChanged.connect(lambda _i: self._set({"fit_children": self.fit_combo.currentData()}, "Stack fit"))
        self.color_btn.clicked.connect(self._pick_color)
        self.collapsed_check.toggled.connect(lambda on: self._set({"collapsed": on}, "Collapse stack"))
        self.reflow_btn.clicked.connect(lambda: ui.app.run_command("stacks.reflow", self._names[0] if len(self._names) == 1 else None))
        self.export_btn.clicked.connect(lambda: ui.app.run_command("stacks.export_dialog", self._names[0] if self._names else None))
        self.pages_btn.clicked.connect(lambda: ui.app.run_command("stacks.create_pages_ui", self._names[0] if self._names else None))

    def _set(self, updates: dict[str, Any], _label: str) -> None:
        if self._updating or not self._names:
            return
        self.ui.app.run_command("stacks.set_attrs", updates, self._names)

    def _pick_color(self) -> None:
        def live(color: QColor) -> None:
            self._color = color
            w.swatch(self.color_btn, self._color)
            self._set({"color": w.rgb(color)}, "Stack color")

        w.pick_color_live(self.ui.app, self.window(), self._color, "Stack color", live, "Stack color")

    def refresh(self, info: SelectionInfo) -> None:
        self._names = [n["name"] for n in info.nodes if n["type"] == STACK]
        attrs = info.nodes[0]["attrs"] if info.nodes else {}
        multi = len(self._names) > 1
        self._updating = True
        try:
            self.title_edit.setEnabled(not multi)
            self.title_edit.setText("" if multi else str(attrs.get("title", "") or ""))
            w.set_combo(self.dir_combo, attrs.get("direction", "vertical"))
            w.set_combo(self.chrome_combo, attrs.get("chrome", "seamless"))
            self.show_hdr_check.setChecked(bool(attrs.get("show_header", False)))
            self.width_spin.setValue(float(attrs.get("width", DEFAULT_WIDTH)))
            self.row_h_spin.setValue(float(attrs.get("row_height", DEFAULT_ROW_HEIGHT)))
            self.gap_spin.setValue(float(attrs.get("gap", DEFAULT_GAP)))
            self.pad_spin.setValue(float(attrs.get("padding", 0.0)))
            w.set_combo(self.align_combo, attrs.get("align", "stretch"))
            w.set_combo(self.fit_combo, attrs.get("fit_children", "width"))
            self._color = w.color_from(attrs.get("color", [33, 38, 48]))
            w.swatch(self.color_btn, self._color)
            self.opacity_spin.setValue(float(attrs.get("fill_opacity", 0.9)))
            self.collapsed_check.setChecked(bool(attrs.get("collapsed", False)))
            self.export_btn.setEnabled(len(self._names) == 1)
            self.pages_btn.setEnabled(len(self._names) == 1 and self.ui.session.commands.exists("pages.create"))
        finally:
            self._updating = False

    def on_item_changed(self, item: Any) -> None:
        if isinstance(item, StackItem) and item.node_name in self._names:
            self._updating = True
            try:
                self.width_spin.setValue(float(item._w))
            finally:
                self._updating = False


def activate_ui(ui: Any) -> None:
    session = ui.session
    scene = session.scene
    canvas = ui.canvas
    app = ui.app
    service = session.services.require("stacks")

    # Wire live UI Qt measurer and drag-deferral
    service.set_measurer(_make_ui_measurer(session, canvas))
    service.set_defer_tidy(lambda: bool(canvas.interacting))
    ui.track(lambda: (service.set_measurer(None), service.set_defer_tidy(None)))

    title_overlay: list[StackTitleOverlay | None] = [None]

    def close_title_overlay() -> None:
        ov = title_overlay[0]
        if ov is not None and isValid(ov):
            ov.commit()
        title_overlay[0] = None

    def factory(doc: Any, node: dict[str, Any]) -> StackItem:
        item = StackItem(node["name"], doc)
        item.apply_attrs(node.get("attrs", {}))
        return item

    def describe(_name: str, node: dict[str, Any]) -> list[str]:
        attrs = node.get("attrs", {})
        parts = [str(attrs.get("chrome", "seamless")).capitalize(), str(attrs.get("direction", "vertical"))]
        title = str(attrs.get("title", "") or "").strip()
        if title:
            parts.insert(0, f'"{title}"')
        return parts

    def post_sync(item: Any, node: dict[str, Any]) -> None:
        if not isinstance(item, StackItem):
            return
        attrs = node.get("attrs", {})
        collapsed = bool(attrs.get("collapsed", False))
        for ch in item.childItems():
            cname = getattr(ch, "node_name", None)
            if not cname or not scene.has(cname):
                continue
            vis = False if collapsed else bool(scene.get_node(cname).attrs.get("visibility", True))
            ch.setVisible(vis)

    def double_click(view: Any, item: Any) -> bool:
        if not isinstance(item, StackItem) or item.locked:
            return False
        if item._collapsed:
            app.run_command("stacks.collapse", item.node_name, False)
            return True
        if item.header_rect() is not None:
            close_title_overlay()
            title_overlay[0] = StackTitleOverlay(
                view,
                item,
                lambda n, t: app.run_command("set_attrs", n, {"title": t}),
                lambda: title_overlay.__setitem__(0, None),
            )
            return True
        return False

    ui.node_ui(
        STACK,
        factory=factory,
        label="Document stack",
        icon="stack",
        badge=("#5b9bf0", "S"),
        describe=describe,
        post_sync=post_sync,
        double_click=double_click,
        live_attrs=STACK_LIVE_ATTRS,
    )

    ui.contribute("gizmo.handles", StackHandles())
    StackFoldButtons(ui).install(ui, 786, 43.2)

    controller = StackDropController(ui, service)
    ui.overlay(controller.paint, order=92)
    ui.track(controller.stop_flash)
    ui.input_handler(controller, 783)
    ui.contribute("canvas.pickers", controller.pick)
    ui.track(canvas.add_interaction_handler(controller.after_edit))

    seam = StackSeamInserter(ui, service)
    ui.input_handler(seam, 784)
    ui.overlay(seam.paint, order=94)

    ui.contribute(
        "inspector.sections",
        InspectorSection(
            "stacks",
            "Document Stack",
            30.5,
            lambda info: bool(info.nodes) and all(n["type"] == STACK for n in info.nodes),
            lambda parent, _i: StackSection(ui, parent),
        ),
    )

    # ---- UI Commands, Actions, Shortcuts & Menus --------------------------------

    def _active_stack_targets() -> tuple[str | None, list[str]]:
        sel = [n for n in session.selection.names if scene.has(n)]
        stacks = [n for n in sel if scene.get_node(n).node_type == STACK]
        if stacks:
            return stacks[0], stacks
        parents = []
        for n in sel:
            p = _parent_stack_of(scene, n)
            if p and p not in parents:
                parents.append(p)
        return (parents[0] if parents else None), parents

    def add_stack(direction: str = "vertical") -> str | None:
        pos = app.scene_pos_for_new_content()
        sname = app.run_command("stacks.create", pos.x(), pos.y(), direction, "seamless", "", DEFAULT_WIDTH, DEFAULT_GAP, True)
        canvas.refresh(force=True)
        return sname

    def wrap_vertical() -> str | None:
        return app.run_command("stacks.wrap", None, "vertical", "seamless", "")

    def wrap_horizontal() -> str | None:
        return app.run_command("stacks.wrap", None, "horizontal", "seamless", "")

    def move_up() -> bool:
        return bool(app.run_command("stacks.move_step", -1))

    def move_down() -> bool:
        return bool(app.run_command("stacks.move_step", 1))

    def detach_selected() -> int:
        children = [n for n in session.selection.names if _parent_stack_of(scene, n) is not None]
        if not children:
            raise CommandError("Select a block inside a stack to detach")
        for c in children:
            app.run_command("stacks.remove", c)
        canvas.refresh(force=True)
        return len(children)

    def add_markdown_child() -> str | None:
        stack_name, _ = _active_stack_targets()
        if not stack_name:
            raise CommandError("Select a stack or block inside a stack")
        sel = [n for n in session.selection.names if scene.has(n)]
        if sel and _parent_stack_of(scene, sel[0]) == stack_name:
            created = app.run_command("stacks.insert_markdown_after", sel[0], "")
        else:
            w = float(scene.get_node(stack_name).attrs.get("width", DEFAULT_WIDTH))
            created = app.run_command("markdown.create", "", translate=[0.0, 0.0], width=w)
            app.run_command("stacks.insert", stack_name, created, -1)
        canvas.refresh(force=True)
        return created

    def collapse_ui() -> bool:
        stack_name, _ = _active_stack_targets()
        if not stack_name:
            raise CommandError("Select a stack to collapse or expand")
        return bool(app.run_command("stacks.collapse", stack_name))

    def import_dialog() -> str | None:
        path, _ = QFileDialog.getOpenFileName(
            app.main_window(),
            "Import Markdown as Document Stack",
            str(session.base_dir()),
            "Markdown (*.md *.markdown);;All files (*)",
        )
        if not path:
            return None
        pos = app.scene_pos_for_new_content()
        sname = app.run_command("stacks.import_markdown", path, [pos.x(), pos.y()], True, "seamless", DEFAULT_WIDTH)
        if sname:
            canvas.refresh(force=True)
            ui.toast(f"Imported {Path(path).stem} stack")
        return sname

    def export_dialog(stack_name: str | None = None) -> str | None:
        target = stack_name
        if not target:
            target, _ = _active_stack_targets()
        if not target or not scene.has(target) or scene.get_node(target).node_type != STACK:
            raise CommandError("Select a document stack to export")
        title = str(scene.get_node(target).attrs.get("title", "") or "").strip() or target
        safe = "".join(c if c.isalnum() or c in " -_" else "_" for c in title).strip() or "document"
        path, _ = QFileDialog.getSaveFileName(
            app.main_window(),
            "Export Stack as Markdown",
            str(session.base_dir() / f"{safe}.md"),
            "Markdown (*.md *.markdown);;All files (*)",
        )
        if not path:
            return None
        written = app.run_command("stacks.export_markdown", target, path, True)
        if written:
            ui.toast(f"Exported {Path(written).name}")
        return written

    def create_pages_ui(stack_name: str | None = None) -> list[str]:
        target = stack_name
        if not target:
            target, _ = _active_stack_targets()
        if not target:
            raise CommandError("Select a document stack to paginate")
        created = app.run_command("stacks.create_pages", target)
        if created:
            canvas.refresh(force=True)
            ui.toast(f"Created {len(created)} print page{'s' if len(created) != 1 else ''}")
        return created

    ui.command("add", add_stack, undoable=False, echo=False)
    ui.command("wrap_vertical", wrap_vertical, undoable=False, echo=False)
    ui.command("wrap_horizontal", wrap_horizontal, undoable=False, echo=False)
    ui.command("move_up", move_up, undoable=False, echo=False)
    ui.command("move_down", move_down, undoable=False, echo=False)
    ui.command("detach_selected", detach_selected, undoable=False, echo=False)
    ui.command("add_markdown_child", add_markdown_child, undoable=False, echo=False)
    ui.command("collapse_ui", collapse_ui, undoable=False, echo=False)
    ui.command("import_dialog", import_dialog, undoable=False, echo=False)
    ui.command("export_dialog", export_dialog, undoable=False, echo=False)
    ui.command("create_pages_ui", create_pages_ui, undoable=False, echo=False)

    def collapse_label() -> str:
        sname, _ = _active_stack_targets()
        if sname and bool(scene.get_node(sname).attrs.get("collapsed", False)):
            return "Expand Stack"
        return "Collapse Stack"

    a = ui.action
    a("stacks.add", "stacks.add", "Add Document Stack", icon="stack",
      keywords="stack document vertical column flow blocks", category="Create")
    a("stacks.import_dialog", "stacks.import_dialog", "Import Markdown as Stack…", icon="sync_pull",
      keywords="import markdown split blocks stack obsidian", category="Create")
    a("stacks.wrap_vertical", "stacks.wrap_vertical", "Stack Vertically", icon="stack",
      keywords="wrap stack vertical column seamless chain", category="Organize")
    a("stacks.wrap_horizontal", "stacks.wrap_horizontal", "Stack Horizontally", icon="stack_row",
      keywords="wrap stack horizontal row strip chain", category="Organize")
    a("stacks.add_markdown_child", "stacks.add_markdown_child", "Add Markdown Block", icon="markdown",
      keywords="add markdown block child stack", category="Stack")
    a("stacks.move_up", "stacks.move_up", "Move Block Up", icon="arrow_up",
      keywords="move reorder block up previous stack", category="Stack")
    a("stacks.move_down", "stacks.move_down", "Move Block Down", icon="arrow_down",
      keywords="move reorder block down next stack", category="Stack")
    a("stacks.detach_selected", "stacks.detach_selected", "Detach from Stack", icon="unlink",
      keywords="detach remove unchain block from stack", category="Stack")
    a("stacks.collapse_ui", "stacks.collapse_ui", "Collapse Stack", icon="stack",
      dynamic_text=collapse_label, keywords="collapse expand fold pill stack", category="Stack")
    a("stacks.reflow", "stacks.reflow", "Reflow Stack", icon="refresh",
      keywords="reflow relayout stack sizes", category="Stack")
    a("stacks.export_dialog", "stacks.export_dialog", "Export Stack to .md…", icon="export",
      keywords="export markdown md file assets stack", category="Stack")
    a("stacks.create_pages_ui", "stacks.create_pages_ui", "Create Print Pages", icon="export",
      keywords="print pages pdf paginate stack", category="Stack")

    ui.bind("Alt+Shift+V", "stacks.wrap_vertical", when="selection.count >= 1")
    ui.bind("Alt+Shift+H", "stacks.wrap_horizontal", when="selection.count >= 1")
    ui.bind("Alt+Up", "stacks.move_up", when="stacks.child_selected")
    ui.bind("Alt+Down", "stacks.move_down", when="stacks.child_selected")

    ui.menu("canvas", "stacks.add", path="Add", group="add.layout", order=2.5, when="selection.count == 0")
    ui.menu("canvas", "stacks.import_dialog", path="Add", group="add.code", order=2.0, when="selection.count == 0")
    ui.menu("canvas", "stacks.import_dialog", path="File/Import", group="file.import", order=3.5)

    ui.menu("canvas", "stacks.wrap_vertical", path="Organize", group="organize.wrap", order=1, when="selection.count >= 1")
    ui.menu("canvas", "stacks.wrap_horizontal", path="Organize", group="organize.wrap", order=2, when="selection.count >= 1")

    for order, key in enumerate((
        "stacks.add_markdown_child",
        "stacks.move_up",
        "stacks.move_down",
        "stacks.detach_selected",
        "stacks.collapse_ui",
        "stacks.reflow",
        "stacks.export_dialog",
        "stacks.create_pages_ui",
    )):
        ui.menu("canvas", key, path="Stack", group="stack", order=order,
                when="stacks.selected || stacks.child_selected")
    ui.place_submenu("canvas", "Stack", "item", 1.6, icon="stack",
                     when="stacks.selected || stacks.child_selected")

    ui.contribute("palette.buttons", PaletteButton("stacks.add", "Stack", "stack", order=31.5))
