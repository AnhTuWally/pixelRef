"""The Library panel's tree model: a lazy ``QAbstractItemModel`` over the library store.

Top level: the user's bins (a strict tree, by their sort order), then three virtual rows: **Unsorted**
(boards in no bin, opened in the last ``unsorted_days``), its child **Older** (the rest of them) and
**Missing** (boards whose file isn't where the library last saw it). Nothing is held that wasn't
asked for: a bin's rows are read when it is expanded, and Unsorted / Older come in pages of
``PAGE`` rows (``canFetchMore`` / ``fetchMore``).

A **smart bin** (kind ``smart``) holds the boards its search matches now (``api.smart_matches``),
in pages too; boards can't be dropped on it. With a **search** (:meth:`LibraryModel.set_query`) the
tree is a flat list of the matching boards, best first, paged at the root. A board's colour tints
its row (like clip colours); a bin's colour and icon draw its icon.

A board placed in two bins is two rows with the same board id (a clone). Every row has a stable
``key`` (its kind, id and parent's key), so the panel can keep what was expanded and selected across
a reload.

Drag and drop: ``LIBRARY_MIME`` carries the dragged rows (``{"items": [{"kind", "id", "from"}]}``);
dropping on a bin moves boards there from their source bin (Copy: places a clone), moves bins, or adds
dropped board files and folders; dropping on Unsorted takes boards out of their source bin.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Callable

from PySide6.QtCore import QAbstractItemModel, QMimeData, QModelIndex, Qt, QUrl
from PySide6.QtGui import QColor

from pixelref.plugin_api import CommandError

from .store import UNSORTED_DAYS, LibraryError

log = logging.getLogger(__name__)

LIBRARY_MIME = "application/x-pixelref-library-board"
PAGE = 200
MISSING_COLOR = QColor("#e07070")
VIRTUAL_COLOR = QColor("#aeb4bf")

KIND_ROLE = Qt.UserRole + 1
ID_ROLE = Qt.UserRole + 2
KEY_ROLE = Qt.UserRole + 3
COUNT_ROLE = Qt.UserRole + 4
ROW_ROLE = Qt.UserRole + 5
PLACE_ROLE = Qt.UserRole + 6
# Where a board's file is, and how that is shown: (icon, colour).
PLACES = {"library": ("library", "#c9a86a"), "file": ("files", "#77808f")}
PLACE_TEXT = {"library": "Kept in the library", "file": "Separate file, saved outside the library"}

VIRTUAL = ("unsorted", "older", "missing")
BIN_KINDS = ("bin", "smart")
TINT_ALPHA = 70


def bin_kind(row: dict[str, Any]) -> str:
    """The tree's kind for a bins row: ``smart`` for a smart bin, else ``bin``."""
    return "smart" if row.get("kind") == "smart" else "bin"


def is_smart(node: "Node") -> bool:
    return node.kind == "smart" or (node.kind == "bin" and node.row.get("kind") == "smart")
TITLES = {"unsorted": "Unsorted", "older": "Older", "missing": "Missing"}


class Node:
    """One row: a bin, a board (under a bin or a virtual bin) or a virtual bin."""

    __slots__ = ("kind", "id", "parent", "children", "loaded", "row", "total", "key")

    def __init__(self, kind: str, node_id: str | None = None, parent: "Node | None" = None,
                 row: dict[str, Any] | None = None) -> None:
        self.kind = kind
        self.id = node_id
        self.parent = parent
        self.children: list[Node] = []
        self.loaded = kind == "board"
        self.row = row or {}
        self.total = 0  # boards a paged virtual bin holds (all of them, loaded or not)
        parent_key = parent.key if parent is not None and parent.kind != "root" else ()
        self.key: tuple = (kind, node_id, parent_key) if kind == "board" else (kind, node_id)

    def boards(self) -> int:
        return sum(1 for c in self.children if c.kind == "board")

    def source_bin(self) -> str | None:
        """The bin a board row sits in (None: a virtual bin)."""
        return self.parent.id if self.parent is not None and self.parent.kind == "bin" else None


def local_board_files(urls: list[QUrl]) -> list[Path]:
    """Board files among dropped URLs; a folder brings every ``*.pxref`` inside it (recursively)."""
    found: dict[str, Path] = {}
    for url in urls:
        if not url.isLocalFile():
            continue
        path = Path(url.toLocalFile())
        if path.is_dir():
            try:
                files = sorted(path.rglob("*.pxref"))
            except OSError:
                continue
            for file in files:
                found.setdefault(str(file), file)
        elif path.suffix.lower() == ".pxref" and path.is_file():
            found.setdefault(str(path), path)
    return list(found.values())


def may_hold_boards(urls: list[QUrl]) -> bool:
    """A cheap look while dragging (no folder walk): a local folder or ``.pxref`` file is among them."""
    for url in urls:
        if url.isLocalFile():
            path = Path(url.toLocalFile())
            if path.suffix.lower() == ".pxref" or path.is_dir():
                return True
    return False


_ICONS: dict[tuple[str, str], Any] = {}


def _icon(name: str, color: str) -> Any:
    cached = _ICONS.get((name, color))
    if cached is None:
        from pixelref.ui.icons import icon

        cached = _ICONS[(name, color)] = icon(name, color)
    return cached


def place_pixmap(place: str, size: int) -> Any:
    """The mark for where a board's file is: books for the library's own, a sheet for a separate file."""
    cached = _ICONS.get((place, size))
    if cached is None:
        from pixelref.ui.icons import icon_pixmap

        name, color = PLACES[place]
        cached = _ICONS[(place, size)] = icon_pixmap(name, size, color)
    return cached


def library_items(mime: QMimeData) -> list[dict[str, Any]]:
    """The rows a library drag carries (``[]`` for anything else)."""
    if mime is None or not mime.hasFormat(LIBRARY_MIME):
        return []
    try:
        payload = json.loads(bytes(mime.data(LIBRARY_MIME)).decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return []
    items = payload.get("items") if isinstance(payload, dict) else None
    return [i for i in items or () if isinstance(i, dict) and i.get("kind") in ("board", "bin") and i.get("id")]


class LibraryModel(QAbstractItemModel):
    """The tree over ``api`` (the ``library`` service). ``on_error(text)`` reports refused drops."""

    def __init__(self, api: Any, on_error: Callable[[str], None] | None = None,
                 on_info: Callable[[str], None] | None = None, parent: Any = None) -> None:
        super().__init__(parent)
        self.api = api
        self._places: dict[str, str] = {}  # stored path -> PLACES key
        self.on_error = on_error or (lambda text: log.warning("%s", text))
        self.on_info = on_info or (lambda text: None)
        self.page = PAGE
        self.root = Node("root")
        self.root.loaded = True
        self.bin_counts: dict[str, tuple[int, int]] = {}
        self.error = ""
        self.query = ""
        self.results: list[str] = []  # the search's board ids, best first (all of them; rows are paged)
        self._writable = False
        self._build()

    # ---- The store -------------------------------------------------------------------------

    def store(self) -> Any:
        try:
            return self.api.store
        except CommandError as exc:
            self.error = str(exc)
            return None

    def writable(self) -> bool:
        """Whether the library takes changes (as of the last reload: asked for every row's flags)."""
        return self._writable

    def unsorted_days(self) -> float:
        try:
            return float(self.api.settings.value("unsorted_days", UNSORTED_DAYS))
        except (TypeError, ValueError):
            return float(UNSORTED_DAYS)

    def _build(self) -> None:
        self.root.children = []
        self.bin_counts = {}
        store = self.store()
        self._writable = store is not None and not store.read_only
        if store is None:
            return
        self.error = ""
        if self.query:
            try:
                self.results = self.api.search(self.query)
            except (LibraryError, CommandError) as exc:
                self.on_error(str(exc))
                self.results = []
            self.root.total = len(self.results)
            self._fetch_results()
            return
        self.bin_counts = store.bin_counts()
        for row in store.children(None)["bins"]:
            self.root.children.append(Node(bin_kind(row), row["id"], self.root, row))
        days = self.unsorted_days()
        unsorted = Node("unsorted", None, self.root)
        unsorted.total = store.unsorted_count(days)
        older = Node("older", None, unsorted)
        older.total = store.unsorted_count(days, older=True)
        unsorted.row = {"older": older}
        missing = Node("missing", None, self.root)
        missing.total = store.missing_count()
        self.root.children += [unsorted, missing]

    def reload(self) -> None:
        """Read the store again (everything folds: the panel restores what was open)."""
        self.beginResetModel()
        self._build()
        self.endResetModel()

    def set_query(self, text: str) -> None:
        """Show the boards matching ``text`` as a flat list ("" goes back to the tree)."""
        text = str(text or "").strip()
        if text == self.query:
            return
        self.query = text
        self.results = []
        self.reload()

    def _fetch_results(self) -> list[Node]:
        """The next page of search results, as rows under the root (not yet inserted)."""
        store = self.store()
        loaded = len(self.root.children)
        new = []
        for board_id in self.results[loaded:loaded + self.page]:
            row = store.get_board(board_id) if store is not None else None
            if row is not None:
                new.append(Node("board", board_id, self.root, row))
        self.root.children.extend(new)
        return new

    # ---- Navigation ------------------------------------------------------------------------

    def node(self, index: QModelIndex) -> Node:
        return index.internalPointer() if index.isValid() else self.root

    def index_of(self, node: Node) -> QModelIndex:
        if node is self.root or node.parent is None:
            return QModelIndex()
        try:
            row = node.parent.children.index(node)
        except ValueError:
            return QModelIndex()
        return self.createIndex(row, 0, node)

    def index(self, row: int, column: int, parent: QModelIndex = QModelIndex()) -> QModelIndex:  # noqa: B008
        node = self.node(parent)
        if column != 0 or not 0 <= row < len(node.children):
            return QModelIndex()
        return self.createIndex(row, 0, node.children[row])

    def parent(self, index: QModelIndex = QModelIndex()) -> QModelIndex:  # noqa: B008  (also QObject.parent())
        if not index.isValid():
            return QModelIndex()
        return self.index_of(self.node(index).parent)

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: N802, B008
        if parent.column() > 0:
            return 0
        return len(self.node(parent).children)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: N802, B008
        return 1

    def smart_total(self, node: Node) -> int:
        """How many boards a smart bin's search matches (asked once per reload)."""
        if node.total < 0 or not node.row.get("_counted"):
            try:
                node.total = self.api.smart_matches(node.id, 0)[1]
            except (LibraryError, CommandError):
                node.total = 0
            node.row["_counted"] = True
        return node.total

    def count(self, node: Node) -> int:
        """The badge: boards in a bin (direct), or everything a virtual bin holds."""
        if node.kind == "bin":
            return self.bin_counts.get(node.id, (0, 0))[1]
        if node.kind == "smart":
            return self.smart_total(node)
        if node.kind == "unsorted":
            return node.total
        if node.kind in ("older", "missing"):
            return node.total
        return 0

    def hasChildren(self, parent: QModelIndex = QModelIndex()) -> bool:  # noqa: N802, B008
        node = self.node(parent)
        if node.kind == "root":
            return bool(node.children)
        if node.loaded and not self._more(node):
            return bool(node.children)
        if node.kind == "bin":
            return any(self.bin_counts.get(node.id, (0, 0)))
        if node.kind == "smart":
            return self.smart_total(node) > 0
        if node.kind == "unsorted":
            return node.total > 0 or node.row["older"].total > 0
        return node.total > 0

    def _more(self, node: Node) -> bool:
        if node.kind == "smart":
            return node.loaded and node.boards() < node.total
        return node.kind in ("unsorted", "older") and node.boards() < node.total

    def canFetchMore(self, parent: QModelIndex) -> bool:  # noqa: N802
        node = self.node(parent)
        if node.kind == "root":
            return bool(self.query) and len(node.children) < len(self.results)
        if node.kind == "board":
            return False
        return not node.loaded or self._more(node)

    def fetchMore(self, parent: QModelIndex) -> None:  # noqa: N802
        node = self.node(parent)
        store = self.store()
        if store is None or not self.canFetchMore(parent):
            return
        new: list[Node] = []
        if node.kind == "root":
            first = len(node.children)
            page = self._fetch_results()
            del node.children[first:]
            new = page
        elif node.kind == "bin":
            try:
                rows = store.children(node.id)
            except LibraryError:
                rows = {"bins": [], "boards": []}
            new = [Node(bin_kind(r), r["id"], node, r) for r in rows["bins"]]
            new += [Node("board", r["id"], node, r) for r in rows["boards"]]
        elif node.kind == "smart":
            try:
                ids, node.total = self.api.smart_matches(node.id, node.boards() + self.page)
            except (LibraryError, CommandError):
                ids, node.total = [], 0
            node.row["_counted"] = True
            for board_id in ids[node.boards():]:
                row = store.get_board(board_id)
                if row is not None:
                    new.append(Node("board", board_id, node, row))
        elif node.kind in ("unsorted", "older"):
            if node.kind == "unsorted" and not node.loaded and node.row["older"].total:
                new.append(node.row["older"])
            rows = store.unsorted(self.page, node.boards(), self.unsorted_days(), older=node.kind == "older")
            new += [Node("board", r["id"], node, r) for r in rows]
            if len(rows) < self.page:  # the count was stale (changed since): stop asking
                node.total = node.boards() + len(rows)
        elif node.kind == "missing":
            new = [Node("board", r["id"], node, r) for r in store.missing()]
            node.total = len(new)
        node.loaded = True
        if not new:
            return
        first = len(node.children)
        self.beginInsertRows(parent, first, first + len(new) - 1)
        node.children.extend(new)
        self.endInsertRows()

    def fetch_all(self, parent: QModelIndex, limit: int = 1000) -> None:
        """Fetch pages until ``parent`` is complete (at most ``limit`` pages)."""
        for _ in range(limit):
            if not self.canFetchMore(parent):
                return
            self.fetchMore(parent)

    def walk(self, node: Node | None = None):
        """Every loaded node under ``node`` (default: all), depth first."""
        for child in (node or self.root).children:
            yield child
            yield from self.walk(child)

    def find(self, key: tuple) -> Node | None:
        return next((n for n in self.walk() if n.key == key), None)

    def top(self, kind: str) -> Node | None:
        if kind == "older":
            unsorted = self.top("unsorted")
            return unsorted.row["older"] if unsorted is not None else None
        return next((n for n in self.root.children if n.kind == kind), None)

    # ---- Data ------------------------------------------------------------------------------

    def board_file(self, row: dict[str, Any]) -> Path | None:
        try:
            return self.api.resolve(row.get("path", ""))
        except Exception:  # noqa: BLE001 - a broken root never breaks the tree
            return None

    def place(self, row: dict[str, Any]) -> str:
        """"library" for a board kept in the library's own folder, "file" for one saved elsewhere."""
        stored = row.get("path", "")
        found = self._places.get(stored)
        if found is None:
            found = self._places[stored] = "library" if self.api.is_own(self.board_file(row)) else "file"
        return found

    def data(self, index: QModelIndex, role: int = Qt.DisplayRole) -> Any:
        if not index.isValid():
            return None
        node = self.node(index)
        if role in (Qt.DisplayRole, Qt.EditRole):
            if node.kind in VIRTUAL:
                return TITLES[node.kind]
            return node.row.get("name") or "(unnamed)"
        if role == KIND_ROLE:
            return node.kind
        if role == ID_ROLE:
            return node.id
        if role == KEY_ROLE:
            return node.key
        if role == ROW_ROLE:
            return node.row if node.kind in ("bin", "smart", "board") else None
        if role == PLACE_ROLE:
            return self.place(node.row) if node.kind == "board" else None
        if role == COUNT_ROLE:
            return self.count(node) if node.kind != "board" else None
        if role == Qt.ForegroundRole:
            if node.kind == "board" and node.row.get("missing"):
                return MISSING_COLOR
            if node.kind in VIRTUAL:
                return VIRTUAL_COLOR
            return None
        if role == Qt.BackgroundRole:
            color = node.row.get("color") if node.kind == "board" else None
            if color:
                tint = QColor(color)
                if tint.isValid():
                    tint.setAlpha(TINT_ALPHA)
                    return tint
            return None
        if role == Qt.DecorationRole:
            if node.kind == "bin":
                return _icon(node.row.get("icon") or "folder", node.row.get("color") or "#c9a86a")
            if node.kind == "smart":
                return _icon(node.row.get("icon") or "search", node.row.get("color") or "#8fb3e0")
            if node.kind == "board":
                if node.row.get("missing"):
                    return _icon(node.row.get("icon") or "image", "#e07070")
                return _icon(node.row.get("icon") or "image", node.row.get("color") or "#8a93a3")
            return _icon({"unsorted": "files", "older": "history", "missing": "flag"}[node.kind],
                        "#e07070" if node.kind == "missing" else "#8a93a3")
        if role == Qt.ToolTipRole:
            return self._tooltip(node)
        if role == Qt.FontRole and node.kind == "board" and node.row.get("missing"):
            from PySide6.QtGui import QFont

            font = QFont()
            font.setItalic(True)
            return font
        return None

    def _tooltip(self, node: Node) -> str:
        if node.kind == "board":
            file = self.board_file(node.row)
            lines = [node.row.get("name", ""), PLACE_TEXT[self.place(node.row)],
                     file.as_posix() if file is not None else node.row.get("path", "")]
            if node.row.get("missing"):
                lines.append("Missing: the file isn't where the library last saw it (right-click > Locate…)")
            elif not node.row.get("stamped"):
                lines.append("Not stamped yet: open and save it to make it move-proof")
            return "\n".join(lines)
        if node.kind == "unsorted":
            return f"Boards in no bin, opened or saved in the last {self.unsorted_days():g} days"
        if node.kind == "older":
            return "Unsorted boards not opened for a while (they stay in the library)"
        if node.kind == "missing":
            return "Boards whose file isn't where the library last saw it"
        if node.kind == "smart":
            lines = [f"Smart bin: {node.row.get('query') or ''}", node.row.get("note") or ""]
            return "\n".join(line for line in lines if line)
        return node.row.get("note") or ""

    def flags(self, index: QModelIndex) -> Qt.ItemFlags:
        writable = self.writable()
        if not index.isValid():
            return Qt.ItemIsDropEnabled if writable else Qt.NoItemFlags
        node = self.node(index)
        flags = Qt.ItemIsEnabled | Qt.ItemIsSelectable
        if node.kind == "board":
            flags |= Qt.ItemIsDragEnabled
            if writable:
                flags |= Qt.ItemIsEditable
                if node.parent.kind in ("bin", "unsorted", "older"):
                    flags |= Qt.ItemIsDropEnabled
        elif node.kind == "bin":
            if writable:
                flags |= Qt.ItemIsDragEnabled | Qt.ItemIsEditable | Qt.ItemIsDropEnabled
        elif node.kind == "smart":
            if writable:
                flags |= Qt.ItemIsDragEnabled | Qt.ItemIsEditable
        elif node.kind in ("unsorted", "older") and writable:
            flags |= Qt.ItemIsDropEnabled
        return flags

    def setData(self, index: QModelIndex, value: Any, role: int = Qt.EditRole) -> bool:  # noqa: N802
        if role != Qt.EditRole or not index.isValid():
            return False
        node = self.node(index)
        name = str(value or "").strip()
        if not name or name == node.row.get("name"):
            return False
        try:
            if node.kind in BIN_KINDS:
                self.store().update_bin(node.id, name=name)
            elif node.kind == "board":
                self.api.board_set(node.id, name=name)
            else:
                return False
        except (LibraryError, CommandError, AttributeError) as exc:
            self.on_error(str(exc))
            return False
        return True

    # ---- Drag and drop ---------------------------------------------------------------------

    def supportedDropActions(self) -> Qt.DropActions:  # noqa: N802
        return Qt.MoveAction | Qt.CopyAction

    def supportedDragActions(self) -> Qt.DropActions:  # noqa: N802
        return Qt.MoveAction | Qt.CopyAction

    def mimeTypes(self) -> list[str]:  # noqa: N802
        return [LIBRARY_MIME, "text/uri-list"]

    def mimeData(self, indexes: list[QModelIndex]) -> QMimeData:  # noqa: N802
        return self.mime_for([self.node(i) for i in indexes if i.isValid()])

    def mime_for(self, nodes: list[Node]) -> QMimeData:
        """A drag of these rows (boards and bins); the text is the boards' files, one per line, so a
        canvas sees the drop (its handler reads the library payload, never the text)."""
        items, lines, seen = [], [], set()
        for node in nodes:
            if node.kind not in ("board", "bin", "smart") or node.key in seen:
                continue
            seen.add(node.key)
            items.append({"kind": "bin" if node.kind == "smart" else node.kind, "id": node.id, "from": node.source_bin(),
                          "name": node.row.get("name", "")})
            if node.kind == "board":
                file = self.board_file(node.row)
                lines.append(file.as_posix() if file is not None else node.row.get("name", ""))
        mime = QMimeData()
        mime.setData(LIBRARY_MIME, json.dumps({"items": items}).encode("utf-8"))
        mime.setText("\n".join(lines) or " ".join(i["name"] for i in items))
        return mime

    @staticmethod
    def target_of(node: Node) -> tuple | None:
        """Where a drop on ``node`` lands: ("bin", id), ("unsorted",), ("root",) or None (refused)."""
        if node.kind == "root":
            return ("root",)
        if node.kind == "bin":
            return ("bin", node.id)
        if node.kind in ("unsorted", "older"):
            return ("unsorted",)
        if node.kind == "board" and node.parent is not None:
            return LibraryModel.target_of(node.parent) if node.parent.kind != "missing" else None
        return None

    def canDropMimeData(self, data: QMimeData, action: Qt.DropAction, row: int, column: int,  # noqa: N802
                        parent: QModelIndex) -> bool:
        target = self.target_of(self.node(parent))
        if target is None or not self.writable() or self.query:
            return False
        items = library_items(data)
        if items:
            if target[0] == "root":
                return any(i["kind"] == "bin" for i in items)
            if target[0] == "unsorted":
                return any(i["kind"] == "board" and i.get("from") for i in items) and action != Qt.CopyAction
            return True
        return data.hasUrls() and may_hold_boards(data.urls())

    def dropMimeData(self, data: QMimeData, action: Qt.DropAction, row: int, column: int,  # noqa: N802
                     parent: QModelIndex) -> bool:
        target = self.target_of(self.node(parent))
        return self.drop(data, action, target) if target is not None else False

    def drop(self, data: QMimeData, action: Qt.DropAction, target: tuple) -> bool:
        """Do a drop on ``target`` (see :meth:`target_of`); True when something changed."""
        store = self.store()
        if store is None:
            return False
        items = library_items(data)
        try:
            if items:
                return self._drop_items(store, items, action, target)
            if data.hasUrls():
                return self._drop_files(store, local_board_files(data.urls()), target)
        except (LibraryError, CommandError) as exc:
            self.on_error(str(exc))
        return False

    def _drop_items(self, store: Any, items: list[dict[str, Any]], action: Qt.DropAction, target: tuple) -> bool:
        copy = action == Qt.CopyAction
        kind = target[0]
        boards = [i for i in items if i["kind"] == "board"]
        bins = [i for i in items if i["kind"] == "bin"]
        changed = False
        label = "Place boards" if copy else "Move boards"
        if bins and not boards:
            label = "Move bins"
        with store.batch(label):
            if kind == "bin":
                to_bin = target[1]
                for item in boards:
                    source = item.get("from")
                    if copy or source is None:
                        changed = store.place(item["id"], to_bin) or changed
                    elif source != to_bin:
                        store.move(item["id"], source, to_bin)
                        changed = True
                for item in bins:
                    if item["id"] != to_bin:
                        store.move_bin(item["id"], to_bin)
                        changed = True
            elif kind == "unsorted" and not copy:
                for item in boards:
                    if item.get("from"):
                        changed = store.unplace(item["id"], item["from"]) is not None or changed
            elif kind == "root":
                for item in bins:
                    store.move_bin(item["id"], None)
                    changed = True
        return changed

    def _drop_files(self, store: Any, files: list[Path], target: tuple) -> bool:
        to_bin = target[1] if target[0] == "bin" else None
        added, failed = 0, []
        with store.batch("Add boards"):
            for file in files:
                try:
                    self.api.add(str(file), to_bin)
                    added += 1
                except (LibraryError, CommandError) as exc:
                    failed.append(str(exc))
        if failed:
            self.on_error(f"{len(failed)} of {len(files)} board(s) couldn't be added: {failed[0]}")
        if added:
            self.on_info(f"Added {added} board{'s' if added != 1 else ''} to the library")
        return bool(added)
