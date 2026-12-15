"""Markdown document notes: the ``annotation_markdown`` node type, headless service & commands.

Supports Obsidian-flavored Markdown (headings, rich inline formatting, task
checkboxes, callouts, syntax-highlighted code blocks, GFM tables, YAML
frontmatter) plus manual Pull / Push synchronization with an external ``.md``
file via ``source_path`` and ``source_hash``.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from pixelref.plugin_api import CAP_COLORABLE, CAP_CONTENT, Attr, CommandError, NodeType, StyleProfile, clean_tags, differs

from .parser import (
    Blockquote,
    Callout,
    CodeBlock,
    Heading,
    ListBlock,
    Paragraph,
    Rule,
    Table,
    content_hash,
    derive_title,
    normalize_newlines,
    parse_markdown,
    plain_of_spans,
    toggle_task_line,
)

TYPE = "annotation_markdown"
DEFAULT_WIDTH = 480.0
MIN_WIDTH = 120.0
THEMES = ("dark", "light", "paper", "transparent")
DEFAULT_CONTENT = "# Untitled\n\nStart writing in **Markdown**…\n\n- [ ] First task"


def pill_layout(attrs: dict[str, Any]) -> tuple[float, float]:
    """Width and height of a collapsed Markdown pill in local units."""
    size = max(8.0, float(attrs.get("font_size", 14.0) or 14.0))
    title = derive_title(str(attrs.get("markdown", "")), str(attrs.get("title", "")))
    height = max(28.0, size * 2.2)
    doc = parse_markdown(str(attrs.get("markdown", "")))
    extra = len(f" {doc.tasks_done}/{doc.task_count}") if doc.task_count else 0
    text_w = min(len(title) + extra, 38) * size * 0.62
    width = max(120.0, min(420.0, text_w + size * 3.0))
    return width, height


def estimate_bounds(_session: Any, node: Any) -> list[float]:
    """Headless bounding-box estimate (no Qt); the UI uses exact QTextDocument layout."""
    attrs = node.attrs
    if bool(attrs.get("collapsed", False)):
        w, h = pill_layout(attrs)
        return [0.0, 0.0, w, h]
    width = max(MIN_WIDTH, float(attrs.get("width", DEFAULT_WIDTH) or DEFAULT_WIDTH))
    pad = max(0.0, float(attrs.get("padding", 16.0) or 0.0))
    size = max(6.0, float(attrs.get("font_size", 14.0) or 14.0))
    line_h = size * max(1.0, float(attrs.get("line_height", 1.5) or 1.5))
    inner_w = max(40.0, width - 2 * pad)
    chars_per_line = max(10, int(inner_w / max(4.0, size * 0.56)))

    doc = parse_markdown(str(attrs.get("markdown", "")))
    height = pad * 2.0
    if bool(attrs.get("show_frontmatter", False)) and doc.frontmatter:
        height += size * 1.8 + 8.0

    def block_height(blocks: list[Any], avail_chars: int) -> float:
        total = 0.0
        for idx, block in enumerate(blocks):
            if idx:
                total += size * 0.65
            if isinstance(block, Heading):
                scale = {1: 1.7, 2: 1.4, 3: 1.2, 4: 1.08, 5: 1.0, 6: 0.92}.get(block.level, 1.0)
                rows = max(1, -(-len(block.plain) // max(8, int(avail_chars / scale))))
                total += rows * size * scale * 1.35 + (6.0 if block.level <= 2 else 2.0)
            elif isinstance(block, Paragraph):
                txt = plain_of_spans(block.spans)
                rows = sum(max(1, -(-len(line) // avail_chars)) for line in (txt.split("\n") or [""]))
                total += rows * line_h
            elif isinstance(block, ListBlock):
                for item in block.items:
                    txt = plain_of_spans(item.spans)
                    rows = max(1, -(-len(txt) // max(8, avail_chars - 4 - item.indent * 2)))
                    total += rows * line_h + 2.0
            elif isinstance(block, CodeBlock):
                lines = block.code.split("\n") or [""]
                rows = sum(max(1, -(-len(ln) // max(10, avail_chars))) for ln in lines)
                total += rows * size * 0.9 * 1.45 + 18.0
            elif isinstance(block, Callout):
                total += size * 1.6 + block_height(block.blocks, max(8, avail_chars - 4)) + 16.0
            elif isinstance(block, Blockquote):
                total += block_height(block.blocks, max(8, avail_chars - 3)) + 4.0
            elif isinstance(block, Table):
                total += (len(block.rows) + 1) * (line_h + 8.0) + 4.0
            elif isinstance(block, Rule):
                total += 12.0
        return total

    height += max(line_h, block_height(doc.blocks, chars_per_line))
    max_h = float(attrs.get("max_height", 0.0) or 0.0)
    if max_h > 0.0:
        height = min(height, max(40.0, max_h))
    return [0.0, 0.0, width, max(32.0, round(height, 2))]


MARKDOWN_TYPE = NodeType(
    name=TYPE,
    inherits="canvas_node",
    label="Markdown note",
    color_attr="accent_color",
    capabilities=frozenset({CAP_CONTENT, CAP_COLORABLE}),
    compute={"local_bounds": estimate_bounds},
    attrs=(
        Attr("markdown", "text", "", group="Markdown", doc="Markdown source text (with optional YAML frontmatter)"),
        Attr("title", "string", "", group="Markdown", doc="Optional title override; empty derives from # heading"),
        Attr("width", "float", DEFAULT_WIDTH, minimum=MIN_WIDTH, soft_min=160.0, soft_max=1400.0, step=10.0,
             precision=0, group="Box"),
        Attr("max_height", "float", 0.0, minimum=0.0, soft_max=2000.0, step=20.0, precision=0, group="Box",
             doc="0 = grow with content; > 0 caps height with a fade"),
        Attr("theme", "enum", "dark", choices=THEMES, group="Style"),
        Attr("font_family", "string", "", group="Style"),
        Attr("font_size", "float", 14.0, minimum=6.0, soft_min=8.0, soft_max=48.0, step=1.0, precision=0, unit="pt",
             group="Style"),
        Attr("line_height", "float", 1.5, minimum=1.0, maximum=3.0, step=0.05, precision=2, group="Style"),
        Attr("padding", "float", 16.0, minimum=0.0, soft_max=60.0, step=1.0, precision=0, group="Box"),
        Attr("corner_radius", "float", 8.0, minimum=0.0, soft_max=40.0, step=1.0, precision=0, group="Box"),
        Attr("accent_color", "color", [90, 155, 240], group="Style"),
        Attr("show_frontmatter", "bool", False, group="Markdown",
             doc="Show YAML frontmatter fields as a compact header strip"),
        Attr("collapsed", "bool", False, group="Box", doc="Collapse into a compact title pill"),
        Attr("source_path", "path", "", group="Source", omit_default=True,
             doc="Original .md file this note was imported from (for manual Pull / Push sync)"),
        Attr("source_hash", "string", "", hidden=True, omit_default=True, group="Source",
             doc="Content hash at last import / Pull / Push"),
    ),
    quick_attrs=("theme", "font_size", "width", "collapsed"),
    doc="Rich multi-line Markdown document note",
)


class MarkdownService:
    """Headless Markdown note creation and manual .md file Pull / Push sync."""

    def __init__(self, ctx: Any) -> None:
        self.ctx = ctx
        self.session = ctx.session
        self.scene = ctx.session.scene

    def create(
        self,
        markdown: str = DEFAULT_CONTENT,
        x: float = 0.0,
        y: float = 0.0,
        parent: str | None = None,
        title: str = "",
        **attrs: Any,
    ) -> str:
        name = self.scene.unique_name("Markdown")
        values = {
            "markdown": normalize_newlines(str(markdown)),
            "translate": [round(float(x), 3), round(float(y), 3)],
            **({"title": str(title)} if title else {}),
            **attrs,
        }
        self.scene.create_node(TYPE, name, parent=parent, attrs=values)
        return name

    def resolve_source(self, name: str) -> Path | None:
        raw = str(self.scene.get_node(name).attrs.get("source_path") or "").strip()
        if not raw:
            return None
        return self.session.resolve_path(raw)

    def sync_status(self, name: str) -> dict[str, Any]:
        """Compare embedded ``markdown`` and disk file against ``source_hash``."""
        node = self.scene.get_node(name)
        raw = str(node.attrs.get("source_path") or "").strip()
        if not raw:
            return {"status": "none", "path": "", "resolved": None}
        resolved = self.session.resolve_path(raw)
        local_hash = content_hash(str(node.attrs.get("markdown", "")))
        recorded = str(node.attrs.get("source_hash") or "")
        if not resolved.is_file():
            return {"status": "missing", "path": raw, "resolved": resolved.as_posix()}
        try:
            disk_text = resolved.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return {"status": "missing", "path": raw, "resolved": resolved.as_posix()}
        disk_hash = content_hash(disk_text)
        if local_hash == disk_hash:
            return {"status": "synced", "path": raw, "resolved": resolved.as_posix()}
        local_dirty = bool(recorded) and local_hash != recorded
        disk_dirty = bool(recorded) and disk_hash != recorded
        if local_dirty and disk_dirty:
            status = "both_changed"
        elif disk_dirty or not recorded:
            status = "disk_changed"
        else:
            status = "local_changed"
        return {"status": status, "path": raw, "resolved": resolved.as_posix()}

    def import_file(self, path: str | Path, x: float = 0.0, y: float = 0.0, parent: str | None = None) -> str:
        real = Path(path).expanduser()
        if not real.is_file():
            raise CommandError(f"Markdown file not found: {real}")
        try:
            raw_text = real.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise CommandError(f"Could not read {real.name}: {exc}") from exc
        normalized = normalize_newlines(raw_text)
        if normalized.startswith("\ufeff"):
            normalized = normalized[1:]
        stored = self.session.to_scene_path(real)
        return self.create(
            normalized,
            x,
            y,
            parent=parent,
            source_path=stored,
            source_hash=content_hash(normalized),
        )


def _write_text_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.tmp")
    try:
        temp.write_text(normalize_newlines(text), encoding="utf-8", newline="\n")
        os.replace(temp, path)
    except BaseException:
        temp.unlink(missing_ok=True)
        raise


def activate(ctx: Any) -> None:
    ctx.register_node_type(MARKDOWN_TYPE)
    ctx.contribute("style.profiles", StyleProfile(TYPE, colors=("accent_color",), min_contrast=4.5))
    session = ctx.session
    scene = session.scene
    service = MarkdownService(ctx)
    ctx.provide_service("markdown", service)

    def markdown_names(nodes: Any) -> list[str]:
        names = session.selection.names if nodes is None else [
            scene.resolve(n) for n in ([nodes] if isinstance(nodes, str) else nodes)
        ]
        return [n for n in names if scene.has(n) and scene.get_node(n).node_type == TYPE]

    def create_markdown(
        markdown: str = DEFAULT_CONTENT,
        translate: Any = None,
        parent: str | None = None,
        title: str = "",
        **attrs: Any,
    ) -> str:
        """Create a Markdown document note at ``translate``."""
        x, y = (float(translate[0]), float(translate[1])) if translate is not None else (0.0, 0.0)
        name = service.create(markdown, x, y, parent=None, title=title, **attrs)
        if parent:
            ctx.run("parent", name, parent)
        session.selection.set([name])
        return name

    def set_attrs(updates: dict[str, Any], nodes: Any = None, label: str = "Edit markdown") -> list[str]:
        names = markdown_names(nodes)
        if not names:
            raise CommandError("Select a Markdown note")
        changed: list[str] = []
        for name in names:
            attrs = scene.get_node(name).attrs
            change = {k: v for k, v in updates.items() if differs(attrs.get(k), v)}
            if change:
                scene.set_attrs(name, change)
                changed.append(name)
        return changed

    def set_markdown(name: str, markdown: str) -> None:
        """Set the Markdown source of ``name``."""
        target = scene.resolve(name)
        if scene.get_node(target).node_type != TYPE:
            raise CommandError(f"'{target}' is not a Markdown note")
        normalized = normalize_newlines(str(markdown))
        if differs(scene.get_node(target).attrs.get("markdown", ""), normalized):
            scene.set_attr(target, "markdown", normalized)

    def toggle_task(name: str, line: int) -> bool:
        """Toggle a Markdown task checkbox on 0-based ``line``; returns the new checked state."""
        target = scene.resolve(name)
        if scene.get_node(target).node_type != TYPE:
            raise CommandError(f"'{target}' is not a Markdown note")
        current = str(scene.get_node(target).attrs.get("markdown", ""))
        try:
            updated, checked = toggle_task_line(current, int(line))
        except ValueError as exc:
            raise CommandError(str(exc)) from exc
        scene.set_attr(target, "markdown", updated)
        return checked

    def collapse(nodes: Any = None, collapsed: bool | None = None) -> list[str]:
        """Collapse or expand Markdown notes into compact title pills."""
        names = markdown_names(nodes)
        if not names:
            raise CommandError("Select a Markdown note")
        if collapsed is None:
            collapsed = not all(bool(scene.get_node(n).attrs.get("collapsed", False)) for n in names)
        changed = [n for n in names if bool(scene.get_node(n).attrs.get("collapsed", False)) != bool(collapsed)]
        for name in changed:
            scene.set_attr(name, "collapsed", bool(collapsed))
        return changed

    def import_file(path: str, translate: Any = None, parent: str | None = None) -> str:
        """Import a ``.md`` file as an embedded Markdown note (remembering its source path for manual sync)."""
        x, y = (float(translate[0]), float(translate[1])) if translate is not None else (0.0, 0.0)
        name = service.import_file(path, x, y, parent=None)
        if parent:
            ctx.run("parent", name, parent)
        session.selection.set([name])
        return name

    def set_source(name: str, path: str) -> str:
        """Link a Markdown note to a ``.md`` file path for manual Pull / Push sync."""
        target = scene.resolve(name)
        if scene.get_node(target).node_type != TYPE:
            raise CommandError(f"'{target}' is not a Markdown note")
        real = Path(path).expanduser()
        stored = session.to_scene_path(real)
        updates: dict[str, Any] = {"source_path": stored}
        if real.is_file():
            try:
                updates["source_hash"] = content_hash(real.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError):
                pass
        scene.set_attrs(target, updates)
        return stored

    def clear_source(nodes: Any = None) -> list[str]:
        """Detach Markdown notes from their external source file (keeps embedded text)."""
        names = markdown_names(nodes)
        if not names:
            raise CommandError("Select a Markdown note")
        changed: list[str] = []
        for name in names:
            attrs = scene.get_node(name).attrs
            if attrs.get("source_path") or attrs.get("source_hash"):
                scene.set_attrs(name, {"source_path": "", "source_hash": ""})
                changed.append(name)
        return changed

    def pull_from_file(nodes: Any = None) -> list[str]:
        """Manually pull external ``.md`` file contents into the selected Markdown note(s)."""
        names = markdown_names(nodes)
        if not names:
            raise CommandError("Select a Markdown note")
        pulled: list[str] = []
        for name in names:
            resolved = service.resolve_source(name)
            if resolved is None:
                raise CommandError(f"'{name}' has no linked source .md file")
            if not resolved.is_file():
                raise CommandError(f"Source file not found: {resolved}")
            try:
                text = normalize_newlines(resolved.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError) as exc:
                raise CommandError(f"Could not read {resolved.name}: {exc}") from exc
            if text.startswith("\ufeff"):
                text = text[1:]
            digest = content_hash(text)
            attrs = scene.get_node(name).attrs
            updates: dict[str, Any] = {}
            if differs(attrs.get("markdown", ""), text):
                updates["markdown"] = text
            if differs(attrs.get("source_hash", ""), digest):
                updates["source_hash"] = digest
            if updates:
                scene.set_attrs(name, updates)
                pulled.append(name)
        return pulled

    def push_to_file(name: str | None = None, path: str | None = None) -> str:
        """Manually write a Markdown note's content to its linked ``.md`` file (or ``path``)."""
        if name is None:
            names = markdown_names(None)
            if not names:
                raise CommandError("Select a Markdown note")
            target = names[0]
        else:
            target = scene.resolve(name)
        if scene.get_node(target).node_type != TYPE:
            raise CommandError(f"'{target}' is not a Markdown note")
        dest = Path(path).expanduser() if path else service.resolve_source(target)
        if dest is None:
            raise CommandError(f"'{target}' has no linked source .md file; pass a destination path")
        text = normalize_newlines(str(scene.get_node(target).attrs.get("markdown", "")))
        try:
            _write_text_atomic(dest, text)
        except OSError as exc:
            raise CommandError(f"Could not write {dest}: {exc}") from exc
        stored = session.to_scene_path(dest)
        digest = content_hash(text)
        scene.set_attrs(target, {"source_path": stored, "source_hash": digest})
        return dest.as_posix()

    def sync_status(name: str | None = None) -> dict[str, Any]:
        """Sync status between a Markdown note and its linked ``.md`` file on disk."""
        if name is None:
            names = markdown_names(None)
            if not names:
                raise CommandError("Select a Markdown note")
            target = names[0]
        else:
            target = scene.resolve(name)
        if scene.get_node(target).node_type != TYPE:
            raise CommandError(f"'{target}' is not a Markdown note")
        return service.sync_status(target)

    def get_markdown(nodes: Any = None) -> str:
        names = markdown_names(nodes)
        if not names:
            raise CommandError("Select a Markdown note to copy")
        return "\n\n---\n\n".join(str(scene.get_node(n).attrs.get("markdown", "")) for n in names)

    def sync_frontmatter(nodes: Any = None) -> list[str]:
        """Copy YAML frontmatter ``tags`` and scalar fields onto the node's tags and metadata."""
        names = markdown_names(nodes)
        if not names:
            raise CommandError("Select a Markdown note")
        updated: list[str] = []
        for name in names:
            node = scene.get_node(name)
            doc = parse_markdown(str(node.attrs.get("markdown", "")))
            if not doc.frontmatter:
                continue
            changes: dict[str, Any] = {}
            fm_tags = doc.frontmatter.get("tags")
            if isinstance(fm_tags, (list, str)):
                raw_tags = [fm_tags] if isinstance(fm_tags, str) else [str(t) for t in fm_tags]
                merged = clean_tags([*(node.attrs.get("tags") or []), *raw_tags])
                if merged != list(node.attrs.get("tags") or []):
                    changes["tags"] = merged
            meta = dict(node.attrs.get("metadata") or {})
            meta_changed = False
            for key, val in doc.frontmatter.items():
                if key == "tags" or isinstance(val, (dict, list)) or val is None:
                    continue
                if meta.get(key) != val:
                    meta[key] = val
                    meta_changed = True
            if meta_changed:
                changes["metadata"] = meta
            if changes:
                scene.set_attrs(name, changes)
                updated.append(name)
        return updated

    ctx.command("create", create_markdown, alias="create_markdown", label="Add markdown")
    ctx.command("set_attrs", set_attrs, label=lambda updates, nodes=None, label="Edit markdown": label)
    ctx.command("set_markdown", set_markdown, label="Edit markdown")
    ctx.command("toggle_task", toggle_task, label="Toggle task")
    ctx.command("collapse", collapse, label=lambda nodes=None, collapsed=None: (
        "Expand markdown" if collapsed is False else "Collapse markdown"))
    ctx.command("import_file", import_file, alias="import_markdown", label="Import markdown")
    ctx.command("set_source", set_source, label="Link markdown source")
    ctx.command("clear_source", clear_source, label="Detach markdown source")
    ctx.command("pull_from_file", pull_from_file, label="Pull from markdown file")
    ctx.command("push_to_file", push_to_file, label="Push to markdown file")
    ctx.command("sync_status", sync_status, undoable=False, echo=False)
    ctx.command("get_markdown", get_markdown, undoable=False, echo=False)
    ctx.command("sync_frontmatter", sync_frontmatter, label="Sync frontmatter")


def activate_ui(ui: Any) -> None:
    from .ui import activate_markdown_ui

    activate_markdown_ui(ui)
