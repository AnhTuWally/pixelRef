"""The *Colour Rules* dialog: the board's rules, file-name patterns that pick an image's input
colour space and / or role (``ocio.set_rules``). Rules plugins contribute are listed after
the board's own, read-only."""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QDialog, QDialogButtonBox, QHBoxLayout, QHeaderView,
                               QLabel, QLineEdit, QPushButton, QTableWidget, QVBoxLayout, QWidget)

from . import config as cfg
from .widgets import ColorSpaceCombo, fill_colorspaces

ROLE_CHOICES = (("", "—"), (cfg.SCENE, "Scene"), (cfg.DISPLAY, "Display"))
HELP = ("Images whose file name matches a pattern get its input colour space and / or role, before the "
        "board's default input and the config's file rules (an image's own setting still wins). Patterns "
        "are globs: <b>*_logc4.*</b>, <b>*.dpx</b>; with a / they match the path: <b>plates/*</b>. "
        "The first matching rule wins.")


class RulesDialog(QDialog):
    """Edit the board's rules; :meth:`rules` is what OK applies."""

    def __init__(self, ui: Any, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.ui = ui
        self.api = ui.session.services.require("color")
        self.setWindowTitle("Colour Rules")
        self.resize(640, 360)
        layout = QVBoxLayout(self)
        intro = QLabel(HELP, self)
        intro.setWordWrap(True)
        intro.setTextFormat(Qt.RichText)
        layout.addWidget(intro)

        self.table = QTableWidget(0, 3, self)
        self.table.setHorizontalHeaderLabels(["Pattern", "Role", "Input colour space"])
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        layout.addWidget(self.table, 1)

        buttons = QHBoxLayout()
        for text, slot in (("Add", self.add), ("Remove", self.remove), ("Up", lambda: self.move(-1)),
                           ("Down", lambda: self.move(1))):
            button = QPushButton(text, self)
            button.clicked.connect(slot)
            buttons.addWidget(button)
        buttons.addStretch()
        layout.addLayout(buttons)

        self.contributed = QLabel(self)
        self.contributed.setObjectName("dimLabel")
        self.contributed.setWordWrap(True)
        layout.addWidget(self.contributed)

        box = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel, self)
        box.accepted.connect(self.accept)
        box.rejected.connect(self.reject)
        layout.addWidget(box)

        self.config = self.api.config()
        rules = self.api.rules()
        for rule in rules:
            if not rule.source:
                self.add(rule)
        others = [r for r in rules if r.source]
        self.contributed.setVisible(bool(others))
        self.contributed.setText("Then, from plugins (read-only): " + "; ".join(
            f"{r.pattern} → {', '.join(x for x in (r.role, r.colorspace) if x)} ({r.source})" for r in others))

    # ---- Rows ------------------------------------------------------------------------------------

    def add(self, rule: Any = None) -> int:
        """Add a row (``rule``: a :class:`cfg.Rule` to show, else an empty one); returns its index."""
        rule = rule if isinstance(rule, cfg.Rule) else cfg.Rule("")
        row = self.table.rowCount()
        self.table.insertRow(row)
        pattern = QLineEdit(rule.pattern, self.table)
        pattern.setPlaceholderText("*_logc4.*")
        self.table.setCellWidget(row, 0, pattern)
        role = QComboBox(self.table)
        for value, label in ROLE_CHOICES:
            role.addItem(label, value)
        role.setCurrentIndex(max(0, role.findData(rule.role)))
        self.table.setCellWidget(row, 1, role)
        space = ColorSpaceCombo(self.table)
        fill_colorspaces(space, self.config, rule.colorspace, (("", "—"),))
        self.table.setCellWidget(row, 2, space)
        self.table.selectRow(row)
        if not rule.pattern:
            pattern.setFocus()
        return row

    def remove(self) -> None:
        row = self.table.currentRow()
        if row >= 0:
            self.table.removeRow(row)

    def move(self, step: int) -> None:
        row = self.table.currentRow()
        other = row + step
        if row < 0 or not 0 <= other < self.table.rowCount():
            return
        rules = self.rules(keep_empty=True)
        rules[row], rules[other] = rules[other], rules[row]
        self.table.setRowCount(0)
        for entry in rules:
            self.add(cfg.Rule(entry["pattern"], entry.get("colorspace", ""), entry.get("role", "")))
        self.table.selectRow(other)

    def rules(self, keep_empty: bool = False) -> list[dict[str, str]]:
        """The rows as ``ocio.set_rules`` takes them (rows with no pattern, or neither a role nor a
        colour space, are left out unless ``keep_empty``)."""
        found = []
        for row in range(self.table.rowCount()):
            pattern = self.table.cellWidget(row, 0).text().strip()
            role = str(self.table.cellWidget(row, 1).currentData() or "")
            space = self.table.cellWidget(row, 2).value()
            if keep_empty or (pattern and (role or space)):
                found.append({k: v for k, v in (("pattern", pattern), ("colorspace", space), ("role", role))
                              if v or k == "pattern"})
        return found

    def apply(self) -> None:
        self.ui.app.run_command("ocio.set_rules", self.rules())


def context_text(variables: Any) -> str:
    """``SHOT=010, SEQ=ab`` for context variables."""
    return ", ".join(f"{k}={v}" for k, v in cfg.context_pairs(variables))


def parse_context(text: str) -> dict[str, str]:
    """Context variables from ``SHOT=010, SEQ=ab`` (commas or new lines). Raises ``ValueError``."""
    found: dict[str, str] = {}
    for part in str(text or "").replace("\n", ",").split(","):
        part = part.strip()
        if not part:
            continue
        name, sep, value = part.partition("=")
        name = name.strip().lstrip("$")
        if not sep or not name.isidentifier():
            raise ValueError(f"“{part}”: write NAME=value")
        found[name] = value.strip()
    return found


def edit_context(ui: Any) -> bool:
    """Ask for the board's context variables; returns whether they changed."""
    from PySide6.QtWidgets import QInputDialog, QMessageBox

    api = ui.session.services.require("color")
    current = context_text(api.settings().get("context", ""))
    text, ok = QInputDialog.getText(ui.app.main_window(), "Colour Context",
                                    "OCIO context variables, e.g. SHOT=010, SEQ=ab (LUT paths and the config "
                                    "can use $SHOT):", text=current)
    if not ok or text.strip() == current:
        return False
    try:
        variables = parse_context(text)
    except ValueError as exc:
        QMessageBox.warning(ui.app.main_window(), "Colour Context", str(exc))
        return False
    ui.app.run_command("ocio.set_context", variables)
    return True


def edit_rules(ui: Any) -> bool:
    """Show the dialog; OK applies the rules. Returns whether they were applied."""
    dialog = RulesDialog(ui, ui.app.main_window())
    if dialog.exec() != QDialog.Accepted:
        return False
    dialog.apply()
    return True
