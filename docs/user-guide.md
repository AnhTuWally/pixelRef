# User guide

A tour of what you can do on the board. Press `F1` (or `?`) in the app for
every shortcut, and to change them. `Ctrl+K`, or right-click and type,
searches every command.

- [Canvas and navigation](#canvas-and-navigation)
- [Images and storage](#images-and-storage)
- [Annotations](#annotations)
- [Links](#links)
- [Groups, the Outliner and the Attribute Editor](#groups-the-outliner-and-the-attribute-editor)
- [Finding items](#finding-items)
- [Backdrops](#backdrops)
- [Effects](#effects)
- [Views and window management](#views-and-window-management)
- [Animated images](#animated-images)
- [Contact sheet](#contact-sheet)
- [Crop and image tools](#crop-and-image-tools)
- [Arrange](#arrange)
- [Export](#export)
- [Files, autosave and recovery](#files-autosave-and-recovery)
- [Snapshots and the edit trail](#snapshots-and-the-edit-trail)
- [Board Library](#board-library)
- [Working together on a shared board](#working-together-on-a-shared-board)
- [Window modes](#window-modes)
- [Scripting](#scripting)
- [Keyboard shortcuts and macros](#keyboard-shortcuts-and-macros)
- [Plugins](#plugins)

## Canvas and navigation

- **Move around:** wheel zoom, middle- or right-drag to pan, `Space`+drag to
  pan. `F` frames the selection (or everything when nothing is selected),
  `Shift+F` frames all, and double-clicking an image zooms to it. Tap `Space`
  to maximise the view.
- **Zoom controls** in the bar: click the percentage for 100% (`Ctrl+0`), its
  arrow for presets, then − / + / Fit.
- **Progressive zoom rendering** (*View → Progressive Zoom Rendering*, on by
  default): on a busy board the canvas keeps zooming smoothly by showing a
  blurry picture of the board while the zoom changes, then sharpens it once you
  stop (a fraction of a second). Turn it off if you prefer the picture to stay
  sharp at every step; zooming then stalls on large boards. The choice is
  remembered. Scripts: `pxcmd.navigation.progressive_zoom(on=None)`.
- **Right-click menu:** a right click opens it as rings around the pointer. Move
  outward: the first ring has the categories, always in the same directions,
  and pointing at one opens its entries as the next ring. An open ring stays
  while you move across the wheel to its other side; stop on another category
  (or in the middle) to change to it. (Dragging with
  the right button pans, however long you held it first.) Type to search every command (`Ctrl+K`
  opens the menu for that): the matches take over the rings, best first from
  the top, `Enter` runs the marked one and `Esc` brings the categories back. *View → Radial Right-click Menu*
  switches to the plain list. Scripts: `pxcmd.navigation.radial_menu(on=None)`.
- **Glass:** menus, floating panels and messages are glass over your board.
  *File → Preferences → Glass Look…* sets how clear it is (*Solid* to *Clear*)
  and its two colours, from six pairs or your own. Scripts:
  `pxcmd.glass_look.strength(70)`, `pxcmd.glass_look.preset("Ember")`.
- **Select:** drag a rubber band on empty canvas; `Shift` or `Ctrl` adds to
  the selection.
- **Transform gizmo** for one or many items: corner handles scale (`Shift`
  free, `Alt` from the centre), edge handles stretch, and the top knob or just
  outside a corner rotates (`Shift` snaps to 15°). `Ctrl+Wheel` scales, and
  the arrow keys nudge (`Shift` ×10).
- **Background:** with nothing selected, the Attribute Editor shows the canvas
  settings: colour (picker or presets), pattern (grid lines, dots, crosses,
  checkerboard, plain), grid size and pattern colour. They are also under
  *View → Background*, and `Ctrl+'` toggles the pattern. The background is
  saved in the scene, and new scenes start with your last choice.
- **Snap to grid:** `Alt+'`, or the *Snap to grid* toggle (magnet icon) in the
  Canvas settings, turns snapping on or off. Dragged items then land
  with their nearest edges on the background grid, and scale handles snap to
  grid lines. Snapping follows the lines you see: the *Grid size*, or the
  coarser lines drawn when you zoom far out. Hold `Ctrl` while dragging to
  flip snapping for that drag.
- **Magnet:** on from the start. Dragged items snap to the items near them
  (`Alt+;`, *View → Magnet*, or the *Magnet* row in the Canvas settings turns
  it off and on):
  - **beside** another item, at one of your gaps (*0, 10, 20* px by default;
    type your own in the row), or **lined up** with its edges or centre;
  - as you come near, faint bands outside the other item's edge show the gaps.
    The item leans in, then clicks into place: the gap that holds it lights
    up with its size;
  - it stays put until you pull it clearly away, and pushing on hops to the
    next gap, one click at a time;
  - hold `Ctrl` to move freely (with the magnet or the grid on, `Ctrl` turns
    both off), and let go to catch again;
  - *Strength* (gentle, normal, strong) sets how far the pull reaches;
    *View → Reduce Magnet Motion* snaps at once with no spring.
  Where both are on, the magnet beats the grid on the axis it holds.
- **Undo / redo** covers every change to the document. Camera moves (pan, zoom,
  framing) are not undoable.

## Images and storage

- **Bring images in:** paste (`Ctrl+V`) or drag in image files, whole
  folders, GIFs, clipboard bitmaps, images dragged from a browser (downloaded
  automatically) and text.
- **Embedded by default.** Images are stored in the scene file, so one `.pxref`
  holds everything. Per image you can link to a file on disk instead
  (Attribute Editor → *Link…*), or use *Save as file* to write an embedded image
  out and link to it. Linked paths are stored relative to the scene.
- **Always linked:** EXRs and numbered files (`shot.0001.png`, `frame12.jpg`,
  render frames) are linked even when new images are embedded, so boards stay
  small. *Embed in Scene* still packs one in on purpose.
- *File → Preferences → Embed New Images in Scene* switches the default for new images, and
  *File → Embed All Linked Images* packs a scene into one self-contained file.
- **Copy, cut, paste and duplicate** work between scenes.

### Moving boards with linked files

Linked files (images, EXRs, movies, sequences, 3D models and their textures)
are saved relative to the board when they are in its folder, as
`${NAME}/…` under a *path root*, else as full paths. Each one is also saved
with a fingerprint (its size and a hash of its start and end), so pixelRef
can recognise the file again wherever it is, whatever its name.

- **File → Save Package…** writes a copy of the board plus a `<name>.files`
  folder with every file it links (3D `.mtl` / `.bin` / textures and every
  sequence frame included). It first lists what will be copied, the total
  size and anything missing. Copies are checked against the originals, files
  already in the package are not copied again, and the open board is not
  changed. Send or move the whole folder: it opens anywhere. The files folder
  may be renamed or kept elsewhere (see *Find Missing Files*).
- **File → Verify Package** checks that every file of the board's package is
  there and intact (*124 of 124 present and intact*, or which file is
  missing, truncated or changed).
- **File → Find Missing Files…** asks for a folder and relinks what's missing
  from it: a package folder of this board is simply remembered; otherwise
  files are matched by content, so renamed or reorganised files are found
  too. A file with the right name but different content is listed, never
  used. Boards saved before fingerprints existed are matched by file name,
  only when exactly one candidate exists. It is one undo step, and what it
  finds is remembered on this computer, so other boards using the same files
  open fine too. A status hint names this command when a board opens with
  missing files.
- **File → Preferences → Path Roots…** names folders (`PROJ` →
  `P:/projects/robot`): files under them are saved as `${PROJ}/…`, so a board
  opens on any computer that defines the same root, here or as an
  environment variable (`${PRISM_JOB}/…` works without setting anything up).
- **Path variables** (Attribute Editor with nothing selected, *Canvas*
  panel) are the board's own variables, one `NAME = folder` per line, saved
  with the board:

  ```
  STUDIO_DRIVE = W:\
  LINUX_PATH = /mnt/drive
  ```

  `${STUDIO_DRIVE}/…` in a linked path means that folder, and files under one
  are saved that way. A linked file that is not where its path says is looked
  for under every folder listed, so naming the same drive as each system calls
  it lets one board open on all of them. A path root or environment variable
  with the same name on a computer wins over the board's value.
- A linked file edited in place still shows; the Attribute Editor's
  *Storage* row says *(changed)* until the board is saved again.

## Movies

- **Bring videos in:** *File → Insert Movies… (linked, not embedded)*, or
  drag in video files (`.mp4`, `.mov`, `.m4v`, `.avi`, `.mkv`, `.webm`,
  `.wmv`).
- **Always linked, never embedded.** Unlike images, a movie is only ever a
  reference to its file on disk — there is no option to embed it in the
  scene, and no *Embed All Linked Images*-style command that packs it in
  either. If the video file moves, is renamed, or isn't there when you open
  the board (e.g. on another machine), the node shows a "Missing"
  placeholder, just like a missing linked image. To move a board with
  movies on it, use *File → Save Package…*, and *File → Find Missing
  Files…* to relink moved or renamed videos (see
  [Moving boards with linked files](#moving-boards-with-linked-files)).
- Playback controls are the same as for [animated images](#animated-images):
  `K` plays and pauses, `,` / `.` step, `Ctrl+,` / `Ctrl+.` jump to the start
  or end, with transport buttons and a **filmstrip** in the quick editor bar.
- Whether a particular video file plays depends on the codecs available on
  your system through Qt Multimedia; an unsupported file shows "Can't play"
  instead of a frame, rather than failing to add the node.
- The Attribute Editor's *Playback* section has the same filmstrip under the
  frame slider: a row of thumbnails sampled across the clip (decoded in the
  background). Click or drag across either filmstrip to scrub straight to a
  point in the video.
- Pasting or dropping a web link straight to a video file (one ending in
  `.mp4`, `.webm`…) adds a movie that **streams** from that link: nothing is
  downloaded, so it needs the connection, and the link, to stay working.
  YouTube and Vimeo links become [online videos](#online-videos) instead.

## Online videos

- **Bring them in:** paste or drop a YouTube or Vimeo link (from the
  address bar, or a link dragged from a page), or use *File → Add Online
  Video…*. Watch pages, `youtu.be` links, Shorts, embeds and live links all
  work, and a start time in the link (`?t=1m30s`) is kept.
- The video shows as its **poster** with its title: pixelRef asks the site
  for both when the link is added and embeds the poster in the board, so it
  still shows offline and in exports. Nothing else is downloaded.
- **Double-click** it to play it on the board, in the site's own player,
  with its own controls: volume, captions and quality (the gear) are there.
  It follows the camera as you pan and zoom. `Esc` (or *Stop Online Video*
  in the command palette) stops it and the poster is back. Only one plays at
  a time: playing another stops the first.
- While it plays, a **timeline** sits above it:
  - play / pause, `◂` `▸` to step back or forward about one frame (this
    pauses), the time, and speed (1×, ¼×, ½×);
  - the track: click or drag to seek (the video waits while you drag, and
    plays on when you let go if it was playing). The green mark is the start time and
    the yellow diamonds are bookmarks: click one to go exactly there, or
    right-click it to remove it or make it the start;
  - `◂◆` / `◆▸` jump to the previous or next bookmark;
  - **◆ Mark** bookmarks the current time, and **Start** makes the video
    start there from now on. Both are saved with the board, can be undone,
    and keep the video playing. The poster shows the start time and how
    many bookmarks there are;
  - **Grab** adds the frame on screen to the board as an image, beside the
    video (later grabs stack below). It is named after the video and time,
    and its metadata has a link that opens the video at that moment.
- About grabbing: the image has the player's size on screen, so zoom in
  first for a bigger one. The sites cover the picture with their title and
  controls when paused, for a few seconds after playing, seeking or a pause
  to load, and while the mouse is over the video. So Grab is instant only
  once the video has played on for a few seconds with the mouse off it.
  Otherwise (and always when paused) it plays the five seconds up to the
  frame, muted, and catches it as it comes; the timeline waits meanwhile.
  Keep the mouse off the video.
- They are also commands (in the palette, and for shortcuts): *Pause / Resume Online Video*,
  *Bookmark Video Time*, *Start Video Here*, *Grab Video Frame*, *Next / Previous
  Video Bookmark*.
- It plays only while it shows upright: rotating or flipping the view (or
  the item) stops it, since a web page can't be turned.
- Some owners turn off playing their videos on other sites. Those show a
  small arrow on the play button, and double-clicking opens them in your
  web browser. *Open Video in Browser* and *Copy Video Link* are in the
  item's right-click menu for any online video.
- Stepping is approximate: the sites don't tell the frame rate, so a step
  is 1/30 s. For exact frames, download the video yourself and drag the
  file in as a [movie](#movies).
- A link straight to a video *file* (ending in `.mp4`, `.webm`…) becomes a
  movie that streams from the web instead (see [Movies](#movies)).

## Image sequences

A sequence node plays numbered image files (`shot.1001.exr` …
`shot.1096.exr`, or PNG, JPG, TIFF, any image pixelRef reads) like a movie.

- **Bring sequences in:** drag in a folder of frames, or select several frames
  and drag them in: they become one sequence (stills dropped with them are
  added as images). *File → Insert Image Sequence…* takes any one frame and
  finds the rest. A single frame dropped alone is just an image. Turn
  detection off with *File → Preferences → Dropped Frames Become Sequences*.
- **Always linked**, like movies. The node stores the file *pattern* with a `#`
  per digit (`shot.####.exr`), relative to the scene, and the frame range it
  plays (`first`, `last`). `%04d`, `@@@@` and `$F4` patterns are understood
  too (scripts: `pxcmd.sequence.import_sequence("renders/shot.%04d.exr")`).
- **Missing frames** show the nearest earlier frame (`missing` = *hold*) or
  nothing (*black*).
- **New frames on disk** (a render still writing) aren't picked up by
  themselves: press `Shift+F5` (*Refresh Frames*, also in the right-click
  *Image* menu and the Attribute Editor's *Sequence* section). It extends the
  range to the frames on disk and shows frames that appeared inside it. With
  nothing selected it refreshes every sequence on the board. The *Sequence*
  section shows what's on disk: the range, missing frames and frames outside
  the played range.
- Playback is the same as for [animated images](#animated-images) (`K`, `,`,
  `.`, filmstrip, per-frame annotations); the frame display adds the file's
  own frame number (`12 / 96 · 1012`). Frames are decoded in the background
  at the size they're drawn and a few ahead while playing; when one isn't
  ready in time the previous one stays up, so playback keeps its speed
  (`fps`, 24 by default).
- EXR frames use the [EXR view](#exr-images) of the sequence node.

## EXR images

OpenEXR files (`.exr`) are shown through a *view* that turns their linear,
high-dynamic-range values into screen colours: exposure (in stops), the sRGB
curve and an extra display gamma.

- **Works out of the box:** the OpenEXR and numpy Python packages EXRs need
  ship with pixelRef. If you run pixelRef from source without them, an EXR
  shows a card at its real size saying so (its size, layers and the EXR View
  settings still work); right-click it → *Image → Install EXR Support…* (or
  find it with `Ctrl+K`) installs them in the background, no restart.
- **The EXR View section** of the Attribute Editor picks the **layer** (the
  render's AOVs: `diffuse`, `specular`, `Z`…, from every part of multi-part
  files), the **channel** (RGB, or red, green, blue, alpha or luminance as
  grey; with OCIO, luminance is weighted by the input colour space's own
  primaries, e.g. ACEScg's), the **exposure** and the **gamma**. `[` and `]` step the exposure by
  half a stop; *Image → Cycle Channel (EXR)* and *Reset EXR View* are in the
  right-click menu. Each image keeps its own view, saved with the board.
- **Making an EXR transparent** with its matte layers (a render's
  `matte_backdrop`, `holdout`, `mask`… AOVs), like a matte in Nuke: the render
  area's background then shows through. Two ways, both in plain sight:
  - **Click it on the image**: right-click the EXR → *Image → Make
    Transparent…* (or *Pick on Image* in the EXR View section). Hovering
    highlights in pink the part a click would remove (the matte channel under
    the cursor); click to make it transparent, click elsewhere to remove more
    (the backdrop, then the floor…), **Shift+click** to bring a part back, and
    **Enter** or **Esc** when done. Clicking the character does nothing: no
    matte covers it.
  - **Click its picture**: the EXR View section's *Transparent* rows show each
    channel of the matte layer as a small black-and-white picture (white is
    what the channel covers). Click a picture to make that part transparent;
    it turns into a checkerboard where the image will be see-through. The
    layer most likely to hold mattes (by its name) is offered first.

  *Image → Make Opaque Again* takes the matte off. *Advanced* shows the matte
  as an expression (`1-r-g`: alpha × max(0, 1 − red − green); any sum of
  channels such as `0.5*r+0.5*g`), with *Invert* and *Multiply* / *Replace*
  alpha. The matte is read from the file's linear values before exposure and
  colour management, so the view never changes it, and the result is
  premultiplied over whatever is behind it, on screen and in renders. To get a
  transparent file, put the image in a render area with *Transparent* on and
  export a PNG. From a script: `exr.make_transparent(nodes, layer, ["r", "g"])`,
  `exr.set_matte(nodes, layer, channels, invert, mode)` and `exr.clear_matte(nodes)`.
- **EXRs are always linked** when added, even with *File → Preferences → Embed
  New Images in Scene* on: they're often hundreds of MB and would swell the board file.
  To pack one into the scene anyway, use *Embed in Scene* on it (or *Embed All
  Linked Images*).
- Changing the view is quick: the pixels of the layers shown last are kept in
  memory (`PIXELREF_EXR_MEMORY_MB`, 512 by default) and only the view is
  recomputed. Deep EXRs aren't supported.

**Other HDR and film formats** are shown the same way, with exposure, channels
and the colour-managed view:

- **Radiance HDR** (`.hdr`, `.pic`) and **PFM** (`.pfm`): linear, often HDRIs.
- **DPX** (`.dpx`: 8, 10, 12 or 16-bit) and **Cineon** (`.cin`, 10-bit): film
  scans and plates. Log (printing density) frames are turned into linear light
  with the standard Cineon curve (code 685 is white, 95 black); linear DPX stays
  as it is, and video or sRGB-coded DPX has its curve undone. Video DPX is
  taken as legal range (64–940 at 10 bits) unless its header's reference
  black and white codes say otherwise; its format line says *legal range*.
- With colour management on, their input colour space is *Linear Rec.709
  (sRGB)* unless the image, a board rule, the config's file rules or the
  board's *Default input* say otherwise. When that colour space is itself an
  encoding (*ARRI LogC3*, *ACEScct*, *ADX10*, *Raw*…), the frame's code values
  go to OCIO as they are, with no Cineon curve first: set a LogC plate's input
  to *ARRI LogC3* and it's shown right. The *Why this?* line says which
  (*code values to OCIO* or *Cineon curve undone first*). They're
  linked like EXRs when numbered (`plate.1001.dpx`), and play as sequences.

### Colour management (OCIO)

EXRs show through **OCIO** by default, the way Nuke, RV or your renderer's
viewer shows them: instead of a plain sRGB curve, pixelRef applies an OpenColorIO
transform from the image's *input colour space* to a *display* and *view*
(ACES tone mapping, a show LUT…), plus an optional *look*.

Every image has a **colour role**, so photos and concept art don't change
when you switch views:

- **Scene images** (EXRs, float TIFFs: renders and plates) go through the
  view, the look and the board's LUT.
- **Display images** (JPEG, PNG, 8/16-bit TIFF, WebP…: finished pictures) are
  shown as they are. They are only converted from sRGB to the display you pick:
  on an sRGB display that changes nothing, on *Display P3* it maps their colours
  across. The board's LUT leaves them alone unless *Also grade display images*
  is ticked.
- **Embedded colour profiles** (ICC) are read. A photo tagged *Display P3* or
  *Adobe RGB* (common from phones and cameras) is converted from its profile to
  the display, so it no longer looks washed out; on a display with the same
  profile it is shown as is. A scene image takes its profile's colour space as
  its input (*sRGB Encoded P3-D65*, *Gamma 2.2 Encoded AdobeRGB*…) unless you
  pick another. Untagged and sRGB images are untouched. A profile that can't be
  read is taken as sRGB, with a ⚠ in the Colour section.
- **Change it:** an image's **Colour** section in the Attribute Editor has a
  *Role* (*Auto*, *Scene*, *Display*); for many images at once, right-click →
  *Image → Colour Role*. A PNG render or texture set to *Scene* goes through the
  view from sRGB (or from the *Input* you pick). *Apply view to: All images* in
  the Colour panel puts every image through the view (an image's own role still
  wins). The grey line in the Colour section says what is done to the image and
  why (*Display image (8/16-bit) · shown as is*, *Scene image (set on this image)
  · input sRGB Encoded Rec.709 (sRGB) — sRGB, the default for 8/16-bit images ·
  ACES 2.0 - SDR 100 nits (Rec.709)*). The Colour button's tooltip counts the
  board's scene and display images.

- **Where:** every canvas tile header has a **Colour** button
  (display icon + *ACES (default view)*, say): its menu switches presets, display,
  view, look and LUT, and its tooltip shows the whole chain. For everything,
  click empty canvas (or the button's *Colour Settings…*): the Attribute Editor
  shows a **Colour** panel under *Canvas*. Set *Colour* to *OCIO*, then pick
  the *Config*, *Display*, *View*, *Look* and the board's *Default input* colour
  space. The colour-space lists are grouped by family; type in them to search.
  Pick the *Display* your monitor is calibrated to: on most desktops that's
  *sRGB - Display*. The board is drawn as SDR, so HDR displays (PQ, HLG, EDR)
  are listed last and marked *(HDR)*; choosing one shows a warning in the panel,
  the status bar and the viewer button (*HDR*), because its picture is meant
  for an HDR screen. *Toggle OCIO Colour Management* (right-click an EXR → *Image*, or `Ctrl+K`)
  flips between OCIO and the built-in sRGB view.
- **Packages:** the `opencolorio` and numpy Python packages ship with
  pixelRef. A source install that lacks them shows EXRs through the built-in
  sRGB view until *Image → Install OCIO Support…* (or `Ctrl+K`) installs them.
- **Plain sRGB instead:** set *Colour* to *Built-in sRGB* (or *Toggle OCIO
  Colour Management*): EXRs through the sRGB curve, every other image as is.
- **The config:** `$OCIO` when it's set (your studio's config), else OCIO's built-in **ACES CG** config. The
  *Config* menu also offers the built-in *ACES Studio* config.
- **Your own config file:** **Browse…** next to *Config* (or *File → Colour
  Management → Open OCIO Config…*, or `Ctrl+K` → *Open OCIO Config*) opens a
  file dialog for any `.ocio` / `.ocioz` file; picking one turns OCIO on and
  shows EXRs through it straight away. A file that isn't a valid config is
  refused and the config in use is kept. The dialog opens in the folder of
  the config in use (else `$OCIO`'s, else the last one you picked). From a
  script: `pxcmd.ocio.set(config="/path/to/config.ocio", mode="ocio")`.
  *Reload OCIO Config* reads an edited config again.
- **Input colour space:** each scene image picks its own in its *Colour*
  section (*Input*). *Auto* tries, in order: a board rule, the config's file
  rules (they belong to the pipeline, so they beat a board-wide default), the
  board's *Default input*, then the format's default: `scene_linear` (ACEScg)
  for EXRs, linear Rec.709 for HDR, PFM, DPX and Cineon, sRGB for 8/16-bit
  images. The built-in ACES configs have a rule mapping every `.exr` to
  ACES2065-1; pixelRef skips it, since renders are almost always ACEScg (set an
  EXR's input, or a board rule `*.exr` → *ACES2065-1*, for real AP0 files). A
  studio config's (`$OCIO`) rules are always followed. The grey line in the
  Colour section says which one is used and why (*input ARRI LogC3 — board
  rule “*_logc3.*”*). For many images at once: select them, right-click → *Image → Input
  Colour Space*. *File → Preferences → Colour Management → Show Colour Tags*
  labels the board's images with their input colour space and LUT (display
  images only when something is done to them).
- **Presets:** named colour settings (config, display, view, look, LUT; not
  the input colour spaces). Built in: *sRGB curve*, *ACES (default view)* and
  *Raw*. *Save…* in the Colour panel (or *Save as Preset…* in the Colour button)
  keeps yours; `Ctrl+Alt+L` goes to the next preset. A studio can share
  presets in a JSON file named by `$PIXELREF_COLOR_PRESETS`:
  `{"presets": {"Show LUT": {"config": "/show/config.ocio", "view": "Film",
  "lut": "$SHOW/luts/show.cube"}}}` (read-only in pixelRef).
- **LUTs:** *LUT* in the Colour panel (or the Colour button's *LUT* menu, or
  *File → Preferences → Colour Management → Load LUT…*) puts a LUT file on the
  whole board: `.cube` and every other format OCIO reads (`.3dl`, `.csp`,
  `.spi1d`, `.spi3d`, `.clf`…). Two modes:
  - *After view*: the LUT goes on top of the OCIO view, on the display
    picture (a creative look made for an sRGB or Rec.709 screen).
  - *Instead of view*: the pixels go into the colour space the LUT expects
    (*LUT input*, e.g. a log space), then through the LUT, which makes the
    display picture itself (a show LUT). The board's look, if any, is applied
    on the way in.
  Each image can use the board's LUT, *None* or one of its own (its *Colour*
  section's *LUT*, or *Image → LUT* for the selection). LUT paths can use `~` and
  `$VARS`. *Reload OCIO Config and LUTs* picks up an edited LUT file.
- **LUT on any image:** *Effects → Add → Add LUT Effect…* grades PNGs,
  JPEGs and every other image (EXRs too) through a LUT file, on their
  display colours, as an effect in the image's stack (with *mix*, mute and
  the rest). It reads LUTs as board and image LUTs do, through OCIO: every
  format OCIO reads (`.cube`, `.3dl`, `.csp`, `.clf`, `.spi1d`…), Resolve's
  1D shaper + 3D cubes, the same pixels. Without OCIO, and for the cubes OCIO
  refuses (`LUT_IN_VIDEO_RANGE`), pixelRef's own `.cube` reader takes over.
  Editing the file shows up after *Reload OCIO Config and LUTs*.
- **Grades (ASC CDL):** an image's *Colour* section has a **Grade**: slope,
  offset and power per channel, and saturation (*Import…* reads them from a
  `.cdl`, `.cc` or `.ccc` file; *Reset* removes the grade). The fields are folded
  under *Grade* until you open them or the image has a grade. Scene images are
  graded in the config's *color_timing* space (ACEScct in the ACES configs,
  else scene linear) before the view; display images on their display
  colours. *Grade in* picks another space. `ocio.set_grade` /
  `ocio.clear_grade` do the same from a script.
- **Looks on backdrops:** a backdrop's *Colour* section takes a LUT and a grade
  for every image inside it. An image's own LUT or grade wins; *None* opts an
  image out of the LUT. With backdrops inside backdrops, the nearest one with
  a look wins (grades don't add up). Dropping an image on a backdrop or
  dragging it off changes its colours at once; the image's *Why this?* line
  says which backdrop its look comes from. Tags show `CDL` on graded images.
- **Board rules:** *File → Preferences → Colour Management → Colour Rules…*
  (or *Rules → Edit…* in the Colour panel) maps file names to an input colour
  space or a role, e.g. `*_logc4.*` → *ARRI LogC4*, `plates/*` → *scene*. Rules
  are tried in order, after an image's own setting and before the config's
  file rules and the board's default input; they're saved with the colour
  settings (`ocio.set_rules`).
- **Context variables:** *Colour Context…* (or *Context → Edit…* in the Colour
  panel) sets OCIO context variables such as `SHOT=010, SEQ=ab`. LUT paths and
  the config can use them (`/show/luts/$SHOT.cube`), so per-shot LUTs resolve.
  A backdrop's *Context* field sets its own for the images inside (nested
  backdrops add theirs; the nearest wins a name they share). Commands:
  `ocio.set_context(SHOT="010")`, `ocio.set_context(nodes=[…], SHOT="020")`,
  `ocio.context()`.
- **Instant view changes:** pixelRef keeps recently decoded pixels as stored
  (up to 384 MB, `$PIXELREF_STORED_MEMORY_MB`; EXRs in their own float cache),
  so changing the view, look, LUT, grade or rules re-applies the colour without
  reading the files again.
- **Studio plugins** can add presets (extension point `color.presets`) and board
  rules (`color.rules`); they show as the plugin's, read-only, and a studio file
  or your own preset of the same name replaces a plugin's.
- **Exposure, gamma and channels** still work: exposure applies to the linear
  values before OCIO, gamma after it; single channels go through the view as
  grey, alpha is always shown raw.
- **Per board or for you:** the settings are your preferences, used by every
  board, unless *Save with this board* is ticked: then they're saved in the
  board file (changes are undoable) and travel with it. A board whose config
  isn't on this machine opens with your config (or the built-in one) and a
  warning in the panel.
- Still images and image sequences are colour managed. Animated GIFs and
  WebPs, movies and the rest of the board (texts, shapes…) are shown as they
  are.
- Exports, copies, the compare viewer, effects and the colour picker all see
  the images as the board shows them.
- Render from the command line with a preset or LUT:
  `python -m pixelref render board.pxref --color-preset "Show LUT"` or
  `--lut grade.cube --lut-mode after_view`; `--apply-view-to all` and
  `--lut-on-display` set the two board options for the run.

### PureRef boards

The **PureRef import** plugin reads PureRef `.pur` boards: the 1.x format
(PureRef 1.10 and 1.11) and the 2.x format (PureRef 2.0 and 2.1). Damaged files,
or files in a format version it doesn't know, are refused with a message, and
the open board stays as it was.

- **It's one way.** pixelRef reads PureRef boards but can't save them back as
  PureRef files: your work is saved as a pixelRef scene (`.pxref`), and the
  `.pur` file is left exactly as it was, so changes made in pixelRef don't
  show up in PureRef. Opening a board says so: in a notice the first time
  (tick *Don't show this again* to hide it), and in the status bar every time.
- *File → Open* lists `.pur` files next to scenes (the first filter is *All
  supported files*). A board opens as a new, unsaved scene, is added to *Open
  Recent*, and can also be given on the command line (`pixelref board.pur`) or
  dropped on an empty canvas. *Save* then asks for a `.pxref` name.
- *File → Import → PureRef Board…* adds one to the current board, centred in
  the view and put in a group named after the file. Dropping `.pur` files on
  the canvas does the same at the drop point. Either way it's one undo step.
- Images keep their place, size, rotation, mirroring, crop, opacity and lock.
  An image used several times is stored once. Images the board only linked to
  are linked again; when the stored path no longer exists, pixelRef looks for a
  file of that name next to the `.pur` file.
- Text becomes text notes with their colours and background. PureRef 2 notes
  keep their formatting too: font, size, bold, italic, underline, strike,
  colour and highlight, also for parts of the text. Text attached to an image
  becomes a child of that image, so it still moves with it.
- PureRef 2 groups become groups (a group's background colour becomes a
  backdrop behind its members), and pen strokes become a drawing (it needs
  the *Pen* plugin).
- PureRef 2 pen strokes keep their colour, width, dashed line style and an
  arrowhead at the end of an open stroke. Text alignment comes across too (one
  per note: the one most paragraphs use).
- Not carried over: arrowheads at the start of a stroke (none seen in PureRef's
  own boards), note borders and styles, and animation playback settings. Free-form (non-rectangular) crops become their bounding rectangle,
  and the import says how many. PureRef 1.x text has no font information,
  so it uses pixelRef's default size, scaled like the PureRef item.
- From scripts: `pxcmd.open_pureref(path)`, `pxcmd.import_pureref(path,
  translate=None, group=None)` and `pxcmd.pureref.inspect(path)`, which
  reports what a board holds without importing it.

The 1.x reader is a port of [FyorDev's PureRef-format](https://github.com/FyorDev/PureRef-format)
(MIT License), which worked out that file layout. The 2.x reader was written
for pixelRef from boards saved by PureRef 2.0.3 and 2.1.3.

## Annotations

Drawing tools stay active until `Esc` or `V`. The shape you just drew can be
adjusted by its handles without leaving the tool.

| Tool | Key | Notes |
| --- | --- | --- |
| Text note | `T` | see [Text notes](#text-notes) |
| Rectangle | `R` | reshape points, a corner-radius handle, dashed/dotted lines, hatch fills |
| Ellipse | `O` | `Shift` draws a circle; the same points, lines and fills as rectangles |
| Arrow | `A` | a handle on each end (`Shift` snaps to 45°), arrowheads on either or both ends |
| Line | `Shift+L` | drag for a straight line, or click, click… for a polyline (`Enter` / double-click ends it). A handle on every point; `Shift` snaps the angle, `Ctrl` aims at a vanishing point. Options (also in the Inspector's Line section): ends and end markers, **Infinite** (a guide across the view) and **Measure** (length, angle, or a multiple of the single line marked as **Measure unit** — marking a new line replaces the previous one). Never arrowheads |
| Blur | `B` | blurs whatever is under it, see [Blur and pixelate](#blur-and-pixelate) |
| Pixelate | `X` | shows whatever is under it as blocks |
| Step | `N` | numbered markers, see [Steps](#steps) |
| Pen | `P` | see [Free drawing](#free-drawing) |
| Eraser | `E` | deletes pen strokes, rectangles, arrows, steps and blur/pixelate regions, never images or text |
| Colour picker | `I` | see [Colour picker](#colour-picker) |

### Blur and pixelate

Drag a region over a name, a face or anything else to hide (`Shift`: square,
`Alt`: from the centre). It has no pixels of its own: it shows whatever is
stacked below it, so it follows when you move the image or the region, and
exports and copies as you see it. Drag its corner and edge points to reshape
it. *Strength* (blur) and *Pixel size* (pixelate) are in the quick editor.

### Steps

Each click with the Step tool places the next number: one past the highest
on the board. Drag instead of clicking to give the marker a pointer: it sits
where the drag ends and points to where it began. A selected step has one
handle, for its pointer: drag it to aim the pointer, drop the tip on the marker
to remove it, or (on a step without one) pull the small dot by its edge to add
one. Change the size with *Size* in the quick editor. Markers can count
`1 2 3`, `A B C`, `a b c` or `I II III`, and be circles, rounded or square
boxes. **Renumber Steps** (right-click a step) closes the gaps left by deleted
ones.

**Number sets** keep several sequences on one board, each counting from 1 on
its own. In the Step tool's options, pick the set to place into, or press
**New set** (`Shift+N` while the tool is active). A new set gets a random
style that is easy to tell apart from the other sets and always readable:
the fill stands out from the canvas background, the label is black or white
for contrast, a border appears when the fill is close to the background, and
sets whose colours could look alike to colour-blind viewers get different
shapes. **Re-roll** picks another style. Tick *Vary label style* (or
Shift+click Re-roll) to let sets also count `A B C` or `I II III`. The first
set uses the tool's own options.

A set owns its style: changing the tool's options while a set is active, or
re-rolling it, restyles every marker in it. A marker you restyle by itself
in the Inspector keeps its own look. Sets can be renamed. Duplicated or
pasted steps continue their set's numbers; steps pasted from another board
form a set of their own. Right-click steps for **Move to New Set** and
**Re-roll Set Style**.

**Vary Style** (right-click any shapes, arrows, strokes, text, backdrops or
steps) gives the selected items readable styles that are distinct from each
other and from other items of the same kind. **Vary Style (with Variants)**
also changes optional properties such as line style or label style.

### Free drawing

Each press of `P` starts a **Drawing**: every stroke until `Esc`/`V` goes into
it, and it then moves, scales, copies and groups as one object. Double-click a
drawing (or press `Shift+P`) to add or erase strokes later. `Ctrl+Shift+G`
separates a drawing into strokes, and `Ctrl+J` combines them. Strokes have
adjustable smoothing and optional arrowheads.

### Text notes

Font, size, bold/italic/underline/strikethrough, alignment, and text and
highlighter colours apply to the whole note, or to the selected words while
editing (`Ctrl+B` / `Ctrl+I` / `Ctrl+U`, `Ctrl+Shift+X`, `Ctrl+Shift+<` `>`).
The box has fill, border, corner radius, padding, presets (Title, Label,
Sticky note, Callout, Highlighter, plus any custom presets you save with
**+** or **Save as Preset…**), and side handles to set its width
(double-click one to fit the text again). Presets are in the Inspector's
Text section and under right-click **Text ▸ Style Preset** (showing the
built-ins plus your pinned and most recent custom ones; use **Manage
Presets…** or **…** to search, pin, update, rename or delete presets).

- **Links:** web addresses and file paths in a note (`https://…`, `www.…`,
  `/path/to/file.png`, `~/refs/board.pur`) become links. To link any words, or
  the whole note, use **Link…** (`Ctrl+K` while typing) or **Link to File…**.
  `Ctrl+click` a link to open it. Web pages open in the browser, `.pxref`
  scenes and PureRef boards open in pixelRef (it asks about unsaved changes
  first), and other files open in their usual app. A relative path is
  relative to the scene's folder.
- **Checklists:** **Checklist** puts a ☐ box in front of each line of the
  selected notes. Use it again to take the boxes away. With the Select tool,
  a click on a box ticks it (☑) without selecting or moving the note.
- **Copy and paste text style:** `Ctrl+Shift+C` copies a note's look (font,
  colours, box). While typing, it copies the formatting at the cursor
  instead. `Ctrl+Shift+V` pastes it onto the selected notes, or onto the
  selected words while typing.

These are in the **More** row of the Text section, and in **Text** when you
right-click a note.

### Name labels

To show an image's, movie's or sequence's name on the board, select it and
click the **label button** (the **T** in its top-right corner), press
`Shift+N`, or right-click → **Name Label ▸ Show Name Label**. The label is a text note
attached to the item:

- It sits in the item's **bottom-left corner**, locked there. It stays there
  when the item is moved, scaled, rotated or cropped.
- Its text is **5% of the item's height**, so it scales with the item. Resize
  it like any note (font size, the box's side handles, or scaling it): hiding
  and showing it keeps that size.
- It **follows the name**: rename the item and the label changes too. A
  duplicate gets its own name. Once you edit the label's text yourself, it
  keeps your text.
- A locked label can be selected, restyled and edited like any note, but not
  dragged. Click the **lock button** beside it (shown when the label or its
  item is selected), or use **Unlock Label Position**, then drag it anywhere
  on or around the item. It still moves with the item. Click the button again
  (**Lock Label to Corner**) to put it back.
- **Hiding** a label (the label button again, `Shift+N` or **Hide Name
  Label**) keeps your changes: showing it again brings back the same text,
  style and position. **Reset Label** goes back to the name in the corner.
  `Delete` on a selected label deletes it for good.

To label everything you add, click an empty part of the board and tick
**Name labels: Show on new items** under the Canvas settings in the Attribute
Editor (also *Name Labels on New Items* in the command search). Every image,
movie or sequence you then import, drop or paste gets a label. Opening a
board, pasting copied items or duplicating doesn't add labels. The setting is
a preference: it applies to every board.

### Copying attributes between items

Three ways to make items match without editing each one.

**Copy and paste attributes.** Select an item and choose **Copy Attributes**
(`Ctrl+Alt+Shift+C`, or right-click → *More*). Select the items to change and choose
**Paste Attributes…** (`Ctrl+Alt+Shift+V`). A window lists what was copied:

- Attributes are in **groups** (Stroke, Fill, Text…). Each group has its own
  checkbox, and the **All attributes** box at the top ticks everything,
  including the closed **Geometry** group (position, size, rotation, shape),
  which starts closed and unticked. A dash means "some".
- The **search** box filters the list by name or group. While a search is
  active, the group and master boxes only change the rows you can see.
  **Only differences** hides values the items already have.
- Click rows to select them (`Shift`/`Ctrl` for several). Ticking one
  selected row ticks or unticks all of them, `Space` does the same, and
  **Tick selected** / **Untick selected** do it in one click.
- The canvas shows the result while you tick. **Cancel** (or `Esc`) puts
  everything back, **Paste** is one undo step. Your ticks are remembered for
  that kind of item.
- An item takes an attribute when it has one with the **same name and the
  same type**, so a rectangle's stroke can go onto an ellipse or an arrow.
  The *Applies to* column says how many of the selected items can take each
  row. **Paste Style Attributes** pastes the style ones without asking.

**Several items selected.** The Attribute Editor shows a **Shared
attributes** section with the attributes the selected items have in common.
Editing a row sets it on every item that has it. *mixed* means they differ.
**⇉** gives the other items the value of the item named in *Values from*
(the one you selected last, or pick another). Right-click a row to apply it
to every item of that type in the scene. Here an attribute only needs the
same *name* on the other items, and a value that does not fit an item is
skipped.

**From a script.** `attr_transfer.copy("Rect")`, `attr_transfer.paste()`,
`attr_transfer.apply_attr("thickness")` and
`attr_transfer.set_values({"thickness": 4})`.

### Colour picker

A magnifier loupe shows the exact pixel and its hex, RGB and HSV values,
with a live readout in the tool options. A picked colour is copied as hex,
becomes the brush colour for Pen/Rect/Arrow, joins a remembered *Recent* row
and can be applied to the selection. The **HEX**, **RGB** and **HSV**
buttons copy it in the other formats. Picking from a drawing tool returns to
it.

Over an image, the readout also shows its **stored value**: what the file holds
at that pixel, in the image's own colour space, and (with colour management on)
in the working scene-linear space. For example *Stored: Linear Rec.709 (sRGB)
2.500 0.180 0.050 · ACEScg 1.596 0.341 0.115* over an HDR, or *sRGB 0.212 …*
over a JPEG. This is the real value, not the one the view shows on screen: an
EXR's linear value above 1, the 16-bit value of a TIFF, a P3 photo's own numbers.
**FLOAT** copies the picked pixel's stored value (`2.5, 0.18, 0.05`).
`ocio.sample(image, x, y)` gives it to scripts.

**Pick from screen** (`Ctrl+Alt+I`, or the button in the tool options) picks
from anywhere on your screens, including other applications. The screens
freeze with the loupe on top: click to pick, or press `Esc` to cancel. On
Wayland the screen is captured through the desktop's screenshot portal
(xdg-desktop-portal); some desktops ask for permission the first time.

## Links

Links show what's connected to what. With the Link tool (`W`), drag from one
element to another, or from/to anywhere: an end on empty space stays a free
point. Ends snap to elements:

- at the middle of an element (the dashed ring at its centre), the end
  attaches to the whole element and meets the side facing the link;
- near or on an edge, it pins to that spot of the edge;
- anywhere else inside, it pins to that very spot of the content (point at a
  detail of an image). Pinned spots move and scale with the element;
- hold `Alt` for a free end, or switch *Snap to elements* off in the tool
  options.

Elements inside groups are linked directly. Hold `Ctrl` to attach to the group
around the element instead (`Ctrl+Shift`: the outermost group), or point at
empty space inside a group's frame. While you drag, the element the end will
attach to is outlined with its path (*Characters › Hero*), the groups around
it are dashed, and a hint names what the modifier keys would do. A selected
link labels its elements *from* and *to*, with solid dots for attached ends
and hollow dots for free ones.

- `Ctrl+L` links the selected elements in the order you selected them, and
  `Ctrl+Shift+L` selects everything linked to the selection.
- Links follow their elements as they move.
- **Duplicate and copy/paste keep the connections.** Duplicating or copying
  elements that are linked to each other copies their links too, joining the
  copies the same way (A → B becomes A copy → B copy), even if the links
  weren't selected.
  - A link you copy along with only one of its elements keeps its other end on
    the original element. Use this to fan several copies into one hub.
  - A link copied on its own becomes a free link next to the original.
  - When you paste into another board, an end whose element isn't there stays
    where it was, as a free end.
- **Waypoints:** drag a selected link's line (or the small circle halfway
  along a segment) to add a waypoint that pins the path there. Drag a waypoint
  to move it (`Shift` lines it up with its neighbours), double-click it to
  remove it; *Straighten Link* clears them all.
- **Ends:** every link end has a handle. Hover near one, even on a link that
  isn't selected, and drag it to re-attach or free it.
- **Style** in the Attribute Editor: straight / curved / elbow path, where each
  end meets its element (auto, centre, a side or a fixed spot), colour,
  thickness, dash, a cap at each end (arrow, triangle, circle, diamond, bar),
  cap size and a label.

**Finding the other end.** Jumping along a link glides the view to the element
there (the zoom stays unless the element is too big to fit) and selects it.
`Alt+Left` goes back to where you were, with the same selection, and `Alt+Right`
goes forward again (*View → Go Back / Go Forward*).

- **Edge chips:** when a selected element (or link) is linked to something
  off-screen, a chip with its name sits on the edge of the view, its arrow
  pointing the way. Click the chip to go there.
- **Double-click a link** to go to its far end (the end away from where you
  clicked). Double-click a selected link's end handle to go to the other end.
- **Select ▸ Linked To** in the right-click menu lists everything the selection is
  linked to (`→` the link points to it, `←` it points here). Pick one to go
  there.
- **Count badge:** a selected or hovered element with links shows how many it
  has in its corner (just outside it when it's small on screen). Click the
  badge for the same list.
- **Hover:** with the Select tool, hovering an element outlines its links and
  the elements they lead to. Off-screen ones get faded chips. Turn this off with
  *View → Highlight Links on Hover*.
- The **Links** section of the Attribute Editor lists the selected element's
  links: click a name to go there, or the link button to select the link
  itself. For a selected link it lists its *from* and *to* elements.

### Collapsing what an element links to

Like folding a topic in a mind map, an element can hide its **branch**:
everything its links lead to, following the arrows (from source to target).

- Hover an element that links onward: a small **−** button appears on the side
  its links leave from. Click it to collapse. The element then shows a **+N**
  badge (how many things it hides) in the same place: click it to expand.
- The right-click menu's **Branch ▸** has *Collapse Branch* / *Expand Branch*,
  **Collapse Children** (show what it links to directly, each with its own
  branch collapsed) and **Fully Expand Branch** (expand everything the branch
  leads to).
- Something another visible element still links to stays visible: collapsing
  one image never hides what a second one also feeds. An element never hides
  itself through a loop of links. Elements without links are never affected.
- Links from hidden elements to things that are still shown are drawn from the
  collapsed element, dashed; links inside the hidden branch are hidden.
- Moving a collapsed element moves its hidden branch with it (one undo step),
  so expanding shows the branch beside it again. Expanded, it moves alone.
- Expanding restores the branch as it was: something collapsed inside it stays
  collapsed. Hidden elements leave the selection and are skipped by Select All,
  Frame All and the rubber band. **Find** expands whatever hides what it finds.
- Collapsing changes only the element (its `links_collapsed` attribute), never
  what it hides, and is separate from Hide (`H`).

Scripting: `pxcmd.links.collapse_branch(nodes, collapsed)`,
`.collapse_children(nodes)`, `.expand_fully(nodes)`, `.reveal(node)` and
`.folded(node)` (what a collapsed element hides).

## Groups, the Outliner and the Attribute Editor

**Groups.** `G` groups the selection. A group acts as one item: a click
anywhere on it selects it, and it moves, scales, copies and links as a unit.
Double-click a group to go inside and work on one member (a dashed frame shows
the open group); `Esc` or clicking outside goes back out. Selecting a member in
the Outliner opens its group. Turn on a group's **Pick members** attribute to
make it a plain folder whose members are clicked directly (`Ctrl+Shift+N` makes
an empty one). `Ctrl+Shift+G` ungroups. A group's position is relative to its
parent, so moving a group moves everything in it.

**Sub-canvases.** A sub-canvas is a board within the board: a compact card
showing its title and how many items it holds. **Double-click** it (or select
it and press `Enter`) to go inside. The view then shows only its contents, and
a breadcrumb at the top left (`Board › Shot 010 › Refs`) takes you back to any
level. `U`, or `Esc` with nothing selected, goes up one level and selects the
card you came out of. Each view goes in and out on its own (views whose
cameras are linked go together) and remembers its camera per level. `Ctrl+Alt+S` (**Collapse to
Sub-canvas**) puts the selection on a new card in its place, with the layout
kept inside. `Ctrl+Alt+N` makes an empty one. Drag items onto a card to move
them inside (`Alt` just moves them), and `Ctrl+Shift+G` (**Expand
Sub-canvas**) puts the contents back. While you're inside, whatever you
paste, drop or draw lands on that sub-canvas. A link to an item in a closed
card ends at the card, and inside, a link to something outside shows as a
stub leaving the board. Selecting an item that's inside a sub-canvas from the
Outliner or Find takes you to its board.

**Outliner.** Drag to reparent or reorder (front-most at the top), `F2`
renames, eye/lock columns, a name filter, `G` group / `Ctrl+Shift+G`
ungroup, `Ctrl+Shift+N` new group. Reparenting keeps items exactly where they
are on the board. The stacking keys are under [Arrange](#arrange).

**Unlocking on the canvas.** A locked item can't be clicked to select it, but
hovering it with the Select tool shows a 🔒 badge in its corner: click the
badge to unlock the item and select it. Right-clicking a locked item also offers
**Unlock ‹name›** at the top of the menu. Both unlock the locked groups holding
the item too, so it really becomes editable. `Alt+L` unlocks everything.

**Filtering by type.** The **Types** menu next to the name filter has two
halves. *Show in Outliner* has a check box per node type in the scene, plus
collections such as *Annotations* (every rectangle, arrow, text note and pen
drawing). Unchecked types are left out of the list, but the board doesn't
change. Alt+click a type to list only that type. The button reads *Types 3/5*
while a filter is on, and the filter is remembered between sessions. Groups
that hold matching rows stay listed in italics so you can see where the rows
live. *On the Canvas* has a sub-menu per type and collection: **Show All**,
**Hide All**, **Isolate** (hide everything else), **Lock All**, **Unlock All**
and **Select All**. Each one is a single undo step, and `Alt+H` shows
everything again. The right-click menu's **Select** sub-menu does the same
for the types of the selected items (Select, Hide and Lock All of Same Type,
Isolate Type). From scripts:
`pxcmd.outliner.isolate_types("image")` or
`pxcmd.outliner.set_type_flag("annotation_*", "visibility", 0)`.

**Attribute Editor.** A header card (rename, show/hide, lock, size and source)
over collapsible sections: Transform, Appearance, Image, Text, Text box,
Stroke, Align & arrange, and sections **generated from the node type's
attribute schema**. Plugin node types get an editor for free, and dynamic
attributes added with `pxcmd.add_attr` appear under *Extra attributes*. Drag a
field's label to scrub its value.

The sections rarely needed (*Backdrop*, *Click Action*,
*Note*, *Metadata*, *Pose history*, *Edit trail*) wait behind the **More** row at
the bottom. Click it to see them, and click a title to open one: from then on it
stays among the others, until you fold it again. All but the last two come out by
themselves for an item that uses them.

Every node (one selected) also has a **Note** (free text, applied when you
click away) and **Metadata** (your own key / value fields: *+ Add field*, type
a key and a value, ✕ removes it). Values can be text, numbers or `true` /
`false`; put "quotes" around text that looks like a number. Keys you've used on
other nodes autocomplete. Both are saved with the scene and undoable; from
scripts they are the `note` and `metadata` (a dict) attributes.

**Tags** label items so you can find them again. The **Tags** section of the
Attribute Editor shows the selection's tags as chips. Type in *Add tags…* and
press `Enter` to add one (commas separate several); tags already on the board
autocomplete, most used first. ✕ on a chip removes the tag. With several items
selected, everything applies to all of them, and a tag only some of them have is
dimmed with a count (*sky 2/5*); its **+** adds it to the rest. Adding or
removing a tag never touches an item's other tags. Click a tag's name to find
everything carrying it. Tags are saved with the scene, survive import and
editable PNGs, and undo as one step; from scripts: `pxcmd.add_tags("sky")`
(the selection), `pxcmd.remove_tags(["sky"], nodes)`, `pxcmd.set_tags([], nodes)`
and `pxcmd.list_tags()`.

**Quick editor.** Select something on the canvas and a small bar appears
below it with the attributes you change most: colour, width and line style
for shapes, colour, size and alignment for text, opacity for images. Edits
apply to every selected element and undo as one step. The bar hides while you
drag the selection. Its **⋯** menu chooses the fields for each kind of element
(tick and drag to reorder; *Plugin default* puts back the plugin's choice).
Add **Tags** there to tag from the bar: with several items selected it shows the
first one's tags, and what you add or remove there is added to or removed from
every selected item.
Right-click a field to remove it. Turn the bar off or on with
**View ▸ Quick Attribute Editor**, or disable the *Quick Attribute Editor*
plugin.

The Tools, Outliner and Attribute Editor are **panels**: docked in the
sidebar, floating over the canvas, or hidden and popped up on demand (`Alt+T`,
`Alt+O`, `Alt+A`). Outliner and Files share a place in the sidebar, as tabs. See [Panels](window-manager.md#panels).

## Finding items

`Ctrl+F` (or *Find…* in the right-click menu) opens the **Find** panel. Type
and the list fills as you go: each result shows the item's name, its type, the
part of its note or text that matched, and its tags. Hidden items are dimmed.

- `Up` / `Down` move through the results, `Enter` (or a click) **goes to** the
  highlighted item and selects it, and `Shift+Enter` (or **Select All**)
  selects every match. Going there glides the view like following a link, so
  `Alt+Left` brings you back. Finding never changes the board or the undo list.
- While the field is empty, the panel lists the tags on the board, most used
  first: click one to find what carries it.
- **Find Similar (Same Tags)** in the right-click menu finds everything sharing
  a tag with the selection.
- The panel is a pop-up by default; its pin turns it into a floating card, and
  right-clicking its *Find* tab on the window's edge docks it in the sidebar.

What you can type (case never matters, and every part must match):

| Type | Finds |
| --- | --- |
| `sky` | items whose name, tags, type, note, metadata or text contain *sky* |
| `"warm light"` | a phrase |
| `#hero` or `tag:hero` | items tagged *hero* (the whole tag); `#sky*` also finds *skyline* |
| `#sky,sea` | items tagged *sky* or *sea* |
| `type:image` | images; also base types (`type:annotation_*`, every annotation) and labels (`type:rectangle`) |
| `name:shot_` · `note:fix` | only the name, or only the note |
| `shot:010` · `shot:` | a metadata field *shot* containing *010*, or having a *shot* field at all |
| `-#done` · `-draft` | leave out what matches |

For images, the file name counts as their text (not the folders it is in).
From scripts: `pxcmd.find("#hero type:image")` lists matches best first,
`pxcmd.find.select(query)` selects them and `pxcmd.find.locate(name)` goes to one.

## Backdrops

A **backdrop** is a coloured, titled frame that carries what sits on it, like a
stack of papers you move together. Drop something on it and it joins; drag it
off and it leaves; move the backdrop and everything on it moves too. Membership
is ordinary hierarchy (the contents are children of the backdrop), so the
Outliner shows the nesting, and hiding, locking, copying and undo all work on
the backdrop as a whole.

- `K` puts a backdrop around the selection and asks for its title. With nothing
  selected it starts the **Backdrop** tool: drag a frame around things and
  everything inside joins. The palette's **Backdrop** button does the same.
- Drag a node over a backdrop: the backdrop it will join lights up green with a
  *+ Join* chip; one it will leave lights up amber (*Leave*). Release to do it.
  The move and the membership change are **one undo step**. Hold `Alt` when you
  release to move without joining or leaving.
- Only the title bar and the border pick a backdrop, so you can click and
  rubber-band inside the frame. Double-click the title bar to rename it. The
  corner and edge points resize it (they change its size, not its scale, so its
  contents stay where they are). Select a backdrop to see its contents outlined.
- A node joins when at least half of it is inside, and stays until less than a
  third is. Where backdrops overlap, the smallest one that holds it wins, so
  backdrops nest. A backdrop never swallows something larger than itself.
  Locked nodes never join or leave.
- Backdrops always draw behind the other nodes next to them. Contents draw above
  their backdrop; *Bring to front* cannot lift a backdrop over its neighbours.
- Hover or select a backdrop: a small **−** button appears just after its
  title. Click it to collapse the backdrop into a **pill** (just its title),
  which then shows a **+N** badge (how many things it holds) in the same place:
  click that to expand it. These are the same buttons as for collapsing what an
  element links to, and keep their size on screen at any zoom. **Backdrop ▸
  Collapse Backdrop** in the right-click menu does the same. A pill hides its
  contents and carries them when moved, but takes nothing in and lets nothing
  go until it is expanded; it has no resize points.
  It is the backdrop's `collapsed` attribute. Links to its contents are drawn
  from the pill, dashed, and links between two things in the same pill are
  hidden; the links themselves don't change, so expanding it puts their ends
  back. Expand it to drag such an end somewhere else.

**Anything can be a backdrop.** Select a rectangle or image and choose
**Backdrop ▸ Act as Backdrop** (right-click menu or command search): it captures what it
covers, and the same item switches it off again, putting its contents back
where they were. A hollow rectangle is moved by its border. The Attribute Editor's **Backdrop** section (shown for rectangles, images and
backdrops) has the same switch as a tick box, plus **Join when** to choose how
it takes things in and a count of what it holds. The setting is the node's
`backdrop_mode` attribute: `auto` (the type decides), `off`, `inside` (join when mostly
inside), `overlap` (any overlap) or `touch` (overlap with a small margin).
By default (**strict** hosting) only backdrops act as backdrops. In **free**
hosting, rectangles and images do too, so dropping a small image on a big one
stacks it. Switch with **View ▸ Free Backdrop Mode** (a tick; it is
remembered), or `pxcmd.backdrops.set_mode("free")` / `"strict"`; a node's own
setting always wins. **Backdrop ▸ Settle Backdrops** (right-click menu, with something
selected) re-applies the rules to the selection, for example after changing a
node's setting or switching modes.

Scripting: `pxcmd.backdrops.wrap(nodes, padding, title)`, `.create(x, y, w, h)`,
`.settle(nodes)`, `.adopt(backdrop, nodes)`, `.release(nodes)`,
`.collapse(nodes, collapsed)` and `.contents(backdrop)`. Setting an attribute never changes membership; only
these commands and canvas gestures do. Decisions use the nodes' axis-aligned
bounds, so rotated nodes count by their bounding box. Design notes:
[design-backdrop-hosting.md](design-backdrop-hosting.md).

## Effects

Any element can have a stack of effects: grayscale (`Shift+G` on images),
invert, brightness/contrast, threshold, posterize, blur, edge detect, and more
from plugins. Add them in the Attribute Editor's *Effects* section or the
canvas menu's *Effects*. See [effects.md](effects.md).

## Under the hood: the Node Editor

The Node Editor (*Window → Node Editor*, or select items and press `Alt+N`)
shows the board as nodes, the way Maya's does. Every element, data node,
effect and colour transform is a node with its attributes as plugs. Wire an
output plug to an input plug and the input follows it live, through Math,
Remap, Condition or Time nodes when you want. Driven attributes are tinted in
the Attribute Editor, and driven items stay put on the board until you break
the connection. See [node-editor.md](node-editor.md).

## Views and window management

Any number of canvas views can show the same board, each with its own camera,
**display preset** (all, value check, images only, annotations only, clean),
isolation (`Shift+I`), value check (`Alt+V`), framing guides and **camera
bookmarks** saved with the scene (`Ctrl+1`…`Ctrl+9`). Views can be linked so
they pan and zoom together. Each canvas has a minimap, shown while you pan or zoom.

Views are tiles in an i3-style tiling layout with splits, tabs, workspaces, a
scratchpad and tear-off windows, driven by the leader key `Ctrl+W`.
Workspaces are saved with the scene. The built-in ones are **Board**,
**Review** (colour and value views, linked) and **Present** (one clean
canvas).

All of this is covered in [window-manager.md](window-manager.md).

## Color palettes

Select an image, or a group or backdrop holding images (or an image with other images
under it), and choose **Image → Extract Color Palette** (or search for it with
`Ctrl+K`). pixelRef reads the image's dominant colors and puts them on the board as ordinary
objects: a backdrop titled *Color Palette* holding five filled rectangles, joined to the image
by a normal link. Everything can be moved, recolored, restyled and undone like any other node.

- With a group, the colors come from every visible image inside it, recursively, each
  contributing equally. The palette links to the selected group; unreadable images are skipped.
  Select one node (the group), not several.
- **Extract again on the same image or group** updates that palette in place (same backdrop, link and
  swatches; only the generated swatch colors change, and any other rectangles you added to
  the backdrop are left alone). It is one undo step.
- **Delete the link** and the palette becomes independent canvas content. The next extraction
  ignores it and makes a new palette.
- Palettes never update on their own: editing, cropping or applying effects to the image
  changes nothing until you extract again.
- Colors come from the image's own pixels inside its crop; effects are not applied. A flat
  image gives fewer than five swatches.
- If an image feeds several palettes, extraction refuses to guess: delete the extra links.
- A locked palette can't be updated; unlock it first.

From a script: `pxcmd.color_palette.extract("Photo", count=6)` returns
`{"backdrop", "created", "colors"}`. The link is marked with a hidden `palette_role`
attribute and each generated swatch with `palette_swatch` (its position), which is how a
palette is recognised. A new link you draw yourself is never taken for a palette link.

## Colour scopes

**Colour Scopes** (`Ctrl+Shift+H`, or *Image → Colour Scopes*) opens a
panel that shows how the colours of the selected images are distributed.
Use it to study a reference's grade or to compare several images. Select one
or more images and the panel updates as you change the selection, crop an
image or switch the colour-managed view of an EXR. The panel floats over the
canvas, and like the other panels it can be docked in the sidebar from its
header.

Image sequences and movies work too: the panel shows the frame on screen and
follows it as the clip plays, steps or is scrubbed (up to 15 updates a second
while it plays).

- **Histogram** shows how many pixels sit at each level, from black on the
  left to white on the right. Choose *RGB Overlay*, *RGB Parade* (each
  channel on its own) or *Luma*. A bar on either edge means clipped shadows
  or highlights.
- **Waveform** plots the brightness of the picture from left to right, with
  0 at the bottom and 100 at the top. It reads the active image (the last one
  you selected). *RGB Parade* shows the three channels side by side, which
  makes colour casts easy to spot.
- **Vector** is a vectorscope. The angle is the hue and the distance from
  the centre is the saturation. Neutral greys sit in the middle, the boxes
  mark 75% red, magenta, blue, cyan, green and yellow, and the dashed line is
  where skin tones fall. *2×* magnifies subtle, low-saturation grades.
- **Hue** shows how much of each hue the image holds (vivid colours count
  most, greys not at all). Under it are the dominant colours, each as wide as
  its share of the picture, and the split between shadows, midtones and
  highlights. Click a colour to copy its hex code.
- **CIE xy** is the chromaticity diagram. The horseshoe holds every colour
  light can have, and the triangles mark the colours sRGB (solid), Display
  P3 (dashed) and Rec.2020 (dotted) can show. The cross is the D65 white
  point. The image's colours fall where they sit in that space, so you can
  see how far a grade pushes toward the edge of the gamut, or compare how
  wide two palettes really are. Pure blacks are left out (they have no
  colour to plot). Above the diagram, choose what it plots:
  - **Stored** (the default) shows what the pictures really hold.
    EXR and HDR images, and the frame an EXR sequence is showing, are read
    from their float pixels in their input colour space (set it in the EXR
    View or Colour sections), so a Rec.2020 or ACEScg plate spreads past the
    sRGB triangle. Videos are read in the colour space their file is tagged
    with (Rec.709, Rec.2020…). Other images, and pictures with effects, show
    as on screen.
  - **As shown** plots the pixels on screen, after the view, as sRGB. They
    always land inside the sRGB triangle (with a wider *Display* picked in
    Colour management, such as Display P3, the pixels hold that display's
    values and the diagram plots them as if they were sRGB).

  The status line under the diagram says which you are looking at.

The scopes read the pixels as the board shows them, inside each image's
crop: EXRs through the colour-managed view, and with each image's effects
applied. Add a grayscale or a brightness / contrast effect and the scopes
show the result; mute the effects (or turn off *Show Effects*) and they show
the image as it is. The view's own display filters (its greyscale and
value-check modes) are not included. With several images selected, the
histogram, vectorscope and hue modes pool them together.

### Scope nodes

A scope can also sit on the board itself, next to the pictures it analyses.
Select one or more images, image sequences or movies (or a group) and choose
**Image → Add Scope Node**. A scope node appears beside them, joined to each
one by a dashed link.

- A scope node shows **every image, sequence and movie linked to it**. Link
  another one to it with the link tool (`W`), in either direction, and it is
  added. Delete a link and that one leaves the scope. A link to a group or
  backdrop brings in everything inside it.
- For a **sequence or movie**, the scope shows the frame on screen and
  follows it as it plays, steps or is scrubbed (up to 15 updates a second
  while it plays).
- Choose what it shows in the Attribute Editor or the quick bar: *mode*
  (histogram, waveform, vector, hue or chromaticity), the histogram and
  waveform styles, the vectorscope zoom and skin-tone line, the wide-gamut
  outlines of the chromaticity diagram and whether it plots stored colours
  or the colours as shown (*xy Colours*), and a *title* for its header.
  **Double-click** a scope node to cycle through the modes.
- Drag its corner and edge handles to resize it. It is saved with the board
  and exported like any other element.
- It follows the same rules as the panel: crops, colour management and
  effects are included, several images are pooled, and the waveform shows
  the first linked image.


## Animated images

Animated GIFs and WebPs play on the board. Select one and press `K` to
play/pause, `,` / `.` to step a frame back/forward, and `Ctrl+,` / `Ctrl+.`
for the first/last frame. The quick editor bar under a selected animation
starts with previous frame, play/pause, next frame and the frame number, with
a **filmstrip** — a row of thumbnails across the animation — underneath; with
several animations selected they act on all of them. Click or drag across the
filmstrip to jump straight to a frame. *Hide Playback Controls* in the bar's
⋯ menu removes them; with the quick editor turned off, each selected
animation gets a small control bar of its own instead (without a filmstrip).
The Attribute Editor's *Playback* section has the same controls plus a scrub
slider, a go-to-frame field (also *Go to Frame…* in the right-click
*Playback* menu), and its own filmstrip.

A paused image keeps its frame when the scene is saved. Playback isn't
undoable, like camera moves.

## Interactive boards

Any item can do something when it's clicked: show the answer to a question,
hide a draft, swap a before for an after, jump a GIF to frame 5 or fly the
view somewhere. That's its **click action**. Buttons (*Insert Button* in the
right-click menu) exist only to carry one, but a picture, a note or a shape
can have one too.

**Show it what to do (Demonstrate).** Select the item, then *Click Action ›
Demonstrate Click Action…* (or **Demonstrate…** in the Attribute Editor's
*Click Action* section). A green frame and banner appear. Change the board
the way it should look *after* the click: hide things, move them, fade them,
step a GIF to a frame, draw something new. Then press **Done** (`Ctrl+Enter`).
pixelRef works out what changed, saves it as the click action and puts the
board back as it was. Anything you drew meanwhile stays, hidden until the
click. Tick **Include this view** in the banner to fly the view to where it is
now as well. **Cancel** throws the demonstration away. Either way the whole
demonstration is one undo step.

**Or connect it to an item.** A selected button has a round handle beside
it. Drag the handle onto another item and choose what the click does to that
item: *Show it (hidden until the click)*, *Hide it*, *Go to the frame on show*,
*Play it*, *Pause it*, *Fly the view to it*, or *Run its click action*.
*Connect Click To…* (right-click menu, or **Connect…** in the Attribute
Editor) does the same thing with a click on the target instead of a drag.

**Or start from a template.** Select some items and use *Click Action*:

| Template | Makes |
| --- | --- |
| *Make Tabs from Selection* | one button per item above them; each shows its item and hides the others, like tabs |
| *Make Reveal Button* | a button that shows the selected items (hidden until clicked) |
| *Make Before / After Button* | for two items, a button that swaps which one shows |

**Running it.** On the canvas, only a **locked** item runs its click action:
a plain click on it runs it, and the pointer turns into a hand over it. An
unlocked item is one you're still editing, so a click selects it as usual.
Lock an item with the lock in the Outliner or the Attribute Editor; locking
your buttons is how you finish a board before sharing it. To edit a locked
button again, click the 🔒 badge in its corner (or right-click it → **Unlock**).

To try an unlocked item's action while you edit, select it and click **▶ Run**
in the quick-edit bar under it (**↺ Reset** puts things back), or **Try it**
in the Attribute Editor.

**The Click Action section** of the Attribute Editor lists the steps as
sentences ("Show Answer", "Go to frame 5 · walk_cycle"). Point at a sentence
to outline its item on the canvas, and click × to remove the step. **Try it**
runs the action, **Reset** puts back what it changed, and **Demonstrate
again…** starts from the action's result so you can adjust it.

- **Click again to put things back** (on by default): a second click undoes
  the first, so a reveal button hides the answer again.
- **One at a time with**: give several items the same set name (or use *Make
  One-at-a-Time Set*). Clicking one turns off the one that's on, like tabs. A
  button that's on draws an outline and a dot in its *When on* colour.

Steps refer to items by id, so renaming an item doesn't break them. A step
whose item was deleted is skipped.

**When something goes wrong.** An item whose click action has a problem gets
an amber dashed outline. That happens when its last run skipped or failed a
step, or when a step can't run at all (its item was deleted, or it needs a
plugin that's off). Pointing at the item says what's wrong in the status bar,
and **▶ Run** in its quick-edit bar turns amber. A click that goes wrong also
shows a toast with a **Show Log** button. In the Click Action section, each bad
step is amber with the reason under it, with a line such as "Last run 14:03:05
(on): 1 of 2 steps ran". The outline goes away after a run with no problems,
or once you remove or fix the bad step.

**The Click Action Log** (*Click Action › Click Action Log…*, the **Log…**
button in the section, or `Ctrl+K`) lists every click this session, newest
first: the time, the item (click its name to select it), on or off, how many
steps ran, and for each failed or skipped step, why. Tick *Only problems* to
hide the clicks that worked. The log isn't saved with the board; **Clear**
empties it.

Clicking is an ordinary command (`pxcmd.interactions.click("Reveal")`), so it can be undone.
A board can only run the steps pixelRef allows in click actions (show, hide,
set attributes, GIF frames, playing, flying the view, clicking another item),
never arbitrary scripts, so a board someone sends you is safe to click.

## Contact sheet

The **Contact Sheet** view lists every image on the board as a grid of
thumbnails. Click to select (`Ctrl`/`Shift` extend), double-click to frame the
image in the active canvas; a slider sets the thumbnail size. Open it with
*New View…* (`Ctrl+W` `N`) or `pxcmd.wm.open_view("contact_sheet")`.

## Crop and image tools

| Key | Does |
| --- | --- |
| `C` / `Shift+C` | crop the selected image / reset its crop |
| `Shift+H` / `Shift+V` | flip horizontally / vertically |
| `Ctrl+R` / `Ctrl+Shift+R` | rotate 90° clockwise / counter-clockwise |
| `Shift+G` | toggle a grayscale effect |
| `Ctrl+Shift+0` | reset the transform |

While cropping:

| Key | Does |
| --- | --- |
| `1`–`5` (`R` `P` `L` `B` `K`) | Rect, Poly, Lasso, Bezier, Knife |
| `S` | 1:1 — square the box and keep it square |
| `E` (or `O`) | switch the box between rectangle and ellipse (ellipse + 1:1 = circle) |
| `M` | resize from the centre: both sides move together |
| `H` / `V` | move only horizontally / only vertically (press again to free) |
| `Shift` while dragging a handle | keep the box's current shape |
| `Alt` while dragging a handle | resize from the centre (or not, when `M` is on) |
| `Shift` while moving | move only along the direction you drag in |
| `Ctrl+Z` / `Ctrl+Y` | undo / redo crop edits |
| `Enter` / `Esc` | apply / cancel |

Press the handle first, then hold `Shift` or `Alt`: held when you press, they add
or subtract a new shape instead. The same switches are in the second row of the
crop bar and in *Crop options*. An ellipse crop reopens as the same box; switch
to Bezier mode (`4`) to reshape its four points.

## Arrange

| Key | Does |
| --- | --- |
| `Ctrl+P` | optimal pack |
| `Ctrl+Alt+H` / `Ctrl+Alt+V` / `Ctrl+Alt+G` | row / column / grid |
| `Ctrl+Left` / `Ctrl+Right` | align left / right edges |
| `Ctrl+Up` / `Ctrl+Down` | align top / bottom edges |
| `]` / `}` | bring to front / bring forward |
| `[` / `{` | send to back / send backward |

*Arrange* in the context menu also normalizes height, width or size and aligns
edges and centres. **Match Height / Width / Size to Last Picked** gives the
selected items the height, width or size of one of them: select them, click the
one to copy last (Shift-click), and match. *Height* and *Width* keep each item's
shape. *Size* gives each item exactly that item's width and height, stretching
it if the shapes differ; *Normalize Size* gives every item the average width and
height. Rectangles, ellipses and other boxes resize themselves, so their borders
keep their thickness, and a rotated item is measured along its own sides. The same buttons are under *Match last* in the Attribute Editor's
*Align & arrange* section. Sizes change about each item's centre (including horizontal/vertical centers, which have no
default shortcut). With fewer than two items selected, arranging works on
everything.

*Distribute Horizontally / Vertically* (3+ items, no default shortcut) evens out the
empty space between neighbouring edges. Unlike *Arrange*, the outermost items stay
where they are, the middle ones slide between them, and the other axis is untouched
(`pxcmd.distribute("horizontal")`). It never falls back to everything, and
overlapping items get equal negative gaps.

## Export

- `Ctrl+E` renders the selection (or the whole board) to PNG or JPEG at 1:1.
- `Ctrl+Alt+C` flattens the selection (or the whole board) and copies it to
  the clipboard as an image, ready to paste elsewhere.
- `Ctrl+Shift+E` copies the original image files of the selection (or of every
  image) into a folder.

Exports wait for every effect result, so what you save is complete.

With colour management on a wide-gamut display (*Display P3*, *Gamma 2.6
P3-D65*, Gamma 2.2 or Rec.1886), the board's pixels are in that display's
colours, so PNG, JPEG and TIFF exports (render areas too) carry its ICC profile:
they open with the right colours in other applications. Exports from an sRGB
board stay untagged, as before. HDR displays (PQ) can't be described by an ICC
profile, so their exports aren't tagged.

### Render areas

A **render area** exports a part of the board as one image at a set pixel size, for
example a contact sheet for asset review. Draw one with **Render Area** (tool
palette, right-click menu), or select some items first to put an area around them.
The tool's options pick the resolution of new areas (HD, 4K, square, A4 at 300 dpi)
and their orientation: **horizontal** (wide) or **vertical** (tall).

- The area works like a backdrop. Images dropped on it join it, moving it carries
  them, and dragging them off takes them out.
- The orange tab above the frame shows its title and resolution. Double-click the
  tab to rename the area; the title also names the exported file.
- The frame always has its resolution's shape. Its size on the board doesn't change
  the output: a 1920 × 1080 area exports 1920 × 1080 pixels however big you draw
  it. Corner and edge points resize it (`Alt`: from the centre) and leave the
  contents where they are.
- In the Attribute Editor, *Width* / *Height* (or the *Render* section's preset
  list) set the resolution. *Background* fills the image behind the contents, and
  *Transparent* leaves it see-through (PNG and TIFF keep it; JPEG gets the
  background colour).
- **Horizontal / Vertical** (right-click *Render Area* menu, or *Orientation* in
  the *Render* section) swaps the width and height: the frame turns about its
  centre and its contents stay where they are. Presets keep the area's
  orientation.
- Every area has **Preview**, **100%** and **Export** buttons above its top-right
  corner (shown when the area is big enough on screen). The same commands are in the
  right-click menu and the Attribute Editor's *Render* section.
- **Preview Render** opens a window with the render itself, exactly what Export
  writes, at **100%**: one pixel of the render per screen pixel. *Fit* shows it
  whole. Drag to pan. Transparent parts show a checkerboard. The window renders
  again while you change the board and has its own Export button.
- **View Render Area at 100%** zooms the canvas so the area shows at its export
  size, centred on it.
- **Export Render…** (`Ctrl+Alt+E`, *File*, right-click menu, the buttons) saves
  PNG, JPEG or TIFF. With several areas selected it
  writes one file per area into a folder. **Copy Render** puts it on the
  clipboard.
- The render shows only what the area holds: the frame, its tab and anything else
  on the board under it are left out. Images are drawn from their source pixels at
  the size the render needs, with the same exposure, channel and colour
  management as on screen.
- Scripting: `pxcmd.render_area.create / wrap / set_resolution / set_orientation / areas /
  preview / view_actual_size / export_to / export_folder / copy_image`.

### Linked images

Several images can share **one picture**, each with its own look: a render's
beauty, normal and depth passes side by side, or the same photo in colour and in
grey. Replace the picture on any of them and all of them show the new one, in
one undo step.

- **Duplicate Linked** (`Alt+D`, or right-click *Image*) makes a copy that shares
  the picture. `Ctrl+D` still makes an independent copy.
- **Link to Source** (right-click *Image*) links the images you selected. They
  take the picture of the template field among them, otherwise of the image you
  selected last.
- **Only the picture is shared.** EXR layer, exposure, gamma, colour space, LUT,
  matte, crop, effects, position and size stay each image's own. A picture of
  another size or shape is fitted where the old one showed; crops keep the same
  part of the picture.
- **Select Linked** selects all of them, **Unlink** gives the selected ones a
  picture of their own again (they keep what they show). Both are also in the
  Attribute Editor, under *Shared picture*.
- Selecting a linked image outlines the others in teal and shows how many there
  are (*Linked · 6*). These marks are never exported.
- When the new file doesn't have the layer an image shows, a message names that
  image; it shows the file's main image instead.
- Duplicating or pasting a whole set makes a set of its own. One linked image
  copied without the others, or cut and pasted, is independent.

**With a template:** link the other images of the sheet to the field's image, and
filling the field updates them all, in *Batch Export…* too. Two fields can't
share a picture, and neither can the images of a grid.

### Templates

Turn a render area into a **template** to make the same kind of sheet again and
again with different images and words: contact sheets, turnaround reviews,
look-dev boards.

1. **Design a real sheet.** Lay out a render area with real images and captions.
2. **Make Template…** (right-click *Render Area* menu). A checklist shows what the
   area holds. Tick what **changes for every sheet** and give it a name (*Hero*,
   *Title*). Leave the rest unticked, like a logo or a heading; it stays exactly
   as it is. For a caption where only some words change ("Hero Rifle by
   **J. Tran**"), click **Pick Words…**, select the words and click
   **Make Field**. The rest of the text and its formatting stay as designed.
   What you designed with is kept as each field's **sample**.
3. **Fill Template…** opens a form beside the board, with one row per field.
   Type the words, and drop an image (or click to choose one) on each image well.
   Every change shows on the board at once and can be undone. *Preview…* shows
   the render at 100%; *Export Render…* saves it. *↺* puts a field back to its
   sample, and *Reset to Samples* does that for all of them.
4. **Edit Template…** (the same menu, or *Template* in the Attribute Editor
   of the render area) opens the same list with the template as it is: each
   field's name, and for images and grids their *Fit*, *Keep*, and under ⚙
   *Small images* and the lock. Change a name, a fit, untick a field or tick
   something new and *Save Changes*. What the fields show now stays.
   *Stop Being a Template*, or **Clear Template** in the render area's
   context menu, makes it a plain render area again: every field and grid goes,
   and the images and texts stay as they show now (undo brings it back).
5. **Save as Template…** puts the area into your template library (*New from
   Template…* lets you choose the folder) with a thumbnail. **New from
   Template…** (*File*) starts a new board from one and opens the form.

**Seeing what's a field.** Only things inside a render area are fields: a copy
dragged or pasted outside it is a plain image or text. On screen, fields have a purple dashed outline and a
tag with their name: **▣ Hero** on an image slot, **T Title · Artist** on a
text, **▦ Views · 5 images** around a grid's region. A template render area
has a **TEMPLATE · 4 fields** tag under it. These marks never appear in an
export. Turn them off with *View › Show Template Fields*.

**Grids: any number of images.** When the area holds two or more images of the
same size (within 12% in width and height: a turnaround, a set of variants),
Make Template lists them under *Repeating images* with a **Repeat as a grid**
box, unticked. Leave it unticked and each image is its own field; tick it and
they become one grid. Images of different sizes are never offered: make them
the same size first with *Arrange › Match Size to Last Picked*. In a grid, the
first image, and the caption under it, become one cell that is repeated for every image you give the grid. In the form, drop
images or a whole folder on the grid's well (*Add Folder…* adds every image in
it, by name), drag to reorder, double-click to change a caption, *Delete* to
remove. The cells are laid out in the region the designed ones took, with the
same spacing, and shrink only when more than fit. A caption shows the image's
name (its file name unless you change it). Selecting any cell shows the grid's
*Fit*, *Keep* and *Small images* in the Attribute Editor.

**Many sheets at once.** *Batch Export…* (in the form, or the *Render Area*
menu) shows a table: one row per sheet, one column per field, plus *File name*.

- **Paste from a spreadsheet**: copy rows including the header row (column names
  are the field names, in any order and case) and paste. Without a header row,
  the cells go in from the selected cell on.
- **Drop images** on an image cell, or on a grid cell to add them. A grid cell
  lists its images separated by `;`.
- **Fill from Folder…**: pick a folder holding one folder per sheet. Each
  sheet is named after its folder. An image goes to the image field its file
  name starts with (`hero_v003.exr` → *Hero*). A grid takes the images starting
  with its name or, when the template has one grid, every image left over.
  `Title.txt` fills the *Title* field. An `inputs.json` in the folder has the
  last say.
- **Load… / Save…** read CSV, TSV or JSON and write JSON
  (`{"defaults": {...}, "sheets": [{...}, ...]}`).
- *Show on Board* fills the board with the selected row (one undo step).

A row with a problem (a missing image, a misspelt fit) gets a red ⚠ and its
message; *Export All…* waits until every row is right. Each file is named from
*File name*, or from *Name files* such as `{{Title}} by {{Artist}}` (`{{#}}` is
the sheet's number), or else numbered. A board with several render areas writes
one file per area per sheet. Exporting fills each sheet from the samples up,
renders it, and leaves the board exactly as it was, with nothing to undo.

**Images of another shape or size.** Each image field is a *slot*. A new image
is fitted into the slot's box and never moves the layout:

| Fit | What happens |
| --- | --- |
| *Fit whole image* | All of it shows, scaled to fit; the rest of the box stays empty |
| *Fill (crop)* | It fills the box; *Keep* says which part stays (centre, top, left…) |
| *Actual pixels* | One image pixel per pixel of the render, centred and cropped |
| *Stretch* | Squeezed to the box |

The template's choice is set in the Attribute Editor (*Template Field*). An image
that was cropped when the template was made starts as *Fill (crop)*; others as
*Fit whole image*. In the form, each image can use another *Fit* and *Keep*. With
*Fill (crop)*, drag inside its well to choose what stays in frame. *Small
images* decides what happens to an image with fewer pixels than its place in the
render needs: enlarge it with a red **LOW RES** badge on the board (never in the
export), enlarge it quietly, or never enlarge it. *Inputs can't change the fit*
locks a slot (a logo that must always show whole).

**Inputs files.** *Save Inputs…* writes what the form holds to a JSON file;
*Load Inputs…* fills the form from one. Pipelines and scripts use the same files:

```json
{
  "defaults": { "fit": "cover" },
  "Title": "Hero Rifle v013",
  "Artist": "A. Kim",
  "Hero": "renders/rifle_beauty.exr",
  "Detail": { "image": "renders/detail.png", "fit": "contain", "anchor": "top", "focus": [0.5, 0.3] },
  "Turnaround": ["turn/000.png", "turn/090.png", { "image": "turn/180.png", "name": "Back" }]
}
```

- A field's value is text, or an image path (relative paths are relative to the
  JSON file). An image can also be an object with `fit` (`contain`, `cover`,
  `actual`, `stretch`), `anchor` (`center`, `top`, `bottom`, `left`, `right`,
  `top_left`…), `focus` (`[x, y]` from 0 to 1: the point to keep in frame when
  cropping) and `upscale` (`warn`, `allow`, `never`).
- Each setting comes from the most specific place that gives one: the item
  itself, then `defaults`, then the template's slot, then the built-in default
  (*Fit whole image*, centred, warn). A locked slot keeps its own fit.
- A grid is a list of images. Each can be a path or an object with `name` (its
  caption), its own settings, and other words for other `{{tokens}}` in the
  caption. `{"defaults": {...}, "items": [...]}` gives the grid's own defaults,
  which sit between the file's `defaults` and each item. An empty list hides the
  grid.
- **Several templates in one board** (a horizontal and a vertical sheet, say):
  a field name fills every template that has that field. To give one template
  its own value, put the template's name (its render area's title) in front:
  `"contact_sheet_v.front": "front_tall.png"`, or group them in a section:
  `"templates": {"contact_sheet_v": {"front": "front_tall.png", "defaults": {...}}}`.
  A template's own value **always wins** over the shared one, even when the
  shared one is filled later; `null` in the template gives it back the shared
  value. Image settings go, from least to most specific: the slot → shared
  `defaults` → the shared item → the template's `defaults` → the template's
  own item. In a spreadsheet, a `contact_sheet_v.front` column does the same.
- Fields left out keep what they show, and `null` puts a field back to its
  sample. A mistake (an unknown field, a misspelt fit, a missing image) changes
  nothing and says where it is, for example `Hero.fit: 'cropp' is not one of …`.
- **From the command line** (no window, nothing saved to the board):

  ```bash
  python -m pixelref render board.pxref --inputs trinity.json --inputs morpheus.json --out renders
  python -m pixelref render board.pxref --sheets cast.json          # JSON, CSV or TSV: many sheets
  python -m pixelref render board.pxref --folder shots/             # a sheet per folder
  ```

  Each `--inputs` file is one sheet, named after the file (`trinity.json` →
  `trinity.png`, or `trinity - contact_sheet_v.png` when the board has several
  templates). `--template NAME` renders only that template (repeatable),
  `--format png|jpg|tif` picks the format, `--name "{{asset_name}} v{{#}}"`
  names sheets that don't say `"file"`, and `--check` only checks the inputs.
  Every sheet is checked before anything is written; a problem prints where it
  is and exits with status 1. Relative image paths are relative to the file
  that names them. A worked example is in `examples/templates/`.
- **EXR images and colour.** An image's input can also set how an EXR is
  shown: `colorspace` (OCIO input colour space), `exposure` (stops, −20 to 20),
  `gamma` (0.1 to 5), `layer` (an AOV; `""` is the beauty) and `channel` (`rgb`,
  `r`, `g`, `b`, `a`, `luma`), plus its matte: `matte_layer`, `matte_channels`
  (`"1-r-g"`…), `matte_invert` (true/false) and `matte_mode` (`multiply`,
  `replace`), in the same places and order as `fit` (`defaults`
  included). What the inputs leave out comes from the slot: the EXR settings the
  designer gave its image, its matte included. Changing them by hand on a slot changes the slot.
  A colour space the OCIO config doesn't have is an error before anything changes.
- **Colour in renders.** EXRs render through the board's colour view: OCIO
  when colour management is on (the board's saved colour settings, else your
  preferences, else `$OCIO`), otherwise the built-in linear → sRGB view. Renders
  are display-referred 8-bit images. `python -m pixelref render` can set the
  view for one run, changing nothing you keep: `--ocio CONFIG` (a path or
  `ocio://default`), `--display`, `--view`, `--look`, `--input-colorspace` (the
  default for images without their own) or `--builtin-color`. The run reads a
  copy of your preferences and doesn't add the board to your recent files.
- **A render remembers its inputs.** A template's PNG renders (Export, Batch,
  the command line) carry the inputs that made them, with image paths relative
  to the PNG. Load Inputs…, the Batch table's Load… and `--inputs render.png`
  take such a PNG and make it again. Programs that re-save the picture drop the
  inputs. Other plugins can add their own data to render-area PNGs through the
  `render_area.png_chunks` extension point.
- Scripting: `pxcmd.templates.make / fill / fill_file / fields / inputs /
  save_inputs / reset / set_slot / rename_field / set_text_fields / clear_fields /
  instantiate`, and for batches `read_sheets / folder_sheets / check_sheets /
  save_sheets / export_batch`.

### Editable PNGs

PNG exports also carry the exported objects inside the file (*File → Embed
Editable Scene in PNG Exports*, on by default). Drag such a PNG back onto a board
and the original, editable objects appear where you drop them: images, notes,
shapes, groups, links, effects and their transforms, as one undo step. Hold
`Shift` while dropping to add the flat picture instead. PNGs without embedded
data, and every other image, import as before.

- Exporting the selection embeds just the selection; with nothing selected the
  whole board is embedded.
- Images are embedded in full, linked files included, so the PNG works without the
  original files. **This can make exported PNGs much larger than the picture
  they show**; turn the setting off for a plain, small PNG (JPEGs never carry
  a scene).
- Other programs show the PNG normally. Re-saving it in an image editor
  usually drops the embedded scene.
- Not carried: scene-level settings (canvas background, saved workspaces) and
  linked movies (a movie needs its file on the importing machine). Linked
  file paths are never imported.
- A PNG whose embedded data is damaged, from a newer version, or over the size
  limits is imported as a flat image instead, and the status bar says why.

## Files, autosave and recovery

- Scenes are `.pxref` files (readable JSON; `.json` files open too). See
  [file-format.md](file-format.md).
- **Opening other files.** Images, movies, 3D models and Markdown files can be
  opened with pixelRef too: see
  [Opening files with pixelRef](#opening-files-with-pixelref).
- **Recent files and the start panel.** Every save stores a small picture of
  the board in the file. On an empty board (at start-up, or after *New*) each
  canvas shows a start panel with the pixelRef version, *Open…* and your recent
  files as cards with their thumbnails, names, folders and dates (the tooltip
  has the full path and time). Click a card to open it. The panel is glass in
  front of your latest board's picture; point at a card to see its board there.
- **Finding the file.** *File → Copy File Path* and *Copy Folder Path* put the
  open scene's full path, or its folder's, on the clipboard; *Open Containing
  Folder* shows that folder in your system file browser. They are greyed out
  until the scene has been saved.
- **Auto-refresh.** pixelRef watches the open file for changes made outside
  it (another copy, a sync tool, a script). *File → Preferences → When the File Changes*
  picks the behaviour: *Notify When Changed* (default) shows a toast at the
  bottom of the board with a **Reload** button; *Reload Automatically* reloads
  at once; *Manual Only* turns watching off. *File → Reload from Disk* (**F5**)
  reloads on demand in any mode. Unsaved edits are never discarded silently:
  reloading asks first, and saving over a file that changed on disk asks too.
  If the file is deleted or moved, your open copy is kept and the toast offers
  **Save** to write it back.
- **The Files panel.** It lists every board open in this window, Untitled ones
  included. The board you are on is highlighted; an orange dot and the word
  **Unsaved** mark each board with changes that aren't in its file. *Save All*
  saves them in one go (Untitled boards ask for a name). Right-click a board to
  close it, give it a colour label or move it to another window; drag to change
  the order. A file that has gone missing shows a warning sign and can be
  pointed at its new place with *Locate File…*.
- **Switching boards.** Hold `Ctrl` and press `Tab` for a pop-up with a picture
  of each board, last used first; keep pressing `Tab` to step on (`Shift+Tab`
  back) and let go of `Ctrl` to switch. One quick `Ctrl+Tab` goes back to the
  board you came from. The arrow keys, `Enter` and a click work too; `Esc`
  cancels. Boards you leave keep their unsaved changes: nothing asks.
- **Closing and reopening.** `Ctrl+Shift+W` closes the current board and
  *File → Close All Boards* (`Ctrl+Alt+W`) closes them all, without a question.
  Closed boards move to the **Closed** list at the bottom of the Files panel.
  Ones with unsaved changes stay at its top, marked, until you reopen, save or
  discard them; a notice offers **Save** as you close them. *File → Reopen
  Closed Board* (`Ctrl+Alt+O`) brings back what you closed last; a click brings
  back any of them, with its changes, still marked as unsaved. *Discard Unsaved
  Changes…* goes back to the saved file. It asks first.
- **Several windows.** *File → Open in New Window* moves the current board,
  unsaved changes included, to a window of its own. Each window has its own
  boards, and a board is open in only one of them: opening it anywhere else
  shows the window that has it. The Files panel and the `Ctrl+Tab` pop-up list
  the other windows' boards too. Click one to go to it; right-click to *Move to
  This Window*, or use *Move to Window* on one of your own.
- **Closing windows.** Closing one of several windows means you are done with
  it: its boards go to the Closed list and the window doesn't come back.
  Closing the last one, or *File → Quit All Windows* (`Ctrl+Alt+Q`), keeps the session: the
  next start brings every window back in its place, with its boards and their
  unsaved changes.
- **Session Resume.** That is *File → Preferences → Resume Last Session on
  Launch*, also a checkbox on the start panel, on by default. With it off,
  pixelRef starts empty and the boards of the last session are in the Closed
  list. Only the board you were on is loaded at the start; the others load when
  you go to them.
- **Autosave and recovery.** Unsaved work (images included) is written to a
  recovery copy every minute, one per board, and whenever you switch away from
  or close a board, so a crash cannot lose it. After a crash, the next start
  offers every board with recoverable work in **one dialog** (tick the ones to
  restore; *Discard All*; or *Decide Later*, which puts them in the Closed
  list). Restored boards come back as unsaved work, never written over the file:
  if the file changed on disk since, the dialog says so. If one of several
  windows crashes, its boards appear in the Closed list of the others. A copy
  that cannot be read is set aside in the `corrupt` folder next to the recovery
  files instead of being deleted.
- **About pixelRef…** in the canvas context menu shows the app, Python and Qt
  versions.

### Opening files with pixelRef

Give pixelRef any file a board can hold, on the command line
(`pixelref photo.png clip.mov`) or, in Windows, with right-click → *Open with* →
pixelRef:

| Kind | Types | Stored as |
| --- | --- | --- |
| Images | png, jpg, jpeg, webp, gif, bmp, tif, tiff | embedded or linked, as *Embed New Images in Scene* says; files with a numbered name (`IMG_0001.jpg`) are always linked |
| HDR images | exr, hdr, pic, pfm, dpx, cin | exr and numbered frames linked; otherwise as *Embed New Images in Scene* says |
| Image sequences | numbered frames of any type above | linked |
| Movies | mp4, mov, m4v, avi, mkv, webm, wmv | linked |
| 3D models | obj, glb, gltf, stl, ply, abc | as the 3D plugin's own embed setting says |
| Markdown | md, markdown | text in the board |

A type opens only while the plugin that reads it is switched on. The command
line also takes a folder (its contents, as when dropped) and a sequence pattern
(`shot.####.exr` or `shot.%04d.exr`).

- **Where the files go.** If pixelRef isn't running, they open on a new untitled
  board. If it is running, or Session Resume brought a board back, *File →
  Preferences → File Opening* decides: *Current Window* adds them to the open
  board as one undo step, without moving the view; *New Window* opens one new
  window with all of them. They never replace a board. With a board on the same
  command line, the board opens first; if you cancel that, the files aren't added
  either. While a dialog is open, files wait until you have answered it.
- **A quick look leaves nothing to save.** An untitled board made only by
  opening files closes without a save prompt until you change it or add more.
  With Session Resume on it comes back at the next launch, still with nothing to
  save; one in a *New Window* window doesn't.
- **Sequences.** Several frames, a folder of frames or a pattern become one
  sequence. A single numbered frame with its neighbours beside it depends on the
  type: HDR types (exr, dpx…) open as the whole sequence; others (png, jpg…) open
  as a still, and a notice offers *Open as sequence*, because cameras number
  their files too. A version number isn't a frame number: `comp_v003.exr` opens as
  a still with the same offer, `shot_v003.1001.exr` as its sequence. With *Dropped Frames Become Sequences* off, frames are always
  stills.
- **PNGs exported with an editable scene** add that scene, as when dropped
  (see [Editable PNGs](#editable-pngs)).
- **Windows *Open with*** needs pixelRef set up in Windows: the installer does
  it, or use *Help → Windows Integration…*. pixelRef doesn't take over as the
  default app for any of these types.
- **Linux *Open with***: `linux/install-desktop.sh` in the `.tar.gz` sets up the same for
  your user. macOS has the command line only.
- **Known limit:** opening several files at once from Explorer while pixelRef
  isn't running can give several windows, because Windows starts pixelRef once
  per file. Start pixelRef first, or give all the files on one command line.

## Snapshots and the edit trail

**Snapshots** are safe points you take on purpose and can go back to.

- *File → Take Snapshot…* (**Ctrl+Alt+Shift+S**) records the whole board
  with an optional label, your account and the time. Snapshots are stored
  inside the `.pxref` file, so they travel with the board.
- *File → Snapshots* opens the panel. It lists each snapshot with a picture,
  its author, time and size, and the total they add to the file. From there:
  - **Restore** puts the board back as it was. A "Before restoring…"
    snapshot is taken first, and Ctrl+Z undoes the restore.
  - **Rename** and **Delete**. Images that only a deleted snapshot used are
    dropped from the file on the next save.
- *File → Export Clean Copy…* saves the board without snapshots, and
  optionally without the edit trail, for sending to someone outside.

**The edit trail** shows, for each item, who edited it, when and how. It
records the kind of edit, not the values: "STUDIO\tom ✓ · moved ×6 ·
14:32 today".
- It is in the Attribute Editor's *Edit trail* section. With several items
  selected, their trails are merged.
- Repeated edits of the same kind within a minute make one line.
- Each item keeps its last 50 entries, plus the one that created it.
- Undo doesn't erase entries; it adds "undone".

## Board Library

The Board Library is your own catalogue of boards: bins and sub-bins, tags,
notes and colours, across every folder and drive. It holds **boards only**,
not images. Every saved board carries a stable ID in its file, and the library
knows boards by that ID, so moving or renaming a board in your file manager
doesn't lose it: the entry heals the next time the board is opened or saved.

**The panel** (`Alt+B`, or *File → Library → Board Library*):

- **New Board** (the **+** beside the search box, right-click → *New Board* /
  *New Board Here*, or *File → Library → New Library Board*) makes an empty
  board, saves it and opens it at once, with no file dialog. It goes into the
  selected bin, else Unsorted, and its file is kept in the library's own
  folder, which the library backs up. It gets a name by itself (`F2` renames
  the board and its file); from then on `Ctrl+S` saves it like any other board.
- **Where a board's file is.** A board kept in the library's own folder carries
  a small gold **books** mark; one you saved somewhere else and added to the
  library carries a grey **sheet**. The mark is on the right of each row, on the
  boards of the Library Map, and in the Files and start panels, where a board
  kept in the library says *Board Library* instead of its folder.
- **Renaming** a board that is kept in the library (`F2`, or right-click →
  *Rename*) renames its file too, also while it is open, with its unsaved
  changes. If the name is taken the file gets a number (`Knight 2.pxref`).
  `Ctrl+Z` in the panel gives both their old name back. A file you saved
  elsewhere keeps its own name: only its name in the library changes.
- **Bins** come first. A board can sit in several bins at once: `Ctrl`-drag it
  onto another bin to place a clone (renaming it renames every row). Plain
  drags move boards between bins and move bins into other bins.
- **Unsorted** collects the boards you save that aren't filed yet; boards not
  opened for 60 days fold into **Older**. **Missing** lists boards whose file
  isn't where the library last saw it: right-click → *Locate…* (or *Locate
  Missing Boards…*) finds them in a folder by their ID.
- Drop board files or folders from your file manager onto a bin to add them.
  The Files panel's right-click menu has *Add to Library* and *Show in
  Library*. *Dismiss* (on an Unsorted board) removes it and never adds it
  again by itself.
- **Double-click** a board to open it. **Drag it onto a canvas** for a menu:
  *Open*, *Import Here*, or *Apply as Template* (for template boards).
- The strip under the tree edits the selected board's or bin's **tags** and
  **note**; right-click for *Colour*, *Icon*, *Tags…* and *Note…*. A bin's
  tags count for every board filed under it. *Show on Start Panel* puts a
  bin's boards on the start panel.
- *File by Disk Folder* (right-click Unsorted) makes bins that mirror your
  folders and files the boards there.
- `Ctrl+Z` in the panel undoes the last library change (up to 50), separately
  from the board's own undo.

**Search** (the box at the top). Every term must match; case doesn't matter.
A plain word looks at the library's fields and inside boards.

| Term | Finds boards… |
| --- | --- |
| `knight`, `"red armour"` | with the word or phrase in their name, path, note, tags or contents |
| `#hero` | tagged `hero`, or filed in a bin tagged `hero` |
| `name:`, `note:`, `path:refs/chars` | with it in that field |
| `lib:knight` | matching only the library's fields |
| `in:knight`, `in:#marker` | matching only what's inside the board (element names, tags, notes, text) |
| `bin:art` (`bin:` alone: filed anywhere) | filed in or under a bin whose name contains it |
| `missing:` (`missing:no`) | whose file is missing (or not) |
| `unsorted:` (`unsorted:no`) | in no bin (or in one) |
| `opened:7d`, `-opened:60d` | opened in the last 7 days (`h`, `d`, `w`, `m`, `y`), or not for 60 |
| `color:red` | with that colour |
| `-term` | leaves out what matches |

Searching inside boards uses an index of their contents, made when a board is
opened or saved. *Rebuild Search Index* (right-click empty space in the panel,
or *File → Library*) reads every library board in the background, including
ones never opened.

**Smart bins** are saved searches: *New Smart Bin…* shows a live count while
you type the search, and the bin always lists what matches.

**The Library Map** (*Window → Library Map*) shows the same library as a
radial graph: bins branch out from the centre with their boards around them.
It shares the panel's selection. Fold a bin with its **±**, double-click a bin
to focus on it, drag a board onto a bin to file it (`Ctrl`-drag places a
clone), and drag a board out onto a canvas like from the panel.

**Safety.** Board files are never deleted or rewritten by the library (it only
renames the files in its own folder, when you rename the board); only
the organisation lives in its database, and that is protected in layers.

- **Recently Removed** (*File → Library*): removed boards, bins and
  placements can be restored for 30 days, then they are emptied automatically.
- **Backups** are taken at startup (when the library changed), once a day,
  and before bulk changes, restores and imports. The last 10 are kept, then
  one a day for a week and one a week for 8 weeks; each also writes a plain
  JSON export. *File → Library → Library Backups…* lists them with their board
  and bin counts and whether they pass their check, and offers *Restore* (the
  current library is backed up first), *Back Up Now*, *Export JSON…*, *Import
  JSON…* (replace or merge), *Check Library* and *Open Backup Folder*.
- **Boards made in the library** are backed up too: at startup, once a day and
  with *Back Up Now*, each one that changed is copied to `backups/boards/`. The
  last 3 versions are kept, then one a day for a week and one a week for 4
  weeks. If such a board's file goes missing, right-click it → *Restore from
  Backup*. Removing it from the library keeps its file. Boards saved anywhere
  else are not copied.
- **Recovery.** If the library database is damaged, pixelRef sets it aside
  (never deletes it), rescues what it can, compares that with the newest good
  backup and uses the more complete one. A dialog says what it used, from
  when, and what may be missing. If the library file is simply gone, the
  dialog offers to restore the newest backup.
- **Rebuild from Folders…** is the last resort: it scans the folders you pick
  and re-adds every board (into Unsorted); with a JSON export (the newest
  backup's is filled in) it puts bins, tags and notes back by ID.
- **Copies with the same ID.** A board copied in your file manager carries the
  original's ID. Opening the copy keeps the library entry on the original and
  asks whether to give the copy its own ID; *Give It a New ID* marks the copy
  changed, and saving it adds it to the library as a board of its own.

**What is stored where.** The library lives in pixelRef's data folder, in
`library/`: `library.sqlite` (the library), `cache.sqlite` (thumbnails and the
search index, rebuilt if lost), `boards/` (the boards made in the library,
ordinary `.pxref` files) and `backups/`. Board files get nothing but
their ID, so sending someone a board never shows your bins or tags. Only one
pixelRef window writes the library; another opened at the same time shows it
read-only. Settings (`plugins/library/…` in pixelRef's settings):

- `PIXELREF_LIBRARY_DIR` (environment variable) or `location`: another
  library folder. Keep it out of cloud-sync folders; backups can go there.
- `backup_dir`: where backups go (a NAS or cloud folder is fine).
- `auto_add_on_save` (on) and `auto_add_on_open` (off): which boards land in
  Unsorted by themselves.
- `excluded_folders` (a list) and `exclude_temp` (on): folders whose boards
  are never added. The recovery folder is always excluded.
- `unsorted_days` (60): when boards move from Unsorted into Older.

## Working together on a shared board

Several people can edit one board at the same time over the local network.
One of them, the **manager**, has the copy of pixelRef that saves the file.
See [collab.md](collab.md) for how it works.

- **Start:** click "○ Start sharing" at the bottom right of the status bar.
  The board is shared at once and you are its manager; the message that
  confirms it has **Share code…**. *File → Collaborate → Share This Board…*
  does the same but can also set a password. Opening a board does not share
  it, unless you turn on *Collaboration Settings → Share boards I open*.
- **Join:** open the same board from the shared folder. Nothing pops up:
  the status bar shows "● dan-choi on this board · Join". Click it and choose
  **Join**; until then your copy is read-only. The same menu lists live boards
  in the folders of your recent files ("· 2 live nearby" in the status bar),
  each with **Join**, which opens and joins it in one click.
  For someone who can't open the file, use *File → Collaborate → Join with Code…* and
  paste the code.
- **Editing:** everyone's edits appear for everyone as they happen.
  - Dragging an item holds it: others see your name on it, and their drags
    on it snap back until you let go.
  - For quick edits to the same property, the last one wins.
  - **Ctrl+Z** undoes only your own edits.
- **Saving:** anyone's **Ctrl+S** saves the board through the manager's
  app, and everyone sees "Saved by …". *Save As* elsewhere makes a copy of
  your own.
- **Seeing each other:** everyone's cursor, selection and drags in progress
  show in their colour, but only for people on the same sub-canvas.
- **Ghost pen** (**Alt+G**): draw a quick suggestion that fades after a few
  seconds. On a shared board everyone sees it. It is never saved. Right-click
  a stroke before it fades to keep it as a real pen stroke; Esc clears yours.
- **People:** the status bar shows "● Shared · 3 people". Click it to see
  who is there.
  - The manager can pick **Make manager** on someone.
  - If the manager leaves, the others keep working, and anyone who opened
    the board from its folder can click **Become manager**. The first click
    wins.
- **Settings** (*File → Collaborate → Collaboration Settings…*): your name
  and colour, the port, *Share boards I open*, strict mode and the accounts
  allowed to join.

## Window modes

| Key | Does |
| --- | --- |
| `F10` | Focus mode: only the board on screen, without the window's frame; the mouse at an edge shows the bar that belongs there |
| `Ctrl+T` | keep the window on top of other applications |
| `F11` | only the frame goes, the bars stay: drag an edge to resize, the bar or a view header to move |
| `Ctrl+G` | ghost mode: a translucent window to trace over other applications |
| `Ctrl+Shift+T` | click-through: mouse clicks pass through the window to the application below |

Turning click-through on also keeps the window on top. It turns off by
itself when you switch back to pixelRef (`Alt+Tab`, the taskbar), and the
tray icon turns it off too. Window → **Click-Through Turns Off When
Activated** changes that. Click-through is never saved with a scene.

**Image Info** (`Alt+I`, in View) shows, next to the cursor over an image,
the pixel under it, counted in the image's own pixels from its top-left
corner, wherever the image is cropped, flipped or rotated. It also shows the
image's size (and the size before cropping), how large it is shown, and its
file. When you zoom in far enough, the pixel under the cursor is outlined.

## Scripting

Everything you can do with the mouse is a command, so it can be scripted from
the Script Editor (``Ctrl+` ``), from scripts in your scripts folder, or in
batch mode without a window. See [scripting.md](scripting.md) and the
[command reference](commands.md).

## Your tools palette

The Tools view shows an icon for each tool, with its one-letter key in the
corner. Point at one and its name and key appear in the section's title. The
list button at the top right (or right-click ▸ *Show Names*) shows the names
beside the icons instead. The active tool's options open under its section.

The view is yours to arrange, however many plugins add tools:

- **Right-click a button** to give it a key (*Set Shortcut…*: press the key;
  if something else has it you're asked before it moves), move it to another
  section, or hide it. Hidden tools keep their keys and come back from
  *Show Hidden*.
- **Add Command…** (right-click anywhere in the view) puts any action on the
  palette: a command, one of your scripts or a recorded macro.
- **Customize Palette…** (also at the bottom of the canvas *Tools* menu) lists
  every button: drag to reorder or move between sections, untick to hide,
  double-click a shortcut to change it, make your own sections.
- The canvas *Tools* menu follows the palette's order.
- A plugin installed later puts its tools in the *Tools* section (its buttons
  in *Add*) next to the ones they sit by in the default palette; the rest of
  your arrangement stays. *Reset Palette* goes back to the default (your keys
  stay).

The layout is kept in your settings; keys go to `keymap.toml` like every other
shortcut. Scripts can do the same: `pxcmd.tool_palette.move("tool.pen", "tools", 0)`,
`pxcmd.set_shortcut("tool.pen", "B")`.

## Help and documentation

`Shift+F1` opens the Help browser. It searches every tool, menu item,
command, node type, attribute and section of these guides as you type, and
Enter runs what you found. Point at a tool button or an Attribute Editor row
and press `Shift+F1` to see what it does. In the command search (`Ctrl+K`),
`F1` explains the highlighted entry. Scripts, the terminal and AI agents can
search the same documentation. See [documentation.md](documentation.md).

## Keyboard shortcuts and macros

`F1` edits every shortcut. Any `.py` in the scripts folder becomes a command in
the *Scripts* menu that you can put on a key. *Record Macro* (`Ctrl+Alt+R`,
or the record button in the window bar) saves what you do as a script. `keymap.toml` can also bind command lists,
Python and your own key modes. See [keymap.md](keymap.md).

## Updates

pixelRef can tell you when a newer version exists. About once a day it reads GitHub's public list of
releases in the background; if there is a newer one, a short message says so once, and **Update available**
appears in the status bar until you update or skip it (after a restart too). Click it for the release notes and a
link to download the new ZIP. That is all it does: it never downloads or installs
anything by itself, and your boards and settings are never touched. Nothing is sent about you or your boards.

- **Check for Updates…** (canvas menu) checks right now, even when automatic checks are off.
- **Update Settings…** (command search) turns automatic checks off, chooses *Stable* or *Beta*
  (which includes pre-releases) and shows the last successful check.
- A failed check says so (no connection, GitHub's rate limit, an unreadable answer). It is never reported as
  "up to date", and it never interrupts you.
- Skip a version with **Skip This Version**; the note comes back for the next one.
- Running from source (`python -m pixelref`)? pixelRef only tells you; update with git.
- No internet, or the Updates plugin switched off in Window → Plugins…: pixelRef works the same.

To install a new version, download the ZIP and extract it to a fresh folder, then copy your own files if you
keep any beside the program. Settings kept in the usual per-user folders carry over by themselves. For
keeping everything beside the program, see [Fully portable mode](packaging.md#fully-portable-mode).
Maintainers: [update-architecture.md](update-architecture.md), [update-security.md](update-security.md),
[update-release-process.md](update-release-process.md).

## Plugins

> **Plugins and scripts run with the same access as you.** They can read and
> change your files, use the network and start other programs. Only install
> them from people you trust. See
> [Staying safe with plugins and scripts](security.md), which is also the
> *Safety* tab of *Window → Plugins…*.

*Window → Plugins…* enables and disables plugins at runtime. Nodes of a
disabled plugin's types keep their data and show as placeholders. Plugins
that need Python packages install them from the same window.

- **Find a plugin** by typing in the search box: its name, author, a tag, or
  something it provides (a command, tool or node type). The buttons under it
  show only active, off, built-in or third-party plugins, or the ones that
  **need attention** (waiting for review, failed, conflicting, or doing
  things they didn't declare).
- **Read about a plugin** on its page beside the list: who made it and how
  pixelRef knows (signature, your approval), what it declares it does, what
  it provides, what it needs, what the activity monitor noticed it doing, and
  its own notes. *Open in Help* shows the same in the Help browser.
- **New plugins stay off** until you approve them. Ticking one opens the
  approval dialog, which shows what it says about itself. A plugin whose
  files changed since you approved it stops until you approve it again.
- **Add plugin folders** in the *Sources* tab: a studio share, a folder of
  downloaded plugins. Each folder's policy decides whether its plugins need
  approving, must be signed by a trusted publisher, or (for your own
  development folder) are all trusted. When two folders hold the same plugin,
  its page lists both copies and lets you choose.
- **Trusted publishers** (also in *Sources*): add a publisher's key once, and
  plugins they sign load without asking.

When new or changed plugins wait for review, pixelRef says so at startup.
*Help → Staying Safe with Plugins & Scripts…* opens the safety guide.
See [plugins.md](plugins.md) for writing plugins.
