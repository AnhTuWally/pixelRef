"""Magnet: dragged items snap edge to edge with the items near them, at the gaps you choose.

Drag an item towards another and it leans in, then clicks into place: beside it at one of your
gaps (``0, 10, 20`` by default), or lined up with its edges or centre. It holds there until you
pull it away. Bands outside the neighbour's facing edge show the gaps as you come near, and the
gap that holds the item lights up with its size. Ctrl while dragging moves freely.

Like snapping to the grid, the magnet is your preference, not part of the scene. The ``magnet``
service does the sums (see :mod:`.field`); the Select tool asks it while dragging.
"""

from __future__ import annotations

from typing import Any, Callable

from .field import LEAN, MagnetDrag

DEFAULT_GAPS = "0, 10, 20"
STRENGTHS = {  # capture radius in screen pixels, and whether the item leans in before it catches
    "gentle": (4.0, False),
    "normal": (6.0, True),
    "strong": (9.0, True),
}
REACH_PX = 48.0  # neighbours this close (on screen) show their gap bands and can catch the item
MAX_GAP = 1000.0


def parse_gaps(text: Any) -> list[float]:
    """``"0, 10, 20"`` (or a list) → ``[0.0, 10.0, 20.0]``: sorted, no repeats, nothing negative."""
    if isinstance(text, (list, tuple)):
        parts = list(text)
    else:
        parts = str(text or "").replace(";", ",").replace(" ", ",").split(",")
    gaps = set()
    for part in parts:
        if isinstance(part, str):
            part = part.strip().lower().removesuffix("px").strip()
            if not part:
                continue
        try:
            value = float(part)
        except (TypeError, ValueError):
            raise ValueError(f"Not a gap: {part!r} (use numbers like 0, 10, 20)") from None
        if value < 0 or value > MAX_GAP:
            raise ValueError(f"Gaps go from 0 to {MAX_GAP:.0f} px, not {value:g}")
        gaps.add(value)
    return sorted(gaps)


def format_gaps(gaps: list[float]) -> str:
    return ", ".join(f"{g:g}" for g in gaps)


class MagnetApi:
    def __init__(self, ctx: Any) -> None:
        self.settings = ctx.settings
        self.listeners: list[Callable[[], None]] = []  # told when any magnet setting changes

    def _changed(self) -> None:
        for listener in list(self.listeners):
            listener()

    # ---- Preferences -------------------------------------------------------------------------

    @property
    def enabled(self) -> bool:
        return bool(self.settings.value("enabled", True, type=bool))

    def set_enabled(self, on: bool) -> None:
        if bool(on) != self.enabled:
            self.settings.setValue("enabled", bool(on))
            self._changed()

    @property
    def gaps(self) -> list[float]:
        try:
            return parse_gaps(self.settings.value("gaps", DEFAULT_GAPS, type=str)) or [0.0]
        except ValueError:
            return parse_gaps(DEFAULT_GAPS)

    def set_gaps(self, gaps: Any) -> list[float]:
        parsed = parse_gaps(gaps)
        if not parsed:
            raise ValueError("Give at least one gap, like 0 or 0, 10, 20")
        if parsed != self.gaps:
            self.settings.setValue("gaps", format_gaps(parsed))
            self._changed()
        return parsed

    @property
    def strength(self) -> str:
        value = str(self.settings.value("strength", "normal", type=str))
        return value if value in STRENGTHS else "normal"

    def set_strength(self, strength: str) -> None:
        strength = str(strength).lower()
        if strength not in STRENGTHS:
            raise ValueError(f"Strength is one of {', '.join(STRENGTHS)}, not {strength!r}")
        if strength != self.strength:
            self.settings.setValue("strength", strength)
            self._changed()

    @property
    def reduced_motion(self) -> bool:
        return bool(self.settings.value("reduced_motion", False, type=bool))

    def set_reduced_motion(self, on: bool) -> None:
        if bool(on) != self.reduced_motion:
            self.settings.setValue("reduced_motion", bool(on))
            self._changed()

    # ---- Sizes in the view -------------------------------------------------------------------

    @staticmethod
    def _zoom(view: Any) -> float:
        try:
            zoom = float(view.zoom_level()) if view is not None else 1.0
        except (AttributeError, RuntimeError):
            zoom = 1.0
        return zoom if zoom > 1e-6 else 1.0

    def capture(self, view: Any = None) -> float:
        """How close (in scene units) an edge must come to a detent to be caught."""
        return STRENGTHS[self.strength][0] / self._zoom(view)

    def lean(self) -> float:
        return LEAN if STRENGTHS[self.strength][1] else 0.0

    def reach(self, view: Any = None) -> float:
        """How near (in scene units) a neighbour must be to take part, beyond the largest gap."""
        return REACH_PX / self._zoom(view) + max(self.gaps)

    def new_drag(self, moving: tuple[float, float, float, float], others: list[tuple[float, float, float, float]]
                 ) -> MagnetDrag:
        return MagnetDrag(moving, list(others), self.gaps)

    def begin(self, view: Any, moving: tuple[float, float, float, float],
              others: list[tuple[float, float, float, float]]) -> Any:
        """A drag starts in *view*: its :class:`~.motion.MagnetMove` (solving, springs, drawing)."""
        from .motion import MagnetMove

        return MagnetMove(self, self.new_drag(moving, others), view)


def activate(ctx: Any) -> None:
    api = MagnetApi(ctx)
    ctx.provide_service("magnet", api)

    def set_enabled(on: bool = True) -> bool:
        """Turn the magnet on or off: dragged items snap edge to edge with items near them (a preference, on at first)."""
        api.set_enabled(on)
        return api.enabled

    def toggle() -> bool:
        """Turn the magnet on or off."""
        return set_enabled(not api.enabled)

    def enabled() -> bool:
        """Whether dragged items snap to the items near them."""
        return api.enabled

    def set_gaps(gaps: Any) -> list[float]:
        """Set the gaps items snap at, in canvas pixels: a list or text like "0, 10, 20"."""
        return api.set_gaps(gaps)

    def gaps() -> list[float]:
        """The gaps items snap at, in canvas pixels."""
        return api.gaps

    def set_strength(strength: str = "normal") -> str:
        """How strongly the magnet pulls: gentle, normal or strong."""
        api.set_strength(strength)
        return api.strength

    def set_reduced_motion(on: bool = True) -> bool:
        """Snap at once, with no spring or flash."""
        api.set_reduced_motion(on)
        return api.reduced_motion

    def toggle_reduced_motion() -> bool:
        """Turn the magnet's spring and flash off or back on."""
        return set_reduced_motion(not api.reduced_motion)

    ctx.command("set_enabled", set_enabled, undoable=False)
    ctx.command("toggle", toggle, alias="toggle_magnet", undoable=False)
    ctx.command("enabled", enabled, undoable=False, echo=False)
    ctx.command("set_gaps", set_gaps, undoable=False)
    ctx.command("gaps", gaps, undoable=False, echo=False)
    ctx.command("set_strength", set_strength, undoable=False)
    ctx.command("set_reduced_motion", set_reduced_motion, undoable=False)
    ctx.command("toggle_reduced_motion", toggle_reduced_motion, undoable=False)


def activate_ui(ui: Any) -> None:
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QCheckBox, QComboBox, QHBoxLayout, QLineEdit, QWidget

    from pixelref.plugin_api.contracts import CanvasRow
    from pixelref.plugin_api.ui import icon

    api: MagnetApi = ui.service("magnet")
    app = ui.app
    rows: list[Any] = []

    class MagnetRow(QWidget):
        """The Magnet row in the Canvas panel: on/off, the gaps, and how strongly it pulls."""

        def __init__(self, parent: Any) -> None:
            super().__init__(parent)
            layout = QHBoxLayout(self)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.setSpacing(6)
            self.check = QCheckBox(self)
            self.check.setObjectName("magnetEnabled")
            self.check.setIcon(icon("magnet"))
            self.check.setFocusPolicy(Qt.NoFocus)
            self.check.setToolTip("Dragged items snap edge to edge with items near them (Alt+;)"
                                  " · Ctrl while dragging moves freely")
            self.gaps = QLineEdit(self)
            self.gaps.setObjectName("magnetGaps")
            self.gaps.setToolTip("The gaps items snap at, in canvas pixels, e.g. 0, 10, 20")
            self.gaps.setPlaceholderText(DEFAULT_GAPS)
            self.gaps.setMaximumWidth(110)
            self.strength = QComboBox(self)
            self.strength.setObjectName("magnetStrength")
            self.strength.setToolTip("How strongly the magnet pulls")
            for key in STRENGTHS:
                self.strength.addItem(key.capitalize(), key)
            layout.addWidget(self.check)
            layout.addWidget(self.gaps, 1)
            layout.addWidget(self.strength)
            self.check.toggled.connect(self._on_toggled)
            self.gaps.editingFinished.connect(self._on_gaps)
            self.strength.currentIndexChanged.connect(self._on_strength)
            rows.append(self)
            self.destroyed.connect(lambda *_a, r=self: r in rows and rows.remove(r))
            self.refresh()

        def _on_toggled(self, on: bool) -> None:
            if on != api.enabled:
                ui.run("magnet.set_enabled", on)

        def _on_gaps(self) -> None:
            try:
                ui.run("magnet.set_gaps", self.gaps.text())
            except Exception as exc:  # noqa: BLE001 - a typo: say so and show the gaps in use
                ui.status(str(getattr(exc, "message", None) or exc))
            self.refresh()

        def _on_strength(self, _index: int) -> None:
            value = self.strength.currentData()
            if value and value != api.strength:
                ui.run("magnet.set_strength", value)

        def refresh(self) -> None:
            for widget in (self.check, self.gaps, self.strength):
                widget.blockSignals(True)
            self.check.setChecked(api.enabled)
            if not self.gaps.hasFocus():
                self.gaps.setText(format_gaps(api.gaps))
            self.strength.setCurrentIndex(max(0, self.strength.findData(api.strength)))
            self.gaps.setEnabled(api.enabled)
            self.strength.setEnabled(api.enabled)
            for widget in (self.check, self.gaps, self.strength):
                widget.blockSignals(False)

    def on_changed() -> None:
        """A magnet setting changed (toggle, menu, panel or script): show it everywhere."""
        for row in list(rows):
            try:
                row.refresh()
            except RuntimeError:  # deleted with its panel
                rows.remove(row)
        app.actions.refresh_states()

    api.listeners.append(on_changed)
    ui.track(lambda: on_changed in api.listeners and api.listeners.remove(on_changed))
    ui.contribute("canvas_background.rows", CanvasRow("magnet", "Magnet", 11, MagnetRow))

    def toggle() -> None:
        """Turn the magnet on or off, and say so."""
        on = ui.run("magnet.toggle")
        gaps = format_gaps(api.gaps)
        ui.status(f"Magnet {'on' if on else 'off'} · gaps {gaps} px · Ctrl while dragging moves freely")

    ui.command("toggle_ui", toggle, undoable=False, echo=False)
    a = ui.action
    a("magnet.toggle", "magnet.toggle_ui", "Magnet", keywords="snap edge gap align dock stick",
      category="View", icon="magnet", checked=lambda: api.enabled)
    a("magnet.reduced_motion", "magnet.toggle_reduced_motion", "Reduce Magnet Motion",
      keywords="animation spring bounce accessibility", category="View",
      checked=lambda: api.reduced_motion)
    ui.bind("Alt+;", "magnet.toggle")
    ui.menu("canvas", "magnet.toggle", path="View", group="view.behaviour", order=0.5)
    ui.menu("canvas", "magnet.reduced_motion", path="View", group="view.behaviour", order=0.6)
