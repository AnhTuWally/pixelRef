"""Render areas: a frame with a pixel resolution that exports what it holds as one image.

A *render area* is a backdrop (it inherits the ``backdrop`` node type, so dropping images on it
makes them its contents and moving it carries them) with an output size in pixels: ``px_width`` ×
``px_height``. Exporting renders the area's contents, and nothing else on the board, into an image of
exactly that size: the frame's rectangle on the board is scaled to fill it. Use one to lay out a
contact sheet for review, then export it.

The frame always keeps the shape of its resolution. Its size on the board is free (zoom it up or
down: the output stays the same number of pixels); changing the resolution re-fits its height.
"""

from __future__ import annotations

from typing import Any

from pixelref.plugin_api import Attr, CommandError, NodeType, xform

RENDER_AREA = "render_area"
BACKDROP = "backdrop"  # the type it builds on (the backdrops plugin's)
MAX_SIDE = 16384  # pixels: the largest side a render may have
DEFAULT_RESOLUTION = (1920, 1080)
# Resolution presets (label, long side, short side): the Render Area tool and the Attribute Editor
# offer them. Each applies in the area's orientation (horizontal: wide, vertical: tall).
PRESETS = (
    ("HD 1920 × 1080", 1920, 1080),
    ("4K UHD 3840 × 2160", 3840, 2160),
    ("Square 2048 × 2048", 2048, 2048),
    ("Square 4096 × 4096", 4096, 4096),
    ("A4 300 dpi 3508 × 2480", 3508, 2480),
)
PRESET_LABELS = tuple(label for label, _w, _h in PRESETS)
HORIZONTAL, VERTICAL = "horizontal", "vertical"
ORIENTATIONS = (HORIZONTAL, VERTICAL)
ASPECT_TOLERANCE = 1e-4  # relative: closer than this, the frame already has its resolution's shape


def preset_size(label: str, orientation: str = HORIZONTAL) -> tuple[int, int]:
    """A preset's pixels in an orientation (horizontal: the long side across; vertical: down)."""
    for name, long_side, short_side in PRESETS:
        if name == label:
            return oriented(long_side, short_side, orientation)
    raise CommandError(f"Unknown resolution preset '{label}'")


def oriented(width: int, height: int, orientation: str) -> tuple[int, int]:
    """``width`` × ``height`` turned to ``orientation`` (a square stays as it is)."""
    if orientation not in ORIENTATIONS:
        raise CommandError("orientation must be 'horizontal' or 'vertical'")
    long_side, short_side = max(width, height), min(width, height)
    return (long_side, short_side) if orientation == HORIZONTAL else (short_side, long_side)


def orientation_of(attrs: dict[str, Any]) -> str:
    """Horizontal (as wide as tall, or wider) or vertical (taller than wide)."""
    width, height = resolution(attrs)
    return VERTICAL if height > width else HORIZONTAL


def clamp_px(value: Any) -> int:
    return max(1, min(MAX_SIDE, int(round(float(value)))))


def resolution(attrs: dict[str, Any]) -> tuple[int, int]:
    """The output size in pixels."""
    return (clamp_px(attrs.get("px_width", DEFAULT_RESOLUTION[0])),
            clamp_px(attrs.get("px_height", DEFAULT_RESOLUTION[1])))


def fit_aspect(width: float, height: float, ratio: float, cover: bool = True) -> tuple[float, float]:
    """The box of ``ratio`` (w / h) that covers (or fits inside) a width × height box."""
    width, height = max(abs(width), 1.0), max(abs(height), 1.0)
    if (width / height > ratio) == cover:
        return width, width / ratio
    return height * ratio, height


def area_bounds(_session: Any, node: Any) -> list[float]:
    return [0.0, 0.0, *[max(1.0, float(v)) for v in node.attrs.get("size", DEFAULT_RESOLUTION)]]


def activate(ctx: Any) -> None:
    session = ctx.session
    scene = session.scene
    ctx.register_node_type(NodeType(
        RENDER_AREA, inherits=BACKDROP, label="Render Area",
        compute={"local_bounds": area_bounds},
        attrs=(
            Attr("px_width", "int", DEFAULT_RESOLUTION[0], minimum=1, maximum=MAX_SIDE, step=1.0, unit="px",
                 group="Render", label="Width", doc="Width of the exported image in pixels"),
            Attr("px_height", "int", DEFAULT_RESOLUTION[1], minimum=1, maximum=MAX_SIDE, step=1.0, unit="px",
                 group="Render", label="Height", doc="Height of the exported image in pixels"),
            Attr("background", "color", [24, 24, 24], group="Render",
                 doc="Fills the exported image behind the contents"),
            Attr("transparent", "bool", False, group="Render",
                 doc="Export without the background (PNG / TIFF keep the transparency)"),
            # Overrides of the backdrop's attributes.
            Attr("title", "string", "Render", group="Backdrop", doc="Shown above the frame; names the exported file"),
            Attr("title_size", "float", 24.0, minimum=4.0, soft_min=8.0, soft_max=120.0, step=1.0, precision=0,
                 unit="px", group="Backdrop", doc="Height of the title tab's text, in board units"),
            Attr("color", "color", [230, 120, 70], group="Backdrop", doc="Colour of the frame and its title tab"),
            Attr("collapsed", "bool", False, hidden=True, group="Backdrop",
                 doc="Unused: a render area never collapses"),
        ),
        quick_attrs=("px_width", "px_height", "background"),
        doc="A frame with a pixel resolution: holds images like a backdrop and exports them as one image"))

    def selection_or(nodes: Any) -> list[str]:
        if nodes is None:
            names = session.selection.names
        else:
            names = [scene.resolve(n) for n in ([nodes] if isinstance(nodes, str) else nodes)]
        return [n for n in names if scene.has(n) and scene.get_node(n).node_type == RENDER_AREA]

    def make(rect: list[float], parent: str | None, width: int, height: int, title: str,
             attrs: dict[str, Any]) -> str:
        inverse = xform.parent_world_matrix(scene, parent).inverted()
        local = inverse.map_rect(rect) if inverse is not None else rect
        values = {"translate": [round(local[0], 3), round(local[1], 3)],
                  "size": [round(max(1.0, local[2]), 3), round(max(1.0, local[3]), 3)],
                  "px_width": width, "px_height": height, "title": title, **attrs}
        name = scene.unique_name(title.replace(" ", "_") or "Render")
        scene.create_node(RENDER_AREA, name, parent=parent, attrs=values)
        return name

    def create(x: float, y: float, width: float | None = None, height: float | None = None,
               px_width: int = DEFAULT_RESOLUTION[0], px_height: int = DEFAULT_RESOLUTION[1],
               title: str = "Render", margin: float = 0.0, **attrs: Any) -> str:
        """Draw a render area at (x, y): what lies inside it joins it.

        Without a size it is as big on the board as its resolution (1 board unit = 1 pixel); with one
        it covers the given box, grown to the resolution's shape."""
        px_w, px_h = clamp_px(px_width), clamp_px(px_height)
        if width is None or height is None:
            w, h = float(px_w), float(px_h)
        else:
            w, h = fit_aspect(float(width), float(height), px_w / px_h, cover=True)
        name = make([float(x), float(y), w, h], None, px_w, px_h, title, attrs)
        ctx.run("backdrops.settle", [name], float(margin))
        session.selection.set([name])
        return name

    def wrap(nodes: Any = None, px_width: int = DEFAULT_RESOLUTION[0], px_height: int = DEFAULT_RESOLUTION[1],
             padding: float = 24.0, title: str = "Render", **attrs: Any) -> str:
        """Put a render area around nodes (default: the selection), centred on them, and put them on it."""
        if nodes is None:
            names = scene.top_level(session.selection.names)
        else:
            names = scene.top_level([scene.resolve(n) for n in ([nodes] if isinstance(nodes, str) else nodes)])
        rects = [r for r in (session.world_bounds(n) for n in names) if r is not None]
        if not names or not rects:
            raise CommandError("Select something to put a render area around")
        left, top = min(r[0] for r in rects), min(r[1] for r in rects)
        right, bottom = max(r[0] + r[2] for r in rects), max(r[1] + r[3] for r in rects)
        pad = max(0.0, float(padding))
        px_w, px_h = clamp_px(px_width), clamp_px(px_height)
        w, h = fit_aspect(right - left + 2 * pad, bottom - top + 2 * pad, px_w / px_h, cover=True)
        cx, cy = (left + right) / 2.0, (top + bottom) / 2.0
        parents = {scene.get_node(n).parent for n in names}
        parent = parents.pop() if len(parents) == 1 else None
        area = make([cx - w / 2.0, cy - h / 2.0, w, h], parent, px_w, px_h, title, attrs)
        ctx.run("move_nodes", names, area, None, "into")
        session.selection.set([area])
        return area

    def set_resolution(nodes: Any = None, px_width: int | None = None, px_height: int | None = None,
                       preset: str | None = None) -> list[str]:
        """Set the output size of render areas (default: the selected ones), from pixels or a preset.

        A preset keeps each area's orientation. Each frame keeps its width on the board and its
        top-left corner; its height follows the new shape, and what it now covers (or no longer
        covers) joins or leaves it."""
        names = selection_or(nodes)
        if not names:
            raise CommandError("Select a render area")
        for name in names:
            attrs = scene.get_node(name).attrs
            if preset is not None:
                px_width, px_height = preset_size(preset, orientation_of(attrs))
            old_w, old_h = resolution(attrs)
            new_w = clamp_px(px_width if px_width is not None else old_w)
            new_h = clamp_px(px_height if px_height is not None else old_h)
            ctx.run("set_attrs", name, {"px_width": new_w, "px_height": new_h})
            refit(name)
        ctx.run("backdrops.settle", names)
        return names

    def set_orientation(nodes: Any = None, orientation: str | None = None) -> list[str]:
        """Turn render areas (default: the selected ones) horizontal (wide) or vertical (tall).

        Width and height in pixels swap, and the frame turns about its centre; what it now covers
        (or no longer covers) joins or leaves it. Without ``orientation`` it flips: vertical if every
        area is horizontal, else horizontal. Square areas don't change. Returns the areas turned."""
        names = selection_or(nodes)
        if not names:
            raise CommandError("Select a render area")
        if orientation is None:
            every_horizontal = all(orientation_of(scene.get_node(n).attrs) == HORIZONTAL for n in names)
            orientation = VERTICAL if every_horizontal else HORIZONTAL
        turned: list[str] = []
        for name in names:
            attrs = scene.get_node(name).attrs
            px_w, px_h = resolution(attrs)
            new_w, new_h = oriented(px_w, px_h, orientation)
            if (new_w, new_h) == (px_w, px_h):
                continue
            width, height = (max(1.0, float(v)) for v in attrs.get("size", DEFAULT_RESOLUTION))
            sx, sy = (float(v) for v in attrs.get("scale", [1.0, 1.0]))
            tx, ty = (float(v) for v in attrs.get("translate", [0.0, 0.0]))
            # The new box is the old one turned a quarter about its centre (height × width).
            new_tx = tx + (width - height) / 2.0 * sx
            new_ty = ty + (height - width) / 2.0 * sy
            ctx.run("set_attrs", name, {"px_width": new_w, "px_height": new_h,
                                        "size": [round(height, 3), round(width, 3)],
                                        "translate": [round(new_tx, 3), round(new_ty, 3)]})
            # Children are placed in the frame's space: keep them where they were on the board.
            for child in scene.children_of(name):
                child_attrs = scene.get_node(child).attrs
                if "translate" in child_attrs:
                    cx, cy = (float(v) for v in child_attrs["translate"])
                    ctx.run("set_attr", f"{child}.translate",
                            [round(cx - (new_tx - tx) / (sx or 1.0), 3), round(cy - (new_ty - ty) / (sy or 1.0), 3)])
            turned.append(name)
        if turned:
            ctx.run("backdrops.settle", turned)
        return turned

    def areas() -> list[str]:
        """Every render area, in board order."""
        return [n.name for n in scene.iter_nodes() if n.node_type == RENDER_AREA]

    # ---- Keep each frame in its resolution's shape -----------------------------------------------

    known: dict[str, Any] = {"revision": None, "names": []}

    def area_names() -> list[str]:
        if known["revision"] != scene.structure_revision:
            known["names"] = areas()
            known["revision"] = scene.structure_revision
        return known["names"]

    def refit(name: str) -> bool:
        """Give a frame its resolution's shape (keeping its width and top-left corner)."""
        attrs = scene.get_node(name).attrs
        px_w, px_h = resolution(attrs)
        width, height = (max(1.0, float(v)) for v in attrs.get("size", DEFAULT_RESOLUTION))
        wanted = width * px_h / px_w
        if abs(wanted - height) <= ASPECT_TOLERANCE * max(wanted, height):
            return False
        ctx.run("set_attr", f"{name}.size", [round(width, 3), round(wanted, 3)])
        return True

    def keep_shapes() -> None:
        """After every command: a frame whose resolution (or size) changed takes the resolution's
        shape again, so any way of editing them (the Attribute Editor, scripts) keeps them in step."""
        for name in area_names():
            if scene.has(name):
                refit(name)

    ctx.track(session.commands.on_tidy(keep_shapes))

    ctx.command("create", create, label="New render area")
    ctx.command("wrap", wrap, label="Render area around selection")
    ctx.command("set_resolution", set_resolution, label="Set render resolution")
    ctx.command("set_orientation", set_orientation, label=lambda nodes=None, orientation=None: (
        "Make render area vertical" if orientation == VERTICAL else
        "Make render area horizontal" if orientation == HORIZONTAL else "Turn render area"))
    ctx.command("areas", areas, undoable=False)


def activate_ui(ui: Any) -> None:
    from .ui import activate_render_area_ui

    activate_render_area_ui(ui)
