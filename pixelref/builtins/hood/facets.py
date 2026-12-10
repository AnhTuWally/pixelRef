"""Facets: parts of a node shown as nodes of their own under the hood.

* **Effects**: each entry of a node's effect stack is a node, chained in stack order into its
  owner. Its plugs are the effect's parameters plus ``enabled`` and ``mix``, addressed
  ``effects/<entry id>/<param>`` so a connection follows the entry when the stack is reordered.
* **Colour**: an image's colour transform (input colour space, LUT, exposure, gamma, channel…) as
  one "Colour" node feeding the image. Its plugs are the image's own attributes.

Other plugins add facets by contributing a ``HoodFacet`` to ``hood.facets``.
"""

from __future__ import annotations

from typing import Any

from pixelref.plugin_api import Attr, SceneError, fast_copy
from pixelref.plugin_api.contracts import FacetNode, HoodFacet, PlugSpec

EFFECTS_KEY = "effects"
COLOUR_ATTRS = ("colorspace", "lut", "lut_mode", "lut_space", "exposure", "gamma", "channel", "exr_layer")


def _effect_types(session: Any) -> dict[str, Any]:
    found: dict[str, Any] = {}
    for effect_type in session.extensions.contributions("effects.types"):
        found.setdefault(effect_type.name, effect_type)
    return found


def _stack(session: Any, name: str) -> list[dict[str, Any]]:
    node = session.scene.nodes.get(name)
    if node is None:
        return []
    value = node.attrs.get(EFFECTS_KEY)
    return list(value) if isinstance(value, list) else []


def effect_nodes(session: Any, name: str) -> list[FacetNode]:
    types = _effect_types(session)
    if not types:
        return []
    out = []
    for index, entry in enumerate(_stack(session, name)):
        effect_id = str(entry.get("id") or "")
        effect_type = types.get(entry.get("type"))
        if not effect_id or effect_type is None:
            continue
        base = f"{EFFECTS_KEY}/{effect_id}"
        plugs = [PlugSpec(f"{base}/enabled", Attr("enabled", "bool", True, label="Enabled"), group="Effect"),
                 PlugSpec(f"{base}/mix", Attr("mix", "float", 1.0, minimum=0.0, maximum=1.0, label="Mix",
                                              step=0.05, display_scale=100.0, unit="%"), group="Effect")]
        for param in effect_type.params:
            plugs.append(PlugSpec(f"{base}/{param.name}", param, group="Parameters"))
        out.append(FacetNode(key=f"fx:{effect_id}", title=effect_type.nice_name, plugs=plugs, kind="effect",
                             icon="effects", chain_into=EFFECTS_KEY, order=float(index)))
    return out


def _entry(value: Any, effect_id: str) -> dict[str, Any]:
    for entry in value or []:
        if isinstance(entry, dict) and entry.get("id") == effect_id:
            return entry
    raise SceneError(f"No effect '{effect_id}' in the stack")


def effect_read(session: Any, name: str, value: Any, sub: tuple[str, ...]) -> Any:
    if len(sub) != 2:
        raise SceneError(f"Bad effect plug '{'/'.join(sub)}'")
    effect_id, field = sub
    entry = _entry(value, effect_id)
    if field == "enabled":
        return bool(entry.get("enabled", 1))
    if field == "mix":
        return float(entry.get("mix", 1.0))
    params = entry.get("params") or {}
    if field in params:
        return fast_copy(params[field])
    effect_type = _effect_types(session).get(entry.get("type"))
    param = effect_type.param(field) if effect_type is not None else None
    if param is None:
        raise SceneError(f"Effect '{entry.get('type')}' has no parameter '{field}'")
    return param.default_value()


def effect_write(session: Any, name: str, value: Any, sub: tuple[str, ...], new: Any) -> Any:
    if len(sub) != 2:
        raise SceneError(f"Bad effect plug '{'/'.join(sub)}'")
    effect_id, field = sub
    stack = fast_copy(list(value or []))
    entry = _entry(stack, effect_id)
    if field == "enabled":
        entry["enabled"] = 1 if new else 0
    elif field == "mix":
        entry["mix"] = float(new)
    else:
        entry.setdefault("params", {})[field] = new
    return stack


def effect_chain(session: Any, name: str, keys: list[str]) -> None:
    """Reorder a node's stack to follow ``keys`` (facet keys ``fx:<id>``)."""
    stack = _stack(session, name)
    order = {key.split(":", 1)[1]: i for i, key in enumerate(keys) if key.startswith("fx:")}
    stack = sorted(stack, key=lambda e: order.get(str(e.get("id")), len(order)))
    session.scene.set_attr(name, EFFECTS_KEY, stack)


def colour_nodes(session: Any, name: str) -> list[FacetNode]:
    scene = session.scene
    node = scene.nodes.get(name)
    if node is None or node.node_type not in session.types:
        return []
    specs = session.types.attrs(node.node_type)
    plugs = [PlugSpec(key, specs[key], group=specs[key].group) for key in COLOUR_ATTRS if key in specs]
    if not plugs:
        return []
    return [FacetNode(key="colour", title="Colour", plugs=plugs, kind="colour", icon="color",
                      chain_into="colour", order=-1.0)]


EFFECTS_FACET = HoodFacet(id="effects", title="Effects", nodes=effect_nodes, attr_key=EFFECTS_KEY,
                          read=effect_read, write=effect_write, chain=effect_chain, order=20.0)
COLOUR_FACET = HoodFacet(id="colour", title="Colour", nodes=colour_nodes, order=10.0)


def facet_plug_paths(session: Any, name: str) -> set[str]:
    """Plain attribute paths shown on a facet node rather than on the node itself."""
    paths: set[str] = set()
    for facet in session.extensions.contributions("hood.facets"):
        if facet.attr_key:
            continue
        for fnode in facet.nodes(session, name):
            paths.update(plug.path for plug in fnode.plugs)
    return paths


def activate_facets(ctx: Any) -> None:
    ctx.contribute("hood.facets", EFFECTS_FACET)
    ctx.contribute("hood.facets", COLOUR_FACET)
