"""Arrange, normalize and align (headless commands + menus and the inspector section)."""

from __future__ import annotations

import math
from typing import Any

from pixelref.plugin_api import CommandError, xform

from . import layout

ARRANGE_GAP = 8.0
ARRANGE_KINDS = {
    "optimal": layout.arrange_optimal,
    "horizontal": layout.arrange_row,
    "vertical": layout.arrange_column,
    "grid": layout.arrange_grid,
}
DISTRIBUTE_KINDS = {
    "horizontal": layout.distribute_horizontal,
    "vertical": layout.distribute_vertical,
}
EDGES = ("left", "right", "top", "bottom", "hcenter", "vcenter")


def activate(ctx: Any) -> None:
    session = ctx.session
    scene = session.scene

    def transform_api() -> Any:
        return session.services.require("transform")

    def everything() -> list[str]:
        """Like PureRef: with less than two items selected, arrange everything."""
        out = []
        for node in scene.iter_nodes():
            node_type = node.node_type
            if not session.types.is_canvas(node_type) or session.types.has_capability(node_type, "container"):
                continue
            if any(session.types.is_canvas(scene.get_node(a).node_type)
                   and not session.types.has_capability(scene.get_node(a).node_type, "container")
                   for a in scene.ancestors(node.name)):
                continue  # inside content (a note on an image, a stroke in a drawing)
            if session.compute(node.name, "world_locked") or not session.compute(node.name, "world_visibility"):
                continue
            out.append(node.name)
        return out

    def arrange(mode: str = "optimal", nodes: Any = None, gap: float = ARRANGE_GAP) -> list[str]:
        """Lay items out: optimal (pack), horizontal (row), vertical (column) or grid."""
        if mode not in ARRANGE_KINDS:
            raise CommandError(f"mode must be one of {', '.join(ARRANGE_KINDS)}")
        api = transform_api()
        try:
            names = api.targets(nodes, minimum=2)
        except CommandError:
            names = everything() if nodes is None else []
        if len(names) < 2:
            raise CommandError("Nothing to arrange")
        rects = [session.world_bounds(n) for n in names]
        pairs = [(n, r) for n, r in zip(names, rects) if r is not None]
        positions = ARRANGE_KINDS[mode]([tuple(r) for _n, r in pairs], float(gap))
        for (name, rect), (x, y) in zip(pairs, positions):
            api.apply_world(name, xform.Matrix.translation(x - rect[0], y - rect[1]))
        return [n for n, _r in pairs]

    def own_size(name: str) -> tuple[float, float] | None:
        """Width and height of an item in its own frame (its box before rotation), in world units."""
        rect = session.local_bounds(name)
        if rect is None:
            return None
        world = xform.world_matrix(scene, name)
        return rect[2] * math.hypot(world.m11, world.m12), rect[3] * math.hypot(world.m21, world.m22)

    def sized_by_attr(name: str) -> list[float] | None:
        """The ``size`` of a node whose box is that attribute (rectangles, ellipses, backdrops…)."""
        node = scene.get_node(name)
        spec = scene.attr_spec(node, "size")
        size = node.attrs.get("size")
        rect = session.local_bounds(name)
        if spec is None or spec.computed or not isinstance(size, (list, tuple)) or len(size) != 2 or rect is None:
            return None
        if abs(rect[2] - float(size[0])) > 1e-3 or abs(rect[3] - float(size[1])) > 1e-3:
            return None
        return [float(size[0]), float(size[1])]

    def resize(name: str, width: float, height: float) -> bool:
        """Give an item exactly this width and height (in its own frame), about its centre.
        Items sized by an attribute change that, so a border keeps its thickness; others scale."""
        api = transform_api()
        current = own_size(name)
        if current is None:
            return False
        fx, fy = width / max(current[0], 1e-6), height / max(current[1], 1e-6)
        if abs(fx - 1.0) < 1e-9 and abs(fy - 1.0) < 1e-9:
            return False
        rect = session.local_bounds(name)
        world = xform.world_matrix(scene, name)
        before = world.map(rect[0] + rect[2] / 2.0, rect[1] + rect[3] / 2.0)
        size = sized_by_attr(name)
        if size is not None:
            new_w, new_h = round(size[0] * fx, 3), round(size[1] * fy, 3)
            scene.set_attrs(name, {"size": [new_w, new_h]})
            # The box grows from its corner: move it back about its centre. (Worked out here:
            # on the canvas the item's bounds only catch up after the command.)
            after = world.map(rect[0] + new_w / 2.0, rect[1] + new_h / 2.0)
            api.apply_world(name, xform.Matrix.translation(before[0] - after[0], before[1] - after[1]))
        else:
            inverse = world.inverted()
            if inverse is None:
                return False
            local = xform.scaled_about(rect[0] + rect[2] / 2.0, rect[1] + rect[3] / 2.0, fx, fy)
            api.apply_world(name, inverse @ local @ world)  # scale along the item's own axes
        return True

    def normalize(mode: str = "size", nodes: Any = None) -> list[str]:
        """Make items the same height or width (keeping their shapes), or the same size: the
        average width and height, exactly, about their centres."""
        if mode not in ("height", "width", "size"):
            raise CommandError("mode must be height, width or size")
        api = transform_api()
        pairs = [(n, session.world_bounds(n)) for n in api.targets(nodes, minimum=2)]
        pairs = [(n, r) for n, r in pairs if r is not None]  # nothing to measure (an empty drawing)
        if len(pairs) < 2:
            raise CommandError("Select at least 2 item(s) with a size")
        names = [n for n, _r in pairs]
        rects = [r for _n, r in pairs]
        if mode == "size":
            sizes = [s for s in (own_size(n) for n in names) if s is not None]
            goal_w = sum(s[0] for s in sizes) / len(sizes)
            goal_h = sum(s[1] for s in sizes) / len(sizes)
            for name in names:
                resize(name, goal_w, goal_h)
            return names
        if mode == "height":
            goal = sum(r[3] for r in rects) / len(rects)
            factors = [goal / max(r[3], 1e-6) for r in rects]
        else:
            goal = sum(r[2] for r in rects) / len(rects)
            factors = [goal / max(r[2], 1e-6) for r in rects]
        for name, rect, factor in zip(names, rects, factors):
            cx, cy = rect[0] + rect[2] / 2.0, rect[1] + rect[3] / 2.0
            api.apply_world(name, xform.scaled_about(cx, cy, factor, factor))
        return names

    def match(mode: str = "size", reference: str | None = None, nodes: Any = None) -> list[str]:
        """Make items the height, width or size of one of them (the reference: by default the item
        picked last), about their centres. ``height`` and ``width`` keep each item's shape;
        ``size`` gives each exactly the reference's width and height (stretching it if needed)."""
        if mode not in ("height", "width", "size"):
            raise CommandError("mode must be height, width or size")
        api = transform_api()
        pairs = [(n, session.world_bounds(n)) for n in api.targets(nodes, minimum=2)]
        pairs = [(n, r) for n, r in pairs if r is not None]
        if len(pairs) < 2:
            raise CommandError("Select at least 2 item(s) with a size")
        names = [n for n, _r in pairs]
        if reference is None:
            active = session.selection.active
            reference = active if active in names else names[-1]
        else:
            reference = scene.resolve(reference)
            if reference not in names:
                raise CommandError(f"{reference!r} is not one of the items to match")
        if mode == "size":
            target = own_size(reference)
            if target is None:
                return []
            return [n for n in names if n != reference and resize(n, target[0], target[1])]
        goal = dict(pairs)[reference]
        changed = []
        for name, rect in pairs:
            if name == reference:
                continue
            fx, fy = goal[2] / max(rect[2], 1e-6), goal[3] / max(rect[3], 1e-6)
            factor = fy if mode == "height" else fx
            if abs(factor - 1.0) < 1e-9:
                continue
            cx, cy = rect[0] + rect[2] / 2.0, rect[1] + rect[3] / 2.0
            api.apply_world(name, xform.scaled_about(cx, cy, factor, factor))
            changed.append(name)
        return changed

    def align(edge: str = "left", nodes: Any = None) -> list[str]:
        """Align edges or centres: left, right, top, bottom, hcenter, vcenter."""
        if edge not in EDGES:
            raise CommandError(f"edge must be one of {', '.join(EDGES)}")
        api = transform_api()
        names = api.targets(nodes, minimum=2)
        box = api.bounds(names)
        for name in names:
            r = session.world_bounds(name)
            if r is None:
                continue
            dx = dy = 0.0
            if edge == "left":
                dx = box[0] - r[0]
            elif edge == "right":
                dx = (box[0] + box[2]) - (r[0] + r[2])
            elif edge == "top":
                dy = box[1] - r[1]
            elif edge == "bottom":
                dy = (box[1] + box[3]) - (r[1] + r[3])
            elif edge == "hcenter":
                dx = (box[0] + box[2] / 2.0) - (r[0] + r[2] / 2.0)
            elif edge == "vcenter":
                dy = (box[1] + box[3] / 2.0) - (r[1] + r[3] / 2.0)
            api.apply_world(name, xform.Matrix.translation(dx, dy))
        return names

    def distribute(mode: str = "horizontal", nodes: Any = None) -> list[str]:
        """Equalize the gaps between 3+ items, horizontally or vertically; the outer edges stay put."""
        if mode not in DISTRIBUTE_KINDS:
            raise CommandError(f"mode must be one of {', '.join(DISTRIBUTE_KINDS)}")
        api = transform_api()
        pairs = [(n, session.world_bounds(n)) for n in api.targets(nodes, minimum=3)]
        pairs = [(n, r) for n, r in pairs if r is not None]  # nothing to measure (an empty drawing)
        if len(pairs) < 3:
            raise CommandError("Select at least 3 item(s) with a size")
        positions = DISTRIBUTE_KINDS[mode]([tuple(r) for _n, r in pairs])
        for (name, rect), (x, y) in zip(pairs, positions):
            dx, dy = x - rect[0], y - rect[1]
            if abs(dx) > 1e-9 or abs(dy) > 1e-9:
                api.apply_world(name, xform.Matrix.translation(dx, dy))
        return [n for n, _r in pairs]

    def swappable(names: list[str]) -> list[str]:
        """Items that can trade places: unlocked, visible canvas items, groups included (a group
        moves as a unit), in the order given."""
        out = []
        for name in scene.top_level(names):
            node_type = scene.get_node(name).node_type
            if not session.types.is_canvas(node_type):
                continue
            if session.compute(name, "world_locked") or not session.compute(name, "world_visibility"):
                continue
            out.append(name)
        return [n for n in names if n in out]

    def swap(nodes: Any = None, origin: Any = None) -> list[str]:
        """Swap the places of two items or groups: each centre goes where the other's was, and each
        keeps its own size, rotation and flip. ``origin`` (x, y) is where the first item's centre
        was before it was dragged away (swap mode): the second item goes there instead."""
        api = transform_api()
        raw = session.selection.names if nodes is None else [
            scene.resolve(n) for n in ([nodes] if isinstance(nodes, str) else nodes)]
        names = swappable(list(dict.fromkeys(raw)))
        pairs = [(n, session.world_bounds(n)) for n in names]
        pairs = [(n, r) for n, r in pairs if r is not None]
        if len(pairs) != 2:
            raise CommandError("Select exactly 2 items to swap")
        (first, a), (second, b) = pairs
        a_centre = (a[0] + a[2] / 2.0, a[1] + a[3] / 2.0)
        b_centre = (b[0] + b[2] / 2.0, b[1] + b[3] / 2.0)
        goal_b = (float(origin[0]), float(origin[1])) if origin is not None else a_centre
        api.apply_world(first, xform.Matrix.translation(b_centre[0] - a_centre[0], b_centre[1] - a_centre[1]))
        api.apply_world(second, xform.Matrix.translation(goal_b[0] - b_centre[0], goal_b[1] - b_centre[1]))
        return [first, second]

    ctx.command("arrange", arrange, alias="arrange", label=lambda mode="optimal", *a, **k: f"Arrange {mode}")
    ctx.command("normalize", normalize, alias="normalize", label=lambda mode="size", *a, **k: f"Normalize {mode}")
    ctx.command("match", match, alias="match_size", label=lambda mode="size", *a, **k: f"Match {mode}")
    ctx.command("align", align, alias="align",label=lambda edge="left", *a, **k: f"Align {edge}")
    ctx.command("distribute", distribute, alias="distribute",
                label=lambda mode="horizontal", *a, **k: f"Distribute {mode}")
    ctx.command("swap", swap, alias="swap", label=lambda *a, **k: "Swap positions")


def activate_ui(ui: Any) -> None:
    from PySide6.QtWidgets import QWidget

    from pixelref.plugin_api.contracts import InspectorSection, SelectionInfo
    from pixelref.plugin_api.ui import widgets as w

    app = ui.app

    def arrange_and_frame(mode: str) -> None:
        """Arrange the selection (or everything) and frame the result in the active view."""
        names = app.run_command("arrange.arrange", mode)
        if names and ui.session.commands.exists("frame"):
            app.run_command("frame", names)

    ui.command("arrange_ui", arrange_and_frame, undoable=False, echo=False)
    a = ui.action
    for key, text, shortcut, keywords, glyph in (
        ("optimal", "Arrange Optimally", "Ctrl+P", "pack layout tidy organize", "arrange_auto"),
        ("horizontal", "Arrange Horizontally", "Ctrl+Alt+H", "row line layout", "arrange_row"),
        ("vertical", "Arrange Vertically", "Ctrl+Alt+V", "column stack layout", "arrange_column"),
        ("grid", "Arrange in Grid", "Ctrl+Alt+G", "tile layout", "grid"),
    ):
        a(f"arrange.{key}", "arrange.arrange_ui", text, args=(key,), keywords=keywords, category="Arrange",
          icon=glyph)
        ui.bind(shortcut, f"arrange.{key}")
    for key, glyph in (("height", "size_height"), ("width", "size_width"), ("size", "size_both")):
        a(f"arrange.normalize_{key}", "arrange.normalize", f"Normalize {key.capitalize()}", args=(key,),
          keywords="same size match" + (" area" if key == "size" else ""), category="Arrange", icon=glyph)
    for key, glyph in (("height", "size_height"), ("width", "size_width"), ("size", "size_both")):
        a(f"arrange.match_{key}", "arrange.match", f"Match {key.capitalize()} to Last Picked", args=(key,),
          keywords="same size match reference copy scale like one picture image " + key, category="Arrange",
          icon=glyph, tip=f"Give the selected items the {key} of the item picked last")
    ALIGN_SHORTCUTS = {"left": "Ctrl+Left", "right": "Ctrl+Right", "top": "Ctrl+Up", "bottom": "Ctrl+Down"}
    ALIGN_ICONS = {"hcenter": "align_center_h", "vcenter": "align_center_v"}
    for key, text in (("left", "Align Left"), ("right", "Align Right"), ("top", "Align Top"),
                      ("bottom", "Align Bottom"), ("hcenter", "Align Horizontal Centers"),
                      ("vcenter", "Align Vertical Centers")):
        a(f"arrange.align_{key}", "arrange.align", text, args=(key,), category="Arrange",
          icon=ALIGN_ICONS.get(key, f"align_{key}"))
        if key in ALIGN_SHORTCUTS:
            ui.bind(ALIGN_SHORTCUTS[key], f"arrange.align_{key}")
    for key in DISTRIBUTE_KINDS:
        a(f"arrange.distribute_{key}", "arrange.distribute", f"Distribute {key.capitalize()}ly", args=(key,),
          icon=f"distribute_{key[0]}",
          keywords="distribute spacing equal gaps evenly space " + key, category="Arrange",
          enabled=lambda: len(ui.session.selection.names) >= 3)  # shown from 2 items, greyed until 3
    a("arrange.swap", "arrange.swap", "Swap Positions", icon="swap", category="Arrange",
      keywords="swap exchange trade switch places positions",
      tip="Swap the places of the two selected items (or drag one onto the other and hold still)",
      enabled=lambda: len(ui.session.selection.names) == 2)
    # Laying out works on the selection or (with nothing selected) everything; matching sizes
    # and aligning need two or more selected items. With one item selected the sub-menu hides.
    can_arrange = lambda: (len(ui.session.selection.names) >= 2  # noqa: E731
                           or (not ui.session.selection.names and len(ui.session.scene.nodes) >= 2))
    order = 0
    for group, keys, when in (("a1", ("optimal", "horizontal", "vertical", "grid"), can_arrange),
                              ("a2", ("normalize_height", "normalize_width", "normalize_size",
                                      "match_height", "match_width", "match_size"),
                               "selection.count >= 2"),
                              ("a3", ("align_left", "align_hcenter", "align_right", "align_top", "align_vcenter",
                                      "align_bottom"), "selection.count >= 2"),
                              ("a4", ("distribute_horizontal", "distribute_vertical"), "selection.count >= 2"),
                              ("a5", ("swap",), "selection.count == 2")):
        for key in keys:
            ui.menu("canvas", f"arrange.{key}", path="Arrange", group=group, order=order, when=when)
            order += 1
    ui.place_submenu("canvas", "Arrange", "transform", 20, icon="grid")  # with Transform, Effects and Order
    ui.place_submenu("canvas", "Arrange", "tools", 1, when="selection.count == 0")

    class ArrangeSection(w.InspectorSection):
        def __init__(self, parent: QWidget) -> None:
            super().__init__("arrange", "Align & arrange", parent)
            self._align_buttons = []
            for key, glyph, tip in (("left", "⇤", "Align left edges"), ("hcenter", "↔", "Align horizontal centers"),
                                    ("right", "⇥", "Align right edges"), ("top", "⤒", "Align top edges"),
                                    ("vcenter", "↕", "Align vertical centers"), ("bottom", "⤓", "Align bottom edges")):
                button = w.make_tool_button(glyph, tip, width=28, parent=self.body)
                button.clicked.connect(lambda _c=False, k=key: app.trigger(f"arrange.align_{k}"))
                self._align_buttons.append(button)
            self._arrange_buttons = []
            for key, label, tip in (("optimal", "Pack", "Arrange optimally (Ctrl+P)"),
                                    ("grid", "Grid", "Arrange in a grid"),
                                    ("horizontal", "Row", "Arrange in a row"),
                                    ("vertical", "Column", "Arrange in a column")):
                button = w.make_tool_button(label, tip, width=50, parent=self.body)
                button.clicked.connect(lambda _c=False, k=key: app.trigger(f"arrange.{k}"))
                self._arrange_buttons.append(button)
            self.form.addRow("Align", w.hrow(self.body, *self._align_buttons))
            self._distribute_buttons = []
            for key, glyph, tip in (("horizontal", "⇹", "Distribute horizontally (equal gaps, 3+ items)"),
                                    ("vertical", "⇳", "Distribute vertically (equal gaps, 3+ items)")):
                button = w.make_tool_button(glyph, tip, width=28, parent=self.body)
                button.clicked.connect(lambda _c=False, k=key: app.trigger(f"arrange.distribute_{k}"))
                self._distribute_buttons.append(button)
            self.form.addRow("Distribute", w.hrow(self.body, *self._distribute_buttons))
            self.form.addRow("Arrange", w.hrow(self.body, *self._arrange_buttons))
            self._match_buttons = []
            for key, label in (("height", "Height"), ("width", "Width"), ("size", "Size")):
                button = w.make_tool_button(label, f"Give the selected items the {key} of the item picked last",
                                            width=50, parent=self.body)
                button.clicked.connect(lambda _c=False, k=key: app.trigger(f"arrange.match_{k}"))
                self._match_buttons.append(button)
            self.form.addRow("Match last", w.hrow(self.body, *self._match_buttons))

        def refresh(self, info: SelectionInfo) -> None:
            return None

    ui.contribute("inspector.sections", InspectorSection(
        key="arrange", title="Align & arrange", order=20, applies=lambda info: len(info.names) > 1,
        build=lambda parent, _i: ArrangeSection(parent)))
