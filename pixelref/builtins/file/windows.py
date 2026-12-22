"""The pixelRef windows that are open, and the boards each of them has (no Qt widgets here).

Every window is a process of its own. Each writes one small file, ``<recovery>/windows/<id>.json``,
saying which boards it has open; the others read it to show those boards, and to never open one
board twice. A window's file goes when it closes, except when everything closes together (Quit All,
the computer shutting down) or it crashed: then the next launch brings that window back from it.

Windows talk to each other through a local socket named after the id (see ``ui.single_instance``).
"""

from __future__ import annotations

import json
import os
import secrets
import time
from pathlib import Path
from typing import Any, Callable

from pixelref.ui import single_instance

from .workspace import clean_camera, is_draft, path_key

VERSION = 1
ID_ENV = "PIXELREF_WINDOW_ID"  # set on a window started to show the boards in an existing record
STARTING_S = 60.0              # how long a window may take from being started to showing up
MAX_CLOSED = 12                # closed boards without unsaved changes that are remembered
RETRIES = 5                    # Windows refuses to replace a file another window is just reading


def write_json(path: Path, data: Any) -> bool:
    """Write a small file in one step, so nobody ever reads half of it."""
    temp = path.with_name(f"{path.name}.{os.getpid()}-{secrets.token_hex(3)}.tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp.write_text(json.dumps(data), encoding="utf-8")
        for attempt in range(RETRIES):
            try:
                os.replace(temp, path)
                return True
            except PermissionError:
                time.sleep(0.01 * (attempt + 1))
    except OSError:
        pass
    temp.unlink(missing_ok=True)
    return False


def read_json(path: Path) -> Any:
    for attempt in range(RETRIES):
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except PermissionError:
            time.sleep(0.01 * (attempt + 1))
        except (OSError, ValueError):
            return None
    return None


def parse_board(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict) or not isinstance(value.get("path"), str) or not value["path"]:
        return None
    used = value.get("used")
    return {"path": value["path"], "name": str(value.get("name") or "") or default_name(value["path"]),
            "unsaved": value.get("unsaved") is True, "camera": clean_camera(value.get("camera")),
            "used": used if isinstance(used, int) else 0}


def default_name(ident: str) -> str:
    return "Untitled" if is_draft(ident) else Path(ident).stem


def parse_record(value: Any) -> dict[str, Any] | None:
    """Validate a window's file; None when it isn't one. A bad board is left out, never raised."""
    if not isinstance(value, dict) or value.get("version") != VERSION or not isinstance(value.get("id"), str):
        return None
    raw = value.get("boards")
    boards = [b for b in map(parse_board, raw if isinstance(raw, list) else []) if b is not None]
    geometry = value.get("geometry")
    if not (isinstance(geometry, list) and len(geometry) == 4 and all(isinstance(v, int) for v in geometry)):
        geometry = None
    active = value.get("active")
    numbers = {key: value[key] if isinstance(value.get(key), int) else 0 for key in ("pid", "started", "used")}
    return {"version": VERSION, "id": value["id"], "token": str(value.get("token") or ""), **numbers,
            "main": value.get("main") is True, "quit": value.get("quit") is True,
            "active": active if any(b["path"] == active for b in boards) else None,
            "geometry": geometry, "maximized": value.get("maximized") is True, "boards": boards}


# Windows in *this* process, by id (the tests run several): a socket needs the other side to read, and
# both sides would be this one thread.
_HERE: dict[str, Callable[[dict[str, Any]], Any]] = {}


class WindowRegistry:
    """This window's file, and what the other windows' files say."""

    def __init__(self, folder: Path, token: str, alive: Callable[[int, str], bool]) -> None:
        self.folder = Path(folder)
        self.id = os.environ.pop(ID_ENV, "") or secrets.token_hex(6)
        self.token = token
        self.alive = alive
        self.started = time.time_ns()
        self.written: str | None = None
        self._answered: set[tuple[str, int]] = set()  # (id, pid) of windows known to be listening

    def file(self, window_id: str) -> Path:
        return self.folder / f"{window_id}.json"

    def read(self, window_id: str) -> dict[str, Any] | None:
        return parse_record(read_json(self.file(window_id)))

    def records(self) -> list[dict[str, Any]]:
        """Every window's record but this one's, in the order they were started."""
        try:
            ids = [p.stem for p in self.folder.glob("*.json") if p.stem not in (self.id, "closed")]
        except OSError:
            return []
        return sorted((r for r in map(self.read, ids) if r is not None), key=lambda r: (r["started"], r["id"]))

    def starting(self, record: dict[str, Any]) -> bool:
        """Started a moment ago, and not up yet."""
        return not record["pid"] and time.time_ns() - record["started"] < STARTING_S * 1e9

    def is_live(self, record: dict[str, Any]) -> bool:
        if not record["pid"]:
            return self.starting(record)
        if not self.alive(record["pid"], record["token"]):
            return False
        # The process number may have been given to another program since: a window listens. (Not a
        # message: that window may be asking the same of this one, and both would wait.)
        key = (record["id"], record["pid"])
        if key not in self._answered:
            if record["id"] not in _HERE and not single_instance.is_listening(self.address(record["id"])):
                return False
            self._answered.add(key)
        return True

    def others(self) -> list[dict[str, Any]]:
        """The other windows that are open now (or just starting)."""
        return [r for r in self.records() if not r["quit"] and self.is_live(r)]

    def gone(self) -> list[dict[str, Any]]:
        """Records of windows that no longer run: closed by Quit All, or crashed."""
        return [r for r in self.records() if not self.is_live(r)]

    def holder(self, ident: str) -> dict[str, Any] | None:
        """The other open window that has this board."""
        key = path_key(ident)
        return next((r for r in self.others() if any(path_key(b["path"]) == key for b in r["boards"])), None)

    def publish(self, **state: Any) -> bool:
        """Write this window's record if it says something new."""
        record = {"version": VERSION, "id": self.id, "token": self.token, "pid": os.getpid(),
                  "started": self.started, **state}
        dumped = json.dumps(record, sort_keys=True)
        if dumped == self.written or not write_json(self.file(self.id), record):
            return False
        self.written = dumped
        return True

    def create(self, boards: list[dict[str, Any]], active: str | None, geometry: list[int] | None = None,
               maximized: bool = False) -> str:
        """The record of a window about to be started, which will open these boards. Returns its id."""
        window_id = secrets.token_hex(6)
        self.mark_starting({"id": window_id, "boards": boards, "active": active, "geometry": geometry,
                            "maximized": maximized})
        return window_id

    def mark_starting(self, record: dict[str, Any]) -> bool:
        return write_json(self.file(record["id"]), {**record, "version": VERSION, "pid": 0, "token": "",
                                                    "quit": False, "main": False, "started": time.time_ns()})

    def remove(self, window_id: str | None = None) -> None:
        for attempt in range(RETRIES):
            try:
                self.file(window_id or self.id).unlink(missing_ok=True)
                break
            except PermissionError:
                time.sleep(0.01 * (attempt + 1))
            except OSError:
                break
        if window_id is None:
            self.written = None

    # ---- Messages -----------------------------------------------------------------------------

    @staticmethod
    def address(window_id: str) -> str:
        return f"pixelRef-window-{window_id}"

    def send(self, window_id: str, message: dict[str, Any]) -> bool:
        """Tell another window something. False when it isn't there to hear it."""
        if window_id in _HERE:
            _HERE[window_id](message)
            return True
        payload = (json.dumps(message) + "\n").encode("utf-8")
        return single_instance.send(payload, self.address(window_id))

    def listen(self, on_message: Callable[[dict[str, Any]], Any]) -> Any:
        """Start receiving messages (before the first publish: a published window always answers)."""
        listener = single_instance.Listener(on_message, self.address(self.id), parse=parse_message)
        if not listener.start():
            return None
        _HERE[self.id] = on_message
        return listener

    def stop_listening(self, listener: Any) -> None:
        _HERE.pop(self.id, None)
        listener.close()


def parse_message(data: bytes) -> dict[str, Any] | None:
    try:
        message = json.loads(data.decode("utf-8"))
    except ValueError:
        return None
    return message if isinstance(message, dict) and isinstance(message.get("do"), str) else None


class ClosedList:
    """Boards closed lately that had nothing unsaved (newest first), shared by all windows. The
    ones with unsaved changes are not in here: their snapshot itself says they are closed."""

    def __init__(self, folder: Path) -> None:
        self.file = Path(folder) / "closed.json"

    def items(self) -> list[dict[str, Any]]:
        data = read_json(self.file)
        return [b for b in map(parse_board, data if isinstance(data, list) else [])
                if b is not None and not is_draft(b["path"])]

    def add(self, boards: list[dict[str, Any]]) -> None:
        keys = {path_key(b["path"]) for b in boards}
        write_json(self.file, (boards + [b for b in self.items() if path_key(b["path"]) not in keys])[:MAX_CLOSED])

    def remove(self, idents: list[str]) -> list[dict[str, Any]]:
        """Take boards out of the list; returns what it knew about them."""
        keys = {path_key(i) for i in idents}
        items = self.items()
        taken = [b for b in items if path_key(b["path"]) in keys]
        if taken:
            write_json(self.file, [b for b in items if b not in taken])
        return taken
