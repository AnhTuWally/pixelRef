"""Agent Board bridge: a Claude Code conversation started from pixelRef works on a board for its project.

The running pixelRef listens on a local socket only this user can reach (token-protected, see
:mod:`.protocol`). pixelRef's MCP server (``python -m pixelref mcp --agent-socket …``) and the hook
commands (``python -m pixelref agent-hook …``) that pixelRef attaches to ``claude`` (see
:mod:`.launch`) talk to it, so the agent can:

* put files (code with a line range), code, Markdown, notes, images and links on the project's board,
  in a section for its conversation (``board.add``), and link, group, update or remove them;
* frame what it is talking about (``board.focus``) and look at the board (``board.snapshot``);
* see what the user has selected (``context.selection``; also sent along with each prompt);
* see the conversation's **context** (:mod:`.context`): the "You added", "Agent read" and "Set aside"
  zones at the top of its section (``context.list`` / ``context.get``); what the agent reads is logged
  there as small cards, and each prompt carries only what changed (``context.delta``);
* start a fresh conversation that carries the "You added" items over, with a recap the agent wrote
  (``session.seed``, ``session.recap``), resume an older one from its section, and propose items to
  add or set aside (``context.propose``), which the user accepts or dismisses.

**Your board stays open.** The tools work on whatever board you have open. A conversation also has an
**agent board** of its own (plans, ideas, what it read), made when first needed, kept in pixelRef's
app data and shown only when you ask; it never appears among your files.
Items the agent made carry ``agent_item`` and a small badge; when you
move or edit one it becomes yours (the badge goes), and the agent can then change it only while you
have it selected; on your own boards it may change anything that isn't
locked. Each agent change is one undo step named "Agent: …".

Switch it on in *Window → Plugins…* (the Agent panel plugin needs it). ``pxcmd.agent_bridge.status()``
says whether it is listening and which conversations it knows.
"""

from __future__ import annotations

from typing import Any

from pixelref.plugin_api import Attr

from .board import BoardError
from .bridge import Bridge

ATTRS = (
    Attr("agent_item", "bool", False, group="Agent", label="Made by the agent", omit_default=True, transfer="never",
         doc="The agent made this item and may still change it; editing it makes it yours"),
    Attr("agent_source", "string", "", group="Agent", label="Source", omit_default=True, transfer="never",
         doc="Where the item came from: a file (path:start-end) or a web address"),
    Attr("agent_summary", "text", "", group="Agent", label="Summary", omit_default=True, transfer="never",
         doc="A short summary the agent reads instead of the whole item"),
    Attr("agent_session", "string", "", hidden=True, omit_default=True, transfer="never",
         doc="The conversation (Claude Code session id) that made the item or owns the section"),
    Attr("agent_section", "bool", False, hidden=True, omit_default=True, transfer="never",
         doc="This backdrop is a conversation's section on the project board"),
    Attr("agent_context", "enum", "none",
         choices=("none", "added", "read", "changed", "aside", "suggested", "decision", "idea"),
         hidden=True, omit_default=True, transfer="never",
         doc="Its place in the agent's context: added, read, changed, set aside, suggested, decision, or idea"),
    Attr("agent_size", "int", 0, hidden=True, omit_default=True, transfer="never",
         doc="Rough size in tokens, when sent to the agent"),
    Attr("agent_last_used", "int", 0, hidden=True, omit_default=True, transfer="never",
         doc="When the agent last used it (unix time)"),
    Attr("agent_stale", "bool", False, hidden=True, omit_default=True, transfer="never",
         doc="The agent hasn't used this context item for a while (shown dimmed)"),
    Attr("agent_changed", "bool", False, hidden=True, omit_default=True, transfer="never",
         doc="Its file changed on disk since the agent read it"),
    Attr("agent_suggest_add", "bool", False, hidden=True, omit_default=True, transfer="never",
         doc="The agent suggests adding this item to its context"),
    Attr("agent_suggest_aside", "bool", False, hidden=True, omit_default=True, transfer="never",
         doc="The agent suggests setting this item aside"),
    Attr("agent_zone", "enum", "none", choices=("none", "added", "read", "changed", "aside", "decision", "idea"),
         hidden=True, omit_default=True, transfer="never", doc="This backdrop is a conversation's context zone"),
    Attr("agent_feedback", "enum", "none", choices=("none", "pending", "sent", "resolved"), hidden=True,
         omit_default=True, transfer="never",
         doc="Status of an anchored feedback note linked to a card on the board"),
    Attr("agent_reads", "int", 0, hidden=True, omit_default=True, transfer="never",
         doc="How often the agent read what this card stands for"),
    Attr("agent_read_key", "string", "", hidden=True, omit_default=True, transfer="never",
         doc="What this \"Agent read\" card stands for (a file, search or web address)"),
    Attr("agent_live", "int", 0, hidden=True, omit_default=True, transfer="never",
         doc="Tokens this item put in the conversation's context window, as its transcript shows (0 after a compaction)"),
    Attr("agent_diff", "text", "", hidden=True, omit_default=True, transfer="never",
         doc="An \"Agent changed\" card's changes to its file (unified diff hunks, the latest last)"),
    Attr("agent_edited", "bool", False, hidden=True, omit_default=True, transfer="never",
         doc="The agent also edited the file this \"Agent read\" card stands for"),
    Attr("agent_label", "string", "", hidden=True, omit_default=True, transfer="never",
         doc="A context list row's name column (a file name, a search, a subagent…)"),
    Attr("agent_where", "string", "", hidden=True, omit_default=True, transfer="never",
         doc="A context list row's second column (its folder and lines, or what it searched)"),
    Attr("agent_kind", "string", "", hidden=True, omit_default=True, transfer="never",
         doc="What a context list row is: read, change, agent, marker or more"),
    Attr("agent_compacted", "bool", False, hidden=True, omit_default=True, transfer="never",
         doc="What this row stands for left the window when Claude Code compacted the conversation"),
    Attr("agent_expanded", "bool", False, hidden=True, omit_default=True, transfer="never",
         doc="A context list zone shows all its rows, not only the biggest"),
    Attr("agent_ledger_time", "float", 0.0, hidden=True, omit_default=True, transfer="never",
         doc="A section's transcript is shown up to this time (so resuming doesn't log a call twice)"),
    Attr("agent_retired", "text", "", hidden=True, omit_default=True, transfer="never",
         doc="A section's deleted node names (one per line): never given to a new node of the agent's"),
    Attr("agent_route", "bool", False, hidden=True, omit_default=True, transfer="never",
         doc="The agent's link is routed around the cards in its way (again when its ends move)"),
    Attr("agent_padding", "float", 24.0, hidden=True, omit_default=True, transfer="never",
         doc="Space between an agent backdrop's edge and its contents"),
    Attr("agent_fit", "bool", True, hidden=True, omit_default=True, transfer="never",
         doc="The agent's backdrop fits its contents after each of the agent's changes"),
)


class AgentCopyRules:
    """Duplicate and Copy/Paste (``scene.copy_rules``): a copy is the user's, not the agent's, and
    never a conversation's section or zone. A copy dropped in a zone takes the zone's state again."""

    def prepare(self, _session: Any, _node: Any, attrs: dict[str, Any], _ids: set[str]) -> None:
        for key in ("agent_item", "agent_section", "agent_zone", "agent_session", "agent_context",
                    "agent_read_key", "agent_reads", "agent_stale", "agent_changed", "agent_suggest_add",
                    "agent_suggest_aside", "agent_retired", "agent_route", "agent_live", "agent_edited",
                    "agent_ledger_time", "agent_kind", "agent_compacted", "agent_expanded", "agent_feedback"):
            attrs.pop(key, None)


def activate(ctx: Any) -> None:
    session = ctx.session
    ctx.extend_node_type("node", ATTRS)
    bridge = Bridge(session, ctx.settings)
    ctx.provide_service("agent_bridge", bridge)
    ctx.track(bridge.background.close)
    ctx.track(session.commands.on_before(bridge.before_command))
    ctx.track(session.commands.on_tidy(bridge.tidy))
    ctx.on("document.replaced", bridge.reset_tracker)
    ctx.contribute("scene.copy_rules", AgentCopyRules())

    def context_command(state: str) -> Any:
        def run(nodes: Any = None) -> list[str]:
            names = list(nodes) if isinstance(nodes, (list, tuple)) else [nodes] if nodes else session.selection.names
            if not names:
                raise BoardError("Select the items first")
            return bridge.context.set_state(names, state)
        return run

    add = context_command("added")
    add.__doc__ = "Add the selected items to the agent's context (the agent gets a short summary with your next message)."
    decision = context_command("decision")
    decision.__doc__ = "Mark the selected items as settled decisions (sent to the agent and carried across sessions)."
    idea = context_command("idea")
    idea.__doc__ = "Park the selected items as ideas (carried across sessions as memory without using prompt tokens)."
    aside = context_command("aside")
    aside.__doc__ = "Set the selected items aside: the agent is told not to rely on them any more."
    remove = context_command("none")
    remove.__doc__ = "Take the selected items out of the agent's context (neither added nor set aside)."
    ctx.command("context_add", add, label="Add to agent context")
    ctx.command("context_decision", decision, label="Mark as decision")
    ctx.command("context_idea", idea, label="Park as idea")
    ctx.command("context_aside", aside, label="Set aside from agent context")
    ctx.command("context_remove", remove, label="Remove from agent context")

    def clear_ideas(keep: int = 0, session_id: str = "") -> list[str]:
        """Clear old ideas from the Ideas zone (optionally keeping the newest ``keep`` items)."""
        record = bridge.sessions.get(session_id or bridge.current or "")
        if record is not None:
            bridge.locate(record)
        section = (record or {}).get("section")
        if not section:
            sections = bridge.board.sections()
            section = sections[0] if sections else None
        return bridge.context.clear_ideas(section, keep=int(keep))

    def add_feedback(target: Any = None, text: str = "") -> dict[str, Any]:
        """Create an anchored feedback note linked to the selected card."""
        chosen = target or (session.selection.names[0] if session.selection.names else None)
        if not chosen:
            raise BoardError("Select a card first")
        result = bridge.context.add_feedback_note(chosen, text=text)
        if result.get("note") and session.scene.has(result["note"]):
            session.selection.set([result["note"]])
        return result

    def resolve_feedback(nodes: Any = None) -> list[str]:
        """Mark the selected anchored feedback notes as resolved."""
        names = list(nodes) if isinstance(nodes, (list, tuple)) else [nodes] if nodes else session.selection.names
        resolved = bridge.context.resolve_feedback(names)
        if not resolved:
            raise BoardError("Select a feedback note first")
        return resolved

    ctx.command("clear_ideas", clear_ideas, label="Clear old ideas")
    ctx.command("add_feedback", add_feedback, label="Add feedback note")
    ctx.command("resolve_feedback", resolve_feedback, label="Resolve feedback")

    def context(session_id: str = "") -> dict[str, Any]:
        """The conversation's context items (the latest conversation by default) and their counts."""
        record = bridge.sessions.get(session_id or bridge.current or "")
        return bridge.context.listing(record) if record else {"items": [], "counts": bridge.context.counts(None)}

    ctx.command("context", context, undoable=False, echo=False)

    def aside_stale(session_id: str = "") -> list[str]:
        """Set aside every context item the agent hasn't used for a while (one undo step)."""
        record = bridge.sessions.get(session_id or bridge.current or "")
        names = bridge.context.stale_names(record)
        if not names:
            return []
        return bridge.context.set_state(names, "aside")

    ctx.command("context_aside_stale", aside_stale, label="Set aside stale agent context")

    def suggestion_command(accept: bool) -> Any:
        def run(nodes: Any = None) -> list[str]:
            names = list(nodes) if isinstance(nodes, (list, tuple)) else [nodes] if nodes else session.selection.names
            decided = bridge.context.decide(names, accept)
            if not decided:
                raise BoardError("Select an item the agent suggested first")
            return decided
        return run

    accept = suggestion_command(True)
    accept.__doc__ = "Accept the agent's suggestion on the selected items (add them, or set them aside)."
    dismiss = suggestion_command(False)
    dismiss.__doc__ = "Dismiss the agent's suggestion on the selected items."
    ctx.command("suggestion_accept", accept, label="Accept agent suggestion")
    ctx.command("suggestion_dismiss", dismiss, label="Dismiss agent suggestion")

    def selected(nodes: Any) -> list[str]:
        names = list(nodes) if isinstance(nodes, (list, tuple)) else [nodes] if nodes else session.selection.names
        if not names:
            raise BoardError("Select the items first")
        return names

    def expand(nodes: Any = None) -> list[str]:
        """Show the selected "Agent read" or "Agent changed" cards in full, as cards of their own in the
        conversation's section: the lines the agent read, or the agent's changes as a diff."""
        made = bridge.activity.expand(selected(nodes))
        if not made:
            raise BoardError("Select a card for a file the agent read or changed")
        return made

    def reread(nodes: Any = None) -> list[str]:
        """Ask the agent, with your next message, to read the selected cards' files again."""
        asked = bridge.activity.reread(selected(nodes))
        if not asked:
            raise BoardError("Select a card for a file in the agent's context")
        return asked

    def related(nodes: Any = None) -> list[str]:
        """Select the items on the board that come from the same files as the selected cards."""
        found = bridge.activity.related(selected(nodes))
        if found:
            session.selection.set(found)
        return found

    def rows(nodes: Any = None, expanded: Any = None) -> list[str]:
        """Show every row of the selected "Agent read" / "Agent changed" lists (or of the lists the
        selected rows are in), or only the biggest again. ``expanded``: True, False, or None to switch."""
        zones = []
        for name in selected(nodes):
            zone = name if bridge.context.zone_state(name) else bridge.context.zone_of(name)
            if zone and zone not in zones:
                zones.append(zone)
        done = bridge.context.toggle_rows(zones, None if expanded is None else bool(expanded))
        if not done:
            raise BoardError("Select an \"Agent read\" or \"Agent changed\" list, or a row in one")
        return done

    ctx.command("context_rows", rows, label="Show all or fewer agent context rows")
    ctx.command("context_expand", expand, label="Expand agent context card")
    ctx.command("context_reread", reread, label="Ask the agent to read again", undoable=False)
    ctx.command("context_related", related, label="Select cards from the same file", undoable=False, echo=False)

    def _current_board_meta() -> tuple[str, str, str]:
        meta = bridge.board.meta()
        if not (meta.get("session_id") or meta.get("project_dir")):
            raise BoardError("Open the agent board first: this is a board of your own")
        sid = str(meta.get("session_id") or bridge.current or "")
        record = bridge.sessions.get(sid) or {}
        project = str(meta.get("project_dir") or record.get("project_dir") or "")
        name = str(record.get("name") or "")
        if not project:
            raise BoardError("Open an agent session board first")
        return sid, project, name

    def save_to_project(path: str = "") -> dict[str, Any]:
        """Promote the open session board to a project file (so it can be kept or tracked in git)."""
        from pathlib import Path
        from .board import safe_session_stem

        sid, project, name = _current_board_meta()
        if path:
            dest = Path(path).expanduser()
            if not dest.is_absolute():
                dest = Path(project) / dest
        else:
            stem = safe_session_stem(name or sid or "session")
            dest = Path(project) / ".pixelref" / "boards" / f"{stem}.pxref"
        return bridge.board.save_to_project(sid, project, dest)

    def add_to_library(title: str = "") -> dict[str, Any]:
        """Promote the open session board into the user's Board Library."""
        from .board import board_name

        sid, project, name = _current_board_meta()
        return bridge.board.add_to_library(sid, project, title=title or board_name(project, name))

    def show_board(session_id: str = "", project_dir: str = "") -> bool:
        """Show the agent board of the running (or given) conversation; from an agent board, go back to
        your own board. True when the agent board is now the open one."""
        if not session_id and bridge.board.viewing_agent_board():
            bridge.board.leave_board()
            return bridge.board.viewing_agent_board()
        bridge.op_board_open({k: v for k, v in (("session", session_id), ("project_dir", project_dir)) if v})
        return True

    def status() -> dict[str, Any]:
        """Whether the bridge is listening, its socket, and the conversations it knows."""
        listener = bridge.listener
        return {"listening": listener is not None, "socket": getattr(listener, "address", None),
                "current": bridge.current,
                "sessions": [{k: r.get(k) for k in ("session_id", "name", "project_dir", "board_name", "section")}
                             for r in bridge.sessions.values()]}

    ctx.command("save_to_project", save_to_project, label="Save session board to project", undoable=False)
    ctx.command("add_to_library", add_to_library, label="Add session board to library", undoable=False)
    ctx.command("show_board", show_board, label="Show the agent board or go back", undoable=False, echo=False)
    ctx.command("status", status, undoable=False, echo=False)


def activate_ui(ui: Any) -> None:
    from .ui import activate_agent_bridge_ui

    activate_agent_bridge_ui(ui)
