# pixelRef for Artists — Cosy Step-by-Step Tutorial Series

Welcome! This series is made for **artists, illustrators, and creatives** — zero technical background needed. Every episode comes with:

- A gentle, plain-English **written guide** with pictures
- A ready-to-open **practice board** (`.pxref`) so you can follow along without hunting for photos
- A matching **YouTube script & automated 1080p video pipeline**

---

## Series Roadmap

### Track 1: Absolute Basics *(Zero experience needed)*
| Ep | Title | Guide | Practice Board | Status |
| --- | --- | --- | --- | --- |
| 01 | **Welcome to pixelRef: Opening, Adding Pictures & Moving Around** | [Read Guide](episodes/ep01-first-board/tutorial.md) | [ep01_start.pxref](boards/ep01_start.pxref) | Ready |
| 02 | **Moving, Resizing, Rotating & Cropping Without Mistakes** | [Read Guide](episodes/ep02-move-resize-crop/tutorial.md) | [ep02_start.pxref](boards/ep02_start.pxref) | Ready |
| 03 | **Never Get Lost: Right-Click Search, Clean Canvas & Multiple Boards** | [Read Guide](episodes/ep03-never-get-lost/tutorial.md) | [ep03_start.pxref](boards/ep03_start.pxref) | Ready |
| 04 | **Tidying a Messy Moodboard in Seconds** | [Read Guide](episodes/ep04-tidy-moodboard/tutorial.md) | [ep04_messy.pxref](boards/ep04_messy.pxref) | Ready |

### Track 2: Mark Up & Organise
| Ep | Title | Status |
| --- | --- | --- |
| 05 | Notes, Arrows, Freehand Sketching & Hiding Details | Planned |
| 06 | Perspective Lines & Measuring Proportions | Planned |
| 07 | Keeping Big Art Projects Organised | Planned |
| 08 | Connecting Ideas & Visual Mind-Maps | Planned |

### Track 3: Visual Superpowers
| Ep | Title | Status |
| --- | --- | --- |
| 09 | Colour Palettes, Value Checks & Non-Destructive Effects | Planned |
| 10 | Painting Side-by-Side: Always-on-Top, Ghost Mode & A/B Compare | Planned |
| 11 | Animated GIFs, Videos, YouTube Study & 3D Reference Models | Planned |

### Track 4: Share & Grow
| Ep | Title | Status |
| --- | --- | --- |
| 12 | Exporting Pictures, Editable PNGs, PDFs & Safe Snapshots | Planned |
| 13 | Interactive Boards, Reusable Sheet Templates & Live Reviews | Planned |
| 14 | Making pixelRef Yours (Zero-Code Macros, EXR/OCIO & Next Steps) | Planned |

### Workflow Deep-Dives & GIF Storyboards
| ID | Workflow | Storyboard Website | Practice Board | Status |
| --- | --- | --- | --- | --- |
| WF01 | **Asset Look Dev Contact Sheet (Interactive + Batch OCIO)** | [Open Storyboard](site/wf01-aov-contact-sheets/index.html) | [wf01_template.pxref](boards/wf01_template.pxref) | Ready |
| WF02 | **Holiday Commission Kanban & Info System (Christmas Commission Rush)** | [Read Guide](episodes/wf02-commission-kanban/tutorial.md) | — | Planned |

---

## Rebuilding Videos, Voiceovers & Practice Boards

Video files, voiceover audio, and captions render into `build/tutorials/` (gitignored):

```bash
# Check episode scripts and verify every shortcut against live pixelRef
python -m tools.tutorials validate ep01

# Rebuild the practice .pxref boards
python -m tools.tutorials boards ep01

# Synthesise voiceover + record 1080p app footage + edit final MP4 + YouTube chapters
python -m tools.tutorials render ep01 --tts-engine edge-tts
```

### Timing actions to the narration

Instead of hand-tuned seconds, any action can start on a phrase the narrator says, so a
re-worded or re-synthesised beat stays in sync:

```yaml
- type: draw_render_area
  at: "drag across"                     # start when the voice says these words
  tab_wait_until: "magic export"        # every *wait_until field takes a phrase too
  resize_wait_until: {at: "exact pixel size", edge: end, offset: -0.3}
```

- `at` / `*wait_until` / `wait_until.time` accept seconds (as before), a phrase, or
  `{at, offset, edge: start|end, occurrence}`. Phrases match the narration words, ignoring case and punctuation.
- `validate` fails if a phrase is no longer in the narration.
- `python -m tools.tutorials timeline wf01 [--beat b02_…] [--words]` lists each action's time against
  the narration and suggests a phrase anchor for every hard-coded number.

Word times come from the TTS engine when it reports them (edge-tts), else from forced
alignment of the audio if `faster-whisper` is installed (`pip install faster-whisper`; model via
`PIXELREF_ALIGN_MODEL`, default `base.en`), else they are estimated from character counts.
`timeline` shows which source a beat used. Captions use the same word times.

### Making an episode: milestones and review

| Milestone | Command | Review |
| --- | --- | --- |
| M0/M1 Script & storyboard | `python -m tools.tutorials new ep05`, edit `script.md` + `episode.yaml`, then `frames ep05` | `review ep05` → **Script** tab: read narration next to storyboard screenshots & planned actions, edit/save without TTS, approve |
| M2 Voice | `tts ep04`, then `review ep04` → **Voice** tab | listen; edit narration in the page and **Save & re-voice**; approve to lock beat lengths |
| M3 Board | `boards ep04` (add a builder to `board_builder.py` first) | open the `.pxref` |
| M4 Picture | **Rebuild draft** in the page (or `chunk ep04 <beat> --draft`) → **Picture** tab | watch; add notes; approve |
| M5 Final | `edit ep04` | full cut at the top of the Picture tab |
| M6 Publish | **Publish** tab (or `check ep04`) | thumbnail, final cut, YouTube text; **Upload check** must pass on the current cut before Approve or direct **Upload to YouTube** (`youtube-auth` / `upload ep04 --privacy unlisted`) |

The **Upload check** (`python -m tools.tutorials check ep04`, or the button in the Publish tab) tests the
file YouTube will get: format, audio/video sync, loudness (about −14 LUFS, true peak ≤ −1 dBTP), that every
line starts at least 0.15 s after its cut, and every beat's first word through Opus and AAC re-encodes like
YouTube's. Results with times you can click to play; a re-render makes them stale. Every text in the page
has a ⧉ copy button.

Every beat (and the full cut) has a **waveform** under its player: blue up to the playhead, ticks where
words start, amber marks at notes, chapter lines on the full cut. Click to seek; hover for the time and word.

Narration never starts on a cut: a beat whose TTS audio is loud from its first sample gets at least 0.2 s of
silence first, whatever its `pause_before` (`tts` prints which), and every narration fades in over 5 ms.
Without that, YouTube's re-encode can clip the first syllable even though the local file sounds fine.

Notes in the review page are a **Fix**, a **Change** or a **Question**, with an area (`script`, `voice`, `timing`,
`motion`, `glitch`), and are stamped with the playback time when you click into the note box, or marked
**Whole beat**. While you type, the page points out a note that looks like an earlier one (offering to reopen it)
and notes too short or vague to act on. The bar above the beats lists what needs you: notes the agent marked
fixed (check them with **✓ Works** / **✗ Still wrong**), questions, open notes and beats ready to approve; the
**To check** filter shows only beats with fixes to check. Each beat shows its Script · Voice · Picture status,
with a warning when an earlier stage isn't approved.
**✏️ Mark up** (`M`, Picture and Publish) pauses the player and lets you draw boxes, arrows and pen strokes on
the frame; the marked frame is saved with the note under `build/tutorials/<ep>/notes/`, shown as a thumbnail,
and `notes` prints its path and where the marks are (as fractions of the frame) for the agent. A beat can't be approved while it has **open** notes.
`python -m tools.tutorials notes ep04` lists them with the words being said and the action running at
that moment; after a fix, `notes ep04 --fixed n3="what changed" n4="…"` marks each for re-checking with its
own fix text (a bare id takes `--fix "…"`). A note at `0:00.0` was not stamped and usually means the whole beat.
**Copy open notes** copies them with the same context, headed by how to reply.
**Send to Agent** (next to **Copy open notes**) dispatches all open notes directly to a coding agent without
switching windows, tracks progress in the Jobs bar, and refreshes the page when fixes are ready:
- **Antigravity**: works automatically when `review` is started from an Antigravity session
  (`ANTIGRAVITY_LS_ADDRESS` and `ANTIGRAVITY_CSRF_TOKEN`), spawning one conversation per episode so
  multiple Review Studios can run in parallel.
- **Claude Code**: works automatically when `claude` is on `PATH` (or with `PIXELREF_AGENT_BACKEND=claude`),
  running `claude -p - --permission-mode acceptEdits` (override extra flags with `PIXELREF_CLAUDE_ARGS`).
- **Any other CLI agent** (Codex, Gemini CLI, Aider, or a custom script): set `PIXELREF_AGENT_CMD`, for example
  `PIXELREF_AGENT_CMD='codex exec - < {prompt_file}'` or `PIXELREF_AGENT_CMD='my-agent --ep {episode} --model {model}'`
  (receives the prompt on stdin when `{prompt_file}` is omitted). Set `PIXELREF_AGENT_BACKEND=none` to disable.
- **Model & Context**: Use the **Auto / Flash / Pro** selector next to **Send to Agent** (or set `PIXELREF_ANTIGRAVITY_MODEL`);
  `Auto` routes Script/Voice notes to `flash` and Picture/Publish notes to `pro`, and each dispatch includes a compact
  Episode Context Pack with the exact affected beat YAML so the agent doesn't spend turns searching.

Standing preferences that apply
to every beat live in [review_rules.md](review_rules.md): read it before scripting or recording, and add to it
when a note comes up a second time instead of writing the note again.
Rebuilding moves a beat from *changes* to *rebuilt*; re-voicing an approved beat sends its voice and
picture back to *pending*, since the recording no longer matches the audio.

The **Publish** tab edits the episode's YouTube text and saves it to the `youtube:` block of `episode.yaml`;
`youtube.md` is rewritten from the same text (and by every `render`/`edit`). The description is a template:
`{chapters}` (timestamps of the latest cut), `{shortcuts}` and `{pinned}` fill in by themselves. Anything left
out gets a default built from the episode: its summary, keycaps and the next episode in the series manifest.

```yaml
youtube:
  title: "The title you'll post"
  titles: ["Alternative title"]
  description: |
    Opening line.

    ⏱️ Chapters
    {chapters}
  shortcuts:
    - "`Ctrl + P` — what it does"
  pinned: "A question for the pinned comment."
  tags: [pixelRef, moodboard]
```
