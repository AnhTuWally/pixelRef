"""The Qt side of colour management: the Colour panel (nothing selected), the viewer's colour
button (every canvas tile header), presets, LUTs, actions and the installer."""

from __future__ import annotations

import logging
import os
from typing import Any

from PySide6.QtCore import QEvent, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QImage, QPainter
from PySide6.QtWidgets import (QCheckBox, QFileDialog, QFormLayout, QHBoxLayout, QInputDialog,
                               QLabel, QMenu, QToolButton, QVBoxLayout, QWidget)

from pixelref.plugin_api.contracts import EmptyPanel, ImageColor, InspectorSection
from pixelref.plugin_api.ui import icon
from pixelref.plugin_api.ui import widgets as w

from . import BACKDROP_TYPE, CHANGED, COLOR_TYPES, LOOK_ATTR_NAMES
from . import config as cfg
from .section import ImageColorSection
from .widgets import ColorSpaceCombo, fill_colorspaces, pick_lut_file, recent_luts

log = logging.getLogger(__name__)

PACKAGES = ("opencolorio>=2.2", "numpy>=1.26")  # plugin.toml's [python] optional
AUTO = ""  # the config combo's "$OCIO, else the built-in ACES config"
CUSTOM = "\0custom"  # the config combo's "Choose a file…"
LOAD_LUT = "\0load"  # the LUT combo's "Load LUT…"
CUSTOM_PRESET = "\0custom"  # the preset combo when no preset matches
PRESET_KEY = "Ctrl+Alt+L"
BUTTON_WIDTH = 170  # px at most: the tile header must not push the sidebar narrower


class HeaderColorButton(QToolButton):
    """The viewer's colour button. Its tooltip describes the whole display chain and counts the board's
    images by role, which takes a moment on a big board: it is worked out when the tooltip is about to
    show, not for every view each time a board opens."""

    def __init__(self, api: Any) -> None:
        super().__init__()
        self._api = api

    def event(self, event: QEvent) -> bool:
        if event.type() == QEvent.ToolTip:
            self.setToolTip(f"{chain_text(self._api)}\n\n{PRESET_KEY}: next colour preset")
        return super().event(event)


def chain_text(api: Any) -> str:
    """The whole display chain in words (the viewer button's tooltip)."""
    settings = api.settings()
    if settings["mode"] != "ocio":
        return "Colour management off: EXRs through pixelRef's sRGB curve, other images as they are"
    display = api.display()
    if display is None:
        return f"OCIO: {api.error or 'not available'}"
    lines = [f"Config: {display.config.getName() or display.config_spec}",
             f"Display: {display_label(display.display, display.hdr)}", f"View: {display.view}"]
    if display.look:
        lines.append(f"Look: {display.look}")
    if display.input:
        lines.append(f"Default input: {display.input}")
    if display.lut is not None:
        lines.append(f"LUT: {display.lut.describe()}" + (" (display images too)" if display.lut_on_display else ""))
    lines.append("View applies to: " + cfg.APPLY_VIEW_LABELS[display.apply_view_to].lower())
    counts = api.role_counts()
    if any(counts.values()):
        lines.append(f"{counts[cfg.SCENE]} scene · {counts[cfg.DISPLAY]} display image"
                     f"{'s' if counts[cfg.DISPLAY] != 1 else ''}")
    if api.error:
        lines.append(f"⚠ {api.error}")
    if display.hdr:
        lines.append(f"⚠ {cfg.HDR_WARNING}")
    return "\n".join(lines)


def display_label(name: str, hdr: bool) -> str:
    """A display's name in menus: HDR ones marked, the board being SDR."""
    return f"{name} (HDR)" if hdr else name


def button_parts(api: Any) -> tuple[str, str]:
    """(preset or view, " +LUT" / " ⚠" marks) for the viewer's colour button."""
    settings = api.settings()
    preset = api.current_preset()
    if preset:
        name = preset
    elif settings["mode"] != "ocio":
        name = "sRGB curve"
    else:
        display = api.display()
        name = display.view if display is not None else "OCIO"
    marks = ""
    if settings["mode"] == "ocio" and settings.get("lut"):
        marks += " +LUT"
    found = api.display() if settings["mode"] == "ocio" else None
    if found is not None and found.hdr:
        marks += " HDR"
    if api.error:
        marks += " ⚠"
    return name, marks


def button_text(api: Any) -> str:
    """The colour button's whole text (before it is cut to fit): ``<preset | view>`` (+LUT, ⚠)."""
    name, marks = button_parts(api)
    return name + marks


class ColorPanel(QWidget):
    """Colour management settings, shown in the Attribute Editor when nothing is selected."""

    def __init__(self, ui: Any, parent: QWidget) -> None:
        super().__init__(parent)
        self.ui = ui
        self.api = ui.session.services.require("color")
        self._updating = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        layout.addWidget(w.section_header(self, "Colour"))
        self.form = form = QFormLayout()
        form.setContentsMargins(2, 0, 2, 0)
        form.setSpacing(6)

        self.preset_row = QWidget(self)
        preset_layout = QHBoxLayout(self.preset_row)
        preset_layout.setContentsMargins(0, 0, 0, 0)
        preset_layout.setSpacing(4)
        self.preset = w.make_combo((), self.preset_row)
        self.preset.setToolTip(f"Named colour settings: built-in, your studio's, yours ({PRESET_KEY}: next one)")
        self.preset.activated.connect(self._on_preset)
        preset_layout.addWidget(self.preset, 1)
        self.save_preset = w.make_tool_button("Save…", "Save these colour settings as a preset", width=48,
                                              parent=self.preset_row)
        self.save_preset.clicked.connect(lambda: ui.app.trigger("ocio.save_preset"))
        preset_layout.addWidget(self.save_preset)
        self.delete_preset = w.make_tool_button("Delete", "Delete this preset (yours only)", width=48,
                                                parent=self.preset_row)
        self.delete_preset.clicked.connect(self._on_delete_preset)
        preset_layout.addWidget(self.delete_preset)
        form.addRow("Preset", self.preset_row)

        self.mode = w.make_combo((("builtin", "Built-in sRGB"), ("ocio", "OCIO")), self)
        self.mode.setToolTip("Built-in: EXRs through pixelRef's plain sRGB curve, other images as they are\n"
                             "OCIO: every image through an OCIO display (scene images also through its view)")
        self.mode.currentIndexChanged.connect(lambda _i: self._set(mode=self.mode.currentData()))
        form.addRow("Colour", self.mode)

        self.config_row = QWidget(self)
        config_layout = QHBoxLayout(self.config_row)
        config_layout.setContentsMargins(0, 0, 0, 0)
        config_layout.setSpacing(4)
        self.config = w.make_combo((), self.config_row)
        self.config.setToolTip("The OCIO config: $OCIO (else OCIO's built-in ACES config), a built-in one, or a file")
        self.config.activated.connect(self._on_config)
        config_layout.addWidget(self.config, 1)
        self.browse = w.make_tool_button("Browse…", "Open an OCIO config file (.ocio / .ocioz)",
                                         width=70, parent=self.config_row)
        self.browse.clicked.connect(lambda: ui.app.trigger("ocio.pick_config"))
        config_layout.addWidget(self.browse)
        form.addRow("Config", self.config_row)

        self.display = w.make_combo((), self)
        self.display.setToolTip("The display your monitor is calibrated to: on most desktops that's sRGB. "
                                "HDR displays (marked) show code values meant for an HDR screen: the board "
                                "is drawn SDR")
        self.display.currentIndexChanged.connect(lambda _i: self._set(display=self.display.currentData() or ""))
        form.addRow("Display", self.display)

        self.view = w.make_combo((), self)
        self.view.currentIndexChanged.connect(lambda _i: self._set(view=self.view.currentData() or ""))
        form.addRow("View", self.view)

        self.look = w.make_combo((), self)
        self.look.currentIndexChanged.connect(lambda _i: self._set(look=self.look.currentData() or ""))
        form.addRow("Look", self.look)

        self.input = ColorSpaceCombo(self)
        self.input.setToolTip("The colour space of EXRs and other float images that don't pick their own "
                              "and that no board rule or config file rule names (Auto: scene_linear); "
                              "type to search")
        self.input.chosen.connect(lambda name: self._set(input=name))
        form.addRow("Default input", self.input)

        self.rules_row = QWidget(self)
        rules_layout = QHBoxLayout(self.rules_row)
        rules_layout.setContentsMargins(0, 0, 0, 0)
        rules_layout.setSpacing(4)
        self.rules_label = QLabel(self.rules_row)
        self.rules_label.setObjectName("dimLabel")
        rules_layout.addWidget(self.rules_label, 1)
        self.edit_rules = w.make_tool_button("Edit…", "Input colour space and role by file name "
                                             "(e.g. *_logc4.* → ARRI LogC4)", width=48, parent=self.rules_row)
        self.edit_rules.clicked.connect(lambda: ui.app.trigger("ocio.edit_rules"))
        rules_layout.addWidget(self.edit_rules)
        form.addRow("Rules", self.rules_row)

        self.context_row = QWidget(self)
        context_layout = QHBoxLayout(self.context_row)
        context_layout.setContentsMargins(0, 0, 0, 0)
        context_layout.setSpacing(4)
        self.context_label = QLabel(self.context_row)
        self.context_label.setObjectName("dimLabel")
        context_layout.addWidget(self.context_label, 1)
        self.edit_context = w.make_tool_button("Edit…", "OCIO context variables ($SHOT…) for LUT paths and the "
                                               "config; a backdrop can set its own", width=48, parent=self.context_row)
        self.edit_context.clicked.connect(lambda: ui.app.trigger("ocio.edit_context"))
        context_layout.addWidget(self.edit_context)
        form.addRow("Context", self.context_row)

        self.apply_view_to = w.make_combo(tuple(cfg.APPLY_VIEW_LABELS.items()), self)
        self.apply_view_to.setToolTip(
            "Scene images: the view tone-maps EXRs and other scene images; photos, PNGs and other\n"
            "finished pictures are shown as they are (converted to the display only)\n"
            "All images: every image goes through the view (an image's own Role still wins)")
        self.apply_view_to.activated.connect(
            lambda _i: self._set(apply_view_to=str(self.apply_view_to.currentData())))
        form.addRow("Apply view to", self.apply_view_to)

        self.lut = w.make_combo((), self)
        self.lut.setToolTip("A LUT for the board's scene images (.cube and the other formats OCIO reads); "
                            "an image can use its own or none (its Colour section)")
        self.lut.activated.connect(self._on_lut)
        form.addRow("LUT", self.lut)

        self.lut_mode = w.make_combo(tuple(cfg.LUT_MODE_LABELS.items()), self)
        self.lut_mode.setToolTip("After view: the LUT goes on top of the OCIO view\n"
                                 "Instead of view: the pixels go into the LUT's input colour space, "
                                 "and the LUT makes the display picture")
        self.lut_mode.activated.connect(lambda _i: self._set(lut_mode=str(self.lut_mode.currentData())))
        form.addRow("LUT mode", self.lut_mode)

        self.lut_space = ColorSpaceCombo(self)
        self.lut_space.setToolTip("The colour space the LUT expects (e.g. a log space for a show LUT)")
        self.lut_space.chosen.connect(lambda name: self._set(lut_space=name))
        form.addRow("LUT input", self.lut_space)

        self.lut_on_display = QCheckBox("Also grade display images", self)
        self.lut_on_display.setToolTip("The board's LUT goes on photos, PNGs and other display images too")
        self.lut_on_display.toggled.connect(
            lambda on: None if self._updating else self.ui.app.run_command("ocio.set", lut_on_display=on))
        form.addRow("", self.lut_on_display)

        self.save_with_board = QCheckBox("Save with this board", self)
        self.save_with_board.setToolTip("Keep these colour settings in the board file (else your preferences apply)")
        self.save_with_board.toggled.connect(self._on_save_with_board)
        form.addRow("", self.save_with_board)

        self.install = w.make_tool_button("Install OCIO Support…", "Install the opencolorio and numpy packages",
                                          width=150, parent=self)
        self.install.clicked.connect(lambda: ui.app.trigger("ocio.install"))
        form.addRow("", self.install)
        layout.addLayout(form)

        self.status = QLabel(self)
        self.status.setObjectName("pathLabel")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.refresh()

    # ---- Edits -------------------------------------------------------------------------------

    def _set(self, **changes: Any) -> None:
        if not self._updating:
            self.ui.app.run_command("ocio.set", **changes)

    def _on_config(self, _index: int) -> None:
        if self._updating:
            return
        value = self.config.currentData()
        if value == CUSTOM:
            self.ui.app.trigger("ocio.pick_config")
            self._shown = None
            self.refresh()  # cancelled: back to the config in effect
            return
        if value != self.api.settings()["config"]:
            self._set(config=value)

    def _on_preset(self, _index: int) -> None:
        name = self.preset.currentData()
        if self._updating or not name or name == CUSTOM_PRESET:
            return
        if name != self.api.current_preset():
            self.ui.app.run_command("ocio.preset_apply", name)
        self._shown = None
        self.refresh()

    def _on_delete_preset(self) -> None:
        name = self.api.current_preset()
        if name:
            self.ui.app.run_command("ocio.preset_delete", name)

    def _on_lut(self, _index: int) -> None:
        if self._updating:
            return
        value = str(self.lut.currentData() or "")
        current = self.api.settings()["lut"]
        if value == LOAD_LUT:
            value = pick_lut_file(self.ui.app.main_window(), self.api.prefs, current)
            if not value:
                self._shown = None
                self.refresh()  # cancelled
                return
        if value != current:
            self._set(lut=value)

    def _on_save_with_board(self, on: bool) -> None:
        if not self._updating:
            self.ui.app.run_command("ocio.save_with_board", on)

    # ---- Refresh -----------------------------------------------------------------------------

    def refresh(self) -> None:
        settings = self.api.settings()
        display = self.api.display()
        available = self.api.available()
        presets = self.api.presets()
        current_preset = self.api.current_preset()
        # The inspector refreshes its panels on every canvas refresh: rebuild the menus only on change.
        shown = (tuple(settings.values()), self.api.key(), available, self.api.saved_with_scene(), self.api.error,
                 tuple((p.name, p.source) for p in presets), current_preset)
        if shown == getattr(self, "_shown", None):
            return
        self._shown = shown
        managed = settings["mode"] == "ocio"
        config = self.api.config() if managed and available else None
        self._updating = True
        try:
            self._fill_presets(presets, current_preset)
            w.set_combo(self.mode, settings["mode"])
            self._fill_configs(settings["config"])
            shown_display = display.display if display is not None else settings["display"]
            shown_view = display.view if display is not None else settings["view"]
            self._fill_displays(config, shown_display)
            self._fill(self.view, cfg.views(config, shown_display) if config else [], shown_view)
            self._fill(self.look, cfg.looks(config) if config else [], settings["look"], ("", "None"))
            fill_colorspaces(self.input, config, settings["input"], (("", "Auto (file rules)"),))
            self._fill_luts(settings["lut"])
            w.set_combo(self.lut_mode, settings["lut_mode"])
            fill_colorspaces(self.lut_space, config, settings["lut_space"])
            w.set_combo(self.apply_view_to, settings["apply_view_to"])
            self.lut_on_display.setChecked(bool(settings["lut_on_display"]))
            self.save_with_board.setChecked(self.api.saved_with_scene())
            rules = self.api.rules(settings)
            own = sum(1 for r in rules if not r.source)
            text = f"{own} rule{'s' if own != 1 else ''}" if own else "None"
            if len(rules) > own:
                text += f" + {len(rules) - own} from plugins"
            self.rules_label.setText(text)
            from .rules_ui import context_text

            self.context_label.setText(context_text(settings.get("context", "")) or "None")
            self.rules_label.setToolTip("\n".join(
                f"{r.pattern} → {', '.join(x for x in (r.role, r.colorspace) if x)}" for r in rules))
        finally:
            self._updating = False
        on = managed and available
        for row in (self.config_row, self.display, self.view, self.look, self.input, self.rules_row,
                    self.context_row, self.apply_view_to, self.lut):
            self.form.setRowVisible(row, on)
        self.form.setRowVisible(self.lut_on_display, on and bool(settings["lut"]))
        self.form.setRowVisible(self.lut_mode, on and bool(settings["lut"]))
        self.form.setRowVisible(self.lut_space, on and bool(settings["lut"])
                                and settings["lut_mode"] == cfg.REPLACE_VIEW)
        self.form.setRowVisible(self.install, managed and not available)
        source = next((p.source for p in presets if p.name == current_preset), "")
        self.delete_preset.setEnabled(source == "user")
        self.status.setText(self._status(settings, display))

    def _fill_presets(self, presets: list[Any], current: str) -> None:
        self.preset.clear()
        if not current:
            self.preset.addItem("Custom", CUSTOM_PRESET)
        for preset in presets:
            label = preset.name if preset.source != "studio" else f"{preset.name} (studio)"
            self.preset.addItem(label, preset.name)
        w.set_combo(self.preset, current or CUSTOM_PRESET)

    def _fill_luts(self, current: str) -> None:
        self.lut.clear()
        self.lut.addItem("None", "")
        paths = recent_luts(self.api.prefs)
        if current and current not in paths:
            paths.insert(0, current)
        for path in paths:
            self.lut.addItem(os.path.basename(path) or path, path)
            self.lut.setItemData(self.lut.count() - 1, path, Qt.ToolTipRole)
        self.lut.addItem("Load LUT…", LOAD_LUT)
        w.set_combo(self.lut, current)

    def _fill_configs(self, current: str) -> None:
        env = cfg.env_config()
        choices = [(AUTO, f"$OCIO ({env})" if env else "Default (built-in ACES CG)")]
        choices += [(spec, label) for spec, label in cfg.BUILTIN_CONFIGS]
        if current and current not in [spec for spec, _label in choices]:
            choices.append((current, current))
        choices.append((CUSTOM, "Choose a file…"))
        self.config.clear()
        for value, label in choices:
            self.config.addItem(label, value)
        w.set_combo(self.config, current)

    def _fill_displays(self, config: Any, current: str) -> None:
        """The config's displays, SDR first; the HDR ones after a separator, marked "(HDR)"."""
        combo = self.display
        combo.clear()
        found = cfg.displays_sdr_first(config) if config else []
        for name, hdr in found:
            if hdr and combo.count() and not combo.itemData(combo.count() - 1, Qt.UserRole + 1):
                combo.insertSeparator(combo.count())
            combo.addItem(display_label(name, hdr), name)
            combo.setItemData(combo.count() - 1, hdr, Qt.UserRole + 1)
            if hdr:
                combo.setItemData(combo.count() - 1, cfg.HDR_WARNING, Qt.ToolTipRole)
        if current and combo.findData(current) < 0:
            combo.addItem(f"{current} (missing)", current)
        w.set_combo(combo, current)

    @staticmethod
    def _fill(combo: Any, names: list[str], current: str, first: tuple[str, str] | None = None) -> None:
        combo.clear()
        if first is not None:
            combo.addItem(first[1], first[0])
        for name in names:
            combo.addItem(name, name)
        if current and combo.findData(current) < 0:
            combo.addItem(f"{current} (missing)", current)
        w.set_combo(combo, current)

    def _status(self, settings: dict[str, str], display: Any) -> str:
        where = "Saved with this board" if self.api.saved_with_scene() else "Your preferences"
        if self.api.error:
            return f"⚠ {self.api.error}"
        if display is not None:
            lut = f" · LUT {display.lut.describe()}" if display.lut is not None else ""
            hdr = f" · ⚠ {cfg.HDR_WARNING}" if display.hdr else ""
            return f"{where} · {display.config.getName() or display.config_spec}{lut}{hdr}"
        if settings["mode"] == "ocio":
            return where
        return f"{where} · EXRs through the sRGB curve, other images as they are"


def activate_ocio_ui(ui: Any) -> None:
    session = ui.session
    app = ui.app
    api = session.services.require("color")
    panels: list[ColorPanel] = []

    def make_panel(parent: QWidget, _inspector: Any) -> ColorPanel:
        panel = ColorPanel(ui, parent)
        panels.append(panel)
        panel.destroyed.connect(lambda *_a, p=panel: p in panels and panels.remove(p))
        return panel

    ui.contribute("inspector.empty_panels", EmptyPanel("colour", 10, make_panel))

    state: dict[str, Any] = {"error": "", "hdr": ""}

    def sync(_event: Any = None) -> None:
        for panel in list(panels):
            try:
                panel.refresh()
            except RuntimeError:  # deleted with its inspector
                panels.remove(panel)
        display = api.display()  # brings api.error up to date
        if api.error and api.error != state["error"]:
            ui.status(f"Colour: {api.error}")
        state["error"] = api.error
        hdr = display.display if display is not None and display.hdr else ""
        if hdr and hdr != state["hdr"]:  # once, on switching to it
            ui.status(f"Colour: {hdr}: {cfg.HDR_WARNING}")
        state["hdr"] = hdr
        app.actions.refresh_states()

    ui.on(CHANGED, sync)

    def toggle() -> str:
        """Switch EXR images between the built-in sRGB view and OCIO colour management."""
        mode = "builtin" if api.settings()["mode"] == "ocio" else "ocio"
        session.run("ocio.set", mode=mode)
        if mode == "ocio" and not api.available():
            ui.status("OCIO isn't installed: Image → Install OCIO Support…")
        return mode

    def start_folder() -> str:
        """Where the file dialog opens: the folder of the config in use, of $OCIO, or the last one picked."""
        for spec in (api.settings().get("config", ""), cfg.env_config(), api.prefs.value("last_config_dir", "")):
            spec = str(spec or "")
            if spec and not spec.startswith("ocio://"):
                folder = spec if os.path.isdir(spec) else os.path.dirname(spec)
                if os.path.isdir(folder):
                    return folder
        return ""

    def pick_config() -> str:
        """Open an OCIO config file (.ocio / .ocioz) and show EXRs through it."""
        if not api.available(recheck=True):
            ui.status("OCIO isn't installed: Image → Install OCIO Support…")
            return ""
        path, _filter = QFileDialog.getOpenFileName(app.main_window(), "Open OCIO Config", start_folder(),
                                                    "OCIO configs (*.ocio *.ocioz);;All files (*)")
        if not path:
            return ""
        path = os.path.normpath(path)
        api.prefs.setValue("last_config_dir", os.path.dirname(path))
        if app.run_command("ocio.set", config=path, mode="ocio") is None:
            return ""  # refused (not a valid config): run_command reported why
        display = api.display()
        name = display.config.getName() if display is not None else ""
        ui.status(f"OCIO config: {name or os.path.basename(path)}")
        return path

    def pick_lut() -> str:
        """Open a LUT file (.cube, .3dl, .csp, .spi3d, .clf…) for the whole board, on top of the view."""
        if not api.available(recheck=True):
            ui.status("OCIO isn't installed: Image → Install OCIO Support…")
            return ""
        path = pick_lut_file(app.main_window(), api.prefs, api.settings()["lut"])
        if not path or app.run_command("ocio.set", lut=path) is None:
            return ""
        ui.status(f"LUT: {os.path.basename(path)}")
        return path

    def save_preset() -> str:
        """Save the colour settings in effect as a named preset."""
        name, ok = QInputDialog.getText(app.main_window(), "Save Colour Preset", "Preset name:",
                                        text=api.current_preset() or "")
        name = str(name or "").strip()
        if not ok or not name:
            return ""
        if app.run_command("ocio.preset_save", name) is None:
            return ""
        ui.status(f"Colour preset saved: {name}")
        return name

    def show_settings() -> None:
        """Show the Colour panel: the Attribute Editor with nothing selected."""
        session.selection.clear()
        ui.status("Colour settings: Attribute Editor (nothing selected)")

    def cycle_preset() -> str:
        """Show the board through the next colour preset (and say which in the status bar)."""
        name = session.run("ocio.preset_cycle", 1)
        ui.status(f"Colour: {name}")
        return name

    def install_support() -> None:
        """Install the opencolorio and numpy Python packages colour management needs (in the background)."""
        if api.available(recheck=True):
            api.changed()
            ui.status("OCIO support is already installed")
            return
        from pixelref.ui.package_jobs import package_runner

        runner = package_runner(app)

        def finished(result: dict[str, Any]) -> None:
            runner.finished.disconnect(finished)
            if result.get("ok") and api.available(recheck=True):
                api.changed()
                ui.status("OCIO support installed")
            elif result.get("ok"):
                ui.status("OCIO packages installed: restart pixelRef to use them")
            else:
                ui.status(f"Couldn't install OCIO support: {result.get('message', '')}")

        runner.finished.connect(finished)
        if not runner.start(lambda: session.packages.plan_install(list(PACKAGES), plugins=["ocio"])):
            runner.finished.disconnect(finished)
            ui.status("Another Python package install is running; try again when it's done")

    ui.command("toggle", toggle, undoable=False)
    ui.command("pick_config", pick_config, undoable=False, echo=False)
    ui.command("pick_lut", pick_lut, undoable=False, echo=False)
    ui.command("save_preset_as", save_preset, undoable=False, echo=False)
    ui.command("show_settings", show_settings, undoable=False, echo=False)
    ui.command("next_preset", cycle_preset, undoable=False, echo=False)
    ui.command("install_support", install_support, undoable=False)

    def edit_rules() -> bool:
        """Open the Colour Rules dialog (input colour space and role by file name)."""
        from .rules_ui import edit_rules as show

        return show(ui)

    ui.command("edit_rules", edit_rules, undoable=False, echo=False)
    ui.action("ocio.edit_rules", "ocio.edit_rules", "Colour Rules…",
              keywords="color colour rules pattern file name input colour space role log ocio", category="Image",
              icon="channels")
    ui.menu("canvas", "ocio.edit_rules", path="File/Preferences/Colour Management", group="ocio", order=3)

    def edit_context() -> bool:
        """Ask for the board's OCIO context variables ($SHOT…)."""
        from .rules_ui import edit_context as ask

        return ask(ui)

    ui.command("edit_context", edit_context, undoable=False, echo=False)
    ui.action("ocio.edit_context", "ocio.edit_context", "Colour Context…",
              keywords="color colour context variable shot seq ocio lut per-shot", category="Image", icon="channels")
    ui.menu("canvas", "ocio.edit_context", path="File/Preferences/Colour Management", group="ocio", order=4)

    ui.action("ocio.toggle", "ocio.toggle", "Toggle OCIO Colour Management",
              keywords="color colour management ocio aces display view srgb exr", category="Image",
              checked=lambda: api.settings()["mode"] == "ocio", icon="display")
    ui.action("ocio.pick_config", "ocio.pick_config", "Open OCIO Config…",
              keywords="color colour ocio config aces file open browse choose load", category="Image", icon="folder")
    ui.action("ocio.pick_lut", "ocio.pick_lut", "Load LUT…",
              keywords="lut cube 3dl look grade color colour ocio file open board", category="Image", icon="folder")
    ui.action("ocio.clear_lut", "ocio.set", "Remove Board LUT", kwargs={"lut": ""},
              keywords="lut cube none remove clear colour color", category="Image", icon="channels",
              enabled=lambda: bool(api.settings()["lut"]))
    ui.action("ocio.reload", "ocio.reload", "Reload OCIO Config and LUTs",
              keywords="color colour ocio config lut cube reload refresh", category="Image", icon="refresh")
    ui.action("ocio.save_preset", "ocio.save_preset_as", "Save Colour Preset…",
              keywords="color colour preset save ocio view display lut", category="Image", icon="save")
    ui.action("ocio.next_preset", "ocio.next_preset", "Next Colour Preset",
              keywords="color colour preset cycle next switch ocio view display lut", category="Image",
              icon="display")
    ui.action("ocio.show_settings", "ocio.show_settings", "Colour Settings",
              keywords="color colour settings ocio panel preferences management", category="Image", icon="display")
    ui.action("ocio.install", "ocio.install_support", "Install OCIO Support…",
              keywords="opencolorio ocio aces colour color management package install", category="Image",
              icon="download", enabled=lambda: not api.available())
    ui.bind(PRESET_KEY, "ocio.next_preset", scope="window")

    def selection_has_exr() -> bool:
        exr = session.services.get("exr")
        scene = session.scene
        return exr is not None and any(scene.has(n) and exr.is_exr(scene.get_node(n))
                                       for n in session.selection.names)

    ui.menu("canvas", "ocio.toggle", path="Image", group="exr", order=5, when=selection_has_exr)
    ui.menu("canvas", "ocio.pick_config", path="Image", group="exr", order=6, when=selection_has_exr)
    # Always reachable, EXR selected or not.
    ui.place_submenu("canvas", "File/Preferences/Colour Management", group="file.watch", order=10, icon="channels")
    ui.menu("canvas", "ocio.pick_config", path="File/Preferences/Colour Management", group="ocio", order=0)
    ui.menu("canvas", "ocio.pick_lut", path="File/Preferences/Colour Management", group="ocio", order=1)
    ui.menu("canvas", "ocio.reload", path="File/Preferences/Colour Management", group="ocio", order=2)
    ui.menu("canvas", "ocio.toggle", path="File/Preferences/Colour Management", group="ocio.mode", order=0)
    ui.menu("canvas", "ocio.next_preset", path="File/Preferences/Colour Management", group="ocio.mode", order=1)
    ui.menu("canvas", "ocio.save_preset", path="File/Preferences/Colour Management", group="ocio.mode", order=2)
    ui.menu("canvas", "ocio.install", path="Image", group="exr", order=11,
            when=lambda: selection_has_exr() and api.settings()["mode"] == "ocio" and not api.available())

    # ---- The viewer's colour button (every canvas tile header) ----------------------------------

    def run(command: str, *args: Any, **kwargs: Any) -> None:
        app.run_command(command, *args, **kwargs)

    def fill_header_menu(menu: QMenu) -> None:
        menu.clear()
        settings = api.settings()
        current = api.current_preset()
        for preset in api.presets():
            label = preset.name if preset.source != "studio" else f"{preset.name} (studio)"
            action = menu.addAction(label, lambda n=preset.name: run("ocio.preset_apply", n))
            action.setCheckable(True)
            action.setChecked(preset.name == current)
        menu.addSeparator()
        managed = settings["mode"] == "ocio"
        config = api.config() if managed and api.available() else None
        display = api.display()
        if config is not None:
            shown_display = display.display if display is not None else ""
            displays = menu.addMenu("Display")
            previous_hdr = True  # no separator before the first entry
            for name, hdr in cfg.displays_sdr_first(config):
                if hdr and not previous_hdr:
                    displays.addSeparator()
                previous_hdr = hdr
                action = displays.addAction(display_label(name, hdr), lambda n=name: run("ocio.set", display=n))
                action.setCheckable(True)
                action.setChecked(name == shown_display)
                if hdr:
                    action.setToolTip(cfg.HDR_WARNING)
            displays.setToolTipsVisible(True)
            views = menu.addMenu("View")
            for name in cfg.views(config, shown_display):
                action = views.addAction(name, lambda n=name: run("ocio.set", view=n))
                action.setCheckable(True)
                action.setChecked(display is not None and name == display.view)
            names = cfg.looks(config)
            if names:
                looks = menu.addMenu("Look")
                for value, label in [("", "None")] + [(n, n) for n in names]:
                    action = looks.addAction(label, lambda v=value: run("ocio.set", look=v))
                    action.setCheckable(True)
                    action.setChecked(settings["look"] == value)
            luts = menu.addMenu("LUT")
            none = luts.addAction("None", lambda: run("ocio.set", lut=""))
            none.setCheckable(True)
            none.setChecked(not settings["lut"])
            paths = recent_luts(api.prefs)
            if settings["lut"] and settings["lut"] not in paths:
                paths.insert(0, settings["lut"])
            for path in paths:
                action = luts.addAction(os.path.basename(path), lambda p=path: run("ocio.set", lut=p))
                action.setToolTip(path)
                action.setCheckable(True)
                action.setChecked(path == settings["lut"])
            luts.addAction("Load LUT…", lambda: app.trigger("ocio.pick_lut"))
            if settings["lut"]:
                luts.addSeparator()
                for mode, label in cfg.LUT_MODE_LABELS.items():
                    action = luts.addAction(label, lambda m=mode: run("ocio.set", lut_mode=m))
                    action.setCheckable(True)
                    action.setChecked(settings["lut_mode"] == mode)
                if settings["lut_mode"] == cfg.REPLACE_VIEW:
                    luts.addAction(f"LUT input: {settings['lut_space'] or '(choose…)'}",
                                   lambda: app.trigger("ocio.show_settings"))
            menu.addSeparator()
        toggle_action = menu.addAction("OCIO Colour Management", lambda: app.trigger("ocio.toggle"))
        toggle_action.setCheckable(True)
        toggle_action.setChecked(managed)
        menu.addAction("Save as Preset…", lambda: app.trigger("ocio.save_preset"))
        menu.addAction("Reload Config and LUTs", lambda: app.trigger("ocio.reload"))
        menu.addAction("Colour Settings…", lambda: app.trigger("ocio.show_settings"))

    def header_color_button(_view: Any) -> QToolButton:
        button = HeaderColorButton(api)
        button.setObjectName("headerMenuButton")
        button.setFocusPolicy(Qt.NoFocus)
        button.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        button.setIconSize(QSize(14, 14))
        button.setMenu(QMenu(button))
        button.setPopupMode(QToolButton.InstantPopup)
        button.setIcon(icon("display", "#8a93a3"))
        button.setMaximumWidth(BUTTON_WIDTH)
        button.setAccessibleName("Colour")
        button.setProperty("colorButton", True)

        def update_text(_event: Any = None) -> None:
            try:
                text = button_text(api)
                room = BUTTON_WIDTH - button.iconSize().width() - 34  # icon, padding, menu arrow
                button.setText(button.fontMetrics().elidedText(text, Qt.ElideMiddle, room))
            except RuntimeError:  # deleted with its tile
                pass

        button.menu().aboutToShow.connect(lambda: fill_header_menu(button.menu()))
        update_text()
        subscription = session.events.on(CHANGED, update_text)
        button.destroyed.connect(lambda *_a: subscription.dispose())
        return button

    ui.contribute("canvas.header_widgets", header_color_button)

    # ---- Any image: colour management of the images Qt reads (image.color) --------------------------

    cache = session.services.get("image_cache")
    if cache is not None:
        api.image_info = cache.color_info
        ui.track(lambda: setattr(api, "image_info", None))
        # Images take the look (grade, LUT) of a backdrop around them that they don't set themselves.
        cache.look_resolver = api.effective_attrs
        ui.track(lambda: setattr(cache, "look_resolver", None))

    def look_changed(event: Any) -> None:
        """A backdrop's look changed: the images inside it decode again. (Joining or leaving a
        backdrop needs nothing: a new parent rebuilds the image's item anyway.)"""
        if event.payload.get("attr") not in LOOK_ATTR_NAMES + ("ocio_context",):
            return
        node = session.scene.nodes.get(event.payload.get("name"))
        if node is None or not session.types.inherits(node.node_type, BACKDROP_TYPE):
            return
        canvas = getattr(app, "canvas", None)
        if canvas is not None and node.children:
            canvas.request_full_refresh()

    for kind in ("node.attr_changed", "node.attr_deleted"):
        ui.track(session.scene.event_stream.on(kind, look_changed))

    def color_key(attrs: dict[str, Any], info: dict[str, Any]) -> tuple:
        plan = api.plan_for(attrs, info)
        return plan.key if plan is not None else ()

    def color_snapshot(attrs: dict[str, Any], info: dict[str, Any]) -> Any:
        return api.display_for(attrs), api.plan_for(attrs, info)

    def color_apply(image: QImage, state: Any) -> QImage:
        from .imaging import apply_plan

        display, plan = state
        if display is None or plan is None:
            return image
        return apply_plan(image, (display, plan))

    ui.contribute("image.color", ImageColor(id="ocio", key=color_key, snapshot=color_snapshot, apply=color_apply))

    # Exports carry the display's colour space (an ICC profile) when it isn't sRGB, so a render
    # made on a Display P3 board opens right elsewhere.
    def output_color_space() -> Any:
        from .imaging import qt_space

        spec = api.output_spec()
        return qt_space(spec) if spec else None

    ui.canvas.output_color_space = output_color_space

    def forget_output() -> None:
        if ui.canvas.output_color_space is output_color_space:
            ui.canvas.output_color_space = None

    ui.track(forget_output)
    # The images Qt reads opened before this contribution (or with other settings) open again.
    board_cache = {"board": None}

    def board_state() -> tuple:
        display = api.display()
        return (display.key, display.apply_view_to, display.lut_on_display) if display is not None else ()

    def sync_images(_event: Any = None) -> None:
        now = board_state()
        if now == board_cache["board"]:
            return
        board_cache["board"] = now
        canvas = getattr(app, "canvas", None)
        if canvas is not None and any(n.node_type in COLOR_TYPES for n in session.scene.nodes.values()):
            canvas.request_full_refresh()  # new colour keys: images decode again (the old pixels stand in)

    sync_images()
    ui.on(CHANGED, sync_images)
    ui.track(lambda: getattr(app, "canvas", None) is not None and app.canvas.request_full_refresh())

    ui.contribute("inspector.sections", InspectorSection(
        key="image_color", title="Colour", order=32, generic=True,
        applies=lambda info: info.single and (info.node["type"] in COLOR_TYPES
                                             or session.types.inherits(info.node["type"], BACKDROP_TYPE)),
        build=lambda parent, _inspector: ImageColorSection(ui, parent),
    ))

    # ---- Many images at once: Image ▸ Colour Role / Input Colour Space / LUT ----------------------

    def selected_images() -> list[str]:
        scene = session.scene
        return [n for n in session.selection.names if scene.has(n) and scene.get_node(n).node_type in COLOR_TYPES]

    def shared(attr: str) -> str | None:
        """The value of ``attr`` all the selected images share, else None."""
        values = {str(session.scene.get_node(n).attrs.get(attr, "") or "") for n in selected_images()}
        return values.pop() if len(values) == 1 else None

    def managed_selected() -> bool:
        return api.settings()["mode"] == "ocio" and api.display() is not None and bool(selected_images())

    def set_selected(**values: Any) -> None:
        names = selected_images()
        if names:
            run("ocio.set_image_color", names, **values)

    def role_menu(menu: QMenu) -> None:
        current = shared("color_role")
        current = cfg.AUTO if current == "" else current
        tips = {cfg.AUTO: "Float pixels (EXR, float TIFF) are scene images, the rest display images",
                cfg.SCENE: "Through the board's view and LUT: renders, plates, textures",
                cfg.DISPLAY: "A finished picture (photo, concept art): only converted to the display"}
        for role in cfg.ROLES:
            action = menu.addAction(cfg.ROLE_LABELS[role], lambda r=role: set_selected(role=r))
            action.setToolTip(tips[role])
            action.setCheckable(True)
            action.setChecked(current == role)

    def input_menu(menu: QMenu) -> None:
        display = api.display()
        if display is None:
            return
        current = shared("colorspace")
        auto = menu.addAction("Auto (file rules, board default, sRGB)", lambda: set_selected(colorspace=""))
        auto.setCheckable(True)
        auto.setChecked(current == "")
        menu.addSeparator()
        for family, names in cfg.colorspaces_by_family(display.config).items():
            sub = menu.addMenu(icon("palette"), family)
            for name in names:
                action = sub.addAction(name, lambda n=name: set_selected(colorspace=n))
                action.setCheckable(True)
                action.setChecked(current == name)

    def lut_menu(menu: QMenu) -> None:
        if api.display() is None:
            return
        current = shared("lut")
        board = api.settings()["lut"]
        for value, label in (("", f"Board ({os.path.basename(board) if board else 'none'})"), ("none", "None")):
            action = menu.addAction(label, lambda v=value: set_selected(lut=v))
            action.setCheckable(True)
            action.setChecked(current == value)
        paths = recent_luts(api.prefs)
        if paths:
            menu.addSeparator()
        for path in paths:
            action = menu.addAction(os.path.basename(path), lambda p=path: set_selected(lut=p, lut_mode=cfg.AFTER_VIEW))
            action.setToolTip(path)
            action.setCheckable(True)
            action.setChecked(current == path)
        menu.addSeparator()

        def load() -> None:
            path = pick_lut_file(app.main_window(), api.prefs, current if current not in (None, "", "none") else "")
            if path:
                set_selected(lut=path, lut_mode=cfg.AFTER_VIEW)

        menu.addAction(icon("folder"), "Load LUT…", load)

    ui.menu("canvas", builder=role_menu, text="Colour Role", icon="display", path="Image", group="color", order=6,
            when=managed_selected)
    ui.menu("canvas", builder=input_menu, text="Input Colour Space", icon="palette", path="Image", group="color",
            order=7, when=managed_selected)
    ui.menu("canvas", builder=lut_menu, text="LUT", icon="channels", path="Image", group="color", order=8,
            when=managed_selected)

    # ---- Colour tags: the input colour space and LUT on each EXR (opt-in) ------------------------

    tags = ColorTags(ui, api)
    ui.overlay(tags.paint, order=45.0)
    ui.on(CHANGED, lambda _e: tags.forget())
    ui.on("document.changed", lambda _e: tags.forget())

    def toggle_tags() -> bool:
        """Show or hide the colour role, input colour space and LUT on each colour-managed image."""
        tags.set_shown(not tags.shown)
        return tags.shown

    ui.command("toggle_tags", toggle_tags, undoable=False, echo=False)
    ui.action("ocio.toggle_tags", "ocio.toggle_tags", "Show Colour Tags",
              keywords="color colour tag badge label input colorspace lut exr ocio show", category="Image",
              icon="label", checked=lambda: tags.shown)
    ui.menu("canvas", "ocio.toggle_tags", path="File/Preferences/Colour Management", group="ocio.mode", order=3)

    # ---- The LUT effect: any image -----------------------------------------------------------------

    ui.contribute("effects.processors", ("lut", lut_effect))

    def add_lut_effect() -> list[str]:
        """Add a LUT effect to the selected images: pick the LUT file (.cube, .3dl, .csp, .clf…)."""
        names = list(session.selection.names)
        if not names:
            ui.status("Select the images to grade first")
            return []
        path = pick_lut_file(app.main_window(), api.prefs, "")
        if not path:
            return []
        try:
            effect_lut(path)
        except (ImportError, ValueError) as exc:
            ui.status(f"Not a usable LUT: {exc}")
            return []
        return app.run_command("effects.add", "lut", names, path=path) or []

    def refresh_effects() -> None:
        """After a reload: draw the LUT effects again (an edited .cube file changes their key)."""
        canvas = getattr(app, "canvas", None)
        if canvas is not None:
            canvas.request_full_refresh()

    api.reload_hooks.append(refresh_effects)
    ui.track(lambda: refresh_effects in api.reload_hooks and api.reload_hooks.remove(refresh_effects))
    ui.command("add_lut_effect", add_lut_effect, undoable=False, echo=False)
    ui.action("ocio.add_lut_effect", "ocio.add_lut_effect", "Add LUT Effect…",
              keywords="lut cube effect grade look color colour filter png jpg image", category="Effects",
              icon="effects", enabled=lambda: bool(session.selection.names))
    ui.menu("canvas", "ocio.add_lut_effect", path="Effects/Add", group="effects.add.lut_file", order=0,
            when="selection.count > 0")


_lut_errors: set[str] = set()  # LUT files already reported (the effect runs on every redraw)


def effect_lut(path: str) -> Any:
    """``apply(rgb) -> rgb`` (…×3 float32, 0…1) of the LUT file at ``path`` for the *LUT* effect:
    read by OCIO when it is installed (every format it reads, tetrahedral, exactly as a board or
    image LUT), else by pixelRef's own ``.cube`` reader, which also takes the ``.cube`` files
    OCIO refuses (``LUT_IN_VIDEO_RANGE``). Raises ``ValueError`` (``ImportError``: no numpy)."""
    import numpy as np

    from . import cube

    try:
        cpu = cfg.file_lut_cpu(path)
    except ImportError:
        cpu, error = None, None
    except ValueError as exc:
        cpu, error = None, exc
    if cpu is not None:
        def apply(rgb: Any) -> Any:
            out = np.ascontiguousarray(rgb, dtype=np.float32).copy()
            cpu.applyRGB(out)
            return out

        return apply
    try:
        lut = cube.load(path)
    except ValueError:
        if error is not None and not str(path).lower().endswith(".cube"):
            raise error from None  # not a .cube: OCIO's reason is the one that matters
        raise
    return lut.apply


def lut_effect(image: QImage, params: dict[str, Any], _fx: Any) -> QImage:
    """effects.processors ``lut``: the picture's colours (straight alpha, 0…1) through a LUT file."""
    path = str(params.get("path", "") or "").strip()
    if not path:
        return image
    try:
        import numpy as np

        apply = effect_lut(path)
    except (ImportError, ValueError) as exc:
        if path not in _lut_errors:
            _lut_errors.add(path)
            log.warning("LUT effect: %s", exc)
        return image
    source = image if image.format() == QImage.Format_ARGB32 else image.convertToFormat(QImage.Format_ARGB32)
    width, height, stride = source.width(), source.height(), source.bytesPerLine()
    if width <= 0 or height <= 0:
        return image
    # ARGB32 is 0xAARRGGBB: B, G, R, A bytes in memory (little-endian).
    pixels = np.frombuffer(source.constBits(), np.uint8, count=stride * height).reshape(height, stride)
    pixels = pixels[:, :width * 4].reshape(height, width, 4)
    graded = apply(pixels[..., 2::-1].astype(np.float32) * (1.0 / 255.0))
    out = np.empty((height, width, 4), np.uint8)
    out[..., :3] = np.clip(graded[..., ::-1] * 255.0 + 0.5, 0, 255)
    out[..., 3] = pixels[..., 3]
    return QImage(out.data, width, height, width * 4, QImage.Format_ARGB32).copy()


class ColorTags:
    """canvas.overlays: a small label in the top-left corner of each colour-managed image (its
    role, input colour space and LUT), while the switch is on. Drawn over the canvas (never into
    exports, the minimap or cached tiles); the texts are worked out once per change."""

    HEIGHT = 16.0

    def __init__(self, ui: Any, api: Any) -> None:
        self.ui = ui
        self.api = api
        self.shown = bool(api.prefs.value("show_tags", False) in (True, "true", "1", 1))
        self._texts: dict[str, str] | None = None

    def forget(self) -> None:
        self._texts = None

    def texts(self) -> dict[str, str]:
        """{image node name: its tag}, recomputed after a colour or document change. EXRs and other
        scene images show their input colour space (and LUT); display images only when something is
        done to them or their role was picked by hand."""
        if self._texts is not None:
            return self._texts
        session = self.ui.session
        texts: dict[str, str] = {}
        if self.api.display() is not None:
            for name, node in session.scene.nodes.items():
                if node.node_type not in ("image", "sequence"):
                    continue
                found = self.api.describe_image(node)
                lut = f" \u00b7 {os.path.basename(found['lut'])}" if found["lut"] else ""
                if found["grade_text"]:
                    lut = " \u00b7 CDL" + lut
                if found["role_reason"] == "exr":
                    texts[name] = f"{found['input']}{lut}"
                elif found["role"] == cfg.SCENE:
                    texts[name] = f"Scene \u00b7 {found['input']}{lut}"
                elif found["managed"] or found["role_reason"] == "image":
                    target = f" \u2192 {found['output']}" if found["output"] else ""
                    texts[name] = f"{found['profile'] if found['qt'] else 'Display'}{target}{lut}"
        self._texts = texts
        return texts

    def text_for(self, name: str) -> str:
        return self.texts().get(name, "") if self.shown else ""

    def paint(self, view: Any, painter: QPainter) -> None:
        if not self.shown or not view.display.show_overlays:
            return
        texts = self.texts()
        if not texts:
            return
        canvas = self.ui.canvas
        bounds = QRectF(view.viewport().rect())
        font = QFont(painter.font())
        font.setPixelSize(10)
        metrics = QFontMetricsF(font)
        painter.save()
        try:
            painter.setFont(font)
            painter.setRenderHint(QPainter.Antialiasing, True)
            for name, text in texts.items():
                item = canvas.items.get(name)
                if item is None or not item.isVisible() or not view.display.shows(name):
                    continue
                try:
                    corner = view.to_viewport(item.scene_polygon()[0])
                except (RuntimeError, AttributeError, IndexError):
                    continue
                rect = QRectF(corner.x() + 1.0, corner.y() + 1.0, metrics.horizontalAdvance(text) + 10.0, self.HEIGHT)
                if not rect.intersects(bounds):
                    continue
                painter.setPen(Qt.NoPen)
                painter.setBrush(QColor(16, 20, 26, 200))
                painter.drawRoundedRect(rect, 3.0, 3.0)
                painter.setPen(QColor(230, 234, 240))
                painter.drawText(rect.adjusted(5.0, 0.0, 0.0, 0.0), Qt.AlignVCenter | Qt.AlignLeft, text)
        finally:
            painter.restore()

    def set_shown(self, on: bool) -> None:
        self.shown = bool(on)
        self.api.prefs.setValue("show_tags", self.shown)
        self.ui.app.actions.refresh_states()
        self.ui.app.update_views()
