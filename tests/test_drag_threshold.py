"""The drag dead zone: a press must travel a few pixels before it moves or scales anything."""

from __future__ import annotations

import pytest
from harness import approx, make
from PySide6.QtCore import QPoint, Qt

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
        with pytest.raises(Exception):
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
