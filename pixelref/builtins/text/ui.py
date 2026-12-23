"""Qt side of the text plugin: item factory, inspector sections, width handles, actions."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from PySide6.QtCore import QPointF, QRectF, QTimer, QUrl, Qt
from PySide6.QtGui import QColor, QDesktopServices, QFont, QIcon, QPainter, QPen, QPixmap, QTransform
from PySide6.QtWidgets import (QApplication, QColorDialog, QComboBox, QDialog, QFileDialog, QFontComboBox,
                               QHBoxLayout, QInputDialog, QLabel, QLineEdit, QListWidget, QListWidgetItem,
                               QPushButton, QVBoxLayout)
from shiboken6 import isValid

from pixelref.plugin_api import CommandError, fast_copy
from pixelref.plugin_api.contracts import IngestHandler, InspectorSection, PaletteButton, SelectionInfo
from pixelref.plugin_api.ui import HANDLED, InputHandler, PointerEvent, icon, theme
from pixelref.plugin_api.ui import widgets as w

from . import CONTEXT_MENU_CUSTOM_LIMIT, DEFAULT_STYLE_KEYS, NO_HIGHLIGHT, TEXT_PRESETS, TEXT_STYLE_KEYS
from .items import EDITING, TextItem

# What Copy Text Style takes from a whole note: its look, not its size or text.
COPIED_NOTE_KEYS = tuple(key for key in DEFAULT_STYLE_KEYS if key != "text_width")


def _preset_swatch_icon(style: dict[str, Any]) -> QIcon:
    """Paint a compact 18x18 swatch previewing a note style preset's box, border, highlight and text."""
    pix = QPixmap(18, 18)
    pix.fill(Qt.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.Antialiasing, True)
    bg = w.color_from(style.get("background_color", [0, 0, 0, 0]), (0, 0, 0, 0))
    fill = bg if bg.alpha() > 0 else QColor(42, 45, 52)
    border_w = float(style.get("border_width", 0.0) or 0.0)
    border = w.color_from(style.get("border_color", [220, 220, 220, 255]), (220, 220, 220, 255))
    p.setBrush(fill)
    p.setPen(QPen(border, 1.5) if border_w > 0 else QPen(QColor(80, 84, 96, 140), 1.0))
    p.drawRoundedRect(1, 1, 16, 16, 3.0, 3.0)
    hl = w.color_from(style.get("highlight_color", list(NO_HIGHLIGHT)), tuple(NO_HIGHLIGHT))
    if hl.alpha() > 0:
        p.setPen(Qt.NoPen)
        p.setBrush(hl)
        p.drawRect(3, 12, 12, 3)
    fg = w.color_from(style.get("color", [220, 220, 220]))
    font = QFont()
    font.setPixelSize(11)
    font.setBold(bool(style.get("bold", False)))
    p.setFont(font)
    p.setPen(fg)
    p.drawText(QRectF(1, 1, 16, 16), Qt.AlignCenter, "A")
    p.end()
    return QIcon(pix)


class PresetManagerDialog(QDialog):
    """Search, apply, save, update, pin, rename and delete note style presets."""

    def __init__(self, ui: Any, service: TextService, parent: Any = None) -> None:
        super().__init__(parent)
        self.ui = ui
        self.service = service
        self.setWindowTitle("Style Presets")
        self.resize(460, 440)

        root = QVBoxLayout(self)
        self.filter_edit = QLineEdit(self)
        self.filter_edit.setPlaceholderText("Filter presets…")
        self.filter_edit.setClearButtonEnabled(True)
        root.addWidget(self.filter_edit)

        self.list_widget = QListWidget(self)
        root.addWidget(self.list_widget, 1)

        row1 = QHBoxLayout()
        self.apply_btn = QPushButton("Apply", self)
        self.save_btn = QPushButton("Save New…", self)
        self.update_btn = QPushButton("Update", self)
        self.pin_btn = QPushButton("Pin", self)
        self.rename_btn = QPushButton("Rename…", self)
        self.delete_btn = QPushButton("Delete", self)
        self.close_btn = QPushButton("Close", self)
        for btn in (self.apply_btn, self.save_btn, self.update_btn, self.pin_btn, self.rename_btn, self.delete_btn):
            row1.addWidget(btn)
        root.addLayout(row1)

        row2 = QHBoxLayout()
        row2.addStretch(1)
        row2.addWidget(self.close_btn)
        root.addLayout(row2)

        self.filter_edit.textChanged.connect(self._rebuild_list)
        self.list_widget.currentItemChanged.connect(lambda _c, _p: self._update_buttons())
        self.list_widget.itemDoubleClicked.connect(lambda _item: self._apply_selected())
        self.apply_btn.clicked.connect(self._apply_selected)
        self.save_btn.clicked.connect(self._save_new)
        self.update_btn.clicked.connect(self._update_selected)
        self.pin_btn.clicked.connect(self._toggle_pin)
        self.rename_btn.clicked.connect(self._rename_selected)
        self.delete_btn.clicked.connect(self._delete_selected)
        self.close_btn.clicked.connect(self.accept)

        self._rebuild_list()

    def _selected_entry(self) -> tuple[str, bool, bool] | None:
        item = self.list_widget.currentItem()
        return item.data(Qt.UserRole) if item is not None else None

    def _rebuild_list(self) -> None:
        prev = self._selected_entry()
        prev_name = prev[0] if prev else None
        query = self.filter_edit.text().strip().lower()
        app = self.ui.app
        custom = app.run_command("text.custom_presets") or {}
        ordered = app.run_command("text.ordered_custom_presets") or []
        pinned = set((app.run_command("text.preset_meta") or {}).get("pinned", []))

        self.list_widget.clear()
        entries: list[tuple[str, dict[str, Any], bool, bool]] = []
        for name in ordered:
            if name in custom:
                entries.append((name, custom[name], True, name in pinned))
        for name, style in TEXT_PRESETS.items():
            if name not in custom:
                entries.append((name, style, False, False))

        restore_row = 0
        for name, style, is_custom, is_pinned in entries:
            if query and query not in name.lower():
                continue
            label = f"★ {name}" if is_pinned else (name if is_custom else f"{name}  (built-in)")
            item = QListWidgetItem(_preset_swatch_icon(style), label)
            item.setData(Qt.UserRole, (name, is_custom, is_pinned))
            self.list_widget.addItem(item)
            if name == prev_name:
                restore_row = self.list_widget.count() - 1
        if self.list_widget.count():
            self.list_widget.setCurrentRow(restore_row)
        self._update_buttons()

    def _update_buttons(self) -> None:
        has_note = bool(selected_notes(self.ui))
        entry = self._selected_entry()
        is_custom = bool(entry and entry[1])
        is_pinned = bool(entry and entry[2])
        self.apply_btn.setEnabled(entry is not None and has_note)
        self.save_btn.setEnabled(has_note)
        self.update_btn.setEnabled(is_custom and has_note)
        self.pin_btn.setEnabled(is_custom)
        self.pin_btn.setText("Unpin" if is_pinned else "Pin")
        self.rename_btn.setEnabled(is_custom)
        self.delete_btn.setEnabled(is_custom)

    def _apply_selected(self) -> None:
        entry = self._selected_entry()
        if entry is None or not selected_notes(self.ui):
            return
        self.ui.app.run_command("text.apply_preset", entry[0])
        self._rebuild_list()

    def _save_new(self) -> None:
        if self.ui.app.run_command("text.save_preset_dialog"):
            self._rebuild_list()

    def _update_selected(self) -> None:
        entry = self._selected_entry()
        notes = selected_notes(self.ui)
        if entry is None or not entry[1] or not notes:
            return
        self.ui.app.run_command("text.save_preset", entry[0], notes[0])
        self.service.presets_changed()
        self.ui.status(f"Updated preset “{entry[0]}”")
        self._rebuild_list()

    def _toggle_pin(self) -> None:
        entry = self._selected_entry()
        if entry is None or not entry[1]:
            return
        self.ui.app.run_command("text.pin_preset", entry[0], not entry[2])
        self.service.presets_changed()
        self._rebuild_list()

    def _rename_selected(self) -> None:
        entry = self._selected_entry()
        if entry is None or not entry[1]:
            return
        new_name, ok = QInputDialog.getText(self, "Rename style preset", "New name:", text=entry[0])
        clean = new_name.strip() if ok else ""
        if not clean or clean == entry[0]:
            return
        try:
            self.ui.app.run_command("text.rename_preset", entry[0], clean)
        except CommandError as exc:
            self.ui.toast(str(exc))
            return
        self.service.presets_changed()
        self._rebuild_list()

    def _delete_selected(self) -> None:
        entry = self._selected_entry()
        if entry is None or not entry[1]:
            return
        self.ui.app.run_command("text.delete_preset", entry[0])
        self.service.presets_changed()
        self.ui.status(f"Deleted preset “{entry[0]}”")
        self._rebuild_list()


class TextService:
    def __init__(self, ui: Any) -> None:
        self.ui = ui
        self.sections: list[Any] = []
        self.copied_style: dict[str, Any] | None = None

    def editing_item(self) -> TextItem | None:
        """The note being edited on the canvas, if any (tracked, not the scene's focus
        item: that is cleared while a colour dialog is open, but editing continues)."""
        items = self.ui.canvas.items
        for item in list(EDITING):
            try:
                if item.editing and items.get(item.node_name) is item:
                    return item
            except RuntimeError:  # its Qt object is gone
                EDITING.discard(item)
        return None

    def commit_editing(self) -> bool:
        editor = self.editing_item()
        if editor is not None:
            editor.commit_edit()
            return True
        return False

    def format_changed(self, item: TextItem) -> None:
        for section in list(self.sections):
            try:
                section.on_format_changed(item)
            except RuntimeError:
                self.sections.remove(section)

    def presets_changed(self) -> None:
        for section in list(self.sections):
            if hasattr(section, "_refresh_presets"):
                try:
                    section._refresh_presets()
                except RuntimeError:
                    self.sections.remove(section)


class TextSection(w.InspectorSection):
    def __init__(self, ui: Any, service: TextService, parent: Any) -> None:
        super().__init__("text", "Text", parent)
        self.ui = ui
        self.service = service
        self._updating = False
        self._names: list[str] = []
        body = self.body
        self.text_edit = w.TextField(body)
        self.text_edit.setFixedHeight(56)
        self.text_preset_combo = QComboBox(body)
        self.text_preset_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.text_preset_combo.setMinimumContentsLength(8)
        self.save_preset_btn = w.make_tool_button(
            "+", "Save this note's style as a preset…",
            width=28, parent=body)
        self.save_preset_btn.clicked.connect(lambda: self.ui.app.run_command("text.save_preset_dialog"))
        w.install_context_menu(self.save_preset_btn, self._preset_button_menu)
        self.manage_presets_btn = w.make_tool_button(
            "…", "Manage style presets (search, pin, rename, delete)…",
            width=28, parent=body)
        self.manage_presets_btn.clicked.connect(lambda: self.ui.app.run_command("text.manage_presets"))
        self._refresh_presets()
        self.font_combo = QFontComboBox(body)
        self.font_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.font_combo.setMinimumContentsLength(8)
        self.font_size_spin = w.make_spin(body, minimum=4.0, maximum=400.0, step=1.0, default=14.0,
                                          soft_range=(6.0, 96.0))
        self.font_size_spin.setDecimals(1)
        tb = lambda text, tip, checkable=False, width=28: w.make_tool_button(text, tip, checkable, width, body)  # noqa: E731
        self.font_smaller_btn = tb("A−", "Smaller text (Ctrl+Shift+<)")
        self.font_bigger_btn = tb("A+", "Bigger text (Ctrl+Shift+>)")
        self.bold_btn = tb("B", "Bold (Ctrl+B)", True)
        self.italic_btn = tb("I", "Italic (Ctrl+I while editing)", True)
        self.underline_btn = tb("U", "Underline (Ctrl+U)", True)
        self.strike_btn = tb("S", "Strikethrough (Ctrl+Shift+X)", True)
        for button, attr in ((self.bold_btn, "setBold"), (self.italic_btn, "setItalic"),
                             (self.underline_btn, "setUnderline"), (self.strike_btn, "setStrikeOut")):
            font = QFont()
            getattr(font, attr)(True)
            button.setFont(font)
        self.align_btns = {key: tb(glyph, tip, True) for key, glyph, tip in
                           (("left", "⇤", "Align left"), ("center", "↔", "Center"), ("right", "⇥", "Align right"))}
        self._text_color = QColor(220, 220, 220)
        self._highlight_color = QColor(255, 235, 59, 160)
        self.text_color_btn = tb("A", "Text color")
        self.highlight_btn = tb("ab", "Highlight color (marker behind the text)")
        self.clear_highlight_btn = tb("⌀", "Remove highlight")
        self.clear_format_btn = tb("Tx", "Clear formatting", width=32)
        self.text_scope_label = QLabel("", body)
        self.text_scope_label.setObjectName("pathLabel")
        self.text_scope_label.setWordWrap(True)
        self.default_style_btn = w.make_tool_button(
            "Use as default", "New notes get this note's style (font, colours, box) — kept across restarts. "
            "Right-click: back to the plain style", width=110, parent=body)
        self.default_style_btn.clicked.connect(self._save_default_style)
        w.install_context_menu(self.default_style_btn, lambda: [
            ("Use this note's style for new notes", self._save_default_style),
            ("New notes: plain style", self._clear_default_style)])
        form = self.form
        form.addRow(w.hrow(body, self.text_preset_combo, self.save_preset_btn, self.manage_presets_btn))
        form.addRow(self.text_edit)
        form.addRow("Font", self.font_combo)
        form.addRow("Size", w.hrow(body, self.font_size_spin, self.font_smaller_btn, self.font_bigger_btn))
        form.addRow("Style", w.hrow(body, self.bold_btn, self.italic_btn, self.underline_btn, self.strike_btn, None,
                                    *self.align_btns.values()))
        form.addRow("Color", w.hrow(body, self.text_color_btn, self.highlight_btn, self.clear_highlight_btn, None,
                                    self.clear_format_btn))
        self.link_btn = tb("🔗", "Link the selected text, or the whole note, to a web page or file (Ctrl+K while "
                           "typing) · Ctrl+click a link to open it", width=32)
        self.checklist_btn = tb("☑", "Checklist: a box in front of each line · click a box to tick it", width=32)
        self.copy_style_btn = tb("Copy", "Copy text style (Ctrl+Shift+C)", width=44)
        self.paste_style_btn = tb("Paste", "Paste text style onto the selected text or notes (Ctrl+Shift+V)", width=48)
        form.addRow("More", w.hrow(body, self.link_btn, self.checklist_btn, None, QLabel("Style", body),
                                   self.copy_style_btn, self.paste_style_btn))
        form.addRow(self.text_scope_label)
        form.addRow(w.hrow(body, self.default_style_btn))
        run = ui.app.run_command
        self.link_btn.clicked.connect(lambda: run("text.link_dialog"))
        self.checklist_btn.clicked.connect(lambda: run("text.toggle_checklist"))
        self.copy_style_btn.clicked.connect(lambda: run("text.copy_style"))
        self.paste_style_btn.clicked.connect(lambda: run("text.paste_style"))

        self.text_edit.editingFinished.connect(self._on_text_field_edited)
        self.text_preset_combo.activated.connect(self._apply_preset)
        self.font_combo.currentFontChanged.connect(self._on_font_family_changed)
        self.font_size_spin.editingFinished.connect(self._on_font_size_edited)
        # Dragging the size previews live (not while typing in a note: that applies on release).
        w.bind_edits(ui.app, self.font_size_spin,
                     lambda _value: self.editor() is None and self._on_font_size_edited(), "Text size", commit=False)
        self.font_smaller_btn.clicked.connect(lambda: self._step_size(-1))
        self.font_bigger_btn.clicked.connect(lambda: self._step_size(1))
        for key, button in (("bold", self.bold_btn), ("italic", self.italic_btn), ("underline", self.underline_btn),
                            ("strike", self.strike_btn)):
            button.clicked.connect(lambda _checked=False, k=key: self.toggle_style(k))
        for key, button in self.align_btns.items():
            button.clicked.connect(lambda _checked=False, k=key: self.set_box({"align": k}, "Align text"))
        self.text_color_btn.clicked.connect(self._pick_text_color)
        self.highlight_btn.clicked.connect(self._pick_highlight)
        self.clear_highlight_btn.clicked.connect(
            lambda: self.apply_format("highlight_color", list(NO_HIGHLIGHT), "Remove highlight"))
        self.clear_format_btn.clicked.connect(self._clear_formatting)
        service.sections.append(self)

    # ---- Helpers -----------------------------------------------------------------------

    def editor(self) -> TextItem | None:
        return self.service.editing_item()

    def set_attrs(self, updates: dict[str, Any], label: str, strip: tuple[str, ...] = ()) -> None:
        if not self._names:
            return
        self.ui.app.run_command("text.set_attrs", updates, self._names, list(strip), label)

    def set_box(self, updates: dict[str, Any], label: str) -> None:
        if self._updating:
            return
        self.set_attrs(updates, label)

    def apply_format(self, key: str, value: Any, label: str) -> None:
        """Character styles go to the selected words while editing, else to the whole note."""
        if self._updating:
            return
        editor = self.editor()
        if editor is not None:
            editor.merge_format(key, value)
            return
        self.set_attrs({key: value}, label, strip=(key,))

    def toggle_style(self, key: str) -> None:
        editor = self.editor()
        if editor is not None:
            value = not bool(editor.format_state(key))
        else:
            nodes = self.ui.canvas.nodes
            if not self._names:
                return
            value = not all(bool(nodes[n]["attrs"].get(key, False)) for n in self._names if n in nodes)
        self.apply_format(key, value, f"{'Set' if value else 'Clear'} {key}")
        {"bold": self.bold_btn, "italic": self.italic_btn, "underline": self.underline_btn,
         "strike": self.strike_btn}[key].setChecked(value)

    def _step_size(self, direction: int) -> None:
        editor = self.editor()
        if editor is not None:
            editor.step_font_size(direction)
            return
        if not self._names:
            return
        current = float(self.ui.canvas.nodes[self._names[0]]["attrs"].get("font_size", 14))
        new_size = max(4.0, round(current * (1.15 if direction > 0 else 1 / 1.15)))
        if new_size == current:
            new_size = max(4.0, current + direction)
        self.set_attrs({"font_size": new_size}, "Text size", strip=("font_size",))

    def _save_default_style(self) -> None:
        if self._names and self.ui.app.run_command("text.save_default_style", self._names[0]) is not None:
            self.ui.status("New notes now use this note's style")

    def _clear_default_style(self) -> None:
        self.ui.app.run_command("text.clear_default_style")
        self.ui.status("New notes use the plain style")

    def _on_font_size_edited(self) -> None:
        if self._updating:
            return
        value = round(self.font_size_spin.value(), 1)
        editor = self.editor()
        if editor is not None:
            editor.merge_format("font_size", value)
            return
        self.set_attrs({"font_size": value}, "Text size", strip=("font_size",))

    def _on_font_family_changed(self, font: QFont) -> None:
        if not self._updating:
            self.set_attrs({"font_family": font.family()}, "Font")

    def _on_text_field_edited(self) -> None:
        if self._updating or len(self._names) != 1:
            return
        text = self.text_edit.text()
        attrs = self.ui.canvas.nodes.get(self._names[0], {}).get("attrs", {})
        if text == attrs.get("text", ""):
            return
        if not text.strip():
            self.ui.app.run_command("delete", self._names)
            return
        # Retyping the whole text from the inspector drops per-word formatting.
        self.set_attrs({"text": text, "runs": None}, "Edit text")

    def _refresh_presets(self) -> None:
        self.text_preset_combo.blockSignals(True)
        try:
            self.text_preset_combo.clear()
            self.text_preset_combo.addItem("Apply a style preset…")
            for name, style in TEXT_PRESETS.items():
                self.text_preset_combo.addItem(_preset_swatch_icon(style), name)
            custom = self.ui.app.run_command("text.custom_presets") or {}
            ordered = self.ui.app.run_command("text.ordered_custom_presets") or []
            extra = [name for name in ordered if name in custom and name not in TEXT_PRESETS]
            if extra:
                self.text_preset_combo.insertSeparator(self.text_preset_combo.count())
                for name in extra:
                    self.text_preset_combo.addItem(_preset_swatch_icon(custom[name]), name)
            self.text_preset_combo.setCurrentIndex(0)
        finally:
            self.text_preset_combo.blockSignals(False)

    def _preset_button_menu(self) -> list[Any]:
        return [
            ("Save current style as preset…", lambda: self.ui.app.run_command("text.save_preset_dialog")),
            ("Manage style presets…", lambda: self.ui.app.run_command("text.manage_presets")),
        ]

    def _apply_preset(self, index: int) -> None:
        name = self.text_preset_combo.itemText(index)
        self.text_preset_combo.setCurrentIndex(0)
        if index <= 0 or not name or not self._names:
            return
        self.ui.app.run_command("text.apply_preset", name, self._names)

    def _clear_formatting(self) -> None:
        editor = self.editor()
        if editor is not None:
            editor.clear_formatting()
            return
        if self._names:
            self.ui.app.run_command("text.clear_formatting", self._names)

    def _pick_text_color(self) -> None:
        def live(color: QColor) -> None:
            self._text_color = color
            self._refresh_swatches(True)
            self.apply_format("color", w.rgb(color), "Text color")

        # While editing words in place there is no canvas edit to preview: apply on OK.
        w.pick_color_live(self.ui.app, self.window(), self._text_color, "Text color", live, "Text color",
                          live=self.editor() is None)

    def _pick_highlight(self) -> None:
        start = QColor(self._highlight_color)
        if start.alpha() == 0:
            start.setAlpha(160)

        def live(color: QColor) -> None:
            if color.alpha() == 0:
                color.setAlpha(160)
            self._highlight_color = color
            self._refresh_swatches(True)
            self.apply_format("highlight_color", w.rgba(color), "Highlight color")

        w.pick_color_live(self.ui.app, self.window(), start, "Highlight color", live, "Highlight color",
                          alpha=True, live=self.editor() is None)

    def _refresh_swatches(self, highlight_on: bool) -> None:
        w.swatch(self.text_color_btn, self._text_color)
        w.swatch(self.highlight_btn, self._highlight_color, highlight_on)

    # ---- Populate ------------------------------------------------------------------------

    def refresh(self, info: SelectionInfo) -> None:
        self._names = [n["name"] for n in info.nodes if n["type"] == "annotation_text"]
        multi = len(self._names) > 1
        attrs = info.nodes[0]["attrs"] if info.nodes else {}
        self._updating = True
        try:
            self._refresh_presets()
            self.text_edit.setEnabled(not multi)
            self.text_edit.setText("" if multi else str(attrs.get("text", "")))
            family = str(attrs.get("font_family", "") or "")
            self.font_combo.setCurrentFont(QFont(family) if family else QFont())
            self.font_size_spin.setValue(float(attrs.get("font_size", 14)))
            self.bold_btn.setChecked(bool(attrs.get("bold", False)))
            self.italic_btn.setChecked(bool(attrs.get("italic", False)))
            self.underline_btn.setChecked(bool(attrs.get("underline", False)))
            self.strike_btn.setChecked(bool(attrs.get("strike", False)))
            align = str(attrs.get("align", "left"))
            for key, button in self.align_btns.items():
                button.setChecked(key == align)
            self._text_color = w.color_from(attrs.get("color", [220, 220, 220]))
            highlight = w.color_from(attrs.get("highlight_color", list(NO_HIGHLIGHT)), tuple(NO_HIGHLIGHT))
            if highlight.alpha() > 0:
                self._highlight_color = highlight
            self._refresh_swatches(highlight.alpha() > 0)
            self._update_scope_label()
        finally:
            self._updating = False

    def _update_scope_label(self) -> None:
        editor = self.editor()
        if editor is None:
            hint = "Styles apply to the whole note · double-click a note to style selected words"
        elif editor.has_selection():
            hint = "Styling the selected text · Esc to finish editing"
        else:
            hint = "Editing: select words to style them, or styles apply to all text"
        self.text_scope_label.setText(hint)

    def on_format_changed(self, item: TextItem) -> None:
        if self._names != [item.node_name]:
            return
        self._updating = True
        try:
            for key, button in (("bold", self.bold_btn), ("italic", self.italic_btn),
                                ("underline", self.underline_btn), ("strike", self.strike_btn)):
                button.setChecked(bool(item.format_state(key) if item.editing else item.style_value(key)))
            size = item.format_state("font_size") if item.editing else item.style_value("font_size")
            self.font_size_spin.setValue(float(size))
        finally:
            self._updating = False
        self._update_scope_label()


class TextBoxSection(w.InspectorSection):
    def __init__(self, ui: Any, text_section_getter: Any, parent: Any) -> None:
        super().__init__("text_box", "Text box", parent)
        self.ui = ui
        self._updating = False
        self._names: list[str] = []
        body = self.body
        self._bg = QColor(0, 0, 0, 0)
        self._border = QColor(220, 220, 220)
        tb = lambda text, tip, checkable=False, width=28: w.make_tool_button(text, tip, checkable, width, body)  # noqa: E731
        self.text_bg_btn = tb("", "Box background color")
        self.text_border_btn = tb("", "Border color")
        self.text_fill_style_combo = w.make_combo(w.FILL_STYLE_CHOICES, body)
        self.text_border_style_combo = w.make_combo(w.LINE_STYLE_CHOICES, body)
        self.text_border_width_spin = w.make_spin(body, minimum=0.0, maximum=100.0, step=0.5, soft_range=(0.0, 20.0))
        self.text_radius_spin = w.make_spin(body, minimum=0.0, maximum=500.0, step=1.0, soft_range=(0.0, 60.0))
        self.text_padding_spin = w.make_spin(body, minimum=0.0, maximum=500.0, step=1.0, default=4.0,
                                             soft_range=(0.0, 60.0))
        self.text_width_spin = w.make_spin(body, minimum=0.0, maximum=20000.0, step=10.0, soft_range=(0.0, 1200.0))
        self.text_width_spin.setSpecialValueText("Auto")
        self.text_width_spin.setToolTip("Fixed box width — text wraps inside it. Drag a note's side handles to resize.")
        self.text_auto_width_btn = tb("Auto", "Fit the box to the text", width=40)
        form = self.form
        form.addRow("Width", w.hrow(body, self.text_width_spin, self.text_auto_width_btn))
        form.addRow("Fill", w.hrow(body, self.text_bg_btn, self.text_fill_style_combo))
        form.addRow("Border", w.hrow(body, self.text_border_btn, self.text_border_style_combo))
        form.addRow(w.ScrubLabel("Thickness", self.text_border_width_spin, 0.1, body), self.text_border_width_spin)
        form.addRow(w.ScrubLabel("Radius", self.text_radius_spin, 0.5, body), self.text_radius_spin)
        form.addRow(w.ScrubLabel("Padding", self.text_padding_spin, 0.5, body), self.text_padding_spin)
        self.text_bg_btn.clicked.connect(self._pick_bg)
        self.text_border_btn.clicked.connect(self._pick_border)
        self.text_fill_style_combo.currentIndexChanged.connect(
            lambda _i: self._set({"fill_style": self.text_fill_style_combo.currentData()}, "Fill style"))
        self.text_border_style_combo.currentIndexChanged.connect(
            lambda _i: self._set({"border_style": self.text_border_style_combo.currentData()}, "Border style"))
        for spin, attr, label in ((self.text_border_width_spin, "border_width", "Border width"),
                                  (self.text_radius_spin, "corner_radius", "Corner radius"),
                                  (self.text_padding_spin, "padding", "Padding"),
                                  (self.text_width_spin, "text_width", "Text box width")):
            spin.editingFinished.connect(lambda s=spin, a=attr, lbl=label: self._set({a: round(s.value(), 3)}, lbl))
            w.bind_edits(ui.app, spin, lambda _v, s=spin, a=attr, lbl=label: self._set({a: round(s.value(), 3)}, lbl),
                         label, commit=False)
        self.text_auto_width_btn.clicked.connect(lambda: self._set({"text_width": 0.0}, "Auto text width"))

    def _set(self, updates: dict[str, Any], label: str) -> None:
        if self._updating or not self._names:
            return
        self.ui.app.run_command("text.set_attrs", updates, self._names, [], label)

    def _pick_bg(self) -> None:
        start = QColor(self._bg)
        if start.alpha() == 0:
            start = QColor(40, 44, 52, 220)
        fill_style = self.text_fill_style_combo.currentData()

        def live(color: QColor) -> None:
            self._bg = color
            updates: dict[str, Any] = {"background_color": w.rgba(color)}
            if fill_style == "none":
                updates["fill_style"] = "solid"
            self._set(updates, "Box background")

        w.pick_color_live(self.ui.app, self.window(), start, "Box background color", live, "Box background",
                          alpha=True)

    def _pick_border(self) -> None:
        width = self.text_border_width_spin.value()
        border_style = self.text_border_style_combo.currentData()

        def live(color: QColor) -> None:
            self._border = color
            updates: dict[str, Any] = {"border_color": w.rgba(color)}
            if width <= 0:
                updates["border_width"] = 1.5
            if border_style == "none":
                updates["border_style"] = "solid"
            self._set(updates, "Border color")

        w.pick_color_live(self.ui.app, self.window(), self._border, "Border color", live, "Border color",
                          alpha=True)

    def refresh(self, info: SelectionInfo) -> None:
        self._names = [n["name"] for n in info.nodes if n["type"] == "annotation_text"]
        attrs = info.nodes[0]["attrs"] if info.nodes else {}
        self._updating = True
        try:
            self._bg = w.color_from(attrs.get("background_color", [0, 0, 0, 0]), (0, 0, 0, 0))
            self._border = w.color_from(attrs.get("border_color", [220, 220, 220, 255]))
            w.set_combo(self.text_fill_style_combo, attrs.get("fill_style", "solid"))
            w.set_combo(self.text_border_style_combo, attrs.get("border_style", "solid"))
            self.text_border_width_spin.setValue(float(attrs.get("border_width", 0.0)))
            self.text_radius_spin.setValue(float(attrs.get("corner_radius", 0.0)))
            self.text_padding_spin.setValue(float(attrs.get("padding", 4.0)))
            self.text_width_spin.setValue(float(attrs.get("text_width", 0.0) or 0.0))
            w.swatch(self.text_bg_btn, self._bg, text="" if self._bg.alpha() else "∅")
            border_on = self.text_border_width_spin.value() > 0
            w.swatch(self.text_border_btn, self._border, border_on, text="" if border_on else "∅")
        finally:
            self._updating = False

    def on_item_changed(self, item: Any) -> None:
        if isinstance(item, TextItem):
            self.text_width_spin.blockSignals(True)
            self.text_width_spin.setValue(item.box_width())
            self.text_width_spin.blockSignals(False)


class TextHandles:
    """Gizmo provider: a note's side handles set its box width (text reflows)."""

    node_type = "annotation_text"
    labels = {"text_width": "Resize text box"}

    def build(self, gizmo: Any, view: Any, item: Any, g: dict[str, Any]) -> None:
        vp = g["corners_vp"]
        g["handles_vp"].pop("tm", None)
        g["handles_vp"].pop("bm", None)
        g["handles_vp"]["mr"] = (vp[1] + vp[2]) / 2.0
        g["handles_vp"]["ml"] = (vp[3] + vp[0]) / 2.0
        return None

    def start(self, gizmo: Any, handle: str, g: dict[str, Any], item: Any) -> str | None:
        return "text_width" if handle in ("ml", "mr") else None

    def drag(self, gizmo: Any, op: dict[str, Any], m: QPointF, modifiers: Any, view: Any) -> None:
        """Width is measured in the note's own (unscaled) units, so it works for
        rotated and scaled notes; dragging the left handle keeps the right edge."""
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
        gizmo.ui.status(f"Text box width {width:.0f}px · double-click the handle for auto width")

    def double_click(self, gizmo: Any, view: Any, g: dict[str, Any], handle: str) -> bool:
        if handle not in ("ml", "mr"):
            return False
        item = g["targets"][0]
        canvas = gizmo.ui.canvas
        canvas.begin_interaction()
        item.set_box_width(0.0)
        item._notify_moved()
        canvas.end_interaction("Auto text width")
        view.viewport().update()
        return True


def activate_text_ui(ui: Any) -> None:
    session = ui.session
    canvas = ui.canvas
    service = TextService(ui)
    ui.provide_service("text", service)

    def committed(name: str, text: str, runs: Any) -> None:
        if not session.scene.has(name):
            return
        if not text.strip():
            # An emptied note is removed, like most canvas apps do.
            QTimer.singleShot(0, lambda: session.scene.has(name) and ui.app.run_command(
                "clipboard.delete", [name]))
            return
        ui.app.run_command("text.commit", name, text, runs)

    def factory(_canvas: Any, node: dict[str, Any]) -> TextItem:
        item = TextItem(node["name"])
        item.apply_attrs(node.get("attrs", {}))
        item.on_text_committed = committed
        item.on_format_changed = service.format_changed
        item.on_link_requested = lambda _item: ui.app.run_command("text.link_dialog")
        return item

    ui.node_ui("annotation_text", factory=factory, label="Text note", icon="text", badge=("#9ab87a", "T"),
               double_click=lambda view, item: "default")
    ui.contribute("gizmo.handles", TextHandles())
    ui.context_key("editing.text", lambda: service.editing_item() is not None)
    ui.escape_handler(service.commit_editing, order=0)

    def flush() -> None:
        service.commit_editing()

    ui.flush_handler(flush)

    def text_selected(info: SelectionInfo) -> bool:
        return bool(info.nodes) and all(n["type"] == "annotation_text" for n in info.nodes)

    sections: dict[str, Any] = {}

    def make_text(parent: Any, _inspector: Any) -> TextSection:
        section = TextSection(ui, service, parent)
        sections["text"] = section
        return section

    ui.contribute("inspector.sections", InspectorSection("text", "Text", 32, text_selected, make_text))
    ui.contribute("inspector.sections", InspectorSection(
        "text_box", "Text box", 34, text_selected, lambda parent, _i: TextBoxSection(ui, lambda: sections, parent)))

    # ---- Ingest: plain text becomes a note ---------------------------------------------------

    def ingest_text(_view: Any, pos: QPointF, mime: Any) -> Any:
        text = mime.text().strip() if mime.hasText() else ""
        if not text:
            return None
        session.services.require("notes").create(text, pos.x(), pos.y(), wrap=True)
        return 0, 1

    ui.contribute("ingest.handlers", IngestHandler("text.note", 90, lambda m: m.hasText(),
                                                   lambda m: "Drop to add a text note", ingest_text))

    def export_text(names: list[str], mime: Any) -> None:
        texts = [str(canvas.nodes[n]["attrs"].get("text", "")) for n in names
                 if canvas.nodes.get(n, {}).get("type") == "annotation_text"]
        if texts:
            mime.setText("\n\n".join(texts))

    ui.contribute("clipboard.exporters", export_text)

    # ---- Add text (T) ------------------------------------------------------------------------

    def add_note(text: str = "Text") -> str | None:
        """Create a note at the mouse and start editing it; with one image selected
        the note is anchored (parented) to it."""
        names = session.selection.names
        anchor = names[0] if len(names) == 1 and canvas.nodes.get(names[0], {}).get("type") == "image" else None
        position = ui.app.scene_pos_for_new_content()
        note = ui.app.run_command("text.create", text, [position.x(), position.y()], anchor)
        if note is None:
            return None
        canvas.refresh(force=True)
        item = canvas.item(note)
        if isinstance(item, TextItem):
            view = ui.app.active_view()
            if view is not None:
                view.setFocus()
            item.start_edit()
            ui.status("Type your note · Esc or click outside to finish")
        return note

    ui.command("add", add_note, undoable=False, echo=False)
    ui.action("text.add", "text.add", "Add Text", icon="text", keywords="note label type write annotation",
              category="Create")
    ui.bind("T", "text.add")
    ui.menu("canvas", "text.add", path="Add", group="add.core", order=1, when="selection.count == 0")

    def choose_default_width() -> None:
        current = ui.app.run_command("text.default_width") or 0.0
        width, ok = QInputDialog.getDouble(
            ui.app.main_window(), "Pasted text width", "Wrap pasted text at this width (0 = don't wrap):",
            float(current), 0.0, 20000.0, 0)
        if ok:
            ui.app.run_command("text.set_default_width", width)
            ui.status(f"Pasted text wraps at {width:g}" if width else "Pasted text no longer wraps")

    ui.command("choose_default_width", choose_default_width, undoable=False, echo=False)
    ui.action("text.default_width", "text.choose_default_width", "Pasted Text Width…",
              keywords="paste text wrap width default long box", category="Edit", icon="text")
    # A setting, not an item to add: beside "Customize Tools Palette…" rather than a one-entry Text menu.
    ui.menu("canvas", "text.default_width", path="Tools", group="tools.customize", order=1,
            when="selection.count == 0")
    ui.contribute("palette.buttons", PaletteButton("text.add", "Text", "text", order=20))

    activate_note_extras(ui, service)


def selected_notes(ui: Any) -> list[str]:
    nodes = ui.canvas.nodes
    return [n for n in ui.session.selection.names if nodes.get(n, {}).get("type") == "annotation_text"]


def activate_note_extras(ui: Any, service: TextService) -> None:
    """Links (open, set), checklist boxes and copy / paste text style."""
    app = ui.app
    session = ui.session

    # ---- Links ----------------------------------------------------------------------------

    def resolve_link(href: str) -> QUrl | Path:
        """A web address, or the file a link points to (relative to the scene's folder)."""
        text = href.strip()
        if text.lower().startswith("www."):
            text = "https://" + text
        url = QUrl(text)
        scheme = url.scheme().lower()
        if len(scheme) > 1 and scheme != "file":  # "c" of "C:\\…" is a drive, not a scheme
            return url
        path = Path(url.toLocalFile()) if scheme == "file" else Path(os.path.expanduser(text))
        return path if path.is_absolute() else Path(session.resolve_path(str(path)))

    def open_board(path: Path) -> bool:
        files = session.services.get("files")
        if path.suffix.lower() == ".pxref":
            if files is None:
                raise CommandError("Opening scenes needs the Files plugin")
            return bool(files.open_path(str(path)))
        if session.commands.get("pureref.open") is None:
            raise CommandError("Opening PureRef boards needs the PureRef plugin")
        if files is not None and not files.may_discard():
            return False
        if app.run_command("pureref.open", str(path)) is None:
            return False
        QTimer.singleShot(0, lambda: app.run_command("navigation.frame_all"))
        return True

    def open_link(href: str) -> bool:
        """Open a link: web pages in the browser, scenes and PureRef boards here, other files in their app."""
        target = resolve_link(str(href))
        if isinstance(target, QUrl):
            opened = QDesktopServices.openUrl(target)
            ui.status(f"Opened {target.toString()}" if opened else f"Couldn't open {target.toString()}")
            return opened
        if not target.exists():
            raise CommandError(f"Not found: {target}")
        if target.suffix.lower() in (".pxref", ".pur"):
            return open_board(target)
        opened = QDesktopServices.openUrl(QUrl.fromLocalFile(str(target)))
        ui.status(f"Opened {target}" if opened else f"Couldn't open {target}")
        return opened

    def current_link() -> str:
        editor = service.editing_item()
        if editor is not None:
            return editor.link_at_cursor()
        for name in selected_notes(ui):
            for run in ui.canvas.nodes[name]["attrs"].get("runs") or ():
                if run.get("link"):
                    return str(run["link"])
        return ""

    def apply_link(href: str) -> bool:
        editor = service.editing_item()
        if editor is not None:
            editor.set_link(href)
            ui.status(f"Linked to {href}" if href else "Link removed")
            return True
        names = selected_notes(ui)
        if not names:
            raise CommandError("Select a text note, or select text while typing in one")
        return app.run_command("text.set_link", href, names) is not None

    def link_dialog() -> bool:
        """Link the selected text (while typing, Ctrl+K) or the selected notes to a web address or file."""
        if service.editing_item() is None and not selected_notes(ui):
            raise CommandError("Select a text note, or select text while typing in one")
        href, ok = QInputDialog.getText(app.main_window(), "Link",
                                        "Web address or file path (empty removes the link):", text=current_link())
        return apply_link(href.strip()) if ok else False

    def link_file_dialog() -> bool:
        """Link the selected text or notes to a file: a scene or PureRef board opens here, others in their app."""
        if service.editing_item() is None and not selected_notes(ui):
            raise CommandError("Select a text note, or select text while typing in one")
        path, _ = QFileDialog.getOpenFileName(app.main_window(), "Link to File", str(session.base_dir()),
                                              "Boards (*.pxref *.pur);;All files (*)")
        return apply_link(path) if path else False

    for name, fn in (("open_link", open_link), ("link_dialog", link_dialog), ("link_file_dialog", link_file_dialog)):
        ui.command(name, fn, undoable=False, echo=False)

    # ---- Copy / paste text style --------------------------------------------------------------

    def copy_style() -> dict[str, Any]:
        """Copy the text style: at the cursor while typing, else the selected note's look (Ctrl+Shift+C)."""
        editor = service.editing_item()
        if editor is not None:
            style = {key: fast_copy(editor.format_state(key)) for key in TEXT_STYLE_KEYS}
            family = ui.canvas.nodes.get(editor.node_name, {}).get("attrs", {}).get("font_family")
            if family:
                style["font_family"] = family
        else:
            names = selected_notes(ui)
            if not names:
                raise CommandError("Select a text note to copy its style")
            attrs = ui.canvas.nodes[names[0]]["attrs"]
            style = {key: fast_copy(attrs[key]) for key in COPIED_NOTE_KEYS if key in attrs}
        service.copied_style = style
        ui.status("Text style copied · Ctrl+Shift+V pastes it onto selected text or notes")
        return style

    def paste_style() -> bool:
        """Paste the copied text style onto the selected text (while typing) or the selected notes (Ctrl+Shift+V)."""
        style = service.copied_style
        if not style:
            raise CommandError("Copy a text style first (Ctrl+Shift+C)")
        editor = service.editing_item()
        if editor is not None and editor.has_selection():
            for key in TEXT_STYLE_KEYS:
                if key in style:
                    editor.merge_format(key, style[key])
            ui.status("Text style pasted onto the selection")
            return True
        if editor is not None:
            service.commit_editing()
            names = [editor.node_name] if session.scene.has(editor.node_name) else []
        else:
            names = selected_notes(ui)
        if not names:
            raise CommandError("Select text notes to paste the style onto")
        strip = tuple(key for key in TEXT_STYLE_KEYS if key in style)
        return app.run_command("text.set_attrs", fast_copy(style), names, strip, "Paste text style") is not None

    ui.command("copy_style", copy_style, alias="copy_text_style", undoable=False, echo=False)
    ui.command("paste_style", paste_style, alias="paste_text_style", undoable=False, echo=False)

    # ---- Copy note text ------------------------------------------------------------------------

    def copy_text(names: list[str] | None = None) -> str:
        """Copy the selected note's plain text to the clipboard (Ctrl+Alt+T).
        ``names`` lets the on-note copy badge target the hovered note directly."""
        names = names or selected_notes(ui)
        if not names:
            raise CommandError("Select a text note to copy its text")
        texts = [str(ui.canvas.nodes[n]["attrs"].get("text", "")) for n in names
                 if ui.canvas.nodes.get(n, {}).get("type") == "annotation_text"]
        text = "\n\n".join(texts)
        QApplication.clipboard().setText(text)
        ui.status(f"Copied {len(text)} character(s) to clipboard")
        return text

    ui.command("copy_text", copy_text, alias="copy_note_text", undoable=False, echo=False)

    def save_preset_dialog() -> str | None:
        names = selected_notes(ui)
        if not names:
            raise CommandError("Select a text note")
        name, ok = QInputDialog.getText(ui.app.main_window(), "Save style preset", "Preset name:")
        clean = name.strip() if ok else ""
        if not clean:
            return None
        app.run_command("text.save_preset", clean, names[0])
        service.presets_changed()
        ui.status(f"Saved preset “{clean}”")
        return clean

    ui.command("save_preset_dialog", save_preset_dialog, undoable=False, echo=False)

    def manage_presets() -> None:
        PresetManagerDialog(ui, service, ui.app.main_window()).exec()

    ui.command("manage_presets", manage_presets, undoable=False, echo=False)

    def presets_menu(menu: QMenu) -> None:
        for preset, style in TEXT_PRESETS.items():
            menu.addAction(_preset_swatch_icon(style), preset,
                           lambda _=False, p=preset: app.run_command("text.apply_preset", p))
        custom = app.run_command("text.custom_presets") or {}
        ordered = app.run_command("text.ordered_custom_presets") or []
        extra = [name for name in ordered if name in custom and name not in TEXT_PRESETS]
        if extra:
            menu.addSeparator()
            for preset in extra[:CONTEXT_MENU_CUSTOM_LIMIT]:
                menu.addAction(_preset_swatch_icon(custom[preset]), preset,
                               lambda _=False, p=preset: app.run_command("text.apply_preset", p))
            if len(extra) > CONTEXT_MENU_CUSTOM_LIMIT:
                menu.addAction(
                    f"More Presets… (+{len(extra) - CONTEXT_MENU_CUSTOM_LIMIT})",
                    lambda: app.run_command("text.manage_presets"),
                )
        menu.addSeparator()
        menu.addAction("Save as Preset…", lambda: app.run_command("text.save_preset_dialog"))
        menu.addAction("Manage Presets…", lambda: app.run_command("text.manage_presets"))

    a = ui.action
    a("text.save_preset", "text.save_preset_dialog", "Save Style Preset…",
      keywords="preset style note template sticky save new custom", category="Text", icon="plus")
    a("text.manage_presets", "text.manage_presets", "Manage Style Presets…",
      keywords="preset style note template manage pin rename delete custom", category="Text", icon="style")
    a("text.link", "text.link_dialog", "Link…", keywords="hyperlink url web address file open note", category="Text",
      icon="link")
    a("text.link_file", "text.link_file_dialog", "Link to File…", keywords="hyperlink file board scene pur note",
      category="Text", icon="link_file")
    a("text.checklist", "text.toggle_checklist", "Checklist", keywords="todo check box tick list note",
      category="Text", icon="checklist")
    a("text.copy_text", "text.copy_text", "Copy Text", keywords="clipboard copy text note snippet url",
      category="Text", icon="copy")
    a("text.copy_style", "text.copy_style", "Copy Text Style", keywords="format formatting font", category="Text",
      icon="style")
    a("text.paste_style", "text.paste_style", "Paste Text Style", keywords="format formatting font", category="Text",
      icon="paste")
    ui.bind("Ctrl+Shift+C", "text.copy_style")
    ui.bind("Ctrl+Shift+V", "text.paste_style")
    ui.bind("Ctrl+Alt+T", "text.copy_text")
    ui.bind("Ctrl+C", "text.copy_text", when="text.selected")
    ui.context_key("text.selected", lambda: bool(selected_notes(ui)))
    ui.menu("canvas", builder=presets_menu, text="Style Preset", icon="style",
            path="Text", group="text.presets", order=-1, when="text.selected")
    for order, key in enumerate(("text.link", "text.link_file", "text.checklist", "text.copy_text",
                                 "text.copy_style", "text.paste_style")):
        ui.menu("canvas", key, path="Text", group="text.extras", order=order, when="text.selected")
    ui.place_submenu("canvas", "Text", "item", 1, icon="text", when="text.selected")

    # ---- Clicking boxes and links on the canvas --------------------------------------------------

    class NoteClicks(InputHandler):
        """With the Select tool: a click on a checklist box ticks it, Ctrl+click opens a link."""

        def __init__(self) -> None:
            self.pressed = False
            self.hint = ""

        def note_at(self, e: PointerEvent) -> TextItem | None:
            if app.tools.active_id != "select":
                return None
            item = e.item
            return item if isinstance(item, TextItem) and not item.editing else None

        def hover(self, e: PointerEvent) -> None:
            item = self.note_at(e)
            hint = ""
            if item is not None:
                local = item.mapFromScene(e.scene_pos)
                if item.checkbox_at(local) is not None and not item.locked:
                    e.set_cursor(Qt.PointingHandCursor)
                else:
                    href = item.link_at(local)
                    if href:
                        hint = f"Ctrl+click to open {href}"
                        if e.ctrl:
                            e.set_cursor(Qt.PointingHandCursor)
            if hint != self.hint:
                self.hint = hint
                if hint:
                    ui.status(hint)

        def pointer(self, e: PointerEvent) -> str | None:
            if self.pressed:  # swallow the rest of a click we took
                if e.kind == "release":
                    self.pressed = False
                return HANDLED
            # A quick second click on a box arrives as "double": tick again, don't start typing.
            if e.kind not in ("press", "double") or e.button != Qt.LeftButton:
                return None
            item = self.note_at(e)
            if item is None:
                return None
            local = item.mapFromScene(e.scene_pos)
            line = item.checkbox_at(local)
            if line is not None and not item.locked and not (e.ctrl or e.shift):
                app.run_command("text.toggle_check", item.node_name, line)
                self.pressed = True
                return HANDLED
            href = item.link_at(local) if e.ctrl and e.kind == "press" else ""
            if href:
                # After this click: opening a board replaces the scene.
                QTimer.singleShot(0, lambda: app.run_command("text.open_link", href))
                self.pressed = True
                return HANDLED
            return None

    ui.input_handler(NoteClicks(), 520)

    # ---- Copy badge: one click on the note copies its text --------------------------------------

    class CopyBadge(InputHandler):
        """A copy badge in the corner of the text note under the pointer (Select tool).
        Clicking it copies the note's plain text to the clipboard."""

        SIZE = 22.0

        def __init__(self) -> None:
            self.hovered: tuple[Any, str] | None = None  # (view, node name)
            self.over = False  # the pointer is on the badge itself

        def shown_in(self, view: Any) -> bool:
            return app.tools.active_id == "select" and view.display.show_overlays

        def badge_rect(self, view: Any, name: str) -> QRectF | None:
            item = ui.canvas.item(name)
            if item is None or not item.isVisible() or item.editing:
                return None
            try:
                rect = view.mapFromScene(item.sceneBoundingRect()).boundingRect().toRectF()
            except RuntimeError:  # the item was replaced by a refresh
                return None
            visible = rect.intersected(QRectF(view.viewport().rect()))
            if visible.isEmpty():
                return None
            size = self.SIZE
            if visible.width() >= 3 * size and visible.height() >= 3 * size:
                # When the note is locked the lock badge occupies the top-right
                # corner, so sit the copy badge just to its left.
                offset = 2 * size + 12.0 if item.locked else size + 6.0
                return QRectF(visible.right() - offset, visible.top() + 6.0, size, size)
            return None  # too small on screen: no badge

        def _badge_at(self, view: Any, pos: QPointF) -> QRectF | None:
            if self.hovered is None or self.hovered[0] is not view:
                return None
            rect = self.badge_rect(view, self.hovered[1])
            return rect if rect is not None and rect.contains(pos) else None

        def _set_hovered(self, hovered: tuple[Any, str] | None, over: bool) -> None:
            if hovered == self.hovered and over == self.over:
                return
            for entry in (self.hovered, hovered):
                if entry is not None and isValid(entry[0]):
                    entry[0].viewport().update()
            self.hovered, self.over = hovered, over

        def hover(self, e: PointerEvent) -> None:
            if self._badge_at(e.view, e.pos) is not None:
                self._set_hovered(self.hovered, True)
                e.set_cursor(Qt.PointingHandCursor)
                ui.status("Click to copy the note's text")
                return
            item = e.item if self.shown_in(e.view) else None
            self._set_hovered((e.view, item.node_name) if isinstance(item, TextItem) and not item.editing
                              else None, False)

        def pointer(self, e: PointerEvent) -> str | None:
            if e.kind != "press" or e.button != Qt.LeftButton or self._badge_at(e.view, e.pos) is None:
                return None
            name = self.hovered[1]
            self._set_hovered(None, False)
            app.run_command("text.copy_text", [name])
            return HANDLED

        def leave(self, view: Any) -> None:
            if self.hovered is not None and self.hovered[0] is view:
                self._set_hovered(None, False)

        def paint(self, view: Any, painter: QPainter) -> None:
            if self.hovered is None or self.hovered[0] is not view or not self.shown_in(view):
                return
            rect = self.badge_rect(view, self.hovered[1])
            if rect is None:
                return
            painter.save()
            painter.setRenderHint(QPainter.Antialiasing, True)
            painter.setPen(QColor(0, 0, 0, 120))
            painter.setBrush(theme.ACCENT if self.over else QColor(20, 22, 27, 215))
            painter.drawRoundedRect(rect, 5.0, 5.0)
            icon("copy").paint(painter, rect.adjusted(4.0, 4.0, -4.0, -4.0).toRect())
            painter.restore()

    badge = CopyBadge()
    ui.input_handler(badge, 810)  # above the lock badge (800) and NoteClicks (520)
    ui.overlay(badge.paint, order=96)
