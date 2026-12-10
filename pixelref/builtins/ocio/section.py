"""The Attribute Editor's *Colour* section: how one image (any format) is colour-managed.

Its role (scene / display), its input colour space, its LUT, and a line saying
what is done to it and why. EXRs are always scene images (no role row).
"""

from __future__ import annotations

import os
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel, QLineEdit

from pixelref.plugin_api.ui import widgets as w

from . import COLOR_TYPES
from . import config as cfg
from .rules_ui import context_text, parse_context
from .widgets import ColorSpaceCombo, GradeRows, fill_colorspaces, pick_lut_file, recent_luts

LOAD_LUT = "\0load"  # the LUT menu's "Load LUT…"


class ImageColorSection(w.InspectorSection):
    """Role, input colour space and LUT of the selected image or sequence."""

    def __init__(self, ui: Any, parent: Any) -> None:
        super().__init__("image_color", "Colour", parent)
        self.ui = ui
        self.api = ui.session.services.require("color")
        self._name: str | None = None
        self._updating = False

        self.role = w.make_combo(tuple((r, cfg.ROLE_LABELS[r]) for r in cfg.ROLES), self)
        self.role.setToolTip("Scene: through the board's view and LUT (renders, plates)\n"
                             "Display: a finished picture (photos, concept art), only converted to the display\n"
                             "Auto: float pixels are scene, the rest display")
        self.role.activated.connect(lambda _i: self._set(role=str(self.role.currentData())))
        self.form.addRow("Role", self.role)

        self.colorspace = ColorSpaceCombo(self)
        self.colorspace.setToolTip("The OCIO colour space the pixels are in; type to search")
        self.colorspace.chosen.connect(lambda name: self._set(colorspace=name))
        self.form.addRow("Input", self.colorspace)

        self.lut = w.make_combo((), self)
        self.lut.setToolTip("A LUT for this image (.cube and the other formats OCIO reads), the board's, or none")
        self.lut.activated.connect(self._on_lut)
        self.form.addRow("LUT", self.lut)

        self.lut_mode = w.make_combo(tuple((m, cfg.LUT_MODE_LABELS[m]) for m in cfg.LUT_MODES), self)
        self.lut_mode.setToolTip("After view: the LUT goes on top of the OCIO view\n"
                                 "Instead of view: the pixels go into the LUT's input colour space, "
                                 "and the LUT makes the display picture")
        self.lut_mode.activated.connect(lambda _i: self._set(lut_mode=str(self.lut_mode.currentData())))
        self.form.addRow("LUT mode", self.lut_mode)

        self.lut_space = ColorSpaceCombo(self)
        self.lut_space.setToolTip("The colour space the LUT expects (e.g. a log space for a show LUT)")
        self.lut_space.chosen.connect(lambda name: self._set(lut_space=name))
        self.form.addRow("LUT input", self.lut_space)

        self.grade = GradeRows(ui, self.form, self)

        self.context = QLineEdit(self)
        self.context.setPlaceholderText("SHOT=010")
        self.context.setToolTip("OCIO context variables for the images inside (LUT paths and the config can "
                                "use $SHOT); they go on top of the board's")
        self.context.editingFinished.connect(self._on_context)
        self.form.addRow("Context", self.context)

        self.why = QLabel(self)
        self.why.setObjectName("dimLabel")
        self.why.setWordWrap(True)
        self.why.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.form.addRow(self.why)

    def refresh(self, info: Any) -> None:
        self._name = info.names[0] if info.single else None
        if self._name is None:
            return
        node = self.ui.session.scene.get_node(self._name)
        if node.node_type not in COLOR_TYPES:
            self._refresh_backdrop(node)
            return
        attrs = node.attrs
        display = self.api.display()
        found = self.api.describe_image(node)
        is_exr = found["role_reason"] == "exr"
        scene = found["role"] == cfg.SCENE
        own_lut = str(attrs.get("lut", "") or "")
        mode = str(attrs.get("lut_mode", "") or cfg.AFTER_VIEW)
        has_own = bool(own_lut) and own_lut != cfg.NO_LUT
        graded = display is not None and (scene or has_own or display.lut_on_display)
        self._updating = True
        try:
            self.form.setRowVisible(self.context, False)
            self.form.setRowVisible(self.role, not is_exr)
            w.set_combo(self.role, str(attrs.get("color_role", "") or cfg.AUTO))
            self.form.setRowVisible(self.colorspace, display is not None and scene)
            self.form.setRowVisible(self.lut, graded)
            self.form.setRowVisible(self.lut_mode, graded and has_own)
            self.form.setRowVisible(self.lut_space, graded and has_own and mode == cfg.REPLACE_VIEW)
            if display is not None:
                auto = "" if not scene else self._auto_input(display, node)
                fill_colorspaces(self.colorspace, display.config, str(attrs.get("colorspace", "") or ""),
                                 (("", f"Auto ({auto})"),))
                self._fill_luts(display, own_lut)
                w.set_combo(self.lut_mode, mode)
                fill_colorspaces(self.lut_space, display.config, str(attrs.get("lut_space", "") or ""))
            self.grade.show(self._name if display is not None else None, attrs.get("cdl"))
            self.why.setText(found["text"])
        finally:
            self._updating = False

    def _refresh_backdrop(self, node: Any) -> None:
        """A backdrop: its look (LUT and grade), which the images inside it take when they set
        none of their own."""
        attrs = node.attrs
        display = self.api.display()
        own_lut = str(attrs.get("lut", "") or "")
        mode = str(attrs.get("lut_mode", "") or cfg.AFTER_VIEW)
        has_own = bool(own_lut) and own_lut != cfg.NO_LUT
        inside = self.api.images_inside(node.name)
        self._updating = True
        try:
            self.form.setRowVisible(self.role, False)
            self.form.setRowVisible(self.colorspace, False)
            self.form.setRowVisible(self.lut, display is not None)
            self.form.setRowVisible(self.lut_mode, display is not None and has_own)
            self.form.setRowVisible(self.lut_space, display is not None and has_own and mode == cfg.REPLACE_VIEW)
            if display is not None:
                self._fill_luts(display, own_lut)
                w.set_combo(self.lut_mode, mode)
                fill_colorspaces(self.lut_space, display.config, str(attrs.get("lut_space", "") or ""))
            self.grade.show(node.name if display is not None else None, attrs.get("cdl"))
            self.form.setRowVisible(self.context, display is not None)
            if not self.context.hasFocus():
                self.context.setText(context_text(attrs.get("ocio_context")))
            count = f"{len(inside)} image{'s' if len(inside) != 1 else ''}"
            self.why.setText(f"Look for the {count} inside: those without a LUT or grade of their own take "
                             "this one." if display is not None else "Colour management is off")
        finally:
            self._updating = False

    def _on_context(self) -> None:
        if self._updating or not self._name:
            return
        current = self.ui.session.scene.get_node(self._name).attrs.get("ocio_context")
        try:
            variables = parse_context(self.context.text())
        except ValueError as exc:
            self.ui.status(str(exc))
            self.context.setText(context_text(current))
            return
        if dict(cfg.context_pairs(variables)) != dict(cfg.context_pairs(current)):
            self.ui.app.run_command("ocio.set_context", variables, nodes=[self._name])

    def _auto_input(self, display: cfg.Display, node: Any) -> str:
        """The input colour space the image gets when it sets none."""
        attrs = dict(node.attrs, colorspace="")
        if self.api.session.services.get("exr") is not None and self.api.session.services.get("exr").is_exr(node):
            return display.input_source("", self.api.image_name(attrs))[0]
        plan = self.api.plan_for(dict(attrs, color_role=cfg.SCENE))
        return plan.input if plan is not None else ""

    def _fill_luts(self, display: cfg.Display, own: str) -> None:
        board = display.lut.name if display.lut is not None else "none"
        self.lut.clear()
        self.lut.addItem(f"Board ({board})", "")
        self.lut.addItem("None", cfg.NO_LUT)
        paths = recent_luts(self.api.prefs)
        if own and own != cfg.NO_LUT and own not in paths:
            paths.insert(0, own)
        for path in paths:
            self.lut.addItem(os.path.basename(path) or path, path)
            self.lut.setItemData(self.lut.count() - 1, path, Qt.ToolTipRole)
        self.lut.addItem("Load LUT…", LOAD_LUT)
        w.set_combo(self.lut, own)

    def _on_lut(self, _index: int) -> None:
        if self._updating or not self._name:
            return
        value = str(self.lut.currentData() or "")
        own = str(self.ui.session.scene.get_node(self._name).attrs.get("lut", "") or "")
        if value == LOAD_LUT:
            path = pick_lut_file(self.ui.app.main_window(), self.api.prefs, own if own != cfg.NO_LUT else "")
            if not path:
                self._updating = True
                try:
                    w.set_combo(self.lut, own)  # cancelled
                finally:
                    self._updating = False
                return
            value = path
        if value != own:
            self._set(lut=value)

    def _set(self, **values: Any) -> None:
        if not self._updating and self._name:
            self.ui.app.run_command("ocio.set_image_color", [self._name], **values)
