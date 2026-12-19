"""Earlier agent sessions of a project folder: kept, listed, read back and resumed.

Every session the Agent panel starts (new, resumed or forked) is recorded per project folder in
the plugin's settings (``history``): its id, name, when it started, was last used and ended, how
many times it ran, and the recap the agent wrote for the next session. :func:`sessions` lists them
newest first, together with the Claude Code sessions of the same folder that were started outside
pixelRef (found in Claude Code's own transcripts, ``~/.claude/projects/<folder>/<id>.jsonl``).

:func:`read_transcript` reads one session back from its transcript: a title (Claude Code's summary,
or the first thing the user typed) and the conversation's messages (what the user typed, the
agent's replies, and one line per tool the agent used), for the Sessions window
(:mod:`.history_view`).

Plain Python (no Qt), so it is tested on its own.
"""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any

HISTORY_KEY = "history"
MAX_PER_PROJECT = 100   # sessions remembered per folder (the oldest are forgotten)
MAX_MESSAGES = 400      # messages read back from a transcript (the latest)
MAX_TEXT = 4_000        # characters kept of one message
TITLE_CHARS = 80
SCAN_BYTES = 64 * 1024  # read for a title when listing (the head of a transcript)
WRAPPERS = re.compile(r"<(command-name|command-message|command-args|local-command-stdout|system-reminder)>.*?</\1>",
                      re.DOTALL)


def claude_projects_dir() -> Path:
    """Where Claude Code keeps its transcripts (``CLAUDE_CONFIG_DIR`` or ``~/.claude``)."""
    base = os.environ.get("CLAUDE_CONFIG_DIR") or str(Path.home() / ".claude")
    return Path(base).expanduser() / "projects"


def project_key(folder: str) -> str:
    """Claude Code's folder name for a project: every character but letters and digits becomes '-'."""
    return re.sub(r"[^A-Za-z0-9]", "-", str(folder))


def transcript_path(folder: str, session_id: str) -> Path | None:
    if not session_id or "/" in session_id or "\\" in session_id:
        return None
    root = claude_projects_dir()
    path = root / project_key(folder) / f"{session_id}.jsonl"
    if path.is_file():
        return path
    if root.is_dir():
        for candidate in root.glob(f"*/{session_id}.jsonl"):
            return candidate
    return None


class SessionHistory:
    """The sessions the Agent panel started, per project folder, in ``settings``."""

    def __init__(self, settings: Any, key: str = HISTORY_KEY) -> None:
        self.settings = settings
        self.key = key

    def load(self) -> dict[str, list[dict[str, Any]]]:
        raw = self.settings.value(self.key, "") if self.settings is not None else ""
        try:
            data = json.loads(raw) if isinstance(raw, str) and raw else raw if isinstance(raw, dict) else {}
        except json.JSONDecodeError:
            data = {}
        if not isinstance(data, dict):
            return {}
        return {str(k): [e for e in v if isinstance(e, dict) and e.get("session_id")]
                for k, v in data.items() if isinstance(v, list)}

    def save(self, data: dict[str, list[dict[str, Any]]]) -> None:
        if self.settings is not None:
            self.settings.setValue(self.key, json.dumps(data, ensure_ascii=False))

    def entries(self, project: str) -> list[dict[str, Any]]:
        return self.load().get(normalize(project), [])

    def find(self, session_id: str) -> tuple[str, dict[str, Any]] | None:
        for project, entries in self.load().items():
            for entry in entries:
                if entry["session_id"] == session_id:
                    return project, entry
        return None

    def update(self, project: str, session_id: str, **values: Any) -> dict[str, Any]:
        data = self.load()
        folder = normalize(project)
        entries = data.setdefault(folder, [])
        entry = next((e for e in entries if e["session_id"] == session_id), None)
        if entry is None:
            entry = {"session_id": session_id, "project_dir": folder}
            entries.append(entry)
        entry.update({k: v for k, v in values.items() if v is not None})
        entries.sort(key=lambda e: float(e.get("last_used") or e.get("started") or 0.0))
        del entries[:-MAX_PER_PROJECT]
        self.save(data)
        return dict(entry)

    # ---- What the Agent panel reports ------------------------------------------------------------

    def started(self, info: dict[str, Any]) -> dict[str, Any] | None:
        """A session started (``controller.session_started``): new, resumed or forked."""
        session_id, folder = str(info.get("session_id") or ""), str(info.get("project_dir") or "")
        if not session_id or not folder:
            return None
        now = time.time()
        known = next((e for e in self.entries(folder) if e["session_id"] == session_id), None)
        values: dict[str, Any] = {"last_used": now, "runs": int((known or {}).get("runs", 0)) + 1, "ended": 0.0,
                                  "running": True, "hidden": False}
        if info.get("agent"):
            values["agent"] = str(info["agent"])
        if known is None:
            values.update(started=now, name=str(info.get("name") or ""))
            if info.get("fork") and info.get("resume"):
                values["forked_from"] = str(info["resume"])
        return self.update(folder, session_id, **values)

    def ended(self, info: dict[str, Any]) -> None:
        session_id, folder = str(info.get("session_id") or ""), str(info.get("project_dir") or "")
        if session_id and folder:
            self.update(folder, session_id, ended=time.time(), running=False)

    def rename(self, project: str, session_id: str, title: str) -> bool:
        """Update a remembered session's display name (e.g. auto-titled from the first prompt)."""
        cleaned = str(title or "").strip()
        if not session_id or not cleaned:
            return False
        data = self.load()
        key = normalize(project)
        for entry in data.get(key, []):
            if entry.get("session_id") == session_id:
                if entry.get("name") == cleaned:
                    return False
                entry["name"] = cleaned
                self.save(data)
                return True
        return False

    def rekey(self, project: str, old_session_id: str, new_session_id: str) -> dict[str, Any] | None:
        """Replace a provisional ``old_session_id`` with the backend's real ``new_session_id``."""
        if not old_session_id or not new_session_id or old_session_id == new_session_id:
            return None
        data = self.load()
        folder = normalize(project)
        entries = data.get(folder)
        if not entries:
            return None
        old_entry = next((e for e in entries if e["session_id"] == old_session_id), None)
        if old_entry is None:
            return None
        existing = next((e for e in entries if e["session_id"] == new_session_id), None)
        if existing is not None:
            existing.update({
                "last_used": max(float(existing.get("last_used") or 0.0), float(old_entry.get("last_used") or 0.0)),
                "runs": int(existing.get("runs") or 0) + int(old_entry.get("runs") or 1),
                "running": bool(old_entry.get("running", True)),
                "ended": 0.0 if old_entry.get("running") else existing.get("ended", 0.0),
                "hidden": False,
            })
            if old_entry.get("agent"):
                existing["agent"] = old_entry["agent"]
            entries.remove(old_entry)
            result = dict(existing)
        else:
            old_entry["session_id"] = new_session_id
            result = dict(old_entry)
        entries.sort(key=lambda e: float(e.get("last_used") or e.get("started") or 0.0))
        del entries[:-MAX_PER_PROJECT]
        self.save(data)
        return result

    def recap(self, session_id: str, text: str) -> None:
        found = self.find(session_id)
        if found is not None and text:
            self.update(found[0], session_id, recap=str(text))

    def forget(self, project: str, session_id: str) -> bool:
        """Take a session off the list (its transcript stays): it is kept as hidden, so the copy in
        Claude Code's transcripts doesn't bring it back."""
        known = next((e for e in self.entries(project) if e["session_id"] == session_id), None)
        if known is not None and known.get("hidden"):
            return False
        self.update(project, session_id, hidden=True, recap="", last_used=(known or {}).get("last_used") or 0.0)
        return True

    def stop_all(self) -> None:
        """Nothing is running any more (pixelRef starts up, or the panel shuts down)."""
        data = self.load()
        changed = False
        for entries in data.values():
            for entry in entries:
                if entry.get("running"):
                    entry["running"] = False
                    changed = True
        if changed:
            self.save(data)

    # ---- Listing ---------------------------------------------------------------------------------

    def sessions(self, project: str, outside: bool = True, backend_id: str | None = None) -> list[dict[str, Any]]:
        """This folder's sessions, newest first: the ones pixelRef started (``source`` "pixelref")
        and, with ``outside``, sessions of the same folder discovered from registered agent
        backends (such as Claude Code). Each has a ``title`` and, when its transcript is there,
        ``transcript``."""
        from .backends import get_backend, list_backends

        folder = normalize(project)
        found: dict[str, dict[str, Any]] = {}
        hidden = set()
        for entry in self.entries(folder):
            if entry.get("hidden"):
                hidden.add(entry["session_id"])
                continue
            if backend_id and entry.get("agent", "claude") != backend_id:
                continue
            found[entry["session_id"]] = {**entry, "source": "pixelref"}
        backends = [get_backend(backend_id)] if backend_id else list_backends()
        for backend in backends:
            if backend.discover_sessions is None:
                continue
            for discovered in backend.discover_sessions(folder):
                session_id = str(discovered.get("session_id") or "")
                if not session_id or session_id in hidden:
                    continue
                entry = found.get(session_id)
                if entry is None:
                    if not outside:
                        continue
                    entry = found[session_id] = dict(discovered)
                elif discovered.get("transcript") and not entry.get("transcript"):
                    entry["transcript"] = discovered["transcript"]
        for entry in found.values():
            backend = get_backend(entry.get("agent"))
            path = entry.get("transcript") or ""
            if not path and backend.find_transcript is not None:
                located = backend.find_transcript(folder, entry["session_id"])
                path = located.as_posix() if located is not None else ""
            if path:
                entry["transcript"] = str(path)
                head = backend.read_transcript_head(Path(path)) if backend.read_transcript_head else {}
                entry.setdefault("started", head.get("started") or 0.0)
                entry["title"] = head.get("title") or entry.get("name") or ""
            else:
                entry["title"] = entry.get("name") or ""
            entry["title"] = entry["title"] or entry["session_id"][:8]
        return sorted(found.values(), key=lambda e: float(e.get("last_used") or e.get("started") or 0.0),
                      reverse=True)


# ---- Transcripts -------------------------------------------------------------------------------


def normalize(project: str) -> str:
    text = str(project or "").strip()
    if not text:
        return ""
    try:
        return Path(text).expanduser().resolve().as_posix()
    except OSError:
        return Path(text).as_posix()


def clean(text: str) -> str:
    """A message without Claude Code's wrappers (slash commands, reminders)."""
    return WRAPPERS.sub("", text).strip()


def message_parts(entry: dict[str, Any]) -> list[tuple[str, str]]:
    """(role, text) of one transcript line: "user", "assistant" or "tool" (a tool the agent used)."""
    if entry.get("isSidechain") or entry.get("isMeta"):
        return []
    kind = entry.get("type")
    message = entry.get("message") if isinstance(entry.get("message"), dict) else {}
    content = message.get("content")
    if kind == "user":
        if isinstance(content, str):
            text = clean(content)
            return [("user", text)] if text else []
        parts = []
        for block in content if isinstance(content, list) else []:
            if isinstance(block, dict) and block.get("type") == "text":
                text = clean(str(block.get("text") or ""))
                if text:
                    parts.append(("user", text))
        return parts
    if kind == "assistant":
        parts = []
        for block in content if isinstance(content, list) else []:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "text" and str(block.get("text") or "").strip():
                parts.append(("assistant", str(block["text"]).strip()))
            elif block.get("type") == "tool_use":
                parts.append(("tool", tool_line(str(block.get("name") or "tool"), block.get("input"))))
        return parts
    return []


def tool_line(name: str, data: Any) -> str:
    data = data if isinstance(data, dict) else {}
    for key in ("file_path", "path", "pattern", "command", "url", "query", "description"):
        if data.get(key):
            return f"{name}: {str(data[key]).splitlines()[0][:120]}"
    return name


def stamp(entry: dict[str, Any]) -> float:
    from datetime import datetime

    text = str(entry.get("timestamp") or "")
    if not text:
        return 0.0
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def transcript_head(path: Path) -> dict[str, Any]:
    """A title and start time from the head of a transcript (cheap: for listing)."""
    title, started, summary = "", 0.0, ""
    try:
        with path.open("rb") as handle:
            data = handle.read(SCAN_BYTES)
    except OSError:
        return {}
    for line in data.splitlines():
        try:
            entry = json.loads(line)
        except (json.JSONDecodeError, UnicodeDecodeError):
            continue
        if not isinstance(entry, dict):
            continue
        if entry.get("type") == "summary" and entry.get("summary") and not summary:
            summary = str(entry["summary"])
        if not started:
            started = stamp(entry)
        if not title:
            for role, text in message_parts(entry):
                if role == "user":
                    title = text
                    break
        if title and started and summary:
            break
    chosen = " ".join((summary or title).split())
    return {"title": chosen[:TITLE_CHARS] + ("…" if len(chosen) > TITLE_CHARS else ""), "started": started}


def read_transcript(path: str | Path, limit: int = MAX_MESSAGES) -> dict[str, Any]:
    """A session read back: ``{"title", "messages": [{"role", "text", "time"}], "count", "more"}``
    (the latest ``limit`` messages; ``more``: how many earlier ones were left out)."""
    messages: list[dict[str, Any]] = []
    summary = ""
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
            if entry.get("type") == "summary" and entry.get("summary"):
                summary = str(entry["summary"])
                continue
            when = stamp(entry)
            for role, text in message_parts(entry):
                if len(text) > MAX_TEXT:
                    text = text[:MAX_TEXT] + "…"
                messages.append({"role": role, "text": text, "time": when})
    first_user = next((m["text"] for m in messages if m["role"] == "user"), "")
    title = " ".join((summary or first_user).split())[:TITLE_CHARS]
    more = max(0, len(messages) - limit)
    return {"title": title, "messages": messages[more:], "count": len(messages), "more": more}


def read_session_transcript(entry: dict[str, Any], limit: int = MAX_MESSAGES) -> dict[str, Any] | None:
    """Read the transcript for a session history entry using its backend's parser."""
    path = entry.get("transcript")
    if not path:
        return None
    from .backends import get_backend

    backend = get_backend(entry.get("agent"))
    if backend.read_transcript is not None:
        return backend.read_transcript(path, limit)
    return read_transcript(path, limit=limit)
