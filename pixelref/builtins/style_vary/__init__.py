"""Vary Style: give items distinct styles that stay readable.

Readability comes first: a colour has to stand out on the canvas background (3:1 for
shapes and strokes), labels on a fill are black or white at 4.5:1 or better, and a fill too
close to the background gets a contrasting border. Within that, new styles are kept apart
from each other and from the other items of the same type, also for colour-blind viewers;
when colours alone can't do it, other attributes (a marker's shape…) are made to differ.

Which attributes a type may vary comes from the :class:`StyleProfile` its plugin contributes
to ``style.profiles``; a colourable type without one varies its colour attribute.
"""

from __future__ import annotations

import itertools
import random
from typing import Any

from pixelref.plugin_api import CommandError, StyleProfile

from . import palette

POINT = "style.profiles"
DEFAULT_BACKGROUND = [23, 25, 29]


def _is_color(value: Any) -> bool:
    return isinstance(value, (list, tuple)) and len(value) >= 3 and all(isinstance(v, (int, float)) for v in value[:3])


def suggest_styles(profile: StyleProfile, count: int, avoid: list[dict[str, Any]], background: Any,
                   rng: random.Random, optional: bool = False, defaults: dict[str, Any] | None = None,
                   ) -> list[dict[str, Any]]:
    """``count`` styles for ``profile``'s type, apart from ``avoid`` and from each other.

    A style is ``{attr: value}`` over the profile's attributes; one that is still hard to tell
    apart from another gets ``"_warning"`` (and ``"_close_to"``: the index in ``avoid`` + earlier
    results)."""
    defaults = defaults or {}
    background = palette.rgb(background)
    primary = profile.colors[0] if profile.colors else ""
    choices = dict(profile.choices)
    if optional:
        choices.update(profile.optional_choices)
    choices = {k: tuple(v) for k, v in choices.items() if v}
    others: list[dict[str, Any]] = [dict(a) for a in avoid]
    results: list[dict[str, Any]] = []
    for _ in range(max(0, int(count))):
        style: dict[str, Any] = {}
        avoid_colors = [palette.rgb(o[primary]) for o in others if primary and _is_color(o.get(primary))]
        close: list[int] = []
        if primary:
            color, _near, _near_cvd = palette.pick_colors(1, avoid_colors, background, rng,
                                                          profile.min_contrast)[0]
            style[primary] = list(color)
            # The styles whose colour is too close to tell apart (normally or colour-blind).
            close = [i for i, o in enumerate(others) if _is_color(o.get(primary)) and (
                palette.distance(color, o[primary]) < palette.DISTINCT
                or palette.cvd_distance(color, o[primary]) < palette.CVD_DISTINCT)]
        for attr in profile.colors[1:]:
            used = [palette.rgb(o[attr]) for o in others if _is_color(o.get(attr))] + [palette.rgb(style[primary])]
            style[attr] = list(palette.pick_colors(1, used, background, rng, profile.min_contrast)[0][0])
        # Choices: random, but different from the styles whose colours collide; if every
        # value is taken, the combination of all the choices must at least be new.
        if choices:
            names = list(choices)
            taken = {tuple(others[i].get(n) for n in names) for i in close}
            combos = list(itertools.product(*(choices[n] for n in names)))
            rng.shuffle(combos)
            if close:
                # Prefer combos where every attribute differs from each colliding style.
                def clash(combo: tuple) -> int:
                    return sum(1 for i in close for n, v in zip(names, combo) if others[i].get(n) == v)
                fresh = [c for c in combos if c not in taken] or combos
                best = min(fresh, key=clash)
            else:
                best = combos[0]
            style.update(dict(zip(names, best)))
            if close and best not in taken:
                close = []  # told apart by its choices
        fill_of = palette.rgb(style.get(primary, defaults.get(primary, (128, 128, 128))))
        for text_attr, fill_attr in profile.text_pairs:
            fill = style.get(fill_attr, defaults.get(fill_attr))
            if _is_color(fill):
                style[text_attr] = list(palette.text_on(fill))
        for color_attr, width_attr, fill_attr in profile.borders:
            fill = style.get(fill_attr, defaults.get(fill_attr, fill_of))
            current = defaults.get(color_attr)
            edge, width = palette.border_for(fill, background, current if _is_color(current) else None,
                                             float(defaults.get(width_attr, 2.0) or 0.0))
            style[color_attr], style[width_attr] = list(edge), width
        if close:
            if profile.borders and not choices:
                # Last resort: a bold edge in the label colour.
                color_attr, width_attr, fill_attr = profile.borders[0]
                fill = style.get(fill_attr, fill_of)
                style[color_attr] = list(palette.text_on(fill))
                style[width_attr] = max(3.5, float(style.get(width_attr, 0.0)))
            style["_warning"] = "This style is hard to tell apart from another one"
            style["_close_to"] = close[0]
        results.append(style)
        others.append({k: v for k, v in style.items() if not k.startswith("_")})
    return results


def activate(ctx: Any) -> None:
    session = ctx.session
    scene = session.scene
    ctx.declare_extension_point(POINT, "StyleProfile: which attributes Vary Style may change on a node type")

    def background() -> list[int]:
        try:
            return list(session.run("canvas_background.current")["background"])[:3]
        except Exception:  # noqa: BLE001 - the background plugin may be off
            return list(DEFAULT_BACKGROUND)

    def profile_for(node_type: str) -> StyleProfile | None:
        profiles = {p.node_type: p for p in ctx.contributions(POINT)}
        for t in session.types.lineage(node_type) if node_type in session.types else []:
            if t.name in profiles:
                return profiles[t.name]
        if session.types.has_capability(node_type, "colorable") and session.types.color_attr(node_type):
            return StyleProfile(node_type, colors=(session.types.color_attr(node_type),))
        return None

    def style_of(attrs: dict[str, Any], profile: StyleProfile, defaults: dict[str, Any]) -> dict[str, Any]:
        return {a: attrs.get(a, defaults.get(a)) for a in profile.attrs(True)}

    def suggest(node_type: str, count: int = 1, avoid: list[dict] | None = None, optional: bool = False,
                seed: int | None = None) -> list[dict]:
        """Styles for new items of ``node_type``, distinct from ``avoid`` (styles: {attr: value})
        and readable on the canvas background. A style hard to tell apart has a "_warning" key."""
        profile = profile_for(node_type)
        if profile is None:
            raise CommandError(f"Nothing to vary on {node_type}")
        return suggest_styles(profile, count, list(avoid or []), background(), random.Random(seed), optional,
                              session.types.defaults(node_type))

    def compound(name: str) -> bool:
        return session.types.has_capability(scene.get_node(name).node_type, "compound")

    def unit_colors(name: str) -> list[tuple[str, str]]:
        """(node, colour attr) pairs that make up a compound item's colour."""
        pairs = []
        for child in scene.get_node(name).children:
            attr = session.types.color_attr(scene.get_node(child).node_type)
            if attr:
                pairs.append((child, attr))
        return pairs

    def vary(nodes: Any = None, optional: bool = False, seed: int | None = None) -> list[str]:
        """Give the items (default: the selection) styles distinct from each other and from the other
        items of their type, readable on the background. ``optional``: also vary variant attributes
        (a step's label style…)."""
        names = list(session.selection.names) if nodes is None else [
            scene.resolve(n) for n in ([nodes] if isinstance(nodes, str) else nodes)]
        rng = random.Random(seed)
        groups: dict[str, list[str]] = {}
        for name in names:
            node_type = scene.get_node(name).node_type
            if compound(name) and unit_colors(name):
                groups.setdefault(node_type, []).append(name)
            elif profile_for(node_type) is not None:
                groups.setdefault(node_type, []).append(name)
        if not groups:
            raise CommandError("Select shapes, strokes, text or markers to vary")
        done: list[str] = []
        bg = background()
        for node_type, members in groups.items():
            profile = profile_for(node_type)
            if profile is not None and profile.vary is not None:
                done += list(profile.vary(session, members, optional, rng) or [])
                continue
            others = [n for n in scene.iter_nodes() if n.node_type == node_type and n.name not in members]
            if compound(members[0]):
                unit = StyleProfile(node_type, colors=("color",))
                avoid = []
                for other in others:
                    pairs = unit_colors(other.name)
                    if pairs:
                        avoid.append({"color": scene.get_node(pairs[0][0]).attrs.get(pairs[0][1])})
                styles = suggest_styles(unit, len(members), avoid, bg, rng)
                for name, style in zip(members, styles):
                    for child, attr in unit_colors(name):
                        scene.set_attr(child, attr, style["color"])
                    done.append(name)
                continue
            defaults = session.types.defaults(node_type)
            avoid = [style_of(n.attrs, profile, defaults) for n in others]
            styles = suggest_styles(profile, len(members), avoid, bg, rng, optional, defaults)
            for name, style in zip(members, styles):
                attrs = scene.get_node(name).attrs
                for attr, value in style.items():
                    if not attr.startswith("_") and attrs.get(attr, defaults.get(attr)) != value:
                        scene.set_attr(name, attr, value)
                if "_warning" in style:
                    session.events.emit("style_vary.warning", {"node": name, "text": style["_warning"]})
                done.append(name)
        return done

    def can_vary(names: list[str] | None = None) -> bool:
        for name in session.selection.names if names is None else names:
            if not scene.has(name):
                continue
            node_type = scene.get_node(name).node_type
            if (compound(name) and unit_colors(name)) or profile_for(node_type) is not None:
                return True
        return False

    ctx.command("suggest", suggest, undoable=False, echo=False)
    ctx.command("vary", vary, alias="vary_style", label="Vary Style")
    ctx.provide_service("style_vary", {"can_vary": can_vary, "profile_for": profile_for, "background": background})


def activate_ui(ui: Any) -> None:
    from .ui import activate_style_vary_ui

    activate_style_vary_ui(ui)
