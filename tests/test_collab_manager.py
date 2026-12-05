"""Shared boards: soft locks, saving through the manager, and the manager role moving around."""

from __future__ import annotations

from harness import tmp_dir
from test_collab_session import board, close_all, headless, join, pump, same, share


def node_id(session, name):
    return session.scene.nodes[name].id


def shared_board(*users):
    """A saved board in a temp folder managed by the first session; the others joined by opening it."""
    folder = tmp_dir()
    path = folder / "shared.pxref"
    sessions = [headless() for _ in users]
    first = sessions[0]
    first.run("create_node", "annotation_rect", "Box")
    first.save_file(path)
    lives = [share(first, users[0])]
    for session, user in zip(sessions[1:], users[1:]):
        live, result = join(lives[0], session, user, path=path)
        assert result["ok"], result
        lives.append(live)
    return path, sessions, lives


# ---- Soft locks -----------------------------------------------------------------------------------


def test_a_held_item_is_refused_to_others_and_freed_on_release():
    path, (a, b), (mai, tom) = shared_board("mai", "tom")
    try:
        box = node_id(a, "Box")
        assert tom.hold([box]) is None
        assert pump(lambda: a.services.get("collab").live.holds.get(box) == tom.peer_id)
        holder = mai.hold([box])
        assert holder is not None and holder["display"] == "Tom"
        assert pump(lambda: tom.holds.get(box) == tom.peer_id)  # everyone sees who holds it
        tom.release()
        assert pump(lambda: not mai.holds and not tom.holds)
        assert mai.hold([box]) is None
        mai.release()
    finally:
        close_all(b, a)


def test_the_second_of_two_simultaneous_grabs_is_refused():
    path, (a, b), (mai, tom) = shared_board("mai", "tom")
    try:
        box = node_id(a, "Box")
        refused = []
        tom.hold_refused.connect(refused.append)
        tom.hold([box])       # on its way to the manager…
        mai.hold([box])       # …who grabs it first
        assert pump(lambda: refused) and refused[0] == mai.peer_id
        assert mai.holds.get(box) == mai.peer_id
    finally:
        close_all(b, a)


def test_holds_end_when_the_holder_goes_quiet_or_leaves():
    from pixelref.builtins.collab import live as live_module

    path, (a, b), (mai, tom) = shared_board("mai", "tom")
    try:
        box = node_id(a, "Box")
        old = live_module.HOLD_SECONDS
        live_module.HOLD_SECONDS = 0.2
        try:
            tom.hold([box])
            assert pump(lambda: box in mai.holds)
            assert pump(lambda: box not in mai.holds and box not in tom.holds, timeout=3)
        finally:
            live_module.HOLD_SECONDS = old
        tom.hold([box])
        assert pump(lambda: box in mai.holds)
        b.services.get("collab").leave()
        assert pump(lambda: box not in mai.holds)
    finally:
        close_all(b, a)


# ---- Saving -----------------------------------------------------------------------------------------


def test_anyones_save_writes_the_managers_file_and_clears_everyones_dot():
    from pixelref.core.session import Session

    path, (a, b), (mai, tom) = shared_board("mai", "tom")
    try:
        saved_by = []
        mai.saved.connect(saved_by.append)
        b.run("set_attrs", "Box", {"translate": [7, 7]})
        assert pump(lambda: not tom.pending)
        assert a.unsaved and b.unsaved
        assert b.save_file(path) == path
        assert pump(lambda: not a.unsaved and not b.unsaved)
        assert saved_by == ["Tom"]
        disk = Session(make_current=False).start()
        disk.open_file(path)
        assert disk.scene.nodes["Box"].attrs["translate"] == [7, 7]
    finally:
        close_all(b, a)


def test_save_as_elsewhere_writes_a_private_copy():
    from pixelref.core.session import Session

    path, (a, b), (mai, tom) = shared_board("mai", "tom")
    try:
        copy = path.parent / "mine.pxref"
        b.run("set_attrs", "Box", {"opacity": 0.4})
        assert pump(lambda: not tom.pending)
        assert b.save_file(copy) == copy and b.scene_path == path  # still on the shared board
        disk = Session(make_current=False).start()
        disk.open_file(copy)
        assert disk.scene.nodes["Box"].attrs["opacity"] == 0.4
    finally:
        close_all(b, a)


# ---- The manager role -------------------------------------------------------------------------------


def test_handing_the_role_over():
    from pixelref.builtins.collab import livelock

    path, (a, b, c), (mai, tom, ann) = shared_board("mai", "tom", "ann")
    try:
        assert a.run("collab.make_manager", "tom") == "Tom"
        assert pump(lambda: tom.is_manager and mai.role == "member" and mai.link is not None
                    and ann.link is not None and not ann.orphaned and len(tom.peers) == 3, timeout=10)
        assert livelock.read(path)["manager_count"] == 2
        a.run("set_attrs", "Box", {"translate": [4, 4]})
        assert pump(lambda: not mai.pending and same(a, b, c))
        c.save_file(path)
        assert pump(lambda: not a.unsaved and not b.unsaved and not c.unsaved)
    finally:
        close_all(c, a, b)


def test_become_manager_after_the_manager_drops():
    from pixelref.core.session import Session

    path, (a, b, c), (mai, tom, ann) = shared_board("mai", "tom", "ann")
    try:
        lost = []
        tom.manager_lost.connect(lambda name, may: lost.append((name, may)))
        mai._shutdown_hub("crashed")  # noqa: SLF001  (the lock stays, as after a crash)
        mai._stop_local("crashed")  # noqa: SLF001
        assert pump(lambda: lost and tom.orphaned and ann.orphaned)
        assert lost[0] == ("Mai", True)
        c.run("set_attrs", "Box", {"opacity": 0.3})  # Ann keeps working meanwhile
        assert b.run("collab.become_manager") is True
        assert pump(lambda: ann.link is not None and not ann.orphaned and not ann.pending, timeout=10)
        assert pump(lambda: b.scene.nodes["Box"].attrs["opacity"] == 0.3)
        b.save_file(path)
        disk = Session(make_current=False).start()
        disk.open_file(path)
        assert disk.scene.nodes["Box"].attrs["opacity"] == 0.3
    finally:
        close_all(c, b, a)


def test_an_old_manager_that_was_cut_off_stops_saving():
    from pixelref.builtins.collab import livelock
    from pixelref.core.errors import SceneError

    path, (a, b), (mai, tom) = shared_board("mai", "tom")
    try:
        lock = livelock.read(path)
        lock.update(claim="someone-else", manager_count=lock["manager_count"] + 1)
        livelock._write(livelock.lock_path(path), lock)  # noqa: SLF001  (another app took over)
        try:
            a.save_file(path)
        except SceneError:
            pass
        else:
            raise AssertionError("the old manager saved over the new one's board")
        assert not mai.is_manager
    finally:
        close_all(b, a)


def test_opening_a_board_shares_it_or_offers_to_join():
    folder = tmp_dir()
    path = folder / "open.pxref"
    a, b = headless(), headless()
    try:
        a.run("create_node", "annotation_rect", "Box")
        a.save_file(path)
        board(a, "mai")
        service = a.services.get("collab")
        assert service.opened(path) == "", "off by default: opening a board doesn't share it"
        service._settings().setValue("share_opened", True)  # noqa: SLF001
        assert service.opened(path) == "managing"
        b.open_file(path)
        board(b, "tom")
        assert b.services.get("collab").opened(path) == "join"
        b.services.get("collab").read_only_copy(path)
        try:
            b.save_file(path)
        except Exception as exc:  # noqa: BLE001
            assert "Save As" in str(exc)
        else:
            raise AssertionError("a read-only copy saved over the shared board")
    finally:
        close_all(b, a)
