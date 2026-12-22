"""What the bridge does with Claude Code's hook events (``python -m pixelref agent-hook <event>``).

The latest few events of each kind are kept per conversation (``bridge.sessions[id]["hooks"]``).
``post_tool_use`` reads what the conversation's transcript gained (``transcript_path``, see
:mod:`.ledger` and :mod:`.activity`): every tool's calls and real sizes. Without a transcript it builds
the "Agent read" cards from the file, search or page in ``tool_input`` (see
:meth:`.context.ContextOps.log_reads`). After the agent's own edits (Edit, Write…) it notes the file's
new time at once, so the next prompt doesn't report the agent's change back to it.
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Any

from .context import WRITE_TOOLS

if TYPE_CHECKING:
    from .bridge import Bridge


def transcript_ok(path: Any) -> bool:
    from .bridge import transcript_ok as ok

    return ok(path)

KEEP = 200  # events of each kind kept per conversation

# What identifies the thing a tool read, by tool (Claude Code's tool_input fields).
READ_KEYS = {"Read": ("file_path",), "Grep": ("pattern", "path"), "Glob": ("pattern", "path"),
             "WebFetch": ("url",), "WebSearch": ("query",)}


def _normalize_read_tool(tool: str, tool_input: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """Map Antigravity's read/search tool names onto the canonical read-log schema."""
    if tool == "read_file":
        path = tool_input.get("Path") or tool_input.get("path") or tool_input.get("file_path")
        mapped: dict[str, Any] = {}
        if path:
            mapped["file_path"] = path
        start = tool_input.get("StartLine")
        end = tool_input.get("EndLine")
        if start is not None:
            mapped["offset"] = start
        if start is not None and end is not None:
            try:
                mapped["limit"] = max(1, int(end) - int(start) + 1)
            except (TypeError, ValueError):
                pass
        return "Read", mapped
    if tool == "search_web":
        return "WebSearch", {"query": tool_input["query"]} if "query" in tool_input else {}
    return tool, tool_input


def _record(bridge: "Bridge", kind: str, entry: dict[str, Any], session_id: str) -> int:
    record = bridge.sessions.get(session_id)
    if record is None:
        return 0
    events = record.setdefault("hooks", {}).setdefault(kind, [])
    events.append({"time": time.time(), **entry})
    del events[:-KEEP]
    return len(events)


def post_tool_use(bridge: "Bridge", args: dict[str, Any]) -> dict[str, Any]:
    """The agent used a reading tool (Read, Grep, Glob, WebFetch, WebSearch): an "Agent read" card.
    After a writing tool (Edit, Write, MultiEdit, NotebookEdit) the file's time is noted."""
    tool = str(args.get("tool_name") or "")
    tool_input = args.get("tool_input") if isinstance(args.get("tool_input"), dict) else {}
    session_id = str(args.get("session_id") or "")
    record = bridge.sessions.get(session_id)
    if tool in WRITE_TOOLS and record is not None:
        bridge.context.note_write(record, tool_input)  # at once: the next file check mustn't report it
    if tool in ("read_file", "search_web"):
        mapped_tool, mapped_input = _normalize_read_tool(tool, tool_input)
        keys = READ_KEYS.get(mapped_tool, ())
        target = {key: mapped_input[key] for key in (*keys, "offset", "limit") if key in mapped_input}
        count = _record(bridge, "post_tool_use", {"tool": mapped_tool, "input": target}, session_id)
        if not count or not keys or not target:
            return {"recorded": bool(count)}
        result = bridge.read_log(session_id, [(mapped_tool, target, time.time())])
        return {"recorded": True, **result}
    if record is not None and transcript_ok(args.get("transcript_path")):
        _record(bridge, "post_tool_use", {"tool": tool}, session_id)
        return {"recorded": True, **bridge.sync_ledger(session_id, args.get("transcript_path"))}
    if tool in WRITE_TOOLS:
        return {"recorded": record is not None}
    keys = READ_KEYS.get(tool, ())
    target = {key: tool_input[key] for key in (*keys, "offset", "limit") if key in tool_input}
    count = _record(bridge, "post_tool_use", {"tool": tool, "input": target}, session_id)
    if not count or not keys:
        return {"recorded": bool(count)}
    result = bridge.read_log(session_id, [(tool, target, time.time())])
    return {"recorded": True, **result}


def pre_compact(bridge: "Bridge", args: dict[str, Any]) -> dict[str, Any]:
    """Claude Code is about to compact the conversation: ``instructions`` for its summary, built from
    the board (keep the "You added" items and recent decisions, drop what was set aside)."""
    session_id = str(args.get("session_id") or "")
    bridge.sync_ledger(session_id, args.get("transcript_path"))
    count = _record(bridge, "pre_compact", {"trigger": str(args.get("trigger") or args.get("matcher") or "")},
                    session_id)
    record = bridge.sessions.get(session_id)
    instructions = ""
    if record is not None:
        other = None
        if not bridge.locate(record):
            background = bridge.background.open(record)
            if background is not None:
                other = background.context.compaction_items(background.sessions[session_id])
        instructions = bridge.context.compaction_text(record, other)
    return {"recorded": bool(count), "instructions": instructions}


def session_end(bridge: "Bridge", args: dict[str, Any]) -> dict[str, Any]:
    """The conversation ended (``reason``: clear, logout, exit…)."""
    session_id = str(args.get("session_id") or "")
    bridge.sync_ledger(session_id, args.get("transcript_path"))
    count = _record(bridge, "session_end", {"reason": str(args.get("reason") or "")}, session_id)
    bridge.op_session_end({"session_id": session_id})
    return {"recorded": bool(count)}
