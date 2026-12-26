# Review rules for tutorial episodes

Standing preferences from past reviews. Read this before writing a script, recording a beat, or
answering review notes. A rule here applies to every beat of every episode, so the reviewer
should not have to write it as a note again. When the same note comes up twice, add it here.

## Picture rules

1. **Do every action live.** The cursor travels to the control, clicks with a ripple, and the
   result changes on screen. Never cut to an already-changed state (colours, checkboxes,
   links, tags, collapse buttons, menus).
2. **Prefer the quick menu (Quick Edit bar)** over the side panel or Attribute Editor for colour
   and toggles. Use the Attribute Editor only when the narration names it (for example tags).
3. **Land the cursor on the real hit box:** the checkbox indicator, the swatch, the button. Not
   the label or the widget's centre.
4. **Popovers open anchored to their control**, such as the colour picker next to the Quick Edit
   swatch, never at an old cursor position.
5. **Change on the spoken word.** A visual change starts when the narration names it, not
   before. Highlights appear only when the thing they point at appears.
6. **Camera:** start a beat on an overview and stay there until the narration moves on. Zoom in
   only when the detail is spoken. Zoom into small text (client notes, pills) so it is readable.
7. **Keycaps show exactly the keys pressed or held.** "Hold Shift" shows `Shift`, not `Shift + L`.
8. **No clipped text.** Fields, pills and boxes fit their text and stay inside their backdrop.
9. **Pace:** give the viewer time to follow each step. If two changes happen in one sentence,
   do them one after the other.
10. **No missing steps.** If a beat uses something (a link, a tag, a checklist), an earlier beat
    shows it being made.

## Script rules

- Each `>` visual cue says **how**, not only what: which control (quick menu, shortcut, menu
  path), the cursor action and the camera. For example:
  `> [cursor sweeps the 4 columns; drag XMAS-04 into Painting Workshop; Quick Edit swatch → Winter Blue (click)]`
- Every feature the narration teaches must be something a viewer can do in the current app.
  Check the shortcut or menu before writing it.
- Script and Voice are approved before any Picture recording.

## Answering review notes (agent)

- When the reviewer says the notes are ready, run `python -m tools.tutorials notes <ep>`
  yourself. Don't wait for the notes to be pasted.
- **Reply per note**, with what changed and where to check:
  `notes <ep> --fixed n22="Anchored picker to the Quick Edit swatch; check b05 4.2s, b07 12.4s"`.
  Never give one summary for a whole round.
- **A question gets an answer, not a fix.** Reply with the answer, for example
  `--fixed n4="Answer: Ctrl while drawing a line snaps it to the vanishing point; the script now says so"`.
- **If a note has a sketch, open the image first.** The reviewer drew a box, arrow or scribble on that
  frame; `marks:` gives the same places as fractions of the frame (x left→right, y top→bottom). Fix
  what is marked, and say in the reply what is there now.
- **If a note is vague, ask** in the terminal before changing anything, and suggest a clearer wording.
- **Before marking a note fixed,** look at the new render at the note's time and check it worked.
  If it is only partly fixed, say so.
- **If a note names a bug in a shared component** (picker position, cursor alignment), fix it once
  and check every beat that uses it.
- Notes are typed **fix** (something is wrong), **change** (works, do it differently) or **question**.
  A note marked **whole beat** is about the entire beat; an old note at `0:00.0` usually means the same.

## Reviewer habits

- If a fixed note is still wrong, press **✗ Still wrong** rather than filing a new note, so the history stays
  in one place. When a new note looks like an old one, the studio offers **Reopen nN instead**.
- Stamp the note at the moment, or press **Whole beat**.
- When the problem is *where* something is (a popover, a cursor, clipped text, something out of bounds,
  "it should look like this"), press **✏️ Mark up** (`M`) and draw on the frame before typing.
- Pick **Question** for questions: the agent answers instead of changing things.
- When a note applies everywhere, press **📌 Rule** on it to add it below.

## Added from reviews

- Pronounce **GIF** / **GIFs** as "jif" / "jifs" consistently across all beats (enforced in `docs/tutorials/pronunciation.yaml`). *(from ep11 n1, n2)*
