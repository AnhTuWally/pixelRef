"""The Qt side of EXR support: the image decoder, the EXR View section, actions and keys."""

from __future__ import annotations

from typing import Any

from PySide6.QtWidgets import QLabel

from pixelref.plugin_api.contracts import ImageDecoder, InspectorSection, SelectionInfo
from pixelref.plugin_api.ui import widgets as w

from . import EXR_MIME, FLOAT_EXTS, FLOAT_MIMES, VIEW_ATTRS, VIEW_TYPES, decode, formats, matte
from .matte_ui import ChannelButton, MattePickTool, channel_image
from .reader import ExrReader, cdl_of, colorspace_of, context_of, lut_of, matte_of, view_of

EXPOSURE_STEP = 0.5  # stops per [ / ] press
PACKAGES = ("OpenEXR>=3.3", "numpy>=1.26")  # plugin.toml's [python] optional


def packages_available() -> bool:
    """Whether OpenEXR and numpy can be imported (looked up, not imported)."""
    import importlib
    import importlib.util

    importlib.invalidate_caches()  # packages installed a moment ago, into the live folder
    return all(importlib.util.find_spec(name) is not None for name in ("OpenEXR", "numpy"))


class ExrViewSection(w.InspectorSection):
    """Layer, channel, exposure and gamma of the selected EXR image or sequence."""

    def __init__(self, ui: Any, parent: Any) -> None:
        super().__init__("exr_view", "EXR View", parent)
        self.ui = ui
        self.api = ui.session.services.require("exr")
        self._name: str | None = None
        self._updating = False
        specs = {attr.name: attr for attr in VIEW_ATTRS}

        self.layer = w.make_combo((("", decode.BASE_LABEL),), self)
        self.layer.setToolTip("The EXR layer (AOV) shown")
        self.layer.currentIndexChanged.connect(self._on_layer)
        self.form.addRow("Layer", self.layer)

        self.channel = w.make_combo(tuple((c, decode.CHANNEL_LABELS[c]) for c in decode.CHANNELS), self)
        self.channel.setToolTip("Show the colour, or one channel as grey")
        self.channel.currentIndexChanged.connect(self._on_channel)
        self.form.addRow("Channel", self.channel)

        self.exposure = w.fields.editor_for(specs["exposure"], self)
        self.exposure.setToolTip("Exposure in stops ([ and ] step it by half a stop)")
        w.fields.bind_edits(ui.app, self.exposure, lambda v: self._set(exposure=v), label="EXR exposure")
        self.form.addRow("Exposure", self.exposure)

        self.gamma = w.fields.editor_for(specs["gamma"], self)
        self.gamma.setToolTip("Display gamma after the sRGB curve (1 = sRGB)")
        w.fields.bind_edits(ui.app, self.gamma, lambda v: self._set(gamma=v), label="EXR gamma")
        self.form.addRow("Gamma", self.gamma)

        # Transparency: the image's alpha from a matte layer (exr.set_matte). The usual case is
        # clicking the channels to remove (thumbnails, or the pick tool on the canvas); the
        # expression, invert and mode are under Advanced.
        self.matte_summary = QLabel("Opaque", self)
        self.matte_summary.setWordWrap(True)
        pick = w.make_tool_button("Pick on Image", "Click the parts of the image to make transparent", width=96,
                                  parent=self)
        pick.clicked.connect(self._pick)
        self.form.addRow("Transparent", w.hrow(self, self.matte_summary, None, pick))

        self.matte_layer = w.make_combo((("", decode.BASE_LABEL),), self)
        self.matte_layer.setToolTip("The EXR layer holding the mattes (white = what can be made transparent)")
        self.matte_layer.currentIndexChanged.connect(self._on_matte_layer)
        self.form.addRow("Matte layer", self.matte_layer)

        self.matte_buttons = [ChannelButton(role, self) for role in matte.ROLES]
        for button in self.matte_buttons:
            button.clicked.connect(lambda _checked=False, b=button: self._toggle(b.role))
        self.matte_row = w.hrow(self, *self.matte_buttons, None)
        self.form.addRow("", self.matte_row)

        self.advanced = w.make_tool_button("Advanced", "The matte as an expression, invert and mode",
                                           checkable=True, width=72, parent=self)
        self.advanced.toggled.connect(self._show_advanced)
        self.form.addRow("", w.hrow(self, self.advanced, None))

        self.matte_channels = w.fields.editor_for(specs["matte_channels"], self)
        self.matte_channels.setToolTip("The matte from the layer's channels: r, 1-r-g, 0.5*r+0.5*g "
                                       "(linear values, before the view). Empty: no matte")
        w.fields.bind_edits(ui.app, self.matte_channels, lambda v: self._set_matte(channels=str(v or "")),
                            label="EXR matte")
        self.matte_invert = w.fields.editor_for(specs["matte_invert"], self)
        w.fields.bind_edits(ui.app, self.matte_invert, lambda v: self._set_matte(invert=bool(v)),
                            label="EXR matte")
        self.matte_expression_row = w.hrow(self, self.matte_channels, self.matte_invert, QLabel("Invert", self))
        self.form.addRow("Matte", self.matte_expression_row)

        self.matte_mode = w.make_combo(tuple((m, decode.MATTE_MODE_LABELS[m]) for m in decode.MATTE_MODES), self)
        self.matte_mode.setToolTip("Multiply the image's alpha by the matte, or replace it")
        self.matte_mode.currentIndexChanged.connect(self._on_matte_mode)
        self.form.addRow("Matte mode", self.matte_mode)
        self._show_advanced(False)
        self._shown_layer = ""  # the matte layer the buttons show (the image's, or a likely one)
        self._shown_for = ""  # … for this image

        reset = w.make_tool_button("Reset", "Beauty layer, exposure 0, gamma 1, RGB", width=56, parent=self)
        reset.clicked.connect(lambda: self._name and ui.app.run_command("exr.reset_view", [self._name]))
        self.info = QLabel(self)
        self.info.setObjectName("dimLabel")
        self.form.addRow(w.hrow(self, reset, None, self.info))

    def refresh(self, info: SelectionInfo) -> None:
        self._name = info.names[0] if info.single else None
        if self._name is None:
            return
        node = self.ui.session.scene.get_node(self._name)
        layer, exposure, gamma, channel = view_of(node.attrs)
        exr = self.api.info(node)
        layers = list(decode.layer_table(exr)) if exr is not None else []
        self._updating = True
        try:
            self.layer.clear()
            for name in layers or [""]:
                self.layer.addItem(decode.layer_label(name), name)
            if layer and layer not in layers:
                self.layer.addItem(f"{layer} (missing)", layer)
            w.set_combo(self.layer, layer)
            w.set_combo(self.channel, channel)
            self._refresh_matte(node, exr, layers)
            display = self._display()
        finally:
            self._updating = False
        if exr is not None:
            width, height = exr.size or (0, 0)
            count = len(layers)
            parts = f" · {len(exr.parts)} parts" if len(exr.parts) > 1 else ""
            shown = f" · {display.view}" if display is not None else ""
            self.info.setText(f"{width} × {height} · {decode.pixel_type_label(exr)} · "
                              f"{count} layer{'s' if count != 1 else ''}{parts}{shown}")
        else:
            self.info.setText("")

    def _display(self) -> Any:
        color = self.ui.session.services.get("color")
        return color.display() if color is not None else None

    def _set(self, **view: Any) -> None:
        if not self._updating and self._name:
            self.ui.app.run_command("exr.set_view", [self._name], **view)

    def _refresh_matte(self, node: Any, exr: Any, layers: list[str]) -> None:
        """The transparency rows (called with ``_updating`` set)."""
        attrs = node.attrs
        expression = str(attrs.get("matte_channels", "") or "")
        invert = bool(attrs.get("matte_invert", False))
        layer = str(attrs.get("matte_layer", "") or "")
        if not expression and exr is not None:  # no matte yet: the layer looked at, else the likeliest
            kept = self._shown_for == node.name and self._shown_layer in layers
            layer = self._shown_layer if kept else (matte.default_layer(exr) or layer)
        self._shown_layer, self._shown_for = layer, node.name
        self.matte_layer.clear()
        for name in (matte.candidate_layers(exr) if exr is not None else []) or [""]:
            self.matte_layer.addItem(decode.layer_label(name), name)
        if layer and layer not in layers:
            self.matte_layer.addItem(f"{layer} (missing)", layer)
        w.set_combo(self.matte_layer, layer)
        self.matte_channels.write(expression)
        self.matte_invert.write(invert)
        w.set_combo(self.matte_mode, str(attrs.get("matte_mode", "multiply") or "multiply"))
        roles = matte.removed(expression, invert)
        if roles is None:
            self.matte_summary.setText(f"Custom matte <i>{expression}</i> (see Advanced)")
            self.advanced.setChecked(True)
        elif roles:
            self.matte_summary.setText(f"where {matte.describe(layer, roles)} is white")
        else:
            self.matte_summary.setText("Nowhere (click a channel below, or Pick on Image)")
        table = decode.layer_table(exr) if exr is not None else {}
        have = matte.layer_roles(table[layer]) if layer in table else ()
        source = self.api.source(node)
        for button in self.matte_buttons:
            button.setVisible(button.role in have)
            if button.role in have:
                image = channel_image(source, exr, layer, button.role, 160)
                button.show_channel(image, layer, bool(roles) and button.role in roles)
                button.setEnabled(roles is not None)

    def _show_advanced(self, shown: bool) -> None:
        for row in (self.matte_expression_row, self.matte_mode):
            self.form.setRowVisible(row, shown)

    def _pick(self) -> None:
        if self._name:
            self.ui.app.run_command("exr.start_make_transparent")

    def _toggle(self, role: str) -> None:
        if not self._updating and self._name:
            self.ui.app.run_command("exr.toggle_transparent", self._name, self._shown_layer, role)

    def _set_matte(self, **matte: Any) -> None:
        if not self._updating and self._name:
            self.ui.app.run_command("exr.set_matte", [self._name], **matte)

    def _on_matte_layer(self, _index: int) -> None:
        if self._updating or not self._name:
            return
        layer = str(self.matte_layer.currentData() or "")
        attrs = self.ui.session.scene.get_node(self._name).attrs
        if attrs.get("matte_channels"):
            self._set_matte(layer=layer)  # a matte in use reads from the new layer
        else:  # nothing transparent yet: just show that layer's channels
            self._shown_layer = layer
            node = self.ui.session.scene.get_node(self._name)
            self._updating = True
            try:
                exr = self.api.info(node)
                table = decode.layer_table(exr) if exr is not None else {}
                have = matte.layer_roles(table[layer]) if layer in table else ()
                for button in self.matte_buttons:
                    button.setVisible(button.role in have)
                    if button.role in have:
                        button.show_channel(channel_image(self.api.source(node), exr, layer, button.role, 160),
                                            layer, False)
            finally:
                self._updating = False

    def _on_matte_mode(self, _index: int) -> None:
        self._set_matte(mode=str(self.matte_mode.currentData() or "multiply"))

    def _on_layer(self, _index: int) -> None:
        self._set(layer=str(self.layer.currentData() or ""))

    def _on_channel(self, _index: int) -> None:
        self._set(channel=str(self.channel.currentData() or "rgb"))



def activate_exr_ui(ui: Any) -> None:
    session = ui.session
    api = session.services.require("exr")

    cache = session.services.require("image_cache")
    # "display": the OCIO display of the ocio plugin (None: plain sRGB), kept up to date on the
    # main thread; images opening take it with them (``snapshot``) to decode with on worker threads.
    state: dict[str, Any] = {"decoder": None, "display": None, "color_key": ()}

    def current_display() -> tuple[Any, tuple]:
        color = session.services.get("color")
        display = color.display() if color is not None else None
        return display, (display.key if display is not None else ())

    def view_key(attrs: dict[str, Any]) -> tuple:
        # A matte changes the pixels whatever the colour settings: only boards that use one get it.
        matte = matte_of(attrs)
        return view_of(attrs) + ((("matte",) + matte) if matte else ()) + ((colorspace_of(attrs),) + lut_of(attrs) + cdl_of(attrs) + context_of(attrs)
                                 + state["color_key"]
                                 if state["display"] is not None else ())

    def snapshot(attrs: dict[str, Any]) -> Any:
        display = state["display"]
        # A backdrop's context variables ($SHOT…) go with the image (see the ocio plugin).
        return display.for_attrs(attrs) if display is not None and hasattr(display, "for_attrs") else display

    def open_reader(source: Any, attrs: dict[str, Any], display: Any = None) -> ExrReader:
        return ExrReader(source, attrs, display)

    # Items showing EXRs were built before the decoder existed (a placeholder card): rebuild
    # them when it comes or goes (the refresh is deferred to the event loop, so on deactivation
    # it runs after this plugin's contributions are removed).
    def rebuild_if_exr() -> None:
        scene = session.scene
        if any(node.node_type in VIEW_TYPES and api.is_exr(node) for node in scene.nodes.values()):
            ui.canvas.request_full_refresh()

    def start_decoding() -> bool:
        """Contribute the decoder once OpenEXR and numpy can be imported. True when it is in."""
        if state["decoder"] is None and packages_available():
            state["display"], state["color_key"] = current_display()
            state["decoder"] = ui.contribute("image.decoders", ImageDecoder(
                id="exr", exts=frozenset(FLOAT_EXTS), mimes=FLOAT_MIMES,
                open_reader=open_reader, view_key=view_key, snapshot=snapshot, label="EXR"))
            rebuild_if_exr()
        return state["decoder"] is not None

    def sync_display(_event: Any = None) -> None:
        """The colour settings may have changed: show EXRs through the new display."""
        display, key = current_display()
        if key != state["color_key"] or (display is None) != (state["display"] is None):
            state["display"], state["color_key"] = display, key
            if state["decoder"] is not None:
                rebuild_if_exr()  # new view keys: the EXRs decode again (the old pixels stand in)
        inspector = session.services.get("inspector")
        for panel in list(getattr(inspector, "panels", ())):  # the Input menu lists the new config's spaces
            panel.refresh()

    ui.on("ocio.changed", sync_display)

    # Without the packages, EXR cards say how to get them (instead of "switch on the plugin").
    previous_hints = {mime: cache.hints.get(mime) for mime in FLOAT_MIMES}
    cache.hints[EXR_MIME] = ("OpenEXR", "Right-click → Image → Install EXR Support…")
    for mime in formats.MIMES:
        cache.hints[mime] = (formats.LABELS[mime], "Right-click → Image → Install EXR Support…")
    cache.forget_placeholders()

    def restore_hint() -> None:
        for mime, hint in previous_hints.items():
            if hint is not None:
                cache.hints[mime] = hint
            else:
                cache.hints.pop(mime, None)
        cache.forget_placeholders()

    ui.track(restore_hint)
    if not start_decoding():
        rebuild_if_exr()  # the cards now carry the install hint
    ui.track(rebuild_if_exr)

    def install_support() -> None:
        """Install the OpenEXR and numpy Python packages EXR images need (in the background)."""
        if start_decoding():
            ui.status("EXR support is already installed")
            return
        from pixelref.ui.package_jobs import package_runner

        runner = package_runner(ui.app)

        def finished(result: dict[str, Any]) -> None:
            runner.finished.disconnect(finished)
            if result.get("ok") and start_decoding():
                ui.status("EXR support installed: EXR images now show their pixels")
            elif result.get("ok"):
                ui.status("EXR packages installed: restart pixelRef to show EXR images")
            else:
                ui.status(f"Couldn't install EXR support: {result.get('message', '')}")

        runner.finished.connect(finished)
        if not runner.start(lambda: session.packages.plan_install(list(PACKAGES), plugins=["exr"])):
            runner.finished.disconnect(finished)
            ui.status("Another Python package install is running; try again when it's done")

    ui.command("install_support", install_support, undoable=False)
    ui.action("exr.install", "exr.install_support", "Install EXR Support…",
              keywords="openexr numpy package hdr exr install", category="Image", icon="download",
              enabled=lambda: state["decoder"] is None)

    def selection_has_exr() -> bool:
        scene = session.scene
        return any(scene.has(n) and scene.get_node(n).node_type in VIEW_TYPES and api.is_exr(scene.get_node(n))
                   for n in session.selection.names)

    ui.contribute("inspector.sections", InspectorSection(
        key="exr_view", title="EXR View", order=31, generic=True,  # keeps a sequence's Attributes editor
        applies=lambda info: info.single and info.node["type"] in VIEW_TYPES
        and api.is_exr(session.scene.get_node(info.names[0])),
        build=lambda parent, _inspector: ExrViewSection(ui, parent),
    ))

    ui.register_tool(MattePickTool(ui))

    def start_make_transparent() -> None:
        """Click the parts of the selected EXR (or any EXR) to make transparent, from its matte
        layers: hovering shows what a click removes; Shift+click brings it back; Enter or Esc ends."""
        ui.tools.activate("exr.matte_pick")

    ui.command("start_make_transparent", start_make_transparent, undoable=False)
    ui.action("exr.make_transparent", "exr.start_make_transparent", "Make Transparent…",
              keywords="matte alpha backdrop remove background holdout exr transparent cut out",
              category="Image", icon="pick")
    ui.action("exr.clear_matte", "exr.clear_matte", "Make Opaque Again",
              keywords="matte alpha transparent remove clear exr", category="Image", icon="refresh")

    def selection_has_matte() -> bool:
        scene = session.scene
        return selection_has_exr() and any(scene.has(n) and scene.get_node(n).attrs.get("matte_channels")
                                           for n in session.selection.names)

    ui.action("exr.exposure_up", "exr.adjust_exposure", "Exposure Up (EXR)", args=[EXPOSURE_STEP],
              keywords="brighter stop hdr exr exposure", category="Image", icon="exposure_up")
    ui.action("exr.exposure_down", "exr.adjust_exposure", "Exposure Down (EXR)", args=[-EXPOSURE_STEP],
              keywords="darker stop hdr exr exposure", category="Image", icon="exposure_down")
    ui.action("exr.cycle_channel", "exr.cycle_channel", "Cycle Channel (EXR)",
              keywords="red green blue alpha luminance exr channel", category="Image", icon="channels")
    ui.action("exr.reset_view", "exr.reset_view", "Reset EXR View",
              keywords="exposure gamma layer channel exr default", category="Image", icon="refresh")
    ui.bind("]", "exr.exposure_up", when=selection_has_exr, scope="canvas")
    ui.bind("[", "exr.exposure_down", when=selection_has_exr, scope="canvas")
    for order, key in enumerate(("exr.exposure_up", "exr.exposure_down", "exr.cycle_channel", "exr.reset_view")):
        ui.menu("canvas", key, path="Image", group="exr", order=order, when=selection_has_exr)
    ui.menu("canvas", "exr.make_transparent", path="Image", group="exr_matte", order=0, when=selection_has_exr)
    ui.menu("canvas", "exr.clear_matte", path="Image", group="exr_matte", order=1, when=selection_has_matte)
    ui.menu("canvas", "exr.install", path="Image", group="exr", order=10,
            when=lambda: state["decoder"] is None and selection_has_exr())
