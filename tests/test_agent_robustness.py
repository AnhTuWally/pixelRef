"""The Agent panel and bridge when things around them go: a closed canvas view, a second pixelRef on
the same address, a terminal without mouse support, and full paths in the terminal."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

from harness import APP, TMP, make
from PySide6.QtCore import QEvent
from shiboken6 import isValid

from pixelref.builtins.agent_bridge import protocol
from pixelref.builtins.agent_bridge.listener import Listener
from pixelref.builtins.agent_panel import terminal_view
from pixelref.builtins.agent_panel import ui as panel_ui

REPO = Path(__file__).resolve().parents[1]


# ---- The canvas prompt bar outlives the view it is on ------------------------------------------------


def close_view_with_the_bar(h):  # noqa: ANN001, ANN201
    """Split the canvas, put the bar with typed text on the new view, and close that view."""
    first = h.app.active_view()
    second = h.app.views[h.app.run_command("wm.split_view", "right")]
    APP.processEvents()
    service = h.service("agent_panel")
    service.controller.session_started.emit({"session_id": "x"})  # puts the bar on the active view
    bar = service.canvas_prompt
    assert bar.parentWidget() is second.viewport() and second is not first
    bar.input.setText("half a question")
    h.app.run_command("wm.close_view", second.view_name)
    APP.sendPostedEvents(None, QEvent.DeferredDelete)
    APP.processEvents()
    assert not isValid(second), "the view is gone"
    return first


def in_app(monkeypatch):  # noqa: ANN001, ANN201
    from PySide6.QtWidgets import QWidget

    monkeypatch.setattr(terminal_view, "make_web_view", lambda parent, _bridge: QWidget(parent))
    h = make()
    assert h.run("load_plugin", "agent_panel")
    return h


def leave(h) -> None:  # noqa: ANN001
    for plugin in ("agent_panel", "agent_bridge"):
        try:
            h.run("unload_plugin", plugin)
        except Exception:  # noqa: BLE001
            pass
    h.close()


def test_closing_the_view_with_the_prompt_bar_keeps_the_board_working(monkeypatch):
    h = in_app(monkeypatch)
    try:
        first = close_view_with_the_bar(h)
        note = h.run("create_note", "still works", [0.0, 0.0])
        assert h.has(note) and h.sel() == [note]
        h.undo()
        assert not h.has(note)
        bar = h.service("agent_panel").canvas_prompt
        assert isValid(bar) and bar.parentWidget() is first.viewport()
        assert bar.input.text() == "half a question", "what was typed moved along"
    finally:
        leave(h)


def test_agent_reads_are_laid_out_after_a_view_closed(monkeypatch):
    h = in_app(monkeypatch)
    try:
        folder = TMP / "robust-reads"
        folder.mkdir(exist_ok=True)
        for name in ("a.py", "b.py", "c.py"):
            (folder / name).write_text("x = 1\n" * 40, encoding="utf-8")
        close_view_with_the_bar(h)
        bridge = h.service("agent_bridge")
        bridge.handle("session.begin", {"session_id": "s1", "project_dir": str(folder)})
        bridge.handle("board.open", {"session": "s1"})
        for name in ("a.py", "b.py", "c.py"):
            bridge.handle("hook.post_tool_use", {"session_id": "s1", "tool_name": "Read",
                                                 "tool_input": {"file_path": str(folder / name)}})
        h.refresh()
        zone = bridge.context.zones(bridge.sessions["s1"]["section"])["read"]
        rows = [n for n in h.scene.children_of(zone) if h.attr(n, "agent_kind") == "read"]
        assert len(rows) == 3 and all(h.attr(n, "background_color") for n in rows), "styled, inside Agent read"
        tops = sorted((b[1], b[1] + b[3]) for b in map(h.session.world_bounds, rows))
        assert all(a[1] <= b[0] + 0.01 for a, b in zip(tops, tops[1:])), "not on top of each other"
        assert not [n for n in h.scene.children_of(None) if h.type_of(n) == "annotation_text"], "no loose notes"
    finally:
        leave(h)


# ---- Two pixelRefs, one address ----------------------------------------------------------------------


def default_listener(monkeypatch, name: str) -> Listener:  # noqa: ANN001
    monkeypatch.setenv(protocol.SOCKET_ENV, str(TMP / name))
    return Listener(lambda op, args: {"op": op})


def test_a_second_pixelref_leaves_the_first_ones_connection_alone(monkeypatch):
    first = default_listener(monkeypatch, "two.sock")
    assert first.start()
    second = None
    try:
        token = Path(protocol.token_path(first.address)).read_text(encoding="utf-8")
        second = default_listener(monkeypatch, "two.sock")
        assert second.start(), "it gets an address of its own"
        assert second.address != first.address and protocol.socket_path() == second.address
        assert protocol.read_token(second.address) == second.token
        assert protocol.read_token(first.address) == token == first.token
        second.close()
        assert protocol.read_token(first.address) == token, "and leaves the first one's token file on closing"
        assert protocol.socket_path() == first.address
    finally:
        if second is not None:
            second.close()
        first.close()
    assert not os.path.exists(protocol.token_path(first.address))


def test_closing_keeps_a_token_file_someone_else_wrote():
    listener = Listener(lambda op, args: None, socket=str(TMP / "taken.sock"))
    assert listener.start()
    listener.token_file.write_text("another pixelRef's", encoding="utf-8")
    listener.close()
    assert listener.token_file.read_text(encoding="utf-8") == "another pixelRef's"
    listener.token_file.unlink()


def test_switching_the_bridge_off_and_on_keeps_its_address(monkeypatch):
    from test_agent_bridge import in_thread

    for _ in range(3):
        listener = default_listener(monkeypatch, "again.sock")
        wanted = protocol.socket_path()
        assert listener.start() and listener.address == wanted
        assert in_thread(lambda: protocol.request("ping", socket=wanted))["ok"]
        listener.close()


def test_a_missing_token_is_not_reported_as_not_running():
    listener = Listener(lambda op, args: None, socket=str(TMP / "lost.sock"))
    assert listener.start()
    try:
        listener.token_file.unlink()
        for socket, words in ((listener.address, "token file"), (str(TMP / "nobody.sock"), "isn't running")):
            try:
                protocol.request("ping", socket=socket, timeout=0.5)
            except protocol.BridgeUnavailable as exc:
                assert words in str(exc)
            else:
                raise AssertionError("BridgeUnavailable")
    finally:
        listener.close()


def test_the_tests_never_use_the_real_address():
    """Set by the harness for every test process: a pixelRef the user has open may be listening."""
    from pixelref.ui.single_instance import server_name

    assert server_name() not in os.environ[protocol.SOCKET_ENV]


# ---- Scrolling ---------------------------------------------------------------------------------------


def test_only_claude_on_windows_10_uses_the_classic_screen():
    key = panel_ui.CLASSIC_SCREEN_ENV
    assert key == "CLAUDE_CODE_DISABLE_ALTERNATE_SCREEN"
    assert panel_ui.scrolling_env("claude", {}, windows_build=19045) == {key: "1"}
    assert panel_ui.scrolling_env("claude", {key: "0"}, windows_build=19045) == {}, "the user's own choice stays"
    assert panel_ui.scrolling_env("claude", {}, windows_build=22631) == {}
    assert panel_ui.scrolling_env("claude", {}, windows_build=0) == {}, "not Windows"
    assert panel_ui.scrolling_env("codex", {}, windows_build=19045) == {}


# ---- Links to files in the terminal ------------------------------------------------------------------


def file_links(text: str) -> list[str]:
    """What the page's own link matcher (terminal/glue.js) finds in ``text``."""
    from PySide6.QtQml import QJSEngine

    source = Path(terminal_view.__file__).with_name("terminal").joinpath("glue.js").read_text(encoding="utf-8")
    parts = [re.search(rf"^  function {name}\(.*?^  }}$", source, re.S | re.M).group(0)
             for name in ("escapeRegex", "buildFileLinkRegex")]
    engine = QJSEngine()
    find = engine.evaluate("(function (text) {" + "\n".join(parts) + """
        const regex = buildFileLinkRegex(["md", "py", "png"]);
        const out = []; let m;
        while ((m = regex.exec(text)) !== null) out.push(m[1] || m[2] || m[3] || m[4]);
        return out.join("\\n"); })""")
    assert not find.isError(), find.toString()
    result = find.call([engine.toScriptValue(text)])
    assert not result.isError(), result.toString()
    return [line for line in result.toString().split("\n") if line]


def test_whole_paths_are_links():
    for path in (r"C:\Users\me\notes\plan.md", "C:/Users/me/plan.md", r"\\server\share\a.md", r"src\ui\a.py:3",
                 "src/ui/a.py:3:7", "/home/u/a.md", "~/x/a.md", "../a.md", r"..\img\a.png", "./a.md", "a.md",
                 r"C:\Users\ME~1\AppData\a.md"):
        assert file_links(f"See {path} for more") == [path]
        assert file_links(f"({path})") == [path]
    assert file_links(r'"C:\My Docs\a.md"') == [r"C:\My Docs\a.md"]
    assert file_links("file:///C:/x/a.md") == ["file:///C:/x/a.md"]
    assert file_links("no files here, e.g. 3.14 or a.mdx") == []


def test_a_long_line_is_matched_quickly():
    import time

    start = time.monotonic()
    file_links("a.b-" * 512 + "/")
    file_links("ab\\" * 700)
    assert time.monotonic() - start < 20.0  # a pattern that backtracks takes minutes


# ---- The docs and render commands, and agents in another checkout --------------------------------------


OFFSCREEN_TOOL = """
import sys
from pixelref.core.settings import MemorySettings
from pixelref.ui import settings as user_settings

def chosen():
    settings = MemorySettings()
    settings.setValue("plugins/enabled", ["agent_panel", "agent_bridge"])
    return settings

user_settings.plugin_choices = user_settings.snapshot = chosen
from pixelref.builtins.agent_bridge import protocol
from pixelref.builtins.agent_bridge.listener import Listener
Listener.start = lambda self: print("LISTENING") or True
"""


def run_python(code: str, *flags: str, cwd: Path | None = None) -> subprocess.CompletedProcess:
    env = {**os.environ, "QT_QPA_PLATFORM": "offscreen", "PYTHONPATH": str(REPO)}
    return subprocess.run([sys.executable, *flags, "-c", code], cwd=cwd or REPO, env=env, capture_output=True,
                          text=True, encoding="utf-8", errors="replace", timeout=120)


def test_docs_lookups_have_the_agent_commands_but_never_listen():
    done = run_python(OFFSCREEN_TOOL + """
from pixelref.mcp_server import Server
server = Server()
assert server.docs.get("action:agent.start") is not None
assert server.docs.get("agent_bridge.show_board") is not None
assert not [name for name in sys.modules if "WebEngine" in name], "no browser for a lookup"
server.close()
print("DONE")
""")
    assert done.returncode == 0 and "DONE" in done.stdout, done.stderr
    assert "LISTENING" not in done.stdout + done.stderr


def test_a_render_never_listens_and_bakes_the_agents_properties_as_they_are():
    h = make()
    try:
        assert h.run("load_plugin", "agent_bridge")
        h.run("open_scene", str(REPO / "examples" / "templates" / "contact_sheet.pxref"))
        for node in list(h.scene.iter_nodes()):
            if node.node_type not in ("link", "connection"):
                h.scene.set_attrs(node.name, {"agent_item": True, "agent_session": "abc"})
        board = TMP / "agent_marks.pxref"
        h.run("save_scene", str(board))
    finally:
        leave(h)
    out = TMP / "agent_marks_out"
    inputs = REPO / "examples" / "templates" / "trinity.json"
    args = [str(board), "--inputs", str(inputs), "--format", "pxref", "--out", str(out)]
    done = run_python(OFFSCREEN_TOOL + f"""
from pixelref import render_cli
raise SystemExit(render_cli.main({args!r}))
""")
    assert done.returncode == 0, done.stderr
    assert "LISTENING" not in done.stdout + done.stderr
    baked = [json.loads(path.read_text(encoding="utf-8")) for path in out.iterdir()]
    marked = [node for board in baked for node in board["nodes"] if node["attrs"].get("agent_session")]
    assert marked
    # With the plugin off they would come out as properties the user had added by hand.
    assert not [node for node in marked if "agent_session" in node.get("dynamic", {})]


def test_the_agents_commands_run_this_copy_even_inside_another_checkout():
    from pixelref.builtins.agent_bridge import launch

    other = TMP / "other_checkout"
    (other / "pixelref").mkdir(parents=True)
    (other / "pixelref" / "__init__.py").write_text("", encoding="utf-8")
    (other / "pixelref" / "__main__.py").write_text("print('WRONG COPY')", encoding="utf-8")
    done = subprocess.run([*launch.pixelref_cli(), "shell", "--help"], cwd=other, capture_output=True, text=True,
                          env={**os.environ, **launch.cli_env()}, timeout=60)
    assert "WRONG COPY" not in done.stdout and done.returncode == 0, done.stderr


# ---- /clear and /resume in the agent's terminal ---------------------------------------------------------


def off_thread(fn, *args):  # noqa: ANN001, ANN002, ANN201
    """Run ``fn`` as the agent's own process would, while pixelRef's event loop answers it."""
    box: dict = {}
    thread = threading.Thread(target=lambda: box.update(result=fn(*args)))
    thread.start()
    deadline = time.monotonic() + 30
    while thread.is_alive() and time.monotonic() < deadline:
        APP.processEvents()
        thread.join(0.005)
    return box["result"]


def test_the_agents_tools_follow_clear_and_resume(monkeypatch):
    from pixelref import agent_hook
    from pixelref.mcp_server import Server

    h = in_app(monkeypatch)
    folder = TMP / "clear_project"
    folder.mkdir()
    monkeypatch.setenv("PIXELREF_AGENT_SESSION", "first")  # what pixelRef gives the agent it starts
    bridge = h.service("agent_bridge")
    recaps: list[str] = []
    h.app.events.on("agent.recap", lambda event: recaps.append(event.payload["session_id"]))
    h.session.events.on("agent.recap", lambda event: recaps.append(event.payload["session_id"]))
    try:
        server = Server(agent_socket=protocol.socket_path(), agent_project=str(folder), agent_session="first")

        def hook(event: str, session: str, **more: str) -> None:
            payload = {"session_id": session, "cwd": str(folder), **more}
            off_thread(agent_hook.run, event, json.dumps(payload), protocol.socket_path())

        def add(text: str) -> str:
            """The conversation a note the agent adds belongs to."""
            reply = off_thread(server.call_tool, "board_add", {"items": [{"kind": "note", "text": text}]})
            assert not reply["isError"], reply
            return h.attr(reply["structuredContent"]["created"][0]["name"], "agent_session")

        hook("session-start", "first", source="startup")
        assert add("one") == "first"
        hook("session-end", "first", reason="clear")
        hook("session-start", "second", source="clear")
        assert add("two") == "second"
        hook("post-tool-use", "first", tool_name="Read")  # a late one, for the conversation before
        assert add("three") == "second"
        assert not off_thread(server.call_tool, "session_recap", {"text": "Decided: blue"})["isError"]
        assert recaps and set(recaps) == {"second"}, "a Rebuild waits for this conversation's recap"
        hook("session-start", "first", source="resume")
        assert add("four") == "first"
        bridge.agents.clear()  # the plugin was switched off and on: the next prompt says it again
        hook("user-prompt-submit", "second")
        assert add("five") == "second"
        other = Server(agent_socket=protocol.socket_path(), agent_project=str(folder), agent_session="other")
        reply = off_thread(other.call_tool, "board_add", {"items": [{"kind": "note", "text": "mine"}]})
        assert h.attr(reply["structuredContent"]["created"][0]["name"], "agent_session") == "other"
    finally:
        leave(h)
