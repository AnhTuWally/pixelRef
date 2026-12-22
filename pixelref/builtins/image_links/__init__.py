"""Linked images: several image nodes that share one picture, each with its own look.

Replacing the picture of any of them (by hand, a template fill, a script…) gives it to all of them.
Only the picture follows (``asset`` / ``path``): layer, exposure, colour, crop, effects, place and
size stay each image's own. A picture of another size is fitted where the old one showed
(``refit.py``).

A set is stored as references: every member but one, the *root*, has the root's id in
``source_image``. The root is bookkeeping only; to the user all members are equal. References
(rather than a shared group name) are what Duplicate, Paste and importing a board already remap, so
a copy of a whole set is a set of its own.

The update joins the undo step of the edit that caused it: changes are noted as they happen and
applied when the command ends (``CommandRegistry.on_tidy``).
"""

from __future__ import annotations

from typing import Any, Callable

from pixelref.plugin_api import Attr, CommandError, SceneError, fast_copy

from .refit import refit

IMAGE = "image"
SERVICE = "image_links"
OFFSET = 24.0  # what Duplicate moves its copies by

ATTRS = (
    Attr("source_image", "node_ref", "", group="Image", hidden=True, omit_default=True,
         doc="Linked images: the image this one shares its picture with (empty on that image itself)"),
    Attr("source_frame", "any", None, group="Image", hidden=True, omit_default=True,
         doc="Linked images: the frame pictures are fitted into, {size, scale, shown}, once one of another size came"),
)


def source_of(attrs: dict[str, Any]) -> tuple[str, str]:
    """What an image shows, to compare: its asset, or its path when it has no asset."""
    asset = str(attrs.get("asset", "") or "")
    return ("asset", asset) if asset else ("path", str(attrs.get("path", "") or ""))


class CopyRules:
    """A copy made without its set's root is an independent image; a set copied whole is a new set."""

    def prepare(self, session: Any, node: Any, attrs: dict[str, Any], ids: set[str]) -> None:
        root = attrs.get("source_image")
        if root and root not in ids:
            attrs.pop("source_image", None)
            attrs.pop("source_frame", None)


class ImageLinks:
    """The ``image_links`` service: which images share a picture, and keeping them in step."""

    def __init__(self, session: Any) -> None:
        self.session = session
        self.scene = session.scene
        # Called with the names of linked images whose layer the new file doesn't have, and the file.
        self.on_missing_layer: list[Callable[[list[tuple[str, str]]], None]] = []
        # Called with {image: why} for linked images that couldn't take the new picture.
        self.on_refused: list[Callable[[dict[str, str]], None]] = []
        self._known: dict[str, tuple[str, str]] = {}  # id -> what it showed when last in step
        self._edited: dict[str, None] = {}  # ids whose picture was written since, in order
        self._structure = False  # images came, went or changed sets
        self._writing = False

    # ---- Sets -----------------------------------------------------------------------------

    def is_image(self, node_id: str) -> bool:
        name = self.scene.name_of_id(node_id)
        return bool(name) and self.scene.get_node(name).node_type == IMAGE

    def sets(self) -> dict[str, list[str]]:
        """{root id: the names of its images, in board order}."""
        images = [n for n in self.scene.iter_nodes() if n.node_type == IMAGE]
        roots = {n.attrs["source_image"] for n in images if n.attrs.get("source_image")}
        found: dict[str, list[str]] = {}
        if roots:
            for node in images:
                key = node.attrs.get("source_image") or node.id
                if key in roots:
                    found.setdefault(key, []).append(node.name)
        return found

    def members(self, name: str) -> list[str]:
        """The images sharing ``name``'s picture, itself included ([] when it isn't linked)."""
        node = self.scene.get_node(name)
        if node.node_type != IMAGE:
            return []
        names = self.sets().get(node.attrs.get("source_image") or node.id, [])
        return names if len(names) > 1 else []

    # ---- Noticing changes -----------------------------------------------------------------

    @property
    def pending(self) -> bool:
        return bool(self._edited) or self._structure

    def on_attr_changed(self, event: Any) -> None:
        attr = event.payload.get("attr")
        if attr not in ("asset", "path", "source_image") or self._writing:
            return
        node = self.scene.nodes.get(event.payload.get("name"))
        if node is None or node.node_type != IMAGE:
            return
        if attr == "source_image":
            self._structure = True
        else:
            self._edited[node.id] = None

    def on_structure(self, event: Any) -> None:
        self._structure = True

    def restart(self) -> None:
        """Another board, or this one undone: what it shows is in step as it is."""
        self._edited.clear()
        self._structure = False
        self._remember(self.sets())

    def _remember(self, sets: dict[str, list[str]]) -> None:
        nodes = [self.scene.get_node(name) for names in sets.values() for name in names]
        self._known = {node.id: source_of(node.attrs) for node in nodes}

    # ---- Keeping in step --------------------------------------------------------------------

    def flush(self) -> list[str]:
        """Give each set the picture one of its images was given. Returns the images changed."""
        if self._writing or not self.pending:
            return []
        changed: list[str] = []
        for _round in range(8):  # what follows from a change can change another set (Node Editor wires)
            edited, self._edited = list(self._edited), {}
            if self._structure:
                self._structure = False
                self._writing = True
                try:
                    self.repair()
                finally:
                    self._writing = False
            sets = self.sets()
            for names in sets.values():
                changed.extend(self._sync(names, edited))
            self._remember(sets)
            hood = self.session.services.get("hood")
            if hood is not None and hood.evaluator.pending:
                hood.evaluator.flush()
            if not self._edited:
                break
        return list(dict.fromkeys(changed))

    def _sync(self, names: list[str], edited: list[str]) -> list[str]:
        by_id = {self.scene.get_node(name).id: name for name in names}
        # Written with what it already showed (a template placing its image again): not a change.
        moved = [i for i in edited if i in by_id
                 and self._known.get(i) != source_of(self.scene.get_node(by_id[i]).attrs)]
        if not moved:
            return []
        known = [i for i in moved if i in self._known]
        leader = by_id[(known or moved)[-1]]
        return self.give(leader, [name for name in names if name != leader])

    def give(self, leader: str, names: list[str]) -> list[str]:
        """Show ``leader``'s picture on ``names``; returns those that changed."""
        attrs = self.scene.get_node(leader).attrs
        picture = {"asset": str(attrs.get("asset", "") or ""), "path": str(attrs.get("path", "") or "")}
        images = self.session.services.require("images")

        def size(source: dict[str, Any]) -> Any:
            return images.sizer({**source, "crop": None})

        new_size = size(attrs)
        changed: list[str] = []
        refused: dict[str, str] = {}
        was_writing, self._writing = self._writing, True
        try:
            for name in names:
                own = self.scene.get_node(name).attrs
                if source_of(own) == source_of(picture):
                    continue
                values: dict[str, Any] = dict(picture)
                # A template slot places its own image: another scale would move the slot itself.
                old_size = size(own) if new_size is not None and not own.get("tpl_box") else None
                if old_size is not None:
                    values.update(refit(own, old_size, new_size))
                try:
                    self.scene.set_attrs(name, values)
                except SceneError as exc:  # driven by a Node Editor connection
                    refused[name] = str(exc)
                    continue
                changed.append(name)
        finally:
            self._writing = was_writing
        if refused:
            for listener in list(self.on_refused):
                listener(refused)
        if changed:
            missing = self.missing_layers([leader, *changed])
            if missing:
                for listener in list(self.on_missing_layer):
                    listener(missing)
        return changed

    def missing_layers(self, names: list[str]) -> list[tuple[str, str]]:
        """(image, layer) for those set to a layer their file doesn't have (they show its beauty)."""
        exr = self.session.services.get("exr")
        if exr is None:
            return []
        out = []
        for name in names:
            node = self.scene.get_node(name)
            layer = str(node.attrs.get("exr_layer", "") or "")
            if layer and layer not in exr.layers(node):
                out.append((name, layer))
        return out

    # ---- Sets coming apart --------------------------------------------------------------------

    def _write(self, name: str, root: str, keep_frame: bool = True) -> None:
        values: dict[str, Any] = {"source_image": root}
        if not keep_frame:
            values["source_frame"] = None
        self.scene.set_attrs(name, values)

    def leave(self, name: str) -> None:
        """Take an image out of its set; it keeps what it shows. The others stay linked."""
        node = self.scene.get_node(name)
        others = [n for n in self.members(name) if n != name]
        if others and not node.attrs.get("source_image"):  # it was the root: the next one takes over
            self._promote(others)
        self._write(name, "", keep_frame=False)

    def _promote(self, names: list[str]) -> None:
        root = self.scene.get_node(names[0]).id
        self._write(names[0], "", keep_frame=len(names) > 1)
        for name in names[1:]:
            self._write(name, root)

    def repair(self) -> None:
        """After images came or went: a set whose root is gone gets a new one, a reference to a
        copy goes to that copy's root, and an image left alone is a plain image again."""
        nodes = {n.id: n for n in self.scene.iter_nodes() if n.node_type == IMAGE}

        def root_of(node: Any) -> str:
            seen = {node.id}
            ref = node.attrs.get("source_image") or ""
            while ref in nodes and nodes[ref].attrs.get("source_image"):
                if ref in seen:
                    return ""  # a circle (a damaged file)
                seen.add(ref)
                ref = nodes[ref].attrs["source_image"]
            return "" if ref == node.id else ref

        for node, root in [(n, root_of(n)) for n in nodes.values() if n.attrs.get("source_image")]:
            if root != node.attrs["source_image"]:
                self._write(node.name, root)
        sets = self.sets()
        for root, names in sets.items():
            if root not in nodes:
                self._promote(names)
        linked = {name for names in self.sets().values() if len(names) > 1 for name in names}
        for node in nodes.values():
            if node.attrs.get("source_frame") is not None and node.name not in linked:
                self.scene.set_attr(node.name, "source_frame", None)


def activate(ctx: Any) -> None:
    session = ctx.session
    scene = session.scene
    ctx.extend_node_type(IMAGE, ATTRS)
    links = ImageLinks(session)
    ctx.provide_service(SERVICE, links)
    ctx.contribute("scene.copy_rules", CopyRules())

    ctx.track(scene.event_stream.on("node.attr_changed", links.on_attr_changed))
    for event in ("node.created", "node.deleted"):
        ctx.track(scene.event_stream.on(event, links.on_structure))
    ctx.track(session.commands.on_tidy(links.flush))

    def after_change(event: Any) -> None:
        """Edits made outside a command (scripts writing the scene directly)."""
        if links.pending and not session.commands.depth and not session.undo.in_chunk and links.flush():
            session.notify_changed("image_links")

    ctx.on("document.changed", after_change)
    ctx.on("document.replaced", lambda event: links.restart())
    links.restart()

    # ---- Commands -----------------------------------------------------------------------------

    def names_of(nodes: Any) -> list[str]:
        if nodes is None:
            return session.selection.names
        return list(dict.fromkeys(scene.resolve(n) for n in ([nodes] if isinstance(nodes, str) else nodes)))

    def images_of(nodes: Any) -> list[str]:
        return [n for n in names_of(nodes) if scene.get_node(n).node_type == IMAGE]

    def field_of(name: str) -> str:
        attrs = scene.get_node(name).attrs
        return str(attrs.get("tpl_field", "") or "") if attrs.get("tpl_box") else ""

    def in_grid(name: str) -> bool:
        attrs = scene.get_node(name).attrs
        return bool(attrs.get("tpl_cell") or attrs.get("tpl_grid"))

    def link(nodes: Any = None, source: str | None = None) -> list[str]:
        """Make images (default: the selected ones) share one picture, each keeping its own look.

        The picture comes from ``source``, else from the template field among them, else from the
        image selected last. Returns every image of the set."""
        names = images_of(nodes)
        if source is not None:
            source = scene.resolve(source)
            if scene.get_node(source).node_type != IMAGE:
                raise CommandError(f"'{source}' is not an image")
            names = list(dict.fromkeys([source, *names]))
        if len(names) < 2:
            raise CommandError("Select two or more images to link")
        if any(in_grid(n) for n in names):
            raise CommandError("Images of a template's grid can't be linked: each cell shows its own picture")
        picked = next((n for n in names if field_of(n)), None)
        if source is None:
            active = session.selection.active if nodes is None else None
            source = picked or (active if active in names else names[0])
        after = dict.fromkeys([*(links.members(source) or [source]), *names])
        fields = [n for n in after if field_of(n)]
        if len(fields) > 1:
            raise CommandError(f"'{fields[0]}' and '{fields[1]}' are both template fields, filled with their own "
                               "pictures: link the other images to one of them")
        if not source_of(scene.get_node(source).attrs)[1]:
            raise CommandError(f"'{source}' has no picture to share")
        already = set(links.members(source))
        joining = [n for n in names if n != source and n not in already]
        for name in joining:
            links.leave(name)
        root = scene.get_node(source).attrs.get("source_image") or scene.get_node(source).id
        for name in joining:
            scene.set_attr(name, "source_image", root)
        links.give(source, joining)
        return links.members(source)

    def unlink(nodes: Any = None) -> list[str]:
        """Give images (default: the selected ones) a picture of their own again. They keep what
        they show, and the others of their set stay linked. Returns the images unlinked."""
        names = [n for n in images_of(nodes) if links.members(n)]
        if not names:
            raise CommandError("Select a linked image")
        for name in names:
            links.leave(name)
        return names

    def members(node: str) -> list[str]:
        """The images sharing an image's picture, itself included, in board order (none: not linked)."""
        return links.members(scene.resolve(node))

    def select(nodes: Any = None) -> list[str]:
        """Select every image sharing a picture with these (default: the selected ones)."""
        found = dict.fromkeys(m for n in images_of(nodes) for m in links.members(n))
        if not found:
            raise CommandError("Select a linked image")
        session.selection.set(list(found))
        return list(found)

    def duplicate(nodes: Any = None) -> list[str]:
        """Duplicate the selection (or ``nodes``), with every copied image linked to its original:
        replace the picture of one and the others follow. Images inside groups are linked too."""
        names = scene.top_level(names_of(nodes))
        inside = [n for name in names for n in [name, *scene.descendants(name)]]
        found = [n for n in inside if scene.get_node(n).node_type == IMAGE]
        if not found:
            raise CommandError("Select an image to duplicate linked")
        if all(in_grid(n) for n in found):
            raise CommandError("Images of a template's grid can't be linked: each cell shows its own picture")
        order = list(reversed(names))
        copies = ctx.run("duplicate", order, offset=(OFFSET, OFFSET))
        pairs = []
        for original, copy in zip(order, copies):
            pairs += zip([original, *scene.descendants(original)], [copy, *scene.descendants(copy)])
        pairs = [(a, b) for a, b in pairs if scene.get_node(a).node_type == IMAGE and not in_grid(a)]
        if session.commands.exists("templates.detach"):
            ctx.run("templates.detach", [copy for _original, copy in pairs])
        for original, copy in pairs:
            node = scene.get_node(original)
            scene.set_attrs(copy, {"source_image": node.attrs.get("source_image") or node.id,
                                   "source_frame": fast_copy(node.attrs.get("source_frame"))})
        session.selection.set(copies)
        return copies

    ctx.command("duplicate", duplicate, label="Duplicate linked")
    ctx.command("link", link, label="Link to source")
    ctx.command("unlink", unlink, label="Unlink images")
    ctx.command("members", members, undoable=False)
    ctx.command("select", select, undoable=False)


def activate_ui(ui: Any) -> None:
    from .ui import activate_links_ui

    activate_links_ui(ui)
