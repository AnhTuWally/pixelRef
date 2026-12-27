"""Build releases/data.js (the release timeline's data) from pixelRef's CHANGELOG.md.

    python releases/build.py /path/to/pixelRef/CHANGELOG.md

Each `## [x.y.z] - date` section becomes a release; each `### Kind — Title` a feature group; each
bullet an item. FLAIR gives a release its emoji, codename and one-liner: add one for a new
release (a release without one still shows, with a default).
"""

from __future__ import annotations

import html
import json
import re
import sys
from pathlib import Path

REPO = "https://github.com/AnhTuWally/pixelRef"

FLAIR = {
    "1.8.4": ("💍", "Put a Ring on It",
              "A glass ring menu on right-click, a start screen that glows, and a focus mode with nothing but your board."),
    "1.8.3": ("🧊", "Nobody Freeze", "Two windows stop waiting for each other, and two crashes are gone."),
    "1.8.2": ("🖼️", "Room With a View(port)",
              "Boards in several windows, pictures that share a source, and an agent that works on the board you have open."),
    "1.8.1": ("🐩", "Good Bot, Good Dog",
              "Claude Code moves in next to your board, and EXR backdrops vanish with a click."),
    "1.8.0": ("🐧", "Penguin Approved", "Linux downloads: one AppImage, nothing to install. Waddle on in."),
    "1.7.7": ("🚪", "Open With… Us", "Images, movies, sequences, 3D models: point pixelRef at a file and it's on a board."),
    "1.7.6": ("🧳", "Packing Light", "A compact sidebar, stacks that show what a drag will do, and a smaller download."),
    "1.7.5": ("🔎", "Read the Fine Print", "Markdown notes, document stacks and a magnifier for pixel peepers."),
    "1.7.4": ("👣", "Step by Step (by Step)", "Several step sequences on one board, and a Vary Style button for the indecisive."),
    "1.7.3": ("🗂️", "Bin There, Filed That",
              "A Board Library with bins, tags and a radial map. Move your boards; they'll still be found."),
    "1.7.2": ("💅", "Style Points", "Save your favourite note looks, and only one ruler gets to be the boss."),
    "1.7.0": ("🧪", "Colour Scientist Arc",
              "A Node Editor, scopes, CDL grades and OCIO on every pixel. We got very, very nerdy."),
    "1.6.0": ("🧲", "Magnet Season", "Swap things, snap things, pull things. Groups finally look like groups."),
    "1.5.9": ("📣", "Psst, Update", "The update check stops whispering and starts telling you. Once."),
    "1.5.8": ("🩹", "Bracket Surgery", "[ and ] work again. Two shortcuts fought over one key; both lost."),
    "1.5.7": ("📏", "Straight Lines Only", "A line tool, a calmer launch and sharing on your terms."),
    "1.5.6": ("🍿", "Popcorn Mode", "YouTube and Vimeo on the board, Alembic models, and clicks that stop nudging."),
    "1.5.5": ("🏭", "Template Factory",
              "Templates, render areas, sub-canvases, round crops. The board learned to make boards."),
    "1.5.3": ("💡", "Let There Be Light", "The 3D viewer shows where the light comes from. Drag it. Feel powerful."),
    "1.5.0 – 1.5.4": ("🏷️", "Label Maker", "Name labels, a right-click menu with manners, and big boards that don't sulk."),
    "1.4.0": ("🌈", "Colour Me Managed", "OCIO arrives. Your EXRs stop lying to you."),
    "1.3.0": ("🎞️", "Frame by Frame", "EXR images and image sequences. Scrub it like you mean it."),
    "1.2.0": ("🧰", "The Kitchen Sink", "Code blocks, Find, tags, palettes, snap to grid, portable mode. Yes, all of it."),
    "1.1.0": ("📂", "Tab Hoarder", "A Files panel for people with 40 boards open. We see you."),
    "1.0.0": ("🐣", "Hello, Canvas", "The infinite canvas hatches. Everything below this line is a flex."),
}
DATES = {"1.5.0 – 1.5.4": "2026-11-14"}  # sections the changelog left undated (from the tags)
DEFAULT_FLAIR =("🚀", "Fresh Drop", "New things. Shiny things. Go look.")
KINDS = {"added": "added", "changed": "changed", "fixed": "fixed", "performance": "perf", "tests": "tests"}
FIRST = {"version": "1.0.0", "date": "2026-10-20",
         "groups": [{"kind": "added", "title": "pixelRef 1.0", "items": [
             "The first tagged release: the infinite reference board, ready to fill. "
             f'See <a href="{REPO}/releases/tag/v1.0.0" target="_blank" rel="noopener">v1.0.0 on GitHub</a>.']}]}


def inline(text: str) -> str:
    """Markdown inline → HTML: code, bold, emphasis, links (repo-relative ones to GitHub)."""
    codes: list[str] = []

    def code(m: re.Match) -> str:  # set aside, so bold and emphasis can span it but not change it
        codes.append(f"<code>{html.escape(m.group(1))}</code>")
        return f"\0{len(codes) - 1}\0"

    def link(m: re.Match) -> str:
        url = m.group(2)
        if not re.match(r"https?://", url):
            url = f"{REPO}/blob/main/{url.lstrip('./')}"
        return f'<a href="{html.escape(url)}" target="_blank" rel="noopener">{m.group(1)}</a>'

    text = html.escape(re.sub(r"`([^`]+)`", code, text), quote=False)
    text = re.sub(r"\[([^\]]+)\]\(([^)\s]+)\)", link, text)
    text = re.sub(r"\*\*(.+?)\*\*(?!\*)", r"<strong>\1</strong>", text)
    text = re.sub(r"(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?![\w*])", r"<em>\1</em>", text)
    return re.sub(r"\0(\d+)\0", lambda m: codes[int(m.group(1))], text)


def parse(changelog: str) -> list[dict]:
    releases: list[dict] = []
    release = group = None
    item: list[str] | None = None

    def flush_item():
        nonlocal item
        if item and group is not None:
            group["items"].append(inline(" ".join(s.strip() for s in item)))
        item = None

    for line in changelog.splitlines():
        head = re.match(r"^## \[(.+?)\](?:\s*-\s*(\S+))?", line)
        if head:
            flush_item()
            if head.group(1).lower() == "unreleased":
                release = group = None
                continue
            release = {"version": head.group(1), "date": head.group(2) or "", "groups": []}
            releases.append(release)
            group = None
            continue
        if release is None:
            continue
        sub = re.match(r"^### (\w+)(?:\s*[—-]\s*(.+))?", line)
        if sub:
            flush_item()
            group = {"kind": KINDS.get(sub.group(1).lower(), "changed"),
                     "title": inline(sub.group(2) or ""), "items": []}
            release["groups"].append(group)
            continue
        if group is None:
            if line.strip():  # loose text before any ### heading
                group = {"kind": "changed", "title": "", "items": []}
                release["groups"].append(group)
            else:
                continue
        if re.match(r"^- ", line):
            flush_item()
            item = [line[2:]]
        elif re.match(r"^\s+- ", line) and item is not None:
            item.append("· " + line.strip()[2:])
        elif line.strip() and item is not None:
            item.append(line)
        elif line.strip():
            flush_item()
            item = [line]
        else:
            flush_item()
    flush_item()
    return releases


def headline(group: dict) -> list[str]:
    """Short feature names for a group: its title, else the bold leads of its items."""
    if group["title"]:
        return [group["title"]]
    leads = []
    for item in group["items"]:
        m = re.match(r"<strong>(.+?)</strong>", item)
        if m and len(m.group(1)) <= 48:
            leads.append(m.group(1).rstrip(":.").strip())
    return leads


def main() -> None:
    source = Path(sys.argv[1] if len(sys.argv) > 1 else "../CHANGELOG.md")
    releases = [r for r in parse(source.read_text(encoding="utf-8"))
                if any(g["items"] for g in r["groups"]) and "see git history" not in json.dumps(r)]
    releases.append(FIRST)
    for r in releases:
        r["emoji"], r["codename"], r["tagline"] = FLAIR.get(r["version"], DEFAULT_FLAIR)
        r["date"] = r["date"] or DATES.get(r["version"], "")
        r["headlines"] = [h for g in r["groups"] if g["kind"] in ("added", "changed", "perf")
                          for h in headline(g)][:8]
        r["tag"] = "v" + r["version"] if re.fullmatch(r"\d+\.\d+\.\d+", r["version"]) else ""
    out = Path(__file__).with_name("data.js")
    out.write_text("// Generated by releases/build.py from CHANGELOG.md: don't edit by hand.\n"
                   "window.RELEASES = " + json.dumps(releases, ensure_ascii=False, indent=1) + ";\n",
                   encoding="utf-8")
    print(f"{out}: {len(releases)} releases, {sum(len(g['items']) for r in releases for g in r['groups'])} items")


if __name__ == "__main__":
    main()
