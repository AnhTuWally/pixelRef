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
| 02 | Moving, Resizing, Rotating & Cropping Without Mistakes | — | — | Planned |
| 03 | Never Get Lost: Right-Click Search, Clean Canvas & Multiple Boards | — | — | Planned |
| 04 | Tidying a Messy Moodboard in Seconds | — | — | Planned |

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
