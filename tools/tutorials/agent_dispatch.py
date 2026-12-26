"""Pluggable agent dispatch for Review Studio feedback.

Supports:
- Antigravity (`ConversationService` over Connect HTTP+JSON using `ANTIGRAVITY_LS_ADDRESS` & `ANTIGRAVITY_CSRF_TOKEN`)
- Claude Code (`claude -p - --permission-mode acceptEdits`, overridable via `PIXELREF_CLAUDE_ARGS`)
- Any custom CLI agent via `PIXELREF_AGENT_CMD` (supports `{episode}`, `{prompt_file}`, or stdin)
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import tempfile
import time
import urllib.request
from pathlib import Path
from typing import Any, Mapping

from . import ROOT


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


def build_agent_prompt(ep_id: str, report: str) -> str:
    """Wrap ``open_notes_report(ep_id)`` with actionable instructions for any coding agent."""
    return (
        f"Address the open Review Studio notes for tutorial episode `{ep_id}`.\n\n"
        "Instructions:\n"
        "1. Read `docs/tutorials/review_rules.md` and follow every rule.\n"
        "2. Edit the episode's `episode.yaml`, `script.md`, `board_builder.py`, or `recorder.py` as needed.\n"
        "3. If narration in `script.md` changed, re-synthesise voiceover with "
        f"`python -m tools.tutorials tts {ep_id}`.\n"
        "4. Validate (`python -m tools.tutorials validate "
        f"{ep_id} --check-boards`) and rebuild affected beats in draft mode "
        f"(`python -m tools.tutorials chunk {ep_id} <beat_ids...> --draft --skip-tts`).\n"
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


def dispatch_to_agent(
    ep_id: str,
    prompt: str,
    *,
    env: Mapping[str, str] | None = None,
    poll_interval: float = 2.0,
    timeout: float = 900.0,
) -> tuple[bool, str]:
    """Send ``prompt`` to the detected agent backend and wait for completion."""
    e = os.environ if env is None else env
    info = detect_agent(e)
    if not info["available"]:
        return False, (
            "No agent backend available. Launch Review Studio from Antigravity, "
            "install `claude` on PATH, or set PIXELREF_AGENT_CMD."
        )

    backend = info["backend"]
    if backend == "antigravity":
        addr = e["ANTIGRAVITY_LS_ADDRESS"].strip()
        token = e["ANTIGRAVITY_CSRF_TOKEN"].strip()
        body: dict[str, Any] = {
            "title": f"Review notes: {ep_id}",
            "tags": ["review-studio", ep_id],
            "prompt": [{"text": prompt}],
        }
        proj = (e.get("ANTIGRAVITY_PROJECT_ID") or "").strip()
        if proj:
            body["projectId"] = proj
        created = _ag_post(addr, token, "CreateConversation", body)
        conv = created.get("conversation") or {}
        conv_id = str(conv.get("id") or "")
        if not conv_id:
            return False, f"Antigravity CreateConversation returned no id: {created}"

        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            time.sleep(poll_interval)
            cur = _ag_post(addr, token, "GetConversation", {"conversationId": conv_id})
            state = (cur.get("state") or cur.get("conversation", {}).get("state") or {}).get("runState", "")
            if state == "RUN_STATE_IDLE":
                return True, f"Antigravity conversation {conv_id} finished"
            if state == "RUN_STATE_CANCELLING":
                return False, f"Antigravity conversation {conv_id} was cancelled"
        return False, f"Timed out waiting for Antigravity conversation {conv_id}"

    if backend == "claude":
        extra = shlex.split((e.get("PIXELREF_CLAUDE_ARGS") or "").strip())
        cmd = ["claude", "-p", "-", "--permission-mode", "acceptEdits", *extra]
        proc = subprocess.run(cmd, input=prompt, cwd=str(ROOT), capture_output=True, text=True)
        lines = (proc.stdout + "\n" + proc.stderr).strip().splitlines()
        return proc.returncode == 0, "\n".join(lines[-12:]) or f"claude exited with {proc.returncode}"

    if backend == "command":
        tmpl = (e.get("PIXELREF_AGENT_CMD") or "").strip()
        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".txt", delete=False) as tf:
                tf.write(prompt)
                tmp_path = Path(tf.name)
            uses_file = "{prompt_file}" in tmpl
            formatted = tmpl.format(episode=ep_id, prompt_file=str(tmp_path))
            cmd = shlex.split(formatted)
            proc = subprocess.run(
                cmd,
                input=None if uses_file else prompt,
                cwd=str(ROOT),
                capture_output=True,
                text=True,
            )
            lines = (proc.stdout + "\n" + proc.stderr).strip().splitlines()
            return proc.returncode == 0, "\n".join(lines[-12:]) or f"agent command exited with {proc.returncode}"
        finally:
            if tmp_path is not None and tmp_path.exists():
                tmp_path.unlink(missing_ok=True)

    return False, f"Unsupported agent backend: {backend}"
