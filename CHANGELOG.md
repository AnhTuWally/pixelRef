# Changelog

All notable changes to pixelRef are documented here.

## [Unreleased]

## [1.8.4] - 2026-12-27

### Added

- **Glass start screen.** The start screen is glass in front of your latest board, blurred into a glow; point at a recent file and its board takes over. It follows *Glass Look*, and without recent files it glows in those colours.
- **Glass Look.** *File ▸ Preferences ▸ Glass Look…* sets how clear the glass is, from solid to clear, and its colours: six pairs or your own. Text stays readable whatever you pick.
- **Pop-up panels and the colour picker can be moved.** Drag a pop-up by its title row, the colour picker by its edge.
- **Ring menu on right-click.** The canvas menu opens as glass rings around the pointer: categories first, always in the same directions, their entries one ring further out. Click your way outward. Move straight across the wheel to reach the other side of an open ring: it closes only where you stop. Right-drag still pans. Just type, or press `Ctrl+K`, to search every command: the matches show in the rings. The glass is clear and lit: colours show through it, its edges bend what is behind them, and a light follows the pointer. Pieces fan out as a ring opens, and the one you choose lights up. Every other menu, floating panels, pop-ups, the quick-edit bar, the agent prompt bar and board messages are made of the same glass. *View ▸ Radial Right-click Menu* switches back to the list for good.
- **Focus mode** (`F10`): only the board stays on screen, without the window's frame. Tools and shortcuts keep working, and the mouse at an edge brings up the bar that belongs there, over the board. `F10` again brings everything back as it was. It is the first entry under *Window*; *Frameless Window, Keep Bars* (`F11`) takes off only the frame.

### Fixed

- **pixelRef could freeze or crash, rarely, while images were loading.** Python's memory clean-up could run on a background thread and destroy parts of the interface there. It runs on the main thread only now.
- **A linked file that is rewritten right after pixelRef read it is no longer mistaken for the old one.** On Windows, a file with the same name and size but other content could be accepted as the missing one.
- **The right-click menu no longer gets slower the longer pixelRef runs.** Every opening left its menu in memory; it is now deleted after use.
- **Updates are no longer blocked without a word by programs still using pixelRef's folder**, such as an AI app's `pixelref-cli.exe mcp` or another pixelRef window. *Update & Restart* names them first and can close the AI connections for you. Files that are in use for only a moment are waited for, and an update that fails says why.
- **Files you added to a version that was then undone are no longer deleted.** When an update was rolled back, the next update attempt removed the undone version's folder with everything in it. Now it stays if it holds anything of yours, in `.pixelref-update/staging`.
- **Exporting a PNG says when a linked image is missing.** The warning that an image could not be embedded in the file was replaced at once by the *Exported* message; now the message includes it.
- **Frame Notes comes back when it is switched off and on again**, also after switching Playback or Images off and on. It stayed off with an error until pixelRef was restarted.
- **pixelRef no longer leaves small icon folders (`pixelref_ui_…`) in the temp folder** when it crashes or is ended by the system. They are deleted at a later start, once they are a day old.

### Changed

- **Quieter title bars.** A view's title bar shows its name; the menus and buttons come when the mouse is on it.
- **The minimap shows only while you navigate.** It comes when the view pans or zooms and goes a moment later, unless the mouse is on it. The map button still turns it off altogether.
- **Fewer pop-up messages.** Plain confirmations (*Copied*, *Saved preset*, *Undo*…) go to the status bar. Errors, and messages you can act on, still appear on the board.
- **Dragging a big selection is much smoother.** From 150 items up, the selection moves as one picture and the items follow when you let go. Links to items that stay behind catch up then too.
- **A calmer sidebar.** Outliner and Files share one section as tabs, which leaves more room for the Attribute Editor. Drag a panel's title onto another section to put them together, or drag a tab below its title row to give it a section of its own (also in the right-click menu).
- **Fewer icons on the window edge.** Pages and Snapshots are behind a **⋯** button until you open them. Scopes and the Markdown Editor are opened from the board (right-click, `Ctrl+Shift+H` and `Alt+E`), so they are no longer listed there. Right-click an icon and use *Keep on the Window Edge* to choose which stay.
- **Attribute Editor: sections an item doesn't use wait behind a *More* row** (Backdrop, Click Action, Note, Metadata, Pose history and Edit trail). They come out for items that use them, and one you open stays.
- **Attribute Editor: less to scroll.** An image's grade fields are folded under *Grade* unless it has a grade or you open them; the *Reset* buttons for the crop and the transform show only when there is something to reset. *Copy Attributes* and *Paste Attributes…* are in the right-click *More* menu (`Ctrl+Alt+Shift+C` / `V`), no longer in the editor too.
- **pixelRef starts faster**, by about a sixth, and a little more when started with `launch_pixelRef.py`. Parts that only some boards need, such as the scopes' maths and the update installer, load when they are first used.
- **Smoother canvas on big boards.** Zooming, hovering and moving with many items selected take less work per frame. The minimap redraws a little at a time instead of stopping the canvas for a moment after each pan or zoom.
- **Big boards open faster**: items are made with less work, and the Outliner's rows and the search for missing files wait until the board is on screen.

## [1.8.3] - 2026-12-23

### Fixed

- **Windows: two pixelRef windows can no longer freeze each other.** When both looked for other windows at the same moment, each waited for the other to answer and neither ever did. A window that hangs no longer holds up the others either.
- **Outliner: no more crash after closing a view** in which you had last pointed at a locked item.
- **Agent panel: no more crash** when the command that checks your quota can't start and the panel closes right away.

## [1.8.2] - 2026-12-22

### Added

- **Board switcher.** Hold `Ctrl` and press `Tab` to see a picture of every open board, last used first; let go to switch. One quick `Ctrl+Tab` goes back to the board you came from.
- **Files panel: see what needs saving, and get closed boards back.** Boards with unsaved changes carry an orange dot and the word *Unsaved*, and *Save All* saves them in one go. Untitled boards are listed too. Closed boards go to a *Closed* list; the ones with unsaved changes stay there, marked, until you reopen, save or discard them.
- **Reopen Closed Board** (`Ctrl+Alt+O`), **Close All Boards** (`Ctrl+Alt+W`) and **Discard Unsaved Changes…** in the File menu.
- **Several windows with different boards.** *Open in New Window* moves the board to a window of its own, unsaved changes included. The Files panel and the switcher list the boards of every window, and boards can be moved between windows. A board is only ever open in one window.
- **See which boards are kept in the Board Library.** They carry a gold books mark, and boards saved elsewhere a grey sheet, in the library, the Library Map, the Files panel and the start panel.
- **Quit All Windows** (`Ctrl+Alt+Q`) closes every window; the next start brings them all back in their places, with their boards.
- **Linked images: one picture, many looks.** Several images can share a picture: replace it on any of them, or fill the template field among them, and all of them show the new one in one undo step. Each keeps its own EXR layer, exposure, colour, crop, effects, place and size. *Duplicate Linked* (`Alt+D`) makes a linked copy; right-click *Image ▸ Link to Source* links images already on the board, with *Select Linked* and *Unlink* beside it.
- **Agent panel: Clear message** (the eraser button above the terminal, or `Ctrl+Shift+Backspace`) empties the message you are typing, for example after pasting something by accident. It isn't sent, and a working agent isn't interrupted.
- **Talk with the agent about the board you have open.** It can read your board, add to it, and move, change or remove anything that isn't locked, without you selecting it first. Each change is one undo step.
- **Agent board button** in the Agent panel: opens the session's own board, where the agent keeps its plans and ideas and what it read and changed. *Back to my board* returns you to yours.
- **Plugins**: the `file.unlisted` extension point keeps a plugin's private boards out of the Files list, Recent Files and the saved workspace.

### Fixed

- **Unsaved changes kept from an earlier session can no longer be missed or written over.** Changes that belonged to no open board, and boards you chose to *Decide Later* about after a crash, used to appear only in a passing notice; dismissing it and then editing the board replaced them. They are now in the Closed list, marked as unsaved, and opening the board brings them back.
- **Files panel: the unsaved mark no longer disappears** when a file is opened or closed, or the list changes in another way.
- **Link to File… offers EXR files** (and every other image format pixelRef reads).
- **Agent panel on Windows: pasting several lines no longer sends each line as its own message.** The text stays in the message box until you press Enter.
- **Closing a canvas view no longer breaks the board while the Agent panel is on.** Afterwards, dropping an image sequence failed with an error and was undone, and the agent's *Agent read* entries piled up as plain notes in one spot. The prompt bar now moves to another view and keeps what you typed.
- **Agent panel on Windows 10: the mouse wheel scrolls the conversation**, so you can read a long plan before you approve it. Claude Code starts in its classic mode there, because Windows 10's terminal passes no mouse input to its full-screen mode.
- **Agent panel: clicking a full path opens the file.** Paths like `C:\work\plan.md`, `C:/work/plan.md`, `\\server\share\plan.md` and `~/notes/plan.md` are links as a whole, not just their file name.
- **The agent no longer loses its connection to the board when a second pixelRef runs.** Each one now has a connection of its own, and if the connection file does go missing, the agent is told that rather than that pixelRef isn't running.
- **`pixelref render` on Windows no longer crashes as it finishes** when the Agent panel is switched on. The images were written, but the command reported a failure to the script or farm that ran it. `pixelref docs` crashed the same way.
- **After `/clear` or `/resume` in the agent's terminal, what the agent adds belongs to the conversation you are in.** Its notes, recap and *You added* list used to go to the one it was started with, and *Rebuild* waited for a recap that never came.
- **Looking something up in the documentation no longer disturbs the agent's connection.** The docs and render commands, and the agent's own docs lookups, no longer listen for agents as if they were a pixelRef window.
- **An agent working in a folder with another copy of pixelRef's source uses the pixelRef that started it**, not that copy.
- **Agent panel on Windows: the terminal works when pixelRef is started with its output redirected**, for example from a script that writes a log. The agent used to run without a terminal there.
- **Agent panel on Windows: your own Claude Code status line keeps its accents and symbols**, which could come out garbled.
- **Agent board on Windows: a search of the whole project is logged with the same kind of path** as everything else the agent reads.
- **Agent boards no longer clutter the Files list and Recent Files.** Ones already listed there are hidden; the boards themselves are kept (*Sessions ▸ Open board*).

### Changed

- **Closing, switching and opening boards no longer ask about unsaved changes.** The changes are kept with the board, and are still marked as unsaved when you come back to it, also after a restart.
- **`Ctrl+Shift+Tab` goes backwards in the board switcher.** It used to go to the next file in the Files panel's order; that is still there as *Next Open Board*, without a key.
- **Renaming a board that is kept in the Board Library renames its file too**, also while it is open. Undo in the library gives the file its old name back. Files saved elsewhere keep their own name.
- **Starting an agent session leaves your board open** instead of switching to a new one. The agent board is made only when it is first needed.
- **Agent panel: Ctrl+C and Ctrl+V copy and paste.** Ctrl+C copies the selected text, and still interrupts the agent when nothing is selected. Ctrl+V pastes text, the paths of copied files, or a copied picture in agents that accept one. Ctrl+Shift+C, Ctrl+Shift+V and right-click work as before.

## [1.8.1] - 2026-12-20

### Added

- **Agent panel** (Linux for now; off by default, *Window ▸ Plugins… ▸ Agent panel*): your own Claude Code runs in a docked terminal beside the board, in the project folder you choose, with your login, settings, skills and permissions. pixelRef attaches its board tools and hooks to that session only, so your own Claude Code setup is never changed. A strip above the terminal shows how full the conversation is.
- **Agent board**: one board per project in the Board Library (*Agent – <folder>*), a labelled section per conversation. The agent puts code from your files, notes, Markdown, images and links there, links and groups them, frames what it is talking about and can look at the board. Its items carry a small *AI* badge and become yours as soon as you move or edit them; each agent change is one undo step. What you select goes along with your next message, so you can point at things.
- **Context areas**: each conversation's section has *You added* (drag cards in to give them to the agent), *Agent read* (every file, search and web page it reads, logged as small cards) and *Set aside* (what it should stop relying on). Only short summaries and the changes since your last message are sent. Items the agent hasn't used for a while dim and can be set aside in one click, files that changed since it read them are marked *changed*, and the agent can suggest items to add or set aside, which you accept or dismiss.
- **What's really in the conversation**: pixelRef reads the conversation's own transcript, so *Agent read* shows everything the agent looks at, whatever tool it used: shell commands like `cat`, `sed -n` and `grep` included, as well as other MCP tools. Each card says how much of the context window it really takes. Claude Code's own saved outputs get no card, and files outside the project folder are dimmed. A new *Agent changed* area holds a card per file the agent edited, with its changes as a diff: select one and say "revert this". Subagents get a card listing what they read. The agent's plan and task list appear as cards that update themselves, and compactions are marked. Each area's title says how many tokens it holds (*Set aside* shows what is still in the conversation), and the bar in the Agent panel is split by what fills the window, while *Rebuild* says how much a fresh start frees. Beside the bar, *cache 99%* shows how much of the latest reply came from the prompt cache; it turns into an amber *cache cold* once the cache has expired (hover it for the tokens and the time left). *Agent read* and *Agent changed* are compact lists, one line per file (name, folder, lines, tokens, how often), biggest first with a bar showing each one's share; the top 12 show, the rest behind *+N more* (right-click ▸ *Agent* ▸ *Show All Rows*), so the Context row no longer grows into a tower. Right-click a card to *Expand into Card* (the lines read, or the diff), *Ask Agent to Read Again* or *Select Cards from the Same File*. Code blocks can show diffs. `/clear` in the terminal starts a new section that keeps your *You added* items.
- **New session, Rebuild and Resume**: *New session* starts a fresh conversation that keeps your *You added* items; *Rebuild* first has the agent write a recap (decisions, current state, open tasks), kept on the board and handed to the new session, and is highlighted once the conversation is half full; right-click an older conversation's section and choose *Resume this Conversation* to continue it. When Claude Code compacts a conversation, it is told to keep what you added and drop what you set aside.
- **Agent layout tools**: the agent can read where every item in its section is and how big it is, move items and arrange them in rows, columns and grids by their real sizes (rows no longer land on top of each other), set a card's width, maximum height and accent colour, frame items in titled, coloured backdrops, and draw coloured links routed around the cards in between. Cards are named after their titles, deleted names aren't reused, removing a card says which links went with it, many changes can go in one request as one undo step, and snapshots of tall items stay readable. If pixelRef is slow to answer, the request is tried once more without ever making an edit twice.
- **Code blocks** have a *Max height* (longer code fades out at the bottom) and an optional accent stripe.
- **Agent sessions**: *Sessions* in the Agent panel lists the project folder's earlier sessions, including Claude Code sessions started outside pixelRef. Read any of them back (recap and conversation) and resume it, frame its section, or take it off the list.
- **Make EXRs transparent with their mattes**, like a matte in Nuke, so a render area's background shows through a render's backdrop. Right-click an EXR ▸ *Image ▸ Make Transparent…*, then click the backdrop, the floor or any part a matte layer covers (hovering highlights it first; Shift+click brings a part back). The EXR View section shows the matte channels as pictures to click, and *Advanced* takes any expression (`1-r-g`…), invert, and multiply or replace. The matte is read from the linear values before the colour view, and works on screen, in render-area exports, in templates (inputs can set `matte_layer`, `matte_channels`, `matte_invert` and `matte_mode`) and in `pixelref render`. From a script: `exr.make_transparent`, `exr.set_matte` and `exr.clear_matte`.

## [1.8.0] - 2026-12-17

### Added

- **Linux downloads**: an AppImage (one file, nothing to install) and a `.tar.gz` (for shared drives and portable mode), for Ubuntu 22.04, Debian 12, Rocky/RHEL 9 and newer, Fedora and Arch. `linux/install-desktop.sh` in the `.tar.gz` adds pixelRef to the applications menu and opens `.pxref` boards with it. The downloads come with signed checksums (`SHA256SUMS-linux`).
- **Linux: new versions are announced** in the status bar, like on Windows. pixelRef opens the release page and doesn't install them itself.

## [1.7.7] - 2026-12-17

### Added

- **Open any supported file with pixelRef**: `pixelRef photo.png`, `pixelRef clip.mov` or `pixelRef shot.1001.exr` puts the file on a board, for images, HDR images, image sequences, movies, 3D models and Markdown. The command line also takes several files, a folder, or a sequence pattern (`shot.####.exr`, `shot.%04d.exr`). If pixelRef is already running, the files are added to the open board, or go to a new window, following *File ▸ Preferences ▸ File Opening*. One frame of an EXR or DPX sequence opens the whole sequence; one numbered PNG or JPEG opens as a still and offers the sequence.
- **Windows: pixelRef is listed under *Open with*** for all of these types, without becoming their default app. Copies already set up in Windows get the entries by themselves after an update; *Help ▸ Windows Integration… ▸ Remove* takes them out again.
- **Plugins**: the `file.importers` extension point (`FileImporter`) says which file types a plugin can put on a board, and the command `file.add_files(paths)` adds files the same way from a script.

### Fixed

- **File Opening ▸ New Window** was ignored for files opened from Explorer while pixelRef was running: they always opened in the current window. It now applies to them, boards as well.

## [1.7.6] - 2026-12-16

### Added

- **New Board in the Board Library** (the **+** in the panel, right-click a bin ▸ *New Board Here*, *File ▸ Library ▸ New Library Board*): an empty board, named, saved, filed in the selected bin and opened at once, with no file dialog. Its file is kept in the library's own folder (`library/boards/`); the library's backups now include those boards, and one whose file goes missing can be put back with *Restore from Backup*.

### Changed

- **A more compact sidebar.** *Tools* is a grid of icons with their keys, so every tool fits without scrolling; pointing at one names it at once, and the button at the top right shows the names again. Tools and Files take only the height they need (Tools grows for a tool's options), leaving the rest to the Outliner and Attribute Editor. The **Attribute Editor** puts an item's own settings above its history, and *Backdrop*, *Click Action*, *Note*, *Metadata*, *Pose history* and *Edit trail* start folded; all but the histories open by themselves for an item that uses them. Sequence and Online Video have their own icons.
- **Document Stacks** show what a drag does: the stack (or item) you are about to join lights up with a label (*Add to stack*, *New stack with …*, *Move within stack*, *Take out of stack*), the stack flashes and a message confirms the drop, and selecting an item in a stack shows the stack's frame with its name and item count.
- **Only notes, code, text and stacks stack when dropped edge to edge.** Pictures and shapes just line up (the magnet no longer turns them into a stack); drop them into a stack, or select them and press `Alt+Shift+V` / `Alt+Shift+H`.
- **Moving a Document Stack**: pointing at a stack shows its frame and a tab; drag either to move the whole stack, or click to select it. While a stack is selected, dragging any of its items moves all of it (a click still selects the item).
- **Smaller Windows download**: about 80 MB of Qt debug files that the app never reads are no longer installed.

### Fixed

- **Sidebar**: the Files panel no longer scrolls sideways and cuts off its close buttons, the canvas settings fit the sidebar's width, and the panel tabs no longer run off a short window (closed panels shrink to their icon).
- **Document Stacks**: dragging a side handle changes the stack's width and lays its items out again (a horizontal stack keeps them in one row of that width); it stretched them out of shape. **Reflow** straightens a stack that was stretched. Moving a collapsed stack no longer changes its width.
- **Document Stacks**: items dropped into a stack no longer jump across the board for a frame, and pressing an item without moving it no longer shows a drop preview.
- **Magnifier**: the Output no longer stays empty until it is brought to the front (it missed the images drawn before it in the same pass), and deleting an Input or Output no longer crashes the app. Images in the lens now load at the resolution the magnification needs, *Crisp pixel* samples scaled-down images at their real pixels, an Output whose Input was deleted shows *No linked Input* at once, and several Outputs overlapping one Input no longer repaint without end. An Input stacked behind other items shows its outline through them and can be clicked, dragged and right-clicked by it (Select tool). Dragging a resize handle of an Input or Output resizes both and keeps the magnification (it scaled only the dragged frame). Dropping a Magnifier frame on or beside other items, or an item beside a frame, no longer puts them in a Document Stack.
- **Esc while dragging a resize handle** now restores the size too, for every item that resizes (rectangles, Magnifier…), and leaves no undo step.

## [1.7.5] - 2026-12-16

### Added

- **Markdown notes** (`Shift+T`, *Add ▸ Add Markdown*, drag-and-drop `.md` files): Obsidian-flavored multi-line Markdown cards (`annotation_markdown`) rendered directly via `QPainter` + `QTextDocument` with YAML frontmatter, headings/outline, inline formatting, styled `[[wikilinks]]` and `#tags`, interactive click-to-toggle task checkboxes, callouts, blockquotes, syntax-highlighted fenced code blocks, and GFM tables. Includes inline viewport editing, docked/pop-up **Markdown Editor** panel (`Alt+E`, Source/Split/Preview), `find` indexing, and embedded `.md` import with explicit manual **Pull** / **Push** sync (`source_path` / `source_hash`).
- **Document Stacks & Magnetic Chaining** (*Add ▸ Add Document Stack*, `Alt+Shift+V` / `Alt+Shift+H` to stack vertically/horizontally, `Alt+Up` / `Alt+Down` to reorder blocks): nestable `doc_stack` containers defaulting to frameless **Seamless** chrome (with **Rail**, **Card**, and **Page** styles), live Qt-measured reflow in a single undo step, Outliner order parity, flush equal-height horizontal image strips, drag-to-reorder / split-row / detach / `22px` loose magnetic chaining (`Alt` bypass), hover seam `+` inserter, Backdrop non-interference, `.md` export/import (with `_assets/` images), and block-aligned print pagination for PDF export.
- **Magnifier** (`Shift+M`, *Add ▸ Add Magnifier*): linked Input capture lens and magnified Output viewer (`magnifier_input` / `magnifier_output`) with bidirectional `Output = Input × Multiplier` sizing (`1×`–`32×`), rectangle/circle lens shapes, callout tangent and center-line connectors, Smooth and Crisp pixel + grid sampling, live board/video/sequence updates, Inspector controls, linked copy/delete behavior, and PNG/PDF export.

### Changed

- **Windows packaging & installer hardening**: replaced PowerShell (`WScript.Shell`) shortcut creation in `pixelref/core/winshell.py` with native `ole32` COM (`IShellLinkW` + `IPersistFile`), replaced Inno Setup `runhidden` CLI calls with native `[Icons]` and `[Registry]` entries, switched installer compression to non-solid `lzma2`, added `VSVersionInfo`, app icon, and explicit `upx=False` to `pixelref.spec` and `packaging/updater/helper.spec`, and updated `.github/workflows/release.yml` to compile the PyInstaller bootloader from source with MSVC.

## [1.7.4] - 2026-12-16

### Added

- **Step number sets**: several step sequences on one board, each counting
  from 1. **New set** (`Shift+N` in the Step tool) gives a set a random style
  that is distinct from the other sets and readable on the background
  (contrasting label, border when needed, different shapes where colours could
  look alike to colour-blind viewers). **Re-roll**, rename, **Move to New Set**;
  label style varies only when you ask. A set owns its style; markers restyled
  on their own keep theirs. Duplicated and pasted steps continue their set.
- **Vary Style** (right-click): readable, distinct styles for selected shapes,
  arrows, strokes, text, backdrops and steps. Plugins opt in with a
  `StyleProfile` on the `style.profiles` extension point.

## [1.7.3] - 2026-12-16

### Added

- **Board Library** (`Alt+B`, *File ▸ Library*): a personal catalogue of your boards
  in bins (one board can sit in several), with tags, notes, colours, smart bins and a
  search that also looks inside boards. Every saved board now carries a stable ID, so
  moved or renamed boards are found again. Includes the **Library Map** (a radial
  graph of the library), automatic backups with a **Backups** window, recovery of a
  damaged library, **Recently Removed** (30 days) and **Rebuild from Folders**. A board
  copied outside pixelRef is offered an ID of its own.

## [1.7.2] - 2026-12-14

### Added

- **Custom text style presets**: save a note's style as a preset with **+** or
  **Save as Preset…**; presets are kept across restarts. Right-click
  **Text ▸ Style Preset** lists the built-ins plus your pinned and most recent
  presets, and **Manage Presets…** searches, pins, updates, renames and deletes them.

### Changed

- **One Measure unit at a time**: marking a line as the **Measure unit** replaces the
  previous one and turns **Measure** on; turning Measure off clears the unit. The unit
  is in the quick menu, its label is gold with a ★, and the Inspector names the
  current unit.
- **Easier small adjustments**: resize handles and line endpoints start dragging after
  a shorter movement, so small resizes and endpoint tweaks respond sooner.

## [1.7.1] - 2026-12-14

### Fixed

- **Canvas move display glitch**: moving an image no longer leaves stale pixels hung at its
  original position when dragging over unrendered tiles after panning or zooming, undoing
  backdrop/reparenting edits, moving a parent whose children extend outside its bounds, or
  repainting in grayscale display mode.

## [1.7.0] - 2026-12-10

### Added — Under the hood: the Node Editor

- **Node Editor** (*Window → Node Editor*, `Alt+N` on selected items): the
  board as nodes, Maya style. Elements, data nodes, each effect and each
  image's colour transform are nodes; their attributes are plugs. Wire an
  output to an input and it drives it live, while you drag, in the same undo
  step. Components (`translate.x`, `color.r`) and conversions (float → int)
  are plugs too; loops are refused with their path.
- **Shows what you ask for**: graph the selection (`Alt+N`, `Shift+Alt+N` adds), add inputs and
  outputs (`I`/`O`/`B`), or follow the board selection. Wires to nodes
  outside the graph are stubs with a count; groups collapse and dive in with
  breadcrumbs; filters for node and wire kinds (references and hierarchy as
  dashed wires); focus mode (`Q`), auto layout (`L`), minimap, bookmarks.
  Layout is saved with the board but is never an undo step.
- **Connecting**: drag port to port, drop on a node for its fitting plugs,
  drop on empty space to create a connected node, drop a node on a wire to
  insert it, or use the two-column Connection Editor.
- **Utility nodes**: Math, Remap, Condition, Compose/Split 2 and colour, and
  **Time**, a clock that drives values while it plays (no undo steps, no
  unsaved flag). Sequences and movies have a `current_frame` plug.
  `pixelref render --frame N`.
- **Driven attributes** are gold in the Attribute Editor, with *Break
  connection and set*; driven items stay put on the board while free ones
  in the same selection move; a *Connections* section lists a node's wires.
- **Parts of a plug** (Maya style): a ▸ arrow on Translate, Scale, colours and
  Crop shows their X / Y, R / G / B / A or X / Y / W / H parts with their own
  ports, so one channel can be driven alone. Alt+click opens every compound
  on the node; closed compounds take their parts' wires with a "partly wired"
  dot; a wire into the whole replaces those into its parts, and the drag
  tooltip says so.
- Connections are saved as `attr_connection` nodes and work in scripts and
  batch runs (`hood.connect`, `hood.insert_node`, `hood.list_plugs`…). A board
  opened without the plugin keeps them and says so.

### Added — Grades, backdrop looks, rules and per-shot context

- **ASC CDL grades** on images (slope, offset, power, saturation; import from
  `.cdl` / `.cc` / `.ccc`), in the config's *color_timing* space for scene
  images and on the display colours of display images. `ocio.set_grade`,
  `ocio.clear_grade`.
- **Looks on backdrops:** a backdrop's LUT and grade go to every image inside
  it; an image's own wins, the nearest backdrop wins among nested ones, and
  moving an image in or out recolours it at once.
- **Board rules:** file-name patterns → input colour space or role, tried after
  an image's own setting and before the config's rules and the board default (*Colour Rules…*,
  `ocio.set_rules`, `ocio.rules`).
- **OCIO context variables** (`$SHOT`, `$SEQ`…) for the board and per backdrop,
  so per-shot LUT paths resolve (*Colour Context…*, `ocio.set_context`,
  `ocio.context`).
- **Plugin hooks:** extension points `color.presets` and `color.rules`.
- **Instant view changes:** a view, look, LUT, grade or rule change re-applies
  colour to kept pixels instead of decoding files again (perf span
  `color.reapply`).

### Fixed — Colour management (from a pipeline review)

- **Log plates show right:** a DPX or Cineon frame whose input colour space is
  itself an encoding (*ARRI LogC3*, *ACEScct*, *ADX10*, *Raw*…) goes to OCIO
  as its code values. It used to get the Cineon curve first and then OCIO's,
  so LogC and S-Log plates were impossible to show correctly. The *Why this?*
  line says which way a frame was decoded.
- **EXRs default to ACEScg with the built-in configs:** their file rule maps
  every `.exr` to ACES2065-1, which made lin-sRGB EXRs look wildly
  oversaturated; renders are almost always ACEScg. A studio config's rules are
  still followed; a board rule `*.exr` → *ACES2065-1* brings AP0 back.
- **One input colour space order for every format:** the image's own, a board
  rule, the config's file rules, the board's *Default input*, the format's
  default. For EXRs the board default used to beat the config's file rules
  (for PNG / TIFF it didn't).
- **A look goes on top of the view's own looks:** picking one used to replace
  a show config's look (*Film (show look)*) instead of adding to it.
- **HDR displays are marked:** the board is drawn SDR, so displays whose
  colour space is HDR (PQ, HLG, EDR; by its OCIO encoding) come last in the
  Display lists, marked *(HDR)*, and choosing one warns in the Colour panel,
  the status bar, the viewer button (*HDR*) and `ocio.info` (`hdr_display`).
- **Luminance by the real primaries:** the EXR *Luminance* channel weighs
  red, green and blue by the input colour space's own primaries (ACEScg:
  0.272, 0.674, 0.054) instead of the config's one set of coefficients
  (Rec.709's in the built-in config).
- **Exposure scales light for log-tagged images too:** a float image whose
  input colour space is an encoding (*ACEScct*, *ARRI LogC3*…) is converted
  to scene-linear once, so exposure, channels, luminance and the scopes work
  on light instead of log values. The picker still shows the stored value.
  Switching between log spaces doesn't read the file again.
- A DPX or Cineon frame set to *Raw* shows its code values untouched (it went
  through the view).
- **The LUT effect reads LUTs as board LUTs do:** through OCIO (tetrahedral),
  so a `.cube` gives the same pixels as an effect and as a board or image LUT,
  and every format OCIO reads works (`.3dl`, `.csp`, `.clf`, `.spi1d`…, and
  Resolve's 1D shaper + 3D cubes). Renamed *LUT* (*Add LUT Effect…*); saved
  boards load unchanged. pixelRef's own `.cube` reader stays as the fallback
  without OCIO and for cubes OCIO refuses; it now reads shaper cubes and
  `LUT_IN_VIDEO_RANGE` / `LUT_OUT_VIDEO_RANGE` too.
- **Video DPX levels:** video-coded DPX is legal range (64–940 at 10 bits)
  unless the header's reference black and white codes say otherwise; it was
  read as full range (lifted blacks, dull whites).
- **Wide-gamut profiles aren't clipped:** a scene picture whose embedded
  profile has no matching OCIO space (ProPhoto, a camera's) is made linear
  Rec.2020 as float by Qt, then OCIO, instead of 8-bit sRGB first.
- **8/16-bit images tagged linear** run the exact colour transform instead of
  a 3D LUT, which lost up to 1.3 levels in the shadows.
- 8/16-bit images get their colour transform's 3D LUT about 2.5× faster
  (720 → 290 ms after a view change).

### Fixed

- Saving a board on Windows no longer fails (and hangs the tests) when another
  process briefly holds the file: the final rename is retried.
- The docs no longer say embedded ICC profiles aren't read.
- The CIE xy scope plots the colours pictures store, not only what the
  screen shows: EXR / HDR images and the frame an EXR / HDR sequence shows
  from their float pixels, in their input colour space (and grade), and movie
  frames in the primaries their video stream is tagged with (Rec.709,
  Rec.601, Rec.2020, Adobe RGB). Wide-gamut colours now land outside sRGB
  instead of being clipped to it. A **Stored / As shown** switch (the
  panel's chromaticity options, a scope node's `xy_source`) plots either one,
  and the status line says which the diagram shows.

### Added — Colour scopes

- **Scopes panel** (`Ctrl+Shift+H`, *Image → Colour Scopes*): the colour
  distribution of the selected images, live as the selection changes. Five
  modes: an **RGB / luma histogram** (overlay or parade, with clipping marks),
  a **waveform** (luma or RGB parade), a **vectorscope** (75% targets, skin-tone
  line, 2× zoom), a **hue** breakdown with the dominant colours and their shares
  (click to copy the hex) and the shadows / midtones / highlights split, and a
  **CIE xy chromaticity diagram** with the sRGB, Display P3 and Rec.2020 gamuts.
  It floats over the canvas the first time and docks like any other panel.
- **Scope nodes** (*Image → Add Scope Node*, `scopes.add`): a scope on the board
  itself, showing the images linked to it with ordinary links (either direction;
  a linked group brings its images). Mode and styles are attributes (quick bar,
  Attribute Editor); double-click cycles the mode; the handles resize it. Saved
  with the board and exported like any element.
- **Image sequences and movies** in the scopes: select one (panel) or link it
  to a scope node, and the scope shows the frame on screen, following it as it
  plays, steps or is scrubbed.
- The scopes read what the board shows: crops, EXRs through the colour-managed
  view, and each image's effect stack (unless muted or *Show Effects* is off).
  Commands `scopes.toggle`, `scopes.show`, `scopes.add`, `scopes.sources`.

### Added — Colour management for every image (scene and display roles)

- **Every still image is colour-managed**, not only EXRs, without changing how
  photos look: each image has a **colour role**. *Scene* images (EXRs, float
  TIFFs) go through the view and the board's LUT; *display* images (JPEG, PNG,
  8/16-bit TIFF…) are finished pictures, only converted from sRGB to the display
  (nothing at all on an sRGB display, so existing boards look and decode
  exactly as before).
- **Colour section** in the Attribute Editor for any image or sequence: *Role*
  (Auto / Scene / Display), *Input*, *LUT* and a line saying what is done to the
  image and why. *Image → Colour Role*, *Input Colour Space* and *LUT* now work
  on any selected images; `ocio.set_image_color` and `ocio.image_color` for scripts.
- **Board options:** *Apply view to: All images* puts every image through the
  view; *Also grade display images* lets the board's LUT grade them too. Both
  can be saved in presets; `render --apply-view-to all --lut-on-display`.
- The Colour button's tooltip counts the board's scene and display images;
  colour tags show scene images and the display images something is done to.
- **Embedded ICC profiles** in PNG, JPEG, WebP and TIFF are read from the file
  header: a *Display P3* or *Adobe RGB* photo is converted from its profile to
  the display (straight to it for sRGB, Display P3, Gamma 2.2/2.6 and Rec.1886
  displays; through sRGB for HDR ones), and a scene image takes its profile's
  colour space as input. sRGB-tagged and untagged images are untouched. The
  Colour section, tags and `ocio.image_color` (`profile`) name the profile.
- **Radiance HDR, PFM, DPX and Cineon** images (and sequences) are shown like
  EXRs: exposure, channels and the colour-managed view, linear Rec.709 input by
  default. Log DPX and Cineon are linearised with the standard Cineon curve;
  8/10/12/16-bit DPX in either byte order.
- **Colour picker: stored values.** Over an image, the readout and the status
  line show the pixel's stored value in its own colour space and in the working
  space (`Stored: Linear Rec.709 (sRGB) 2.500 0.180 0.050 · ACEScg 1.596 …`);
  *FLOAT* copies it. New `ocio.sample(image, x, y)`.
- **Exports carry the display's ICC profile** (Display P3, Gamma 2.6 P3,
  Gamma 2.2, Rec.1886) when the board isn't shown in sRGB, so renders open with
  the right colours elsewhere; sRGB exports are unchanged. The compare viewer
  falls back to the colour-managed decode for inputs that aren't on the canvas.
- **Fixed:** an input colour space or LUT set on an EXR *sequence* now reaches
  its frames.
- The EXR View section keeps layer, channel, exposure and gamma; the colour
  rows moved to the Colour section (same attributes, so boards load unchanged).

### Added — Colour management: presets, LUTs, a viewer colour button

- **Colour button** in every canvas tile header (display icon + *ACES (default view)*):
  switch presets, display, view, look and LUT from its menu; its tooltip shows
  the whole chain (config · display · view · look · LUT) and a ⚠ when something
  is wrong.
- **Colour presets**: named colour settings (config, display, view, look, LUT).
  Built in: *sRGB curve*, *ACES (default view)*, *Raw*; save your own from the
  Colour panel or the button; a studio's in a JSON file named by
  `$PIXELREF_COLOR_PRESETS`. `Ctrl+Alt+L` cycles them. Commands
  `ocio.presets`, `ocio.preset_apply`, `ocio.preset_save`, `ocio.preset_delete`,
  `ocio.preset_cycle`; `render --color-preset NAME`.
- **LUTs** (`.cube` and every format OCIO reads) for the whole board or per EXR,
  *after the view* (a display-referred look) or *instead of the view* (from the
  LUT's input colour space, a show LUT). `ocio.set(lut=…, lut_mode=…,
  lut_space=…)`; `exr.set_view(lut=…)` (`"none"`: no LUT for that image);
  `render --lut FILE --lut-mode M --lut-space CS`. Paths can use `~` and `$VARS`;
  *Reload OCIO Config and LUTs* picks up edited files.
- **LUT (.cube) effect** for any image (PNG, JPEG…): *Effects → Add → Add LUT
  Effect (.cube)…*.
- **Why this colour space:** the EXR View section says where an EXR's input
  colour space comes from (set on the image, the board default, a file rule, the
  scene_linear role). Opt-in **colour tags** label each EXR with it
  (*Show Colour Tags*).
- Colour-space lists are grouped by family and searchable (type in them).
  *Image → Input Colour Space* and *Image → LUT* set them on every selected EXR.

## [1.6.0] - 2026-12-07

### Added

- **Swap mode** (`Alt+S`, *Arrange ▸ Swap Mode*; `Esc` to leave). Drag an item over
  another and rest the pointer in the ⇄ socket that shows at its centre: a ring fills,
  the other item lights up, and letting go makes the two slide into each other's
  places. Dropping anywhere else on the item just stacks it there, and outside swap
  mode drags never swap. One undo puts both back. Groups swap as a unit.
- **Groups look like groups.** A picked group shows a lavender "Group · N items" tag
  and a dashed outline round each member, so it no longer looks like a single
  picture. Hovering a group shows the tag; inside a group, an "Inside …" tag marks it.
- **Swap Positions** (*Arrange* menu, with two items selected) and the
  `arrange.swap` command do the same without the drag.
- **Magnet**, on from the start (`Alt+;`, *View ▸ Magnet* or the Canvas panel turns it
  off): dragged items snap to the items near them: beside them at your gaps (0, 10 and
  20 px to start), or lined up with their edges and centres. Bands show the gaps as
  you come near; the item leans in, clicks into place with a small bounce, and holds
  until you pull it away. Hold `Ctrl` to move freely.

### Changed

- New boards are saved to `Documents/pixelRef/boards`, and your plugins live in
  `Documents/pixelRef/plugins`. Plugins in the old app-data folder are moved there on
  first start and keep their approval. Boards already in `Documents/pixelRef` stay put.

### Fixed

- The link tool reaches the centre of an unfilled rectangle.

## [1.5.9] - 2026-12-07

### Changed

- When the daily update check finds a new version, a toast says so once, with a
  **Details** button. Before, the only sign was the note in the status bar. A version
  you skipped is never announced.
- The status-bar note about a new version comes back after a restart. pixelRef now
  checks again at launch while an update is waiting, instead of waiting a day.

## [1.5.8] - 2026-12-06

### Fixed

- **[** and **]** (Send to Back / Bring to Front) and **{** and **}** (Send Backward /
  Bring Forward) restack the selection again. Each press matched two shortcuts (the
  EXR exposure keys on the canvas, or two spellings like `}` and `Shift+]`), and Qt
  ran neither. With an EXR selected, **[** and **]** still change its exposure.
- Shortcuts written two ways for one key press (`?` and `Shift+/`) count as the same
  key: binding one takes it over from the other, and conflicts between them are shown.

## [1.5.7] - 2026-12-05

### Added

- **Line tool (Shift+L)**: drag to draw a plain straight line. Lines are their own kind of
  element, separate from arrows (A), and never have arrowheads; the Line and Arrow
  tools keep their own defaults. Drag a selected line's points to adjust it.
  - **Polylines**: click, click, click… for connected segments in one line; Enter,
    a double-click or Esc ends it, Backspace takes the last point back.
  - **Angle steps**: Shift snaps to 15°, 30°, 45° or 90° steps (a tool option).
  - **Infinite lines**: extend past both ends across the whole view, as guides for
    horizons and perspective. Hold **Ctrl** while drawing to aim the new line at a
    vanishing point (where two infinite lines meet).
  - **Measure**: show a line's length and angle beside it. Mark one line as the
    **measure unit** and other measured lines show their length as a multiple of it
    (e.g. "×3.50" heads).
  - **Ends**: round, square or flat, with a dot or bar marker on either end.
  - One style for the whole line: colour, width and dash apply to every segment and
    to an infinite line's extension alike.
  - The Inspector's **Line** section (under Stroke) has Infinite, Measure, Measure
    unit, Ends and the end markers.

### Changed

- **Recovering unsaved changes no longer interrupts launch.** Unsaved edits kept from
  the last session are offered in a toast in the top-left corner (Recover /
  Discard, or Recover All / Choose… / Discard All for several boards) instead of a
  dialog you must answer first. You can keep working meanwhile: the offered copy is
  set aside rather than overwritten, and the ✕ leaves it for the next launch. Crash
  recovery still asks up front.
- **Sharing a board is now your choice.** Opening a board no longer shares it on its
  own: click **○ Start sharing** at the bottom right of the status bar (where
  "Shared · 1 person · you manage it" then shows) to share it in one click, with
  **Share code…** in the message that confirms it. *Collaboration Settings → Share
  boards I open* brings the old behaviour back. Opening a board someone else manages
  still offers to join.

### Fixed

- Double-clicking a note to edit it, or an item in a group to go inside, works again
  (Pose history's ghost clicks were swallowing double-clicks).
- Online videos (YouTube, Vimeo) no longer freeze or stay black while they play on a
  GPU-drawn canvas, and **Grab** captures the picture instead of a black frame.
- The canvas no longer turns black after **F11** (frameless), **Ctrl+T** (always on top),
  click-through, or opening the Script Editor (**Ctrl+`**) and other layout changes on a
  GPU-drawn canvas. Before, it only came back once the window was resized.

## [1.5.6] - 2026-12-04

### Changed — Clicking no longer nudges items

- **Drag threshold**: a press on an item, or on a scale / rotate handle, only becomes a
  drag once the pointer travels a few pixels, so a small hand wobble while clicking to
  select no longer moves or scales it. Past that point the item jumps to follow the
  cursor, so a real drag loses no distance. A wobbly click on one item of a selection
  still selects just that item.
- **You can see it**: while you hold a press, a ring around the press point fills as you
  near the edge of the dead zone, then pops and fades when the item comes free. A still
  click shows nothing.
- **File → Preferences → Drag Threshold…** sets the distance (0 = the system's drag
  distance, 10 px by default); pen users may want more. Command:
  `select.set_drag_threshold`.

### Added — Online videos (YouTube and Vimeo)

- Paste or drop a YouTube or Vimeo link, or use **File > Add Online Video…**, to put
  the video on the board. Its title and poster are looked up from the site and the
  poster is embedded, so it shows offline and in exports.
- Double-click plays it in place in the site's own player (with its volume, caption
  and quality controls), following the view; Esc stops it. Videos whose owners turned
  off embedding open in the browser.
- While it plays, a timeline sits above it: play/pause, frame step, time, a seek
  track, bookmarks (Mark, previous/next), a start time, speed and **Grab**. Bookmarks
  and the start time are saved with the board and can be undone.
- **Grab** adds the current frame as an image beside the video, linked to that moment.
  When the site's title or controls may cover the picture, it replays the seconds
  before the frame and catches it clean.
- Links straight to a video file play as movies.

### Added — Bake a filled template into a board

- A filled template can be saved as a **PixelRef board (.pxref)** instead of an
  image: the render area alone, its images embedded, every field, slot and grid
  made plain, ready to open and edit. Offered by Export Render… (and so the Fill
  form), Batch Export's format list, and `python -m pixelref render --format pxref`.
  The template board itself is not changed.
- **Bake into Board** in the Fill form turns the template on the board into plain
  images and texts in place (the same as Clear Template; undo brings it back).
- Plugins can add more render-area export formats through the
  `render_area.export_formats` extension point.

### Changed — Fill Template form

- Words come first, then images, each in the order they sit on the sheet (row by
  row, left to right), under **Words** and **Images** headings.
- Image rows are compact: a smaller thumbnail, the file, and one line saying how it
  fits (e.g. *Fill (crop) · Centre*). The Fit and Keep choices open with **⋯**, and
  stay open while an image has a choice of its own. They always say what the
  template's choice is, before and after filling.
- Load Inputs, Save Inputs, Reset to Samples and Bake into Board moved into a
  **⋯ More** menu; the bar keeps Batch…, Preview… and **Export…**. The form opens
  larger, so a typical sheet fits without scrolling.

### Changed — Make / Edit Template dialog

- The list of what's on the sheet comes first, top to bottom and left to right
  (groups around a column no longer jumble the order). Grid offers moved below it,
  folded into one line ("Repeating images · 2 sets of same-size images"); they open
  by themselves when the template already has a grid.
- Images are named by where they sit ("Image · top left") and their file, instead of
  their node name, and a linked image's field is named after its file
  (front.png → *front*).

### Added — Alembic (.abc) 3D models

- 3D objects open Alembic caches (.abc) from Maya, Houdini, Blender and other DCCs:
  import, drop, link or embed them like .obj and .glb. Every visible polygon and
  subdivision mesh is shown with its transforms, instances and UVs (a texture beside
  the file is picked up as for other formats).
- Pick the frame of an animated cache: **Frame / FPS** in the Attribute Editor's
  3D View & Shading section (shown for Alembic caches, with the cache's frame range
  under it), or `model3d.set_frame`, show that moment of the cache, frame 1 at
  24 fps by default; before or after the cache, its first or last frame.
- Stepping through an animated cache is quick: the file is parsed once, then each
  frame reads only its own data (a cache on disk is never read whole) and reuses the
  triangulation while the topology does not change; about twice as fast per frame on
  a 500k-triangle cache, and recently shown frames come back at once. The model
  updates while the Frame field is dragged, the current frame stays on screen while
  a heavy one builds, and every frame is framed by the cache's first frame, so
  movement shows instead of each frame filling the view.
  Read without extra libraries; files in the old HDF5 Alembic format are refused
  with a message to re-export them (current DCCs write the newer Ogawa format).

## [1.5.5] - 2026-12-03

### Performance — faster start

- pixelRef opens about 30% sooner (1.45 s → 1.03 s to the first window here), and
  a new window is ready in half the time. The Attribute Editor builds a section the
  first time a selection needs it; hidden panels (Find, Pages, Help) are built when
  first shown, and Pages no longer refreshes while hidden; the panel column is
  styled once instead of twice; shortcut bookkeeping no longer slows down with the
  number of commands; the update check's web code and the 3D renderer load when
  first used.
- A normal (framed) window no longer passes every event of the application through
  the frameless edge-resize filter: it is on only while the window is frameless.
- Closing a window or turning a plugin off is faster (shortcuts and menu entries are
  removed in one step instead of comparing every older one).

### Fixed

- The plugin activity monitor recorded starting a program, and running code from a
  string, twice (Python 3.14 reports both as two events): counts and violations
  were doubled.
- Processed effects were cached as empty files, and saved into boards empty, where
  Qt has no WebP writer (a system Qt without its image-format plugins). They are
  now stored as lossless PNG there.

### Tests

- The suite runs in about 4 minutes on 4 cores instead of over 23: each test's
  windows are now really deleted (no event loop runs between tests, so
  `deleteLater` never happened and every test got slower than the one before).
- Each test's time is printed; tests needing an optional package that isn't
  installed (OpenColorIO, OpenEXR) are reported as SKIP instead of passing
  without running. `tests/conftest.py` gives pytest the same per-test cleanup.
- The tests run without pytest again (CI and release builds don't install it): a
  filtered run imports only the test files it selects, and a file that can't be
  imported is reported as a failure instead of stopping the run.

### Changed — OCIO on by default

- EXR images now show through **OCIO** by default (`$OCIO`'s config, else OCIO's
  built-in ACES CG config) instead of the plain sRGB curve. Set *EXR view* to
  *Built-in sRGB* in the Colour panel to go back; boards saved with their colour
  settings keep them.
- `opencolorio` now ships with pixelRef (`requirements.txt`, the standalone
  build), next to OpenEXR and numpy. A source install without it falls back to
  the built-in sRGB view.

### Added — Crop: square, circle, resize from the centre, axis lock

- **1:1** (`S`) snaps the crop to the largest square in the middle of the current
  box and keeps it square while you resize. Hold `Shift` while dragging a handle to
  keep the current shape instead.
- **Ellipse** (`E`) turns the box into an ellipse — with 1:1, a circle. It is saved
  as a smooth outline, reopens as the same editable box, and its four points can be
  reshaped in Bezier mode.
- **From centre** (`M`) resizes both sides at once, so the box grows and shrinks
  about its middle. Hold `Alt` while dragging a handle to switch it for one drag.
- **Lock axis**: `H` moves the crop only left and right, `V` only up and down
  (press again to free it). Hold `Shift` while moving to lock to the direction you
  drag in.
- All of these are pills in a second row of the crop bar and in *Crop options*.
- The crop's letter keys (`R`, `P`, `B`…) and `Ctrl+Z` / `Ctrl+Y` now reach the
  crop tool instead of switching tools or undoing on the board.

### Added — Templates (fill a sheet from a form or JSON)

- **Make Template…** turns a render area into a reusable layout. Tick what
  changes for every sheet in a checklist and name it. Captions can have just some
  words as fields (**Pick Words…**), keeping their formatting. What the template
  was made with is kept as each field's sample.
- **Fill Template…** is a form with a text box per text field and a drop well
  per image field. Changes show on the board at once and undo. Images of any
  shape fit their slot: *Fit whole image*, *Fill (crop)* (with what to keep, or
  drag to frame), *Actual pixels* or *Stretch*. Images enlarged beyond their
  pixels get a **LOW RES** badge on the board, never in the export.
- **Inputs files** are JSON. *Save Inputs… / Load Inputs…* in the form; settings
  resolve item → `defaults` → template slot → built-in, a slot can be locked,
  and mistakes change nothing and name the JSON path.
- **Save as Template… / New from Template…** keep templates in a library folder
  with thumbnails.
- **Grids**: a row of same-sized images (with the captions under them) becomes one
  field that takes any number of images. Make Template offers it; the form has a
  well to drop images or a whole folder into, reorder and rename. Cells keep the
  designed spacing and shrink only when more than fit; captions show each image's
  name. In JSON a grid is a list of images, or `{"defaults": {...}, "items": [...]}`.
- Make Template only **offers** grids: *Repeat as a grid* starts unticked, and
  the dialog says which images are offered (the same size, within 12%) and,
  when none are, how to make them the same size.
- **Clear Template** (render area context menu, or *Stop Being a Template* in
  Edit Template…) makes a template a plain render area again; images and texts
  keep what they show, and one undo brings the template back.
- **Match Height / Width / Size to Last Picked** (*Arrange*, and *Match last* in
  the Attribute Editor) gives the selected items the size of the one picked last.
  *Size* keeps each item's shape, fitting it in that item's box.
- Fields are **marked on the board**: a purple dashed outline and a name tag on
  image slots, texts and grids, and a *TEMPLATE · n fields* tag under template
  areas (screen only; *View › Show Template Fields* turns them off).
- Checkboxes are easy to see in the dark theme (a light outline when unticked,
  blue with a tick when ticked). The Make Template list shows each grid with
  thumbnails of its images, marks the rows a grid takes over, and won't make two
  fields with the same name.
- **Edit Template…** opens a render area's template as it is (also from the
  render area's *Template* section in the Attribute Editor): rename fields,
  change each slot's fit, keep, small-image rule and lock, add or drop fields
  and grids, or *Stop Being a Template*. Editing keeps the slots, the samples
  and what the fields show.
- Fixed: copies of template images outside a render area (or with leftover
  grid data) were treated as fields, and could show a grid outline away from
  the template. Editing the template tidies such leftovers.
- Fixed: moving, resizing or grouping an image field (or laying out a copy of a
  sheet another way) left its slot where it was, so filling it put the image
  back in the old place. The slot now follows the image.
- **`python -m pixelref render`** fills a template board from inputs files
  and renders it with no window: `--inputs trinity.json` (one sheet each),
  `--sheets` (JSON, CSV or TSV), `--folder` (a sheet per folder), `--template`
  to pick layouts, `--format`, `--name` and `--check`. Everything is checked
  before anything is written, and the board file is never changed. A worked
  example (a character contact sheet in two layouts, with Trinity and
  Morpheus inputs) is in `examples/templates/`, and the README has a tutorial.
- **EXRs in templates**: an image's input (or `defaults`) can set its
  `colorspace`, `exposure`, `gamma`, `layer` and `channel`; the slot keeps the
  EXR view the designer gave it. `python -m pixelref render` takes `--ocio`,
  `--display`, `--view`, `--look`, `--input-colorspace` and `--builtin-color`
  for that run only, and now works on a copy of your preferences (no recent
  files or settings change). Example: `examples/templates/exr/` with three
  OpenEXR test images.
- **Template renders remember their inputs**: PNG renders carry the inputs that
  made them (image paths relative to the PNG), and Load Inputs…, Batch → Load…
  and `render --inputs render.png` take them back to make the sheet again.
  Render-area PNGs have a `render_area.png_chunks` extension point for this.
- **Several templates in one board**: a field name fills every template with
  that field; `"<template>.<field>"` (or a `"templates": {...}` section, or a
  `<template>.<field>` spreadsheet column) fills one template only and always
  wins. Templates are named by their render area's title. The board remembers
  what each template was filled with, so later fills, edits and Save Inputs
  keep the template-specific values.
- **Batch Export…** makes many sheets at once from a table: a row per sheet, a
  column per field. Paste rows from a spreadsheet (with or without the header
  row), drop images on cells, load a CSV/TSV/JSON file, or **Fill from Folder…**
  (a folder per sheet; images go to the field their file name starts with,
  `<Field>.txt` gives words, the rest go to the grid). Rows with a problem are
  marked before anything is written. Files are named from the *File name* column
  or a pattern like `{{Title}} {{#}}`. The board is left exactly as it was, with
  nothing to undo.
- Scripting: `pxcmd.templates.make / fill / fill_file / fields / inputs /
  save_inputs / reset / set_slot / rename_field / clear_fields / instantiate`.

### Added — Render areas (export a frame at a pixel size)

- A **render area** is a frame with a resolution (1920 × 1080 by default; HD, 4K,
  square and A4 presets), **horizontal** (wide) or **vertical** (tall). It holds images like a backdrop, and
  **Export Render…** saves what it holds, and nothing else, as a PNG, JPEG or
  TIFF of exactly that size. Use it to build contact sheets for review.
- Draw one with the **Render Area** tool (palette, right-click menu) or put one
  around the selection. The frame keeps its resolution's shape and shows the
  title and size on a tab. Background colour or transparent; several selected
  areas export to a folder, one file each, named by title. **Copy Render** puts
  one on the clipboard.
- **Preview** (a window showing the render at 100%, or fitted, that renders again
  as the board changes), **View at 100%** (the canvas zoomed to the export
  size) and **Export** are buttons above every area, and entries in the
  right-click menu and the Attribute Editor. Export Render is `Ctrl+Alt+E`.
- Scripting: `pxcmd.render_area.create / wrap / set_resolution / set_orientation / areas /
  preview / view_actual_size / export_to / export_folder / copy_image`.

### Added — Sub-canvases (nested boards)

- A **sub-canvas** is a compact card on the board that holds a board of its
  own, like a sub-network. **Double-click** it (or select it and press
  `Enter`) and the view shows only what's inside, with its own camera. A
  breadcrumb at the top left (`Board › Shot 010 › Refs`) takes you back to
  any level, and so do `U` and `Esc` (with nothing selected). Going up selects
  the card you came out of. Each view goes in and out on its own (views with
  linked cameras go together) and remembers its camera per level.
- **Collapse to Sub-canvas** (`Ctrl+Alt+S`, right-click menu) puts the
  selection on a new card that takes its place, keeping the layout inside.
  **New Sub-canvas…** (`Ctrl+Alt+N`, tool palette) makes an empty one.
  Dragging items onto a card moves them inside, to the right of what's
  already there (hold `Alt` to just move). **Expand Sub-canvas**
  (`Ctrl+Shift+G`) puts the contents back on the board.
- While inside, pasted, dropped and newly drawn items land on the sub-canvas
  (the one the active view shows). Links to items inside a closed card end at
  the card. Inside, a link to something outside shows as a stub leaving the
  board toward it. Each view draws a link the way its own board needs.
- Picking an item that's inside a sub-canvas (Outliner, Find, a script) takes
  you to its board. Backdrops only take in items on their own board.
- Scripting: `pxcmd.subcanvas.collapse / add / move_into / contents /
  enter / up / top / level`.

### Changed — EXR images work out of the box

- OpenEXR and numpy are now pixelRef dependencies (`requirements.txt`) and
  ship in the standalone build, so EXRs show their pixels without *Install EXR
  Support…* first. They're still only imported when an EXR is decoded. A
  source install without them keeps the install card.
- The build's smoke test decodes a real EXR (`tests/data/GammaChart.exr`, from
  the OpenEXR test images) with the bundled packages.

### Added — Collapse what an element links to (mind-map branches)

- Hover an element that links onward and click its **−** button to hide its
  branch: everything its links lead to, following the arrows. It then shows a
  **+N** badge; click it to expand. Also **Branch ▸ Collapse / Expand Branch,
  Collapse Children, Fully Expand Branch** in the right-click menu, and
  `pxcmd.links.collapse_branch` and friends.
- Things another visible element still links to stay visible, loops stop at
  the collapsed element, links into the hidden branch are drawn dashed from
  the collapsed element, and moving it carries its branch along in the same
  undo step. Find expands what hides the element it finds.

### Fixed

- Items hidden by a rule rather than an edit of their own (a collapsed
  backdrop's contents, a collapsed branch) could stay painted on the canvas
  until something else redrew that area.

### Added — Collapse a backdrop into a pill

- Hover or select a backdrop and click the small **−** after its title to fold
  it into a pill; the pill's **+N** badge (how many things it holds) expands it
  again. These are the same fold buttons as for link branches, the same size
  on screen at any zoom. Also **Backdrop ▸ Collapse / Expand Backdrop**
  (right-click menu, with a backdrop selected) and
  `pxcmd.backdrops.collapse(nodes, collapsed)`.
- A collapsed backdrop hides its contents, keeps them while it is moved, and
  takes nothing in nor lets anything go until it is expanded. The state is the
  backdrop's `collapsed` attribute, so it is saved with the board and undoable.
- Links to something hidden in a collapsed backdrop are drawn from the pill
  (dashed), so the board still shows what the group connects to; a link
  between two things in the same pill is hidden. Nothing about the link
  changes: expanding the backdrop puts its end back on the element. The end on
  the pill has no handle; expand the backdrop to reconnect it.

## [1.5.3] - 2026-11-12

### Added

- **3D Viewer light direction arrow**: replaced the stick-and-ball indicator with a directional arrow clearly showing whether light is coming toward or away from (behind) the object, with custom dash styling, 3D lit/shadow reference sphere, and FRONT/BEHIND direction badges.
- **Interactive light feedback**: live status bar indicator shows azimuth, elevation, and front/behind state while dragging.

## [1.5.0 – 1.5.4]

### Changed — Right-click menu: regrouped, with an icon on every command

- The menu now runs in one order: clipboard, **what only the clicked thing can
  do** (Image, Text, Code, Playback, Frame Notes, Page, drawing and link
  commands), its state, shape and layout (Transform, Effects, Arrange, Order
  together), combining (Group, Ungroup, Backdrop ▸, link, page around),
  selecting and framing, export, undo, then File / View / Window / Scripts and
  Help. With one image selected it is about seven rows shorter.
- New sub-menus replace flat rows: **Select ▸** (invert, same type, linked,
  find, Linked To ▸, and hide / lock / isolate the type; it replaces *Same
  Type*), **Backdrop ▸** and **Name Label ▸**. *Click Action ▸* also lists
  *Click Action Log…*.
- On an empty canvas *Paste* stays the first row, *Add Page from View* sits
  with the other things to add, and Select All, Find, Frame All, Show All and
  Unlock All are one block.
- **File ▸**: the settings moved into **Preferences ▸** (embedding, dropped
  frames, session resume, File Opening, When the File Changes, Colour
  Management); *Next Open File* sits with the Close commands. **View ▸** is
  split into getting around (with Go Back / Forward), zoom, flip, how the
  canvas looks (with Background ▸), overlays and behaviour. **Image ▸** lists
  Crop and Grayscale first, then EXR, sequence and storage. **Effects ▸ Add**
  is one list. *Keyboard Shortcuts…* is in Help only.
- Every command and sub-menu has an icon (about 60 new ones); background
  presets show their colour. A checked switch shows its icon in blue.
- *Edit Attributes…* shows its `Alt+A` key; the *Plugins & Scripts* help entry
  shows its `&`.
- Plugins: new menu groups `item`, `view.overlays`, `view.behaviour`,
  `select.pick` / `.linked` / `.type`, and `ui.action(..., keys_of=…)` to show
  another action's shortcut. The old group names still work.

### Performance — big boards and big selections

Measured on 3000 items with `tests/bench_selection.py` (details and limits in
`docs/performance/09-big-selections-and-item-index.md`).

- Qt's item index now works: the scene rect is fitted to the board instead of
  spanning the whole canvas, so hit tests and tile renders look only at nearby
  items (hover 48 ms to 6 ms, one tile 7.2 ms to 0.33 ms).
- Panning and zooming with everything selected: about 85 ms to 10 ms per
  frame. Selection outlines, the gizmo and the other overlays compute what
  they need once per change, not once per frame.
- Selecting no longer re-renders tiles; select all 1.2 s to 0.14 s.
- Rubber band over a big board: 742 ms to 66 ms per move. Panels follow the
  band at most every 120 ms and catch up at release.
- Dragging a big selection: 418 ms to 166 ms per move, release 5.7 s to
  0.33 s. Still slow for thousands of items.
- New command `set_attrs_many({node: {attr: value}})`: what moving several
  items now writes (one command instead of one `set_attrs` per item).

### Added — Name labels

- New **Name Labels** plugin (`name_labels`): a **label button** on the
  selected image, movie or sequence (or `Shift+N`, or *Show Name Label*)
  shows a caption with the item's name in its bottom-left corner. It is an
  ordinary text note parented to the item, so it can be restyled, and saving,
  undo and copy/paste need nothing new.
- Hiding a label only hides it: showing it again brings back its edited text,
  style and position. `Delete` removes it.
- Labels are **locked to the corner** by default: they can be selected but not
  dragged, and they move to the new corner when the item is cropped or
  resized. The **lock button** beside a selected label (or *Unlock Label
  Position*) lets you drag it, and clicking it again snaps it back.
- A new label's text is 5% of the item's height, so it scales with the
  item. Any resizing you do to it is kept. Labels follow renames (and a duplicate's new name) until their
  text is edited by hand. *Reset Label* restores the name.
- **Show on new items** (Canvas settings in the Attribute Editor, a
  preference for all boards): every image, movie or sequence you import, drop
  or paste gets a label straight away. Images, movies and sequences now emit
  a `media.added` scene event when created from a file or pasted data.
- `name_labels.*` commands: `show`, `hide`, `toggle`, `remove`, `pin`,
  `unpin`, `toggle_pin`, `reset`, `labels_of`, `label_new`, `set_label_new`.

## [1.4.0] - 2026-11-08

### Added — Colour management (OCIO)

- New **Colour Management (OCIO)** plugin (`ocio`): EXR images and EXR
  sequences can be shown through an OpenColorIO **display / view** (and an
  optional **look**) instead of the plain sRGB curve, so renders look as they
  do in Nuke, RV or the renderer's viewer.
- Config from **`$OCIO`** (the board then starts in OCIO mode), else OCIO's
  built-in **ACES CG** config; the built-in *ACES Studio* config can be
  picked, or any `.ocio` / `.ocioz` file opened with a file dialog
  (**Browse…** in the Colour panel, *File → Colour Management → Open OCIO
  Config…*); invalid files are refused. *Reload OCIO Config* re-reads an
  edited one.
- **Colour** panel in the Attribute Editor with nothing selected: mode
  (built-in sRGB / OCIO), config, display, view, look, the board's default
  input colour space, and **Save with this board**, which stores the settings
  in the scene (`plugins.ocio`, undoable) instead of your preferences. A
  board whose config is missing falls back with a warning.
- Per-image **Input** colour space (`colorspace` attribute) in the *EXR View*
  section; *Auto* uses the board default, then the config's file rules, then
  its `scene_linear` role. Exposure applies before OCIO, gamma after; alpha is
  shown raw.
- `ocio.*` commands: `set`, `save_with_board`, `toggle`, `info`, `displays`,
  `colorspaces`, `looks`, `reload`, `pick_config`, `install_support`;
  `exr.set_view(colorspace=…)`.
- The `opencolorio` and numpy packages are optional (*Image → Install OCIO
  Support…*); without them, or in built-in mode (the default without
  `$OCIO`), EXRs look exactly as before.

### Added — for plugin authors

- `ImageDecoder.snapshot(attrs)`: main-thread state handed to `open_reader`
  as a third argument when an image opens.
- `color` service (`display()`, `key()`, `settings()`).

## [1.3.0] - 2026-11-08

### Added — EXR images

- New **EXR Support** plugin (`exr`): OpenEXR images on the board through a
  per-image view: linear → sRGB with **exposure** (stops),
  **gamma**, **layer / AOV** (multi-part files included) and **channel**
  (RGB, R, G, B, A, luminance). *EXR View* section in the Attribute Editor,
  `[` / `]` for exposure, `exr.*` commands (`set_view`, `adjust_exposure`,
  `cycle_channel`, `reset_view`, `layers`).
- On by default. Showing pixels needs the **OpenEXR** and **numpy** Python
  packages, declared *optional* so they're never installed unasked: *Image →
  Install EXR Support…* (`exr.install_support`) installs them in the
  background and EXRs show without a restart. The app itself stays numpy-free. Without them an
  EXR shows a card at its real size explaining how to turn support on.
- **EXRs and numbered files are always linked** when added (`shot.0001.png`,
  `frame12.jpg`: render frames, including frames added as separate images
  with sequence detection off), whatever *Embed New Images in Scene* says, so
  boards stay small; *Embed in Scene* / `import_image(embed=True)` still embed
  one on purpose.
- EXR sizes and layers come from the file headers, read in pure Python
  (`core.imagesize.exr_info`), so headless bounds, batch and MCP tools work
  without OpenEXR. Embedded EXRs have the MIME type `image/x-exr`.
- Decoded float pixels are cached (`PIXELREF_EXR_MEMORY_MB`, default 512), so
  view changes only re-run the view transform; levels are box-filtered in
  linear light. The previous view stays on screen while a new one decodes.

### Added — Image sequences

- New **Image Sequences** plugin (`sequence`) and `sequence` node: numbered
  frames (`shot.####.exr`, any image format) played like a movie, always
  linked by pattern (`#`, `%04d`, `@@@@` and `$F4` accepted) with
  `first` / `last`, `fps`, `loop`, `autoplay` and `missing` (hold / black).
- Dropping a folder of frames or several frames makes one sequence (stills in
  the drop stay images); *File → Insert Image Sequence…*; *Show Sequence
  Folder*.
- **Refresh Frames** (`Shift+F5`, right-click *Image* menu, and a button in
  the new *Sequence* section of the Attribute Editor): picks up frames a
  render added since, extending the range and showing frames that appeared
  inside it; with nothing selected, every sequence on the board. Nothing is
  watched automatically. The *Sequence* section also lists what's on disk. Detection can be turned
  off (*File → Dropped Frames Become Sequences*).
- Works with the playback transport, filmstrip and per-frame annotations; the
  frame display shows the file's frame number too. Frames are decoded in the
  background and ahead while playing, and playback drops frames rather than
  slowing down. EXR frames use the EXR view.
- `sequence.*` commands: `import_sequence`, `import_sequences`, `rescan`,
  `info`, `set_detect`.

### Fixed

- Movies (and now image sequences) lost their generated *Attributes* editor
  (path, loop, volume…) because the Playback and Frame Notes sections replaced
  it; those sections now add to it (`generic=True`).

### Added — for plugin authors

- `image.decoders` extension point (`ImageDecoder`): teach the image plugin a
  format Qt can't read, with background decoding, levels and the memory budget
  for free. `ImageApi.register_ext()` / `supported_exts()`.
- `sequence.started` extension point (like `movie.started`).

## [1.2.0] - 2026-11-02

### Added — Code blocks

- **Code blocks** (new built-in plugin): a canvas item for showing source code, with a monospace font,
  syntax highlighting (Python, JavaScript, TypeScript, JSON, C, C++, C# and more), optional word wrap and
  line numbers, light and dark themes, width handles and one-click copy. A new block starts with a
  "Hello, World!" line to replace.

### Added — Pasted text and workspaces

- **Long pasted text wraps.** Text pasted onto the canvas wraps at a default width (400) instead of
  running on as one long line; short text keeps its natural size. Change the width with *Pasted Text
  Width…* in the canvas menu (Text submenu) or command search; 0 turns wrapping off. The setting is
  remembered.
- **Contact Sheet workspace.** A new default workspace pairs the canvas with a contact sheet. Existing
  boards keep the workspaces they already have.
- The quick-edit bar's dropdown lists now follow the dark theme instead of showing a white popup.

### Fixed — Updates (preparation; installing is still off)

- Found while rehearsing an update on Windows: the update journal could fail to save while another
  process had it open, and an update that was undone left no pixelRef running. Both are fixed. In-app
  installing remains disabled in this release; the status-bar "Update available" note is unchanged.


### Added — Progressive zoom rendering

- **Smooth zooming on busy boards**: while the zoom changes the canvas now shows a coarse overview of the
  board instead of drawing every zoom step in full, then sharpens it once the zoom stops. On the test
  boards the frame time while zooming fell from 60-155 ms to about 18-23 ms (5000-item board: 105-111 ms
  to 18-20 ms). The picture is briefly soft during a zoom, and the background grid may only show near the
  board until you stop. Turn it off in *View → Progressive Zoom Rendering* (remembered), or with
  `PIXELREF_TILE_PROGRESSIVE=0`. Memory use rises by roughly 10-50 MB while a busy board is open.
- Faster panning with linked views and with high-rate mice or trackpads: camera changes are reported once
  per step, the minimaps update once per pass, and pointer drags are applied once per event-loop pass.
- Zooming out on boards of thousands of items no longer stalls for ~40 ms per wheel notch.
  Measurements and method: [docs/performance/](docs/performance/README.md).

### Added — Persistent Files list (in progress)

- **Restore Previous Workspace**: the Files list, its order and each file's last view are saved and
  come back on launch. Only the active board loads; the rest stay dormant until selected. Design and
  phases: [docs/design-persistent-workspace.md](docs/design-persistent-workspace.md).
- Startup restore now has three modes (`workspace`, `list`, `empty`). *Resume Last Session on Launch*
  maps to `workspace`; the default is unchanged.
- Only the first pixelRef window saves the workspace; windows from *Open in New Window* and a second
  launch never overwrite it.

- **Close files**: a small × on each Files row, plus Close, Close Others and Close All in the row's
  right-click menu and the File menu (`Ctrl+Shift+W` closes the current file). Closing only removes a
  file from the Files list (it stays in Recent Files); unsaved boards are asked about first, with
  one dialog for several, and Cancel or a failed save closes nothing.

- **Colour labels**: right-click a file in the Files panel > *Set Colour* (blue, green, yellow, orange,
  purple, pink) or *Remove Colour*; also in command search (*Colour File: ...*). A narrow strip on the
  row shows it, separate from the active highlight and the unsaved border. Labels are remembered per
  file path in your settings (never inside a `.pxref`), so they survive closing, reopening and restarts.

- **Lighter parked boards**: switching away from a board with no unsaved changes no longer serializes
  it or keeps a copy in memory (with embedded photos that was the whole file, per board); it reloads
  from disk when selected. Boards with unsaved changes still keep theirs. Switching between files in
  the list no longer reorders Recent Files.

- **Missing files**: a listed file that no longer exists (unplugged drive, moved folder) shows a warning
  sign and a muted name, stays in the list and in the saved workspace, and never blocks startup. Existence
  is checked in the background and not more than every 30 seconds. Selecting one says so quietly instead
  of showing an error. Right-click > *Locate File...* points the entry at the file's new location, keeping
  its place and colour.
- The start screen marks recent files that are **already open**; clicking one switches to it instead of
  opening it again.

- **Unsaved work in every open board is protected.** Each board with a file keeps its own recovery
  copy, so a board you switched away from with unsaved edits survives a crash too (before, only the
  board on screen did). After a crash, one dialog offers every board with recoverable work. With
  Session Resume on, quitting no longer asks about such boards: they are kept and offered back at the
  next launch. A file that changed on disk since is flagged and is never overwritten by a restore;
  an unreadable copy is set aside, not deleted.

### Fixed

- The *Resume Last Session on Launch* checkbox on the start panel is now always shown, so the setting
  can be found (and switched off) from the very first launch; it used to appear only after a session
  that had something on the board.
- Closing and reopening pixelRef brought back the open files only if you had found and ticked *Resume
  Last Session on Launch*. Restoring is now on by default (list, order, colours and the board you were
  on; only that board loads). If you had turned it off yourself it stays off. Because the board on screen
  is kept for you, closing with unsaved work no longer asks to save: it is offered back next launch.
- Clicking another file in the Files panel (or *Next Open File*, or a start-screen card for an open
  file) while on an Untitled board with work in it replaced the board without asking. It now asks
  Save / Discard / Cancel first.
- Memory no longer climbs every time you switch boards or open another file: decoded images of boards
  you had left stayed in memory (about 14 MB per switch with big photos, 1.4 GB after 90 switches in a
  test). With ten large boards it now stays around 240 MB.
- Quitting with Session Resume on silently dropped unsaved edits in boards parked in the Files list.
  It now asks (the current board is still kept by Session Resume without a prompt).

### Added — Fully portable mode

- A `portable.toml` beside `pixelRef.exe` keeps settings, plugins, recovery files, caches, managed
  Python packages and the default boards folder in `user-data/` next to the program. Opt-in; see
  [docs/packaging.md](docs/packaging.md#fully-portable-mode).

### Added — Update discovery

- **Quiet update check**: about once a day pixelRef reads GitHub's public release
  list in the background and shows *Update available* in the status bar when a
  newer version exists. *Check for Updates…* (canvas menu) checks now;
  *Update Settings…* (command search) sets the channel and turns checks off.
  Discovery only: nothing is downloaded or installed. See
  [docs/update-architecture.md](docs/update-architecture.md).

### Added — Tags and Find

- **Find panel** (`Ctrl+F`, *Find…* in the canvas menu): searches names, tags,
  types, notes, metadata and text as you type. `Enter` goes to the highlighted
  item (gliding; `Alt+Left` comes back), `Shift+Enter` selects every match. Query
  syntax: words, `"phrases"`, `#tag` (`#a,b` either, `#sky*` wildcards), `type:`,
  `name:`, `note:`, `key:value` (metadata), `-term`. With the field empty it lists
  the board's tags. *Find Similar (Same Tags)* in the canvas menu.
- **Tags section** in the Attribute Editor: tag chips with autocomplete, for one
  item or a whole selection (partial tags show a count and a **+**). Clicking a
  tag finds everything carrying it.
- Kernel commands `add_tags`, `remove_tags`, `set_tags` (one undo step each,
  touching only nodes that change) and `list_tags`; `find.search` (alias `find`),
  `find.select`, `find.locate`, `find.similar`, `find.show`; the `find` service
  (a headless search index); `pixelref.plugin_api.clean_tags`.

### Fixed

- The quick editor's *Tags* field, with several items selected, replaced every
  item's tags with the first item's. It now adds and removes only what you changed.

### Added — Finding the other end of a link

- Off-screen linked elements of the selection get a **chip on the view's edge**
  pointing at them. Click it to glide there.
- **Double-click a link** to go to its far end, or a selected link's end handle
  to go to the other end.
- **Linked To** sub-menu in the canvas menu, a **Links** section in the
  Attribute Editor, and a **link-count badge** on selected and hovered elements.
  Each lists the elements at the other ends; pick one to go there.
- **Hover highlight** (Select tool): hovering an element outlines its links and
  what they lead to. Toggle it with *View → Highlight Links on Hover*.
- Jumps are remembered per view: **`Alt+Left` / `Alt+Right`** (*View → Go
  Back / Go Forward*) restore the camera and the selection.
- Commands: `links.go_to`, `links.follow`, `links.back`, `links.forward`,
  `links.set_hover_highlight`; context key `links.connected`.

### Added — Extract Color Palette

- **Extract Color Palette** (`color_palette` plugin; *Image* menu, `Ctrl+K`,
  `color_palette.extract(image=None, count=None)`) turns an image's dominant colors into
  a backdrop of rectangle swatches linked to the image. Extracting again updates the
  palette linked to that image; a palette whose link was deleted is ignored and a new one
  is made. Runs only on request, one undo step, works headless. See the user guide.

### Added — Editable PNG exports

- PNG exports embed the exported part of the board (a `.pxref` document, linked
  images included) in a private `pxRF` chunk, so dropping the PNG onto a board
  rebuilds the editable objects at the drop point as one undo step. `Shift`+drop
  imports the flat picture; ordinary PNGs are unaffected. Embedded images can make
  exports much larger: *File → Embed Editable Scene in PNG Exports* (setting
  `embed_scene_metadata`, on by default) turns it off, which gives the
  existing flattened export. `export.render` gained `embed_scene`.
- `import_scene` and the new merge code keep links, image references and click
  actions pointing at the copies when ids collide.

### Added — Snap to grid

- **Snap to grid** (`snap` plugin) — `Alt+'`, *View → Background → Snap to
  Grid*, or the *Snap to grid* toggle (magnet icon) in the Attribute Editor's
  Canvas panel. Dragging snaps the selection's nearest edges to the background grid
  (its *Grid size*), moving a multi-selection as one block; dashed guides show
  the grid lines it snapped to. Zoomed far out, it snaps to the coarser lines
  the background draws there, so items always land on a visible line. Gizmo scaling puts the dragged handle on a grid
  line. Hold `Ctrl` while dragging to flip snapping for that drag.
- **Snap Selection to Grid** (*Transform* menu, `snap.to_grid`) lines each
  item up on the grid; works headless too.
- Plugins can add their own settings rows to the Canvas panel through the new
  `canvas_background.rows` extension point (`CanvasRow`).

## [1.1.0] - 2026-10-24

### Added — Files panel (multi-file management)

A new **Files** tab on the right-hand panel bar (next to the existing panels)
for switching between files deliberately opened in the current window,
Notepad++-style — not a recent-files list.

- **Per-window open-files registry** — only files opened in *this* window are
  listed (plugin opens, startup arguments, and session resume all register).
- **Fixed order, user-reorderable** — drag-and-drop rows to reorder; the order
  is preserved for the session.
- **Seamless switching with resume** — switching files captures the current
  file's scene text and camera state, so you resume exactly where you left off
  (including unsaved edits, which are a temporary state — no prompt on switch).
- **Unsaved-changes indicator** — files with unsaved changes get an orange
  border; the active file is highlighted with the accent colour.
- **Double-click preference** — *Settings → Open files on double-click*:
  **Current Window** (default) or **New Window** (spawns a separate pixelRef
  process).
- **Multi-file close prompt** — closing with unsaved work in several files
  shows a checkbox dialog to pick exactly which files to save; a single dirty
  file keeps the classic Save / Discard / Cancel prompt.
- **Right-click actions** — Open in New Window, Copy Path, Open Containing
  Folder.

### Fixed

- `QMimeData` import error on plugin activation (moved to `PySide6.QtCore`).
- `AttributeError: 'str' object has no attribute 'path'` in the Files panel's
  unsaved-state sync (new `open_files_state()` accessor returning
  `(path, unsaved)` pairs).
- Newly opened files not appearing in the Files panel (a `scene.opened` hook
  now registers every open path, covering plugin opens, startup args, and
  session resume).
- Test-suite hang: the multi-file close dialog blocked offscreen tests; the
  single-file path now uses the mockable `QMessageBox` prompt.

## [1.0.2]

- Previous release (see git history for details).
