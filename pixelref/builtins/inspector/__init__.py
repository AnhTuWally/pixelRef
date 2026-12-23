"""The Attribute Editor (inspector) view.

Shows a header card for the selection and the sections that apply to it.
Sections come from the ``inspector.sections`` extension point (this plugin
contributes Transform, Appearance, Tags, Note, Metadata and the generated attribute editors; node
type plugins contribute theirs). ``inspector.rows`` adds rows to another
plugin's section; ``inspector.empty_panels`` shows when nothing is selected.
"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtWidgets import QHBoxLayout, QLabel, QLineEdit, QPushButton, QScrollArea, QVBoxLayout, QWidget
from shiboken6 import isValid

from pixelref.plugin_api import Attr, CommandError, SceneError
from pixelref.plugin_api.contracts import InspectorSection, SelectionInfo
from pixelref.plugin_api.ui import PanelType, icon
from pixelref.plugin_api.ui import widgets as w

from .notes import MetadataSection, NoteSection
from .sections import CORE_ATTRS, AppearanceSection, AttributeEditor, TransformSection
from .tags import TagsSection

COLLAPSED_KEY = "collapsed"
EXPANDED_KEY = "expanded"  # sections that start folded and the user opened
MORE_KEY = "more"  # whether the "More" row is open


class Inspector(QWidget):
    """One Attribute Editor tile."""

    def __init__(self, ui: Any) -> None:
        super().__init__()
        self.ui = ui
        self.collapsed = self._stored(COLLAPSED_KEY)
        self.expanded = self._stored(EXPANDED_KEY)
        self._auto: dict[str, list[str]] = {}  # folded-by-default section -> the selection it was set for
        self._setting_auto = False
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.scroll = QScrollArea(self)
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QScrollArea.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        outer.addWidget(self.scroll)
        self.box = QWidget()
        self.box.setObjectName("inspector")
        self.layout_ = QVBoxLayout(self.box)
        self.layout_.setContentsMargins(4, 4, 3, 8)
        self.layout_.setSpacing(2)
        self.scroll.setWidget(self.box)

        # Header card: icon, editable name, visibility / lock, description.
        self.card = QWidget(self.box)
        self.card.setObjectName("inspectorCard")
        card_layout = QVBoxLayout(self.card)
        card_layout.setContentsMargins(8, 8, 8, 8)
        card_layout.setSpacing(4)
        self.inspector_icon = QLabel(self.card)
        self.inspector_icon.setFixedSize(20, 20)
        self.name_edit = QLineEdit(self.card)
        self.name_edit.setObjectName("nameEdit")
        self.name_edit.setToolTip("Rename (Enter to apply)")
        self.name_edit.editingFinished.connect(self._on_name_edited)
        self.selection_label = QLabel("", self.card)
        self.selection_label.setObjectName("cardTitle")
        self.header_visible_btn = w.make_tool_button("", "Show / hide (H)", checkable=True, width=26, parent=self.card)
        self.header_lock_btn = w.make_tool_button("", "Lock / unlock (L)", checkable=True, width=26, parent=self.card)
        self.header_visible_btn.clicked.connect(lambda: ui.app.trigger("outliner.hide"))
        self.header_lock_btn.clicked.connect(lambda: ui.app.trigger("outliner.lock"))
        top = QHBoxLayout()
        top.setSpacing(6)
        top.addWidget(self.inspector_icon)
        top.addWidget(self.name_edit, 1)
        top.addWidget(self.selection_label, 1)
        top.addWidget(self.header_visible_btn)
        top.addWidget(self.header_lock_btn)
        card_layout.addLayout(top)
        self.type_label = QLabel("", self.card)
        self.type_label.setObjectName("cardSubtitle")
        self.type_label.setWordWrap(True)
        card_layout.addWidget(self.type_label)
        self.layout_.addWidget(self.card)

        self.sections_box = QWidget(self.box)
        self.sections_layout = QVBoxLayout(self.sections_box)
        self.sections_layout.setContentsMargins(0, 0, 0, 0)
        self.sections_layout.setSpacing(2)
        # Sections rarely needed and empty for this selection wait behind the "More" row.
        self.more_open = str(ui.settings.value(MORE_KEY, "") or "") == "1"
        self.more_row = QPushButton(self.sections_box)
        self.more_row.setObjectName("sectionToggle")
        self.more_row.setFocusPolicy(Qt.NoFocus)
        self.more_row.setIconSize(QSize(12, 12))
        self.more_row.setCursor(Qt.PointingHandCursor)
        self.more_row.clicked.connect(lambda: self.set_more(not self.more_open))
        self.more_row.hide()
        self.more_layout = QVBoxLayout()
        self.more_layout.setSpacing(2)
        self._tucked: set[str] = set()  # the sections behind the row
        self._tucked_for: list[str] | None = None  # the selection that was decided for
        boxes = QVBoxLayout()
        boxes.setSpacing(2)
        self.sections_layout.addLayout(boxes)
        self.sections_layout.addWidget(self.more_row)
        self.sections_layout.addLayout(self.more_layout)
        self.sections_layout = boxes
        self.layout_.addWidget(self.sections_box)
        self.empty_box = QWidget(self.box)
        self.empty_layout = QVBoxLayout(self.empty_box)
        self.empty_layout.setContentsMargins(0, 0, 0, 0)
        self.layout_.addWidget(self.empty_box)
        self.layout_.addStretch()

        self.sections: dict[str, Any] = {}  # the sections built so far
        self._specs: dict[str, InspectorSection] = {}
        self._failed: set[str] = set()
        self._shown: set[str] = set()
        self.rows: dict[str, list[Any]] = {}
        self.empty_panels: list[Any] = []
        self.info: SelectionInfo | None = None
        self.rebuild()

    def _stored(self, key: str) -> set[str]:
        value = self.ui.settings.value(key, [])
        return set([value] if isinstance(value, str) else (value or []))

    # ---- Building --------------------------------------------------------------------

    def rebuild(self) -> None:
        # hide() first: a widget just added to a layout has a queued show, which would
        # otherwise pop it up as a top-level window once it's unparented (e.g. at shutdown,
        # when every plugin's contributions are removed one by one).
        for section in self.sections.values():
            section.hide()
            section.setParent(None)
            section.deleteLater()
        for panel in self.empty_panels:
            panel.hide()
            panel.setParent(None)
            panel.deleteLater()
        self.sections, self.rows, self.empty_panels = {}, {}, []
        # Sections are built the first time they are needed (a selection they apply to, or
        # section(key)): most never show in a session, and building them all cost most of the
        # panel's startup time.
        self._specs = {spec.key: spec for spec in sorted(self.ui.contributions("inspector.sections"),
                                                         key=lambda s: s.order)}
        self._failed: set[str] = set()
        self._tucked_for = None
        for panel_spec in sorted(self.ui.contributions("inspector.empty_panels"), key=lambda p: p.order):
            panel = panel_spec.build(self.empty_box, self)
            self.empty_layout.addWidget(panel)
            self.empty_panels.append(panel)
        self.refresh()

    def section(self, key: str) -> Any:
        """The section for ``key``, out in the open even if it was behind the "More" row."""
        section = self._section(key)
        if section is not None and key in self._tucked:
            self._tucked.discard(key)
            self._place(key, section)
            self._shown.discard(key)
            self._refresh_more()
        if section is not None and key not in self._shown:
            self._show(key, section, self.info)
        return section

    def _section(self, key: str) -> Any:
        """The section for ``key``, built now if it wasn't yet (None if there is none)."""
        section = self.sections.get(key)
        if section is not None or key in self._failed:
            return section
        spec = self._specs.get(key)
        if spec is None:
            return None
        try:
            section = spec.build(self.sections_box, self)
        except Exception:  # noqa: BLE001
            self._failed.add(key)
            self.ui.log.exception("Building inspector section %s failed", key)
            return None
        # Hidden explicitly before it's laid out: a widget added to a shown layout gets a queued
        # show, which would pop up a section that doesn't apply.
        section.hide()
        if hasattr(section, "set_expanded"):
            section.set_expanded(key not in self.collapsed and (not spec.collapsed or key in self.expanded))
            self._auto.pop(key, None)
            section.toggled.connect(self._on_section_toggled)
        self.sections[key] = section
        self._place(key, section)
        for rows in sorted(self.ui.contributions("inspector.rows"), key=lambda r: r.order):
            if rows.section == key:
                widget = rows.build(section.body, self)
                section.form.addRow(widget)
                self.rows.setdefault(key, []).append(widget)
        return section

    def _place(self, key: str, section: Any) -> None:
        """Put a section in order among the ones above, or behind, the "More" row."""
        layout = self.more_layout if key in self._tucked else self.sections_layout
        if layout.indexOf(section) >= 0:
            return
        (self.sections_layout if key in self._tucked else self.more_layout).removeWidget(section)
        order = list(self._specs)
        index = sum(1 for other, built in self.sections.items()
                    if order.index(other) < order.index(key) and layout.indexOf(built) >= 0)
        layout.insertWidget(index, section)

    def _is_spare(self, key: str, info: SelectionInfo) -> bool:
        """Rarely needed (it starts folded), empty for this selection, and not kept open by the user."""
        spec = self._specs[key]
        if not spec.collapsed or key in self.expanded:
            return False
        try:
            return spec.has_content is None or not spec.has_content(info)
        except Exception:  # noqa: BLE001
            return True

    def _tuck(self, applying: list[str], info: SelectionInfo) -> None:
        """Decide which sections wait behind the "More" row. While the same items stay selected none
        goes away or moves under the cursor; one that gets content comes out if the row is closed."""
        spare = {key for key in applying if self._is_spare(key, info)}
        if self._tucked_for == info.names:
            spare = (self._tucked & set(applying)) if self.more_open else (self._tucked & spare)
        self._tucked, self._tucked_for = spare, list(info.names)

    def _refresh_more(self) -> None:
        titles = [spec.title for key, spec in self._specs.items() if key in self._tucked]
        self.more_row.setVisible(bool(titles))
        self.more_row.setText(f" MORE ({len(titles)})")
        self.more_row.setIcon(icon("chevron_down" if self.more_open else "chevron_right", "#8a93a3"))
        self.more_row.setToolTip(("Hide" if self.more_open else "Show") + " the sections this item doesn't use: "
                                 + ", ".join(titles) + ".\nOpen one and it stays, for every item.")

    def set_more(self, opened: bool) -> None:
        self.more_open = opened
        self.ui.settings.setValue(MORE_KEY, "1" if opened else "0")
        self._tucked_for = None  # decide again: one opened there now has its own place
        self.refresh()
        if opened:
            QTimer.singleShot(0, self._reveal_more)

    def _reveal_more(self) -> None:
        shown = [self.sections[key] for key in self._specs if key in self._tucked and key in self.sections]
        if self.more_open and shown and isValid(self):
            self.scroll.ensureWidgetVisible(shown[-1], 0, 8)

    def _show(self, key: str, section: Any, info: SelectionInfo | None) -> None:
        """Show ``section`` (and refresh it) if it applies to ``info``, else hide it."""
        visible = False
        if info is not None:
            try:
                visible = bool(self._specs[key].applies(info)) and (self.more_open or key not in self._tucked)
            except Exception:  # noqa: BLE001
                visible = False
        self._shown.add(key)
        section.setVisible(visible)
        if visible:
            self._unfold_if_filled(key, section, info)
            section.refresh(info)
            for row in self.rows.get(key, []):
                if hasattr(row, "refresh"):
                    row.refresh(info)

    def _unfold_if_filled(self, key: str, section: Any, info: SelectionInfo) -> None:
        """A section folded by default opens for an item with something in it, unless the user
        chose for it. It closes again with the next selection, never while its item is edited."""
        spec = self._specs[key]
        if not spec.collapsed or spec.has_content is None or key in self.collapsed or key in self.expanded:
            return
        try:
            filled = bool(spec.has_content(info))
        except Exception:  # noqa: BLE001
            filled = False
        if not filled and self._auto.get(key) == info.names:
            return
        self._auto[key] = list(info.names)
        self._setting_auto = True
        try:
            section.set_expanded(filled)
        finally:
            self._setting_auto = False

    def _on_section_toggled(self, key: str, expanded: bool) -> None:
        if self._setting_auto:
            return
        (self.expanded if expanded else self.collapsed).add(key)
        (self.collapsed if expanded else self.expanded).discard(key)
        self.ui.settings.setValue(COLLAPSED_KEY, sorted(self.collapsed))
        self.ui.settings.setValue(EXPANDED_KEY, sorted(self.expanded))

    # ---- Refresh ---------------------------------------------------------------------------

    def selection_info(self) -> SelectionInfo | None:
        canvas = self.ui.canvas
        names = [n for n in self.ui.session.selection.names if n in canvas.nodes]
        if not names:
            return None
        nodes = [canvas.nodes[n] for n in names]
        item = canvas.item(names[0]) if len(names) == 1 else None
        return SelectionInfo(app=self.ui.app, names=names, nodes=nodes, types={n["type"] for n in nodes}, item=item)

    def refresh(self) -> None:
        info = self.selection_info()
        self.info = info
        self._shown = set()
        if info is None:
            self.card.setVisible(False)
            self.sections_box.setVisible(False)
            self.empty_box.setVisible(bool(self.empty_panels))
            for panel in self.empty_panels:
                if hasattr(panel, "refresh"):
                    panel.refresh()
            return
        self.card.setVisible(True)
        self.sections_box.setVisible(True)
        self.empty_box.setVisible(False)
        self._populate_header(info)
        applying = []
        for key, spec in self._specs.items():
            try:
                if spec.applies(info):
                    applying.append(key)
            except Exception:  # noqa: BLE001
                continue
        self._tuck(applying, info)
        for key in self._specs:
            section = self.sections.get(key)
            if section is None:
                if key not in applying or (key in self._tucked and not self.more_open):
                    continue  # built when it is first needed
                if (section := self._section(key)) is None:
                    continue
            self._place(key, section)
            self._show(key, section, info)
        self._refresh_more()

    def on_item_changed(self, item: Any) -> None:
        selection = self.ui.session.selection
        if len(selection) != 1 or item.node_name not in selection:  # (asked per item per drag step)
            return
        for section in self.sections.values():
            if section.isVisible() and hasattr(section, "on_item_changed"):
                section.on_item_changed(item)

    def _describe(self, name: str) -> str:
        canvas = self.ui.canvas
        node = canvas.nodes[name]
        node_type = node["type"]
        attrs = node.get("attrs", {})
        parts = [canvas.friendly_type(node_type)]
        node_ui = canvas.node_ui(node_type)
        if node_ui is not None and node_ui.describe is not None:
            parts.extend(node_ui.describe(name, node))
        elif self.ui.session.types.has_capability(node_type, "container"):
            count = len(node.get("children", []))
            parts.append(f"{count} item{'s' if count != 1 else ''}")
        item = canvas.item(name)
        if item is not None and item.locked:
            parts.append("locked")
        if not bool(attrs.get("visibility", 1)):
            parts.append("hidden")
        return " · ".join(parts)

    def _populate_header(self, info: SelectionInfo) -> None:
        canvas = self.ui.canvas
        single = info.single
        self.name_edit.setVisible(single)
        self.selection_label.setVisible(not single)
        if single:
            node = info.node
            self.name_edit.setText(info.names[0])
            self.type_label.setText(self._describe(info.names[0]))
            node_ui = canvas.node_ui(node["type"])
            self.inspector_icon.setPixmap(icon(node_ui.icon if node_ui and node_ui.icon else "image").pixmap(18, 18))
        else:
            counts: dict[str, int] = {}
            for node in info.nodes:
                label = canvas.friendly_type(node["type"]).lower()
                counts[label] = counts.get(label, 0) + 1
            summary = ", ".join(f"{n} {label}{'s' if n > 1 and not label.endswith('s') else ''}"
                                for label, n in counts.items())
            self.selection_label.setText(f"{len(info.names)} items selected")
            self.type_label.setText(summary)
            self.inspector_icon.setPixmap(icon("select").pixmap(18, 18))
        all_visible = all(bool(n["attrs"].get("visibility", 1)) for n in info.nodes)
        any_locked = any(bool(n["attrs"].get("locked", 0)) for n in info.nodes)
        self.header_visible_btn.setChecked(not all_visible)
        self.header_visible_btn.setIcon(icon("eye") if all_visible else icon("eye_off", alpha=150))
        self.header_lock_btn.setChecked(any_locked)
        self.header_lock_btn.setIcon(icon("lock", "#e0a060") if any_locked else icon("lock_open", alpha=120))

    def _on_name_edited(self) -> None:
        names = self.ui.session.selection.names
        new_name = self.name_edit.text().strip()
        if len(names) != 1 or not new_name or new_name == names[0]:
            if len(names) == 1:
                self.name_edit.setText(names[0])
            return

        def rename() -> None:
            if self.ui.app.run_command("rename", names[0], new_name) is not None:
                self.ui.app.run_command("select", [new_name])

        QTimer.singleShot(0, rename)


class InspectorService:
    def __init__(self) -> None:
        self.panels: list[Inspector] = []

    def panel(self) -> Inspector | None:
        """The panel on screen (sidebar, floating card or pop-up), else any."""
        visible = [p for p in self.panels if p.isVisible()]
        return (visible or self.panels or [None])[0]


def check_metadata(value: Any) -> dict[str, Any]:
    """A node's metadata: a dict of non-empty text keys to JSON values."""
    if not isinstance(value, dict):
        raise SceneError(f"Attribute 'metadata' expects a dict of key: value, got {value!r}")
    out: dict[str, Any] = {}
    for key, item in value.items():
        if not isinstance(key, str) or not key.strip():
            raise SceneError(f"Metadata keys must be non-empty text, got {key!r}")
        out[key.strip()] = item
    return out


def activate(ctx: Any) -> None:
    # Sparse (stored only once set), so scenes that never use them don't change.
    ctx.extend_node_type("node", (
        Attr("note", "text", "", group="Notes", doc="Free-form note about this node"),
        Attr("metadata", "any", {}, group="Notes", validator=check_metadata,
             doc="Your own key / value fields (text, numbers, true/false)"),
    ))


def activate_ui(ui: Any) -> None:
    for name, doc in (("inspector.sections", "InspectorSection contributions"),
                      ("inspector.rows", "InspectorRows: extra rows in another plugin's section"),
                      ("inspector.empty_panels", "EmptyPanel: shown when nothing is selected")):
        ui.declare_extension_point(name, doc)
    service = InspectorService()
    ui.provide_service("inspector", service)
    session = ui.session

    def set_opacity(nodes: Any, opacity: float) -> None:
        """Set the opacity of several nodes."""
        names = [nodes] if isinstance(nodes, str) else list(nodes)
        if not names:
            raise CommandError("Nothing selected")
        for name in names:
            session.scene.set_attr(session.scene.resolve(name), "opacity", float(opacity))

    ui.command("set_opacity", set_opacity, label=lambda nodes, opacity: "Set opacity" if not isinstance(nodes, str)
               and len(nodes) > 1 else f"Edit {nodes if isinstance(nodes, str) else nodes[0]}")

    def is_content(info: SelectionInfo) -> bool:
        item = info.item
        return info.single and item is not None and item.is_content

    def has_plugin_section(info: SelectionInfo) -> bool:
        for spec in ui.contributions("inspector.sections"):
            if spec.key in ("transform", "appearance", "attributes", "extra_attributes") or spec.generic:
                continue
            try:
                if spec.applies(info):
                    return True
            except Exception:  # noqa: BLE001
                continue
        return False

    def generic_applies(info: SelectionInfo) -> bool:
        if not info.single or has_plugin_section(info):
            return False
        node_type = info.node["type"]
        if node_type not in session.types:
            return False
        attrs = session.types.attrs(node_type)
        return any(a.name not in CORE_ATTRS and not a.hidden and not a.computed for a in attrs.values())

    def dynamic_applies(info: SelectionInfo) -> bool:
        if not info.single or not session.scene.has(info.names[0]):
            return False
        return bool(session.scene.dynamic_attrs(session.scene.get_node(info.names[0])))

    ui.contribute("inspector.sections", InspectorSection(
        key="transform", title="Transform", order=0, applies=is_content,
        build=lambda parent, _i: TransformSection(ui, parent)))
    ui.contribute("inspector.sections", InspectorSection(
        key="appearance", title="Appearance", order=10,
        applies=lambda info: any("opacity" in n.get("attrs", {}) for n in info.nodes),
        build=lambda parent, _i: AppearanceSection(ui, parent)))
    ui.contribute("inspector.sections", InspectorSection(
        key="attributes", title="Attributes", order=80, applies=generic_applies,
        build=lambda parent, _i: AttributeEditor(ui, parent, "attributes", "Attributes", dynamic_only=False)))
    ui.contribute("inspector.sections", InspectorSection(
        key="extra_attributes", title="Extra attributes", order=90, applies=dynamic_applies,
        build=lambda parent, _i: AttributeEditor(ui, parent, "extra_attributes", "Extra attributes",
                                                 dynamic_only=True)))

    def has_node(info: SelectionInfo) -> bool:
        return info.single and session.scene.has(info.names[0])

    def has_nodes(info: SelectionInfo) -> bool:
        return all(session.scene.has(name) for name in info.names)

    ui.contribute("inspector.sections", InspectorSection(
        key="tags", title="Tags", order=94, applies=has_nodes, generic=True,
        build=lambda parent, _i: TagsSection(ui, parent)))
    ui.contribute("inspector.sections", InspectorSection(
        key="note", title="Note", order=95, applies=has_node, generic=True, collapsed=True,
        has_content=lambda info: bool(info.attrs.get("note")),
        build=lambda parent, _i: NoteSection(ui, parent)))
    ui.contribute("inspector.sections", InspectorSection(
        key="metadata", title="Metadata", order=96, applies=has_node, generic=True, collapsed=True,
        has_content=lambda info: bool(info.attrs.get("metadata")),
        build=lambda parent, _i: MetadataSection(ui, parent)))

    def make_panel(_parent: Any = None) -> Inspector:
        panel = Inspector(ui)
        service.panels.append(panel)
        return panel

    def dispose_panel(panel: QWidget) -> None:
        if panel in service.panels:
            service.panels.remove(panel)

    ui.panel(PanelType(id="inspector", title="Attribute Editor", icon="inspector", color="#f0b35a",
                       factory=make_panel, dispose=dispose_panel, order=20, popup_keys=("Alt+A", "Alt+Return"),
                       popup_anchor="selection", popup_size=(320, 520), float_size=(300, 460), stretch=4,
                       keywords="inspector properties attributes edit"))
    ui.action("inspector.edit_attributes", "panels.popup", "Edit Attributes…", args=("inspector",),
              icon="inspector", keywords="properties attribute editor inspector pop up", category="Edit",
              keys_of="panels.popup.inspector")  # the same pop-up: show its Alt+A in the menu
    ui.menu("canvas", "inspector.edit_attributes", group="state", order=0, when="selection.count > 0")

    def refresh_all(_event: Any = None) -> None:
        if getattr(ui.app, "closed", False):
            return
        for panel in list(service.panels):
            panel.refresh()

    def rebuild_all() -> None:
        # At shutdown every contribution is removed one by one: rebuilding the panels
        # for each removal is wasted work (and briefly re-shows section widgets).
        if getattr(ui.app, "closed", False):
            return
        for panel in list(service.panels):
            panel.rebuild()

    def item_changed(event: Any) -> None:
        for panel in list(service.panels):
            panel.on_item_changed(event.payload["item"])

    ui.on_ui("canvas.refreshed", refresh_all)
    ui.on_ui("ui.selection_changed", refresh_all)
    ui.on_ui("item.geometry_changed", item_changed)
    for point in ("inspector.sections", "inspector.rows", "inspector.empty_panels"):
        ui.track(session.extensions.watch(point, rebuild_all))
