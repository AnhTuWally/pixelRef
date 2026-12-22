"""Templates: a render area whose images and texts are *fields*, filled from a form or JSON.

An artist designs a real sheet (a render area holding real images and captions), then marks what
changes from sheet to sheet with *Make Template*:

* an **image field** is an ordinary image with a field name. Its place on the sheet becomes its
  *slot* (``tpl_box``); whatever image fills it later is fitted into that box by the slot's ``fit``
  (contain / cover / actual / stretch), ``anchor`` and ``upscale`` settings. The original image is
  kept as the field's *sample*.
* a **text field** is a name inside a text: the text's ``tpl_text`` holds ``{{Name}}`` tokens and
  the words they replaced are the samples (``tpl_samples``).

Filling (``templates.fill``) takes plain data, the same whether it comes from the form or a JSON
file::

    {"defaults": {"fit": "cover"},
     "Title": "Hero Rifle v013",
     "Hero": "renders/rifle.exr",
     "Detail": {"image": "renders/detail.png", "fit": "contain", "focus": [0.5, 0.3]}}

A **grid** repeats one cell (an image, and the caption under it) for every image it is given:
``{"Turntable": ["t000.png", {"image": "t090.png", "name": "Side"}]}`` lays out two cells in the
grid's region, shrinking them when there are more than fit. A caption's ``{{name}}`` is the item's
name (its file name unless given); other text values of an item fill other caption tokens.

Each image setting resolves through one chain, the most specific winning: built-in default → the
slot's setting in the template → the data's ``defaults`` → a grid's own ``defaults`` → the item's
own value. A slot with
``tpl_lock`` keeps its own fit whatever the data says. The resolved values, and where each came from,
are kept on the filled image (``tpl_resolved``).
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from pixelref.plugin_api import Attr, CommandError, xform

from .sheets import FILE_KEY, SheetError, inputs_from_png, sheets_from_data, sheets_from_file, sheets_from_folder

IMAGE = "image"
TEXT = "annotation_text"
RENDER_AREA = "render_area"
FITS = ("contain", "cover", "actual", "stretch")
FIT_LABELS = {"contain": "Fit whole image", "cover": "Fill (crop)", "actual": "Actual pixels",
              "stretch": "Stretch"}
ANCHORS = ("center", "top", "bottom", "left", "right", "top_left", "top_right", "bottom_left", "bottom_right")
ANCHOR_LABELS = {"center": "Centre", "top": "Top", "bottom": "Bottom", "left": "Left", "right": "Right",
                 "top_left": "Top left", "top_right": "Top right", "bottom_left": "Bottom left",
                 "bottom_right": "Bottom right"}
UPSCALES = ("warn", "allow", "never")
UPSCALE_LABELS = {"warn": "Allow, warn", "allow": "Allow", "never": "Never enlarge"}
# How an EXR is shown (the exr plugin's attributes on image nodes): input key → node attribute.
VIEW = {"colorspace": "colorspace", "exposure": "exposure", "gamma": "gamma", "layer": "exr_layer",
        "channel": "channel", "matte_layer": "matte_layer", "matte_channels": "matte_channels",
        "matte_invert": "matte_invert", "matte_mode": "matte_mode"}
VIEW_DEFAULTS = {"colorspace": "", "exposure": 0.0, "gamma": 1.0, "layer": "", "channel": "rgb",
                 "matte_layer": "", "matte_channels": "", "matte_invert": False, "matte_mode": "multiply"}
CHANNELS = ("rgb", "r", "g", "b", "a", "luma")  # the exr plugin's (plugins don't import each other)
MATTE_MODES = ("multiply", "replace")  # the exr plugin's too
EXPOSURE_RANGE = (-20.0, 20.0)
GAMMA_RANGE = (0.1, 5.0)
BUILTIN = {"fit": "contain", "anchor": "center", "upscale": "warn", "focus": None, **VIEW_DEFAULTS}
PLACING = ("fit", "anchor", "upscale", "focus")
SETTINGS = PLACING + tuple(VIEW)  # what data may set on an image field
TOKEN = re.compile(r"\{\{\s*([^{}]+?)\s*\}\}")
LOW_RES_TOLERANCE = 1.01  # enlarging by less than 1 % is not worth a warning


# What the plugin adds to every canvas node. All are hidden and left out of files at their defaults,
# so resetting them makes a node plain again (see strip_template).
ATTRS = (
    Attr("tpl_field", "string", "", group="Template", hidden=True, omit_default=True,
         doc="Image field name: the image is replaced when the template is filled"),
    Attr("tpl_fit", "enum", "contain", choices=FITS, group="Template", hidden=True, omit_default=True,
         doc="How a filling image fits the slot: contain, cover (crop), actual pixels, stretch"),
    Attr("tpl_anchor", "enum", "center", choices=ANCHORS, group="Template", hidden=True, omit_default=True,
         doc="Which part of the slot / image is kept when it doesn't fill it exactly"),
    Attr("tpl_upscale", "enum", "warn", choices=UPSCALES, group="Template", hidden=True, omit_default=True,
         doc="Small images: warn (allow, flagged LOW RES on screen), allow, or never enlarge"),
    Attr("tpl_lock", "bool", False, group="Template", hidden=True, omit_default=True,
         doc="Inputs can't change this slot's fit"),
    Attr("tpl_box", "any", None, group="Template", hidden=True, omit_default=True,
         doc="The slot: [x, y, w, h] in the parent's space"),
    Attr("tpl_view", "any", None, group="Template", hidden=True, omit_default=True,
         doc="The slot's own EXR view ({colorspace, exposure, gamma, layer, channel, matte_…}, those set)"),
    Attr("tpl_sample", "any", None, group="Template", hidden=True, omit_default=True,
         doc="The image the template was made with: {asset, path, crop}"),
    Attr("tpl_value", "any", None, group="Template", hidden=True, omit_default=True,
         doc="What filled the field last: {image, <settings>} (None: the sample)"),
    Attr("tpl_resolved", "any", None, group="Template", hidden=True, omit_default=True,
         doc="The settings the fill used and where each came from, plus low_res"),
    Attr("tpl_text", "text", "", group="Template", hidden=True, omit_default=True,
         doc="Text with {{Field}} tokens"),
    Attr("tpl_runs", "any", None, group="Template", hidden=True, omit_default=True,
         doc="The template text's formatting runs (tokens inside them)"),
    Attr("tpl_samples", "any", None, group="Template", hidden=True, omit_default=True,
         doc="{field: the words it replaced}"),
    Attr("tpl_values", "any", None, group="Template", hidden=True, omit_default=True,
         doc="{field: text filled in} for this text's fields"),
    Attr("tpl_grid", "any", None, group="Template", hidden=True, omit_default=True,
         doc="On a grid's first cell: {name, region, cell, gap, columns, caption, caption_offset, samples, "
             "value}"),
    Attr("tpl_cell", "string", "", group="Template", hidden=True, omit_default=True,
         doc="The grid this image or caption is a cell of"),
    Attr("tpl_inputs", "any", None, group="Template", hidden=True, omit_default=True,
         doc="On a template's render area: what it was last filled with, {shared, own}"),
    Attr("tpl_defaults", "any", None, group="Template", hidden=True, omit_default=True,
         doc="On a render area: the inputs' defaults (fit, anchor, upscale, focus) for its fields"),
)


def strip_template(scene: Any) -> None:
    """Make every node of a (scratch) scene plain: no fields, slots, grids or remembered inputs.
    Images and texts keep what they show. The attributes are removed (what the scene does for an
    omit_default attribute set back to its default), so the file carries none of them."""
    for node in scene.iter_nodes():
        for attr in ATTRS:
            node.attrs.pop(attr.name, None)


def anchor_xy(anchor: str) -> tuple[float, float]:
    """Where in the box (0..1, 0..1) an anchor sits."""
    x = 0.0 if "left" in anchor else 1.0 if "right" in anchor else 0.5
    y = 0.0 if "top" in anchor else 1.0 if "bottom" in anchor else 0.5
    return x, y


def tokens(text: str) -> list[str]:
    """Field names in a template text, in order, without repeats."""
    return list(dict.fromkeys(match.group(1) for match in TOKEN.finditer(text or "")))


def substitute(text: str, values: dict[str, str]) -> str:
    return TOKEN.sub(lambda m: str(values.get(m.group(1), m.group(0))), text or "")


def fit_image(box: list[float], size: tuple[float, float], settings: dict[str, Any],
              px_per_unit: float) -> dict[str, Any]:
    """Place a ``size`` (source pixels) image in ``box`` ([x, y, w, h], parent space).

    Returns the image attrs (translate, scale, crop) plus ``low_res`` ([source px, output px] across
    the shown width when it is enlarged, else None). ``px_per_unit`` is how many output pixels one
    board unit becomes in the render (1 outside a render area)."""
    bx, by, bw, bh = (float(v) for v in box)
    nw, nh = max(1.0, float(size[0])), max(1.0, float(size[1]))
    fit, anchor, upscale, focus = settings["fit"], settings["anchor"], settings["upscale"], settings["focus"]
    one_to_one = 1.0 / max(px_per_unit, 1e-9)  # board units per source pixel at 1:1 output
    if fit == "stretch":
        sx, sy = bw / nw, bh / nh
        if upscale == "never":
            sx, sy = min(sx, one_to_one), min(sy, one_to_one)
    else:
        s = {"contain": min(bw / nw, bh / nh), "cover": max(bw / nw, bh / nh), "actual": one_to_one}[fit]
        if upscale == "never":
            s = min(s, one_to_one)
        sx = sy = s
    # The part of the source that shows (cropped where the box is smaller than the scaled image).
    cw, ch = min(nw, bw / sx), min(nh, bh / sy)
    ax, ay = anchor_xy(anchor)
    if focus is not None:
        fx, fy = float(focus[0]), float(focus[1])
        cx = min(max(fx * nw - cw / 2.0, 0.0), nw - cw)
        cy = min(max(fy * nh - ch / 2.0, 0.0), nh - ch)
    else:
        cx, cy = (nw - cw) * ax, (nh - ch) * ay
    dw, dh = cw * sx, ch * sy  # shown size on the board
    left, top = bx + (bw - dw) * ax, by + (bh - dh) * ay
    cropped = cw < nw - 1e-6 or ch < nh - 1e-6
    crop = [round(cx, 3), round(cy, 3), round(cw, 3), round(ch, 3)] if cropped else None
    out_px = dw * px_per_unit
    low_res = [round(cw), round(out_px)] if out_px > cw * LOW_RES_TOLERANCE else None
    return {"translate": [round(left - cx * sx, 3), round(top - cy * sy, 3)],
            "scale": [round(sx, 6), round(sy, 6)], "crop": crop, "low_res": low_res}


def grid_layout(count: int, region: list[float], cell: list[float], gap: list[float],
                columns: int) -> tuple[list[list[float]], float]:
    """Where ``count`` cells go in ``region``: their boxes ([x, y, w, h] of the image part) and the
    scale applied to the designed cell (1, or less when they don't all fit at full size).

    ``cell`` is the designed cell's [image w, image h, total h] (the total includes its caption).
    The number of columns giving the biggest cells wins; ties go to the designed number."""
    rx, ry, rw, rh = (float(v) for v in region)
    cw, ch, total = (float(v) for v in cell)
    gx, gy = (float(v) for v in gap)
    if count <= 0:
        return [], 1.0
    options = []
    for cols in range(1, count + 1):
        rows = -(-count // cols)
        k = min(1.0, rw / max(1e-6, cols * cw + (cols - 1) * gx), rh / max(1e-6, rows * total + (rows - 1) * gy))
        options.append((round(k, 6), -abs(cols - columns), -rows, cols))
    k, _closeness, _rows, cols = max(options)
    boxes = []
    for index in range(count):
        row, col = divmod(index, cols)
        boxes.append([round(rx + col * (cw + gx) * k, 3), round(ry + row * (total + gy) * k, 3),
                      round(cw * k, 3), round(ch * k, 3)])
    return boxes, k


def check_settings(values: Any, where: str, colorspace_ok: Any = None, matte_check: Any = None) -> dict[str, Any]:
    """The image settings in ``values`` (a dict), checked; errors name the JSON path.
    ``colorspace_ok(name)`` says whether the colour management in use knows a colour space;
    ``matte_check(text)`` tidies a matte expression, raising CommandError when it is bad."""
    if not isinstance(values, dict):
        raise CommandError(f"{where}: expected an object, got {type(values).__name__}")
    out: dict[str, Any] = {}
    for key in SETTINGS:
        if key not in values:
            continue
        value = values[key]
        if key == "fit" and value not in FITS:
            raise CommandError(f"{where}.fit: {value!r} is not one of {', '.join(FITS)}")
        if key == "anchor" and value not in ANCHORS:
            raise CommandError(f"{where}.anchor: {value!r} is not one of {', '.join(ANCHORS)}")
        if key == "upscale" and value not in UPSCALES:
            raise CommandError(f"{where}.upscale: {value!r} is not one of {', '.join(UPSCALES)}")
        if key == "focus" and value is not None:
            if (not isinstance(value, (list, tuple)) or len(value) != 2
                    or not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in value)):
                raise CommandError(f"{where}.focus: expected [x, y] between 0 and 1")
            value = [min(1.0, max(0.0, float(value[0]))), min(1.0, max(0.0, float(value[1])))]
        if key in ("exposure", "gamma"):
            low, high = EXPOSURE_RANGE if key == "exposure" else GAMMA_RANGE
            if not isinstance(value, (int, float)) or isinstance(value, bool) or not low <= value <= high:
                raise CommandError(f"{where}.{key}: expected a number from {low:g} to {high:g}")
            value = float(value)
        if key in ("colorspace", "layer"):
            if not isinstance(value, str):
                raise CommandError(f"{where}.{key}: expected a name")
            if key == "colorspace" and value and colorspace_ok is not None and not colorspace_ok(value):
                raise CommandError(f"{where}.colorspace: the OCIO config has no colour space {value!r}")
        if key == "channel" and value not in CHANNELS:
            raise CommandError(f"{where}.channel: {value!r} is not one of {', '.join(CHANNELS)}")
        if key in ("matte_layer", "matte_channels") and not isinstance(value, str):
            raise CommandError(f"{where}.{key}: expected text")
        if key == "matte_channels" and value and matte_check is not None:
            try:
                value = matte_check(value)
            except CommandError as exc:
                raise CommandError(f"{where}.matte_channels: {exc}") from None
        if key == "matte_invert" and not isinstance(value, bool):
            raise CommandError(f"{where}.matte_invert: expected true or false")
        if key == "matte_mode" and value not in MATTE_MODES:
            raise CommandError(f"{where}.matte_mode: {value!r} is not one of {', '.join(MATTE_MODES)}")
        out[key] = value
    return out


validate_settings = check_settings


def resolve(slot: dict[str, Any], defaults: dict[str, Any], item: dict[str, Any],
            locked: bool) -> tuple[dict[str, Any], dict[str, str]]:
    """The settings an image field uses, and where each came from ("default", "template", "inputs
    defaults", "inputs"). A locked slot keeps the template's fit."""
    return resolve_layers(slot, [("inputs defaults", defaults), ("inputs", item)], locked)


def resolve_layers(slot: dict[str, Any], layers: list[tuple[str, dict[str, Any]]],
                   locked: bool) -> tuple[dict[str, Any], dict[str, str]]:
    """Like :func:`resolve`, with the inputs as named layers from least to most specific (each
    template's own layers come last: they win). Sources name the layer each value came from;
    "template" is the slot's own setting."""
    values: dict[str, Any] = {}
    sources: dict[str, str] = {}
    chain = [("template", slot)] + list(layers)
    for key in SETTINGS:
        for source, layer in reversed(chain):
            if key == "fit" and locked and source != "template":
                continue
            if key in layer and layer[key] is not None:
                values[key], sources[key] = layer[key], source
                break
        else:
            values[key], sources[key] = BUILTIN[key], "default"
    return values, sources


def activate(ctx: Any) -> None:
    session = ctx.session
    scene = session.scene

    def colorspace_ok(name: str) -> bool:
        """Whether the OCIO config in use knows a colour space (True when there is none to ask)."""
        color = session.services.get("color")
        try:
            config = color.config() if color is not None else None
        except Exception:  # noqa: BLE001 - colour management is optional
            config = None
        return config is None or config.getColorSpace(name) is not None

    def validate_settings(values: Any, where: str) -> dict[str, Any]:  # noqa: F811 - knows the OCIO config
        exr = session.services.get("exr")
        return check_settings(values, where, colorspace_ok, getattr(exr, "check_matte", None))

    # ---- EXR view ---------------------------------------------------------------------------

    def view_of(name: str) -> dict[str, Any]:
        """The EXR view an image node has now (only the settings its type has: the exr plugin's)."""
        node = scene.get_node(name)
        return {key: node.attrs.get(attr, VIEW_DEFAULTS[key]) for key, attr in VIEW.items()
                if scene.attr_spec(node, attr) is not None}

    def slot_view(name: str) -> dict[str, Any]:
        """The slot's own EXR view: what the designer set (taken from the image the first time)."""
        attrs = scene.get_node(name).attrs
        if attrs.get("tpl_view") is None:
            view = {k: v for k, v in view_of(name).items() if v != VIEW_DEFAULTS[k]}
            ctx.run("set_attr", f"{name}.tpl_view", view)
            return view
        return dict(attrs["tpl_view"])

    def view_attrs(name: str, settings: dict[str, Any]) -> dict[str, Any]:
        """The node attributes that show ``settings``' EXR view (those the node has)."""
        node = scene.get_node(name)
        return {attr: settings.get(key, VIEW_DEFAULTS[key]) for key, attr in VIEW.items()
                if scene.attr_spec(node, attr) is not None}

    ctx.extend_node_type("canvas_node", ATTRS)

    def images_api() -> Any:
        api = session.services.get("images")
        if api is None:
            raise CommandError("Templates need the Images plugin")
        return api

    # ---- Finding fields --------------------------------------------------------------------------

    def area_of(name: str) -> str | None:
        for ancestor in scene.ancestors(name):
            if scene.get_node(ancestor).node_type == RENDER_AREA:
                return ancestor
        return None

    def px_per_unit(name: str) -> float:
        area = area_of(name)
        if area is None:
            return 1.0
        attrs = scene.get_node(area).attrs
        width = max(1.0, float(attrs.get("size", [1.0, 1.0])[0]))
        return float(attrs.get("px_width", width)) / width

    def in_template(name: str) -> bool:
        """Fields only count inside a render area (a copy dragged out of one is a plain item)."""
        return any(scene.get_node(a).node_type == RENDER_AREA for a in scene.ancestors(name))

    def is_grid_first(node: Any) -> bool:
        """The image holding a grid: it carries the grid and is the grid's own first cell (a copy
        of it elsewhere, or an image field that once was one, doesn't count)."""
        grid = node.attrs.get("tpl_grid")
        return (node.node_type == IMAGE and isinstance(grid, dict) and bool(grid.get("name"))
                and node.attrs.get("tpl_cell") == grid["name"] and not node.attrs.get("tpl_field")
                and in_template(node.name))

    def image_fields() -> dict[str, list[str]]:
        found: dict[str, list[str]] = {}
        for node in scene.iter_nodes():
            field = str(node.attrs.get("tpl_field", "") or "")
            if field and node.node_type == IMAGE and not node.attrs.get("tpl_cell") and in_template(node.name):
                found.setdefault(field, []).append(node.name)
        return found

    def text_fields() -> dict[str, list[str]]:
        found: dict[str, list[str]] = {}
        for node in scene.iter_nodes():
            if (node.node_type == TEXT and node.attrs.get("tpl_text") and not node.attrs.get("tpl_cell")
                    and in_template(node.name)):
                for field in tokens(str(node.attrs["tpl_text"])):
                    found.setdefault(field, []).append(node.name)
        return found

    def grid_fields() -> dict[str, list[str]]:
        """{grid name: the first cell of each grid of that name (one per template, like image fields)}."""
        found: dict[str, list[str]] = {}
        seen: set[tuple[str, str | None]] = set()
        for node in scene.iter_nodes():
            if is_grid_first(node):
                name = node.attrs["tpl_grid"]["name"]
                key = (name, area_of(node.name))
                if key not in seen:  # a pasted copy in the same template: the first wins
                    seen.add(key)
                    found.setdefault(name, []).append(node.name)
        return found

    def grid_firsts() -> list[str]:
        return [first for firsts in grid_fields().values() for first in firsts]

    def cells_of(first: str) -> list[str]:
        """Every image and caption of the grid ``first`` holds, in board order."""
        grid = (scene.get_node(first).attrs.get("tpl_grid") or {}).get("name") if scene.has(first) else None
        if not grid:
            return []
        area = area_of(first)
        return [node.name for node in scene.iter_nodes() if node.attrs.get("tpl_cell") == grid
                and (area is None or area in scene.ancestors(node.name))]

    def fields() -> list[dict[str, Any]]:
        """Every field of the board, in board order: {name, kind ("image" / "text"), nodes, sample,
        value, settings (images: the slot's own), resolved (images: what the last fill used)}."""
        out: list[dict[str, Any]] = []
        texts = text_fields()
        for field, names in image_fields().items():
            attrs = scene.get_node(names[0]).attrs
            out.append({"name": field, "kind": "image", "nodes": names,
                        "sample": attrs.get("tpl_sample"), "value": attrs.get("tpl_value"),
                        "settings": {"fit": attrs.get("tpl_fit", "contain"),
                                     "anchor": attrs.get("tpl_anchor", "center"),
                                     "upscale": attrs.get("tpl_upscale", "warn"),
                                     "lock": bool(attrs.get("tpl_lock", False))},
                        "resolved": attrs.get("tpl_resolved")})
        for field, firsts in grid_fields().items():
            attrs = scene.get_node(firsts[0]).attrs
            grid = attrs["tpl_grid"]
            each = [{"first": f, "cells": [n for n in cells_of(f) if scene.get_node(n).node_type == IMAGE]}
                    for f in firsts]
            out.append({"name": field, "kind": "grid", "nodes": firsts, "sample": len(grid.get("samples") or []),
                        "value": grid.get("value"), "caption": bool(grid.get("caption")),
                        "settings": {"fit": attrs.get("tpl_fit", "contain"),
                                     "anchor": attrs.get("tpl_anchor", "center"),
                                     "upscale": attrs.get("tpl_upscale", "warn"),
                                     "lock": bool(attrs.get("tpl_lock", False))},
                        "grids": each, "cells": each[0]["cells"]})
        for field, names in texts.items():
            attrs = scene.get_node(names[0]).attrs
            sample = (attrs.get("tpl_samples") or {}).get(field, "")
            value = (attrs.get("tpl_values") or {}).get(field)
            out.append({"name": field, "kind": "text", "nodes": list(dict.fromkeys(names)), "sample": sample,
                        "value": value})
        return out

    # ---- Filling ------------------------------------------------------------------------------------

    def place_image(name: str, source: dict[str, Any], layers: list[tuple[str, dict[str, Any]]],
                    value: Any) -> None:
        node = scene.get_node(name)
        attrs = node.attrs
        box = attrs.get("tpl_box")
        if not box:
            raise CommandError(f"'{name}' is an image field without a slot (make the template again)")
        size = images_api().sizer({**source, "crop": None})
        if size is None:
            missing = source.get("path") or "the image"
            raise CommandError(f"Can't read the size of {missing}")
        # Only what the designer set (sparse attributes are absent at their defaults).
        slot = {key: attrs[f"tpl_{key}"] for key in ("fit", "anchor", "upscale") if f"tpl_{key}" in attrs}
        slot.update(slot_view(name))
        settings, sources = resolve_layers(slot, layers, bool(attrs.get("tpl_lock", False)))
        placed = fit_image(box, size, settings, px_per_unit(name))
        ctx.run("set_attrs", name, {**view_attrs(name, settings),
            "asset": source.get("asset", ""), "path": source.get("path", ""), "crop": placed["crop"],
            "translate": placed["translate"], "scale": placed["scale"], "rotate": 0.0, "pivot": [0.0, 0.0],
            "tpl_value": value,
            "tpl_resolved": {"settings": settings, "sources": sources, "low_res": placed["low_res"],
                             "size": [int(size[0]), int(size[1])],
                             "placed": {"translate": placed["translate"], "scale": placed["scale"]}},
        })

    def follow_moves() -> list[str]:
        """Slots follow their image when the designer moves or resizes it (or groups it, or lays
        out a copy of the sheet another way): an image field whose place differs from where the
        template put it carries its slot along by the same move. Returns the fields moved."""
        moved = []
        for node in list(scene.iter_nodes()):
            attrs = node.attrs
            box = attrs.get("tpl_box")
            if node.node_type != IMAGE or not box or not attrs.get("tpl_field") or attrs.get("tpl_cell"):
                continue
            sample = attrs.get("tpl_sample") or {}
            resolved = attrs.get("tpl_resolved") or {}
            filled = attrs.get("tpl_value") is not None
            reference = resolved.get("placed") if filled else sample
            if not reference or "translate" not in reference or "scale" not in reference:
                continue
            t0, s0 = [float(v) for v in reference["translate"]], [float(v) for v in reference["scale"]]
            t1 = [float(v) for v in attrs.get("translate", [0.0, 0.0])]
            s1 = [float(v) for v in attrs.get("scale", [1.0, 1.0])]
            if all(abs(a - b) < 1e-6 for a, b in zip(t0 + s0, t1 + s1)) or not all(s0):
                continue
            kx, ky = s1[0] / s0[0], s1[1] / s0[1]
            new_box = [round(t1[0] + kx * (float(box[0]) - t0[0]), 3), round(t1[1] + ky * (float(box[1]) - t0[1]), 3),
                       round(float(box[2]) * abs(kx), 3), round(float(box[3]) * abs(ky), 3)]
            values: dict[str, Any] = {"tpl_box": new_box}
            if filled:
                values["tpl_resolved"] = {**resolved, "placed": {"translate": t1, "scale": s1}}
                if "translate" in sample and "scale" in sample:  # the sample goes along too
                    st, ss = sample["translate"], sample["scale"]
                    values["tpl_sample"] = {**sample, "translate": [round(t1[0] + kx * (float(st[0]) - t0[0]), 3),
                                                                    round(t1[1] + ky * (float(st[1]) - t0[1]), 3)],
                                            "scale": [round(float(ss[0]) * kx, 6), round(float(ss[1]) * ky, 6)]}
            else:
                values["tpl_sample"] = {**sample, "translate": t1, "scale": s1}
            ctx.run("set_attrs", node.name, values)
            moved.append(node.name)
        return moved

    ctx.track(session.commands.on_tidy(follow_moves))

    def follow_view() -> list[str]:
        """A slot keeps the EXR view the designer gives its image by hand: changed on a slot showing
        its sample, it is the slot's view; changed on a filled one, it becomes the slot's setting
        for what was changed (inputs that set it still win next time). Returns the images changed."""
        changed = []
        for node in list(scene.iter_nodes()):
            attrs = node.attrs
            if node.node_type != IMAGE or not attrs.get("tpl_box") or attrs.get("tpl_cell"):
                continue
            if not (attrs.get("tpl_field") or attrs.get("tpl_grid")) or attrs.get("tpl_view") is None:
                continue
            now = view_of(node.name)
            if not now:
                continue
            resolved = attrs.get("tpl_resolved")
            if resolved is None:  # the sample shows: its view is the slot's
                view = {k: v for k, v in now.items() if v != VIEW_DEFAULTS[k]}
                if view != attrs["tpl_view"]:
                    ctx.run("set_attr", f"{node.name}.tpl_view", view)
                    changed.append(node.name)
                continue
            shown = resolved.get("settings") or {}
            edits = {k: v for k, v in now.items() if k in shown and shown[k] != v}
            if edits:
                view = {**attrs["tpl_view"], **edits}
                ctx.run("set_attrs", node.name, {
                    "tpl_view": {k: v for k, v in view.items() if v != VIEW_DEFAULTS[k]},
                    "tpl_resolved": {**resolved, "settings": {**shown, **edits},
                                     "sources": {**(resolved.get("sources") or {}), **{k: "template" for k in edits}}}})
                changed.append(node.name)
        return changed

    ctx.track(session.commands.on_tidy(follow_view))

    def restore_sample(name: str) -> None:
        """Show the image the template was made with, exactly as it was placed (its own crop too)."""
        sample = scene.get_node(name).attrs.get("tpl_sample") or {}
        ctx.run("set_attrs", name, {**view_attrs(name, slot_view(name)),
            "asset": sample.get("asset", ""), "path": sample.get("path", ""), "crop": sample.get("crop"),
            "translate": sample.get("translate", [0.0, 0.0]), "scale": sample.get("scale", [1.0, 1.0]),
            "rotate": sample.get("rotate", 0.0), "pivot": sample.get("pivot", [0.0, 0.0]),
            "tpl_value": None, "tpl_resolved": None})

    def image_source(path: str, base_dir: Path | None) -> dict[str, Any]:
        file = Path(path).expanduser()
        if not file.is_absolute():
            file = (base_dir or session.base_dir()) / file
        if not file.is_file():
            raise CommandError(f"Image not found: {file}")
        return images_api().source_from_file(file)

    # ---- Grids --------------------------------------------------------------------------------------

    IMAGE_STATE = ("asset", "path", "crop", "translate", "scale", "rotate", "pivot")
    TEXT_STATE = ("text", "runs", "translate", "scale")

    def snapshot(name: str, keys: tuple[str, ...]) -> dict[str, Any]:
        attrs = scene.get_node(name).attrs
        return {key: attrs.get(key) for key in keys if key in attrs}

    def grid_items(key: str, value: Any, base: Path | None) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        """A grid's value checked: (items, the grid's defaults). Items get "image" (absolute path),
        "source", "name", their image settings and other text values (caption tokens)."""
        if isinstance(value, list):
            raw, defaults = value, {}
        elif isinstance(value, dict):
            raw = value.get("items", [])
            defaults = validate_settings(value.get("defaults", {}), f"{key}.defaults")
            if not isinstance(raw, list):
                raise CommandError(f"{key}.items: expected a list of images")
        else:
            raise CommandError(f"{key}: expected a list of images (or {{\"items\": [...]}})")
        items = []
        for index, entry in enumerate(raw):
            where = f"{key}[{index}]"
            entry = {"image": entry} if isinstance(entry, str) else entry
            if not isinstance(entry, dict) or not isinstance(entry.get("image"), str) or not entry["image"]:
                raise CommandError(f"{where}: expected an image path or {{\"image\": path, ...}}")
            settings = validate_settings(entry, where)
            file = Path(entry["image"]).expanduser()
            file = file if file.is_absolute() else (base or session.base_dir()) / file
            texts = {k: str(v) for k, v in entry.items()
                     if k not in ("image", *SETTINGS) and isinstance(v, (str, int, float)) and not isinstance(v, bool)}
            texts.setdefault("name", file.stem)
            items.append({"image": str(file), "source": image_source(str(file), None), "settings": settings,
                          "texts": texts, "entry": {k: v for k, v in entry.items() if k != "image"}})
        return items, defaults

    def clear_generated(first: str, caption: str | None) -> None:
        extra = [n for n in cells_of(first) if n not in (first, caption)]
        if extra:
            ctx.run("delete", extra)

    def new_cell(template: str, grid: str, index: int, attrs: dict[str, Any]) -> str:
        node = scene.get_node(template)
        copied = {k: v for k, v in node.attrs.items()
                  if k not in ("tpl_grid", "tpl_sample", "tpl_value", "tpl_resolved",
                               "source_image", "source_frame")}  # a cell never shares its picture
        suffix = "_caption" if node.node_type == TEXT else ""
        name = scene.unique_name(f"{grid.replace(' ', '_')}_{index + 1}{suffix}")
        scene.create_node(node.node_type, name, parent=node.parent, attrs={**copied, **attrs, "tpl_cell": grid})
        return name

    def fill_grid(first: str, items: list[dict[str, Any]] | None, grid_defaults: dict[str, Any],
                  layer_fn: Any, value: Any) -> None:
        """Lay out one cell per item (None: the template's own cells, its samples)."""
        grid = dict(scene.get_node(first).attrs["tpl_grid"])
        name, caption = grid["name"], grid.get("caption")
        clear_generated(first, caption)
        visible = {"visibility": 1}
        if items is None:  # the samples, exactly as designed
            view = view_attrs(first, slot_view(first))
            for index, sample in enumerate(grid.get("samples") or []):
                image_attrs = {**view, **sample["image"], "tpl_value": None, "tpl_resolved": None, **visible}
                if index == 0:
                    ctx.run("set_attrs", first, image_attrs)
                else:
                    new_cell(first, name, index, image_attrs)
                if caption and sample.get("caption") is not None:
                    text_attrs = {**sample["caption"], **visible}
                    if index == 0:
                        ctx.run("set_attrs", caption, {**text_attrs, "tpl_values": None})
                    else:
                        new_cell(caption, name, index, {**text_attrs, "tpl_values": None})
            ctx.run("set_attr", f"{first}.tpl_grid", {**grid, "value": None})
            return
        boxes, k = grid_layout(len(items), grid["region"], grid["cell"], grid["gap"], int(grid.get("columns", 1)))
        hidden = not items
        ctx.run("set_attrs", first, {"visibility": 0 if hidden else 1})
        if caption:
            ctx.run("set_attrs", caption, {"visibility": 0 if hidden else 1})
        caption_scale = grid.get("caption_scale", [1.0, 1.0])
        dx, dy = grid.get("caption_offset", [0.0, 0.0])
        for index, (item, box) in enumerate(zip(items, boxes)):
            cell = first if index == 0 else new_cell(first, name, index, {})
            ctx.run("set_attr", f"{cell}.tpl_box", box)
            place_image(cell, item["source"], layer_fn(item["settings"], grid_defaults),
                        {"image": item["image"], **item["entry"]})
            if caption:
                text_attrs = {"translate": [round(box[0] + dx * k, 3), round(box[1] + dy * k, 3)],
                              "scale": [round(caption_scale[0] * k, 6), round(caption_scale[1] * k, 6)],
                              "tpl_values": item["texts"]}
                target = caption if index == 0 else new_cell(caption, name, index, {})
                ctx.run("set_attrs", target, text_attrs)
                write_text(target)
        ctx.run("set_attr", f"{first}.tpl_grid", {**grid, "value": value})

    def unlink(name: str) -> None:
        """Give a linked image (image_links plugin) a picture of its own."""
        links = session.services.get("image_links")
        if links is not None and links.members(name):
            ctx.run("image_links.unlink", [name])

    def unlink_other_fields(area: str, was: set[str]) -> None:
        """Two fields can't share a picture, each being filled with its own: the new one
        (not in ``was``, the fields there were before) is unlinked."""
        links = session.services.get("image_links")
        for name in scene.descendants(area) if links is not None else ():
            if not scene.get_node(name).attrs.get("tpl_field"):
                continue
            fields = [n for n in links.members(name) if scene.get_node(n).attrs.get("tpl_field")]
            for other in sorted(fields, key=lambda n: n not in was)[1:]:
                unlink(other)

    def make_grid(name: str, nodes: list[str], captions: list[str | None]) -> str:
        """Make images (and the captions under them) one grid: the first is the cell repeated."""
        if len(nodes) < 1:
            raise CommandError(f"Grid {name!r} needs at least one image")
        boxes = [slot_box(n) for n in nodes]
        order = sorted(range(len(nodes)), key=lambda i: (round(boxes[i][1] / max(1.0, boxes[i][3] / 2)),
                                                         boxes[i][0]))
        nodes = [nodes[i] for i in order]
        captions = [captions[i] if i < len(captions) else None for i in order]
        boxes = [boxes[i] for i in order]
        for node in nodes:
            unlink(node)
        first, caption = nodes[0], captions[0]
        cw, ch = boxes[0][2], boxes[0][3]
        total = ch
        offset, caption_scale = [0.0, 0.0], [1.0, 1.0]
        if caption is not None:
            cap_box = slot_box(caption)
            cap_attrs = scene.get_node(caption).attrs
            offset = [round(float(cap_attrs.get("translate", [0, 0])[0]) - boxes[0][0], 3),
                      round(float(cap_attrs.get("translate", [0, 0])[1]) - boxes[0][1], 3)]
            caption_scale = [float(v) for v in cap_attrs.get("scale", [1.0, 1.0])]
            total = max(ch, cap_box[1] + cap_box[3] - boxes[0][1])
        rects = boxes + [slot_box(c) for c in captions if c is not None]
        left, top = min(r[0] for r in rects), min(r[1] for r in rects)
        right, bottom = max(r[0] + r[2] for r in rects), max(r[1] + r[3] for r in rects)
        xs = sorted({round(b[0], 1) for b in boxes})
        ys = sorted({round(b[1], 1) for b in boxes})
        gx = min((b - a for a, b in zip(xs, xs[1:])), default=cw + 16.0) - cw
        gy = min((b - a for a, b in zip(ys, ys[1:])), default=total + 16.0) - total
        samples = []
        for node, cap in zip(nodes, captions):
            samples.append({"image": snapshot(node, IMAGE_STATE),
                            "caption": snapshot(cap, TEXT_STATE) if cap is not None and caption is not None else None})
        attrs = scene.get_node(first).attrs
        guessed = "cover" if attrs.get("crop") is not None else "contain"
        ctx.run("set_attrs", first, {
            "tpl_field": "", "tpl_fit": attrs.get("tpl_fit") or guessed, "tpl_box": boxes[0],
            "tpl_grid": {"name": name, "region": [round(left, 3), round(top, 3), round(right - left, 3),
                                                  round(bottom - top, 3)],
                         "cell": [cw, ch, round(total, 3)], "gap": [round(max(0.0, gx), 3), round(max(0.0, gy), 3)],
                         "columns": max(1, len(xs)), "caption": caption, "caption_offset": offset,
                         "caption_scale": caption_scale, "samples": samples, "value": None}})
        for node in nodes:
            ctx.run("set_attr", f"{node}.tpl_cell", name)
        for cap in captions:
            if cap is not None:
                ctx.run("set_attr", f"{cap}.tpl_cell", name)
        if caption is not None:
            cap_attrs = scene.get_node(caption).attrs
            if not tokens(str(cap_attrs.get("tpl_text", ""))):
                current = str(cap_attrs.get("text", ""))
                ctx.run("set_attrs", caption, {"tpl_text": "{{name}}", "tpl_runs": None,
                                               "tpl_samples": {"name": current}, "tpl_values": None})
        return first

    def clear_grid(first: str) -> None:
        """Stop a grid being one (its cells stay as they are, as plain images and texts)."""
        for cell in cells_of(first):
            ctx.run("set_attrs", cell, {"tpl_cell": "", "tpl_text": "", "tpl_runs": None, "tpl_samples": None,
                                        "tpl_values": None})
        ctx.run("set_attrs", first, {"tpl_grid": None, "tpl_box": None, "tpl_value": None, "tpl_resolved": None,
                                     "tpl_fit": "contain", "tpl_anchor": "center", "tpl_upscale": "warn",
                                     "tpl_lock": False})

    # ---- Scopes: what goes to every template, and what goes to one ---------------------------------

    def template_areas() -> list[str]:
        """The render areas holding fields (templates), in board order."""
        hosts = [n for names in image_fields().values() for n in names]
        hosts += [n for names in text_fields().values() for n in names] + grid_firsts()
        found = {area_of(n) for n in hosts} - {None}
        return [node.name for node in scene.iter_nodes() if node.name in found]

    def title_of(area: str) -> str:
        return str(scene.get_node(area).attrs.get("title", "") or "").strip() or area

    def template_names() -> dict[str, str | None]:
        """{name a template can be called by: its render area}: the area's title, or its node name.
        A title two templates share names neither (None)."""
        names: dict[str, str | None] = {}
        for area in template_areas():
            title = title_of(area)
            names[title] = None if title in names and names[title] != area else area
        for area in template_areas():
            names.setdefault(area, area)
        return names

    def area_kinds(area: str) -> dict[str, str]:
        """{field: kind} of one template."""
        kinds: dict[str, str] = {}
        for field, names in image_fields().items():
            if any(area_of(n) == area for n in names):
                kinds[field] = "image"
        for field, firsts in grid_fields().items():
            if any(area_of(n) == area for n in firsts):
                kinds[field] = "grid"
        for field, names in text_fields().items():
            if any(area_of(n) == area for n in names):
                kinds[field] = "text"
        return kinds

    def split_scopes(data: dict[str, Any]) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
        """Inputs → (what goes to every template, {area: what goes to that one only}). A template is
        named by its render area's title, in a "templates" section or before a dot:
        ``{"templates": {"contact_sheet_v": {"front": ...}}}`` = ``{"contact_sheet_v.front": ...}``."""
        names = template_names()

        def area_called(name: str, where: str) -> str:
            area = names.get(name, "missing")
            if area == "missing":
                known = ", ".join(title_of(a) for a in template_areas()) or "none"
                raise CommandError(f"{where}: no template called {name!r} (this board has: {known})")
            if area is None:
                raise CommandError(f"{where}: two templates are called {name!r}: rename one of the render areas")
            return area

        shared: dict[str, Any] = {}
        own: dict[str, dict[str, Any]] = {}
        for key, value in data.items():
            if key == "templates":
                if not isinstance(value, dict):
                    raise CommandError("templates: expected {\"template name\": {\"Field\": value, ...}}")
                for name, section in value.items():
                    if not isinstance(section, dict):
                        raise CommandError(f"templates.{name}: expected an object")
                    own.setdefault(area_called(str(name), f"templates.{name}"), {}).update(section)
                continue
            prefix = max((n for n in names if key.startswith(n + ".")), key=len, default=None)
            if prefix is not None:
                own.setdefault(area_called(prefix, key), {})[key[len(prefix) + 1:]] = value
            elif "." in key and key not in {f for a in template_areas() for f in area_kinds(a)}:
                area_called(key.split(".", 1)[0], key)  # says which templates there are
            else:
                shared[key] = value
        return shared, own

    def stored(area: str) -> dict[str, dict[str, Any]]:
        """The inputs a template was last filled with: {"shared": ..., "own": ...}. A board filled
        before templates remembered them: read back from what its fields show."""
        kept = scene.get_node(area).attrs.get("tpl_inputs")
        if isinstance(kept, dict):
            return {"shared": dict(kept.get("shared") or {}), "own": dict(kept.get("own") or {})}
        shared: dict[str, Any] = {}
        defaults = scene.get_node(area).attrs.get("tpl_defaults")
        if defaults:
            shared["defaults"] = dict(defaults)
        for field, names in image_fields().items():
            for name in names:
                if area_of(name) == area and scene.get_node(name).attrs.get("tpl_value") is not None:
                    shared[field] = scene.get_node(name).attrs["tpl_value"]
        for field, firsts in grid_fields().items():
            for first in firsts:
                value = scene.get_node(first).attrs["tpl_grid"].get("value")
                if area_of(first) == area and value is not None:
                    shared[field] = value
        for field, names in text_fields().items():
            for name in names:
                value = (scene.get_node(name).attrs.get("tpl_values") or {}).get(field)
                if area_of(name) == area and value is not None:
                    shared[field] = value
        return {"shared": shared, "own": {}}

    def rename_stored(area: str | None, old: str, new: str) -> None:
        """A renamed field keeps what it was filled with (in the inputs its template remembers)."""
        if area is None or old == new or not isinstance(scene.get_node(area).attrs.get("tpl_inputs"), dict):
            return
        kept = stored(area)
        for scope in ("shared", "own"):
            if old in kept[scope]:
                kept[scope][new] = kept[scope].pop(old)
        ctx.run("set_attr", f"{area}.tpl_inputs", kept)

    def check_value(kind: str, where: str, value: Any, base: Path | None) -> Any:
        """A value checked and made absolute, as it is kept (None: back to the sample)."""
        if value is None:
            return None
        if kind == "grid":
            items, defaults = grid_items(where, value, base)
            stored_items = [dict(item["entry"], image=item["image"]) if item["entry"] else item["image"]
                            for item in items]
            return {"defaults": defaults, "items": stored_items} if defaults else stored_items
        if kind == "image":
            item = {"image": value} if isinstance(value, str) else value
            if not isinstance(item, dict):
                raise CommandError(f"{where}: expected an image path or {{\"image\": path, ...}}")
            settings = validate_settings(item, where)
            if not isinstance(item.get("image"), str) or not item["image"]:
                raise CommandError(f"{where}.image: expected a file path")
            file = Path(item["image"]).expanduser()
            file = file if file.is_absolute() else (base or session.base_dir()) / file
            image_source(str(file), None)  # it must exist
            return {"image": str(file), **settings}
        if not isinstance(value, (str, int, float)) or isinstance(value, bool):
            raise CommandError(f"{where}: expected text, got {type(value).__name__}")
        return str(value)

    def apply_field(area: str, field: str, kind: str, kept: dict[str, dict[str, Any]],
                    sources: dict[str, Any]) -> None:
        """Show in one template what wins for one field: its own value over the shared one. Image
        settings resolve: slot → shared defaults → shared item → the template's defaults → its item."""
        shared, own = kept["shared"], kept["own"]
        title = title_of(area)
        if field in own:
            value, mine = own[field], True
        else:
            value, mine = shared.get(field), False
        shared_defaults, own_defaults = shared.get("defaults") or {}, own.get("defaults") or {}

        def layers(item: dict[str, Any], grid_defaults: dict[str, Any] | None = None) -> list[tuple[str, Any]]:
            grid = [("grid defaults", grid_defaults)] if grid_defaults else []
            if mine:
                return ([("inputs defaults", shared_defaults), (f"{title} defaults", own_defaults)] + grid
                        + [(title, item)])
            return [("inputs defaults", shared_defaults)] + grid + [("inputs", item),
                                                                    (f"{title} defaults", own_defaults)]

        def source_of(path: str) -> dict[str, Any]:
            if path not in sources:
                sources[path] = image_source(path, None)
            return sources[path]

        if kind == "image":
            for name in image_fields().get(field, []):
                if area_of(name) != area:
                    continue
                if value is None:
                    restore_sample(name)
                else:
                    item = {"image": value} if isinstance(value, str) else dict(value)
                    place_image(name, source_of(item["image"]), layers(validate_settings(item, field)), item)
        elif kind == "grid":
            for first in grid_fields().get(field, []):
                if area_of(first) != area:
                    continue
                if value is None:
                    fill_grid(first, None, {}, layers, None)
                else:
                    items, grid_defaults = grid_items(field, value, None)
                    fill_grid(first, items, grid_defaults, layers, value)
        else:
            for name in dict.fromkeys(text_fields().get(field, [])):
                if area_of(name) != area:
                    continue
                values = dict(scene.get_node(name).attrs.get("tpl_values") or {})
                if value is None:
                    values.pop(field, None)
                else:
                    values[field] = str(value)
                ctx.run("set_attr", f"{name}.tpl_values", values or None)
                write_text(name)

    def fill(data: Any, base_dir: str | None = None, check_only: bool = False) -> list[str]:
        """Fill the board's fields from ``data`` (one sheet). A field name goes to every template
        with that field; ``"<template>.<field>"`` (or a ``"templates": {"<template>": {...}}``
        section) goes to that template only, and always wins over the shared value. Fields left out
        keep what they show; ``null`` puts a field back to its sample (or, in a template, back to
        the shared value). Image values: a path, or {"image": path, "fit", "anchor", "focus",
        "upscale"}; ``defaults`` (shared or per template) set image settings. Relative paths are
        relative to ``base_dir``, else the board's folder. Everything is checked before anything
        changes; returns the fields given (template ones as "<template>.<field>")."""
        if not isinstance(data, dict):
            raise CommandError("Inputs must be an object: {\"Field\": value, ...}")
        data = {k: v for k, v in data.items() if k != FILE_KEY}  # a batch sheet's file name
        base = Path(base_dir) if base_dir else None
        shared_in, own_in = split_scopes(data)
        areas = template_areas()
        kinds = {area: area_kinds(area) for area in areas}
        everywhere: dict[str, set[str]] = {}
        for area_fields in kinds.values():
            for field, kind in area_fields.items():
                everywhere.setdefault(field, set()).add(kind)

        def listing() -> str:
            names = {a: ", ".join(sorted(kinds[a])) or "none" for a in areas}
            if len(set(names.values())) == 1 and len(areas) > 1:  # alike templates: one list
                return f"the templates have: {next(iter(names.values()))}"
            return "; ".join(f"{title_of(a)} has: {names[a]}" for a in areas) or "none"

        # Check every value first: a bad one changes nothing.
        checked_shared: dict[str, Any] = {}
        for key, value in shared_in.items():
            if key == "defaults":
                checked_shared[key] = validate_settings(value or {}, "defaults")
                continue
            if key not in everywhere:
                raise CommandError(f"Unknown field {key!r} ({listing()})")
            if len(everywhere[key]) > 1:
                raise CommandError(f"{key!r} is a different kind of field in different templates: "
                                   "fill it per template (\"<template>.{key}\")")
            checked_shared[key] = check_value(next(iter(everywhere[key])), key, value, base)
        checked_own: dict[str, dict[str, Any]] = {}
        for area, section in own_in.items():
            title = title_of(area)
            mine: dict[str, Any] = {}
            for key, value in section.items():
                where = f"{title}.{key}"
                if key == "defaults":
                    mine[key] = validate_settings(value or {}, where)
                elif key not in kinds[area]:
                    raise CommandError(f"{where}: {title} has no field {key!r} "
                                       f"(it has: {', '.join(sorted(kinds[area])) or 'none'})")
                else:
                    mine[key] = check_value(kinds[area][key], where, value, base)
            checked_own[area] = mine
        given = list(checked_shared) + [f"{title_of(a)}.{k}" for a, sec in checked_own.items() for k in sec]
        if check_only:
            return given
        follow_moves()
        sources: dict[str, Any] = {}
        for area in areas:
            kept = stored(area)
            mentioned: set[str] = set()
            for scope, incoming in (("shared", checked_shared), ("own", checked_own.get(area, {}))):
                for key, value in incoming.items():
                    if key != "defaults" and key not in kinds[area]:
                        continue  # a shared field this template doesn't have
                    if value is None or value == {} and key == "defaults":
                        kept[scope].pop(key, None)
                    else:
                        kept[scope][key] = value
                    mentioned.add(key)
            if not mentioned:
                continue
            ctx.run("set_attrs", area, {"tpl_inputs": kept if kept["shared"] or kept["own"] else None,
                                        "tpl_defaults": None})
            todo = {k for k in mentioned if k != "defaults"}
            if "defaults" in mentioned:  # new defaults change every image and grid
                todo |= {f for f, kind in kinds[area].items() if kind != "text"}
            for field in [f for f in kinds[area] if f in todo]:
                apply_field(area, field, kinds[area][field], kept, sources)
        return given

    def refit(name: str, defaults: dict[str, Any] | None = None) -> None:
        """Place an image field (or a grid) in its template again, after its settings changed."""
        area = area_of(name)
        if area is None:
            return
        attrs = scene.get_node(name).attrs
        grid = attrs.get("tpl_grid")
        if grid:
            # A grid's cells copy its first cell's slot settings.
            for cell in cells_of(name):
                if cell != name and scene.get_node(cell).node_type == IMAGE:
                    ctx.run("set_attrs", cell, {k: attrs[k] for k in ("tpl_fit", "tpl_anchor", "tpl_upscale",
                                                                       "tpl_lock") if k in attrs})
            field, kind = grid["name"], "grid"
        else:
            field, kind = str(attrs.get("tpl_field", "") or ""), "image"
        if field:
            apply_field(area, field, kind, stored(area), {})

    def write_text(name: str) -> None:
        attrs = scene.get_node(name).attrs
        values = {**(attrs.get("tpl_samples") or {}), **(attrs.get("tpl_values") or {})}
        text = substitute(str(attrs.get("tpl_text", "")), values)
        runs = attrs.get("tpl_runs")
        new_runs = [{**run, "text": substitute(str(run.get("text", "")), values)} for run in runs] if runs else None
        if new_runs is not None and "".join(r["text"] for r in new_runs) != text:
            new_runs = None
        ctx.run("set_attrs", name, {"text": text, "runs": new_runs})

    def fill_file(path: str) -> list[str]:
        """Fill the board from a JSON file (relative image paths are relative to it), or from a
        template render (PNG) with the inputs it was made with."""
        file = Path(path).expanduser().resolve()
        if file.suffix.lower() == ".png":
            try:
                found = inputs_from_png(file)
            except SheetError as exc:
                raise CommandError(str(exc)) from exc
            if found is None:
                raise CommandError(f"{file.name} is not a template render (it holds no inputs)")
            return fill(found["inputs"], str(file.parent))
        try:
            data = json.loads(file.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise CommandError(f"Can't read {file.name}: {exc}") from exc
        return fill(data, str(file.parent))

    def reset() -> list[str]:
        """Put every field of every template back to its sample, forgetting the inputs."""
        follow_moves()
        reset_fields = []
        for area in template_areas():
            empty = {"shared": {}, "own": {}}
            ctx.run("set_attrs", area, {"tpl_inputs": None, "tpl_defaults": None})
            for field, kind in area_kinds(area).items():
                apply_field(area, field, kind, empty, {})
                reset_fields.append(field)
        return list(dict.fromkeys(reset_fields))

    def inputs() -> dict[str, Any]:
        """What the templates were filled with, as inputs data (the form's Save Inputs): shared
        values, and a "templates" section with what each template has of its own. Fields still
        showing their sample are left out."""
        out: dict[str, Any] = {}
        own: dict[str, Any] = {}
        for area in template_areas():
            kept = stored(area)
            for key, value in kept["shared"].items():
                out.setdefault(key, value)
            if kept["own"]:
                own[title_of(area)] = kept["own"]

        def plain_value(value: Any) -> Any:
            if isinstance(value, dict) and set(value) == {"image"}:
                return value["image"]
            return value

        out = {k: plain_value(v) for k, v in out.items()}
        if own:
            out["templates"] = {t: {k: plain_value(v) for k, v in section.items()} for t, section in own.items()}
        return out

    def save_inputs(path: str) -> str:
        """Write the fields' current values to a JSON file (paths stay absolute)."""
        Path(path).write_text(json.dumps(inputs(), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        return str(path)

    # ---- Making a template ---------------------------------------------------------------------------

    def slot_box(name: str) -> list[float]:
        """Where an image shows, in its parent's space: its slot."""
        bounds = session.local_bounds(name)
        if bounds is None:
            raise CommandError(f"'{name}' has no size yet (is its file missing?)")
        matrix = xform.local_matrix(scene.get_node(name).attrs)
        x, y, w, h = matrix.map_rect(bounds)
        return [round(x, 3), round(y, 3), round(w, 3), round(h, 3)]

    def make_image_field(name: str, field: str, fit: str | None = None,
                         settings: dict[str, Any] | None = None) -> None:
        node = scene.get_node(name)
        if node.node_type != IMAGE:
            raise CommandError(f"'{name}' is not an image")
        attrs = node.attrs
        if attrs.get("tpl_grid") or attrs.get("tpl_cell"):
            ctx.run("set_attrs", name, {"tpl_grid": None, "tpl_cell": ""})
        if attrs.get("tpl_field") and attrs.get("tpl_box") and attrs.get("tpl_sample") is not None:
            # Already a field (editing the template): its slot, sample and current image stay.
            rename_stored(area_of(name), str(attrs["tpl_field"]), field)
            values = {"tpl_field": field, **slot_values(settings or ({"fit": fit} if fit else {}))}
            changed = any(attrs.get(k) != v for k, v in values.items() if k != "tpl_field")
            ctx.run("set_attrs", name, values)
            if changed:
                refit(name)
            return
        guessed = "cover" if attrs.get("crop") is not None else "contain"
        fit = (settings or {}).get("fit") or fit
        ctx.run("set_attrs", name, {**slot_values(settings or {}),
            "tpl_field": field, "tpl_fit": fit or attrs.get("tpl_fit") or guessed, "tpl_box": slot_box(name),
            "tpl_sample": {"asset": attrs.get("asset", ""), "path": attrs.get("path", ""), "crop": attrs.get("crop"),
                           "translate": attrs.get("translate", [0.0, 0.0]), "scale": attrs.get("scale", [1.0, 1.0]),
                           "rotate": attrs.get("rotate", 0.0), "pivot": attrs.get("pivot", [0.0, 0.0])},
            "tpl_value": None, "tpl_resolved": None,
            "tpl_view": {k: v for k, v in view_of(name).items() if v != VIEW_DEFAULTS[k]}})

    def slot_values(settings: dict[str, Any]) -> dict[str, Any]:
        """Slot settings as the attributes that hold them (only those given)."""
        checked = validate_settings({k: v for k, v in settings.items() if k in ("fit", "anchor", "upscale")}, "slot")
        values = {f"tpl_{k}": v for k, v in checked.items()}
        if "lock" in settings:
            values["tpl_lock"] = bool(settings["lock"])
        return values

    def make_text_fields(name: str, template_text: str, samples: dict[str, str],
                         runs: list[dict[str, Any]] | None = None) -> None:
        node = scene.get_node(name)
        if node.node_type != TEXT:
            raise CommandError(f"'{name}' is not a text")
        missing = [t for t in tokens(template_text) if t not in samples]
        if missing:
            raise CommandError(f"No sample text for field {missing[0]!r}")
        if not tokens(template_text):
            clear_fields([name])
            return
        kept = {k: v for k, v in (node.attrs.get("tpl_values") or {}).items() if k in tokens(template_text)}
        ctx.run("set_attrs", name, {"tpl_text": template_text, "tpl_runs": runs,
                                    "tpl_samples": {k: str(v) for k, v in samples.items()}, "tpl_values": kept or None})
        write_text(name)

    def repair(area: str) -> list[str]:
        """Tidy what copying and older versions can leave behind in an area: grid data on images that
        aren't their grid's first cell, cells of a grid that's gone. Returns the items changed."""
        fixed = []
        firsts = set(grid_firsts())
        names = set(grid_fields())
        for name in scene.descendants(area):
            node = scene.get_node(name)
            attrs = node.attrs
            grid = attrs.get("tpl_grid")
            if grid and name not in firsts:
                values: dict[str, Any] = {"tpl_grid": None}
                if not attrs.get("tpl_field"):
                    values["tpl_box"] = None
                ctx.run("set_attrs", name, values)
                fixed.append(name)
            cell = attrs.get("tpl_cell")
            if cell and cell not in names:
                ctx.run("set_attr", f"{name}.tpl_cell", "")
                fixed.append(name)
        return fixed

    ctx.command("repair", lambda area: repair(scene.resolve(area)), label="Repair template")

    def check_name(field: str) -> str:
        field = str(field).strip()
        if not field or field in ("defaults", "templates", FILE_KEY) or any(c in field for c in "{}."):
            raise CommandError(f"{field!r} can't be a field name"
                               + (" (a dot names a template: contact_sheet_v.front)" if "." in field else ""))
        return field

    def make(area: str, image_fields_spec: Any = None, text_fields_spec: Any = None,
             grids_spec: Any = None) -> list[str]:
        """Make a render area a template.

        ``image_fields_spec``: {image node: field name} (an empty name: not a field).
        ``text_fields_spec``: {text node: {"text": "Shot {{Shot}} by {{Artist}}", "samples": {...},
        "runs": optional runs with the tokens in them}}, or {text node: "Field"} for the whole text.
        ``grids_spec``: {grid name: {"nodes": [images], "captions": [the text under each, or None]}}:
        the first image (with its caption) is the cell repeated for every image the grid is given.
        Images and texts of the area left out stop being fields. One undo step; returns the fields."""
        area = scene.resolve(area)
        if scene.get_node(area).node_type != RENDER_AREA:
            raise CommandError("Make Template works on a render area")
        repair(area)
        follow_moves()
        members = scene.descendants(area)
        fields_before = {n for names in image_fields().values() for n in names}
        images: dict[str, str] = {}
        image_settings: dict[str, dict[str, Any]] = {}
        for key, value in (image_fields_spec or {}).items():
            name = scene.resolve(key)
            if isinstance(value, dict):
                images[name] = str(value.get("field", "") or "")
                image_settings[name] = {k: value[k] for k in ("fit", "anchor", "upscale", "lock") if k in value}
            else:
                images[name] = str(value or "")
        grids: dict[str, dict[str, Any]] = {}
        for key, value in (grids_spec or {}).items():
            spec = {"settings": {k: value[k] for k in ("fit", "anchor", "upscale", "lock") if k in value}}
            if value.get("first"):  # an existing grid, kept as it is (its name and settings can change)
                first = scene.resolve(value["first"])
                if not (scene.get_node(first).attrs.get("tpl_grid")):
                    raise CommandError(f"'{first}' is not a grid")
                spec.update(first=first, nodes=cells_of(first), captions=[])
            else:
                spec.update(first=None, nodes=[scene.resolve(n) for n in value.get("nodes", [])],
                            captions=[scene.resolve(c) if c else None for c in value.get("captions", [])])
            grids[str(key)] = spec
        texts = {scene.resolve(k): v for k, v in (text_fields_spec or {}).items()}
        for name in list(images) + list(texts):
            if name not in members:
                raise CommandError(f"'{name}' is not in {area}")
        kinds: dict[str, str] = {}
        in_grids: set[str] = set()
        for grid, spec in grids.items():
            if kinds.setdefault(check_name(grid), "grid") != "grid":
                raise CommandError(f"{grid!r} is used twice: give each field its own name")
            for name in spec["nodes"] + [c for c in spec["captions"] if c]:
                if name not in members:
                    raise CommandError(f"'{name}' is not in {area}")
                in_grids.add(name)
        for name, field in images.items():
            if field and name not in in_grids:
                if kinds.setdefault(check_name(field), "image") == "grid":
                    raise CommandError(f"{field!r} is both a grid and an image field: give them different names")
        for name, spec in texts.items():
            names = [spec] if isinstance(spec, str) else tokens(str(spec.get("text", "")))
            for field in names:
                if field and kinds.setdefault(check_name(field), "text") != "text":
                    raise CommandError(f"{field!r} is both an image and a text field: give them different names")
        # Existing grids: kept ones stay as they are; the others stop being grids (their cells stay).
        kept = {spec["first"] for spec in grids.values() if spec["first"]}
        for first in [f for f in grid_firsts() if f in members and f not in kept]:
            clear_grid(first)
        for name in members:
            node = scene.get_node(name)
            if name in in_grids:
                continue
            if node.node_type == IMAGE and node.attrs.get("tpl_field") and not images.get(name):
                clear_fields([name])
            if node.node_type == TEXT and node.attrs.get("tpl_text") and name not in texts:
                clear_fields([name])
        for name, field in images.items():
            if field and name not in in_grids:
                make_image_field(name, check_name(field), settings=image_settings.get(name))
        for grid, spec in grids.items():
            if spec["first"]:
                old = scene.get_node(spec["first"]).attrs["tpl_grid"]["name"]
                if old != grid:
                    rename_field(old, grid)
            first = spec["first"] or make_grid(grid, spec["nodes"], spec["captions"])
            if spec["settings"]:
                values = slot_values(spec["settings"])
                if any(scene.get_node(first).attrs.get(k) != v for k, v in values.items()):
                    ctx.run("set_attrs", first, values)
                    refit(first)
        for name, spec in texts.items():
            if name in in_grids:
                continue
            if isinstance(spec, str):
                if spec:
                    attrs = scene.get_node(name).attrs
                    current = str(attrs.get("text", ""))
                    was = tokens(str(attrs.get("tpl_text", "")))
                    if len(was) == 1 and str(attrs.get("tpl_text", "")).strip() == "{{" + was[0] + "}}":
                        # Already a whole-text field: its sample stays, and so do its words (renamed).
                        current = str((attrs.get("tpl_samples") or {}).get(was[0], current))
                        value = (attrs.get("tpl_values") or {}).get(was[0])
                        if was[0] != spec.strip():
                            rename_stored(area_of(name), was[0], spec.strip())
                            if value is not None:
                                ctx.run("set_attr", f"{name}.tpl_values", {spec.strip(): value})
                    make_text_fields(name, "{{" + check_name(spec) + "}}", {spec.strip(): current})
            else:
                make_text_fields(name, str(spec.get("text", "")), dict(spec.get("samples") or {}), spec.get("runs"))
        unlink_other_fields(area, fields_before)
        return sorted(kinds)

    def detach(nodes: Any) -> list[str]:
        """Make only these nodes plain again, whatever they were in a template (a grid they were a
        cell of stays as it is). They keep what they show. Returns the nodes changed."""
        changed = []
        for name in [scene.resolve(n) for n in ([nodes] if isinstance(nodes, str) else nodes)]:
            attrs = scene.get_node(name).attrs
            values = {attr.name: attr.default for attr in ATTRS if attr.name in attrs}
            if values:
                ctx.run("set_attrs", name, values)
                changed.append(name)
        return changed

    def clear_fields(nodes: Any = None) -> list[str]:
        """Stop nodes (default: the selection) being fields; they keep what they show."""
        names = session.selection.names if nodes is None else [scene.resolve(n) for n in
                                                               ([nodes] if isinstance(nodes, str) else nodes)]
        cleared = []
        for first in grid_firsts():
            if set(names) & set(cells_of(first)):
                clear_grid(first)
                cleared.append(first)
        for name in names:
            attrs = scene.get_node(name).attrs
            if attrs.get("tpl_field") or attrs.get("tpl_text"):
                ctx.run("set_attrs", name, {key: None for key in (
                    "tpl_box", "tpl_sample", "tpl_value", "tpl_resolved", "tpl_runs", "tpl_samples", "tpl_values")})
                ctx.run("set_attrs", name, {"tpl_field": "", "tpl_text": "", "tpl_fit": "contain",
                                            "tpl_anchor": "center", "tpl_upscale": "warn", "tpl_lock": False})
                cleared.append(name)
        return cleared

    def clear_template(areas: Any = None) -> list[str]:
        """Make render areas (default: the selected ones, or the one a selected item sits in) plain
        render areas again: every field, grid and remembered input goes; images and texts keep what
        they show now. Returns the areas that were templates."""
        if areas is None:
            picked = []
            for name in session.selection.names:
                area = next((a for a in [name, *scene.ancestors(name)]
                             if scene.has(a) and scene.get_node(a).node_type == RENDER_AREA), None)
                if area is not None and area not in picked:
                    picked.append(area)
        else:
            picked = [scene.resolve(a) for a in ([areas] if isinstance(areas, str) else areas)]
        for area in picked:
            if scene.get_node(area).node_type != RENDER_AREA:
                raise CommandError(f"{area!r} is not a render area")
        if not picked:
            raise CommandError("Select a render area")
        cleared = []
        for area in picked:
            members = scene.descendants(area)
            was = clear_fields(members)
            for name in members:
                attrs = scene.get_node(name).attrs
                stale = {k: None for k in ("tpl_view", "tpl_box", "tpl_sample", "tpl_value", "tpl_resolved",
                                           "tpl_grid") if attrs.get(k) is not None}
                if attrs.get("tpl_cell"):
                    stale["tpl_cell"] = ""
                if stale:
                    ctx.run("set_attrs", name, stale)
                    was = was or [name]
            area_attrs = scene.get_node(area).attrs
            if area_attrs.get("tpl_inputs") is not None or area_attrs.get("tpl_defaults") is not None:
                ctx.run("set_attrs", area, {"tpl_inputs": None, "tpl_defaults": None})
                was = was or [area]
            if was:
                cleared.append(area)
        return cleared

    def set_slot(nodes: Any = None, fit: str | None = None, anchor: str | None = None,
                 upscale: str | None = None, lock: bool | None = None) -> list[str]:
        """Change image fields' slot settings (default: the selected ones) and place them again."""
        names = session.selection.names if nodes is None else [scene.resolve(n) for n in
                                                               ([nodes] if isinstance(nodes, str) else nodes)]
        firsts = {cell: first for first in grid_firsts() for cell in cells_of(first)}
        names = list(dict.fromkeys(firsts.get(n, n) for n in names))  # a grid cell: its grid
        names = [n for n in names if scene.get_node(n).attrs.get("tpl_field") or scene.get_node(n).attrs.get("tpl_grid")]
        if not names:
            raise CommandError("Select an image field or a grid")
        checked = validate_settings({k: v for k, v in (("fit", fit), ("anchor", anchor), ("upscale", upscale))
                                     if v is not None}, "slot")
        for name in names:
            values = {f"tpl_{k}": v for k, v in checked.items()}
            if lock is not None:
                values["tpl_lock"] = bool(lock)
            ctx.run("set_attrs", name, values)
            refit(name)
        return names

    def rename_field(old: str, new: str) -> list[str]:
        """Rename a field everywhere it is used; returns the nodes changed."""
        new = check_name(new)
        if new == old:
            return []
        if new in image_fields() or new in text_fields() or new in grid_fields():
            raise CommandError(f"There is already a field {new!r}")
        for area in template_areas():
            rename_stored(area, old, new)
        changed = []
        for first in grid_fields().get(old, []):
            for cell in cells_of(first):
                ctx.run("set_attr", f"{cell}.tpl_cell", new)
                changed.append(cell)
            ctx.run("set_attr", f"{first}.tpl_grid", {**scene.get_node(first).attrs["tpl_grid"], "name": new})
        for name in image_fields().get(old, []):
            ctx.run("set_attr", f"{name}.tpl_field", new)
            changed.append(name)
        for name in dict.fromkeys(text_fields().get(old, [])):
            attrs = scene.get_node(name).attrs
            pattern = re.compile(r"\{\{\s*" + re.escape(old) + r"\s*\}\}")
            runs = attrs.get("tpl_runs")
            ctx.run("set_attrs", name, {
                "tpl_text": pattern.sub("{{" + new + "}}", str(attrs.get("tpl_text", ""))),
                "tpl_runs": [{**r, "text": pattern.sub("{{" + new + "}}", str(r.get("text", "")))} for r in runs]
                if runs else None,
                "tpl_samples": {(new if k == old else k): v for k, v in (attrs.get("tpl_samples") or {}).items()},
                "tpl_values": {(new if k == old else k): v for k, v in (attrs.get("tpl_values") or {}).items()} or None,
            })
            changed.append(name)
        if not changed:
            raise CommandError(f"No field {old!r}")
        return changed

    def instantiate(path: str) -> list[str]:
        """Add a template file's contents to this board, with linked files made absolute (so they
        still resolve from an unsaved board). Returns the new root nodes."""
        folder = Path(path).resolve().parent
        roots = ctx.run("import_scene", str(path))
        for root in roots:
            for name in [root, *scene.descendants(root)]:
                attrs = scene.get_node(name).attrs
                linked = str(attrs.get("path", "") or "")
                if linked and not Path(linked).is_absolute():
                    ctx.run("set_attr", f"{name}.path", (folder / linked).as_posix())
                sample = attrs.get("tpl_sample")
                if sample and sample.get("path") and not Path(sample["path"]).is_absolute():
                    ctx.run("set_attr", f"{name}.tpl_sample", {**sample, "path": (folder / sample["path"]).as_posix()})
        return roots

    # ---- Batches ------------------------------------------------------------------------------------

    def field_kinds() -> list[dict[str, Any]]:
        return [{"name": f["name"], "kind": f["kind"]} for f in fields()]

    def read_sheets(path: str) -> list[dict[str, Any]]:
        """Sheets from a JSON, CSV or TSV file (image paths made absolute)."""
        try:
            return sheets_from_file(path, field_kinds())
        except SheetError as exc:
            raise CommandError(str(exc)) from exc

    def folder_sheets(path: str) -> list[dict[str, Any]]:
        """A sheet per subfolder of ``path``, images matched to fields by their names."""
        try:
            return sheets_from_folder(path, field_kinds())
        except SheetError as exc:
            raise CommandError(str(exc)) from exc

    def check_sheets(sheets: Any, base_dir: str | None = None) -> list[str | None]:
        """What's wrong with each sheet (None: nothing). Changes nothing."""
        try:
            sheets = sheets_from_data(sheets)
        except SheetError as exc:
            raise CommandError(str(exc)) from exc
        problems: list[str | None] = []
        for sheet in sheets:
            try:
                fill(sheet, base_dir, check_only=True)
                problems.append(None)
            except CommandError as exc:
                problems.append(str(exc))
        return problems

    def save_sheets(sheets: Any, path: str) -> str:
        """Write sheets to a JSON file (``{"sheets": [...]}``)."""
        try:
            sheets = sheets_from_data(sheets)
        except SheetError as exc:
            raise CommandError(str(exc)) from exc
        Path(path).write_text(json.dumps({"sheets": sheets}, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        return str(path)

    ctx.command("read_sheets", read_sheets, undoable=False)
    ctx.command("folder_sheets", folder_sheets, undoable=False)
    ctx.command("check_sheets", check_sheets, undoable=False)
    ctx.command("save_sheets", save_sheets, undoable=False)
    ctx.command("fields", fields, undoable=False)
    ctx.command("fill", fill, label="Fill template")
    ctx.command("fill_file", fill_file, label="Fill template from file")
    ctx.command("reset", reset, label="Reset template to samples")
    ctx.command("inputs", inputs, undoable=False)
    ctx.command("save_inputs", save_inputs, undoable=False)
    ctx.command("make", make, label="Make template")
    def set_text_fields(node: str, text: str, samples: dict[str, str], runs: Any = None) -> list[str]:
        """Change which words of one text are fields: ``text`` with {{Field}} tokens, ``samples`` the
        words they stand for. Returns the text's fields."""
        name = scene.resolve(node)
        for field in tokens(text):
            check_name(field)
            if field in image_fields() or field in grid_fields():
                raise CommandError(f"{field!r} is already an image field: give it another name")
        make_text_fields(name, text, dict(samples or {}), runs)
        return tokens(text)

    def save_baked(area: str, path: str) -> str:
        """Write one render area, as it is filled now, to a .pxref board of its own: its images
        embedded and every field, slot and grid made plain, so it no longer is a template. The board
        here is not changed. Returns the path."""
        from pixelref.core.scene_file import SceneParser
        from pixelref.core.scene_merge import extract_subset

        name = scene.resolve(area)
        if scene.get_node(name).node_type != RENDER_AREA:
            raise CommandError(f"{area!r} is not a render area")
        subset, warnings = extract_subset(scene, [name], session.resolve_path)
        if warnings:
            raise CommandError(f"Could not bake {Path(path).name}: {warnings[0]}")
        strip_template(subset)
        target = Path(path)
        try:
            SceneParser.write_text(target, SceneParser().dumps(subset))
        except OSError as exc:
            raise CommandError(f"Could not write {target}: {exc}") from exc
        return str(target)

    ctx.command("set_text_fields", set_text_fields, label="Change text fields")
    ctx.command("clear_fields", clear_fields, label="Stop being a field")
    ctx.command("detach", detach, label="Detach from template")
    ctx.command("clear", clear_template, label="Clear template")
    ctx.command("set_slot", set_slot, label="Change slot")
    ctx.command("rename_field", rename_field, label="Rename field")
    ctx.command("instantiate", instantiate, label="New from template")
    ctx.command("save_baked", save_baked, undoable=False)


def activate_ui(ui: Any) -> None:
    from .ui import activate_templates_ui

    activate_templates_ui(ui)
