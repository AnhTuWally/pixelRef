"""Under the hood: attribute connections, the evaluator, utility nodes, facets and the Node Editor."""

from __future__ import annotations

import time

from harness import APP, headless, make, raises, tmp_dir

from pixelref.builtins.hood import plugs as P
from pixelref.builtins.hood.graph import GraphState
from pixelref.plugin_api import CommandError, SceneError


def _error(fn, *args, **kwargs) -> str:
    try:
        fn(*args, **kwargs)
    except (SceneError, CommandError) as exc:
        return str(exc)
    raise AssertionError("no error was raised")


def _two(h):
    h.add_image("A", 0, 0)
    h.add_image("B", 400, 0)
    h.refresh()


# ---- Core wiring --------------------------------------------------------------------------------


def test_connect_drives_live_in_the_same_undo_step():
    h = headless()
    try:
        _two(h)
        conn = h.run("hood.connect", "A.opacity", "B.opacity")
        assert h.type_of(conn) == "attr_connection"
        h.run("set_attr", "A.opacity", 0.25)
        assert h.attr("B", "opacity") == 0.25
        assert h.run("hood.driver_of", "B.opacity") == "A.opacity"
        h.undo()
        assert h.attr("A", "opacity") == 1.0 and h.attr("B", "opacity") == 1.0
        h.redo()
        assert h.attr("B", "opacity") == 0.25
    finally:
        h.close()


def test_connecting_pushes_the_current_value_and_replaces_an_old_driver():
    h = headless()
    try:
        _two(h)
        h.add_image("C", 800, 0)
        h.run("set_attr", "A.opacity", 0.5)
        h.run("set_attr", "C.opacity", 0.75)
        h.run("hood.connect", "A.opacity", "B.opacity")
        assert h.attr("B", "opacity") == 0.5
        h.run("hood.connect", "C.opacity", "B.opacity")
        assert h.attr("B", "opacity") == 0.75
        assert len(h.nodes_of("attr_connection")) == 1
        assert h.run("hood.driver_of", "B.opacity") == "C.opacity"
    finally:
        h.close()


def test_equal_values_are_not_written_again():
    h = headless()
    try:
        _two(h)
        h.run("hood.connect", "A.opacity", "B.opacity")
        hood = h.service("hood")
        seen = []
        token = h.session.scene.event_stream.on("node.attr_changed",
                                                lambda e: seen.append((e.payload["name"], e.payload["attr"])))
        try:
            h.run("set_attr", "A.rotate", 10.0)  # not connected: nothing to propagate
            assert ("B", "opacity") not in seen
            before = hood.evaluator.write_count
            h.run("set_attr", "A.opacity", 1.0)  # same value as B already has
            assert hood.evaluator.write_count == before
        finally:
            token.dispose()
    finally:
        h.close()


def test_cycles_are_refused_with_their_path():
    h = headless()
    try:
        _two(h)
        h.run("hood.connect", "A.opacity", "B.opacity")
        message = _error(h.run, "hood.connect", "B.opacity", "A.opacity")
        assert "cycle" in message.lower() and "A.opacity" in message, message
        # Different attributes both ways are fine (plug level, not node level).
        h.run("hood.connect", "B.rotate", "A.rotate")
    finally:
        h.close()


def test_conversions_and_components():
    h = headless()
    try:
        _two(h)
        h.run("hood.connect", "A.rotate", "B.translate.x")
        h.run("set_attr", "A.rotate", 33.5)
        assert h.attr("B", "translate") == [33.5, 0.0]
        h.run("hood.connect", "A.opacity", "B.visibility")  # float -> flag
        h.run("set_attr", "A.opacity", 0.0)
        assert h.attr("B", "visibility") == 0
        with raises(CommandError):
            h.run("hood.connect", "A.translate", "B.tags")  # vector into a list of text
        with raises(CommandError):
            h.run("hood.connect", "A.opacity", "B.world_opacity")  # computed: output only
    finally:
        h.close()


def test_driven_attributes_are_guarded_until_disconnected():
    h = headless()
    try:
        _two(h)
        h.run("hood.connect", "A.translate.x", "B.translate.x")
        message = _error(h.run, "set_attr", "B.translate", [5.0, 7.0])
        assert "driven by" in message, message
        # Changing only the free component is fine.
        h.run("set_attr", "B.translate", [0.0, 7.0])
        assert h.attr("B", "translate") == [0.0, 7.0]
        h.run("set_attr", "A.translate", [12.0, 0.0])
        assert h.attr("B", "translate") == [12.0, 7.0]
        assert h.run("hood.disconnect", "B.translate.x") == 1
        assert h.attr("B", "translate") == [12.0, 7.0], "the target keeps its last value"
        h.run("set_attr", "B.translate", [1.0, 1.0])
        assert h.attr("B", "translate") == [1.0, 1.0]
    finally:
        h.close()


def test_deleting_an_end_removes_the_connection_and_undo_brings_it_back():
    h = headless()
    try:
        _two(h)
        h.run("hood.connect", "A.opacity", "B.opacity")
        h.run("delete", ["A"])
        assert h.nodes_of("attr_connection") == []
        h.undo()
        assert len(h.nodes_of("attr_connection")) == 1
        h.run("set_attr", "A.opacity", 0.3)
        assert h.attr("B", "opacity") == 0.3
    finally:
        h.close()


def test_renames_keep_connections():
    h = headless()
    try:
        _two(h)
        h.run("hood.connect", "A.opacity", "B.opacity")
        h.run("rename", "A", "Alpha")
        h.run("set_attr", "Alpha.opacity", 0.4)
        assert h.attr("B", "opacity") == 0.4
        assert h.run("hood.driver_of", "B.opacity") == "Alpha.opacity"
    finally:
        h.close()


def test_duplicate_keeps_connections_between_copied_nodes_only():
    h = headless()
    try:
        _two(h)
        h.run("hood.connect", "A.opacity", "B.opacity")
        h.select(["A", "B"])
        h.run("duplicate")
        conns = h.run("hood.connections")
        assert len(conns) == 2, conns
        copies = [c for c in conns if c["source"] != "A.opacity"]
        assert copies and copies[0]["target"] != "B.opacity"
        h.select(["A"])
        h.run("duplicate")
        assert len(h.run("hood.connections")) == 2, "copying one end alone brings no connection"
    finally:
        h.close()


def test_save_and_reopen_keeps_connections():
    h = make()
    try:
        _two(h)
        h.run("hood.connect", "A.opacity", "B.opacity")
        h.run("set_attr", "A.opacity", 0.6)
        path = tmp_dir() / "hood_roundtrip.pxref"
        assert h.save_to(path)
        assert h.open(path)
        assert h.run("hood.driver_of", "B.opacity") == "A.opacity"
        assert h.attr("B", "opacity") == 0.6
        h.run("set_attr", "A.opacity", 0.2)
        assert h.attr("B", "opacity") == 0.2
    finally:
        h.close()


def test_computed_sources_follow_their_dependencies():
    h = headless()
    try:
        h.add_image("A", 0, 0)
        h.add_image("B", 400, 0)
        h.run("group", ["A"], "G")
        h.refresh()
        h.run("hood.connect", "A.world_opacity", "B.opacity")
        h.run("set_attr", "G.opacity", 0.5)
        assert abs(h.attr("B", "opacity") - 0.5) < 1e-9
        hood = h.service("hood")
        before = hood.evaluator.write_count
        h.run("set_attr", "B.rotate", 15.0)  # unrelated
        assert hood.evaluator.write_count == before
    finally:
        h.close()


def test_disabled_connections_let_the_target_be_edited():
    h = headless()
    try:
        _two(h)
        h.run("hood.connect", "A.opacity", "B.opacity")
        h.run("hood.set_connection_enabled", "B.opacity", False)
        h.run("set_attr", "B.opacity", 0.1)
        h.run("set_attr", "A.opacity", 0.9)
        assert h.attr("B", "opacity") == 0.1
        h.run("hood.set_connection_enabled", "B.opacity", True)
        assert h.attr("B", "opacity") == 0.9
    finally:
        h.close()


def test_self_sets_references():
    h = headless()
    try:
        _two(h)
        h.create("compare_viewer", "Cmp")
        assert h.run("hood.connect", "A.self", "Cmp.input_a") == ""
        assert h.attr("Cmp", "input_a") == h.session.scene.get_node("A").id
    finally:
        h.close()


# ---- Utility nodes ------------------------------------------------------------------------------


def test_math_and_remap_chain():
    h = headless()
    try:
        _two(h)
        math = h.run("hood.create_utility", "math", op="multiply", b=0.5)
        h.run("hood.connect", "A.opacity", f"{math}.a")
        remap = h.run("hood.create_utility", "remap", in_min=0.0, in_max=0.5, out_min=0.0, out_max=90.0)
        h.run("hood.connect", f"{math}.out", f"{remap}.value")
        h.run("hood.connect", f"{remap}.out", "B.rotate")
        h.run("set_attr", "A.opacity", 0.5)
        assert h.attr(math, "out") == 0.25
        assert abs(h.attr("B", "rotate") - 45.0) < 1e-6
        # Editing a utility input by hand recomputes too.
        h.run("set_attr", f"{math}.op", "add")
        assert h.attr(math, "out") == 1.0
        assert abs(h.attr("B", "rotate") - 90.0) < 1e-6
        with raises((SceneError, CommandError)):
            h.run("set_attr", f"{math}.out", 3.0)
    finally:
        h.close()


def test_condition_and_compose():
    h = headless()
    try:
        _two(h)
        cond = h.run("hood.create_utility", "condition", op="greater", b=0.5, if_true=1.0, if_false=0.0)
        h.run("hood.connect", "A.opacity", f"{cond}.a")
        h.run("hood.connect", f"{cond}.result", "B.visibility")
        h.run("set_attr", "A.opacity", 0.2)
        assert h.attr("B", "visibility") == 0
        h.run("set_attr", "A.opacity", 0.8)
        assert h.attr("B", "visibility") == 1
        comp = h.run("hood.create_utility", "compose2")
        h.run("hood.connect", "A.rotate", f"{comp}.x")
        h.run("hood.connect", f"{comp}.out", "B.scale")
        h.run("set_attr", "A.rotate", 2.0)
        assert h.attr("B", "scale") == [2.0, 0.0]
    finally:
        h.close()


# ---- Time ---------------------------------------------------------------------------------------


def test_time_node_drives_values_transiently():
    h = headless()
    try:
        _two(h)
        clock = h.run("hood.create_utility", "time", start=1, end=25)
        remap = h.run("hood.create_utility", "remap", in_min=1.0, in_max=25.0)
        h.run("hood.connect", f"{clock}.frame", f"{remap}.value")
        h.run("hood.connect", f"{remap}.out", "B.opacity")
        steps = h.session.undo.stack
        depth = len(steps)
        saved = h.session.unsaved
        h.run("hood.set_frame", 13)
        assert abs(h.attr("B", "opacity") - 0.5) < 1e-6
        assert abs(h.attr(clock, "seconds") - 0.5) < 1e-6
        assert len(steps) == depth, "playing isn't an undo step"
        assert h.session.unsaved == saved, "playing doesn't mark the board changed"
    finally:
        h.close()


# ---- Facets -------------------------------------------------------------------------------------


def test_effect_parameters_are_plugs():
    h = headless()
    try:
        _two(h)
        h.run("effects.add", "blur", ["B"])
        stack = h.attr("B", "effects")
        fx = stack[0]["id"]
        param = next(p["name"] for p in h.run("effects.types") if p["name"] == "blur" for p in p["params"])
        h.run("hood.connect", "A.rotate", f"B.effects/{fx}/{param}")
        h.run("set_attr", "A.rotate", 3.0)
        assert h.attr("B", "effects")[0]["params"][param] == 3.0
        h.run("hood.connect", "A.opacity", f"B.effects/{fx}/mix")
        h.run("set_attr", "A.opacity", 0.5)
        assert h.attr("B", "effects")[0]["mix"] == 0.5
        # Reordering the stack keeps the connection on the same effect.
        h.run("effects.add", "grayscale", ["B"], index=0)
        h.run("set_attr", "A.rotate", 4.0)
        entry = next(e for e in h.attr("B", "effects") if e["id"] == fx)
        assert entry["params"][param] == 4.0
    finally:
        h.close()


def test_list_plugs_reports_drivers():
    h = headless()
    try:
        _two(h)
        h.run("hood.connect", "A.opacity", "B.opacity")
        plugs = {p["path"]: p for p in h.run("hood.list_plugs", "B")}
        assert plugs["opacity"]["driven_by"] == "A.opacity"
        assert plugs["world_bounds"]["direction"] == "out"
        assert plugs["self"]["direction"] == "out"
    finally:
        h.close()


def test_flush_budget():
    h = headless()
    try:
        for name in ("Src", *(f"T{i}" for i in range(60))):
            h.run("create_node", "annotation_rect", name)
        h.refresh()
        for i in range(60):
            h.run("hood.connect", "Src.opacity", f"T{i}.opacity")
        start = time.perf_counter()
        h.run("set_attr", "Src.opacity", 0.5)
        elapsed = time.perf_counter() - start
        assert all(h.attr(f"T{i}", "opacity") == 0.5 for i in range(60))
        assert elapsed < 10.0, elapsed
    finally:
        h.close()


# ---- The Node Editor ----------------------------------------------------------------------------


def _editor(h):
    h.run("hood.open")
    APP.processEvents()
    controller = h.service("hood_ui")
    assert controller.editors, "the Node Editor opened"
    editor = controller.editors[-1]
    editor.rebuild()
    return editor


def _ids(h, *names):
    return [h.session.scene.get_node(n).id for n in names]


def test_editor_graphs_the_selection_with_wires_and_stubs():
    h = make()
    try:
        _two(h)
        h.add_image("C", 800, 0)
        h.run("hood.connect", "A.opacity", "B.opacity")
        h.run("hood.connect", "C.rotate", "B.rotate")
        editor = _editor(h)
        h.select(["A", "B"])
        editor.graph_selected()
        a, b, c = _ids(h, "A", "B", "C")
        assert {k for k in editor.items if "|" not in k} == {a, b}, list(editor.items)
        assert f"{a}|colour" in editor.items, "facets follow their owner"
        conns = [w for w in editor.wires if w.edge.kind == "conn"]
        assert len(conns) == 1 and conns[0].edge.src == a and conns[0].edge.dst == b
        # C drives B but isn't graphed: a stub with a count on B's rotate input.
        stubs = [s for s in editor.graph.stubs if s.node == b]
        assert stubs and stubs[0].plug == "rotate" and stubs[0].others == [c]
        assert editor.items[b].stubs.get(("rotate", "in")) == 1
        editor.expand_stub(editor.items[b], "rotate", "in")
        assert c in editor.items
        assert len([w for w in editor.wires if w.edge.kind == "conn"]) == 2
        # Remove from graph deletes nothing.
        editor.model.remove([c])
        editor.rebuild()
        assert c not in editor.items and h.has("C")
    finally:
        h.close()


def test_editor_drag_port_to_port_connects():
    h = make()
    try:
        _two(h)
        editor = _editor(h)
        h.select(["A", "B"])
        editor.graph_selected()
        a, b = _ids(h, "A", "B")
        for key in (a, b):
            editor.expand_level([key], 3)
        editor.rebuild()
        src, dst = editor.items[a], editor.items[b]
        src_plug = src.row_for("opacity").plug
        dst_plug = dst.row_for("opacity").plug
        drag = {"node": a, "item": src, "plug": src_plug, "side": "out", "picked": None}
        assert editor._fits(drag, dst, dst_plug, "in")
        assert not editor._fits(drag, dst, dst.row_for("tags").plug, "in"), "a number into a list of text"
        editor._connect(drag, dst, dst_plug)
        assert h.run("hood.driver_of", "B.opacity") == "A.opacity"
        assert h.undo_label() == "Connect plugs"
        editor.rebuild()
        assert any(w.edge.kind == "conn" for w in editor.wires)
    finally:
        h.close()


def test_editor_insert_node_on_wire_and_focus_mode():
    h = make()
    try:
        _two(h)
        h.add_image("Z", 900, 0)
        conn = h.run("hood.connect", "A.opacity", "B.opacity")
        editor = _editor(h)
        h.select(["A", "B", "Z"])
        editor.graph_selected()
        editor.insert_new(conn, "math")
        conns = h.run("hood.connections")
        assert len(conns) == 2, conns
        assert not any(c["source"] == "A.opacity" and c["target"] == "B.opacity" for c in conns)
        math = next(c["target"].split(".")[0] for c in conns if c["source"] == "A.opacity")
        h.run("set_attr", f"{math}.op", "multiply")
        h.run("set_attr", f"{math}.b", 0.5)
        h.run("set_attr", "A.opacity", 0.8)
        assert abs(h.attr("B", "opacity") - 0.4) < 1e-9
        editor.rebuild()
        a, b, z = _ids(h, "A", "B", "Z")
        editor.gscene.clearSelection()
        editor.items[a].setSelected(True)
        editor.set_focus_mode(True)
        assert editor.items[z].dim and not editor.items[a].dim
        assert not editor.items[b].dim, "downstream stays lit"
    finally:
        h.close()


def test_editor_selection_syncs_and_positions_survive_undo():
    h = make()
    try:
        _two(h)
        editor = _editor(h)
        h.select(["A", "B"])
        editor.graph_selected()
        a, b = _ids(h, "A", "B")
        h.select(["B"])
        APP.processEvents()
        assert editor.items[b].isSelected() and not editor.items[a].isSelected()
        editor.gscene.clearSelection()
        editor.items[a].setSelected(True)
        assert h.sel() == ["A"]
        editor.items[a].setPos(1234.0, 55.0)
        h.run("set_attr", "A.rotate", 5.0)
        h.undo()
        APP.processEvents()
        editor.rebuild()
        assert editor.items[a].pos().x() == 1234.0, "undo never moves graph nodes"
    finally:
        h.close()


def test_editor_containers_collapse_and_dive():
    h = make()
    try:
        _two(h)
        h.run("group", ["A"], "G")
        h.add_image("C", 800, 0)
        h.run("hood.connect", "A.opacity", "C.opacity")
        editor = _editor(h)
        g, a, c = _ids(h, "G", "A", "C")
        editor.model.set_members([g, a, c])
        editor.rebuild()
        assert a not in editor.items and g in editor.items, "a collapsed group hides its members"
        wire = [w for w in editor.wires if w.edge.kind == "conn"][0]
        assert wire.edge.src == g, "the member's wire ends on the group"
        editor.set_scope(g)
        editor.rebuild()
        assert a in editor.items and c not in editor.items and g not in editor.items
        assert editor.graph.scope_path[-1][1] == "G"
        editor.set_scope("")
        editor.rebuild()
        assert g in editor.items
    finally:
        h.close()


def test_filters_hide_without_changing_the_set_and_facets_follow():
    h = make()
    try:
        _two(h)
        h.run("effects.add", "blur", ["B"])
        editor = _editor(h)
        h.select(["B"])
        editor.graph_selected()
        b = _ids(h, "B")[0]
        facets = [k for k in editor.items if k.startswith(b + "|")]
        assert any("|fx:" in k for k in facets), facets
        members = list(editor.model.state.members)
        editor.set_filter("effects", False)
        editor.rebuild()
        assert not any("|fx:" in k for k in editor.items)
        assert editor.model.state.members == members
    finally:
        h.close()


def test_driven_items_dont_move_on_the_board():
    h = make()
    try:
        _two(h)
        h.add_image("C", 800, 300)
        h.run("hood.connect", "A.translate", "B.translate")
        h.refresh()
        APP.processEvents()
        canvas = h.app.canvas
        h.select(["B", "C"])
        names = [i.node_name for i in canvas.transform_targets()]
        assert names == ["C"], names
        before = h.attr("B", "translate")
        h.drag(h.vp(900, 350), h.vp(1000, 450))
        h.refresh()
        assert h.attr("B", "translate") == before, "the driven item stayed put"
        assert h.attr("C", "translate") != [800.0, 300.0], "the free one moved"
    finally:
        h.close()


def test_plugin_off_keeps_connections_and_says_so():
    path = tmp_dir() / "hood_off.pxref"
    h = make()
    try:
        _two(h)
        h.run("hood.connect", "A.opacity", "B.opacity")
        assert h.save_to(path)
    finally:
        h.close()
    h = make()
    try:
        h.app.session.plugins.deactivate("hood")
        APP.processEvents()
        assert h.open(path)
        assert len(h.nodes_of("attr_connection")) == 1
        text = h.view.notice_text()
        assert text and "live connection" in text, text
        again = tmp_dir() / "hood_off_again.pxref"
        assert h.save_to(again)
        data = h.saved_json(again)
        assert any(n.get("type") == "attr_connection" for n in data["nodes"])
    finally:
        h.close()


def test_attribute_editor_shows_driven_state_and_breaks():
    h = make()
    try:
        _two(h)
        h.run("hood.connect", "A.opacity", "B.opacity")
        from pixelref.ui.fields import attr_states

        states = attr_states(h.session, "B", "opacity")
        assert len(states) == 1 and states[0].kind == "driven" and "A.opacity" in states[0].text
        assert attr_states(h.session, "A", "opacity") == []
        actions = dict(states[0].actions)
        assert "Break connection" in actions and "Show under the hood" in actions
        actions["Break connection"]()
        assert h.run("hood.driver_of", "B.opacity") is None
        h.run("set_attr", "B.opacity", 0.3)
        assert h.attr("B", "opacity") == 0.3
    finally:
        h.close()


def test_connection_editor_connects_and_marks_driven():
    h = make()
    try:
        _two(h)
        editor = _editor(h)
        h.select(["A", "B"])
        editor.graph_selected()
        from pixelref.builtins.hood.ui import ConnectionEditor

        dialog = ConnectionEditor(editor)
        dialog.left_node.setCurrentText("A")
        dialog.right_node.setCurrentText("B")
        rows = {dialog.left.item(i).data(0x0100).path: i for i in range(dialog.left.count())}
        dialog.left.setCurrentRow(rows["rotate"])
        right = {dialog.right.item(i).data(0x0100).path: i for i in range(dialog.right.count())}
        dialog.right.setCurrentRow(right["rotate"])
        dialog.connect_selected()
        assert h.run("hood.driver_of", "B.rotate") == "A.rotate", dialog.status.text()
        dialog.close()
    finally:
        h.close()


def test_reference_and_hierarchy_wires_are_opt_in():
    h = make()
    try:
        _two(h)
        h.run("links.connect", "A", "B")
        h.run("group", ["A"], "G")
        editor = _editor(h)
        link = h.nodes_of("link")[0]
        ids = _ids(h, "A", "B", "G", link)
        editor.model.set_members(ids)
        editor.model.expand(ids[2])
        editor.rebuild()
        kinds = {w.edge.kind for w in editor.wires}
        assert "ref" not in kinds and "hier" not in kinds, kinds
        editor.set_filter("references", True)
        editor.set_filter("hierarchy", True)
        editor.rebuild()
        kinds = {w.edge.kind for w in editor.wires}
        assert "ref" in kinds and "hier" in kinds, kinds
    finally:
        h.close()


def test_bookmarks_restore_the_graph_set():
    h = make()
    try:
        _two(h)
        editor = _editor(h)
        a, b = _ids(h, "A", "B")
        editor.model.set_members([a])
        editor.model.state.bookmarks["just A"] = editor.model.state.snapshot()
        editor.model.set_members([a, b])
        editor.rebuild()
        assert b in editor.items
        editor.load_bookmark("just A")
        editor.rebuild()
        assert a in editor.items and b not in editor.items
        editor.delete_bookmark("just A")
        assert "just A" not in editor.model.state.bookmarks
    finally:
        h.close()


def test_g_keeps_meaning_group_in_the_node_editor():
    h = make()
    try:
        _two(h)
        editor = _editor(h)
        from PySide6.QtCore import Qt
        from PySide6.QtGui import QKeyEvent

        for mods in (Qt.NoModifier, Qt.ShiftModifier):
            press = QKeyEvent(QKeyEvent.KeyPress, Qt.Key_G, mods)
            assert not editor.owns_key(press), "G and Shift+G are left to the app (group, grayscale)"
        keys = {b.target: b.sequence for b in h.app.keymap.bindings if b.target.startswith("hood.")}
        assert keys.get("hood.graph_selected") == "Alt+N", keys
        assert keys.get("hood.add_selected") in ("Shift+Alt+N", "Alt+Shift+N"), keys
        h.select(["A"])
        h.run("hood.graph_selected")
        a, b = _ids(h, "A", "B")
        assert a in editor.model.state.members and b not in editor.model.state.members
        h.select(["B"])
        h.run("hood.add_selected")
        assert {a, b} <= set(editor.model.state.members)
    finally:
        h.close()


def _rows(item):
    return [r.plug.path for r in item.rows if r.plug is not None]


def test_compound_plugs_expand_into_components():
    h = make()
    try:
        _two(h)
        editor = _editor(h)
        h.select(["B"])
        editor.graph_selected()
        b = _ids(h, "B")[0]
        editor.expand_level([b], 3)
        editor.rebuild()
        item = editor.items[b]
        translate = item.row_for("translate")
        assert translate.expander is False, "a compound starts closed"
        assert "translate.x" not in _rows(item)
        editor.toggle_compound(item, "translate")
        editor.rebuild()
        item = editor.items[b]
        assert item.row_for("translate").expander is True
        rows = _rows(item)
        assert rows.index("translate.x") == rows.index("translate") + 1, rows
        assert item.row_for("translate.y").depth == 1 and item.row_for("translate.x").plug.nice_name == "X"
        assert "color.r" not in rows, "only the clicked compound opens"
        # Alt+click: every compound on the node.
        editor.toggle_compound(item, "translate", every=True)
        editor.rebuild()
        assert "translate.x" not in _rows(editor.items[b]), "closing with Alt closes them all"
        editor.toggle_compound(editor.items[b], "scale", every=True)
        editor.rebuild()
        rows = _rows(editor.items[b])
        assert "translate.x" in rows and "scale.y" in rows
        # Saved with the board's view state, and survives a reload of it.
        state = GraphState.from_dict(editor.model.state.to_dict())
        assert "translate" in state.compounds[b] and "scale" in state.compounds[b]
    finally:
        h.close()


def test_closed_compounds_take_their_components_wires():
    h = make()
    try:
        _two(h)
        h.run("hood.connect", "A.rotate", "B.translate.x")
        editor = _editor(h)
        h.select(["A", "B"])
        editor.graph_selected()
        b = _ids(h, "B")[0]
        item = editor.items[b]
        parent = item.row_for("translate")
        assert parent is not None and parent.expander is False, "a wired part shows its compound"
        assert parent.partial_in and not parent.connected_in, "drawn as partly wired"
        assert item.row_for("translate.x") is None
        assert item.port_pos("translate.x", "in") == item.port_pos("translate", "in"), "the wire ends on it"
        editor.toggle_compound(item, "translate")
        editor.rebuild()
        item = editor.items[b]
        assert item.row_for("translate.x") is not None and item.row_for("translate.y") is None, \
            "at level 2 only the wired part shows"
        assert item.port_pos("translate.x", "in") != item.port_pos("translate", "in")
    finally:
        h.close()


def test_wiring_a_component_opens_it_and_says_what_it_replaces():
    h = make()
    try:
        _two(h)
        h.run("hood.connect", "A.translate", "B.translate")
        editor = _editor(h)
        h.select(["A", "B"])
        editor.graph_selected()
        a, b = _ids(h, "A", "B")
        editor.expand_level([a, b], 3)
        editor.rebuild()
        target = editor.items[b]
        replaced = editor._replaced_by(target, "translate.x", None)
        assert replaced == ["A.translate → translate"], replaced
        src = editor.items[a]
        drag = {"node": a, "item": src, "plug": src.row_for("rotate").plug, "side": "out", "picked": None}
        x = P.plug_spec(h.session, "B", "translate.x")
        editor._connect(drag, target, x)
        assert h.run("hood.driver_of", "B.translate.x") == "A.rotate"
        assert h.run("hood.driver_of", "B.translate.y") is None, "the whole wire was replaced"
        assert "translate" in editor.model.state.compounds[b], "wiring a part opens its compound"
        editor.rebuild()
        assert editor.items[b].row_for("translate.x") is not None
    finally:
        h.close()
