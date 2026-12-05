"""Ghost ink: fading suggestion strokes that never touch the board; relayed on a shared board."""

from __future__ import annotations

from PySide6.QtCore import Qt

from test_collab_session import board, close_all, headless, join, pump


def test_a_stroke_holds_then_fades_and_is_forgotten():
    from pixelref.builtins.ghost_ink import GhostStrokes

    now = [100.0]
    strokes = GhostStrokes(clock=lambda: now[0])
    strokes.hold, strokes.fade = 3.0, 1.5
    key = strokes.begin("me", "#ff0000", 4, "", [0, 0])
    strokes.extend(key, [[1, 1], [2, 2]])
    now[0] += 60
    assert strokes.opacity(key) == 1.0  # still being drawn
    strokes.end(key)
    now[0] += 2.9
    assert strokes.opacity(key) == 1.0
    now[0] += 0.85
    assert 0.4 < strokes.opacity(key) < 0.6
    now[0] += 1.0
    assert strokes.opacity(key) == 0.0 and not strokes.prune() and not strokes.strokes


def test_drawing_with_the_ghost_pen_makes_no_node_no_undo_step_and_reaches_others():
    from harness import make

    h = make()
    b = headless()
    try:
        h.add_image("Img", 0, 0, w=100, h=60)
        h.refresh()
        mai = board(h.session, "mai")
        h.run("collab.share", port=0)
        tom, _ = join(mai, b, "tom")
        received = []
        tom.relayed.connect(lambda channel, who, data: received.append((channel, data.get("kind"))))
        nodes, revision = set(h.scene.nodes), h.session.revision
        can_undo = h.session.undo.can_undo()

        h.set_tool("ghost_pen")
        h.drag(h.vp(200, 200), h.vp(300, 260), steps=8)
        ghost = h.session.services.get("ghost_ink")
        assert len(ghost.strokes) == 1 and len(next(iter(ghost.strokes.values()))["points"]) > 3
        assert set(h.scene.nodes) == nodes and h.session.revision == revision
        assert h.session.undo.can_undo() == can_undo
        assert pump(lambda: ("ghost", "end") in received)
        assert ("ghost", "begin") in received and ("ghost", "points") in received
        assert h.run("edit_trail.get", "Img") == [] or all(e["kind"] != "ghost" for e in h.run("edit_trail.get", "Img"))

        # Right-click keeps it as a real stroke (a normal, shared edit).
        h.mouse("press", h.vp(250, 230), button=Qt.RightButton)
        h.mouse("release", h.vp(250, 230), button=Qt.RightButton)
        assert not ghost.strokes
        assert pump(lambda: any(n.node_type == "annotation_path" for n in b.scene.nodes.values()))
        assert ("ghost", "drop") in received
    finally:
        close_all(b, h.session)
        h.close()


def test_strokes_from_others_are_drawn_and_cleared():
    from harness import make

    h = make()
    b = headless()
    try:
        mai = board(h.session, "mai")
        h.run("collab.share", port=0)
        tom, _ = join(mai, b, "tom")
        ghost = h.session.services.get("ghost_ink")
        tom.relay("ghost", {"kind": "begin", "key": "1", "width": 3, "level": "", "point": [0, 0]})
        tom.relay("ghost", {"kind": "points", "key": "1", "points": [[5, 5], [9, 9]]})
        assert pump(lambda: any(len(s["points"]) == 3 for s in ghost.strokes.values()))
        stroke = next(iter(ghost.strokes.values()))
        assert stroke["owner"] == tom.peer_id and stroke["color"] == tom.color
        h.refresh()
        h.view.viewport().repaint()  # the overlay paints without errors
        tom.relay("ghost", {"kind": "clear"})
        assert pump(lambda: not ghost.strokes)
    finally:
        close_all(b, h.session)
        h.close()


def test_presence_reaches_others_and_shows_who_holds_what():
    from harness import make

    h = make()
    b = headless()
    try:
        h.add_image("Img", 0, 0, w=100, h=60)
        h.refresh()
        mai = board(h.session, "mai")
        h.run("collab.share", port=0)
        tom, _ = join(mai, b, "tom")
        seen = []
        tom.relayed.connect(lambda channel, who, data: seen.append(data) if channel == "presence" else None)
        h.run("select", ["Img"])
        img = h.scene.nodes["Img"].id
        assert pump(lambda: any(img in d.get("sel", []) for d in seen))

        tom.relay("presence", {"level": "", "sel": [img], "x": 20.0, "y": 30.0})
        tom.hold([img])
        assert pump(lambda: mai.holds.get(img) == tom.peer_id)
        from pixelref.builtins.collab.presence import Presence

        assert pump(lambda: any(isinstance(getattr(fn, "__self__", None), Presence)
                                and fn.__self__.others.get(tom.peer_id) for fn in _overlays(h)))
        h.view.viewport().repaint()  # cursor, outline and "Tom is moving this" paint without errors
    finally:
        close_all(b, h.session)
        h.close()


def _overlays(h):
    return [painter for _order, painter in h.session.extensions.contributions("canvas.overlays")]
