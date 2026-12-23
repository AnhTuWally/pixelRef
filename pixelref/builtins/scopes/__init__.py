"""Colour scopes: see the colour distribution of the selected images, image
sequences and movies (Ctrl+Shift+H; a sequence or movie: the frame on screen, followed as it plays).

A panel (floating over the canvas the first time, dockable like any other) with five scopes:

- **Histogram**: how many pixels sit at each level, as RGB overlaid, an RGB parade or luma.
  Clipped blacks and whites show as bars on the edges.
- **Waveform**: levels (0–100) by horizontal position in the active image, as luma or an RGB
  parade; how bright each part of the picture is, left to right.
- **Vectorscope**: hue as the angle and saturation as the distance from the centre, with
  75 % colour-bar targets and the skin-tone line.
- **Hue**: how much of each hue there is (weighted by saturation), the dominant colours with
  their shares (click one to copy its hex code), and the shadows / midtones / highlights split.
- **CIE xy**: the chromaticity diagram, with the spectral locus, the sRGB gamut (and Display P3
  and Rec.2020), the D65 white point and the image's colours where they fall. Its *Stored /
  As shown* switch picks what it plots: the colours EXR / HDR images, the frame an
  EXR / HDR sequence shows and movie frames store, in their own colour space (so wide-gamut
  colours show outside sRGB; other pictures as shown), or the display pixels as sRGB.

**Scope nodes** (``scope``, Image → Add Scope Node) put a scope on the board itself: it shows
the images, image sequences and movies linked to it with ordinary links (a sequence or movie:
the frame on screen, followed as it plays), and stays with the board when it is saved (see
``nodes.py`` and ``node_ui.py``).

The scopes read the pixels the board shows: EXRs through the colour-managed display, and each
image's effect stack (unless muted or hidden) run on the sample the scopes read. Several
selected images are pooled together (the waveform shows the active one). Luma uses Rec.709
weights on the display-referred values.
"""

from __future__ import annotations

from typing import Any

PANEL_ID = "scopes"
DEBOUNCE_MS = 100


def activate(ctx: Any) -> None:
    from .nodes import activate_nodes

    activate_nodes(ctx)


def activate_ui(ui: Any) -> None:
    from PySide6.QtCore import QTimer

    from pixelref.plugin_api.ui import PanelType

    from . import analysis
    from .node_ui import FrameFollower, activate_scope_nodes
    from .nodes import SOURCE_TYPES, images_under
    from .source import PixelSource
    from .widgets import MODES, Samples, ScopesPanel

    app = ui.app
    canvas = ui.canvas
    session = ui.session
    def effects_for(name: str) -> tuple[str, Any] | None:
        """The effect stack an image is drawn with, as (recipe key, apply), or None (the effects
        plugin is off, the stack is empty, muted, or every effect is hidden)."""
        from types import SimpleNamespace

        engine = ui.service("effects_engine")
        if engine is None or not getattr(engine, "show_effects", True):
            return None
        attrs = canvas.nodes.get(name, {}).get("attrs", {})
        if attrs.get("effects_muted", 0):
            return None
        steps = engine.steps(list(attrs.get("effects") or []))
        if not steps:
            return None

        def apply(image: Any, pixels_per_unit: float) -> Any:
            context = SimpleNamespace(pixels_per_unit=pixels_per_unit, playing=False)
            return engine.compute(image, steps, context)

        return engine.key("scopes", steps, None), apply

    source = PixelSource(effects=effects_for, services=session.services.get)
    panels: list[ScopesPanel] = []
    last: dict[str, Any] = {"signature": None}
    # Selected sequences and movies: the panel follows their frame as they play.
    follower = FrameFollower(lambda: update_now())
    ui.track(follower.close)

    def image_items() -> list[tuple[str, Any]]:
        """The selected pictures: images, image sequences and movies (these two: the frame shown)."""
        found = []
        for name in session.selection.names:
            if canvas.nodes.get(name, {}).get("type") not in SOURCE_TYPES:
                continue
            item = canvas.item(name)
            if item is not None and (hasattr(item, "crop_rect") or hasattr(item, "frame_image")):
                follower.follow(item)
                found.append((name, item))
        return found

    def samples() -> Samples:
        names, images, xyz = [], [], []
        for name, item in image_items():
            rgba = source.rgba(name, item)
            if rgba is not None:
                names.append(name)
                images.append(rgba)
                xyz.append(source.stored(name, item, session.scene.nodes.get(name)))
        active_name = session.selection.active
        active = names.index(active_name) if active_name in names else 0
        return Samples(images=images, names=names, active=active, coefs=analysis.REC709, xyz=xyz)

    def visible_panels() -> list[ScopesPanel]:
        alive = []
        for panel in list(panels):
            try:
                if panel.isVisible():
                    alive.append(panel)
            except RuntimeError:  # deleted with its host
                panels.remove(panel)
        return alive

    def update_now(force: bool = False) -> None:
        if getattr(app, "closed", False):
            return
        shown = visible_panels()
        if not shown:
            last["signature"] = None  # recompute when shown again
            return
        data = samples()
        # The cache returns the same arrays for unchanged images: nothing to recompute then.
        signature = (tuple(data.names), data.active, tuple(id(image) for image in data.images),
                     tuple(source.stored_key(canvas.item(name), session.scene.nodes.get(name)) for name in data.names))
        if not force and signature == last["signature"]:
            return
        last["signature"] = signature
        for panel in shown:
            panel.set_samples(data)

    timer = QTimer()
    timer.setSingleShot(True)
    timer.setInterval(DEBOUNCE_MS)
    timer.timeout.connect(lambda: update_now())
    ui.track(timer.stop)

    def schedule(_event: Any = None) -> None:
        if panels:
            timer.start()

    refresh_nodes = activate_scope_nodes(ui, source)

    def pixels_changed(_event: Any = None) -> None:
        """The display (OCIO view, LUT…) changed: every image's pixels may look different."""
        source.clear()
        schedule()
        QTimer.singleShot(0, refresh_nodes)

    def copied(hex_code: str) -> None:
        ui.status(f"Copied {hex_code}")

    def make_panel(_parent: Any = None) -> ScopesPanel:
        panel = ScopesPanel(ui.settings, on_copied=copied)
        panels.append(panel)
        last["signature"] = None
        QTimer.singleShot(0, lambda: update_now(force=True))  # once it is shown
        return panel

    def dispose_panel(panel: Any) -> None:
        if panel in panels:
            panels.remove(panel)

    def toggle() -> str:
        """Show or hide the Colour Scopes panel (Ctrl+Shift+H). The first time it floats over the canvas."""
        key = f"panels/last_mode/{PANEL_ID}"
        if not app.settings.value(key, ""):
            app.settings.setValue(key, "floating")
        mode = app.run_command("panels.toggle", PANEL_ID)
        schedule()
        return mode

    def set_mode(mode: str) -> str:
        """Show the Colour Scopes panel with a scope: histogram, waveform, vector, hue or chromaticity."""
        from pixelref.plugin_api import CommandError

        if mode not in dict(MODES):
            raise CommandError(f"mode must be one of {', '.join(dict(MODES))}")
        ui.settings.setValue("mode", mode)
        if app.panels.mode(PANEL_ID) == "hidden":
            toggle()
        for panel in list(panels):
            panel.set_mode(mode)
        return mode

    ui.panel(PanelType(id=PANEL_ID, title="Scopes", icon="channels", color="#e07bd0", factory=make_panel,
                       dispose=dispose_panel, order=45, default_mode="hidden", listed=False, popup_size=(380, 340),
                       float_size=(380, 340), stretch=2,
                       keywords="colour color scopes histogram waveform parade vectorscope grading hue "
                                "saturation luma levels palette analyse analyze"))
    ui.command("toggle", toggle, undoable=False)
    ui.command("show", set_mode, undoable=False)
    ui.action("scopes.toggle", "scopes.toggle", "Colour Scopes", icon="channels", category="View",
              keywords="colour color scopes histogram waveform parade vectorscope grading hue saturation luma",
              checked=lambda: app.panels.mode(PANEL_ID) != "hidden")
    ui.bind("Ctrl+Shift+H", "scopes.toggle")

    def selection_has_image() -> bool:
        scene = session.scene
        return any(images_under(scene, n) for n in session.selection.names)

    ui.action("scopes.add", "scopes.add", "Add Scope Node", icon="channels", category="Image",
              keywords="colour color scope node histogram waveform vectorscope hue linked board")
    ui.menu("canvas", "scopes.add", path="Image", group="image", order=41, when=selection_has_image)
    ui.menu("canvas", "scopes.toggle", path="Image", group="image", order=40)
    ui.menu("canvas", "scopes.toggle", path="View/Overlays", group="view.overlays", order=20)

    ui.on_ui("ui.selection_changed", schedule)
    ui.on_ui("canvas.refreshed", schedule)
    ui.on("document.changed", schedule)
    ui.on("ocio.changed", pixels_changed)
    ui.on_ui("effects.shown", pixels_changed)  # Effects → Show Effects (all on / all off)
    ui.track(source.clear)
