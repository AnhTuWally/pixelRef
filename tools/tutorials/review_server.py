"""Chunk-by-chunk review state and local Range-capable HTML5 Review Studio."""

from __future__ import annotations

import dataclasses
import html
import json
import mimetypes
import os
import re
import threading
import urllib.parse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from . import BUILD_DIR, TUTORIALS_DIR
from .agent_dispatch import build_agent_prompt, detect_agent, dispatch_to_agent, resolve_model
from .schema import EpisodeSpec, load_episode, write_script_narration

VALID_STATUSES = frozenset({"pending", "changes", "rebuilt", "approved"})
STAGES = ("script", "voice", "picture")
NOTE_KINDS = {
    "script": ("script", "visual", "pacing"),
    "voice": ("script", "voice"),
    "picture": ("timing", "motion", "glitch", "script"),
    "publish": ("video", "thumbnail", "metadata", "audio"),
}
NOTE_STATES = frozenset({"open", "fixed", "done"})
# What the reviewer wants: fix a mistake, change something that works, or a question that needs an answer.
NOTE_TYPES = ("fix", "change", "question")
RULES_PATH = TUTORIALS_DIR / "review_rules.md"
_RULES_ADDED_HEADING = "## Added from reviews"
MARK_TYPES = ("box", "arrow", "pen")
_SKETCH_MAX_BYTES = 12 * 1024 * 1024
SKETCH_DIR = "notes"  # under build/tutorials/<ep>/: marked-up frames, one per note
_REVIEW_LOCK = threading.Lock()


def review_path_for(ep: EpisodeSpec) -> Path:
    """Return path to ``review.json`` alongside ``episode.yaml``."""
    return ep.path.parent / "review.json"


def _status_key(stage: str) -> str:
    if stage not in STAGES:
        raise ValueError(f"Unknown review stage {stage!r}; expected one of {STAGES}")
    return {"script": "script_status", "voice": "voice_status", "picture": "status"}[stage]


def _norm_status(value: Any) -> str:
    st = str(value or "pending")
    return st if st in VALID_STATUSES else "pending"


def clean_marks(raw: Any) -> list[dict[str, Any]]:
    """Validate a sketch's marks: box / arrow (x0, y0, x1, y1) or pen (pts), as fractions 0..1 of the frame."""
    out: list[dict[str, Any]] = []
    if not isinstance(raw, list):
        return out

    def frac(v: Any) -> float:
        return round(min(1.0, max(0.0, float(v))), 4)

    for m in raw[:40]:
        try:
            kind = str(m.get("type"))
            if kind in ("box", "arrow"):
                out.append({"type": kind, **{k: frac(m[k]) for k in ("x0", "y0", "x1", "y1")}})
            elif kind == "pen":
                pts = [[frac(x), frac(y)] for x, y in list(m.get("pts", []))[:200]]
                if len(pts) >= 2:
                    out.append({"type": "pen", "pts": pts})
        except (AttributeError, KeyError, TypeError, ValueError):
            continue
    return out


def marks_text(marks: list[dict[str, Any]]) -> str:
    """Marks in words for the agent: where on the frame (0..1, from the top left) the reviewer drew."""
    parts = []
    for m in marks:
        if m["type"] == "box":
            parts.append(f"box x {min(m['x0'], m['x1']):.2f}-{max(m['x0'], m['x1']):.2f}, "
                         f"y {min(m['y0'], m['y1']):.2f}-{max(m['y0'], m['y1']):.2f}")
        elif m["type"] == "arrow":
            parts.append(f"arrow from ({m['x0']:.2f}, {m['y0']:.2f}) pointing at ({m['x1']:.2f}, {m['y1']:.2f})")
        else:
            xs, ys = [p[0] for p in m["pts"]], [p[1] for p in m["pts"]]
            parts.append(f"scribble around x {min(xs):.2f}-{max(xs):.2f}, y {min(ys):.2f}-{max(ys):.2f}")
    return "; ".join(parts)


def save_note_sketch(
    ep: EpisodeSpec, note_id: str, data: bytes, marks: Any = None, *, out_root: Path | None = None
) -> dict[str, Any]:
    """Store a marked-up frame (JPEG or PNG) for a note under build/<ep>/notes/ and link it to the note."""
    if data[:3] == b"\xff\xd8\xff":
        ext = "jpg"
    elif data[:8] == b"\x89PNG\r\n\x1a\n":
        ext = "png"
    else:
        raise ValueError("Sketch must be a JPEG or PNG image")
    if len(data) > _SKETCH_MAX_BYTES:
        raise ValueError("Sketch image is too large")
    if not re.fullmatch(r"n\d+", note_id):
        raise ValueError(f"Bad note id {note_id!r}")
    rel = f"{SKETCH_DIR}/{note_id}.{ext}"
    target = (out_root or BUILD_DIR) / ep.id / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    with _REVIEW_LOCK:
        review = load_review(ep)
        items = [i for ch in review["chunks"].values() for i in ch["items"]] + review["publish"]["items"]
        item = next((i for i in items if i["id"] == note_id), None)
        if item is None:
            raise ValueError(f"Unknown note {note_id!r}")
        item["sketch"] = rel
        item["marks"] = clean_marks(marks)
        save_review(ep, review)
        return item


def _norm_item(raw: dict[str, Any]) -> dict[str, Any] | None:
    try:
        stage = str(raw.get("stage", "picture"))
        if stage not in NOTE_KINDS:
            return None
        state = str(raw.get("state", "open"))
        return {
            "id": str(raw["id"]),
            "stage": stage,
            "kind": str(raw.get("kind", "motion")),
            "t": round(float(raw.get("t", 0.0)), 2),
            "text": str(raw.get("text", "")),
            "state": state if state in NOTE_STATES else "open",
            "fix": str(raw.get("fix", "")),
            "type": str(raw.get("type", "fix")) if raw.get("type") in NOTE_TYPES else "fix",
            "whole": bool(raw.get("whole", False)),
            "sketch": str(raw.get("sketch", "")),
            "marks": clean_marks(raw.get("marks")),
        }
    except (KeyError, TypeError, ValueError):
        return None


def _normalize_review_data(ep: EpisodeSpec, raw: dict[str, Any] | None) -> dict[str, Any]:
    raw_chunks = dict((raw or {}).get("chunks", {}))
    chunks: dict[str, dict[str, Any]] = {}
    for beat in ep.beats:
        prev = raw_chunks.get(beat.id) or {}
        st = _norm_status(prev.get("status"))
        # Episodes reviewed before the voice/script stages existed: later approval implies earlier stages were approved.
        voice_default = "approved" if st == "approved" else "pending"
        voice_st = _norm_status(prev.get("voice_status", voice_default))
        script_default = "approved" if (voice_st == "approved" or st == "approved") else "pending"
        items = [i for i in (_norm_item(x) for x in prev.get("items", []) if isinstance(x, dict)) if i]
        chunks[beat.id] = {
            "status": st,
            "voice_status": voice_st,
            "script_status": _norm_status(prev.get("script_status", script_default)),
            "notes": str(prev.get("notes", "")),
            "items": items,
        }
    publish_raw = (raw or {}).get("publish") if isinstance((raw or {}).get("publish"), dict) else {}
    publish_items = [i for i in (_norm_item(x) for x in publish_raw.get("items", []) if isinstance(x, dict)) if i]
    return {"episode": ep.id, "chunks": chunks,
            "publish": {"status": _norm_status(publish_raw.get("status")),
                        "notes": str(publish_raw.get("notes", "")),
                        "items": publish_items}}


def load_review(ep: EpisodeSpec) -> dict[str, Any]:
    """Load chunk review approvals/notes from disk, initializing all episode beats."""
    rpath = review_path_for(ep)
    if rpath.exists():
        try:
            raw = json.loads(rpath.read_text(encoding="utf-8"))
        except Exception:
            raw = None
        return _normalize_review_data(ep, raw)
    return _normalize_review_data(ep, None)


def save_review(ep: EpisodeSpec, data: dict[str, Any]) -> Path:
    """Persist normalized chunk review state atomically to ``review.json``."""
    rpath = review_path_for(ep)
    rpath.parent.mkdir(parents=True, exist_ok=True)
    normalized = _normalize_review_data(ep, data)
    tmp = rpath.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(normalized, indent=2) + "\n", encoding="utf-8")
    tmp.replace(rpath)
    return rpath


def _open_items(entry: dict[str, Any], stage: str) -> list[dict[str, Any]]:
    return [i for i in entry["items"] if i["stage"] == stage and i["state"] == "open"]


def set_chunk_review(
    ep: EpisodeSpec,
    beat_id: str,
    *,
    status: str | None = None,
    notes: str | None = None,
    stage: str = "picture",
) -> dict[str, Any]:
    """Update a chunk's status for one stage and/or its freeform notes.

    Approving is refused while the stage has open note items; approving marks
    its ``fixed`` items ``done``.
    """
    known_ids = {b.id for b in ep.beats}
    if beat_id not in known_ids:
        raise ValueError(f"Unknown beat id {beat_id!r} in episode {ep.id!r}")
    if status is not None and status not in VALID_STATUSES:
        raise ValueError(f"Invalid chunk status {status!r}; expected one of {sorted(VALID_STATUSES)}")
    key = _status_key(stage)
    with _REVIEW_LOCK:
        data = load_review(ep)
        entry = data["chunks"][beat_id]
        if status is not None:
            if status == "approved":
                still_open = _open_items(entry, stage)
                if still_open:
                    raise ValueError(
                        f"{beat_id}: {len(still_open)} open {stage} note(s) "
                        f"({', '.join(i['id'] for i in still_open)}); resolve them before approving"
                    )
                for item in entry["items"]:
                    if item["stage"] == stage and item["state"] == "fixed":
                        item["state"] = "done"
            entry[key] = status
        if notes is not None:
            entry["notes"] = str(notes)
        save_review(ep, data)
        return data


def add_note(
    ep: EpisodeSpec,
    beat_id: str,
    *,
    stage: str,
    kind: str,
    t: float,
    text: str,
    note_type: str = "fix",
    whole: bool = False,
) -> dict[str, Any]:
    """Add an open note item to a beat (or ``publish``); the stage moves to ``changes``. Returns the item.

    ``note_type`` is fix / change / question; ``whole`` means the note is about the whole beat, not one moment.
    """
    if note_type not in NOTE_TYPES:
        raise ValueError(f"Note type {note_type!r} is not one of {NOTE_TYPES}")
    if stage != "publish":
        _status_key(stage)
        if beat_id not in {b.id for b in ep.beats}:
            raise ValueError(f"Unknown beat id {beat_id!r} in episode {ep.id!r}")
    if kind not in NOTE_KINDS[stage]:
        raise ValueError(f"Note kind {kind!r} is not valid for stage {stage!r}; use one of {NOTE_KINDS[stage]}")
    if not str(text).strip():
        raise ValueError("Note text is empty")
    with _REVIEW_LOCK:
        data = load_review(ep)
        used = [int(i["id"][1:]) for ch in data["chunks"].values() for i in ch["items"] if i["id"][1:].isdigit()]
        used.extend(int(i["id"][1:]) for i in data["publish"]["items"] if i["id"][1:].isdigit())
        item = {
            "id": f"n{max(used, default=0) + 1}",
            "stage": stage,
            "kind": kind,
            "t": 0.0 if whole else round(max(0.0, float(t)), 2),
            "text": str(text).strip(),
            "state": "open",
            "fix": "",
            "type": note_type,
            "whole": bool(whole),
            "sketch": "",
            "marks": [],
        }
        if stage == "publish":
            data["publish"]["items"].append(item)
            data["publish"]["status"] = "changes"
        else:
            entry = data["chunks"][beat_id]
            entry["items"].append(item)
            entry[_status_key(stage)] = "changes"
        save_review(ep, data)
        return item


def read_rules(path: Path | None = None) -> str:
    """The house rules markdown (standing review preferences), or "" when there is none yet."""
    p = path or RULES_PATH
    return p.read_text(encoding="utf-8") if p.exists() else ""


def add_rule(text: str, *, source: str = "", path: Path | None = None) -> str:
    """Append a rule under "Added from reviews" in the house rules file; returns the line added."""
    rule = " ".join(str(text).split())
    if not rule:
        raise ValueError("Rule text is empty")
    p = path or RULES_PATH
    with _REVIEW_LOCK:
        body = p.read_text(encoding="utf-8") if p.exists() else "# Review rules for tutorial episodes\n"
        line = f"- {rule}" + (f" *(from {source})*" if source else "")
        if _RULES_ADDED_HEADING not in body:
            body = body.rstrip("\n") + f"\n\n{_RULES_ADDED_HEADING}\n\n"
        elif not body.endswith("\n"):
            body += "\n"
        p.write_text(body + line + "\n", encoding="utf-8")
    return line


def parse_note_fixes(args: list[str], default_fix: str = "") -> list[tuple[str, str]]:
    """Split ``notes --fixed`` arguments into (note id, fix text) pairs.

    ``n22="what changed"`` gives that note its own fix text; a bare ``n22`` uses ``default_fix``.
    """
    out: list[tuple[str, str]] = []
    for arg in args:
        note_id, sep, fix = arg.partition("=")
        note_id = note_id.strip()
        if not note_id:
            raise ValueError(f"Missing note id in {arg!r}; use n3 or n3=\"what changed\"")
        out.append((note_id, fix.strip() if sep else default_fix))
    return out


def set_note_state(ep: EpisodeSpec, note_ids: list[str], state: str, *, fix: str = "") -> list[dict[str, Any]]:
    """Set ``open``/``fixed``/``done`` on note items (``fix`` records what was changed)."""
    if state not in NOTE_STATES:
        raise ValueError(f"Invalid note state {state!r}; expected one of {sorted(NOTE_STATES)}")
    wanted = set(note_ids)
    changed: list[dict[str, Any]] = []
    with _REVIEW_LOCK:
        data = load_review(ep)
        for entry in data["chunks"].values():
            for item in entry["items"]:
                if item["id"] in wanted:
                    item["state"] = state
                    if fix:
                        item["fix"] = fix
                    changed.append(item)
                    if state == "open":
                        entry[_status_key(item["stage"])] = "changes"
        for item in data["publish"]["items"]:
            if item["id"] in wanted:
                item["state"] = state
                if fix:
                    item["fix"] = fix
                changed.append(item)
                if state == "open":
                    data["publish"]["status"] = "changes"
        missing = wanted - {i["id"] for i in changed}
        if missing:
            raise ValueError(f"Unknown note id(s): {', '.join(sorted(missing))}")
        save_review(ep, data)
    return changed


def mark_rebuilt(ep: EpisodeSpec, beat_ids: list[str], stage: str) -> dict[str, str]:
    """After a beat is re-voiced or re-recorded, update review statuses.

    * the rebuilt stage: ``changes`` -> ``rebuilt`` (ready to re-check); ``approved`` -> ``pending``
    * a re-voiced beat's picture no longer matches its audio: ``approved``/``rebuilt`` -> ``pending``
    """
    key = _status_key(stage)
    out: dict[str, str] = {}
    with _REVIEW_LOCK:
        data = load_review(ep)
        for bid in beat_ids:
            entry = data["chunks"].get(bid)
            if entry is None:
                continue
            if entry[key] == "changes":
                entry[key] = "rebuilt"
            elif entry[key] == "approved":
                entry[key] = "pending"
            if stage == "voice" and entry["status"] in ("approved", "rebuilt"):
                entry["status"] = "pending"
            out[bid] = entry[key]
        save_review(ep, data)
    return out


def set_publish_status(
    ep: EpisodeSpec, status: str | None = None, out_root: Path | None = None, *, notes: str | None = None
) -> str:
    """M6: approve (or reopen) the episode's publishing text and/or update freeform publish notes."""
    if status is not None and status not in VALID_STATUSES:
        raise ValueError(f"Invalid status {status!r}")
    if status == "approved":  # the file YouTube will get must have passed a check made on it
        from .upload_check import load_upload_check

        check = load_upload_check(ep, out_root)
        if check is None or check["stale"]:
            raise ValueError("Run the upload check on the final cut first")
        if check["overall"] == "fail":
            failed = ", ".join(c["label"] for c in check["checks"] if c["status"] == "fail")
            raise ValueError(f"The upload check failed: {failed}")
    with _REVIEW_LOCK:
        data = load_review(ep)
        if status == "approved":
            still_open = [i for i in data["publish"]["items"] if i["state"] == "open"]
            if still_open:
                raise ValueError(
                    f"publish: {len(still_open)} open publish note(s) "
                    f"({', '.join(i['id'] for i in still_open)}); resolve them before approving"
                )
            for item in data["publish"]["items"]:
                if item["state"] == "fixed":
                    item["state"] = "done"
        if status is not None:
            data["publish"]["status"] = status
        if notes is not None:
            data["publish"]["notes"] = str(notes)
        save_review(ep, data)
        return data["publish"]["status"]


def save_publish(ep: EpisodeSpec, payload: dict[str, Any]) -> dict[str, Any]:
    """Save the Publish tab's text to the episode's ``youtube:`` block and rewrite youtube.md.

    A description left as the generated default is not stored, so it keeps following the episode.
    Changing approved text sends the package back to pending."""
    from .editor import write_youtube_md
    from .publish import default_description, write_youtube_block

    def _list(value: Any) -> list[str]:
        items = value.split(",") if isinstance(value, str) else list(value or [])
        return [str(v).strip() for v in items if str(v).strip()]

    updates: dict[str, Any] = {}
    if "title" in payload:
        updates["title"] = str(payload["title"]).strip()
    if "titles" in payload:  # the generated suggestions stay generated, not stored
        auto = {ep.title, f"{ep.short_title} | pixelRef Ep {ep.number:02d}"}
        updates["titles"] = [t for t in _list(payload["titles"]) if t not in auto]
    if "description" in payload:
        text = str(payload["description"]).replace("\r\n", "\n").strip()
        updates["description"] = None if text == default_description(ep).strip() else text
    if "pinned" in payload:
        updates["pinned"] = str(payload["pinned"]).strip()
    if "tags" in payload:
        updates["tags"] = _list(payload["tags"])
    if not updates:
        raise ValueError("Nothing to save")
    block = write_youtube_block(ep.path, updates)
    data = load_review(ep)
    if data["publish"]["status"] == "approved":
        data["publish"]["status"] = "pending"
        save_review(ep, data)
    md = write_youtube_md(dataclasses.replace(ep, youtube=block))
    return {"saved": sorted(updates), "youtube_md": str(md) if md else ""}


def unapproved_beats(ep: EpisodeSpec, stage: str = "picture") -> list[str]:
    """Return beat IDs whose ``stage`` status is not ``approved`` in episode order."""
    data = load_review(ep)
    key = _status_key(stage)
    return [b.id for b in ep.beats if data["chunks"].get(b.id, {}).get(key) != "approved"]


def _stage_counts(chunks: dict[str, dict[str, Any]], stage: str) -> dict[str, int]:
    key = _status_key(stage)
    counts = {s: 0 for s in ("approved", "rebuilt", "changes", "pending")}
    for ch in chunks.values():
        counts[ch[key]] = counts.get(ch[key], 0) + 1
    return counts


def note_context(t: float, words: list[dict[str, Any]], actions: list[dict[str, Any]]) -> dict[str, str]:
    """What was being said and done around beat time ``t`` (for turning notes into fixes)."""
    said = ""
    if words:
        idx = min(range(len(words)), key=lambda i: abs(float(words[i]["start"]) - t))
        lo, hi = max(0, idx - 3), min(len(words), idx + 4)
        said = " ".join(("[" + w["word"] + "]") if i == idx else w["word"] for i, w in enumerate(words[lo:hi], lo))
    doing = ""
    active = [a for a in actions if float(a.get("start_s", 0)) <= t <= float(a.get("end_s", 0)) + 0.05
              and a.get("type") != "wait_until"]
    if active:
        a = active[-1]
        doing = f"{a['type']} {a.get('detail', '')}".strip() + f" ({a['start_s']:.2f}-{a['end_s']:.2f}s)"
    return {"said": said, "doing": doing}


def _sketch_fields(item: dict[str, Any], ep_build: Path) -> dict[str, str]:
    """URL and absolute path of a note's marked-up frame, when it has one on disk."""
    if not item.get("sketch"):
        return {}
    path = ep_build / item["sketch"]
    if not path.is_file():
        return {}
    return {"sketch_url": f"/media/{item['sketch']}?v={int(path.stat().st_mtime)}", "sketch_path": str(path)}


def build_review_state(ep_id_or_slug: str, *, out_root: Path | None = None) -> dict[str, Any]:
    """Build complete state payload (metadata, review state, timelines, media URLs)."""
    from .align import beat_words
    from .script_board import (
        beat_signature,
        estimate_duration,
        load_storyboard,
        parse_script_cues,
        planned_actions,
        storyboard_dir,
    )

    ep = load_episode(ep_id_or_slug)
    ep_build = (out_root or BUILD_DIR) / ep.id
    review = load_review(ep)
    cues = parse_script_cues(ep.path.parent / "script.md")
    sb_map = load_storyboard(ep, out_root)
    sb_dir = storyboard_dir(ep, out_root)

    timings_map: dict[str, dict[str, Any]] = {}
    tpath = ep_build / "audio" / "timings.json"
    if tpath.exists():
        try:
            tdata = json.loads(tpath.read_text(encoding="utf-8"))
            timings_map = {row["id"]: row for row in tdata.get("beats", [])}
        except Exception:
            timings_map = {}

    timelines: dict[str, list[dict[str, Any]]] = {}
    beat_quality: dict[str, str] = {}
    mpath = ep_build / "recording_manifest.json"
    if mpath.exists():
        try:
            mdata = json.loads(mpath.read_text(encoding="utf-8"))
            timelines = dict(mdata.get("action_timelines", {}))
            beat_quality = dict(mdata.get("beat_quality", {}))
        except Exception:
            pass

    def _url(path: Path) -> str:
        rel = path.resolve().relative_to(ep_build.resolve()).as_posix()
        return f"/media/{rel}?v={int(path.stat().st_mtime)}"

    chapter_titles = {c.id: c.title for c in ep.chapters}
    beats_out: list[dict[str, Any]] = []
    total_dur = 0.0

    for idx, beat in enumerate(ep.beats, 1):
        muxed_p = ep_build / "muxed" / f"{beat.id}.mp4"
        clip_p = ep_build / "clips" / f"{beat.id}.mp4"
        t_row = timings_map.get(beat.id, {})
        dur = float(t_row.get("total_duration", 0.0))
        total_dur += dur

        media_url = _url(muxed_p) if muxed_p.exists() else (_url(clip_p) if clip_p.exists() else "")
        audio_url = ""
        audio_p = Path(t_row["audio_path"]) if t_row.get("audio_path") else None
        if audio_p is not None and audio_p.is_file():
            try:
                audio_url = _url(audio_p)
            except ValueError:
                audio_url = ""
        # Narration on disk may be newer than the synthesised audio (edited, re-voice pending).
        voice_stale = bool(t_row) and t_row.get("narration", beat.narration) != beat.narration
        words = beat_words(t_row, beat.narration) if t_row else []
        actions = timelines.get(beat.id, [])

        rev = review["chunks"][beat.id]
        items = []
        for it in rev["items"]:
            ctx = {} if it.get("whole") else note_context(it["t"], words, actions if it["stage"] == "picture" else [])
            items.append({**it, **ctx, **_sketch_fields(it, ep_build)})

        qual = beat_quality.get(beat.id, "hq" if (muxed_p.exists() or clip_p.exists()) else "missing")
        sb_entry = sb_map.get(beat.id, {})
        sb_frames: list[dict[str, Any]] = []
        for fr in sb_entry.get("frames", []) if isinstance(sb_entry, dict) else ():
            fpath = sb_dir / str(fr.get("file", ""))
            if fpath.is_file():
                sb_frames.append({
                    "url": _url(fpath),
                    "t": float(fr.get("t", 0.0)),
                    "label": str(fr.get("label", "")),
                    "at": str(fr.get("at", "")),
                })
        sb_stale = bool(sb_entry) and sb_entry.get("signature") != beat_signature(beat)
        beats_out.append({
            "index": idx,
            "id": beat.id,
            "chapter": beat.chapter,
            "chapter_title": chapter_titles.get(beat.chapter, beat.chapter),
            "title": beat.title or beat.id,
            "narration": beat.narration,
            "director_note": beat.director_note,
            "script_cue": cues.get(beat.id, ""),
            "est_duration": estimate_duration(beat),
            "planned": planned_actions(beat),
            "sb_frames": sb_frames,
            "sb_stale": sb_stale,
            "duration": round(dur, 2),
            "media_url": media_url,
            "audio_url": audio_url,
            "audio_offset": float(t_row.get("pause_before", 0.0)),
            "voice_stale": voice_stale,
            "word_timing": t_row.get("word_timing", ""),
            "words": [{"w": w["word"], "t": w["start"]} for w in words],
            "has_muxed": muxed_p.exists(),
            "quality": qual,
            "status": rev["status"],
            "voice_status": rev["voice_status"],
            "script_status": rev["script_status"],
            "notes": rev["notes"],
            "items": items,
            "actions": actions,
        })

    final_p = ep_build / f"{ep.id}_final.mp4"
    final_url = f"/media/{ep.id}_final.mp4?v={int(final_p.stat().st_mtime)}" if final_p.exists() else ""

    from .publish import default_description, publish_fields
    from .upload_check import load_upload_check
    from .youtube_upload import auth_status, load_upload_record

    thumb_p = ep_build / f"{ep.id}_thumbnail.png"
    publish = {
        **publish_fields(ep, out_root),
        "default_description": default_description(ep),
        "status": review["publish"]["status"],
        "notes": review["publish"]["notes"],
        "items": [{**it, **_sketch_fields(it, ep_build)} for it in review["publish"]["items"]],
        "thumbnail_url": _url(thumb_p) if thumb_p.exists() else "",
        "youtube_md": str(ep.path.parent / "youtube.md"),
        "check": load_upload_check(ep, out_root),
        "youtube_auth": auth_status(),
        "upload": load_upload_record(ep, out_root),
    }

    return {
        "episode": {
            "id": ep.id,
            "slug": ep.slug,
            "title": ep.title,
            "subtitle": ep.subtitle,
            "total_duration": round(total_dur, 2),
            "review_file": str(review_path_for(ep)),
        },
        "counts": {stage: _stage_counts(review["chunks"], stage) for stage in STAGES},
        "note_kinds": NOTE_KINDS,
        "note_types": NOTE_TYPES,
        "rules_file": str(RULES_PATH),
        "total_beats": len(beats_out),
        "final_url": final_url,
        "agent": detect_agent(),
        "publish": publish,
        "beats": beats_out,
    }


def _sketch_lines(item: dict[str, Any]) -> list[str]:
    """Report lines pointing the agent at a note's marked-up frame (open the image before fixing)."""
    out = []
    if item.get("sketch_path"):
        out.append(f"    sketch: {item['sketch_path']}  (open it: the reviewer drew on this frame)")
    if item.get("marks"):
        out.append(f"    marks: {marks_text(item['marks'])}  (fractions of the frame from top left)")
    return out


def _note_label(item: dict[str, Any]) -> str:
    """``QUESTION picture/timing (open)``: the type leads when it isn't a plain fix."""
    head = f"{item['type'].upper()} " if item.get("type", "fix") != "fix" else ""
    return f"{head}{item['stage']}/{item['kind']} ({item['state']})"


def _note_when(t: float, whole: bool | None = False) -> str:
    """A note's time as m:ss.s; an unstamped note (t=0) usually means the whole beat."""
    if whole:
        return "whole beat"
    if not t:
        return "0:00.0 whole beat?"
    m, sec = divmod(t, 60)
    return f"{int(m)}:{sec:04.1f}"


def open_notes_report(ep_id_or_slug: str, *, stage: str | None = None, out_root: Path | None = None) -> str:
    """Markdown list of open/fixed note items with what was said and done at each time."""
    state = build_review_state(ep_id_or_slug, out_root=out_root)
    ep_id = state["episode"]["id"]
    lines = [
        f"# Open review notes: {ep_id}",
        "House rules: docs/tutorials/review_rules.md. Reply per note: "
        f'notes {ep_id} --fixed n3="what changed; check b02 4.1s". A question gets an answer, not a fix.',
    ]
    for b in state["beats"]:
        items = [i for i in b["items"] if i["state"] != "done" and (stage is None or i["stage"] == stage)]
        if not items:
            continue
        lines.append(
            f"\n## {b['id']}  (script: {b['script_status']}, voice: {b['voice_status']}, picture: {b['status']})"
        )
        for i in items:
            lines.append(f"- {i['id']} [{_note_when(i['t'], i.get('whole'))}] {_note_label(i)}: {i['text']}")
            if i.get("said"):
                lines.append(f"    said:  {i['said']}")
            if i.get("doing"):
                lines.append(f"    doing: {i['doing']}")
            if i.get("fix"):
                lines.append(f"    fix:   {i['fix']}")
            lines.extend(_sketch_lines(i))
    if stage is None or stage == "publish":
        pub_items = [i for i in state["publish"]["items"] if i["state"] != "done"]
        if pub_items:
            lines.append(f"\n## publish  (status: {state['publish']['status']})")
            for i in pub_items:
                lines.append(f"- {i['id']} [{_note_when(i['t'], i.get('whole'))}] {_note_label(i)}: {i['text']}")
                if i.get("fix"):
                    lines.append(f"    fix:   {i['fix']}")
                lines.extend(_sketch_lines(i))
    if len(lines) == 2:
        lines.append("\nNo open notes.")
    return "\n".join(lines)


def render_review_html(ep: EpisodeSpec) -> str:
    """Render the self-contained Review Studio page (voice + picture stages)."""
    return (
        _REVIEW_HTML.replace("__TITLE__", html.escape(ep.title))
        .replace("__SUBTITLE__", html.escape(ep.subtitle))
        .replace("__EP_ID_JSON__", json.dumps(ep.id))
    )


_REVIEW_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>Review Studio — __TITLE__</title>
<style>
  :root {
    --bg:#111319; --panel:#181c24; --card:#1e2330; --border:#2c3345; --text:#eef1f8; --muted:#98a2b8;
    --green:#4ade80; --green-bg:rgba(74,222,128,.14); --amber:#fbbf24; --amber-bg:rgba(251,191,36,.15);
    --blue:#60a5fa; --blue-bg:rgba(96,165,250,.15); --slate:#94a3b8; --slate-bg:rgba(148,163,184,.14);
    --red:#f87171; --accent:#f97316;
    --mono:ui-monospace,SFMono-Regular,Menlo,Monaco,Consolas,monospace;
    --sans:Inter,-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;
  }
  * { box-sizing:border-box; }
  body { margin:0; font-family:var(--sans); background:var(--bg); color:var(--text); line-height:1.5; }
  .topbar { position:sticky; top:0; z-index:50; background:rgba(17,19,25,.95); backdrop-filter:blur(10px);
    border-bottom:1px solid var(--border); padding:12px 24px; }
  .topbar-inner { max-width:1320px; margin:0 auto; display:flex; flex-wrap:wrap; gap:12px; align-items:center; justify-content:space-between; }
  .brand h1 { margin:0; font-size:1.1rem; } .brand p { margin:2px 0 0; font-size:.82rem; color:var(--muted); }
  .row { display:flex; flex-wrap:wrap; gap:8px; align-items:center; }
  .progress-wrap { width:150px; height:8px; border-radius:99px; background:#272d3d; overflow:hidden; }
  .progress-bar { height:100%; width:0; background:linear-gradient(90deg,#4ade80,#22d3ee); transition:width .25s; }
  .btn { background:var(--card); color:var(--text); border:1px solid var(--border); border-radius:8px; padding:5px 10px;
    font-size:.8rem; font-weight:600; cursor:pointer; }
  .btn:hover { border-color:#64748b; } .btn:disabled { opacity:.45; cursor:not-allowed; }
  .btn.active { background:#2d364b; border-color:var(--blue); color:#fff; }
  .btn.stage { font-size:.9rem; padding:6px 14px; }
  /* ---- polish & layout v2 ---- */
  body { background:radial-gradient(1200px 500px at 10% -10%, rgba(96,165,250,.07), transparent 60%),
    radial-gradient(900px 400px at 100% 0%, rgba(249,115,22,.06), transparent 60%), var(--bg); background-attachment:fixed; }
  .topbar { padding:10px 24px 8px; box-shadow:0 1px 0 rgba(255,255,255,.02), 0 8px 24px rgba(0,0,0,.25); }
  .topbar::after { content:""; position:absolute; left:0; right:0; bottom:-1px; height:1px;
    background:linear-gradient(90deg, transparent, rgba(96,165,250,.5), rgba(249,115,22,.5), transparent); }
  .topbar-inner { flex-wrap:nowrap; }
  .topbar-sub { max-width:1320px; margin:8px auto 0; display:flex; flex-wrap:wrap; gap:8px; justify-content:space-between; align-items:center; }
  .brand { min-width:0; } .brand h1 { white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
  .stepper { display:flex; align-items:center; gap:4px; background:rgba(255,255,255,.03); border:1px solid var(--border);
    border-radius:12px; padding:4px; }
  .stepper .arrow { color:#3b4357; font-size:1rem; }
  .step { position:relative; display:flex; align-items:center; gap:7px; background:transparent; border:1px solid transparent;
    color:var(--muted); border-radius:9px; padding:5px 12px 8px; cursor:pointer; font:inherit; font-weight:600; font-size:.88rem;
    transition:background .15s, color .15s, border-color .15s; }
  .step:hover { background:rgba(255,255,255,.04); color:var(--text); }
  .step.active { background:linear-gradient(180deg, #2a3348, #222a3b); border-color:#3d4a66; color:#fff; box-shadow:0 2px 10px rgba(0,0,0,.3); }
  .step .ic { font-size:1.05rem; } .step .lb { display:flex; flex-direction:column; line-height:1.1; text-align:left; }
  .step small { font-family:var(--mono); font-size:.64rem; font-weight:500; color:var(--muted); margin-top:2px; }
  .step.done small { color:var(--green); }
  .step .bar { position:absolute; left:10px; right:10px; bottom:3px; height:2px; border-radius:2px; background:#2a3142; overflow:hidden; }
  .step .bar i { display:block; height:100%; width:0; background:linear-gradient(90deg,#4ade80,#22d3ee); transition:width .3s; }
  .btn.next { white-space:nowrap; }
  .btn { transition:border-color .15s, background .15s, color .15s, transform .1s; }
  .btn:active:not(:disabled) { transform:translateY(1px); }
  .btn.ghost { background:transparent; }
  .chipf { border-radius:99px; padding:4px 11px; }
  .chipf .n { font-family:var(--mono); font-size:.68rem; color:var(--muted); margin-left:2px; }
  .chipf .n:empty { display:none; } .chipf.active .n { color:#bfdbfe; }
  .sub-summary { font-family:var(--mono); font-size:.7rem; color:var(--muted); margin-right:4px; }
  details.help { margin:0 0 12px; } details.help summary { cursor:pointer; color:var(--muted); font-size:.8rem; list-style:none; }
  details.help summary::-webkit-details-marker { display:none; }
  details.help summary:hover { color:var(--text); } details.help p { margin:6px 0 0; }
  .kbdhint kbd, .keygrid kbd { font-family:var(--mono); font-size:.72rem; background:#12151d; border:1px solid var(--border);
    border-bottom-width:2px; border-radius:5px; padding:0 5px; color:#e2e8f0; }
  .keygrid { display:grid; grid-template-columns:auto 1fr; gap:8px 14px; margin-top:12px; align-items:center; }
  .keygrid span { color:#cbd5e1; }
  .rules-box.keys { max-width:520px; }
  .card { transition:box-shadow .2s, border-color .2s; scroll-margin-top:120px; }
  .card:hover { border-color:#3a4358; }
  .card.focus { box-shadow:0 0 0 2px rgba(96,165,250,.45), 0 12px 32px rgba(0,0,0,.35); }
  .card.compact { display:flex; align-items:center; gap:10px; padding:8px 14px; margin-bottom:8px; cursor:pointer; opacity:.88; }
  .card.compact:hover { opacity:1; }
  .card.compact .idx { font-family:var(--mono); color:var(--muted); font-size:.78rem; }
  .card.compact .ttl { font-weight:600; font-size:.9rem; flex:1; min-width:0; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
  .card.compact .ok { color:var(--green); font-weight:700; }
  .card.compact .muted { color:var(--muted); font-size:.75rem; }
  .btn-approve.cta { background:linear-gradient(180deg,#22c55e,#16a34a); border-color:#4ade80; color:#04210f; box-shadow:0 4px 14px rgba(34,197,94,.25); }
  .btn-approve.cta:hover { filter:brightness(1.08); }
  .btn-changes:not(.active), .btn-pending:not(.active) { background:transparent; color:var(--muted); }
  .card .cp, .note .cp, .pub .cp { opacity:0; transition:opacity .15s; }
  .card:hover .cp, .note:hover .cp, .pub:hover .cp, .cp:focus-visible, .cp.ok { opacity:1; }
  .btn.sm { padding:2px 8px; font-size:.72rem; }
  /* mark-up layer */
  .markup-host { position:relative; }
  .markup-layer { position:absolute; z-index:30; border-radius:10px; overflow:hidden; cursor:crosshair;
    box-shadow:0 0 0 2px #ff3d68, 0 12px 40px rgba(0,0,0,.5); touch-action:none; }
  .markup-layer canvas { position:absolute; inset:0; width:100%; height:100%; }
  .markup-bar { position:absolute; top:8px; left:50%; transform:translateX(-50%); display:flex; gap:4px; align-items:center;
    background:rgba(17,19,25,.88); backdrop-filter:blur(8px); border:1px solid var(--border); border-radius:10px;
    padding:4px; cursor:default; white-space:nowrap; }
  .markup-bar .btn { padding:3px 9px; font-size:.74rem; }
  .markup-bar .btn.active { background:rgba(255,61,104,.18); border-color:#ff3d68; color:#fff; }
  .markup-bar .sep { width:1px; height:18px; background:var(--border); margin:0 2px; }
  .markup-bar .btn.done { background:#ff3d68; border-color:#ff6b8b; color:#fff; }
  .markup-tip { position:absolute; bottom:8px; left:50%; transform:translateX(-50%); font-size:.72rem; color:#fff;
    background:rgba(0,0,0,.55); padding:2px 8px; border-radius:6px; pointer-events:none; white-space:nowrap; }
  .sketch-chip { display:inline-flex; align-items:center; gap:4px; background:rgba(255,61,104,.12); border:1px solid #ff3d68;
    border-radius:8px; padding:2px 4px; }
  .sketch-chip img { height:26px; border-radius:4px; display:block; }
  .sketch-chip button { background:none; border:none; color:#fda4af; cursor:pointer; font-size:.8rem; padding:0 2px; }
  .sketch-chip:empty { display:none; }
  .btn.markup-btn { border-color:rgba(255,61,104,.5); }
  .note .sketch-thumb { display:block; margin-top:6px; max-width:220px; border-radius:6px; border:1px solid #ff3d68; cursor:zoom-in; }
  .chapter-heading { color:#9fb0cc; display:flex; align-items:center; gap:8px; }
  .chapter-heading::before { content:""; width:14px; height:2px; background:var(--accent); border-radius:2px; }
  .toast { border-radius:10px; box-shadow:0 10px 30px rgba(0,0,0,.4); }
  @media (max-width:1100px) { .topbar-inner { flex-wrap:wrap; } .step .lb small { display:none; } }
  .btn-approve.active { background:var(--green-bg); border-color:var(--green); color:var(--green); }
  .btn-changes.active { background:var(--amber-bg); border-color:var(--amber); color:var(--amber); }
  .btn-pending.active { background:var(--slate-bg); border-color:var(--slate); }
  .btn-accent { background:rgba(249,115,22,.16); border-color:var(--accent); color:#fed7aa; }
  main { max-width:1320px; margin:0 auto; padding:18px 24px 136px; }
  .tl-dock { position:fixed; left:0; right:0; bottom:0; z-index:40; background:rgba(15,17,23,.94);
    backdrop-filter:blur(10px); border-top:1px solid var(--border); padding:8px 18px 10px; }
  .tl-dock.collapsed .tl-track { display:none; }
  .tl-head { max-width:1320px; margin:0 auto 6px; display:flex; align-items:center; gap:10px; font-size:.78rem; }
  .tl-dock.collapsed .tl-head { margin-bottom:0; }
  .tl-now { font-weight:700; color:#e2e8f0; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
  .tl-time { font-family:var(--mono); color:var(--muted); margin-left:auto; white-space:nowrap; }
  .tl-track { max-width:1320px; margin:0 auto; display:flex; gap:3px; height:30px; align-items:stretch; }
  .tl-seg { position:relative; min-width:18px; border-radius:6px; border:1px solid var(--border); background:var(--card);
    cursor:pointer; overflow:hidden; display:flex; align-items:center; padding:0 6px; font-size:.7rem; font-family:var(--mono);
    color:#cbd5e1; transition:border-color .12s, transform .12s; }
  .tl-seg:hover { border-color:#93c5fd; transform:translateY(-1px); }
  .tl-seg.active { border-color:#fff; box-shadow:0 0 0 1px #fff; }
  .tl-seg.st-approved { background:rgba(34,197,94,.16); border-color:rgba(34,197,94,.45); }
  .tl-seg.st-changes { background:rgba(245,158,11,.18); border-color:rgba(245,158,11,.55); }
  .tl-seg.st-rebuilt { background:rgba(59,130,246,.2); border-color:rgba(59,130,246,.6); }
  .tl-seg .tl-fill { position:absolute; left:0; top:0; bottom:0; width:0%; background:rgba(255,255,255,.16); pointer-events:none; }
  .tl-seg .tl-ico { position:relative; z-index:1; margin-right:4px; font-size:.74rem; flex:0 0 auto; }
  .tl-seg .tl-lbl { position:relative; z-index:1; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
  .tl-seg .tl-dot { position:relative; z-index:1; margin-left:4px; width:7px; height:7px; border-radius:50%; flex:0 0 auto; }
  .tl-seg .tl-dot.open { background:var(--amber); } .tl-seg .tl-dot.fixed { background:var(--blue); }
  .tl-seg .tl-next { position:relative; z-index:1; margin-left:auto; padding-left:4px; color:#67e8f9; font-weight:700; font-size:.76rem; flex:0 0 auto; }
  .tl-seg.is-busy { border-color:var(--accent); animation:tlPulse 1.2s ease-in-out infinite; }
  .tl-seg.is-agent { border-color:#c084fc; background:rgba(192,132,252,.16); animation:tlAgentPulse 1.2s ease-in-out infinite; }
  @keyframes tlPulse { 0%,100%{ box-shadow:0 0 0 0 rgba(249,115,22,.45); } 50%{ box-shadow:0 0 0 3px rgba(249,115,22,.22); } }
  @keyframes tlAgentPulse { 0%,100%{ box-shadow:0 0 0 0 rgba(192,132,252,.5); } 50%{ box-shadow:0 0 0 3px rgba(192,132,252,.22); } }
  .tl-legend { display:flex; gap:10px; color:var(--muted); font-size:.72rem; white-space:nowrap; }
  @media (max-width:1050px) { .tl-legend { display:none; } }
  .tl-tip { position:fixed; bottom:86px; z-index:45; width:270px; background:#141822; border:1px solid var(--border);
    border-radius:10px; padding:8px; box-shadow:0 12px 32px rgba(0,0,0,.55); pointer-events:none; display:none; font-size:.76rem; }
  .tl-tip img { width:100%; border-radius:6px; display:block; margin-bottom:6px; background:#090b10; }
  .tl-tip .tl-tip-t { font-weight:700; color:#f8fafc; margin-bottom:2px; }
  .tl-tip .tl-tip-n { color:var(--muted); display:-webkit-box; -webkit-line-clamp:2; -webkit-box-orient:vertical; overflow:hidden; }
  .grace-stack { position:fixed; right:18px; bottom:92px; z-index:44; display:flex; flex-direction:column; gap:6px; max-width:400px; }
  .grace-item { background:rgba(20,24,34,.96); border:1px solid var(--accent); border-radius:10px; padding:8px 10px;
    box-shadow:0 10px 28px rgba(0,0,0,.5); font-size:.78rem; }
  .grace-row { display:flex; align-items:center; gap:8px; }
  .grace-txt { flex:1; color:#fed7aa; }
  .grace-bar { height:3px; background:var(--accent); border-radius:2px; margin-top:6px; transition:width .09s linear; }
  .help { color:var(--muted); font-size:.82rem; margin:0 0 14px; }
  .help kbd { font-family:var(--mono); background:var(--card); border:1px solid var(--border); border-radius:4px; padding:0 4px; }
  details.fullcut { background:var(--panel); border:1px solid var(--border); border-radius:12px; padding:10px 14px; margin-bottom:18px; }
  .fullcut video { width:100%; max-height:520px; margin-top:10px; border-radius:8px; background:#000; }
  .chapter-heading { margin:18px 0 8px; padding-bottom:6px; border-bottom:1px solid var(--border); font-size:.95rem;
    color:#cbd5e1; text-transform:uppercase; letter-spacing:.04em; }
  .card { display:grid; grid-template-columns:minmax(340px,52%) 1fr; gap:18px; background:var(--panel);
    border:1px solid var(--border); border-left-width:4px; border-radius:14px; padding:14px; margin-bottom:14px; }
  .card.st-approved { border-left-color:var(--green); } .card.st-changes { border-left-color:var(--amber); }
  .card.st-rebuilt { border-left-color:var(--blue); } .card.st-pending { border-left-color:var(--slate); }
  @media (max-width:920px) { .card { grid-template-columns:1fr; } }
  video.media { width:100%; border-radius:10px; background:#090b10; display:block; }
  audio.media { width:100%; display:block; }
  .nomedia { padding:28px; text-align:center; color:var(--muted); border:1px dashed var(--border); border-radius:10px; }
  .words { margin-top:8px; font-size:.86rem; line-height:1.9; }
  .words span { cursor:pointer; padding:1px 2px; border-radius:4px; }
  .words span:hover { background:#2d364b; } .words span.now { background:var(--blue-bg); color:#fff; }
  textarea.narr { width:100%; min-height:96px; resize:vertical; background:#12151d; color:var(--text);
    border:1px solid var(--border); border-radius:8px; padding:8px 10px; font:inherit; font-size:.9rem; margin-top:8px; }
  .head { display:flex; flex-wrap:wrap; gap:8px; justify-content:space-between; align-items:center; margin-bottom:6px; }
  .title { margin:0; font-size:1rem; font-weight:700; }
  .pill { font-family:var(--mono); font-size:.7rem; padding:2px 8px; border-radius:99px; background:var(--card);
    border:1px solid var(--border); color:var(--muted); white-space:nowrap; }
  .pill.approved { background:var(--green-bg); border-color:var(--green); color:var(--green); }
  .pill.changes { background:var(--amber-bg); border-color:var(--amber); color:var(--amber); }
  .pill.rebuilt { background:var(--blue-bg); border-color:var(--blue); color:var(--blue); }
  .pill.warn { border-color:var(--amber); color:var(--amber); } .pill.bad { border-color:var(--red); color:var(--red); }
  .director { font-size:.8rem; color:var(--muted); margin:0 0 8px; }
  .narration { background:var(--card); border:1px solid var(--border); border-radius:8px; padding:8px 10px; font-size:.88rem; margin-bottom:8px; }
  .notes { list-style:none; margin:8px 0; padding:0; display:flex; flex-direction:column; gap:6px; }
  .note { background:var(--card); border:1px solid var(--border); border-radius:8px; padding:6px 8px; font-size:.84rem; }
  .note.open { border-left:3px solid var(--amber); } .note.fixed { border-left:3px solid var(--blue); }
  .note.done { opacity:.55; }
  .note .ts { font-family:var(--mono); color:var(--blue); cursor:pointer; margin-right:6px; }
  .note .ctx { font-family:var(--mono); font-size:.72rem; color:var(--muted); margin-top:2px; }
  .note .fix { font-size:.78rem; color:#93c5fd; margin-top:2px; }
  .note .acts { float:right; display:flex; gap:4px; }
  .note .acts .btn { padding:1px 7px; font-size:.72rem; }
  details.resolved .notes { margin-top:6px; }
  .addnote { display:flex; gap:6px; align-items:center; flex-wrap:wrap; margin-top:6px; }
  .addnote input { flex:1; min-width:180px; background:#12151d; color:var(--text); border:1px solid var(--border);
    border-radius:8px; padding:6px 9px; font:inherit; font-size:.86rem; }
  .kind { font-size:.72rem; padding:2px 8px; }
  .stamp { font-family:var(--mono); font-size:.75rem; color:var(--blue); min-width:52px; }
  .job { font-family:var(--mono); font-size:.75rem; margin-top:6px; color:var(--muted); white-space:pre-wrap; }
  .job.failed { color:var(--red); }
  details.more { margin-top:8px; font-size:.78rem; color:var(--muted); }
  details.more ul { margin:6px 0 0; padding-left:18px; font-family:var(--mono); font-size:.72rem; }
  details.more textarea { width:100%; min-height:56px; background:#12151d; color:var(--text); border:1px solid var(--border);
    border-radius:8px; padding:6px; font:inherit; font-size:.8rem; }
  .pub { display:grid; grid-template-columns:minmax(320px,40%) 1fr; gap:20px; background:var(--panel);
    border:1px solid var(--border); border-left-width:4px; border-radius:14px; padding:16px; }
  .pub.st-approved { border-left-color:var(--green); } .pub.st-pending { border-left-color:var(--slate); }
  .pub.st-changes { border-left-color:var(--amber); } .pub.st-rebuilt { border-left-color:var(--blue); }
  @media (max-width:920px) { .pub { grid-template-columns:1fr; } }
  .pub img.thumb, .pub video { width:100%; border-radius:10px; background:#090b10; display:block; margin-bottom:10px; }
  .pub label { display:flex; justify-content:space-between; align-items:baseline; font-size:.8rem; color:var(--muted);
    margin:12px 0 4px; font-weight:600; text-transform:uppercase; letter-spacing:.03em; }
  .pub input[type=text], .pub textarea { width:100%; background:#12151d; color:var(--text); border:1px solid var(--border);
    border-radius:8px; padding:8px 10px; font:inherit; font-size:.92rem; }
  .pub input.big { font-size:1.05rem; font-weight:700; }
  .pub textarea.desc { min-height:300px; resize:vertical; font-size:.86rem; line-height:1.5; }
  .pub pre.preview { white-space:pre-wrap; background:#12151d; border:1px solid var(--border); border-radius:8px;
    padding:10px 12px; font-family:var(--sans); font-size:.85rem; max-height:420px; overflow:auto; margin:0; }
  .count { font-family:var(--mono); font-weight:400; text-transform:none; letter-spacing:0; }
  .count.warn { color:var(--amber); } .count.bad { color:var(--red); } .count.ok { color:var(--green); }
  .chips { display:flex; flex-wrap:wrap; gap:6px; margin-top:6px; }
  .chip { font-size:.78rem; padding:3px 9px; border-radius:99px; background:var(--card); border:1px solid var(--border);
    cursor:pointer; color:#cbd5e1; } .chip:hover { border-color:var(--blue); }
  .hint { font-size:.76rem; color:var(--muted); margin-top:4px; } .hint code { font-family:var(--mono); color:#cbd5e1; }
  canvas.wave { width:100%; height:64px; display:block; margin-top:6px; border-radius:8px; background:#12151d;
    border:1px solid var(--border); cursor:pointer; }
  .fullcut canvas.wave, .pub canvas.wave { height:80px; }
  .pub canvas.wave { margin:-4px 0 10px; }
  .cp { background:none; border:1px solid var(--border); color:var(--muted); border-radius:6px; font-size:.72rem;
    padding:0 6px; line-height:1.6; cursor:pointer; margin-left:6px; vertical-align:middle; font-family:var(--sans); }
  .cp:hover { color:#fff; border-color:var(--blue); } .cp.ok { color:var(--green); border-color:var(--green); }
  .cphead { display:flex; justify-content:space-between; align-items:center; }
  .check { background:var(--card); border:1px solid var(--border); border-radius:10px; padding:10px 12px; margin-top:12px; }
  .check h4 { margin:0; font-size:.9rem; }
  .check ul { list-style:none; margin:8px 0 0; padding:0; display:flex; flex-direction:column; gap:6px; }
  .check li { font-size:.8rem; display:grid; grid-template-columns:18px 1fr; gap:6px; }
  .check li .ic { font-weight:700; } .check li.pass .ic { color:var(--green); } .check li.warn .ic { color:var(--amber); }
  .check li.fail .ic { color:var(--red); } .check li.info .ic { color:var(--muted); }
  .check li .dt { color:var(--muted); font-size:.76rem; } .check .seek { color:var(--blue); cursor:pointer; font-family:var(--mono); }
  .pub select { background:#12151d; color:var(--text); border:1px solid var(--border); border-radius:8px; padding:5px 8px; font:inherit; font-size:.82rem; }
  .pub a.ytlink { color:var(--blue); font-weight:600; text-decoration:none; } .pub a.ytlink:hover { text-decoration:underline; }
  .toast { position:fixed; bottom:18px; left:50%; transform:translateX(-50%); background:#3b1d1d; border:1px solid var(--red);
    color:#fecaca; padding:8px 14px; border-radius:8px; font-size:.85rem; display:none; z-index:99; }
  .sb-grid { display:grid; grid-template-columns:repeat(auto-fill,minmax(175px,1fr)); gap:8px; }
  .sb-frame { margin:0; background:#12151d; border:1px solid var(--border); border-radius:9px; overflow:hidden; display:flex; flex-direction:column; }
  .sb-frame img { width:100%; aspect-ratio:16/9; object-fit:cover; display:block; cursor:zoom-in; background:#090b10; }
  .sb-cap { padding:5px 7px; font-size:.73rem; color:#cbd5e1; line-height:1.35; }
  .sb-cap .ts { font-family:var(--mono); color:var(--blue); margin-right:4px; }
  .sb-at { display:block; font-size:.69rem; color:var(--muted); margin-top:2px; font-style:italic; }
  .planned { list-style:none; margin:8px 0 0; padding:0; display:flex; flex-direction:column; gap:4px; }
  .planned li { background:#12151d; border:1px solid var(--border); border-radius:7px; padding:4px 8px; font-size:.78rem; color:#cbd5e1; }
  .planned li.setup { opacity:.6; }
  .planned .at { font-family:var(--mono); font-size:.71rem; color:var(--amber); margin-left:6px; }
  .sb-bar { display:flex; flex-wrap:wrap; gap:10px; align-items:center; justify-content:space-between;
    background:var(--panel); border:1px solid var(--border); border-radius:12px; padding:10px 14px; margin-bottom:14px; }
  .lightbox { position:fixed; inset:0; background:rgba(7,9,14,.88); display:none; align-items:center; justify-content:center;
    flex-direction:column; gap:10px; padding:24px; z-index:120; cursor:zoom-out; }
  .lightbox.open { display:flex; }
  /* Needs-you bar, stage dots, note types, house rules */
  .todo { background:var(--panel); border:1px solid var(--border); border-radius:12px; padding:10px 14px; margin-bottom:14px;
    display:flex; flex-direction:column; gap:6px; font-size:.84rem; }
  .todo .grp { display:flex; flex-wrap:wrap; gap:6px; align-items:center; }
  .todo .lbl { min-width:190px; color:var(--muted); } .todo .lbl b { color:var(--text); }
  .todo .dot { display:inline-block; width:8px; height:8px; border-radius:50%; margin-right:6px; }
  .todo .chip { font-family:var(--mono); font-size:.74rem; }
  .todo.clear { color:var(--green); border-color:rgba(74,222,128,.4); }
  .stages { display:inline-flex; gap:3px; } .sd { font-size:.78rem; height:22px; padding:0 6px; display:inline-flex; gap:3px;
    align-items:center; justify-content:center; border-radius:99px; border:1px solid var(--border); color:var(--muted); }
  .sd i { font-style:normal; font-size:.72rem; font-weight:700; }
  .sd.approved { background:var(--green-bg); border-color:var(--green); color:var(--green); }
  .sd.changes { background:var(--amber-bg); border-color:var(--amber); color:var(--amber); }
  .sd.rebuilt { background:var(--blue-bg); border-color:var(--blue); color:var(--blue); }
  .sd.cur { outline:1px solid #fff3; outline-offset:1px; }
  .warnline { font-size:.78rem; color:var(--amber); margin:0 0 8px; }
  .pill.q { background:rgba(192,132,252,.15); border-color:#c084fc; color:#d8b4fe; }
  .pill.chg { border-color:#64748b; color:#cbd5e1; }
  .pill.dim { opacity:.7; }
  .note.q.open { border-left-color:#c084fc; }
  .note .ts.beat { color:var(--muted); cursor:default; }
  .note .reply { font-size:.8rem; margin-top:4px; padding:4px 8px; border-radius:6px; background:var(--blue-bg); color:#bfdbfe; }
  .note .reply.none { background:var(--amber-bg); color:var(--amber); }
  .note .fix.prev { color:#fca5a5; } .note.done .fix { color:var(--muted); }
  .note.flash { animation:flash 1.4s ease-out; } @keyframes flash { 0% { box-shadow:0 0 0 3px var(--accent); } 100% { box-shadow:0 0 0 0 transparent; } }
  .ntype.active { background:var(--blue-bg); border-color:var(--blue); color:#fff; }
  .ntype.q.active { background:rgba(192,132,252,.18); border-color:#c084fc; }
  .addnote select { background:#12151d; color:var(--muted); border:1px solid var(--border); border-radius:8px; padding:4px 6px; font:inherit; font-size:.74rem; }
  .suggest { font-size:.78rem; margin-top:4px; display:flex; flex-direction:column; gap:3px; }
  .suggest .dup { color:#fcd34d; } .suggest .vague { color:var(--muted); } .suggest .btn { padding:0 7px; font-size:.72rem; margin-left:6px; }
  .rules-modal { position:fixed; inset:0; background:rgba(7,9,14,.8); display:none; align-items:flex-start; justify-content:center; z-index:110; padding:6vh 16px; }
  .rules-modal.open { display:flex; }
  .rules-box { background:var(--panel); border:1px solid var(--border); border-radius:14px; max-width:760px; width:100%; max-height:84vh; overflow:auto; padding:16px 20px; font-size:.86rem; }
  .rules-box h4 { margin:14px 0 4px; font-size:.95rem; } .rules-box h4:first-child { margin-top:0; }
  .rules-box div { margin:2px 0; color:#d6dbe6; } .rules-box code { font-family:var(--mono); font-size:.78rem; color:#cbd5e1; }
  .lightbox img { max-width:94vw; max-height:84vh; border-radius:10px; border:1px solid var(--border); box-shadow:0 20px 60px rgba(0,0,0,.6); }
  .lightbox .lb-cap { font-size:.86rem; color:#e2e8f0; text-align:center; }
  .job-banner { background:var(--panel); border:1px solid var(--blue); border-radius:12px; padding:10px 14px; margin-bottom:14px; }
  .job-banner.failed { border-color:var(--red); background:#241418; }
  .job-top { display:flex; align-items:center; justify-content:space-between; gap:12px; }
  .job-left { display:flex; align-items:center; gap:10px; font-size:.88rem; }
  .spinner { width:16px; height:16px; border:2.5px solid #334155; border-top-color:var(--blue); border-radius:50%;
    animation:spin .8s linear infinite; flex:none; }
  @keyframes spin { to { transform:rotate(360deg); } }
  .job-bar { position:relative; height:3px; background:#1e293b; border-radius:99px; overflow:hidden; margin-top:8px; }
  .job-bar::after { content:""; position:absolute; top:0; bottom:0; left:-40%; width:40%; background:var(--blue);
    border-radius:99px; animation:indet 1.4s ease-in-out infinite; }
  @keyframes indet { 0% { left:-40%; } 100% { left:100%; } }
  .job-log { margin:8px 0 0; font-family:var(--mono); font-size:.74rem; color:#fecaca; white-space:pre-wrap;
    max-height:120px; overflow:auto; }
</style>
</head>
<body>
<header class="topbar"><div class="topbar-inner">
  <div class="brand"><h1>Review Studio · __TITLE__</h1><p>__SUBTITLE__</p></div>
  <nav class="stepper">
    <button class="step stage" data-stage="script" title="M1: review script, planned actions and storyboard frames before voice (key 1)"><span class="ic">📝</span><span class="lb">Script<small data-stepcount="script"></small></span><span class="bar"><i data-stepbar="script"></i></span></button>
    <span class="arrow">›</span>
    <button class="step stage" data-stage="voice" title="M2: listen to each beat and lock the voice (key 2)"><span class="ic">🎙️</span><span class="lb">Voice<small data-stepcount="voice"></small></span><span class="bar"><i data-stepbar="voice"></i></span></button>
    <span class="arrow">›</span>
    <button class="step stage" data-stage="picture" title="M4: watch each recorded beat (key 3)"><span class="ic">🎬</span><span class="lb">Picture<small data-stepcount="picture"></small></span><span class="bar"><i data-stepbar="picture"></i></span></button>
    <span class="arrow">›</span>
    <button class="step stage" data-stage="publish" title="M6: YouTube title, description, tags and pinned comment (key 4)"><span class="ic">📣</span><span class="lb">Publish<small data-stepcount="publish"></small></span><span class="bar"><i data-stepbar="publish"></i></span></button>
  </nav>
  <button class="btn btn-accent next" id="nextStageBtn" style="display:none"></button>
</div>
<div class="topbar-sub">
  <div class="row" id="filters">
    <button class="btn chipf active" data-filter="all">All <span class="n" data-fcount="all"></span></button>
    <button class="btn chipf" data-filter="todo">To review <span class="n" data-fcount="todo"></span></button>
    <button class="btn chipf" data-filter="check" title="Beats where the agent marked notes fixed: check them">To check <span class="n" data-fcount="check"></span></button>
    <button class="btn chipf" data-filter="changes">Changes <span class="n" data-fcount="changes"></span></button>
    <button class="btn chipf" data-filter="approved">Approved <span class="n" data-fcount="approved"></span></button>
    <button class="btn chipf" id="autoAdv" title="When a beat ends, play the next one still to review">Auto-advance: Off</button>
  </div>
  <div class="row">
    <span id="summary" class="sub-summary">Loading…</span>
    <span id="jobsPill" class="pill" style="display:none"></span>
    <button class="btn ghost" id="rulesBtn" title="Standing preferences the agent follows on every beat (docs/tutorials/review_rules.md)">📌 House rules</button>
    <button class="btn ghost" id="keysBtn" title="Keyboard shortcuts (?)">⌨ Shortcuts</button>
    <select id="agentModel" title="Agent model (Auto: Flash for Script/Voice, Pro for Picture)" style="background:var(--card);color:var(--text);border:1px solid var(--border);border-radius:8px;padding:4px 6px;font-size:.78rem;">
      <option value="auto">Auto</option>
      <option value="flash">Flash</option>
      <option value="pro">Pro</option>
    </select>
    <button class="btn btn-accent" id="sendAgent" title="Send open notes directly to a coding agent">Send to Agent</button>
    <button class="btn ghost" id="copyNotes" title="Copy open notes as text (or run: python -m tools.tutorials notes EP)">Copy open notes</button>
    <button class="btn ghost" id="refresh" title="Reload">↻</button>
  </div>
</div></header>
<main>
  <div class="job-banner" id="jobBanner" style="display:none"></div>
  <details class="help" id="helpBox"><summary>ⓘ How to review this stage <span class="kbdhint">· press <kbd>?</kbd> for shortcuts</span></summary><p id="help"></p></details>
  <div class="todo" id="todoBar" style="display:none"></div>
  <div class="sb-bar" id="sbBar" style="display:none">
    <span class="hint" style="margin:0">Storyboard frames are captured offline from draft recordings using estimated word timing — no TTS needed.</span>
    <button class="btn btn-accent" id="buildAllFrames">🖼 Build all storyboard frames</button>
  </div>
  <details class="fullcut" id="fullcut" style="display:none"><summary>Full assembled video</summary><video id="fullVid" controls preload="metadata"></video><canvas class="wave" id="fullWave"></canvas></details>
  <div id="root"></div>
</main>
<div class="tl-tip" id="tlTip"></div>
<div class="grace-stack" id="graceStack"></div>
<div class="tl-dock" id="tlDock">
  <div class="tl-head">
    <button class="btn sm btn-accent" id="tlPlayAll" title="Preview the whole episode from the current beat">▶ Preview All</button>
    <span class="tl-now" id="tlNow">Timeline</span>
    <span class="tl-legend"><span>✓ Approved</span><span>↻ Reviewed</span><span>↩ Sendback</span><span>🤖 With agent</span><span>⏳ In progress</span><span style="color:#67e8f9">➜ Next stage</span></span>
    <span class="tl-time" id="tlTime">0:00 / 0:00</span>
    <button class="btn sm ghost" id="tlToggle" title="Collapse or expand timeline">▾</button>
  </div>
  <div class="tl-track" id="tlTrack"></div>
</div>
<div class="rules-modal" id="keysModal"><div class="rules-box keys"><b>Keyboard shortcuts</b>
  <div class="keygrid">
    <kbd>J</kbd> / <kbd>K</kbd><span>Next / previous beat</span>
    <kbd>Space</kbd><span>Play / pause the focused beat</span>
    <kbd>←</kbd> / <kbd>→</kbd><span>Back / forward 2 s</span>
    <kbd>,</kbd> / <kbd>.</kbd><span>Step back / forward one frame (paused)</span>
    <kbd>N</kbd><span>New note at the current time</span>
    <kbd>M</kbd><span>Mark up: draw a box, arrow or pen stroke on the paused frame</span>
    <kbd>A</kbd><span>Approve the focused beat, then go to the next one to review</span>
    <kbd>E</kbd><span>Open / fold the focused beat</span>
    <kbd>1</kbd>–<kbd>4</kbd><span>Script · Voice · Picture · Publish</span>
    <kbd>?</kbd><span>This list</span>
    <kbd>Esc</kbd><span>Leave the note box / close</span>
  </div></div></div>
<div class="rules-modal" id="rulesModal"><div class="rules-box"><div class="cphead"><b>House rules</b><span class="hint" id="rulesPath" style="margin:0"></span></div><div id="rulesBody">Loading…</div></div></div>
<div class="lightbox" id="lightbox"><img alt="Storyboard frame" /><div class="lb-cap"></div></div>
<div class="toast" id="toast"></div>
<script>
const EP_ID = __EP_ID_JSON__;
const qs = new URLSearchParams(location.search);
let stage = qs.get("stage") || localStorage.getItem("rs-stage") || "script";
if (!["script", "voice", "picture", "publish"].includes(stage)) stage = "script";
let filter = "all";
let autoAdv = false;
let S = null;            // state from /api/state
let JOBS = [];
const cardSig = {};      // beat id -> JSON signature of what the card shows
const seenJobs = new Map();
const BASE_TITLE = document.title;
let lastFailedJob = null;
let jobTicker = null;
let lastBannerSig = "";

function jobLabel(j) {
  return `${j.kind}${j.beat ? " · " + j.beat : ""}`;
}

function playDoneChime() {
  try {
    const AC = window.AudioContext || window.webkitAudioContext;
    if (!AC) return;
    const ctx = new AC();
    [523.25, 659.25].forEach((freq, idx) => {
      const osc = ctx.createOscillator(), gain = ctx.createGain();
      osc.type = "sine"; osc.frequency.value = freq;
      const t0 = ctx.currentTime + idx * 0.11;
      gain.gain.setValueAtTime(0.001, t0);
      gain.gain.exponentialRampToValueAtTime(0.08, t0 + 0.02);
      gain.gain.exponentialRampToValueAtTime(0.001, t0 + 0.22);
      osc.connect(gain); gain.connect(ctx.destination);
      osc.start(t0); osc.stop(t0 + 0.24);
    });
  } catch (e) {}
}

function notifyBrowser(title, body) {
  try {
    if ("Notification" in window && Notification.permission === "granted") {
      new Notification(title, {body});
    }
  } catch (e) {}
}

window.addEventListener("focus", () => {
  if (!JOBS.some((j) => j.state === "queued" || j.state === "running")) document.title = BASE_TITLE;
});

const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const fmt = (t) => { const m = Math.floor(t / 60); return `${m}:${(t % 60).toFixed(1).padStart(4, "0")}`; };
const statusOf = (b) => stage === "script" ? b.script_status : stage === "voice" ? b.voice_status : b.status;

function toast(msg) {
  const el = document.getElementById("toast");
  el.textContent = msg; el.style.display = "block";
  clearTimeout(toast._t); toast._t = setTimeout(() => (el.style.display = "none"), 4000);
}

async function api(path, body) {
  const res = await fetch(path, {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)});
  const data = await res.json();
  if (!res.ok || data.error) { toast(data.error || res.statusText); throw new Error(data.error); }
  return data;
}

async function fetchState(force) {
  S = await (await fetch("/api/state?t=" + Date.now())).json();
  render(force);
}

async function pollJobs() {
  try {
    const prev = JSON.stringify(JOBS.map((j) => [j.id, j.state, j.log || ""]));
    JOBS = (await (await fetch("/api/jobs")).json()).jobs;
    let anyDone = false, anyFailed = false;
    JOBS.forEach((j) => {
      const was = seenJobs.get(j.id);
      if (was === "queued" || was === "running") {
        if (j.state === "done") {
          anyDone = true;
          toastOk("✓ Done: " + jobLabel(j));
        } else if (j.state === "failed") {
          anyFailed = true;
          lastFailedJob = j;
          toast("✗ Failed: " + jobLabel(j));
          notifyBrowser("Review Studio · Failed", jobLabel(j) + " failed");
        }
      }
      seenJobs.set(j.id, j.state);
    });
    const busyNow = JOBS.some((j) => j.state === "queued" || j.state === "running");
    if (anyDone && !busyNow && !anyFailed) {
      const lastDone = [...JOBS].reverse().find((j) => j.state === "done");
      const label = lastDone ? jobLabel(lastDone) : "Stage";
      playDoneChime();
      notifyBrowser("Review Studio · Done", label + " finished");
      document.title = "✓ " + BASE_TITLE;
    }
    if (JSON.stringify(JOBS.map((j) => [j.id, j.state, j.log || ""])) !== prev) {
      const stateChanged = anyDone || anyFailed;
      const ytRunning = JOBS.some((j) => j.kind === "yt_auth" && j.state === "running");
      if (stateChanged || ytRunning) await fetchState(anyDone || anyFailed); else { header(); renderTimeline(); }
    } else if (JOBS.some((j) => j.kind === "yt_auth" && j.state === "running") && !(S?.publish?.youtube_auth?.pending_auth_url)) {
      await fetchState(false);
    }
  } catch (e) {}
  const busy = JOBS.some((j) => j.state === "queued" || j.state === "running");
  setTimeout(pollJobs, busy ? 1200 : 4000);
}

function header() {
  document.querySelectorAll("[data-stage]").forEach((b) => b.classList.toggle("active", b.dataset.stage === stage));
  const sa = document.getElementById("sendAgent");
  if (sa && S.agent) {
    const busy = JOBS.some((j) => j.kind === "agent" && (j.state === "queued" || j.state === "running"));
    sa.textContent = S.agent.available ? `Send to ${S.agent.label}` : "Send to Agent";
    sa.disabled = !S.agent.available || busy;
    sa.title = S.agent.available
      ? `Send open notes directly to ${S.agent.label}`
      : "No agent detected. Launch from Antigravity, install claude on PATH, or set PIXELREF_AGENT_CMD.";
  }
  document.getElementById("filters").style.display = stage === "publish" ? "none" : "";
  document.getElementById("autoAdv").style.display = stage === "script" ? "none" : "";
  const n = S.total_beats;
  STAGE_ORDER.forEach((s) => {
    const c = S.counts[s], done = n && c.approved === n;
    document.querySelector(`[data-stepcount="${s}"]`).textContent = done ? "✓ done" : `${c.approved}/${n}`;
    document.querySelector(`[data-stepbar="${s}"]`).style.width = `${n ? Math.round((c.approved / n) * 100) : 0}%`;
    document.querySelector(`.step[data-stage="${s}"]`).classList.toggle("done", !!done);
  });
  const pubOk = S.publish.status === "approved";
  document.querySelector('[data-stepcount="publish"]').textContent = pubOk ? "✓ done" : S.publish.status;
  document.querySelector('[data-stepbar="publish"]').style.width = pubOk ? "100%" : "0%";
  document.querySelector('.step[data-stage="publish"]').classList.toggle("done", pubOk);
  if (stage === "publish") {
    document.getElementById("summary").textContent = "";
  } else {
    const c = S.counts[stage];
    document.getElementById("summary").textContent = `${c.rebuilt} rebuilt · ${c.changes} changes · ${c.pending} pending`;
    const fc = {all: n, todo: 0, check: 0, changes: 0, approved: 0};
    S.beats.forEach((b) => {
      const st = statusOf(b);
      if (st !== "approved") fc.todo++;
      if (st === "changes") fc.changes++;
      if (st === "approved") fc.approved++;
      if (b.items.some((it) => it.stage === stage && it.state === "fixed")) fc.check++;
    });
    Object.entries(fc).forEach(([k, v]) => { const e = document.querySelector(`[data-fcount="${k}"]`); if (e) e.textContent = v || ""; });
  }
  const active = JOBS.filter((j) => j.state === "queued" || j.state === "running");
  const jp = document.getElementById("jobsPill");
  jp.style.display = active.length ? "" : "none";
  jp.textContent = active.map((j) => `${j.state === "running" ? "⟳" : "…"} ${j.kind} ${j.kind === "voice" ? "" : (j.beat || "all")}`).join("  ");
  const jb = document.getElementById("jobBanner");
  if (jb) {
    if (active.length) {
      lastFailedJob = null;
      const cur = active.find((j) => j.state === "running") || active[0];
      const queued = active.filter((j) => j !== cur);
      const qText = queued.length ? ` · +${queued.length} queued (${queued.map(jobLabel).join(", ")})` : "";
      const sig = `active:${cur.id}:${cur.state}:${cur.log || ""}:${queued.map((j) => j.id).join(",")}`;
      if (lastBannerSig !== sig) {
        lastBannerSig = sig;
        jb.className = "job-banner";
        jb.style.display = "";
        const logHtml = cur.log
          ? `<details open style="margin-top:8px"><summary class="hint" style="cursor:pointer;margin:0">Live progress log</summary><pre class="job-log">${esc(cur.log)}</pre></details>`
          : "";
        jb.innerHTML = `<div class="job-top"><div class="job-left"><div class="spinner"></div><div><b>Working in background:</b> ${esc(jobLabel(cur))}<span id="jobElapsed"></span>${esc(qText)}</div></div><span class="pill">Working…</span></div><div class="job-bar"></div>${logHtml}`;
      }
      const elSpan = jb.querySelector("#jobElapsed");
      if (elSpan) elSpan.textContent = cur.started ? ` (${Math.max(0, Math.round(Date.now() / 1000 - cur.started))}s)` : "";
      document.title = "⟳ " + BASE_TITLE;
      if (!jobTicker) jobTicker = setInterval(() => {
        const curNow = JOBS.find((j) => j.state === "running") || JOBS.find((j) => j.state === "queued");
        const sp = document.getElementById("jobElapsed");
        if (curNow && sp) sp.textContent = curNow.started ? ` (${Math.max(0, Math.round(Date.now() / 1000 - curNow.started))}s)` : "";
      }, 1000);
    } else {
      if (jobTicker) { clearInterval(jobTicker); jobTicker = null; }
      if (lastFailedJob) {
        const sig = `failed:${lastFailedJob.id}`;
        if (lastBannerSig !== sig) {
          lastBannerSig = sig;
          jb.className = "job-banner failed";
          jb.style.display = "";
          const retryBtn = lastFailedJob.kind === "agent" ? `<button class="btn btn-accent" id="retryJobErr">↻ Retry</button>` : "";
          jb.innerHTML = `<div class="job-top"><div class="job-left"><span>✗</span><div><b>Job failed:</b> ${esc(jobLabel(lastFailedJob))}</div></div><div class="row">${retryBtn}<button class="btn" id="dismissJobErr">Dismiss</button></div></div>${lastFailedJob.log ? `<pre class="job-log">${esc(lastFailedJob.log)}</pre>` : ""}`;
          jb.querySelector("#retryJobErr")?.addEventListener("click", () => { lastFailedJob = null; sendToAgent(); });
          jb.querySelector("#dismissJobErr")?.addEventListener("click", () => { lastFailedJob = null; header(); });
        }
      } else {
        lastBannerSig = "";
        jb.style.display = "none";
      }
    }
  }
  const nextMeta = {
    script: {next: "voice", label: "Next: Generate Voice →", title: "Run TTS voice generation for all beats and switch to Voice"},
    voice: {next: "picture", label: "Next: Record Draft Picture →", title: "Record & mux draft picture clips and switch to Picture"},
    picture: {next: "publish", label: "Next: Render Final & Publish →", title: "Record full 30fps video, assemble final cut, run upload check and switch to Publish"},
  }[stage];
  const nextBtn = document.getElementById("nextStageBtn");
  if (nextBtn) {
    if (nextMeta) {
      nextBtn.style.display = "";
      nextBtn.disabled = active.length > 0;
      nextBtn.textContent = active.length > 0 ? "⟳ Running stage…" : nextMeta.label;
      nextBtn.title = nextMeta.title;
    } else {
      nextBtn.style.display = "none";
    }
  }
  document.getElementById("help").innerHTML = stage === "publish"
    ? "Review the final cut, thumbnail, and YouTube text. Click in the note box to stamp the video time and leave feedback, " +
      "or click <b>Save</b> to write to <code>episode.yaml</code> and <code>youtube.md</code>. Approve when it's ready to post."
    : stage === "script"
    ? "Review the spoken script beside storyboard screenshots and planned actions before generating voice. Edit a beat and click " +
      "<b>Save script</b> (no TTS), or click any frame to zoom in. Approve once the flow reads well."
    : stage === "voice"
    ? "Listen to each beat. Click a word to jump to it. Edit the narration and <b>Save &amp; re-voice</b> to hear the change. " +
      "Approve once the voice is right: this locks the beat's length for recording."
    : "Watch each beat. Click in the note box: the video pauses and the time is stamped (or press <b>Whole beat</b>). " +
      "Pick <b>Fix</b>, <b>Change</b> or <b>Question</b>, type, <kbd>Enter</kbd>. Check the agent's fixes with <b>✓ Works</b> / <b>✗ Still wrong</b>; " +
      "<b>📌 Rule</b> makes a note a house rule for every beat. A beat can only be approved when it has no open notes.";
  const sbBar = document.getElementById("sbBar");
  sbBar.style.display = stage === "script" ? "" : "none";
  const sbBusy = active.some((j) => j.kind === "script" && !j.beat);
  const sbBtn = document.getElementById("buildAllFrames");
  if (sbBtn) {
    sbBtn.disabled = sbBusy;
    sbBtn.textContent = sbBusy ? "⟳ Building storyboard frames…" : "🖼 Build all storyboard frames";
  }
  const fc = document.getElementById("fullcut");
  fc.style.display = stage === "picture" && S.final_url ? "" : "none";
  if (stage === "publish" || stage === "script") fc.style.display = "none";
  if (S.final_url && document.getElementById("fullVid").getAttribute("src") !== S.final_url) {
    const fv = document.getElementById("fullVid");
    fv.setAttribute("src", S.final_url);
    attachWave(document.getElementById("fullWave"), fv, S.final_url, {marks: chapterMarks()});
  }
}

const helpBox = document.getElementById("helpBox");
helpBox.open = localStorage.getItem("rs-help") === "open";
helpBox.addEventListener("toggle", () => localStorage.setItem("rs-help", helpBox.open ? "open" : "closed"));

function visible(b) {
  const st = statusOf(b);
  if (filter === "all") return true;
  if (filter === "todo") return st !== "approved";
  if (filter === "check") return b.items.some((it) => it.stage === stage && it.state === "fixed");
  return st === filter;
}

function jobFor(b) {
  const kind = stage === "script" ? "script" : stage === "voice" ? "voice" : "picture";
  return [...JOBS].reverse().find((j) => j.kind === kind && (kind === "voice" || j.beat === b.id || (kind === "script" && !j.beat)));
}

function render(force) {
  if (!S) return;
  header();
  renderTimeline();
  const root = document.getElementById("root");
  if (stage === "publish") {
    if (!force && root.dataset.stage === "publish" && (pubDirty || root.contains(document.activeElement)
        || root.querySelector(".markup-layer, [data-busy]"))) return; // keep edits and unsent mark-up
    const job = checkJob(), yj = ytUploadJob(), aj = ytAuthJob();
    const sig = JSON.stringify([S.publish, S.final_url, job && [job.id, job.state], yj && [yj.id, yj.state], aj && [aj.id, aj.state]]);
    if (!force && root.dataset.stage === "publish" && sig === pubSig) return;   // don't restart the video for nothing
    pubSig = sig;
    document.getElementById("todoBar").style.display = "none";
    root.dataset.stage = "publish"; for (const k in cardSig) delete cardSig[k];
    root.innerHTML = ""; root.appendChild(buildPublish(S.publish));
    return;
  }
  renderTodo();
  if (force || root.dataset.stage !== stage) { root.innerHTML = ""; root.dataset.stage = stage; for (const k in cardSig) delete cardSig[k]; }
  let lastChapter = null;
  S.beats.forEach((b, i) => {
    let h = root.querySelector(`[data-chapter="${b.chapter}"]`);
    if (b.chapter !== lastChapter && !h) {
      h = document.createElement("h2"); h.className = "chapter-heading"; h.dataset.chapter = b.chapter;
      h.textContent = b.chapter_title; root.appendChild(h);
    }
    lastChapter = b.chapter;
    const job = jobFor(b);
    const sig = JSON.stringify([stage, b, job && [job.id, job.state], isCompact(b)]);
    let card = root.querySelector(`[data-card="${b.id}"]`);
    if (card && cardSig[b.id] === sig) { card.style.display = visible(b) ? "" : "none"; return; }
    if (card && card.contains(document.activeElement) && document.activeElement.tagName !== "BUTTON") return; // don't clobber typing
    if (card && (card.dataset.busy || card.querySelector(".markup-layer"))) return;   // unsent mark-up
    const oldM = card && card.querySelector(".media");
    const keep = oldM && oldM.currentTime > 0 ? {t: oldM.currentTime, rate: oldM.playbackRate} : null;
    const fresh = isCompact(b) ? buildCompact(b, i) : buildCard(b, i, job);
    const newM = keep && fresh.querySelector(".media");
    if (newM) {   // a rebuilt card (e.g. after adding a note) keeps its playhead and speed, paused, so review carries on
      const apply = () => { newM.currentTime = keep.t; newM.playbackRate = keep.rate; };
      newM.readyState >= 1 ? apply() : newM.addEventListener("loadedmetadata", apply, {once: true});
      fresh.querySelectorAll("[data-rate]").forEach((x) => x.classList.toggle("active", parseFloat(x.dataset.rate) === keep.rate));
    }
    if (b.id === focusId) fresh.classList.add("focus");
    fresh.addEventListener("mousedown", () => focusBeat(b.id), true);
    if (card) card.replaceWith(fresh); else root.appendChild(fresh);
    cardSig[b.id] = sig;
    fresh.style.display = visible(b) ? "" : "none";
  });
}

function buildCard(b, idx, job) {
  const st = statusOf(b);
  const items = b.items.filter((it) => it.stage === stage);
  const open = items.filter((it) => it.state === "open").length;
  const card = document.createElement("section");
  card.className = `card st-${st}`;
  card.dataset.card = b.id;
  card.dataset.cpScope = "";
  const kinds = S.note_kinds[stage];
  const isScript = stage === "script";
  const isVoice = stage === "voice";
  const mediaUrl = isVoice ? b.audio_url : b.media_url;
  const offset = isVoice ? b.audio_offset : 0;   // word times are beat-relative; the audio file starts after pause_before
  const media = !mediaUrl
    ? `<div class="nomedia">${isVoice ? "No audio yet: run tts" : "Not recorded yet: Rebuild draft"}</div>`
    : isVoice ? `<audio class="media" controls preload="metadata" src="${mediaUrl}"></audio>`
              : `<video class="media" controls preload="metadata" src="${mediaUrl}"></video>`;
  const words = b.words.map((w, i) => `<span data-w="${i}" data-t="${w.t}">${esc(w.w)}</span>`).join(" ");
  const jobHtml = job ? `<div class="job ${job.state === "failed" ? "failed" : ""}">${job.state === "running" ? "⟳ running…" :
      job.state === "queued" ? "… queued" : job.state === "failed" ? "✗ failed" + cpText(job.log || "", "Copy the log") + "\n" + esc(job.log) : "✓ rebuilt"}</div>` : "";
  const quality = b.quality === "draft" ? "DRAFT" : b.quality === "hq" ? "HQ" : "—";
  const sbFrames = b.sb_frames || [];
  const sbGrid = sbFrames.length
    ? `<div class="sb-grid">${sbFrames.map((f) => `<figure class="sb-frame">
        <img src="${f.url}" data-zoom="${f.url}" data-zoom-cap="${esc(`${b.id} · ${fmt(f.t)} · ${f.label}`)}" alt="${esc(f.label)}" loading="lazy" />
        <figcaption class="sb-cap"><span class="ts">${fmt(f.t)}</span>${esc(f.label)}${f.at ? `<span class="sb-at">at “${esc(f.at)}”</span>` : ""}</figcaption>
      </figure>`).join("")}</div>`
    : `<div class="nomedia">No storyboard frames yet — click <b>Build frames</b> to capture key screenshots</div>`;
  const mainPlanned = (b.planned || []).filter((p) => !p.setup);
  const setupPlanned = (b.planned || []).filter((p) => p.setup);
  const plannedHtml = mainPlanned.length
    ? `<ul class="planned">${mainPlanned.map((p) => `<li>${esc(p.summary)}${p.at ? `<span class="at">@ “${esc(p.at)}”</span>` : ""}</li>`).join("")}</ul>`
    : "";
  const setupHtml = setupPlanned.length
    ? `<details class="more"><summary>Setup actions (${setupPlanned.length})</summary><ul class="planned">${setupPlanned.map((p) => `<li class="setup">${esc(p.summary)}</li>`).join("")}</ul></details>`
    : "";

  const leftCol = isScript ? `
      ${sbGrid}
      <div class="row" style="margin-top:8px;justify-content:space-between">
        <div class="row">
          <span class="pill">${sbFrames.length} frame(s)</span>
          ${b.sb_stale ? '<span class="pill warn">script/actions changed — rebuild frames</span>' : ""}
        </div>
        <button class="btn btn-accent" data-rebuild>${sbFrames.length ? "⟳ Rebuild frames" : "🖼 Build frames"}</button>
      </div>
      ${jobHtml}
      ${plannedHtml}
      ${setupHtml}` : `
      ${media}
      ${mediaUrl ? '<canvas class="wave" data-wave title="Click to seek"></canvas>' : ""}
      ${isVoice ? `<div class="row" style="margin-top:8px;justify-content:space-between">
          <button class="btn ghost sm" data-edit-narr>✎ Edit narration</button>
          <div class="row">${b.voice_stale ? '<span class="pill warn">narration edited, not re-voiced yet</span>' : ""}
          <span class="pill">${esc(b.word_timing || "no timing")}</span>${cpBtn("textarea.narr", "Copy narration")}</div></div>
        <div class="narr-edit" ${b.voice_stale ? "" : "hidden"}>
          <textarea class="narr" spellcheck="true" style="margin-top:6px">${esc(b.narration)}</textarea>
          <div class="row" style="margin-top:6px"><button class="btn btn-accent" data-revoice disabled>Save &amp; re-voice</button>
          <span class="hint" style="margin:0">Re-voicing an approved beat sends voice and picture back to pending</span></div>
        </div>`
      : `<div class="row" style="margin-top:6px;justify-content:space-between">
          <div class="row"><button class="btn" data-rate="0.75">0.75×</button><button class="btn active" data-rate="1">1×</button>
          <button class="btn" data-rate="1.5">1.5×</button><button class="btn" data-loop>Loop</button></div>
          <button class="btn btn-accent" data-rebuild>⟳ Rebuild draft</button></div>`}
      ${jobHtml}
      <div class="words">${words}</div>`;

  const durLabel = isScript ? `~${(b.est_duration || 0).toFixed(1)}s` : `${b.duration.toFixed(1)}s`;
  const cueText = b.script_cue || b.director_note;

  card.innerHTML = `
    <div>${leftCol}</div>
    <div>
      <div class="head">
        <h3 class="title">${String(b.index).padStart(2, "0")}. ${esc(b.title)}${cpText(b.id, "Copy beat id")}</h3>
        <div class="row">${stageDots(b)}<span class="pill">${esc(b.id)}</span><span class="pill">${durLabel}</span>
          ${(isVoice || isScript) ? "" : `<span class="pill">${quality}</span>`}<span class="pill ${st}">${st.toUpperCase()}</span></div>
      </div>
      ${!isVoice && cueText ? `<p class="director">🎬 <span data-director>${esc(cueText)}</span>${cpBtn("[data-director]", "Copy stage direction")}</p>` : ""}
      ${isScript ? `<div class="cphead" style="margin-top:4px"><span class="hint">Spoken script</span>${cpBtn("textarea.narr", "Copy script")}</div>
        <textarea class="narr" spellcheck="true" style="margin-top:2px;margin-bottom:6px">${esc(b.narration)}</textarea>
        <div class="row" style="margin-bottom:10px">
          <button class="btn btn-accent" data-save-script disabled>Save script</button>
          <span class="hint" style="margin:0">Saves to <code>script.md</code> without running TTS</span>
        </div>`
      : !isVoice ? `<div class="narration"><div class="cphead"><span data-narr>${esc(b.narration)}</span>${cpBtn("[data-narr]", "Copy narration")}</div></div>` : ""}
      ${earlierWarning(b)}
      <div class="row">
        <button class="btn btn-approve ${st === "approved" ? "active" : open ? "" : "cta"}" data-status="approved" ${open ? `disabled title="${open} open note(s)"` : `title="Approve (A)"`}>✓ Approve</button>
        <button class="btn btn-changes ${st === "changes" ? "active" : ""}" data-status="changes">✎ Changes</button>
        <button class="btn btn-pending ${st === "pending" ? "active" : ""}" data-status="pending">○ Pending</button>
        ${st === "approved" ? `<button class="btn ghost sm" data-fold title="Fold this approved beat (E)">Fold ▴</button>` : ""}
      </div>
      <ul class="notes">${items.filter((it) => it.state !== "done").map(noteHtml).join("")}</ul>
      ${items.some((it) => it.state === "done") ? `<details class="more resolved"><summary>${items.filter((it) => it.state === "done").length} resolved note(s)</summary>
        <ul class="notes">${items.filter((it) => it.state === "done").map(noteHtml).join("")}</ul></details>` : ""}
      <div class="addnote">
        ${S.note_types.map((t) => `<button class="btn kind ntype ${t === "question" ? "q" : ""} ${t === "fix" ? "active" : ""}" data-type="${t}" title="${TYPE_HELP[t]}">${TYPE_LABEL[t]}</button>`).join("")}
        <button class="btn kind ntype" data-whole title="The note is about the whole beat, not one moment">⟷ Whole beat</button>
        ${!isVoice && !isScript && mediaUrl ? `<button class="btn kind markup-btn" data-markup title="Pause and draw on this frame: box, arrow, pen (M)">✏️ Mark up</button>` : ""}
        <span class="sketch-chip" data-sketchchip></span>
        <span class="stamp" data-stamp>@0:00.0</span>
        <select data-kindsel title="Area">${kinds.map((k) => `<option value="${k}">${k}</option>`).join("")}</select>
        <input type="text" placeholder="${TYPE_PLACEHOLDER.fix}" data-noteinput />
        <button class="btn sm btn-accent" data-add-send ${S.agent && S.agent.available ? "" : "disabled"} title="Save note and send to ${esc(S.agent && S.agent.available ? S.agent.label : "Agent")} right away (Ctrl+Enter)">🤖 Add &amp; Send</button>
      </div>
      <div class="suggest" data-suggest></div>
      <details class="more"><summary>Freeform notes${b.notes ? " ●" : ""}${cpBtn("[data-free]", "Copy freeform notes")}</summary><textarea data-free>${esc(b.notes)}</textarea></details>
      ${!isVoice && b.actions.length ? `<details class="more"><summary>Action timeline (${b.actions.length})${cpBtn("[data-actions]", "Copy action timeline")}</summary><ul data-actions>${
        b.actions.map((a) => `<li>${a.start_s.toFixed(2)}–${a.end_s.toFixed(2)}s ${esc(a.type)} ${esc(a.detail || "")}</li>`).join("")}</ul></details>` : ""}
    </div>`;

  const m = card.querySelector(".media");
  let stampT = 0, kind = kinds[0];
  const beatTime = () => (m ? m.currentTime + offset : 0);
  const seek = (t) => { if (m) { m.currentTime = Math.max(0, t - offset); m.play().catch(() => {}); } };

  card.querySelectorAll("[data-w]").forEach((el) => el.addEventListener("click", () => seek(parseFloat(el.dataset.t))));
  const wave = card.querySelector("[data-wave]");
  if (wave && m) attachWave(wave, m, mediaUrl, {
    offset, words: b.words, notes: items.filter((it) => it.state !== "done").map((it) => ({t: it.t, label: `${it.id} ${it.kind}: ${it.text}`})),
  });
  if (m) {
    const spans = [...card.querySelectorAll("[data-w]")];
    m.addEventListener("timeupdate", () => {
      const t = beatTime();
      let cur = -1;
      spans.forEach((sp, i) => { if (parseFloat(sp.dataset.t) <= t) cur = i; });
      spans.forEach((sp, i) => sp.classList.toggle("now", i === cur && !m.paused));
    });
    m.addEventListener("ended", () => {
      if (!autoAdv) return;
      const next = S.beats.slice(idx + 1).find((nb) => statusOf(nb) !== "approved" && visible(nb));
      const nm = next && document.querySelector(`[data-card="${next.id}"] .media`);
      if (nm) { nm.scrollIntoView({behavior: "smooth", block: "center"}); nm.play().catch(() => {}); }
    });
  }
  card.querySelectorAll("[data-ts]").forEach((el) => el.addEventListener("click", () => seek(parseFloat(el.dataset.ts))));
  card.querySelectorAll("[data-rate]").forEach((btn) => btn.addEventListener("click", () => {
    if (m) m.playbackRate = parseFloat(btn.dataset.rate);
    card.querySelectorAll("[data-rate]").forEach((x) => x.classList.toggle("active", x === btn));
  }));
  const loop = card.querySelector("[data-loop]");
  if (loop) loop.addEventListener("click", () => { if (m) { m.loop = !m.loop; loop.classList.toggle("active", m.loop); } });

  card.querySelectorAll("[data-status]").forEach((btn) => btn.addEventListener("click", async () => {
    if (btn.dataset.status === "approved") { await approveBeat(b.id); return; }
    cancelAutoNext(b.id, stage);
    await api("/api/review", {beat_id: b.id, stage, status: btn.dataset.status}); fetchState(false);
  }));
  const fold = card.querySelector("[data-fold]");
  if (fold) fold.addEventListener("click", () => { expanded.delete(stage + ":" + b.id); render(false); });
  const input = card.querySelector("[data-noteinput]");
  const stampEl = card.querySelector("[data-stamp]");
  const kindSel = card.querySelector("[data-kindsel]");
  const wholeBtn = card.querySelector("[data-whole]");
  const suggest = card.querySelector("[data-suggest]");
  let ntype = "fix", whole = false, sketch = null;
  const chip = card.querySelector("[data-sketchchip]");
  const setSketch = (res) => {
    sketch = res;
    if (res) card.dataset.busy = "1"; else delete card.dataset.busy;
    chip.innerHTML = res ? `<img src="${res.dataUrl}" alt="marked frame"><button title="Remove the mark-up">✕</button>` : "";
    input.placeholder = res ? "Say what's wrong in the marked area (Enter)" : TYPE_PLACEHOLDER[ntype];
    if (res) chip.querySelector("button").addEventListener("click", () => setSketch(null));
  };
  const markBtn = card.querySelector("[data-markup]");
  if (markBtn && m) markBtn.addEventListener("click", async () => {
    if (!whole) { stampT = beatTime(); showStamp(); }
    const res = await openMarkup(m);
    if (res) { setSketch(res); input.focus(); }
  });
  kindSel.addEventListener("change", () => { kind = kindSel.value; input.focus(); });
  card.querySelectorAll("[data-type]").forEach((btn) => btn.addEventListener("click", () => {
    ntype = btn.dataset.type; card.querySelectorAll("[data-type]").forEach((x) => x.classList.toggle("active", x === btn));
    input.placeholder = TYPE_PLACEHOLDER[ntype]; input.focus();
  }));
  const showStamp = () => (stampEl.textContent = whole ? "whole beat" : "@" + fmt(stampT));
  wholeBtn.addEventListener("click", () => { whole = !whole; wholeBtn.classList.toggle("active", whole); showStamp(); input.focus(); });
  input.addEventListener("focus", () => { if (m) m.pause(); if (!whole && !sketch) stampT = beatTime(); showStamp(); });
  let sgt = null;
  input.addEventListener("input", () => { clearTimeout(sgt); sgt = setTimeout(() => (suggest.innerHTML = suggestHtml(input.value)), 150); });
  suggest.addEventListener("click", async (ev) => {
    const r = ev.target.closest("[data-reopen]"), g = ev.target.closest("[data-goto-note]");
    if (r) { await api("/api/note_state", {ids: [r.dataset.reopen], state: "open"}); toastOk(`Reopened ${r.dataset.reopen}`);
      input.value = ""; suggest.innerHTML = ""; fetchState(false); }
    if (g) gotoNote(g.dataset.gotoNote);
  });
  async function submitNote(andSend) {
    if (!input.value.trim()) return;
    await api("/api/note", {beat_id: b.id, stage, kind, t: whole ? 0 : stampT, text: input.value.trim(), type: ntype, whole,
      sketch: sketch ? sketch.dataUrl : "", marks: sketch ? sketch.marks : []});
    input.value = ""; suggest.innerHTML = ""; setSketch(null); input.blur();
    await fetchState(false);
    if (andSend) await sendToAgent();
  }
  const addSendBtn = card.querySelector("[data-add-send]");
  if (addSendBtn) addSendBtn.addEventListener("click", () => submitNote(true));
  input.addEventListener("keydown", async (ev) => {
    if (ev.key === "Escape") { input.value = ""; suggest.innerHTML = ""; input.blur(); return; }
    if (ev.key !== "Enter") return;
    await submitNote(ev.ctrlKey || ev.metaKey);
  });
  card.querySelectorAll("[data-note-state]").forEach((btn) => btn.addEventListener("click", async () => {
    await api("/api/note_state", {ids: [btn.dataset.id], state: btn.dataset.noteState}); fetchState(false);
  }));
  const free = card.querySelector("[data-free]");
  let ft = null;
  free.addEventListener("input", () => { clearTimeout(ft); ft = setTimeout(() => api("/api/review", {beat_id: b.id, stage, notes: free.value}), 400); });

  const editNarr = card.querySelector("[data-edit-narr]");
  if (editNarr) editNarr.addEventListener("click", () => {
    const box = card.querySelector(".narr-edit"); box.hidden = !box.hidden;
    if (!box.hidden) box.querySelector("textarea").focus();
  });
  const narr = card.querySelector("textarea.narr");
  const revoice = card.querySelector("[data-revoice]");
  const saveScript = card.querySelector("[data-save-script]");
  if (narr && revoice) {
    narr.addEventListener("input", () => (revoice.disabled = narr.value.trim() === b.narration.trim()));
    revoice.addEventListener("click", async () => {
      revoice.disabled = true;
      await api("/api/narration", {beat_id: b.id, text: narr.value});
      narr.blur(); pollNow();
    });
  }
  if (narr && saveScript) {
    narr.addEventListener("input", () => (saveScript.disabled = narr.value.trim() === b.narration.trim()));
    saveScript.addEventListener("click", async () => {
      saveScript.disabled = true;
      await api("/api/narration", {beat_id: b.id, text: narr.value, revoice: false});
      narr.blur(); await fetchState(false);
    });
  }
  const rebuild = card.querySelector("[data-rebuild]");
  if (rebuild) rebuild.addEventListener("click", async () => { rebuild.disabled = true; await api("/api/rebuild", {beat_id: b.id, stage}); pollNow(); });
  return card;
}

// ---- Copy buttons ------------------------------------------------------------------------------
// <button class="cp" data-cp-text="…"> copies that text; data-cp="selector" copies the value/text of the
// element it names, looked up inside the nearest [data-cp-scope] (a card, a note, the publish panel).
const cpBtn = (sel, title = "Copy") => `<button class="cp" data-cp="${sel}" title="${esc(title)}">⧉</button>`;
const cpText = (text, title = "Copy") => `<button class="cp" data-cp-text="${esc(text)}" title="${esc(title)}">⧉</button>`;

async function copyText(text) {
  try { await navigator.clipboard.writeText(text); return true; } catch (e) {
    const ta = document.createElement("textarea"); ta.value = text; ta.style.position = "fixed"; ta.style.opacity = "0";
    document.body.appendChild(ta); ta.select();
    const ok = document.execCommand("copy"); ta.remove(); return ok;
  }
}

document.addEventListener("click", async (ev) => {
  const btn = ev.target.closest(".cp");
  if (!btn) return;
  ev.preventDefault(); ev.stopPropagation();
  let text = btn.dataset.cpText;
  if (text == null) {
    const scope = btn.closest("[data-cp-scope]") || document;
    const el = scope.querySelector(btn.dataset.cp);
    text = !el ? "" : (el.tagName === "TEXTAREA" || el.tagName === "INPUT") ? el.value : el.innerText;
  }
  const ok = await copyText(String(text).trim());
  btn.classList.toggle("ok", ok); btn.textContent = ok ? "✓" : "✗";
  setTimeout(() => { btn.classList.remove("ok"); btn.textContent = "⧉"; }, 1100);
});

// Chapter starts as markers: where each chapter's first beat begins in the cut.
function chapterMarks() {
  let t = 0, last = null; const marks = [];
  S.beats.forEach((b) => { if (b.chapter !== last) { marks.push({t, label: b.chapter_title}); last = b.chapter; } t += b.duration; });
  return marks;
}

// ---- Waveforms -------------------------------------------------------------------------------
// Decoded once per media URL (the ?v= in it changes when the file is rebuilt) and kept as peaks.
const PEAKS = new Map();
const WAVE_BINS = 3000;

function peaksFor(url) {
  if (PEAKS.has(url)) return PEAKS.get(url);
  const job = (async () => {
    const buf = await (await fetch(url)).arrayBuffer();
    const Ctx = window.OfflineAudioContext || window.webkitOfflineAudioContext;
    const audio = await new Ctx(1, 1, 22050).decodeAudioData(buf);
    const chans = [...Array(audio.numberOfChannels).keys()].map((c) => audio.getChannelData(c));
    const len = chans[0].length, step = Math.max(1, Math.floor(len / WAVE_BINS));
    const peaks = new Float32Array(Math.ceil(len / step));
    for (let i = 0; i < peaks.length; i++) {
      let mx = 0;
      for (const ch of chans) for (let j = i * step, e = Math.min(len, j + step); j < e; j++) { const v = Math.abs(ch[j]); if (v > mx) mx = v; }
      peaks[i] = mx;
    }
    let top = 0; peaks.forEach((v) => { if (v > top) top = v; });
    return {peaks, top: top || 1, duration: audio.duration};
  })();
  PEAKS.set(url, job);
  job.catch(() => PEAKS.delete(url));
  return job;
}

// opts: offset (media time = beat time - offset), words [{w,t}], notes [{t,label}], marks [{t,label}] (media time)
function attachWave(canvas, media, url, opts = {}) {
  const offset = opts.offset || 0, words = opts.words || [], notes = opts.notes || [], marks = opts.marks || [];
  let data = null, raf = 0, hoverX = -1;
  const g = canvas.getContext("2d");
  const draw = () => {
    const dpr = window.devicePixelRatio || 1, W = Math.max(1, canvas.clientWidth * dpr), H = Math.max(1, canvas.clientHeight * dpr);
    if (canvas.width !== W || canvas.height !== H) { canvas.width = W; canvas.height = H; }
    g.clearRect(0, 0, W, H);
    if (!data) { g.fillStyle = "#64748b"; g.font = `${11 * dpr}px sans-serif`; g.fillText("loading waveform…", 8 * dpr, H / 2); return; }
    const {peaks, top, duration} = data, mid = H / 2, played = (media.currentTime / duration) * W;
    for (let x = 0; x < W; x++) {
      const a = Math.floor((x / W) * peaks.length), b = Math.max(a + 1, Math.floor(((x + 1) / W) * peaks.length));
      let v = 0; for (let i = a; i < b && i < peaks.length; i++) if (peaks[i] > v) v = peaks[i];
      const h = Math.max(1, (v / top) * (mid - 3 * dpr));
      g.fillStyle = x < played ? "#60a5fa" : "#3b4a66";
      g.fillRect(x, mid - h, 1, h * 2);
    }
    const X = (t) => (t / duration) * W;
    g.fillStyle = "rgba(203,213,225,.55)";   // word starts
    words.forEach((w) => { const x = X(w.t - offset); if (x >= 0 && x <= W) g.fillRect(x, H - 6 * dpr, Math.max(1, dpr), 6 * dpr); });
    g.fillStyle = "#fbbf24";                // notes
    notes.forEach((n) => { const x = X(n.t - offset); g.beginPath(); g.moveTo(x - 5 * dpr, 0); g.lineTo(x + 5 * dpr, 0); g.lineTo(x, 7 * dpr); g.fill(); });
    g.font = `${10 * dpr}px sans-serif`;    // chapter marks
    marks.forEach((mk) => { const x = X(mk.t); g.fillStyle = "rgba(249,115,22,.85)"; g.fillRect(x, 0, Math.max(1, dpr), H);
      g.fillStyle = "#fed7aa"; g.fillText(mk.label, x + 3 * dpr, 11 * dpr); });
    g.fillStyle = "#ffffff"; g.fillRect(played, 0, Math.max(1, dpr), H);   // playhead
    if (hoverX >= 0) { g.fillStyle = "rgba(255,255,255,.35)"; g.fillRect(hoverX * dpr, 0, Math.max(1, dpr), H); }
  };
  const loop = () => { draw(); if (!media.paused) raf = requestAnimationFrame(loop); };
  media.addEventListener("play", () => { cancelAnimationFrame(raf); loop(); });
  ["pause", "seeked", "timeupdate"].forEach((ev) => media.addEventListener(ev, () => { if (media.paused) draw(); }));
  const at = (ev) => { const r = canvas.getBoundingClientRect(); return Math.min(1, Math.max(0, (ev.clientX - r.left) / r.width)); };
  canvas.addEventListener("click", (ev) => {
    if (!data) return;
    media.currentTime = at(ev) * data.duration; media.play().catch(() => {});
  });
  canvas.addEventListener("mousemove", (ev) => {
    hoverX = ev.clientX - canvas.getBoundingClientRect().left;
    if (data) {
      const t = at(ev) * data.duration, bt = t + offset;
      let word = ""; words.forEach((w) => { if (w.t <= bt) word = w.w; });
      const note = notes.find((n) => Math.abs(n.t - offset - t) < data.duration * 0.01);
      const mark = [...marks].reverse().find((mk) => mk.t <= t);
      canvas.title = `${fmt(bt)}${word ? ` · “${word}”` : ""}${mark ? ` · ${mark.label}` : ""}${note ? `\n${note.label}` : ""}`;
    }
    if (media.paused) draw();
  });
  canvas.addEventListener("mouseleave", () => { hoverX = -1; if (media.paused) draw(); });
  if (window.ResizeObserver) new ResizeObserver(() => draw()).observe(canvas);
  draw();
  peaksFor(url).then((d) => { data = d; draw(); }).catch(() => {
    g.clearRect(0, 0, canvas.width, canvas.height); g.fillStyle = "#64748b";
    g.fillText("no waveform (couldn't decode audio)", 8, canvas.height / 2);
  });
}

let pubDirty = false;
let pubSig = "";

function checkJob() { return [...JOBS].reverse().find((j) => j.kind === "check"); }
function ytAuthJob() { return [...JOBS].reverse().find((j) => j.kind === "yt_auth"); }
function ytUploadJob() { return [...JOBS].reverse().find((j) => j.kind === "yt_upload"); }

function checkBlocks(C) {
  if (!S.final_url) return "No final cut yet";
  if (!C) return "Run the upload check first";
  if (C.stale) return "The final cut changed: run the upload check again";
  if (C.overall === "fail") return "The upload check failed";
  return "";
}

function checkHtml(C) {
  const job = checkJob(), busy = job && (job.state === "queued" || job.state === "running");
  const icon = {pass: "✓", warn: "!", fail: "✗", info: "·"};
  const report = C ? [`Upload check ${S.episode.id}: ${C.overall.toUpperCase()} (${C.checked_at})`,
    ...C.checks.map((c) => `  ${icon[c.status]} ${c.label}: ${c.detail}`)].join("\n") : "";
  const head = !C ? '<span class="pill">not run yet</span>'
    : `<span class="pill ${C.stale ? "warn" : C.overall === "pass" ? "approved" : C.overall === "fail" ? "bad" : "changes"}">${
        C.stale ? "STALE: final cut changed" : C.overall.toUpperCase()}</span>`;
  const rows = C ? C.checks.map((c) => `<li class="${c.status}"><span class="ic">${icon[c.status]}</span><span><b>${esc(c.label)}</b>
      ${c.t != null ? `<span class="seek" data-seek="${c.t}" title="Play the final cut from here">▶ ${fmt(c.t)}</span>` : ""}
      <div class="dt">${esc(c.detail)}</div></span></li>`).join("") : "";
  return `<div class="check">
    <div class="cphead"><h4>📡 Upload check ${head}</h4>
      <span>${report ? cpText(report, "Copy the check report") : ""}
      <button class="btn" data-run-check ${busy || !S.final_url ? "disabled" : ""}>${busy ? "⟳ checking… (~40 s)" : C ? "Run again" : "Run check"}</button></span></div>
    ${job && job.state === "failed" && !C ? `<div class="job failed">✗ ${esc(job.log)}</div>` : ""}
    <ul>${rows}</ul>
    <p class="hint">Format, sync, loudness, lead-ins before each line, and every first word through a YouTube-style
      Opus/AAC re-encode. Approve needs a passing check of the current final cut. Then upload as <b>Unlisted</b> and listen once on YouTube.</p>
  </div>`;
}

function ytUploadHtml(P) {
  const auth = P.youtube_auth || {};
  const aj = ytAuthJob(), aBusy = aj && (aj.state === "queued" || aj.state === "running");
  const uj = ytUploadJob(), uBusy = uj && (uj.state === "queued" || uj.state === "running");
  const blocked = checkBlocks(P.check);
  const up = P.upload;
  const badge = !auth.has_client_secrets ? '<span class="pill">setup needed</span>'
    : !auth.ready ? '<span class="pill warn">not connected</span>'
    : '<span class="pill approved">connected</span>';
  let body = "";
  if (!auth.has_client_secrets) {
    body = `<p class="hint" style="margin-top:8px">One-time setup: in <b>Google Cloud Console</b> enable <b>YouTube Data API v3</b>,
        create an <b>OAuth Client ID (Desktop app)</b>, and paste the JSON below (saved locally under <code>build/tutorials/_youtube/</code>).</p>
      <textarea data-yt-json placeholder='{"installed":{"client_id":"…","client_secret":"…"}}' style="min-height:84px;font-family:var(--mono);font-size:.76rem;margin-top:6px"></textarea>
      <div class="row" style="margin-top:6px"><button class="btn btn-accent" data-yt-save>Save credentials</button></div>`;
  } else if (!auth.ready) {
    const pUrl = auth.pending_auth_url || "";
    body = `<p class="hint" style="margin-top:8px">Credentials saved. Authorize your YouTube channel once:</p>
      <div class="row" style="margin-top:6px">
        <button class="btn btn-accent" data-yt-auth ${aBusy ? "disabled" : ""}>${aBusy ? "⟳ Waiting for Google sign-in…" : "🔑 Connect YouTube account"}</button>
      </div>
      ${pUrl ? `<div style="margin-top:8px;padding:8px;background:#12151d;border:1px solid var(--border);border-radius:8px">
          <div class="cphead"><span class="hint" style="margin:0">Paste this link into any browser to sign in:</span>
            <span>${cpBtn("[data-yt-auth-url]", "Copy sign-in link")} <a class="ytlink" href="${esc(pUrl)}" target="_blank" rel="noopener" style="margin-left:6px;font-size:.78rem">Open ↗</a></span></div>
          <input type="text" readonly data-yt-auth-url value="${esc(pUrl)}" style="margin-top:4px;font-family:var(--mono);font-size:.74rem" />
        </div>` : ""}
      ${aj && aj.state === "failed" ? `<div class="job failed">✗ ${esc(aj.log)}</div>` : ""}`;
  } else {
    const defs = auth.defaults || {language: "en-AU", playlist: ""};
    const langOpts = [["en-AU", "English (Australia)"], ["en-US", "English (US)"], ["en-GB", "English (UK)"], ["en", "English"]];
    if (defs.language && !langOpts.some(([c]) => c === defs.language)) langOpts.unshift([defs.language, defs.language]);
    body = `<div class="row" style="margin-top:8px;justify-content:space-between">
        <div class="row">
          <select data-yt-privacy title="Visibility">
            <option value="unlisted" selected>Unlisted</option>
            <option value="private">Private</option>
            <option value="public">Public</option>
          </select>
          <select data-yt-lang title="Video &amp; captions language">
            ${langOpts.map(([code, lbl]) => `<option value="${esc(code)}" ${code === (defs.language || "en-AU") ? "selected" : ""}>${esc(lbl)}</option>`).join("")}
          </select>
          <label style="margin:0;text-transform:none;font-weight:400;display:flex;gap:4px;align-items:center"><input type="checkbox" data-yt-thumb checked /> Thumbnail</label>
          <label style="margin:0;text-transform:none;font-weight:400;display:flex;gap:4px;align-items:center"><input type="checkbox" data-yt-cap checked /> Captions (.srt)</label>
        </div>
        <button class="btn" data-yt-disconnect title="Remove saved YouTube token">Disconnect</button>
      </div>
      <div style="margin-top:6px">
        <input type="text" data-yt-playlist placeholder="Playlist URL or ID (optional, e.g. https://www.youtube.com/playlist?list=PL…)" value="${esc(defs.playlist || "")}" />
      </div>
      <div class="row" style="margin-top:8px">
        <button class="btn btn-accent" data-yt-upload ${uBusy || blocked ? "disabled" : ""}
          ${blocked ? `title="${esc(blocked)}"` : ""}>${uBusy ? "⟳ Uploading to YouTube…" : up ? "🚀 Upload new version" : "🚀 Upload to YouTube"}</button>
        ${blocked ? `<span class="hint" style="margin:0">${esc(blocked)}</span>` : ""}
      </div>
      ${uj && uj.state === "failed" ? `<div class="job failed">✗ ${esc(uj.log)}</div>` : ""}`;
  }
  const rec = up ? `<div style="margin-top:10px;padding-top:8px;border-top:1px solid var(--border);font-size:.82rem">
      <div class="row" style="justify-content:space-between">
        <span><span class="pill approved">${esc(up.privacy.toUpperCase())}</span>
          <a class="ytlink" href="${esc(up.url)}" target="_blank" rel="noopener">${esc(up.url)}</a>
          ${cpText(up.url, "Copy YouTube URL")}</span>
        <span>
          ${up.playlist_url && up.playlist_added ? `<a class="ytlink" href="${esc(up.playlist_url)}" target="_blank" rel="noopener" style="margin-right:10px">Playlist ↗</a>` : ""}
          <a class="ytlink" href="${esc(up.studio_url)}" target="_blank" rel="noopener">YouTube Studio ↗</a>
        </span>
      </div>
      <div class="hint">Uploaded ${esc(up.uploaded_at)} · Language: ${esc(up.language || "en-AU")} · Thumbnail: ${up.thumbnail_uploaded ? "✓" : "—"} · Captions: ${up.captions_uploaded ? "✓" : "—"}</div>
      ${(up.warnings || []).map((w) => `<div class="hint" style="color:var(--amber)">! ${esc(w)}</div>`).join("")}
    </div>` : "";
  return `<div class="check">
    <div class="cphead"><h4>📺 Upload to YouTube ${badge}</h4></div>
    ${body}${rec}
  </div>`;
}

function countClass(n, ideal, max) { return n > max ? "bad" : (ideal && n > ideal) ? "warn" : "ok"; }

function buildPublish(P) {
  pubDirty = false;
  const el = document.createElement("section");
  el.className = `pub st-${P.status}`;
  el.dataset.cpScope = "";
  const L = P.limits;
  const pubItems = P.items || [];
  const pubOpen = pubItems.filter((it) => it.state === "open").length;
  const pubKinds = S.note_kinds.publish || ["video", "thumbnail", "metadata", "audio"];
  const approveBlock = checkBlocks(P.check) || (pubOpen ? `${pubOpen} open publish note(s)` : "");
  el.innerHTML = `
    <div>
      ${P.thumbnail_url ? `<img class="thumb" src="${P.thumbnail_url}" alt="Thumbnail" />` : '<div class="nomedia">No thumbnail yet: run render</div>'}
      ${S.final_url ? `<video controls preload="metadata" src="${S.final_url}"></video><canvas class="wave" data-pubwave title="Click to seek"></canvas>`
                    : '<div class="nomedia">No final cut yet: run render</div>'}
      <div class="row" style="margin-top:8px">
        <button class="btn btn-approve ${P.status === "approved" ? "active" : ""}" data-pub-status="approved"
          ${approveBlock ? `disabled title="${esc(approveBlock)}"` : ""}>✓ Approve</button>
        <button class="btn btn-changes ${P.status === "changes" ? "active" : ""}" data-pub-status="changes">✎ Changes</button>
        <button class="btn btn-pending ${P.status === "pending" ? "active" : ""}" data-pub-status="pending">○ Pending</button>
        <span class="pill ${P.status}">${P.status.toUpperCase()}</span>
        <button class="btn btn-accent" data-pub-send-agent ${S.agent && S.agent.available ? "" : "disabled"} title="Send open notes directly to a coding agent">${S.agent && S.agent.available ? `Send to ${esc(S.agent.label)}` : "Send to Agent"}</button>
        <button class="btn ghost" data-pub-copy-notes title="Copy open notes as text to paste into chat">Copy open notes</button>
      </div>
      <p class="hint">Length ${fmt(P.total_duration)} · saved to <code>youtube.md</code> too</p>
      <ul class="notes">${pubItems.map(noteHtml).join("")}</ul>
      <div class="addnote">
        ${S.final_url ? `<button class="btn kind markup-btn" data-pub-markup title="Pause and draw on this frame: box, arrow, pen">✏️ Mark up</button>` : ""}
        <span class="sketch-chip" data-pub-sketchchip></span>
        <span class="stamp" data-pub-stamp>@0:00.0</span>
        ${pubKinds.map((k, i) => `<button class="btn kind ${i === 0 ? "active" : ""}" data-pub-kind="${k}">${k}</button>`).join("")}
        <input type="text" placeholder="Feedback on final cut, thumbnail, or metadata… (Enter to add)" data-pub-noteinput />
        <button class="btn sm btn-accent" data-pub-add-send ${S.agent && S.agent.available ? "" : "disabled"} title="Save note and send to ${esc(S.agent && S.agent.available ? S.agent.label : "Agent")} right away (Ctrl+Enter)">🤖 Add &amp; Send</button>
      </div>
      <details class="more"><summary>Freeform notes${P.notes ? " ●" : ""}${cpBtn("[data-pub-free]", "Copy freeform notes")}</summary><textarea data-pub-free>${esc(P.notes || "")}</textarea></details>
      ${checkHtml(P.check)}
      ${ytUploadHtml(P)}
      <label>Pinned comment ${cpBtn('[data-f="pinned"]', "Copy pinned comment")}</label>
      <input type="text" data-f="pinned" value="${esc(P.pinned)}" />
      <label>Tags <span class="count" data-count="tags"></span></label>
      <input type="text" data-f="tags" value="${esc(P.tags.join(", "))}" />
      <div class="row" style="margin-top:8px"><button class="btn" data-copy="tags">Copy tags</button></div>
    </div>
    <div>
      <label><span>Title ${cpBtn('[data-f="title"]', "Copy title")}</span><span class="count" data-count="title"></span></label>
      <input type="text" class="big" data-f="title" value="${esc(P.title)}" />
      <div class="chips" data-alts>${P.alternatives.map((t) => `<span><span class="chip" data-alt="${esc(t)}" title="Use this title">${esc(t)}</span>${cpText(t, "Copy this title")}</span>`).join("")}</div>
      <label><span>Description template ${cpBtn('[data-f="description"]', "Copy the template (with {placeholders})")}</span><span class="count" data-count="desc"></span></label>
      <textarea class="desc" data-f="description" spellcheck="true">${esc(P.description_template)}</textarea>
      <p class="hint"><code>{chapters}</code>, <code>{shortcuts}</code> and <code>{pinned}</code> fill in by themselves, so
        timestamps stay right after a re-cut. ${P.description_custom ? "" : "This is the generated default; it follows the episode until you change it."}
        <a href="#" data-reset style="color:var(--blue)">Reset to default</a></p>
      <div class="row" style="margin:10px 0 6px">
        <button class="btn btn-accent" data-save disabled>💾 Save</button>
        <button class="btn" data-copy="title">Copy title</button>
        <button class="btn" data-copy="description">Copy description</button>
      </div>
      <label><span>Preview (what gets pasted) ${cpBtn("[data-preview]", "Copy description")}</span>
        <span>Chapters ${cpText(P.chapters || "", "Copy just the chapter timestamps")}</span></label>
      <pre class="preview" data-preview></pre>
    </div>`;
  const f = (name) => el.querySelector(`[data-f="${name}"]`);
  const filled = () => {
    const chapters = P.chapters || "(chapter times appear once the voice is recorded: run tts)";
    return f("description").value.split("{chapters}").join(chapters).split("{shortcuts}").join(P.shortcuts_text)
      .split("{pinned}").join(f("pinned").value.trim()).trim();
  };
  const tagsText = () => f("tags").value.split(",").map((t) => t.trim()).filter(Boolean).join(", ");
  const update = () => {
    const t = f("title").value.length, d = filled().length, g = tagsText().length;
    const tc = el.querySelector('[data-count="title"]');
    tc.textContent = `${t} / ${L.title}${t > L.title_ideal && t <= L.title ? " · may be cut off on phones" : ""}`;
    tc.className = "count " + countClass(t, L.title_ideal, L.title);
    const dc = el.querySelector('[data-count="desc"]');
    dc.textContent = `${d} / ${L.description}`; dc.className = "count " + countClass(d, 0, L.description);
    const gc = el.querySelector('[data-count="tags"]');
    gc.textContent = `${g} / ${L.tags}`; gc.className = "count " + countClass(g, 0, L.tags);
    el.querySelector("[data-preview]").textContent = filled();
  };
  const dirty = () => { pubDirty = true; el.querySelector("[data-save]").disabled = false; update(); };
  el.querySelectorAll("[data-f]").forEach((x) => x.addEventListener("input", dirty));
  el.querySelectorAll("[data-alt]").forEach((chip) => chip.addEventListener("click", () => {
    const old = f("title").value; f("title").value = chip.dataset.alt; chip.dataset.alt = old; chip.textContent = old;
    const cp = chip.parentElement.querySelector(".cp"); if (cp) cp.dataset.cpText = old; dirty();
  }));
  el.querySelector("[data-reset]").addEventListener("click", (ev) => { ev.preventDefault(); f("description").value = P.default_description; dirty(); });
  el.querySelectorAll("[data-copy]").forEach((btn) => btn.addEventListener("click", async () => {
    const what = btn.dataset.copy;
    const text = what === "title" ? f("title").value.trim() : what === "tags" ? tagsText() : filled();
    await copyText(text);
    const label = btn.textContent; btn.textContent = "Copied!"; setTimeout(() => (btn.textContent = label), 1200);
  }));
  el.querySelector("[data-save]").addEventListener("click", async (ev) => {
    ev.target.disabled = true;
    const titles = [...el.querySelectorAll("[data-alt]")].map((c) => c.dataset.alt);
    await api("/api/publish", {title: f("title").value, titles, description: f("description").value,
                               pinned: f("pinned").value, tags: f("tags").value});
    pubDirty = false; toastOk("Saved to episode.yaml and youtube.md"); fetchState(true);
  });
  el.querySelectorAll("[data-pub-status]").forEach((btn) => btn.addEventListener("click", async () => {
    if (pubDirty && !confirm("You have unsaved changes. Change the status anyway?")) return;
    btn.blur();
    await api("/api/publish_status", {status: btn.dataset.pubStatus}); pubDirty = false; fetchState(true);
  }));
  let pubStampT = 0, pubKind = pubKinds[0];
  const pubInput = el.querySelector("[data-pub-noteinput]");
  const pubStampEl = el.querySelector("[data-pub-stamp]");
  const pv = el.querySelector("video"), pw = el.querySelector("[data-pubwave]");
  el.querySelectorAll("[data-pub-kind]").forEach((btn) => btn.addEventListener("click", () => {
    pubKind = btn.dataset.pubKind;
    el.querySelectorAll("[data-pub-kind]").forEach((x) => x.classList.toggle("active", x === btn));
    pubInput.focus();
  }));
  let pubSketch = null;
  const pubChip = el.querySelector("[data-pub-sketchchip]");
  const setPubSketch = (res) => {
    pubSketch = res;
    if (res) el.dataset.busy = "1"; else delete el.dataset.busy;
    pubChip.innerHTML = res ? `<img src="${res.dataUrl}" alt="marked frame"><button title="Remove the mark-up">✕</button>` : "";
    if (res) pubChip.querySelector("button").addEventListener("click", () => setPubSketch(null));
  };
  const pubMark = el.querySelector("[data-pub-markup]");
  if (pubMark && pv) pubMark.addEventListener("click", async () => {
    pubStampT = pv.currentTime; el.querySelector("[data-pub-stamp]").textContent = "@" + fmt(pubStampT);
    const res = await openMarkup(pv);
    if (res) { setPubSketch(res); pubInput.focus(); }
  });
  pubInput.addEventListener("focus", () => {
    if (pv) pv.pause();
    if (pubSketch) return;
    pubStampT = pv ? pv.currentTime : 0;
    pubStampEl.textContent = "@" + fmt(pubStampT);
  });
  async function submitPubNote(andSend) {
    if (!pubInput.value.trim()) return;
    await api("/api/note", {beat_id: "publish", stage: "publish", kind: pubKind, t: pubStampT, text: pubInput.value.trim(),
      sketch: pubSketch ? pubSketch.dataUrl : "", marks: pubSketch ? pubSketch.marks : []});
    setPubSketch(null);
    pubInput.value = ""; pubInput.blur();
    await fetchState(false);
    if (andSend) await sendToAgent();
  }
  const pubAddSendBtn = el.querySelector("[data-pub-add-send]");
  if (pubAddSendBtn) pubAddSendBtn.addEventListener("click", () => submitPubNote(true));
  pubInput.addEventListener("keydown", async (ev) => {
    if (ev.key === "Escape") { pubInput.value = ""; pubInput.blur(); return; }
    if (ev.key !== "Enter") return;
    await submitPubNote(ev.ctrlKey || ev.metaKey);
  });
  el.querySelectorAll("[data-ts]").forEach((x) => x.addEventListener("click", () => {
    if (!pv) return;
    pv.currentTime = Math.max(0, parseFloat(x.dataset.ts)); pv.play().catch(() => {});
  }));
  el.querySelectorAll("[data-note-state]").forEach((btn) => btn.addEventListener("click", async () => {
    btn.blur();
    await api("/api/note_state", {ids: [btn.dataset.id], state: btn.dataset.noteState}); fetchState(false);
  }));
  const pubSendAgent = el.querySelector("[data-pub-send-agent]");
  if (pubSendAgent) pubSendAgent.addEventListener("click", () => sendToAgent());
  const pubCopyNotes = el.querySelector("[data-pub-copy-notes]");
  if (pubCopyNotes) pubCopyNotes.addEventListener("click", async () => {
    document.getElementById("copyNotes").click();
    pubCopyNotes.textContent = "Copied!"; setTimeout(() => (pubCopyNotes.textContent = "Copy open notes"), 1400);
  });
  const pubFree = el.querySelector("[data-pub-free]");
  let pubFt = null;
  pubFree.addEventListener("input", () => {
    clearTimeout(pubFt);
    pubFt = setTimeout(() => api("/api/publish_status", {notes: pubFree.value}), 400);
  });
  const runChk = el.querySelector("[data-run-check]");
  if (runChk) runChk.addEventListener("click", async () => { runChk.disabled = true; await api("/api/upload_check", {}); pollNow(); });
  const ytSave = el.querySelector("[data-yt-save]");
  if (ytSave) ytSave.addEventListener("click", async () => {
    const raw = el.querySelector("[data-yt-json]").value.trim();
    if (!raw) return toast("Paste your Google OAuth client_secret.json first");
    ytSave.disabled = true;
    try { await api("/api/youtube_credentials", {json: raw}); toastOk("Saved YouTube OAuth credentials"); fetchState(true); }
    catch (e) { ytSave.disabled = false; }
  });
  const ytAuth = el.querySelector("[data-yt-auth]");
  if (ytAuth) ytAuth.addEventListener("click", async () => { ytAuth.disabled = true; await api("/api/youtube_auth", {}); pollNow(); setTimeout(() => fetchState(false), 600); });
  const ytDisc = el.querySelector("[data-yt-disconnect]");
  if (ytDisc) ytDisc.addEventListener("click", async () => { await api("/api/youtube_auth", {disconnect: true}); toastOk("Disconnected YouTube"); fetchState(true); });
  const ytUp = el.querySelector("[data-yt-upload]");
  if (ytUp) ytUp.addEventListener("click", async () => {
    if (pubDirty && !confirm("You have unsaved title/description changes. Upload anyway?")) return;
    ytUp.disabled = true;
    await api("/api/youtube_upload", {
      privacy: el.querySelector("[data-yt-privacy]").value,
      language: el.querySelector("[data-yt-lang]").value,
      playlist: el.querySelector("[data-yt-playlist]").value.trim(),
      thumbnail: el.querySelector("[data-yt-thumb]").checked,
      captions: el.querySelector("[data-yt-cap]").checked,
    });
    pollNow();
  });
  el.querySelectorAll("[data-seek]").forEach((x) => x.addEventListener("click", () => {
    const v = el.querySelector("video"); if (!v) return;
    v.currentTime = Math.max(0, parseFloat(x.dataset.seek) - 1.0); v.play().catch(() => {}); v.scrollIntoView({behavior: "smooth", block: "center"});
  }));
  if (pv && pw) attachWave(pw, pv, S.final_url, {
    marks: chapterMarks(),
    notes: pubItems.filter((it) => it.state !== "done").map((it) => ({t: it.t, label: `${it.id} ${it.kind}: ${it.text}`})),
  });
  update();
  return el;
}

function toastOk(msg) {
  const el = document.getElementById("toast");
  el.style.background = "#14301f"; el.style.borderColor = "var(--green)"; el.style.color = "#bbf7d0";
  toast(msg); setTimeout(() => { el.style.background = el.style.borderColor = el.style.color = ""; }, 4000);
}

function noteLine(it) {
  return `${it.id} [${noteWhen(it)}] ${it.type && it.type !== "fix" ? it.type.toUpperCase() + " " : ""}${it.stage}/${it.kind} (${it.state}): ${it.text}`;
}
function noteHtml(it) {
  const q = it.type === "question";
  const acts = it.state === "done"
    ? `<button class="btn" data-note-state="open" data-id="${it.id}">reopen</button>`
    : it.state === "fixed"
      ? `<button class="btn" data-note-state="done" data-id="${it.id}" title="${q ? "The answer is enough" : "The fix works"}">✓ ${q ? "Thanks" : "Works"}</button><button class="btn" data-note-state="open" data-id="${it.id}" title="Send it back to the agent">✗ ${q ? "Not answered" : "Still wrong"}</button>`
      : `<button class="btn" data-note-state="done" data-id="${it.id}" title="Drop this note">dismiss</button>` +
        (S && S.agent && S.agent.available ? `<button class="btn" data-send-now title="Send open notes to ${esc(S.agent.label)} now">🤖 Send</button>` : "");
  const rule = `<button class="btn" data-rule="${it.id}" title="Make this a house rule: the agent applies it to every beat and every episode">📌 Rule</button>`;
  const line = noteLine(it) +
    (it.said ? `\n    said: ${it.said}` : "") + (it.doing ? `\n    doing: ${it.doing}` : "") + (it.fix ? `\n    fix: ${it.fix}` : "") +
    (it.sketch_path ? `\n    sketch: ${it.sketch_path} (open it: the reviewer drew on this frame)` : "");
  const statePill = it.state === "open" ? `<span class="pill changes">${q ? "waiting for answer" : "open"}</span>`
    : it.state === "fixed" ? `<span class="pill rebuilt">${q ? "answered" : "fixed · check it"}</span>` : `<span class="pill">done</span>`;
  const reply = it.state === "fixed"
    ? (it.fix ? `<div class="reply"><b>${q ? "Answer" : "Agent's fix"}:</b> ${esc(it.fix.replace(/^answer:\s*/i, ""))}</div>`
              : `<div class="reply none">Marked fixed without saying what changed</div>`)
    : it.fix ? `<div class="fix ${it.state === "open" ? "prev" : ""}">${it.state === "open" ? "Previous fix didn't work: " : (q ? "answer: " : "fix: ")}${esc(it.fix)}</div>` : "";
  return `<li class="note ${it.state} ${q ? "q" : ""}" data-note-id="${it.id}"><span class="acts">${cpText(line, "Copy this note")}${acts}${rule}</span>
    ${it.whole ? `<span class="ts beat" title="About the whole beat">beat</span>` : `<span class="ts" data-ts="${it.t}">${fmt(it.t)}</span>`}
    ${q ? `<span class="pill q">? question</span>` : it.type === "change" ? `<span class="pill chg">change</span>` : ""}<span class="pill dim">${esc(it.kind)}</span>
    ${statePill} ${esc(it.text)}
    ${it.said ? `<div class="ctx">“${esc(it.said)}”${it.doing ? " · " + esc(it.doing) : ""}</div>` : ""}
    ${it.sketch_url ? `<img class="sketch-thumb" src="${it.sketch_url}" data-zoom="${it.sketch_url}" data-zoom-cap="${esc(`${it.id} · ${noteWhen(it)} · ${it.text}`)}" alt="Marked-up frame" loading="lazy">` : ""}
    ${reply}</li>`;
}

// ---- Mark-up: draw on the paused frame -----------------------------------------------------------
// Marks are fractions (0..1) of the frame, so the saved image (full video resolution) and the agent's
// "box x 0.52-0.70" text agree whatever size the player was on screen.
const MARK_COLOR = "#ff3d68";
function drawMarks(ctx, marks, w, h) {
  const lw = Math.max(3, w / 300);
  const pass = (style, width) => {
    ctx.strokeStyle = style; ctx.lineWidth = width; ctx.lineCap = "round"; ctx.lineJoin = "round";
    marks.forEach((mk) => {
      ctx.beginPath();
      if (mk.type === "box") {
        ctx.rect(Math.min(mk.x0, mk.x1) * w, Math.min(mk.y0, mk.y1) * h, Math.abs(mk.x1 - mk.x0) * w, Math.abs(mk.y1 - mk.y0) * h);
      } else if (mk.type === "arrow") {
        const x0 = mk.x0 * w, y0 = mk.y0 * h, x1 = mk.x1 * w, y1 = mk.y1 * h;
        const a = Math.atan2(y1 - y0, x1 - x0), hl = lw * 5;
        ctx.moveTo(x0, y0); ctx.lineTo(x1, y1);
        ctx.moveTo(x1, y1); ctx.lineTo(x1 - hl * Math.cos(a - 0.45), y1 - hl * Math.sin(a - 0.45));
        ctx.moveTo(x1, y1); ctx.lineTo(x1 - hl * Math.cos(a + 0.45), y1 - hl * Math.sin(a + 0.45));
      } else if (mk.type === "pen" && mk.pts.length) {
        ctx.moveTo(mk.pts[0][0] * w, mk.pts[0][1] * h);
        mk.pts.slice(1).forEach(([x, y]) => ctx.lineTo(x * w, y * h));
      }
      ctx.stroke();
    });
  };
  pass("rgba(0,0,0,.55)", lw + 3);
  pass(MARK_COLOR, lw);
}
function openMarkup(video) {
  return new Promise((resolve) => {
    video.pause();
    const hadControls = video.controls;
    video.controls = false;     // the player's own bar would sit under the drawing
    const host = video.parentElement;
    host.classList.add("markup-host");
    const vr = video.getBoundingClientRect(), hr = host.getBoundingClientRect();
    const layer = document.createElement("div");
    layer.className = "markup-layer";
    Object.assign(layer.style, {left: `${vr.left - hr.left}px`, top: `${vr.top - hr.top}px`, width: `${vr.width}px`, height: `${vr.height}px`});
    layer.innerHTML = `<canvas></canvas>
      <div class="markup-bar">
        <button class="btn active" data-tool="box" title="Box (B)">▭ Box</button>
        <button class="btn" data-tool="arrow" title="Arrow (A)">↗ Arrow</button>
        <button class="btn" data-tool="pen" title="Pen (P)">✎ Pen</button><span class="sep"></span>
        <button class="btn" data-act="undo" title="Undo (Ctrl+Z)">↶</button>
        <button class="btn" data-act="clear" title="Clear">Clear</button><span class="sep"></span>
        <button class="btn" data-act="cancel" title="Cancel (Esc)">Cancel</button>
        <button class="btn done" data-act="done" title="Attach to the note (Enter)">✓ Attach</button>
      </div>
      <div class="markup-tip">Drag to draw · B box · A arrow · P pen · Enter attach · Esc cancel</div>`;
    host.appendChild(layer);
    const cv = layer.querySelector("canvas"), ctx = cv.getContext("2d");
    const dpr = window.devicePixelRatio || 1;
    cv.width = Math.round(vr.width * dpr); cv.height = Math.round(vr.height * dpr);
    const marks = [];
    let tool = "box", cur = null;
    const redraw = () => {
      ctx.clearRect(0, 0, cv.width, cv.height);
      drawMarks(ctx, cur ? [...marks, cur] : marks, cv.width, cv.height);
    };
    const pos = (ev) => {
      const r = cv.getBoundingClientRect();
      return [Math.min(1, Math.max(0, (ev.clientX - r.left) / r.width)), Math.min(1, Math.max(0, (ev.clientY - r.top) / r.height))];
    };
    const setTool = (t) => { tool = t; layer.querySelectorAll("[data-tool]").forEach((b) => b.classList.toggle("active", b.dataset.tool === t)); };
    cv.addEventListener("pointerdown", (ev) => {
      try { cv.setPointerCapture(ev.pointerId); } catch (e) {}
      const [x, y] = pos(ev);
      cur = tool === "pen" ? {type: "pen", pts: [[x, y]]} : {type: tool, x0: x, y0: y, x1: x, y1: y};
    });
    cv.addEventListener("pointermove", (ev) => {
      if (!cur) return;
      const [x, y] = pos(ev);
      if (cur.type === "pen") cur.pts.push([x, y]); else { cur.x1 = x; cur.y1 = y; }
      redraw();
    });
    cv.addEventListener("pointerup", () => {
      if (!cur) return;
      const big = cur.type === "pen" ? cur.pts.length > 2 : Math.hypot(cur.x1 - cur.x0, cur.y1 - cur.y0) > 0.01;
      if (big) {
        if (cur.type === "pen" && cur.pts.length > 120) { const step = cur.pts.length / 120; cur.pts = cur.pts.filter((_, i) => i % Math.ceil(step) === 0); }
        marks.push(cur);
      }
      cur = null; redraw();
    });
    const close = (result) => {
      document.removeEventListener("keydown", onKey, true);
      layer.remove(); host.classList.remove("markup-host"); video.controls = hadControls;
      resolve(result);
    };
    const finish = () => {
      const w = video.videoWidth || cv.width, h = video.videoHeight || cv.height;
      const out = document.createElement("canvas"); out.width = w; out.height = h;
      const octx = out.getContext("2d");
      try { octx.drawImage(video, 0, 0, w, h); } catch (e) { octx.fillStyle = "#000"; octx.fillRect(0, 0, w, h); }
      drawMarks(octx, marks, w, h);
      close({dataUrl: out.toDataURL("image/jpeg", 0.9), marks: marks.map((mk) => ({...mk}))});
    };
    const onKey = (ev) => {
      const k = ev.key.toLowerCase();
      if (ev.key === "Escape") close(null);
      else if (ev.key === "Enter") finish();
      else if ((ev.ctrlKey || ev.metaKey) && k === "z") { marks.pop(); redraw(); }
      else if (k === "b") setTool("box");
      else if (k === "a") setTool("arrow");
      else if (k === "p") setTool("pen");
      else return;
      ev.preventDefault(); ev.stopPropagation();
    };
    document.addEventListener("keydown", onKey, true);
    layer.querySelector(".markup-bar").addEventListener("pointerdown", (ev) => ev.stopPropagation());
    layer.querySelectorAll("[data-tool]").forEach((b) => b.addEventListener("click", () => setTool(b.dataset.tool)));
    layer.querySelector('[data-act="undo"]').addEventListener("click", () => { marks.pop(); redraw(); });
    layer.querySelector('[data-act="clear"]').addEventListener("click", () => { marks.length = 0; redraw(); });
    layer.querySelector('[data-act="cancel"]').addEventListener("click", () => close(null));
    layer.querySelector('[data-act="done"]').addEventListener("click", finish);
  });
}

// ---- Focus, folding and keyboard ----------------------------------------------------------------
let focusId = null;
const expanded = new Set();     // "stage:beat" approved beats the reviewer opened
function isCompact(b) { return stage !== "publish" && statusOf(b) === "approved" && filter !== "approved" && !expanded.has(stage + ":" + b.id); }
function buildCompact(b, idx) {
  const card = document.createElement("section");
  card.className = "card compact st-approved";
  card.dataset.card = b.id;
  const items = b.items.filter((it) => it.stage === stage);
  const dur = stage === "script" ? `~${(b.est_duration || 0).toFixed(1)}s` : `${b.duration.toFixed(1)}s`;
  card.innerHTML = `<span class="ok">✓</span><span class="idx">${String(b.index).padStart(2, "0")}</span>
    <span class="ttl">${esc(b.title)}</span>${stageDots(b)}<span class="pill">${dur}</span>
    ${items.length ? `<span class="muted">${items.length} note${items.length > 1 ? "s" : ""} resolved</span>` : ""}
    <button class="btn ghost sm" title="Open (E)">Open ▾</button>`;
  card.addEventListener("click", () => { expanded.add(stage + ":" + b.id); focusId = b.id; render(false); });
  return card;
}
function visibleBeats() { return S.beats.filter((b) => { const c = document.querySelector(`[data-card="${b.id}"]`); return c && c.style.display !== "none"; }); }
function focusBeat(id, scroll) {
  focusId = id;
  document.querySelectorAll(".card.focus").forEach((c) => c.classList.remove("focus"));
  const c = id && document.querySelector(`[data-card="${id}"]`);
  if (c) {
    c.classList.add("focus");
    if (scroll) c.scrollIntoView({behavior: "smooth", block: "start"});
  }
  updateTimelineActive();
}
function nextToReview(afterId) {
  const i = S.beats.findIndex((b) => b.id === afterId);
  const order = [...S.beats.slice(i + 1), ...S.beats.slice(0, Math.max(0, i))];
  return order.find((b) => statusOf(b) !== "approved" && visible(b));
}
const graceTimers = new Map();
const sentNext = new Set();
function cancelAutoNext(beatId, fromStage) {
  const key = `${fromStage}:${beatId}`;
  const cur = graceTimers.get(key);
  if (!cur) return;
  clearInterval(cur.iv);
  cur.el.remove();
  graceTimers.delete(key);
  renderTimeline();
}
function scheduleAutoNext(beatId, fromStage) {
  const nextStage = fromStage === "script" ? "voice" : fromStage === "voice" ? "picture" : "";
  if (!nextStage) return;
  const label = nextStage === "voice" ? "generating voice" : "rendering draft picture";
  cancelAutoNext(beatId, fromStage);
  const stack = document.getElementById("graceStack");
  if (!stack) return;
  const el = document.createElement("div");
  el.className = "grace-item";
  el.innerHTML = `<div class="grace-row"><span class="grace-txt"></span>
    <button class="btn sm btn-accent" data-gnow>Send now</button>
    <button class="btn sm ghost" data-gcancel>Cancel</button></div><div class="grace-bar" style="width:100%"></div>`;
  stack.appendChild(el);
  const txt = el.querySelector(".grace-txt"), bar = el.querySelector(".grace-bar");
  const totalMs = 5000, started = Date.now();
  const fire = async () => {
    cancelAutoNext(beatId, fromStage);
    sentNext.add(`${fromStage}:${beatId}`);
    renderTimeline();
    await api("/api/rebuild", {beat_id: beatId, stage: nextStage});
    pollNow();
    toastOk(`Auto-queued ${label} for ${beatId}`);
  };
  const tick = () => {
    const left = Math.max(0, totalMs - (Date.now() - started));
    txt.textContent = `Auto-${label} for ${beatId} in ${Math.ceil(left / 1000)}s…`;
    bar.style.width = `${(left / totalMs) * 100}%`;
    if (left <= 0) fire();
  };
  const iv = setInterval(tick, 100);
  graceTimers.set(`${fromStage}:${beatId}`, {iv, el});
  el.querySelector("[data-gnow]").addEventListener("click", fire);
  el.querySelector("[data-gcancel]").addEventListener("click", () => cancelAutoNext(beatId, fromStage));
  tick();
  renderTimeline();
}
async function approveBeat(id) {
  const fromStage = stage;
  await api("/api/review", {beat_id: id, stage: fromStage, status: "approved"});
  expanded.delete(fromStage + ":" + id);
  await fetchState(false);
  const nxt = nextToReview(id);
  toastOk(nxt ? `✓ Approved · next: ${nxt.id}` : `✓ Approved · every beat is approved for ${fromStage}`);
  scheduleAutoNext(id, fromStage);
  if (nxt) setTimeout(() => focusBeat(nxt.id, true), 50);
}
const keysModal = document.getElementById("keysModal");
document.getElementById("keysBtn").addEventListener("click", () => keysModal.classList.add("open"));
keysModal.addEventListener("click", () => keysModal.classList.remove("open"));
document.addEventListener("keydown", (ev) => {
  if (document.querySelector(".markup-layer")) return;   // the mark-up layer has its own keys
  const tag = (ev.target.tagName || "").toLowerCase();
  if (ev.ctrlKey || ev.metaKey || ev.altKey || ["input", "textarea", "select"].includes(tag) || ev.target.isContentEditable) return;
  if (ev.key === "Escape") { keysModal.classList.remove("open"); return; }
  if (ev.key === "?") { keysModal.classList.toggle("open"); return; }
  const stageKey = {"1": "script", "2": "voice", "3": "picture", "4": "publish"}[ev.key];
  if (stageKey) { stage = stageKey; localStorage.setItem("rs-stage", stage); render(true); return; }
  if (!S || stage === "publish") return;
  const beats = visibleBeats();
  if (!beats.length) return;
  let i = beats.findIndex((b) => b.id === focusId);
  const card = focusId && document.querySelector(`[data-card="${focusId}"]`);
  const m = card && card.querySelector(".media");
  const k = ev.key.toLowerCase();
  if (k === "j" || k === "k") {
    i = i < 0 ? 0 : Math.min(beats.length - 1, Math.max(0, i + (k === "j" ? 1 : -1)));
    focusBeat(beats[i].id, true); ev.preventDefault();
  } else if (ev.key === " " && m) {
    ev.preventDefault(); m.paused ? m.play().catch(() => {}) : m.pause();
  } else if ((ev.key === "ArrowLeft" || ev.key === "ArrowRight") && m) {
    ev.preventDefault(); m.currentTime = Math.max(0, m.currentTime + (ev.key === "ArrowLeft" ? -2 : 2));
  } else if ((ev.key === "," || ev.key === ".") && m) {
    ev.preventDefault(); m.pause(); m.currentTime = Math.max(0, m.currentTime + (ev.key === "," ? -1 / 30 : 1 / 30));
  } else if (k === "n" && focusId) {
    ev.preventDefault();
    const b = S.beats.find((x) => x.id === focusId);
    if (b && isCompact(b)) { expanded.add(stage + ":" + b.id); render(false); }
    const inp = document.querySelector(`[data-card="${focusId}"] [data-noteinput]`);
    if (inp) inp.focus();
  } else if (k === "a" && focusId) {
    const b = S.beats.find((x) => x.id === focusId);
    if (!b || statusOf(b) === "approved") return;
    if (b.items.some((it) => it.stage === stage && it.state === "open")) { toast("This beat still has open notes"); return; }
    approveBeat(focusId);
  } else if (k === "m" && focusId) {
    const b = S.beats.find((x) => x.id === focusId);
    if (b && isCompact(b)) { expanded.add(stage + ":" + b.id); render(false); }
    const mb = document.querySelector(`[data-card="${focusId}"] [data-markup]`);
    if (mb) { ev.preventDefault(); mb.click(); }
  } else if (k === "e" && focusId) {
    const key = stage + ":" + focusId;
    expanded.has(key) ? expanded.delete(key) : expanded.add(key);
    render(false); focusBeat(focusId, false);
  }
});

// ---- Note helpers: types, whole beat, needs-you bar, duplicates, house rules -----------------------
const TYPE_LABEL = {fix: "Fix", change: "Change", question: "? Question"};
const TYPE_HELP = {fix: "Something is wrong", change: "It works, but do it differently", question: "Ask the agent; it answers instead of changing things"};
const TYPE_PLACEHOLDER = {
  fix: "What's wrong, and what should happen instead? (Enter)",
  change: "What should be different? (Enter)",
  question: "What do you want to know? (Enter)",
};
const STAGE_ORDER = ["script", "voice", "picture"];
const noteWhen = (it) => it.whole ? "whole beat" : fmt(it.t);
function stageStatuses(b) { return {script: b.script_status, voice: b.voice_status, picture: b.status}; }
function stageDots(b) {
  const m = stageStatuses(b);
  const icon = {script: "📝", voice: "🎙️", picture: "🎬"};
  const mark = {approved: "✓", changes: "✎", rebuilt: "⟳", pending: "○"};
  return `<span class="stages">${STAGE_ORDER.map((s) => `<span class="sd ${m[s]} ${s === stage ? "cur" : ""}" title="${s[0].toUpperCase() + s.slice(1)}: ${m[s]}">${icon[s]}<i>${mark[m[s]] || "○"}</i></span>`).join("")}</span>`;
}
function earlierWarning(b) {
  const i = STAGE_ORDER.indexOf(stage);
  if (i <= 0) return "";
  const m = stageStatuses(b), left = STAGE_ORDER.slice(0, i).filter((s) => m[s] !== "approved");
  const what = left.join(" and ");
  return left.length ? `<p class="warnline">⚠ ${what[0].toUpperCase() + what.slice(1)} not approved yet: a change there redoes this stage.</p>` : "";
}
function allNotes() {
  const out = [];
  S.beats.forEach((b) => b.items.forEach((it) => out.push({...it, beat: b.id})));
  (S.publish?.items || []).forEach((it) => out.push({...it, beat: "publish"}));
  return out;
}
function renderTodo() {
  const el = document.getElementById("todoBar");
  const notes = allNotes().filter((it) => it.stage === stage);
  const fixed = notes.filter((it) => it.state === "fixed");
  const qs_ = notes.filter((it) => it.state === "open" && it.type === "question");
  const open = notes.filter((it) => it.state === "open" && it.type !== "question");
  const ready = S.beats.filter((b) => statusOf(b) !== "approved" && !b.items.some((it) => it.stage === stage && it.state === "open"));
  const chips = (list) => list.map((it) => `<button class="chip" data-goto-note="${it.id}" title="${esc(it.beat + " · " + it.text)}">${it.id}</button>`).join("");
  const grp = (color, label, body) => `<div class="grp"><span class="lbl"><span class="dot" style="background:${color}"></span>${label}</span>${body}</div>`;
  let html = "";
  if (fixed.length) html += grp("var(--blue)", `<b>${fixed.length} to check</b> · agent says fixed`, chips(fixed));
  if (qs_.length) html += grp("#c084fc", `<b>${qs_.length} question${qs_.length > 1 ? "s" : ""}</b> · waiting for the agent`, chips(qs_));
  if (open.length) html += grp("var(--amber)", `<b>${open.length} open</b> · with the agent`, chips(open));
  if (ready.length) html += grp("var(--green)", `<b>${ready.length} ready to approve</b> · no open notes`,
    ready.map((b) => `<button class="chip" data-goto-beat="${b.id}">${b.id}</button>`).join(""));
  const allApproved = S.beats.every((b) => statusOf(b) === "approved");
  if (!html) html = allApproved ? `✓ Every beat is approved for ${stage}.` : "Nothing waiting on you.";
  el.className = "todo" + (html.startsWith("<") ? "" : " clear");
  if (el.dataset.sig !== html) { el.innerHTML = html; el.dataset.sig = html; }
  el.style.display = "";
}
function gotoNote(id) {
  const it = allNotes().find((n) => n.id === id);
  if (!it) return;
  if (it.stage !== stage && it.stage !== "publish") { stage = it.stage; localStorage.setItem("rs-stage", stage); render(true); }
  const card = document.querySelector(`[data-card="${it.beat}"]`);
  if (!card) return;
  card.style.display = "";
  card.scrollIntoView({behavior: "smooth", block: "center"});
  const li = card.querySelector(`[data-note-id="${id}"]`);
  if (li) { li.classList.remove("flash"); void li.offsetWidth; li.classList.add("flash"); }
  const m = card.querySelector(".media"), b = S.beats.find((x) => x.id === it.beat);
  if (m && !it.whole) m.currentTime = Math.max(0, it.t - (stage === "voice" ? b.audio_offset : 0));
}
const STOP = new Set(("the and but for with this that there here when then than from into out over just also very bit make sure " +
  "should would could can will are was were been being have has had its not dont doesnt does did you your they them what which " +
  "where how why some more less really actually please still again").split(" "));
function noteTokens(text) {
  return new Set((text.toLowerCase().replace(/colour/g, "color").match(/[a-z]{3,}/g) || [])
    .filter((w) => !STOP.has(w)).map((w) => w.replace(/(ing|ed|es|s)$/, "")));
}
function similarNote(text) {
  const a = noteTokens(text);
  if (a.size < 2) return null;
  let best = null;
  allNotes().forEach((it) => {
    const b = noteTokens(it.text);
    const shared = [...a].filter((w) => b.has(w)).length;
    const score = shared / Math.min(a.size, b.size || 1);
    if (shared >= 2 && score >= 0.6 && (!best || score > best.score)) best = {it, score};
  });
  return best && best.it;
}
function suggestHtml(text) {
  const out = [];
  const dup = similarNote(text);
  if (dup) {
    const where = `<b>${dup.id}</b> (${dup.beat}, ${dup.state})`;
    out.push(dup.state === "open"
      ? `<span class="dup">Already open: ${where} “${esc(dup.text)}”<button class="btn" data-goto-note="${dup.id}">Show</button></span>`
      : `<span class="dup">Looks like ${where} “${esc(dup.text)}”<button class="btn" data-reopen="${dup.id}">Reopen ${dup.id} instead</button>` +
        `<button class="btn" data-goto-note="${dup.id}">Show</button></span>`);
  }
  const words = text.trim() ? text.trim().split(/\s+/).length : 0;
  if (/\b(like this|this one|look like this)\b/i.test(text))
    out.push(`<span class="vague">The agent can't see what “this” is: describe it, or name the beat and time it should match.</span>`);
  else if (words && words < 5)
    out.push(`<span class="vague">Short note: say what's wrong and what you expect, so it's fixed in one round.</span>`);
  return out.join("");
}
document.addEventListener("click", async (ev) => {
  const g = ev.target.closest("#todoBar [data-goto-note]");
  if (g) { gotoNote(g.dataset.gotoNote); return; }
  const gb = ev.target.closest("[data-goto-beat]");
  if (gb) { const c = document.querySelector(`[data-card="${gb.dataset.gotoBeat}"]`); if (c) { c.style.display = ""; c.scrollIntoView({behavior: "smooth", block: "center"}); } return; }
  const r = ev.target.closest("[data-rule]");
  if (r) {
    const it = allNotes().find((n) => n.id === r.dataset.rule);
    if (!it) return;
    const res = await api("/api/rule", {text: it.text, source: `${EP_ID} ${it.id}`});
    if (res) { toastOk("📌 Added to house rules: the agent will apply it everywhere"); r.disabled = true; }
  }
});
function mdLite(src) {
  return esc(src).split("\n").map((l) => /^#{1,3} /.test(l) ? `<h4>${l.replace(/^#+ /, "")}</h4>` : !l.trim() ? "" :
    `<div>${l.replace(/\*\*(.+?)\*\*/g, "<b>$1</b>").replace(/\*(.+?)\*/g, "<i>$1</i>").replace(/`([^`]+)`/g, "<code>$1</code>")}</div>`).join("");
}
const rulesModal = document.getElementById("rulesModal");
document.getElementById("rulesBtn").addEventListener("click", async () => {
  rulesModal.classList.add("open");
  const d = await (await fetch("/api/rules")).json();
  document.getElementById("rulesPath").textContent = d.path;
  document.getElementById("rulesBody").innerHTML = d.text ? mdLite(d.text) : "No house rules yet. Use 📌 Rule on a note to add one.";
});
rulesModal.addEventListener("click", (ev) => { if (ev.target === rulesModal) rulesModal.classList.remove("open"); });
document.addEventListener("keydown", (ev) => { if (ev.key === "Escape") rulesModal.classList.remove("open"); });

function pollNow() { clearTimeout(pollNow._t); fetch("/api/jobs").then((r) => r.json()).then((d) => { JOBS = d.jobs; render(false); }); }

document.querySelectorAll("[data-stage]").forEach((btn) => btn.addEventListener("click", () => {
  stage = btn.dataset.stage; localStorage.setItem("rs-stage", stage); render(true);
}));
document.querySelectorAll("[data-filter]").forEach((btn) => btn.addEventListener("click", () => {
  filter = btn.dataset.filter;
  document.querySelectorAll("[data-filter]").forEach((x) => x.classList.toggle("active", x === btn));
  render(true);
}));
document.getElementById("autoAdv").addEventListener("click", (ev) => {
  autoAdv = !autoAdv; ev.target.textContent = `Auto-advance: ${autoAdv ? "On" : "Off"}`; ev.target.classList.toggle("active", autoAdv);
});
document.getElementById("refresh").addEventListener("click", () => fetchState(true));
document.getElementById("buildAllFrames").addEventListener("click", async () => {
  if ("Notification" in window && Notification.permission === "default") Notification.requestPermission().catch(() => {});
  await api("/api/rebuild", {stage: "script", beat_id: ""}); pollNow();
});
document.getElementById("nextStageBtn").addEventListener("click", async () => {
  if ("Notification" in window && Notification.permission === "default") Notification.requestPermission().catch(() => {});
  const btn = document.getElementById("nextStageBtn");
  btn.disabled = true;
  try {
    const res = await api("/api/next_stage", {stage});
    toastOk("Started next stage: " + res.next_stage);
    stage = res.next_stage;
    localStorage.setItem("rs-stage", stage);
    const u = new URL(location.href);
    u.searchParams.set("stage", stage);
    history.replaceState(null, "", u);
    render(true);
    pollNow();
  } catch (err) {
    btn.disabled = false;
  }
});
const lb = document.getElementById("lightbox");
document.addEventListener("click", (ev) => {
  const img = ev.target.closest("[data-zoom]");
  if (!img) return;
  lb.querySelector("img").src = img.dataset.zoom;
  lb.querySelector(".lb-cap").textContent = img.dataset.zoomCap || "";
  lb.classList.add("open");
});
lb.addEventListener("click", () => lb.classList.remove("open"));
document.addEventListener("keydown", (ev) => { if (ev.key === "Escape") lb.classList.remove("open"); });
async function sendToAgent(reqStage = "") {
  const modelSel = document.getElementById("agentModel");
  const model = modelSel ? modelSel.value : "auto";
  const body = {model};
  if (reqStage) body.stage = reqStage;
  const res = await api("/api/send_to_agent", body);
  if (res && res.agent) {
    toastOk(`Sent open notes to ${res.agent.label} (${res.model || model})`);
    pollNow();
  }
}
const agentModelEl = document.getElementById("agentModel");
if (agentModelEl) {
  agentModelEl.value = localStorage.getItem("pr_agent_model") || "auto";
  agentModelEl.addEventListener("change", () => localStorage.setItem("pr_agent_model", agentModelEl.value));
}
document.getElementById("jobsPill").style.cursor = "pointer";
document.getElementById("jobsPill").addEventListener("click", () => {
  const jb = document.getElementById("jobBanner");
  if (jb && jb.style.display !== "none") jb.scrollIntoView({behavior: "smooth", block: "center"});
});
document.getElementById("sendAgent").addEventListener("click", () => sendToAgent());
document.addEventListener("click", (ev) => { if (ev.target.closest("[data-send-now]")) sendToAgent(); });
document.getElementById("copyNotes").addEventListener("click", async (ev) => {
  const lines = [];
  S.beats.forEach((b) => b.items.filter((it) => it.state === "open").forEach((it) =>
    lines.push(`- ${b.id} ${noteLine(it)}` +
      (it.said ? `\n    said: ${it.said}` : "") + (it.doing ? `\n    doing: ${it.doing}` : "") + (it.fix ? `\n    last fix: ${it.fix}` : "") +
      (it.sketch_path ? `\n    sketch: ${it.sketch_path} (open it: the reviewer drew on this frame)` : ""))));
  (S.publish && S.publish.items || []).filter((it) => it.state === "open").forEach((it) =>
    lines.push(`- publish ${noteLine(it)}` + (it.sketch_path ? `\n    sketch: ${it.sketch_path} (open it: the reviewer drew on this frame)` : "")));
  const head = `Open review notes for ${S.episode.id}. Follow docs/tutorials/review_rules.md; reply per note: ` +
    `notes ${S.episode.id} --fixed n3="what changed; check b02 4.1s". A question gets an answer, not a fix.`;
  await copyText(lines.length ? [head, ...lines].join("\n") : "No open notes.");
  ev.target.textContent = "Copied!"; setTimeout(() => (ev.target.textContent = "Copy open notes"), 1400);
});

let tlPreviewing = false;
let tlTimer = null;
let tlOffsets = {};
let tlTotal = 0;

function stopPreviewAll() {
  tlPreviewing = false;
  if (tlTimer) { clearTimeout(tlTimer); tlTimer = null; }
  document.querySelectorAll(".media").forEach((m) => { if (!m.paused) m.pause(); });
  const btn = document.getElementById("tlPlayAll");
  if (btn) btn.textContent = "▶ Preview All";
}

function playBeatAt(idx) {
  if (!S || !S.beats.length || idx < 0 || idx >= S.beats.length) { stopPreviewAll(); return; }
  const b = S.beats[idx];
  expanded.add(stage + ":" + b.id);
  if (stage === "publish") {
    stage = "picture";
    render(true);
  }
  focusBeat(b.id, true);
  const card = document.querySelector(`[data-card="${b.id}"]`);
  const media = card && card.querySelector(".media");
  if (media && typeof media.play === "function") {
    media.currentTime = 0;
    media.onended = () => { if (tlPreviewing) playBeatAt(idx + 1); };
    media.play().catch(() => {
      if (tlPreviewing) tlTimer = setTimeout(() => playBeatAt(idx + 1), 2200);
    });
  } else {
    tlTimer = setTimeout(() => { if (tlPreviewing) playBeatAt(idx + 1); }, 2500);
  }
}

function togglePreviewAll() {
  if (tlPreviewing) { stopPreviewAll(); return; }
  if (!S || !S.beats.length) return;
  tlPreviewing = true;
  const btn = document.getElementById("tlPlayAll");
  if (btn) btn.textContent = "⏹ Stop";
  const startIdx = Math.max(0, S.beats.findIndex((b) => b.id === focusId));
  playBeatAt(startIdx);
}

function updateTimelineActive(localT = 0) {
  if (!S) return;
  document.querySelectorAll(".tl-seg").forEach((seg) => {
    const isAct = seg.dataset.tlBeat === focusId;
    seg.classList.toggle("active", isAct);
    if (!isAct) {
      const fill = seg.querySelector(".tl-fill");
      if (fill) fill.style.width = "0%";
    }
  });
  const b = S.beats.find((x) => x.id === focusId) || S.beats[0];
  const nowEl = document.getElementById("tlNow");
  const timeEl = document.getElementById("tlTime");
  if (nowEl && b) nowEl.textContent = `${b.id} · ${b.title || ""}`;
  if (timeEl && b) {
    const off = tlOffsets[b.id] || 0;
    timeEl.textContent = `${fmt(off + localT)} / ${fmt(tlTotal)}`;
  }
}

function renderTimeline() {
  if (!S) return;
  const track = document.getElementById("tlTrack");
  const tip = document.getElementById("tlTip");
  if (!track) return;
  tlOffsets = {};
  let acc = 0;
  S.beats.forEach((b) => {
    tlOffsets[b.id] = acc;
    acc += Math.max(1.5, b.duration || b.est_duration || 4);
  });
  tlTotal = acc;
  track.innerHTML = "";
  S.beats.forEach((b, idx) => {
    const dur = Math.max(1.5, b.duration || b.est_duration || 4);
    const st = statusOf(b);
    const openN = b.items.filter((i) => i.state === "open").length;
    const fixedN = b.items.filter((i) => i.state === "fixed").length;
    const activeJobs = JOBS.filter((j) => j.state === "queued" || j.state === "running");
    const agentRunning = activeJobs.some((j) => j.kind === "agent");
    const withAgent = agentRunning && openN > 0;
    const busyJob = activeJobs.some((j) => j.kind !== "agent" && (j.beat === b.id || !j.beat));
    const nextStageName = stage === "script" ? "voice" : stage === "voice" ? "picture" : "";
    const nextJobRunning = nextStageName && activeJobs.some((j) => j.kind === nextStageName && (j.beat === b.id || !j.beat));
    const hasGrace = graceTimers.has(`${stage}:${b.id}`);
    const isSentNext = hasGrace || sentNext.has(`${stage}:${b.id}`) || nextJobRunning
      || (stage === "script" && !!b.audio_url) || (stage === "voice" && !!b.has_muxed);
    const isBusy = busyJob || hasGrace;
    let ico = "○", stLabel = "Pending";
    if (withAgent) { ico = "🤖"; stLabel = "With agent"; }
    else if (isBusy) { ico = "⏳"; stLabel = hasGrace ? "Sending to next stage…" : "In progress"; }
    else if (st === "changes" || openN > 0) { ico = "↩"; stLabel = "Sendback"; }
    else if (st === "rebuilt" || fixedN > 0) { ico = "↻"; stLabel = "Reviewed"; }
    else if (st === "approved") { ico = "✓"; stLabel = "Approved"; }
    const seg = document.createElement("div");
    seg.className = `tl-seg st-${st}` + (b.id === focusId ? " active" : "") + (withAgent ? " is-agent" : isBusy ? " is-busy" : "");
    seg.dataset.tlBeat = b.id;
    seg.style.flex = String(dur);
    const dot = openN ? `<span class="tl-dot open" title="${openN} open"></span>`
      : fixedN ? `<span class="tl-dot fixed" title="${fixedN} to check"></span>` : "";
    const nextBadge = isSentNext ? `<span class="tl-next" title="Sent to ${nextStageName || "next stage"}">➜</span>` : "";
    seg.innerHTML = `<div class="tl-fill"></div><span class="tl-ico" title="${stLabel}">${ico}</span><span class="tl-lbl">${idx + 1}. ${esc(b.id.replace(/^b\d+_/, ""))}</span>${dot}${nextBadge}`;
    seg.addEventListener("click", () => {
      stopPreviewAll();
      if (stage === "publish") { stage = "picture"; render(true); }
      expanded.add(stage + ":" + b.id);
      render(false);
      focusBeat(b.id, true);
    });
    seg.addEventListener("mouseenter", () => {
      if (!tip) return;
      const thumb = (b.sb_frames && b.sb_frames[0] && b.sb_frames[0].url) ? `<img src="${b.sb_frames[0].url}">` : "";
      const stagesTxt = `Script: ${b.script_status} · Voice: ${b.voice_status} · Picture: ${b.status}`;
      const nextTxt = isSentNext ? " · ➜ Sent to next stage" : "";
      tip.innerHTML = `${thumb}<div class="tl-tip-t">${ico} ${esc(b.id)} (${fmt(dur)}) · ${stLabel}${nextTxt}</div><div class="tl-tip-n">${esc(stagesTxt)}<br>${esc(b.narration || "")}</div>`;
      const r = seg.getBoundingClientRect();
      tip.style.left = Math.max(12, Math.min(window.innerWidth - 284, r.left + r.width / 2 - 135)) + "px";
      tip.style.display = "block";
    });
    seg.addEventListener("mouseleave", () => { if (tip) tip.style.display = "none"; });
    track.appendChild(seg);
  });
  updateTimelineActive();
}

document.getElementById("tlPlayAll").addEventListener("click", togglePreviewAll);
document.getElementById("tlToggle").addEventListener("click", (ev) => {
  const dock = document.getElementById("tlDock");
  dock.classList.toggle("collapsed");
  ev.target.textContent = dock.classList.contains("collapsed") ? "▴" : "▾";
});
document.addEventListener("timeupdate", (ev) => {
  const m = ev.target;
  if (!m || !m.classList || !m.classList.contains("media")) return;
  const card = m.closest("[data-card]");
  if (!card) return;
  const bid = card.dataset.card;
  if (focusId !== bid) focusBeat(bid, false);
  const seg = document.querySelector(`.tl-seg[data-tl-beat="${bid}"] .tl-fill`);
  if (seg && m.duration) seg.style.width = `${Math.min(100, (m.currentTime / m.duration) * 100)}%`;
  updateTimelineActive(m.currentTime || 0);
}, true);

fetchState(true).then(pollJobs);
</script>
</body>
</html>
"""


_RANGE_RE = re.compile(r"bytes=(\d*)-(\d*)")


class JobQueue:
    """Runs pipeline CLI commands one at a time in the background (recording is not parallel-safe)."""

    def __init__(self, ep_id: str) -> None:
        self.ep_id = ep_id
        self.jobs: list[dict[str, Any]] = []
        self._cv = threading.Condition()
        self._next_id = 1
        threading.Thread(target=self._worker, name="review-jobs", daemon=True).start()

    def submit(self, kind: str, beat_id: str, args: list[str]) -> dict[str, Any]:
        with self._cv:
            for job in self.jobs:  # coalesce identical queued work
                if job["state"] == "queued" and job["kind"] == kind and (kind == "voice" or job["beat"] == beat_id):
                    return job
            job = {
                "id": self._next_id,
                "kind": kind,
                "beat": beat_id,
                "args": args,
                "state": "queued",
                "started": None,
                "ended": None,
                "log": "",
            }
            self._next_id += 1
            self.jobs.append(job)
            self._cv.notify()
            return job

    def submit_fn(self, kind: str, beat_id: str, fn: Any) -> dict[str, Any]:
        with self._cv:
            for job in self.jobs:
                if job["state"] == "queued" and job["kind"] == kind and job["beat"] == beat_id:
                    return job
            job = {
                "id": self._next_id,
                "kind": kind,
                "beat": beat_id,
                "fn": fn,
                "state": "queued",
                "started": None,
                "ended": None,
                "log": "",
            }
            self._next_id += 1
            self.jobs.append(job)
            self._cv.notify()
            return job

    def snapshot(self) -> list[dict[str, Any]]:
        with self._cv:
            return [{k: v for k, v in j.items() if k not in ("args", "fn")} for j in self.jobs[-30:]]

    def _worker(self) -> None:
        import subprocess
        import sys
        import time

        from . import ROOT

        while True:
            with self._cv:
                while not any(j["state"] == "queued" for j in self.jobs):
                    self._cv.wait()
                job = next(j for j in self.jobs if j["state"] == "queued")
                job["state"] = "running"
                job["started"] = time.time()
            if "fn" in job:
                import inspect

                def _append_log(line: str) -> None:
                    with self._cv:
                        lines = [ln for ln in (job["log"].splitlines() if job["log"] else []) if ln]
                        lines.append(str(line))
                        job["log"] = "\n".join(lines[-20:])

                try:
                    sig = inspect.signature(job["fn"])
                    ok, msg = job["fn"](_append_log) if len(sig.parameters) >= 1 else job["fn"]()
                except Exception as exc:  # noqa: BLE001
                    ok, msg = False, str(exc)
                with self._cv:
                    job["state"] = "done" if ok else "failed"
                    job["ended"] = time.time()
                    if not ok or not job["log"]:
                        job["log"] = "\n".join(str(msg).strip().splitlines()[-20:])
                    elif msg:
                        lines = [ln for ln in job["log"].splitlines() if ln]
                        last_msg = str(msg).strip().splitlines()[-1]
                        if not lines or lines[-1] != last_msg:
                            lines.append(last_msg)
                        job["log"] = "\n".join(lines[-20:])
                continue
            proc = subprocess.run(
                [sys.executable, "-m", "tools.tutorials", *job["args"]],
                cwd=str(ROOT),
                capture_output=True,
                text=True,
            )
            out = (proc.stdout + proc.stderr).strip().splitlines()
            with self._cv:
                job["state"] = "done" if proc.returncode == 0 else "failed"
                job["ended"] = time.time()
                job["log"] = "\n".join(out[-12:])


def make_review_handler(
    ep_id_or_slug: str,
    *,
    out_root: Path | None = None,
) -> type[BaseHTTPRequestHandler]:
    """Create a thread-safe HTTP handler bound to ``ep_id_or_slug``."""
    ep = load_episode(ep_id_or_slug)
    ep_build_resolved = ((out_root or BUILD_DIR) / ep.id).resolve()
    jobs = JobQueue(ep.id)

    class ReviewHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return  # Keep terminal output quiet during interactive review

        def _send_json(self, payload: dict[str, Any], code: int = 200) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            route = parsed.path

            if route == "/" or route == "/index.html":
                cur_ep = load_episode(ep_id_or_slug)
                body = render_review_html(cur_ep).encode("utf-8")
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)
                return

            if route == "/api/rules":
                self._send_json({"text": read_rules(), "path": str(RULES_PATH)})
                return

            if route == "/api/state":
                state = build_review_state(ep_id_or_slug, out_root=out_root)
                self._send_json(state)
                return

            if route == "/api/jobs":
                self._send_json({"jobs": jobs.snapshot()})
                return

            if route.startswith("/media/"):
                rel = urllib.parse.unquote(route[len("/media/"):]).lstrip("/")
                target = (ep_build_resolved / rel).resolve()
                try:
                    is_inside = target.is_relative_to(ep_build_resolved)
                except ValueError:
                    is_inside = False
                if not is_inside or not target.is_file():
                    self.send_error(HTTPStatus.NOT_FOUND, "Media file not found")
                    return

                size = target.stat().st_size
                ctype, _ = mimetypes.guess_type(str(target))
                ctype = ctype or "application/octet-stream"
                range_hdr = self.headers.get("Range")
                start, end = 0, size - 1
                partial = False

                if range_hdr:
                    m = _RANGE_RE.match(range_hdr.strip())
                    if m:
                        s_raw, e_raw = m.group(1), m.group(2)
                        if s_raw and e_raw:
                            start, end = int(s_raw), min(size - 1, int(e_raw))
                        elif s_raw:
                            start, end = int(s_raw), size - 1
                        elif e_raw:
                            suffix_len = int(e_raw)
                            start = max(0, size - suffix_len)
                            end = size - 1
                        if start > end or start >= size:
                            self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                            self.send_header("Content-Range", f"bytes */{size}")
                            self.end_headers()
                            return
                        partial = True

                length = max(0, end - start + 1)
                self.send_response(HTTPStatus.PARTIAL_CONTENT if partial else HTTPStatus.OK)
                self.send_header("Content-Type", ctype)
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Length", str(length))
                self.send_header("Cache-Control", "no-store")
                if partial:
                    self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
                self.end_headers()

                with target.open("rb") as fh:
                    fh.seek(start)
                    rem = length
                    while rem > 0:
                        chunk = fh.read(min(65536, rem))
                        if not chunk:
                            break
                        try:
                            self.wfile.write(chunk)
                        except (BrokenPipeError, ConnectionResetError):
                            break
                        rem -= len(chunk)
                return

            self.send_error(HTTPStatus.NOT_FOUND)

        def do_HEAD(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            route = parsed.path
            if route.startswith("/media/"):
                rel = urllib.parse.unquote(route[len("/media/"):]).lstrip("/")
                target = (ep_build_resolved / rel).resolve()
                if not target.is_relative_to(ep_build_resolved) or not target.is_file():
                    self.send_error(HTTPStatus.NOT_FOUND)
                    return
                ctype, _ = mimetypes.guess_type(str(target))
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", ctype or "application/octet-stream")
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Length", str(target.stat().st_size))
                self.end_headers()
                return
            self.send_error(HTTPStatus.NOT_FOUND)

        def do_POST(self) -> None:  # noqa: N802
            route = urllib.parse.urlparse(self.path).path
            length = int(self.headers.get("Content-Length", "0") or 0)
            body = self.rfile.read(length) if length > 0 else b"{}"
            try:
                payload = json.loads(body.decode("utf-8"))
                cur_ep = load_episode(ep_id_or_slug)
                if route == "/api/review":
                    set_chunk_review(
                        cur_ep,
                        str(payload["beat_id"]),
                        status=payload.get("status"),
                        notes=payload.get("notes"),
                        stage=str(payload.get("stage", "picture")),
                    )
                    result: dict[str, Any] = {}
                elif route == "/api/note":
                    result = {"item": add_note(
                        cur_ep,
                        str(payload.get("beat_id", "publish")),
                        stage=str(payload["stage"]),
                        kind=str(payload["kind"]),
                        t=float(payload.get("t", 0.0)),
                        text=str(payload.get("text", "")),
                        note_type=str(payload.get("type", "fix")),
                        whole=bool(payload.get("whole", False)),
                    )}
                    sketch = str(payload.get("sketch") or "")
                    if sketch:
                        import base64

                        raw = base64.b64decode(sketch.split(",", 1)[-1], validate=True)
                        result["item"] = save_note_sketch(
                            cur_ep, result["item"]["id"], raw, payload.get("marks"), out_root=out_root
                        )
                elif route == "/api/rule":
                    result = {"line": add_rule(str(payload.get("text", "")), source=str(payload.get("source", "")))}
                elif route == "/api/note_state":
                    result = {"items": set_note_state(cur_ep, [str(x) for x in payload["ids"]], str(payload["state"]))}
                elif route == "/api/narration":
                    beat_id = str(payload["beat_id"])
                    if beat_id not in {b.id for b in cur_ep.beats}:
                        raise ValueError(f"Unknown beat id {beat_id!r}")
                    write_script_narration(cur_ep.path.parent / "script.md", beat_id, str(payload["text"]))
                    if payload.get("revoice", True):
                        result = {"job": jobs.submit("voice", beat_id, ["tts", cur_ep.id])}
                    else:
                        result = {}
                elif route == "/api/send_to_agent":
                    info = detect_agent()
                    if not info["available"]:
                        self._send_json(
                            {"error": "No agent backend available. Launch from Antigravity, install claude on PATH, or set PIXELREF_AGENT_CMD."},
                            code=400,
                        )
                        return
                    req_stage = str(payload.get("stage", "") or "").strip() or None
                    req_model = str(payload.get("model", "auto") or "auto").strip()
                    review_data = load_review(cur_ep)
                    open_beat_ids: set[str] = set()
                    open_stages: set[str] = set()
                    for bid_key, ch in review_data["chunks"].items():
                        for it in ch.get("items", []):
                            if it.get("state") == "open" and (req_stage is None or it.get("stage") == req_stage):
                                open_beat_ids.add(bid_key)
                                open_stages.add(str(it.get("stage", "")))
                    pub_open = [
                        it for it in review_data["publish"].get("items", [])
                        if it.get("state") == "open" and req_stage in (None, "publish")
                    ]
                    if pub_open:
                        open_stages.add("publish")
                    if not open_beat_ids and not pub_open:
                        self._send_json({"error": "No open notes to send"}, code=400)
                        return
                    chosen_model = resolve_model(req_model, open_stages)
                    report = open_notes_report(cur_ep.id, stage=req_stage, out_root=out_root)
                    prompt = build_agent_prompt(cur_ep.id, report, ep=cur_ep, open_beat_ids=open_beat_ids)
                    job = jobs.submit_fn(
                        "agent",
                        req_stage or "all",
                        lambda log_cb=None, p=prompt, eid=cur_ep.id, m=req_model, st=open_stages: dispatch_to_agent(
                            eid, p, model=m, open_stages=st, on_progress=log_cb
                        ),
                    )
                    result = {"job": {k: v for k, v in job.items() if k != "fn"}, "agent": info, "model": chosen_model}
                elif route == "/api/rebuild":
                    req_stage = str(payload.get("stage", "picture"))
                    beat_id = str(payload.get("beat_id", "")).strip()
                    if req_stage == "script":
                        if beat_id and beat_id not in {b.id for b in cur_ep.beats}:
                            raise ValueError(f"Unknown beat id {beat_id!r}")
                        args = ["frames", cur_ep.id, *([beat_id] if beat_id else [])]
                        result = {"job": jobs.submit("script", beat_id, args)}
                    elif beat_id not in {b.id for b in cur_ep.beats}:
                        raise ValueError(f"Unknown beat id {beat_id!r}")
                    elif req_stage == "voice":
                        result = {"job": jobs.submit("voice", beat_id, ["tts", cur_ep.id])}
                    else:
                        result = {"job": jobs.submit("picture", beat_id, ["chunk", cur_ep.id, beat_id, "--draft"])}
                elif route == "/api/next_stage":
                    req_stage = str(payload.get("stage", "")).strip()
                    if req_stage == "script":
                        next_stage = "voice"
                        submitted_jobs = [jobs.submit("voice", "", ["tts", cur_ep.id])]
                    elif req_stage == "voice":
                        next_stage = "picture"
                        targets = unapproved_beats(cur_ep, "picture")
                        beat_args = ["--unapproved"] if targets else [b.id for b in cur_ep.beats]
                        submitted_jobs = [jobs.submit("picture", "", ["chunk", cur_ep.id, *beat_args, "--skip-tts", "--draft"])]
                    elif req_stage == "picture":
                        next_stage = "publish"
                        submitted_jobs = [
                            jobs.submit("picture", "", ["record", cur_ep.id]),
                            jobs.submit("final", "", ["edit", cur_ep.id]),
                            jobs.submit("check", "", ["check", cur_ep.id]),
                        ]
                    else:
                        raise ValueError(f"No next stage from {req_stage!r}")
                    result = {"next_stage": next_stage, "job": submitted_jobs[0], "jobs": submitted_jobs}
                elif route == "/api/publish":
                    result = save_publish(cur_ep, payload)
                elif route == "/api/publish_status":
                    result = {"status": set_publish_status(
                        cur_ep,
                        payload.get("status"),
                        out_root,
                        notes=payload.get("notes"),
                    )}
                elif route == "/api/upload_check":
                    result = {"job": jobs.submit("check", "", ["check", cur_ep.id])}
                elif route == "/api/youtube_credentials":
                    from .youtube_upload import auth_status, save_client_secrets

                    save_client_secrets(str(payload.get("json", "")))
                    result = {"youtube_auth": auth_status()}
                elif route == "/api/youtube_auth":
                    from .youtube_upload import auth_status, disconnect_youtube

                    if payload.get("disconnect"):
                        disconnect_youtube()
                        result = {"youtube_auth": auth_status()}
                    else:
                        result = {"job": jobs.submit("yt_auth", "", ["youtube-auth", "--no-browser"])}
                elif route == "/api/youtube_upload":
                    from .upload_check import load_upload_check
                    from .youtube_upload import VALID_PRIVACY, parse_playlist_id

                    privacy = str(payload.get("privacy", "unlisted"))
                    if privacy not in VALID_PRIVACY:
                        raise ValueError(f"Invalid privacy {privacy!r}")
                    language = str(payload.get("language", "")).strip()
                    playlist = str(payload.get("playlist", "")).strip()
                    if playlist:
                        parse_playlist_id(playlist)
                    chk = load_upload_check(cur_ep, out_root)
                    if chk is None or chk["stale"]:
                        raise ValueError("Run the upload check on the final cut first")
                    if chk["overall"] == "fail":
                        raise ValueError("The upload check failed")
                    args = ["upload", cur_ep.id, "--privacy", privacy]
                    if language:
                        args.extend(["--language", language])
                    if playlist:
                        args.extend(["--playlist", playlist])
                    if not payload.get("thumbnail", True):
                        args.append("--no-thumbnail")
                    if not payload.get("captions", True):
                        args.append("--no-captions")
                    result = {"job": jobs.submit("yt_upload", cur_ep.id, args)}
                else:
                    self.send_error(HTTPStatus.NOT_FOUND)
                    return
            except Exception as exc:
                self._send_json({"error": str(exc)}, code=HTTPStatus.BAD_REQUEST)
                return
            self._send_json({"ok": True, **result})

    return ReviewHandler


def serve_review_studio(
    ep_id_or_slug: str,
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    out_root: Path | None = None,
) -> None:
    """Start the blocking Chunk Review Studio server."""
    ep = load_episode(ep_id_or_slug)
    save_review(ep, load_review(ep))
    handler = make_review_handler(ep_id_or_slug, out_root=out_root)
    server = ThreadingHTTPServer((host, port), handler)
    print(f"Review Studio for {ep.id} running at http://{host}:{port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
