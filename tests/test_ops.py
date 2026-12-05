"""core.ops: id-keyed change batches (capture, apply, invert) and core.identity."""

from __future__ import annotations

import json


def headless():
    from pixelref.core.session import Session

    return Session(make_current=False).start()


def copy_of(session):
    """A second session holding the same document (same ids)."""
    other = headless()
    other.load_text(session.serialize())
    return other


def converges(source, target, batch):
    from pixelref.core import ops

    report = ops.apply_ops(target.scene, json.loads(json.dumps(batch)))  # through JSON, like the network
    assert not report.skipped, report.skipped
    assert ops.state_hash(source.scene) == ops.state_hash(target.scene)


def test_every_kind_of_change_round_trips_to_a_copy():
    from pixelref.core import ops

    a = headless()
    a.run("create_node", "group", "G")
    a.run("create_node", "annotation_rect", "Box", translate=[1, 2])
    a.run("create_node", "annotation_rect", "Other")
    b = copy_of(a)
    tracker = ops.Tracker(a.scene)

    a.run("set_attrs", "Box", {"translate": [50, 60], "stroke_color": [0, 255, 0]})
    a.run("rename", "Other", "Renamed")
    a.run("parent", ["Box"], "G")
    a.run("create_node", "annotation_rect", "New", parent="G", index=0)
    batch = tracker.changes()
    kinds = {op["op"] for op in batch}
    assert {"attrs", "rename", "reparent", "create"} <= kinds, kinds
    converges(a, b, batch)

    a.run("delete", ["G"])  # with its children
    batch = tracker.changes()
    assert [op["op"] for op in batch] == ["delete"] and len(batch[0]["subtree"]) == 3
    converges(a, b, batch)
    assert tracker.changes() == []


def test_order_changes_and_inverse_batches_restore_the_previous_state():
    from pixelref.core import ops

    a = headless()
    for name in "ABCD":
        a.run("create_node", "annotation_rect", name)
    b = copy_of(a)
    tracker = ops.Tracker(a.scene)
    before = ops.state_hash(a.scene)

    a.scene.restack(["D", "C", "B", "A"])
    a.run("set_attrs", "A", {"opacity": 0.5})
    a.run("delete", ["B"])
    batch = tracker.changes()
    assert any(op["op"] == "order" for op in batch)
    converges(a, b, batch)

    report = ops.apply_ops(a.scene, ops.invert(batch))
    assert not report.skipped
    assert ops.state_hash(a.scene) == before


def test_undo_and_whole_scene_reloads_are_seen_by_the_tracker():
    from pixelref.core import ops

    a = headless()
    a.run("create_node", "annotation_rect", "Box")
    b = copy_of(a)
    tracker = ops.Tracker(a.scene)
    a.run("set_attrs", "Box", {"translate": [9, 9]})
    converges(a, b, tracker.changes())
    a.undo.undo()  # restores a whole snapshot (document.replaced)
    batch = tracker.changes()
    assert [op["op"] for op in batch] == ["attrs"] and "translate" in batch[0]["changes"]
    converges(a, b, batch)


def test_stale_ops_are_skipped_and_only_if_current_keeps_later_edits():
    from pixelref.core import ops

    a = headless()
    a.run("create_node", "annotation_rect", "Box")
    tracker = ops.Tracker(a.scene)
    a.run("set_attrs", "Box", {"opacity": 0.5})
    mine = tracker.changes()
    a.run("set_attrs", "Box", {"opacity": 0.25})  # someone else, later
    tracker.changes()
    ops.apply_ops(a.scene, ops.invert(mine), only_if_current=True)
    assert a.scene.nodes["Box"].attrs["opacity"] == 0.25  # the later edit wins

    report = ops.apply_ops(a.scene, [{"op": "attrs", "id": "nope", "changes": {"opacity": {"n": 1.0}}}])
    assert len(report.skipped) == 1


def test_name_clashes_get_a_suffix_but_keep_their_id():
    from pixelref.core import ops

    a = headless()
    a.run("create_node", "annotation_rect", "Box")
    op = {"op": "create", "id": "fixed-id", "type": "annotation_rect", "name": "Box", "parent": None,
          "index": None, "attrs": {}}
    ops.apply_ops(a.scene, [op])
    assert a.scene.by_id["fixed-id"] == "Box_1"


def test_batch_assets_finds_image_hashes():
    from pixelref.core import ops

    a = headless()
    asset = a.scene.add_asset(b"\x89PNG\r\n\x1a\nfake", "image/png")
    tracker = ops.Tracker(a.scene)
    a.run("create_node", "image", "Img", asset=asset)
    assert ops.batch_assets(tracker.changes(), a.scene) == {asset}


def test_identity_of_this_process():
    from pixelref.core.identity import Identity, current_identity

    me = current_identity()
    assert me.user and not me.verified
    again = Identity.from_dict(json.loads(json.dumps(me.to_dict())))
    assert again == me and again.key == me.key
    assert Identity(user="tom", domain="STUDIO").account == "STUDIO\\tom"
