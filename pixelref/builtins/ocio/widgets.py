"""Qt pieces shared by the Colour panel, the viewer colour button and the EXR View section:
a searchable colour-space picker grouped by family, and the LUT file dialog."""

from __future__ import annotations

import os
from typing import Any, Iterable

from PySide6.QtCore import QStringListModel, Qt, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QComboBox, QCompleter, QFileDialog, QWidget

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
