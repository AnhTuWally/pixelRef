"""The Inspector's "Edit trail" section: who edited the selected items, when, and how."""

from __future__ import annotations

import time
from typing import Any

from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

from pixelref.plugin_api.contracts import InspectorSection, SelectionInfo
from pixelref.plugin_api.ui import theme, widgets as w

SHOWN = 12  # lines in the section; the tooltip of the last line says how many more


def when(t: float, now: float | None = None) -> str:
    now = time.time() if now is None else now
    local, today = time.localtime(t), time.localtime(now)
    if local.tm_year == today.tm_year and local.tm_yday == today.tm_yday:
        return time.strftime("%H:%M today", local)
    if local.tm_year == today.tm_year:
        return time.strftime("%d %b %H:%M", local)
    return time.strftime("%d %b %Y", local)


def line_text(entry: dict[str, Any], with_item: bool = False) -> str:
    mark = " ✓" if entry["verified"] else ""
    count = f" ×{entry['count']}" if entry["count"] > 1 else ""
    item = f"{entry['item']}: " if with_item else ""
    return f"{item}{entry['account']}{mark} · {entry['text']}{count} · {when(entry['t'])}"


def activate_edit_trail_ui(ui: Any) -> None:
    trail = ui.service("edit_trail")
    session = ui.session
    sections: list[Any] = []

    class TrailSection(w.InspectorSection):
        def __init__(self, parent: QWidget) -> None:
            super().__init__("edit_trail", "Edit trail", parent)
            self.names: list[str] = []
            self.rows = QWidget(self.body)
            self.rows_layout = QVBoxLayout(self.rows)
            self.rows_layout.setContentsMargins(0, 0, 0, 0)
            self.rows_layout.setSpacing(2)
            self.form.addRow(self.rows)

        def refresh(self, info: SelectionInfo) -> None:
            self.show_names(list(info.names))

        def show_names(self, names: list[str]) -> None:
            self.names = [n for n in names if session.scene.has(n)]
            while self.rows_layout.count():
                child = self.rows_layout.takeAt(0).widget()
                if child is not None:
                    child.deleteLater()
            several = len(self.names) > 1
            entries = trail.merged(self.names, limit=200) if several else (
                [dict(e, item=self.names[0]) for e in trail.entries(self.names[0])] if self.names else [])
            if not entries:
                empty = QLabel("No edits recorded yet.", self.rows)
                empty.setStyleSheet(f"color: {theme.MUTED.name()};")
                self.rows_layout.addWidget(empty)
                return
            for entry in entries[:SHOWN]:
                label = QLabel(line_text(entry, with_item=several), self.rows)
                label.setWordWrap(True)
                who = entry["user"]
                label.setToolTip(f"{entry['account']} on {who.get('machine') or 'an unknown computer'}"
                                 f"{' (verified by the domain)' if entry['verified'] else ' (as reported)'}\n"
                                 f"{time.strftime('%d %b %Y %H:%M:%S', time.localtime(entry['t']))}")
                self.rows_layout.addWidget(label)
            if len(entries) > SHOWN:
                more = QLabel(f"… {len(entries) - SHOWN} older", self.rows)
                more.setStyleSheet(f"color: {theme.MUTED.name()};")
                self.rows_layout.addWidget(more)

    def build_section(parent: QWidget, _inspector: Any) -> TrailSection:
        section = TrailSection(parent)
        sections.append(section)
        section.destroyed.connect(lambda *_: section in sections and sections.remove(section))
        return section

    def trail_changed() -> None:
        for section in list(sections):
            try:
                if section.names and section.names == [n for n in session.selection.names if session.scene.has(n)]:
                    section.show_names(section.names)
            except RuntimeError:  # the widget is gone
                sections.remove(section)

    trail.listeners.append(trail_changed)
    ui.track(lambda: trail_changed in trail.listeners and trail.listeners.remove(trail_changed))
    ui.contribute("inspector.sections", InspectorSection(
        key="edit_trail", title="Edit trail", order=98, generic=True, collapsed=True,
        applies=lambda info: bool(info.names) and all(session.scene.has(n) for n in info.names),
        build=build_section))
