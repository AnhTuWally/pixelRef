"""Quirky-cute cosy studio artwork, title cards, HUD overlays and thumbnails."""

from __future__ import annotations

import math
import os
from pathlib import Path
from typing import Any

if not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY"):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPolygonF,
    QRadialGradient,
)

from . import ASSETS_DIR, ROOT

DEFAULT_THEME: dict[str, str] = {
    "cream": "#FFF8F0",
    "cream_alt": "#FFEFE2",
    "charcoal": "#2D2638",
    "charcoal_soft": "#5C526B",
    "peach": "#FFB4A2",
    "butter": "#FFE08A",
    "mint": "#A8E6CF",
    "lavender": "#CDB4DB",
    "berry": "#FF8FAB",
    "sky": "#A0D2DB",
}


def _c(theme: dict[str, str], key: str, alpha: int = 255) -> QColor:
    color = QColor(theme.get(key, DEFAULT_THEME[key]))
    color.setAlpha(alpha)
    return color


def _font(size: int, bold: bool = False, family: str = "Segoe UI") -> QFont:
    from PySide6.QtWidgets import QApplication

    if QApplication.instance() is None:
        QApplication([])
    f = QFont(family, size)
    f.setBold(bold)
    return f


def _draw_sparkle(p: QPainter, cx: float, cy: float, r: float, color: QColor) -> None:
    """Four-point cosy sticker sparkle."""
    path = QPainterPath()
    inner = r * 0.28
    pts = [
        QPointF(cx, cy - r),
        QPointF(cx + inner, cy - inner),
        QPointF(cx + r, cy),
        QPointF(cx + inner, cy + inner),
        QPointF(cx, cy + r),
        QPointF(cx - inner, cy + inner),
        QPointF(cx - r, cy),
        QPointF(cx - inner, cy - inner),
    ]
    path.moveTo(pts[0])
    for pt in pts[1:]:
        path.lineTo(pt)
    path.closeSubpath()
    p.save()
    p.setPen(Qt.NoPen)
    p.setBrush(color)
    p.drawPath(path)
    p.restore()


def _draw_mascot_cat(p: QPainter, cx: float, cy: float, size: float, theme: dict[str, str], *, santa: bool = False) -> None:
    """Cute pastel pixel-cat artist badge with ears, rosy cheeks and tiny paintbrush."""
    p.save()
    p.translate(cx, cy)
    r = size * 0.42

    # Soft sticker shadow + cream sticker outline
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(45, 38, 56, 35))
    p.drawEllipse(QPointF(4, 8), r * 1.15, r * 1.08)
    p.setBrush(_c(theme, "cream"))
    p.drawEllipse(QPointF(0, 0), r * 1.14, r * 1.07)

    # Cat ears
    ear_pen = QPen(_c(theme, "charcoal"), max(3.0, size * 0.032))
    ear_pen.setJoinStyle(Qt.RoundJoin)
    p.setPen(ear_pen)
    p.setBrush(_c(theme, "peach"))
    for sign in (-1.0, 1.0):
        ear = QPainterPath()
        ear.moveTo(sign * r * 0.28, -r * 0.62)
        ear.lineTo(sign * r * 0.85, -r * 1.08)
        ear.lineTo(sign * r * 0.88, -r * 0.28)
        ear.closeSubpath()
        p.drawPath(ear)
        inner_ear = QPainterPath()
        inner_ear.moveTo(sign * r * 0.44, -r * 0.58)
        inner_ear.lineTo(sign * r * 0.77, -r * 0.90)
        inner_ear.lineTo(sign * r * 0.78, -r * 0.38)
        inner_ear.closeSubpath()
        p.save()
        p.setPen(Qt.NoPen)
        p.setBrush(_c(theme, "berry"))
        p.drawPath(inner_ear)
        p.restore()

    # Head circle
    p.setPen(ear_pen)
    p.setBrush(_c(theme, "cream_alt"))
    p.drawEllipse(QPointF(0, 0), r * 0.95, r * 0.86)

    if santa:
        hat = QPainterPath(QPointF(-r * 0.58, -r * 0.68))
        hat.cubicTo(-r * 0.46, -r * 1.30, r * 0.02, -r * 1.66, r * 0.72, -r * 1.34)
        hat.cubicTo(r * 0.36, -r * 1.26, r * 0.42, -r * 0.98, r * 0.50, -r * 0.68)
        hat.closeSubpath()
        p.setBrush(QColor("#D6404F"))
        p.drawPath(hat)
        p.setBrush(QColor("#FFFFFF"))
        p.drawRoundedRect(QRectF(-r * 0.70, -r * 0.86, r * 1.32, r * 0.28), r * 0.14, r * 0.14)
        p.drawEllipse(QPointF(r * 0.76, -r * 1.30), r * 0.15, r * 0.15)
    else:  # Cute beret
        p.setBrush(_c(theme, "lavender"))
        p.drawEllipse(QRectF(-r * 0.68, -r * 1.02, r * 1.20, r * 0.50))
        p.drawEllipse(QPointF(-r * 0.10, -r * 1.05), r * 0.10, r * 0.10)

    # Eyes + rosy cheeks + ":3" mouth
    p.setPen(Qt.NoPen)
    p.setBrush(_c(theme, "charcoal"))
    for sign in (-1.0, 1.0):
        p.drawEllipse(QPointF(sign * r * 0.34, -r * 0.08), r * 0.10, r * 0.12)
        p.setBrush(QColor(255, 255, 255))
        p.drawEllipse(QPointF(sign * r * 0.31, -r * 0.12), r * 0.04, r * 0.04)
        p.setBrush(_c(theme, "charcoal"))
        # Rosy cheek
        p.setBrush(_c(theme, "berry", 140))
        p.drawEllipse(QPointF(sign * r * 0.56, r * 0.12), r * 0.15, r * 0.09)
        p.setBrush(_c(theme, "charcoal"))

    # Tiny ":3" smile
    smile_pen = QPen(_c(theme, "charcoal"), max(2.5, size * 0.025))
    smile_pen.setCapStyle(Qt.RoundCap)
    p.setPen(smile_pen)
    p.setBrush(Qt.NoBrush)
    p.drawArc(QRectF(-r * 0.22, r * 0.05, r * 0.22, r * 0.18), 180 * 16, 180 * 16)
    p.drawArc(QRectF(0, r * 0.05, r * 0.22, r * 0.18), 180 * 16, 180 * 16)

    # Tiny paintbrush tucked neatly beside the cheek (clear of eyes)
    p.save()
    p.translate(r * 1.06, r * 0.28)
    p.rotate(-16)
    p.setPen(ear_pen)
    p.setBrush(_c(theme, "butter"))
    p.drawRoundedRect(QRectF(-r * 0.08, -r * 0.55, r * 0.16, r * 0.90), 4, 4)
    p.setBrush(_c(theme, "mint"))
    tip = QPainterPath()
    tip.moveTo(-r * 0.10, -r * 0.55)
    tip.quadTo(0, -r * 0.95, r * 0.10, -r * 0.55)
    tip.closeSubpath()
    p.drawPath(tip)
    p.restore()
    p.restore()


def _paint_teacup_card(path: Path) -> None:
    w, h = 640, 640
    img = QImage(w, h, QImage.Format_ARGB32)
    img.fill(_c(DEFAULT_THEME, "cream"))
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing, True)

    # Pastel background circle
    p.setPen(Qt.NoPen)
    p.setBrush(_c(DEFAULT_THEME, "cream_alt"))
    p.drawEllipse(QPointF(320, 330), 250, 250)

    # Saucer & cup
    outline = QPen(_c(DEFAULT_THEME, "charcoal"), 9)
    outline.setJoinStyle(Qt.RoundJoin)
    outline.setCapStyle(Qt.RoundCap)
    p.setPen(outline)
    p.setBrush(_c(DEFAULT_THEME, "mint"))
    p.drawEllipse(QRectF(140, 415, 360, 72))

    # Handle
    p.setBrush(Qt.NoBrush)
    p.drawArc(QRectF(405, 290, 95, 110), -90 * 16, 180 * 16)

    # Cup body
    p.setBrush(_c(DEFAULT_THEME, "peach"))
    cup = QPainterPath()
    cup.moveTo(190, 270)
    cup.lineTo(450, 270)
    cup.quadTo(445, 440, 320, 445)
    cup.quadTo(195, 440, 190, 270)
    p.drawPath(cup)

    # Cute face on cup
    p.setPen(Qt.NoPen)
    p.setBrush(_c(DEFAULT_THEME, "charcoal"))
    p.drawEllipse(QPointF(275, 345), 11, 13)
    p.drawEllipse(QPointF(365, 345), 11, 13)
    p.setBrush(_c(DEFAULT_THEME, "berry", 150))
    p.drawEllipse(QPointF(248, 365), 18, 10)
    p.drawEllipse(QPointF(392, 365), 18, 10)
    p.setPen(outline)
    p.setBrush(Qt.NoBrush)
    p.drawArc(QRectF(302, 355, 36, 22), 190 * 16, 160 * 16)

    # Steam swirls & sparkles
    p.setPen(QPen(_c(DEFAULT_THEME, "lavender"), 8, Qt.SolidLine, Qt.RoundCap))
    for sx in (260, 320, 380):
        steam = QPainterPath()
        steam.moveTo(sx, 235)
        steam.cubicTo(sx - 24, 195, sx + 24, 160, sx, 120)
        p.drawPath(steam)
    _draw_sparkle(p, 160, 165, 22, _c(DEFAULT_THEME, "butter"))
    _draw_sparkle(p, 495, 190, 18, _c(DEFAULT_THEME, "berry"))

    # Swatch bar at bottom
    swatches = ("peach", "butter", "mint", "lavender", "berry")
    for idx, name in enumerate(swatches):
        p.setPen(QPen(_c(DEFAULT_THEME, "charcoal"), 4))
        p.setBrush(_c(DEFAULT_THEME, name))
        p.drawRoundedRect(QRectF(155 + idx * 68, 525, 52, 52), 12, 12)

    p.end()
    img.save(str(path))


def _paint_frog_card(path: Path) -> None:
    w, h = 640, 640
    img = QImage(w, h, QImage.Format_ARGB32)
    grad = QLinearGradient(0, 0, 0, h)
    grad.setColorAt(0.0, QColor("#E4F6EC"))
    grad.setColorAt(1.0, QColor("#FFF8F0"))
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing, True)
    p.fillRect(0, 0, w, h, grad)

    outline = QPen(_c(DEFAULT_THEME, "charcoal"), 9)
    outline.setJoinStyle(Qt.RoundJoin)
    outline.setCapStyle(Qt.RoundCap)
    p.setPen(outline)

    # Frog head & eye bumps
    p.setBrush(_c(DEFAULT_THEME, "mint"))
    p.drawEllipse(QPointF(230, 235), 58, 58)
    p.drawEllipse(QPointF(410, 235), 58, 58)
    p.drawEllipse(QRectF(140, 235, 360, 240))

    # Beret
    p.setBrush(_c(DEFAULT_THEME, "berry"))
    p.drawEllipse(QRectF(240, 155, 195, 82))

    # Sleepy happy eyes & cheeks
    p.setPen(Qt.NoPen)
    p.setBrush(_c(DEFAULT_THEME, "charcoal"))
    p.drawEllipse(QPointF(230, 235), 22, 22)
    p.drawEllipse(QPointF(410, 235), 22, 22)
    p.setBrush(QColor(255, 255, 255))
    p.drawEllipse(QPointF(222, 227), 8, 8)
    p.drawEllipse(QPointF(402, 227), 8, 8)

    p.setBrush(_c(DEFAULT_THEME, "peach", 180))
    p.drawEllipse(QPointF(195, 345), 28, 16)
    p.drawEllipse(QPointF(445, 345), 28, 16)

    p.setPen(outline)
    p.setBrush(Qt.NoBrush)
    p.drawArc(QRectF(255, 330, 130, 62), 195 * 16, 150 * 16)

    for sx, sy, sr, col in (
        (110, 140, 24, "butter"),
        (525, 155, 20, "lavender"),
        (515, 495, 26, "butter"),
        (125, 505, 18, "peach"),
    ):
        _draw_sparkle(p, sx, sy, sr, _c(DEFAULT_THEME, col))

    p.setPen(_c(DEFAULT_THEME, "charcoal"))
    p.setFont(_font(28, bold=True))
    p.drawText(QRectF(0, 520, w, 60), Qt.AlignCenter, "Starry Frog Study")
    p.end()
    img.save(str(path))


def _paint_clouds_card(path: Path) -> None:
    w, h = 760, 540
    img = QImage(w, h, QImage.Format_ARGB32)
    grad = QLinearGradient(0, 0, w, h)
    grad.setColorAt(0.0, _c(DEFAULT_THEME, "lavender"))
    grad.setColorAt(0.55, _c(DEFAULT_THEME, "peach"))
    grad.setColorAt(1.0, _c(DEFAULT_THEME, "butter"))
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing, True)
    p.fillRect(0, 0, w, h, grad)

    # Fluffy pastel clouds
    p.setPen(Qt.NoPen)
    p.setBrush(_c(DEFAULT_THEME, "cream", 235))
    for cx, cy, r in (
        (170, 355, 72),
        (250, 325, 92),
        (345, 345, 78),
        (450, 305, 98),
        (555, 330, 82),
        (630, 365, 62),
    ):
        p.drawEllipse(QPointF(cx, cy), r, r * 0.85)
    p.drawRect(QRectF(110, 345, 560, 110))

    for sx, sy, sr in ((130, 110, 24), (620, 130, 28), (380, 90, 18)):
        _draw_sparkle(p, sx, sy, sr, _c(DEFAULT_THEME, "cream"))

    p.setPen(_c(DEFAULT_THEME, "charcoal"))
    p.setFont(_font(26, bold=True))
    p.drawText(QRectF(0, 455, w, 60), Qt.AlignCenter, "Pastel Sky Palette")
    p.end()
    img.save(str(path))


def ensure_tutorial_assets(force: bool = False) -> dict[str, Path]:
    """Generate cosy, copyright-safe sample art cards and mascot into docs/tutorials/assets/."""
    ASSETS_DIR.mkdir(parents=True, exist_ok=True)
    mascot_path = ASSETS_DIR / "mascot_pixel_cat.png"
    teacup_path = ASSETS_DIR / "study_cosy_teacup.png"
    frog_path = ASSETS_DIR / "study_starry_frog.png"
    clouds_path = ASSETS_DIR / "study_pastel_clouds.png"

    if force or not mascot_path.exists():
        img = QImage(420, 420, QImage.Format_ARGB32)
        img.fill(Qt.transparent)
        p = QPainter(img)
        p.setRenderHint(QPainter.Antialiasing, True)
        _draw_mascot_cat(p, 210, 225, 340, DEFAULT_THEME)
        _draw_sparkle(p, 65, 85, 22, _c(DEFAULT_THEME, "butter"))
        _draw_sparkle(p, 355, 95, 18, _c(DEFAULT_THEME, "mint"))
        p.end()
        img.save(str(mascot_path))

    if force or not teacup_path.exists():
        _paint_teacup_card(teacup_path)
    if force or not frog_path.exists():
        _paint_frog_card(frog_path)
    if force or not clouds_path.exists():
        _paint_clouds_card(clouds_path)

    return {
        "mascot_pixel_cat": mascot_path,
        "study_cosy_teacup": teacup_path,
        "study_starry_frog": frog_path,
        "study_pastel_clouds": clouds_path,
    }


def _cookie_shape(kind: str) -> QPainterPath:
    """The icing outline of a cut-out cookie, on a 512 px square."""
    path = QPainterPath()
    if kind in ("star", "snowflake"):
        points, outer, inner = (5, 160.0, 82.0) if kind == "star" else (6, 158.0, 104.0)
        for i in range(points * 2):
            r = outer if i % 2 == 0 else inner
            a = -math.pi / 2.0 + i * math.pi / points
            pt = QPointF(256.0 + r * math.cos(a), 264.0 + r * math.sin(a))
            path.moveTo(pt) if i == 0 else path.lineTo(pt)
        path.closeSubpath()
    elif kind == "tree":
        right = [(256, 84), (330, 190), (300, 194), (372, 290), (336, 296), (412, 390), (290, 390), (290, 436)]
        pts = [QPointF(x, y) for x, y in right] + [QPointF(512 - x, y) for x, y in reversed(right[1:])]
        path.addPolygon(QPolygonF(pts))
        path.closeSubpath()
    else:  # bauble
        path.addEllipse(QPointF(256, 286), 146, 146)
        cap = QPainterPath()
        cap.addRoundedRect(QRectF(222, 96, 68, 62), 12, 12)
        path = path.united(cap)
    return path


def _paint_cookie(path: Path, kind: str) -> None:
    """A cut-out biscuit with royal icing and piped details, on a transparent background."""
    base = {"star": "#FFC94D", "snowflake": "#BFE3F2", "tree": "#5DAA78", "bauble": "#D9536A"}[kind]
    img = QImage(512, 512, QImage.Format_ARGB32)
    img.fill(Qt.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing, True)
    shape = _cookie_shape(kind)

    if kind == "star":
        glow = QRadialGradient(QPointF(256, 264), 254.0)
        glow.setColorAt(0.0, QColor(255, 226, 140, 220))
        glow.setColorAt(0.65, QColor(255, 205, 100, 110))
        glow.setColorAt(1.0, QColor(255, 200, 90, 0))
        p.fillRect(img.rect(), glow)

    def band(width: float, colour: str) -> None:
        p.setPen(QPen(QColor(colour), width, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.setBrush(QColor(colour))
        p.drawPath(shape)

    band(78.0, "#6B3E1E")  # outline
    band(64.0, "#C98A4B")  # biscuit
    band(44.0, "#E0A867")  # its baked top
    band(12.0, "#FFF8F0")  # piped white edge
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(base))
    p.drawPath(shape)

    # Glossy highlight, then piping.
    p.save()
    p.setClipPath(shape)
    p.setBrush(QColor(255, 255, 255, 60))
    p.drawEllipse(QPointF(180, 170), 150, 110)
    white = QPen(QColor("#FFF8F0"), 10, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
    p.setPen(white)
    p.setBrush(Qt.NoBrush)
    if kind == "bauble":
        for y in (236, 326):
            wave = QPainterPath(QPointF(90, y))
            for x in range(90, 430, 48):
                wave.quadTo(QPointF(x + 12, y - 30), QPointF(x + 24, y))
                wave.quadTo(QPointF(x + 36, y + 30), QPointF(x + 48, y))
            p.drawPath(wave)
    elif kind == "tree":
        for y, half in ((186, 74), (286, 116), (376, 156)):
            swag = QPainterPath(QPointF(256 - half, y - 14))
            swag.quadTo(QPointF(256, y + 34), QPointF(256 + half, y - 14))
            p.drawPath(swag)
    p.restore()
    if kind == "snowflake":
        p.setPen(white)
        for i in range(6):
            a = -math.pi / 2.0 + i * math.pi / 3.0
            ux, uy = math.cos(a), math.sin(a)
            p.drawLine(QPointF(256, 264), QPointF(256 + 126 * ux, 264 + 126 * uy))
            for side in (-0.7, 0.7):
                b = a + side
                p.drawLine(QPointF(256 + 74 * ux, 264 + 74 * uy),
                           QPointF(256 + 74 * ux + 36 * math.cos(b), 264 + 74 * uy + 36 * math.sin(b)))

    # Sugar pearls.
    pearls = {
        "star": [(256 + 104 * math.cos(-math.pi / 2 + i * math.tau / 5),
                  264 + 104 * math.sin(-math.pi / 2 + i * math.tau / 5)) for i in range(5)] + [(256.0, 264.0)],
        "snowflake": [(256.0, 264.0)],
        "tree": [(256, 130), (222, 238), (292, 240), (200, 336), (258, 346), (314, 336)],
        "bauble": [(176, 282), (229, 282), (283, 282), (336, 282)],
    }[kind]
    colours = {"star": ["#FFF8F0"], "snowflake": ["#FFFFFF"], "tree": ["#FFC94D", "#FF8FAB", "#FFF8F0"],
               "bauble": ["#FFE08A"]}[kind]
    p.setPen(QPen(QColor(107, 62, 30, 90), 3))
    for i, (x, y) in enumerate(pearls):
        p.setBrush(QColor(colours[i % len(colours)]))
        p.drawEllipse(QPointF(x, y), 13, 13)
    p.end()
    img.save(str(path))


def ensure_cookie_assets(force: bool = False) -> dict[str, Path]:
    """Episode 7 extras: iced cookies (the gold star is the missing one) and close-ups of the sugar cat."""
    from PySide6.QtCore import QRect

    hol = ASSETS_DIR / "holiday"
    cookies = {"Gold_Star": "star", "Cookie_Snowflake": "snowflake", "Cookie_Tree": "tree", "Cookie_Bauble": "bauble"}
    out = {}
    for name, kind in cookies.items():
        out[name] = hol / f"{name}.png"
        if force or not out[name].exists():
            _paint_cookie(out[name], kind)
    for name, source in (("Cat_Nap_Sketch", "Cabin_Sketch_WIP.png"), ("Cat_Santa_Hat", "Cabin_Final_Glowing.png")):
        out[name] = hol / f"{name}.png"
        if force or not out[name].exists():
            crop = QImage(str(hol / source)).copy(QRect(390, 440, 160, 120))
            crop.scaled(640, 480, Qt.IgnoreAspectRatio, Qt.SmoothTransformation).save(str(out[name]))
    return out


def _draw_dot_notebook_bg(p: QPainter, w: int, h: int, theme: dict[str, str]) -> None:
    grad = QLinearGradient(0, 0, w, h)
    grad.setColorAt(0.0, _c(theme, "cream"))
    grad.setColorAt(1.0, _c(theme, "cream_alt"))
    p.fillRect(0, 0, w, h, grad)

    # Soft decorative pastel blobs
    p.setPen(Qt.NoPen)
    p.setBrush(_c(theme, "peach", 55))
    p.drawEllipse(QPointF(w * 0.12, h * 0.16), w * 0.18, w * 0.18)
    p.setBrush(_c(theme, "mint", 60))
    p.drawEllipse(QPointF(w * 0.88, h * 0.82), w * 0.22, w * 0.22)
    p.setBrush(_c(theme, "lavender", 50))
    p.drawEllipse(QPointF(w * 0.84, h * 0.18), w * 0.14, w * 0.14)

    # Subtle sketchbook grid dots
    p.setBrush(_c(theme, "charcoal", 22))
    step = 48
    for y in range(24, h, step):
        for x in range(24, w, step):
            p.drawEllipse(QPointF(x, y), 2.2, 2.2)


_garland_frames: list[QImage] = []


def _garland(t: float) -> QImage | None:
    """The fairy-light garland, twinkling as the card plays."""
    from PySide6.QtGui import QImageReader

    if not _garland_frames:
        reader = QImageReader(str(ASSETS_DIR / "holiday" / "Fairy_Lights_Garland.gif"))
        while (frame := reader.read()) and not frame.isNull():
            _garland_frames.append(frame.convertToFormat(QImage.Format_ARGB32))
            if len(_garland_frames) >= 64:
                break
    if not _garland_frames:
        return None
    return _garland_frames[int(t * 80) % len(_garland_frames)]


def _draw_snow(p: QPainter, w: int, h: int, t: float, count: int, size: float, seed: int) -> None:
    """Falling snow. Each flake falls a whole number of screens over the card, so nothing jumps."""
    import random

    rng = random.Random(seed)
    p.setPen(Qt.NoPen)
    for _ in range(count):
        x, y, phase = rng.random(), rng.random(), rng.random() * math.tau
        radius = size * (0.5 + rng.random())
        falls = rng.choice((1, 2))
        fy = ((y + t * falls) % 1.0) * (h + 40) - 20
        fx = x * w + math.sin(phase + t * math.tau * 2) * 22
        p.setBrush(QColor(255, 255, 255, 120 + int(110 * rng.random())))
        p.drawEllipse(QPointF(fx, fy), radius, radius)


def _draw_christmas_bg(p: QPainter, w: int, h: int, t: float) -> None:
    """A snowy night: sky, fir trees, drifts and falling snow."""
    sky = QLinearGradient(0, 0, 0, h)
    sky.setColorAt(0.0, QColor("#14304A"))
    sky.setColorAt(1.0, QColor("#2F6B6B"))
    p.fillRect(0, 0, w, h, sky)
    p.setPen(Qt.NoPen)
    for i in range(15):
        x, s = w * (i + 0.3) / 14.0 - 30, 0.75 + 0.45 * ((i * 7) % 5) / 4.0
        base = h * 0.93
        p.setBrush(QColor("#1D4B45") if i % 2 else QColor("#245A50"))
        for k in range(3):
            top, half = base - (300 - k * 74) * s, (48 + k * 28) * s
            p.drawPolygon(QPolygonF([QPointF(x, top), QPointF(x + half, top + 128 * s), QPointF(x - half, top + 128 * s)]))
    p.setBrush(QColor("#DCEBF5"))
    p.drawEllipse(QPointF(w * 0.24, h * 1.09), w * 0.56, h * 0.22)
    p.setBrush(QColor("#F4FAFF"))
    p.drawEllipse(QPointF(w * 0.76, h * 1.12), w * 0.52, h * 0.24)
    _draw_snow(p, w, h, t, 90, 3.6, seed=7)
    _draw_snow(p, w, h, t, 26, 6.5, seed=21)  # a few nearer flakes; the card stays in front, so text is clear


def _draw_christmas_card_trim(p: QPainter, card: QRectF, w: int, h: int, t: float) -> None:
    """Candy-cane border, a snow cap along the top edge, garland and iced cookies."""
    p.setBrush(Qt.NoBrush)
    p.setPen(QPen(QColor("#D6404F"), 20))
    p.drawRoundedRect(card, 44, 44)
    stripes = QPen(QColor("#FFF8F0"), 20, Qt.CustomDashLine, Qt.FlatCap)
    stripes.setDashPattern([1.5, 1.5])
    p.setPen(stripes)
    p.drawRoundedRect(card, 44, 44)

    cap = QPainterPath()
    cap.setFillRule(Qt.WindingFill)
    n = 13
    for i in range(n):
        x = card.left() + 30 + (card.width() - 60) * i / (n - 1)
        cap.addEllipse(QPointF(x, card.top() - 4), 82, 22 + 12 * ((i * 5) % 3) / 2.0)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(120, 160, 190, 90))
    p.drawPath(cap.translated(0, 7))
    p.setBrush(QColor("#FFFFFF"))
    p.drawPath(cap)

    lights = _garland(t)
    if lights is not None:
        for i in range(3):
            p.drawImage(QRectF(w * i / 3.0 - 6, 6, w / 3.0 + 12, (w / 3.0 + 12) * lights.height() / lights.width()), lights)
    for name, x, y, size, angle in (
        ("Cookie_Tree", card.left() + 6, card.bottom() - 44, 210, -14),
        ("Cookie_Snowflake", card.right() - 190, card.bottom() + 4, 180, 10),
        ("Cookie_Bauble", card.right() - 16, card.bottom() - 60, 190, 16),
    ):
        cookie = QImage(str(ASSETS_DIR / "holiday" / f"{name}.png"))
        if not cookie.isNull():
            p.save()
            p.translate(x, y)
            p.rotate(angle)
            p.drawImage(QRectF(-size / 2, -size / 2, size, size), cookie)
            p.restore()


def render_title_card(
    width: int,
    height: int,
    badge: str,
    heading: str,
    subheading: str,
    theme: dict[str, str] | None = None,
    t: float = 0.0,
    style: str = "",
) -> QImage:
    """Render an animated cosy pastel sticker-book title card (``style="christmas"``: a snowy festive one)."""
    christmas = style == "christmas"
    theme = theme or DEFAULT_THEME
    img = QImage(width, height, QImage.Format_ARGB32)
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing, True)
    p.setRenderHint(QPainter.SmoothPixmapTransform, True)
    if christmas:
        _draw_christmas_bg(p, width, height, t)
    else:
        _draw_dot_notebook_bg(p, width, height, theme)

    # Keep card anchored to integer pixels so text baselines never shimmer
    bob = 0.0
    card_rect = QRectF(width * 0.10, height * (0.19 if christmas else 0.15) + bob, width * 0.80, height * 0.70)

    # Shadow + main rounded paper card
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(45, 38, 56, 36))
    p.drawRoundedRect(card_rect.translated(12, 16), 44, 44)
    p.setPen(QPen(_c(theme, "charcoal"), 6))
    p.setBrush(QColor(255, 255, 255, 245))
    p.drawRoundedRect(card_rect, 44, 44)

    if christmas:
        _draw_christmas_card_trim(p, card_rect, width, height, t)
    else:
        # Pastel tape strips at top corners
        p.save()
        p.setPen(Qt.NoPen)
        p.setBrush(_c(theme, "mint", 190))
        p.translate(card_rect.left() + 90, card_rect.top() + 6)
        p.rotate(-14)
        p.drawRoundedRect(QRectF(-75, -20, 150, 40), 8, 8)
        p.restore()

        p.save()
        p.setPen(Qt.NoPen)
        p.setBrush(_c(theme, "peach", 190))
        p.translate(card_rect.right() - 90, card_rect.top() + 8)
        p.rotate(12)
        p.drawRoundedRect(QRectF(-75, -20, 150, 40), 8, 8)
        p.restore()

    # Episode pill badge
    badge_font = _font(26, bold=True)
    p.setFont(badge_font)
    fm = QFontMetrics(badge_font)
    bw = fm.horizontalAdvance(badge) + 54
    badge_rect = QRectF(card_rect.left() + 84, card_rect.top() + 84, bw, 56)
    p.setPen(QPen(_c(theme, "charcoal"), 4))
    p.setBrush(QColor("#A8DDBB") if christmas else _c(theme, "butter"))
    p.drawRoundedRect(badge_rect, 28, 28)
    p.setPen(_c(theme, "charcoal"))
    p.drawText(badge_rect, Qt.AlignCenter, badge)

    # PixelRef logo next to badge
    logo_path = ROOT / "pixelref" / "resources" / "logo_256.png"
    if logo_path.exists():
        logo = QImage(str(logo_path))
        p.drawImage(QRectF(badge_rect.right() + 26, badge_rect.top() - 6, 68, 68), logo)

    # Main Heading
    text_rect = QRectF(card_rect.left() + 84, card_rect.top() + 175, card_rect.width() - 440, 260)
    p.setFont(_font(52, bold=True))
    p.setPen(_c(theme, "charcoal"))
    wrap = Qt.AlignLeft | Qt.AlignTop | Qt.TextWordWrap
    p.drawText(text_rect, wrap, heading)
    heading_bottom = text_rect.top() + QFontMetrics(p.font()).boundingRect(text_rect.toRect(), int(wrap), heading).height()

    # Subheading: sits low on the card, but grows upward (then shrinks its font) so long text never clips.
    if subheading:
        left, width_avail = card_rect.left() + 84, card_rect.width() - 440
        bottom = card_rect.bottom() - 50
        top_limit = heading_bottom + 28
        for size in (27, 25, 23, 21, 19):
            font = _font(size, bold=False)
            need = QFontMetrics(font).boundingRect(QRectF(0, 0, width_avail, 10000).toRect(), int(wrap), subheading).height()
            top = min(card_rect.bottom() - 210, bottom - need)
            if top >= top_limit:
                break
        sub_rect = QRectF(left, max(top, top_limit), width_avail, bottom - max(top, top_limit))
        p.setFont(font)
        p.setPen(_c(theme, "charcoal_soft"))
        p.drawText(sub_rect, wrap, subheading)

    # Mascot cat on the right side
    _draw_mascot_cat(p, card_rect.right() - 205, card_rect.center().y() + 10, 320, theme, santa=christmas)
    _draw_sparkle(p, card_rect.right() - 335, card_rect.top() + 125, 22, _c(theme, "butter"))
    _draw_sparkle(p, card_rect.right() - 75, card_rect.bottom() - 115, 20, _c(theme, "berry"))

    p.end()
    return img


def render_chapter_card(
    width: int,
    height: int,
    chapter_num: int,
    title: str,
    theme: dict[str, str] | None = None,
    t: float = 0.0,
) -> QImage:
    """Cheerful pastel chapter divider card."""
    theme = theme or DEFAULT_THEME
    img = QImage(width, height, QImage.Format_ARGB32)
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing, True)
    _draw_dot_notebook_bg(p, width, height, theme)

    bob = 0.0
    pill = QRectF(width * 0.22, height * 0.34 + bob, width * 0.56, height * 0.32)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(45, 38, 56, 30))
    p.drawRoundedRect(pill.translated(10, 14), 40, 40)
    p.setPen(QPen(_c(theme, "charcoal"), 6))
    p.setBrush(_c(theme, "cream"))
    p.drawRoundedRect(pill, 40, 40)

    tag_rect = QRectF(pill.center().x() - 135, pill.top() - 30, 270, 58)
    p.setBrush(_c(theme, "mint"))
    p.drawRoundedRect(tag_rect, 29, 29)
    p.setFont(_font(24, bold=True))
    p.setPen(_c(theme, "charcoal"))
    p.drawText(tag_rect, Qt.AlignCenter, f"PART {chapter_num}")

    p.setFont(_font(48, bold=True))
    p.drawText(pill.adjusted(48, 36, -48, -24), Qt.AlignCenter | Qt.TextWordWrap, title)
    _draw_sparkle(p, pill.left() + 45, pill.bottom() - 45, 20, _c(theme, "butter"))
    _draw_sparkle(p, pill.right() - 45, pill.top() + 55, 18, _c(theme, "berry"))
    p.end()
    return img


def render_outro_card(
    width: int,
    height: int,
    heading: str,
    try_it_text: str,
    next_ep_text: str,
    theme: dict[str, str] | None = None,
    t: float = 0.0,
    style: str = "",
) -> QImage:
    """Quirky-cute outro card encouraging artists to try the practice board."""
    theme = theme or DEFAULT_THEME
    return render_title_card(
        width,
        height,
        badge="YOUR TURN TO PLAY",
        heading=heading,
        subheading=f"{try_it_text}\n{next_ep_text}".strip(),
        theme=theme,
        t=t,
        style=style,
    )


def render_thumbnail(
    hero_image: QImage,
    ep_num: int,
    title: str,
    subtitle: str,
    out_path: Path,
    theme: dict[str, str] | None = None,
    *,
    badge_text: str | None = None,
) -> Path:
    """Create a bright, legible 1280x720 YouTube thumbnail."""
    theme = theme or DEFAULT_THEME
    w, h = 1280, 720
    thumb = QImage(w, h, QImage.Format_ARGB32)
    p = QPainter(thumb)
    p.setRenderHint(QPainter.Antialiasing, True)
    p.setRenderHint(QPainter.SmoothPixmapTransform, True)
    _draw_dot_notebook_bg(p, w, h, theme)

    # Framed hero screenshot on the right side (slightly tilted sticker style)
    p.save()
    p.translate(865, 375)
    p.rotate(2.2)
    frame_rect = QRectF(-355, -245, 710, 490)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(45, 38, 56, 48))
    p.drawRoundedRect(frame_rect.translated(12, 16), 28, 28)
    p.setBrush(QColor(255, 255, 255))
    p.setPen(QPen(_c(theme, "charcoal"), 6))
    p.drawRoundedRect(frame_rect, 28, 28)

    inner = frame_rect.adjusted(14, 14, -14, -14)
    clip = QPainterPath()
    clip.addRoundedRect(inner, 18, 18)
    p.setClipPath(clip)
    scaled = hero_image.scaled(
        int(inner.width()),
        int(inner.height()),
        Qt.KeepAspectRatioByExpanding,
        Qt.SmoothTransformation,
    )
    sx = max(0, (scaled.width() - int(inner.width())) // 2)
    sy = max(0, (scaled.height() - int(inner.height())) // 2)
    p.drawImage(inner, scaled, QRectF(sx, sy, inner.width(), inner.height()))
    p.restore()

    # Left panel: EP sticker + giant readable title
    ep_rect = QRectF(56, 62, 180, 62)
    p.setPen(QPen(_c(theme, "charcoal"), 5))
    p.setBrush(_c(theme, "butter"))
    p.drawRoundedRect(ep_rect, 31, 31)
    p.setFont(_font(28, bold=True))
    p.setPen(_c(theme, "charcoal"))
    p.drawText(ep_rect, Qt.AlignCenter, badge_text or f"EP {ep_num:02d}")

    logo_path = ROOT / "pixelref" / "resources" / "logo_256.png"
    if logo_path.exists():
        p.drawImage(QRectF(255, 58, 70, 70), QImage(str(logo_path)))

    title_font = _font(52, bold=True)
    for tsize in range(52, 30, -2):
        title_font = _font(tsize, bold=True)
        p.setFont(title_font)
        if (
            p.boundingRect(QRectF(0, 0, 430, 400), Qt.AlignLeft | Qt.AlignTop | Qt.TextWordWrap, title).height()
            <= 285
        ):
            break
    p.setFont(title_font)
    p.drawText(QRectF(56, 152, 430, 295), Qt.AlignLeft | Qt.AlignTop | Qt.TextWordWrap, title)

    sub_font = _font(20, bold=True)
    text_h = 0.0
    for fsize in range(20, 13, -1):
        sub_font = _font(fsize, bold=True)
        p.setFont(sub_font)
        text_h = p.boundingRect(
            QRectF(0, 0, 394, 400), Qt.AlignCenter | Qt.TextWordWrap, subtitle
        ).height()
        if text_h <= 108:
            break
    sub_rect = QRectF(56, 464, 430, max(92.0, min(144.0, text_h + 36.0)))
    p.setPen(QPen(_c(theme, "charcoal"), 4))
    p.setBrush(_c(theme, "mint"))
    p.drawRoundedRect(sub_rect, 24, 24)
    p.setFont(sub_font)
    p.setPen(_c(theme, "charcoal"))
    p.drawText(sub_rect.adjusted(18, 12, -18, -12), Qt.AlignCenter | Qt.TextWordWrap, subtitle)

    _draw_mascot_cat(p, 1145, 590, 190, theme)
    _draw_sparkle(p, 520, 82, 24, _c(theme, "berry"))
    _draw_sparkle(p, 495, 620, 20, _c(theme, "butter"))
    p.end()

    out_path.parent.mkdir(parents=True, exist_ok=True)
    thumb.save(str(out_path))
    return out_path


def render_christmas_thumbnail(
    badge: str,
    headline: str,
    tagline: str,
    stickers: list[dict[str, Any]],
    out_path: Path,
    theme: dict[str, str] | None = None,
) -> Path:
    """A festive 1280x720 thumbnail: snowy night, a few big words and the episode's own pictures.

    Each sticker is ``{asset, at: [x, y] centre, width, angle}``, drawn in order.
    """
    theme = theme or DEFAULT_THEME
    w, h = 1280, 720
    thumb = QImage(w, h, QImage.Format_ARGB32)
    p = QPainter(thumb)
    p.setRenderHint(QPainter.Antialiasing, True)
    p.setRenderHint(QPainter.SmoothPixmapTransform, True)
    _draw_christmas_bg(p, w, h, 0.45)

    glow = QRadialGradient(QPointF(905, 380), 430)
    glow.setColorAt(0.0, QColor(255, 214, 120, 150))
    glow.setColorAt(1.0, QColor(255, 214, 120, 0))
    p.fillRect(0, 0, w, h, glow)

    lights = _garland(0.45)
    if lights is not None:
        for i in range(2):
            p.drawImage(QRectF(w * i / 2.0 - 6, -6, w / 2.0 + 12, (w / 2.0 + 12) * lights.height() / lights.width()), lights)

    for spec in stickers:
        image = QImage(str(ASSETS_DIR / str(spec["asset"])))
        if image.isNull():
            raise FileNotFoundError(f"Thumbnail sticker not found: {spec['asset']}")
        width = float(spec["width"])
        height = width * image.height() / image.width()
        p.save()
        p.translate(*(float(v) for v in spec["at"]))
        p.rotate(float(spec.get("angle", 0.0)))
        p.drawImage(QRectF(-width / 2, -height / 2, width, height), image)
        p.restore()

    ep_rect = QRectF(56, 122, 180, 62)
    p.setPen(QPen(_c(theme, "charcoal"), 5))
    p.setBrush(_c(theme, "butter"))
    p.drawRoundedRect(ep_rect, 31, 31)
    p.setFont(_font(28, bold=True))
    p.setPen(_c(theme, "charcoal"))
    p.drawText(ep_rect, Qt.AlignCenter, badge)
    logo_path = ROOT / "pixelref" / "resources" / "logo_256.png"
    if logo_path.exists():
        p.drawImage(QRectF(255, 118, 70, 70), QImage(str(logo_path)))

    # Outlined headline: readable at phone size over any background.
    y = 204.0
    lines = headline.split("\n")
    size = 84
    while size > 40 and max(QFontMetrics(_font(size, bold=True)).horizontalAdvance(line) for line in lines) > 600:
        size -= 2
    font = _font(size, bold=True)
    fm = QFontMetrics(font)
    for line in lines:
        text = QPainterPath()
        text.setFillRule(Qt.WindingFill)  # letters with overlapping strokes stay solid
        text.addText(QPointF(56, y + fm.ascent()), font, line)
        outline = QPen(QColor("#10263A"), 18)
        outline.setJoinStyle(Qt.RoundJoin)
        p.strokePath(text, outline)
        p.fillPath(text, QColor("#FFF8F0"))
        y += fm.height() * 0.98

    if tagline:
        p.setFont(_font(30, bold=True))
        tag = QRectF(56, y + 26, QFontMetrics(p.font()).horizontalAdvance(tagline) + 60, 70)
        p.setPen(QPen(_c(theme, "charcoal"), 5))
        p.setBrush(QColor("#D6404F"))
        p.drawRoundedRect(tag, 35, 35)
        p.setPen(QColor("#FFFFFF"))
        p.drawText(tag, Qt.AlignCenter, tagline)

    _draw_mascot_cat(p, 1160, 584, 190, theme, santa=True)
    p.end()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    thumb.save(str(out_path))
    return out_path


def paint_overlays(
    frame: QImage,
    *,
    cursor_pos: tuple[float, float] | None = None,
    cursor_style: str = "arrow",
    drag_ghost: dict[str, Any] | None = None,
    flip_effect: dict[str, Any] | None = None,
    lock_badge: dict[str, Any] | None = None,
    click_ripple_t: float | None = None,
    keycap_text: str = "",
    keycap_alpha: float = 0.0,
    keycap_pulse_t: float | None = None,
    spotlight_rect: QRectF | None = None,
    spotlight_label: str = "",
    pulse_point: dict[str, Any] | None = None,
    theme: dict[str, str] | None = None,
) -> QImage:
    """Draw cute virtual cursor, click sparkles, keycap pill HUD and spotlight callouts."""
    theme = theme or DEFAULT_THEME
    p = QPainter(frame)
    p.setRenderHint(QPainter.Antialiasing, True)

    # 1. Spotlight highlight around a UI widget or picture
    if spotlight_rect is not None and spotlight_rect.isValid():
        pad = 8.0
        r = spotlight_rect.adjusted(-pad, -pad, pad, pad)
        glow_pen = QPen(_c(theme, "butter", 230), 6)
        p.setPen(glow_pen)
        p.setBrush(_c(theme, "butter", 28))
        p.drawRoundedRect(r, 14, 14)

        if spotlight_label:
            lf = _font(18, bold=True)
            p.setFont(lf)
            fm = QFontMetrics(lf)
            lw = fm.horizontalAdvance(spotlight_label) + 30
            lh = 36
            lx = max(16.0, min(frame.width() - lw - 16.0, r.center().x() - lw / 2))
            ly = r.top() - lh - 10 if r.top() > lh + 24 else r.bottom() + 10
            tag_rect = QRectF(lx, ly, lw, lh)
            p.setPen(QPen(_c(theme, "charcoal"), 3))
            p.setBrush(_c(theme, "butter"))
            p.drawRoundedRect(tag_rect, 18, 18)
            p.setPen(_c(theme, "charcoal"))
            p.drawText(tag_rect, Qt.AlignCenter, spotlight_label)

    # 1b. Flashing / pulsing target ring (e.g., Vanishing Point beacon)
    if pulse_point is not None and pulse_point.get("pos") is not None:
        px, py = pulse_point["pos"]
        phase = float(pulse_point.get("phase", 0.0))
        pulse = 0.5 + 0.5 * math.sin(phase * 2.0 * math.pi)
        outer_r = 16.0 + 18.0 * pulse
        inner_r = 9.0 + 6.0 * (1.0 - pulse)
        p.save()
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(_c(theme, "berry", int(90 + 160 * (1.0 - pulse))), 4.0))
        p.drawEllipse(QPointF(px, py), outer_r, outer_r)
        p.setPen(QPen(_c(theme, "butter", int(180 + 75 * pulse)), 3.0))
        p.setBrush(_c(theme, "butter", int(35 + 45 * pulse)))
        p.drawEllipse(QPointF(px, py), inner_r, inner_r)
        lbl = str(pulse_point.get("label", ""))
        if lbl:
            lf = _font(14, bold=True)
            p.setFont(lf)
            fm = QFontMetrics(lf)
            lw = fm.horizontalAdvance(lbl) + 22
            lh = 28
            tag_rect = QRectF(
                round(max(12.0, min(frame.width() - lw - 12.0, px - lw / 2.0))),
                round(max(12.0, py - 40.0 - lh - 6.0)),
                lw,
                lh,
            )
            p.setPen(QPen(_c(theme, "charcoal"), 2.0))
            p.setBrush(_c(theme, "butter"))
            p.drawRoundedRect(tag_rect, 14, 14)
            p.setPen(_c(theme, "charcoal"))
            p.drawText(tag_rect, Qt.AlignCenter, lbl)
        p.restore()

    # 2. Keycap HUD pill (bottom-center)
    if keycap_text and keycap_alpha > 0.02:
        p.save()
        p.setOpacity(max(0.0, min(1.0, keycap_alpha)))
        kf = _font(24, bold=True)
        p.setFont(kf)
        fm = QFontMetrics(kf)
        parts = [part.strip() for part in keycap_text.split("+")] if "+" in keycap_text else [keycap_text]
        widths = [max(46, fm.horizontalAdvance(part) + 28) for part in parts]
        plus_w = 24
        total_w = sum(widths) + (len(parts) - 1) * plus_w + 36
        pill_h = 62
        px = (frame.width() - total_w) / 2.0
        py = frame.height() - pill_h - 44.0

        pill_rect = QRectF(px, py, total_w, pill_h)
        pulse_ease = 0.0
        if keycap_pulse_t is not None and 0.0 <= keycap_pulse_t <= 1.0:
            pulse_ease = math.sin(keycap_pulse_t * math.pi)
            pc = pill_rect.center()
            sc = 1.0 + 0.06 * pulse_ease
            p.translate(pc.x(), pc.y())
            p.scale(sc, sc)
            p.translate(-pc.x(), -pc.y())
            glow_pen = QPen(_c(theme, "butter", int(230 * pulse_ease)), 6.0)
            p.setPen(glow_pen)
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(pill_rect.adjusted(-5, -5, 5, 5), 35, 35)

        p.setPen(Qt.NoPen)
        p.setBrush(QColor(25, 20, 32, 180))
        p.drawRoundedRect(pill_rect.translated(0, 4), 31, 31)
        p.setPen(QPen(_c(theme, "butter" if pulse_ease > 0.2 else "peach"), 3.0 + 1.5 * pulse_ease))
        p.setBrush(_c(theme, "cream", 248))
        p.drawRoundedRect(pill_rect, 31, 31)

        cur_x = px + 18
        for idx, (part, kw) in enumerate(zip(parts, widths)):
            krect = QRectF(cur_x, py + 10, kw, pill_h - 20)
            p.setPen(QPen(_c(theme, "charcoal"), 2.5))
            p.setBrush(_c(theme, "butter") if idx == 0 else QColor(255, 255, 255))
            p.drawRoundedRect(krect, 12, 12)
            p.setPen(_c(theme, "charcoal"))
            p.drawText(krect, Qt.AlignCenter, part)
            cur_x += kw
            if idx < len(parts) - 1:
                p.drawText(QRectF(cur_x, py + 8, plus_w, pill_h - 16), Qt.AlignCenter, "+")
                cur_x += plus_w
        p.restore()

    # 2.5 Ghost drag-and-drop preview card (drawn beneath ripple and grabbing hand)
    if drag_ghost is not None and drag_ghost.get("image") is not None:
        g_pos = drag_ghost.get("pos") or cursor_pos
        if g_pos is not None:
            gx, gy = g_pos
            gw = float(drag_ghost.get("width", 220.0))
            gh = float(drag_ghost.get("height", 160.0))
            g_op = max(0.1, min(1.0, float(drag_ghost.get("opacity", 0.76))))
            g_label = str(drag_ghost.get("label", ""))
            g_img = drag_ghost["image"]
            card_rect = QRectF(gx - gw * 0.5, gy - gh * 0.25, gw, gh)

            p.save()
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(18, 15, 24, int(115 * g_op)))
            p.drawRoundedRect(card_rect.translated(8, 12), 14, 14)

            p.save()
            p.setOpacity(g_op)
            clip = QPainterPath()
            clip.addRoundedRect(card_rect, 14, 14)
            p.setClipPath(clip)
            scaled = g_img.scaled(
                max(1, int(round(gw))),
                max(1, int(round(gh))),
                Qt.KeepAspectRatioByExpanding,
                Qt.SmoothTransformation,
            )
            p.drawImage(card_rect, scaled)
            p.restore()

            dash_pen = QPen(_c(theme, "butter", 240), 3.5, Qt.DashLine)
            dash_pen.setJoinStyle(Qt.RoundJoin)
            p.setPen(dash_pen)
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(card_rect, 14, 14)

            if g_label:
                bf = _font(15, bold=True)
                p.setFont(bf)
                fm = QFontMetrics(bf)
                bw = min(gw + 40.0, fm.horizontalAdvance(g_label) + 46.0)
                bh = 30.0
                bx = card_rect.center().x() - bw * 0.5
                by = card_rect.bottom() - bh - 10.0
                badge_rect = QRectF(bx, by, bw, bh)
                p.setPen(QPen(_c(theme, "charcoal"), 2.2))
                p.setBrush(_c(theme, "cream", 242))
                p.drawRoundedRect(badge_rect, 15, 15)

                plus_r = 9.0
                plus_cx = bx + 16.0
                plus_cy = badge_rect.center().y()
                p.setPen(Qt.NoPen)
                p.setBrush(_c(theme, "mint"))
                p.drawEllipse(QPointF(plus_cx, plus_cy), plus_r, plus_r)
                p.setPen(QPen(_c(theme, "charcoal"), 2.2, Qt.SolidLine, Qt.RoundCap))
                p.drawLine(QPointF(plus_cx - 4.0, plus_cy), QPointF(plus_cx + 4.0, plus_cy))
                p.drawLine(QPointF(plus_cx, plus_cy - 4.0), QPointF(plus_cx, plus_cy + 4.0))

                p.setPen(_c(theme, "charcoal"))
                text_rect = QRectF(bx + 28.0, by, bw - 36.0, bh)
                p.drawText(text_rect, Qt.AlignVCenter | Qt.AlignLeft, g_label)
            p.restore()

    # 2.6 Flip mirror axis & directional arrows visual cue
    if flip_effect is not None and flip_effect.get("rect") is not None:
        fr: QRectF = flip_effect["rect"]
        ft = max(0.0, min(1.0, float(flip_effect.get("t", 0.5))))
        f_alpha = int(235 * (1.0 - ft * 0.82))
        axis = str(flip_effect.get("axis", "h"))
        if fr.isValid() and f_alpha > 10:
            p.save()
            cx_f, cy_f = fr.center().x(), fr.center().y()
            axis_pen = QPen(_c(theme, "mint", f_alpha), 4.0, Qt.DashLine)
            axis_pen.setCapStyle(Qt.RoundCap)
            p.setPen(axis_pen)
            if axis == "h":
                p.drawLine(QPointF(cx_f, fr.top() - 18.0), QPointF(cx_f, fr.bottom() + 18.0))
                arrow_y = cy_f
                span = min(70.0, fr.width() * 0.28)
                p.setPen(QPen(_c(theme, "butter", f_alpha), 4.5, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
                for sgn in (-1.0, 1.0):
                    p.drawLine(QPointF(cx_f + sgn * 14.0, arrow_y), QPointF(cx_f + sgn * span, arrow_y))
                    tip_x = cx_f + sgn * span
                    p.drawLine(QPointF(tip_x, arrow_y), QPointF(tip_x - sgn * 12.0, arrow_y - 9.0))
                    p.drawLine(QPointF(tip_x, arrow_y), QPointF(tip_x - sgn * 12.0, arrow_y + 9.0))
            else:
                p.drawLine(QPointF(fr.left() - 18.0, cy_f), QPointF(fr.right() + 18.0, cy_f))
                arrow_x = cx_f
                span = min(70.0, fr.height() * 0.28)
                p.setPen(QPen(_c(theme, "butter", f_alpha), 4.5, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
                for sgn in (-1.0, 1.0):
                    p.drawLine(QPointF(arrow_x, cy_f + sgn * 14.0), QPointF(arrow_x, cy_f + sgn * span))
                    tip_y = cy_f + sgn * span
                    p.drawLine(QPointF(arrow_x, tip_y), QPointF(arrow_x - 9.0, tip_y - sgn * 12.0))
                    p.drawLine(QPointF(arrow_x, tip_y), QPointF(arrow_x + 9.0, tip_y - sgn * 12.0))
            p.restore()

    # 3. Click ripple + sparkles
    if cursor_pos is not None and click_ripple_t is not None and 0.0 <= click_ripple_t <= 1.0:
        cx, cy = cursor_pos
        rad = 10.0 + click_ripple_t * 36.0
        alpha = int(220 * (1.0 - click_ripple_t))
        p.setPen(QPen(_c(theme, "berry", alpha), 4.0))
        p.setBrush(_c(theme, "peach", alpha // 3))
        p.drawEllipse(QPointF(cx, cy), rad, rad)
        for ang in (0.4, 2.2, 4.1):
            sx = cx + math.cos(ang + click_ripple_t) * (rad + 6)
            sy = cy + math.sin(ang + click_ripple_t) * (rad + 6)
            _draw_sparkle(p, sx, sy, 6.0 * (1.0 - click_ripple_t * 0.5), _c(theme, "butter", alpha))

    # 4. Crisp, high-visibility rounded cursor (arrow or closed grabbing hand)
    if cursor_pos is not None:
        cx, cy = cursor_pos
        if cursor_style == "grab":
            # Subtle grab ring + closed hand gripping the canvas 1:1
            p.save()
            p.setPen(QPen(_c(theme, "peach", 180), 3.0))
            p.setBrush(_c(theme, "peach", 42))
            p.drawEllipse(QPointF(cx, cy), 22.0, 22.0)

            p.translate(cx, cy)
            hand = QPainterPath()
            hand.moveTo(-10, 4)
            hand.quadTo(-16, 2, -16, -3)
            hand.quadTo(-15, -7, -10, -6)
            hand.lineTo(-10, -10)
            hand.quadTo(-7, -14, -4, -11)
            hand.quadTo(-1, -15, 2, -11)
            hand.quadTo(5, -14, 8, -10)
            hand.quadTo(12, -12, 13, -7)
            hand.lineTo(13, 4)
            hand.quadTo(12, 12, 4, 13)
            hand.lineTo(-4, 13)
            hand.quadTo(-10, 12, -10, 4)
            hand.closeSubpath()

            p.setPen(Qt.NoPen)
            p.setBrush(QColor(25, 20, 32, 95))
            p.save()
            p.translate(2, 3)
            p.drawPath(hand)
            p.restore()

            pen = QPen(_c(theme, "charcoal"), 3.0)
            pen.setJoinStyle(Qt.RoundJoin)
            pen.setCapStyle(Qt.RoundCap)
            p.setPen(pen)
            p.setBrush(_c(theme, "cream"))
            p.drawPath(hand)

            # Knuckle and thumb crease lines
            crease = QPen(_c(theme, "charcoal"), 2.2)
            crease.setCapStyle(Qt.RoundCap)
            p.setPen(crease)
            p.drawLine(QPointF(-4, -10), QPointF(-4, -3))
            p.drawLine(QPointF(2, -10), QPointF(2, -3))
            p.drawLine(QPointF(8, -9), QPointF(8, -3))
            p.drawLine(QPointF(-10, -5), QPointF(-8, 1))
            p.restore()
        elif cursor_style == "rotate":
            # Curved double-headed rotation arrow cursor
            p.save()
            p.setPen(QPen(_c(theme, "butter", 190), 3.0))
            p.setBrush(_c(theme, "butter", 38))
            p.drawEllipse(QPointF(cx, cy), 22.0, 22.0)

            p.translate(cx, cy)
            for dx_s, dy_s, col, w_pen in (
                (2.0, 3.0, QColor(25, 20, 32, 95), 6.5),
                (0.0, 0.0, _c(theme, "charcoal"), 6.5),
                (0.0, 0.0, _c(theme, "cream"), 3.2),
            ):
                p.save()
                p.translate(dx_s, dy_s)
                pen = QPen(col, w_pen, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
                p.setPen(pen)
                p.setBrush(Qt.NoBrush)
                p.drawArc(QRectF(-12, -12, 24, 24), -25 * 16, 235 * 16)
                p.setBrush(col)
                p.setPen(QPen(col, 1.5, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
                p.drawPolygon(QPolygonF([QPointF(14, 1), QPointF(7, 5), QPointF(12, 10)]))
                p.drawPolygon(QPolygonF([QPointF(-14, 2), QPointF(-13, 10), QPointF(-7, 6)]))
                p.restore()
            p.restore()
        else:
            p.save()
            p.translate(cx, cy)
            arrow = QPainterPath()
            arrow.moveTo(0, 0)
            arrow.lineTo(0, 29)
            arrow.lineTo(8, 22)
            arrow.lineTo(15, 34)
            arrow.lineTo(20, 31)
            arrow.lineTo(13, 19)
            arrow.lineTo(23, 18)
            arrow.closeSubpath()

            p.setPen(Qt.NoPen)
            p.setBrush(QColor(25, 20, 32, 95))
            p.save()
            p.translate(2, 3)
            p.drawPath(arrow)
            p.restore()

            pen = QPen(_c(theme, "charcoal"), 3.0)
            pen.setJoinStyle(Qt.RoundJoin)
            p.setPen(pen)
            p.setBrush(_c(theme, "cream"))
            p.drawPath(arrow)
            p.restore()

    # 5. Lock feedback pill near cursor when trying to move a locked picture
    if lock_badge is not None and lock_badge.get("text"):
        b_pos = lock_badge.get("pos") or cursor_pos
        bt = max(0.0, min(1.0, float(lock_badge.get("t", 0.3))))
        b_alpha = int(245 * (1.0 - max(0.0, bt - 0.65) / 0.35))
        if b_pos is not None and b_alpha > 10:
            p.save()
            p.setOpacity(b_alpha / 255.0)
            bx_c, by_c = b_pos
            lbl = str(lock_badge["text"])
            bf = _font(16, bold=True)
            p.setFont(bf)
            fm = QFontMetrics(bf)
            bw = fm.horizontalAdvance(lbl) + 32.0
            bh = 34.0
            bx_pill = min(frame.width() - bw - 12.0, bx_c + 34.0)
            by_pill = max(12.0, by_c - 48.0)
            brect = QRectF(bx_pill, by_pill, bw, bh)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(25, 20, 32, 140))
            p.drawRoundedRect(brect.translated(2, 3), 17, 17)
            p.setPen(QPen(_c(theme, "charcoal"), 2.5))
            p.setBrush(_c(theme, "peach"))
            p.drawRoundedRect(brect, 17, 17)
            p.setPen(_c(theme, "charcoal"))
            p.drawText(brect, Qt.AlignCenter, lbl)
            p.restore()

    p.end()
    return frame
