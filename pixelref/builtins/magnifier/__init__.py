"""Magnifier plugin: linked Input capture region and magnified Output viewer frame."""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

from pixelref.plugin_api import (
    CAP_COLORABLE,
    CAP_CONTENT,
    CAP_OVERLAY,
    Attr,
    CommandError,
    NodeType,
    StyleProfile,
    xform,
)

INPUT_TYPE = "magnifier_input"
OUTPUT_TYPE = "magnifier_output"

SHAPES = ("rect", "circle")
CONNECTORS = ("callout", "line", "none")
SAMPLINGS = ("smooth", "pixel")

DEFAULT_INPUT_SIZE = [120.0, 120.0]
MIN_INPUT_SIZE = 16.0
MAX_INPUT_SIZE = 8192.0

DEFAULT_MULTIPLIER = 3.0
MIN_MULTIPLIER = 1.0
MAX_MULTIPLIER = 32.0
MULTIPLIER_STEPS = (1.0, 1.5, 2.0, 3.0, 4.0, 6.0, 8.0, 12.0, 16.0, 24.0, 32.0)

DEFAULT_OUTPUT_SIZE = [DEFAULT_INPUT_SIZE[0] * DEFAULT_MULTIPLIER, DEFAULT_INPUT_SIZE[1] * DEFAULT_MULTIPLIER]
DEFAULT_GAP = 80.0


def _clamp_side(v: Any, minimum: float = MIN_INPUT_SIZE, maximum: float = MAX_INPUT_SIZE) -> float:
    return max(minimum, min(maximum, float(v)))


def _clamp_mult(v: Any) -> float:
    return round(max(MIN_MULTIPLIER, min(MAX_MULTIPLIER, float(v))), 3)


def _box_bounds(_session: Any, node: Any) -> list[float]:
    size = node.attrs.get("size", DEFAULT_INPUT_SIZE)
    w = max(1.0, float(size[0])) if len(size) >= 1 else DEFAULT_INPUT_SIZE[0]
    h = max(1.0, float(size[1])) if len(size) >= 2 else DEFAULT_INPUT_SIZE[1]
    return [0.0, 0.0, w, h]


MAGNIFIER_INPUT_NODE_TYPE = NodeType(
    name=INPUT_TYPE,
    inherits="canvas_node",
    label="Magnifier Input",
    category="Viewers",
    capabilities=frozenset({CAP_CONTENT, CAP_COLORABLE, CAP_OVERLAY}),
    color_attr="border_color",
    quick_attrs=("shape", "border_color", "border_width", "label"),
    compute={"local_bounds": _box_bounds},
    doc="Movable capture aperture on the board feeding a linked Magnifier Output viewer.",
    attrs=(
        Attr("size", "float2", list(DEFAULT_INPUT_SIZE), minimum=MIN_INPUT_SIZE, group="Magnifier",
             doc="Width and height of the captured region on the board"),
        Attr("shape", "enum", "rect", choices=SHAPES, group="Appearance",
             doc="Aperture shape: rectangle or circle"),
        Attr("border_color", "color", [90, 175, 255], group="Appearance",
             doc="Outline and callout connector color"),
        Attr("border_width", "float", 2.0, minimum=0.5, maximum=24.0, step=0.5, group="Appearance",
             doc="Outline width in canvas units"),
        Attr("label", "string", "", group="Magnifier",
             doc="Optional label shown beside the frame"),
    ),
)

MAGNIFIER_OUTPUT_NODE_TYPE = NodeType(
    name=OUTPUT_TYPE,
    inherits="canvas_node",
    label="Magnifier Output",
    category="Viewers",
    capabilities=frozenset({CAP_CONTENT, CAP_COLORABLE, CAP_OVERLAY}),
    color_attr="border_color",
    quick_attrs=("multiplier", "shape", "connector", "sampling"),
    compute={"local_bounds": _box_bounds},
    doc="Live magnified frame rendering the linked Magnifier Input region at Input × Multiplier.",
    attrs=(
        Attr("input_ref", "node_ref", "", group="Inputs",
             doc="Linked Magnifier Input node being magnified"),
        Attr("multiplier", "float", DEFAULT_MULTIPLIER, minimum=MIN_MULTIPLIER, maximum=MAX_MULTIPLIER,
             step=0.5, precision=2, unit="×", group="Magnifier",
             doc="Magnification multiplier applied to the Input region"),
        Attr("size", "float2", list(DEFAULT_OUTPUT_SIZE), minimum=MIN_INPUT_SIZE, group="Magnifier",
             doc="Viewer frame size (Input size × Multiplier)"),
        Attr("shape", "enum", "rect", choices=SHAPES, group="Appearance",
             doc="Viewer shape: rectangle or circle"),
        Attr("connector", "enum", "callout", choices=CONNECTORS, group="Appearance",
             doc="Connector lines drawn between Input and Output (callout, line, or none)"),
        Attr("sampling", "enum", "smooth", choices=SAMPLINGS, group="Magnifier",
             doc="Smooth filtered zoom or crisp nearest-neighbor pixel grid"),
        Attr("show_badge", "bool", True, group="Appearance",
             doc="Show the magnification multiplier pill badge"),
        Attr("border_color", "color", [90, 175, 255], group="Appearance",
             doc="Outline and callout connector color"),
        Attr("border_width", "float", 2.0, minimum=0.5, maximum=24.0, step=0.5, group="Appearance",
             doc="Outline width in canvas units"),
        Attr("background", "color", [24, 26, 32], group="Appearance",
             doc="Background color shown behind transparent/empty board areas"),
        Attr("label", "string", "", group="Magnifier",
             doc="Optional label shown beside the frame"),
    ),
)


class MagnifierCopyRule:
    """Bring the linked Magnifier partner along when duplicating or copy/pasting."""

    def companions(self, session: Any, names: set[str], ids: set[str]) -> list[str]:
        scene = session.scene
        extra: list[str] = []
        for name in names:
            if not scene.has(name):
                continue
            node = scene.get_node(name)
            if node.node_type == OUTPUT_TYPE:
                ref_id = str(node.attrs.get("input_ref") or "")
                inp = scene.name_of_id(ref_id) if ref_id else None
                if inp and inp not in names:
                    extra.append(inp)
            elif node.node_type == INPUT_TYPE:
                nid = node.id
                for other_name, other in scene.nodes.items():
                    if other.node_type == OUTPUT_TYPE and str(other.attrs.get("input_ref") or "") == nid:
                        if other_name not in names:
                            extra.append(other_name)
        return extra


def _diff_num(a: Any, b: Any, tol: float = 1e-3) -> bool:
    return abs(float(a) - float(b)) > tol


def _diff_size(a: Any, b: Any, tol: float = 0.05) -> bool:
    return abs(float(a[0]) - float(b[0])) > tol or abs(float(a[1]) - float(b[1])) > tol


def _diff_color(a: Any, b: Any) -> bool:
    if not isinstance(a, (list, tuple)) or not isinstance(b, (list, tuple)):
        return a != b
    return [int(x) for x in a[:3]] != [int(x) for x in b[:3]]


def _center_kept_translate(attrs: dict[str, Any], new_w: float, new_h: float) -> list[float]:
    """Compute ``translate`` keeping the node's parent-space midpoint fixed when resized."""
    old_sz = attrs.get("size", DEFAULT_INPUT_SIZE)
    ow, oh = float(old_sz[0]), float(old_sz[1])
    old_c = xform.local_matrix(attrs).map(ow * 0.5, oh * 0.5)
    new_c = xform.local_matrix(attrs).map(new_w * 0.5, new_h * 0.5)
    tr = list(attrs.get("translate", [0.0, 0.0]))
    return [round(float(tr[0]) + (old_c[0] - new_c[0]), 2), round(float(tr[1]) + (old_c[1] - new_c[1]), 2)]


class MagnifierService:
    """Keeps linked Input and Output magnifier nodes synchronized on scene edits."""

    def __init__(self, session: Any) -> None:
        self.session = session
        self._defer_tidy: Callable[[], bool] | None = None
        self._in_tidy = False
        self._seen_revision = -1
        self._snapshots: dict[str, dict[str, Any]] = {}
        self._unreg_tidy: Any = None

    def set_defer_tidy(self, pred: Callable[[], bool] | None) -> None:
        self._defer_tidy = pred

    def install(self) -> None:
        self._unreg_tidy = self.session.commands.on_tidy(self.tidy)

    def uninstall(self) -> None:
        if self._unreg_tidy is not None:
            if hasattr(self._unreg_tidy, "dispose"):
                self._unreg_tidy.dispose()
            else:
                self._unreg_tidy()
            self._unreg_tidy = None
        self._defer_tidy = None
        self._snapshots.clear()

    def linked_input(self, output_name: str) -> str | None:
        scene = self.session.scene
        if not scene.has(output_name):
            return None
        ref = str(scene.get_node(output_name).attrs.get("input_ref") or "")
        return scene.name_of_id(ref) if ref else None

    def linked_outputs(self, input_name: str) -> list[str]:
        scene = self.session.scene
        if not scene.has(input_name):
            return []
        nid = scene.get_node(input_name).id
        return [
            name for name, node in scene.nodes.items()
            if node.node_type == OUTPUT_TYPE and str(node.attrs.get("input_ref") or "") == nid
        ]

    def resolve_pairs(self, names: list[str] | None = None) -> list[tuple[str | None, str]]:
        """Return unique ``(input_name, output_name)`` pairs matching selection or given ``names``."""
        scene = self.session.scene
        pool = list(names) if names is not None else list(self.session.selection.names)
        pairs: dict[str, tuple[str | None, str]] = {}
        for name in pool:
            if not scene.has(name):
                continue
            ntype = scene.get_node(name).node_type
            if ntype == OUTPUT_TYPE:
                pairs[name] = (self.linked_input(name), name)
            elif ntype == INPUT_TYPE:
                for out_name in self.linked_outputs(name):
                    pairs[out_name] = (name, out_name)
        return list(pairs.values())

    @staticmethod
    def _snap_of(node: Any) -> dict[str, Any]:
        a = node.attrs
        return {
            "size": [float(a.get("size", DEFAULT_INPUT_SIZE)[0]), float(a.get("size", DEFAULT_INPUT_SIZE)[1])],
            "multiplier": float(a.get("multiplier", DEFAULT_MULTIPLIER)),
            "shape": str(a.get("shape", "rect")),
            "border_color": list(a.get("border_color", [90, 175, 255])),
            "border_width": float(a.get("border_width", 2.0)),
        }

    def _refresh_snapshots(self) -> None:
        scene = self.session.scene
        alive = set()
        for name, node in scene.nodes.items():
            if node.node_type in (INPUT_TYPE, OUTPUT_TYPE):
                alive.add(name)
                self._snapshots[name] = self._snap_of(node)
        for gone in [k for k in self._snapshots if k not in alive]:
            self._snapshots.pop(gone, None)

    def _apply_updates(self, name: str, updates: dict[str, Any]) -> None:
        if not updates:
            return
        cur = self.session.scene.get_node(name).attrs
        changed: dict[str, Any] = {}
        for k, v in updates.items():
            if k == "size" and not _diff_size(cur.get("size", DEFAULT_INPUT_SIZE), v):
                continue
            if k == "translate" and not _diff_size(cur.get("translate", [0.0, 0.0]), v, tol=0.05):
                continue
            if k == "border_color" and not _diff_color(cur.get("border_color"), v):
                continue
            if k == "border_width" and not _diff_num(cur.get("border_width", 2.0), v):
                continue
            if cur.get(k) != v:
                changed[k] = v
        if changed:
            self.session.run("set_attrs", name, changed)

    def tidy(self, force: bool = False) -> None:
        scene = self.session.scene
        if self._in_tidy:
            return
        if not force and self._defer_tidy is not None and self._defer_tidy():
            return
        if not force and scene.revision == self._seen_revision:
            return

        outputs = [name for name, node in scene.nodes.items() if node.node_type == OUTPUT_TYPE]
        inputs = [name for name, node in scene.nodes.items() if node.node_type == INPUT_TYPE]
        if not outputs and not inputs:
            self._snapshots.clear()
            self._seen_revision = scene.revision
            return

        self._in_tidy = True
        try:
            for out_name in outputs:
                if not scene.has(out_name):
                    continue
                out_node = scene.get_node(out_name)
                inp_name = self.linked_input(out_name)
                if not inp_name or not scene.has(inp_name):
                    continue
                inp_node = scene.get_node(inp_name)

                # Seed newly seen nodes without rewriting loaded files unless sizes are out of sync.
                prev_in = self._snapshots.get(inp_name)
                prev_out = self._snapshots.get(out_name)
                if prev_in is None:
                    prev_in = self._snap_of(inp_node)
                if prev_out is None:
                    prev_out = self._snap_of(out_node)

                in_sz = [float(inp_node.attrs["size"][0]), float(inp_node.attrs["size"][1])]
                out_sz = [float(out_node.attrs["size"][0]), float(out_node.attrs["size"][1])]
                m = _clamp_mult(out_node.attrs.get("multiplier", DEFAULT_MULTIPLIER))

                in_changed = _diff_size(in_sz, prev_in["size"])
                out_changed = _diff_size(out_sz, prev_out["size"])
                mult_changed = _diff_num(m, prev_out["multiplier"])

                in_updates: dict[str, Any] = {}
                out_updates: dict[str, Any] = {}

                if mult_changed:
                    tw = round(_clamp_side(in_sz[0] * m, MIN_INPUT_SIZE, MAX_INPUT_SIZE * MAX_MULTIPLIER), 2)
                    th = round(_clamp_side(in_sz[1] * m, MIN_INPUT_SIZE, MAX_INPUT_SIZE * MAX_MULTIPLIER), 2)
                    if _diff_size(out_sz, [tw, th]):
                        out_updates["size"] = [tw, th]
                        out_updates["translate"] = _center_kept_translate(out_node.attrs, tw, th)
                elif in_changed and not out_changed:
                    iw = round(_clamp_side(in_sz[0]), 2)
                    ih = round(_clamp_side(in_sz[1]), 2)
                    if _diff_size(in_sz, [iw, ih]):
                        in_updates["size"] = [iw, ih]
                        in_updates["translate"] = _center_kept_translate(inp_node.attrs, iw, ih)
                    tw = round(iw * m, 2)
                    th = round(ih * m, 2)
                    if _diff_size(out_sz, [tw, th]):
                        out_updates["size"] = [tw, th]
                        out_updates["translate"] = _center_kept_translate(out_node.attrs, tw, th)
                elif out_changed and not in_changed:
                    iw = round(_clamp_side(out_sz[0] / m), 2)
                    ih = round(_clamp_side(out_sz[1] / m), 2)
                    if _diff_size(in_sz, [iw, ih]):
                        in_updates["size"] = [iw, ih]
                        in_updates["translate"] = _center_kept_translate(inp_node.attrs, iw, ih)
                    cw = round(iw * m, 2)
                    ch = round(ih * m, 2)
                    if _diff_size(out_sz, [cw, ch], tol=0.25):
                        out_updates["size"] = [cw, ch]
                        out_updates["translate"] = _center_kept_translate(out_node.attrs, cw, ch)
                elif in_changed and out_changed:
                    tw = round(_clamp_side(in_sz[0]) * m, 2)
                    th = round(_clamp_side(in_sz[1]) * m, 2)
                    if _diff_size(out_sz, [tw, th]):
                        out_updates["size"] = [tw, th]

                # Sync shared style attributes (shape, border_color, border_width)
                in_shape = str(inp_node.attrs.get("shape", "rect"))
                out_shape = str(out_node.attrs.get("shape", "rect"))
                if in_shape != prev_in["shape"] and out_shape == prev_out["shape"]:
                    out_updates["shape"] = in_shape
                elif out_shape != prev_out["shape"] and in_shape == prev_in["shape"]:
                    in_updates["shape"] = out_shape

                in_col = list(inp_node.attrs.get("border_color", [90, 175, 255]))
                out_col = list(out_node.attrs.get("border_color", [90, 175, 255]))
                if _diff_color(in_col, prev_in["border_color"]) and not _diff_color(out_col, prev_out["border_color"]):
                    out_updates["border_color"] = in_col
                elif _diff_color(out_col, prev_out["border_color"]) and not _diff_color(in_col, prev_in["border_color"]):
                    in_updates["border_color"] = out_col

                in_bw = float(inp_node.attrs.get("border_width", 2.0))
                out_bw = float(out_node.attrs.get("border_width", 2.0))
                if _diff_num(in_bw, prev_in["border_width"]) and not _diff_num(out_bw, prev_out["border_width"]):
                    out_updates["border_width"] = in_bw
                elif _diff_num(out_bw, prev_out["border_width"]) and not _diff_num(in_bw, prev_in["border_width"]):
                    in_updates["border_width"] = out_bw

                self._apply_updates(inp_name, in_updates)
                self._apply_updates(out_name, out_updates)

            self._refresh_snapshots()
        finally:
            self._seen_revision = self.session.scene.revision
            self._in_tidy = False


def activate(ctx: Any) -> None:
    session = ctx.session
    scene = session.scene
    ctx.register_node_type(MAGNIFIER_INPUT_NODE_TYPE)
    ctx.register_node_type(MAGNIFIER_OUTPUT_NODE_TYPE)

    service = MagnifierService(session)
    service.install()
    ctx.track(service.uninstall)
    ctx.provide_service("magnifier", service)

    ctx.contribute(
        "style.profiles",
        StyleProfile(INPUT_TYPE, colors=("border_color",), choices={"shape": SHAPES}),
    )
    ctx.contribute(
        "style.profiles",
        StyleProfile(OUTPUT_TYPE, colors=("border_color",), choices={"shape": SHAPES, "connector": CONNECTORS}),
    )
    ctx.contribute("scene.copy_rules", MagnifierCopyRule())

    ctx.context_key(
        "magnifier.selected",
        lambda: any(
            scene.has(n) and scene.get_node(n).node_type in (INPUT_TYPE, OUTPUT_TYPE)
            for n in session.selection.names
        ),
    )

    # Re-seed snapshots whenever a board is opened, reset, or undone/redone
    ctx.on("document.replaced", lambda _ev: service._refresh_snapshots())

    def create_cmd(
        x: float = 0.0,
        y: float = 0.0,
        width: float = DEFAULT_INPUT_SIZE[0],
        height: float = DEFAULT_INPUT_SIZE[1],
        multiplier: float = DEFAULT_MULTIPLIER,
        shape: str = "rect",
        connector: str = "callout",
        sampling: str = "smooth",
        output_pos: list[float] | tuple[float, float] | None = None,
        label: str = "",
    ) -> dict[str, str]:
        iw = round(_clamp_side(width), 2)
        ih = round(_clamp_side(height), 2)
        m = _clamp_mult(multiplier)
        sh = shape if shape in SHAPES else "rect"
        conn = connector if connector in CONNECTORS else "callout"
        samp = sampling if sampling in SAMPLINGS else "smooth"
        ow = round(iw * m, 2)
        oh = round(ih * m, 2)

        if output_pos is not None:
            ox, oy = float(output_pos[0]), float(output_pos[1])
        else:
            ox = float(x) + iw + DEFAULT_GAP
            oy = float(y) + (ih - oh) * 0.5

        inp_name = session.run(
            "create_node",
            INPUT_TYPE,
            "MagnifierInput",
            translate=[round(float(x), 2), round(float(y), 2)],
            size=[iw, ih],
            shape=sh,
            label=str(label or ""),
        )
        inp_id = scene.get_node(inp_name).id
        out_name = session.run(
            "create_node",
            OUTPUT_TYPE,
            "MagnifierOutput",
            translate=[round(ox, 2), round(oy, 2)],
            input_ref=inp_id,
            multiplier=m,
            size=[ow, oh],
            shape=sh,
            connector=conn,
            sampling=samp,
            label=str(label or ""),
        )
        service._refresh_snapshots()
        session.selection.set([inp_name])
        return {"input": inp_name, "output": out_name}

    def set_multiplier_cmd(multiplier: float, names: list[str] | None = None) -> float:
        m = _clamp_mult(multiplier)
        pairs = service.resolve_pairs(names)
        if not pairs:
            raise CommandError("Select a Magnifier Input or Output")
        for _inp, out_name in pairs:
            session.run("set_attrs", out_name, {"multiplier": m})
        service.tidy(force=True)
        return m

    def step_multiplier_cmd(delta: int = 1, names: list[str] | None = None) -> float:
        pairs = service.resolve_pairs(names)
        if not pairs:
            raise CommandError("Select a Magnifier Input or Output")
        cur_m = float(scene.get_node(pairs[0][1]).attrs.get("multiplier", DEFAULT_MULTIPLIER))
        closest_idx = min(range(len(MULTIPLIER_STEPS)), key=lambda i: abs(MULTIPLIER_STEPS[i] - cur_m))
        step = -1 if int(delta) < 0 else 1
        new_idx = max(0, min(len(MULTIPLIER_STEPS) - 1, closest_idx + step))
        return set_multiplier_cmd(MULTIPLIER_STEPS[new_idx], names)

    def set_attrs_cmd(updates: dict[str, Any], names: list[str] | None = None) -> None:
        pairs = service.resolve_pairs(names)
        if not pairs:
            raise CommandError("Select a Magnifier Input or Output")
        in_keys = {"shape", "border_color", "border_width", "label"}
        out_keys = {"multiplier", "shape", "connector", "sampling", "show_badge", "border_color", "border_width", "background", "label"}
        for inp_name, out_name in pairs:
            if inp_name and scene.has(inp_name):
                iu = {k: v for k, v in updates.items() if k in in_keys or k == "input_size"}
                if "input_size" in iu:
                    iu["size"] = iu.pop("input_size")
                if iu:
                    session.run("set_attrs", inp_name, iu)
            ou = {k: v for k, v in updates.items() if k in out_keys or k == "output_size"}
            if "output_size" in ou:
                ou["size"] = ou.pop("output_size")
            if ou:
                session.run("set_attrs", out_name, ou)
        service.tidy(force=True)

    def select_partner_cmd(name: str | None = None) -> list[str]:
        pool = [name] if name else list(session.selection.names)
        targets: list[str] = []
        for item in pool:
            if not scene.has(item):
                continue
            node = scene.get_node(item)
            if node.node_type == OUTPUT_TYPE:
                inp = service.linked_input(item)
                if inp and inp not in targets:
                    targets.append(inp)
            elif node.node_type == INPUT_TYPE:
                for out_name in service.linked_outputs(item):
                    if out_name not in targets:
                        targets.append(out_name)
        if not targets:
            raise CommandError("No linked Magnifier partner found")
        session.selection.set(targets)
        return targets

    ctx.command("create", create_cmd, alias="create_magnifier", undoable=True,
                doc="Create a linked Magnifier Input and Output pair on the board.")
    ctx.command("set_multiplier", set_multiplier_cmd, undoable=True,
                doc="Set magnification multiplier on selected Magnifier node(s).")
    ctx.command("step_multiplier", step_multiplier_cmd, undoable=True,
                doc="Step magnification up or down across standard presets.")
    ctx.command("set_attrs", set_attrs_cmd, undoable=True,
                doc="Update attributes on selected Magnifier pair(s).")
    ctx.command("select_partner", select_partner_cmd, undoable=False,
                doc="Switch selection between Magnifier Input and Output.")


def activate_ui(ui: Any) -> None:
    from .ui import activate_ui as _activate

    _activate(ui)
