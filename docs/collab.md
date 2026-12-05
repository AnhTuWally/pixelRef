# Shared boards

Several people can work on one board at the same time over the local network.
Everyone edits the board directly and sees the others' edits as they happen.
One of them is the **manager**: their copy of pixelRef saves the `.pxref`
file. The others' edits reach the file through it. Being manager is only a
role, and it can be handed to someone else at any time.

This page describes how it works. The user guide's
[Working together](user-guide.md#working-together-on-a-shared-board) section
describes how to use it.

## Joining

There is no list of boards on the network. You join in one of two ways:

- **Open the board from the shared folder.** While a board is shared, a small
  file `~<name>.pxref.live` sits next to it (hidden on Windows, like Office's
  `~$doc.docx`). It holds the manager's network addresses, port and
  certificate fingerprint, a session token and the names of the people on
  the board. When you open the board, nothing pops up: the status bar shows
  "● dan-choi on this board · Join". Click it for **Join** and the list of
  people. Until you join, your copy is read-only. The token lets you in, so
  anyone who can read the shared folder can join.
  - With no live file, or a stale one (no heartbeat for 30 seconds), opening
    the board doesn't share it: click "○ Start sharing" in the status bar to
    become its manager. With *Collaboration Settings → Share boards I open*
    turned on (it is off by default), opening it makes your copy its manager.
  - A read-only copy can't be saved over the shared file while someone
    manages it. *Save As* writes a copy of your own.
- **From the status bar.** Every 15 seconds pixelRef looks for live files in
  the folders of your recent files. The status bar counts what it finds
  ("· 2 live nearby"), and clicking it lists them with their manager and how
  many people are on them. **Join** opens that board and joins it. A board
  with the same file name as yours (a copy in another folder) is marked and
  listed first. *Collaboration Settings → Show live boards from my recent
  folders* turns the list off. Only these small live files are read, in the
  background.
- **A share code**, such as `PXR-AEBA-GBAQ-…`, for people who can't reach the
  file. It packs the address, port, a secret and part of the certificate
  fingerprint, plus a check letter that catches typos. *New code* makes the
  codes given out before stop working. People who join with a code can't
  become manager, because they can't write the file.

A board can also need a **password**. The password itself is never sent.

## How edits travel

- After each finished edit, your app sends what changed: ids, attributes,
  parents and order. Whole items are sent only when they are created.
- The manager's app gives each edit the next number and sends it to everyone,
  stamped with its author.
- Your own edit shows on your screen at once. Edits from others are applied
  in number order, with yours re-applied on top.
- **Different items:** both edits apply.
- **The same property:** the last edit to reach the manager wins.
  Different properties of the same item all apply.
- Edits that arrive while you are dragging wait until you let go.
- Images travel by themselves, only to people who don't have them yet.
- Every 20 edits the manager's app sends a fingerprint of the board. A copy
  that doesn't match reloads the board from the manager.

**Holding items.** Dragging, transforming or cropping an item holds it for
everyone:

- Others see your name on it, and their drags on it snap back.
- A hold ends when you let go, when you disconnect, or after 5 seconds
  without renewal.
- Quick edits such as nudges, the Attribute Editor and renames don't hold
  anything. For those, the last edit wins.

**Undo** takes back only your own edits. If someone changed the same values
since, those values are left as they are and you are told.

## Saving

- Only the manager's app writes the board file.
- Anyone's **Save** asks the manager's app to save. Everyone sees "Saved by
  Tom", and everyone's unsaved dot clears.
- *Save As* to another file writes a private copy and leaves the shared board
  as it is.

## The manager role

- **Handing it over:** the manager clicks a person in the status-bar people
  list and picks *Make manager*. Their app saves the board, the other person's
  app takes over the live file, and everyone reconnects to it automatically.
- **When the manager's app goes away** (closed, crashed or offline):
  - The others keep working. Anyone who opened the board from its folder and
    can write there sees **Become manager**, and the first click wins.
  - That app saves straight away. The others reconnect to it and resend their
    edits that hadn't been confirmed.
- **Only one manager:** the live file has a `manager_count` that goes up at
  every change of manager. Before every save, and every 10 seconds, the
  manager's app re-reads it. An app that finds a newer count (for example
  after being cut off from the network) stops saving and joins the new
  manager.

## Who did what

Each person is their OS account: `DOMAIN\user` on Windows, the user name
elsewhere.

- If `pyspnego` is installed on both computers and they are on a Windows
  domain or have Kerberos, the account is **verified**: the domain names the
  account, not the joiner's app. A verified account is marked ✓.
- Otherwise the account is shown as reported by the joiner's app.

Every edit is stamped with its author's account, both in the
[edit trail](user-guide.md#snapshots-and-the-edit-trail) and on snapshots.

**Strict mode** (*Collaboration Settings*):
- only verified accounts may join
- an optional list of accounts may join
- only the manager saves, restores or deletes snapshots.

## Network and security

- The manager's app listens on TCP port **47821** (a setting; `0` means any
  free port). Windows may ask once whether to allow pixelRef through the
  firewall; allow it on private networks.
- Connections use TLS with a certificate made for each session. Its
  fingerprint comes from the live file or the share code, so a computer
  pretending to be the manager is refused.
- Joining needs the session token or the share code, plus the password if
  one is set. Each side proves it knows them with HMAC-SHA256 over fresh
  random values, so the secrets never cross the network.
- Cursors, selections and ghost ink are sent but never stored.
- Only the local network is supported: no internet relay and no NAT
  traversal.

## For scripts

The `collab.*` commands:

| Command | What it does |
| --- | --- |
| `collab.share(port=None, password="")` | share the open board; returns the port, the certificate fingerprint and a share code |
| `collab.share_code(renew=False)` | the share code (a new one with `renew`) |
| `collab.join_code(code, password="")` | join with a code |
| `collab.leave()` | leave or stop sharing |
| `collab.status()` | `{"shared", "role", "people", …}` |
| `collab.make_manager(person)` | hand the role to someone (name, account or id) |
| `collab.become_manager()` | take over a board whose manager left |

Implementation:
- `pixelref/core/ops.py`: change batches.
- `pixelref/builtins/collab/`:
  - `live.py`: the manager's and members' sides
  - `livelock.py`
  - `sharecode.py`
  - `auth.py`
  - `net.py`
  - `presence.py`
