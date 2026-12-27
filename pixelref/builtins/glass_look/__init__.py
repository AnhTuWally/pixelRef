"""Glass look: how clear the glass of the menus, panels and messages is, and its two colours.

A pop-up (*File ▸ Preferences ▸ Glass Look…*) shows every change at once, being glass itself. Commands:
``strength``, ``colours``, ``preset``, ``reset``, ``info``.
"""

from __future__ import annotations

from typing import Any

from pixelref.plugin_api import CommandError


def activate_ui(ui: Any) -> None:
    from PySide6.QtCore import QTimer
    from PySide6.QtGui import QColor

    from pixelref.plugin_api.ui import PanelType, glass

    from .panel import GlassPanel

    app, look, settings = ui.app, glass.look, ui.settings

    def info() -> dict[str, Any]:
        """The look of the glass: ``strength``, ``edge``, ``highlight`` and the ``preset`` these colours are ("" for your own)."""
        colours = (look.edge.name(), look.highlight.name())
        preset = next((name for name, pair in glass.PRESETS.items() if pair == colours), "")
        return {"strength": look.strength, "edge": colours[0], "highlight": colours[1], "preset": preset}

    restyle = QTimer()  # styling every window anew takes a moment: not at every step of a drag
    restyle.setSingleShot(True)
    restyle.setInterval(120)
    restyle.timeout.connect(app.restyle)

    def changed() -> None:
        for view in app.views.values():
            view.viewport().update()  # messages are painted with the board
        restyle.start()

    def save() -> None:
        for key in ("strength", "edge", "highlight"):
            settings.setValue(key, info()[key])

    def colour(value: Any) -> QColor:
        color = QColor(value)
        if not color.isValid():
            raise CommandError(f"Not a colour: {value!r} (write it like #22e6ff)")
        return color

    def strength(percent: int) -> int:
        """How much shows through the glass: 0 is solid, 50 the usual, 100 clear."""
        look.set(strength=int(percent))
        save()
        return look.strength

    def colours(edge: str, highlight: str) -> dict[str, Any]:
        """The colour of the light on the edges, and of what is pointed at. Too dark ones are lightened so they can be read."""
        first, second = colour(edge), colour(highlight)
        look.set(edge=first, highlight=second)
        save()
        return info()

    def preset(name: str) -> dict[str, Any]:
        """One of the colour pairs: Neon, Ocean, Violet, Ember, Mint or Mono."""
        found = next((key for key in glass.PRESETS if key.lower() == str(name).lower()), None)
        if found is None:
            raise CommandError(f"No colours called {name!r} (there are {', '.join(glass.PRESETS)})")
        return colours(*glass.PRESETS[found])

    def reset() -> dict[str, Any]:
        """The glass as it came."""
        look.set(strength=glass.STRENGTH)
        return preset("Neon")

    ui.command("info", info, undoable=False, echo=False)
    for name, fn in (("strength", strength), ("colours", colours), ("preset", preset), ("reset", reset)):
        ui.command(name, fn, undoable=False)
    ui.panel(PanelType(id="glass_look", title="Glass Look", icon="opacity", color="#22e6ff",
                       factory=lambda parent: GlassPanel(app, parent), order=95, default_mode="hidden",
                       on_edge=False, listed=False, popup_size=(300, 240), float_size=(300, 240),
                       keywords="glass look transparency blur accent colour theme appearance"))
    ui.action("glass_look.show", "panels.popup", "Glass Look…", args=("glass_look",), icon="opacity",
              category="Preferences", keywords="glass transparent blur frosted accent color colour theme appearance "
                                               "neon cyan magenta strength")
    ui.menu("canvas", "glass_look.show", path="File/Preferences", group="file.input", order=1)

    look.changed.connect(changed)

    def restore() -> None:
        look.changed.disconnect(changed)
        restyle.stop()
        if not app.closed:  # turned off: the glass as it came
            look.set(glass.STRENGTH, *neon)
            app.restyle()

    neon = glass.PRESETS["Neon"]
    ui.track(restore)
    look.set(int(settings.value("strength", glass.STRENGTH)), str(settings.value("edge", neon[0])),
             str(settings.value("highlight", neon[1])))
    app.restyle()
