"""Plugs: the connectable values of a node, how to address them and how values convert.

A plug **path** names a value of a node:

* an attribute: ``opacity``, ``translate``, ``world_bounds``;
* a component of a vector attribute: ``translate.x``, ``color.r``, ``world_bounds.w``
  (``float2``: x y, ``color``: r g b, ``color4``: r g b a, ``rect``: x y w h);
* a sub-value a facet resolves: ``effects/fx_3k9a1c2e/radius`` (see ``HoodFacet``);
* ``self``: the node itself, as a reference (connecting it to a ``node_ref`` input sets that
  reference once; it is not a live connection).

``split(path)`` gives the attribute key and the rest. Everything here is headless.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any, Callable

from pixelref.plugin_api import Attr, SceneError, fast_copy
from pixelref.plugin_api.contracts import PlugSpec

SELF = "self"
COMPONENTS: dict[str, tuple[str, ...]] = {
    "float2": ("x", "y"),
    "color": ("r", "g", "b"),
    "color4": ("r", "g", "b", "a"),
    "rect": ("x", "y", "w", "h"),
}
NUMBER = frozenset({"int", "float", "bool", "flag"})
TEXT = frozenset({"string", "text", "path", "enum", "asset"})
# Attribute types never offered as plugs by default (opaque data: an effect stack, text runs…).
OPAQUE = frozenset({"any"})

# Plug "family" for colouring and shaping ports in the editor.
FAMILY = {
    "int": "number", "float": "number", "bool": "number", "flag": "number",
    "float2": "vector", "rect": "vector", "points": "vector",
    "color": "color", "color4": "color",
    "string": "text", "text": "text", "path": "text", "enum": "text", "asset": "text", "string_list": "text",
    "node_ref": "ref", "node_refs": "ref", "message": "ref",
    "any": "any",
}


def split(path: str) -> tuple[str, tuple[str, ...]]:
    """``"translate.x"`` -> ("translate", ("x",)); ``"effects/fx1/radius"`` -> ("effects", ("fx1", "radius"))."""
    if "/" in path:
        key, *rest = path.split("/")
        return key, tuple(rest)
    if "." in path:
        key, comp = path.split(".", 1)
        return key, (comp,)
    return path, ()


def component_attr(spec: Attr, comp: str) -> Attr:
    """The spec of one component of a vector attribute."""
    if spec.type in ("color", "color4"):
        return Attr(f"{spec.name}.{comp}", "int", 255 if comp == "a" else 0, minimum=0, maximum=255,
                    group=spec.group, label=f"{spec.nice_name} {comp.upper()}")
    names = COMPONENTS[spec.type]
    default = spec.default[names.index(comp)] if isinstance(spec.default, (list, tuple)) and spec.default else 0.0
    return Attr(f"{spec.name}.{comp}", "float", float(default or 0.0), group=spec.group,
                label=f"{spec.nice_name} {comp.upper()}", computed=spec.computed, readonly=spec.readonly)


def direction_of(spec: Attr) -> str:
    override = spec.extra.get("plug") if spec.extra else None
    if override in ("in", "out", "both", "none"):
        return override
    if spec.computed or spec.readonly:
        return "out"
    return "both"


# ---- Live plugs (values outside the document) -----------------------------------------------------


class LivePlug:
    """A plug whose value lives outside the document, such as a sequence's current frame (the app's
    playback state). ``applies(name)`` says which nodes have it; ``read(name)`` / ``write(name,
    value)`` get and set it. Writes are never undo steps. The owner calls ``hood.evaluator.mark``
    when the value changes."""

    def __init__(self, spec: PlugSpec, applies: Callable[[str], bool], read: Callable[[str], Any],
                 write: Callable[[str, Any], None]) -> None:
        self.spec = spec
        self.applies = applies
        self.read = read
        self.write = write


def live_plugs(session: Any) -> dict[str, LivePlug]:
    hood = session.services.get("hood")
    return getattr(hood, "live_plugs", {}) if hood is not None else {}


def live_plug(session: Any, name: str, path: str) -> LivePlug | None:
    live = live_plugs(session).get(path)
    if live is not None and live.applies(name):
        return live
    return None


# ---- Facets (sub-values of an attribute) -------------------------------------------------------


def facets(session: Any) -> list[Any]:
    return sorted(session.extensions.contributions("hood.facets"), key=lambda f: getattr(f, "order", 50.0))


def facet_for_key(session: Any, key: str) -> Any:
    for facet in facets(session):
        if facet.attr_key == key:
            return facet
    return None


# ---- Enumerating a node's plugs --------------------------------------------------------------


def node_specs(session: Any, name: str) -> dict[str, Attr]:
    """Every attribute spec of a node: its type's (inherited, extensions) and its dynamic ones."""
    scene = session.scene
    node = scene.get_node(name)
    specs: dict[str, Attr] = dict(session.types.attrs(node.node_type)) if node.node_type in session.types else {}
    for key, spec in node.dynamic.items():
        specs.setdefault(key, spec)
    return specs


def plugs(session: Any, name: str, components: bool = True) -> list[PlugSpec]:
    """The plugs a node offers, in attribute order, components after their attribute.

    Hidden and opaque (``any``) attributes are left out unless they say otherwise
    (``Attr.extra["plug"]``). The ``self`` plug comes first."""
    out = [PlugSpec(SELF, Attr(SELF, "node_ref", "", label="Self", doc="The node itself, as a reference"),
                    direction="out", group="")]
    for key, spec in node_specs(session, name).items():
        explicit = spec.extra.get("plug") if spec.extra else None
        if explicit == "none":
            continue
        if explicit is None and spec.type in OPAQUE:
            continue
        if explicit is None and spec.hidden and spec.type not in ("node_ref", "node_refs"):
            continue  # hidden references (a link's ends) still take reference wires
        direction = direction_of(spec)
        out.append(PlugSpec(key, spec, direction=direction, group=spec.group))
        if components and spec.type in COMPONENTS:
            for comp in COMPONENTS[spec.type]:
                out.append(PlugSpec(f"{key}.{comp}", component_attr(spec, comp), direction=direction,
                                    group=spec.group, label=comp.upper()))
    for live in live_plugs(session).values():
        if live.applies(name):
            out.append(live.spec)
    return out


def plug_spec(session: Any, name: str, path: str) -> PlugSpec:
    """The plug at ``path`` of a node (facet sub-values included), or SceneError."""
    if path == SELF:
        return plugs(session, name, components=False)[0]
    live = live_plug(session, name, path)
    if live is not None:
        return live.spec
    key, sub = split(path)
    specs = node_specs(session, name)
    spec = specs.get(key)
    if spec is None:
        raise SceneError(f"'{name}' has no plug '{path}'")
    if not sub:
        return PlugSpec(key, spec, direction=direction_of(spec), group=spec.group)
    if spec.type in COMPONENTS and "/" not in path:
        comp = sub[0]
        if comp not in COMPONENTS[spec.type]:
            raise SceneError(f"'{name}.{key}' has no component '{comp}' ({', '.join(COMPONENTS[spec.type])})")
        return PlugSpec(path, component_attr(spec, comp), direction=direction_of(spec), group=spec.group,
                        label=comp.upper())
    facet = facet_for_key(session, key)
    if facet is None:
        raise SceneError(f"'{name}' has no plug '{path}'")
    for fnode in facet.nodes(session, name):
        for plug in fnode.plugs:
            if plug.path == path:
                return plug
    raise SceneError(f"'{name}' has no plug '{path}'")


# ---- Reading and writing -----------------------------------------------------------------------


def whole_value(session: Any, name: str, key: str) -> Any:
    """An attribute's current value (computed, stored, or its default when unset)."""
    scene = session.scene
    node = scene.get_node(name)
    spec = scene.attr_spec(node, key)
    if spec is not None and spec.computed:
        return session.compute(name, key)
    if key in node.attrs:
        return fast_copy(node.attrs[key])
    if spec is not None:
        return spec.default_value()
    raise SceneError(f"'{name}' has no attribute '{key}'")


def extract(session: Any, name: str, key: str, sub: tuple[str, ...], value: Any, spec: Attr | None) -> Any:
    """The part ``sub`` of an attribute's whole ``value``."""
    if not sub:
        return value
    if spec is not None and spec.type in COMPONENTS and len(sub) == 1:
        if value is None:
            return None
        index = COMPONENTS[spec.type].index(sub[0])
        if index >= len(value):
            return 255 if sub[0] == "a" else 0
        return value[index]
    facet = facet_for_key(session, key)
    if facet is None or facet.read is None:
        raise SceneError(f"Can't read '{name}.{key}/{'/'.join(sub)}'")
    return facet.read(session, name, value, sub)


def inject(session: Any, name: str, key: str, sub: tuple[str, ...], whole: Any, part: Any, spec: Attr | None) -> Any:
    """``whole`` with its part ``sub`` replaced by ``part`` (a new value; ``whole`` is not changed)."""
    if not sub:
        return part
    if spec is not None and spec.type in COMPONENTS and len(sub) == 1:
        names = COMPONENTS[spec.type]
        base = list(whole) if isinstance(whole, (list, tuple)) else list(spec.default_value() or [0] * len(names))
        while len(base) < len(names):
            base.append(255 if names[len(base)] == "a" else 0)
        base[names.index(sub[0])] = part
        return base
    facet = facet_for_key(session, key)
    if facet is None or facet.write is None:
        raise SceneError(f"Can't write '{name}.{key}/{'/'.join(sub)}'")
    return facet.write(session, name, fast_copy(whole), sub, part)


def read(session: Any, name: str, path: str) -> Any:
    """The value of a plug."""
    if path == SELF:
        return session.scene.get_node(name).id
    live = live_plug(session, name, path)
    if live is not None:
        return live.read(name)
    key, sub = split(path)
    node = session.scene.get_node(name)
    spec = session.scene.attr_spec(node, key)
    return extract(session, name, key, sub, whole_value(session, name, key), spec)


# ---- Compatibility and conversion ----------------------------------------------------------------


def _to_number(value: Any) -> float:
    if isinstance(value, bool):
        return 1.0 if value else 0.0
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            return 0.0
    if isinstance(value, (list, tuple)) and value:
        return _to_number(value[0])
    return 0.0


def converter(source: Attr, target: Attr) -> tuple[Callable[[Any], Any] | None, str]:
    """How a value of ``source``'s type becomes one for ``target``: (fn, label), or (None, reason)."""
    s, t = source.type, target.type
    if t in ("node_ref", "node_refs") or s in ("node_ref", "node_refs"):
        if s == "node_ref" and t == "node_ref":
            return (lambda v: v), "reference"
        if s == "node_ref" and t == "node_refs":
            return (lambda v: [v] if v else []), "reference → list"
        if s == "node_refs" and t == "node_refs":
            return (lambda v: list(v or [])), "references"
        return None, f"{s} can't drive {t}"
    if s == t:
        return (lambda v: fast_copy(v)), t
    if s in NUMBER and t in NUMBER:
        if t == "int":
            return (lambda v: int(round(_to_number(v)))), f"{s} → int (rounded)"
        if t in ("bool", "flag"):
            return (lambda v: 1 if _to_number(v) else 0), f"{s} → on/off (non-zero is on)"
        return (lambda v: _to_number(v)), f"{s} → float"
    if {s, t} == {"color", "color4"}:
        if t == "color4":
            return (lambda v: list(v or [0, 0, 0])[:3] + [255]), "colour → colour with alpha"
        return (lambda v: list(v or [0, 0, 0])[:3]), "colour (alpha dropped)"
    if s in NUMBER and t in ("float2", "color", "color4"):
        size = len(COMPONENTS[t])
        if t == "color4":
            return (lambda v: [int(round(_to_number(v)))] * 3 + [255]), "number → grey"
        if t == "color":
            return (lambda v: [int(round(_to_number(v)))] * 3), "number → grey"
        return (lambda v: [_to_number(v)] * size), "number → both components"
    if s in ("float2",) and t == "float2":
        return (lambda v: list(v)), "vector"
    if s == "enum" and t == "int":
        choices = source.choices
        return (lambda v: choices.index(v) if v in choices else 0), "choice → its index"
    if s in NUMBER and t == "enum":
        choices = target.choices
        if not choices:
            return None, "no choices"
        return (lambda v: choices[max(0, min(len(choices) - 1, int(round(_to_number(v)))))]), "index → choice"
    if s in TEXT and t in TEXT:
        if t == "enum":
            return (lambda v: str(v)), "text → choice (must be one of its choices)"
        return (lambda v: "" if v is None else str(v)), f"{s} → text"
    if s in NUMBER and t in ("string", "text"):
        return (lambda v: f"{v:g}" if isinstance(v, float) else str(v)), "number → text"
    if s in TEXT and t in NUMBER:
        return (lambda v: _to_number(v)), "text → number"
    if s == "rect" and t == "float2":
        return (lambda v: list(v[:2]) if v else [0.0, 0.0]), "rect → position"
    return None, f"{s} can't drive {t}"


def compatible(source: Attr, target: Attr) -> bool:
    return converter(source, target)[0] is not None


def validate_for(target: Attr, value: Any) -> Any:
    """``value`` made canonical for ``target`` (clamped to its range), bypassing read-only flags."""
    from pixelref.core.attributes import coerce

    plain = replace(target, readonly=False, computed=False) if (target.readonly or target.computed) else target
    value = coerce(plain, value)
    if plain.validator is not None:
        value = plain.validator(value)
    return value
