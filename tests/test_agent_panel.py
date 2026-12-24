"""The Agent panel: the pseudo-terminal process, the terminal's Python side, the controller that
starts sessions, and the panel in the app. No real ``claude`` and no Qt WebEngine: sessions run
small Python scripts, and the web view is replaced by a plain widget."""

from __future__ import annotations

import base64
import json
import os
import sys
import time
from pathlib import Path

from harness import APP, flush_deleted, make, needs, raises, tmp_dir  # noqa: F401  (configures Qt for tests first)

from PySide6.QtCore import QEvent, QMimeData, Qt, QUrl
from PySide6.QtGui import QGuiApplication, QImage, QKeyEvent, QKeySequence
from PySide6.QtWidgets import QLabel, QToolButton, QWidget

from pixelref.builtins.agent_panel import pty_proc, terminal_view
from pixelref.builtins.agent_panel.pty_proc import PtyProcess
from pixelref.builtins.agent_panel.terminal_view import (PASTE_IMAGE_KEY, KeyGuard, TerminalBridge,
                                                         TerminalWidget, key_matches)
from pixelref.builtins.agent_panel.ui import (CLAUDE_MISSING, ENDED_TEXT, AgentPanel, AgentPanelController,
                                              UsageBar, session_name)
from pixelref.core.settings import MemorySettings

needs_pty = needs(pty_proc.available(), "no pseudo-terminal on this system")
WINDOWS = sys.platform == "win32"
# How a program ended by us exits: Windows has no signals, TerminateProcess gives code 1.
TERMINATED, KILLED = (1, 1) if WINDOWS else (-15, -9)
# Windows 10's ClosePseudoConsole leaves its console host's handle open: one for each terminal.
SYSTEM_LEAK = 1 if WINDOWS else 0


def pump(condition, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        APP.processEvents()
        if condition():
            return True
        time.sleep(0.005)
    APP.processEvents()
    return condition()


def script(code: str) -> list[str]:
    return [sys.executable, "-c", code]


class Recorder:
    """Collects a PtyProcess's output and exit code."""

    def __init__(self, proc: PtyProcess) -> None:
        self.out = bytearray()
        self.codes: list[int] = []
        proc.output.connect(self.out.extend)
        proc.finished.connect(self.codes.append)


def open_fds() -> int:
    """This process's open files (on Windows, handles of any kind)."""
    if WINDOWS:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32")
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        kernel32.GetProcessHandleCount.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        count = wintypes.DWORD()
        assert kernel32.GetProcessHandleCount(kernel32.GetCurrentProcess(), ctypes.byref(count))
        return count.value
    return len(os.listdir("/proc/self/fd"))


# ---- The pseudo-terminal process -------------------------------------------------------------


@needs_pty
def test_pty_round_trip_through_cat() -> None:
    proc = PtyProcess()
    rec = Recorder(proc)
    cat = "import sys; [print(line, end='', flush=True) for line in sys.stdin]"
    proc.start(script(cat) if WINDOWS else ["cat"], cols=80, rows=24)
    assert proc.running and proc.pid
    proc.write(b"hello pty\r" if WINDOWS else b"hello pty\n")
    assert pump(lambda: rec.out.count(b"hello pty") >= 2)  # the terminal's echo, then cat's copy
    proc.GRACE_MS, proc.KILL_MS = 100, 100
    proc.terminate()  # cat just prints /exit back: SIGTERM ends it
    assert pump(lambda: rec.codes)
    assert rec.codes == [TERMINATED]
    assert not proc.running


@needs_pty
def test_pty_is_a_real_terminal_with_the_given_size_env_and_folder() -> None:
    folder = tmp_dir()
    proc = PtyProcess()
    rec = Recorder(proc)
    code = ("import os, sys; print('TTY', os.isatty(0), os.isatty(1)); print('SIZE', os.get_terminal_size(1));"
            "print('ENV', os.environ.get('TERM'), os.environ.get('COLORTERM'), os.environ.get('CLAUDECODE'));"
            "print('CWD', os.getcwd()); input(); print('NOW', os.get_terminal_size(1))")
    env = pty_proc.terminal_env({**os.environ, "CLAUDECODE": "1"})
    proc.start(script(code), cwd=folder, env=env, cols=120, rows=40)

    def unwrapped():  # the terminal breaks a long path at its last column
        return rec.out.decode(errors="replace").replace("\x1b[K", "").replace("\r\n", "")

    assert pump(lambda: f"CWD {folder}" in unwrapped()), rec.out
    text = rec.out.decode()
    assert "TTY True True" in text
    assert "columns=120, lines=40" in text
    assert "ENV xterm-256color truecolor None" in text
    proc.resize(132, 43)
    assert proc.size == (132, 43)
    proc.write(b"\r")
    assert pump(lambda: rec.codes == [0])
    assert "NOW os.terminal_size(columns=132, lines=43)" in rec.out.decode()


@needs_pty
def test_pty_reports_the_exit_code_and_last_output_then_closes_its_fd() -> None:
    before = open_fds()
    proc = PtyProcess()
    rec = Recorder(proc)
    proc.start(script("print('bye'); raise SystemExit(3)"))
    assert pump(lambda: rec.codes)
    assert rec.codes == [3]
    assert b"bye" in rec.out
    assert proc._fd is None
    pump(lambda: False, 0.05)
    assert open_fds() <= before + SYSTEM_LEAK
    proc.write(b"ignored")  # after the exit: nothing happens


@needs_pty
def test_terminate_types_exit_first() -> None:
    proc = PtyProcess()
    rec = Recorder(proc)
    proc.start(script("import sys; print('ready', flush=True); line = input(); sys.exit(0 if line == '/exit' else 5)"))
    assert pump(lambda: b"ready" in rec.out)
    proc.terminate()
    assert pump(lambda: rec.codes, timeout=2.0)  # well before GRACE_MS (3 s)
    assert rec.codes == [0]


@needs_pty
def test_terminate_escalates_to_sigkill() -> None:
    proc = PtyProcess()
    proc.GRACE_MS, proc.KILL_MS = 150, 150
    rec = Recorder(proc)
    proc.start(script("import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN);"
                      "print('ready', flush=True); time.sleep(30)"))
    assert pump(lambda: b"ready" in rec.out)
    started = time.monotonic()
    proc.terminate()
    assert pump(lambda: rec.codes, timeout=3.0)
    assert rec.codes == [KILLED]
    assert time.monotonic() - started >= (0.15 if WINDOWS else 0.25)


@needs_pty
def test_kill_now_ends_the_program_before_returning() -> None:
    proc = PtyProcess()
    rec = Recorder(proc)
    proc.start(script("import time; print('ready', flush=True); time.sleep(30)"))
    assert pump(lambda: b"ready" in rec.out)
    proc.kill_now(grace_s=0.2)
    assert not proc.running
    assert rec.codes == [TERMINATED]


@needs_pty
def test_a_program_that_cannot_start_raises_and_leaks_nothing() -> None:
    before = open_fds()
    proc = PtyProcess()
    with raises(OSError):
        proc.start(["/no/such/program-pixelref"])
    assert not proc.running
    assert open_fds() <= before + SYSTEM_LEAK


# ---- The terminal page's Python side ------------------------------------------------------------


def test_bridge_holds_output_until_ready_then_coalesces() -> None:
    bridge = TerminalBridge()
    sent: list[str] = []
    configs: list[str] = []
    bridge.output.connect(sent.append)
    bridge.configure.connect(configs.append)
    bridge.feed(b"before ")
    bridge.feed(b"ready\xff")
    pump(lambda: False, 0.05)
    assert sent == []
    bridge.ready()
    assert len(configs) == 1 and json.loads(configs[0])["theme"]["background"].startswith("#")
    assert [base64.b64decode(s) for s in sent] == [b"before ready\xff"]
    bridge.feed(b"one ")
    bridge.feed(b"two")
    assert len(sent) == 1  # waits up to FLUSH_MS for more
    assert pump(lambda: len(sent) == 2)
    assert base64.b64decode(sent[1]) == b"one two"


def test_bridge_input_resize_copy_paste_and_links(monkeypatch) -> None:
    monkeypatch.setattr(terminal_view, "TYPED_PASTE", False)
    opened: list[str] = []
    bridge = TerminalBridge(open_url=opened.append)
    typed: list[bytes] = []
    sizes: list[tuple[int, int]] = []
    pasted: list[str] = []
    bridge.typed.connect(typed.append)
    bridge.resized.connect(lambda c, r: sizes.append((c, r)))
    bridge.pasteText.connect(pasted.append)
    bridge.input("é\x03")
    bridge.inputBinary("\x1b[M\xff")
    assert typed == ["é\x03".encode(), b"\x1b[M\xff"]
    bridge.resize(100, 30)
    bridge.resize(0, 30)  # not laid out yet: ignored
    assert sizes == [(100, 30)]
    bridge.copy("copied text")
    assert QGuiApplication.clipboard().text() == "copied text"
    bridge.requestPaste()
    assert pasted == ["copied text"]
    bridge.openUrl("https://example.com/a")
    bridge.openUrl("file:///etc/passwd")
    bridge.openUrl("javascript:alert(1)")
    assert opened == ["https://example.com/a"]
    QGuiApplication.clipboard().clear()


def test_pasting_files_types_their_paths_and_a_picture_sends_the_image_key(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(terminal_view, "TYPED_PASTE", False)
    bridge = TerminalBridge()
    typed: list[bytes] = []
    pasted: list[str] = []
    bridge.typed.connect(typed.append)
    bridge.pasteText.connect(pasted.append)
    clipboard = QGuiApplication.clipboard()
    plain, spaced = tmp_path / "a.png", tmp_path / "my file.png"

    def put(**parts) -> None:
        mime = QMimeData()
        if "urls" in parts:
            mime.setUrls([QUrl.fromLocalFile(str(path)) for path in parts["urls"]])
        if "image" in parts:
            mime.setImageData(parts["image"])
        if "text" in parts:
            mime.setText(parts["text"])
        clipboard.setMimeData(mime)

    image = QImage(4, 4, QImage.Format_RGB32)
    image.fill(0)
    put(urls=[plain, spaced])
    bridge.requestPaste()
    assert pasted == [f'{plain} "{spaced}"'] and typed == []
    put(image=image, text="cells")  # e.g. from a spreadsheet: the text wins
    bridge.requestPaste()
    assert pasted[1:] == ["cells"] and typed == []
    put(image=image)
    bridge.requestPaste()
    assert len(pasted) == 2 and typed == [PASTE_IMAGE_KEY]
    clipboard.clear()
    bridge.requestPaste()
    assert len(pasted) == 2 and len(typed) == 1


def test_pasting_on_windows_never_presses_enter(monkeypatch) -> None:
    monkeypatch.setattr(terminal_view, "TYPED_PASTE", True)
    bridge = TerminalBridge()
    typed: list[bytes] = []
    pasted: list[str] = []
    bridge.typed.connect(typed.append)
    bridge.pasteText.connect(pasted.append)
    QGuiApplication.clipboard().setText("one\r\n\ttwo\rthré\x1b\x03e")
    bridge.requestPaste()
    assert pasted == [] and typed == ["one\n    two\nthrée".encode()]
    QGuiApplication.clipboard().clear()


def test_clear_message_sends_small_bursts_only_to_a_running_session(monkeypatch) -> None:
    from pixelref.builtins.agent_panel import ui as panel_ui

    class Process:
        running = True

        def __init__(self) -> None:
            self.written: list[bytes] = []

        def write(self, data: bytes) -> None:
            self.written.append(data)

    monkeypatch.setattr(pty_proc, "available", lambda: True)
    controller = AgentPanelController(MemorySettings())
    panel = AgentPanel(controller, make_view=FakeView)
    assert controller.clear_message() is False and not panel.clear_button.isEnabled()
    process = controller.process = Process()
    panel.refresh()
    assert panel.clear_button.isEnabled()
    panel.clear_button.click()
    assert pump(lambda: len(process.written) == panel_ui.CLEAR_BURSTS)
    assert set(b"".join(process.written)) == {0x15, 0x0B}, "never Esc, Ctrl+C or Enter"
    assert max(map(len, process.written)) <= 20
    # A session that ends (or is replaced) meanwhile gets no more keys.
    process.written.clear()
    controller.clear_message()
    controller.process = None
    pump(lambda: False, 0.2)
    assert len(process.written) == 1
    panel.disconnect_controller()


def test_key_guard_keeps_shortcuts_off_the_terminal_except_passthrough() -> None:
    toggle = [QKeySequence("Ctrl+Shift+A")]
    guard = KeyGuard(lambda event: key_matches(event, toggle))
    target = QWidget()
    target.installEventFilter(guard)
    ctrl_c = QKeyEvent(QEvent.ShortcutOverride, Qt.Key_C, Qt.ControlModifier, "\x03")
    ctrl_c.ignore()
    assert guard.eventFilter(target, ctrl_c) is True and ctrl_c.isAccepted()
    escape = QKeyEvent(QEvent.ShortcutOverride, Qt.Key_Escape, Qt.NoModifier)
    escape.ignore()
    assert guard.eventFilter(target, escape) is True and escape.isAccepted()
    passed = QKeyEvent(QEvent.ShortcutOverride, Qt.Key_A, Qt.ControlModifier | Qt.ShiftModifier, "A")
    passed.ignore()
    assert guard.eventFilter(target, passed) is False and not passed.isAccepted()
    press = QKeyEvent(QEvent.KeyPress, Qt.Key_X, Qt.NoModifier, "x")
    assert guard.eventFilter(target, press) is False


class FakeView(QWidget):
    """Stands in for the web view: no Qt WebEngine in tests."""

    def __init__(self, parent: QWidget, bridge: TerminalBridge) -> None:
        super().__init__(parent)
        self.bridge = bridge


def test_terminal_widget_shows_a_message_when_webengine_fails() -> None:
    def broken(_parent, _bridge):
        raise ImportError("No module named 'PySide6.QtWebEngineWidgets'")

    widget = TerminalWidget(make_view=broken)
    widget.resize(300, 200)
    widget.show()
    pump(lambda: widget.error)
    assert widget.view is None
    assert "QtWebEngineWidgets" in widget.error
    labels = [label.text() for label in widget.findChildren(QLabel)]
    assert any("needs Qt WebEngine" in text for text in labels)
    widget.feed(b"still fine")
    widget.focus_terminal()
    assert widget.ensure_view() is None  # tried once, not on every show
    widget.deleteLater()


def test_terminal_widget_creates_its_view_when_shown_and_guards_keys() -> None:
    made: list[FakeView] = []

    def fake(parent, bridge):
        made.append(FakeView(parent, bridge))
        return made[-1]

    widget = TerminalWidget(make_view=fake)
    assert made == []  # nothing until the panel is on screen
    widget.show()
    assert pump(lambda: made)
    assert made[0].bridge is widget.bridge and widget.focusProxy() is made[0]
    event = QKeyEvent(QEvent.ShortcutOverride, Qt.Key_W, Qt.ControlModifier, "\x17")
    event.ignore()
    APP.sendEvent(made[0], event)
    assert event.isAccepted()
    widget.deleteLater()


def test_theme_is_dark_by_default() -> None:
    config = terminal_view.terminal_theme()
    assert config["theme"]["background"] == "#14161a"
    assert config["fontSize"] > 0 and "monospace" in config["fontFamily"]


# ---- The controller ----------------------------------------------------------------------------


class FakeBuilder:
    """Stands in for agent_bridge.launch.claude_command: runs a Python script instead of claude."""

    def __init__(self, code: str) -> None:
        self.code = code
        self.calls: list[tuple[str, dict]] = []

    def __call__(self, project_dir, **kwargs):
        self.calls.append((project_dir, kwargs))
        return script(self.code)


ECHO_LINE = "import sys; print('agent up', flush=True); line = input(); print('said', line); sys.exit(0 if line == '/exit' else 4)"


def controller_with(code: str = ECHO_LINE, folder: Path | None = None, **options):
    asked: list[str] = []
    folder = folder or tmp_dir()

    def ask(start):
        asked.append(start)
        return str(folder)

    builder = FakeBuilder(code)
    controller = AgentPanelController(MemorySettings(), command_builder=builder, ask_folder=ask, **options)
    return controller, builder, asked, folder


@needs_pty
def test_start_asks_for_the_folder_once_and_runs_the_command_there() -> None:
    controller, builder, asked, folder = controller_with()
    started: list[dict] = []
    ended: list[dict] = []
    controller.session_started.connect(started.append)
    controller.session_ended.connect(ended.append)
    assert controller.start(initial_prompt="hi")
    assert asked == [str(Path.home())]
    assert controller.project_dir == str(folder) and controller.settings.value("project_dir") == str(folder)
    project, kwargs = builder.calls[0]
    assert project == str(folder)
    assert kwargs["initial_prompt"] == "hi" and kwargs["resume"] is None and kwargs["fork"] is False
    assert kwargs["session_id"] == controller.session_id and len(controller.session_id) == 36
    assert kwargs["name"] == controller.session_name and controller.session_name.startswith(folder.name + " 20")
    assert started == [{"session_id": controller.session_id, "name": controller.session_name,
                        "project_dir": str(folder), "resume": None, "fork": False, "agent": "claude"}]
    assert controller.running and not controller.start()  # one session at a time
    assert pump(lambda: b"agent up" in controller.history())
    controller.write(b"/exit\r")
    assert pump(lambda: ended)
    assert ended[0]["exit_code"] == 0
    assert ENDED_TEXT.encode() in controller.history()
    assert not controller.running
    # The second start uses the remembered folder without asking.
    first_id = controller.session_id
    assert controller.start()
    assert asked == [str(Path.home())] and controller.session_id != first_id
    controller.shutdown()
    assert not controller.running


@needs_pty
def test_resume_keeps_the_session_id_and_fork_makes_a_new_one() -> None:
    controller, builder, _asked, _folder = controller_with()
    assert controller.start(resume="abc-123")
    assert controller.session_id == "abc-123"
    assert builder.calls[-1][1]["resume"] == "abc-123"
    controller.shutdown()
    pump(lambda: not controller.running)
    assert controller.start(resume="abc-123", fork=True)
    assert controller.session_id != "abc-123" and builder.calls[-1][1]["fork"] is True
    controller.shutdown()


@needs_pty
def test_stop_then_restart_starts_a_new_session_after_the_old_one_ends() -> None:
    controller, builder, _asked, _folder = controller_with()
    states: list[bool] = []
    controller.state_changed.connect(lambda: states.append(controller.running))
    assert controller.start()
    assert pump(lambda: b"agent up" in controller.history())
    first = controller.session_id
    assert controller.restart(initial_prompt="again")  # types /exit: the script ends with 0
    assert pump(lambda: len(builder.calls) == 2 and controller.running)
    assert controller.session_id != first and builder.calls[1][1]["initial_prompt"] == "again"
    assert False in states  # it was stopped in between
    controller.stop()
    assert controller.stopping
    assert pump(lambda: not controller.running)
    assert ENDED_TEXT.encode() in controller.history()


@needs_pty
def test_missing_claude_shows_how_to_install_it() -> None:
    controller, _builder, _asked, _folder = controller_with(which=lambda name: None)
    controller.command_builder = lambda project, **kw: ["claude", "--settings", "{}"]
    notes: list[bytes] = []
    controller.output.connect(notes.append)
    assert not controller.start()
    assert controller.last_error == CLAUDE_MISSING
    assert b"install.sh" in b"".join(notes)
    assert not controller.running
    controller.command_builder = lambda project, **kw: ["some-other-tool"]
    assert not controller.start()
    assert "some-other-tool" in controller.last_error


@needs_pty
def test_cancelled_folder_dialog_starts_nothing() -> None:
    controller = AgentPanelController(MemorySettings(), command_builder=FakeBuilder("pass"),
                                      ask_folder=lambda start: None)
    assert not controller.start()
    assert not controller.running and controller.project_dir == ""


@needs_pty
def test_a_failing_command_builder_is_reported() -> None:
    def broken(project, **kwargs):
        raise RuntimeError("bridge not running")

    controller, _builder, _asked, _folder = controller_with()
    controller.command_builder = broken
    assert not controller.start()
    assert "bridge not running" in controller.last_error


def test_usage_is_reported_to_the_bar() -> None:
    controller = AgentPanelController(MemorySettings())
    seen: list = []
    controller.usage_changed.connect(seen.append)
    controller.set_usage(42.4, 84_000, 200_000)
    controller.set_usage(None)
    assert seen == [{"percent": 42.4, "tokens": 84_000, "window": 200_000}, None]
    bar = UsageBar()
    assert bar.text() == "—" and "reports" in bar.toolTip()
    bar.set_usage(42.4, 84_000, 200_000)
    assert bar.text() == "42%" and "84 k of 200 k tokens" in bar.toolTip()
    assert bar.color().name() == "#4cc9a6"
    bar.set_usage(64, 128_000, 200_000)
    assert bar.color().name() == "#e5c07b" and "Past half" in bar.toolTip()
    bar.set_usage(91)
    assert bar.color().name() == "#e06c75"
    bar.grab()  # paints


def test_status_from_the_bridge_sets_the_usage_of_this_session_only() -> None:
    controller = AgentPanelController(MemorySettings())
    seen: list = []
    controller.usage_changed.connect(seen.append)
    status = {"session_id": "s1", "context_window": {"total_input_tokens": 50_000, "context_window_size": 200_000}}
    assert not controller.set_status(status), "no session running"
    controller.session_id = "s1"
    assert controller.set_status(status)
    assert seen[-1] == {"percent": 25.0, "tokens": 50_000, "window": 200_000}
    assert not controller.set_status(dict(status, session_id="other")) and len(seen) == 1
    assert controller.set_status({"session_id": "s1", "context_window": {"used_percentage": 60,
                                                                         "context_window_size": 100_000}})
    assert seen[-1] == {"percent": 60.0, "tokens": 60_000, "window": 100_000}
    assert not controller.set_status({"session_id": "s1", "context_window": {}})
    counts: list = []
    controller.counts_changed.connect(counts.append)
    controller.set_counts({"added": 2, "read": 5, "aside": 1})
    controller.set_counts({"added": 2, "read": 5, "aside": 1})
    assert counts == [{"added": 2, "read": 5, "aside": 1}], "only changes are signalled"


def test_session_name() -> None:
    from datetime import datetime

    assert session_name("/work/website", datetime(2026, 12, 17, 14, 30)) == "website 2026-12-17 14:30"


# ---- The panel ---------------------------------------------------------------------------------


@needs_pty
def test_panel_strip_follows_the_session() -> None:
    controller, _builder, _asked, folder = controller_with()
    panel = AgentPanel(controller, make_view=FakeView)
    panel.show()
    assert panel.start_button.text() == "Start"
    assert panel.new_button.isEnabled() and "fresh" in panel.new_button.toolTip()
    assert panel.rebuild_button.isEnabled() and "recap" in panel.rebuild_button.toolTip()
    assert panel.stale_button.isHidden() and panel.notice_label.isHidden()
    assert panel.folder_button.text() == "Choose folder…"
    fed: list[bytes] = []
    panel.terminal.bridge.feed = fed.append
    panel.start_or_stop()
    assert controller.running
    assert panel.start_button.text() == "Stop" and panel.folder_button.text() == folder.name
    assert panel.session_label.text() == controller.session_name
    assert pump(lambda: any(b"agent up" in chunk for chunk in fed))
    panel.terminal.input.emit(b"/exit\r")  # what the user types goes to the program
    assert pump(lambda: not controller.running)
    assert panel.start_button.text() == "Start"
    controller.set_usage(55, 110_000, 200_000)
    assert panel.usage_bar.text() == "55%"
    # A panel made later replays what the terminal showed.
    later = AgentPanel(controller, make_view=FakeView)
    assert ENDED_TEXT.encode() in bytes(later.terminal.bridge._buffer)
    later.disconnect_controller()
    panel.disconnect_controller()
    panel.deleteLater()
    later.deleteLater()


def test_panel_says_when_the_terminal_is_not_available(monkeypatch) -> None:
    monkeypatch.setattr(pty_proc, "available", lambda: False)
    controller = AgentPanelController(MemorySettings(), command_builder=FakeBuilder("pass"),
                                      ask_folder=lambda start: str(tmp_dir()))
    panel = AgentPanel(controller, make_view=FakeView)
    assert panel.terminal is None and "not available on this system" in panel.message.text()
    assert not panel.start_button.isEnabled()
    assert not controller.start() and "not available" in controller.last_error
    panel.deleteLater()


def test_plugin_in_the_app(monkeypatch) -> None:
    monkeypatch.setattr(terminal_view, "make_web_view", FakeView)
    h = make()
    try:
        assert not h.session.plugins.is_active("agent_bridge")
        assert h.run("load_plugin", "agent_panel"), h.session.plugins.get("agent_panel").error
        assert h.session.plugins.is_active("agent_bridge") and h.session.plugins.is_enabled("agent_bridge"), \
            "switching the panel on brings its bridge along"
        service = h.service("agent_panel")
        assert service is not None and isinstance(service.controller, AgentPanelController)
        assert "agent" in h.app.panels.types
        assert h.app.actions.get("agent.toggle") is not None
        sequences = [s.toString() for s in h.app.keymap.sequences_for("agent.toggle")]
        assert sequences == ["Ctrl+Shift+A"]
        h.app.run_command("panels.set_mode", "agent", "docked")
        assert pump(lambda: service.panel() is not None and service.panel().isVisible())
        panel = service.panel()
        assert panel.terminal is not None and isinstance(panel.terminal.view, FakeView)
        buttons = {b.text(): b for b in panel.findChildren(QToolButton)}
        assert buttons["New session"].isEnabled() and buttons["Rebuild"].isEnabled()
        assert panel.flow is service.flow
        # The status line's report reaches the bar; the context counts follow the board.
        controller = service.controller
        controller.session_id = "s1"
        h.session.events.emit("agent.status", {"session_id": "s1", "context_window": {
            "total_input_tokens": 120_000, "context_window_size": 200_000}})
        assert panel.usage_bar.percent == 60.0 and "120 k of 200 k tokens" in panel.usage_bar.toolTip()
        controller.set_counts({"added": 1, "read": 3, "aside": 0})
        assert panel.counts_label.text() == "1 added · 3 read · 0 aside"
        controller.set_counts(None)
        assert panel.counts_label.isHidden()
        controller.session_id = None
        assert h.app.run_command("agent_panel.toggle") == "hidden"
        assert h.app.run_command("agent_panel.toggle") in ("docked", "floating")
        # The default command builder is the bridge's.
        from pixelref.builtins.agent_bridge.launch import claude_command
        from pixelref.builtins.agent_panel.ui import default_command_builder

        assert default_command_builder() is claude_command
        h.run("unload_plugin", "agent_panel")
        assert h.service("agent_panel") is None
    finally:
        try:
            h.run("unload_plugin", "agent_bridge")
        except Exception:  # noqa: BLE001
            pass
        h.close()


def test_terminal_page_loads_nothing_from_qrc():
    """A qrc: script makes WebEngine build a URL request job that the app's Python event filters
    crash on (SIGSEGV in PySide's getWrapperForQObject): qwebchannel.js is injected instead."""
    import re
    from pathlib import Path

    from pixelref.builtins.agent_panel import terminal_view

    page = Path(terminal_view.__file__).with_name("terminal") / "index.html"
    html = re.sub(r"<!--.*?-->", "", page.read_text(encoding="utf-8"), flags=re.S)
    assert "qrc:" not in html
    assert hasattr(terminal_view, "_inject_web_channel_script")


def test_terminal_view_is_made_once_even_when_its_start_reenters() -> None:
    made = []

    def reentrant(parent, _bridge):  # noqa: ANN001, ANN202
        if not made:  # WebEngine's first start runs the event loop: another show arrives meanwhile
            made.append(None)
            assert parent.ensure_view() is None
        view = QWidget(parent)
        made.append(view)
        return view

    widget = TerminalWidget(make_view=reentrant)
    widget.show()
    widget.ensure_view()
    assert len([m for m in made if m is not None]) == 1 and widget._layout.count() == 1
    widget.deleteLater()


def test_bar_shows_the_percentage_claude_code_shows() -> None:
    controller = AgentPanelController(MemorySettings())
    controller.session_id = "s1"
    assert controller.set_status({"session_id": "s1", "ledger": {"total": 300_000},
                                  "context_window": {"context_window_size": 1_000_000, "used_percentage": 76.0,
                                                     "total_input_tokens": 9_000_000}})
    assert controller.usage["percent"] == 76.0 and controller.usage["tokens"] == 300_000


def test_panel_shows_context_window_usage_cost_and_decisions_ideas() -> None:
    controller = AgentPanelController(MemorySettings())
    panel = AgentPanel(controller, make_view=FakeView)
    try:
        assert panel.usage_label.text() == "— / —"
        controller.session_id = "s1"
        assert controller.set_status({
            "session_id": "s1",
            "model": {"display_name": "Claude Sonnet"},
            "cost": {"total_cost_usd": 0.14},
            "context_window": {
                "context_window_size": 200_000,
                "total_input_tokens": 120_000,
                "total_output_tokens": 4_500,
            },
        })
        assert panel.usage_bar.text() == "60%"
        assert panel.usage_label.text() == "120 k / 200 k · $0.14"
        assert panel.session_usage_label.text() == "Usage: 4.5 k out"
        tip = panel.usage_label.toolTip()
        assert "Model: Claude Sonnet" in tip and "Output tokens: 4.5 k" in tip and "Session cost: $0.1400" in tip

        controller.set_counts({"added": 2, "read": 3, "aside": 1, "decision": 2, "idea": 1})
        assert panel.counts_label.text() == "2 added · 3 read · 1 aside · 2 decisions · 1 idea"

        # Account quota usage (e.g. from `agy usage --json`).
        from pixelref.builtins.agent_panel.backends import parse_antigravity_quota

        raw = json.dumps({"command": {"name": "usage", "data": {"groups": [
            {"name": "Gemini Models", "buckets": [
                {"id": "gemini-weekly", "name": "Weekly Limit Remaining", "window": "weekly",
                 "remaining_fraction": 0.06, "description": "Refreshes in 9h"},
                {"id": "gemini-5h", "name": "Five Hour Limit Remaining", "window": "5h",
                 "remaining_fraction": 0.60, "description": "Refreshes in 3h"},
            ]},
            {"name": "Claude and GPT models", "buckets": [
                {"id": "3p-weekly", "name": "Weekly Limit Remaining", "window": "weekly", "remaining_fraction": 1.0},
            ]},
        ]}}})
        parsed = parse_antigravity_quota(raw)
        assert parsed is not None
        controller.set_quota(parsed)
        assert panel.quota_button.text() == "Quota Wk: 100%", "matches the active Claude model group"
        controller.set_usage(22.0, 220_000, 1_000_000, model="gemini-4-neon-medium")
        assert panel.quota_button.text() == "Quota Wk: 6% · 5h: 60%"
        assert "#e06c75" in panel.quota_button.styleSheet(), "low weekly quota highlights in red"
        assert "Gemini Models" in panel.quota_button.toolTip() and "Refreshes in 9h" in panel.quota_button.toolTip()
    finally:
        panel.disconnect_controller()


def test_interactive_context_popover_and_pending_feedback_pill() -> None:
    controller = AgentPanelController(MemorySettings())
    framed: list[list[str]] = []
    aside: list[list[str]] = []
    cleared: list[bool] = []
    actions = {
        "context_items": lambda: [
            {"name": "small.py", "state": "read", "tokens": 500},
            {"name": "huge.py", "state": "read", "tokens": 18_000},
            {"name": "parked", "state": "idea", "tokens": 9_000},
        ],
        "frame_nodes": lambda names: framed.append(list(names)) or True,
        "set_aside_nodes": lambda names: aside.append(list(names)) or list(names),
        "clear_ideas": lambda: cleared.append(True) or ["parked"],
        "pending_feedback": lambda: ["Feedback", "Feedback_1"],
    }
    panel = AgentPanel(controller, make_view=FakeView, board_actions=actions)
    try:
        controller.set_usage(45.0, 90_000, 200_000)
        controller.set_counts({"added": 1, "read": 2, "aside": 0, "idea": 1, "feedback": 2})

        # Pending feedback pill appears and frames pending notes on click.
        assert panel.feedback_button.text() == "2 feedback"
        assert panel.focus_pending_feedback()
        assert framed[-1] == ["Feedback", "Feedback_1"]

        # Context popover lists heaviest active items first (excluding parked ideas), with Frame & Set aside.
        menu = panel.build_context_menu()
        submenus = [act.menu() for act in menu.actions() if act.menu() is not None]
        titles = [m.title() for m in submenus]
        assert len(titles) == 2 and titles[0].startswith("huge.py (18 k)") and titles[1].startswith("small.py")
        submenus[0].actions()[0].trigger()  # Frame on board
        submenus[0].actions()[1].trigger()  # Set aside
        assert framed[-1] == ["huge.py"] and aside == [["huge.py"]]

        # Footer action clears parked ideas.
        clear_action = next(a for a in menu.actions() if "Clear 1 parked idea" in a.text())
        clear_action.trigger()
        assert cleared == [True]

        # Follow toggle syncs with controller.
        assert not controller.follow_agent
        panel.follow_button.setChecked(True)
        assert controller.follow_agent is True
    finally:
        panel.disconnect_controller()


def test_floating_canvas_prompt_bar_tracks_selection_sends_and_dismisses() -> None:
    from PySide6.QtWidgets import QWidget
    from pixelref.builtins.agent_panel.ui import CanvasPromptBar

    controller = AgentPanelController(MemorySettings())
    sent: list[str] = []
    controller.send_prompt = lambda text: sent.append(text) or True  # type: ignore[method-assign]
    returned: list[bool] = []
    selected = {"count": 0}
    host = QWidget()
    host.resize(800, 600)
    bar = CanvasPromptBar(
        controller,
        parent=host,
        selection_count=lambda: selected["count"],
        return_focus=lambda: returned.append(True),
    )
    try:
        assert bar.isHidden(), "hidden while no session is running"
        # Simulate running session.
        controller.process = type("P", (), {"running": True})()  # type: ignore[assignment]
        controller.state_changed.emit()
        assert not bar.isHidden() and bar.selection_badge.isHidden()

        selected["count"] = 2
        bar.refresh_selection()
        assert bar.selection_badge.text() == "2 selected" and not bar.selection_badge.isHidden()
        assert "2 selected items" in bar.input.placeholderText()

        bar.input.setText("Refactor these helpers")
        assert bar.submit()
        assert sent == ["Refactor these helpers"] and bar.input.text() == "" and returned == [True]

        bar.dismiss()
        assert bar.isHidden()
        assert bar.reveal_and_focus() and not bar.isHidden()
    finally:
        controller.process = None
        bar.disconnect_controller()
        host.deleteLater()


def test_auto_title_and_board_storage_pill() -> None:
    controller = AgentPanelController(MemorySettings())
    promoted: list[bool] = []
    panel = AgentPanel(controller, make_view=FakeView,
                       board_actions={"save_to_project": lambda: promoted.append(True)})
    try:
        controller.session_id = "s1"
        controller.session_name = "pixelRef 2026-12-19 23:13"
        renamed: list[tuple[str, str]] = []
        controller.session_renamed.connect(lambda sid, title: renamed.append((sid, title)))

        assert controller.set_status({
            "session_id": "s1",
            "ledger": {"total": 20_000, "title": "Semantic board_present layout"},
            "context_window": {"context_window_size": 200_000, "total_input_tokens": 20_000},
        })
        assert controller.session_name == "Semantic board_present layout"
        assert renamed == [("s1", "Semantic board_present layout")]

        # Storage pill shows Private -> clicking triggers promote callback; updates to In Project.
        controller.set_storage({"kind": "private", "label": "Private", "promoted": False, "tooltip": "Private board"})
        assert not panel.storage_button.isHidden() and panel.storage_button.text() == "Private"
        assert panel.promote_board() and promoted == [True]

        controller.set_storage({"kind": "project", "label": "In Project", "promoted": True, "tooltip": "docs/b.pxref"})
        assert panel.storage_button.text() == "In Project" and "#4cc9a6" in panel.storage_button.styleSheet()
    finally:
        panel.disconnect_controller()


# ---- Clicking documents and supported files to import into the current session ----------------


def test_resolve_file_target_handles_urls_fragments_and_relative_paths() -> None:
    from pixelref.builtins.agent_panel.terminal_view import resolve_file_target

    folder = tmp_dir()
    docs = folder / "docs"
    docs.mkdir()
    md = docs / "guide.md"
    md.write_text("# Guide\n", encoding="utf-8")
    spaced = folder / "My Notes.md"
    spaced.write_text("# Notes\n", encoding="utf-8")

    assert resolve_file_target(md.as_uri()) == md.resolve()
    assert resolve_file_target(f"{md.as_uri()}#L10-L20") == md.resolve()
    assert resolve_file_target(f"file://localhost{md.as_posix()}") == md.resolve()
    assert resolve_file_target(spaced.as_uri()) == spaced.resolve()
    assert resolve_file_target("file://remote-host/share/guide.md") is None
    assert resolve_file_target("docs/guide.md", [folder]) == md.resolve()
    assert resolve_file_target("./docs/guide.md:12:4", [folder]) == md.resolve()
    assert resolve_file_target("`docs/guide.md#L5-L9`", [folder]) == md.resolve()
    assert resolve_file_target("docs/missing.md", [folder]) is None


def test_bridge_routes_file_links_separately_from_web_urls() -> None:
    urls: list[str] = []
    files: list[str] = []
    signalled: list[str] = []
    configs: list[str] = []
    bridge = TerminalBridge(open_url=urls.append, open_file=files.append)
    bridge.file_clicked.connect(signalled.append)
    bridge.configure.connect(configs.append)
    bridge.ready()

    bridge.openUrl("https://example.com/page")
    bridge.openUrl("file:///tmp/notes.md#L1-L5")
    bridge.openFile("docs/plan.md")
    bridge.openUrl("javascript:alert(1)")

    assert urls == ["https://example.com/page"]
    assert files == ["file:///tmp/notes.md#L1-L5", "docs/plan.md"]
    assert signalled == ["file:///tmp/notes.md#L1-L5", "docs/plan.md"]

    bridge.set_file_extensions([".MD", "png", ".md"])
    assert bridge.config["fileExtensions"] == [".md", ".png"]
    assert json.loads(configs[-1])["fileExtensions"] == [".md", ".png"]


def test_clicking_supported_files_imports_into_current_session(monkeypatch) -> None:
    from PySide6.QtGui import QImage

    monkeypatch.setattr(terminal_view, "make_web_view", FakeView)
    folder = tmp_dir()
    md = folder / "design.md"
    md.write_text("# Design Doc\n\nHello from agent.\n", encoding="utf-8")
    img_path = folder / "preview.png"
    img = QImage(32, 32, QImage.Format_RGBA8888)
    img.fill(0xFF336699)
    assert img.save(str(img_path))
    unsupported = folder / "raw.xyz"
    unsupported.write_text("not importable", encoding="utf-8")

    h = make()
    try:
        assert h.run("load_plugin", "agent_panel"), h.session.plugins.get("agent_panel").error
        service = h.service("agent_panel")
        service.controller.set_project_dir(folder)
        h.app.run_command("panels.set_mode", "agent", "docked")
        assert pump(lambda: service.panel() is not None and service.panel().isVisible())
        panel = service.panel()
        assert panel.terminal is not None
        exts = panel.terminal.bridge.config.get("fileExtensions") or []
        assert ".md" in exts and ".markdown" in exts and ".png" in exts

        # Clicking an OSC 8 / plain file:// markdown link imports a Markdown node into the session.
        panel.terminal.bridge.openUrl(f"{md.as_uri()}#L1-L3")
        md_nodes = [n for n in h.session.scene.iter_nodes() if n.node_type == "annotation_markdown"]
        assert len(md_nodes) == 1
        assert "Design Doc" in str(md_nodes[0].attrs.get("markdown") or "")

        # Clicking a relative supported image path imports an Image node into the session.
        panel.terminal.bridge.openFile("preview.png")
        img_nodes = [n for n in h.session.scene.iter_nodes() if n.node_type == "image"]
        assert len(img_nodes) == 1

        # Clicking unsupported or missing files adds nothing and doesn't crash.
        before_count = len(h.session.scene.nodes)
        panel.terminal.bridge.openFile(str(unsupported))
        panel.terminal.bridge.openFile("missing.md")
        assert len(h.session.scene.nodes) == before_count
    finally:
        try:
            h.run("unload_plugin", "agent_panel")
            h.run("unload_plugin", "agent_bridge")
        except Exception:  # noqa: BLE001
            pass
        h.close()


def test_history_view_linkifies_and_imports_clicked_files() -> None:
    from PySide6.QtCore import QUrl

    from pixelref.builtins.agent_panel.history import SessionHistory
    from pixelref.builtins.agent_panel.history_view import SessionsDialog, text_html

    rendered = text_html(
        "See [spec](file:///tmp/spec.md), docs/guide.md:12, and https://example.com/a.md",
        file_extensions=[".md", ".png"],
    )
    assert "href='file:///tmp/spec.md'" in rendered
    assert "href='pxref-file:docs/guide.md%3A12'" in rendered
    assert "href='https://example.com/a.md'" in rendered
    assert "pxref-file:a.md" not in rendered

    clicked: list[str] = []
    dialog = SessionsDialog(
        SessionHistory(MemorySettings()),
        str(tmp_dir()),
        resume=lambda *_a: True,
        open_file=clicked.append,
        file_extensions=[".md"],
    )
    dialog._on_anchor_clicked(QUrl("file:///tmp/spec.md"))
    dialog._on_anchor_clicked(QUrl("pxref-file:docs/guide.md%3A12"))
    assert clicked == ["file:///tmp/spec.md", "docs/guide.md:12"]
    dialog.deleteLater()


def test_follow_and_quota_refresh_and_disabled_buckets(monkeypatch) -> None:
    from pixelref.builtins.agent_panel.backends import parse_antigravity_quota
    from pixelref.builtins.agent_panel.ui import quota_display

    # 1. parse_antigravity_quota skips disabled buckets (e.g. 3p-5h disabled: true).
    raw = json.dumps({"command": {"name": "usage", "data": {"groups": [
        {"name": "Gemini Models", "buckets": [
            {"id": "gemini-weekly", "name": "Weekly", "window": "weekly", "remaining_fraction": 0.85},
            {"id": "gemini-5h", "name": "5h", "window": "5h", "remaining_fraction": 0.90},
        ]},
        {"name": "Claude and GPT models", "buckets": [
            {"id": "3p-weekly", "name": "Weekly", "window": "weekly", "remaining_fraction": 0.0},
            {"id": "3p-5h", "name": "5h", "window": "5h", "remaining_fraction": 1.0, "disabled": True},
        ]},
    ]}}})
    parsed = parse_antigravity_quota(raw)
    assert parsed is not None
    third_party = next(g for g in parsed["groups"] if "Claude" in g["name"])
    assert [b["id"] for b in third_party["buckets"]] == ["3p-weekly"]

    # 2. Before model is populated, quota_display picks the primary group (Gemini), not depleted 3p.
    shown = quota_display(parsed, model="")
    assert shown is not None
    assert shown[0] == "Quota Wk: 85% · 5h: 90%"
    assert "3p-5h" not in shown[1]

    # 3. follow() resolves backend without NameError, refresh_quota uses session_backend, and
    #    new turns in set_status() arm the debounced quota refresh timer.
    from PySide6.QtCore import QObject, Signal

    class _StubProcess(QObject):
        output = Signal(bytes)
        finished = Signal(int)

        def __init__(self, parent=None):
            super().__init__(parent)
            self.running = False

        def start(self, *_a, **_kw):
            self.running = True

        def terminate(self):
            self.running = False

        def kill_now(self):
            self.running = False

        def write(self, _data: bytes):
            pass

        def resize(self, _c: int, _r: int):
            pass

    folder = tmp_dir()
    controller = AgentPanelController(
        settings=MemorySettings(),
        process_factory=lambda owner: _StubProcess(owner),
        which=lambda name: f"/usr/bin/{name}",
    )
    controller.set_backend("antigravity")
    assert controller.start(project_dir=str(folder), session_id="s-old")
    # Switching the dropdown backend while running should not break follow() or _active_backend().
    controller.set_backend("claude")
    assert controller._active_backend().id == "antigravity"
    assert controller.follow("s-new")
    assert controller.session_id == "s-new"
    assert controller._last_quota_turns == 0

    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    assert controller.set_status({
        "session_id": "s-new",
        "model": "gemini-3.5-pro",
        "context_window": {"context_window_size": 1_000_000, "total_input_tokens": 50_000},
        "ledger": {"total": 50_000, "turns": 1},
    })
    assert controller._last_quota_turns == 1
    assert controller._quota_turn_timer.isActive()
    controller.shutdown()


def test_a_quota_command_that_cannot_start_never_takes_the_app_down() -> None:
    """The panel goes away before Qt has deleted the failed process (it used to abort pixelRef)."""
    controller = AgentPanelController(settings=MemorySettings(), which=lambda name: f"/nowhere/{name}")
    controller.set_backend("antigravity")
    assert controller.refresh_quota()
    end = time.monotonic() + 5
    while controller._quota_proc is not None and time.monotonic() < end:
        APP.processEvents()
    assert controller._quota_proc is None, "ready to ask again"
    controller.refresh_quota()
    controller.shutdown()
    del controller
    flush_deleted()


def test_the_assistant_says_hello_until_the_first_output_and_hops_while_running(monkeypatch) -> None:
    monkeypatch.setattr(pty_proc, "available", lambda: True)  # the fake view: any system
    controller = AgentPanelController(MemorySettings())
    panel = AgentPanel(controller, make_view=FakeView)
    panel.resize(460, 520)
    panel.show()
    APP.processEvents()
    assert panel.welcome is not None and panel.welcome.isVisible(), "an empty terminal says hello"
    assert "pixelRef assistant" in panel.welcome.title.text()
    assert not panel.mascot.running
    panel.mascot.poke()
    assert panel.mascot._bob.state() != panel.mascot._bob.State.Running, "resting: no hop"
    controller.notify("hello from the agent")  # through the controller: kept for later panels
    assert not panel.welcome.isVisible(), "the first output hides it"
    panel.mascot.set_running(True)
    panel.mascot.poke()
    assert panel.mascot._bob.state() == panel.mascot._bob.State.Running, "it hops while the agent writes"
    # A panel made later, with output already in the terminal, doesn't say hello again.
    later = AgentPanel(controller, make_view=FakeView)
    later.show()
    APP.processEvents()
    assert later.welcome is not None and not later.welcome.isVisible()
    later.disconnect_controller()
    panel.disconnect_controller()


def test_the_buttons_drop_their_labels_together_when_the_panel_is_narrow(monkeypatch) -> None:
    monkeypatch.setattr(pty_proc, "available", lambda: True)
    panel = AgentPanel(AgentPanelController(MemorySettings()), make_view=FakeView, show_history=lambda: None)
    pills = (panel.start_button, panel.new_button, panel.rebuild_button, panel.history_button, panel.follow_button,
             panel.clear_button)
    panel.resize(900, 500)
    panel.show()
    APP.processEvents()
    assert {b.toolButtonStyle() for b in pills} == {Qt.ToolButtonTextBesideIcon}
    panel.resize(panel.minimumSizeHint().width(), 500)
    APP.processEvents()
    assert {b.toolButtonStyle() for b in pills} == {Qt.ToolButtonIconOnly}, "all at once, never some"
    row = panel.button_row
    assert row.minimumSizeHint().width() < row.sizeHint().width() - 150, "icons alone take much less room"
    panel.resize(900, 500)
    APP.processEvents()
    assert {b.toolButtonStyle() for b in pills} == {Qt.ToolButtonTextBesideIcon}, "and back with room"
    panel.disconnect_controller()
