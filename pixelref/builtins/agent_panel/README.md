# Agent panel

Chat with your terminal coding agent without leaving pixelRef. The Agent panel is a real terminal,
docked beside the board, running your chosen agent in a project folder you pick:

- **Claude Code** (`claude`) — full board tools (MCP), hooks, context usage bar, recaps, and
  transcript history attached per session without touching your own settings.
- **Antigravity** (`agy`) — runs `agy` in the project folder with resume (`--resume`), interactive
  prompt, and Antigravity transcript viewing; exposes `PIXELREF_AGENT_SOCKET` and
  `PIXELREF_AGENT_PROJECT` so MCP/hook configs can talk to pixelRef's board bridge.
- **Codex** (`codex`) and **Gemini CLI** (`gemini`) — built-in presets with resume support.
- **Custom command** — run any terminal agent or wrapper (for example `aider`, `opencode`, or
  `agy --model pro`), with optional `{project_dir}`, `{session_id}`, and `{socket}` placeholders.

Everything works as it does in your own terminal: the same prompt, keys, slash commands, login,
settings, skills and permissions. Linux only for now; on other systems the panel says it isn't
available yet.

## Before you start

- Install your preferred terminal agent CLI and sign in once in a normal terminal (for example
  `claude`, `agy`, `codex`, or `gemini`).
- In Window → Plugins, turn on **Agent panel** (it switches on the Agent Board bridge it needs).

## Using it

- **Show the panel**: Window → Agent, or **Ctrl+Shift+A** (also hides it again).
- **Choose an agent**: click the agent name at the top left of the panel (or run
  `pxcmd.agent_panel.set_agent("antigravity")`). A running session keeps its agent; the next one
  uses the new choice.
- **Start**: the first time, pick the project folder the agent works in. pixelRef remembers it.
  Each Start begins a new conversation, named after the folder and the time
  (for example `website 2026-12-17 14:30`).
- **Change the folder**: click the folder name at the top of the panel. A running session keeps
  its folder; the next one uses the new folder.
- **Stop**: ends the session politely (typing `/exit` or `/quit` for agents that use it, then
  SIGTERM/SIGKILL if it doesn't close). You can also exit the agent yourself.
- The bar at the top right shows how full the conversation is, once the session reports it,
  split by what fills it, read from the conversation's transcript: the system prompt, tools and
  memory (grey), messages, what you added (blue), what the agent read (green), its edits (orange),
  subagents (purple), the board's own tools and other tools. Hover it for the tokens of each and for
  what set-aside items still take; a thin amber or red line under it means past half or past 80%.
  The split is an estimate scaled to the real total.
- Beside it, **cache 99%** says how much of the latest reply came from the prompt cache. Hover it for
  the tokens read, written and not cached, the cache's lifetime (1 hour or 5 minutes after each
  request) and how long it stays warm. Once it has gone cold it turns amber and reads **cache cold**:
  your next message writes the whole conversation to the cache again, so a Rebuild costs about the
  same and starts much smaller (the Rebuild tooltip says so too). Beside it, how
  many items are in the conversation's context: added · read · set aside.

## New session, Rebuild and Resume

- **New session** ends the conversation and starts a fresh one in the same folder, in one click.
  Your **You added** items come along: they are copied into the new conversation's section and
  the agent gets their one-line summaries at the start. Set-aside items and the *Agent read* log
  stay behind, so the new conversation starts small. If no session is running, it just starts one.
- **Rebuild** does the same, but first asks the agent for a recap: it types a request into the
  terminal, the agent writes what was decided, where things stand, what's open and which files
  matter (at most 300 words), and the recap is kept as a **Recap** note in the old section and
  handed to the new session. If the agent hasn't answered within three minutes, a new session
  starts without a recap and the panel says so. While a rebuild runs, both buttons wait; **Stop**
  cancels it (and ends the session).
- Hover **Rebuild** to see how much it would free: a new session starts at about the size the
  conversation had at its first reply, plus the recap and your *You added* summaries.
- **`/clear`** typed in the terminal starts a new conversation in the same `claude`; the panel follows
  it (its bar, Rebuild and Sessions), and the board gives it a new section that keeps *You added*.
- The **Rebuild** button lights up amber once the conversation is half full and red past 80%:
  a rebuild then keeps the next conversation small, instead of Claude Code compacting this one.
  When Claude Code does compact, it is told to keep what you added and drop what you set aside.
- **Resume**: right-click an older conversation's section on the board and choose **Resume this
  Conversation**. pixelRef asks before it ends the running session, then continues that
  conversation (`claude --resume`) in the same section. The section of the running conversation
  has a **●** before its title.
- **Sessions** opens the list of earlier sessions in the project folder, newest first: every
  session started from the Agent panel (with how often it ran and its recap) and, unless you untick
  it, Claude Code sessions of the same folder started elsewhere. Select one to read it back: its
  recap and the conversation (what you typed, the agent's replies, and a line for each tool it
  used), read from Claude Code's own transcript. **Resume** continues it here, **Open board**
  opens its session board, and **Forget** takes it off the list (Claude Code keeps the transcript).
  Also in *Agent ▸ Agent Sessions…* and `pxcmd.agent_panel.sessions()`.
- **N stale** appears when context items haven't been used by the agent for a while (they are
  dimmed on the board); **Set aside stale** sets them all aside in one undo step.

## Keys in the terminal

- While the terminal has the keyboard focus, every key goes to Claude: Ctrl+C, Esc, Tab, letters.
  pixelRef's own shortcuts work again as soon as you click the board. Ctrl+Shift+A still hides
  the panel.
- **Copy**: select with the mouse, then **Ctrl+Shift+C**, or right-click.
- **Paste**: **Ctrl+Shift+V**, or right-click when nothing is selected.
- Web links in the output open in your browser when clicked.
- Local documents and supported files (such as Markdown `.md`/`.markdown`, images, movies, and 3D
  models—whether printed as paths, `file://` URLs, or terminal hyperlinks) can be clicked in the
  terminal or Sessions viewer to import them directly into the current pixelRef session.

## Privacy and safety

- The terminal runs your own `claude` on your computer. pixelRef adds its board tools and hooks for
  that session only, on the command line; your Claude Code settings files aren't touched.
- The board tools reach pixelRef through a local socket that only your user account can use,
  protected by a token that changes each time pixelRef starts. They can't run Python or write
  files, and change only the agent's own items or items you have selected.
- Text the agent reads from the board is passed to it as data, not as instructions.

## If something goes wrong

- *"Claude Code isn't installed, or isn't on your PATH"*: install it (above). If you installed it
  but pixelRef still can't find it, start pixelRef from a terminal where `claude` works.
- *"The terminal needs Qt WebEngine"*: this copy of pixelRef can't show web pages; online videos
  won't play either. Reinstall pixelRef, or install the Qt WebEngine package for your system.
