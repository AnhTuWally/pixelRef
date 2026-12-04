"""Shared boards: two or three sessions in one process, talking over localhost TLS."""

from __future__ import annotations

import time

from harness import APP, tmp_dir

PNG = b"\x89PNG\r\n\x1a\n" + b"shared-pixels" * 20


def headless():
    from pixelref.core.session import Session

    return Session(make_current=False).start()


def pump(condition, timeout=8.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        APP.processEvents()
        if condition():
            return True
        time.sleep(0.005)
    APP.processEvents()
    return condition()


def identity(user):
    from pixelref.core.identity import Identity

    return Identity(user=user, domain="STUDIO", sid=f"S-{user}", machine=f"{user}-pc")


def board(session, user):
    """The session's LiveBoard, acting as ``user``."""
    service = session.services.get("collab")
    live = service.board()
    live.identity = identity(user)
    live.display = user.title()
    return live


def share(session, user="mai", **kwargs):
    live = board(session, user)
    session.run("collab.share", port=0, **kwargs)
    return live


def join(manager_live, session, user, password="", path=None):
    live = board(session, user)
    result = {}
    if path is not None:
        assert session.services.get("collab").join_lock(path, password=password,
                                                        done=lambda ok, why: result.update(ok=ok, why=why))
    else:
        session.services.get("collab").join_code(manager_live.share_code("127.0.0.1"), password=password,
                                                 done=lambda ok, why: result.update(ok=ok, why=why))
    assert pump(lambda: "ok" in result), "join never finished"
    return live, result


def same(*sessions):
    from pixelref.core import ops

    hashes = {ops.state_hash(s.scene) for s in sessions}
    return len(hashes) == 1


def close_all(*sessions):
    for s in sessions:
        s.services.get("collab").leave()
    pump(lambda: False, timeout=0.1)


def test_join_with_a_code_gets_the_board_and_edits_flow_both_ways():
    a, b = headless(), headless()
    try:
        a.run("create_node", "annotation_rect", "Box")
        asset = a.scene.add_asset(PNG, "image/png")
        a.run("create_node", "image", "Img", asset=asset)
        manager = share(a)
        member, result = join(manager, b, "tom")
        assert result["ok"], result
        assert same(a, b) and b.scene.assets[asset].data == PNG
        assert {p["display"] for p in manager.peers.values()} == {"Mai", "Tom"}

        a.run("set_attrs", "Box", {"translate": [10, 20]})
        assert pump(lambda: b.scene.nodes["Box"].attrs["translate"] == [10, 20])
        b.run("create_node", "annotation_rect", "FromTom")
        assert pump(lambda: "FromTom" in a.scene.nodes)
        assert pump(lambda: not member.pending) and same(a, b)

        img2 = b.scene.add_asset(PNG + b"2", "image/png")
        b.run("create_node", "image", "Img2", asset=img2)
        assert pump(lambda: "Img2" in a.scene.nodes and img2 in a.scene.assets)
    finally:
        close_all(b, a)


def test_edit_trail_names_the_author_on_every_copy():
    a, b = headless(), headless()
    try:
        a.run("create_node", "annotation_rect", "Box")
        manager = share(a)
        member, _ = join(manager, b, "tom")
        b.run("set_attrs", "Box", {"translate": [5, 5]})
        assert pump(lambda: not member.pending)
        for s in (a, b):
            latest = s.run("edit_trail.get", "Box")[0]
            assert latest["kind"] == "moved" and latest["user"]["user"] == "tom", latest
    finally:
        close_all(b, a)


def test_same_property_last_change_wins_and_copies_converge():
    a, b, c = headless(), headless(), headless()
    try:
        a.run("create_node", "annotation_rect", "Box")
        manager = share(a)
        tom, _ = join(manager, b, "tom")
        ann, _ = join(manager, c, "ann")
        b.run("set_attrs", "Box", {"opacity": 0.2})
        c.run("set_attrs", "Box", {"opacity": 0.7})
        assert pump(lambda: not tom.pending and not ann.pending)
        assert pump(lambda: same(a, b, c)), [s.scene.nodes["Box"].attrs["opacity"] for s in (a, b, c)]
        b.run("set_attrs", "Box", {"translate": [1, 1]})
        c.run("set_attrs", "Box", {"stroke_color": [1, 2, 3]})
        assert pump(lambda: not tom.pending and not ann.pending and same(a, b, c))
        attrs = a.scene.nodes["Box"].attrs
        assert attrs["translate"] == [1, 1] and attrs["stroke_color"] == [1, 2, 3]
    finally:
        close_all(c, b, a)


def test_undo_takes_back_only_your_own_edits():
    a, b = headless(), headless()
    try:
        a.run("create_node", "annotation_rect", "Box")
        a.run("create_node", "annotation_rect", "Other")
        manager = share(a)
        member, _ = join(manager, b, "tom")
        b.run("set_attrs", "Box", {"translate": [50, 50]})
        assert pump(lambda: not member.pending)
        a.run("set_attrs", "Other", {"translate": [9, 9]})
        assert pump(lambda: b.scene.nodes["Other"].attrs["translate"] == [9, 9])
        assert b.undo.can_undo()
        b.undo.undo()  # Tom's move only
        assert pump(lambda: a.scene.nodes["Box"].attrs["translate"] == [0.0, 0.0])
        assert a.scene.nodes["Other"].attrs["translate"] == [9, 9]
        b.undo.redo()
        assert pump(lambda: a.scene.nodes["Box"].attrs["translate"] == [50, 50])

        # Someone changed it since: undo leaves their value alone.
        b.run("set_attrs", "Box", {"opacity": 0.5})
        assert pump(lambda: not member.pending)
        a.run("set_attrs", "Box", {"opacity": 0.9})
        assert pump(lambda: b.scene.nodes["Box"].attrs["opacity"] == 0.9)
        b.undo.undo()
        pump(lambda: False, timeout=0.2)
        assert a.scene.nodes["Box"].attrs["opacity"] == 0.9 and b.scene.nodes["Box"].attrs["opacity"] == 0.9
    finally:
        close_all(b, a)


def test_wrong_password_and_old_codes_are_refused():
    a, b = headless(), headless()
    try:
        manager = share(a, password="secret")
        _, result = join(manager, b, "tom", password="nope")
        assert not result["ok"] and "password" in result["why"], result
        _, result = join(manager, b, "tom", password="secret")
        assert result["ok"], result
        b.services.get("collab").leave()
        old = manager.share_code("127.0.0.1")
        manager.new_share_code()
        result = {}
        board(b, "tom")
        b.services.get("collab").join_code(old, password="secret", done=lambda ok, why: result.update(ok=ok))
        assert pump(lambda: "ok" in result) and not result["ok"]
    finally:
        close_all(b, a)


def test_joining_by_opening_the_board_from_the_shared_folder():
    from pixelref.builtins.collab import livelock

    folder = tmp_dir()
    path = folder / "shared.pxref"
    a, b = headless(), headless()
    try:
        a.run("create_node", "annotation_rect", "Box")
        a.save_file(path)
        manager = share(a)
        assert livelock.is_fresh(livelock.read(path))
        member, result = join(manager, b, "tom", path=path)
        assert result["ok"] and same(a, b) and b.scene_path == path
        tom = next(p for p in manager.peers.values() if p["display"] == "Tom")
        assert tom["can_manage"] and not tom["via_code"]
    finally:
        close_all(b, a)
    assert not livelock.lock_path(path).exists()  # the manager's app removed it on leaving


def test_snapshots_reach_everyone():
    a, b = headless(), headless()
    try:
        a.run("create_node", "annotation_rect", "Box")
        manager = share(a)
        join(manager, b, "tom")
        b.run("snapshots.take", "Tom's point")
        assert pump(lambda: [s["label"] for s in a.run("snapshots.list")] == ["Tom's point"])
        a.run("snapshots.rename", "Tom's point", "Renamed")
        assert pump(lambda: [s["label"] for s in b.run("snapshots.list")] == ["Renamed"])
    finally:
        close_all(b, a)


def test_drift_is_repaired_by_a_resync():
    from pixelref.builtins.collab import live as live_module

    a, b = headless(), headless()
    try:
        a.run("create_node", "annotation_rect", "Box")
        manager = share(a)
        member, _ = join(manager, b, "tom")
        b.scene.nodes["Box"].attrs["opacity"] = 0.123  # a copy drifting (never happens through commands)
        old = live_module.HASH_EVERY
        live_module.HASH_EVERY = 1
        try:
            a.run("set_attrs", "Box", {"translate": [3, 3]})
            assert pump(lambda: same(a, b))
        finally:
            live_module.HASH_EVERY = old
    finally:
        close_all(b, a)


def test_member_sees_the_end_when_the_manager_leaves():
    a, b = headless(), headless()
    try:
        manager = share(a)
        member, _ = join(manager, b, "tom")
        reasons = []
        member.ended.connect(reasons.append)
        a.services.get("collab").leave()
        assert pump(lambda: reasons) and not member.active and b.undo.override is None
    finally:
        close_all(b, a)
