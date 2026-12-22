"""How pixelRef starts ``claude`` for the Agent panel: the command line, with pixelRef attached.

Everything pixelRef adds is for that one session only, passed on the command line, so the user's
own Claude Code configuration is never changed:

* ``--mcp-config``: pixelRef's MCP server with the board tools (``mcp --agent-socket <socket>``),
  in addition to the user's own MCP servers;
* ``--settings``: hooks (SessionStart, UserPromptSubmit, PostToolUse, PreCompact, SessionEnd) and a
  status line, each running ``<pixelref> agent-hook <event> --socket <socket>``; Claude Code merges
  them with the user's settings, and our status line runs the user's own one and shows its output;
* ``--append-system-prompt-file``: a few lines about the board tools (``agent_instructions.txt``);
* ``--session-id`` / ``--resume`` / ``--fork-session`` and ``-n`` (the conversation's name).

Resuming doesn't bring back ``--mcp-config`` or ``--settings``: they are passed every time.
"""

from __future__ import annotations

import json
import os
import shlex
import sys
from pathlib import Path
from typing import Any

from . import protocol

INSTRUCTIONS_FILE = Path(__file__).with_name("agent_instructions.txt")  # not .md: Help indexes those
MCP_SERVER_NAME = "pixelref-board"
ANTIGRAVITY_PLUGIN_NAME = "pixelref"
ANTIGRAVITY_MCP_SERVER_NAME = "board"
ANTIGRAVITY_READ_TOOLS = "read_file|edit_file|write_file|search_web"
READ_TOOLS = "Read|Grep|Glob|WebFetch|WebSearch|Edit|Write|MultiEdit|NotebookEdit"  # reads, and the agent's own edits
HOOK_EVENTS = {  # Claude Code's event -> (our event name, timeout in seconds)
    "SessionStart": ("session-start", 15),
    "UserPromptSubmit": ("user-prompt-submit", 5),
    "PostToolUse": ("post-tool-use", 5),
    "PreCompact": ("pre-compact", 5),
    "SessionEnd": ("session-end", 5),
}


def source_root() -> Path | None:
    """The folder holding the ``pixelref`` package when running from source (None when frozen)."""
    if getattr(sys, "frozen", False):
        return None
    return Path(__file__).resolve().parents[3]


def pixelref_cli() -> list[str]:
    """The command that runs pixelRef's command line on this computer (``agent-hook``, ``mcp`` …).

    ``-P``: agents run it in the project folder, which ``-m`` alone would search first, so in a folder
    with a ``pixelref`` package of its own (another checkout) that one would run instead of this one."""
    if getattr(sys, "frozen", False):
        from pixelref.core.paths import launch_executable

        if launch_executable() != Path(sys.executable):  # an AppImage: one file for everything
            return [str(launch_executable())]
        return [str(Path(sys.executable).with_name("pixelref-cli" + (".exe" if sys.platform == "win32" else "")))]
    return [sys.executable, "-P", "-m", "pixelref"]


def cli_env() -> dict[str, str]:
    """Environment the command line needs: from source, the package's folder on PYTHONPATH (claude
    runs hooks and MCP servers in the project folder, where ``-m pixelref`` wouldn't be found)."""
    root = source_root()
    return {"PYTHONPATH": str(root)} if root is not None else {}


def shell_command(args: list[str]) -> str:
    """A command line for a shell (hooks and the status line are run by one), safely quoted.

    On Windows Claude Code runs hooks through Git Bash, which eats unquoted backslashes
    (``D:\\a\\python.exe`` -> ``D:apython.exe``), while other agents may use cmd.exe. The program
    gets forward slashes (both shells, and Windows, accept them) and each part with anything unusual
    is double-quoted: inside double quotes bash keeps a backslash before an ordinary character, so
    the other arguments (a socket name must stay exactly as it is) are passed unchanged. There is no
    environment prefix: ``set X=… &&`` is cmd-only and ``X=… cmd`` bash-only. The agent is started
    with :func:`agent_env`, which carries ``PYTHONPATH``, and its hooks inherit it."""
    if sys.platform == "win32":
        return " ".join(_win_quote(part.replace("\\", "/") if i == 0 else part) for i, part in enumerate(args))
    env = "".join(f"{key}={shlex.quote(value)} " for key, value in cli_env().items())
    return env + " ".join(shlex.quote(part) for part in args)


def _win_quote(part: str) -> str:
    """One argument for bash or cmd on Windows, in double quotes when it isn't plain."""
    text = str(part)
    if text and all(c.isalnum() or c in "-_./:=" for c in text):
        return text
    return '"' + text.replace('"', '\\"') + '"'


def hook_command(event: str, socket: str) -> str:
    return shell_command([*pixelref_cli(), "agent-hook", event, "--socket", socket])


def settings_json(socket: str) -> dict[str, Any]:
    """The ``--settings`` layer: our hooks and status line."""
    hooks: dict[str, Any] = {}
    for claude_event, (event, timeout) in HOOK_EVENTS.items():
        entry: dict[str, Any] = {"hooks": [{"type": "command", "command": hook_command(event, socket),
                                            "timeout": timeout}]}
        if claude_event == "PostToolUse":
            entry = {"matcher": READ_TOOLS, **entry}
        hooks[claude_event] = [entry]
    return {"hooks": hooks, "statusLine": {"type": "command", "command": hook_command("statusline", socket),
                                           "padding": 0}}


def mcp_config(socket: str, project_dir: str, session_id: str | None = None) -> dict[str, Any]:
    """The ``--mcp-config``: pixelRef's MCP server, with the board tools on."""
    cli = pixelref_cli()
    args = [*cli[1:], "mcp", "--agent-socket", socket, "--agent-project", str(project_dir)]
    if session_id:
        args += ["--agent-session", session_id]
    server: dict[str, Any] = {"type": "stdio", "command": cli[0], "args": args}
    env = cli_env()
    if env:
        server["env"] = env
    return {"mcpServers": {MCP_SERVER_NAME: server}}


def agent_env(project_dir: str, session_id: str | None = None) -> dict[str, str]:
    """Environment variables exposing the running pixelRef bridge to any terminal agent."""
    env = {
        **cli_env(),
        "PIXELREF_AGENT_SOCKET": protocol.socket_path(),
        "PIXELREF_AGENT_PROJECT": str(project_dir),
    }
    if session_id:
        env["PIXELREF_AGENT_SESSION"] = session_id
    return env


def claude_command(project_dir: str, *, session_id: str, name: str, resume: str | None = None, fork: bool = False,
                   initial_prompt: str | None = None) -> list[str]:
    """The argv that starts ``claude`` in ``project_dir`` with the board attached.

    A new conversation gets ``session_id``; ``resume`` continues that conversation (with ``fork``, as
    a new one with ``session_id``). Run it with the project folder as the working directory.
    """
    socket = protocol.socket_path()
    conversation = resume if resume and not fork else session_id
    argv = ["claude",
            "--mcp-config", json.dumps(mcp_config(socket, project_dir, conversation)),
            "--settings", json.dumps(settings_json(socket))]
    if INSTRUCTIONS_FILE.is_file():
        argv += ["--append-system-prompt-file", str(INSTRUCTIONS_FILE)]
    if resume:
        argv += ["--resume", resume]
        if fork:
            argv += ["--fork-session", "--session-id", session_id]
    else:
        argv += ["--session-id", session_id]
    if name:
        argv += ["-n", name]
    if initial_prompt:
        argv += ["--", initial_prompt]  # --mcp-config takes several values: end the options first
    return argv


def antigravity_plugin_dir(config_dir: Path | None = None) -> Path:
    """Where Antigravity discovers the global ``pixelref-board`` plugin."""
    base = config_dir or Path(os.environ.get("ANTIGRAVITY_USER_CONFIG_DIR") or (Path.home() / ".gemini" / "config"))
    return base.expanduser() / "plugins" / ANTIGRAVITY_PLUGIN_NAME


def antigravity_mcp_config() -> dict[str, Any]:
    """The plugin's ``mcp_config.json``: ``pixelref mcp`` reads ``PIXELREF_AGENT_*`` from the session env."""
    cli = pixelref_cli()
    server: dict[str, Any] = {"command": cli[0], "args": [*cli[1:], "mcp"]}
    env = cli_env()
    if env:
        server["env"] = env
    return {"mcpServers": {ANTIGRAVITY_MCP_SERVER_NAME: server}}


def antigravity_hooks_config() -> dict[str, Any]:
    """The plugin's ``hooks.json`` using Antigravity's native hook schema."""
    def cmd(event: str) -> str:
        return shell_command([*pixelref_cli(), "agent-hook", event, "--format", "antigravity"])

    return {
        ANTIGRAVITY_PLUGIN_NAME: {
            "SessionStart": [{"type": "command", "command": cmd("SessionStart"), "timeout": 15}],
            "PreInvocation": [{"type": "command", "command": cmd("PreInvocation"), "timeout": 5}],
            "PostToolUse": [
                {
                    "matcher": ANTIGRAVITY_READ_TOOLS,
                    "hooks": [{"type": "command", "command": cmd("PostToolUse"), "timeout": 5}],
                }
            ],
        }
    }


def _write_if_changed(path: Path, text: str) -> None:
    try:
        if path.is_file() and path.read_text(encoding="utf-8") == text:
            return
    except OSError:
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def ensure_antigravity_plugin(config_dir: Path | None = None) -> Path:
    """Install or refresh the ``pixelref`` Antigravity plugin (MCP, hooks, and board rules)."""
    from pixelref import __version__

    plugin_dir = antigravity_plugin_dir(config_dir)
    manifest = {"name": ANTIGRAVITY_PLUGIN_NAME, "version": __version__}
    _write_if_changed(plugin_dir / "plugin.json", json.dumps(manifest, indent=2) + "\n")
    _write_if_changed(plugin_dir / "mcp_config.json", json.dumps(antigravity_mcp_config(), indent=2) + "\n")
    _write_if_changed(plugin_dir / "hooks.json", json.dumps(antigravity_hooks_config(), indent=2) + "\n")
    if INSTRUCTIONS_FILE.is_file():
        preamble = (
            "When the pixelRef board MCP tools (`board_add`, `board_list`, `board_context`, etc.) "
            "are available in this session, follow these board habits:\n\n"
        )
        _write_if_changed(
            plugin_dir / "rules" / "AGENTS.md",
            preamble + INSTRUCTIONS_FILE.read_text(encoding="utf-8"),
        )
    return plugin_dir


def antigravity_command(project_dir: str, *, session_id: str = "", name: str = "", resume: str | None = None,
                        fork: bool = False, initial_prompt: str | None = None) -> list[str]:
    """The argv that starts Antigravity (``agy``) in ``project_dir``.

    Passes ``--no-server`` so ``agy`` runs an embedded language server that inherits pixelRef's
    ``PIXELREF_AGENT_*`` environment variables instead of attaching to an external shared server.
    """
    _ = project_dir, session_id, name, fork
    argv = ["agy", "--no-server"]
    if resume:
        argv += ["--resume", resume]
    if initial_prompt:
        argv += ["--prompt-interactive", initial_prompt]
    return argv


def codex_command(project_dir: str, *, session_id: str = "", name: str = "", resume: str | None = None,
                  fork: bool = False, initial_prompt: str | None = None) -> list[str]:
    """The argv that starts OpenAI Codex CLI (``codex``) in ``project_dir``."""
    _ = project_dir, session_id, name, fork
    if resume:
        argv = ["codex", "resume", resume]
    else:
        argv = ["codex"]
    if initial_prompt:
        argv.append(initial_prompt)
    return argv


def gemini_command(project_dir: str, *, session_id: str = "", name: str = "", resume: str | None = None,
                   fork: bool = False, initial_prompt: str | None = None) -> list[str]:
    """The argv that starts Gemini CLI (``gemini``) in ``project_dir``."""
    _ = project_dir, session_id, name, fork
    argv = ["gemini"]
    if resume:
        argv += ["--resume", resume]
    if initial_prompt:
        argv += ["-i", initial_prompt]
    return argv


def custom_command(command: str, project_dir: str, *, session_id: str = "", name: str = "",
                   resume: str | None = None, fork: bool = False, initial_prompt: str | None = None) -> list[str]:
    """Parse a user-configured terminal command, expanding optional ``{...}`` placeholders."""
    _ = fork
    tokens = shlex.split(command.strip(), posix=(sys.platform != "win32"))
    if not tokens:
        return []
    if sys.platform == "win32":
        tokens = [t[1:-1] if len(t) >= 2 and t[0] == t[-1] and t[0] in ('"', "'") else t for t in tokens]
    values = {
        "project_dir": str(project_dir),
        "session_id": session_id,
        "name": name,
        "resume": resume or "",
        "prompt": initial_prompt or "",
        "socket": protocol.socket_path(),
    }
    out: list[str] = []
    for token in tokens:
        for key, value in values.items():
            placeholder = "{" + key + "}"
            if placeholder in token:
                token = token.replace(placeholder, value)
        out.append(token)
    return out
