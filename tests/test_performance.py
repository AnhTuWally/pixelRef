"""The costs that grow with the board stay with what changed or what's on screen:
images decode at the size they're drawn, edits update items in place, undo
snapshots reuse unchanged nodes, autosave writes off the UI thread."""

from __future__ import annotations

import json

from harness import APP, make, make_png, wait_for_images
from PySide6.QtCore import QPointF
from PySide6.QtGui import QColor, QImage, QPainter

_ = APP


def _photo(name: str, w: int, h: int):
    """A JPEG with a red left half and a blue right half."""
    from harness import TMP

    image = QImage(w, h, QImage.Format_RGB32)
    image.fill(QColor("#0000ff"))
    painter = QPainter(image)
    painter.fillRect(0, 0, w // 2, h, QColor("#ff0000"))
    painter.end()
    path = TMP / name
    image.save(str(path), "JPG", 95)
    return path


def test_images_decode_at_the_size_they_are_drawn():
    from pixelref.builtins.image.source import STORE

    h = make()
    try:
        h.view.set_camera([0.0, 0.0], 1 / 16, 0.0)  # zoomed far out before the image arrives
        name = h.run("import_image", str(_photo("big_photo.jpg", 2048, 1024)))  # centred on 0, 0
        h.refresh()
        item = h.item(name)
        handle = item.handle
        assert handle is not None and item.image_size().width() == 2048, "sized from the header"
        assert item.full_rect().width() == 2048 and item.full_rect().height() == 1024
        # Zoomed far out: only a small level is decoded, and it's what gets drawn.
        frame = h.grab(clean=True)
        assert 0 not in handle.levels and any(level >= 3 for level in handle.levels), sorted(handle.levels)
        ratio = frame.devicePixelRatio()
        left = h.view.to_viewport(QPointF(-500.0, 0.0))
        assert frame.pixelColor(round(left.x() * ratio), round(left.y() * ratio)).red() > 200, "the left half is red"
        # At 100% the full image is decoded (in the background) and drawn.
        h.view.set_camera([0.0, 0.0], 1.0, 0.0)
        h.grab(clean=True)
        assert 0 in handle.levels
        # Asking for the pixels decodes them at once; the budget keeps what's on screen.
        assert item.pixmap().width() == 2048
        assert STORE.bytes > 0
    finally:
        h.close()


def test_export_renders_images_at_full_quality_before_they_are_decoded():
    h = make()
    try:
        h.view.set_camera([100000.0, 100000.0], 1.0, 0.0)  # looking elsewhere: the image isn't drawn
        name = h.run("import_image", str(_photo("export_photo.jpg", 400, 200)))
        h.app.canvas.refresh(force=True)
        APP.processEvents()
        assert not h.item(name).handle.levels, "nothing decoded until it's drawn"
        image = h.app.canvas.render_items([h.item(name)], opaque=True)
        assert image is not None and image.width() == 400
        assert image.pixelColor(50, 100).red() > 200 and image.pixelColor(350, 100).blue() > 200
    finally:
        h.close()


def test_picture_budget_never_evicts_what_is_on_screen():
    from PySide6.QtCore import QSize
    from PySide6.QtGui import QImageReader, QPixmap

    from pixelref.builtins.image.source import ImageHandle, PictureStore

    store = PictureStore(limit=100)
    handles = [ImageHandle(i, lambda: QImageReader(), QSize(1024, 1024), False, False) for i in range(3)]
    for handle in handles:
        picture = QPixmap(1024, 1024)  # 4 MB: big enough to be evicted
        handle.levels[0] = picture
        store.add(handle, 0, picture)
    assert all(0 in handle.levels for handle in handles), "drawn just now: over the budget, not thrashing"
    for key, (handle, size, _used) in list(store.entries.items()):
        store.entries[key] = (handle, size, 0.0)  # long ago
    store.trim()
    assert sum(0 in handle.levels for handle in handles) == 0 and store.bytes == 0
    small = ImageHandle(9, lambda: QImageReader(), QSize(64, 64), False, False)
    small.levels[0] = QPixmap(64, 64)
    store.add(small, 0, small.levels[0])
    store.entries[(id(small), 0)] = (small, store.entries[(id(small), 0)][1], 0.0)
    store.trim()
    assert 0 in small.levels, "small levels stay: decoding one again costs more than keeping it"


def test_picture_store_does_not_keep_unused_handles_alive():
    """A handle nothing shows (its document was replaced; a late decode still delivered into it)
    must be freed with its pixels: the store used to hold every board ever visited."""
    import gc
    import weakref

    from PySide6.QtCore import QSize
    from PySide6.QtGui import QImageReader, QPixmap

    from pixelref.builtins.image.source import ImageHandle, PictureStore

    store = PictureStore(limit=10**12)
    old = ImageHandle("old", lambda: QImageReader(), QSize(512, 512), False, False)
    picture = QPixmap(512, 512)
    old.levels[0] = picture
    store.add(old, 0, picture)
    assert store.bytes > 0
    ref = weakref.ref(old)
    del old, picture
    gc.collect()
    assert ref() is None, "the store must not keep a handle alive"
    keep = ImageHandle("keep", lambda: QImageReader(), QSize(64, 64), False, False)
    keep.levels[0] = QPixmap(64, 64)
    store.add(keep, 0, keep.levels[0])  # adding purges what died
    assert len(store.entries) == 1 and store.bytes == 64 * 64 * max(1, keep.levels[0].depth() // 8)


def test_a_decode_finishing_after_the_cache_was_cleared_leaves_nothing_behind():
    """Switching boards clears the image cache while decodes are still running; their results used to
    land in the store through the forgotten handle and stay there (about 14 MB per switch)."""
    import gc
    import weakref

    from pixelref.builtins.image.source import DECODER, STORE

    h = make()
    try:
        photo = _photo("late_decode.jpg", 1600, 800)
        cache = h.session.services.get("image_cache")
        handle = cache.handle({"path": str(photo)})
        key = handle.key
        handle.request(1)  # decoding on a worker thread...
        cache.clear()  # ...when another board is opened
        ref = weakref.ref(handle)
        del handle
        DECODER.wait()  # the late result is delivered
        APP.processEvents()
        gc.collect()
        assert ref() is None, "nothing may keep the forgotten handle (and its pixels) alive"
        resolved = [e[0]() if isinstance(e[0], weakref.ref) else e[0] for e in STORE.entries.values()]
        assert not [x for x in resolved if x is not None and x.key == key]
    finally:
        h.close()


def test_moving_keeps_items_and_never_rebuilds_the_board():
    h = make()
    try:
        path = make_png("tile.png", 40, 30, "#22aa44")
        names = [h.run("import_image", str(path), translate=[i * 50.0, 0.0]) for i in range(12)]
        h.refresh()
        before = {name: h.item(name) for name in names}
        h.run("move", 5.0, 3.0, nodes=names)  # every image: once a full rebuild
        h.app.canvas.flush_pending()
        assert all(h.item(name) is before[name] for name in names), "moved in place"
        assert h.attr(names[3], "translate")[0] == 3 * 50.0 + 5.0 - 20.0
        h.undo()
        h.app.canvas.flush_pending()
        assert all(h.item(name) is before[name] for name in names), "undo moves them back in place too"
        assert h.attr(names[3], "translate")[0] == 3 * 50.0 - 20.0
        # Other edits still rebuild the item.
        h.run("set_attrs", names[0], {"crop": [0, 0, 20, 30]})
        h.app.canvas.flush_pending()
        assert h.item(names[0]) is not before[names[0]] and h.item(names[0]).crop_rect().width() == 20
    finally:
        h.close()


def test_undo_snapshots_match_a_fresh_serialization():
    from pixelref.core.scene_file import SceneParser

    h = make()
    try:
        path = make_png("snap.png", 20, 20, "#4466cc")
        names = [h.run("import_image", str(path), translate=[i * 30.0, 0.0]) for i in range(6)]
        steps = [
            lambda: h.run("move", 4.0, 0.0, nodes=names[2:4]),
            lambda: h.session.scene.set_attrs(names[4], {"opacity": 0.25}),
            lambda: h.session.scene.rename_node(names[5], "renamed_tile"),
            lambda: h.session.scene.reparent(names[3], None),
            lambda: h.session.scene.delete_node(names[2]),
        ]
        for step in steps:
            cached = h.session.dumps()
            fresh = SceneParser().dumps(h.session.scene, include_assets=False)
            assert cached == fresh
            step()
        assert h.session.dumps() == SceneParser().dumps(h.session.scene, include_assets=False)
        h.undo()
        assert h.session.dumps() == SceneParser().dumps(h.session.scene, include_assets=False)
    finally:
        h.close()


def test_saved_file_reads_back_with_embedded_images():
    from harness import TMP

    h = make()
    try:
        name = h.run("import_image", str(_photo("saved_photo.jpg", 300, 100)))
        out = TMP / "streamed.pxref"
        assert h.save_to(out)
        data = json.loads(out.read_text(encoding="utf-8"))
        asset_id = h.attr(name, "asset")
        assert data["assets"][asset_id]["size"] == h.session.scene.get_asset(asset_id).size
        h2 = make()
        try:
            assert h2.open(out)
            assert h2.item(name).pixmap().width() == 300
            assert h2.session.scene.get_asset(asset_id).data == h.session.scene.get_asset(asset_id).data
        finally:
            h2.close()
    finally:
        h.close()


def test_background_autosave_lands_unless_cleared_first():
    h = make()
    try:
        recovery = h.service("recovery")
        for path in recovery.recovery_files():
            path.unlink(missing_ok=True)
        h.run("import_image", str(make_png("auto.png", 30, 30)))
        assert recovery.autosave(background=True)
        assert not recovery.autosave(background=True), "one autosave at a time"
        recovery.wait()
        assert recovery.pending() is not None and recovery.pending()["items"] == 1
        h.run("move", 1.0, 0.0, nodes=h.nodes_of("image"))
        recovery.clear()
        assert recovery.autosave(background=True)
        recovery.clear()  # saved meanwhile: the write in flight must not come back as a recovery copy
        recovery.wait()
        assert recovery.pending() is None
    finally:
        h.close()
        wait_for_images()


def test_items_by_class_follow_every_change_to_the_board():
    """Per-frame code asks for one kind of item (canvas.items_of): never a stale answer."""
    from pixelref.ui.canvas.document import ItemTable

    table = ItemTable()
    assert table.of(int) == ()
    table["a"], table["b"], table["c"] = 1, "x", 2
    assert table.of(int) == (1, 2) and table.of(str) == ("x",)
    changes = (lambda: table.update(d=3), lambda: table.pop("a"), lambda: table.__delitem__("c"),
               lambda: table.setdefault("e", 5), lambda: table.__ior__({"f": 6}), table.popitem, table.clear)
    for change in changes:
        table.of(int)
        change()
        assert table.of(int) == tuple(v for v in table.values() if isinstance(v, int))

    h = make()
    try:
        from pixelref.builtins.image.items import PixmapItem

        canvas = h.app.canvas
        assert canvas.items_of(PixmapItem) == ()
        name = h.run("import_image", str(make_png("by_class.png", 20, 20)))
        h.refresh()
        assert canvas.items_of(PixmapItem) == (h.item(name),)
        h.run("delete", [name])
        h.refresh()
        assert canvas.items_of(PixmapItem) == ()
        h.undo()
        h.refresh()
        assert canvas.items_of(PixmapItem) == (h.item(name),)
    finally:
        h.close()


def test_cached_scene_survives_a_drag_but_not_an_edit():
    h = make()
    try:
        name = h.run("import_image", str(make_png("cached_scene.png", 20, 20)))
        h.refresh()
        canvas, calls = h.app.canvas, []
        ask = lambda: canvas.cached_scene("test", lambda: calls.append(1) or len(calls))  # noqa: E731
        assert ask() == ask() == 1
        h.item(name).setPos(50.0, 50.0)  # moved on the canvas, not (yet) in the document
        canvas.touch()
        assert ask() == 1
        h.run("set_attrs", name, {"opacity": 0.5})
        assert ask() == 2
    finally:
        h.close()


def test_type_lookups_follow_plugins_coming_and_going():
    from pixelref.core.nodetypes import NodeType, NodeTypeRegistry

    types = NodeTypeRegistry()
    assert not types.inherits("late", "late") and not types.has_capability("late", "cap")
    base = types.register(NodeType(name="base", inherits=None, capabilities=frozenset({"cap"})))
    late = types.register(NodeType(name="late", inherits="base"))
    assert types.inherits("late", "base") and types.has_capability("late", "cap")
    late.dispose()
    assert not types.inherits("late", "base") and not types.has_capability("late", "cap")
    base.dispose()


def test_the_minimap_drawn_in_slices_is_the_whole_picture():
    import time

    from PySide6.QtCore import QRectF

    h = make()
    try:
        for index in range(6):
            h.run("import_image", str(make_png(f"map_{index}.png", 200, 150)), [index * 400 - 1000, index * 250 - 700])
        h.refresh()
        wait_for_images()
        mini = h.service("minimaps")["Main"]
        mini.wake()
        assert mini.isVisible()

        def drawn():
            mini.render_board()
            mini._sleep.stop()  # it stays for the test
            end = time.monotonic() + 10.0
            while mini._job is not None and time.monotonic() < end:
                APP.processEvents()
            assert mini._job is None, "the map was finished"
            return mini.image

        drawn()  # images decode at the size the map needs
        wait_for_images()
        image = drawn()
        scale, offset = mini._scale()
        whole = QImage(image.size(), image.format())
        whole.setDevicePixelRatio(image.devicePixelRatio())
        whole.fill(QColor(*h.view.background_spec().color))
        painter = QPainter(whole)
        painter.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        h.app.canvas.scene.render(painter, QRectF(offset.x(), offset.y(), mini.world.width() * scale,
                                                  mini.world.height() * scale), mini.world)
        painter.end()
        assert image == whole
    finally:
        h.close()


def test_starting_does_not_load_what_only_some_boards_need():
    """numpy (the scopes) and the update installer are imported on first use: ~130 ms of every start."""
    import os
    import subprocess
    import sys

    from harness import ROOT

    code = ("import os, sys; import harness; from pixelref.ui import create_app; app = create_app(['x']); "
            "print([m for m in ('numpy', 'pixelref.core.updates.flow') if m in sys.modules]); "
            "sys.stdout.flush(); os._exit(0)")
    env = {**os.environ, "PYTHONPATH": os.pathsep.join((str(ROOT), str(ROOT / "tests")))}
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60, env=env)
    assert done.stdout.strip().endswith("[]"), (done.stdout, done.stderr[-2000:])


def test_read_only_uri_is_what_pathlib_writes():
    from pathlib import Path

    from pixelref.builtins.library.store import read_only_uri

    for name in ("plain.sqlite", "a b/ü#?%.sqlite", "it's&=+,;@$!.db"):
        path = Path.cwd() / name
        assert read_only_uri(path).lower() == (path.resolve().as_uri() + "?mode=ro").lower()


def test_the_launcher_trusts_only_a_complete_install_for_its_own_python(monkeypatch):
    import importlib.util
    import sys
    import tempfile
    from pathlib import Path

    from harness import ROOT, skip

    if sys.platform == "win32":
        skip("the venv has one site-packages folder on Windows, whatever the Python")
    spec = importlib.util.spec_from_file_location("launcher_under_test", Path(ROOT) / "launch_pixelRef.py")
    launcher = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(launcher)
    with tempfile.TemporaryDirectory() as folder:
        venv = Path(folder)
        monkeypatch.setattr(launcher, "VENV_DIR", venv)
        python = venv / "python3.15"
        python.write_text("")

        def install(version: str, record: bool) -> None:
            site = venv / "lib" / version / "site-packages"
            for package, dist in (("PySide6", "pyside6_essentials"), ("shiboken6", "shiboken6")):
                (site / package).mkdir(parents=True, exist_ok=True)
                (site / package / "__init__.py").write_text("")
                (site / f"{dist}-6.12.0.dist-info").mkdir(exist_ok=True)
                if record:
                    (site / f"{dist}-6.12.0.dist-info" / "RECORD").write_text("")

        assert not launcher.deps_installed(python)
        install("python3.14", record=True)
        assert not launcher.deps_installed(python), "packages of the Python before an upgrade"
        install("python3.15", record=False)
        assert not launcher.deps_installed(python), "an interrupted install"
        install("python3.15", record=True)
        assert launcher.deps_installed(python)
