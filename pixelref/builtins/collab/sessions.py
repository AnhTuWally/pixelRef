"""The live-boards card: bottom right of the window, it lists who is working on what.

- **This board:** you opened a board someone is working on (or someone started working on it
  since). The card names them and offers Join; until you join, your copy is read-only.
- **Live boards nearby:** live sessions on other boards in the folders of your recent files
  (and the open board's), each with Join, which opens that board and joins it.

The folders are scanned in a background thread (network shares can be slow) every
``SCAN_SECONDS``; only the small ``~<board>.pxref.live`` lock files are read. The card hides while
you are on a shared board (the status bar shows the people then), and × hides it until the list
changes.
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any, Callable

from PySide6.QtCore import QEvent, QObject, Qt, QTimer, Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QToolButton, QVBoxLayout, QWidget

from . import livelock

SCAN_SECONDS = 15
MAX_FOLDERS = 20
MARGIN = 14


def scan(folders: list[Path]) -> list[dict[str, Any]]:
    """Live boards in these folders: ``{"board", "manager", "people", "password"}`` each."""
    found: list[dict[str, Any]] = []
    seen: set[str] = set()
    for folder in folders:
        for board, lock in livelock.live_in(folder):
            key = str(board.resolve())
            if key in seen:
                continue
            seen.add(key)
            manager = str(lock.get("display") or (lock.get("manager") or {}).get("user") or "Someone")
            people = [str(p) for p in lock.get("people") or [manager]]
            found.append({"board": Path(key), "manager": manager, "people": people,
                          "password": bool(lock.get("password")), "claim": lock.get("claim")})
    return found


class Scanner(QObject):
    """Scans folders off the main thread; ``found`` carries the result back to it."""

    found = Signal(list)

    def __init__(self, folders: Callable[[], list[Path]]) -> None:
        super().__init__()
        self.folders = folders
        self._busy = False
        self.timer = QTimer(self)
        self.timer.setInterval(SCAN_SECONDS * 1000)
        self.timer.timeout.connect(self.scan_soon)

    def start(self) -> None:
        self.timer.start()
        self.scan_soon()

    def stop(self) -> None:
        self.timer.stop()

    def scan_soon(self) -> None:
        if self._busy:
            return
        self._busy = True
        folders = self.folders()

        def work() -> None:
            try:
                result = scan(folders)
            except Exception:  # noqa: BLE001  (an unreachable share: try again next time)
                result = []
            self._busy = False
            try:
                self.found.emit(result)
            except RuntimeError:  # shutting down
                pass

        threading.Thread(target=work, name="pixelref-live-boards", daemon=True).start()

    def scan_now(self) -> list[dict[str, Any]]:
        """Scan on this thread (tests, and right after opening a board)."""
        result = scan(self.folders())
        self.found.emit(result)
        return result


class SessionsCard(QFrame):
    """The card. ``join_here()`` joins the open board; ``join_other(path)`` opens and joins one."""

    def __init__(self, host: QWidget, join_here: Callable[[dict[str, Any]], None],
                 join_other: Callable[[dict[str, Any]], None], not_now: Callable[[], None]) -> None:
        super().__init__(host)
        self.host = host
        self.join_here = join_here
        self.join_other = join_other
        self.not_now = not_now
        self.setObjectName("liveBoardsCard")
        self.setStyleSheet(
            "QFrame#liveBoardsCard{background:rgb(32,34,38);border:1px solid #4a4f57;border-radius:8px;}"
            "QFrame#liveBoardsCard QLabel{color:#e6e6e6;background:transparent;}"
            "QLabel#liveTitle{font-weight:bold;}"
            "QLabel#liveDim{color:#9aa0a6;}"
            "QToolButton{border:none;color:#9aa0a6;background:transparent;}")
        self.layout_ = QVBoxLayout(self)
        self.layout_.setContentsMargins(12, 8, 8, 10)
        self.layout_.setSpacing(6)
        self.here: dict[str, Any] | None = None
        self.nearby: list[dict[str, Any]] = []
        self.dismissed: tuple | None = None
        host.installEventFilter(self)
        self.hide()

    # ---- Content --------------------------------------------------------------------------------

    def signature(self) -> tuple:
        return (self.here and (str(self.here["board"]), tuple(self.here["people"])),
                tuple((str(e["board"]), tuple(e["people"])) for e in self.nearby))

    def show_boards(self, here: dict[str, Any] | None, nearby: list[dict[str, Any]]) -> None:
        self.here, self.nearby = here, nearby
        if not here and not nearby:
            self.hide()
            return
        if self.dismissed == self.signature():
            self.hide()
            return
        self.dismissed = None
        # Rebuild hidden: children added to a visible widget are shown later than its size is
        # measured, which squashed the card to an empty strip.
        self.hide()
        self._rebuild()
        self.show()
        self.layout_.activate()
        self.place()
        self.raise_()
        QTimer.singleShot(0, self.place)  # once Qt has laid the new rows out

    def dismiss(self) -> None:
        self.dismissed = self.signature()
        self.hide()

    def _rebuild(self) -> None:
        """Build the rows on a new inner panel; the old one goes at once (rows only scheduled
        for deletion would still be drawn under the new ones)."""
        old = self.layout_.takeAt(0) if self.layout_.count() else None
        if old is not None and old.widget() is not None:
            old.widget().hide()
            old.widget().deleteLater()
        panel = QWidget(self)
        panel.setObjectName("liveBoardsRows")
        panel.setStyleSheet("QWidget#liveBoardsRows{background:transparent;}")
        rows = QVBoxLayout(panel)
        rows.setContentsMargins(0, 0, 0, 0)
        rows.setSpacing(6)
        self.layout_.addWidget(panel)
        self._fill(rows)

    def _fill(self, layout: Any) -> None:
        header = QHBoxLayout()
        title = QLabel("● Live on this board" if self.here else "● Live boards nearby")
        title.setObjectName("liveTitle")
        header.addWidget(title)
        header.addStretch(1)
        close = QToolButton()
        close.setText("×")
        close.setToolTip("Hide until something changes")
        close.clicked.connect(self.dismiss)
        header.addWidget(close)
        layout.addLayout(header)
        if self.here:
            people = self.here["people"]
            names = "  ·  ".join(("★ " if i == 0 else "") + name for i, name in enumerate(people[:6]))
            if len(people) > 6:
                names += f"  ·  +{len(people) - 6}"
            layout.addWidget(QLabel(names))
            note = QLabel("Your copy is read-only until you join." + ("  (Password needed)"
                                                                       if self.here["password"] else ""))
            note.setObjectName("liveDim")
            layout.addWidget(note)
            row = QHBoxLayout()
            join = QPushButton("Join")
            join.setDefault(True)
            join.clicked.connect(lambda: self.join_here(self.here))
            later = QPushButton("Not now")
            later.clicked.connect(self._not_now)
            row.addStretch(1)
            row.addWidget(later)
            row.addWidget(join)
            layout.addLayout(row)
        if self.nearby:
            if self.here:
                more = QLabel("Live boards nearby")
                more.setObjectName("liveTitle")
                layout.addWidget(more)
            for entry in self.nearby[:8]:
                row = QHBoxLayout()
                label = QLabel(f"{entry['board'].stem}  <span style='color:#9aa0a6'>"
                               f"★ {entry['manager']}" + (f" +{len(entry['people']) - 1}"
                                                           if len(entry["people"]) > 1 else "")
                               + ("  · same name as yours" if entry.get("same_name") else "") + "</span>")
                label.setTextFormat(Qt.RichText)
                label.setToolTip(f"{entry['board']}\n" + ", ".join(entry["people"]))
                row.addWidget(label, 1)
                join = QPushButton("Join")
                join.clicked.connect(lambda _=False, e=entry: self.join_other(e))
                row.addWidget(join)
                layout.addLayout(row)

    def _not_now(self) -> None:
        self.not_now()
        self.here = None
        self.show_boards(None, self.nearby)

    # ---- Placement: bottom right of the window's board area ---------------------------------------

    def place(self) -> None:
        if not self.isVisible():
            return
        self.layout_.activate()
        width = max(self.sizeHint().width(), 280)
        height = self.sizeHint().height()
        area = self.host.rect()
        self.setGeometry(area.right() - width - MARGIN, area.bottom() - height - MARGIN, width, height)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802
        if watched is self.host and event.type() == QEvent.Resize and self.isVisible():
            self.place()
        return False
