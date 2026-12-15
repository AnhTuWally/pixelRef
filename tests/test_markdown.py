"""Markdown notes: Obsidian-flavored parser, commands, manual .md sync, UI editor & exports."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QMimeData, QPointF, QUrl
from PySide6.QtWidgets import QApplication

from harness import make, tmp_dir
from pixelref.builtins.markdown.parser import (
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
    parse_frontmatter,
    parse_markdown,
    toggle_task_line,
)


def _headless():
    from pixelref.core.session import Session

    return Session().start()


# ---- Parser tests --------------------------------------------------------------------------------


def test_parser_frontmatter_headings_inline_callouts_tables_code_and_tasks():
    src = """---
title: Architecture Notes
tags: [obsidian, pixelref]
status: active
---
# Main Title

A paragraph with **bold**, *italic*, ~~strike~~, `inline()`, [docs](https://example.com), [[Target Note|Alias]], and #design.

## Tasks & Lists

- [ ] First task
- [x] Second done
  - [ ] Indented subtask

> [!WARNING] Watch Out
> Line one inside callout
> - nested list item

> Plain blockquote line

```python
def greet(name: str) -> str:
    return f"hi {name}"
```

| Key | Role | Notes |
| :--- | :---: | ---: |
| Alpha | **Core** | 42 |

---
"""
    doc = parse_markdown(src)
    assert doc.frontmatter["title"] == "Architecture Notes"
    assert doc.frontmatter["tags"] == ["obsidian", "pixelref"]
    assert doc.frontmatter["status"] == "active"

    # Outline levels
    assert [(h[0], h[1]) for h in doc.outline] == [(1, "Main Title"), (2, "Tasks & Lists")]

    # Inline span styles on the paragraph
    para = next(b for b in doc.blocks if isinstance(b, Paragraph))
    assert any(s.text == "bold" and s.bold for s in para.spans)
    assert any(s.text == "italic" and s.italic for s in para.spans)
    assert any(s.text == "strike" and s.strike for s in para.spans)
    assert any(s.text == "inline()" and s.code for s in para.spans)
    assert "".join(s.text for s in para.spans if s.kind == "link" and s.href == "https://example.com") == "docs"
    assert "".join(s.text for s in para.spans if s.kind == "wikilink" and s.href == "wikilink:Target Note") == "Alias"
    assert "".join(s.text for s in para.spans if s.kind == "tag") == "#design"

    # Tasks count & line-indexed toggling with frontmatter offset
    assert doc.task_count == 3 and doc.tasks_done == 1
    list_blk = next(b for b in doc.blocks if isinstance(b, ListBlock))
    first_task = list_blk.items[0]
    assert first_task.task is False
    toggled, new_checked = toggle_task_line(src, first_task.line)
    assert new_checked is True
    doc2 = parse_markdown(toggled)
    assert doc2.tasks_done == 2
    untoggled, new_checked2 = toggle_task_line(toggled, first_task.line)
    assert new_checked2 is False
    assert parse_markdown(untoggled).tasks_done == 1

    # Callout, Blockquote, CodeBlock, Table, Rule
    callout = next(b for b in doc.blocks if isinstance(b, Callout))
    assert callout.kind == "warning" and callout.title == "Watch Out"
    assert len(callout.blocks) >= 2
    assert any(isinstance(b, Blockquote) for b in doc.blocks)

    code_blk = next(b for b in doc.blocks if isinstance(b, CodeBlock))
    assert code_blk.language == "python" and "def greet" in code_blk.code

    tbl = next(b for b in doc.blocks if isinstance(b, Table))
    assert tbl.alignments == ["left", "center", "right"]
    assert ["".join(s.text for s in cell) for cell in tbl.headers] == ["Key", "Role", "Notes"]
    assert len(tbl.rows) == 1
    assert any(isinstance(b, Rule) for b in doc.blocks)

    # Unclosed frontmatter does not swallow body
    bad_fm, body_lines, _ = parse_frontmatter("---\nkey: val\n# Heading without close")
    assert bad_fm == {} and "# Heading" in "\n".join(body_lines)
    assert derive_title(src) == "Architecture Notes"


# ---- Headless commands, sync states & search -----------------------------------------------------


def test_headless_markdown_commands_undo_search_and_save_roundtrip():
    d = tmp_dir()
    s = _headless()
    try:
            md = s.run("markdown.create", "# Sprint Plan\n\n- [ ] Build parser\n- [x] Icons", [20, 40])
            md2 = s.run("create_markdown", "Second note #sprint", [100, 200])
            assert s.scene.get_node(md).node_type == "annotation_markdown"
            assert s.scene.get_node(md2).node_type == "annotation_markdown"

            # Toggle task and undo
            doc = parse_markdown(s.scene.get_node(md).attrs["markdown"])
            task_line = next(b for b in doc.blocks if isinstance(b, ListBlock)).items[0].line
            assert s.run("markdown.toggle_task", md, task_line) is True
            assert parse_markdown(s.scene.get_node(md).attrs["markdown"]).tasks_done == 2
            s.run("undo")
            assert parse_markdown(s.scene.get_node(md).attrs["markdown"]).tasks_done == 1

            # Set attrs multi-node + undo
            s.run("markdown.set_attrs", {"width": 520.0, "theme": "paper"}, [md, md2])
            assert s.scene.get_node(md).attrs["width"] == 520.0
            assert s.scene.get_node(md2).attrs["theme"] == "paper"
            s.run("undo")
            assert s.scene.get_node(md).attrs["width"] == 480.0

            # Collapse pill + bounds shrink
            full_h = s.local_bounds(md)[3]
            s.run("markdown.collapse", [md], True)
            pill_b = s.local_bounds(md)
            assert pill_b[3] < full_h and pill_b[3] < 48.0
            s.run("markdown.collapse", [md], False)

            # Frontmatter sync -> tags & metadata
            s.run("markdown.set_markdown", md, "---\ntitle: Synced Note\ntags: [alpha, beta]\n---\nBody text with keyword zeppelin")
            s.run("markdown.sync_frontmatter", [md])
            node = s.scene.get_node(md)
            assert set(node.attrs.get("tags", [])) >= {"alpha", "beta"}
            assert node.attrs.get("metadata", {}).get("title") == "Synced Note"

            # Find integration indexes markdown text, title, and source_path
            hits = s.run("find", "zeppelin")
            assert any(h["name"] == md for h in hits)

            # .pxref save/open round-trip
            px = d / "board.pxref"
            s.run("save_scene", str(px))
            s2 = _headless()
            try:
                s2.run("open_scene", str(px))
                n2 = s2.scene.get_node(md)
                assert "zeppelin" in n2.attrs["markdown"]
                assert n2.attrs.get("metadata", {}).get("title") == "Synced Note"
            finally:
                s2.shutdown()
    finally:
        s.shutdown()


def test_markdown_import_embeds_and_all_manual_sync_states():
    d = tmp_dir()
    md_file = d / "notes.md"
    md_file.write_text("# Disk V1\n\nInitial embedded note.", encoding="utf-8")

    s = _headless()
    try:
            # 1) Loose note with no source -> 'none'
            plain = s.run("markdown.create", "Standalone")
            assert s.run("markdown.sync_status", plain)["status"] == "none"

            # 2) Import embeds by default + 'synced'
            imported = s.run("markdown.import_file", str(md_file), [10, 20])
            attrs = s.scene.get_node(imported).attrs
            assert "Disk V1" in attrs["markdown"]
            assert attrs["source_hash"] == content_hash(md_file.read_text(encoding="utf-8"))
            assert s.run("markdown.sync_status", imported)["status"] == "synced"

            # External file change does NOT auto-overwrite note; transitions status to 'disk_changed'
            md_file.write_text("# Disk V2\n\nUpdated on disk.", encoding="utf-8")
            assert "Disk V1" in s.scene.get_node(imported).attrs["markdown"]
            assert s.run("markdown.sync_status", imported)["status"] == "disk_changed"

            # Manual Pull updates note + resets status to 'synced'
            pulled = s.run("markdown.pull_from_file", [imported])
            assert pulled == [imported]
            assert "Disk V2" in s.scene.get_node(imported).attrs["markdown"]
            assert s.run("markdown.sync_status", imported)["status"] == "synced"

            # Local edit -> 'local_changed'
            s.run("markdown.set_markdown", imported, "# Local V3\n\nEdited in board.")
            assert s.run("markdown.sync_status", imported)["status"] == "local_changed"

            # Simultaneous disk edit -> 'both_changed'
            md_file.write_text("# Disk V3b\n\nConcurrent edit.", encoding="utf-8")
            assert s.run("markdown.sync_status", imported)["status"] == "both_changed"

            # Manual Push writes back to disk + returns to 'synced'
            s.run("markdown.push_to_file", imported)
            assert "# Local V3" in md_file.read_text(encoding="utf-8")
            assert s.run("markdown.sync_status", imported)["status"] == "synced"

            # Missing file on disk -> 'missing'
            md_file.unlink()
            assert s.run("markdown.sync_status", imported)["status"] == "missing"

            # Relink & detach source
            other = d / "other.md"
            other.write_text("# Relinked\n\nHello.", encoding="utf-8")
            s.run("markdown.set_source", imported, str(other))
            assert s.run("markdown.sync_status", imported)["status"] == "local_changed"
            s.run("markdown.pull_from_file", [imported])
            assert "Relinked" in s.scene.get_node(imported).attrs["markdown"]
            s.run("markdown.clear_source", [imported])
            assert s.run("markdown.sync_status", imported)["status"] == "none"
    finally:
        s.shutdown()


# ---- UI: Item layout, checkboxes, overlays, editor panel, drop & export -------------------------


def test_markdown_ui_item_checkbox_overlays_panel_drop_and_exports():
    d = tmp_dir()
    md_file = d / "dropped.md"
    md_file.write_text("# Dropped\n\n- [ ] Check me\n\n[[Linked Target]]", encoding="utf-8")

    h = make()
    try:
        assert h.app.keymap.conflicts() == []

        src = "# Canvas Card\n\n- [ ] Item A\n- [x] Item B\n\n> [!TIP] Great\n> Tip body\n\n```python\nprint(1)\n```\n\n| A | B |\n| - | - |\n| 1 | 2 |"
        md = h.run("markdown.create", src, [40, 60])
        h.refresh()

        item = h.item(md)
        assert item is not None
        from pixelref.builtins.markdown.items import MarkdownItem, measure_markdown_attrs

        assert isinstance(item, MarkdownItem)
        measured = measure_markdown_attrs(h.scene.get_node(md).attrs)
        assert abs(item.boundingRect().height() - measured[3]) < 1.5

        # Checkbox hit-testing on painted layout
        cb_list = item._layout.checkboxes
        assert len(cb_list) == 2
        cb_rect, line_no, _checked = cb_list[0]
        assert item.checkbox_at(cb_rect.center()) == line_no
        h.run("markdown.toggle_task", md, line_no)
        h.refresh()
        assert parse_markdown(h.attr(md, "markdown")).tasks_done == 2

        # InlineMarkdownOverlay open -> edit -> commit -> undo; Esc cancel
        assert h.run("markdown.edit_inline", md) is True
        ui_svc = h.session.services.require("markdown.ui")
        assert ui_svc.editing_node() == md
        ui_svc.overlay.edit.setPlainText("# Edited Inline\n\nUpdated paragraph.")
        ui_svc.overlay.commit()
        assert ui_svc.editing_node() is None
        assert h.attr(md, "markdown").startswith("# Edited Inline")
        h.undo()
        assert h.attr(md, "markdown").startswith("# Canvas Card")

        assert h.run("markdown.edit_inline", md) is True
        ui_svc.overlay.edit.setPlainText("Should Discard")
        ui_svc.overlay.cancel()
        assert h.attr(md, "markdown").startswith("# Canvas Card")

        # Docked/popup MarkdownEditorPanel (Alt+E target)
        h.session.selection.set([md])
        h.run("panels.popup", "markdown_editor")
        QApplication.processEvents()
        assert ui_svc.panels
        panel = ui_svc.panels[-1]
        panel.set_mode("preview")
        panel.set_mode("source")
        panel.set_mode("split")
        panel.editor.setPlainText("# Edited In Panel\n\nPanel body.")
        panel.commit_pending()
        assert h.attr(md, "markdown").startswith("# Edited In Panel")

        # .md drop ingest handler creates embedded note
        handlers = [x for x in h.session.extensions.contributions("ingest.handlers") if x.name == "markdown.files"]
        assert len(handlers) == 1
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(str(md_file))])
        assert handlers[0].accepts(mime)
        assert "Markdown file" in (handlers[0].describe(mime) or "")
        handlers[0].ingest(h.app.active_view(), QPointF(300, 100), mime)
        h.refresh()
        md_nodes = [n for n, nd in h.scene.nodes.items() if nd.node_type == "annotation_markdown"]
        assert len(md_nodes) >= 2

        # PNG and PDF exports produce valid non-empty files
        png_out = d / "render.png"
        h.run("export.render", str(png_out))
        assert png_out.is_file() and png_out.stat().st_size > 200

        page = h.run("pages.create", 0.0, 0.0, 600.0, 800.0, "Free", "portrait", "MD Page")
        h.refresh()
        pdf_out = d / "board.pdf"
        h.run("pages.export_pdf", str(pdf_out), [page])
        assert pdf_out.is_file() and pdf_out.read_bytes().startswith(b"%PDF")
    finally:
        h.close()
