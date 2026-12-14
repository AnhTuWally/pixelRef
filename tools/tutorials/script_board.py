"""M1 Script & storyboard: rough frames of every beat, made before any voice is recorded.

Each beat is recorded once as a fast draft against *estimated* narration timing (the offline
``dry-run`` TTS engine sizes silent audio to the words), then a few key frames are pulled out
of the clip: one after each main action, so the script can be read next to what will be on
screen. Everything lives under ``build/tutorials/<ep>/storyboard/`` and never touches the real
voice, clips or the docs screenshots.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from . import BOARDS_DIR, BUILD_DIR
from .schema import BeatSpec, EpisodeSpec, load_episode

SB_DIRNAME = "storyboard"
MAX_FRAMES = 5
FRAME_WIDTH = 640
WORDS_PER_SECOND = 2.4  # matches the dry-run TTS engine, so estimates agree with the storyboard clips

# Actions that only set the stage: not worth a storyboard frame of their own.
SETUP_TYPES = frozenset({
    "new_empty_board", "open_board", "hide_panels", "frame", "select", "wait", "wait_until",
    "toggle_panel", "close_popups", "status_toast", "ensure_inspector", "move_cursor",
})
CARD_TYPES = frozenset({"title_card", "chapter_card", "outro_card"})


def storyboard_out_root(ep: EpisodeSpec, out_root: Path | None = None) -> Path:
    """``out_root`` handed to the tts/record pipeline; files land in ``<root>/<ep.id>/``."""
    return (out_root or BUILD_DIR) / ep.id / SB_DIRNAME


def storyboard_dir(ep: EpisodeSpec, out_root: Path | None = None) -> Path:
    return storyboard_out_root(ep, out_root) / ep.id


def _anchor_phrase(params: dict[str, Any]) -> str:
    at = params.get("at")
    if isinstance(at, str):
        return at
    if isinstance(at, dict) and isinstance(at.get("at"), str):
        return str(at["at"])
    return ""


def beat_signature(beat: BeatSpec) -> str:
    """Changes whenever the narration or the beat's choreography changes (frames go stale)."""
    payload = json.dumps(
        {"narration": beat.narration, "actions": [[a.type, a.params] for a in beat.actions],
         "pause": [beat.pause_before, beat.pause_after]},
        sort_keys=True, default=str,
    )
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()[:12]


def estimate_duration(beat: BeatSpec) -> float:
    words = len([w for w in beat.narration.split() if w])
    return round(max(1.6, words / WORDS_PER_SECOND) + beat.pause_before + beat.pause_after, 1)


def action_summary(action_type: str, params: dict[str, Any]) -> str:
    """One short line describing what an action does on screen."""
    p = params
    if action_type == "command":
        name = str(p.get("name", ""))
        args = p.get("args") or []
        short = ", ".join(json.dumps(a)[:24] for a in args[:2]) if isinstance(args, list) else ""
        out = f"{name}({short})" if short else name
    elif action_type == "context_menu_search":
        out = f"right-click → “{p.get('query', '')}” → {p.get('match_text', '')}"
    elif action_type == "create_text_typed":
        out = f"type note “{p.get('text', '')}”"
    elif action_type == "canvas_drag":
        out = f"drag {p.get('node') or ('from ' + str(p.get('from_scene'))) if p.get('from_scene') else p.get('node', '')}"
    elif action_type in ("highlight_node", "select", "frame", "smooth_frame"):
        target = p.get("node") or p.get("nodes") or ("all" if p.get("all") else "") or ("clear" if p.get("clear") else "")
        out = f"{action_type} {target}"
    elif action_type in CARD_TYPES:
        out = f"{action_type.replace('_', ' ')}: {p.get('heading', '')}"
    elif action_type == "set_keycap":
        out = f"keycap {p.get('text', '')}"
    elif action_type == "open_board":
        out = f"open {p.get('board', '')}"
    else:
        out = action_type
    keycap = p.get("keycap")
    if keycap and action_type != "set_keycap":
        out += f"  [{keycap}]"
    return str(out).strip()


def planned_actions(beat: BeatSpec) -> list[dict[str, Any]]:
    """The beat's choreography as reviewers read it: type, a short summary, and the narration cue."""
    return [{
        "type": a.type,
        "summary": action_summary(a.type, a.params),
        "at": _anchor_phrase(a.params),
        "setup": a.type in SETUP_TYPES or (a.type == "command" and not _anchor_phrase(a.params)),
    } for a in beat.actions]


def parse_script_cues(path: Path) -> dict[str, str]:
    """The ``> [On screen: …]`` stage directions of each ``## <beat id>`` in ``script.md``."""
    if not path.exists():
        return {}
    text = re.sub(r"<!--.*?-->", "", path.read_text(encoding="utf-8"), flags=re.DOTALL)
    cues: dict[str, list[str]] = {}
    current: str | None = None
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("## "):
            current = line[3:].split()[0] if line[3:].strip() else None
            continue
        if current and line.startswith(">"):
            cue = line.lstrip(">").strip()
            cue = re.sub(r"^\[(?:On screen:\s*)?(.*?)\]$", r"\1", cue, flags=re.IGNORECASE)
            if cue:
                cues.setdefault(current, []).append(cue)
    return {k: " ".join(v) for k, v in cues.items()}


def load_storyboard(ep: EpisodeSpec, out_root: Path | None = None) -> dict[str, Any]:
    """``{beat_id: {signature, duration, frames: [{file, t, label, at}]}}`` (empty if never built)."""
    path = storyboard_dir(ep, out_root) / "storyboard.json"
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return dict(data.get("beats", {})) if isinstance(data, dict) else {}


def _pick_frames(beat: BeatSpec, log: list[dict[str, Any]], duration: float) -> list[dict[str, Any]]:
    """Frame times: just after each main action finishes (capped and spread out)."""
    main_log = [e for e in log if e.get("type") != "wait_until"]
    paired = len(main_log) == len(beat.actions)
    picks: list[dict[str, Any]] = []
    if any(a.type in CARD_TYPES for a in beat.actions):
        card = next(a for a in beat.actions if a.type in CARD_TYPES)
        return [{"t": round(duration * 0.6, 2), "label": action_summary(card.type, card.params), "at": ""}]
    for i, entry in enumerate(main_log):
        spec = beat.actions[i] if paired else None
        atype = str(entry.get("type", ""))
        if atype in SETUP_TYPES or float(entry.get("end_s", 0.0)) < 0.25:
            continue
        if spec is not None and spec.type == "command" and not _anchor_phrase(spec.params):
            continue  # silent setup commands (delete, set_attr…) before the beat starts
        t = min(float(entry["end_s"]) + 0.2, max(0.0, duration - 0.1))
        label = action_summary(spec.type, spec.params) if spec else f"{atype} {entry.get('detail', '')}".strip()
        picks.append({"t": round(t, 2), "label": label, "at": _anchor_phrase(spec.params) if spec else ""})
    # Drop frames that would look the same (too close together); keep the later, settled one.
    merged: list[dict[str, Any]] = []
    for p in picks:
        if merged and p["t"] - merged[-1]["t"] < 0.6:
            merged[-1] = {**p, "label": f"{merged[-1]['label']} → {p['label']}", "at": merged[-1]["at"] or p["at"]}
        else:
            merged.append(p)
    if len(merged) > MAX_FRAMES - 1:
        step = (len(merged) - 1) / float(MAX_FRAMES - 2)
        merged = [merged[round(i * step)] for i in range(MAX_FRAMES - 1)]
    opening_t = 0.4
    if not merged or merged[0]["t"] > 1.4:
        merged.insert(0, {"t": opening_t, "label": "opening shot", "at": ""})
    if not merged:
        merged = [{"t": round(duration * 0.5, 2), "label": "mid-beat", "at": ""}]
    return merged


def _extract_frame(clip: Path, t: float, dest: Path) -> bool:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("ffmpeg is required to pull storyboard frames")
    dest.parent.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        [ffmpeg, "-y", "-loglevel", "error", "-ss", f"{max(0.0, t):.3f}", "-i", str(clip),
         "-frames:v", "1", "-vf", f"scale={FRAME_WIDTH}:-2", "-q:v", "4", str(dest)],
        capture_output=True, text=True,
    )
    return proc.returncode == 0 and dest.exists()


def build_storyboard(
    ep_id_or_slug: str,
    *,
    beats: list[str] | None = None,
    mode: str = "offscreen",
    out_root: Path | None = None,
) -> dict[str, Any]:
    """Record draft clips against estimated timing and pull key frames for the chosen (or all) beats."""
    from .board_builder import BUILDERS, build_episode_boards
    from .recorder import record_episode
    from .tts import synthesize_episode

    ep = load_episode(ep_id_or_slug)
    sb_root = storyboard_out_root(ep, out_root)
    sb_dir = sb_root / ep.id
    frames_dir = sb_dir / "frames"
    if ep.board and not (BOARDS_DIR / ep.board).exists() and ep.id in BUILDERS:
        build_episode_boards(ep.id)

    known = {b.id for b in ep.beats}
    wanted = [b for b in (beats or []) if b]
    unknown = sorted(set(wanted) - known)
    if unknown:
        raise ValueError(f"Unknown beat id(s) for {ep.id!r}: {unknown}")

    timings = synthesize_episode(ep, engine_name="dry-run", out_root=sb_root)
    durations = {row["id"]: float(row["total_duration"]) for row in timings["beats"]}
    rec = record_episode(ep.id, mode=mode, out_root=sb_root, screenshot_dir=sb_dir / "shots",
                         beats=wanted or None, draft=True)
    recorded = list(rec.get("recorded_beats", []))
    manifest = json.loads((sb_dir / "recording_manifest.json").read_text(encoding="utf-8"))
    timelines = dict(manifest.get("action_timelines", {}))

    sb_path = sb_dir / "storyboard.json"
    existing = load_storyboard(ep, out_root)
    beats_by_id = {b.id: b for b in ep.beats}
    for bid in recorded:
        beat = beats_by_id[bid]
        clip = sb_dir / "clips" / f"{bid}.mp4"
        for old in frames_dir.glob(f"{bid}_*.jpg"):
            old.unlink()
        frames = []
        for n, pick in enumerate(_pick_frames(beat, timelines.get(bid, []), durations.get(bid, 0.0)), 1):
            dest = frames_dir / f"{bid}_{n}.jpg"
            if _extract_frame(clip, pick["t"], dest):
                frames.append({**pick, "file": dest.relative_to(sb_dir).as_posix()})
        existing[bid] = {"signature": beat_signature(beat), "duration": round(durations.get(bid, 0.0), 2),
                         "frames": frames}
    existing = {k: v for k, v in existing.items() if k in known}
    sb_path.write_text(json.dumps({"episode": ep.id, "beats": existing}, indent=2) + "\n", encoding="utf-8")
    return {"storyboard": str(sb_path), "recorded": recorded}
