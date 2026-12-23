"""Qt pieces shared by the Colour panel, the viewer colour button and the EXR View section:
a searchable colour-space picker grouped by family, and the LUT file dialog."""

from __future__ import annotations

import os
from typing import Any, Iterable

from PySide6.QtCore import QSize, QStringListModel, Qt, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QComboBox, QCompleter, QFileDialog, QToolButton, QWidget

from . import config as cfg

RECENT_LUTS = 8


class ColorSpaceCombo(QComboBox):
    """Colour spaces under their family headers; type to search (matches anywhere in the name).

    ``chosen(value)`` is emitted when you pick one (from the list, the search, or by typing a whole
    name); a search that matches nothing goes back to the value shown. Fill it with :meth:`fill`.
    """

    chosen = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setEditable(True)
        self.setInsertPolicy(QComboBox.NoInsert)
        self.setMaxVisibleItems(24)
        self.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.setMinimumContentsLength(12)
        self._value = ""
        self._names = QStringListModel(self)
        completer = QCompleter(self._names, self)
        completer.setCaseSensitivity(Qt.CaseInsensitive)
        completer.setFilterMode(Qt.MatchContains)
        completer.setCompletionMode(QCompleter.PopupCompletion)
        completer.activated[str].connect(self._pick_text)
        self.setCompleter(completer)
        self.lineEdit().setPlaceholderText("Search colour spaces…")
        self.activated.connect(self._pick_index)
        self.lineEdit().editingFinished.connect(lambda: self._pick_text(self.lineEdit().text()))

    # ---- Filling -------------------------------------------------------------------------------

    def fill(self, groups: dict[str, list[str]], current: str,
             first: Iterable[tuple[str, str]] = ()) -> None:
        """``first`` (value, label) entries, then each family's colour spaces under a header;
        ``current`` is shown (as "… (missing)" when the config doesn't have it)."""
        self.blockSignals(True)
        try:
            self.clear()
            labels: list[str] = []
            for value, label in first:
                self.addItem(label, value)
                labels.append(label)
            bold = QFont(self.font())
            bold.setBold(True)
            for family, names in groups.items():
                if len(groups) > 1:
                    self.addItem(family)
                    index = self.count() - 1
                    self.setItemData(index, None, Qt.UserRole)
                    self.setItemData(index, bold, Qt.FontRole)
                    item = self.model().item(index) if hasattr(self.model(), "item") else None
                    if item is not None:
                        item.setFlags(Qt.NoItemFlags)
                for name in names:
                    self.addItem(name, name)
                    labels.append(name)
            if current and self.findData(current) < 0:
                self.addItem(f"{current} (missing)", current)
            self._names.setStringList(labels)
        finally:
            self.blockSignals(False)
        self.set_value(current)

    def set_value(self, value: str) -> None:
        self._value = str(value or "")
        index = self.findData(self._value)
        self.blockSignals(True)
        try:
            self.setCurrentIndex(index)
            if index < 0:
                self.setEditText("")
            if self.lineEdit() is not None:
                self.lineEdit().setCursorPosition(0)  # show the start of a long name, not its end
        finally:
            self.blockSignals(False)

    def value(self) -> str:
        return self._value

    # ---- Picking -------------------------------------------------------------------------------

    def _pick_index(self, index: int) -> None:
        data = self.itemData(index) if index >= 0 else None
        if data is None:
            self.set_value(self._value)  # a family header, or nothing
            return
        data = str(data)
        changed = data != self._value
        self.set_value(data)
        if changed:
            self.chosen.emit(data)

    def _pick_text(self, text: str) -> None:
        text = str(text or "").strip()
        index = self.findText(text, Qt.MatchFixedString) if text else -1
        if index >= 0 and self.itemData(index) is not None:
            self._pick_index(index)
        else:
            self.set_value(self._value)


def fill_colorspaces(combo: ColorSpaceCombo, config: Any, current: str,
                     first: Iterable[tuple[str, str]] = ()) -> None:
    combo.fill(cfg.colorspaces_by_family(config) if config is not None else {}, current, first)


# ---- LUT files -------------------------------------------------------------------------------------


def recent_luts(prefs: Any) -> list[str]:
    """The LUT files opened last (most recent first), those still there."""
    stored = prefs.value("recent_luts", []) or []
    if isinstance(stored, str):
        stored = [stored]
    return [str(p) for p in stored if p and os.path.isfile(cfg.expand_path(str(p)))][:RECENT_LUTS]


def remember_lut(prefs: Any, path: str) -> None:
    paths = [path] + [p for p in recent_luts(prefs) if os.path.normcase(p) != os.path.normcase(path)]
    prefs.setValue("recent_luts", paths[:RECENT_LUTS])


def pick_lut_file(parent: QWidget | None, prefs: Any, current: str = "") -> str:
    """Ask for a LUT file (.cube and every format OCIO reads); remembered in the recent LUTs.
    Returns its path, or "" when cancelled."""
    start = ""
    for candidate in (cfg.expand_path(current), str(prefs.value("last_lut_dir", "") or "")):
        folder = candidate if os.path.isdir(candidate) else os.path.dirname(candidate)
        if candidate and os.path.isdir(folder):
            start = folder
            break
    path, _filter = QFileDialog.getOpenFileName(parent, "Open LUT", start, cfg.LUT_FILTER)
    if not path:
        return ""
    path = os.path.normpath(path)
    prefs.setValue("last_lut_dir", os.path.dirname(path))
    remember_lut(prefs, path)
    return path


# ---- Grades (CDL) ----------------------------------------------------------------------------------

CDL_FILTER = "CDL files (*.cdl *.cc *.ccc);;All files (*)"
GRADE_ROWS = (("slope", "Slope", 1.0, (0.0, 4.0)), ("offset", "Offset", 0.0, (-0.5, 0.5)),
              ("power", "Power", 1.0, (0.2, 4.0)))


class GradeRows:
    """The *Grade* rows of a form (slope, offset and power per channel, saturation, Import… and
    Reset) for one node at a time; each finished edit runs ``ocio.set_grade`` on it (one undo step).

    The rows are folded under a *Grade* title unless the node has a grade or the user opened them
    (remembered). They never fold by themselves while the same node is shown."""

    def __init__(self, ui: Any, form: Any, parent: QWidget, label: str = "Grade") -> None:
        from pixelref.plugin_api.ui import widgets as w

        self.ui = ui
        self.form = form
        self.name: str | None = None
        self.opened = False
        self.graded = False
        self._shown_for: str | None = None
        self.label = label
        self.fields: dict[str, list[Any]] = {}
        self.rows: list[QWidget] = []
        for key, text, default, soft in GRADE_ROWS:
            spins = []
            for channel in "RGB":
                spin = w.make_spin(parent, -100.0, 100.0, 0.01, default, soft)
                w.compact_spin(spin, 3, width=52)
                spin.setToolTip(f"{text} ({channel}): ASC CDL {key}")
                spin.committed.connect(lambda _v, k=key: self._commit(k))
                spins.append(spin)
            self.fields[key] = spins
            row = w.hrow(parent, *spins)
            form.addRow(text, row)
            self.rows.append(row)
        self.sat = w.make_spin(parent, 0.0, 100.0, 0.01, 1.0, (0.0, 2.0))
        w.compact_spin(self.sat, 3, width=52)
        self.sat.setToolTip("Saturation (ASC CDL): 0 grey, 1 unchanged")
        self.sat.committed.connect(lambda _v: self._commit("sat"))
        load = w.QPushButton("Import…", parent)
        load.setToolTip("Read the grade from a .cdl / .cc / .ccc file")
        load.clicked.connect(self._import)
        reset = w.QPushButton("Reset", parent)
        reset.setToolTip("Remove the grade")
        reset.clicked.connect(lambda: self._run("ocio.clear_grade"))
        row = w.hrow(parent, self.sat, None, load, reset)
        form.addRow("Saturation", row)
        self.rows.append(row)
        self.heading = QToolButton(parent)
        self.heading.setObjectName("foldToggle")
        self.heading.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.heading.setIconSize(QSize(12, 12))
        self.heading.setFocusPolicy(Qt.NoFocus)
        self.heading.setCursor(Qt.PointingHandCursor)
        self.heading.clicked.connect(self._toggle)
        form.insertRow(form.rowCount() - len(self.rows), self.heading)

    def show(self, name: str | None, value: Any) -> None:
        """Show ``value`` (a node's ``cdl`` attribute) for node ``name``; None hides the rows."""
        self.name = name
        found = cfg.cdl_from(value)
        newly_graded = found is not None and not self.graded
        self.graded = found is not None
        if name != self._shown_for:
            self._shown_for = name
            self.opened = self.graded or str(self.ui.settings.value("grade_open", "") or "") == "1"
        elif newly_graded:
            self.opened = True
        self._fold()
        grade = found or cfg.Cdl()
        for key, spins in self.fields.items():
            for spin, number in zip(spins, getattr(grade, key)):
                spin.write(number)
        self.sat.write(grade.sat)

    def _fold(self) -> None:
        from pixelref.plugin_api.ui import icon

        self.form.setRowVisible(self.heading, self.name is not None)
        for row in self.rows:
            self.form.setRowVisible(row, self.name is not None and self.opened)
        self.heading.setIcon(icon("chevron_down" if self.opened else "chevron_right", "#8a93a3"))
        self.heading.setText(self.label + (" (on)" if self.graded and not self.opened else ""))
        self.heading.setToolTip("Slope, offset, power and saturation (ASC CDL), or a grade from a file")

    def _toggle(self) -> None:
        self.opened = not self.opened
        if not self.graded:  # a graded image's opens anyway: folding it is for this one
            self.ui.settings.setValue("grade_open", "1" if self.opened else "0")
        self._fold()

    def _commit(self, key: str) -> None:
        if key == "sat":
            self._run("ocio.set_grade", sat=self.sat.read())
        else:
            self._run("ocio.set_grade", **{key: [spin.read() for spin in self.fields[key]]})

    def _import(self) -> None:
        if self.name is None:
            return
        prefs = self.ui.session.services.require("color").prefs
        start = str(prefs.value("last_cdl_dir", "") or "")
        path, _filter = QFileDialog.getOpenFileName(self.ui.app.main_window(), "Import CDL", start, CDL_FILTER)
        if path:
            prefs.setValue("last_cdl_dir", os.path.dirname(path))
            self._run("ocio.set_grade", file=os.path.normpath(path))

    def _run(self, command: str, **values: Any) -> None:
        if self.name is not None:
            self.ui.app.run_command(command, [self.name], **values)
