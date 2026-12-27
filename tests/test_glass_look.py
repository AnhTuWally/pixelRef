"""The Glass Look settings: strength and colours, everywhere at once, remembered, and always readable."""

from __future__ import annotations

from harness import make
from PySide6.QtCore import QObject, QPoint, Signal
from PySide6.QtGui import QColor, QPixmap
from PySide6.QtTest import QTest

from pixelref.ui import glass


def _contrast(one: QColor, other: QColor) -> float:
    high, low = sorted((glass.luminance(one), glass.luminance(other)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def test_names_stay_readable_at_every_strength_and_colour():
    look = glass.Look()
    assert (look.shade, look.veil, look.light) == (118, 0, 1.0), "as it was designed"
    for strength in range(0, 101, 10):
        look.set(strength=strength)
        for name in ("white", "#c0c0c0", "yellow", "black"):
            picture = QPixmap(20, 20)
            picture.fill(QColor(name))
            pane = glass.tinted(picture, look.light).toImage().pixelColor(9, 9)
            assert _contrast(QColor("white"), pane) >= 4.5, (strength, name, pane.name())
    for name in ("white", "black", "yellow", "#000080", "#22e6ff"):
        look.set(edge=name, highlight=name)
        assert _contrast(QColor("white"), look.fill) >= 2.9, name
        assert _contrast(look.edge, QColor(10, 14, 24)) >= 4.0, name


def test_strength_and_colours_are_commands_and_are_remembered():
    h = make()
    try:
        assert h.run("glass_look.info")["preset"] == "Neon"
        assert h.run("glass_look.strength", 140) == 100
        h.run("glass_look.preset", "ember")
        assert glass.look.edge.name() == glass.PRESETS["Ember"][0]
        QTest.qWait(200)
        fill = glass.look.fill
        assert f"rgba({fill.red()}, {fill.green()}, {fill.blue()}, 120)" in h.window.styleSheet()
        assert "@edge" not in h.window.styleSheet() and "@fill" not in h.window.styleSheet()
        # The plugin turned off and on again reads what was saved.
        h.run("glass_look.strength", 30)
        glass.look.set(strength=77, edge="#ffffff")
        h.app.session.plugins.set_enabled("glass_look", False)
        assert glass.look.strength == 50 and glass.look.edge.name() == "#22e6ff", "off: the glass as it came"
        h.app.session.plugins.set_enabled("glass_look", True)
        assert h.run("glass_look.info") == {"strength": 30, "edge": "#ffb454", "highlight": "#f0562b", "preset": "Ember"}
        h.run("glass_look.reset")
        assert h.run("glass_look.info") == {"strength": 50, "edge": "#22e6ff", "highlight": "#ff2e88", "preset": "Neon"}
    finally:
        h.close()


def test_own_colours_are_picked_live_and_cancel_takes_them_back(monkeypatch):
    from pixelref.ui import color_dialog

    h = make()
    try:
        panel = h.app.panels.popup("glass_look", QPoint(60, 60)).widget
        seen = []

        class Dialog(QObject):
            currentColorChanged = Signal(QColor)  # noqa: N815

            def exec(self):
                self.currentColorChanged.emit(QColor("#30ff60"))
                seen.append(glass.look.edge.name())
                return answer

            def currentColor(self):  # noqa: N802
                return QColor("#30ff60")

        monkeypatch.setattr(color_dialog, "create", lambda *_a, **_k: Dialog())
        answer = 0
        panel.edge.click()
        assert seen == ["#30ff60"] and h.run("glass_look.info")["preset"] == "Neon"
        answer = 1
        panel.edge.click()
        info = h.run("glass_look.info")
        assert info["edge"] == "#30ff60" and info["preset"] == ""
        assert not any(swatch.isChecked() for swatch in panel.swatches.values())
        h.run("glass_look.reset")
    finally:
        h.close()


def test_the_popup_shows_changes_at_once():
    h = make()
    try:
        popup = h.app.panels.popup("glass_look", QPoint(60, 60))
        panel = popup.widget
        QTest.qWait(50)
        before = popup.grab().toImage()
        panel.slider.setValue(0)
        assert glass.look.strength == 0 and panel.value.text() == "0%"
        assert popup.grab().toImage() != before
        panel.swatches["Mint"].click()
        assert panel.swatches["Mint"].isChecked() and not panel.swatches["Neon"].isChecked()
        panel.swatches["Mint"].click()
        assert panel.swatches["Mint"].isChecked()
        popup.close()
        assert h.app.session.commands.execute("glass_look.info")["strength"] == 0
        panel.reset.click()
        assert glass.look.strength == 50 and panel.swatches["Neon"].isChecked()
    finally:
        glass.look.set(glass.STRENGTH, *glass.PRESETS["Neon"])
        h.close()
