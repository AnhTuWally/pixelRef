"""The Agent Board bridge (builtins/agent_bridge): its socket, the board ops, ownership and the launch line."""

from __future__ import annotations

import json
import os
import threading

from harness import APP, TMP, make
from PySide6.QtCore import QPoint

# Never the real socket: a pixelRef the developer has open may be listening on it.
os.environ["PIXELREF_AGENT_SOCKET"] = str(TMP / "agent-test.sock")

from pixelref.builtins.agent_bridge import launch, protocol  # noqa: E402
from pixelref.builtins.agent_bridge.listener import Listener  # noqa: E402


def in_thread(fn):  # noqa: ANN001, ANN201
    """Run a blocking client call while the GUI thread keeps serving the socket."""
    box: dict = {}

    def target() -> None:
        try:
            box["value"] = fn()
        except BaseException as exc:  # noqa: BLE001
            box["error"] = exc

    thread = threading.Thread(target=target)
    thread.start()
    while thread.is_alive():
        APP.processEvents()
        thread.join(0.005)
    if "error" in box:
        raise box["error"]
    return box["value"]


def project(name: str = "proj"):  # noqa: ANN201
    folder = TMP / name
    folder.mkdir(exist_ok=True)
    (folder / "a.py").write_text("one\ntwo\ndef f():\n    return 1\nfive\n", encoding="utf-8")
    return folder


def test_protocol_round_trip_needs_the_token():
    socket = str(TMP / "round-trip.sock")
    seen = []
    listener = Listener(lambda op, args: seen.append((op, args)) or {"echo": args}, socket=socket)
    assert listener.start()
    try:
        assert oct(os.stat(protocol.token_path(socket)).st_mode & 0o777) == "0o600"
        reply = in_thread(lambda: protocol.request("ping", {"x": 1}, socket=socket))
        assert reply == {"ok": True, "result": {"echo": {"x": 1}}} and seen == [("ping", {"x": 1})]
        good = listener.token
        listener.token = "0" * 64  # the client still reads the old token from the file
        bad = in_thread(lambda: protocol.request("ping", {}, socket=socket))
        assert not bad["ok"] and "token" in bad["error"] and len(seen) == 1
        listener.token = good
    finally:
        listener.close()
    assert not os.path.exists(socket) and not os.path.exists(protocol.token_path(socket))
    try:
        protocol.request("ping", socket=socket, timeout=0.3)
    except protocol.BridgeUnavailable:
        pass
    else:
        raise AssertionError("no bridge: BridgeUnavailable")


def test_board_ops_place_badge_and_keep_the_selection():
    folder = project()
    h = make()
    try:
        h.session.plugins.set_enabled("agent_bridge", True)
        bridge = h.service("agent_bridge")
        assert bridge.listener is not None and os.path.exists(os.environ["PIXELREF_AGENT_SOCKET"])
        # Through the socket, like the hooks and the MCP server.
        begun = in_thread(lambda: protocol.call("session.begin", {"session_id": "s1", "project_dir": str(folder),
                                                                   "name": "First chat"}, timeout=10))
        assert begun["board_name"] == "Agent – proj – First chat" and begun["section"]["title"] == "First chat"
        assert not (folder / ".pixelref").exists(), "private session boards never touch the project repo"
        section = begun["section"]["name"]
        assert h.attr(section, "agent_section") and h.attr(section, "agent_session") == "s1"

        mine = h.run("create_note", "the user's note", [-800.0, -800.0])
        h.select([mine])
        created = bridge.handle("board.add", {"items": [
            {"kind": "file", "path": "a.py", "start_line": 3, "end_line": 4, "summary": "the function"},
            {"kind": "note", "text": "a thought"},
            {"kind": "markdown", "markdown": "# Plan\n- one"},
            {"kind": "url", "url": "https://example.com/page", "title": "Example"},
        ]})["created"]
        names = [c["name"] for c in created]
        assert h.sel() == [mine], "the user's selection is back"
        assert h.undo_label() == "Agent: add 4 items"
        code = names[0]
        assert h.type_of(code) == "annotation_code" and h.attr(code, "code") == "def f():\n    return 1"
        assert h.attr(code, "agent_source") == "a.py:3-4" and h.attr(code, "agent_summary") == "the function"
        assert all(h.parent_of(n) == section and h.attr(n, "agent_item") for n in names)
        assert h.attr(names[3], "agent_source") == "https://example.com/page" and names[3] == "Example"
        h.refresh()
        boxes = [h.session.world_bounds(n) for n in names]
        assert all(abs(b[1] - boxes[0][1]) < 0.01 for b in boxes), "one row"
        assert all(a[0] + a[2] < b[0] for a, b in zip(boxes, boxes[1:])), "left to right, not overlapping"
        frame = h.session.world_bounds(section)
        assert frame[0] + frame[2] >= boxes[-1][0] + boxes[-1][2], "the section grew to fit"

        # A user's edit makes the item theirs; the agent may then change it only while it is selected.
        h.run("set_attrs", code, {"translate": [60.0, 120.0]})
        assert not h.attr(code, "agent_item") and h.attr(names[1], "agent_item")
        for op, args in (("board.update", {"node": code, "code": "x = 1"}), ("board.remove", {"nodes": [code]})):
            try:
                bridge.handle(op, args)
            except Exception as exc:  # noqa: BLE001
                assert "belongs to the user" in str(exc)
            else:
                raise AssertionError(f"{op} must refuse the user's item")
        # Dragging on the canvas counts too (and undo isn't an edit of the user's).
        plan = names[2]
        h.refresh()
        h.run("frame", [plan])
        h.refresh()
        box = h.session.world_bounds(plan)
        start = h.vp(box[0] + box[2] / 2, box[1] + box[3] / 2)
        h.drag(start, start + QPoint(60, 40))
        h.refresh()
        assert h.session.world_bounds(plan)[0] != box[0] and not h.attr(plan, "agent_item")
        h.undo()
        assert h.attr(plan, "agent_item") and h.session.world_bounds(plan)[0] == box[0]
        h.select([code])
        assert bridge.handle("board.update", {"node": code, "code": "x = 1"})["updated"] == ["code"]
        assert h.attr(code, "code") == "x = 1" and h.sel() == [code]
        assert bridge.handle("board.update", {"node": names[1], "text": "changed"})["updated"] == ["text"]
        assert h.attr(names[1], "agent_item"), "the agent's own edits don't take its items away"
        bridge.handle("board.remove", {"nodes": [names[1]]})
        assert not h.has(names[1])
        h.undo()
        assert h.has(names[1]), "one undo step brings it back"

        # The selection, briefly: small even for many items.
        notes = [h.run("create_note", f"note {i}\n" + "words " * 80, [0.0, 2000.0 + 60 * i]) for i in range(40)]
        h.select(notes)
        brief = bridge.handle("context.selection", {"detail": "brief"})
        assert brief["count"] == 40 and brief["more"] > 0 and len(brief["text"]) <= 1600
        assert f"+{brief['more']} more" in brief["text"]
        full = bridge.handle("context.selection", {"detail": "full"})
        assert len(full["items"]) == 40 and "words" in full["items"][0]["excerpt"]
        assert bridge.handle("ping", {})["current"] == "s1"

        h.session.plugins.set_enabled("agent_bridge", False)
        assert not os.path.exists(os.environ["PIXELREF_AGENT_SOCKET"]), "switched off: the socket is gone"
        assert not os.path.exists(protocol.token_path()), "and its token"
    finally:
        h.session.settings.remove("plugins/enabled")
        h.session.settings.remove("plugins/disabled")
        h.close()


def test_headless_ops_and_refusals():
    from pixelref.core.session import Session
    from pixelref.core.settings import MemorySettings

    folder = project("headless")
    session = Session(settings=MemorySettings(), make_current=False).start()
    try:
        session.run("load_plugin", "agent_bridge")
        bridge = session.services.get("agent_bridge")
        for op, args, words in (("board.add", {"items": [{"kind": "note", "text": "x"}]}, "No agent conversation"),
                                ("nope", {}, "Unknown op")):
            try:
                bridge.handle(op, args)
            except Exception as exc:  # noqa: BLE001
                assert words in str(exc), str(exc)
            else:
                raise AssertionError(op)
        bridge.handle("session.begin", {"session_id": "h1", "project_dir": str(folder)})
        made = bridge.handle("board.add", {"items": [{"kind": "code", "code": "print(1)", "language": "py"}]})
        name = made["created"][0]["name"]
        assert session.scene.get_node(name).attrs["language"] == "python"
        try:
            bridge.handle("board.snapshot", {})
        except Exception as exc:  # noqa: BLE001
            assert "pixelRef window" in str(exc)
        else:
            raise AssertionError("snapshot needs the window")
        try:
            bridge.handle("board.add", {"items": [{"kind": "file", "path": "missing.py"}]})
        except Exception as exc:  # noqa: BLE001
            assert "No such file" in str(exc)
        else:
            raise AssertionError("missing file")
        assert session.undo.undo_label() == "Agent: add 1 item", "a refused op leaves no undo step"

        # Compact batch & list responses save tokens.
        batched = bridge.handle("board.batch", {
            "compact": True,
            "operations": [{"op": "add", "items": [{"kind": "note", "text": "compact note", "title": "Compact"}]}],
        })
        assert batched == {"ok": True, "count": 1, "created": ["Compact"]}
        listed = bridge.handle("board.list", {"compact": True})
        assert isinstance(listed["items"], list) and any("Compact" in line for line in listed["items"])

        # Semantic board_present creates colour-coded topics, files, backdrops, and links in one call.
        presented = bridge.handle("board.present", {
            "topics": [
                {"title": "Auth Flow", "bullets": ["JWT cookie", "Refresh rotation"], "files": ["a.py:1-4"]},
                {"title": "Risks", "bullets": ["Clock skew"], "links_to": [{"target": "Auth Flow", "label": "mitigates"}]},
            ],
        })
        assert presented["ok"] is True and len(presented["backdrops"]) == 2 and len(presented["created"]) == 3
    finally:
        session.shutdown()


def test_launch_command_attaches_the_board_for_one_session():
    argv = launch.claude_command("/work/my project", session_id="1111", name="Chat")
    assert argv[0] == "claude" and argv[argv.index("--session-id") + 1] == "1111"
    assert argv[argv.index("-n") + 1] == "Chat"
    settings = json.loads(argv[argv.index("--settings") + 1])
    assert set(settings["hooks"]) == {"SessionStart", "UserPromptSubmit", "PostToolUse", "PreCompact", "SessionEnd"}
    assert settings["hooks"]["PostToolUse"][0]["matcher"] == \
        "Read|Grep|Glob|WebFetch|WebSearch|Edit|Write|MultiEdit|NotebookEdit"
    start = settings["hooks"]["SessionStart"][0]["hooks"][0]["command"]
    assert "agent-hook session-start --socket" in start and protocol.socket_path() in start
    assert "agent-hook statusline" in settings["statusLine"]["command"]
    server = json.loads(argv[argv.index("--mcp-config") + 1])["mcpServers"][launch.MCP_SERVER_NAME]
    args = server["args"]
    assert "mcp" in args and args[args.index("--agent-socket") + 1] == protocol.socket_path()
    assert args[args.index("--agent-project") + 1] == "/work/my project" and "--agent-session" in args
    assert argv[argv.index("--append-system-prompt-file") + 1].endswith("agent_instructions.txt")
    assert launch.pixelref_cli()[1:] == ["-m", "pixelref"]

    resumed = launch.claude_command("/work", session_id="2222", name="", resume="1111")
    assert resumed[resumed.index("--resume") + 1] == "1111" and "--session-id" not in resumed and "-n" not in resumed
    forked = launch.claude_command("/work", session_id="2222", name="x", resume="1111", fork=True,
                                   initial_prompt="--hello")
    assert "--fork-session" in forked and forked[forked.index("--session-id") + 1] == "2222"
    assert forked[-2:] == ["--", "--hello"]
