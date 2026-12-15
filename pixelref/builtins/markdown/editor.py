"""Markdown editors: syntax highlighter, smart plain-text widget, inline canvas overlay & docked panel."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Callable

from PySide6.QtCore import QEvent, QPoint, QRect, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontDatabase,
    QPainter,
    QPen,
    QSyntaxHighlighter,
    QTextCharFormat,
    QTextCursor,
)
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSplitter,
    QPlainTextEdit,
    QVBoxLayout,
    QWidget,
)

from pixelref.plugin_api.ui import theme, widgets as w

from . import DEFAULT_CONTENT, TYPE
from .items import get_markdown_layout
from .parser import normalize_newlines, parse_markdown

_LIST_CONT_RE = re.compile(r"^([ \t]*)(?:([-*+])|(\d+)([.)]))\s+(\[[ xX]\]\s+)?(.*)$")
_QUOTE_CONT_RE = re.compile(r"^([ \t]*>\s?)(.*)$")


def editor_mono_font(size: float = 11.5) -> QFont:
    font = QFontDatabase.systemFont(QFontDatabase.FixedFont)
    font.setStyleHint(QFont.Monospace)
    font.setPointSizeF(size)
    return font


class MarkdownSyntaxHighlighter(QSyntaxHighlighter):
    """Lightweight Markdown source syntax highlighter for the editor widgets."""

    def __init__(self, parent: Any) -> None:
        super().__init__(parent)
        self._heading = self._fmt("#82b8ff", bold=True)
        self._fence = self._fmt("#98c379")
        self._code = self._fmt("#98c379", bg=QColor(255, 255, 255, 18))
        self._bold = self._fmt("#e8edf7", bold=True)
        self._italic = self._fmt("#d6deec", italic=True)
        self._strike = self._fmt("#8c96aa", strike=True)
        self._highlight = self._fmt("#ffe066", bg=QColor(255, 224, 80, 38))
        self._link = self._fmt("#5aa9ff")
        self._wikilink = self._fmt("#c194f0", bold=True)
        self._tag = self._fmt("#69c0a5")
        self._marker = self._fmt("#e0a858", bold=True)
        self._quote = self._fmt("#9aa6bc", italic=True)
        self._fm = self._fmt("#c678dd")

        self._rules: list[tuple[re.Pattern[str], QTextCharFormat]] = [
            (re.compile(r"`[^`\n]+`"), self._code),
            (re.compile(r"\[\[[^\]\n]+\]\]"), self._wikilink),
            (re.compile(r"!?\[[^\]\n]*\]\([^\)\n]*\)"), self._link),
            (re.compile(r"https?://\S+"), self._link),
            (re.compile(r"\*\*[^*\n]+\*\*|__[^_\n]+__"), self._bold),
            (re.compile(r"(?<!\*)\*[^*\n]+\*(?!\*)"), self._italic),
            (re.compile(r"~~[^~\n]+~~"), self._strike),
            (re.compile(r"==[^=\n]+=="), self._highlight),
            (re.compile(r"(?:^|(?<=\s))#[A-Za-z][A-Za-z0-9_/-]*"), self._tag),
        ]

    @staticmethod
    def _fmt(color: str, *, bold: bool = False, italic: bool = False, strike: bool = False, bg: QColor | None = None) -> QTextCharFormat:
        fmt = QTextCharFormat()
        fmt.setForeground(QColor(color))
        if bold:
            fmt.setFontWeight(QFont.Bold)
        if italic:
            fmt.setFontItalic(True)
        if strike:
            fmt.setFontStrikeOut(True)
        if bg is not None:
            fmt.setBackground(bg)
        return fmt

    def highlightBlock(self, text: str) -> None:  # noqa: N802
        prev = self.previousBlockState()
        stripped = text.strip()

        # Frontmatter block on line 0
        if self.currentBlock().blockNumber() == 0 and stripped == "---":
            self.setCurrentBlockState(2)
            self.setFormat(0, len(text), self._fm)
            return
        if prev == 2:
            self.setFormat(0, len(text), self._fm)
            self.setCurrentBlockState(0 if stripped in ("---", "...") else 2)
            return

        # Fenced code block
        if stripped.startswith(("```", "~~~")):
            self.setFormat(0, len(text), self._fence)
            self.setCurrentBlockState(0 if prev == 1 else 1)
            return
        if prev == 1:
            self.setCurrentBlockState(1)
            self.setFormat(0, len(text), self._fence)
            return

        self.setCurrentBlockState(0)

        if re.match(r"^\s{0,3}#{1,6}\s", text):
            self.setFormat(0, len(text), self._heading)
            return
        if re.match(r"^\s{0,3}>", text):
            self.setFormat(0, len(text), self._quote)
        m_list = re.match(r"^(\s*(?:[-*+]|\d+[.)])\s+(?:\[[ xX]\]\s+)?)", text)
        if m_list:
            self.setFormat(0, m_list.end(), self._marker)

        for pattern, fmt in self._rules:
            for match in pattern.finditer(text):
                self.setFormat(match.start(), match.end() - match.start(), fmt)


class MarkdownTextEdit(QPlainTextEdit):
    """Source editor with Markdown shortcuts, auto-list Enter, and Tab indent."""

    commitRequested = Signal()
    cancelRequested = Signal()
    splitNextRequested = Signal()
    focusLost = Signal()

    def __init__(self, parent: QWidget | None = None, *, inline_mode: bool = False) -> None:
        super().__init__(parent)
        self.inline_mode = inline_mode
        self.setFont(editor_mono_font())
        self.setTabStopDistance(self.fontMetrics().horizontalAdvance(" ") * 2)
        self.highlighter = MarkdownSyntaxHighlighter(self.document())

    def event(self, event: QEvent) -> bool:  # noqa: N802
        if event.type() == QEvent.ShortcutOverride:
            key = event.key()  # type: ignore[attr-defined]
            mods = event.modifiers()  # type: ignore[attr-defined]
            ctrl = bool(mods & Qt.ControlModifier)
            shift = bool(mods & Qt.ShiftModifier)
            if ctrl and key in (Qt.Key_B, Qt.Key_I, Qt.Key_K, Qt.Key_E, Qt.Key_S):
                event.accept()
                return True
            if ctrl and shift and key in (Qt.Key_X, Qt.Key_H):
                event.accept()
                return True
            if self.inline_mode and (key == Qt.Key_Escape or (ctrl and key in (Qt.Key_Return, Qt.Key_Enter))):
                event.accept()
                return True
        return super().event(event)

    def focusOutEvent(self, event) -> None:  # noqa: ANN001
        super().focusOutEvent(event)
        self.focusLost.emit()

    def keyPressEvent(self, event) -> None:  # noqa: ANN001
        key = event.key()
        mods = event.modifiers()
        ctrl = bool(mods & Qt.ControlModifier)
        shift = bool(mods & Qt.ShiftModifier)

        if ctrl and shift and key in (Qt.Key_Return, Qt.Key_Enter):
            self.splitNextRequested.emit()
            event.accept()
            return
        if ctrl and key in (Qt.Key_Return, Qt.Key_Enter):
            self.commitRequested.emit()
            event.accept()
            return
        if self.inline_mode and key == Qt.Key_Escape:
            self.cancelRequested.emit()
            event.accept()
            return
        if ctrl and key == Qt.Key_S:
            self.commitRequested.emit()
            event.accept()
            return

        if ctrl and not shift:
            if key == Qt.Key_B:
                self.wrap_selection("**", "**", "bold")
                event.accept()
                return
            if key == Qt.Key_I:
                self.wrap_selection("*", "*", "italic")
                event.accept()
                return
            if key == Qt.Key_E:
                self.wrap_selection("`", "`", "code")
                event.accept()
                return
            if key == Qt.Key_K:
                self.insert_link()
                event.accept()
                return
        if ctrl and shift:
            if key == Qt.Key_X:
                self.wrap_selection("~~", "~~", "text")
                event.accept()
                return
            if key == Qt.Key_H:
                self.wrap_selection("==", "==", "highlight")
                event.accept()
                return

        if key == Qt.Key_Tab and not ctrl:
            self._indent(dedent=shift)
            event.accept()
            return
        if key == Qt.Key_Backtab:
            self._indent(dedent=True)
            event.accept()
            return

        if key in (Qt.Key_Return, Qt.Key_Enter) and not ctrl and not shift:
            if self._handle_smart_enter():
                event.accept()
                return

        super().keyPressEvent(event)

    def _indent(self, dedent: bool = False) -> None:
        cursor = self.textCursor()
        doc = self.document()
        start_pos = cursor.selectionStart()
        end_pos = cursor.selectionEnd()
        start_block = doc.findBlock(start_pos)
        end_block = doc.findBlock(max(start_pos, end_pos - (1 if end_pos > start_pos else 0)))
        if not cursor.hasSelection() and not dedent:
            cursor.insertText("  ")
            return
        cursor.beginEditBlock()
        block = start_block
        while block.isValid():
            line_cursor = QTextCursor(block)
            text = block.text()
            if dedent:
                if text.startswith("  "):
                    line_cursor.movePosition(QTextCursor.Right, QTextCursor.KeepAnchor, 2)
                    line_cursor.removeSelectedText()
                elif text.startswith("\t") or text.startswith(" "):
                    line_cursor.movePosition(QTextCursor.Right, QTextCursor.KeepAnchor, 1)
                    line_cursor.removeSelectedText()
            else:
                line_cursor.insertText("  ")
            if block == end_block:
                break
            block = block.next()
        cursor.endEditBlock()

    def _handle_smart_enter(self) -> bool:
        cursor = self.textCursor()
        if cursor.hasSelection():
            return False
        block = cursor.block()
        pos_in_block = cursor.positionInBlock()
        line = block.text()
        if pos_in_block < len(line):
            return False
        m_list = _LIST_CONT_RE.match(line)
        if m_list:
            indent, bullet, num_str, sep, task_part, rest = m_list.groups()
            if not rest.strip():
                cursor.select(QTextCursor.BlockUnderCursor)
                # Keep newline separation if not first block
                if block.blockNumber() > 0:
                    c2 = QTextCursor(block)
                    c2.movePosition(QTextCursor.EndOfBlock, QTextCursor.KeepAnchor)
                    c2.removeSelectedText()
                    self.setTextCursor(c2)
                else:
                    cursor.removeSelectedText()
                return True
            if bullet is not None:
                prefix = f"{indent}{bullet} " + ("[ ] " if task_part else "")
            else:
                next_num = int(num_str) + 1
                prefix = f"{indent}{next_num}{sep} " + ("[ ] " if task_part else "")
            cursor.insertText("\n" + prefix)
            return True

        m_quote = _QUOTE_CONT_RE.match(line)
        if m_quote:
            prefix, rest = m_quote.groups()
            if not rest.strip():
                c2 = QTextCursor(block)
                c2.movePosition(QTextCursor.EndOfBlock, QTextCursor.KeepAnchor)
                c2.removeSelectedText()
                self.setTextCursor(c2)
                return True
            cursor.insertText("\n" + prefix)
            return True
        return False

    # ---- Formatting helpers ----------------------------------------------------------------

    def wrap_selection(self, left: str, right: str, placeholder: str = "") -> None:
        cursor = self.textCursor()
        if cursor.hasSelection():
            selected = cursor.selectedText().replace("\u2029", "\n")
            cursor.insertText(f"{left}{selected}{right}")
            return
        pos = cursor.position()
        cursor.insertText(f"{left}{placeholder}{right}")
        cursor.setPosition(pos + len(left))
        cursor.setPosition(pos + len(left) + len(placeholder), QTextCursor.KeepAnchor)
        self.setTextCursor(cursor)

    def insert_link(self) -> None:
        cursor = self.textCursor()
        selected = cursor.selectedText().replace("\u2029", " ") if cursor.hasSelection() else "label"
        pos = cursor.selectionStart()
        cursor.insertText(f"[{selected}](https://)")
        url_start = pos + len(selected) + 3
        cursor.setPosition(url_start)
        cursor.setPosition(url_start + len("https://"), QTextCursor.KeepAnchor)
        self.setTextCursor(cursor)

    def toggle_heading(self, level: int) -> None:
        cursor = self.textCursor()
        block = cursor.block()
        text = block.text()
        clean = re.sub(r"^\s*#{1,6}\s+", "", text)
        prefix = f"{'#' * level} "
        new_line = clean if text.startswith(prefix) else prefix + clean
        c2 = QTextCursor(block)
        c2.movePosition(QTextCursor.EndOfBlock, QTextCursor.KeepAnchor)
        c2.insertText(new_line)
        self.setTextCursor(c2)

    def toggle_checklist(self) -> None:
        cursor = self.textCursor()
        block = cursor.block()
        text = block.text()
        if re.match(r"^\s*[-*+]\s+\[[ xX]\]\s*", text):
            new_line = re.sub(r"^(\s*)[-*+]\s+\[[ xX]\]\s*", r"\1", text)
        else:
            new_line = re.sub(r"^(\s*)(?:[-*+]\s+)?", r"\1- [ ] ", text)
        c2 = QTextCursor(block)
        c2.movePosition(QTextCursor.EndOfBlock, QTextCursor.KeepAnchor)
        c2.insertText(new_line)
        self.setTextCursor(c2)

    def insert_callout(self, kind: str = "note") -> None:
        cursor = self.textCursor()
        cursor.insertText(f"> [!{kind}] Title\n> Details…\n")

    def insert_table(self) -> None:
        cursor = self.textCursor()
        cursor.insertText("| Column 1 | Column 2 |\n| --- | --- |\n| Value 1 | Value 2 |\n")

    def insert_rule(self) -> None:
        cursor = self.textCursor()
        cursor.insertText("\n---\n")


class InlineMarkdownOverlay(QFrame):
    """Floating viewport editor anchored over a Markdown card while editing on canvas."""

    def __init__(
        self,
        view: Any,
        node_name: str,
        initial_text: str,
        on_commit: Callable[[str, str, bool], None],
        on_cancel: Callable[[str], None],
        on_open_panel: Callable[[str, str], None],
        on_split_next: Callable[[str, str], None],
        canvas: Any = None,
    ) -> None:
        super().__init__(view.viewport())
        self.view = view
        self.canvas = canvas
        self.node_name = node_name
        self._initial_text = normalize_newlines(initial_text)
        self._on_commit = on_commit
        self._on_cancel = on_cancel
        self._on_open_panel = on_open_panel
        self._on_split_next = on_split_next
        self._finished = False

        self.setObjectName("inlineMarkdownOverlay")
        self.setStyleSheet(
            "#inlineMarkdownOverlay { background: #1c2028; border: 1.5px solid #5a9acc; border-radius: 8px; }"
            "#inlineMarkdownToolbar { background: #232833; border-bottom: 1px solid #353c4d; "
            "border-top-left-radius: 7px; border-top-right-radius: 7px; }"
        )
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        bar = QWidget(self)
        bar.setObjectName("inlineMarkdownToolbar")
        bh = QHBoxLayout(bar)
        bh.setContentsMargins(6, 4, 6, 4)
        bh.setSpacing(3)

        def tb(label: str, tip: str, width: int = 28) -> QPushButton:
            btn = w.make_tool_button(label, tip, False, width, bar)
            return btn

        b_h1 = tb("H1", "Heading 1")
        b_h2 = tb("H2", "Heading 2")
        b_bold = tb("B", "Bold (Ctrl+B)")
        b_italic = tb("I", "Italic (Ctrl+I)")
        b_task = tb("☐", "Checklist line")
        b_code = tb("`", "Inline code (Ctrl+E)")
        b_callout = tb("[!]", "Insert callout", 30)
        b_panel = tb("↗ Panel", "Open in Markdown Editor panel (Alt+E)", 62)
        b_done = tb("✓ Done", "Save and finish (Ctrl+Enter)", 58)
        b_done.setStyleSheet("background: #3d8ef0; color: #ffffff; border-radius: 4px; font-weight: 600;")

        for btn in (b_h1, b_h2, b_bold, b_italic, b_task, b_code, b_callout):
            bh.addWidget(btn)
        bh.addStretch(1)
        bh.addWidget(b_panel)
        bh.addWidget(b_done)
        root.addWidget(bar)

        self.edit = MarkdownTextEdit(self, inline_mode=True)
        self.edit.setFrameShape(QFrame.NoFrame)
        self.edit.setStyleSheet("background: #1a1e26; color: #e2e6f0; padding: 8px; border-bottom-left-radius: 7px; "
                                "border-bottom-right-radius: 7px;")
        self.edit.setPlainText(self._initial_text)
        root.addWidget(self.edit, 1)

        b_h1.clicked.connect(lambda: self.edit.toggle_heading(1))
        b_h2.clicked.connect(lambda: self.edit.toggle_heading(2))
        b_bold.clicked.connect(lambda: self.edit.wrap_selection("**", "**", "bold"))
        b_italic.clicked.connect(lambda: self.edit.wrap_selection("*", "*", "italic"))
        b_task.clicked.connect(self.edit.toggle_checklist)
        b_code.clicked.connect(lambda: self.edit.wrap_selection("`", "`", "code"))
        b_callout.clicked.connect(lambda: self.edit.insert_callout("note"))
        b_panel.clicked.connect(self._open_panel)
        b_done.clicked.connect(self.commit)

        self.edit.commitRequested.connect(self.commit)
        self.edit.cancelRequested.connect(self.cancel)
        self.edit.splitNextRequested.connect(self._split_next)
        self.edit.focusLost.connect(self._on_focus_lost)

        self.reposition()
        self.show()
        self.edit.setFocus(Qt.MouseFocusReason)
        cursor = self.edit.textCursor()
        cursor.movePosition(QTextCursor.End)
        self.edit.setTextCursor(cursor)

    def reposition(self) -> None:
        vp = self.view.viewport().rect()
        item = self.canvas.item(self.node_name) if self.canvas is not None else None
        if item is None and hasattr(self.view, "_canvas_doc"):
            item = self.view._canvas_doc.item(self.node_name)
        if item is not None:
            rect = self.view.mapFromScene(item.sceneBoundingRect()).boundingRect()
        else:
            rect = QRect(vp.center().x() - 220, vp.center().y() - 140, 440, 280)
        min_w, min_h = min(380, vp.width() - 16), min(220, vp.height() - 16)
        max_w, max_h = max(min_w, int(vp.width() * 0.9)), max(min_h, int(vp.height() * 0.88))
        width = max(min_w, min(max_w, rect.width() + 24))
        height = max(min_h, min(max_h, rect.height() + 54))
        x = max(8, min(rect.x(), vp.width() - width - 8))
        y = max(8, min(rect.y() - 32, vp.height() - height - 8))
        self.setGeometry(x, y, width, height)

    def _on_focus_lost(self) -> None:
        if self._finished:
            return
        # Keep open if a child popup or window activation isn't involved; otherwise commit.
        QTimer.singleShot(0, self._commit_if_unfocused)

    def _commit_if_unfocused(self) -> None:
        if self._finished:
            return
        try:
            if self.edit.hasFocus() or self.isAncestorOf(self.focusWidget()):
                return
        except RuntimeError:
            return
        self.commit()

    def _open_panel(self) -> None:
        if self._finished:
            return
        text = self.edit.toPlainText()
        node = self.node_name
        self._finished = True
        self.hide()
        self.deleteLater()
        self._on_open_panel(node, text)

    def _split_next(self) -> None:
        if self._finished:
            return
        text = self.edit.toPlainText()
        node = self.node_name
        self._finished = True
        self.hide()
        self.deleteLater()
        self._on_split_next(node, text)

    def commit(self) -> None:
        if self._finished:
            return
        self._finished = True
        text = self.edit.toPlainText()
        self.hide()
        self.deleteLater()
        self._on_commit(self.node_name, text, text != self._initial_text)

    def cancel(self) -> None:
        if self._finished:
            return
        self._finished = True
        self.hide()
        self.deleteLater()
        self._on_cancel(self.node_name)


class _PreviewCanvas(QWidget):
    """Scrollable native-painter Markdown preview inside the Markdown Editor panel."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._attrs: dict[str, Any] = {}
        self._width = 360.0

    def set_attrs(self, attrs: dict[str, Any]) -> None:
        self._attrs = dict(attrs)
        self._update_size()
        self.update()

    def set_view_width(self, width: int) -> None:
        w_val = max(200.0, float(width - 16))
        if abs(w_val - self._width) > 1.0:
            self._width = w_val
            self._update_size()
            self.update()

    def _preview_attrs(self) -> dict[str, Any]:
        return {**self._attrs, "width": self._width, "max_height": 0.0, "collapsed": False}

    def _update_size(self) -> None:
        layout = get_markdown_layout(self._preview_attrs())
        self.setMinimumSize(QSize(int(layout.width), int(layout.height)))
        self.resize(int(layout.width), int(layout.height))

    def paintEvent(self, _event) -> None:  # noqa: ANN001
        layout = get_markdown_layout(self._preview_attrs())
        painter = QPainter(self)
        painter.setRenderHints(QPainter.Antialiasing | QPainter.TextAntialiasing)
        layout.paint(painter)
        painter.end()


class _PreviewArea(QScrollArea):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWidgetResizable(False)
        self.setFrameShape(QFrame.NoFrame)
        self.canvas = _PreviewCanvas(self)
        self.setWidget(self.canvas)

    def resizeEvent(self, event) -> None:  # noqa: ANN001
        super().resizeEvent(event)
        self.canvas.set_view_width(self.viewport().width())


class MarkdownEditorPanel(QWidget):
    """Docked / pop-up rich Markdown editor with Source / Split / Preview, outline & sync."""

    def __init__(self, ui: Any, service: Any) -> None:
        super().__init__()
        self.ui = ui
        self.service = service
        self._node_name: str | None = None
        self._synced_text = ""
        self._updating = False
        self._committing = False
        self._mode = "split"  # "source", "split", "preview"

        self._commit_timer = QTimer(self)
        self._commit_timer.setSingleShot(True)
        self._commit_timer.setInterval(550)
        self._commit_timer.timeout.connect(self.commit_pending)

        root = QVBoxLayout(self)
        root.setContentsMargins(6, 6, 6, 6)
        root.setSpacing(6)

        # Header / mode + outline
        top = QHBoxLayout()
        top.setSpacing(4)
        self.title_label = QLabel("No Markdown note selected", self)
        self.title_label.setObjectName("cardTitle")
        top.addWidget(self.title_label, 1)

        self.outline_combo = QComboBox(self)
        self.outline_combo.setMinimumWidth(110)
        self.outline_combo.setMaximumWidth(180)
        self.outline_combo.setToolTip("Jump to heading")
        self.outline_combo.activated.connect(self._jump_outline)
        top.addWidget(self.outline_combo)

        self.mode_btns: dict[str, QPushButton] = {}
        for key, label in (("source", "Source"), ("split", "Split"), ("preview", "Preview")):
            btn = w.make_tool_button(label, f"{label} view", checkable=True, width=54, parent=self)
            btn.clicked.connect(lambda _c=False, k=key: self.set_mode(k))
            self.mode_btns[key] = btn
            top.addWidget(btn)
        root.addLayout(top)

        # Formatting toolbar
        tb_row = QHBoxLayout()
        tb_row.setSpacing(3)
        tb = lambda text, tip, width=28: w.make_tool_button(text, tip, False, width, self)  # noqa: E731
        self.btn_h1 = tb("H1", "Heading 1")
        self.btn_h2 = tb("H2", "Heading 2")
        self.btn_b = tb("B", "Bold (Ctrl+B)")
        self.btn_i = tb("I", "Italic (Ctrl+I)")
        self.btn_task = tb("☐", "Checklist line")
        self.btn_code = tb("`", "Inline code (Ctrl+E)")
        self.btn_callout = tb("[!]", "Insert callout", 30)
        self.btn_table = tb("⊞", "Insert table")
        self.btn_rule = tb("—", "Insert horizontal rule")
        for btn in (
            self.btn_h1, self.btn_h2, self.btn_b, self.btn_i, self.btn_task,
            self.btn_code, self.btn_callout, self.btn_table, self.btn_rule,
        ):
            tb_row.addWidget(btn)
        tb_row.addStretch(1)
        root.addLayout(tb_row)

        # Empty state
        self.empty_box = QWidget(self)
        el = QVBoxLayout(self.empty_box)
        el.setAlignment(Qt.AlignCenter)
        el.setSpacing(8)
        msg = QLabel("Select a Markdown note to edit, or create a new one.", self.empty_box)
        msg.setWordWrap(True)
        msg.setAlignment(Qt.AlignCenter)
        self.new_btn = QPushButton("+ New Markdown Note", self.empty_box)
        self.new_btn.clicked.connect(lambda: self.ui.app.run_command("markdown.add"))
        el.addWidget(msg)
        el.addWidget(self.new_btn, 0, Qt.AlignCenter)
        root.addWidget(self.empty_box, 1)

        # Editor + preview splitter
        self.splitter = QSplitter(Qt.Horizontal, self)
        self.editor = MarkdownTextEdit(self.splitter, inline_mode=False)
        self.preview = _PreviewArea(self.splitter)
        self.splitter.addWidget(self.editor)
        self.splitter.addWidget(self.preview)
        self.splitter.setStretchFactor(0, 1)
        self.splitter.setStretchFactor(1, 1)
        root.addWidget(self.splitter, 1)

        # Bottom sync bar (shown when source_path is set)
        self.sync_bar = QWidget(self)
        sb = QHBoxLayout(self.sync_bar)
        sb.setContentsMargins(4, 2, 4, 2)
        sb.setSpacing(6)
        self.source_label = QLabel("", self.sync_bar)
        self.source_label.setObjectName("pathLabel")
        self.status_label = QLabel("", self.sync_bar)
        self.pull_btn = w.make_tool_button("Pull ↓", "Pull changes from original .md file", width=54, parent=self.sync_bar)
        self.push_btn = w.make_tool_button("Push ↑", "Push edits back to original .md file", width=54, parent=self.sync_bar)
        self.pull_btn.clicked.connect(lambda: self._sync_action("markdown.pull_ui"))
        self.push_btn.clicked.connect(lambda: self._sync_action("markdown.push_ui"))
        sb.addWidget(self.source_label, 1)
        sb.addWidget(self.status_label)
        sb.addWidget(self.pull_btn)
        sb.addWidget(self.push_btn)
        root.addWidget(self.sync_bar)

        self.btn_h1.clicked.connect(lambda: self.editor.toggle_heading(1))
        self.btn_h2.clicked.connect(lambda: self.editor.toggle_heading(2))
        self.btn_b.clicked.connect(lambda: self.editor.wrap_selection("**", "**", "bold"))
        self.btn_i.clicked.connect(lambda: self.editor.wrap_selection("*", "*", "italic"))
        self.btn_task.clicked.connect(self.editor.toggle_checklist)
        self.btn_code.clicked.connect(lambda: self.editor.wrap_selection("`", "`", "code"))
        self.btn_callout.clicked.connect(lambda: self.editor.insert_callout("note"))
        self.btn_table.clicked.connect(self.editor.insert_table)
        self.btn_rule.clicked.connect(self.editor.insert_rule)

        self.editor.textChanged.connect(self._on_text_changed)
        self.editor.commitRequested.connect(self.commit_pending)
        self.editor.focusLost.connect(self.commit_pending)

        self.set_mode("split")
        self.refresh()

    def set_mode(self, mode: str) -> None:
        if mode not in ("source", "split", "preview"):
            mode = "split"
        self._mode = mode
        for k, btn in self.mode_btns.items():
            btn.setChecked(k == mode)
        self.editor.setVisible(mode in ("source", "split"))
        self.preview.setVisible(mode in ("split", "preview"))
        if mode in ("split", "preview"):
            self._update_preview()

    def _selected_markdown_name(self) -> str | None:
        names = [n for n in self.ui.session.selection.names
                 if self.ui.canvas.nodes.get(n, {}).get("type") == TYPE]
        return names[0] if len(names) == 1 else None

    def commit_pending(self) -> None:
        self._commit_timer.stop()
        if self._updating or self._committing or not self._node_name:
            return
        scene = self.ui.session.scene
        if not scene.has(self._node_name):
            return
        text = normalize_newlines(self.editor.toPlainText())
        if text != self._synced_text:
            self._committing = True
            try:
                self._synced_text = text
                self.ui.app.run_command("markdown.set_markdown", self._node_name, text)
                self._refresh_sync_bar()
            finally:
                self._committing = False

    def refresh(self) -> None:
        name = self._selected_markdown_name()
        if name != self._node_name:
            self.commit_pending()
            self._node_name = name
        has_note = name is not None and name in self.ui.canvas.nodes
        self.empty_box.setVisible(not has_note)
        self.splitter.setVisible(has_note)
        self.outline_combo.setEnabled(has_note)
        if not has_note:
            self.title_label.setText("No Markdown note selected")
            self.sync_bar.setVisible(False)
            self._updating = True
            self.editor.setPlainText("")
            self._synced_text = ""
            self._updating = False
            self.outline_combo.clear()
            return
        assert name is not None
        node = self.ui.canvas.nodes[name]
        attrs = node.get("attrs", {})
        md = normalize_newlines(str(attrs.get("markdown", "")))
        self.title_label.setText(name)
        if md != self._synced_text or (not self.editor.hasFocus() and md != normalize_newlines(self.editor.toPlainText())):
            self._updating = True
            try:
                pos = self.editor.textCursor().position()
                self.editor.setPlainText(md)
                cur = self.editor.textCursor()
                cur.setPosition(min(pos, len(md)))
                self.editor.setTextCursor(cur)
                self._synced_text = md
            finally:
                self._updating = False
        self._refresh_outline(md)
        self._update_preview(attrs)
        self._refresh_sync_bar()

    def _on_text_changed(self) -> None:
        if self._updating or not self._node_name:
            return
        md = self.editor.toPlainText()
        self._refresh_outline(md)
        self._update_preview()
        self._commit_timer.start()

    def _update_preview(self, attrs: dict[str, Any] | None = None) -> None:
        if not self._node_name or self._node_name not in self.ui.canvas.nodes:
            return
        base = attrs or self.ui.canvas.nodes[self._node_name].get("attrs", {})
        live = {**base, "markdown": self.editor.toPlainText()}
        self.preview.canvas.set_attrs(live)

    def _refresh_outline(self, md: str) -> None:
        self.outline_combo.blockSignals(True)
        try:
            self.outline_combo.clear()
            parsed = parse_markdown(md)
            if not parsed.outline:
                self.outline_combo.addItem("Outline (no headings)", -1)
            else:
                self.outline_combo.addItem(f"Outline ({len(parsed.outline)})", -1)
                for level, heading_text, line in parsed.outline:
                    indent = "  " * (level - 1)
                    self.outline_combo.addItem(f"{indent}{heading_text}", line)
        finally:
            self.outline_combo.blockSignals(False)

    def _jump_outline(self, index: int) -> None:
        line = self.outline_combo.itemData(index)
        if isinstance(line, int) and line >= 0:
            block = self.editor.document().findBlockByNumber(line)
            if block.isValid():
                cursor = QTextCursor(block)
                self.editor.setTextCursor(cursor)
                self.editor.setFocus()
                self.editor.centerCursor()
        self.outline_combo.setCurrentIndex(0)

    def _refresh_sync_bar(self) -> None:
        if not self._node_name or not self.ui.session.scene.has(self._node_name):
            self.sync_bar.setVisible(False)
            return
        info = self.ui.session.services.require("markdown").sync_status(self._node_name)
        status = info["status"]
        if status == "none":
            self.sync_bar.setVisible(False)
            return
        self.sync_bar.setVisible(True)
        name = Path(info["resolved"] or info["path"]).name
        self.source_label.setText(name)
        self.source_label.setToolTip(info["resolved"] or info["path"])
        labels = {
            "synced": ("Synced", "#5fb878"),
            "local_changed": ("Local edited", "#ee9a4d"),
            "disk_changed": ("Disk updated", "#5b9bf0"),
            "both_changed": ("Diverged", "#e0605e"),
            "missing": ("Missing", "#d27b7b"),
        }
        text, color = labels.get(status, (status, "#8a93a3"))
        self.status_label.setText(text)
        self.status_label.setStyleSheet(f"color: {color}; font-weight: 600;")

    def _sync_action(self, command: str) -> None:
        self.commit_pending()
        if self._node_name:
            self.ui.app.run_command(command, [self._node_name] if "pull" in command else self._node_name)
            self.refresh()
