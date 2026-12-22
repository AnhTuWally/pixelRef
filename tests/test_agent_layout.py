"""The Agent Board's layout tools (builtins/agent_bridge/layout.py): reading positions, moving, arranging,
styles, backdrops, routed links, batches, the scoped command and request ids."""

from __future__ import annotations

import os

from harness import TMP, agent_begin, make

os.environ["PIXELREF_AGENT_SOCKET"] = str(TMP / "agent-layout-test.sock")

from pixelref.builtins.agent_bridge.layout import route_points, segment_hits  # noqa: E402


def start(name: str):  # noqa: ANN201
    folder = TMP / name
    folder.mkdir(exist_ok=True)
    (folder / "long.py").write_text("".join(f"line_{i} = {i}  # a comment on this line\n" for i in range(300)),
                                    encoding="utf-8")
    h = make()
    h.session.plugins.set_enabled("agent_bridge", True)
    bridge = h.service("agent_bridge")
    begun = agent_begin(bridge, {"session_id": name, "project_dir": str(folder), "name": name})
    return h, bridge, begun["section"]["name"]


def stop(h) -> None:  # noqa: ANN001
    h.session.settings.remove("plugins/enabled")
    h.session.settings.remove("plugins/disabled")
    h.close()


def overlap(a: list[float], b: list[float]) -> bool:
    return a[0] < b[0] + b[2] and b[0] < a[0] + a[2] and a[1] < b[1] + b[3] and b[1] < a[1] + a[3]


def cards(bridge, specs):  # noqa: ANN001, ANN201
    made = bridge.handle("board.add", {"items": specs})["created"]
    return [c["name"] for c in made]


def test_names_list_and_deletes():
    h, bridge, section = start("names")
    try:
        names = cards(bridge, [{"kind": "markdown", "markdown": "# Overview\ntext", "title": "Overview"},
                               {"kind": "markdown", "markdown": "# Core\nbody"},
                               {"kind": "note", "text": "a short note\nsecond line"},
                               {"kind": "file", "path": "long.py", "start_line": 1, "end_line": 20, "width": 900}])
        assert names == ["Overview", "Core", "a short note", "long.py:1-20"], names
        assert h.attr("long.py:1-20", "width") == 900
        link = bridge.handle("board.link", {"source": "Overview", "target": h.session.scene.get_node("Core").id,
                                            "label": "explains"})
        assert link["name"] == "Link" and link["target"] == "Core"

        listing = bridge.handle("board.list", {})
        assert listing["section"]["name"] == section
        content = listing["section"]["content"]
        by_name = {i["name"]: i for i in listing["items"]}
        assert {"Overview", "Core", "long.py:1-20"} <= set(by_name)
        assert all(by_name[n]["owner"] == "agent" for n in names)
        assert by_name["Overview"]["bounds"][1] >= content[1] - 0.5, "below the Context row"
        assert listing["links"] == [{"id": link["id"], "name": "Link", "source": "Overview", "target": "Core",
                                     "label": "explains", **{k: listing["links"][0][k] for k in
                                                              ("color", "routing", "owner")}}] \
            or listing["links"][0]["label"] == "explains"
        zones = [i for i in listing["items"] if i.get("role", "").startswith("context zone")]
        assert len(zones) == 6

        removed = bridge.handle("board.remove", {"nodes": ["Core"]})
        assert removed["removed"] == ["Core"] and removed["also_removed_links"] == ["Link"]
        again = cards(bridge, [{"kind": "markdown", "markdown": "# Core\nnew"}])
        assert again == ["Core_1"], "a deleted name is never handed out again"
        second = bridge.handle("board.link", {"source": "Overview", "target": "Core_1"})
        assert second["name"] == "Link_1"
        for ref in (section, "Context"):
            try:
                bridge.handle("board.move", {"node": ref, "dx": 10})
            except Exception as exc:  # noqa: BLE001
                assert "section" in str(exc) or "No node" in str(exc)
            else:
                raise AssertionError("the section can't be moved")
    finally:
        stop(h)


def test_rows_wrap_without_overlap_and_the_section_fits():
    h, bridge, section = start("rows")
    try:
        long = "\n\n".join(f"## Part {i}\n" + "words " * 60 for i in range(6))
        names = cards(bridge, [{"kind": "markdown", "markdown": long if i % 2 else "# Short", "title": f"Card {i}",
                                "width": 520} for i in range(10)])
        h.refresh()
        boxes = [h.session.world_bounds(n) for n in names]
        assert len({round(b[1]) for b in boxes}) > 1, "wrapped onto a new row"
        for i, a in enumerate(boxes):
            for b in boxes[i + 1:]:
                assert not overlap(a, b), (a, b)
        frame = h.session.world_bounds(section)
        for b in boxes:
            assert frame[0] <= b[0] and b[0] + b[2] <= frame[0] + frame[2] and b[1] + b[3] <= frame[1] + frame[3]
    finally:
        stop(h)


def test_move_arrange_and_styles():
    h, bridge, section = start("arrange")
    try:
        names = cards(bridge, [{"kind": "markdown", "markdown": "# A\n" + "x " * (40 * i), "title": f"Area {i}"}
                               for i in range(6)])
        result = bridge.handle("board.arrange", {"nodes": names, "layout": "grid", "columns": 3, "gap": 30})
        assert h.undo_label() == "Agent: arrange (grid)"
        boxes = [h.session.world_bounds(n) for n in names]
        for i, a in enumerate(boxes):
            for b in boxes[i + 1:]:
                assert not overlap(a, b)
        assert abs(boxes[3][1] - (max(b[1] + b[3] for b in boxes[:3]) + 30)) < 0.6, "row 2 under row 1's tallest"
        assert result["arranged"][4]["name"] == names[4]

        bridge.handle("board.move", {"node": names[5], "relative_to": names[0], "side": "left", "gap": 50})
        h.refresh()
        moved, anchor = h.session.world_bounds(names[5]), h.session.world_bounds(names[0])
        assert abs(moved[0] + moved[2] + 50 - anchor[0]) < 0.6 and abs(moved[1] - anchor[1]) < 0.6
        frame = h.session.world_bounds(section)
        assert frame[0] <= moved[0] - 39, "the section grew to the left"
        bridge.handle("board.move", {"node": names[5], "x": 5000, "y": 4000})
        h.refresh()
        moved = h.session.world_bounds(names[5])
        assert abs(moved[0] - 5000) < 0.6 and abs(moved[1] - 4000) < 0.6
        frame = h.session.world_bounds(section)
        assert frame[0] + frame[2] >= 5000 + moved[2] and frame[1] + frame[3] >= 4000 + moved[3]

        updated = bridge.handle("board.update", {"node": names[0], "accent_color": "#ff0000", "width": 700,
                                                 "title": "Overview"})
        assert updated["name"] == "Overview" and h.attr("Overview", "accent_color") == [255, 0, 0]
        assert h.attr("Overview", "title") == "Overview" and abs(updated["bounds"][2] - 700) < 0.6
        code = cards(bridge, [{"kind": "file", "path": "long.py", "start_line": 1, "end_line": 300, "width": 800,
                               "max_height": 400, "accent_color": "teal"}])[0]
        box = h.session.world_bounds(code)
        assert abs(box[2] - 800) < 0.6 and abs(box[3] - 400) < 0.6, box
        assert h.attr(code, "accent_color") == [86, 182, 194, 255]
        try:
            bridge.handle("board.update", {"node": code, "fill_opacity": 0.5})
        except Exception as exc:  # noqa: BLE001
            assert "has no fill_opacity" in str(exc)
        else:
            raise AssertionError("a style the type doesn't have")
        mine = h.run("create_note", "the user's", [-3000.0, -3000.0])
        h.select([])
        try:
            bridge.handle("board.move", {"node": mine, "dx": 5})
        except Exception as exc:  # noqa: BLE001
            assert "belongs to the user" in str(exc)
        else:
            raise AssertionError("the user's item")
    finally:
        stop(h)


def test_backdrops_ungroup_and_routed_links():
    h, bridge, section = start("backdrops")
    try:
        names = cards(bridge, [{"kind": "markdown", "markdown": f"# Step {i}", "title": f"Step {i}"}
                               for i in range(3)])
        bridge.handle("board.arrange", {"nodes": names, "layout": "row", "gap": 60})
        frame = bridge.handle("board.backdrop", {"nodes": names[:2], "title": "Flow", "color": "green"})
        assert frame["name"] == "Flow" and h.attr("Flow", "color") == [120, 190, 120]
        assert h.parent_of(names[0]) == "Flow" and h.parent_of("Flow") == section and h.attr("Flow", "agent_item")
        bridge.handle("board.move", {"node": names[1], "dy": 300})
        h.refresh()
        fb, nb = h.session.world_bounds("Flow"), h.session.world_bounds(names[1])
        assert fb[1] + fb[3] >= nb[1] + nb[3], "the backdrop refits around its contents"
        bridge.handle("board.backdrop", {"action": "update", "node": "Flow", "title": "Main flow", "add": [names[2]]})
        assert h.has("Main flow") and h.parent_of(names[2]) == "Main flow"
        gone = bridge.handle("board.ungroup", {"node": "Main flow"})
        assert not h.has("Main flow") and all(h.parent_of(n) == section for n in names)
        assert set(gone["released"]) == set(names)
        group = bridge.handle("board.group", {"nodes": names[:2], "title": "Pair"})
        bridge.handle("board.update", {"node": group["name"], "title": "Twins"})
        assert h.has("Twins")
        bridge.handle("board.ungroup", {"node": "Twins"})
        assert not h.has("Twins")

        # A row of three: the link from the first to the third goes around the middle one.
        bridge.handle("board.arrange", {"nodes": names, "layout": "row", "gap": 60})
        link = bridge.handle("board.link", {"source": names[0], "target": names[2], "color": "orange",
                                            "routing": "orthogonal"})
        waypoints = h.attr(link["name"], "waypoints")
        assert waypoints and h.attr(link["name"], "routing") == "elbow"
        assert h.attr(link["name"], "color") == [229, 160, 90]
        middle = h.session.world_bounds(names[1])
        points = [tuple(p) for p in waypoints]
        assert not any(segment_hits(p, q, middle) for p, q in zip(points, points[1:]))
        bridge.handle("board.move", {"node": names[2], "relative_to": names[0], "side": "below"})
        assert h.attr(link["name"], "waypoints") == [], "re-routed: straight once the way is clear"
        plain = bridge.handle("board.link", {"source": names[0], "target": names[1], "avoid": False})
        assert not h.attr(plain["name"], "agent_route")
    finally:
        stop(h)


def test_route_points_geometry():
    a, b = [0.0, 0.0, 100.0, 50.0], [400.0, 0.0, 100.0, 50.0]
    assert route_points(a, b, []) == []
    middle = [200.0, -10.0, 100.0, 70.0]
    waypoints = route_points(a, b, [middle])
    assert len(waypoints) == 2 and (waypoints[0][1] < -10 or waypoints[0][1] > 60)
    assert segment_hits((0, 25), (500, 25), middle) and not segment_hits((0, -50), (500, -50), middle)


def test_batch_run_and_requests():
    h, bridge, section = start("batch")
    try:
        result = bridge.handle("board.batch", {"operations": [
            {"op": "add", "items": [{"kind": "markdown", "markdown": "# One"}, {"kind": "markdown", "markdown": "# Two"}]},
            {"op": "arrange", "nodes": ["$0.0", "$0.1"], "layout": "column"},
            {"op": "backdrop", "nodes": ["$0.0", "$0.1"], "title": "Pair", "color": [200, 100, 50]},
            {"op": "link", "source": "$0.0", "target": "$0.1", "label": "next"},
            {"op": "update", "node": "$2", "color": "blue"},
        ]})
        assert len(result["results"]) == 5 and h.undo_label() == "Agent: 5 changes"
        assert h.parent_of("One") == "Pair" and h.attr("Pair", "color") == [90, 155, 240]
        h.undo()
        assert not h.has("One") and not h.has("Pair"), "one undo step"
        h.redo()
        count = len(h.session.scene.nodes)
        try:
            bridge.handle("board.batch", {"operations": [
                {"op": "add", "items": [{"kind": "note", "text": "three"}]},
                {"op": "move", "node": "nope", "dx": 1}]})
        except Exception as exc:  # noqa: BLE001
            assert "Operation 1 (move)" in str(exc) and "Nothing" in str(exc)
        else:
            raise AssertionError("a failing operation")
        assert len(h.session.scene.nodes) == count and not h.has("three"), "nothing was changed"

        ran = bridge.handle("board.run", {"command": "set_attrs", "args": ["One", {"font_size": 20}]})
        assert ran["changed"] >= 1 and h.attr("One", "font_size") == 20
        mine = h.run("create_note", "user's", [-4000.0, 0.0])
        h.select([])
        for args, words in (({"command": "set_attrs", "args": [mine, {"opacity": 0.5}]}, "belongs to the user"),
                            ({"command": "delete", "args": [["One"]]}, "isn't allowed"),
                            ({"command": "set_attrs", "args": ["One", {"agent_item": False}]}, "agent_")):
            try:
                bridge.handle("board.run", args)
            except Exception as exc:  # noqa: BLE001
                assert words in str(exc), str(exc)
            else:
                raise AssertionError(args)
        assert h.attr(mine, "opacity") == 1.0

        first = bridge.handle("board.add", {"items": [{"kind": "note", "text": "once"}], "request_id": "r1"})
        again = bridge.handle("board.add", {"items": [{"kind": "note", "text": "once"}], "request_id": "r1"})
        assert again["already_applied"] and again["created"] == first["created"] and not h.has("once_1")
        status = bridge.handle("board.status", {"request": "r1"})
        assert status["request"]["state"] == "applied" and status["board_open"] and status["section"] == section
        assert bridge.handle("board.status", {"request": "zzz"})["request"]["state"] == "unknown"
        try:
            bridge.handle("board.move", {"node": "nope", "dx": 1, "request_id": "r2"})
        except Exception:  # noqa: BLE001
            pass
        assert bridge.handle("board.status", {"request": "r2"})["request"]["state"] == "failed"
    finally:
        stop(h)


def test_snapshot_region_stays_readable():
    h, bridge, _section = start("snapshot")
    try:
        names = cards(bridge, [{"kind": "file", "path": "long.py", "start_line": 1, "end_line": 300}])
        tall = bridge.handle("board.snapshot", {"nodes": names})
        assert tall["scale"] >= 0.5 and "cropped_from" in tall and tall["note"]
        small = cards(bridge, [{"kind": "note", "text": "tiny"}])
        shot = bridge.handle("board.snapshot", {"nodes": small, "scale": 2})
        assert shot["scale"] == 2 and "cropped_from" not in shot
        box = bridge.handle("board.list", {"nodes": small})["items"][0]["bounds"]
        region = bridge.handle("board.snapshot", {"region": box})
        assert region["region"] == [round(v, 1) for v in box] and os.path.exists(region["path"])
    finally:
        stop(h)


def test_acceptance_architecture_overview():
    """The user's acceptance test: 11 cards in three coloured rows, linked, with no overlapping cards
    and no arrow through a card, all through the agent's tools."""
    h, bridge, _section = start("acceptance")
    try:
        rows = {"Overview": ["Overview"], "Areas": [f"Area {i}" for i in range(6)],
                "Workflows": [f"Workflow {i}" for i in range(4)]}
        colours = {"Overview": "blue", "Areas": "green", "Workflows": "orange"}
        operations: list[dict] = []
        for title, names in rows.items():
            operations.append({"op": "add", "items": [
                {"kind": "markdown", "title": n, "markdown": f"# {n}\n" + "detail " * (10 + 7 * i), "width": 360,
                 "accent_color": colours[title]} for i, n in enumerate(names)]})
        bridge.handle("board.batch", {"operations": operations})
        top = None
        frame_names = []
        for title, names in rows.items():
            placed = bridge.handle("board.arrange", {"nodes": names, "layout": "row", "gap": 40,
                                                     **({"relative_to": top, "side": "below", "gap": 80} if top
                                                        else {})})
            frame = bridge.handle("board.backdrop", {"nodes": names, "title": title, "color": colours[title]})
            top = frame["name"]
            frame_names.append(top)
            assert placed["arranged"]
        links = [("Overview", "Area 0"), ("Overview", "Area 5"), ("Area 0", "Area 5"), ("Area 1", "Workflow 3"),
                 ("Workflow 0", "Workflow 3")]
        bridge.handle("board.batch", {"operations": [{"op": "link", "source": a, "target": b, "label": "uses"}
                                                     for a, b in links]})
        listing = bridge.handle("board.list", {})
        items = {i["name"]: i for i in listing["items"]}
        card_names = [n for names in rows.values() for n in names]
        boxes = [items[n]["bounds"] for n in card_names]
        for i, a in enumerate(boxes):
            for b in boxes[i + 1:]:
                assert not overlap(a, b), (a, b)
        assert frame_names == ["Overview_1", "Areas", "Workflows"], "a taken name gets a suffix"
        frames = [items[t]["bounds"] for t in frame_names]
        for i, a in enumerate(frames):
            for b in frames[i + 1:]:
                assert not overlap(a, b), "the rows' backdrops don't overlap"
        assert {items[t]["color"][1] for t in frame_names} == {155, 190, 160}, "three colours"
        assert {items[n]["width"] for n in card_names} == {360}
        assert all(items[n]["parent"] in frame_names for n in card_names)
        assert len(listing["links"]) == 5 and all(link["label"] == "uses" for link in listing["links"])
        layout = bridge.layout
        for link in listing["links"]:
            ends = [layout.bounds(link["source"]), layout.bounds(link["target"])]
            waypoints = [tuple(p) for p in h.attr(link["name"], "waypoints")]
            from pixelref.builtins.agent_bridge.layout import edge_point

            first = waypoints[0] if waypoints else (ends[1][0] + ends[1][2] / 2, ends[1][1] + ends[1][3] / 2)
            last = waypoints[-1] if waypoints else (ends[0][0] + ends[0][2] / 2, ends[0][1] + ends[0][3] / 2)
            path = [edge_point(ends[0], first), *waypoints, edge_point(ends[1], last)]
            for name in card_names:
                if name in (link["source"], link["target"]):
                    continue
                box = layout.bounds(name)
                assert not any(segment_hits(p, q, box) for p, q in zip(path, path[1:])), (link["name"], name)
        shot = bridge.handle("board.snapshot", {"nodes": frame_names})
        assert shot["scale"] >= 0.5
    finally:
        stop(h)
