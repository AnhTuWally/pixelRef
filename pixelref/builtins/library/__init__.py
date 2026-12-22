"""Board Library: a personal library of boards, known by the id each board carries in its file.

The headless half: the ``library`` service (:class:`LibraryApi`), the ``library.*`` commands and the
hooks that keep entries up to date. The database is :mod:`.store`; backups, recovery and rebuilding
are :mod:`.backup`. Nothing here needs Qt, so scripts and batch mode use the same commands.

**Where the library lives.** ``<data dir>/library/library.sqlite``, backups in
``<data dir>/library/backups`` (or the ``backup_dir`` setting). The data dir is ``App.data_dir()``
(the UI hands it over; it respects portable mode); a headless session finds the same folder when the
process is named pixelRef (batch mode, the MCP server), else it has no library until one is given.
In order, the library folder is: ``LibraryApi.configure(folder)``, ``$PIXELREF_LIBRARY_DIR``, the
``location`` setting, then the data dir. The library opens lazily, on first use; one store is shared
by every session of a process, and only one process writes it (others get it read-only).

**The library's own boards.** ``library.new_board`` makes an empty board in ``<library folder>/boards``, saves
and files it in one go, no file dialog. It is an ordinary ``.pxref`` with an ordinary entry; what is special
is that the library looks after the folder: its boards are copied into the backups (on a worker thread), and
boards found there without an entry are added back after a restore or a recovery.

**Hooks.** ``scene.opened`` / ``scene.saved`` report ``(path, board_id)``. A known id heals its
entry's path, unless the recorded file still holds that id: then it is a duplicate (a copy made
outside pixelRef), reported with ``library.duplicate`` and the entry stays. An unknown board is
added to Unsorted on save (``auto_add_on_save``, on) or on open (``auto_add_on_open``, off), unless
it was dismissed. Opening a board without an id that the library knows by path gives the open
board the library's id, so the next save writes it into the file. Excluded folders (the recovery
folder, the temp folder, the ``excluded_folders`` setting) are never added or healed from. The
hooks run in the app; a headless session runs them only with the ``headless_hooks`` setting, so
scripts, batch jobs and tests never fill the user's library behind their back.

**Search** (:mod:`.query`): ``search(query)`` gives board ids best first, ``smart_matches(bin)`` a
smart bin's boards, ``library.find`` the hits with what matched. A board in the library that is
opened or saved (with the hooks on) has its contents indexed in ``cache.sqlite`` (:mod:`.cache`),
skipped when the file is unchanged since; ``library.reindex`` indexes board files that were never
opened, on a worker thread with its own cache connection.

Board paths are stored with Path Roots (``${ROOT}/…``, see ``LinkResolver.rooted``), never relative.
"""

from __future__ import annotations

import functools
import logging
import os
import re
import sqlite3
import tempfile
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable

from pixelref.core import paths
from pixelref.core.scene_file import board_id_of, new_board_id, read_board_id, set_board_id
from pixelref.plugin_api import CommandError

from . import backup as bk
from . import query as q
from .cache import LibraryCache, reindex_files, revision_of
from .store import AmbiguousIdError, LibraryError, LibraryStore, NotFoundError, export_connection

log = logging.getLogger(__name__)

ENV_DIR = "PIXELREF_LIBRARY_DIR"
DB_NAME = "library.sqlite"
BOARDS_DIR = "boards"  # the library's own boards, beside the database
DAILY = timedelta(hours=24)
MAX_DUPLICATES = 20
RENAME_WAIT = 3.0  # seconds to wait for a backup that is copying the library's boards
RENAME_TRIES = 10
SEARCH_CACHE = 64  # queries whose results are kept (until the library or its content index changes)
DOC_CACHE = 2000  # parsed content documents kept between searches
_BAD_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')
_RESERVED = re.compile(r"^(con|prn|aux|nul|com\d|lpt\d)(\..*)?$", re.IGNORECASE)
_HEX = re.compile(r"^#[0-9a-fA-F]{6}$")


def default_data_dir() -> Path | None:
    """The app's data folder without a running UI: portable mode's, else Qt's per-user folder when
    this process is pixelRef (batch mode and the MCP server name it so); None otherwise."""
    if (portable := paths.portable()) is not None:
        return portable.local_data
    try:
        from PySide6.QtCore import QCoreApplication, QStandardPaths
    except ImportError:  # pragma: no cover
        return None
    if QCoreApplication.applicationName() != "pixelRef":
        return None
    base = QStandardPaths.writableLocation(QStandardPaths.AppLocalDataLocation)
    return Path(base) if base else None


def _norm(path: Path | str) -> str:
    return os.path.normcase(os.path.normpath(os.path.abspath(str(path))))


def _board_file(folder: Path, name: str, keep: Path | None = None,
                taken: Callable[[Path], bool] = Path.exists) -> Path:
    """A free ``.pxref`` path in ``folder`` for a board called ``name`` (valid on every system).
    ``keep``: the file being renamed, which is never in its own way (only its case may change)."""
    stem = _BAD_CHARS.sub("-", name).strip(" .")[:100].rstrip(" .") or "Board"
    if _RESERVED.match(stem):
        stem = f"_{stem}"
    path, n = folder / f"{stem}.pxref", 2
    while taken(path) and not (keep is not None and _same_file(path, keep)):
        path, n = folder / f"{stem} {n}.pxref", n + 1
    return path


def _same_file(a: Path | str, b: Path | str) -> bool:
    """The same file, also through a symlink or another drive mapping. Equal paths answer
    without touching the disk; otherwise both are stat'ed, and a missing or unreachable file
    is a different one."""
    if _norm(a) == _norm(b):
        return True
    try:
        return os.path.samefile(a, b)
    except (OSError, ValueError):
        return False


# ---- One store per library file, shared by the sessions of this process ----------------------------

class _Shared:
    def __init__(self, store: LibraryStore, report: bk.RecoveryReport, lock: Any) -> None:
        self.store, self.report, self.lock = store, report, lock
        self.refs = 0


_OPEN: dict[str, _Shared] = {}


def _acquire(db_path: Path, backups: Path) -> _Shared:
    key = _norm(db_path)
    shared = _OPEN.get(key)
    if shared is None:
        store, report, lock = bk.open_library(db_path, backups)
        shared = _OPEN[key] = _Shared(store, report, lock)
        if not store.read_only:
            try:
                store.purge_trash()
                counts = store.counts()
                if (counts["boards"] or counts["bins"]) and bk.changed_since_backup(store):
                    bk.backup(store, backups)  # changed since the last backup: one at startup
            except Exception:  # noqa: BLE001 - a failed backup must never keep the library closed
                log.exception("The library's startup backup failed")
    shared.refs += 1
    return shared


def _release(shared: _Shared) -> None:
    shared.refs -= 1
    if shared.refs > 0:
        return
    for key, value in list(_OPEN.items()):
        if value is shared:
            del _OPEN[key]
    shared.store.close()
    if shared.lock is not None:
        shared.lock.release()


def _command(fn: Callable[..., Any]) -> Callable[..., Any]:
    """Library errors reach scripts and the UI as CommandError (messages are meant for the user)."""
    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return fn(*args, **kwargs)
        except LibraryError as exc:
            raise CommandError(str(exc)) from exc
    return wrapper


def _tag_list(tags: Any) -> list[str]:
    if isinstance(tags, str):
        return [t for t in re.split(r"[,\s]+", tags) if t]
    return [str(t) for t in (tags or ())]


def _when(value: datetime | None) -> str | None:
    return value.isoformat(timespec="seconds") if value else None


def color_value(color: str | None) -> str | None:
    """A colour as stored: a palette name (``red``…) or ``#rrggbb`` becomes its swatch, "" clears it."""
    if color is None:
        return None
    text = str(color).strip()
    if not text:
        return ""
    if text.casefold() in q.COLORS:
        return q.COLORS[text.casefold()]
    if _HEX.match(text):
        return text.lower()
    raise CommandError(f"'{color}' isn't a colour: use one of {', '.join(q.COLORS)} or #rrggbb")


class LibraryApi:
    """The ``library`` service: the store with paths, hooks, backups and a shared selection."""

    def __init__(self, session: Any, settings: Any, location: Path | str | None = None) -> None:
        self.session = session
        self.settings = settings
        self._location = Path(location) if location else None
        self._data_dir: Path | None = None
        self._shared: _Shared | None = None
        self.error = ""  # why the library couldn't be opened, if it couldn't
        self.closed = False
        self.selection: list[str] = []
        self.duplicates: list[dict[str, Any]] = []  # the latest duplicate reports, newest last
        self._adopt: set[str] = set()  # ids given to copies (give_new_id): added on their next save
        self._cache: LibraryCache | None = None
        self._index: q.LibraryIndex | None = None
        self._results: dict[tuple, list[q.Hit]] = {}
        self._docs: dict[str, q.Document] = {}
        self._docs_generation = -1
        self.reindex_state: dict[str, Any] = {"running": False, "done": 0, "total": 0}
        self._creating = False  # new_board is saving: it files the board itself, in one undo step
        self._copying = threading.Lock()  # held while the library's own boards are being backed up

    # ---- Location ----------------------------------------------------------------------------

    def set_data_dir(self, folder: Path | str | None) -> None:
        """The app's data folder (``App.data_dir()``), handed over by the UI."""
        self._data_dir = Path(folder) if folder else None

    def data_dir(self) -> Path | None:
        return self._data_dir or default_data_dir()

    def folder(self) -> Path | None:
        """The library's folder, or None when this session has none (see the module notes)."""
        if self._location is not None:
            return self._location
        if os.environ.get(ENV_DIR):
            return Path(os.environ[ENV_DIR])
        configured = str(self.settings.value("location", "") or "").strip()
        if configured:
            return Path(configured).expanduser()
        data = self.data_dir()
        return data / "library" if data is not None else None

    def database(self) -> Path | None:
        folder = self.folder()
        return folder / DB_NAME if folder is not None else None

    def boards_folder(self) -> Path | None:
        """Where the library keeps the boards made in it (``library.new_board``)."""
        folder = self.folder()
        return folder / BOARDS_DIR if folder is not None else None

    def is_own(self, path: Path | str | None) -> bool:
        """``path`` is in the library's own boards folder."""
        folder = self.boards_folder()
        return path is not None and folder is not None and _norm(Path(path).parent) == _norm(folder)

    def backups_folder(self) -> Path | None:
        configured = str(self.settings.value("backup_dir", "") or "").strip()
        if configured:
            return Path(configured).expanduser()
        folder = self.folder()
        return folder / "backups" if folder is not None else None

    def configure(self, folder: Path | str | None) -> None:
        """Use the library in ``folder`` from now on (None: back to the usual place)."""
        self.close()
        self.closed = False
        self._location = Path(folder) if folder else None

    def excluded_folders(self) -> list[str]:
        """Folders whose boards are never added or healed from: the recovery and agent-sessions
        folders, the temp folder (``exclude_temp``) and the ``excluded_folders`` setting."""
        out: list[str] = []
        data = self.data_dir()
        if data is not None:
            out.append(str(data / "recovery"))
            out.append(str(data / "agent-sessions"))
        if self.settings.value("exclude_temp", True, type=bool):
            out.append(tempfile.gettempdir())
        extra = self.settings.json_value("excluded_folders", [])
        if isinstance(extra, list):
            out += [str(f) for f in extra if isinstance(f, str) and f.strip()]
        return out

    def is_excluded(self, path: Path | str) -> bool:
        target = _norm(path)
        for folder in self.excluded_folders():
            base = _norm(folder)
            if target == base or target.startswith(base.rstrip(os.sep) + os.sep):
                return True
        return False

    # ---- Paths -------------------------------------------------------------------------------

    def stored(self, path: Path | str) -> str:
        """How a board's path is kept: ``${ROOT}/…`` under a named root, else absolute."""
        return self.session.links.rooted(path)

    def resolve(self, stored: str) -> Path | None:
        """The file a stored path means here (None when its root isn't set on this machine)."""
        return self.session.links.unrooted(stored)

    def _present(self, board: dict[str, Any]) -> bool:
        """The board's recorded file is there (and, once stamped, still holds its id)."""
        path = self.resolve(board["path"])
        if path is None or not path.is_file():
            return False
        return not board["stamped"] or read_board_id(path) == board["id"]

    # ---- The store ---------------------------------------------------------------------------

    @property
    def store(self) -> LibraryStore:
        """The open store (opened on first use); raises CommandError when there is none."""
        if self.closed:
            raise CommandError("The board library is closed")
        if self._shared is None:
            db, backups = self.database(), self.backups_folder()
            if db is None or backups is None:
                raise CommandError("This session has no board library (set the library folder with "
                                   f"${ENV_DIR} or the library's 'location' setting)")
            try:
                self._shared = _acquire(db, backups)
            except (LibraryError, sqlite3.Error, OSError) as exc:
                self.error = str(exc)
                raise CommandError(f"The board library can't be opened: {exc}") from exc
            self.error = ""
            self._shared.store.add_listener(self._changed)
            # A rescued or restored library can be older than its boards; a new one beside existing boards
            # has lost its file (with a backup to restore, the user is asked first: see restore).
            status = self._shared.report.status
            if status == "recovered" or (status == "new" and not bk.list_backups(backups)):
                self._adopt_own_boards(self._shared.store)
        store = self._shared.store
        store.excluded_folders = self.excluded_folders()
        return store

    @property
    def is_open(self) -> bool:
        return self._shared is not None

    @property
    def report(self) -> bk.RecoveryReport | None:
        """What happened when the library was opened (recovered, read-only…)."""
        return self._shared.report if self._shared is not None else None

    @property
    def read_only(self) -> bool:
        return self.store.read_only

    def close(self) -> None:
        self.closed = True
        self.reindex_state["cancel"] = True
        if self._cache is not None:
            self._cache.close()
            self._cache = None
        self._index = None
        self._results.clear()
        self._docs.clear()
        if self._shared is not None:
            self._shared.store.remove_listener(self._changed)
            _release(self._shared)
            self._shared = None

    def _adopt_own_boards(self, store: LibraryStore) -> int:
        """Add the boards in the library's own folder that have no entry (to Unsorted), except those
        that were removed or dismissed. Returns how many."""
        folder = self.boards_folder()
        if folder is None or store.read_only or not folder.is_dir():
            return 0
        added = 0
        try:
            removed = {t["item_id"] for t in store.trash_list() if t["kind"] == "board"}
            with store.batch("Add the library's own boards", undoable=False):
                for file in sorted(folder.glob("*.pxref")):
                    board_id = read_board_id(file)
                    if (not board_id or board_id in removed or self.is_excluded(file)
                            or store.get_board(board_id) is not None or store.is_ignored(board_id)):
                        continue
                    store.add_board(self.stored(file), board_id, stamped=True, **self._file_fields(file))
                    added += 1
        except Exception:  # noqa: BLE001 - never keeps the library closed; Rebuild from Folders finds them too
            log.exception("The library couldn't add back the boards in %s", folder)
        return added

    def _changed(self, label: str) -> None:
        self.session.events.emit("library.changed", {"label": label})

    # ---- Selection shared by the tree and the map ------------------------------------------

    def select(self, ids: list[str] | tuple[str, ...] | str | None) -> list[str]:
        if isinstance(ids, str):
            ids = [ids]
        wanted = list(dict.fromkeys(str(i).strip().lower() for i in (ids or ()) if str(i).strip()))
        if wanted != self.selection:
            self.selection = wanted
            self.session.events.emit("library.selection", {"ids": list(wanted)})
        return list(self.selection)

    # ---- References --------------------------------------------------------------------------

    def board_id(self, ref: str) -> str:
        """A board by id, unique id prefix or (for a path) its recorded file."""
        store = self.store
        text = str(ref).strip()
        try:
            return store.resolve_id(text, "board")
        except AmbiguousIdError:
            raise
        except LibraryError:
            if "/" in text or "\\" in text or text.lower().endswith(".pxref"):
                row = self.entry_for_file(Path(text).expanduser())
                if row is not None:
                    return row["id"]
            raise

    def entry_for_file(self, path: Path | str) -> dict[str, Any] | None:
        """The entry for the board in the file at ``path``: the one with the id the file holds,
        else the one recorded at that path, unless that one is another board's (stamped with an
        id the file no longer holds: the file was replaced by a different board)."""
        store = self.store
        real = Path(path)
        file_id = read_board_id(real)
        row = store.get_board(file_id) if file_id else None
        if row is not None:
            return row
        by_path = store.find_board_by_path(self.stored(real))
        if by_path is not None and file_id and by_path["stamped"] and by_path["id"] != file_id:
            return None
        return by_path

    def bin_id(self, ref: str) -> str:
        """A bin by id, unique id prefix or unique name (any case)."""
        store = self.store
        text = str(ref).strip()
        try:
            return store.resolve_id(text, "bin")
        except AmbiguousIdError:
            raise
        except LibraryError:
            named = [b["id"] for b in store.bins() if b["name"].casefold() == text.casefold()]
            if len(named) == 1:
                return named[0]
            if named:
                raise AmbiguousIdError(text, named) from None
            raise NotFoundError(f"No bin '{ref}' in the library") from None

    def owner_id(self, ref: str) -> str:
        try:
            return self.board_id(ref)
        except AmbiguousIdError:
            raise
        except LibraryError:
            return self.bin_id(ref)

    # ---- Hooks -------------------------------------------------------------------------------

    def hooks_enabled(self) -> bool:
        return not getattr(self.session, "headless", True) or self.settings.value("headless_hooks", False, type=bool)

    def _hook_store(self) -> LibraryStore | None:
        try:
            store = self.store
        except CommandError as exc:
            log.debug("Board library unavailable: %s", exc)
            return None
        return None if store.read_only else store

    @staticmethod
    def _file_fields(path: Path) -> dict[str, Any]:
        try:
            info = path.stat()
        except OSError:
            return {}
        return {"modified": info.st_mtime, "size": info.st_size}

    def on_opened(self, event: Any) -> None:
        self._safe_seen(event.payload, saved=False)

    def on_saved(self, event: Any) -> None:
        self._safe_seen(event.payload, saved=True)

    def _safe_seen(self, payload: dict[str, Any], saved: bool) -> None:
        try:
            board_id = self.seen(payload.get("path"), payload.get("board_id"), saved)
        except Exception:  # noqa: BLE001 - the library must never break opening or saving a board
            log.exception("The board library couldn't record %s", payload.get("path"))
            return
        if board_id:
            try:
                self.index_open_board(board_id, payload.get("path"))
            except Exception:  # noqa: BLE001
                log.exception("The board library couldn't index %s", payload.get("path"))

    def index_open_board(self, board_id: str, path: str | None) -> bool:
        """Index the open board's contents for ``board_id`` (what Find would search in it), unless
        its file is unchanged since it was last indexed. True when it was indexed."""
        cache = self.cache
        if cache is None:
            return False
        revision = revision_of(path)
        if revision is not None and cache.revision(board_id) == revision:
            return False
        from pixelref.builtins.find.search import SearchIndex

        entries = SearchIndex(self.session.scene, self.session.types).entries()
        cache.put_content(board_id, q.make_document(entries), revision)
        return True

    def seen(self, path: str | None, board_id: str | None, saved: bool) -> str | None:
        """A board was opened or saved at ``path`` carrying ``board_id``: heal, reconcile or add it.
        Returns the entry's id, or None when the library left it alone."""
        if not path or self._creating or not self.hooks_enabled():
            return None
        real = Path(path)
        if self.is_excluded(real):
            return None
        store = self._hook_store()
        if store is None:
            return None
        stored = self.stored(real)
        fields: dict[str, Any] = {"opened": time.time(), "missing": 0, **self._file_fields(real)}
        if board_id:
            fields["stamped"] = 1  # the file carries it (it was read from it or written to it)
        entry = store.get_board(board_id) if board_id else None
        if entry is not None:
            if entry["path"] != stored:
                old = self.resolve(entry["path"])
                if old is not None and old.is_file() and not _same_file(old, real) and read_board_id(old) == entry["id"]:
                    self._duplicate(entry, old, real, saved)
                    return None
                fields["path"] = stored
            store.touch(entry["id"], **fields)
            return entry["id"]
        by_path = store.find_board_by_path(stored)
        if by_path is not None:
            if not board_id:  # a board saved before ids: the next save writes the library's id
                self._give_id(real, by_path["id"])
                store.touch(by_path["id"], **fields)
                return by_path["id"]
            if not by_path["stamped"]:  # its file was given an id of its own where we didn't see it
                return store.rekey_board(by_path["id"], board_id, **fields)
            store.touch(by_path["id"], missing=1)  # that file now holds another board
        auto = "auto_add_on_save" if saved else "auto_add_on_open"
        adopted = saved and board_id in self._adopt  # a copy given its own id: added on its first save
        if not adopted and (not self.settings.value(auto, saved, type=bool) or store.is_ignored(board_id, stored)):
            return None
        self._adopt.discard(board_id or "")
        added = store.add_board(stored, board_id or None, stamped=bool(board_id), modified=fields.get("modified"),
                                size=fields.get("size"))
        if not board_id:
            self._give_id(real, added)
        return added

    def _give_id(self, path: Path, board_id: str) -> None:
        """The open board (if it is ``path`` and has no id) takes the library's id: written by its
        next save to that file. Sections aren't undo state, so the board isn't marked changed."""
        scene_path = self.session.scene_path
        if scene_path is not None and _same_file(scene_path, path) and board_id_of(self.session.scene) is None:
            set_board_id(self.session.scene, board_id)

    def _duplicate(self, entry: dict[str, Any], old: Path, other: Path, saved: bool) -> None:
        report = {"board_id": entry["id"], "name": entry["name"], "path": old.as_posix(),
                  "other": other.as_posix(), "event": "saved" if saved else "opened"}
        self.duplicates = [d for d in self.duplicates if d["other"] != report["other"]][-(MAX_DUPLICATES - 1):]
        self.duplicates.append(report)
        self.session.events.emit("library.duplicate", dict(report))

    def give_new_id(self, path: Path | str) -> str:
        """The open board at ``path``, a copy of a library board (same id), takes a new id of its own.

        The board is marked changed: its next save writes the id into the file and adds it to the
        library as a board of its own. The library entry stays on the original file. Returns the id."""
        scene_path = self.session.scene_path
        if scene_path is None or not _same_file(scene_path, path):
            raise CommandError(f"Open {Path(path).name} to give it its own ID")
        board_id = new_board_id()
        set_board_id(self.session.scene, board_id)
        self._adopt.add(board_id)
        self.duplicates = [d for d in self.duplicates if not _same_file(d["other"], path)]
        self.session.mark_unsaved()
        return board_id

    # ---- The cache and search ----------------------------------------------------------------

    @property
    def cache(self) -> LibraryCache | None:
        """``cache.sqlite`` beside the library (thumbnails, the content index); None without a library."""
        if self._cache is None and not self.closed:
            folder = self.folder()
            if folder is None:
                return None
            self._cache = LibraryCache(folder)
        return self._cache

    def library_index(self) -> q.LibraryIndex:
        """The library's fields for searching, read again only after the library changed."""
        store = self.store
        count = store.change_count
        if self._index is None or self._index.change_count != count:
            self._index = q.LibraryIndex.from_store(store)
            self._index.change_count = count
        return self._index

    def hits(self, query: str, limit: int | None = None) -> list[q.Hit]:
        """The boards matching ``query`` (see :mod:`.query`), best first, with what matched."""
        text = str(query or "").strip()
        terms = q.parse(text)
        if not terms:
            return []
        index = self.library_index()
        cache = self.cache
        generation = cache.generation if cache is not None else -1
        if generation != self._docs_generation or len(self._docs) > DOC_CACHE:
            self._docs = {}
            self._docs_generation = generation
        minute = int(time.time() // 60) if "opened:" in text.casefold() else 0
        key = (text, index.change_count, generation, minute)
        found = self._results.get(key)
        if found is None:
            if len(self._results) >= SEARCH_CACHE:
                self._results.clear()
            found = self._results[key] = q.search(index, terms, cache, doc_cache=self._docs)
        return found[:limit] if limit else list(found)

    def search(self, query: str, limit: int | None = None) -> list[str]:
        """Board ids matching ``query``, best first (``limit``: at most that many)."""
        return [hit.id for hit in self.hits(query, limit)]

    def smart_matches(self, bin_id: str, limit: int = 50) -> tuple[list[str], int]:
        """A smart bin's boards: (ids, at most ``limit``, best first; how many match in all).
        ``([], 0)`` for a bin that isn't a smart bin."""
        row = self.store.get_bin(bin_id)
        if row is None or row["kind"] != "smart":
            return [], 0
        ids = self.search(row["query"] or "")
        return ids[:limit] if limit is not None else ids, len(ids)

    def explain(self, board_id: str, query: str) -> str:
        """What of ``board_id`` matched ``query`` (one line, then the text around the match)."""
        for hit in self.hits(query):
            if hit.id == board_id:
                return q.describe(hit)
        return ""

    # ---- Queries -----------------------------------------------------------------------------

    def board_info(self, board_id: str) -> dict[str, Any]:
        store = self.store
        row = store.get_board(board_id)
        if row is None:
            raise NotFoundError(f"No board '{board_id}' in the library")
        path = self.resolve(row["path"])
        return {**row, "file": path.as_posix() if path is not None else None, "exists": self._present(row),
                "bins": store.bins_of(row["id"]), "tags": store.tags_of(row["id"])}

    # ---- Commands ----------------------------------------------------------------------------

    @_command
    def status(self) -> dict[str, Any]:
        """Where the library is, whether it is writable, how it opened and what it holds."""
        store = self.store
        report = self.report
        return {"database": store.path.as_posix(), "backups": str(self.backups_folder()),
                "read_only": store.read_only, "opened": report.status if report else "",
                "summary": report.summary() if report else "", "counts": store.counts(),
                "undo": store.undo_label(), "excluded": self.excluded_folders()}

    @_command
    def info(self, board: str) -> dict[str, Any]:
        """A board's entry: its fields, file, whether it is there, its bins and tags."""
        return self.board_info(self.board_id(board))

    @_command
    def add(self, path: str, bin: str | None = None) -> dict[str, Any]:  # noqa: A002
        """Add a board file to the library (Unsorted, or into ``bin``); returns its entry."""
        real = Path(path).expanduser()
        if not real.is_file():
            raise CommandError(f"There is no board file at {real.as_posix()}")
        if self.is_excluded(real):
            raise CommandError(f"{real.as_posix()} is in an excluded folder and can't be added")
        store = self.store
        stored = self.stored(real)
        file_id = read_board_id(real)
        row = store.get_board(file_id) if file_id else None
        by_path = store.find_board_by_path(stored)
        fields = self._file_fields(real)
        if row is not None:
            board_id = row["id"]
            if row["path"] != stored and not self._present(row):
                store.touch(board_id, path=stored, missing=0, stamped=1, **fields)
        elif by_path is not None and not (file_id and by_path["stamped"]):
            board_id = by_path["id"]
            if file_id:
                board_id = store.rekey_board(board_id, file_id, stamped=1, missing=0, **fields)
        else:
            if by_path is not None:  # that entry is another board, whose file was replaced by this one
                store.touch(by_path["id"], missing=1)
            board_id = store.add_board(stored, file_id, stamped=bool(file_id), **fields)
            if not file_id:
                self._give_id(real, board_id)
        if bin is not None:
            store.place(board_id, self.bin_id(bin))
        return self.board_info(board_id)

    @_command
    def new_board(self, name: str | None = None, bin: str | None = None) -> dict[str, Any] | None:  # noqa: A002
        """Make an empty board in the library's own folder, saved and filed (in ``bin``, else Unsorted) at once.

        It becomes the open board (the app asks about unsaved changes first); returns its entry, or None
        when the user cancelled."""
        store = self.store
        # Everything that can be refused is, before the open board is closed.
        if store.read_only:
            raise CommandError("The library is open in another pixelRef window: make the board there")
        bin_id = self.bin_id(bin) if bin else None
        if bin_id is not None and (store.get_bin(bin_id) or {}).get("kind") != "bin":
            raise CommandError("A smart bin lists what matches its search: choose an ordinary bin")
        folder = self.boards_folder()
        if folder is None:  # pragma: no cover  (the store opened, so there is one)
            raise CommandError("This session has no board library")
        if self.is_excluded(folder):
            raise CommandError(f"The library's boards folder {folder.as_posix()} is in an excluded folder")
        files = self.session.services.get("files")
        title = str(name or "").strip() or (files.new_name() if files is not None else "New Board")
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise CommandError(f"The library's boards folder can't be made: {exc}") from exc
        target = _board_file(folder, title, taken=self._taken)
        commands = self.session.commands
        in_app = commands.exists("file.new")
        commands.execute("file.new" if in_app else "new_scene")
        if in_app and self.session.unsaved:  # cancelled: the board with the changes is still open
            return None
        self._creating = True
        try:
            saved = commands.execute("file.save_to" if in_app else "save_scene", str(target))
        finally:
            self._creating = False
        if not saved:  # the app has said why
            return None
        board_id = board_id_of(self.session.scene)
        with store.batch("New board"):
            store.add_board(self.stored(target), board_id, name=name.strip() if name and name.strip() else target.stem,
                            stamped=True, **self._file_fields(target))
            if bin_id is not None:
                store.place(board_id, bin_id)
        return self.board_info(board_id)

    @_command
    def remove(self, board: str) -> int:
        """Remove a board from the library (never its file) into Recently Removed; returns the trash id."""
        return self.store.remove_board(self.board_id(board))

    @_command
    def dismiss(self, board: str) -> int:
        """Remove a board and never add it again automatically; returns the trash id."""
        return self.store.dismiss(self.board_id(board))

    @_command
    def bin_new(self, name: str, parent: str | None = None, smart_query: str | None = None) -> str:
        """A new bin (or a smart bin: a saved search) at the root or in ``parent``; returns its id."""
        store = self.store
        parent_id = self.bin_id(parent) if parent else None
        if smart_query:
            return store.new_bin(name, parent_id, kind="smart", query=smart_query)
        return store.new_bin(name, parent_id)

    @_command
    def bin_set(self, bin: str, name: str | None = None, color: str | None = None,  # noqa: A002
                icon: str | None = None, note: str | None = None, query: str | None = None) -> dict[str, Any]:
        """Change a bin's name, colour, icon, note or (smart bin) search; returns the bin.

        A colour is a palette name (red, orange…) or ``#rrggbb``; "" clears it."""
        store = self.store
        bin_id = self.bin_id(bin)
        fields = {k: v for k, v in (("name", name), ("color", color_value(color)), ("icon", icon), ("note", note),
                                    ("query", query)) if v is not None}
        if "query" in fields and (store.get_bin(bin_id) or {}).get("kind") == "smart" and not fields["query"].strip():
            raise CommandError("A smart bin needs a search")
        store.update_bin(bin_id, **fields)
        return store.get_bin(bin_id) or {}

    @_command
    def board_set(self, board: str, name: str | None = None, color: str | None = None,
                  icon: str | None = None, note: str | None = None) -> dict[str, Any]:
        """Change a board's name, colour, icon or note; returns its entry. Renaming a board that is kept
        in the library renames its file too; a file you saved elsewhere keeps its name.

        A colour is a palette name (red, orange…) or ``#rrggbb``; "" clears it. One library undo step."""
        board_id = self.board_id(board)
        fields = {k: v for k, v in (("name", name), ("color", color_value(color)), ("icon", icon), ("note", note))
                  if v is not None}
        if "name" in fields and not fields["name"].strip():
            raise CommandError("A board needs a name")
        moved = self._rename_file(board_id, fields["name"].strip()) if "name" in fields else None
        if moved is not None:
            fields["path"] = self.stored(moved[1])
        try:
            self.store.update_board(board_id, **fields)
        except Exception:
            if moved is not None:
                self._move_file(moved[1], moved[0])
            raise
        return self.board_info(board_id)

    def _taken(self, path: Path) -> bool:
        """A file of that name is there, or a closed board still has unsaved changes kept for one."""
        files = self.session.services.get("files")
        return path.exists() or (files is not None and files.has_kept_changes(str(path)))

    def _rename_file(self, board_id: str, name: str) -> tuple[Path, Path] | None:
        """Give a board that is kept in the library the file name for ``name``. Returns (old, new), or
        None when there is nothing to rename: a file saved elsewhere is the user's own."""
        store = self.store
        if store.read_only:
            raise CommandError("The library is open in another pixelRef window: rename the board there")
        row = store.get_board(board_id)
        file = self.resolve(row["path"]) if row is not None else None
        if file is None or not self.is_own(file) or not self._present(row):
            return None
        target = _board_file(file.parent, name, keep=file, taken=self._taken)
        if target.name == file.name:
            return None
        self._move_file(file, target)
        return file, target

    def _move_file(self, old: Path, new: Path) -> None:
        """Rename one of the library's own files, and tell whoever has the board open."""
        from pixelref.builtins.collab import livelock

        if livelock.is_fresh(livelock.read(old)):
            raise CommandError(f"{old.name} is being worked on by several people: rename it when they have finished")
        if new.exists() and not _same_file(old, new):
            raise CommandError(f"There is a file called {new.name} already")
        if not self._copying.acquire(timeout=RENAME_WAIT):
            raise CommandError("The library is being backed up: try again in a moment")
        try:
            for attempt in range(RENAME_TRIES):
                try:
                    os.rename(old, new)
                    break
                except PermissionError as exc:  # a virus scanner or a sync tool is reading it
                    if attempt == RENAME_TRIES - 1:
                        raise CommandError(f"{old.name} is in use by another program: try again") from exc
                    time.sleep(0.05)
                except OSError as exc:
                    raise CommandError(f"{old.name} can't be renamed: {exc}") from exc
        finally:
            self._copying.release()
        files = self.session.services.get("files")
        if files is not None:
            files.renamed(str(old), str(new))
        elif self.session.scene_path is not None and _norm(self.session.scene_path) == _norm(old):
            self.session.scene_path = new

    @_command
    def bin_move(self, bin: str, parent: str | None = None) -> None:  # noqa: A002
        """Move a bin into another (None: to the root); never into itself or its own sub-bins."""
        self.store.move_bin(self.bin_id(bin), self.bin_id(parent) if parent else None)

    @_command
    def bin_delete(self, bin: str) -> int:  # noqa: A002
        """Delete a bin and its sub-bins into Recently Removed (boards stay); returns the trash id."""
        return self.store.delete_bin(self.bin_id(bin))

    @_command
    def place(self, board: str, bin: str) -> bool:  # noqa: A002
        """Put a board in a bin too (a clone when it is already in another); False if already there."""
        return self.store.place(self.board_id(board), self.bin_id(bin))

    @_command
    def move(self, board: str, from_bin: str | None, to_bin: str) -> None:
        """Move a board from one bin (None: from Unsorted) to another, keeping its other placements."""
        self.store.move(self.board_id(board), self.bin_id(from_bin) if from_bin else None, self.bin_id(to_bin))

    @_command
    def unplace(self, board: str, bin: str) -> int | None:  # noqa: A002
        """Take a board out of a bin (its last bin sends it to Unsorted); returns the trash id."""
        return self.store.unplace(self.board_id(board), self.bin_id(bin))

    @_command
    def tag(self, owner: str, tags: list[str] | str) -> list[str]:
        """Set the tags of a board or a bin (a list, or text like "hero, #wip"); returns them."""
        return self.store.set_tags(self.owner_id(owner), _tag_list(tags))

    @_command
    def find(self, query: str, limit: int | None = 50) -> list[dict[str, Any]]:
        """Boards matching a query, best first, as {id, name, score, fields, snippet} dicts.

        Words, "phrases", #tag, name:, note:, path:, bin:, missing:, unsorted:, opened:7d, color:;
        in: looks only inside boards, lib: only at the library's fields; -term leaves out."""
        return [hit.to_dict() for hit in self.hits(query, limit or None)]

    @_command
    def reindex(self, boards: list[str] | None = None, wait: bool = False, force: bool = False) -> dict[str, Any]:
        """Index what is inside boards for search, on a worker thread (``wait``: return when done).

        Default: every board whose file is there; unchanged boards are skipped unless ``force``."""
        store = self.store
        folder, cache = self.folder(), self.cache
        if folder is None or cache is None:
            raise CommandError("This session has no board library")
        if self.reindex_state.get("running"):
            raise CommandError("The search index is already being rebuilt")
        ids = [self.board_id(b) for b in ([boards] if isinstance(boards, str) else boards)] if boards else \
            [b["id"] for b in store.boards()]
        jobs: list[tuple[str, str]] = []
        for board_id in ids:
            row = store.get_board(board_id)
            path = self.resolve(row["path"]) if row is not None else None
            if path is not None and path.is_file():
                jobs.append((board_id, str(path)))
        state: dict[str, Any] = {"running": True, "done": 0, "total": len(jobs), "indexed": 0, "skipped": 0,
                                 "failed": 0, "missing": len(ids) - len(jobs), "cancel": False}
        self.reindex_state = state
        types = self.session.types

        def work() -> None:
            try:
                reindex_files(folder, jobs, types, state, force=force, fts=cache.fts)
            except Exception:  # noqa: BLE001
                log.exception("Rebuilding the library's search index failed")
            finally:
                cache.generation += 1  # searches read the new index
                state["running"] = False

        thread = threading.Thread(target=work, daemon=True, name="library-reindex")
        thread.start()
        if wait:
            thread.join()
        return {k: v for k, v in state.items() if k != "cancel"}

    @_command
    def file_by_folder(self, boards: list[str] | str | None = None) -> dict[str, Any]:
        """File boards (default: all of Unsorted) into bins that mirror their folders on disk.

        Bins start at the folder the boards share; existing bins of the same name are reused. One undo
        step; the library is backed up first. Returns {"bins": new bin ids, "filed": count}."""
        store = self.store
        refs = [boards] if isinstance(boards, str) else list(boards or ())
        ids = [self.board_id(b) for b in refs] if refs else [r["id"] for r in store.unsorted(1 << 30, 0, None)]
        folders: dict[str, Path] = {}
        for board_id in dict.fromkeys(ids):
            row = store.get_board(board_id)
            file = self.resolve(row["path"]) if row is not None else None
            if file is not None:
                folders[board_id] = Path(os.path.abspath(file)).parent
        if not folders:
            return {"bins": [], "filed": 0}
        try:
            root: Path | None = Path(os.path.commonpath([str(f) for f in folders.values()]))
        except ValueError:  # different drives: each drive's folders from the drive down
            root = None
        base = root.parent if root is not None and root.parent != root else root
        try:
            self._backup()
        except Exception:  # noqa: BLE001 - a failed backup is logged; filing is one undo step anyway
            log.exception("The backup before File by Disk Folder failed")
        created: list[str] = []
        known: dict[tuple[str, ...], str | None] = {(): None}
        filed = 0

        def bin_for(folder: Path) -> str | None:
            parts = folder.relative_to(base).parts if base is not None else folder.parts[1:]
            parent = None
            for depth in range(1, len(parts) + 1):
                key = tuple(p.casefold() for p in parts[:depth])
                if key in known:
                    parent = known[key]
                    continue
                name = parts[depth - 1]
                same = [b for b in store.children(parent)["bins"]
                        if b["kind"] == "bin" and b["name"].casefold() == name.casefold()]
                if same:
                    bin_id = same[0]["id"]
                else:
                    bin_id = store.new_bin(name, parent)
                    created.append(bin_id)
                known[key] = parent = bin_id
            return parent

        with store.batch("File by disk folder"):
            for board_id, folder in folders.items():
                target = bin_for(folder)
                if target is not None and store.place(board_id, target):
                    filed += 1
        return {"bins": created, "filed": filed}

    @_command
    def relink(self, board: str, path: str) -> dict[str, Any]:
        """Point a board's entry at the file it moved to; refused when that file is another board."""
        store = self.store
        board_id = self.board_id(board)
        row = store.get_board(board_id) or {}
        real = Path(path).expanduser()
        if not real.is_file():
            raise CommandError(f"There is no board file at {real.as_posix()}")
        if self.is_excluded(real):
            raise CommandError(f"{real.as_posix()} is in an excluded folder")
        file_id = read_board_id(real)
        if file_id and file_id != board_id:
            if row.get("stamped") or store.get_board(file_id) is not None:
                raise CommandError(f"{real.as_posix()} is another board (id {file_id})")
            board_id = store.rekey_board(board_id, file_id)
        store.relink(board_id, self.stored(real))
        if file_id:
            store.touch(board_id, stamped=1, **self._file_fields(real))
        return self.board_info(board_id)

    @_command
    def locate(self, folder: str | None = None, boards: list[str] | None = None) -> dict[str, Any]:
        """Find missing boards in ``folder`` (and their known folders) by the id in their header;
        boards without an id by a unique file name. Relinks what it finds."""
        store = self.store
        targets = [self.board_id(b) for b in boards] if boards else \
            [b["id"] for b in store.boards() if not self._present(b)]
        files: dict[str, Path] = {}

        def take(path: Path) -> None:
            if path.is_file() and not self.is_excluded(path):
                files.setdefault(_norm(path), path)

        if folder:
            for path in Path(folder).expanduser().rglob("*.pxref"):
                take(path)
        own = self.boards_folder()
        if own is not None and own.is_dir():
            for path in own.glob("*.pxref"):
                take(path)
        known: set[str] = set()
        for row in store.boards():
            parent = self.resolve(row["path"])
            if parent is None or _norm(parent.parent) in known:
                continue
            known.add(_norm(parent.parent))
            try:
                for path in parent.parent.glob("*.pxref"):
                    take(path)
            except OSError:
                continue
        claimed = {_norm(p) for p in (self.resolve(b["path"]) for b in store.boards()) if p is not None}
        by_id: dict[str, list[Path]] = {}
        by_name: dict[str, list[Path]] = {}
        for key, path in files.items():
            file_id = read_board_id(path)
            if file_id:
                by_id.setdefault(file_id, []).append(path)
            elif key not in claimed:
                by_name.setdefault(path.name.lower(), []).append(path)
        result: dict[str, Any] = {"found": [], "not_found": [], "ambiguous": [], "scanned": len(files)}
        for board_id in targets:
            row = store.get_board(board_id)
            if row is None:
                continue
            matches = by_id.get(board_id, [])
            if not matches and not row["stamped"]:
                matches = by_name.get(Path(row["path"]).name.lower(), [])
            item = {"board": board_id, "name": row["name"]}
            if len(matches) == 1:
                found = matches[0]
                store.relink(board_id, self.stored(found))
                if found in by_id.get(board_id, []):
                    store.touch(board_id, stamped=1)
                result["found"].append({**item, "path": found.as_posix()})
            elif matches:
                result["ambiguous"].append({**item, "paths": sorted(p.as_posix() for p in matches)})
            else:
                if not row["missing"]:
                    store.touch(board_id, missing=1)
                result["not_found"].append(item)
        return result

    @_command
    def open(self, board: str) -> str:
        """Open a library board (in the app through File > Open, so unsaved changes are asked about)."""
        board_id = self.board_id(board)
        row = self.store.get_board(board_id) or {}
        path = self.resolve(row.get("path", ""))
        if path is None or not path.is_file():
            raise CommandError(f"'{row.get('name', board)}' is missing: its file isn't at {row.get('path')}")
        commands = self.session.commands
        if commands.exists("file.open_path"):
            commands.execute("file.open_path", path.as_posix())
        else:
            commands.execute("open_scene", path.as_posix())
        return path.as_posix()

    @_command
    def import_into(self, board: str) -> list[str]:
        """Add a library board's contents to the open board (one undo step); returns the new roots."""
        board_id = self.board_id(board)
        row = self.store.get_board(board_id) or {}
        path = self.resolve(row.get("path", ""))
        if path is None or not path.is_file():
            raise CommandError(f"'{row.get('name', board)}' is missing: its file isn't at {row.get('path')}")
        return self.session.commands.execute("import_scene", path.as_posix())

    @_command
    def undo(self) -> str | None:
        """Undo the last library change (its own history, apart from the board's); returns its label.
        Undoing a rename gives the library's file its old name back."""
        store = self.store
        before = {row["id"]: row["path"] for row in store.boards() if self.is_own(self.resolve(row["path"]))}
        label = store.undo()
        for board_id, stored in before.items():
            row = store.get_board(board_id)
            if row is None or row["path"] == stored:
                continue
            old, new = self.resolve(stored), self.resolve(row["path"])
            if old is None or not old.is_file() or read_board_id(old) != board_id:
                continue
            try:
                if new is None or not self.is_own(new):
                    raise CommandError("its file isn't in the library's folder")
                self._move_file(old, new)
            except CommandError as exc:
                log.warning("Undo left the file %s as it is: %s", old, exc)
                store.touch(board_id, path=stored)  # the name is undone; the entry still finds the file
        return label

    def _backup(self) -> bk.BackupInfo:
        folder = self.backups_folder()
        if folder is None:  # pragma: no cover  (the store opened, so there is one)
            raise CommandError("The board library has no backup folder")
        return bk.backup(self.store, folder)

    @staticmethod
    def _backup_dict(info: bk.BackupInfo, details: bool = False) -> dict[str, Any]:
        out = {"name": info.path.name, "path": info.path.as_posix(), "time": _when(info.time)}
        if details:
            out["counts"] = info.counts()
            out["ok"] = bk.check_file(info.path)
        return out

    @_command
    def backup(self) -> dict[str, Any]:
        """Back up the library and its own boards now (and drop old backups by the keep rules); returns the
        backup, with how many boards were copied, unchanged or failed."""
        info = self._backup_dict(self._backup())
        return {**info, "boards": self.backup_boards(wait=True)}

    def backup_boards(self, wait: bool = False, min_age: float = 0.0) -> dict[str, int]:
        """Copy the library's own boards that changed into the backups, on a worker thread (``wait``:
        here, returning the counts). ``min_age``: not a board copied less than that many seconds ago."""
        boards, folder = self.boards_folder(), self.backups_folder()
        if boards is None or folder is None or self.store.read_only or not boards.is_dir():
            return {}
        if not self._copying.acquire(blocking=wait):
            return {}  # already being done

        def work() -> dict[str, int]:
            try:
                return bk.backup_boards(boards, folder, read_board_id, min_age)
            except Exception:  # noqa: BLE001
                log.exception("Backing up the library's boards failed")
                return {"copied": 0, "unchanged": 0, "failed": 1}
            finally:
                self._copying.release()

        if wait:
            return work()
        threading.Thread(target=work, daemon=True, name="library-boards-backup").start()
        return {}

    @_command
    def board_backups(self, board: str) -> list[dict[str, Any]]:
        """The backup copies of one of the library's own boards, newest first: name, path and save time."""
        folder = self.backups_folder()
        copies = bk.list_board_copies(folder, self.board_id(board)) if folder is not None else []
        return [self._backup_dict(c) for c in copies]

    @_command
    def restore_board(self, board: str, name: str | None = None) -> dict[str, Any]:
        """Put one of the library's own boards back from a backup copy (the newest, or by file name).

        A file that is still there is copied into the backups first; returns the board's entry."""
        store, folder = self.store, self.backups_folder()
        if store.read_only:
            raise CommandError("The library is open in another pixelRef window: restore the board there")
        board_id = self.board_id(board)
        row = store.get_board(board_id) or {}
        path = self.resolve(row.get("path", ""))
        if path is None or folder is None or not self.is_own(path):
            raise CommandError(f"'{row.get('name', board)}' isn't kept in the library's own folder: it has no backups")
        copies = [c for c in bk.list_board_copies(folder, board_id) if name is None or c.path.name == name]
        if not copies:
            raise CommandError(f"No backup of '{row['name']}'" + (f" called '{name}'" if name else ""))
        try:
            data = copies[0].path.read_bytes()
            if path.is_file():
                bk.copy_board(path, board_id, folder)
            path.parent.mkdir(parents=True, exist_ok=True)
            partial = path.with_name(path.name + ".partial")
            partial.write_bytes(data)
            os.replace(partial, path)
        except OSError as exc:
            raise CommandError(f"The board couldn't be restored: {exc}") from exc
        store.touch(board_id, missing=0, stamped=1, **self._file_fields(path))
        return self.board_info(board_id)

    @_command
    def backups(self) -> list[dict[str, Any]]:
        """The library's backups, newest first: name, path, time, row counts and whether it checks out."""
        folder = self.backups_folder()
        return [self._backup_dict(b, details=True) for b in bk.list_backups(folder)] if folder else []

    def daily_backup(self, now: datetime | None = None) -> dict[str, Any] | None:
        """The once-a-day backup while the app runs: when the library changed and the newest
        backup is a day old. Returns the backup, or None."""
        if self._shared is None or self.store.read_only or not bk.changed_since_backup(self.store):
            return None
        now = now or datetime.now()
        newest = bk.list_backups(self.backups_folder())
        if newest and now - newest[0].time < DAILY:
            return None
        return self._backup_dict(bk.backup(self.store, self.backups_folder(), now))

    @_command
    def restore(self, name: str) -> dict[str, Any]:
        """Replace the library with a backup (by file name); the current library is backed up first."""
        folder = self.backups_folder()
        wanted = str(name).strip()
        backups = bk.list_backups(folder) if folder else []
        match = [b for b in backups if wanted in (b.path.name, b.path.stem)]
        if not match:
            raise CommandError(f"No library backup '{name}'")
        source = match[0]
        if not bk.check_file(source.path):
            raise CommandError(f"The backup {source.path.name} fails its check; choose another")
        store = self.store
        before = bk.backup(store, folder, prune_old=False)
        conn = sqlite3.connect(source.path.resolve().as_uri() + "?mode=ro", uri=True)
        try:
            tables = export_connection(conn)
        finally:
            conn.close()
        store.import_data(tables)
        self._adopt_own_boards(store)  # boards made since that backup
        return {"restored": source.path.name, "backup": before.path.name, "counts": store.counts()}

    @_command
    def check(self) -> dict[str, Any]:
        """A full integrity check of the library database."""
        result = self.store.quick_check(full=True)
        return {"ok": result == ["ok"], "result": result}

    @_command
    def export(self, path: str) -> str:
        """Write the whole library as plain JSON (to import here or on another machine)."""
        return bk.export_json(self.store, Path(path).expanduser()).as_posix()

    @_command
    def import_json(self, path: str, merge: bool = False) -> dict[str, Any]:
        """Replace the library with a JSON export (or add what isn't there, ``merge``); backs up first."""
        store = self.store
        before = self._backup()
        bk.import_json(store, Path(path).expanduser(), merge=merge)
        return {"backup": before.path.name, "counts": store.counts()}

    @_command
    def rebuild(self, folders: list[str] | str, json_export: str | None = None) -> dict[str, Any]:
        """Recreate entries from the boards in ``folders`` (headers only), then bins and tags by id
        from a JSON export; backs up first."""
        store = self.store
        before = self._backup()
        folders = [folders] if isinstance(folders, str) else list(folders)
        report = bk.rebuild_from_folders(store, [Path(f).expanduser() for f in folders], read_board_id,
                                         Path(json_export).expanduser() if json_export else None,
                                         portable=self.stored, resolve=self.resolve)
        return {**report, "backup": before.path.name}

    @_command
    def trash(self) -> list[dict[str, Any]]:
        """Recently Removed: boards, bins and placements, newest first (kept 30 days)."""
        return self.store.trash_list()

    @_command
    def untrash(self, id: int) -> str:  # noqa: A002
        """Put a removed board, bin or placement back; returns the restored item's id."""
        return self.store.untrash(int(id))


def activate(ctx: Any) -> None:
    api = LibraryApi(ctx.session, ctx.settings)
    ctx.provide_service("library", api)
    ctx.track(api.close)
    ctx.on("scene.opened", api.on_opened)
    ctx.on("scene.saved", api.on_saved)
    for name, label in (
        ("status", None), ("info", None), ("add", "Add board"),
        ("new_board", "New library board"), ("board_backups", None), ("restore_board", "Restore board"), ("remove", "Remove board"),
        ("dismiss", "Dismiss board"), ("bin_new", "New bin"), ("bin_set", "Edit bin"), ("bin_move", "Move bin"),
        ("bin_delete", "Delete bin"), ("place", "Place board"), ("move", "Move board"),
        ("unplace", "Remove from bin"), ("tag", "Set tags"), ("board_set", "Edit board"), ("find", None),
        ("reindex", "Rebuild search index"), ("file_by_folder", "File by disk folder"), ("relink", "Relink board"),
        ("locate", "Locate boards"), ("open", "Open board"), ("undo", "Undo library change"),
        ("backup", "Back up library"), ("backups", None), ("restore", "Restore library"), ("check", None),
        ("export", "Export library"), ("import_json", "Import library"), ("rebuild", "Rebuild library"),
        ("trash", None), ("untrash", "Restore removed item"),
    ):
        echo = label is not None
        ctx.command(name, getattr(api, name), label=label, undoable=False, echo=echo)
    # Importing changes the open board: one undo step there.
    ctx.command("import_into", api.import_into, label="Import board")


def activate_ui(ui: Any) -> None:
    from PySide6.QtCore import QTimer

    from .backup_ui import activate_backup_ui
    from .ui import activate_library_ui

    api: LibraryApi = ui.session.services.get("library")
    api.set_data_dir(ui.app.data_dir())

    def daily() -> None:
        try:
            api.daily_backup()
            copy_boards(DAILY.total_seconds())
        except Exception:  # noqa: BLE001
            log.exception("The library's daily backup failed")

    def copy_boards(min_age: float = 0.0) -> None:
        if not api.closed and api.is_open:
            api.backup_boards(min_age=min_age)

    timer = QTimer()
    timer.setInterval(60 * 60 * 1000)  # look hourly; daily_backup backs up once a day at most
    timer.timeout.connect(daily)
    timer.start()
    ui.track(timer.stop)
    lib = activate_library_ui(ui, api)
    activate_backup_ui(ui, api, lib)  # opens the library at startup: recovery dialog, duplicate prompt
    QTimer.singleShot(0, copy_boards)  # after activate_backup_ui's startup, which opens the library
    from .map_ui import activate_map_ui; activate_map_ui(ui, api)  # noqa: E702 - the Library Map view
