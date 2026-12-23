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
* **New Board** (the **+** beside the search box, the menus): an empty board in the library's own folder,
  saved, filed in the selected bin (else Unsorted) and opened, without a file dialog.
* **Search box** (top): the library's query syntax (:mod:`.query`); typing (debounced) turns the tree
  into a flat list of matching boards, best first, and the detail strip says what matched. Escape
  clears it and brings the tree back as it was.
* **Organising**: the detail strip edits a board's or a bin's tags and note (saved when the field
  loses focus: one undo step each), a bin's name, colour and icon, a smart bin's search (with its
  match count). Right-click: Colour ▸, Icon ▸, Tags…, Note…, New Smart Bin…, File by Disk Folder
  (Unsorted) and Rebuild Search Index (the content index, on a worker thread, with progress).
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
from PySide6.QtGui import (QColor, QCursor, QDesktopServices, QDrag, QIcon, QImage, QKeySequence, QPainter, QPixmap,
                           QPolygonF)
from PySide6.QtWidgets import (QAbstractItemView, QCompleter, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
                               QFrame, QHBoxLayout, QLabel, QLineEdit, QMenu, QPlainTextEdit, QPushButton, QSplitter,
                               QStyledItemDelegate, QToolButton, QTreeView, QVBoxLayout, QWidget)

from pixelref.core.scene_file import read_board_id
from pixelref.plugin_api import CommandError
from pixelref.plugin_api.contracts import IngestHandler
from pixelref.plugin_api.ui import PanelType
from pixelref.ui.icons import icon

from .model import (COUNT_ROLE, LIBRARY_MIME, PLACE_ROLE, PLACE_TEXT, LibraryModel, Node, is_smart, library_items,
                    place_pixmap)
from .query import COLORS
from .store import LibraryError, read_only_uri

log = logging.getLogger(__name__)

THUMB = QSize(144, 90)
RED = QColor("#d27b7b")
READ_ONLY_TEXT = "Library is open in another pixelRef window — read-only"
CHECK_EVERY = 300.0  # seconds between automatic missing checks
FOLDER_TIMEOUT = 3.0  # seconds a folder may take before its boards count as missing
_TOKEN = re.compile(r"^\$\{([A-Za-z_][A-Za-z0-9_]*)\}(?:[/\\](.*))?$", re.DOTALL)  # as in core.links
SEARCH_DELAY = 200  # ms of quiet typing before the search runs
SEARCH_HINT = "Search: words, #tag, name:, note:, in: (inside boards), lib:, -#done"
# Generic icons a board or a bin can show (names from pixelref.ui.icons).
ICONS = ("folder", "image", "images", "files", "flag", "pin", "marker", "label", "note", "palette", "camera",
         "movie", "text", "grid", "map", "nodes", "code", "checklist", "history", "shield", "info", "frame")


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
    """Which boards' missing flags are wrong: ``{board id: missing now}`` (see ``check_missing``)."""
    return {board_id: missing for board_id, (missing, _path, _was) in check_missing(db_path, unroot, timeout).items()}


def check_missing(db_path: Path | str, unroot: Callable[[str], Path | None],
                  timeout: float = FOLDER_TIMEOUT) -> dict[str, tuple[bool, str, bool]]:
    """Which boards' missing flags are wrong: ``{board id: (missing now, the stored path checked,
    the missing flag it had)}`` so a late result can be dropped when the row changed meanwhile.

    Reads the boards through its own read-only connection (any thread). A board is there when its
    file exists and, once stamped, still holds its id. Folders are checked side by side, each with
    ``timeout`` seconds; a folder that doesn't answer (an offline network share) counts as missing.
    """
    conn = sqlite3.connect(read_only_uri(db_path), uri=True, timeout=5)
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
    return {board_id: (not present.get(board_id, False), stored, bool(missing))
            for board_id, stored, _s, missing in rows if bool(missing) != (not present.get(board_id, False))}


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
    """Rows as usual, plus a count pill on the right of bins and virtual bins, and on the right of
    each board a mark for where its file is: kept in the library, or saved elsewhere."""

    def paint(self, painter: QPainter, option: Any, index: Any) -> None:
        place = index.data(PLACE_ROLE)
        if place:
            narrowed = type(option)(option)
            narrowed.rect = option.rect.adjusted(0, 0, -20, 0)
            super().paint(painter, narrowed, index)
            painter.drawPixmap(option.rect.right() - 16, option.rect.center().y() - 6, place_pixmap(place, 13))
            return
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

class NoteEdit(QPlainTextEdit):
    """The detail strip's note: saved when it loses focus (one undo step per edit)."""

    def __init__(self, strip: "DetailStrip") -> None:
        super().__init__(strip)
        self.strip = strip
        self.setPlaceholderText("Note")
        self.setFixedHeight(54)
        self.setTabChangesFocus(True)

    def focusOutEvent(self, event: Any) -> None:  # noqa: N802
        super().focusOutEvent(event)
        self.strip.save_note()


def swatch_icon(color: str, size: int = 12) -> QIcon:
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.Antialiasing)
    if color:
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(color))
    else:
        painter.setPen(QColor("#8a93a3"))
    painter.drawRoundedRect(QRectF(0.5, 0.5, size - 1, size - 1), 3, 3)
    painter.end()
    return QIcon(pixmap)


class DetailStrip(QFrame):
    """The selected board or bin. A board: thumbnail, name, file, state (missing / not stamped), its
    bins and, while searching, what matched. A bin: its name, colour and icon (a smart bin: its search
    and how many boards it matches). Both: tags (with the tags a board inherits from its bins) and a note."""

    def __init__(self, panel: "LibraryPanel") -> None:
        super().__init__(panel)
        self.panel = panel
        self.board_id: str | None = None
        self.owner: tuple[str, str] | None = None  # ("board" | "bin", id): whose tags and note are shown
        self._note_saved = ""
        self._tags_saved = ""
        self.setObjectName("libraryDetail")
        self.setStyleSheet("#libraryDetail { border-top: 1px solid #2e3240; }"
                           "#libraryDetailName { color: #e6e9ef; font-weight: bold; }"
                           "#libraryDetailPath, #libraryDetailBins, #libraryDetailInherited { color: #8a93a3;"
                           " font-size: 11px; }"
                           "#libraryDetailMatch { color: #9fc3ef; font-size: 11px; }")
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
        self.bin_name = QLineEdit(self)
        self.bin_name.setPlaceholderText("Bin name")
        self.bin_name.editingFinished.connect(self._rename_bin)
        layout.addWidget(self.bin_name)
        self.path = QLabel(self)
        self.path.setObjectName("libraryDetailPath")
        self.path.setWordWrap(True)
        self.path.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(self.path)
        self.match = QLabel(self)
        self.match.setObjectName("libraryDetailMatch")
        self.match.setWordWrap(True)
        layout.addWidget(self.match)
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
        self.query = QLineEdit(self)
        self.query.setPlaceholderText("Smart bin search")
        self.query.editingFinished.connect(self._set_query)
        layout.addWidget(self.query)
        style = QHBoxLayout()
        style.setContentsMargins(0, 0, 0, 0)
        self.color_button = QToolButton(self)
        self.color_button.setText("Colour")
        self.color_button.setPopupMode(QToolButton.InstantPopup)
        self.color_button.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.icon_button = QToolButton(self)
        self.icon_button.setText("Icon")
        self.icon_button.setPopupMode(QToolButton.InstantPopup)
        self.icon_button.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        style.addWidget(self.color_button)
        style.addWidget(self.icon_button)
        style.addStretch(1)
        self.style_row = QWidget(self)
        self.style_row.setLayout(style)
        layout.addWidget(self.style_row)
        self.tags = QLineEdit(self)
        self.tags.setPlaceholderText("Tags, comma separated")
        self.tags.setToolTip("The library's tags (a bin's tags count for every board filed under it)")
        self.tags.editingFinished.connect(self.save_tags)
        self.tag_completer = QCompleter([], self.tags)
        self.tag_completer.setCaseSensitivity(Qt.CaseInsensitive)
        self.tags.setCompleter(self.tag_completer)
        layout.addWidget(self.tags)
        self.inherited = QLabel(self)
        self.inherited.setObjectName("libraryDetailInherited")
        self.inherited.setWordWrap(True)
        layout.addWidget(self.inherited)
        self.note = NoteEdit(self)
        layout.addWidget(self.note)
        self.show_nodes([])

    # ---- Showing ---------------------------------------------------------------------------

    def _owner_widgets(self, visible: bool) -> None:
        for widget in (self.style_row, self.tags, self.note):
            widget.setVisible(visible)

    def show_nodes(self, nodes: list[Node]) -> None:
        boards = list(dict.fromkeys(n.id for n in nodes if n.kind == "board"))
        bins = list(dict.fromkeys(n.id for n in nodes if n.kind in ("bin", "smart")))
        owner = ("board", boards[0]) if len(boards) == 1 and not bins else \
            ("bin", bins[0]) if len(bins) == 1 and not boards else None
        if owner != self.owner:
            self.flush()
        if owner is None:
            self.board_id = None
            self.owner = None
            count = len(boards) + len(bins)
            self.setVisible(count > 1)
            if count > 1:
                self.thumb.hide()
                self.name.show()
                self.name.setText(f"{len(boards)} boards selected" if not bins else _plural(count, "item") + " selected")
                for label in (self.path, self.state, self.bins, self.match, self.inherited):
                    label.clear()
                    label.hide()
                for widget in (self.locate_button, self.bin_name, self.query):
                    widget.hide()
                self._owner_widgets(False)
            return
        if owner[0] == "board":
            self._show_board(owner[1])
        else:
            self._show_bin(owner[1])

    def _show_board(self, board_id: str) -> None:
        try:
            info = self.panel.api.board_info(board_id)
        except (LibraryError, CommandError):
            self.board_id = self.owner = None
            self.setVisible(False)
            return
        self.board_id = board_id
        self.owner = ("board", board_id)
        self.setVisible(True)
        self.thumb.show()
        self.name.show()
        self.bin_name.hide()
        self.query.hide()
        file = info.get("file")
        self.thumb.setPixmap(self._pixmap(self.panel.lib.thumbnail(board_id, file if info["exists"] else None)))
        self.name.setText(info.get("name") or "(unnamed)")
        place = "library" if self.panel.api.is_own(file) else "file"
        self.path.setText(f"{PLACE_TEXT[place]}\n{file or info.get('path', '')}")
        self.path.show()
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
        store = self.panel.api.store
        names = []
        for bin_id in info.get("bins", []):
            row = store.get_bin(bin_id)
            if row is not None:
                names.append(row["name"])
        self.bins.setText(("In " + ", ".join(names)) if names else "In Unsorted")
        self.bins.show()
        query = self.panel.model.query
        explained = self.panel.api.explain(board_id, query) if query else ""
        self.match.setText(explained)
        self.match.setVisible(bool(explained))
        inherited = self._inherited(store, info.get("bins", []), set(t.casefold() for t in info.get("tags", [])))
        self.inherited.setText(("From its bins: " + ", ".join(f"#{t}" for t in inherited)) if inherited else "")
        self.inherited.setVisible(bool(inherited))
        self._show_owner(info.get("tags", []), info.get("note") or "", info.get("color") or "",
                         info.get("icon") or "")

    def _show_bin(self, bin_id: str) -> None:
        store = self.panel.api.store
        row = store.get_bin(bin_id)
        if row is None:
            self.board_id = self.owner = None
            self.setVisible(False)
            return
        self.board_id = None
        self.owner = ("bin", bin_id)
        self.setVisible(True)
        for widget in (self.thumb, self.name, self.path, self.state, self.locate_button, self.bins, self.match):
            widget.hide()
        writable = not self.panel.read_only()
        if not self.bin_name.hasFocus():
            self.bin_name.setText(row["name"])
        self.bin_name.setReadOnly(not writable)
        self.bin_name.show()
        smart = row["kind"] == "smart"
        self.query.setVisible(smart)
        if smart:
            if not self.query.hasFocus():
                self.query.setText(row["query"] or "")
            self.query.setReadOnly(not writable)
            total = self.panel.api.smart_matches(bin_id, 0)[1]
            self.query.setToolTip(f"Matches {_plural(total, 'board')} now")
            self.bins.setText(f"Matches {_plural(total, 'board')}")
            self.bins.show()
        inherited = self._inherited(store, [row["parent"]] if row["parent"] else [],
                                    set(t.casefold() for t in store.tags_of(bin_id)))
        self.inherited.setText(("From its parents: " + ", ".join(f"#{t}" for t in inherited)) if inherited else "")
        self.inherited.setVisible(bool(inherited))
        self._show_owner(store.tags_of(bin_id), row["note"] or "", row["color"] or "", row["icon"] or "")

    @staticmethod
    def _inherited(store: Any, bin_ids: list[str], own: set[str]) -> list[str]:
        """Tags of these bins and their parents that the owner doesn't carry itself."""
        out: dict[str, str] = {}
        for bin_id in bin_ids:
            seen = set()
            while bin_id and bin_id not in seen:
                seen.add(bin_id)
                for tag in store.tags_of(bin_id):
                    if tag.casefold() not in own:
                        out.setdefault(tag.casefold(), tag)
                row = store.get_bin(bin_id)
                bin_id = row["parent"] if row is not None else None
        return sorted(out.values(), key=str.casefold)

    def _show_owner(self, tags: list[str], note: str, color: str, icon: str) -> None:
        writable = not self.panel.read_only()
        self._owner_widgets(True)
        text = ", ".join(tags)
        if not self.tags.hasFocus() or self.tags.text() == self._tags_saved:
            self.tags.setText(text)
            self._tags_saved = text
        if not self.note.hasFocus() or self.note.toPlainText() == self._note_saved:
            if self.note.toPlainText() != note:
                self.note.setPlainText(note)
            self._note_saved = note
        self.tags.setReadOnly(not writable)
        self.note.setReadOnly(not writable)
        try:
            known = sorted({t for (t,) in self.panel.api.store.conn.execute("SELECT DISTINCT tag FROM tags")},
                           key=str.casefold)
        except Exception:  # noqa: BLE001 - completion is a nicety
            known = []
        self.tag_completer.model().setStringList(known)
        owners = [self.owner] if self.owner else []
        self.color_button.setIcon(swatch_icon(color))
        self.color_button.setMenu(self.panel.colour_menu(owners, self.color_button))
        self.color_button.setEnabled(writable)
        from pixelref.ui.icons import icon as make_icon

        self.icon_button.setIcon(make_icon(icon or ("folder" if self.owner and self.owner[0] == "bin" else "image")))
        self.icon_button.setMenu(self.panel.icon_menu(owners, self.icon_button))
        self.icon_button.setEnabled(writable)

    # ---- Saving ----------------------------------------------------------------------------

    def flush(self) -> None:
        """Save what is being typed (before showing another board or bin)."""
        self.save_tags()
        self.save_note()

    def save_note(self) -> None:
        text = self.note.toPlainText()
        if self.owner is None or text == self._note_saved or self.panel.read_only():
            return
        self._note_saved = text
        kind, owner_id = self.owner
        self.panel.run("library.board_set" if kind == "board" else "library.bin_set", owner_id, note=text)

    def save_tags(self) -> None:
        text = self.tags.text()
        if self.owner is None or text == self._tags_saved or self.panel.read_only():
            return
        self._tags_saved = text
        self.panel.run("library.tag", self.owner[1], text)

    def _rename_bin(self) -> None:
        name = self.bin_name.text().strip()
        if self.owner is None or self.owner[0] != "bin" or self.panel.read_only():
            return
        row = self.panel.api.store.get_bin(self.owner[1])
        if row is not None and name and name != row["name"]:
            self.panel.run("library.bin_set", self.owner[1], name)

    def _set_query(self) -> None:
        text = self.query.text().strip()
        if self.owner is None or self.owner[0] != "bin" or self.panel.read_only():
            return
        row = self.panel.api.store.get_bin(self.owner[1])
        if row is not None and text and text != (row["query"] or ""):
            self.panel.run("library.bin_set", self.owner[1], query=text)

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


class SmartBinDialog(QDialog):
    """New / Edit Smart Bin: a name and a search, with how many boards it matches now."""

    def __init__(self, parent: QWidget | None, api: Any, name: str = "", query: str = "",
                 title: str = "New Smart Bin") -> None:
        super().__init__(parent)
        self.api = api
        self.setWindowTitle(title)
        form = QFormLayout(self)
        self.name = QLineEdit(name, self)
        self.query = QLineEdit(query, self)
        self.query.setPlaceholderText("#character -lib:#done")
        self.query.setToolTip(SEARCH_HINT)
        self.count = QLabel(self)
        self.count.setStyleSheet("color: #8a93a3;")
        form.addRow("Name:", self.name)
        form.addRow("Search:", self.query)
        form.addRow("", self.count)
        self.buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel, self)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        form.addRow(self.buttons)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setInterval(150)
        self.timer.timeout.connect(self.update_count)
        self.query.textChanged.connect(lambda _t: self.timer.start())
        self.name.textChanged.connect(lambda _t: self._sync_ok())
        self.update_count()

    def _sync_ok(self) -> None:
        self.buttons.button(QDialogButtonBox.Ok).setEnabled(bool(self.name.text().strip() and self.query.text().strip()))

    def update_count(self) -> int:
        """Show how many boards the search matches (and return it)."""
        text = self.query.text().strip()
        try:
            total = len(self.api.search(text)) if text else 0
        except (LibraryError, CommandError):
            total = 0
        self.count.setText(f"Matches {_plural(total, 'board')}" if text else "Type a search")
        self._sync_ok()
        return total

    def values(self) -> tuple[str, str]:
        return self.name.text().strip(), self.query.text().strip()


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
        self.search = QLineEdit(self)
        self.search.setObjectName("librarySearch")
        self.search.setPlaceholderText("Search the library")
        self.search.setToolTip(SEARCH_HINT)
        self.search.setClearButtonEnabled(True)
        self.search.installEventFilter(self)
        self.search_timer = QTimer(self)
        self.search_timer.setSingleShot(True)
        self.search_timer.setInterval(SEARCH_DELAY)
        self.search_timer.timeout.connect(self.apply_search)
        self.search.textChanged.connect(lambda _t: self.search_timer.start())
        top = QHBoxLayout()
        top.setSpacing(4)
        top.addWidget(self.search, 1)
        self.new_button = QToolButton(self)
        self.new_button.setObjectName("libraryNewBoard")
        self.new_button.setIcon(icon("plus"))
        self.new_button.setAutoRaise(True)
        self.new_button.setToolTip("New Board: saved in the library at once, in the selected bin (else Unsorted)")
        self.new_button.clicked.connect(lambda: self.lib.new_board(self.selected_bin()))
        top.addWidget(self.new_button)
        layout.addLayout(top)
        self._tree_state: dict[str, Any] | None = None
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
        self.progress = QLabel(self)
        self.progress.setObjectName("libraryProgress")
        self.progress.setStyleSheet("color: #8a93a3; font-size: 11px;")
        self.progress.hide()
        layout.addWidget(self.progress)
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
        self.new_button.setEnabled(writable)
        self.tree.setAcceptDrops(writable)
        self.tree.setEditTriggers(QAbstractItemView.EditKeyPressed if writable else QAbstractItemView.NoEditTriggers)

    # ---- Search ----------------------------------------------------------------------------

    def apply_search(self) -> None:
        """Filter the tree to the boards matching the search box (empty: the tree as it was)."""
        self.search_timer.stop()
        text = self.search.text().strip()
        if text == self.model.query:
            return
        entering = bool(text) and not self.model.query
        if entering:
            self._tree_state = self.save_state()
        self.detail.flush()
        self._syncing = True
        try:
            self.model.set_query(text)
            if not text and self._tree_state is not None:
                self.restore_state(self._tree_state)
                self._tree_state = None
        finally:
            self._syncing = False
        self.detail.show_nodes(self.selected_nodes())

    def clear_search(self) -> None:
        self.search.clear()
        self.apply_search()

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:  # noqa: N802
        if obj is self.search and event.type() == QEvent.ShortcutOverride:
            if event.key() == Qt.Key_Escape and self.search.text():
                event.accept()  # Escape clears the search before it closes a popup panel
                return True
        if obj is self.search and event.type() == QEvent.KeyPress:
            if event.key() == Qt.Key_Escape and self.search.text():
                self.clear_search()
                return True
            if event.key() in (Qt.Key_Down, Qt.Key_Return, Qt.Key_Enter):
                self.apply_search()
                if self.model.rowCount():
                    self.tree.setFocus()
                    self.tree.setCurrentIndex(self.model.index(0, 0))
                return True
        return super().eventFilter(obj, event)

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
        if model.query:  # the tree, not a result list
            self._tree_state = None
            self.clear_search()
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
        if event.key() == Qt.Key_Escape and self.model.query:
            return True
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
        if event.key() == Qt.Key_Escape and self.model.query:
            self.clear_search()
            return True
        return False

    # ---- Actions ---------------------------------------------------------------------------

    def run(self, command: str, *args: Any, **kwargs: Any) -> Any:
        return self.ui.app.run_command(command, *args, **kwargs)

    def _double_clicked(self, index: Any) -> None:
        node = self.model.node(index)
        if node.kind == "board":
            board_id = node.id
            QTimer.singleShot(0, lambda: self.open_board(board_id))  # after the click (opening rebuilds)
        elif node.kind in ("bin", "smart") and self.model.flags(index) & Qt.ItemIsEditable:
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

    def selected_bin(self) -> str | None:
        """The bin a new board goes in: the selected one, else the one the selected boards are in."""
        bins = {n.id if n.kind == "bin" else n.source_bin() if n.kind == "board" else None
                for n in self.selected_nodes()}
        return bins.pop() if len(bins) == 1 else None

    def restore_board(self, board_id: str) -> None:
        info = self.run("library.restore_board", board_id)
        if info:
            self.lib.info(f"Restored '{info['name']}' from its newest backup")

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

    # ---- Organising ------------------------------------------------------------------------

    @staticmethod
    def owners_of(nodes: list[Node]) -> list[tuple[str, str]]:
        """``("board" | "bin", id)`` of the boards and bins among ``nodes`` (each once)."""
        out = [("board", n.id) if n.kind == "board" else ("bin", n.id)
               for n in nodes if n.kind in ("board", "bin", "smart")]
        return list(dict.fromkeys(out))

    def set_style(self, owners: list[tuple[str, str]], label: str, **fields: Any) -> None:
        """Set ``color`` / ``icon`` on boards and bins: one undo step."""
        def work(store: Any) -> None:
            for kind, owner_id in owners:
                if kind == "board":
                    store.update_board(owner_id, **fields)
                else:
                    store.update_bin(owner_id, **fields)
        self._batch(label, work)

    def colour_menu(self, owners: list[tuple[str, str]], parent: QWidget | None = None) -> QMenu:
        menu = QMenu("Colour", parent or self)
        current = self._style_of(owners[0], "color") if len(owners) == 1 else None
        for name, swatch in COLORS.items():
            action = menu.addAction(swatch_icon(swatch), name.title(),
                                    lambda c=swatch: self.set_style(owners, "Set colour", color=c))
            action.setCheckable(True)
            action.setChecked(current == swatch)
            action.setData(swatch)
        menu.addSeparator()
        none = menu.addAction("No Colour", lambda: self.set_style(owners, "Set colour", color=""))
        none.setData("")
        menu.setEnabled(bool(owners) and not self.read_only())
        return menu

    def icon_menu(self, owners: list[tuple[str, str]], parent: QWidget | None = None) -> QMenu:
        from pixelref.ui.icons import icon as make_icon

        menu = QMenu("Icon", parent or self)
        current = self._style_of(owners[0], "icon") if len(owners) == 1 else None
        for name in ICONS:
            action = menu.addAction(make_icon(name), name.replace("_", " ").title(),
                                    lambda i=name: self.set_style(owners, "Set icon", icon=i))
            action.setCheckable(True)
            action.setChecked(current == name)
            action.setData(name)
        menu.addSeparator()
        default = menu.addAction("Default Icon", lambda: self.set_style(owners, "Set icon", icon=""))
        default.setData("")
        menu.setEnabled(bool(owners) and not self.read_only())
        return menu

    def _style_of(self, owner: tuple[str, str], field: str) -> str | None:
        try:
            store = self.api.store
        except CommandError:
            return None
        row = store.get_board(owner[1]) if owner[0] == "board" else store.get_bin(owner[1])
        return (row or {}).get(field)

    def edit_tags(self, owners: list[tuple[str, str]]) -> None:
        """Tags… : set the tags of every chosen board and bin (starting from the first one's)."""
        if not owners:
            return
        store = self.api.store
        current = ", ".join(store.tags_of(owners[0][1]))
        title = "Tags" if len(owners) == 1 else f"Tags of {_plural(len(owners), 'item')}"
        text = self.run("ui.prompt_dialog", "Tags (comma separated):", title, current)
        if text is None:
            return
        from . import _tag_list

        tags = _tag_list(text)
        self._batch("Set tags", lambda s: [s.set_tags(owner_id, tags) for _kind, owner_id in owners])

    def edit_note(self, node: Node) -> None:
        """Note… : show the item in the detail strip and put the cursor in its note."""
        if self.model.index_of(node).isValid():
            self._select_keys([node.key])
            self.detail.show_nodes([node])
        self.detail.note.setFocus()
        self.detail.note.moveCursor(self.detail.note.textCursor().End)

    def ask_smart_bin(self, name: str = "", query: str = "", title: str = "New Smart Bin") -> tuple[str, str] | None:
        dialog = SmartBinDialog(self.window(), self.api, name, query, title)
        try:
            return dialog.values() if dialog.exec() == QDialog.Accepted else None
        finally:
            dialog.deleteLater()

    def new_smart_bin(self, parent: str | None = None, query: str = "") -> str | None:
        answer = self.ask_smart_bin("", query or self.model.query)
        if not answer or not all(answer):
            return None
        bin_id = self.run("library.bin_new", answer[0], parent, answer[1])
        if bin_id:
            self.reload()
            node = self.model.find(("smart", bin_id))
            if node is not None:
                self._select_keys([node.key])
        return bin_id

    def edit_smart_bin(self, bin_id: str) -> None:
        row = self.api.store.get_bin(bin_id)
        if row is None:
            return
        answer = self.ask_smart_bin(row["name"], row["query"] or "", "Edit Smart Bin")
        if answer and all(answer):
            self.run("library.bin_set", bin_id, answer[0], query=answer[1])  # (``name`` is run_command's)

    def file_by_folder(self, board_ids: list[str] | None) -> dict[str, Any] | None:
        result = self.run("library.file_by_folder", board_ids)
        if result is not None:
            self.lib.info(f"Filed {_plural(result['filed'], 'board')} into "
                          f"{_plural(len(result['bins']), 'new bin')}" if result["filed"] else "Nothing to file")
        return result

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
        bins = [n for n in nodes if n.kind in ("bin", "smart")]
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
                if len(board_ids) == 1 and self.lib.has_backup(first.id):
                    add("Restore from Backup", lambda: self.restore_board(first.id), writable)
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
            add("New Board Here", lambda: self.lib.new_board(first_bin.id),
                writable and len(bins) == 1 and not is_smart(first_bin))
            add("New Sub-bin…", lambda: self.new_bin(first_bin.id), writable and not is_smart(first_bin))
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
            add("New Board", lambda: self.lib.new_board(None), writable)
            add("New Bin…", lambda: self.new_bin(None), writable)
        owners = self.owners_of(nodes)
        if owners:
            menu.addSeparator()
            menu.addMenu(self.colour_menu(owners, menu))
            menu.addMenu(self.icon_menu(owners, menu))
            add("Tags…", lambda: self.edit_tags(owners), writable)
            if len(owners) == 1:
                target = next(n for n in nodes if n.kind in ("board", "bin", "smart"))
                add("Note…", lambda: self.edit_note(target), writable)
        smart = [n for n in bins if is_smart(n)]
        if len(smart) == 1 and len(nodes) == 1:
            add("Edit Smart Bin…", lambda: self.edit_smart_bin(smart[0].id), writable)
        if not boards:
            parent_bin = bins[0].id if len(bins) == 1 and not is_smart(bins[0]) else None
            if not bins or parent_bin:
                add("New Smart Bin…", lambda: self.new_smart_bin(parent_bin), writable)
        unsorted_rows = [n for n in boards if n.parent is not None and n.parent.kind in ("unsorted", "older")]
        if boards and len(unsorted_rows) == len(boards):
            add("File by Disk Folder", lambda: self.file_by_folder(board_ids), writable).setToolTip(
                "Make bins that mirror these boards' folders on disk and file them there")
        elif not boards and not bins and any(n.kind in ("unsorted", "older") for n in virtual):
            add("File by Disk Folder", lambda: self.file_by_folder(None), writable).setToolTip(
                "Make bins that mirror the folders of every board in Unsorted and file them there")
        if not boards and not bins:
            running = bool(self.api.reindex_state.get("running"))
            add("Rebuild Search Index", self.lib.reindex, not running).setToolTip(
                "Read every board file in the background so searches see inside boards never opened")
        for hook in list(self.lib.menu_hooks):  # extra items (the Library Map adds its own)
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
            result = check_missing(db_path, unroot, self.timeout)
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
        result = check_missing(job[0], job[1], self.timeout) if job is not None else {}
        self._apply(result)
        return {board_id: missing for board_id, (missing, _path, _was) in result.items()}

    @Slot(object)
    def _apply(self, result: dict[str, tuple[bool, str, bool]]) -> None:
        """Save the check's findings, except for boards whose path or missing flag changed while
        it ran (moved, healed or found missing meanwhile): that result is stale."""
        self.running = False
        if self.disposed or not result or self.api.closed or not self.api.is_open:
            return
        store = self.api.store
        if store.read_only:
            return
        try:
            with store.batch("Missing check", undoable=False):
                for board_id, (missing, path, was) in result.items():
                    row = store.get_board(board_id)
                    if row is not None and row["path"] == path and bool(row["missing"]) == was:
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
        self.reindex_timer = QTimer()
        self.reindex_timer.setInterval(200)
        self.reindex_timer.timeout.connect(self._reindex_progress)
        self.pop_drop_menu: Callable[[Any, QPointF, list[str]], Any] = self._pop_drop_menu

    def error(self, text: str) -> None:
        self.ui.toast(text, RED, 6000)

    def info(self, text: str) -> None:
        self.ui.toast(text)

    def thumbnail(self, board_id: str, file: str | None) -> bytes | None:
        if file is None:
            return None
        cache = self.api.cache
        return cache.thumbnail(board_id, file) if cache is not None else None

    def dispose(self) -> None:
        self.checker.disposed = True
        self.reindex_timer.stop()

    # ---- Rebuild index -------------------------------------------------------------------------

    def reindex(self, boards: list[str] | None = None) -> dict[str, Any] | None:
        """Rebuild Search Index: index board files on a worker thread, progress under the tree."""
        result = self.ui.app.run_command("library.reindex", boards)
        if result is not None:
            self._reindex_progress()
            self.reindex_timer.start()
        return result

    def _reindex_progress(self) -> None:
        state = self.api.reindex_state
        running = bool(state.get("running"))
        text = f"Indexing boards for search… {state.get('done', 0)} / {state.get('total', 0)}" if running else ""
        for panel in list(self.panels):
            panel.progress.setText(text)
            panel.progress.setVisible(running)
        if running:
            return
        self.reindex_timer.stop()
        done = f"Search index: {_plural(state.get('indexed', 0), 'board')} indexed"
        if state.get("skipped"):
            done += f", {state['skipped']} unchanged"
        if state.get("failed"):
            done += f", {state['failed']} unreadable"
        self.info(done)
        for panel in list(self.panels):
            if panel.model.query:
                panel.schedule_reload()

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

    def new_board(self, bin_id: str | None = None) -> dict[str, Any] | None:
        """Make, save, file and open a board in the library, then show it in the open panels."""
        info = self.ui.app.run_command("library.new_board", None, bin_id)
        if info:
            for panel in list(self.panels):
                panel.reload()
                panel.reveal(info["id"])
            self.info(f"'{info['name']}' is saved in the library")
        return info

    def has_backup(self, board_id: str) -> bool:
        try:
            row = self.api.store.get_board(board_id) or {}
            return self.api.is_own(self.api.resolve(row.get("path", ""))) and bool(self.api.board_backups(board_id))
        except (LibraryError, CommandError):
            return False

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
        if row is not None and row["kind"] == "smart":
            boards = [b for b in (store.get_board(i) for i in api.smart_matches(row["id"], 50)[0]) if b]
        else:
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
                       dispose=dispose_panel, order=34, tab_group="browse", default_mode="hidden", popup_keys=("Alt+B",),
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
            known = api.entry_for_file(path) is not None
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
    ui.command("new_board_here", lib.new_board, undoable=False, echo=False)
    ui.action("library.new_board", "library.new_board_here", "New Library Board", icon="plus", category="File",
              keywords="library new board create quick save instantly blank")
    ui.action("library.undo_change", "library.undo", "Undo Library Change", category="File",
              keywords="library undo bin move", enabled=lambda: api.is_open and not api.closed)
    # Its menu entry is File ▸ Library ▸ Board Library (see backup_ui).

    QTimer.singleShot(0, lambda: lib.checker.start(force=True))  # at startup, in the background
    return lib
