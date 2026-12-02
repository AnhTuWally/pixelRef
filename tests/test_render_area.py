"""Render areas: frames with a pixel resolution that hold images and export them as one image."""

from __future__ import annotations

from PySide6.QtGui import QColor, QImage

from harness import TMP, approx, make, make_png

from pixelref.builtins.render_area.ui import render_area_image

BACKGROUND = 0xFF181818  # the default background, opaque


def checker_png(name: str, size: int, cell: int) -> str:
    """A black / white checkerboard: fine detail that a downscaled level would blur to grey."""
    image = QImage(size, size, QImage.Format_RGB32)
    for y in range(size):
        for x in range(size):
            white = ((x // cell) + (y // cell)) % 2 == 0
            image.setPixel(x, y, 0xFFFFFFFF if white else 0xFF000000)
    path = TMP / name
    image.save(str(path))
    return path.as_posix()


def render(h, area):
    return render_area_image(h.app.canvas, h.item(area))


def test_create_at_one_to_one_holds_what_lies_inside_and_carries_it():
    h = make()
    try:
        inside = h.add_image("inside", 20, 20, 100, 50)
        outside = h.add_image("outside", 900, 900, 100, 50)
        area = h.run("render_area.create", 0, 0, None, None, 400, 200, title="Sheet")
        h.refresh()
        assert h.type_of(area) == "render_area" and h.attr(area, "size") == [400.0, 200.0]
        assert h.parent_of(inside) == area and h.parent_of(outside) is None
        assert h.sel() == [area]
        before = h.corners(inside)
        h.run("set_attr", f"{area}.translate", [100.0, 50.0])
        h.refresh()
        assert h.corners(inside) != before, "moving the area carries what it holds"
        h.undo()
        h.undo()
        assert not h.has(area) and h.parent_of(inside) is None, "creating it is one undo step"
    finally:
        h.close()


def test_a_drawn_area_takes_its_resolutions_shape_and_set_resolution_refits_it():
    h = make()
    try:
        area = h.run("render_area.create", 0, 0, 300, 50, 1920, 1080)
        w, height = h.attr(area, "size")
        assert approx(w / height, 1920 / 1080, 1e-3) and w >= 300.0, "a drawn box grows to the shape"
        h.run("render_area.set_resolution", [area], 1000, 1000)
        assert h.attr(area, "size") == [w, w], "the width stays, the height follows the new shape"
        h.run("render_area.set_resolution", [area], preset="HD 1920 × 1080")
        assert [h.attr(area, "px_width"), h.attr(area, "px_height")] == [1920, 1080]
        # Any edit of the resolution (Attribute Editor, scripts) keeps the frame in shape.
        h.run("set_attr", f"{area}.px_height", 960)
        pw, ph = h.attr(area, "size")
        assert approx(pw / ph, 2.0, 1e-3)
        h.undo()
        assert h.attr(area, "px_height") == 1080 and approx(h.attr(area, "size")[1], w * 1080 / 1920, 1e-2), \
            "the re-fit is part of the edit's undo step"
    finally:
        h.close()


def test_wrap_puts_an_area_around_the_selection():
    h = make()
    try:
        a = h.add_image("a", 0, 0, 100, 100)
        b = h.add_image("b", 300, 0, 100, 100)
        h.select([a, b])
        area = h.run("render_area.wrap", None, 2048, 2048)
        h.refresh()
        assert h.parent_of(a) == area and h.parent_of(b) == area
        w, height = h.attr(area, "size")
        assert approx(w, height) and w >= 400.0
    finally:
        h.close()


def test_render_is_exactly_the_resolution_and_shows_only_the_contents():
    h = make()
    try:
        area = h.run("render_area.create", 0, 0, None, None, 400, 200)
        red = h.add_image("red", 0, 0, 200, 200)  # the left half
        h.run("backdrops.settle", [red])
        # Overlapping the area but on the board, not in it (only commands and gestures settle).
        stranger = h.create("image", "stranger", path=make_png("ra_blue.png", 200, 200, "#2050c0").as_posix(),
                            translate=[500.0, 100.0])
        assert h.parent_of(red) == area and h.parent_of(stranger) is None
        h.run("set_attr", f"{area}.size", [800.0, 400.0])  # bigger on the board: same pixels out
        h.run("set_attr", f"{red}.scale", [2.0, 2.0])
        h.refresh()
        image = render(h, area)
        assert (image.width(), image.height()) == (400, 200)
        assert image.pixel(50, 100) == 0xFFC04040, hex(image.pixel(50, 100))
        assert image.pixel(300, 100) == BACKGROUND, "the stranger on the board is not rendered"
        assert image.pixel(399, 0) == BACKGROUND, "no frame or title tab in the render"
    finally:
        h.close()


def test_transparent_background_and_jpeg_export():
    h = make()
    try:
        area = h.run("render_area.create", 0, 0, None, None, 300, 100, transparent=True,
                     background=[255, 255, 255])
        h.refresh()
        assert QColor.fromRgba(render(h, area).pixel(150, 50)).alpha() == 0
        png, jpg = TMP / "ra_out.png", TMP / "ra_out.jpg"
        assert h.run("render_area.export_to", area, str(png)) == [300, 100]
        assert h.run("render_area.export_to", area, str(jpg)) == [300, 100]
        assert QImage(str(png)).size().width() == 300
        flat = QImage(str(jpg))
        assert (flat.width(), flat.height()) == (300, 100)
        assert QColor(flat.pixel(150, 50)).lightness() > 240, "JPEG gets the background colour"
    finally:
        h.close()


def test_export_folder_names_files_by_title():
    h = make()
    try:
        a = h.run("render_area.create", 0, 0, None, None, 64, 64, title="Hero/v2")
        b = h.run("render_area.create", 200, 0, None, None, 64, 64, title="Hero/v2")
        folder = TMP / "ra_folder"
        written = h.run("render_area.export_folder", str(folder), [a, b])
        assert [p.rsplit("/", 1)[-1] for p in (s.replace("\\", "/") for s in written)] == ["Hero_v2.png",
                                                                                         "Hero_v2 2.png"]
        assert all(QImage(p).width() == 64 for p in written)
    finally:
        h.close()


def test_a_large_render_uses_the_source_pixels():
    h = make()
    try:
        path = checker_png("ra_checker.png", 1024, 2)
        pic = h.create("image", "checker", path=path, translate=[0.0, 0.0], scale=[0.125, 0.125])
        area = h.run("render_area.create", 0, 0, None, None, 1024, 1024)
        h.run("set_attr", f"{area}.size", [128.0, 128.0])  # tiny on the board
        h.refresh()
        assert h.parent_of(pic) == area
        image = render(h, area)
        values = {QColor(image.pixel(x, 500)).lightness() for x in range(500, 520)}
        assert min(values) < 40 and max(values) > 215, f"the checkerboard stays sharp: {sorted(values)}"
    finally:
        h.close()


def test_save_and_load_keep_the_area_and_what_it_holds():
    h = make()
    try:
        pic = h.add_image("pic", 10, 10, 50, 50)
        area = h.run("render_area.create", 0, 0, None, None, 640, 480, title="Review", transparent=True)
        path = TMP / "ra_round.pxref"
        assert h.save_to(path)
        h.open(path)
        assert h.type_of(area) == "render_area" and h.parent_of(pic) == area
        assert [h.attr(area, "px_width"), h.attr(area, "px_height")] == [640, 480]
        assert h.attr(area, "title") == "Review" and h.attr(area, "transparent") is True
    finally:
        h.close()


def test_image_export_leaves_out_the_frame_and_menus_follow_the_selection():
    h = make()
    try:
        area = h.run("render_area.create", 0, 0, None, None, 400, 200)
        pic = h.add_image("pic", 0, 0, 100, 100)
        h.run("backdrops.settle", [pic])
        h.refresh()
        out = TMP / "ra_generic.png"
        assert h.run("export.render", str(out), [area, pic], embed_scene=False) == [100, 100], \
            "the generic image export frames the contents, not the area"
        h.select([area])
        assert h.session.context.get("render_area.selected")
        h.select([pic])
        assert not h.session.context.get("render_area.selected")
    finally:
        h.close()


def test_resize_points_keep_the_shape_and_leave_contents_in_place():
    h = make()
    try:
        area = h.run("render_area.create", 100, 100, None, None, 400, 200)
        pic = h.add_image("pic", 150, 150, 50, 50)
        h.run("backdrops.settle", [pic])
        h.refresh()
        h.select([area])
        before = h.corners(pic)
        br = h.gizmo()["handles_vp"]["br"].toPoint()
        h.drag(br, br + h.vp(-100, 0) - h.vp(0, 0))
        h.refresh()
        w, height = h.attr(area, "size")
        assert 300.0 < w < 400.0 and approx(w / height, 2.0, 1e-3), h.attrs(area)
        assert h.attr(area, "scale") == [1.0, 1.0]
        tl = h.gizmo()["handles_vp"]["tl"].toPoint()
        h.drag(tl, tl + h.vp(20, 10) - h.vp(0, 0))
        h.refresh()
        assert h.corners(pic) == before, "contents stay where they were"
        assert approx(h.attr(area, "size")[0] / h.attr(area, "size")[1], 2.0, 1e-3)
        assert h.parent_of(pic) == area
        assert h.undo_label() == "Resize render area"
    finally:
        h.close()


def test_the_action_wraps_the_selection_or_starts_the_tool():
    h = make()
    try:
        pic = h.add_image("pic", 100, 100, 100, 100)
        h.select([pic])
        h.app.run_command("render_area.make")
        h.refresh()
        area = h.parent_of(pic)
        assert area and h.type_of(area) == "render_area"
        h.undo()
        h.select([])
        h.app.run_command("render_area.make")
        assert h.tool() == "render_area"
        h.drag(h.vp(50, 50), h.vp(400, 120))
        h.refresh()
        made = h.nodes_of("render_area")
        assert len(made) == 1 and h.parent_of(pic) == made[0]
        w, height = h.attr(made[0], "size")
        assert approx(w / height, 1920 / 1080, 1e-3)
    finally:
        h.close()


def test_horizontal_and_vertical_swap_the_resolution_about_the_centre():
    h = make()
    try:
        area = h.run("render_area.create", 0, 0, None, None, 400, 200)
        pic = h.add_image("pic", 150, 50, 100, 100)
        h.run("backdrops.settle", [pic])
        h.refresh()
        before = h.corners(pic)
        assert h.run("render_area.set_orientation", [area], "vertical") == [area]
        h.refresh()
        assert [h.attr(area, "px_width"), h.attr(area, "px_height")] == [200, 400]
        assert h.attr(area, "size") == [200.0, 400.0] and h.attr(area, "translate") == [100.0, -100.0]
        assert h.corners(pic) == before and h.parent_of(pic) == area, "contents stay put and stay in"
        image = render(h, area)
        assert (image.width(), image.height()) == (200, 400)
        assert h.run("render_area.set_orientation", [area], "vertical") == [], "already vertical"
        # A preset keeps the orientation; no argument flips it.
        h.run("render_area.set_resolution", [area], preset="HD 1920 × 1080")
        assert [h.attr(area, "px_width"), h.attr(area, "px_height")] == [1080, 1920]
        h.run("render_area.set_orientation", [area])
        assert [h.attr(area, "px_width"), h.attr(area, "px_height")] == [1920, 1080]
        h.undo()
        assert [h.attr(area, "px_width"), h.attr(area, "px_height")] == [1080, 1920], "turning is one undo step"
        # The tool's orientation option makes new areas tall.
        tool = h.app.tools.tools["render_area"]
        tool.options.set("orientation", "vertical")
        assert tool.resolution() == (1080, 1920)
    finally:
        h.close()


def area_buttons(h):
    from pixelref.builtins.render_area.preview import AreaButtons

    return next(handler for _p, _s, handler in h.app.input._handlers if isinstance(handler, AreaButtons))


def test_preview_shows_the_render_at_actual_size_and_follows_the_board():
    from pixelref.builtins.render_area.preview import RenderPreview

    h = make()
    try:
        area = h.run("render_area.create", 0, 0, 200, 100, 640, 320)
        h.run("render_area.preview", area)
        from PySide6.QtWidgets import QApplication

        window = next(w for w in QApplication.topLevelWidgets() if isinstance(w, RenderPreview))
        assert window.isVisible() and not window.fit
        assert (window.image.width(), window.image.height()) == (640, 320)
        assert window.label.pixmap().width() == 640, "100%: one render pixel per (physical) screen pixel"
        assert "640 × 320" in window.info.text() and "100%" in window.info.text()
        window.set_fit(True)
        assert window.label.pixmap().width() <= window.area.viewport().width() * window.devicePixelRatioF()
        # It re-renders when the board changes.
        h.run("set_attrs", area, {"px_width": 320, "px_height": 160})
        window.refresh()
        assert window.image.width() == 320
        # It closes when its area goes away.
        h.run("delete", [area])
        window.refresh()
        assert not window.isVisible()
    finally:
        h.close()


def test_view_at_100_percent_shows_one_render_pixel_per_screen_pixel():
    h = make()
    try:
        area = h.run("render_area.create", 0, 0, 400, 225, 1920, 1080)
        h.refresh()
        zoom = h.run("render_area.view_actual_size", area)
        assert approx(zoom * h.view.devicePixelRatioF(), 1920 / 400, 1e-3)
        centre = h.view.center()
        assert approx(centre.x(), 200.0, 0.5) and approx(centre.y(), 112.5, 0.5)
    finally:
        h.close()


def test_buttons_on_the_board_preview_zoom_and_export():
    from PySide6.QtWidgets import QApplication

    h = make()
    try:
        area = h.run("render_area.create", 0, 0, 600, 300, 1200, 600)
        h.refresh()
        h.view.fit_rect(h.item(area).scene_content_rect(), 80.0)
        QApplication.processEvents()
        handler = area_buttons(h)
        rects = {key: rect for rect, name, key in handler.buttons(h.view) if name == area}
        assert set(rects) == {"preview", "actual", "export"}
        called = []
        handler.actions["export"] = lambda name: called.append(name)  # instead of the file dialog
        h.click(rects["export"].center().toPoint())
        QApplication.processEvents()
        assert called == [area]
        h.click(rects["actual"].center().toPoint())
        QApplication.processEvents()
        assert approx(h.view.zoom_level() * h.view.devicePixelRatioF(), 2.0, 1e-3)
        # Zoomed far out, an area too small on screen gets no buttons (they'd hide its tab).
        h.view.set_zoom(0.05)
        QApplication.processEvents()
        assert not [r for r, name, _k in handler.buttons(h.view) if name == area]
    finally:
        h.close()
