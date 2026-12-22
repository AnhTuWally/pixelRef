"""What is really in a conversation, read from Claude Code's own transcript (``<session>.jsonl``).

The hooks only see the tools their matcher names, and their sizes are guesses. The transcript has
everything: every tool the agent called (Bash, MCP tools, subagents included) with what came back,
the token use the API reported after each reply, and each compaction. :class:`Ledger` reads it
incrementally (only the lines added since the last :meth:`Ledger.sync`) and returns *events*:

* ``{"kind": "call", "id", "name", "input", "result_chars", "input_chars", "is_error", "time",
  "logged", "cwd", "meta", "agent"}``: a tool call whose result arrived (``time``: when it was made,
  ``logged``: when its result was written). ``meta`` is a trimmed copy of Claude
  Code's structured result (an edit's ``structuredPatch``, a subagent's ``agentId`` and status…).
  ``agent`` is the id of the Agent call it ran under (a subagent's own call) or "".
* ``{"kind": "agent_start", "id", "input", "time"}``: the agent started a subagent (its result comes
  later as a call).
* ``{"kind": "compact", "pre", "post", "trigger", "time"}``: the conversation was compacted.

It also keeps, for the main conversation, the latest ``usage`` the API reported (so the real total in
the context window) and a rough split of what fills it (:data:`CATEGORIES`), counted as characters / 4
since the last compaction; :meth:`Ledger.breakdown` scales that split to the real total.

Subagents write their own transcripts (``<session>/subagents/agent-<id>.jsonl``); those are read too,
and matched to the Agent call that started them by their first prompt. Their calls never count
towards the main conversation: only the subagent's final answer does.

Plain Python, no Qt: tested on its own.
"""

from __future__ import annotations

import difflib
import json
import re
import shlex
from pathlib import Path
from typing import Any

CATEGORIES = ("chat", "added", "read", "edits", "agents", "board", "tools")
CATEGORY_LABELS = {"system": "System, tools & memory", "chat": "Messages", "added": "You added",
                   "read": "Agent read", "edits": "Agent changed", "agents": "Subagents",
                   "board": "pixelRef board", "tools": "Other tools"}
READ_TOOLS = ("Read", "Grep", "Glob", "WebFetch", "WebSearch", "NotebookRead", "LS")
EDIT_TOOLS = ("Edit", "Write", "MultiEdit", "NotebookEdit")
AGENT_TOOLS = ("Agent", "Task")
BOARD_PREFIX = "mcp__pixelref-board__"
MAX_LINE = 8 * 1024 * 1024   # longer transcript lines are skipped
MAX_READ = 32 * 1024 * 1024  # read at most this much per sync (the rest next time)
META_PATCH_LINES = 400       # lines of an edit's patch kept
PROMPT_KEY = 200             # characters of a subagent's prompt used to match it to its Agent call


def tokens(chars: int) -> int:
    return (max(0, int(chars)) + 3) // 4


def text_size(content: Any) -> int:
    """Characters of a message or tool result's content (text blocks, or JSON of anything else;
    an image counts as about 1,600 tokens)."""
    if content is None:
        return 0
    if isinstance(content, str):
        return len(content)
    if isinstance(content, list):
        total = 0
        for block in content:
            if isinstance(block, dict):
                if block.get("type") == "text":
                    total += len(str(block.get("text") or ""))
                elif block.get("type") == "image":
                    total += 6_400
                else:
                    total += len(json.dumps(block, ensure_ascii=False))
            else:
                total += len(str(block))
        return total
    return len(json.dumps(content, ensure_ascii=False))


def category(name: str, tool_input: dict[str, Any] | None = None) -> str:
    """Which part of the context a tool's call and result fill."""
    if name in READ_TOOLS:
        return "read"
    if name in EDIT_TOOLS:
        return "edits"
    if name in AGENT_TOOLS:
        return "agents"
    if name.startswith(BOARD_PREFIX):
        return "added" if name == BOARD_PREFIX + "context_get" else "board"
    if name.startswith("mcp__"):
        return "read"  # other MCP servers: mostly what the agent looks up (notes, documents, pages)
    if name == "Bash":
        return "read" if bash_reads(str((tool_input or {}).get("command") or ""), "") else "tools"
    return "tools"


# ---- Shell commands that read files --------------------------------------------------------------

FILE_READERS = ("cat", "bat", "batcat", "less", "more", "nl", "head", "tail")
SEARCHERS = ("grep", "egrep", "fgrep", "rg", "ag", "ack", "git-grep")
SKIP_PREFIX = ("sudo", "time", "command", "nice", "env", "xargs")
SEPARATORS = ("&&", "||", ";", "|", "&", "\n", ";;", "|&")


HEREDOC = re.compile(r"<<-?\s*(['\"]?)(\w+)\1")


def strip_heredocs(command: str) -> str:
    """The command without the bodies of its here-documents (``<<'EOF' … EOF``)."""
    lines = command.split("\n")
    out: list[str] = []
    ending: list[str] = []
    for line in lines:
        if ending:
            if line.strip() == ending[0]:
                ending.pop(0)
            continue
        out.append(line)
        ending = [m.group(2) for m in HEREDOC.finditer(line)]
    return "\n".join(out)


def _segments(command: str) -> list[tuple[list[str], bool]]:
    """(words, piped) per simple command: ``piped`` when it reads the previous command's output."""
    command = strip_heredocs(command).replace("\n", " ; ")
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=";&|")
        lexer.whitespace_split = True
        lexer.commenters = ""
        words = list(lexer)
    except ValueError:
        return []
    found: list[tuple[list[str], bool]] = []
    current: list[str] = []
    piped = False
    for word in words:
        if word in SEPARATORS or set(word) <= set(";&|"):
            if current:
                found.append((current, piped))
            current = []
            piped = word in ("|", "|&")
            continue
        current.append(word)
    if current:
        found.append((current, piped))
    return found


def _sed_ranges(script: str) -> list[tuple[int, int | None]]:
    """``"1,80p;200,250p"`` -> [(1, 80), (200, 250)]; ``"5p"`` -> [(5, 5)]; ``"10,$p"`` -> [(10, None)]."""
    ranges = []
    for part in script.replace("\n", ";").split(";"):
        part = part.strip()
        if not part.endswith("p"):
            continue
        body = part[:-1].strip()
        start, _sep, end = body.partition(",")
        try:
            first = int(start)
        except ValueError:
            continue
        if not end:
            ranges.append((first, first))
        elif end.strip() == "$":
            ranges.append((first, None))
        else:
            try:
                ranges.append((first, int(end)))
            except ValueError:
                continue
    return ranges


def _resolve(word: str, cwd: str) -> Path | None:
    if not word or word.startswith("-") or any(ch in word for ch in "*?$`<>"):
        return None
    path = Path(word).expanduser()
    if not path.is_absolute():
        if not cwd:
            return None
        path = Path(cwd) / path
    return path


def bash_reads(command: str, cwd: str) -> list[tuple[str, dict[str, Any]]]:
    """What a shell command reads, as the reading tools would have: ("Read", {file_path, offset,
    limit}) for ``cat``, ``head``, ``tail``, ``sed -n 'A,Bp'``…; ("Grep", {pattern, path}) for
    ``grep`` / ``rg`` over files; ("Glob", {pattern, path}) for ``find``. With an empty ``cwd`` only
    whether it reads is answered (files aren't checked)."""
    reads: list[tuple[str, dict[str, Any]]] = []
    check = bool(cwd)
    for words, piped in _segments(command):
        while words and ("=" in words[0] and not words[0].startswith("=")):
            words = words[1:]  # FOO=bar cmd
        while words and words[0] in SKIP_PREFIX:
            words = words[1:]
        if not words:
            continue
        program, args = Path(words[0]).name, words[1:]
        if program == "cd":
            if args and check:
                target = _resolve(args[0], cwd)
                if target is not None:
                    cwd = target.as_posix()
            continue
        if program == "git" and args[:1] == ["grep"]:
            program, args = "git-grep", args[1:]

        def exists(word: str) -> Path | None:
            path = _resolve(word, cwd) if check else Path(word)
            if path is None:
                return None
            return path if (not check or path.is_file()) else None

        if program in FILE_READERS and not piped:
            limit: int | None = None
            files = []
            skip = False
            for index, word in enumerate(args):
                if skip:
                    skip = False
                    continue
                if word in ("-n", "--lines") and index + 1 < len(args):
                    try:
                        limit = abs(int(args[index + 1].lstrip("+-")))
                    except ValueError:
                        pass
                    skip = True
                    continue
                if word.startswith("-"):
                    if word[1:].isdigit():
                        limit = int(word[1:])
                    continue
                path = exists(word)
                if path is not None:
                    files.append(path)
            for path in files:
                entry: dict[str, Any] = {"file_path": path.as_posix()}
                if program == "head" and limit:
                    entry.update(offset=1, limit=limit)
                elif program == "tail":
                    entry["tail"] = limit or 10
                reads.append(("Read", entry))
        elif program == "sed" and not piped:
            script, files, quiet = "", [], False
            skip = False
            for index, word in enumerate(args):
                if skip:
                    skip = False
                    continue
                if word in ("-n", "--quiet", "--silent"):
                    quiet = True
                elif word in ("-e", "--expression") and index + 1 < len(args):
                    script += ";" + args[index + 1]
                    skip = True
                elif word.startswith("-n") and len(word) > 2:
                    quiet, script = True, script + ";" + word[2:]
                elif word.startswith("-"):
                    continue
                elif not script.strip(";"):
                    script = word
                else:
                    path = exists(word)
                    if path is not None:
                        files.append(path)
            if not quiet:
                continue
            for path in files:
                for start, end in _sed_ranges(script) or [(1, None)]:
                    entry = {"file_path": path.as_posix(), "offset": start}
                    if end is not None:
                        entry["limit"] = max(1, end - start + 1)
                    reads.append(("Read", entry))
        elif program in SEARCHERS:
            pattern, paths = None, []
            skip = False
            for index, word in enumerate(args):
                if skip:
                    skip = False
                    continue
                if word in ("-e", "--regexp") and index + 1 < len(args):
                    pattern = args[index + 1]
                    skip = True
                    continue
                if word in ("-m", "-A", "-B", "-C", "--max-count", "-g", "--glob", "-t", "--type", "--include",
                            "--exclude", "-f") and index + 1 < len(args):
                    skip = True
                    continue
                if word.startswith("-"):
                    continue
                if pattern is None:
                    pattern = word
                else:
                    path = _resolve(word, cwd) if check else Path(word)
                    if path is not None:
                        paths.append(path)
            if pattern is None or (piped and not paths):
                continue  # filtering another command's output: not a search of the project
            entry = {"pattern": pattern}
            if paths:
                entry["path"] = paths[0].as_posix()
            elif cwd and check:
                entry["path"] = Path(cwd).as_posix()
            reads.append(("Grep", entry))
        elif program in ("find", "fd") and not piped:
            where = next((w for w in args if not w.startswith("-")), ".")
            pattern = ""
            for index, word in enumerate(args):
                if word in ("-name", "-iname", "-path") and index + 1 < len(args):
                    pattern = args[index + 1]
            path = _resolve(where, cwd) if check else Path(where)
            entry = {"pattern": pattern or "*"}
            if path is not None:
                entry["path"] = path.as_posix()
            reads.append(("Glob", entry))
    return reads


# ---- The ledger ---------------------------------------------------------------------------------


def trimmed_meta(name: str, result: Any) -> dict[str, Any]:
    """The parts of Claude Code's structured result (``toolUseResult``) worth keeping."""
    if not isinstance(result, dict):
        return {}
    meta: dict[str, Any] = {}
    if name in EDIT_TOOLS:
        for key in ("filePath", "type", "oldString", "newString", "replaceAll"):
            if key in result:
                value = result[key]
                meta[key] = value[:20_000] if isinstance(value, str) else value
        patch = result.get("structuredPatch")
        if isinstance(patch, list):
            kept, used = [], 0
            for hunk in patch:
                if not isinstance(hunk, dict):
                    continue
                lines = [str(line) for line in hunk.get("lines") or []][:max(0, META_PATCH_LINES - used)]
                used += len(lines)
                kept.append({k: hunk.get(k) for k in ("oldStart", "oldLines", "newStart", "newLines")} | {"lines": lines})
                if used >= META_PATCH_LINES:
                    break
            meta["structuredPatch"] = kept
        if result.get("type") == "create" and isinstance(result.get("content"), str):
            meta["content"] = result["content"][:20_000]
    elif name in AGENT_TOOLS:
        for key in ("agentId", "status", "description", "totalTokens", "totalToolUseCount", "isAsync"):
            if key in result:
                meta[key] = result[key]
    return meta


class Ledger:
    """One conversation's transcript, read incrementally (see the module docstring)."""

    def __init__(self, path: str | Path | None = None) -> None:
        self.path: Path | None = Path(path) if path else None
        self.offsets: dict[str, int] = {}               # transcript path -> bytes read
        self.pending: dict[str, dict[str, Any]] = {}    # tool_use id -> {name, input, time, cwd, agent}
        self.prompts: dict[str, str] = {}               # an Agent call's prompt (start) -> its tool_use id
        self.agents: dict[str, str] = {}                # subagent id -> the Agent call's tool_use id
        self.usage: dict[str, int] = {}                 # the latest main-conversation usage
        self.model: str = ""                            # the latest model reported in the transcript
        self.first_prompt: str = ""                     # short title from the first user prompt
        self.total_output_tokens = 0                    # cumulative output tokens across replies
        self.turns = 0                                  # model replies with reported usage
        self.totals: dict[str, int] = {c: 0 for c in CATEGORIES}  # characters since the last compaction
        self.baseline: int | None = None                # tokens in the window before the first reply's input
        self.first_baseline: int | None = None          # the same for the conversation's first reply (a fresh start)
        self.compactions: list[dict[str, Any]] = []
        self.calls = 0
        self.cache: dict[str, Any] = {}                 # the latest reply's prompt caching (see cache_info)
        self.cache_totals = {"read": 0, "written": 0, "uncached": 0}  # over the whole conversation
        self.cache_ttl = 0                              # seconds the cache lives (from the latest write)

    # ---- Reading -------------------------------------------------------------------------------

    def sync(self, path: str | Path | None = None) -> list[dict[str, Any]]:
        """The events since the last sync (main transcript first, then its subagents')."""
        if path:
            self.path = Path(path)
        if self.path is None:
            return []
        events = self._read(self.path, agent="")
        folder = self.path.with_suffix("") / "subagents"
        if folder.is_dir():
            for sub in sorted(folder.glob("agent-*.jsonl")):
                events += self._read(sub, agent=sub.stem[len("agent-"):])
        return events

    def _read(self, path: Path, agent: str) -> list[dict[str, Any]]:
        key = path.as_posix()
        start = self.offsets.get(key, 0)
        try:
            size = path.stat().st_size
            if size < start:  # the file was replaced: read it again
                start = 0
            if size == start:
                return []
            with path.open("rb") as handle:
                handle.seek(start)
                data = handle.read(min(size - start, MAX_READ))
        except OSError:
            return []
        end = data.rfind(b"\n")
        if end < 0:
            return []  # no complete line yet
        self.offsets[key] = start + end + 1
        events: list[dict[str, Any]] = []
        for raw in data[:end].split(b"\n"):
            if not raw.strip() or len(raw) > MAX_LINE:
                continue
            try:
                entry = json.loads(raw)
            except (json.JSONDecodeError, UnicodeDecodeError):
                continue
            if isinstance(entry, dict):
                events += self._entry(entry, agent)
        return events

    def _entry(self, entry: dict[str, Any], agent: str) -> list[dict[str, Any]]:
        kind = entry.get("type")
        side = bool(agent) or bool(entry.get("isSidechain"))
        if agent and agent not in self.agents and kind == "user":
            self._match_agent(agent, entry)
        parent = self.agents.get(agent, "") if agent else ("sidechain" if entry.get("isSidechain") else "")
        when = stamp(entry)
        if kind == "system" and entry.get("subtype") == "compact_boundary" and not side:
            meta = entry.get("compactMetadata") if isinstance(entry.get("compactMetadata"), dict) else {}
            event = {"kind": "compact", "pre": int(meta.get("preTokens") or 0),
                     "post": int(meta.get("postTokens") or 0), "trigger": str(meta.get("trigger") or ""),
                     "time": when}
            self.compactions.append(event)
            self.totals = {c: 0 for c in CATEGORIES}
            self.baseline = None
            return [event]
        if kind == "PLANNER_RESPONSE":
            return self._agy_planner_entry(entry, when, side, parent)
        if kind == "USER_INPUT":
            if not side:
                raw = str(entry.get("content") or "")
                self.totals["chat"] += len(raw)
                if not self.first_prompt:
                    self.first_prompt = _clean_prompt_title(raw)
            return []
        if kind == "attachment" and not side:
            attachment = entry.get("attachment") if isinstance(entry.get("attachment"), dict) else {}
            if attachment.get("type") == "hook_success" and "pixelref" in str(attachment.get("stdout") or "").lower():
                self.totals["board"] += len(str(attachment.get("stdout") or ""))
            return []
        message = entry.get("message") if isinstance(entry.get("message"), dict) else {}
        content = message.get("content")
        events: list[dict[str, Any]] = []
        if kind == "assistant":
            usage = message.get("usage") if isinstance(message.get("usage"), dict) else None
            if usage and not side:
                self.usage = {k: int(usage.get(k) or 0) for k in (
                    "input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens")}
                self.total_output_tokens += self.usage["output_tokens"]
                self.turns += 1
                self.note_cache(usage, when)
                if self.baseline is None:
                    self.baseline = max(0, self.total() - tokens(self.totals["chat"]))
                    if self.first_baseline is None:
                        self.first_baseline = self.baseline
            for block in content if isinstance(content, list) else []:
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "text" and not side:
                    self.totals["chat"] += len(str(block.get("text") or ""))
                elif block.get("type") == "tool_use":
                    name = str(block.get("name") or "")
                    tool_input = block.get("input") if isinstance(block.get("input"), dict) else {}
                    use_id = str(block.get("id") or "")
                    self.pending[use_id] = {"name": name, "input": tool_input, "time": when,
                                            "cwd": str(entry.get("cwd") or ""), "agent": parent,
                                            "input_chars": len(json.dumps(tool_input, ensure_ascii=False))}
                    if name in AGENT_TOOLS:
                        prompt = str(tool_input.get("prompt") or "")[:PROMPT_KEY]
                        if prompt:
                            self.prompts[prompt] = use_id
                        events.append({"kind": "agent_start", "id": use_id, "input": tool_input, "time": when,
                                       "agent": parent})
        elif kind == "user":
            if isinstance(content, str):
                if not side and not entry.get("isMeta"):
                    self.totals["chat"] += len(content)
                    if not self.first_prompt:
                        self.first_prompt = _clean_prompt_title(content)
                return events
            for block in content if isinstance(content, list) else []:
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "text" and not side and not entry.get("isMeta"):
                    self.totals["chat"] += len(str(block.get("text") or ""))
                elif block.get("type") == "tool_result":
                    use_id = str(block.get("tool_use_id") or "")
                    started = self.pending.pop(use_id, None)
                    if started is None:
                        continue
                    chars = text_size(block.get("content"))
                    name = started["name"]
                    meta = trimmed_meta(name, entry.get("toolUseResult"))
                    if name in AGENT_TOOLS and meta.get("agentId"):
                        self.agents[str(meta["agentId"])] = use_id
                    if not side:
                        self.totals[category(name, started["input"])] += chars + started["input_chars"]
                        self.calls += 1
                    events.append({"kind": "call", "id": use_id, "name": name, "input": started["input"],
                                   "result_chars": chars, "input_chars": started["input_chars"],
                                   "is_error": bool(block.get("is_error")), "time": started["time"] or when,
                                   "logged": when or started["time"],
                                   "cwd": started["cwd"], "meta": meta, "agent": started["agent"]})
        return events

    def _agy_planner_entry(self, entry: dict[str, Any], when: float, side: bool, parent: str) -> list[dict[str, Any]]:
        """Antigravity CLI ``PLANNER_RESPONSE`` transcript entry: token usage, cache hits, model,
        and tool calls (mapped to standard ledger events)."""
        events: list[dict[str, Any]] = []
        if not side:
            inp = int(entry.get("input_tokens") or 0)
            cache_read = int(entry.get("cache_read_tokens") or 0)
            out = int(entry.get("output_tokens") or 0)
            if inp or cache_read or out:
                usage = {
                    "input_tokens": inp,
                    "cache_creation_input_tokens": 0,
                    "cache_read_input_tokens": cache_read,
                    "output_tokens": out,
                }
                self.usage = usage
                self.total_output_tokens += out
                self.turns += 1
                self.note_cache(usage, when)
                if self.baseline is None:
                    self.baseline = max(0, self.total() - tokens(self.totals["chat"]))
                    if self.first_baseline is None:
                        self.first_baseline = self.baseline
            if entry.get("model"):
                self.model = str(entry["model"])
            self.totals["chat"] += len(str(entry.get("response") or "")) + len(str(entry.get("thinking") or ""))
        step = entry.get("step_index") or 0
        for idx, call in enumerate(entry.get("tool_calls") or ()):
            if not isinstance(call, dict):
                continue
            norm_name, norm_input, norm_meta = _agy_normalize_tool(call)
            if not norm_name:
                continue
            input_chars = len(json.dumps(norm_input, ensure_ascii=False))
            if not side:
                self.totals[category(norm_name, norm_input)] += input_chars
                self.calls += 1
            events.append({
                "kind": "call",
                "id": str(call.get("id") or f"agy-{step}-{idx}"),
                "name": norm_name,
                "input": norm_input,
                "result_chars": 0,
                "input_chars": input_chars,
                "is_error": False,
                "time": when,
                "logged": when,
                "cwd": "",
                "meta": norm_meta,
                "agent": parent,
            })
        return events

    def note_cache(self, usage: dict[str, Any], when: float) -> None:
        """The prompt caching of a reply: what was read from the cache, written to it, or neither, and
        how long the cache lives (a 1-hour or 5-minute write; a reply that only reads keeps the last)."""
        read = int(usage.get("cache_read_input_tokens") or 0)
        written = int(usage.get("cache_creation_input_tokens") or 0)
        uncached = int(usage.get("input_tokens") or 0)
        detail = usage.get("cache_creation") if isinstance(usage.get("cache_creation"), dict) else {}
        if int(detail.get("ephemeral_1h_input_tokens") or 0) > 0:
            self.cache_ttl = 3600
        elif int(detail.get("ephemeral_5m_input_tokens") or 0) > 0 or (written and not self.cache_ttl):
            self.cache_ttl = 300
        self.cache = {"read": read, "written": written, "uncached": uncached, "time": when}
        for key, value in (("read", read), ("written", written), ("uncached", uncached)):
            self.cache_totals[key] += value

    def cache_info(self) -> dict[str, Any] | None:
        """The latest reply's caching: tokens ``read`` / ``written`` / ``uncached``, ``hit`` (the share
        read from the cache), ``ttl`` and ``expires`` (when the cache goes cold if nothing is sent: an
        estimate, each request resets the server's timer), and the conversation's ``totals``."""
        if not self.cache:
            return None
        cache = self.cache
        prompt = cache["read"] + cache["written"] + cache["uncached"]
        ttl = self.cache_ttl or 300
        info: dict[str, Any] = {"read": cache["read"], "written": cache["written"], "uncached": cache["uncached"],
                                "hit": cache["read"] / prompt if prompt else 0.0, "ttl": ttl,
                                "totals": dict(self.cache_totals)}
        if cache.get("time"):
            info["last"] = float(cache["time"])
            info["expires"] = float(cache["time"]) + ttl
        return info

    def _match_agent(self, agent: str, entry: dict[str, Any]) -> None:
        """A subagent's first prompt names the Agent call that started it."""
        message = entry.get("message") if isinstance(entry.get("message"), dict) else {}
        content = message.get("content")
        if isinstance(content, list):
            content = "".join(str(b.get("text") or "") for b in content if isinstance(b, dict))
        prompt = str(content or "")[:PROMPT_KEY]
        if prompt in self.prompts:
            self.agents[agent] = self.prompts[prompt]

    # ---- What fills the window -------------------------------------------------------------------

    def total(self) -> int:
        """Tokens in the context window at the latest reply (what the API reported)."""
        usage = self.usage
        return int(usage.get("input_tokens", 0) + usage.get("cache_creation_input_tokens", 0)
                   + usage.get("cache_read_input_tokens", 0))

    def scale(self) -> float:
        """How much the estimates (characters / 4) are scaled to add up to what the API reported."""
        total = self.total()
        counted = sum(tokens(v) for v in self.totals.values())
        if not total or not counted:
            return 1.0
        floor = min(self.baseline if self.baseline is not None else total, total)
        return max(0.0, (total - floor) / counted)

    def breakdown(self) -> dict[str, int]:
        """Tokens per category (:data:`CATEGORIES` and "system", the rest: the system prompt, tool
        definitions, memory, a compaction's summary: what the window held at the first reply), adding
        up to :meth:`total`. The estimates (characters / 4) share out what grew since then."""
        total = self.total()
        estimates = {c: tokens(v) for c, v in self.totals.items()}
        if not total:
            return {"system": 0, **estimates}
        floor = min(self.baseline if self.baseline is not None else total, total)
        room = total - floor
        counted = sum(estimates.values())
        if counted:  # the estimates share out what grew since the first reply (chars / 4 is only rough)
            scale = room / counted
            estimates = {c: int(v * scale) for c, v in estimates.items()}
        return {"system": total - sum(estimates.values()), **estimates}


_USER_REQ_RE = re.compile(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", re.DOTALL)
_META_TAG_RE = re.compile(r"<(ADDITIONAL_METADATA|USER_SETTINGS_CHANGE|system-reminder)>.*?</\1>", re.DOTALL)


def _clean_prompt_title(raw: str, limit: int = 56) -> str:
    """Short human-readable session title from the first user prompt."""
    text = str(raw or "")
    match = _USER_REQ_RE.search(text)
    if match:
        text = match.group(1)
    else:
        text = _META_TAG_RE.sub("", text)
    line = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")
    line = re.sub(r"\s+", " ", line).strip()
    if len(line) <= limit:
        return line
    cut = line[:limit].rsplit(" ", 1)[0].rstrip(" ,;:-")
    return (cut or line[:limit]) + "…"


def _patch_hunks(pairs: list[tuple[str, str]]) -> list[dict[str, Any]]:
    """Build ``structuredPatch`` hunks from (old_text, new_text) pairs for diff cards & line counts."""
    hunks: list[dict[str, Any]] = []
    for old, new in pairs:
        old_lines = old.splitlines()
        new_lines = new.splitlines()
        diff = list(difflib.unified_diff(old_lines, new_lines, lineterm="", n=2))
        body = [line for line in diff[2:] if not line.startswith("@@")]
        if not body:
            continue
        hunks.append({
            "oldStart": 1,
            "oldLines": len(old_lines),
            "newStart": 1,
            "newLines": len(new_lines),
            "lines": body[:META_PATCH_LINES],
        })
    return hunks


def _agy_str(value: Any, *, strip: bool = True) -> str:
    """Decode a string argument that may be JSON-quoted in Antigravity's compact transcript."""
    raw = str(value or "")
    text = raw.strip() if strip else raw
    if len(text) >= 2 and text.startswith('"') and text.endswith('"'):
        try:
            decoded = json.loads(text)
            if isinstance(decoded, str):
                return decoded.strip() if strip else decoded
        except json.JSONDecodeError:
            pass
        return text.strip('"')
    return text


def _agy_normalize_tool(call: dict[str, Any]) -> tuple[str, dict[str, Any], dict[str, Any]]:
    """Map an Antigravity tool call to (standard_tool_name, tool_input, meta)."""
    name = str(call.get("name") or "").strip()
    args = call.get("args") if isinstance(call.get("args"), dict) else {}
    if name == "read_file":
        path = _agy_str(args.get("Path"))
        inp: dict[str, Any] = {"file_path": path}
        start, end = args.get("StartLine"), args.get("EndLine")
        if isinstance(start, int) and start > 0:
            inp["offset"] = start
            if isinstance(end, int) and end >= start:
                inp["limit"] = end - start + 1
        return "Read", inp, {}
    if name == "edit_file":
        path = _agy_str(args.get("Path"))
        edits = args.get("Edits") if isinstance(args.get("Edits"), list) else []
        if edits:
            pairs = [(_agy_str(e.get("Target"), strip=False), _agy_str(e.get("Replacement"), strip=False))
                     for e in edits if isinstance(e, dict)]
            patch = _patch_hunks(pairs)
            meta = {"filePath": path, "structuredPatch": patch} if patch else {}
            return "MultiEdit", {"file_path": path, "edits": [
                {"old_string": o, "new_string": n} for o, n in pairs]}, meta
        old = _agy_str(args.get("Target"), strip=False)
        new = _agy_str(args.get("Replacement"), strip=False)
        patch = _patch_hunks([(old, new)]) if (old or new) else []
        meta = {"filePath": path, "structuredPatch": patch} if patch else {}
        return "Edit", {"file_path": path, "old_string": old, "new_string": new}, meta
    if name == "write_file":
        path = _agy_str(args.get("Path"))
        content = _agy_str(args.get("Content"), strip=False)
        return "Write", {"file_path": path, "content": content}, {"filePath": path, "type": "create"}
    if name == "update_steps":
        raw_steps = args.get("steps")
        if isinstance(raw_steps, str):
            try:
                raw_steps = json.loads(raw_steps)
            except json.JSONDecodeError:
                raw_steps = []
        if not isinstance(raw_steps, list):
            raw_steps = []
        todos = []
        for s in raw_steps:
            if not isinstance(s, dict):
                continue
            status = str(s.get("status") or "pending")
            mapped = "completed" if status == "done" else status
            todos.append({"content": str(s.get("title") or ""), "status": mapped})
        return "TodoWrite", {"todos": todos}, {}
    if name == "exit_plan_mode":
        return "ExitPlanMode", {"plan": _agy_str(args.get("plan"), strip=False)}, {}
    if name == "run_command":
        return "Bash", {"command": _agy_str(args.get("CommandLine"))}, {}
    if name == "search_web":
        return "WebSearch", {"query": _agy_str(args.get("query"))}, {}
    if name == "call_mcp_tool":
        server = _agy_str(args.get("ServerName")).replace("_", "-")
        tool = _agy_str(args.get("ToolName"))
        mcp_args = args.get("Arguments") if isinstance(args.get("Arguments"), dict) else {}
        return (f"mcp__{server}__{tool}" if server and tool else name), mcp_args, {}
    return name, dict(args), {}


def infer_context_window(model: str) -> int:
    """Best-effort context window size (in tokens) when a backend doesn't report it explicitly."""
    low = str(model or "").lower()
    if "gemini" in low:
        return 1_000_000
    if "claude" in low:
        return 200_000
    if "gpt-5" in low or "codex" in low:
        return 400_000
    return 200_000


def stamp(entry: dict[str, Any]) -> float:
    from datetime import datetime

    text = str(entry.get("timestamp") or entry.get("created_at") or "")
    if not text:
        return 0.0
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0
