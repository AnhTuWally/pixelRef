"""The library's rebuildable cache, ``<library folder>/cache.sqlite``: board thumbnails and the
content index (search inside boards).

Nothing in it is precious. A cache that can't be opened or read is deleted and made again, and
``library.sqlite`` is never touched. Pure Python (no Qt): the panel turns the bytes into pictures.

**Content index.** ``content(board_id UNINDEXED, text)`` is an FTS5 table with the trigram tokenizer,
so ``text LIKE '%dragon%'`` (the search's pre-filter) is answered from the index. Without FTS5 (or
without the trigram tokenizer) it is a plain table and the same ``LIKE`` scans it. ``docs`` keeps
each board's row id and the revision indexed (the file's mtime and size), so an unchanged board is
never indexed twice. Each connection belongs to one thread: a background reindex opens its own
:class:`LibraryCache` on the same file.
"""

from __future__ import annotations

import base64
import logging
import sqlite3
from pathlib import Path
from typing import Any, Callable, Iterable

from pixelref.core.scene_file import read_thumbnail

log = logging.getLogger(__name__)

CACHE_NAME = "cache.sqlite"
SCHEMA = (
    "CREATE TABLE IF NOT EXISTS thumbs(board_id TEXT PRIMARY KEY, mtime REAL, size INTEGER, data BLOB)",
    "CREATE TABLE IF NOT EXISTS docs(board_id TEXT PRIMARY KEY, revision TEXT, indexed REAL)",
)
# The content table, best first: FTS5 with trigrams (LIKE uses the index), FTS5, a plain table.
CONTENT_TABLES = (
    ("trigram", "CREATE VIRTUAL TABLE IF NOT EXISTS content USING fts5(board_id UNINDEXED, text, tokenize='trigram')"),
    ("fts5", "CREATE VIRTUAL TABLE IF NOT EXISTS content USING fts5(board_id UNINDEXED, text)"),
    ("plain", "CREATE TABLE IF NOT EXISTS content(board_id TEXT, text TEXT)"),
)
_CHUNK = 500  # ids per IN (...) list


def thumbnail_bytes(path: Path | str) -> bytes | None:
    """The picture in a board file's thumbnail section (JPEG bytes), or None."""
    section = read_thumbnail(path)
    if not section or section.get("encoding", "base64") != "base64":
        return None
    try:
        return base64.b64decode(section.get("data", ""), validate=True) or None
    except (ValueError, TypeError):
        return None


def revision_of(path: Path | str | None) -> str | None:
    """What says a board file changed: its mtime and size (None when it can't be read)."""
    if path is None:
        return None
    try:
        info = Path(path).stat()
    except OSError:
        return None
    return f"{info.st_mtime_ns}:{info.st_size}"


def _like(needle: str) -> str:
    escaped = needle.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


class LibraryCache:
    """``cache.sqlite`` beside the library. Every failure rebuilds it; reads never raise.

    ``fts`` False keeps the content index in a plain table (as when FTS5 is missing).
    ``generation`` grows whenever the content index changes in this process (searches cache by it).
    """

    use_fts = True  # tests turn it off to try the plain-table fallback

    def __init__(self, folder: Path | str, fts: bool | None = None, timeout: float = 2.0) -> None:
        self.path = Path(folder) / CACHE_NAME
        self.conn: sqlite3.Connection | None = None
        self.rebuilt = 0  # how many times a damaged cache was thrown away (tests, logs)
        self.fts = self.use_fts if fts is None else fts
        self.timeout = timeout
        self.content_kind = ""  # trigram, fts5 or plain (once open)
        self.generation = 0

    def _open(self) -> sqlite3.Connection:
        if self.conn is None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(str(self.path), isolation_level=None, timeout=self.timeout,
                                   check_same_thread=True)
            try:
                conn.execute("PRAGMA journal_mode=WAL")  # a background reindex writes while the UI reads
                for statement in SCHEMA:
                    conn.execute(statement)
                self.content_kind = self._content_table(conn)
                conn.execute("SELECT COUNT(*) FROM thumbs").fetchone()
                conn.execute("SELECT COUNT(*) FROM docs").fetchone()
                conn.execute("SELECT COUNT(*) FROM content").fetchone()
            except sqlite3.DatabaseError:
                conn.close()
                raise
            self.conn = conn
        return self.conn

    def _content_table(self, conn: sqlite3.Connection) -> str:
        row = conn.execute("SELECT sql FROM sqlite_master WHERE name='content'").fetchone()
        if row is not None:
            sql = (row[0] or "").lower()
            return "trigram" if "trigram" in sql else "fts5" if "fts5" in sql else "plain"
        for kind, statement in CONTENT_TABLES:
            if kind != "plain" and not self.fts:
                continue
            try:
                conn.execute(statement)
                return kind
            except sqlite3.OperationalError:  # no FTS5, or no trigram tokenizer: the next one
                continue
        raise sqlite3.DatabaseError("no content table")

    def _rebuild(self) -> None:
        log.warning("The library cache %s is damaged; making a new one", self.path)
        self.close()
        for suffix in ("", "-wal", "-shm", "-journal"):
            try:
                Path(str(self.path) + suffix).unlink()
            except FileNotFoundError:
                pass
            except OSError:
                log.exception("Couldn't delete %s", str(self.path) + suffix)
        self.rebuilt += 1
        self.generation += 1

    def _run(self, work: Callable[[sqlite3.Connection], Any], default: Any = None) -> Any:
        for attempt in range(2):
            try:
                return work(self._open())
            except sqlite3.OperationalError as exc:
                if "locked" in str(exc) or "busy" in str(exc):  # another connection is writing: not damage
                    log.warning("The library cache %s is busy: %s", self.path, exc)
                    return default
                if attempt:
                    log.exception("The library cache %s can't be used", self.path)
                    return default
                self._rebuild()
            except sqlite3.DatabaseError:
                if attempt:
                    log.exception("The library cache %s can't be used", self.path)
                    return default
                self._rebuild()
            except OSError:
                log.exception("The library cache %s can't be used", self.path)
                return default
        return default

    def close(self) -> None:
        if self.conn is not None:
            try:
                self.conn.close()
            except sqlite3.Error:
                pass
            self.conn = None

    # ---- Thumbnails ------------------------------------------------------------------------

    def thumbnail(self, board_id: str, path: Path | str | None) -> bytes | None:
        """The board's thumbnail bytes: from the cache while the file's mtime and size match,
        else read from the file's head and remembered. None when there is no file or picture."""
        if path is None:
            return None
        try:
            info = Path(path).stat()
        except OSError:
            return None
        row = self._run(lambda c: c.execute("SELECT mtime, size, data FROM thumbs WHERE board_id=?",
                                            (board_id,)).fetchone())
        if row is not None and row[0] == info.st_mtime and row[1] == info.st_size:
            return bytes(row[2]) if row[2] is not None else None
        data = thumbnail_bytes(path)
        self._run(lambda c: c.execute("INSERT OR REPLACE INTO thumbs(board_id, mtime, size, data) VALUES (?, ?, ?, ?)",
                                      (board_id, info.st_mtime, info.st_size, data)))
        return data

    def forget(self, board_id: str) -> None:
        self._run(lambda c: c.execute("DELETE FROM thumbs WHERE board_id=?", (board_id,)))

    # ---- Content index ---------------------------------------------------------------------

    def revision(self, board_id: str) -> str | None:
        """The revision a board's contents were indexed at (None: never indexed)."""
        row = self._run(lambda c: c.execute("SELECT revision FROM docs WHERE board_id=?", (board_id,)).fetchone())
        return row[0] if row else None

    def put_content(self, board_id: str, text: str, revision: str | None = None) -> None:
        """Index a board's content document (replacing what was there)."""
        def work(conn: sqlite3.Connection) -> None:
            conn.execute("BEGIN IMMEDIATE")
            try:
                self._put(conn, board_id, text, revision)
                conn.execute("COMMIT")
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
        self._run(work)
        self.generation += 1

    def put_many(self, items: Iterable[tuple[str, str, str | None]]) -> int:
        """Index several boards (``(board id, text, revision)``) in one transaction; returns how many."""
        items = list(items)
        if not items:
            return 0

        def work(conn: sqlite3.Connection) -> int:
            conn.execute("BEGIN IMMEDIATE")
            try:
                for board_id, text, revision in items:
                    self._put(conn, board_id, text, revision)
                conn.execute("COMMIT")
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
            return len(items)
        done = self._run(work, 0)
        self.generation += 1
        return done

    @staticmethod
    def _put(conn: sqlite3.Connection, board_id: str, text: str, revision: str | None) -> None:
        import time

        conn.execute("INSERT INTO docs(board_id, revision, indexed) VALUES (?, ?, ?) ON CONFLICT(board_id) "
                     "DO UPDATE SET revision=excluded.revision, indexed=excluded.indexed",
                     (board_id, revision, time.time()))
        rowid = conn.execute("SELECT rowid FROM docs WHERE board_id=?", (board_id,)).fetchone()[0]
        conn.execute("DELETE FROM content WHERE rowid=?", (rowid,))
        conn.execute("INSERT INTO content(rowid, board_id, text) VALUES (?, ?, ?)", (rowid, board_id, text))

    def forget_content(self, board_id: str) -> None:
        def work(conn: sqlite3.Connection) -> None:
            row = conn.execute("SELECT rowid FROM docs WHERE board_id=?", (board_id,)).fetchone()
            if row is not None:
                conn.execute("DELETE FROM content WHERE rowid=?", (row[0],))
                conn.execute("DELETE FROM docs WHERE board_id=?", (board_id,))
        self._run(work)
        self.generation += 1

    def indexed(self) -> set[str]:
        """Every board with indexed contents."""
        return self._run(lambda c: {row[0] for row in c.execute("SELECT board_id FROM docs")}, set())

    def like(self, needle: str) -> set[str]:
        """Boards whose content document contains ``needle`` (ASCII letters in any case)."""
        return self._run(lambda c: {row[0] for row in c.execute(
            "SELECT board_id FROM content WHERE text LIKE ? ESCAPE '\\'", (_like(needle),))}, set())

    def documents(self, board_ids: Iterable[str] | None = None) -> dict[str, str]:
        """The content documents of these boards (None: all of them)."""
        def work(conn: sqlite3.Connection) -> dict[str, str]:
            sql = "SELECT d.board_id, c.text FROM docs d JOIN content c ON c.rowid = d.rowid"
            if board_ids is None:
                return {row[0]: row[1] or "" for row in conn.execute(sql)}
            ids = list(board_ids)
            out: dict[str, str] = {}
            for start in range(0, len(ids), _CHUNK):
                chunk = ids[start:start + _CHUNK]
                marks = ",".join("?" * len(chunk))
                out.update({row[0]: row[1] or "" for row in conn.execute(f"{sql} WHERE d.board_id IN ({marks})", chunk)})
            return out
        return self._run(work, {})


# ---- Indexing board files that aren't open (Rebuild index) ---------------------------------------------


def document_of_file(path: Path | str, types: Any) -> str:
    """A board file's content document, without decoding its images: the JSON is read, the nodes are
    built into a scratch scene (assets keep only their names) and Find's index describes them."""
    import json

    from pixelref.builtins.find.search import SearchIndex
    from pixelref.core.scene import Asset, SceneGraph
    from pixelref.core.scene_file import SceneParser

    from .query import make_document

    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("not a board file")
    scene = SceneGraph(types=types)
    assets = payload.get("assets")
    for asset_id, entry in (assets.items() if isinstance(assets, dict) else ()):
        if isinstance(entry, dict):
            scene.assets[asset_id] = Asset(data=b"", mime=str(entry.get("mime", "")), name=str(entry.get("name", "")))
    nodes = payload.get("nodes")
    file_types = payload.get("types") if isinstance(payload.get("types"), dict) else {}
    SceneParser()._build(scene, nodes if isinstance(nodes, list) else [], file_types)  # noqa: SLF001
    return make_document(SearchIndex(scene, types).entries())


def reindex_files(folder: Path | str, jobs: list[tuple[str, str]], types: Any, state: dict[str, Any],
                  force: bool = False, fts: bool = True, batch: int = 50) -> dict[str, Any]:
    """Index ``jobs`` (``(board id, file)``) into ``folder``'s cache through a connection of its own, so
    it may run on a worker thread. ``state`` is updated as it goes (``done``, ``indexed``, ``skipped``,
    ``failed``; ``cancel`` True stops it) and returned."""
    cache = LibraryCache(folder, fts=fts, timeout=30)
    pending: list[tuple[str, str, str | None]] = []
    try:
        for board_id, file in jobs:
            if state.get("cancel"):
                break
            revision = revision_of(file)
            if revision is None:
                state["failed"] = state.get("failed", 0) + 1
            elif not force and cache.revision(board_id) == revision:
                state["skipped"] = state.get("skipped", 0) + 1
            else:
                try:
                    pending.append((board_id, document_of_file(file, types), revision))
                except Exception as exc:  # noqa: BLE001 - one unreadable board never stops the rest
                    log.warning("Couldn't index %s: %s", file, exc)
                    state["failed"] = state.get("failed", 0) + 1
            if len(pending) >= batch:
                state["indexed"] = state.get("indexed", 0) + cache.put_many(pending)
                pending = []
            state["done"] = state.get("done", 0) + 1
        if pending:
            state["indexed"] = state.get("indexed", 0) + cache.put_many(pending)
    finally:
        cache.close()
    return state
