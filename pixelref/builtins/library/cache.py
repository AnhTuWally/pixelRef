"""The library's rebuildable cache, ``<library folder>/cache.sqlite``: decoded board thumbnails.

Nothing in it is precious. A cache that can't be opened or read is deleted and made again, and
``library.sqlite`` is never touched. Pure Python (no Qt): the panel turns the bytes into pictures.
"""

from __future__ import annotations

import base64
import logging
import sqlite3
from pathlib import Path
from typing import Any, Callable

from pixelref.core.scene_file import read_thumbnail

log = logging.getLogger(__name__)

CACHE_NAME = "cache.sqlite"
SCHEMA = (
    "CREATE TABLE IF NOT EXISTS thumbs(board_id TEXT PRIMARY KEY, mtime REAL, size INTEGER, data BLOB)",
)


def thumbnail_bytes(path: Path | str) -> bytes | None:
    """The picture in a board file's thumbnail section (JPEG bytes), or None."""
    section = read_thumbnail(path)
    if not section or section.get("encoding", "base64") != "base64":
        return None
    try:
        return base64.b64decode(section.get("data", ""), validate=True) or None
    except (ValueError, TypeError):
        return None


class LibraryCache:
    """``cache.sqlite`` beside the library. Every failure rebuilds it; reads never raise."""

    def __init__(self, folder: Path | str) -> None:
        self.path = Path(folder) / CACHE_NAME
        self.conn: sqlite3.Connection | None = None
        self.rebuilt = 0  # how many times a damaged cache was thrown away (tests, logs)

    def _open(self) -> sqlite3.Connection:
        if self.conn is None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(str(self.path), isolation_level=None, timeout=2)
            try:
                for statement in SCHEMA:
                    conn.execute(statement)
                conn.execute("SELECT COUNT(*) FROM thumbs").fetchone()
            except sqlite3.DatabaseError:
                conn.close()
                raise
            self.conn = conn
        return self.conn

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

    def _run(self, work: Callable[[sqlite3.Connection], Any], default: Any = None) -> Any:
        for attempt in range(2):
            try:
                return work(self._open())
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
