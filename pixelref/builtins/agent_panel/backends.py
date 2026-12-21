"""Terminal agent backends for the Agent panel.

Each :class:`AgentBackend` describes how to launch, stop, and (optionally) inspect transcripts for
one terminal coding agent: Claude Code (``claude``), Antigravity (``agy``), OpenAI Codex CLI
(``codex``), Gemini CLI (``gemini``), or any user-configured ``custom`` command.

Other plugins can register additional backends with :func:`register_backend`.
Plain Python (no Qt), so it is easy to test on its own.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

DEFAULT_BACKEND_ID = "claude"

CLAUDE_MISSING = (
    "Claude Code (the `claude` command) isn't installed, or isn't on your PATH.\r\n\r\n"
    "Install it with:\r\n"
    "    curl -fsSL https://claude.ai/install.sh | bash\r\n"
    "or, with Node.js 18 or newer:\r\n"
    "    npm install -g @anthropic-ai/claude-code\r\n\r\n"
    "Then sign in once in a terminal (run `claude`), and press Start here again."
)

ANTIGRAVITY_MISSING = (
    "Antigravity (the `agy` command) isn't installed, or isn't on your PATH.\r\n\r\n"
    "Install the Antigravity CLI, sign in once in a terminal (`agy login`),\r\n"
    "and press Start here again."
)

CODEX_MISSING = (
    "OpenAI Codex CLI (the `codex` command) isn't installed, or isn't on your PATH.\r\n\r\n"
    "Install it with:\r\n"
    "    npm install -g @openai/codex\r\n\r\n"
    "Then sign in once in a terminal (`codex`), and press Start here again."
)

GEMINI_MISSING = (
    "Gemini CLI (the `gemini` command) isn't installed, or isn't on your PATH.\r\n\r\n"
    "Install it with:\r\n"
    "    npm install -g @google/gemini-cli\r\n\r\n"
    "Then sign in once in a terminal (`gemini`), and press Start here again."
)

CUSTOM_MISSING = (
    "No custom agent command is configured yet.\r\n\r\n"
    "Choose the agent menu at the top of the panel and pick 'Custom command…' to enter\r\n"
    "the terminal command you want to run (for example `aider`, `opencode`, or `agy --model pro`)."
)

_USER_REQUEST_RE = re.compile(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", re.DOTALL)
_AGY_META_RE = re.compile(r"<(ADDITIONAL_METADATA|USER_SETTINGS_CHANGE)>.*?</\1>", re.DOTALL)


@dataclass(frozen=True)
class AgentBackend:
    """Description and hooks for one terminal agent."""

    id: str
    name: str
    executable: str = ""
    assistant_label: str = "Agent"
    exit_text: bytes = b"/exit\r"
    env_unset: tuple[str, ...] = ()
    install_help: str = ""
    supports_resume: bool = False
    supports_fork: bool = False
    supports_mcp: bool = False
    supports_hooks: bool = False
    supports_recap: bool = False
    supports_transcripts: bool = False
    accepts_session_id: bool = True
    is_custom: bool = False
    command_builder: Callable[..., Sequence[str]] | None = None
    discover_sessions: Callable[[str], list[dict[str, Any]]] | None = None
    find_transcript: Callable[[str, str], Path | None] | None = None
    read_transcript: Callable[[str | Path, int], dict[str, Any]] | None = None
    read_transcript_head: Callable[[Path], dict[str, Any]] | None = None
    quota_command: tuple[str, ...] = ()
    parse_quota: Callable[[str], dict[str, Any] | None] | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def build_command(self, project_dir: str, *, session_id: str = "", name: str = "",
                      resume: str | None = None, fork: bool = False,
                      initial_prompt: str | None = None, custom_command: str = "") -> list[str]:
        if self.command_builder is not None:
            if self.is_custom:
                return list(self.command_builder(
                    custom_command, project_dir, session_id=session_id, name=name,
                    resume=resume, fork=fork, initial_prompt=initial_prompt,
                ))
            return list(self.command_builder(
                project_dir, session_id=session_id, name=name,
                resume=resume, fork=fork, initial_prompt=initial_prompt,
            ))
        return [self.executable] if self.executable else []

    def missing_message(self, program: str = "") -> str:
        if self.install_help:
            return self.install_help
        target = program or self.executable or self.name
        return f"Couldn't find '{target}' on your PATH."


# ---- Antigravity transcript support ------------------------------------------------------------


def antigravity_brain_dir() -> Path:
    """Where Antigravity CLI keeps its conversation transcripts."""
    base = os.environ.get("ANTIGRAVITY_CONFIG_DIR") or str(Path.home() / ".gemini" / "antigravity-cli")
    return Path(base).expanduser() / "brain"


def antigravity_transcript_path(folder: str, session_id: str) -> Path | None:
    _ = folder
    if not session_id or "/" in session_id or "\\" in session_id:
        return None
    path = antigravity_brain_dir() / session_id / ".system_generated" / "logs" / "transcript.jsonl"
    return path if path.is_file() else None


def _iso_stamp(text: Any) -> float:
    raw = str(text or "")
    if not raw:
        return 0.0
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def _clean_agy_user_text(text: str) -> str:
    match = _USER_REQUEST_RE.search(text)
    if match:
        return match.group(1).strip()
    return _AGY_META_RE.sub("", text).strip()


def _agy_tool_line(call: dict[str, Any]) -> str:
    name = str(call.get("name") or "tool")
    args = call.get("args")
    if isinstance(args, dict):
        for key in ("Path", "path", "file_path", "CommandLine", "command", "query", "toolSummary"):
            val = args.get(key)
            if val:
                cleaned = str(val).strip().strip('"').splitlines()[0][:120]
                return f"{name}: {cleaned}"
    return name


def _agy_message_parts(entry: dict[str, Any]) -> list[tuple[str, str]]:
    kind = str(entry.get("type") or "")
    if kind == "USER_INPUT":
        text = _clean_agy_user_text(str(entry.get("content") or ""))
        return [("user", text)] if text else []
    if kind == "PLANNER_RESPONSE":
        parts: list[tuple[str, str]] = []
        response = str(entry.get("response") or entry.get("content") or "").strip()
        if response:
            parts.append(("assistant", response))
        for call in entry.get("tool_calls") or []:
            if isinstance(call, dict):
                parts.append(("tool", _agy_tool_line(call)))
        return parts
    return []


def read_antigravity_transcript_head(path: Path, title_chars: int = 80, scan_bytes: int = 64 * 1024) -> dict[str, Any]:
    title, started = "", 0.0
    try:
        with path.open("rb") as handle:
            data = handle.read(scan_bytes)
    except OSError:
        return {}
    for line in data.splitlines():
        try:
            entry = json.loads(line)
        except (json.JSONDecodeError, UnicodeDecodeError):
            continue
        if not isinstance(entry, dict):
            continue
        if not started:
            started = _iso_stamp(entry.get("created_at"))
        if not title:
            for role, text in _agy_message_parts(entry):
                if role == "user":
                    title = text
                    break
        if title and started:
            break
    chosen = " ".join(title.split())
    return {"title": chosen[:title_chars] + ("…" if len(chosen) > title_chars else ""), "started": started}


def read_antigravity_transcript(path: str | Path, limit: int = 400, max_text: int = 4_000,
                                title_chars: int = 80) -> dict[str, Any]:
    messages: list[dict[str, Any]] = []
    try:
        handle = Path(path).open("r", encoding="utf-8", errors="replace")
    except OSError as exc:
        return {"title": "", "messages": [], "count": 0, "more": 0, "error": str(exc)}
    with handle:
        for line in handle:
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(entry, dict):
                continue
            when = _iso_stamp(entry.get("created_at"))
            for role, text in _agy_message_parts(entry):
                if len(text) > max_text:
                    text = text[:max_text] + "…"
                messages.append({"role": role, "text": text, "time": when})
    first_user = next((m["text"] for m in messages if m["role"] == "user"), "")
    title = " ".join(first_user.split())[:title_chars]
    more = max(0, len(messages) - limit)
    return {"title": title, "messages": messages[more:], "count": len(messages), "more": more}


def discover_antigravity_sessions(folder: str, *, max_scan: int = 200,
                                  scan_bytes: int = 64 * 1024) -> list[dict[str, Any]]:
    """Find Antigravity conversations in ``antigravity_brain_dir()`` belonging to ``folder``."""
    root = antigravity_brain_dir()
    if not folder or not root.is_dir():
        return []
    try:
        resolved = Path(folder).expanduser().resolve()
    except OSError:
        resolved = Path(folder)
    norm = resolved.as_posix()
    folder_markers = {norm.encode("utf-8")}
    if os.sep != "/":
        native = str(resolved)
        folder_markers.add(native.encode("utf-8"))
        folder_markers.add(native.replace("\\", "\\\\").encode("utf-8"))
    folder_name = resolved.name
    board_markers = (
        (
            f'showing the board \\"Agent \u2013 {folder_name}\\"'.encode("utf-8"),
            f'showing the board \\"Agent \\u2013 {folder_name}\\"'.encode("utf-8"),
        )
        if folder_name
        else ()
    )

    candidates: list[tuple[float, str, Path]] = []
    try:
        children = list(root.iterdir())
    except OSError:
        return []
    for entry in children:
        if not entry.is_dir():
            continue
        transcript = entry / ".system_generated" / "logs" / "transcript.jsonl"
        try:
            stat = transcript.stat()
        except OSError:
            continue
        candidates.append((stat.st_mtime, entry.name, transcript))
    candidates.sort(key=lambda item: item[0], reverse=True)

    found: list[dict[str, Any]] = []
    for mtime, conv_id, transcript in candidates[:max_scan]:
        try:
            with transcript.open("rb") as handle:
                head = handle.read(scan_bytes)
        except OSError:
            continue
        if any(m in head for m in folder_markers) or any(marker in head for marker in board_markers):
            found.append({
                "session_id": conv_id,
                "project_dir": folder,
                "source": "antigravity",
                "agent": "antigravity",
                "started": mtime,
                "last_used": mtime,
                "transcript": transcript.as_posix(),
            })
    return found


# ---- Lazy launch & history helpers -------------------------------------------------------------


def _build_claude(project_dir: str, **kwargs: Any) -> list[str]:
    from pixelref.builtins.agent_bridge.launch import claude_command

    return claude_command(project_dir, **kwargs)


def _build_antigravity(project_dir: str, **kwargs: Any) -> list[str]:
    from pixelref.builtins.agent_bridge.launch import antigravity_command

    return antigravity_command(project_dir, **kwargs)


def _build_codex(project_dir: str, **kwargs: Any) -> list[str]:
    from pixelref.builtins.agent_bridge.launch import codex_command

    return codex_command(project_dir, **kwargs)


def _build_gemini(project_dir: str, **kwargs: Any) -> list[str]:
    from pixelref.builtins.agent_bridge.launch import gemini_command

    return gemini_command(project_dir, **kwargs)


def _build_custom(command: str, project_dir: str, **kwargs: Any) -> list[str]:
    from pixelref.builtins.agent_bridge.launch import custom_command

    return custom_command(command, project_dir, **kwargs)


def _discover_claude(folder: str) -> list[dict[str, Any]]:
    from .history import claude_projects_dir, project_key

    directory = claude_projects_dir() / project_key(folder)
    if not directory.is_dir():
        return []
    found: list[dict[str, Any]] = []
    for path in directory.glob("*.jsonl"):
        try:
            stat = path.stat()
        except OSError:
            continue
        found.append({
            "session_id": path.stem,
            "project_dir": folder,
            "source": "claude",
            "agent": "claude",
            "started": stat.st_mtime,
            "last_used": stat.st_mtime,
            "transcript": path.as_posix(),
        })
    return found


def _find_claude_transcript(folder: str, session_id: str) -> Path | None:
    from .history import transcript_path

    return transcript_path(folder, session_id)


def parse_antigravity_quota(raw: str) -> dict[str, Any] | None:
    """Parse ``agy usage --json`` output into normalized quota groups and buckets."""
    text = str(raw or "").strip()
    if not text:
        return None
    # Skip any leading log lines before the JSON object.
    start = text.find("{")
    if start < 0:
        return None
    try:
        payload = json.loads(text[start:])
    except json.JSONDecodeError:
        return None
    if not isinstance(payload, dict):
        return None
    cmd = payload.get("command") if isinstance(payload.get("command"), dict) else {}
    data = cmd.get("data") if isinstance(cmd.get("data"), dict) else {}
    raw_groups = data.get("groups")
    if not isinstance(raw_groups, list) or not raw_groups:
        return None
    groups: list[dict[str, Any]] = []
    for grp in raw_groups:
        if not isinstance(grp, dict):
            continue
        buckets: list[dict[str, Any]] = []
        for b in grp.get("buckets") or ():
            if not isinstance(b, dict) or b.get("disabled") or b.get("remaining_fraction") is None:
                continue
            try:
                rem = max(0.0, min(1.0, float(b["remaining_fraction"])))
            except (TypeError, ValueError):
                continue
            buckets.append({
                "id": str(b.get("id") or ""),
                "name": str(b.get("name") or ""),
                "window": str(b.get("window") or ""),
                "remaining": rem,
                "reset_time": str(b.get("reset_time") or ""),
                "description": str(b.get("description") or ""),
            })
        if buckets:
            groups.append({
                "name": str(grp.get("name") or "Quota"),
                "description": str(grp.get("description") or ""),
                "buckets": buckets,
            })
    return {"groups": groups} if groups else None


def _read_claude_transcript(path: str | Path, limit: int = 400) -> dict[str, Any]:
    from .history import read_transcript

    return read_transcript(path, limit=limit)


def _read_claude_head(path: Path) -> dict[str, Any]:
    from .history import transcript_head

    return transcript_head(path)


# ---- Registry ----------------------------------------------------------------------------------


def _builtin_backends() -> dict[str, AgentBackend]:
    backends = [
        AgentBackend(
            id="claude",
            name="Claude Code",
            executable="claude",
            assistant_label="Claude",
            exit_text=b"/exit\r",
            env_unset=("CLAUDECODE",),
            install_help=CLAUDE_MISSING,
            supports_resume=True,
            supports_fork=True,
            supports_mcp=True,
            supports_hooks=True,
            supports_recap=True,
            supports_transcripts=True,
            command_builder=_build_claude,
            discover_sessions=_discover_claude,
            find_transcript=_find_claude_transcript,
            read_transcript=_read_claude_transcript,
            read_transcript_head=_read_claude_head,
        ),
        AgentBackend(
            id="antigravity",
            name="Antigravity",
            executable="agy",
            assistant_label="Antigravity",
            exit_text=b"/exit\r",
            env_unset=("ANTIGRAVITY_CONVERSATION_ID",),
            install_help=ANTIGRAVITY_MISSING,
            supports_resume=True,
            supports_fork=False,
            supports_mcp=True,
            supports_hooks=True,
            supports_recap=True,
            supports_transcripts=True,
            accepts_session_id=False,
            command_builder=_build_antigravity,
            discover_sessions=discover_antigravity_sessions,
            find_transcript=antigravity_transcript_path,
            read_transcript=read_antigravity_transcript,
            read_transcript_head=read_antigravity_transcript_head,
            quota_command=("agy", "usage", "--json"),
            parse_quota=parse_antigravity_quota,
        ),
        AgentBackend(
            id="codex",
            name="Codex",
            executable="codex",
            assistant_label="Codex",
            exit_text=b"/exit\r",
            install_help=CODEX_MISSING,
            supports_resume=True,
            accepts_session_id=False,
            command_builder=_build_codex,
        ),
        AgentBackend(
            id="gemini",
            name="Gemini CLI",
            executable="gemini",
            assistant_label="Gemini",
            exit_text=b"/quit\r",
            install_help=GEMINI_MISSING,
            supports_resume=True,
            accepts_session_id=False,
            command_builder=_build_gemini,
        ),
        AgentBackend(
            id="custom",
            name="Custom command",
            executable="",
            assistant_label="Agent",
            exit_text=b"",
            install_help=CUSTOM_MISSING,
            is_custom=True,
            command_builder=_build_custom,
        ),
    ]
    return {b.id: b for b in backends}


_BACKENDS: dict[str, AgentBackend] = _builtin_backends()


def register_backend(backend: AgentBackend) -> None:
    """Register or replace an :class:`AgentBackend` by ``backend.id``."""
    if not backend.id:
        raise ValueError("AgentBackend.id must be non-empty")
    _BACKENDS[backend.id] = backend


def unregister_backend(backend_id: str) -> bool:
    """Remove a registered backend. Returns True if it existed."""
    return _BACKENDS.pop(backend_id, None) is not None


def get_backend(backend_id: str | None = None) -> AgentBackend:
    """Return the backend for ``backend_id``, falling back to :data:`DEFAULT_BACKEND_ID`."""
    if backend_id and backend_id in _BACKENDS:
        return _BACKENDS[backend_id]
    return _BACKENDS[DEFAULT_BACKEND_ID]


def list_backends() -> list[AgentBackend]:
    """All registered backends, in registration order (built-ins first, custom last if present)."""
    regular = [b for b in _BACKENDS.values() if not b.is_custom]
    custom = [b for b in _BACKENDS.values() if b.is_custom]
    return regular + custom
