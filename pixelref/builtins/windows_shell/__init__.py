"""Windows Integration: open .pxRef files with pixelRef, Start menu and desktop shortcuts.

The work is done by ``pixelref.core.winshell`` (shared with the installer's ``pixelref-cli shell
register``). This plugin offers it once on the first standalone launch, shows Help → Windows
Integration… to change or remove it, and quietly follows a registered copy that was moved."""

from __future__ import annotations

import sys
from typing import Any

from pixelref.core import paths, winshell

ASKED_SETTING = "integration_asked"
HINT_HIDDEN_SETTING = "hint_hidden"
HINT_TEXT = "Set up pixelRef for Windows…"
HINT_TOOLTIP = "Open .pxRef files with a double-click, and find pixelRef in the Start menu"
OFFER_DELAY_MS = 2500
PIN_HINT = ("To pin pixelRef to the taskbar: open Start, type pixelRef, right-click it and choose "
            "Pin to taskbar (Windows doesn't let apps pin themselves).")


def _availability() -> str:
    """Why integration can't be set up from this copy ("" when it can)."""
    if sys.platform != "win32":
        return "Windows integration is only available on Windows."
    if winshell.current_exe() is None:
        return "Windows integration is set up from the standalone pixelRef.exe, not when running from source."
    if paths.portable() is not None:
        return ("This is a portable copy: it doesn't change Windows by itself. You can still set it up "
                "here if this is the copy you want .pxRef files to open with.")
    return ""


def activate_ui(ui: Any) -> None:
    if sys.platform != "win32":
        return
    from PySide6.QtCore import Qt, QTimer
    from PySide6.QtWidgets import (QCheckBox, QDialog, QDialogButtonBox, QLabel, QMessageBox, QPushButton,
                                   QVBoxLayout)

    app = ui.app
    held: dict[str, Any] = {}

    def apply(start_menu: bool, desktop: bool, parent: Any) -> bool:
        exe = winshell.current_exe()
        if exe is None:
            return False
        try:
            state = winshell.register(exe, start_menu=start_menu, desktop=desktop)
        except OSError as exc:
            QMessageBox.warning(parent, "pixelRef — Windows Integration",
                                f"pixelRef was set up, with problems:\n\n{exc}")
            return False
        ui.status(state.describe().split("\n")[0])
        refresh_start_panels()
        return True

    def refresh_start_panels() -> None:
        """The empty-board card's setup hint comes and goes with the state."""
        start = ui.service("start_panel")
        for panel in (start.panels.values() if start is not None else ()):
            if not panel.isHidden():
                panel.reload()

    def hint() -> str:
        """The quiet line on the empty-board card: shown while this standalone, non-portable copy
        isn't set up, until it's set up or the user hides it."""
        if (winshell.current_exe() is None or paths.portable() is not None
                or ui.settings.value(HINT_HIDDEN_SETTING, False, type=bool)):
            return ""
        return "" if winshell.status().registered else HINT_TEXT

    def hide_hint() -> None:
        ui.settings.setValue(HINT_HIDDEN_SETTING, True)
        ui.toast("Hidden. Help → Windows Integration… sets pixelRef up any time.")
        refresh_start_panels()

    def remove(dialog: Any) -> None:
        winshell.unregister()
        ui.status("Removed pixelRef's file association and shortcuts.")
        refresh_start_panels()
        dialog.close()

    def build_dialog(first_run: bool) -> QDialog:
        dialog = QDialog(app.main_window())
        dialog.setWindowTitle("pixelRef — Set up for Windows" if first_run else "pixelRef — Windows Integration")
        dialog.setStyleSheet(app.stylesheet)
        layout = QVBoxLayout(dialog)
        state = winshell.status()
        why = _availability()
        intro = QLabel(dialog)
        intro.setWordWrap(True)
        intro.setText("Make pixelRef easy to reach? This only changes settings for your Windows account "
                      "and can be undone any time from Help → Windows Integration…." if first_run
                      else state.describe())
        layout.addWidget(intro)
        assoc = QCheckBox("Open .pxRef files with pixelRef (double-click in Explorer)", dialog)
        assoc.setChecked(True)
        assoc.setEnabled(False)  # the association is what setting up means; the shortcuts are optional
        start_menu = QCheckBox("Add to the Start menu (searchable, and pinnable to the taskbar)", dialog)
        start_menu.setChecked(state.start_menu if state.registered else True)
        desktop = QCheckBox("Add a desktop shortcut", dialog)
        desktop.setChecked(state.desktop if state.registered else True)
        for box in (assoc, start_menu, desktop):
            layout.addWidget(box)
        hint = QLabel(PIN_HINT, dialog)
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #9a9a9a;")
        layout.addWidget(hint)
        if why:
            note = QLabel(why, dialog)
            note.setWordWrap(True)
            layout.addWidget(note)
        buttons = QDialogButtonBox(dialog)
        can_register = winshell.current_exe() is not None
        setup = buttons.addButton("Set Up" if not state.registered or not state.current else "Update",
                                  QDialogButtonBox.AcceptRole)
        setup.setEnabled(can_register)
        if first_run:
            buttons.addButton("Not Now", QDialogButtonBox.RejectRole)
        else:
            remove = QPushButton("Remove", dialog)
            remove.setEnabled(state.registered)
            buttons.addButton(remove, QDialogButtonBox.DestructiveRole)
            remove.clicked.connect(lambda: remove(dialog))
            buttons.addButton(QDialogButtonBox.Close)
        buttons.rejected.connect(dialog.close)
        setup.clicked.connect(lambda: apply(start_menu.isChecked(), desktop.isChecked(), dialog) and dialog.close())
        layout.addWidget(buttons)
        dialog.setAttribute(Qt.WA_DeleteOnClose)
        return dialog

    def show_settings() -> None:
        """Help → Windows Integration…: see, change or remove the .pxRef association and shortcuts."""
        dialog = build_dialog(first_run=False)
        dialog.show()
        held["dialog"] = dialog

    def offer() -> bool:
        """The once-ever first-launch offer (standalone, not portable, not set up yet)."""
        if _availability() or ui.settings.value(ASKED_SETTING, False, type=bool):
            return False
        ui.settings.setValue(ASKED_SETTING, True)  # first: whatever happens, it's asked once
        if winshell.status().registered:  # the installer (or another copy) already did it
            return False
        dialog = build_dialog(first_run=True)
        dialog.show()
        held["dialog"] = dialog
        return True

    def startup() -> None:
        if paths.portable() is None:
            winshell.refresh_if_moved()
        offer()

    ui.provide_service("windows_shell", type("WindowsShell", (), {
        "hint": staticmethod(hint), "hint_tooltip": staticmethod(lambda: HINT_TOOLTIP),
        "hide_hint": staticmethod(hide_hint), "show_settings": staticmethod(show_settings),
    })())
    ui.command("settings", show_settings, undoable=False, echo=False)
    ui.command("status", lambda: winshell.status().describe(), undoable=False, echo=False)
    ui.action("windows_shell.settings", "windows_shell.settings", "Windows Integration…",
              keywords="windows file association default app open with pxref start menu desktop shortcut "
                       "taskbar pin search install",
              category="Preferences", icon="settings")
    ui.menu("canvas", "windows_shell.settings", path="Help", group="help.about", order=1.7)
    if winshell.current_exe() is not None:
        QTimer.singleShot(OFFER_DELAY_MS, startup)
