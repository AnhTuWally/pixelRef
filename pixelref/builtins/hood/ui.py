"""The Node Editor (Qt half of the hood plugin): pop open the hood of the board.

A dockable view (Window ▸ Node Editor, Alt+N, or "Open under the hood" on selected items).
It shows the graph set (see ``graph.py``) as painted nodes; drag from a port to a port to connect,
drop on a node body to pick a plug, drop on empty space to create a node already wired, drop a node
on a wire to insert it. Keys: Alt+N graph selected · Shift+Alt+N add selected (both anywhere; G stays Group) ·
I / O / B inputs / outputs / both · F frame selection · A frame all · L layout · Q focus mode ·
1/2/3 display level · Tab create · Delete break wire / delete node · Backspace up a level ·
M minimap · Alt+W wire style.

Also here: the board side of driven attributes (driven items can't be dragged: a lock and a toast
say why), live updates while dragging on the board, the sequences' ``current_frame`` live plug and
the Time nodes' clock.
"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QCursor, QKeySequence, QPainter, QPen
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QGraphicsItem,
    QGraphicsScene,
    QGraphicsView,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from pixelref.plugin_api import Attr, CommandError, SceneError
from pixelref.plugin_api.contracts import AttrState, AttrStateProvider, PlugSpec

from . import plugs as P
from .evaluate import CONNECTION
from .graph import KEY, LARGE, GraphModel, GraphState
from .graph_items import (
    is_component,
    BG,
    GRID,
    HEADER_H,
    NODE_W,
    SELECTED,
    TEXT,
    DragWire,
    NodeItem,
    WireItem,
    port_color,
)
from .utility import UTILITY_NAMES

VIEW = "node_editor"
POSITION_KEYS = ("translate", "rotate", "scale", "pivot")
LIVE_MS = 33  # live updates while dragging on the board: at most this often


# ---- The shared controller ---------------------------------------------------------------------


class HoodUI:
    """One per app: the graph model (shared by every Node Editor view) and its persistence."""

    def __init__(self, ui: Any, hood: Any) -> None:
        self.ui = ui
        self.app = ui.app
        self.session = ui.session
        self.hood = hood
        self.model = GraphModel(self.session, hood)
        self.editors: list["NodeEditor"] = []
        self._save_timer = QTimer()
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(400)
        self._save_timer.timeout.connect(self.save_state)
        self._loading = False
        self.load_state()

    # ---- State ----------------------------------------------------------------------------

    def load_state(self) -> None:
        self.model.state = GraphState.from_dict(self.session.scene.get_plugin_data(KEY))

    def save_state(self) -> None:
        """Write the view state into the board (saved with it; never an undo step, never marks the
        board as changed)."""
        self.model.prune()
        data = self.model.state.to_dict()
        stored = self.session.scene.get_plugin_data(KEY)
        if not stored and data == GraphState().to_dict():
            return  # an untouched editor leaves boards that never used it alone
        if stored != data:
            self.session.scene.plugin_data[KEY] = data  # quietly: not an edit of the board
            self.session.scene.revision += 1

    def changed_state(self) -> None:
        self._save_timer.start()
        self.refresh()

    def refresh(self, values_only: bool = False) -> None:
        for editor in list(self.editors):
            editor.schedule(values_only)

    def on_replaced(self, event: Any) -> None:
        reason = (event.payload or {}).get("reason")
        if reason == "undo":
            self.save_state()  # undo restored an older copy of the view state: keep ours
        else:
            self.load_state()
        self.refresh()


# ---- The view -------------------------------------------------------------------------------


class GraphScene(QGraphicsScene):
    def drawBackground(self, painter: QPainter, rect: QRectF) -> None:  # noqa: N802
        painter.fillRect(rect, BG)
        view = self.views()[0] if self.views() else None
        scale = view.transform().m11() if view is not None else 1.0
        if scale < 0.3:
            return
        step = 24.0
        painter.setPen(QPen(GRID, 1.0 / max(scale, 0.01)))
        left = int(rect.left() // step) * step
        top = int(rect.top() // step) * step
        x = left
        lines = []
        while x < rect.right():
            lines.append((QPointF(x, rect.top()), QPointF(x, rect.bottom())))
            x += step
        y = top
        while y < rect.bottom():
            lines.append((QPointF(rect.left(), y), QPointF(rect.right(), y)))
            y += step
        for a, b in lines:
            painter.drawLine(a, b)


class GraphView(QGraphicsView):
    def __init__(self, editor: "NodeEditor") -> None:
        super().__init__(editor.gscene, editor)
        self.editor = editor
        self.setRenderHint(QPainter.Antialiasing, True)
        self.setViewportUpdateMode(QGraphicsView.MinimalViewportUpdate)
        self.setDragMode(QGraphicsView.RubberBandDrag)
        self.setTransformationAnchor(QGraphicsView.AnchorUnderMouse)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setMouseTracking(True)
        self._pan: QPointF | None = None
        self.setSceneRect(QRectF(-100000, -100000, 200000, 200000))

    # ---- Navigation -----------------------------------------------------------------------

    def wheelEvent(self, event: Any) -> None:  # noqa: N802
        factor = 1.0015 ** event.angleDelta().y()
        scale = self.transform().m11() * factor
        if 0.05 <= scale <= 3.0:
            self.scale(factor, factor)
        self.editor.update_overlay()

    def mousePressEvent(self, event: Any) -> None:  # noqa: N802
        if event.button() == Qt.MiddleButton or (event.button() == Qt.LeftButton
                                                 and event.modifiers() & Qt.AltModifier
                                                 and self.itemAt(event.position().toPoint()) is None):
            self._pan = event.position()
            self.setCursor(Qt.ClosedHandCursor)
            return
        if self.editor.press(event):
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: Any) -> None:  # noqa: N802
        if self._pan is not None:
            delta = event.position() - self._pan
            self._pan = event.position()
            self.horizontalScrollBar().setValue(int(self.horizontalScrollBar().value() - delta.x()))
            self.verticalScrollBar().setValue(int(self.verticalScrollBar().value() - delta.y()))
            self.editor.update_overlay()
            return
        if self.editor.move(event):
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: Any) -> None:  # noqa: N802
        if self._pan is not None:
            self._pan = None
            self.unsetCursor()
            return
        if self.editor.release(event):
            return
        super().mouseReleaseEvent(event)
        self.editor.after_release(event)

    def mouseDoubleClickEvent(self, event: Any) -> None:  # noqa: N802
        if self.editor.double_click(event):
            return
        super().mouseDoubleClickEvent(event)

    def contextMenuEvent(self, event: Any) -> None:  # noqa: N802
        self.editor.context_menu(event)

    def event(self, event: Any) -> bool:
        if event.type() == event.Type.ShortcutOverride and self.editor.owns_key(event):
            event.accept()
            return True
        if event.type() == event.Type.KeyPress and event.key() == Qt.Key_Tab:
            self.editor.keyPressEvent(event)
            return True
        return super().event(event)

    def keyPressEvent(self, event: Any) -> None:  # noqa: N802
        if not self.editor.key(event):
            super().keyPressEvent(event)

    def drawForeground(self, painter: QPainter, rect: QRectF) -> None:  # noqa: N802
        self.editor.paint_overlay(painter)


class NodeEditor(QWidget):
    """The Node Editor tile."""

    def __init__(self, controller: HoodUI) -> None:
        super().__init__()
        self.controller = controller
        self.ui = controller.ui
        self.app = controller.app
        self.session = controller.session
        self.hood = controller.hood
        self.model = controller.model
        self.wire_style = "bezier"
        self.focus_mode = False
        self.minimap = False
        self.items: dict[str, NodeItem] = {}
        self.wires: list[WireItem] = []
        self.wires_of: dict[str, list[WireItem]] = {}
        self.graph: Any = None
        self.drag: dict[str, Any] | None = None
        self.floating: QWidget | None = None
        self._syncing = False
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(0)
        self._timer.timeout.connect(self.rebuild)
        self._values_only = True

        self.gscene = GraphScene(self)
        self.gscene.setItemIndexMethod(QGraphicsScene.BspTreeIndex)
        self.view = GraphView(self)
        self.gscene.selectionChanged.connect(self._on_graph_selection)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self._toolbar())
        self.crumbs = QWidget(self)
        self.crumbs_layout = QHBoxLayout(self.crumbs)
        self.crumbs_layout.setContentsMargins(8, 2, 8, 2)
        self.crumbs_layout.setSpacing(4)
        self.crumbs.setVisible(False)
        layout.addWidget(self.crumbs)
        layout.addWidget(self.view, 1)
        self.empty = QLabel("Select items on the board and press <b>Graph selected</b> (Alt+N),<br>"
                            "or press <b>Tab</b> to create a node.", self.view)
        self.empty.setAlignment(Qt.AlignCenter)
        self.empty.setStyleSheet("color: #8a93a3; background: transparent;")
        self.empty.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.schedule(False)

    # ---- Toolbar --------------------------------------------------------------------------

    def _button(self, text: str, tip: str, fn: Any, checkable: bool = False, checked: bool = False) -> QToolButton:
        button = QToolButton(self)
        button.setText(text)
        button.setToolTip(tip)
        button.setAutoRaise(True)
        button.setFocusPolicy(Qt.NoFocus)
        if checkable:
            button.setCheckable(True)
            button.setChecked(checked)
            button.toggled.connect(fn)
        else:
            button.clicked.connect(fn)
        return button

    def _toolbar(self) -> QWidget:
        bar = QWidget(self)
        row = QHBoxLayout(bar)
        row.setContentsMargins(4, 2, 4, 2)
        row.setSpacing(2)
        state = self.model.state
        row.addWidget(self._button("Graph", "Graph selected: show the selected items (Alt+N)", self.graph_selected))
        row.addWidget(self._button("+ Add", "Add selected to the graph (Shift+Alt+N)", self.add_selected))
        row.addWidget(self._button("Inputs", "Add what feeds the graphed selection (I)",
                                   lambda: self.graph_connections("in")))
        row.addWidget(self._button("Outputs", "Add what the graphed selection drives (O)",
                                   lambda: self.graph_connections("out")))
        row.addWidget(self._button("Both", "Add inputs and outputs (B)", lambda: self.graph_connections("both")))
        row.addWidget(self._button("Clear", "Empty the graph (nothing is deleted)", self.clear))
        row.addWidget(self._button("All", "Show every node of the board", self.show_all))
        row.addSpacing(8)
        self.follow_button = self._button("Follow", "Follow selection: the graph shows the board selection and "
                                          "what it's wired to", self.set_follow, checkable=True, checked=state.follow)
        row.addWidget(self.follow_button)
        row.addWidget(self._button("Layout", "Arrange the graph by its wires (L)", self.layout_nodes))
        self.focus_button = self._button("Focus", "Dim everything not upstream or downstream of the selection (Q)",
                                         self.set_focus_mode, checkable=True)
        row.addWidget(self.focus_button)
        filters = QToolButton(self)
        filters.setText("Show ▾")
        filters.setAutoRaise(True)
        filters.setFocusPolicy(Qt.NoFocus)
        filters.setToolTip("Which kinds of nodes and wires to show (hiding never changes the graph)")
        filters.setPopupMode(QToolButton.InstantPopup)
        menu = QMenu(filters)
        labels = {"board": "Board items", "data": "Data nodes", "utility": "Utility nodes", "effects": "Effects",
                  "colour": "Colour transforms", "connections": "Connections", "references": "Reference wires",
                  "hierarchy": "Hierarchy wires"}
        for key, text in labels.items():
            action = menu.addAction(text)
            action.setCheckable(True)
            action.setChecked(state.filters.get(key, True))
            action.toggled.connect(lambda on, k=key: self.set_filter(k, on))
            if key == "colour":
                menu.addSeparator()
        menu.addSeparator()
        mini = menu.addAction("Minimap (M)")
        mini.setCheckable(True)
        mini.toggled.connect(self.set_minimap)
        filters.setMenu(menu)
        row.addWidget(filters)
        more = QToolButton(self)
        more.setText("⋯")
        more.setAutoRaise(True)
        more.setFocusPolicy(Qt.NoFocus)
        more.setPopupMode(QToolButton.InstantPopup)
        more_menu = QMenu(more)
        more_menu.addAction("Connection Editor…", self.connection_editor)
        more_menu.addAction("Create node… (Tab)", lambda: self.create_menu(None))
        more_menu.addSeparator()
        more_menu.addAction("Save view as bookmark…", self.save_bookmark)
        self.bookmarks_menu = more_menu.addMenu("Bookmarks")
        self.bookmarks_menu.aboutToShow.connect(self._fill_bookmarks)
        more_menu.addSeparator()
        more_menu.addAction("Wire style: bezier / straight / orthogonal (Alt+W)", self.cycle_wire_style)
        more.setMenu(more_menu)
        row.addWidget(more)
        row.addStretch(1)
        return bar

    def _fill_bookmarks(self) -> None:
        menu = self.bookmarks_menu
        menu.clear()
        marks = self.model.state.bookmarks
        if not marks:
            menu.addAction("(none yet)").setEnabled(False)
        for name in sorted(marks):
            menu.addAction(name, lambda n=name: self.load_bookmark(n))
        if marks:
            menu.addSeparator()
            remove = menu.addMenu("Delete")
            for name in sorted(marks):
                remove.addAction(name, lambda n=name: self.delete_bookmark(n))

    # ---- Population -----------------------------------------------------------------------

    def selected_ids(self) -> list[str]:
        return self.model.ids(self.session.selection.names)

    def _confirm_large(self, ids: list[str]) -> bool:
        if len(ids) <= LARGE:
            return True
        from PySide6.QtWidgets import QMessageBox

        answer = QMessageBox.question(self, "Node Editor", f"Graph {len(ids)} nodes? Containers will show "
                                      "collapsed; expand them to see inside.",
                                      QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes)
        return answer == QMessageBox.Yes

    def graph_selected(self) -> None:
        ids = self.selected_ids()
        if not ids:
            self.app.toast("Select items on the board to graph them")
            return
        if not self._confirm_large(ids):
            return
        self.model.set_members(ids)
        self.model.state.scope = ""
        self._place_new(ids, fresh=True)

    def add_selected(self) -> None:
        ids = self.selected_ids()
        if not ids:
            self.app.toast("Select items on the board to add them")
            return
        added = self.model.add(ids)
        self._place_new(added)

    def graph_connections(self, direction: str) -> None:
        base = [i.key.split("|", 1)[0] for i in self.gscene.selectedItems() if isinstance(i, NodeItem)]
        if not base:
            base = list(self.model.state.members)
        found = self.model.neighbours(list(dict.fromkeys(base)), direction)
        if not found:
            self.app.toast("Nothing more is wired to these")
            return
        added = self.model.add(found)
        self._place_new(added)

    def clear(self) -> None:
        self.model.set_members([])
        self.model.state.scope = ""
        self.controller.changed_state()

    def show_all(self) -> None:
        ids = self.model.graphable()
        if not self._confirm_large(ids):
            return
        self.model.set_members(ids)
        self._place_new(ids, fresh=True)

    def set_follow(self, on: bool) -> None:
        self.model.state.follow = bool(on)
        if on:
            self.model.follow_selection()
        self.controller.changed_state()

    def set_filter(self, key: str, on: bool) -> None:
        self.model.state.filters[key] = bool(on)
        self.controller.changed_state()

    def _place_new(self, ids: list[str], fresh: bool = False) -> None:
        """Rebuild now, then lay out the nodes that have no place yet (all of them when ``fresh``)."""
        self.rebuild()
        positions = self.model.state.positions
        new = {k for k in self.items if fresh and k.split("|", 1)[0] in set(ids) or k not in positions}
        if new:
            sizes = {k: (NODE_W, item.height) for k, item in self.items.items()}
            origin = self._free_origin(new)
            self.model.auto_layout(self.graph, sizes, only=new, origin=origin)
            self.rebuild()
        self.controller.changed_state()
        self.frame(list(new) or None)

    def _free_origin(self, new: set[str]) -> tuple[float, float]:
        placed = [i for k, i in self.items.items() if k not in new]
        if not placed:
            return (0.0, 0.0)
        right = max(i.sceneBoundingRect().right() for i in placed)
        top = min(i.sceneBoundingRect().top() for i in placed)
        return (right + 120.0, top)

    # ---- Building ---------------------------------------------------------------------------

    def schedule(self, values_only: bool = False) -> None:
        self._values_only = self._values_only and values_only
        if not self._timer.isActive():
            self._timer.start()

    def rebuild(self) -> None:
        self._timer.stop()
        self._values_only = True
        session = self.session
        scene = session.scene
        model = self.model
        if model.state.follow:
            model.follow_selection()
        model.prune()
        graph = model.build()
        self.graph = graph
        evaluator = self.hood.evaluator
        # What each node has wired (connected plugs show at display level 2).
        connected: dict[str, set[str]] = {}
        ins: dict[str, set[str]] = {}
        outs: dict[str, set[str]] = {}
        for edge in graph.edges:
            if edge.src_plug:
                connected.setdefault(edge.src, set()).add(edge.src_plug)
                outs.setdefault(edge.src, set()).add(edge.src_plug)
            if edge.dst_plug:
                connected.setdefault(edge.dst, set()).add(edge.dst_plug)
                ins.setdefault(edge.dst, set()).add(edge.dst_plug)
        stubs: dict[str, dict[tuple[str, str], int]] = {}
        for stub in graph.stubs:
            connected.setdefault(stub.node, set()).add(stub.plug)
            stubs.setdefault(stub.node, {})[(stub.plug, stub.side)] = len(stub.others)
        if self.drag is not None:  # keep the dragged-from plug visible
            connected.setdefault(self.drag["node"], set()).add(self.drag["plug"].path)
        # Nodes.
        for key in list(self.items):
            if key not in graph.nodes:
                item = self.items.pop(key)
                self.gscene.removeItem(item)
        positions = model.state.positions
        for key, vnode in graph.nodes.items():
            item = self.items.get(key)
            if item is None:
                item = NodeItem(self, vnode)
                self.items[key] = item
                self.gscene.addItem(item)
            level = model.state.levels.get(key, 3 if vnode.facet else 2)
            if vnode.category in ("utility", "time") and key not in model.state.levels:
                level = 3
            values: dict[str, Any] = {}
            driven: dict[str, str] = {}
            wired = connected.get(key, set())
            # Level 2 shows wired plugs, and the compound of a wired component.
            wired_or_parent = wired | {path.split(".", 1)[0] for path in wired if is_component(path)}
            plugs_shown = vnode.plugs if level >= 3 else [p for p in vnode.plugs if p.path in wired_or_parent]
            for plug in plugs_shown:
                if plug.path == P.SELF:
                    continue
                try:
                    values[plug.path] = P.read(session, vnode.name, plug.path)
                except (SceneError, Exception):  # noqa: BLE001  (a plug that can't be read shows "—")
                    values[plug.path] = None
                conn = evaluator.driver(vnode.name, plug.path) if plug.direction != "out" else None
                if conn is not None:
                    driven[plug.path] = self.hood.label(scene.name_of_id(conn.source), conn.source_plug)
            item.set_content(vnode, level, wired, values, driven, stubs.get(key, {}),
                             ins.get(key, set()), outs.get(key, set()), set(model.state.compounds.get(key, ())))
            pos = positions.get(key)
            item.setFlag(QGraphicsItem.ItemSendsGeometryChanges, False)
            if pos is not None:
                item.setPos(pos[0], pos[1])
            elif vnode.facet and vnode.parent_key in positions:
                parent = positions[vnode.parent_key]
                siblings = [k for k in graph.nodes if graph.nodes[k].parent_key == vnode.parent_key]
                index = siblings.index(key) if key in siblings else 0
                positions[key] = [parent[0] - NODE_W - 70.0, parent[1] + index * 90.0]
                item.setPos(*positions[key])
            item.setFlag(QGraphicsItem.ItemSendsGeometryChanges, True)
        # Wires.
        for wire in self.wires:
            self.gscene.removeItem(wire)
        self.wires = []
        self.wires_of = {}
        for edge in graph.edges:
            src, dst = self.items.get(edge.src), self.items.get(edge.dst)
            if src is None or dst is None:
                continue
            wire = WireItem(self, edge, src, dst)
            self.gscene.addItem(wire)
            self.wires.append(wire)
            self.wires_of.setdefault(edge.src, []).append(wire)
            self.wires_of.setdefault(edge.dst, []).append(wire)
        self._update_crumbs()
        self.empty.setVisible(not self.items)
        self.empty.setGeometry(self.view.rect())
        self.sync_selection()
        self.apply_focus()

    def _update_crumbs(self) -> None:
        layout = self.crumbs_layout
        while layout.count():
            child = layout.takeAt(0).widget()
            if child is not None:
                child.deleteLater()
        path = self.graph.scope_path if self.graph is not None else []
        self.crumbs.setVisible(bool(path))
        if not path:
            return
        top = self._button("Board", "Back to the whole board", lambda: self.set_scope(""))
        layout.addWidget(top)
        for uid, name in path:
            layout.addWidget(QLabel("›", self.crumbs))
            layout.addWidget(self._button(name, f"Inside {name}", lambda _=False, u=uid: self.set_scope(u)))
        layout.addStretch(1)

    def set_scope(self, uid: str) -> None:
        if uid:
            self.model.dive(uid)
        else:
            self.model.state.scope = ""
        self.controller.changed_state()

    # ---- Item callbacks ---------------------------------------------------------------------

    def node_moved(self, item: NodeItem) -> None:
        for wire in self.wires_of.get(item.key, ()):
            wire.update_path()
        pos = item.pos()
        self.model.state.positions[item.key] = [pos.x(), pos.y()]
        self.controller._save_timer.start()

    def resizeEvent(self, event: Any) -> None:  # noqa: N802
        super().resizeEvent(event)
        self.empty.setGeometry(self.view.rect())

    # ---- Selection --------------------------------------------------------------------------

    def _on_graph_selection(self) -> None:
        if self._syncing:
            return
        names = []
        for item in self.gscene.selectedItems():
            if isinstance(item, NodeItem):
                name = item.vnode.name
                node = self.session.scene.nodes.get(name)
                if node is not None and name not in names and self.session.types.is_canvas(node.node_type):
                    names.append(name)
        self.apply_focus()
        if names and names != self.session.selection.names:
            self._syncing = True
            try:
                self.app.run_command("select", names)
            finally:
                self._syncing = False

    def sync_selection(self) -> None:
        if self._syncing:
            return
        chosen = set(self.selected_ids())
        self._syncing = True
        try:
            for key, item in self.items.items():
                want = key in chosen
                if item.isSelected() != want:
                    item.setSelected(want)
        finally:
            self._syncing = False

    # ---- Focus mode -------------------------------------------------------------------------

    def set_focus_mode(self, on: bool) -> None:
        self.focus_mode = bool(on)
        if self.focus_button.isChecked() != self.focus_mode:
            self.focus_button.setChecked(self.focus_mode)
        self.apply_focus()

    def apply_focus(self) -> None:
        keep: set[str] | None = None
        if self.focus_mode and self.graph is not None:
            chosen = [i.key for i in self.gscene.selectedItems() if isinstance(i, NodeItem)]
            if chosen:
                keep = set(chosen)
                for forward in (True, False):
                    frontier = list(chosen)
                    while frontier:
                        nxt = []
                        for k in frontier:
                            for edge in self.graph.edges:
                                a, b = (edge.src, edge.dst) if forward else (edge.dst, edge.src)
                                if a == k and b not in keep:
                                    keep.add(b)
                                    nxt.append(b)
                        frontier = nxt
        for key, item in self.items.items():
            dim = keep is not None and key not in keep
            if item.dim != dim:
                item.dim = dim
                item.update()
        for wire in self.wires:
            dim = keep is not None and not (wire.edge.src in keep and wire.edge.dst in keep)
            if wire.dim != dim:
                wire.dim = dim
                wire.update()

    def set_minimap(self, on: bool) -> None:
        self.minimap = bool(on)
        self.view.viewport().update()

    def update_overlay(self) -> None:
        if self.minimap:
            self.view.viewport().update()

    def paint_overlay(self, painter: QPainter) -> None:
        if not self.minimap or not self.items:
            return
        view = self.view
        bounds = QRectF()
        for item in self.items.values():
            bounds = bounds.united(item.sceneBoundingRect())
        if bounds.isEmpty():
            return
        painter.save()
        painter.resetTransform()
        size = QRectF(0, 0, 180, 120)
        size.moveBottomRight(QPointF(view.viewport().width() - 10, view.viewport().height() - 10))
        painter.setPen(QPen(QColor(255, 255, 255, 50), 1))
        painter.setBrush(QColor(20, 24, 32, 220))
        painter.drawRoundedRect(size, 6, 6)
        scale = min((size.width() - 12) / bounds.width(), (size.height() - 12) / bounds.height())

        def to_map(r: QRectF) -> QRectF:
            return QRectF(size.left() + 6 + (r.left() - bounds.left()) * scale,
                          size.top() + 6 + (r.top() - bounds.top()) * scale, r.width() * scale, r.height() * scale)

        painter.setPen(Qt.NoPen)
        for item in self.items.values():
            painter.setBrush(SELECTED if item.isSelected() else QColor(120, 130, 150))
            painter.drawRect(to_map(item.sceneBoundingRect()))
        visible = view.mapToScene(view.viewport().rect()).boundingRect()
        painter.setBrush(Qt.NoBrush)
        painter.setPen(QPen(QColor(255, 255, 255, 160), 1))
        painter.drawRect(to_map(visible).intersected(size))
        painter.restore()

    # ---- Framing and layout -----------------------------------------------------------------

    def frame(self, keys: list[str] | None = None) -> None:
        items = [self.items[k] for k in (keys or []) if k in self.items] or list(self.items.values())
        if not items:
            return
        rect = QRectF()
        for item in items:
            rect = rect.united(item.sceneBoundingRect())
        rect = rect.adjusted(-60, -60, 60, 60)
        self.view.fitInView(rect, Qt.KeepAspectRatio)
        if self.view.transform().m11() > 1.2:
            center = rect.center()
            self.view.resetTransform()
            self.view.scale(1.2, 1.2)
            self.view.centerOn(center)
        self.update_overlay()

    def layout_nodes(self) -> None:
        if self.graph is None:
            return
        chosen = {i.key for i in self.gscene.selectedItems() if isinstance(i, NodeItem)}
        sizes = {k: (NODE_W, item.height) for k, item in self.items.items()}
        if chosen and len(chosen) > 1:
            first = min((self.items[k].pos() for k in chosen), key=lambda p: (p.x(), p.y()))
            self.model.auto_layout(self.graph, sizes, only=chosen, origin=(first.x(), first.y()))
        else:
            self.model.auto_layout(self.graph, sizes)
        self.rebuild()
        self.controller.changed_state()
        self.frame(list(chosen) or None)

    def cycle_wire_style(self) -> None:
        styles = ("bezier", "straight", "orthogonal")
        self.wire_style = styles[(styles.index(self.wire_style) + 1) % len(styles)]
        for wire in self.wires:
            wire.update_path()
        self.app.set_status(f"Wires: {self.wire_style}")

    # ---- Bookmarks --------------------------------------------------------------------------

    def save_bookmark(self) -> None:
        from PySide6.QtWidgets import QInputDialog

        name, ok = QInputDialog.getText(self, "Bookmark", "Name this view of the graph:")
        if ok and name.strip():
            self.model.state.bookmarks[name.strip()] = self.model.state.snapshot()
            self.controller.changed_state()

    def load_bookmark(self, name: str) -> None:
        data = self.model.state.bookmarks.get(name)
        if data:
            self.model.state.restore(data)
            self.controller.changed_state()
            QTimer.singleShot(0, lambda: self.frame())

    def delete_bookmark(self, name: str) -> None:
        self.model.state.bookmarks.pop(name, None)
        self.controller.changed_state()

    # ---- Pointer ----------------------------------------------------------------------------

    def _node_at(self, view_pos: Any) -> NodeItem | None:
        for item in self.view.items(view_pos):
            if isinstance(item, NodeItem):
                return item
        return None

    def _wire_at(self, view_pos: Any) -> WireItem | None:
        for item in self.view.items(view_pos):
            if isinstance(item, WireItem):
                return item
            if isinstance(item, NodeItem):
                return None
        return None

    def press(self, event: Any) -> bool:
        if event.button() != Qt.LeftButton:
            return False
        self.close_floating()
        pos = event.position().toPoint()
        item = self._node_at(pos)
        if item is None:
            wire = self._wire_at(pos)
            if wire is not None and event.modifiers() & Qt.AltModifier and wire.edge.kind == "conn":
                self.break_wires([wire])
                return True
            return False
        local = item.mapFromScene(self.view.mapToScene(pos))
        stub = item.stub_at(local)
        if stub is not None:
            self.expand_stub(item, *stub)
            return True
        found = item.port_at(local, 9.0)
        if found is not None:
            plug, side = found
            self.begin_drag(item, plug, side, event)
            return True
        compound = item.expander_at(local)
        if compound is not None:
            self.toggle_compound(item, compound.plug.path, every=bool(event.modifiers() & Qt.AltModifier))
            return True
        row = item.row_at(local)
        if row is not None and row.plug is not None and item.value_rect(row).contains(local) \
                and not (event.modifiers() & (Qt.ShiftModifier | Qt.ControlModifier)):
            if self.edit_value(item, row):
                return True
        return False

    # ---- Compound plugs ---------------------------------------------------------------------

    def toggle_compound(self, item: NodeItem, path: str, every: bool = False) -> None:
        """Open or close a compound plug (translate → X, Y; color → R, G, B). ``every``: all the
        node's compounds follow this one, like Alt+click on Maya's arrows."""
        compounds = self.model.state.compounds
        current = set(compounds.get(item.key, ()))
        opening = path not in current
        if every:
            paths = {row.plug.path for row in item.rows if row.expander is not None}
            current = current | paths if opening else current - paths
        elif opening:
            current.add(path)
        else:
            current.discard(path)
        if current:
            compounds[item.key] = sorted(current)
        else:
            compounds.pop(item.key, None)
        self.controller.changed_state()

    def open_compound_of(self, key: str, path: str) -> None:
        """Wiring a component opens its compound, so the new wire ends on its own row."""
        if not is_component(path):
            return
        parent = path.split(".", 1)[0]
        current = self.model.state.compounds.setdefault(key, [])
        if parent not in current:
            current.append(parent)

    def begin_drag(self, item: NodeItem, plug: PlugSpec, side: str, event: Any) -> None:
        """Start dragging a wire from a port. From a driven input: pick the existing wire up instead
        (drop it on another input to move it, on nothing to break it)."""
        picked = None
        if side == "in":
            for wire in self.wires_of.get(item.key, ()):
                if wire.edge.kind == "conn" and wire.edge.dst == item.key and wire.edge.dst_plug == plug.path:
                    picked = wire
                    break
        if picked is not None:
            src = picked.src
            row = src.row_for(picked.edge.src_plug)
            src_plug = row.plug if row is not None else P.plug_spec(self.session, src.vnode.name, picked.edge.src_plug)
            self.drag = {"node": src.key, "item": src, "plug": src_plug, "side": "out", "picked": picked.edge.conn}
            picked.setVisible(False)
        else:
            self.drag = {"node": item.key, "item": item, "plug": plug, "side": side, "picked": None}
        line = DragWire(self, port_color(self.drag["plug"].attr))
        line.reverse = self.drag["side"] == "in"
        self.gscene.addItem(line)
        self.drag["line"] = line
        self.drag["press"] = event.position()
        self._mark_compatible()
        self.move(event)

    def _mark_compatible(self) -> None:
        drag = self.drag
        if drag is None:
            return
        plug, side = drag["plug"], drag["side"]
        for key, item in self.items.items():
            state: dict[tuple[str, str], bool] = {}
            for row in item.rows:
                if row.plug is None:
                    continue
                for other_side in ("in", "out"):
                    if other_side == side:
                        continue
                    state[(row.plug.path, other_side)] = self._fits(drag, item, row.plug, other_side)
            item.drag_state = state
            item.update()

    def _fits(self, drag: dict[str, Any], item: NodeItem, plug: PlugSpec, side: str) -> bool:
        if item.key == drag["node"] and plug.path == drag["plug"].path:
            return False
        src_plug, dst_plug = (drag["plug"], plug) if drag["side"] == "out" else (plug, drag["plug"])
        if side == "in" and plug.direction not in ("in", "both"):
            return False
        if side == "out" and plug.direction not in ("out", "both"):
            return False
        if dst_plug.path == P.SELF:
            return False
        if src_plug.path == P.SELF:
            return dst_plug.attr.type in ("node_ref", "node_refs")
        return P.compatible(src_plug.attr, dst_plug.attr)

    def move(self, event: Any) -> bool:
        drag = self.drag
        if drag is None:
            return False
        scene_pos = self.view.mapToScene(event.position().toPoint())
        item: NodeItem = drag["item"]
        start = item.scene_port(drag["plug"].path, drag["side"])
        target = self._port_near(scene_pos)
        end = scene_pos
        tip = ""
        if target is not None:
            titem, tplug, tside = target
            end = titem.scene_port(tplug.path, tside)
            src_plug, dst_plug = (drag["plug"], tplug) if drag["side"] == "out" else (tplug, drag["plug"])
            _fn, tip = P.converter(src_plug.attr, dst_plug.attr)
            replaced = self._replaced_by(titem if drag["side"] == "out" else item, dst_plug.path, drag.get("picked"))
            if replaced:
                tip = (tip + "\n" if tip else "") + "Replaces " + ", ".join(replaced)
        drag["line"].set_ends(start, end) if drag["side"] == "out" else drag["line"].set_ends(end, start)
        drag["target"] = target
        if tip:
            self.view.setToolTip(tip)
        return True

    def _replaced_by(self, target: NodeItem, path: str, picked: str | None) -> list[str]:
        """The wires a connection into ``path`` would replace: the one already into it, and those
        into its whole or its parts (``translate`` replaces ``translate.x``, and the reverse)."""
        out = []
        evaluator = self.hood.evaluator
        node = self.session.scene.nodes.get(target.vnode.name)
        if node is None:
            return out
        key, sub = P.split(path)
        for conn in evaluator.index().by_target.get((node.id, key), ()):
            if conn.name == picked or not (not conn.tsub or not sub or conn.tsub == sub):
                continue
            plug = key + ("." + ".".join(conn.tsub) if conn.tsub else "")
            source = self.session.scene.name_of_id(conn.source) or "?"
            out.append(f"{source}.{conn.source_plug} → {plug}")
        return out

    def _port_near(self, scene_pos: QPointF) -> tuple[NodeItem, PlugSpec, str] | None:
        drag = self.drag
        best = None
        for item in self.items.values():
            rect = item.sceneBoundingRect().adjusted(-14, -4, 14, 4)
            if not rect.contains(scene_pos):
                continue
            local = item.mapFromScene(scene_pos)
            found = item.port_at(local, 14.0)
            if found is None:
                continue
            plug, side = found
            if drag is not None and side != drag["side"] and self._fits(drag, item, plug, side):
                best = (item, plug, side)
        return best

    def release(self, event: Any) -> bool:
        drag = self.drag
        if drag is None:
            return False
        self.drag = None
        self.gscene.removeItem(drag["line"])
        self.view.setToolTip("")
        for item in self.items.values():
            item.drag_state = None
            item.update()
        moved = (event.position() - drag["press"]).manhattanLength() > 4
        scene_pos = self.view.mapToScene(event.position().toPoint())
        target = drag.get("target")
        picked = drag.get("picked")
        try:
            if target is not None:
                titem, tplug, _tside = target
                self._connect(drag, titem, tplug, replace=picked)
                return True
            if not moved:
                if picked:
                    self.schedule()
                return True
            over = self._node_at(event.position().toPoint())
            if over is not None and over.key != drag["node"]:
                self.plug_popup(drag, over, event)
                return True
            if picked:
                self.app.run_command("hood.disconnect", picked)
                return True
            self.create_menu(drag, scene_pos)
            return True
        finally:
            self.schedule()

    def _connect(self, drag: dict[str, Any], titem: NodeItem, tplug: PlugSpec, replace: str | None = None) -> None:
        src_item, src_plug, dst_item, dst_plug = (
            (drag["item"], drag["plug"], titem, tplug) if drag["side"] == "out" else (titem, tplug, drag["item"], drag["plug"]))
        source = (src_item.vnode.name, src_plug.path)
        target = (dst_item.vnode.name, dst_plug.path)
        canvas = self.app.canvas
        canvas.begin_interaction()
        try:
            if replace and self.session.scene.has(replace):
                self.session.run("hood.disconnect", replace)
            self.session.run("hood.connect", source, target)
        except (CommandError, SceneError) as exc:
            canvas.cancel_interaction()
            self.app.toast(str(exc), QColor("#e06060"))
            return
        canvas.end_interaction("Connect plugs")
        # A wired component shows on its own row (its compound opens).
        self.open_compound_of(src_item.key, src_plug.path)
        self.open_compound_of(dst_item.key, dst_plug.path)
        self.controller.changed_state()

    def plug_popup(self, drag: dict[str, Any], over: NodeItem, event: Any) -> None:
        """Dropped on a node's body: pick one of its plugs that fits."""
        side = "in" if drag["side"] == "out" else "out"
        fitting = [p for p in over.vnode.plugs if self._fits(drag, over, p, side)]
        if not fitting:
            self.app.toast(f"Nothing on {over.vnode.title} fits {drag['plug'].nice_name}", QColor("#e06060"))
            return
        if len(fitting) == 1:
            self._connect(drag, over, fitting[0], drag.get("picked"))
            return
        menu = QMenu(self)
        menu.setToolTipsVisible(True)
        group = None
        for plug in fitting:
            if plug.group != group and plug.group:
                menu.addSection(plug.group)
            group = plug.group
            action = menu.addAction(f"{plug.nice_name}   ({plug.attr.type})")
            action.setToolTip(plug.path)
            action.triggered.connect(lambda _=False, p=plug: self._connect(drag, over, p, drag.get("picked")))
        menu.exec(event.globalPosition().toPoint())

    def after_release(self, event: Any) -> None:
        """A node dropped on a wire goes into it."""
        if event.button() != Qt.LeftButton:
            return
        moved = [i for i in self.gscene.selectedItems() if isinstance(i, NodeItem)]
        if len(moved) != 1:
            return
        item = moved[0]
        if item.vnode.facet or item.vnode.category not in ("utility", "time"):
            return
        body = item.mapRectToScene(item.body_rect())
        for wire in self.wires:
            if wire.edge.kind != "conn" or item.key in (wire.edge.src, wire.edge.dst):
                continue
            if wire.shape().intersects(body):
                try:
                    self.app.run_command("hood.insert_node", wire.edge.conn, item.vnode.name)
                except Exception:  # noqa: BLE001  (run_command reports it)
                    pass
                self.schedule()
                return

    def expand_stub(self, item: NodeItem, path: str, side: str) -> None:
        for stub in self.graph.stubs if self.graph is not None else []:
            if stub.node == item.key and stub.plug == path and stub.side == side:
                added = self.model.add(stub.others)
                self._place_new(added)
                return

    def double_click(self, event: Any) -> bool:
        item = self._node_at(event.position().toPoint())
        if item is None:
            return False
        local = item.mapFromScene(self.view.mapToScene(event.position().toPoint()))
        if local.y() > HEADER_H:
            return False
        node = self.session.scene.nodes.get(item.vnode.name)
        if node is None:
            return True
        if item.vnode.container and not item.vnode.facet and node.children:
            self.set_scope(item.vnode.owner)
            return True
        if self.session.types.is_canvas(node.node_type) and self.session.commands.exists("navigation.frame"):
            self.app.run_command("navigation.frame", [item.vnode.name])
        return True

    # ---- Values -----------------------------------------------------------------------------

    def close_floating(self) -> None:
        if self.floating is not None:
            editor, self.floating = self.floating, None
            editor.deleteLater()

    def edit_value(self, item: NodeItem, row: Any) -> bool:
        plug = row.plug
        if plug.path == P.SELF or plug.direction == "out":
            return False
        target = f"{item.vnode.name}.{plug.path}"
        if row.driven:
            self.app.toast(f"{plug.nice_name} is driven by {row.driven}", None, 3500,
                           [("Break connection", lambda: self.app.run_command("hood.disconnect", (item.vnode.name, plug.path)))])
            return True
        if plug.attr.type in ("bool", "flag"):
            self.app.run_command("hood.set_plug", (item.vnode.name, plug.path), not bool(row.value))
            return True
        if plug.attr.type in ("node_ref", "node_refs", "points", "any"):
            return False
        from pixelref.ui.fields import bind_edits, editor_for

        editor = editor_for(plug.attr, self.view.viewport())
        try:
            editor.write(row.value)
        except Exception:  # noqa: BLE001
            pass
        rect = item.mapRectToScene(item.value_rect(row))
        view_rect = self.view.mapFromScene(rect).boundingRect()
        editor.setGeometry(view_rect.adjusted(-2, -2, 2, 2).united(view_rect.adjusted(0, 0, 0, 4)))
        if plug.attr.type in ("color", "color4", "enum", "string", "text", "path"):
            editor.setMinimumWidth(140)
        editor.show()
        editor.setFocus()

        def apply(value: Any) -> None:
            self.app.run_command("hood.set_plug", (item.vnode.name, plug.path), value)

        bind_edits(self.app, editor, apply, label=f"Set {target}")
        if hasattr(editor, "committed"):
            editor.committed.connect(lambda *_: QTimer.singleShot(0, self.close_floating))
        self.floating = editor
        return True

    def expand_level(self, keys: list[str], level: int) -> None:
        for key in keys:
            self.model.state.levels[key] = level
        self.controller.changed_state()

    # ---- Menus ----------------------------------------------------------------------------

    def create_menu(self, drag: dict[str, Any] | None, scene_pos: QPointF | None = None) -> None:
        """Tab: create a node (a utility node, or an effect on a selected item). After a wire drop
        on empty space only nodes with a fitting plug are offered, and the new node is wired."""
        if scene_pos is None:
            scene_pos = self.view.mapToScene(self.view.mapFromGlobal(QCursor.pos()))
        dialog = NodeSearch(self, self._creatable(drag))
        dialog.move(QCursor.pos())
        if not dialog.exec() or dialog.choice is None:
            return
        kind, value = dialog.choice
        if kind == "utility":
            name = self.app.run_command("hood.create_utility", value)
            if not name:
                return
            uid = self.session.scene.get_node(name).id
            self.model.add([uid])
            self.model.state.positions[uid] = [scene_pos.x(), scene_pos.y() - HEADER_H / 2]
            self.rebuild()
            if drag is not None:
                new_item = self.items.get(uid)
                if new_item is not None:
                    side = "in" if drag["side"] == "out" else "out"
                    for plug in new_item.vnode.plugs:
                        if self._fits(drag, new_item, plug, side) and (side == "out" or plug.group != "Output"):
                            self._connect(drag, new_item, plug, drag.get("picked"))
                            break
            self.controller.changed_state()
        elif kind == "effect":
            owners = [i.vnode.name for i in self.gscene.selectedItems() if isinstance(i, NodeItem) and not i.vnode.facet
                      and self.session.types.is_canvas(self.session.scene.nodes[i.vnode.name].node_type)]
            if not owners:
                owners = list(self.session.selection.names)
            if not owners:
                self.app.toast("Select an item to add the effect to")
                return
            self.app.run_command("effects.add", value, owners)

    def _creatable(self, drag: dict[str, Any] | None) -> list[tuple[str, str, str, str]]:
        """(kind, value, label, detail) entries for the create menu."""
        out = []
        types = self.session.types
        for name in sorted(UTILITY_NAMES):
            node_type = types.get(name)
            if node_type is None:
                continue
            if drag is not None:
                specs = [PlugSpec(a.name, a, direction="out" if a.readonly else "in") for a in node_type.attrs]
                side = "in" if drag["side"] == "out" else "out"
                fits = False
                for spec in specs:
                    if side == "in" and spec.direction == "in":
                        fits = fits or P.compatible(drag["plug"].attr, spec.attr)
                    if side == "out" and spec.direction == "out":
                        fits = fits or P.compatible(spec.attr, drag["plug"].attr)
                if not fits:
                    continue
            out.append(("utility", name, node_type.nice_name, node_type.doc))
        if drag is None:
            for effect_type in self.session.extensions.contributions("effects.types"):
                out.append(("effect", effect_type.name, f"{effect_type.nice_name} (effect)", effect_type.doc))
        return out

    def context_menu(self, event: Any) -> None:
        pos = event.pos()
        item = self._node_at(pos)
        menu = QMenu(self)
        if item is not None:
            if not item.isSelected():
                self.gscene.clearSelection()
                item.setSelected(True)
            keys = [i.key for i in self.gscene.selectedItems() if isinstance(i, NodeItem)]
            level = menu.addMenu("Display")
            for value, text in ((1, "Collapsed (1)"), (2, "Connected plugs (2)"), (3, "All plugs (3)")):
                action = level.addAction(text, lambda v=value: self.expand_level(keys, v))
                action.setCheckable(True)
                action.setChecked(item.level == value)
            menu.addAction("Inputs (I)", lambda: self.graph_connections("in"))
            menu.addAction("Outputs (O)", lambda: self.graph_connections("out"))
            vnode = item.vnode
            node = self.session.scene.nodes.get(vnode.name)
            if node is not None and node.children and not vnode.facet:
                if vnode.owner in self.model.state.expanded:
                    menu.addAction("Collapse", lambda: (self.model.collapse(vnode.owner), self.controller.changed_state()))
                else:
                    menu.addAction("Expand", lambda: (self.model.expand(vnode.owner), self._place_new([])))
                menu.addAction("Dive in", lambda: self.set_scope(vnode.owner))
            menu.addSeparator()
            menu.addAction("Remove from graph", self.remove_selected)
            menu.addAction("Break all connections", lambda: self.app.run_command("hood.disconnect_all", vnode.name))
            if vnode.facet.startswith("fx:"):
                menu.addAction("Delete effect", lambda: self.app.run_command("effects.remove", vnode.facet[3:], [vnode.name]))
            elif not vnode.facet:
                menu.addAction("Delete node", lambda: self.delete_nodes(keys))
            if node is not None and self.session.types.is_canvas(node.node_type):
                menu.addSeparator()
                menu.addAction("Frame on the board", lambda: self.app.run_command("navigation.frame", [vnode.name]))
        else:
            wire = self._wire_at(pos)
            if wire is not None and wire.edge.kind == "conn":
                conn = wire.edge.conn
                menu.addAction("Break connection", lambda: self.break_wires([wire]))
                enabled = wire.edge.enabled
                menu.addAction("Switch off" if enabled else "Switch on",
                               lambda: self.app.run_command("hood.set_connection_enabled", conn, not enabled))
                insert = menu.addMenu("Insert node")
                for name in ("math", "remap", "condition"):
                    insert.addAction(self.session.types.label(name), lambda n=name: self.insert_new(conn, n))
            else:
                menu.addAction("Create node… (Tab)", lambda: self.create_menu(None, self.view.mapToScene(pos)))
                menu.addAction("Graph selected (Alt+N)", self.graph_selected)
                menu.addAction("Add selected (Shift+Alt+N)", self.add_selected)
                menu.addSeparator()
                menu.addAction("Frame all (A)", lambda: self.frame())
                menu.addAction("Layout (L)", self.layout_nodes)
                menu.addAction("Connection Editor…", self.connection_editor)
        menu.exec(event.globalPos())

    def insert_new(self, conn: str, node_type: str) -> None:
        canvas = self.app.canvas
        canvas.begin_interaction()
        try:
            name = self.session.run("hood.create_utility", node_type)
            self.session.run("hood.insert_node", conn, name)
        except (CommandError, SceneError) as exc:
            canvas.cancel_interaction()
            self.app.toast(str(exc), QColor("#e06060"))
            return
        canvas.end_interaction(f"Insert {node_type}")
        uid = self.session.scene.get_node(name).id
        self.model.add([uid])
        self._place_new([uid])

    def break_wires(self, wires: list[WireItem]) -> None:
        conns = [w.edge.conn for w in wires if w.edge.kind == "conn" and w.edge.conn]
        if not conns:
            return
        canvas = self.app.canvas
        canvas.begin_interaction()
        try:
            for conn in conns:
                self.session.run("hood.disconnect", conn)
        finally:
            canvas.end_interaction("Break connection")

    def remove_selected(self) -> None:
        keys = [i.key.split("|", 1)[0] for i in self.gscene.selectedItems() if isinstance(i, NodeItem) and not i.vnode.facet]
        self.model.remove(keys)
        self.controller.changed_state()

    def delete_nodes(self, keys: list[str]) -> None:
        names = []
        for key in keys:
            item = self.items.get(key)
            if item is not None and not item.vnode.facet:
                names.append(item.vnode.name)
        if names:
            self.app.run_command("delete", names)

    def connection_editor(self) -> None:
        dialog = ConnectionEditor(self)
        dialog.exec()

    # ---- Keys -------------------------------------------------------------------------------

    KEYS = {Qt.Key_I, Qt.Key_O, Qt.Key_B, Qt.Key_F, Qt.Key_A, Qt.Key_L, Qt.Key_Q, Qt.Key_1, Qt.Key_2,
            Qt.Key_3, Qt.Key_Tab, Qt.Key_Delete, Qt.Key_Backspace, Qt.Key_M, Qt.Key_Left, Qt.Key_Right, Qt.Key_Up,
            Qt.Key_Down, Qt.Key_Escape, Qt.Key_D, Qt.Key_W}

    def owns_key(self, event: Any) -> bool:
        if event.key() not in self.KEYS:
            return False
        mods = event.modifiers() & ~Qt.KeypadModifier
        if event.key() in (Qt.Key_D,):
            return mods == Qt.ControlModifier
        if event.key() == Qt.Key_W:
            return mods == Qt.AltModifier
        return mods in (Qt.NoModifier, Qt.ShiftModifier)

    def key(self, event: Any) -> bool:
        k = event.key()
        mods = event.modifiers() & ~Qt.KeypadModifier
        shift = bool(mods & Qt.ShiftModifier)
        selected = [i for i in self.gscene.selectedItems() if isinstance(i, NodeItem)]
        if k == Qt.Key_Escape:
            if self.drag is not None:
                drag, self.drag = self.drag, None
                self.gscene.removeItem(drag["line"])
                self.schedule()
                return True
            self.close_floating()
            return True
        # G is left to the app: it groups, as on the board (the selection is shared).
        if k == Qt.Key_I:
            self.graph_connections("in")
        elif k == Qt.Key_O:
            self.graph_connections("out")
        elif k == Qt.Key_B:
            self.graph_connections("both")
        elif k == Qt.Key_F:
            self.frame([i.key for i in selected] or None)
        elif k == Qt.Key_A:
            self.frame()
        elif k == Qt.Key_L:
            self.layout_nodes()
        elif k == Qt.Key_Q:
            self.set_focus_mode(not self.focus_mode)
        elif k == Qt.Key_M:
            self.set_minimap(not self.minimap)
        elif k == Qt.Key_W and mods == Qt.AltModifier:
            self.cycle_wire_style()
        elif k in (Qt.Key_1, Qt.Key_2, Qt.Key_3):
            self.expand_level([i.key for i in selected] or list(self.items), {Qt.Key_1: 1, Qt.Key_2: 2, Qt.Key_3: 3}[k])
        elif k == Qt.Key_Tab:
            self.create_menu(None)
        elif k == Qt.Key_Delete or (k == Qt.Key_Backspace and selected):
            wires = [w for w in self.gscene.selectedItems() if isinstance(w, WireItem)]
            if wires:
                self.break_wires(wires)
            elif selected:
                self.delete_nodes([i.key for i in selected])
        elif k == Qt.Key_Backspace:
            if self.model.state.scope:
                self.model.up()
                self.controller.changed_state()
        elif k == Qt.Key_D and mods == Qt.ControlModifier:
            names = [i.vnode.name for i in selected if not i.vnode.facet]
            if names:
                made = self.app.run_command("duplicate", names) or []
                self.model.add(self.model.ids(list(made)))
                self._place_new([])
        elif k in (Qt.Key_Left, Qt.Key_Right, Qt.Key_Up, Qt.Key_Down):
            step = 40.0 if shift else 8.0
            dx = {Qt.Key_Left: -step, Qt.Key_Right: step}.get(k, 0.0)
            dy = {Qt.Key_Up: -step, Qt.Key_Down: step}.get(k, 0.0)
            for item in selected:
                item.moveBy(dx, dy)
        else:
            return False
        return True

    def keyPressEvent(self, event: Any) -> None:  # noqa: N802
        if not self.key(event):
            super().keyPressEvent(event)


# ---- Dialogs ----------------------------------------------------------------------------------


class NodeSearch(QDialog):
    """Type-to-search list of nodes to create."""

    def __init__(self, parent: QWidget, entries: list[tuple[str, str, str, str]]) -> None:
        super().__init__(parent, Qt.Popup | Qt.FramelessWindowHint)
        self.entries = entries
        self.choice: tuple[str, str] | None = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        self.field = QLineEdit(self)
        self.field.setPlaceholderText("Create node… (type to search)")
        self.list = QListWidget(self)
        self.list.setMinimumSize(260, 220)
        layout.addWidget(self.field)
        layout.addWidget(self.list)
        self.field.textChanged.connect(self._fill)
        self.field.returnPressed.connect(self._accept)
        self.list.itemActivated.connect(lambda _item: self._accept())
        self._fill("")
        self.field.setFocus()

    def _fill(self, text: str) -> None:
        self.list.clear()
        words = text.lower().split()
        for kind, value, label, doc in self.entries:
            hay = f"{label} {value} {doc}".lower()
            if all(w in hay for w in words):
                item = QListWidgetItem(label)
                item.setToolTip(doc)
                item.setData(Qt.UserRole, (kind, value))
                self.list.addItem(item)
        if self.list.count():
            self.list.setCurrentRow(0)

    def keyPressEvent(self, event: Any) -> None:  # noqa: N802
        if event.key() in (Qt.Key_Down, Qt.Key_Up):
            row = self.list.currentRow() + (1 if event.key() == Qt.Key_Down else -1)
            self.list.setCurrentRow(max(0, min(self.list.count() - 1, row)))
            return
        super().keyPressEvent(event)

    def _accept(self) -> None:
        item = self.list.currentItem()
        if item is not None:
            self.choice = item.data(Qt.UserRole)
            self.accept()


class ConnectionEditor(QDialog):
    """Two columns, like Maya's: pick a source node and an output on the left, a target node and an
    input on the right, Connect. For precise or repeated wiring."""

    def __init__(self, editor: NodeEditor) -> None:
        super().__init__(editor)
        self.editor = editor
        self.session = editor.session
        self.setWindowTitle("Connection Editor")
        layout = QVBoxLayout(self)
        columns = QHBoxLayout()
        self.left_node = QComboBox(self)
        self.right_node = QComboBox(self)
        self.left = QListWidget(self)
        self.right = QListWidget(self)
        names = [i.vnode.name for i in editor.items.values() if not i.vnode.facet] or list(self.session.selection.names)
        names = list(dict.fromkeys(names))
        for combo in (self.left_node, self.right_node):
            combo.addItems(names)
        if len(names) > 1:
            self.right_node.setCurrentIndex(1)
        for title, combo, plug_list in (("Outputs", self.left_node, self.left), ("Inputs", self.right_node, self.right)):
            col = QVBoxLayout()
            col.addWidget(QLabel(title, self))
            col.addWidget(combo)
            col.addWidget(plug_list, 1)
            columns.addLayout(col)
        layout.addLayout(columns, 1)
        self.status = QLabel("", self)
        self.status.setStyleSheet("color: #8a93a3")
        layout.addWidget(self.status)
        buttons = QDialogButtonBox(self)
        connect = buttons.addButton("Connect", QDialogButtonBox.ApplyRole)
        buttons.addButton(QDialogButtonBox.Close)
        connect.clicked.connect(self.connect_selected)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.left_node.currentTextChanged.connect(self._fill)
        self.right_node.currentTextChanged.connect(self._fill)
        self.left.currentItemChanged.connect(lambda *_: self._mark())
        self.resize(560, 420)
        self._fill()

    def _fill(self, *_args: Any) -> None:
        for combo, plug_list, side in ((self.left_node, self.left, "out"), (self.right_node, self.right, "in")):
            plug_list.clear()
            name = combo.currentText()
            if not name or name not in self.session.scene.nodes:
                continue
            for plug in P.plugs(self.session, name):
                if side == "out" and plug.direction not in ("out", "both"):
                    continue
                if side == "in" and (plug.direction not in ("in", "both") or plug.path == P.SELF):
                    continue
                item = QListWidgetItem(f"{plug.path}   ({plug.attr.type})")
                item.setData(Qt.UserRole, plug)
                driver = self.editor.hood.driver_of(name, plug.path) if side == "in" else None
                if driver:
                    item.setForeground(QColor(212, 176, 72))
                    item.setToolTip(f"Driven by {driver}")
                plug_list.addItem(item)
        self._mark()

    def _mark(self) -> None:
        current = self.left.currentItem()
        source = current.data(Qt.UserRole) if current is not None else None
        for i in range(self.right.count()):
            item = self.right.item(i)
            plug = item.data(Qt.UserRole)
            ok = source is None or P.compatible(source.attr, plug.attr) or (
                source.path == P.SELF and plug.attr.type in ("node_ref", "node_refs"))
            item.setFlags(item.flags() | Qt.ItemIsEnabled if ok else item.flags() & ~Qt.ItemIsEnabled)

    def connect_selected(self) -> None:
        left, right = self.left.currentItem(), self.right.currentItem()
        if left is None or right is None:
            self.status.setText("Pick an output on the left and an input on the right")
            return
        source = (self.left_node.currentText(), left.data(Qt.UserRole).path)
        target = (self.right_node.currentText(), right.data(Qt.UserRole).path)
        try:
            self.editor.app.canvas.begin_interaction()
            self.session.run("hood.connect", source, target)
            self.editor.app.canvas.end_interaction("Connect plugs")
            self.status.setText(f"Connected {source[0]}.{source[1]} → {target[0]}.{target[1]}")
        except (CommandError, SceneError) as exc:
            self.editor.app.canvas.cancel_interaction()
            self.status.setText(str(exc))
        self._fill()


class ConnectionsSection(QWidget):
    """Attribute Editor: what drives this node and what it drives, each with Break and Show."""

    def __init__(self, ui: Any, hood: Any, controller: HoodUI, parent: QWidget) -> None:
        from pixelref.plugin_api.ui import widgets as w

        super().__init__(parent)
        self.ui = ui
        self.hood = hood
        self.controller = controller
        self.section = w.InspectorSection("hood.connections", "Connections", self)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.section)
        self._signature: Any = None

    def refresh(self, info: Any) -> None:
        scene = self.ui.session.scene
        name = info.names[0]
        if name not in scene.nodes:
            return
        node_id = scene.get_node(name).id
        rows = []
        for conn in self.hood.evaluator.connections_of(name):
            if conn.target == node_id:
                rows.append((conn.name, f"{conn.target_plug}  ←  {self.hood.label(scene.name_of_id(conn.source), conn.source_plug)}",
                             self.hood.evaluator.errors.get(conn.name, ""), conn.enabled))
            if conn.source == node_id:
                rows.append((conn.name, f"{conn.source_plug}  →  {self.hood.label(scene.name_of_id(conn.target), conn.target_plug)}",
                             self.hood.evaluator.errors.get(conn.name, ""), conn.enabled))
        signature = tuple(rows)
        if signature == self._signature:
            return
        self._signature = signature
        form = self.section.form
        while form.rowCount():
            form.removeRow(0)
        for conn, text, error, enabled in rows:
            line = QWidget(self.section.body)
            row = QHBoxLayout(line)
            row.setContentsMargins(0, 0, 0, 0)
            label = QLabel(text + ("" if enabled else "  (off)"), line)
            label.setStyleSheet("color: #d4b048;" if "←" in text else "")
            if error:
                label.setStyleSheet("color: #e06060;")
                label.setToolTip(error)
            row.addWidget(label, 1)
            for caption, tip, fn in (
                    ("Break", "Break this connection (the value stays)",
                     lambda _=False, c=conn: self.ui.app.run_command("hood.disconnect", c)),
                    ("Show", "Show it under the hood (Node Editor)", lambda _=False: self.show_node(name))):
                button = QToolButton(line)
                button.setText(caption)
                button.setToolTip(tip)
                button.setAutoRaise(True)
                button.clicked.connect(fn)
                row.addWidget(button)
            form.addRow(line)

    def show_node(self, name: str) -> None:
        self.ui.app.run_command("hood.open")
        editors = self.controller.editors
        if not editors:
            return
        editor = editors[-1]
        ids = editor.model.ids([name])
        ids += editor.model.neighbours(ids)
        editor.model.add(ids)
        editor._place_new([])
        editor.frame(ids)


# ---- Activation --------------------------------------------------------------------------------


def activate_hood_ui(ui: Any) -> None:
    from pixelref.plugin_api.ui import ViewType

    hood = ui.service("hood")
    if hood is None:
        return
    session = ui.session
    app = ui.app
    controller = HoodUI(ui, hood)
    ui.provide_service("hood_ui", controller)

    def make(_tile: str, _state: dict[str, Any]) -> NodeEditor:
        editor = NodeEditor(controller)
        controller.editors.append(editor)
        return editor

    def dispose(widget: Any) -> None:
        if widget in controller.editors:
            controller.editors.remove(widget)
        controller.save_state()

    ui.view_type(ViewType(id=VIEW, title="Node Editor", icon="nodes", factory=make, dispose=dispose,
                          placement="split", min_width=320, min_height=200))

    def on_change(_event: Any) -> None:
        controller.refresh()

    ui.on("document.changed", on_change)
    ui.on("document.replaced", controller.on_replaced)
    ui.on("selection.changed", lambda _e: [e.sync_selection() if not controller.model.state.follow else e.schedule()
                                           for e in controller.editors])
    def evaluated(_names: Any) -> None:
        controller.refresh(values_only=True)

    hood.evaluator.listeners.append(evaluated)
    ui.track(lambda: evaluated in hood.evaluator.listeners and hood.evaluator.listeners.remove(evaluated))

    # ---- Commands, actions, menus ------------------------------------------------------------

    def editor() -> NodeEditor | None:
        tiles = ui.wm.tiles_of_type(VIEW)
        if not tiles:
            app.run_command("wm.open_view", VIEW)
        return controller.editors[-1] if controller.editors else None

    def open_editor() -> None:
        """Open the Node Editor (or bring it forward)."""
        tiles = ui.wm.tiles_of_type(VIEW)
        if tiles:
            app.run_command("wm.focus", tile=tiles[0])
        else:
            app.run_command("wm.open_view", VIEW)

    def graph_selected() -> None:
        """Open the Node Editor showing the selected items (pop open the hood)."""
        target = editor()
        if target is not None:
            target.graph_selected()
            target.view.setFocus()

    def add_selected() -> None:
        """Add the selected items to the Node Editor's graph."""
        target = editor()
        if target is not None:
            target.add_selected()

    def graph_connections(direction: str = "both") -> None:
        """Add what is wired into ("in"), out of ("out") or both ways of the graphed selection."""
        target = editor()
        if target is not None:
            target.graph_connections(direction)

    def layout() -> None:
        """Arrange the Node Editor's graph by its wires."""
        target = editor()
        if target is not None:
            target.layout_nodes()

    def focus(on: bool | None = None) -> None:
        """Focus mode: dim what isn't upstream or downstream of the selection."""
        target = editor()
        if target is not None:
            target.set_focus_mode(not target.focus_mode if on is None else bool(on))

    def insert_on_wire(connection: str, node_type: str = "math") -> None:
        """Insert a new utility node into a connection."""
        target = editor()
        if target is not None:
            target.insert_new(connection, node_type)

    for name, fn in (("open", open_editor), ("graph_selected", graph_selected), ("add_selected", add_selected),
                     ("graph_connections", graph_connections), ("layout", layout), ("focus", focus),
                     ("insert_on_wire", insert_on_wire)):
        ui.command(name, fn, undoable=False, echo=False)
    ui.action("hood.open", "hood.open", "Node Editor", icon="nodes", category="Window",
              keywords="under the hood node graph editor wires connections maya hypergraph attributes drive")
    ui.action("hood.graph_selected", "hood.graph_selected", "Open Under the Hood", icon="nodes", category="Window",
              keywords="node editor graph selected wires connections attributes")
    ui.action("hood.add_selected", "hood.add_selected", "Add Selected to the Node Editor", icon="nodes",
              category="Window", keywords="node editor graph add selected under the hood")
    # Window-wide, so they work from the board and inside the editor alike. (Ctrl+Shift+N is New
    # Group; G and Shift+G keep their board meanings, group and grayscale, everywhere.)
    ui.bind("Alt+N", "hood.graph_selected")
    ui.bind("Shift+Alt+N", "hood.add_selected")
    ui.menu("canvas", "hood.open", path="Window", group="window.extras", order=30)
    ui.menu("canvas", "hood.graph_selected", group="hood", order=90, when="selection.count > 0")

    # ---- Attribute Editor: driven attributes -------------------------------------------------

    def attr_state(_session: Any, name: str, attr: str) -> AttrState | None:
        driver = hood.driver_of(name, attr)
        if driver is None:
            return None

        def break_it() -> None:
            conn = hood.evaluator.driver(name, attr)
            if conn is not None:
                app.run_command("hood.disconnect", conn.name)

        def show() -> None:
            target = editor()
            if target is not None:
                ids = target.model.ids([name])
                conn = hood.evaluator.driver(name, attr)
                if conn is not None:
                    ids.append(conn.source)
                target.model.add(ids)
                target._place_new([])
                target.frame(ids)

        return AttrState(kind="driven", text=f"Driven by {driver}", source=driver,
                         actions=[("Break connection", break_it), ("Show under the hood", show)])

    if session.extensions.is_declared("attr.state"):
        ui.contribute("attr.state", AttrStateProvider(id="hood", state=attr_state))

    from pixelref.plugin_api.contracts import InspectorSection

    def has_connections(info: Any) -> bool:
        return bool(info.single and info.names[0] in session.scene.nodes
                    and hood.evaluator.connections_of(info.names[0]))

    if session.extensions.is_declared("inspector.sections"):
        ui.contribute("inspector.sections", InspectorSection(
            key="hood.connections", title="Connections", order=88, applies=has_connections, generic=True,
            build=lambda parent, _i: ConnectionsSection(ui, hood, controller, parent)))

    activate_board_side(ui, hood, controller)
    activate_frame_plugs(ui, hood)
    activate_clock(ui, hood)


# ---- The board side -----------------------------------------------------------------------------


def activate_board_side(ui: Any, hood: Any, controller: HoodUI) -> None:
    """Driven items can't be dragged on the board (a lock cursor and one toast say why); dragging a
    source updates what it drives live."""
    from pixelref.plugin_api.ui import InputHandler

    canvas = ui.canvas
    session = ui.session
    app = ui.app
    state: dict[str, Any] = {"pinned": set(), "warned": False, "live": False}

    def driven_names() -> set[str]:
        out = set()
        if hood.evaluator._index is None and not hood.evaluator._has_any():
            return out
        for (uid, key) in hood.evaluator.index().by_target:
            if key in POSITION_KEYS:
                name = session.scene.name_of_id(uid)
                if name:
                    out.add(name)
        return out

    def pin() -> None:
        """Driven items: not movable (Qt), not gizmo targets (blocks_transform via the veto list)."""
        names = driven_names()
        for name in state["pinned"] - names:
            item = canvas.item(name)
            if item is not None:
                try:
                    item.setFlag(QGraphicsItem.ItemIsMovable, not item.locked and item.is_content)
                except RuntimeError:
                    pass
        for name in names:
            item = canvas.item(name)
            if item is not None:
                try:
                    item.setFlag(QGraphicsItem.ItemIsMovable, False)
                except RuntimeError:
                    pass
        if names != state["pinned"]:
            canvas.touch()
        state["pinned"] = names

    ui.on("document.changed", lambda _e: pin())
    ui.on("document.replaced", lambda _e: QTimer.singleShot(0, pin))
    ui.on_ui("canvas.refreshed", lambda _e: pin())
    ui.track(canvas.add_transform_veto(lambda name: name in state["pinned"]))

    class DrivenGuard(InputHandler):
        def pointer(self, e: Any) -> str | None:
            if e.kind == "press":
                state["warned"] = False
                state["press"] = e.pos
                return None
            if e.kind == "move" and e.buttons & Qt.LeftButton and not state["warned"]:
                start = state.get("press")
                if start is None or (e.pos - start).manhattanLength() < 6:
                    return None
                selected = set(session.selection.names)
                item = e.item
                if item is not None:
                    selected.add(item.node_name)
                driven = sorted(selected & state["pinned"])
                if driven:
                    state["warned"] = True
                    if len(driven) == 1:
                        driver = next((hood.driver_of(driven[0], k) for k in POSITION_KEYS
                                       if hood.driver_of(driven[0], k)), "a connection")
                        text = f"{driven[0]}: position is driven by {driver}"
                    else:
                        text = f"{len(driven)} items are driven by connections and stay put"

                    def break_all() -> None:
                        conns = [c.name for n in driven for c in hood.evaluator.connections_of(n)
                                 if c.target == session.scene.get_node(n).id and c.tkey in POSITION_KEYS]
                        if conns:
                            app.run_command("hood.disconnect", conns[0]) if len(conns) == 1 else \
                                [app.run_command("hood.disconnect", c) for c in conns]

                    app.toast(text, None, 3500, [("Break connection", break_all)])
                return None
            if e.kind == "hover" and e.item is not None and e.item.node_name in state["pinned"]:
                e.cursor = Qt.ForbiddenCursor
            return None

        def hover(self, e: Any) -> None:
            if e.item is not None and e.item.node_name in state["pinned"]:
                e.cursor = Qt.ForbiddenCursor

    ui.input_handler(DrivenGuard(), 950)

    # Live updates: while a source is dragged, commit its values about 30 times a second (inside the
    # drag's undo step) so what it drives follows.
    timer = QTimer()
    timer.setSingleShot(True)
    timer.setInterval(LIVE_MS)

    def sources() -> set[str]:
        if hood.evaluator._index is None and not hood.evaluator._has_any():
            return set()
        index = hood.evaluator.index()
        found = set()
        for conn in index.conns:
            if conn.skey in POSITION_KEYS or conn.skey.startswith("world_") or conn.skey == "local_bounds":
                name = session.scene.name_of_id(conn.source)
                if name:
                    found.add(name)
                    found.update(session.scene.descendants(name))
        return found

    def live_commit() -> None:
        if not canvas.interacting:
            return
        try:
            canvas.commit_dirty()
        except Exception:  # noqa: BLE001  (a refused write: the drag ends normally)
            pass

    timer.timeout.connect(live_commit)

    def geometry_changed(event: Any) -> None:
        item = (event.payload or {}).get("item")
        if item is None or timer.isActive():
            return
        if item.node_name in sources():
            timer.start()

    ui.on_ui("item.geometry_changed", geometry_changed)


def activate_frame_plugs(ui: Any, hood: Any) -> None:
    """``current_frame``: a sequence's, a movie's or an animated image's playhead, as a live plug."""
    canvas = ui.canvas
    playback = ui.service("playback")
    flush_timer = QTimer()
    flush_timer.setSingleShot(True)
    flush_timer.setInterval(0)

    def flush() -> None:
        if hood.evaluator.flush():
            ui.session.notify_changed("hood.frame")

    flush_timer.timeout.connect(flush)

    def applies(name: str) -> bool:
        item = canvas.item(name)
        return item is not None and hasattr(item, "current_frame") and hasattr(item, "go_to_frame") and (
            not hasattr(item, "frame_count") or item.frame_count() > 1)

    def read(name: str) -> int:
        item = canvas.item(name)
        return int(item.current_frame()) if item is not None else 1

    def write(name: str, value: Any) -> None:
        item = canvas.item(name)
        if item is not None:
            item.go_to_frame(int(value))

    spec = PlugSpec("current_frame", Attr("current_frame", "int", 1, label="Current frame", group="Playback",
                                          doc="The frame showing now (not saved; playing changes it)"),
                    direction="both", group="Playback")
    hood.live_plugs["current_frame"] = P.LivePlug(spec, applies, read, write)
    ui.track(lambda: hood.live_plugs.pop("current_frame", None))

    if playback is not None and hasattr(playback, "frame_changed"):
        def changed(name: str) -> None:
            if name in ui.session.scene.nodes:
                hood.evaluator.mark(name, "current_frame")
                if hood.evaluator.pending and not flush_timer.isActive():
                    flush_timer.start()

        playback.frame_changed.connect(changed)
        ui.track(lambda: playback.frame_changed.disconnect(changed))


def activate_clock(ui: Any, hood: Any) -> None:
    """Time nodes that are playing advance their frame at their fps. Transient: no undo steps, the
    board isn't marked as changed."""
    import time as _time

    session = ui.session
    timer = QTimer()
    timer.setInterval(15)
    started: dict[str, tuple[float, int]] = {}

    def playing() -> list[Any]:
        return [n for n in session.scene.nodes.values() if n.node_type == "time" and n.attrs.get("playing")]

    def tick() -> None:
        nodes = playing()
        if not nodes:
            timer.stop()
            started.clear()
            return
        now = _time.perf_counter()
        changed = False
        for node in nodes:
            a = node.attrs
            fps = float(a.get("fps", 24.0) or 24.0)
            start, end = int(a.get("start", 1)), int(a.get("end", 100))
            began, frame0 = started.setdefault(node.id, (now, int(a.get("frame", start))))
            frame = frame0 + int((now - began) * fps)
            if end > start:
                if a.get("loop", True):
                    frame = start + (frame - start) % (end - start + 1)
                else:
                    frame = min(frame, end)
            if frame != a.get("frame"):
                session.scene.set_attr(node.name, "frame", frame, strict=False)
                changed = True
        if changed:
            hood.evaluator.flush()
            session.notify_changed("hood.time")

    timer.timeout.connect(tick)

    def check(_event: Any = None) -> None:
        alive = {n.id for n in playing()}
        for uid in list(started):
            if uid not in alive:
                started.pop(uid)
        if alive and not timer.isActive():
            timer.start()

    ui.on("document.changed", check)
    ui.on("document.replaced", check)
    ui.track(timer.stop)
