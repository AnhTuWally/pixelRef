"""A conversation's agent board while it isn't on screen.

A session never takes the user's board away, so its own board (the *agent board*) is usually not the
open one. The bridge then works on it here: a second, headless :class:`~pixelref.core.session.Session`
holds the file, and the same ops run on it through a :class:`~.bridge.Bridge` of its own. Every change
is saved at once, and the file is read again whenever something else (the app, showing it) wrote it.

Headless sizes are estimates, so a board changed here is marked *unsettled*; when the app shows it,
:meth:`.layout.LayoutOps.settle` moves apart what turned out to overlap.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from pixelref.core.scene import SceneGraph
from pixelref.core.scene_file import new_board_id, set_board_id
from pixelref.core.settings import MemorySettings

from .board import PLUGIN_DATA_KEY, BoardError, save_failure, session_board_path

if TYPE_CHECKING:
    from .bridge import Bridge

# What the agent's cards need; nothing that watches files, keeps lists or talks to other apps.
PLUGINS = {"agent_bridge", "text", "code", "markdown", "image", "image_storage", "links", "backdrops", "grouping",
           "stacks", "webvideo"}


class BackgroundBoard:
    def __init__(self, main: "Bridge") -> None:
        self.main = main
        self.session: Any = None
        self.loaded: tuple[str, int] | None = None  # the file in the session, and its time

    def close(self) -> None:
        if self.session is not None:
            self.session.shutdown()
        self.session = self.loaded = None

    def _bridge(self) -> "Bridge":
        if self.session is None:
            from pixelref.core.session import Session

            session = Session(settings=MemorySettings(), only_plugins=PLUGINS, make_current=False,
                              packages=self.main.session.packages).start()
            session.run("load_plugin", "agent_bridge")
            self.session = session
        bridge = self.session.services.get("agent_bridge")
        bridge.offscreen = True
        return bridge

    def create(self, project: str, session_id: str) -> Path:
        """A new, empty agent board file."""
        path = session_board_path(project, session_id)
        scene = SceneGraph(self.main.session.types)
        set_board_id(scene, new_board_id())
        scene.set_plugin_data(PLUGIN_DATA_KEY, {"session_id": session_id, "project_dir": project})
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            self.main.session.format.snapshot(scene).write(path)
        except OSError as exc:
            message = save_failure(path.as_posix(), exc)
            self.main.report(message)
            raise BoardError(message) from exc
        return path

    def open(self, record: dict[str, Any], create: bool = False) -> "Bridge | None":
        """A bridge working on the conversation's agent board (None when it has none yet, unless
        ``create``), with its section made."""
        project, session_id = str(record["project_dir"]), str(record["session_id"])
        board = self.main.board.board_of(project, session_id)
        if board is None:
            if not create:
                return None
            self.create(project, session_id)
            board = self.main.board.board_of(project, session_id)
        record["board"] = board
        path = str(board.get("path") or board.get("file") or "")  # type: ignore[union-attr]
        bridge = self._bridge()
        try:
            stamp = (path, Path(path).stat().st_mtime_ns)
            if self.loaded != stamp:
                self.session.run("open_scene", path)
                self.loaded = stamp
        except Exception as exc:  # noqa: BLE001
            self.loaded = None
            raise BoardError(f"The agent board can't be read ({path}): {exc}") from exc
        copy = {**record, "board": {"kind": "file", "path": path}, "section": None}
        bridge.sessions = {session_id: copy}
        bridge.current = session_id
        if create or bridge.board.find_section(session_id):
            bridge.ensure_section(copy, list(record.pop("carried_nodes", None) or []))
            self.keep(path)
        return bridge

    def keep(self, path: str) -> None:
        """Note the file's time after our own save, so it isn't read again for nothing."""
        self.loaded = (path, Path(path).stat().st_mtime_ns)

    def handle(self, record: dict[str, Any], op: str, args: dict[str, Any], read_only: bool) -> Any:
        """Run a board op on the agent board (made when needed)."""
        board = self.main.board.board_of(record["project_dir"], record["session_id"])
        if board is not None and board.get("promoted") and not read_only:
            raise BoardError("The agent board was saved as one of the user's own boards, so it can only be changed "
                             "while it is open: ask the user to open it (the Agent board button)")
        bridge = self.open(record, create=True)
        assert bridge is not None
        args = {**args, "session": record["session_id"]}
        try:
            return bridge.ops[op](args)
        finally:
            if self.session.scene_path is not None:
                self.keep(str(record["board"].get("path") or record["board"].get("file")))
