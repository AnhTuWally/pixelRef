"""Edit trail: who edited each item, when and how (no values), merged, capped, kept through undo."""

from __future__ import annotations

from harness import tmp_dir


def headless():
    from pixelref.core.session import Session

    return Session(make_current=False).start()


def kinds(session, name):
    return [(e["kind"], e["count"]) for e in session.run("edit_trail.get", name)]


def test_kinds_and_author_of_ordinary_edits():
    from pixelref.core.identity import current_identity

    s = headless()
    s.run("create_node", "annotation_rect", "Box")
    s.run("set_attrs", "Box", {"translate": [10, 0]})
    s.run("set_attrs", "Box", {"rotate": 15.0})
    s.run("set_attrs", "Box", {"stroke_color": [0, 0, 255]})
    s.run("rename", "Box", "Frame")
    entries = s.run("edit_trail.get", "Frame")
    assert [e["kind"] for e in entries] == ["renamed", "edited", "transformed", "moved", "created"]
    assert entries[0]["user"]["user"] == current_identity().user and not entries[0]["verified"]


def test_repeated_edits_merge_and_the_cap_keeps_created():
    from pixelref.builtins.edit_trail import LIMIT

    s = headless()
    trail = s.services.get("edit_trail")
    clock = [1000.0]
    trail.clock = lambda: clock[0]
    s.run("create_node", "annotation_rect", "Box")
    for step in range(6):  # a nudge burst: one entry
        clock[0] += 2
        s.run("set_attrs", "Box", {"translate": [step + 1, 0]})
    assert kinds(s, "Box") == [("moved", 6), ("created", 1)]

    for step in range(LIMIT + 10):  # far apart in time and alternating kinds: separate entries
        clock[0] += 120
        key = "opacity" if step % 2 else "translate"
        s.run("set_attrs", "Box", {key: 0.5 + step / 1000} if key == "opacity" else {key: [step, step]})
    got = kinds(s, "Box")
    assert len(got) == LIMIT + 1 and got[-1] == ("created", 1)


def test_undo_is_recorded_and_never_erases_the_trail():
    s = headless()
    s.run("create_node", "annotation_rect", "Box")
    s.run("set_attrs", "Box", {"translate": [5, 5]})
    s.undo.undo()
    assert [k for k, _ in kinds(s, "Box")] == ["undone", "moved", "created"]
    s.undo.redo()
    assert kinds(s, "Box")[0][0] == "redone"


def test_duplicates_and_pastes_are_named_as_such():
    s = headless()
    s.run("create_node", "annotation_rect", "Box")
    s.selection.set(["Box"])
    copies = s.run("duplicate", ["Box"])
    assert kinds(s, copies[0])[0][0] == "duplicated"


def test_trail_survives_save_and_reload_and_dead_items_are_pruned_unless_a_snapshot_holds_them():
    s = headless()
    s.run("create_node", "annotation_rect", "Kept")
    s.run("create_node", "annotation_rect", "Snapped")
    s.run("snapshots.take", "Has Snapped")
    s.run("create_node", "annotation_rect", "Gone")  # made after the snapshot: nothing can bring it back
    gone_id = s.scene.nodes["Gone"].id
    s.run("delete", ["Gone", "Snapped"])
    path = tmp_dir() / "trail.pxref"
    s.save_file(path)
    items = s.scene.sections["edit_trail"]["items"]
    assert gone_id not in items and len(items) == 2

    again = headless()
    again.open_file(path)
    assert kinds(again, "Kept") == [("created", 1)]
    again.run("snapshots.restore", "Has Snapped")
    assert [k for k, _ in kinds(again, "Snapped")] == ["restored", "created"]


def test_merged_list_for_several_items():
    s = headless()
    s.run("create_node", "annotation_rect", "A")
    s.run("create_node", "annotation_rect", "B")
    trail = s.services.get("edit_trail")
    merged = trail.merged(["A", "B"])
    assert {e["item"] for e in merged} == {"A", "B"}


def test_inspector_section_lists_the_trail():
    from harness import make

    h = make()
    try:
        h.add_image("Img", 0, 0, w=80, h=40)
        h.run("set_attrs", "Img", {"translate": [30, 0]})
        h.select(["Img"])
        h.refresh()
        from PySide6.QtWidgets import QLabel

        h.section("edit_trail").set_expanded(True)  # behind the "More" row until opened
        texts = [label.text() for label in h.window.findChildren(QLabel) if "·" in label.text()]
        assert any("moved" in t for t in texts) and any("created" in t for t in texts), texts
    finally:
        h.close()
