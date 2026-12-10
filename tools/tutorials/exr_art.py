"""Procedural multi-layer OpenEXR lookdev pack for pixelRef AOV contact sheet tutorials.

Generates 3 distinct 1024x576 half-float multi-layer EXR assets (Copper, Jade, Obsidian)
containing Beauty (RGBA), Diffuse, Specular, Normal (RGB), and Camera Z-Depth (Z) passes,
plus a companion ``separate_aovs/`` folder and ready-to-run batch/grid manifests.
"""

from __future__ import annotations

import csv
import json
import math
import struct
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from . import ASSETS_DIR

AOV_PACK_DIR = ASSETS_DIR / "aov_pack"
EXR_WIDTH = 1024
EXR_HEIGHT = 576

# Standard X-Rite / Macbeth ColorChecker Classic 24 patches (sRGB 0..255, 4 rows x 6 cols)
MACBETH_SRGB_24: tuple[tuple[int, int, int], ...] = (
    # Row 1: natural tones
    (115, 82, 68), (194, 150, 130), (98, 122, 157), (87, 108, 67), (133, 128, 177), (103, 189, 170),
    # Row 2: chromatic secondary tones
    (214, 126, 44), (80, 91, 166), (193, 90, 99), (94, 60, 108), (157, 188, 64), (224, 163, 46),
    # Row 3: primaries & CMY
    (56, 61, 150), (70, 148, 73), (175, 54, 60), (231, 199, 31), (187, 86, 149), (8, 133, 161),
    # Row 4: neutral greyscale ramp
    (243, 243, 242), (200, 200, 200), (160, 160, 160), (122, 122, 121), (85, 85, 85), (52, 52, 52),
)

_SRGB_TO_ACESCG = np.array(
    [
        [0.613097, 0.339523, 0.047379],
        [0.070194, 0.916354, 0.013452],
        [0.020616, 0.109570, 0.869815],
    ],
    dtype=np.float32,
)


def _srgb_to_linear(u8_rgb: np.ndarray) -> np.ndarray:
    c = u8_rgb.astype(np.float32) / 255.0
    return np.where(c <= 0.04045, c / 12.92, np.power((c + 0.055) / 1.055, 2.4)).astype(np.float32)


MACBETH_ACESCG_24: np.ndarray = (_srgb_to_linear(np.array(MACBETH_SRGB_24, dtype=np.uint8)) @ _SRGB_TO_ACESCG.T).reshape(
    4, 6, 3
)


def _write_png_rgba(path: Path, rgba: np.ndarray) -> None:
    """Write a lossless sRGB RGBA uint8 image without requiring a Qt display."""
    h, w, c = rgba.shape
    assert c == 4 and rgba.dtype == np.uint8
    raw = b"".join(b"\x00" + rgba[y].tobytes() for y in range(h))

    def _chunk(tag: bytes, payload: bytes) -> bytes:
        crc = zlib.crc32(tag + payload) & 0xFFFFFFFF
        return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)
    png_bytes = b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", zlib.compress(raw, 6)) + _chunk(b"IEND", b"")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(png_bytes)


def ensure_macbeth_chart(out_dir: Path | None = None, *, force: bool = False) -> Path:
    """Write a clean 600x400 sRGB 24-patch Macbeth ColorChecker reference chart PNG."""
    dest = (out_dir or AOV_PACK_DIR) / "macbeth_chart.png"
    if not force and dest.exists() and dest.stat().st_size > 1_000:
        return dest
    w, h = 600, 400
    img = np.empty((h, w, 4), dtype=np.uint8)
    img[..., 0], img[..., 1], img[..., 2], img[..., 3] = 22, 24, 30, 255
    pad_x, pad_y = 24, 24
    cell_w = (w - 2 * pad_x) / 6.0
    cell_h = (h - 2 * pad_y) / 4.0
    gap = 6
    patches = np.array(MACBETH_SRGB_24, dtype=np.uint8).reshape(4, 6, 3)
    for r in range(4):
        for c_idx in range(6):
            x0 = int(round(pad_x + c_idx * cell_w + gap))
            x1 = int(round(pad_x + (c_idx + 1) * cell_w - gap))
            y0 = int(round(pad_y + r * cell_h + gap))
            y1 = int(round(pad_y + (r + 1) * cell_h - gap))
            img[y0:y1, x0:x1, :3] = patches[r, c_idx]
    _write_png_rgba(dest, img)
    return dest


@dataclass(frozen=True)
class LookdevAssetSpec:
    slug: str
    filename: str
    asset_name: str
    version: str
    artist: str
    notes: str
    base_color: tuple[float, float, float]
    spec_color: tuple[float, float, float]
    rim_color: tuple[float, float, float]
    roughness: float
    metallic: float
    subsurface: float
    relief_style: str
    hero_center: tuple[float, float, float]
    hero_radius: float
    chart_center: tuple[float, float, float]
    chart_yaw_deg: float
    satellites: tuple[tuple[tuple[float, float, float], float, tuple[float, float, float], float], ...]
    key_dir: tuple[float, float, float]
    rim_dir: tuple[float, float, float]
    key_intensity: float
    bg_tint: tuple[float, float, float]
    has_plinth: bool = False
    has_monolith: bool = False


def _fibonacci_normals(count: int = 42) -> np.ndarray:
    golden = (1.0 + math.sqrt(5.0)) / 2.0
    dirs = []
    for i in range(count):
        y = 1.0 - (2.0 * (i + 0.5)) / count
        r = math.sqrt(max(0.0, 1.0 - y * y))
        phi = 2.0 * math.pi * (i / golden)
        dirs.append((math.cos(phi) * r, y, math.sin(phi) * r))
    arr = np.array(dirs, dtype=np.float32)
    return arr / np.maximum(np.linalg.norm(arr, axis=-1, keepdims=True), 1e-6)


_FACET_NORMALS = _fibonacci_normals(42)


LOOKDEV_SPECS: tuple[LookdevAssetSpec, ...] = (
    LookdevAssetSpec(
        slug="copper_v003",
        filename="orb_copper_v003.exr",
        asset_name="Copper Orb",
        version="v003",
        artist="Maya Lin",
        notes="Lathed copper + right Macbeth chart · brushed anisotropic specular & horizontal relief",
        base_color=(0.80, 0.34, 0.14),
        spec_color=(1.00, 0.62, 0.34),
        rim_color=(0.40, 0.78, 1.45),
        roughness=0.26,
        metallic=0.88,
        subsurface=0.0,
        relief_style="lathe_ribs",
        hero_center=(-0.22, 0.08, 0.05),
        hero_radius=0.72,
        chart_center=(0.94, -0.22, 0.32),
        chart_yaw_deg=-22.0,
        satellites=(
            ((-0.98, -0.42, 1.00), 0.22, (0.48, 0.48, 0.50), 0.14),
            ((0.46, -0.34, -1.18), 0.30, (0.68, 0.44, 0.26), 0.32),
        ),
        key_dir=(-0.62, 0.72, 0.50),
        rim_dir=(0.75, 0.30, -0.58),
        key_intensity=3.6,
        bg_tint=(0.044, 0.048, 0.060),
    ),
    LookdevAssetSpec(
        slug="jade_v002",
        filename="orb_jade_v002.exr",
        asset_name="Jade Orb",
        version="v002",
        artist="Maya Lin",
        notes="Fluted emerald jade on plinth + left Macbeth chart · clearcoat ribbons & subsurface",
        base_color=(0.06, 0.50, 0.30),
        spec_color=(0.94, 1.00, 0.96),
        rim_color=(0.30, 1.55, 0.90),
        roughness=0.10,
        metallic=0.06,
        subsurface=0.48,
        relief_style="fluted_waves",
        hero_center=(0.24, 0.16, 0.45),
        hero_radius=0.64,
        chart_center=(-0.94, -0.24, 0.52),
        chart_yaw_deg=22.0,
        satellites=(
            ((-0.66, 0.40, -1.35), 0.28, (0.86, 0.76, 0.54), 0.18),
        ),
        key_dir=(0.56, 0.76, 0.52),
        rim_dir=(-0.74, 0.36, -0.56),
        key_intensity=4.4,
        bg_tint=(0.032, 0.056, 0.048),
        has_plinth=True,
    ),
    LookdevAssetSpec(
        slug="obsidian_v004",
        filename="orb_obsidian_v004.exr",
        asset_name="Obsidian Orb",
        version="v004",
        artist="Devon Park",
        notes="Faceted obsidian crystal + monolith & Macbeth chart · razor-sharp gold vs cyan reflections",
        base_color=(0.025, 0.028, 0.040),
        spec_color=(1.00, 0.84, 0.52),
        rim_color=(0.18, 0.98, 1.75),
        roughness=0.06,
        metallic=0.22,
        subsurface=0.02,
        relief_style="faceted_crystal",
        hero_center=(-0.06, 0.10, -0.26),
        hero_radius=0.74,
        chart_center=(0.94, -0.22, 0.62),
        chart_yaw_deg=-24.0,
        satellites=(
            ((-0.88, 0.36, 1.32), 0.20, (0.78, 0.82, 0.88), 0.06),
            ((-0.54, -0.38, -0.96), 0.26, (0.36, 0.38, 0.45), 0.20),
        ),
        key_dir=(0.68, 0.66, 0.48),
        rim_dir=(-0.78, 0.28, -0.55),
        key_intensity=5.0,
        bg_tint=(0.026, 0.030, 0.046),
        has_monolith=True,
    ),
)


def _normalize(v: np.ndarray) -> np.ndarray:
    norm = np.linalg.norm(v, axis=-1, keepdims=True)
    return v / np.maximum(norm, 1e-6)


def _ray_sphere(cam_pos: np.ndarray, rd: np.ndarray, center: tuple[float, float, float], r: float) -> np.ndarray:
    c = np.array(center, dtype=np.float32)
    oc = cam_pos - c
    b = np.sum(oc * rd, axis=-1)
    c_val = float(np.sum(oc * oc) - r * r)
    disc = b * b - c_val
    hit = disc > 0.0
    t = np.where(hit, -b - np.sqrt(np.maximum(disc, 0.0)), 1e6)
    return np.where(t > 0.0, t, 1e6)


def _ray_plinth(
    cam_pos: np.ndarray, rd: np.ndarray, cx: float, cz: float, y0: float, y1: float, r: float
) -> tuple[np.ndarray, np.ndarray]:
    ox = float(cam_pos[0] - cx)
    oz = float(cam_pos[2] - cz)
    dx, dy, dz = rd[..., 0], rd[..., 1], rd[..., 2]
    a = dx * dx + dz * dz
    b = ox * dx + oz * dz
    c_val = ox * ox + oz * oz - r * r
    disc = b * b - a * c_val
    valid_a = (a > 1e-6) & (disc > 0.0)
    t_side = np.where(valid_a, (-b - np.sqrt(np.maximum(disc, 0.0))) / np.where(valid_a, a, 1.0), 1e6)
    y_side = cam_pos[1] + t_side * dy
    t_side = np.where((t_side > 0.0) & (y_side >= y0) & (y_side <= y1), t_side, 1e6)
    px_s = cam_pos[0] + t_side * dx - cx
    pz_s = cam_pos[2] + t_side * dz - cz
    n_side = _normalize(np.stack([px_s, np.zeros_like(px_s), pz_s], axis=-1))

    t_cap = np.where(dy < -1e-4, (y1 - cam_pos[1]) / np.where(dy < -1e-4, dy, -1.0), 1e6)
    rx = cam_pos[0] + t_cap * dx - cx
    rz = cam_pos[2] + t_cap * dz - cz
    t_cap = np.where((t_cap > 0.0) & (rx * rx + rz * rz <= r * r), t_cap, 1e6)
    n_cap = np.broadcast_to(np.array([0.0, 1.0, 0.0], dtype=np.float32), n_side.shape)

    use_cap = t_cap < t_side
    t_out = np.minimum(t_side, t_cap)
    n_out = np.where(use_cap[..., None], n_cap, n_side)
    return t_out, n_out


def _ray_box(
    cam_pos: np.ndarray, rd: np.ndarray, bmin: tuple[float, float, float], bmax: tuple[float, float, float]
) -> tuple[np.ndarray, np.ndarray]:
    inv_d = 1.0 / np.where(np.abs(rd) > 1e-6, rd, 1e-6)
    t0 = (np.array(bmin, dtype=np.float32) - cam_pos) * inv_d
    t1 = (np.array(bmax, dtype=np.float32) - cam_pos) * inv_d
    tmin_v = np.minimum(t0, t1)
    tmax_v = np.maximum(t0, t1)
    tmin = np.max(tmin_v, axis=-1)
    tmax = np.min(tmax_v, axis=-1)
    hit = (tmax > np.maximum(tmin, 0.0)) & (tmin > 0.0)
    t_out = np.where(hit, tmin, 1e6)
    axis = np.argmax(tmin_v, axis=-1)
    sx = np.where(rd[..., 0] > 0.0, -1.0, 1.0)
    sy = np.where(rd[..., 1] > 0.0, -1.0, 1.0)
    sz = np.where(rd[..., 2] > 0.0, -1.0, 1.0)
    n_out = np.stack(
        [
            np.where(axis == 0, sx, 0.0),
            np.where(axis == 1, sy, 0.0),
            np.where(axis == 2, sz, 0.0),
        ],
        axis=-1,
    ).astype(np.float32)
    return t_out, n_out


def _ray_macbeth(
    cam_pos: np.ndarray,
    rd: np.ndarray,
    center: tuple[float, float, float],
    yaw_deg: float,
    w_world: float = 0.68,
    h_world: float = 0.46,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    yaw = math.radians(yaw_deg)
    pitch = math.radians(-8.0)
    u_axis = np.array([math.cos(yaw), 0.0, -math.sin(yaw)], dtype=np.float32)
    v_axis = _normalize(
        np.array([math.sin(yaw) * math.sin(pitch), math.cos(pitch), math.cos(yaw) * math.sin(pitch)], dtype=np.float32)
    )
    n_plane = _normalize(np.cross(u_axis, v_axis))
    if n_plane[2] < 0.0:
        n_plane = -n_plane

    c = np.array(center, dtype=np.float32)
    denom = np.sum(rd * n_plane, axis=-1)
    valid = denom < -1e-4
    t_q = np.where(valid, float(np.dot(c - cam_pos, n_plane)) / np.where(valid, denom, -1.0), 1e6)
    p_q = cam_pos + rd * t_q[..., None] - c
    lu = np.sum(p_q * u_axis, axis=-1) / (w_world * 0.5)
    lv = np.sum(p_q * v_axis, axis=-1) / (h_world * 0.5)
    inside = (t_q > 0.0) & (np.abs(lu) <= 1.0) & (np.abs(lv) <= 1.0)
    t_out = np.where(inside, t_q, 1e6)

    # Map normalized plane coords [-1..1] to dark bezel + 4x6 ACEScg Macbeth patches
    col_f = np.clip((lu + 0.88) / 1.76 * 6.0, 0.0, 5.999)
    row_f = np.clip((0.86 - lv) / 1.72 * 4.0, 0.0, 3.999)
    col_i = np.floor(col_f).astype(np.int32)
    row_i = np.floor(row_f).astype(np.int32)
    cell_u = col_f - col_i
    cell_v = row_f - row_i
    in_frame = (np.abs(lu) <= 0.88) & (np.abs(lv) <= 0.86)
    in_patch = in_frame & (cell_u > 0.12) & (cell_u < 0.88) & (cell_v > 0.14) & (cell_v < 0.86)

    patch_col = MACBETH_ACESCG_24[row_i, col_i]
    bezel = np.array([0.022, 0.024, 0.028], dtype=np.float32)
    chart_albedo = np.where(in_patch[..., None], patch_col, bezel)
    n_out = np.broadcast_to(n_plane, rd.shape).copy()
    return t_out, n_out, chart_albedo


def _render_lookdev_passes(
    spec: LookdevAssetSpec,
    width: int = EXR_WIDTH,
    height: int = EXR_HEIGHT,
) -> dict[str, np.ndarray]:
    """Synthesise scene-linear ACEScg lookdev passes (RGBA, diffuse, specular, normal, Z)."""
    aspect = width / float(height)
    xs = np.linspace(-aspect, aspect, width, dtype=np.float32)
    ys = np.linspace(1.0, -1.0, height, dtype=np.float32)
    gx, gy = np.meshgrid(xs, ys)

    cam_pos = np.array([0.0, 0.22, 3.2], dtype=np.float32)
    rd = _normalize(np.stack([gx * 0.48, gy * 0.48 - 0.06, np.full_like(gx, -1.0)], axis=-1))

    # Floor & studio backdrop wall
    floor_y = -0.64
    hit_fl = rd[..., 1] < -1e-4
    t_fl = np.where(hit_fl, (floor_y - cam_pos[1]) / np.where(hit_fl, rd[..., 1], -1.0), 1e6)
    t_fl = np.where((t_fl > 0.0) & (t_fl < 18.0), t_fl, 1e6)
    t_wall = np.where(rd[..., 2] < -1e-4, (-3.8 - cam_pos[2]) / np.minimum(rd[..., 2], -1e-4), 8.0)
    t_wall = np.clip(t_wall, 1.5, 8.0)

    # Surface IDs: 0=wall, 1=hero sphere, 2=satellites, 3=floor, 4=Macbeth chart, 5=plinth/monolith
    t_hit = np.minimum(t_fl, t_wall)
    surf = np.where(t_fl < t_wall, 3, 0)
    normal = np.where(
        surf[..., None] == 3,
        np.array([0.0, 1.0, 0.0], dtype=np.float32),
        np.array([0.0, 0.15, 0.988], dtype=np.float32),
    )
    extra_albedo = np.zeros_like(rd)
    extra_rough = np.full(rd.shape[:2], 0.55, dtype=np.float32)

    if spec.has_plinth:
        t_pl, n_pl = _ray_plinth(cam_pos, rd, spec.hero_center[0], spec.hero_center[2], floor_y, -0.40, 0.58)
        m = t_pl < t_hit
        t_hit = np.where(m, t_pl, t_hit)
        surf = np.where(m, 5, surf)
        normal = np.where(m[..., None], n_pl, normal)
        extra_albedo = np.where(m[..., None], np.array([0.24, 0.27, 0.29], dtype=np.float32), extra_albedo)
        extra_rough = np.where(m, 0.36, extra_rough)

    if spec.has_monolith:
        t_bx, n_bx = _ray_box(cam_pos, rd, (-1.48, floor_y, -2.05), (-1.04, 0.72, -1.62))
        m = t_bx < t_hit
        t_hit = np.where(m, t_bx, t_hit)
        surf = np.where(m, 5, surf)
        normal = np.where(m[..., None], n_bx, normal)
        extra_albedo = np.where(m[..., None], np.array([0.14, 0.16, 0.22], dtype=np.float32), extra_albedo)
        extra_rough = np.where(m, 0.20, extra_rough)

    for sat_c, sat_r, sat_col, sat_rough in spec.satellites:
        t_sat = _ray_sphere(cam_pos, rd, sat_c, sat_r)
        m = t_sat < t_hit
        if np.any(m):
            p_sat = cam_pos + rd * t_sat[..., None]
            n_sat = _normalize(p_sat - np.array(sat_c, dtype=np.float32))
            t_hit = np.where(m, t_sat, t_hit)
            surf = np.where(m, 2, surf)
            normal = np.where(m[..., None], n_sat, normal)
            extra_albedo = np.where(m[..., None], np.array(sat_col, dtype=np.float32), extra_albedo)
            extra_rough = np.where(m, sat_rough, extra_rough)

    # Macbeth ColorChecker chart (surface ID 4)
    t_mc, n_mc, mc_albedo = _ray_macbeth(cam_pos, rd, spec.chart_center, spec.chart_yaw_deg)
    m_mc = t_mc < t_hit
    t_hit = np.where(m_mc, t_mc, t_hit)
    surf = np.where(m_mc, 4, surf)
    normal = np.where(m_mc[..., None], n_mc, normal)
    extra_albedo = np.where(m_mc[..., None], mc_albedo, extra_albedo)
    extra_rough = np.where(m_mc, 0.85, extra_rough)

    # Hero sphere (surface ID 1) with vivid per-asset surface normal sculpting
    t_sph = _ray_sphere(cam_pos, rd, spec.hero_center, spec.hero_radius)
    m_sph = t_sph < t_hit
    t_hit = np.where(m_sph, t_sph, t_hit)
    surf = np.where(m_sph, 1, surf)

    pos = cam_pos + rd * t_hit[..., None]
    n_sph = _normalize(pos - np.array(spec.hero_center, dtype=np.float32))
    lat = np.arcsin(np.clip(n_sph[..., 1], -1.0, 1.0))
    lon = np.arctan2(n_sph[..., 2], n_sph[..., 0])

    if spec.relief_style == "lathe_ribs":
        # Bold horizontal machined lathe ribs -> strong striped Normal & broad brushed Specular
        ribs = 0.28 * np.sin(lat * 36.0) + 0.06 * np.sin(lon * 22.0) * np.cos(lat * 18.0)
        n_sph = _normalize(n_sph + np.stack([ribs * 0.25, ribs, -ribs * 0.2], axis=-1))
    elif spec.relief_style == "fluted_waves":
        # Bold vertical melon flutes -> unmistakable vertical Normal lobes & scalloped Specular
        flutes = 0.34 * np.sin(lon * 14.0) + 0.10 * np.sin(lat * 18.0 + lon * 6.0)
        n_sph = _normalize(n_sph + np.stack([flutes * 0.9, flutes * 0.3, -flutes * 0.6], axis=-1))
    elif spec.relief_style == "faceted_crystal":
        # Snap surface normal to nearest polyhedral Fibonacci facet -> flat-shaded crystal mosaic
        dots = np.einsum("hwc,fc->hwf", n_sph, _FACET_NORMALS)
        best = np.argmax(dots, axis=-1)
        n_sph = _FACET_NORMALS[best]

    normal = np.where(m_sph[..., None], n_sph, normal)
    view_dir = -rd

    l_key = _normalize(np.array(spec.key_dir, dtype=np.float32))
    l_rim = _normalize(np.array(spec.rim_dir, dtype=np.float32))
    l_fill = _normalize(np.array([0.25, 0.35, 0.88], dtype=np.float32))

    ndotl_key = np.clip(np.sum(normal * l_key, axis=-1), 0.0, 1.0)
    ndotl_rim = np.clip(np.sum(normal * l_rim, axis=-1), 0.0, 1.0)
    ndotl_fill = np.clip(np.sum(normal * l_fill, axis=-1), 0.0, 1.0)
    ndotv = np.clip(np.sum(normal * view_dir, axis=-1), 0.0, 1.0)

    # Floor contact shadows beneath hero sphere and Macbeth chart
    dist_hero = np.hypot(pos[..., 0] - spec.hero_center[0], pos[..., 2] - spec.hero_center[2])
    dist_chart = np.hypot(pos[..., 0] - spec.chart_center[0], pos[..., 2] - spec.chart_center[2])
    shadow = np.where(
        surf == 3,
        np.clip((dist_hero - 0.35) / 0.60, 0.14, 1.0) * np.clip((dist_chart - 0.22) / 0.36, 0.35, 1.0),
        1.0,
    )

    grid_x = np.abs(np.sin(pos[..., 0] * np.pi * 2.0)) < 0.035
    grid_z = np.abs(np.sin(pos[..., 2] * np.pi * 2.0)) < 0.035
    floor_grid = np.where((grid_x | grid_z) & (surf == 3), 1.38, 1.0)

    base_col = np.array(spec.base_color, dtype=np.float32)
    bg_col = np.array(spec.bg_tint, dtype=np.float32)
    floor_col = bg_col * 1.45 * floor_grid[..., None]

    albedo = np.where(
        surf[..., None] == 1,
        base_col,
        np.where((surf[..., None] == 2) | (surf[..., None] == 4) | (surf[..., None] == 5), extra_albedo,
                 np.where(surf[..., None] == 3, floor_col, bg_col)),
    )

    # Diffuse (Macbeth chart gets neutral D60-balanced matte lighting for true colour checking)
    diff_weight = np.where(surf == 1, max(0.08, 1.0 - spec.metallic * 0.85), 1.0)
    wrap = np.clip((np.sum(normal * l_key, axis=-1) + 0.45) / 1.45, 0.0, 1.0) * np.where(surf == 1, spec.subsurface, 0.0)
    key_col = np.array([1.05, 0.98, 0.92], dtype=np.float32) * (spec.key_intensity * 0.34)
    fill_col = np.array([0.42, 0.48, 0.56], dtype=np.float32) * 0.32
    rim_col = np.array(spec.rim_color, dtype=np.float32)

    scene_light = (
        ndotl_key[..., None] * key_col * shadow[..., None]
        + ndotl_fill[..., None] * fill_col
        + wrap[..., None] * base_col * 1.35
        + 0.038
    )
    chart_light = (0.48 + 0.56 * ndotl_fill[..., None])
    diffuse = np.where(surf[..., None] == 4, albedo * chart_light, albedo * diff_weight[..., None] * scene_light)

    # Specular
    h_key = _normalize(l_key + view_dir)
    h_rim = _normalize(l_rim + view_dir)
    r_eff = np.where(surf == 1, spec.roughness, extra_rough)
    shininess = np.clip(2.0 / (r_eff ** 2) - 2.0, 4.0, 520.0)

    ndoth_key = np.clip(np.sum(normal * h_key, axis=-1), 0.0, 1.0)
    ndoth_rim = np.clip(np.sum(normal * h_rim, axis=-1), 0.0, 1.0)
    fresnel = np.power(1.0 - ndotv, 4.0)

    spec_tint = np.where(
        surf[..., None] == 1,
        np.array(spec.spec_color, dtype=np.float32),
        np.where(surf[..., None] == 4, np.array([0.04, 0.04, 0.04], dtype=np.float32),
                 np.where((surf[..., None] == 2) | (surf[..., None] == 5), np.array([0.92, 0.94, 0.98], dtype=np.float32),
                          np.array([0.16, 0.18, 0.22], dtype=np.float32))),
    )

    refl = _normalize(rd - 2.0 * np.sum(rd * normal, axis=-1, keepdims=True) * normal)
    env_mask = np.where((surf == 1) | (surf == 2) | (surf == 5), 1.0, np.where(surf == 3, 0.06, 0.0))
    softbox = np.exp(-((refl[..., 0] + 0.42) ** 2 / 0.032 + (refl[..., 1] - 0.56) ** 2 / 0.024)) * env_mask
    softbox_2 = np.exp(-((refl[..., 0] - 0.52) ** 2 / 0.055 + (refl[..., 1] - 0.34) ** 2 / 0.075)) * env_mask * 0.48

    spec_key = np.power(ndoth_key, shininess) * (spec.key_intensity * 1.45) * shadow * np.where(surf == 0, 0.0, 1.0)
    spec_rim = (np.power(ndoth_rim, shininess * 0.42) * 0.85 + fresnel * 1.25 * ndotl_rim) * env_mask
    specular = spec_tint * (
        (spec_key + softbox * spec.key_intensity * 0.95 + softbox_2 * 1.25)[..., None]
        + spec_rim[..., None] * rim_col
    )

    beauty_rgb = np.clip(diffuse + specular, 0.0, 24.0)
    alpha = np.where(
        (surf == 1) | (surf == 2) | (surf == 4) | (surf == 5),
        1.0,
        np.where(surf == 3, np.clip(1.0 - t_hit / 10.0, 0.0, 0.45), 0.0),
    )

    rgba = np.concatenate([beauty_rgb, alpha[..., None]], axis=-1).astype(np.float16)
    diffuse_rgb = np.clip(diffuse, 0.0, 24.0).astype(np.float16)
    specular_rgb = np.clip(specular, 0.0, 24.0).astype(np.float16)
    normal_vis = np.clip(normal * 0.5 + 0.5, 0.0, 1.0).astype(np.float16)
    z_depth = np.clip(t_hit, 0.5, 8.0).astype(np.float16)

    return {
        "RGBA": rgba,
        "diffuse": diffuse_rgb,
        "specular": specular_rgb,
        "normal": normal_vis,
        "Z": z_depth,
    }


def _write_exr_file(path: Path, channels: dict[str, np.ndarray]) -> None:
    import OpenEXR

    path.parent.mkdir(parents=True, exist_ok=True)
    header = {"compression": OpenEXR.ZIP_COMPRESSION, "type": OpenEXR.scanlineimage}
    contiguous = {k: np.ascontiguousarray(v) for k, v in channels.items()}
    OpenEXR.File(header, contiguous).write(str(path))


def _write_multilayer_exr(path: Path, passes: dict[str, np.ndarray]) -> None:
    diff = passes["diffuse"]
    spec = passes["specular"]
    norm = passes["normal"]
    channels: dict[str, np.ndarray] = {
        "RGBA": passes["RGBA"],
        "diffuse.R": diff[..., 0],
        "diffuse.G": diff[..., 1],
        "diffuse.B": diff[..., 2],
        "specular.R": spec[..., 0],
        "specular.G": spec[..., 1],
        "specular.B": spec[..., 2],
        "normal.R": norm[..., 0],
        "normal.G": norm[..., 1],
        "normal.B": norm[..., 2],
        "Z": passes["Z"],
    }
    _write_exr_file(path, channels)


def _write_separate_aov_folder(folder: Path, spec: LookdevAssetSpec, passes: dict[str, np.ndarray]) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    alpha = passes["RGBA"][..., 3]

    def _pack_rgba(rgb: np.ndarray) -> np.ndarray:
        return np.concatenate([rgb, alpha[..., None]], axis=-1).astype(np.float16)

    # File names start with the template field names so "Fill from Folder..." auto-matches them.
    _write_exr_file(folder / "beauty.exr", {"RGBA": passes["RGBA"]})
    _write_exr_file(folder / "diffuse.exr", {"RGBA": _pack_rgba(passes["diffuse"])})
    _write_exr_file(folder / "specular.exr", {"RGBA": _pack_rgba(passes["specular"])})
    _write_exr_file(folder / "normal.exr", {"RGBA": _pack_rgba(passes["normal"])})
    _write_exr_file(folder / "depth.exr", {"Z": passes["Z"]})

    (folder / "Asset.txt").write_text(spec.asset_name, encoding="utf-8")
    (folder / "Version.txt").write_text(spec.version, encoding="utf-8")
    (folder / "Artist.txt").write_text(spec.artist, encoding="utf-8")
    (folder / "Notes.txt").write_text(spec.notes, encoding="utf-8")


def _write_manifests(pack_dir: Path) -> dict[str, Path]:
    # Multi-layer batch JSON: note we intentionally do NOT override colorspace in defaults,
    # so Beauty/Diffuse/Specular inherit the board's ACEScg default input while Normal/Depth
    # keep their slot-level Raw colorspace!
    sheets: list[dict[str, Any]] = []
    for spec in LOOKDEV_SPECS:
        sheets.append({
            "file": spec.slug,
            "Asset": spec.asset_name,
            "Version": spec.version,
            "Artist": spec.artist,
            "Notes": spec.notes,
            "Beauty": spec.filename,
            "Diffuse": spec.filename,
            "Specular": spec.filename,
            "Normal": spec.filename,
            "Depth": spec.filename,
        })

    batch_json = pack_dir / "lookdev_batch.json"
    batch_json.write_text(
        json.dumps({"defaults": {"fit": "contain"}, "sheets": sheets}, indent=2) + "\n",
        encoding="utf-8",
    )

    batch_csv = pack_dir / "lookdev_batch.csv"
    headers = ["File name", "Asset", "Version", "Artist", "Notes", "Beauty", "Diffuse", "Specular", "Normal", "Depth"]
    with batch_csv.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(headers)
        for s in sheets:
            writer.writerow([
                s["file"], s["Asset"], s["Version"], s["Artist"], s["Notes"],
                s["Beauty"], s["Diffuse"], s["Specular"], s["Normal"], s["Depth"],
            ])

    # Dynamic AOV Grid inputs JSON (for wf01_aov_grid.pxref)
    grid_json = pack_dir / "aov_grid_shot.json"
    grid_data = {
        "Shot": "Jade Orb  ·  v002  (Dynamic AOV Grid)",
        "AOVs": [
            {"image": "orb_jade_v002.exr", "name": "Beauty (ACEScg)", "layer": ""},
            {"image": "orb_jade_v002.exr", "name": "Diffuse (ACEScg)", "layer": "diffuse"},
            {"image": "orb_jade_v002.exr", "name": "Specular (ACEScg)", "layer": "specular"},
            {"image": "orb_jade_v002.exr", "name": "Normal (Raw)", "layer": "normal", "colorspace": "Raw"},
            {"image": "orb_jade_v002.exr", "name": "Z-Depth (Raw -2.5 EV)", "layer": "Z", "colorspace": "Raw", "exposure": -2.5},
        ],
    }
    grid_json.write_text(json.dumps(grid_data, indent=2) + "\n", encoding="utf-8")

    # Single-shot inputs JSON for quick Fill Template -> Load Inputs... demos
    jade_json = pack_dir / "jade_v002_inputs.json"
    jade_json.write_text(json.dumps(sheets[1], indent=2) + "\n", encoding="utf-8")

    return {
        "lookdev_batch_json": batch_json,
        "lookdev_batch_csv": batch_csv,
        "aov_grid_json": grid_json,
        "jade_inputs_json": jade_json,
    }


def ensure_aov_pack(force: bool = False, out_dir: Path | None = None) -> dict[str, Path]:
    """Ensure the procedural multi-layer EXR lookdev pack and manifests exist on disk."""
    pack_dir = out_dir or AOV_PACK_DIR
    pack_dir.mkdir(parents=True, exist_ok=True)
    separate_root = pack_dir / "separate_aovs"

    out: dict[str, Path] = {
        "pack_dir": pack_dir,
        "separate_aovs": separate_root,
        "macbeth_chart": ensure_macbeth_chart(pack_dir, force=force),
    }
    for spec in LOOKDEV_SPECS:
        exr_path = pack_dir / spec.filename
        sep_dir = separate_root / spec.slug
        sep_files = [sep_dir / f for f in ("beauty.exr", "diffuse.exr", "specular.exr", "normal.exr", "depth.exr", "Asset.txt")]
        need = force or not exr_path.exists() or any(not p.exists() for p in sep_files)
        if need:
            passes = _render_lookdev_passes(spec)
            if force or not exr_path.exists():
                _write_multilayer_exr(exr_path, passes)
            if force or any(not p.exists() for p in sep_files):
                _write_separate_aov_folder(sep_dir, spec, passes)
        out[spec.slug] = exr_path

    out.update(_write_manifests(pack_dir))
    return out
