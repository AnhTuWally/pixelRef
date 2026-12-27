"""The Agent panel: the context strip, the terminal, and the controller that runs ``claude``.

``AgentPanelController`` owns the running session (one per app, whichever panel shows it) and is
offered as the ``agent_panel`` service. ``AgentPanel`` is the widget: it shows the controller's
output, sends it the user's keys, and is replaced freely (docked, floating, pop-up) without
touching the session; a new panel replays what the terminal showed so far. New session, Rebuild
and Resume are :class:`.sessions.SessionFlow`'s.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import sys
import time
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from PySide6.QtCore import QEvent, QObject, QProcess, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPainterPath
from PySide6.QtWidgets import (QFileDialog, QFrame, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QMenu,
                               QMessageBox, QSizePolicy, QToolButton, QVBoxLayout, QWidget)
from shiboken6 import isValid

from pixelref.plugin_api import CommandError
from pixelref.ui.glass import Sheet
from pixelref.ui.icons import icon
from pixelref.ui.panels import PanelType

from . import pty_proc
from .backends import CLAUDE_MISSING, DEFAULT_BACKEND_ID, AgentBackend, get_backend, list_backends
from .history import SessionHistory, normalize
from .mascot import MascotAvatar, WelcomeCard
from .sessions import USAGE_HINT, USAGE_STRONG, SessionFlow, usage_level
from .terminal_view import TerminalWidget, key_matches, normalize_extensions, resolve_file_target

log = logging.getLogger(__name__)

PANEL_ID = "agent"
TOGGLE_ACTION = "agent.toggle"
TOGGLE_KEY = "Ctrl+Shift+A"
ASK_KEY = "Ctrl+Alt+K"
CLEAR_KEY = "Ctrl+Shift+Backspace"
CLEAR_ACTION = "agent.clear_message"
# Clearing the agent's message box: Ctrl+U and Ctrl+K delete the line before and after the cursor, then
# the line break. Unlike Esc or Ctrl+C they never interrupt the agent, and do nothing in an empty box.
# Sent in small bursts: Claude Code takes many keys at once for a paste and ignores them.
CLEAR_BURST = b"\x15" * 10 + b"\x0b" * 10
CLEAR_BURSTS = 10
CLEAR_INTERVAL_MS = 40
PROJECT_KEY = "project_dir"
BACKEND_KEY = "agent_backend"
CUSTOM_COMMAND_KEY = "custom_command"
FOLLOW_KEY = "follow_agent"
HISTORY_LIMIT = 2 * 1024 * 1024  # bytes of terminal output a newly created panel replays
STATUS_EVENT = "agent.status"  # the bridge's: the status line reported the context window's use
CLASSIC_SCREEN_ENV = "CLAUDE_CODE_DISABLE_ALTERNATE_SCREEN"
WINDOWS_11_BUILD = 22000
COUNTS_DELAY_MS = 250  # the context counts are recounted this long after the board changes
RECAP_EVENT = "agent.recap"  # the bridge's: the agent wrote a recap (a Rebuild waits for it)
SESSION_EVENT = "agent.session"  # the bridge's: a conversation began or ended
ACTIVITY_EVENT = "agent.activity"  # the bridge's: nodes the agent just added/updated on the board
NOTICE_MS = 10_000  # how long a notice stays in the strip
CACHE_TICK_MS = 30_000  # how often the prompt cache's countdown is refreshed
QUOTA_INTERVAL_MS = 60_000  # how often account quota usage is refreshed while a session runs
REBUILD_TIPS = (
    "Start a fresh session with a recap: the agent writes what was decided and what's open, then a new "
    "session starts with it and with your \"You added\" items",
    f"The conversation is past {USAGE_HINT:.0f}% full: a rebuild now keeps the next one small and focused",
    f"The conversation is past {USAGE_STRONG:.0f}% full: the agent will soon compact it. Rebuild to start "
    "fresh with a recap instead",
)
REBUILD_STYLES = (
    "",
    "QToolButton { color: #e5c07b; background: rgba(229, 192, 123, 22); border: 1px solid #e5c07b;"
    " border-radius: 11px; padding: 2px 9px; }",
    "QToolButton { color: #ffe3e5; background: #6b2a30; border: 1px solid #e06c75; border-radius: 11px;"
    " padding: 2px 9px; font-weight: bold; }",
)

# The panel's look: the strip is a soft rounded card, its buttons are pills (Start in mint, Stop in a
# soft red, Follow lit while on), and the terminal sits in a rounded frame of its own colour.
PANEL_STYLE = """
#agentContextStrip {
    background: #1a1d24; border: 1px solid #262a33; border-radius: 12px;
}
#agentContextStrip QToolButton {
    background: rgba(255, 255, 255, 10); border: 1px solid rgba(255, 255, 255, 16);
    border-radius: 11px; padding: 2px 7px; color: #c7cbd4;
}
#agentContextStrip QToolButton:hover {
    background: rgba(255, 255, 255, 24); border-color: rgba(255, 255, 255, 36); color: #ffffff;
}
#agentContextStrip QToolButton:pressed { background: rgba(255, 255, 255, 6); }
#agentContextStrip QToolButton:disabled {
    color: #5c6370; background: rgba(255, 255, 255, 5); border-color: rgba(255, 255, 255, 8);
}
#agentContextStrip QToolButton#agentStartButton[running="false"] {
    background: #2a6e58; border-color: #4cc9a6; color: #eafff7; font-weight: bold;
}
#agentContextStrip QToolButton#agentStartButton[running="false"]:hover { background: #33876b; }
#agentContextStrip QToolButton#agentStartButton[running="true"] {
    background: rgba(224, 108, 117, 36); border-color: #e06c75; color: #ffd9dc;
}
#agentContextStrip QToolButton#agentStartButton[running="true"]:hover { background: rgba(224, 108, 117, 64); }
#agentContextStrip QToolButton#agentFollowButton:checked {
    background: rgba(61, 142, 240, 56); border-color: #3d8ef0; color: #e6f0ff;
}
QFrame#agentTerminalFrame {
    background: #14161a; border: 1px solid #262a33; border-radius: 12px;
}
"""

# What fills the context window (the bridge's transcript ledger), drawn in this order and colour.
SEGMENTS = (("system", "#5c6370"), ("chat", "#8a93a3"), ("added", "#5a9bf0"), ("read", "#4cc9a6"),
            ("edits", "#e5a05a"), ("agents", "#aa82dc"), ("board", "#56b6c2"), ("tools", "#7f848e"))

DIM, RESET = "\x1b[2m", "\x1b[0m"
ENDED_TEXT = "[session ended — press Start for a new one]"
NOT_AVAILABLE = "The Agent panel's terminal is not available on this system (requires Linux or Windows 10+)."

CommandBuilder = Callable[..., Sequence[str]]


def default_command_builder() -> CommandBuilder:
    """``agent_bridge.launch.claude_command``, imported when a session starts (the bridge plugin
    is a separate part and may be updated on its own)."""
    from pixelref.builtins.agent_bridge.launch import claude_command

    return claude_command


def session_name(project_dir: str | os.PathLike[str], when: datetime | None = None) -> str:
    """``"<project folder name> <YYYY-MM-DD HH:MM>"``: how the session is listed in ``claude --resume``."""
    return f"{Path(project_dir).name or str(project_dir)} {(when or datetime.now()):%Y-%m-%d %H:%M}"


def _message(text: str) -> bytes:
    return f"\r\n{DIM}{text}{RESET}\r\n".encode()


class AgentPanelController(QObject):
    """The running Claude Code session (see the module docstring).

    ``command_builder(project_dir, *, session_id, name, resume, fork, initial_prompt) -> argv``
    defaults to ``agent_bridge.launch.claude_command``; ``ask_folder(start_dir) -> str`` asks
    which project folder to use (a folder dialog); ``process_factory(parent) -> PtyProcess``.
    All three can be replaced (tests use a plain script instead of ``claude``).
    """

    output = Signal(bytes)  # what the terminal shows (the program's output and the panel's notes)
    state_changed = Signal()  # running, session or project folder changed
    usage_changed = Signal(object)  # {"percent", "tokens", "window"} or None (nothing reported yet)
    quota_changed = Signal(object)  # {"groups": [...]} or None (account quota usage)
    counts_changed = Signal(object)  # {"added", "read", "aside"} or None (no session)
    storage_changed = Signal(object)  # {"kind", "label", "tooltip", "promoted"} or None
    follow_changed = Signal(bool)   # auto-frame items the agent adds on the board
    session_started = Signal(dict)  # {"session_id", "name", "project_dir", "resume", "fork"}
    session_ended = Signal(dict)  # the same, plus "exit_code"
    session_renamed = Signal(str, str)  # (session_id, new_title)

    def __init__(self, settings: Any = None, *, command_builder: CommandBuilder | None = None,
                 ask_folder: Callable[[str], str | None] | None = None,
                 process_factory: Callable[[QObject], Any] | None = None,
                 which: Callable[[str], str | None] = shutil.which,
                 parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.settings = settings
        self.command_builder = command_builder
        self.ask_folder = ask_folder
        self.process_factory = process_factory or (lambda owner: pty_proc.PtyProcess(owner))
        self.which = which
        self.process: Any = None
        self.session_id: str | None = None
        self.session_name: str | None = None
        self.session_project: str | None = None  # the folder the running session started in
        self.session_backend: str | None = None  # the backend id the running session started with
        self._backend_id: str = DEFAULT_BACKEND_ID
        self._custom_command: str = ""
        self.usage: dict[str, Any] | None = None
        self.quota: dict[str, Any] | None = None
        self.counts: dict[str, int] | None = None
        self.storage: dict[str, Any] | None = None
        self._quota_proc: QProcess | None = None
        self._quota_timer = QTimer(self)
        self._quota_timer.setInterval(QUOTA_INTERVAL_MS)
        self._quota_timer.timeout.connect(self._auto_refresh_quota)
        self._quota_turn_timer = QTimer(self)
        self._quota_turn_timer.setSingleShot(True)
        self._quota_turn_timer.setInterval(2000)
        self._quota_turn_timer.timeout.connect(self._auto_refresh_quota)
        self._last_quota_turns = 0
        self.last_error: str = ""
        self.size = (100, 30)
        self._history = bytearray()
        self._info: dict[str, Any] = {}
        self._pending_restart: dict[str, Any] | None = None
        self._stopping = False
        self._provisional_session_id = False

    # ---- State -------------------------------------------------------------------------------

    @property
    def available(self) -> bool:
        return pty_proc.available()

    @property
    def running(self) -> bool:
        return self.process is not None and bool(self.process.running)

    @property
    def stopping(self) -> bool:
        return self._stopping and self.running

    @property
    def provisional_session_id(self) -> bool:
        """True while ``session_id`` is a placeholder waiting for the backend's real conversation id."""
        return self._provisional_session_id and self.running

    @property
    def backend_id(self) -> str:
        """The selected agent backend id (defaults to ``claude``)."""
        if self.settings is not None:
            saved = str(self.settings.value(BACKEND_KEY, "") or "")
            if saved:
                return get_backend(saved).id
        return get_backend(self._backend_id).id

    @property
    def backend(self) -> AgentBackend:
        """The selected :class:`.backends.AgentBackend`."""
        return get_backend(self.backend_id)

    def set_backend(self, backend_id: str) -> str:
        """Use ``backend_id`` for the next session (a running session keeps its current agent)."""
        chosen = get_backend(backend_id).id
        self._backend_id = chosen
        if self.settings is not None:
            self.settings.setValue(BACKEND_KEY, chosen)
        self.state_changed.emit()
        return chosen

    @property
    def custom_command(self) -> str:
        """The user-configured terminal command when ``backend_id == "custom"``."""
        if self.settings is not None:
            saved = str(self.settings.value(CUSTOM_COMMAND_KEY, "") or "")
            if saved or self._custom_command == "":
                return saved
        return self._custom_command

    def set_custom_command(self, command: str) -> str:
        """Remember the custom terminal command for the ``custom`` backend."""
        text = str(command or "").strip()
        self._custom_command = text
        if self.settings is not None:
            self.settings.setValue(CUSTOM_COMMAND_KEY, text)
        self.state_changed.emit()
        return text

    @property
    def project_dir(self) -> str:
        """The remembered project folder ("" when none was chosen yet)."""
        if self.settings is None:
            return ""
        return str(self.settings.value(PROJECT_KEY, "") or "")

    def set_project_dir(self, path: str | os.PathLike[str]) -> None:
        """Use ``path`` for the next session (the running one keeps its folder)."""
        text = str(Path(path).expanduser())
        if self.settings is not None:
            self.settings.setValue(PROJECT_KEY, text)
        self.state_changed.emit()

    def choose_project_dir(self) -> str | None:
        """Ask for a project folder (starting at the last one, else home); remember the answer."""
        if self.ask_folder is None:
            return None
        start = self.project_dir if self.project_dir and Path(self.project_dir).is_dir() else str(Path.home())
        chosen = self.ask_folder(start)
        if not chosen:
            return None
        self.set_project_dir(chosen)
        return self.project_dir

    def history(self) -> bytes:
        return bytes(self._history)

    # ---- Sessions ----------------------------------------------------------------------------

    def start(self, resume: str | None = None, fork: bool = False, initial_prompt: str | None = None,
              project_dir: str | os.PathLike[str] | None = None, session_id: str | None = None) -> bool:
        """Start ``claude`` in the project folder (asking for one the first time). ``resume``: a
        session id to continue (``fork=True`` continues it as a new session). ``session_id``: the
        new session's id (a new one by default). False, with the reason shown in the terminal,
        when nothing started."""
        self.last_error = ""
        if self.running:
            return False
        if not self.available:
            return self._fail(NOT_AVAILABLE)
        if project_dir is not None:
            self.set_project_dir(project_dir)
        folder = self.project_dir
        if not folder or not Path(folder).is_dir():
            folder = self.choose_project_dir() or ""
            if not folder:
                return False
        backend = self.backend
        new_id = session_id or str(uuid.uuid4())
        session_id = resume if resume and not fork else new_id
        name = session_name(folder)
        try:
            if self.command_builder is not None:
                argv = list(self.command_builder(folder, session_id=session_id, name=name, resume=resume, fork=fork,
                                                 initial_prompt=initial_prompt))
            else:
                argv = list(backend.build_command(folder, session_id=session_id, name=name, resume=resume, fork=fork,
                                                  initial_prompt=initial_prompt, custom_command=self.custom_command))
        except ImportError as exc:
            return self._fail(f"The agent bridge plugin isn't available ({exc}).")
        except Exception as exc:  # noqa: BLE001  (shown to the user, the panel stays usable)
            log.exception("building the agent command failed")
            return self._fail(f"Couldn't prepare the session: {exc}")
        if not argv:
            if backend.is_custom:
                return self._fail(backend.missing_message())
            return self._fail("Couldn't prepare the session: no command.")
        if self.which(argv[0]) is None:
            program = Path(argv[0]).name.lower()
            if program in ("claude", "claude.exe", "claude.cmd", "claude.bat"):
                return self._fail(CLAUDE_MISSING)
            exe = backend.executable.lower()
            if exe and program in (exe, f"{exe}.exe", f"{exe}.cmd", f"{exe}.bat"):
                return self._fail(backend.missing_message(argv[0]))
            return self._fail(f"Couldn't find the program '{argv[0]}'.")
        process = self.process_factory(self)
        process.output.connect(self._on_output)
        process.finished.connect(self._on_finished)
        self._history.clear()
        self._emit(b"\x1bc")  # a fresh terminal: modes a previous session left on are reset
        provisional = (not resume) and (not backend.accepts_session_id)
        try:
            if isinstance(process, pty_proc.PtyProcess):
                extra_env: dict[str, str] = {}
                try:
                    from pixelref.builtins.agent_bridge.launch import agent_env, ensure_antigravity_plugin

                    extra_env = agent_env(folder, session_id=None if provisional else session_id)
                    if backend.id == "antigravity":
                        ensure_antigravity_plugin()
                except Exception:  # noqa: BLE001
                    pass
                extra_env.update(scrolling_env(backend.id))
                env = pty_proc.terminal_env(unset=backend.env_unset or ("CLAUDECODE",), extra=extra_env)
                process.start(argv, cwd=folder, env=env, cols=self.size[0], rows=self.size[1],
                              exit_text=backend.exit_text)
            else:
                process.start(argv, cwd=folder, cols=self.size[0], rows=self.size[1])
        except (OSError, RuntimeError) as exc:
            process.deleteLater()
            return self._fail(f"Couldn't start '{argv[0]}': {exc}")
        self.process = process
        self.session_id, self.session_name, self.session_project = session_id, name, folder
        self.session_backend = backend.id
        self._stopping = False
        self._provisional_session_id = provisional
        self._last_quota_turns = 0
        self._quota_turn_timer.stop()
        self._info = {"session_id": session_id, "name": name, "project_dir": folder, "resume": resume,
                      "fork": bool(fork), "agent": backend.id}
        self.set_usage(None)
        self.state_changed.emit()
        self.session_started.emit(dict(self._info))
        if backend.quota_command and not os.environ.get("PYTEST_CURRENT_TEST"):
            self._quota_timer.start()
            self.refresh_quota()
        return True

    def stop(self) -> None:
        """End the session: ``/exit``, then SIGTERM, then SIGKILL (``session_ended`` follows)."""
        if self.running:
            self._stopping = True
            self.process.terminate()
            self.state_changed.emit()

    def restart(self, resume: str | None = None, fork: bool = False, initial_prompt: str | None = None,
                project_dir: str | os.PathLike[str] | None = None, session_id: str | None = None) -> bool:
        """Start a new session once the running one (if any) has ended. True when it started now;
        when a session is still running, it starts after that one ends (and True is returned)."""
        args = {"resume": resume, "fork": fork, "initial_prompt": initial_prompt, "project_dir": project_dir,
                "session_id": session_id}
        if not self.running:
            return self.start(**args)
        self._pending_restart = args
        self.stop()
        return True

    def shutdown(self) -> None:
        """The app is closing (or the plugin turned off): end the session before returning."""
        self._pending_restart = None
        self._quota_timer.stop()
        self._quota_turn_timer.stop()
        if self._quota_proc is not None:
            self._quota_proc.kill()
            self._quota_proc.waitForFinished(500)
            self._quota_proc = None
        if self.process is not None:
            try:
                self.process.kill_now()
            except Exception:  # noqa: BLE001
                log.exception("ending the agent session failed")

    # ---- Terminal traffic --------------------------------------------------------------------

    @property
    def follow_agent(self) -> bool:
        """Auto-frame items on the board when the agent adds them."""
        if self.settings is not None:
            return bool(self.settings.value(FOLLOW_KEY, False, type=bool))
        return getattr(self, "_follow_agent", False)

    def set_follow_agent(self, on: bool) -> bool:
        enabled = bool(on)
        self._follow_agent = enabled
        if self.settings is not None:
            self.settings.setValue(FOLLOW_KEY, enabled)
        self.follow_changed.emit(enabled)
        return enabled

    def send_prompt(self, text: str) -> bool:
        """Send a prompt directly into the running agent terminal (with current board selection)."""
        cleaned = str(text or "").strip()
        if not cleaned or not self.running:
            return False
        self.write(cleaned.encode("utf-8"))
        QTimer.singleShot(200, lambda: self.write(b"\r") if self.running else None)
        return True

    def clear_message(self) -> bool:
        """Empty the agent's message box without sending it or interrupting the agent."""
        if not self.running:
            return False
        process = self.process

        def burst(left: int) -> None:
            if self.process is not process or not self.running:
                return
            self.write(CLEAR_BURST)
            if left > 1:
                QTimer.singleShot(CLEAR_INTERVAL_MS, self, lambda: burst(left - 1))

        burst(CLEAR_BURSTS)
        return True

    def write(self, data: bytes) -> None:
        if self.running:
            self.process.write(data)

    def resize(self, cols: int, rows: int) -> None:
        self.size = (max(1, int(cols)), max(1, int(rows)))
        if self.process is not None:
            self.process.resize(*self.size)

    def notify(self, text: str) -> None:
        """A dim note in the terminal (not sent to the program)."""
        self._emit(_message(text))

    # ---- Context use (fed by phase 2) --------------------------------------------------------

    def set_usage(self, percent: float | None, tokens: int | None = None, window: int | None = None,
                  ledger: dict[str, Any] | None = None, *, output_tokens: int | None = None,
                  cost_usd: float | None = None, model: str | None = None) -> None:
        """How full the conversation is: ``percent`` of the context ``window`` (``tokens`` used), and
        what fills it (``ledger``, from the transcript). None clears it (nothing reported yet)."""
        self.usage = None if percent is None else {"percent": float(percent), "tokens": tokens, "window": window}
        if self.usage is not None:
            if ledger:
                self.usage["ledger"] = ledger
            if output_tokens is not None:
                self.usage["output_tokens"] = int(output_tokens)
            if cost_usd is not None:
                self.usage["cost_usd"] = float(cost_usd)
            if model:
                self.usage["model"] = str(model)
        self.usage_changed.emit(self.usage)

    def set_status(self, status: dict[str, Any]) -> bool:
        """The bridge's ``agent.status`` payload: when it is this session's, show its use of the
        context window (``total_input_tokens`` of ``context_window_size``). True when shown."""
        if not isinstance(status, dict) or not self.session_id or status.get("session_id") != self.session_id:
            return False
        window = status.get("context_window") if isinstance(status.get("context_window"), dict) else {}
        ledger = status.get("ledger") if isinstance(status.get("ledger"), dict) else None
        try:
            size = int(window.get("context_window_size") or 0)
            used = window.get("total_input_tokens")
            tokens = int(used) if used is not None else None
            if ledger and ledger.get("total"):
                tokens = int(ledger["total"])  # what is in the window now, from the transcript
            if window.get("used_percentage") is not None:
                percent = float(window["used_percentage"])  # the figure Claude Code itself shows
                if tokens is None and size:
                    tokens = round(percent * size / 100.0)
            elif size and tokens is not None:
                percent = tokens * 100.0 / size
            else:
                return False
            out_raw = window.get("total_output_tokens")
            output_tokens = int(out_raw) if out_raw is not None else None
            cost_raw = status.get("cost")
            if isinstance(cost_raw, dict):
                cost_raw = cost_raw.get("total_cost_usd")
            cost_usd = float(cost_raw) if cost_raw is not None else None
            model_raw = status.get("model")
            if isinstance(model_raw, dict):
                model = str(model_raw.get("display_name") or model_raw.get("id") or "") or None
            else:
                model = str(model_raw).strip() if model_raw else None
        except (TypeError, ValueError):
            return False
        self.set_usage(percent, tokens, size or None, ledger,
                       output_tokens=output_tokens, cost_usd=cost_usd, model=model)
        turns = int((ledger or {}).get("turns") or 0)
        if turns > self._last_quota_turns:
            self._last_quota_turns = turns
            if self.running and not os.environ.get("PYTEST_CURRENT_TEST"):
                if self._active_backend().quota_command:
                    self._quota_turn_timer.start()
        auto_title = str((ledger or {}).get("title") or "").strip()
        if auto_title and _is_default_session_name(self.session_name):
            self.rename_session(auto_title)
        return True

    def rename_session(self, title: str) -> bool:
        """Update the active session's title (e.g. auto-titled from the first user prompt)."""
        cleaned = str(title or "").strip()
        if not cleaned or cleaned == self.session_name:
            return False
        self.session_name = cleaned
        if isinstance(self._info, dict):
            self._info = dict(self._info, name=cleaned)
        self.state_changed.emit()
        if self.session_id:
            self.session_renamed.emit(self.session_id, cleaned)
        return True

    def set_storage(self, storage: dict[str, Any] | None) -> None:
        """Current session board storage state (Private / In Project / In Library)."""
        if storage != self.storage:
            self.storage = storage
            self.storage_changed.emit(self.storage)

    def adopt_session_id(self, session_id: str) -> bool:
        """Replace a provisional placeholder session id with the real conversation id reported by
        the backend's SessionStart hook (e.g. Antigravity)."""
        if not self.running or not session_id or session_id == self.session_id:
            return False
        self.session_id = session_id
        self._provisional_session_id = False
        self._info = dict(self._info, session_id=session_id)
        self.state_changed.emit()
        return True

    def follow(self, session_id: str) -> bool:
        """The running agent began another conversation (e.g. ``/clear``): it is now this one."""
        if not self.running or not session_id or session_id == self.session_id:
            return False
        self.session_id = session_id
        self._provisional_session_id = False
        self._last_quota_turns = 0
        self._quota_turn_timer.stop()
        self._info = dict(self._info, session_id=session_id, resume=None, fork=False)
        self.set_usage(None)
        self.state_changed.emit()
        self.session_started.emit(dict(self._info))
        backend = self._active_backend()
        if backend.quota_command and not os.environ.get("PYTEST_CURRENT_TEST"):
            self._quota_timer.start()
            self.refresh_quota()
        return True

    def _active_backend(self) -> AgentBackend:
        """The running session's backend, or the selected dropdown backend when idle."""
        if self.running and self.session_backend:
            return get_backend(self.session_backend)
        return self.backend

    def set_quota(self, quota: dict[str, Any] | None) -> None:
        """Account/plan quota usage (e.g. from ``agy usage --json``)."""
        if quota != self.quota:
            self.quota = quota
            self.quota_changed.emit(self.quota)

    def _auto_refresh_quota(self) -> None:
        if self.running and not os.environ.get("PYTEST_CURRENT_TEST"):
            self.refresh_quota()

    def refresh_quota(self) -> bool:
        """Run the active backend's quota command asynchronously (non-blocking) and update ``quota``."""
        backend = self._active_backend()
        if not backend.quota_command or backend.parse_quota is None:
            return False
        if self._quota_proc is not None and self._quota_proc.state() != QProcess.NotRunning:
            return False
        program = self.which(backend.quota_command[0])
        if not program:
            return False
        proc = QProcess(self)
        self._quota_proc = proc
        parser = backend.parse_quota

        def cleanup() -> None:
            if self._quota_proc is proc:
                self._quota_proc = None
            # Without this, throwing the panel away before Qt has deleted the process ends pixelRef.
            proc.finished.disconnect(done)
            proc.errorOccurred.disconnect(failed)
            proc.deleteLater()

        def done(_code: int, _status: Any) -> None:
            raw = bytes(proc.readAllStandardOutput()).decode("utf-8", errors="replace")
            cleanup()
            parsed = parser(raw)
            if parsed is not None:
                self.set_quota(parsed)

        def failed(err: Any) -> None:
            log.debug("quota command %s failed (%s)", program, err)
            cleanup()

        proc.finished.connect(done)
        proc.errorOccurred.connect(failed)
        proc.start(program, list(backend.quota_command[1:]))
        return True

    def set_counts(self, counts: dict[str, int] | None) -> None:
        """How many items the conversation has in context: added, read, set aside, and (when given)
        stale, decisions and ideas (None: no session)."""
        if counts is not None:
            keys = ["added", "read", "aside"]
            if "stale" in counts:
                keys.append("stale")
            for extra in ("decision", "idea", "feedback"):
                if int(counts.get(extra, 0)) > 0:
                    keys.append(extra)
            counts = {k: int(counts.get(k, 0)) for k in keys}
        if counts != self.counts:
            self.counts = counts
            self.counts_changed.emit(self.counts)

    # ---- Internals ---------------------------------------------------------------------------

    def _fail(self, text: str) -> bool:
        self.last_error = text
        self.notify(text)
        self.state_changed.emit()
        return False

    def _emit(self, data: bytes) -> None:
        self._history += data
        if len(self._history) > HISTORY_LIMIT:
            del self._history[:len(self._history) - HISTORY_LIMIT]
        self.output.emit(data)

    def _on_output(self, data: bytes) -> None:
        if self.sender() is self.process:
            self._emit(data)

    def _on_finished(self, code: int) -> None:
        process = self.sender()
        if process is not None and process is not self.process:
            return
        info = dict(self._info, exit_code=int(code))
        self._stopping = False
        self._provisional_session_id = False
        self._quota_timer.stop()
        self._quota_turn_timer.stop()
        if self.process is not None:
            self.process.deleteLater()
        self.process = None
        self.notify(ENDED_TEXT)
        self.state_changed.emit()
        self.session_ended.emit(info)
        pending, self._pending_restart = self._pending_restart, None
        if pending is not None:
            self.start(**pending)


class UsageBar(QWidget):
    """How full the conversation is: a thin bar with the percentage (empty until reported).
    Click to inspect the heaviest context items and set them aside."""

    clicked = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.percent: float | None = None
        self.tokens: int | None = None
        self.window: int | None = None
        self.ledger: dict[str, Any] | None = None
        self.setFixedHeight(16)
        self.setMinimumWidth(64)
        self.setCursor(Qt.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        self.set_usage(None)

    def mousePressEvent(self, event: Any) -> None:  # noqa: N802
        if event.button() == Qt.LeftButton:
            self.clicked.emit()
            event.accept()
            return
        super().mousePressEvent(event)

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(96, 16)

    def set_usage(self, percent: float | None, tokens: int | None = None, window: int | None = None,
                  ledger: dict[str, Any] | None = None) -> None:
        self.percent = None if percent is None else max(0.0, min(100.0, float(percent)))
        self.tokens, self.window = tokens, window
        self.ledger = ledger if percent is not None else None
        if self.percent is None:
            self.setToolTip("How full the conversation is. Shown once the session reports it.")
        else:
            detail = ""
            if tokens is not None and window:
                detail = f"\n{kilo(tokens)} of {kilo(window)} tokens"
            hint = ""
            if self.percent >= 80:
                hint = "\nNearly full: the agent will soon compact the conversation."
            elif self.percent >= 50:
                hint = "\nPast half full: consider a fresh session."
            self.setToolTip(f"{self.percent:.0f}% of the conversation's context window used{detail}"
                            f"{ledger_text(ledger)}{hint}")
        self.update()

    def segments(self) -> list[tuple[float, QColor]]:
        """(share of the bar's fill, colour) per part of the context, from the ledger."""
        breakdown = (self.ledger or {}).get("breakdown") or {}
        total = sum(max(0, int(breakdown.get(key) or 0)) for key, _colour in SEGMENTS)
        if not total:
            return []
        return [(int(breakdown.get(key) or 0) / total, QColor(colour)) for key, colour in SEGMENTS
                if int(breakdown.get(key) or 0) > 0]

    def text(self) -> str:
        return "—" if self.percent is None else f"{self.percent:.0f}%"

    def color(self) -> QColor:
        if self.percent is None or self.percent < 50:
            return QColor("#4cc9a6")
        return QColor("#e5c07b") if self.percent < 80 else QColor("#e06c75")

    def paintEvent(self, _event: Any) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        rect = QRectF(self.rect()).adjusted(0.5, 2.5, -0.5, -2.5)
        radius = rect.height() / 2  # a pill
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor("#262a33"))
        painter.drawRoundedRect(rect, radius, radius)
        if self.percent:
            fill = QRectF(rect)
            fill.setWidth(max(rect.height(), rect.width() * self.percent / 100.0))
            parts = self.segments()
            if parts:
                painter.save()
                clip = QPainterPath()
                clip.addRoundedRect(fill, radius, radius)
                painter.setClipPath(clip)
                x = fill.left()
                for share, colour in parts:
                    width = fill.width() * share
                    painter.setBrush(colour)
                    painter.drawRect(QRectF(x, fill.top(), width + 0.5, fill.height()))
                    x += width
                painter.restore()
                if self.percent >= 50:  # how urgent: a thin line under the bar
                    painter.setBrush(self.color())
                    painter.drawRect(QRectF(rect.left(), rect.bottom() - 1.5, fill.width(), 1.5))
            else:
                painter.setBrush(self.color())
                painter.drawRoundedRect(fill, radius, radius)
        painter.setPen(QColor("#d5d8df"))
        font = painter.font()
        font.setPixelSize(10)
        painter.setFont(font)
        painter.drawText(self.rect(), Qt.AlignCenter, self.text())
        painter.end()


def kilo(tokens: int) -> str:
    """``12_345`` -> "12 k", ``800`` -> "0.8 k"."""
    return f"{tokens / 1000:.1f} k" if tokens < 10_000 else f"{tokens / 1000:.0f} k"


def ledger_text(ledger: dict[str, Any] | None) -> str:
    """The tooltip's lines about what fills the window (from the transcript), or ""."""
    if not ledger:
        return ""
    breakdown = ledger.get("breakdown") or {}
    labels = ledger.get("labels") or {}
    lines = ["", "What fills it (from the transcript; ~ = estimated split):"]
    for key, _colour in SEGMENTS:
        value = int(breakdown.get(key) or 0)
        if value > 0:
            lines.append(f"  {labels.get(key, key)}: ~{kilo(value)}")
    if int(ledger.get("aside") or 0) > 0:
        lines.append(f"Set aside: ~{kilo(int(ledger['aside']))} still in the conversation (a Rebuild frees it)")
    if int(ledger.get("compactions") or 0):
        lines.append(f"Compacted {ledger['compactions']}× so far")
    return "\n".join(lines)


def cache_state(usage: dict[str, Any] | None, now: float | None = None) -> tuple[str, str, bool] | None:
    """(label, tooltip, cold) for the prompt-cache indicator, or None before the first reply."""
    cache = ((usage or {}).get("ledger") or {}).get("cache")
    if not cache:
        return None
    now = time.time() if now is None else now
    expires = cache.get("expires")
    cold = bool(expires) and now >= float(expires)
    label = "cache cold" if cold else f"cache {cache.get('hit', 0.0) * 100:.0f}%"
    ttl = int(cache.get("ttl") or 300)
    lines = [f"Prompt cache, latest reply: {cache.get('hit', 0.0) * 100:.1f}% read from the cache",
             f"  read ~{kilo(int(cache.get('read') or 0))} · written ~{kilo(int(cache.get('written') or 0))}"
             f" · not cached ~{kilo(int(cache.get('uncached') or 0))}",
             f"Cache lifetime: {'1 hour' if ttl >= 3600 else f'{ttl // 60} minutes'} after each request"]
    if expires:
        left = float(expires) - now
        if cold:
            prompt = int(cache.get("read") or 0) + int(cache.get("written") or 0) + int(cache.get("uncached") or 0)
            lines.append(f"Cold (about {int(-left // 60)} min ago): your next message writes ~{kilo(prompt)} to the "
                         "cache again. A Rebuild now costs about the same and starts much smaller.")
        else:
            lines.append(f"Warm for about {max(1, int(left // 60))} more min if nothing is sent (an estimate)")
    totals = cache.get("totals") or {}
    if totals:
        lines.append(f"This conversation: read ~{kilo(int(totals.get('read') or 0))}, written "
                     f"~{kilo(int(totals.get('written') or 0))}, not cached ~{kilo(int(totals.get('uncached') or 0))}")
    return label, "\n".join(lines), cold


def rebuild_estimate(usage: dict[str, Any] | None) -> str:
    """What a Rebuild would save, for its tooltip, or ""."""
    ledger = (usage or {}).get("ledger") or {}
    total, fresh = int(ledger.get("total") or 0), int(ledger.get("fresh") or 0)
    if not total or not fresh or total <= fresh:
        return ""
    text = (f"\n\nNow ~{kilo(total)} in the window; a new session starts at about ~{kilo(fresh)} "
            f"(plus the recap and your \"You added\" summaries), freeing ~{kilo(total - fresh)}.")
    state = cache_state(usage)
    if state is not None and state[2]:
        text += "\nThe prompt cache has gone cold, so carrying on costs about as much as a fresh start."
    return text


def counts_text(counts: dict[str, int] | None) -> str:
    if not counts:
        return ""
    parts = [f"{counts.get('added', 0)} added", f"{counts.get('read', 0)} read", f"{counts.get('aside', 0)} aside"]
    if int(counts.get("decision", 0)) > 0:
        n = int(counts["decision"])
        parts.append(f"{n} decision{'s' if n != 1 else ''}")
    if int(counts.get("idea", 0)) > 0:
        n = int(counts["idea"])
        parts.append(f"{n} idea{'s' if n != 1 else ''}")
    return " · ".join(parts)


def short_tokens(tokens: int) -> str:
    """``12_345`` -> "12 k", ``800`` -> "0.8 k", ``1_850_000`` -> "1.9 M"."""
    if tokens >= 1_000_000:
        return f"{tokens / 1_000_000:.1f} M"
    return kilo(tokens)


def session_usage_text(usage: dict[str, Any] | None) -> str:
    """Cumulative session token usage readout (e.g. ``Usage: 716 k in · 107 k out``)."""
    if not usage:
        return ""
    ledger = usage.get("ledger") if isinstance(usage.get("ledger"), dict) else {}
    cache_totals = ((ledger.get("cache") or {}).get("totals") or {}) if ledger else {}
    uncached = int(cache_totals.get("uncached") or 0) + int(cache_totals.get("written") or 0)
    out = int(ledger.get("output_tokens") or usage.get("output_tokens") or 0)
    parts: list[str] = []
    if uncached:
        parts.append(f"{short_tokens(uncached)} in")
    if out:
        parts.append(f"{short_tokens(out)} out")
    if not parts:
        return ""
    return "Usage: " + " · ".join(parts)


def quota_display(quota: dict[str, Any] | None, model: str = "") -> tuple[str, str, int] | None:
    """(label, tooltip, level) for account quota usage, or None when unavailable.
    ``level``: 0 (>30% remaining), 1 (15-30% amber), 2 (<15% red)."""
    groups = (quota or {}).get("groups")
    if not isinstance(groups, list) or not groups:
        return None
    low_model = str(model or "").lower()
    active = None
    if low_model:
        for grp in groups:
            name = str(grp.get("name") or "").lower()
            if ("gemini" in low_model and "gemini" in name) or (
                any(k in low_model for k in ("claude", "gpt", "codex")) and ("claude" in name or "gpt" in name)
            ):
                active = grp
                break
    if active is None:
        active = groups[0]
    buckets = [b for b in (active.get("buckets") or ()) if not b.get("disabled")]
    parts: list[str] = []
    lowest = 1.0
    for b in buckets:
        rem = float(b.get("remaining", 1.0))
        lowest = min(lowest, rem)
        win = str(b.get("window") or b.get("name") or "")
        tag = "5h" if win == "5h" else "Wk" if win == "weekly" else win
        parts.append(f"{tag}: {round(rem * 100)}%")
    label = "Quota " + " · ".join(parts) if parts else ""
    if not label:
        return None
    level = 2 if lowest < 0.15 else 1 if lowest < 0.30 else 0
    lines = ["Account quota usage (click to refresh):"]
    for grp in groups:
        grp_buckets = [b for b in (grp.get("buckets") or ()) if not b.get("disabled")]
        if not grp_buckets:
            continue
        lines.append(f"\n{grp.get('name', 'Quota')}:")
        for b in grp_buckets:
            pct = round(float(b.get("remaining", 0.0)) * 100)
            desc = str(b.get("description") or "").strip()
            name = str(b.get("name") or b.get("window") or "Limit")
            line = f"  {name}: {pct}%"
            if desc:
                line += f" — {desc}"
            lines.append(line)
    return label, "\n".join(lines), level


def session_usage_tooltip(usage: dict[str, Any] | None) -> str:
    """Cumulative session usage breakdown across all turns in this conversation."""
    if not usage:
        return ""
    ledger = usage.get("ledger") if isinstance(usage.get("ledger"), dict) else {}
    cache_totals = ((ledger.get("cache") or {}).get("totals") or {}) if ledger else {}
    uncached = int(cache_totals.get("uncached") or 0)
    written = int(cache_totals.get("written") or 0)
    cached = int(cache_totals.get("read") or 0)
    out = int(ledger.get("output_tokens") or usage.get("output_tokens") or 0)
    turns = int(ledger.get("turns") or 0)
    lines = ["Cumulative usage for this session:"]
    if uncached or written:
        lines.append(f"  Input (uncached): {short_tokens(uncached + written)}")
    if cached:
        lines.append(f"  Input (cached): {short_tokens(cached)}")
    if out:
        lines.append(f"  Output: {short_tokens(out)}")
    if turns:
        lines.append(f"  Model replies: {turns}")
    if usage.get("cost_usd") is not None:
        lines.append(f"  Estimated cost: ${float(usage['cost_usd']):.4f}")
    return "\n".join(lines)


def usage_detail_text(usage: dict[str, Any] | None) -> str:
    """Compact context-window & usage readout beside the bar (e.g. ``84 k / 200 k · $0.14``)."""
    if not usage:
        return "— / —"
    tokens = usage.get("tokens")
    window = usage.get("window")
    parts: list[str] = []
    if tokens is not None and window:
        parts.append(f"{kilo(int(tokens))} / {kilo(int(window))}")
    elif tokens is not None:
        parts.append(f"{kilo(int(tokens))} used")
    elif window:
        parts.append(f"— / {kilo(int(window))}")
    if usage.get("cost_usd") is not None:
        cost = float(usage["cost_usd"])
        parts.append(f"${cost:.2f}" if cost >= 0.01 else f"${cost:.4f}")
    return " · ".join(parts) if parts else "—"


def usage_detail_tooltip(usage: dict[str, Any] | None) -> str:
    """Detailed tooltip for the context window and session usage readout."""
    if not usage:
        return "Context window usage and session cost. Shown once the agent reports it."
    lines: list[str] = []
    if usage.get("model"):
        lines.append(f"Model: {usage['model']}")
    tokens, window = usage.get("tokens"), usage.get("window")
    percent = usage.get("percent")
    if tokens is not None and window:
        lines.append(f"Context window: {kilo(int(tokens))} of {kilo(int(window))} tokens ({percent:.0f}%)")
    elif percent is not None:
        lines.append(f"Context window: {percent:.0f}% used")
    if usage.get("output_tokens") is not None:
        lines.append(f"Output tokens: {kilo(int(usage['output_tokens']))}")
    if usage.get("cost_usd") is not None:
        lines.append(f"Session cost: ${float(usage['cost_usd']):.4f}")
    extra = ledger_text(usage.get("ledger"))
    if extra:
        lines.append(extra.lstrip("\n"))
    return "\n".join(lines)


def scrolling_env(backend_id: str, env: Mapping[str, str] | None = None,
                  windows_build: int | None = None) -> dict[str, str]:
    """What makes the mouse wheel scroll the conversation. Claude Code's full-screen mode scrolls by
    itself when the terminal sends it the wheel, but Windows 10's console host passes no mouse input
    on. There it is asked for its classic mode, whose output the terminal keeps and scrolls. The
    user's own setting of the variable is left alone."""
    if windows_build is None:
        windows_build = sys.getwindowsversion().build if sys.platform == "win32" else 0
    if backend_id != "claude" or not 0 < windows_build < WINDOWS_11_BUILD:
        return {}
    return {} if CLASSIC_SCREEN_ENV in (os.environ if env is None else env) else {CLASSIC_SCREEN_ENV: "1"}


_DEFAULT_NAME_RE = re.compile(r"(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}|^Session\s+\d{1,2}\s+[A-Z][a-z]{2})")


def _is_default_session_name(name: str) -> bool:
    text = str(name or "").strip()
    return not text or bool(_DEFAULT_NAME_RE.search(text))


class PillButton(QToolButton):
    """A pill with an icon and a label. In a narrow panel its :class:`ButtonRow` shows the icons
    alone (the tooltip still names each), so the pills never make the panel wider."""

    TEXT_GAP = 4  # between the icon and the label, as the style draws them

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._labelled: dict[str, int] = {}  # text -> width measured with the label showing
        self.keep_label = False  # the last to lose its label in a narrow panel

    def compact(self) -> bool:
        return self.toolButtonStyle() == Qt.ToolButtonIconOnly

    def sizeHint(self) -> QSize:  # noqa: N802
        hint = super().sizeHint()
        if not self.compact():
            self._labelled[self.text()] = hint.width()
        return hint

    def widths(self) -> tuple[int, int]:
        """(with the label, icon alone): exact once measured, estimated before."""
        now = super().sizeHint().width()
        label = self.fontMetrics().horizontalAdvance(self.text()) + self.TEXT_GAP if self.text() else 0
        if self.compact():
            return self._labelled.get(self.text(), now + label), now
        self._labelled[self.text()] = now
        return now, (now - label if not self.icon().isNull() else now)


class ButtonRow(QWidget):
    """A row of buttons that turns its :class:`PillButton` s into icon-only pills, all together,
    when the labels don't all fit. One with ``keep_label`` on keeps its label while that alone fits."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.row = QHBoxLayout(self)
        self.row.setContentsMargins(0, 0, 0, 0)
        self.row.setSpacing(5)

    def _needed(self) -> tuple[int, int, int]:
        """(width with every label, width with icons alone, height)."""
        full = compact = height = 0
        shown = 0
        for i in range(self.row.count()):
            widget = self.row.itemAt(i).widget()
            if widget is None or widget.isHidden():
                continue
            shown += 1
            height = max(height, widget.sizeHint().height())
            if isinstance(widget, PillButton):
                labelled, alone = widget.widths()
                full, compact = full + labelled, compact + alone
            else:
                hint = widget.sizeHint().width()
                full, compact = full + hint, compact + hint
        gaps = self.row.spacing() * max(0, shown - 1)
        return full + gaps, compact + gaps, height

    def sizeHint(self) -> QSize:  # noqa: N802
        full, _compact, height = self._needed()
        return QSize(full, height)

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        _full, compact, height = self._needed()
        return QSize(compact, height)

    def resizeEvent(self, event: Any) -> None:  # noqa: N802
        super().resizeEvent(event)
        self.fit(event.size().width())

    def fit(self, width: int | None = None) -> None:
        full, compact, _height = self._needed()
        room = self.width() if width is None else width
        pills = [w for w in (self.row.itemAt(i).widget() for i in range(self.row.count()))
                 if isinstance(w, PillButton) and not w.icon().isNull()]
        for pill in pills:
            if pill.keep_label and not pill.isHidden():
                labelled, alone = pill.widths()
                compact += labelled - alone
        for pill in pills:
            style = Qt.ToolButtonTextBesideIcon if room >= full or (pill.keep_label and room >= compact) else \
                Qt.ToolButtonIconOnly
            if pill.toolButtonStyle() != style:
                pill.setToolButtonStyle(style)


def _button(text: str, tip: str, parent: QWidget, icon_name: str = "") -> QToolButton:
    button = PillButton(parent)
    button.setText(text)
    button.setToolTip(tip)
    button.setFocusPolicy(Qt.NoFocus)
    if icon_name:
        button.setIcon(icon(icon_name, "#8a93a3"))
        button.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
    return button


def supported_file_extensions(ui: Any) -> list[str]:
    """Lowercase file extensions pixelRef can import into the current session."""
    exts: set[str] = set()
    try:
        importers = ui.contributions("file.importers")
    except Exception:  # noqa: BLE001
        return []
    for importer in importers:
        try:
            exts.update(normalize_extensions(importer.extensions()))
        except Exception:  # noqa: BLE001
            log.debug("reading file.importers extensions failed", exc_info=True)
    return sorted(exts)


class AgentPanel(QWidget):
    """The docked panel: the context strip above the terminal."""

    def __init__(self, controller: AgentPanelController, parent: QWidget | None = None,
                 make_view: Callable[..., QWidget] | None = None,
                 passthrough: Callable[[Any], bool] | None = None, flow: SessionFlow | None = None,
                 show_history: Callable[[], Any] | None = None,
                 ask_custom_command: Callable[[str], str | None] | None = None,
                 open_file: Callable[[str], Any] | None = None,
                 file_extensions: Iterable[str] | None = None,
                 board_actions: dict[str, Callable[..., Any]] | None = None) -> None:
        super().__init__(parent)
        self.controller = controller
        self.show_history = show_history
        self._board_actions = dict(board_actions or {})
        self._ask_custom_command = ask_custom_command
        self.flow = flow if flow is not None else SessionFlow(controller, parent=self)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(6)
        self.setStyleSheet(PANEL_STYLE)

        strip = QWidget(self)
        strip.setObjectName("agentContextStrip")
        strip.setAttribute(Qt.WA_StyledBackground, True)  # a plain QWidget paints its card only with this
        rows = QVBoxLayout(strip)
        rows.setContentsMargins(10, 8, 10, 8)
        rows.setSpacing(6)
        top = QHBoxLayout()
        top.setSpacing(6)
        self.mascot = MascotAvatar(28, strip)  # the assistant: the brown poodle from the logo
        self.mascot.setObjectName("agentMascot")
        self.agent_button = _button("", "", strip, "console")
        self.agent_button.setObjectName("agentBackendButton")
        self.agent_button.setPopupMode(QToolButton.InstantPopup)
        self.agent_menu = QMenu(self.agent_button)
        self.agent_menu.aboutToShow.connect(self._populate_agent_menu)
        self.agent_button.setMenu(self.agent_menu)
        self.folder_button = _button("", "", strip, "folder")
        self.folder_button.clicked.connect(self.change_folder)
        self.session_label = QLabel(strip)
        self.session_label.setObjectName("agentSessionName")
        self.session_label.setStyleSheet("color: #8a8f99;")
        self.session_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.storage_button = QToolButton(strip)
        self.storage_button.setObjectName("agentBoardStorage")
        self.storage_button.setAutoRaise(True)
        self.storage_button.setFocusPolicy(Qt.NoFocus)
        self.storage_button.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.storage_button.clicked.connect(self.promote_board)
        self.storage_button.hide()
        self.usage_bar = UsageBar(strip)
        self.usage_bar.setMinimumWidth(110)
        self.usage_bar.clicked.connect(self.open_context_menu)
        self.window_label = QLabel("Context", strip)
        self.window_label.setObjectName("agentContextTitle")
        self.window_label.setStyleSheet("color: #8a8f99;")
        self.usage_label = QLabel("— / —", strip)
        self.usage_label.setObjectName("agentUsageDetail")
        self.usage_label.setStyleSheet("color: #c7cbd4;")
        self.session_usage_label = QLabel(strip)
        self.session_usage_label.setObjectName("agentSessionUsage")
        self.session_usage_label.setStyleSheet("color: #8a8f99;")
        self.session_usage_label.hide()
        self.feedback_button = QToolButton(strip)
        self.feedback_button.setObjectName("agentFeedbackCount")
        self.feedback_button.setAutoRaise(True)
        self.feedback_button.setFocusPolicy(Qt.NoFocus)
        self.feedback_button.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.feedback_button.setStyleSheet("QToolButton { color: #e5c07b; padding: 0 4px; }")
        self.feedback_button.setToolTip("Pending anchored feedback notes queued for your next message (click to frame)")
        self.feedback_button.clicked.connect(self.focus_pending_feedback)
        self.feedback_button.hide()
        self.quota_button = QToolButton(strip)
        self.quota_button.setObjectName("agentQuota")
        self.quota_button.setAutoRaise(True)
        self.quota_button.setFocusPolicy(Qt.NoFocus)
        self.quota_button.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.quota_button.clicked.connect(self.controller.refresh_quota)
        self.quota_button.hide()
        self.counts_label = QLabel(strip)
        self.counts_label.setObjectName("agentContextCounts")
        self.counts_label.setStyleSheet("color: #8a8f99;")
        self.counts_label.setToolTip("The conversation's context on the board: items you added, files and pages "
                                     "the agent read, items set aside, decisions, and parked ideas")
        top.addWidget(self.mascot)
        top.addWidget(self.agent_button)
        top.addWidget(self.folder_button)
        top.addWidget(self.session_label, 1)
        top.addWidget(self.storage_button)
        self.cache_label = QLabel(strip)
        self.cache_label.setObjectName("agentCache")
        self.cache_label.hide()
        context_row = QHBoxLayout()
        context_row.setSpacing(6)
        context_row.addWidget(self.window_label)
        context_row.addWidget(self.usage_bar)
        context_row.addWidget(self.usage_label)
        context_row.addWidget(self.cache_label)
        context_row.addStretch(1)
        context_row.addWidget(self.counts_label)
        self._usage_strip = QWidget(strip)
        usage_row = QHBoxLayout(self._usage_strip)
        usage_row.setContentsMargins(0, 0, 0, 0)
        usage_row.setSpacing(8)
        usage_row.addWidget(self.session_usage_label)
        usage_row.addWidget(self.feedback_button)
        usage_row.addStretch(1)
        usage_row.addWidget(self.quota_button)
        self._usage_strip.hide()
        self._cache_timer = QTimer(self)
        self._cache_timer.setInterval(CACHE_TICK_MS)
        self._cache_timer.timeout.connect(lambda: self._show_cache(self.controller.usage))
        self.button_row = ButtonRow(strip)  # icons alone when the labels don't fit
        buttons = self.button_row.row
        self.start_button = _button("Start", "", strip, "play")
        self.start_button.setObjectName("agentStartButton")
        self.start_button.setProperty("running", False)
        self.start_button.clicked.connect(self.start_or_stop)
        self.new_button = _button("New session", "End this session and start a fresh one: your \"You added\" "
                                  "items come along, set-aside and read items don't", strip, "plus")
        self.new_button.clicked.connect(self.new_session)
        self.rebuild_button = _button("Rebuild", REBUILD_TIPS[0], strip, "refresh")
        self.rebuild_button.clicked.connect(self.rebuild)
        self.rebuild_button.setProperty("usageLevel", 0)
        self.history_button = _button("Sessions", "Earlier sessions in this project folder: read them back and "
                                      "resume one", strip, "history")
        self.history_button.clicked.connect(self.open_history)
        self.history_button.setVisible(show_history is not None)
        self.follow_button = _button("Follow", "Automatically pan to items the agent adds to the board", strip,
                                     "eye")
        self.follow_button.setObjectName("agentFollowButton")
        self.follow_button.setCheckable(True)
        self.follow_button.setChecked(controller.follow_agent)
        self.follow_button.toggled.connect(controller.set_follow_agent)
        self.board_button = _button("Agent board", "", strip, "note")
        self.board_button.setObjectName("agentBoardButton")
        self.board_button.keep_label = True  # it says which board you are on
        self.board_button.clicked.connect(self.toggle_board)
        self.board_button.setVisible(callable(self._board_actions.get("toggle_board")))
        self.show_board_state(False, False)
        self.clear_button = _button("", "Clear the message you are typing or pasted, without sending it "
                                    f"({CLEAR_KEY}).\nIn Claude Code, Ctrl+Y right after a paste is cleared "
                                    "brings it back.", strip, "eraser")
        self.clear_button.setAccessibleName("Clear message")
        self.clear_button.clicked.connect(self.clear_message)
        self.stale_label = QLabel(strip)
        self.stale_label.setObjectName("agentStaleCount")
        self.stale_label.setStyleSheet("color: #8a8f99;")
        self.stale_label.setToolTip("Context items the agent hasn't used for a while (dimmed on the board)")
        self.stale_button = _button("Set aside stale", "Set aside every context item the agent hasn't used for a "
                                    "while (one undo step)", strip)
        self.stale_button.clicked.connect(self.aside_stale)
        buttons.addWidget(self.start_button)
        buttons.addWidget(self.new_button)
        buttons.addWidget(self.rebuild_button)
        buttons.addWidget(self.history_button)
        buttons.addWidget(self.board_button)
        buttons.addWidget(self.follow_button)
        buttons.addWidget(self.clear_button)
        buttons.addStretch(1)
        buttons.addWidget(self.stale_label)
        buttons.addWidget(self.stale_button)
        self.notice_label = QLabel(strip)
        self.notice_label.setObjectName("agentNotice")
        self.notice_label.setWordWrap(True)
        self.notice_label.setStyleSheet("color: #e5c07b;")
        self.notice_label.hide()
        self._notice_timer = QTimer(self)
        self._notice_timer.setSingleShot(True)
        self._notice_timer.timeout.connect(self.notice_label.hide)
        rows.addLayout(top)
        rows.addLayout(context_row)
        rows.addWidget(self._usage_strip)
        rows.addWidget(self.button_row)
        rows.addWidget(self.notice_label)
        layout.addWidget(strip)

        if controller.available:
            self.terminal: TerminalWidget | None = TerminalWidget(
                self, make_view=make_view, passthrough=passthrough, open_file=open_file)
            if file_extensions is not None:
                self.terminal.set_file_extensions(file_extensions)
            self.terminal.input.connect(controller.write)
            self.terminal.resized.connect(controller.resize)
            self.terminal.feed(controller.history())
            controller.output.connect(self.terminal.feed)
            frame = QFrame(self)  # rounded corners: the frame's padding matches the terminal's background
            frame.setObjectName("agentTerminalFrame")
            framed = QVBoxLayout(frame)
            framed.setContentsMargins(6, 6, 4, 6)
            framed.addWidget(self.terminal)
            layout.addWidget(frame, 1)
            # Before the first session the empty terminal says hello instead (laid over it, so the
            # terminal keeps its size for the program that will start in it).
            self.welcome: WelcomeCard | None = WelcomeCard(self.start_or_stop, frame)
            self._terminal_frame = frame
            frame.installEventFilter(self)
            self._has_output = bool(controller.history())
            controller.output.connect(self._on_agent_output)
            self.message: QLabel | None = None
        else:
            self.terminal = None
            self.welcome = None
            self.message = QLabel(NOT_AVAILABLE, self)
            self.message.setWordWrap(True)
            self.message.setAlignment(Qt.AlignCenter)
            self.message.setStyleSheet("color: #8a8f99; padding: 18px;")
            layout.addWidget(self.message, 1)

        controller.state_changed.connect(self.refresh)
        controller.usage_changed.connect(self._show_usage)
        controller.quota_changed.connect(self._show_quota)
        controller.counts_changed.connect(self._show_counts)
        controller.storage_changed.connect(self._show_storage)
        controller.follow_changed.connect(self._show_follow)
        self.flow.changed.connect(self.refresh)
        self.flow.notice.connect(self.show_notice)
        self._show_usage(controller.usage)
        self._show_quota(controller.quota)
        self._show_counts(controller.counts)
        self._show_storage(controller.storage)
        self._show_follow(controller.follow_agent)
        self.refresh()

    def disconnect_controller(self) -> None:
        """The panel is going away: stop showing the controller's output."""
        controller = self.controller
        for signal, slot in ((controller.state_changed, self.refresh), (controller.usage_changed, self._show_usage),
                             (controller.quota_changed, self._show_quota),
                             (controller.counts_changed, self._show_counts),
                             (controller.storage_changed, self._show_storage),
                             (controller.follow_changed, self._show_follow),
                             (self.flow.changed, self.refresh), (self.flow.notice, self.show_notice)):
            try:
                signal.disconnect(slot)
            except (RuntimeError, TypeError):
                pass
        if self.terminal is not None:
            try:
                controller.output.disconnect(self.terminal.feed)
            except (RuntimeError, TypeError):
                pass

    def _populate_agent_menu(self) -> None:
        self.agent_menu.clear()
        current_id = self.controller.backend_id
        for backend in list_backends():
            label = backend.name
            if backend.is_custom:
                cmd = self.controller.custom_command
                label = f"Custom ({cmd})" if cmd else "Custom command…"
            elif backend.executable and self.controller.which(backend.executable) is None:
                label = f"{backend.name} (not on PATH)"
            action = self.agent_menu.addAction(label)
            action.setCheckable(True)
            action.setChecked(backend.id == current_id)
            action.triggered.connect(lambda _checked=False, bid=backend.id: self.choose_agent(bid))

    def choose_agent(self, backend_id: str) -> None:
        backend = get_backend(backend_id)
        if backend.is_custom:
            current = self.controller.custom_command
            if self._ask_custom_command is not None:
                entered = self._ask_custom_command(current)
            else:
                text, ok = QInputDialog.getText(
                    self,
                    "Custom agent command",
                    "Terminal command to run in the project folder\n"
                    "(optional placeholders: {project_dir}, {session_id}, {socket}):",
                    text=current,
                )
                entered = text if ok else None
            if entered is None:
                return
            self.controller.set_custom_command(entered)
        self.controller.set_backend(backend.id)

    def refresh(self) -> None:
        controller = self.controller
        running = controller.running
        active_backend = get_backend(controller.session_backend) if running and controller.session_backend else controller.backend
        self.agent_button.setText(active_backend.name)
        agent_tip = f"Agent: {active_backend.name}\nClick to choose another terminal agent"
        if running and controller.backend_id != active_backend.id:
            agent_tip += f"\n(next session: {controller.backend.name})"
        if active_backend.is_custom and controller.custom_command:
            agent_tip += f"\nCommand: {controller.custom_command}"
        self.agent_button.setToolTip(agent_tip)
        folder = controller.session_project if running else controller.project_dir
        name = Path(folder).name if folder else "Choose folder…"
        self.folder_button.setText(name)
        tip = f"Project folder: {folder}\nClick to choose another" if folder else "Choose the project folder"
        if running and controller.project_dir and controller.project_dir != controller.session_project:
            tip += f"\n(next session: {controller.project_dir})"
        self.folder_button.setToolTip(tip)
        if running:
            self.session_label.setText(controller.session_name or "")
            self.session_label.setToolTip(f"Session {controller.session_id}")
        else:
            self.session_label.setText("no session")
            self.session_label.setToolTip("")
        self.mascot.set_running(running)
        self._sync_welcome()
        self.start_button.setText("Stop" if running else "Start")
        if self.start_button.property("running") != running:
            self.start_button.setProperty("running", running)
            self.start_button.style().unpolish(self.start_button)  # the [running=…] rule: re-read
            self.start_button.style().polish(self.start_button)
        self.start_button.setIcon(icon("stop" if running else "play", "#ffd9dc" if running else "#eafff7"))
        self.start_button.setEnabled(controller.available and not controller.stopping)
        rebuilding = self.flow.rebuilding is not None
        stop_hint = "End the session (types /exit)" if active_backend.exit_text else "End the session"
        self.start_button.setToolTip(("End the session and cancel the rebuild" if rebuilding else stop_hint)
                                     if running else f"Start {controller.backend.name} in the project folder")
        idle = controller.available and not controller.stopping and not rebuilding
        self.new_button.setEnabled(idle)
        self.clear_button.setEnabled(running and not controller.stopping)
        self.rebuild_button.setEnabled(idle)
        self.rebuild_button.setText("Rebuilding…" if rebuilding else "Rebuild")
        self.button_row.updateGeometry()  # labels changed: do they all still fit?
        self.button_row.fit()

    # ---- The assistant -----------------------------------------------------------------------

    def _on_agent_output(self, _data: Any = None) -> None:
        self.mascot.poke()
        if not self._has_output:
            self._has_output = True
            self._sync_welcome()

    def _sync_welcome(self) -> None:
        """The hello shows only while nothing has run in this terminal yet."""
        if getattr(self, "welcome", None) is None:
            return
        show = not self.controller.running and not self._has_output
        self.welcome.start_button.setEnabled(self.start_button.isEnabled())
        if show:
            self.welcome.setGeometry(self._terminal_frame.rect().adjusted(1, 1, -1, -1))
            self.welcome.raise_()
        self.welcome.setVisible(show)

    def eventFilter(self, watched: Any, event: Any) -> bool:  # noqa: N802
        if watched is getattr(self, "_terminal_frame", None) and event.type() == QEvent.Resize \
                and self.welcome is not None:
            self.welcome.setGeometry(self._terminal_frame.rect().adjusted(1, 1, -1, -1))
        return super().eventFilter(watched, event)

    def _show_usage(self, usage: Any) -> None:
        if usage:
            self.usage_bar.set_usage(usage.get("percent"), usage.get("tokens"), usage.get("window"),
                                     usage.get("ledger"))
        else:
            self.usage_bar.set_usage(None)
        self.usage_label.setText(usage_detail_text(usage))
        self.usage_label.setToolTip(usage_detail_tooltip(usage))
        su_text = session_usage_text(usage)
        self.session_usage_label.setText(su_text)
        self.session_usage_label.setToolTip(session_usage_tooltip(usage))
        self.session_usage_label.setVisible(bool(su_text))
        level = usage_level(usage.get("percent") if usage else None)
        self.usage_label.setStyleSheet(
            "color: #e06c75;" if level == 2 else "color: #e5c07b;" if level == 1 else "color: #c7cbd4;")
        self.rebuild_button.setProperty("usageLevel", level)
        self.rebuild_button.setStyleSheet(REBUILD_STYLES[level])
        self.rebuild_button.setToolTip(REBUILD_TIPS[level] + rebuild_estimate(usage))
        self._show_cache(usage)
        self._show_quota(self.controller.quota)

    def _sync_usage_strip(self) -> None:
        self._usage_strip.setVisible(
            bool(self.session_usage_label.text() or self.feedback_button.text() or self.quota_button.text()))

    def _show_quota(self, quota: Any) -> None:
        model = str((self.controller.usage or {}).get("model") or "")
        info = quota_display(quota, model=model)
        if info is None:
            self.quota_button.setText("")
            self.quota_button.hide()
            self._sync_usage_strip()
            return
        label, tip, level = info
        color = "#e06c75" if level == 2 else "#e5c07b" if level == 1 else "#8a8f99"
        self.quota_button.setText(label)
        self.quota_button.setToolTip(tip)
        self.quota_button.setStyleSheet(f"QToolButton {{ color: {color}; padding: 0 4px; }}")
        self.quota_button.show()
        self._sync_usage_strip()

    def _show_cache(self, usage: Any) -> None:
        """The prompt cache: how much of the latest reply came from it, and whether it went cold."""
        state = cache_state(usage)
        if state is None:
            self.cache_label.hide()
            self._cache_timer.stop()
            return
        label, tip, cold = state
        self.cache_label.setText(label)
        self.cache_label.setToolTip(tip)
        self.cache_label.setStyleSheet("color: #e5c07b;" if cold else "color: #8a8f99;")
        self.cache_label.show()
        if not self._cache_timer.isActive():
            self._cache_timer.start()

    def _show_storage(self, storage: Any) -> None:
        if not isinstance(storage, dict) or not storage.get("label"):
            self.storage_button.hide()
            return
        promoted = bool(storage.get("promoted"))
        color = "#4cc9a6" if storage.get("kind") == "project" else "#5a9bf0" if storage.get("kind") == "library" else "#8a8f99"
        bg = "rgba(76, 201, 166, 28)" if storage.get("kind") == "project" else (
            "rgba(90, 155, 240, 28)" if storage.get("kind") == "library" else "rgba(255, 255, 255, 14)")
        self.storage_button.setText(str(storage["label"]))
        self.storage_button.setToolTip(str(storage.get("tooltip") or ""))
        self.storage_button.setStyleSheet(
            f"QToolButton {{ color: {color}; background: {bg}; border-radius: 6px; padding: 1px 6px; font-size: 11px; }}"
        )
        self.storage_button.setEnabled(not promoted or callable(self._board_actions.get("save_to_project")))
        self.storage_button.show()

    def promote_board(self) -> bool:
        fn = self._board_actions.get("save_to_project")
        if callable(fn):
            fn()
            return True
        return False

    def toggle_board(self) -> None:
        fn = self._board_actions.get("toggle_board")
        if callable(fn):
            fn()

    def show_board_state(self, on_agent_board: bool, available: bool, back_to: str = "") -> None:
        """The Agent board button: opens the conversation's own board, or goes back to yours."""
        self.board_button.setText("Back to my board" if on_agent_board else "Agent board")
        self.board_button.setToolTip(
            (f"Go back to {back_to or 'your board'}" if on_agent_board else
             "Show the agent's own board for this session: its ideas and plans, and what it read and changed.\n"
             "Your board stays as it is; click again to come back.")
            if on_agent_board or available else "Start a session first: each one has an agent board of its own")
        self.board_button.setEnabled(on_agent_board or available)
        self.button_row.fit()

    def _show_follow(self, enabled: bool) -> None:
        if self.follow_button.isChecked() != bool(enabled):
            self.follow_button.blockSignals(True)
            self.follow_button.setChecked(bool(enabled))
            self.follow_button.blockSignals(False)

    def _show_counts(self, counts: Any) -> None:
        self.counts_label.setText(counts_text(counts))
        self.counts_label.setVisible(bool(counts))
        stale = int((counts or {}).get("stale", 0))
        self.stale_label.setText(f"{stale} stale")
        self.stale_label.setVisible(stale > 0)
        self.stale_button.setVisible(stale > 0)
        feedback = int((counts or {}).get("feedback", 0))
        if feedback > 0:
            self.feedback_button.setText(f"{feedback} feedback")
            self.feedback_button.show()
        else:
            self.feedback_button.setText("")
            self.feedback_button.hide()
        self._sync_usage_strip()

    def build_context_menu(self) -> QMenu:
        """Interactive popover for the Context bar: heaviest active items with Frame / Set aside."""
        menu = QMenu(self)
        usage = self.controller.usage
        header = f"Context: {usage_detail_text(usage)}" if usage else "Context window"
        if usage and usage.get("percent") is not None:
            header += f" ({usage['percent']:.0f}%)"
        title = menu.addAction(header)
        title.setEnabled(False)
        menu.addSeparator()

        get_items = self._board_actions.get("context_items")
        frame_fn = self._board_actions.get("frame_nodes")
        aside_fn = self._board_actions.get("set_aside_nodes")
        clear_ideas_fn = self._board_actions.get("clear_ideas")

        items = list(get_items() or []) if callable(get_items) else []
        active = [it for it in items if it.get("state") in ("added", "read", "changed", "decision")]
        active.sort(key=lambda it: int(it.get("tokens") or 0), reverse=True)
        if active:
            for item in active[:8]:
                name = str(item.get("name") or "")
                toks = int(item.get("tokens") or 0)
                state = str(item.get("state") or "")
                suffix = f" ({short_tokens(toks)})" if toks else ""
                sub = menu.addMenu(f"{name}{suffix}  [{state}]")
                if callable(frame_fn):
                    sub.addAction("Frame on board", lambda _=False, n=name: frame_fn([n]))
                if callable(aside_fn) and state != "aside":
                    sub.addAction("Set aside", lambda _=False, n=name: aside_fn([n]))
        else:
            empty = menu.addAction("No active context items on the board")
            empty.setEnabled(False)

        counts = self.controller.counts or {}
        has_footer = int(counts.get("stale", 0)) > 0 or (int(counts.get("idea", 0)) > 0 and callable(clear_ideas_fn))
        if has_footer:
            menu.addSeparator()
            if int(counts.get("stale", 0)) > 0:
                menu.addAction(f"Set aside {counts['stale']} stale item(s)", self.aside_stale)
            if int(counts.get("idea", 0)) > 0 and callable(clear_ideas_fn):
                menu.addAction(f"Clear {counts['idea']} parked idea(s)", clear_ideas_fn)
        return menu

    def open_context_menu(self) -> None:
        menu = self.build_context_menu()
        pos = self.usage_bar.mapToGlobal(self.usage_bar.rect().bottomLeft())
        menu.exec(pos)

    def focus_pending_feedback(self) -> bool:
        pending_fn = self._board_actions.get("pending_feedback")
        frame_fn = self._board_actions.get("frame_nodes")
        if not (callable(pending_fn) and callable(frame_fn)):
            return False
        names = list(pending_fn() or [])
        return bool(names and frame_fn(names))

    def show_notice(self, text: str) -> None:
        self.notice_label.setText(text)
        self.notice_label.setVisible(bool(text))
        self._notice_timer.start(NOTICE_MS)

    def start_or_stop(self) -> None:
        if self.controller.running:
            self.flow.stop()
            return
        if self.controller.start() and self.terminal is not None:
            self.terminal.focus_terminal()

    def new_session(self) -> None:
        if self.flow.new_session() and self.terminal is not None:
            self.terminal.focus_terminal()

    def rebuild(self) -> None:
        if self.flow.rebuild() and self.terminal is not None:
            self.terminal.focus_terminal()

    def clear_message(self) -> None:
        if self.controller.clear_message():
            self.focus_terminal()

    def aside_stale(self) -> None:
        self.flow.aside_stale()

    def open_history(self) -> None:
        if self.show_history is not None:
            self.show_history()

    def change_folder(self) -> None:
        self.controller.choose_project_dir()

    def focus_terminal(self) -> None:
        if self.terminal is not None:
            self.terminal.focus_terminal()

    def set_file_extensions(self, extensions: Iterable[str] | None) -> None:
        if self.terminal is not None:
            self.terminal.set_file_extensions(extensions)


class CanvasPromptBar(QFrame):
    """Floating bottom-center prompt pill on the canvas viewport: chat straight from the board
    with your current selection attached, without conflicting with canvas right-clicks."""

    def __init__(self, controller: AgentPanelController, parent: QWidget | None = None,
                 selection_count: Callable[[], int] | None = None,
                 return_focus: Callable[[], None] | None = None,
                 board_name: Callable[[], str] | None = None) -> None:
        super().__init__(parent)
        self.controller = controller
        self._selection_count = selection_count or (lambda: 0)
        self._board_name = board_name or (lambda: "")
        self._return_focus = return_focus
        self._dismissed = False
        self.setObjectName("agentCanvasPromptBar")
        self.glass = Sheet(self, over_board=True, radius=10.0)
        self.setStyleSheet(
            "QFrame#agentCanvasPromptBar { background: transparent; border: none; }"  # (glass)
            "QLineEdit#agentCanvasPromptInput {"
            "  background: transparent; border: none; color: #f2f8ff; padding: 4px 2px;"
            "}"
            "QToolButton { background: transparent; color: #c3cfdc; border: none; padding: 2px 6px; border-radius: 5px; }"
            "QToolButton:hover { color: #ffffff; background: rgba(255, 255, 255, 24); }"
        )
        row = QHBoxLayout(self)
        row.setContentsMargins(10, 4, 6, 4)
        row.setSpacing(6)
        self.selection_badge = QLabel(self)
        self.selection_badge.setObjectName("agentCanvasSelectionBadge")
        self.selection_badge.setStyleSheet(
            "background: rgba(90, 155, 240, 42); color: #8ec0ff; border-radius: 6px; padding: 2px 6px; font-size: 11px;"
        )
        self.selection_badge.hide()
        self.input = QLineEdit(self)
        self.input.setObjectName("agentCanvasPromptInput")
        self.input.returnPressed.connect(self.submit)
        self.input.installEventFilter(self)
        self.send_button = QToolButton(self)
        self.send_button.setObjectName("agentCanvasPromptSend")
        self.send_button.setText("↵")
        self.send_button.setToolTip("Send prompt to agent (Enter)")
        self.send_button.setFocusPolicy(Qt.NoFocus)
        self.send_button.clicked.connect(self.submit)
        self.hide_button = QToolButton(self)
        self.hide_button.setObjectName("agentCanvasPromptClose")
        self.hide_button.setText("×")
        self.hide_button.setToolTip(f"Hide prompt bar ({ASK_KEY} to show again)")
        self.hide_button.setFocusPolicy(Qt.NoFocus)
        self.hide_button.clicked.connect(self.dismiss)
        row.addWidget(self.selection_badge)
        row.addWidget(self.input, 1)
        row.addWidget(self.send_button)
        row.addWidget(self.hide_button)
        self.setFixedHeight(38)
        self.hide()

        controller.state_changed.connect(self.refresh)
        self.refresh()

    def eventFilter(self, obj: Any, event: Any) -> bool:  # noqa: N802
        if obj is self.input and event.type() == QEvent.KeyPress and event.key() == Qt.Key_Escape:
            if self.input.text():
                self.input.clear()
            else:
                self.input.clearFocus()
                if self._return_focus is not None:
                    self._return_focus()
            return True
        return super().eventFilter(obj, event)

    def reposition(self) -> None:
        parent = self.parentWidget()
        if parent is None:
            return
        margin = 16
        width = max(240, min(540, parent.width() - margin * 2))
        x = max(margin, (parent.width() - width) // 2)
        y = max(margin, parent.height() - self.height() - 18)
        self.setGeometry(x, y, width, self.height())

    def refresh(self) -> None:
        running = self.controller.running
        if not running:
            self._dismissed = False
            self.hide()
            return
        self.refresh_selection()
        if not self._dismissed:
            self.reposition()
            self.show()
            self.raise_()

    def refresh_selection(self) -> None:
        count = int(self._selection_count() or 0)
        name = self.controller.backend.name
        if count > 0:
            self.selection_badge.setText(f"{count} selected")
            self.selection_badge.show()
            self.input.setPlaceholderText(f"Ask {name} about {count} selected item{'s' if count != 1 else ''}… (Enter)")
        else:
            self.selection_badge.hide()
            board = self._board_name()
            self.input.setPlaceholderText(f"Ask {name} about {board}… ({ASK_KEY})" if board
                                          else f"Ask {name}… ({ASK_KEY})")

    def reveal_and_focus(self) -> bool:
        if not self.controller.running:
            return False
        self._dismissed = False
        self.refresh_selection()
        self.reposition()
        self.show()
        self.raise_()
        self.input.setFocus(Qt.ShortcutFocusReason)
        self.input.selectAll()
        return True

    def dismiss(self) -> None:
        self._dismissed = True
        self.input.clearFocus()
        self.hide()
        if self._return_focus is not None:
            self._return_focus()

    def submit(self) -> bool:
        text = self.input.text().strip()
        if not text:
            return False
        if not self.controller.send_prompt(text):
            return False
        self.input.clear()
        self.input.clearFocus()
        if self._return_focus is not None:
            self._return_focus()
        return True

    def disconnect_controller(self) -> None:
        try:
            self.controller.state_changed.disconnect(self.refresh)
        except (RuntimeError, TypeError):
            pass


class AgentPanelService:
    """What ``ui.service("agent_panel")`` returns: the controller, its session flow (New session,
    Rebuild, Resume) and the panels showing it."""

    def __init__(self, controller: AgentPanelController, flow: SessionFlow | None = None) -> None:
        self.controller = controller
        self.flow = flow if flow is not None else SessionFlow(controller, parent=controller)
        self.panels: list[AgentPanel] = []
        self.history: SessionHistory | None = None

    def panel(self) -> AgentPanel | None:
        visible = [p for p in self.panels if p.isVisible()]
        return (visible or self.panels or [None])[0]

    def __getattr__(self, name: str) -> Any:  # start(), stop(), restart(), set_usage()… of the controller
        return getattr(self.controller, name)


def activate_agent_panel_ui(ui: Any) -> AgentPanelService:
    def ask_folder(start_dir: str) -> str | None:
        return QFileDialog.getExistingDirectory(ui.app.main_window(), "Project folder for the agent", start_dir) or None

    def confirm(text: str) -> bool:
        answer = QMessageBox.question(ui.app.main_window(), "Agent", text, QMessageBox.Yes | QMessageBox.Cancel,
                                      QMessageBox.Yes)
        return answer == QMessageBox.Yes

    controller = AgentPanelController(ui.settings, ask_folder=ask_folder)
    flow = SessionFlow(controller, bridge=lambda: ui.service("agent_bridge"), confirm=confirm,
                       run=ui.session.run, parent=controller)
    service = AgentPanelService(controller, flow)
    ui.provide_service("agent_panel", service)
    ui.track(controller.shutdown)
    ui.track(flow.cancel_rebuild)
    ui.on(RECAP_EVENT, flow.on_recap)
    flow.notice.connect(lambda text: ui.toast(text, duration_ms=6000))

    # ---- Context use and counts, from the bridge ---------------------------------------------------

    ui.on(STATUS_EVENT, lambda event: controller.set_status(getattr(event, "payload", event)))

    def follow_session(event: Any) -> None:
        """Follow when the running agent reports its real conversation id (e.g. Antigravity) or
        begins another conversation in the same terminal (e.g. ``/clear`` in Claude Code)."""
        payload = getattr(event, "payload", event)
        if not isinstance(payload, dict) or payload.get("event") != "begin" or not controller.running:
            return
        record = payload.get("session") if isinstance(payload.get("session"), dict) else {}
        new_id = str(record.get("session_id") or "")
        if not new_id or new_id == controller.session_id:
            return
        if normalize(str(record.get("project_dir") or "")) != normalize(controller.session_project or ""):
            return
        adopted = False
        if controller.provisional_session_id:
            old_id = controller.session_id or ""
            if controller.adopt_session_id(new_id):
                history.rekey(controller.session_project or "", old_id, new_id)
                adopted = True
        elif record.get("source") == "clear" or not get_backend(controller.session_backend).accepts_session_id:
            controller.follow(new_id)
            adopted = True
        if adopted:
            bridge = ui.service("agent_bridge")
            cached = bridge.status.get(new_id) if bridge is not None else None
            if isinstance(cached, dict):
                controller.set_status(cached)

    ui.on(SESSION_EVENT, follow_session)

    def sync_started_session(info: dict[str, Any]) -> None:
        """Register resumed or hookless sessions (e.g. Antigravity ``--resume``) with the bridge
        so their board opens and transcript usage/context lights up immediately."""
        if not isinstance(info, dict) or controller.provisional_session_id:
            return
        sid = str(info.get("session_id") or "")
        folder = str(info.get("project_dir") or "")
        backend = get_backend(info.get("agent"))
        if not sid or not folder:
            return
        if not info.get("resume") and backend.supports_hooks:
            return
        bridge = ui.service("agent_bridge")
        if bridge is None:
            return
        if sid not in bridge.sessions:
            try:
                bridge.handle("session.begin", {
                    "session_id": sid,
                    "project_dir": folder,
                    "name": str(info.get("name") or ""),
                    "source": "resume" if info.get("resume") else "startup",
                })
            except Exception:  # noqa: BLE001  (never break terminal start if the user kept another board open)
                log.debug("auto-registering started session with agent_bridge failed", exc_info=True)
                return
        cached = bridge.status.get(sid)
        if isinstance(cached, dict):
            controller.set_status(cached)

    controller.session_started.connect(sync_started_session)

    def on_board_activity(event: Any) -> None:
        if not controller.follow_agent or not controller.running:
            return
        payload = getattr(event, "payload", event)
        if not isinstance(payload, dict) or payload.get("session_id") != controller.session_id:
            return
        nodes = [n for n in (payload.get("nodes") or ()) if ui.session.scene.has(n)]
        if nodes and ui.session.commands.exists("frame"):
            QTimer.singleShot(0, lambda targets=nodes: ui.session.run("frame", targets))

    ui.on(ACTIVITY_EVENT, on_board_activity)

    def show_board_state(bridge: Any, record: dict[str, Any] | None) -> None:
        viewing = bool(bridge is not None and bridge.board.viewing_agent_board())
        files = ui.service("files")
        last = files.last_listed() if viewing and files is not None else None
        name = next((b["name"] for b in files.open_boards() if b["path"] == last), Path(last).name) if last else ""
        for panel in service.panels:
            panel.show_board_state(viewing, record is not None, name)

    def recount() -> None:
        bridge = ui.service("agent_bridge")
        record = bridge.sessions.get(controller.session_id or "") if bridge is not None else None
        show_board_state(bridge, record)
        if record is None or not controller.running:
            controller.set_counts(None)
            return
        try:
            on_agent_board = bridge.locate(record)
            controller.set_counts(dict(
                bridge.context.counts(record),
                stale=len(bridge.context.stale_names(record)),
                feedback=len(bridge.context.pending_feedback_names(record)),
            ))
            board = record.get("board")
            if board is None or not on_agent_board:  # it is about the agent board: say it only there
                controller.set_storage(None)
            elif board.get("kind") == "library":
                controller.set_storage({
                    "kind": "library", "label": "In Library", "promoted": True,
                    "tooltip": "Saved in your Board Library (click to also save a copy to the project)",
                })
            elif board.get("promoted"):
                path = str(board.get("path") or "")
                controller.set_storage({
                    "kind": "project", "label": "In Project", "promoted": True,
                    "tooltip": f"Saved in project: {path} (click to save elsewhere)",
                })
            else:
                path = str(board.get("path") or "")
                controller.set_storage({
                    "kind": "private", "label": "Private", "promoted": False,
                    "tooltip": f"Private session board ({path}) — outside git.\nClick to save to your project repo.",
                })
        except Exception:  # noqa: BLE001  (counts are a hint; never break the panel)
            log.exception("counting the agent's context failed")

    timer = QTimer(controller)
    timer.setSingleShot(True)
    timer.setInterval(COUNTS_DELAY_MS)
    timer.timeout.connect(recount)
    for event in ("document.changed", "document.replaced", "agent.session"):
        ui.on(event, lambda _payload: timer.start())
    controller.state_changed.connect(timer.start)
    ui.track(timer.stop)

    def passthrough(event: Any) -> bool:
        keymap = ui.app.keymap
        return key_matches(event, [*keymap.sequences_for(TOGGLE_ACTION), *keymap.sequences_for(CLEAR_ACTION)])

    # ---- Clicking files to import into the current session -----------------------------------------

    def file_base_dirs() -> list[str]:
        candidates = [controller.session_project, controller.project_dir]
        scene_path = getattr(ui.session, "scene_path", None)
        if scene_path:
            candidates.append(str(Path(scene_path).parent))
        candidates.append(str(Path.cwd()))
        seen: list[str] = []
        for item in candidates:
            if item and item not in seen:
                seen.append(item)
        return seen

    def import_file(target: str) -> list[str]:
        """Import a clicked document or supported file into the current pixelRef session."""
        path = resolve_file_target(target, file_base_dirs())
        if path is None:
            ui.toast(f"File not found: {target}")
            return []
        file_imports = ui.service("file_imports")
        if file_imports is not None and file_imports.accepts(path):
            try:
                added = ui.app.run_command("file.add_files", [str(path)])
            except CommandError as exc:
                ui.toast(str(exc))
                return []
            return list(added or [])
        if path.suffix.lower() in (".md", ".markdown") and ui.session.commands.exists("markdown.import_file"):
            view = ui.app.active_view()
            center = view.center() if view is not None else None
            pos = [center.x(), center.y()] if center is not None else [0.0, 0.0]
            try:
                name = ui.app.run_command("markdown.import_file", str(path), pos)
            except CommandError as exc:
                ui.toast(str(exc))
                return []
            return [name] if name else []
        ui.toast(f"pixelRef can't import {path.name}")
        return []

    def refresh_file_extensions(_payload: Any = None) -> None:
        exts = supported_file_extensions(ui)
        for panel in service.panels:
            panel.set_file_extensions(exts)

    ui.on("plugins.changed", refresh_file_extensions)

    # ---- Earlier sessions ----------------------------------------------------------------------------

    history = SessionHistory(ui.settings)
    service.history = history
    history.stop_all()  # none of them is running yet
    controller.session_started.connect(history.started)
    controller.session_ended.connect(history.ended)
    controller.session_renamed.connect(
        lambda sid, title: history.rename(controller.session_project or controller.project_dir or "", sid, title))

    def remember_recap(event: Any) -> None:
        payload = getattr(event, "payload", event)
        if isinstance(payload, dict):
            history.recap(str(payload.get("session_id") or ""), str(payload.get("text") or ""))

    ui.on(RECAP_EVENT, remember_recap)
    ui.track(history.stop_all)

    def section_of_session(session_id: str) -> str | None:
        scene = ui.session.scene
        for node in scene.iter_nodes():
            if node.attrs.get("agent_section") and node.attrs.get("agent_session") == session_id:
                return node.name
        return None

    def show_section(session_id: str, project: str = "") -> bool:
        section = section_of_session(session_id)
        if section is None:
            bridge = ui.service("agent_bridge")
            folder = project or controller.session_project or controller.project_dir or ""
            if bridge is not None and folder and bridge.board.board_of(folder, session_id) is not None:
                try:
                    ui.session.run("agent_bridge.show_board", session_id, folder)
                except Exception:  # noqa: BLE001
                    return False
                section = section_of_session(session_id)
                if section is None:
                    return True
        if section is None or not ui.session.commands.exists("frame"):
            return False
        return bool(ui.session.run("frame", [section]))

    def can_show_session(session_id: str, project: str = "") -> bool:
        if section_of_session(session_id) is not None:
            return True
        bridge = ui.service("agent_bridge")
        folder = project or controller.session_project or controller.project_dir or ""
        return bool(bridge is not None and folder and bridge.board.board_of(folder, session_id) is not None)

    def backend_for_session(session_id: str, project: str | None = None) -> str | None:
        found = history.find(session_id)
        if found is not None and found[1].get("agent"):
            return str(found[1]["agent"])
        folder = project or controller.session_project or controller.project_dir or ""
        for backend in list_backends():
            if backend.find_transcript is not None and backend.find_transcript(folder, session_id) is not None:
                return backend.id
        return None

    def resume_from_history(session_id: str, project: str) -> bool:
        return flow.resume(session_id, project_dir=project, backend_id=backend_for_session(session_id, project))

    def sessions(project: str = "") -> bool:
        """Show the project folder's earlier agent sessions, to read back and resume."""
        from .history_view import SessionsDialog

        folder = project or controller.session_project or controller.project_dir
        if not folder:
            folder = controller.choose_project_dir() or ""
            if not folder:
                return False
        dialog = SessionsDialog(history, folder, resume=resume_from_history,
                                show=lambda sid: show_section(sid, folder),
                                can_show=lambda sid: can_show_session(sid, folder),
                                running=lambda: controller.session_id if controller.running else None,
                                open_file=import_file,
                                file_extensions=supported_file_extensions(ui),
                                parent=ui.app.main_window())
        dialog.setAttribute(Qt.WA_DeleteOnClose, True)
        dialog.open()
        return True

    def session_history(project: str = "", outside: bool = True) -> list[dict[str, Any]]:
        """The project folder's agent sessions, newest first (default: the Agent panel's folder)."""
        folder = project or controller.session_project or controller.project_dir
        return history.sessions(folder, outside=outside) if folder else []

    def _context_items() -> list[dict[str, Any]]:
        bridge = ui.service("agent_bridge")
        record = bridge.sessions.get(controller.session_id or "") if bridge is not None else None
        return list(bridge.context.listing(record).get("items") or []) if record is not None else []

    def _frame_nodes(names: list[str]) -> bool:
        if not names or not ui.session.commands.exists("frame"):
            return False
        return bool(ui.session.run("frame", list(names)))

    def _set_aside_nodes(names: list[str]) -> list[str]:
        if not names or not ui.session.commands.exists("agent_bridge.context_aside"):
            return []
        return list(ui.session.run("agent_bridge.context_aside", list(names)) or [])

    def _clear_ideas() -> list[str]:
        if not ui.session.commands.exists("agent_bridge.clear_ideas"):
            return []
        return list(ui.session.run("agent_bridge.clear_ideas") or [])

    def _pending_feedback() -> list[str]:
        bridge = ui.service("agent_bridge")
        record = bridge.sessions.get(controller.session_id or "") if bridge is not None else None
        return list(bridge.context.pending_feedback_names(record)) if record is not None else []

    def _save_to_project() -> None:
        action = ui.app.actions.get("agent.save_to_project")
        if action is not None:
            action.trigger()

    def _toggle_board() -> bool:
        """Show the agent board, or from there your own board again."""
        try:
            return bool(ui.session.run("agent_bridge.show_board", "" if _viewing_agent_board()
                                       else controller.session_id or ""))
        except CommandError as exc:
            ui.toast(str(exc))
            return False

    def _viewing_agent_board() -> bool:
        bridge = ui.service("agent_bridge")
        return bool(bridge is not None and bridge.board.viewing_agent_board())

    def _can_toggle_board() -> bool:
        bridge = ui.service("agent_bridge")
        return bridge is not None and (_viewing_agent_board() or (controller.session_id or "") in bridge.sessions)

    board_actions = {
        "toggle_board": _toggle_board,
        "context_items": _context_items,
        "frame_nodes": _frame_nodes,
        "set_aside_nodes": _set_aside_nodes,
        "clear_ideas": _clear_ideas,
        "pending_feedback": _pending_feedback,
        "save_to_project": _save_to_project,
    }

    def make_panel(_parent: Any = None) -> AgentPanel:
        # The docs and render commands load the panel for its actions; a web view would only slow them.
        make_view = None if ui.app.interactive else (lambda parent, _bridge: QWidget(parent))
        panel = AgentPanel(controller, make_view=make_view, passthrough=passthrough, flow=flow, show_history=sessions,
                           open_file=import_file, file_extensions=supported_file_extensions(ui),
                           board_actions=board_actions)
        service.panels.append(panel)
        timer.start()  # the Agent board button's state
        return panel

    def dispose_panel(panel: QWidget) -> None:
        if panel in service.panels:
            service.panels.remove(panel)
        if isinstance(panel, AgentPanel):
            panel.disconnect_controller()

    ui.panel(PanelType(id=PANEL_ID, title="Agent", icon="console", color="#d08770", factory=make_panel,
                       dispose=dispose_panel, order=5, default_mode="docked", stretch=3,
                       float_size=(560, 640),
                       keywords="claude antigravity agy codex gemini ai assistant chat terminal agent"))

    def toggle() -> str:
        """Show or hide the Agent panel; once shown, typing goes to the terminal."""
        mode = ui.app.run_command("panels.toggle", PANEL_ID)
        if mode != "hidden":
            panel = service.panel()
            if panel is not None:
                panel.focus_terminal()
        return mode

    def start() -> bool:
        """Start the selected agent in the Agent panel (asks for the project folder the first time)."""
        return controller.start()

    def stop() -> None:
        """End the Agent panel's running session."""
        controller.stop()

    def clear_message() -> bool:
        """Empty the message being typed to the agent, without sending it or interrupting the agent."""
        return controller.clear_message()

    def choose_folder() -> str:
        """Choose the project folder the next agent session runs in."""
        return controller.choose_project_dir() or ""

    def set_agent(backend_id: str, custom_command: str = "") -> str:
        """Choose which terminal agent backend the next session uses (claude, antigravity, codex, gemini, custom)."""
        if custom_command:
            controller.set_custom_command(custom_command)
        return controller.set_backend(backend_id)

    def backends() -> list[dict[str, Any]]:
        """List registered terminal agent backends and whether they are currently selected/installed."""
        return [{
            "id": b.id,
            "name": b.name,
            "executable": b.executable,
            "selected": b.id == controller.backend_id,
            "installed": True if b.is_custom else (controller.which(b.executable) is not None),
            "supports_resume": b.supports_resume,
            "supports_mcp": b.supports_mcp,
            "supports_hooks": b.supports_hooks,
        } for b in list_backends()]

    def new_session() -> bool:
        """End the agent session and start a fresh one that keeps your "You added" items."""
        return flow.new_session()

    def rebuild() -> bool:
        """Ask the agent for a recap, then start a fresh session with it."""
        return flow.rebuild()

    def target_section(node: Any = None) -> str | None:
        """The agent section a command is for: ``node``, the selected section, or the section under
        the right-click."""
        scene = ui.session.scene
        names = [node] if node else [n for n in ui.session.selection.names if scene.has(n)]
        if len(names) == 1:
            try:
                name = scene.resolve(str(names[0]))
            except Exception:  # noqa: BLE001
                return None
            return name if scene.get_node(name).attrs.get("agent_section") else None
        pos = getattr(ui.app, "menu_scene_pos", None)
        if names or pos is None:
            return None
        hits = []
        for candidate in scene.iter_nodes():
            if candidate.attrs.get("agent_section"):
                rect = ui.session.world_bounds(candidate.name)
                if rect and rect[0] <= pos.x() <= rect[0] + rect[2] and rect[1] <= pos.y() <= rect[1] + rect[3]:
                    hits.append(candidate.name)
        return hits[-1] if hits else None

    def project_of_board() -> str | None:
        meta = ui.session.scene.get_plugin_data("agent_bridge", {}) or {}
        if meta.get("project_dir"):
            return str(meta["project_dir"])
        bridge = ui.service("agent_bridge")
        if bridge is None:
            return None
        from pixelref.core.scene_file import board_id_of

        board_id = board_id_of(ui.session.scene)
        for project, known in bridge.board.projects().items():
            if board_id and known == board_id:
                return project
        path = ui.session.scene_path
        if path and Path(path).name == "agent-board.pxref" and Path(path).parent.name == ".pixelref":
            return str(Path(path).parent.parent)
        return None

    def resume_section(node: str = "") -> bool:
        """Resume the conversation of an agent section on the board (ends the running session first)."""
        section = target_section(node or None)
        if section is None:
            raise CommandError("Select a conversation's section on the agent board first")
        session_id = str(ui.session.scene.get_node(section).attrs.get("agent_session") or "")
        bridge = ui.service("agent_bridge")
        record = bridge.sessions.get(session_id) if bridge is not None else None
        project = (record or {}).get("project_dir") or project_of_board()
        return flow.resume(session_id, project_dir=project, backend_id=backend_for_session(session_id, project))

    def can_resume() -> bool:
        section = target_section()
        if section is None:
            return False
        session_id = ui.session.scene.get_node(section).attrs.get("agent_session")
        return bool(session_id) and not (controller.running and controller.session_id == session_id)

    def open_board_name() -> str:
        """What the prompt bar calls the open board ("" for an empty Untitled one)."""
        bridge = ui.service("agent_bridge")
        if bridge is not None and bridge.board.viewing_agent_board():
            return "the agent board"
        path = ui.session.scene_path
        return Path(path).stem if path else "this board" if ui.session.scene.nodes else ""

    # The prompt bar is a child of one canvas view's viewport, and Qt deletes it with that view: it moves
    # to another view first (what was typed stays), or waits on this hidden shelf until there is one.
    prompt_shelf = QWidget()
    canvas_prompt_box: list[CanvasPromptBar | None] = [None]
    prompt_resizer_box: list[tuple[Any, Any] | None] = [None]

    def prompt_bar() -> CanvasPromptBar | None:
        bar = canvas_prompt_box[0]
        return bar if bar is not None and isValid(bar) else None

    class _KeepPromptCentered(QObject):
        def eventFilter(self, _obj: Any, event: Any) -> bool:  # noqa: N802
            if event.type() == QEvent.Resize and (bar := prompt_bar()) is not None:
                bar.reposition()
            return False

    def release_resizer() -> None:
        if prompt_resizer_box[0] is not None:
            viewport, resizer = prompt_resizer_box[0]
            prompt_resizer_box[0] = None
            if isValid(viewport) and isValid(resizer):
                viewport.removeEventFilter(resizer)
                resizer.deleteLater()

    def ensure_canvas_prompt() -> CanvasPromptBar | None:
        """The prompt bar, on the active canvas view (made again if Qt deleted it)."""
        view = ui.app.active_view() if hasattr(ui.app, "active_view") else getattr(ui.app, "view", None)
        bar = prompt_bar()
        if view is None or not isValid(view) or not hasattr(view, "viewport") or view.viewport() is None:
            if bar is not None:
                release_resizer()
                bar.setParent(prompt_shelf)
            return bar
        vp = view.viewport()
        if bar is not None and bar.parentWidget() is vp:
            return bar
        release_resizer()
        if bar is not None:
            bar.setParent(vp)
        else:
            bar = CanvasPromptBar(
                controller,
                parent=vp,
                selection_count=lambda: len([n for n in ui.session.selection.names if ui.session.scene.has(n)]),
                return_focus=lambda: (current.setFocus() if (current := ui.app.active_view()) is not None else None),
                board_name=open_board_name,
            )
            canvas_prompt_box[0] = bar
            service.canvas_prompt = bar
        resizer = _KeepPromptCentered(vp)
        vp.installEventFilter(resizer)
        prompt_resizer_box[0] = (vp, resizer)
        bar.refresh()
        return bar

    def refresh_prompt(_event: Any = None) -> None:
        if (bar := prompt_bar()) is not None:
            bar.refresh_selection()

    def drop_prompt() -> None:
        release_resizer()
        if (bar := prompt_bar()) is not None:
            bar.disconnect_controller()
            bar.deleteLater()
        canvas_prompt_box[0] = service.canvas_prompt = None
        prompt_shelf.deleteLater()

    ensure_canvas_prompt()
    for event in ("selection.changed", "document.replaced", "scene.saved"):
        ui.on(event, refresh_prompt)
    for event in ("view.removed", "view.created"):  # removed: sent before the view's widget is deleted
        ui.on_ui(event, lambda _e: ensure_canvas_prompt())
    ui.track(drop_prompt)
    controller.session_started.connect(lambda _info: ensure_canvas_prompt())

    def ask_agent(prompt: str = "") -> bool:
        """Focus the floating canvas prompt bar (or send ``prompt`` directly to the running agent)."""
        if not controller.running:
            raise CommandError("Start an agent session first")
        text = str(prompt or "").strip()
        if text:
            return controller.send_prompt(text)
        bar = ensure_canvas_prompt()
        if bar is not None:
            return bar.reveal_and_focus()
        return False

    ui.command("toggle", toggle, undoable=False, echo=False)
    ui.command("ask_agent", ask_agent, undoable=False, echo=False)
    ui.command("start", start, undoable=False, echo=False)
    ui.command("stop", stop, undoable=False, echo=False)
    ui.command("clear_message", clear_message, undoable=False, echo=False)
    ui.command("choose_folder", choose_folder, undoable=False, echo=False)
    ui.command("set_agent", set_agent, undoable=False, echo=False)
    ui.command("backends", backends, undoable=False, echo=False)
    ui.command("new_session", new_session, undoable=False, echo=False)
    ui.command("rebuild", rebuild, undoable=False, echo=False)
    ui.command("resume_section", resume_section, undoable=False, echo=False)
    ui.command("sessions", sessions, undoable=False, echo=False)
    ui.command("session_history", session_history, undoable=False, echo=False)
    ui.command("import_file", import_file, undoable=False, echo=False)
    ui.action(TOGGLE_ACTION, "agent_panel.toggle", "Agent", icon="console", category="Window",
              keywords="claude antigravity agy codex gemini ai assistant chat terminal agent panel")
    ui.action("agent.start", "agent_panel.start", "Start Agent Session", icon="console", category="Agent",
              keywords="claude antigravity agy codex gemini ai assistant chat terminal begin",
              enabled=lambda: not controller.running)
    ui.action("agent.stop", "agent_panel.stop", "Stop Agent Session", category="Agent",
              keywords="claude antigravity agy codex gemini ai assistant end exit quit",
              enabled=lambda: controller.running)
    ui.action(CLEAR_ACTION, "agent_panel.clear_message", "Clear Agent Message", icon="eraser", category="Agent",
              keywords="claude antigravity agent terminal prompt input empty erase delete paste",
              enabled=lambda: controller.running)
    ui.action("agent.choose_folder", "agent_panel.choose_folder", "Choose Agent Project Folder…", icon="folder",
              category="Agent", keywords="claude antigravity agent project directory cwd")
    ui.action("agent.new_session", "agent_panel.new_session", "New Agent Session", category="Agent",
              keywords="claude antigravity agent ai fresh clear restart context", enabled=lambda: controller.available)
    ui.action("agent.rebuild", "agent_panel.rebuild", "Rebuild Agent Session", category="Agent",
              keywords="claude antigravity agent ai recap fresh compact context restart",
              enabled=lambda: controller.available and flow.rebuilding is None)
    ui.action("agent.resume_section", "agent_panel.resume_section", "Resume this Conversation", category="Agent",
              keywords="claude antigravity agent ai continue resume section conversation", enabled=can_resume)
    ui.action("agent.sessions", "agent_panel.sessions", "Agent Sessions…", category="Agent",
              keywords="claude antigravity agent ai history earlier previous past sessions conversations resume transcript")
    ui.command("agent_board", _toggle_board, undoable=False, echo=False)
    ui.action("agent.board", "agent_panel.agent_board", "Agent Board / Back to My Board", icon="note",
              category="Agent", keywords="claude antigravity agent ai ideas plan context board switch return",
              enabled=_can_toggle_board)
    ui.menu("canvas", "agent.board", path="Agent", group="agent.session", order=-1, when=_can_toggle_board)
    ui.action("agent.ask_about_selection", "agent_panel.ask_agent", "Ask Agent about Selection…", category="Agent",
              keywords="claude antigravity agent prompt ask selection quick chat",
              enabled=lambda: controller.running)
    ui.menu("canvas", "agent.ask_about_selection", path="Agent", group="agent.session", order=0,
            when=lambda: controller.running)
    ui.menu("canvas", "agent.resume_section", path="Agent", group="agent.session", order=1, when=can_resume)
    if not ui.app.keymap.bindings_for_sequence(TOGGLE_KEY):
        ui.bind(TOGGLE_KEY, TOGGLE_ACTION)
    if not ui.app.keymap.bindings_for_sequence(CLEAR_KEY):
        ui.bind(CLEAR_KEY, CLEAR_ACTION)
    if not ui.app.keymap.bindings_for_sequence(ASK_KEY):
        ui.bind(ASK_KEY, "agent.ask_about_selection")
    return service
