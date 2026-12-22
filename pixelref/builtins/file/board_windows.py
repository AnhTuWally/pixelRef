"""Several pixelRef windows working as one: this window's side of ``windows.WindowRegistry``.

It keeps this window's record up to date, tells the lists when another window's boards change,
moves boards between windows, brings the windows of the last session back, and takes over when the
window that owns the saved workspace is closed.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any

from PySide6.QtCore import QFileSystemWatcher, QRect, Qt, QTimer
from PySide6.QtGui import QGuiApplication

from pixelref.ui import single_instance

from . import panel
from . import recovery_store as rs
from . import workspace as ws
from .windows import WindowRegistry

POLL_MS = 3000   # how often to look for a window that crashed (its file doesn't change)
SETTLE_MS = 60   # several files change at once when boards move: look once
CASCADE = 48     # how far a new window is placed from the one it came from


class BoardWindows:
    """``boards`` is the file plugin's side: what is open here, and how to open and close it."""

    def __init__(self, ui: Any, recovery: Any, boards: Any) -> None:
        self.ui = ui
        self.app = ui.app
        self.recovery = recovery
        self.boards = boards
        self.registry = WindowRegistry(recovery.recovery_dir() / "windows", recovery.token,
                                       lambda pid, token: recovery.store.alive(pid, token))
        self.running = False
        self.settled = False  # startup is over: a window that disappears from now on has crashed
        self.quitting = False
        self.given: dict[str, Any] | None = None  # the record this window was started to show
        self.listener: Any = None
        self.watcher: QFileSystemWatcher | None = None
        self.seen: str = ""
        self.settle = QTimer()
        self.settle.setSingleShot(True)
        self.settle.setInterval(SETTLE_MS)
        self.settle.timeout.connect(self.check)
        self.poll = QTimer()
        self.poll.setInterval(POLL_MS)
        self.poll.timeout.connect(self.check)
        self.soon = QTimer()  # the unsaved mark can flip on every keystroke
        self.soon.setSingleShot(True)
        self.soon.setInterval(150)
        self.soon.timeout.connect(self.publish)
        ui.on("revision.changed", lambda _e: self.running and self.soon.start())
        qapp = QGuiApplication.instance()
        qapp.focusWindowChanged.connect(self._focus_changed)
        self._disconnect_focus = lambda: qapp.focusWindowChanged.disconnect(self._focus_changed)
        self.active = False

    @property
    def id(self) -> str:
        return self.registry.id

    # ---- Life ---------------------------------------------------------------------------------

    def start(self) -> None:
        """Show this window to the others (once the startup restore begins)."""
        if self.running:
            return
        record = self.registry.read(self.registry.id)
        if record is not None and record["boards"]:
            self.given = record
        self.listener = self.registry.listen(self._message)
        if self.listener is None:
            logging.getLogger(__name__).warning("This window can't be reached by other pixelRef windows")
        self.running = True
        folder = self.registry.folder
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError:
            return
        self.watcher = QFileSystemWatcher([str(folder)])
        self.watcher.directoryChanged.connect(lambda _p: self.settle.start())
        self.poll.start()
        if self.boards.owner():
            self._reserve()

    def dispose(self) -> None:
        self.leave(keep_record=self.quitting)
        self._disconnect_focus()

    def leave(self, keep_record: bool = False) -> None:
        """This window closes. ``keep_record``: the next launch brings it back from its record."""
        if not self.running:
            return
        if keep_record and not self.quitting:
            self.quitting = True
            self.publish()
        self.running = False
        for timer in (self.settle, self.poll, self.soon):
            timer.stop()
        if self.watcher is not None:
            self.watcher.deleteLater()
        if self.listener is not None:
            self.registry.stop_listening(self.listener)
        if not keep_record:
            self.registry.remove()

    # ---- This window's record -----------------------------------------------------------------

    def placement(self) -> dict[str, Any]:
        window = self.app.main_window()
        if window is None:
            return {}
        maximized = bool(window.windowState() & Qt.WindowMaximized)
        rect = window.normalGeometry() if maximized else window.geometry()
        return {"geometry": [rect.x(), rect.y(), rect.width(), rect.height()], "maximized": maximized}

    def publish(self) -> bool:
        if not self.running:
            return False
        boards = [{key: b[key] for key in ("path", "name", "unsaved", "used", "camera")} for b in self.boards.open()]
        return self.registry.publish(boards=boards, active=self.boards.current(), main=self.boards.owned(),
                                     quit=self.quitting, used=max((b["used"] for b in boards), default=0),
                                     **self.placement())

    def _focus_changed(self, window: Any) -> None:
        active = window is not None
        if active and not self.active and self.running:
            self.boards.mark_used()  # this window's board is the last one used, across windows
            self.publish()
        self.active = active

    def place(self, geometry: Any, maximized: bool = False) -> None:
        """Put this window where it was, unless that is on a screen that isn't there any more."""
        window = self.app.main_window()
        if window is None or not (isinstance(geometry, list) and len(geometry) == 4
                                  and all(isinstance(v, int) for v in geometry)):
            return
        rect = QRect(*geometry)
        title = QRect(rect.x(), rect.y(), rect.width(), 40)
        visible = [s.availableGeometry().intersected(title) for s in QGuiApplication.screens()]
        if rect.width() < 200 or rect.height() < 150 or not any(v.width() >= 100 and v.height() >= 20
                                                                for v in visible):
            return
        window.setGeometry(rect)
        if maximized:
            window.setWindowState(window.windowState() | Qt.WindowMaximized)

    # ---- The other windows --------------------------------------------------------------------

    def others(self) -> list[dict[str, Any]]:
        return self.registry.others() if self.running else []

    def titled(self) -> list[tuple[str, dict[str, Any]]]:
        """The other windows with what to call them: "Window 2" and so on, in the order they were started."""
        found = [(r["started"], r["id"], r) for r in self.others()]
        order = sorted([*(f[:2] for f in found), (self.registry.started, self.id)])
        return [(f"Window {order.index(f[:2]) + 1}", f[2]) for f in sorted(found, key=lambda f: f[:2])]

    def held(self) -> set[str]:
        """Path keys of every board open in another window."""
        return {ws.path_key(b["path"]) for r in self.others() for b in r["boards"]}

    def holder(self, ident: str) -> dict[str, Any] | None:
        return self.registry.holder(ident) if self.running else None

    def focus(self, ident: str) -> bool:
        """If another window has this board, bring that window to the front, showing it."""
        record = self.holder(ident)
        if record is None:
            return False
        if self.registry.starting(record):
            self.ui.status("That board is opening in another window")
            return True
        if not self.registry.send(record["id"], {"do": "show", "board": ident}):
            return False
        self.ui.status(f"{ws.is_draft(ident) and 'That board' or Path(ident).name} is open in another window")
        return True

    def check(self) -> None:
        """Something about the other windows may have changed."""
        if not self.running:
            return
        self.promote(only_oldest=True)
        if self.settled and self.boards.owned():
            self._clean_up()
        others = [{**r, "geometry": None, "maximized": False} for r in self.others()]
        kept = [(s.id, s.meta.get("closed_ns")) for s in self.recovery.closed_boards()]
        seen = json.dumps([others, self.boards.closed(), kept], sort_keys=True)
        if seen != self.seen:
            self.seen = seen
            self.app.events.emit("files.windows_changed", {})

    def _clean_up(self) -> None:
        """Windows that crashed while this one runs: their boards go to the Closed list."""
        for record in self.registry.gone():
            if record["quit"]:
                continue
            self.boards.put_in_closed(record["boards"])
            self.registry.remove(record["id"])
            count = len(record["boards"])
            if count:
                self.ui.toast("Another pixelRef window closed unexpectedly. "
                              + ("Its board is" if count == 1 else f"Its {count} boards are")
                              + " in the Closed list of the Files panel.", duration_ms=0)

    # ---- Owning the saved workspace -----------------------------------------------------------

    def promote(self, only_oldest: bool = False) -> bool:
        """The first window was closed and this one goes on: from now on it is the first one. It saves
        the workspace, and files opened from outside come to it. ``only_oldest``: leave that to a
        window started earlier, if there is one."""
        if not self.running or self.quitting or not ws.is_child_window() or self.boards.owned():
            return False
        records = self.registry.records()
        if any(r["main"] and (r["quit"] or self.registry.is_live(r)) for r in records):
            return False
        if only_oldest and (not self.settled or any(r["started"] < self.registry.started for r in self.others())):
            return False
        marker = os.environ.pop(ws.CHILD_ENV, None)
        if not self.boards.owner():  # a pixelRef started just now was quicker
            if marker is not None:
                os.environ[ws.CHILD_ENV] = marker
            return False
        self.boards.save_workspace()
        self.publish()
        if only_oldest:
            from pixelref.ui import _listen_for_files

            _listen_for_files(self.app)
        return True

    # ---- The last session's windows -----------------------------------------------------------

    def _reserve(self) -> None:
        """Boards of windows that come back by themselves aren't offered as lost work here."""
        saved = self.ui.settings.json_value(ws.MANIFEST_SETTING)
        mine = saved.get("window") if isinstance(saved, dict) else None
        for record in self.registry.gone():
            if record["main"] and (record["quit"] or record["id"] == mine):
                self.registry.remove(record["id"])  # the saved workspace has its boards
        self.recovery.reserved = {rs.doc_id(b["path"]) for r in self.registry.records() for b in r["boards"]}

    def restore_others(self) -> bool:
        """At startup: bring back the other windows of the last session. True if this window, having
        nothing of its own to show, took the boards of one of them."""
        self.settled = True
        if not self.running or not self.boards.owned():
            return False
        here = False
        for record in self.registry.gone():
            boards = [b for b in record["boards"] if self.registry.holder(b["path"]) is None]
            if not boards or self.recovery.restore_mode != ws.MODE_WORKSPACE:
                self.boards.put_in_closed(boards)
                self.registry.remove(record["id"])
            elif not self.boards.open() and self.boards.current() is None:
                self.registry.remove(record["id"])
                self.boards.adopt(boards)
                self.place(record["geometry"], record["maximized"])
                order = [record["active"], *(b["path"] for b in boards)]
                here = any(self.boards.switch_to(p) for p in order if p and self.boards.can_open(p)) or here
            else:
                self._start_window({**record, "boards": boards})
        return here

    def _start_window(self, record: dict[str, Any]) -> bool:
        """Start the window that shows a record's boards. If it can't be, they go to Closed."""
        self.registry.mark_starting(record)
        try:
            panel.spawn_board_window(record["id"])
            return True
        except OSError as exc:
            self.registry.remove(record["id"])
            self.boards.put_in_closed(record["boards"])
            self.ui.toast(str(exc))
            return False

    # ---- Moving boards ------------------------------------------------------------------------

    def move(self, board: str | None = None, window: str | None = None) -> bool:
        """Move a board, unsaved changes included, to another window (its id), or to a new one."""
        ident = ws.board_ident(board) if board else self.boards.current()
        if ident is None:
            self.ui.status("There is nothing on this board yet")
            return False
        listed = {b["path"] for b in self.boards.open()}
        if ident not in listed:
            if self.focus(ident):  # another window's board: that window has to let go of it
                return False
            self.ui.status("That board isn't open in this window")
            return False
        if window is None and len(listed) == 1:
            self.ui.status("It is the only board in this window already")
            return False
        if not self.running:
            self.start()
        if window is not None and not self.registry.send(window, {"do": "ping"}):
            self.ui.status("That window isn't answering")
            return False
        place = self.placement()
        taken = self.boards.take_out(ident)
        if taken is None:
            return False
        if window is not None:
            moved = self.registry.send(window, {"do": "take", "board": taken})
        else:
            geometry = place.get("geometry")
            if geometry:
                geometry = [geometry[0] + CASCADE, geometry[1] + CASCADE, *geometry[2:]]
            moved = self._start_window({"id": self.registry.create([taken], ident, geometry), "boards": [taken],
                                        "active": ident, "geometry": geometry, "maximized": False})
        if not moved:
            self.boards.receive(taken)
            return False
        self.ui.status(f"Moved to {'another' if window else 'a new'} window: {taken['name']}")
        return True

    def open_new(self, ident: str) -> bool:
        """Show a board in a new window: moved there if it is open here, else opened there."""
        if any(b["path"] == ident for b in self.boards.open()):
            return self.move(ident)
        if self.focus(ident):
            return True
        if not ws.is_draft(ident) and not Path(ident).is_file():
            self.ui.status(f"File not found: {Path(ident).name}")
            return False
        self.start()
        board = {"path": ident}
        geometry = self.placement().get("geometry")
        if geometry:
            geometry = [geometry[0] + CASCADE, geometry[1] + CASCADE, *geometry[2:]]
        return self._start_window({"id": self.registry.create([board], ident, geometry), "boards": [board],
                                   "active": ident, "geometry": geometry, "maximized": False})

    def show_if_open(self, path: str) -> bool:
        """Go to a file that is open already, here or in another window."""
        ident = ws.board_ident(path)
        if any(b["path"] == ident for b in self.boards.open()):
            return self.boards.switch_to(ident)
        return self.focus(ident)

    def bring_here(self, board: str) -> bool:
        """Ask the window that has a board to move it to this one."""
        record = self.holder(ws.board_ident(board))
        return record is not None and self.registry.send(record["id"], {"do": "give", "board": board, "to": self.id})

    def tell_renamed(self, window: str, old: str, new: str) -> bool:
        """The file of a board that is open in another window was renamed."""
        return self.registry.send(window, {"do": "renamed", "old": old, "new": new})

    def tell_quit(self) -> None:
        """Quit All: every other window closes too, to come back with this one."""
        if not self.boards.owned():
            self.promote()
        single_instance._allow_foreground()
        for record in self.others():
            self.registry.send(record["id"], {"do": "quit"})

    # ---- What other windows say ---------------------------------------------------------------

    def _message(self, message: dict[str, Any]) -> None:
        from pixelref.ui import _hand_overs

        if message["do"] == "renamed" and self.running:
            old, new = message.get("old"), message.get("new")
            if isinstance(old, str) and isinstance(new, str):
                self.boards.renamed(old, new, tell=False)  # at once: the old name must not be saved to again
        elif message["do"] != "ping" and self.running:
            # After an open dialog has been answered: it may be about the board that would change.
            _hand_overs(self.app).add_next(lambda: self._do(message))

    def _do(self, message: dict[str, Any]) -> None:
        from pixelref.ui import _bring_to_front

        what, board = message["do"], message.get("board")
        if what == "quit":
            self.boards.quit()
        elif what == "show" and isinstance(board, str):
            self.boards.switch_to(board)
            _bring_to_front(self.app)
        elif what == "give" and isinstance(board, str) and isinstance(message.get("to"), str):
            self.move(board, message["to"])
        elif what == "take" and isinstance(board, dict) and isinstance(board.get("path"), str):
            self.boards.receive(board)
            _bring_to_front(self.app)
