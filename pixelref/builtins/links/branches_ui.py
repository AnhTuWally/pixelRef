"""Qt side of collapsing branches.

What a collapsed element's branch hides is hidden on the canvas; links into it end at the collapsed
element (see ``stand_in_for`` in ``ui.py``). The canvas's fold buttons (``pixelref.ui.canvas.fold``,
the same as a backdrop's) collapse and expand it: "−" on the side its links leave from while it is
hovered or selected, "+N" there once collapsed. The Branch ▸ menu has the same, plus Collapse
Children and Fully Expand.
"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QPointF

from pixelref.plugin_api.ui import FoldButtons, PointerEvent, fold


def hide_folded(branches: Any) -> Any:
    """canvas.item_hooks: an element a collapsed branch hides is hidden (links follow their ends instead)."""

    def install(item: Any, node: dict[str, Any]) -> None:
        if getattr(item, "shown_by_its_ends", False):
            return
        name = node["name"]
        prior = getattr(item, "visible_rule", None)

        def rule() -> bool:
            if branches.is_hidden(name):
                return False
            return bool(prior()) if prior is not None else True

        item.visible_rule = rule

    return install


class BranchButtons(FoldButtons):
    """The fold button of an element that links onward, on the side facing what it links to."""

    status_collapse = "Click to collapse what this links to"
    status_expand = "Click to expand what this links to"

    def __init__(self, ui: Any) -> None:
        super().__init__(ui)
        self.branches = ui.service("branches")

    def can_fold(self, name: str) -> bool:
        return self.branches.has_branch(name)

    def is_collapsed(self, name: str) -> bool:
        return self.branches.is_collapsed(name)

    def collapsed(self) -> list[str]:
        state = self.branches.state
        return [n for n in state.collapsed if n not in state.hidden]

    def count(self, name: str) -> int:
        return len(self.branches.folded(name))

    def toggle(self, name: str) -> None:
        self.ui.app.run_command("links.collapse_branch", [name], not self.is_collapsed(name))

    def hovered_element(self, e: PointerEvent) -> str | None:
        item = e.item
        return None if getattr(item, "shown_by_its_ends", False) else getattr(item, "node_name", None)

    def place(self, view: Any, name: str, box: Any, width: float) -> Any:
        """The side facing what it links to, else the nearest side nothing floating covers."""
        canvas = self.ui.canvas
        try:
            centers = [target.scene_content_rect().center() for target in
                       (canvas.item(t) for t in self.branches.state.out.get(name, [])) if target is not None]
        except RuntimeError:
            centers = []
        dx, dy = 1.0, 0.0
        if centers:
            mean_x = sum(c.x() for c in centers) / len(centers)
            mean_y = sum(c.y() for c in centers) / len(centers)
            mean = view.to_viewport(QPointF(mean_x, mean_y))
            dx, dy = mean.x() - box.center().x(), mean.y() - box.center().y()
        if abs(dx) >= abs(dy):
            preferred = "right" if dx >= 0 else "left"
        else:
            preferred = "bottom" if dy >= 0 else "top"
        opposite = {"right": "left", "left": "right", "top": "bottom", "bottom": "top"}[preferred]
        sides = dict.fromkeys([preferred, "right", "left", opposite])
        return fold.first_uncovered(view, [fold.on_side(box, side, width) for side in sides])


def activate_branches_ui(ui: Any) -> None:
    session = ui.session
    branches = ui.service("branches")
    if branches is None:
        return
    ui.contribute("canvas.item_hooks", hide_folded(branches))
    BranchButtons(ui).install(ui, 780, 47)  # below the backdrop fold buttons (785), above the gizmo (600)

    def chosen() -> list[str]:
        return list(ui.canvas.cached("links.branches", lambda: [
            n for n in session.selection.names
            if session.scene.has(n) and (branches.has_branch(n) or branches.is_collapsed(n))]))

    def toggle_text() -> str:
        names = chosen()
        return "Expand Branch" if names and all(branches.is_collapsed(n) for n in names) else "Collapse Branch"

    a = ui.action
    a("links.toggle_branch", "links.collapse_branch", "Collapse Branch", dynamic_text=toggle_text,
      keywords="fold hide children subtree mind map expand unfold", category="Edit", icon="link")
    a("links.collapse_children", "links.collapse_children", "Collapse Children",
      keywords="fold one level children subtree mind map", category="Edit", icon="link")
    a("links.expand_fully", "links.expand_fully", "Fully Expand Branch",
      keywords="unfold expand all subtree mind map show", category="Edit", icon="link")
    for order, key in enumerate(("links.toggle_branch", "links.collapse_children", "links.expand_fully")):
        ui.menu("canvas", key, path="Organize/Branch", group="branch", order=order, when="links.branch_selected")
    ui.place_submenu("canvas", "Organize/Branch", "organize.wrap", 3, icon="link")
