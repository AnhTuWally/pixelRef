"""The Agent Board bridge: the ops the MCP server and the hooks call, run on the app's thread.

Every op that changes the board is one undo step labelled "Agent: …" and is flagged as the agent's
edit while it runs, so ownership tracking ignores it; the user's selection is put back afterwards
(adding items selects them otherwise).

**Ownership.** An item the agent makes has ``agent_item`` on (it shows a small badge). When the user
moves, resizes or edits it, ``agent_item`` goes off in the same undo step: the item is now theirs,
and the agent's ``board.update`` / ``board.remove`` refuse it unless the user has it selected.
On the user's own board the agent may change anything that isn't locked (they asked for that when they
chat about it); undo takes back each change.
Changes are read with :class:`pixelref.core.ops.Tracker` between the start of each top-level command
and its tidy hook, so drags, nudges and edits are all seen, and undo / redo are not edits.
"""

from __future__ import annotations

import logging
import re
import time
from collections import OrderedDict
from contextlib import contextmanager
from typing import Any, Callable, Iterator

from pathlib import Path

from pixelref.core import ops as scene_ops

from . import hooks
from .activity import ActivityOps
from .background import BackgroundBoard
from .board import (PLUGIN_DATA_KEY, STYLE_UPDATE_KEYS, BoardError, BoardOps, as_list, board_name, brief_text,
                    normalize_project, plain_title, section_title)
from .context import RECAP_LIMIT, STATES, ContextOps
from .layout import LayoutOps
from .ledger import CATEGORY_LABELS, Ledger, infer_context_window

logger = logging.getLogger("pixelref.plugin.agent_bridge")

STATUS_EVENT = "agent.status"     # payload: the session's latest status (context_window, model, cost)
SESSION_EVENT = "agent.session"   # payload: {"event": "begin"|"end", "session": {...}}
RECAP_EVENT = "agent.recap"       # payload: {"session_id", "text", "node"}: the agent wrote a recap
ACTIVITY_EVENT = "agent.activity" # payload: {"session_id", "nodes"}: nodes the agent just added/updated
READ_LOG_LABEL = "Agent: read log"
MAX_PENDING_READS = 200  # reads kept while the project board isn't open
MAX_PENDING_EVENTS = 2_000  # transcript events kept while the project board isn't open
MAX_SEEDS = 20           # seeds waiting for their session to begin
MAX_REQUESTS = 200       # request ids remembered (so a retried edit isn't made twice)
MAX_BATCH = 100          # operations in one board.batch
REF = re.compile(r"^\$(\d+)(?:\.(\d+))?$")  # "$2" / "$2.1": a node an earlier batch operation made
# Ops that take board "agent": the conversation's agent board, on screen or not (else: the open board).
AGENT_BOARD_OPS = ("board.add", "board.link", "board.group", "board.update", "board.remove", "board.list",
                   "board.move", "board.arrange", "board.backdrop", "board.ungroup", "board.batch", "board.present",
                   "board.run", "board.focus", "board.snapshot", "context.propose")
LIST_LIMIT = 200         # items board.list gives at once on the user's own board
# Read-only ops: never remembered by request id, safe to send again.
READ_OPS = ("ping", "board.status", "board.list", "board.snapshot", "context.selection", "context.list",
            "context.get")
# board.run: the commands the agent may run, and which of their arguments name nodes (by position
# and keyword). Every node they change must be the agent's (or selected), checked after the run.
RUN_COMMANDS: dict[str, tuple[tuple[int, str], ...]] = {
    "set_attrs": ((0, "node"),),
    "set_attr": ((0, "node"),),
    "rename": ((0, "node"),),
    "group": ((0, "nodes"),),
    "ungroup": ((0, "nodes"),),
    "backdrops.wrap": ((0, "nodes"),),
    "backdrops.adopt": ((0, "host"), (1, "nodes")),
    "backdrops.release": ((0, "nodes"),),
    "backdrops.collapse": ((0, "nodes"),),
    "markdown.collapse": ((0, "nodes"),),
    "links.add_waypoint": ((0, "link"),),
    "links.remove_waypoint": ((0, "link"),),
    "links.clear_waypoints": ((0, "nodes"),),
    "links.reverse": ((0, "nodes"),),
    "links.set_end": ((0, "link"), (2, "node")),
}


class Bridge:
    def __init__(self, session: Any, settings: Any) -> None:
        self.session = session
        self.settings = settings
        self.board = BoardOps(self)
        self.context = ContextOps(self)
        self.layout = LayoutOps(self)
        self.activity = ActivityOps(self)
        self.ledgers: dict[str, Ledger] = {}  # session id -> its transcript, read so far
        self.last_ended: dict[str, str] = {}  # project folder -> the conversation that ended last there
        self.sync_geometry: Callable[[], None] | None = None  # the canvas builds pending items (ui.py)
        self.report_error: Callable[[str], None] | None = None  # shows a problem on the board (ui.py)
        self.requests: OrderedDict[str, dict[str, Any]] = OrderedDict()  # request id -> outcome
        self.sessions: dict[str, dict[str, Any]] = {}  # session id -> record
        self.current: str | None = None                # the last session that began
        self.agents: dict[str, str] = {}               # the id an agent was started with -> its session now
        self.status: dict[str, dict[str, Any]] = {}    # session id -> latest status line data
        self.background = BackgroundBoard(self)        # the agent board while it isn't on screen
        self.offscreen = False                         # this bridge is that background one
        self.busy = 0
        self._selection: list[str] | None = None        # the user's selection while an op runs
        self.tracker: scene_ops.Tracker | None = None
        self._read_mark: tuple[Any, ...] | None = None  # the undo state right after the last read-log step
        self.seeds: dict[str, dict[str, Any]] = {}     # session id -> {from_session, recap}, until it begins
        self.listener: Any = None  # the socket listener, while the app runs (ui.py)
        self.ui_ops: dict[str, Callable[[dict[str, Any]], Any]] = {}  # board.focus, board.snapshot (UI)
        self.ops: dict[str, Callable[[dict[str, Any]], Any]] = {
            "ping": self.op_ping,
            "session.begin": self.op_session_begin,
            "session.end": self.op_session_end,
            "session.seed": self.op_session_seed,
            "session.recap": self.op_session_recap,
            "board.open": self.op_board_open,
            "board.add": self.op_board_add,
            "board.link": self.op_board_link,
            "board.group": self.op_board_group,
            "board.update": self.op_board_update,
            "board.remove": self.op_board_remove,
            "board.list": self.op_board_list,
            "board.move": self.op_board_move,
            "board.arrange": self.op_board_arrange,
            "board.backdrop": self.op_board_backdrop,
            "board.ungroup": self.op_board_ungroup,
            "board.batch": self.op_board_batch,
            "board.present": self.op_board_present,
            "board.run": self.op_board_run,
            "board.status": self.op_board_status,
            "board.focus": lambda args: self.ui_op("board.focus", args),
            "board.snapshot": lambda args: self.ui_op("board.snapshot", args),
            "context.selection": self.op_context_selection,
            "context.status": self.op_context_status,
            "context.delta": self.op_context_delta,
            "context.list": self.op_context_list,
            "context.get": self.op_context_get,
            "context.propose": self.op_context_propose,
            "hook.post_tool_use": lambda args: hooks.post_tool_use(self, args),
            "hook.pre_compact": lambda args: hooks.pre_compact(self, args),
            "hook.session_end": lambda args: hooks.session_end(self, args),
        }

    # ---- Dispatch ------------------------------------------------------------------------------

    def handle(self, op: str, args: dict[str, Any]) -> Any:
        if op not in self.ops:
            raise BoardError(f"Unknown op '{op}'")
        args = dict(args) if isinstance(args, dict) else {}

        def fn(args: dict[str, Any]) -> Any:
            return self.dispatch(op, args)

        self.follow_agent(op, args)
        request_id = str(args.pop("request_id", "") or "")
        if not request_id or op in READ_OPS:
            return fn(args)
        done = self.requests.get(request_id)
        if done is not None and done.get("ok"):  # a retry of an edit that was made: don't make it twice
            result = done["result"]
            return {**result, "already_applied": True} if isinstance(result, dict) else result
        try:
            result = fn(args)
        except Exception as exc:
            self.remember(request_id, {"ok": False, "op": op, "error": str(exc) or type(exc).__name__})
            raise
        self.remember(request_id, {"ok": True, "op": op, "result": result})
        return result

    def follow_agent(self, op: str, args: dict[str, Any]) -> None:
        """An agent's board tools keep the conversation id it was started with, but ``/clear`` or
        ``/resume`` in its terminal moves it to another one. Its hooks say which (``agent``: the id it
        was started with), and the tools' requests then go to that conversation."""
        agent = str(args.pop("agent", "") or "")
        if not agent:
            return
        if op in ("session.begin", "context.delta"):  # not the other hooks: one may arrive late, for the old one
            if args.get("session_id"):
                self.agents[agent] = str(args["session_id"])
        elif agent in self.agents:
            args["session"] = self.agents[agent]

    def dispatch(self, op: str, args: dict[str, Any]) -> Any:
        """Run an op on the board it is for: the open one, or the agent board (``board: "agent"``)."""
        target = str(args.pop("board", "") or "open") if op in AGENT_BOARD_OPS else "open"
        if target not in ("open", "agent"):
            raise BoardError(f"board is open or agent, got {target!r}")
        if target == "agent":
            record = self.record_for(args)
            if not self.locate(record):
                if op in ("board.focus", "board.snapshot"):
                    raise BoardError("The agent board isn't on screen, so it can't be shown or seen: read it with "
                                     "board_list, or ask the user to open it (the Agent board button)")
                return self.background.handle(record, op, args, read_only=op in READ_OPS)
        return self.ops[op](args)

    def remember(self, request_id: str, outcome: dict[str, Any]) -> None:
        self.requests[request_id] = {**outcome, "time": time.time()}
        self.requests.move_to_end(request_id)
        while len(self.requests) > MAX_REQUESTS:
            self.requests.popitem(last=False)

    def ui_op(self, op: str, args: dict[str, Any]) -> Any:
        fn = self.ui_ops.get(op)
        if fn is None:
            raise BoardError(f"{op} needs the pixelRef window (it isn't available headless)")
        return fn(args)

    @contextmanager
    def agent_edit(self, label: str, record_undo: bool = True) -> Iterator[None]:
        """One undo step "Agent: <label>", flagged as the agent's; the user's selection is restored.
        ``record_undo=False`` makes no undo step of its own (the read log joins its previous step)."""
        selection = self.session.selection
        undo = self.session.undo
        saved = self.user_selection()
        outer = self._selection is None
        if outer:
            self._selection = saved
        self.busy += 1
        enabled = undo.enabled
        if not record_undo and not undo.in_chunk:
            undo.enabled = False
        succeeded = False
        try:
            with undo.chunk(f"Agent: {label}"):
                yield
            succeeded = True
        finally:
            undo.enabled = enabled
            self.busy -= 1
            if outer:
                self._selection = None
                scene = self.session.scene
                selection.set([n for n in saved if scene.has(n)])
                if not record_undo:
                    self.session.mark_unsaved()
                self.session.notify_changed("agent")
                if succeeded and self.offscreen:
                    scene.set_plugin_data(PLUGIN_DATA_KEY, {**self.board.meta(), "unsettled": True})
                if succeeded and (record_undo or self.offscreen):
                    self.board.auto_save_if_session_board()
            if self.tracker is not None:
                self.tracker.sync()

    def report(self, message: str) -> None:
        """Tell the user about a problem they'd otherwise not see (the agent only gets an error back).
        No-op headless."""
        if self.report_error is not None:
            self.report_error(message)

    def user_selection(self) -> list[str]:
        """What the user has selected (while an op runs: what they had selected when it started)."""
        return list(self._selection) if self._selection is not None else self.session.selection.names

    # ---- Ownership -----------------------------------------------------------------------------

    def before_command(self, _command: Any = None) -> None:
        if self.tracker is None:
            self.tracker = scene_ops.Tracker(self.session.scene)
        else:
            self.tracker.sync()

    def tidy(self) -> None:
        """At the end of each command, inside its undo step: the user's edits make agent items theirs."""
        tracker = self.tracker
        if tracker is None:
            return
        batch = tracker.changes()
        if self.busy or not batch:
            return
        scene = self.session.scene
        claimed: list[str] = []
        for op in batch:
            kind = op.get("op")
            if kind == "attrs":
                if all(str(key).startswith("agent_") for key in op.get("changes", {})):
                    continue
            elif kind not in ("reparent", "dynamic"):
                continue
            elif kind == "reparent" and self.context.zone_state(scene.name_of_id(op.get("n") or "")) \
                    and self.context.zone_state(scene.name_of_id(op.get("o") or "")):
                continue  # sorted from one context zone into another: still the agent's card
            name = scene.name_of_id(op["id"])
            if name and scene.get_node(name).attrs.get("agent_item") and name not in claimed:
                claimed.append(name)
        for name in claimed:
            scene.set_attr(name, "agent_item", False)
        moved = self.context.user_changes(batch)
        if claimed or moved:
            tracker.sync()

    def reset_tracker(self, _event: Any = None) -> None:
        self.tracker = None

    # ---- Sessions ------------------------------------------------------------------------------

    def record_for(self, args: dict[str, Any], begin: bool = True) -> dict[str, Any]:
        """The conversation an op is for: ``session`` (or ``session_id``) in args, else the latest.
        With only ``project_dir``, a conversation is begun for it."""
        session_id = str(args.get("session") or args.get("session_id") or "")
        if session_id and session_id in self.sessions:
            return self.sessions[session_id]
        if not session_id and self.current in self.sessions:
            record = self.sessions[self.current]  # type: ignore[index]
            if not args.get("project_dir") or normalize_project(args["project_dir"]) == record["project_dir"]:
                return record
        if begin and (args.get("project_dir") or session_id):
            if not args.get("project_dir"):
                raise BoardError(f"Unknown conversation '{session_id}': give project_dir too")
            self.op_session_begin({"session_id": session_id or "default", "project_dir": args["project_dir"],
                                   "name": args.get("name", ""), "source": "implicit"})
            return self.sessions[session_id or "default"]
        raise BoardError("No agent conversation is running: start Claude from pixelRef's Agent panel")

    def locate(self, record: dict[str, Any]) -> bool:
        """Is the conversation's agent board the open one? Points the record at it, and at its section
        on the open board (None on the user's own board)."""
        record["board"] = self.board.board_of(record["project_dir"], record["session_id"])
        record["section"] = self.board.find_section(record["session_id"])
        return self.board.is_open(record["board"])

    def ensure_board(self, record: dict[str, Any]) -> None:
        if self.locate(record) and record["section"] is None:  # the user deleted it
            self.ensure_section(record)

    def ensure_section(self, record: dict[str, Any], carried_nodes: list[dict[str, Any]] | None = None) -> str:
        """The conversation's section on its agent board (the open board here), made when missing with
        the items it starts with."""
        section = self.board.find_section(record["session_id"])
        if section is None:
            with self.agent_edit("new conversation"):
                section = self.board.make_section(record["session_id"], section_title(str(record.get("name") or "")))
                if carried_nodes:
                    self.context.restore_carried(carried_nodes, section, record["project_dir"])
        elif len(self.context.zones(section)) < len(STATES):
            with self.agent_edit("context zones"):
                self.context.ensure_zones(section)
        record["section"] = section
        return section

    def show_agent_board(self, record: dict[str, Any]) -> dict[str, Any]:
        """Make the conversation's agent board the open board and bring it up to date."""
        if record.get("carried_nodes"):
            self.background.open(record, create=True)
        opened = self.board.open_board(record["project_dir"], session_id=record["session_id"],
                                       name=str(record.get("name") or ""))
        record["board"], record["board_name"] = opened["board"], opened["name"]
        section = self.ensure_section(record)
        if self.board.meta().get("unsettled"):
            with self.agent_edit("lay out", record_undo=False):
                self.layout.settle(section)
            meta = self.board.meta()
            meta.pop("unsettled", None)
            self.session.scene.set_plugin_data(PLUGIN_DATA_KEY, meta)
            self.session.mark_unsaved()
        self.set_active(section if self.current == record["session_id"] and not record.get("ended") else None)
        self.board.auto_save_if_session_board()
        if record.get("transcript"):
            self.sync_ledger(record["session_id"])  # what waited while it wasn't on screen
        return opened

    def open_board_info(self, record: dict[str, Any]) -> dict[str, Any]:
        """The open board, as the agent is told about it."""
        path = self.session.scene_path
        info: dict[str, Any] = {"name": Path(path).stem if path else "Untitled", "agent_board": self.locate(record),
                                "items": len(self.session.scene.nodes)}
        if path:
            info["path"] = Path(path).as_posix()
        return info

    def told_board(self, record: dict[str, Any]) -> str:
        """A line about the open board when it isn't the one the agent was last told about."""
        info = self.open_board_info(record)
        key = info.get("path") or "Untitled"
        if record.get("told_board") == key:
            return ""
        record["told_board"] = key
        if info["agent_board"]:
            return "The user now has this conversation's agent board open; the board tools work on it."
        where = f" ({info['path']})" if info.get("path") else ""
        return (f"The board now open in pixelRef is \"{info['name']}\"{where}, with {info['items']} items: the user's "
                "own board. The board tools work on it (board_list reads it); board \"agent\" is your agent board.")

    def added_of(self, session_id: str) -> list[dict[str, Any]]:
        """The "You added", "Decisions" and "Ideas" items on a conversation's agent board, to carry over."""
        section = self.board.find_section(session_id)
        if section:
            return self.context.snapshot_added(section)
        record = self.sessions.get(session_id)
        try:
            background = self.background.open(record) if record is not None else None
        except BoardError:
            return []
        section = background.board.find_section(session_id) if background is not None else None
        return background.context.snapshot_added(section) if background is not None and section else []

    def op_ping(self, _args: dict[str, Any]) -> dict[str, Any]:
        from pixelref import __version__

        return {"pixelref": __version__, "sessions": len(self.sessions), "current": self.current}

    def op_session_begin(self, args: dict[str, Any]) -> dict[str, Any]:
        session_id = str(args.get("session_id") or "").strip()
        if not session_id:
            raise BoardError("Give session_id")
        project_dir = normalize_project(str(args.get("project_dir") or ""))
        previous = self.sessions.get(session_id, {})
        name = str(args.get("name") or previous.get("name") or "")
        source = str(args.get("source") or "")
        seed = self.seeds.pop(session_id, None) or {}
        if not seed and source == "clear":  # /clear: a new conversation that keeps "You added"
            earlier = self.current if self.current and self.current != session_id else \
                self.last_ended.get(project_dir)
            if earlier and earlier != session_id and \
                    (self.sessions.get(earlier) or {}).get("project_dir") == project_dir:
                seed = {"from_session": earlier}
        carried_nodes: list[dict[str, Any]] = list(seed.get("carried_nodes") or [])
        if not carried_nodes and seed.get("from_session"):
            carried_nodes = self.added_of(str(seed["from_session"]))
        if self.current and self.current != session_id:
            self.set_active(None)
        fresh = not previous and self.board.board_of(project_dir, session_id) is None
        record = {**previous, "session_id": session_id, "name": name, "project_dir": project_dir,
                  "board_name": board_name(project_dir, name), "source": source,
                  "started": previous.get("started") or time.time()}
        record.pop("ended", None)
        for key in ("known", "mtimes", "used", "suggestions"):  # shared with the agent board in the background
            record.setdefault(key, {})
        if transcript_ok(args.get("transcript_path")):
            record["transcript"] = str(args["transcript_path"])
        elif not record.get("transcript"):
            discovered = discover_transcript(session_id)
            if discovered:
                record["transcript"] = discovered
        self.sessions[session_id] = record
        self.current = session_id
        if fresh and carried_nodes:
            record["carried_nodes"] = carried_nodes
        # The user's board stays on screen. Only someone already looking at an agent board is taken
        # along to this conversation's.
        added: list[dict[str, Any]] = []
        if self.board.viewing_agent_board() or self.locate(record):
            self.show_agent_board(record)
            if fresh:
                added = self.context.start_entries(record)
        else:
            if fresh:
                added = self.context.start_entries(record)  # what the user marked on their own board
            if fresh and carried_nodes:
                background = self.background.open(record, create=True)
                assert background is not None
                added += background.context.start_entries(background.sessions[session_id])
        self.told_board(record)
        self.session.events.emit(SESSION_EVENT, {"event": "begin", "session": dict(record)})
        section = record.get("section")
        result: dict[str, Any] = {
            "board": record["board"], "board_name": record["board_name"], "note": "", "section": None,
            "open_board": self.open_board_info(record), "session_id": session_id,
            "carried": len(carried_nodes) if fresh else 0, "added": added}
        if section:
            node = self.session.scene.get_node(section)
            result["section"] = {"id": node.id, "name": section, "title": plain_title(str(node.attrs.get("title", "")))}
        if seed.get("recap"):
            result["recap"] = str(seed["recap"])[:RECAP_LIMIT]
        if record.get("transcript"):
            self.sync_ledger(session_id)  # a resumed conversation: what it did so far
        return result

    def op_session_seed(self, args: dict[str, Any]) -> dict[str, Any]:
        """What a new conversation starts with, registered just before it is launched: the "You
        added" items of ``from_session``'s section (snapshotted across boards) and an optional recap."""
        session_id = str(args.get("session_id") or "").strip()
        if not session_id:
            raise BoardError("Give session_id")
        from_session = str(args.get("from_session") or "")
        carried_nodes = self.added_of(from_session) if from_session else []
        self.seeds[session_id] = {"from_session": from_session,
                                  "carried_nodes": carried_nodes,
                                  "recap": str(args.get("recap") or "")[:RECAP_LIMIT]}
        while len(self.seeds) > MAX_SEEDS:
            self.seeds.pop(next(iter(self.seeds)))
        return {"seeded": True}

    def op_session_recap(self, args: dict[str, Any]) -> dict[str, Any]:
        """The agent's recap for the next conversation: a "Recap" note in its section, and the
        Agent panel is told (a Rebuild waits for it)."""
        text = str(args.get("text") or "").strip()
        if not text:
            raise BoardError("Give the recap text")
        text = text[:RECAP_LIMIT]
        record = self.record_for(args, begin=False)
        record["recap"] = text
        node_name = ""
        note = "pixelRef starts the next conversation with this recap."
        items = [{"kind": "markdown", "markdown": text, "title": "Recap", "summary": "Recap for the next conversation"}]
        try:  # on the agent board, when the conversation has one (Sessions keeps the recap either way)
            if self.locate(record):
                self.ensure_board(record)
                with self.agent_edit("recap"):
                    node_name = self.board.add(record, items)[0]["name"]
            elif record["board"] is not None:
                node_name = self.background.handle(record, "board.add", {"items": items}, False)["created"][0]["name"]
        except BoardError as exc:
            note = f"The recap wasn't put on the board ({exc}); {note}"
        self.session.events.emit(RECAP_EVENT, {"session_id": record["session_id"], "text": text, "node": node_name})
        return {"stored": True, "node": node_name, "note": note}

    def set_active(self, section: str | None, only: str | None = None) -> None:
        """Mark the running conversation's section title (no undo step of its own)."""
        changes = self.board.active_changes(section, only)
        if not changes:
            return
        with self.agent_edit("active conversation", record_undo=False):
            for name, title in changes.items():
                self.session.scene.set_attr(name, "title", title)

    def refresh_marks(self, record: dict[str, Any] | None = None) -> int:
        """Stale and changed-file marks of the conversation's items (no undo step of their own)."""
        record = record if record is not None else self.sessions.get(self.current or "")
        if record is None or not self.board.is_open(record.get("board")):
            return 0
        changes = self.context.wanted_marks(record)
        if not changes:
            return 0
        with self.agent_edit("context marks", record_undo=False):
            return self.context.apply_marks(record, changes)

    def op_session_end(self, args: dict[str, Any]) -> dict[str, Any]:
        session_id = str(args.get("session_id") or args.get("session") or "")
        record = self.sessions.get(session_id)
        if record is None:
            return {"ended": False}
        record["ended"] = time.time()
        if record.get("project_dir"):
            self.last_ended[str(record["project_dir"])] = session_id
        if self.current == session_id:
            self.current = None
        section = self.board.find_section(session_id)
        if section:
            self.set_active(None, only=section)
        self.board.auto_save_if_session_board()
        self.session.events.emit(SESSION_EVENT, {"event": "end", "session": dict(record)})
        return {"ended": True}

    # ---- Board ops -----------------------------------------------------------------------------

    def op_board_open(self, args: dict[str, Any]) -> dict[str, Any]:
        """Show the conversation's agent board, or (``show: "mine"``) the user's own board again."""
        if str(args.get("show") or "agent") == "mine":
            return {"left": self.board.leave_board()}
        session_id = str(args.get("session") or args.get("session_id") or self.current or "")
        record = self.sessions.get(session_id)
        project = args.get("project_dir") or (record["project_dir"] if record else None)
        if not project:
            record = self.record_for(args, begin=False)
            project = record["project_dir"]
            session_id = record["session_id"]
        if record is None:  # an earlier conversation's
            record = {"session_id": session_id or "default", "project_dir": normalize_project(str(project)),
                      "ended": time.time()}
        opened = self.show_agent_board(record)
        record["told_board"] = self.open_board_info(record).get("path")
        return {"board": opened["board"], "board_name": opened["name"], "note": opened["note"],
                "section": record["section"]}

    def op_board_add(self, args: dict[str, Any]) -> dict[str, Any]:
        record = self.record_for(args)
        self.ensure_board(record)
        items = args.get("items")
        count = len(items) if isinstance(items, list) else 0
        with self.agent_edit(f"add {count} item{'s' if count != 1 else ''}"):
            created = self.board.add(record, items, near=args.get("near"), section=args.get("section"),
                                     side=args.get("side"))
        if created and self.busy == 0:
            self.session.events.emit(ACTIVITY_EVENT, {"session_id": record["session_id"],
                                                      "nodes": [c["name"] for c in created]})
        if args.get("compact"):
            return {"ok": True, "created": [c["name"] for c in created]}
        return {"created": created}

    def op_board_link(self, args: dict[str, Any]) -> dict[str, Any]:
        record = self.record_for(args)
        self.ensure_board(record)
        with self.agent_edit("link"):
            return self.board.link(args.get("source"), args.get("target"), str(args.get("label") or ""),
                                   record, args)

    def op_board_group(self, args: dict[str, Any]) -> dict[str, Any]:
        record = self.record_for(args)
        self.ensure_board(record)
        with self.agent_edit("group"):
            return self.board.group(args.get("nodes"), str(args.get("title") or ""), record)

    def op_board_update(self, args: dict[str, Any]) -> dict[str, Any]:
        record = self.record_for(args)
        self.ensure_board(record)
        keys = ("code", "markdown", "text", "summary", "title", "name", *STYLE_UPDATE_KEYS)
        changes = {k: args[k] for k in keys if k in args}
        with self.agent_edit("update"):
            return self.board.update(args.get("node"), changes, record)

    def op_board_remove(self, args: dict[str, Any]) -> dict[str, Any]:
        record = self.record_for(args)
        self.ensure_board(record)
        with self.agent_edit("remove"):
            return self.board.remove(args.get("nodes"), record)

    def op_board_list(self, args: dict[str, Any]) -> dict[str, Any]:
        record = self.record_for(args)
        self.ensure_board(record)
        section = self.board.resolve(args["section"]) if args.get("section") else record.get("section")
        try:
            offset = max(0, int(args.get("offset") or 0))
        except (TypeError, ValueError) as exc:
            raise BoardError("offset is a whole number") from exc
        listing = self.layout.listing(section, args.get("nodes"), zones=bool(args.get("zones")), offset=offset,
                                      limit=None if section else LIST_LIMIT)
        if args.get("compact"):
            return {
                **({"more": listing["more"]} if listing.get("more") else {}),
                "section": listing["section"]["name"],
                "content": listing["section"]["content"],
                "items": [f"{i['name']} ({i['type']})" + (f" — {i['summary']}" if i.get("summary") else "")
                          for i in listing["items"]],
                "links": [f"{l['source']} -> {l['target']}" + (f" ({l['label']})" if l.get("label") else "")
                          for l in listing["links"]],
            }
        return listing

    def op_board_move(self, args: dict[str, Any]) -> dict[str, Any]:
        self.ensure_board(self.record_for(args))
        refs = args.get("nodes") if args.get("nodes") is not None else args.get("node")
        with self.agent_edit("move"):
            return self.layout.move(refs, args)

    def op_board_arrange(self, args: dict[str, Any]) -> dict[str, Any]:
        self.ensure_board(self.record_for(args))
        with self.agent_edit(f"arrange ({args.get('layout') or 'row'})"):
            return self.layout.arrange(args.get("nodes"), args)

    def op_board_backdrop(self, args: dict[str, Any]) -> dict[str, Any]:
        record = self.record_for(args)
        self.ensure_board(record)
        action = str(args.get("action") or "create")
        if action == "create":
            with self.agent_edit("backdrop"):
                return self.layout.backdrop_create(record, args.get("nodes"), args)
        if action == "update":
            with self.agent_edit("change backdrop"):
                return self.layout.backdrop_update(record, args.get("node"), args)
        if action == "remove":
            with self.agent_edit("remove backdrop"):
                return self.layout.dissolve(args.get("node"), record)
        raise BoardError(f"action is create, update or remove, got {action!r}")

    def op_board_ungroup(self, args: dict[str, Any]) -> dict[str, Any]:
        record = self.record_for(args)
        self.ensure_board(record)
        with self.agent_edit("ungroup"):
            return self.layout.dissolve(args.get("node"), record)

    # ---- Batches, commands, status -------------------------------------------------------------

    BATCH_OPS = {"add": "board.add", "update": "board.update", "move": "board.move", "arrange": "board.arrange",
                 "link": "board.link", "group": "board.group", "ungroup": "board.ungroup",
                 "backdrop": "board.backdrop", "remove": "board.remove", "run": "board.run"}

    def op_board_batch(self, args: dict[str, Any]) -> dict[str, Any]:
        """Several edits as one undo step: all of them are made, or (when one fails) none."""
        record = self.record_for(args)
        self.ensure_board(record)
        steps = args.get("operations") if args.get("operations") is not None else args.get("ops")
        if not isinstance(steps, list) or not steps:
            raise BoardError("Give operations: a list of {op: add|update|move|arrange|link|group|ungroup|backdrop|"
                             "remove|run, ...that tool's arguments}")
        if len(steps) > MAX_BATCH:
            raise BoardError(f"At most {MAX_BATCH} operations in one batch")
        results: list[Any] = []
        made: list[list[str]] = []
        common = {k: args[k] for k in ("session", "session_id", "project_dir") if k in args}
        with self.agent_edit(f"{len(steps)} changes"):
            for index, step in enumerate(steps):
                if not isinstance(step, dict) or step.get("op") not in self.BATCH_OPS:
                    raise BoardError(f"Operation {index}: give op, one of {', '.join(self.BATCH_OPS)}; nothing "
                                     "was changed")
                step_args = {k: v for k, v in step.items() if k != "op"}
                try:
                    step_args = substitute(step_args, made)
                    result = self.ops[self.BATCH_OPS[step["op"]]]({**common, **step_args})
                except Exception as exc:
                    raise BoardError(f"Operation {index} ({step['op']}) failed: {exc}. Nothing in the batch was "
                                     "changed.") from exc
                results.append(result)
                made.append(names_in(result))
        created_names = [n for group in made for n in group]
        if created_names:
            self.session.events.emit(ACTIVITY_EVENT, {"session_id": record["session_id"], "nodes": created_names})
        if args.get("compact"):
            return {"ok": True, "count": len(results), "created": created_names}
        return {"results": results}

    PRESENT_PALETTE = ("teal", "blue", "purple", "orange", "green", "yellow")

    def op_board_present(self, args: dict[str, Any]) -> dict[str, Any]:
        """Semantic one-call board presentation: describe topics (title, bullets/markdown, files,
        links_to) and pixelRef handles coordinates, sizing, colours, backdrops, links, and focus."""
        record = self.record_for(args)
        self.ensure_board(record)
        topics = args.get("topics")
        if not isinstance(topics, list) or not topics:
            raise BoardError("Give topics: a list of {title, bullets?, markdown?, files?, color?, links_to?}")
        if len(topics) > 12:
            raise BoardError("At most 12 topics per board_present call")
        section = self.board.resolve(args["section"]) if args.get("section") else record.get("section")

        # Find free start position below existing non-zone content (or top of content area).
        listing = self.layout.listing(section)
        content = listing["section"]["content"]
        zone_names = set(self.context.zones(section).values())
        non_zone = [i["bounds"] for i in listing["items"] if i["name"] not in zone_names and i.get("bounds")]
        start_x = float(content[0]) + 24.0
        start_y = (max(b[1] + b[3] for b in non_zone) + 80.0) if non_zone else (float(content[1]) + 42.0)

        width = float(args.get("width") or 560.0)
        gap_x = 80.0
        backdrops: list[str] = []
        created_all: list[str] = []
        primary_by_title: dict[str, str] = {}
        pending_links: list[tuple[str, Any, str]] = []

        with self.agent_edit(f"present {len(topics)} topic{'s' if len(topics) != 1 else ''}"):
            cursor_x = start_x
            for idx, topic in enumerate(topics):
                if not isinstance(topic, dict):
                    raise BoardError(f"Topic {idx} must be an object")
                title = str(topic.get("title") or f"Topic {idx + 1}").strip()
                color = topic.get("color") or self.PRESENT_PALETTE[idx % len(self.PRESENT_PALETTE)]
                items: list[dict[str, Any]] = []
                md = str(topic.get("markdown") or "").strip()
                bullets = topic.get("bullets") or topic.get("points")
                if not md and isinstance(bullets, list) and bullets:
                    lines = [f"# {title}", ""] + [f"- {str(b).strip()}" for b in bullets if str(b).strip()]
                    md = "\n".join(lines)
                if md:
                    items.append({
                        "kind": "markdown",
                        "title": title,
                        "markdown": md,
                        "summary": str(topic.get("summary") or title),
                        "accent_color": color,
                        "width": width,
                    })
                for fspec in topic.get("files") or ():
                    if isinstance(fspec, str) and fspec.strip():
                        raw = fspec.strip()
                        path_part, s_line, e_line = raw, None, None
                        match = re.match(r"^(.*):(\d+)(?:-(\d+))?$", raw)
                        if match:
                            path_part = match.group(1)
                            s_line = int(match.group(2))
                            e_line = int(match.group(3) or match.group(2))
                        entry: dict[str, Any] = {"kind": "file", "path": path_part, "accent_color": color,
                                                 "width": width, "max_height": 340}
                        if s_line is not None:
                            entry["start_line"] = s_line
                            entry["end_line"] = e_line
                        items.append(entry)
                    elif isinstance(fspec, dict) and fspec.get("path"):
                        items.append({"kind": "file", "accent_color": color, "width": width,
                                      "max_height": 340, **fspec})
                if not items:
                    items.append({"kind": "markdown", "title": title, "markdown": f"# {title}",
                                  "summary": title, "accent_color": color, "width": width})
                made = self.board.add(record, items, section=section)
                names = [m["name"] for m in made]
                created_all.extend(names)
                primary_by_title[title] = names[0]
                self.layout.arrange(names, {"layout": "column", "x": cursor_x, "y": start_y,
                                            "gap": 24, "align": "start"})
                bd = self.layout.backdrop_create(record, names, {
                    "title": title, "color": color, "fill_opacity": 0.1, "padding": 24})
                backdrops.append(bd["name"])
                cursor_x += width + gap_x
                for target_ref in topic.get("links_to") or ():
                    if isinstance(target_ref, str) and target_ref.strip():
                        pending_links.append((names[0], target_ref.strip(), color))
                    elif isinstance(target_ref, dict) and target_ref.get("target"):
                        pending_links.append((names[0], target_ref, color))
            for src, target_ref, color in pending_links:
                if isinstance(target_ref, dict):
                    t_key = str(target_ref["target"]).strip()
                    label = str(target_ref.get("label") or "")
                else:
                    t_key, label = str(target_ref), ""
                dst = primary_by_title.get(t_key) or t_key
                if dst != src and self.board.has_command("connect"):
                    try:
                        self.board.link(src, dst, label, record, {"color": color})
                    except BoardError:
                        pass

        if created_all:
            self.session.events.emit(ACTIVITY_EVENT, {"session_id": record["session_id"], "nodes": backdrops or created_all})
        if args.get("focus", True) and "board.focus" in self.ui_ops and backdrops:
            try:
                self.ui_ops["board.focus"]({"nodes": backdrops})
            except Exception:  # noqa: BLE001
                pass
        return {"ok": True, "backdrops": backdrops, "created": created_all}

    def op_board_run(self, args: dict[str, Any]) -> dict[str, Any]:
        """One allow-listed command on the agent's nodes (or the user's selected ones); anything else it
        would change makes it fail, with nothing changed."""
        record = self.record_for(args)
        self.ensure_board(record)
        command = str(args.get("command") or "")
        if command not in RUN_COMMANDS:
            raise BoardError(f"'{command}' isn't allowed: use one of {', '.join(sorted(RUN_COMMANDS))}")
        if not self.session.commands.exists(command):
            raise BoardError(f"'{command}' isn't available (its plugin is switched off)")
        positional = list(args.get("args") or [])
        keywords = dict(args.get("kwargs") or {})
        if "agent_" in repr((positional, keywords)):
            raise BoardError("The agent_* attributes are pixelRef's own: they can't be set")
        scene = self.session.scene
        for position, keyword in RUN_COMMANDS[command]:
            for value in ([positional[position]] if position < len(positional) else []) + (
                    [keywords[keyword]] if keyword in keywords else []):
                for ref in as_list(value):
                    self.board.editable(ref)
        allowed = {scene.get_node(n).id for n in scene.nodes if scene.get_node(n).attrs.get("agent_item")}
        allowed.update(scene.get_node(n).id for n in self.user_selection() if scene.has(n))
        before = scene_ops.capture(scene)
        with self.agent_edit(command):
            result = self.session.commands.execute(command, *positional, **keywords)
            batch = scene_ops.diff_states(before, scene_ops.capture(scene))
            created = [op["id"] for op in batch if op.get("op") == "create"]
            allowed.update(created)
            for op in batch:
                if op.get("op") == "order":
                    parent = op.get("parent")
                    parent_name = scene.name_of_id(parent) if parent else None
                    if parent is None or parent in allowed or (
                            parent_name and (self.context.is_structural(parent_name) or self.board.free(parent_name))):
                        continue
                    raise BoardError(f"'{command}' would reorder the user's items; nothing was changed")
                if op.get("id") not in allowed:
                    name = scene.name_of_id(op.get("id", ""))
                    if name and self.board.free(name):
                        continue
                    name = name or op.get("name") or op.get("id")
                    raise BoardError(f"'{command}' would change '{name}', which belongs to the user; nothing "
                                     "was changed")
            touched = []
            for node_id in created:
                name = scene.name_of_id(node_id)
                if name:
                    scene.set_attrs(name, {"agent_item": True, "agent_session": record.get("session_id", "")})
                    touched.append(name)
            touched += [n for n in (scene.name_of_id(op.get("id", "")) for op in batch) if n]
            self.layout.after_change(list(dict.fromkeys(touched)))
        return {"command": command, "result": result, "changed": len(batch)}

    def op_board_status(self, args: dict[str, Any]) -> dict[str, Any]:
        """Is pixelRef answering, is the project board open, and what happened to a request."""
        from pixelref import __version__

        status: dict[str, Any] = {"pixelref": __version__, "listening": self.listener is not None,
                                  "sessions": len(self.sessions)}
        session_id = str(args.get("session") or args.get("session_id") or self.current or "")
        record = self.sessions.get(session_id)
        if record is not None:
            board_open = self.locate(record)
            status["open_board"] = self.open_board_info(record)
            status["agent_board"] = record.get("board_name") if record["board"] else "not made yet"
            status["board_open"] = board_open
            if board_open:
                section = self.board.find_section(session_id)
                status["section"] = section
                if section:
                    status["items"] = len(self.layout.walk(section))
        wanted = str(args.get("request") or args.get("check") or "")
        if wanted:
            done = self.requests.get(wanted)
            if done is None:
                status["request"] = {"id": wanted, "state": "unknown",
                                     "note": "pixelRef never got it, or it was more than 200 requests ago: "
                                             "it wasn't applied as far as pixelRef knows"}
            elif done.get("ok"):
                status["request"] = {"id": wanted, "state": "applied", "op": done.get("op")}
            else:
                status["request"] = {"id": wanted, "state": "failed", "op": done.get("op"),
                                     "error": done.get("error"), "note": "nothing was changed"}
        return status

    # ---- Context -------------------------------------------------------------------------------

    def op_context_selection(self, args: dict[str, Any]) -> dict[str, Any]:
        detail = "full" if args.get("detail") == "full" else "brief"
        result = self.board.selection(detail)
        if detail == "brief":
            result["text"] = brief_text(result)
        return result

    def op_context_delta(self, args: dict[str, Any]) -> dict[str, Any]:
        """What changed in the conversation's context since the last prompt (then forgotten), with
        the user's selection when ``selection`` is true: ``{"text", "added", "aside", "changed"}``."""
        record = self.sessions.get(str(args.get("session_id") or args.get("session") or ""))
        selection = ""
        if args.get("selection"):
            picked = self.board.selection("brief")
            if picked.get("count"):
                selection = brief_text(picked)
        if record is None:
            text = self.context.compose([], selection)
            return {"text": text, "added": 0, "aside": 0, "changed": 0}
        on_agent_board = self.locate(record)
        self.sync_ledger(record["session_id"], args.get("transcript_path"))
        self.context.note_prompt(record)
        if args.get("selection"):  # what the user points at is in use
            self.context.mark_used(record, [n for n in self.user_selection() if self.session.scene.has(n)])
        expired = self.context.expired(record)
        if expired:
            with self.agent_edit("expire suggestions"):
                self.context.expire(record, expired)
        result = self.context.delta(record, selection)
        texts = [self.told_board(record)]
        if on_agent_board:
            record["agent_board_told"] = None  # changes made on screen are told; look again once it is left
        else:
            other = self.agent_board_delta(record)
            for key, value in other.items():
                if isinstance(value, int):
                    result[key] = result.get(key, 0) + value
            texts.append(str(other.get("text") or ""))
        result["text"] = "\n".join(t for t in (*texts, result["text"]) if t)
        self.refresh_marks(record)
        return result

    def agent_board_delta(self, record: dict[str, Any]) -> dict[str, Any]:
        """What the user changed in the context areas of the agent board before leaving it (read only
        when its file changed since the last time)."""
        board = record.get("board")
        path = str((board or {}).get("path") or (board or {}).get("file") or "")
        try:
            stamp = Path(path).stat().st_mtime_ns if path else None
            if stamp is None or record.get("agent_board_told") == stamp:
                return {}
            background = self.background.open(record)
            if background is None or not background.board.find_section(record["session_id"]):
                return {}
            result = background.context.delta(background.sessions[record["session_id"]])
            record["agent_board_told"] = Path(path).stat().st_mtime_ns
            return result
        except (OSError, BoardError):
            logger.warning("the agent board's changes couldn't be read", exc_info=True)
            return {}

    def op_context_list(self, args: dict[str, Any]) -> dict[str, Any]:
        record = self.record_for(args, begin=False)
        self.ensure_board(record)
        listing = self.context.listing(record)
        background = None if self.board.is_open(record["board"]) else self.background.open(record)
        if background is not None:  # the agent board's areas too, when it isn't the open board
            other = background.context.listing(background.sessions[record["session_id"]])
            listing["items"] += [{**item, "board": "agent"} for item in other["items"]]
            listing["counts"] = {k: v + other["counts"].get(k, 0) for k, v in listing["counts"].items()}
        return listing

    def op_context_get(self, args: dict[str, Any]) -> dict[str, Any]:
        record = self.record_for(args, begin=False)
        self.ensure_board(record)
        if not args.get("node"):
            raise BoardError("Give the node (its name or id, from context_list)")
        try:
            result = self.context.content(record, args["node"])
        except BoardError:
            background = None if self.board.is_open(record["board"]) else self.background.open(record)
            if background is None:
                raise
            result = background.context.content(background.sessions[record["session_id"]], args["node"])
            record["used"][result["id"]] = int(record.get("prompts") or 0)
            return {**result, "board": "agent"}
        self.context.mark_used(record, [result["name"]])
        self.refresh_marks(record)
        return result

    def op_context_propose(self, args: dict[str, Any]) -> dict[str, Any]:
        record = self.record_for(args, begin=False)
        self.ensure_board(record)
        action = str(args.get("action") or "")
        with self.agent_edit("suggest " + ("adding" if action == "add" else "setting aside")):
            return self.context.propose(record, action, args.get("items"), str(args.get("reason") or ""))

    def read_log(self, session_id: str, reads: list[tuple[str, dict[str, Any], float]]) -> dict[str, Any]:
        """Cards for what the agent read. While another board is open they wait (and are added the
        next time the project board is open). Consecutive read-log updates share one undo step."""
        record = self.sessions.get(session_id)
        if record is None:
            return {"logged": 0}
        pending: list[Any] = record.setdefault("pending_reads", [])
        pending.extend(reads)
        del pending[:-MAX_PENDING_READS]
        if not self.board.is_open(record.get("board")):
            return {"logged": 0, "waiting": len(pending)}
        record["section"] = self.board.find_section(session_id) or record.get("section")
        if not record.get("section"):
            return {"logged": 0, "waiting": len(pending)}
        batch, record["pending_reads"] = list(pending), []
        cards = self.logged_step(lambda: self.context.log_reads(record, batch))
        return {"logged": len(cards)}

    def op_context_status(self, args: dict[str, Any]) -> dict[str, Any]:
        session_id = str(args.get("session_id") or "")
        window = args.get("context_window") if isinstance(args.get("context_window"), dict) else {}
        status = {"session_id": session_id, "context_window": window, "model": args.get("model"),
                  "cost": args.get("cost"), "time": time.time(), "from_statusline": True}
        self.status[session_id] = status
        if session_id in self.sessions:
            self.sync_ledger(session_id, args.get("transcript_path"), emit=False)
        self.emit_status(session_id)
        return {"stored": True}

    # ---- The transcript ------------------------------------------------------------------------

    def sync_ledger(self, session_id: str, path: Any = None, emit: bool = True) -> dict[str, Any]:
        """Read what the conversation's transcript gained since last time and show it on the board
        (:mod:`.activity`); while another board is open the events wait. Shares the read log's
        undo step."""
        record = self.sessions.get(session_id)
        if record is None:
            return {"events": 0}
        if transcript_ok(path):
            record["transcript"] = str(path)
        elif not record.get("transcript"):
            discovered = discover_transcript(session_id)
            if discovered:
                record["transcript"] = discovered
        transcript = record.get("transcript")
        if not transcript:
            return {"events": 0}
        ledger = self.ledgers.setdefault(session_id, Ledger())
        prev_sig = (ledger.total(), ledger.total_output_tokens)
        events = ledger.sync(transcript)
        pending: list[dict[str, Any]] = record.setdefault("pending_events", [])
        pending.extend(events)
        del pending[:-MAX_PENDING_EVENTS]
        shown: dict[str, int] = {}
        if self.board.is_open(record.get("board")):
            record["section"] = self.board.find_section(session_id) or record.get("section")
            if record.get("section") and self.session.scene.has(record["section"]):
                batch, record["pending_events"] = list(pending), []
                try:
                    shown = self.logged_step(lambda: self.activity.apply(record, batch)) or {}
                except Exception:  # noqa: BLE001  (never let a board-card error silence status updates)
                    logger.exception("applying transcript events for %s failed", session_id)
        if emit and (events or (ledger.total(), ledger.total_output_tokens) != prev_sig):
            self.emit_status(session_id)
        return {"events": len(events), **shown}

    def sync_ledgers(self) -> None:
        """The running conversations' transcripts (a timer in the app, between hook calls)."""
        for session_id, record in list(self.sessions.items()):
            if not record.get("ended"):
                self.sync_ledger(session_id)

    def logged_step(self, fn: Callable[[], Any]) -> Any:
        """Run ``fn`` as the agent's read-log edit: consecutive ones share one undo step."""
        undo = self.session.undo
        scene = self.session.scene
        joined = (self._read_mark is not None and undo.override is None and not undo.can_redo()
                  and self._read_mark == (id(scene), scene.revision, len(undo.stack), undo.undo_label()))
        with self.agent_edit("read log", record_undo=not joined):
            result = fn()
        self._read_mark = (id(scene), scene.revision, len(undo.stack), undo.undo_label()) \
            if undo.undo_label() == READ_LOG_LABEL else None
        return result

    def ledger_info(self, session_id: str) -> dict[str, Any] | None:
        """What fills the conversation's context window, for the Agent panel's bar."""
        ledger = self.ledgers.get(session_id)
        if ledger is None or not ledger.total():
            return None
        record = self.sessions.get(session_id)
        aside = 0
        if record is not None and self.board.is_open(record.get("board")):
            aside = int(self.activity.live_totals(record).get("aside", 0) * ledger.scale())
        info: dict[str, Any] = {
            "total": ledger.total(), "breakdown": ledger.breakdown(), "labels": dict(CATEGORY_LABELS),
            "fresh": ledger.first_baseline or 0, "aside": aside, "compactions": len(ledger.compactions),
            "calls": ledger.calls, "turns": ledger.turns, "output_tokens": ledger.total_output_tokens,
            "cache": ledger.cache_info(),
        }
        if ledger.first_prompt:
            info["title"] = ledger.first_prompt
        return info

    def emit_status(self, session_id: str) -> None:
        status = dict(self.status.get(session_id) or {"session_id": session_id, "context_window": {},
                                                       "time": time.time()})
        info = self.ledger_info(session_id)
        if info is not None:
            status["ledger"] = info
            ledger = self.ledgers.get(session_id)
            window = dict(status.get("context_window") or {})
            from_statusline = bool(status.get("from_statusline")) or window.get("used_percentage") is not None
            if ledger is not None and (not from_statusline or not window.get("context_window_size")):
                window["context_window_size"] = infer_context_window(ledger.model)
                window["total_input_tokens"] = ledger.total()
                if ledger.total_output_tokens:
                    window["total_output_tokens"] = ledger.total_output_tokens
                status["context_window"] = window
            if ledger is not None and ledger.model and (not from_statusline or not status.get("model")):
                status["model"] = ledger.model
        status["time"] = time.time()
        self.status[session_id] = status
        self.session.events.emit(STATUS_EVENT, dict(status))


def discover_transcript(session_id: str) -> str | None:
    """Locate a backend transcript (e.g. Antigravity's ``transcript.jsonl``) by session id."""
    import os

    if not session_id or "/" in session_id or "\\" in session_id:
        return None
    base = os.environ.get("ANTIGRAVITY_CONFIG_DIR") or str(Path.home() / ".gemini" / "antigravity-cli")
    agy = Path(base).expanduser() / "brain" / session_id / ".system_generated" / "logs" / "transcript.jsonl"
    return str(agy) if agy.is_file() else None


def transcript_ok(path: Any) -> bool:
    """A Claude Code transcript we may read: a ``.jsonl`` file."""
    if not path or not isinstance(path, str):
        return False
    candidate = Path(path)
    return candidate.suffix == ".jsonl" and candidate.is_file()


def substitute(value: Any, made: list[list[str]]) -> Any:
    """``"$2"`` (the first node operation 2 made) and ``"$2.1"`` (its second) become node names."""
    if isinstance(value, str):
        match = REF.match(value)
        if not match:
            return value
        index, which = int(match.group(1)), int(match.group(2) or 0)
        if index >= len(made):
            raise BoardError(f"{value}: operation {index} hasn't run yet (operations count from 0)")
        if which >= len(made[index]):
            raise BoardError(f"{value}: operation {index} made {len(made[index])} node(s)")
        return made[index][which]
    if isinstance(value, list):
        return [substitute(v, made) for v in value]
    if isinstance(value, dict):
        return {k: substitute(v, made) for k, v in value.items()}
    return value


def names_in(result: Any) -> list[str]:
    """The nodes an operation made (or the one it changed), for ``$n`` references."""
    if not isinstance(result, dict):
        return []
    if isinstance(result.get("created"), list):
        return [c["name"] for c in result["created"] if isinstance(c, dict) and c.get("name")]
    if result.get("name"):
        return [str(result["name"])]
    return []
