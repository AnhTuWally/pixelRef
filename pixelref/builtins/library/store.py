"""The board library's database: a headless sqlite store (no Qt), shared by the panel, scripts and tests.

**Safety.** WAL journal, ``synchronous=FULL``, ``foreign_keys=ON`` (deferred, so the constraints are
checked when a transaction commits). Every public write is one ``BEGIN IMMEDIATE`` transaction, so a
crash keeps the whole change or none of it. The schema version lives in ``PRAGMA user_version``;
``MIGRATIONS`` is a list of steps, run in one transaction after the ``before_migrate`` callback (the
backup). A database written by a newer app is refused before anything is written to it. A store
opened ``read_only`` (a second app instance, see ``acquire_writer``) refuses every write.

**IDs.** Boards and bins both get canonical lowercase uuid4 strings, so a tag owner or a map node is
unambiguous. ``resolve_id`` accepts any case, with or without hyphens, or a unique prefix (git style).

**Unsorted** is virtual: boards with no placement, split by recency (``opened``) into the last
``days`` and Older. Nothing is stored for it.

**Trash.** Removing a board, a bin (with its sub-bins) or a placement deletes the rows and keeps them
as JSON in ``trash`` (one row per removal), so ``untrash`` puts every row back; rows whose bin or
board has since gone are skipped, and a bin whose parent has gone comes back at the root.

**Undo** (the last ``UNDO_LIMIT`` actions) is the classic sqlite undo log: temporary triggers on every
library table write the inverse SQL of each insert, update (per changed column) and delete into a
temp table, tagged with the running action. ``undo()`` replays one action's inverse statements newest
first, in one transaction. Book-keeping writes (``touch``, backups, purges) are not undoable, and bulk
replacements (import, rebuild) clear the stack.

Board paths are stored as given: the plugin passes portable (``${ROOT}/…``) strings.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import time
import uuid
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from urllib.parse import quote

log = logging.getLogger(__name__)


def read_only_uri(path: Path | str) -> str:
    """The SQLite URI that opens the database at ``path`` read-only.

    Ordinary absolute paths are written here: from Python 3.14 on ``Path.as_uri`` imports urllib.request
    (http.client, ssl…), ~30 ms the check of the library's boards would take from every start.
    """
    path = Path(path).resolve()
    text = path.as_posix()
    drive = text[:2] if text[1:3] == ":/" else ""
    if drive or (text.startswith("/") and not text.startswith("//")):
        return f"file://{'/' if drive else ''}{drive}{quote(os.fsencode(text[len(drive):]))}?mode=ro"
    return path.as_uri() + "?mode=ro"


UNDO_LIMIT = 50
TRASH_DAYS = 30
UNSORTED_DAYS = 60
MIN_PREFIX = 4
DAY = 86400.0

BOARD_FIELDS = ("path", "name", "note", "color", "icon", "added", "opened", "modified", "size",
                "missing", "stamped")
BIN_FIELDS = ("parent", "name", "note", "color", "icon", "kind", "query", "sort")
BIN_KINDS = ("bin", "smart")

# Exported / imported tables, in an order that satisfies the foreign keys, with their sort keys.
TABLES: dict[str, str] = {
    "boards": "id",
    "bins": "id",
    "placements": "bin_id, board_id",
    "tags": "owner_id, tag",
    "ignored": "board_id",
    "trash": "id",
    "map_pos": "node_id",
    "map_folded": "bin_id",
}

_SCHEMA_V1 = (
    """CREATE TABLE meta(key TEXT PRIMARY KEY, value)""",
    """CREATE TABLE boards(
        id TEXT PRIMARY KEY, path TEXT NOT NULL, name TEXT NOT NULL DEFAULT '',
        note TEXT NOT NULL DEFAULT '', color TEXT NOT NULL DEFAULT '', icon TEXT NOT NULL DEFAULT '',
        added REAL, opened REAL, modified REAL, size INTEGER,
        missing INTEGER NOT NULL DEFAULT 0, stamped INTEGER NOT NULL DEFAULT 0)""",
    """CREATE INDEX boards_path ON boards(path)""",
    """CREATE INDEX boards_opened ON boards(opened)""",
    """CREATE TABLE bins(
        id TEXT PRIMARY KEY,
        parent TEXT REFERENCES bins(id) DEFERRABLE INITIALLY DEFERRED,
        name TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '', color TEXT NOT NULL DEFAULT '',
        icon TEXT NOT NULL DEFAULT '', kind TEXT NOT NULL DEFAULT 'bin' CHECK (kind IN ('bin', 'smart')),
        query TEXT, sort REAL NOT NULL DEFAULT 0)""",
    """CREATE INDEX bins_parent ON bins(parent, sort)""",
    """CREATE TABLE placements(
        bin_id TEXT NOT NULL REFERENCES bins(id) DEFERRABLE INITIALLY DEFERRED,
        board_id TEXT NOT NULL REFERENCES boards(id) DEFERRABLE INITIALLY DEFERRED,
        sort REAL NOT NULL DEFAULT 0, added REAL,
        PRIMARY KEY (bin_id, board_id))""",
    """CREATE INDEX placements_board ON placements(board_id)""",
    """CREATE TABLE tags(owner_id TEXT NOT NULL, tag TEXT NOT NULL, PRIMARY KEY (owner_id, tag))""",
    """CREATE INDEX tags_tag ON tags(tag)""",
    """CREATE TABLE ignored(board_id TEXT PRIMARY KEY, path TEXT, added REAL)""",
    """CREATE INDEX ignored_path ON ignored(path)""",
    """CREATE TABLE trash(
        id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, item_id TEXT NOT NULL,
        name TEXT NOT NULL DEFAULT '', removed REAL NOT NULL, payload TEXT NOT NULL)""",
    """CREATE INDEX trash_removed ON trash(removed)""",
    """CREATE TABLE map_pos(node_id TEXT PRIMARY KEY, x REAL NOT NULL, y REAL NOT NULL)""",
    """CREATE TABLE map_folded(bin_id TEXT PRIMARY KEY)""",
)


def _migrate_v1(conn: sqlite3.Connection) -> None:
    for statement in _SCHEMA_V1:
        conn.execute(statement)


# One step per schema version: MIGRATIONS[n] takes a database from version n to n + 1. A step runs
# inside the migration transaction, so it must use conn.execute (never executescript, which commits).
MIGRATIONS: list[Callable[[sqlite3.Connection], None]] = [_migrate_v1]
SCHEMA_VERSION = len(MIGRATIONS)


class LibraryError(Exception):
    """A library action that can't be done; the message is meant for the user."""


class ReadOnlyError(LibraryError):
    pass


class SchemaTooNewError(LibraryError):
    pass


class MigrationError(LibraryError):
    pass


class DamagedError(LibraryError):
    """The database file can't be read (``backup.open_or_recover`` sets it aside and recovers)."""


class NotFoundError(LibraryError):
    pass


class AmbiguousIdError(LibraryError):
    def __init__(self, text: str, matches: list[str]) -> None:
        super().__init__(f"'{text}' matches {len(matches)} items: {', '.join(matches)}")
        self.matches = matches


class ExcludedPathError(LibraryError):
    pass


# ---- IDs ----------------------------------------------------------------------------------------

def new_id() -> str:
    return str(uuid.uuid4())


def canonical_id(value: Any) -> str | None:
    """The canonical lowercase hyphenated form of a uuid4, or None when ``value`` isn't one."""
    try:
        parsed = uuid.UUID(str(value).strip())
    except (ValueError, AttributeError, TypeError):
        return None
    return str(parsed) if parsed.version == 4 else None


def _hyphenate(hex_prefix: str) -> str:
    """A hex prefix laid out like the canonical form (hyphens after 8, 12, 16 and 20 digits)."""
    out = hex_prefix[:8]
    for start, end in ((8, 12), (12, 16), (16, 20), (20, 32)):
        if len(hex_prefix) > start:
            out += "-" + hex_prefix[start:end]
    return out


def normalize_tags(tags: Iterable[str]) -> list[str]:
    """Strip ``#`` and spaces; drop empties and duplicates (case-insensitive, first spelling wins)."""
    seen: dict[str, str] = {}
    for tag in tags:
        text = str(tag).strip().lstrip("#").strip()
        if text and text.casefold() not in seen:
            seen[text.casefold()] = text
    return sorted(seen.values(), key=str.casefold)


def _norm_folder(path: str | Path) -> str:
    return os.path.normcase(os.path.normpath(os.path.abspath(os.path.expanduser(str(path)))))


# ---- Single writer ------------------------------------------------------------------------------

def acquire_writer(db_path: Path):
    """Try to become the library's only writer: an ``OwnerLock`` next to the database, or None.

    The caller keeps the lock while it holds the writable store and releases it on close; a second
    instance gets None and should open the store with ``read_only=True``.
    """
    from pixelref.builtins.file.workspace import OwnerLock

    lock = OwnerLock(Path(db_path).with_name(Path(db_path).name + ".lock"))
    return lock if lock.acquire() else None


# ---- The store ----------------------------------------------------------------------------------

class LibraryStore:
    """The library database. Every public method is one transaction; rows come back as dicts."""

    def __init__(self, path: Path | str, read_only: bool = False, *,
                 before_migrate: Callable[[Path, int], Any] | None = None,
                 migrations: list[Callable[[sqlite3.Connection], None]] | None = None) -> None:
        self.path = Path(path)
        self.read_only = read_only
        self.excluded_folders: list[str] = []
        self._migrations = MIGRATIONS if migrations is None else migrations
        self._listeners: list[Callable[[str], None]] = []
        self._in_write = False
        self.conn = self._open(before_migrate)

    # -- opening, migrations --

    @property
    def schema_version(self) -> int:
        return len(self._migrations)

    def _uri(self) -> str:
        return read_only_uri(self.path)

    def _peek_version(self) -> int:
        """``user_version`` straight from the file header (offset 60), without opening a connection,
        so a database this app must refuse is not touched at all (not even a ``-shm`` beside it)."""
        try:
            with open(self.path, "rb") as handle:
                header = handle.read(100)
        except OSError as exc:
            raise DamagedError(f"The library database {self.path} can't be read: {exc}") from exc
        if len(header) < 100 or not header.startswith(b"SQLite format 3\x00"):
            raise DamagedError(f"The library database {self.path} isn't a readable database")
        return int.from_bytes(header[60:64], "big", signed=True)

    def _check_too_new(self, version: int) -> None:
        if version > self.schema_version:
            raise SchemaTooNewError(
                f"The library at {self.path} was written by a newer pixelRef (schema {version}, this "
                f"version knows {self.schema_version}). It was left untouched; update pixelRef to open it.")

    def _open(self, before_migrate: Callable[[Path, int], Any] | None) -> sqlite3.Connection:
        exists = self.path.is_file() and self.path.stat().st_size > 0
        target = self.schema_version
        if self.read_only and not exists:
            raise LibraryError(f"There is no library at {self.path}")
        version = self._peek_version() if exists else 0
        self._check_too_new(version)
        if self.read_only:
            conn = sqlite3.connect(self._uri(), uri=True, isolation_level=None, timeout=5)
            conn.row_factory = sqlite3.Row
            try:
                live = conn.execute("PRAGMA user_version").fetchone()[0]  # the header can lag the WAL
                self._check_too_new(live)
                if live < target:
                    raise LibraryError(f"The library at {self.path} needs upgrading by the instance "
                                       "that writes it")
            except Exception:
                conn.close()
                raise
            return conn
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            conn = sqlite3.connect(str(self.path), isolation_level=None, timeout=5)
            conn.row_factory = sqlite3.Row
            # The header can lag behind a WAL that was never checkpointed: ask sqlite as well.
            live = conn.execute("PRAGMA user_version").fetchone()[0]
            if live != version:
                if live > target:
                    conn.close()
                    self._check_too_new(live)
                version = live
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=FULL")
            conn.execute("PRAGMA foreign_keys=ON")
        except sqlite3.DatabaseError as exc:
            raise DamagedError(f"The library database {self.path} can't be opened: {exc}") from exc
        if version < target:
            if exists and version > 0 and before_migrate is not None:
                before_migrate(self.path, version)
            try:
                conn.execute("BEGIN IMMEDIATE")
                for step in self._migrations[version:]:
                    step(conn)
                conn.execute(f"PRAGMA user_version={target}")
                conn.execute("COMMIT")
            except Exception as exc:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                conn.close()
                raise MigrationError(f"Upgrading the library from schema {version} to {target} "
                                     f"failed, nothing was changed: {exc}") from exc
        self._install_undo(conn)
        return conn

    def close(self) -> None:
        if self.conn is not None:
            self.conn.close()
            self.conn = None  # type: ignore[assignment]

    def __enter__(self) -> "LibraryStore":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    def quick_check(self, full: bool = False) -> list[str]:
        """``PRAGMA quick_check`` (or the full ``integrity_check``): ``["ok"]`` when healthy."""
        pragma = "integrity_check" if full else "quick_check"
        return [row[0] for row in self.conn.execute(f"PRAGMA {pragma}")]

    # -- undo log --

    def _install_undo(self, conn: sqlite3.Connection) -> None:
        conn.execute("CREATE TEMP TABLE undo_state(action INTEGER NOT NULL)")
        conn.execute("INSERT INTO undo_state VALUES (0)")
        conn.execute("CREATE TEMP TABLE undo_actions(id INTEGER PRIMARY KEY, label TEXT NOT NULL)")
        conn.execute("CREATE TEMP TABLE undo_log(seq INTEGER PRIMARY KEY, action INTEGER NOT NULL, "
                     "sql TEXT NOT NULL)")
        on = "WHEN (SELECT action FROM undo_state) > 0"
        log_sql = "INSERT INTO undo_log(action, sql) VALUES ((SELECT action FROM undo_state), {})"
        for table in TABLES:
            cols = [row[1] for row in conn.execute(f"PRAGMA main.table_info({table})")]
            values = "||','||".join(f"quote(old.{c})" for c in cols)
            insert = (f"'INSERT INTO {table}(rowid,{','.join(cols)}) VALUES('||old.rowid||','||"
                      f"{values}||')'")
            delete = f"'DELETE FROM {table} WHERE rowid='||new.rowid"
            conn.execute(f"CREATE TEMP TRIGGER undo_{table}_i AFTER INSERT ON main.{table} {on} BEGIN "
                         f"{log_sql.format(delete)}; END")
            conn.execute(f"CREATE TEMP TRIGGER undo_{table}_d BEFORE DELETE ON main.{table} {on} BEGIN "
                         f"{log_sql.format(insert)}; END")
            for col in cols:
                update = f"'UPDATE {table} SET {col}='||quote(old.{col})||' WHERE rowid='||old.rowid"
                conn.execute(f"CREATE TEMP TRIGGER undo_{table}_u_{col} AFTER UPDATE OF {col} ON "
                             f"main.{table} {on} AND old.{col} IS NOT new.{col} BEGIN "
                             f"{log_sql.format(update)}; END")

    def can_undo(self) -> bool:
        if self.read_only:
            return False
        return self.conn.execute("SELECT 1 FROM undo_actions LIMIT 1").fetchone() is not None

    def undo_label(self) -> str | None:
        if self.read_only:
            return None
        row = self.conn.execute("SELECT label FROM undo_actions ORDER BY id DESC LIMIT 1").fetchone()
        return row[0] if row else None

    def undo(self) -> str | None:
        """Revert the last undoable action; returns its label, or None when there is nothing to undo."""
        self._check_writable()
        row = self.conn.execute("SELECT id, label FROM undo_actions ORDER BY id DESC LIMIT 1").fetchone()
        if row is None:
            return None
        action, label = row
        statements = [r[0] for r in self.conn.execute(
            "SELECT sql FROM undo_log WHERE action=? ORDER BY seq DESC", (action,))]
        try:
            with self._transaction(f"Undo {label}", undoable=False):
                for statement in statements:
                    self.conn.execute(statement)
                self._drop_undo(action)
        except sqlite3.DatabaseError as exc:
            self._drop_undo(action)  # it can't be replayed: never leave a broken entry on the stack
            raise LibraryError(f"Can't undo '{label}': {exc}") from exc
        return label

    def _drop_undo(self, action: int) -> None:
        self.conn.execute("DELETE FROM undo_log WHERE action=?", (action,))
        self.conn.execute("DELETE FROM undo_actions WHERE id=?", (action,))

    def clear_undo(self) -> None:
        self.conn.execute("DELETE FROM undo_log")
        self.conn.execute("DELETE FROM undo_actions")

    # -- transactions, listeners, change counter --

    def add_listener(self, callback: Callable[[str], None]) -> None:
        """``callback(label)`` runs after every committed change (the panel refreshes from it)."""
        self._listeners.append(callback)

    def remove_listener(self, callback: Callable[[str], None]) -> None:
        if callback in self._listeners:
            self._listeners.remove(callback)

    def _check_writable(self) -> None:
        if self.read_only:
            raise ReadOnlyError("The library is open read-only (another pixelRef instance is "
                                "writing it); changes can't be saved here")

    @contextmanager
    def _transaction(self, label: str, undoable: bool = True, counted: bool = True) -> Iterator[None]:
        self._check_writable()
        if self._in_write:  # nested call from another method: part of the outer transaction
            yield
            return
        conn = self.conn
        self._in_write = True
        try:
            conn.execute("BEGIN IMMEDIATE")
            action = 0
            if undoable:
                action = conn.execute("INSERT INTO undo_actions(label) VALUES (?)", (label,)).lastrowid
            conn.execute("UPDATE undo_state SET action=?", (action,))
            yield
            conn.execute("UPDATE undo_state SET action=0")
            if undoable:
                if conn.execute("SELECT 1 FROM undo_log WHERE action=? LIMIT 1", (action,)).fetchone() is None:
                    conn.execute("DELETE FROM undo_actions WHERE id=?", (action,))  # changed nothing
                else:
                    stale = conn.execute("SELECT id FROM undo_actions ORDER BY id DESC LIMIT -1 OFFSET ?",
                                         (UNDO_LIMIT,)).fetchall()
                    for (old,) in stale:
                        self._drop_undo(old)
            if counted:
                conn.execute("INSERT INTO meta(key, value) VALUES ('changes', 1) ON CONFLICT(key) "
                             "DO UPDATE SET value = value + 1")
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            self._in_write = False
        if counted:
            for callback in list(self._listeners):
                try:
                    callback(label)
                except Exception:  # a broken listener must never undo a committed change
                    log.exception("library listener failed")

    @contextmanager
    def bulk(self, label: str) -> Iterator[None]:
        """Many changes as one transaction (rebuild, file by folder…): not undoable, clears undo."""
        with self._transaction(label, undoable=False):
            yield
        self.clear_undo()

    @contextmanager
    def batch(self, label: str, undoable: bool = True) -> Iterator[None]:
        """Several public calls as one transaction: one undo step (``undoable``) and one change
        notice (a multi-row drag in the panel, a background missing check)."""
        with self._transaction(label, undoable=undoable):
            yield

    @property
    def change_count(self) -> int:
        """Grows by one with every committed change; never goes back (undo is a change too)."""
        return int(self._meta("changes", 0))

    def _meta(self, key: str, default: Any = None) -> Any:
        row = self.conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return default if row is None else row[0]

    def get_meta(self, key: str, default: Any = None) -> Any:
        return self._meta(key, default)

    def set_meta(self, key: str, value: Any) -> None:
        """Book-keeping values (e.g. the change count at the last backup): not undoable, not counted."""
        with self._transaction("meta", undoable=False, counted=False):
            self.conn.execute("INSERT INTO meta(key, value) VALUES (?, ?) ON CONFLICT(key) "
                              "DO UPDATE SET value = excluded.value", (key, value))

    # -- helpers --

    def _one(self, sql: str, args: tuple = ()) -> dict[str, Any] | None:
        row = self.conn.execute(sql, args).fetchone()
        return dict(row) if row is not None else None

    def _all(self, sql: str, args: tuple = ()) -> list[dict[str, Any]]:
        return [dict(row) for row in self.conn.execute(sql, args)]

    def _board(self, board: str) -> dict[str, Any]:
        found = self.get_board(board)
        if found is None:
            raise NotFoundError(f"No board '{board}' in the library")
        return found

    def _bin(self, bin_id: str) -> dict[str, Any]:
        found = self.get_bin(bin_id)
        if found is None:
            raise NotFoundError(f"No bin '{bin_id}' in the library")
        return found

    def _subtree(self, bin_id: str) -> list[str]:
        """The bin and all its descendants (parents before children)."""
        return [row[0] for row in self.conn.execute(
            "WITH RECURSIVE sub(id, depth) AS (SELECT ?, 0 UNION ALL "
            "SELECT b.id, sub.depth + 1 FROM bins b JOIN sub ON b.parent = sub.id) "
            "SELECT id FROM sub ORDER BY depth", (bin_id,))]

    def _next_sort(self, sql: str, args: tuple) -> float:
        row = self.conn.execute(sql, args).fetchone()
        return (row[0] or 0) + 1

    def _trash(self, kind: str, item_id: str, name: str, rows: dict[str, list[dict[str, Any]]]) -> int:
        payload = json.dumps({"rows": rows}, sort_keys=True)
        cur = self.conn.execute("INSERT INTO trash(kind, item_id, name, removed, payload) VALUES (?,?,?,?,?)",
                                (kind, item_id, name, time.time(), payload))
        return int(cur.lastrowid)

    def _delete_rows(self, rows: dict[str, list[dict[str, Any]]]) -> None:
        keys = {"boards": ("id",), "bins": ("id",), "placements": ("bin_id", "board_id"),
                "tags": ("owner_id", "tag"), "map_pos": ("node_id",), "map_folded": ("bin_id",)}
        for table in ("placements", "tags", "map_pos", "map_folded", "bins", "boards"):
            cols = keys[table]
            where = " AND ".join(f"{c}=?" for c in cols)
            for row in rows.get(table, []):
                self.conn.execute(f"DELETE FROM {table} WHERE {where}", tuple(row[c] for c in cols))

    def _insert(self, table: str, row: dict[str, Any], or_ignore: bool = False) -> None:
        cols = list(row)
        verb = "INSERT OR IGNORE" if or_ignore else "INSERT"
        self.conn.execute(f"{verb} INTO {table}({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                          tuple(row[c] for c in cols))

    # -- excluded folders --

    def is_excluded(self, path: str | Path) -> bool:
        """True when ``path`` lies in one of ``excluded_folders`` (recovery, temp…): never added."""
        target = _norm_folder(path)
        for folder in self.excluded_folders:
            base = _norm_folder(folder)
            if target == base or target.startswith(base.rstrip(os.sep) + os.sep):
                return True
        return False

    # -- boards --

    def add_board(self, path: str | Path, board_id: str | None = None, name: str | None = None,
                  stamped: bool = False, *, opened: float | None = None, modified: float | None = None,
                  size: int | None = None) -> str:
        """Add a board (to Unsorted); returns its id. ``board_id`` None gives it a new one."""
        path = str(path)
        if self.is_excluded(path):
            raise ExcludedPathError(f"'{path}' is in an excluded folder and can't be added")
        if board_id is None:
            board_id, stamped = new_id(), False
        else:
            checked = canonical_id(board_id)
            if checked is None:
                raise LibraryError(f"'{board_id}' isn't a valid board id")
            board_id = checked
        if self.get_board(board_id) is not None:
            raise LibraryError(f"Board {board_id} is already in the library")
        now = time.time()
        with self._transaction("Add board"):
            self.conn.execute("DELETE FROM ignored WHERE board_id=? OR path=?", (board_id, path))
            self._insert("boards", {
                "id": board_id, "path": path, "name": name if name is not None else Path(path).stem,
                "added": now, "opened": opened if opened is not None else now, "modified": modified,
                "size": size, "missing": 0, "stamped": int(bool(stamped))})
        return board_id

    def get_board(self, board_id: str) -> dict[str, Any] | None:
        return self._one("SELECT * FROM boards WHERE id=?", (str(board_id).strip().lower(),))

    def boards(self) -> list[dict[str, Any]]:
        return self._all("SELECT * FROM boards ORDER BY id")

    def find_board_by_path(self, path: str | Path) -> dict[str, Any] | None:
        """The entry recorded at ``path``; when several are (a file replaced by another board),
        one that isn't missing, the most recently opened first. A caller that knows the file's
        id looks that up first (``get_board``)."""
        return self._one("SELECT * FROM boards WHERE path=? ORDER BY missing, opened DESC, added DESC LIMIT 1",
                         (str(path),))

    def resolve_id(self, text: str, kind: str = "board") -> str:
        """A typed id (any case, hyphens optional) or a unique prefix of at least ``MIN_PREFIX`` digits.

        ``kind`` is ``"board"``, ``"bin"`` or ``"any"``. Raises ``NotFoundError`` or ``AmbiguousIdError``.
        """
        hex_text = str(text).strip().lower().replace("-", "")
        if not hex_text or any(c not in "0123456789abcdef" for c in hex_text) or len(hex_text) > 32:
            raise NotFoundError(f"'{text}' isn't a library id")
        if len(hex_text) < MIN_PREFIX:
            raise LibraryError(f"'{text}' is too short: type at least {MIN_PREFIX} characters of the id")
        prefix = _hyphenate(hex_text)
        tables = {"board": ("boards",), "bin": ("bins",), "any": ("boards", "bins")}.get(kind)
        if tables is None:
            raise ValueError(f"unknown kind {kind!r}")
        matches: list[str] = []
        for table in tables:
            matches += [row[0] for row in self.conn.execute(
                f"SELECT id FROM {table} WHERE id >= ? AND id < ? ORDER BY id LIMIT 11",
                (prefix, prefix + "￿"))]
        if not matches:
            raise NotFoundError(f"No {'item' if kind == 'any' else kind} matches '{text}'")
        if len(matches) > 1:
            raise AmbiguousIdError(text, matches[:10])
        return matches[0]

    def update_board(self, board_id: str, **fields: Any) -> None:
        """Change a board's fields (name, note, color, icon, path, missing, stamped…): one undo step."""
        self._update_board(board_id, fields, "Edit board", undoable=True)

    def touch(self, board_id: str, **fields: Any) -> None:
        """Book-keeping from opening/saving a board (opened, modified, size, missing, stamped, path).

        Not undoable: Ctrl+Z after opening a board must not move it in Unsorted.
        """
        self._update_board(board_id, fields, "Board seen", undoable=False)

    def _update_board(self, board_id: str, fields: dict[str, Any], label: str, undoable: bool) -> None:
        unknown = set(fields) - set(BOARD_FIELDS)
        if unknown:
            raise LibraryError(f"Unknown board fields: {', '.join(sorted(unknown))}")
        board = self._board(board_id)
        if "path" in fields:
            fields["path"] = str(fields["path"])
            if self.is_excluded(fields["path"]):
                raise ExcludedPathError(f"'{fields['path']}' is in an excluded folder")
        for flag in ("missing", "stamped"):
            if flag in fields:
                fields[flag] = int(bool(fields[flag]))
        if not fields:
            return
        with self._transaction(label, undoable=undoable):
            sets = ", ".join(f"{k}=?" for k in fields)
            self.conn.execute(f"UPDATE boards SET {sets} WHERE id=?", (*fields.values(), board["id"]))

    def relink(self, board_id: str, path: str | Path) -> None:
        """Point a board at its new file (Locate…): clears the missing flag."""
        self._update_board(board_id, {"path": str(path), "missing": 0}, "Relink board", undoable=True)

    def rekey_board(self, board_id: str, new_board_id: str, **fields: Any) -> str:
        """Give an entry another id, keeping its placements, tags and map position: an unstamped
        board whose file was saved with an id of its own (somewhere the library didn't see it).
        Book-keeping like ``touch``: not undoable. Returns the new id."""
        board = self._board(board_id)
        new = canonical_id(new_board_id)
        if new is None:
            raise LibraryError(f"'{new_board_id}' isn't a valid board id")
        if new == board["id"]:
            return new
        if self.get_board(new) is not None:
            raise LibraryError(f"Board {new} is already in the library")
        unknown = set(fields) - set(BOARD_FIELDS)
        if unknown:
            raise LibraryError(f"Unknown board fields: {', '.join(sorted(unknown))}")
        old = board["id"]
        with self._transaction("Board seen", undoable=False):
            self.conn.execute("UPDATE boards SET id=? WHERE id=?", (new, old))
            self.conn.execute("UPDATE placements SET board_id=? WHERE board_id=?", (new, old))
            self.conn.execute("UPDATE tags SET owner_id=? WHERE owner_id=?", (new, old))
            self.conn.execute("UPDATE map_pos SET node_id=? WHERE node_id=?", (new, old))
            if fields:
                self._update_board(new, fields, "Board seen", undoable=False)
        self.clear_undo()  # earlier steps name the old id
        return new

    def missing(self) -> list[dict[str, Any]]:
        return self._all("SELECT * FROM boards WHERE missing=1 ORDER BY name COLLATE NOCASE, id")

    def missing_count(self) -> int:
        return int(self.conn.execute("SELECT COUNT(*) FROM boards WHERE missing=1").fetchone()[0])

    def _board_rows(self, board_id: str) -> dict[str, list[dict[str, Any]]]:
        return {
            "boards": self._all("SELECT * FROM boards WHERE id=?", (board_id,)),
            "placements": self._all("SELECT * FROM placements WHERE board_id=?", (board_id,)),
            "tags": self._all("SELECT * FROM tags WHERE owner_id=?", (board_id,)),
            "map_pos": self._all("SELECT * FROM map_pos WHERE node_id=?", (board_id,)),
        }

    def remove_board(self, board_id: str) -> int:
        """Remove a board from the library (never its file) into the trash; returns the trash id."""
        board = self._board(board_id)
        with self._transaction("Remove board"):
            rows = self._board_rows(board["id"])
            trash_id = self._trash("board", board["id"], board["name"], rows)
            self._delete_rows(rows)
        return trash_id

    def dismiss(self, board_id: str) -> int:
        """Remove a board and remember it in ``ignored`` so auto-add never brings it back."""
        board = self._board(board_id)
        with self._transaction("Dismiss board"):
            trash_id = self.remove_board(board["id"])
            self.conn.execute("INSERT OR REPLACE INTO ignored(board_id, path, added) VALUES (?,?,?)",
                              (board["id"], board["path"], time.time()))
        return trash_id

    def is_ignored(self, board_id: str | None = None, path: str | Path | None = None) -> bool:
        """Dismissed before (by id, or by path for boards that don't carry an id yet)."""
        if board_id is not None and self.conn.execute(
                "SELECT 1 FROM ignored WHERE board_id=?", (str(board_id).lower(),)).fetchone():
            return True
        return path is not None and self.conn.execute(
            "SELECT 1 FROM ignored WHERE path=?", (str(path),)).fetchone() is not None

    def unignore(self, board_id: str) -> None:
        with self._transaction("Stop ignoring board"):
            self.conn.execute("DELETE FROM ignored WHERE board_id=?", (str(board_id).lower(),))

    # -- bins --

    def get_bin(self, bin_id: str) -> dict[str, Any] | None:
        return self._one("SELECT * FROM bins WHERE id=?", (str(bin_id).strip().lower(),))

    def bins(self) -> list[dict[str, Any]]:
        return self._all("SELECT * FROM bins ORDER BY sort, name COLLATE NOCASE")

    def new_bin(self, name: str, parent: str | None = None, kind: str = "bin", query: str | None = None,
                **fields: Any) -> str:
        """A new bin (or smart bin, a saved search in ``query``) at the end of its parent's bins."""
        if kind not in BIN_KINDS:
            raise LibraryError(f"A bin's kind is 'bin' or 'smart', not '{kind}'")
        if kind == "smart" and not (query or "").strip():
            raise LibraryError("A smart bin needs a search")
        unknown = set(fields) - {"note", "color", "icon"}
        if unknown:
            raise LibraryError(f"Unknown bin fields: {', '.join(sorted(unknown))}")
        if parent is not None:
            parent = self._parent_bin(parent)
        bin_id = new_id()
        with self._transaction("New bin"):
            sort = self._next_sort("SELECT MAX(sort) FROM bins WHERE parent IS ?", (parent,))
            self._insert("bins", {"id": bin_id, "parent": parent, "name": name, "kind": kind,
                                  "query": query, "sort": sort, **fields})
        return bin_id

    def _parent_bin(self, parent: str) -> str:
        found = self._bin(parent)
        if found["kind"] != "bin":
            raise LibraryError("A smart bin can't hold other bins")
        return found["id"]

    def update_bin(self, bin_id: str, **fields: Any) -> None:
        unknown = set(fields) - {"name", "note", "color", "icon", "query", "sort"}
        if unknown:
            raise LibraryError(f"Unknown bin fields: {', '.join(sorted(unknown))}")
        found = self._bin(bin_id)
        if not fields:
            return
        with self._transaction("Edit bin"):
            sets = ", ".join(f"{k}=?" for k in fields)
            self.conn.execute(f"UPDATE bins SET {sets} WHERE id=?", (*fields.values(), found["id"]))

    def move_bin(self, bin_id: str, new_parent: str | None) -> None:
        """Re-parent a bin (None: to the root). Moving a bin into itself or a sub-bin is refused."""
        found = self._bin(bin_id)
        if new_parent is not None:
            new_parent = self._parent_bin(new_parent)
            if new_parent in self._subtree(found["id"]):
                raise LibraryError(f"Can't move '{found['name']}' into itself or one of its own sub-bins")
        if found["parent"] == new_parent:
            return
        with self._transaction("Move bin"):
            sort = self._next_sort("SELECT MAX(sort) FROM bins WHERE parent IS ?", (new_parent,))
            self.conn.execute("UPDATE bins SET parent=?, sort=? WHERE id=?", (new_parent, sort, found["id"]))

    def delete_bin(self, bin_id: str) -> int:
        """Remove a bin, its sub-bins and their placements into the trash; boards are never removed.

        A board placed elsewhere stays there; one left in no bin shows in Unsorted again.
        """
        found = self._bin(bin_id)
        with self._transaction("Delete bin"):
            ids = self._subtree(found["id"])
            marks = ",".join("?" * len(ids))
            rows = {
                "bins": self._all(f"SELECT * FROM bins WHERE id IN ({marks})", tuple(ids)),
                "placements": self._all(f"SELECT * FROM placements WHERE bin_id IN ({marks})", tuple(ids)),
                "tags": self._all(f"SELECT * FROM tags WHERE owner_id IN ({marks})", tuple(ids)),
                "map_pos": self._all(f"SELECT * FROM map_pos WHERE node_id IN ({marks})", tuple(ids)),
                "map_folded": self._all(f"SELECT * FROM map_folded WHERE bin_id IN ({marks})", tuple(ids)),
            }
            order = {bin_id: i for i, bin_id in enumerate(ids)}
            rows["bins"].sort(key=lambda r: order[r["id"]])
            trash_id = self._trash("bin", found["id"], found["name"], rows)
            self._delete_rows(rows)
        return trash_id

    # -- placements --

    def place(self, board_id: str, bin_id: str) -> bool:
        """Put a board in a bin (a clone if it is already in another); False when it was already there."""
        board, found = self._board(board_id), self._bin(bin_id)
        if found["kind"] != "bin":
            raise LibraryError("Boards can't be placed in a smart bin")
        if self.conn.execute("SELECT 1 FROM placements WHERE bin_id=? AND board_id=?",
                             (found["id"], board["id"])).fetchone():
            return False
        with self._transaction("Place board"):
            sort = self._next_sort("SELECT MAX(sort) FROM placements WHERE bin_id=?", (found["id"],))
            self._insert("placements", {"bin_id": found["id"], "board_id": board["id"], "sort": sort,
                                        "added": time.time()})
        return True

    def unplace(self, board_id: str, bin_id: str) -> int | None:
        """Take a board out of one bin (into the trash); its last placement sends it to Unsorted."""
        board, found = self._board(board_id), self._bin(bin_id)
        rows = {"placements": self._all("SELECT * FROM placements WHERE bin_id=? AND board_id=?",
                                        (found["id"], board["id"]))}
        if not rows["placements"]:
            return None
        with self._transaction("Remove from bin"):
            trash_id = self._trash("placement", board["id"], f"{board['name']} from {found['name']}", rows)
            self._delete_rows(rows)
        return trash_id

    def move(self, board_id: str, from_bin: str | None, to_bin: str) -> None:
        """Move a board from one bin (None: from Unsorted) to another, keeping any other placements."""
        board, target = self._board(board_id), self._bin(to_bin)
        source = self._bin(from_bin)["id"] if from_bin is not None else None
        with self._transaction("Move board"):
            if source is not None and source != target["id"]:
                self.conn.execute("DELETE FROM placements WHERE bin_id=? AND board_id=?", (source, board["id"]))
            self.place(board["id"], target["id"])

    def bins_of(self, board_id: str) -> list[str]:
        """The bins a board is placed in, oldest placement first."""
        return [row[0] for row in self.conn.execute(
            "SELECT bin_id FROM placements WHERE board_id=? ORDER BY added, rowid", (str(board_id).lower(),))]

    def children(self, bin_id: str | None = None) -> dict[str, list[dict[str, Any]]]:
        """A bin's sub-bins and boards for the tree (None: the root's bins; its boards are Unsorted)."""
        parent = self._bin(bin_id)["id"] if bin_id is not None else None
        bins = self._all("SELECT * FROM bins WHERE parent IS ? ORDER BY sort, name COLLATE NOCASE", (parent,))
        boards = [] if parent is None else self._all(
            "SELECT b.*, p.sort AS placement_sort FROM placements p JOIN boards b ON b.id = p.board_id "
            "WHERE p.bin_id=? ORDER BY p.sort, b.name COLLATE NOCASE", (parent,))
        return {"bins": bins, "boards": boards}

    def bin_counts(self) -> dict[str, tuple[int, int]]:
        """``{bin id: (sub-bins, boards)}`` for every bin, in two queries (the tree's badges)."""
        counts = {row[0]: [0, 0] for row in self.conn.execute("SELECT id FROM bins")}
        for parent, n in self.conn.execute("SELECT parent, COUNT(*) FROM bins WHERE parent IS NOT NULL GROUP BY parent"):
            counts.setdefault(parent, [0, 0])[0] = n
        for bin_id, n in self.conn.execute("SELECT bin_id, COUNT(*) FROM placements GROUP BY bin_id"):
            counts.setdefault(bin_id, [0, 0])[1] = n
        return {k: (v[0], v[1]) for k, v in counts.items()}

    # -- Unsorted --

    def _unsorted_where(self, days: float | None, older: bool, now: float | None) -> tuple[str, tuple]:
        where = ("NOT EXISTS (SELECT 1 FROM placements p WHERE p.board_id = b.id) "
                 "AND NOT EXISTS (SELECT 1 FROM ignored i WHERE i.board_id = b.id)")
        if days is None:
            return where, ()
        cutoff = (time.time() if now is None else now) - days * DAY
        return where + (" AND b.opened < ?" if older else " AND b.opened >= ?"), (cutoff,)

    def unsorted(self, limit: int = 200, offset: int = 0, days: float | None = UNSORTED_DAYS,
                 older: bool = False, now: float | None = None) -> list[dict[str, Any]]:
        """One page of Unsorted, last opened first: the last ``days`` (or, ``older``, the rest)."""
        where, args = self._unsorted_where(days, older, now)
        return self._all(f"SELECT b.* FROM boards b WHERE {where} ORDER BY b.opened DESC, b.id "
                         "LIMIT ? OFFSET ?", (*args, limit, offset))

    def unsorted_count(self, days: float | None = UNSORTED_DAYS, older: bool = False,
                       now: float | None = None) -> int:
        where, args = self._unsorted_where(days, older, now)
        return int(self.conn.execute(f"SELECT COUNT(*) FROM boards b WHERE {where}", args).fetchone()[0])

    # -- tags --

    def set_tags(self, owner_id: str, tags: Iterable[str]) -> list[str]:
        """Replace the tags of a board or a bin; returns them normalised."""
        owner = self.get_board(owner_id) or self.get_bin(owner_id)
        if owner is None:
            raise NotFoundError(f"No board or bin '{owner_id}' in the library")
        wanted = normalize_tags(tags)
        with self._transaction("Set tags"):
            self.conn.execute("DELETE FROM tags WHERE owner_id=?", (owner["id"],))
            for tag in wanted:
                self.conn.execute("INSERT INTO tags(owner_id, tag) VALUES (?, ?)", (owner["id"], tag))
        return wanted

    def tags_of(self, owner_id: str) -> list[str]:
        return sorted((row[0] for row in self.conn.execute(
            "SELECT tag FROM tags WHERE owner_id=?", (str(owner_id).lower(),))), key=str.casefold)

    # -- trash --

    def trash_list(self) -> list[dict[str, Any]]:
        out = []
        for row in self._all("SELECT * FROM trash ORDER BY removed DESC, id DESC"):
            rows = json.loads(row.pop("payload"))["rows"]
            row["counts"] = {table: len(items) for table, items in rows.items() if items}
            out.append(row)
        return out

    def untrash(self, trash_id: int) -> str:
        """Put a removed board, bin tree or placement back; returns the restored item's id."""
        entry = self._one("SELECT * FROM trash WHERE id=?", (int(trash_id),))
        if entry is None:
            raise NotFoundError(f"Nothing in Recently Removed with id {trash_id}")
        rows: dict[str, list[dict[str, Any]]] = json.loads(entry["payload"])["rows"]
        with self._transaction(f"Restore {entry['kind']}"):
            for board in rows.get("boards", []):
                self._insert("boards", board, or_ignore=True)
                self.conn.execute("DELETE FROM ignored WHERE board_id=?", (board["id"],))
            restored = {b["id"] for b in rows.get("bins", [])}
            for item in rows.get("bins", []):  # parents first
                if item["parent"] is not None and item["parent"] not in restored and \
                        self.get_bin(item["parent"]) is None:
                    item = {**item, "parent": None}  # its parent has gone since: back at the root
                self._insert("bins", item, or_ignore=True)
            for placement in rows.get("placements", []):
                if self.get_board(placement["board_id"]) and self.get_bin(placement["bin_id"]):
                    self._insert("placements", placement, or_ignore=True)
            for table in ("tags", "map_pos", "map_folded"):
                for item in rows.get(table, []):
                    self._insert(table, item, or_ignore=True)
            self.conn.execute("DELETE FROM trash WHERE id=?", (entry["id"],))
        return entry["item_id"]

    def purge_trash(self, older_than_days: float = TRASH_DAYS, now: float | None = None) -> int:
        """Forget removed items older than ``older_than_days`` (book-keeping: not undoable)."""
        cutoff = (time.time() if now is None else now) - older_than_days * DAY
        with self._transaction("Empty old removed items", undoable=False):
            count = self.conn.execute("DELETE FROM trash WHERE removed < ?", (cutoff,)).rowcount
        return int(count)

    # -- Library Map --

    def set_map_pos(self, node_id: str, x: float, y: float) -> None:
        with self._transaction("Move map node"):
            self.conn.execute("INSERT INTO map_pos(node_id, x, y) VALUES (?,?,?) ON CONFLICT(node_id) "
                              "DO UPDATE SET x=excluded.x, y=excluded.y", (node_id, float(x), float(y)))

    def get_map_pos(self, node_id: str | None = None) -> dict[str, tuple[float, float]]:
        sql, args = ("SELECT * FROM map_pos", ()) if node_id is None else \
            ("SELECT * FROM map_pos WHERE node_id=?", (node_id,))
        return {row["node_id"]: (row["x"], row["y"]) for row in self.conn.execute(sql, args)}

    def clear_map_pos(self, node_ids: Iterable[str] | None = None) -> None:
        with self._transaction("Lay out map again"):
            if node_ids is None:
                self.conn.execute("DELETE FROM map_pos")
            else:
                self.conn.executemany("DELETE FROM map_pos WHERE node_id=?", [(n,) for n in node_ids])

    def set_folded(self, bin_id: str, folded: bool = True) -> None:
        with self._transaction("Fold bin" if folded else "Unfold bin"):
            if folded:
                self.conn.execute("INSERT OR IGNORE INTO map_folded(bin_id) VALUES (?)", (bin_id,))
            else:
                self.conn.execute("DELETE FROM map_folded WHERE bin_id=?", (bin_id,))

    def folded(self) -> set[str]:
        return {row[0] for row in self.conn.execute("SELECT bin_id FROM map_folded")}

    # -- whole-library data (backups, JSON export / import, recovery) --

    def counts(self) -> dict[str, int]:
        return {table: int(self.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
                for table in TABLES}

    def export_data(self) -> dict[str, list[dict[str, Any]]]:
        """Every library table as lists of row dicts, in a stable order (the JSON export's body)."""
        return export_connection(self.conn)

    def import_data(self, tables: dict[str, list[dict[str, Any]]], merge: bool = False) -> None:
        """Replace the library with ``tables`` (or, ``merge``, add what isn't there yet). Clears undo."""
        with self._transaction("Import library", undoable=False):
            if not merge:
                for table in reversed(list(TABLES)):
                    self.conn.execute(f"DELETE FROM {table}")
            for table in TABLES:
                known = {row[1] for row in self.conn.execute(f"PRAGMA main.table_info({table})")}
                for row in tables.get(table, []):
                    item = {k: v for k, v in row.items() if k in known}
                    if merge and table == "trash":
                        item.pop("id", None)
                    self._insert(table, item, or_ignore=merge)
        self.clear_undo()


def export_connection(conn: sqlite3.Connection) -> dict[str, list[dict[str, Any]]]:
    """The library tables of any library database connection (also used on backup copies)."""
    previous = conn.row_factory
    conn.row_factory = sqlite3.Row
    try:
        return {table: [dict(row) for row in conn.execute(f"SELECT * FROM {table} ORDER BY {order}")]
                for table, order in TABLES.items()}
    finally:
        conn.row_factory = previous
