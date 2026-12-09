"""OpenColorIO configs and processors (no Qt; safe on any thread).

What the board shows of a linear image is decided by a :class:`Display`: an
OCIO config plus the display, view and (optional) look to show through. It is
an immutable snapshot: the image plugin decodes on worker threads with the
snapshot taken when the image was opened, so changing the settings never
touches a decode in flight (it makes new decodes instead; see ``key``).

A :class:`Lut` (a LUT file: ``.cube`` and every other format OCIO reads) can
go with it, in one of two modes:

* ``after_view``: input → display / view (+ look) → LUT, a display-referred
  look on top of the view (OCIO's "display CC");
* ``replace_view``: input → the LUT's own input colour space (+ look) → LUT,
  the LUT making the display picture itself (a show LUT from log, say).

The board has one (``Display.lut``); an image can use its own or none
(:meth:`Display.resolve_lut`).

Configs are loaded once per (spec, modification time) and processors once per
(config, input colour space, display, view, look, LUT and its file stamp).
Both are safe to share across threads (OCIO 2 guarantees it for
``Config.getProcessor`` and ``CPUProcessor.apply*``).
"""

from __future__ import annotations

import logging
import os
import threading
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any

log = logging.getLogger(__name__)

BUILTIN = "ocio://default"  # OCIO's built-in ACES CG config (OCIO 2.2+)
BUILTIN_CONFIGS = (
    ("ocio://default", "ACES CG (built-in)"),
    ("ocio://studio-config-latest", "ACES Studio (built-in)"),
)
PROCESSORS = 64  # processors kept (each is a few KB… to a few MB with LUTs)

AFTER_VIEW = "after_view"
REPLACE_VIEW = "replace_view"
LUT_MODES = (AFTER_VIEW, REPLACE_VIEW)
LUT_MODE_LABELS = {AFTER_VIEW: "After view", REPLACE_VIEW: "Instead of view"}
NO_LUT = "none"  # an image's ``lut`` attribute: no LUT, whatever the board has
LUT_EXTS = (".cube", ".3dl", ".csp", ".spi1d", ".spi3d", ".spimtx", ".clf", ".ctf", ".cdl", ".cc", ".ccc",
            ".lut", ".itx", ".look", ".mga", ".m3d", ".vf", ".hdl", ".cub", ".csv")
LUT_FILTER = ("LUT files (" + " ".join(f"*{ext}" for ext in LUT_EXTS) + ");;Cube LUTs (*.cube);;All files (*)")


def available() -> bool:
    """Whether PyOpenColorIO and numpy can be imported (looked up, not imported)."""
    import importlib
    import importlib.util

    importlib.invalidate_caches()  # packages installed a moment ago, into the live folder
    return all(importlib.util.find_spec(name) is not None for name in ("PyOpenColorIO", "numpy"))


def env_config() -> str:
    """The ``$OCIO`` environment variable (a studio's config), or ""."""
    return os.environ.get("OCIO", "").strip()


# ---- Configs ------------------------------------------------------------------------------------


_configs: dict[str, tuple[Any, Any]] = {}  # spec -> (mtime, config)
_generation = [0]  # bumped by forget_configs: displays made after a reload decode again
_configs_lock = threading.Lock()


def _mtime(spec: str) -> Any:
    if spec.startswith("ocio://"):
        return 0
    try:
        return os.stat(spec).st_mtime_ns
    except OSError:
        return None


def load_config(spec: str) -> Any:
    """The OCIO config at ``spec`` (a path or ``ocio://…``), reloaded when the file changes.

    Raises ``ValueError`` with a readable message when it can't be loaded.
    """
    import PyOpenColorIO as ocio

    spec = str(spec or BUILTIN)
    mtime = _mtime(spec)
    if mtime is None:
        raise ValueError(f"OCIO config not found: {spec}")
    with _configs_lock:
        cached = _configs.get(spec)
        if cached is not None and cached[0] == mtime:
            return cached[1]
    try:
        config = ocio.Config.CreateFromFile(spec)
        config.validate()
    except Exception as exc:  # noqa: BLE001  (OCIO raises its own Exception type)
        raise ValueError(f"Couldn't load OCIO config {spec}: {exc}") from exc
    with _configs_lock:
        _configs[spec] = (mtime, config)
    return config


def forget_configs() -> None:
    with _configs_lock:
        _configs.clear()
    with _processors_lock:
        _processors.clear()
    with _luts_lock:
        _luts.clear()
    _generation[0] += 1
    clear_ocio_caches()


# ---- Facts about a config (for menus and validation) --------------------------------------------


def displays(config: Any) -> list[str]:
    return list(config.getDisplays())


def views(config: Any, display: str) -> list[str]:
    return list(config.getViews(display)) if display in displays(config) else []


def looks(config: Any) -> list[str]:
    return [look.getName() for look in config.getLooks()]


def colorspaces(config: Any) -> list[tuple[str, str]]:
    """(name, family) of the config's active colour spaces, in the config's order."""
    return [(cs.getName(), cs.getFamily() or "") for cs in config.getColorSpaces()]


def has_colorspace(config: Any, name: str) -> bool:
    return config.getColorSpace(name) is not None


def scene_linear(config: Any) -> str:
    """The config's ``scene_linear`` role (what CG renders are usually in), else its first space."""
    space = config.getColorSpace("scene_linear")
    if space is not None:
        return space.getName()
    names = list(config.getColorSpaceNames())
    return names[0] if names else ""


def colorspaces_by_family(config: Any) -> dict[str, list[str]]:
    """The config's active colour spaces grouped by family ("Other" for none), in the config's order."""
    groups: dict[str, list[str]] = {}
    for name, family in colorspaces(config):
        groups.setdefault(family or "Other", []).append(name)
    return groups


def rule_source(config: Any, path: str) -> tuple[str, str]:
    """(colour space, reason) the config's file rules give ``path``: reason ``"rule:<name>"``;
    the scene_linear role (``"scene_linear"``) when only the catch-all default rule matches (or
    there is no path, e.g. an embedded image)."""
    if path:
        try:
            if not config.filepathOnlyMatchesDefaultRule(path):
                found = config.getColorSpaceFromFilepath(path)
                name = found[0] if isinstance(found, tuple) else found  # (name, rule index) in newer bindings
                if name and config.getColorSpace(name) is not None:
                    rule = ""
                    if isinstance(found, tuple) and len(found) > 1:
                        try:
                            rule = str(config.getFileRules().getName(int(found[1])))
                        except Exception:  # noqa: BLE001
                            rule = ""
                    return str(name), f"rule:{rule}"
        except Exception:  # noqa: BLE001
            log.debug("OCIO file rules failed for %s", path, exc_info=True)
    return scene_linear(config), "scene_linear"


def input_from_rules(config: Any, path: str) -> str:
    """The colour space the config's file rules give ``path`` (see :func:`rule_source`)."""
    return rule_source(config, path)[0]


def describe_source(reason: str) -> str:
    """Words for a reason of :meth:`Display.input_source`."""
    if reason == "image":
        return "set on this image"
    if reason == "board":
        return "the board's default input"
    if reason.startswith("rule:"):
        name = reason[5:]
        return f"file rule \u201c{name}\u201d" if name else "the config's file rules"
    return "the config's scene_linear role"


# ---- LUTs -----------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Lut:
    """A LUT file and how to apply it (see the module docstring). ``stamp`` is the file's
    (modification time, size) when it was looked at: an edited file makes a new processor."""

    path: str
    mode: str = AFTER_VIEW
    space: str = ""  # replace_view: the colour space the LUT expects
    stamp: tuple = ()

    @property
    def key(self) -> tuple:
        return (self.path, self.stamp, self.mode, self.space)

    @property
    def name(self) -> str:
        return os.path.basename(self.path)

    def describe(self) -> str:
        if self.mode == REPLACE_VIEW:
            return f"{self.name} (instead of view, from {self.space})"
        return f"{self.name} (after view)"


def expand_path(path: str) -> str:
    """``path`` with ``~`` and ``$VARS`` expanded (a board can point at ``$SHOW/luts/show.cube``)."""
    path = str(path or "").strip()
    return os.path.normpath(os.path.expandvars(os.path.expanduser(path))) if path else ""


def file_stamp(path: str) -> tuple | None:
    try:
        stat = os.stat(path)
    except OSError:
        return None
    return (stat.st_mtime_ns, stat.st_size)


_luts: dict[tuple, Any] = {}  # (config cache id, path, stamp) -> True | error message
_luts_lock = threading.Lock()
_lut_stamps: dict[str, tuple] = {}  # path -> the stamp last seen


def clear_ocio_caches() -> None:
    """OCIO keeps the LUT files it read by path, edited or not: forget them."""
    try:
        import PyOpenColorIO as ocio

        ocio.ClearAllCaches()
    except Exception:  # noqa: BLE001
        log.debug("OCIO ClearAllCaches failed", exc_info=True)


def make_lut(config: Any, path: str, mode: str = AFTER_VIEW, space: str = "") -> Lut:
    """A checked :class:`Lut` (the file exists, OCIO reads it, the replace_view space is in
    ``config``). Raises ``ValueError`` with a readable message otherwise."""
    import PyOpenColorIO as ocio

    resolved = expand_path(path)
    stamp = file_stamp(resolved) if resolved else None
    if stamp is None:
        raise ValueError(f"LUT not found: {path}")
    mode = mode if mode in LUT_MODES else AFTER_VIEW
    if mode == REPLACE_VIEW:
        if not space:
            raise ValueError(f"LUT {os.path.basename(resolved)}: choose the colour space it expects "
                             "(\u201cInstead of view\u201d needs one)")
        if not has_colorspace(config, space):
            raise ValueError(f"LUT {os.path.basename(resolved)}: no colour space '{space}' in the config")
    key = (str(config.getCacheID()), resolved, stamp)
    with _luts_lock:
        checked = _luts.get(key)
        edited = _lut_stamps.get(resolved, stamp) != stamp
        _lut_stamps[resolved] = stamp
    if edited:
        clear_ocio_caches()  # else OCIO goes on using the file as it was
    if checked is None:
        try:
            config.getProcessor(ocio.FileTransform(src=resolved, interpolation=ocio.INTERP_BEST))
            checked = True
        except Exception as exc:  # noqa: BLE001
            checked = f"Couldn't read the LUT {os.path.basename(resolved)}: {exc}"
        with _luts_lock:
            _luts[key] = checked
    if checked is not True:
        raise ValueError(str(checked))
    return Lut(resolved, mode, space if mode == REPLACE_VIEW else "", stamp)


# ---- The display snapshot ------------------------------------------------------------------------


BOARD = object()  # Display.apply / processor: "the board's LUT"


@dataclass(frozen=True)
class Display:
    """How to show linear pixels: config + display + view (+ look) and the board's default input.

    ``key`` identifies it for the image cache (different keys decode separately).
    """

    config_spec: str
    cache_id: str
    display: str
    view: str
    look: str = ""
    input: str = ""  # the board's default input colour space; "" = from the config's file rules
    lut: Lut | None = None  # the board's LUT
    config: Any = field(default=None, compare=False, hash=False, repr=False)
    lut_error: str = field(default="", compare=False)  # why the board's LUT was left out
    generation: int = 0  # of forget_configs (a reload re-reads every image's LUT file)

    @property
    def key(self) -> tuple:
        return ("ocio", self.cache_id, self.display, self.view, self.look, self.input,
                self.lut.key if self.lut is not None else (), self.generation)

    def input_source(self, colorspace: str, path: str = "") -> tuple[str, str]:
        """(input colour space, reason) of an image: its own (``"image"``), else the board default
        (``"board"``), else the config's file rules (``"rule:<name>"`` / ``"scene_linear"``)."""
        if colorspace and has_colorspace(self.config, colorspace):
            return colorspace, "image"
        if self.input and has_colorspace(self.config, self.input):
            return self.input, "board"
        return rule_source(self.config, path)

    def input_for(self, colorspace: str, path: str = "") -> str:
        """The input colour space of an image: its own, else the board default, else the file rules."""
        return self.input_source(colorspace, path)[0]

    def resolve_lut(self, own: str = "", mode: str = "", space: str = "") -> tuple[Lut | None, str]:
        """(LUT, error) for an image whose ``lut`` attribute is ``own``: "" = the board's,
        ``"none"`` = no LUT, else that file (with ``mode`` and ``space``). A LUT that can't be
        used is left out, with the reason."""
        own = str(own or "").strip()
        if not own:
            return self.lut, ""
        if own == NO_LUT:
            return None, ""
        try:
            return make_lut(self.config, own, mode or AFTER_VIEW, space), ""
        except ValueError as exc:
            return None, str(exc)

    def lut_for(self, own: str = "", mode: str = "", space: str = "") -> Lut | None:
        return self.resolve_lut(own, mode, space)[0]

    def luma_coefs(self) -> tuple[float, float, float]:
        coefs = list(self.config.getDefaultLumaCoefs())
        return (float(coefs[0]), float(coefs[1]), float(coefs[2])) if len(coefs) == 3 else (0.2126, 0.7152, 0.0722)

    def processor(self, input_space: str, lut: Any = BOARD) -> Any:
        """The CPU processor taking ``input_space`` to this display/view (cached), with ``lut``
        (default: the board's; None: no LUT)."""
        return processor(self, input_space, self.lut if lut is BOARD else lut)

    def apply(self, rgba: Any, input_space: str, lut: Any = BOARD) -> Any:
        """``rgba`` (H×W×4 float32, straight alpha) through the display transform (and ``lut``,
        default the board's), in place; returns it."""
        import numpy as np

        if rgba.dtype != np.float32 or not rgba.flags.c_contiguous:
            rgba = np.ascontiguousarray(rgba, dtype=np.float32)
        alpha = rgba[..., 3].copy()  # views can touch alpha; the board shows it raw
        self.processor(input_space, lut).applyRGBA(rgba)
        rgba[..., 3] = alpha
        return rgba


def make_display(spec: str, display: str = "", view: str = "", look: str = "", input: str = "",  # noqa: A002
                 lut: str = "", lut_mode: str = "", lut_space: str = "") -> Display:
    """A :class:`Display` for config ``spec``; an unknown display, view or look falls back to the
    config's defaults (a board made with another config still shows). A LUT that can't be used
    is left out, the reason in ``lut_error``. Raises ``ValueError`` when the config can't be loaded."""
    config = load_config(spec)
    all_displays = displays(config)
    if display not in all_displays:
        display = config.getDefaultDisplay()
    all_views = views(config, display)
    if view not in all_views:
        view = config.getDefaultView(display)
    if look and look not in looks(config):
        look = ""
    if input and not has_colorspace(config, input):
        input = ""  # noqa: A001
    board_lut, lut_error = None, ""
    if lut and lut != NO_LUT:
        try:
            board_lut = make_lut(config, lut, lut_mode or AFTER_VIEW, lut_space)
        except ValueError as exc:
            lut_error = str(exc)
    return Display(str(spec or BUILTIN), str(config.getCacheID()), display, view, look, input, board_lut,
                   config, lut_error, _generation[0])


# ---- Processors ----------------------------------------------------------------------------------


_processors: OrderedDict[tuple, Any] = OrderedDict()
_processors_lock = threading.Lock()


def processor(display: Display, input_space: str, lut: Lut | None = None) -> Any:
    key = (display.cache_id, input_space, display.display, display.view, display.look,
           lut.key if lut is not None else ())
    with _processors_lock:
        cpu = _processors.get(key)
        if cpu is not None:
            _processors.move_to_end(key)
            return cpu
    import PyOpenColorIO as ocio

    config = display.config
    if lut is not None and lut.mode == REPLACE_VIEW:
        # The LUT makes the display picture: into the colour space it expects (through the look,
        # if any), then the LUT. No view transform.
        group = ocio.GroupTransform()
        if display.look:
            group.appendTransform(ocio.LookTransform(src=input_space, dst=lut.space, looks=display.look))
        else:
            group.appendTransform(ocio.ColorSpaceTransform(src=input_space, dst=lut.space))
        group.appendTransform(ocio.FileTransform(src=lut.path, interpolation=ocio.INTERP_BEST))
        cpu = config.getProcessor(group).getDefaultCPUProcessor()
    elif display.look or lut is not None:
        transform = ocio.DisplayViewTransform(src=input_space, display=display.display, view=display.view)
        viewing = ocio.LegacyViewingPipeline()
        viewing.setDisplayViewTransform(transform)
        if display.look:
            # The look goes on top of the view (what the "looks" override of a viewer does).
            viewing.setLooksOverride(display.look)
            viewing.setLooksOverrideEnabled(True)
        if lut is not None:
            # After the view, on the display-referred picture.
            viewing.setDisplayCC(ocio.FileTransform(src=lut.path, interpolation=ocio.INTERP_BEST))
        cpu = viewing.getProcessor(config).getDefaultCPUProcessor()
    else:
        transform = ocio.DisplayViewTransform(src=input_space, display=display.display, view=display.view)
        cpu = config.getProcessor(transform).getDefaultCPUProcessor()
    with _processors_lock:
        _processors[key] = cpu
        while len(_processors) > PROCESSORS:
            _processors.popitem(last=False)
    return cpu
