"""Colour presets: named bundles of colour settings, one click (or key) apart (no Qt).

A preset holds the board-wide fields of :data:`FIELDS` (not the default input
colour space: that belongs to the images). Presets come from, later ones
replacing earlier ones of the same name:

1. pixelRef's built-ins (:data:`BUILTIN`);
2. a studio file, ``$PIXELREF_COLOR_PRESETS``: JSON, either ``{"presets":
   {name: {field: value}}}`` or ``{name: {field: value}}`` (read-only here);
3. yours, in the preferences (``plugins/ocio/presets``, JSON).

A preset in the built-in mode only switches the mode; an OCIO preset sets every
field, the ones it leaves out to their defaults (the config's display and view,
no look, no LUT).
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass, field
from typing import Any

log = logging.getLogger(__name__)

FIELDS = ("mode", "config", "display", "view", "look", "lut", "lut_mode", "lut_space", "apply_view_to",
          "lut_on_display")
ENV = "PIXELREF_COLOR_PRESETS"
PREFS_KEY = "presets"
DEFAULTS = {"mode": "ocio", "config": "", "display": "", "view": "", "look": "", "lut": "",
            "lut_mode": "after_view", "lut_space": "", "apply_view_to": "scene", "lut_on_display": ""}

BUILTIN: tuple[tuple[str, dict[str, str]], ...] = (
    ("sRGB curve", {"mode": "builtin"}),
    ("ACES (default view)", {"mode": "ocio", "config": "ocio://default"}),
    ("Raw", {"mode": "ocio", "view": "Raw"}),
)


@dataclass(frozen=True)
class Preset:
    name: str
    source: str  # "builtin", "studio" or "user"
    values: dict[str, str] = field(default_factory=dict, compare=False, hash=False)

    def changes(self) -> dict[str, str]:
        """The settings applying it writes."""
        if self.values.get("mode") == "builtin":
            return {"mode": "builtin"}
        return {name: str(self.values.get(name) or DEFAULTS[name]) for name in FIELDS}

    def as_dict(self) -> dict[str, Any]:
        return {"name": self.name, "source": self.source, **{k: v for k, v in self.values.items() if k in FIELDS}}


def clean(values: Any) -> dict[str, str]:
    """Only the known fields, as strings."""
    if not isinstance(values, dict):
        return {}
    return {k: str(v) for k, v in values.items() if k in FIELDS and v is not None}


_studio: dict[str, Any] = {"key": None, "presets": {}}  # read once per (path, modification time, size)


def read_studio(path: str | None = None) -> dict[str, dict[str, str]]:
    """The presets of the studio file (``$PIXELREF_COLOR_PRESETS``), {} when none or unreadable.
    Read again only when the file changes (the menus ask on every refresh)."""
    path = path if path is not None else os.environ.get(ENV, "").strip()
    if not path:
        return {}
    resolved = os.path.expandvars(os.path.expanduser(path))
    try:
        stat = os.stat(resolved)
        key = (resolved, stat.st_mtime_ns, stat.st_size)
    except OSError:
        key = (resolved, None, None)
    if key == _studio["key"]:
        return dict(_studio["presets"])
    presets: dict[str, dict[str, str]] = {}
    try:
        with open(resolved, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError) as exc:
        log.warning("Couldn't read the colour presets file %s: %s", path, exc)
        data = {}
    if isinstance(data, dict) and isinstance(data.get("presets"), dict):
        data = data["presets"]
    if isinstance(data, dict):
        presets = {str(name): clean(values) for name, values in data.items() if clean(values)}
    _studio.update(key=key, presets=presets)
    return dict(presets)


def read_user(prefs: Any) -> dict[str, dict[str, str]]:
    stored = prefs.value(PREFS_KEY, "") or ""
    try:
        data = json.loads(stored) if isinstance(stored, str) and stored else {}
    except ValueError:
        data = {}
    if not isinstance(data, dict):
        return {}
    return {str(name): clean(values) for name, values in data.items()}


def write_user(prefs: Any, presets: dict[str, dict[str, str]]) -> None:
    prefs.setValue(PREFS_KEY, json.dumps(presets, sort_keys=True))


def contributed_presets(contributions: Any) -> list[tuple[str, dict[str, dict[str, str]]]]:
    """(source, {name: values}) of ``color.presets`` contributions: (plugin id, value) pairs whose value
    is ``{name: {field: value}}``, a list of :class:`Preset`, or a callable returning either. The
    source is ``"plugin:<id>"``; a contribution that fails is logged and left out."""
    found = []
    for plugin, value in contributions:
        try:
            value = value() if callable(value) else value
        except Exception:  # noqa: BLE001
            log.exception("Colour presets of plugin %s failed", plugin)
            continue
        if isinstance(value, (list, tuple)):
            value = {p.name: dict(p.values) for p in value if isinstance(p, Preset)}
        if isinstance(value, dict):
            presets = {str(name): clean(values) for name, values in value.items() if clean(values)}
            if presets:
                found.append((f"plugin:{plugin or '?'}", presets))
    return found


def all_presets(prefs: Any, contributed: Any = ()) -> list[Preset]:
    """Every preset, built-ins first, then plugins' (``contributed``: see :func:`contributed_presets`),
    the studio file's and yours; a later source replaces an earlier one of the same name (in the
    earlier one's place)."""
    found: dict[str, Preset] = {}
    for name, values in BUILTIN:
        found[name] = Preset(name, "builtin", dict(values))
    for source, presets in (*contributed, ("studio", read_studio()), ("user", read_user(prefs))):
        for name, values in presets.items():
            found[name] = Preset(name, source, values)
    return list(found.values())
