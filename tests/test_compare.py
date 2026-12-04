"""Tests for the Compare Viewer: A/B wipe, difference, mix, toggle modes and interactions."""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF
from harness import make


def test_compare_viewer_creation_and_attributes():
    h = make()
    try:
        viewer = h.run("compare.create", 100, 200, mode="wipe", wipe_pos=0.6, fit_mode="fit")
        h.refresh()
        assert viewer == "CompareViewer"
        node = h.scene.get_node(viewer)
        assert node.node_type == "compare_viewer"
        assert h.attr(viewer, "translate") == [100.0, 200.0]
        assert h.attr(viewer, "mode") == "wipe"
        assert h.attr(viewer, "wipe_pos") == 0.6
        assert h.attr(viewer, "fit_mode") == "fit"

        # Item exists on canvas
        item = h.item(viewer)
        assert item is not None
        assert item.node_type == "compare_viewer"
    finally:
        h.close()


def test_compare_selected_images_and_links():
    h = make()
    try:
        h.add_image("ImgA", 0, 0)
        h.add_image("ImgB", 300, 0)
        h.refresh()

        h.session.selection.set(["ImgA", "ImgB"])
        viewer = h.run("compare_selected")
        h.refresh()

        assert viewer is not None
        node = h.scene.get_node(viewer)
        node_a = h.scene.get_node("ImgA")
        node_b = h.scene.get_node("ImgB")

        assert node.attrs["input_a"] == node_a.id
        assert node.attrs["input_b"] == node_b.id

        # Viewer should be positioned to the right of both images
        trans = h.attr(viewer, "translate")
        assert trans[0] >= 300

        # Toggle active input
        nxt = h.run("compare.toggle_active", viewer)
        assert nxt == "b"
        assert h.attr(viewer, "active_input") == "b"

        nxt = h.run("compare.toggle_active", viewer)
        assert nxt == "a"
        assert h.attr(viewer, "active_input") == "a"

        # Swap inputs
        h.run("compare.swap_inputs", viewer)
        assert h.attr(viewer, "input_a") == node_b.id
        assert h.attr(viewer, "input_b") == node_a.id
    finally:
        h.close()


def test_compare_viewer_modes_and_geometry():
    h = make()
    try:
        viewer = h.run("compare.create", 0, 0)
        h.refresh()
        item = h.item(viewer)

        # Test wipe geometry calculation
        from pixelref.builtins.compare.ui import calculate_wipe_geometry
        rect = QRectF(0, 0, 800, 600)
        clip_path, p1, p2, center_handle = calculate_wipe_geometry(rect, 0.5, 0.0)

        assert center_handle.x() == 400.0
        assert center_handle.y() == 300.0
        assert clip_path.boundingRect().left() >= 399.0

        # Switch modes
        h.scene.set_attr(viewer, "mode", "difference")
        h.refresh()
        item = h.item(viewer)
        assert item.attrs["mode"] == "difference"

        h.scene.set_attr(viewer, "mode", "mix")
        h.scene.set_attr(viewer, "mix", 0.75)
        h.refresh()
        item = h.item(viewer)
        assert item.attrs["mode"] == "mix"
        assert item.attrs["mix"] == 0.75
    finally:
        h.close()


def test_compare_different_sizes_and_painting():
    from PySide6.QtGui import QPainter, QPixmap

    h = make()
    try:
        # Create two images of different dimensions
        img_a = h.add_image("A", 0, 0)
        img_b = h.add_image("B", 300, 0)
        h.refresh()

        # Connect them to a compare viewer
        viewer = h.run("compare.compare_nodes", "A", "B", mode="wipe", fit_mode="fit")
        h.refresh()
        item = h.item(viewer)

        # Test rendering all modes without error
        pix = QPixmap(500, 500)
        painter = QPainter(pix)

        for mode in ("wipe", "difference", "mix", "toggle"):
            h.scene.set_attr(viewer, "mode", mode)
            h.refresh()
            cur_item = h.item(viewer)
            cur_item.paint_content(painter, None, None)

        # Test all fit modes
        src = QPixmap(800, 400)
        for fit in ("fit", "one_to_one", "fill", "stretch"):
            h.scene.set_attr(viewer, "fit_mode", fit)
            h.refresh()
            cur_item = h.item(viewer)
            cur_item.paint_content(painter, None, None)
            rect_b = cur_item._place_image(cur_item.content_rect(), src, None)
            assert rect_b.isValid()

        painter.end()
    finally:
        h.close()


def test_compare_frame_size_for_different_resolutions():
    from pixelref.builtins.compare import frame_size

    # Fit/fill/stretch: the frame is the larger image; the smaller one is scaled up to it.
    assert frame_size([(400.0, 300.0), (1600.0, 1200.0)], "fit") == (1600.0, 1200.0)
    assert frame_size([(1600.0, 1200.0), (400.0, 300.0)], "fit") == (1600.0, 1200.0)
    # 1:1: both at native pixels, so the frame spans the larger width and height.
    assert frame_size([(1920.0, 1080.0), (1080.0, 1920.0)], "one_to_one") == (1920.0, 1920.0)
    assert frame_size([], "fit") == (512.0, 512.0)


def test_compare_same_aspect_images_fill_the_same_rect():
    from PySide6.QtCore import QRectF
    from PySide6.QtGui import QPixmap

    h = make()
    try:
        h.add_image("A", 0, 0)
        h.add_image("B", 300, 0)
        h.refresh()
        viewer = h.run("compare.compare_nodes", "A", "B", fit_mode="fit")
        h.refresh()
        item = h.item(viewer)
        frame = QRectF(0, 0, 1600, 1200)
        small = item._place_image(frame, QPixmap(400, 300), None)
        big = item._place_image(frame, QPixmap(1600, 1200), None)
        assert small == big == frame
    finally:
        h.close()


def test_compare_wipe_handle_drag():
    h = make()
    try:
        h.add_image("A", 0, 0)
        h.add_image("B", 300, 0)
        h.refresh()

        viewer = h.run("compare.compare_nodes", "A", "B", mode="wipe", wipe_pos=0.5)
        h.refresh()
        item = h.item(viewer)

        st = item.sceneTransform()
        rect = item.content_rect()
        from pixelref.builtins.compare.ui import calculate_wipe_geometry
        _clip, _p1, _p2, center_pt = calculate_wipe_geometry(rect, 0.5, 0.0)
        scene_center = st.map(center_pt)

        vp_start = h.vp(scene_center.x(), scene_center.y())
        vp_end = h.vp(scene_center.x() + 50, scene_center.y())

        h.drag(vp_start, vp_end)
        h.refresh()

        new_pos = h.attr(viewer, "wipe_pos")
        assert new_pos > 0.5, f"Expected wipe_pos > 0.5, got {new_pos}"
    finally:
        h.close()


def test_compare_shift_rotate_and_toggle_hotkeys():
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QKeyEvent

    h = make()
    try:
        h.add_image("A", 0, 0)
        h.add_image("B", 300, 0)
        h.refresh()

        viewer = h.run("compare.compare_nodes", "A", "B", mode="wipe", wipe_pos=0.5, wipe_angle=0.0)
        h.refresh()
        item = h.item(viewer)

        # 1. Test Shift + Drag Rotation
        st = item.sceneTransform()
        rect = item.content_rect()
        from pixelref.builtins.compare.ui import calculate_wipe_geometry
        _clip, _p1, _p2, center_pt = calculate_wipe_geometry(rect, 0.5, 0.0)
        scene_center = st.map(center_pt)

        vp_start = h.vp(scene_center.x(), scene_center.y())
        # Drag upwards with Shift to rotate angle towards ~-90
        vp_end = h.vp(scene_center.x(), scene_center.y() - 100)

        h.drag(vp_start, vp_end, modifiers=Qt.ShiftModifier)
        h.refresh()

        new_angle = h.attr(viewer, "wipe_angle")
        assert new_angle != 0.0, f"Expected non-zero angle after Shift-drag, got {new_angle}"

        # 2. Test Backslash Toggle hotkey
        h.session.selection.set([viewer])
        h.refresh()

        # Press '\' -> should toggle to B
        h.key(Qt.Key_Backslash)
        h.refresh()
        assert h.attr(viewer, "active_input") == "b"

        # Press '\' -> should toggle to A
        h.key(Qt.Key_Backslash)
        h.refresh()
        assert h.attr(viewer, "active_input") == "a"
    finally:
        h.close()


def _centre_pixel(item):
    """Paint the viewer at 1:1 and read the pixel at the middle of its frame."""
    from PySide6.QtGui import QColor, QImage, QPainter

    rect = item.content_rect()
    image = QImage(int(rect.width()), int(rect.height()), QImage.Format_ARGB32)
    image.fill(QColor(0, 0, 0))
    painter = QPainter(image)
    item.paint_content(painter, None, None)
    painter.end()
    return image.pixelColor(int(rect.width() / 2), int(rect.height() / 2))


def _solid_pair(h, color_a, color_b):
    from harness import make_png

    for name, color, x in (("A", color_a, 0), ("B", color_b, 300)):
        path = make_png(f"overlay_{name}_{color[1:]}.png", 200, 100, color)
        h.create("image", name, path=path.as_posix(), translate=[x, 0])
    h.refresh()


def test_overlay_selected_creates_a_linked_overlay_viewer():
    h = make()
    try:
        h.add_image("Base", 0, 0)
        h.add_image("Top", 300, 0)
        h.refresh()

        h.session.selection.set(["Base", "Top"])
        viewer = h.run("compare.overlay_selected")
        h.refresh()

        assert viewer == "OverlayViewer"
        assert h.attr(viewer, "mode") == "overlay"
        assert h.attr(viewer, "blend_mode") == "normal"
        assert h.attr(viewer, "input_a") == h.scene.get_node("Base").id, "the first selected is the base"
        assert h.attr(viewer, "input_b") == h.scene.get_node("Top").id
        viewer_id = h.scene.get_node(viewer).id
        cables = [n for n in h.scene.iter_nodes() if n.node_type == "link" and n.attrs.get("target") == viewer_id]
        assert len(cables) == 2
        assert h.sel() == [viewer]
    finally:
        h.close()


def test_overlay_selected_needs_two_images():
    import pytest
    from pixelref.plugin_api import CommandError

    h = make()
    try:
        h.add_image("Only", 0, 0)
        h.session.selection.set(["Only"])
        with pytest.raises(CommandError):
            h.run("compare.overlay_selected")
    finally:
        h.close()


def test_overlay_blend_modes():
    from pixelref.builtins.compare import BLEND_MODES

    h = make()
    try:
        _solid_pair(h, "#ffffff", "#808080")
        viewer = h.run("compare.compare_nodes", "A", "B", mode="overlay")
        h.refresh()
        seen = {}
        for blend in BLEND_MODES:
            h.scene.set_attr(viewer, "blend_mode", blend)
            h.refresh()
            seen[blend] = _centre_pixel(h.item(viewer)).red()
        assert abs(seen["normal"] - 128) <= 2
        assert abs(seen["multiply"] - 128) <= 2, "white x grey = grey"
        assert abs(seen["darken"] - 128) <= 2
        assert abs(seen["difference"] - 127) <= 2
        assert seen["screen"] == 255 and seen["lighten"] == 255 and seen["add"] == 255
        assert seen["overlay"] == 255, "overlay onto white stays white"
    finally:
        h.close()


def test_overlay_opacity_and_mix_are_true_crossfades():
    h = make()
    try:
        _solid_pair(h, "#ff0000", "#0000ff")
        viewer = h.run("compare.compare_nodes", "A", "B", mode="overlay", b_opacity=0.5)
        h.refresh()
        px = _centre_pixel(h.item(viewer))
        assert abs(px.red() - 128) <= 2 and abs(px.blue() - 128) <= 2 and px.green() == 0

        # Mix at 50% is the same half-and-half blend, with no dark background showing through.
        h.scene.set_attrs(viewer, {"mode": "mix", "mix": 0.5})
        h.refresh()
        px = _centre_pixel(h.item(viewer))
        assert abs(px.red() - 128) <= 2 and abs(px.blue() - 128) <= 2 and px.green() == 0
    finally:
        h.close()


def test_overlay_alt_drag_moves_image_b_in_one_undo_step():
    from PySide6.QtCore import Qt

    h = make()
    try:
        h.add_image("A", 0, 0)
        h.add_image("B", 300, 0)
        h.refresh()
        viewer = h.run("compare.compare_nodes", "A", "B", mode="overlay")
        h.scene.set_attr(viewer, "translate", [0.0, 150.0])  # on screen, below the inputs
        h.refresh()
        item = h.item(viewer)
        translate = h.attr(viewer, "translate")
        centre = item.sceneTransform().map(item.content_rect().center())
        start, end = h.vp(centre.x(), centre.y()), h.vp(centre.x() + 40, centre.y() + 3)

        h.drag(start, end, modifiers=Qt.AltModifier)
        h.refresh()
        dx, dy = h.attr(viewer, "offset_b")
        assert dx > 10 and dy > 0, f"Alt+drag should move B, got {(dx, dy)}"
        assert h.attr(viewer, "translate") == translate, "the viewer itself stays put"

        h.undo()
        h.refresh()
        assert h.attr(viewer, "offset_b") == [0.0, 0.0], "one undo puts B back"

        # Shift keeps the move to one axis.
        h.drag(start, end, modifiers=Qt.AltModifier | Qt.ShiftModifier)
        h.refresh()
        dx, dy = h.attr(viewer, "offset_b")
        assert dx > 10 and dy == 0.0
    finally:
        h.close()
