"""Chunk-by-chunk review state and local Range-capable HTML5 Review Studio."""

from __future__ import annotations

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
from .schema import EpisodeSpec, load_episode

VALID_STATUSES = frozenset({"pending", "approved", "changes"})
_REVIEW_LOCK = threading.Lock()


def review_path_for(ep: EpisodeSpec) -> Path:
    """Return path to ``review.json`` alongside ``episode.yaml``."""
    return ep.path.parent / "review.json"


def _normalize_review_data(ep: EpisodeSpec, raw: dict[str, Any] | None) -> dict[str, Any]:
    raw_chunks = dict((raw or {}).get("chunks", {}))
    chunks: dict[str, dict[str, Any]] = {}
    for beat in ep.beats:
        prev = raw_chunks.get(beat.id) or {}
        st = str(prev.get("status", "pending"))
        if st not in VALID_STATUSES:
            st = "pending"
        chunks[beat.id] = {
            "status": st,
            "notes": str(prev.get("notes", "")),
        }
    return {"episode": ep.id, "chunks": chunks}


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


def set_chunk_review(
    ep: EpisodeSpec,
    beat_id: str,
    *,
    status: str | None = None,
    notes: str | None = None,
) -> dict[str, Any]:
    """Update a single chunk's approval status and/or timestamped notes."""
    known_ids = {b.id for b in ep.beats}
    if beat_id not in known_ids:
        raise ValueError(f"Unknown beat id {beat_id!r} in episode {ep.id!r}")
    if status is not None and status not in VALID_STATUSES:
        raise ValueError(f"Invalid chunk status {status!r}; expected one of {sorted(VALID_STATUSES)}")
    with _REVIEW_LOCK:
        data = load_review(ep)
        entry = data["chunks"][beat_id]
        if status is not None:
            entry["status"] = status
        if notes is not None:
            entry["notes"] = str(notes)
        save_review(ep, data)
        return data


def unapproved_beats(ep: EpisodeSpec) -> list[str]:
    """Return beat IDs whose status is not ``approved`` in episode order."""
    data = load_review(ep)
    return [b.id for b in ep.beats if data["chunks"].get(b.id, {}).get("status") != "approved"]


def build_review_state(ep_id_or_slug: str, *, out_root: Path | None = None) -> dict[str, Any]:
    """Build complete state payload (metadata, review state, timelines, media URLs)."""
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

    chapter_titles = {c.id: c.title for c in ep.chapters}
    beats_out: list[dict[str, Any]] = []
    counts = {"approved": 0, "changes": 0, "pending": 0}
    total_dur = 0.0

    for idx, beat in enumerate(ep.beats, 1):
        muxed_p = ep_build / "muxed" / f"{beat.id}.mp4"
        clip_p = ep_build / "clips" / f"{beat.id}.mp4"
        t_row = timings_map.get(beat.id, {})
        dur = float(t_row.get("total_duration", 0.0))
        total_dur += dur

        media_url = ""
        if muxed_p.exists():
            mtime = int(muxed_p.stat().st_mtime)
            media_url = f"/media/muxed/{beat.id}.mp4?v={mtime}"
        elif clip_p.exists():
            mtime = int(clip_p.stat().st_mtime)
            media_url = f"/media/clips/{beat.id}.mp4?v={mtime}"

        rev = review["chunks"].get(beat.id, {"status": "pending", "notes": ""})
        st = rev["status"]
        counts[st] = counts.get(st, 0) + 1

        qual = beat_quality.get(beat.id, "hq" if (muxed_p.exists() or clip_p.exists()) else "missing")
        beats_out.append({
            "index": idx,
            "id": beat.id,
            "chapter": beat.chapter,
            "chapter_title": chapter_titles.get(beat.chapter, beat.chapter),
            "title": beat.title or beat.id,
            "narration": beat.narration,
            "duration": round(dur, 2),
            "media_url": media_url,
            "has_muxed": muxed_p.exists(),
            "quality": qual,
            "status": st,
            "notes": rev["notes"],
            "actions": timelines.get(beat.id, []),
        })

    final_p = ep_build / f"{ep.id}_final.mp4"
    final_url = f"/media/{ep.id}_final.mp4?v={int(final_p.stat().st_mtime)}" if final_p.exists() else ""

    return {
        "episode": {
            "id": ep.id,
            "slug": ep.slug,
            "title": ep.title,
            "subtitle": ep.subtitle,
            "total_duration": round(total_dur, 2),
            "review_file": str(review_path_for(ep)),
        },
        "counts": counts,
        "total_beats": len(beats_out),
        "final_url": final_url,
        "beats": beats_out,
    }


def render_review_html(ep: EpisodeSpec) -> str:
    """Render the self-contained Chunk Review Studio HTML page."""
    title_esc = html.escape(ep.title)
    sub_esc = html.escape(ep.subtitle)
    ep_id_esc = html.escape(ep.id)
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Chunk Review Studio — {title_esc}</title>
  <style>
    :root {{
      --bg: #111319;
      --panel: #181c24;
      --card: #1e2330;
      --border: #2c3345;
      --text: #eef1f8;
      --muted: #98a2b8;
      --green: #4ade80;
      --green-bg: rgba(74, 222, 128, 0.14);
      --amber: #fbbf24;
      --amber-bg: rgba(251, 191, 36, 0.15);
      --slate: #94a3b8;
      --slate-bg: rgba(148, 163, 184, 0.14);
      --accent: #f97316;
      --mono: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
      --sans: Inter, -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      font-family: var(--sans);
      background: var(--bg);
      color: var(--text);
      line-height: 1.5;
    }}
    .topbar {{
      position: sticky;
      top: 0;
      z-index: 50;
      background: rgba(17, 19, 25, 0.94);
      backdrop-filter: blur(10px);
      border-bottom: 1px solid var(--border);
      padding: 14px 24px;
    }}
    .topbar-inner {{
      max-width: 1280px;
      margin: 0 auto;
      display: flex;
      flex-wrap: wrap;
      gap: 14px;
      align-items: center;
      justify-content: space-between;
    }}
    .brand h1 {{
      margin: 0;
      font-size: 1.15rem;
      font-weight: 700;
    }}
    .brand p {{
      margin: 2px 0 0;
      font-size: 0.85rem;
      color: var(--muted);
    }}
    .stats-row {{
      display: flex;
      flex-wrap: wrap;
      gap: 10px;
      align-items: center;
    }}
    .progress-wrap {{
      width: 170px;
      height: 8px;
      border-radius: 99px;
      background: #272d3d;
      overflow: hidden;
    }}
    .progress-bar {{
      height: 100%;
      width: 0%;
      background: linear-gradient(90deg, #4ade80, #22d3ee);
      transition: width 0.25s ease;
    }}
    .btn {{
      background: var(--card);
      color: var(--text);
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 6px 11px;
      font-size: 0.82rem;
      font-weight: 600;
      cursor: pointer;
    }}
    .btn:hover {{ border-color: #64748b; }}
    .btn.active {{ background: #2d364b; border-color: #60a5fa; color: #fff; }}
    .btn-approve.active {{ background: var(--green-bg); border-color: var(--green); color: var(--green); }}
    .btn-changes.active {{ background: var(--amber-bg); border-color: var(--amber); color: var(--amber); }}
    .btn-pending.active {{ background: var(--slate-bg); border-color: var(--slate); color: #e2e8f0; }}
    .btn-accent {{ background: rgba(249, 115, 22, 0.16); border-color: var(--accent); color: #fed7aa; }}
    main {{
      max-width: 1280px;
      margin: 0 auto;
      padding: 20px 24px 64px;
    }}
    details.fullcut {{
      background: var(--panel);
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 12px 16px;
      margin-bottom: 22px;
    }}
    details.fullcut summary {{
      cursor: pointer;
      font-weight: 600;
      font-size: 0.95rem;
    }}
    .fullcut video {{
      width: 100%;
      max-height: 520px;
      margin-top: 12px;
      border-radius: 8px;
      background: #000;
    }}
    .chapter-heading {{
      margin: 26px 0 12px;
      padding-bottom: 6px;
      border-bottom: 1px solid var(--border);
      font-size: 1rem;
      color: #cbd5e1;
      text-transform: uppercase;
      letter-spacing: 0.04em;
    }}
    .chunk-card {{
      display: grid;
      grid-template-columns: minmax(340px, 52%) 1fr;
      gap: 18px;
      background: var(--panel);
      border: 1px solid var(--border);
      border-radius: 14px;
      padding: 16px;
      margin-bottom: 16px;
    }}
    .chunk-card.status-approved {{ border-left: 4px solid var(--green); }}
    .chunk-card.status-changes {{ border-left: 4px solid var(--amber); }}
    .chunk-card.status-pending {{ border-left: 4px solid var(--slate); }}
    @media (max-width: 920px) {{
      .chunk-card {{ grid-template-columns: 1fr; }}
    }}
    .video-col video {{
      width: 100%;
      border-radius: 10px;
      background: #090b10;
      display: block;
    }}
    .video-controls {{
      display: flex;
      flex-wrap: wrap;
      gap: 6px;
      margin-top: 8px;
      align-items: center;
      justify-content: space-between;
    }}
    .meta-head {{
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
      align-items: center;
      justify-content: space-between;
      margin-bottom: 8px;
    }}
    .chunk-title {{
      font-size: 1.02rem;
      font-weight: 700;
      margin: 0;
    }}
    .badges {{
      display: flex;
      flex-wrap: wrap;
      gap: 6px;
    }}
    .pill {{
      font-family: var(--mono);
      font-size: 0.72rem;
      padding: 2px 8px;
      border-radius: 99px;
      background: var(--card);
      border: 1px solid var(--border);
      color: var(--muted);
    }}
    .pill.q-draft {{ color: #fde68a; border-color: #a16207; }}
    .pill.q-hq {{ color: #67e8f9; border-color: #0e7490; }}
    .pill.s-approved {{ background: var(--green-bg); border-color: var(--green); color: var(--green); }}
    .pill.s-changes {{ background: var(--amber-bg); border-color: var(--amber); color: var(--amber); }}
    .narration {{
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 10px 12px;
      font-size: 0.9rem;
      color: #e2e8f0;
      margin-bottom: 10px;
    }}
    .status-bar {{
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
      margin-bottom: 10px;
    }}
    textarea.notes {{
      width: 100%;
      min-height: 68px;
      resize: vertical;
      background: #12151d;
      color: var(--text);
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 8px 10px;
      font-family: var(--sans);
      font-size: 0.86rem;
    }}
    .notes-actions {{
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
      margin-top: 6px;
      align-items: center;
      justify-content: space-between;
    }}
    .cmd-box {{
      margin-top: 10px;
      background: #0d1016;
      border: 1px solid #232938;
      border-radius: 8px;
      padding: 6px 10px;
      font-family: var(--mono);
      font-size: 0.75rem;
      color: #93c5fd;
      display: flex;
      gap: 8px;
      align-items: center;
      justify-content: space-between;
    }}
    details.timeline {{
      margin-top: 8px;
      font-size: 0.78rem;
      color: var(--muted);
    }}
    details.timeline ul {{
      margin: 6px 0 0;
      padding-left: 18px;
      font-family: var(--mono);
      font-size: 0.73rem;
    }}
  </style>
</head>
<body>
  <header class="topbar">
    <div class="topbar-inner">
      <div class="brand">
        <h1>Chunk Review Studio · {title_esc}</h1>
        <p>{sub_esc}</p>
      </div>
      <div class="stats-row">
        <div class="progress-wrap"><div id="progBar" class="progress-bar"></div></div>
        <span id="summaryText" class="pill">Loading…</span>
        <button class="btn active" data-filter="all">All</button>
        <button class="btn" data-filter="pending">Pending</button>
        <button class="btn" data-filter="changes">Needs Changes</button>
        <button class="btn" data-filter="approved">Approved</button>
        <button class="btn" id="autoAdvBtn" title="Play next unapproved chunk automatically">Auto-Advance: Off</button>
        <button class="btn btn-accent" id="copyFeedbackBtn">Copy Change Requests</button>
        <button class="btn" id="refreshBtn">↻ Refresh Clips</button>
      </div>
    </div>
  </header>

  <main>
    <details class="fullcut" id="fullcutWrap" style="display:none;">
      <summary>Full Assembled Video Preview ({ep_id_esc}_final.mp4)</summary>
      <video id="fullcutVideo" controls preload="metadata"></video>
    </details>
    <div id="chunksRoot"></div>
  </main>

  <script>
    const EP_ID = {json.dumps(ep.id)};
    let currentFilter = "all";
    let autoAdvance = false;
    let stateData = null;

    async function fetchState() {{
      const res = await fetch("/api/state?t=" + Date.now());
      stateData = await res.json();
      render();
    }}

    async function updateReview(beatId, patch) {{
      const res = await fetch("/api/review", {{
        method: "POST",
        headers: {{ "Content-Type": "application/json" }},
        body: JSON.stringify({{ beat_id: beatId, ...patch }}),
      }});
      const updated = await res.json();
      if (stateData) {{
        stateData.counts = updated.counts;
        const b = stateData.beats.find((x) => x.id === beatId);
        if (b && updated.chunks && updated.chunks[beatId]) {{
          b.status = updated.chunks[beatId].status;
          b.notes = updated.chunks[beatId].notes;
        }}
        renderHeaderOnly();
        const card = document.querySelector(`[data-card="${{beatId}}"]`);
        if (card && b) {{
          card.className = `chunk-card status-${{b.status}}`;
          const pill = card.querySelector("[data-status-pill]");
          if (pill) {{
            pill.className = `pill s-${{b.status}}`;
            pill.textContent = b.status.toUpperCase();
          }}
          card.querySelectorAll("[data-set-status]").forEach((btn) => {{
            btn.classList.toggle("active", btn.dataset.setStatus === b.status);
          }});
          applyFilterToCard(card, b.status);
        }}
      }}
    }}

    function fmtTs(sec) {{
      const m = Math.floor(sec / 60);
      const s = (sec % 60).toFixed(1).padStart(4, "0");
      return `[${{m}}:${{s}}]`;
    }}

    function applyFilterToCard(card, status) {{
      const show = currentFilter === "all" || currentFilter === status;
      card.style.display = show ? "" : "none";
    }}

    function renderHeaderOnly() {{
      if (!stateData) return;
      const {{ counts, total_beats }} = stateData;
      const pct = total_beats ? Math.round(((counts.approved || 0) / total_beats) * 100) : 0;
      document.getElementById("progBar").style.width = `${{pct}}%`;
      document.getElementById("summaryText").textContent =
        `${{counts.approved || 0}}/${{total_beats}} approved · ${{counts.changes || 0}} changes · ${{counts.pending || 0}} pending`;
    }}

    function render() {{
      if (!stateData) return;
      renderHeaderOnly();

      const fcWrap = document.getElementById("fullcutWrap");
      const fcVid = document.getElementById("fullcutVideo");
      if (stateData.final_url) {{
        fcWrap.style.display = "";
        if (fcVid.getAttribute("src") !== stateData.final_url) {{
          fcVid.setAttribute("src", stateData.final_url);
        }}
      }}

      const root = document.getElementById("chunksRoot");
      root.innerHTML = "";
      let lastChapter = null;

      stateData.beats.forEach((b, idx) => {{
        if (b.chapter !== lastChapter) {{
          lastChapter = b.chapter;
          const ch = document.createElement("h2");
          ch.className = "chapter-heading";
          ch.textContent = b.chapter_title;
          root.appendChild(ch);
        }}

        const card = document.createElement("section");
        card.className = `chunk-card status-${{b.status}}`;
        card.dataset.card = b.id;

        const qLabel = b.quality === "draft" ? "DRAFT 15fps" : (b.quality === "hq" ? "FINAL 1080p" : "MISSING");
        const qCls = b.quality === "draft" ? "q-draft" : "q-hq";
        const actsHtml = (b.actions || [])
          .filter((a) => !["frame", "select", "new_empty_board", "open_board", "hide_panels"].includes(a.type) || (a.end_s - a.start_s) >= 0.05)
          .map((a) => `<li>${{a.start_s.toFixed(2)}}s → ${{a.end_s.toFixed(2)}}s · ${{a.type}} ${{a.detail || ""}}</li>`)
          .join("");

        const chunkCmd = `python -m tools.tutorials chunk ${{EP_ID}} ${{b.id}} --draft`;

        card.innerHTML = `
          <div class="video-col">
            <video controls preload="metadata" data-vid="${{b.id}}" src="${{b.media_url}}"></video>
            <div class="video-controls">
              <div>
                <button class="btn" data-rate="0.75">0.75×</button>
                <button class="btn active" data-rate="1">1×</button>
                <button class="btn" data-rate="1.25">1.25×</button>
              </div>
              <button class="btn" data-loop="0">Loop: Off</button>
            </div>
          </div>
          <div class="info-col">
            <div class="meta-head">
              <h3 class="chunk-title">${{String(b.index).padStart(2, "0")}}. ${{b.title}}</h3>
              <div class="badges">
                <span class="pill">${{b.id}}</span>
                <span class="pill">${{b.duration.toFixed(1)}}s</span>
                <span class="pill ${{qCls}}">${{qLabel}}</span>
                <span class="pill s-${{b.status}}" data-status-pill>${{b.status.toUpperCase()}}</span>
              </div>
            </div>
            <div class="narration">${{b.narration}}</div>
            <div class="status-bar">
              <button class="btn btn-approve ${{b.status === "approved" ? "active" : ""}}" data-set-status="approved">✓ Approve</button>
              <button class="btn btn-changes ${{b.status === "changes" ? "active" : ""}}" data-set-status="changes">✎ Needs Changes</button>
              <button class="btn btn-pending ${{b.status === "pending" ? "active" : ""}}" data-set-status="pending">○ Pending</button>
            </div>
            <textarea class="notes" placeholder="Leave feedback with timestamps (e.g. [0:04.2] move menu closer)..."></textarea>
            <div class="notes-actions">
              <button class="btn" data-stamp>⏱ Stamp Time</button>
              <span class="pill" data-saved-hint>Saved in review.json</span>
            </div>
            <div class="cmd-box">
              <span>${{chunkCmd}}</span>
              <button class="btn" data-copy-cmd>Copy</button>
            </div>
            ${{actsHtml ? `<details class="timeline"><summary>Action Timeline (${{(b.actions || []).length}} steps)</summary><ul>${{actsHtml}}</ul></details>` : ""}}
          </div>
        `;

        const vid = card.querySelector("video");
        const ta = card.querySelector("textarea.notes");
        ta.value = b.notes || "";

        card.querySelectorAll("[data-rate]").forEach((btn) => {{
          btn.addEventListener("click", () => {{
            vid.playbackRate = parseFloat(btn.dataset.rate);
            card.querySelectorAll("[data-rate]").forEach((x) => x.classList.remove("active"));
            btn.classList.add("active");
          }});
        }});

        const loopBtn = card.querySelector("[data-loop]");
        loopBtn.addEventListener("click", () => {{
          vid.loop = !vid.loop;
          loopBtn.textContent = vid.loop ? "Loop: On" : "Loop: Off";
          loopBtn.classList.toggle("active", vid.loop);
        }});

        vid.addEventListener("ended", () => {{
          if (!autoAdvance || vid.loop) return;
          const next = stateData.beats.slice(idx + 1).find((nb) => nb.status !== "approved");
          if (next) {{
            const nextVid = document.querySelector(`video[data-vid="${{next.id}}"]`);
            if (nextVid) {{
              nextVid.scrollIntoView({{ behavior: "smooth", block: "center" }});
              nextVid.play().catch(() => {{}});
            }}
          }}
        }});

        card.querySelectorAll("[data-set-status]").forEach((btn) => {{
          btn.addEventListener("click", () => updateReview(b.id, {{ status: btn.dataset.setStatus }}));
        }});

        let saveTimer = null;
        ta.addEventListener("input", () => {{
          clearTimeout(saveTimer);
          saveTimer = setTimeout(() => updateReview(b.id, {{ notes: ta.value }}), 350);
        }});

        card.querySelector("[data-stamp]").addEventListener("click", () => {{
          const ts = fmtTs(vid.currentTime || 0);
          const prefix = ta.value && !ta.value.endsWith("\\n") ? "\\n" : "";
          ta.value = `${{ta.value}}${{prefix}}${{ts}} `;
          ta.focus();
          updateReview(b.id, {{ notes: ta.value, status: b.status === "approved" ? "changes" : b.status }});
        }});

        card.querySelector("[data-copy-cmd]").addEventListener("click", async (ev) => {{
          await navigator.clipboard.writeText(chunkCmd).catch(() => {{}});
          ev.target.textContent = "Copied!";
          setTimeout(() => (ev.target.textContent = "Copy"), 1200);
        }});

        applyFilterToCard(card, b.status);
        root.appendChild(card);
      }});
    }}

    document.querySelectorAll("[data-filter]").forEach((btn) => {{
      btn.addEventListener("click", () => {{
        currentFilter = btn.dataset.filter;
        document.querySelectorAll("[data-filter]").forEach((x) => x.classList.remove("active"));
        btn.classList.add("active");
        document.querySelectorAll("[data-card]").forEach((card) => {{
          const bid = card.dataset.card;
          const b = stateData.beats.find((x) => x.id === bid);
          if (b) applyFilterToCard(card, b.status);
        }});
      }});
    }});

    document.getElementById("autoAdvBtn").addEventListener("click", (ev) => {{
      autoAdvance = !autoAdvance;
      ev.target.textContent = autoAdvance ? "Auto-Advance: On" : "Auto-Advance: Off";
      ev.target.classList.toggle("active", autoAdvance);
    }});

    document.getElementById("refreshBtn").addEventListener("click", fetchState);

    document.getElementById("copyFeedbackBtn").addEventListener("click", async (ev) => {{
      if (!stateData) return;
      const items = stateData.beats.filter((b) => b.status === "changes" || (b.status !== "approved" && (b.notes || "").trim()));
      const md = items.length
        ? items.map((b) => `- **${{b.id}}** [${{b.status}}]: ${{b.notes.trim() || "(needs rework)"}}`).join("\\n")
        : "All reviewed chunks approved!";
      await navigator.clipboard.writeText(md).catch(() => {{}});
      ev.target.textContent = "Copied Feedback!";
      setTimeout(() => (ev.target.textContent = "Copy Change Requests"), 1500);
    }});

    fetchState();
  </script>
</body>
</html>
"""


_RANGE_RE = re.compile(r"bytes=(\d*)-(\d*)")


def make_review_handler(
    ep_id_or_slug: str,
    *,
    out_root: Path | None = None,
) -> type[BaseHTTPRequestHandler]:
    """Create a thread-safe HTTP handler bound to ``ep_id_or_slug``."""
    ep = load_episode(ep_id_or_slug)
    ep_build_resolved = ((out_root or BUILD_DIR) / ep.id).resolve()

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
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path != "/api/review":
                self.send_error(HTTPStatus.NOT_FOUND)
                return
            length = int(self.headers.get("Content-Length", "0") or 0)
            body = self.rfile.read(length) if length > 0 else b"{}"
            try:
                payload = json.loads(body.decode("utf-8"))
                cur_ep = load_episode(ep_id_or_slug)
                updated = set_chunk_review(
                    cur_ep,
                    str(payload["beat_id"]),
                    status=payload.get("status"),
                    notes=payload.get("notes"),
                )
            except Exception as exc:
                self._send_json({"error": str(exc)}, code=HTTPStatus.BAD_REQUEST)
                return

            counts = {"approved": 0, "changes": 0, "pending": 0}
            for ch in updated["chunks"].values():
                counts[ch["status"]] = counts.get(ch["status"], 0) + 1
            self._send_json({"ok": True, "counts": counts, "chunks": updated["chunks"]})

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
    print(f"Chunk Review Studio for {ep.id} running at http://{host}:{port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
