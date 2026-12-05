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


def _join_buttons(card):
    from PySide6.QtWidgets import QPushButton

    return [b for b in card.findChildren(QPushButton) if b.text() == "Join" and b.isVisible()]


def test_opening_a_board_someone_works_on_shows_the_card_and_join_works_from_it():
    from harness import make, tmp_dir

    from pixelref.builtins.collab import livelock

    folder = tmp_dir()
    path = folder / "live.pxref"
    a = headless()
    h = make()
    try:
        a.run("create_node", "annotation_rect", "Box")
        a.save_file(path)
        mai = share(a, "mai")
        assert livelock.read(path)["people"] == ["Mai"]
        tom = board(h.session, "tom")
        h.app.run_command("file.open_path", str(path), confirm=False)
        service = h.session.services.get("collab")
        card = service.card()
        assert pump(lambda: card.isVisible() and card.here is not None)
        assert card.here["people"] == ["Mai"] and len(_join_buttons(card)) == 1
        try:  # read-only until joined
            h.session.save_file(path)
        except Exception as exc:  # noqa: BLE001
            assert "Save As" in str(exc)
        else:
            raise AssertionError("saved over a board someone manages")
        _join_buttons(card)[0].click()
        assert pump(lambda: tom.active and not card.isVisible())
        assert pump(lambda: livelock.read(path)["people"] == ["Mai", "Tom"])
        assert "Box" in h.scene.nodes
    finally:
        close_all(h.session, a)
        h.close()


def test_live_boards_in_recent_folders_are_listed_and_joined_in_one_click():
    from harness import make, tmp_dir

    folder = tmp_dir()
    theirs, mine = folder / "theirs.pxref", folder / "mine.pxref"
    a = headless()
    h = make()
    try:
        a.run("create_node", "annotation_rect", "TheirBox")
        a.save_file(theirs)
        share(a, "mai")
        h.add_image("Img", 0, 0, w=40, h=40)
        h.session.save_file(mine)
        h.app.run_command("file.open_path", str(mine), confirm=False)
        tom = board(h.session, "tom")
        service = h.session.services.get("collab")
        service.scanner.scan_now()
        card = service.card()
        assert pump(lambda: card.isVisible())
        assert card.here is None and [e["board"].name for e in card.nearby] == ["theirs.pxref"]
        _join_buttons(card)[0].click()
        assert pump(lambda: tom.active and h.session.scene_path is not None
                    and h.session.scene_path.name == "theirs.pxref")
        assert "TheirBox" in h.scene.nodes and not card.isVisible()
    finally:
        close_all(h.session, a)
        h.close()


def test_the_card_can_be_dismissed_until_something_changes():
    from harness import make

    from pixelref.builtins.collab.sessions import SessionsCard

    h = make()
    try:
        card = SessionsCard(h.window, lambda e: None, lambda e: None, lambda: None)
        entry = {"board": __import__("pathlib").Path("/x/a.pxref"), "manager": "Mai", "people": ["Mai"],
                 "password": False}
        card.show_boards(None, [entry])
        assert card.isVisible()
        card.dismiss()
        card.show_boards(None, [entry])
        assert not card.isVisible()
        card.show_boards(None, [dict(entry, people=["Mai", "Ann"])])  # someone joined: show again
        assert card.isVisible()
    finally:
        h.close()


def test_alone_on_your_own_board_you_still_see_live_boards_nearby_in_the_card_and_menu():
    """Two people opened two copies of a board (same name, different folders): each manages a
    session of one. They must still find each other."""
    from harness import make, tmp_dir

    from PySide6.QtWidgets import QPushButton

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
        files = h.session.services.get("files")
        h.app.settings.scoped("plugins/file").setValue("recent_files", [str(own), str(shared)])
        assert len(files.recent_files()) == 2
        service.scanner.scan_now()
        card = service.card()
        assert pump(lambda: card.isVisible())
        assert [(e["board"], e["same_name"]) for e in card.nearby] == [(shared.resolve(), True)]
        blocks = [w for w in h.window.findChildren(QPushButton) if w.objectName() == "collabBlock"]
        assert any("1 live nearby" in w.text() for w in blocks), [w.text() for w in blocks]

        _join_buttons(card)[0].click()  # leaves the session of one, opens the shared copy, joins
        assert pump(lambda: tom.active and not tom.is_manager and h.session.scene_path is not None
                    and h.session.scene_path.parent == shared.parent.resolve())
        assert "OnTheShare" in h.scene.nodes
    finally:
        close_all(h.session, a)
        h.close()


def test_the_card_is_as_tall_as_its_rows_after_being_rebuilt_on_screen():
    from pathlib import Path

    from harness import APP, make

    from pixelref.builtins.collab.sessions import SessionsCard

    h = make()
    try:
        card = SessionsCard(h.window, lambda e: None, lambda e: None, lambda: None)
        entry = {"board": Path("/x/a.pxref"), "manager": "Mai", "people": ["Mai", "Tom"], "password": False}
        card.show_boards(None, [entry])
        card.show_boards(entry, [dict(entry, board=Path("/x/b.pxref"))])  # rebuilt while showing
        APP.processEvents()
        assert card.height() >= card.sizeHint().height() > 100, (card.height(), card.sizeHint())
        assert len(_join_buttons(card)) == 2
        for button in _join_buttons(card):
            assert card.rect().contains(button.geometry().center() + button.parentWidget().pos()
                                        if button.parentWidget() is not card else button.geometry().center())
    finally:
        h.close()
