"""Finding live boards: the folders of your recent files (and the open board's) are scanned for
the small ``~<board>.pxref.live`` lock files, in a background thread (network shares can be
slow) every ``SCAN_SECONDS``. The UI shows what is found in the status-bar block and its menu.
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any, Callable

from PySide6.QtCore import QObject, QTimer, Signal

from . import livelock

SCAN_SECONDS = 15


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
