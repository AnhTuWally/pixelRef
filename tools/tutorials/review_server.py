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

from . import BUILD_DIR
from .schema import EpisodeSpec, load_episode, write_script_narration

VALID_STATUSES = frozenset({"pending", "changes", "rebuilt", "approved"})
STAGES = ("voice", "picture")
NOTE_KINDS = {
    "voice": ("script", "voice"),
    "picture": ("timing", "motion", "glitch", "script"),
}
NOTE_STATES = frozenset({"open", "fixed", "done"})
_REVIEW_LOCK = threading.Lock()


def review_path_for(ep: EpisodeSpec) -> Path:
    """Return path to ``review.json`` alongside ``episode.yaml``."""
    return ep.path.parent / "review.json"


def _status_key(stage: str) -> str:
    if stage not in STAGES:
        raise ValueError(f"Unknown review stage {stage!r}; expected one of {STAGES}")
    return "status" if stage == "picture" else "voice_status"


def _norm_status(value: Any) -> str:
    st = str(value or "pending")
    return st if st in VALID_STATUSES else "pending"


def _norm_item(raw: dict[str, Any]) -> dict[str, Any] | None:
    try:
        stage = str(raw.get("stage", "picture"))
        if stage not in STAGES:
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
        }
    except (KeyError, TypeError, ValueError):
        return None


def _normalize_review_data(ep: EpisodeSpec, raw: dict[str, Any] | None) -> dict[str, Any]:
    raw_chunks = dict((raw or {}).get("chunks", {}))
    chunks: dict[str, dict[str, Any]] = {}
    for beat in ep.beats:
        prev = raw_chunks.get(beat.id) or {}
        st = _norm_status(prev.get("status"))
        # Episodes reviewed before the voice stage existed: an approved picture implies an approved voice.
        voice_default = "approved" if st == "approved" else "pending"
        items = [i for i in (_norm_item(x) for x in prev.get("items", []) if isinstance(x, dict)) if i]
        chunks[beat.id] = {
            "status": st,
            "voice_status": _norm_status(prev.get("voice_status", voice_default)),
            "notes": str(prev.get("notes", "")),
            "items": items,
        }
    publish = (raw or {}).get("publish") or {}
    return {"episode": ep.id, "chunks": chunks,
            "publish": {"status": _norm_status(publish.get("status") if isinstance(publish, dict) else None)}}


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


def add_note(ep: EpisodeSpec, beat_id: str, *, stage: str, kind: str, t: float, text: str) -> dict[str, Any]:
    """Add an open note item to a beat; the stage moves to ``changes``. Returns the item."""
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
        item = {
            "id": f"n{max(used, default=0) + 1}",
            "stage": stage,
            "kind": kind,
            "t": round(max(0.0, float(t)), 2),
            "text": str(text).strip(),
            "state": "open",
            "fix": "",
        }
        entry = data["chunks"][beat_id]
        entry["items"].append(item)
        entry[_status_key(stage)] = "changes"
        save_review(ep, data)
        return item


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


def set_publish_status(ep: EpisodeSpec, status: str, out_root: Path | None = None) -> str:
    """M6: approve (or reopen) the episode's publishing text."""
    if status not in VALID_STATUSES:
        raise ValueError(f"Invalid status {status!r}")
    if status == "approved":  # the file YouTube will get must have passed a check made on it
        from .upload_check import load_upload_check

        check = load_upload_check(ep, out_root)
        if check is None or check["stale"]:
            raise ValueError("Run the upload check on the final cut first")
        if check["overall"] == "fail":
            failed = ", ".join(c["label"] for c in check["checks"] if c["status"] == "fail")
            raise ValueError(f"The upload check failed: {failed}")
    data = load_review(ep)
    data["publish"]["status"] = status
    save_review(ep, data)
    return status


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


def build_review_state(ep_id_or_slug: str, *, out_root: Path | None = None) -> dict[str, Any]:
    """Build complete state payload (metadata, review state, timelines, media URLs)."""
    from .align import beat_words

    ep = load_episode(ep_id_or_slug)
    ep_build = (out_root or BUILD_DIR) / ep.id
    review = load_review(ep)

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
            ctx = note_context(it["t"], words, actions if it["stage"] == "picture" else [])
            items.append({**it, **ctx})

        qual = beat_quality.get(beat.id, "hq" if (muxed_p.exists() or clip_p.exists()) else "missing")
        beats_out.append({
            "index": idx,
            "id": beat.id,
            "chapter": beat.chapter,
            "chapter_title": chapter_titles.get(beat.chapter, beat.chapter),
            "title": beat.title or beat.id,
            "narration": beat.narration,
            "director_note": beat.director_note,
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
            "notes": rev["notes"],
            "items": items,
            "actions": actions,
        })

    final_p = ep_build / f"{ep.id}_final.mp4"
    final_url = f"/media/{ep.id}_final.mp4?v={int(final_p.stat().st_mtime)}" if final_p.exists() else ""

    from .publish import default_description, publish_fields
    from .upload_check import load_upload_check

    thumb_p = ep_build / f"{ep.id}_thumbnail.png"
    publish = {
        **publish_fields(ep, out_root),
        "default_description": default_description(ep),
        "status": review["publish"]["status"],
        "thumbnail_url": _url(thumb_p) if thumb_p.exists() else "",
        "youtube_md": str(ep.path.parent / "youtube.md"),
        "check": load_upload_check(ep, out_root),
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
        "total_beats": len(beats_out),
        "final_url": final_url,
        "publish": publish,
        "beats": beats_out,
    }


def open_notes_report(ep_id_or_slug: str, *, stage: str | None = None, out_root: Path | None = None) -> str:
    """Markdown list of open/fixed note items with what was said and done at each time."""
    state = build_review_state(ep_id_or_slug, out_root=out_root)
    lines = [f"# Open review notes: {state['episode']['id']}"]
    for b in state["beats"]:
        items = [i for i in b["items"] if i["state"] != "done" and (stage is None or i["stage"] == stage)]
        if not items:
            continue
        lines.append(f"\n## {b['id']}  (voice: {b['voice_status']}, picture: {b['status']})")
        for i in items:
            m, sec = divmod(i["t"], 60)
            lines.append(f"- {i['id']} [{int(m)}:{sec:04.1f}] {i['stage']}/{i['kind']} ({i['state']}): {i['text']}")
            if i.get("said"):
                lines.append(f"    said:  {i['said']}")
            if i.get("doing"):
                lines.append(f"    doing: {i['doing']}")
            if i.get("fix"):
                lines.append(f"    fix:   {i['fix']}")
    if len(lines) == 1:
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
  .btn-approve.active { background:var(--green-bg); border-color:var(--green); color:var(--green); }
  .btn-changes.active { background:var(--amber-bg); border-color:var(--amber); color:var(--amber); }
  .btn-pending.active { background:var(--slate-bg); border-color:var(--slate); }
  .btn-accent { background:rgba(249,115,22,.16); border-color:var(--accent); color:#fed7aa; }
  main { max-width:1320px; margin:0 auto; padding:18px 24px 80px; }
  .help { color:var(--muted); font-size:.82rem; margin:0 0 14px; }
  .help kbd { font-family:var(--mono); background:var(--card); border:1px solid var(--border); border-radius:4px; padding:0 4px; }
  details.fullcut { background:var(--panel); border:1px solid var(--border); border-radius:12px; padding:10px 14px; margin-bottom:18px; }
  .fullcut video { width:100%; max-height:520px; margin-top:10px; border-radius:8px; background:#000; }
  .chapter-heading { margin:24px 0 10px; padding-bottom:6px; border-bottom:1px solid var(--border); font-size:.95rem;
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
  .toast { position:fixed; bottom:18px; left:50%; transform:translateX(-50%); background:#3b1d1d; border:1px solid var(--red);
    color:#fecaca; padding:8px 14px; border-radius:8px; font-size:.85rem; display:none; z-index:99; }
</style>
</head>
<body>
<header class="topbar"><div class="topbar-inner">
  <div class="brand"><h1>Review Studio · __TITLE__</h1><p>__SUBTITLE__</p></div>
  <div class="row">
    <button class="btn stage" data-stage="voice" title="M2: listen to each beat and lock the voice">🎙 Voice</button>
    <button class="btn stage" data-stage="picture" title="M4: watch each recorded beat">🎬 Picture</button>
    <button class="btn stage" data-stage="publish" title="M6: YouTube title, description, tags and pinned comment">📣 Publish</button>
  </div>
  <div class="row">
    <div class="progress-wrap"><div id="progBar" class="progress-bar"></div></div>
    <span id="summary" class="pill">Loading…</span>
    <span id="jobsPill" class="pill" style="display:none"></span>
  </div>
  <div class="row" id="filters">
    <button class="btn active" data-filter="all">All</button>
    <button class="btn" data-filter="todo">To review</button>
    <button class="btn" data-filter="changes">Changes</button>
    <button class="btn" data-filter="approved">Approved</button>
    <button class="btn" id="autoAdv" title="When a beat ends, play the next one still to review">Auto-advance: Off</button>
    <button class="btn btn-accent" id="copyNotes" title="Copy open notes as text (or run: python -m tools.tutorials notes EP)">Copy open notes</button>
    <button class="btn" id="refresh">↻</button>
  </div>
</div></header>
<main>
  <p class="help" id="help"></p>
  <details class="fullcut" id="fullcut" style="display:none"><summary>Full assembled video</summary><video id="fullVid" controls preload="metadata"></video><canvas class="wave" id="fullWave"></canvas></details>
  <div id="root"></div>
</main>
<div class="toast" id="toast"></div>
<script>
const EP_ID = __EP_ID_JSON__;
const qs = new URLSearchParams(location.search);
let stage = qs.get("stage") || localStorage.getItem("rs-stage") || "voice";
let filter = "all";
let autoAdv = false;
let S = null;            // state from /api/state
let JOBS = [];
const cardSig = {};      // beat id -> JSON signature of what the card shows

const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const fmt = (t) => { const m = Math.floor(t / 60); return `${m}:${(t % 60).toFixed(1).padStart(4, "0")}`; };
const statusOf = (b) => stage === "voice" ? b.voice_status : b.status;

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
    const prev = JSON.stringify(JOBS.map((j) => [j.id, j.state]));
    JOBS = (await (await fetch("/api/jobs")).json()).jobs;
    if (JSON.stringify(JOBS.map((j) => [j.id, j.state])) !== prev) {
      const finished = JOBS.some((j) => j.state === "done" || j.state === "failed");
      if (finished) await fetchState(false); else render(false);
    }
  } catch (e) {}
  const busy = JOBS.some((j) => j.state === "queued" || j.state === "running");
  setTimeout(pollJobs, busy ? 1200 : 4000);
}

function header() {
  document.querySelectorAll("[data-stage]").forEach((b) => b.classList.toggle("active", b.dataset.stage === stage));
  document.getElementById("filters").style.display = stage === "publish" ? "none" : "";
  if (stage === "publish") {
    document.getElementById("progBar").style.width = S.publish.status === "approved" ? "100%" : "0%";
    document.getElementById("summary").textContent = `publish: ${S.publish.status}`;
  } else {
    const c = S.counts[stage], n = S.total_beats;
    document.getElementById("progBar").style.width = `${n ? Math.round((c.approved / n) * 100) : 0}%`;
    document.getElementById("summary").textContent =
      `${stage}: ${c.approved}/${n} approved · ${c.rebuilt} rebuilt · ${c.changes} changes · ${c.pending} pending`;
  }
  const active = JOBS.filter((j) => j.state === "queued" || j.state === "running");
  const jp = document.getElementById("jobsPill");
  jp.style.display = active.length ? "" : "none";
  jp.textContent = active.map((j) => `${j.state === "running" ? "⟳" : "…"} ${j.kind} ${j.kind === "voice" ? "" : j.beat}`).join("  ");
  document.getElementById("help").innerHTML = stage === "publish"
    ? "The YouTube text for this episode. <b>Save</b> writes it to <code>episode.yaml</code> (the <code>youtube:</code> block) " +
      "and rewrites <code>youtube.md</code>. Approve when it's ready to post."
    : stage === "voice"
    ? "Listen to each beat. Click a word to jump to it. Edit the narration and <b>Save &amp; re-voice</b> to hear the change. " +
      "Approve once the voice is right: this locks the beat's length for recording."
    : "Watch each beat. Click in the note box: the video pauses and the time is stamped. Pick a kind, type, <kbd>Enter</kbd>. " +
      "<b>Rebuild draft</b> re-records one beat. A beat can only be approved when it has no open notes.";
  const fc = document.getElementById("fullcut");
  fc.style.display = stage === "picture" && S.final_url ? "" : "none";
  if (stage === "publish") fc.style.display = "none";
  if (S.final_url && document.getElementById("fullVid").getAttribute("src") !== S.final_url) {
    const fv = document.getElementById("fullVid");
    fv.setAttribute("src", S.final_url);
    attachWave(document.getElementById("fullWave"), fv, S.final_url, {marks: chapterMarks()});
  }
}

function visible(b) {
  const st = statusOf(b);
  if (filter === "all") return true;
  if (filter === "todo") return st !== "approved";
  return st === filter;
}

function jobFor(b) {
  const kind = stage === "voice" ? "voice" : "picture";
  return [...JOBS].reverse().find((j) => j.kind === kind && (kind === "voice" || j.beat === b.id));
}

function render(force) {
  if (!S) return;
  header();
  const root = document.getElementById("root");
  if (stage === "publish") {
    if (!force && root.dataset.stage === "publish" && (pubDirty || root.contains(document.activeElement))) return; // keep edits
    const job = checkJob(), sig = JSON.stringify([S.publish, S.final_url, job && [job.id, job.state]]);
    if (!force && root.dataset.stage === "publish" && sig === pubSig) return;   // don't restart the video for nothing
    pubSig = sig;
    root.dataset.stage = "publish"; for (const k in cardSig) delete cardSig[k];
    root.innerHTML = ""; root.appendChild(buildPublish(S.publish));
    return;
  }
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
    const sig = JSON.stringify([stage, b, job && [job.id, job.state]]);
    let card = root.querySelector(`[data-card="${b.id}"]`);
    if (card && cardSig[b.id] === sig) { card.style.display = visible(b) ? "" : "none"; return; }
    if (card && card.contains(document.activeElement) && document.activeElement.tagName !== "BUTTON") return; // don't clobber typing
    const fresh = buildCard(b, i, job);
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

  card.innerHTML = `
    <div>
      ${media}
      ${mediaUrl ? '<canvas class="wave" data-wave title="Click to seek"></canvas>' : ""}
      ${isVoice ? `<div class="cphead" style="margin-top:8px"><span class="hint">Narration</span>${cpBtn("textarea.narr", "Copy narration")}</div>
        <textarea class="narr" spellcheck="true" style="margin-top:2px">${esc(b.narration)}</textarea>
        <div class="row" style="margin-top:6px">
          <button class="btn btn-accent" data-revoice disabled>Save &amp; re-voice</button>
          ${b.voice_stale ? '<span class="pill warn">narration edited, not re-voiced yet</span>' : ""}
          <span class="pill">${esc(b.word_timing || "no timing")}</span>
        </div>`
      : `<div class="row" style="margin-top:6px;justify-content:space-between">
          <div class="row"><button class="btn" data-rate="0.75">0.75×</button><button class="btn active" data-rate="1">1×</button>
          <button class="btn" data-rate="1.5">1.5×</button><button class="btn" data-loop>Loop</button></div>
          <button class="btn btn-accent" data-rebuild>⟳ Rebuild draft</button></div>`}
      ${jobHtml}
      <div class="words">${words}</div>
    </div>
    <div>
      <div class="head">
        <h3 class="title">${String(b.index).padStart(2, "0")}. ${esc(b.title)}${cpText(b.id, "Copy beat id")}</h3>
        <div class="row"><span class="pill">${esc(b.id)}</span><span class="pill">${b.duration.toFixed(1)}s</span>
          ${isVoice ? "" : `<span class="pill">${quality}</span>`}<span class="pill ${st}">${st.toUpperCase()}</span></div>
      </div>
      ${!isVoice && b.director_note ? `<p class="director">🎬 <span data-director>${esc(b.director_note)}</span>${cpBtn("[data-director]", "Copy director note")}</p>` : ""}
      ${!isVoice ? `<div class="narration"><div class="cphead"><span data-narr>${esc(b.narration)}</span>${cpBtn("[data-narr]", "Copy narration")}</div></div>` : ""}
      <div class="row">
        <button class="btn btn-approve ${st === "approved" ? "active" : ""}" data-status="approved" ${open ? `disabled title="${open} open note(s)"` : ""}>✓ Approve</button>
        <button class="btn btn-changes ${st === "changes" ? "active" : ""}" data-status="changes">✎ Changes</button>
        <button class="btn btn-pending ${st === "pending" ? "active" : ""}" data-status="pending">○ Pending</button>
      </div>
      <ul class="notes">${items.map(noteHtml).join("")}</ul>
      <div class="addnote">
        <span class="stamp" data-stamp>@0:00.0</span>
        ${kinds.map((k, i) => `<button class="btn kind ${i === 0 ? "active" : ""}" data-kind="${k}">${k}</button>`).join("")}
        <input type="text" placeholder="Note… (Enter to add)" data-noteinput />
      </div>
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
    await api("/api/review", {beat_id: b.id, stage, status: btn.dataset.status}); fetchState(false);
  }));
  card.querySelectorAll("[data-kind]").forEach((btn) => btn.addEventListener("click", () => {
    kind = btn.dataset.kind; card.querySelectorAll("[data-kind]").forEach((x) => x.classList.toggle("active", x === btn));
    card.querySelector("[data-noteinput]").focus();
  }));
  const input = card.querySelector("[data-noteinput]");
  const stampEl = card.querySelector("[data-stamp]");
  input.addEventListener("focus", () => { if (m) m.pause(); stampT = beatTime(); stampEl.textContent = "@" + fmt(stampT); });
  input.addEventListener("keydown", async (ev) => {
    if (ev.key === "Escape") { input.value = ""; input.blur(); return; }
    if (ev.key !== "Enter" || !input.value.trim()) return;
    await api("/api/note", {beat_id: b.id, stage, kind, t: stampT, text: input.value.trim()});
    input.value = ""; input.blur(); fetchState(false);
  });
  card.querySelectorAll("[data-note-state]").forEach((btn) => btn.addEventListener("click", async () => {
    await api("/api/note_state", {ids: [btn.dataset.id], state: btn.dataset.noteState}); fetchState(false);
  }));
  const free = card.querySelector("[data-free]");
  let ft = null;
  free.addEventListener("input", () => { clearTimeout(ft); ft = setTimeout(() => api("/api/review", {beat_id: b.id, stage, notes: free.value}), 400); });

  const narr = card.querySelector("textarea.narr");
  const revoice = card.querySelector("[data-revoice]");
  if (narr) {
    narr.addEventListener("input", () => (revoice.disabled = narr.value.trim() === b.narration.trim()));
    revoice.addEventListener("click", async () => {
      revoice.disabled = true;
      await api("/api/narration", {beat_id: b.id, text: narr.value});
      narr.blur(); pollNow();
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

function countClass(n, ideal, max) { return n > max ? "bad" : (ideal && n > ideal) ? "warn" : "ok"; }

function buildPublish(P) {
  pubDirty = false;
  const el = document.createElement("section");
  el.className = `pub st-${P.status}`;
  el.dataset.cpScope = "";
  const L = P.limits;
  el.innerHTML = `
    <div>
      ${P.thumbnail_url ? `<img class="thumb" src="${P.thumbnail_url}" alt="Thumbnail" />` : '<div class="nomedia">No thumbnail yet: run render</div>'}
      ${S.final_url ? `<video controls preload="metadata" src="${S.final_url}"></video><canvas class="wave" data-pubwave title="Click to seek"></canvas>`
                    : '<div class="nomedia">No final cut yet: run render</div>'}
      <div class="row" style="margin-top:8px">
        <button class="btn btn-approve ${P.status === "approved" ? "active" : ""}" data-pub-status="approved"
          ${checkBlocks(P.check) ? `disabled title="${esc(checkBlocks(P.check))}"` : ""}>✓ Approve</button>
        <button class="btn btn-changes ${P.status === "changes" ? "active" : ""}" data-pub-status="changes">✎ Changes</button>
        <button class="btn btn-pending ${P.status === "pending" ? "active" : ""}" data-pub-status="pending">○ Pending</button>
        <span class="pill ${P.status}">${P.status.toUpperCase()}</span>
      </div>
      <p class="hint">Length ${fmt(P.total_duration)} · saved to <code>youtube.md</code> too</p>
      ${checkHtml(P.check)}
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
    await api("/api/publish_status", {status: btn.dataset.pubStatus}); pubDirty = false; fetchState(true);
  }));
  const runChk = el.querySelector("[data-run-check]");
  if (runChk) runChk.addEventListener("click", async () => { runChk.disabled = true; await api("/api/upload_check", {}); pollNow(); });
  el.querySelectorAll("[data-seek]").forEach((x) => x.addEventListener("click", () => {
    const v = el.querySelector("video"); if (!v) return;
    v.currentTime = Math.max(0, parseFloat(x.dataset.seek) - 1.0); v.play().catch(() => {}); v.scrollIntoView({behavior: "smooth", block: "center"});
  }));
  const pv = el.querySelector("video"), pw = el.querySelector("[data-pubwave]");
  if (pv && pw) attachWave(pw, pv, S.final_url, {marks: chapterMarks()});
  update();
  return el;
}

function toastOk(msg) {
  const el = document.getElementById("toast");
  el.style.background = "#14301f"; el.style.borderColor = "var(--green)"; el.style.color = "#bbf7d0";
  toast(msg); setTimeout(() => { el.style.background = el.style.borderColor = el.style.color = ""; }, 4000);
}

function noteHtml(it) {
  const acts = it.state === "done"
    ? `<button class="btn" data-note-state="open" data-id="${it.id}">reopen</button>`
    : it.state === "fixed"
      ? `<button class="btn" data-note-state="done" data-id="${it.id}" title="The fix works">✓ ok</button><button class="btn" data-note-state="open" data-id="${it.id}" title="Not fixed yet">✗ reopen</button>`
      : `<button class="btn" data-note-state="done" data-id="${it.id}" title="Drop this note">dismiss</button>`;
  const line = `${it.id} [${fmt(it.t)}] ${it.stage}/${it.kind} (${it.state}): ${it.text}` +
    (it.said ? `\n    said: ${it.said}` : "") + (it.doing ? `\n    doing: ${it.doing}` : "") + (it.fix ? `\n    fix: ${it.fix}` : "");
  return `<li class="note ${it.state}"><span class="acts">${cpText(line, "Copy this note")}${acts}</span>
    <span class="ts" data-ts="${it.t}">${fmt(it.t)}</span><span class="pill">${esc(it.kind)}</span>
    <span class="pill ${it.state === "open" ? "changes" : it.state === "fixed" ? "rebuilt" : ""}">${it.state}</span> ${esc(it.text)}
    ${it.said ? `<div class="ctx">“${esc(it.said)}”${it.doing ? " · " + esc(it.doing) : ""}</div>` : ""}
    ${it.fix ? `<div class="fix">fix: ${esc(it.fix)}</div>` : ""}</li>`;
}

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
document.getElementById("copyNotes").addEventListener("click", async (ev) => {
  const lines = [];
  S.beats.forEach((b) => b.items.filter((it) => it.state !== "done").forEach((it) =>
    lines.push(`- ${b.id} ${it.id} [${fmt(it.t)}] ${it.stage}/${it.kind} (${it.state}): ${it.text}`)));
  await copyText(lines.length ? lines.join("\n") : "No open notes.");
  ev.target.textContent = "Copied!"; setTimeout(() => (ev.target.textContent = "Copy open notes"), 1400);
});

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

    def snapshot(self) -> list[dict[str, Any]]:
        with self._cv:
            return [{k: v for k, v in j.items() if k != "args"} for j in self.jobs[-30:]]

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
                        str(payload["beat_id"]),
                        stage=str(payload["stage"]),
                        kind=str(payload["kind"]),
                        t=float(payload.get("t", 0.0)),
                        text=str(payload.get("text", "")),
                    )}
                elif route == "/api/note_state":
                    result = {"items": set_note_state(cur_ep, [str(x) for x in payload["ids"]], str(payload["state"]))}
                elif route == "/api/narration":
                    beat_id = str(payload["beat_id"])
                    if beat_id not in {b.id for b in cur_ep.beats}:
                        raise ValueError(f"Unknown beat id {beat_id!r}")
                    write_script_narration(cur_ep.path.parent / "script.md", beat_id, str(payload["text"]))
                    result = {"job": jobs.submit("voice", beat_id, ["tts", cur_ep.id])}
                elif route == "/api/rebuild":
                    beat_id = str(payload["beat_id"])
                    if beat_id not in {b.id for b in cur_ep.beats}:
                        raise ValueError(f"Unknown beat id {beat_id!r}")
                    if payload.get("stage") == "voice":
                        result = {"job": jobs.submit("voice", beat_id, ["tts", cur_ep.id])}
                    else:
                        result = {"job": jobs.submit("picture", beat_id, ["chunk", cur_ep.id, beat_id, "--draft"])}
                elif route == "/api/publish":
                    result = save_publish(cur_ep, payload)
                elif route == "/api/publish_status":
                    result = {"status": set_publish_status(cur_ep, str(payload["status"]), out_root)}
                elif route == "/api/upload_check":
                    result = {"job": jobs.submit("check", "", ["check", cur_ep.id])}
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
