"""Qt side of Vary Style: the actions, the canvas menu entries and the status-bar warning."""

from __future__ import annotations

from typing import Any


def activate_style_vary_ui(ui: Any) -> None:
    service = ui.service("style_vary")

    def can_vary() -> bool:
        # Asked by two actions and two menu entries, after every change of the board or the selection.
        return ui.canvas.cached("style_vary.can", lambda: bool(service and service["can_vary"]()))

    ui.context_key("style_vary.selected", can_vary)
    ui.action("style_vary.vary", "style_vary.vary", "Vary Style",
              tip="Give the selected items distinct, readable colours",
              keywords="random randomize randomise colour color distinct different style shuffle",
              category="Edit", enabled=can_vary)
    ui.action("style_vary.vary_variants", "style_vary.vary", "Vary Style (with Variants)",
              kwargs={"optional": True},
              tip="Vary Style, also changing variant attributes such as a step's label style",
              keywords="random randomize randomise colour color distinct label style variant",
              category="Edit", enabled=can_vary)
    ui.menu("canvas", "style_vary.vary", group="item", order=46, when=can_vary)
    ui.menu("canvas", "style_vary.vary_variants", group="item", order=47, when=can_vary)

    def warn(event: Any) -> None:
        payload = getattr(event, "payload", None) or {}
        ui.status(str(payload.get("text") or "Some styles are hard to tell apart"))

    ui.on("style_vary.warning", warn)
