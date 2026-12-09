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
space (the EXR plugin's ``colorspace`` attribute); the board has a default
(``input``); left empty, the config's file rules decide (else its scene_linear role).

Needs the ``opencolorio`` and ``numpy`` Python packages (``plugin.toml``). They
ship with pixelRef; a source install missing them can add them with
Image → Install OCIO Support….
"""

from __future__ import annotations

from typing import Any

from pixelref.plugin_api import Attr, CommandError
from pixelref.plugin_api.contracts import EffectType

from . import config as cfg
from . import presets as presets_mod

KEY = "ocio"  # scene plugin data
MODES = ("builtin", "ocio")
FIELDS = ("mode", "config", "display", "view", "look", "input", "lut", "lut_mode", "lut_space")
CHANGED = "ocio.changed"  # session event: the display settings may have changed


class LutEffectType(EffectType):
    """The *LUT (.cube)* effect: its resolved parameters carry the LUT file's (modification time,
    size), so the effect cache key changes when the file is edited (no stamp stored in the scene)."""

    def resolved(self, params: dict[str, Any]) -> dict[str, Any]:
        values = super().resolved(params)
        values["_file"] = list(cfg.file_stamp(cfg.expand_path(str(values.get("path", "") or ""))) or ())
        return values


LUT_EFFECT = LutEffectType("lut", "LUT (.cube)", (
    Attr("path", "path", "", label="LUT file",
         doc="A .cube LUT (Resolve / Adobe format); ~ and $VARS work. Applied to the picture's display colours"),
), category="Color", doc="Grade the picture through a .cube LUT file")


def default_settings() -> dict[str, str]:
    return {"mode": "ocio", "config": "", "display": "", "view": "",
            "look": "", "input": "", "lut": "", "lut_mode": cfg.AFTER_VIEW, "lut_space": ""}


class ColorApi:
    """The board's colour settings and the display to show EXRs through (service ``"color"``)."""

    def __init__(self, session: Any, settings: Any) -> None:
        self.session = session
        self.prefs = settings  # ctx.settings (plugins/ocio/…)
        self._prefs: dict[str, str] | None = None  # cached: read on every image lookup
        self._memo: tuple[tuple, Any, str] | None = None  # (settings, Display | None, error)
        self._available: bool | None = None
        self.error = ""  # why the OCIO display couldn't be made ("" when fine)
        self.reload_hooks: list[Any] = []  # run by ocio.reload (e.g. redrawing the LUT effects)

    # ---- Settings ------------------------------------------------------------------------

    def preferences(self) -> dict[str, str]:
        if self._prefs is None:
            prefs = default_settings()
            for name in FIELDS:
                stored = self.prefs.value(name, None)
                if stored is not None:
                    prefs[name] = str(stored)
            if prefs["mode"] not in MODES:
                prefs["mode"] = "builtin"
            if prefs["lut_mode"] not in cfg.LUT_MODES:
                prefs["lut_mode"] = cfg.AFTER_VIEW
            self._prefs = prefs
        return dict(self._prefs)

    def scene_settings(self) -> dict[str, str] | None:
        """The board's own colour settings, or None when it uses your preferences."""
        data = self.session.scene.plugin_data.get(KEY)
        if not isinstance(data, dict):
            return None
        settings = default_settings()
        settings.update({k: str(v) for k, v in data.items() if k in FIELDS and v is not None})
        if settings["mode"] not in MODES:
            settings["mode"] = "builtin"
        if settings["lut_mode"] not in cfg.LUT_MODES:
            settings["lut_mode"] = cfg.AFTER_VIEW
        return settings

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
                settings["lut"], settings["lut_mode"], settings["lut_space"])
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

    # ---- Presets ---------------------------------------------------------------------------

    def presets(self) -> list[presets_mod.Preset]:
        return presets_mod.all_presets(self.prefs)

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
                settings.get("lut_space", "") if mode == cfg.REPLACE_VIEW else "")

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

    def need_config() -> Any:
        config = api.config()
        if config is None:
            raise CommandError(api.error or "OpenColorIO isn't installed (Image → Install OCIO Support…)")
        return config

    def set_color(mode: str | None = None, config: str | None = None, display: str | None = None,
                  view: str | None = None, look: str | None = None, input: str | None = None,  # noqa: A002
                  lut: str | None = None, lut_mode: str | None = None, lut_space: str | None = None
                  ) -> dict[str, str]:
        """Change how EXRs are shown: mode ("builtin" sRGB or "ocio"), config (a path, "ocio://…",
        or "" for $OCIO / the built-in ACES config), display, view, look ("" = none), the board's
        default input colour space ("" = from the config's file rules), and the board's LUT: lut (a
        .cube or other LUT file, "" = none), lut_mode ("after_view": on top of the view;
        "replace_view": from lut_space through the LUT, no view) and lut_space."""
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
        if lut is not None:
            changes["lut"] = str(lut).strip()
            if changes["lut"] and mode is None:
                changes["mode"] = "ocio"  # a LUT needs OCIO
        if any(changes.get(k) for k in ("lut", "lut_space")) or "lut_mode" in changes:
            current = dict(api.settings(), **changes)
            if current["lut"]:
                if not api.available():
                    raise CommandError("OpenColorIO isn't installed (Image \u2192 Install OCIO Support\u2026)")
                try:
                    ocio = cfg.load_config(api.config_spec(current))
                    cfg.make_lut(ocio, current["lut"], current["lut_mode"], current["lut_space"])
                except ValueError as exc:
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

    labels = {"mode": "Colour mode", "config": "OCIO config", "display": "Display", "view": "View",
              "look": "Look", "input": "Input colour space", "lut": "LUT", "lut_mode": "LUT mode",
              "lut_space": "LUT input colour space"}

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

    # Opening a board, undo and redo can change its colour settings.
    ctx.on("document.replaced", lambda _e: api.changed())


def activate_ui(ui: Any) -> None:
    from .ui import activate_ocio_ui

    activate_ocio_ui(ui)
