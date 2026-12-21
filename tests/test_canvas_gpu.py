"""The OpenGL canvas and Qt Quick (Qt WebEngine) agree on a graphics API (ui/canvas/gpu.py)."""

from __future__ import annotations

import os

from harness import APP  # noqa: F401  (Qt set up for tests)

from pixelref.ui.canvas import gpu


def test_qt_quick_is_told_to_use_opengl_unless_the_user_chose(monkeypatch):
    # A web view (the Agent panel's terminal) in a window with the OpenGL canvas: Qt Quick's own
    # default on Windows (Direct3D 11) gets no QRhi there and the canvas turns black for good.
    monkeypatch.delenv("QSG_RHI_BACKEND", raising=False)
    gpu.match_qt_quick()
    assert os.environ["QSG_RHI_BACKEND"] == "opengl"
    monkeypatch.setenv("QSG_RHI_BACKEND", "d3d12")
    gpu.match_qt_quick()
    assert os.environ["QSG_RHI_BACKEND"] == "d3d12", "the user's own choice wins"


def test_the_software_canvas_leaves_qt_quick_alone(monkeypatch):
    monkeypatch.delenv("QSG_RHI_BACKEND", raising=False)
    monkeypatch.setenv("PIXELREF_GL", "0")
    monkeypatch.setattr(gpu, "_available", None)
    assert gpu.gl_available() is False
    assert "QSG_RHI_BACKEND" not in os.environ
    monkeypatch.setattr(gpu, "_available", None)  # the next test probes afresh
