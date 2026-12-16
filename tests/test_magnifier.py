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
