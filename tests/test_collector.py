"""Garbage is collected on the main thread only: Qt objects must not be destroyed on another."""

from __future__ import annotations

import gc
import threading
import weakref

from harness import make
from PySide6.QtTest import QTest

from pixelref import ui
from pixelref.ui import collector


class _Knot:
    def __init__(self) -> None:
        self.itself = self


def test_only_the_main_thread_collects():
    h = make()
    threads = set()

    def note(phase, _info):
        if phase == "start":
            threads.add(threading.current_thread() is threading.main_thread())

    gc.callbacks.append(note)
    try:
        assert collector.installed() and not gc.isenabled()
        with ui._quiet_start():
            pass
        assert not gc.isenabled(), "starting up doesn't switch the automatic collection on again"
        knot = weakref.ref(_Knot())
        kept = []

        def work():
            for _ in range(50_000):
                _Knot()
            kept.append([[] for _ in range(20_000)])

        worker = threading.Thread(target=work)
        worker.start()
        worker.join()
        assert threads == set(), "nothing was collected on the worker"
        for _ in range(50):
            QTest.qWait(50)
            if knot() is None:
                break
        assert knot() is None and threads == {True}
    finally:
        gc.callbacks.remove(note)
        h.close()
