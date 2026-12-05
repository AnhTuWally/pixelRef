"""Shared boards in the app: the Collaborate menu, the people block and soft locks on real drags."""

from __future__ import annotations

from test_collab_session import board, close_all, headless, join, pump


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
