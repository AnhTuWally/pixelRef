"""Batch: many sheets of one template, edited as a table and exported in one go."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QBrush, QColor, QGuiApplication, QKeySequence
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QDialog, QFileDialog, QHBoxLayout, QHeaderView, QLabel,
                               QLineEdit, QMessageBox, QProgressDialog, QPushButton, QTableWidget,
                               QTableWidgetItem, QVBoxLayout)

from pixelref.plugin_api import CommandError

from . import RENDER_AREA
from .sheets import FILE_KEY, LIST_SPLIT, SheetError, file_names, flatten_templates, plain, sheets_from_table

FORMATS = ((".png", "PNG"), (".jpg", "JPEG"), (".tif", "TIFF"), (".pxref", "PixelRef board (baked)"))
PATTERN_KEY = "templates/batch_pattern"
FORMAT_KEY = "templates/batch_format"
FOLDER_KEY = "templates/batch_folder"
KIND_HINTS = {"image": "an image file", "grid": "image files separated by ;", "text": "words",
              "file": "the file name of this sheet's render (optional)"}


def template_areas(ui: Any) -> list[str]:
    """The render areas holding fields (every render area, if none do), in board order."""
    scene = ui.session.scene
    hosts = {n for f in ui.run("templates.fields") for n in f["nodes"]}
    areas = [name for name, node in scene.nodes.items() if node.node_type == RENDER_AREA]
    used = [a for a in areas if any(a in scene.ancestors(h) for h in hosts if scene.has(h))]
    return used or areas


def export_batch(ui: Any, sheets: Any, folder: str, suffix: str = ".png", pattern: str = "",
                 base_dir: str | None = None,
                 progress: Callable[[int, int, str], bool] | None = None,
                 templates: list[str] | None = None) -> list[str]:
    """Render every sheet into ``folder``: each is filled from the samples up, its render areas
    exported, and the board left exactly as it was (nothing to undo). All sheets are checked first;
    a problem stops the batch before anything is written. ``progress(done, total, name)`` returning
    False stops it early. Returns the files written."""
    session, scene = ui.session, ui.session.scene
    problems = ui.run("templates.check_sheets", sheets, base_dir)
    for index, problem in enumerate(problems):
        if problem:
            raise CommandError(f"Sheet {index + 1}: {problem}")
    sheets = list(sheets)
    if not sheets:
        raise CommandError("No sheets to export")
    areas = template_areas(ui)
    if not areas:
        raise CommandError("This board has no render area to export")
    if templates:  # only these (by render area title, or node name)
        titles = {str(scene.get_node(a).attrs.get("title", "") or a): a for a in areas}
        chosen = []
        for name in templates:
            area = titles.get(name) or (name if name in areas else None)
            if area is None:
                raise CommandError(f"No template called {name!r} (this board has: {', '.join(titles)})")
            chosen.append(area)
        areas = [a for a in areas if a in chosen]
    kinds = [{"name": f["name"], "kind": f["kind"]} for f in ui.run("templates.fields")]
    # One template: sheets are named after it; several: each file says which template it is.
    title = (str(scene.get_node(areas[0]).attrs.get("title", "")) or "Sheet") if len(areas) == 1 else "Sheet"
    names = file_names(sheets, pattern, kinds, title)
    directory = Path(folder)
    directory.mkdir(parents=True, exist_ok=True)
    suffix = suffix if suffix.startswith(".") else "." + suffix
    written: list[str] = []
    session.undo.begin("Batch export")
    try:
        for index, (sheet, name) in enumerate(zip(sheets, names)):
            if progress is not None and not progress(index, len(sheets), name):
                break
            ui.run("templates.reset")
            ui.run("templates.fill", sheet, base_dir)
            # Commands run inside this one don't sync the canvas when they end: do it now.
            ui.canvas.refresh()
            ui.canvas.flush_pending()
            for area in areas:
                label = str(scene.get_node(area).attrs.get("title", "")) or area
                target = directory / (f"{name}{suffix}" if len(areas) == 1 else f"{name} - {label}{suffix}")
                ui.run("render_area.export_to", area, str(target))
                written.append(str(target))
    finally:
        session.undo.cancel()  # the board as it was, with no undo step
    if progress is not None:
        progress(len(sheets), len(sheets), "")
    return written


def display(value: Any, kind: str) -> str:
    """How a sheet's value shows in a table cell."""
    if value is None:
        return ""
    if kind == "grid":
        items = value.get("items", []) if isinstance(value, dict) else value
        return "; ".join(str(i.get("image", "")) if isinstance(i, dict) else str(i) for i in items)
    if kind == "image" and isinstance(value, dict):
        return str(value.get("image", ""))
    return str(value)


class SheetTable(QTableWidget):
    """The sheets: a row each, a column per field. Paste rows from a spreadsheet (with or without
    their header row), drop image files on a cell."""

    def __init__(self, dialog: "BatchDialog") -> None:
        super().__init__(0, 0, dialog)
        self.dialog = dialog
        self.setAcceptDrops(True)
        self.viewport().setAcceptDrops(True)
        self.setDragDropMode(QAbstractItemView.DropOnly)
        self.setSelectionBehavior(QAbstractItemView.SelectItems)
        self.setTextElideMode(Qt.ElideLeft)  # paths: the file name is the part worth seeing
        self.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        self.horizontalHeader().setStretchLastSection(True)
        self.setWordWrap(False)

    def keyPressEvent(self, event: Any) -> None:  # noqa: N802
        if event.matches(QKeySequence.Paste):
            self.dialog.paste(QGuiApplication.clipboard().text())
            return
        if event.key() in (Qt.Key_Delete, Qt.Key_Backspace) and not self.state() == QAbstractItemView.EditingState:
            for item in self.selectedItems():
                item.setText("")
            return
        super().keyPressEvent(event)

    def dragEnterEvent(self, event: Any) -> None:  # noqa: N802
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dragMoveEvent(self, event: Any) -> None:  # noqa: N802
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event: Any) -> None:  # noqa: N802
        paths = [u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile()]
        index = self.indexAt(event.position().toPoint())
        if paths:
            event.acceptProposedAction()
            self.dialog.drop_files(index.row(), index.column(), paths)


class BatchDialog(QDialog):
    """Batch Export: the template's sheets as a table, then Export All."""

    def __init__(self, ui: Any) -> None:
        super().__init__(ui.app.main_window())
        self.ui = ui
        self.setWindowTitle("Batch Export")
        self.resize(900, 520)
        self.base_dir: str | None = None
        self.fields = [{"name": f["name"], "kind": f["kind"]} for f in ui.run("templates.fields")]
        self.columns = [{"name": "File name", "key": FILE_KEY, "kind": "file"}] + [
            {"name": f["name"], "key": f["name"], "kind": f["kind"]} for f in self.fields]
        layout = QVBoxLayout(self)
        intro = QLabel("One row per sheet. Type, paste rows from a spreadsheet, drop images on cells, or "
                       "<b>Fill from Folder…</b> (a folder per sheet). Empty cells keep the template's sample.")
        intro.setWordWrap(True)
        layout.addWidget(intro)
        tools = QHBoxLayout()
        for text, slot, tip in (
                ("Add Sheet", self.add_row, "Add an empty row"),
                ("Remove", self.remove_rows, "Remove the selected rows"),
                ("Fill from Folder…", self.from_folder,
                 "A sheet per subfolder; images go to the field their file name starts with"),
                ("Load…", self.load, "Sheets from a JSON, CSV or TSV file"),
                ("Save…", self.save, "Save these sheets as JSON (to export again later, or from a script)"),
                ("Show on Board", self.show_row, "Fill the board with the selected sheet")):
            button = QPushButton(text, self)
            button.setToolTip(tip)
            button.clicked.connect(lambda _c=False, s=slot: s())
            tools.addWidget(button)
        tools.addStretch(1)
        layout.addLayout(tools)
        self.table = SheetTable(self)
        self.table.setColumnCount(len(self.columns))
        for column, info in enumerate(self.columns):
            header = QTableWidgetItem(info["name"])
            header.setToolTip(f"{info['name']}: {KIND_HINTS[info['kind']]}")
            self.table.setHorizontalHeaderItem(column, header)
            self.table.setColumnWidth(column, 200 if info["kind"] in ("image", "grid") else 140)
        self.table.itemChanged.connect(lambda _i: self._changed())
        layout.addWidget(self.table, 1)
        self.problem = QLabel(self)
        self.problem.setWordWrap(True)
        self.problem.setStyleSheet("color: #e0603c;")
        layout.addWidget(self.problem)
        bottom = QHBoxLayout()
        bottom.addWidget(QLabel("Name files", self))
        self.pattern = QLineEdit(str(ui.settings.value(PATTERN_KEY, "") or ""), self)
        texts = [f["name"] for f in self.fields if f["kind"] == "text"]
        example = " ".join("{{" + t + "}}" for t in texts[:2]) or "Sheet {{#}}"
        self.pattern.setPlaceholderText(f"e.g. {example}  (used when File name is empty)")
        self.pattern.setToolTip("{{Field}} puts in a sheet's words, {{#}} its number")
        bottom.addWidget(self.pattern, 1)
        self.format = QComboBox(self)
        for suffix, label in FORMATS:
            self.format.addItem(label, suffix)
        self.format.setCurrentIndex(max(0, self.format.findData(ui.settings.value(FORMAT_KEY, ".png"))))
        bottom.addWidget(self.format)
        self.export_button = QPushButton("Export All…", self)
        self.export_button.setDefault(True)
        self.export_button.clicked.connect(self.export_all)
        bottom.addWidget(self.export_button)
        close = QPushButton("Close", self)
        close.clicked.connect(self.close)
        bottom.addWidget(close)
        layout.addLayout(bottom)
        self._check_timer = QTimer(self)
        self._check_timer.setSingleShot(True)
        self._check_timer.setInterval(300)
        self._check_timer.timeout.connect(self.check)

    # ---- Rows ↔ sheets ---------------------------------------------------------------------------

    def _column_for(self, key: str) -> int:
        """The column of a key, adding one for a template's own field ("contact_sheet_v.front")."""
        for index, info in enumerate(self.columns):
            if info["key"] == key:
                return index
        field = key.rsplit(".", 1)[-1]
        kind = next((f["kind"] for f in self.fields if f["name"] == field), "text")
        self.columns.append({"name": key, "key": key, "kind": kind})
        column = len(self.columns) - 1
        self.table.setColumnCount(len(self.columns))
        header = QTableWidgetItem(key)
        header.setToolTip(f"{key}: only for the template {key.rsplit('.', 1)[0]!r} (wins over {field})")
        self.table.setHorizontalHeaderItem(column, header)
        self.table.setColumnWidth(column, 200 if kind in ("image", "grid") else 140)
        return column

    def set_sheets(self, sheets: list[dict[str, Any]], append: bool = False) -> None:
        self.table.blockSignals(True)
        if not append:
            self.table.setRowCount(0)
        known = {f["name"] for f in self.fields} | {FILE_KEY}
        for sheet in sheets:
            sheet = flatten_templates(sheet)
            for key in sheet:
                if key not in known and "." in key:
                    self._column_for(key)
        for sheet in sheets:
            sheet = flatten_templates(sheet)
            row = self.table.rowCount()
            self.table.insertRow(row)
            for column, info in enumerate(self.columns):
                value = sheet.get(info["key"])
                item = QTableWidgetItem(display(value, info["kind"]))
                if value is not None and not isinstance(value, str):
                    item.setData(Qt.UserRole, value)  # keeps per-image settings the cell can't show
                if info["kind"] in ("image", "grid") and item.text():
                    item.setToolTip(item.text().replace("; ", "\n"))
                if column == 0:  # what the table has no column for (defaults) rides along with the row
                    extras = {k: v for k, v in sheet.items() if not any(c["key"] == k for c in self.columns)}
                    item.setData(Qt.UserRole + 1, extras or None)
                self.table.setItem(row, column, item)
        self.table.blockSignals(False)
        self._changed()

    def sheets(self) -> list[dict[str, Any]]:
        out = []
        for row in range(self.table.rowCount()):
            first = self.table.item(row, 0)
            sheet: dict[str, Any] = dict((first.data(Qt.UserRole + 1) if first is not None else None) or {})
            for column, info in enumerate(self.columns):
                item = self.table.item(row, column)
                text = item.text().strip() if item is not None else ""
                if not text:
                    continue
                original = item.data(Qt.UserRole)
                if original is not None and display(original, info["kind"]) == text:
                    sheet[info["key"]] = original
                elif info["kind"] == "grid":
                    sheet[info["key"]] = [p for p in LIST_SPLIT.split(text) if p]
                else:
                    sheet[info["key"]] = text
            out.append(sheet)
        return out

    def _changed(self) -> None:
        self._check_timer.start()

    def check(self) -> list[str | None]:
        """Mark the rows with a problem (their number turns red, the message is its tooltip)."""
        try:
            problems = self.ui.run("templates.check_sheets", self.sheets(), self.base_dir)
        except CommandError as exc:
            self.problem.setText(str(exc))
            return [str(exc)]
        first = None
        for row, problem in enumerate(problems):
            header = QTableWidgetItem(f"{row + 1} ⚠" if problem else str(row + 1))
            header.setToolTip(problem or "")
            if problem:
                header.setForeground(QBrush(QColor(224, 96, 60)))
                first = first or f"Sheet {row + 1}: {problem}"
            self.table.setVerticalHeaderItem(row, header)
        self.problem.setText(first or "")
        self.export_button.setEnabled(bool(problems) and first is None)
        return problems

    # ---- Editing ---------------------------------------------------------------------------------

    def add_row(self) -> None:
        self.set_sheets([{}], append=True)
        self.table.setCurrentCell(self.table.rowCount() - 1, 0)

    def remove_rows(self) -> None:
        rows = sorted({i.row() for i in self.table.selectedIndexes()}, reverse=True)
        for row in rows:
            self.table.removeRow(row)
        self._changed()

    def paste(self, text: str) -> None:
        """Rows from a spreadsheet: with a header row naming fields, they're added as sheets;
        without, the cells go in from the current cell on."""
        lines = [line for line in text.splitlines() if line.strip()]
        if not lines:
            return
        known = {plain(c["name"]) for c in self.columns} | {"file", "filename"}
        heads = [h.strip() for h in lines[0].split("\t")]

        def is_header(head: str) -> bool:
            return plain(head) in known or ("." in head and plain(head.rsplit(".", 1)[1]) in known)

        if any(heads) and all(is_header(h) for h in heads if plain(h)):
            try:
                self.set_sheets(sheets_from_table(text, self.fields), append=True)
            except SheetError as exc:
                self.problem.setText(str(exc))
            return
        start_row = max(0, self.table.currentRow())
        start_col = max(0, self.table.currentColumn())
        self.table.blockSignals(True)
        for r, line in enumerate(lines):
            row = start_row + r
            while row >= self.table.rowCount():
                self.table.blockSignals(False)
                self.set_sheets([{}], append=True)
                self.table.blockSignals(True)
            for c, cell in enumerate(line.split("\t")):
                column = start_col + c
                if column < self.table.columnCount():
                    self.table.setItem(row, column, QTableWidgetItem(cell.strip()))
        self.table.blockSignals(False)
        self._changed()

    def drop_files(self, row: int, column: int, paths: list[str]) -> None:
        if row < 0 or column < 0:
            return
        kind = self.columns[column]["kind"]
        item = self.table.item(row, column) or QTableWidgetItem()
        if kind == "grid":
            from .ui import image_files  # noqa: PLC0415 (Qt module; fine here)
            current = [p for p in LIST_SPLIT.split(item.text().strip()) if p]
            item.setText("; ".join(current + image_files(paths)))
        elif kind == "image":
            item.setText(paths[0])
        else:
            return
        item.setData(Qt.UserRole, None)
        self.table.setItem(row, column, item)

    # ---- Files -----------------------------------------------------------------------------------

    def _ask_replace(self) -> bool | None:
        """True: replace the rows, False: add to them, None: cancelled."""
        if not self.table.rowCount():
            return True
        box = QMessageBox(QMessageBox.Question, "Batch Export", "Replace the sheets in the table, or add to them?",
                          parent=self)
        replace = box.addButton("Replace", QMessageBox.AcceptRole)
        add = box.addButton("Add", QMessageBox.AcceptRole)
        box.addButton(QMessageBox.Cancel)
        box.exec()
        return True if box.clickedButton() is replace else False if box.clickedButton() is add else None

    def from_folder(self, folder: str | None = None) -> None:
        if folder is None:
            folder = QFileDialog.getExistingDirectory(self, "Fill from Folder (a folder per sheet)", "")
            if not folder:
                return
        try:
            sheets = self.ui.run("templates.folder_sheets", folder)
        except CommandError as exc:
            self.problem.setText(str(exc))
            return
        replace = self._ask_replace() if self.isVisible() else True
        if replace is not None:
            self.set_sheets(sheets, append=not replace)

    def load(self, path: str | None = None) -> None:
        if path is None:
            path, _ = QFileDialog.getOpenFileName(self, "Load Sheets", "",
                                                  "Sheets (*.json *.csv *.tsv *.txt *.png);;All files (*)")
            if not path:
                return
        try:
            sheets = self.ui.run("templates.read_sheets", path)
        except CommandError as exc:
            self.problem.setText(str(exc))
            return
        replace = self._ask_replace() if self.isVisible() else True
        if replace is not None:
            self.set_sheets(sheets, append=not replace)

    def save(self, path: str | None = None) -> None:
        if path is None:
            path, _ = QFileDialog.getSaveFileName(self, "Save Sheets", "sheets.json", "JSON (*.json)")
            if not path:
                return
        self.ui.run("templates.save_sheets", self.sheets(), path)

    def show_row(self) -> None:
        row = self.table.currentRow()
        if row < 0:
            self.problem.setText("Select a sheet to show")
            return
        sheet = self.sheets()[row]
        try:
            with self.ui.session.undo.chunk("Show sheet"):
                self.ui.run("templates.reset")
                self.ui.run("templates.fill", sheet, self.base_dir)
        except CommandError as exc:
            self.problem.setText(f"Sheet {row + 1}: {exc}")

    # ---- Export ----------------------------------------------------------------------------------

    def export_all(self, folder: str | None = None) -> list[str]:
        if any(self.check()):
            return []
        if folder is None:
            start = str(self.ui.settings.value(FOLDER_KEY, "") or "")
            folder = QFileDialog.getExistingDirectory(self, "Export the Sheets To", start)
            if not folder:
                return []
        suffix = self.format.currentData()
        pattern = self.pattern.text().strip()
        self.ui.settings.setValue(FOLDER_KEY, folder)
        self.ui.settings.setValue(FORMAT_KEY, suffix)
        self.ui.settings.setValue(PATTERN_KEY, pattern)
        sheets = self.sheets()
        dialog = QProgressDialog("Exporting…", "Stop", 0, len(sheets), self)
        dialog.setWindowModality(Qt.WindowModal)
        dialog.setMinimumDuration(400)

        def progress(done: int, total: int, name: str) -> bool:
            dialog.setValue(done)
            dialog.setLabelText(f"Sheet {done + 1} of {total}: {name}" if name else "Done")
            QGuiApplication.processEvents()
            return not dialog.wasCanceled()

        try:
            written = self.ui.run("templates.export_batch", sheets, folder, suffix, pattern, self.base_dir, progress)
        except CommandError as exc:
            self.problem.setText(str(exc))
            return []
        finally:
            dialog.close()
        what = "board" if suffix == ".pxref" else "render"
        self.ui.status(f"Exported {len(written)} {what}{'s' if len(written) != 1 else ''} to {folder}")
        self.problem.setText("")
        return written
