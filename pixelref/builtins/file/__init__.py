"""Files: the scene document's lifecycle in the desktop app, scene thumbnails and
the start panel (recent files) on an empty board."""

from __future__ import annotations

import json
import logging
import os
import queue
import random
import secrets
import shutil
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from PySide6.QtCore import QObject, QStandardPaths, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QGuiApplication
from PySide6.QtWidgets import (QApplication, QCheckBox, QDialog, QDialogButtonBox, QFileDialog,
                               QLabel, QMessageBox, QVBoxLayout)

from pixelref.core import paths
from pixelref.plugin_api import SCENE_EXT, SCENE_EXTS, perf
from pixelref.plugin_api.contracts import EmptyPanel, FileOpener, IngestHandler

from . import recovery_store as rs
from . import workspace as ws
from .watch import MODES as WATCH_MODES
from .watch import FileWatcher, stamp_of
from .windows import ClosedList, default_name, write_json

SCENE_FILTER = "pixelRef Scene (" + " ".join(f"*{ext}" for ext in SCENE_EXTS) + ")"
MAX_RECENT = 10
AUTOSAVE_INTERVAL_MS = 60_000
RESUME_SETTING = "session_resume"
RESUME_STATE_SETTING = "session_resume_state"
LAST_SESSION_HAD_CONTENT_SETTING = "last_session_had_content"
SAVE_DIR_SETTING = "save_dir"
FUN_NAMES_SETTING = "fun_names"
# Boards with no unsaved changes are not kept in memory as scene text once they are parked: the
# file on disk is the copy, and selecting the entry loads it from there. Dirty boards always keep
# their text (nothing else holds their edits). False restores the old keep-everything behaviour.
EVICT_CLEAN = True
CLOSED_NOTICE_MS = 8000  # how long the notice about closed boards (Save, Reopen) stays
AVAILABILITY_TTL = 30.0  # seconds before a listed file's existence is looked at again

# Fun names: "Adjective-Noun" (e.g. Brave-Tiger). Curated, filesystem-safe.
ADJECTIVES = (
    "Amber", "Bold", "Brave", "Bright", "Calm", "Clever", "Cosmic", "Crisp", "Curly", "Daring",
    "Dawn", "Deep", "Dreamy", "Electric", "Fancy", "Feral", "Flickering", "Foggy", "Golden", "Gentle",
    "Gigantic", "Glossy", "Grumpy", "Hazy", "Hidden", "Humble", "Jolly", "Jumpy", "Lucky", "Mellow",
    "Mighty", "Misty", "Molten", "Neon", "Nimble", "Noisy", "Peachy", "Pixel", "Plucky", "Proud",
    "Quiet", "Rapid", "Radiant", "Retro", "Rustic", "Sassy", "Silent", "Sneaky", "Sparkly", "Sunny",
    "Swift", "Tiny", "Twinkly", "Velvet", "Vivid", "Wandering", "Whimsical", "Wild", "Wobbly", "Zesty",
)
NOUNS = (
    "Acorn", "Anchor", "Badger", "Basil", "Beacon", "Biscuit", "Blossom", "Boulder", "Breeze", "Bubble",
    "Cactus", "Candle", "Canyon", "Caramel", "Cedar", "Circuit", "Comet", "Copper", "Coral", "Crumbs",
    "Daisy", "Dune", "Ember", "Falcon", "Ferry", "Fiddle", "Flint", "Fog", "Garden", "Gizmo",
    "Glider", "Harbor", "Honey", "Island", "Jungle", "Kettle", "Lantern", "Lighthouse", "Lollipop", "Maple",
    "Meadow", "Meteor", "Muffin", "Nebula", "Noodle", "Orchid", "Otter", "Pebble", "Pinecone", "Pirate",
    "Puddle", "Quartz", "Raccoon", "Rocket", "Saffron", "Saddle", "Spiral", "Sprocket", "Tangerine", "Tumbleweed",
    "Voyage", "Walnut", "Willow", "Waffle", "Wren", "Yard", "Zephyr", "Zigzag",
)


def fun_name(settings: Any) -> str:
    """A random "Adjective-Noun" name for a new scene (e.g. ``Brave-Tiger``).

    Falls back to ``scene`` when fun names are switched off (``fun_names`` setting).
    """
    if not settings.value(FUN_NAMES_SETTING, True, type=bool):
        return "scene"
    return f"{random.choice(ADJECTIVES)}-{random.choice(NOUNS)}"


def save_dir(settings: Any) -> Path:
    """Where new scenes are saved: the user's folder (``save_dir`` setting), else
    ``Documents/pixelRef/boards`` (created on demand). Never raises: falls back to cwd.
    """
    try:
        custom = str(settings.value(SAVE_DIR_SETTING, "") or "").strip()
        if custom:
            path = Path(custom).expanduser()
        elif (portable := paths.portable()) is not None:
            path = portable.boards
        else:
            base = QStandardPaths.writableLocation(QStandardPaths.DocumentsLocation) or str(Path.home() / "Documents")
            path = Path(base) / "pixelRef" / "boards"
        path.mkdir(parents=True, exist_ok=True)
        return path
    except OSError:
        return Path.cwd()


class _AvailabilitySignals(QObject):
    done = Signal(dict)  # path -> whether the file exists


class _AutosaveSignals(QObject):
    done = Signal(int, int, bool, dict, object)  # generation, revision, written, meta, target


class _ParkSignals(QObject):
    done = Signal(object, bool)  # the write task, whether its temporary file was written


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


class RecoveryService:
    """Autosave of unsaved work, and getting it back after a crash or a deliberate close.

    Every board that has a file keeps its own snapshot (see ``recovery_store``), so a board parked
    in the Files list is as protected as the current one. The old single slot remains for the
    Untitled board, and is still read for snapshots an older pixelRef left behind.

    The timer's autosaves capture the scene on the UI thread (cheap: image data
    is shared, not copied) and write it on a worker thread, so a board with
    hundreds of megabytes of embedded photos doesn't freeze every minute.
    """

    def __init__(self, ui: Any) -> None:
        self.ui = ui
        self.session = ui.session
        self.autosaved_revision = 0
        self.owns_recovery = False  # the single slot (the Untitled board) holds this window's work
        self.generation = 0  # bumped by clear(): a write finishing after it is thrown away
        self._writing: threading.Thread | None = None
        self._signals = _AutosaveSignals()
        self._signals.done.connect(self._written)
        self.token = secrets.token_hex(8)  # tells this window's snapshots from another window's
        rs.register_owner(self.token)
        self.store = rs.SnapshotStore(self.recovery_dir())
        self.owned: set[str] = set()  # snapshot ids this window wrote, or took over by restoring
        self.committed: set[str] = set()  # ...of which the text is known to be on disk
        self.current_snapshot: str | None = None  # id of the snapshot that belongs to the current board
        self.current_draft: str | None = None  # the open Untitled board, when its copy isn't in the single slot
        self.reserved: set[str] = set()  # snapshot ids of boards other windows bring back themselves
        self._park_gen: dict[str, int] = {}
        self._park_queue: queue.Queue = queue.Queue()
        self._park_thread: threading.Thread | None = None
        self._park_signals = _ParkSignals()
        self._park_signals.done.connect(self._parked_written)
        self.timer = QTimer()
        self.timer.setInterval(AUTOSAVE_INTERVAL_MS)
        self.timer.timeout.connect(lambda: self.autosave(background=True))
        self.timer.start()

    def dispose(self) -> None:
        rs.unregister_owner(self.token)

    @staticmethod
    def recovery_dir() -> Path:
        if (portable := paths.portable()) is not None:
            return portable.local_data / "recovery"
        base = QStandardPaths.writableLocation(QStandardPaths.AppLocalDataLocation) or str(Path.home() / ".pixelref")
        return Path(base) / "recovery"

    def recovery_files(self) -> tuple[Path, Path]:
        """The single slot's files (the Untitled board, and what older versions wrote)."""
        folder = self.recovery_dir()
        return folder / f"recovery{SCENE_EXT}", folder / "recovery.json"

    def _target(self) -> tuple[Path, Path, str | None]:
        """Where the current board's unsaved work goes: its own snapshot, or the single slot."""
        path = self.session.scene_path
        if path is None and self.current_draft is not None:
            return *self.store.files(self.current_draft), rs.doc_id(self.current_draft)
        if path is None:
            scene_file, meta_file = self.recovery_files()
            return scene_file, meta_file, None
        resolved = str(Path(path).resolve())
        scene_file, meta_file = self.store.files(resolved)
        return scene_file, meta_file, rs.doc_id(resolved)

    # ---- Autosave of the current board --------------------------------------------------------

    def autosave(self, background: bool = False, extra_meta: dict[str, Any] | None = None,
                 force: bool = False) -> bool:
        """Write a recovery copy of unsaved work (images included). With ``background``
        the file is written on a worker thread and True means the write has started.
        ``force`` (closing) writes a board without unsaved work too."""
        session = self.session
        if not force and (not session.unsaved or session.revision == self.autosaved_revision):
            return False
        if not force and (self.ui.canvas.interacting or session.context.get("editing.text")):
            return False  # mid-drag or typing: try again next tick
        if self._writing is not None:
            return False  # the previous autosave is still being written
        scene_file, meta_file, key = target = self._target()
        try:
            scene_file.parent.mkdir(parents=True, exist_ok=True)
        except OSError:
            return False
        with perf.span("file.autosave_snapshot"):
            snapshot = session.format.snapshot(session.scene)
        original = str(session.scene_path) if session.scene_path else None
        meta = {
            "scene_file": original,
            "saved_at": _now(),
            "saved_ns": time.time_ns(),  # orders snapshots finer than saved_at's seconds
            "items": len(session.scene.nodes),
            "pid": os.getpid(),
            "token": self.token,
            **({"draft": self.current_draft} if key is not None and original is None else {}),
            **rs.disk_stamp(original),
            **(extra_meta or {}),
        }
        temp = scene_file.with_suffix(".tmp")
        generation, revision = self.generation, session.revision
        if not background:
            return self._written(generation, revision, self._write(snapshot, temp), meta, target)

        def run() -> None:
            self._signals.done.emit(generation, revision, self._write(snapshot, temp), meta, target)

        self._writing = threading.Thread(target=run, name="pixelref-autosave", daemon=True)
        self._writing.start()
        return True

    @staticmethod
    def _write(snapshot: Any, temp: Path) -> bool:
        try:
            with perf.span("file.autosave_write"):
                snapshot.write(temp)
        except Exception:  # noqa: BLE001  (on the worker, anything uncaught would stop autosaving for good)
            logging.getLogger(__name__).exception("Autosave failed")
            return False
        return True

    def _written(self, generation: int, revision: int, written: bool, meta: dict, target: Any) -> bool:
        """Put a written recovery copy in place (on the UI thread), unless clear() came first."""
        self._writing = None
        scene_file, meta_file, key = target
        temp = scene_file.with_suffix(".tmp")
        if not written or generation != self.generation:
            temp.unlink(missing_ok=True)
            return False
        try:
            os.replace(temp, scene_file)
            meta_file.write_text(json.dumps(meta), encoding="utf-8")
        except OSError:
            return False
        self.autosaved_revision = revision
        if key is None:
            self.owns_recovery = True
        else:
            self.owned.add(key)
            self.committed.add(key)
            if key == self._target()[2]:  # still the current board (a late write must not claim another's)
                self.current_snapshot = key
        return True

    def wait(self) -> None:
        """Finish background writes now (tests, shutting down)."""
        writing = self._writing
        if writing is not None:
            writing.join()
            QApplication.sendPostedEvents(self._signals)
        self._park_queue.join()
        QApplication.sendPostedEvents(self._park_signals)

    def clear_slot(self) -> None:
        """Forget the single slot's copy (the Untitled board), leaving every board's snapshot alone."""
        if not self.owns_recovery:
            return
        for path in self.recovery_files():
            try:
                path.unlink()
            except OSError:
                pass
        self.owns_recovery = False

    def renamed(self, old: str, new: str) -> None:
        """A board's file has a new name: its kept changes go with it."""
        self.wait()
        old_key, new_key = rs.doc_id(old), rs.doc_id(new)
        snapshot = self.store.read(old_key)
        if snapshot is None or old_key == new_key:
            return
        scene_file, meta_file = self.store.files_for(new_key)
        try:
            shutil.copyfile(snapshot.scene_file, scene_file)
        except OSError:
            logging.getLogger(__name__).exception("The kept changes of %s stay under its old name", old)
            return
        if not write_json(meta_file, {**snapshot.meta, "scene_file": new}):
            return
        for group in (self.owned, self.committed):
            if old_key in group:
                group.discard(old_key)
                group.add(new_key)
        if self.current_snapshot == old_key:
            self.current_snapshot = new_key
        self.store.remove(old_key)

    def purge_all(self) -> None:
        """Delete every recovery copy there is (tests, a deliberate reset)."""
        self.generation += 1
        self.owns_recovery = True
        self.clear()
        self.owned.clear()
        self.committed.clear()
        self.current_snapshot = None
        (self.store.root / "windows" / "closed.json").unlink(missing_ok=True)
        for folder in (self.store.folder, self.store.root / rs.CORRUPT):
            shutil.rmtree(folder, ignore_errors=True)

    def clear(self) -> None:
        """The current board's unsaved work is saved, replaced or discarded: forget its recovery copy."""
        self.generation += 1
        key, self.current_snapshot = self.current_snapshot, None
        if key is not None:
            self._drop(key)
        if not self.owns_recovery:
            return  # never delete another session's recovery copy
        for path in self.recovery_files():
            try:
                path.unlink()
            except OSError:
                pass
        self.owns_recovery = False

    # ---- Boards parked in the Files list ------------------------------------------------------

    def _drop(self, key: str) -> None:
        self._park_gen[key] = self._park_gen.get(key, 0) + 1  # a write still in flight is thrown away
        if key in self.owned:
            self.store.remove(key)
            self.owned.discard(key)
            self.committed.discard(key)

    def discard(self, path: str) -> None:
        """A board's unsaved work is gone (saved, or deliberately discarded): remove its snapshot."""
        key = rs.doc_id(path)
        if self.current_snapshot == key:
            self.current_snapshot = None
        self._drop(key)

    def adopt(self, path: str) -> None:
        """A parked board became the current one: its snapshot is now the current board's."""
        key = rs.doc_id(path)
        self.owned.add(key)
        self.current_snapshot = key

    @staticmethod
    def _identity(path: str) -> dict[str, Any]:
        """What a snapshot's metadata says about whose it is: a file, or an Untitled board."""
        if ws.is_draft(path):
            return {"scene_file": None, "draft": path}
        return {"scene_file": path, **rs.disk_stamp(path)}

    def park(self, path: str, text: str, items: int | None = None, extra: dict[str, Any] | None = None) -> None:
        """Write a parked board's unsaved text to its snapshot (on a worker thread)."""
        key = rs.doc_id(path)
        self.generation += 1  # an autosave of this board still in flight would land older text over it
        gen = self._park_gen[key] = self._park_gen.get(key, 0) + 1
        if self.current_snapshot == key:
            self.current_snapshot = None
        self.committed.discard(key)  # an autosave's older text may be there: not this one, until it is written
        scene_file, meta_file = self.store.files(path)
        meta = {**self._identity(path), "saved_at": _now(), "saved_ns": time.time_ns(), "items": items,
                "pid": os.getpid(), "token": self.token, **(extra or {})}
        task = {"key": key, "gen": gen, "scene_file": scene_file, "meta_file": meta_file,
                "temp": scene_file.with_suffix(".tmp"), "text": text, "meta": meta}
        if self._park_thread is None or not self._park_thread.is_alive():
            self._park_thread = threading.Thread(target=self._park_loop, name="pixelref-recovery-park", daemon=True)
            self._park_thread.start()
        self._park_queue.put(task)

    def _park_loop(self) -> None:
        while True:
            task = self._park_queue.get()
            try:
                try:
                    task["scene_file"].parent.mkdir(parents=True, exist_ok=True)
                    task["temp"].write_text(task["text"], encoding="utf-8", newline="\n")
                    written = True
                except Exception:  # noqa: BLE001  (a failed write must not stop later ones)
                    logging.getLogger(__name__).exception("Saving a parked board's recovery copy failed")
                    written = False
                task["text"] = None
                self._park_signals.done.emit(task, written)
            except Exception:  # noqa: BLE001  (e.g. the app is already gone)
                pass
            finally:
                self._park_queue.task_done()

    def _parked_written(self, task: dict, written: bool) -> None:
        key, temp = task["key"], task["temp"]
        if not written or task["gen"] != self._park_gen.get(key):
            temp.unlink(missing_ok=True)  # discarded, saved or superseded meanwhile
            return
        try:
            os.replace(temp, task["scene_file"])
            task["meta_file"].write_text(json.dumps(task["meta"]), encoding="utf-8")
        except OSError:
            logging.getLogger(__name__).exception("Saving a parked board's recovery copy failed")
            return
        self.owned.add(key)
        self.committed.add(key)

    def keep(self, path: str, text: str | None, items: int | None = None,
             extra: dict[str, Any] | None = None) -> bool:
        """On a deliberate close: make sure a parked board's unsaved text is on disk, marked
        clean (left on purpose) so the next launch brings it back. ``text`` may be None when the
        snapshot already holds it. False if that failed."""
        self.wait()
        key = rs.doc_id(path)
        scene_file, meta_file = self.store.files(path)
        try:
            snapshot = self.store.read(key) if key in self.committed else None
            if snapshot is None:
                if text is None:
                    return False
                scene_file.parent.mkdir(parents=True, exist_ok=True)
                self.session.format.write_text(scene_file, text)
                meta = {**self._identity(path), "items": items}
            else:
                meta = dict(snapshot.meta)
            meta.update(clean=True, saved_at=_now(), saved_ns=time.time_ns(), pid=os.getpid(), token=self.token,
                        **(extra or {}))
            meta_file.write_text(json.dumps(meta), encoding="utf-8")
        except Exception:  # noqa: BLE001
            logging.getLogger(__name__).exception("Keeping a parked board's unsaved work failed")
            return False
        self.owned.add(key)
        self.committed.add(key)
        return True

    # ---- Closed boards, and boards that change windows ----------------------------------------

    def close_board(self, path: str, text: str | None, extra: dict[str, Any]) -> bool:
        """A board with unsaved changes was closed: keep them in its snapshot, which from now on
        belongs to nobody. It stays until the board is reopened, saved or discarded."""
        if not self.keep(path, text, extra={**extra, "closed": True, "closed_ns": time.time_ns()}):
            return False
        key = rs.doc_id(path)
        self.owned.discard(key)
        self.committed.discard(key)
        if self.current_snapshot == key:
            self.current_snapshot = None
        return True

    def snapshot_of(self, path: str) -> rs.Snapshot | None:
        """The unsaved changes kept for a board, whoever has it."""
        return self.store.read(rs.doc_id(path))

    def closed_boards(self) -> list[rs.Snapshot]:
        """Closed boards with unsaved changes, the last one closed first."""
        return sorted((s for s in self.store.list() if s.closed), key=lambda s: s.meta.get("closed_ns") or 0,
                      reverse=True)

    def claim(self, path: str) -> rs.Snapshot | None:
        """This window takes a board's kept changes over (reopened, or moved here): a crash from now
        on is this window's. Returns the snapshot, or None when there is none."""
        snapshot = self.snapshot_of(path)
        if snapshot is None:
            return None
        meta = {k: v for k, v in snapshot.meta.items() if k not in ("closed", "closed_ns", "clean")}
        meta.update(pid=os.getpid(), token=self.token)
        write_json(snapshot.meta_file, meta)  # if it can't be: still marked as closed, and loaded all the same
        self.owned.add(snapshot.id)
        self.committed.add(snapshot.id)
        return rs.Snapshot(snapshot.id, snapshot.scene_file, snapshot.meta_file, meta)

    def mark_closed(self, path: str) -> bool:
        """Put the kept changes of a window that is gone in the Closed list."""
        snapshot = self.snapshot_of(path)
        if snapshot is None:
            return False
        return write_json(snapshot.meta_file, {**snapshot.meta, "clean": True, "closed": True,
                                               "closed_ns": time.time_ns()})

    def forget_closed(self, path: str) -> None:
        """A closed board's unsaved changes were saved or discarded."""
        self.store.remove(rs.doc_id(path))

    # ---- What is on disk ----------------------------------------------------------------------

    def pending(self, path: str | None = None) -> dict[str, Any] | None:
        """The recovery copy of one board (``path``), or of the single slot when omitted."""
        if path is not None:
            resolved = str(Path(path).resolve())
            scene_file, meta_file = self.store.files(resolved)
            extra = {"key": rs.doc_id(resolved)}
        else:
            scene_file, meta_file = self.recovery_files()
            extra = {}
        if not scene_file.exists():
            return None
        try:
            meta = json.loads(meta_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            meta = {}
        return {"path": scene_file, **extra, **meta}

    def collect(self, clean: bool) -> list[dict[str, Any]]:
        """Recoverable boards: those left on purpose (``clean``), or those a crash left behind (not
        ``clean``: anything another running window is still writing, or this one wrote, is skipped)."""
        found: list[dict[str, Any]] = []
        for snapshot in self.store.list():
            if snapshot.clean != clean or snapshot.id in self.owned or snapshot.id in self.reserved:
                continue
            if snapshot.closed:
                continue  # in the Closed list: nothing is lost, so there is nothing to ask
            if not clean and self.store.written_by_live_window(snapshot, self.token):
                continue
            found.append(snapshot.info())
        legacy = self.pending()
        if legacy is not None and bool(legacy.get("clean")) == clean:
            if not clean or legacy.get("scene_file"):  # an Untitled draft is resume()'s own business
                found.append(legacy)
        return found

    def _forget(self, info: dict[str, Any]) -> None:
        """Declined: remove that recovery copy."""
        if info.get("key"):
            self.store.remove(info["key"])
            self.owned.discard(info["key"])
        else:
            self.owns_recovery = True
            self.clear()

    @staticmethod
    def _name(info: dict[str, Any]) -> str:
        if info.get("scene_file"):
            return Path(info["scene_file"]).name
        return info.get("name") or "an unsaved board"

    def _choose(self, items: list[dict[str, Any]], crash: bool) -> list[dict[str, Any]] | None:
        """One question for every board with recoverable work. Returns the boards to restore, an empty
        list to discard them all, or None to decide at the next launch."""
        parent = self.ui.app.main_window()
        if len(items) == 1:
            info = items[0]
            when = str(info.get("saved_at", "")).replace("T", " ")
            note = "\n\nThe file has changed on disk since then." if rs.changed_on_disk(info) else ""
            if crash:
                title = "Restore unsaved work?"
                text = (f"pixelRef didn't close normally last time.\n\nRestore {self._name(info)} "
                        f"({info.get('items', '?')} items, autosaved {when})?{note}")
            else:
                title = "Recover Unsaved Changes?"
                text = (f"You had unsaved changes when pixelRef last closed "
                        f"({info.get('items', '?')} items, {when}).\n\nRecover them?{note}")
            reply = QMessageBox.question(parent, title, text, QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes)
            return [info] if reply == QMessageBox.Yes else []
        dialog = QDialog(parent)
        dialog.setWindowTitle("Restore unsaved work?" if crash else "Recover Unsaved Changes?")
        layout = QVBoxLayout(dialog)
        layout.addWidget(QLabel(("pixelRef didn't close normally last time." if crash
                                 else "You had unsaved changes when pixelRef last closed.")
                                + "\nTick the boards to restore:"))
        boxes: list[QCheckBox] = []
        for info in items:
            when = str(info.get("saved_at", "")).replace("T", " ")
            note = " — file changed on disk since" if rs.changed_on_disk(info) else ""
            box = QCheckBox(f"{self._name(info)}  ({info.get('items', '?')} items, {when}){note}")
            box.setChecked(True)
            boxes.append(box)
            layout.addWidget(box)
        buttons = QDialogButtonBox(dialog)
        buttons.addButton("Restore Selected", QDialogButtonBox.AcceptRole)
        discard = buttons.addButton("Discard All", QDialogButtonBox.DestructiveRole)
        buttons.addButton("Decide Later", QDialogButtonBox.RejectRole)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        buttons.clicked.connect(lambda button: dialog.done(2) if button is discard else None)
        layout.addWidget(buttons)
        result = dialog.exec()
        if result == QDialog.Accepted:
            chosen = [info for info, box in zip(items, boxes) if box.isChecked()]
            for info in items:
                if info not in chosen:
                    self._forget(info)  # unticked: the user said no to that one
            return chosen
        return [] if result == 2 else None

    def restore(self, info: dict[str, Any] | None = None) -> bool:
        """Bring a recovery copy back as the current board (default: the single slot's)."""
        info = info if info is not None else self.pending()
        if info is None:
            return False
        try:
            self.session.load_text(Path(info["path"]).read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self.ui.app.main_window(), "Restore failed", str(exc))
            if info.get("key"):
                self.store.quarantine(info["key"])  # kept aside, never deleted, and not offered again
            return False
        original = info.get("scene_file")
        self.session.scene_path = Path(original) if original else None
        self.current_draft = info.get("draft") if not original else None
        cache = self.session.services.get("image_cache")
        if cache is not None:
            cache.clear()
        if info.get("key"):
            self.owned.add(info["key"])
            self.committed.add(info["key"])
            self.current_snapshot = info["key"]
        else:
            self.owns_recovery = True  # removed once the restored work is saved
        untouched = bool(info.get("untouched"))
        if untouched:  # only opened files (see _suspend_untouched): still nothing to save
            self.session.revision = self.session.saved_revision = 0
        else:
            self.session.mark_unsaved()
        files = self.session.services.get("files")
        if files is not None and (original or info.get("draft")):
            files.register_open(original or info["draft"])
        QTimer.singleShot(0, lambda: self.ui.app.run_command("navigation.frame_all"))
        what = "the board" if untouched else "unsaved work"
        self.ui.toast(f"Restored {what} from {info.get('saved_at', 'the last session')}")
        return True

    def _restore_many(self, infos: list[dict[str, Any]]) -> bool:
        """Restore several boards: the one open now becomes current again (an empty window shows the
        most recent); the rest join the Files list as boards with unsaved changes. True if one
        became current."""
        if not infos:
            return False
        current = self.session.scene_path
        current_key = rs.doc_id(str(Path(current).resolve())) if current else None
        # By the board's path, not the snapshot id: an older version set some aside under ids of their own.
        active = next((i for i in infos if current_key and i.get("scene_file")
                       and rs.doc_id(str(Path(i["scene_file"]).resolve())) == current_key), None)
        if active is None and current is None and not self.session.scene.nodes:
            active = max(infos, key=rs.recency)  # an empty window: show the one worked on last
        restored = self.restore(active) if active is not None else False
        files = self.session.services.get("files")
        for info in infos:
            board = info.get("scene_file") or info.get("draft")
            if info is active or files is None or not board:
                continue
            try:
                text = Path(info["path"]).read_text(encoding="utf-8")
            except OSError as exc:
                self.ui.toast(f"Could not restore {self._name(info)}: {exc}")
                if info.get("key"):
                    self.store.quarantine(info["key"])
                continue
            files.park_recovered(board, text)
            if info.get("key"):
                self.owned.add(info["key"])
                self.committed.add(info["key"])
            else:
                self._forget(info)  # an old single-slot copy: now held as a parked board
                self.park(board, text)
        return restored

    def offer(self) -> bool:
        """At startup: offer, in one dialog, the work of a session that didn't close cleanly."""
        if ws.is_child_window():
            return False  # a window opened by another one never claims its recovery copies
        items = self.collect(clean=False)
        if not items:
            return False
        chosen = self._choose(items, crash=True)
        if chosen is None:
            files = self.session.services.get("files")  # decide later: they wait in the Closed list
            if files is not None:
                files.close_quietly([i.get("scene_file") or i.get("draft") for i in items if i.get("key")])
                self._tell_shelved(self.shelve_leftovers(items))
            return False
        for info in items:
            if not any(info is c for c in chosen):
                self._forget(info)
        return self._restore_many(chosen)

    # ---- Session Resume -----------------------------------------------------------------

    @property
    def restore_mode(self) -> str:
        """What launch restores: "workspace", "list" or "empty" (migrated from the old checkbox)."""
        return ws.resolve_mode(self.ui.settings)

    @restore_mode.setter
    def restore_mode(self, value: str) -> None:
        if value in ws.MODES:
            self.ui.settings.setValue(ws.MODE_SETTING, value)

    @property
    def resume_enabled(self) -> bool:
        """The Resume Last Session checkbox: on exactly when the workspace is restored."""
        return self.restore_mode == ws.MODE_WORKSPACE

    @resume_enabled.setter
    def resume_enabled(self, value: bool) -> None:
        self.restore_mode = ws.MODE_WORKSPACE if value else ws.MODE_EMPTY
        self.ui.settings.setValue(RESUME_SETTING, bool(value))  # keeps an older pixelRef's checkbox in step

    def suspend(self) -> None:
        """Session Resume (on close): remember exactly what was open, without asking
        to save first. A saved file reopens as-is next launch; an Untitled board, or
        one with unsaved edits, is kept (with a thumbnail) so it can come back exactly
        as it was."""
        session = self.session
        self.wait()  # finish any in-flight background autosave before touching recovery state
        worth_keeping = session.unsaved or (session.scene_path is None and bool(session.scene.nodes))
        if not worth_keeping:
            self.clear()
            self.ui.settings.remove(RESUME_STATE_SETTING)
            return
        if not session.unsaved:
            self._suspend_untouched()
            return
        if session.scene_path is None:
            self.embed_thumbnail()
            if self.current_draft is not None:  # the next launch looks for the Untitled board in the slot
                self.discard(self.current_draft)
                self.current_draft = None
        self.autosaved_revision = -1  # force a fresh write now even if the revision hasn't moved
        self.autosave(background=False, extra_meta={"clean": True})
        path = str(session.scene_path) if session.scene_path else None
        self.ui.settings.set_json(RESUME_STATE_SETTING, {"path": path})

    def _suspend_untouched(self) -> None:
        """``suspend`` for an Untitled board made only by opening files: nothing is unsaved and no
        file has it, so it is written as a draft. A window that doesn't own the workspace (New
        Window) leaves what the owner remembers for the next launch alone."""
        files = self.session.services.get("files")
        if files is None or not files.workspace_owner():
            return
        self.embed_thumbnail()
        if self.autosave(extra_meta={"clean": True, "untouched": True}, force=True):
            self.ui.settings.set_json(RESUME_STATE_SETTING, {"path": None})
        else:  # nothing to come back to: don't point the next launch at it
            self.ui.settings.remove(RESUME_STATE_SETTING)

    def embed_thumbnail(self) -> dict[str, Any] | None:
        """Put a picture of the board in it, for the lists that show it before it is saved."""
        try:
            from .start import render_thumbnail

            section = render_thumbnail(self.ui.canvas)
        except Exception:  # noqa: BLE001  (never let a thumbnail failure block closing)
            section = None
        if section is None:
            self.session.scene.sections.pop("thumbnail", None)
        else:
            self.session.scene.sections["thumbnail"] = section
        return section

    def resumable_untitled(self) -> dict[str, Any] | None:
        """An Untitled draft kept from the last close, for the start panel to offer back.
        Only relevant while Session Resume itself is off (it reopens the draft
        automatically otherwise)."""
        if self.resume_enabled or self.last_session_is_empty():
            # last_session_is_empty() only ever turns True from a board that genuinely
            # had content: a no-op close (open pixelRef, close it right away) never
            # flips it back off, so it still points at the last *meaningful* session.
            return None
        info = self.pending()
        if info is None or not info.get("clean") or info.get("scene_file"):
            return None
        return info

    def last_session_is_empty(self) -> bool:
        """Whether no session has ever had anything on its board: the Resume Last
        Session checkbox has nothing to offer then. True only until some session
        actually has content (a board edited down to no items still counts); a later
        session that never touches anything doesn't reset this back to empty, so it
        keeps pointing at the last session that had something worth coming back to."""
        return not self.ui.settings.value(LAST_SESSION_HAD_CONTENT_SETTING, False, type=bool)

    def resume(self) -> bool:
        """At startup: bring back the workspace as the restore mode says, unsaved changes included.
        Kept changes that belong to no board in it go to the Closed list. True if a board was opened."""
        files = self.session.services.get("files")
        # Registers the saved Files list as dormant entries (nothing is loaded) and lets the
        # workspace start saving itself; a window that doesn't own the workspace gets nothing.
        restored = files.restore_workspace() if files is not None else 0
        if files is not None and not files.workspace_owner():
            files.windows.settled = True
        if files is not None and files.restored_window():
            return files.open_restored()  # a window that shows what another one, or the last session, gave it
        if files is None or not files.workspace_owner() or ws.is_child_window():
            return False
        # Before any board is opened, so that the one they belong to opens with them.
        shelved = self.shelve_leftovers(self.collect(clean=True))
        opened = False
        if self.restore_mode == ws.MODE_WORKSPACE:
            state = self.ui.settings.json_value(RESUME_STATE_SETTING)
            if not state:
                # Nothing unsaved in the current board: just reopen the one that was active.
                active = files.workspace_active() if restored else None
                opened = bool(active and files.can_open(active) and files.switch_to(active))
            else:
                path = state.get("path")
                if path is None:
                    # Was an Untitled/unsaved board: bring its exact draft back automatically.
                    opened = self.restore() if self.pending() is not None else False
                elif files.can_open(path):
                    opened = files.switch_to(path)
        opened = files.restore_windows() or opened  # the other windows of the last session
        opened = self._offer_slot() or opened
        self._tell_shelved(shelved)
        return opened

    def shelve_leftovers(self, infos: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Put kept changes that no open board has in the Closed list, marked as unsaved: there they
        are seen, and opening the board in any way brings them back, so nothing writes over them.
        Returns those that were moved (an older version's single slot stays where it is)."""
        shelved = []
        for info in infos:
            key, ident = info.get("key"), info.get("scene_file") or info.get("draft")
            if not key or not ident:
                continue
            if rs.doc_id(ident) != key:  # an older version put it aside under an id of its own
                ident = self._rehome(key, ident)
            if ident is not None and self.mark_closed(ident):
                shelved.append({**info, "board": ident})
        return shelved

    def _rehome(self, key: str, ident: str) -> str | None:
        """Give a snapshot the id of its board, or make it an Untitled board of its own when that
        board has another snapshot already."""
        snapshot = self.store.read(key)
        if snapshot is None:
            return None
        meta = dict(snapshot.meta)
        if any(path.exists() for path in self.store.files(ident)):
            meta["name"] = f"{meta.get('name') or default_name(ident)} (recovered)"
            ident = ws.new_draft()
            meta.update(scene_file=None, draft=ident)
        scene_file, meta_file = self.store.files(ident)
        try:
            shutil.copyfile(snapshot.scene_file, scene_file)
        except OSError:
            return None
        if not write_json(meta_file, meta):
            return None
        self.store.remove(key)
        return ident

    def _tell_shelved(self, shelved: list[dict[str, Any]]) -> None:
        """Say where they are, except for what has been opened meanwhile."""
        files = self.session.services.get("files")
        waiting = {b["path"] for b in files.closed_boards()}
        boards = [info["board"] for info in shelved if info["board"] in waiting]
        if not boards:
            return
        what = (f"Unsaved changes to {self._name(next(i for i in shelved if i['board'] == boards[0]))} are"
                if len(boards) == 1 else f"Unsaved changes to {len(boards)} boards are")
        self.ui.toast(f"{what} in the Closed list of the Files panel.", duration_ms=0,
                      actions=[("Reopen", lambda: self.ui.app.run_command("file.reopen", boards))])

    def _offer_slot(self) -> bool:
        """An older pixelRef's single slot has no snapshot of its own to keep in the Closed list (an
        Untitled board's autosave would write over it): ask up front, as before."""
        items = [info for info in self.collect(clean=True) if not info.get("key")]
        chosen = self._choose(items, crash=False) if items else None
        if chosen is None:
            return False
        for info in items:
            if not any(info is c for c in chosen):
                self._forget(info)
        return self._restore_many(chosen)


def activate_ui(ui: Any) -> None:
    from .board_windows import BoardWindows
    from .start import ThumbnailCache, thumbnail_image

    session = ui.session
    app = ui.app
    ui.declare_extension_point("file.openers", "FileOpener: open a foreign file type from File > Open, recents, argv and drops")
    ui.declare_extension_point("file.unlisted", "callable(path) -> bool: boards a plugin keeps for itself. They stay "
                               "out of the Files list, Recent and the saved workspace, and save themselves when left")
    recovery = RecoveryService(ui)
    ui.provide_service("recovery", recovery)
    ui.track(recovery.timer.stop)
    ui.track(recovery.dispose)

    def on_revision(event: Any) -> None:
        if event.payload.get("event") == "saved":
            recovery.autosaved_revision = session.revision
            recovery.clear()
            if (ident := _current_ident()) is not None:
                recovery.discard(ident)  # a copy made when it was parked goes too: it is saved now
        _note_draft_soon()

    ui.on("revision.changed", on_revision)

    # ---- Boards a plugin keeps for itself ("file.unlisted") --------------------------------------

    listed: dict[str, str | None] = {"last": None}  # the user's own board that was open last (None: Untitled)

    def unlisted(path: Any) -> bool:
        """Whether a plugin keeps this board for itself (an agent's session board, say)."""
        if not path:
            return False
        for check in ui.contributions("file.unlisted"):
            try:
                if check(str(path)):
                    return True
            except Exception:  # noqa: BLE001  (a broken check only means the board is listed)
                logging.getLogger(__name__).exception("A file.unlisted check failed")
        return False

    def note_listed() -> None:
        if not unlisted(session.scene_path):
            listed["last"] = _current_ident()

    def last_listed() -> str | None:
        """The user's own board that was open last (the open one, unless that is an unlisted board);
        None when it was an empty one or its file is gone."""
        path = listed["last"]
        if not path or _entry(path) is not None:
            return path
        return path if not ws.is_draft(path) and Path(path).is_file() else None

    def save_unlisted() -> bool:
        """Save the open board without asking when a plugin keeps it: no list would lead back to its
        unsaved changes. False for the user's own boards, and when it couldn't be saved."""
        path = session.scene_path
        if not unlisted(path):
            return False
        if session.unsaved:
            try:
                session.run("save_scene", str(path))
            except Exception:  # noqa: BLE001  (the caller asks what to do instead)
                logging.getLogger(__name__).exception("Saving %s failed", path)
                return False
        return True

    # Every successful open registers the file in this window's open-files list,
    # regardless of which code path opened it (plugin open_path, startup arg,
    # session resume). Registered before the panel activates so the panel's own
    # scene.opened refresh sees the updated registry.
    def on_opened(event: Any) -> None:
        path = event.payload.get("path")
        if path:
            _draft_got_file(Path(path))
            _register_open(Path(path))
        note_listed()
        if path:
            _mark_used()
            save_workspace()

    ui.on("scene.opened", on_opened)
    # A first save of an untitled scene (or Save As to a new path) creates a file this
    # window now holds open; without this it never appears in the Files panel.
    ui.on("scene.saved", on_opened)

    def on_replaced(_event: Any) -> None:
        # New / Open restart the revision count at 0: a stale autosaved revision would
        # otherwise skip autosaving the new document once its edits reach that number.
        recovery.autosaved_revision = 0
        _forget_replaced_draft()
        note_listed()
        _mark_used()
        save_workspace()
        _note_draft_soon()

    ui.on("document.replaced", on_replaced)

    # ---- Recent files -----------------------------------------------------------------------

    def _recent_setting() -> list[str]:
        value = ui.settings.value("recent_files", [])
        return [str(v) for v in ([value] if isinstance(value, str) else value or [])]

    def recent_files() -> list[str]:
        return [v for v in _recent_setting() if Path(v).exists() and not unlisted(v)]

    def add_recent(path: Path) -> None:
        if unlisted(path):
            return
        entry = str(Path(path).resolve())
        files = [f for f in recent_files() if f != entry]
        files.insert(0, entry)
        ui.settings.setValue("recent_files", files[:MAX_RECENT])

    def clear_recent() -> None:
        """Forget the recent files list."""
        ui.settings.setValue("recent_files", [])

    # ---- Open files (per-window registry, Notepad++-style) ------------------------------------

    class OpenFile:
        """One deliberately-open board in this window, with captured state for resuming."""

        __slots__ = ("path", "text", "camera", "unsaved", "name", "used", "image", "stamp")

        def __init__(self, path: str, name: str = "") -> None:
            self.path = path  # its identity: a resolved absolute path, or an Untitled board's id
            self.text: str | None = None  # captured scene text (for resuming)
            self.camera: dict[str, Any] | None = None  # captured camera state
            self.unsaved = False  # whether it had unsaved changes when captured (their text may be on disk only)
            self.name = name or default_name(path)
            self.used = 0  # when it was last the current board (time_ns): the switcher's order
            self.image: Any = None  # its picture when it was captured with changes the file doesn't have
            self.stamp: tuple[int, int] | None = None  # the state of the file those changes were made to

        @property
        def draft(self) -> bool:
            return ws.is_draft(self.path)

        @property
        def kept(self) -> bool:
            """Whether it holds something no file has."""
            return self.unsaved or self.draft

    open_files: list[OpenFile] = []  # insertion order is fixed; user can reorder
    # draft: the current board's id while it is Untitled and has something on it. disposable: an Untitled
    # board that isn't the user's work (the guide): it is dropped when left untouched.
    now: dict[str, Any] = {"draft": None, "disposable": False, "last_closed": [], "keep_session": False}

    def _entry(ident: str | None) -> OpenFile | None:
        return next((e for e in open_files if e.path == ident), None)

    def _find_entry(path: Path) -> OpenFile | None:
        return _entry(ws.board_ident(path))

    def _register_open(path: Any) -> None:
        """Add a board to the open-files registry if not already present."""
        ident = ws.board_ident(path)
        if not unlisted(ident) and _entry(ident) is None:
            open_files.append(OpenFile(ident))

    def _current_ident() -> str | None:
        """What the current board is known by; None for an Untitled one with nothing on it."""
        current = session.scene_path
        return str(Path(current).resolve()) if current else now["draft"]

    def _mark_used() -> None:
        entry = _entry(_current_ident())
        if entry is not None:
            entry.used = time.time_ns()

    # ---- Untitled boards in the list ----------------------------------------------------------

    def _free_name(name: str) -> str:
        """"Untitled", then "Untitled 2" and so on: what no other board in this window is called."""
        taken = {e.name for e in open_files if e.draft}
        if name not in taken:
            return name
        return next(f"Untitled {n}" for n in range(2, len(taken) + 3) if f"Untitled {n}" not in taken)

    def _note_draft() -> bool:
        """List the current Untitled board once there is something on it. True if that is new."""
        if session.scene_path is not None or now["draft"] is not None:
            return False
        if not (session.unsaved or (session.scene.nodes and not now["disposable"])):
            return False
        entry = OpenFile(ws.new_draft())
        entry.name = _free_name(entry.name)
        entry.used = time.time_ns()
        open_files.append(entry)
        now["draft"] = entry.path
        if not workspace_owner():
            recovery.current_draft = entry.path  # the single slot is the first window's
        note_listed()
        save_workspace()
        app.events.emit("files.changed", {})
        return True

    draft_timer = QTimer()
    draft_timer.setSingleShot(True)
    draft_timer.setInterval(0)
    draft_timer.timeout.connect(_note_draft)
    ui.track(draft_timer.stop)

    def _note_draft_soon() -> None:
        # Not at once: a board being loaded passes through states that look like an Untitled one.
        if session.scene_path is None and now["draft"] is None:
            draft_timer.start()

    ui.on_ui("canvas.refreshed", lambda _e: _note_draft_soon())

    def _forget_replaced_draft() -> None:
        """The document was replaced. An Untitled board that wasn't put aside first is gone."""
        entry, now["draft"], now["disposable"] = _entry(now["draft"]), None, False
        recovery.current_draft = None
        if entry is not None and entry.text is None:
            open_files.remove(entry)

    def _draft_got_file(path: Path) -> None:
        """The current Untitled board was saved: its place in the list becomes the file's."""
        entry, now["draft"] = _entry(now["draft"]), None
        if entry is None:
            return
        recovery.discard(entry.path)
        recovery.current_draft = None
        ident = ws.board_ident(path)
        if _entry(ident) is not None or unlisted(ident):
            open_files.remove(entry)
        else:
            entry.path, entry.name = ident, default_name(ident)

    def disposable_board() -> None:
        """The Untitled board just loaded isn't the user's work: leave it out of the lists, and let
        go of it when it is left, unless it gets changed."""
        now["disposable"] = True

    # ---- Leaving a board and coming back to it ------------------------------------------------

    def _capture_state() -> None:
        """Put the current board aside: its text (when no file has it) and its view."""
        if unlisted(session.scene_path):
            return
        ui.canvas.flush_pending()  # an edit still in flight would make a "clean" board dirty
        if session.scene_path is None:
            _note_draft()
        else:
            _register_open(session.scene_path)
        entry = _entry(_current_ident())
        if entry is None:
            return  # an Untitled board with nothing on it
        view = app.active_view()
        entry.camera = view.camera() if view is not None else None
        entry.used = time.time_ns()
        entry.unsaved = session.unsaved
        entry.image = None
        if entry.kept or not EVICT_CLEAN or not Path(entry.path).is_file():
            if entry.kept:
                entry.image = thumbnail_image(recovery.embed_thumbnail())
                entry.stamp = watcher.known if not entry.draft else None
            entry.text = session.serialize()  # nothing but this copy holds the board's state
            if entry.kept:  # and a crash must not lose it either: keep a copy on disk too
                recovery.park(entry.path, entry.text, len(session.scene.nodes), _snapshot_extra(entry))
                if entry.draft:
                    recovery.clear_slot()  # the single slot's copy of it is older
        else:
            entry.text = None  # clean and on disk: no serialization, nothing retained

    def _uncapture() -> None:
        """The board that was put aside stays the current one after all."""
        entry = _entry(_current_ident())
        if entry is None:
            return
        if entry.kept:
            recovery.adopt(entry.path)
            if entry.draft:
                recovery.current_draft = entry.path
        entry.text, entry.unsaved = None, False

    def _snapshot_extra(entry: OpenFile) -> dict[str, Any]:
        extra = {"name": entry.name, "camera": entry.camera, "untouched": not entry.unsaved}
        if entry.stamp is not None:  # the file as it was opened, not as it is now
            extra.update(disk_mtime_ns=entry.stamp[0], disk_size=entry.stamp[1])
        return extra

    def _text(entry: OpenFile) -> str | None:
        """The captured text of a board that was put aside, read back from its snapshot if need be."""
        if entry.text is None and entry.kept:
            recovery.wait()
            snapshot = recovery.snapshot_of(entry.path)
            if snapshot is not None:
                try:
                    return snapshot.scene_file.read_text(encoding="utf-8")
                except OSError:
                    return None
        return entry.text

    def _restore_state(entry: OpenFile, text: str) -> None:
        """Make a board that was put aside the current one again."""
        session.load_text(text, None if entry.draft else Path(entry.path))
        session.revision = session.saved_revision = 0
        if entry.draft:
            now["draft"] = recovery.current_draft = entry.path
        if entry.kept:
            recovery.adopt(entry.path)  # its snapshot is the current board's again
        if entry.unsaved:
            session.mark_unsaved()
        watcher.sync()
        if entry.stamp is not None:
            watcher.known = entry.stamp  # a change to the file since then is still news
        if EVICT_CLEAN:
            # The board is current now, so the session holds its state; a second copy as text is
            # dead weight (switching away captures it again if it needs one).
            entry.text, entry.unsaved = None, False
        _mark_used()
        note_listed()
        cache = session.services.get("image_cache")
        if cache is not None:
            cache.clear()
            ui.canvas.request_full_refresh()
        if entry.camera is not None:
            cam = entry.camera
            QTimer.singleShot(0, lambda: _restore_camera(cam))

    def _restore_camera(cam: dict[str, Any]) -> None:
        view = app.active_view()
        if view is not None:
            view.set_camera(cam["center"], cam["zoom"], cam["rotation"],
                            flip_x=cam["flip_x"], flip_y=cam["flip_y"])

    def _load_entry(entry: OpenFile) -> bool:
        """Make a listed board the current document. The one that was current must have been put
        aside or closed before."""
        if entry.kept or entry.text is not None:
            text = _text(entry)
            try:
                if text is None:
                    raise OSError("The copy of its unsaved changes can't be read")
                _restore_state(entry, text)
                return True
            except Exception as exc:  # noqa: BLE001  (loading is atomic: the open board is untouched)
                logging.getLogger(__name__).exception("Bringing back %s failed", entry.path)
                QMessageBox.warning(app.main_window(), "Unsaved Changes", f"{entry.name}\n\n{exc}\n\nThe copy "
                                    "is kept in the recovery folder, and the saved file is untouched.")
                recovery.store.quarantine(rs.doc_id(entry.path))
                entry.text, entry.unsaved, entry.image = None, False, None
                if entry.draft:
                    open_files.remove(entry)
                app.events.emit("files.changed", {})
                return False
        if not _open_file(entry.path, track_recent=False):
            return False
        apply_saved_camera(entry.path)  # a dormant or evicted entry's remembered view
        return True

    def _leave_current() -> bool:
        """The current board is about to make place for another: put it aside, unsaved changes and
        all. Asks nothing, except when a plugin's own board can't be saved."""
        ui.canvas.flush_pending()
        if unlisted(session.scene_path):
            return save_unlisted() or confirm_discard()
        _capture_state()
        return True

    def switch_to(path: str) -> bool:
        """Switch to an open board, or open a file. The current one is put aside, unsaved changes
        included, and comes back as it is now when you switch back."""
        target = ws.board_ident(path)
        if target == _current_ident():
            return True  # already the current board
        entry = _entry(target)
        if entry is None and (ws.is_draft(target) or windows.focus(target)):
            return False  # another window has it, and is in front now
        if (entry is None or not (entry.kept or entry.text is not None)) and not Path(target).is_file():
            _mark_missing(target)  # say so quietly, rather than failing with a dialog
            ui.status(f"File not found: {Path(target).name}")
            return False
        if entry is None and not unlisted(target):
            closed = recovery.snapshot_of(target)
            if closed is not None and closed.closed:
                return reopen([target])  # with the changes it was closed with
        if not _leave_current():
            return False
        loaded = _load_entry(entry) if entry is not None else _open_file(target, track_recent=False)
        if not loaded:
            _uncapture()
            return False
        ui.status(f"Switched to: {board_name(target)}")
        save_workspace()
        app.events.emit("files.changed", {})
        return True

    def board_name(ident: str) -> str:
        entry = _entry(ident)
        return entry.name if ws.is_draft(ident) and entry is not None else Path(ident).name

    def reorder_open_files(from_path: str, to_path: str) -> None:
        """Reorder the open-files registry (drag-and-drop)."""
        from_idx = next((i for i, e in enumerate(open_files) if e.path == from_path), None)
        to_idx = next((i for i, e in enumerate(open_files) if e.path == to_path), None)
        if from_idx is None or to_idx is None:
            return
        entry = open_files.pop(from_idx)
        open_files.insert(to_idx, entry)
        save_workspace()

    def open_files_list() -> list[str]:
        """The open files in registry order (Untitled boards have no file: see open_boards)."""
        return [e.path for e in open_files if not e.draft]

    def open_files_state() -> list[tuple[str, bool]]:
        """(path, unsaved) pairs of the open files in registry order."""
        return [(b["path"], b["unsaved"]) for b in open_boards() if not b["draft"]]

    def open_boards() -> list[dict[str, Any]]:
        """Every board open in this window, in list order: path (an Untitled board's id), name,
        draft, unsaved, active, used (time_ns) and camera."""
        current = _current_ident()
        return [{"path": e.path, "name": e.name, "draft": e.draft, "active": e.path == current,
                 "unsaved": session.unsaved if e.path == current else e.unsaved,
                 "used": e.used, "camera": e.camera} for e in open_files]

    thumbnails = ThumbnailCache()

    def board_image(ident: str) -> Any:
        """A board's picture (a QImage or None), with its unsaved changes when they are known."""
        entry = _entry(ident)
        if entry is not None and entry.image is not None:
            return entry.image
        if entry is None or entry.kept or entry.path == _current_ident():
            kept = thumbnails.get(str(recovery.store.files(ident)[0]))
            if kept is not None:
                return kept
        return None if ws.is_draft(ident) else thumbnails.get(ident)

    # ---- Persistent workspace -----------------------------------------------------------------
    # The saved Files list (paths, order, remembered views; never scene data). Entries restored
    # from it are dormant: OpenFile.text is None, so nothing loads until one is selected.

    lock = ws.OwnerLock(RecoveryService.recovery_dir() / "workspace.lock")
    ui.track(lock.release)
    workspace = {"ready": False, "written": None}

    def workspace_owner() -> bool:
        """Whether this process owns the saved workspace. Windows spawned by Open in New Window
        never do, and a second pixelRef launched on its own finds it held: neither saves."""
        return not ws.is_child_window() and lock.acquire()

    def workspace_active() -> str | None:
        data = ws.parse_manifest(ui.settings.json_value(ws.MANIFEST_SETTING), SCENE_EXTS)
        return None if unlisted(data["active"]) else data["active"]

    def _list_boards(boards: list[dict[str, Any]], claim_all: bool) -> int:
        """Register boards as dormant entries (nothing is loaded). Unsaved changes kept for them are
        taken over: those left on purpose, or with ``claim_all`` a crashed window's too."""
        added = 0
        for board in boards:
            ident = board["path"]
            if _entry(ident) is not None or unlisted(ident):
                continue
            entry = OpenFile(ident, board.get("name", ""))
            entry.camera, entry.used = board.get("camera"), board.get("used", 0)
            snapshot = recovery.snapshot_of(ident)
            if snapshot is not None and (claim_all or (snapshot.clean and not snapshot.closed)):
                snapshot = recovery.claim(ident)
                if snapshot is not None:
                    _from_snapshot(entry, snapshot)
            elif entry.draft:
                continue  # nothing is left of it (or a crash's copy, which is offered separately)
            open_files.append(entry)
            added += 1
        return added

    def _from_snapshot(entry: OpenFile, snapshot: rs.Snapshot) -> None:
        meta = snapshot.meta
        entry.unsaved = not meta.get("untouched")
        if entry.draft:
            entry.name = _free_name(str(meta.get("name") or "Untitled"))
        entry.camera = ws.clean_camera(meta.get("camera")) or entry.camera
        if isinstance(meta.get("disk_mtime_ns"), int) and isinstance(meta.get("disk_size"), int):
            entry.stamp = (meta["disk_mtime_ns"], meta["disk_size"])

    def restore_workspace() -> int:
        """Register the saved Files list as dormant entries, honouring the startup mode, and let
        the workspace start saving itself. Returns how many entries were restored."""
        workspace["ready"] = True  # until now a startup event could overwrite what is being restored
        windows.start()
        given = windows.given
        if given is not None:  # started to show these boards
            added = _list_boards(given["boards"], claim_all=True)
        elif not workspace_owner() or recovery.restore_mode == ws.MODE_EMPTY:
            added = 0
        else:
            raw = ui.settings.json_value(ws.MANIFEST_SETTING)
            data = ws.parse_manifest(raw, SCENE_EXTS)
            added = _list_boards(data["files"], claim_all=False)
            if isinstance(raw, dict) and recovery.restore_mode == ws.MODE_WORKSPACE:
                windows.place(raw.get("geometry"), raw.get("maximized") is True)
        windows.publish()
        if added:
            app.events.emit("files.changed", {})
            check_availability()
        return added

    def can_open(path: str) -> bool:
        """Whether a listed board can be shown: its file is there, or its content is kept."""
        entry = _entry(ws.board_ident(path))
        if entry is not None and (entry.kept or entry.text is not None):
            return True
        return not ws.is_draft(path) and Path(path).exists()

    def open_restored() -> bool:
        """Show the boards this window was started for."""
        given = windows.given or {}
        windows.place(given.get("geometry"), bool(given.get("maximized")))
        order = [given.get("active"), *(b["path"] for b in given.get("boards", ()))]
        return any(switch_to(path) for path in order if path and can_open(path))

    def dormant_files() -> list[str]:
        """Open files whose scene is not held in memory (restored, never loaded or evicted)."""
        current = session.scene_path
        current = str(Path(current).resolve()) if current else None
        return [e.path for e in open_files if e.text is None and e.path != current and not e.kept]

    def apply_saved_camera(path: str) -> bool:
        """After a dormant entry has loaded, put the view back where it was left (once)."""
        entry = _find_entry(Path(path))
        if entry is None or entry.text is not None or entry.camera is None:
            return False
        cam, entry.camera = entry.camera, None
        QTimer.singleShot(0, lambda: _restore_camera(cam))
        return True

    def register_open_path(path: str) -> None:
        """List a board restored from recovery (a file, or an Untitled board's id) as open."""
        _register_open(path)
        if ws.is_draft(path) and session.scene_path is None:
            now["draft"] = path
        save_workspace()
        app.events.emit("files.changed", {})

    def park_recovered(path: str, text: str) -> None:
        """List a board recovered from a snapshot as parked with unsaved changes."""
        _register_open(path)
        entry = _entry(ws.board_ident(path))
        if entry is None:
            return  # a plugin keeps this board for itself
        entry.text, entry.unsaved = text, True
        save_workspace()
        app.events.emit("files.changed", {})

    def save_workspace() -> bool:
        """Write what this window has open, if it changed: its record for the other windows and, in
        the window that owns it, the manifest. Cheap: no scene is serialized."""
        if not workspace["ready"]:
            return False
        windows.publish()
        if not workspace_owner():
            return False
        current = session.scene_path
        active = str(Path(current).resolve()) if current else None
        if unlisted(active):  # the next launch opens the user's own board, not a plugin's
            active = last_listed()
            active = None if ws.is_draft(active) else active
        view = app.active_view()
        shown = str(Path(session.scene_path).resolve()) if session.scene_path else None
        # Not the current Untitled board: on closing it goes to the single slot, and comes back from there.
        entries = [(e.path, view.camera() if (e.path == shown and view is not None) else e.camera)
                   for e in open_files if e.path != now["draft"]]
        untitled = session.scene_path is None and bool(session.scene.nodes or session.unsaved)
        manifest = ws.build_manifest(entries, active, untitled)
        dumped = ws.dumps(manifest)
        if dumped == workspace["written"]:
            return False
        ui.settings.set_json(ws.MANIFEST_SETTING, {**manifest, "window": windows.id, **windows.placement()})
        workspace["written"] = dumped
        return True

    # ---- Missing files ------------------------------------------------------------------------
    # Whether each listed file still exists is learnt on a worker thread (a dead network share can
    # block for a long time), cached, and re-checked at most every AVAILABILITY_TTL seconds. An
    # unavailable file stays in the list and in the saved workspace: the drive may come back.

    availability: dict[str, Any] = {"known": {}, "checked": {}, "thread": None, "again": False}
    availability_signals = _AvailabilitySignals()

    def _availability_done(result: dict) -> None:
        availability["thread"] = None
        now, changed = time.monotonic(), False
        for path, present in result.items():
            changed |= availability["known"].get(path) != present
            availability["known"][path] = present
            availability["checked"][path] = now
        if changed:
            app.events.emit("files.availability_changed", {})
        if availability["again"]:  # a forced check arrived while this one ran: look again
            availability["again"] = False
            check_availability(force=True)

    availability_signals.done.connect(_availability_done)

    def check_availability(force: bool = False) -> bool:
        """Start a background look at which listed files exist (those not checked recently, or all
        with ``force``). Returns False when there was nothing to do or a check is running."""
        if availability["thread"] is not None:
            availability["again"] = availability["again"] or force
            return False
        now = time.monotonic()
        stale = [e.path for e in open_files if not e.draft
                 if force or now - availability["checked"].get(e.path, float("-inf")) > AVAILABILITY_TTL]
        if not stale:
            return False

        def run() -> None:
            availability_signals.done.emit({p: Path(p).is_file() for p in stale})

        availability["thread"] = threading.Thread(target=run, name="pixelref-availability", daemon=True)
        availability["thread"].start()
        return True

    def wait_availability() -> None:
        """Finish a running availability check now (tests)."""
        while (thread := availability["thread"]) is not None:
            thread.join()
            QApplication.sendPostedEvents(availability_signals)

    def file_missing(path: str) -> bool:
        """True only when the file is known to be missing (unknown counts as present)."""
        return availability["known"].get(str(path)) is False

    def _mark_missing(path: str) -> None:
        availability["known"][path] = False
        availability["checked"][path] = time.monotonic()
        app.events.emit("files.availability_changed", {})

    def relocate_file(old_path: str, new_path: str | None = None) -> bool:
        """Point a listed (typically missing) file at its new location, keeping its place in the
        list and its colour. If the new location is already listed, the old entry just goes."""
        entry = next((e for e in open_files if ws.path_key(e.path) == ws.path_key(old_path)), None)
        if entry is None:
            return False
        if entry.path == _current_key():
            ui.status("This is the open board: use Save As to put it somewhere new")
            return False
        if new_path is None:
            new_path, _ = QFileDialog.getOpenFileName(app.main_window(), "Locate File",
                                                      str(Path(entry.path).parent), SCENE_FILTER)
            if not new_path:
                return False
        target = Path(new_path)
        if target.suffix.lower() not in SCENE_EXTS or not target.is_file():
            ui.status(f"Not a scene file: {target.name}")
            return False
        new_key = str(target.resolve())
        if windows.focus(new_key):
            return False  # open in another window
        old_key = entry.path
        existing = next((e for e in open_files if e.path == new_key and e is not entry), None)
        if existing is not None:
            open_files.remove(entry)  # already listed: no duplicate
        else:
            entry.path, entry.name = new_key, default_name(new_key)
        mapping = _load_colors()
        moved = mapping.pop(ws.path_key(old_key), None)
        if moved and ws.path_key(new_key) not in mapping:
            mapping[ws.path_key(new_key)] = moved
        if moved is not None:
            _store_colors(mapping)
        availability["known"].pop(old_key, None)
        availability["known"][new_key] = True
        availability["checked"][new_key] = time.monotonic()
        save_workspace()
        app.events.emit("files.changed", {})
        app.events.emit("files.color_changed", {"path": new_key})
        ui.status(f"Located: {target.name}")
        return True

    def in_library(path: str) -> bool:
        """Whether a board is kept in the Board Library's own folder (rather than saved elsewhere)."""
        library = ui.service("library")
        return library is not None and not ws.is_draft(path) and library.is_own(path)

    def has_kept_changes(path: str) -> bool:
        return recovery.snapshot_of(ws.board_ident(path)) is not None

    def file_renamed(old: str, new: str, tell: bool = True) -> None:
        """A board's file was given a new name in pixelRef: whatever knows it by the old one follows,
        and the board stays open as it is, unsaved changes included."""
        old_key, new_key = ws.board_ident(old), ws.board_ident(new)
        entry = next((e for e in open_files if ws.path_key(e.path) == ws.path_key(old_key)), None)
        if entry is not None:
            old_key = entry.path
        holder = windows.holder(old_key) if tell else None
        current = session.scene_path is not None and ws.path_key(_current_key()) == ws.path_key(old_key)
        if current:
            session.scene_path = Path(new_key)
            known = watcher.known
            watcher.sync()
            watcher.known = known  # a change made outside meanwhile is still noticed
        if entry is not None:
            entry.path, entry.name = new_key, default_name(new_key)
        if holder is None:  # else that window has them
            recovery.renamed(old_key, new_key)
        if tell:
            # Not recent_files(): that leaves out what isn't there, as the old name is by now.
            ui.settings.setValue("recent_files", [new_key if ws.path_key(f) == ws.path_key(old_key) else f
                                                  for f in _recent_setting()])
            known_closed = closed_list.items()
            if any(ws.path_key(b["path"]) == ws.path_key(old_key) for b in known_closed):
                closed_list.remove([b["path"] for b in known_closed])
                closed_list.add([{**b, "path": new_key, "name": default_name(new_key)}
                                 if ws.path_key(b["path"]) == ws.path_key(old_key) else b for b in known_closed])
            mapping = _load_colors()
            color = mapping.pop(ws.path_key(old_key), None)
            if color:
                mapping[ws.path_key(new_key)] = color
                _store_colors(mapping)
        availability["known"].pop(old_key, None)
        if holder is not None:
            windows.tell_renamed(holder["id"], old_key, new_key)
        save_workspace()
        windows.publish()
        app.events.emit("files.changed", {})
        if current:
            app.update_titles()

    # ---- Colour labels ------------------------------------------------------------------------
    # A global path -> colour map in settings: independent of which files are open, and of the
    # document. Changing one touches nothing but that map and the row's colour strip.

    colors: dict[str, dict[str, str] | None] = {"map": None}

    def _load_colors() -> dict[str, str]:
        return ws.parse_colors(ui.settings.json_value(ws.COLORS_SETTING))

    def file_colors() -> dict[str, str]:
        """Path key -> colour name for every labelled file (cached; read once)."""
        if colors["map"] is None:
            colors["map"] = _load_colors()
        return dict(colors["map"])

    def file_color(path: str) -> str | None:
        if colors["map"] is None:
            file_colors()
        return colors["map"].get(ws.path_key(str(path)))

    def _store_colors(mapping: dict[str, str]) -> None:
        keep = [e.path for e in open_files] + recent_files()
        mapping = ws.prune_colors(mapping, keep)
        ui.settings.set_json(ws.COLORS_SETTING, mapping)
        colors["map"] = mapping

    def set_color(path: str | None = None, color: str | None = None) -> bool:
        """Label a file (default: the current one) with a colour from the palette
        (blue, green, yellow, orange, purple, pink); an empty colour removes the label."""
        target = ws.board_ident(path) if path else _current_key()
        if target is None or ws.is_draft(target):
            ui.status("The scene hasn't been saved to a file yet")
            return False
        if color and color not in ws.PALETTE:
            ui.status(f"Unknown colour: {color}")
            return False
        mapping = _load_colors()  # re-read: another window may have labelled a file meanwhile
        key = ws.path_key(target)
        if color:
            mapping.pop(key, None)  # re-inserting makes it the newest, so pruning forgets it last
            mapping[key] = color
        else:
            mapping.pop(key, None)
        _store_colors(mapping)
        app.events.emit("files.color_changed", {"path": target})
        return True

    def clear_color(path: str | None = None) -> bool:
        """Remove a file's colour label (default: the current file)."""
        return set_color(path, None)

    # ---- Closing and reopening boards ---------------------------------------------------------
    # Closing never asks. A closed board goes to the Closed list; its unsaved changes stay in its
    # snapshot until it is reopened, saved or discarded, however long that takes.

    closed_list = ClosedList(RecoveryService.recovery_dir() / "windows")

    def _current_key() -> str | None:
        current = session.scene_path
        return str(Path(current).resolve()) if current else None

    def _empty_document() -> None:
        session.run("new_scene")
        view = app.active_view()
        if view is not None:
            view.set_camera([0.0, 0.0], 1.0, 0.0)
        recovery.clear()

    def _changed_list(message: str = "") -> None:
        save_workspace()
        app.events.emit("files.changed", {})
        if message:
            ui.status(message)

    def _shelve(entries: list[OpenFile]) -> bool:
        """Move boards that were put aside to the Closed list. Any whose unsaved changes can't be
        kept are asked about; False (and nothing is closed) when the user cancels that."""
        done: list[OpenFile] = []
        failed: list[OpenFile] = []
        for entry in entries:
            if entry.draft and not entry.unsaved:
                recovery.discard(entry.path)  # only opened files, never changed: nothing to come back to
            elif entry.kept:
                kept = recovery.close_board(entry.path, entry.text, _snapshot_extra(entry))
                (done if kept else failed).append(entry)
        if failed and not confirm_close_all(include_current=False, entries=failed):
            for entry in done:
                recovery.claim(entry.path)
            return False
        for entry in failed:
            recovery.discard(entry.path)  # saved or discarded just now
        plain = [e for e in entries if not e.draft and e not in done]
        if plain:
            closed_list.add([{"path": e.path, "camera": e.camera, "used": time.time_ns()} for e in plain])
        return True

    def _close(entries: list[OpenFile], show: OpenFile | None, leaving: bool, quiet: bool = False) -> bool:
        """Close boards. With ``leaving`` the board shown now goes too, and ``show`` takes its place
        (None: the empty board). Nothing is asked, and nothing is lost."""
        before = list(open_files)
        if leaving and not _leave_current():
            return False
        count = len(open_files)
        open_files[:] = [e for e in open_files if e not in entries]
        if not _shelve(entries):
            open_files[:] = before
            if leaving:
                _uncapture()
            return False
        now["last_closed"] = [e.path for e in sorted(entries, key=lambda e: -e.used) if e.unsaved or not e.draft]
        if leaving:
            if show is None or not _load_entry(show):
                _empty_document()
        dirty = [e for e in entries if e.unsaved]
        gone = count - len(open_files)
        _changed_list(f"Closed: {board_name_of(entries[0])}" if gone == 1 else f"Closed {gone} boards" if gone else "")
        if quiet or not now["last_closed"] or not (dirty or gone > 1):
            return True
        what = f"Closed {board_name_of(entries[0])}." if gone == 1 else f"Closed {gone} boards."
        kept = {0: "", 1: " Its unsaved changes are kept." if gone == 1 else " 1 has unsaved changes, which are kept."}
        actions = [("Reopen", lambda paths=list(now["last_closed"]): app.run_command("file.reopen", paths))]
        if dirty:
            actions.insert(0, ("Save" if len(dirty) == 1 else f"Save {len(dirty)}",
                               lambda paths=[e.path for e in dirty]: app.run_command("file.save_closed", paths)))
        ui.toast(what + kept.get(len(dirty), f" {len(dirty)} have unsaved changes, which are kept."),
                 duration_ms=CLOSED_NOTICE_MS, actions=actions)
        return True

    def board_name_of(entry: OpenFile) -> str:
        return entry.name if entry.draft else Path(entry.path).name

    def close_file(path: str | None = None) -> bool:
        """Close a board (default: the current one). Nothing is asked: unsaved changes are kept in the
        Closed list. If it is the current one the next board in the list (else the previous) takes
        its place, and with none left the empty board and start screen show."""
        ui.canvas.flush_pending()
        _note_draft()
        target = ws.board_ident(path) if path else _current_ident()
        if target is None:  # nothing on this board: closing it leads back to the one used before
            last = max(open_files, key=lambda e: e.used, default=None)
            return switch_to(last.path) if last is not None else True
        entry = _entry(target)
        if entry is None:
            return False
        index = open_files.index(entry)
        rest = open_files[index + 1:index + 2] or open_files[max(0, index - 1):index]
        return _close([entry], rest[0] if rest else None, leaving=target == _current_ident())

    def close_others(path: str | None = None) -> bool:
        """Close every board except ``path`` (default: the current one), keeping unsaved changes."""
        ui.canvas.flush_pending()
        _note_draft()
        keep = _entry(ws.board_ident(path) if path else _current_ident())
        if keep is None:
            return False
        others = [e for e in open_files if e is not keep]
        return _close(others, keep, leaving=keep.path != _current_ident()) if others else True

    def close_all() -> bool:
        """Close every board, keeping unsaved changes, and leave the empty board and start screen."""
        ui.canvas.flush_pending()
        _note_draft()
        return _close(list(open_files), None, leaving=True) if open_files else True

    def close_quietly(paths: list[str]) -> None:
        """At startup: take boards off the list, because a crash's changes to them wait in the Closed list."""
        keys = {ws.path_key(p) for p in paths if p}
        entries = [e for e in open_files if ws.path_key(e.path) in keys]
        if entries:
            show = max((e for e in open_files if e not in entries), key=lambda e: e.used, default=None)
            _close(entries, show, leaving=any(e.path == _current_ident() for e in entries), quiet=True)
            now["last_closed"] = []

    def closed_boards() -> list[dict[str, Any]]:
        """The Closed list: boards with unsaved changes first (all of them), then those closed
        lately without. Each has path, name, draft, unsaved and closed (time_ns)."""
        busy = {ws.path_key(e.path) for e in open_files} | windows.held()
        found = []
        for snapshot in recovery.closed_boards():
            if ws.path_key(snapshot.path) not in busy:
                found.append({"path": snapshot.path, "draft": ws.is_draft(snapshot.path), "unsaved": True,
                              "name": snapshot.meta.get("name") or default_name(snapshot.path),
                              "closed": snapshot.meta.get("closed_ns") or 0})
        busy |= {ws.path_key(b["path"]) for b in found}
        for board in closed_list.items():
            if ws.path_key(board["path"]) not in busy and not unlisted(board["path"]):
                found.append({"path": board["path"], "draft": False, "unsaved": False, "name": board["name"],
                              "closed": board["used"]})
        return found

    def _take_back(ident: str) -> OpenFile | None:
        """List a closed board (or a file) as open again, with its kept changes; nothing is loaded."""
        entry = _entry(ident)
        if entry is not None:
            return entry
        entry = OpenFile(ident)
        known = closed_list.remove([ident])
        if known:
            entry.camera = known[0]["camera"]
        snapshot = recovery.snapshot_of(ident)
        if snapshot is not None and snapshot.closed:
            snapshot = recovery.claim(ident)
            if snapshot is None:
                return None
            _from_snapshot(entry, snapshot)
        elif entry.draft or not Path(ident).is_file():
            return None
        open_files.append(entry)
        return entry

    def _tell_kept(entry: OpenFile) -> None:
        """A closed board was opened with the changes it was closed with: say so."""
        if entry.draft or not session.unsaved:
            return
        changed = entry.stamp is not None and stamp_of(Path(entry.path)) not in (None, entry.stamp)
        ui.toast(f"{Path(entry.path).name} came back with its unsaved changes."
                 + (" The file has changed since." if changed else ""), duration_ms=CLOSED_NOTICE_MS,
                 actions=[("Use Saved Version", lambda: app.run_command("file.discard_changes", entry.path))])

    def reopen(paths: list[str] | str | None = None) -> bool:
        """Open closed boards again, unsaved changes included (default: what was closed last, all of
        it if it was closed together). The first one becomes the current board."""
        if isinstance(paths, str):
            paths = [paths]
        if paths is None:
            closed = {b["path"]: b["closed"] for b in closed_boards()}
            paths = [p for p in now["last_closed"] if p in closed]
            if not paths and closed:
                paths = [max(closed, key=closed.get)]
        elsewhere = [p for p in map(ws.board_ident, paths) if windows.focus(p)]
        paths = [p for p in map(ws.board_ident, paths) if p not in elsewhere]
        if elsewhere and not paths:
            return False  # shown in the window that has it
        if not paths:
            ui.status("No closed board to reopen")
            return False
        entries = [e for e in map(_take_back, paths) if e is not None]
        now["last_closed"] = []
        if not entries:
            ui.status(f"File not found: {Path(paths[0]).name}")
            return False
        shown = switch_to(entries[0].path)
        _changed_list(f"Reopened: {board_name_of(entries[0])}" if len(entries) == 1
                      else f"Reopened {len(entries)} boards")
        if shown:
            _tell_kept(entries[0])
        return shown

    def save_closed(paths: list[str] | str) -> int:
        """Save the unsaved changes of closed boards to their files; they stay closed. An Untitled
        one is opened, because it needs a name. Returns how many were saved."""
        saved = 0
        for ident in map(ws.board_ident, [paths] if isinstance(paths, str) else list(paths)):
            snapshot = recovery.snapshot_of(ident)
            if snapshot is None or not snapshot.closed:
                continue
            entry = OpenFile(ident)
            _from_snapshot(entry, snapshot)
            if entry.draft:
                back = _current_ident()
                if reopen([ident]) and save_as():
                    saved += 1
                    if len(open_files) > 1 or back is None:
                        _close([_entry(_current_ident())], _entry(back), leaving=True, quiet=True)
                continue
            if _write_entry(entry):
                saved += 1
                closed_list.add([{"path": entry.path, "camera": entry.camera, "used": time.time_ns()}])
        if saved:
            _changed_list(f"Saved {saved} closed board{'s' if saved != 1 else ''}")
        return saved

    def discard_changes(path: str | None = None, confirm: bool = True) -> bool:
        """Throw away a board's unsaved changes, open or closed (default: the current board), and go
        back to its saved file. An Untitled board has none, so it goes altogether. Asks first."""
        ident = ws.board_ident(path) if path else _current_ident()
        if ident is None:
            return False
        ui.canvas.flush_pending()
        entry, draft = _entry(ident), ws.is_draft(ident)
        snapshot = recovery.snapshot_of(ident) if entry is None else None
        if entry is None and (snapshot is None or not snapshot.closed):
            return False
        name = board_name_of(entry) if entry is not None else snapshot.meta.get("name") or Path(ident).name
        text = (f"{name} was never saved. Delete it?" if draft
                else f"Discard the unsaved changes to {name} and go back to the saved file?")
        if confirm and QMessageBox.question(app.main_window(), "Discard Unsaved Changes", text,
                                            QMessageBox.Discard | QMessageBox.Cancel,
                                            QMessageBox.Cancel) != QMessageBox.Discard:
            return False
        if entry is None:
            recovery.forget_closed(ident)
            closed_list.add([] if draft else [{"path": ident, "used": time.time_ns()}])
        elif ident == _current_ident():
            if draft:
                index = open_files.index(entry)
                open_files.remove(entry)
                recovery.discard(ident)
                rest = open_files[index:index + 1] or open_files[max(0, index - 1):index]
                if not rest or not _load_entry(rest[0]):
                    _empty_document()
                recovery.clear_slot()
            elif not open_for_reload(Path(ident)):
                return False
            else:
                recovery.discard(ident)
        else:
            entry.text, entry.unsaved, entry.image, entry.stamp = None, False, None, None
            recovery.discard(ident)
            if draft:
                open_files.remove(entry)
        _changed_list(f"Discarded: {name}")
        return True

    def forget_closed(path: str) -> bool:
        """Take a board off the Closed list. One with unsaved changes is asked about first."""
        ident = ws.board_ident(path)
        snapshot = recovery.snapshot_of(ident)
        if snapshot is not None and snapshot.closed and not discard_changes(ident):
            return False
        closed_list.remove([ident])
        _changed_list()
        return True

    # ---- Saving several boards ----------------------------------------------------------------

    def _write_entry(entry: OpenFile) -> bool:
        """Save a board that isn't the current one to its file."""
        file = Path(entry.path)
        disk = stamp_of(file)
        if entry.stamp is not None and disk not in (None, entry.stamp) and QMessageBox.question(
                app.main_window(), "File Changed on Disk",
                f"{file.name} was changed outside pixelRef since you opened it.\n\n"
                "Saving will overwrite those changes. Save anyway?",
                QMessageBox.Yes | QMessageBox.Cancel, QMessageBox.Cancel) != QMessageBox.Yes:
            return False
        try:
            text = _text(entry)
            if text is None:
                raise OSError("The copy of its unsaved changes can't be read")
            session.format.write_text(entry.path, text)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(app.main_window(), "Save failed", f"{file.name}\n\n{exc}")
            return False
        entry.text, entry.unsaved, entry.image, entry.stamp = None, False, None, None
        recovery.discard(entry.path)
        recovery.forget_closed(entry.path)
        return True

    def save_all() -> int:
        """Save every open board with unsaved changes. Untitled ones are shown one by one, to be
        given a name; cancelling that skips the board. Returns how many were saved."""
        ui.canvas.flush_pending()
        _note_draft()
        back, saved = _current_ident(), 0
        if session.scene_path is not None and session.unsaved:
            saved += bool(save())
        for entry in [e for e in open_files if e.unsaved and not e.draft and e.path != back]:
            saved += _write_entry(entry)
        for draft in [e.path for e in open_files if e.draft]:
            if switch_to(draft) and save_as():
                saved += 1
                back = _current_ident() if back == draft else back
        if back is not None:
            switch_to(back)
        _changed_list(f"Saved {saved} board{'s' if saved != 1 else ''}" if saved else "Nothing to save")
        return saved

    # ---- Confirmations ------------------------------------------------------------------------

    def confirm_discard() -> bool:
        reply = QMessageBox.question(
            app.main_window(), "Unsaved Changes", "Save changes to the current scene?",
            QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel, QMessageBox.Save,
        )
        if reply == QMessageBox.Save:
            save()
            return not session.unsaved
        return reply == QMessageBox.Discard

    def may_discard() -> bool:
        """Something else is about to be shown instead of the current board. It is put aside with its
        unsaved changes, so there is nothing to ask (False only when a plugin's board can't be saved)."""
        return _leave_current()

    def confirm_close_all(include_current: bool = True, entries: list[OpenFile] | None = None) -> bool:
        """Ask about every open file with unsaved changes (checkboxes, default checked).

        ``include_current`` leaves the current board out (Session Resume protects it separately);
        ``entries`` limits the question to a subset of the open files (default: all).
        Returns True to proceed with closing (after saving/discarding as chosen),
        False if the user cancelled.
        """
        ui.canvas.flush_pending()
        # Collect files with unsaved changes: the current session plus captured entries.
        dirty: list[tuple[str, str | None, OpenFile | None]] = []  # (display, text, entry)
        current = session.scene_path
        if include_current and session.unsaved and not save_unlisted():
            name = Path(current).name if current else "Untitled"
            dirty.append((name, None, None))  # None text = save via the normal save() path
        for entry in (open_files if entries is None else entries):
            if entry.kept:
                if current is not None and Path(current).resolve() == Path(entry.path):
                    continue  # already listed above
                dirty.append((board_name_of(entry), entry.text, entry))
        if not dirty:
            return True
        if len(dirty) == 1:
            # Single file: the classic Save/Discard/Cancel prompt (also what tests
            # mock via QMessageBox.question).
            name, text, entry = dirty[0]
            reply = QMessageBox.question(
                app.main_window(), "Unsaved Changes",
                f"Save changes to {name}?",
                QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel,
                QMessageBox.Save,
            )
            if reply == QMessageBox.Cancel:
                return False
            if reply == QMessageBox.Save:
                if entry is None:
                    if not save():
                        return False  # save_as was cancelled: don't lose the choice
                elif not _save_put_aside(entry):
                    return False
            return True

        dialog = QDialog(app.main_window())
        dialog.setWindowTitle("Unsaved Changes")
        layout = QVBoxLayout(dialog)
        layout.addWidget(QLabel("The following files have unsaved changes.\n"
                                "Tick the ones you want to save before closing:"))
        boxes: list[QCheckBox] = []
        for name, _text, _entry in dirty:
            box = QCheckBox(name)
            box.setChecked(True)
            boxes.append(box)
            layout.addWidget(box)
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Discard
                                   | QDialogButtonBox.Cancel, dialog)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        reply = dialog.exec()
        if reply == QDialog.Rejected:
            return False
        if reply == QDialog.Accepted:  # Save
            for (name, text, entry), box in zip(dirty, boxes):
                if not box.isChecked():
                    continue
                if entry is None:
                    if not save():
                        return False  # save_as was cancelled: don't lose the choice
                elif not _save_put_aside(entry):
                    return False
        return True

    def _save_put_aside(entry: OpenFile) -> bool:
        if not entry.draft:
            return _write_entry(entry)
        path, _ = QFileDialog.getSaveFileName(app.main_window(), f"Save {entry.name} As",
                                              str(save_dir(ui.settings) / f"{fun_name(ui.settings)}{SCENE_EXT}"),
                                              SCENE_FILTER)
        if not path:
            return False
        try:
            session.format.write_text(path, _text(entry) or "")
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(app.main_window(), "Save failed", f"{entry.name}\n\n{exc}")
            return False
        add_recent(Path(path))
        return True

    # ---- Commands -----------------------------------------------------------------------------

    def new() -> None:
        """New, empty board. The current one stays in the Files list, unsaved changes included."""
        if not _leave_current():
            return
        _empty_document()
        app.events.emit("files.changed", {})
        ui.status("New scene")

    def open_path(path: str, confirm: bool = True, track_recent: bool = True) -> bool:
        """Open a board file. The current board stays in the Files list with its unsaved changes
        (``confirm=False``: it was dealt with already, and is simply replaced). A board that is open
        already is shown, in its own window; one that was closed with unsaved changes has them again."""
        ident = ws.board_ident(path)
        entry = _entry(ident)
        if ident == _current_ident() and confirm:
            add_recent(Path(path))
            ui.status(f"Already open: {Path(path).name} (F5 reloads it from disk)")
            return True
        if ident != _current_ident():
            if entry is None and windows.focus(ident):
                return False
            closed = recovery.snapshot_of(ident) if entry is None else None
            if closed is not None and closed.closed and not unlisted(ident):
                entry = _take_back(ident)
            if entry is not None and (confirm or entry.kept):
                if not (switch_to(ident) if confirm else _load_entry(entry)):
                    return False
                if track_recent:
                    add_recent(Path(path))
                if closed is not None:
                    _tell_kept(entry)
                return True
        if confirm and not _leave_current():
            return False
        if not _open_file(path, track_recent):
            if confirm:
                _uncapture()
            return False
        closed_list.remove([ident])
        app.events.emit("files.changed", {})
        return True

    def _open_file(path: str, track_recent: bool = True) -> bool:
        """Read a board from disk into this window, in place of the current one."""
        opener = opener_for(path)
        try:
            if opener is None:
                session.run("open_scene", str(path))
            elif not opener.open(str(path)):  # the opener already reported why
                return False
        except Exception as exc:  # noqa: BLE001  (opening is atomic: the open scene is untouched)
            QMessageBox.critical(app.main_window(), "Open failed", f"{path}\n\n{exc}")
            return False
        cache = session.services.get("image_cache")
        if cache is not None:
            cache.clear()
            ui.canvas.request_full_refresh()
        recovery.clear()
        if track_recent:
            add_recent(Path(path))

        def framed() -> None:
            app.run_command("navigation.frame_all")
            if opener is not None and opener.opened is not None:
                opener.opened(str(path))  # after framing, which sets its own status

        QTimer.singleShot(0, framed)
        ui.status(f"Loaded: {Path(path).name}")
        return True

    def openers() -> list[FileOpener]:
        return list(ui.contributions("file.openers"))

    def opener_for(path: Any) -> FileOpener | None:
        """The plugin-provided opener for a foreign file type (None for pixelRef scenes)."""
        suffix = Path(str(path)).suffix.lower()
        return next((o for o in openers() if suffix in o.extensions), None)

    def open_filter() -> str:
        """'All supported files' first, then one entry per kind, as Qt filter text."""
        kinds = [("pixelRef Scene", SCENE_EXTS)] + [(o.label, o.extensions) for o in openers()]
        patterns = lambda exts: " ".join(f"*{e}" for e in exts)  # noqa: E731
        everything = "All supported files (" + patterns([e for _, exts in kinds for e in exts]) + ")"
        return ";;".join([everything] + [f"{label} ({patterns(exts)})" for label, exts in kinds])

    def open_dialog() -> None:
        """Choose a scene or board file to open."""
        path, _ = QFileDialog.getOpenFileName(app.main_window(), "Open", str(session.base_dir()), open_filter())
        if path:
            open_path(path)

    def open_for_reload(path: Path) -> bool:
        """Re-read the open scene file in place: no unsaved-changes prompt (the caller
        asked), and the camera stays where it is."""
        try:
            session.run("open_scene", str(path))
        except Exception as exc:  # noqa: BLE001  (reading is atomic: the open scene is untouched)
            ui.status(f"Reload failed: {exc}")
            return False
        cache = session.services.get("image_cache")
        if cache is not None:
            cache.clear()
            ui.canvas.request_full_refresh()
        recovery.clear()
        return True

    watcher = FileWatcher(ui, type("Reloader", (), {"open_for_reload": staticmethod(open_for_reload)})())
    ui.track(watcher.stop)
    ui.on("scene.opened", lambda _e: watcher.sync())
    ui.on("scene.saved", lambda _e: watcher.sync())
    ui.on("document.replaced", lambda e: watcher.sync() if e.payload.get("reason") == "new" else None)
    watcher.sync()

    def save_to(path: str, interactive: bool = True) -> bool:
        """Save the scene to ``path``. With ``interactive`` off (a plugin saving on its own, such
        as the Agent Board), a failed save raises instead of showing a modal box nobody may see."""
        ui.canvas.flush_pending()
        ident = ws.board_ident(path)
        if ident != _current_ident() and not unlisted(ident):
            # Saved under the name of a board that is open too: the two would overwrite each other.
            other = _entry(ident)
            if (other is not None and other.kept) or windows.holder(ident) is not None:
                message = f"{Path(path).name} is open as another board. Close it first, or choose another name."
                if not interactive:
                    raise OSError(message)
                QMessageBox.warning(app.main_window(), "Save", message)
                return False
        if not watcher.confirm_save(path):
            return False
        try:
            saved = session.run("save_scene", str(path))
        except Exception as exc:  # noqa: BLE001
            if not interactive:
                raise
            QMessageBox.critical(app.main_window(), "Save failed", str(exc))
            return False
        add_recent(Path(saved))
        ui.status(f"Saved: {Path(saved).name}")
        app.events.emit("canvas.refreshed", {})
        return True

    def save_as() -> bool:
        """Save the scene under a new file name (dialog)."""
        if session.scene_path is not None:
            default = str(session.scene_path)
        else:
            default = str(save_dir(ui.settings) / f"{fun_name(ui.settings)}{SCENE_EXT}")
        path_str, _ = QFileDialog.getSaveFileName(app.main_window(), "Save Scene As", default, SCENE_FILTER)
        if not path_str:
            return False
        path = Path(path_str)
        if path.suffix.lower() not in SCENE_EXTS:
            path = path.with_suffix(SCENE_EXT)
        return save_to(str(path))

    def save() -> bool:
        """Save the scene to its file (asks for a name the first time)."""
        if session.scene_path is None:
            return save_as()
        return save_to(str(session.scene_path))

    def saved_path() -> Path | None:
        if session.scene_path is None:
            ui.status("The scene hasn't been saved to a file yet")
            return None
        return Path(session.scene_path).resolve()

    def copy_path() -> str | None:
        """Copy the open scene file's full path to the clipboard."""
        path = saved_path()
        if path is None:
            return None
        QApplication.clipboard().setText(str(path))
        ui.status(f"Copied: {path}")
        return str(path)

    def copy_folder() -> str | None:
        """Copy the path of the folder holding the open scene file to the clipboard."""
        path = saved_path()
        if path is None:
            return None
        QApplication.clipboard().setText(str(path.parent))
        ui.status(f"Copied: {path.parent}")
        return str(path.parent)

    def open_folder() -> bool:
        """Open the folder holding the open scene file in the system file browser."""
        path = saved_path()
        if path is None:
            return False
        if not path.parent.is_dir():
            QMessageBox.warning(app.main_window(), "Folder not found", str(path.parent))
            return False
        return QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.parent)))

    def reload() -> bool:
        """Reload the open scene from disk (asks before discarding unsaved changes)."""
        return watcher.reload(manual=True)

    def set_watch_mode(mode: str) -> str:
        """When the open file changes on disk: "reload" automatically, "notify" with a Reload
        button, or "off" (manual only)."""
        watcher.mode = mode
        app.actions.refresh_states()
        return watcher.mode

    def check_external() -> str | None:
        """Look at the open file on disk now; returns "changed", "missing" or None."""
        return watcher.check()

    def resume_last_session() -> bool:
        """Bring back the Untitled draft kept from the last time pixelRef closed."""
        return recovery.restore()

    def _take_out(ident: str) -> dict[str, Any] | None:
        """Close a board here because it goes to another window; returns what that needs to know."""
        entry = _entry(ident)
        if entry is None:
            return None
        rest = [e for e in open_files if e is not entry]
        show = max(rest, key=lambda e: e.used, default=None)
        if not _close([entry], show, leaving=ident == _current_ident(), quiet=True):
            return None
        now["last_closed"] = []
        return {"path": entry.path, "name": entry.name, "unsaved": entry.unsaved, "camera": entry.camera,
                "used": time.time_ns()}

    def _receive(board: dict[str, Any]) -> bool:
        """A board another window closed for this one."""
        if board.get("camera") and _entry(board["path"]) is None:
            closed_list.add([board] if not ws.is_draft(board["path"]) else [])
        return reopen([board["path"]])

    def _put_in_closed(boards: list[dict[str, Any]]) -> None:
        """The boards of a window that is gone, or that isn't brought back, go to the Closed list."""
        plain = [b for b in boards if not recovery.mark_closed(b["path"]) and not ws.is_draft(b["path"])]
        closed_list.add([{**b, "used": time.time_ns()} for b in plain])

    windows = BoardWindows(ui, recovery, type("Boards", (), {
        "open": staticmethod(open_boards), "current": staticmethod(_current_ident),
        "renamed": staticmethod(file_renamed), "take_out": staticmethod(_take_out), "receive": staticmethod(_receive),
        "switch_to": staticmethod(switch_to), "adopt": staticmethod(lambda bs: _list_boards(bs, claim_all=True)),
        "put_in_closed": staticmethod(_put_in_closed), "can_open": staticmethod(can_open),
        "save_workspace": staticmethod(save_workspace), "owner": staticmethod(workspace_owner),
        "owned": staticmethod(lambda: lock.owned), "mark_used": staticmethod(_mark_used),
        "closed": staticmethod(closed_list.items), "quit": staticmethod(lambda: quit_now()),
    }))
    ui.track(windows.dispose)

    def keep_session(value: bool = True) -> None:
        """This window is about to close and should come back as it is, though others may stay open
        (Quit All, a restart after an update)."""
        now["keep_session"] = bool(value)

    def quit_now() -> bool:
        """Close this window as part of Quit All: the next launch brings it back."""
        keep_session()
        if app.request_close():
            return True
        keep_session(False)
        return False

    def move_to_window(path: str | None = None, window: str | None = None) -> bool:
        """Move a board (default: the current one), unsaved changes included, to another pixelRef
        window (its id), or to a new one."""
        return windows.move(path, window)

    def quit_all() -> bool:
        """Close every pixelRef window. The next launch brings them all back, each with its boards."""
        windows.tell_quit()
        return quit_now()

    for name, fn in (("new", new), ("open", open_dialog), ("open_path", open_path), ("save", save),
                     ("save_as", save_as), ("save_to", save_to), ("clear_recent", clear_recent),
                     ("copy_path", copy_path), ("copy_folder", copy_folder), ("open_folder", open_folder),
                     ("resume_last_session", resume_last_session), ("reload", reload),
                     ("set_watch_mode", set_watch_mode), ("check_external", check_external),
                     ("switch_to", switch_to), ("reorder_open_files", reorder_open_files),
                     ("close", close_file), ("close_others", close_others), ("close_all", close_all),
                     ("save_all", save_all), ("reopen", reopen), ("save_closed", save_closed),
                     ("discard_changes", discard_changes), ("forget_closed", forget_closed),
                     ("move_to_window", move_to_window), ("quit_all", quit_all),
                     ("set_color", set_color), ("clear_color", clear_color), ("relocate", relocate_file)):
        ui.command(name, fn, undoable=False)
    ui.provide_service("files", type("Files", (), {
        "open_path": staticmethod(open_path), "save_to": staticmethod(save_to),
        "recent_files": staticmethod(recent_files), "may_discard": staticmethod(may_discard),
        "new_name": staticmethod(lambda: fun_name(ui.settings)),
        "reload": staticmethod(reload),
        "open_files_list": staticmethod(open_files_list),
        "open_files_state": staticmethod(open_files_state),
        "switch_to": staticmethod(switch_to),
        "reorder_open_files": staticmethod(reorder_open_files),
        "capture_state": staticmethod(_capture_state),
        "restore_workspace": staticmethod(restore_workspace),
        "register_open": staticmethod(register_open_path),
        "park_recovered": staticmethod(park_recovered),
        "workspace_owner": staticmethod(workspace_owner),
        "file_missing": staticmethod(file_missing),
        "check_availability": staticmethod(check_availability),
        "wait_availability": staticmethod(wait_availability),
        "relocate_file": staticmethod(relocate_file),
        "file_color": staticmethod(file_color),
        "file_colors": staticmethod(file_colors),
        "set_color": staticmethod(set_color),
        "close_file": staticmethod(close_file),
        "close_others": staticmethod(close_others),
        "close_all": staticmethod(close_all),
        "save_all": staticmethod(save_all),
        "reopen": staticmethod(reopen),
        "open_boards": staticmethod(open_boards),
        "closed_boards": staticmethod(closed_boards),
        "current_board": staticmethod(_current_ident),
        "board_image": staticmethod(board_image),
        "disposable_board": staticmethod(disposable_board),
        "can_open": staticmethod(can_open),
        "close_quietly": staticmethod(close_quietly),
        "in_library": staticmethod(in_library),
        "has_kept_changes": staticmethod(has_kept_changes),
        "renamed": staticmethod(file_renamed),
        "restored_window": staticmethod(lambda: windows.given is not None),
        "open_restored": staticmethod(open_restored),
        "restore_windows": staticmethod(lambda: windows.restore_others()),
        "keep_session": staticmethod(keep_session),
        "windows": windows,
        "confirm_close_all": staticmethod(confirm_close_all),
        "open_entries": staticmethod(lambda: list(open_files)),
        "dormant_files": staticmethod(dormant_files),
        "workspace_active": staticmethod(workspace_active),
        "apply_saved_camera": staticmethod(apply_saved_camera),
        "save_workspace": staticmethod(save_workspace),
        "unlisted": staticmethod(unlisted),
        "last_listed": staticmethod(last_listed),
    })())

    a = ui.action
    a("file.new", "file.new", "New Scene", keywords="blank board scene create", category="File", icon="plus")
    a("file.open", "file.open", "Open…", keywords="load file board scene", category="File", icon="folder")
    a("file.save", "file.save", "Save", keywords="store write file", category="File", icon="save")
    a("file.save_as", "file.save_as", "Save As…", keywords="copy file rename", category="File", icon="save_as")

    def has_file() -> bool:
        return session.scene_path is not None

    a("file.copy_path", "file.copy_path", "Copy File Path", keywords="clipboard scene location full path",
      category="File", enabled=has_file, icon="copy")
    a("file.copy_folder", "file.copy_folder", "Copy Folder Path", keywords="clipboard containing directory location",
      category="File", enabled=has_file, icon="duplicate")
    a("file.open_folder", "file.open_folder", "Open Containing Folder",
      keywords="reveal show explorer finder file browser directory location", category="File", icon="folder",
      enabled=has_file)
    a("file.reload", "file.reload", "Reload from Disk", keywords="refresh revert external changed update",
      category="File", enabled=has_file, icon="refresh")
    a("file.save_all", "file.save_all", "Save All", keywords="save every board unsaved changes files",
      category="File", enabled=lambda: any(b["unsaved"] or b["draft"] for b in open_boards()), icon="save")
    a("file.close", "file.close", "Close Board", keywords="close file tab remove open files list", category="File",
      enabled=lambda: bool(open_files) or session.scene_path is None, icon="close")
    a("file.close_others", "file.close_others", "Close Other Boards", keywords="close all files except others tabs",
      category="File", enabled=lambda: len(open_files) > 1, icon="isolate")
    a("file.close_all", "file.close_all", "Close All Boards", keywords="close every file everything tabs empty",
      category="File", enabled=lambda: bool(open_files), icon="delete")
    a("file.reopen", "file.reopen", "Reopen Closed Board", keywords="undo close last closed file tab restore back",
      category="File", icon="history")
    a("file.discard_changes", "file.discard_changes", "Discard Unsaved Changes…",
      keywords="revert saved version throw away edits", category="File", icon="undo",
      enabled=lambda: session.unsaved)
    a("file.quit_all", "file.quit_all", "Quit All Windows", keywords="exit close every window session restore",
      category="File", icon="close")
    for color_name in ws.PALETTE:
        a(f"file.color_{color_name}", "file.set_color", f"Colour File: {color_name.title()}",
          args=(None, color_name), keywords="colour color label tag mark file list", category="File",
          enabled=has_file)
    a("file.clear_color", "file.clear_color", "Remove File Colour", keywords="colour color label clear none",
      category="File", enabled=has_file)
    for mode_id, (mode_text, mode_keywords) in WATCH_MODES.items():
        a(f"file.watch_{mode_id}", "file.set_watch_mode", mode_text, args=(mode_id,), keywords=mode_keywords,
          category="File", group="file.watch", checked=lambda m=mode_id: watcher.mode == m)
    for key, action in (("F5", "file.reload"), ("Ctrl+N", "file.new"), ("Ctrl+O", "file.open"), ("Ctrl+S", "file.save"),
                        ("Ctrl+Shift+S", "file.save_as"), ("Ctrl+Shift+W", "file.close"),
                        ("Ctrl+Alt+W", "file.close_all"), ("Ctrl+Alt+O", "file.reopen"),
                        ("Ctrl+Alt+Q", "file.quit_all")):
        ui.bind(key, action)

    def recent_menu(menu: Any) -> None:
        from pixelref.plugin_api.ui import icon

        files = recent_files()
        for path in files:
            menu.addAction(path, lambda p=path: app.run_command("file.open_path", p))
        if files:
            menu.addSeparator()
            menu.addAction(icon("delete"), "Clear Recent", lambda: app.run_command("file.clear_recent"))
        menu.setEnabled(bool(files))

    ui.menu("canvas", "file.new", path="File", group="file", order=0)
    ui.menu("canvas", "file.open", path="File", group="file", order=1)
    ui.menu("canvas", builder=recent_menu, text="Open Recent", icon="history", path="File", group="file", order=2)
    ui.menu("canvas", "file.save", path="File", group="file.save", order=0)
    ui.menu("canvas", "file.save_as", path="File", group="file.save", order=1)
    ui.menu("canvas", "file.save_all", path="File", group="file.save", order=2)
    ui.menu("canvas", "file.reload", path="File", group="file.save", order=3)
    ui.menu("canvas", "file.close", path="File", group="file.save", order=4)
    ui.menu("canvas", "file.close_all", path="File", group="file.save", order=5)
    ui.menu("canvas", "file.reopen", path="File", group="file.save", order=6)
    ui.menu("canvas", "file.quit_all", path="File", group="file.save", order=7)
    ui.menu("canvas", "file.discard_changes", path="File/Files && Paths", group="file.close", order=2)
    ui.menu("canvas", "file.close_others", path="File/Files && Paths", group="file.close", order=1)
    for order, mode_id in enumerate(WATCH_MODES):
        ui.menu("canvas", f"file.watch_{mode_id}", path="File/Preferences/When the File Changes", group="file.watch",
                order=order)
    # The settings share one Preferences sub-menu: the switches, then these sub-menus in one block.
    ui.place_submenu("canvas", "File/Preferences/When the File Changes", "file.watch", 1, icon="refresh")

    def toggle_resume() -> None:
        """Switch Session Resume (reopen your last board automatically on launch) on or off."""
        recovery.resume_enabled = not recovery.resume_enabled
        app.actions.refresh_states()

    def set_resume_enabled(value: bool) -> None:
        """Turn Session Resume on or off (the start panel's checkbox)."""
        recovery.resume_enabled = bool(value)
        app.actions.refresh_states()

    ui.command("toggle_resume", toggle_resume, undoable=False, echo=False)
    ui.command("set_resume_enabled", set_resume_enabled, undoable=False, echo=False)
    a("file.session_resume", "file.toggle_resume", "Resume Last Session on Launch",
      keywords="restore reopen autosave crash recovery startup untitled draft", category="File",
      checked=lambda: recovery.resume_enabled, icon="history")
    ui.menu("canvas", "file.session_resume", path="File/Preferences", group="file.storage", order=8)

    ui.menu("canvas", "file.copy_path", path="File/Files && Paths", group="file.location", order=0)
    ui.menu("canvas", "file.copy_folder", path="File/Files && Paths", group="file.location", order=1)
    ui.menu("canvas", "file.open_folder", path="File/Files && Paths", group="file.location", order=2)

    # ---- Dropped scene files -------------------------------------------------------------------

    def scene_files(mime: Any) -> list[Path]:
        """Dropped scenes, plus foreign boards when the scene is empty (otherwise the plugin's
        own handler imports them into the board instead of replacing it)."""
        if not mime.hasUrls():
            return []
        foreign = not session.scene.nodes
        return [Path(u.toLocalFile()) for u in mime.urls()
                if u.isLocalFile() and (Path(u.toLocalFile()).suffix.lower() in SCENE_EXTS
                                        or (foreign and opener_for(u.toLocalFile()) is not None))]

    def describe(mime: Any) -> str | None:
        scenes = scene_files(mime)
        return f"Drop to open {scenes[0].name}" if scenes else None

    def ingest(_view: Any, _pos: Any, mime: Any) -> Any:
        scenes = scene_files(mime)
        if not scenes:
            return None
        # Defer so no modal dialog runs inside the OS drag-and-drop loop.
        QTimer.singleShot(0, lambda: app.run_command("file.open_path", str(scenes[0])))
        return "handled"

    ui.contribute("ingest.handlers", IngestHandler("file.scene", 0, lambda m: bool(scene_files(m)), describe, ingest))

    # ---- Save location & fun names ------------------------------------------------------------

    def set_save_dir(path: str) -> str:
        """Set the folder new scenes are saved to ("" = the default Documents/pixelRef/boards)."""
        path = str(path or "").strip()
        if path:
            Path(path).expanduser().mkdir(parents=True, exist_ok=True)
        ui.settings.setValue(SAVE_DIR_SETTING, path)
        return path

    def set_fun_names(enabled: bool) -> bool:
        """Give new scenes a random fun name (e.g. Brave-Tiger) instead of scene.pxref."""
        ui.settings.setValue(FUN_NAMES_SETTING, bool(enabled))
        return bool(enabled)

    ui.command("set_save_dir", set_save_dir, undoable=False, echo=False)
    ui.command("set_fun_names", set_fun_names, undoable=False, echo=False)

    def pick_save_dir() -> None:
        """Choose the folder new scenes are saved to."""
        current = str(ui.settings.value(SAVE_DIR_SETTING, "") or "") or str(save_dir(ui.settings))
        folder = QFileDialog.getExistingDirectory(app.main_window(), "Save New Scenes To", current)
        if folder:
            set_save_dir(folder)

    ui.command("pick_save_dir", pick_save_dir, undoable=False, echo=False)
    a("file.save_dir", "file.pick_save_dir", "Save Location…", keywords="folder location directory where scenes save",
      category="File", icon="download")
    ui.menu("canvas", "file.save_dir", path="File/Files && Paths", group="file.location", order=3)

    from .ui import FilesPanel

    def make_files_panel(parent: Any, _inspector: Any) -> Any:
        return FilesPanel(ui, parent)

    ui.contribute("inspector.empty_panels", EmptyPanel("files", 10, make_files_panel))

    def on_close() -> bool:
        # Anything edited (even deleted back down to nothing) still counts as content:
        # there may be a draft worth resuming, so the start panel's checkbox should show.
        # A session that never did anything at all doesn't get to erase that memory:
        # opening the app and closing it right away leaves an earlier non-empty
        # session's resumability untouched (there's simply nothing new to report).
        if session.scene.nodes or session.unsaved:
            ui.settings.setValue(LAST_SESSION_HAD_CONTENT_SETTING, True)
        ui.canvas.flush_pending()
        saving_session = getattr(QGuiApplication.instance(), "isSavingSession", lambda: False)
        together = now["keep_session"] or bool(saving_session())  # everything closes, and comes back
        if windows.others() and not together:
            return _finish_window()
        if together and workspace["ready"] and not lock.owned:
            return _keep_window() if recovery.resume_enabled else _finish_window()
        windows.promote()  # the last window open: what it has is what the next launch brings back
        if recovery.restore_mode != ws.MODE_EMPTY:
            # Session Resume: keep whatever was open (saved, Untitled, or edited)
            # instead of interrupting the close with a save/discard prompt.
            # The current board is kept by suspend(). Boards parked with unsaved edits are kept
            # on disk too, marked as left on purpose, and come back at the next launch; any
            # that cannot be kept are asked about instead of being dropped.
            save_unlisted()
            current = _current_ident()
            parked = [e for e in open_files if e.kept and e.path != current]
            failed = [e for e in parked if not recovery.keep(e.path, e.text, extra=_snapshot_extra(e))]
            if failed and not confirm_close_all(include_current=False, entries=failed):
                return False
            save_workspace()
            recovery.suspend()
            return _closing()
        # Starting empty next time: every board goes to the Closed list, unsaved changes included. An
        # Untitled one that is open stays recoverable as the start panel's "Resume Last Session" card.
        untitled = session.scene_path is None
        if not untitled and not _leave_current():
            return False
        if not _shelve([e for e in open_files if not (untitled and e.path == now["draft"])]):
            _uncapture()
            return False
        if not untitled:
            session.mark_saved()  # what was unsaved is in the Closed list now
        open_files[:] = []
        save_workspace()
        if untitled and session.unsaved:
            recovery.suspend()
        else:
            recovery.clear()
        return _closing()

    def _finish_window() -> bool:
        """One window of several was closed: its boards go to the Closed list, and it doesn't come back."""
        if not _leave_current():
            return False
        if not _shelve(list(open_files)):
            _uncapture()
            return False
        open_files.clear()
        now["draft"] = None
        listed["last"] = None
        session.new_document()
        save_workspace()  # the window that owns the workspace leaves an empty one for the next owner
        if lock.owned:
            ui.settings.remove(RESUME_STATE_SETTING)
        recovery.clear()
        return _closing()

    def _keep_window() -> bool:
        """Closing together with the window that owns the workspace: leave a record to come back from."""
        if not _leave_current():
            return False
        failed = [e for e in open_files if e.kept and not recovery.keep(e.path, e.text, extra=_snapshot_extra(e))]
        if failed and not confirm_close_all(include_current=False, entries=failed):
            _uncapture()
            return False
        app.wm.persist = False  # the panels come back as the first window leaves them
        return _closing(keep_record=True)

    def _closing(keep_record: bool = False) -> bool:
        windows.leave(keep_record or (lock.owned and now["keep_session"]))
        recovery.timer.stop()
        lock.release()
        return True

    ui.contribute("app.close_handlers", on_close)

    from .start import activate_start_ui

    activate_start_ui(ui)

    from .panel import activate_files_panel_ui

    activate_files_panel_ui(ui)

    from .switcher import activate_switcher

    activate_switcher(ui)

    from .importing import activate_file_imports

    activate_file_imports(ui)
