"""Scaffold a new episode folder from its ``series_manifest.yaml`` entry."""

from __future__ import annotations

from pathlib import Path

from . import EPISODES_DIR
from .schema import load_manifest

_EPISODE_YAML = """\
id: "{id}"
track: {track}
number: {number}
title: "{title}"
short_title: "{short_title}"
subtitle: ""
# Practice board opened by `open_board` actions. Add a builder for "{id}" in board_builder.py BUILDERS,
# then run `python -m tools.tutorials boards {id}`. Until then, beats start from `new_empty_board`.
board: ""
summary: >
  TODO: one or two sentences for the YouTube description.
tags:
  - pixelRef
  - pixelRef tutorial

chapters:
  - id: intro
    title: "Welcome!"
  - id: main
    title: "TODO: first topic"
  - id: outro
    title: "Your Turn!"

# Narration lives in script.md (one `## <beat id>` section per beat).
# Time actions by what the narrator says:  at: "drag across"   or   {{at: "drag across", offset: -0.2}}
# `python -m tools.tutorials timeline {id} --words` shows every word's time once `tts` has run.
beats:
  - id: b01_intro_card
    chapter: intro
    title: "{title}"
    director_note: "Title card."
    pause_before: 0.25
    pause_after: 0.9
    actions:
      - type: title_card
        badge: "EPISODE {number:02d}  ·  {track_badge}"
        heading: "{short_title}"
        subheading: "TODO: subheading"

  - id: b02_first_step
    chapter: main
    title: "Step 1 · TODO"
    director_note: "TODO: what the viewer sees."
    step_md: |
      TODO: the written-guide text for this step.
    pause_before: 0.3
    pause_after: 0.8
    actions:
      - type: new_empty_board
      - type: hide_panels
      - type: cursor_wiggle
        at: "TODO"

  - id: b03_outro_card
    chapter: outro
    title: "Your Turn!"
    director_note: "Outro card."
    pause_before: 0.35
    pause_after: 1.6
    actions:
      - type: outro_card
        heading: "TODO: outro heading"
        try_it: "Try it: TODO"
        next_ep: "{next_ep}"
"""

_SCRIPT_MD = """\
# Episode {number:02d} Spoken Script: {short_title}

<!--
  HOW THIS EPISODE IS MADE (python -m tools.tutorials ...):
    M1 Script   edit the paragraphs below (lines starting with `>` are visual cues, not spoken).
                Read docs/tutorials/review_rules.md first. A cue says HOW: which control (quick
                menu / shortcut), the cursor action and the camera, e.g.
                > [cursor sweeps the 4 columns; Quick Edit swatch -> Winter Blue (click)]
    M2 Voice    `tts {id}` then `review {id}` -> Voice tab: listen, edit, re-voice, approve
    M4 Picture  `chunk {id} <beat> --draft` or Rebuild in the review page -> Picture tab
    M5 Final    `edit {id}`
  Open notes from the review page: `notes {id}`; reply per note: `notes {id} --fixed n3="what changed"`.
  Do NOT rename the `## bXX_...` headings: they tie the audio to the video.
-->

## b01_intro_card
> [On screen: title card]

TODO: Hey there, welcome back! Today we're going to TODO.

---

## b02_first_step
> [On screen: TODO]

TODO: First, TODO.

---

## b03_outro_card
> [On screen: outro card]

TODO: Your turn! Try TODO, and I'll see you next time.
"""

_TUTORIAL_MD = """\
# Episode {number:02d}: {title}

> **{track_title}** · Zero tech skills needed

TODO: intro paragraph.

---

## 1. TODO
"""


def scaffold_episode(ep_id: str) -> list[Path]:
    """Create ``docs/tutorials/episodes/<slug>/`` with episode.yaml, script.md and tutorial.md."""
    manifest = load_manifest()
    entries = {e["id"]: e for e in manifest.episodes}
    if ep_id not in entries:
        raise SystemExit(f"{ep_id!r} is not in series_manifest.yaml; add it there first.")
    entry = entries[ep_id]
    ep_dir = EPISODES_DIR / entry["slug"]
    if ep_dir.exists():
        raise SystemExit(f"{ep_dir} already exists; not overwriting.")

    track = next((t for t in manifest.tracks if t["id"] == entry["track"]), {"title": f"Track {entry['track']}"})
    track_title = str(track["title"])
    order = [e["id"] for e in manifest.episodes]
    nxt = entries[order[order.index(ep_id) + 1]] if order.index(ep_id) + 1 < len(order) else None
    fields = {
        "id": ep_id,
        "track": int(entry["track"]),
        "number": int(entry["number"]),
        "title": str(entry["title"]).replace('"', "'"),
        "short_title": str(entry.get("short_title") or entry["title"]).replace('"', "'"),
        "track_title": track_title,
        "track_badge": track_title.split(":", 1)[-1].strip().upper(),
        "next_ep": (
            f"Up Next in Ep {int(nxt['number']):02d}: {nxt['title']}".replace('"', "'") if nxt else "See you next time!"
        ),
    }
    ep_dir.mkdir(parents=True)
    out = []
    for name, template in (("episode.yaml", _EPISODE_YAML), ("script.md", _SCRIPT_MD), ("tutorial.md", _TUTORIAL_MD)):
        path = ep_dir / name
        path.write_text(template.format(**fields), encoding="utf-8")
        out.append(path)
    return out
