"""Magnifier plugin tests: bidirectional Input/Output sizing, copy rules, geometry, live capture & exports."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QTransform
from PySide6.QtWidgets import QApplication

from harness import approx, make, tmp_dir
from pixelref.builtins.magnifier import (
    INPUT_TYPE,
    MIN_INPUT_SIZE,
    OUTPUT_TYPE,
)


def _headless():
    from pixelref.core.session import Session

    return Session().start()


def _make_split_png(path: Path, w: int = 200, h: int = 100) -> Path:
    """Create a sharp half-red (left) / half-blue (right) test PNG."""
    img = QImage(w, h, QImage.Format_RGBA8888)
    p = QPainter(img)
    p.fillRect(0, 0, w // 2, h, QColor(220, 30, 30))
    p.fillRect(w // 2, 0, w - w // 2, h, QColor(30, 60, 225))
    p.end()
    assert img.save(str(path))
    return path


# ---- Headless tests: pair creation, multiplier sync, resize, duplicate & save/open ---------------


def test_magnifier_pair_multiplier_bidirectional_resize_and_undo():
    s = _headless()
    try:
        pair = s.run("magnifier.create", 100.0, 50.0, 100.0, 80.0, 3.0)
        inp, out = pair["input"], pair["output"]
        assert s.scene.get_node(inp).node_type == INPUT_TYPE
        assert s.scene.get_node(out).node_type == OUTPUT_TYPE
        assert s.scene.get_node(out).attrs["input_ref"] == s.scene.get_node(inp).id
        assert s.local_bounds(out) == [0.0, 0.0, 300.0, 240.0]

        # Changing multiplier scales output preserving its center in 1 undo step
        out_tr0 = s.scene.get_node(out).attrs["translate"]
        out_sz0 = s.scene.get_node(out).attrs["size"]
        out_c0 = (out_tr0[0] + out_sz0[0] * 0.5, out_tr0[1] + out_sz0[1] * 0.5)

        s.run("magnifier.set_multiplier", 5.0, [inp])  # works with either partner selected!
        assert s.local_bounds(out) == [0.0, 0.0, 500.0, 400.0]
        out_tr1 = s.scene.get_node(out).attrs["translate"]
        assert approx(out_tr1[0] + 250.0, out_c0[0], 0.5)
        assert approx(out_tr1[1] + 200.0, out_c0[1], 0.5)

        s.run("undo")
        assert s.local_bounds(out) == [0.0, 0.0, 300.0, 240.0]
        assert approx(s.scene.get_node(out).attrs["translate"][0], out_tr0[0], 0.5)

        # Step multiplier presets
        m_up = s.run("magnifier.step_multiplier", 1, [out])
        assert m_up == 4.0 and s.local_bounds(out) == [0.0, 0.0, 400.0, 320.0]
        m_dn = s.run("magnifier.step_multiplier", -1, [out])
        assert m_dn == 3.0 and s.local_bounds(out) == [0.0, 0.0, 300.0, 240.0]

        # Resizing Input scales Output automatically
        s.run("set_attrs", inp, {"size": [60.0, 50.0]})
        assert s.local_bounds(out) == [0.0, 0.0, 180.0, 150.0]

        # Resizing Output inversely scales Input (keeping Input center & clamped at MIN_INPUT_SIZE)
        in_tr0 = s.scene.get_node(inp).attrs["translate"]
        in_c0 = (in_tr0[0] + 30.0, in_tr0[1] + 25.0)
        s.run("set_attrs", out, {"size": [120.0, 90.0]})
        assert s.local_bounds(inp) == [0.0, 0.0, 40.0, 30.0]
        in_tr1 = s.scene.get_node(inp).attrs["translate"]
        assert approx(in_tr1[0] + 20.0, in_c0[0], 0.5)
        assert approx(in_tr1[1] + 15.0, in_c0[1], 0.5)

        # Output shrinks past MIN_INPUT_SIZE * m -> clamps Input to MIN_INPUT_SIZE and Output proportionally
        s.run("set_attrs", out, {"size": [15.0, 15.0]})
        assert s.local_bounds(inp) == [0.0, 0.0, MIN_INPUT_SIZE, MIN_INPUT_SIZE]
        assert s.local_bounds(out) == [0.0, 0.0, MIN_INPUT_SIZE * 3.0, MIN_INPUT_SIZE * 3.0]

        # Bidirectional style sync (shape, border_color, border_width)
        s.run("set_attrs", inp, {"shape": "circle", "border_color": [255, 100, 50], "border_width": 4.0})
        out_a = s.scene.get_node(out).attrs
        assert out_a["shape"] == "circle" and out_a["border_color"] == [255, 100, 50] and out_a["border_width"] == 4.0

        # Partner selection command switches back and forth
        assert s.run("magnifier.select_partner", inp) == [out]
        assert s.run("magnifier.select_partner", out) == [inp]
    finally:
        s.shutdown()


def test_magnifier_duplicate_copy_rules_and_scene_roundtrip():
    d = tmp_dir()
    s = _headless()
    try:
        pair = s.run("magnifier.create", 0.0, 0.0, 80.0, 80.0, 4.0, "circle", "line", "pixel")
        inp, out = pair["input"], pair["output"]

        # Duplicating only the Output brings its Input companion along and rewires input_ref!
        copied = s.run("duplicate", [out], (300.0, 50.0))
        copied_inputs = [n for n in copied if s.scene.get_node(n).node_type == INPUT_TYPE]
        copied_outputs = [n for n in copied if s.scene.get_node(n).node_type == OUTPUT_TYPE]
        assert len(copied_inputs) == 1 and len(copied_outputs) == 1
        cin, cout = copied_inputs[0], copied_outputs[0]
        assert cin != inp and cout != out
        assert s.scene.get_node(cout).attrs["input_ref"] == s.scene.get_node(cin).id
        assert s.scene.get_node(cout).attrs["multiplier"] == 4.0

        # Save / open round-trip preserves links & settings cleanly
        px = d / "mag.pxref"
        s.run("save_scene", str(px))
        s2 = _headless()
        try:
            s2.run("open_scene", str(px))
            assert s2.scene.get_node(cout).attrs["input_ref"] == s2.scene.get_node(cin).id
            assert s2.scene.get_node(cout).attrs["sampling"] == "pixel"
            s2.run("magnifier.set_multiplier", 2.0, [cout])
            assert s2.local_bounds(cout) == [0.0, 0.0, 160.0, 160.0]
        finally:
            s2.shutdown()
    finally:
        s.shutdown()


# ---- Connector geometry math ---------------------------------------------------------------------


def test_connector_geometry_circle_tangents_and_rect_callout():
    from pixelref.builtins.magnifier.ui import circle_tangents, rect_callout_lines

    # Separated circles -> 2 exact external tangent segments touching perimeters cleanly
    segs = circle_tangents(QPointF(0.0, 0.0), 30.0, 30.0, QPointF(200.0, 0.0), 90.0, 90.0)
    assert len(segs) == 2
    for p1, p2 in segs:
        assert approx(p1.x() ** 2 + p1.y() ** 2, 30.0 ** 2, 0.5)
        assert approx((p2.x() - 200.0) ** 2 + p2.y() ** 2, 90.0 ** 2, 0.5)

    # Nested circles -> empty without error
    assert circle_tangents(QPointF(100.0, 100.0), 20.0, 20.0, QPointF(100.0, 100.0), 100.0, 100.0) == []

    # Separated rectangles -> 2 convex hull bridge edges connecting left box to right box
    r1 = [QPointF(0, 0), QPointF(40, 0), QPointF(40, 40), QPointF(0, 40)]
    r2 = [QPointF(100, -20), QPointF(220, -20), QPointF(220, 100), QPointF(100, 100)]
    bridges = rect_callout_lines(r1, r2)
    assert len(bridges) == 2
    # Endpoints lie cleanly on top/bottom edges
    ys = sorted((bridges[0][1].y(), bridges[1][1].y()))
    assert approx(ys[0], -20.0, 0.1) and approx(ys[1], 100.0, 0.1)

    # Overlapping rectangles -> no callout lines
    r_overlap = [QPointF(-50, -50), QPointF(150, -50), QPointF(150, 150), QPointF(-50, 150)]
    assert rect_callout_lines(r1, r_overlap) == []


# ---- Qt UI tests: live pixel capture, slide update, video/scene invalidation, overlap & export ---


def test_magnifier_ui_live_capture_pixel_accuracy_overlap_and_export():
    d = tmp_dir()
    split_png = _make_split_png(d / "split.png", 200, 100)

    h = make()
    try:
        assert h.app.keymap.conflicts() == []
        from pixelref.ui import icons

        assert icons.is_known("magnifier") is True

        # Place split image centered at (0, 0): X in [-100, 0] is RED, X in [0, 100] is BLUE
        img_node = h.session.services.require("images").create_from_path(split_png, 0.0, 0.0, centered=True)
        # Create Magnifier Input strictly inside the RED left half (X: [-70, -30], Y: [-20, 20])
        pair = h.run("magnifier.create", -70.0, -20.0, 40.0, 40.0, 3.0, "rect", "callout", "smooth", [200.0, -60.0], "Detail")
        inp, out = pair["input"], pair["output"]
        h.refresh()

        from pixelref.builtins.magnifier.ui import MagnifierInputItem, MagnifierOutputItem

        in_item = h.item(inp)
        out_item = h.item(out)
        assert isinstance(in_item, MagnifierInputItem)
        assert isinstance(out_item, MagnifierOutputItem)

        # Render ONLY Output item to inspect actual magnified pixels (captured from live scene!)
        cap_red, _ = out_item._render_capture(1.0)
        assert cap_red is not None and not cap_red.isNull()
        c_red = cap_red.pixelColor(cap_red.width() // 2, cap_red.height() // 2)
        assert c_red.red() > 180 and c_red.blue() < 60, f"expected RED capture, got {c_red}"

        # Slide Input over into the BLUE right half (X: [30, 70]) and check live capture updates to BLUE!
        canvas = h.app.canvas
        canvas.begin_interaction()
        in_item.set_local_transform(QTransform.fromTranslate(30.0, -20.0))
        canvas.mark_dirty(in_item)
        canvas.end_interaction("Move")
        canvas.refresh()
        assert h.item(inp) is in_item and h.item(out) is out_item, "live_attrs keep items in place"

        cap_blue, _ = out_item._render_capture(1.0)
        assert cap_blue is not None
        c_blue = cap_blue.pixelColor(cap_blue.width() // 2, cap_blue.height() // 2)
        assert c_blue.blue() > 180 and c_blue.red() < 60, f"expected BLUE capture after move, got {c_blue}"

        # Verify Inspector section builds without errors when Magnifier node is selected
        h.session.selection.set([out])
        QApplication.processEvents()

        # Verify live scene change invalidation (e.g., playing MovieItem/SequenceItem advancing frames)
        rev_before = out_item._capture_dirty_rev
        h.item(img_node).update()
        QApplication.processEvents()
        # Simulate QGraphicsScene.changed overlapping Input bounds
        h.app.canvas.scene.changed.emit([QRectF(30.0, -20.0, 40.0, 40.0)])
        QApplication.processEvents()
        assert out_item._capture_dirty_rev > rev_before

        # Overlapping Output on top of Input renders cleanly without recursion error
        canvas.begin_interaction()
        out_item.set_local_transform(QTransform.fromTranslate(-10.0, -40.0))
        canvas.mark_dirty(out_item)
        canvas.end_interaction("Move")
        canvas.refresh()
        cap_overlap, _ = out_item._render_capture(1.0)
        assert cap_overlap is not None and cap_overlap.pixelColor(cap_overlap.width() - 5, cap_overlap.height() // 2).blue() > 180

        # Toggle circle & pixel grid mode + move Output clear of Input for clean export test
        h.run("magnifier.set_attrs", {"shape": "circle", "sampling": "pixel"}, [out])
        h.run("set_attrs", out, {"translate": [180.0, -60.0]})
        h.refresh()

        png_out = d / "magnifier.png"
        h.run("export.render", str(png_out))
        assert png_out.is_file() and png_out.stat().st_size > 300

        page = h.run("pages.create", -150.0, -100.0, 520.0, 320.0, "Free", "landscape", "Magnifier Page")
        h.refresh()
        pdf_out = d / "magnifier.pdf"
        h.run("pages.export_pdf", str(pdf_out), [page])
        assert pdf_out.is_file() and pdf_out.read_bytes().startswith(b"%PDF")
    finally:
        h.close()


def _view_color_at(h, x: float, y: float, output: str) -> QColor:
    """The color a render of the canvas view (what tiles use) gives at a scene point."""
    view = h.app.view
    view.grab_clean()  # settles pending repaints, which take another path and would fill the cache
    h.item(output)._cache_image = None
    p = view.to_viewport(QPointF(x, y))
    return view.grab_clean().pixelColor(round(p.x()), round(p.y()))


def test_output_painted_by_the_view_shows_the_image_under_the_input():
    """Region lookups made while Qt paints skip items drawn earlier in the pass: the lens stayed empty."""
    png = _make_split_png(tmp_dir() / "split.png", 200, 100)
    h = make()
    try:
        h.session.services.require("images").create_from_path(png, 0.0, 0.0, centered=True)
        pair = h.run("magnifier.create", -70.0, -20.0, 40.0, 40.0, 3.0, "rect", "callout", "smooth", [130.0, -60.0])
        h.refresh()
        for mode in ("smooth", "pixel"):
            h.run("magnifier.set_attrs", {"sampling": mode}, [pair["output"]])
            h.refresh()
            c = _view_color_at(h, 190.0, 0.0, pair["output"])
            assert c.red() > 180 and c.blue() < 60, f"{mode}: expected the red half, got {c.getRgb()}"
    finally:
        h.close()


def test_outputs_overlapping_their_input_settle():
    """Two Outputs over one Input took each other's repaints for changes and refreshed forever."""
    from PySide6.QtTest import QTest

    h = make()
    try:
        pair = h.run("magnifier.create", 0.0, 0.0, 40.0, 40.0, 3.0, "rect", "callout", "smooth", [10.0, 10.0])
        second = h.run("create_node", OUTPUT_TYPE, "Second", translate=[-20.0, -20.0], size=[120.0, 120.0],
                       input_ref=h.session.scene.get_node(pair["input"]).id)
        h.refresh()
        QTest.qWait(50)
        before = [h.item(n)._capture_dirty_rev for n in (pair["output"], second)]
        for _ in range(5):
            h.app.view.grab_clean()
            QTest.qWait(10)
        assert [h.item(n)._capture_dirty_rev for n in (pair["output"], second)] == before
    finally:
        h.close()


def test_connector_bounds_only_change_when_qt_is_told():
    """Bounds changing without prepareGeometryChange() leave a dangling pointer in Qt's item index."""
    from pixelref.builtins.magnifier.ui import _MagnifierConnectorItem

    h = make()
    try:
        pair = h.run("magnifier.create", 1500.0, 900.0, 120.0, 120.0, 3.0)
        h.refresh()
        items = h.app.canvas.items
        conn = next(i for i in h.app.canvas.scene.items() if isinstance(i, _MagnifierConnectorItem))
        filed = conn.boundingRect()
        assert not filed.isNull()
        for partner in pair.values():
            removed = items.pop(partner)  # what a refresh does before anyone is notified
            assert conn.boundingRect() == filed
            items[partner] = removed
    finally:
        h.close()


def test_moving_then_deleting_a_partner_on_a_busy_board_does_not_crash():
    import gc

    from harness import make_png

    small = make_png("magnifier_small.png", 60, 60)
    h = make()
    try:
        images = h.session.services.require("images")
        for i in range(400):  # enough items for Qt to split its index into cells
            images.create_from_path(small, -3000.0 + (i % 28) * 250, -2800.0 + (i // 28) * 240, centered=True)
        pair = h.run("magnifier.create", 1500.0, 900.0, 120.0, 120.0, 3.0)
        h.refresh()
        canvas = h.app.canvas

        def look_everywhere() -> None:
            for x in range(-3000, 4000, 200):
                for y in range(-3000, 4000, 200):
                    canvas.scene.items(QRectF(x, y, 5, 5))

        for partner in ("output", "input"):
            for step in range(3):
                look_everywhere()
                item = h.item(pair[partner])
                canvas.begin_interaction()
                item.set_local_transform(QTransform.fromTranslate(-2500 + step * 1700, -2000 + step * 900))
                canvas.mark_dirty(item)
                canvas.end_interaction("Move")
                canvas.refresh()
            look_everywhere()
            h.session.selection.set([pair[partner]])
            h.run("delete_selected")
            h.refresh()
            gc.collect()
            look_everywhere()
            h.run("undo")
            h.refresh()
            look_everywhere()
            assert h.item(pair["output"]).linked_input_item() is h.item(pair["input"])
    finally:
        h.close()


def test_input_behind_an_image_is_picked_and_moved_by_its_outline():
    h = make()
    try:
        h.add_image("cover", -200.0, -150.0, 400, 300)
        pair = h.run("magnifier.create", -50.0, -50.0, 100.0, 100.0, 3.0, "rect", "callout", "smooth", [400.0, -150.0])
        inp = pair["input"]
        h.run("reorder", [inp], "back")
        h.refresh()
        h.select([])
        edge, inside = h.vp(-50.0, -25.0), h.vp(10.0, 10.0)
        assert h.view.top_item_at(edge) is h.item("cover")
        assert h.view.node_item_at(edge) is h.item(inp)

        # The outline shows through the image on screen, and is not part of the clean render
        assert h.grab() != h.grab(clean=True)

        h.click(edge)
        assert h.sel() == [inp]
        h.click(inside)
        assert h.sel() == ["cover"], "inside the outline the image on top is picked"

        # A drag by the outline moves only the Input, in one undo step
        cover_at = list(h.attr("cover", "translate"))
        h.select([])
        h.drag(edge, h.vp(-10.0, -5.0))
        assert h.sel() == [inp]
        assert approx(h.attr(inp, "translate")[0], -10.0, 1.5) and approx(h.attr(inp, "translate")[1], -30.0, 1.5)
        assert h.attr("cover", "translate") == cover_at
        h.undo()
        assert h.attr(inp, "translate") == [-50.0, -50.0]

        # A move of a multi-selection started on the outline takes everything along
        h.select([inp, "cover"])
        h.drag(edge, h.vp(-10.0, -5.0))
        assert approx(h.attr("cover", "translate")[0], cover_at[0] + 40.0, 1.5)
        h.undo()

        # Locked Inputs, Inputs in the open and drawing tools pick as before
        h.select([])
        h.set_tool("pen")
        assert h.view.node_item_at(edge) is h.item("cover")
        h.set_tool("select")
        h.run("set_attrs", inp, {"locked": 1})
        h.refresh()
        assert h.view.node_item_at(edge) is h.item("cover")
        h.run("set_attrs", inp, {"locked": 0})
        h.run("reorder", [inp], "front")
        h.refresh()
        assert h.view.node_item_at(inside) is h.item(inp)
    finally:
        h.close()


def test_resize_handles_keep_input_and_output_in_sync():
    from PySide6.QtCore import QPoint

    h = make()
    try:
        pair = h.run("magnifier.create", -300.0, -50.0, 100.0, 80.0, 3.0, "rect", "callout", "smooth", [0.0, -120.0])
        inp, out = pair["input"], pair["output"]
        h.refresh()
        start = {n: (h.attr(n, "translate"), h.attr(n, "size")) for n in (inp, out)}

        def grab(name: str, handle: str, dx: int, dy: int, **kwargs) -> None:
            h.select([name])
            at = h.gizmo()["handles_vp"][handle].toPoint()
            h.drag(at, at + QPoint(dx, dy), **kwargs)

        def box(name: str) -> list[float]:
            (x, y), (w, hgt) = h.attr(name, "translate"), h.attr(name, "size")
            return [round(v, 1) for v in (x, y, x + w, y + hgt)]

        # (dragged, handle, dx, dy) -> (Input box, Output box): the partner keeps its center
        for name, handle, dx, dy, want_in, want_out in (
            (inp, "br", 50, 20, [-300, -50, -150, 50], [-75, -150, 375, 150]),
            (out, "tl", -60, -60, [-310, -60, -190, 40], [-60, -180, 300, 120]),
            (inp, "tl", 95, 75, [-216, 14, -200, 30], [126, -24, 174, 24]),  # smallest: the corner stays put
            (out, "tl", 280, 220, [-258, -18, -242, -2], [252, 72, 300, 120]),
        ):
            grab(name, handle, dx, dy)
            assert (box(inp), box(out)) == (want_in, want_out), f"{name} {handle}"
            assert h.attr(name, "scale") == [1.0, 1.0] and h.attr(out, "multiplier") == 3.0
            assert h.undo_label() == "Resize magnifier"
            h.undo()
            assert {n: (h.attr(n, "translate"), h.attr(n, "size")) for n in (inp, out)} == start

        # Esc in the middle of the drag puts both back and leaves nothing to undo
        label = h.undo_label()
        grab(inp, "br", 50, 50, release=False)
        assert h.item(out).content_rect().width() > 400.0, "the partner follows live"
        h.key(Qt.Key_Escape)
        h.mouse("release", h.vp(0.0, 300.0))
        h.refresh()
        assert {n: (h.attr(n, "translate"), h.attr(n, "size")) for n in (inp, out)} == start
        assert h.item(inp).content_rect().width() == 100.0 and h.item(out).content_rect().width() == 300.0
        assert h.undo_label() == label
    finally:
        h.close()


def test_dragging_never_puts_a_magnifier_in_a_stack():
    def board(h):
        pair = h.run("magnifier.create", -60.0, 180.0, 100.0, 100.0, 2.0, "rect", "callout", "smooth", [200.0, 150.0])
        h.refresh()
        return pair["input"], pair["output"]

    h = make()
    try:  # the Input onto a picture that is in a stack
        h.add_image("a", -300.0, -200.0, 200, 150)
        h.add_image("b", -300.0, -40.0, 200, 150)
        stack = h.run("stacks.wrap", ["a", "b"])
        inp, _out = board(h)
        order = h.scene.children_of(stack)
        h.drag(h.vp(-10.0, 230.0), h.vp(-200.0, 30.0))
        assert approx(h.attr(inp, "translate")[0], -250.0, 2.0)
        assert h.parent_of(inp) is None and h.scene.children_of(stack) == order
    finally:
        h.close()

    h = make()
    try:  # flush beside a loose picture, whichever of the two is dragged
        h.add_image("loose", 0.0, -200.0, 100, 100)
        _inp, out = board(h)
        h.drag(h.vp(300.0, 250.0), h.vp(205.0, -150.0))
        assert approx(h.attr(out, "translate")[0], 105.0, 2.0)
        assert h.nodes_of("doc_stack") == []
        h.run("set_attrs", out, {"translate": [200.0, 150.0]})
        h.refresh()
        h.drag(h.vp(50.0, -150.0), h.vp(145.0, 250.0))
        assert approx(h.attr("loose", "translate")[0], 95.0, 2.0)
        assert h.nodes_of("doc_stack") == []
    finally:
        h.close()
