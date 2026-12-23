"""Colour management: show EXR images through an OpenColorIO display/view.

Without it (or in the *built-in* mode) EXRs are shown with pixelRef's plain
linear-to-sRGB curve. In the *OCIO* mode the EXR plugin hands the linear pixels
to the :class:`~.config.Display` this plugin provides (service ``"color"``):

    input colour space  →  display / view (+ look)  [→ LUT]

A LUT file (``.cube`` and the other formats OCIO reads) can go on top of the
view (``lut_mode`` ``after_view``) or replace it (``replace_view``: from the
colour space ``lut_space`` through the LUT); each EXR can use the board's, its
own or none (the EXR plugin's ``lut`` attribute). Named *presets* bundle these
settings (``presets.py``); the viewer's colour button and Ctrl+Alt+L switch
between them.

Where the settings come from, first found wins:

1. the board itself, when it was saved with its colour settings
   ("Save with this board": scene plugin data ``"ocio"``);
2. your preferences (``plugins/ocio/*``);
and, for the config of either when left empty, ``$OCIO`` (a studio's config),
else OCIO's built-in ACES config (``ocio://default``).

The mode starts as OCIO (``$OCIO``'s config, else the built-in ACES one); the
built-in sRGB view is one switch away. Without the OCIO packages EXRs fall back
to the built-in view. Each image can pick its own input colour
space (the EXR plugin's ``colorspace`` attribute); else a board rule, else the
config's file rules (the pipeline's), else the board's default (``input``), else
the format's default (scene_linear for EXRs: the built-in configs' ACES2065-1 rule
for ``.exr`` is skipped). See ``Display.input_source`` and ``Display.image_input``.

Needs the ``opencolorio`` and ``numpy`` Python packages (``plugin.toml``). They
ship with pixelRef; a source install missing them can add them with
Image → Install OCIO Support….
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any

from pixelref.plugin_api import Attr, CommandError
from pixelref.plugin_api.contracts import EffectType

from . import config as cfg
from . import presets as presets_mod

log = logging.getLogger(__name__)

KEY = "ocio"  # scene plugin data
MODES = ("builtin", "ocio")
FIELDS = ("mode", "config", "display", "view", "look", "input", "lut", "lut_mode", "lut_space", "apply_view_to",
          "lut_on_display", "rules", "context")
CHANGED = "ocio.changed"  # session event: the display settings may have changed
COLOR_TYPES = ("image", "sequence")  # node types with the per-image colour attributes
BACKDROP_TYPE = "backdrop"  # its look (grade, LUT) goes to the images inside it
PRESETS_POINT = "color.presets"  # studio plugins add colour presets (see ColorApi.presets)
RULES_POINT = "color.rules"  # … and board rules (see ColorApi.contributed_rules)

# Per image (and sequence): how colour management treats it. Sparse; the names are the ones the
# exr plugin used for EXRs, so boards saved before every image was colour-managed load unchanged.
IMAGE_COLOR_ATTRS = (
    Attr("color_role", "enum", cfg.AUTO, choices=cfg.ROLES, group="Colour", label="Role", omit_default=True,
         doc="auto: by format (float pixels: scene, else display) · scene: through the view and LUT · "
             "display: a finished picture, only converted to the display (EXRs are always scene)"),
    Attr("colorspace", "string", "", group="Colour", label="Input", omit_default=True,
         doc="OCIO input colour space of a scene image; empty = the file rules, then the board default "
             "(float) or sRGB (8/16-bit)"),
    Attr("lut", "path", "", group="Colour", label="LUT", omit_default=True,
         doc="LUT file of this image (.cube…); empty = the board's LUT, \"none\" = no LUT"),
    Attr("lut_mode", "enum", cfg.AFTER_VIEW, choices=cfg.LUT_MODES, group="Colour", label="LUT mode",
         omit_default=True, doc="after_view: on top of the OCIO view · replace_view: from lut_space through "
                                "the LUT, no view"),
    Attr("lut_space", "string", "", group="Colour", label="LUT input", omit_default=True,
         doc="The colour space the image's own LUT expects (replace_view)"),
    Attr("cdl", "any", None, group="Colour", label="Grade", omit_default=True,
         doc="ASC CDL grade: {\"slope\": [r, g, b], \"offset\": [r, g, b], \"power\": [r, g, b], \"sat\": s}; "
             "graded before the view (scene images: in the config's color_timing space, e.g. ACEScct)"),
    Attr("grade_space", "string", "", group="Colour", label="Grade in", omit_default=True,
         doc="The colour space the CDL grades in; empty = color_timing (scene) or the image's own values"),
)
GRADE_FIELDS = ("cdl", "grade_space")
LOOK_ATTR_NAMES = ("lut", "lut_mode", "lut_space", "cdl", "grade_space")
# A backdrop's look: its grade and LUT go to the images inside it that have none of their own.
BACKDROP_LOOK_ATTRS = tuple(
    Attr(a.name, a.type, a.default, choices=a.choices, group="Look", label=a.label, omit_default=True,
         doc=a.doc.replace("this image", "the images inside").replace("the image's own", "the images'"))
    for a in IMAGE_COLOR_ATTRS if a.name in LOOK_ATTR_NAMES) + (
    Attr("ocio_context", "any", None, group="Look", label="Context", omit_default=True,
         doc="OCIO context variables for the images inside, e.g. {\"SHOT\": \"010\"}: a LUT path or the "
             "config can use $SHOT (a per-shot LUT); nested backdrops add theirs, the nearest wins"),)


class LutEffectType(EffectType):
    """The *LUT (.cube)* effect: its resolved parameters carry the LUT file's (modification time,
    size), so the effect cache key changes when the file is edited (no stamp stored in the scene)."""

    def resolved(self, params: dict[str, Any]) -> dict[str, Any]:
        values = super().resolved(params)
        values["_file"] = list(cfg.file_stamp(cfg.expand_path(str(values.get("path", "") or ""))) or ())
        return values


LUT_EFFECT = LutEffectType("lut", "LUT", (
    Attr("path", "path", "", label="LUT file",
         doc="A LUT file (.cube, .3dl, .csp, .clf… every format OCIO reads; .cube without OCIO); ~ and $VARS "
             "work. Applied to the picture's display colours, as a board or image LUT is"),
), category="Color", doc="Grade the picture through a LUT file")


def default_settings() -> dict[str, str]:
    return {"mode": "ocio", "config": "", "display": "", "view": "", "look": "", "input": "", "lut": "",
            "lut_mode": cfg.AFTER_VIEW, "lut_space": "", "apply_view_to": cfg.SCENE, "lut_on_display": "",
            "rules": "", "context": ""}


def checked(settings: dict[str, str]) -> dict[str, str]:
    """``settings`` with unknown choices back to their defaults."""
    if settings["mode"] not in MODES:
        settings["mode"] = "builtin"
    if settings["lut_mode"] not in cfg.LUT_MODES:
        settings["lut_mode"] = cfg.AFTER_VIEW
    if settings["apply_view_to"] not in cfg.APPLY_VIEW_TO:
        settings["apply_view_to"] = cfg.SCENE
    settings["lut_on_display"] = "1" if flag(settings["lut_on_display"]) else ""
    return settings


def flag(value: Any) -> bool:
    """A setting stored as text ("1", "true"…) as a bool."""
    return str(value or "").strip().lower() in ("1", "true", "yes", "on")


class ColorApi:
    """The board's colour settings and the display to show EXRs through (service ``"color"``)."""

    def __init__(self, session: Any, settings: Any) -> None:
        self.session = session
        self.prefs = settings  # ctx.settings (plugins/ocio/…)
        self._prefs: dict[str, str] | None = None  # cached: read on every image lookup
        self._memo: tuple[tuple, Any, str] | None = None  # (settings, Display | None, error)
        self._counts: tuple[int, Any, dict[str, int]] | None = None  # (scene revision, display, role_counts)
        self._available: bool | None = None
        self.error = ""  # why the OCIO display couldn't be made ("" when fine)
        self.reload_hooks: list[Any] = []  # run by ocio.reload (e.g. redrawing the LUT effects)
        # Header facts of an image (ImageColor's ``info``), from the image cache once the UI is up;
        # headless, guessed from the file extension.
        self.image_info: Any = None
        self._source: tuple[Any, Any] = (None, None)  # (key, QImage): the last image sampled
        self._failed_rules: set[Any] = set()  # plugins whose color.rules failed (logged once)

    def effective_attrs(self, name: str, attrs: dict[str, Any]) -> dict[str, Any]:
        """``attrs`` of image ``name`` with the look it inherits filled in: a grade (``cdl``,
        ``grade_space``) and a LUT (``lut``, ``lut_mode``, ``lut_space``) it doesn't set itself come
        from the nearest backdrop around it that sets them (``_grade_from`` / ``_lut_from``: that
        backdrop). Context variables (``ocio_context``) of every backdrop around it add up, the
        nearest winning a name they share (``_context``). ``attrs`` itself when nothing is inherited."""
        scene, types = self.session.scene, self.session.types
        node = scene.nodes.get(name)
        parent = node.parent if node is not None else None
        if parent is None:
            return attrs
        need_lut = not str(attrs.get("lut", "") or "").strip()
        need_cdl = attrs.get("cdl") is None
        out: dict[str, Any] | None = None
        context: dict[str, str] = {}
        while parent:
            holder = scene.nodes.get(parent)
            if holder is None:
                break
            if types.inherits(holder.node_type, BACKDROP_TYPE):
                look = holder.attrs
                if need_lut and str(look.get("lut", "") or "").strip():
                    out = dict(attrs) if out is None else out
                    out.update(lut=look.get("lut"), lut_mode=look.get("lut_mode", cfg.AFTER_VIEW),
                               lut_space=look.get("lut_space", ""), _lut_from=parent)
                    need_lut = False
                if need_cdl and look.get("cdl") is not None:
                    out = dict(attrs) if out is None else out
                    out.update(cdl=look.get("cdl"), grade_space=look.get("grade_space", ""), _grade_from=parent)
                    need_cdl = False
                for key, value in cfg.context_pairs(look.get("ocio_context")):
                    context.setdefault(key, value)  # the nearest backdrop wins
            parent = holder.parent
        if context:
            out = dict(attrs) if out is None else out
            out["_context"] = dict(sorted(context.items()))
        return out if out is not None else attrs

    def display_for(self, attrs: dict[str, Any]) -> cfg.Display | None:
        """The display an image (its effective attrs) is shown through: the board's, with the context
        variables of the backdrops around it (see :meth:`effective_attrs`)."""
        display = self.display()
        return display.for_attrs(attrs) if display is not None else None

    def node_label(self, name: Any) -> str:
        """``backdrop “Shot 010”`` for a backdrop's name (its title when it has one), "" for none."""
        node = self.session.scene.nodes.get(str(name)) if name else None
        if node is None:
            return ""
        title = str(node.attrs.get("title", "") or "").strip() or node.name
        return f"backdrop “{title}”"

    def images_inside(self, name: str) -> list[str]:
        """The images and sequences anywhere inside backdrop ``name``."""
        scene, found, todo = self.session.scene, [], [name]
        while todo:
            node = scene.nodes.get(todo.pop())
            if node is None:
                continue
            for child in node.children:
                kid = scene.nodes.get(child)
                if kid is not None:
                    if kid.node_type in COLOR_TYPES:
                        found.append(child)
                    todo.append(child)
        return found

    def holds_look(self, node: Any) -> bool:
        """Whether ``node`` can carry a grade: an image, a sequence or a backdrop (whose grade and
        LUT go to everything inside it, see :meth:`effective_attrs`)."""
        types = self.session.types
        return node.node_type in COLOR_TYPES or types.inherits(node.node_type, BACKDROP_TYPE)

    # ---- Settings ------------------------------------------------------------------------

    def preferences(self) -> dict[str, str]:
        if self._prefs is None:
            prefs = default_settings()
            for name in FIELDS:
                stored = self.prefs.value(name, None)
                if stored is not None:
                    prefs[name] = str(stored)
            self._prefs = checked(prefs)
        return dict(self._prefs)

    def scene_settings(self) -> dict[str, str] | None:
        """The board's own colour settings, or None when it uses your preferences."""
        data = self.session.scene.plugin_data.get(KEY)
        if not isinstance(data, dict):
            return None
        settings = default_settings()
        settings.update({k: str(v) for k, v in data.items() if k in FIELDS and v is not None})
        return checked(settings)

    def saved_with_scene(self) -> bool:
        return self.scene_settings() is not None

    def settings(self) -> dict[str, str]:
        """The settings in effect: the board's when it has its own, else your preferences."""
        return self.scene_settings() or self.preferences()

    @staticmethod
    def config_spec(settings: dict[str, str]) -> str:
        """What the ``config`` setting points at: itself, else ``$OCIO``, else the built-in config."""
        return settings.get("config") or cfg.env_config() or cfg.BUILTIN

    # ---- The display -----------------------------------------------------------------------

    def available(self, recheck: bool = False) -> bool:
        """Whether OpenColorIO can be used. Looked up once (the lookup clears Python's import
        caches, too slow for every refresh); ``recheck`` after installing the packages."""
        if recheck or self._available is None:
            self._available = cfg.available()
        return self._available

    def display(self) -> cfg.Display | None:
        """The OCIO display EXRs are shown through, or None (built-in sRGB view)."""
        settings = self.settings()
        memo_key = tuple(settings[k] for k in FIELDS) + (cfg.env_config(),)
        if self._memo is not None and self._memo[0] == memo_key:
            self.error = self._memo[2]
            return self._memo[1]
        display, error = None, ""
        if settings["mode"] == "ocio":
            if not self.available():
                error = "OpenColorIO isn't installed (Image → Install OCIO Support…)"
            else:
                display, error = self._make(settings)
        self._memo = (memo_key, display, error)
        self.error = error
        return display

    def _make(self, settings: dict[str, str]) -> tuple[cfg.Display | None, str]:
        spec = self.config_spec(settings)
        args = (settings["display"], settings["view"], settings["look"], settings["input"],
                settings["lut"], settings["lut_mode"], settings["lut_space"], settings["apply_view_to"],
                flag(settings["lut_on_display"]), self.rules(settings), settings.get("context", ""))
        display, error = None, ""
        try:
            display = cfg.make_display(spec, *args)
        except ValueError as exc:
            error = str(exc)
            # A board saved with a config this machine doesn't have: your config, then the built-in one.
            for fallback in (self.config_spec(self.preferences()), cfg.BUILTIN):
                if fallback == spec:
                    continue
                try:
                    display = cfg.make_display(fallback, *args)
                    error = f"{error} (showing {fallback} instead)"
                    break
                except ValueError:
                    continue
        if display is not None and display.lut_error:
            error = f"{error} \u00b7 {display.lut_error}" if error else display.lut_error
        return display, error

    def rules(self, settings: dict[str, str] | None = None) -> tuple[cfg.Rule, ...]:
        """The board rules in effect: the board's own (``rules`` setting), then those plugins
        contribute (``color.rules``)."""
        settings = settings if settings is not None else self.settings()
        return cfg.parse_rules(settings.get("rules", "")) + self.contributed_rules()

    def contributed_rules(self) -> tuple[cfg.Rule, ...]:
        """Rules plugins contribute to ``color.rules``: a list of ``{"pattern", "colorspace", "role"}``
        (or a callable returning one), tried after the board's own; ``source`` is the plugin id."""
        found: list[cfg.Rule] = []
        for record in self.session.extensions.contribution_records(RULES_POINT):
            try:
                value = record.value() if callable(record.value) else record.value
            except Exception:  # noqa: BLE001
                if record.plugin not in self._failed_rules:  # once: the rules are asked for on every lookup
                    self._failed_rules.add(record.plugin)
                    log.exception("Colour rules of plugin %s failed", record.plugin)
                continue
            found.extend(cfg.Rule(r.pattern, r.colorspace, r.role, record.plugin or "?")
                         for r in cfg.parse_rules(value if isinstance(value, (list, tuple)) else ()))
        return tuple(found)

    def key(self) -> tuple:
        """Identifies the current display for the image cache: a change decodes EXRs again."""
        display = self.display()
        return display.key if display is not None else ("builtin",)

    def config(self) -> Any:
        """The OCIO config in effect (even in the built-in mode, for menus), or None."""
        display = self.display()
        if display is not None:
            return display.config
        if not self.available():
            return None
        try:
            return cfg.load_config(self.config_spec(self.settings()))
        except ValueError:
            return None

    # ---- Images ----------------------------------------------------------------------------

    def info_of(self, attrs: dict[str, Any]) -> dict[str, Any]:
        """Header facts of the image ``attrs`` show (see ``ImageColor``)."""
        if self.image_info is not None:
            return self.image_info(attrs)
        ext = Path(self.image_name(attrs)).suffix.lower()
        return {"ext": ext, "mime": "", "float": ext in (".exr", ".hdr", ".pic", ".pfm", ".dpx", ".cin"), "deep": False,
                "icc": None}

    def image_name(self, attrs: dict[str, Any]) -> str:
        """The image's file path, else its embedded asset's file name (for the config's file rules)."""
        path = str(attrs.get("path", "") or "")
        if path:
            return str(self.session.resolve_path(path))
        asset = self.session.scene.get_asset(str(attrs.get("asset", "") or "")) if attrs.get("asset") else None
        return str(getattr(asset, "name", "") or "") if asset is not None else ""

    def plan_for(self, attrs: dict[str, Any], info: dict[str, Any] | None = None) -> cfg.ImagePlan | None:
        """What colour management does to an image Qt reads, or None (built-in sRGB mode)."""
        display = self.display_for(attrs)
        if display is None:
            return None
        return display.image_plan(
            str(attrs.get("color_role", "") or ""), str(attrs.get("colorspace", "") or ""), self.image_name(attrs),
            info if info is not None else self.info_of(attrs), str(attrs.get("lut", "") or ""),
            str(attrs.get("lut_mode", "") or ""), str(attrs.get("lut_space", "") or ""), attrs.get("cdl"),
            str(attrs.get("grade_space", "") or ""))

    def output_spec(self) -> tuple:
        """(primaries, transfer, gamma) of the colour space the board's pixels are in, tagged on
        exports: () for sRGB, colour management off, or a display Qt can't describe (HDR)."""
        display = self.display()
        if display is None:
            return ()
        target = display.display_conversion()[1]
        spec = cfg.QT_DISPLAYS.get(target, ())
        return () if spec == cfg.QT_SRGB else spec

    def output_profile(self) -> str:
        """Words for :meth:`output_spec`: the profile exports carry ("" = none, they're sRGB)."""
        display = self.display()
        if display is None or not self.output_spec():
            return ""
        return display.display_conversion()[1]

    # ---- Sampling (the colour picker) -------------------------------------------------------

    def _stored_pixels(self, attrs: dict[str, Any]) -> Any:
        """The image as stored (decoded without colour management), the last one kept."""
        from PySide6.QtCore import QBuffer, QByteArray, QIODevice
        from PySide6.QtGui import QImageReader

        asset_id = str(attrs.get("asset", "") or "")
        path = "" if asset_id else self.image_name(attrs)
        try:
            stamp = os.stat(path).st_mtime_ns if path else 0
        except OSError:
            return None
        key = (asset_id, path, stamp)
        if self._source[0] == key:
            return self._source[1]
        if asset_id:
            asset = self.session.scene.get_asset(asset_id)
            if asset is None:
                return None
            buffer = QBuffer()
            buffer.setData(QByteArray(asset.data))
            buffer.open(QIODevice.ReadOnly)
            image = QImageReader(buffer).read()
        else:
            image = QImageReader(path).read()
        if image.isNull():
            return None
        self._source = (key, image)
        return image

    def sample(self, node: Any, x: int, y: int) -> dict[str, Any] | None:
        """The stored value of one image pixel (``x``, ``y`` in the image's own pixels), in the
        image's own colour space and in the working (scene-linear) space: ``space`` and ``value``
        (RGBA, 0..1 for 8/16-bit pixels, unbounded for float ones), ``linear_space`` and ``linear``
        (RGB; "" / None with colour management off or no known way there), ``role``, ``float``.
        None outside the image or when it can't be read."""
        attrs = node.attrs
        exr = self.session.services.get("exr")
        display = self.display()
        found = self.describe_image(node)
        result: dict[str, Any] = {"node": node.name, "x": int(x), "y": int(y), "role": found["role"],
                                  "space": "", "value": None, "linear_space": "", "linear": None,
                                  "float": False}
        if exr is not None and exr.is_exr(node):
            value = exr.pixel(node, int(x), int(y))
            if value is None:
                return None
            result.update(value=value, float=True, space=found["input"] or "linear")
        else:
            image = self._stored_pixels(attrs)
            if image is None or not image.valid(int(x), int(y)):
                return None
            color = image.pixelColor(int(x), int(y))
            result["value"] = [color.redF(), color.greenF(), color.blueF(), color.alphaF()]
            icc = self.info_of(attrs).get("icc") or {}
            profile = str(icc.get("name", "")) if icc and not icc.get("srgb") else ""
            wide = str(found["input_reason"]).startswith("profile_wide:")
            if found["role"] == cfg.SCENE and display is not None and not wide:
                result["space"] = found["input"]
            else:
                result["space"] = profile or "sRGB"
            if wide and display is not None:  # Qt takes the stored value to linear Rec.2020, as drawn
                from .imaging import convert_profile

                color = convert_profile(image.copy(int(x), int(y), 1, 1), cfg.QT_LINEAR_2020).pixelColor(0, 0)
                result["_wide"] = [color.redF(), color.greenF(), color.blueF()]
        if display is None:
            result.pop("_wide", None)
            return result
        config = display.config
        linear = cfg.scene_linear(config)
        source = result["space"]
        values = result["value"]
        if "_wide" in result:  # from Qt's linear Rec.2020 values instead of the stored ones
            source = found["input"]
            values = result.pop("_wide")
        if not cfg.has_colorspace(config, source):
            icc = self.info_of(attrs).get("icc") or {}
            source = cfg.profile_space(config, icc) if icc and not icc.get("srgb") else ""
            if not source and result["space"] == "sRGB":
                source = cfg.srgb_texture(config)
        if linear and source:
            try:
                rgb = list(config.getProcessor(source, linear).getDefaultCPUProcessor().applyRGB(
                    [float(v) for v in values[:3]]))
                result.update(linear_space=linear, linear=[float(v) for v in rgb])
            except Exception:  # noqa: BLE001  (a colour space OCIO can't convert from)
                log.debug("OCIO sample conversion failed", exc_info=True)
        return result

    @staticmethod
    def sample_text(found: dict[str, Any], digits: int = 3) -> str:
        """``Linear Rec.709 (sRGB) 1.234 0.180 0.050 · ACEScg 1.02 …`` for a :meth:`sample`."""
        def numbers(values: Any) -> str:
            return " ".join(f"{v:.{digits}f}" for v in values[:3])

        text = f"{found['space']} {numbers(found['value'])}"
        if found.get("linear") is not None and found.get("linear_space") != found.get("space"):
            text += f" \u00b7 {found['linear_space']} {numbers(found['linear'])}"
        return text

    def role_counts(self) -> dict[str, int]:
        """How many images (and sequences) of the board are scene and display images."""
        counts = {cfg.SCENE: 0, cfg.DISPLAY: 0}
        display = self.display()
        if display is None:
            return counts
        revision = self.session.scene.revision
        if self._counts is not None and self._counts[0] == revision and self._counts[1] is display:
            return dict(self._counts[2])
        for node in self.session.scene.nodes.values():
            if node.node_type in COLOR_TYPES:
                counts[self.describe_image(node)["role"]] += 1
        self._counts = (revision, display, dict(counts))
        return counts

    def describe_image(self, node: Any) -> dict[str, Any]:
        """How an image is colour-managed: ``role`` and ``role_reason``, ``input`` and its reason,
        ``output`` (display images converted), ``lut``, ``profile`` (its embedded ICC profile, ""
        for none or sRGB), ``grade`` (its CDL, maybe from a backdrop: ``grade_from``, as ``lut_from``
        for the LUT), ``managed`` and ``text`` (one line for people)."""
        attrs = self.effective_attrs(node.name, node.attrs)
        display = self.display_for(attrs)
        exr = self.session.services.get("exr")
        is_exr = exr is not None and exr.is_exr(node)
        result: dict[str, Any] = {"role": cfg.SCENE if is_exr else cfg.DISPLAY, "role_reason": "exr" if is_exr else
                                  "format", "input": "", "input_reason": "", "output": "", "lut": "",
                                  "managed": False, "note": "", "profile": "", "qt": False, "grade": None,
                                  "grade_text": "", "grade_from": "", "text": ""}
        if display is None:
            if not is_exr:
                icc = self.info_of(attrs).get("icc") or {}
                result["profile"] = str(icc.get("name", "")) if icc and not icc.get("srgb") else ""
            profile = f" · embedded profile {result['profile']} (not converted)" if result["profile"] else ""
            result["text"] = ("EXR · built-in sRGB view (colour management off)" if is_exr
                              else f"Shown as is (colour management off){profile}")
            return result
        if is_exr:
            found = getattr(exr.info(node), "format", None)
            result["kind"] = found.label if found is not None else "EXR"
            transfer = found.transfer if found is not None else "linear"
            space, reason, encoded = display.hdr_input(str(attrs.get("colorspace", "") or ""),
                                                       self.image_name(attrs), transfer)
            if transfer != "linear":  # a film frame: who undoes its curve
                curve = {"log": "Cineon curve", "video": "video curve", "srgb": "sRGB curve"}.get(transfer, transfer)
                result["decode"] = "code values to OCIO" if encoded else f"{curve} undone first"
            lut, error = display.resolve_lut(str(attrs.get("lut", "") or ""), str(attrs.get("lut_mode", "") or ""),
                                             str(attrs.get("lut_space", "") or ""))
            result.update(input=space, input_reason=reason, lut=lut.path if lut is not None else "", managed=True,
                          note=error)
            grade = display.grade_of(attrs.get("cdl"), str(attrs.get("grade_space", "") or ""))
        else:
            plan = self.plan_for(attrs)
            result.update(role=plan.role, role_reason=plan.role_reason, input=plan.input if plan.role == cfg.SCENE
                          else "", input_reason=plan.input_reason, output=plan.output,
                          lut=plan.lut.path if plan.lut is not None else "", managed=plan.managed, note=plan.note,
                          profile=plan.profile, qt=bool(plan.qt_to))
            grade = plan.cdl
        if grade is not None:
            result.update(grade=dict(grade.values(), space=grade.space), grade_text=grade.describe(),
                          grade_from=self.node_label(attrs.get("_grade_from")))
        result["lut_from"] = self.node_label(attrs.get("_lut_from")) if result["lut"] else ""
        result["text"] = self.why_text(result, display, attrs)
        return result

    @staticmethod
    def why_text(found: dict[str, Any], display: cfg.Display, attrs: dict[str, Any]) -> str:
        """One line: what the image is and what is done to it."""
        reason = str(found["role_reason"])
        why = {"image": "set on this image", "float": "float pixels", "board": "the board applies the view to all",
               "format": "8/16-bit", "exr": found.get("kind") or "EXR"}.get(reason, "")
        if reason.startswith("board_rule:"):
            why = cfg.describe_source(reason)
        role = "Scene" if found["role"] == cfg.SCENE else "Display"
        parts = [f"{role} image ({why})" if why else f"{role} image"]
        lut_name = os.path.basename(found["lut"]) if found["lut"] else ""
        if lut_name and found.get("lut_from"):
            lut_name += f" (from {found['lut_from']})"
        profile = found.get("profile", "")
        if profile and not str(found["input_reason"]).startswith(("profile:", "profile_wide:")):
            parts.append(f"embedded profile {profile}" + (" (made sRGB first)" if found["role"] == cfg.SCENE
                                                          and found.get("qt") else ""))
        if found.get("grade_text"):
            grade = found["grade"] or {}
            where = f" in {grade['space']}" if grade.get("space") else ""
            source = f" from {found['grade_from']}" if found.get("grade_from") else ""
            parts.append(f"{found['grade_text']}{where}{source}")
        if found["role"] == cfg.SCENE:
            decode = f" ({found['decode']})" if found.get("decode") else ""
            parts.append(f"input {found['input']}{decode} — {cfg.describe_source(found['input_reason'])}")
            shown = display.view + (f" + {display.look}" if display.look else "")
            parts.append(f"{shown} + {lut_name}" if lut_name else shown)
        elif found["output"]:
            parts.append(f"converted to {found['output']}" + (f" + {lut_name}" if lut_name else ""))
        elif lut_name:
            parts.append(f"graded by {lut_name}")
        elif found.get("grade_text"):
            pass  # the grade (above) is all that's done to it
        else:
            parts.append("shown as is" + (f": {found['note']}" if found["note"] else ""))
            return " · ".join(parts)
        if found["note"]:
            parts.append(f"⚠ {found['note']}")
        return " · ".join(parts)

    # ---- Presets ---------------------------------------------------------------------------

    def presets(self) -> list[presets_mod.Preset]:
        records = self.session.extensions.contribution_records(PRESETS_POINT)
        return presets_mod.all_presets(self.prefs, presets_mod.contributed_presets(
            (r.plugin, r.value) for r in records))

    def effective(self, settings: dict[str, str]) -> tuple:
        """What ``settings`` show, with the defaults they leave to the config filled in (so a
        preset with no view matches the settings naming the config's default view)."""
        if settings.get("mode") != "ocio":
            return ("builtin",)
        spec = self.config_spec(settings)
        display, view = settings.get("display", ""), settings.get("view", "")
        try:
            config = cfg.load_config(spec) if self.available() else None
        except ValueError:
            config = None
        if config is not None:
            if display not in cfg.displays(config):
                display = config.getDefaultDisplay()
            if view not in cfg.views(config, display):
                view = config.getDefaultView(display)
        lut = cfg.expand_path(settings.get("lut", ""))
        mode = (settings.get("lut_mode") or cfg.AFTER_VIEW) if lut else ""
        return ("ocio", spec, display, view, settings.get("look", ""), lut, mode,
                settings.get("lut_space", "") if mode == cfg.REPLACE_VIEW else "",
                settings.get("apply_view_to") or cfg.SCENE, flag(settings.get("lut_on_display")) and bool(lut))

    def current_preset(self) -> str:
        """The name of the preset the settings in effect match, or "" (custom settings)."""
        settings = self.settings()
        key = tuple(settings[k] for k in FIELDS) + (cfg.env_config(),)
        memo = getattr(self, "_preset_memo", None)
        names = tuple(p.name for p in self.presets())
        if memo is not None and memo[0] == key and memo[1] == names:
            return memo[2]
        shown = self.effective(settings)
        found = ""
        for preset in self.presets():
            if self.effective(dict(settings, **preset.changes())) == shown:
                found = preset.name
                break
        self._preset_memo = (key, names, found)
        return found

    def find_preset(self, name: str) -> presets_mod.Preset:
        for preset in self.presets():
            if preset.name == name:
                return preset
        known = ", ".join(p.name for p in self.presets())
        raise CommandError(f"No colour preset '{name}' (presets: {known})")

    # ---- Changes ---------------------------------------------------------------------------

    def changed(self) -> None:
        self._memo = None
        self._counts = None
        self._preset_memo = None
        self.session.events.emit(CHANGED, {})

    def write(self, changes: dict[str, str]) -> None:
        """Change the settings in effect: the board's when it has its own (undoable), else your
        preferences (also the starting point of boards saved with their settings later)."""
        scene = self.scene_settings()
        if scene is not None:
            scene.update(changes)
            self.session.scene.set_plugin_data(KEY, scene)
        else:
            for name, value in changes.items():
                self.prefs.setValue(name, value)
            self._prefs = None
        self.changed()

    def save_with_scene(self, on: bool) -> None:
        if on and not self.saved_with_scene():
            self.session.scene.set_plugin_data(KEY, self.preferences())
        elif not on and self.saved_with_scene():
            self.session.scene.set_plugin_data(KEY, None)
        self.changed()


def activate(ctx: Any) -> None:
    session = ctx.session
    api = ColorApi(session, ctx.settings)
    # Tracked first, so disposed last: once the service is gone, EXRs go back to plain sRGB.
    ctx.track(lambda: session.events.emit(CHANGED, {}))
    ctx.provide_service("color", api)
    # Pending until the effects plugin declares the point; gone with this plugin.
    LUT_EFFECT.plugin = ctx.plugin_id
    ctx.contribute("effects.types", LUT_EFFECT)

    for type_name in COLOR_TYPES:
        ctx.extend_node_type(type_name, IMAGE_COLOR_ATTRS)
    ctx.extend_node_type(BACKDROP_TYPE, BACKDROP_LOOK_ATTRS)

    # Studio plugins: colour presets and board rules of their own (shown as theirs, read-only).
    ctx.declare_extension_point(PRESETS_POINT, "{name: {field: value}} or [Preset], or a callable returning "
                                               "one: colour presets (fields as ocio.preset_save stores them)")
    ctx.declare_extension_point(RULES_POINT, "[{pattern, colorspace, role}], or a callable returning one: board "
                                             "rules tried after the board's own (see ocio.set_rules)")
    for point in (PRESETS_POINT, RULES_POINT):
        ctx.track(session.extensions.watch(point, api.changed))

    def need_config() -> Any:
        config = api.config()
        if config is None:
            raise CommandError(api.error or "OpenColorIO isn't installed (Image → Install OCIO Support…)")
        return config

    def set_color(mode: str | None = None, config: str | None = None, display: str | None = None,
                  view: str | None = None, look: str | None = None, input: str | None = None,  # noqa: A002
                  lut: str | None = None, lut_mode: str | None = None, lut_space: str | None = None,
                  apply_view_to: str | None = None, lut_on_display: bool | None = None) -> dict[str, str]:
        """Change how EXRs are shown: mode ("builtin" sRGB or "ocio"), config (a path, "ocio://…",
        or "" for $OCIO / the built-in ACES config), display, view, look ("" = none), the board's
        default input colour space (for images no board rule or config file rule names; "" =
        none), and the board's LUT: lut (a
        .cube or other LUT file, "" = none), lut_mode ("after_view": on top of the view;
        "replace_view": from lut_space through the LUT, no view) and lut_space. apply_view_to:
        "scene" (EXRs and other scene images) or "all" (every image, JPEGs and PNGs too);
        lut_on_display: the board's LUT grades display images too."""
        changes: dict[str, str] = {}
        if mode is not None:
            if mode not in MODES:
                raise CommandError(f"mode must be one of {', '.join(MODES)}")
            changes["mode"] = mode
        if config is not None:
            config = str(config).strip()
            if config:
                if not api.available():
                    raise CommandError("OpenColorIO isn't installed (Image → Install OCIO Support…)")
                try:
                    cfg.load_config(config)
                except ValueError as exc:
                    raise CommandError(str(exc)) from exc
            changes["config"] = config
            # Another config: its own display and view defaults unless given too.
            changes.setdefault("display", "")
            changes.setdefault("view", "")
            changes.setdefault("look", "")
            changes.setdefault("input", "")
        if any(v is not None for v in (display, view, look, input)):
            current = dict(api.settings(), **changes)
            ocio = need_config() if config is None else cfg.load_config(api.config_spec(current))
            if display is not None:
                if display and display not in cfg.displays(ocio):
                    raise CommandError(f"No display '{display}' (displays: {', '.join(cfg.displays(ocio))})")
                changes["display"] = display
                if view is None:
                    changes["view"] = ""  # that display's default view
            if view is not None:
                shown = changes.get("display", current["display"]) or ocio.getDefaultDisplay()
                if view and view not in cfg.views(ocio, shown):
                    raise CommandError(f"Display '{shown}' has no view '{view}' "
                                       f"(views: {', '.join(cfg.views(ocio, shown))})")
                changes["view"] = view
            if look is not None:
                if look and look not in cfg.looks(ocio):
                    raise CommandError(f"No look '{look}'")
                changes["look"] = look
            if input is not None:
                if input and not cfg.has_colorspace(ocio, input):
                    raise CommandError(f"No colour space '{input}'")
                changes["input"] = input
        if lut_mode is not None:
            if lut_mode not in cfg.LUT_MODES:
                raise CommandError(f"lut_mode must be one of {', '.join(cfg.LUT_MODES)}")
            changes["lut_mode"] = lut_mode
        if lut_space is not None:
            changes["lut_space"] = str(lut_space)
        if apply_view_to is not None:
            if apply_view_to not in cfg.APPLY_VIEW_TO:
                raise CommandError(f"apply_view_to must be one of {', '.join(cfg.APPLY_VIEW_TO)}")
            changes["apply_view_to"] = apply_view_to
        if lut_on_display is not None:
            changes["lut_on_display"] = "1" if flag(lut_on_display) else ""
        if lut is not None:
            changes["lut"] = str(lut).strip()
            if changes["lut"] and mode is None:
                changes["mode"] = "ocio"  # a LUT needs OCIO
        if any(changes.get(k) for k in ("lut", "lut_space")) or "lut_mode" in changes:
            current = dict(api.settings(), **changes)
            if current["lut"]:
                if not api.available():
                    raise CommandError("OpenColorIO isn't installed (Image \u2192 Install OCIO Support\u2026)")
                variables = cfg.context_pairs(current.get("context", ""))
                try:
                    ocio = cfg.load_config(api.config_spec(current))
                    cfg.make_lut(ocio, current["lut"], current["lut_mode"], current["lut_space"], variables)
                except ValueError as exc:
                    # "$SHOT" may only resolve inside a backdrop that sets it: the panel says if it doesn't.
                    if "$" not in cfg.expand_path(current["lut"], variables) or "not found" not in str(exc):
                        raise CommandError(str(exc)) from exc
        if changes:
            api.write(changes)
        return api.settings()

    def save_with_board(on: bool = True) -> bool:
        """Save the colour settings with this board (on) or use your preferences (off)."""
        api.save_with_scene(bool(on))
        return api.saved_with_scene()

    def info() -> dict[str, Any]:
        """The colour settings in effect, where they come from, and the display shown."""
        settings = api.settings()
        display = api.display()
        return {
            **settings,
            "source": "board" if api.saved_with_scene() else "preferences",
            "config_used": display.config_spec if display is not None else "",
            "display_used": display.display if display is not None else "",
            "view_used": display.view if display is not None else "",
            "hdr_display": bool(display is not None and display.hdr),
            "lut_used": display.lut.path if display is not None and display.lut is not None else "",
            "preset": api.current_preset(),
            "available": api.available(),
            "error": api.error,
        }

    def colorspaces() -> list[str]:
        """The colour spaces of the OCIO config in effect."""
        return [name for name, _family in cfg.colorspaces(need_config())]

    def displays() -> dict[str, list[str]]:
        """The displays of the OCIO config in effect and their views."""
        ocio = need_config()
        return {name: cfg.views(ocio, name) for name in cfg.displays(ocio)}

    def looks() -> list[str]:
        """The looks of the OCIO config in effect."""
        return cfg.looks(need_config())

    def reload() -> None:
        """Read the OCIO config and LUT files again (after editing them)."""
        cfg.forget_configs()
        for hook in list(api.reload_hooks):
            hook()
        api.changed()

    def presets() -> list[dict[str, Any]]:
        """The colour presets (built-in, the studio's $PIXELREF_COLOR_PRESETS, yours), the current one marked."""
        current = api.current_preset()
        return [dict(p.as_dict(), current=p.name == current) for p in api.presets()]

    def preset_apply(name: str) -> str:
        """Show the board through the colour preset ``name``."""
        preset = api.find_preset(name)
        changes = preset.changes()
        if changes.get("mode") == "ocio" and not api.available():
            raise CommandError("OpenColorIO isn't installed (Image \u2192 Install OCIO Support\u2026)")
        api.write(changes)
        return preset.name

    def preset_save(name: str) -> str:
        """Save the colour settings in effect as your preset ``name`` (replacing one of that name)."""
        name = str(name or "").strip()
        if not name:
            raise CommandError("A preset needs a name")
        settings = api.settings()
        values = {"mode": "builtin"} if settings["mode"] == "builtin" else \
            {k: settings[k] for k in presets_mod.FIELDS if settings.get(k)}
        user = presets_mod.read_user(api.prefs)
        user[name] = values
        presets_mod.write_user(api.prefs, user)
        api.changed()
        return name

    def preset_delete(name: str) -> str:
        """Delete your colour preset ``name`` (built-in and studio ones can't be deleted)."""
        user = presets_mod.read_user(api.prefs)
        if name not in user:
            preset = api.find_preset(name)
            raise CommandError(f"'{preset.name}' is a {preset.source} preset: it can't be deleted")
        del user[name]
        presets_mod.write_user(api.prefs, user)
        api.changed()
        return name

    def preset_cycle(step: int = 1) -> str:
        """Show the board through the next colour preset (``step`` -1: the previous one). Returns its name."""
        names = [p.name for p in api.presets()]
        current = api.current_preset()
        if current in names:
            index = (names.index(current) + int(step)) % len(names)
        else:
            index = 0 if int(step) > 0 else len(names) - 1
        for offset in range(len(names)):  # skip presets that can't apply here (OCIO missing)
            name = names[(index + offset * (1 if int(step) > 0 else -1)) % len(names)]
            try:
                return preset_apply(name)
            except CommandError:
                continue
        raise CommandError("No colour preset can be applied")

    def image_targets(nodes: Any) -> list[str]:
        scene = session.scene
        names = session.selection.names if nodes is None else [
            scene.resolve(n) for n in ([nodes] if isinstance(nodes, str) else nodes)]
        found = [n for n in names if scene.get_node(n).node_type in COLOR_TYPES]
        if not found:
            raise CommandError("Select an image or sequence")
        return found

    def set_image_color(nodes: Any = None, role: str | None = None, colorspace: str | None = None,
                        lut: str | None = None, lut_mode: str | None = None,
                        lut_space: str | None = None) -> list[str]:
        """Change how images (any format) are colour-managed: role ("auto", "scene": through the
        view and LUT, "display": a finished picture), input colorspace of a scene image ("" = the
        default), and LUT ("" = the board's, "none" = no LUT, or a LUT file) with lut_mode and
        lut_space. On a backdrop the LUT is the look of the images inside it that set none of their
        own. Default: the selected images, sequences and backdrops."""
        if role is not None and role not in cfg.ROLES:
            raise CommandError(f"role must be one of {', '.join(cfg.ROLES)}")
        if lut_mode is not None and lut_mode not in cfg.LUT_MODES:
            raise CommandError(f"lut_mode must be one of {', '.join(cfg.LUT_MODES)}")
        if lut:
            lut = str(lut).strip()
            expanded = cfg.expand_path(lut, cfg.context_pairs(api.settings().get("context", "")))
            if lut != cfg.NO_LUT and "$" not in expanded and not os.path.isfile(expanded):
                raise CommandError(f"LUT not found: {lut}")
        if colorspace or lut_space:
            ocio = need_config()
            for space in (colorspace, lut_space):
                if space and not cfg.has_colorspace(ocio, space):
                    raise CommandError(f"The OCIO config has no colour space '{space}'")
        names = grade_targets(nodes)
        defaults = {a.name: a.default for a in IMAGE_COLOR_ATTRS}
        values = {"color_role": role, "colorspace": colorspace, "lut": lut, "lut_mode": lut_mode,
                  "lut_space": lut_space}
        scene = session.scene
        images = [n for n in names if scene.get_node(n).node_type in COLOR_TYPES]
        if not images and (role is not None or colorspace is not None):
            raise CommandError("A backdrop has a LUT and a grade for the images inside it, not a role or "
                               "input colour space: set those on the images")
        for name in names:
            attrs = scene.get_node(name).attrs
            image = name in images
            for attr, value in values.items():
                if value is None or (not image and attr not in LOOK_ATTR_NAMES):
                    continue
                if str(attrs.get(attr, defaults[attr]) or "") != str(value):
                    scene.set_attr(name, attr, str(value))
        return names

    def rules() -> list[dict[str, str]]:
        """The board rules in effect, in the order they're tried: pattern (a glob on the file name,
        or on the path when it has a "/"), colorspace and/or role, and source (the plugin that
        contributed it; none for the board's own)."""
        return [dict(r.values(), **({"source": r.source} if r.source else {})) for r in api.rules()]

    def set_rules(rules: Any) -> list[dict[str, str]]:
        """Replace the board's own rules: a list of {"pattern": "*_logc4.*", "colorspace": "ARRI LogC4",
        "role": "scene"} (colorspace and/or role; role "scene" or "display"), tried in order before the
        board's default input and the config's file rules; an image's own setting still wins. Saved
        with the board's other colour settings. [] removes them."""
        if isinstance(rules, str):
            try:
                rules = json.loads(rules) if rules.strip() else []
            except ValueError:
                raise CommandError("rules must be a list of {pattern, colorspace, role}") from None
        if not isinstance(rules, (list, tuple)):
            raise CommandError("rules must be a list of {pattern, colorspace, role}")
        for entry in rules:
            if not isinstance(entry, dict) or not str(entry.get("pattern", "") or "").strip():
                raise CommandError(f"A rule needs a pattern: {entry!r}")
            role = str(entry.get("role", "") or "")
            if role and role not in (cfg.SCENE, cfg.DISPLAY):
                raise CommandError(f"A rule's role is scene or display, not '{role}'")
            if not role and not str(entry.get("colorspace", "") or ""):
                raise CommandError(f"A rule needs a colorspace or a role: {entry!r}")
        spaces = [str(e.get("colorspace", "") or "") for e in rules if e.get("colorspace")]
        if spaces:
            ocio = need_config()
            for space in spaces:
                if not cfg.has_colorspace(ocio, space):
                    raise CommandError(f"The OCIO config has no colour space '{space}'")
        text = cfg.rules_text(rules)
        if text != api.settings().get("rules", ""):
            api.write({"rules": text})
        return rules_command()

    rules_command = rules

    def context(nodes: Any = None) -> dict[str, str]:
        """The OCIO context variables in effect: the board's, or with nodes (one image or backdrop)
        what that image is shown with (its backdrops' on top of the board's)."""
        display = api.display()
        board = dict(display.context) if display is not None else dict(cfg.context_pairs(
            api.settings().get("context", "")))
        if nodes is None:
            return board
        name = session.scene.resolve(nodes if isinstance(nodes, str) else list(nodes)[0])
        node = session.scene.get_node(name)
        attrs = api.effective_attrs(name, node.attrs)
        own = dict(cfg.context_pairs(node.attrs.get("ocio_context"))) if node.node_type not in COLOR_TYPES else {}
        return {**board, **dict(cfg.context_pairs(attrs.get("_context"))), **own}

    def set_context(variables: Any = None, nodes: Any = None, **named: str) -> dict[str, str]:
        """Set OCIO context variables, e.g. set_context(SHOT="010"): a LUT path or the config can
        use $SHOT, so per-shot LUTs resolve. Without nodes: the board's (saved with its colour
        settings; they win over the environment's). With nodes: backdrops, for the images inside
        them. A variable set to "" is removed; variables={} removes them all."""
        values = dict(cfg.context_pairs(variables)) if variables is not None else None
        for key, value in named.items():
            if not str(key).isidentifier():
                raise CommandError(f"'{key}' isn't a variable name")
        if nodes is None:
            current = {} if values is not None else dict(cfg.context_pairs(api.settings().get("context", "")))
            current.update(values or {})
            current.update({k: str(v) for k, v in named.items()})
            text = json.dumps(dict(cfg.context_pairs(current))) if cfg.context_pairs(current) else ""
            if text != api.settings().get("context", ""):
                api.write({"context": text})
            return context()
        scene = session.scene
        names = [n for n in grade_targets(nodes) if scene.get_node(n).node_type not in COLOR_TYPES]
        if not names:
            raise CommandError("Context variables go on backdrops (for the images inside) or the board")
        for name in names:
            attrs = scene.get_node(name).attrs
            current = {} if values is not None else dict(cfg.context_pairs(attrs.get("ocio_context")))
            current.update(values or {})
            current.update({k: str(v) for k, v in named.items()})
            value = dict(cfg.context_pairs(current)) or None
            if attrs.get("ocio_context") != value:
                scene.set_attr(name, "ocio_context", value)
        return context(names[0])

    def grade_targets(nodes: Any) -> list[str]:
        scene = session.scene
        names = session.selection.names if nodes is None else [
            scene.resolve(n) for n in ([nodes] if isinstance(nodes, str) else nodes)]
        found = [n for n in names if api.holds_look(scene.get_node(n))]
        if not found:
            raise CommandError("Select an image, sequence or backdrop")
        return found

    def set_grade(nodes: Any = None, slope: Any = None, offset: Any = None, power: Any = None,
                  sat: float | None = None, space: str | None = None, file: str | None = None) -> list[str]:
        """Grade images (and backdrops: everything inside them) with an ASC CDL: slope, offset and
        power (a number or [r, g, b]) and sat; values left out keep what the node has. file: read
        slope/offset/power/sat from a .cdl/.cc/.ccc file first. space: the colour space to grade in
        ("" = the config's color_timing role for scene images, the image's own values for display
        images). Default: the selection."""
        base: dict[str, Any] = {}
        if file:
            try:
                base = cfg.read_cdl_file(str(file)).values()
            except ValueError as exc:
                raise CommandError(str(exc)) from None
        if space:
            ocio = need_config()
            if not cfg.has_colorspace(ocio, space):
                raise CommandError(f"The OCIO config has no colour space '{space}'")
        given = {"slope": slope, "offset": offset, "power": power}
        for key, value in given.items():
            if value is not None and cfg.triple(value, ()) == ():
                raise CommandError(f"{key} must be a number or three numbers")
        if sat is not None:
            try:
                sat = float(sat)
            except (TypeError, ValueError):
                raise CommandError("sat must be a number") from None
        names = grade_targets(nodes)
        scene = session.scene
        for name in names:
            attrs = scene.get_node(name).attrs
            current = dict(base or (attrs.get("cdl") if isinstance(attrs.get("cdl"), dict) else {}))
            for key, value in given.items():
                if value is not None:
                    current[key] = list(cfg.triple(value, ()))
            if sat is not None:
                current["sat"] = sat
            grade = cfg.cdl_from(current)
            value = grade.values() if grade is not None else None
            if attrs.get("cdl") != value:
                scene.set_attr(name, "cdl", value)
            if space is not None and str(attrs.get("grade_space", "") or "") != str(space):
                scene.set_attr(name, "grade_space", str(space))
        return names

    def clear_grade(nodes: Any = None) -> list[str]:
        """Remove the CDL grade of images or backdrops (default: the selection)."""
        names = grade_targets(nodes)
        scene = session.scene
        for name in names:
            attrs = scene.get_node(name).attrs
            if attrs.get("cdl") is not None:
                scene.set_attr(name, "cdl", None)
            if attrs.get("grade_space"):
                scene.set_attr(name, "grade_space", "")
        return names

    def image_color(node: str) -> dict[str, Any]:
        """How colour management treats an image: its role and why, input colour space, LUT, its
        embedded ICC profile (``profile``), and what is done to it (``managed`` False: shown exactly
        as decoded)."""
        name = session.scene.resolve(node)
        return api.describe_image(session.scene.get_node(name))

    labels = {"mode": "Colour mode", "config": "OCIO config", "display": "Display", "view": "View",
              "look": "Look", "input": "Input colour space", "lut": "LUT", "lut_mode": "LUT mode",
              "lut_space": "LUT input colour space", "apply_view_to": "Apply view to",
              "lut_on_display": "LUT on display images"}

    def set_label(*args: Any, **kwargs: Any) -> str:
        return labels.get(next(iter(kwargs)), "Colour settings") if len(kwargs) == 1 and not args \
            else "Colour settings"

    ctx.command("set", set_color, alias="color_set", label=set_label)
    ctx.command("save_with_board", save_with_board, label="Save colour settings with board")
    ctx.command("info", info, alias="color_info", undoable=False, echo=False)
    ctx.command("colorspaces", colorspaces, undoable=False, echo=False)
    ctx.command("displays", displays, undoable=False, echo=False)
    ctx.command("looks", looks, undoable=False, echo=False)
    ctx.command("reload", reload, undoable=False)
    ctx.command("presets", presets, undoable=False, echo=False)
    ctx.command("preset_apply", preset_apply, alias="color_preset", label="Colour preset")
    ctx.command("preset_save", preset_save, undoable=False)
    ctx.command("preset_delete", preset_delete, undoable=False)
    ctx.command("preset_cycle", preset_cycle, label="Colour preset")
    ctx.command("set_image_color", set_image_color, alias="color_set_image", label="Image colour")
    ctx.command("image_color", image_color, undoable=False, echo=False)
    ctx.command("rules", rules, alias="color_rules", undoable=False, echo=False)
    ctx.command("set_rules", set_rules, alias="color_set_rules", label="Colour rules")
    ctx.command("context", context, alias="color_context", undoable=False, echo=False)
    ctx.command("set_context", set_context, alias="color_set_context", label="Colour context")
    ctx.command("set_grade", set_grade, alias="color_grade", label="Grade")
    ctx.command("clear_grade", clear_grade, label="Clear grade")

    def sample(node: str, x: int, y: int) -> dict[str, Any]:
        """The stored value of an image pixel (x, y in its own pixels from the top-left): in the
        image's colour space ("space", "value": RGBA) and in the working scene-linear space
        ("linear_space", "linear"), next to what the board shows."""
        name = session.scene.resolve(node)
        found = api.sample(session.scene.get_node(name), int(x), int(y))
        if found is None:
            raise CommandError(f"No pixel at {x}, {y} in {name}")
        return found

    ctx.command("sample", sample, alias="color_sample", undoable=False, echo=False)

    # Opening a board, undo and redo can change its colour settings.
    ctx.on("document.replaced", lambda _e: api.changed())


def activate_ui(ui: Any) -> None:
    from .ui import activate_ocio_ui

    activate_ocio_ui(ui)
