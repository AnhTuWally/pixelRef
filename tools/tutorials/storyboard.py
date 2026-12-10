"""Generate Stage-1 GIF storyboard websites from pixelRef tutorial episodes."""

from __future__ import annotations

import html
import json
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path
from typing import Any

from . import ASSETS_DIR, BOARDS_DIR, BUILD_DIR, IMAGES_DIR, ROOT, TUTORIALS_DIR
from .board_builder import BUILDERS, build_episode_boards
from .editor import clip_to_gif
from .recorder import record_episode
from .schema import BeatSpec, EpisodeSpec, load_episode, load_manifest, validate_episode
from .tts import synthesize_episode

SITE_DIR = TUTORIALS_DIR / "site"


def _inline_md(text: str) -> str:
    """Convert minimal inline markdown (**bold**, `code`, [label](href)) to safe HTML."""
    escaped = html.escape(text, quote=True)
    escaped = re.sub(r"`([^`]+)`", r"<code>\1</code>", escaped)
    escaped = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", escaped)
    escaped = re.sub(r"\*([^*]+)\*", r"<em>\1</em>", escaped)
    escaped = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r'<a href="\2" target="_blank" rel="noopener">\1</a>', escaped)
    return escaped


def _simple_md_to_html(md_text: str) -> str:
    """Render concise step markdown (paragraphs, bullet lists, numbered lists) into HTML."""
    lines = [ln.rstrip() for ln in md_text.strip().splitlines()]
    if not lines:
        return ""
    blocks: list[str] = []
    list_tag: str | None = None

    def _close_list() -> None:
        nonlocal list_tag
        if list_tag is not None:
            blocks.append(f"</{list_tag}>")
            list_tag = None

    for raw in lines:
        stripped = raw.strip()
        if not stripped:
            _close_list()
            continue
        m_ol = re.match(r"^\d+\.\s+(.*)$", stripped)
        m_ul = re.match(r"^[-*]\s+(.*)$", stripped)
        if m_ol:
            if list_tag != "ol":
                _close_list()
                list_tag = "ol"
                blocks.append("<ol>")
            blocks.append(f"<li>{_inline_md(m_ol.group(1))}</li>")
        elif m_ul:
            if list_tag != "ul":
                _close_list()
                list_tag = "ul"
                blocks.append("<ul>")
            blocks.append(f"<li>{_inline_md(m_ul.group(1))}</li>")
        else:
            _close_list()
            blocks.append(f"<p>{_inline_md(stripped)}</p>")
    _close_list()
    return "\n".join(blocks)


def _fmt_ts(seconds: float) -> str:
    total = max(0, int(round(seconds)))
    mm, ss = divmod(total, 60)
    return f"{mm}:{ss:02d}"


def _render_wf01_examples(renders_dir: Path) -> dict[str, Path]:
    """Run real `python -m pixelref render` batch + OCIO comparison outputs for the storyboard site."""
    renders_dir.mkdir(parents=True, exist_ok=True)
    tmpl_board = BOARDS_DIR / "wf01_template.pxref"
    grid_board = BOARDS_DIR / "wf01_aov_grid.pxref"
    pack_dir = ASSETS_DIR / "aov_pack"

    def _run_render(*args: str) -> None:
        subprocess.run(
            [sys.executable, "-m", "pixelref", "render", *args],
            cwd=ROOT,
            check=True,
            capture_output=True,
            text=True,
        )

    # 1. Batch render all 3 multi-layer EXRs with board OCIO (ACEScg -> ACES 2.0) + Raw data slots
    _run_render(
        str(tmpl_board),
        "--sheets",
        str(pack_dir / "lookdev_batch.json"),
        "--out",
        str(renders_dir),
    )

    # 2. Render Dynamic AOV Grid example
    _run_render(
        str(grid_board),
        "--inputs",
        str(pack_dir / "aov_grid_shot.json"),
        "--out",
        str(renders_dir),
    )

    # 3. Render built-in sRGB comparison (no OCIO) of Copper v003 so the guide shows the colour difference
    builtin_dest = renders_dir / "copper_v003_builtin_srgb.png"
    with tempfile.TemporaryDirectory() as tmp:
        _run_render(str(tmpl_board), "--builtin-color", "--out", tmp)
        produced = next(Path(tmp).glob("*.png"))
        shutil.copy2(produced, builtin_dest)

    return {
        "copper": renders_dir / "copper_v003.png",
        "jade": renders_dir / "jade_v002.png",
        "obsidian": renders_dir / "obsidian_v004.png",
        "builtin": builtin_dest,
        "grid": renders_dir / "aov_grid_shot.png",
    }


def render_storyboard_html(
    ep: EpisodeSpec,
    timings: dict[str, Any],
    *,
    site_dir: Path | None = None,
    renders: dict[str, Path] | None = None,
) -> Path:
    """Build a self-contained HTML + GIF storyboard website for ``ep``."""
    out_dir = site_dir or (SITE_DIR / ep.slug)
    out_dir.mkdir(parents=True, exist_ok=True)
    html_path = out_dir / "index.html"

    rel_images = Path("..") / ".." / "images" / ep.id
    rel_boards = Path("..") / ".." / "boards"
    rel_pack = Path("..") / ".." / "assets" / "aov_pack"

    timing_by_id = {b["id"]: b for b in timings.get("beats", [])}
    running = 0.0
    beat_ranges: dict[str, tuple[float, float]] = {}
    for beat in ep.beats:
        dur = float(timing_by_id.get(beat.id, {}).get("total_duration", 6.0))
        beat_ranges[beat.id] = (running, running + dur)
        running += dur

    beats_by_chapter: dict[str, list[BeatSpec]] = {}
    for beat in ep.beats:
        beats_by_chapter.setdefault(beat.chapter, []).append(beat)

    hero_img_rel = ""
    for beat in ep.beats:
        if beat.hero_screenshot and beat.screenshot:
            hero_img_rel = (rel_images / f"{beat.screenshot}.webp").as_posix()
            break

    batch_json_preview = (ASSETS_DIR / "aov_pack" / "lookdev_batch.json").read_text(encoding="utf-8") if (
        ASSETS_DIR / "aov_pack" / "lookdev_batch.json"
    ).exists() else ""
    grid_json_preview = (ASSETS_DIR / "aov_pack" / "aov_grid_shot.json").read_text(encoding="utf-8") if (
        ASSETS_DIR / "aov_pack" / "aov_grid_shot.json"
    ).exists() else ""

    nav_items = []
    for idx, ch in enumerate(ep.chapters, start=1):
        is_bonus = ch.id.startswith("bonus")
        nav_items.append(
            f'<a class="nav-link{" bonus" if is_bonus else ""}" href="#ch-{html.escape(ch.id)}">'
            f'<span class="nav-dot">{("B" if is_bonus else str(idx))}</span>'
            f'<span>{html.escape(ch.title)}</span></a>'
        )

    chapter_sections: list[str] = []
    step_counter = 0
    for ch in ep.chapters:
        ch_beats = beats_by_chapter.get(ch.id, [])
        if not ch_beats:
            continue
        cards_html: list[str] = []
        for beat in ch_beats:
            step_counter += 1
            t0, t1 = beat_ranges.get(beat.id, (0.0, 0.0))
            gif_rel = (rel_images / f"{beat.gif}.gif").as_posix() if beat.gif else ""
            webp_rel = (rel_images / f"{beat.screenshot}.webp").as_posix() if beat.screenshot else ""
            media_primary = gif_rel or webp_rel
            title_txt = beat.title or beat.id
            step_html = _simple_md_to_html(beat.step_md)
            callout_html = (
                f'<div class="callout"><strong>Pipeline Note:</strong> {_inline_md(beat.callout)}</div>'
                if beat.callout
                else ""
            )
            keycap_html = f'<span class="keycap">{html.escape(beat.keycap)}</span>' if beat.keycap else ""

            media_block = ""
            if media_primary:
                toggle_btn = (
                    f'<button type="button" class="media-toggle" data-gif="{html.escape(gif_rel)}" '
                    f'data-still="{html.escape(webp_rel)}" data-showing="gif">Show Still</button>'
                    if gif_rel and webp_rel
                    else ""
                )
                badge_label = "GIF" if gif_rel else "STILL"
                media_block = f"""
                <div class="beat-media">
                  <div class="media-bar">
                    <span class="media-pill">{badge_label}</span>
                    {keycap_html}
                    {toggle_btn}
                  </div>
                  <img class="shot-img zoomable" src="{html.escape(media_primary)}"
                       alt="{html.escape(title_txt)}" loading="lazy" />
                </div>"""
            elif keycap_html:
                media_block = f'<div class="beat-media-empty">{keycap_html}</div>'

            director_html = (
                f'<p class="director-note"><strong>Visual / Camera Cue:</strong> {html.escape(beat.director_note)}</p>'
                if beat.director_note
                else ""
            )
            storyboard_drawer = f"""
              <div class="sb-only sb-drawer" data-beat="{html.escape(beat.id)}">
                <div class="sb-meta">
                  <span class="sb-id">{html.escape(beat.id)}</span>
                  <span class="sb-time">{_fmt_ts(t0)} – {_fmt_ts(t1)} ({t1 - t0:.1f}s)</span>
                  <select class="sb-status" data-beat="{html.escape(beat.id)}" aria-label="Shot status">
                    <option value="draft">Draft</option>
                    <option value="approved">Approved</option>
                    <option value="tweak">Needs Tweak</option>
                  </select>
                </div>
                {director_html}
                <div class="narration-box">
                  <span class="narration-label">Voiceover Script</span>
                  <p>{html.escape(beat.narration)}</p>
                </div>
                <input class="sb-comment" type="text" data-beat="{html.escape(beat.id)}"
                       placeholder="Add storyboard revision note (saved locally)..." />
              </div>"""

            cards_html.append(f"""
            <article class="beat-card" id="beat-{html.escape(beat.id)}">
              <div class="beat-head">
                <span class="step-num">Step {step_counter:02d}</span>
                <h3>{html.escape(title_txt)}</h3>
              </div>
              {media_block}
              <div class="beat-body">
                {step_html}
                {callout_html}
                {storyboard_drawer}
              </div>
            </article>""")

        is_bonus = ch.id.startswith("bonus")
        chapter_sections.append(f"""
        <section class="chapter-block{" bonus-block" if is_bonus else ""}" id="ch-{html.escape(ch.id)}">
          <h2 class="chapter-title">{html.escape(ch.title)}</h2>
          {"".join(cards_html)}
        </section>""")

    renders_gallery = ""
    if renders:
        r_rel = {k: (rel_images / "renders" / p.name).as_posix() for k, p in renders.items()}
        renders_gallery = f"""
        <section class="chapter-block" id="batch-gallery">
          <h2 class="chapter-title">Real Multi-EXR Batch Outputs &amp; OCIO Colour Conversion</h2>
          <p class="section-lead">
            Every contact sheet below was generated directly from <code>wf01_template.pxref</code> using
            <code>python -m pixelref render</code>. Notice how <strong>Beauty</strong>, <strong>Diffuse</strong>, and
            <strong>Specular</strong> convert cleanly from <code>ACEScg</code> through <strong>ACES 2.0</strong>,
            while <strong>Normal</strong> and <strong>Z-Depth</strong> remain locked to <strong>Raw</strong>.
          </p>
          <div class="gallery-grid">
            <figure class="render-card">
              <img class="zoomable" src="{html.escape(r_rel['copper'])}" alt="Copper Orb v003 AOV Contact Sheet" loading="lazy" />
              <figcaption><strong>Copper Orb · v003</strong> — Template sample · OCIO ACEScg → ACES 2.0</figcaption>
            </figure>
            <figure class="render-card">
              <img class="zoomable" src="{html.escape(r_rel['jade'])}" alt="Jade Orb v002 AOV Contact Sheet" loading="lazy" />
              <figcaption><strong>Jade Orb · v002</strong> — Batch slot fill · OCIO ACEScg → ACES 2.0</figcaption>
            </figure>
            <figure class="render-card">
              <img class="zoomable" src="{html.escape(r_rel['obsidian'])}" alt="Obsidian Orb v004 AOV Contact Sheet" loading="lazy" />
              <figcaption><strong>Obsidian Orb · v004</strong> — Batch slot fill · OCIO ACEScg → ACES 2.0</figcaption>
            </figure>
            <figure class="render-card">
              <img class="zoomable" src="{html.escape(r_rel['grid'])}" alt="Dynamic AOV Grid Contact Sheet" loading="lazy" />
              <figcaption><strong>Dynamic AOV Grid</strong> — Variable pass count from <code>aov_grid_shot.json</code></figcaption>
            </figure>
          </div>

          <div class="compare-panel">
            <h3>Why OCIO Matters: ACES 2.0 vs Built-in Linear → sRGB</h3>
            <p class="section-lead">
              Without OCIO, bright HDR highlights clip hard and lookdev colours shift. With board-saved OCIO,
              highlights roll off naturally while data passes (<code>Normal</code>, <code>Z-Depth</code>) stay <code>Raw</code>.
            </p>
            <div class="compare-grid">
              <figure class="render-card">
                <img class="zoomable" src="{html.escape(r_rel['copper'])}" alt="OCIO ACES 2.0 Render" loading="lazy" />
                <figcaption><span class="pill-ok">OCIO · ACEScg → ACES 2.0</span> Preserves warm copper specular roll-off</figcaption>
              </figure>
              <figure class="render-card">
                <img class="zoomable" src="{html.escape(r_rel['builtin'])}" alt="Built-in sRGB Render" loading="lazy" />
                <figcaption><span class="pill-warn">--builtin-color (Plain sRGB)</span> Hard highlight clipping &amp; un-managed primaries</figcaption>
              </figure>
            </div>
          </div>

          <div class="cli-panel">
            <h3>Copy-Ready Multi-EXR Batch &amp; Colour Commands</h3>
            <pre><code># 1. Batch render multiple multi-layer EXRs from JSON or CSV (uses board-saved OCIO)
python -m pixelref render docs/tutorials/boards/wf01_template.pxref \\
  --sheets docs/tutorials/assets/aov_pack/lookdev_batch.json \\
  --out renders/

# 2. Batch from separate per-AOV folders + explicit OCIO display/view/input overrides
python -m pixelref render docs/tutorials/boards/wf01_template.pxref \\
  --folder docs/tutorials/assets/aov_pack/separate_aovs \\
  --name "{{{{Asset}}}}_{{{{Version}}}}_AOVs" \\
  --ocio ocio://default \\
  --display "sRGB - Display" \\
  --view "ACES 2.0 - SDR 100 nits (Rec.709)" \\
  --input-colorspace ACEScg \\
  --out renders/

# 3. Variable-count Dynamic AOV Grid
python -m pixelref render docs/tutorials/boards/wf01_aov_grid.pxref \\
  --inputs docs/tutorials/assets/aov_pack/aov_grid_shot.json \\
  --out renders/</code></pre>
            <details class="json-details">
              <summary>View <code>lookdev_batch.json</code> &amp; <code>aov_grid_shot.json</code></summary>
              <div class="json-pair">
                <div>
                  <h4>lookdev_batch.json</h4>
                  <pre><code>{html.escape(batch_json_preview)}</code></pre>
                </div>
                <div>
                  <h4>aov_grid_shot.json</h4>
                  <pre><code>{html.escape(grid_json_preview)}</code></pre>
                </div>
              </div>
            </details>
          </div>
        </section>"""

    hero_block = (
        f'<div class="hero-shot"><img class="zoomable" src="{html.escape(hero_img_rel)}" '
        f'alt="{html.escape(ep.title)}" /></div>'
        if hero_img_rel
        else ""
    )

    page = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>{html.escape(ep.title)} — pixelRef Storyboard &amp; Tutorial</title>
  <style>
    :root {{
      --bg: #12141a;
      --panel: #191c25;
      --card: #1f232e;
      --border: #2e3445;
      --text: #eef1f7;
      --muted: #9aa4b8;
      --peach: #ffb4a2;
      --mint: #a8e6cf;
      --butter: #ffe08a;
      --lavender: #cdb4db;
      --accent: #e67846;
      --mono: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
      --sans: Inter, -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    }}
    * {{ box-sizing: border-box; }}
    html {{ scroll-behavior: smooth; }}
    body {{
      margin: 0;
      font-family: var(--sans);
      background: var(--bg);
      color: var(--text);
      line-height: 1.6;
    }}
    a {{ color: var(--mint); text-decoration: none; }}
    a:hover {{ text-decoration: underline; }}
    code {{
      font-family: var(--mono);
      font-size: 0.88em;
      background: #141720;
      border: 1px solid var(--border);
      border-radius: 5px;
      padding: 0.1em 0.38em;
      color: var(--butter);
    }}
    pre {{
      background: #101218;
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 14px 16px;
      overflow-x: auto;
      font-family: var(--mono);
      font-size: 0.84rem;
      line-height: 1.5;
    }}
    pre code {{ border: none; padding: 0; background: transparent; color: #dbe3f3; }}
    .topbar {{
      position: sticky;
      top: 0;
      z-index: 40;
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 16px;
      padding: 12px 24px;
      background: rgba(18, 20, 26, 0.92);
      backdrop-filter: blur(10px);
      border-bottom: 1px solid var(--border);
    }}
    .brand {{ display: flex; align-items: center; gap: 12px; min-width: 0; }}
    .badge {{
      background: rgba(230, 120, 70, 0.18);
      color: var(--peach);
      border: 1px solid rgba(230, 120, 70, 0.45);
      font-size: 0.72rem;
      font-weight: 700;
      letter-spacing: 0.08em;
      padding: 3px 9px;
      border-radius: 999px;
      white-space: nowrap;
    }}
    .brand-title {{ font-weight: 700; font-size: 0.98rem; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }}
    .mode-controls {{ display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }}
    .segmented {{
      display: inline-flex;
      background: var(--panel);
      border: 1px solid var(--border);
      border-radius: 9px;
      padding: 3px;
    }}
    .seg-btn {{
      border: none;
      background: transparent;
      color: var(--muted);
      font: inherit;
      font-size: 0.85rem;
      font-weight: 600;
      padding: 6px 12px;
      border-radius: 7px;
      cursor: pointer;
    }}
    .seg-btn.active {{ background: var(--accent); color: #fff; }}
    .btn-ghost {{
      border: 1px solid var(--border);
      background: var(--panel);
      color: var(--text);
      font: inherit;
      font-size: 0.84rem;
      font-weight: 600;
      padding: 6px 12px;
      border-radius: 8px;
      cursor: pointer;
    }}
    .btn-ghost:hover {{ border-color: var(--mint); }}
    .shell {{
      display: grid;
      grid-template-columns: 280px minmax(0, 1fr);
      max-width: 1460px;
      margin: 0 auto;
      gap: 28px;
      padding: 24px;
    }}
    .sidebar {{
      position: sticky;
      top: 76px;
      align-self: start;
      background: var(--panel);
      border: 1px solid var(--border);
      border-radius: 14px;
      padding: 16px;
      max-height: calc(100vh - 100px);
      overflow-y: auto;
    }}
    .side-head {{
      font-size: 0.74rem;
      text-transform: uppercase;
      letter-spacing: 0.08em;
      color: var(--muted);
      margin: 4px 0 10px;
    }}
    .nav-link {{
      display: flex;
      align-items: center;
      gap: 9px;
      padding: 7px 9px;
      border-radius: 8px;
      color: var(--text);
      font-size: 0.86rem;
      margin-bottom: 3px;
    }}
    .nav-link:hover {{ background: rgba(255, 255, 255, 0.05); text-decoration: none; }}
    .nav-link.bonus .nav-dot {{ background: rgba(205, 180, 219, 0.2); color: var(--lavender); }}
    .nav-dot {{
      width: 22px;
      height: 22px;
      flex-shrink: 0;
      border-radius: 6px;
      display: grid;
      place-items: center;
      font-size: 0.75rem;
      font-weight: 700;
      background: rgba(168, 230, 207, 0.14);
      color: var(--mint);
    }}
    .pack-box {{
      margin-top: 16px;
      padding-top: 14px;
      border-top: 1px solid var(--border);
      font-size: 0.83rem;
    }}
    .pack-box ul {{ margin: 6px 0 0; padding-left: 16px; }}
    .pack-box li {{ margin-bottom: 5px; }}
    .main {{ min-width: 0; }}
    .hero {{
      background: linear-gradient(145deg, #1b1f2b, #161821);
      border: 1px solid var(--border);
      border-radius: 16px;
      padding: 26px;
      margin-bottom: 28px;
    }}
    .hero h1 {{ margin: 0 0 8px; font-size: 1.85rem; line-height: 1.25; }}
    .hero-sub {{ margin: 0 0 14px; color: var(--muted); font-size: 1.02rem; }}
    .hero-meta {{ display: flex; gap: 10px; flex-wrap: wrap; margin-bottom: 18px; }}
    .meta-pill {{
      background: #12151d;
      border: 1px solid var(--border);
      border-radius: 999px;
      padding: 4px 12px;
      font-size: 0.8rem;
      color: var(--muted);
    }}
    .hero-shot img {{
      width: 100%;
      border-radius: 12px;
      border: 1px solid var(--border);
      display: block;
    }}
    .chapter-block {{ margin-bottom: 36px; }}
    .chapter-title {{
      font-size: 1.35rem;
      margin: 0 0 14px;
      padding-bottom: 8px;
      border-bottom: 1px solid var(--border);
      color: var(--butter);
    }}
    .bonus-block .chapter-title {{ color: var(--lavender); }}
    .beat-card {{
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 14px;
      overflow: hidden;
      margin-bottom: 22px;
    }}
    .beat-head {{
      display: flex;
      align-items: center;
      gap: 12px;
      padding: 14px 18px;
      background: rgba(255, 255, 255, 0.02);
      border-bottom: 1px solid var(--border);
    }}
    .step-num {{
      background: rgba(255, 180, 162, 0.16);
      color: var(--peach);
      font-weight: 700;
      font-size: 0.78rem;
      padding: 3px 9px;
      border-radius: 6px;
      white-space: nowrap;
    }}
    .beat-head h3 {{ margin: 0; font-size: 1.06rem; }}
    .beat-media {{ background: #0f1117; border-bottom: 1px solid var(--border); }}
    .media-bar {{
      display: flex;
      align-items: center;
      gap: 8px;
      padding: 8px 14px;
      background: #141720;
      border-bottom: 1px solid var(--border);
    }}
    .media-pill {{
      font-size: 0.7rem;
      font-weight: 700;
      letter-spacing: 0.08em;
      padding: 2px 7px;
      border-radius: 4px;
      background: rgba(168, 230, 207, 0.15);
      color: var(--mint);
    }}
    .keycap {{
      font-family: var(--mono);
      font-size: 0.76rem;
      padding: 2px 8px;
      border-radius: 5px;
      background: #232838;
      border: 1px solid #3c435a;
      color: var(--butter);
    }}
    .media-toggle {{
      margin-left: auto;
      border: 1px solid var(--border);
      background: var(--panel);
      color: var(--muted);
      font-size: 0.78rem;
      padding: 3px 10px;
      border-radius: 6px;
      cursor: pointer;
    }}
    .media-toggle:hover {{ color: var(--text); border-color: var(--mint); }}
    .shot-img {{ display: block; width: 100%; height: auto; max-height: 560px; object-fit: contain; margin: 0 auto; }}
    .zoomable {{ cursor: zoom-in; }}
    .beat-body {{ padding: 16px 20px; }}
    .beat-body p {{ margin: 0 0 10px; }}
    .beat-body ol, .beat-body ul {{ margin: 6px 0 12px; padding-left: 22px; }}
    .beat-body li {{ margin-bottom: 5px; }}
    .callout {{
      background: rgba(168, 230, 207, 0.08);
      border-left: 3px solid var(--mint);
      padding: 10px 14px;
      border-radius: 0 8px 8px 0;
      margin-top: 10px;
      font-size: 0.92rem;
    }}
    .sb-only {{ display: none; }}
    body.storyboard-mode .sb-only {{ display: block; }}
    .sb-drawer {{
      margin-top: 14px;
      padding: 14px;
      border-radius: 10px;
      background: #141720;
      border: 1px dashed #3f4760;
    }}
    .sb-meta {{ display: flex; align-items: center; gap: 10px; flex-wrap: wrap; margin-bottom: 10px; }}
    .sb-id {{ font-family: var(--mono); font-size: 0.8rem; color: var(--lavender); font-weight: 700; }}
    .sb-time {{ font-family: var(--mono); font-size: 0.8rem; color: var(--muted); }}
    .sb-status {{
      margin-left: auto;
      background: var(--panel);
      color: var(--text);
      border: 1px solid var(--border);
      border-radius: 6px;
      padding: 4px 8px;
      font: inherit;
      font-size: 0.82rem;
    }}
    .director-note {{ font-size: 0.88rem; color: var(--peach); margin: 0 0 8px; }}
    .narration-box {{
      background: #191d28;
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 10px 12px;
      margin-bottom: 10px;
    }}
    .narration-label {{
      display: block;
      font-size: 0.72rem;
      text-transform: uppercase;
      letter-spacing: 0.08em;
      color: var(--muted);
      margin-bottom: 4px;
    }}
    .narration-box p {{ margin: 0; font-size: 0.92rem; color: #e8ecf5; }}
    .sb-comment {{
      width: 100%;
      background: #0f1117;
      border: 1px solid var(--border);
      border-radius: 7px;
      padding: 7px 10px;
      color: var(--text);
      font: inherit;
      font-size: 0.85rem;
    }}
    .section-lead {{ color: var(--muted); margin-top: 0; }}
    .gallery-grid, .compare-grid {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(300px, 1fr));
      gap: 16px;
      margin: 16px 0 24px;
    }}
    .render-card {{
      margin: 0;
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 12px;
      overflow: hidden;
    }}
    .render-card img {{ width: 100%; display: block; }}
    .render-card figcaption {{ padding: 10px 12px; font-size: 0.86rem; color: var(--muted); }}
    .pill-ok {{ color: var(--mint); font-weight: 700; margin-right: 6px; }}
    .pill-warn {{ color: var(--peach); font-weight: 700; margin-right: 6px; }}
    .compare-panel, .cli-panel {{
      background: var(--panel);
      border: 1px solid var(--border);
      border-radius: 14px;
      padding: 18px 20px;
      margin-top: 20px;
    }}
    .compare-panel h3, .cli-panel h3 {{ margin: 0 0 8px; }}
    .json-pair {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(300px, 1fr)); gap: 14px; }}
    .lightbox {{
      position: fixed;
      inset: 0;
      z-index: 100;
      display: none;
      place-items: center;
      background: rgba(8, 10, 14, 0.92);
      padding: 24px;
    }}
    .lightbox.open {{ display: grid; }}
    .lightbox img {{ max-width: 94vw; max-height: 90vh; border-radius: 10px; border: 1px solid var(--border); }}
    @media (max-width: 920px) {{
      .shell {{ grid-template-columns: 1fr; }}
      .sidebar {{ position: static; max-height: none; }}
    }}
  </style>
</head>
<body>
  <header class="topbar">
    <div class="brand">
      <span class="badge">STAGE 1 STORYBOARD</span>
      <span class="brand-title">{html.escape(ep.title)}</span>
    </div>
    <div class="mode-controls">
      <div class="segmented" role="group" aria-label="View mode">
        <button type="button" class="seg-btn active" id="btn-artist">Artist Guide</button>
        <button type="button" class="seg-btn" id="btn-storyboard">Video Storyboard</button>
      </div>
      <button type="button" class="btn-ghost sb-only" id="btn-export-notes">Copy Review Notes</button>
    </div>
  </header>

  <div class="shell">
    <aside class="sidebar">
      <div class="side-head">Chapters ({len(ep.beats)} Shots · ~{_fmt_ts(running)})</div>
      {"".join(nav_items)}
      <a class="nav-link" href="#batch-gallery"><span class="nav-dot">★</span><span>Batch Outputs &amp; OCIO</span></a>
      <div class="sb-only pack-box" id="sb-progress">Storyboard review: 0 / {len(ep.beats)} approved</div>
      <div class="pack-box">
        <div class="side-head">Practice Pack Files</div>
        <ul>
          <li><a href="{html.escape((rel_boards / 'wf01_basic.pxref').as_posix())}">wf01_basic.pxref</a> (basic starter)</li>
          <li><a href="{html.escape((rel_boards / 'wf01_start.pxref').as_posix())}">wf01_start.pxref</a> (AOV starter)</li>
          <li><a href="{html.escape((rel_boards / 'wf01_template.pxref').as_posix())}">wf01_template.pxref</a> (template)</li>
          <li><a href="{html.escape((rel_boards / 'wf01_aov_grid.pxref').as_posix())}">wf01_aov_grid.pxref</a> (dynamic grid)</li>
          <li><a href="{html.escape((rel_pack / 'lookdev_batch.json').as_posix())}">lookdev_batch.json</a></li>
          <li><a href="{html.escape((rel_pack / 'lookdev_batch.csv').as_posix())}">lookdev_batch.csv</a></li>
          <li><a href="{html.escape((rel_pack / 'aov_grid_shot.json').as_posix())}">aov_grid_shot.json</a></li>
        </ul>
      </div>
    </aside>

    <main class="main">
      <section class="hero">
        <h1>{html.escape(ep.title)}</h1>
        <p class="hero-sub">{html.escape(ep.subtitle)}</p>
        <div class="hero-meta">
          <span class="meta-pill">1920 × 1080 Contact Sheet</span>
          <span class="meta-pill">OCIO ACEScg → ACES 2.0 + Raw AOVs</span>
          <span class="meta-pill">{len(ep.beats)} Animated Storyboard Shots</span>
          <span class="meta-pill">Est. Video Runtime: ~{_fmt_ts(running)}</span>
        </div>
        {hero_block}
      </section>

      {"".join(chapter_sections)}
      {renders_gallery}
    </main>
  </div>

  <div class="lightbox" id="lightbox">
    <img id="lightbox-img" src="" alt="" />
  </div>

  <script>
    (function () {{
      const KEY = "pixelref_storyboard_{html.escape(ep.id)}";
      const state = JSON.parse(localStorage.getItem(KEY) || "{{}}");
      const save = () => localStorage.setItem(KEY, JSON.stringify(state));

      const btnArtist = document.getElementById("btn-artist");
      const btnSB = document.getElementById("btn-storyboard");
      const setMode = (sb) => {{
        document.body.classList.toggle("storyboard-mode", sb);
        btnArtist.classList.toggle("active", !sb);
        btnSB.classList.toggle("active", sb);
      }};
      btnArtist.addEventListener("click", () => setMode(false));
      btnSB.addEventListener("click", () => setMode(true));

      const updateCount = () => {{
        const selects = document.querySelectorAll(".sb-status");
        let ok = 0;
        selects.forEach((s) => {{ if (s.value === "approved") ok += 1; }});
        const box = document.getElementById("sb-progress");
        if (box) box.textContent = "Storyboard review: " + ok + " / " + selects.length + " approved";
      }};

      document.querySelectorAll(".sb-status").forEach((sel) => {{
        const bid = sel.dataset.beat;
        if (state[bid] && state[bid].status) sel.value = state[bid].status;
        sel.addEventListener("change", () => {{
          state[bid] = state[bid] || {{}};
          state[bid].status = sel.value;
          save();
          updateCount();
        }});
      }});
      document.querySelectorAll(".sb-comment").forEach((inp) => {{
        const bid = inp.dataset.beat;
        if (state[bid] && state[bid].comment) inp.value = state[bid].comment;
        inp.addEventListener("input", () => {{
          state[bid] = state[bid] || {{}};
          state[bid].comment = inp.value;
          save();
        }});
      }});
      updateCount();

      document.querySelectorAll(".media-toggle").forEach((btn) => {{
        btn.addEventListener("click", () => {{
          const img = btn.closest(".beat-media").querySelector("img");
          const showStill = btn.dataset.showing === "gif";
          img.src = showStill ? btn.dataset.still : btn.dataset.gif;
          btn.dataset.showing = showStill ? "still" : "gif";
          btn.textContent = showStill ? "Play GIF" : "Show Still";
        }});
      }});

      const lb = document.getElementById("lightbox");
      const lbImg = document.getElementById("lightbox-img");
      document.querySelectorAll(".zoomable").forEach((img) => {{
        img.addEventListener("click", () => {{
          lbImg.src = img.src;
          lbImg.alt = img.alt;
          lb.classList.add("open");
        }});
      }});
      lb.addEventListener("click", () => lb.classList.remove("open"));
      document.addEventListener("keydown", (e) => {{
        if (e.key === "Escape") lb.classList.remove("open");
      }});

      const exportBtn = document.getElementById("btn-export-notes");
      if (exportBtn) {{
        exportBtn.addEventListener("click", async () => {{
          const lines = ["# Storyboard Review: {html.escape(ep.id)}"];
          document.querySelectorAll(".sb-drawer").forEach((el) => {{
            const bid = el.dataset.beat;
            const st = el.querySelector(".sb-status").value;
            const note = el.querySelector(".sb-comment").value.trim();
            lines.push("- **" + bid + "** [" + st + "]" + (note ? ": " + note : ""));
          }});
          const text = lines.join("\\n");
          try {{
            await navigator.clipboard.writeText(text);
            exportBtn.textContent = "Copied!";
            setTimeout(() => (exportBtn.textContent = "Copy Review Notes"), 1800);
          }} catch (_err) {{
            prompt("Copy storyboard review notes:", text);
          }}
        }});
      }}
    }})();
  </script>
</body>
</html>
"""
    html_path.write_text(page, encoding="utf-8")
    return html_path


def render_gh_pages_html(
    ep: EpisodeSpec,
    timings: dict[str, Any],
    *,
    gh_pages_dir: Path,
    renders: dict[str, Path] | None = None,
) -> Path:
    """Render a GitHub Pages tutorial + GIF storyboard page matching ``gh-pages/docs/``."""
    docs_dir = gh_pages_dir / "docs"
    docs_dir.mkdir(parents=True, exist_ok=True)
    slug_name = "aov-contact-sheets.html" if ep.id == "wf01" else f"{ep.slug}.html"
    html_path = docs_dir / slug_name

    img_base = "../assets/img/aov-contact-sheets"
    dl_base = "../assets/downloads/aov-contact-sheets"

    timing_by_id = {b["id"]: b for b in timings.get("beats", [])}
    running = 0.0
    beat_ranges: dict[str, tuple[float, float]] = {}
    for beat in ep.beats:
        dur = float(timing_by_id.get(beat.id, {}).get("total_duration", 6.0))
        beat_ranges[beat.id] = (running, running + dur)
        running += dur

    beats_by_chapter: dict[str, list[BeatSpec]] = {}
    for beat in ep.beats:
        beats_by_chapter.setdefault(beat.chapter, []).append(beat)

    hero_img = ""
    for beat in ep.beats:
        if beat.hero_screenshot and beat.screenshot:
            hero_img = f"{img_base}/{beat.screenshot}.webp"
            break

    sidebar_links: list[str] = ['<li><a href="#overview">Overview &amp; Pack</a></li>']
    for ch in ep.chapters:
        sidebar_links.append(f'<li><a href="#ch-{html.escape(ch.id)}">{html.escape(ch.title)}</a></li>')
    sidebar_links.append('<li><a href="#batch-gallery">Batch Outputs &amp; OCIO</a></li>')
    sidebar_links.append('<li><a href="templates.html">Reference: Templates Guide</a></li>')
    sidebar_links.append('<li><a href="./">← Documentation Hub</a></li>')

    chapter_sections: list[str] = []
    step_counter = 0
    for ch in ep.chapters:
        ch_beats = beats_by_chapter.get(ch.id, [])
        if not ch_beats:
            continue
        cards_html: list[str] = []
        for beat in ch_beats:
            step_counter += 1
            t0, t1 = beat_ranges.get(beat.id, (0.0, 0.0))
            gif_rel = f"{img_base}/{beat.gif}.gif" if beat.gif else ""
            webp_rel = f"{img_base}/{beat.screenshot}.webp" if beat.screenshot else ""
            media_primary = gif_rel or webp_rel
            title_txt = beat.title or beat.id

            # Rewrite relative doc links to GitHub Pages download paths
            step_md = beat.step_md.replace("../../boards/", f"{dl_base}/").replace(
                "../../assets/aov_pack/", f"{dl_base}/"
            )
            step_html = _simple_md_to_html(step_md)
            callout_html = (
                f'<div class="aov-callout"><strong>Pipeline Note:</strong> {_inline_md(beat.callout)}</div>'
                if beat.callout
                else ""
            )
            keycap_html = f'<kbd>{html.escape(beat.keycap)}</kbd>' if beat.keycap else ""

            media_block = ""
            if media_primary:
                toggle_btn = (
                    f'<button type="button" class="aov-media-toggle" data-gif="{html.escape(gif_rel)}" '
                    f'data-still="{html.escape(webp_rel)}" data-showing="gif">Show Still</button>'
                    if gif_rel and webp_rel
                    else ""
                )
                badge_label = "GIF" if gif_rel else "STILL"
                media_block = f"""
                <figure class="docs-figure aov-figure">
                  <div class="aov-media-bar">
                    <span class="badge">{badge_label}</span>
                    {keycap_html}
                    {toggle_btn}
                  </div>
                  <img src="{html.escape(media_primary)}" alt="{html.escape(title_txt)}" data-zoomable loading="lazy" />
                </figure>"""
            elif keycap_html:
                media_block = f'<p>{keycap_html}</p>'

            director_html = (
                f'<p class="aov-director"><strong>Visual / Camera Cue:</strong> {html.escape(beat.director_note)}</p>'
                if beat.director_note
                else ""
            )
            sb_drawer = f"""
              <div class="aov-sb-only aov-sb-drawer" data-beat="{html.escape(beat.id)}">
                <div class="aov-sb-meta">
                  <code>{html.escape(beat.id)}</code>
                  <span class="aov-sb-time">{_fmt_ts(t0)} – {_fmt_ts(t1)} ({t1 - t0:.1f}s)</span>
                  <select class="aov-sb-status" data-beat="{html.escape(beat.id)}" aria-label="Shot status">
                    <option value="draft">Draft</option>
                    <option value="approved">Approved</option>
                    <option value="tweak">Needs Tweak</option>
                  </select>
                </div>
                {director_html}
                <div class="aov-narration">
                  <span class="aov-narration-label">Voiceover Script</span>
                  <p>{html.escape(beat.narration)}</p>
                </div>
                <input class="aov-sb-comment" type="text" data-beat="{html.escape(beat.id)}"
                       placeholder="Add storyboard review note (saved locally in browser)..." />
              </div>"""

            cards_html.append(f"""
            <div class="aov-beat" id="beat-{html.escape(beat.id)}">
              <h3><span class="aov-step-tag">Step {step_counter:02d}</span> {html.escape(title_txt)}</h3>
              {media_block}
              {step_html}
              {callout_html}
              {sb_drawer}
            </div>""")

        chapter_sections.append(f"""
        <section id="ch-{html.escape(ch.id)}">
          <h2>{html.escape(ch.title)}</h2>
          {"".join(cards_html)}
        </section>""")

    renders_section = ""
    if renders:
        r_rel = {k: f"{img_base}/renders/{p.name}" for k, p in renders.items()}
        renders_section = f"""
        <section id="batch-gallery">
          <h2>Real Multi-EXR Batch Outputs &amp; OCIO Colour Conversion</h2>
          <p>
            Every contact sheet below was rendered directly from <code>wf01_template.pxref</code> using
            <code>python -m pixelref render</code>. <strong>Beauty</strong>, <strong>Diffuse</strong>, and
            <strong>Specular</strong> inherit the board's <code>ACEScg</code> input through <strong>ACES 2.0</strong>,
            while <strong>Normal</strong> and <strong>Z-Depth</strong> remain locked to <strong>Raw</strong>.
          </p>
          <div class="aov-grid">
            <figure class="docs-figure">
              <img src="{html.escape(r_rel['copper'])}" alt="Copper Orb v003 AOV Contact Sheet" data-zoomable loading="lazy" />
              <figcaption><strong>Copper Orb · v003</strong> — Template sample (OCIO ACEScg → ACES 2.0)</figcaption>
            </figure>
            <figure class="docs-figure">
              <img src="{html.escape(r_rel['jade'])}" alt="Jade Orb v002 AOV Contact Sheet" data-zoomable loading="lazy" />
              <figcaption><strong>Jade Orb · v002</strong> — Multi-EXR batch fill (OCIO ACEScg → ACES 2.0)</figcaption>
            </figure>
            <figure class="docs-figure">
              <img src="{html.escape(r_rel['obsidian'])}" alt="Obsidian Orb v004 AOV Contact Sheet" data-zoomable loading="lazy" />
              <figcaption><strong>Obsidian Orb · v004</strong> — Multi-EXR batch fill (OCIO ACEScg → ACES 2.0)</figcaption>
            </figure>
            <figure class="docs-figure">
              <img src="{html.escape(r_rel['grid'])}" alt="Dynamic AOV Grid Contact Sheet" data-zoomable loading="lazy" />
              <figcaption><strong>Dynamic AOV Grid</strong> — Variable pass list from <code>aov_grid_shot.json</code></figcaption>
            </figure>
          </div>

          <h3>OCIO ACES 2.0 vs Built-in Linear → sRGB Comparison</h3>
          <div class="aov-grid">
            <figure class="docs-figure">
              <img src="{html.escape(r_rel['copper'])}" alt="OCIO ACES 2.0 Render" data-zoomable loading="lazy" />
              <figcaption><strong>OCIO (ACEScg → ACES 2.0):</strong> Natural copper specular roll-off &amp; Raw data passes</figcaption>
            </figure>
            <figure class="docs-figure">
              <img src="{html.escape(r_rel['builtin'])}" alt="Built-in sRGB Render" data-zoomable loading="lazy" />
              <figcaption><strong>--builtin-color (Plain sRGB):</strong> Hard specular clipping &amp; un-managed primaries</figcaption>
            </figure>
          </div>

          <h3>Copy-Ready Multi-EXR Batch &amp; Colour Commands</h3>
          <div class="code-wrap">
            <div class="code-header"><span>Batch render multiple multi-layer EXRs (board-saved OCIO)</span><button class="copy-btn" type="button">Copy</button></div>
            <pre><code>python -m pixelref render wf01_template.pxref \\
  --sheets lookdev_batch.json \\
  --out renders/</code></pre>
          </div>
          <div class="code-wrap">
            <div class="code-header"><span>Batch from separate per-AOV folders + explicit OCIO display/view/input</span><button class="copy-btn" type="button">Copy</button></div>
            <pre><code>python -m pixelref render wf01_template.pxref \\
  --folder separate_aovs \\
  --name "{{{{Asset}}}}_{{{{Version}}}}_AOVs" \\
  --ocio ocio://default \\
  --display "sRGB - Display" \\
  --view "ACES 2.0 - SDR 100 nits (Rec.709)" \\
  --input-colorspace ACEScg \\
  --out renders/</code></pre>
          </div>
        </section>"""

    hero_figure = (
        f'<figure class="docs-figure"><img src="{html.escape(hero_img)}" '
        f'alt="{html.escape(ep.title)}" data-zoomable /></figure>'
        if hero_img
        else ""
    )

    page = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Tutorial: {html.escape(ep.title)} — pixelRef</title>
  <meta name="description" content="{html.escape(ep.subtitle)}" />
  <link rel="icon" href="../assets/img/logo.ico" />
  <link rel="stylesheet" href="../assets/css/style.css" />
  <style>
    .aov-toolbar {{
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 0.75rem;
      margin: 1rem 0 1.25rem;
      padding: 0.75rem 1rem;
      background: var(--bg-card);
      border: 1px solid var(--border);
      border-radius: var(--radius-sm);
    }}
    .aov-seg {{ display: inline-flex; gap: 0.35rem; }}
    .aov-seg button, .aov-media-toggle, .aov-copy-notes {{
      border: 1px solid var(--border);
      background: var(--bg-elevated);
      color: var(--text);
      font: inherit;
      font-size: 0.85rem;
      font-weight: 600;
      padding: 0.38rem 0.75rem;
      border-radius: 6px;
      cursor: pointer;
    }}
    .aov-seg button.active {{
      background: var(--accent, #e67846);
      border-color: var(--accent, #e67846);
      color: #fff;
    }}
    .aov-copy-notes {{ margin-left: auto; }}
    .aov-beat {{
      margin: 1.5rem 0 2rem;
      padding: 1.25rem;
      background: var(--bg-card);
      border: 1px solid var(--border);
      border-radius: var(--radius-sm);
    }}
    .aov-beat h3 {{ margin-top: 0; display: flex; align-items: center; gap: 0.6rem; flex-wrap: wrap; }}
    .aov-step-tag {{
      font-size: 0.78rem;
      font-weight: 700;
      padding: 0.18rem 0.55rem;
      border-radius: 999px;
      background: var(--bg-elevated);
      border: 1px solid var(--border);
    }}
    .aov-figure {{ margin: 0.85rem 0 1rem; }}
    .aov-media-bar {{
      display: flex;
      align-items: center;
      gap: 0.5rem;
      margin-bottom: 0.45rem;
    }}
    .aov-media-toggle {{ margin-left: auto; font-size: 0.78rem; padding: 0.22rem 0.6rem; }}
    .aov-callout {{
      margin-top: 0.75rem;
      padding: 0.7rem 0.95rem;
      border-left: 3px solid #6fd3a7;
      background: rgba(111, 211, 167, 0.08);
      border-radius: 0 6px 6px 0;
      font-size: 0.92rem;
    }}
    .aov-sb-only {{ display: none; }}
    body.aov-sb-mode .aov-sb-only {{ display: block; }}
    .aov-sb-drawer {{
      margin-top: 0.9rem;
      padding: 0.85rem 1rem;
      border: 1px dashed var(--border);
      border-radius: 8px;
      background: var(--bg-code);
    }}
    .aov-sb-meta {{ display: flex; align-items: center; gap: 0.75rem; flex-wrap: wrap; margin-bottom: 0.55rem; }}
    .aov-sb-status {{ margin-left: auto; background: var(--bg-card); color: var(--text); border: 1px solid var(--border); border-radius: 6px; padding: 0.22rem 0.5rem; }}
    .aov-director {{ font-size: 0.88rem; color: var(--text-muted); margin: 0 0 0.5rem; }}
    .aov-narration {{ padding: 0.55rem 0.75rem; border-radius: 6px; background: var(--bg-card); border: 1px solid var(--border); margin-bottom: 0.55rem; }}
    .aov-narration-label {{ display: block; font-size: 0.72rem; text-transform: uppercase; letter-spacing: 0.06em; color: var(--text-muted); margin-bottom: 0.2rem; }}
    .aov-narration p {{ margin: 0; font-size: 0.92rem; }}
    .aov-sb-comment {{ width: 100%; padding: 0.4rem 0.65rem; border-radius: 6px; border: 1px solid var(--border); background: var(--bg-card); color: var(--text); font: inherit; font-size: 0.85rem; }}
    .aov-grid {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(280px, 1fr));
      gap: 1rem;
      margin: 1rem 0 1.5rem;
    }}
    .aov-grid .docs-figure {{ margin: 0; }}
    .aov-pack-links {{ display: flex; flex-wrap: wrap; gap: 0.6rem; margin-top: 0.75rem; }}
    .aov-pack-links a {{
      display: inline-block;
      padding: 0.35rem 0.75rem;
      border-radius: 6px;
      border: 1px solid var(--border);
      background: var(--bg-elevated);
      font-size: 0.86rem;
    }}
  </style>
</head>
<body>
  <header class="site-header">
    <div class="container nav-inner">
      <a class="brand" href="../">
        <img src="../assets/img/logo_64.png" alt="pixelRef logo" />
        <span>pixelRef</span>
      </a>
      <button class="nav-toggle" aria-label="Toggle navigation" aria-expanded="false">☰</button>
      <nav class="nav-links" aria-label="Primary">
        <a href="../#why">Why pixelRef</a>
        <a href="../#features">Features</a>
        <a href="../#scripting">Scripting &amp; Plugins</a>
        <a href="../#quickstart">Quick Start</a>
        <a href="../tutorials/">Tutorials</a>
        <a class="active" href="./">Docs</a>
        <a class="nav-cta" href="https://github.com/AnhTuWally/pixelRef" target="_blank" rel="noopener">GitHub</a>
      </nav>
    </div>
  </header>

  <main class="container docs-layout">
    <aside class="docs-sidebar" aria-label="Tutorial steps">
      <h4>Multi-AOV Tutorial</h4>
      <ul>
        {"".join(sidebar_links)}
      </ul>
    </aside>

    <article class="docs-content">
      <section id="overview">
        <div class="section-eyebrow">Workflow Storyboard · GIF Guide</div>
        <h1>{html.escape(ep.title)}</h1>
        <p class="lead">{html.escape(ep.subtitle)}</p>

        <div class="aov-toolbar">
          <div class="aov-seg" role="group" aria-label="View mode">
            <button type="button" class="active" id="aov-btn-guide">Artist Guide</button>
            <button type="button" id="aov-btn-sb">Video Storyboard</button>
          </div>
          <span style="color: var(--text-muted); font-size: 0.88rem;">{len(ep.beats)} GIF steps · Est. runtime ~{_fmt_ts(running)}</span>
          <button type="button" class="aov-copy-notes aov-sb-only" id="aov-copy-notes">Copy Review Notes</button>
        </div>

        {hero_figure}

        <div class="doc-card" style="margin-bottom: 1.5rem;">
          <div class="doc-card-head">
            <h3>Practice EXR &amp; Template Pack</h3>
            <span class="badge">Ready to Run</span>
          </div>
          <p>
            Download the complete multi-layer EXR pack (<code>orb_copper_v003.exr</code>, <code>orb_jade_v002.exr</code>,
            <code>orb_obsidian_v004.exr</code>, <code>separate_aovs/</code>, batch manifests, and the 3 <code>.pxref</code> boards):
          </p>
          <div class="aov-pack-links">
            <a href="{dl_base}/pixelref-aov-contact-sheet-pack.zip" download>Download Full Practice Pack (.zip)</a>
            <a href="{dl_base}/wf01_basic.pxref" download>wf01_basic.pxref</a>
            <a href="{dl_base}/wf01_start.pxref" download>wf01_start.pxref</a>
            <a href="{dl_base}/wf01_template.pxref" download>wf01_template.pxref</a>
            <a href="{dl_base}/wf01_aov_grid.pxref" download>wf01_aov_grid.pxref</a>
            <a href="{dl_base}/lookdev_batch.json" download>lookdev_batch.json</a>
          </div>
        </div>
      </section>

      {"".join(chapter_sections)}
      {renders_section}
      <p><a href="./">← Back to the Documentation Hub</a></p>
    </article>
  </main>

  <footer class="site-footer">
    <div class="container footer-inner">
      <div><strong>pixelRef</strong> · MIT License</div>
      <div class="footer-links">
        <a href="../">Home</a>
        <a href="./">Documentation</a>
        <a href="https://github.com/AnhTuWally/pixelRef" target="_blank" rel="noopener">GitHub Repository</a>
      </div>
    </div>
  </footer>

  <div id="lightbox" class="lightbox" role="dialog" aria-modal="true" aria-label="Screenshot preview">
    <button id="lightbox-close" class="lightbox-close" type="button" aria-label="Close preview">✕ Close</button>
    <img id="lightbox-img" src="" alt="" />
  </div>

  <script src="../assets/js/main.js"></script>
  <script>
    (function () {{
      const KEY = "pixelref_gh_storyboard_{html.escape(ep.id)}";
      const state = JSON.parse(localStorage.getItem(KEY) || "{{}}");
      const save = () => localStorage.setItem(KEY, JSON.stringify(state));
      const bGuide = document.getElementById("aov-btn-guide");
      const bSB = document.getElementById("aov-btn-sb");
      const setMode = (sb) => {{
        document.body.classList.toggle("aov-sb-mode", sb);
        bGuide.classList.toggle("active", !sb);
        bSB.classList.toggle("active", sb);
      }};
      bGuide.addEventListener("click", () => setMode(false));
      bSB.addEventListener("click", () => setMode(true));

      document.querySelectorAll(".aov-sb-status").forEach((sel) => {{
        const bid = sel.dataset.beat;
        if (state[bid] && state[bid].status) sel.value = state[bid].status;
        sel.addEventListener("change", () => {{
          state[bid] = state[bid] || {{}};
          state[bid].status = sel.value;
          save();
        }});
      }});
      document.querySelectorAll(".aov-sb-comment").forEach((inp) => {{
        const bid = inp.dataset.beat;
        if (state[bid] && state[bid].comment) inp.value = state[bid].comment;
        inp.addEventListener("input", () => {{
          state[bid] = state[bid] || {{}};
          state[bid].comment = inp.value;
          save();
        }});
      }});
      document.querySelectorAll(".aov-media-toggle").forEach((btn) => {{
        btn.addEventListener("click", () => {{
          const img = btn.closest("figure").querySelector("img");
          const showStill = btn.dataset.showing === "gif";
          img.src = showStill ? btn.dataset.still : btn.dataset.gif;
          btn.dataset.showing = showStill ? "still" : "gif";
          btn.textContent = showStill ? "Play GIF" : "Show Still";
        }});
      }});
      const copyNotes = document.getElementById("aov-copy-notes");
      if (copyNotes) {{
        copyNotes.addEventListener("click", async () => {{
          const lines = ["# Storyboard Review: {html.escape(ep.id)}"];
          document.querySelectorAll(".aov-sb-drawer").forEach((el) => {{
            const bid = el.dataset.beat;
            const st = el.querySelector(".aov-sb-status").value;
            const note = el.querySelector(".aov-sb-comment").value.trim();
            lines.push("- **" + bid + "** [" + st + "]" + (note ? ": " + note : ""));
          }});
          try {{
            await navigator.clipboard.writeText(lines.join("\\n"));
            copyNotes.textContent = "Copied!";
            setTimeout(() => (copyNotes.textContent = "Copy Review Notes"), 1600);
          }} catch (_err) {{
            prompt("Copy storyboard review notes:", lines.join("\\n"));
          }}
        }});
      }}
    }})();
  </script>
</body>
</html>
"""
    html_path.write_text(page, encoding="utf-8")
    return html_path


def export_gh_pages(
    ep_id_or_slug: str,
    gh_pages_dir: Path,
    *,
    out_root: Path | None = None,
) -> dict[str, Any]:
    """Copy images/downloads and generate ``docs/aov-contact-sheets.html`` in a ``gh-pages`` checkout."""
    ep = load_episode(ep_id_or_slug)
    ep_build = (out_root or BUILD_DIR) / ep.id
    timings_path = ep_build / "audio" / "timings.json"
    if timings_path.exists():
        timings = json.loads(timings_path.read_text(encoding="utf-8"))
    else:
        timings = synthesize_episode(ep, engine_name="dry-run", out_root=out_root)

    img_src = IMAGES_DIR / ep.id
    img_dst = gh_pages_dir / "assets" / "img" / "aov-contact-sheets"
    if img_dst.exists():
        shutil.rmtree(img_dst)
    shutil.copytree(img_src, img_dst)

    dl_dst = gh_pages_dir / "assets" / "downloads" / "aov-contact-sheets"
    dl_dst.mkdir(parents=True, exist_ok=True)
    for bname in ("wf01_basic.pxref", "wf01_start.pxref", "wf01_template.pxref", "wf01_aov_grid.pxref"):
        bsrc = BOARDS_DIR / bname
        if bsrc.exists():
            shutil.copy2(bsrc, dl_dst / bname)

    pack_dir = ASSETS_DIR / "aov_pack"
    for fname in ("lookdev_batch.json", "lookdev_batch.csv", "aov_grid_shot.json", "jade_v002_inputs.json", "macbeth_chart.png"):
        fsrc = pack_dir / fname
        if fsrc.exists():
            shutil.copy2(fsrc, dl_dst / fname)

    zip_path = dl_dst / "pixelref-aov-contact-sheet-pack.zip"
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for bname in ("wf01_basic.pxref", "wf01_start.pxref", "wf01_template.pxref", "wf01_aov_grid.pxref"):
            bsrc = BOARDS_DIR / bname
            if bsrc.exists():
                zf.write(bsrc, bname)
        if pack_dir.exists():
            for item in sorted(pack_dir.rglob("*")):
                if item.is_file():
                    zf.write(item, Path("aov_pack") / item.relative_to(pack_dir))

    renders_dir = img_src / "renders"
    renders = (
        {
            "copper": renders_dir / "copper_v003.png",
            "jade": renders_dir / "jade_v002.png",
            "obsidian": renders_dir / "obsidian_v004.png",
            "builtin": renders_dir / "copper_v003_builtin_srgb.png",
            "grid": renders_dir / "aov_grid_shot.png",
        }
        if (renders_dir / "copper_v003.png").exists()
        else None
    )
    html_path = render_gh_pages_html(ep, timings, gh_pages_dir=gh_pages_dir, renders=renders)
    return {"html": html_path, "images_dir": img_dst, "downloads_dir": dl_dst, "zip": zip_path}


def generate_storyboard(
    ep_id_or_slug: str,
    *,
    mode: str = "offscreen",
    force: bool = False,
    skip_record: bool = False,
    only_missing: bool = False,
    out_root: Path | None = None,
    gh_pages_dir: Path | None = None,
) -> dict[str, Any]:
    """Run validate -> boards -> dry-run TTS -> record -> GIF extraction -> HTML storyboard site."""
    ep = load_episode(ep_id_or_slug)
    errors = validate_episode(ep.id)
    if errors:
        raise ValueError("Episode validation failed:\n" + "\n".join(errors))

    built_boards: list[Path] = []
    if ep.id in BUILDERS:
        built_boards = build_episode_boards(ep.id, force_assets=force)

    ep_build = (out_root or BUILD_DIR) / ep.id
    timings_path = ep_build / "audio" / "timings.json"
    if force or not timings_path.exists():
        timings = synthesize_episode(ep, engine_name="dry-run", force=force, out_root=out_root)
    else:
        timings = json.loads(timings_path.read_text(encoding="utf-8"))

    clips_dir = ep_build / "clips"
    if not skip_record or not all((clips_dir / f"{b.id}.mp4").exists() for b in ep.beats):
        record_episode(ep.id, mode=mode, out_root=out_root, only_missing=only_missing)

    manifest = load_manifest()
    fps_default = int(manifest.video.get("fps", 30))
    gifs_dir = IMAGES_DIR / ep.id
    generated_gifs: list[Path] = []
    for beat in ep.beats:
        if not beat.gif:
            continue
        clip_path = clips_dir / f"{beat.id}.mp4"
        if not clip_path.exists():
            continue
        gif_path = gifs_dir / f"{beat.gif}.gif"
        clip_to_gif(
            clip_path,
            gif_path,
            start_s=beat.gif_start,
            duration_s=beat.gif_duration,
            fps=beat.gif_fps or min(12, fps_default),
            width=beat.gif_width or 960,
        )
        generated_gifs.append(gif_path)

    renders: dict[str, Path] | None = None
    if ep.id == "wf01":
        renders = _render_wf01_examples(IMAGES_DIR / ep.id / "renders")

    html_path = render_storyboard_html(ep, timings, renders=renders)
    gh_out = export_gh_pages(ep.id, gh_pages_dir, out_root=out_root) if gh_pages_dir is not None else None
    return {
        "boards": built_boards,
        "gifs": generated_gifs,
        "renders": renders or {},
        "html": html_path,
        "gh_pages": gh_out,
    }
