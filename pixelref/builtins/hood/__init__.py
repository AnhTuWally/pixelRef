"""Under the hood: the Node Editor. Every node of the board, with its attributes as plugs, and live
attribute connections between them (an output plug drives an input plug), like Maya's node editor.

Headless half (this module): the ``attr_connection`` node type, the evaluator that keeps driven
values up to date (``evaluate.py``), utility nodes (``utility.py``: math, remap, condition,
compose/split, time), plugs and value conversion (``plugs.py``), facets that show parts of a node
as nodes of their own (``facets.py``: each effect of a stack, an image's colour transform), and the
``hood.*`` commands. Scripts and ``--batch`` get the same behaviour as the app.

The Qt half (``ui.py``) is the Node Editor view.
"""

from __future__ import annotations

from typing import Any

from pixelref.plugin_api import CommandError, SceneError

from . import plugs as P
from .evaluate import CONNECTION, CONNECTION_TYPE, Evaluator
from .utility import UTILITY_NAMES, UTILITY_TYPES

SERVICE = "hood"
FACETS = "hood.facets"


class CopyRules:
    """Duplicate and Copy/Paste: a connection between two copied nodes goes along (and joins the
    copies); one with an end outside the copy stays behind."""

    def companions(self, session: Any, names: set[str], ids: set[str]) -> list[str]:
        return [node.name for node in session.scene.iter_nodes()
                if node.node_type == CONNECTION and node.name not in names
                and node.attrs.get("source") in ids and node.attrs.get("target") in ids]


class Hood:
    """The ``hood`` service: the evaluator and plug helpers, for the editor and other plugins."""

    def __init__(self, session: Any, evaluator: Evaluator) -> None:
        self.session = session
        self.evaluator = evaluator
        self.frame_override: int | None = None  # render --frame
        self.live_plugs: dict[str, Any] = {}  # path -> plugs.LivePlug (the app adds current_frame)

    # ---- Plug references ------------------------------------------------------------------

    def parse(self, ref: Any) -> tuple[str, str]:
        """``"Node.plug"`` (or ``("Node", "plug")``, or a node id before the dot) -> (name, path).
        Node names may contain dots: the longest existing name that leaves a valid plug wins."""
        scene = self.session.scene
        if isinstance(ref, (list, tuple)) and len(ref) == 2:
            name = scene.resolve(str(ref[0]))
            P.plug_spec(self.session, name, str(ref[1]))
            return name, str(ref[1])
        text = str(ref)
        dots = [i for i, ch in enumerate(text) if ch == "."]
        error: Exception | None = None
        for i in reversed(dots):
            head, path = text[:i], text[i + 1:]
            if not (scene.has(head) or head in scene.by_id):
                continue
            name = scene.resolve(head)
            try:
                P.plug_spec(self.session, name, path)
                return name, path
            except SceneError as exc:
                error = exc
        if error is not None:
            raise CommandError(str(error))
        raise CommandError(f"'{text}': use 'Node.plug' (for example 'Image.opacity' or 'Image.translate.x')")

    def label(self, name: str | None, path: str) -> str:
        return f"{name}.{path}" if name else f"?.{path}"

    # ---- Queries --------------------------------------------------------------------------

    def driver_of(self, name: str, attr: str) -> str | None:
        """'Source.plug' driving an attribute of a node (or a part of it), or None."""
        if name not in self.session.scene.nodes:
            return None
        conn = self.evaluator.driver(name, attr)
        if conn is None:
            return None
        return self.label(self.session.scene.name_of_id(conn.source), conn.source_plug)

    def is_driven(self, name: str, keys: tuple[str, ...]) -> bool:
        driven = self.evaluator.driven_keys(name)
        return any(key in driven for key in keys)


def activate(ctx: Any) -> None:
    session = ctx.session
    scene = session.scene
    ctx.register_node_type(CONNECTION_TYPE)
    for node_type in UTILITY_TYPES:
        ctx.register_node_type(node_type)
    ctx.declare_extension_point(FACETS, "HoodFacet: parts of a node shown as nodes of their own in the Node Editor")
    ctx.contribute("scene.copy_rules", CopyRules())

    evaluator = Evaluator(session)
    hood = Hood(session, evaluator)
    ctx.provide_service(SERVICE, hood)

    stream = scene.event_stream
    ctx.track(stream.on("node.attr_changed", evaluator.on_attr_changed))
    for event in ("node.created", "node.deleted", "node.renamed", "node.reparented", "scene.loaded", "scene.cleared"):
        ctx.track(stream.on(event, evaluator.on_structure))
    scene.attr_guards.append(evaluator.guard)
    ctx.track(lambda: evaluator.guard in scene.attr_guards and scene.attr_guards.remove(evaluator.guard))

    from .facets import activate_facets

    activate_facets(ctx)

    def prune_dangling() -> None:
        """A connection whose source or target was deleted goes too (in the same undo step)."""
        index = evaluator.index()
        doomed = [c.name for c in index.conns
                  if not scene.name_of_id(c.source) or not scene.name_of_id(c.target)]
        for name in doomed:
            if scene.has(name):
                scene.delete_node(name)
                session.selection.remove([name])

    ctx.track(session.commands.on_tidy(prune_dangling))
    ctx.track(session.commands.on_tidy(evaluator.flush))

    def after_change(event: Any) -> None:
        """Edits made outside a command (scripts writing the scene directly): evaluate them too."""
        if evaluator.pending and not session.commands.depth and not session.undo.in_chunk:
            if evaluator.flush():
                session.notify_changed("hood")

    def after_replace(event: Any) -> None:
        """Opened or undone: bring driven values up to date (time nodes start at their first frame
        on open, or at ``render --frame``)."""
        reason = (event.payload or {}).get("reason")
        if reason in ("open", "new"):
            set_frames(hood.frame_override, transient=True, notify=False)
        evaluator.invalidate()
        if evaluator.evaluate_all():
            session.notify_changed("hood")

    ctx.on("document.changed", after_change)
    ctx.on("document.replaced", after_replace)

    # ---- Commands -------------------------------------------------------------------------

    def describe(conn: Any) -> dict[str, Any]:
        return {"name": conn.name,
                "source": hood.label(scene.name_of_id(conn.source), conn.source_plug),
                "target": hood.label(scene.name_of_id(conn.target), conn.target_plug),
                "enabled": conn.enabled, "error": evaluator.errors.get(conn.name, "")}

    def check_connectable(source: str, spath: str, target: str, tpath: str) -> None:
        sspec = P.plug_spec(session, source, spath)
        tspec = P.plug_spec(session, target, tpath)
        if sspec.direction not in ("out", "both"):
            raise CommandError(f"'{source}.{spath}' is an input only")
        if tspec.direction not in ("in", "both") or tpath == P.SELF:
            raise CommandError(f"'{target}.{tpath}' can't be driven (it is an output)")
        fn, reason = P.converter(sspec.attr, tspec.attr)
        if fn is None:
            raise CommandError(f"Can't connect {source}.{spath} → {target}.{tpath}: {reason}")
        skey, _ = P.split(spath)
        tkey, _ = P.split(tpath)
        start = (scene.get_node(target).id, tkey)
        goal = (scene.get_node(source).id, skey)
        if start == goal:
            raise CommandError(f"'{source}.{spath}' can't drive part of itself")
        path = evaluator.path_between(start, goal)
        if path is not None:
            steps = " → ".join(f"{scene.name_of_id(uid)}.{key}" for uid, key in [goal, *path])
            raise CommandError(f"That would make a cycle: {steps}")

    def overlapping(target_id: str, tpath: str) -> list[str]:
        tkey, tsub = P.split(tpath)
        found = []
        for conn in evaluator.index().conns:
            if conn.target != target_id or conn.tkey != tkey:
                continue
            if not conn.tsub or not tsub or conn.tsub == tsub:
                found.append(conn.name)
        return found

    def connect(source: Any, target: Any, enabled: bool = True) -> str:
        """Drive a plug with another: ``hood.connect("A.opacity", "B.opacity")``. Plugs are
        attributes (``opacity``), components (``translate.x``, ``color.r``) or facet values
        (``effects/<id>/radius``). Connecting into a plug that is already driven replaces that
        connection. ``Node.self`` into a reference attribute just sets the reference. Returns the
        connection's name."""
        sname, spath = hood.parse(source)
        tname, tpath = hood.parse(target)
        if spath == P.SELF:
            tspec = P.plug_spec(session, tname, tpath)
            source_id = scene.get_node(sname).id
            if tspec.attr.type == "node_ref":
                scene.set_attr(tname, tpath, source_id)
            elif tspec.attr.type == "node_refs":
                refs = list(P.whole_value(session, tname, tpath) or [])
                if source_id not in refs:
                    scene.set_attr(tname, tpath, refs + [source_id])
            else:
                raise CommandError(f"'{tname}.{tpath}' isn't a reference: Self only connects to references")
            return ""
        check_connectable(sname, spath, tname, tpath)
        target_id = scene.get_node(tname).id
        for old in overlapping(target_id, tpath):
            scene.delete_node(old)
        name = scene.unique_name("Connection")
        scene.create_node(CONNECTION, name, attrs={
            "source": scene.get_node(sname).id, "source_plug": spath,
            "target": target_id, "target_plug": tpath, "enabled": bool(enabled)})
        evaluator.invalidate()
        skey, _ = P.split(spath)
        evaluator.mark(sname, skey)
        return name

    def find(spec: Any) -> list[str]:
        """Connection names from a connection name, or a 'Node.plug' target."""
        text = str(spec)
        if scene.has(text) and scene.get_node(text).node_type == CONNECTION:
            return [text]
        name, path = hood.parse(spec)
        return overlapping(scene.get_node(name).id, path)

    def disconnect(target: Any, source: Any = None) -> int:
        """Break the connection driving ``target`` ('Node.plug', or a connection's name). With
        ``source`` too, only the one from it (``hood.disconnect("B.opacity", "A.opacity")``).
        The target keeps its last value. Returns how many were removed."""
        names = find(target)
        if source is not None:
            sname, spath = hood.parse(source)
            sid = scene.get_node(sname).id
            names = [n for n in names if scene.get_node(n).attrs.get("source") == sid
                     and scene.get_node(n).attrs.get("source_plug") == spath]
        for name in names:
            scene.delete_node(name)
        evaluator.invalidate()
        return len(names)

    def disconnect_all(node: str) -> int:
        """Break every connection into or out of a node."""
        conns = evaluator.connections_of(scene.resolve(node))
        for conn in conns:
            if scene.has(conn.name):
                scene.delete_node(conn.name)
        evaluator.invalidate()
        return len(conns)

    def set_connection_enabled(connection: Any, enabled: bool = True) -> None:
        """Switch a connection off (the target keeps its value and can be edited) or back on."""
        for name in find(connection):
            scene.set_attr(name, "enabled", bool(enabled))
            if enabled:
                conn_node = scene.get_node(name)
                source = scene.name_of_id(conn_node.attrs.get("source") or "")
                if source:
                    evaluator.invalidate()
                    evaluator.mark(source, P.split(conn_node.attrs.get("source_plug") or "")[0])

    def connections(node: str | None = None) -> list[dict[str, Any]]:
        """Every connection (or those into or out of ``node``): name, source, target, enabled, error."""
        conns = evaluator.index().conns if node is None else evaluator.connections_of(scene.resolve(node))
        return [describe(c) for c in conns]

    def driver_of(plug: Any) -> str | None:
        """What drives a plug: 'Source.plug', or None."""
        name, path = hood.parse(plug)
        conn = evaluator.driver(name, path)
        return hood.label(scene.name_of_id(conn.source), conn.source_plug) if conn else None

    def list_plugs(node: str, components: bool = False) -> list[dict[str, Any]]:
        """The plugs of a node: path, type, direction, group, and what drives it."""
        name = scene.resolve(node)
        out = []
        for plug in P.plugs(session, name, components=components):
            conn = evaluator.driver(name, plug.path) if plug.path != P.SELF else None
            out.append({"path": plug.path, "type": plug.attr.type, "direction": plug.direction,
                        "group": plug.group,
                        "driven_by": hood.label(scene.name_of_id(conn.source), conn.source_plug) if conn else None})
        return out

    def create_utility(node_type: str, name: str | None = None, **attrs: Any) -> str:
        """Add a utility node (math, remap, condition, compose2, split2, compose_color, split_color,
        time); it lives only under the hood. Returns its name."""
        if node_type not in UTILITY_NAMES:
            raise CommandError(f"Utility nodes: {', '.join(sorted(UTILITY_NAMES))}")
        final = scene.unique_name(name or session.types.label(node_type).replace(" ", ""))
        scene.create_node(node_type, final, attrs=attrs)
        evaluator.invalidate()
        evaluator.mark(final, next(iter(P.node_specs(session, final))))
        evaluator.mark_all()
        return final

    def evaluate() -> int:
        """Evaluate every connection now; returns how many values changed."""
        before = evaluator.write_count
        evaluator.invalidate()
        evaluator.evaluate_all()
        return evaluator.write_count - before

    def set_frames(frame: int | None, node: Any = None, transient: bool = True, notify: bool = True) -> list[str]:
        names = ([scene.resolve(n) for n in ([node] if isinstance(node, str) else node)] if node is not None
                 else [n.name for n in scene.iter_nodes() if n.node_type == "time"])
        changed = []
        for name in names:
            n = scene.get_node(name)
            if n.node_type != "time":
                continue
            value = int(n.attrs.get("start", 1)) if frame is None else int(frame)
            if n.attrs.get("frame") != value:
                scene.set_attr(name, "frame", value, strict=False)
                changed.append(name)
        if changed and transient:
            evaluator.flush()
            if notify:
                session.notify_changed("hood.time")
        return changed

    def set_frame(frame: int, node: Any = None) -> list[str]:
        """Put time nodes (default: every one) at ``frame`` and update what they drive. Like playing,
        this is not an undo step and doesn't mark the board as changed."""
        return set_frames(int(frame), node)

    def set_plug(plug: Any, value: Any) -> None:
        """Set a plug's value: an attribute, a component (``B.translate.x``) or a facet value
        (``B.effects/<id>/radius``). A driven plug refuses, like ``set_attr``."""
        name, path = hood.parse(plug)
        live = P.live_plug(session, name, path)
        if live is not None:
            live.write(name, value)
            evaluator.mark(name, path)
            return
        key, sub = P.split(path)
        spec = P.plug_spec(session, name, path)
        part = spec.attr.validate(value) if not (spec.attr.readonly or spec.attr.computed) else None
        if part is None:
            raise CommandError(f"'{name}.{path}' is read-only")
        node = scene.get_node(name)
        whole = P.whole_value(session, name, key)
        scene.set_attr(name, key, P.inject(session, name, key, sub, whole, part, scene.attr_spec(node, key)))

    def insert_node(connection: str, node: str) -> list[str]:
        """Put a node into a connection: source → node's first fitting input, its first fitting
        output → target. Returns the two new connections."""
        conn_node = scene.get_node(connection)
        if conn_node.node_type != CONNECTION:
            raise CommandError(f"'{connection}' isn't a connection")
        a = conn_node.attrs
        source, target = scene.name_of_id(a.get("source") or ""), scene.name_of_id(a.get("target") or "")
        middle = scene.resolve(node)
        if not source or not target:
            raise CommandError("That connection has a missing end")
        sspec = P.plug_spec(session, source, a["source_plug"])
        tspec = P.plug_spec(session, target, a["target_plug"])
        candidates = [p for p in P.plugs(session, middle) if p.path != P.SELF]

        def closest(other: Any) -> Any:
            # Same type first, then any other lossless fit, text conversions last: a number
            # wire goes into Math.a, not Math.note.
            def rank(p: Any) -> int:
                if p.attr.type == other.attr.type:
                    return 0
                return 2 if "string" in (p.attr.type, other.attr.type) or p.attr.type == "text" else 1
            return lambda plugs: sorted(plugs, key=rank)

        inp = next((p for p in closest(sspec)(candidates) if p.direction in ("in", "both")
                    and "." not in p.path and p.group != "Output"
                    and P.compatible(sspec.attr, p.attr)), None)
        outs = closest(tspec)(candidates)
        out = next((p for p in outs if p.direction in ("out", "both") and "." not in p.path
                    and (p.attr.readonly or p.attr.computed or p.group == "Output")
                    and P.compatible(p.attr, tspec.attr)), None)
        if out is None:
            out = next((p for p in outs if p.direction in ("out", "both") and "." not in p.path
                        and p is not inp and P.compatible(p.attr, tspec.attr)), None)
        if inp is None or out is None:
            raise CommandError(f"'{middle}' has no plugs that fit between "
                               f"{source}.{a['source_plug']} and {target}.{a['target_plug']}")
        scene.delete_node(connection)
        evaluator.invalidate()
        first = connect(f"{source}.{a['source_plug']}", (middle, inp.path))
        second = connect((middle, out.path), f"{target}.{a['target_plug']}")
        return [first, second]

    ctx.command("set_plug", set_plug, label=lambda plug, *a, **k: f"Set {plug}")
    ctx.command("insert_node", insert_node, label="Insert node")
    ctx.command("connect", connect, label="Connect plugs")
    ctx.command("disconnect", disconnect, label="Break connection")
    ctx.command("disconnect_all", disconnect_all, label="Break connections")
    ctx.command("set_connection_enabled", set_connection_enabled, label="Switch connection")
    ctx.command("connections", connections, undoable=False, echo=False)
    ctx.command("driver_of", driver_of, undoable=False, echo=False)
    ctx.command("list_plugs", list_plugs, undoable=False, echo=False)
    ctx.command("create_utility", create_utility, label=lambda t, *a, **k: f"Add {t.replace('_', ' ')} node")
    ctx.command("evaluate", evaluate, label="Evaluate connections")
    ctx.command("set_frame", set_frame, undoable=False)


def activate_ui(ui: Any) -> None:
    from .ui import activate_hood_ui

    activate_hood_ui(ui)
