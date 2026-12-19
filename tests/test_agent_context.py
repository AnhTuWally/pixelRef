"""The Agent Board's context area (builtins/agent_bridge/context.py): the "You added", "Agent read"
and "Set aside" zones, the read log, change messages, context_list / context_get, copies and
snapshot cleanup."""

from __future__ import annotations

import os
import time

from harness import TMP, make

# Never the real socket: a pixelRef the developer has open may be listening on it.
os.environ["PIXELREF_AGENT_SOCKET"] = str(TMP / "agent-context-test.sock")

from pixelref.builtins.agent_bridge import context as agent_context  # noqa: E402


def project(name: str):  # noqa: ANN201
    folder = TMP / name
    folder.mkdir(exist_ok=True)
    (folder / "a.py").write_text('"""Tools for the board."""\n\ndef f():\n    return 1\n', encoding="utf-8")
    (folder / "notes.md").write_text("# Plan\n\n- one\n", encoding="utf-8")
    return folder


def headless(folder):  # noqa: ANN001, ANN201
    from pixelref.core.session import Session
    from pixelref.core.settings import MemorySettings

    session = Session(settings=MemorySettings(), make_current=False).start()
    session.run("load_plugin", "agent_bridge")
    bridge = session.services.get("agent_bridge")
    begun = bridge.handle("session.begin", {"session_id": "s1", "project_dir": str(folder), "name": "Chat"})
    return session, bridge, begun["section"]["name"]


def attr(session, name, key, default=None):  # noqa: ANN001, ANN201
    return session.scene.get_node(name).attrs.get(key, default)


def inside(session, name, zone) -> bool:  # noqa: ANN001
    a, b = session.world_bounds(name), session.world_bounds(zone)
    return b[0] <= a[0] and b[1] <= a[1] and a[0] + a[2] <= b[0] + b[2] + 0.01 and a[1] + a[3] <= b[1] + b[3] + 0.01


def read(bridge, tool, **tool_input):  # noqa: ANN001, ANN003, ANN201
    return bridge.handle("hook.post_tool_use", {"session_id": "s1", "tool_name": tool, "tool_input": tool_input})


def test_zones_membership_and_actions():
    folder = project("ctx-zones")
    session, bridge, section = headless(folder)
    try:
        zones = bridge.context.zones(section)
        assert set(zones) == {"added", "read", "changed", "aside", "decision", "idea"}
        titles = [attr(session, zones[s], "title") for s in ("added", "read", "aside")]
        assert titles == ["You added", "Agent read", "Set aside"]
        boxes = [session.world_bounds(zones[s]) for s in ("added", "read", "aside")]
        assert all(abs(b[1] - boxes[0][1]) < 0.01 for b in boxes) and boxes[0][0] < boxes[1][0] < boxes[2][0]
        assert all(session.scene.get_node(z).parent == section and inside(session, z, section) for z in zones.values())
        # The agent's items go below the Context row.
        made = bridge.handle("board.add", {"items": [{"kind": "note", "text": "from the agent"}]})["created"][0]["name"]
        assert session.world_bounds(made)[1] > max(b[1] + b[3] for b in boxes)
        assert attr(session, made, "agent_context", "none") == "none"

        # Moving a node into a zone (a user's command) gives it the zone's state; out again, none.
        note = session.run("create_note", "the user's idea\nsecond line", [-900.0, -900.0])
        session.run("move_nodes", [note], zones["added"], None, "into")
        assert attr(session, note, "agent_context") == "added"
        assert attr(session, note, "agent_summary") == "the user's idea" and attr(session, note, "agent_size") > 0
        session.run("move_nodes", [note], zones["aside"], None, "into")
        assert attr(session, note, "agent_context") == "aside"
        session.run("move_nodes", [note], None, None, "into")
        assert attr(session, note, "agent_context", "none") == "none"
        session.undo.undo()
        assert attr(session, note, "agent_context") == "aside", "undo brings the state back with the move"

        # A new node dropped on a zone (a dropped file, a paste) joins it.
        box = session.world_bounds(zones["added"])
        dropped = session.run("create_note", "dropped", [box[0] + 40.0, box[1] + 60.0])
        assert session.scene.get_node(dropped).parent == zones["added"]
        assert attr(session, dropped, "agent_context") == "added"

        # The actions: anywhere on the board, and a zone's item moves to the matching zone.
        loose = session.run("create_note", "elsewhere", [3000.0, 3000.0])
        session.run("agent_bridge.context_add", [loose])
        assert attr(session, loose, "agent_context") == "added" and session.scene.get_node(loose).parent is None
        session.run("agent_bridge.context_aside", [loose])
        assert attr(session, loose, "agent_context") == "aside"
        session.run("agent_bridge.context_remove", [loose])
        assert attr(session, loose, "agent_context", "none") == "none"
        session.run("agent_bridge.context_aside", [dropped])
        assert session.scene.get_node(dropped).parent == zones["aside"] and inside(session, dropped, zones["aside"])
        assert attr(session, dropped, "agent_context") == "aside"
        listing = session.run("agent_bridge.context", "s1")
        assert listing["counts"] == {"added": 0, "read": 0, "changed": 0, "aside": 2, "decision": 0, "idea": 0}
        assert session.run("agent_bridge.context")["counts"]["aside"] == 2, "the latest conversation by default"
    finally:
        session.shutdown()


def test_read_log_dedupes_places_fades_and_shares_one_undo_step():
    folder = project("ctx-reads")
    session, bridge, section = headless(folder)
    try:
        zone = bridge.context.zones(section)["read"]
        before = len(session.undo.stack)
        assert read(bridge, "Read", file_path=str(folder / "a.py"), offset=3, limit=2)["logged"] == 1
        read(bridge, "Read", file_path=str(folder / "a.py"))
        read(bridge, "Grep", pattern="TODO", path=str(folder))
        read(bridge, "Glob", pattern="**/*.md")
        read(bridge, "WebFetch", url="https://example.com/docs/page")
        read(bridge, "WebSearch", query="pyside6 opengl")
        assert read(bridge, "Bash", command="ls") == {"recorded": True}, "other tools leave no card"
        cards = session.scene.children_of(zone)
        assert len(cards) == 5, cards
        card = cards[0]
        assert attr(session, card, "agent_item") and attr(session, card, "agent_context") == "read"
        assert attr(session, card, "agent_reads") == 2 and attr(session, card, "agent_source") == "a.py"
        text = attr(session, card, "text")
        assert text.startswith("a.py ") and " project " in text and text.rstrip().endswith("2×"), text
        assert "\n" not in text and attr(session, card, "font_family") == "monospace", "one line"
        assert "Tools for the board." in attr(session, card, "agent_summary")
        texts = [attr(session, c, "text") for c in cards[1:]]
        assert texts[0].startswith('grep "TODO"') and "in project" in texts[0]
        assert texts[1].startswith('find "**/*.md"')
        assert texts[2].startswith("example.com") and "/docs/page" in texts[2]
        assert texts[3].startswith("web search") and "pyside6 opengl" in texts[3]
        assert all(inside(session, c, zone) for c in cards), "the zone grew to fit"
        assert len(session.undo.stack) == before + 1 and session.undo.undo_label() == "Agent: read log"
        # A user's edit in between: the next read is a step of its own.
        session.run("create_note", "mine", [5000.0, 5000.0])
        read(bridge, "Read", file_path=str(folder / "notes.md"))
        assert len(session.undo.stack) == before + 3 and session.undo.undo_label() == "Agent: read log"
        # Many reads: one column of rows; past twelve, the rest fold into "+N more".
        for index in range(12):
            read(bridge, "WebSearch", query=f"query {index}")
        children = session.scene.children_of(zone)
        more = [c for c in children if attr(session, c, "agent_kind") == "more"]
        rows = [c for c in children if c not in more]
        shown = [c for c in rows if attr(session, c, "visibility", 1)]
        assert len(rows) == 18 and len(shown) == 12 and len(more) == 1
        assert attr(session, more[0], "text").startswith("+6 more")
        assert len({round(session.world_bounds(c)[0]) for c in shown}) == 1, "one column"
        assert all(attr(session, c, "opacity", 1.0) == 1.0 for c in shown), "no fading"
        zone_box = session.world_bounds(zone)
        assert zone_box[3] < 12 * 40 + 120, "the zone fits the shown rows, not every row"
        assert bridge.context.toggle_rows([zone], True) == [zone]
        assert all(attr(session, c, "visibility", 1) for c in rows)
        assert attr(session, more[0], "text").startswith("show fewer")
        assert session.world_bounds(zone)[3] > zone_box[3]
        bridge.context.toggle_rows([zone], False)
        assert len([c for c in rows if attr(session, c, "visibility", 1)]) == 12
        session.undo.undo()
        assert len(session.scene.children_of(zone)) == 5, "one undo takes back notes.md and the searches after it"
    finally:
        session.shutdown()


def test_read_log_waits_while_another_board_is_open():
    folder = project("ctx-wait")
    session, bridge, section = headless(folder)
    try:
        board = bridge.sessions["s1"]["board"]
        bridge.sessions["s1"]["board"] = {"kind": "file", "path": str(folder / "elsewhere.pxref")}
        assert read(bridge, "Read", file_path=str(folder / "a.py"))["waiting"] == 1
        bridge.sessions["s1"]["board"] = board
        read(bridge, "Grep", pattern="x")
        assert len(session.scene.children_of(bridge.context.zones(section)["read"])) == 2
    finally:
        session.shutdown()


def test_delta_reports_changes_once_and_stays_short():
    folder = project("ctx-delta")
    session, bridge, section = headless(folder)
    try:
        zones = bridge.context.zones(section)
        read(bridge, "Read", file_path=str(folder / "a.py"))
        read(bridge, "Read", file_path=str(folder / "notes.md"))
        note = session.run("create_note", "Use the blue palette", [-500.0, -500.0])
        session.run("move_nodes", [note], zones["added"], None, "into")
        code = session.run("create_code", "def g():\n    pass\n", [-500.0, -300.0], "python")
        session.run("agent_bridge.context_add", [code])
        session.selection.set([code])
        delta = bridge.handle("context.delta", {"session_id": "s1", "selection": True})
        text = delta["text"]
        assert delta["added"] == 2 and "Added to the agent context on the board" in text
        assert "Use the blue palette (small)" in text and "python · def g(): · 2 lines" in text
        assert "The user has these items selected" in text and "Read a.py" not in text.split("selected")[0]
        assert bridge.handle("context.delta", {"session_id": "s1"})["text"] == "", "told once"

        # Set aside, and files changed since they were read (the agent's own edit isn't news).
        card = bridge.context.find_card(section, f"file:{(folder / 'a.py').as_posix()}")
        session.run("agent_bridge.context_aside", [note, card])
        time.sleep(0.02)
        (folder / "notes.md").write_text("# Plan\n\n- two\n", encoding="utf-8")
        (folder / "a.py").write_text("x = 2\n", encoding="utf-8")
        delta = bridge.handle("context.delta", {"session_id": "s1"})
        assert delta["aside"] == 2 and "don't rely on these" in delta["text"] and "- Note" in delta["text"]
        assert delta["changed"] == 1 and "- notes.md" in delta["text"], "a.py is set aside: not reported"
        time.sleep(0.02)
        (folder / "notes.md").write_text("# Plan\n\n- three\n", encoding="utf-8")
        read(bridge, "Write", file_path=str(folder / "notes.md"))
        assert bridge.handle("context.delta", {"session_id": "s1"})["text"] == ""

        # Lots added at once: at most 4,000 characters, with "+N more".
        notes = [session.run("create_note", f"idea {i} " + "words " * 30, [0.0, 4000.0 + 80 * i]) for i in range(60)]
        session.run("agent_bridge.context_add", notes)
        text = bridge.handle("context.delta", {"session_id": "s1", "selection": True})["text"]
        assert len(text) <= agent_context.DELTA_LIMIT and any(line.endswith(" more") for line in text.splitlines())
        assert bridge.handle("context.delta", {"session_id": "nobody"})["text"] == ""
    finally:
        session.shutdown()


def test_context_list_and_get():
    folder = project("ctx-get")
    session, bridge, section = headless(folder)
    try:
        read(bridge, "Read", file_path=str(folder / "a.py"), offset=3, limit=2)
        (folder / "big.txt").write_text(("line" + "x" * 195 + "\n") * 20000, encoding="utf-8")
        created = bridge.handle("board.add", {"items": [{"kind": "file", "path": "big.txt"},
                                                        {"kind": "markdown", "markdown": "# Hello\nworld"}]})
        big, markdown = (c["name"] for c in created["created"])
        session.run("agent_bridge.context_add", [big, markdown])
        listing = bridge.handle("context.list", {"session": "s1"})
        states = [e["state"] for e in listing["items"]]
        assert states == ["added", "added", "read"] and listing["counts"] == {
            "added": 2, "read": 1, "changed": 0, "aside": 0, "decision": 0, "idea": 0}
        entry = next(e for e in listing["items"] if e["name"] == big)
        assert entry["size"] in ("small", "medium", "large") and entry["source"].startswith("big.txt")
        card = next(e for e in listing["items"] if e["state"] == "read")
        got = bridge.handle("context.get", {"session": "s1", "node": card["id"]})
        assert got["content"] == "def f():\n    return 1\n" and got["from"] == "file"
        got = bridge.handle("context.get", {"session": "s1", "node": big})
        assert got["content"].startswith("linexx") and "shortened to 40,000 characters" in got["content"]
        assert bridge.handle("context.get", {"session": "s1", "node": markdown})["content"] == "# Hello\nworld"
        try:
            bridge.handle("context.get", {"session": "s1"})
        except Exception as exc:  # noqa: BLE001
            assert "Give the node" in str(exc)
        else:
            raise AssertionError("context.get needs a node")
    finally:
        session.shutdown()


def test_summaries_without_a_model():
    folder = project("ctx-summary")
    session, _bridge, _section = headless(folder)
    try:
        assert agent_context.size_label(10) == "small" and agent_context.size_label(5000) == "medium"
        assert agent_context.size_label(9000) == "large" and agent_context.size_label(0) == ""
        summary, tokens = agent_context.file_summary(folder / "a.py")
        assert summary == "Tools for the board. · 4 lines" and tokens > 0
        assert agent_context.file_summary(folder / "notes.md")[0].startswith("Plan · ")
        assert agent_context.file_summary(folder / "a.py", 3, 4)[0] == "def f(): · lines 3–4"
        md = session.run("create_markdown", "# Title here\n\ntext", [0.0, 0.0])
        assert agent_context.summarize(session, md)[0].startswith("Title here")
        code = session.run("create_code", "\n# helper\nimport os\n", [0.0, 0.0], "python")
        assert agent_context.summarize(session, code)[0] == "python · helper · 3 lines"
    finally:
        session.shutdown()


def test_copies_are_the_users_and_follow_their_zone():
    folder = project("ctx-copies")
    session, bridge, section = headless(folder)
    try:
        zones = bridge.context.zones(section)
        made = bridge.handle("board.add", {"items": [{"kind": "note", "text": "agent note"}]})["created"][0]["name"]
        copy = session.run("duplicate", [made], (30.0, 30.0))[0]
        assert attr(session, made, "agent_item") and not attr(session, copy, "agent_item", False)
        assert not attr(session, copy, "agent_session", "")
        note = session.run("create_note", "keep", [-700.0, -700.0])
        session.run("move_nodes", [note], zones["added"], None, "into")
        twin = session.run("duplicate", [note], (10.0, 10.0))[0]
        assert session.scene.get_node(twin).parent == zones["added"] and attr(session, twin, "agent_context") == "added"
        zone_copy = session.run("duplicate", [zones["read"]], (0.0, 900.0))[0]
        assert attr(session, zone_copy, "agent_zone", "none") == "none", "a copied zone is a plain backdrop"
        assert set(bridge.context.zones(section).values()) == set(zones.values())
    finally:
        session.shutdown()


def test_in_the_app_drag_into_a_zone_rings_and_snapshot_cleanup():
    from pixelref.builtins.agent_bridge import ui as bridge_ui

    folder = project("ctx-app")
    h = make()
    try:
        h.session.plugins.set_enabled("agent_bridge", True)
        bridge = h.service("agent_bridge")
        section = bridge.handle("session.begin", {"session_id": "s1", "project_dir": str(folder)})["section"]["name"]
        zone = bridge.context.zones(section)["added"]
        note = h.run("create_note", "drag me", [-600.0, -200.0])
        loose = h.run("create_note", "ringed", [-600.0, 200.0])
        h.run("agent_bridge.context_add", [loose])
        h.refresh()
        h.run("frame", [note, zone])
        h.refresh()
        box, target = h.session.world_bounds(note), h.session.world_bounds(zone)
        start = h.vp(box[0] + box[2] / 2, box[1] + box[3] / 2)
        end = h.vp(target[0] + target[2] / 2, target[1] + target[3] / 2)
        h.drag(start, end)
        h.refresh()
        assert h.parent_of(note) == zone and h.attr(note, "agent_context") == "added"
        rings = bridge_ui.ContextRings(type("UI", (), {"session": h.session, "canvas": h.app.canvas})(), bridge)
        assert rings.items() == [(loose, "added")], "zone members show by their place, others by a ring"
        h.app.active_view().grab()  # the overlays paint
        assert h.app.actions.get("agent.context_add") is not None

        folder_path = bridge_ui.snapshot_folder()
        old, new = folder_path / "snapshot-old.png", folder_path / "snapshot-new.png"
        old.write_bytes(b"x")
        new.write_bytes(b"x")
        os.utime(old, (time.time() - 7200, time.time() - 7200))
        assert bridge_ui.clean_snapshots() == 1 and not old.exists() and new.exists()
        h.session.plugins.set_enabled("agent_bridge", False)
        assert not new.exists(), "switched off: every snapshot is deleted"
    finally:
        h.session.settings.remove("plugins/enabled")
        h.session.settings.remove("plugins/disabled")
        h.close()


def test_older_cards_become_rows_and_the_menu_shows_every_row():
    folder = project("ctx-upgrade")
    session, bridge, section = headless(folder)
    try:
        zone = bridge.context.zones(section)["read"]
        read(bridge, "Read", file_path=str(folder / "a.py"))
        card = session.scene.children_of(zone)[0]
        # As a card made before the list rows looked.
        session.scene.set_attrs(card, {"agent_label": "", "agent_where": "", "agent_kind": "",
                                       "text": "Read · a.py\nproject/a.py · whole file\ncompacted"})
        read(bridge, "Grep", pattern="TODO")
        text = attr(session, card, "text")
        assert text.startswith("a.py ") and "compacted" in text and "\n" not in text, text
        for index in range(14):
            read(bridge, "WebSearch", query=f"query {index}")
        session.selection.set([card])
        assert session.run("agent_bridge.context_rows", expanded=True) == [zone]
        assert all(attr(session, c, "visibility", 1) for c in session.scene.children_of(zone))
        session.run("agent_bridge.context_rows", expanded=False)
        assert not all(attr(session, c, "visibility", 1) for c in session.scene.children_of(zone))
    finally:
        session.shutdown()


def test_decisions_and_ideas_carry_over_and_clear_ideas():
    folder = project("ctx-decisions-ideas")
    session, bridge, section = headless(folder)
    try:
        zones = bridge.context.zones(section)
        assert "decision" in zones and "idea" in zones

        dec = session.run("create_note", "Use Choice A: private app-data boards", [-800.0, -800.0])
        session.run("move_nodes", [dec], zones["decision"], None, "into")
        idea1 = session.run("create_note", "Add keyboard shortcut for feedback", [-800.0, -700.0])
        idea2 = session.run("create_note", "Export session summary as markdown", [-800.0, -600.0])
        session.run("move_nodes", [idea1], zones["idea"], None, "into")
        session.run("move_nodes", [idea2], zones["idea"], None, "into")

        # Decisions go into delta; parked ideas do not cost prompt tokens.
        delta = bridge.handle("context.delta", {"session_id": "s1"})
        assert delta["settled"] == 1
        assert "Decisions recorded on the board" in delta["text"]
        assert "Use Choice A" in delta["text"]
        assert "keyboard shortcut" not in delta["text"]
        # Second prompt does not repeat the decision.
        assert bridge.handle("context.delta", {"session_id": "s1"})["settled"] == 0

        # PreCompact preserves settled decisions.
        compact = bridge.handle("hook.pre_compact", {"session_id": "s1", "trigger": "auto"})
        assert "settled decisions" in compact["instructions"] and "Use Choice A" in compact["instructions"]

        # Carry-over to a new session board preserves Decisions and Ideas.
        bridge.handle("session.seed", {"session_id": "s2", "from_session": "s1", "recap": ""})
        begun = bridge.handle("session.begin", {"session_id": "s2", "project_dir": str(folder), "source": "startup"})
        assert begun["carried"] == 3
        assert any("[Decision] Use Choice A" in e["summary"] for e in begun["added"])
        assert not any("keyboard shortcut" in e["summary"] for e in begun["added"]), "ideas stay parked at 0 tokens"

        new_zones = bridge.context.zones(begun["section"]["name"])
        assert len(session.scene.children_of(new_zones["decision"])) == 1
        assert len(session.scene.children_of(new_zones["idea"])) == 2

        # Clearing old ideas: keep newest 1, then clear all.
        removed_one = session.run("agent_bridge.clear_ideas", 1)
        assert len(removed_one) == 1
        assert len(session.scene.children_of(new_zones["idea"])) == 1
        removed_rest = session.run("agent_bridge.clear_ideas")
        assert len(removed_rest) == 1
        assert session.scene.children_of(new_zones["idea"]) == []
    finally:
        session.shutdown()


def test_anchored_visual_feedback_sends_once_tracks_edits_and_resolves():
    folder = project("ctx-feedback")
    session, bridge, section = headless(folder)
    try:
        session.run("load_plugin", "links")
        created = bridge.handle("board.add", {"items": [
            {"kind": "file", "path": "a.py", "start_line": 1, "end_line": 4, "summary": "sample file"}
        ]})["created"]
        code_card = created[0]["name"]

        # Create an anchored feedback note on the code card.
        fb = session.run("agent_bridge.add_feedback", code_card, "Handle None input here")
        note = fb["note"]
        assert fb["target"] == code_card and fb["link"]
        assert attr(session, note, "agent_feedback") == "pending"

        # First delta delivers the feedback anchored to the file/lines and marks it sent.
        delta1 = bridge.handle("context.delta", {"session_id": "s1"})
        assert delta1["feedback"] == 1
        assert "Anchored feedback notes on the board" in delta1["text"]
        assert "a.py:1-4" in delta1["text"] and "Handle None input here" in delta1["text"]
        assert attr(session, note, "agent_feedback") == "sent"

        # Unchanged feedback is not repeated.
        delta2 = bridge.handle("context.delta", {"session_id": "s1"})
        assert delta2["feedback"] == 0 and "Handle None input here" not in delta2["text"]

        # Editing the note re-triggers delivery with the updated text.
        session.run("set_attr", note, "text", "Handle None and empty list here")
        delta3 = bridge.handle("context.delta", {"session_id": "s1"})
        assert delta3["feedback"] == 1 and "Handle None and empty list here" in delta3["text"]

        # Resolving the note silences it permanently.
        resolved = session.run("agent_bridge.resolve_feedback", [note])
        assert resolved == [note] and attr(session, note, "agent_feedback") == "resolved"
        session.run("set_attr", note, "text", "Changed after resolve")
        assert bridge.handle("context.delta", {"session_id": "s1"})["feedback"] == 0
    finally:
        session.shutdown()
