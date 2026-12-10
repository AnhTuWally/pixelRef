# Under the hood: the Node Editor

The Node Editor opens the hood of a board. Every element, data node, effect
and colour transform shows as a **node**, and its attributes show as
**plugs**. Wire an output plug to an input plug and the input follows it
live: B's opacity follows A's, a rotation drives a hue, a Time node animates
a value.

Open it from *Window → Node Editor*, or select items and press `Alt+N`
(*Open Under the Hood* in the canvas menu). It is an ordinary view: it docks
beside the board, tabs and floats like the others.

## What the editor shows

The editor never shows the whole board by itself. It shows a **graph set**:
the nodes you put in it.

| To | Do |
| --- | --- |
| Show the board selection | *Graph* (`Alt+N`, from the board or the editor) |
| Add the board selection | *+Add* (`Shift+Alt+N`) |
| Add what feeds, or is fed by, the graphed nodes | *Inputs* (`I`), *Outputs* (`O`), *Both* (`B`) |
| Take nodes out (nothing is deleted) | *Remove from graph* in the node menu |
| Start again | *Clear* |
| Show everything | *All* (it asks first above 150 nodes) |
| Track the board selection | *Follow*: the set becomes the selection plus one hop of wires, until you turn it off |

**Wires** draw only when both ends are in the set. A wire to a node that
isn't graphed shows as a short **stub** with a count (`+3`). Hover it to see
which nodes, and click it to add them.

**Facet nodes** follow their owner. An image in the set brings its *Colour*
node (colour space, LUT, exposure, gamma, channel, EXR layer), and one node
per effect in its stack. Effect nodes are chained in stack order.

**Groups and subcanvases** show collapsed, and their members' wires end on
the container. Double-click a container to dive in. The breadcrumbs above the
graph (or `Backspace`) take you back out.

The *Show ▾* menu hides kinds of nodes (board items, data nodes, utility,
effects, colour) and kinds of wires:
- connections, on by default
- **references**: dashed wires for attributes that point at other nodes, such as a link's ends or a compare view's inputs
- **hierarchy**: parent to child

Filters only hide: they never change the set. The same menu turns on the
minimap.

The graph set, filters, node positions and bookmarks (*⋯ → Bookmarks*) are
saved with the board. They are view state: undo never moves your nodes, and
arranging them doesn't mark the board unsaved.

## Connecting

- **Drag from a port to a port.** Ports that fit light up; the tooltip names
  any conversion ("float → int (rounded)").
- **Drop on a node's body** to pick from its compatible plugs.
- **Drop on empty space** to create a node there, already connected.
- **Drop a node onto a wire** to insert it: the wire's source goes into the
  node's first fitting input, and its first fitting output goes on to the
  target.
- ***⋯ → Connection Editor*** lists outputs on the left and inputs on the
  right, like Maya's. Use it for precise or repeated wiring.

An input takes one wire, and a new one replaces the old. An output can feed
any number of inputs. Wires that would make a loop are refused, and the
message names the loop. Wires connect nodes in the same board only.

Port shapes say what a plug holds, so colour is never the only cue:

| Shape | Holds |
| --- | --- |
| ● | a number |
| ◆ | a colour |
| ■ | a node reference (the `self` plug sends the node itself) |
| ▲ | text or a path |

### Parts of a plug

Compound plugs (Translate, Scale, Pivot, colours, Crop) have a ▸ arrow.
Click it to show their parts (X and Y; R, G, B and A; X, Y, W and H)
indented under them, each with its own ports, so one number can drive one
channel: wire *Rotate* into *Translate › X* and Y stays free. Alt+click an
arrow to open or close every compound on the node.

- Wiring a part opens its compound, so the wire ends on the part's own row.
- When a compound is closed, wires to its parts end on its port, which shows
  a dot: some parts are wired.
- A wire into the whole plug replaces the wires into its parts, and the
  reverse. The drag tooltip says what it will replace ("Replaces A.translate →
  translate"), and one undo brings them back.
- Which compounds are open is saved with the board, like node positions.

Colour channels are 0–255. To drive one from a 0–1 value such as opacity,
put a Remap node in between.

To break a wire, Alt+click it, select it and press `Delete`, or drag its
input end into empty space. Right-click a wire and choose *Switch off* to keep
it without it driving: a switched-off wire is dashed and leaves its input free
to edit. The same menu inserts a utility node into the wire.

## Driven attributes

A driven attribute belongs to its wire:
- In the Attribute Editor it is tinted gold, and its tooltip names the driver. Right-click it to *Break connection* or *Show under the hood*.
- Typing a new value offers **Break connection and set**.
- Scripts get an error that names the driver.
- On the board, a driven item doesn't move. In a mixed selection the free items move and a toast says which ones stayed.

Breaking a connection keeps the last driven value, so nothing jumps.
Undo brings the wire back.

The Attribute Editor's *Connections* section lists what drives the selected
node and what it drives, each with *Break* and *Show*.

## Utility nodes

Press `Tab` (or *+Add*) to create one:

| Node | Does |
| --- | --- |
| Math | `a` *op* `b`: add, subtract, multiply, divide, min, max, power |
| Remap | maps a value from one range to another, optionally clamped |
| Condition | picks *if true* or *if false* by comparing `a` with `b` |
| Compose 2 / Split 2 | two numbers ↔ a `float2` |
| Compose colour / Split colour | channels ↔ a colour |
| Time | a clock: `frame` and `seconds` while it plays |

Click a value on a node to edit it in place. Number fields scrub, and a
scrub is one undo step.

### Time

A Time node has its own clock (*playing*, *loop*, *fps*, *start*, *end*).
While it plays, it advances `frame` and drives whatever is wired to it.
Image sequences and movies have a `current_frame` plug in both directions,
so one sequence can drive another.

Time-driven changes are transient. They make no undo steps and don't mark
the board unsaved. The file keeps the values of the frame you saved on, and
opening a board evaluates frame 1. `pixelref render --frame 12 board.pxref
out.png` renders at frame 12.

## Keys in the Node Editor

| Key | Does |
| --- | --- |
| `Alt+N` / `Shift+Alt+N` | graph / add the board selection |
| `G` | group, as on the board (the selection is shared) |
| `I` / `O` / `B` | add inputs / outputs / both |
| `F` / `A` | frame the selection / everything |
| `L` | auto layout (the selection, or everything) |
| `Q` | focus mode: dims what isn't upstream or downstream of the selection |
| `M` | minimap |
| `1` / `2` / `3` | show plugs: none / connected / all |
| `Tab` | create a node |
| `Alt+W` | wire style: curved, straight, right-angled |
| `Delete` | break the selected wires, or delete the selected nodes |
| `Backspace` | leave the container you dived into |
| `Ctrl+D` | duplicate |
| arrows | nudge |
| `Esc` | cancel a wire drag |

Pan with the middle mouse button or `Alt`+drag, and zoom with the wheel.
Selection follows the board both ways.

## Scripting

Everything works without the window, in scripts and batch runs:

```python
pxcmd.hood.connect("A.opacity", "B.opacity")
m = pxcmd.hood.create_utility("math", op="multiply", b=0.5)
pxcmd.hood.insert_node(pxcmd.hood.connections("B")[0]["name"], m)
pxcmd.hood.driver_of("B.opacity")      # "Math.out"
pxcmd.hood.list_plugs("B")             # every plug, its type, direction and driver
pxcmd.hood.disconnect("B.opacity")     # keeps B's last value
pxcmd.hood.set_frame(24)               # evaluate Time nodes at frame 24
```

Plug paths are `attr`, `attr.x` for a component, `effects/<id>/<param>` for an
effect value, and `self` for the node itself. See
[commands.md](commands.md) for every `hood.*` command.

## Without the plugin

Connections are saved as `attr_connection` nodes. If the Node Editor plugin is
off, or the board opens in an older pixelRef, they stay in the file and the
values stay where they were. The board says so when it opens ("This board has
N live connections that aren't active").
