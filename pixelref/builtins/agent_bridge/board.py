"""The session board and what the agent puts on it.

The *agent board*, one per session and made when first needed: stored privately outside the
project repo in pixelRef's app data
(``<data dir>/agent-sessions/<project-slug>-<hash>/<session-id>.pxref``), excluded from the Board
Library so ephemeral chats never clutter git or the library. When a board is worth keeping or
sharing, the user can promote it to a project file (``save_to_project``) or into the Board Library
(``add_to_library``); the session then remembers its promoted location.

Each session board holds a **section**: a backdrop marked ``agent_section`` and ``agent_session``,
with a Context row of zones at its top (see :mod:`.context`). What the agent adds flows left to
right below them, wrapping to a new row past :data:`ROW_WIDTH`, and the backdrop grows to fit.

The board tools work on whatever board is open. On the user's own board there is no section: new
items go on the board itself, and the agent may change anything that isn't locked (:meth:`BoardOps.free`).

Everything here runs headless (through a :class:`~pixelref.core.session.Session`), so it can be
tested without the app; :class:`~.bridge.Bridge` wraps each change in one undo step.
"""

from __future__ import annotations

import errno
import hashlib
import json
import os
import re
import tempfile
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pixelref.core import paths
from pixelref.core.scene_file import board_id_of
from pixelref.plugin_api import CommandError

if TYPE_CHECKING:
    from .bridge import Bridge

ENV_BOARDS_DIR = "PIXELREF_AGENT_BOARDS_DIR"
SESSION_BOARDS_DIR = "agent-sessions"
PLUGIN_DATA_KEY = "agent_bridge"
_BAD_PATH_CHARS = re.compile(r"[^A-Za-z0-9._-]+")
SECTION_TYPE = "backdrop"
GAP = 40.0          # between items, and between a section's edge and its items
ROW_WIDTH = 2400.0  # an item that would end further right than this starts a new row
SECTION_SIZE = (1000.0, 600.0)  # a new, empty section
SECTION_SPACING = 160.0  # between a new section and what's above it
MAX_FILE_LINES = 400
MAX_FILE_CHARS = 60_000
EXCERPT_LINES = 5
BRIEF_LIMIT = 1500  # characters of a brief selection summary
DIFF_LINES = 16     # lines of an "Agent changed" card's latest hunk in a brief selection
MAX_ITEMS = 50      # per board.add
ACTIVE_MARK = "● "  # before the title of the section whose conversation is running
MAX_RETIRED = 500   # deleted names a section remembers (never handed out again)
SIDES = ("right", "below", "left", "above")
ITEM_STYLE_KEYS = ("accent_color", "width", "max_height", "theme", "collapsed", "font_size", "wrap")
STYLE_UPDATE_KEYS = ("accent_color", "color", "width", "max_height", "theme", "collapsed", "font_size", "wrap",
                     "line_numbers", "fill_opacity", "title_size", "label", "routing", "stroke_style", "thickness")
SIZE_CHANGES = ("width", "max_height", "collapsed", "font_size", "wrap", "theme")

LANGUAGE_BY_SUFFIX = {
    ".py": "python", ".pyw": "python", ".js": "javascript", ".mjs": "javascript", ".cjs": "javascript",
    ".jsx": "javascript", ".ts": "typescript", ".tsx": "typescript", ".json": "json", ".html": "html",
    ".htm": "html", ".css": "css", ".c": "c", ".h": "c", ".cpp": "cpp", ".cc": "cpp", ".hpp": "cpp",
    ".cs": "csharp", ".java": "java", ".go": "go", ".rs": "rust", ".rb": "ruby", ".php": "php",
    ".sh": "bash", ".bash": "bash", ".zsh": "bash", ".ps1": "powershell", ".sql": "sql", ".yaml": "yaml",
    ".yml": "yaml", ".toml": "toml", ".xml": "xml", ".lua": "lua", ".kt": "kotlin", ".swift": "swift",
    ".glsl": "glsl", ".vex": "vex", ".md": "markdown", ".ini": "ini",
}


class BoardError(CommandError):
    """An op the bridge refuses: the message goes back to the agent."""

    expected = True


def board_name(project_dir: str, name: str = "") -> str:
    base = f"Agent – {Path(project_dir).name or project_dir}"
    label = str(name or "").strip()
    return f"{base} – {label}" if label else base


def session_boards_root() -> Path:
    """Where pixelRef keeps private per-session boards (outside git repos and the Board Library)."""
    override = os.environ.get(ENV_BOARDS_DIR, "").strip()
    if override:
        return Path(override).expanduser()
    if (portable := paths.portable()) is not None:
        return portable.local_data / SESSION_BOARDS_DIR
    try:
        from PySide6.QtCore import QStandardPaths
        base = QStandardPaths.writableLocation(QStandardPaths.AppLocalDataLocation)
        if base:
            return Path(base) / SESSION_BOARDS_DIR
    except Exception:  # noqa: BLE001
        pass
    return Path(tempfile.gettempdir()) / f"pixelref-{SESSION_BOARDS_DIR}"


def project_slug(project_dir: str) -> str:
    project = normalize_project(project_dir)
    stem = _BAD_PATH_CHARS.sub("-", Path(project).name or "project").strip(" .-")[:48] or "project"
    digest = hashlib.sha1(project.encode("utf-8")).hexdigest()[:8]
    return f"{stem}-{digest}"


def safe_session_stem(session_id: str) -> str:
    return _BAD_PATH_CHARS.sub("-", str(session_id or "").strip()).strip(" .-")[:96] or "session"


def session_board_path(project_dir: str, session_id: str) -> Path:
    return session_boards_root() / project_slug(project_dir) / f"{safe_session_stem(session_id)}.pxref"


def is_session_board_path(path: str | Path | None) -> bool:
    if not path:
        return False
    try:
        target = Path(path).resolve()
        root = session_boards_root().resolve()
        return target == root or root in target.parents
    except OSError:
        return False


def save_failure(path: str, exc: BaseException) -> str:
    """Why a board couldn't be saved, in words the user and the agent can act on."""
    if isinstance(exc, OSError) and exc.errno == errno.ENOSPC:
        return (f"The session board couldn't be saved to {path}: the disk is full. "
                "Free some space on that drive and try again.")
    if isinstance(exc, PermissionError):
        return f"The session board couldn't be saved to {path}: pixelRef isn't allowed to write there ({exc})"
    return f"The session board couldn't be saved to {path}: {exc or type(exc).__name__}"


def _free_board_file(folder: Path, title: str) -> Path:
    stem = _BAD_PATH_CHARS.sub("-", str(title or "").strip()).strip(" .-")[:80] or "Agent Board"
    candidate, n = folder / f"{stem}.pxref", 2
    while candidate.exists():
        candidate, n = folder / f"{stem}-{n}.pxref", n + 1
    return candidate


class BoardOps:
    def __init__(self, bridge: "Bridge") -> None:
        self.bridge = bridge
        self.session = bridge.session

    @property
    def scene(self) -> Any:
        return self.session.scene

    def run(self, command: str, *args: Any, **kwargs: Any) -> Any:
        return self.session.commands.execute(command, *args, **kwargs)

    def sync(self) -> None:
        """Let the canvas build the items it hasn't yet, so sizes are exact (no-op headless)."""
        sync = getattr(self.bridge, "sync_geometry", None)
        if sync is not None:
            sync()

    def has_command(self, command: str) -> bool:
        return self.session.commands.exists(command)

    # ---- The session board ---------------------------------------------------------------------

    def projects(self) -> dict[str, str]:
        """Legacy project -> board id map (kept read-only for older project boards)."""
        raw = self.bridge.settings.value("projects", "")
        try:
            data = json.loads(raw) if isinstance(raw, str) and raw else (raw if isinstance(raw, dict) else {})
        except json.JSONDecodeError:
            data = {}
        return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}

    def session_boards(self) -> dict[str, dict[str, Any]]:
        """Explicit session_id -> board location overrides (e.g. promoted to project or library)."""
        raw = self.bridge.settings.value("session_boards", "")
        try:
            data = json.loads(raw) if isinstance(raw, str) and raw else (raw if isinstance(raw, dict) else {})
        except json.JSONDecodeError:
            data = {}
        if not isinstance(data, dict):
            return {}
        return {str(k): dict(v) for k, v in data.items() if isinstance(v, dict) and v.get("kind")}

    def remember_session_board(self, session_id: str, board: dict[str, Any]) -> None:
        if not session_id:
            return
        data = self.session_boards()
        stored: dict[str, Any] = {"kind": board["kind"]}
        if board["kind"] == "library":
            stored["id"] = str(board["id"])
        else:
            stored["path"] = str(board["path"])
        data[session_id] = stored
        self.bridge.settings.setValue("session_boards", json.dumps(data))

    def library(self) -> Any:
        library = self.session.services.get("library")
        if library is None or not self.has_command("library.add"):
            return None
        try:
            return None if library.read_only else library
        except Exception:  # noqa: BLE001  (a library that failed to open)
            return None

    def board_of(self, project: str, session_id: str = "") -> dict[str, Any] | None:
        """Where this session's board is: ``{"kind": "library", "id"}`` or ``{"kind": "file", "path"}``,
        without opening anything; None when it doesn't exist yet."""
        project = normalize_project(project)
        sid = str(session_id or "").strip()
        if sid:
            mapped = self.session_boards().get(sid)
            if mapped:
                if mapped["kind"] == "library" and self.library() is not None:
                    try:
                        info = self.run("library.info", mapped["id"])
                    except Exception:  # noqa: BLE001
                        info = None
                    if info and info.get("exists"):
                        return {"kind": "library", "id": mapped["id"], "file": info.get("file"), "promoted": True}
                elif mapped["kind"] == "file" and mapped.get("path"):
                    mapped_path = Path(str(mapped["path"]))
                    if mapped_path.is_file():
                        return {"kind": "file", "path": mapped_path.as_posix(),
                                "promoted": not is_session_board_path(mapped_path)}
            path = session_board_path(project, sid)
            if path.is_file():
                return {"kind": "file", "path": path.as_posix(), "promoted": False}
        return None

    def is_open(self, board: dict[str, Any] | None) -> bool:
        if not board:
            return False
        if board["kind"] == "library":
            return board_id_of(self.scene) == board["id"]
        current = self.session.scene_path
        return current is not None and Path(current).resolve() == Path(board["path"]).resolve()

    def save_board(self, path: str | Path) -> None:
        """Save the open board to ``path`` without a modal box. A failure raises a BoardError naming
        the real cause (a full disk, no permission…) and is shown on the board (Bridge.report_error)."""
        target = Path(path).as_posix()
        in_app = self.has_command("file.save_to")
        try:
            saved = self.run("file.save_to", target, interactive=False) if in_app else self.run("save_scene", target)
        except Exception as exc:  # noqa: BLE001
            message = save_failure(target, exc)
            self.bridge.report(message)
            raise BoardError(message) from exc
        if not saved:  # the user chose not to overwrite a file changed on disk
            raise BoardError(f"The session board wasn't saved to {target} (the user cancelled)")

    def auto_save_if_session_board(self) -> None:
        """Silently save the currently open board if it is a private session board with unsaved edits,
        so switching sessions doesn't nag the user with a Save dialog. A failure is shown on the board,
        not raised: the edit it follows was made."""
        current = self.session.scene_path
        if not (current and self.session.unsaved and is_session_board_path(current)):
            return
        try:
            self.save_board(current)
        except BoardError:
            pass

    def _stamp_board_meta(self, project: str, session_id: str) -> None:
        if not session_id:
            return
        meta = self.meta()
        wanted = {**meta, "session_id": session_id, "project_dir": project}
        if wanted != meta:
            self.scene.set_plugin_data(PLUGIN_DATA_KEY, wanted)

    def meta(self) -> dict[str, Any]:
        return dict(self.scene.get_plugin_data(PLUGIN_DATA_KEY, {}) or {})

    def viewing_agent_board(self) -> bool:
        """Is a conversation's private board (any conversation's) the open one?"""
        return is_session_board_path(self.session.scene_path)

    def open_board(self, project_dir: str, session_id: str = "", name: str = "") -> dict[str, Any]:
        """Show this session's agent board, made first when it has none. The user's board is parked in
        the Files list, unsaved changes and view included."""
        project = normalize_project(project_dir)
        sid = str(session_id or "").strip() or "default"
        board = self.board_of(project, sid)
        if board is None:
            self.bridge.background.create(project, sid)
            board = self.board_of(project, sid)
        assert board is not None
        if not self.is_open(board):
            self.auto_save_if_session_board()
            if board["kind"] == "library":
                self.run("library.open", board["id"])
            else:
                self.open_file(board["path"])
            if not self.is_open(board):
                raise BoardError("The agent board wasn't opened (the user kept the current board open)")
        self._stamp_board_meta(project, sid)
        return {"name": board_name(project, name), "project_dir": project, "board": board, "note": ""}

    def leave_board(self) -> bool:
        """From an agent board back to the user's own board that was open before it."""
        if not self.viewing_agent_board():
            return False
        files = self.session.services.get("files")
        last = files.last_listed() if files is not None else None
        if last:
            return bool(self.run("file.switch_to", last))
        self.auto_save_if_session_board()
        self.run("file.new" if self.has_command("file.new") else "new_scene")
        return not self.viewing_agent_board()

    def save_to_project(self, session_id: str, project_dir: str, dest: str | Path) -> dict[str, Any]:
        """Promote the currently open session board to a file (typically inside the project repo)."""
        project = normalize_project(project_dir)
        sid = str(session_id or "").strip()
        target = Path(dest).expanduser()
        if target.suffix.lower() != ".pxref":
            target = target.with_suffix(".pxref")
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise BoardError(f"Can't create folder {target.parent.as_posix()}: {exc}") from exc
        if sid:
            self._stamp_board_meta(project, sid)
        self.save_board(target)
        board = {"kind": "file", "path": target.resolve().as_posix(), "promoted": not is_session_board_path(target)}
        if sid:
            self.remember_session_board(sid, board)
            record = self.bridge.sessions.get(sid)
            if record is not None:
                record["board"] = board
        return board

    def add_to_library(self, session_id: str, project_dir: str, title: str = "") -> dict[str, Any]:
        """Promote the currently open session board into the user's Board Library."""
        library = self.library()
        if library is None:
            raise BoardError("The Board Library isn't available (switched off or read-only)")
        folder = library.boards_folder()
        if folder is None:
            raise BoardError("The Board Library has no boards folder")
        project = normalize_project(project_dir)
        sid = str(session_id or "").strip()
        label = str(title or "").strip() or board_name(project)
        folder.mkdir(parents=True, exist_ok=True)
        dest = _free_board_file(folder, label)
        if sid:
            self._stamp_board_meta(project, sid)
        self.save_board(dest)
        entry = self.run("library.add", dest.as_posix())
        if not entry or not entry.get("id"):
            raise BoardError("The session board couldn't be added to the Board Library")
        board = {"kind": "library", "id": entry["id"], "file": dest.as_posix(), "promoted": True}
        if sid:
            self.remember_session_board(sid, board)
            record = self.bridge.sessions.get(sid)
            if record is not None:
                record["board"] = board
        return board

    def open_file(self, path: str) -> None:
        if self.has_command("file.switch_to"):  # keeps the user's board, unsaved changes included
            self.run("file.switch_to", path)
        else:
            self.run("open_scene", path)

    # ---- Sections ------------------------------------------------------------------------------

    def find_section(self, session_id: str) -> str | None:
        for node in self.scene.iter_nodes():
            if node.attrs.get("agent_section") and node.attrs.get("agent_session") == session_id:
                return node.name
        return None

    def make_section(self, session_id: str, title: str) -> str:
        """A new backdrop for a conversation, below everything on the board."""
        rects = [r for r in (self.session.world_bounds(n) for n in self.scene.children_of(None)) if r]
        if rects:
            x = min(r[0] for r in rects)
            y = max(r[1] + r[3] for r in rects) + SECTION_SPACING
        else:
            x, y = 0.0, 0.0
        name = self.scene.unique_name("Agent session")
        self.scene.create_node(SECTION_TYPE, name, attrs={
            "translate": [round(x, 3), round(y, 3)], "size": list(SECTION_SIZE), "title": title,
            "agent_section": True, "agent_session": session_id})
        self.bridge.context.ensure_zones(name)
        return name

    def sections(self) -> list[str]:
        return [n.name for n in self.scene.iter_nodes() if n.attrs.get("agent_section")]

    def active_changes(self, active: str | None, only: str | None = None) -> dict[str, str]:
        """section -> new title, so that only ``active`` carries :data:`ACTIVE_MARK` (``only``:
        look at that section alone)."""
        changes = {}
        for name in ([only] if only else self.sections()):
            if not name or not self.scene.has(name):
                continue
            title = str(self.scene.get_node(name).attrs.get("title") or "")
            plain = plain_title(title)
            wanted = ACTIVE_MARK + plain if name == active else plain
            if wanted != title:
                changes[name] = wanted
        return changes

    def section_rect(self, section: str) -> list[float]:
        return self.session.world_bounds(section) or [0.0, 0.0, *SECTION_SIZE]

    def header(self, section: str) -> float:
        return float(self.scene.get_node(section).attrs.get("title_size", 18.0)) * 1.8

    # ---- Adding items --------------------------------------------------------------------------

    def add(self, record: dict[str, Any], items: list[Any], near: str | None = None, section: str | None = None,
            side: str | None = None) -> list[dict[str, Any]]:
        if not isinstance(items, list) or not items:
            raise BoardError("Give items: a list of {kind: file|code|markdown|note|image|url, ...}")
        if len(items) > MAX_ITEMS:
            raise BoardError(f"At most {MAX_ITEMS} items at a time")
        host = self.resolve(section) if section else record.get("section")
        if host and not self.scene.has(host):
            host = None  # (None: the user's own board, no section)
        anchor = self.resolve(near) if near else None
        side = str(side or "right")
        if side not in SIDES:
            raise BoardError(f"side is one of {', '.join(SIDES)}, got {side!r}")
        layout = self.bridge.layout
        project = record.get("project_dir") or ""
        created: list[dict[str, Any]] = []
        cursor: list[float] | None = None
        for item in items:
            if not isinstance(item, dict):
                raise BoardError(f"Each item is an object with a kind, got {item!r}")
            name, source = self.create_item(item, project, record)
            style = {k: item[k] for k in ITEM_STYLE_KEYS if item.get(k) is not None}
            if style:
                layout.style(name, style)
            self.sync()
            self.scene.set_attrs(name, {k: v for k, v in {
                "agent_item": True, "agent_session": record.get("session_id", ""), "agent_source": source,
                "agent_summary": str(item.get("summary") or ""),
            }.items() if v not in ("", None)})
            if anchor is not None:
                cursor = self.place_near(name, anchor, cursor, side)
                anchor_host = self.scene.get_node(anchor).parent
                if anchor_host and (anchor_host == host or (
                        host is None and self.scene.get_node(anchor_host).node_type == SECTION_TYPE)):
                    self.run("backdrops.adopt", anchor_host, [name])
            elif host is None:
                self.place_on_board(name, record.get("session_id", ""))
            else:
                self.place_in_section(name, host, record.get("session_id", ""))
                self.run("backdrops.adopt", host, [name])
            node = self.scene.get_node(name)
            created.append({"id": node.id, "name": name, "type": node.node_type})
        layout.after_change([c["name"] for c in created] + ([host] if host else []))
        for entry in created:
            entry["bounds"] = layout.short(entry["name"])["bounds"]
        return created

    def resolve(self, ref: Any) -> str:
        try:
            return self.scene.resolve(str(ref))
        except Exception as exc:  # noqa: BLE001
            raise BoardError(f"No node '{ref}' on the board") from exc

    def create_item(self, item: dict[str, Any], project: str, record: dict[str, Any] | None = None
                    ) -> tuple[str, str]:
        """Create one item at the origin, named after its title; returns (node name, agent_source)."""
        name, source = self.create_kind(item, project)
        title = str(item.get("title") or "").strip()
        if not title and item.get("kind") == "markdown":
            from pixelref.builtins.markdown.parser import derive_title

            title = derive_title(str(item.get("markdown") or ""), "").strip()
        if not title and item.get("kind") == "file" and self.scene.get_node(name).node_type == "annotation_code":
            title = Path(source).name
        if not title and item.get("kind") == "note":
            title = str(item.get("text") or "").strip().splitlines()[0][:40]
        return self.rename_to(name, title, record), source

    def create_kind(self, item: dict[str, Any], project: str) -> tuple[str, str]:
        kind = str(item.get("kind") or "")
        title = str(item.get("title") or "").strip()
        if kind == "file":
            return self.create_file(item, project)
        if kind == "code":
            language = pick_language(item.get("language"), "")
            return self.run("create_code", str(item.get("code") or ""), [0.0, 0.0], language), ""
        if kind == "markdown":
            return self.run("create_markdown", str(item.get("markdown") or ""), [0.0, 0.0], None, title), ""
        if kind == "note":
            text = str(item.get("text") or "").strip()
            if not text:
                raise BoardError("A note needs text")
            return self.run("create_note", text, [0.0, 0.0]), ""
        if kind == "image":
            path = self.project_path(item.get("path"), project)
            if not path.is_file():
                raise BoardError(f"No such image file: {path.as_posix()}")
            return self.run("import_image", path.as_posix(), [0.0, 0.0], centered=False), path.as_posix()
        if kind == "url":
            url = str(item.get("url") or "").strip()
            if not url.lower().startswith(("http://", "https://")):
                raise BoardError(f"Not a web address: {url!r}")
            if self.has_command("webvideo.add_url"):
                from pixelref.builtins.webvideo import parse_video_url

                if parse_video_url(url) is not None:
                    return self.run("webvideo.add_url", url, [0.0, 0.0], title), url
            name = self.run("create_note", title or url, [0.0, 0.0])
            self.run("text.set_link", url, [name])
            return name, url
        raise BoardError(f"Unknown item kind {kind!r}: use file, code, markdown, note, image or url")

    def create_file(self, item: dict[str, Any], project: str) -> tuple[str, str]:
        path = self.project_path(item.get("path"), project)
        if not path.is_file():
            raise BoardError(f"No such file: {path.as_posix()}")
        shown = display_path(path, project)
        suffix = path.suffix.lower()
        from pixelref.builtins.image import SUPPORTED_IMAGE_EXTS

        if suffix in SUPPORTED_IMAGE_EXTS:
            return self.run("import_image", path.as_posix(), [0.0, 0.0], centered=False), shown
        start, end = line_range(item.get("start_line"), item.get("end_line"))
        if suffix == ".md" and start is None and self.has_command("markdown.import_file"):
            return self.run("markdown.import_file", path.as_posix(), [0.0, 0.0]), shown
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError as exc:
            raise BoardError(f"Can't read {path.as_posix()}: {exc}") from exc
        first = start or 1
        last = min(end or len(lines), len(lines), first + MAX_FILE_LINES - 1)
        text = "\n".join(lines[first - 1:last])
        if len(text) > MAX_FILE_CHARS:
            text = text[:MAX_FILE_CHARS]
        source = f"{shown}:{first}-{last}" if (start or end or last < len(lines)) else shown
        if suffix == ".md":
            name = self.run("create_markdown", text, [0.0, 0.0], None, "")
            return name, source
        language = pick_language(item.get("language"), suffix)
        return self.run("create_code", text, [0.0, 0.0], language, line_numbers=True), source

    def project_path(self, value: Any, project: str) -> Path:
        text = str(value or "").strip()
        if not text:
            raise BoardError("Give a path")
        path = Path(text).expanduser()
        if not path.is_absolute() and project:
            path = Path(project) / path
        return path.resolve()

    # ---- Names ---------------------------------------------------------------------------------

    def retired(self, record: dict[str, Any] | None) -> set[str]:
        """Names of the agent's nodes that were deleted in this section: never given out again."""
        section = (record or {}).get("section")
        if not section or not self.scene.has(section):
            return set()
        return {n for n in str(self.scene.get_node(section).attrs.get("agent_retired") or "").split("\n") if n}

    def retire(self, names: list[str], record: dict[str, Any] | None) -> None:
        section = (record or {}).get("section")
        if not section or not self.scene.has(section) or not names:
            return
        known = [n for n in str(self.scene.get_node(section).attrs.get("agent_retired") or "").split("\n") if n]
        known.extend(n for n in names if n not in known)
        self.scene.set_attr(section, "agent_retired", "\n".join(known[-MAX_RETIRED:]))

    def free_name(self, base: str, record: dict[str, Any] | None) -> str:
        clean = " ".join(str(base or "").split())[:80] or "Node"
        return self.scene.unique_name(clean, taken=self.retired(record))

    def rename_to(self, name: str, title: str, record: dict[str, Any] | None) -> str:
        """Rename ``name`` after ``title`` (made unique, never a deleted node's name)."""
        clean = " ".join(str(title or "").split())[:80]
        if not clean or clean == name:
            return name
        final = self.free_name(clean, record)
        if final == name:
            return name
        self.run("rename", name, final)
        return final

    # ---- Placement -----------------------------------------------------------------------------

    def size_of(self, name: str) -> tuple[list[float], list[float]]:
        """(world bounds, offset of the bounds' top-left from the node's translate)."""
        rect = self.session.world_bounds(name) or [0.0, 0.0, 200.0, 100.0]
        translate = self.scene.get_node(name).attrs.get("translate") or [0.0, 0.0]
        return rect, [rect[0] - float(translate[0]), rect[1] - float(translate[1])]

    def move_to(self, name: str, x: float, y: float) -> None:
        _rect, offset = self.size_of(name)
        self.scene.set_attr(name, "translate", [round(x - offset[0], 3), round(y - offset[1], 3)])

    def place_in_section(self, name: str, section: str, session_id: str) -> None:
        """Right of the agent's last item in the section; a new row when that runs past ROW_WIDTH."""
        rect, _offset = self.size_of(name)
        box = self.section_rect(section)
        left, top = box[0] + GAP, box[1] + self.header(section) + GAP
        children = [n for n in self.scene.children_of(section) if n != name]
        if not children:
            self.move_to(name, left, top)
            return
        bounds = [b for b in (self.session.world_bounds(n) for n in children) if b]
        mine = [n for n in self.scene.nodes if n in children
                and self.scene.get_node(n).attrs.get("agent_session") == session_id]
        last = self.session.world_bounds(mine[-1]) if mine else None
        if last is not None and last[0] + last[2] + GAP + rect[2] <= left + ROW_WIDTH:
            self.move_to(name, last[0] + last[2] + GAP, last[1])
            return
        bottom = max((b[1] + b[3] for b in bounds), default=top - GAP)
        self.move_to(name, left, bottom + GAP)

    def place_on_board(self, name: str, session_id: str) -> None:
        """On the user's own board: right of the conversation's last item there while that spot is free,
        then a new row; its first item goes below everything on the board. Never on top of anything."""
        rect, _offset = self.size_of(name)
        w, h = rect[2], rect[3]
        boxes: list[list[float]] = []
        mine: list[list[float]] = []
        for other in self.scene.children_of(None):
            node = self.scene.get_node(other)
            box = self.session.world_bounds(other) if other != name and node.node_type not in ("link", "connection") \
                else None
            if box:
                boxes.append(box)
                if session_id and node.attrs.get("agent_session") == session_id:
                    mine.append(box)
        if not boxes:
            self.move_to(name, 0.0, 0.0)
            return

        def is_free(x: float, y: float) -> bool:
            return not any(x < b[0] + b[2] and b[0] < x + w and y < b[1] + b[3] and b[1] < y + h for b in boxes)

        if mine:
            left = min(b[0] for b in mine)
            x, y = mine[-1][0] + mine[-1][2] + GAP, mine[-1][1]
            if x + w <= left + ROW_WIDTH and is_free(x, y):
                self.move_to(name, x, y)
                return
            y = max(b[1] + b[3] for b in mine) + GAP
            if is_free(left, y):
                self.move_to(name, left, y)
                return
        self.move_to(name, min(b[0] for b in boxes), max(b[1] + b[3] for b in boxes) + SECTION_SPACING)

    def place_near(self, name: str, anchor: str, cursor: list[float] | None, side: str = "right") -> list[float]:
        """On ``side`` of ``anchor``, or past the previous item placed near it (they line up in that
        direction); returns the cursor: the previous item's bounds."""
        rect, _offset = self.size_of(name)
        w, h = rect[2], rect[3]
        box = cursor or self.session.world_bounds(anchor) or [0.0, 0.0, 0.0, 0.0]
        if side == "right":
            x, y = box[0] + box[2] + GAP, box[1]
        elif side == "left":
            x, y = box[0] - GAP - w, box[1]
        elif side == "below":
            x, y = box[0], box[1] + box[3] + GAP
        else:
            x, y = box[0], box[1] - GAP - h
        self.move_to(name, x, y)
        return [x, y, w, h]

    def fit_section(self, section: str) -> None:
        """Grow the section to hold its contents (see :meth:`.layout.LayoutOps.fit_section`)."""
        self.bridge.layout.fit_section(section)

    # ---- Other edits ---------------------------------------------------------------------------

    def free(self, name: str) -> bool:
        """Is this an item on the user's own board, which the agent may change without it being
        selected? Not on agent boards, not in a conversation's section, and never when locked."""
        meta = self.meta()
        if meta.get("session_id") or meta.get("project_dir") or self.bridge.context.is_structural(name):
            return False
        return self.bridge.context.section_of(name) is None and not self.locked(name)

    def locked(self, name: str) -> bool:
        return any(self.scene.get_node(n).attrs.get("locked") for n in (name, *self.scene.ancestors(name)))

    def editable(self, ref: Any) -> str:
        """A node the agent may change: one it made (still badged), one the user has selected, or
        anything unlocked on the user's own board."""
        name = self.resolve(ref)
        node = self.scene.get_node(name)
        if node.attrs.get("agent_section") or node.attrs.get("agent_zone") not in (None, "none"):
            raise BoardError(f"'{name}' is a conversation's section or a context zone: it can't be changed")
        if not node.attrs.get("agent_item") and name not in self.bridge.user_selection() and not self.free(name):
            if self.locked(name):
                raise BoardError(f"'{name}' is locked: it can only be changed while the user has it selected")
            raise BoardError(f"'{name}' belongs to the user: it can only be changed while the user has it selected")
        return name

    def update(self, ref: Any, changes: dict[str, Any], record: dict[str, Any] | None = None) -> dict[str, Any]:
        name = self.editable(ref)
        node = self.scene.get_node(name)
        done: list[str] = []
        if changes.get("title") is not None:
            title = str(changes["title"]).strip()
            if self.scene.attr_spec(node, "title") is not None:
                self.scene.set_attr(name, "title", title)
            name = self.rename_to(name, title, record)
            node = self.scene.get_node(name)
            done.append("title")
        if changes.get("name") is not None:
            name = self.rename_to(name, str(changes["name"]), record)
            node = self.scene.get_node(name)
            done.append("name")
        style = {k: changes[k] for k in STYLE_UPDATE_KEYS if changes.get(k) is not None}
        if style:
            done.extend(self.bridge.layout.style(name, style))
        if "summary" in changes:
            self.scene.set_attr(name, "agent_summary", str(changes["summary"] or ""))
            done.append("summary")
        for key, node_type in (("code", "annotation_code"), ("markdown", "annotation_markdown"),
                               ("text", "annotation_text")):
            if key not in changes:
                continue
            if node.node_type != node_type:
                raise BoardError(f"'{name}' is a {node.node_type}: it has no {key}")
            if key == "code":
                self.run("code.set_code", name, str(changes[key]))
            elif key == "markdown":
                self.run("markdown.set_markdown", name, str(changes[key]))
            else:
                self.run("text.set_attrs", {"text": str(changes[key]), "runs": None}, [name])
            done.append(key)
        if not done:
            raise BoardError("Nothing to update: give code, markdown, text, summary, title, name or a style "
                             f"({', '.join(STYLE_UPDATE_KEYS)})")
        self.bridge.layout.after_change([name])
        result = {"id": node.id, "name": name, "updated": done}
        if any(k in done or k in style for k in ("code", "markdown", "text", *SIZE_CHANGES)):
            result["bounds"] = self.bridge.layout.short(name)["bounds"]
        return result

    def remove(self, refs: Any, record: dict[str, Any] | None = None) -> dict[str, Any]:
        names = self.bridge.layout.top_level([self.editable(r) for r in as_list(refs)])
        if not names:
            raise BoardError("Give the nodes to remove")
        inside: list[str] = []
        for name in names:
            inside.extend(self.bridge.layout.walk(name))
        kept = [n for n in inside if self.scene.get_node(n).attrs.get("locked")]
        if kept:
            raise BoardError(f"'{kept[0]}' inside it is locked: nothing was removed")
        ids = {self.scene.get_node(n).id for n in [*names, *inside]}
        links = [n.name for n in self.scene.iter_nodes() if n.node_type in ("link", "connection") and n.name not in inside
                 and n.name not in names and (n.attrs.get("source") in ids or n.attrs.get("target") in ids)]
        before = set(self.scene.nodes)
        self.run("delete", names)
        gone = before - set(self.scene.nodes)
        self.retire([n for n in [*names, *inside, *links] if n in gone], record)
        result: dict[str, Any] = {"removed": names}
        if inside:
            result["also_removed_contents"] = [n for n in inside if n in gone]
        lost = [n for n in links if n in gone]
        if lost:
            result["also_removed_links"] = lost
        return result

    def link(self, source: Any, target: Any, label: str = "", record: dict[str, Any] | None = None,
             options: dict[str, Any] | None = None) -> dict[str, Any]:
        if not self.has_command("connect"):
            raise BoardError("Links aren't available (the Links plugin is switched off)")
        options = options or {}
        layout = self.bridge.layout
        a, b = self.resolve(source), self.resolve(target)
        attrs: dict[str, Any] = layout.link_attrs(options)
        name = self.run("connect", a, b, self.free_name(options.get("name") or "Link", record), **attrs)
        values: dict[str, Any] = {"agent_item": True, "agent_session": (record or {}).get("session_id", "")}
        if label:
            spec = self.scene.attr_spec(self.scene.get_node(name), "label")
            if spec is not None:
                values["label"] = str(label)
        avoid = options.get("avoid", True) is not False
        if avoid:
            values["agent_route"] = True
        self.scene.set_attrs(name, {k: v for k, v in values.items() if v not in ("", None)})
        if avoid:
            self.sync()
            layout.route(name)
        node = self.scene.get_node(name)
        result = {"id": node.id, "name": name, "source": a, "target": b}
        if node.attrs.get("waypoints"):
            result["routed_around"] = "the cards in between"
        return result

    def group(self, refs: Any, title: str = "", record: dict[str, Any] | None = None) -> dict[str, Any]:
        names = [self.resolve(r) for r in as_list(refs)]
        if not names:
            raise BoardError("Give the nodes to group")
        name = self.run("group", names, self.free_name((title or "Group").strip() or "Group", record))
        self.scene.set_attrs(name, {"agent_item": True, "agent_session": (record or {}).get("session_id", "")})
        node = self.scene.get_node(name)
        return {"id": node.id, "name": name}

    # ---- Reading the user's selection ----------------------------------------------------------

    def describe(self, name: str, lines: int = EXCERPT_LINES) -> dict[str, Any]:
        node = self.scene.get_node(name)
        attrs = node.attrs
        entry: dict[str, Any] = {"id": node.id, "name": name, "type": node.node_type}
        if attrs.get("agent_source"):
            entry["source"] = attrs["agent_source"]
        if attrs.get("agent_summary"):
            entry["summary"] = attrs["agent_summary"]
        text = ""
        if node.node_type == "annotation_code":
            text = str(attrs.get("code") or "")
        elif node.node_type == "annotation_markdown":
            text = str(attrs.get("markdown") or "")
        elif node.node_type == "annotation_text":
            text = str(attrs.get("text") or "")
        elif node.node_type == "image" and attrs.get("path"):
            entry["path"] = str(attrs["path"])
        if text:
            parts = text.splitlines()
            entry["excerpt"] = "\n".join(parts[:lines]) if lines > 0 else text
            if lines > 0 and len(parts) > lines:
                entry["more_lines"] = len(parts) - lines
        diff = str(attrs.get("agent_diff") or "")
        if diff:  # an "Agent changed" card: its changes (brief: the latest hunk)
            if lines > 0:
                latest = diff[diff.rfind("\n@@") + 1:] if "\n@@" in diff else diff
                hunk = latest.splitlines()
                entry["diff"] = "\n".join(hunk[:DIFF_LINES]) + (f"\n… (+{len(hunk) - DIFF_LINES} lines)"
                                                                if len(hunk) > DIFF_LINES else "")
            else:
                entry["diff"] = diff
        return entry

    def selection(self, detail: str = "brief") -> dict[str, Any]:
        names = [n for n in self.bridge.user_selection() if self.scene.has(n)]
        if detail == "full":
            return {"count": len(names), "items": [self.describe(n, lines=0) for n in names]}
        items: list[dict[str, Any]] = []
        used = 0
        for index, name in enumerate(names):
            entry = self.describe(name)
            if "excerpt" in entry:
                entry["excerpt"] = entry["excerpt"][:300]
            if "diff" in entry:
                entry["diff"] = entry["diff"][:1200]
            size = len(json.dumps(entry, ensure_ascii=False))
            if items and used + size > BRIEF_LIMIT:
                return {"count": len(names), "items": items, "more": len(names) - index}
            items.append(entry)
            used += size
        return {"count": len(names), "items": items, "more": 0}


def brief_text(selection: dict[str, Any]) -> str:
    """The selection as a few lines of plain text (for the UserPromptSubmit hook)."""
    lines: list[str] = []
    for entry in selection.get("items") or []:
        head = f"- {entry.get('name')} ({entry.get('type')}, id {entry.get('id')})"
        if entry.get("source"):
            head += f" from {entry['source']}"
        elif entry.get("path"):
            head += f" file {entry['path']}"
        lines.append(head)
        if entry.get("summary"):
            lines.append(f"  summary: {entry['summary']}")
        if entry.get("excerpt"):
            excerpt = str(entry["excerpt"]).replace("\n", "\n    ")
            more = f" (+{entry['more_lines']} more lines)" if entry.get("more_lines") else ""
            lines.append(f"    {excerpt}{more}")
        if entry.get("diff"):
            lines.append("  latest change (unified diff):")
            lines.append("    " + str(entry["diff"]).replace("\n", "\n    "))
    if selection.get("more"):
        lines.append(f"+{selection['more']} more")
    return "\n".join(lines)


def as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    return [value] if isinstance(value, (str, int)) else list(value)


def normalize_project(project_dir: str) -> str:
    text = str(project_dir or "").strip()
    if not text:
        raise BoardError("Give the project folder (project_dir)")
    path = Path(text).expanduser().resolve()
    if not path.is_dir():
        raise BoardError(f"No such folder: {path.as_posix()}")
    return path.as_posix()


def display_path(path: Path, project: str) -> str:
    if project:
        try:
            return path.relative_to(Path(project)).as_posix()
        except ValueError:
            pass
    return path.as_posix()


def line_range(start: Any, end: Any) -> tuple[int | None, int | None]:
    def number(value: Any) -> int | None:
        if value in (None, ""):
            return None
        try:
            return max(1, int(value))
        except (TypeError, ValueError) as exc:
            raise BoardError(f"Line numbers are whole numbers, got {value!r}") from exc

    first, last = number(start), number(end)
    if first is not None and last is not None and last < first:
        raise BoardError("end_line comes before start_line")
    return first, last


def pick_language(language: Any, suffix: str) -> str:
    from pixelref.builtins.code import LANGUAGES

    wanted = str(language or "").strip().lower()
    aliases = {"py": "python", "js": "javascript", "ts": "typescript", "sh": "bash", "shell": "bash",
               "c++": "cpp", "c#": "csharp", "yml": "yaml", "text": "plain", "txt": "plain"}
    wanted = aliases.get(wanted, wanted)
    if wanted in LANGUAGES:
        return wanted
    guessed = LANGUAGE_BY_SUFFIX.get(suffix, "plain")
    return guessed if guessed in LANGUAGES else "plain"


def plain_title(title: str) -> str:
    """A section's title without the running conversation's mark."""
    return title[len(ACTIVE_MARK):] if title.startswith(ACTIVE_MARK) else title


def section_title(name: str) -> str:
    return name.strip() or time.strftime("Session %d %b %H:%M")
