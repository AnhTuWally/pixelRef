"""Shared boards in the app: the Collaborate menu, the people block and soft locks on real drags."""

from __future__ import annotations

from test_collab_session import board, close_all, headless, join, pump, share


def test_a_drag_on_an_item_someone_holds_snaps_back_and_a_free_one_reaches_everyone():
    from harness import make

    h = make()
    b = headless()
    try:
        h.add_image("Img", 0, 0, w=100, h=60)
        h.refresh()
        mai = board(h.session, "mai")
        h.run("collab.share", port=0)
        tom, result = join(mai, b, "tom")
        assert result["ok"], result
        img = h.scene.nodes["Img"].id

        tom.hold([img])
        assert pump(lambda: mai.holds.get(img) == tom.peer_id)
        h.run("select", ["Img"])
        h.drag(h.vp(50, 30), h.vp(150, 90))
        pump(lambda: False, timeout=0.2)
        assert h.scene.nodes["Img"].attrs["translate"] == [0, 0], h.scene.nodes["Img"].attrs["translate"]
        assert not mai.my_holds

        tom.release()
        assert pump(lambda: not mai.holds)
        h.run("select", ["Img"])
        h.drag(h.vp(50, 30), h.vp(150, 90))
        assert pump(lambda: b.scene.nodes["Img"].attrs["translate"] != [0, 0])
        assert b.scene.nodes["Img"].attrs["translate"] == h.scene.nodes["Img"].attrs["translate"]
        assert pump(lambda: not tom.holds)  # released when the drag ended

        actions = h.app.actions
        assert actions.get("collab.share_dialog") is not None and actions.get("collab.leave_board") is not None
        from PySide6.QtWidgets import QPushButton

        blocks = [w for w in h.window.findChildren(QPushButton) if w.objectName() == "collabBlock"]
        assert any("2 people" in w.text() for w in blocks), [w.text() for w in blocks]
    finally:
        close_all(b, h.session)
        h.close()


def _block(h):
    from PySide6.QtWidgets import QPushButton

    blocks = [w for w in h.window.findChildren(QPushButton) if w.objectName() == "collabBlock"]
    return blocks[0] if blocks else None


def _menu_texts(h):
    """Every action of the status-bar block's menu, sub-menus included, as (path, action)."""
    menu = h.session.services.get("collab").live_menu()
    found = []

    def walk(m, path):
        for action in m.actions():
            if action.menu() is not None:
                walk(action.menu(), path + [action.text()])
            elif action.text():
                found.append((" > ".join(path + [action.text()]), action))

    walk(menu, [])
    _menu_texts.keep = menu  # the menu has no parent: keep it alive while its actions are used
    return found


def _trigger(h, text):
    for label, action in _menu_texts(h):
        if label.endswith(text):
            action.trigger()
            return label
    raise AssertionError(f"no {text!r} in {[t for t, _ in _menu_texts(h)]}")


def test_nothing_pops_up_when_a_board_is_live_the_status_bar_offers_join():
    from harness import make, tmp_dir

    from pixelref.builtins.collab import livelock

    folder = tmp_dir()
    path = folder / "live.pxref"
    a = headless()
    h = make()
    try:
        a.run("create_node", "annotation_rect", "Box")
        a.save_file(path)
        share(a, "mai")
        assert livelock.read(path)["people"] == ["Mai"]
        tom = board(h.session, "tom")
        windows_before = {id(w) for w in h.window.findChildren(object)}
        h.app.run_command("file.open_path", str(path), confirm=False)
        block = _block(h)
        assert pump(lambda: block.isVisible() and "Mai on this board · Join" in block.text()), block.text()
        new_frames = [w for w in h.window.findChildren(object)
                      if id(w) not in windows_before and w.objectName() == "liveBoardsCard"]
        assert not new_frames  # no card, no dialog
        try:  # read-only until joined
            h.session.save_file(path)
        except Exception as exc:  # noqa: BLE001
            assert "Save As" in str(exc)
        else:
            raise AssertionError("saved over a board someone manages")
        assert _trigger(h, "Join Mai")
        assert pump(lambda: tom.active and "Shared · 2 people" in block.text()), block.text()
        assert pump(lambda: livelock.read(path)["people"] == ["Mai", "Tom"])
        assert "Box" in h.scene.nodes
    finally:
        close_all(h.session, a)
        h.close()


def test_live_boards_nearby_are_counted_in_the_status_bar_and_joined_from_its_menu():
    """Two people opened two copies of a board (same name, different folders): each manages a
    session of one. They must still find each other."""
    from harness import make, tmp_dir

    share_folder, own_folder = tmp_dir(), tmp_dir()
    shared, own = share_folder / "Peachy.pxref", own_folder / "Peachy.pxref"
    a = headless()
    h = make()
    try:
        a.run("create_node", "annotation_rect", "OnTheShare")
        a.save_file(shared)
        share(a, "dan")
        h.add_image("Img", 0, 0, w=40, h=40)
        h.session.save_file(own)
        service = h.session.services.get("collab")
        tom = board(h.session, "tom")
        service.share()  # what opening it does: a session of one, on the local copy
        h.app.settings.scoped("plugins/file").setValue("recent_files", [str(own), str(shared)])
        service.scanner.scan_now()
        block = _block(h)
        assert pump(lambda: "1 live nearby" in block.text()), block.text()
        labels = [t for t, _ in _menu_texts(h)]
        assert any("Peachy.pxref  ·  ★ Dan  (same name as yours) > Join" in t for t in labels), labels
        _trigger(h, "(same name as yours) > Join")  # leaves the session of one, opens the shared copy, joins
        assert pump(lambda: tom.active and not tom.is_manager and h.session.scene_path is not None
                    and h.session.scene_path.parent == shared.parent.resolve())
        assert "OnTheShare" in h.scene.nodes
    finally:
        close_all(h.session, a)
        h.close()


def test_the_status_bar_only_changes_when_something_changed():
    from harness import make

    h = make()
    try:
        service = h.session.services.get("collab")
        block = _block(h)
        assert block is not None and "Start sharing" in block.text()  # nothing live: the offer to share
        texts = []
        original = block.setText
        block.setText = lambda text: (texts.append(text), original(text))
        for _ in range(3):
            service.refresh_live()
        assert texts == []
    finally:
        h.close()


def test_start_sharing_in_the_status_bar_shares_the_board_in_one_click():
    from harness import make, tmp_dir

    from pixelref.builtins.collab import livelock

    path = tmp_dir() / "mine.pxref"
    h = make()
    try:
        h.add_image("Img", 0, 0, w=40, h=40)
        h.session.save_file(path)
        h.app.run_command("file.open_path", str(path), confirm=False)
        service = h.session.services.get("collab")
        pump(lambda: False, timeout=0.2)  # the opened-board handling runs after the event
        assert not (service.live is not None and service.live.active), "opening a board doesn't share it"
        block = _block(h)
        assert block.isVisible() and "Start sharing" in block.text(), block.text()
        service._settings().setValue("port", 0)  # noqa: SLF001  (any free port)
        block.click()
        assert pump(lambda: "Shared · 1 person · you manage it" in block.text()), block.text()
        assert livelock.read(path) is not None, "others who open it from its folder find the manager"
        assert "Start sharing this board" not in [t for t, _ in _menu_texts(h)]
        _trigger(h, "Leave")
        assert pump(lambda: "Start sharing" in block.text()), block.text()
    finally:
        close_all(h.session)
        h.close()
