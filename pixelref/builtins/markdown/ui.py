"""Qt side of the Markdown plugin: canvas item, handles, fold pills, editors, inspector & file sync."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PySide6.QtCore import QPointF, QRectF, QTimer, Qt
from PySide6.QtGui import QColor, QDesktopServices, QFont, QPainter, QTransform
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QFileDialog,
    QFontComboBox,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
)
from shiboken6 import isValid

from pixelref.plugin_api import CommandError
from pixelref.plugin_api.contracts import FileImporter, IngestHandler, InspectorSection, PaletteButton, SelectionInfo
from pixelref.plugin_api.ui import HANDLED, FoldButtons, InputHandler, PanelType, PointerEvent, icon, theme
from pixelref.plugin_api.ui import widgets as w

from . import DEFAULT_CONTENT, DEFAULT_WIDTH, MIN_WIDTH, THEMES, TYPE
from .editor import InlineMarkdownOverlay, MarkdownEditorPanel
from .items import MarkdownItem
from .parser import derive_title, normalize_newlines, parse_markdown

MD_EXTS = {".md", ".markdown"}
THEME_CHOICES = tuple((t, t.capitalize()) for t in THEMES)


class MarkdownUiService:
    """Coordinates inline canvas overlays and docked Markdown Editor panels."""

    def __init__(self, ui: Any) -> None:
        self.ui = ui
        self.overlay: InlineMarkdownOverlay | None = None
        self.panels: list[MarkdownEditorPanel] = []

    def editing_node(self) -> str | None:
        if self.overlay is None:
            return None
        try:
            if not isValid(self.overlay) or not self.overlay.isVisible():
                self.overlay = None
                return None
            return self.overlay.node_name
        except RuntimeError:
            self.overlay = None
            return None

    def start_edit(self, name: str, view: Any = None) -> bool:
        scene = self.ui.session.scene
        if not scene.has(name):
            return False
        node = scene.get_node(name)
        if node.node_type != TYPE or self.ui.session.compute(name, "world_locked"):
            return False
        self.commit_editing()
        view = view or self.ui.app.active_view()
        if view is None:
            return False
        if bool(node.attrs.get("collapsed", False)):
            self.ui.app.run_command("markdown.collapse", [name], False)
            self.ui.canvas.refresh(force=True)
        if self.ui.canvas.item(name) is None:
            self.ui.canvas.refresh(force=True)
        text = str(scene.get_node(name).attrs.get("markdown", ""))
        self.overlay = InlineMarkdownOverlay(
            view=view,
            canvas=self.ui.canvas,
            node_name=name,
            initial_text=text,
            on_commit=self._on_overlay_commit,
            on_cancel=self._on_overlay_cancel,
            on_open_panel=self._on_overlay_open_panel,
            on_split_next=self._on_overlay_split_next,
        )
        self.ui.status("Editing Markdown · Ctrl+Enter or click outside to finish · Ctrl+Shift+Enter next block")
        return True

    def _on_overlay_commit(self, name: str, text: str, changed: bool) -> None:
        self.overlay = None
        if changed and self.ui.session.scene.has(name):
            self.ui.app.run_command("markdown.set_markdown", name, text)

    def _on_overlay_cancel(self, _name: str) -> None:
        self.overlay = None
        self.ui.status("Cancelled Markdown edit")

    def _on_overlay_open_panel(self, name: str, text: str) -> None:
        self.overlay = None
        if self.ui.session.scene.has(name):
            if normalize_newlines(text) != normalize_newlines(str(self.ui.session.scene.get_node(name).attrs.get("markdown", ""))):
                self.ui.app.run_command("markdown.set_markdown", name, text)
            self.ui.session.selection.set([name])
            self.ui.app.run_command("panels.popup", "markdown_editor")

    def _on_overlay_split_next(self, name: str, text: str) -> None:
        self.overlay = None
        scene = self.ui.session.scene
        if not scene.has(name):
            return
        if normalize_newlines(text) != normalize_newlines(str(scene.get_node(name).attrs.get("markdown", ""))):
            self.ui.app.run_command("markdown.set_markdown", name, text)
        if self.ui.session.commands.exists("stacks.insert_markdown_after"):
            created = self.ui.app.run_command("stacks.insert_markdown_after", name)
            if created:
                self.ui.canvas.refresh(force=True)
                QTimer.singleShot(0, lambda n=created: self.start_edit(n))
                return
        # Outside a stack: spawn a new Markdown card right below this one.
        bounds = self.ui.session.world_bounds(name)
        x = bounds[0] if bounds else 0.0
        y = (bounds[1] + bounds[3] + 16.0) if bounds else 0.0
        width = float(scene.get_node(name).attrs.get("width", DEFAULT_WIDTH) or DEFAULT_WIDTH)
        theme_name = str(scene.get_node(name).attrs.get("theme", "dark"))
        created = self.ui.app.run_command("markdown.create", "", [x, y], None, "", width=width, theme=theme_name)
        if created:
            self.ui.canvas.refresh(force=True)
            QTimer.singleShot(0, lambda n=created: self.start_edit(n))

    def commit_editing(self) -> bool:
        did = False
        if self.overlay is not None:
            overlay = self.overlay
            self.overlay = None
            try:
                if isValid(overlay):
                    overlay.commit()
                    did = True
            except RuntimeError:
                pass
        for panel in list(self.panels):
            try:
                if isValid(panel):
                    panel.commit_pending()
            except RuntimeError:
                self.panels.remove(panel)
        return did

    def refresh_panels(self) -> None:
        for panel in list(self.panels):
            try:
                if isValid(panel):
                    panel.refresh()
            except RuntimeError:
                self.panels.remove(panel)


class MarkdownHandles:
    """Gizmo provider: left and right handles resize the Markdown card width."""

    node_type = TYPE
    labels = {"markdown_width": "Resize markdown width"}

    def build(self, gizmo: Any, view: Any, item: Any, g: dict[str, Any]) -> None:
        vp = g["corners_vp"]
        g["handles_vp"].pop("tm", None)
        g["handles_vp"].pop("bm", None)
        if getattr(item, "collapsed", False):
            g["handles_vp"].pop("mr", None)
            g["handles_vp"].pop("ml", None)
            return None
        g["handles_vp"]["mr"] = (vp[1] + vp[2]) / 2.0
        g["handles_vp"]["ml"] = (vp[3] + vp[0]) / 2.0
        return None

    def start(self, gizmo: Any, handle: str, g: dict[str, Any], item: Any) -> str | None:
        if getattr(item, "collapsed", False):
            return None
        return "markdown_width" if handle in ("ml", "mr") else None

    def drag(self, gizmo: Any, op: dict[str, Any], m: QPointF, modifiers: Any, view: Any) -> None:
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
        gizmo.ui.status(f"Markdown width {width:.0f}px")


class MarkdownFoldButtons(FoldButtons):
    """Hover/selected fold button on Markdown cards to collapse into a pill."""

    status_collapse = "Click to collapse Markdown note into a pill"
    status_expand = "Click to expand Markdown note"

    def can_fold(self, name: str) -> bool:
        node = self.ui.session.scene.nodes.get(name)
        return node is not None and node.node_type == TYPE

    def is_collapsed(self, name: str) -> bool:
        node = self.ui.session.scene.nodes.get(name)
        return node is not None and bool(node.attrs.get("collapsed", False))

    def collapsed(self) -> list[str]:
        return [
            item.node_name
            for item in self.ui.canvas.items_of(MarkdownItem)
            if item.collapsed and item.isVisible()
        ]

    def count(self, name: str) -> int:
        node = self.ui.session.scene.nodes.get(name)
        if node is None:
            return 0
        parsed = parse_markdown(str(node.attrs.get("markdown", "")))
        return parsed.task_count or max(1, len(parsed.blocks))

    def toggle(self, name: str) -> None:
        self.ui.app.run_command("markdown.collapse", [name], not self.is_collapsed(name))


class MarkdownSection(w.InspectorSection):
    """Attribute Editor section for ``annotation_markdown``."""

    def __init__(self, ui: Any, ui_service: MarkdownUiService, parent: Any) -> None:
        super().__init__("markdown", "Markdown", parent)
        self.ui = ui
        self.ui_service = ui_service
        self._updating = False
        self._names: list[str] = []
        body = self.body

        self.edit_btn = w.make_tool_button("Edit…", "Edit Markdown in place (double-click)", width=64, parent=body)
        self.panel_btn = w.make_tool_button("Editor Panel", "Open docked / pop-up Markdown Editor (Alt+E)",
                                            width=92, parent=body)
        self.title_edit = QLineEdit(body)
        self.title_edit.setPlaceholderText("Auto from # heading")
        self.theme_combo = w.make_combo(THEME_CHOICES, body)
        self.font_combo = QFontComboBox(body)
        self.font_combo.setSizeAdjustPolicy(QFontComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.font_combo.setMinimumContentsLength(8)
        self.font_size_spin = w.make_spin(body, minimum=6.0, maximum=120.0, step=1.0, default=14.0,
                                          soft_range=(8.0, 48.0))
        self.font_size_spin.setDecimals(1)
        self.line_height_spin = w.make_spin(body, minimum=1.0, maximum=3.0, step=0.05, default=1.5,
                                            soft_range=(1.1, 2.2))
        self.line_height_spin.setDecimals(2)
        self.width_spin = w.make_spin(body, minimum=MIN_WIDTH, maximum=20000.0, step=10.0, default=DEFAULT_WIDTH,
                                      soft_range=(160.0, 1200.0))
        self.max_height_spin = w.make_spin(body, minimum=0.0, maximum=20000.0, step=20.0, default=0.0,
                                           soft_range=(0.0, 1200.0))
        self.max_height_spin.setSpecialValueText("Auto")
        self.padding_spin = w.make_spin(body, minimum=0.0, maximum=200.0, step=1.0, default=16.0,
                                        soft_range=(0.0, 48.0))
        self.radius_spin = w.make_spin(body, minimum=0.0, maximum=100.0, step=1.0, default=8.0,
                                       soft_range=(0.0, 32.0))
        self._accent = QColor(90, 155, 240)
        self.accent_btn = w.make_tool_button("", "Accent colour (pill & checkboxes)", width=32, parent=body)
        self.show_fm_check = QCheckBox("Show YAML frontmatter", body)
        self.collapsed_check = QCheckBox("Collapsed pill", body)
        self.fm_sync_btn = QPushButton("Sync Frontmatter → Tags / Meta", body)
        self.fm_sync_btn.setFocusPolicy(Qt.NoFocus)

        # Manual Source .md sync controls
        self.source_label = QLabel("No linked .md file", body)
        self.source_label.setObjectName("pathLabel")
        self.source_label.setWordWrap(True)
        self.sync_badge = QLabel("", body)
        self.link_btn = w.make_tool_button("Link…", "Link to an external .md file", width=52, parent=body)
        self.pull_btn = w.make_tool_button("Pull ↓", "Pull text from linked .md file", width=52, parent=body)
        self.push_btn = w.make_tool_button("Push ↑", "Write note back to .md file", width=52, parent=body)
        self.detach_btn = w.make_tool_button("Detach", "Stop tracking source .md file", width=54, parent=body)

        form = self.form
        form.addRow(w.hrow(body, self.edit_btn, self.panel_btn))
        form.addRow("Title", self.title_edit)
        form.addRow("Theme", self.theme_combo)
        form.addRow("Font", self.font_combo)
        form.addRow(w.ScrubLabel("Size", self.font_size_spin, 0.5, body), self.font_size_spin)
        form.addRow(w.ScrubLabel("Line height", self.line_height_spin, 0.02, body), self.line_height_spin)
        form.addRow(w.ScrubLabel("Width", self.width_spin, 1.0, body), self.width_spin)
        form.addRow(w.ScrubLabel("Max height", self.max_height_spin, 2.0, body), self.max_height_spin)
        form.addRow(w.ScrubLabel("Padding", self.padding_spin, 0.5, body), self.padding_spin)
        form.addRow(w.ScrubLabel("Radius", self.radius_spin, 0.5, body), self.radius_spin)
        form.addRow("Accent", self.accent_btn)
        form.addRow(self.show_fm_check)
        form.addRow(self.collapsed_check)
        form.addRow(self.fm_sync_btn)
        form.addRow(w.section_header(body, "Source .md Sync", self.sync_badge))
        form.addRow(self.source_label)
        form.addRow(w.hrow(body, self.link_btn, self.pull_btn, self.push_btn, self.detach_btn))

        self.edit_btn.clicked.connect(lambda: ui.app.run_command("markdown.edit_inline"))
        self.panel_btn.clicked.connect(lambda: ui.app.run_command("panels.popup", "markdown_editor"))
        self.title_edit.editingFinished.connect(lambda: self._set({"title": self.title_edit.text().strip()}, "Title"))
        self.theme_combo.currentIndexChanged.connect(
            lambda _i: self._set({"theme": self.theme_combo.currentData()}, "Markdown theme"))
        self.font_combo.currentFontChanged.connect(
            lambda font: self._set({"font_family": font.family()}, "Markdown font"))
        for spin, attr, lbl in (
            (self.font_size_spin, "font_size", "Font size"),
            (self.line_height_spin, "line_height", "Line height"),
            (self.width_spin, "width", "Markdown width"),
            (self.max_height_spin, "max_height", "Max height"),
            (self.padding_spin, "padding", "Padding"),
            (self.radius_spin, "corner_radius", "Corner radius"),
        ):
            spin.editingFinished.connect(lambda s=spin, a=attr, lb=lbl: self._set({a: round(s.value(), 2)}, lb))
            w.bind_edits(ui.app, spin, lambda _v, s=spin, a=attr, lb=lbl: self._set({a: round(s.value(), 2)}, lb),
                         lbl, commit=False)
        self.accent_btn.clicked.connect(self._pick_accent)
        self.show_fm_check.toggled.connect(lambda on: self._set({"show_frontmatter": on}, "Frontmatter"))
        self.collapsed_check.toggled.connect(lambda on: self._set({"collapsed": on}, "Collapse markdown"))
        self.fm_sync_btn.clicked.connect(lambda: ui.app.run_command("markdown.sync_frontmatter", self._names))
        self.link_btn.clicked.connect(lambda: ui.app.run_command("markdown.link_source_dialog"))
        self.pull_btn.clicked.connect(lambda: ui.app.run_command("markdown.pull_ui", self._names))
        self.push_btn.clicked.connect(lambda: ui.app.run_command("markdown.push_ui", self._names[0] if self._names else None))
        self.detach_btn.clicked.connect(lambda: ui.app.run_command("markdown.clear_source", self._names))

    def _set(self, updates: dict[str, Any], label: str) -> None:
        if self._updating or not self._names:
            return
        self.ui.app.run_command("markdown.set_attrs", updates, self._names, label)

    def _pick_accent(self) -> None:
        def live(color: QColor) -> None:
            self._accent = color
            w.swatch(self.accent_btn, self._accent)
            self._set({"accent_color": w.rgb(color)}, "Markdown accent")

        w.pick_color_live(self.ui.app, self.window(), self._accent, "Accent colour", live, "Markdown accent")

    def refresh(self, info: SelectionInfo) -> None:
        self._names = [n["name"] for n in info.nodes if n["type"] == TYPE]
        attrs = info.nodes[0]["attrs"] if info.nodes else {}
        multi = len(self._names) > 1
        self._updating = True
        try:
            self.edit_btn.setEnabled(not multi)
            self.panel_btn.setEnabled(not multi)
            self.title_edit.setEnabled(not multi)
            self.title_edit.setText("" if multi else str(attrs.get("title", "") or ""))
            w.set_combo(self.theme_combo, attrs.get("theme", "dark"))
            family = str(attrs.get("font_family", "") or "")
            self.font_combo.setCurrentFont(QFont(family) if family else QFont())
            self.font_size_spin.setValue(float(attrs.get("font_size", 14.0)))
            self.line_height_spin.setValue(float(attrs.get("line_height", 1.5)))
            self.width_spin.setValue(float(attrs.get("width", DEFAULT_WIDTH)))
            self.max_height_spin.setValue(float(attrs.get("max_height", 0.0)))
            self.padding_spin.setValue(float(attrs.get("padding", 16.0)))
            self.radius_spin.setValue(float(attrs.get("corner_radius", 8.0)))
            self._accent = w.color_from(attrs.get("accent_color", [90, 155, 240]))
            w.swatch(self.accent_btn, self._accent)
            self.show_fm_check.setChecked(bool(attrs.get("show_frontmatter", False)))
            self.collapsed_check.setChecked(bool(attrs.get("collapsed", False)))

            if not multi and self._names and self.ui.session.scene.has(self._names[0]):
                st = self.ui.session.services.require("markdown").sync_status(self._names[0])
                status = st["status"]
                has_src = status != "none"
                self.source_label.setText(st["resolved"] or st["path"] if has_src else "No linked .md file")
                badge_map = {
                    "none": ("", ""),
                    "synced": ("Synced", "#5fb878"),
                    "local_changed": ("Local edited", "#ee9a4d"),
                    "disk_changed": ("Disk updated", "#5b9bf0"),
                    "both_changed": ("Diverged", "#e0605e"),
                    "missing": ("Missing", "#d27b7b"),
                }
                b_txt, b_col = badge_map.get(status, (status, "#8a93a3"))
                self.sync_badge.setText(b_txt)
                self.sync_badge.setStyleSheet(f"color: {b_col}; font-weight: 600;" if b_col else "")
                self.pull_btn.setEnabled(has_src and status != "missing")
                self.push_btn.setEnabled(True)
                self.detach_btn.setEnabled(has_src)
                self.link_btn.setEnabled(True)
            else:
                self.source_label.setText("Multiple notes selected" if multi else "")
                self.sync_badge.setText("")
                self.link_btn.setEnabled(False)
                self.pull_btn.setEnabled(False)
                self.push_btn.setEnabled(False)
                self.detach_btn.setEnabled(False)
        finally:
            self._updating = False

    def on_item_changed(self, item: Any) -> None:
        if isinstance(item, MarkdownItem):
            self.width_spin.blockSignals(True)
            self.width_spin.setValue(item.box_width())
            self.width_spin.blockSignals(False)


def activate_markdown_ui(ui: Any) -> None:
    app = ui.app
    session = ui.session
    canvas = ui.canvas
    ui_service = MarkdownUiService(ui)
    ui.provide_service("markdown.ui", ui_service)

    def selected_notes() -> list[str]:
        return [n for n in session.selection.names if canvas.nodes.get(n, {}).get("type") == TYPE]

    def factory(_canvas: Any, node: dict[str, Any]) -> MarkdownItem:
        item = MarkdownItem(node["name"])
        item.apply_attrs(node.get("attrs", {}))
        return item

    def describe(_name: str, node: dict[str, Any]) -> list[str]:
        attrs = node.get("attrs", {})
        parsed = parse_markdown(str(attrs.get("markdown", "")))
        parts = [derive_title(str(attrs.get("markdown", "")), str(attrs.get("title", "")))]
        if parsed.task_count:
            parts.append(f"{parsed.tasks_done}/{parsed.task_count} tasks")
        if attrs.get("source_path"):
            parts.append(Path(str(attrs["source_path"])).name)
        return parts

    def double_click(view: Any, item: Any) -> bool:
        if not isinstance(item, MarkdownItem) or item.locked:
            return False
        return ui_service.start_edit(item.node_name, view)

    ui.node_ui(TYPE, factory=factory, label="Markdown note", icon="markdown", badge=("#6eb5ff", "M"),
               describe=describe, double_click=double_click)
    ui.contribute("gizmo.handles", MarkdownHandles())
    MarkdownFoldButtons(ui).install(ui, 787, 43.5)

    ui.context_key("editing.markdown", lambda: ui_service.editing_node() is not None)
    ui.context_key("markdown.selected", lambda: bool(selected_notes()))
    ui.escape_handler(ui_service.commit_editing, order=0)
    ui.flush_handler(ui_service.commit_editing)

    # ---- Docked / pop-up editor panel -----------------------------------------------------

    def make_panel(_parent: Any = None) -> MarkdownEditorPanel:
        panel = MarkdownEditorPanel(ui, ui_service)
        ui_service.panels.append(panel)
        return panel

    def dispose_panel(panel: Any) -> None:
        if panel in ui_service.panels:
            ui_service.panels.remove(panel)

    ui.panel(PanelType(
        id="markdown_editor",
        title="Markdown Editor",
        icon="markdown",
        color="#6eb5ff",
        factory=make_panel,
        dispose=dispose_panel,
        order=36,
        default_mode="hidden",
        listed=False,
        popup_keys=("Alt+E",),
        popup_size=(560, 560),
        float_size=(540, 520),
        stretch=3,
        keywords="markdown note editor writing document preview outline",
    ))

    ui.on_ui("canvas.refreshed", lambda _e=None: ui_service.refresh_panels())
    ui.on_ui("ui.selection_changed", lambda _e=None: ui_service.refresh_panels())

    ui.contribute("inspector.sections", InspectorSection(
        "markdown", "Markdown", 31.5,
        lambda info: bool(info.nodes) and all(n["type"] == TYPE for n in info.nodes),
        lambda parent, _i: MarkdownSection(ui, ui_service, parent),
    ))

    # ---- Clicks: checkboxes and hyperlinks ------------------------------------------------

    class MarkdownClicks(InputHandler):
        def __init__(self) -> None:
            self.pressed = False
            self.hint = ""

        def note_at(self, e: PointerEvent) -> MarkdownItem | None:
            if app.tools.active_id != "select":
                return None
            item = e.item
            if not isinstance(item, MarkdownItem):
                return None
            if ui_service.editing_node() == item.node_name:
                return None
            return item

        def hover(self, e: PointerEvent) -> None:
            item = self.note_at(e)
            hint = ""
            if item is not None:
                local = item.mapFromScene(e.scene_pos)
                if item.checkbox_at(local) is not None and not item.locked:
                    e.set_cursor(Qt.PointingHandCursor)
                    hint = "Click to toggle task checkbox"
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
            if self.pressed:
                if e.kind == "release":
                    self.pressed = False
                return HANDLED
            if e.kind not in ("press", "double") or e.button != Qt.LeftButton:
                return None
            item = self.note_at(e)
            if item is None:
                return None
            local = item.mapFromScene(e.scene_pos)
            line = item.checkbox_at(local)
            if line is not None and not item.locked and not (e.ctrl or e.shift):
                app.run_command("markdown.toggle_task", item.node_name, line)
                self.pressed = True
                return HANDLED
            href = item.link_at(local) if e.ctrl and e.kind == "press" else ""
            if href:
                QTimer.singleShot(0, lambda h=href: _open_markdown_link(h))
                self.pressed = True
                return HANDLED
            return None

    def _open_markdown_link(href: str) -> None:
        if href.startswith("wikilink:"):
            target = href[len("wikilink:"):].strip()
            if session.scene.has(target) and session.commands.exists("links.go_to"):
                app.run_command("links.go_to", target)
                return
            ui.status(f"Wikilink [[{target}]] (not on this board)")
            return
        if session.commands.exists("text.open_link"):
            app.run_command("text.open_link", href)
            return
        QDesktopServices.openUrl(href)

    ui.input_handler(MarkdownClicks(), 518)

    # ---- Copy badge on hover --------------------------------------------------------------

    class CopyBadge(InputHandler):
        SIZE = 22.0

        def __init__(self) -> None:
            self.hovered: tuple[Any, str] | None = None
            self.over = False

        def shown_in(self, view: Any) -> bool:
            return app.tools.active_id == "select" and view.display.show_overlays

        def badge_rect(self, view: Any, name: str) -> QRectF | None:
            item = canvas.item(name)
            if item is None or not item.isVisible() or ui_service.editing_node() == name:
                return None
            try:
                rect = view.mapFromScene(item.sceneBoundingRect()).boundingRect().toRectF()
            except RuntimeError:
                return None
            visible = rect.intersected(QRectF(view.viewport().rect()))
            if visible.isEmpty() or visible.width() < 3 * self.SIZE or visible.height() < 2.2 * self.SIZE:
                return None
            offset = 2 * self.SIZE + 12.0 if item.locked else self.SIZE + 6.0
            return QRectF(visible.right() - offset, visible.top() + 6.0, self.SIZE, self.SIZE)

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
                ui.status("Click to copy Markdown source")
                return
            item = e.item if self.shown_in(e.view) else None
            self._set_hovered((e.view, item.node_name) if isinstance(item, MarkdownItem) else None, False)

        def pointer(self, e: PointerEvent) -> str | None:
            if e.kind != "press" or e.button != Qt.LeftButton or self._badge_at(e.view, e.pos) is None:
                return None
            name = self.hovered[1]
            self._set_hovered(None, False)
            app.run_command("markdown.copy", [name])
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
    ui.input_handler(badge, 812)
    ui.overlay(badge.paint, order=96)

    # ---- Ingest & clipboard ---------------------------------------------------------------

    def md_files(mime: Any) -> list[Path]:
        out: list[Path] = []
        if not mime.hasUrls():
            return out
        for url in mime.urls():
            if not url.isLocalFile():
                continue
            path = Path(url.toLocalFile())
            if path.is_file() and path.suffix.lower() in MD_EXTS:
                out.append(path)
        return out

    def describe_drop(mime: Any) -> str | None:
        paths = md_files(mime)
        if not paths:
            return None
        return f"Drop to import {len(paths)} Markdown file{'s' if len(paths) != 1 else ''}"

    def ingest_drop(_view: Any, pos: QPointF, mime: Any) -> Any:
        paths = md_files(mime)
        if not paths:
            return None
        created = []
        for idx, path in enumerate(paths):
            name = app.run_command("markdown.import_file", str(path), [pos.x() + idx * 30.0, pos.y() + idx * 30.0])
            if name:
                created.append(name)
        return 0, len(created)

    ui.contribute("ingest.handlers", IngestHandler("markdown.files", 17, lambda m: bool(md_files(m)),
                                                   describe_drop, ingest_drop))
    ui.contribute("file.importers", FileImporter("markdown", lambda: MD_EXTS))

    def export_markdown_clip(names: list[str], mime: Any) -> None:
        texts = [str(canvas.nodes[n]["attrs"].get("markdown", "")) for n in names
                 if canvas.nodes.get(n, {}).get("type") == TYPE]
        if texts and not mime.hasText():
            mime.setText("\n\n---\n\n".join(texts))

    ui.contribute("clipboard.exporters", export_markdown_clip)

    # ---- Commands, actions, shortcuts & menus ---------------------------------------------

    def add_markdown(markdown: str = DEFAULT_CONTENT) -> str | None:
        """Create a Markdown note at the cursor and open inline edit."""
        pos = app.scene_pos_for_new_content()
        name = app.run_command("markdown.create", markdown, [pos.x(), pos.y()])
        if name is None:
            return None
        canvas.refresh(force=True)
        ui_service.start_edit(name, app.active_view())
        return name

    def edit_inline(name: str | None = None) -> bool:
        target = name or (selected_notes()[0] if selected_notes() else None)
        if not target:
            raise CommandError("Select a Markdown note to edit")
        return ui_service.start_edit(target)

    def copy_markdown(names: list[str] | None = None) -> str:
        text = session.run("markdown.get_markdown", names or selected_notes())
        QApplication.clipboard().setText(text)
        ui.status(f"Copied {len(text)} character(s) of Markdown")
        ui.status("Markdown copied")
        return text

    def import_dialog() -> str | None:
        path, _ = QFileDialog.getOpenFileName(
            app.main_window(),
            "Import Markdown File",
            str(session.base_dir()),
            "Markdown (*.md *.markdown);;All files (*)",
        )
        if not path:
            return None
        pos = app.scene_pos_for_new_content()
        name = app.run_command("markdown.import_file", path, [pos.x(), pos.y()])
        if name:
            canvas.refresh(force=True)
            ui.status(f"Imported {Path(path).name}")
        return name

    def link_source_dialog(name: str | None = None) -> str | None:
        target = name or (selected_notes()[0] if selected_notes() else None)
        if not target:
            raise CommandError("Select a Markdown note")
        path, _ = QFileDialog.getOpenFileName(
            app.main_window(),
            "Link Source Markdown File",
            str(session.base_dir()),
            "Markdown (*.md *.markdown);;All files (*)",
        )
        if not path:
            return None
        stored = app.run_command("markdown.set_source", target, path)
        ui_service.refresh_panels()
        ui.status(f"Linked {Path(path).name}")
        return stored

    def pull_ui(nodes: Any = None) -> list[str]:
        names = selected_notes() if nodes is None else ([nodes] if isinstance(nodes, str) else list(nodes))
        if not names:
            raise CommandError("Select a Markdown note")
        md_svc = session.services.require("markdown")
        dirty = [n for n in names if md_svc.sync_status(n)["status"] in ("local_changed", "both_changed")]
        if dirty:
            ans = QMessageBox.question(
                app.main_window(),
                "Pull from Markdown file",
                "Local edits in this note differ from the last synced version and will be overwritten.\n\n"
                "Pull contents from the file on disk?",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            if ans != QMessageBox.Yes:
                return []
        pulled = app.run_command("markdown.pull_from_file", names) or []
        ui_service.refresh_panels()
        ui.status("Pulled from .md file" if pulled else "Already up to date with .md file")
        return pulled

    def push_ui(name: str | None = None) -> str | None:
        target = name or (selected_notes()[0] if selected_notes() else None)
        if not target:
            raise CommandError("Select a Markdown note")
        md_svc = session.services.require("markdown")
        st = md_svc.sync_status(target)
        dest_path = None
        if st["status"] == "none":
            suggested = derive_title(str(session.scene.get_node(target).attrs.get("markdown", "")),
                                     str(session.scene.get_node(target).attrs.get("title", "")), "note")
            safe = "".join(c if c.isalnum() or c in " -_" else "_" for c in suggested).strip() or "note"
            chosen, _ = QFileDialog.getSaveFileName(
                app.main_window(),
                "Push to Markdown File",
                str(session.base_dir() / f"{safe}.md"),
                "Markdown (*.md *.markdown);;All files (*)",
            )
            if not chosen:
                return None
            dest_path = chosen
        elif st["status"] in ("disk_changed", "both_changed"):
            ans = QMessageBox.question(
                app.main_window(),
                "Push to Markdown file",
                f"The file on disk ({Path(st['resolved'] or st['path']).name}) was modified since the last sync.\n\n"
                "Overwrite the file on disk with this note?",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            if ans != QMessageBox.Yes:
                return None
        written = app.run_command("markdown.push_to_file", target, dest_path)
        ui_service.refresh_panels()
        if written:
            ui.status(f"Pushed to {Path(written).name}")
        return written

    ui.command("add", add_markdown, undoable=False, echo=False)
    ui.command("edit_inline", edit_inline, undoable=False, echo=False)
    ui.command("copy", copy_markdown, undoable=False, echo=False)
    ui.command("import_dialog", import_dialog, undoable=False, echo=False)
    ui.command("link_source_dialog", link_source_dialog, undoable=False, echo=False)
    ui.command("pull_ui", pull_ui, undoable=False, echo=False)
    ui.command("push_ui", push_ui, undoable=False, echo=False)

    def collapse_text() -> str:
        chosen = selected_notes()
        if chosen and all(bool(session.scene.get_node(n).attrs.get("collapsed", False)) for n in chosen):
            return "Expand Markdown"
        return "Collapse Markdown"

    a = ui.action
    a("markdown.add", "markdown.add", "Add Markdown", icon="markdown",
      keywords="markdown document rich text note md obsidian heading", category="Create")
    a("markdown.import_dialog", "markdown.import_dialog", "Import Markdown File…", icon="sync_pull",
      keywords="import markdown md file obsidian note", category="Create")
    a("markdown.edit_inline", "markdown.edit_inline", "Edit Markdown…", icon="pen",
      keywords="edit write markdown note", category="Markdown")
    a("markdown.open_editor", "panels.popup", "Open Markdown Editor…", args=("markdown_editor",),
      icon="markdown", keywords="markdown editor panel split preview outline", category="Markdown",
      keys_of="panels.popup.markdown_editor")
    a("markdown.copy", "markdown.copy", "Copy Markdown", icon="copy",
      keywords="copy markdown source clipboard", category="Markdown")
    a("markdown.collapse", "markdown.collapse", "Collapse Markdown", icon="markdown",
      dynamic_text=collapse_text, keywords="collapse expand pill fold markdown", category="Markdown")
    a("markdown.pull_ui", "markdown.pull_ui", "Pull from .md File", icon="sync_pull",
      keywords="pull sync reload external markdown file", category="Markdown")
    a("markdown.push_ui", "markdown.push_ui", "Push to .md File…", icon="sync_push",
      keywords="push sync export write markdown file", category="Markdown")
    a("markdown.link_source_dialog", "markdown.link_source_dialog", "Link Source .md File…", icon="link",
      keywords="link external source markdown path", category="Markdown")
    a("markdown.clear_source", "markdown.clear_source", "Detach Source .md File", icon="unlink",
      keywords="unlink detach markdown source", category="Markdown")
    a("markdown.sync_frontmatter", "markdown.sync_frontmatter", "Sync Frontmatter to Tags & Metadata", icon="refresh",
      keywords="frontmatter yaml tags metadata sync", category="Markdown")

    ui.bind("Shift+T", "markdown.add")
    ui.menu("canvas", "markdown.add", path="Add", group="add.core", order=1.5, when="selection.count == 0")
    ui.menu("canvas", "markdown.import_dialog", path="Add", group="add.code", order=1.5, when="selection.count == 0")
    ui.menu("canvas", "markdown.import_dialog", path="File/Import", group="file.import", order=3)

    for order, key in enumerate((
        "markdown.edit_inline",
        "markdown.open_editor",
        "markdown.copy",
        "markdown.collapse",
        "markdown.pull_ui",
        "markdown.push_ui",
        "markdown.link_source_dialog",
        "markdown.clear_source",
        "markdown.sync_frontmatter",
    )):
        ui.menu("canvas", key, path="Markdown", group="markdown", order=order, when="markdown.selected")
    ui.place_submenu("canvas", "Markdown", "item", 1.5, icon="markdown", when="markdown.selected")
    ui.contribute("palette.buttons", PaletteButton("markdown.add", "Markdown", "markdown", order=20.5))
