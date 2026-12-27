"""Python's cyclic garbage collector, on the main thread only.

Python collects on whichever thread happens to allocate when it is due: an image decoder, a file
writer. Garbage with Qt objects in it is then destroyed there, while the main thread uses Qt, and the two
can wait for each other for ever, or crash. So the automatic collection is switched off, and a timer
of the main thread does the same work.
"""

from __future__ import annotations

import gc
from typing import Any

from PySide6.QtCore import QCoreApplication, QObject, QTimer

INTERVAL_MS = 200
EVERY = 10  # an older generation is looked at once in this many collections of the one before


class MainThreadCollector(QObject):
    def __init__(self, parent: QObject) -> None:
        super().__init__(parent)
        self.runs = 0
        gc.disable()
        self._timer = QTimer(self)
        self._timer.setInterval(INTERVAL_MS)
        self._timer.timeout.connect(self.check)
        self._timer.start()

    def check(self) -> None:
        """Collect if Python would have by now."""
        if gc.get_count()[0] <= (gc.get_threshold()[0] or 2000):
            return
        self.runs += 1
        gc.collect(2 if self.runs % (EVERY * EVERY) == 0 else 1 if self.runs % EVERY == 0 else 0)


_collector: Any = None


def installed() -> bool:
    return _collector is not None


def install() -> None:
    """For the rest of the process (background threads may outlive a window). Call it on the main thread."""
    global _collector
    if _collector is None:
        _collector = MainThreadCollector(QCoreApplication.instance())
