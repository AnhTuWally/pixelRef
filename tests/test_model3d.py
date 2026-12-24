"""Tests for the model3d plugin: 3D mesh loaders (.obj/.mtl, .stl, .ply, .gltf/.glb, .abc),
built-in reference primitives, shading/lighting rendering, linked & embedded storage,
and interactive 3D View Mode on the canvas."""

from __future__ import annotations

import json
import struct
from pathlib import Path

from harness import make, tmp_dir
from PySide6.QtCore import QMimeData, QPointF, Qt, QUrl

from pixelref.builtins.model3d import PRIMITIVES, SHADING_MODES
from pixelref.builtins.model3d.items import Model3DItem
from pixelref.builtins.model3d.loader import parse_gltf, parse_obj, parse_ply, parse_stl
from pixelref.plugin_api import CommandError


def _write_sample_obj(folder: Path, name: str = "pyramid.obj", with_mtl: bool = False) -> Path:
    mtl_line = ""
    usemtl_line = ""
    if with_mtl:
        mtl_path = folder / "pyramid.mtl"
        mtl_path.write_text("newmtl RedClay\nKd 0.85 0.25 0.20\n", encoding="utf-8")
        mtl_line = "mtllib pyramid.mtl\n"
        usemtl_line = "usemtl RedClay\n"
    obj_text = (
        f"{mtl_line}"
        "v -1.0 -1.0 -1.0\n"
        "v  1.0 -1.0 -1.0\n"
        "v  1.0 -1.0  1.0\n"
        "v -1.0 -1.0  1.0\n"
        "v  0.0  1.2  0.0\n"
        f"{usemtl_line}"
        "f 1 2 5\n"
        "f 2 3 5\n"
        "f 3 4 5\n"
        "f 4 1 5\n"
        "f 4 3 2 1\n"
    )
    path = folder / name
    path.write_text(obj_text, encoding="utf-8")
    return path


def _make_binary_stl() -> bytes:
    header = b"Binary STL test".ljust(80, b"\0")
    # Two triangles
    tris = [
        ((0.0, 0.0, 1.0), (-1.0, -1.0, 0.0), (1.0, -1.0, 0.0), (0.0, 1.0, 0.0)),
        ((0.0, 1.0, 0.0), (-1.0, -1.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)),
    ]
    chunks = [header, struct.pack("<I", len(tris))]
    for n, v0, v1, v2 in tris:
        chunks.append(struct.pack("<12fH", *n, *v0, *v1, *v2, 0))
    return b"".join(chunks)


def _make_glb_bytes() -> bytes:
    # A tetrahedron in binary glTF 2.0 (.glb)
    positions = [
        -1.0, -1.0, -1.0,
        1.0, -1.0, -1.0,
        0.0, 1.0, -1.0,
        0.0, 0.0, 1.0,
    ]
    indices = [0, 1, 2, 0, 1, 3, 1, 2, 3, 2, 0, 3]
    pos_bytes = struct.pack(f"<{len(positions)}f", *positions)
    idx_bytes = struct.pack(f"<{len(indices)}H", *indices)
    bin_chunk = pos_bytes + idx_bytes
    while len(bin_chunk) % 4:
        bin_chunk += b"\x00"

    gltf_dict = {
        "asset": {"version": "2.0"},
        "scene": 0,
        "scenes": [{"nodes": [0]}],
        "nodes": [{"mesh": 0, "translation": [0.0, 0.5, 0.0]}],
        "materials": [{"pbrMetallicRoughness": {"baseColorFactor": [0.3, 0.7, 0.9, 1.0]}}],
        "meshes": [{
            "primitives": [{
                "attributes": {"POSITION": 0},
                "indices": 1,
                "material": 0,
                "mode": 4,
            }]
        }],
        "buffers": [{"byteLength": len(bin_chunk)}],
        "bufferViews": [
            {"buffer": 0, "byteOffset": 0, "byteLength": len(pos_bytes)},
            {"buffer": 0, "byteOffset": len(pos_bytes), "byteLength": len(idx_bytes)},
        ],
        "accessors": [
            {"bufferView": 0, "componentType": 5126, "count": 4, "type": "VEC3"},
            {"bufferView": 1, "componentType": 5123, "count": 12, "type": "SCALAR"},
        ],
    }
    json_bytes = json.dumps(gltf_dict, separators=(",", ":")).encode("utf-8")
    while len(json_bytes) % 4:
        json_bytes += b" "

    total_len = 12 + 8 + len(json_bytes) + 8 + len(bin_chunk)
    return (
        struct.pack("<3I", 0x46546C67, 2, total_len)
        + struct.pack("<2I", len(json_bytes), 0x4E4F534A) + json_bytes
        + struct.pack("<2I", len(bin_chunk), 0x004E4942) + bin_chunk
    )


def _file_mime(path: Path) -> QMimeData:
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(path))])
    return mime


def _non_transparent_pixels(image) -> int:
    from PySide6.QtGui import QImage

    alpha = image.convertToFormat(QImage.Format_Alpha8)
    data, stride = bytes(alpha.constBits()), alpha.bytesPerLine()
    return sum(alpha.width() // 2 + alpha.width() % 2 - data[y * stride:y * stride + alpha.width():2].count(0)
               for y in range(0, alpha.height(), 2))


def test_parsers_load_obj_stl_ply_and_glb():
    folder = tmp_dir()
    obj_path = _write_sample_obj(folder, with_mtl=True)
    obj_mesh = parse_obj(obj_path.read_bytes(), base_dir=folder)
    assert obj_mesh.vertex_count == 5
    assert obj_mesh.face_count == 6
    assert obj_mesh.face_colors is not None
    assert obj_mesh.face_colors[0][0] > 180  # RedClay from pyramid.mtl

    # ASCII & Binary STL
    ascii_stl = (
        b"solid tri\n"
        b"facet normal 0 0 1\nouter loop\n"
        b"vertex -1 -1 0\nvertex 1 -1 0\nvertex 0 1 0\n"
        b"endloop\nendfacet\nendsolid tri\n"
    )
    stl_ascii_mesh = parse_stl(ascii_stl)
    assert stl_ascii_mesh.vertex_count == 3 and stl_ascii_mesh.face_count == 1
    stl_bin_mesh = parse_stl(_make_binary_stl())
    assert stl_bin_mesh.vertex_count == 4 and stl_bin_mesh.face_count == 2

    # ASCII & Binary PLY
    ply_ascii = (
        b"ply\nformat ascii 1.0\n"
        b"element vertex 4\nproperty float x\nproperty float y\nproperty float z\n"
        b"property uchar red\nproperty uchar green\nproperty uchar blue\n"
        b"element face 2\nproperty list uchar int vertex_indices\nend_header\n"
        b"-1 -1 0 255 0 0\n1 -1 0 0 255 0\n0 1 0 0 0 255\n0 0 1 255 255 0\n"
        b"3 0 1 2\n3 0 1 3\n"
    )
    ply_mesh = parse_ply(ply_ascii)
    assert ply_mesh.vertex_count == 4 and ply_mesh.face_count == 2
    assert ply_mesh.face_colors is not None

    ply_bin_header = (
        b"ply\nformat binary_little_endian 1.0\n"
        b"element vertex 3\nproperty float x\nproperty float y\nproperty float z\n"
        b"element face 1\nproperty list uchar int vertex_indices\nend_header\n"
    )
    ply_bin_body = (
        struct.pack("<9f", -1.0, -1.0, 0.0, 1.0, -1.0, 0.0, 0.0, 1.0, 0.0)
        + struct.pack("<B3i", 3, 0, 1, 2)
    )
    ply_bin_mesh = parse_ply(ply_bin_header + ply_bin_body)
    assert ply_bin_mesh.vertex_count == 3 and ply_bin_mesh.face_count == 1

    # GLB
    glb_mesh = parse_gltf(_make_glb_bytes())
    assert glb_mesh.format_name == "GLB"
    assert glb_mesh.vertex_count == 4 and glb_mesh.face_count == 4
    assert glb_mesh.face_colors is not None


def test_primitives_and_shading_modes_render_distinct_images():
    h = make()
    try:
        for prim in PRIMITIVES:
            name = h.run("model3d.create_primitive", prim, [0.0, 0.0])
            h.refresh()
            item = h.item(name)
            assert isinstance(item, Model3DItem)
            assert not item.is_missing()
            img = item.rendered_image()
            assert not img.isNull()
            assert _non_transparent_pixels(img) > 50, f"primitive {prim} should render visible pixels"

        # Test all shading modes + wireframe overlay + lighting + camera orbit on Loomis Head
        head = h.run("model3d.create_primitive", "loomis_head", [0.0, 0.0])
        h.refresh()
        item = h.item(head)
        studio_img = item.rendered_image().copy()
        shots = {}
        for mode in SHADING_MODES:
            h.run("model3d.set_shading", mode, [head])
            h.refresh()
            img = shots[mode] = h.item(head).rendered_image().copy()
            assert _non_transparent_pixels(img) > 20, f"shading {mode} should draw pixels"
        same = [(a, b) for a in shots for b in shots if a < b and shots[a] == shots[b]]
        assert not same, f"these look alike: {same}"

        h.run("model3d.set_shading", "clay", [head])
        h.refresh()
        clay_front = h.item(head).rendered_image().copy()
        h.run("model3d.set_preset_view", "right", [head])
        h.refresh()
        clay_right = h.item(head).rendered_image().copy()
        assert clay_front != clay_right, "changing camera preset must re-render from the new angle"
        assert studio_img != clay_front
    finally:
        h.close()


def test_import_drop_and_linked_vs_embedded_storage():
    h = make()
    try:
        folder = tmp_dir()
        obj_path = _write_sample_obj(folder, "Statue.obj", with_mtl=True)
        glb_path = folder / "Prop.glb"
        glb_path.write_bytes(_make_glb_bytes())

        # Linked by default
        name = h.run("model3d.import_model", obj_path.as_posix(), [20.0, 30.0])
        h.refresh()
        assert h.attr(name, "path") != ""
        assert h.attr(name, "asset") == ""
        item = h.item(name)
        assert isinstance(item, Model3DItem) and not item.is_missing()

        # Embed into scene, save .pxref, delete original file, and reload
        assert h.run("model3d.embed", [name]) == 1
        assert h.attr(name, "asset") != ""
        assert h.attr(name, "path") == ""

        scene_file = folder / "board.pxref"
        assert h.save_to(scene_file)
        obj_path.unlink()

        assert h.open(scene_file)
        h.refresh()
        reloaded = h.item(name)
        assert isinstance(reloaded, Model3DItem) and not reloaded.is_missing()

        # Extract embedded model back to disk and link
        extracted_path = folder / "ExtractedStatue.obj"
        h.run("model3d.extract", name, extracted_path.as_posix())
        assert extracted_path.is_file()
        assert h.attr(name, "asset") == ""
        assert h.attr(name, "path") != ""

        # Drag-and-drop a .glb file onto the board
        before = set(h.scene.nodes)
        dropped = h.drop(QPointF(100.0, 120.0), _file_mime(glb_path))
        assert dropped
        added = [n for n in h.scene.nodes if n not in before]
        assert len(added) == 1 and h.type_of(added[0]) == "model3d"

        # Invalid / missing file errors
        try:
            h.run("model3d.import_model", (folder / "missing.obj").as_posix())
            raise AssertionError("expected CommandError")
        except CommandError as exc:
            assert "No such 3D model file" in str(exc)
    finally:
        h.close()


def test_large_model_loads_in_background_and_reports_progress():
    """A model over the async threshold loads on a worker thread and shows up by itself
    (no reselect needed), with progress readable while it loads."""
    import time

    from harness import APP

    from pixelref.builtins.model3d.loader import ASYNC_FILE_THRESHOLD

    h = make()
    try:
        folder = tmp_dir()
        n = 80
        lines = [f"v {x / n:.4f} {y / n:.4f} 0.0" for y in range(n) for x in range(n)]
        for y in range(n - 1):
            for x in range(n - 1):
                i = y * n + x + 1
                lines.append(f"f {i} {i + 1} {i + n}")
                lines.append(f"f {i + 1} {i + n + 1} {i + n}")
        text = "\n".join(lines) + "\n"
        padding = "#" + "-" * 78 + "\n"
        text += padding * ((ASYNC_FILE_THRESHOLD - len(text)) // len(padding) + 2)
        path = folder / "BigGrid.obj"
        path.write_text(text, encoding="utf-8")
        assert path.stat().st_size > ASYNC_FILE_THRESHOLD

        name = h.run("model3d.import_model", path.as_posix(), [0.0, 0.0])
        h.app.canvas.refresh(force=True)
        item = h.item(name)
        assert isinstance(item, Model3DItem)
        assert item.is_loading()
        progress = item.load_progress()
        assert progress is not None and 0.0 <= progress[0] <= 1.0 and progress[1]
        h.grab()  # paints the loading card

        deadline = time.monotonic() + 20.0
        while item.is_loading() and time.monotonic() < deadline:
            APP.processEvents()
            time.sleep(0.01)
        assert not item.is_loading(), "background load never delivered its result"
        assert item.load_progress() is None
        assert not item.is_missing() and item.mesh is not None
        assert item.mesh.face_count == 2 * (n - 1) * (n - 1)
    finally:
        h.close()


def test_double_click_enters_3d_view_mode_and_drags_commit_one_undo_step():
    from PySide6.QtCore import QPoint

    h = make()
    try:
        name = h.run("model3d.create_primitive", "loomis_head", [0.0, 0.0])
        h.refresh()
        item = h.item(name)
        service = h.service("model3d")
        assert not item.editing

        # Double-click the 3D item to enter interactive 3D View Mode
        center_scene = item.sceneBoundingRect().center()
        center_vp = h.vp(center_scene.x(), center_scene.y())
        h.mouse("press", center_vp)
        h.mouse("release", center_vp)
        h.mouse("double", center_vp)
        assert item.editing and service.editing_name == name

        # Left-drag inside the item orbits yaw and pitch in one undo step
        yaw_before = h.attr(name, "yaw")
        pitch_before = h.attr(name, "pitch")
        h.drag(center_vp, center_vp + QPoint(50, -30))
        h.refresh()
        assert h.attr(name, "yaw") != yaw_before
        assert h.attr(name, "pitch") != pitch_before
        assert service.editing_name == name and h.item(name).editing, "stays in 3D View Mode after orbit"

        # Alt + Left-drag rotates key light direction
        az_before = h.attr(name, "light_azimuth")
        h.drag(center_vp, center_vp + QPoint(40, -25), modifiers=Qt.AltModifier)
        h.refresh()
        assert h.attr(name, "light_azimuth") != az_before

        # Shift + Left-drag pans the 3D target
        target_before = list(h.attr(name, "target"))
        h.drag(center_vp, center_vp + QPoint(30, 20), modifiers=Qt.ShiftModifier)
        h.refresh()
        assert list(h.attr(name, "target")) != target_before

        # Wheel inside the item zooms distance, coalesced into one undo step
        dist_before = h.attr(name, "distance")
        h.wheel(center_vp, steps=1)
        h.refresh()
        assert h.attr(name, "distance") != dist_before
        dist_after_one = h.attr(name, "distance")
        h.wheel(center_vp, steps=1)
        h.refresh()
        assert h.attr(name, "distance") != dist_after_one
        h.end_coalesced()

        # Undo reverts zoom, then pan, then light, then orbit
        h.undo()
        assert h.attr(name, "distance") == dist_before
        h.undo()
        assert list(h.attr(name, "target")) == target_before
        h.undo()
        assert h.attr(name, "light_azimuth") == az_before
        h.undo()
        assert h.attr(name, "yaw") == yaw_before and h.attr(name, "pitch") == pitch_before

        # Shortcuts while in 3D View Mode: W toggles wireframe, P toggles projection, 1 snaps Front, Esc exits
        h.key(Qt.Key_W)
        assert h.attr(name, "wireframe_overlay") is True
        h.key(Qt.Key_P)
        assert h.attr(name, "projection") == "orthographic"
        h.key(Qt.Key_1)
        assert h.attr(name, "yaw") == 0.0 and h.attr(name, "pitch") == 0.0
        h.key(Qt.Key_Escape)
        assert service.editing_item() is None and not h.item(name).editing

        # Inspector section and gizmo edge-handle viewport resize
        sec = h.section("model3d")
        assert sec is not None and not sec.isHidden()
        g = h.gizmo()
        assert "mr" in g["handles_vp"]
        mr_pt = g["handles_vp"]["mr"].toPoint()
        h.drag(mr_pt, mr_pt + QPoint(80, 0))
        h.refresh()
        assert h.attr(name, "size")[0] > 400.0
        h.undo()
        assert h.attr(name, "size") == [400.0, 400.0]
    finally:
        h.close()


def test_textures_obj_ply_and_commands():
    from PySide6.QtCore import QBuffer, QIODevice
    from PySide6.QtGui import QColor, QImage

    h = make()
    try:
        folder = tmp_dir()
        # Create a vivid green texture PNG and a blue texture PNG
        green_img = QImage(32, 32, QImage.Format_RGBA8888)
        green_img.fill(QColor(20, 230, 60, 255))
        green_path = folder / "green_tex.png"
        green_img.save(str(green_path), "PNG")

        blue_img = QImage(32, 32, QImage.Format_RGBA8888)
        blue_img.fill(QColor(30, 80, 245, 255))
        blue_path = folder / "blue_tex.png"
        blue_img.save(str(blue_path), "PNG")

        # 1. OBJ with vt UVs + MTL map_Kd
        (folder / "quad.mtl").write_text("newmtl Mat0\nmap_Kd green_tex.png\n", encoding="utf-8")
        quad_obj = folder / "quad.obj"
        quad_obj.write_text(
            "mtllib quad.mtl\n"
            "v -1.0 -1.0  0.0\n"
            "v  1.0 -1.0  0.0\n"
            "v  1.0  1.0  0.0\n"
            "v -1.0  1.0  0.0\n"
            "vt 0.0 0.0\n"
            "vt 1.0 0.0\n"
            "vt 1.0 1.0\n"
            "vt 0.0 1.0\n"
            "usemtl Mat0\n"
            "f 1/1 2/2 3/3 4/4\n",
            encoding="utf-8",
        )
        name = h.run("model3d.import_model", quad_obj.as_posix(), [0.0, 0.0])
        h.run("model3d.set_preset_view", "front", [name])
        h.refresh()
        item = h.item(name)
        assert item.has_texture
        tex_img = item.rendered_image().copy()
        center_px = tex_img.pixelColor(tex_img.width() // 2, tex_img.height() // 2)
        assert center_px.green() > center_px.red() + 40, f"expected green texture, got {center_px.getRgb()}"

        # Toggle texture off -> falls back to untextured base_color
        h.run("model3d.toggle_texture", [name])
        h.refresh()
        assert h.attr(name, "show_texture") is False
        untex_img = h.item(name).rendered_image().copy()
        assert untex_img != tex_img

        # Override with custom blue texture via model3d.set_texture
        h.run("model3d.set_texture", blue_path.as_posix(), [name])
        h.refresh()
        assert h.attr(name, "show_texture") is True
        blue_render = h.item(name).rendered_image().copy()
        blue_px = blue_render.pixelColor(blue_render.width() // 2, blue_render.height() // 2)
        assert blue_px.blue() > blue_px.green() + 40, f"expected blue override texture, got {blue_px.getRgb()}"

        # Clear custom texture override -> returns to MTL green texture
        h.run("model3d.clear_texture", [name])
        h.refresh()
        restored_px = h.item(name).rendered_image().pixelColor(tex_img.width() // 2, tex_img.height() // 2)
        assert restored_px.green() > restored_px.blue() + 40

        # 2. Binary PLY with Artec multi_texture_vertex + multi_texture_face + companion <stem>_0.jpg
        comp_tex = folder / "scan_0.jpg"
        green_img.save(str(comp_tex), "JPEG")
        ply_hdr = (
            b"ply\nformat binary_little_endian 1.0\n"
            b"element vertex 3\nproperty float x\nproperty float y\nproperty float z\n"
            b"element face 1\nproperty list uchar int vertex_indices\n"
            b"element multi_texture_vertex 3\nproperty uchar tx\nproperty float u\nproperty float v\n"
            b"element multi_texture_face 1\nproperty uchar tx\nproperty uint f\n"
            b"property list uchar int texcoord_indices\nend_header\n"
        )
        ply_body = (
            struct.pack("<9f", -1.0, -1.0, 0.0, 1.0, -1.0, 0.0, 0.0, 1.0, 0.0)
            + struct.pack("<B3i", 3, 0, 1, 2)
            + struct.pack("<BffBffBff", 0, 0.1, 0.1, 0, 0.9, 0.1, 0, 0.5, 0.9)
            + struct.pack("<BIB3i", 0, 0, 3, 0, 1, 2)
        )
        scan_ply = folder / "scan.ply"
        scan_ply.write_bytes(ply_hdr + ply_body)
        ply_mesh = parse_ply(scan_ply.read_bytes(), base_dir=folder, filename="scan.ply")
        assert ply_mesh.has_uvs
        assert ply_mesh.has_texture
        assert ply_mesh.texture_path == comp_tex
    finally:
        h.close()


def test_paint_light_gizmo():
    from PySide6.QtCore import QRectF
    from PySide6.QtGui import QColor, QImage, QPainter
    from pixelref.builtins.model3d.renderer import paint_light_gizmo

    img = QImage(240, 240, QImage.Format_ARGB32_Premultiplied)
    img.fill(QColor("#1e1e1e"))
    plain = img.copy()

    def painted(side, azimuth, elevation):
        shown = plain.copy()
        p = QPainter(shown)
        try:
            paint_light_gizmo(p, QRectF(0, 0, side, side), azimuth, elevation)
        finally:
            p.end()
        return shown

    assert painted(80, 45.0, 35.0) == plain, "no room for it"
    # Toward the object, behind it, and straight on from the front and the back (lz = 1.0 and -1.0).
    shown = [painted(200, *angles) for angles in ((45.0, 35.0), (135.0, 35.0), (0.0, 0.0), (180.0, 0.0))]
    assert plain not in shown and all(a != b for a, b in zip(shown, shown[1:]))


def test_embedded_texture_survives_save_and_reload():
    """A 3D object's embedded texture (texture_asset) is written with the scene, not only its mesh."""
    from pixelref.core.session import Session

    session = Session(make_current=False).start()
    try:
        folder = tmp_dir()
        texture = b"\x89PNG\r\n\x1a\n" + b"texture-bytes" * 8
        texture_id = session.scene.add_asset(texture, name="tex.png")
        session.scene.create_node("model3d", "Head", attrs={"primitive": "sphere", "texture_asset": texture_id})
        out = session.save_file(folder / "board.pxref")
        assert texture_id in json.loads(out.read_text(encoding="utf-8")).get("assets", {})
        session.open_file(out)
        assert session.scene.get_asset(session.scene.nodes["Head"].attrs["texture_asset"]).data == texture
    finally:
        session.shutdown()


# ---- Alembic (.abc) -------------------------------------------------------------------------------

_ABC_DATA = 0x8000000000000000
_ABC_F32, _ABC_F64, _ABC_I32, _ABC_U32, _ABC_U8, _ABC_I8, _ABC_BOOL, _ABC_STRING = 10, 11, 6, 5, 1, 2, 0, 12


class _AbcWriter:
    """Writes the small subset of Alembic-on-Ogawa the reader needs."""

    def __init__(self) -> None:
        self.buf = bytearray(b"Ogawa\xff\x00\x01" + b"\0" * 8)

    def data(self, payload: bytes) -> int:
        if not payload:
            return _ABC_DATA
        pos = len(self.buf)
        self.buf += struct.pack("<Q", len(payload)) + payload
        return pos | _ABC_DATA

    def group(self, children: list[int]) -> int:
        if not children:
            return 0
        pos = len(self.buf)
        self.buf += struct.pack(f"<{len(children) + 1}Q", len(children), *children)
        return pos

    @staticmethod
    def _header(kind: int, name: str, meta: str = "", pod: int = 0, extent: int = 1,
                samples: int = 1, time_sampling: int = 0) -> bytes:
        info = kind | (2 << 2) | (0xFF << 20)
        body = b""
        if kind:
            info |= (pod << 4) | (extent << 12)
            body = struct.pack("<I", samples)
            if samples == 1:
                info |= 0x800  # one constant sample (otherwise every sample changes)
            if time_sampling:
                info |= 0x100
                body += struct.pack("<I", time_sampling)
        name_b, meta_b = name.encode(), meta.encode()
        return struct.pack("<I", info) + body + struct.pack("<I", len(name_b)) + name_b + struct.pack("<I", len(meta_b)) + meta_b

    def array(self, name: str, pod: int, extent: int, payload: bytes, meta: str = "") -> tuple[bytes, int]:
        dims = struct.pack("<Q", len(payload) // max(1, extent * {_ABC_F64: 8}.get(pod, 4)))
        entry = self.group([self.data(b"\0" * 16 + payload), self.data(dims)])
        return self._header(2, name, meta, pod, extent), entry

    def animated_array(self, name: str, pod: int, extent: int, payloads: list[bytes], time_sampling: int,
                       meta: str = "") -> tuple[bytes, int]:
        children: list[int] = []
        for payload in payloads:
            dims = struct.pack("<Q", len(payload) // (extent * 4))
            children += [self.data(b"\0" * 16 + payload), self.data(dims)]
        return self._header(2, name, meta, pod, extent, len(payloads), time_sampling), self.group(children)

    def scalar(self, name: str, pod: int, extent: int, payload: bytes, meta: str = "") -> tuple[bytes, int]:
        return self._header(1, name, meta, pod, extent), self.group([self.data(b"\0" * 16 + payload)])

    def compound(self, name: str, props: list[tuple[bytes, int]], meta: str = "") -> tuple[bytes, int]:
        entry = self.group([e for _h, e in props] + [self.data(b"".join(h for h, _e in props))])
        return self._header(0, name, meta), entry

    def obj(self, props: list[tuple[bytes, int]], children: list[tuple[str, str, int]]) -> int:
        _h, prop_entry = self.compound("", props)
        headers = b"".join(struct.pack("<I", len(n.encode())) + n.encode() + b"\xff" + struct.pack("<I", len(m.encode())) + m.encode()
                           for n, m, _e in children)
        return self.group([prop_entry] + [e for _n, _m, e in children] + [self.data(headers + b"\0" * 32)])

    def finish(self, top: int, time_samplings: list[tuple[float, list[float]]] = ()) -> bytes:
        """``time_samplings`` after the default (index 0): ``(time per cycle, times in a cycle)``."""
        sampling = b"".join(struct.pack(f"<IdI{len(times)}d", 0, per_cycle, len(times), *times)
                            for per_cycle, times in [(1.0, [0.0]), *time_samplings])
        root = self.group([self.data(struct.pack("<i", 1)), self.data(struct.pack("<i", 10709)), top,
                           self.data(b""), self.data(sampling), self.data(b"")])
        struct.pack_into("<Q", self.buf, 8, root)
        return bytes(self.buf)

    # -- AbcGeom --

    def mesh(self, points: list[tuple[float, float, float]], indices: list[int], counts: list[int],
             uvs: list[tuple[float, float]] | None = None, hidden: bool = False) -> int:
        geom = [
            self.array("P", _ABC_F32, 3, struct.pack(f"<{len(points) * 3}f", *(c for p in points for c in p)), "geoScope=vtx;interpretation=point"),
            self.array(".faceIndices", _ABC_I32, 1, struct.pack(f"<{len(indices)}i", *indices)),
            self.array(".faceCounts", _ABC_I32, 1, struct.pack(f"<{len(counts)}i", *counts)),
        ]
        if uvs is not None:  # indexed, one per face corner
            geom.append(self.compound("uv", [
                self.array(".vals", _ABC_F32, 2, struct.pack(f"<{len(uvs) * 2}f", *(c for uv in uvs for c in uv))),
                self.array(".indices", _ABC_U32, 1, struct.pack(f"<{len(indices)}I", *(i % len(uvs) for i in range(len(indices))))),
            ], "geoScope=fvr;isGeomParam=true"))
        props = [self.compound(".geom", geom, "schema=AbcGeom_PolyMesh_v1")]
        if hidden:
            props.append(self.scalar("visible", _ABC_I8, 1, b"\x00"))
        return self.obj(props, [])

    def xform(self, ops: list[int], vals: list[float], children: list[tuple[str, str, int]]) -> int:
        xf = [self.scalar(".ops", _ABC_U8, len(ops), bytes(ops)),
              self.scalar(".vals", _ABC_F64, len(vals), struct.pack(f"<{len(vals)}d", *vals))]
        return self.obj([self.compound(".xform", xf, "schema=AbcGeom_Xform_v3")], children)


_MESH_META = "schema=AbcGeom_PolyMesh_v1;schemaObjTitle=AbcGeom_PolyMesh_v1:.geom"
_XFORM_META = "schema=AbcGeom_Xform_v3;schemaObjTitle=AbcGeom_Xform_v3:.xform"
# A unit quad in the XY plane wound clockwise seen from +Z, as Alembic stores it
_QUAD_POINTS = [(0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (1.0, 1.0, 0.0), (0.0, 1.0, 0.0)]
_QUAD_CW = [0, 3, 2, 1]


def _make_abc(with_hidden: bool = True, with_instance: bool = True) -> bytes:
    """/Quad (Xform: translate 10, rotateZ 90, scale 2) > QuadShape (quad with UVs), plus a hidden
    mesh and an instance of /Quad under a second Xform translated by -10 on Y."""
    w = _AbcWriter()
    shape = w.mesh(_QUAD_POINTS, _QUAD_CW, [4], uvs=[(0.0, 0.0), (0.0, 1.0), (1.0, 1.0), (1.0, 0.0)])
    # ops: translate (0x10), rotateZ (0x60), scale (0x00)
    quad = w.xform([0x10, 0x60, 0x00], [10.0, 0.0, 0.0, 90.0, 2.0, 2.0, 2.0], [("QuadShape", _MESH_META, shape)])
    children = [("Quad", _XFORM_META, quad)]
    if with_hidden:
        hidden = w.mesh([(500.0, 500.0, 500.0), (501.0, 500.0, 500.0), (500.0, 501.0, 500.0)], [0, 2, 1], [3], hidden=True)
        children.append(("Hidden", _MESH_META, hidden))
    if with_instance:
        source = w.scalar(".instanceSource", _ABC_STRING, 1, b"/Quad\0")
        instance = w.obj([source], [])
        moved = w.xform([0x10], [0.0, -10.0, 0.0], [("QuadInstance", "isInstance=1", instance)])
        children.append(("Moved", _XFORM_META, moved))
    return w.finish(w.obj([], children))


def test_alembic_meshes_transforms_uvs_and_instances():
    from pixelref.builtins.model3d.alembic import read_alembic, xform_matrix
    from pixelref.builtins.model3d.loader import load_mesh_bytes, sniff_format

    # Op order: the last op (scale) touches the point first, then rotateZ, then translate
    m = xform_matrix([0x10, 0x60, 0x00], [5.0, 0.0, 0.0, 90.0, 2.0, 2.0, 2.0])
    x, y, z = 1.0, 0.0, 0.0
    moved = (x * m[0] + y * m[4] + z * m[8] + m[12], x * m[1] + y * m[5] + z * m[9] + m[13])
    assert abs(moved[0] - 5.0) < 1e-9 and abs(moved[1] - 2.0) < 1e-9

    data = _make_abc(with_hidden=True, with_instance=False)
    scene = read_alembic(data)
    assert scene.mesh_count == 1, "the hidden mesh is skipped"
    xs = sorted({round(v[0], 6) for v in scene.vertices})
    ys = sorted({round(v[1], 6) for v in scene.vertices})
    assert xs == [8.0, 10.0] and ys == [0.0, 2.0], "scale 2, rotate 90 about Z, then translate 10 on X"
    assert len(scene.faces) == 2 and scene.has_uvs and len(scene.face_uvs) == 2
    # Clockwise Alembic polygons come out counter-clockwise: facing +Z
    for i0, i1, i2 in scene.faces:
        (ax, ay, _), (bx, by, _), (cx, cy, _) = scene.vertices[i0], scene.vertices[i1], scene.vertices[i2]
        assert (bx - ax) * (cy - ay) - (by - ay) * (cx - ax) > 0
    assert all(0.0 <= u <= 1.0 and 0.0 <= v <= 1.0 for tri in scene.face_uvs for u, v in tri)

    # An instance repeats its source's geometry under its own parent's transform
    with_instance = read_alembic(_make_abc(with_hidden=False, with_instance=True))
    assert with_instance.mesh_count == 2 and len(with_instance.faces) == 4
    assert min(v[1] for v in with_instance.vertices) == -10.0

    # Only hidden meshes: they are shown rather than nothing
    w = _AbcWriter()
    lonely = w.mesh(_QUAD_POINTS, _QUAD_CW, [4], hidden=True)
    assert read_alembic(w.finish(w.obj([], [("Lonely", _MESH_META, lonely)]))).mesh_count == 1

    assert sniff_format(data) == ".abc" and sniff_format(data, "shot.abc") == ".abc"
    mesh = load_mesh_bytes(data, "shot.abc")
    assert mesh.format_name == "Alembic" and mesh.face_count == 2 and mesh.has_uvs
    assert mesh.raw_bounds == (2.0, 2.0, 0.0)


def _make_animated_abc() -> bytes:
    """A quad cached at frames 1, 2 and 3 (24 fps), twice as large on each frame."""
    w = _AbcWriter()
    frames = [b"".join(struct.pack("<3f", x * k, y * k, z) for x, y, z in _QUAD_POINTS) for k in (1.0, 2.0, 4.0)]
    geom = [
        w.animated_array("P", _ABC_F32, 3, frames, time_sampling=1, meta="geoScope=vtx;interpretation=point"),
        w.array(".faceIndices", _ABC_I32, 1, struct.pack("<4i", *_QUAD_CW)),
        w.array(".faceCounts", _ABC_I32, 1, struct.pack("<i", 4)),
    ]
    shape = w.obj([w.compound(".geom", geom, "schema=AbcGeom_PolyMesh_v1")], [])
    return w.finish(w.obj([], [("Grow", _MESH_META, shape)]), [(1.0 / 24.0, [1.0 / 24.0])])


def test_alembic_frames():
    from pixelref.builtins.model3d import frame_range_text
    from pixelref.builtins.model3d.alembic import read_alembic

    data = _make_animated_abc()

    def width(time: float | None) -> float:
        xs = [v[0] for v in read_alembic(data, time).vertices]
        return max(xs) - min(xs)

    assert read_alembic(data).time_range == (1.0 / 24.0, 3.0 / 24.0)
    assert width(None) == 1.0, "no time: the first sample"
    assert [width(frame / 24.0) for frame in (1, 2, 3)] == [1.0, 2.0, 4.0]
    assert width(2.5 / 24.0) == 2.0, "between frames: the last one written before"
    assert width(-100.0) == 1.0 and width(1000.0) == 4.0, "outside the cache: its first or last frame"
    assert width(2.0 / 12.0) == 4.0, "a frame rate of 12 makes frame 2 the cache's last"
    assert read_alembic(_make_abc()).time_range is None
    assert frame_range_text((1.0 / 24.0, 3.0 / 24.0), 24) == "frames 1–3 @ 24 fps"
    assert frame_range_text(None, 24) == ""

    h = make()
    try:
        path = tmp_dir() / "Grow.abc"
        path.write_bytes(data)
        name = h.run("model3d.import_model", path.as_posix(), [0.0, 0.0])
        h.refresh()
        assert h.attr(name, "frame") == 1.0 and h.attr(name, "fps") == 24.0
        assert h.item(name).mesh.raw_bounds[0] == 1.0
        h.run("model3d.set_frame", 3, [name])
        h.refresh()
        assert h.item(name).mesh.raw_bounds[0] == 4.0
        assert h.item(name).mesh.time_range == (1.0 / 24.0, 3.0 / 24.0)
        h.run("model3d.set_frame", 2, [name], fps=12.0)
        h.refresh()
        assert h.attr(name, "fps") == 12.0 and h.item(name).mesh.raw_bounds[0] == 4.0
        h.run("undo")
        h.refresh()
        assert h.attr(name, "frame") == 3.0 and h.attr(name, "fps") == 24.0

        # Embedded caches take the frame too
        assert h.run("model3d.embed", [name]) == 1
        h.run("model3d.set_frame", 2, [name])
        h.refresh()
        assert h.item(name).mesh.raw_bounds[0] == 2.0
        for bad in ({"frame": 1, "fps": 0}, {"frame": "abc"}, {"frame": 1, "fps": "fast"}):
            try:
                h.run("model3d.set_frame", bad["frame"], [name], fps=bad.get("fps"))
                raise AssertionError(f"expected CommandError for {bad}")
            except CommandError:
                pass

        # A cache that is not animated is parsed once and serves every frame
        static_path = tmp_dir() / "Still.abc"
        static_path.write_bytes(_make_abc())
        still = h.run("model3d.import_model", static_path.as_posix(), [600.0, 0.0])
        h.refresh()
        first = h.item(still).mesh
        assert first is not None and first.time_range is None
        h.run("model3d.set_frame", 50, [still])
        h.refresh()
        assert h.item(still).mesh is first
    finally:
        h.close()


def test_alembic_rejects_hdf5_empty_and_corrupt_files():
    from pixelref.builtins.model3d.loader import load_mesh_bytes

    def expect_error(data: bytes, text: str = "") -> None:
        try:
            load_mesh_bytes(data, "broken.abc")
        except ValueError as exc:
            assert text in str(exc), str(exc)
        else:
            raise AssertionError("expected ValueError")

    expect_error(b"\x89HDF\r\n\x1a\n" + b"\0" * 64, "HDF5")
    expect_error(b"not alembic at all", "Not an Alembic")
    w = _AbcWriter()
    expect_error(w.finish(w.obj([], [])), "no polygon meshes")

    # Instancing cannot multiply a small file past the triangle cap
    from pixelref.builtins.model3d import alembic

    saved = alembic._MAX_TRIANGLES
    alembic._MAX_TRIANGLES = 3  # the quad (2) and its instance (2) make 4
    try:
        expect_error(_make_abc(with_hidden=False, with_instance=True), "too many polygons")
        alembic._MAX_TRIANGLES = 4
        assert alembic.read_alembic(_make_abc(with_hidden=False, with_instance=True)).mesh_count == 2
    finally:
        alembic._MAX_TRIANGLES = saved

    # Every truncation and single-byte corruption fails as a ValueError (or still loads): never
    # an IndexError, a hang or a read outside the file.
    for data in (_make_abc(), _make_animated_abc()):
        for cut in range(0, len(data), 7):
            try:
                load_mesh_bytes(data[:cut], "cut.abc", time=0.1)
            except ValueError:
                pass
        for pos in range(16, len(data), 3):
            for value in (0xFF, data[pos] ^ 0x41):
                mutated = bytearray(data)
                mutated[pos] = value
                try:
                    load_mesh_bytes(bytes(mutated), "mutated.abc", time=0.1)
                except ValueError:
                    pass


def test_alembic_import_renders():
    h = make()
    try:
        folder = tmp_dir()
        path = folder / "Shot.abc"
        path.write_bytes(_make_abc())
        name = h.run("model3d.import_model", path.as_posix(), [0.0, 0.0])
        h.refresh()
        item = h.item(name)
        assert isinstance(item, Model3DItem) and not item.is_missing()
        assert _non_transparent_pixels(item.rendered_image()) > 50

        # Embedded (no file name to go by) still loads: sniffed from the Ogawa header
        assert h.run("model3d.embed", [name]) == 1
        h.refresh()
        assert not h.item(name).is_missing()
    finally:
        h.close()


def test_alembic_frame_row_in_attribute_editor():
    """The 3D section shows Frame / FPS for Alembic caches only, and editing Frame sets it."""
    from PySide6.QtWidgets import QApplication

    from pixelref.builtins.model3d.ui import Model3DSection

    h = make()
    try:
        path = tmp_dir() / "Grow.abc"
        path.write_bytes(_make_animated_abc())
        abc = h.run("model3d.import_model", path.as_posix(), [0.0, 0.0])
        cube = h.run("model3d.create_primitive", "cube", [600.0, 0.0])

        def section(name: str) -> Model3DSection:
            h.run("select", [name])
            h.trigger("inspector.edit_attributes")
            h.refresh()
            QApplication.processEvents()
            return next(wid for wid in QApplication.allWidgets() if isinstance(wid, Model3DSection))

        sec = section(cube)
        assert not sec.frame_row.isVisibleTo(sec)
        sec = section(abc)
        assert sec.frame_row.isVisibleTo(sec)
        assert sec.frame_range.text() == "Frames 1–3 @ 24 fps"
        sec.frame.setValue(3.0)
        sec.frame.editingFinished.emit()
        h.refresh()
        assert h.attr(abc, "frame") == 3.0 and h.item(abc).mesh.raw_bounds[0] == 4.0
    finally:
        h.close()


def _make_moving_abc(frames: int = 3, points_scale: float = 1.0) -> bytes:
    """A quad cached at frames 1..``frames`` (24 fps), moved 1 along X on each frame."""
    w = _AbcWriter()
    samples = [b"".join(struct.pack("<3f", x * points_scale + k, y * points_scale, z) for x, y, z in _QUAD_POINTS)
               for k in range(frames)]
    geom = [
        w.animated_array("P", _ABC_F32, 3, samples, time_sampling=1, meta="geoScope=vtx;interpretation=point"),
        w.array(".faceIndices", _ABC_I32, 1, struct.pack("<4i", *_QUAD_CW)),
        w.array(".faceCounts", _ABC_I32, 1, struct.pack("<i", 4)),
    ]
    shape = w.obj([w.compound(".geom", geom, "schema=AbcGeom_PolyMesh_v1")], [])
    return w.finish(w.obj([], [("Slide", _MESH_META, shape)]), [(1.0 / 24.0, [1.0 / 24.0])])


def test_alembic_parsed_once_and_frames_read_in_pieces():
    from pixelref.builtins.model3d import alembic, loader

    archive = alembic.AlembicArchive.from_bytes(_make_moving_abc())
    first = archive.evaluate(1 / 24)
    mesh_node = archive.root.children[0].mesh
    triangles = mesh_node.triangles
    second = archive.evaluate(2 / 24)
    assert mesh_node.triangles is triangles, "the topology did not change, so it is not triangulated again"
    assert [v[0] - 1.0 for v in second.vertices] == [v[0] for v in first.vertices]

    path = tmp_dir() / "Slide.abc"
    path.write_bytes(_make_moving_abc(frames=40))
    reads: list[int] = []
    original = alembic._FileSource.read

    def counting(self, pos, size):  # noqa: ANN001
        reads.append(size)
        return original(self, pos, size)

    alembic._FileSource.read = counting
    try:
        frame1 = loader.load_mesh_file(path, 1 / 24)
        reads.clear()
        frame2 = loader.load_mesh_file(path, 2 / 24)
        assert 0 < sum(reads) < path.stat().st_size / 4, "a new frame reads only that frame's data"
    finally:
        alembic._FileSource.read = original

    # Frames share the first frame's framing, so the movement shows; they stay out of CACHE
    assert frame1.vertices != frame2.vertices
    assert abs((frame2.vertices[0][0] - frame1.vertices[0][0]) - _inv_radius(frame1)) < 1e-6, "moved by 1 quad width"
    key = loader.file_cache_key(path)
    assert loader.CACHE.get(key) is None
    assert loader.cached_mesh(key, 2 / 24) is frame2 and loader.cached_mesh(key, 5 / 24) is None


def _inv_radius(mesh) -> float:  # noqa: ANN001
    """The scale build_mesh applied: a quad of side 1 spans 1 * inv_radius once normalized."""
    xs = [v[0] for v in mesh.vertices]
    return max(xs) - min(xs)


def test_alembic_frames_build_in_background_keeping_the_current_one():
    import time as _time

    from PySide6.QtWidgets import QApplication

    from pixelref.builtins.model3d import loader

    h = make()
    saved = loader.SYNC_ALEMBIC_FACES
    loader.SYNC_ALEMBIC_FACES = 0  # as for a heavy cache: every new frame builds in the background
    try:
        path = tmp_dir() / "Slide.abc"
        path.write_bytes(_make_moving_abc(frames=10))
        name = h.run("model3d.import_model", path.as_posix(), [0.0, 0.0])
        h.refresh()
        item = h.item(name)
        shown = item.mesh
        x0 = min(v[0] for v in shown.vertices)

        for frame in (3, 5, 8):  # dragging the Frame field
            item.preview_frame(frame)
            assert not item.is_loading(), "no loading card: the current frame stays on screen"
            assert item.mesh is not None
        deadline = _time.monotonic() + 10
        while _time.monotonic() < deadline and abs(min(v[0] for v in item.mesh.vertices) - x0 - 7 * _inv_radius(shown)) > 1e-6:
            QApplication.processEvents()
            _time.sleep(0.01)
        assert abs(min(v[0] for v in item.mesh.vertices) - x0 - 7 * _inv_radius(shown)) < 1e-6, "ends on frame 8"
        assert loader.cached_mesh(loader.file_cache_key(path), 5 / 24) is None, "frame 5 was skipped"
    finally:
        loader.SYNC_ALEMBIC_FACES = saved
        h.close()
