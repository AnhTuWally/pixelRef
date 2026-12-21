"""The Agent Board's transcript ledger (builtins/agent_bridge/ledger.py) and what it shows on the board
(activity.py): every tool's reads with real sizes, edits as diffs, subagents, the plan and tasks,
compactions, zone titles, card actions and /clear."""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone

from harness import APP, TMP  # noqa: F401  (configures Qt for tests first)

os.environ["PIXELREF_AGENT_SOCKET"] = str(TMP / "agent-ledger-test.sock")

from pixelref.builtins.agent_bridge import ledger as agent_ledger  # noqa: E402
from pixelref.builtins.agent_bridge.ledger import Ledger, bash_reads  # noqa: E402

CLOCK = [1_800_000_000.0]


def stamp() -> str:
    CLOCK[0] += 1.0
    return datetime.fromtimestamp(CLOCK[0], tz=timezone.utc).isoformat().replace("+00:00", "Z")


def project(name: str):  # noqa: ANN201
    folder = TMP / name
    folder.mkdir(exist_ok=True)
    (folder / "a.py").write_text('"""Tools for the board."""\n\ndef f():\n    return 1\n', encoding="utf-8")
    (folder / "notes.md").write_text("# Plan\n\n- one\n- two\n", encoding="utf-8")
    return folder


class Transcript:
    """A Claude Code transcript written line by line, as the CLI does."""

    def __init__(self, folder, session_id: str = "s1") -> None:  # noqa: ANN001
        self.folder = folder
        self.path = TMP / f"transcript-{folder.name}" / f"{session_id}.jsonl"
        self.path.parent.mkdir(exist_ok=True)
        self.path.write_text("", encoding="utf-8")
        self.count = 0

    def write(self, entry: dict, path=None) -> None:  # noqa: ANN001
        with (path or self.path).open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry) + "\n")

    def call(self, name: str, tool_input: dict, result="ok", meta=None, path=None, usage=None,  # noqa: ANN001
             error: bool = False) -> str:
        self.count += 1
        if usage is None:  # the window grows with each call, as it does
            self.used = getattr(self, "used", 20_000) + len(str(result)) // 3 + 50
            usage = self.used
        use_id = f"toolu_{self.count}"
        side = path is not None
        assistant = {"type": "assistant", "timestamp": stamp(), "cwd": str(self.folder), "isSidechain": side,
                     "message": {"content": [{"type": "tool_use", "id": use_id, "name": name, "input": tool_input}],
                                 "usage": {"input_tokens": 5, "cache_read_input_tokens": usage,
                                           "cache_creation_input_tokens": 0, "output_tokens": 10}}}
        self.write(assistant, path)
        user = {"type": "user", "timestamp": stamp(), "isSidechain": side,
                "message": {"content": [{"type": "tool_result", "tool_use_id": use_id, "content": result,
                                         "is_error": error}]}}
        if meta is not None:
            user["toolUseResult"] = meta
        self.write(user, path)
        return use_id

    def say(self, text: str, usage: int = 20_000) -> None:
        self.write({"type": "user", "timestamp": stamp(), "message": {"content": text}})
        self.write({"type": "assistant", "timestamp": stamp(),
                    "message": {"content": [{"type": "text", "text": "fine"}],
                                "usage": {"input_tokens": 5, "cache_read_input_tokens": usage,
                                          "cache_creation_input_tokens": 0, "output_tokens": 3}}})

    def compact(self, pre: int, post: int) -> None:
        self.write({"type": "system", "subtype": "compact_boundary", "timestamp": stamp(),
                    "compactMetadata": {"trigger": "auto", "preTokens": pre, "postTokens": post}})

    def subagent_file(self, agent_id: str, prompt: str):  # noqa: ANN201
        folder = self.path.with_suffix("") / "subagents"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"agent-{agent_id}.jsonl"
        self.write({"type": "user", "isSidechain": True, "agentId": agent_id, "timestamp": stamp(),
                    "message": {"role": "user", "content": prompt}}, path)
        return path


def headless(folder, transcript=None):  # noqa: ANN001, ANN201
    from pixelref.core.session import Session
    from pixelref.core.settings import MemorySettings

    session = Session(settings=MemorySettings(), make_current=False).start()
    session.run("load_plugin", "agent_bridge")
    bridge = session.services.get("agent_bridge")
    args = {"session_id": "s1", "project_dir": str(folder), "name": "Chat"}
    if transcript is not None:
        args["transcript_path"] = str(transcript.path)
    begun = bridge.handle("session.begin", args)
    return session, bridge, begun["section"]["name"]


def attr(session, name, key, default=None):  # noqa: ANN001, ANN201
    return session.scene.get_node(name).attrs.get(key, default)


def hook(bridge, transcript, tool="Bash"):  # noqa: ANN001, ANN201
    return bridge.handle("hook.post_tool_use", {"session_id": "s1", "tool_name": tool, "tool_input": {},
                                                "transcript_path": str(transcript.path)})


def cards(session, bridge, section, state):  # noqa: ANN001, ANN201
    zone = bridge.context.zones(section)[state]
    return session.scene.children_of(zone)


# ---- Shell commands --------------------------------------------------------------------------------


def test_bash_reads_files_ranges_and_searches():
    folder = project("ledger-bash")
    cwd = str(folder)
    pcwd = folder.as_posix()
    assert bash_reads("cat a.py notes.md", cwd) == [("Read", {"file_path": f"{pcwd}/a.py"}),
                                                     ("Read", {"file_path": f"{pcwd}/notes.md"})]
    assert bash_reads("sed -n '2,3p;10,12p' a.py", cwd) == [
        ("Read", {"file_path": f"{pcwd}/a.py", "offset": 2, "limit": 2}),
        ("Read", {"file_path": f"{pcwd}/a.py", "offset": 10, "limit": 3})]
    assert bash_reads("head -n 20 a.py | grep def", cwd) == [("Read", {"file_path": f"{pcwd}/a.py", "offset": 1,
                                                                       "limit": 20})], "grep on a pipe isn't a search"
    assert bash_reads("tail -5 notes.md", cwd) == [("Read", {"file_path": f"{pcwd}/notes.md", "tail": 5})]
    assert bash_reads("grep -n 'def f' a.py", cwd) == [("Grep", {"pattern": "def f", "path": f"{pcwd}/a.py"})]
    assert bash_reads("rg -e TODO", cwd) == [("Grep", {"pattern": "TODO", "path": pcwd})]
    assert bash_reads(f"cd {TMP.as_posix()} && cat {folder.name}/a.py", "/nowhere") == [("Read", {"file_path": f"{pcwd}/a.py"})]
    assert bash_reads("cat missing.py; ls; git status", cwd) == [], "files that aren't there and non-reads"
    assert bash_reads("python - <<'EOF'\nprint(open('a.py').read()); cat notes.md\nEOF\ncat a.py", cwd) == [
        ("Read", {"file_path": f"{pcwd}/a.py"})], "a here-document's body isn't a command"
    assert agent_ledger.category("Bash", {"command": "cat x.py"}) == "read"
    assert agent_ledger.category("Bash", {"command": "make test"}) == "tools"
    assert agent_ledger.category("mcp__pixelref-board__context_get") == "added"
    assert agent_ledger.category("mcp__pixelref-board__board_add") == "board"
    assert agent_ledger.category("mcp__claude_ai_Drive__read_file") == "read"


# ---- The ledger on its own -------------------------------------------------------------------------


def test_ledger_reads_incrementally_and_splits_the_window():
    folder = project("ledger-plain")
    transcript = Transcript(folder)
    ledger = Ledger()
    transcript.say("hello", usage=30_000)
    assert ledger.sync(transcript.path) == []
    assert ledger.total() == 30_005 and ledger.first_baseline is not None
    transcript.call("Read", {"file_path": str(folder / "a.py")}, result="x" * 4_000, usage=31_000)
    transcript.call("Bash", {"command": "make"}, result="y" * 800, usage=32_000)
    events = ledger.sync()
    assert [e["name"] for e in events] == ["Read", "Bash"] and events[0]["result_chars"] == 4_000
    assert ledger.sync() == [], "only what was added since"
    # A half-written line waits for the rest.
    with transcript.path.open("a", encoding="utf-8") as handle:
        handle.write('{"type": "user", "message"')
    assert ledger.sync() == []
    with transcript.path.open("a", encoding="utf-8") as handle:
        handle.write(': {"content": "more"}}\n')
    ledger.sync()
    breakdown = ledger.breakdown()
    assert sum(breakdown.values()) == ledger.total()
    assert breakdown["read"] > breakdown["tools"] > 0 and breakdown["system"] >= 29_000

    transcript.compact(32_000, 9_000)
    transcript.say("after", usage=9_500)
    events = ledger.sync()
    assert [e["kind"] for e in events] == ["compact"] and events[0]["pre"] == 32_000
    assert ledger.breakdown()["read"] == 0, "a compaction empties the categories"
    assert ledger.first_baseline < 31_000


def test_ledger_matches_subagents_to_their_agent_call():
    folder = project("ledger-sub")
    transcript = Transcript(folder)
    ledger = Ledger(transcript.path)
    prompt = "Map how the board stores sections"
    transcript.write({"type": "assistant", "timestamp": stamp(), "message": {"content": [
        {"type": "tool_use", "id": "toolu_agent", "name": "Agent",
         "input": {"description": "Explore sections", "subagent_type": "Explore", "prompt": prompt}}]}})
    sub = transcript.subagent_file("abc123", prompt)
    transcript.call("Read", {"file_path": str(folder / "a.py")}, path=sub)
    events = ledger.sync()
    kinds = [(e["kind"], e.get("agent", "")) for e in events]
    assert kinds == [("agent_start", ""), ("call", "toolu_agent")]
    before = dict(ledger.totals)
    transcript.write({"type": "user", "timestamp": stamp(), "toolUseResult": {"agentId": "abc123", "status": "completed"},
                      "message": {"content": [{"type": "tool_result", "tool_use_id": "toolu_agent",
                                               "content": "sections are backdrops"}]}})
    events = ledger.sync()
    assert events[0]["name"] == "Agent" and events[0]["meta"]["status"] == "completed"
    assert ledger.totals["read"] == before["read"], "a subagent's own reads aren't in this conversation"
    assert ledger.totals["agents"] > before["agents"]


# ---- On the board ----------------------------------------------------------------------------------


def test_transcript_activity_on_the_board():
    folder = project("ledger-board")
    transcript = Transcript(folder)
    session, bridge, section = headless(folder, transcript)
    try:
        transcript.call("Bash", {"command": "cat a.py && sed -n '1,2p' notes.md"}, result="z" * 8_000)
        transcript.call("Read", {"file_path": str(TMP / "elsewhere.txt")}, result="e" * 400)
        (TMP / "elsewhere.txt").write_text("outside\n", encoding="utf-8")
        harness = TMP / ".claude" / "projects" / "p" / "s1" / "tool-results" / "big.txt"
        harness.parent.mkdir(parents=True, exist_ok=True)
        harness.write_text("saved output\n", encoding="utf-8")
        transcript.call("Read", {"file_path": str(harness)}, result="h" * 400)
        transcript.call("mcp__claude_ai_Drive__read_file", {"fileId": "spec-doc"}, result="d" * 2_000)
        result = hook(bridge, transcript)
        assert result["recorded"] and result["events"] == 4
        read = cards(session, bridge, section, "read")
        names = [n for n in read]
        assert "Read a.py" in names and "Read notes.md" in names and "MCP read_file" in names
        assert not any("big" in n for n in names), "Claude Code's own saved output gets no card"
        a_card = "Read a.py"
        assert attr(session, a_card, "agent_live") == 2_000 // 2 * 2 or attr(session, a_card, "agent_live") > 900
        assert attr(session, a_card, "agent_live") > 0 and attr(session, a_card, "text").split()[2].endswith("k")
        outside = next(n for n in names if "elsewhere" in n)
        assert attr(session, outside, "border_style") == "dash"
        assert "outside the project" in attr(session, outside, "agent_summary")
        # Measured before fitting: every card sits inside its zone.
        zone_box = session.world_bounds(bridge.context.zones(section)["read"])
        for name in names:
            box = session.world_bounds(name)
            assert box[1] + box[3] <= zone_box[1] + zone_box[3] + 0.5
        assert attr(session, bridge.context.zones(section)["read"], "title").startswith("Agent read · ~")

        # An edit: an "Agent changed" card with the diff; the read card says "edited".
        patch = [{"oldStart": 3, "oldLines": 2, "newStart": 3, "newLines": 2,
                  "lines": [" def f():", "-    return 1", "+    return 2"]}]
        transcript.call("Edit", {"file_path": str(folder / "a.py"), "old_string": "1", "new_string": "2"},
                        meta={"filePath": str(folder / "a.py"), "structuredPatch": patch})
        transcript.call("Write", {"file_path": str(folder / "new.py"), "content": "x = 1\ny = 2\n"},
                        meta={"type": "create", "filePath": str(folder / "new.py"), "content": "x = 1\ny = 2\n",
                              "structuredPatch": []})
        hook(bridge, transcript, "Edit")
        changed = cards(session, bridge, section, "changed")
        assert changed == ["Changed a.py", "Changed new.py"]
        diff = attr(session, "Changed a.py", "agent_diff")
        assert diff.startswith("@@ -3,2 +3,2 @@") and "+    return 2" in diff
        assert "+1 −1" in attr(session, "Changed a.py", "text")
        assert attr(session, "Changed a.py", "agent_source") == "a.py:3-4"
        assert attr(session, "Changed new.py", "agent_diff").startswith("@@ new file, 2 lines @@")
        assert attr(session, a_card, "agent_edited") and "edited" in attr(session, a_card, "text")
        session.selection.set(["Changed a.py"])
        delta = bridge.handle("context.delta", {"session_id": "s1", "selection": True})
        assert "latest change (unified diff)" in delta["text"] and "+    return 2" in delta["text"]
        session.selection.set([])

        # The plan and the task list: one card each, updated in place.
        transcript.call("ExitPlanMode", {"plan": "# Plan\n\n1. Read\n2. Change"})
        transcript.call("TodoWrite", {"todos": [{"content": "Read", "status": "completed"},
                                                {"content": "Change", "status": "in_progress"}]})
        hook(bridge, transcript)
        transcript.call("TodoWrite", {"todos": [{"content": "Read", "status": "completed"},
                                                {"content": "Change", "status": "completed"}]})
        hook(bridge, transcript)
        keyed = {attr(session, n.name, "agent_read_key"): n.name for n in session.scene.iter_nodes()
                 if attr(session, n.name, "agent_read_key") in ("plan", "todos")}
        assert set(keyed) == {"plan", "todos"}
        assert "1. Read" in attr(session, keyed["plan"], "markdown")
        assert attr(session, keyed["todos"], "markdown").count("- [x]") == 2
        assert bridge.context.section_of(keyed["todos"]) == section

        # A subagent: a card in "Agent read" listing what it read.
        prompt = "Find where sections are made"
        transcript.write({"type": "assistant", "timestamp": stamp(), "message": {"content": [
            {"type": "tool_use", "id": "toolu_sub", "name": "Agent",
             "input": {"description": "Find sections", "subagent_type": "Explore", "prompt": prompt}}]}})
        sub = transcript.subagent_file("sub1", prompt)
        transcript.call("Grep", {"pattern": "make_section", "path": str(folder)}, path=sub)
        hook(bridge, transcript)
        agent_card = next(n for n in cards(session, bridge, section, "read") if n.startswith("Subagent"))
        assert "running" in attr(session, agent_card, "text") and "make_section" in attr(session, agent_card, "agent_summary")
        transcript.write({"type": "user", "timestamp": stamp(), "toolUseResult": {"agentId": "sub1",
                                                                                  "status": "completed"},
                          "message": {"content": [{"type": "tool_result", "tool_use_id": "toolu_sub",
                                                   "content": "in board.py"}]}})
        hook(bridge, transcript)
        assert "done" in attr(session, agent_card, "text") and attr(session, agent_card, "agent_live") > 0

        # Setting a card aside: the zone's title says what is still in the conversation.
        session.run("agent_bridge.context_aside", [a_card])
        hook(bridge, transcript)
        aside_title = attr(session, bridge.context.zones(section)["aside"], "title")
        assert "still in the conversation" in aside_title
        info = bridge.ledger_info("s1")
        assert attr(session, a_card, "agent_live") > 0 and info["aside"] > 0, "scaled like the bar's split"
        assert sum(info["breakdown"].values()) == info["total"]

        # A compaction: a marker, and every card's tokens drop to zero.
        transcript.compact(40_000, 8_000)
        hook(bridge, transcript)
        marker = next(n for n in cards(session, bridge, section, "read") if n.startswith("Compacted"))
        assert "40k → 8.0k" in attr(session, marker, "text")
        assert attr(session, a_card, "agent_live", 0) == 0 and "compacted" in attr(session, a_card, "text")
        assert attr(session, bridge.context.zones(section)["aside"], "title") == "Set aside"

        # Resuming in a new pixelRef: the transcript is read again but nothing is logged twice.
        count = len(cards(session, bridge, section, "read"))
        reads_before = attr(session, "Read notes.md", "agent_reads")
        bridge.ledgers.clear()
        bridge.sessions["s1"].pop("seen_calls", None)
        bridge.handle("session.begin", {"session_id": "s1", "project_dir": str(folder), "source": "resume",
                                        "transcript_path": str(transcript.path)})
        assert len(cards(session, bridge, section, "read")) == count
        assert attr(session, "Read notes.md", "agent_reads") == reads_before
    finally:
        session.shutdown()


def test_card_actions_expand_reread_related_and_clear():
    folder = project("ledger-actions")
    transcript = Transcript(folder)
    session, bridge, section = headless(folder, transcript)
    try:
        transcript.call("Read", {"file_path": str(folder / "a.py"), "offset": 3, "limit": 2}, result="def f()")
        transcript.call("Edit", {"file_path": str(folder / "notes.md")},
                        meta={"filePath": str(folder / "notes.md"), "structuredPatch": [
                            {"oldStart": 3, "oldLines": 1, "newStart": 3, "newLines": 1,
                             "lines": ["-- one", "+- uno"]}]})
        hook(bridge, transcript)
        made = session.run("agent_bridge.context_expand", ["Read a.py", "Changed notes.md"])
        assert len(made) == 2
        code = session.scene.get_node(made[0])
        assert code.node_type == "annotation_code" and attr(session, made[0], "agent_source") == "a.py:3-4"
        assert not attr(session, made[0], "agent_item"), "the user asked for it: it's theirs"
        assert attr(session, made[1], "language") == "diff" and "+- uno" in attr(session, made[1], "code")
        assert bridge.context.section_of(made[0]) == section

        session.run("agent_bridge.context_reread", ["Read a.py"])
        delta = bridge.handle("context.delta", {"session_id": "s1"})
        assert "read these again" in delta["text"] and "a.py:3-4" in delta["text"]
        assert "read these again" not in bridge.handle("context.delta", {"session_id": "s1"})["text"]

        related = session.run("agent_bridge.context_related", ["Read a.py"])
        assert made[0] in related and session.selection.names == related

        # /clear: a new conversation on its own session board that keeps "You added".
        old_board = session.scene_path
        note = session.run("create_note", "keep this", [-900.0, -900.0])
        session.run("move_nodes", [note], bridge.context.zones(section)["added"], None, "into")
        bridge.handle("hook.session_end", {"session_id": "s1", "reason": "clear"})
        begun = bridge.handle("session.begin", {"session_id": "s2", "project_dir": str(folder), "source": "clear"})
        assert begun["board"]["path"] != old_board and begun["carried"] == 1
        assert [e["summary"] for e in begun["added"]] == ["keep this"]
    finally:
        session.shutdown()


def test_panel_bar_shows_the_split_and_follows_clear():
    from pixelref.builtins.agent_panel import ui as panel_ui

    from pixelref.core.settings import MemorySettings

    controller = panel_ui.AgentPanelController(MemorySettings())
    ledger = {"total": 120_000, "fresh": 30_000, "aside": 12_000, "compactions": 1,
              "breakdown": {"system": 30_000, "read": 70_000, "edits": 20_000}, "labels": {"read": "Agent read"}}
    controller.session_id = "s1"
    assert controller.set_status({"session_id": "s1", "ledger": ledger,
                                  "context_window": {"context_window_size": 200_000, "total_input_tokens": 120_000}})
    assert controller.usage["ledger"]["total"] == 120_000
    bar = panel_ui.UsageBar()
    bar.set_usage(60.0, 120_000, 200_000, ledger)
    shares = bar.segments()
    assert [round(s, 2) for s, _c in shares] == [0.25, 0.58, 0.17]
    tip = bar.toolTip()
    assert "Agent read: ~70 k" in tip and "still in the conversation" in tip and "Compacted 1×" in tip
    assert "freeing ~90 k" in panel_ui.rebuild_estimate(controller.usage)
    assert not controller.follow("s2"), "nothing running: nothing to follow"


def test_prompt_cache_status():
    from pixelref.builtins.agent_panel import ui as panel_ui

    folder = project("ledger-cache")
    transcript = Transcript(folder)
    ledger = Ledger(transcript.path)
    assert ledger.cache_info() is None
    transcript.write({"type": "assistant", "timestamp": stamp(), "message": {"content": [], "usage": {
        "input_tokens": 2, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 40_000,
        "cache_creation": {"ephemeral_1h_input_tokens": 40_000, "ephemeral_5m_input_tokens": 0}}}})
    transcript.write({"type": "assistant", "timestamp": stamp(), "message": {"content": [], "usage": {
        "input_tokens": 10, "cache_read_input_tokens": 39_000, "cache_creation_input_tokens": 990}}})
    ledger.sync()
    info = ledger.cache_info()
    assert info["read"] == 39_000 and info["written"] == 990 and info["uncached"] == 10
    assert round(info["hit"], 3) == 0.975 and info["ttl"] == 3600, "a reply that only reads keeps the 1-hour life"
    assert info["expires"] == info["last"] + 3600
    assert info["totals"] == {"read": 39_000, "written": 40_990, "uncached": 12}

    usage = {"percent": 20.0, "ledger": {"cache": info, "total": 40_000, "fresh": 10_000}}
    label, tip, cold = panel_ui.cache_state(usage, now=info["last"] + 600)
    assert label == "cache 98%" and not cold and "Warm for about 50 more min" in tip and "1 hour" in tip
    label, tip, cold = panel_ui.cache_state(usage, now=info["last"] + 4_000)
    assert label == "cache cold" and cold and "writes ~40 k to the cache again" in tip
    assert panel_ui.cache_state({"percent": 1.0}) is None


def test_a_zone_added_to_an_older_section_lines_up_with_the_row():
    folder = project("ledger-oldrow")
    transcript = Transcript(folder)
    session, bridge, section = headless(folder, transcript)
    try:
        zones = bridge.context.zones(section)
        session.run("delete", [zones["changed"]])  # a section made before "Agent changed" existed
        bridge.board.move_to(zones["aside"], 908.0, session.world_bounds(zones["read"])[1])
        tr = session.scene.get_node(section).attrs["translate"]
        box = session.world_bounds(section)
        session.scene.set_attrs(section, {"translate": [tr[0], tr[1] - 24.0], "size": [box[2], box[3] + 24.0]})
        for index in range(3):
            transcript.call("Edit", {"file_path": str(folder / f"f{index}.py")}, meta={
                "filePath": str(folder / f"f{index}.py"), "structuredPatch": [
                    {"oldStart": 1, "oldLines": 1, "newStart": 1, "newLines": 1, "lines": ["-a", "+b"]}]})
        hook(bridge, transcript, "Edit")
        boxes = {state: session.world_bounds(zone) for state, zone in bridge.context.zones(section).items()}
        assert len({round(b[1], 2) for b in boxes.values()}) == 1, "one row"
        ordered = [boxes[s] for s in ("added", "read", "changed", "aside")]
        assert all(a[0] + a[2] < b[0] for a, b in zip(ordered, ordered[1:])), "no overlaps"
    finally:
        session.shutdown()


def test_antigravity_transcript_populates_usage_cache_and_read_log(monkeypatch):
    from pixelref.builtins.agent_panel import ui as panel_ui
    from pixelref.core.session import Session
    from pixelref.core.settings import MemorySettings

    folder = project("ledger-agy")
    agy_root = folder / "_agy_cfg"
    sid = "agy-sess-1"
    log_path = agy_root / "brain" / sid / ".system_generated" / "logs" / "transcript.jsonl"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    entries = [
        {"type": "USER_INPUT", "content": "Inspect a.py", "created_at": "2026-12-19T12:00:00Z"},
        {
            "type": "PLANNER_RESPONSE",
            "step_index": 2,
            "created_at": "2026-12-19T12:00:05Z",
            "model": "gemini-4-neon-medium",
            "input_tokens": 4_000,
            "cache_read_tokens": 216_000,
            "output_tokens": 850,
            "response": "Checking a.py",
            "tool_calls": [
                {"name": "read_file", "args": {"Path": str(folder / "a.py"), "StartLine": 1, "EndLine": 4}},
                {"name": "edit_file", "args": {
                    "Path": f'"{folder / "notes.md"}"',
                    "Target": "- one",
                    "Replacement": "- uno\n- dos",
                }},
                {"name": "update_steps", "args": {"steps": [
                    {"title": "Parse diffs", "status": "done"},
                    {"title": "Sync tasks", "status": "in_progress"},
                ]}},
            ],
        },
    ]
    log_path.write_text("\n".join(json.dumps(e) for e in entries) + "\n", encoding="utf-8")
    monkeypatch.setenv("ANTIGRAVITY_CONFIG_DIR", str(agy_root))

    session = Session(settings=MemorySettings(), make_current=False).start()
    try:
        session.run("load_plugin", "agent_bridge")
        bridge = session.services.get("agent_bridge")
        statuses: list[dict] = []
        session.events.subscribe(lambda ev: statuses.append(ev.payload) if ev.event_type == "agent.status" else None)

        bridge.handle("session.begin", {"session_id": sid, "project_dir": str(folder)})
        assert statuses, "discovering Antigravity transcript emits initial status"
        latest = statuses[-1]
        assert latest["model"] == "gemini-4-neon-medium"
        assert latest["context_window"]["context_window_size"] == 1_000_000
        assert latest["context_window"]["total_input_tokens"] == 220_000
        assert latest["context_window"]["total_output_tokens"] == 850
        assert latest["ledger"]["cache"]["hit"] > 0.95

        # AgentPanelController consumes it directly for the Context & Usage row.
        controller = panel_ui.AgentPanelController(MemorySettings())
        controller.session_id = sid
        assert controller.set_status(latest)
        assert round(controller.usage["percent"], 1) == 22.0
        assert panel_ui.usage_detail_text(controller.usage) == "220 k / 1000 k"

        # Tool calls populated Agent read, Agent changed (with real diff + clean path), and Tasks card.
        zones = bridge.context.zones(bridge.sessions[sid]["section"])
        assert len(session.scene.children_of(zones["read"])) >= 1
        changed_cards = session.scene.children_of(zones["changed"])
        assert len(changed_cards) == 1
        diff_text = str(session.scene.get_node(changed_cards[0]).attrs.get("agent_diff") or "")
        assert "+- uno" in diff_text and "+- dos" in diff_text and '"' not in changed_cards[0]
        assert any(n.node_type == "annotation_markdown" and "Parse diffs" in str(n.attrs.get("markdown") or "")
                   for n in session.scene.iter_nodes()), "update_steps synced into Tasks card at 0 tokens"
    finally:
        session.shutdown()


def test_keyed_markdown_updates_in_place_after_user_claims_or_moves_it():
    folder = project("ledger-keyed-inplace")
    transcript = Transcript(folder)
    session, bridge, section = headless(folder, transcript)
    try:
        transcript.call("ExitPlanMode", {"plan": "# Plan v1\n\n1. First"})
        transcript.call("TodoWrite", {"todos": [{"content": "Step 1", "status": "in_progress"}]})
        hook(bridge, transcript)

        tasks_card = next(n.name for n in session.scene.iter_nodes() if attr(session, n.name, "agent_read_key") == "todos")
        plan_card = next(n.name for n in session.scene.iter_nodes() if attr(session, n.name, "agent_read_key") == "plan")

        # User claims and moves Tasks outside the section, and duplicates it (copy strips agent_read_key).
        session.run("set_attr", tasks_card, "agent_item", False)
        session.run("move_nodes", [tasks_card], None)
        session.run("set_attr", plan_card, "agent_item", False)
        copies = session.run("duplicate", [tasks_card])
        assert len(copies) == 1
        user_copy = copies[0]
        assert not attr(session, user_copy, "agent_read_key")

        # Subsequent updates must update the original cards in place, never spawn Tasks_1 / Plan_1.
        transcript.call("ExitPlanMode", {"plan": "# Plan v2\n\n1. Second"})
        transcript.call("TodoWrite", {"todos": [{"content": "Step 1", "status": "completed"},
                                                {"content": "Step 2", "status": "in_progress"}]})
        hook(bridge, transcript)

        todo_cards = [n.name for n in session.scene.iter_nodes() if attr(session, n.name, "agent_read_key") == "todos"]
        plan_cards = [n.name for n in session.scene.iter_nodes() if attr(session, n.name, "agent_read_key") == "plan"]
        assert todo_cards == [tasks_card]
        assert plan_cards == [plan_card]
        assert "Step 2" in attr(session, tasks_card, "markdown")
        assert "Plan v2" in attr(session, plan_card, "markdown")
        assert "Step 2" not in attr(session, user_copy, "markdown"), "user duplicate is left untouched"
    finally:
        session.shutdown()


def test_antigravity_compact_transcript_parses_stringified_steps_plan_and_board_mcp(monkeypatch):
    from pixelref.core.session import Session, MemorySettings

    folder = project("ledger-agy-compact")
    sid = "agy-compact-01"
    agy_root = TMP / "agy-compact-root"
    log_dir = agy_root / "brain" / sid / ".system_generated" / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / "transcript.jsonl"
    entries = [
        {"type": "USER_INPUT", "content": "<USER_REQUEST>\nFix duplicates\n</USER_REQUEST>",
         "created_at": "2026-12-20T08:50:00Z"},
        {
            "type": "PLANNER_RESPONSE",
            "step_index": 1,
            "created_at": "2026-12-20T08:50:05Z",
            "model": "gemini-4-neon-medium",
            "input_tokens": 1000,
            "cache_read_tokens": 900,
            "output_tokens": 100,
            "tool_calls": [
                {"name": "exit_plan_mode", "args": {"plan": '"## My Plan\\n\\nDo X"'}},
                {"name": "update_steps", "args": {
                    "steps": '[{"status":"done","title":"Step A"},{"status":"in_progress","title":"Step B"}]',
                }},
                {"name": "call_mcp_tool", "args": {
                    "ServerName": '"pixelref_board"',
                    "ToolName": '"board_list"',
                    "Arguments": {},
                }},
            ],
        },
        {
            "type": "PLANNER_RESPONSE",
            "step_index": 2,
            "created_at": "2026-12-20T08:50:10Z",
            "model": "gemini-4-neon-medium",
            "input_tokens": 1100,
            "cache_read_tokens": 1000,
            "output_tokens": 50,
            "tool_calls": [
                {"name": "update_steps", "args": {
                    "steps": '[{"status":"done","title":"Step A"},{"status":"done","title":"Step B"}]',
                }},
            ],
        },
    ]
    log_path.write_text("\n".join(json.dumps(e) for e in entries) + "\n", encoding="utf-8")
    monkeypatch.setenv("ANTIGRAVITY_CONFIG_DIR", str(agy_root))

    session = Session(settings=MemorySettings(), make_current=False).start()
    try:
        session.run("load_plugin", "agent_bridge")
        bridge = session.services.get("agent_bridge")
        bridge.handle("session.begin", {"session_id": sid, "project_dir": str(folder)})

        todo_cards = [n for n in session.scene.iter_nodes() if n.attrs.get("agent_read_key") == "todos"]
        plan_cards = [n for n in session.scene.iter_nodes() if n.attrs.get("agent_read_key") == "plan"]
        assert len(todo_cards) == 1
        assert str(todo_cards[0].attrs.get("markdown") or "").count("- [x]") == 2
        assert len(plan_cards) == 1
        assert "## My Plan" in str(plan_cards[0].attrs.get("markdown") or "")

        zones = bridge.context.zones(bridge.sessions[sid]["section"])
        read_keys = [session.scene.get_node(c).attrs.get("agent_read_key") for c in session.scene.children_of(zones["read"])]
        assert not any("pixelref-board" in str(k or "") for k in read_keys), "board MCP calls are not logged as external reads"
    finally:
        session.shutdown()
