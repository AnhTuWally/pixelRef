"""The drag dead zone: a press must travel a few pixels before it moves or scales anything."""

from __future__ import annotations

from harness import approx, make, raises
from PySide6.QtCore import QPoint, Qt

from pixelref.plugin_api import CommandError
from pixelref.plugin_api.ui import DRAG_THRESHOLD_SETTING, drag_threshold


def test_a_wobble_on_a_corner_handle_does_not_scale():
    h = make()
    try:
        h.add_image("Img", 0, 0, w=100, h=50)
        h.select(["Img"])
        before = h.undo_label()
        br = h.gizmo()["handles_vp"]["br"].toPoint()
        h.drag(br, br + QPoint(3, 2), steps=3)
        assert h.attr("Img", "scale") == [1.0, 1.0], h.attr("Img", "scale")
        assert h.undo_label() == before
    finally:
        h.close()


def test_a_handle_drag_past_the_dead_zone_scales_the_full_distance():
    h = make()
    try:
        h.add_image("Img", 0, 0, w=100, h=50)
        h.select(["Img"])
        br = h.gizmo()["handles_vp"]["br"].toPoint()
        h.drag(br, br + (h.vp(200, 100) - h.vp(100, 50)), steps=10)  # twice the size
        scale = h.attr("Img", "scale")
        assert approx(scale[0], 2.0, 0.05) and approx(scale[1], 2.0, 0.05), scale
        assert h.undo_label() == "Scale"
    finally:
        h.close()


def test_the_threshold_preference():
    h = make()
    try:
        assert h.run("select.set_drag_threshold", 25) == 25
        assert drag_threshold(h.app) == 25
        h.add_image("Img", 0, 0, w=100, h=50)
        h.select(["Img"])
        start = h.vp(50, 25)
        h.drag(start, start + QPoint(15, 0), steps=3)  # past the system's 10 px, inside 25
        assert h.attr("Img", "translate") == [0, 0], h.attr("Img", "translate")
        h.run("select.set_drag_threshold", 0)  # back to the system's drag distance
        assert h.app.settings.value(DRAG_THRESHOLD_SETTING, 0) in (0, "0")
        with raises(CommandError):
            h.run("select.set_drag_threshold", -1)
    finally:
        h.app.settings.setValue(DRAG_THRESHOLD_SETTING, 0)
        h.close()


def test_the_ring_fills_as_you_near_the_edge_and_pops_when_you_cross_it():
    h = make()
    try:
        h.add_image("Img", 0, 0, w=100, h=50)
        h.select(["Img"])
        zone = h.app.tools.active.zone
        start = h.vp(50, 25)
        h.mouse("press", start)
        radius = zone.radius
        h.mouse("move", start + QPoint(int(radius * 0.6), 0), buttons=Qt.LeftButton)
        assert zone.armed and approx(zone.progress, 0.6, 0.1), zone.progress
        h.mouse("move", start + QPoint(int(radius) + 2, 0), buttons=Qt.LeftButton)
        assert not zone.armed and zone._pop_at is not None, "crossing the edge pops the ring"
        h.mouse("release", start + QPoint(int(radius) + 2, 0))
    finally:
        h.close()


def test_a_click_leaves_no_ring_behind():
    h = make()
    try:
        h.add_image("Img", 0, 0, w=100, h=50)
        h.select(["Img"])
        zone = h.app.tools.active.zone
        start = h.vp(50, 25)
        h.drag(start, start + QPoint(4, 0), steps=2)
        assert not zone.armed and zone._pop_at is None
    finally:
        h.close()


def test_resize_handle_uses_a_smaller_threshold_than_moving():
    h = make()
    try:
        h.add_image("Img", 0, 0, w=100, h=50)
        h.select(["Img"])
        # 6 px is inside the 10 px move threshold, so dragging the body does not move it.
        start = h.vp(50, 25)
        h.drag(start, start + QPoint(6, 0), steps=3)
        assert h.attr("Img", "translate") == [0, 0], h.attr("Img", "translate")
        # 6 px is past the 4 px handle threshold, so dragging a corner handle scales it.
        br = h.gizmo()["handles_vp"]["br"].toPoint()
        h.drag(br, br + QPoint(6, 0), steps=3)
        scale = h.attr("Img", "scale")
        assert scale[0] > 1.0 and scale[1] > 1.0, scale
    finally:
        h.close()


def test_line_endpoint_uses_a_smaller_threshold_than_moving():
    h = make()
    try:
        h.set_tool("line")
        h.drag(h.vp(0, 0), h.vp(120, 0), steps=6)
        line = h.sel()[0]
        item = h.item(line)
        p1 = h.gizmo()["handles_vp"]["p1"].toPoint()
        h.drag(p1, p1 + QPoint(6, 0), steps=3)
        end = item.sceneTransform().map(item.endpoint("end"))
        assert approx(end.x(), 126.0, 1.0) and approx(end.y(), 0.0, 1.0), end
    finally:
        h.close()
