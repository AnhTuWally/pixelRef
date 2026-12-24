# pixelRef

An infinite-canvas reference board, like PureRef or BeeRef, built the way DCC
applications are built. Drop in images and GIFs, mark them up, link them
together and look at them through as many views as you like. Everything you
do with the mouse is also a Python command, and every feature is a plugin you
can replace or extend.

⚡ Developed with AI.

![The sample board in pixelRef](docs/images/overview.webp)

- **Collect** images, folders, GIFs and browser images by pasting or dragging.
  One `.pxref` file holds the board and its images. **Movies play too**, but
  only by file reference — they're always linked, never embedded.
- **Mark up** with text notes, rectangles, arrows, the pen, numbered steps,
  and blur or pixelate regions.
- **Connect** elements with links that follow them around, and jump to the
  other end of any link.
- **Find** anything by name, tag, type, note or metadata, with tags you add
  yourself.
- **Keep a library of your boards** (`Alt+B`): bins, tags, notes and smart
  searches that survive moving and renaming files, with automatic backups.
- **Process** any element with a stack of effects (grayscale, blur, edge
  detect…).
- **Look** through any number of views, tiled i3-style, with their own
  cameras, value checks and framing guides.
- **Make it interactive**: click actions and buttons turn a board into a quiz,
  a before/after or a guided tour.
- **Automate** with the Script Editor, recorded macros, your own keys and
  plugins.

## Install and run

**On Windows**, download one of these from the
[releases page](https://github.com/AnhTuWally/pixelRef/releases):

- **`pixelRef-v<version>-windows-x64-setup.exe`** installs pixelRef for your
  user (no administrator rights). `.pxRef` files then open with it when
  double-clicked, and it is in the Start menu, so you can search for it. To pin
  it, right-click it in Start → Pin to taskbar. Images, movies, 3D models and
  Markdown files get pixelRef under right-click → *Open with*; their default
  apps stay as they are.
- **`pixelRef-v<version>-windows-x64.zip`**: unzip it anywhere and run
  `pixelRef.exe`. The first launch offers the same setup, once. Until it is
  set up, a small link on the empty board offers it again, and you can hide
  that link.

Help → Windows Integration… changes or removes this setup later.

**On Linux** (64-bit Intel/AMD: Ubuntu 22.04, Debian 12, Rocky/RHEL 9 or newer, current Fedora
and Arch), download one of these from the same page:

- **`pixelRef-v<version>-linux-x64.AppImage`** is one file that runs by itself. Make it
  executable (`chmod +x`, or file properties → *Executable*), then open it.
- **`pixelRef-v<version>-linux-x64.tar.gz`**: unpack it anywhere, including a shared
  drive, and run `pixelRef/pixelRef`. `pixelRef/linux/install-desktop.sh` adds it to your
  applications menu and opens `.pxref` boards with it (`--remove` undoes that).

`sha256sum -c SHA256SUMS-linux`, beside the downloads, checks that they arrived intact.
On a very small system you may have to install the graphics and font libraries a desktop
already has; [docs/packaging.md](docs/packaging.md#linux-downloads) lists them.

**From source**, you need Python 3.11 or newer.

```bash
pip install -r requirements.txt          # PySide6
python -m pixelref                       # the desktop app
python -m pixelref board.pxref           # open a scene
python -m pixelref photo.png clip.mov    # put files on a board (see the user guide)
```

New scenes are saved to `Documents/pixelRef/boards` by default, and the *Files* tab
on the right panel bar switches between the boards open in the window.

Everything a board can hold opens this way: see
[Opening files with pixelRef](docs/user-guide.md#opening-files-with-pixelref).

To build a standalone executable instead, see [Standalone build](#standalone-build).
pixelRef tells you when a newer version exists: see [Updates](#updates).

## A quick tour

The tour uses the sample board that ships with pixelRef. Open it:

```bash
python -m pixelref examples/scenes/animals.pxref
```

Two keys are worth learning first. `Ctrl+K` (or right-click, then type)
searches every command, and `F1` lists every shortcut and lets you change it.
`Shift+F1` opens the Help browser: search every tool, command and attribute,
or point at something and press it to see what it does.

### 1. Move around

- **Zoom** with the wheel. **Pan** with a middle- or right-drag, or
  `Space`+drag.
- `F` frames the selection (or everything), `Shift+F` frames everything, and
  double-clicking an image zooms to it.
- The **minimap** in the corner shows the whole board. Click or drag it to
  jump around.
- **View markers** remember places on the board. The sample has three, shown
  as coloured dots. Press `Ctrl+1` or `Ctrl+2` to fly to them, or use the
  *Markers* menu in the view's header to add your own.

### 2. Bring images in

Paste (`Ctrl+V`) or drag in image files, whole folders, animated GIFs and
WebPs, or images straight from a web browser. Images are **embedded** in the
scene file by default, so a single `.pxref` is easy to share. To keep a large
file on disk instead, choose *Link…* in the Attribute Editor.

You can also drag in or *File → Insert Movies…* to add video files
(`.mp4`, `.mov`, `.mkv`, `.webm`…). **Movies are supported by file reference
only** — there is no embed option like for images. Paste a YouTube or Vimeo
link to add an online video: its poster and title go on the board, and a
double-click plays it there in the site's own player. To share or move a board
with linked movies, sequences, EXRs or 3D models, use *File → Save Package…*:
it writes the board plus a folder with a verified copy of every file it links.
Moved or renamed files are relinked by content with *File → Find Missing
Files…*, and folders named under *Path Roots* (or environment variables) are
saved as `${NAME}/…` so a board opens on other machines.

Coming from PureRef? *File → Open* (or Open Recent, or the command line) opens a
`.pur` board as a new scene, and dropping one on a populated canvas adds it to the
board. It's one way: pixelRef saves your work as a `.pxref` scene and never writes `.pur`
files (see [PureRef boards](docs/user-guide.md#pureref-boards)).

### 3. Select, transform and quick-edit

Click to select, drag a rubber band, and `Shift`/`Ctrl`-click to add. The
**gizmo** scales from the corners, stretches from the edges and rotates from
the knob on top (`Shift` snaps to 15°). The arrow keys nudge the selection.

A **quick editor** bar appears under the selection with the settings you
change most. For a text note, that's its colour, size, bold, italic and
alignment. The **Attribute Editor** on the right has everything else.

![A selected text note with the quick editor bar and the Attribute Editor](docs/images/quick_edit.webp)

In the sample, the cat GIF and its note are inside a group (`Group_1`).
Double-click a group to work inside it, and press `Esc` to leave it.

### 4. Annotate

Pick a tool from the Tools panel or press its key. A drawing tool stays active
until `Esc` or `V`.

| Key | Tool | Key | Tool |
| --- | --- | --- | --- |
| `T` | text note | `N` | numbered step marker |
| `R` | rectangle | `B` | blur region |
| `A` | arrow / line | `X` | pixelate region |
| `P` | pen (free drawing) | `W` | link |
| `E` | eraser | `I` | colour picker |
| `O` | ellipse / circle | | |

![Step markers, a pen drawing and a link on the sample board](docs/images/annotations.webp)

The panda's red circle and arrow are a pen **drawing**, grouped with the photo.
Every stroke you make until `Esc` goes into one drawing, which then moves as a
single object. The handwritten *Free* is another drawing. Step markers count
up as you place them. Drag while placing one to give it a pointer.

### 5. Hide what shouldn't be seen

A **blur** (`B`) or **pixelate** (`X`) region has no pixels of its own. It
shows whatever is beneath it, so it keeps working when you move the image
under it, and exports exactly as you see it. That makes it handy for names,
faces and screen details.

![A pixelate and a blur region over the leopard](docs/images/redact.webp)

### 6. Link things together

With the Link tool (`W`), drag from one element to another. Links follow
their elements as they move. Drop an end on an element's centre to attach to
the whole element, on an edge to pin to that spot, or anywhere inside to point
at a detail. Drag a selected link's line to add waypoints. The Attribute
Editor sets the path (straight, curved or elbow), caps, dashes and a label.
`Ctrl+L` links the selected elements in order.

To find the other end, double-click a link, or click the chip that appears on
the view's edge for an off-screen linked element. `Alt+Left` / `Alt+Right` go
back and forward through your jumps.

![A selected link showing its waypoints and the element it points to](docs/images/links.webp)

### 7. Add effects

Any element can have a **stack of effects**: grayscale, invert,
brightness/contrast, threshold, posterize, blur and edge detect. Plugins can
add more. Add them from the Attribute Editor's *Effects* section, then drag a
setting's field left or right while you watch the canvas. In the sample,
*Edge Detect* turns one dog photo into a red line sketch, and *Blur* softens
the brown poodle. `Shift+G` toggles grayscale on the selected images.

![The edge detect effect and its settings in the Attribute Editor](docs/images/effects.webp)

Heavy effects run in the background and are cached in memory, on disk and in
the scene file. The board opens just as fast on another computer.

### 8. Play animations

Animated GIFs and WebPs play on the board. Select one (the dancing cat) to get
playback controls in its quick editor bar. `K` plays and pauses, and `,` / `.`
step one frame back or forward. A paused frame is saved with the scene.

### 9. Arrange and organise

| Key | Does |
| --- | --- |
| `Ctrl+P` | pack the selection (or everything) tightly |
| `Ctrl+Alt+H` / `V` / `G` | lay out in a row / column / grid |
| `]` / `[` | bring to front / send to back |
| `G` / `Ctrl+Shift+G` | group / ungroup |
| `C` | crop the selected image |
| `Shift+H` / `Ctrl+R` | flip / rotate 90° |
| `Alt+'` | snap dragging to the background grid |

*Arrange* also aligns, normalizes sizes, **matches** the size of the item
picked last, and **distributes** items evenly. The
**Contact Sheet** view lists every image as a grid of thumbnails, and
*Extract Color Palette* (*Image* menu) turns an image's dominant colours into
swatches linked to it.

The **Outliner** shows the whole hierarchy. Drag in it to reparent, use the
eye and lock columns, filter by name, or use the *Types* menu to show, hide,
isolate or lock every element of one type.

### 10. Tag and find items

Add **tags** in the Attribute Editor's *Tags* section, for one item or a whole
selection. Press `Ctrl+F` to open **Find**, which searches names, tags, types,
notes and metadata as you type. `Enter` glides to a match and `Shift+Enter`
selects every match. Queries support `#tag`, `type:`, `name:`, `note:`,
`key:value` and `-term`.

### 11. Find any command

Right-click the canvas and start typing, or press `Ctrl+K`. Every action of
every plugin can be found here, along with its shortcut.

![Command search filtering on "grid"](docs/images/command_search.webp)

### 12. Views and workspaces

Split a view with the buttons in its header, or by dragging one of its corners
into it. Each view has its own camera and **display preset**: *All*,
*Value check* (greyscale), *Images only*, *Annotations only* or *Clean*. Views
can be linked so that they pan and zoom together.

Views are tiles in an i3-style window manager with **workspaces**. Switch
between them with the buttons at the bottom left. The sample's *Review*
workspace shows a colour view, a value-check view and a view with a 16:9
framing guide:

![The Review workspace: colour, value check and a framing guide](docs/images/review.webp)

`Ctrl+W` is the window-mode leader key: `Ctrl+W` then `S` or `V` splits, `H`
`J` `K` `L` move the focus, and `1`–`9` switch workspace. Tap `Space` to
maximise the view under the mouse. Workspaces are saved with the scene.

### 13. Script it

Open the **Script Editor** with ``Ctrl+` ``. With *Echo all commands* turned
on, everything you do in the UI is printed as the `pxcmd` call behind it.
Copy those lines into a script, and you have automated what you just did.

![The Script Editor showing echoed UI commands and a few queries](docs/images/script_editor.webp)

```python
from pixelref import pxcmd, pxnode

img = pxcmd.import_image("refs/castle.jpg", translate=[0, 0])
note = pxcmd.create_node("annotation_text", parent=img, text="Fix this edge")
pxcmd.effects.add("edge_detect", img, style="lines", strength=3)
pxcmd.select(pxcmd.ls(type="image"))
with pxcmd.undo_chunk("Grid layout"):     # one undo step
    pxcmd.arrange(mode="grid")
pxnode.node(img).opacity = 0.5           # the same API, object-style
pxcmd.help("arrange")                    # every command is documented
```

Each run in the Script Editor is one undo step. Scripts can also run without a
window:

```bash
python -m pixelref --batch script.py [scene.pxref] [--save out.pxref]
```

### 14. Make it yours

- **Record a macro.** Click the red record button in the bottom bar (or press
  `Ctrl+Alt+R`), work as usual, then save. The macro becomes a script in the
  *Scripts* menu, and you can give it a key.
- **Change any key** in `F1`, or right-click a tool button and choose
  *Set Shortcut…*. Rearrange the Tools panel with *Customize Palette…*.
- **Drop a `.py` file** into the scripts folder (*Scripts → Open Scripts
  Folder*) to turn it into a command.
- **Install plugins** into `Documents/pixelRef/plugins` (or add their folder in
  *Window → Plugins… → Sources*), then review and approve them there.
  Plugins run with your permissions: only install ones from people you
  trust ([Staying safe](docs/security.md)). Plugins that need Python packages
  install them from the same window.

### 15. Save and export

- `Ctrl+S` saves a `.pxref` file with a thumbnail. Recent files show up on the
  start panel of an empty board. Autosave writes a recovery copy every minute.
- `Ctrl+E` renders the selection (or the whole board) to PNG or JPEG.
  `Ctrl+Shift+E` copies the original image files into a folder.
  PNG exports embed the exported part of the board, so dropping the PNG back
  onto a board rebuilds the editable objects (`Shift`+drop imports the flat
  picture). *File → Preferences → Embed Editable Scene in PNG Exports* turns this off.
- `F10` is Focus mode: only the board on screen, without the window's frame.
  `F11` takes off only the frame and keeps the bars.
- `Ctrl+T` keeps the window on top, and `Ctrl+G` turns
  on ghost mode: a translucent window you can trace over other applications.
  `Ctrl+Shift+T` adds click-through, so the mouse reaches the application
  below.

## Tutorial: contact sheets from a template

A **template** is a render area whose images and texts change from sheet to
sheet. You design one real sheet by hand, mark which parts change, and then
fill it from a form, a spreadsheet, a folder or a JSON file. This tutorial
uses the example in [`examples/templates/`](examples/templates/): a character
board with two layouts of the same sheet, and the turnarounds of two
characters, Trinity and Morpheus.

```
examples/templates/
├── contact_sheet.pxref        the template board (two templates)
├── characters/
│   ├── trinity/               front, side, back, front_full, neutral, angry, surprised .png
│   └── morpheus/              (the same views)
├── trinity.json               one sheet's inputs
├── morpheus.json
├── cast.json                  both sheets in one file, with per-template values
├── renders/                   what the commands below write
└── exr/
    ├── plate_review.pxref     a template with a grid of three captioned plates
    ├── plates/                Cannon, Desk, MtTamWest .exr (OpenEXR test images, LICENSE-openexr-images)
    ├── shot_010.json          the plates, with a colour space and an exposure per plate
    └── renders/               shot_010.png (built-in view), aces/shot_010.png (OCIO ACES)
```

### 1. Look at the template

```bash
python -m pixelref examples/templates/contact_sheet.pxref
```

![The template board: two render areas with their fields outlined](docs/images/templates_board.webp)

The board has two render areas, `contact_sheet_h` (800×600) and
`contact_sheet_v` (600×800). Purple outlines mark the **fields**: ▣ is an
image slot, `T` is a text. **Show Template Fields** in the View menu turns
the outlines off. Both templates use the same field names, `asset_name`,
`artist_name`, `front`, `side`, `back` and `expression_1` to `expression_3`.
That matters in step 5.

To make your own, build a sheet with real images and text inside a render area,
select the area and choose **Make Template…**. Tick what changes per sheet and
give each part a plain name. Two or more images of the same size are offered
as a **grid** (tick *Repeat as a grid*): one field that takes any number of
images. To get the offer, make them the same size first with *Arrange › Match
Size to Last Picked*. The images you used stay in the template as **samples**.
On a template, the same command reads **Edit Template…**, and **Clear
Template** makes it a plain render area again.

### 2. Fill it in the app

Select a template and click **Fill…** in its inspector section. The form has a
text box per text and a drop well per image. The board updates live. **Save
Inputs…** writes what you entered to a JSON file, and **Batch…** opens a table
of many sheets: paste rows from a spreadsheet, or use *Fill from Folder* to
make a sheet from each subfolder.

### 3. Write an inputs file

The form's JSON is short enough to write by hand. `trinity.json`:

```json
{
  "asset_name": "Trinity",
  "front": "characters/trinity/front.png",
  "side": "characters/trinity/side.png",
  "back": "characters/trinity/back.png",
  "expression_2": "characters/trinity/neutral.png",
  "expression_1": "characters/trinity/angry.png",
  "expression_3": "characters/trinity/surprised.png"
}
```

Image paths are relative to the JSON file. Fields you leave out keep their
sample, which is why `artist_name` still reads *Gemini 2*.

### 4. Render from the command line

```bash
python -m pixelref render examples/templates/contact_sheet.pxref \
    --inputs examples/templates/trinity.json \
    --inputs examples/templates/morpheus.json \
    --out examples/templates/renders
```

```
[1/2] trinity
[2/2] morpheus
…/renders/trinity - contact_sheet_h.png
…/renders/trinity - contact_sheet_v.png
…/renders/morpheus - contact_sheet_h.png
…/renders/morpheus - contact_sheet_v.png
```

No window opens and the board file isn't changed. Every sheet is checked
before anything is written. A typo stops the run and says where it is, for
example `trinity: Unknown field 'frnt' (the templates have: artist_name, asset_name, back, …)`. Add
`--check` to only check, or `--template contact_sheet_v` to render one layout.

### 5. One file for the whole cast, and values for one template

A field name fills **every** template that has it. To send something to just
one template, put the template's name in front. `cast.json` gives the tall
layout a full-body front view, with `contain` so the whole figure shows, and
leaves the wide layout with the bust:

```json
{
  "defaults": { "fit": "cover" },
  "sheets": [
    {
      "file": "trinity",
      "asset_name": "Trinity",
      "front": "characters/trinity/front.png",
      "…": "…",
      "templates": {
        "contact_sheet_v": {
          "front": { "image": "characters/trinity/front_full.png", "fit": "contain" }
        }
      }
    },
    { "file": "morpheus", "…": "…" }
  ]
}
```

```bash
python -m pixelref render examples/templates/contact_sheet.pxref \
    --sheets examples/templates/cast.json --out examples/templates/renders
```

![Trinity and Morpheus rendered into both layouts](docs/images/templates_renders.webp)

`"contact_sheet_v.front": …` is the same as the `templates` section, and it
works as a spreadsheet column header too. A template's own value always wins
over the shared one. Image settings (`fit`, `anchor`, `focus`, `upscale`) come
from the most specific place that gives one: the slot, then the shared
`defaults`, then the shared item, then the template's `defaults`, then the
template's own item. A slot whose fit is locked in the template keeps it.

### 6. EXRs and colour

An EXR goes in a slot like any other image. An image's input can also say how
to show it: `colorspace` (the OCIO input colour space), `exposure` (stops),
`gamma`, `layer` (an AOV, `""` for the beauty) and `channel` (`rgb`, `r`, `g`,
`b`, `a` or `luma`). They follow the same order as `fit`, so `defaults` can set
them for every image. `exr/shot_010.json`:

```json
{
  "shot": "SHOT_010",
  "defaults": { "colorspace": "Linear Rec.709 (sRGB)" },
  "plates": [
    { "image": "plates/Cannon.exr", "name": "Cannon" },
    { "image": "plates/Desk.exr", "name": "Desk  ·  exposure −4", "exposure": -4 },
    { "image": "plates/MtTamWest.exr", "name": "Mt Tam West  ·  exposure +0.5", "exposure": 0.5 }
  ]
}
```

EXRs render through the board's colour view: the board's saved colour settings,
else your preferences, else `$OCIO`. For a run that doesn't depend on whose
machine it is, say it on the command line. These options change nothing you
keep:

```bash
# No colour management: linear → sRGB
python -m pixelref render examples/templates/exr/plate_review.pxref \
    --inputs examples/templates/exr/shot_010.json --builtin-color \
    --out examples/templates/exr/renders

# Through OCIO (pip install opencolorio, or Image → Install OCIO Support…)
python -m pixelref render examples/templates/exr/plate_review.pxref \
    --inputs examples/templates/exr/shot_010.json \
    --ocio ocio://default --display "sRGB - Display" \
    --view "ACES 2.0 - SDR 100 nits (Rec.709)" \
    --out examples/templates/exr/renders/aces
```

![The same plates through the built-in view and through ACES](docs/images/templates_exr.webp)

`--look` and `--input-colorspace` (the default for images without their own)
work the same way. A colour space, display, view or look the config doesn't
have stops the run before anything renders, and the error lists the ones it
has. A slot keeps the EXR settings the designer gave its image: inputs that set
one win, and the rest come from the slot. Renders are display-referred PNG,
JPEG or TIFF.

### 7. A render remembers its inputs

Every PNG a template renders carries the inputs that made it, with image paths
relative to the PNG. Give the PNG back as inputs to make it again, from the
command line or with **Load Inputs…** in the Fill form:

```bash
python -m pixelref render examples/templates/contact_sheet.pxref \
    --inputs "examples/templates/renders/morpheus - contact_sheet_v.png" --out again
```

The new renders match the old ones pixel for pixel, with the per-template value
and the defaults included. The Batch table loads renders too, one sheet each.
Editors that re-save the picture drop the inputs, as they should.

## Updates

About once a day pixelRef reads GitHub's public release list in the
background and shows **Update available** in the status bar when there is a
newer version. It only tells you: it never downloads or installs anything, and
sends nothing about you or your boards. *Check for Updates…* (canvas menu)
checks now, and *Update Settings…* (`Ctrl+K`) picks the Stable or Beta channel
or turns checks off. Automatic install with signed, verified updates is built
but switched off until the first signed release; see
[docs/update-architecture.md](docs/update-architecture.md).

> **Work in progress:** the automatic-update system is paused part-way. Update
> *notification* and portable mode work today; in-app install is disabled and
> has been rehearsed on Windows with test builds but has not yet run on GitHub Actions or with a real release key. Status, remaining steps
> and gotchas are in [UPDATE_HANDOFF.md](UPDATE_HANDOFF.md).

To keep everything beside the program (a USB stick, a shared folder), put a
`portable.toml` next to `pixelRef.exe` (on Linux, next to `pixelRef` from the
`.tar.gz`; an AppImage can't be portable): settings, plugins, caches and boards
then live in `user-data/`. See
[Fully portable mode](docs/packaging.md#fully-portable-mode).

## Documentation

| Read | For |
| --- | --- |
| [User guide](docs/user-guide.md) | every feature in detail |
| [Help and documentation](docs/documentation.md) | the in-app Help browser, `python -m pixelref docs` and the opt-in MCP server for AI agents |
| [Reference for people and AI agents](docs/reference.md) | the whole application on one page: features, keys, data model, API and recipes for scripts, macros, plugins and effects |
| [Keyboard shortcuts, scripts and macros](docs/keymap.md) | `keymap.toml`, the scripts folder, recording macros |
| [Scripting](docs/scripting.md) | `pxcmd`, `pxnode`, the Script Editor, callbacks, batch mode |
| [Command reference](docs/commands.md) | every command, generated from the code |
| [Views and the window manager](docs/window-manager.md) | workspaces, splits, panels, display presets, linked views |
| [Effects](docs/effects.md) | using effects, caching, writing new effect types |
| [Writing plugins](docs/plugins.md) | the plugin API: node types, tools, views, panels, extension points, manifests and signing |
| [Staying safe with plugins and scripts](docs/security.md) | what plugins and scripts can do, approving and trusting them, what pixelRef checks |
| [Architecture](docs/architecture.md) | how the kernel and plugins fit together |
| [File format](docs/file-format.md) | the `.pxref` scene file |
| [Packaging](docs/packaging.md) | the standalone build, managed Python packages and fully portable mode |
| [Updates](docs/update-architecture.md) | how update discovery works; see also [security](docs/update-security.md) and the [release process](docs/update-release-process.md) |

## Extending pixelRef

Every feature is a plugin in `pixelref/builtins/`, and your plugins use
exactly the same API. A plugin is a folder with a `plugin.toml` and an
`__init__.py` whose `activate(ctx)` registers the headless parts (node types,
commands) and whose `activate_ui(ui)` registers the Qt parts (drawing, tools,
keys, menus, panels).

```bash
python -m pixelref --trust-plugin-path examples/plugins    # load the example ellipse plugin (trusted for this run)
```

Start with [docs/plugins.md](docs/plugins.md) and the commented
[ellipse example](examples/plugins/ellipse/__init__.py). New effect types are
covered in [docs/effects.md](docs/effects.md#adding-effects-in-a-plugin).
[docs/reference.md](docs/reference.md) has short recipes for each kind of
extension.

## Project layout

```text
pixelref/
  core/          the headless kernel: scene graph, node types, attributes, commands,
                 undo, selection, plugin runtime, .pxref file format
  plugin_api/    everything a plugin may import (headless half + plugin_api.ui)
  ui/            the Qt kernel: App, actions/keymap/menus, canvas document & views,
                 tool manager, input pipeline, window manager
  builtins/      the built-in plugins that provide every feature (tools, panels, file I/O…)
  pxcmd.py       pixelref.pxcmd: the command API
  pxnode.py      pixelref.pxnode: an object-oriented layer over pxcmd
  batch.py       headless batch mode
examples/plugins/ellipse   a complete example plugin
examples/scenes/           the sample board (animals.pxref)
docs/            the documentation listed above; images/ holds the README screenshots
assets/          the logo master artwork
tools/           generators for the command reference, the screenshots and the logo
packaging/       the standalone executable build (PyInstaller) and its smoke test
tests/           headless end-to-end tests
```

## Contributing and tests

Run the tests before sending a change. They are headless and don't need
pytest (pytest works too):

```bash
python tests/run_tests.py              # everything (or: python -m pytest tests)
python tests/run_tests.py -j 0         # everything, one process per CPU (Linux / macOS)
python tests/run_tests.py test_kernel  # one module (or any name fragment)
```

Generated files:

- `python tools/gen_command_reference.py` regenerates
  [docs/commands.md](docs/commands.md). Run it after adding or changing
  commands.
- `python tools/gen_screenshots.py` regenerates the screenshots in
  `docs/images/` from the sample board.
- `python tools/build_logo.py` rebuilds the app icons in `pixelref/resources/`
  from `assets/pixelRef_logo.jpg`.

## Standalone build

```bash
pip install -r packaging/requirements-build.txt
python packaging/build_exe.py     # dist/pixelRef/ (pixelRef.exe + pixelref-cli.exe), then a smoke test
```

The smoke test runs the built executables. It checks plugins, the bundled pip,
a package install into the managed folder and offscreen UI rendering. With
[Inno Setup 6](https://jrsoftware.org/isinfo.php) installed it also builds the
per-user Windows installer. See [docs/packaging.md](docs/packaging.md).

## License

pixelRef is released under the [MIT License](LICENSE).

The PureRef 1.x `.pur` reader (`pixelref/builtins/pureref/purformat.py`) is a
port of [PureRef-format](https://github.com/FyorDev/PureRef-format) by Fyor,
also under the MIT License; its copyright and licence notice are kept in that
file.
