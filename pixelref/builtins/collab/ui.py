"""Shared boards UI: File > Collaborate, the Join prompt when opening a managed board, soft locks
on drags, the people block in the status bar and the messages people see."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QGuiApplication
from PySide6.QtWidgets import (QCheckBox, QColorDialog, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout,
                               QInputDialog, QLabel, QLineEdit, QMenu, QMessageBox, QPushButton, QSpinBox,
                               QVBoxLayout)

RENEW_MS = 2000  # renew holds this often while a drag goes on
START_TEXT = "○ Start sharing"  # the status-bar block while the board isn't shared and nothing is live


def activate_collab_ui(ui: Any) -> None:
    app = ui.app
    session = ui.session
    service = session.services.get("collab")
    settings = ui.settings

    def parent() -> Any:
        return app.main_window()

    def live() -> Any:
        return service.board()

    # ---- Messages ----------------------------------------------------------------------------------

    def wire(board: Any) -> None:
        board.noticed.connect(lambda text: ui.toast(text) if text else None)
        board.saved.connect(lambda who: ui.status(f"Saved by {who}"))
        board.saved.connect(lambda who: ui.toast(f"Saved by {who}"))
        board.hold_refused.connect(on_refused)
        board.manager_lost.connect(on_manager_lost)
        board.ended.connect(lambda reason: (ui.toast(f"Left the shared board: {reason}") if reason != "left"
                                            else None, app.actions.refresh_states()))
        board.changed.connect(app.actions.refresh_states)
        board.changed.connect(lambda: service.refresh_live())
        board.save_now = lambda: app.run_command("file.save")

    service.listeners.append(wire)
    if service.live is not None:
        wire(service.live)

    def on_manager_lost(name: str, may_take_over: bool) -> None:
        if may_take_over:
            ui.toast(f"{name} left: nobody saves this board now", duration_ms=15000,
                     actions=[("Become manager", become_manager)])
        else:
            ui.toast(f"{name} left: waiting for someone to become the manager", duration_ms=8000)

    # ---- Soft locks on drags -------------------------------------------------------------------------

    renew = QTimer()
    renew.setInterval(RENEW_MS)
    renew.timeout.connect(lambda: service.live.renew_hold() if service.live is not None else None)
    ui.track(renew.stop)

    def selected_ids() -> list[str]:
        scene = session.scene
        return [scene.nodes[n].id for n in session.selection.names if n in scene.nodes]

    def blocked(who: str) -> None:
        """Someone else holds what this drag moves: it snaps back when it ends."""
        renew.stop()
        ui.canvas.veto_interaction()
        ui.toast(f"{who} is moving this")

    def on_refused(peer_id: str) -> None:
        board = service.live
        who = board.peers.get(peer_id, {}).get("display", "Someone") if board is not None else "Someone"
        if board is not None:
            board.my_holds = []
        if ui.canvas.interacting:
            blocked(who)

    def try_hold() -> bool:
        board = service.live
        holder = board.hold(selected_ids())
        if holder is not None:
            blocked(holder["display"])
            return False
        return True

    def recheck() -> None:
        """A press on an unselected item selects it after the drag began: hold what it moves now."""
        board = service.live
        if board is None or not board.active or not ui.canvas.interacting or ui.canvas.vetoed:
            return
        if set(selected_ids()) != set(board.my_holds):
            try_hold()

    def on_interaction(event: str) -> None:
        board = service.live
        if board is None or not board.active:
            return
        if event == "begin":
            if try_hold():
                renew.start()
                QTimer.singleShot(0, recheck)
        else:
            renew.stop()
            board.release()

    ui.canvas.interaction_listeners.append(on_interaction)
    ui.track(lambda: ui.canvas.interaction_listeners.remove(on_interaction)
             if on_interaction in ui.canvas.interaction_listeners else None)

    # ---- Opening a board someone manages, and live boards nearby -----------------------------------------
    # All of it lives in the status-bar block (nothing pops up): "● dan-choi is on this board · Join",
    # "· 2 live nearby", and its menu.

    from .sessions import Scanner

    state: dict[str, Any] = {"pending_join": None, "nearby": [], "blocks": []}

    def same_file(a: Any, b: Any) -> bool:
        try:
            return Path(a).resolve() == Path(b).resolve()
        except OSError:
            return False

    def on_opened(event: Any) -> None:
        path = event.payload.get("path")
        if path:
            QTimer.singleShot(0, lambda: after_open(path))  # after the file plugin's own scene.opened work

    def after_open(path: str) -> None:
        if state["pending_join"] is not None and same_file(path, state["pending_join"]):
            state["pending_join"] = None  # chosen from the nearby list: join straight away
            if service.lock_for(path) is not None:
                service.read_only_copy(path)
                join_board(path)
                return
        outcome = service.opened(path, share=not os.environ.get("PIXELREF_DISABLE_AUTO_SHARE"))
        if outcome == "managing":
            ui.status("Sharing this board: others who open it join you, and your app saves it")
        elif outcome == "join":
            service.read_only_copy(path)  # until you join
        refresh_live()

    def join_board(path: Any) -> None:
        lock = service.lock_for(path)
        if lock is None:
            ui.toast("Nobody is working on that board any more")
            refresh_live()
            return
        who = lock.get("display") or (lock.get("manager") or {}).get("user") or "Someone"
        password = ""
        if lock.get("password"):
            password, ok = QInputDialog.getText(parent(), "Shared board", f"Password for {who}'s board:",
                                                QLineEdit.Password)
            if not ok:
                return
        ui.status(f"Joining {who}…")

        def done(ok: bool, reason: str) -> None:
            if ok:
                ui.toast(f"Joined {who}'s board")
            else:
                ui.toast(f"Couldn't reach {who}'s app ({reason}). Your copy stays read-only: "
                         "Save As keeps your changes.", duration_ms=8000)
            refresh_live()

        service.join_lock(str(path), password=password, done=done)

    def join_other(entry: dict[str, Any]) -> None:
        """Join a board from the nearby list: open it, then join."""
        files = session.services.get("files")
        if files is None:
            return
        live_board = service.live
        if live_board is not None and live_board.active and len(live_board.peers) > 1 and QMessageBox.question(
                parent(), "Join another board",
                f"Joining {entry['board'].name} closes this shared board for you. Join anyway?") != QMessageBox.Yes:
            return
        if not files.may_discard():
            return
        state["pending_join"] = entry["board"]
        if not files.open_path(str(entry["board"]), confirm=False):
            state["pending_join"] = None

    def folders() -> list[Path]:
        """Where to look for live boards: the folders of your recent files and the open board's."""
        found: list[Path] = []
        files = session.services.get("files")
        paths = list(files.recent_files()) if files is not None else []
        if session.scene_path is not None:
            paths.insert(0, str(session.scene_path))
        for entry in paths:
            folder = Path(entry).parent
            if folder not in found:
                found.append(folder)
        return found[:20]

    def show_nearby() -> bool:
        return bool(settings.value("show_nearby", True, type=bool))

    def nearby_boards() -> list[dict[str, Any]]:
        """Live boards found nearby, other than the open one. One with the same file name as the
        open board (a copy elsewhere: the usual mix-up) is marked and listed first."""
        if not show_nearby():
            return []
        current = session.scene_path
        found = []
        for entry in state["nearby"]:
            if current is not None and same_file(entry["board"], current):
                continue
            twin = current is not None and entry["board"].name.lower() == Path(current).name.lower()
            found.append(dict(entry, same_name=twin))
        found.sort(key=lambda e: not e["same_name"])
        return found

    def board_here() -> dict[str, Any] | None:
        """The open board, when someone else is working on it and you haven't joined."""
        live_board = service.live
        current = session.scene_path
        if current is None or (live_board is not None and live_board.active):
            return None
        lock = service.lock_for(current)
        if lock is None:
            return None
        manager = str(lock.get("display") or (lock.get("manager") or {}).get("user") or "Someone")
        return {"board": Path(current), "manager": manager,
                "people": [str(p) for p in lock.get("people") or [manager]],
                "password": bool(lock.get("password"))}

    def refresh_live() -> None:
        for refresh_block in state["blocks"]:
            refresh_block()

    def scanned(entries: list) -> None:
        state["nearby"] = entries
        refresh_live()

    scanner = Scanner(folders)
    scanner.found.connect(scanned)
    ui.track(scanner.stop)
    if not os.environ.get("PIXELREF_DISABLE_AUTO_SHARE"):
        QTimer.singleShot(1500, scanner.start)  # once the window is up
    service.scanner = scanner
    service.refresh_live = refresh_live

    ui.on("scene.opened", on_opened)
    ui.on("document.replaced", lambda e: refresh_live() if e.payload.get("reason") in ("new", "collab") else None)

    # ---- Dialogs ----------------------------------------------------------------------------------------

    def share_dialog() -> None:
        board = live()
        if board.active and not board.is_manager:
            QMessageBox.information(parent(), "Share code", "Only the manager's app has the share code.")
            return
        if not board.active:
            password, ok = QInputDialog.getText(
                parent(), "Share this board",
                "Optional password for people joining (leave empty for none):", QLineEdit.Password)
            if not ok:
                return
            try:
                service.share(password=password)
            except Exception as exc:  # noqa: BLE001
                QMessageBox.warning(parent(), "Couldn't share", str(exc))
                return
        dialog = QDialog(parent())
        dialog.setWindowTitle("Share code")
        layout = QVBoxLayout(dialog)
        layout.addWidget(QLabel("Others can join with this code (File ▸ Collaborate ▸ Join with Code…).\n"
                                "People who can open the board's file can simply open it instead."))
        code = QLineEdit(board.share_code())
        code.setReadOnly(True)
        code.setStyleSheet("font-family: monospace; font-size: 14pt;")
        layout.addWidget(code)
        row = QHBoxLayout()
        copy = QPushButton("Copy")
        copy.clicked.connect(lambda: QGuiApplication.clipboard().setText(code.text()))
        renew_code = QPushButton("New code")
        renew_code.setToolTip("Codes given out before stop working (people already on the board stay)")
        renew_code.clicked.connect(lambda: code.setText(board.new_share_code()))
        row.addWidget(copy)
        row.addWidget(renew_code)
        row.addStretch(1)
        layout.addLayout(row)
        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        dialog.exec()

    def start_sharing() -> None:
        """Share the open board in one click (the status bar's "Start sharing"): no password; the
        share code is a click away in the toast. *Share This Board…* asks for a password."""
        try:
            service.share()
        except Exception as exc:  # noqa: BLE001
            ui.toast(f"Couldn't share this board: {exc}", duration_ms=8000)
            return
        how = ("others who open it from its folder join you, or" if session.scene_path is not None
               else "it isn't saved yet, so others join")
        ui.toast(f"Sharing this board: {how} with the share code", duration_ms=8000,
                 actions=[("Share code…", share_dialog)])
        refresh_live()

    def join_dialog() -> None:
        if service.live is not None and service.live.active:
            QMessageBox.information(parent(), "Join", "Leave the shared board you are on first.")
            return
        if session.unsaved and QMessageBox.question(
                parent(), "Join a shared board",
                "Joining replaces the open board, which has unsaved changes. Join anyway?") != QMessageBox.Yes:
            return
        code, ok = QInputDialog.getText(parent(), "Join with code", "Share code (PXR-…):")
        if not ok or not code.strip():
            return
        password, ok = QInputDialog.getText(parent(), "Join with code", "Password (leave empty if none):",
                                            QLineEdit.Password)
        if not ok:
            return

        def done(success: bool, reason: str) -> None:
            if success:
                ui.toast("Joined the shared board")
            else:
                QMessageBox.warning(parent(), "Couldn't join", reason)

        try:
            where = service.join_code(code.strip(), password=password, done=done)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(parent(), "Couldn't join", str(exc))
            return
        ui.status(f"Joining {where}…")

    def leave() -> None:
        board = service.live
        if board is None or not board.active:
            return
        if board.is_manager and len(board.peers) > 1 and QMessageBox.question(
                parent(), "Stop sharing",
                "Others are on this board. If you leave, nobody saves it until someone becomes the "
                "manager. Leave anyway?") != QMessageBox.Yes:
            return
        service.leave()
        ui.status("Left the shared board")

    def become_manager() -> None:
        try:
            if session.run("collab.become_manager"):
                ui.toast("You are now the manager of this board")
            else:
                ui.toast("Someone else was quicker: they manage the board now")
        except Exception as exc:  # noqa: BLE001
            ui.toast(str(exc))

    def settings_dialog() -> None:
        dialog = QDialog(parent())
        dialog.setWindowTitle("Collaboration settings")
        form = QFormLayout(dialog)
        identity = live().identity
        name = QLineEdit(str(settings.value("display_name", "") or ""))
        name.setPlaceholderText(identity.user)
        form.addRow("Name others see:", name)
        form.addRow("Account:", QLabel(identity.account + ("  ✓ verified" if identity.verified else "")))
        color = {"value": str(settings.value("color", "") or live().color)}
        swatch = QPushButton()

        def paint() -> None:
            swatch.setStyleSheet(f"background:{color['value']}; min-width: 48px;")

        def pick() -> None:
            chosen = QColorDialog.getColor(QColor(color["value"]), dialog)
            if chosen.isValid():
                color["value"] = chosen.name()
                paint()

        paint()
        swatch.clicked.connect(pick)
        form.addRow("Your colour:", swatch)
        port = QSpinBox()
        port.setRange(0, 65535)
        port.setValue(int(settings.value("port", 47821) or 0))
        port.setToolTip("The port your app listens on while you manage a board (0: any free port)")
        form.addRow("Port:", port)
        share_opened = QCheckBox("Share boards I open (others who open them join me)")
        share_opened.setChecked(service.share_opened())
        form.addRow(share_opened)
        nearby = QCheckBox("Show live boards from my recent folders in the status bar")
        nearby.setChecked(show_nearby())
        form.addRow(nearby)
        strict = QCheckBox("Strict: only domain-verified accounts join; only the manager saves, "
                           "restores or deletes snapshots")
        strict.setChecked(bool(settings.value("strict", False, type=bool)))
        form.addRow(strict)
        allow = QLineEdit(str(settings.value("allow", "") or ""))
        allow.setPlaceholderText(r"Anyone may join  ·  or e.g. STUDIO\tom, STUDIO\ann")
        allow.setToolTip("Accounts allowed to join boards you manage (comma separated; empty: anyone "
                         "who has the board or a code)")
        form.addRow("Only these accounts:", allow)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)
        if dialog.exec() != QDialog.Accepted:
            return
        settings.setValue("display_name", name.text().strip())
        settings.setValue("color", color["value"])
        settings.setValue("port", port.value())
        settings.setValue("share_opened", share_opened.isChecked())
        settings.setValue("show_nearby", nearby.isChecked())
        settings.setValue("strict", strict.isChecked())
        settings.setValue("allow", allow.text().strip())
        board = live()
        board.display = name.text().strip() or identity.user
        board.color = color["value"]
        refresh_live()

    def shared() -> bool:
        return service.live is not None and service.live.active

    for name, fn in (("share_dialog", share_dialog), ("join_dialog", join_dialog), ("leave_board", leave),
                     ("become_manager_now", become_manager), ("settings_dialog", settings_dialog)):
        ui.command(name, fn, undoable=False)
    ui.action("collab.share_dialog", "collab.share_dialog", "Share Code…", icon="link", category="File",
              keywords="share collaborate live together lan network code invite",
              dynamic_text=lambda: "Share Code…" if shared() else "Share This Board…")
    ui.action("collab.join_dialog", "collab.join_dialog", "Join with Code…", category="File", icon="plus",
              keywords="join collaborate live together lan network code", enabled=lambda: not shared())
    ui.action("collab.leave_board", "collab.leave_board", "Leave Shared Board", category="File", icon="close",
              keywords="leave stop sharing collaborate", enabled=shared)
    ui.action("collab.become_manager_now", "collab.become_manager_now", "Become Manager", category="File", icon="flag",
              keywords="manager take over save shared board",
              enabled=lambda: service.live is not None and service.live.can_take_over())
    ui.action("collab.settings_dialog", "collab.settings_dialog", "Collaboration Settings…", category="File", icon="settings",
              keywords="collaborate name colour color port share settings")
    menu_path = "File/Collaborate"
    ui.place_submenu("canvas", menu_path, "file.collab", 0, icon="link")
    for order, key in enumerate(("collab.share_dialog", "collab.join_dialog", "collab.become_manager_now",
                                 "collab.leave_board", "collab.settings_dialog")):
        ui.menu("canvas", key, path=menu_path, group="collab", order=order)

    # ---- The people block in the status bar ------------------------------------------------------------

    def live_menu(owner: Any = None) -> Any:
        """The status-bar block's menu: this board (join, or the people on it), then live boards
        nearby, then sharing commands."""
        menu = QMenu(owner)
        board = service.live
        here = board_here()
        if here is not None:
            menu.addSection(f"{here['board'].name} is live")
            menu.addAction(f"Join {here['manager']}", lambda: join_board(here["board"]))
            for index, name in enumerate(here["people"][:12]):
                menu.addAction(("★ " if index == 0 else "   ") + name).setEnabled(False)
        elif board is not None and board.active and not board.orphaned:
            menu.addSection("On this board")
            for peer_id, peer in board.peers.items():
                label = f"{'★ ' if peer.get('manager') else ''}{peer['display']}"
                if peer_id == board.peer_id:
                    label += " (you)"
                if board.is_manager and peer_id != board.peer_id:
                    sub = menu.addMenu(label)
                    act = sub.addAction("Make manager")
                    act.setEnabled(bool(peer.get("can_manage")))
                    if not peer.get("can_manage"):
                        act.setToolTip("They joined with a code or can't write to the board's folder")
                    act.triggered.connect(lambda _=False, pid=peer_id: make_manager(pid))
                else:
                    menu.addAction(label).setEnabled(False)
        nearby = nearby_boards()
        if nearby:
            menu.addSection("Live boards nearby")
            for entry in nearby[:12]:
                people = entry["people"]
                text = f"{entry['board'].name}  ·  ★ {entry['manager']}"
                if len(people) > 1:
                    text += f" +{len(people) - 1}"
                if entry.get("same_name"):
                    text += "  (same name as yours)"
                sub = menu.addMenu(text)
                sub.setToolTip(str(entry["board"]))
                sub.addAction(str(entry["board"].parent)).setEnabled(False)
                sub.addAction("Join", lambda e=entry: join_other(e))
        if here is None and (board is None or not board.active):
            menu.addSeparator()
            menu.addAction("Start sharing this board", start_sharing)
        if board is not None and board.active:
            menu.addSeparator()
            if board.is_manager:
                menu.addAction("Share code…", share_dialog)
            menu.addAction("Leave", leave)
        return menu

    service.live_menu = live_menu

    def block_state() -> tuple[str, str, str]:
        """(text, tooltip, colour) of the status-bar block; empty text hides it."""
        board = service.live
        nearby = nearby_boards()
        more = f" · {len(nearby)} live nearby" if nearby else ""
        here = board_here()
        if here is not None:
            others = len(here["people"]) - 1
            who = here["manager"] + (f" +{others}" if others > 0 else "")
            return (f"● {who} on this board · Join{more}",
                    "Someone is working on this board. Your copy is read-only until you join.", "#e0b341")
        if board is not None and board.active:
            if board.orphaned:
                text = "● No manager: Become manager" if board.can_take_over() else "● Waiting for a manager"
                return text, "", "#e0b341"
            people = len(board.peers)
            manager = next((p["display"] for p in board.peers.values() if p.get("manager")), "?")
            role = "you manage it" if board.is_manager else f"★ {manager}"
            tip = "\n".join(f"{'★ ' if p.get('manager') else ''}{p['display']} ({p['identity'].get('user', '')})"
                            for p in board.peers.values())
            return f"● Shared · {people} {'person' if people == 1 else 'people'} · {role}{more}", tip, ""
        if nearby:
            count = len(nearby)
            return (f"● {count} live board{'s' if count != 1 else ''} nearby",
                    "Boards someone is working on in the folders of your recent files", "")
        return (START_TEXT, "Share this board on the local network: others join by opening it from its "
                            "folder, or with a share code. You manage it: your app saves it.", "#9aa0aa")

    def make_block(_app: Any, _output: str) -> Any:
        button = QPushButton("")
        button.setObjectName("collabBlock")
        button.setFlat(True)
        button.setFocusPolicy(Qt.NoFocus)
        button.setCursor(Qt.PointingHandCursor)
        shown: dict[str, Any] = {"state": None}

        def refresh() -> None:
            current = block_state()
            if current == shown["state"]:
                return  # nothing changed: leave the bar alone
            shown["state"] = current
            text, tip, colour = current
            if not text:
                button.hide()
            elif button.parentWidget() is not None:
                # Not before it is in the bar: a parentless widget shown is a window of its own
                # (it would flash up). The bar's layout shows it with the bar.
                button.show()
            button.setText(text)
            button.setToolTip(tip)
            button.setStyleSheet("QPushButton#collabBlock{border:none;padding:0 6px;%s}"
                                 "QPushButton#collabBlock:hover{text-decoration:underline;}"
                                 % (f"color:{colour};" if colour else ""))

        def clicked() -> None:
            board = service.live
            if board is not None and board.active and board.orphaned:
                if board.can_take_over():
                    become_manager()
                return
            if shown["state"] is not None and shown["state"][0] == START_TEXT:
                start_sharing()  # nothing else on offer: no menu in between
                return
            menu = live_menu(button)
            if not menu.isEmpty():
                menu.exec(button.mapToGlobal(button.rect().topLeft()))

        button.clicked.connect(clicked)
        state["blocks"].append(refresh)
        button.destroyed.connect(lambda *_: state["blocks"].remove(refresh) if refresh in state["blocks"] else None)
        refresh()
        return button

    def make_manager(peer_id: str) -> None:
        board = service.live
        try:
            board.make_manager(peer_id)
        except RuntimeError as exc:
            ui.toast(str(exc))

    ui.bar_block(make_block, order=85)

    from .presence import Presence

    Presence(ui, service)
