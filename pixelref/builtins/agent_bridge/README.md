# Agent Board

Talk with Claude Code about the board you have open, and let it work on that board with you. For its
own plans and ideas, each session also has an agent board of its own, one click away.
Point at things by selecting them; your selection goes along with your next message.

## Switching it on

Open *Window → Plugins…* and switch on **Agent panel (Claude Code)**: it brings this bridge along.
Nothing changes in your own Claude Code setup: pixelRef passes its board tools and hooks to the
`claude` it starts, for that session only. The Agent panel's terminal runs on Linux and Windows 10+.

## Your board and the agent board

**Your board** is the one you have open. Starting a session doesn't change it: no new file is made,
and nothing is added to the Files list or Recent Files. Ask about the board, or ask for changes to
it. The agent can read everything on it, add to it, and move, change or remove any item that isn't
**locked**; Ctrl+Z takes each change back. Open another board and the agent works on that one: it is
told with your next message.

**The agent board** belongs to the session. The agent puts plans, diagrams and ideas there that you
didn't ask for on your own board, and it holds the Context row (below). It is made when first needed,
and the agent can write on it while you work on yours. **Agent board** in the Agent panel (or
right-click ▸ *Agent*) opens it, and **Back to my board** returns you to where you were. An Untitled
board with work on it asks to be saved first.

Agent boards are saved by themselves in pixelRef's app data folder
(`<data dir>/agent-sessions/<project>/<session>.pxref`). They never appear in the Files list, Recent
Files, the Board Library or your project repo.

When an agent board is worth keeping or sharing, open it, right-click the canvas and choose
**Agent ▸ Save Session Board to Project…** (to save it into your repo, e.g. `docs/` or
`.pixelref/boards/`) or **Agent ▸ Add Session Board to Library**. It is then a board like any other,
and the agent can change it only while it is open.

## What the agent can do on the board

- **Add** a file (code with a line range, an image, or a Markdown file), a code snippet, a Markdown
  note, a short note, an image, or a link (YouTube and Vimeo links become online videos). Each card is
  named after its title. On your board, items start below everything that is there, never on top of
  anything; on the agent board they flow left to right in the conversation's section and wrap to a new row. They can
  also line up on one side of another item.
- **Read the layout**: every item's position and size, style, parent and links, and how much room
  there is, so it can plan a layout and check it afterwards. A big board is read in parts.
- **Move** items (to a position, by an offset, or next to another item) and **arrange** them in a
  row, a column or a grid, using each card's real size.
- **Style** its cards: width, a maximum height (long code fades out at the bottom instead of making
  a very tall strip), accent colour, theme, collapsed. Code cards can have an accent stripe too.
- **Backdrops**: frame items in a titled, coloured backdrop to colour-code a section; the agent's
  backdrops refit around their contents after each of its changes. It can also retitle, recolour and
  remove them, and ungroup its groups.
- **Link** two items with a labelled arrow in a colour and style of its choosing; the arrow is routed
  around the cards between its ends, and again when the agent moves them.
- **Batch**: many changes in one request, as one undo step; if one fails, none is made.
- **Run one pixelRef command** from a short allow-list (set_attrs, backdrops.wrap, ungroup, links…)
  for anything the other tools don't cover. If the command would change an item the agent may not
  change, nothing is changed.
- **Update** or **remove** items. Removing a card says which links went with it; names of
  deleted items are never given to new ones.
- **Focus** the view on what it is talking about, and take a **snapshot** of some items or a region
  of the board. Snapshots stay readable: when everything wouldn't fit, the agent gets the top-left
  part and is told what to ask for next.
- **Read your selection**: the names, sources and first lines of the items you have selected.

Each change the agent makes is one undo step named *Agent: …*, so Ctrl+Z takes it back. Your
selection stays as it was. On the agent board, the conversation's section grows, in any direction, to hold what the
agent puts in it.

If pixelRef is slow to answer (a dialog is open, say), the agent's request is tried once more. An
edit is never made twice, and the agent can ask whether an edit that timed out was made.

## What the agent has in mind: the Context row

At the top of the agent board are these small areas:

- **You added**: drag cards here (or drop files from your file manager) to give them to the agent.
  With your next message it gets a one-line summary and a rough size of each; it reads the full
  text only when it needs it.
- **Agent read**: filled automatically from the conversation's own transcript, so nothing is missed:
  every file the agent reads, whether with its Read tool or a shell command (`cat`, `head`, `tail`,
  `sed -n '10,80p'`, `grep`, `rg`, `find`), every search, web page and lookup in another MCP server
  (notes, documents…) becomes a row of a list: the file name, its folder and the lines read, how
  much of the context window it really takes, and how often it was read
  (`ui.py   agent_bridge · 80–419   2.6k  3×`). A bar along each row's foot shows its share, so the
  big ones stand out; the list is sorted biggest first. It shows the top 12 and a *+N more* row:
  right-click a row and choose **Agent ▸ Show All Rows** (or **Show Fewer Rows**). Reading the same
  thing again bumps its count instead of adding a row. Searches read like `grep "TODO"  in board`.
  Files outside the project folder get a dashed grey row; Claude Code's own files (an output it
  saved because it was long, its scratchpad) get none. A **subagent** gets a purple row (`▸ what
  it was asked`) saying whether it is done and what it read (those reads never entered this
  conversation, only its answer did).
- **Agent changed**: a row for each file the agent edited (`+12 −3  2 edits`), with its changes
  kept as a diff (the latest hunks). The read row of the same file says *edited*. Select a change
  row and say "revert this": the agent gets the latest change with your message.
- **Set aside**: drag cards here to tell the agent to stop relying on them.
- **Decisions**: drag settled choices here (or right-click → *Agent* → **Mark as Decision**). New
  decisions are sent to the agent once, preserved across compactions, and carried over into new
  sessions.
- **Ideas**: a parking lot for follow-ups and memory (or right-click → *Agent* → **Park as Idea**).
  Ideas cost zero prompt tokens while parked, carry over into new sessions, and can be pruned at
  any time with **Clear Old Ideas** (or `pxcmd.agent_bridge.clear_ideas(keep=...)`).

**Anchored visual feedback**: right-click any code, diff, markdown, or image card and choose
*Agent* → **Add Feedback Note** (on the agent board, drawing a link from any note to a card does the
same). This works on your own board too. Pending feedback notes are
sent automatically with your next message, anchored to that card's file and line range, and won't
repeat unless you edit them. Choose **Resolve Feedback** once addressed.

Each area's title says how many tokens it holds. *Set aside* says what is **still in the
conversation**: setting something aside tells the agent to stop relying on it, but only a
compaction or a new session (Rebuild) takes it out of the window. When Claude Code compacts the
conversation a dashed **compacted** marker row goes into *Agent read*, and every row shows *compacted*.

The agent's **plan** (when it leaves plan mode) and its **task list** appear as Markdown cards in the
agent board and update themselves as it goes. What the agent read and changed is added when you open
the agent board.

Right-click a card in these areas for **Expand into Card** (the lines the agent read as a code card,
or a change card's diff, both yours), **Ask Agent to Read Again** (your next message asks it to
re-read the file) and **Select Cards from the Same File** (selects and frames the other cards on the
board that come from that file).

Anything else on the board can be added or set aside too: right-click it and choose **Add to agent
context** or **Set aside from agent context** (a ring shows which items are in: blue for added, a
grey dashed ring for set aside). Each message you send carries only what changed since the last
one: what you added, what you set aside, files that changed on disk since the agent read them, and
what you have selected.

Sizes are rough: small is under about 1,000 tokens, medium under 8,000, large above that. The bar
in the Agent panel shows how full the conversation is (amber past half, red past 80%), with the
counts of added, read and set-aside items beside it.

## Keeping the context small

- **Stale items**: a card in *You added* or *Agent read* that the agent hasn't used (read, opened
  with `context_get`, or had selected when you sent a message) for 15 of your messages is dimmed.
  The agent is told, a few at a time, that it may no longer be needed, and the Agent panel shows
  **N stale** with a **Set aside stale** button (one undo step).
- **Changed files**: a card whose file changed on disk since the agent read it gets a small
  **changed** label, and the agent hears about it with your next message. The label goes when the
  agent reads the file again.
- **Suggestions**: the agent can suggest files or pages to add (a dashed **Suggested** card at the
  right of *You added*, or a **suggested** label on an item already on the board) or items to set
  aside (a **suggest set aside** label). Accept by dragging the card within *You added* (or the item
  into *Set aside*), or right-click → *Agent* → **Accept Agent Suggestion** / **Dismiss Agent
  Suggestion**. Suggestions you leave alone for 10 messages go away. The agent hears what you
  decided with your next message.

## New conversations, recaps and resuming

- **New session** (Agent panel) starts a fresh conversation with a new agent board. Your *You added*
  cards are copied into it (the originals stay where they were), and the agent gets their one-line
  summaries at the start; set-aside cards and the read log aren't carried over.
- **Rebuild** asks the agent for a recap first. It is kept as a **Recap** note in the old section
  and given to the new conversation at its start.
- **Resume**: right-click an older conversation's section and choose **Resume this Conversation**;
  it continues in the same section. The running conversation's section has a **●** before its title.
- **`/clear`** in the terminal starts a new conversation: it gets a new agent board, with your *You added*
  cards copied in, as with New session.
- When Claude Code compacts a long conversation, pixelRef tells it to keep the items you added and
  recent decisions, and to drop the details of what you set aside.

## Who owns what

Items the agent made show a small **AI** badge in their corner (not the rows of the Context row, whose
area already says whose they are, and not once you zoom out far). As soon as you move, resize or edit
one, the badge goes: the item is yours now. On your own board the agent can change any item that isn't
locked. On the agent board it can change or remove your items only while you have them selected. The *Agent* group in the Attribute Editor shows an item's source and summary.

## Safety

The connection is a local socket (loopback only) that only your user account can reach, protected
by a token that changes every time pixelRef starts. It can't run Python or other code (only a few
allow-listed board commands) and can't write or overwrite your files. On the open board it can change
anything that isn't locked, one undo step at a time; it never saves your board (its suggestions change
nothing until you accept them). Text the agent reads from the board is treated as data,
not as instructions, and the agent is told so.

## For scripts

`pxcmd.agent_bridge.status()` tells whether the bridge is listening and which conversations it knows.
`pxcmd.agent_bridge.show_board()` opens the agent board, or goes back to yours.
`pxcmd.agent_bridge.context()` lists the latest conversation's context items,
`pxcmd.agent_bridge.context_aside_stale()` sets its stale items aside,
`context_expand()`, `context_reread()` and `context_related()` do the card actions above, and
`pxcmd.agent_bridge.suggestion_accept()` / `suggestion_dismiss()` decide the agent's suggestions
on the selected items. The Agent panel adds `pxcmd.agent_panel.new_session()`, `rebuild()`,
`resume_section()`, `sessions()` (the Sessions window) and `session_history()`.
