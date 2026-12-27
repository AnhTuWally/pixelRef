"""Pluggable agent dispatch for Review Studio feedback.

Supports:
- Antigravity (`ConversationService` over Connect HTTP+JSON using `ANTIGRAVITY_LS_ADDRESS` & `ANTIGRAVITY_CSRF_TOKEN`)
- Claude Code (`claude -p - --permission-mode acceptEdits`, overridable via `PIXELREF_CLAUDE_ARGS`)
- Any custom CLI agent via `PIXELREF_AGENT_CMD` (supports `{episode}`, `{prompt_file}`, `{model}`, or stdin)
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable, Mapping

from . import ROOT


def split_command(text: str, windows: bool = os.name == "nt") -> list[str]:
    """A command line as its arguments. On Windows a backslash is part of a path, not an escape."""
    lexer = shlex.shlex(text, posix=True)
    lexer.whitespace_split = True
    lexer.commenters = ""
    if windows:
        lexer.escape = ""
    return list(lexer)


def detect_agent(env: Mapping[str, str] | None = None) -> dict[str, Any]:
    """Detect which coding-agent backend is available for dispatching Review Studio notes."""
    e = os.environ if env is None else env
    forced = (e.get("PIXELREF_AGENT_BACKEND") or "auto").strip().lower()

    has_cmd = bool((e.get("PIXELREF_AGENT_CMD") or "").strip())
    has_ag = bool((e.get("ANTIGRAVITY_LS_ADDRESS") or "").strip() and (e.get("ANTIGRAVITY_CSRF_TOKEN") or "").strip())
    has_claude = shutil.which("claude") is not None

    if forced == "none":
        return {"available": False, "backend": "none", "label": "Disabled"}
    if forced == "command":
        return {"available": has_cmd, "backend": "command", "label": "Custom Agent"}
    if forced == "antigravity":
        return {"available": has_ag, "backend": "antigravity", "label": "Antigravity"}
    if forced == "claude":
        return {"available": has_claude, "backend": "claude", "label": "Claude Code"}

    if has_cmd:
        return {"available": True, "backend": "command", "label": "Custom Agent"}
    if has_ag:
        return {"available": True, "backend": "antigravity", "label": "Antigravity"}
    if has_claude:
        return {"available": True, "backend": "claude", "label": "Claude Code"}
    return {"available": False, "backend": "none", "label": "No agent detected"}


def resolve_model(
    model: str = "auto",
    open_stages: set[str] | None = None,
    env: Mapping[str, str] | None = None,
) -> str:
    """Resolve ``auto`` / ``flash`` / ``pro`` / custom model tier for the open stages."""
    e = os.environ if env is None else env
    req = (model or "").strip() or (e.get("PIXELREF_ANTIGRAVITY_MODEL") or "auto").strip()
    if req.lower() == "auto":
        env_def = (e.get("PIXELREF_ANTIGRAVITY_MODEL") or "").strip()
        if env_def and env_def.lower() != "auto":
            return env_def
        stages = {s.lower() for s in (open_stages or set())}
        if not stages or "picture" in stages or "publish" in stages:
            return "pro"
        return "flash"
    return req


def _extract_beat_yaml(yaml_path: Path, beat_ids: set[str]) -> str:
    """Return the YAML blocks for only ``beat_ids`` so the agent skips scanning the whole file."""
    if not beat_ids or not yaml_path.exists():
        return ""
    lines = yaml_path.read_text(encoding="utf-8").splitlines()
    blocks: list[str] = []
    cur: list[str] = []
    cur_id: str | None = None
    for line in lines:
        m = re.match(r"^\s*-\s+id:\s*[\"']?([A-Za-z0-9_.-]+)[\"']?", line)
        if m:
            if cur_id in beat_ids and cur:
                blocks.append("\n".join(cur))
            cur_id = m.group(1)
            cur = [line]
        elif cur_id is not None:
            if line and not line.startswith(" ") and not line.startswith("#"):
                if cur_id in beat_ids and cur:
                    blocks.append("\n".join(cur))
                cur_id = None
                cur = []
            else:
                cur.append(line)
    if cur_id in beat_ids and cur:
        blocks.append("\n".join(cur))
    return "\n\n".join(blocks)


def _find_board_builder_line(ep_id: str) -> int | None:
    bb = ROOT / "tools" / "tutorials" / "board_builder.py"
    if not bb.exists():
        return None
    target = f"def _build_{ep_id}("
    for i, line in enumerate(bb.read_text(encoding="utf-8").splitlines(), 1):
        if target in line:
            return i
    return None


def build_agent_prompt(
    ep_id: str,
    report: str,
    *,
    ep: Any | None = None,
    open_beat_ids: set[str] | None = None,
) -> str:
    """Wrap ``open_notes_report(ep_id)`` with a compact Episode Context Pack and instructions."""
    ctx_lines: list[str] = []
    if ep is not None:
        ep_dir = ep.path.parent
        rel_yaml = ep.path.relative_to(ROOT) if ep.path.is_relative_to(ROOT) else ep.path
        script_p = ep_dir / "script.md"
        rel_script = script_p.relative_to(ROOT) if script_p.is_relative_to(ROOT) else script_p
        ctx_lines.append("Episode Context Pack:")
        ctx_lines.append(f"- Episode YAML: `{rel_yaml}` (board: `{ep.board or 'none'}`)")
        if script_p.exists():
            ctx_lines.append(f"- Spoken Script: `{rel_script}`")
        bb_line = _find_board_builder_line(ep_id)
        if bb_line:
            ctx_lines.append(f"- Board Builder: `tools/tutorials/board_builder.py#L{bb_line}` (`_build_{ep_id}`)")
        ctx_lines.append("- Rules & Pronunciation: `docs/tutorials/review_rules.md`, `docs/tutorials/pronunciation.yaml`")
        if open_beat_ids:
            snippet = _extract_beat_yaml(ep.path, open_beat_ids)
            if snippet:
                ctx_lines.append("\nAffected Beat YAML:")
                ctx_lines.append("```yaml")
                ctx_lines.append(snippet)
                ctx_lines.append("```")

    ctx_block = ("\n".join(ctx_lines) + "\n\n") if ctx_lines else ""
    beat_list = " ".join(sorted(open_beat_ids)) if open_beat_ids else "<beat_ids...>"
    return (
        f"Address the open Review Studio notes for tutorial episode `{ep_id}`.\n\n"
        f"{ctx_block}"
        "Instructions:\n"
        "1. Follow `docs/tutorials/review_rules.md`.\n"
        "2. Edit only the affected beats/files needed.\n"
        "3. If narration in `script.md` changed, re-synthesise voiceover with "
        f"`python -m tools.tutorials tts {ep_id}`.\n"
        "4. Validate (`python -m tools.tutorials validate "
        f"{ep_id} --check-boards`) and rebuild ONLY the affected beats in draft mode "
        f"(`python -m tools.tutorials chunk {ep_id} {beat_list} --draft --skip-tts`).\n"
        "5. Visually inspect extracted frames at the note timestamps to confirm the fix worked.\n"
        f"6. Reply per note with `python -m tools.tutorials notes {ep_id} "
        '--fixed nX="what changed; check <beat> <time>"` (a question gets an answer, not a fix).\n\n'
        f"{report.strip()}\n"
    )


def _ag_post(addr: str, token: str, method: str, body: dict[str, Any]) -> dict[str, Any]:
    req = urllib.request.Request(
        f"http://{addr}/product.v1.ConversationService/{method}",
        data=json.dumps(body).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Connect-Protocol-Version": "1",
            "x-antigravity-csrf-token": token,
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8") or "{}")


def _run_streaming_cli(
    cmd: list[str],
    stdin_text: str | None,
    emit: Callable[[str], None],
) -> tuple[bool, str]:
    """Run a CLI agent with live stdout/stderr streaming and clean error reporting."""
    try:
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE if stdin_text is not None else None,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            cwd=str(ROOT),
            text=True,
            bufsize=1,
        )
    except OSError as exc:
        msg = f"Failed to launch agent command ({cmd[0]}): {exc}"
        emit(msg)
        return False, msg

    if stdin_text is not None and proc.stdin is not None:
        try:
            proc.stdin.write(stdin_text)
            proc.stdin.close()
        except OSError as exc:
            emit(f"Warning: failed writing prompt to stdin: {exc}")

    tail: list[str] = []
    if proc.stdout is not None:
        for raw in proc.stdout:
            line = raw.rstrip("\r\n")
            if line:
                tail.append(line)
                if len(tail) > 15:
                    tail = tail[-15:]
                emit(line)
    rc = proc.wait()
    if rc == 0:
        return True, "\n".join(tail) or "Agent finished"
    err = f"Agent exited with code {rc}" + (":\n" + "\n".join(tail) if tail else "")
    return False, err


def dispatch_to_agent(
    ep_id: str,
    prompt: str,
    *,
    model: str = "auto",
    open_stages: set[str] | None = None,
    env: Mapping[str, str] | None = None,
    poll_interval: float = 2.0,
    timeout: float = 900.0,
    on_progress: Callable[[str], None] | None = None,
) -> tuple[bool, str]:
    """Send ``prompt`` to the detected agent backend, streaming progress and catching errors."""
    def emit(line: str) -> None:
        if on_progress is not None:
            on_progress(line)

    e = os.environ if env is None else env
    info = detect_agent(e)
    if not info["available"]:
        msg = (
            "No agent backend available. Launch Review Studio from Antigravity, "
            "install `claude` on PATH, or set PIXELREF_AGENT_CMD."
        )
        emit(msg)
        return False, msg

    chosen_model = resolve_model(model, open_stages, e)
    backend = info["backend"]
    if backend == "antigravity":
        addr = e["ANTIGRAVITY_LS_ADDRESS"].strip()
        token = e["ANTIGRAVITY_CSRF_TOKEN"].strip()
        body: dict[str, Any] = {
            "title": f"Review notes: {ep_id}",
            "model": chosen_model,
            "tags": ["review-studio", ep_id],
            "prompt": [{"text": prompt}],
        }
        proj = (e.get("ANTIGRAVITY_PROJECT_ID") or "").strip()
        if proj:
            body["projectId"] = proj

        emit(f"Creating Antigravity conversation for {ep_id} (model: {chosen_model})…")
        try:
            created = _ag_post(addr, token, "CreateConversation", body)
        except Exception as exc:  # noqa: BLE001
            msg = f"Antigravity CreateConversation error: {exc}"
            emit(msg)
            return False, msg

        conv = created.get("conversation") or {}
        conv_id = str(conv.get("id") or "")
        if not conv_id:
            msg = f"Antigravity CreateConversation returned no id: {created}"
            emit(msg)
            return False, msg

        emit(f"Started Antigravity conversation {conv_id} [{chosen_model}]")
        t0 = time.monotonic()
        deadline = t0 + timeout
        last_update = ""
        last_change = t0
        poll_errors = 0

        while time.monotonic() < deadline:
            time.sleep(poll_interval)
            try:
                cur = _ag_post(addr, token, "GetConversation", {"conversationId": conv_id})
                poll_errors = 0
            except Exception as exc:  # noqa: BLE001
                poll_errors += 1
                emit(f"Antigravity poll warning ({poll_errors}/4): {exc}")
                if poll_errors >= 4:
                    msg = f"Lost contact with Antigravity conversation {conv_id}: {exc}"
                    emit(msg)
                    return False, msg
                continue

            st = cur.get("state") or cur.get("conversation", {}).get("state") or {}
            run_state = str(st.get("runState", ""))
            upd = str(st.get("updateTime", ""))
            summary = str(st.get("summary", "")).strip()
            now = time.monotonic()
            if upd and upd != last_update:
                last_update = upd
                last_change = now
            elapsed = int(now - t0)

            if run_state == "RUN_STATE_IDLE":
                msg = f"Antigravity conversation {conv_id} finished in {elapsed}s"
                emit(msg)
                return True, msg
            if run_state == "RUN_STATE_CANCELLING":
                msg = f"Antigravity conversation {conv_id} was cancelled"
                emit(msg)
                return False, msg

            stall = now - last_change
            hb = f"[{elapsed}s] {run_state or 'RUNNING'}" + (f" · {summary[:80]}" if summary else "")
            if stall > 180:
                hb += f" (no update for {int(stall)}s)"
            emit(hb)

        msg = f"Timed out after {int(timeout)}s waiting for Antigravity conversation {conv_id}"
        emit(msg)
        return False, msg

    if backend == "claude":
        extra = split_command((e.get("PIXELREF_CLAUDE_ARGS") or "").strip())
        if "--model" not in extra:
            claude_model = {"flash": "sonnet", "flash_lite": "haiku", "pro": "opus"}.get(chosen_model, chosen_model)
            extra.extend(["--model", claude_model])
        cmd = ["claude", "-p", "-", "--permission-mode", "acceptEdits", *extra]
        emit(f"Starting Claude Code ({chosen_model})…")
        return _run_streaming_cli(cmd, prompt, emit)

    if backend == "command":
        tmpl = (e.get("PIXELREF_AGENT_CMD") or "").strip()
        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".txt", delete=False) as tf:
                tf.write(prompt)
                tmp_path = Path(tf.name)
            uses_file = "{prompt_file}" in tmpl
            # Split before the values go in: a path keeps its backslashes and spaces.
            cmd = [part.format(episode=ep_id, prompt_file=str(tmp_path), model=chosen_model)
                   for part in split_command(tmpl)]
            emit(f"Starting custom agent ({chosen_model}): {cmd[0]}")
            return _run_streaming_cli(cmd, None if uses_file else prompt, emit)
        except Exception as exc:  # noqa: BLE001
            msg = f"Custom agent setup failed: {exc}"
            emit(msg)
            return False, msg
        finally:
            if tmp_path is not None and tmp_path.exists():
                tmp_path.unlink(missing_ok=True)

    msg = f"Unsupported agent backend: {backend}"
    emit(msg)
    return False, msg
