"""The Library Map: the pure radial layout (no Qt) and the map view (offscreen).

Every view test uses a library in a temporary folder; the user's real library is never touched.
"""

from __future__ import annotations

import contextlib
import math
import os
import time

from PySide6.QtCore import QEvent, QPointF, QSettings, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtTest import QTest

from harness import APP, make, tmp_dir

from pixelref.builtins.library import radial as R
from pixelref.builtins.library.model import library_items


# ---- The radial layout -----------------------------------------------------------------------------------

def small_tree(**extra) -> R.LibraryTree:
    """A > (A1 > (b1, b2), A2 > (b3)), B > (b4); b1 also in B (later: a clone)."""
    bins = {"A": {"parent": None, "kind": "bin"}, "B": {"parent": None, "kind": "bin"},
            "A1": {"parent": "A", "kind": "bin"}, "A2": {"parent": "A", "kind": "bin"}}
    boards_in = {"A1": ["b1", "b2"], "A2": ["b3"], "B": ["b4", "b1"]}
    bins_of = {"b1": ["A1", "B"], "b2": ["A1"], "b3": ["A2"], "b4": ["B"]}
    return R.LibraryTree(bins=bins, boards_in=boards_in, bins_of=bins_of, **extra)


def angle(pos: tuple[float, float]) -> float:
    return math.atan2(pos[1], pos[0])


def in_span(a: float, span: tuple[float, float]) -> bool:
    lo, hi = span
    for turn in (-2 * math.pi, 0.0, 2 * math.pi):
        if lo - 1e-9 <= a + turn <= hi + 1e-9:
            return True
    return False


def test_children_stay_inside_their_parents_slice_and_rings_grow_with_depth():
    result = R.layout(small_tree())
    assert result.root == R.ROOT and result.positions[R.ROOT] == (0.0, 0.0)
    for node, parent in result.parent.items():
        if parent == R.ROOT:
            continue
        lo, hi = result.spans[node]
        plo, phi = result.spans[parent]
        assert plo - 1e-9 <= lo and hi <= phi + 1e-9, f"{node}'s slice is inside {parent}'s"
        assert in_span(angle(result.positions[node]), result.spans[parent])
    radii = result.radii
    assert all(b > a for a, b in zip(radii, radii[1:])), radii
    for node, parent in result.parent.items():
        assert math.hypot(*result.positions[node]) > math.hypot(*result.positions[parent])
    # Nodes on one ring don't overlap: their centres are at least a node apart.
    ring = [n for n, d in result.depth.items() if d == result.depth["b1"]]
    for i, a in enumerate(ring):
        for b in ring[i + 1:]:
            pa, pb = result.positions[a], result.positions[b]
            assert math.hypot(pa[0] - pb[0], pa[1] - pb[1]) > 100


def test_a_clone_is_placed_once_under_its_oldest_placement_with_an_extra_wire():
    result = R.layout(small_tree())
    assert result.parent["b1"] == "A1"
    assert [(e.kind, e.src) for e in result.edges if e.dst == "b1"] == [(R.PLACE_EDGE, "A1"), (R.CLONE_EDGE, "B")]
    tree = small_tree()
    tree.bins_of["b1"] = ["B", "A1"]  # placed in B first
    result = R.layout(tree)
    assert result.parent["b1"] == "B"
    assert {(e.kind, e.src) for e in result.edges if e.dst == "b1"} == {(R.PLACE_EDGE, "B"), (R.CLONE_EDGE, "A1")}


def test_folding_hides_what_a_bin_holds_and_counts_it():
    result = R.layout(small_tree(), folded={"A"})
    assert "A" in result.positions and "A" in result.folded
    assert not {"A1", "A2", "b2", "b3"} & set(result.positions)
    assert result.hidden["A"] == 2 + 3  # two sub-bins, three distinct boards
    assert result.parent["b1"] == "B"  # its other placement shows it
    assert not [e for e in result.edges if e.kind == R.CLONE_EDGE]


def test_deep_bins_and_unsorted_start_folded_and_an_unfold_is_remembered():
    tree = small_tree(unsorted=["u1", "u2"], unsorted_total=5)
    tree.bins["deep"] = {"parent": "A1", "kind": "bin"}
    tree.bins["deeper"] = {"parent": "deep", "kind": "bin"}
    tree.boards_in["deeper"] = ["b9"]
    tree.bins_of["b9"] = ["deeper"]
    tree.index()
    result = R.layout(tree)
    assert result.depth["deep"] == 3 and "deep" in result.folded and "deeper" not in result.positions
    assert R.UNSORTED in result.folded and result.hidden[R.UNSORTED] == 5 and "u1" not in result.positions
    rows = dict(R.fold_rows("deep", 3, False)) | dict(R.fold_rows(R.UNSORTED, 1, False))
    stored = {row for row, on in rows.items() if on}
    assert stored == {R.OPEN_PREFIX + "deep", R.OPEN_PREFIX + R.UNSORTED}
    result = R.layout(tree, folded=stored)
    assert "deeper" in result.positions and "deeper" in result.folded  # deeper still: folded
    assert result.parent["u1"] == R.UNSORTED and result.more[R.UNSORTED] == 3
    assert {e.kind for e in result.edges if e.src == R.UNSORTED} == {R.UNSORTED_EDGE}
    # Smart bins and Unsorted sit on the outermost ring.
    tree.bins["S"] = {"parent": None, "kind": "smart"}
    tree.index()
    result = R.layout(tree, folded=stored)
    inner = max(d for n, d in result.depth.items() if result.kinds[n] not in ("smart", "unsorted")
                and result.parent.get(n) != R.UNSORTED)
    assert result.depth["S"] == result.depth[R.UNSORTED] == inner + 1


def test_focusing_makes_the_bin_the_centre():
    result = R.layout(small_tree(), focus="A")
    assert result.root == "A" and result.positions["A"] == (0.0, 0.0) and result.kinds["A"] == "root"
    assert result.depth["A1"] == 1 and result.depth["b1"] == 2
    assert not {"B", "b4", R.ROOT, R.UNSORTED} & set(result.positions)
    assert R.layout(small_tree(), focus="nope").root == R.ROOT


def test_pins_override_and_unpinned_children_follow_while_kept_positions_need_the_same_parent():
    plain = R.layout(small_tree())
    pinned = R.layout(small_tree(), pinned={"A1": (5000.0, -3000.0)})
    assert pinned.positions["A1"] == (5000.0, -3000.0)
    for child in ("b1", "b2"):
        dx = pinned.positions[child][0] - 5000.0
        dy = pinned.positions[child][1] + 3000.0
        assert math.isclose(dx, plain.computed[child][0] - plain.computed["A1"][0], abs_tol=1e-6)
        assert math.isclose(dy, plain.computed[child][1] - plain.computed["A1"][1], abs_tol=1e-6)
    assert pinned.positions["B"] == plain.positions["B"]
    # Laying out again (no pins) puts it back where the layout wants it.
    assert R.layout(small_tree()).positions["A1"] == plain.positions["A1"]
    # A kept position holds only while the node hangs from the same parent.
    keep = {"b4": (1.0, 2.0), "b2": (3.0, 4.0)}
    result = R.layout(small_tree(), keep=keep, keep_parents={"b4": "B", "b2": "A2"})
    assert result.positions["b4"] == (1.0, 2.0) and result.positions["b2"] != (3.0, 4.0)


def test_smart_bins_wire_their_matches_capped_with_more_and_hidden_matches_wire_their_folded_bin():
    tree = small_tree(smart={"S": (["b1", "b3", "b4"], 70)})
    tree.bins["S"] = {"parent": None, "kind": "smart"}
    tree.index()
    result = R.layout(tree, folded={"A2"})
    smart = {e.dst for e in result.edges if e.kind == R.SMART_EDGE}
    assert smart == {"b1", "A2", "b4"}  # b3 is inside the folded A2
    assert result.more["S"] == 67


def big_tree(boards: int = 5000) -> R.LibraryTree:
    bins = {f"t{i}": {"parent": None, "kind": "bin"} for i in range(20)}
    bins.update({f"s{i}": {"parent": f"t{i % 20}", "kind": "bin"} for i in range(100)})
    bins.update({f"d{i}": {"parent": f"s{i % 100}", "kind": "bin"} for i in range(200)})
    keys = list(bins)
    boards_in: dict[str, list[str]] = {}
    bins_of: dict[str, list[str]] = {}
    for b in range(boards):
        for k in {keys[(b * 7) % len(keys)], keys[(b * 13) % len(keys)]} if b % 5 == 0 else {keys[(b * 7) % len(keys)]}:
            boards_in.setdefault(k, []).append(f"b{b}")
            bins_of.setdefault(f"b{b}", []).append(k)
    bins["smart"] = {"parent": None, "kind": "smart"}
    return R.LibraryTree(bins=bins, boards_in=boards_in, bins_of=bins_of,
                         unsorted=[f"u{i}" for i in range(50)], unsorted_total=400,
                         smart={"smart": ([f"b{i}" for i in range(50)], 900)})


def test_five_thousand_boards_lay_out_in_under_200_ms():
    tree = big_tree()
    every = {R.OPEN_PREFIX + b for b in tree.bins} | {R.OPEN_PREFIX + R.UNSORTED}
    R.layout(tree, folded=every)  # warm up
    best = min(_timed(lambda: R.layout(tree, folded=every)) for _ in range(3))
    result = R.layout(tree, folded=every)
    assert sum(1 for k in result.kinds.values() if k == "board") == 5000 + 50
    assert best < 0.2, f"{best * 1000:.0f} ms"


def _timed(fn) -> float:
    start = time.perf_counter()
    fn()
    return time.perf_counter() - start


# ---- The map view --------------------------------------------------------------------------------------

@contextlib.contextmanager
def app_with_library():
    """The app with a library in a temporary folder."""
    folder = tmp_dir() / "library"
    old = os.environ.get("PIXELREF_LIBRARY_DIR")
    os.environ["PIXELREF_LIBRARY_DIR"] = str(folder)
    QSettings().setValue("plugins/library/exclude_temp", False)
    h = make()
    try:
        settle()
        yield h, h.service("library")
    finally:
        h.close()
        QSettings().remove("plugins/library")
        if old is None:
            os.environ.pop("PIXELREF_LIBRARY_DIR", None)
        else:
            os.environ["PIXELREF_LIBRARY_DIR"] = old


def settle() -> None:
    for _ in range(3):
        APP.processEvents()


def open_map(h):
    assert "library_map" in h.app.wm.view_types
    h.app.run_command("library.open_map")
    settle()
    maps = h.service("library_maps")
    assert maps, "the map is open"
    return maps[0]


def sample(store) -> dict[str, str]:
    ids = {"art": store.new_bin("Art"), "env": store.new_bin("Env")}
    ids["chars"] = store.new_bin("Characters", ids["art"])
    for name in ("hero", "villain", "tree"):
        ids[name] = store.add_board(f"/x/{name}.pxref", name=name.title())
    ids["loose"] = store.add_board("/x/loose.pxref", name="Loose")
    store.place(ids["hero"], ids["chars"])
    store.place(ids["villain"], ids["chars"])
    store.place(ids["tree"], ids["env"])
    store.place(ids["hero"], ids["env"])  # a clone
    return ids


def wires_to(view, node: str) -> list:
    return [w for w in view.wires if w.edge.dst == node]


def test_the_map_shows_the_library_and_a_clone_has_two_incoming_wires():
    with app_with_library() as (h, api):
        ids = sample(api.store)
        view = open_map(h)
        view.rebuild()
        for key in ("art", "env", "chars", "hero", "villain", "tree"):
            assert ids[key] in view.items, key
        assert {R.ROOT, R.UNSORTED} <= set(view.items)
        assert ids["loose"] not in view.items  # Unsorted starts folded
        assert view.items[R.UNSORTED].folded and view.items[R.UNSORTED].hidden == 1
        assert view.items[ids["art"]].kind == "bin" and view.items[ids["hero"]].kind == "board"
        kinds = sorted(w.edge.kind for w in wires_to(view, ids["hero"]))
        assert kinds == [R.CLONE_EDGE, R.PLACE_EDGE]
        assert len(wires_to(view, ids["villain"])) == 1
        assert view.items[ids["hero"]].isVisible() and view.view.transform().m11() > 0


def test_selection_is_shared_with_the_library_without_echoes():
    with app_with_library() as (h, api):
        ids = sample(api.store)
        view = open_map(h)
        view.rebuild()
        events = []
        h.app.session.events.on("library.selection", lambda e: events.append(list(e.payload["ids"])))
        view.items[ids["hero"]].setSelected(True)
        assert api.selection == [ids["hero"]]
        assert events == [[ids["hero"]]]
        api.select([ids["tree"]])  # from the tree
        assert view.items[ids["tree"]].isSelected() and not view.items[ids["hero"]].isSelected()
        assert api.selection == [ids["tree"]] and events == [[ids["hero"]], [ids["tree"]]]


def test_dropping_a_board_moves_it_from_the_bin_it_hangs_from_and_ctrl_clones_it():
    with app_with_library() as (h, api):
        store = api.store
        ids = sample(store)
        view = open_map(h)
        view.rebuild()
        assert view.drop_nodes([ids["villain"]], ids["env"])
        assert store.bins_of(ids["villain"]) == [ids["env"]]
        assert view.drop_nodes([ids["villain"]], ids["art"], copy=True)
        assert set(store.bins_of(ids["villain"])) == {ids["env"], ids["art"]}
        # The clone moves from the placement it hangs from on the map (its oldest), the other stays.
        assert view.source_bin(ids["hero"]) == ids["chars"]
        view.drop_nodes([ids["hero"]], ids["art"])
        assert set(store.bins_of(ids["hero"])) == {ids["env"], ids["art"]}
        # A bin into another; into itself is refused with a message.
        errors: list[str] = []
        view.on_error = errors.append
        assert view.drop_nodes([ids["env"]], ids["art"])
        assert store.get_bin(ids["env"])["parent"] == ids["art"]
        assert not view.drop_nodes([ids["art"]], ids["env"])
        assert errors and store.get_bin(ids["art"])["parent"] is None
        # Onto the library: back to the top level. A board onto Unsorted leaves its bin.
        assert view.drop_nodes([ids["env"]], R.ROOT)
        assert store.get_bin(ids["env"])["parent"] is None
        assert view.drop_nodes([ids["tree"]], R.UNSORTED)
        assert store.bins_of(ids["tree"]) == []


def test_delete_on_a_wire_removes_that_placement_and_the_last_one_sends_the_board_to_unsorted():
    with app_with_library() as (h, api):
        store = api.store
        ids = sample(store)
        view = open_map(h)
        view.rebuild()
        clone = next(w for w in wires_to(view, ids["hero"]) if w.edge.kind == R.CLONE_EDGE)
        clone.setSelected(True)
        view.view.setFocus()
        QTest.keyClick(view.view, Qt.Key_Delete)
        assert store.bins_of(ids["hero"]) == [ids["chars"]]
        wire = wires_to(view, ids["villain"])[0]
        assert wire.edge.kind == R.PLACE_EDGE and wire.flags() & wire.GraphicsItemFlag.ItemIsSelectable
        assert view.delete_wires([wire]) == 1
        assert store.bins_of(ids["villain"]) == []
        assert store.get_board(ids["villain"]) is not None
        assert ids["villain"] in [r["id"] for r in store.unsorted(days=None)]
        hierarchy = next(w for w in view.wires if w.edge.kind == R.BIN_EDGE)
        assert not hierarchy.flags() & hierarchy.GraphicsItemFlag.ItemIsSelectable


def test_double_click_a_bin_focuses_it_and_backspace_goes_back_up():
    with app_with_library() as (h, api):
        ids = sample(api.store)
        view = open_map(h)
        view.rebuild()
        assert view.double_click(view.items[ids["art"]].scenePos())
        assert view.focus == ids["art"] and view.layout_.root == ids["art"]
        assert view.items[ids["art"]].pos() == QPointF(0, 0) and view.items[ids["art"]].kind == "root"
        assert ids["env"] not in view.items and ids["chars"] in view.items
        assert "Art" in view.crumbs.text()
        view.view.setFocus()
        QTest.keyClick(view.view, Qt.Key_Backspace)
        assert view.focus is None and view.layout_.root == R.ROOT and ids["env"] in view.items
        assert view.save_state()["focus"] == []


def test_folding_from_the_map_is_stored_and_hides_the_contents():
    with app_with_library() as (h, api):
        store = api.store
        ids = sample(store)
        view = open_map(h)
        view.rebuild()
        item = view.items[ids["chars"]]
        assert item.foldable and not item.folded
        view.toggle_fold(ids["chars"])
        assert ids["chars"] in store.folded()
        assert ids["villain"] not in view.items and view.items[ids["chars"]].hidden == 2
        assert view.layout_.parent[ids["hero"]] == ids["env"]  # the clone shows under its other bin
        view.toggle_fold(ids["chars"])
        assert ids["chars"] not in store.folded() and ids["villain"] in view.items
        view.toggle_fold(R.UNSORTED)
        assert R.OPEN_PREFIX + R.UNSORTED in store.folded() and ids["loose"] in view.items


def test_a_node_dropped_on_empty_space_is_pinned_and_lay_out_again_clears_it():
    with app_with_library() as (h, api):
        store = api.store
        ids = sample(store)
        view = open_map(h)
        view.rebuild()
        item = view.items[ids["art"]]
        item.setPos(item.pos() + QPointF(400, 300))
        target = (item.pos().x(), item.pos().y())
        view.pin([ids["art"]])
        assert store.get_map_pos() == {ids["art"]: target}
        view.rebuild()
        assert (view.items[ids["art"]].pos().x(), view.items[ids["art"]].pos().y()) == target
        assert view.items[ids["art"]].pinned
        QTest.keyClick(view.view, Qt.Key_L)
        assert store.get_map_pos() == {}
        assert view.items[ids["art"]].pos() != QPointF(*target)


def test_smart_bin_wires_are_capped_with_more_listing_the_rest():
    with app_with_library() as (h, api):
        store = api.store
        smart = store.new_bin("Heroes", kind="smart", query="#hero", color="#c77dff")
        bin_id = store.new_bin("All")
        boards = [store.add_board(f"/x/b{i}.pxref", name=f"B{i:02d}") for i in range(60)]
        with store.batch("fill"):
            for board in boards:
                store.place(board, bin_id)
        api.smart_matches = lambda b, limit=50: (boards[:limit], len(boards)) if b == smart else ([], 0)
        view = open_map(h)
        view.rebuild()
        dashed = [w for w in view.wires if w.edge.kind == R.SMART_EDGE]
        assert len(dashed) == 50 and all(w.color.name() == "#c77dff" for w in dashed)
        assert view.items[smart].more == 10
        menu = view.build_more_menu(smart)
        listed = [a.data() for a in menu.actions() if a.data()]
        assert listed == boards[50:]
        menu.actions()[0].trigger()
        assert api.selection == [boards[50]]


def test_drag_out_carries_the_trees_payload_and_the_menu_is_the_trees():
    with app_with_library() as (h, api):
        ids = sample(api.store)
        view = open_map(h)
        view.rebuild()
        mime = view.drag_mime([view.items[ids["villain"]]])
        assert library_items(mime) == [{"kind": "board", "id": ids["villain"], "from": ids["chars"],
                                        "name": "Villain"}]
        texts = [a.text() for a in view.build_menu([view.items[ids["villain"]]]).actions()]
        for text in ("Open", "Import into Board", "Remove from Bin", "Lay Out Again"):
            assert text in texts, texts
        texts = [a.text() for a in view.build_menu([view.items[ids["art"]]]).actions()]
        assert "New Sub-bin…" in texts and "Focus" in texts and "Fold" in texts


def mouse(view, kind, scene_pos: QPointF, buttons=Qt.LeftButton, mods=Qt.NoModifier) -> None:
    gview = view.view
    local = QPointF(gview.mapFromScene(scene_pos))
    button = Qt.NoButton if kind == QEvent.MouseMove else Qt.LeftButton
    event = QMouseEvent(kind, local, QPointF(gview.viewport().mapToGlobal(local.toPoint())), button,
                        buttons, mods)
    APP.sendEvent(gview.viewport(), event)


def drag(view, start: QPointF, end: QPointF, mods=Qt.NoModifier) -> None:
    mouse(view, QEvent.MouseButtonPress, start, mods=mods)
    for t in (0.25, 0.5, 0.75, 1.0):
        mouse(view, QEvent.MouseMove, start + (end - start) * t, mods=mods)
    mouse(view, QEvent.MouseButtonRelease, end, buttons=Qt.NoButton, mods=mods)
    settle()


def test_dragging_nodes_with_the_mouse_files_clones_and_pins():
    with app_with_library() as (h, api):
        store = api.store
        ids = sample(store)
        view = open_map(h)
        view.resize(900, 700)
        view.rebuild()
        view.frame()
        settle()
        node = lambda key: view.items[ids[key]].scenePos()  # noqa: E731
        drag(view, node("villain"), node("env"))
        assert store.bins_of(ids["villain"]) == [ids["env"]]
        drag(view, node("villain"), node("art"), mods=Qt.ControlModifier)
        assert set(store.bins_of(ids["villain"])) == {ids["env"], ids["art"]}
        # The fold button folds; empty space pins.
        chars = view.items[ids["chars"]]
        mouse(view, QEvent.MouseButtonPress,
              chars.mapToScene(chars.fold_rect().center()))
        mouse(view, QEvent.MouseButtonRelease,
              chars.mapToScene(chars.fold_rect().center()), buttons=Qt.NoButton)
        assert ids["chars"] in store.folded()
        start = node("tree")
        far = view.view.mapToScene(view.view.viewport().rect().topLeft()) + QPointF(30, 30)
        drag(view, start, far)
        pins = store.get_map_pos()
        assert set(pins) == {ids["tree"]}
        assert math.hypot(pins[ids["tree"]][0] - far.x(), pins[ids["tree"]][1] - far.y()) < 2
