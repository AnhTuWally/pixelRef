"""Document stacks & magnetic chaining: layout reflow, chromes, drag-drop, .md I/O & PDF pages."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QImage, QTransform

from harness import approx, make, tmp_dir
from pixelref.builtins.stacks.layout import STACK, stack_children
from pixelref.core import xform


def _headless():
    from pixelref.core.session import Session

    return Session().start()


def _make_png(path: Path, w: int = 200, h: int = 100, rgb: tuple[int, int, int] = (90, 150, 220)) -> Path:
    img = QImage(w, h, QImage.Format_RGBA8888)
    img.fill(QColor(*rgb))
    assert img.save(str(path))
    return path


def _world_rect(session, name: str) -> list[float]:
    lb = session.local_bounds(name)
    wm = xform.Matrix.from_list(session.compute(name, "world_matrix"))
    return wm.map_rect(lb)


# ---- Headless layout, live reflow & stack commands -----------------------------------------------


def test_stack_defaults_vertical_reflow_single_undo_and_outliner_order():
    s = _headless()
    try:
        stack = s.run("stacks.create", 100.0, 50.0)
        sn = s.scene.get_node(stack)
        assert sn.node_type == STACK
        assert sn.attrs["chrome"] == "seamless"
        assert sn.attrs["direction"] == "vertical"

        b1 = stack_children(s.scene, stack)[0]
        b2 = s.run("markdown.create", "## Second\n\nShort text.", [0, 0], width=200)
        b3 = s.run("markdown.create", "## Third", [0, 0], width=200)
        s.run("stacks.insert", stack, b2, -1)
        s.run("stacks.insert", stack, b3, -1)

        order = stack_children(s.scene, stack)
        assert order == [b1, b2, b3]
        # Outliner iterates reversed(children_of(stack)) -> matches stack_children exactly
        assert list(reversed(s.scene.children_of(stack))) == order

        # Child widths fitted to vertical stack width (560)
        for child in order:
            assert approx(s.scene.get_node(child).attrs["width"], 560.0, 0.2)

        y2_before = s.scene.get_node(b2).attrs["translate"][1]
        y3_before = s.scene.get_node(b3).attrs["translate"][1]
        stack_h_before = s.local_bounds(stack)[3]

        # Editing top markdown block automatically reflows b2/b3 downwards in 1 undo step
        s.run("markdown.set_markdown", b1, "# Expanded\n\n" + "\n\n".join(f"Paragraph line {i}" for i in range(12)))
        y2_after = s.scene.get_node(b2).attrs["translate"][1]
        y3_after = s.scene.get_node(b3).attrs["translate"][1]
        stack_h_after = s.local_bounds(stack)[3]
        assert y2_after > y2_before + 80.0
        assert y3_after > y3_before + 80.0
        assert stack_h_after > stack_h_before + 80.0

        # Single undo restores both markdown text AND sibling positions + stack computed_size
        s.run("undo")
        assert approx(s.scene.get_node(b2).attrs["translate"][1], y2_before, 0.5)
        assert approx(s.scene.get_node(b3).attrs["translate"][1], y3_before, 0.5)
        assert approx(s.local_bounds(stack)[3], stack_h_before, 0.5)
    finally:
        s.shutdown()


def test_horizontal_equal_height_image_strip_and_nested_width_cascade():
    d = tmp_dir()
    p1 = _make_png(d / "wide.png", 300, 100, (200, 80, 80))   # 3:1
    p2 = _make_png(d / "tall.png", 100, 200, (80, 180, 120))  # 1:2

    s = _headless()
    try:
            imgs = s.services.require("images")
            img1 = imgs.create_from_path(p1, 0.0, 0.0, centered=True)
            img2 = imgs.create_from_path(p2, 500.0, 20.0, centered=True)

            # Width-fitted horizontal row equalizes image heights & fills column width flush
            row = s.run("stacks.wrap", [img1, img2], "horizontal", "seamless", "")
            s.run("stacks.set_attrs", {"fit_children": "width", "width": 560.0, "gap": 12.0}, [row])
            r1 = _world_rect(s, img1)
            r2 = _world_rect(s, img2)
            assert approx(r1[3], r2[3], 1.0), "both images in horizontal row have equal rendered height"
            assert approx(r1[2] + 12.0 + r2[2], 560.0, 2.0), "flush width matches stack width"

            # Height-fitted standalone horizontal strip scales images to row_height
            s.run("stacks.set_attrs", {"fit_children": "height", "row_height": 180.0, "gap": 8.0}, [row])
            r1h = _world_rect(s, img1)
            r2h = _world_rect(s, img2)
            assert approx(r1h[3], 180.0, 1.0) and approx(r2h[3], 180.0, 1.0)
            assert r2h[0] > r1h[0] + r1h[2]

            # Vertical stack with nested auto_row cascades width resize down
            v = s.run("stacks.create", 0.0, 0.0, "vertical", "seamless", "", 500.0, 10.0, True)
            c1 = stack_children(s.scene, v)[0]
            c2 = s.run("markdown.create", "Right column block", [0, 0], width=200)
            auto_row = s.run("stacks.split_row", c1, c2, "right")
            assert s.scene.get_node(auto_row).attrs["auto_row"] is True
            assert approx(_world_rect(s, auto_row)[2], 500.0, 1.0)

            s.run("stacks.set_attrs", {"width": 720.0}, [v])
            assert approx(s.scene.get_node(auto_row).attrs["width"], 720.0, 1.0)
            # Both split-row columns widened cleanly to ~ (720 - 10) / 2 = 355
            assert approx(s.scene.get_node(c1).attrs["width"], 355.0, 2.0)
            assert approx(s.scene.get_node(c2).attrs["width"], 355.0, 2.0)

            # Removing one child from auto_row automatically unwraps the degenerate 1-child row stack!
            s.run("stacks.remove", c2)
            assert not s.scene.has(auto_row)
            assert s.scene.get_node(c1).parent == v
    finally:
        s.shutdown()


def test_reorder_move_step_chain_collapse_ungroup_and_backdrop_non_interference():
    s = _headless()
    try:
        # Loose nodes chained magnetically into seamless stack
        a = s.run("markdown.create", "# A", [10, 10])
        b = s.run("markdown.create", "# B", [10, 100])
        c = s.run("markdown.create", "# C", [10, 250])
        st = s.run("stacks.chain", a, b, "below")
        assert s.scene.get_node(st).attrs["chrome"] == "seamless"
        assert stack_children(s.scene, st) == [a, b]
        s.run("stacks.insert", st, c, -1)
        assert stack_children(s.scene, st) == [a, b, c]

        # Reorder & move_step
        s.run("stacks.reorder", st, c, 0)
        assert stack_children(s.scene, st) == [c, a, b]
        s.selection.set([c])
        assert s.run("stacks.move_step", 1) is True
        assert stack_children(s.scene, st) == [a, c, b]

        # insert_markdown_after inside stack & on loose node
        inserted = s.run("stacks.insert_markdown_after", c, "Between C and B")
        assert stack_children(s.scene, st) == [a, c, inserted, b]

        # Backdrop NEVER steals children out of a doc_stack, while hosting the whole stack cleanly
        backdrops_svc = s.services.require("backdrops")
        bd = s.run("backdrops.create", -50.0, -50.0, 900.0, 1200.0, "Zone")
        s.run("backdrops.settle")
        assert backdrops_svc.eligible(a) is False
        assert backdrops_svc.eligible(st) is True
        assert s.scene.get_node(a).parent == st
        assert s.scene.get_node(st).parent == bd

        # Collapse stack & verify compact pill bounds
        full_h = s.local_bounds(st)[3]
        assert s.run("stacks.collapse", st, True) is True
        assert s.local_bounds(st)[3] < 48.0 < full_h
        s.run("stacks.collapse", st, False)

        # grouping.ungroup ("Unstack") dissolves stack cleanly while keeping child blocks
        s.selection.set([st])
        s.run("grouping.ungroup")
        assert not s.scene.has(st)
        for child in (a, c, inserted, b):
            assert s.scene.has(child)
            assert s.scene.get_node(child).parent != st
    finally:
        s.shutdown()


def test_stack_export_import_markdown_roundtrip_and_pages():
    d = tmp_dir()
    _make_png(d / "diagram.png", 240, 120, (120, 160, 240))
    md_src = d / "guide.md"
    md_src.write_text(
        "---\ntitle: User Guide\n---\n# Intro\n\nWelcome to the guide.\n\n"
        "## Code Example\n\n```python\nprint('hello')\n```\n\n"
        "![diagram](diagram.png)\n",
        encoding="utf-8",
    )

    s = _headless()
    try:
            stack = s.run("stacks.import_markdown", str(md_src), [50.0, 60.0], True, "seamless", 520.0)
            children = stack_children(s.scene, stack)
            types = [s.scene.get_node(c).node_type for c in children]
            assert "annotation_markdown" in types
            assert "annotation_code" in types
            assert "image" in types

            out_md = d / "exported" / "bundle.md"
            written = s.run("stacks.export_markdown", stack, str(out_md), True)
            assert Path(written) == out_md and out_md.is_file()
            text = out_md.read_text(encoding="utf-8")
            assert "# Intro" in text
            assert "```python" in text and "print('hello')" in text
            assert "bundle_assets/diagram.png" in text
            assert (d / "exported" / "bundle_assets" / "diagram.png").is_file()

            # Block-aligned pagination creates at least one page covering stack width + margins
            pages = s.run("stacks.create_pages", stack, "A4", "portrait", 40.0)
            assert len(pages) >= 1
            for pname in pages:
                pnode = s.scene.get_node(pname)
                assert pnode.node_type == "page_frame"
                assert pnode.attrs["size"][0] >= 520.0 + 80.0 - 1.0
    finally:
        s.shutdown()


# ---- Qt UI tests: live measurer, 4 chromes, collapse hiding, drag interactions, PDF ----------------


def test_stacks_ui_chromes_live_measurer_collapse_drags_and_pdf():
    d = tmp_dir()
    h = make()
    try:
        assert h.app.keymap.conflicts() == []
        canvas = h.app.canvas

        # 1) Create vertical stack with 2 markdown cards and verify Qt live measurer in 1 undo step
        st = h.run("stacks.create", 80.0, 60.0, "vertical", "seamless", "Doc Title", 500.0, 12.0, True)
        c1 = stack_children(h.scene, st)[0]
        c2 = h.run("markdown.create", "Bottom paragraph", [0, 0], width=500.0)
        h.run("stacks.insert", st, c2, -1)
        h.refresh()

        from pixelref.builtins.markdown.items import measure_markdown_attrs
        from pixelref.builtins.stacks.ui import StackItem

        s_item = h.item(st)
        assert isinstance(s_item, StackItem)
        y2_initial = h.attr(c2, "translate")[1]

        h.run("markdown.set_markdown", c1, "# Long Header\n\n" + "\n\n".join(f"Line {i}" for i in range(10)))
        h.refresh()
        c1_qt_h = measure_markdown_attrs(h.scene.get_node(c1).attrs)[3]
        y2_updated = h.attr(c2, "translate")[1]
        assert approx(y2_updated, c1_qt_h + 12.0, 1.5), "exact Qt QTextDocument height drives sibling Y"
        assert approx(h.item(c2).pos().y(), y2_updated, 1.0)

        h.undo()
        h.refresh()
        assert approx(h.attr(c2, "translate")[1], y2_initial, 1.0)

        # 2) All 4 chrome modes update in place (same QGraphicsItem via STACK_LIVE_ATTRS)
        s_item = h.item(st)
        for chrome in ("seamless", "rail", "card", "page"):
            h.run("stacks.set_attrs", {"chrome": chrome, "show_header": True}, [st])
            canvas.refresh()
            assert h.item(st) is s_item, f"StackItem updated in place for chrome={chrome}"
            assert not s_item.boundingRect().isEmpty()

        # 3) Collapse hides children while respecting an individually hidden child when re-expanded
        h.run("set_attrs", c2, {"visibility": 0})
        h.refresh()
        h.run("stacks.collapse", st, True)
        h.refresh()
        assert not h.item(c1).isVisible() and not h.item(c2).isVisible()
        h.run("stacks.collapse", st, False)
        h.refresh()
        assert h.item(c1).isVisible() and not h.item(c2).isVisible()
        h.run("set_attrs", c2, {"visibility": 1})
        h.refresh()

        # 4) Drag interactions via CanvasDocument begin_interaction -> mark_dirty -> end_interaction("Move")
        # 4a) Reorder c2 above c1 (into slot 0)
        c2_item = h.item(c2)
        canvas.begin_interaction()
        c2_item.set_local_transform(QTransform.fromTranslate(h.attr(c2, "translate")[0], -10.0))
        canvas.mark_dirty(c2_item)
        canvas.end_interaction("Move")
        h.refresh()
        assert stack_children(h.scene, st) == [c2, c1]
        assert approx(h.item(c2).pos().y(), h.attr(c2, "translate")[1], 1.0)
        assert approx(h.item(c1).pos().y(), h.attr(c1, "translate")[1], 1.0)

        # 4b) Split-row drop on left/right 18% strip
        c3 = h.run("markdown.create", "Side note", [900.0, 50.0], width=240.0)
        h.refresh()
        c1_wrect = _world_rect(h.session, c1)
        c3_item = h.item(c3)
        target_cx = c1_wrect[0] + c1_wrect[2] * 0.92
        target_cy = c1_wrect[1] + c1_wrect[3] * 0.5
        c3_lb = h.session.local_bounds(c3)
        canvas.begin_interaction()
        c3_item.set_local_transform(QTransform.fromTranslate(target_cx - c3_lb[2] * 0.5, target_cy - c3_lb[3] * 0.5))
        canvas.mark_dirty(c3_item)
        canvas.end_interaction("Move")
        h.refresh()
        assert h.scene.get_node(c1).parent != st
        row_parent = h.scene.get_node(c1).parent
        assert h.scene.get_node(row_parent).attrs["auto_row"] is True
        assert stack_children(h.scene, row_parent) == [c1, c3]

        # 4c) Detach > 28px outside stack
        canvas.begin_interaction()
        c2_item = h.item(c2)
        c2_item.set_local_transform(QTransform.fromTranslate(1200.0, 200.0))
        canvas.mark_dirty(c2_item)
        canvas.end_interaction("Move")
        h.refresh()
        assert h.scene.get_node(c2).parent != st

        # 4d) Magnetic 22px midpoint socket chain between two loose notes
        n_top = h.run("markdown.create", "Top loose", [0.0, 600.0], width=300.0)
        n_bot = h.run("markdown.create", "Bottom loose", [600.0, 600.0], width=300.0)
        h.refresh()
        top_wr = _world_rect(h.session, n_top)
        bot_item = h.item(n_bot)
        bot_lb = h.session.local_bounds(n_bot)
        canvas.begin_interaction()
        snap_tx = top_wr[0] + top_wr[2] * 0.5 - bot_lb[2] * 0.5
        snap_ty = top_wr[1] + top_wr[3] + 10.0
        bot_item.set_local_transform(QTransform.fromTranslate(snap_tx, snap_ty))
        canvas.mark_dirty(bot_item)
        canvas.end_interaction("Move")
        h.refresh()
        chained_parent = h.scene.get_node(n_top).parent
        assert chained_parent and h.scene.get_node(chained_parent).node_type == STACK
        assert stack_children(h.scene, chained_parent) == [n_top, n_bot]

        # 4e) Resize StackItem width interactively via commit_values (like StackHandles) reflows children in 1 undo step
        w_before = h.attr(st, "width")
        canvas.begin_interaction()
        s_item = h.item(st)
        s_item.set_box_width(680.0)
        canvas.mark_dirty(s_item)
        canvas.end_interaction("Stack width")
        h.refresh()
        assert approx(h.attr(st, "width"), 680.0, 1.0)
        assert approx(h.attr(row_parent, "width"), 680.0 - 64.0, 2.0)  # chrome=="page" has 32px left+right pad
        h.undo()
        assert approx(h.attr(st, "width"), w_before, 1.0)

        # 5) Create print pages & export PDF
        pages = h.run("stacks.create_pages", st, "A4", "portrait", 30.0)
        h.refresh()
        pdf_out = d / "stack_doc.pdf"
        h.run("pages.export_pdf", str(pdf_out), pages)
        assert pdf_out.is_file() and pdf_out.read_bytes().startswith(b"%PDF")
    finally:
        h.close()


def test_drag_into_and_out_of_a_stack_says_what_happens():
    from PySide6.QtCore import QPointF
    from PySide6.QtWidgets import QApplication

    h = make()
    try:
        h.create("annotation_text", "ideas", text="Ideas", text_width=260.0, translate=[-420.0, -200.0])
        h.create("annotation_text", "todo", text="To do", text_width=260.0, translate=[80.0, -60.0])
        h.add_image("lamp", 250.0, 170.0, 150, 100)
        h.add_image("desk", 80.0, 170.0, 150, 100)
        h.select([])
        controller = next(p.__self__ for _o, p in h.app.overlay_painters()
                          if type(getattr(p, "__self__", None)).__name__ == "StackDropController")

        def words() -> str | None:
            name = controller._active_drag_name()
            intent = controller.evaluate_drop(name) if name else None
            return controller.describe_drop(intent)[0] if intent else None

        def toast() -> str:
            return h.view._toast["text"] if h.view._toast else ""

        def at(point: QPointF):
            return h.vp(point.x(), point.y())

        # A press that hasn't moved promises nothing
        todo, ideas = controller._world_rect("todo"), controller._world_rect("ideas")
        h.mouse("press", at(todo.center()))
        assert controller._active_drag_name() is None
        h.mouse("release", at(todo.center()))

        # Its top edge against the other note's bottom edge
        drop = at(todo.center() + QPointF(ideas.center().x() - todo.center().x(), ideas.bottom() + 4.0 - todo.top()))
        h.drag(at(todo.center()), drop, release=False)
        assert words() == "New stack with ideas"
        h.grab()
        h.mouse("release", drop)
        # Before the canvas refreshes, nothing jumps to the middle of the board
        assert h.item("ideas").scenePos().x() == -420.0
        QApplication.processEvents()
        stack = h.parent_of("todo")
        assert stack and h.parent_of("ideas") == stack
        assert toast().startswith("Made a new stack \u00b7 2 items")
        assert controller._flash is not None and controller._flash[0] == stack

        # The selected item's stack is framed, also once the flash is over
        controller.stop_flash()
        assert [(s, text) for s, _r, text, _sel in controller._framed(h.view)] == [(stack, "Stack \u00b7 2 items")]
        h.grab()

        h.run("set_attrs", stack, {"title": "Moods"})
        h.refresh()
        drop = at(controller._world_rect(stack).center())
        h.drag(h.vp(325.0, 220.0), drop, release=False)
        assert words() == "Add to \u201cMoods\u201d"
        h.mouse("release", drop)
        QApplication.processEvents()
        assert h.parent_of("lamp") == stack and toast().startswith("Added to \u201cMoods\u201d \u00b7 3 items")

        h.select([])
        start = at(controller._world_rect("ideas").center())
        h.drag(start, start + h.vp(0.0, 20.0) - h.vp(0.0, 0.0), release=False)
        assert words() == "Move within \u201cMoods\u201d"
        for x in (100.0, 300.0, 500.0):
            h.mouse("move", h.vp(x, -60.0), buttons=Qt.LeftButton)
        assert words() == "Take out of \u201cMoods\u201d"
        h.grab()
        h.mouse("release", h.vp(500.0, -60.0))
        QApplication.processEvents()
        assert h.parent_of("ideas") is None and toast() == "Taken out of the stack"
    finally:
        h.close()


def test_pictures_side_by_side_do_not_stack():
    h = make()
    try:
        h.add_image("left", -300.0, -100.0, 200, 100)
        h.add_image("right", 100.0, 100.0, 200, 100)
        h.select([])
        h.drag(h.vp(200.0, 150.0), h.vp(4.0, -50.0))  # its left edge 4 px from the other's right edge
        h.refresh()
        assert approx(h.attr("right", "translate")[0], -96.0, 1.5)
        assert h.nodes_of(STACK) == []
    finally:
        h.close()


def test_whole_stack_moves_by_its_tab_its_frame_and_once_selected_by_any_item():
    from PySide6.QtWidgets import QApplication

    h = make()
    try:
        h.add_image("a", -300.0, -150.0, 200, 100)
        h.add_image("b", -300.0, 0.0, 200, 100)
        stack = h.run("stacks.wrap", ["a", "b"])
        h.run("stacks.set_attrs", {"width": 300.0}, [stack])
        h.refresh()
        h.select([])
        controller = next(p.__self__ for _o, p in h.app.overlay_painters()
                          if type(getattr(p, "__self__", None)).__name__ == "StackDropController")
        home = list(h.attr(stack, "translate"))
        inside = {n: h.attr(n, "translate") for n in ("a", "b")}

        def moved(dx: float, dy: float) -> bool:
            now = h.attr(stack, "translate")
            return (approx(now[0], home[0] + dx, 1.5) and approx(now[1], home[1] + dy, 1.5)
                    and {n: h.attr(n, "translate") for n in inside} == inside)

        def tab():
            (_s, rect, text, _sel), = controller._framed(h.view)
            return controller._frame_and_tab(h.view, rect, text)[1]

        on_a = h.vp(-150.0, -60.0)
        assert controller._framed(h.view) == []
        h.mouse("move", on_a, buttons=Qt.NoButton)  # pointing at an item shows the tab
        start = tab().center().toPoint()
        h.mouse("move", start, buttons=Qt.NoButton)
        assert h.view.node_item_at(start) is h.item(stack), "still there on the way to it"
        h.drag(start, start + h.vp(60.0, 80.0) - h.vp(0.0, 0.0))
        QApplication.processEvents()
        assert h.sel() == [stack] and moved(60.0, 80.0)
        h.undo()
        assert moved(0.0, 0.0)

        # An item selected: its rotate zone reaches over the tab, which still wins
        h.select(["a"])
        corner = tab().bottomLeft().toPoint()
        corner.setX(corner.x() + 8)
        corner.setY(corner.y() - 4)
        h.drag(corner, corner + h.vp(60.0, 80.0) - h.vp(0.0, 0.0))
        QApplication.processEvents()
        assert moved(60.0, 80.0) and h.attr("a", "rotate") in (None, 0.0)
        h.undo()

        # The stack selected: any item drags it, a click picks the item
        h.select([stack])
        h.drag(on_a, on_a + h.vp(60.0, 80.0) - h.vp(0.0, 0.0))
        QApplication.processEvents()
        assert h.sel() == [stack] and moved(60.0, 80.0)
        h.undo()
        h.select([stack])
        h.click(on_a)
        assert h.sel() == ["a"]

        # The frame line is a handle too
        h.select([])
        h.mouse("move", on_a, buttons=Qt.NoButton)
        line = h.vp(home[0] - 5.0, home[1] + 120.0)
        h.drag(line, line + h.vp(60.0, 80.0) - h.vp(0.0, 0.0))
        QApplication.processEvents()
        assert moved(60.0, 80.0)
    finally:
        h.close()


def test_side_handles_resize_a_stack_without_distorting_its_items():
    from PySide6.QtCore import QPoint
    from PySide6.QtWidgets import QApplication

    for direction in ("horizontal", "vertical"):
        h = make()
        try:
            h.add_image("a", -450.0, -200.0, 200, 100)
            h.add_image("b", -200.0, -200.0, 100, 100)
            stack = h.run("stacks.wrap", ["a", "b"], direction)
            h.refresh()

            def shape(name: str) -> tuple[float, float]:
                r = h.item(name).sceneBoundingRect()
                return r.width(), r.height()

            for handle, dx in (("mr", 90), ("ml", 60), ("mr", -120)):
                h.select([stack])
                before = h.item(stack).sceneBoundingRect()
                at = h.gizmo()["handles_vp"][handle].toPoint()
                h.drag(at, at + QPoint(dx, 0))
                QApplication.processEvents()
                assert h.undo_label() == "Resize stack"
                now = h.item(stack).sceneBoundingRect()
                wanted = before.width() + (dx if handle == "mr" else -dx)
                assert approx(now.width(), wanted, 1.5), (direction, handle)
                still = "left" if handle == "mr" else "right"
                assert approx(getattr(now, still)(), getattr(before, still)(), 1.5)
                assert h.attr(stack, "scale") in (None, [1.0, 1.0])
                for name, aspect in (("a", 2.0), ("b", 1.0)):
                    w, hgt = shape(name)
                    assert approx(w / hgt, aspect, 0.01), (direction, handle, name)
                if direction == "horizontal":  # one row, filling the width
                    assert approx(shape("a")[1], shape("b")[1], 0.5)
                    assert approx(h.item("b").sceneBoundingRect().right(), now.right(), 1.5)

            # A stack stretched by an older version is straightened by Reflow
            h.run("set_attrs", stack, {"scale": [1.3, 1.0]})
            h.run("stacks.reflow", stack)
            assert h.attr(stack, "scale") == [1.0, 1.0]
        finally:
            h.close()


def test_moving_a_collapsed_stack_keeps_its_width():
    h = make()
    try:
        h.add_image("a", -300.0, -100.0, 200, 100)
        stack = h.run("stacks.wrap", ["a"])
        width = h.attr(stack, "width")
        h.run("stacks.collapse", stack, True)
        h.refresh()
        at = h.vp(-280.0, -85.0)
        h.drag(at, at + h.vp(80.0, 120.0) - h.vp(0.0, 0.0))
        h.refresh()
        assert approx(h.attr(stack, "translate")[0], -220.0, 1.5) and h.attr(stack, "width") == width
    finally:
        h.close()
