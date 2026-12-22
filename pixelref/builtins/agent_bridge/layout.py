"""Where things are on the agent's section, and moving them: reading the layout, moving and
arranging items, styling them, backdrops, and routing links around cards.

Positions are always **world** coordinates of an item's bounding box (its top-left corner, width and
height), the same numbers :meth:`LayoutOps.listing` reports, so the agent can read a layout, decide,
and write it back without knowing about translate pivots or parents.

Sizes are exact in the app: before measuring, :meth:`BoardOps.sync` asks the canvas to build the
items it hasn't built yet, so a new card's height is its real laid-out height, not a guess. Headless
(tests, batch), the node types' estimates are used.

**Fitting.** After every change, backdrops the agent made fit their contents (they grow and shrink;
``agent_fit`` off keeps one as it is), then the section grows to fit everything in it, in every
direction (the section's contents keep their place on the board when it grows left or up).

**Link routing.** A link the agent draws with ``avoid`` (the default) gets waypoints that take it
around the cards between its ends: straight when nothing is in the way, otherwise over, under or
beside the cards that are, whichever is shortest. Such links carry ``agent_route`` and are routed
again whenever the agent moves one of their ends.

Runs headless, like :mod:`.board`.
"""

from __future__ import annotations

import math
import re
from typing import TYPE_CHECKING, Any

from .board import GAP, BoardError, as_list

if TYPE_CHECKING:
    from .bridge import Bridge

LINK_TYPES = ("link", "connection")
CONTAINERS = ("backdrop", "group")
SIDES = ("right", "below", "left", "above")
ALIGNS = ("start", "center", "end")
LAYOUTS = ("row", "column", "grid")
ROUTE_MARGIN = 16.0   # how far a routed link stays from the cards it goes around
BACKDROP_PADDING = 24.0
MAX_ARRANGE = 200
ROUTINGS = {"straight": "straight", "curved": "curved", "elbow": "elbow", "orthogonal": "elbow"}
STROKES = ("solid", "dash", "dot", "dashdot")
NAMED_COLORS = {
    "red": [224, 108, 117], "orange": [229, 160, 90], "yellow": [229, 192, 123], "green": [120, 190, 120],
    "teal": [86, 182, 194], "blue": [90, 155, 240], "purple": [180, 130, 230], "pink": [230, 130, 180],
    "grey": [140, 140, 148], "gray": [140, 140, 148], "white": [235, 235, 235], "black": [30, 30, 34],
}
HEX = re.compile(r"^#?([0-9a-fA-F]{6})$")
# What board_update may set, by the name the agent uses -> (attribute, kind). The attribute must
# exist on the node's type (accent_color falls back on the type's colour attribute).
STYLE_KEYS = {
    "accent_color": ("accent_color", "color"), "color": ("color", "color"), "width": ("width", "float"),
    "max_height": ("max_height", "float"), "theme": ("theme", "enum"), "collapsed": ("collapsed", "bool"),
    "font_size": ("font_size", "float"), "fill_opacity": ("fill_opacity", "float"),
    "line_numbers": ("line_numbers", "bool"), "wrap": ("wrap", "bool"), "label": ("label", "string"),
    "routing": ("routing", "enum"), "stroke_style": ("stroke_style", "enum"), "thickness": ("thickness", "float"),
    "title_size": ("title_size", "float"),
}
SIZE_KEYS = ("width", "max_height", "collapsed", "font_size", "wrap", "line_numbers", "theme")


class LayoutOps:
    def __init__(self, bridge: "Bridge") -> None:
        self.bridge = bridge
        self.session = bridge.session

    @property
    def scene(self) -> Any:
        return self.session.scene

    @property
    def board(self) -> Any:
        return self.bridge.board

    def run(self, command: str, *args: Any, **kwargs: Any) -> Any:
        return self.session.commands.execute(command, *args, **kwargs)

    # ---- Geometry ------------------------------------------------------------------------------

    def bounds(self, name: str) -> list[float]:
        rect = self.session.world_bounds(name)
        return [float(v) for v in rect] if rect else [0.0, 0.0, 0.0, 0.0]

    def union(self, names: list[str]) -> list[float]:
        rects = [self.bounds(n) for n in names]
        left, top = min(r[0] for r in rects), min(r[1] for r in rects)
        return [left, top, max(r[0] + r[2] for r in rects) - left, max(r[1] + r[3] for r in rects) - top]

    def shift(self, name: str, dx: float, dy: float) -> None:
        """Move a node by (dx, dy) in world units, whatever its parents' transforms."""
        if abs(dx) < 1e-6 and abs(dy) < 1e-6:
            return
        node = self.scene.get_node(name)
        translate = node.attrs.get("translate") or [0.0, 0.0]
        lx, ly = self.parent_delta(node.parent, dx, dy)
        self.scene.set_attr(name, "translate", [round(float(translate[0]) + lx, 3), round(float(translate[1]) + ly, 3)])

    def parent_delta(self, parent: str | None, dx: float, dy: float) -> tuple[float, float]:
        """A world offset in ``parent``'s space (its scale and rotation undone)."""
        if parent is None:
            return dx, dy
        from pixelref.plugin_api import xform

        inverse = xform.world_matrix(self.scene, parent).inverted()
        if inverse is None:
            return dx, dy
        x0, y0 = inverse.map(0.0, 0.0)
        x1, y1 = inverse.map(dx, dy)
        return x1 - x0, y1 - y0

    def place(self, names: list[str], x: float | None, y: float | None) -> None:
        """Move these nodes together so the top-left of their bounds is at (x, y)."""
        box = self.union(names)
        dx = 0.0 if x is None else float(x) - box[0]
        dy = 0.0 if y is None else float(y) - box[1]
        for name in self.top_level(names):
            self.shift(name, dx, dy)

    def top_level(self, names: list[str]) -> list[str]:
        """Without nodes whose ancestor is in the list too (they move with it)."""
        chosen = set(names)
        return [n for n in names if not any(a in chosen for a in self.scene.ancestors(n))]

    # ---- Reading the layout --------------------------------------------------------------------

    def section_info(self, section: str | None) -> dict[str, Any]:
        if section is None:
            names = [n for n in self.scene.children_of(None) if self.scene.get_node(n).node_type not in LINK_TYPES]
            box = self.union(names) if names else [0.0, 0.0, 0.0, 0.0]
            return {"id": "", "name": "", "title": "the user's board", "bounds": rounded(box),
                    "content": rounded([box[0], box[1] + box[3] + (GAP if names else 0.0), max(box[2], 2400.0), 0.0]),
                    "note": "The user's own board: bounds is everything on it, content starts the free space below."}
        node = self.scene.get_node(section)
        box = self.bounds(section)
        top = self.content_top(section)
        return {"id": node.id, "name": section, "title": self.board_title(section), "bounds": rounded(box),
                "content": rounded([box[0] + GAP, top, max(0.0, box[2] - 2 * GAP), max(0.0, box[1] + box[3] - top)]),
                "note": ("bounds: the whole section; content: the free area below its Context row, where your "
                         "items go. The section grows to fit what you put in it, so you can use more room than "
                         "content shows (keep to its left edge and below its top).")}

    def content_top(self, section: str) -> float:
        """Where the agent's items may start: below the section's title and its Context row."""
        zones = self.bridge.context.zones(section)
        bottoms = [self.bounds(z)[1] + self.bounds(z)[3] for z in zones.values()]
        if bottoms:
            return max(bottoms) + GAP
        return self.bounds(section)[1] + self.board.header(section) + GAP

    def board_title(self, name: str) -> str:
        from .board import plain_title

        attrs = self.scene.get_node(name).attrs
        return plain_title(str(attrs.get("title") or ""))

    def item_entry(self, name: str, section: str | None) -> dict[str, Any]:
        node = self.scene.get_node(name)
        attrs = node.attrs
        entry: dict[str, Any] = {"id": node.id, "name": name, "type": node.node_type}
        title = str(attrs.get("title") or "").strip()
        if title and title != name:
            entry["title"] = title
        entry["bounds"] = rounded(self.bounds(name))
        if node.parent and node.parent != section:
            entry["parent"] = node.parent
            entry["parent_type"] = self.scene.get_node(node.parent).node_type
        entry["owner"] = "agent" if attrs.get("agent_item") else "user"
        for key in ("accent_color", "color", "width", "max_height", "theme", "collapsed", "fill_opacity"):
            if key in attrs or self.scene.attr_spec(node, key) is not None:
                try:
                    value = self.session.get_attr(name, key)
                except Exception:  # noqa: BLE001  (a sparse attribute without a value)
                    continue
                if value not in (None, "", 0.0) or key == "collapsed":
                    entry[key] = list(value) if isinstance(value, tuple) else value
        if entry.get("collapsed") is False:
            del entry["collapsed"]
        if node.node_type in CONTAINERS:
            entry["children"] = len(node.children)
        if attrs.get("agent_zone") not in (None, "none"):
            entry["role"] = f"context zone ({attrs['agent_zone']})"
        if attrs.get("agent_summary"):
            entry["summary"] = attrs["agent_summary"]
        if attrs.get("agent_source"):
            entry["source"] = attrs["agent_source"]
        return entry

    def link_entry(self, name: str) -> dict[str, Any]:
        node = self.scene.get_node(name)
        attrs = node.attrs
        ends = [self.scene.name_of_id(str(attrs.get(k) or "")) if attrs.get(k) else None for k in ("source", "target")]
        entry: dict[str, Any] = {"id": node.id, "name": name, "source": ends[0], "target": ends[1]}
        for key in ("label", "color", "routing", "stroke_style"):
            if attrs.get(key) not in (None, ""):
                entry[key] = attrs[key]
        entry["owner"] = "agent" if attrs.get("agent_item") else "user"
        if attrs.get("agent_route"):
            entry["routed"] = True
        return entry

    def listing(self, section: str | None, nodes: Any = None, zones: bool = False, offset: int = 0,
                limit: int | None = None) -> dict[str, Any]:
        """Every item in the section (None: on the whole board; or just ``nodes``) with its world
        bounds, and every link touching them. ``offset`` / ``limit``: a part of a big board."""
        self.board.sync()
        zone_names = set(self.bridge.context.zones(section).values())
        if nodes:
            names = [self.board.resolve(r) for r in as_list(nodes)]
        else:
            names = []
            for name in self.walk(section):
                if self.scene.get_node(name).node_type in LINK_TYPES:
                    continue
                inside_zone = any(a in zone_names for a in self.scene.ancestors(name))
                if inside_zone and not zones:
                    continue
                names.append(name)
        total, offset = len(names), max(0, offset)
        if limit is not None:
            names = names[offset:offset + limit]
        ids = {self.scene.get_node(n).id for n in names}
        links = [n.name for n in self.scene.iter_nodes() if n.node_type in LINK_TYPES
                 and (n.attrs.get("source") in ids or n.attrs.get("target") in ids)]
        items = [self.item_entry(n, section) for n in names if self.scene.get_node(n).node_type not in LINK_TYPES]
        result = {"section": self.section_info(section), "items": items, "links": [self.link_entry(n) for n in links]}
        if offset + len(names) < total:
            result["more"] = f"{total - offset - len(names)} more items: call again with offset {offset + len(names)}"
        if not zones and zone_names:
            result["note"] = "Cards inside the Context zones are left out (zones: true lists them)."
        return result

    def walk(self, parent: str | None) -> list[str]:
        found: list[str] = []
        for child in self.scene.children_of(parent):
            found.append(child)
            found.extend(self.walk(child))
        return found

    # ---- Moving --------------------------------------------------------------------------------

    def target_of(self, relative_to: Any, side: str, align: str, gap: float, size: list[float]) -> tuple[float, float]:
        """The top-left for a box of ``size`` (w, h) on ``side`` of a node."""
        if side not in SIDES:
            raise BoardError(f"side is one of {', '.join(SIDES)}, got {side!r}")
        if align not in ALIGNS:
            raise BoardError(f"align is one of {', '.join(ALIGNS)}, got {align!r}")
        anchor = self.bounds(self.board.resolve(relative_to))
        w, h = size
        if side in ("right", "left"):
            x = anchor[0] + anchor[2] + gap if side == "right" else anchor[0] - gap - w
            y = {"start": anchor[1], "center": anchor[1] + (anchor[3] - h) / 2, "end": anchor[1] + anchor[3] - h}[align]
        else:
            y = anchor[1] + anchor[3] + gap if side == "below" else anchor[1] - gap - h
            x = {"start": anchor[0], "center": anchor[0] + (anchor[2] - w) / 2, "end": anchor[0] + anchor[2] - w}[align]
        return x, y

    def move(self, refs: Any, args: dict[str, Any]) -> dict[str, Any]:
        names = [self.board.editable(r) for r in as_list(refs)]
        if not names:
            raise BoardError("Give the node (or nodes) to move")
        self.board.sync()
        box = self.union(names)
        gap = number(args.get("gap"), GAP, "gap")
        if args.get("relative_to") not in (None, ""):
            if self.board.resolve(args["relative_to"]) in names:
                raise BoardError("A node can't be placed relative to itself")
            x, y = self.target_of(args["relative_to"], str(args.get("side") or "right"),
                                  str(args.get("align") or "start"), gap, box[2:])
        elif args.get("x") is not None or args.get("y") is not None:
            x = number(args.get("x"), box[0], "x")
            y = number(args.get("y"), box[1], "y")
        elif args.get("dx") is not None or args.get("dy") is not None:
            x = box[0] + number(args.get("dx"), 0.0, "dx")
            y = box[1] + number(args.get("dy"), 0.0, "dy")
        else:
            raise BoardError("Say where: x / y (top-left, world units), dx / dy, or relative_to with side")
        self.place(names, x, y)
        self.after_change(names)
        return {"moved": [self.short(n) for n in names]}

    def arrange(self, refs: Any, args: dict[str, Any]) -> dict[str, Any]:
        names = [self.board.editable(r) for r in as_list(refs)]
        if not names:
            raise BoardError("Give the nodes to arrange, in order")
        if len(names) > MAX_ARRANGE:
            raise BoardError(f"At most {MAX_ARRANGE} nodes at a time")
        if len(set(names)) != len(names):
            raise BoardError("A node is listed twice")
        nested = [n for n in names if any(a in names for a in self.scene.ancestors(n))]
        if nested:
            raise BoardError(f"'{nested[0]}' is inside another node in the list: arrange one or the other")
        layout = str(args.get("layout") or "row")
        if layout not in LAYOUTS:
            raise BoardError(f"layout is one of {', '.join(LAYOUTS)}, got {layout!r}")
        gap = number(args.get("gap"), GAP, "gap")
        align = str(args.get("align") or "start")
        if align not in ALIGNS:
            raise BoardError(f"align is one of {', '.join(ALIGNS)}, got {align!r}")
        if layout == "row":
            columns = len(names)
        elif layout == "column":
            columns = 1
        else:
            columns = int(number(args.get("columns"), math.ceil(math.sqrt(len(names))), "columns"))
            if columns < 1:
                raise BoardError("columns is 1 or more")
        self.board.sync()
        sizes = [self.bounds(n)[2:] for n in names]
        rows = math.ceil(len(names) / columns)
        widths = [max((sizes[i][0] for i in range(c, len(names), columns)), default=0.0) for c in range(columns)]
        heights = [max(sizes[r * columns:(r + 1) * columns], key=lambda s: s[1])[1] for r in range(rows)]
        total = [sum(widths) + gap * (columns - 1), sum(heights) + gap * (rows - 1)]
        if args.get("relative_to") not in (None, ""):
            x0, y0 = self.target_of(args["relative_to"], str(args.get("side") or "below"),
                                    str(args.get("align_to") or "start"), gap, total)
        else:
            box = self.union(names)
            x0 = number(args.get("x"), box[0], "x")
            y0 = number(args.get("y"), box[1], "y")
        placed = []
        for index, name in enumerate(names):
            row, column = divmod(index, columns)
            w, h = sizes[index]
            x = x0 + sum(widths[:column]) + gap * column
            y = y0 + sum(heights[:row]) + gap * row
            if layout == "column" or (layout == "grid" and align != "start"):
                x += {"start": 0.0, "center": (widths[column] - w) / 2, "end": widths[column] - w}[align]
            if layout != "column":
                y += {"start": 0.0, "center": (heights[row] - h) / 2, "end": heights[row] - h}[align]
            self.place([name], x, y)
            placed.append({"name": name, "bounds": rounded([x, y, w, h])})
        self.after_change(names)
        return {"arranged": placed, "bounds": rounded([x0, y0, *total])}

    def short(self, name: str) -> dict[str, Any]:
        node = self.scene.get_node(name)
        return {"id": node.id, "name": name, "bounds": rounded(self.bounds(name))}

    # ---- Styling -------------------------------------------------------------------------------

    def style_values(self, name: str, changes: dict[str, Any]) -> dict[str, Any]:
        """Attribute values for the style keys in ``changes`` (checked against the node's type)."""
        node = self.scene.get_node(name)
        values: dict[str, Any] = {}
        for key, raw in changes.items():
            if key not in STYLE_KEYS or raw is None:
                continue
            attr, kind = STYLE_KEYS[key]
            if key == "routing":
                raw = ROUTINGS.get(str(raw), raw)
            spec = self.scene.attr_spec(node, attr)
            if spec is None and key == "accent_color":
                fallback = self.session.types.color_attr(node.node_type) if node.node_type in self.session.types else ""
                spec = self.scene.attr_spec(node, fallback) if fallback else None
                attr = fallback or attr
            if spec is None:
                raise BoardError(f"'{name}' ({node.node_type}) has no {key}")
            if kind == "color":
                value: Any = color(raw)
                if spec.type == "color4":
                    value = [*value, 255]
            elif kind == "float":
                value = number(raw, None, key)
                if key == "max_height" and value < 0:
                    raise BoardError("max_height is 0 (no limit) or more")
            elif kind == "bool":
                value = bool(raw)
            elif kind == "enum":
                choices = tuple(getattr(spec, "choices", ()) or ())
                if choices and str(raw) not in choices:
                    raise BoardError(f"{key} is one of {', '.join(choices)}, got {raw!r}")
                value = str(raw)
            else:
                value = str(raw)
            values[attr] = value
        return values

    def style(self, name: str, changes: dict[str, Any]) -> list[str]:
        values = self.style_values(name, changes)
        if values:
            self.scene.set_attrs(name, values)
        return list(values)

    # ---- Backdrops -----------------------------------------------------------------------------

    def backdrop_create(self, record: dict[str, Any], refs: Any, args: dict[str, Any]) -> dict[str, Any]:
        if not self.board.has_command("backdrops.wrap"):
            raise BoardError("Backdrops aren't available (the Backdrops plugin is switched off)")
        names = self.top_level([self.board.editable(r) for r in as_list(refs)])
        if not names:
            raise BoardError("Give the nodes to put on the backdrop")
        section = record.get("section")
        structural = [n for n in names if self.bridge.context.is_structural(n)]
        if structural:
            raise BoardError(f"'{structural[0]}' is a section or a context zone: it can't go on a backdrop")
        parents = {self.scene.get_node(n).parent for n in names}
        if len(parents) > 1 and section:  # from different backdrops: onto the section first, in place
            self.run("backdrops.adopt", section, [n for n in names if self.scene.get_node(n).parent != section])
        title = str(args.get("title") or "").strip() or "Backdrop"
        attrs: dict[str, Any] = {}
        if args.get("color") is not None:
            attrs["color"] = color(args["color"])
        if args.get("title_size") is not None:
            attrs["title_size"] = number(args["title_size"], None, "title_size")
        if args.get("fill_opacity") is not None:
            attrs["fill_opacity"] = max(0.0, min(1.0, number(args["fill_opacity"], None, "fill_opacity")))
        padding = number(args.get("padding"), BACKDROP_PADDING, "padding")
        self.board.sync()
        name = self.run("backdrops.wrap", names, padding, title, self.board.free_name(title, record), **attrs)
        self.scene.set_attrs(name, {"agent_item": True, "agent_session": record.get("session_id", ""),
                                    "agent_padding": padding})
        self.after_change([name])
        return {"id": self.scene.get_node(name).id, "name": name, "contents": names,
                "bounds": rounded(self.bounds(name))}

    def backdrop_update(self, record: dict[str, Any], ref: Any, args: dict[str, Any]) -> dict[str, Any]:
        name = self.board.editable(ref)
        if self.scene.get_node(name).node_type != "backdrop":
            raise BoardError(f"'{name}' isn't a backdrop")
        done: list[str] = []
        if args.get("title") is not None:
            self.scene.set_attr(name, "title", str(args["title"]))
            name = self.board.rename_to(name, str(args["title"]), record)
            done.append("title")
        style = {k: args[k] for k in ("color", "fill_opacity", "title_size", "collapsed") if args.get(k) is not None}
        done.extend(self.style(name, style))
        if args.get("padding") is not None:
            self.scene.set_attr(name, "agent_padding", number(args["padding"], None, "padding"))
            done.append("padding")
        add = [self.board.editable(r) for r in as_list(args.get("add"))]
        if add:
            self.board.sync()
            self.run("backdrops.adopt", name, add)
            done.append("add")
        release = [self.board.editable(r) for r in as_list(args.get("release"))]
        if release:
            outside = [n for n in release if self.scene.get_node(n).parent != name]
            if outside:
                raise BoardError(f"'{outside[0]}' isn't on '{name}'")
            self.run("backdrops.release", release)
            done.append("release")
        if not done:
            raise BoardError("Nothing to change: give title, color, fill_opacity, title_size, collapsed, padding, "
                             "add or release")
        self.after_change([name, *add, *release])
        return {"id": self.scene.get_node(name).id, "name": name, "updated": done,
                "bounds": rounded(self.bounds(name))}

    def dissolve(self, ref: Any, record: dict[str, Any]) -> dict[str, Any]:
        """Take a group or backdrop away and keep what was in it, in place."""
        name = self.board.editable(ref)
        node = self.scene.get_node(name)
        if node.node_type not in CONTAINERS:
            raise BoardError(f"'{name}' is a {node.node_type}: only groups and backdrops can be ungrouped")
        if self.bridge.context.is_structural(name):
            raise BoardError(f"'{name}' is a section or a context zone")
        children = list(node.children)
        if node.node_type == "group":
            released = self.run("ungroup", [name])
        else:
            parent = node.parent
            if children:
                self.run("move_nodes", children, parent, name, "above")
            self.board.retire([name], record)
            self.run("delete", [name])
            released = children
        self.after_change(children)
        return {"removed": name, "released": released}

    def fit_backdrop(self, name: str) -> None:
        """An agent backdrop wraps its contents tightly (title bar on top), wherever they moved."""
        node = self.scene.get_node(name)
        if node.attrs.get("collapsed") or not node.children or node.attrs.get("agent_fit") is False:
            return
        content = self.union(list(node.children))
        pad = float(node.attrs.get("agent_padding", BACKDROP_PADDING) or 0.0)
        header = float(node.attrs.get("title_size", 18.0)) * 1.8
        want = [content[0] - pad, content[1] - pad - header, content[2] + 2 * pad, content[3] + 2 * pad + header]
        self.reframe(name, want)

    def reframe(self, name: str, want: list[float]) -> None:
        """Give a backdrop the world rectangle ``want``; its contents stay where they are."""
        box = self.bounds(name)
        if all(abs(a - b) < 0.05 for a, b in zip(box, want)):
            return
        dx, dy = want[0] - box[0], want[1] - box[1]
        node = self.scene.get_node(name)
        scale = self.parent_delta(name, 1.0, 1.0)  # world -> the backdrop's own units
        size = [round(max(1.0, want[2] * abs(scale[0])), 3), round(max(1.0, want[3] * abs(scale[1])), 3)]
        children = list(node.children)
        self.shift(name, dx, dy)
        for child in children:
            self.shift(child, -dx, -dy)
        self.scene.set_attr(name, "size", size)

    def fit_section(self, section: str) -> None:
        """The section grows (never shrinks) to hold its contents with a margin, in every direction."""
        children = [c for c in self.scene.children_of(section)]
        rects = [r for r in (self.session.world_bounds(n) for n in children) if r]
        if not rects:
            return
        box = self.bounds(section)
        header = self.board.header(section)
        left = min(min(r[0] for r in rects) - GAP, box[0])
        top = min(min(r[1] for r in rects) - GAP - header, box[1])
        right = max(max(r[0] + r[2] for r in rects) + GAP, box[0] + box[2])
        bottom = max(max(r[1] + r[3] for r in rects) + GAP, box[1] + box[3])
        self.reframe(section, [left, top, right - left, bottom - top])

    def after_change(self, names: list[str]) -> None:
        """Fit the agent's backdrops around what changed, re-route its links, grow the section."""
        self.board.sync()
        touched: list[str] = []
        for name in names:
            if not self.scene.has(name):
                continue
            touched.append(name)
            touched.extend(self.scene.ancestors(name))
        hosts = [n for n in dict.fromkeys(touched) if self.scene.has(n)
                 and self.scene.get_node(n).node_type == "backdrop" and self.scene.get_node(n).attrs.get("agent_item")]
        hosts.sort(key=lambda n: -len(self.scene.ancestors(n)))  # innermost first
        for host in hosts:
            self.fit_backdrop(host)
        self.board.sync()
        self.reroute(names)
        for section in dict.fromkeys(self.section_of(n) for n in touched if self.scene.has(n)):
            if section:
                self.fit_section(section)

    def settle(self, section: str) -> None:
        """Cards placed while the board wasn't on screen went by estimated sizes: with the real ones,
        move the agent's cards that overlap something down, and refit the frames around them."""
        self.board.sync()
        zones = list(self.bridge.context.zones(section).values())
        for zone in zones:
            self.bridge.context.arrange(zone)
        frames = [n for n in self.walk(section) if n not in zones and self.scene.get_node(n).node_type == "backdrop"
                  and self.scene.get_node(n).attrs.get("agent_item")]
        frames.sort(key=lambda n: -len(self.scene.ancestors(n)))  # innermost first
        for parent in [*frames, section]:
            children = [n for n in self.scene.children_of(parent) if self.scene.get_node(n).node_type not in LINK_TYPES]
            mine = [n for n in children if self.scene.get_node(n).attrs.get("agent_item")]
            placed = [self.bounds(n) for n in children if n not in mine]
            for name in sorted(mine, key=lambda n: (self.bounds(n)[1], self.bounds(n)[0])):
                box = self.bounds(name)
                top = box[1]
                while hits := [b for b in placed if box[0] < b[0] + b[2] and b[0] < box[0] + box[2]
                               and top < b[1] + b[3] and b[1] < top + box[3]]:
                    top = max(b[1] + b[3] for b in hits) + BACKDROP_PADDING
                self.shift(name, 0.0, top - box[1])
                placed.append([box[0], top, box[2], box[3]])
            if parent != section:
                self.fit_backdrop(parent)
        self.board.sync()
        self.reroute([section])
        self.fit_section(section)

    def section_of(self, name: str) -> str | None:
        if self.scene.get_node(name).attrs.get("agent_section"):
            return name
        return self.bridge.context.section_of(name)

    # ---- Links ---------------------------------------------------------------------------------

    def link_attrs(self, args: dict[str, Any]) -> dict[str, Any]:
        attrs: dict[str, Any] = {}
        if args.get("color") is not None:
            attrs["color"] = color(args["color"])
        routing = args.get("routing") or args.get("style")
        if routing is not None:
            if str(routing) not in ROUTINGS:
                raise BoardError(f"routing is one of {', '.join(ROUTINGS)}, got {routing!r}")
            attrs["routing"] = ROUTINGS[str(routing)]
        if args.get("stroke_style") is not None:
            if str(args["stroke_style"]) not in STROKES:
                raise BoardError(f"stroke_style is one of {', '.join(STROKES)}")
            attrs["stroke_style"] = str(args["stroke_style"])
        if args.get("thickness") is not None:
            attrs["thickness"] = max(0.5, min(20.0, number(args["thickness"], None, "thickness")))
        return attrs

    def reroute(self, names: list[str]) -> None:
        """Route again the agent's routed links whose ends are (in) these nodes."""
        moved: set[str] = set()
        for name in names:
            if self.scene.has(name):
                moved.add(self.scene.get_node(name).id)
                moved.update(self.scene.get_node(d).id for d in self.walk(name))
        if not moved:
            return
        for node in list(self.scene.iter_nodes()):
            if node.node_type in LINK_TYPES and node.attrs.get("agent_route") and (
                    node.attrs.get("source") in moved or node.attrs.get("target") in moved):
                self.route(node.name)

    def route(self, link: str) -> None:
        """Waypoints that take ``link`` around the cards between its ends (none when the way is clear)."""
        attrs = self.scene.get_node(link).attrs
        ends = [self.scene.name_of_id(str(attrs.get(k) or "")) for k in ("source", "target")]
        if not all(ends):
            return
        a, b = (self.bounds(n) for n in ends)  # type: ignore[arg-type]
        obstacles = [inflate(r, ROUTE_MARGIN / 2) for r in self.obstacles(link, ends)]  # type: ignore[arg-type]
        waypoints = route_points(a, b, obstacles)
        from pixelref.plugin_api import xform

        inverse = xform.world_matrix(self.scene, link).inverted()
        local = [list(inverse.map(x, y)) if inverse is not None else [x, y] for x, y in waypoints]
        values: dict[str, Any] = {"waypoints": [[round(p[0], 3), round(p[1], 3)] for p in local]}
        if waypoints and attrs.get("routing") == "curved":
            values["routing"] = "straight"
        if values["waypoints"] != list(attrs.get("waypoints") or []) or "routing" in values:
            self.scene.set_attrs(link, values)

    def obstacles(self, link: str, ends: list[str]) -> list[list[float]]:
        """The cards a link should keep clear of: content in the same section, not its ends, not
        containers (backdrops, groups) and not anything holding an end."""
        section = self.section_of(ends[0]) or self.section_of(ends[1])  # None: the whole board
        skip = set(ends)
        for end in ends:
            skip.update(self.scene.ancestors(end))
            skip.update(self.walk(end))
        found = []
        for name in self.walk(section):
            node = self.scene.get_node(name)
            if name in skip or node.node_type in LINK_TYPES or node.node_type in CONTAINERS:
                continue
            if node.attrs.get("hidden") or any(self.scene.get_node(p).attrs.get("collapsed")
                                               for p in self.scene.ancestors(name)):
                continue
            rect = self.session.world_bounds(name)
            if rect:
                found.append([float(v) for v in rect])
        return found


# ---- Routing (plain geometry) ----------------------------------------------------------------


def inflate(rect: list[float], by: float) -> list[float]:
    return [rect[0] - by, rect[1] - by, rect[2] + 2 * by, rect[3] + 2 * by]


def center(rect: list[float]) -> tuple[float, float]:
    return rect[0] + rect[2] / 2, rect[1] + rect[3] / 2


def segment_hits(p: tuple[float, float], q: tuple[float, float], rect: list[float]) -> bool:
    """Does the segment p-q pass through the inside of ``rect``? (Liang-Barsky clipping.)"""
    x0, y0 = p
    dx, dy = q[0] - x0, q[1] - y0
    t0, t1 = 0.0, 1.0
    for edge_p, edge_q in ((-dx, x0 - rect[0]), (dx, rect[0] + rect[2] - x0),
                           (-dy, y0 - rect[1]), (dy, rect[1] + rect[3] - y0)):
        if abs(edge_p) < 1e-9:
            if edge_q <= 0:
                return False
            continue
        t = edge_q / edge_p
        if edge_p < 0:
            t0 = max(t0, t)
        else:
            t1 = min(t1, t)
        if t0 >= t1:
            return False
    return t1 - t0 > 1e-6


def gaps(intervals: list[tuple[float, float]], low: float, high: float) -> list[float]:
    """The middle of each free stretch between the (merged) intervals, within low..high."""
    merged: list[list[float]] = []
    for start, end in sorted(intervals):
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    found = []
    for (_s0, e0), (s1, _e1) in zip(merged, merged[1:]):
        middle = (e0 + s1) / 2
        if low < middle < high:
            found.append(middle)
    return found


def path_hits(points: list[tuple[float, float]], obstacles: list[list[float]]) -> int:
    return sum(1 for r in obstacles for p, q in zip(points, points[1:]) if segment_hits(p, q, r))


def path_length(points: list[tuple[float, float]]) -> float:
    return sum(math.hypot(q[0] - p[0], q[1] - p[1]) for p, q in zip(points, points[1:]))


def edge_point(rect: list[float], toward: tuple[float, float]) -> tuple[float, float]:
    """Where the line from ``rect``'s centre toward a point leaves the rectangle."""
    cx, cy = center(rect)
    dx, dy = toward[0] - cx, toward[1] - cy
    if abs(dx) < 1e-9 and abs(dy) < 1e-9:
        return cx, cy
    sx = (rect[2] / 2) / abs(dx) if abs(dx) > 1e-9 else math.inf
    sy = (rect[3] / 2) / abs(dy) if abs(dy) > 1e-9 else math.inf
    s = min(sx, sy)
    return cx + dx * s, cy + dy * s


def route_points(a: list[float], b: list[float], obstacles: list[list[float]]) -> list[tuple[float, float]]:
    """Waypoints from card ``a`` to card ``b`` that miss ``obstacles``: [] when the straight line
    does, otherwise the shortest clear detour (over, under, left of or right of what's in the way,
    or one corner). When nothing is clear, the detour that crosses the fewest cards."""
    ca, cb = center(a), center(b)

    def full(waypoints: list[tuple[float, float]]) -> list[tuple[float, float]]:
        first = waypoints[0] if waypoints else cb
        last = waypoints[-1] if waypoints else ca
        return [edge_point(a, first), *waypoints, edge_point(b, last)]

    if not obstacles or path_hits(full([]), obstacles) == 0:
        return []
    blockers = [r for r in obstacles if segment_hits(ca, cb, r)] or obstacles
    span = blockers + [a, b]
    top = min(r[1] for r in span) - ROUTE_MARGIN
    bottom = max(r[1] + r[3] for r in span) + ROUTE_MARGIN
    left = min(r[0] for r in span) - ROUTE_MARGIN
    right = max(r[0] + r[2] for r in span) + ROUTE_MARGIN
    candidates = [[(cb[0], ca[1])], [(ca[0], cb[1])]]
    # Over, under, left, right of everything in the way, and through the gaps between rows and
    # between columns of cards (the corridors a person would draw the arrow along).
    for y in [top, bottom, *gaps([(r[1], r[1] + r[3]) for r in obstacles + [a, b]], top, bottom)]:
        candidates.append([(ca[0], y), (cb[0], y)])
    for x in [left, right, *gaps([(r[0], r[0] + r[2]) for r in obstacles + [a, b]], left, right)]:
        candidates.append([(x, ca[1]), (x, cb[1])])
    scored = []
    for waypoints in candidates:
        points = full(waypoints)
        scored.append((path_hits(points, obstacles), path_length(points), waypoints))
    scored.sort(key=lambda s: (s[0], s[1]))
    return [(round(x, 3), round(y, 3)) for x, y in scored[0][2]]


# ---- Values ----------------------------------------------------------------------------------


def rounded(rect: list[float]) -> list[float]:
    return [round(float(v), 1) for v in rect]


def number(value: Any, default: float | None, label: str) -> float:
    if value in (None, ""):
        if default is None:
            raise BoardError(f"Give {label}")
        return float(default)
    try:
        result = float(value)
    except (TypeError, ValueError) as exc:
        raise BoardError(f"{label} is a number, got {value!r}") from exc
    if not math.isfinite(result):
        raise BoardError(f"{label} is a finite number")
    return result


def color(value: Any) -> list[int]:
    """[r, g, b] from "#rrggbb", a few colour names, or [r, g, b] (0-255)."""
    if isinstance(value, str):
        text = value.strip().lower()
        if text in NAMED_COLORS:
            return list(NAMED_COLORS[text])
        match = HEX.match(text)
        if match:
            raw = match.group(1)
            return [int(raw[i:i + 2], 16) for i in (0, 2, 4)]
        raise BoardError(f"A colour is \"#rrggbb\", [r, g, b] or one of {', '.join(NAMED_COLORS)}; got {value!r}")
    if isinstance(value, (list, tuple)) and len(value) in (3, 4):
        try:
            return [max(0, min(255, int(round(float(v))))) for v in value[:3]]
        except (TypeError, ValueError):
            pass
    raise BoardError(f"A colour is \"#rrggbb\", [r, g, b] or a colour name; got {value!r}")
