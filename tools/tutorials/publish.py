"""Publishing text for an episode: YouTube title, description, tags and pinned comment.

One source for both Review Studio's Publish tab and ``youtube.md``. The text lives in the episode's
optional ``youtube:`` block in ``episode.yaml``; anything missing there gets a default built from the
episode itself (summary, chapters, keycaps, the next episode in the series manifest).

The description is a template: ``{chapters}`` becomes the chapter timestamps from the latest voice
timings, ``{shortcuts}`` the shortcut list and ``{pinned}`` the pinned-comment question, so
re-voicing or re-cutting never leaves them stale.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import yaml

from . import BUILD_DIR
from .schema import EpisodeSpec, load_manifest

TITLE_MAX = 100  # YouTube's limits
DESCRIPTION_MAX = 5000
TAGS_MAX = 500
TITLE_IDEAL = 70  # longer titles get cut off in search results and on phones


def fmt_timestamp(seconds: float) -> str:
    s = int(round(seconds))
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60:02d}:{s % 60:02d}"


def chapter_starts(ep: EpisodeSpec, out_root: Path | None = None) -> tuple[list[tuple[str, float]], float]:
    """Each chapter's title and start time, and the total length, from the episode's voice timings."""
    ep_build = (out_root or BUILD_DIR) / ep.id
    tpath = ep_build / "audio" / "timings.json"
    cut = ep_build / "chapters.json"  # the final edit's exact times, while the voice hasn't changed since
    if cut.exists() and (not tpath.exists() or cut.stat().st_mtime >= tpath.stat().st_mtime):
        try:
            data = json.loads(cut.read_text(encoding="utf-8"))
            return [(str(t), float(ts)) for t, ts in data["chapters"]], float(data["total"])
        except (OSError, ValueError, KeyError, TypeError):
            pass
    rows: list[dict[str, Any]] = []
    if tpath.exists():
        try:
            rows = list(json.loads(tpath.read_text(encoding="utf-8")).get("beats", []))
        except (OSError, ValueError):
            rows = []
    titles = {c.id: c.title for c in ep.chapters}
    starts: list[tuple[str, float]] = []
    seen: set[str] = set()
    elapsed = 0.0
    for row in rows:
        chap = str(row.get("chapter", ""))
        if chap not in seen:
            seen.add(chap)
            starts.append((titles.get(chap, chap), elapsed))
        elapsed += float(row.get("total_duration", 0.0))
    return starts, elapsed


def chapters_text(starts: list[tuple[str, float]]) -> str:
    return "\n".join(f"{fmt_timestamp(t)} {title}" for title, t in starts)


_EP01_SHORTCUTS = [
    "`Ctrl + V` — Paste a picture straight from your clipboard",
    "`Scroll Wheel` — Zoom smoothly in and out",
    "`Space + Drag` (or Middle-Drag) — Glide around the canvas",
    "`Shift + F` — Rescue yourself! Frame every picture on the board",
    "`F` — Zoom straight to the picture you clicked",
    "`Ctrl + S` — Save your board as one neat `.pxref` file",
]
_EP01_INTRO = ("In this cosy, zero-jargon walkthrough, we take our first steps in pixelRef — no scary menus, "
               "no tech talk, just a comfy canvas for your art references!")
_EP01_PINNED = ("Have you tried making your first board yet? Drop a comment if you got stuck on anything — or tell me "
                "what kind of art you're collecting references for! 🎨✨")


def default_shortcuts(ep: EpisodeSpec) -> list[str]:
    """The keycaps the episode shows, once each, labelled with the step that shows them."""
    if ep.number == 1 and not ep.id.startswith("wf"):
        return list(_EP01_SHORTCUTS)
    seen: dict[str, str] = {}
    for beat in ep.beats:
        for action in beat.actions:
            key = action.params.get("keycap") or (action.params.get("text") if action.type == "set_keycap" else None)
            if key and key not in seen:
                seen[str(key)] = beat.title.split("·", 1)[-1].strip()
    return [f"`{k}` — {v}" for k, v in seen.items()]


def next_episode_title(ep: EpisodeSpec) -> str:
    try:
        episodes = load_manifest().episodes
    except Exception:  # noqa: BLE001  (no manifest: no "up next" line)
        return ""
    later = sorted((e for e in episodes if str(e.get("id", "")).startswith(ep.id[:2])
                    and int(e.get("number", 0)) == ep.number + 1), key=lambda e: e.get("number", 0))
    if not later:
        return ""
    e = later[0]
    return f"Episode {int(e['number'])}: {e.get('title', '')}"


def _plain_shortcut(line: str) -> str:
    """Markdown shortcut line -> plain text for YouTube (no backticks)."""
    return line.replace("`", "")


def default_description(ep: EpisodeSpec) -> str:
    """A paste-ready description template for an episode with no ``youtube.description``."""
    yt = ep.youtube or {}
    parts = [str(ep.summary or ep.subtitle).strip()]
    intro = str(yt.get("intro") or (_EP01_INTRO if ep.number == 1 and not ep.id.startswith("wf") else "")).strip()
    if intro:
        parts.append(intro)
    parts.append("⏱️ Chapters\n{chapters}")
    parts.append("⌨️ Shortcuts from today\n{shortcuts}")
    if ep.board:
        parts.append(f"🎨 Practice along\nGrab the practice board ({ep.board}) and try it yourself!")
    nxt = next_episode_title(ep)
    if nxt:
        parts.append(f"📺 Up next, {nxt}")
    parts.append("{pinned}")
    return "\n\n".join(p for p in parts if p)


def publish_fields(ep: EpisodeSpec, out_root: Path | None = None, *,
                   starts: list[tuple[str, float]] | None = None, total: float | None = None) -> dict[str, Any]:
    """Everything the Publish tab shows: stored or default text, and the description filled in.

    *starts*/*total* override the chapter times (the final edit passes its exact clip lengths)."""
    yt = ep.youtube or {}
    if starts is None or total is None:
        starts, total = chapter_starts(ep, out_root)
    shortcuts = [str(s) for s in yt.get("shortcuts") or []] or default_shortcuts(ep)
    titles = [str(t) for t in yt.get("titles") or []]
    title = str(yt.get("title") or (titles[0] if titles else ep.title))
    alternatives = [t for t in dict.fromkeys([*titles, ep.title, f"{ep.short_title} | pixelRef Ep {ep.number:02d}"])
                    if t != title]
    template = str(yt.get("description") or default_description(ep))
    tags = [str(t) for t in (yt.get("tags") or ep.tags or [])]
    pinned = str(yt.get("pinned") or "").strip() or (
        _EP01_PINNED if ep.number == 1 and not ep.id.startswith("wf")
        else f"Which trick from {ep.short_title} will you try first? Tell me what you'd like to see next! 🎨✨")
    chapters = chapters_text(starts)
    shortcuts_plain = "\n".join(f"• {_plain_shortcut(s)}" for s in shortcuts)
    return {
        "title": title,
        "alternatives": alternatives,
        "description_template": template,
        "description_custom": bool(yt.get("description")),
        "description": fill_description(template, chapters, shortcuts_plain, pinned),
        "chapters": chapters,
        "shortcuts": shortcuts,
        "shortcuts_text": shortcuts_plain,
        "tags": tags,
        "pinned": pinned,
        "total_duration": round(total, 2),
        "limits": {"title": TITLE_MAX, "title_ideal": TITLE_IDEAL, "description": DESCRIPTION_MAX, "tags": TAGS_MAX},
    }


def fill_description(template: str, chapters: str, shortcuts: str, pinned: str = "") -> str:
    """Fill the placeholders: {chapters}, {shortcuts} and {pinned}."""
    chapters = chapters or "(chapter times appear once the voice is recorded: run tts)"
    return (template.replace("{chapters}", chapters).replace("{shortcuts}", shortcuts)
            .replace("{pinned}", pinned).strip())


# ---- Saving the youtube: block -------------------------------------------------------------------


class _BlockDumper(yaml.SafeDumper):
    pass


def _str_presenter(dumper: yaml.SafeDumper, value: str) -> Any:
    style = "|" if "\n" in value else None
    return dumper.represent_scalar("tag:yaml.org,2002:str", value, style=style)


_BlockDumper.add_representer(str, _str_presenter)

_TOP_KEY = re.compile(r"^[A-Za-z_][\w-]*:", re.M)


def write_youtube_block(yaml_path: Path, updates: dict[str, Any]) -> dict[str, Any]:
    """Merge *updates* into the top-level ``youtube:`` block of an episode.yaml, leaving the rest of the
    file (comments, layout, line endings) as it was. Empty values remove their key."""
    raw = yaml_path.read_bytes()
    crlf = b"\r\n" in raw
    text = raw.decode("utf-8").replace("\r\n", "\n")
    data = yaml.safe_load(text) or {}
    block = dict(data.get("youtube") or {})
    for key, value in updates.items():
        if value in (None, "", [], {}):
            block.pop(key, None)
        else:
            block[key] = value
    order = ["title", "titles", "description", "intro", "shortcuts", "pinned", "tags"]
    block = {k: block[k] for k in [*order, *block] if k in block}
    dumped = yaml.dump({"youtube": block}, Dumper=_BlockDumper, sort_keys=False, allow_unicode=True, width=4096) if block else ""

    m = re.search(r"^youtube:.*$", text, re.M)
    if m:
        nxt = _TOP_KEY.search(text, m.end() + 1)
        end = nxt.start() if nxt else len(text)
        text = text[:m.start()] + dumped + ("\n" if nxt and dumped else "") + text[end:]
    elif dumped:
        anchor = re.search(r"^chapters:", text, re.M)
        at = anchor.start() if anchor else len(text)
        text = text[:at] + dumped + ("\n" if anchor else "") + text[at:]
    yaml.safe_load(text)  # never write a file that no longer parses
    out = text.replace("\n", "\r\n") if crlf else text
    yaml_path.write_bytes(out.encode("utf-8"))
    return block
