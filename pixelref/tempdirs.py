"""Temporary folders that don't stay behind.

``TempFolder(prefix)`` makes one; ``remove()`` deletes it and says what it could not delete. A process that
is killed can't do that, so ``sweep()``, called at a later start, deletes what such a run left.

While a run uses its folder it holds a lock on the ``.in-use`` file in it. The system lets go of the lock
when the process ends, however it ends, so a sweep can tell a forgotten folder from one in use.

Set ``PIXELREF_KEEP_TEMP=1`` to keep the folders for debugging; sweeps leave those alone too.
"""

from __future__ import annotations

import os
import re
import shutil
import stat
import tempfile
import time
from pathlib import Path
from typing import IO, Iterable

try:
    import msvcrt
except ImportError:
    msvcrt = None  # type: ignore[assignment]
    import fcntl

TESTS = "pixelref_tests_"  # a test run's folder (tests/harness.py, tests/run_tests.py)
UI = "pixelref_ui_"  # the app's icon files for stylesheets (ui/icons.py)
KEEP_VARIABLE = "PIXELREF_KEEP_TEMP"
IN_USE = ".in-use"
KEEP = ".keep"
MAX_AGE_S = 24 * 3600
# Folders without an .in-use file come from a version that made none. No test run takes a day, so an old one
# is forgotten; but a pixelRef of that version may have been open for days, still showing its icons.
_NEEDS_LOCK = (UI,)
_RETRIES = 5  # a virus scanner or a closing program may hold a file for a moment


def keeping() -> bool:
    return os.environ.get(KEEP_VARIABLE, "").strip().lower() not in ("", "0", "false", "no")


class TempFolder:
    """A new folder in the system's temp folder (or in ``root``), marked as in use until ``remove()``."""

    def __init__(self, prefix: str, root: Path | str | None = None) -> None:
        self.path = Path(tempfile.mkdtemp(prefix=prefix, dir=root))
        self.kept = keeping()
        if self.kept:
            (self.path / KEEP).touch()
        self._lock = _take_lock(self.path / IN_USE, create=True)

    def remove(self) -> list[str]:
        """Delete the folder, unless it is to be kept. Returns what went wrong (nothing: it is gone)."""
        lock, self._lock = self._lock, None
        if self.kept:
            if lock is not None:
                lock.close()
            return []
        return _delete(self.path, lock)


def sweep(prefixes: Iterable[str] = (TESTS, UI), root: Path | str | None = None,
          max_age_s: float = MAX_AGE_S) -> tuple[list[Path], list[str]]:
    """Delete the folders directly in ``root`` (default: the system's temp folder) that killed runs left:
    named by ``TempFolder`` with one of ``prefixes``, with nothing in them changed for ``max_age_s``, and not
    in use. Links and junctions are neither deleted nor followed. Returns the deleted folders and what went wrong."""
    root = Path(tempfile.gettempdir() if root is None else root)
    # What tempfile adds to a prefix: a folder somebody named themselves doesn't match.
    ours = re.compile(rf"({'|'.join(map(re.escape, prefixes))})[a-z0-9_]{{8}}")
    before = time.time() - max_age_s
    removed: list[Path] = []
    problems: list[str] = []
    try:
        names = os.listdir(root)
    except OSError as exc:
        return removed, [f"{root}: {exc}"]
    for name in names:
        match = ours.fullmatch(name)
        path = root / name
        if match is None or not _is_own_folder(path) or os.path.lexists(path / KEEP) or _changed_since(path, before):
            continue
        lock = None
        if os.path.lexists(path / IN_USE):
            lock = _take_lock(path / IN_USE)
            if lock is None:
                continue  # in use
        elif match[1] in _NEEDS_LOCK:
            continue
        wrong = _delete(path, lock)
        problems += wrong
        if not wrong:
            removed.append(path)
    return removed, problems


def _take_lock(path: Path, create: bool = False) -> IO[bytes] | None:
    """The locked file, or None when another process has it (or it can't be locked)."""
    file = None
    try:
        file = open(path, "xb" if create else "r+b")  # noqa: SIM115  (open for as long as the lock is held)
        if msvcrt is not None:
            msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return file
    except OSError:
        if file is not None:
            file.close()
        return None


def _is_link(info: os.stat_result) -> bool:
    """A symbolic link or, on Windows, also a junction."""
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _is_own_folder(path: Path) -> bool:
    try:
        info = os.lstat(path)
    except OSError:
        return False
    # On Linux every user's folders are in the same /tmp.
    return stat.S_ISDIR(info.st_mode) and not _is_link(info) and (os.name == "nt" or info.st_uid == os.getuid())


def _changed_since(path: Path, when: float) -> bool:
    """Whether the folder or anything in it changed after ``when`` (or can't be read, so nobody knows)."""
    try:
        info = os.lstat(path)
        if info.st_mtime > when:
            return True
        if not stat.S_ISDIR(info.st_mode) or _is_link(info):
            return False
        return any(_changed_since(path / name, when) for name in os.listdir(path))
    except OSError:
        return True


def _delete(folder: Path, lock: IO[bytes] | None) -> list[str]:
    """Delete ``folder``. Its lock goes last, so that a folder which is only partly deleted stays marked."""
    wrong: list[str] = []
    for attempt in range(_RETRIES):
        if attempt:
            time.sleep(0.1 * attempt)
            _make_writable(folder)
        wrong = _delete_contents(folder)
        if not wrong:
            break
    if lock is not None:
        lock.close()
    if wrong:
        return wrong
    try:
        (folder / IN_USE).unlink(missing_ok=True)
        folder.rmdir()
    except FileNotFoundError:
        pass
    except OSError as exc:
        return [f"{folder}: {exc}"]
    return []


def _delete_contents(folder: Path) -> list[str]:
    try:
        names = os.listdir(folder)
    except FileNotFoundError:
        return []
    except OSError as exc:
        return [f"{folder}: {exc}"]
    wrong = []
    for name in names:
        path = folder / name
        if name == IN_USE:
            continue
        try:
            info = os.lstat(path)
            if stat.S_ISDIR(info.st_mode) and not _is_link(info):
                inner = _delete_contents(path)
                wrong += inner
                if not inner:
                    (path / IN_USE).unlink(missing_ok=True)  # of a folder made inside this one
                    path.rmdir()
            elif stat.S_ISDIR(info.st_mode):
                os.rmdir(path)  # a junction: only the junction goes, not what it points to
            else:
                path.unlink()
        except FileNotFoundError:
            pass
        except OSError as exc:
            wrong.append(f"{path}: {exc}")
    return wrong


def _make_writable(folder: Path) -> None:
    """Windows doesn't delete read-only files, nor other systems anything in a read-only folder."""
    try:
        os.chmod(folder, 0o700)
        for name in os.listdir(folder):
            path = folder / name
            info = os.lstat(path)
            if _is_link(info):
                continue
            if stat.S_ISDIR(info.st_mode):
                _make_writable(path)
            elif os.name == "nt":
                os.chmod(path, stat.S_IWRITE)
    except OSError:
        pass
