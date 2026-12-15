"""Markdown export/import and PDF page layout helpers for ``doc_stack``."""
from __future__ import annotations

import mimetypes
import os
import re
import shutil
from pathlib import Path
from typing import Any

from pixelref.builtins.markdown.parser import derive_title, normalize_newlines, parse_frontmatter
from pixelref.builtins.stacks.layout import (
    DEFAULT_WIDTH,
    MIN_WIDTH,
    STACK,
    chrome_insets,
    reflow_stack,
    stack_bounds,
    stack_children,
)
from pixelref.plugin_api import CommandError, xform

_FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_IMAGE_LINE_RE = re.compile(r"^\s*!\[([^\]]*)\]\(([^)\s]+)(?:\s+[\"'][^\"']*[\"'])?\)\s*$")
_HEADING_RE = re.compile(r"^ {0,3}(#{1,2})\s+(.+?)\s*#*\s*$")


def _unique_dest(asset_dir: Path, filename: str) -> Path:
    base = Path(filename)
    candidate = asset_dir / base.name
    if not candidate.exists():
        return candidate
    stem, suffix = base.stem, base.suffix
    idx = 1
    while True:
        cand = asset_dir / f"{stem}_{idx}{suffix}"
        if not cand.exists():
            return cand
        idx += 1


def _emit_stack_blocks(
    session: Any,
    node_name: str,
    chunks: list[str],
    asset_dir: Path | None,
    copied_map: dict[str, str],
    heading_level: int = 2,
    is_first_markdown: list[bool] | None = None,
) -> None:
    if is_first_markdown is None:
        is_first_markdown = [True]
    scene = session.scene
    if not scene.has(node_name):
        return
    node = scene.get_node(node_name)
    attrs = node.attrs
    ntype = node.node_type

    if ntype == STACK:
        title = str(attrs.get("title", "") or "").strip()
        is_auto = bool(attrs.get("auto_row", False))
        show_hdr = bool(attrs.get("show_header", False)) or str(attrs.get("chrome", "seamless")) in ("card", "page")
        if title and not is_auto and show_hdr and chunks:
            hashes = "#" * max(1, min(6, heading_level))
            chunks.append(f"{hashes} {title}")
        for child in stack_children(scene, node_name):
            _emit_stack_blocks(
                session,
                child,
                chunks,
                asset_dir=asset_dir,
                copied_map=copied_map,
                heading_level=min(6, heading_level + 1),
                is_first_markdown=is_first_markdown,
            )
        return

    if ntype == "annotation_markdown":
        raw = normalize_newlines(str(attrs.get("markdown", ""))).strip()
        if not raw:
            return
        if is_first_markdown[0]:
            is_first_markdown[0] = False
            chunks.append(raw)
        else:
            fm, body_lines, _off = parse_frontmatter(raw)
            content = "\n".join(body_lines).strip() if fm else raw
            if content:
                chunks.append(content)
        return

    if ntype == "annotation_code":
        code_text = normalize_newlines(str(attrs.get("code", ""))).rstrip("\n")
        lang = str(attrs.get("language", "text") or "").strip()
        if lang == "text":
            lang = ""
        fence = "```"
        while fence in code_text:
            fence += "`"
        chunks.append(f"{fence}{lang}\n{code_text}\n{fence}")
        return

    if ntype == "annotation_text":
        txt = normalize_newlines(str(attrs.get("text", ""))).strip()
        if txt:
            chunks.append(txt)
        return

    if ntype == "image":
        raw_path = str(attrs.get("path", "") or "").strip()
        resolved_str = session.resolve_path(raw_path) if raw_path else ""
        src = Path(resolved_str) if resolved_str else None
        asset_id = str(attrs.get("asset", "") or "").strip()

        if src is not None and src.is_file():
            alt = src.stem.replace("_", " ").replace("-", " ").strip() or "image"
            if asset_dir is not None:
                key = f"file:{src.resolve()}"
                if key in copied_map:
                    rel = copied_map[key]
                else:
                    asset_dir.mkdir(parents=True, exist_ok=True)
                    dest = _unique_dest(asset_dir, src.name)
                    shutil.copy2(src, dest)
                    rel = f"{asset_dir.name}/{dest.name}"
                    copied_map[key] = rel
                chunks.append(f"![{alt}]({rel})")
            else:
                chunks.append(f"![{alt}]({src})")
            return

        if asset_id and asset_dir is not None:
            try:
                asset_obj = scene.get_asset(asset_id)
            except Exception:
                asset_obj = None
            if asset_obj is not None and getattr(asset_obj, "data", None):
                key = f"asset:{asset_id}"
                raw_name = str(getattr(asset_obj, "name", "") or "").strip()
                ext = Path(raw_name).suffix if raw_name else ""
                if not ext and getattr(asset_obj, "mime", ""):
                    ext = mimetypes.guess_extension(asset_obj.mime.split(";")[0].strip()) or ".png"
                if not ext:
                    ext = ".png"
                fname = Path(raw_name).name if raw_name and Path(raw_name).suffix else f"{node_name}{ext}"
                alt = Path(fname).stem.replace("_", " ").replace("-", " ").strip() or "image"
                if key in copied_map:
                    rel = copied_map[key]
                else:
                    asset_dir.mkdir(parents=True, exist_ok=True)
                    dest = _unique_dest(asset_dir, fname)
                    dest.write_bytes(asset_obj.data)
                    rel = f"{asset_dir.name}/{dest.name}"
                    copied_map[key] = rel
                chunks.append(f"![{alt}]({rel})")
                return

        if resolved_str or raw_path:
            alt = Path(resolved_str or raw_path).stem or "image"
            chunks.append(f"![{alt}]({resolved_str or raw_path})")


def export_markdown(session: Any, stack_name: str, path: str | Path, copy_images: bool = True) -> str:
    """Export ``stack_name`` (and nested stacks) to an ordered Obsidian-compatible ``.md`` file."""
    scene = session.scene
    if not scene.has(stack_name) or scene.get_node(stack_name).node_type != STACK:
        raise CommandError(f"Expected doc_stack node, got {stack_name!r}")

    out_path = Path(path).expanduser()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    asset_dir = out_path.parent / f"{out_path.stem}_assets" if copy_images else None
    copied_map: dict[str, str] = {}

    chunks: list[str] = []
    node = scene.get_node(stack_name)
    title = str(node.attrs.get("title", "") or "").strip()
    is_first = [True]

    children = stack_children(scene, stack_name)
    if title and (bool(node.attrs.get("show_header", False)) or str(node.attrs.get("chrome", "seamless")) in ("card", "page")):
        has_top_h1 = False
        if children and scene.get_node(children[0]).node_type == "annotation_markdown":
            first_raw = normalize_newlines(str(scene.get_node(children[0]).attrs.get("markdown", "")))
            fm, body_lines, _off = parse_frontmatter(first_raw)
            body = "\n".join(body_lines)
            first_line = body.lstrip().splitlines()[0] if body.strip() else ""
            has_top_h1 = bool(fm) or first_line.startswith("# ")
        if not has_top_h1:
            chunks.append(f"# {title}")

    for child in children:
        _emit_stack_blocks(
            session,
            child,
            chunks,
            asset_dir=asset_dir,
            copied_map=copied_map,
            heading_level=2,
            is_first_markdown=is_first,
        )

    text = "\n\n".join(chunks).rstrip() + "\n" if chunks else ""
    tmp = out_path.with_suffix(out_path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, out_path)
    return str(out_path)


def _split_markdown_segments(
    body: str,
    frontmatter_raw: str,
) -> list[tuple[str, dict[str, Any]]]:
    """Split Markdown text into semantic stack segments: ``('markdown'|'code'|'image', payload)``."""
    lines = normalize_newlines(body).splitlines()
    segments: list[tuple[str, dict[str, Any]]] = []
    buf: list[str] = []

    def flush_md() -> None:
        text = "\n".join(buf).strip()
        buf.clear()
        if text:
            segments.append(("markdown", {"text": text}))

    i = 0
    while i < len(lines):
        line = lines[i]
        fm = _FENCE_RE.match(line)
        if fm:
            flush_md()
            marker = fm.group(1)
            fence_char = marker[0]
            fence_len = len(marker)
            lang = fm.group(2).strip().split()[0] if fm.group(2).strip() else "text"
            code_lines: list[str] = []
            i += 1
            while i < len(lines):
                close_m = _FENCE_RE.match(lines[i])
                if close_m and close_m.group(1)[0] == fence_char and len(close_m.group(1)) >= fence_len and not close_m.group(2).strip():
                    i += 1
                    break
                code_lines.append(lines[i])
                i += 1
            segments.append(("code", {"language": lang, "code": "\n".join(code_lines)}))
            continue

        im = _IMAGE_LINE_RE.match(line)
        if im:
            flush_md()
            segments.append(("image", {"alt": im.group(1), "target": im.group(2), "raw": line}))
            i += 1
            continue

        hm = _HEADING_RE.match(line)
        if hm and any(s.strip() for s in buf):
            flush_md()
        buf.append(line)
        i += 1

    flush_md()

    if frontmatter_raw:
        placed = False
        for _idx, (kind, payload) in enumerate(segments):
            if kind == "markdown":
                payload["text"] = f"{frontmatter_raw}\n{payload['text']}"
                placed = True
                break
        if not placed:
            segments.insert(0, ("markdown", {"text": frontmatter_raw}))

    return segments


def _extract_raw_frontmatter(text: str) -> tuple[str, str]:
    norm = normalize_newlines(text)
    fm_parsed, body_lines, off = parse_frontmatter(norm)
    if fm_parsed and off > 0:
        lines = norm.split("\n")
        return "\n".join(lines[:off]), "\n".join(body_lines)
    return "", norm


def import_markdown(
    session: Any,
    source: str | Path,
    translate: list[float] | tuple[float, float] | None = None,
    is_file: bool = True,
    chrome: str = "seamless",
    width: float = DEFAULT_WIDTH,
    measurer: Any = None,
) -> str:
    """Import a Markdown file or string as a vertical ``doc_stack`` of modular blocks."""
    base_dir: Path | None = None
    default_title = ""
    if is_file:
        p = Path(source).expanduser()
        if not p.is_file():
            raise CommandError(f"Markdown file not found: {p}")
        raw = p.read_text(encoding="utf-8")
        base_dir = p.parent
        default_title = p.stem
    else:
        raw = str(source)

    fm_dict, _, _ = parse_frontmatter(raw)
    fm_block, body = _extract_raw_frontmatter(raw)
    title = str(fm_dict.get("title", "") or "").strip() or derive_title(raw) or default_title

    segments = _split_markdown_segments(body, fm_block)
    if not segments:
        segments = [("markdown", {"text": normalize_newlines(raw)})]

    pos = [float(translate[0]), float(translate[1])] if translate is not None else [0.0, 0.0]
    stack_w = max(MIN_WIDTH, float(width))

    created_blocks: list[str] = []
    for kind, payload in segments:
        if kind == "code":
            code_text = payload["code"]
            lang = payload["language"] or "text"
            if session.scene.types.get("annotation_code") is not None:
                node_name = session.run(
                    "create_node",
                    "annotation_code",
                    translate=[0.0, 0.0],
                    code=code_text,
                    language=lang,
                    width=stack_w,
                    wrap=True,
                )
            else:
                md_fallback = f"```{'' if lang == 'text' else lang}\n{code_text}\n```"
                node_name = session.run("markdown.create", md_fallback, translate=[0.0, 0.0], width=stack_w)
            created_blocks.append(node_name)
            continue

        if kind == "image":
            target = payload["target"]
            resolved: Path | None = None
            cand = Path(target).expanduser()
            if cand.is_file():
                resolved = cand
            elif base_dir is not None and (base_dir / target).is_file():
                resolved = (base_dir / target).resolve()
            img_api = session.services.get("images")
            if resolved is not None and img_api is not None:
                try:
                    img_name = img_api.create_from_path(resolved, 0.0, 0.0, centered=True)
                    created_blocks.append(img_name)
                    continue
                except Exception:
                    pass
            node_name = session.run("markdown.create", payload["raw"], translate=[0.0, 0.0], width=stack_w)
            created_blocks.append(node_name)
            continue

        node_name = session.run("markdown.create", payload["text"], translate=[0.0, 0.0], width=stack_w)
        created_blocks.append(node_name)

    stack_name = session.run(
        "create_node",
        STACK,
        "Stack",
        translate=pos,
        width=stack_w,
        direction="vertical",
        chrome=chrome,
        title=title,
    )
    if created_blocks:
        session.run("move_nodes", created_blocks, parent=stack_name, place="into")
    reflow_stack(session, stack_name, measurer=measurer, target_width=stack_w)
    session.selection.set([stack_name])
    return stack_name


def create_pages(
    session: Any,
    stack_name: str,
    paper: str = "A4",
    orientation: str = "portrait",
    margin: float = 40.0,
) -> list[str]:
    """Generate block-aligned ``page_frame`` nodes covering ``stack_name`` for PDF export."""
    scene = session.scene
    if not scene.has(stack_name) or scene.get_node(stack_name).node_type != STACK:
        raise CommandError(f"Expected doc_stack node, got {stack_name!r}")
    if not session.commands.exists("pages.create"):
        raise CommandError("Pages plugin is required to generate print pages")

    from pixelref.builtins.pages import aspect  # optional plugin

    asp = aspect(paper, orientation) or (1.0 / 1.41421356 if orientation == "portrait" else 1.41421356)
    margin = max(0.0, float(margin))
    sb = stack_bounds(scene.get_node(stack_name).attrs)
    stack_w = sb[2]
    page_w = stack_w + 2.0 * margin
    page_h = max(240.0, page_w / max(0.2, asp))
    inner_h = max(80.0, page_h - 2.0 * margin)

    w_mat = xform.Matrix.from_list(session.compute(stack_name, "world_matrix"))
    w_stack_rect = w_mat.map_rect(sb)
    origin_x, origin_y = float(w_stack_rect[0]), float(w_stack_rect[1])

    children = stack_children(scene, stack_name)
    ranges: list[tuple[float, float]] = []
    if not children:
        ranges.append((0.0, sb[3]))
    else:
        for child_name in children:
            cn = scene.get_node(child_name)
            lb = session.local_bounds(child_name) or [0.0, 0.0, stack_w, 48.0]
            pr = xform.local_matrix(cn.attrs).map_rect(lb)
            ranges.append((float(pr[1]), float(pr[1] + pr[3])))

    _, pad_t, _, _pad_b = chrome_insets(scene.get_node(stack_name).attrs)
    pages_spans: list[tuple[float, float]] = []
    page_start = 0.0
    cur_end = pad_t
    for idx, (top, bottom) in enumerate(ranges):
        block_h = bottom - top
        if idx > 0 and (bottom - page_start) > inner_h and cur_end > page_start + 1.0:
            pages_spans.append((page_start, page_start + page_h))
            page_start = max(0.0, top)
            cur_end = bottom
        elif block_h > inner_h and bottom - page_start > inner_h:
            if cur_end > page_start + 1.0 and top > page_start + 1.0:
                pages_spans.append((page_start, page_start + page_h))
                page_start = top
            pos = page_start
            while pos < bottom - 1.0:
                pages_spans.append((pos, pos + page_h))
                pos += inner_h
            page_start = pos
            cur_end = bottom
        else:
            cur_end = max(cur_end, bottom)

    if cur_end > page_start + 1.0 or not pages_spans:
        pages_spans.append((page_start, page_start + page_h))

    base_title = str(scene.get_node(stack_name).attrs.get("title", "") or "").strip() or stack_name
    created_pages: list[str] = []
    for idx, (py_start, _py_end) in enumerate(pages_spans, start=1):
        title = f"{base_title} (p.{idx})" if len(pages_spans) > 1 else base_title
        pname = session.run(
            "pages.create",
            round(origin_x - margin, 2),
            round(origin_y + py_start - margin, 2),
            round(page_w, 2),
            round(page_h, 2),
            paper=paper,
            orientation=orientation,
            title=title,
        )
        created_pages.append(pname)
    return created_pages
