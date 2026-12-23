"""The Scopes panel: a mode bar, the options of the mode shown, the scope itself and a status line.

The panel is given :class:`Samples` (the selected images' pixels) and computes only the
scope it shows; switching modes recomputes from the same samples without reading the
images again.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPainterPath, QPen, QPolygonF
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QStackedWidget,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from pixelref.plugin_api.ui import theme, widgets

from . import analysis as an
from .lazy_numpy import np

MODES = (("histogram", "Histogram"), ("waveform", "Waveform"), ("vector", "Vector"), ("hue", "Hue"),
         ("chromaticity", "CIE xy"))
HISTOGRAM_STYLES = (("overlay", "RGB Overlay"), ("parade", "RGB Parade"), ("luma", "Luma"))
WAVEFORM_STYLES = (("luma", "Luma"), ("parade", "RGB Parade"))
ZOOMS = (("1", "1×"), ("2", "2× (low saturation)"))
# CIE xy: what is plotted. "stored": the colours an HDR image / sequence frame or a video frame really
# holds, in its own colour space (others: what is shown); "shown": the pixels on screen, as sRGB.
XY_SOURCES = (("stored", "Stored"), ("shown", "As shown"))
HUE_SAMPLE_LIMIT = 65536  # colours the hue and palette statistics look at

BG = QColor("#0e1116")
GRID = QColor(255, 255, 255, 34)
GRID_TEXT = QColor(255, 255, 255, 110)
CHANNEL_COLOURS = {"r": QColor(235, 70, 70), "g": QColor(70, 215, 90), "b": QColor(80, 140, 255),
                   "luma": QColor(220, 225, 232)}
CHANNEL_TINTS = {"r": (1.0, 0.32, 0.32), "g": (0.35, 1.0, 0.45), "b": (0.4, 0.6, 1.0), "luma": (0.85, 1.0, 0.88)}
# Vectorscope targets: 75 % colour bars, as on a broadcast scope.
TARGETS = (("R", (0.75, 0.0, 0.0)), ("Mg", (0.75, 0.0, 0.75)), ("B", (0.0, 0.0, 0.75)),
           ("Cy", (0.0, 0.75, 0.75)), ("G", (0.0, 0.75, 0.0)), ("Yl", (0.75, 0.75, 0.0)))


@dataclass
class Samples:
    """What the scopes look at: each selected image's pixels and the active one's."""

    images: list[np.ndarray] = field(default_factory=list)  # H×W×4 uint8 each
    names: list[str] = field(default_factory=list)
    active: int = 0  # index of the active image (the waveform shows that one)
    coefs: tuple[float, float, float] = an.REC709
    # Each image's stored colours, for the chromaticity diagram: a function giving them as N×3 CIE XYZ
    # (unclipped; None when there are none to give) or None. Called only when the diagram plots stored
    # colours, so other scopes and playback don't pay for them (see ``source.PixelSource.stored``).
    xyz: list[Any] = field(default_factory=list)

    @property
    def empty(self) -> bool:
        return not self.images


def to_qimage(rgba: np.ndarray) -> QImage:
    """An RGBA8 numpy array as a QImage that owns a copy of the pixels."""
    rgba = np.ascontiguousarray(rgba)
    height, width = rgba.shape[:2]
    return QImage(rgba.data, width, height, width * 4, QImage.Format_RGBA8888).copy()


_FIELD: list[QImage] = []


def _field_image() -> QImage:
    """The xy plane's colours, the chromaticity diagram's backdrop (made once)."""
    if not _FIELD:
        _FIELD.append(to_qimage(an.xy_field(brightness=0.22)))
    return _FIELD[0]


def compute(mode: str, samples: Samples, options: dict[str, str]) -> dict[str, Any]:
    """The data one scope draws (see ``ScopeView``)."""
    if samples.empty:
        return {}
    if mode == "waveform":
        rgb, mask = an.image_rgb(samples.images[samples.active])
        parade = options.get("waveform") == "parade"
        counts = an.waveform(rgb, mask, samples.coefs, columns=min(512, mask.shape[1]), rows=256, parade=parade)
        names = ("r", "g", "b") if parade else ("luma",)
        pictures = [np.flipud(an.density_rgba(counts[i], CHANNEL_TINTS[n])) for i, n in enumerate(names)]
        return {"pictures": [to_qimage(p) for p in pictures]}
    rgb = np.concatenate([an.pixels(image) for image in samples.images])
    if len(rgb) == 0:
        return {}
    if mode == "histogram":
        return {"hist": an.histogram(rgb, samples.coefs), "count": len(rgb)}
    if mode == "vector":
        zoom = float(options.get("zoom", "1") or 1)
        counts, colour = an.vectorscope(rgb, size=256, zoom=zoom)
        return {"picture": to_qimage(an.density_rgba(counts, an.vivid(colour))), "zoom": zoom}
    if mode == "chromaticity":
        counts, colour, stored = chromaticity(samples, options.get("xy_source", "stored") != "shown")
        # Paler than the backdrop's own colours, and never faint, so they stand out on it.
        tint = an.vivid(colour) * 0.45 + 0.55
        return {"picture": to_qimage(an.density_rgba(counts, tint, floor=0.55)), "plotted": int(counts.sum()),
                "count": len(rgb), "stored": stored}
    if mode == "hue":
        few = an.subsample(rgb, HUE_SAMPLE_LIMIT)
        return {"hue": an.hue_histogram(few, bins=180), "palette": an.palette(few, count=8),
                "tones": an.tone_split(few, samples.coefs)}
    return {}


def chromaticity(samples: Samples, use_stored: bool = True) -> tuple[np.ndarray, np.ndarray, int]:
    """The xy diagram's (counts, colour, how many images plotted stored colours) of every sampled
    image: its stored colours (``xyz``) when ``use_stored`` and it has some, else its display pixels
    taken as sRGB."""
    stored = list(samples.xyz) + [None] * (len(samples.images) - len(samples.xyz))
    found = []
    used = 0
    for image, xyz in zip(samples.images, stored):
        if callable(xyz):
            xyz = xyz() if use_stored else None
        elif not use_stored:
            xyz = None
        if xyz is None:
            rgb = an.pixels(image)
            found.append((an.srgb_to_xyz(rgb), rgb))
        else:
            used += 1
            found.append((np.asarray(xyz, dtype=np.float64), an.xyz_colours(xyz)))
    xyz = np.concatenate([f[0] for f in found]) if found else np.zeros((0, 3))
    colours = np.concatenate([f[1] for f in found]) if found else np.zeros((0, 3))
    return (*an.chromaticity(colours, width=256, xyz=xyz), used)


class ScopePainter:
    """Draws one scope from the data ``compute`` made, into any rectangle with any painter:
    the panel's view and the scope node on the canvas both use it."""

    def __init__(self) -> None:
        self.mode = "histogram"
        self.options: dict[str, str] = {}
        self.data: dict[str, Any] = {}
        self.message = ""
        self._swatches: list[tuple[QRectF, str, float]] = []  # hue mode: (rect, hex, share)

    def set(self, mode: str, options: dict[str, str], data: dict[str, Any], message: str = "") -> None:
        self.mode, self.options, self.data, self.message = mode, dict(options), data, message

    def paint(self, painter: QPainter, rect: QRectF, font_scale: float = 0.8) -> None:
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
        painter.fillRect(rect, BG)
        self._swatches = []
        area = QRectF(rect).adjusted(6, 6, -6, -6)
        small = QFont(painter.font())
        small.setPointSizeF(max(6.5, small.pointSizeF() * font_scale))
        painter.setFont(small)
        if not self.data:
            painter.setPen(theme.MUTED)
            painter.drawText(area, Qt.AlignCenter | Qt.TextWordWrap, self.message or "Select an image")
        else:
            {"histogram": self._paint_histogram, "waveform": self._paint_waveform,
             "vector": self._paint_vector, "hue": self._paint_hue,
             "chromaticity": self._paint_chromaticity}[self.mode](painter, area)
        painter.restore()

    @staticmethod
    def _levels_grid(painter: QPainter, plot: QRectF, vertical: bool) -> None:
        """Lines at 0, 25, 50, 75 and 100 %: across for levels (waveform), down for the histogram."""
        painter.setPen(QPen(GRID, 1))
        for step in range(5):
            if vertical:
                x = plot.left() + plot.width() * step / 4
                painter.drawLine(QPointF(x, plot.top()), QPointF(x, plot.bottom()))
            else:
                y = plot.bottom() - plot.height() * step / 4
                painter.drawLine(QPointF(plot.left(), y), QPointF(plot.right(), y))

    def _paint_histogram(self, painter: QPainter, area: QRectF) -> None:
        hist = self.data["hist"]
        style = self.options.get("histogram", "overlay")
        channels = ("luma",) if style == "luma" else ("r", "g", "b")
        # Scale to the 99th percentile of the levels in use, leaving out the two ends: a flat
        # background (one tall spike) or clipped blacks and whites would flatten everything
        # else. Taller levels are cut at the top; clipping shows as a mark on the edge.
        inner = np.concatenate([hist[c][1:-1] for c in channels]).astype(np.float64)
        used = inner[inner > 0]
        peak = float(np.percentile(used, 99)) if used.size else max(float(hist[c].max()) for c in channels)
        peak = max(peak, 1.0)
        panes = [area] if style != "parade" else [
            QRectF(area.left() + i * (area.width() + 6) / 3, area.top(), (area.width() - 12) / 3, area.height())
            for i in range(3)]
        for index, channel in enumerate(channels):
            plot = panes[index if style == "parade" else 0]
            if style != "parade" and index == 0 or style == "parade":
                self._levels_grid(painter, plot, vertical=True)
            counts = hist[channel].astype(np.float64)
            heights = np.minimum(counts / (peak * 1.05), 1.0)
            path = QPainterPath(QPointF(plot.left(), plot.bottom()))
            bins = len(heights)
            for i, h in enumerate(heights):
                x0 = plot.left() + plot.width() * i / bins
                x1 = plot.left() + plot.width() * (i + 1) / bins
                y = plot.bottom() - plot.height() * float(h)
                path.lineTo(x0, y)
                path.lineTo(x1, y)
            path.lineTo(plot.right(), plot.bottom())
            path.closeSubpath()
            colour = QColor(CHANNEL_COLOURS[channel])
            painter.save()
            if style == "overlay":
                painter.setCompositionMode(QPainter.CompositionMode_Plus)  # overlaps add up to white
                colour.setAlpha(150)
            else:
                colour.setAlpha(170)
            painter.setPen(Qt.NoPen)
            painter.setBrush(colour)
            painter.drawPath(path)
            painter.restore()
            total = float(counts.sum()) or 1.0
            for end, x in ((0, plot.left()), (bins - 1, plot.right())):
                share = counts[end] / total
                if share >= 0.005:  # clipped: a bar on the edge, taller the more clipped
                    painter.setPen(QPen(CHANNEL_COLOURS[channel], 2))
                    height = plot.height() * min(1.0, 0.15 + share * 2)
                    painter.drawLine(QPointF(x, plot.bottom()), QPointF(x, plot.bottom() - height))

    def _paint_waveform(self, painter: QPainter, area: QRectF) -> None:
        pictures = self.data["pictures"]
        label_w = 22
        plot_area = QRectF(area.left() + label_w, area.top() + 4, area.width() - label_w, area.height() - 8)
        gap = 6
        width = (plot_area.width() - gap * (len(pictures) - 1)) / len(pictures)
        for index, picture in enumerate(pictures):
            plot = QRectF(plot_area.left() + index * (width + gap), plot_area.top(), width, plot_area.height())
            self._levels_grid(painter, plot, vertical=False)
            painter.drawImage(plot, picture)
        painter.setPen(GRID_TEXT)
        for step in range(5):
            y = plot_area.bottom() - plot_area.height() * step / 4
            painter.drawText(QRectF(area.left(), y - 7, label_w - 4, 14), Qt.AlignRight | Qt.AlignVCenter,
                             str(step * 25))

    def _paint_vector(self, painter: QPainter, area: QRectF) -> None:
        zoom = float(self.data.get("zoom", 1.0))
        side = min(area.width(), area.height())
        plot = QRectF(area.center().x() - side / 2, area.center().y() - side / 2, side, side)
        centre = plot.center()
        radius = side / 2
        painter.save()
        clip = QPainterPath()
        clip.addEllipse(plot)
        painter.setClipPath(clip)
        painter.fillRect(plot, QColor("#07090c"))
        painter.drawImage(plot, self.data["picture"])
        painter.restore()
        painter.setPen(QPen(GRID, 1))
        painter.setBrush(Qt.NoBrush)
        painter.drawEllipse(plot)
        painter.drawEllipse(centre, radius * 0.5, radius * 0.5)
        painter.drawLine(QPointF(plot.left(), centre.y()), QPointF(plot.right(), centre.y()))
        painter.drawLine(QPointF(centre.x(), plot.top()), QPointF(centre.x(), plot.bottom()))
        if self.options.get("skin", "1") == "1":
            angle = math.radians(an.SKIN_TONE_DEG)
            painter.setPen(QPen(QColor(255, 196, 150, 150), 1, Qt.DashLine))
            painter.drawLine(centre, QPointF(centre.x() + math.cos(angle) * radius,
                                             centre.y() - math.sin(angle) * radius))
        box = max(6.0, side * 0.035)
        for label, rgb in TARGETS:
            fx, fy = an.vectorscope_point(rgb, zoom)
            point = QPointF(plot.left() + fx * side, plot.top() + fy * side)
            if math.hypot(point.x() - centre.x(), point.y() - centre.y()) > radius:
                continue  # zoomed in: the target is off the scope
            colour = QColor.fromRgbF(*[min(1.0, c / 0.75) for c in rgb])
            colour.setAlpha(190)
            painter.setPen(QPen(colour, 1))
            painter.setBrush(Qt.NoBrush)
            painter.drawRect(QRectF(point.x() - box / 2, point.y() - box / 2, box, box))
            direction = QPointF(point.x() - centre.x(), point.y() - centre.y())
            length = math.hypot(direction.x(), direction.y()) or 1.0
            text_at = QPointF(point.x() + direction.x() / length * box * 1.6,
                              point.y() + direction.y() / length * box * 1.6)
            painter.drawText(QRectF(text_at.x() - 12, text_at.y() - 7, 24, 14), Qt.AlignCenter, label)
        if zoom != 1.0:
            painter.setPen(GRID_TEXT)
            painter.drawText(area, Qt.AlignTop | Qt.AlignLeft, f"{zoom:g}×")

    def _paint_chromaticity(self, painter: QPainter, area: QRectF) -> None:
        """The CIE 1931 xy diagram: the spectral locus (the horseshoe) in its own colours, gamut
        triangles, the D65 white point, and the image's colours where they fall."""
        label_w, label_h = 22.0, 14.0
        room = QRectF(area.left() + label_w, area.top(), area.width() - label_w, area.height() - label_h)
        aspect = an.XY_WIDTH / an.XY_HEIGHT
        width = min(room.width(), room.height() * aspect)
        height = width / aspect
        plot = QRectF(room.left() + (room.width() - width) / 2, room.top() + (room.height() - height) / 2,
                      width, height)

        def at(x: float, y: float) -> QPointF:
            return QPointF(plot.left() + x / an.XY_WIDTH * plot.width(),
                           plot.bottom() - y / an.XY_HEIGHT * plot.height())

        painter.setPen(QPen(GRID, 1))
        for step in range(9):  # every 0.1, labelled every 0.2
            value = step / 10
            if value <= an.XY_WIDTH + 1e-9:
                painter.drawLine(at(value, 0), at(value, an.XY_HEIGHT))
            painter.drawLine(at(0, value), at(an.XY_WIDTH, value))
        painter.setPen(GRID_TEXT)
        for step in range(0, 9, 2):
            value = step / 10
            point = at(0, value)
            painter.drawText(QRectF(area.left(), point.y() - 7, label_w - 4, 14), Qt.AlignRight | Qt.AlignVCenter,
                             f"{value:.1f}")
            if value <= an.XY_WIDTH + 1e-9:
                point = at(value, 0)
                painter.drawText(QRectF(point.x() - 14, plot.bottom() + 1, 28, label_h), Qt.AlignCenter,
                                 f"{value:.1f}")
        locus = QPolygonF([at(x, y) for x, y in an.LOCUS])
        horseshoe = QPainterPath()
        horseshoe.addPolygon(locus)
        horseshoe.closeSubpath()  # the line of purples, back to the start
        painter.save()
        painter.setClipPath(horseshoe)
        painter.drawImage(plot, _field_image())
        painter.restore()
        painter.setPen(QPen(QColor(255, 255, 255, 120), 1))
        painter.setBrush(Qt.NoBrush)
        painter.drawPath(horseshoe)
        wide = self.options.get("gamuts", "1") == "1"
        legend = []
        for name, colour, style in (("sRGB", QColor(255, 255, 255, 210), Qt.SolidLine),
                                    ("Display P3", QColor(255, 180, 90, 200), Qt.DashLine),
                                    ("Rec.2020", QColor(110, 210, 255, 200), Qt.DotLine)):
            if name != "sRGB" and not wide:
                continue
            painter.setPen(QPen(colour, 1.2, style))
            painter.drawPolygon(QPolygonF([at(x, y) for x, y in an.GAMUTS[name]]))
            legend.append((name, colour, style))
        painter.drawImage(plot, self.data["picture"])
        white = at(*an.WHITE_D65)
        painter.setPen(QPen(QColor(255, 255, 255, 230), 1))
        painter.drawLine(QPointF(white.x() - 4, white.y()), QPointF(white.x() + 4, white.y()))
        painter.drawLine(QPointF(white.x(), white.y() - 4), QPointF(white.x(), white.y() + 4))
        metrics = painter.fontMetrics()
        y = plot.top() + 2
        right = plot.right() - 2
        for name, colour, style in legend + [("D65", QColor(255, 255, 255, 230), None)]:
            text_w = metrics.horizontalAdvance(name)
            painter.setPen(QPen(colour, 1.2, style or Qt.SolidLine))
            if style is not None:
                painter.drawLine(QPointF(right - text_w - 22, y + 6), QPointF(right - text_w - 6, y + 6))
            else:
                cx = right - text_w - 14
                painter.drawLine(QPointF(cx - 4, y + 6), QPointF(cx + 4, y + 6))
                painter.drawLine(QPointF(cx, y + 2), QPointF(cx, y + 10))
            painter.setPen(GRID_TEXT)
            painter.drawText(QRectF(right - text_w, y, text_w, 12), Qt.AlignRight | Qt.AlignVCenter, name)
            y += metrics.height() + 1

    def _paint_hue(self, painter: QPainter, area: QRectF) -> None:
        hue = np.asarray(self.data["hue"], dtype=np.float64)
        palette = self.data["palette"]
        tones = self.data["tones"]
        metrics = painter.fontMetrics()
        line = metrics.height()
        swatch_h = max(18.0, min(34.0, area.height() * 0.2))
        bars = QRectF(area.left(), area.top(), area.width(), area.height() - swatch_h - line * 2 - 14)
        strip = QRectF(bars.left(), bars.bottom() + 2, bars.width(), 5)
        # The hue histogram: one bar per hue, in its own colour.
        peak = float(hue.max()) or 1.0
        bins = len(hue)
        painter.setPen(Qt.NoPen)
        for i, value in enumerate(hue):
            if value <= 0:
                continue
            x0 = bars.left() + bars.width() * i / bins
            h = bars.height() * math.sqrt(value / peak)  # sqrt: small hues stay visible
            painter.setBrush(QColor.fromHsvF((i + 0.5) / bins, 0.8, 0.95))
            painter.drawRect(QRectF(x0, bars.bottom() - h, bars.width() / bins + 0.6, h))
        for i in range(bins):  # the hue strip under it, as a key
            x0 = strip.left() + strip.width() * i / bins
            painter.setBrush(QColor.fromHsvF((i + 0.5) / bins, 0.8, 0.8))
            painter.drawRect(QRectF(x0, strip.top(), strip.width() / bins + 0.6, strip.height()))
        if peak <= 0 or not hue.any():
            painter.setPen(theme.MUTED)
            painter.drawText(bars, Qt.AlignCenter, "No saturated colours")
        # Dominant colours, each as wide as its share.
        row = QRectF(area.left(), strip.bottom() + 6, area.width(), swatch_h)
        x = row.left()
        for (r, g, b), share in palette:
            width = max(4.0, row.width() * share)
            rect = QRectF(x, row.top(), min(width, row.right() - x), row.height())
            if rect.width() <= 0:
                break
            painter.setBrush(QColor(r, g, b))
            painter.setPen(QPen(BG, 1))
            painter.drawRect(rect)
            hex_code = f"#{r:02x}{g:02x}{b:02x}"
            self._swatches.append((rect, hex_code, share))
            if rect.width() > metrics.horizontalAdvance("100%") + 6:
                light = (0.299 * r + 0.587 * g + 0.114 * b) > 140
                painter.setPen(QColor(0, 0, 0, 200) if light else QColor(255, 255, 255, 220))
                painter.drawText(rect, Qt.AlignCenter, f"{share * 100:.0f}%")
            x += width
        painter.setPen(GRID_TEXT)
        text = (f"Shadows {tones['shadows'] * 100:.0f}%  ·  Mids {tones['midtones'] * 100:.0f}%  ·  "
                f"Highlights {tones['highlights'] * 100:.0f}%  ·  Saturation {tones['saturation'] * 100:.0f}%")
        painter.drawText(QRectF(area.left(), row.bottom() + 4, area.width(), line * 2), Qt.AlignLeft | Qt.TextWordWrap,
                         text)

    # ---- Palette interaction ----------------------------------------------------------------------

    def swatch_at(self, pos: QPointF) -> tuple[str, float] | None:
        for rect, hex_code, share in self._swatches:
            if rect.contains(pos):
                return hex_code, share
        return None


class ScopeView(QWidget):
    """The panel's scope: a ``ScopePainter`` filling the widget; palette swatches are clickable."""

    colour_copied = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumSize(200, 140)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setMouseTracking(True)
        self.scope = ScopePainter()

    @property
    def data(self) -> dict[str, Any]:
        return self.scope.data

    def show_data(self, mode: str, options: dict[str, str], data: dict[str, Any], message: str = "") -> None:
        self.scope.set(mode, options, data, message)
        self.update()

    def paintEvent(self, _event: Any) -> None:  # noqa: N802
        painter = QPainter(self)
        self.scope.paint(painter, QRectF(self.rect()))

    def swatch_at(self, pos: QPointF) -> tuple[str, float] | None:
        return self.scope.swatch_at(pos)

    def mouseMoveEvent(self, event: Any) -> None:  # noqa: N802
        hit = self.swatch_at(event.position())
        if hit is not None:
            QToolTip.showText(event.globalPosition().toPoint(),
                              f"{hit[0]}  ·  {hit[1] * 100:.1f}%  (click to copy)", self)
            self.setCursor(Qt.PointingHandCursor)
        else:
            QToolTip.hideText()
            self.unsetCursor()

    def mousePressEvent(self, event: Any) -> None:  # noqa: N802
        hit = self.swatch_at(event.position())
        if hit is not None and event.button() == Qt.LeftButton:
            QApplication.clipboard().setText(hit[0])
            self.colour_copied.emit(hit[0])
            return
        super().mousePressEvent(event)


class ScopesPanel(QWidget):
    """The panel: modes, their options, the scope and a status line."""

    def __init__(self, settings: Any, on_copied: Any = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.settings = settings
        self.samples = Samples()
        self.computed: dict[str, Any] = {}
        self.mode = str(settings.value("mode", "histogram") or "histogram")
        if self.mode not in dict(MODES):
            self.mode = "histogram"
        self.options = {
            "histogram": str(settings.value("histogram", "overlay") or "overlay"),
            "waveform": str(settings.value("waveform", "luma") or "luma"),
            "zoom": str(settings.value("zoom", "1") or "1"),
            "skin": "1" if settings.value("skin", True, type=bool) else "0",
            "gamuts": "1" if settings.value("gamuts", True, type=bool) else "0",
            "xy_source": str(settings.value("xy_source", "stored") or "stored"),
        }
        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(4)

        bar = QHBoxLayout()
        bar.setSpacing(2)
        self.mode_group = QButtonGroup(self)
        self.mode_group.setExclusive(True)
        self.mode_buttons: dict[str, Any] = {}
        for key, label in MODES:
            button = widgets.make_tool_button(label, f"{label} scope", checkable=True, width=0)
            button.setMinimumWidth(56)
            button.setMaximumWidth(16777215)
            button.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            button.setChecked(key == self.mode)
            button.clicked.connect(lambda _checked=False, k=key: self.set_mode(k))
            self.mode_group.addButton(button)
            self.mode_buttons[key] = button
            bar.addWidget(button)
        layout.addLayout(bar)

        self.option_stack = QStackedWidget(self)
        self.option_stack.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.histogram_combo = widgets.make_combo(HISTOGRAM_STYLES)
        widgets.set_combo(self.histogram_combo, self.options["histogram"])
        self.histogram_combo.currentIndexChanged.connect(lambda: self._set_option(
            "histogram", self.histogram_combo.currentData(), recompute=False))
        self.waveform_combo = widgets.make_combo(WAVEFORM_STYLES)
        widgets.set_combo(self.waveform_combo, self.options["waveform"])
        self.waveform_combo.currentIndexChanged.connect(lambda: self._set_option(
            "waveform", self.waveform_combo.currentData()))
        self.zoom_combo = widgets.make_combo(ZOOMS)
        widgets.set_combo(self.zoom_combo, self.options["zoom"])
        self.zoom_combo.currentIndexChanged.connect(lambda: self._set_option("zoom", self.zoom_combo.currentData()))
        self.skin_check = QCheckBox("Skin tone line")
        self.skin_check.setChecked(self.options["skin"] == "1")
        self.skin_check.toggled.connect(lambda on: self._set_option("skin", "1" if on else "0", recompute=False))
        self.gamut_check = QCheckBox("P3 and Rec.2020 outlines")
        self.gamut_check.setChecked(self.options["gamuts"] == "1")
        self.gamut_check.setToolTip("Outline the Display P3 and Rec.2020 gamuts as well as sRGB")
        self.gamut_check.toggled.connect(lambda on: self._set_option("gamuts", "1" if on else "0", recompute=False))
        self.xy_source_combo = widgets.make_combo(XY_SOURCES)
        self.xy_source_combo.setToolTip(
            "Stored colours: what HDR images, EXR sequences and videos really hold, in their own colour "
            "space (colours outside the display show where they are)\n"
            "As shown: the pixels on screen, after the view, taken as sRGB")
        widgets.set_combo(self.xy_source_combo, self.options["xy_source"])
        self.xy_source_combo.setSizeAdjustPolicy(QComboBox.AdjustToContents)
        self.xy_source_combo.currentIndexChanged.connect(lambda: self._set_option(
            "xy_source", self.xy_source_combo.currentData()))
        hue_hint = QLabel("Hue weighted by saturation · click a swatch to copy it")
        hue_hint.setStyleSheet(f"color: {theme.MUTED.name()};")
        self.option_pages = {
            "histogram": widgets.hrow(None, self.histogram_combo),
            "waveform": widgets.hrow(None, self.waveform_combo),
            "vector": widgets.hrow(None, self.zoom_combo, None, self.skin_check),
            "chromaticity": widgets.hrow(None, self.xy_source_combo, None, self.gamut_check),
            "hue": widgets.hrow(None, hue_hint),
        }
        for page in self.option_pages.values():
            self.option_stack.addWidget(page)
        layout.addWidget(self.option_stack)

        self.view = ScopeView(self)
        if on_copied is not None:
            self.view.colour_copied.connect(on_copied)
        layout.addWidget(self.view, 1)
        self.status = QLabel(self)
        self.status.setStyleSheet(f"color: {theme.MUTED.name()};")
        layout.addWidget(self.status)
        self._show_page()
        self.redraw()

    # ---- State ----------------------------------------------------------------------------------

    def set_mode(self, mode: str) -> None:
        if mode not in dict(MODES):
            return
        self.mode = mode
        self.settings.setValue("mode", mode)
        self.mode_buttons[mode].setChecked(True)
        self._show_page()
        self.redraw()

    def _show_page(self) -> None:
        self.option_stack.setCurrentWidget(self.option_pages[self.mode])

    def _set_option(self, key: str, value: Any, recompute: bool = True) -> None:
        value = str(value)
        if self.options.get(key) == value:
            return
        self.options[key] = value
        self.settings.setValue(key, value == "1" if key in ("skin", "gamuts") else value)
        if recompute:
            self.computed.pop(self.mode, None)
        self.redraw()

    def set_samples(self, samples: Samples) -> None:
        self.samples = samples
        self.computed = {}
        self.redraw()

    def data(self) -> dict[str, Any]:
        """The current mode's scope data (computed on first use)."""
        if self.mode not in self.computed:
            self.computed[self.mode] = compute(self.mode, self.samples, self.options)
        return self.computed[self.mode]

    def redraw(self) -> None:
        samples = self.samples
        data = self.data()
        message = "Select an image, sequence or movie\nto see its colours" if samples.empty else "Fully transparent"
        self.view.show_data(self.mode, self.options, data, message)
        self.status.setText(self.status_text())

    def status_text(self) -> str:
        samples = self.samples
        if samples.empty:
            return "No image selected"
        if self.mode == "waveform":
            image = samples.images[samples.active]
            more = f"  (active of {len(samples.images)})" if len(samples.images) > 1 else ""
            return f"{samples.names[samples.active]}{more} · {image.shape[1]} × {image.shape[0]} sampled"
        pixels = sum(image.shape[0] * image.shape[1] for image in samples.images)
        count = len(samples.images)
        noun = "image" if count == 1 else "images"
        text = f"{count} {noun} · {pixels / 1e6:.2f} MP sampled"
        if self.mode == "chromaticity":
            stored = int(self.data().get("stored", 0))
            if self.options.get("xy_source") == "shown":
                text += " · as shown"
            elif stored == count:
                text += " · stored colours"
            elif stored:
                text += f" · stored colours of {stored}, the rest as shown"
            else:
                text += " · as shown (no stored colours)"
        return text
