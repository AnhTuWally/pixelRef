"""Steps: numbered ``annotation_step`` markers and the Step tool.

Markers belong to a *number set* (attribute ``set``: an opaque id, ``""`` for the default set,
plus ``set_name`` for display). Each set counts on its own: a new marker takes one past the
highest number in its set, and ``steps.renumber`` closes the gaps per set.

A set owns its style: the set's style is the most common value of each style attribute among
its markers, and restyling a set changes the markers that still have that value (one that was
edited on its own keeps its look). Nothing is stored for a set but its markers, so sets survive
copy/paste, merging and shared boards, and a set with no markers is simply gone. New sets get a
random style from ``style_vary.suggest`` that is distinct from the other sets and readable.
"""

from __future__ import annotations

import random
import uuid
from typing import Any

from pixelref.plugin_api import CAP_COLORABLE, CAP_CONTENT, CAP_ERASABLE, Attr, CommandError, NodeType

LABEL_STYLES = ("number", "upper", "lower", "roman")
SHAPES = ("circle", "rounded", "square")

ROMAN = ((1000, "M"), (900, "CM"), (500, "D"), (400, "CD"), (100, "C"), (90, "XC"), (50, "L"), (40, "XL"),
         (10, "X"), (9, "IX"), (5, "V"), (4, "IV"), (1, "I"))


def label_for(number: int, style: str) -> str:
    """The text a marker shows: 3 → "3", "C", "c" or "III"."""
    number = int(number)
    if style in ("upper", "lower") and number > 0:
        letters = ""
        while number > 0:  # 1 → A, 26 → Z, 27 → AA
            number, rest = divmod(number - 1, 26)
            letters = chr(ord("A") + rest) + letters
        return letters if style == "upper" else letters.lower()
    if style == "roman" and 0 < number < 4000:
        text = ""
        for value, numeral in ROMAN:
            while number >= value:
                text += numeral
                number -= value
        return text
    return str(number)


def _bounds(_session: Any, node: Any) -> list[float]:
    radius = float(node.attrs.get("radius", 16.0))
    tail = node.attrs.get("tail", [0.0, 0.0])
    left, top = min(-radius, float(tail[0])), min(-radius, float(tail[1]))
    right, bottom = max(radius, float(tail[0])), max(radius, float(tail[1]))
    return [left, top, right - left, bottom - top]


STEP_TYPE = NodeType(
    name="annotation_step",
    inherits="canvas_node",
    label="Step",
    color_attr="fill_color",
    capabilities=frozenset({CAP_CONTENT, CAP_ERASABLE, CAP_COLORABLE}),
    compute={"local_bounds": _bounds},
    attrs=(
        Attr("number", "int", 1, minimum=0, maximum=99999, group="Step"),
        Attr("label_style", "enum", "number", choices=LABEL_STYLES, group="Step", label="Style",
             doc="1 2 3, A B C, a b c or I II III"),
        Attr("set", "string", "", group="Step", hidden=True,
             doc="The number set's id (\"\" = the default set); each set counts on its own"),
        Attr("set_name", "string", "", group="Step", label="Set",
             doc="The number set's name (rename the whole set with steps.rename_set)"),
        Attr("radius", "float", 16.0, minimum=4.0, maximum=1000.0, soft_min=6.0, soft_max=80.0, step=1.0,
             precision=1, unit="px", group="Shape", label="Size"),
        Attr("shape", "enum", "circle", choices=SHAPES, group="Shape"),
        Attr("tail", "float2", [0.0, 0.0], group="Shape", doc="Where the pointer tail ends, from the centre"),
        Attr("fill_color", "color", [235, 64, 52], group="Look", label="Fill"),
        Attr("text_color", "color", [255, 255, 255], group="Look", label="Text"),
        Attr("border_color", "color", [255, 255, 255], group="Look", label="Border"),
        Attr("border", "float", 2.0, minimum=0.0, soft_min=0.0, soft_max=12.0, step=0.5, precision=1, unit="px",
             group="Look", label="Border width", doc="0 = no border"),
    ),
    quick_attrs=("number", "fill_color", "text_color", "radius", "label_style"),
)

STYLE_ATTRS = ("label_style", "radius", "shape", "fill_color", "text_color", "border_color", "border")
DEFAULTS = {spec.name: spec.default for spec in STEP_TYPE.attrs}
DEFAULT_SET = ""
CLOSE_COLOR = 60.0  # RGB distance under which an override is "close" to its set's new fill


def set_id_of(node: Any) -> str:
    return str(node.attrs.get("set", "") or "")


def display_name(set_id: str, set_name: str) -> str:
    """What a set is called: its name, "1" for the default set, else the start of its id."""
    return str(set_name or ("1" if not set_id else set_id[:4]))


def _key(value: Any) -> Any:
    return tuple(value) if isinstance(value, list) else value


def _rgb_distance(a: Any, b: Any) -> float:
    try:
        return sum((float(x) - float(y)) ** 2 for x, y in zip(list(a)[:3], list(b)[:3])) ** 0.5
    except (TypeError, ValueError):
        return 1e9


def _style_only(values: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in values.items() if k in STYLE_ATTRS}


def activate(ctx: Any) -> None:
    ctx.register_node_type(STEP_TYPE)
    session = ctx.session

    def step_nodes() -> list[Any]:
        return [n for n in session.scene.iter_nodes() if n.node_type == "annotation_step"]

    def members(set_id: str) -> list[Any]:
        return [n for n in step_nodes() if set_id_of(n) == str(set_id or "")]

    def style_of(nodes: list[Any]) -> dict[str, Any]:
        """The most common value of each style attribute (ties: the latest marker's)."""
        style: dict[str, Any] = {}
        for attr in STYLE_ATTRS:
            counts: dict[Any, list[Any]] = {}  # key → [count, last index, value]
            for index, node in enumerate(nodes):
                value = node.attrs.get(attr, DEFAULTS[attr])
                entry = counts.setdefault(_key(value), [0, 0, value])
                entry[0] += 1
                entry[1] = index
            if counts:
                style[attr] = max(counts.values(), key=lambda e: (e[0], e[1]))[2]
        return style

    def name_of(nodes: list[Any], set_id: str) -> str:
        names: dict[str, int] = {}
        for node in nodes:
            text = str(node.attrs.get("set_name", "") or "")
            names[text] = names.get(text, 0) + 1
        best = max(names.items(), key=lambda e: e[1])[0] if names else ""
        return display_name(set_id, best)

    def grouped() -> dict[str, list[Any]]:
        groups: dict[str, list[Any]] = {}
        for node in step_nodes():
            groups.setdefault(set_id_of(node), []).append(node)
        if DEFAULT_SET in groups:  # the default set first
            groups = {DEFAULT_SET: groups.pop(DEFAULT_SET), **groups}
        return groups

    def free_name(taken: Any = None) -> str:
        used = set(taken) if taken is not None else {name_of(nodes, sid) for sid, nodes in grouped().items()}
        number = 1
        while str(number) in used:
            number += 1
        return str(number)

    def sets() -> list[dict[str, Any]]:
        """The number sets on the board: [{"id", "name", "count", "next", "style"}], the default set first."""
        out = []
        for set_id, nodes in grouped().items():
            out.append({"id": set_id, "name": name_of(nodes, set_id), "count": len(nodes),
                        "next": max(int(n.attrs.get("number", 0)) for n in nodes) + 1, "style": style_of(nodes)})
        return out

    def set_style(set: str = DEFAULT_SET) -> dict[str, Any]:  # noqa: A002
        """A set's style: the most common value of each style attribute among its markers ({} when empty)."""
        return style_of(members(set))

    def next_number(set: str = DEFAULT_SET) -> int:  # noqa: A002
        """The number the next step of ``set`` gets: one past the highest in that set."""
        return max((int(n.attrs.get("number", 0)) for n in members(set)), default=0) + 1

    def create_step(x: float, y: float, number: int | None = None, name: str = "Step", **attrs: Any) -> str:
        """Place a step marker centred on (x, y); ``number`` defaults to the next one in its set.
        Extra keyword arguments are attributes (set, fill_color, radius, tail…); style attributes
        not given come from the set's style."""
        set_id = str(attrs.get("set", "") or "")
        existing = members(set_id)
        if existing:
            for attr, value in style_of(existing).items():
                attrs.setdefault(attr, value)
            attrs.setdefault("set_name", str(existing[-1].attrs.get("set_name", "") or ""))
        elif set_id and not attrs.get("set_name"):
            attrs["set_name"] = free_name()
        final = session.scene.unique_name(name)
        values = {"translate": [round(float(x), 3), round(float(y), 3)],
                  "number": next_number(set_id) if number is None else int(number), **attrs}
        session.scene.create_node("annotation_step", final, attrs=values)
        session.selection.set([final])
        return final

    def renumber(names: list[str] | None = None, start: int = 1, set: str | None = None) -> int:  # noqa: A002
        """Number the steps (``names``; else the steps of ``set``; else all) start, start + 1… in their
        current order, each set on its own; returns how many."""
        if names is not None:
            nodes = [session.scene.get_node(session.scene.resolve(n)) for n in names]
        elif set is not None:
            nodes = members(set)
        else:
            nodes = step_nodes()
        nodes = [n for n in nodes if n.node_type == "annotation_step"]
        groups: dict[str, list[Any]] = {}
        for node in nodes:
            groups.setdefault(set_id_of(node), []).append(node)
        for group in groups.values():
            order = sorted(range(len(group)), key=lambda i: (int(group[i].attrs.get("number", 0)), i))
            for offset, index in enumerate(order):
                if int(group[index].attrs.get("number", 0)) != start + offset:
                    session.scene.set_attr(group[index].name, "number", start + offset)
        return len(nodes)

    def suggest(avoid: list[dict[str, Any]], vary_label: bool, seed: Any) -> tuple[dict[str, Any], str]:
        try:
            found = session.run("style_vary.suggest", "annotation_step", count=1, avoid=avoid,
                                optional=bool(vary_label), seed=seed)
        except Exception as exc:  # noqa: BLE001
            raise CommandError(f"Can't pick a style: {exc}") from exc
        suggestion = dict(found[0]) if found else {}
        warning = ""
        for key in [k for k in suggestion if k.startswith("_")]:
            value = suggestion.pop(key)
            if key == "_warning" and value:
                warning = str(value)
        style = _style_only(suggestion)
        if not vary_label:
            style.pop("label_style", None)
        return style, warning

    def new_set(name: str | None = None, vary_label: bool = False, base: dict[str, Any] | None = None,
                avoid: list[dict[str, Any]] | None = None, seed: Any = None) -> dict[str, Any]:
        """A new, empty number set (nothing changes until a marker is placed in it):
        {"id", "name", "style", "warning"}. Its style is random, distinct from the other sets'
        and readable; ``vary_label`` lets the label style (1 / A / a / I) change too. ``base``:
        the style the attributes that don't vary keep (default: the factory style)."""
        groups = grouped()
        set_id = uuid.uuid4().hex[:8]
        while set_id in groups:
            set_id = uuid.uuid4().hex[:8]
        others = [style_of(nodes) for nodes in groups.values()] + [_style_only(a) for a in (avoid or [])]
        style, warning = suggest(others, vary_label, seed)
        full = {**{k: DEFAULTS[k] for k in STYLE_ATTRS}, **_style_only(base or {}), **style}
        taken = {name_of(nodes, sid) for sid, nodes in groups.items()}
        if name and str(name) in taken:
            raise CommandError(f"There is already a set called {name!r}")
        return {"id": set_id, "name": str(name) if name else free_name(taken), "style": full, "warning": warning}

    def restyle_set(set: str = DEFAULT_SET, **changes: Any) -> int:  # noqa: A002
        """Change a set's style (fill_color=…, shape=…): every marker of the set that has the set's
        current value takes the new one; markers styled on their own keep theirs. Returns how many changed."""
        unknown = [k for k in changes if k not in STYLE_ATTRS]
        if unknown:
            raise CommandError(f"Not a step style: {', '.join(unknown)} (styles: {', '.join(STYLE_ATTRS)})")
        nodes = members(set)
        current = style_of(nodes)
        changed = 0
        for node in nodes:
            touched = False
            for attr, value in changes.items():
                have = node.attrs.get(attr, DEFAULTS[attr])
                if _key(have) == _key(current.get(attr)) and _key(have) != _key(value):
                    session.scene.set_attr(node.name, attr, value)
                    touched = True
            changed += touched
        return changed

    def reroll_set(set: str = DEFAULT_SET, vary_label: bool = False, seed: Any = None) -> dict[str, Any]:  # noqa: A002
        """Give a set a new random style, distinct from the other sets and readable (markers styled
        on their own keep theirs): {"id", "style", "warning"}."""
        nodes = members(set)
        if not nodes:
            raise CommandError("That set has no steps")
        others = [style_of(group) for sid, group in grouped().items() if sid != str(set or "")]
        style, warning = suggest(others, vary_label, seed)
        old = style_of(nodes)
        restyle_set(set, **style)
        fill = style.get("fill_color")
        if fill is not None and not warning:
            overrides = [n for n in nodes if _key(n.attrs.get("fill_color")) != _key(old.get("fill_color"))]
            if any(_rgb_distance(n.attrs.get("fill_color"), fill) < CLOSE_COLOR for n in overrides):
                warning = f"A step you recoloured in set {name_of(nodes, set)} is close to the set's new colour"
        return {"id": str(set or ""), "style": style_of(members(set)), "warning": warning}

    def rename_set(set: str, name: str) -> str:  # noqa: A002
        """Rename a number set (every marker in it); names are unique on a board."""
        name = str(name).strip()
        if not name:
            raise CommandError("A set needs a name")
        nodes = members(set)
        if not nodes:
            raise CommandError("That set has no steps")
        if any(name_of(group, sid) == name for sid, group in grouped().items() if sid != str(set or "")):
            raise CommandError(f"There is already a set called {name!r}")
        for node in nodes:
            if node.attrs.get("set_name") != name:
                session.scene.set_attr(node.name, "set_name", name)
        return name

    def move_to_set(names: Any = None, set: str | None = None, vary_label: bool = False) -> str:  # noqa: A002
        """Move steps (``names``, default the selection) to ``set`` — a new set when None — taking
        its style and the next numbers in it (in their current order). Returns the set's id."""
        listed = session.selection.names if names is None else ([names] if isinstance(names, str) else list(names))
        nodes = [session.scene.get_node(session.scene.resolve(n)) for n in listed]
        nodes = [n for n in nodes if n.node_type == "annotation_step"]
        if not nodes:
            raise CommandError("Select steps to move to a set")
        if set is None:
            info = new_set(vary_label=vary_label, base=style_of(nodes))
            set_id, set_name, style = info["id"], info["name"], info["style"]
        else:
            set_id = str(set)
            target = [n for n in members(set_id) if n not in nodes]
            if not target:
                raise CommandError("That set has no steps")
            style = style_of(target)
            set_name = str(target[-1].attrs.get("set_name", "") or "")
        moving = {n.name for n in nodes}
        number = max((int(n.attrs.get("number", 0)) for n in members(set_id) if n.name not in moving), default=0)
        order = sorted(range(len(nodes)), key=lambda i: (int(nodes[i].attrs.get("number", 0)), i))
        for index in order:
            node = nodes[index]
            number += 1
            values = {"set": set_id, "set_name": set_name, "number": number, **style}
            for attr, value in values.items():
                if _key(node.attrs.get(attr)) != _key(value):
                    session.scene.set_attr(node.name, attr, value)
        return set_id

    ctx.command("create", create_step, alias="create_step", label="Place Step")
    ctx.command("next_number", next_number, undoable=False, echo=False)
    ctx.command("renumber", renumber, label="Renumber Steps")
    ctx.command("sets", sets, undoable=False, echo=False)
    ctx.command("set_style", set_style, undoable=False, echo=False)
    ctx.command("new_set", new_set, undoable=False, echo=False)
    ctx.command("restyle_set", restyle_set, label="Restyle Step Set")
    ctx.command("reroll_set", reroll_set, label="Re-roll Set Style")
    ctx.command("rename_set", rename_set, label="Rename Step Set")
    ctx.command("move_to_set", move_to_set, label="Move to Step Set")

    # ---- Copies: numbers and names after Duplicate / Paste ------------------------------

    class StepCopies:
        """Copies of a set that is on this board take the next numbers in it (in their order);
        copies of a set from elsewhere keep their numbers and get a free name if theirs is taken."""

        def placed(self, _session: Any, names: list[str]) -> None:
            scene = session.scene
            copies = [scene.get_node(n) for n in names if scene.has(n)]
            copies = [n for n in copies if n.node_type == "annotation_step"]
            if not copies:
                return
            copied = {n.name for n in copies}
            groups: dict[str, list[Any]] = {}
            for node in copies:
                groups.setdefault(set_id_of(node), []).append(node)
            for set_id, group in groups.items():
                others = [n for n in members(set_id) if n.name not in copied]
                if others:
                    number = max(int(n.attrs.get("number", 0)) for n in others)
                    order = sorted(range(len(group)), key=lambda i: (int(group[i].attrs.get("number", 0)), i))
                    for index in order:
                        number += 1
                        scene.set_attr(group[index].name, "number", number)
                    continue
                mine = name_of(group, set_id)
                taken = {name_of(nodes, sid) for sid, nodes in grouped().items() if sid != set_id}
                if mine in taken:
                    fresh = free_name(taken | {mine})
                    for node in group:
                        scene.set_attr(node.name, "set_name", fresh)

    ctx.contribute("scene.copy_rules", StepCopies())

    # ---- Vary Style: re-roll the sets of the steps it's given ---------------------------

    def vary_steps(_session: Any, names: list[str], optional: bool, rng: Any) -> list[str]:
        scene = session.scene
        touched: list[str] = []
        for name in names:
            if scene.has(name) and scene.get_node(name).node_type == "annotation_step":
                set_id = set_id_of(scene.get_node(name))
                if set_id not in touched:
                    touched.append(set_id)
        rng = rng if rng is not None else random.Random()
        changed: list[str] = []
        for set_id in touched:
            reroll_set(set_id, vary_label=optional, seed=rng.randrange(1 << 30))
            changed.extend(n.name for n in members(set_id))
        return changed

    try:
        from pixelref.plugin_api import StyleProfile
    except ImportError:  # style_vary isn't there: sets still work, without random styles
        StyleProfile = None  # noqa: N806
    if StyleProfile is not None:
        ctx.contribute("style.profiles", StyleProfile(
            node_type="annotation_step",
            colors=("fill_color",),
            text_pairs=(("text_color", "fill_color"),),
            borders=(("border_color", "border", "fill_color"),),
            choices={"shape": SHAPES},
            optional_choices={"label_style": LABEL_STYLES},
            vary=vary_steps,
        ))


def activate_ui(ui: Any) -> None:
    from .ui import activate_steps_ui

    activate_steps_ui(ui)
