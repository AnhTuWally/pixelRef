"""The Library panel (Alt+B): the tree of bins and boards, the detail strip under it, its menus and
drags, the drop menu on the canvas, the background missing check and the links to the Files and Start
panels.

* **Tree** (:mod:`.model`): bins, then Unsorted (with Older) and Missing. A reload keeps what was
  expanded, loaded and selected. Selecting boards selects them in the library (``api.select``) and a
  ``library.selection`` event from elsewhere selects the matching rows.
* **Drags inside the tree** move boards between bins (Ctrl: place a clone), move bins and take boards
  out of a bin (drop on Unsorted). Board files and folders dropped from the OS or the Files panel are
  added to the bin they land on. Drops run after the drop event (the tree reloads from the store).
* **Drag onto a canvas** carries ``LIBRARY_MIME`` (and text, so the canvas takes the drop); its
  ingest handler pops a menu at the drop point: Open (default), Import here, Apply as template (only
  for a board with template fields). Escape cancels.
* **Missing check**: a worker thread with its own read-only connection stats every board (and reads
  its id), folder by folder with a timeout, so an offline network folder shows its boards as missing
  instead of freezing; results are written on the UI thread. At startup and when the panel shows.
* No action here deletes a file.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Callable

from PySide6.QtCore import QEvent, QObject, QPointF, QRectF, QSize, Qt, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QColor, QCursor, QDesktopServices, QDrag, QImage, QKeySequence, QPainter, QPixmap, QPolygonF
from PySide6.QtWidgets import (QAbstractItemView, QFileDialog, QFrame, QHBoxLayout, QLabel, QMenu, QPushButton,
                               QSplitter, QStyledItemDelegate, QTreeView, QVBoxLayout, QWidget)

from pixelref.core.scene_file import read_board_id
from pixelref.plugin_api import CommandError
from pixelref.plugin_api.contracts import IngestHandler
from pixelref.plugin_api.ui import PanelType

from .cache import LibraryCache
from .model import (COUNT_ROLE, LIBRARY_MIME, LibraryModel, Node, library_items)
from .store import LibraryError

log = logging.getLogger(__name__)

THUMB = QSize(144, 90)
RED = QColor("#d27b7b")
READ_ONLY_TEXT = "Library is open in another pixelRef window — read-only"
CHECK_EVERY = 300.0  # seconds between automatic missing checks
FOLDER_TIMEOUT = 3.0  # seconds a folder may take before its boards count as missing
_TOKEN = re.compile(r"^\$\{([A-Za-z_][A-Za-z0-9_]*)\}(?:[/\\](.*))?$", re.DOTALL)  # as in core.links


# ---- Pure helpers ------------------------------------------------------------------------------------

def unroot_with(roots: dict[str, str]) -> Callable[[str], Path | None]:
    """``LinkResolver.unrooted`` over a snapshot of the named roots (safe on a worker thread)."""
    def unroot(value: str) -> Path | None:
        match = _TOKEN.match(str(value))
        if match is None:
            return Path(value)
        base = roots.get(match.group(1)) or os.environ.get(match.group(1))
        if not base:
            return None
        return Path(base) / match.group(2) if match.group(2) else Path(base)
    return unroot


def find_missing(db_path: Path | str, unroot: Callable[[str], Path | None],
                 timeout: float = FOLDER_TIMEOUT) -> dict[str, bool]:
    """Which boards' missing flags are wrong: ``{board id: missing now}``.

    Reads the boards through its own read-only connection (any thread). A board is there when its
    file exists and, once stamped, still holds its id. Folders are checked side by side, each with
    ``timeout`` seconds; a folder that doesn't answer (an offline network share) counts as missing.
    """
    conn = sqlite3.connect(Path(db_path).resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
    try:
        rows = conn.execute("SELECT id, path, stamped, missing FROM boards").fetchall()
    finally:
        conn.close()
    present: dict[str, bool] = {}
    folders: dict[str, list[tuple[str, Path, int]]] = {}
    for board_id, stored, stamped, _missing in rows:
        file = unroot(stored)
        if file is None:
            present[board_id] = False
        else:
            folders.setdefault(str(file.parent), []).append((board_id, file, stamped))

    def check(boards: list[tuple[str, Path, int]], out: dict[str, bool]) -> None:
        for board_id, file, stamped in boards:
            try:
                out[board_id] = file.is_file() and (not stamped or read_board_id(file) == board_id)
            except OSError:
                out[board_id] = False

    groups = list(folders.values())
    for start in range(0, len(groups), 16):  # at most 16 folders at a time
        running = []
        for boards in groups[start:start + 16]:
            out: dict[str, bool] = {}
            thread = threading.Thread(target=check, args=(boards, out), daemon=True, name="library-missing")
            thread.start()
            running.append((thread, boards, out))
        deadline = time.monotonic() + timeout
        for thread, boards, out in running:
            thread.join(max(0.0, deadline - time.monotonic()))
            finished = not thread.is_alive()
            for board_id, _file, _stamped in boards:
                present[board_id] = bool(out.get(board_id)) if finished else False
    return {board_id: not present.get(board_id, False) for board_id, _p, _s, missing in rows
            if bool(missing) != (not present.get(board_id, False))}


_TEMPLATE_CACHE: dict[str, tuple[float, int, bool]] = {}


def has_template(path: Path | str | None) -> bool:
    """Whether a board file holds template fields (an image slot, a text field or a grid inside a
    render area). A quick byte scan first; the nodes are parsed only when ``tpl_`` appears."""
    if path is None:
        return False
    try:
        info = Path(path).stat()
    except OSError:
        return False
    key = os.path.normcase(str(path))
    cached = _TEMPLATE_CACHE.get(key)
    if cached is not None and cached[:2] == (info.st_mtime, info.st_size):
        return cached[2]
    result = False
    try:
        with open(path, "rb") as handle:
            tail = b""
            while chunk := handle.read(1 << 20):
                if b'"tpl_' in tail + chunk:
                    result = True
                    break
                tail = chunk[-8:]
        if result:
            payload = json.loads(Path(path).read_text(encoding="utf-8"))
            result = _template_nodes(payload.get("nodes") if isinstance(payload, dict) else None)
    except (OSError, ValueError, UnicodeDecodeError):
        result = False
    _TEMPLATE_CACHE[key] = (info.st_mtime, info.st_size, result)
    return result


def _template_nodes(nodes: Any) -> bool:
    if not isinstance(nodes, list):
        return False
    by_id = {n.get("id"): n for n in nodes if isinstance(n, dict)}

    def in_area(node: dict[str, Any]) -> bool:
        seen = set()
        parent = by_id.get(node.get("parent"))
        while parent is not None and id(parent) not in seen:
            if parent.get("type") == "render_area":
                return True
            seen.add(id(parent))
            parent = by_id.get(parent.get("parent"))
        return False

    for node in by_id.values():
        attrs = node.get("attrs") if isinstance(node.get("attrs"), dict) else {}
        if (attrs.get("tpl_field") or attrs.get("tpl_text") or attrs.get("tpl_grid")) and in_area(node):
            return True
    return False


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


# ---- The tree -----------------------------------------------------------------------------------------

class BadgeDelegate(QStyledItemDelegate):
    """Rows as usual, plus a count pill on the right of bins and virtual bins."""

    def paint(self, painter: QPainter, option: Any, index: Any) -> None:
        count = index.data(COUNT_ROLE)
        if not count:
            super().paint(painter, option, index)
            return
        text = str(count)
        metrics = option.fontMetrics
        width = metrics.horizontalAdvance(text) + 10
        height = min(option.rect.height() - 4, metrics.height() + 2)
        pill = QRectF(option.rect.right() - width - 4, option.rect.center().y() - height / 2 + 0.5, width, height)
        narrowed = type(option)(option)
        narrowed.rect = option.rect.adjusted(0, 0, -(width + 8), 0)
        super().paint(painter, narrowed, index)
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(255, 255, 255, 28))
        painter.drawRoundedRect(pill, height / 2, height / 2)
        painter.setPen(QColor("#aeb4bf"))
        painter.drawText(pill, Qt.AlignCenter, text)
        painter.restore()


class LibraryTree(QTreeView):
    """The library's tree: its own drag (no row removal by Qt), drops done after the event, keys."""

    def __init__(self, panel: "LibraryPanel") -> None:
        super().__init__(panel)
        self.panel = panel
        self.setHeaderHidden(True)
        self.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDropIndicatorShown(True)
        self.setDragDropMode(QAbstractItemView.DragDrop)
        self.setDefaultDropAction(Qt.MoveAction)
        self.setEditTriggers(QAbstractItemView.EditKeyPressed)
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.setUniformRowHeights(True)
        self.setIndentation(14)
        self.setIconSize(QSize(14, 14))
        self.setItemDelegate(BadgeDelegate(self))
        self.setAnimated(False)

    def drawBranches(self, painter: QPainter, rect: Any, index: Any) -> None:  # noqa: N802
        """Our own chevrons (the dark theme hides Qt's)."""
        if self.selectionModel().isSelected(index):
            painter.fillRect(rect, QColor("#1a3457"))
        if not self.model().hasChildren(index):
            return
        size = 4.0
        cx = rect.right() - self.indentation() / 2.0
        cy = rect.center().y()
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor("#8a93a3"))
        if self.isExpanded(index):
            points = [QPointF(cx - size, cy - size / 2), QPointF(cx + size, cy - size / 2), QPointF(cx, cy + size / 2 + 1)]
        else:
            points = [QPointF(cx - size / 2, cy - size), QPointF(cx - size / 2, cy + size), QPointF(cx + size / 2 + 1, cy)]
        painter.drawPolygon(QPolygonF(points))
        painter.restore()

    def startDrag(self, supported_actions: Any) -> None:  # noqa: N802
        nodes = [n for n in self.panel.selected_nodes() if n.kind in ("board", "bin")]
        if not nodes:
            return
        drag = QDrag(self)
        drag.setMimeData(self.model().mime_for(nodes))
        label = nodes[0].row.get("name", "") if len(nodes) == 1 else _plural(len(nodes), "item")
        drag.setPixmap(_drag_pixmap(self, label))
        drag.exec(Qt.MoveAction | Qt.CopyAction, Qt.MoveAction)

    def _drop_target(self, event: Any) -> tuple | None:
        index = self.indexAt(event.position().toPoint())
        indicator = self.dropIndicatorPosition()
        model: LibraryModel = self.model()
        if not index.isValid() or indicator == QAbstractItemView.OnViewport:
            node = model.root
        elif indicator == QAbstractItemView.OnItem:
            node = model.node(index)
        else:
            node = model.node(index).parent or model.root
        return model.target_of(node)

    def dragMoveEvent(self, event: Any) -> None:  # noqa: N802
        super().dragMoveEvent(event)
        if event.isAccepted() and library_items(event.mimeData()) and event.dropAction() == Qt.CopyAction:
            items = library_items(event.mimeData())
            if not any(i["kind"] == "board" for i in items):
                event.setDropAction(Qt.MoveAction)  # bins are never cloned

    def dropEvent(self, event: Any) -> None:  # noqa: N802
        target = self._drop_target(event)
        model: LibraryModel = self.model()
        source = event.mimeData()
        if target is None or not model.writable():
            event.ignore()
            return
        mime = _copy_mime(source)
        action = event.dropAction()
        event.setDropAction(action)
        event.accept()
        # After the event: the drop reloads the tree, which would delete rows Qt is still using.
        QTimer.singleShot(0, lambda: model.drop(mime, action, target))

    def event(self, event: QEvent) -> bool:
        if event.type() == QEvent.ShortcutOverride and self.state() != QAbstractItemView.EditingState:
            if self.panel.owns_key(event):
                event.accept()
                return True
        return super().event(event)

    def keyPressEvent(self, event: Any) -> None:  # noqa: N802
        if self.state() != QAbstractItemView.EditingState and self.panel.key(event):
            event.accept()
            return
        super().keyPressEvent(event)


def _copy_mime(source: Any) -> Any:
    from PySide6.QtCore import QMimeData

    mime = QMimeData()
    for fmt in source.formats():
        mime.setData(fmt, source.data(fmt))
    if source.hasUrls():
        mime.setUrls(source.urls())
    return mime


def _drag_pixmap(widget: QWidget, label: str) -> QPixmap:
    metrics = widget.fontMetrics()
    pixmap = QPixmap(metrics.horizontalAdvance(label) + 16, metrics.height() + 8)
    pixmap.fill(Qt.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.setPen(QColor("#3d8ef0"))
    painter.setBrush(QColor(26, 52, 87, 220))
    painter.drawRoundedRect(QRectF(pixmap.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 4, 4)
    painter.setPen(QColor("#d5e8ff"))
    painter.drawText(pixmap.rect(), Qt.AlignCenter, label)
    painter.end()
    return pixmap


# ---- The detail strip ----------------------------------------------------------------------------------

class DetailStrip(QFrame):
    """The selected board: thumbnail, name, file, state (missing / not stamped) and its bins."""

    def __init__(self, panel: "LibraryPanel") -> None:
        super().__init__(panel)
        self.panel = panel
        self.board_id: str | None = None
        self.setObjectName("libraryDetail")
        self.setStyleSheet("#libraryDetail { border-top: 1px solid #2e3240; }"
                           "#libraryDetailName { color: #e6e9ef; font-weight: bold; }"
                           "#libraryDetailPath, #libraryDetailBins { color: #8a93a3; font-size: 11px; }")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 4)
        layout.setSpacing(3)
        self.thumb = QLabel(self)
        self.thumb.setFixedSize(THUMB)
        self.thumb.setAlignment(Qt.AlignCenter)
        layout.addWidget(self.thumb, 0, Qt.AlignHCenter)
        self.name = QLabel(self)
        self.name.setObjectName("libraryDetailName")
        self.name.setWordWrap(True)
        layout.addWidget(self.name)
        self.path = QLabel(self)
        self.path.setObjectName("libraryDetailPath")
        self.path.setWordWrap(True)
        self.path.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(self.path)
        state = QHBoxLayout()
        state.setContentsMargins(0, 0, 0, 0)
        self.state = QLabel(self)
        self.state.setWordWrap(True)
        state.addWidget(self.state, 1)
        self.locate_button = QPushButton("Locate…", self)
        self.locate_button.setToolTip("Look for the board in a folder (by the id inside its file)")
        self.locate_button.clicked.connect(lambda: self.board_id and self.panel.locate([self.board_id]))
        state.addWidget(self.locate_button, 0, Qt.AlignTop)
        layout.addLayout(state)
        self.bins = QLabel(self)
        self.bins.setObjectName("libraryDetailBins")
        self.bins.setWordWrap(True)
        layout.addWidget(self.bins)
        self.show_nodes([])

    def show_nodes(self, nodes: list[Node]) -> None:
        boards = list(dict.fromkeys(n.id for n in nodes if n.kind == "board"))
        if len(boards) != 1:
            self.board_id = None
            self.setVisible(len(boards) > 1)
            if len(boards) > 1:
                self.thumb.hide()
                self.name.setText(f"{len(boards)} boards selected")
                for label in (self.path, self.state, self.bins):
                    label.clear()
                self.locate_button.hide()
            return
        self.board_id = boards[0]
        try:
            info = self.panel.api.board_info(self.board_id)
        except (LibraryError, CommandError):
            self.setVisible(False)
            return
        self.setVisible(True)
        self.thumb.show()
        file = info.get("file")
        self.thumb.setPixmap(self._pixmap(self.panel.lib.thumbnail(self.board_id, file if info["exists"] else None)))
        self.name.setText(info.get("name") or "(unnamed)")
        self.path.setText(file or info.get("path", ""))
        missing = not info["exists"]
        if missing:
            self.state.setText("Missing: the file isn't where the library last saw it.")
            self.state.setStyleSheet("color: #e07070;")
        elif not info.get("stamped"):
            self.state.setText("Not stamped yet: open and save it to make it move-proof.")
            self.state.setStyleSheet("color: #e0b341;")
        else:
            self.state.clear()
        self.state.setVisible(bool(self.state.text()))
        self.locate_button.setVisible(missing)
        self.locate_button.setEnabled(not self.panel.read_only())
        names = []
        for bin_id in info.get("bins", []):
            row = self.panel.api.store.get_bin(bin_id)
            if row is not None:
                names.append(row["name"])
        self.bins.setText(("In " + ", ".join(names)) if names else "In Unsorted")

    def _pixmap(self, data: bytes | None) -> QPixmap:
        ratio = self.devicePixelRatioF()
        pixmap = QPixmap(THUMB * ratio)
        pixmap.setDevicePixelRatio(ratio)
        pixmap.fill(QColor(14, 16, 20))
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
        image = QImage()
        if data and image.loadFromData(data) and not image.isNull():
            scaled = image.scaled(THUMB * ratio, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            scaled.setDevicePixelRatio(ratio)
            painter.drawImage(QPointF((THUMB.width() - scaled.width() / ratio) / 2,
                                      (THUMB.height() - scaled.height() / ratio) / 2), scaled)
        else:
            painter.setPen(QColor("#5c6370"))
            painter.drawText(0, 0, THUMB.width(), THUMB.height(), Qt.AlignCenter, "No preview")
        painter.end()
        return pixmap


# ---- The panel ---------------------------------------------------------------------------------------

class LibraryPanel(QWidget):
    def __init__(self, lib: "LibraryUi") -> None:
        super().__init__()
        self.lib = lib
        self.ui = lib.ui
        self.api = lib.api
        self._syncing = False
        self._reload_pending = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(4)
        self.banner = QLabel(READ_ONLY_TEXT, self)
        self.banner.setObjectName("libraryReadOnly")
        self.banner.setWordWrap(True)
        self.banner.setStyleSheet("#libraryReadOnly { background: rgba(224, 179, 65, 40); color: #e0b341;"
                                  " border: 1px solid #8a6d22; border-radius: 4px; padding: 4px 6px; }")
        self.banner.hide()
        layout.addWidget(self.banner)
        self.message = QLabel(self)
        self.message.setWordWrap(True)
        self.message.setStyleSheet("color: #8a93a3;")
        self.message.hide()
        layout.addWidget(self.message)
        self.model = LibraryModel(self.api, on_error=lib.error, on_info=lib.info, parent=self)
        self.tree = LibraryTree(self)
        self.tree.setModel(self.model)
        self.tree.selectionModel().selectionChanged.connect(self._selection_changed)
        self.tree.doubleClicked.connect(self._double_clicked)
        self.tree.customContextMenuRequested.connect(self._context_menu)
        self.tree.expanded.connect(self._expanded)
        self.tree.verticalScrollBar().valueChanged.connect(lambda _v: self.fetch_visible())
        self.detail = DetailStrip(self)
        # The detail strip under the tree, its height adjustable (a short sidebar keeps the tree usable).
        self.splitter = QSplitter(Qt.Vertical, self)
        self.splitter.addWidget(self.tree)
        self.splitter.addWidget(self.detail)
        self.splitter.setStretchFactor(0, 1)
        self.splitter.setStretchFactor(1, 0)
        self.splitter.setCollapsible(0, False)
        layout.addWidget(self.splitter, 1)
        self._sync_state()

    # ---- State -----------------------------------------------------------------------------

    def read_only(self) -> bool:
        try:
            return bool(self.api.read_only)
        except CommandError:
            return True

    def _sync_state(self) -> None:
        store = self.model.store()
        self.banner.setVisible(store is not None and store.read_only)
        if store is None:
            self.message.setText(f"The board library isn't available: {self.model.error}")
        self.message.setVisible(store is None)
        writable = store is not None and not store.read_only
        self.tree.setAcceptDrops(writable)
        self.tree.setEditTriggers(QAbstractItemView.EditKeyPressed if writable else QAbstractItemView.NoEditTriggers)

    def schedule_reload(self) -> None:
        if not self._reload_pending:
            self._reload_pending = True
            QTimer.singleShot(0, self.reload)

    def save_state(self) -> dict[str, Any]:
        model = self.model
        expanded, loaded = set(), {}
        for node in model.walk():
            if node.kind != "board" and self.tree.isExpanded(model.index_of(node)):
                expanded.add(node.key)
                loaded[node.key] = node.boards()
        current = self.tree.currentIndex()
        return {"expanded": expanded, "loaded": loaded, "selected": [n.key for n in self.selected_nodes()],
                "current": model.node(current).key if current.isValid() else None,
                "scroll": self.tree.verticalScrollBar().value()}

    def restore_state(self, state: dict[str, Any]) -> None:
        model = self.model

        def visit(parent: Node) -> None:
            for child in list(parent.children):
                if child.key not in state["expanded"]:
                    continue
                index = model.index_of(child)
                if model.canFetchMore(index) and not child.loaded:
                    model.fetchMore(index)
                while child.boards() < state["loaded"].get(child.key, 0) and model.canFetchMore(index):
                    model.fetchMore(index)
                self.tree.expand(index)
                visit(child)

        visit(model.root)
        self._select_keys(state["selected"], state.get("current"), scroll=False)
        self.tree.verticalScrollBar().setValue(state["scroll"])

    def reload(self) -> None:
        """Read the store again, keeping what was expanded, loaded, selected and scrolled to."""
        self._reload_pending = False
        state = self.save_state()
        self._syncing = True
        try:
            self.model.reload()
            self.restore_state(state)
        finally:
            self._syncing = False
        self._sync_state()
        self.detail.show_nodes(self.selected_nodes())

    def showEvent(self, event: Any) -> None:  # noqa: N802
        super().showEvent(event)
        self.lib.checker.start()

    # ---- Selection -------------------------------------------------------------------------

    def selected_nodes(self) -> list[Node]:
        rows = sorted(self.tree.selectionModel().selectedRows(), key=lambda i: self.tree.visualRect(i).top())
        return [self.model.node(i) for i in rows]

    def selected_board_ids(self) -> list[str]:
        return list(dict.fromkeys(n.id for n in self.selected_nodes() if n.kind == "board"))

    def _selection_changed(self, *_args: Any) -> None:
        nodes = self.selected_nodes()
        if not self._syncing:
            try:
                self.api.select([n.id for n in nodes if n.kind == "board"])
            except CommandError:
                pass
        self.detail.show_nodes(nodes)

    def _select_keys(self, keys: list[tuple], current: tuple | None = None, scroll: bool = True) -> None:
        from PySide6.QtCore import QItemSelection, QItemSelectionModel

        wanted = set(keys)
        selection = QItemSelection()
        first = None
        for node in self.model.walk():
            if node.key in wanted:
                index = self.model.index_of(node)
                selection.select(index, index)
                if first is None or node.key == current:
                    first = index
        model = self.tree.selectionModel()
        model.select(selection, QItemSelectionModel.ClearAndSelect | QItemSelectionModel.Rows)
        if first is not None:
            model.setCurrentIndex(first, QItemSelectionModel.NoUpdate)
            if scroll:
                self.tree.scrollTo(first)

    def select_boards(self, ids: list[str]) -> None:
        """Select every loaded row of these boards (clones too), without telling the library back."""
        wanted = set(ids)
        if set(self.selected_board_ids()) == wanted:
            return
        self._syncing = True
        try:
            self._select_keys([n.key for n in self.model.walk() if n.kind == "board" and n.id in wanted])
        finally:
            self._syncing = False
        self.detail.show_nodes(self.selected_nodes())

    def reveal(self, board_id: str) -> bool:
        """Expand the way to the board (its first bin, else Unsorted / Older / Missing), select it."""
        model, store = self.model, self.model.store()
        if store is None or store.get_board(board_id) is None:
            return False
        chain: list[tuple] = []
        bins = store.bins_of(board_id)
        if bins:
            bin_id: str | None = bins[0]
            while bin_id is not None:
                chain.insert(0, ("bin", bin_id))
                row = store.get_bin(bin_id)
                bin_id = row["parent"] if row is not None else None
        else:
            row = store.get_board(board_id)
            if row["missing"]:
                chain = [("missing", None)]
            else:
                chain = [("unsorted", None)]
        targets = [chain]
        if chain == [("unsorted", None)]:
            targets.append([("unsorted", None), ("older", None)])
        for path in targets:
            node: Node = model.root
            for key in path:
                found = next((c for c in node.children if c.key == key), None)
                if found is None:
                    break
                node = found
                index = model.index_of(node)
                if not node.loaded:
                    model.fetchMore(index)
                self.tree.expand(index)
            else:
                index = model.index_of(node)
                while True:
                    hit = next((c for c in node.children if c.kind == "board" and c.id == board_id), None)
                    if hit is not None:
                        self._syncing = True
                        try:
                            self._select_keys([hit.key])
                        finally:
                            self._syncing = False
                        self.detail.show_nodes(self.selected_nodes())
                        self.api.select([board_id])
                        return True
                    if not model.canFetchMore(index):
                        break
                    model.fetchMore(index)
        return False

    # ---- Lazy pages ------------------------------------------------------------------------

    def _expanded(self, index: Any) -> None:
        if self.model.canFetchMore(index) and not self.model.node(index).loaded:
            self.model.fetchMore(index)
        QTimer.singleShot(0, self.fetch_visible)

    def fetch_visible(self) -> None:
        """Load the next page of Unsorted / Older once its last loaded row scrolls into view."""
        height = self.tree.viewport().height()
        for kind in ("unsorted", "older"):
            node = self.model.top(kind)
            if node is None or not node.children:
                continue
            index = self.model.index_of(node)
            if not index.isValid() or not self.tree.isExpanded(index) or not self.model.canFetchMore(index):
                continue
            last = self.model.index_of(node.children[-1])
            if self.tree.visualRect(last).top() < height:
                self.model.fetchMore(index)

    # ---- Keys ------------------------------------------------------------------------------

    KEYS = (QKeySequence.Undo, QKeySequence.Delete)

    def owns_key(self, event: Any) -> bool:
        """Keys the tree takes before the window's shortcuts (so Ctrl+Z undoes a library change
        here, not the board's)."""
        return any(event.matches(k) for k in self.KEYS) or event.key() in (Qt.Key_F2, Qt.Key_Return, Qt.Key_Enter)

    def key(self, event: Any) -> bool:
        nodes = self.selected_nodes()
        if event.matches(QKeySequence.Undo):
            self.undo()
            return True
        if event.matches(QKeySequence.Delete):
            self.remove_selected()
            return True
        if event.key() == Qt.Key_F2:
            current = self.tree.currentIndex()
            if current.isValid() and self.model.flags(current) & Qt.ItemIsEditable:
                self.tree.edit(current)
            return True
        if event.key() in (Qt.Key_Return, Qt.Key_Enter):
            boards = [n for n in nodes if n.kind == "board"]
            if boards:
                self.open_board(boards[0].id)
            return True
        return False

    # ---- Actions ---------------------------------------------------------------------------

    def run(self, command: str, *args: Any) -> Any:
        return self.ui.app.run_command(command, *args)

    def _double_clicked(self, index: Any) -> None:
        node = self.model.node(index)
        if node.kind == "board":
            board_id = node.id
            QTimer.singleShot(0, lambda: self.open_board(board_id))  # after the click (opening rebuilds)
        elif node.kind == "bin" and self.model.flags(index) & Qt.ItemIsEditable:
            self.tree.edit(index)

    def open_board(self, board_id: str) -> None:
        self.run("library.open", board_id)

    def import_board(self, board_id: str) -> None:
        self.run("library.import_into", board_id)

    def reveal_file(self, board_id: str) -> None:
        row = self.api.store.get_board(board_id) or {}
        file = self.api.resolve(row.get("path", ""))
        folder = file.parent if file is not None else None
        if folder is None or not folder.is_dir():
            self.lib.error(f"The folder of '{row.get('name', board_id)}' isn't there")
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    def locate(self, board_ids: list[str] | None) -> dict[str, Any] | None:
        folder = QFileDialog.getExistingDirectory(self.window(), "Locate Boards: look in which folder?")
        if not folder:
            return None
        result = self.run("library.locate", folder, board_ids)
        if result is not None:
            found, lost = len(result["found"]), len(result["not_found"]) + len(result["ambiguous"])
            self.lib.info(f"Found {_plural(found, 'board')}" + (f", {lost} still missing" if lost else ""))
        return result

    def rename(self, node: Node) -> None:
        index = self.model.index_of(node)
        if index.isValid():
            self.tree.setCurrentIndex(index)
            self.tree.edit(index)

    def new_bin(self, parent: str | None = None) -> str | None:
        name = self.run("ui.prompt_dialog", "Name:", "New Sub-bin" if parent else "New Bin", "")
        if not name or not name.strip():
            return None
        bin_id = self.run("library.bin_new", name.strip(), parent)
        if bin_id:
            self.reload()
            node = self.model.find(("bin", bin_id))
            if node is None and parent is not None:  # inside a folded parent: open it
                parent_node = self.model.find(("bin", parent))
                if parent_node is not None:
                    index = self.model.index_of(parent_node)
                    self.model.fetchMore(index)
                    self.tree.expand(index)
                    node = self.model.find(("bin", bin_id))
            if node is not None:
                self._select_keys([node.key])
        return bin_id

    def delete_bins(self, bin_ids: list[str], ask: bool = True) -> None:
        store = self.api.store
        counts = store.bin_counts()
        if ask and any(any(counts.get(b, (0, 0))) for b in bin_ids):
            names = ", ".join(f"'{(store.get_bin(b) or {}).get('name', '')}'" for b in bin_ids)
            if not self.run("ui.confirm_dialog",
                            f"Delete {names} and everything filed in it?\n\nThe boards stay in the library: boards "
                            "in no other bin go back to Unsorted. No file is deleted, and the bin can be "
                            "restored from Recently Removed for 30 days (or Ctrl+Z here).",
                            "Delete Bin"):
                return
        self._batch("Delete bin", lambda s: [s.delete_bin(b) for b in bin_ids if s.get_bin(b) is not None])

    def unplace(self, nodes: list[Node]) -> None:
        pairs = [(n.id, n.source_bin()) for n in nodes if n.kind == "board" and n.source_bin()]
        self._batch("Remove from bin", lambda s: [s.unplace(b, bin_id) for b, bin_id in pairs])

    def remove_boards(self, board_ids: list[str]) -> None:
        self._batch("Remove board", lambda s: [s.remove_board(b) for b in board_ids if s.get_board(b)])
        self.lib.info(f"Removed {_plural(len(board_ids), 'board')} from the library (the files stay)")

    def dismiss(self, board_ids: list[str]) -> None:
        self._batch("Dismiss board", lambda s: [s.dismiss(b) for b in board_ids if s.get_board(b)])

    def remove_selected(self) -> None:
        nodes = self.selected_nodes()
        if self.read_only():
            return
        bins = [n.id for n in nodes if n.kind == "bin"]
        if bins:
            self.delete_bins(bins)
        elif any(n.kind == "board" and n.source_bin() for n in nodes):
            self.unplace(nodes)

    def _batch(self, label: str, work: Callable[[Any], Any]) -> None:
        try:
            store = self.api.store
            with store.batch(label):
                work(store)
        except (LibraryError, CommandError) as exc:
            self.lib.error(str(exc))

    def undo(self) -> None:
        label = self.run("library.undo")
        self.ui.status(f"Library: undid {label}" if label else "Library: nothing to undo")

    def set_favourites(self, bin_id: str | None) -> None:
        self.ui.settings.setValue("favourites_bin", bin_id or "")
        start = self.ui.service("start_panel")
        for panel in list(start.panels.values()) if start is not None else ():
            if not panel.isHidden():
                panel.reload()

    # ---- Context menu ----------------------------------------------------------------------

    def _context_menu(self, pos: Any) -> None:
        index = self.tree.indexAt(pos)
        if index.isValid() and not self.tree.selectionModel().isSelected(index):
            self.tree.setCurrentIndex(index)
        nodes = self.selected_nodes() if index.isValid() else []
        self.build_menu(nodes).exec(self.tree.viewport().mapToGlobal(pos))

    def build_menu(self, nodes: list[Node]) -> QMenu:
        menu = QMenu(self)
        writable = not self.read_only()
        boards = [n for n in nodes if n.kind == "board"]
        board_ids = list(dict.fromkeys(n.id for n in boards))
        bins = [n for n in nodes if n.kind == "bin"]
        virtual = [n for n in nodes if n.kind in ("unsorted", "older", "missing")]

        def add(text: str, slot: Callable[[], Any], enabled: bool = True) -> Any:
            action = menu.addAction(text, slot)
            action.setEnabled(enabled)
            return action

        if boards:
            first = boards[0]
            add("Open", lambda: self.open_board(first.id)).setEnabled(not first.row.get("missing"))
            add("Import into Board", lambda: self.import_board(first.id), not first.row.get("missing"))
            add("Reveal in File Manager", lambda: self.reveal_file(first.id))
            missing = [b for b in board_ids if any(n.id == b and n.row.get("missing") for n in boards)]
            if missing:
                add("Locate…", lambda: self.locate(missing), writable)
            menu.addSeparator()
            add("Rename", lambda: self.rename(first), writable and len(boards) == 1)
            if any(n.source_bin() for n in boards):
                add("Remove from Bin", lambda: self.unplace(boards), writable)
            add("Remove from Library", lambda: self.remove_boards(board_ids), writable)
            if all(n.parent is not None and n.parent.kind in ("unsorted", "older") for n in boards):
                add("Dismiss", lambda: self.dismiss(board_ids), writable).setToolTip(
                    "Remove from the library and don't add it again when it is saved")
        if bins:
            if boards:
                menu.addSeparator()
            first_bin = bins[0]
            add("New Sub-bin…", lambda: self.new_bin(first_bin.id), writable)
            add("Rename", lambda: self.rename(first_bin), writable and len(bins) == 1)
            add("Delete Bin", lambda: self.delete_bins([n.id for n in bins]), writable)
            favourite = str(self.ui.settings.value("favourites_bin", "") or "")
            shown = favourite == first_bin.id
            action = add("Show on Start Panel", lambda: self.set_favourites(None if shown else first_bin.id))
            action.setCheckable(True)
            action.setChecked(shown)
        if any(n.kind == "missing" for n in virtual):
            add("Locate Missing Boards…", lambda: self.locate(None), writable)
        if not boards and not bins:
            add("New Bin…", lambda: self.new_bin(None), writable)
        for hook in list(self.lib.menu_hooks):  # phase 3: colour, icon, tags, notes, smart bins
            try:
                hook(menu, nodes)
            except Exception:  # noqa: BLE001
                log.exception("A library menu hook failed")
        menu.addSeparator()
        label = None
        try:
            label = self.api.store.undo_label()
        except CommandError:
            pass
        add(f"Undo {label}" if label else "Undo", self.undo, writable and bool(label)).setShortcut(QKeySequence.Undo)
        return menu


# ---- Background missing check ----------------------------------------------------------------------------

class MissingChecker(QObject):
    """Runs :func:`find_missing` on a worker thread and writes what changed on the UI thread."""

    done = Signal(object)

    def __init__(self, api: Any, every: float = CHECK_EVERY, timeout: float = FOLDER_TIMEOUT) -> None:
        super().__init__()
        self.api = api
        self.every = every
        self.timeout = timeout
        self.last = 0.0
        self.running = False
        self.disposed = False
        self.done.connect(self._apply)

    def _job(self) -> tuple[Path, Callable[[str], Path | None]] | None:
        try:
            store = self.api.store
        except CommandError:
            return None
        roots = dict(self.api.session.links.roots())
        return store.path, unroot_with(roots)

    def start(self, force: bool = False) -> bool:
        """Check in the background (at most once every ``every`` seconds unless ``force``)."""
        if self.running or self.disposed or (not force and time.monotonic() - self.last < self.every):
            return False
        job = self._job()
        if job is None:
            return False
        self.running = True
        self.last = time.monotonic()
        threading.Thread(target=self._work, args=job, daemon=True, name="library-missing-check").start()
        return True

    def _work(self, db_path: Path, unroot: Callable[[str], Path | None]) -> None:
        try:
            result = find_missing(db_path, unroot, self.timeout)
        except Exception:  # noqa: BLE001
            log.exception("The library's missing check failed")
            result = {}
        try:
            self.done.emit(result)
        except RuntimeError:  # the plugin went away meanwhile
            pass

    def run_now(self) -> dict[str, bool]:
        """The same check on this thread (tests, a manual refresh)."""
        job = self._job()
        result = find_missing(job[0], job[1], self.timeout) if job is not None else {}
        self._apply(result)
        return result

    @Slot(object)
    def _apply(self, result: dict[str, bool]) -> None:
        self.running = False
        if self.disposed or not result or self.api.closed or not self.api.is_open:
            return
        store = self.api.store
        if store.read_only:
            return
        try:
            with store.batch("Missing check", undoable=False):
                for board_id, missing in result.items():
                    if store.get_board(board_id) is not None:
                        store.touch(board_id, missing=missing)
        except LibraryError:
            log.exception("The library's missing check couldn't be saved")


# ---- The plugin's UI -------------------------------------------------------------------------------------

class LibraryUi:
    """What the library's UI keeps: its panels, the thumbnail cache, the missing checker, the drop menu."""

    def __init__(self, ui: Any, api: Any) -> None:
        self.ui = ui
        self.api = api
        self.panels: list[LibraryPanel] = []
        self.menu_hooks: list[Callable[[QMenu, list[Node]], None]] = []
        self.checker = MissingChecker(api)
        self._cache: LibraryCache | None = None
        self.pop_drop_menu: Callable[[Any, QPointF, list[str]], Any] = self._pop_drop_menu

    def error(self, text: str) -> None:
        self.ui.toast(text, RED, 6000)

    def info(self, text: str) -> None:
        self.ui.toast(text)

    def thumbnail(self, board_id: str, file: str | None) -> bytes | None:
        if file is None:
            return None
        if self._cache is None:
            folder = self.api.folder()
            if folder is None:
                return None
            self._cache = LibraryCache(folder)
        return self._cache.thumbnail(board_id, file)

    def dispose(self) -> None:
        self.checker.disposed = True
        if self._cache is not None:
            self._cache.close()

    # ---- Panels ----------------------------------------------------------------------------

    def changed(self, _event: Any = None) -> None:
        for panel in list(self.panels):
            panel.schedule_reload()

    def selection(self, event: Any) -> None:
        ids = list((event.payload or {}).get("ids", []))
        for panel in list(self.panels):
            panel.select_boards(ids)

    def show_board(self, ref: str) -> bool:
        """Open the panel and select the board (by id or file path)."""
        try:
            board_id = self.api.board_id(ref)
        except (LibraryError, CommandError) as exc:
            self.error(str(exc))
            return False
        if not self.ui.app.panels.is_shown("library"):
            self.ui.app.run_command("panels.toggle", "library")
        self.api.select([board_id])
        return any([panel.reveal(board_id) for panel in list(self.panels)])

    # ---- Drop on a canvas --------------------------------------------------------------------

    def board_file(self, board_id: str) -> Path | None:
        row = self.api.store.get_board(board_id) or {}
        file = self.api.resolve(row.get("path", "")) if row else None
        return file if file is not None and file.is_file() else None

    def drop_actions(self, ids: list[str]) -> list[tuple[str, str]]:
        """``(key, label)`` of the drop menu: open, import, and template for a template board."""
        actions = [("open", "Open"), ("import", "Import Here")]
        if len(ids) == 1 and has_template(self.board_file(ids[0])) and \
                self.ui.session.commands.exists("templates.instantiate"):
            actions.append(("template", "Apply as Template"))
        return actions

    def build_drop_menu(self, ids: list[str], scene_pos: QPointF) -> QMenu:
        menu = QMenu(self.ui.app.main_window())
        for key, label in self.drop_actions(ids):
            action = menu.addAction(label, lambda k=key: self.drop_action(k, ids, scene_pos))
            action.setData(key)
            if key == "open":
                menu.setDefaultAction(action)
        return menu

    def _pop_drop_menu(self, _view: Any, scene_pos: QPointF, ids: list[str]) -> Any:
        menu = self.build_drop_menu(ids, scene_pos)
        menu.setActiveAction(menu.defaultAction())  # Enter opens; Escape cancels
        return menu.exec(QCursor.pos())

    def drop_action(self, key: str, ids: list[str], scene_pos: QPointF) -> Any:
        run = self.ui.app.run_command
        if key == "open":
            return run("library.open", ids[0])
        if key == "import":
            return run("library.import_at", ids, scene_pos.x(), scene_pos.y())
        if key == "template":
            return run("library.apply_template_at", ids[0], scene_pos.x(), scene_pos.y())
        return None

    def ingest_accepts(self, mime: Any) -> bool:
        return bool(library_items(mime))

    def ingest_describe(self, mime: Any) -> str | None:
        boards = [i for i in library_items(mime) if i["kind"] == "board"]
        if not boards:
            return None
        name = boards[0].get("name") or "board"
        return f"Drop to open or import {name}" if len(boards) == 1 else f"Drop to import {len(boards)} boards"

    def ingest(self, view: Any, scene_pos: QPointF, mime: Any) -> Any:
        items = library_items(mime)
        if not items:
            return None
        ids = [i["id"] for i in items if i["kind"] == "board"]
        if ids:
            pos = QPointF(scene_pos)
            # After the drop: no menu runs inside the drag-and-drop loop.
            QTimer.singleShot(0, lambda: self.pop_drop_menu(view, pos, ids))
        return "handled"  # bins (or nothing usable): taken, so the text is never pasted as a note


def center_on(ui: Any, roots: list[str], x: float, y: float) -> None:
    """Move new top-level nodes (as one group) so their bounds are centred on (x, y)."""
    canvas, session = ui.canvas, ui.session
    canvas.refresh(force=True)
    items = [i for i in (canvas.item(n) for n in roots) if i is not None and getattr(i, "is_content", False)]
    bounds = canvas.scene_bounds(items)
    if bounds.isNull():
        return
    dx, dy = x - bounds.center().x(), y - bounds.center().y()
    for name in roots:
        node = session.scene.get_node(name)
        if "translate" in node.attrs:
            session.run("set_transform", name, translate=[dx, dy], relative=True, world_space=True)


def favourite_cards(ui: Any, api: Any) -> tuple[str, list[str]] | None:
    """The Start panel's Favourites row: the board files in the ``favourites_bin`` bin."""
    bin_id = str(ui.settings.value("favourites_bin", "") or "").strip()
    if not bin_id:
        return None
    try:
        store = api.store
        row = store.get_bin(bin_id)
        boards = store.children(row["id"])["boards"] if row is not None else []
    except (LibraryError, CommandError):
        return None
    if row is None:
        return None
    files = []
    for board in boards:
        file = api.resolve(board["path"])
        if file is not None and file.is_file():
            files.append(str(file.resolve()))
    return (f"Favourites · {row['name']}", files) if files else None


def activate_library_ui(ui: Any, api: Any) -> LibraryUi:
    lib = LibraryUi(ui, api)
    ui.track(lib.dispose)
    ui.provide_service("library_ui", lib)

    def make_panel(_parent: Any = None) -> LibraryPanel:
        panel = LibraryPanel(lib)
        lib.panels.append(panel)
        return panel

    def dispose_panel(panel: QWidget) -> None:
        if panel in lib.panels:
            lib.panels.remove(panel)

    ui.panel(PanelType(id="library", title="Library", icon="folder", color="#c9a86a", factory=make_panel,
                       dispose=dispose_panel, order=34, default_mode="hidden", popup_keys=("Alt+B",),
                       popup_size=(340, 520), float_size=(320, 500), stretch=2,
                       keywords="library board boards bins unsorted inbox favourites missing organise"))
    ui.on("library.changed", lib.changed)
    ui.on("library.selection", lib.selection)

    # ---- Canvas drops and their commands -----------------------------------------------------

    def import_at(boards: list[str] | str, x: float | None = None, y: float | None = None) -> list[str]:
        """Import library boards into the open board (one undo step), centred on (x, y) when given."""
        roots: list[str] = []
        for ref in [boards] if isinstance(boards, str) else list(boards):
            file = lib.board_file(api.board_id(ref))
            if file is None:
                raise CommandError(f"The board '{ref}' is missing: its file isn't there")
            roots += ui.session.run("import_scene", file.as_posix())
        if roots and x is not None and y is not None:
            center_on(ui, roots, float(x), float(y))
        ui.session.selection.set(roots)
        return roots

    def apply_template_at(board: str, x: float | None = None, y: float | None = None) -> list[str]:
        """Add a library board's template to the open board (templates.instantiate), centred on (x, y)."""
        file = lib.board_file(api.board_id(board))
        if file is None:
            raise CommandError(f"The board '{board}' is missing: its file isn't there")
        roots = ui.session.run("templates.instantiate", file.as_posix())
        if roots and x is not None and y is not None:
            center_on(ui, roots, float(x), float(y))
        ui.session.selection.set(roots)
        return roots

    ui.command("import_at", import_at, label="Import board")
    ui.command("apply_template_at", apply_template_at, label="Apply template")
    ui.command("show_board", lib.show_board, undoable=False, echo=False)
    ui.contribute("ingest.handlers", IngestHandler("library.board", -10, lib.ingest_accepts, lib.ingest_describe,
                                                   lib.ingest), order=-10)

    # ---- Links to the Files and Start panels (their extension points) ------------------------

    def files_row_menu(menu: QMenu, path: str) -> None:
        try:
            known = api.store.find_board_by_path(api.stored(path)) is not None
        except (LibraryError, CommandError):
            return
        menu.addSeparator()
        if known:
            menu.addAction("Show in Library", lambda: lib.show_board(path))
        else:
            menu.addAction("Add to Library", lambda: ui.app.run_command("library.add", path))

    ui.contribute("files.row_menu", files_row_menu)
    ui.contribute("start.card_rows", lambda: favourite_cards(ui, api))

    ui.action("library.show_panel", "panels.toggle", "Board Library", args=("library",), icon="folder",
              category="Window", keywords="library boards bins unsorted inbox panel")
    ui.action("library.undo_change", "library.undo", "Undo Library Change", category="File",
              keywords="library undo bin move", enabled=lambda: api.is_open and not api.closed)
    ui.menu("canvas", "library.show_panel", path="File", group="file.snapshots", order=2)

    QTimer.singleShot(0, lambda: lib.checker.start(force=True))  # at startup, in the background
    return lib
