"""Backups, the JSON export, the startup check with recovery, and rebuilding from board files (no Qt).

**Backups** are consistent copies made with sqlite's online backup API while the library is in use,
named ``library-YYYYMMDD-HHMMSS.sqlite`` with a ``.json`` export beside them. A copy is only kept
(and counted) after it passes ``PRAGMA integrity_check``. ``retention`` keeps the last 10, the newest
of each of the last 7 days and the newest of each of the last 8 weeks; ``prune`` deletes the rest.

**JSON export** is every library table as rows (``store.export_data``), plain and diffable; importing
it into an empty library gives an identical one.

**Startup** (``open_or_recover``): ``PRAGMA quick_check``. A database that fails it, or won't open,
is renamed ``library.damaged-<date>.sqlite`` with its ``-wal``/``-shm`` (never deleted); its
readable rows are rescued per table with ``iterdump`` into a fresh database (failing statements are
skipped), and that copy is compared with the newest backup that passes its integrity check. The one
holding more rows wins (the rescued copy on a tie: it is newer). A database from a newer app is
never treated as damaged: ``SchemaTooNewError`` reaches the caller and the file stays untouched.

**Board copies** (``backup_boards``): the boards the library keeps itself (``<library>/boards``) are copied
to ``<backups>/boards/<board id>/<when it was saved>.pxref.bak``, one copy per saved version, pruned per
board. The extra suffix keeps a folder scan from taking a copy for a board. Plain file work: it runs on a
worker thread.

**Rebuild** (``rebuild_from_folders``) is the last resort: board files carry only their id, so a scan
recreates every board in Unsorted, then a JSON export (if any) puts bins, placements, tags and notes
back by id.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import sqlite3
import tempfile
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from pixelref.builtins.library.store import (
    SCHEMA_VERSION, TABLES, DamagedError, LibraryError, LibraryStore, MigrationError, SchemaTooNewError,
    acquire_writer, canonical_id, export_connection,
)

log = logging.getLogger(__name__)

EXPORT_FORMAT = "pixelref-library"
NAME_RE = re.compile(r"^library-(\d{8}-\d{6})(?:-(\d+))?\.sqlite$")
STAMP = "%Y%m%d-%H%M%S"
KEEP_LAST, KEEP_DAYS, KEEP_WEEKS = 10, 7, 8
BOARD_COPIES = "boards"  # the backups' subfolder for copies of the library's own boards
COPY_SUFFIX = ".pxref.bak"
COPY_LAST, COPY_DAYS, COPY_WEEKS = 3, 7, 4  # boards can be big: fewer copies than of the database
BACKUP_MARK = "backup_changes"  # meta key: the store's change count at its last backup


class BackupError(LibraryError):
    pass


@dataclass
class BackupInfo:
    path: Path
    time: datetime

    @property
    def json_path(self) -> Path:
        return self.path.with_suffix(".json")

    def counts(self) -> dict[str, int] | None:
        return file_counts(self.path)


# ---- Taking backups -----------------------------------------------------------------------------

def _connect_ro(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)


def check_file(path: Path) -> bool:
    """A full ``integrity_check`` of a library file (and a schema this app can read)."""
    try:
        conn = _connect_ro(path)
        try:
            ok = [r[0] for r in conn.execute("PRAGMA integrity_check")] == ["ok"]
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            return ok and 0 < version <= SCHEMA_VERSION
        finally:
            conn.close()
    except sqlite3.Error:
        return False


def file_counts(path: Path) -> dict[str, int] | None:
    """Row counts per library table of a library file, or None when it can't be read."""
    try:
        conn = _connect_ro(path)
        try:
            return {t: int(conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]) for t in TABLES}
        finally:
            conn.close()
    except sqlite3.Error:
        return None


def _write_json(path: Path, tables: dict[str, list[dict[str, Any]]], version: int) -> None:
    data = {"format": EXPORT_FORMAT, "version": version, "exported": datetime.now().isoformat(timespec="seconds"),
            "tables": tables}
    tmp = path.with_name(path.name + ".partial")
    tmp.write_text(json.dumps(data, indent=1, sort_keys=True, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def _free_name(folder: Path, now: datetime) -> Path:
    base = f"library-{now.strftime(STAMP)}"
    path, n = folder / f"{base}.sqlite", 2
    while path.exists():
        path, n = folder / f"{base}-{n}.sqlite", n + 1
    return path


def backup_file(source: Path | str | sqlite3.Connection, folder: Path, now: datetime | None = None) -> BackupInfo:
    """Copy a library (an open connection or a file) into ``folder``; raises ``BackupError`` if the
    copy fails its integrity check (the copy is then deleted, so it never counts)."""
    now = now or datetime.now()
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    final = _free_name(folder, now)
    partial = final.with_name(final.name + ".partial")
    owned = not isinstance(source, sqlite3.Connection)
    src = _connect_ro(Path(source)) if owned else source
    try:
        dst = sqlite3.connect(str(partial))
        try:
            src.backup(dst)
            dst.execute("PRAGMA journal_mode=DELETE")  # a single self-contained file, no -wal beside it
            ok = [r[0] for r in dst.execute("PRAGMA integrity_check")] == ["ok"]
            tables = export_connection(dst) if ok else {}
            version = dst.execute("PRAGMA user_version").fetchone()[0]
        finally:
            dst.close()
    except sqlite3.Error as exc:
        partial.unlink(missing_ok=True)
        raise BackupError(f"The library backup failed: {exc}") from exc
    finally:
        if owned:
            src.close()
    if not ok:
        partial.unlink(missing_ok=True)
        raise BackupError("The library backup failed its integrity check and was not kept")
    os.replace(partial, final)
    _write_json(final.with_suffix(".json"), tables, version)
    return BackupInfo(final, now)


def backup(store: LibraryStore, folder: Path, now: datetime | None = None, prune_old: bool = True) -> BackupInfo:
    """Back up an open library, remember its change count, then drop backups past the retention rule."""
    info = backup_file(store.conn, folder, now)
    if not store.read_only:
        store.set_meta(BACKUP_MARK, store.change_count)
    if prune_old:
        prune(folder, now)
    return info


def changed_since_backup(store: LibraryStore) -> bool:
    return int(store.get_meta(BACKUP_MARK, -1)) != store.change_count


def list_backups(folder: Path) -> list[BackupInfo]:
    """The backups in ``folder``, newest first."""
    out = []
    try:
        entries = list(Path(folder).iterdir())
    except OSError:
        return []
    order: dict[Path, int] = {}
    for path in entries:
        match = NAME_RE.match(path.name)
        if match:
            out.append(BackupInfo(path, datetime.strptime(match.group(1), STAMP)))
            order[path] = int(match.group(2) or 1)  # library-…-2 was taken after library-… (same second)
    return sorted(out, key=lambda b: (b.time, order[b.path]), reverse=True)


def retention(times: Iterable[datetime], now: datetime, keep_last: int = KEEP_LAST, days: int = KEEP_DAYS,
              weeks: int = KEEP_WEEKS) -> set[datetime]:
    """Which backup times to delete: all but the last ``keep_last``, the newest of each of the last
    ``days`` days and the newest of each of the last ``weeks`` 7-day weeks (counted back from today)."""
    ordered = sorted(set(times), reverse=True)
    keep = set(ordered[:keep_last])
    seen_days: set[int] = set()
    seen_weeks: set[int] = set()
    for when in ordered:
        age = (now.date() - when.date()).days
        if age < 0:
            keep.add(when)  # from the future (a clock change): never thrown away
            continue
        if age < days and age not in seen_days:
            seen_days.add(age)
            keep.add(when)
        if age < weeks * 7 and age // 7 not in seen_weeks:
            seen_weeks.add(age // 7)
            keep.add(when)
    return set(ordered) - keep


def prune(folder: Path, now: datetime | None = None) -> list[Path]:
    """Delete the backups (and their JSON) that ``retention`` drops; returns the deleted backups."""
    backups = list_backups(folder)
    doomed = retention([b.time for b in backups], now or datetime.now())
    deleted = []
    for info in backups:
        if info.time in doomed:
            for path in (info.path, info.json_path):
                path.unlink(missing_ok=True)
            deleted.append(info.path)
    return deleted


def newest_good_backup(folder: Path) -> BackupInfo | None:
    return next((b for b in list_backups(folder) if check_file(b.path)), None)


# ---- Copies of the library's own boards -----------------------------------------------------------

def list_board_copies(folder: Path, board_id: str) -> list[BackupInfo]:
    """The copies of a board in the backups ``folder``, newest first (``time``: when it was saved)."""
    out = []
    try:
        entries = list((Path(folder) / BOARD_COPIES / board_id).iterdir())
    except OSError:
        return []
    for path in entries:
        if path.name.endswith(COPY_SUFFIX):
            try:
                out.append(BackupInfo(path, datetime.strptime(path.name[:-len(COPY_SUFFIX)], STAMP)))
            except ValueError:
                continue
    return sorted(out, key=lambda b: b.time, reverse=True)


def copy_board(file: Path, board_id: str, folder: Path, min_age: float = 0.0) -> Path | None:
    """Copy a board's saved version into the backups ``folder``; None when that version is already
    there, or when the newest copy was made less than ``min_age`` seconds ago."""
    info = file.stat()
    target = Path(folder) / BOARD_COPIES / board_id / (
        datetime.fromtimestamp(info.st_mtime).strftime(STAMP) + COPY_SUFFIX)
    if target.is_file() and target.stat().st_size == info.st_size:
        return None
    copies = list_board_copies(folder, board_id)
    if min_age and copies and time.time() - copies[0].path.stat().st_mtime < min_age:
        return None
    target.parent.mkdir(parents=True, exist_ok=True)
    # Read in one go: on Windows a save can't replace the file while a slow copy holds it open.
    data = file.read_bytes()
    partial = target.with_name(target.name + ".partial")
    try:
        partial.write_bytes(data)
        os.replace(partial, target)
    except BaseException:
        partial.unlink(missing_ok=True)
        raise
    return target


def backup_boards(boards: Path, folder: Path, read_board_id: Callable[[Path], str | None],
                  min_age: float = 0.0, now: datetime | None = None) -> dict[str, int]:
    """Copy every changed board of the library's own folder ``boards`` into the backups ``folder`` and
    prune each board's old copies. A board that can't be copied is logged and counted, not fatal."""
    result = {"copied": 0, "unchanged": 0, "failed": 0}
    for file in sorted(Path(boards).glob("*.pxref")):
        try:
            board_id = read_board_id(file)
            if not board_id:  # unreadable, or not a board: its good copies stay as they are
                result["failed"] += 1
                continue
            if copy_board(file, board_id, folder, min_age) is None:
                result["unchanged"] += 1
                continue
            result["copied"] += 1
            copies = list_board_copies(folder, board_id)
            doomed = retention([c.time for c in copies], now or datetime.now(), COPY_LAST, COPY_DAYS, COPY_WEEKS)
            for info in copies:
                if info.time in doomed:
                    info.path.unlink(missing_ok=True)
        except OSError:
            log.exception("The library couldn't back up the board %s", file)
            result["failed"] += 1
    return result


# ---- JSON export / import -----------------------------------------------------------------------

def export_json(store: LibraryStore, path: Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    _write_json(path, store.export_data(), store.schema_version)
    return path


def read_export(path: Path) -> dict[str, list[dict[str, Any]]]:
    """The tables of a JSON export (raises ``LibraryError`` for anything else)."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise LibraryError(f"Can't read the library export {path}: {exc}") from exc
    if not isinstance(data, dict) or data.get("format") != EXPORT_FORMAT or not isinstance(data.get("tables"), dict):
        raise LibraryError(f"{path} isn't a pixelRef library export")
    if int(data.get("version", 0)) > SCHEMA_VERSION:
        raise LibraryError(f"{path} was exported by a newer pixelRef; update pixelRef to import it")
    return data["tables"]


def import_json(store: LibraryStore, path: Path, merge: bool = False) -> None:
    """Replace the library with an export (or, ``merge``, add what isn't there). One transaction; the
    caller takes a backup first so the import can be undone by restoring it."""
    store.import_data(read_export(path), merge=merge)


# ---- Startup check and recovery -----------------------------------------------------------------

@dataclass
class RecoveryReport:
    status: str  # "new", "ok", "recovered" or "read_only"
    source: str = ""  # when recovered: "rescued", "backup" or "empty"
    error: str = ""
    damaged_path: Path | None = None
    backup_path: Path | None = None
    backup_time: datetime | None = None
    rescued_counts: dict[str, int] | None = None
    backup_counts: dict[str, int] | None = None
    skipped: int = 0  # rescue statements that failed
    used_counts: dict[str, int] = field(default_factory=dict)

    def summary(self) -> str:
        if self.status != "recovered":
            return {"new": "A new library was created.", "ok": "The library is healthy.",
                    "read_only": "The library is open read-only: another pixelRef instance writes it."}.get(
                self.status, self.status)
        lines = [f"The library database was damaged ({self.error})."]
        if self.source == "rescued":
            lines.append("It was rebuilt from the rows that could still be read from it.")
        elif self.source == "backup":
            lines.append(f"It was restored from the backup of {self.backup_time:%Y-%m-%d %H:%M}.")
        else:
            lines.append("Nothing could be rescued and there was no good backup: the library starts empty.")
        other = self.backup_counts if self.source == "rescued" else self.rescued_counts
        if other:
            lost = {t: other[t] - self.used_counts.get(t, 0) for t in ("boards", "bins", "placements", "tags")}
            lost = {t: n for t, n in lost.items() if n > 0}
            if lost:
                lines.append("May be missing: " + ", ".join(f"{n} {t}" for t, n in lost.items()) + ".")
        if self.skipped:
            lines.append(f"{self.skipped} unreadable rows were skipped.")
        lines.append(f"The damaged file was kept as {self.damaged_path}.")
        return "\n".join(lines)


def _total(counts: dict[str, int] | None) -> int:
    return -1 if counts is None else sum(counts.values())


def _side_files(path: Path) -> list[Path]:
    return [Path(str(path) + suffix) for suffix in ("", "-wal", "-shm")]


def _set_aside(db_path: Path, stamp: str) -> Path:
    damaged, n = db_path.with_name(f"{db_path.stem}.damaged-{stamp}.sqlite"), 2
    while damaged.exists():
        damaged, n = db_path.with_name(f"{db_path.stem}.damaged-{stamp}-{n}.sqlite"), n + 1
    for src, dst in zip(_side_files(db_path), _side_files(damaged)):
        if src.exists():
            os.replace(src, dst)
    return damaged


def _dump(conn: sqlite3.Connection, table: str) -> Iterable[str]:
    try:
        return conn.iterdump(filter=table)  # Python 3.13+: one table at a time
    except TypeError:  # pragma: no cover  (older Python)
        return conn.iterdump()


def rescue(damaged: Path, target: Path) -> tuple[dict[str, int] | None, int]:
    """Rows still readable in ``damaged`` (a copy is read, never the file itself) put into a new
    library at ``target``; returns its counts (None if nothing could be read) and the skipped count."""
    work = Path(tempfile.mkdtemp(prefix="library-rescue-", dir=target.parent))
    try:
        copy = work / "damaged.sqlite"
        for src, dst in zip(_side_files(damaged), _side_files(copy)):
            if src.exists():
                shutil.copyfile(src, dst)
        LibraryStore(target).close()  # an empty library with the current schema
        skipped, read_any = 0, False
        out = sqlite3.connect(str(target), isolation_level=None)
        try:
            out.execute("PRAGMA foreign_keys=OFF")
            out.execute("BEGIN")
            try:
                src_conn = sqlite3.connect(str(copy))
            except sqlite3.Error:
                src_conn = None
            if src_conn is not None:
                try:
                    for table in ("meta", *TABLES):
                        prefix = f'INSERT INTO "{table}" '
                        try:
                            for statement in _dump(src_conn, table):
                                read_any = True
                                if not statement.startswith(prefix):
                                    continue
                                try:
                                    out.execute("INSERT OR IGNORE INTO" + statement[len("INSERT INTO"):])
                                except sqlite3.Error:
                                    skipped += 1
                        except sqlite3.Error:
                            skipped += 1  # the rest of this table can't be read
                finally:
                    src_conn.close()
            # Rows that point at something that didn't survive.
            out.execute("UPDATE bins SET parent=NULL WHERE parent IS NOT NULL AND parent NOT IN (SELECT id FROM bins)")
            out.execute("DELETE FROM placements WHERE bin_id NOT IN (SELECT id FROM bins) "
                        "OR board_id NOT IN (SELECT id FROM boards)")
            out.execute("COMMIT")
        finally:
            out.close()
        return (file_counts(target) if read_any else None), skipped
    finally:
        shutil.rmtree(work, ignore_errors=True)


def open_or_recover(db_path: Path, backups_folder: Path, now: datetime | None = None) -> tuple[LibraryStore, RecoveryReport]:
    """Open the library for writing, recovering it first when it is damaged (see the module notes).

    A migration is preceded by a backup into ``backups_folder``; ``SchemaTooNewError`` and
    ``MigrationError`` reach the caller with the file unchanged.
    """
    db_path, folder = Path(db_path), Path(backups_folder)
    now = now or datetime.now()

    def before_migrate(path: Path, version: int) -> None:
        backup_file(Path(path), folder, now)

    if not db_path.exists():
        return LibraryStore(db_path, before_migrate=before_migrate), RecoveryReport("new")
    store = None
    try:
        store = LibraryStore(db_path, before_migrate=before_migrate)
        result = store.quick_check()
        if result == ["ok"]:
            return store, RecoveryReport("ok")
        error = "; ".join(result[:3])
    except (SchemaTooNewError, MigrationError):
        raise
    except (DamagedError, sqlite3.DatabaseError) as exc:
        error = str(exc)
    if store is not None:  # closed before _recover sets its files aside (Windows won't move open ones)
        try:
            store.close()
        except sqlite3.Error:
            pass
    return _recover(db_path, folder, error, now, before_migrate)


def _recover(db_path: Path, folder: Path, error: str, now: datetime,
             before_migrate: Callable[[Path, int], None]) -> tuple[LibraryStore, RecoveryReport]:
    stamp = now.strftime(STAMP)
    damaged = _set_aside(db_path, stamp)
    rescued = db_path.with_name(f"{db_path.stem}.rescued-{stamp}.sqlite")
    rescued_counts, skipped = rescue(damaged, rescued)
    good = newest_good_backup(folder)
    backup_counts = file_counts(good.path) if good else None
    report = RecoveryReport("recovered", error=error, damaged_path=damaged, rescued_counts=rescued_counts,
                            backup_counts=backup_counts, skipped=skipped)
    if good is not None and _total(backup_counts) > _total(rescued_counts):
        report.source, report.backup_path, report.backup_time = "backup", good.path, good.time
        shutil.copyfile(good.path, db_path)
    elif rescued_counts is not None and _total(rescued_counts) > 0:
        report.source = "rescued"
        os.replace(rescued, db_path)
    else:
        report.source = "empty"
    for path in _side_files(rescued):
        path.unlink(missing_ok=True)
    store = LibraryStore(db_path, before_migrate=before_migrate)
    report.used_counts = store.counts()
    return store, report


def open_library(db_path: Path, backups_folder: Path) -> tuple[LibraryStore, RecoveryReport, Any]:
    """The app's way in: the single writer gets ``open_or_recover`` and keeps the returned lock
    (release it on close); any other instance gets a read-only store and None."""
    lock = acquire_writer(Path(db_path))
    if lock is None:
        return LibraryStore(db_path, read_only=True), RecoveryReport("read_only"), None
    try:
        store, report = open_or_recover(db_path, backups_folder)
    except BaseException:
        lock.release()
        raise
    return store, report, lock


# ---- Rebuild from board files -------------------------------------------------------------------

def rebuild_from_folders(store: LibraryStore, folders: Iterable[Path | str],
                         read_board_id: Callable[[Path], str | None], json_export: Path | None = None,
                         portable: Callable[[Path], str] = str,
                         resolve: Callable[[str], Path | None] = Path) -> dict[str, Any]:
    """Scan ``folders`` for ``*.pxref`` and recreate their entries (in Unsorted), then restore bins,
    placements, tags and board fields by id from ``json_export``. Never writes a board file.

    ``read_board_id`` reads a file's id from its header (``pixelref.core.scene_file.read_board_id``);
    ``portable`` turns a path into the stored form and ``resolve`` back. Excluded folders are
    skipped, and so are dismissed boards (by id, or by path). A file with the id of an entry whose
    own file is still there and holds it is a copy: listed in the report's ``duplicates``.
    """
    tables = read_export(json_export) if json_export else {}
    exported = {b["id"]: b for b in tables.get("boards", [])}
    by_path = {b["path"]: b for b in exported.values()}
    dismissed = tables.get("ignored", []) + store.export_data()["ignored"]
    ignored = {i["board_id"] for i in dismissed}
    ignored_paths = {i["path"] for i in dismissed if i.get("path")}
    report: dict[str, Any] = dict.fromkeys(("found", "added", "relinked", "bins", "placements", "tags"), 0)
    report["duplicates"] = []

    def holds(stored: str, board_id: str) -> bool:
        try:
            file = resolve(stored)
            return file is not None and file.is_file() and canonical_id(read_board_id(file) or "") == board_id
        except Exception:  # noqa: BLE001 - an unreadable file doesn't hold it
            return False

    with store.bulk("Rebuild library"):
        for folder in folders:
            for file in sorted(Path(folder).rglob("*.pxref")):
                if store.is_excluded(file) or not file.is_file():
                    continue
                report["found"] += 1
                stored = portable(file)
                try:
                    board_id = canonical_id(read_board_id(file) or "")
                except Exception:
                    board_id = None
                if stored in ignored_paths:
                    continue
                if board_id is not None:
                    if board_id in ignored:
                        continue
                    existing = store.get_board(board_id)
                    if existing is not None:
                        if existing["path"] != stored:
                            if holds(existing["path"], board_id):  # its own file is there: this is a copy
                                report["duplicates"].append({"board_id": board_id, "path": existing["path"],
                                                             "other": stored})
                            else:
                                store.touch(board_id, path=stored, missing=0)
                                report["relinked"] += 1
                        continue
                    store.add_board(stored, board_id, stamped=True)
                else:
                    if store.find_board_by_path(stored) or store.is_ignored(path=stored):
                        continue
                    old = by_path.get(stored)  # an unstamped board: its id lives only in the export
                    if old is not None and store.get_board(old["id"]) is None and old["id"] not in ignored:
                        store.add_board(stored, old["id"], stamped=False)
                    else:
                        store.add_board(stored)
                report["added"] += 1
        if tables:
            report.update(_restore_organisation(store, tables))
    return report


def _restore_organisation(store: LibraryStore, tables: dict[str, list[dict[str, Any]]]) -> dict[str, int]:
    conn, counts = store.conn, {"bins": 0, "placements": 0, "tags": 0}
    for board in tables.get("boards", []):
        if store.get_board(board["id"]) is not None:
            conn.execute("UPDATE boards SET name=?, note=?, color=?, icon=?, added=?, opened=? WHERE id=?",
                         (board["name"], board["note"], board["color"], board["icon"], board["added"],
                          board["opened"], board["id"]))
    bin_ids = {b["id"] for b in tables.get("bins", [])}
    for item in tables.get("bins", []):
        row = dict(item)
        if row.get("parent") not in bin_ids:
            row["parent"] = None
        cur = conn.execute(f"INSERT OR IGNORE INTO bins({','.join(row)}) VALUES ({','.join('?' * len(row))})",
                           tuple(row.values()))
        counts["bins"] += cur.rowcount
    for item in tables.get("placements", []):
        if store.get_board(item["board_id"]) and store.get_bin(item["bin_id"]):
            cur = conn.execute(f"INSERT OR IGNORE INTO placements({','.join(item)}) "
                               f"VALUES ({','.join('?' * len(item))})", tuple(item.values()))
            counts["placements"] += cur.rowcount
    for item in tables.get("tags", []):
        if store.get_board(item["owner_id"]) or store.get_bin(item["owner_id"]):
            counts["tags"] += conn.execute("INSERT OR IGNORE INTO tags(owner_id, tag) VALUES (?, ?)",
                                           (item["owner_id"], item["tag"])).rowcount
    for item in tables.get("ignored", []):
        conn.execute("INSERT OR IGNORE INTO ignored(board_id, path, added) VALUES (?, ?, ?)",
                     (item["board_id"], item["path"], item["added"]))
    for item in tables.get("map_pos", []):
        if store.get_board(item["node_id"]) or store.get_bin(item["node_id"]) or item["node_id"] == "root":
            conn.execute("INSERT OR IGNORE INTO map_pos(node_id, x, y) VALUES (?, ?, ?)",
                         (item["node_id"], item["x"], item["y"]))
    for item in tables.get("map_folded", []):
        if store.get_bin(item["bin_id"]):
            conn.execute("INSERT OR IGNORE INTO map_folded(bin_id) VALUES (?)", (item["bin_id"],))
    return counts
