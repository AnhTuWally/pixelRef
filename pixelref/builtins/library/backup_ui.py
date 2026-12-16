"""The library's safety windows: Backups, the recovery dialog at startup, Recently Removed, Rebuild from
Folders, and the prompt for a copy of a library board (two files with the same id).

* **Backups** (File ▸ Library ▸ Backups…): every backup with its date, board and bin counts and whether
  it passes its integrity check; Restore (asks first; the current library is backed up before),
  Back Up Now, Export JSON…, Import JSON… (replace or merge, asks first), Rebuild from Folders…,
  Check Library (a full ``integrity_check``) and Open Backup Folder. Results show under the list.
* **Recovery** (at startup): when the library was damaged and recovered, a dialog says from what, of
  what date, what may be missing and where the damaged file was kept. When the library file is simply
  gone but backups exist, it offers to restore the newest good one.
* **Recently Removed** (File ▸ Library ▸ Recently Removed…): removed boards, bins and placements, kept
  30 days (emptied automatically), restored with Restore.
* **Rebuild from Folders**: the folders to scan, and optionally a JSON export (the newest backup's, to
  start with) that puts bins, tags and notes back by id. Runs with a busy cursor and shows its report.
* **Duplicate prompt**: opening or saving a copy of a library board (made outside pixelRef, same id)
  asks, without blocking, whether the copy should get an id of its own. The open copy then takes a new
  id and is marked changed; its next save writes the id and adds it to the library as its own board.
  The library entry stays on the original file.

Every action runs a ``library.*`` command through ``run_command`` (errors become toasts). No action here
deletes a board file.
"""

from __future__ import annotations

import contextlib
import logging
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QColor, QDesktopServices
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QDialog, QDialogButtonBox, QFileDialog,
                               QHBoxLayout, QLabel, QLineEdit, QListWidget, QMessageBox, QPushButton,
                               QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from pixelref.plugin_api import CommandError

from . import backup as bk

log = logging.getLogger(__name__)

AMBER = QColor("#e0b341")
RED = QColor("#d27b7b")
TRASH_NOTE = "Removed items are kept for 30 days, then emptied automatically. No board file is ever deleted."
KINDS = {"board": "Board", "bin": "Bin", "placement": "Placement"}


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def _date(value: Any) -> str:
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value).strftime("%Y-%m-%d %H:%M")
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    try:
        return datetime.fromisoformat(str(value)).strftime("%Y-%m-%d %H:%M:%S")
    except ValueError:
        return str(value or "")


def counts_text(counts: dict[str, int] | None) -> str:
    """"2 boards, 1 bin" from a table → rows dict (tables with rows only)."""
    if not counts:
        return ""
    words = {"boards": "board", "bins": "bin", "placements": "placement", "tags": "tag", "map_pos": "map position",
             "map_folded": "folded bin"}
    return ", ".join(_plural(n, words.get(t, t)) for t, n in counts.items() if n)


@contextlib.contextmanager
def busy() -> Iterator[None]:
    """A wait cursor while a slow library action runs on the UI thread (the store is not thread-safe)."""
    QApplication.setOverrideCursor(Qt.WaitCursor)
    QApplication.processEvents()
    try:
        yield
    finally:
        QApplication.restoreOverrideCursor()


# ---- Backups ---------------------------------------------------------------------------------------------

class BackupsWindow(QDialog):
    """Library ▸ Backups…: the backups and what can be done with them."""

    def __init__(self, safety: "SafetyUi") -> None:
        super().__init__(safety.ui.app.main_window())
        self.safety = safety
        self.api = safety.api
        self.setWindowTitle("Library Backups")
        self.resize(560, 420)
        layout = QVBoxLayout(self)
        self.where = QLabel(self)
        self.where.setWordWrap(True)
        self.where.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(self.where)
        self.list = QTreeWidget(self)
        self.list.setHeaderLabels(["Date", "Boards", "Bins", "Check"])
        self.list.setRootIsDecorated(False)
        self.list.setSelectionMode(QAbstractItemView.SingleSelection)
        self.list.setColumnWidth(0, 200)
        self.list.itemSelectionChanged.connect(self._sync)
        layout.addWidget(self.list, 1)
        self.result = QLabel(self)
        self.result.setWordWrap(True)
        self.result.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.result.hide()
        layout.addWidget(self.result)
        row1, row2 = QHBoxLayout(), QHBoxLayout()
        self.buttons: dict[str, QPushButton] = {}
        for row, key, text, slot, tip in (
            (row1, "restore", "Restore", self.restore,
             "Replace the library with the selected backup (the current library is backed up first)"),
            (row1, "backup", "Back Up Now", self.back_up_now, "Take a backup of the library now"),
            (row1, "export", "Export JSON…", self.export_json, "Write the whole library as a plain JSON file"),
            (row1, "import", "Import JSON…", self.import_json,
             "Replace the library with a JSON export, or merge it in (backs up first)"),
            (row2, "rebuild", "Rebuild from Folders…", self.safety.rebuild_from_folders,
             "Recreate the library from the boards in folders you choose (the last resort)"),
            (row2, "check", "Check Library", self.check, "Run a full integrity check of the library database"),
            (row2, "folder", "Open Backup Folder", self.open_folder, "Show the backup folder in your file manager"),
        ):
            button = QPushButton(text, self)
            button.setToolTip(tip)
            button.clicked.connect(slot)
            row.addWidget(button)
            self.buttons[key] = button
        row1.addStretch(1)
        row2.addStretch(1)
        close = QPushButton("Close", self)
        close.clicked.connect(self.close)
        row2.addWidget(close)
        layout.addLayout(row1)
        layout.addLayout(row2)

    # -- State ------------------------------------------------------------------------------

    def read_only(self) -> bool:
        try:
            return self.api.read_only
        except CommandError:
            return True

    def refresh(self) -> None:
        self.list.clear()
        folder = self.api.backups_folder()
        self.where.setText(f"Backups are kept in {folder}. The last 10 are kept, then one a day for a week "
                           "and one a week for 8 weeks." if folder else "This session has no board library.")
        try:
            backups = self.api.backups()
        except CommandError as exc:
            self.show_result(str(exc), error=True)
            backups = []
        for info in backups:
            counts = info.get("counts") or {}
            item = QTreeWidgetItem([_date(info["time"]), str(counts.get("boards", "?")), str(counts.get("bins", "?")),
                                    "✓" if info.get("ok") else "✗"])
            item.setData(0, Qt.UserRole, info["name"])
            item.setToolTip(0, info["path"])
            item.setToolTip(3, "Passes its integrity check" if info.get("ok") else "Fails its integrity check")
            for col in (1, 2, 3):
                item.setTextAlignment(col, Qt.AlignCenter)
            if not info.get("ok"):
                item.setForeground(3, RED)
            self.list.addTopLevelItem(item)
        if self.list.topLevelItemCount():
            self.list.setCurrentItem(self.list.topLevelItem(0))
        self._sync()

    def rows(self) -> list[tuple[str, ...]]:
        """What the list shows: (date, boards, bins, check) per backup, newest first."""
        out = []
        for i in range(self.list.topLevelItemCount()):
            item = self.list.topLevelItem(i)
            out.append(tuple(item.text(c) for c in range(4)))
        return out

    def selected_name(self) -> str | None:
        item = self.list.currentItem()
        return item.data(0, Qt.UserRole) if item is not None and item.isSelected() else None

    def _sync(self) -> None:
        writable = not self.read_only()
        item = self.list.currentItem()
        self.buttons["restore"].setEnabled(writable and item is not None and item.isSelected()
                                           and item.text(3) == "✓")
        for key in ("backup", "import", "rebuild"):
            self.buttons[key].setEnabled(writable)

    def show_result(self, text: str, error: bool = False) -> None:
        self.result.setText(text)
        self.result.setStyleSheet(f"color: {RED.name()};" if error else "")
        self.result.show()

    # -- Questions (tests replace these) ----------------------------------------------------

    def confirm(self, title: str, text: str) -> bool:
        return QMessageBox.question(self, title, text, QMessageBox.Yes | QMessageBox.Cancel,
                                    QMessageBox.Cancel) == QMessageBox.Yes

    def ask_import_mode(self, path: str) -> str | None:
        """'replace', 'merge' or None (cancelled)."""
        box = QMessageBox(QMessageBox.Question, "Import Library",
                          f"Import {Path(path).name}?\n\nReplace: the library becomes exactly what the export "
                          "holds. Merge: what the export holds is added; nothing is removed.\n\nThe current "
                          "library is backed up first, so either can be undone by restoring that backup.",
                          QMessageBox.Cancel, self)
        replace = box.addButton("Replace", QMessageBox.DestructiveRole)
        merge = box.addButton("Merge", QMessageBox.AcceptRole)
        box.setDefaultButton(merge)
        box.exec()
        clicked = box.clickedButton()
        return "replace" if clicked is replace else "merge" if clicked is merge else None

    def pick_export_path(self) -> str:
        name = f"library-{datetime.now():%Y%m%d}.json"
        path, _ = QFileDialog.getSaveFileName(self, "Export Library", str(Path.home() / name), "JSON (*.json)")
        return path

    def pick_import_path(self) -> str:
        folder = self.api.backups_folder()
        path, _ = QFileDialog.getOpenFileName(self, "Import Library", str(folder or Path.home()), "JSON (*.json)")
        return path

    # -- Actions ----------------------------------------------------------------------------

    def run(self, command: str, *args: Any, **kwargs: Any) -> Any:
        return self.safety.ui.app.run_command(command, *args, **kwargs)

    def restore(self) -> dict[str, Any] | None:
        name = self.selected_name()
        if name is None:
            return None
        date = self.list.currentItem().text(0)
        if not self.confirm("Restore Library",
                            f"Replace the library with the backup of {date}?\n\nA backup of the current library "
                            "is taken first, so you can go back by restoring that one."):
            return None
        with busy():
            result = self.run("library.restore", name)
        if result is not None:
            self.show_result(f"Restored the backup of {date} ({counts_text(result['counts']) or 'empty'}). "
                             f"The library as it was is kept as {result['backup']}.")
        self.refresh()
        return result

    def back_up_now(self) -> dict[str, Any] | None:
        with busy():
            result = self.run("library.backup")
        if result is not None:
            boards = result.get("boards") or {}
            text = f"Backed up as {result['name']}."
            if boards.get("copied"):
                text += f" Copied {_plural(boards['copied'], 'changed board')} kept in the library."
            if boards.get("failed"):
                text += f" {_plural(boards['failed'], 'board')} couldn't be copied (see the log)."
            self.show_result(text, error=bool(boards.get("failed")))
        self.refresh()
        return result

    def export_json(self) -> str | None:
        path = self.pick_export_path()
        if not path:
            return None
        result = self.run("library.export", path)
        if result is not None:
            self.show_result(f"Exported the library to {result}.")
        return result

    def import_json(self) -> dict[str, Any] | None:
        path = self.pick_import_path()
        if not path:
            return None
        mode = self.ask_import_mode(path)
        if mode is None:
            return None
        with busy():
            result = self.run("library.import_json", path, merge=mode == "merge")
        if result is not None:
            verb = "Merged" if mode == "merge" else "Imported"
            self.show_result(f"{verb} {Path(path).name}: the library now holds {counts_text(result['counts'])}. "
                             f"The library as it was is kept as {result['backup']}.")
        self.refresh()
        return result

    def check(self) -> dict[str, Any] | None:
        with busy():
            result = self.run("library.check")
        if result is not None:
            if result["ok"]:
                self.show_result("The library passed its full integrity check.")
            else:
                self.show_result("The integrity check found problems:\n" + "\n".join(result["result"][:10])
                                 + "\nRestore a backup that passes its check.", error=True)
        return result

    def open_folder(self) -> bool:
        folder = self.api.backups_folder()
        if folder is None or not folder.is_dir():
            self.show_result("There is no backup folder yet: back up the library first.", error=True)
            return False
        return QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))


# ---- Rebuild from folders -----------------------------------------------------------------------------

class RebuildDialog(QDialog):
    """The folders to scan and the JSON export to take bins, tags and notes from."""

    def __init__(self, parent: QWidget | None, json_export: str = "") -> None:
        super().__init__(parent)
        self.setWindowTitle("Rebuild Library from Folders")
        self.resize(520, 360)
        layout = QVBoxLayout(self)
        intro = QLabel("Scan folders for boards and add each one to the library (in Unsorted). Board files are "
                       "only read, never changed. A JSON export (each backup writes one) puts bins, tags and "
                       "notes back onto the boards by their ID.", self)
        intro.setWordWrap(True)
        layout.addWidget(intro)
        self.folders = QListWidget(self)
        self.folders.setSelectionMode(QAbstractItemView.ExtendedSelection)
        layout.addWidget(self.folders, 1)
        row = QHBoxLayout()
        add = QPushButton("Add Folder…", self)
        add.clicked.connect(self.ask_folder)
        remove = QPushButton("Remove", self)
        remove.clicked.connect(lambda: [self.folders.takeItem(self.folders.row(i))
                                        for i in self.folders.selectedItems()])
        row.addWidget(add)
        row.addWidget(remove)
        row.addStretch(1)
        layout.addLayout(row)
        layout.addWidget(QLabel("Restore bins, tags and notes from (optional):", self))
        row = QHBoxLayout()
        self.json = QLineEdit(json_export, self)
        self.json.setPlaceholderText("No JSON export: only the boards come back")
        self.json.setClearButtonEnabled(True)
        browse = QPushButton("Browse…", self)
        browse.clicked.connect(self.ask_json)
        row.addWidget(self.json, 1)
        row.addWidget(browse)
        layout.addLayout(row)
        self.box = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel, self)
        self.box.button(QDialogButtonBox.Ok).setText("Rebuild")
        self.box.accepted.connect(self.accept)
        self.box.rejected.connect(self.reject)
        layout.addWidget(self.box)
        self.folders.model().rowsInserted.connect(self._sync)
        self.folders.model().rowsRemoved.connect(self._sync)
        self._sync()

    def _sync(self, *_args: Any) -> None:
        self.box.button(QDialogButtonBox.Ok).setEnabled(self.folders.count() > 0)

    def add_folder(self, folder: str) -> None:
        if folder and folder not in self.folder_list():
            self.folders.addItem(folder)

    def ask_folder(self) -> None:
        self.add_folder(QFileDialog.getExistingDirectory(self, "Rebuild Library: scan which folder?"))

    def ask_json(self) -> None:
        start = self.json.text().strip() or str(Path.home())
        path, _ = QFileDialog.getOpenFileName(self, "Restore organisation from", start, "JSON (*.json)")
        if path:
            self.json.setText(path)

    def folder_list(self) -> list[str]:
        return [self.folders.item(i).text() for i in range(self.folders.count())]

    def values(self) -> tuple[list[str], str | None]:
        return self.folder_list(), (self.json.text().strip() or None)


# ---- Recently Removed -----------------------------------------------------------------------------------

class TrashWindow(QDialog):
    """Library ▸ Recently Removed…: removed boards, bins and placements, newest first."""

    def __init__(self, safety: "SafetyUi") -> None:
        super().__init__(safety.ui.app.main_window())
        self.safety = safety
        self.api = safety.api
        self.setWindowTitle("Recently Removed")
        self.resize(560, 380)
        layout = QVBoxLayout(self)
        self.list = QTreeWidget(self)
        self.list.setHeaderLabels(["What", "Name", "Removed", "Held"])
        self.list.setRootIsDecorated(False)
        self.list.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.list.setColumnWidth(1, 180)
        self.list.itemSelectionChanged.connect(self._sync)
        self.list.itemDoubleClicked.connect(lambda *_: self.restore())
        layout.addWidget(self.list, 1)
        note = QLabel(TRASH_NOTE, self)
        note.setWordWrap(True)
        note.setStyleSheet("color: palette(placeholder-text);")
        layout.addWidget(note)
        row = QHBoxLayout()
        self.restore_button = QPushButton("Restore", self)
        self.restore_button.clicked.connect(self.restore)
        row.addWidget(self.restore_button)
        row.addStretch(1)
        close = QPushButton("Close", self)
        close.clicked.connect(self.close)
        row.addWidget(close)
        layout.addLayout(row)

    def refresh(self) -> None:
        self.list.clear()
        try:
            entries = self.api.trash()
        except CommandError as exc:
            self.safety.lib.error(str(exc))
            entries = []
        for entry in entries:
            item = QTreeWidgetItem([KINDS.get(entry["kind"], entry["kind"].title()), entry["name"],
                                    _date(entry["removed"]), counts_text(entry.get("counts"))])
            item.setData(0, Qt.UserRole, entry["id"])
            self.list.addTopLevelItem(item)
        self._sync()

    def rows(self) -> list[tuple[str, ...]]:
        items = (self.list.topLevelItem(i) for i in range(self.list.topLevelItemCount()))
        return [tuple(item.text(c) for c in range(4)) for item in items]

    def _sync(self) -> None:
        try:
            writable = not self.api.read_only
        except CommandError:
            writable = False
        self.restore_button.setEnabled(writable and bool(self.list.selectedItems()))

    def restore(self) -> list[str]:
        restored = []
        for item in list(self.list.selectedItems()):
            result = self.safety.ui.app.run_command("library.untrash", int(item.data(0, Qt.UserRole)))
            if result is not None:
                restored.append(result)
        if restored:
            self.safety.lib.info(f"Restored {_plural(len(restored), 'item')}")
        self.refresh()
        return restored


# ---- Recovery at startup -------------------------------------------------------------------------------

class RecoveryDialog(QDialog):
    """What happened to the library at startup: recovered after damage, or missing with backups to
    restore from. Not modal: the board can be used while it is open."""

    def __init__(self, safety: "SafetyUi", text: str, restore: bk.BackupInfo | None = None) -> None:
        super().__init__(safety.ui.app.main_window())
        self.safety = safety
        self.backup = restore
        self.setWindowTitle("Board Library")
        layout = QVBoxLayout(self)
        self.label = QLabel(text, self)
        self.label.setWordWrap(True)
        self.label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.label.setMinimumWidth(420)
        layout.addWidget(self.label)
        box = QDialogButtonBox(self)
        if restore is not None:
            self.restore_button = box.addButton("Restore Backup", QDialogButtonBox.AcceptRole)
            self.restore_button.clicked.connect(self.restore)
            box.addButton("Start Empty", QDialogButtonBox.RejectRole).clicked.connect(self.close)
        open_backups = box.addButton("Open Backups…", QDialogButtonBox.ActionRole)
        open_backups.clicked.connect(self.open_backups)
        if restore is None:
            box.addButton(QDialogButtonBox.Ok).clicked.connect(self.close)
        layout.addWidget(box)

    def open_backups(self) -> None:
        self.close()
        self.safety.show_backups()

    def restore(self) -> dict[str, Any] | None:
        self.close()
        if self.backup is None:
            return None
        with busy():
            result = self.safety.ui.app.run_command("library.restore", self.backup.path.name)
        if result is not None:
            self.safety.lib.info(f"Board Library restored from the backup of {self.backup.time:%Y-%m-%d %H:%M}")
        return result


# ---- The holder ---------------------------------------------------------------------------------------

class SafetyUi:
    """The library's safety windows and prompts (one per app)."""

    def __init__(self, ui: Any, api: Any, lib: Any) -> None:
        self.ui = ui
        self.api = api
        self.lib = lib
        self.backups_window: BackupsWindow | None = None
        self.trash_window: TrashWindow | None = None
        self.recovery: RecoveryDialog | None = None
        self.ask_rebuild = self._ask_rebuild  # tests replace it: () -> (folders, json) or None

    def dispose(self) -> None:
        for window in (self.backups_window, self.trash_window, self.recovery):
            if window is not None:
                window.close()
                window.deleteLater()
        self.backups_window = self.trash_window = self.recovery = None

    def changed(self, _event: Any = None) -> None:
        if self.trash_window is not None and self.trash_window.isVisible():
            self.trash_window.refresh()

    # -- Windows ----------------------------------------------------------------------------

    def show_backups(self) -> BackupsWindow:
        """Open the Backups window."""
        if self.backups_window is None:
            self.backups_window = BackupsWindow(self)
        self.backups_window.refresh()
        self.backups_window.show()
        self.backups_window.raise_()
        self.backups_window.activateWindow()
        return self.backups_window

    def show_trash(self) -> TrashWindow:
        """Open Recently Removed."""
        if self.trash_window is None:
            self.trash_window = TrashWindow(self)
        self.trash_window.refresh()
        self.trash_window.show()
        self.trash_window.raise_()
        self.trash_window.activateWindow()
        return self.trash_window

    def _ask_rebuild(self) -> tuple[list[str], str | None] | None:
        newest = None
        folder = self.api.backups_folder()
        for info in bk.list_backups(folder) if folder else []:
            if info.json_path.is_file():
                newest = info.json_path
                break
        dialog = RebuildDialog(self.backups_window if self.backups_window is not None and
                               self.backups_window.isVisible() else self.ui.app.main_window(),
                               str(newest) if newest else "")
        own = self.api.boards_folder()
        if own is not None and own.is_dir():
            dialog.add_folder(str(own))
        if dialog.exec() != QDialog.Accepted:
            return None
        return dialog.values()

    def rebuild_from_folders(self) -> dict[str, Any] | None:
        """Rebuild from Folders…: scan folders for boards, then restore organisation from a JSON export."""
        answer = self.ask_rebuild()
        if not answer or not answer[0]:
            return None
        folders, json_export = answer
        with busy():
            result = self.ui.app.run_command("library.rebuild", folders, json_export)
        if result is None:
            return None
        text = (f"Rebuild: found {_plural(result['found'], 'board')}, added {result['added']}, "
                f"relinked {result['relinked']}")
        if json_export:
            text += (f"; restored {_plural(result.get('bins', 0), 'bin')}, "
                     f"{_plural(result.get('placements', 0), 'placement')} and {_plural(result.get('tags', 0), 'tag')}")
        if result.get("duplicates"):
            count = len(result["duplicates"])
            text += f"; skipped {count} {'copy' if count == 1 else 'copies'} of boards already in the library (same ID)"
        text += f". The library as it was is kept as {result['backup']}."
        if self.backups_window is not None and self.backups_window.isVisible():
            self.backups_window.show_result(text)
            self.backups_window.refresh()
        self.lib.info(text)
        return result

    def locate_missing(self) -> dict[str, Any] | None:
        """Locate Missing Boards…: look for every missing board in a folder (by id, then file name)."""
        folder = QFileDialog.getExistingDirectory(self.ui.app.main_window(), "Locate Boards: look in which folder?")
        if not folder:
            return None
        result = self.ui.app.run_command("library.locate", folder)
        if result is not None:
            found, lost = len(result["found"]), len(result["not_found"]) + len(result["ambiguous"])
            self.lib.info(f"Found {_plural(found, 'board')}" + (f", {lost} still missing" if lost else ""))
        return result

    # -- Startup ----------------------------------------------------------------------------

    def startup(self) -> RecoveryDialog | None:
        """Open the library: say when it was recovered, or offer a backup when its file was missing."""
        api = self.api
        if api.closed:
            return None
        try:
            store = api.store
        except CommandError as exc:
            self.ui.toast(f"Board Library: {exc}", RED, 10000)
            return None
        report = api.report
        if report is not None and report.status == "recovered":
            return self._show_recovery(report.summary() + "\n\nThe Backups window lists every backup, "
                                       "and can restore another one.")
        if report is not None and report.status == "new" and not store.counts()["boards"]:
            folder = api.backups_folder()
            good = bk.newest_good_backup(folder) if folder is not None and folder.is_dir() else None
            if good is not None:
                counts = counts_text({k: v for k, v in (good.counts() or {}).items() if k in ("boards", "bins")})
                return self._show_recovery(
                    f"The library file wasn't found at {store.path}, so a new, empty library was started.\n\n"
                    f"There are backups of the library. Restore the newest good one, from "
                    f"{good.time:%Y-%m-%d %H:%M}" + (f" ({counts})" if counts else "") + "?", good)
        if store.read_only:
            from .ui import READ_ONLY_TEXT

            self.ui.toast(f"Board {READ_ONLY_TEXT[0].lower()}{READ_ONLY_TEXT[1:]}", AMBER, 8000)
        return None

    def _show_recovery(self, text: str, restore: bk.BackupInfo | None = None) -> RecoveryDialog:
        if self.recovery is not None:
            self.recovery.close()
            self.recovery.deleteLater()
        self.recovery = RecoveryDialog(self, text, restore)
        self.recovery.show()
        return self.recovery

    # -- Two files with the same id ------------------------------------------------------

    def duplicate(self, event: Any) -> None:
        info = dict(event.payload)
        # Asked once the opened board has settled (opening can rebuild the views and their notices).
        QTimer.singleShot(0, lambda: self.ask_duplicate(info))

    def ask_duplicate(self, info: dict[str, Any]) -> None:
        text = (f"'{info['name']}' at {info['other']} is a copy of a board in your library (same ID). "
                f"Give the copy its own ID? It is then a board of its own: saving it writes the new ID and adds "
                f"it to the library. The library keeps {info['path']}.")
        actions = [("Give It a New ID", lambda: self.separate_copy(info)), ("Ignore", None)]
        if not self.ui.notice(text, actions):
            self.ui.toast(f"'{info['name']}' is also at {info['other']}, a copy made outside pixelRef. "
                          f"The library keeps {info['path']}.", AMBER, 8000)

    def separate_copy(self, info: dict[str, Any]) -> str | None:
        """Give It a New ID: the open copy takes a new id, to be written (and added) by its next save."""
        try:
            board_id = self.api.give_new_id(info["other"])
        except CommandError as exc:
            self.lib.error(str(exc))
            return None
        self.lib.info(f"{Path(info['other']).name} has its own ID now: save it to keep it")
        return board_id


def activate_backup_ui(ui: Any, api: Any, lib: Any) -> SafetyUi:
    safety = SafetyUi(ui, api, lib)
    ui.track(safety.dispose)
    ui.provide_service("library_safety", safety)
    ui.on("library.changed", safety.changed)
    ui.on("library.duplicate", safety.duplicate)

    def rebuild_index() -> dict[str, Any] | None:
        """Rebuild Search Index: read every library board in the background, with progress in the panel."""
        return lib.reindex()

    for name, fn in (("show_backups", safety.show_backups), ("show_trash", safety.show_trash),
                     ("rebuild_from_folders", safety.rebuild_from_folders),
                     ("locate_missing", safety.locate_missing), ("rebuild_index", rebuild_index)):
        ui.command(name, fn, undoable=False, echo=False)

    def writable() -> bool:
        try:
            return api.is_open and not api.closed and not api.read_only
        except CommandError:
            return False

    for key, command, text, keywords, enabled, icon in (
        ("library.backups", "library.show_backups", "Library Backups…",
         "library backup restore export import json check integrity recover", None, "shield"),
        ("library.recently_removed", "library.show_trash", "Recently Removed (Library)…",
         "library trash deleted removed restore undelete bin board", None, "delete"),
        ("library.rebuild_index", "library.rebuild_index", "Rebuild Library Search Index",
         "library search index reindex inside boards contents", None, "search"),
        ("library.locate_missing", "library.locate_missing", "Locate Missing Library Boards…",
         "library missing moved relink find locate boards", writable, "link_file"),
        ("library.rebuild_folders", "library.rebuild_from_folders", "Rebuild Library from Folders…",
         "library rebuild recover scan folders boards lost database", writable, "refresh"),
    ):
        options: dict[str, Any] = {"category": "File", "keywords": keywords, "icon": icon}
        if enabled is not None:
            options["enabled"] = enabled
        ui.action(key, command, text, **options)

    ui.place_submenu("canvas", "File/Library", "file.snapshots", 2, icon="folder")
    for group, order, key in (
        ("library.browse", 0, "library.show_panel"), ("library.browse", 1, "library.open_map"),
        ("library.browse", 2, "library.new_board"),
        ("library.keep", 0, "library.backups"), ("library.keep", 1, "library.recently_removed"),
        ("library.repair", 0, "library.rebuild_index"), ("library.repair", 1, "library.locate_missing"),
        ("library.repair", 2, "library.rebuild_folders"),
    ):
        ui.menu("canvas", key, path="File/Library", group=group, order=order)

    QTimer.singleShot(0, safety.startup)
    return safety


__all__ = ["BackupsWindow", "RebuildDialog", "RecoveryDialog", "SafetyUi", "TrashWindow", "activate_backup_ui",
           "counts_text"]
