"""The scope node: a scope drawn on the board, of the images linked to it.

Any ordinary link (``links``) joins an image, an image sequence or a movie to a scope, in
either direction: draw one with the link tool, or let ``scopes.add`` place a scope next to the
selected ones, already linked. A sequence or movie shows the frame on screen, and the scope
follows it as it plays or is scrubbed. A link to a group or backdrop brings every picture
inside it. Several are pooled (the waveform shows the first one). Nothing about the images is stored on the scope: the links are
the whole relationship, so deleting a link simply takes that image out of the scope.

This module is headless (the node type, the lookup and the command); the canvas item that
draws the scope is in ``node_ui.py``.
"""

from __future__ import annotations

from typing import Any

from pixelref.plugin_api import CAP_CONTENT, Attr, CommandError, NodeType

TYPE = "scope"
MODE_CHOICES = ("histogram", "waveform", "vector", "hue", "chromaticity")
HISTOGRAM_CHOICES = ("overlay", "parade", "luma")
WAVEFORM_CHOICES = ("luma", "parade")
ZOOM_CHOICES = ("1x", "2x")
XY_SOURCE_CHOICES = ("stored", "shown")
DEFAULT_SIZE = [360.0, 240.0]
MIN_SIZE = (160.0, 110.0)
PLACE_GAP = 60.0
SOURCE_TYPES = ("image", "sequence", "movie")  # what a scope shows (sequences, movies: the frame on screen)

SCOPE_TYPE = NodeType(
    name=TYPE,
    inherits="canvas_node",
    label="Scope",
    capabilities=frozenset({CAP_CONTENT}),
    compute={"local_bounds": lambda _session, node: [0.0, 0.0, *map(float, node.attrs.get("size", DEFAULT_SIZE))]},
    quick_attrs=("mode",),
    attrs=(
        Attr("size", "float2", list(DEFAULT_SIZE), group="Shape", doc="Width and height of the scope"),
        Attr("mode", "enum", "histogram", choices=MODE_CHOICES, group="Scope",
             doc="What it shows: histogram, waveform, vectorscope, hue and dominant colours, "
                 "or the CIE xy chromaticity diagram"),
        Attr("histogram_style", "enum", "overlay", choices=HISTOGRAM_CHOICES, group="Scope",
             doc="Histogram: R, G, B overlaid, side by side (parade) or luma"),
        Attr("waveform_style", "enum", "luma", choices=WAVEFORM_CHOICES, group="Scope",
             doc="Waveform: luma or an R, G, B parade"),
        Attr("zoom", "enum", "1x", choices=ZOOM_CHOICES, group="Scope",
             doc="Vectorscope: 2x spreads out low saturations"),
        Attr("skin_line", "bool", True, group="Scope", doc="Vectorscope: show the skin-tone line"),
        Attr("wide_gamuts", "bool", True, group="Scope",
             doc="Chromaticity: outline Display P3 and Rec.2020 as well as sRGB"),
        Attr("xy_source", "enum", "stored", choices=XY_SOURCE_CHOICES, group="Scope", label="xy Colours",
             doc="Chromaticity: the colours HDR images, EXR sequences and videos store, in their own colour "
                 "space (stored), or the pixels on screen taken as sRGB (shown)"),
        Attr("title", "string", "", group="Scope", doc="Shown in the header (empty: the linked images' names)"),
    ),
    doc="A colour scope (histogram, waveform, vectorscope, hue or chromaticity) of the images, "
        "image sequences and movies linked to it",
)


def options(attrs: dict[str, Any]) -> dict[str, str]:
    """A scope node's attributes as the options ``widgets.compute`` and the painter read."""
    return {"histogram": str(attrs.get("histogram_style", "overlay")),
            "waveform": str(attrs.get("waveform_style", "luma")),
            "zoom": "2" if attrs.get("zoom") == "2x" else "1",
            "skin": "1" if attrs.get("skin_line", True) else "0",
            "gamuts": "1" if attrs.get("wide_gamuts", True) else "0",
            "xy_source": "shown" if attrs.get("xy_source") == "shown" else "stored"}


def images_under(scene: Any, name: str) -> list[str]:
    """The node itself if it is a picture (an image, sequence or movie), plus every picture below
    it (groups, backdrops)."""
    return [n for n in [name, *scene.descendants(name)] if scene.get_node(n).node_type in SOURCE_TYPES]


def linked_images(scene: Any, scope: str) -> list[str]:
    """The pictures (images, sequences, movies) a scope shows: those linked to it (either end of
    a link), in link order; a linked group or backdrop brings every picture inside it."""
    scope_id = scene.get_node(scope).id
    found: list[str] = []
    for node in scene.iter_nodes():
        if node.node_type != "link":
            continue
        source, target = str(node.attrs.get("source") or ""), str(node.attrs.get("target") or "")
        other = target if source == scope_id else source if target == scope_id else ""
        name = scene.name_of_id(other) if other else None
        if not name or name == scope:
            continue
        for image in images_under(scene, name):
            if image not in found:
                found.append(image)
    return found


def activate_nodes(ctx: Any) -> None:
    session = ctx.session
    scene = session.scene
    ctx.register_node_type(SCOPE_TYPE)

    def add(images: Any = None, mode: str = "histogram", name: str = "Scope") -> str:
        """Put a scope next to images, image sequences or movies (default: the selected ones, or
        those in a selected group) and link each to it. ``mode``: histogram, waveform, vector, hue or chromaticity.
        Returns its name."""
        if mode not in MODE_CHOICES:
            raise CommandError(f"mode must be one of {', '.join(MODE_CHOICES)}")
        if images is None:
            images = list(session.selection.names)
        elif isinstance(images, str):
            images = [images]
        sources = [scene.resolve(n) for n in images]
        sources = [n for n in sources if images_under(scene, n)]
        if not sources:
            raise CommandError("Select an image, sequence or movie (or a group holding some) to add a scope for")
        bounds = [session.world_bounds(n) for n in sources]
        bounds = [b for b in bounds if b]
        if bounds:
            right = max(b[0] + b[2] for b in bounds)
            top = min(b[1] for b in bounds)
        else:
            right, top = 0.0, 0.0
        final = scene.unique_name(name)
        scene.create_node(TYPE, final, attrs={"translate": [round(right + PLACE_GAP, 3), round(top, 3)],
                                              "size": list(DEFAULT_SIZE), "mode": mode})
        for source in sources:
            ctx.run("links.connect", source, final, "Scope link", color=[150, 150, 150], thickness=1.5,
                    stroke_style="dash")
        session.selection.set([final])
        return final

    def sources(node: str) -> list[str]:
        """The images, sequences and movies a scope node shows (linked to it, or inside a linked group)."""
        name = scene.resolve(node)
        if scene.get_node(name).node_type != TYPE:
            raise CommandError(f"'{name}' isn't a scope")
        return linked_images(scene, name)

    ctx.command("add", add, alias="add_scope", label="Add Scope")
    ctx.command("sources", sources, undoable=False, echo=False)
