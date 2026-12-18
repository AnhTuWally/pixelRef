"""Mattes the simple way: "make these channels of that layer transparent".

A matte is stored as an expression (``matte_channels``, see ``decode.parse_matte``), but most
uses are *removals*: a backdrop matte whose red is the backdrop and green the floor, made
transparent by ``1-r-g``. This module goes between the two: the set of channels a matte removes,
the layers likely to hold mattes, and what a matte layer holds under one pixel (the pick tool).
No Qt here.
"""

from __future__ import annotations

from typing import Any

from . import decode

ROLES = ("r", "g", "b", "a")
ROLE_LABELS = {"r": "Red", "g": "Green", "b": "Blue", "a": "Alpha"}
# Layer names that usually hold mattes, in the order they're preferred.
MATTE_WORDS = ("matte", "mask", "holdout", "backdrop", "bg", "background", "id", "alpha")
PICK_THRESHOLD = 0.5  # a channel at least this high under the cursor is "what was clicked"


def removed(expression: str, invert: bool = False) -> frozenset[str] | None:
    """The channels a matte makes transparent, when it is a plain removal: ``1-r-g`` (or ``r+g``
    inverted). ``frozenset()`` for no matte, None for anything else (a custom expression)."""
    text = str(expression or "").strip()
    if not text:
        return frozenset()
    try:
        constant, weights = decode.parse_matte(text)
    except ValueError:
        return None
    if invert:
        constant, weights = 1.0 - constant, tuple(-w for w in weights)
    if abs(constant - 1.0) > 1e-6 or any(w not in (0.0, -1.0) for w in weights):
        return None
    return frozenset(role for role, w in zip(ROLES, weights) if w == -1.0)


def expression_for(roles: Any) -> str:
    """The matte expression that makes ``roles`` transparent ("" for none): ``1-r-g``."""
    chosen = [role for role in ROLES if role in set(roles)]
    return "1-" + "-".join(chosen) if chosen else ""


def describe(layer: str, roles: Any) -> str:
    """'backdrop red and green' for the summary line."""
    names = [ROLE_LABELS[r].lower() for r in ROLES if r in set(roles)]
    if not names:
        return ""
    joined = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
    return f"{decode.layer_label(layer)} {joined}"


def layer_roles(layer: decode.Layer) -> tuple[str, ...]:
    """The channels a layer really has (a grey layer has only one, shown as red)."""
    have = {role for role, _full in layer.roles}
    if "Y" in have:
        return ("r",) + (("a",) if "A" in have else ())
    return tuple(r for r in ROLES if r.upper() in have)


def matte_score(name: str) -> int:
    """How much a layer's name says "matte" (lower is more likely; 99 for no hint)."""
    lowered = name.lower().replace("/", ".")
    words = [w for w in lowered.replace("-", "_").replace(".", "_").split("_") if w]
    for rank, word in enumerate(MATTE_WORDS):
        if word in words or (len(word) > 3 and word in lowered):
            return rank
    return 99


def candidate_layers(info: Any) -> list[str]:
    """The file's layers a matte might come from, likely mattes first (by name), then the rest;
    the beauty last (its own alpha is already the image's alpha)."""
    names = list(decode.layer_table(info))
    others = [n for n in names if n != names[0]] if names else []
    return sorted(others, key=lambda n: (matte_score(n), others.index(n))) + names[:1]


def default_layer(info: Any) -> str | None:
    """The layer the matte rows offer first: the most matte-like by name, else None."""
    for name in candidate_layers(info):
        if matte_score(name) < 99:
            return name
    return None


def values_at(source: Any, info: Any, layer_name: str, x: int, y: int) -> dict[str, float]:
    """The stored values of a layer's channels at one pixel ({} outside it or unreadable)."""
    layer = decode.layer_table(info).get(layer_name)
    if layer is None:
        return {}
    try:
        array = decode.FLOATS.get(source, layer)
    except Exception:  # noqa: BLE001  (no OpenEXR / numpy, a damaged file)
        return {}
    height, width = array.shape[:2]
    if not (0 <= x < width and 0 <= y < height):
        return {}
    pixel = array[y, x]
    return {role: float(pixel["rgba".index(role)]) for role in layer_roles(layer)}


def picks(source: Any, info: Any, x: int, y: int, prefer: str | None = None) -> list[tuple[str, str]]:
    """The mattes under a pixel, strongest first: (layer, channel) of every channel at or above
    ``PICK_THRESHOLD`` in the first layer that has any, looked for in ``prefer`` (the matte layer
    in use) first, then in the layers named like mattes; only a file with no such layer has its
    other layers (albedo, normal…) searched. [] when nothing is there (the character)."""
    order = candidate_layers(info)[:-1]  # never the beauty
    if prefer and prefer in order:
        order.remove(prefer)
        order.insert(0, prefer)
    named = [n for n in order if matte_score(n) < 99 or n == prefer]
    for name in named or order:
        values = values_at(source, info, name, x, y)
        found = sorted(((v, ROLES.index(r), r) for r, v in values.items() if v >= PICK_THRESHOLD),
                       key=lambda t: (-t[0], t[1]))
        if found:
            return [(name, role) for _v, _i, role in found]
    return []


def pick(source: Any, info: Any, x: int, y: int, prefer: str | None = None,
         removed_now: Any = (), restore: bool = False) -> tuple[str, str] | None:
    """The matte a click at a pixel means: of ``picks``, the strongest not yet transparent
    (``removed_now``, channels of ``prefer``), or with ``restore`` the strongest that is: mattes
    overlap (a floor inside the backdrop), and a click goes on to the next one. Else the strongest."""
    found = picks(source, info, x, y, prefer)
    done = {(prefer, r) for r in removed_now} if prefer else set()
    wanted = [p for p in found if (p in done) == restore]
    return (wanted or found or [None])[0]
