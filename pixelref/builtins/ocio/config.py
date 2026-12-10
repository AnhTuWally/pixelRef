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

Every image has a colour *role* (:meth:`Display.image_plan`):

* **scene** images (EXRs, float TIFFs; any image set to it, or every image when
  the board applies the view to all) go through the view and the LUT;
* **display** images (JPEG, PNG, 8/16-bit TIFF…) are finished pictures: they are
  only converted from sRGB to the current display (a colour-space conversion
  through the display reference, never a tone-mapping view), which on an sRGB
  display is nothing at all, so they look exactly as they would without colour
  management. The board's LUT grades them only when ``lut_on_display`` is on.

Configs are loaded once per (spec, modification time) and processors once per
(config, input colour space, display, view, look, LUT and its file stamp).
Both are safe to share across threads (OCIO 2 guarantees it for
``Config.getProcessor`` and ``CPUProcessor.apply*``).
"""

from __future__ import annotations

import fnmatch
import json
import logging
import os
import threading
from collections import OrderedDict
from dataclasses import dataclass, field, replace
from typing import Any

log = logging.getLogger(__name__)

BUILTIN = "ocio://default"  # OCIO's built-in ACES CG config (OCIO 2.2+)
BUILTIN_CONFIGS = (
    ("ocio://default", "ACES CG (built-in)"),
    ("ocio://studio-config-latest", "ACES Studio (built-in)"),
)
PROCESSORS = 64  # processors kept (each is a few KB… to a few MB with LUTs)

SCENE = "scene"
DISPLAY = "display"
AUTO = "auto"
ROLES = (AUTO, SCENE, DISPLAY)  # an image's ``color_role``
ROLE_LABELS = {AUTO: "Auto", SCENE: "Scene", DISPLAY: "Display"}
APPLY_VIEW_TO = (SCENE, "all")  # the board's ``apply_view_to``
APPLY_VIEW_LABELS = {SCENE: "Scene images", "all": "All images"}
# sRGB-encoded colour spaces, by the names and aliases configs use for them.
LINEAR_709_NAMES = ("Linear Rec.709 (sRGB)", "lin_rec709_srgb", "lin_rec709", "lin_srgb", "Utility - Linear - sRGB")
LINEAR_709_EXTS = {".hdr", ".pic", ".pfm", ".dpx", ".cin"}
SRGB_DISPLAY_NAMES = ("sRGB - Display", "srgb_display", "sRGB", "srgb")
SRGB_TEXTURE_NAMES = ("sRGB - Texture", "srgb_tx", "sRGB Encoded Rec.709 (sRGB)", "Utility - sRGB - Texture",
                      "texture_paint", "color_picking", "sRGB", "srgb")
DEPTHS = ("u8", "u16", "f32")  # pixel formats processors are made for (see processor)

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
    _identity.clear()
    _hdr.clear()
    _kinds.clear()
    _luma.clear()
    _conversions.clear()
    with _luts_lock:
        _luts.clear()
        _file_luts.clear()
    _generation[0] += 1
    clear_ocio_caches()


# ---- Facts about a config (for menus and validation) --------------------------------------------


def displays(config: Any) -> list[str]:
    return list(config.getDisplays())


HDR_ENCODINGS = ("hdr-video", "edr-video")  # OCIO colour space encodings of HDR displays (PQ, HLG, EDR)
HDR_WARNING = "This display is HDR, the board is drawn SDR: its picture is meant for an HDR screen"


def is_hdr_display(config: Any, display: str) -> bool:
    """Whether ``display`` is an HDR one: its default view ends in a colour space whose encoding
    is ``hdr-video`` (PQ, HLG) or ``edr-video`` (Apple EDR). The board is drawn as SDR, so its
    picture on such a display shows HDR code values on an SDR screen."""
    try:
        space = config.getColorSpace(view_colorspace(config, display, config.getDefaultView(display)))
        return space is not None and str(space.getEncoding() or "") in HDR_ENCODINGS
    except Exception:  # noqa: BLE001  (OCIO before 2.1: no encodings)
        return False


def displays_sdr_first(config: Any) -> list[tuple[str, bool]]:
    """(display, is HDR) of the config's displays: the SDR ones first, then the HDR ones, each in
    the config's order (for menus)."""
    found = [(name, is_hdr_display(config, name)) for name in displays(config)]
    return [d for d in found if not d[1]] + [d for d in found if d[1]]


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


def is_display_referred(config: Any, name: str) -> bool:
    import PyOpenColorIO as ocio

    space = config.getColorSpace(name) if name else None
    return space is not None and space.getReferenceSpaceType() == ocio.REFERENCE_SPACE_DISPLAY


def is_data(config: Any, name: str) -> bool:
    space = config.getColorSpace(name) if name else None
    return space is not None and bool(space.isData())


def first_space(config: Any, names: tuple[str, ...], display_referred: bool | None = None) -> str:
    """The first of ``names`` (colour space names, aliases or roles) the config has, as its
    real name; ``display_referred`` keeps only display- (True) or scene-referred (False) ones."""
    for name in names:
        space = config.getColorSpace(name)
        if space is None or space.isData():
            continue
        real = str(space.getName())
        if display_referred is not None and is_display_referred(config, real) != display_referred:
            continue
        return real
    return ""


def srgb_texture(config: Any) -> str:
    """The config's scene-referred sRGB-encoded space (a texture or 8-bit picture), or ""."""
    return first_space(config, SRGB_TEXTURE_NAMES, False)


# Y (luminance) row of the ACES2065-1 (AP0) to CIE XYZ matrix, SMPTE ST 2065-1.
AP0_LUMA = (0.3439664498, 0.7281660966, -0.0721325464)
_luma: dict[tuple, tuple[float, float, float]] = {}


def default_luma(config: Any) -> tuple[float, float, float]:
    """The config's default luma coefficients (Rec.709's when it has none)."""
    coefs = list(config.getDefaultLumaCoefs())
    return (float(coefs[0]), float(coefs[1]), float(coefs[2])) if len(coefs) == 3 else (0.2126, 0.7152, 0.0722)


def luma_weights(config: Any, space: str) -> tuple[float, float, float]:
    """Luminance weights of linear pixels in ``space``, from its real primaries: through the
    config's ``aces_interchange`` role (scene-referred ACES2065-1) and AP0's XYZ luminance row.
    The config's default coefficients describe one space only (the built-in config reports
    Rec.709's for an ACEScg working space). They are used when there's no such role, ``space``
    isn't linear (log values have no luminance) or the result doesn't look like weights."""
    key = (str(config.getCacheID()), space)
    found = _luma.get(key)
    if found is not None:
        return found
    found = default_luma(config)
    try:
        import numpy as np
        import PyOpenColorIO as ocio

        if (space and config.hasRole("aces_interchange") and config.getColorSpace(space) is not None
                and config.isColorSpaceLinear(space, ocio.REFERENCE_SPACE_SCENE)):
            rows = np.ascontiguousarray(np.eye(3, dtype=np.float32).reshape(1, 3, 3))
            target = config.getRoleColorSpace("aces_interchange")
            config.getProcessor(ocio.ColorSpaceTransform(src=space, dst=target)).getDefaultCPUProcessor().applyRGB(rows)
            weights = rows[0].astype(np.float64) @ np.array(AP0_LUMA)
            # Wide primaries have a small negative weight (AP0's blue: -0.072); a sum far from 1
            # or a large negative weight means the conversion wasn't a plain matrix.
            if abs(float(weights.sum()) - 1.0) < 0.02 and all(w > -0.2 for w in weights):
                found = (float(weights[0]), float(weights[1]), float(weights[2]))
    except Exception:  # noqa: BLE001  (OCIO before 2.2, a space it can't convert)
        log.debug("Luma weights of %s failed", space, exc_info=True)
    _luma[key] = found
    return found


def combined_looks(config: Any, display: str, view: str, look: str) -> str:
    """The looks string of ``view`` (its own looks, ``"showlook, +grade"``) with ``look`` after
    them, unless the view applies it already. ``|`` separates alternatives (the first that
    resolves is used), so ``look`` goes after each of them."""
    try:
        own = str(config.getDisplayViewLooks(display, view) or "").strip()
    except Exception:  # noqa: BLE001
        own = ""
    if not own:
        return look
    options = []
    for option in own.split("|"):
        names = {part.strip().lstrip("+-") for part in option.split(",")}
        options.append(option.strip() if look in names else f"{option.strip()}, {look}")
    return " | ".join(options)


def view_colorspace(config: Any, display: str, view: str) -> str:
    """The colour space a display/view ends in (the display's own for ``<USE_DISPLAY_NAME>``)."""
    name = str(config.getDisplayViewColorSpaceName(display, view) or "")
    if name == "<USE_DISPLAY_NAME>":
        name = display
    space = config.getColorSpace(name) if name else None
    return str(space.getName()) if space is not None else ""


# Qt colour spaces (primaries, transfer, gamma, as Qt's enum names) of OCIO display colour spaces,
# so a profile converts straight to the display; and the OCIO input spaces (names, aliases) of profiles.
QT_SRGB = ("SRgb", "SRgb", 0.0)
# Scene images with a profile no OCIO space matches: Qt converts them to this, as float (wide
# enough for any profile's colours), and OCIO takes them on from the config's linear Rec.2020.
QT_LINEAR_2020 = ("Bt2020", "Linear", 0.0)
LINEAR_2020_NAMES = ("Linear Rec.2020", "lin_rec2020", "Utility - Linear - Rec.2020")
QT_DISPLAYS = {
    "sRGB - Display": QT_SRGB,
    "Display P3 - Display": ("DciP3D65", "SRgb", 0.0),
    "Gamma 2.2 Rec.709 - Display": ("SRgb", "Gamma", 2.2),
    "Rec.1886 Rec.709 - Display": ("SRgb", "Gamma", 2.4),
    "Gamma 2.6 P3-D65 - Display": ("DciP3D65", "Gamma", 2.6),
}
PROFILE_SPACES = {
    ("DciP3D65", "SRgb", 0.0): ("sRGB Encoded P3-D65", "srgb_encoded_p3d65"),
    ("DciP3D65", "Linear", 0.0): ("Linear P3-D65", "lin_p3d65"),
    ("AdobeRgb", "Gamma", 2.2): ("Gamma 2.2 Encoded AdobeRGB", "g22_encoded_adobergb"),
    ("AdobeRgb", "Linear", 0.0): ("Linear AdobeRGB", "lin_adobergb"),
    ("Bt2020", "Linear", 0.0): ("Linear Rec.2020", "lin_rec2020"),
    ("SRgb", "Linear", 0.0): ("Linear Rec.709 (sRGB)", "lin_rec709_srgb", "lin_srgb"),
    ("SRgb", "Gamma", 1.8): ("Gamma 1.8 Encoded Rec.709", "g18_encoded_rec709"),
    ("SRgb", "Gamma", 2.2): ("Gamma 2.2 Encoded Rec.709", "g22_encoded_rec709"),
    ("SRgb", "Gamma", 2.4): ("Gamma 2.4 Encoded Rec.709", "g24_encoded_rec709"),
}


def profile_spec(icc: dict[str, Any] | None) -> tuple:
    """(primaries, transfer, gamma) of a profile summary (``image.ui.profile_summary``)."""
    if not icc:
        return ()
    gamma = round(float(icc.get("gamma") or 0.0), 1) if icc.get("transfer") == "Gamma" else 0.0
    return (str(icc.get("primaries", "")), str(icc.get("transfer", "")), gamma)


def profile_space(config: Any, icc: dict[str, Any] | None) -> str:
    """The config's scene-referred colour space for an embedded profile, or ""."""
    names = PROFILE_SPACES.get(profile_spec(icc))
    return first_space(config, names, False) if names else ""


def usable_profile(icc: dict[str, Any] | None) -> bool:
    """Whether an image has a profile other than sRGB that Qt can convert from."""
    return bool(icc) and bool(icc.get("valid")) and not icc.get("srgb")


def describe_source(reason: str) -> str:
    """Words for a reason of :meth:`Display.input_source`."""
    if reason == "image":
        return "set on this image"
    if reason == "board":
        return "the board's default input"
    if reason.startswith("profile:"):
        return f"embedded profile {reason[8:]}"
    if reason.startswith("profile_wide:"):
        return f"embedded profile {reason[13:]}, made linear Rec.2020 (as float) by Qt first"
    if reason == "texture":
        return "sRGB, the default for 8/16-bit images"
    if reason == "format":
        return "linear Rec.709, the default for HDR, PFM, DPX and Cineon"
    if reason == "render":
        return ("the config's scene_linear role, what renders are usually in (the built-in config's "
                "rule for .exr, ACES2065-1, is skipped)")
    if reason.startswith("rule:"):
        name = reason[5:]
        return f"file rule \u201c{name}\u201d" if name else "the config's file rules"
    if reason.startswith("board_rule:"):
        return f"board rule \u201c{reason[11:]}\u201d"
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


def expand_path(path: str, variables: Any = ()) -> str:
    """``path`` with ``~`` and ``$VARS`` expanded (a board can point at ``$SHOW/luts/show.cube``):
    ``variables`` (the board's context, ``{"SHOT": "010"}`` or its pairs) first, then the environment."""
    path = str(path or "").strip()
    if not path:
        return ""
    for name, value in sorted(dict(variables).items(), key=lambda kv: -len(kv[0])):
        path = path.replace("${" + name + "}", str(value)).replace("$" + name, str(value))
    return os.path.normpath(os.path.expandvars(os.path.expanduser(path)))


# ---- Context variables ---------------------------------------------------------------------------


def context_pairs(value: Any) -> tuple[tuple[str, str], ...]:
    """Context variables (``{"SHOT": "010"}``, its JSON text, or pairs) as sorted pairs; names must be
    identifiers, values text."""
    if isinstance(value, str):
        if not value.strip():
            return ()
        try:
            value = json.loads(value)
        except ValueError:
            log.warning("Unreadable colour context: %r", value[:200])
            return ()
    if isinstance(value, (list, tuple)):
        try:
            value = dict(value)
        except (TypeError, ValueError):
            return ()
    if not isinstance(value, dict):
        return ()
    return tuple(sorted((str(k), str(v)) for k, v in value.items()
                        if str(k).isidentifier() and v is not None and str(v) != ""))


_contexts: dict[tuple, Any] = {}


def ocio_context(config: Any, pairs: tuple) -> Any:
    """The config's context (``$OCIO`` environment and search paths) with ``pairs`` set on top, or
    None when there are none (the config's own then)."""
    if not pairs:
        return None
    key = (str(config.getCacheID()), pairs)
    found = _contexts.get(key)
    if found is None:
        import copy

        found = copy.deepcopy(config.getCurrentContext())
        for name, value in pairs:
            found[name] = value
        if len(_contexts) > 256:
            _contexts.clear()
        _contexts[key] = found
    return found


def get_processor(config: Any, transform: Any, pairs: tuple = ()) -> Any:
    """``config.getProcessor(transform)`` with the context variables ``pairs``."""
    context = ocio_context(config, pairs)
    if context is None:
        return config.getProcessor(transform)
    import PyOpenColorIO as ocio

    return config.getProcessor(context, transform, ocio.TRANSFORM_DIR_FORWARD)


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


_file_luts: OrderedDict[tuple, Any] = OrderedDict()  # (path, stamp) -> CPU processor | error text
FILE_LUTS = 16  # LUT effect processors kept


def file_lut_cpu(path: str) -> Any:
    """A CPU processor (float RGB) of the LUT file at ``path`` alone, read by OCIO (every format
    it reads, best interpolation: tetrahedral for 3D), as a board or image LUT is: the *LUT*
    effect. Kept per (path, file stamp); an edited file is read again. Raises ``ValueError``
    (missing, or a file OCIO can't read) and ``ImportError`` (no OCIO)."""
    import PyOpenColorIO as ocio

    resolved = expand_path(path)
    stamp = file_stamp(resolved) if resolved else None
    if stamp is None:
        raise ValueError(f"LUT not found: {path}")
    key = (resolved, stamp)
    with _luts_lock:
        found = _file_luts.get(key)
        if found is not None:
            _file_luts.move_to_end(key)
        edited = _lut_stamps.get(resolved, stamp) != stamp
        _lut_stamps[resolved] = stamp
    if edited:
        clear_ocio_caches()  # else OCIO goes on using the file as it was
    if found is None:
        try:
            raw = ocio.Config.CreateRaw()
            found = raw.getProcessor(ocio.FileTransform(src=resolved, interpolation=ocio.INTERP_BEST)
                                     ).getDefaultCPUProcessor()
        except Exception as exc:  # noqa: BLE001
            first = str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__
            found = f"Couldn't read the LUT {os.path.basename(resolved)}: {first}"
        with _luts_lock:
            _file_luts[key] = found
            while len(_file_luts) > FILE_LUTS:
                _file_luts.popitem(last=False)
    if isinstance(found, str):
        raise ValueError(found)
    return found


def make_lut(config: Any, path: str, mode: str = AFTER_VIEW, space: str = "", variables: Any = ()) -> Lut:
    """A checked :class:`Lut` (the file exists, OCIO reads it, the replace_view space is in
    ``config``); ``$VARS`` in ``path`` come from ``variables`` (context pairs), then the environment.
    Raises ``ValueError`` with a readable message otherwise."""
    import PyOpenColorIO as ocio

    resolved = expand_path(path, variables)
    stamp = file_stamp(resolved) if resolved else None
    if stamp is None:
        raise ValueError(f"LUT not found: {resolved or path}")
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


# ---- Grades (ASC CDL) ----------------------------------------------------------------------------

CDL_FIELDS = ("slope", "offset", "power")


@dataclass(frozen=True)
class Cdl:
    """An ASC CDL grade: per channel ``out = (in × slope + offset) ^ power``, then saturation.

    ``space`` is the colour space it grades in: scene images default to the config's
    ``color_timing`` role (ACEScct in the ACES configs), else ``scene_linear``; display images to
    their own encoded values (``""``: no conversion around it)."""

    slope: tuple = (1.0, 1.0, 1.0)
    offset: tuple = (0.0, 0.0, 0.0)
    power: tuple = (1.0, 1.0, 1.0)
    sat: float = 1.0
    space: str = ""

    @property
    def key(self) -> tuple:
        return ("cdl", self.slope, self.offset, self.power, self.sat, self.space)

    def values(self) -> dict[str, Any]:
        """The ``cdl`` attribute value of this grade."""
        return {"slope": list(self.slope), "offset": list(self.offset), "power": list(self.power), "sat": self.sat}

    def describe(self) -> str:
        parts = []
        for name in CDL_FIELDS:
            value = getattr(self, name)
            if value != getattr(Cdl, name):
                parts.append(f"{name} {' '.join(f'{v:g}' for v in value)}")
        if self.sat != 1.0:
            parts.append(f"sat {self.sat:g}")
        return "CDL " + (", ".join(parts) if parts else "(no change)")


def triple(value: Any, default: tuple) -> tuple:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        value = [value] * 3
    try:
        parts = tuple(float(v) for v in value)
    except (TypeError, ValueError):
        return default
    return parts if len(parts) == 3 and all(p == p and abs(p) < 1e6 for p in parts) else default


def cdl_from(value: Any, space: str = "") -> Cdl | None:
    """The :class:`Cdl` of a ``cdl`` attribute value (``{"slope": [r, g, b], "offset": …, "power": …,
    "sat": s}``, any key left out = no change), or None when it changes nothing or isn't one."""
    if not isinstance(value, dict):
        return None
    try:
        sat = float(value.get("sat", 1.0))
    except (TypeError, ValueError):
        sat = 1.0
    if not (sat == sat and 0.0 <= sat < 1e6):
        sat = 1.0
    cdl = Cdl(triple(value.get("slope"), Cdl.slope), triple(value.get("offset"), Cdl.offset),
              tuple(max(p, 0.0) for p in triple(value.get("power"), Cdl.power)), sat, str(space or ""))
    return None if cdl.key[1:5] == Cdl().key[1:5] else cdl


def read_cdl_file(path: str) -> Cdl:
    """The first grade of a ``.cdl`` / ``.cc`` / ``.ccc`` file. Raises ``ValueError`` when it can't be read."""
    import PyOpenColorIO as ocio

    resolved = expand_path(path)
    try:
        transform = ocio.CDLTransform.CreateFromFile(resolved, "")
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"Couldn't read the CDL {os.path.basename(resolved) or path}: {exc}") from None
    return Cdl(tuple(transform.getSlope()), tuple(transform.getOffset()), tuple(transform.getPower()),
               float(transform.getSat()))


def grade_space(config: Any, own: str = "") -> str:
    """The colour space a scene image's CDL grades in: ``own`` when the config has it, else the
    ``color_timing`` role, else ``scene_linear``."""
    if own and has_colorspace(config, own):
        return own
    timing = config.getRoleColorSpace("color_timing") if config.hasRole("color_timing") else ""
    return timing if timing and has_colorspace(config, timing) else scene_linear(config)


def cdl_transform(source: str, cdl: Cdl) -> Any:
    """The OCIO transform of ``cdl`` for pixels in ``source``: into its space, the CDL, back."""
    import PyOpenColorIO as ocio

    grade = ocio.CDLTransform(slope=list(cdl.slope), offset=list(cdl.offset), power=list(cdl.power), sat=cdl.sat)
    grade.setStyle(ocio.CDL_NO_CLAMP)  # scene values above 1 (and log codes) pass through unclipped
    if not cdl.space or cdl.space == source:
        return grade
    group = ocio.GroupTransform()
    group.appendTransform(ocio.ColorSpaceTransform(src=source, dst=cdl.space))
    group.appendTransform(grade)
    group.appendTransform(ocio.ColorSpaceTransform(src=cdl.space, dst=source))
    return group


def with_cdl(config: Any, proc: Any, source: str, cdl: Cdl | None, context: tuple = ()) -> Any:
    """``proc`` (from ``source``) with ``cdl`` graded in first (``context``: variables, as ``proc``'s)."""
    if cdl is None:
        return proc
    import PyOpenColorIO as ocio

    group = ocio.GroupTransform()
    group.appendTransform(cdl_transform(source, cdl))
    group.appendTransform(proc.createGroupTransform())
    return get_processor(config, group, context)


# ---- Board rules ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class Rule:
    """A board rule: images whose file name or path matches ``pattern`` (a case-insensitive glob,
    ``*_logc4.*``, ``plates/*``) get ``colorspace`` as their input and / or ``role``. ``source``
    names the plugin that contributed it ("" = the board's own)."""

    pattern: str
    colorspace: str = ""
    role: str = ""
    source: str = ""

    def matches(self, path: str) -> bool:
        if not path:
            return False
        text = path.replace("\\", "/").lower()
        pattern = self.pattern.replace("\\", "/").lower()
        if "/" not in pattern:
            return fnmatch.fnmatchcase(text.rsplit("/", 1)[-1], pattern)
        if not pattern.startswith(("*", "/")) and ":" not in pattern:
            pattern = "*/" + pattern  # "plates/*": a "plates" folder anywhere
        return fnmatch.fnmatchcase(text, pattern)

    def values(self) -> dict[str, str]:
        return {k: v for k, v in (("pattern", self.pattern), ("colorspace", self.colorspace), ("role", self.role))
                if v or k == "pattern"}


def parse_rules(value: Any, source: str = "") -> tuple[Rule, ...]:
    """Rules from the ``rules`` setting (JSON text) or a list of ``{"pattern", "colorspace", "role"}``;
    entries without a pattern, or with neither a colour space nor a role, are left out."""
    if isinstance(value, str):
        if not value.strip():
            return ()
        try:
            value = json.loads(value)
        except ValueError:
            log.warning("Unreadable colour rules: %r", value[:200])
            return ()
    found = []
    for entry in value if isinstance(value, (list, tuple)) else ():
        if isinstance(entry, Rule):
            found.append(entry)
            continue
        if not isinstance(entry, dict):
            continue
        pattern = str(entry.get("pattern", "") or "").strip()
        space = str(entry.get("colorspace", "") or "").strip()
        role = str(entry.get("role", "") or "").strip()
        role = role if role in (SCENE, DISPLAY) else ""
        if pattern and (space or role):
            found.append(Rule(pattern, space, role, str(entry.get("source", "") or source)))
    return tuple(found)


def rules_text(rules: Any) -> str:
    """The ``rules`` setting of ``rules`` (the board's own: contributed ones are left out)."""
    own = [r.values() for r in parse_rules(rules) if not r.source]
    return json.dumps(own) if own else ""


# ---- The display snapshot ------------------------------------------------------------------------


BOARD = object()  # Display.apply / processor: "the board's LUT"


@dataclass(frozen=True)
class ImagePlan:
    """What colour management does to one image Qt reads (PNG, JPEG, TIFF…).

    ``key`` is ``()`` when it does nothing (the image decodes as it would unmanaged)."""

    role: str  # SCENE or DISPLAY
    role_reason: str  # "image" (set on it), "float", "board" (applies the view to all), "format"
    input: str = ""  # scene: the input colour space; display: the sRGB space converted from
    input_reason: str = ""  # see describe_source (scene images)
    output: str = ""  # display: the colour space converted to ("" = shown as is)
    lut: Lut | None = None
    note: str = ""  # why a display image is shown as is, a LUT error…
    key: tuple = ()
    profile: str = ""  # the name of the image's embedded ICC profile ("" = none, or sRGB)
    qt_to: tuple = ()  # (primaries, transfer, gamma): Qt converts the profile to this first
    ocio: bool = True  # an OCIO step follows (False: Qt's conversion is all there is)
    cdl: Cdl | None = None  # the grade, in the colour space it grades in (see Display.grade_of)

    @property
    def managed(self) -> bool:
        return bool(self.key)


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
    apply_view_to: str = SCENE  # "all": images Qt reads (PNG, JPEG…) go through the view too
    lut_on_display: bool = False  # the board's LUT grades display images too
    rules: tuple = ()  # Rule: input colour space / role by file name, before the config's file rules
    context: tuple = ()  # (name, value): OCIO context variables ($SHOT…) for the config and LUT paths
    lut_spec: tuple = field(default=(), compare=False)  # the board's (lut, mode, space) as set, for for_attrs

    @property
    def key(self) -> tuple:
        return ("ocio", self.cache_id, self.display, self.view, self.look, self.input,
                self.lut.key if self.lut is not None else (), self.generation, self.rules, self.context)

    def for_attrs(self, attrs: dict[str, Any]) -> Display:
        """This display for an image whose attrs carry extra context variables (``_context``, from a
        backdrop around it, see the colour plugin's ``effective_attrs``): those on top of the board's,
        the board's LUT path resolved with them. Itself when there are none."""
        extra = context_pairs(attrs.get("_context")) if attrs else ()
        if not extra:
            return self
        merged = tuple(sorted({**dict(self.context), **dict(extra)}.items()))
        if merged == self.context:
            return self
        key = (self.key, merged)
        found = _with_context.get(key)
        if found is None:
            lut, error = self.lut, self.lut_error
            if self.lut_spec and "$" in self.lut_spec[0]:
                try:
                    lut, error = make_lut(self.config, *self.lut_spec, merged), ""
                except ValueError as exc:
                    lut, error = None, str(exc)
            found = replace(self, context=merged, lut=lut, lut_error=error)
            if len(_with_context) > 256:
                _with_context.clear()
            _with_context[key] = found
        return found

    def board_rule(self, path: str, want: str = "colorspace") -> Rule | None:
        """The first board rule matching ``path`` that sets ``want`` ("colorspace", with a colour
        space the config has, or "role")."""
        for rule in self.rules:
            if not getattr(rule, want) or not rule.matches(path):
                continue
            if want == "colorspace" and not has_colorspace(self.config, rule.colorspace):
                continue
            return rule
        return None

    def input_source(self, colorspace: str, path: str = "") -> tuple[str, str]:
        """(input colour space, reason) of an EXR (or HDR, PFM, DPX, Cineon), first found: its own
        (``"image"``), a board rule (``"board_rule:<pattern>"``), a config file rule naming a
        scene-referred space (``"rule:<name>"``), the board default (``"board"``), for the formats
        no rule names linear Rec.709 (``"format"``), else the config's scene_linear role
        (``"scene_linear"``; ``"render"`` for an EXR whose only rule is the built-in config's).
        The same order as :meth:`image_input`: the config's rules belong to the pipeline, so
        they beat a board-wide default."""
        config = self.config
        if colorspace and has_colorspace(config, colorspace):
            return colorspace, "image"
        rule = self.board_rule(path)
        if rule is not None:
            return rule.colorspace, f"board_rule:{rule.pattern}"
        ext = os.path.splitext(path)[1].lower()
        name, reason = rule_source(config, path)
        skipped = reason.startswith("rule:") and ext == ".exr" and self.config_spec.startswith("ocio://")
        if reason.startswith("rule:") and not skipped and not is_display_referred(config, name):
            return name, reason
        if self.input and has_colorspace(config, self.input):
            return self.input, "board"
        if ext in LINEAR_709_EXTS:
            linear = first_space(config, LINEAR_709_NAMES, False)
            if linear:  # Radiance HDR, PFM and (linearised) DPX / Cineon hold linear Rec.709
                return linear, "format"
        # The built-in ACES configs say ACES2065-1 for every .exr; renders are almost always
        # ACEScg (scene_linear), and a lin-sRGB EXR read as AP0 is wildly oversaturated.
        return scene_linear(config), "render" if skipped else "scene_linear"

    def hdr_input(self, colorspace: str, path: str = "", transfer: str = "linear") -> tuple[str, str, bool]:
        """(input colour space, reason, encoded) of an HDR or film image whose file stores
        ``transfer`` ("linear", "log", "video", "srgb": see ``exr.formats``). ``encoded``: the
        pixels must reach OCIO as the file's code values (0…1), not linearised by pixelRef's own
        curve, because the space chosen for them (``ARRI LogC3``, ``ACEScct``, ``ADX10``, Raw…) is
        itself an encoding. A linear space, or the ``"format"`` default, gets the linearised ones."""
        space, reason = self.input_source(colorspace, path)
        if transfer == "linear" or reason == "format" or not space:
            return space, reason, False
        return space, reason, self.space_kind(space) != "linear"

    def space_kind(self, space: str) -> str:
        """``"data"`` (Raw: no colour, passed through), ``"linear"`` (scene-linear light: exposure
        and averaging are right on it) or ``"encoded"`` (log, video, sRGB…: they aren't) for a
        colour space of the config (unknown ones count as linear, as before)."""
        key = (self.cache_id, space)
        found = _kinds.get(key)
        if found is not None:
            return found
        found = "linear"
        cs = self.config.getColorSpace(space) if space else None
        if cs is not None and cs.isData():
            found = "data"
        elif cs is not None:
            try:
                import PyOpenColorIO as ocio

                if not self.config.isColorSpaceLinear(space, ocio.REFERENCE_SPACE_SCENE):
                    found = "encoded"
            except Exception:  # noqa: BLE001  (OCIO before 2.2, or a space it can't judge)
                pass
        _kinds[key] = found
        return found

    def to_scene_linear(self, rgba: Any, space: str) -> Any:
        """``rgba`` (H×W×4 float32) from ``space`` to the config's scene_linear role, in place
        (alpha kept); returns it."""
        import numpy as np
        import PyOpenColorIO as ocio

        rgba = np.ascontiguousarray(rgba, dtype=np.float32)
        target = scene_linear(self.config)
        if target and space and target != space:
            alpha = rgba[..., 3].copy()
            proc = get_processor(self.config, ocio.ColorSpaceTransform(src=space, dst=target), self.context)
            proc.getDefaultCPUProcessor().applyRGBA(rgba)
            rgba[..., 3] = alpha
        return rgba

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
            return make_lut(self.config, own, mode or AFTER_VIEW, space, self.context), ""
        except ValueError as exc:
            return None, str(exc)

    def lut_for(self, own: str = "", mode: str = "", space: str = "") -> Lut | None:
        return self.resolve_lut(own, mode, space)[0]

    # ---- Images Qt reads (PNG, JPEG, TIFF…) -------------------------------------------------------

    def role_of(self, own: str, info: dict[str, Any], path: str = "") -> tuple[str, str]:
        """(role, reason) of an image Qt reads: its own ``color_role`` ("image"), else a board rule's
        ("board_rule:<pattern>"), else scene for floating-point pixels ("float") or when the board
        applies the view to all ("board"), else display ("format")."""
        own = str(own or "")
        if own in (SCENE, DISPLAY):
            return own, "image"
        rule = self.board_rule(path, "role")
        if rule is not None:
            return rule.role, f"board_rule:{rule.pattern}"
        if info.get("float"):
            return SCENE, "float"
        if self.apply_view_to == "all":
            return SCENE, "board"
        return DISPLAY, "format"

    def image_input(self, colorspace: str, path: str, info: dict[str, Any]) -> tuple[str, str]:
        """(input colour space, reason) of a scene image Qt reads: its own, its embedded profile's
        ("profile:<name>"), a file rule that
        names a scene-referred space, then for float pixels the board default / scene_linear
        and for 8/16-bit ones sRGB ("texture")."""
        config = self.config
        if colorspace and has_colorspace(config, colorspace):
            return colorspace, "image"
        rule = self.board_rule(path)
        if rule is not None:
            return rule.colorspace, f"board_rule:{rule.pattern}"
        icc = info.get("icc")
        if usable_profile(icc):
            space = profile_space(config, icc)
            if space:
                return space, f"profile:{icc.get('name', '')}"
            # A profile no OCIO space matches (ProPhoto, a camera's…): Qt makes it linear Rec.2020
            # as float, which holds its colours, instead of 8-bit sRGB, which clips them.
            wide = first_space(config, LINEAR_2020_NAMES, False)
            if wide:
                return wide, f"profile_wide:{icc.get('name', '')}"
        name, reason = rule_source(config, path)
        if reason.startswith("rule:") and not is_display_referred(config, name):
            return name, reason
        if info.get("float"):
            if self.input and has_colorspace(config, self.input):
                return self.input, "board"
            return scene_linear(config), "scene_linear"
        texture = srgb_texture(config)
        if texture:
            return texture, "texture"
        return scene_linear(config), "scene_linear"

    def display_conversion(self) -> tuple[str, str, str]:
        """(from, to, note) for display images: sRGB to the colour space the current view ends
        in, without a view transform. ``to`` is "" when they're shown as is (``note`` says why)."""
        key = (self.cache_id, self.display, self.view)
        found = _conversions.get(key)
        if found is None:
            found = _conversions[key] = self._display_conversion()
        return found

    def _display_conversion(self) -> tuple[str, str, str]:
        config = self.config
        target = view_colorspace(config, self.display, self.view)
        if not target or is_data(config, target):
            return "", "", "the view shows pixels as they are (raw)"
        referred = is_display_referred(config, target)
        source = first_space(config, SRGB_DISPLAY_NAMES, referred)
        if not source and not referred:
            source = srgb_texture(config)
        if not source:
            return "", "", "the config has no sRGB colour space to convert from"
        return source, target, ""

    def grade_of(self, cdl: Any, space: str = "", role: str = SCENE) -> Cdl | None:
        """The :class:`Cdl` of an image's ``cdl`` attribute (None: no grade), in the colour space it
        grades in: ``space`` when the config has it, else for scene images :func:`grade_space`,
        for display images their own values."""
        found = cdl if isinstance(cdl, Cdl) else cdl_from(cdl)
        if found is None:
            return None
        own = space if space and has_colorspace(self.config, space) else ""
        resolved = grade_space(self.config, own) if role == SCENE else own
        return Cdl(found.slope, found.offset, found.power, found.sat, resolved)

    def image_plan(self, own_role: str, colorspace: str, path: str, info: dict[str, Any],
                   lut: str = "", lut_mode: str = "", lut_space: str = "", cdl: Any = None,
                   cdl_space: str = "") -> ImagePlan:
        """What happens to an image Qt reads (see :class:`ImagePlan`).

        An embedded profile other than sRGB (``info["icc"]``) is converted by Qt: for display
        images straight to the display when Qt can describe it (``QT_DISPLAYS``), else to sRGB
        and on through OCIO; scene images take the profile's OCIO space as input when the config
        has one, else Qt makes them sRGB first. ``cdl`` (an image's ``cdl`` attribute) grades
        first (see :meth:`grade_of`)."""
        role, role_reason = self.role_of(own_role, info, path)
        depth = "f32" if info.get("float") else "u16" if info.get("deep") else "u8"
        image_lut, lut_error = self.resolve_lut(lut, lut_mode, lut_space)
        grade = self.grade_of(cdl, cdl_space, role)
        grade_key = (grade.key,) if grade is not None else ()
        if self.context:  # a backdrop's context variables can change what the transforms read
            grade_key += (("context",) + self.context,)
        icc = info.get("icc") or None
        usable = usable_profile(icc)
        profile = str(icc.get("name", "")) if icc and not icc.get("srgb") else ""
        if profile and not usable:
            lut_error = "; ".join(x for x in ("its colour profile can't be read, so it's taken as sRGB", lut_error)
                                  if x)
        icc_key = ("icc", str(icc.get("digest", ""))) if usable else ()
        if role == SCENE:
            space, reason = self.image_input(colorspace, path, info)
            if reason.startswith("profile_wide:"):
                qt_to = QT_LINEAR_2020
            else:
                qt_to = QT_SRGB if usable and not reason.startswith(("profile:", "image")) else ()
            key = ("scene", self.key, space, image_lut.key if image_lut is not None else (), depth) + grade_key
            if qt_to:
                key += icc_key + (qt_to,)
            return ImagePlan(role, role_reason, space, reason, "", image_lut, lut_error, key, profile, qt_to,
                             cdl=grade)
        if not str(lut or "").strip() and not self.lut_on_display:
            image_lut = None  # the board's LUT grades scene images only
        lut_key = image_lut.key if image_lut is not None else ()
        graded = image_lut is not None or grade is not None
        source, target, note = self.display_conversion()
        if not target:  # the view shows pixels as they are (raw): so does the image
            if not graded:
                return ImagePlan(role, role_reason, note=note or lut_error, profile=profile)
            source = first_space(self.config, SRGB_DISPLAY_NAMES) or srgb_texture(self.config)
        elif usable and target in QT_DISPLAYS:
            # Qt converts the profile straight to the display; OCIO only grades (a CDL, a LUT).
            qt_to = QT_DISPLAYS[target]
            if qt_to == profile_spec(icc) and not graded:
                return ImagePlan(role, role_reason, note=f"{profile} is the display's own", profile=profile)
            key = ("display", self.cache_id, target, "", lut_key, self.generation, depth) + grade_key + icc_key
            return ImagePlan(role, role_reason, target, "", target, image_lut, lut_error, key + (qt_to,), profile,
                             qt_to, graded, grade)
        if target and display_is_identity(self, source, target):
            if not graded and not usable:
                return ImagePlan(role, role_reason, source, "", "", None, lut_error, profile=profile)
            target = ""  # nothing to convert in OCIO
        qt_to = QT_SRGB if usable else ()
        key = ("display", self.cache_id, source, target, lut_key, self.generation, depth) + grade_key
        if qt_to:
            key += icc_key + (qt_to,)
        return ImagePlan(role, role_reason, source, "", target or (source if qt_to else ""), image_lut,
                         note or lut_error, key, profile, qt_to, bool(target) or graded, grade)

    def plan_processor(self, plan: ImagePlan, depth: str) -> Any:
        """The CPU processor of a managed :class:`ImagePlan`, for pixels of ``depth``."""
        if plan.role == SCENE:
            return processor(self, plan.input, plan.lut, depth, plan.cdl)
        # ``output`` names where the pixels end up; OCIO converts only when that isn't ``input``.
        target = plan.output if plan.output != plan.input else ""
        return display_processor(self, plan.input, target, plan.lut, depth, plan.cdl)

    @property
    def hdr(self) -> bool:
        """Whether the display shown through is an HDR one (see :func:`is_hdr_display`)."""
        key = (self.cache_id, self.display)
        found = _hdr.get(key)
        if found is None:
            found = _hdr[key] = is_hdr_display(self.config, self.display)
        return found

    def luma_coefs(self, space: str = "") -> tuple[float, float, float]:
        """Luminance weights of pixels in ``space`` (default: scene_linear); see :func:`luma_weights`."""
        return luma_weights(self.config, space or scene_linear(self.config))

    def processor(self, input_space: str, lut: Any = BOARD, cdl: Cdl | None = None) -> Any:
        """The CPU processor taking ``input_space`` to this display/view (cached), with ``lut``
        (default: the board's; None: no LUT) and ``cdl`` graded first (see :meth:`grade_of`)."""
        return processor(self, input_space, self.lut if lut is BOARD else lut, "f32", cdl)

    def apply(self, rgba: Any, input_space: str, lut: Any = BOARD, cdl: Cdl | None = None) -> Any:
        """``rgba`` (H×W×4 float32, straight alpha) through the display transform (and ``lut``,
        default the board's; ``cdl`` first), in place; returns it."""
        import numpy as np

        if rgba.dtype != np.float32 or not rgba.flags.c_contiguous:
            rgba = np.ascontiguousarray(rgba, dtype=np.float32)
        alpha = rgba[..., 3].copy()  # views can touch alpha; the board shows it raw
        self.processor(input_space, lut, cdl).applyRGBA(rgba)
        rgba[..., 3] = alpha
        return rgba


def make_display(spec: str, display: str = "", view: str = "", look: str = "", input: str = "",  # noqa: A002
                 lut: str = "", lut_mode: str = "", lut_space: str = "", apply_view_to: str = SCENE,
                 lut_on_display: bool = False, rules: Any = (), context: Any = ()) -> Display:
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
    pairs = context_pairs(context)
    board_lut, lut_error = None, ""
    if lut and lut != NO_LUT:
        try:
            board_lut = make_lut(config, lut, lut_mode or AFTER_VIEW, lut_space, pairs)
        except ValueError as exc:
            lut_error = str(exc)
    return Display(str(spec or BUILTIN), str(config.getCacheID()), display, view, look, input, board_lut,
                   config, lut_error, _generation[0], apply_view_to if apply_view_to in APPLY_VIEW_TO else SCENE,
                   bool(lut_on_display), parse_rules(rules), pairs,
                   (lut, lut_mode or AFTER_VIEW, lut_space) if lut and lut != NO_LUT else ())


# ---- Processors ----------------------------------------------------------------------------------


_processors: OrderedDict[tuple, Any] = OrderedDict()
_processors_lock = threading.Lock()


def _cached(key: tuple) -> Any:
    with _processors_lock:
        cpu = _processors.get(key)
        if cpu is not None:
            _processors.move_to_end(key)
        return cpu


def _keep(key: tuple, cpu: Any) -> Any:
    with _processors_lock:
        _processors[key] = cpu
        while len(_processors) > PROCESSORS:
            _processors.popitem(last=False)
    return cpu


BAKE_SIZE = 65  # grid of the 3D LUT 8/16-bit pixels go through (within 2 levels of the exact transform)


def bake(proc: Any) -> Any:
    """``proc`` as a processor of one 3D LUT (tetrahedral), sampled on a ``BAKE_SIZE``³ grid over
    0…1: for 8/16-bit pixels, whose values never leave that range. A transform as heavy as the
    ACES 2.0 output runs some twenty times faster this way."""
    import numpy as np
    import PyOpenColorIO as ocio

    size = BAKE_SIZE
    steps = np.linspace(0.0, 1.0, size, dtype=np.float32)
    # Blue changes fastest: the order Lut3DTransform.setData takes (one call, not size³ setValue).
    red, green, blue = np.meshgrid(steps, steps, steps, indexing="ij")
    grid = np.ascontiguousarray(np.stack([red.ravel(), green.ravel(), blue.ravel()], axis=1).reshape(1, -1, 3))
    proc.getDefaultCPUProcessor().applyRGB(grid)
    lut = ocio.Lut3DTransform(gridSize=size)
    lut.setInterpolation(ocio.INTERP_TETRAHEDRAL)
    lut.setData(np.ascontiguousarray(grid.reshape(-1)))
    # Not ``config.getProcessor``: OCIO caches processors by a transform's description, which for
    # an in-memory 3D LUT leaves out its values (two bakes of the same size would share one).
    return ocio.Config.CreateRaw().getProcessor(lut)


def cpu_for(proc: Any, depth: str = "f32", config: Any = None) -> Any:
    """A CPU processor of ``proc`` for float RGBA (``f32``), else for 8/16-bit integer pixels:
    baked into one 3D LUT (see :func:`bake`; when ``config`` is given) and run at that bit depth."""
    import PyOpenColorIO as ocio

    if depth == "f32":
        return proc.getDefaultCPUProcessor()
    if config is not None and not proc.isNoOp():
        proc = bake(proc)
    bits = ocio.BIT_DEPTH_UINT8 if depth == "u8" else ocio.BIT_DEPTH_UINT16
    return proc.getOptimizedCPUProcessor(bits, bits, ocio.OPTIMIZATION_DEFAULT)


def display_processor(display: Display, source: str, target: str, lut: Lut | None = None,
                      depth: str = "f32", cdl: Cdl | None = None) -> Any:
    """Display images: ``cdl`` (in ``source``'s values unless it names a space), ``source`` to
    ``target`` (both display- or both scene-referred, so no view transform comes between), then
    ``lut`` (``replace_view``: from its own space instead)."""
    key = ("display", display.cache_id, source, target, lut.key if lut is not None else (), depth,
           cdl.key if cdl is not None else (), display.context)
    cpu = _cached(key)
    if cpu is not None:
        return cpu
    import PyOpenColorIO as ocio

    group = ocio.GroupTransform()
    if cdl is not None:
        group.appendTransform(cdl_transform(source, cdl))
    if lut is not None and lut.mode == REPLACE_VIEW:
        group.appendTransform(ocio.ColorSpaceTransform(src=source, dst=lut.space))
    elif target:
        group.appendTransform(ocio.ColorSpaceTransform(src=source, dst=target))
    if lut is not None:
        group.appendTransform(ocio.FileTransform(src=lut.path, interpolation=ocio.INTERP_BEST))
    return _keep(key, cpu_for(get_processor(display.config, group, display.context), depth, display.config))


_with_context: dict[tuple, Display] = {}  # Display.for_attrs
_identity: dict[tuple, bool] = {}
_hdr: dict[tuple, bool] = {}  # Display.hdr, by (config cache id, display)
_kinds: dict[tuple, str] = {}  # Display.space_kind, by (config cache id, colour space)
_conversions: dict[tuple, tuple[str, str, str]] = {}  # Display.display_conversion, by config/display/view


def display_is_identity(display: Display, source: str, target: str) -> bool:
    """Whether converting ``source`` to ``target`` leaves 8-bit pixels as they are (within half
    a level, on a 9³ ramp): the common sRGB-on-sRGB case, which then costs nothing."""
    key = (display.cache_id, source, target, display.context)
    found = _identity.get(key)
    if found is not None:
        return found
    if source == target:
        _identity[key] = True
        return True
    import numpy as np

    steps = np.linspace(0.0, 1.0, 9, dtype=np.float32)
    r, g, b = np.meshgrid(steps, steps, steps, indexing="ij")
    ramp = np.stack([r.ravel(), g.ravel(), b.ravel(), np.ones(r.size, np.float32)], axis=1)
    ramp = np.ascontiguousarray(ramp.reshape(1, -1, 4))
    out = ramp.copy()
    display_processor(display, source, target, None, "f32").applyRGBA(out)
    same = bool(np.abs(out[..., :3] - ramp[..., :3]).max() < 0.5 / 255.0)
    _identity[key] = same
    return same


def processor(display: Display, input_space: str, lut: Lut | None = None, depth: str = "f32",
              cdl: Cdl | None = None) -> Any:
    """Scene pixels in ``input_space``: ``cdl`` (in its grade space), then the view (+ look) and
    ``lut`` (see the module docstring)."""
    key = (display.cache_id, input_space, display.display, display.view, display.look,
           lut.key if lut is not None else (), depth, cdl.key if cdl is not None else (), display.context)
    cpu = _cached(key)
    if cpu is not None:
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
        proc = get_processor(config, group, display.context)
    elif display.look or lut is not None:
        transform = ocio.DisplayViewTransform(src=input_space, display=display.display, view=display.view)
        viewing = ocio.LegacyViewingPipeline()
        viewing.setDisplayViewTransform(transform)
        if display.look:
            # The look goes on top of the view. OCIO's looks override *replaces* the looks the view
            # has (a show config's "Film (show look)"), so they're named first, then this one.
            viewing.setLooksOverride(combined_looks(config, display.display, display.view, display.look))
            viewing.setLooksOverrideEnabled(True)
        if lut is not None:
            # After the view, on the display-referred picture.
            viewing.setDisplayCC(ocio.FileTransform(src=lut.path, interpolation=ocio.INTERP_BEST))
        proc = viewing.getProcessor(config, ocio_context(config, display.context))
    else:
        transform = ocio.DisplayViewTransform(src=input_space, display=display.display, view=display.view)
        proc = get_processor(config, transform, display.context)
    # A 3D LUT over 0…1 is accurate for encoded input (sRGB, log) but loses the shadows of linear
    # input (up to 1.3 8-bit levels): those run the exact transform, slower but rare (an 8/16-bit
    # image someone tagged linear).
    bake_with = config if display.space_kind(input_space) != "linear" else None
    return _keep(key, cpu_for(with_cdl(config, proc, input_space, cdl, display.context), depth, bake_with))
