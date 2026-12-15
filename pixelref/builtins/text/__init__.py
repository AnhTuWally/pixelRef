"""Text notes: the ``annotation_text`` node type and its commands.

Mixed formatting is stored as readable ``runs`` next to the plain ``text``:
``[{"text": "hello "}, {"text": "world", "bold": true}]``. Styles shared by
all visible text are promoted to note attributes instead.
"""

from __future__ import annotations

from typing import Any

from pixelref.plugin_api import CAP_COLORABLE, CAP_CONTENT, Attr, CommandError, NodeType, SceneError, StyleProfile, differs, fast_copy

TEXT_STYLE_KEYS = ("bold", "italic", "underline", "strike", "font_size", "color", "highlight_color")
# A run's link (web address or file path); kept in runs, never promoted to the note.
LINK_KEY = "link"
UNCHECKED, CHECKED = "☐", "☑"
CHECK_BOXES = (UNCHECKED, CHECKED)
NO_HIGHLIGHT = [255, 235, 59, 0]
ALIGNMENTS = ("left", "center", "right", "justify")
# What "Use this style for new notes" keeps (the note's look, not its text).
DEFAULT_STYLE_KEYS = (
    "font_family", "font_size", "bold", "italic", "underline", "strike", "color", "highlight_color", "align",
    "background_color", "fill_style", "border_color", "border_width", "border_style", "corner_radius", "padding",
    "text_width",
)
FILL_STYLES = ("solid", "dense", "sparse", "diagonal", "cross", "horizontal", "vertical", "grid", "none")
DEFAULT_PASTE_WIDTH = 400.0  # where pasted text wraps until the user picks another width
LINE_STYLES = ("solid", "dash", "dot", "dashdot", "none")
CONTEXT_MENU_CUSTOM_LIMIT = 6  # max custom presets shown directly in the right-click submenu

TEXT_PRESETS: dict[str, dict[str, Any]] = {
    "Plain": {
        "font_size": 14, "bold": False, "italic": False, "underline": False, "strike": False,
        "color": [220, 220, 220], "highlight_color": list(NO_HIGHLIGHT), "background_color": [0, 0, 0, 0],
        "border_width": 0.0, "corner_radius": 0.0, "padding": 4.0, "runs": None,
    },
    "Title": {
        "font_size": 32, "bold": True, "color": [240, 242, 246], "background_color": [0, 0, 0, 0],
        "border_width": 0.0, "padding": 4.0,
    },
    "Label": {
        "font_size": 12, "bold": True, "color": [16, 18, 22], "background_color": [61, 142, 240, 255],
        "fill_style": "solid", "border_width": 0.0, "corner_radius": 4.0, "padding": 6.0,
    },
    "Sticky note": {
        "font_size": 14, "bold": False, "color": [48, 40, 16], "background_color": [255, 226, 110, 255],
        "fill_style": "solid", "border_color": [196, 160, 52, 255], "border_width": 1.0, "border_style": "solid",
        "corner_radius": 2.0, "padding": 12.0, "text_width": 220.0,
    },
    "Callout": {
        "font_size": 15, "bold": True, "color": [255, 96, 96], "background_color": [255, 96, 96, 36],
        "fill_style": "solid", "border_color": [255, 96, 96, 255], "border_width": 2.0, "border_style": "dash",
        "corner_radius": 10.0, "padding": 10.0,
    },
    "Highlighter": {
        "color": [20, 20, 20], "highlight_color": [255, 235, 59, 220], "background_color": [0, 0, 0, 0],
        "border_width": 0.0,
    },
}


def estimate_bounds(_session: Any, node: Any) -> list[float]:
    """Rough text box size without Qt (headless scripts); the canvas knows better."""
    attrs = node.attrs
    size = float(attrs.get("font_size", 14) or 14)
    padding = float(attrs.get("padding", 4.0) or 0.0)
    lines = str(attrs.get("text", "")).split("\n") or [""]
    width = float(attrs.get("text_width", 0.0) or 0.0) or max(len(line) for line in lines) * size * 0.6 + 2 * padding
    return [0.0, 0.0, max(width, 12.0), len(lines) * size * 1.45 + 2 * padding]


TEXT_TYPE = NodeType(
    name="annotation_text",
    inherits="canvas_node",
    label="Text note",
    color_attr="color",
    capabilities=frozenset({CAP_CONTENT, CAP_COLORABLE}),
    compute={"local_bounds": estimate_bounds},
    attrs=(
        Attr("text", "text", "", group="Text"),
        Attr("color", "color", [220, 220, 220], group="Text"),
        Attr("runs", "any", None, hidden=True, group="Text",
             doc="[{text, <style overrides>}] for mixed formatting, or None"),
        Attr("font_family", "string", "", group="Text"),
        Attr("font_size", "float", 14.0, minimum=1.0, soft_min=6.0, soft_max=120.0, step=1.0, precision=0, unit="pt",
             group="Text"),
        Attr("bold", "bool", False, group="Text"),
        Attr("italic", "bool", False, group="Text"),
        Attr("underline", "bool", False, group="Text"),
        Attr("strike", "bool", False, group="Text"),
        Attr("highlight_color", "color4", list(NO_HIGHLIGHT), group="Text", doc="Marker behind the glyphs; alpha 0 = none"),
        Attr("align", "enum", "left", choices=ALIGNMENTS, group="Text"),
        Attr("background_color", "color4", [0, 0, 0, 0], group="Box"),
        Attr("fill_style", "enum", "solid", choices=FILL_STYLES, group="Box"),
        Attr("border_color", "color4", [220, 220, 220, 255], group="Box"),
        Attr("border_width", "float", 0.0, minimum=0.0, group="Box"),
        Attr("border_style", "enum", "solid", choices=LINE_STYLES, group="Box"),
        Attr("corner_radius", "float", 0.0, minimum=0.0, group="Box"),
        Attr("padding", "float", 4.0, minimum=0.0, group="Box"),
        Attr("text_width", "float", 0.0, minimum=0.0, group="Box", doc="0 = grow with the text, else wrap at this width"),
    ),
    quick_attrs=("color", "font_size", "bold", "italic", "align", "background_color"),
)
TEXT_TYPE_DEFAULTS = {attr.name: attr.default for attr in TEXT_TYPE.attrs}


def strip_runs(runs: list[dict[str, Any]] | None, keys: tuple[str, ...]) -> list[dict[str, Any]] | None:
    """Remove style ``keys`` from formatting runs, merging runs that become equal."""
    if not runs:
        return None
    merged: list[dict[str, Any]] = []
    for run in runs:
        cleaned = {k: v for k, v in run.items() if k not in keys}
        if merged and {k: v for k, v in merged[-1].items() if k != "text"} == {
            k: v for k, v in cleaned.items() if k != "text"
        }:
            merged[-1]["text"] += cleaned.get("text", "")
        else:
            merged.append(dict(cleaned))
    if all(len(run) == 1 for run in merged):
        return None
    return merged


def normalize_runs(runs: list[dict[str, Any]] | None) -> tuple[dict[str, Any], list[dict[str, Any]] | None]:
    """Promote styles shared by all visible text to note attributes."""
    if not runs:
        return {}, None
    runs = [dict(run) for run in runs if run.get("text")]
    visible = [run for run in runs if run["text"].strip()]
    promoted: dict[str, Any] = {}
    if visible:
        missing = object()
        for key in TEXT_STYLE_KEYS:
            values = [run.get(key, missing) for run in visible]
            if values[0] is not missing and all(v == values[0] for v in values):
                promoted[key] = values[0]
    return promoted, strip_runs(runs, tuple(promoted))


def styled_chars(text: str, runs: list[dict[str, Any]] | None) -> list[tuple[str, dict[str, Any]]]:
    """Each character of a note with its run's overrides (for edits that keep formatting)."""
    if runs and "".join(str(run.get("text", "")) for run in runs) == text:
        return [(char, {k: v for k, v in run.items() if k != "text"}) for run in runs for char in str(run["text"])]
    return [(char, {}) for char in text]


def from_styled_chars(chars: list[tuple[str, dict[str, Any]]]) -> tuple[str, list[dict[str, Any]] | None]:
    runs: list[dict[str, Any]] = []
    for char, style in chars:
        if runs and {k: v for k, v in runs[-1].items() if k != "text"} == style:
            runs[-1]["text"] += char
        else:
            runs.append({"text": char, **style})
    text = "".join(char for char, _style in chars)
    return text, (runs if any(len(run) > 1 for run in runs) else None)


def line_starts(chars: list[tuple[str, dict[str, Any]]]) -> list[int]:
    return [0] + [i + 1 for i, (char, _style) in enumerate(chars) if char == "\n"]


def activate(ctx: Any) -> None:
    ctx.register_node_type(TEXT_TYPE)
    # Text has to read on the board, so it needs the 4.5:1 of body text.
    ctx.contribute("style.profiles", StyleProfile("annotation_text", colors=("color",), min_contrast=4.5))
    session = ctx.session
    scene = session.scene

    specs = {attr.name: attr for attr in TEXT_TYPE.attrs}

    def default_style() -> dict[str, Any]:
        """Your style for new notes (saved values that no longer fit are skipped)."""
        stored = ctx.settings.json_value("default_style", {})
        style: dict[str, Any] = {}
        for key, value in (stored.items() if isinstance(stored, dict) else ()):
            if key in DEFAULT_STYLE_KEYS:
                try:
                    style[key] = specs[key].validate(value)
                except SceneError:
                    continue
        return style

    def default_width() -> float:
        """Width pasted text wraps at (0 = never wrap); kept across restarts."""
        try:
            return max(0.0, float(ctx.settings.value("default_width", DEFAULT_PASTE_WIDTH)))
        except (TypeError, ValueError):
            return DEFAULT_PASTE_WIDTH

    def set_default_width(width: float) -> float:
        """Set the width pasted text wraps at; 0 lets pasted text grow as long as it is."""
        width = max(0.0, float(width))
        ctx.settings.setValue("default_width", width)
        return width

    class Notes:
        def create(self, text: str, x: float, y: float, parent: str | None = None, wrap: bool = False) -> str:
            """``wrap``: pasted text; a long note gets the default width so it wraps instead of running on."""
            name = scene.unique_name("Note")
            attrs = {"color": [220, 220, 220], **default_style(), "text": text,
                     "translate": [round(x, 3), round(y, 3)]}
            width = default_width()
            if wrap and width > 0 and not attrs.get("text_width"):
                size = float(attrs.get("font_size", 14))
                longest = max((len(line) for line in text.splitlines()), default=0)
                if longest * size * 0.6 > width:  # short text keeps its natural size
                    attrs["text_width"] = width
            scene.create_node("annotation_text", name, parent=parent, attrs=attrs)
            return name

    notes = Notes()
    ctx.provide_service("notes", notes)

    def text_names(nodes: Any) -> list[str]:
        names = session.selection.names if nodes is None else [
            scene.resolve(n) for n in ([nodes] if isinstance(nodes, str) else nodes)]
        return [n for n in names if scene.get_node(n).node_type == "annotation_text"]

    def create_note(text: str = "Text", translate: Any = None, parent: str | None = None) -> str:
        """Create a text note at ``translate`` (world units if no parent)."""
        x, y = (float(translate[0]), float(translate[1])) if translate is not None else (0.0, 0.0)
        name = notes.create(text, x, y)
        if parent:
            ctx.run("parent", name, parent)
        session.selection.set([name])
        return name

    def set_text_attrs(updates: dict[str, Any], nodes: Any = None, strip: tuple[str, ...] | list[str] = (),
                       label: str = "Edit text") -> list[str]:
        """Set note attributes on the selected notes; ``strip`` removes those styles
        from per-character runs so a whole-note change isn't masked by older overrides."""
        names = text_names(nodes)
        if not names:
            raise CommandError("Select a text note")
        changed = []
        for name in names:
            attrs = scene.get_node(name).attrs
            change = {k: v for k, v in updates.items() if differs(attrs.get(k), v)}
            runs = attrs.get("runs")
            if runs and strip:
                stripped = strip_runs(runs, tuple(strip))
                if stripped != runs:
                    change["runs"] = stripped
            if change:
                scene.set_attrs(name, change)
                changed.append(name)
        return changed

    def commit_text(name: str, text: str, runs: list[dict[str, Any]] | None = None) -> None:
        """Store text (and per-character formatting runs) edited on the canvas."""
        name = scene.resolve(name)
        attrs = scene.get_node(name).attrs
        promoted, runs = normalize_runs(runs)
        wanted = {"text": text, "runs": runs, **promoted}
        updates = {k: v for k, v in wanted.items() if differs(attrs.get(k), v)}
        if updates:
            scene.set_attrs(name, updates)

    def store_chars(name: str, chars: list[tuple[str, dict[str, Any]]]) -> None:
        text, runs = from_styled_chars(chars)
        commit_text(name, text, runs)

    def note_chars(name: str) -> list[tuple[str, dict[str, Any]]]:
        attrs = scene.get_node(name).attrs
        return styled_chars(str(attrs.get("text", "")), attrs.get("runs"))

    def toggle_check(name: str, line: int) -> bool:
        """Tick or untick the checklist box that starts line ``line`` of a note; returns the new state."""
        name = scene.resolve(name)
        if scene.get_node(name).node_type != "annotation_text":
            raise CommandError(f"'{name}' isn't a text note")
        chars = note_chars(name)
        starts = line_starts(chars)
        if not 0 <= line < len(starts) or starts[line] >= len(chars) or chars[starts[line]][0] not in CHECK_BOXES:
            raise CommandError(f"Line {line} of '{name}' has no checklist box")
        index = starts[line]
        checked = chars[index][0] == UNCHECKED
        chars[index] = (CHECKED if checked else UNCHECKED, chars[index][1])
        store_chars(name, chars)
        return checked

    def toggle_checklist(nodes: Any = None) -> list[str]:
        """Turn the lines of the selected notes into a checklist (☐ boxes), or back to plain lines."""
        names = text_names(nodes)
        if not names:
            raise CommandError("Select a text note")
        notes_chars = {name: note_chars(name) for name in names}

        def lines_of(chars: list[tuple[str, dict[str, Any]]]) -> list[int]:
            return [i for i in line_starts(chars) if i < len(chars) and chars[i][0] != "\n"]

        # One direction for all: remove only when every written line already has a box.
        remove = all(chars[i][0] in CHECK_BOXES for chars in notes_chars.values() for i in lines_of(chars))
        for name, chars in notes_chars.items():
            for index in reversed(lines_of(chars)):
                if remove:
                    end = index + (2 if index + 1 < len(chars) and chars[index + 1][0] == " " else 1)
                    del chars[index:end]
                elif chars[index][0] not in CHECK_BOXES:
                    style = {k: v for k, v in chars[index][1].items() if k != LINK_KEY}
                    chars[index:index] = [(UNCHECKED, style), (" ", style)]
            store_chars(name, chars)
        return names

    def set_link(href: str, nodes: Any = None) -> list[str]:
        """Link the whole text of the selected notes to a web address or file ("" removes links)."""
        names = text_names(nodes)
        if not names:
            raise CommandError("Select a text note")
        href = str(href or "").strip()
        for name in names:
            chars = [(char, {**{k: v for k, v in style.items() if k != LINK_KEY}, **({LINK_KEY: href} if href else {})})
                     for char, style in note_chars(name)]
            store_chars(name, chars)
        return names

    def custom_presets() -> dict[str, dict[str, Any]]:
        """User-saved note style presets (stored in settings; invalid keys are skipped)."""
        stored = ctx.settings.json_value("style_presets", {})
        if not isinstance(stored, dict):
            return {}
        out: dict[str, dict[str, Any]] = {}
        for name, raw in stored.items():
            clean = str(name or "").strip()
            if not clean or not isinstance(raw, dict):
                continue
            style: dict[str, Any] = {}
            for key, value in raw.items():
                if key in DEFAULT_STYLE_KEYS:
                    try:
                        style[key] = specs[key].validate(value)
                    except SceneError:
                        continue
            if style:
                out[clean] = style
        return out

    def _load_meta(valid: set[str]) -> dict[str, list[str]]:
        raw = ctx.settings.json_value("style_preset_meta", {})
        if not isinstance(raw, dict):
            return {"pinned": [], "recent": []}
        out: dict[str, list[str]] = {}
        for key in ("pinned", "recent"):
            seen: set[str] = set()
            items: list[str] = []
            for item in raw.get(key, ()) if isinstance(raw.get(key), list) else ():
                name = str(item or "").strip()
                if name and name in valid and name not in seen:
                    seen.add(name)
                    items.append(name)
            out[key] = items
        return out

    def _save_meta(meta: dict[str, list[str]]) -> None:
        cleaned = {"pinned": list(meta.get("pinned", [])), "recent": list(meta.get("recent", []))[:30]}
        if cleaned["pinned"] or cleaned["recent"]:
            ctx.settings.set_json("style_preset_meta", cleaned)
        else:
            ctx.settings.remove("style_preset_meta")

    def preset_meta() -> dict[str, list[str]]:
        """Pinned and recently used custom style preset names."""
        return _load_meta(set(custom_presets()))

    def ordered_custom_presets() -> list[str]:
        """Custom preset names ordered by pinned first, then most recently used, then remaining."""
        custom = custom_presets()
        meta = _load_meta(set(custom))
        ordered: list[str] = []
        seen: set[str] = set()
        for name in meta["pinned"] + meta["recent"] + list(custom):
            if name in custom and name not in seen:
                seen.add(name)
                ordered.append(name)
        return ordered

    def list_presets() -> dict[str, dict[str, Any]]:
        """All available note style presets (built-in presets plus user-saved ones)."""
        presets = {k: fast_copy(v) for k, v in TEXT_PRESETS.items()}
        presets.update(custom_presets())
        return presets

    def apply_preset(preset: str, nodes: Any = None) -> list[str]:
        """Apply a style preset (built-in or user-saved)."""
        presets = list_presets()
        if preset not in presets:
            raise CommandError(f"Unknown preset '{preset}' ({', '.join(presets)})")
        values = dict(presets[preset])
        strip = tuple(key for key in TEXT_STYLE_KEYS if key in values)
        result = set_text_attrs(values, nodes, strip)
        custom = custom_presets()
        if preset in custom:
            meta = _load_meta(set(custom))
            meta["recent"] = [preset] + [n for n in meta["recent"] if n != preset]
            _save_meta(meta)
        return result

    def save_preset(name: str, node: str | None = None) -> dict[str, Any]:
        """Save the selected note's style as a reusable preset; kept across restarts."""
        clean = str(name or "").strip()
        if not clean:
            raise CommandError("Preset name cannot be empty")
        names = text_names(node)
        if not names:
            raise CommandError("Select a text note")
        attrs = scene.get_node(names[0]).attrs
        style = {k: fast_copy(attrs[k]) for k in DEFAULT_STYLE_KEYS if k in attrs}
        presets = custom_presets()
        presets[clean] = style
        ctx.settings.set_json("style_presets", presets)
        meta = _load_meta(set(presets))
        meta["recent"] = [clean] + [n for n in meta["recent"] if n != clean]
        _save_meta(meta)
        return style

    def delete_preset(name: str) -> bool:
        """Delete a user-saved style preset."""
        clean = str(name or "").strip()
        presets = custom_presets()
        if clean not in presets:
            raise CommandError(f"No custom preset named '{clean}'")
        del presets[clean]
        if presets:
            ctx.settings.set_json("style_presets", presets)
        else:
            ctx.settings.remove("style_presets")
        meta = _load_meta(set(presets))
        _save_meta(meta)
        return True

    def pin_preset(name: str, pinned: bool = True) -> bool:
        """Pin or unpin a custom style preset in the right-click Style Preset menu."""
        clean = str(name or "").strip()
        custom = custom_presets()
        if clean not in custom:
            raise CommandError(f"No custom preset named '{clean}'")
        meta = _load_meta(set(custom))
        if pinned:
            if clean not in meta["pinned"]:
                meta["pinned"].insert(0, clean)
        else:
            meta["pinned"] = [n for n in meta["pinned"] if n != clean]
        _save_meta(meta)
        return bool(pinned)

    def rename_preset(old_name: str, new_name: str) -> str:
        """Rename a user-saved style preset."""
        old_clean = str(old_name or "").strip()
        new_clean = str(new_name or "").strip()
        if not new_clean:
            raise CommandError("Preset name cannot be empty")
        presets = custom_presets()
        if old_clean not in presets:
            raise CommandError(f"No custom preset named '{old_clean}'")
        if new_clean == old_clean:
            return new_clean
        if new_clean in presets or new_clean in TEXT_PRESETS:
            raise CommandError(f"A preset named '{new_clean}' already exists")
        renamed = {(new_clean if k == old_clean else k): v for k, v in presets.items()}
        ctx.settings.set_json("style_presets", renamed)
        meta = _load_meta(set(presets))
        meta["pinned"] = [new_clean if n == old_clean else n for n in meta["pinned"]]
        meta["recent"] = [new_clean if n == old_clean else n for n in meta["recent"]]
        _save_meta(meta)
        return new_clean

    def clear_formatting(nodes: Any = None) -> list[str]:
        """Remove character formatting from text notes (keeps the text)."""
        return set_text_attrs({"runs": None, "bold": False, "italic": False, "underline": False, "strike": False,
                               "highlight_color": list(NO_HIGHLIGHT)}, nodes)

    def save_default_style(node: str | None = None) -> dict[str, Any]:
        """Use a note's style (font, colours, box…) for every new note; kept across restarts."""
        names = text_names(node)
        if not names:
            raise CommandError("Select a text note")
        attrs = scene.get_node(names[0]).attrs
        defaults = TEXT_TYPE_DEFAULTS
        style = {k: fast_copy(attrs[k]) for k in DEFAULT_STYLE_KEYS if k in attrs and attrs[k] != defaults.get(k)}
        if style:
            ctx.settings.set_json("default_style", style)
        else:
            ctx.settings.remove("default_style")
        return style

    def clear_default_style() -> None:
        """New notes go back to the plain style."""
        ctx.settings.remove("default_style")

    ctx.command("create", create_note, alias="create_note", label="Add text")
    ctx.command("save_default_style", save_default_style, undoable=False)
    ctx.command("clear_default_style", clear_default_style, undoable=False)
    ctx.command("default_style", default_style, undoable=False, echo=False)
    ctx.command("default_width", default_width, undoable=False, echo=False)
    ctx.command("set_default_width", set_default_width, undoable=False)
    ctx.command("set_attrs", set_text_attrs, label=lambda updates, nodes=None, strip=(), label="Edit text": label)
    ctx.command("commit", commit_text, label="Edit text")
    ctx.command("presets", list_presets, undoable=False, echo=False)
    ctx.command("custom_presets", custom_presets, undoable=False, echo=False)
    ctx.command("preset_meta", preset_meta, undoable=False, echo=False)
    ctx.command("ordered_custom_presets", ordered_custom_presets, undoable=False, echo=False)
    ctx.command("save_preset", save_preset, undoable=False)
    ctx.command("delete_preset", delete_preset, undoable=False)
    ctx.command("pin_preset", pin_preset, undoable=False)
    ctx.command("rename_preset", rename_preset, undoable=False)
    ctx.command("apply_preset", apply_preset, label=lambda preset, nodes=None: f"Style preset: {preset}")
    ctx.command("clear_formatting", clear_formatting, label="Clear formatting")
    ctx.command("toggle_check", toggle_check, label="Tick checklist item")
    ctx.command("toggle_checklist", toggle_checklist, alias="toggle_checklist", label="Checklist")
    ctx.command("set_link", set_link, alias="set_note_link",
                label=lambda href, nodes=None: "Link note" if href else "Remove link")


def activate_ui(ui: Any) -> None:
    from .ui import activate_text_ui

    activate_text_ui(ui)
