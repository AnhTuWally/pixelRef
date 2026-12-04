"""Snapshots: take, restore (one undo step, after a "Before restoring" snapshot), keep images, export."""

from __future__ import annotations

import json

from harness import tmp_dir

PNG = b"\x89PNG\r\n\x1a\n" + b"pixels" * 10


def headless():
    from pixelref.core.session import Session

    return Session(make_current=False).start()


def test_restore_matches_the_snapshot_and_is_one_undo_step():
    from pixelref.core import ops

    session = headless()
    session.run("create_node", "annotation_rect", "Box", translate=[1, 2])
    taken = session.run("snapshots.take", "First")
    wanted = ops.state_hash(session.scene)
    session.run("set_attrs", "Box", {"translate": [500, 500]})
    session.run("create_node", "annotation_rect", "Extra")
    session.run("rename", "Box", "Moved")

    result = session.run("snapshots.restore", taken["id"])
    assert result["changes"] > 0 and result["skipped"] == 0
    assert ops.state_hash(session.scene) == wanted
    labels = [s["label"] for s in session.run("snapshots.list")]
    assert labels == ["Before restoring 'First'", "First"]

    session.undo.undo()
    assert "Extra" in session.scene.nodes and "Moved" in session.scene.nodes
    assert len(session.run("snapshots.list")) == 2  # undo never takes a snapshot away


def test_author_is_the_os_account():
    from pixelref.core.identity import current_identity

    session = headless()
    session.run("snapshots.take")
    author = session.run("snapshots.list")[0]["author"]
    assert author["user"] == current_identity().user


def test_snapshots_and_the_images_they_need_survive_save_and_reload():
    session = headless()
    asset = session.scene.add_asset(PNG, "image/png")
    session.run("create_node", "image", "Img", asset=asset)
    session.run("snapshots.take", "With image")
    session.run("delete", ["Img"])
    path = tmp_dir() / "board.pxref"
    session.save_file(path)
    usage = session.run("snapshots.usage")
    assert usage["image_count"] == 1 and usage["images"] == len(PNG)

    again = headless()
    again.open_file(path)
    assert asset in again.scene.assets  # kept for the snapshot though no item uses it
    again.run("snapshots.restore", "With image")
    assert again.scene.nodes["Img"].attrs["asset"] == asset

    again.run("snapshots.delete", "With image")
    again.run("snapshots.delete", "1")  # the "Before restoring" one
    again.run("delete", ["Img"])
    again.save_file(path)
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert "snapshots" not in payload and not payload.get("assets")


def test_export_clean_copy_leaves_the_board_alone():
    session = headless()
    asset = session.scene.add_asset(PNG, "image/png")
    session.run("create_node", "image", "Img", asset=asset)
    session.run("snapshots.take", "Kept")
    session.run("delete", ["Img"])
    session.scene.sections["edit_trail"] = {"users": [], "items": {}}
    out = session.run("snapshots.export_clean", (tmp_dir() / "clean").as_posix())
    payload = json.loads(open(out, encoding="utf-8").read())
    assert "snapshots" not in payload and "edit_trail" not in payload and not payload.get("assets")
    assert "snapshots" in session.scene.sections and "edit_trail" in session.scene.sections


def test_in_the_app_a_snapshot_carries_a_picture_and_the_panel_lists_it():
    from harness import make

    h = make()
    try:
        h.add_image("Img", 0, 0, w=100, h=50)
        h.refresh()
        h.run("snapshots.take", "Board")
        snapshot = h.run("snapshots.list")[0]
        assert snapshot["label"] == "Board" and snapshot["has_thumbnail"]
        h.app.run_command("panels.toggle", "snapshots")
        h.refresh()
        panels = h.app.panels
        from pixelref.builtins.snapshots.ui import SnapshotsPanel

        shown = [w for w in h.window.findChildren(SnapshotsPanel)]
        assert shown and shown[0].list.count() == 1, panels
        h.run("snapshots.take", "Second")
        assert shown[0].list.count() == 2 and "Second" in shown[0].list.item(0).text()
    finally:
        h.close()
