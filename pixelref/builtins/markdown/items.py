"""Qt rendering & exact layout measurement for ``annotation_markdown`` nodes.

Uses pure ``QPainter`` + cached ``QTextDocument`` blocks (no ``QGraphicsProxyWidget``)
so canvas tile caching, PNG exports, and vector PDF exports stay sharp at any zoom.
"""

from __future__ import annotations

import html
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QFontDatabase,
    QFontMetricsF,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPolygonF,
    QTextCharFormat,
    QTextCursor,
    QTextDocument,
    QTextOption,
)
from PySide6.QtWidgets import QGraphicsItem

from pixelref.plugin_api.ui import NodeItemMixin, unselected_option
from pixelref.plugin_api.ui import widgets as _widgets

from . import DEFAULT_WIDTH, MIN_WIDTH, TYPE, pill_layout
from .parser import (
    Blockquote,
    Callout,
    CodeBlock,
    Heading,
    InlineSpan,
    ListBlock,
    Paragraph,
    Rule,
    Table,
    derive_title,
    parse_markdown,
)

try:
    from pixelref.builtins.code import tokenize as _code_tokenize
except ImportError:  # code plugin disabled
    _code_tokenize = None

color_from = _widgets.color_from

MAX_LAYOUT_CACHE = 256

THEME_PALETTES: dict[str, dict[str, tuple[int, ...]]] = {
    "dark": {
        "bg": (30, 34, 42, 240),
        "border": (68, 76, 94, 220),
        "fg": (224, 228, 236),
        "muted": (138, 148, 168),
        "code_bg": (21, 24, 30, 245),
        "code_fg": (212, 216, 222),
        "code_comment": (110, 120, 134),
        "code_string": (152, 195, 121),
        "code_number": (209, 154, 102),
        "code_keyword": (198, 120, 221),
        "code_tag": (224, 108, 117),
        "code_function": (97, 175, 239),
        "quote_bg": (255, 255, 255, 10),
        "rule": (80, 88, 106, 180),
        "table_head": (43, 49, 61, 240),
        "table_alt": (255, 255, 255, 8),
        "table_border": (70, 78, 96, 200),
        "link": (90, 169, 255),
        "wikilink": (180, 140, 224),
        "tag": (105, 192, 165),
        "inline_code_bg": (255, 255, 255, 24),
        "highlight_bg": (255, 224, 80, 95),
    },
    "light": {
        "bg": (250, 251, 253, 248),
        "border": (204, 210, 222, 235),
        "fg": (34, 39, 48),
        "muted": (110, 118, 132),
        "code_bg": (238, 241, 246, 250),
        "code_fg": (56, 58, 66),
        "code_comment": (150, 152, 160),
        "code_string": (80, 161, 79),
        "code_number": (152, 104, 1),
        "code_keyword": (166, 38, 164),
        "code_tag": (228, 86, 73),
        "code_function": (64, 120, 242),
        "quote_bg": (0, 0, 0, 8),
        "rule": (196, 204, 216, 220),
        "table_head": (235, 239, 246, 255),
        "table_alt": (0, 0, 0, 6),
        "table_border": (208, 214, 224, 240),
        "link": (32, 108, 216),
        "wikilink": (122, 72, 188),
        "tag": (38, 138, 110),
        "inline_code_bg": (0, 0, 0, 18),
        "highlight_bg": (255, 232, 92, 165),
    },
    "paper": {
        "bg": (247, 242, 230, 250),
        "border": (218, 208, 190, 235),
        "fg": (46, 40, 32),
        "muted": (124, 114, 98),
        "code_bg": (236, 229, 214, 250),
        "code_fg": (58, 50, 40),
        "code_comment": (146, 136, 120),
        "code_string": (78, 146, 72),
        "code_number": (160, 96, 16),
        "code_keyword": (154, 48, 142),
        "code_tag": (196, 76, 62),
        "code_function": (52, 108, 202),
        "quote_bg": (90, 70, 40, 12),
        "rule": (206, 196, 178, 220),
        "table_head": (237, 230, 214, 255),
        "table_alt": (90, 70, 40, 8),
        "table_border": (212, 202, 182, 240),
        "link": (36, 104, 196),
        "wikilink": (126, 72, 176),
        "tag": (46, 132, 104),
        "inline_code_bg": (90, 70, 40, 20),
        "highlight_bg": (255, 226, 86, 165),
    },
    "transparent": {
        "bg": (0, 0, 0, 0),
        "border": (0, 0, 0, 0),
        "fg": (228, 232, 240),
        "muted": (148, 156, 172),
        "code_bg": (24, 28, 36, 205),
        "code_fg": (216, 220, 228),
        "code_comment": (118, 128, 144),
        "code_string": (152, 195, 121),
        "code_number": (209, 154, 102),
        "code_keyword": (198, 120, 221),
        "code_tag": (224, 108, 117),
        "code_function": (97, 175, 239),
        "quote_bg": (255, 255, 255, 12),
        "rule": (120, 130, 148, 150),
        "table_head": (255, 255, 255, 18),
        "table_alt": (255, 255, 255, 7),
        "table_border": (120, 130, 148, 120),
        "link": (90, 169, 255),
        "wikilink": (188, 148, 234),
        "tag": (105, 192, 165),
        "inline_code_bg": (255, 255, 255, 24),
        "highlight_bg": (255, 224, 80, 95),
    },
}

CALLOUT_COLORS: dict[str, tuple[int, int, int]] = {
    "note": (74, 144, 226),
    "info": (74, 144, 226),
    "todo": (74, 144, 226),
    "tip": (72, 187, 120),
    "hint": (72, 187, 120),
    "success": (72, 187, 120),
    "check": (72, 187, 120),
    "done": (72, 187, 120),
    "important": (159, 122, 234),
    "abstract": (159, 122, 234),
    "summary": (159, 122, 234),
    "tldr": (159, 122, 234),
    "warning": (237, 168, 58),
    "caution": (237, 168, 58),
    "attention": (237, 168, 58),
    "question": (214, 158, 46),
    "help": (214, 158, 46),
    "faq": (214, 158, 46),
    "danger": (229, 83, 83),
    "error": (229, 83, 83),
    "bug": (229, 83, 83),
    "fail": (229, 83, 83),
    "failure": (229, 83, 83),
    "example": (128, 90, 213),
    "quote": (138, 147, 163),
}

_HEADING_SCALES = {1: 1.65, 2: 1.38, 3: 1.18, 4: 1.06, 5: 0.98, 6: 0.9}


def _qcolor(rgba: tuple[int, ...]) -> QColor:
    if len(rgba) >= 4:
        return QColor(rgba[0], rgba[1], rgba[2], rgba[3])
    return QColor(rgba[0], rgba[1], rgba[2])


def _css_rgba(rgba: tuple[int, ...]) -> str:
    if len(rgba) >= 4:
        return f"rgba({rgba[0]}, {rgba[1]}, {rgba[2]}, {rgba[3] / 255.0:.3f})"
    return f"rgb({rgba[0]}, {rgba[1]}, {rgba[2]})"


def _mono_font(size: float) -> QFont:
    font = QFontDatabase.systemFont(QFontDatabase.FixedFont)
    font.setStyleHint(QFont.Monospace)
    font.setPointSizeF(max(4.0, size))
    return font


def _spans_to_html(spans: list[InlineSpan], palette: dict[str, tuple[int, ...]]) -> str:
    parts: list[str] = []
    link_css = _css_rgba(palette["link"])
    wiki_css = _css_rgba(palette["wikilink"])
    tag_css = _css_rgba(palette["tag"])
    muted_css = _css_rgba(palette["muted"])
    code_bg_css = _css_rgba(palette["inline_code_bg"])
    hl_bg_css = _css_rgba(palette["highlight_bg"])
    for span in spans:
        if span.kind == "break":
            parts.append("<br/>")
            continue
        text = html.escape(span.text)
        if span.code:
            text = f'<span style="font-family:monospace; background-color:{code_bg_css};">&nbsp;{text}&nbsp;</span>'
        if span.kind == "image":
            text = f'<span style="color:{muted_css}; font-style:italic;">[{text}]</span>'
        elif span.kind == "tag":
            text = f'<span style="color:{tag_css}; font-weight:600;">{text}</span>'
        if span.bold:
            text = f"<b>{text}</b>"
        if span.italic:
            text = f"<i>{text}</i>"
        if span.strike:
            text = f"<s>{text}</s>"
        if span.highlight:
            text = f'<span style="background-color:{hl_bg_css};">{text}</span>'
        if span.kind == "link" and span.href:
            href = html.escape(span.href, quote=True)
            text = f'<a href="{href}" style="color:{link_css}; text-decoration:underline;">{text}</a>'
        elif span.kind == "wikilink" and span.href:
            href = html.escape(span.href, quote=True)
            text = f'<a href="{href}" style="color:{wiki_css}; text-decoration:underline;">{text}</a>'
        parts.append(text)
    return "".join(parts) or "&nbsp;"


def _make_doc(
    html_body: str,
    font: QFont,
    width: float,
    fg: QColor,
    align: Qt.AlignmentFlag = Qt.AlignLeft,
    line_height_pct: float = 145.0,
) -> QTextDocument:
    doc = QTextDocument()
    doc.setDocumentMargin(0.0)
    doc.setDefaultFont(font)
    opt = QTextOption()
    opt.setAlignment(align)
    opt.setWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
    doc.setDefaultTextOption(opt)
    doc.setDefaultStyleSheet(f"body, p {{ margin: 0; color: {fg.name()}; }}")
    doc.setHtml(f"<body><p style=\"margin:0; line-height:{line_height_pct:.0f}%;\">{html_body}</p></body>")
    doc.setTextWidth(max(12.0, width))
    return doc


@dataclass
class _DrawOp:
    kind: str  # "rect", "line", "doc", "text", "checkbox"
    data: Any


@dataclass
class _MarkdownLayout:
    width: float
    height: float
    full_height: float
    truncated: bool
    collapsed: bool
    title: str
    task_count: int
    tasks_done: int
    palette: dict[str, tuple[int, ...]]
    accent: QColor
    radius: float
    ops: list[_DrawOp] = field(default_factory=list)
    docs: list[tuple[QPointF, QTextDocument]] = field(default_factory=list)
    checkboxes: list[tuple[QRectF, int, bool]] = field(default_factory=list)

    def paint(self, painter: QPainter) -> None:
        rect = QRectF(0.0, 0.0, self.width, self.height)
        if self.collapsed:
            self._paint_pill(painter, rect)
            return

        bg = _qcolor(self.palette["bg"])
        border = _qcolor(self.palette["border"])
        radius = min(self.radius, rect.width() / 2.0, rect.height() / 2.0)

        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, True)
        if bg.alpha() > 0 or border.alpha() > 0:
            painter.setBrush(bg if bg.alpha() > 0 else Qt.NoBrush)
            painter.setPen(QPen(border, 1.2) if border.alpha() > 0 else Qt.NoPen)
            painter.drawRoundedRect(rect.adjusted(0.6, 0.6, -0.6, -0.6), radius, radius)

        if self.truncated:
            clip = QPainterPath()
            clip.addRoundedRect(rect, radius, radius)
            painter.setClipPath(clip)

        for op in self.ops:
            if op.kind == "rect":
                r, fill, stroke, stroke_w, rad = op.data
                painter.setBrush(fill if fill is not None else Qt.NoBrush)
                painter.setPen(QPen(stroke, stroke_w) if stroke is not None else Qt.NoPen)
                if rad > 0:
                    painter.drawRoundedRect(r, rad, rad)
                else:
                    painter.drawRect(r)
            elif op.kind == "line":
                p1, p2, pen = op.data
                painter.setPen(pen)
                painter.drawLine(p1, p2)
            elif op.kind == "text":
                r, flags, text, font, pen_color = op.data
                painter.setFont(font)
                painter.setPen(pen_color)
                painter.drawText(r, flags, text)
            elif op.kind == "checkbox":
                box, checked = op.data
                cr = min(3.0, box.width() / 4.0)
                if checked:
                    painter.setPen(QPen(self.accent, 1.2))
                    painter.setBrush(self.accent)
                    painter.drawRoundedRect(box, cr, cr)
                    painter.setPen(QPen(QColor("#ffffff"), 1.6, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
                    painter.drawPolyline(
                        QPolygonF(
                            [
                                QPointF(box.left() + box.width() * 0.22, box.center().y() + box.height() * 0.04),
                                QPointF(box.left() + box.width() * 0.44, box.bottom() - box.height() * 0.24),
                                QPointF(box.right() - box.width() * 0.2, box.top() + box.height() * 0.26),
                            ]
                        )
                    )
                else:
                    muted = _qcolor(self.palette["muted"])
                    painter.setPen(QPen(muted, 1.3))
                    painter.setBrush(Qt.NoBrush)
                    painter.drawRoundedRect(box, cr, cr)
            elif op.kind == "doc":
                origin, doc = op.data
                painter.save()
                painter.translate(origin)
                doc.drawContents(painter)
                painter.restore()

        if self.truncated:
            fade_h = min(36.0, rect.height() * 0.35)
            fade_rect = QRectF(0.0, rect.height() - fade_h, rect.width(), fade_h)
            grad = QLinearGradient(0.0, fade_rect.top(), 0.0, fade_rect.bottom())
            top_c = QColor(bg if bg.alpha() > 0 else QColor(30, 34, 42, 0))
            top_c.setAlpha(0)
            bot_c = QColor(bg if bg.alpha() > 0 else QColor(30, 34, 42, 230))
            grad.setColorAt(0.0, top_c)
            grad.setColorAt(1.0, bot_c)
            painter.setPen(Qt.NoPen)
            painter.setBrush(grad)
            painter.drawRect(fade_rect)
            painter.setPen(_qcolor(self.palette["muted"]))
            painter.drawText(fade_rect.adjusted(0, 0, -12, -4), Qt.AlignRight | Qt.AlignBottom, "…")

        painter.restore()

    def _paint_pill(self, painter: QPainter, rect: QRectF) -> None:
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, True)
        radius = rect.height() / 2.0
        bg = _qcolor(self.palette["bg"])
        if bg.alpha() == 0:
            bg = QColor(30, 34, 42, 230)
        painter.setBrush(bg)
        painter.setPen(QPen(self.accent, 1.4))
        painter.drawRoundedRect(rect.adjusted(0.7, 0.7, -0.7, -0.7), radius, radius)

        # Accent marker dot
        painter.setPen(Qt.NoPen)
        painter.setBrush(self.accent)
        dot_r = min(4.5, rect.height() * 0.18)
        painter.drawEllipse(QPointF(rect.height() * 0.5, rect.center().y()), dot_r, dot_r)

        font = QFont()
        font.setPointSizeF(max(9.0, rect.height() * 0.36))
        font.setBold(True)
        painter.setFont(font)
        painter.setPen(_qcolor(self.palette["fg"]))

        badge_text = f"{self.tasks_done}/{self.task_count}" if self.task_count else ""
        badge_w = 0.0
        if badge_text:
            badge_w = QFontMetricsF(font).horizontalAdvance(badge_text) + 16.0
            badge_rect = QRectF(rect.right() - badge_w - 6.0, rect.center().y() - 9.0, badge_w, 18.0)
            badge_bg = QColor(self.accent)
            badge_bg.setAlpha(46)
            painter.setBrush(badge_bg)
            painter.setPen(Qt.NoPen)
            painter.drawRoundedRect(badge_rect, 9.0, 9.0)
            painter.setPen(self.accent)
            bf = QFont(font)
            bf.setPointSizeF(max(8.0, font.pointSizeF() * 0.82))
            painter.setFont(bf)
            painter.drawText(badge_rect, Qt.AlignCenter, badge_text)
            painter.setFont(font)
            painter.setPen(_qcolor(self.palette["fg"]))

        text_rect = QRectF(rect.height() * 0.85, 0.0, max(10.0, rect.width() - rect.height() * 1.15 - badge_w), rect.height())
        elided = QFontMetricsF(font).elidedText(self.title, Qt.ElideRight, max(10.0, text_rect.width()))
        painter.drawText(text_rect, Qt.AlignVCenter | Qt.AlignLeft, elided)
        painter.restore()


def _build_layout(attrs: dict[str, Any]) -> _MarkdownLayout:
    markdown = str(attrs.get("markdown", ""))
    title_override = str(attrs.get("title", "") or "")
    width = max(MIN_WIDTH, float(attrs.get("width", DEFAULT_WIDTH) or DEFAULT_WIDTH))
    max_height = max(0.0, float(attrs.get("max_height", 0.0) or 0.0))
    theme_name = str(attrs.get("theme", "dark") or "dark")
    palette = THEME_PALETTES.get(theme_name, THEME_PALETTES["dark"])
    family = str(attrs.get("font_family", "") or "")
    font_size = max(6.0, float(attrs.get("font_size", 14.0) or 14.0))
    line_height = max(1.0, min(3.0, float(attrs.get("line_height", 1.5) or 1.5)))
    pad = max(0.0, float(attrs.get("padding", 16.0) or 0.0))
    radius = max(0.0, float(attrs.get("corner_radius", 8.0) or 0.0))
    show_fm = bool(attrs.get("show_frontmatter", False))
    collapsed = bool(attrs.get("collapsed", False))
    accent = color_from(attrs.get("accent_color", [90, 155, 240]))

    parsed = parse_markdown(markdown)
    title = derive_title(markdown, title_override)

    if collapsed:
        pw, ph = pill_layout(attrs)
        return _MarkdownLayout(
            width=pw,
            height=ph,
            full_height=ph,
            truncated=False,
            collapsed=True,
            title=title,
            task_count=parsed.task_count,
            tasks_done=parsed.tasks_done,
            palette=palette,
            accent=accent,
            radius=radius,
        )

    base_font = QFont()
    if family:
        base_font.setFamily(family)
    base_font.setPointSizeF(font_size)
    fg = _qcolor(palette["fg"])
    muted = _qcolor(palette["muted"])
    line_pct = line_height * 100.0

    layout = _MarkdownLayout(
        width=width,
        height=pad * 2.0,
        full_height=pad * 2.0,
        truncated=False,
        collapsed=False,
        title=title,
        task_count=parsed.task_count,
        tasks_done=parsed.tasks_done,
        palette=palette,
        accent=accent,
        radius=radius,
    )

    y = pad
    inner_w = max(24.0, width - 2.0 * pad)

    if show_fm and parsed.frontmatter:
        fm_parts = []
        for k, v in parsed.frontmatter.items():
            val_txt = ", ".join(str(x) for x in v) if isinstance(v, list) else str(v)
            fm_parts.append(f"<b>{html.escape(str(k))}</b>: {html.escape(val_txt)}")
        fm_font = QFont(base_font)
        fm_font.setPointSizeF(max(7.0, font_size * 0.84))
        fm_doc = _make_doc(" &nbsp;·&nbsp; ".join(fm_parts), fm_font, inner_w - 16.0, muted, line_height_pct=130.0)
        fm_h = fm_doc.size().height() + 10.0
        layout.ops.append(
            _DrawOp("rect", (QRectF(pad, y, inner_w, fm_h), _qcolor(palette["quote_bg"]), None, 0.0, 5.0))
        )
        fm_origin = QPointF(pad + 8.0, y + 5.0)
        layout.ops.append(_DrawOp("doc", (fm_origin, fm_doc)))
        layout.docs.append((fm_origin, fm_doc))
        y += fm_h + font_size * 0.6

    def layout_blocks(blocks: list[Any], x0: float, avail_w: float, start_y: float) -> float:
        cur_y = start_y
        block_gap = font_size * 0.55
        for idx, block in enumerate(blocks):
            if idx:
                cur_y += block_gap

            if isinstance(block, Heading):
                if idx:
                    cur_y += font_size * (0.35 if block.level <= 2 else 0.15)
                scale = _HEADING_SCALES.get(block.level, 1.0)
                hf = QFont(base_font)
                hf.setPointSizeF(max(7.0, font_size * scale))
                hf.setBold(True)
                doc = _make_doc(_spans_to_html(block.spans, palette), hf, avail_w, fg, line_height_pct=125.0)
                origin = QPointF(x0, cur_y)
                layout.ops.append(_DrawOp("doc", (origin, doc)))
                layout.docs.append((origin, doc))
                cur_y += doc.size().height()
                if block.level <= 2:
                    cur_y += 4.0
                    rule_pen = QPen(_qcolor(palette["rule"]), 1.0)
                    layout.ops.append(_DrawOp("line", (QPointF(x0, cur_y), QPointF(x0 + avail_w, cur_y), rule_pen)))
                    cur_y += 2.0

            elif isinstance(block, Paragraph):
                doc = _make_doc(_spans_to_html(block.spans, palette), base_font, avail_w, fg, line_height_pct=line_pct)
                origin = QPointF(x0, cur_y)
                layout.ops.append(_DrawOp("doc", (origin, doc)))
                layout.docs.append((origin, doc))
                cur_y += doc.size().height()

            elif isinstance(block, Rule):
                cur_y += 5.0
                rule_pen = QPen(_qcolor(palette["rule"]), 1.2)
                layout.ops.append(_DrawOp("line", (QPointF(x0, cur_y), QPointF(x0 + avail_w, cur_y), rule_pen)))
                cur_y += 5.0

            elif isinstance(block, ListBlock):
                check_size = max(10.0, min(15.0, font_size * 0.92))
                marker_w = max(18.0, font_size * 1.45)
                metrics = QFontMetricsF(base_font)
                first_line_center = metrics.height() * 0.52
                for li_idx, item in enumerate(block.items):
                    if li_idx:
                        cur_y += max(2.0, font_size * 0.22)
                    indent_px = item.indent * font_size * 1.3
                    ix = x0 + indent_px
                    text_x = ix + marker_w
                    item_w = max(24.0, avail_w - indent_px - marker_w)
                    if item.task is not None:
                        box = QRectF(
                            ix + (marker_w - check_size) * 0.4,
                            cur_y + max(1.0, first_line_center - check_size * 0.5),
                            check_size,
                            check_size,
                        )
                        layout.ops.append(_DrawOp("checkbox", (box, bool(item.task))))
                        layout.checkboxes.append((box.adjusted(-4.0, -3.0, 4.0, 3.0), item.line, bool(item.task)))
                    else:
                        marker_txt = f"{item.number}." if item.ordered else "•"
                        marker_rect = QRectF(ix, cur_y, marker_w - 4.0, metrics.height())
                        layout.ops.append(
                            _DrawOp("text", (marker_rect, Qt.AlignRight | Qt.AlignVCenter, marker_txt, base_font, muted))
                        )
                    spans_html = _spans_to_html(item.spans, palette)
                    if item.task:
                        spans_html = f'<span style="color:{muted.name()};"><s>{spans_html}</s></span>'
                    doc = _make_doc(spans_html, base_font, item_w, fg, line_height_pct=line_pct)
                    origin = QPointF(text_x, cur_y)
                    layout.ops.append(_DrawOp("doc", (origin, doc)))
                    layout.docs.append((origin, doc))
                    cur_y += doc.size().height()

            elif isinstance(block, CodeBlock):
                cf = _mono_font(max(7.0, font_size * 0.88))
                cdoc = QTextDocument()
                cdoc.setDocumentMargin(0.0)
                cdoc.setDefaultFont(cf)
                opt = QTextOption()
                opt.setWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
                opt.setTabStopDistance(QFontMetricsF(cf).horizontalAdvance(" ") * 4)
                cdoc.setDefaultTextOption(opt)
                cdoc.setPlainText(block.code)
                base_fmt = QTextCharFormat()
                base_fmt.setForeground(_qcolor(palette["code_fg"]))
                cursor = QTextCursor(cdoc)
                cursor.select(QTextCursor.Document)
                cursor.setCharFormat(base_fmt)
                if _code_tokenize is not None and block.language != "plain":
                    for start, end, kind in _code_tokenize(block.code, block.language):
                        fmt = QTextCharFormat()
                        fmt.setForeground(_qcolor(palette.get(f"code_{kind}", palette["code_fg"])))
                        if kind == "comment":
                            fmt.setFontItalic(True)
                        cursor.setPosition(start)
                        cursor.setPosition(end, QTextCursor.KeepAnchor)
                        cursor.mergeCharFormat(fmt)
                code_pad = 10.0
                lang_badge_h = 14.0 if block.language and block.language != "plain" else 0.0
                cdoc.setTextWidth(max(24.0, avail_w - 2.0 * code_pad))
                box_h = cdoc.size().height() + 2.0 * code_pad + (lang_badge_h * 0.5 if lang_badge_h else 0.0)
                box_rect = QRectF(x0, cur_y, avail_w, box_h)
                layout.ops.append(
                    _DrawOp("rect", (box_rect, _qcolor(palette["code_bg"]), _qcolor(palette["table_border"]), 0.8, 6.0))
                )
                if lang_badge_h:
                    lf = QFont(cf)
                    lf.setPointSizeF(max(7.0, font_size * 0.72))
                    layout.ops.append(
                        _DrawOp(
                            "text",
                            (
                                QRectF(x0 + code_pad, cur_y + 4.0, avail_w - 2.0 * code_pad, lang_badge_h),
                                Qt.AlignRight | Qt.AlignVCenter,
                                block.language,
                                lf,
                                muted,
                            ),
                        )
                    )
                origin = QPointF(x0 + code_pad, cur_y + code_pad + (lang_badge_h * 0.5 if lang_badge_h else 0.0))
                layout.ops.append(_DrawOp("doc", (origin, cdoc)))
                layout.docs.append((origin, cdoc))
                cur_y += box_h

            elif isinstance(block, Blockquote):
                bar_pad = 12.0
                top_y = cur_y
                insert_at = len(layout.ops)
                end_y = layout_blocks(block.blocks, x0 + bar_pad, max(24.0, avail_w - bar_pad), top_y + 2.0)
                end_y = max(end_y + 2.0, top_y + font_size * 1.4)
                bar_rect = QRectF(x0, top_y, 3.0, end_y - top_y)
                bg_rect = QRectF(x0, top_y, avail_w, end_y - top_y)
                layout.ops.insert(insert_at, _DrawOp("rect", (bg_rect, _qcolor(palette["quote_bg"]), None, 0.0, 4.0)))
                layout.ops.insert(insert_at + 1, _DrawOp("rect", (bar_rect, _qcolor(palette["muted"]), None, 0.0, 1.5)))
                cur_y = end_y

            elif isinstance(block, Callout):
                c_rgb = CALLOUT_COLORS.get(block.kind, (90, 155, 240))
                c_accent = QColor(*c_rgb)
                c_fill = QColor(*c_rgb, 26)
                c_pad = 12.0
                top_y = cur_y
                title_font = QFont(base_font)
                title_font.setPointSizeF(font_size * 0.96)
                title_font.setBold(True)
                title_h = QFontMetricsF(title_font).height() + 4.0
                insert_anchor = len(layout.ops)
                end_y = top_y + c_pad * 0.7 + title_h
                if block.blocks:
                    end_y = layout_blocks(
                        block.blocks, x0 + c_pad + 4.0, max(24.0, avail_w - c_pad * 2.0 - 4.0), end_y + 4.0
                    )
                end_y += c_pad * 0.7
                box_rect = QRectF(x0, top_y, avail_w, end_y - top_y)
                bar_rect = QRectF(x0, top_y, 4.0, end_y - top_y)
                title_rect = QRectF(x0 + c_pad + 4.0, top_y + c_pad * 0.65, avail_w - c_pad * 2.0, title_h)
                layout.ops.insert(insert_anchor, _DrawOp("rect", (box_rect, c_fill, QColor(*c_rgb, 90), 0.9, 6.0)))
                layout.ops.insert(insert_anchor + 1, _DrawOp("rect", (bar_rect, c_accent, None, 0.0, 2.0)))
                layout.ops.insert(
                    insert_anchor + 2,
                    _DrawOp("text", (title_rect, Qt.AlignLeft | Qt.AlignVCenter, block.title, title_font, c_accent)),
                )
                cur_y = end_y

            elif isinstance(block, Table):
                cols = max(1, len(block.headers))
                col_w = avail_w / cols
                cell_pad_x, cell_pad_y = 8.0, 5.0
                all_rows = [block.headers, *block.rows]
                row_docs: list[tuple[bool, float, list[tuple[QTextDocument, float]]]] = []
                for r_idx, row in enumerate(all_rows):
                    is_head = r_idx == 0
                    rf = QFont(base_font)
                    rf.setPointSizeF(max(7.0, font_size * 0.92))
                    rf.setBold(is_head)
                    docs_in_row: list[tuple[QTextDocument, float]] = []
                    max_h = 0.0
                    for c_idx in range(cols):
                        spans = row[c_idx] if c_idx < len(row) else []
                        al = block.alignments[c_idx] if c_idx < len(block.alignments) else "left"
                        qt_al = {"left": Qt.AlignLeft, "center": Qt.AlignHCenter, "right": Qt.AlignRight}.get(al, Qt.AlignLeft)
                        cdoc = _make_doc(
                            _spans_to_html(spans, palette),
                            rf,
                            max(12.0, col_w - 2.0 * cell_pad_x),
                            fg,
                            align=qt_al,
                            line_height_pct=130.0,
                        )
                        docs_in_row.append((cdoc, cdoc.size().height()))
                        max_h = max(max_h, cdoc.size().height())
                    row_docs.append((is_head, max_h + 2.0 * cell_pad_y, docs_in_row))

                table_top = cur_y
                table_h = sum(rh for _h, rh, _d in row_docs)
                border_c = _qcolor(palette["table_border"])
                for r_idx, (is_head, rh, docs_in_row) in enumerate(row_docs):
                    row_rect = QRectF(x0, cur_y, avail_w, rh)
                    if is_head:
                        layout.ops.append(_DrawOp("rect", (row_rect, _qcolor(palette["table_head"]), None, 0.0, 0.0)))
                    elif r_idx % 2 == 0:
                        layout.ops.append(_DrawOp("rect", (row_rect, _qcolor(palette["table_alt"]), None, 0.0, 0.0)))
                    for c_idx, (cdoc, _dh) in enumerate(docs_in_row):
                        origin = QPointF(x0 + c_idx * col_w + cell_pad_x, cur_y + cell_pad_y)
                        layout.ops.append(_DrawOp("doc", (origin, cdoc)))
                        layout.docs.append((origin, cdoc))
                    cur_y += rh
                    if r_idx < len(row_docs) - 1:
                        layout.ops.append(
                            _DrawOp("line", (QPointF(x0, cur_y), QPointF(x0 + avail_w, cur_y), QPen(border_c, 0.8)))
                        )
                for c_idx in range(1, cols):
                    vx = x0 + c_idx * col_w
                    layout.ops.append(
                        _DrawOp("line", (QPointF(vx, table_top), QPointF(vx, cur_y), QPen(border_c, 0.8)))
                    )
                layout.ops.append(
                    _DrawOp("rect", (QRectF(x0, table_top, avail_w, table_h), None, border_c, 1.0, 4.0))
                )

        return cur_y

    if parsed.blocks:
        y = layout_blocks(parsed.blocks, pad, inner_w, y)
    else:
        placeholder = _make_doc(f'<span style="color:{muted.name()}; font-style:italic;">Empty note</span>',
                                base_font, inner_w, muted, line_height_pct=line_pct)
        origin = QPointF(pad, y)
        layout.ops.append(_DrawOp("doc", (origin, placeholder)))
        y += placeholder.size().height()

    full_h = max(32.0, round(y + pad, 2))
    layout.full_height = full_h
    if max_height > 0.0 and full_h > max(40.0, max_height):
        layout.height = max(40.0, round(max_height, 2))
        layout.truncated = True
    else:
        layout.height = full_h
    return layout


_LAYOUT_CACHE: OrderedDict[tuple[Any, ...], _MarkdownLayout] = OrderedDict()


def _cache_key(attrs: dict[str, Any]) -> tuple[Any, ...]:
    accent = attrs.get("accent_color", [90, 155, 240])
    try:
        accent_key = tuple(int(v) for v in accent[:3])
    except (TypeError, ValueError):
        accent_key = (90, 155, 240)
    return (
        str(attrs.get("markdown", "")),
        str(attrs.get("title", "") or ""),
        round(max(MIN_WIDTH, float(attrs.get("width", DEFAULT_WIDTH) or DEFAULT_WIDTH)), 2),
        round(max(0.0, float(attrs.get("max_height", 0.0) or 0.0)), 2),
        str(attrs.get("theme", "dark") or "dark"),
        str(attrs.get("font_family", "") or ""),
        round(max(6.0, float(attrs.get("font_size", 14.0) or 14.0)), 2),
        round(max(1.0, float(attrs.get("line_height", 1.5) or 1.5)), 3),
        round(max(0.0, float(attrs.get("padding", 16.0) or 0.0)), 2),
        round(max(0.0, float(attrs.get("corner_radius", 8.0) or 0.0)), 2),
        bool(attrs.get("show_frontmatter", False)),
        bool(attrs.get("collapsed", False)),
        accent_key,
    )


def get_markdown_layout(attrs: dict[str, Any]) -> _MarkdownLayout:
    key = _cache_key(attrs)
    cached = _LAYOUT_CACHE.get(key)
    if cached is not None:
        _LAYOUT_CACHE.move_to_end(key)
        return cached
    built = _build_layout(attrs)
    _LAYOUT_CACHE[key] = built
    while len(_LAYOUT_CACHE) > MAX_LAYOUT_CACHE:
        _LAYOUT_CACHE.popitem(last=False)
    return built


def measure_markdown_attrs(attrs: dict[str, Any]) -> list[float]:
    """Exact local bounds ``[0, 0, width, height]`` matching :class:`MarkdownItem`."""
    layout = get_markdown_layout(attrs)
    return [0.0, 0.0, layout.width, layout.height]


class MarkdownItem(NodeItemMixin, QGraphicsItem):
    """Rendered Markdown document card (or collapsed pill) on the canvas."""

    def __init__(self, node_name: str) -> None:
        super().__init__()
        self._init_node(node_name, TYPE, None)
        self._attrs: dict[str, Any] = {}
        self._layout = get_markdown_layout({})
        self._width = DEFAULT_WIDTH
        self._collapsed = False
        self.setFlag(QGraphicsItem.ItemIsSelectable, True)
        self.setFlag(QGraphicsItem.ItemIsMovable, True)
        self.setFlag(QGraphicsItem.ItemSendsGeometryChanges, True)

    def apply_attrs(self, attrs: dict[str, Any]) -> None:
        self.prepareGeometryChange()
        self._attrs = dict(attrs)
        self._width = max(MIN_WIDTH, float(attrs.get("width", DEFAULT_WIDTH) or DEFAULT_WIDTH))
        self._collapsed = bool(attrs.get("collapsed", False))
        self._layout = get_markdown_layout(self._attrs)
        self.update()

    @property
    def collapsed(self) -> bool:
        return self._collapsed

    def min_box_width(self) -> float:
        return MIN_WIDTH

    def box_width(self) -> float:
        return self._layout.width if self._collapsed else self._width

    def set_box_width(self, width: float) -> None:
        if self._collapsed:
            return
        self.prepareGeometryChange()
        self._width = max(MIN_WIDTH, float(width))
        self._attrs = {**self._attrs, "width": self._width}
        self._layout = get_markdown_layout(self._attrs)
        self.update()

    def commit_values(self) -> dict[str, Any]:
        values = self.transform_attrs()
        if not self._collapsed:
            values["width"] = round(self._width, 2)
        return values

    def content_rect(self) -> QRectF:
        return QRectF(0.0, 0.0, self._layout.width, self._layout.height)

    def boundingRect(self) -> QRectF:
        return self.content_rect()

    def checkbox_at(self, local: QPointF) -> int | None:
        if self._collapsed or local.y() > self._layout.height:
            return None
        for rect, line, _checked in self._layout.checkboxes:
            if rect.contains(local):
                return line
        return None

    def link_at(self, local: QPointF) -> str:
        if self._collapsed or local.y() > self._layout.height:
            return ""
        for origin, doc in self._layout.docs:
            rel = local - origin
            if 0.0 <= rel.x() <= max(doc.textWidth(), doc.idealWidth()) + 4.0 and 0.0 <= rel.y() <= doc.size().height():
                href = doc.documentLayout().anchorAt(rel)
                if href:
                    return href
        return ""

    def itemChange(self, change, value):  # noqa: ANN001
        if change == QGraphicsItem.ItemPositionHasChanged:
            self._notify_moved()
        return super().itemChange(change, value)

    def paint_content(self, painter: QPainter, option, widget=None) -> None:  # noqa: ANN001
        _ = unselected_option(option) if option is not None else None
        self._layout.paint(painter)
