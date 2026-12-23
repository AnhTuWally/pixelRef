"""Snapshots UI: File > Take Snapshot…, the Snapshots panel (preview, restore, rename, delete) and
File > Export Clean Copy…."""

from __future__ import annotations

import time
from typing import Any

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QColor, QIcon, QPixmap
from PySide6.QtWidgets import (QFileDialog, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QMessageBox,
                               QPushButton, QVBoxLayout, QWidget)

from pixelref.plugin_api.ui import PanelType

THUMB = QSize(72, 48)


def _size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n} B"


def _when(t: float) -> str:
    local = time.localtime(t)
    today = time.localtime()
    if local.tm_year == today.tm_year and local.tm_yday == today.tm_yday:
        return time.strftime("%H:%M today", local)
    return time.strftime("%d %b %Y %H:%M", local)


def _account(author: dict[str, Any]) -> str:
    user = author.get("user") or "unknown"
    return f"{author['domain']}\\{user}" if author.get("domain") else user


def _pixmap(section: dict[str, Any] | None) -> QPixmap | None:
    from pixelref.builtins.file.start import thumbnail_image

    image = thumbnail_image(section)
    return QPixmap.fromImage(image) if image is not None else None


class SnapshotsPanel(QWidget):
    def __init__(self, ui: Any, snapshots: Any) -> None:
        super().__init__()
        self.ui = ui
        self.snapshots = snapshots
        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(6)
        self.list = QListWidget(self)
        self.list.setIconSize(THUMB)
        self.list.setSpacing(2)
        self.list.itemDoubleClicked.connect(lambda _item: self.preview())
        self.list.currentItemChanged.connect(lambda *_: self._update_buttons())
        layout.addWidget(self.list, 1)

        buttons = QHBoxLayout()
        self.take_button = QPushButton("Take", self)
        self.restore_button = QPushButton("Restore", self)
        self.rename_button = QPushButton("Rename", self)
        self.delete_button = QPushButton("Delete", self)
        for button, slot in ((self.take_button, lambda: take_snapshot(ui)), (self.restore_button, self.restore),
                             (self.rename_button, self.rename), (self.delete_button, self.delete)):
            button.clicked.connect(slot)
            buttons.addWidget(button)
        layout.addLayout(buttons)
        self.usage = QLabel(self)
        self.usage.setWordWrap(True)
        self.usage.setStyleSheet("color: #8a93a3;")
        layout.addWidget(self.usage)
        self.refresh()

    def selected_id(self) -> str | None:
        item = self.list.currentItem()
        return item.data(Qt.UserRole) if item is not None else None

    def refresh(self) -> None:
        current = self.selected_id()
        self.list.clear()
        for entry in self.snapshots.summaries():
            label = entry["label"] or "Snapshot"
            text = f"{label}\n{_account(entry['author'])} · {_when(entry['t'])}"
            item = QListWidgetItem(text)
            item.setData(Qt.UserRole, entry["id"])
            if entry["auto"]:
                item.setForeground(QColor("#8a93a3"))
            if entry["has_thumbnail"]:
                pixmap = _pixmap(self.snapshots.thumbnail(entry["id"]))
                if pixmap is not None:
                    item.setIcon(QIcon(pixmap.scaled(THUMB, Qt.KeepAspectRatio, Qt.SmoothTransformation)))
            author = entry["author"]
            item.setToolTip(f"{label}\nTaken by {_account(author)}"
                            f"{' (verified)' if author.get('verified') else ''} on {author.get('machine') or '?'}\n"
                            f"{_when(entry['t'])} · {_size(entry['size'])}")
            self.list.addItem(item)
            if entry["id"] == current:
                self.list.setCurrentItem(item)
        usage = self.snapshots.usage()
        if usage["count"]:
            text = f"{usage['count']} snapshot{'s' if usage['count'] != 1 else ''}: {_size(usage['layout'])} of layout"
            if usage["image_count"]:
                text += f", {_size(usage['images'])} of images no longer on the board"
            self.usage.setText(text)
        else:
            self.usage.setText("No snapshots yet. Take one before a big change, so you can come back to it.")
        self._update_buttons()

    def _update_buttons(self) -> None:
        chosen = self.selected_id() is not None
        for button in (self.restore_button, self.rename_button, self.delete_button):
            button.setEnabled(chosen)

    def preview(self) -> None:
        snapshot = self.selected_id()
        if snapshot is None:
            return
        pixmap = _pixmap(self.snapshots.thumbnail(snapshot))
        box = QMessageBox(self.window())
        box.setWindowTitle("Snapshot")
        entry = next((e for e in self.snapshots.summaries() if e["id"] == snapshot), None)
        box.setText(f"{(entry or {}).get('label') or 'Snapshot'}\n{_when((entry or {}).get('t', 0))}")
        if pixmap is not None:
            box.setIconPixmap(pixmap)
        box.addButton("Restore", QMessageBox.AcceptRole)
        box.addButton(QMessageBox.Close)
        if box.exec() == 0:
            self.restore(ask=False)

    def restore(self, ask: bool = True) -> None:
        snapshot = self.selected_id()
        if snapshot is None:
            return
        if ask and not self.ui.app.run_command(
                "ui.confirm_dialog", "Change the board back to this snapshot?\n\n"
                "A snapshot of the board as it is now is taken first, and Undo takes the restore back.",
                "Restore Snapshot"):
            return
        result = self.ui.run("snapshots.restore", snapshot)
        self.ui.toast(f"Restored '{result['label'] or 'snapshot'}' ({result['changes']} changes)")

    def rename(self) -> None:
        snapshot = self.selected_id()
        if snapshot is None:
            return
        entry = next((e for e in self.snapshots.summaries() if e["id"] == snapshot), {})
        text = self.ui.app.run_command("ui.prompt_dialog", "Label:", "Rename Snapshot", entry.get("label", ""))
        if text is not None:
            self.ui.run("snapshots.rename", snapshot, text)

    def delete(self) -> None:
        snapshot = self.selected_id()
        if snapshot is None:
            return
        if self.ui.app.run_command("ui.confirm_dialog", "Delete this snapshot? This can't be undone.",
                                   "Delete Snapshot"):
            self.ui.run("snapshots.delete", snapshot)


def take_snapshot(ui: Any) -> None:
    label = ui.app.run_command("ui.prompt_dialog", "Label (optional):", "Take Snapshot", "")
    if label is None:
        return
    ui.run("snapshots.take", label)
    ui.toast(f"Snapshot taken{': ' + label if label else ''}")


def export_clean(ui: Any) -> None:
    session = ui.session
    start = session.scene_path.with_name(session.scene_path.stem + " (clean).pxref").as_posix() \
        if session.scene_path is not None else "board (clean).pxref"
    path, _ = QFileDialog.getSaveFileName(ui.app.main_window(), "Export Clean Copy", start, "pixelRef (*.pxref)")
    if not path:
        return
    keep_trail = QMessageBox.question(
        ui.app.main_window(), "Export Clean Copy",
        "Snapshots are left out of the copy.\n\nKeep the edit trail (who edited each item) in it?",
        QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes
    out = ui.run("snapshots.export_clean", path, keep_trail)
    ui.toast(f"Clean copy saved: {out}")


def activate_snapshots_ui(ui: Any) -> None:
    snapshots = ui.service("snapshots")
    panels: list[SnapshotsPanel] = []

    def provide_thumbnail() -> dict[str, Any] | None:
        from pixelref.builtins.file.start import render_thumbnail

        return render_thumbnail(ui.canvas, max_side=240)

    snapshots.thumbnail_provider = provide_thumbnail
    ui.track(lambda: setattr(snapshots, "thumbnail_provider", None))

    def refresh() -> None:
        for panel in list(panels):
            panel.refresh()

    snapshots.listeners.append(refresh)
    ui.track(lambda: refresh in snapshots.listeners and snapshots.listeners.remove(refresh))

    def make_panel(_parent: Any = None) -> SnapshotsPanel:
        panel = SnapshotsPanel(ui, snapshots)
        panels.append(panel)
        return panel

    def dispose_panel(panel: QWidget) -> None:
        if panel in panels:
            panels.remove(panel)

    ui.panel(PanelType(id="snapshots", title="Snapshots", icon="history", color="#9fd39b", factory=make_panel,
                       dispose=dispose_panel, order=62, tab_group="browse", default_mode="hidden", popup_size=(340, 460),
                       float_size=(320, 440), keywords="snapshot snapshots restore version save point backup"))
    ui.command("take_dialog", lambda: take_snapshot(ui), undoable=False, echo=False)
    ui.command("export_clean_dialog", lambda: export_clean(ui), undoable=False, echo=False)
    ui.action("snapshots.take_dialog", "snapshots.take_dialog", "Take Snapshot…", icon="history", category="File",
              keywords="snapshot save point version backup restore point")
    ui.action("snapshots.export_clean_dialog", "snapshots.export_clean_dialog", "Export Clean Copy…",
              icon="export", category="File", keywords="export clean copy without snapshots trail client send")
    ui.action("snapshots.show_panel", "panels.toggle", "Snapshots", args=("snapshots",), icon="history",
              category="Window", keywords="snapshots panel restore versions")
    ui.bind("Ctrl+Alt+Shift+S", "snapshots.take_dialog")  # Ctrl+Alt+S collapses a sub-canvas
    ui.menu("canvas", "snapshots.take_dialog", path="File", group="file.snapshots", order=0)
    ui.menu("canvas", "snapshots.show_panel", path="File", group="file.snapshots", order=1)
    ui.menu("canvas", "snapshots.export_clean_dialog", path="File", group="file.export", order=20)
