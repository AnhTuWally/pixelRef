"""Keeps the canvas items in step with the document.

The node graph is the single source of truth. After every command (and on
undo/redo/open) :meth:`CanvasDocument.refresh` brings the QGraphicsScene in
line with the scene graph, recreating only items whose node data changed.
Items are built by the node-type plugins' factories (``ui.node_ui(...)``);
nodes with no factory are drawn as placeholders, and nodes without canvas
presence (cameras, presets) get no item.

During a drag, tools move the items directly (cheap live feedback) and the
result is written back to the document with one command when the drag ends
(:meth:`end_interaction`).
"""

from __future__ import annotations

import functools
import logging
import math
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable, Iterator

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QImage, QPainter, QTransform
from PySide6.QtWidgets import QGraphicsItem

from ...core import perf
from ...core.extensions import Disposable
from ...core.values import differs
from .items import ContainerItem, NodeItemMixin, PlaceholderItem
from .lift import LIFT_MIN, Lift
from .view import CanvasScene

if TYPE_CHECKING:
    from ..app import App
    from .view import CanvasView

logger = logging.getLogger(__name__)


@dataclass
class NodeTypeUI:
    """How a node type looks and behaves in the Qt UI (registered by its plugin)."""

    type_name: str
    factory: Callable[["CanvasDocument", dict[str, Any]], Any] | None = None
    label: str = ""  # friendly name, e.g. "Text note"
    icon: str = ""  # icon name (ui.icons) for the inspector header
    badge: tuple[str, str] | None = None  # outliner badge (colour, letter)
    describe: Callable[[str, dict[str, Any]], list[str]] | None = None  # extra inspector header facts
    post_sync: Callable[[Any, dict[str, Any]], None] | None = None  # after every refresh
    double_click: Callable[["CanvasView", Any], bool] | None = None
    # Attributes the item shows by itself, like PLACEMENT_ATTRS: a change of only these (and
    # placement) calls ``item.update_live_attrs(attrs)`` instead of building a new item (an online
    # video keeps playing while its bookmarks change).
    live_attrs: frozenset[str] = frozenset()
    plugin: str | None = None


# Attributes an existing item shows by itself (its transform, opacity, visibility, lock):
# a change of only these updates the item instead of building a new one.
PLACEMENT_ATTRS = frozenset({"translate", "rotate", "scale", "pivot", "opacity", "visibility", "locked"})
_MISSING = object()


class ItemTable(dict):
    """``{node name: item}`` that also lists its items by class.

    Hit tests and overlays run on every mouse move and every frame, and most of them only care about
    one kind of item (links, stacks, compare viewers…) of which a board has few or none. ``of`` finds
    those once; the lists are dropped by any change to the table, so they can never be out of date.
    """

    def __init__(self) -> None:
        super().__init__()
        self._by_class: dict[type, tuple[Any, ...]] = {}

    def of(self, cls: type) -> tuple[Any, ...]:
        """The items that are instances of ``cls``, in table order."""
        found = self._by_class.get(cls)
        if found is None:
            found = self._by_class[cls] = tuple(item for item in self.values() if isinstance(item, cls))
        return found

    def _changes(method: Callable[..., Any]) -> Callable[..., Any]:  # noqa: N805  (a decorator)
        @functools.wraps(method)
        def change(self: "ItemTable", *args: Any, **kwargs: Any) -> Any:
            self._by_class.clear()
            return method(self, *args, **kwargs)

        return change

    __setitem__ = _changes(dict.__setitem__)
    __delitem__ = _changes(dict.__delitem__)
    __ior__ = _changes(dict.__ior__)
    clear = _changes(dict.clear)
    pop = _changes(dict.pop)
    popitem = _changes(dict.popitem)
    setdefault = _changes(dict.setdefault)
    update = _changes(dict.update)
    del _changes


class CanvasDocument:
    COALESCE_MS = 600

    def __init__(self, app: "App") -> None:
        self.app = app
        self.session = app.session
        self.scene = CanvasScene(None)
        self.items = ItemTable()
        self.nodes: dict[str, dict[str, Any]] = {}
        self.node_uis: dict[str, NodeTypeUI] = {}
        # canvas.item_hooks contributions: hook(item, node) after every item is (re)built
        self.rendering_final = 0  # > 0 while render_items(final=True) runs (see there)
        # () -> QColorSpace | None: the colour space the board's pixels are in, tagged on rendered
        # images (exports) when it isn't plain sRGB. Set by colour management (the ocio plugin).
        self.output_color_space: Any = None
        self.item_hooks: list[Callable[[Any, dict[str, Any]], None]] = []
        self._signatures: dict[str, tuple[Any, ...]] = {}
        # Counts everything that can change what overlays show of the items: a refresh, an item moved
        # or repainted, groups opened. With the selection's revision it keys ``cached``.
        self.epoch = 0
        # Counts the changes that can move the board's extent (an item moved or resized, a refresh):
        # views measure the board again when it differs from the count they measured at.
        self.geometry_serial = 0
        self._cache: dict[Any, Any] = {}
        self._cache_key: tuple[int, int] | None = None
        self._scene_cache: dict[Any, Any] = {}  # see cached_scene
        self._scene_cache_key = -1
        # Scene revisions the items were last synced at (None: never): a refresh after
        # attribute edits only looks at the nodes changed since (SceneGraph.node_revisions).
        self._synced_revision: int | None = None
        self._synced_structure = -1
        self._written: dict[str, int] = {}  # nodes commit_dirty wrote since: name -> revision
        self.syncing = False
        self._syncing_selection = False
        self._dirty: set[str] = set()
        self._guard_depth = 0
        self._batch_depth = 0
        self._pending_refresh = False
        self._force_full = False
        self._interaction = False
        self.interaction_listeners: list[Any] = []  # fn("begin" | "end" | "cancel")
        # Who will act on the drop when the drag in progress ends (e.g. "swap"): the other
        # drop-onto behaviours (into a card, onto a backdrop) stand aside. None between drags.
        self.drop_claim: str | None = None
        self._landing = False
        self.lift: Lift | None = None  # the selection being dragged as one picture
        self._vetoed = False
        self._coalesce_label: str | None = None
        self._coalesce_command: str | None = None
        self._coalesce_timer = QTimer()
        self._coalesce_timer.setSingleShot(True)
        self._coalesce_timer.timeout.connect(self.end_coalesced)
        self._refresh_timer = QTimer()
        self._refresh_timer.setSingleShot(True)
        self._refresh_timer.timeout.connect(self._flush_refresh)
        self._flush_handlers: list[Callable[[], None]] = []
        # Callables veto(node_name) -> True when the gizmo and drags must not move that node (the
        # Node Editor: its position is driven by a connection).
        self._transform_vetoes: list[Callable[[str], bool]] = []
        self._interaction_handlers: list[Callable[[str, list[str]], None]] = []
        self._disposables = [
            self.session.add_geometry_provider(self._geometry),
            self.session.selection.subscribe(lambda _names: self._on_selection_model_changed()),
            self.session.events.on("document.changed", lambda _e: self.refresh()),
            self.session.events.on("document.replaced", lambda _e: self._on_replaced()),
            self.session.commands.on_before(self._before_command),
        ]
        self.scene.selectionChanged.connect(self._on_scene_selection_changed)
        # The safety net of ``epoch``: any item that changed shape or place repaints.
        self.scene.content_changed.connect(self.touch)

    def touch(self, *_args: Any) -> None:
        """Items, their geometry or their state may have changed: values from ``cached`` are computed again."""
        self.epoch += 1

    def cached(self, key: Any, compute: Callable[[], Any]) -> Any:
        """``compute()``, remembered until the items, their geometry or the selection change.

        Overlays are painted on every frame of a pan or zoom; what they derive from the selection
        (its items, its bounds, its outline) costs time per selected item, so with thousands selected
        it is computed once per change, not once per frame. Do not modify the returned value.
        """
        valid = (self.epoch, self.session.selection.revision)
        if valid != self._cache_key:
            self._cache_key = valid
            self._cache = {}
        try:
            return self._cache[key]
        except KeyError:
            value = self._cache[key] = compute()
            return value

    def cached_scene(self, key: Any, compute: Callable[[], Any]) -> Any:
        """``compute()``, remembered until the document changes.

        For what follows from the nodes alone (their types, attributes and hierarchy), not from the
        items, where they are on the canvas right now or the selection: unlike ``cached`` it stays valid
        while items are dragged or an animated image plays. Do not modify the returned value.
        """
        revision = self.session.scene.revision
        if revision != self._scene_cache_key:
            self._scene_cache_key = revision
            self._scene_cache = {}
        try:
            return self._scene_cache[key]
        except KeyError:
            value = self._scene_cache[key] = compute()
            return value

    def shutdown(self) -> None:
        self._coalesce_timer.stop()
        self._refresh_timer.stop()
        for disposable in self._disposables:
            disposable.dispose()
        for item in self.items.values():
            stop = getattr(item, "stop_movie", None)
            if callable(stop):
                stop()

    # ---- Node type UIs --------------------------------------------------------------------

    def register_node_ui(self, ui: NodeTypeUI) -> Disposable:
        if ui.type_name in self.node_uis:
            raise ValueError(f"UI for node type '{ui.type_name}' is already registered")
        self.node_uis[ui.type_name] = ui
        self.request_full_refresh()

        def remove() -> None:
            if self.node_uis.get(ui.type_name) is ui:
                del self.node_uis[ui.type_name]
                self.request_full_refresh()

        return Disposable(remove)

    def node_ui(self, type_name: str) -> NodeTypeUI | None:
        return self.node_uis.get(type_name)

    def friendly_type(self, type_name: str) -> str:
        ui = self.node_uis.get(type_name)
        if ui is not None and ui.label:
            return ui.label
        return self.session.types.label(type_name) if type_name in self.session.types else type_name

    def add_transform_veto(self, veto: Callable[[str], bool]) -> Disposable:
        """``veto(name)`` -> True keeps that node out of ``transform_targets`` (call ``touch`` when
        its answer changes)."""
        self._transform_vetoes.append(veto)
        self.touch()

        def remove() -> None:
            if veto in self._transform_vetoes:
                self._transform_vetoes.remove(veto)
                self.touch()

        return Disposable(remove)

    def add_flush_handler(self, handler: Callable[[], None]) -> Disposable:
        """Called before any command runs (e.g. commit a text edit in progress)."""
        self._flush_handlers.append(handler)
        return Disposable(lambda: handler in self._flush_handlers and self._flush_handlers.remove(handler))

    def add_interaction_handler(self, handler: Callable[[str, list[str]], None]) -> Disposable:
        """``handler(label, names)``: a canvas edit (drag, nudge, resize) was committed to the
        document, inside its still-open undo step. ``names`` are the nodes it changed (e.g. backdrops
        settle what a move dropped on them, so the move and the membership change undo together).
        A handler that acts on where a move was dropped should stand aside when ``drop_claim`` is
        set by someone else."""
        self._interaction_handlers.append(handler)
        return Disposable(lambda: handler in self._interaction_handlers and self._interaction_handlers.remove(handler))

    def _commit_interaction(self, label: str) -> None:
        committed = self.commit_dirty()
        if committed and label != "Cancelled":
            for handler in list(self._interaction_handlers):
                handler(label, committed)

    # ---- Refresh ---------------------------------------------------------------------------

    @contextmanager
    def event_guard(self) -> Iterator[None]:
        """Defer refreshes while Qt is delivering an event to items that might be replaced."""
        self._guard_depth += 1
        try:
            yield
        finally:
            self._guard_depth -= 1
            if self._guard_depth == 0 and self._batch_depth == 0 and self._pending_refresh:
                self._pending_refresh = False
                self.refresh()

    @contextmanager
    def batch(self) -> Iterator[None]:
        """Run several commands with a single refresh at the end."""
        self._batch_depth += 1
        try:
            yield
        finally:
            self._batch_depth -= 1
            if self._batch_depth == 0 and self._guard_depth == 0 and self._pending_refresh:
                self._pending_refresh = False
                self.refresh()

    def request_full_refresh(self) -> None:
        self._force_full = True
        self.refresh()

    def _on_replaced(self) -> None:
        self.drop_lift()
        self._dirty.clear()
        self._interaction = False
        self._coalesce_label = None
        self._coalesce_timer.stop()
        self._refresh_timer.stop()
        self.refresh()

    @property
    def refresh_pending(self) -> bool:
        return self._pending_refresh or self._refresh_timer.isActive()

    def _flush_refresh(self) -> None:
        if self._guard_depth > 0 or self._batch_depth > 0:
            self._pending_refresh = True
            return
        self._refresh_timer.stop()
        self._do_refresh(force=self._force_full)
        self._force_full = False
        if self._pending_refresh:
            self._pending_refresh = False
            self.refresh()

    def refresh(self, force: bool = False) -> None:
        """Sync the canvas with the document. Deferred while Qt is delivering an
        event to canvas items unless ``force`` (the caller holds no item references)."""
        if not force and (self._guard_depth > 0 or self._batch_depth > 0):
            self._pending_refresh = True
            return
        if force:
            self._force_full = True
            self._refresh_timer.stop()
            self._pending_refresh = False
            self._do_refresh(force=True)
            return
        if self._refresh_timer.isActive():
            return
        self._refresh_timer.start(0)

    def _do_refresh(self, force: bool = False) -> None:
        self.land_lift()  # items may be made anew
        scene = self.session.scene
        incremental = (not force and not self._force_full and self.items and self._synced_revision is not None
                       and scene.structure_revision == self._synced_structure)
        with perf.span("canvas.snapshot"):
            if incremental:
                since = self._synced_revision
                written = self._written  # by commit_dirty, with their items showing it already
                touched = [name for name, revision in scene.node_revisions.items()
                           if revision > since and written.get(name) != revision]
                for name in touched:
                    node = scene.nodes.get(name)
                    if node is not None:
                        self.nodes[name] = node.to_dict()
            else:
                snapshot = scene.to_dict()["nodes"]
                self.nodes = {node["name"]: node for node in snapshot}
        self.syncing = True
        try:
            with perf.span("canvas.update_items"):
                if incremental:
                    self._update_nodes(touched)
                else:
                    self._update_canvas(snapshot)
        finally:
            self.syncing = False
        self._synced_revision = scene.revision
        self._synced_structure = scene.structure_revision
        self._written = {}
        self._dirty.clear()
        self.epoch += 1
        self.geometry_serial += 1
        self._apply_selection_to_items()
        self.app.on_canvas_refreshed()

    @staticmethod
    def _signature(node: dict[str, Any]) -> tuple[Any, ...]:
        return node["type"], node.get("parent"), node.get("attrs"), node.get("dynamic")

    def _update_canvas(self, nodes: list[dict[str, Any]]) -> None:
        """Update items whose node moved (or changed opacity, visibility, lock), recreate
        those whose data changed otherwise; rebuild everything when most things changed
        (opening a file, new scene) or a node type's UI changed."""
        signatures = {node["name"]: self._signature(node) for node in nodes}
        changed = [n["name"] for n in nodes if self._signatures.get(n["name"]) != signatures[n["name"]]]
        removed = [name for name in self.items if name not in signatures]
        placed = [name for name in changed if self._placement_only(name, signatures[name])]
        recreate = set(changed).difference(placed)
        if self._force_full or not self.items or len(recreate) + len(removed) > max(8, len(nodes) * 0.6):
            self._force_full = False
            with perf.span("canvas.rebuild_all"):
                self._rebuild(nodes)
        else:
            self._place(placed)
            if recreate or removed:
                with perf.span("canvas.patch"):
                    self._patch(nodes, recreate, removed)
            else:
                self._finish(nodes, fresh=set())
        self._signatures = signatures

    def _update_nodes(self, names: list[str]) -> None:
        """Like _update_canvas after attribute edits only (no node added, removed, renamed,
        reparented or reordered): just ``names`` can have changed."""
        signatures = {name: self._signature(self.nodes[name]) for name in names if name in self.nodes}
        changed = [name for name, signature in signatures.items() if self._signatures.get(name) != signature]
        placed = [name for name in changed if self._placement_only(name, signatures[name])]
        recreate = set(changed).difference(placed)
        self._place(placed)
        nodes = list(self.nodes.values())  # parents first, as the scene lists them
        if recreate:
            with perf.span("canvas.patch"):
                self._patch(nodes, recreate, [])
        else:
            self._finish(nodes, fresh=set())
        self._signatures.update(signatures)

    def _placement_only(self, name: str, signature: tuple[Any, ...]) -> bool:
        """Whether the node's item can stay: only PLACEMENT_ATTRS (and its type's live_attrs) changed."""
        old = self._signatures.get(name)
        if old is None or name not in self.items or old[0] != signature[0] or old[1] != signature[1] \
                or old[3] != signature[3]:
            return False
        node_ui = self.node_uis.get(signature[0])
        allowed = PLACEMENT_ATTRS | node_ui.live_attrs if node_ui is not None else PLACEMENT_ATTRS
        before, after = old[2] or {}, signature[2] or {}
        return all(key in allowed for key in before.keys() | after.keys()
                   if before.get(key, _MISSING) != after.get(key, _MISSING))

    def _place(self, names: list[str]) -> None:
        if not names:
            return
        with perf.span("canvas.place"):
            for name in names:
                item = self.items[name]
                attrs = self.nodes[name].get("attrs", {})
                self.apply_node_transform(item, attrs)
                item.setOpacity(float(attrs.get("opacity", 1.0)))
                update_live = getattr(item, "update_live_attrs", None)
                if update_live is not None:
                    update_live(attrs)
                # Visibility and lock are inherited from parents: _finish sets them.

    def _rebuild(self, nodes: list[dict[str, Any]]) -> None:
        self._stop_movies(self.items.values())
        for item in list(self.items.values()):
            if item.scene() is not None and item.parentItem() is None:
                self.scene.removeItem(item)
        self.items.clear()
        for node in nodes:
            item = self._create_item(node)
            if item is None:
                continue
            self.items[node["name"]] = item
            parent_item = self.items.get(node.get("parent") or "")
            if parent_item is not None:
                item.setParentItem(parent_item)
            else:
                self.scene.addItem(item)
        self._finish(nodes, fresh=None)
        self.app.on_canvas_rebuilt()

    def _patch(self, nodes: list[dict[str, Any]], changed: set[str], removed: list[str]) -> None:
        self._stop_movies(self.items[name] for name in list(changed) + removed if name in self.items)
        stale: list[Any] = []
        for node in nodes:  # parents come before children
            name = node["name"]
            if name in changed:
                old = self.items.pop(name, None)
                item = self._create_item(node)
                if old is not None:
                    for child in old.childItems():
                        if isinstance(child, NodeItemMixin):
                            child.setParentItem(item if item is not None else None)
                    stale.append(old)
                if item is None:
                    continue
                self.items[name] = item
            item = self.items.get(name)
            if item is None:
                continue
            parent_item = self.items.get(node.get("parent") or "")
            if item.parentItem() is not parent_item:
                item.setParentItem(parent_item)
            if item.scene() is None:
                self.scene.addItem(item)
        for name in removed:
            stale.append(self.items.pop(name, None))
        # Only where the stale items were changed: the views' tile caches keep the rest.
        self.scene.remove_items([item for item in stale if item is not None and item.scene() is not None])
        self._finish(nodes, fresh=changed)

    @staticmethod
    def _stop_movies(items: Any) -> None:
        for item in items:
            stop = getattr(item, "stop_movie", None)
            if callable(stop):
                stop()

    def _finish(self, nodes: list[dict[str, Any]], fresh: set[str] | None) -> None:
        """Inherited lock state, visibility and stacking order (one pass)."""
        order: dict[str, int] = {}
        for index, name in enumerate(self.session.scene.roots):
            order[name] = index
        for node in nodes:
            for index, child in enumerate(node.get("children", [])):
                order[child] = index

        # Memoized and iterative: deep nesting must stay linear and can't hit the recursion limit.
        locked: dict[str, bool] = {}
        visible: dict[str, bool] = {}

        def inherit(name: str) -> None:
            chain = []
            current = name
            while current and current not in locked:
                node = self.nodes.get(current)
                if node is None:
                    break
                chain.append((current, node))
                current = node.get("parent")
            parent_locked = locked.get(current, False) if current else False
            parent_visible = visible.get(current, True) if current else True
            for chain_name, node in reversed(chain):
                parent_locked = locked[chain_name] = bool(node["attrs"].get("locked", 0)) or parent_locked
                parent_visible = visible[chain_name] = bool(node["attrs"].get("visibility", 1)) and parent_visible

        flipped: list[QRectF] = []  # items shown or hidden: Qt doesn't always report a hidden item's area
        for name, item in self.items.items():
            if name not in locked:
                inherit(name)
            effective = locked.get(name, False)
            if fresh is None or name in fresh or item.locked != effective:
                item.set_locked(effective)
            expected_visible = visible.get(name, True)
            rule = getattr(item, "visible_rule", None)  # e.g. pinned to a frame of an animated parent
            if expected_visible and rule is not None:
                expected_visible = bool(rule())
            if fresh is None or name in fresh or item.isVisible() != expected_visible:
                if fresh is not None and name not in fresh and item.isVisible() != expected_visible:
                    # A visibility rule flipped (a collapsed backdrop or branch): the node itself didn't
                    # change, so nothing else drops the tiles it covers.
                    flipped.append(item.mapRectToScene(item.boundingRect() | item.childrenBoundingRect()))
                item.setVisible(expected_visible)
            ghost_rule = getattr(item, "ghost_rule", None)  # e.g. the sub-canvas being worked in
            ghosted = bool(ghost_rule()) if ghost_rule is not None else False
            if item.ghosted != ghosted:
                item.ghosted = ghosted
                if ghosted and item.isSelected():
                    item.setSelected(False)
                flipped.append(item.mapRectToScene(item.boundingRect()))
                item.update()
            z = float(order.get(name, 0))
            if item.zValue() != z:
                item.setZValue(z)
        if flipped:
            self.scene.content_changed.emit(flipped)
        self.update_child_input()
        for name, item in self.items.items():
            node = self.nodes.get(name)
            ui = self.node_uis.get(item.node_type)
            if ui is not None and ui.post_sync is not None and node is not None:
                ui.post_sync(item, node)

    def update_child_input(self) -> None:
        """Items inside a closed compound (a group, a pen drawing) take no clicks of
        their own, so Qt picks, selects and drags the compound. Call it again when
        a compound is opened for editing or closed. Ghosted items take none either."""
        self.epoch += 1
        for item in self.items.values():
            blocked = item.ghosted
            parent = item.parentItem()
            while parent is not None:
                if (isinstance(parent, NodeItemMixin) and parent.captures_children
                        and not getattr(parent, "editing", False)):
                    blocked = True
                    break
                parent = parent.parentItem()
            if blocked:
                item.setFlag(QGraphicsItem.ItemIsSelectable, False)
                item.setFlag(QGraphicsItem.ItemIsMovable, False)
                item.setAcceptedMouseButtons(Qt.NoButton)
                item._input_blocked = True
            elif getattr(item, "_input_blocked", False):
                item._input_blocked = False
                item.setAcceptedMouseButtons(Qt.AllButtons)
                item.set_locked(item.locked)  # restores selectable / movable

    def _create_item(self, node: dict[str, Any]) -> Any:
        node_type = node["type"]
        attrs = node.get("attrs", {})
        types = self.session.types
        ui = self.node_uis.get(node_type)
        item = None
        if ui is not None and ui.factory is not None:
            item = ui.factory(self, node)
        elif node_type in types and not types.is_canvas(node_type):
            return None
        elif "translate" in attrs or node_type not in types:
            if node.get("children"):
                item = ContainerItem(node["name"], node_type)
            else:
                item = PlaceholderItem(node["name"], node_type)
        if item is None:
            return None
        item.set_listener(self.on_item_geometry_changed)
        self.apply_node_transform(item, attrs)
        item.setOpacity(float(attrs.get("opacity", 1.0)))
        item.setVisible(bool(attrs.get("visibility", 1)))
        for hook in self.item_hooks:
            try:
                hook(item, node)
            except Exception:  # noqa: BLE001  (one plugin's hook must not break the canvas)
                logger.exception("canvas.item_hooks contribution failed for '%s'", node["name"])
        return item

    def _on_item_hooks_changed(self) -> None:
        self.item_hooks = list(self.session.extensions.contributions("canvas.item_hooks"))
        self.request_full_refresh()  # items are rebuilt, so every hook sees every item

    @staticmethod
    def apply_node_transform(item: NodeItemMixin, attrs: dict[str, Any]) -> None:
        def pair(value: Any, default: tuple[float, float]) -> tuple[float, float]:
            try:
                return float(value[0]), float(value[1])
            except (TypeError, ValueError, IndexError):
                return default

        x, y = pair(attrs.get("translate"), (0.0, 0.0))
        sx, sy = pair(attrs.get("scale"), (1.0, 1.0))
        pivot = pair(attrs.get("pivot"), (0.0, 0.0))
        item.apply_transform_values(x, y, sx, sy, float(attrs.get("rotate", 0.0) or 0.0), pivot=pivot)

    # ---- Selection ------------------------------------------------------------------------

    def _on_selection_model_changed(self) -> None:
        self.epoch += 1
        self._apply_selection_to_items()
        self.app.on_selection_changed()

    def _apply_selection_to_items(self) -> None:
        wanted = self.session.selection.name_set
        self._syncing_selection = True
        changed = False
        try:
            # Inside the guard: closing a group deselects its members in Qt.
            self._open_compounds_for(wanted)
            stale = [item for name, item in self.items.items()
                     if item.is_content and item.isSelected() != (name in wanted)]
            if stale:
                changed = True
                with self.scene.unchanged_pixels():  # selecting repaints no item (see there)
                    for item in stale:
                        item.setSelected(item.node_name in wanted)
        finally:
            self._syncing_selection = False
        if changed:
            self.app.update_views()

    def _open_compounds_for(self, wanted: set[str]) -> None:
        """Groups (items with ``opens_for_selection``) are open exactly while something
        inside them is selected; their members then take clicks of their own."""
        inside: set[str] = set()
        for name in wanted:
            parent = self.nodes.get(name, {}).get("parent")
            while parent and parent not in inside:
                inside.add(parent)
                parent = self.nodes.get(parent, {}).get("parent")
        changed = False
        for name, item in self.items.items():
            if getattr(item, "opens_for_selection", False):
                should = name in inside
                if bool(getattr(item, "editing", False)) != should:
                    item.set_editing(should)
                    changed = True
        if changed:
            self.update_child_input()

    def open_compounds(self) -> list[Any]:
        """Groups currently open (something inside them is selected)."""
        return list(self.cached("open_compounds", lambda: [
            item for item in self.items.values()
            if getattr(item, "opens_for_selection", False) and getattr(item, "editing", False)]))

    def _on_scene_selection_changed(self) -> None:
        if self.syncing or self._syncing_selection:
            return
        try:
            selected = {item.node_name for item in self.scene.selectedItems() if isinstance(item, NodeItemMixin)}
        except RuntimeError:  # the scene is being destroyed
            return
        names = [name for name in self.nodes if name in selected]
        if names != self.session.selection.names:
            self.session.run("select", names)

    def select_items(self, items: Any) -> None:
        """Select exactly these canvas items (rubber band, clicks)."""
        wanted = {item.node_name for item in items}
        names = [name for name in self.nodes if name in wanted]
        if names != self.session.selection.names:
            self.session.run("select", names)

    def selected_names(self) -> list[str]:
        return self.session.selection.names

    def top_selected_names(self) -> list[str]:
        """Selected names without any selected ancestor, front-most first."""
        self.flush_pending(handlers=False)
        selected = set(self.session.selection.names)
        result = []
        for name in reversed(self.ordered_names()):
            if name not in selected:
                continue
            parent = self.nodes.get(name, {}).get("parent")
            covered = False
            while parent:
                if parent in selected:
                    covered = True
                    break
                parent = self.nodes.get(parent, {}).get("parent")
            if not covered:
                result.append(name)
        return result

    def ordered_names(self) -> list[str]:
        """Every node name in draw order (back to front, parents before children)."""
        self.flush_pending(handlers=False)
        return list(self.nodes)

    # ---- Item queries -------------------------------------------------------------------------

    def item(self, name: str) -> Any:
        return self.items.get(name)

    def items_of(self, cls: type) -> tuple[Any, ...]:
        """Every item that is an instance of ``cls`` (shown or not), without looking at the others:
        use it for whatever runs per mouse move or per frame."""
        return self.items.of(cls)

    def content_items(self) -> list[Any]:
        return [item for item in self.items.values() if item.is_content]

    def visible_content_items(self) -> list[Any]:
        return [item for item in self.content_items() if item.isVisible() and not item.ghosted]

    def refresh_visibility(self) -> None:
        """Apply the items' visibility and ghost rules again after something they read changed
        outside the document (the sub-canvas being worked in)."""
        if not self.items or self._guard_depth > 0 or self._batch_depth > 0:
            self.refresh()
            return
        self._refresh_timer.stop()
        self._do_refresh()

    def selected_canvas_items(self) -> list[Any]:
        return [item for item in self.scene.selectedItems() if isinstance(item, NodeItemMixin)]

    def scene_is_empty(self) -> bool:
        return not any(item.is_content for item in self.items.values())

    def transform_targets(self) -> list[Any]:
        """Selected items the gizmo and transform commands may move/scale/rotate."""
        targets, dynamic = self.cached("transform_targets", self._transform_targets)
        if dynamic:  # e.g. a text note being edited: that state changes without the item changing
            return [item for item in targets if not item.blocks_transform]
        return list(targets)

    def _transform_targets(self) -> tuple[list[Any], bool]:
        names = self.session.selection.name_set
        static = NodeItemMixin.blocks_transform
        targets = []
        dynamic = False
        for name in names:
            item = self.items.get(name)
            if item is None or not item.is_content or item.locked or not item.isVisible():
                continue
            if self._transform_vetoes and any(veto(name) for veto in self._transform_vetoes):
                continue
            ancestor = item.parentItem()
            covered = False
            while ancestor is not None:
                if isinstance(ancestor, NodeItemMixin) and ancestor.is_content and ancestor.node_name in names:
                    covered = True
                    break
                ancestor = ancestor.parentItem()
            if not covered:
                targets.append(item)
                dynamic = dynamic or type(item).blocks_transform is not static
        targets.sort(key=lambda it: it.node_name)
        return targets, dynamic

    def outline_items(self) -> list[Any]:
        """The selected items that are shown (what gets a selection outline)."""
        return list(self.cached("outline_items", self._outline_items))

    def _outline_items(self) -> list[Any]:
        items = []
        for name in self.session.selection.names:
            item = self.items.get(name)
            if item is not None and item.is_content and item.isVisible():
                items.append(item)
        return items

    def is_outlined(self, item: Any) -> bool:
        """Whether ``item`` is one of ``outline_items()``."""
        return item in self.cached("outline_set", lambda: set(self._outline_items()))

    def selection_bounds(self) -> QRectF:
        """Scene rect around ``outline_items()`` (null when nothing is selected)."""
        return QRectF(self.cached("selection_bounds", lambda: self.scene_bounds(self._outline_items())))

    @staticmethod
    def scene_bounds(items: list[Any]) -> QRectF:
        rect = QRectF()
        listed = set(items)
        for item in items:
            # A listed ancestor's content rect already covers this item (and measuring every
            # level of a deep group tree separately is quadratic).
            parent = item.parentItem()
            while parent is not None and parent not in listed:
                parent = parent.parentItem()
            if parent is not None:
                continue
            rect = rect.united(item.scene_content_rect() if item.is_content else item.sceneBoundingRect())
        return rect

    @staticmethod
    def translate_items(items: list[Any], dx: float, dy: float) -> None:
        shift = QTransform.fromTranslate(dx, dy)
        for item in items:
            if item.is_content:
                item.set_scene_transform(item.sceneTransform() * shift)

    def effectively_locked(self, name: str | None) -> bool:
        while name:
            node = self.nodes.get(name)
            if node is None:
                return False
            if bool(node.get("attrs", {}).get("locked", 0)):
                return True
            name = node.get("parent")
        return False

    def _geometry(self, name: str) -> list[float] | None:
        item = self.items.get(name)
        if item is None or not item.is_content:
            return None
        rect = item.content_rect()
        return [rect.x(), rect.y(), rect.width(), rect.height()]

    # ---- Edits made on the canvas -------------------------------------------------------------

    def on_item_geometry_changed(self, item: Any) -> None:
        self.epoch += 1
        self.geometry_serial += 1
        if self.syncing:
            return
        self._dirty.add(item.node_name)
        if not self._landing:  # what listens to single items hears of the refresh that follows
            self.app.on_item_geometry_changed(item)

    def can_lift(self, count: int) -> bool:
        """Whether dragging ``count`` items is worth lifting them (a greyscale view draws its own picture)."""
        return count >= LIFT_MIN and not any(view.display.grayscale and view.isVisible()
                                             for view in self.app.views.values())

    def lift_items(self, items: list[Any]) -> None:
        """Drag ``items`` (none inside another) as one picture, until ``land_lift``."""
        self.drop_lift()
        moving = set(items)
        followers = [item for item in self.items.values() if item not in moving and item.carried_by(moving)]
        self.lift = Lift(items, followers)
        self._repaint_all()

    def lift_offset(self, name: str) -> QPointF:
        """How far the item is drawn from where it is: not zero only while a big selection is dragged."""
        if self.lift is not None and self.items.get(name) in self.lift.items:
            return QPointF(self.lift.offset)
        return QPointF()

    def move_lift(self, dx: float, dy: float) -> None:
        if self.lift is not None:
            self.lift.offset = QPointF(dx, dy)
            self.app.update_views()

    def land_lift(self) -> None:
        """Move the lifted items to where they are drawn. Called before anything commits or replaces them."""
        lift = self.drop_lift(repaint=False)
        if lift is None:
            return
        self._landing = True
        try:
            with self.scene.unchanged_pixels():  # one report for all of them, below
                lift.place()
        finally:
            self._landing = False
        self._repaint_all()

    def drop_lift(self, repaint: bool = True) -> Lift | None:
        """Forget the drag: the items are drawn where they were lifted."""
        lift, self.lift = self.lift, None
        if lift is not None:
            lift.release()
            if repaint:
                self._repaint_all()
        return lift

    def _repaint_all(self) -> None:
        self.scene.content_changed.emit([self.scene.extent_rect()])
        self.app.update_views()

    def mark_dirty(self, item: Any) -> None:
        self.epoch += 1
        self._dirty.add(item.node_name)

    def commit_dirty(self) -> list[str]:
        """Write the edited items' values to the document; returns the nodes that changed."""
        self.land_lift()
        dirty, self._dirty = self._dirty, set()
        if not dirty:
            return []
        scene = self.session.scene
        changes: dict[str, dict[str, Any]] = {}
        for name in sorted(dirty):
            item = self.items.get(name)
            if item is None or not scene.has(name):
                continue
            stored = scene.get_node(name).attrs
            updates = {k: v for k, v in item.commit_values().items() if differs(stored.get(k), v, 1e-9)}
            if updates:
                changes[name] = updates
        committed = list(changes)
        with self.batch():
            if len(changes) == 1:
                self.session.run("set_attrs", committed[0], changes[committed[0]])
            elif changes:
                # One command for all of them: a command per node runs every before/after/tidy hook
                # per node (seconds when a few thousand items were dragged).
                self.session.run("set_attrs_many", changes)
            # The items already show the new values: don't rebuild them.
            for name in committed:
                node = scene.get_node(name).to_dict()
                self.nodes[name] = node
                self._signatures[name] = self._signature(node)
                self._written[name] = scene.node_revisions.get(name, -1)
        return committed

    def begin_interaction(self) -> None:
        """Start a canvas edit (drag): everything until end_interaction is one undo step."""
        self.end_coalesced()
        if not self._interaction:
            self.session.undo.begin("Edit")
            self._interaction = True
            self._vetoed = False
            self.drop_claim = None
            self._tell_interaction("begin")

    def veto_interaction(self) -> None:
        """The edit in progress may not happen (someone else holds the item on a shared board):
        when it ends it is cancelled instead, and the items go back where they were."""
        if self._interaction:
            self._vetoed = True

    @property
    def vetoed(self) -> bool:
        return self._interaction and self._vetoed

    def end_interaction(self, label: str = "Edit") -> None:
        if not self._interaction:
            self.commit_dirty()
            return
        if self._vetoed:
            self.cancel_interaction()
            self.refresh(force=True)  # Qt moved the items itself: put them back where the model has them
            return
        try:
            self._commit_interaction(label)
        finally:
            self._interaction = False
            self.drop_claim = None
            self.session.undo.end(label)
            self._tell_interaction("end")
        self.refresh()

    def cancel_interaction(self) -> None:
        """Abort a canvas edit: the document goes back to how it was when it began (no undo step)."""
        if not self._interaction:
            return
        self._interaction = False
        self.drop_claim = None
        self.drop_lift()
        self._dirty.clear()
        self.session.undo.cancel()
        self._tell_interaction("cancel")
        self.refresh()

    def _tell_interaction(self, event: str) -> None:
        """Let listeners (a shared board's soft locks) know a drag began, ended or was cancelled."""
        for listener in list(self.interaction_listeners):
            listener(event)

    @property
    def interacting(self) -> bool:
        return self._interaction or self._coalesce_label is not None

    def begin_coalesced(self, label: str, command: str | None = None) -> None:
        """Merge rapid repeated edits (nudging, wheel scaling) into one undo step."""
        if self._coalesce_label not in (None, label):
            self.end_coalesced()
        if self._coalesce_label is None:
            self.session.undo.begin(label)
            self._coalesce_label = label
            self._coalesce_command = command
        self._coalesce_timer.start(self.COALESCE_MS)

    def run_coalesced(self, label: str, command: str, *args: Any, **kwargs: Any) -> Any:
        """Begin a coalesced undo chunk and dispatch the command."""
        self.begin_coalesced(label, command)
        return self.app.run_command(command, *args, **kwargs)

    def end_coalesced(self) -> None:
        if self._coalesce_label is None:
            return
        label, self._coalesce_label = self._coalesce_label, None
        self._coalesce_command = None
        self._coalesce_timer.stop()
        try:
            self._commit_interaction(label)
        finally:
            self.session.undo.end(label)
        self.refresh()

    def flush_pending(self, handlers: bool = True) -> None:
        """Apply pending canvas edits and refreshes; *handlers* also commits plugin edits in
        progress and closes a coalesced undo step (without it, rapid nudges stay one step)."""
        if handlers:
            for handler in list(self._flush_handlers):
                handler()
            self.end_coalesced()
        self.commit_dirty()
        if self._refresh_timer.isActive() or self._pending_refresh or self._force_full:
            self._refresh_timer.stop()
            self._pending_refresh = False
            self._do_refresh(force=self._force_full)
            self._force_full = False

    def _before_command(self, command: Any) -> None:
        if not command.echo and not command.undoable:
            return  # queries
        if command.name == "select":
            return
        if self._interaction and command.name in ("undo", "redo"):
            # Close the drag's undo chunk first: undo replaces the document and an
            # open chunk would stay open forever, so no later edit could be undone.
            self.end_interaction()
        for handler in list(self._flush_handlers):
            handler()
        if self._coalesce_label is not None and command.name != self._coalesce_command:
            self.end_coalesced()
        if not self._interaction:
            self.commit_dirty()

    # ---- Rendering ---------------------------------------------------------------------------

    def render_items(self, items: list[Any], opaque: bool = False, max_side: int = 16384,
                     final: bool = True) -> QImage | None:
        """Render ``items`` (with their children) to an image at 1:1 scene scale.

        ``final`` (export, copy as image): paint filters wait for their real
        result. Previews (thumbnails) pass False and get whatever is ready, so
        a slow effect on a huge image never blocks them. Paint filters read it
        as ``canvas.rendering_final``.
        """
        bounds = self.scene_bounds(items)
        if bounds.isNull() or bounds.width() < 1 or bounds.height() < 1:
            return None
        scale = min(1.0, max_side / max(bounds.width(), bounds.height()))
        image = QImage(max(1, math.ceil(bounds.width() * scale)), max(1, math.ceil(bounds.height() * scale)),
                       QImage.Format_ARGB32_Premultiplied)
        image.fill(QColor(*self.app.background_spec().color) if opaque else QColor(0, 0, 0, 0))
        with self.isolated_render(items, final=final):
            painter = QPainter(image)
            painter.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform | QPainter.TextAntialiasing)
            self.scene.render(painter, QRectF(0, 0, image.width(), image.height()), bounds)
            painter.end()
        return self.tag_output(image)

    def tag_output(self, image: QImage) -> QImage:
        """``image`` (a render of the board) tagged with the colour space its pixels are in
        (``output_color_space``), so files written from it carry that ICC profile."""
        hook = self.output_color_space
        try:
            space = hook() if hook is not None else None
        except Exception:  # noqa: BLE001  (a render never fails over its colour tag)
            space = None
        if space is not None and space.isValid():
            image.setColorSpace(space)
        return image

    @contextmanager
    def isolated_render(self, keep_items: list[Any] | None = None, hide: Any = (),
                        final: bool = True) -> Iterator[None]:
        """While inside, ``scene.render`` paints only ``keep_items`` (with their children;
        None: every item) minus the ``hide`` items. ``final``: see :meth:`render_items`."""
        hide_set = set(hide)
        keep: set[Any] | None = None
        ancestors: set[Any] = set()
        if keep_items is not None:
            keep = set()
            for item in keep_items:
                keep.add(item)
                stack = list(item.childItems())
                while stack:
                    child = stack.pop()
                    keep.add(child)
                    stack.extend(child.childItems())
            # Ancestors of kept items can't go transparent (opacity is inherited, the
            # kept child would vanish too): only stop them painting their own content.
            for item in keep_items:
                parent = item.parentItem()
                while parent is not None and parent not in keep:
                    ancestors.add(parent)
                    parent = parent.parentItem()
        hidden = []
        muted = []
        for item in self.items.values():
            if item in ancestors:
                if not item.flags() & QGraphicsItem.ItemHasNoContents:
                    muted.append(item)
                    item.setFlag(QGraphicsItem.ItemHasNoContents, True)
            elif ((item in hide_set or (keep is not None and item.is_content and item not in keep))
                  and item.isVisible() and item.opacity() > 0):
                hidden.append((item, item.opacity()))
                item.setOpacity(0.0)
        self.rendering_final += 1 if final else 0
        try:
            yield
        finally:
            self.rendering_final -= 1 if final else 0
            for item, opacity in hidden:
                item.setOpacity(opacity)
            for item in muted:
                item.setFlag(QGraphicsItem.ItemHasNoContents, False)


