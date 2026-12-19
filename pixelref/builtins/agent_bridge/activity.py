"""What the agent did, from its transcript (:mod:`.ledger`), shown on the board.

:meth:`ActivityOps.apply` takes the ledger's events for a conversation and updates its section:

* **Agent read**: a card for each file, search, web page or MCP lookup, whatever tool did it (the
  shell's ``cat``, ``sed -n``, ``grep``… included, see :func:`.ledger.bash_reads`), with the tokens
  it really put in the context window (``agent_live``). A subagent gets a card of its own there
  (its answer is what entered the conversation), listing what the subagent read.
* **Agent changed**: a card for each file the agent edited, holding its changes as unified diff
  hunks (``agent_diff``); the read card of the same file says "edited".
* **Plan** and **Tasks**: the plan the agent wrote in plan mode, and its todo list, as Markdown cards
  in the section, updated in place.
* **Compactions**: a marker card in the read zone; every card's tokens drop to zero ("compacted").

The zones' titles show the tokens their cards hold (*Set aside* says what is still in the
conversation, which only a compaction or a new session frees).

Runs headless, inside one of the bridge's agent edits.
"""

from __future__ import annotations

import difflib
import re
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .board import display_path
from .context import (BOARD_TOOL_PREFIX, CARD_WIDTH, STATES, ZONES, clip, diff_counts, file_where, is_harness,
                      kilo, resolve_path, split_source)
from .ledger import AGENT_TOOLS, EDIT_TOOLS, READ_TOOLS, bash_reads, tokens

if TYPE_CHECKING:
    from .bridge import Bridge

AGENT_BORDER = [170, 130, 220]
MARKER_BORDER = [120, 120, 128]
MAX_HUNKS = 12          # hunks kept per "Agent changed" card (the latest)
DIFF_CHARS = 12_000     # characters of diff kept per card
NEW_FILE_LINES = 40     # lines of a new file shown as its diff
MAX_SUB_READS = 40      # reads listed per subagent
PLAN_KEY, TODO_KEY = "plan", "todos"


def hunk_header(hunk: dict[str, Any]) -> str:
    return (f"@@ -{hunk.get('oldStart', 0)},{hunk.get('oldLines', 0)} "
            f"+{hunk.get('newStart', 0)},{hunk.get('newLines', 0)} @@")


def edit_hunks(name: str, tool_input: dict[str, Any], meta: dict[str, Any]) -> tuple[list[str], tuple[int, int] | None]:
    """The unified diff hunks of an edit, and the new lines' range of the last one (when known)."""
    patch = meta.get("structuredPatch")
    if isinstance(patch, list) and patch:
        hunks = ["\n".join([hunk_header(h), *[str(line) for line in h.get("lines") or []]]) for h in patch]
        last = patch[-1]
        start = int(last.get("newStart") or 1)
        return hunks, (start, start + max(0, int(last.get("newLines") or 1) - 1))
    content = meta.get("content") if meta.get("type") == "create" else None
    if content is None and name == "Write":
        content = tool_input.get("content")
    if isinstance(content, str):
        lines = content.splitlines()
        body = [f"+{line}" for line in lines[:NEW_FILE_LINES]]
        if len(lines) > NEW_FILE_LINES:
            body.append(f"+… {len(lines) - NEW_FILE_LINES} more lines")
        return ["\n".join([f"@@ new file, {len(lines)} lines @@", *body])], (1, max(1, len(lines)))
    pairs: list[tuple[str, str]] = []
    if isinstance(tool_input.get("edits"), list):  # MultiEdit
        pairs = [(str(e.get("old_string") or ""), str(e.get("new_string") or ""))
                 for e in tool_input["edits"] if isinstance(e, dict)]
    elif "old_string" in tool_input or "new_string" in tool_input:
        pairs = [(str(tool_input.get("old_string") or ""), str(tool_input.get("new_string") or ""))]
    elif name == "NotebookEdit":
        pairs = [("", str(tool_input.get("new_source") or ""))]
    hunks = []
    for old, new in pairs:
        diff = list(difflib.unified_diff(old.splitlines(), new.splitlines(), lineterm="", n=1))[2:]
        if diff:
            hunks.append("\n".join(diff))
    return hunks, None


def split_hunks(diff: str) -> list[str]:
    hunks: list[str] = []
    for line in diff.splitlines():
        if line.startswith("@@") or not hunks:
            hunks.append(line)
        else:
            hunks[-1] += "\n" + line
    return [h for h in hunks if h.strip()]


class ActivityOps:
    def __init__(self, bridge: "Bridge") -> None:
        self.bridge = bridge
        self.session = bridge.session

    @property
    def scene(self) -> Any:
        return self.session.scene

    @property
    def board(self) -> Any:
        return self.bridge.board

    @property
    def context(self) -> Any:
        return self.bridge.context

    def run(self, command: str, *args: Any, **kwargs: Any) -> Any:
        return self.session.commands.execute(command, *args, **kwargs)

    # ---- Events --------------------------------------------------------------------------------

    def apply(self, record: dict[str, Any], events: list[dict[str, Any]]) -> dict[str, int]:
        """Show the ledger's events in the conversation's section; returns counts of what changed."""
        section = record.get("section")
        if not section or not self.scene.has(section):
            return {}
        zones = self.context.ensure_zones(section)
        project = str(record.get("project_dir") or "")
        node = self.scene.get_node(section)
        mark = float(node.attrs.get("agent_ledger_time") or 0.0)
        latest = mark
        seen: set[str] = record.setdefault("seen_calls", set())
        reads: list[tuple[str, dict[str, Any], float, dict[str, Any]]] = []
        counts = {"reads": 0, "changes": 0, "agents": 0, "plans": 0, "compactions": 0}
        changed_zone = False

        def flush() -> None:
            if reads:
                counts["reads"] += len(self.context.log_reads(record, list(reads)))
                reads.clear()

        for event in events:
            when = float(event.get("time") or 0.0)
            logged = float(event.get("logged") or when)
            event_id = str(event.get("id") or "")
            if logged and logged < mark:
                continue  # shown before (a resumed conversation's transcript is read again)
            if event["kind"] == "call":
                if event_id in seen:
                    continue
                seen.add(event_id)
            latest = max(latest, logged)
            kind = event["kind"]
            if kind == "compact":
                flush()
                self.compacted(record, zones["read"], event)
                counts["compactions"] += 1
            elif kind == "agent_start":
                if not event.get("agent"):
                    self.subagent(record, zones["read"], event_id, start=event)
                    counts["agents"] += 1
            elif kind == "call":
                name = str(event.get("name") or "")
                tool_input = event.get("input") if isinstance(event.get("input"), dict) else {}
                if event.get("agent"):
                    self.subagent_call(record, zones["read"], event)
                    continue
                live = tokens(int(event.get("result_chars") or 0) + int(event.get("input_chars") or 0))
                if name in EDIT_TOOLS:
                    if self.change(record, zones["changed"], event, live):
                        counts["changes"] += 1
                        changed_zone = True
                elif name in AGENT_TOOLS:
                    self.subagent(record, zones["read"], event_id, done=event, live=live)
                elif name == "ExitPlanMode":
                    plan = str(tool_input.get("plan") or "").strip()
                    if plan:
                        self.keyed_markdown(record, PLAN_KEY, "Plan", plan, "The agent's plan (from plan mode)",
                                            "purple")
                        counts["plans"] += 1
                elif name == "TodoWrite":
                    if self.todos(record, tool_input.get("todos")):
                        counts["plans"] += 1
                elif name.startswith(BOARD_TOOL_PREFIX):
                    self.board_call(record, name, tool_input, live)
                else:
                    targets = self.targets(name, tool_input, str(event.get("cwd") or project))
                    share = live // max(1, len(targets))
                    for tool, target_input in targets:
                        reads.append((tool, target_input, when or time.time(), {"tokens": share}))
        flush()
        if changed_zone:
            self.context.trim(zones["changed"])
            self.context.arrange(zones["changed"])
        self.update_titles(record)
        self.board.sync()  # retitled zones and rows measured as drawn: the row may have grown
        self.context.space_row(section)
        self.context.reflow(section)
        if latest > mark:
            self.scene.set_attr(section, "agent_ledger_time", latest)
        return counts

    @staticmethod
    def targets(name: str, tool_input: dict[str, Any], cwd: str) -> list[tuple[str, dict[str, Any]]]:
        """What a call read, as reading tools' inputs (a shell command can read several files)."""
        if name == "Bash":
            return bash_reads(str(tool_input.get("command") or ""), cwd)
        if name in READ_TOOLS or (name.startswith("mcp__") and not name.startswith(BOARD_TOOL_PREFIX)):
            return [(name, tool_input)]
        return []

    def board_call(self, record: dict[str, Any], name: str, tool_input: dict[str, Any], live: int) -> None:
        """``context_get`` put an item's full content in the conversation: it counts on that item."""
        if name != BOARD_TOOL_PREFIX + "context_get" or not tool_input.get("node"):
            return
        try:
            item = self.board.resolve(tool_input["node"])
        except Exception:  # noqa: BLE001  (removed since)
            return
        attrs = self.scene.get_node(item).attrs
        self.scene.set_attr(item, "agent_live", int(attrs.get("agent_live") or 0) + live)

    # ---- Agent changed -------------------------------------------------------------------------

    def change(self, record: dict[str, Any], zone: str, event: dict[str, Any], live: int) -> str | None:
        """An edit: the file's "Agent changed" card gets the edit's hunks (made the first time)."""
        tool_input = event.get("input") if isinstance(event.get("input"), dict) else {}
        meta = event.get("meta") if isinstance(event.get("meta"), dict) else {}
        project = str(record.get("project_dir") or "")
        raw = str(meta.get("filePath") or tool_input.get("file_path") or tool_input.get("notebook_path") or "")
        path = resolve_path(raw.strip(), project) if raw.strip() else None
        if path is None:
            return None
        self.context.note_write(record, {"file_path": path.as_posix()})
        if is_harness(path) or event.get("is_error"):
            return None
        hunks, lines = edit_hunks(str(event.get("name") or ""), tool_input, meta)
        section = record["section"]
        key = f"change:{path.as_posix()}"
        card = self.context.find_card(section, key)
        attrs = self.scene.get_node(card).attrs if card else {}
        old = split_hunks(str(attrs.get("agent_diff") or ""))
        kept = (old + hunks)[-MAX_HUNKS:]
        diff = "\n".join(kept)
        while len(diff) > DIFF_CHARS and len(kept) > 1:
            kept = kept[1:]
            diff = "\n".join(kept)
        diff = diff[-DIFF_CHARS:]
        edits = int(attrs.get("agent_reads") or 0) + 1
        added, removed = diff_counts(diff)
        total_live = int(attrs.get("agent_live") or 0) + live
        source = display_path(path, project) + (f":{lines[0]}-{lines[1]}" if lines else "")
        values: dict[str, Any] = {"agent_diff": diff, "agent_reads": edits, "agent_live": total_live,
                                  "agent_compacted": False, "agent_size": tokens(len(diff)), "agent_source": source,
                                  "agent_last_used": int(float(event.get("time") or 0) or time.time()),
                                  "agent_label": path.name,
                                  "agent_where": file_where(path, project, *(lines or (None, None))),
                                  "agent_summary": f"the agent's changes to {display_path(path, project)}: "
                                                   f"+{added} −{removed} lines in {edits} edit(s)"}
        if card is None:
            card = self.note(record, zone, f"Changed {path.name}", key, ZONES["changed"][1], "changed",
                             kind="change")
        self.scene.set_attrs(card, values)
        self.context.render_row(card)
        read_card = self.context.find_card(section, f"file:{path.as_posix()}")
        if read_card and not self.scene.get_node(read_card).attrs.get("agent_edited"):
            self.scene.set_attr(read_card, "agent_edited", True)
            self.context.render_row(read_card)
        return card

    def note(self, record: dict[str, Any], zone: str, title: str, key: str, color: list[int],
             state: str, dashed: bool = False, kind: str = "read") -> str:
        """A list row in a zone, styled like the read rows (its text comes from ``agent_label`` and
        ``agent_where``: see :meth:`.context.ContextOps.render_row`)."""
        name = self.run("create_note", title, [0.0, 0.0])
        final = self.scene.unique_name(clip(title, 40))
        if final != name:
            self.run("rename", name, final)
            name = final
        attrs: dict[str, Any] = {
            "font_size": 11.0, "color": [215, 218, 224], "background_color": [36, 40, 49, 235],
            "border_color": [*color, 210], "border_width": 1.0, "corner_radius": 4.0, "padding": 4.0,
            "text_width": CARD_WIDTH, "agent_item": True, "agent_session": record.get("session_id", ""),
            "agent_read_key": key, "agent_kind": kind}
        if state in STATES:
            attrs["agent_context"] = state
        if dashed:
            attrs["border_style"] = "dash"
        self.scene.set_attrs(name, attrs)
        self.run("move_nodes", [name], zone, None, "into")
        return name

    # ---- Subagents -----------------------------------------------------------------------------

    def subagent(self, record: dict[str, Any], zone: str, use_id: str, start: dict[str, Any] | None = None,
                 done: dict[str, Any] | None = None, live: int = 0) -> str | None:
        """A subagent's card in "Agent read": what it was asked, whether it is done, what it read."""
        if not use_id:
            return None
        agents: dict[str, dict[str, Any]] = record.setdefault("agents", {})
        state = agents.setdefault(use_id, {"input": {}, "status": "running", "live": 0, "reads": []})
        if start is not None and isinstance(start.get("input"), dict):
            state["input"] = start["input"]
        if done is not None:
            if isinstance(done.get("input"), dict) and done["input"]:
                state["input"] = done["input"]
            meta = done.get("meta") if isinstance(done.get("meta"), dict) else {}
            status = str(meta.get("status") or "")
            state["status"] = ("failed" if done.get("is_error") else "running in the background"
                               if status in ("async_launched", "running") else "done")
            state["live"] = int(state.get("live") or 0) + live
        return self.render_subagent(record, zone, use_id)

    def subagent_call(self, record: dict[str, Any], zone: str, event: dict[str, Any]) -> None:
        """A call a subagent made: its reads are listed on the subagent's card (they didn't enter
        this conversation, only the subagent's answer does)."""
        parent = str(event.get("agent") or "")
        if not parent or parent == "sidechain":
            return
        tool_input = event.get("input") if isinstance(event.get("input"), dict) else {}
        project = str(record.get("project_dir") or "")
        labels = []
        for tool, target in self.targets(str(event.get("name") or ""), tool_input, str(event.get("cwd") or project)):
            if tool == "Read" and target.get("file_path"):
                labels.append(Path(str(target["file_path"])).name)
            elif tool in ("Grep", "Glob") and target.get("pattern"):
                labels.append(f"“{clip(str(target['pattern']), 24)}”")
            elif tool in ("WebFetch",) and target.get("url"):
                labels.append(re.sub(r"^https?://", "", str(target["url"])).split("/", 1)[0])
            elif tool.startswith("mcp__"):
                labels.append(tool.split("__")[-1])
        if not labels:
            return
        state = record.setdefault("agents", {}).setdefault(parent, {"input": {}, "status": "running", "live": 0,
                                                                    "reads": []})
        for label in labels:
            if label not in state["reads"] and len(state["reads"]) < MAX_SUB_READS:
                state["reads"].append(label)
        self.render_subagent(record, zone, parent)

    def render_subagent(self, record: dict[str, Any], zone: str, use_id: str) -> str | None:
        state = record["agents"][use_id]
        tool_input = state.get("input") or {}
        description = str(tool_input.get("description") or "subagent")
        kind = str(tool_input.get("subagent_type") or "general-purpose")
        reads = state.get("reads") or []
        where = f"{state.get('status')}"
        if reads:
            where += " · read " + ", ".join(reads[:3]) + (f" +{len(reads) - 3}" if len(reads) > 3 else "")
        key = f"agent:{use_id}"
        card = self.context.find_card(record["section"], key)
        every = f"{state.get('status')}" + ("; read " + ", ".join(reads) if reads else "")
        values: dict[str, Any] = {"agent_label": f"▸ {description}", "agent_where": where,
                                  "agent_live": int(state.get("live") or 0),
                                  "agent_summary": f"subagent ({kind}): {clip(description, 60)}: "
                                                   f"{clip(str(tool_input.get('prompt') or ''), 120)}; {clip(every, 400)}"}
        if card is None:
            card = self.note(record, zone, f"Subagent {clip(description, 30)}", key, AGENT_BORDER, "read",
                             kind="agent")
            values.update(agent_reads=1, agent_last_used=int(time.time()))
        attrs = self.scene.get_node(card).attrs
        if any(attrs.get(k) != v for k, v in values.items()):
            self.scene.set_attrs(card, values)
            self.context.render_row(card)
            self.context.arrange(zone)
        return card

    # ---- Plan and tasks ------------------------------------------------------------------------

    def todos(self, record: dict[str, Any], todos: Any) -> str | None:
        if not isinstance(todos, list) or not todos:
            return None
        lines = ["# Tasks", ""]
        for todo in todos:
            if not isinstance(todo, dict):
                continue
            content = clip(str(todo.get("content") or ""), 140)
            status = str(todo.get("status") or "pending")
            if status == "completed":
                lines.append(f"- [x] ~~{content}~~")
            elif status == "in_progress":
                lines.append(f"- [ ] **{content}** (in progress)")
            else:
                lines.append(f"- [ ] {content}")
        done = sum(1 for t in todos if isinstance(t, dict) and t.get("status") == "completed")
        return self.keyed_markdown(record, TODO_KEY, "Tasks", "\n".join(lines),
                                   f"The agent's task list: {done} of {len(todos)} done", "teal")

    def keyed_markdown(self, record: dict[str, Any], key: str, title: str, markdown: str, summary: str,
                       color: str) -> str | None:
        """The section's one Markdown card for ``key`` (the plan, the tasks): updated in place even
        after the user moves or resizes it, while user copies (which strip ``agent_read_key``) stay
        untouched."""
        section = record["section"]
        session_id = str(record.get("session_id") or "")
        matches = [n for n in self.scene.iter_nodes()
                   if n.attrs.get("agent_read_key") == key
                   and (self.context.section_of(n.name) == section
                        or (session_id and n.attrs.get("agent_session") == session_id))]
        if matches:
            matches.sort(key=lambda n: (self.context.section_of(n.name) != section,
                                        not bool(n.attrs.get("agent_item"))))
            existing = matches[0].name
            attrs = self.scene.get_node(existing).attrs
            if attrs.get("markdown") != markdown or attrs.get("agent_summary") != summary:
                self.scene.set_attrs(existing, {"markdown": markdown, "agent_summary": summary})
                changed = [existing, section] if self.context.section_of(existing) == section else [existing]
                self.bridge.layout.after_change(changed)
            return existing
        created = self.board.add(record, [{"kind": "markdown", "markdown": markdown, "title": title,
                                           "summary": summary, "accent_color": color, "width": 520}])
        if not created:
            return None
        name = created[0]["name"]
        self.scene.set_attr(name, "agent_read_key", key)
        return name

    # ---- Compaction ----------------------------------------------------------------------------

    def compacted(self, record: dict[str, Any], zone: str, event: dict[str, Any]) -> str:
        """Claude Code compacted the conversation: nothing the cards stand for is in the window any
        more (only the summary); a marker card says when."""
        section = record["section"]
        when = float(event.get("time") or 0.0) or time.time()
        known = self.context.find_card(section, f"compact:{when}")
        if known is not None:
            return known  # shown before
        for node in list(self.scene.iter_nodes()):
            attrs = node.attrs
            if not attrs.get("agent_live") or self.context.section_of(node.name) not in (section, None):
                continue
            self.scene.set_attrs(node.name, {"agent_live": 0, "agent_compacted": True})
            self.context.render_row(node.name)
        for state in (record.get("agents") or {}).values():
            state["live"] = 0
        clock = time.strftime("%H:%M", time.localtime(when))
        amounts = (f"{kilo(int(event['pre']))} → {kilo(int(event['post']))}" if event.get("pre") and event.get("post")
                   else "")
        where = " · ".join(p for p in (amounts, str(event.get("trigger") or ""), clock) if p)
        marker = self.note(record, zone, "Compacted", f"compact:{when}", MARKER_BORDER, "none", dashed=True,
                           kind="marker")
        self.scene.set_attrs(marker, {"agent_last_used": int(when), "color": [160, 163, 170],
                                      "agent_label": "── compacted", "agent_where": where,
                                      "agent_summary": f"Claude Code compacted the conversation: {where}"})
        self.context.render_row(marker)
        self.context.arrange(zone)
        return marker

    # ---- Zone titles ---------------------------------------------------------------------------

    def live_totals(self, record: dict[str, Any]) -> dict[str, int]:
        """Tokens in the window per context state (items of this conversation)."""
        totals = {state: 0 for state in STATES}
        for name in self.context.items(record):
            attrs = self.scene.get_node(name).attrs
            totals[attrs["agent_context"]] += int(attrs.get("agent_live") or 0)
        return totals

    def update_titles(self, record: dict[str, Any]) -> None:
        """Each zone's title says how much of the window it stands for: for "You added", "Agent read"
        and "Agent changed" the transcript's whole category (cards that were trimmed, and reads with
        no card, count too), for "Set aside" its cards; both scaled like the Agent panel's bar."""
        section = record.get("section")
        if not section or not self.scene.has(section):
            return
        ledger = self.bridge.ledgers.get(str(record.get("session_id") or ""))
        totals = self.live_totals(record)
        if ledger is not None and ledger.total() and ledger.scale() > 0:
            split = ledger.breakdown()
            totals.update(added=split.get("added", 0), read=split.get("read", 0) + split.get("agents", 0),
                          changed=split.get("edits", 0), aside=int(totals.get("aside", 0) * ledger.scale()))
        for state, zone in self.context.zones(section).items():
            base = ZONES[state][0]
            amount = totals.get(state, 0)
            if amount <= 0:
                title = base
            elif state == "aside":
                title = f"{base} · ~{kilo(amount)} still in the conversation"
            else:
                title = f"{base} · ~{kilo(amount)}"
            if self.scene.get_node(zone).attrs.get("title") != title:
                self.scene.set_attr(zone, "title", title)

    # ---- The user's actions on context cards ----------------------------------------------------

    def file_of_card(self, name: str) -> tuple[str, int | None, int | None] | None:
        """(path as shown, start, end) of a read or changed card that stands for a file."""
        attrs = self.scene.get_node(name).attrs
        key = str(attrs.get("agent_read_key") or "")
        source = str(attrs.get("agent_source") or "")
        if not source or not (key.startswith(("file:", "change:")) or attrs.get("agent_context") == "added"):
            return None
        if source.startswith(("grep:", "glob:", "search:", "mcp:")) or source.lower().startswith("http"):
            return None
        return split_source(source)

    def can_expand(self, name: str) -> bool:
        attrs = self.scene.get_node(name).attrs
        if attrs.get("agent_diff"):
            return True
        found = self.file_of_card(name)
        if found is None or not str(attrs.get("agent_read_key") or "").startswith("file:"):
            return False
        record = self.context.record_of(name)
        path = resolve_path(found[0], str((record or {}).get("project_dir") or ""))
        return path is not None and path.is_file()

    def expand(self, names: list[str]) -> list[str]:
        """Show what read or changed cards stand for as full cards in their section: the lines read
        as a code card, an edit's changes as a diff. The new cards are the user's."""
        created: list[str] = []
        for name in names:
            if not self.scene.has(name) or not self.can_expand(name):
                continue
            record = self.context.record_of(name)
            if record is None:
                continue
            attrs = self.scene.get_node(name).attrs
            section = self.context.section_of(name) or record.get("section")
            if attrs.get("agent_diff"):
                found = self.file_of_card(name)
                label = Path(found[0]).name if found else name
                item = {"kind": "code", "code": str(attrs["agent_diff"]), "language": "diff",
                        "title": f"Changes · {label}", "summary": str(attrs.get("agent_summary") or ""),
                        "width": 640, "max_height": 720}
            else:
                path, start, end = self.file_of_card(name)  # type: ignore[misc]
                item = {"kind": "file", "path": path, "width": 640, "max_height": 720,
                        "summary": str(attrs.get("agent_summary") or "")}
                if start:
                    item.update(start_line=start, end_line=end or start)
            made = self.board.add(dict(record, section=section), [item], section=section)
            for entry in made:
                self.scene.set_attr(entry["name"], "agent_item", False)
                created.append(entry["name"])
        return created

    def reread(self, names: list[str]) -> list[str]:
        """Ask the agent, with the next prompt, to read these files again."""
        asked: list[str] = []
        for name in names:
            if not self.scene.has(name):
                continue
            found = self.file_of_card(name)
            record = self.context.record_of(name)
            if found is None or record is None:
                continue
            path, start, end = found
            source = f"{path}:{start}-{end}" if start and end else path
            wanted: list[str] = record.setdefault("reread", [])
            if source not in wanted:
                wanted.append(source)
            self.context.mark_used(record, [name])
            asked.append(name)
        return asked

    def related(self, names: list[str]) -> list[str]:
        """Other items on the board that come from the same files as these cards."""
        wanted: set[str] = set()
        for name in names:
            if not self.scene.has(name):
                continue
            found = self.file_of_card(name)
            record = self.context.record_of(name)
            project = str((record or {}).get("project_dir") or "")
            if found is not None:
                path = resolve_path(found[0], project)
                if path is not None:
                    wanted.add(path.as_posix())
        if not wanted:
            return []
        found_names = []
        for node in self.scene.iter_nodes():
            if node.name in names:
                continue
            attrs = node.attrs
            candidates = [str(attrs.get("path") or "")]
            source = str(attrs.get("agent_source") or "")
            if source and not source.lower().startswith("http") and ":" not in source.split("/")[0][1:2]:
                record = self.context.record_of(node.name)
                resolved = resolve_path(split_source(source)[0], str((record or {}).get("project_dir") or ""))
                if resolved is not None:
                    candidates.append(resolved.as_posix())
            if any(c and c in wanted for c in candidates):
                found_names.append(node.name)
        return found_names
