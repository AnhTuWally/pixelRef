"""Multi-agent backend generalization tests for agent_panel, agent_bridge.launch, and agent_hook."""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

import pytest

from harness import APP, TMP, agent_begin, tmp_dir  # noqa: F401  (configures Qt for tests first)

from PySide6.QtWidgets import QWidget

from pixelref import agent_hook
from pixelref.builtins.agent_bridge import launch
from pixelref.builtins.agent_panel import backends, history as hist, pty_proc
from pixelref.builtins.agent_panel.history_view import describe, session_html
from pixelref.builtins.agent_panel.pty_proc import PtyProcess
from pixelref.builtins.agent_panel.sessions import SessionFlow
from pixelref.builtins.agent_panel.terminal_view import TerminalBridge
from pixelref.builtins.agent_panel.ui import AgentPanel, AgentPanelController
from pixelref.core.settings import MemorySettings

needs_pty = pytest.mark.skipif(not pty_proc.available(), reason="no pseudo-terminal on this system")


def pump(condition, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        APP.processEvents()
        if condition():
            return True
        time.sleep(0.005)
    APP.processEvents()
    return condition()


class FakeView(QWidget):
    def __init__(self, parent: QWidget, bridge: TerminalBridge) -> None:
        super().__init__(parent)
        self.bridge = bridge


# ---- Launch command builders & backend registry -----------------------------------------------


def test_builtin_backends_and_command_builders() -> None:
    ids = [b.id for b in backends.list_backends()]
    assert ids[:4] == ["claude", "antigravity", "codex", "gemini"]
    assert ids[-1] == "custom"

    agy = backends.get_backend("antigravity")
    assert agy.build_command("/work/proj", session_id="s1") == ["agy", "--no-server"]
    assert agy.build_command("/work/proj", resume="conv-42", initial_prompt="hello") == [
        "agy", "--no-server", "--resume", "conv-42", "--prompt-interactive", "hello",
    ]
    assert agy.supports_mcp is True
    assert agy.supports_hooks is True
    assert agy.exit_text == b"/exit\r"
    assert "ANTIGRAVITY_CONVERSATION_ID" in agy.env_unset

    codex = backends.get_backend("codex")
    assert codex.build_command("/work/proj") == ["codex"]
    assert codex.build_command("/work/proj", resume="r1", initial_prompt="go") == ["codex", "resume", "r1", "go"]

    gemini = backends.get_backend("gemini")
    assert gemini.build_command("/work/proj", resume="g1", initial_prompt="hi") == ["gemini", "--resume", "g1", "-i", "hi"]
    assert gemini.exit_text == b"/quit\r"

    custom = backends.get_backend("custom")
    assert custom.build_command("/work/proj", custom_command="") == []
    argv = custom.build_command(
        "/work/proj",
        session_id="sid-1",
        custom_command="my-agent --dir {project_dir} --id {session_id}",
    )
    assert argv == ["my-agent", "--dir", "/work/proj", "--id", "sid-1"]
    assert custom.exit_text == b""

    # Unknown id falls back to default (claude).
    assert backends.get_backend("nonexistent").id == backends.DEFAULT_BACKEND_ID


def test_register_and_unregister_custom_backend() -> None:
    plugin_backend = backends.AgentBackend(
        id="aider",
        name="Aider",
        executable="aider",
        assistant_label="Aider",
        exit_text=b"/exit\r",
        command_builder=lambda project_dir, **_kw: ["aider", "--no-auto-commits"],
    )
    backends.register_backend(plugin_backend)
    try:
        assert backends.get_backend("aider") is plugin_backend
        assert "aider" in [b.id for b in backends.list_backends()]
        assert plugin_backend.build_command("/tmp") == ["aider", "--no-auto-commits"]
    finally:
        assert backends.unregister_backend("aider") is True
        assert backends.unregister_backend("aider") is False


def test_agent_env_exposes_bridge_vars() -> None:
    env = launch.agent_env("/work/proj", session_id="s-99")
    assert env["PIXELREF_AGENT_PROJECT"] == "/work/proj"
    assert env["PIXELREF_AGENT_SESSION"] == "s-99"
    assert env["PIXELREF_AGENT_SOCKET"]


def test_ensure_antigravity_plugin_writes_valid_bundle() -> None:
    cfg = tmp_dir()
    plugin_dir = launch.ensure_antigravity_plugin(cfg)
    assert plugin_dir == cfg / "plugins" / "pixelref"
    manifest = json.loads((plugin_dir / "plugin.json").read_text(encoding="utf-8"))
    assert manifest["name"] == "pixelref" and manifest["version"]

    mcp = json.loads((plugin_dir / "mcp_config.json").read_text(encoding="utf-8"))
    server = mcp["mcpServers"]["board"]
    assert "mcp" in server["args"]
    assert "--agent-socket" not in server["args"]

    hooks = json.loads((plugin_dir / "hooks.json").read_text(encoding="utf-8"))["pixelref"]
    assert set(hooks) == {"SessionStart", "PreInvocation", "PostToolUse"}
    assert "--format antigravity" in hooks["SessionStart"][0]["command"]
    assert "--format antigravity" in hooks["PreInvocation"][0]["command"]
    assert "read_file" in hooks["PostToolUse"][0]["matcher"]
    assert "Stop" not in hooks

    rules = (plugin_dir / "rules" / "AGENTS.md").read_text(encoding="utf-8")
    assert "board_add" in rules


# ---- Antigravity transcripts & SessionHistory -------------------------------------------------


def test_antigravity_transcript_parsing_and_history(monkeypatch) -> None:
    agy_home = TMP / "agy-home"
    monkeypatch.setenv("ANTIGRAVITY_CONFIG_DIR", str(agy_home))
    conv_id = "conv-agy-123"
    log_dir = agy_home / "brain" / conv_id / ".system_generated" / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    transcript_file = log_dir / "transcript.jsonl"
    lines = [
        {
            "step_index": 0,
            "type": "USER_INPUT",
            "created_at": "2026-12-19T01:36:37Z",
            "content": "<USER_REQUEST>\nMake agent_panel work with antigravity\n</USER_REQUEST>\n"
                       "<ADDITIONAL_METADATA>ignored</ADDITIONAL_METADATA>",
        },
        {
            "step_index": 1,
            "type": "PLANNER_RESPONSE",
            "created_at": "2026-12-19T01:36:40Z",
            "response": "Checking the codebase now.",
            "tool_calls": [{"name": "read_file", "args": {"Path": '"/work/ui.py"'}}],
        },
    ]
    transcript_file.write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")

    folder = (TMP / "agy-work").resolve()
    folder.mkdir(exist_ok=True)
    history = hist.SessionHistory(MemorySettings())
    history.started({"session_id": conv_id, "name": "agy-work 11:00", "project_dir": str(folder),
                     "agent": "antigravity"})
    history.ended({"session_id": conv_id, "project_dir": str(folder), "agent": "antigravity"})

    listed = history.sessions(str(folder), outside=False)
    assert len(listed) == 1
    entry = listed[0]
    assert entry["agent"] == "antigravity"
    assert entry["title"] == "Make agent_panel work with antigravity"
    assert entry["transcript"] == transcript_file.as_posix()

    read = hist.read_session_transcript(entry)
    assert read is not None
    assert [m["role"] for m in read["messages"]] == ["user", "assistant", "tool"]
    assert read["messages"][0]["text"] == "Make agent_panel work with antigravity"
    assert read["messages"][1]["text"] == "Checking the codebase now."
    assert read["messages"][2]["text"] == "read_file: /work/ui.py"

    assert "Antigravity" in describe(entry)
    rendered = session_html(entry, read)
    assert "Antigravity" in rendered
    assert "Checking the codebase now." in rendered


# ---- Hook camelCase normalization -------------------------------------------------------------


def test_agent_hook_normalizes_camel_case_payloads(monkeypatch) -> None:
    monkeypatch.setenv("PIXELREF_AGENT_PROJECT", "/env/proj")
    raw = {
        "conversationId": "agy-conv-1",
        "toolName": "read_file",
        "toolInput": {"Path": "/env/proj/a.py"},
        "transcriptPath": "/tmp/transcript.jsonl",
    }
    norm = agent_hook.normalize_payload(raw)
    assert norm["session_id"] == "agy-conv-1"
    assert norm["tool_name"] == "read_file"
    assert norm["tool_input"] == {"Path": "/env/proj/a.py"}
    assert norm["transcript_path"] == "/tmp/transcript.jsonl"
    assert norm["cwd"] == "/env/proj"
    assert agent_hook.ALIASES["PreInvocation"] == "user-prompt-submit"
    assert agent_hook.ALIASES["Stop"] == "session-end"


# ---- PtyProcess empty exit_text & env customization -------------------------------------------


@needs_pty
def test_pty_empty_exit_text_sends_sigterm_directly() -> None:
    proc = PtyProcess()
    codes: list[int] = []
    out = bytearray()
    proc.output.connect(out.extend)
    proc.finished.connect(codes.append)
    proc.start([sys.executable, "-c", "import time; print('ready', flush=True); time.sleep(30)"],
               exit_text=b"")
    assert pump(lambda: b"ready" in out)
    started = time.monotonic()
    proc.terminate()
    assert pump(lambda: codes, timeout=2.0)
    assert codes == [1 if sys.platform == "win32" else -15]
    # Did not wait GRACE_MS (3s) before sending SIGTERM.
    assert time.monotonic() - started < 1.5


def test_terminal_env_unset_and_extra() -> None:
    env = pty_proc.terminal_env(
        {"PATH": "/usr/bin", "ANTIGRAVITY_CONVERSATION_ID": "old", "KEEP": "1"},
        unset=("ANTIGRAVITY_CONVERSATION_ID",),
        extra={"PIXELREF_AGENT_SOCKET": "/tmp/s.sock"},
    )
    assert "ANTIGRAVITY_CONVERSATION_ID" not in env
    assert env["KEEP"] == "1"
    assert env["PIXELREF_AGENT_SOCKET"] == "/tmp/s.sock"


# ---- Controller, Panel UI, and SessionFlow with non-Claude backends ---------------------------


def test_controller_backend_selection_and_missing_messages() -> None:
    folder = tmp_dir()
    settings = MemorySettings()
    controller = AgentPanelController(settings, which=lambda _cmd: None)
    controller.set_project_dir(folder)

    assert controller.backend_id == "claude"
    assert controller.set_backend("antigravity") == "antigravity"
    assert settings.value("agent_backend") == "antigravity"
    assert not controller.start()
    assert "Antigravity" in controller.last_error and "`agy`" in controller.last_error

    controller.set_backend("custom")
    assert not controller.start()
    assert "No custom agent command" in controller.last_error

    controller.set_custom_command("nonexistent-cli --flag")
    assert not controller.start()
    assert "nonexistent-cli" in controller.last_error


@needs_pty
def test_controller_runs_custom_command_and_panel_selector_switches_backends() -> None:
    folder = tmp_dir()
    settings = MemorySettings()
    controller = AgentPanelController(settings)
    controller.set_project_dir(folder)

    panel = AgentPanel(controller, make_view=FakeView, ask_custom_command=lambda _cur: f"{sys.executable} -c \"print('hi custom', flush=True)\"")
    try:
        assert panel.agent_button.text() == "Claude Code"
        panel.choose_agent("antigravity")
        assert controller.backend_id == "antigravity"
        assert panel.agent_button.text() == "Antigravity"
        assert "Start Antigravity" in panel.start_button.toolTip()

        panel.choose_agent("custom")
        assert controller.backend_id == "custom"
        assert panel.agent_button.text() == "Custom command"
        assert controller.start()
        assert pump(lambda: b"hi custom" in controller.history())
        assert pump(lambda: not controller.running)
    finally:
        panel.disconnect_controller()
        panel.deleteLater()


@needs_pty
def test_rebuild_falls_back_to_new_session_when_backend_has_no_recap() -> None:
    folder = tmp_dir()
    settings = MemorySettings()
    controller = AgentPanelController(settings)
    controller.set_project_dir(folder)
    controller.set_backend("custom")
    controller.set_custom_command(f"{sys.executable} -c \"import time; print('up', flush=True); time.sleep(30)\"")
    flow = SessionFlow(controller)
    assert controller.start()
    assert pump(lambda: b"up" in controller.history())
    first_id = controller.session_id
    # Custom backend has supports_recap=False: rebuild() should restart directly without waiting for a recap.
    assert flow.rebuild()
    assert flow.rebuilding is None
    assert pump(lambda: controller.running and controller.session_id != first_id)
    controller.shutdown()


def test_discover_antigravity_sessions_and_history_rekey(monkeypatch) -> None:
    agy_home = tmp_dir()
    monkeypatch.setenv("ANTIGRAVITY_CONFIG_DIR", str(agy_home))
    folder = (tmp_dir() / "my-proj").resolve()
    folder.mkdir()
    other = (tmp_dir() / "other-proj").resolve()
    other.mkdir()

    def write_conv(conv_id: str, lines: list[dict]) -> Path:
        log_dir = agy_home / "brain" / conv_id / ".system_generated" / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        path = log_dir / "transcript.jsonl"
        path.write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")
        return path

    # Matches by project folder path in tool call.
    write_conv("agy-by-path", [
        {"type": "USER_INPUT", "created_at": "2026-12-19T10:00:00Z", "content": "<USER_REQUEST>\nFix resume\n</USER_REQUEST>"},
        {"type": "PLANNER_RESPONSE", "tool_calls": [{"name": "read_file", "args": {"Path": str(folder / "app.py")}}]},
    ])
    # Matches by pixelRef board marker in SessionStart system message.
    write_conv("agy-by-board", [
        {"type": "USER_INPUT", "created_at": "2026-12-19T10:05:00Z", "content": "<USER_REQUEST>\nBoard chat\n</USER_REQUEST>"},
        {"type": "SYSTEM_MESSAGE", "content": 'showing the board "Agent – my-proj" with a section'},
    ])
    # Different project: must not be returned.
    write_conv("agy-other", [
        {"type": "USER_INPUT", "created_at": "2026-12-19T10:10:00Z", "content": "<USER_REQUEST>\nUnrelated\n</USER_REQUEST>"},
        {"type": "PLANNER_RESPONSE", "tool_calls": [{"name": "read_file", "args": {"Path": str(other / "x.py")}}]},
    ])

    history = hist.SessionHistory(MemorySettings())
    discovered = history.sessions(str(folder), outside=True, backend_id="antigravity")
    assert {e["session_id"] for e in discovered} == {"agy-by-path", "agy-by-board"}
    assert all(e["agent"] == "antigravity" and e["transcript"] for e in discovered)

    # Rekey replaces a provisional UUID with the real conversation id without leaving orphans.
    history.started({"session_id": "provisional-1", "name": "my-proj 10:00", "project_dir": str(folder),
                     "agent": "antigravity"})
    rekeyed = history.rekey(str(folder), "provisional-1", "agy-by-path")
    assert rekeyed is not None and rekeyed["session_id"] == "agy-by-path"
    stored_ids = [e["session_id"] for e in history.entries(str(folder))]
    assert stored_ids == ["agy-by-path"]

    # Rekeying into an already-stored id merges runs and removes the provisional entry.
    history.ended({"session_id": "agy-by-path", "project_dir": str(folder)})
    history.started({"session_id": "provisional-2", "name": "my-proj 10:15", "project_dir": str(folder),
                     "agent": "antigravity"})
    merged = history.rekey(str(folder), "provisional-2", "agy-by-path")
    assert merged is not None and merged["runs"] == 2 and merged["running"] is True
    assert [e["session_id"] for e in history.entries(str(folder))] == ["agy-by-path"]


def test_antigravity_adopts_real_session_id_and_resumes_from_section_and_history(monkeypatch) -> None:
    from PySide6.QtCore import QObject, QTimer, Signal
    from harness import make
    from pixelref.builtins.agent_panel import terminal_view
    from pixelref.builtins.agent_panel.history_view import SessionsDialog

    class FakeProc(QObject):
        output = Signal(bytes)
        finished = Signal(int)

        def __init__(self, parent=None) -> None:
            super().__init__(parent)
            self.running = False
            self.argv: list[str] = []

        def start(self, argv, cwd=None, cols=80, rows=24) -> None:
            self.argv = list(argv)
            self.running = True

        def write(self, data: bytes) -> None:
            pass

        def resize(self, cols: int, rows: int) -> None:
            pass

        def terminate(self) -> None:
            QTimer.singleShot(0, self._end)

        def kill_now(self) -> None:
            self._end()

        def _end(self) -> None:
            if self.running:
                self.running = False
                self.finished.emit(0)

    agy_home = tmp_dir()
    monkeypatch.setenv("ANTIGRAVITY_CONFIG_DIR", str(agy_home))
    folder = (tmp_dir() / "agy-resume-proj").resolve()
    folder.mkdir()

    # Pre-create the transcript file for the real conversation id agy will report.
    real_id = "agy-real-conv-99"
    log_dir = agy_home / "brain" / real_id / ".system_generated" / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    (log_dir / "transcript.jsonl").write_text(
        json.dumps({"type": "USER_INPUT", "created_at": "2026-12-19T11:00:00Z",
                    "content": "<USER_REQUEST>\nResume me\n</USER_REQUEST>"}) + "\n",
        encoding="utf-8",
    )

    monkeypatch.setattr(terminal_view, "make_web_view", lambda parent, bridge: QWidget(parent))
    monkeypatch.setattr(pty_proc, "available", lambda: True)
    h = make()
    try:
        assert h.run("load_plugin", "agent_panel"), h.session.plugins.get("agent_panel").error
        bridge = h.service("agent_bridge")
        service = h.service("agent_panel")
        controller, flow, history = service.controller, service.flow, service.history
        procs: list[FakeProc] = []
        controller.process_factory = lambda owner: procs.append(FakeProc(owner)) or procs[-1]
        controller.which = lambda name: f"/usr/bin/{name}"
        controller.set_project_dir(folder)
        controller.set_backend("antigravity")
        flow.confirm = lambda _q: True

        # Start a fresh Antigravity session: controller initially holds a provisional UUID.
        assert controller.start()
        provisional_id = controller.session_id
        assert controller.provisional_session_id is True
        assert procs[-1].argv == ["agy", "--no-server"]

        # Antigravity's SessionStart hook reports the real conversationId to the bridge.
        begun = agent_begin(bridge, {"session_id": real_id, "project_dir": str(folder)})
        section_name = begun["section"]["name"]
        assert controller.session_id == real_id
        assert controller.provisional_session_id is False
        assert [e["session_id"] for e in history.entries(str(folder))] == [real_id]
        assert provisional_id != real_id

        # End the session; history marks the real conversation id as ended.
        controller.stop()
        assert pump(lambda: not controller.running)
        listed = history.sessions(str(folder), outside=False)
        assert len(listed) == 1 and listed[0]["session_id"] == real_id
        assert listed[0]["agent"] == "antigravity" and listed[0]["transcript"]

        # Switch the panel to Claude Code, then resume from the board section:
        # must switch back to Antigravity and pass --resume <real_id>.
        controller.set_backend("claude")
        h.session.run("select", [section_name])
        assert h.run("agent_panel.resume_section")
        assert pump(lambda: controller.running and controller.session_id == real_id)
        assert controller.backend_id == "antigravity"
        assert procs[-1].argv == ["agy", "--no-server", "--resume", real_id]

        # Stop again, switch to Claude, and resume via SessionsDialog.
        controller.stop()
        assert pump(lambda: not controller.running)
        controller.set_backend("claude")
        dialog = SessionsDialog(
            history, str(folder),
            resume=lambda sid, proj: flow.resume(sid, project_dir=proj, backend_id="antigravity"),
            running=lambda: controller.session_id if controller.running else None,
        )
        try:
            assert dialog.list.count() == 1
            assert dialog.resume_button.isEnabled()
            assert dialog.resume()
        finally:
            dialog.deleteLater()
        assert pump(lambda: controller.running and controller.session_id == real_id)
        assert procs[-1].argv == ["agy", "--no-server", "--resume", real_id]
        controller.shutdown()
    finally:
        try:
            h.run("unload_plugin", "agent_panel")
            h.run("unload_plugin", "agent_bridge")
        except Exception:  # noqa: BLE001
            pass
        h.session.settings.remove("plugins/enabled")
        h.session.settings.remove("plugins/disabled")
        h.close()
