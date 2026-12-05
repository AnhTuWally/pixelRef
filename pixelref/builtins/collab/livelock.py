"""The live lock: a small file next to a shared board saying who manages it right now (no Qt).

``~board.pxref.live`` (hidden on Windows) exists while a board is open in a shared session,
like the ``~$doc.docx`` file Office writes. It holds the manager's account and how to reach
their app (addresses, port, certificate fingerprint), the session token that lets people who
can read the folder join, a heartbeat time and ``manager_count``.

``manager_count`` goes up by one at every hand-off. A manager's app re-reads the lock before
every save and on every heartbeat; if the count moved past its own, someone else manages the
board now and it must stop saving. The lock on the shared drive is the one source of truth.
"""

from __future__ import annotations

import json
import os
import secrets
import sys
import time
from pathlib import Path
from typing import Any

STALE_SECONDS = 30.0      # no heartbeat for this long: the manager is gone
HEARTBEAT_SECONDS = 10.0


def lock_path(board: str | Path) -> Path:
    board = Path(board)
    return board.with_name(f"~{board.name}.live")


def read(board: str | Path) -> dict[str, Any] | None:
    try:
        data = json.loads(lock_path(board).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def is_fresh(data: dict[str, Any] | None, now: float | None = None) -> bool:
    if not data:
        return False
    now = time.time() if now is None else now
    try:
        return now - float(data.get("heartbeat", 0)) <= STALE_SECONDS
    except (TypeError, ValueError):
        return False


def _write(path: Path, data: dict[str, Any]) -> None:
    temp = path.with_name(f"{path.name}.{secrets.token_hex(4)}.tmp")
    temp.write_text(json.dumps(data, indent=1), encoding="utf-8")
    if sys.platform == "win32":  # replacing a hidden file needs it visible first
        _set_hidden(path, False)
    os.replace(temp, path)
    _set_hidden(path, True)


def _set_hidden(path: Path, hidden: bool) -> None:
    if sys.platform != "win32" or not path.exists():
        return
    try:  # pragma: no cover - Windows only
        import ctypes

        hidden_flag, normal = 0x2, 0x80
        ctypes.windll.kernel32.SetFileAttributesW(str(path), hidden_flag if hidden else normal)
    except Exception:  # noqa: BLE001
        pass


def claim(board: str | Path, info: dict[str, Any], expected_count: int | None,
          at_least: int = 0) -> dict[str, Any] | None:
    """Become the board's manager. ``expected_count`` is the ``manager_count`` you saw (None:
    there was no fresh lock). Writes ``manager_count + 1`` (counting from at least ``at_least``,
    the highest count you have seen, so a lock removed by a departing manager still moves
    forward) and reads the lock back to confirm nobody else claimed it at the same moment.
    Returns the lock written, or None if lost."""
    path = lock_path(board)
    current = read(board)
    current_count = int(current.get("manager_count", 0)) if current else 0
    if expected_count is not None and is_fresh(current) and current_count != expected_count:
        return None
    if expected_count is None and is_fresh(current):
        return None
    claim_id = secrets.token_hex(8)
    data = dict(info, manager_count=max(current_count, at_least) + 1, claim=claim_id, heartbeat=time.time())
    _write(path, data)
    time.sleep(0.05)  # let a racing claim land, then see whose stuck
    back = read(board)
    if not back or back.get("claim") != claim_id:
        return None
    return back


def heartbeat(board: str | Path, mine: dict[str, Any]) -> bool:
    """Refresh the heartbeat. False when the lock is no longer ours (someone took over)."""
    current = read(board)
    if not current or current.get("claim") != mine.get("claim"):
        return False
    current["heartbeat"] = time.time()
    try:
        _write(lock_path(board), current)
    except OSError:
        return False
    mine["heartbeat"] = current["heartbeat"]
    return True


def still_mine(board: str | Path, mine: dict[str, Any]) -> bool:
    current = read(board)
    return bool(current) and current.get("claim") == mine.get("claim")


def release(board: str | Path, mine: dict[str, Any]) -> None:
    """Remove the lock if it is still ours (closing the board)."""
    if still_mine(board, mine):
        try:
            lock_path(board).unlink()
        except OSError:
            pass


def can_write(folder: str | Path) -> bool:
    """Whether this computer can write in the board's folder (to become its manager)."""
    probe = Path(folder) / f".pixelref-write-check-{secrets.token_hex(4)}"
    try:
        probe.write_bytes(b"")
        probe.unlink()
        return True
    except OSError:
        return False


def update(board: str | Path, mine: dict[str, Any], **fields: Any) -> bool:
    """Change fields of our own lock (who is on the board, for people about to join). False when
    the lock is no longer ours."""
    current = read(board)
    if not current or current.get("claim") != mine.get("claim"):
        return False
    current.update(fields)
    try:
        _write(lock_path(board), current)
    except OSError:
        return False
    mine.update(fields)
    return True


def live_in(folder: str | Path, now: float | None = None) -> list[tuple[Path, dict[str, Any]]]:
    """Boards in a folder someone is working on right now: (board path, lock), freshest first.
    Only boards whose file is still there count."""
    found: list[tuple[Path, dict[str, Any]]] = []
    try:
        locks = list(Path(folder).glob("~*.live"))
    except OSError:
        return found
    for path in locks:
        board = path.with_name(path.name[1:-len(".live")])
        data = read(board)
        if is_fresh(data, now) and board.exists():
            found.append((board, data))
    found.sort(key=lambda entry: -float(entry[1].get("heartbeat", 0)))
    return found
