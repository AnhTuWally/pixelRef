"""The Files panel: the boards that are open, here and in other pixelRef windows, and those closed lately.

*Open* lists this window's boards (in a fixed order you can change by dragging), Untitled ones
included. The board you are on is highlighted with the accent colour; an orange dot and the word
"Unsaved" mark every board with unsaved changes. Below it, each other pixelRef window has a list of
its own, and *Closed* keeps what was closed: boards with unsaved changes first, until they are
reopened, saved or discarded. Click a board to go to it, wherever it is.
"""

from __future__ import annotations

import logging
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from PySide6.QtCore import QPoint, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtCore import QMimeData
from PySide6.QtGui import QColor, QDrag, QIcon, QImage, QPainter, QPixmap
from PySide6.QtWidgets import (QApplication, QHBoxLayout, QFrame, QLabel, QMenu,
                               QScrollArea, QToolButton, QVBoxLayout, QWidget)

from pixelref.core.paths import launch_executable
from pixelref.plugin_api.contracts import IngestHandler
from pixelref.ui.icons import icon_pixmap
from pixelref.ui.panels import PanelType

from .start import LIBRARY_COLOR, ThumbnailCache
from .windows import ID_ENV
from .workspace import CHILD_ENV, PALETTE, board_ident, is_draft

OPEN_PREF_SETTING = "open_double_click"  # "current" (default) or "new"
ROW_MIME = "application/x-pixelref-file-row"
ROW_MENU_POINT = "files.row_menu"  # callables (menu, path): more entries in a row's menu
THUMB = QSize(48, 34)
CLOSED_SHOWN_SETTING = "files_closed_shown"  # whether the Closed list is unfolded
ORANGE = "#e8863c"
ACCENT = "#6ea8fe"


def open_preference(settings: Any) -> str:
    value = str(settings.value(OPEN_PREF_SETTING, "current") or "current")
    return value if value in ("current", "new") else "current"


def set_open_preference(settings: Any, value: str) -> str:
    value = "new" if value == "new" else "current"
    settings.setValue(OPEN_PREF_SETTING, value)
    return value


def spawn_board_window(window_id: str) -> bool:
    """Start the window whose record (``windows.WindowRegistry``) says which boards it shows."""
    return _start_process([], {ID_ENV: window_id})


def spawn_window(*paths: str) -> bool:
    """Open ``paths`` in one new pixelRef process (a separate top-level window)."""
    return _start_process(list(paths), {})


def _start_process(paths: list[str], extra_env: dict[str, str]) -> bool:
    kwargs: dict[str, Any] = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        # The new window never owns the saved workspace: only the first window does.
        env = {**os.environ, CHILD_ENV: "1", **extra_env}
        # The standalone executable is pixelRef itself: to it these would be two more files to open.
        module = [] if getattr(sys, "frozen", False) else ["-m", "pixelref"]
        subprocess.Popen([str(launch_executable()), *module, *map(str, paths)], env=env, **kwargs)
    except OSError as exc:
        raise OSError(f"Could not start pixelRef: {exc}") from exc
    return True


HERE, OTHER, CLOSED = "here", "other", "closed"  # where a row's board is


class FileRow(QFrame):
    """One board in a list: picture, name, folder, and whether it has unsaved changes."""

    clicked = Signal(str, object)  # path, modifiers
    double_clicked = Signal(str, object)  # path, modifiers
    open_in_new_window = Signal(str)
    dropped_on = Signal(str, str)  # dragged path, target path
    close_requested = Signal(str)
    locate_requested = Signal(str)
    color_requested = Signal(str, str)  # path, colour name ("" removes the label)
    close_others_requested = Signal(str)
    close_all_requested = Signal()
    command_requested = Signal(str, str)  # a command to run on the row's board, its path

    def __init__(self, path: str, image: QImage | None, parent: QWidget | None = None, name: str = "",
                 where: str = HERE, in_library: bool = False) -> None:
        super().__init__(parent)
        self.path = path
        self.where = where
        self.draft = is_draft(path)
        self.other_windows: Any = None  # () -> [(title, id)]: where the row's board can be moved
        self.active = False
        self.unsaved = False
        self._drag_start: QPoint | None = None
        self.menu_extras: Any = None  # (menu, path) -> None: the files.row_menu contributions
        self.setObjectName("fileRow")
        self.setCursor(Qt.PointingHandCursor)
        self.setToolTip("Not saved to a file yet" if self.draft else path)
        self.setAcceptDrops(where == HERE)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(4, 3, 4, 3)
        layout.setSpacing(8)
        # A narrow colour strip (the user's label); it keeps its width when unlabelled so rows
        # line up, and it is separate from the active highlight and the unsaved border.
        self.color_strip = QFrame(self)
        self.color_strip.setObjectName("fileRowColor")
        self.color_strip.setFixedWidth(4)
        self.color_name = ""
        self.set_color("")
        layout.addWidget(self.color_strip)
        self.thumb = QLabel(self)
        self.thumb.setObjectName("fileRowThumb")
        self.thumb.setFixedSize(THUMB)
        self.thumb.setAlignment(Qt.AlignCenter)
        self.thumb.setPixmap(_row_pixmap(image, self.devicePixelRatioF()))
        titles = QVBoxLayout()
        titles.setContentsMargins(0, 0, 0, 0)
        titles.setSpacing(1)
        file = Path(path)
        self.name = ElidedLabel(name or file.stem, Qt.ElideRight, self)
        self.name.setObjectName("fileRowName")
        self.folder = ElidedLabel("Not saved to a file yet" if self.draft else str(file.parent),
                                  Qt.ElideMiddle, self)
        self.folder.setObjectName("fileRowFolder")
        self.place = QLabel(self)  # books: this board is kept in the Board Library
        self.place.setPixmap(icon_pixmap("library", 13, LIBRARY_COLOR))
        self.place.setToolTip("Kept in the Board Library")
        self.place.setVisible(in_library)
        if in_library:
            self.folder.setText("Board Library")
        name_line = QHBoxLayout()
        name_line.setContentsMargins(0, 0, 0, 0)
        name_line.setSpacing(6)
        name_line.addWidget(self.name, 1)
        self.badge = QLabel("\u25cf Unsaved", self)
        self.badge.setObjectName("fileRowUnsaved")
        self.badge.setToolTip("This board has changes that aren't in its file")
        self.badge.setStyleSheet(f"#fileRowUnsaved {{ color: {ORANGE}; font-size: 11px; }}")
        self.badge.setVisible(False)
        name_line.addWidget(self.badge)
        titles.addLayout(name_line)
        folder_line = QHBoxLayout()
        folder_line.setContentsMargins(0, 0, 0, 0)
        folder_line.setSpacing(4)
        folder_line.addWidget(self.place)
        folder_line.addWidget(self.folder, 1)
        titles.addLayout(folder_line)
        layout.addWidget(self.thumb)
        layout.addLayout(titles, 1)
        # A small, muted close control; it also takes keyboard focus (Tab) and never starts a drag
        # or selects the row, because a button swallows its own mouse events.
        self.missing = False
        self.warn = QLabel("\u26a0", self)
        self.warn.setObjectName("fileRowWarn")
        self.warn.setToolTip("File not found")
        self.warn.setStyleSheet("#fileRowWarn { color: #d9a441; }")
        self.warn.setVisible(False)
        layout.addWidget(self.warn, 0, Qt.AlignTop)
        self.close_button = QToolButton(self)
        self.close_button.setObjectName("fileRowClose")
        self.close_button.setText("\u00d7")
        close_text = "Remove from this list" if where == CLOSED else "Close board"
        self.close_button.setToolTip(close_text)
        self.close_button.setAccessibleName(close_text)
        self.close_button.setVisible(where != OTHER)
        self.close_button.setFocusPolicy(Qt.TabFocus)
        self.close_button.setCursor(Qt.ArrowCursor)
        self.close_button.setFixedSize(18, 18)
        self.close_button.setStyleSheet(
            "#fileRowClose { border: none; border-radius: 3px; background: transparent; color: #7d8590;"
            " font-size: 14px; }"
            "#fileRowClose:hover, #fileRowClose:focus { background: rgba(255, 255, 255, 0.14); color: #e6e6e6; }")
        # Closing rebuilds the list under the pointer, so let this click finish first.
        self.close_button.clicked.connect(lambda: QTimer.singleShot(0, lambda: self.close_requested.emit(self.path)))
        layout.addWidget(self.close_button, 0, Qt.AlignTop)

    def set_missing(self, missing: bool) -> None:
        """Mark the file as not found: muted name and a warning sign. It stays selectable and closable."""
        if missing == self.missing:
            return
        self.missing = missing
        self.warn.setVisible(missing)
        self.name.setStyleSheet("color: #7d8590; font-style: italic;" if missing else "")
        self.setToolTip(f"{self.path}\nFile not found" if missing else self.path)

    def set_color(self, name: str | None) -> None:
        name = name if name in PALETTE else ""
        self.color_name = name
        self.color_strip.setToolTip(f"Colour: {name.title()}" if name else "")
        rule = f"background: {PALETTE[name]}; border-radius: 2px;" if name else "background: transparent;"
        self.color_strip.setStyleSheet(f"#fileRowColor {{ {rule} }}")

    def set_state(self, active: bool, unsaved: bool) -> None:
        if active == self.active and unsaved == self.unsaved:
            return
        self.active, self.unsaved = active, unsaved
        self.badge.setVisible(unsaved)
        self._style()

    def _style(self) -> None:
        if self.active:
            border, bg = f"1px solid {ACCENT}", "rgba(110, 168, 254, 0.10)"
        else:
            border, bg = "1px solid transparent", "transparent"
        self.setStyleSheet(f"#fileRow {{ border: {border}; border-radius: 4px; background: {bg}; }}"
                           " #fileRow QLabel { background: transparent; }")

    def mousePressEvent(self, event: Any) -> None:  # noqa: N802
        if event.button() == Qt.LeftButton:
            self._drag_start = event.position().toPoint()
        event.accept()

    def mouseMoveEvent(self, event: Any) -> None:  # noqa: N802
        if self._drag_start is None:
            return
        start = self._drag_start
        self._drag_start = None
        if (event.position().toPoint() - start).manhattanLength() < QApplication.startDragDistance():
            return
        drag = QDrag(self)
        mime = QMimeData()
        mime.setData(ROW_MIME, self.path.encode("utf-8"))
        # The file's URL too, so the row can be dropped where files go (a Board Library bin). Copy
        # only: a file manager never moves the board away. The canvas ignores row drops.
        if not self.draft:
            mime.setUrls([QUrl.fromLocalFile(self.path)])
        drag.setMimeData(mime)
        drag.exec(Qt.CopyAction, Qt.CopyAction)

    def dragEnterEvent(self, event: Any) -> None:  # noqa: N802
        if event.mimeData().hasFormat(ROW_MIME):
            event.acceptProposedAction()

    def dropEvent(self, event: Any) -> None:  # noqa: N802
        dragged = bytes(event.mimeData().data(ROW_MIME)).decode("utf-8")
        if dragged != self.path:
            self.dropped_on.emit(dragged, self.path)
        event.acceptProposedAction()

    def mouseReleaseEvent(self, event: Any) -> None:  # noqa: N802
        self._drag_start = None
        event.accept()
        if event.button() == Qt.LeftButton and self.rect().contains(event.position().toPoint()):
            path, mods = self.path, event.modifiers()
            # Open once this click is over (opening rebuilds the board under the pointer).
            QTimer.singleShot(0, lambda: self.clicked.emit(path, mods))

    def mouseDoubleClickEvent(self, event: Any) -> None:  # noqa: N802
        event.accept()
        if event.button() == Qt.LeftButton:
            path, mods = self.path, event.modifiers()
            QTimer.singleShot(0, lambda: self.double_clicked.emit(path, mods))

    def contextMenuEvent(self, event: Any) -> None:  # noqa: N802
        self.build_menu().exec(event.globalPos())

    def build_menu(self) -> QMenu:
        menu = QMenu(self)

        def command(text: str, name: str) -> None:
            menu.addAction(text, lambda: self.command_requested.emit(name, self.path))

        if self.where == HERE:
            menu.addAction("Open in New Window", lambda: self.open_in_new_window.emit(self.path))
            others = self.other_windows() if self.other_windows is not None else []
            if others:
                targets = menu.addMenu("Move to Window")
                for title, window_id in others:
                    targets.addAction(title, lambda w=window_id: self.command_requested.emit("move:" + w, self.path))
        elif self.where == OTHER:
            command("Show in Its Window", "file.switch_to")
            command("Move to This Window", "bring")
        else:
            command("Reopen", "file.reopen")
            if self.unsaved:
                command("Save As\u2026" if self.draft else "Save", "file.save_closed")
        if self.unsaved and self.where != OTHER:
            command("Discard Unsaved Changes\u2026", "file.discard_changes")
        if not self.draft:
            menu.addSeparator()
            menu.addAction("Reveal in Explorer", lambda: _reveal(self.path))
            menu.addAction("Copy Path", lambda: _copy_path(self.path))
        if self.where != HERE:
            if self.where == CLOSED:
                menu.addSeparator()
                menu.addAction("Remove from List", lambda: self.close_requested.emit(self.path))
            return menu
        if self.missing:
            menu.addAction("Locate File\u2026", lambda: self.locate_requested.emit(self.path))
        if self.menu_extras is not None:
            self.menu_extras(menu, self.path)
        menu.addSeparator()
        colours = menu.addMenu("Set Colour")
        colours.setEnabled(not self.draft)
        for name, swatch in PALETTE.items():
            action = colours.addAction(_swatch_icon(swatch), name.title(),
                                       lambda n=name: self.color_requested.emit(self.path, n))
            action.setCheckable(True)
            action.setChecked(name == self.color_name)
        remove = menu.addAction("Remove Colour", lambda: self.color_requested.emit(self.path, ""))
        remove.setEnabled(bool(self.color_name))
        menu.addSeparator()
        menu.addAction("Close", lambda: self.close_requested.emit(self.path))
        menu.addAction("Close Others", lambda: self.close_others_requested.emit(self.path))
        menu.addAction("Close All", lambda: self.close_all_requested.emit())
        return menu


def _swatch_icon(color: str) -> QIcon:
    pixmap = QPixmap(12, 12)
    pixmap.fill(QColor(color))
    return QIcon(pixmap)


def _reveal(path: str) -> None:
    from PySide6.QtGui import QDesktopServices

    QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(path).parent)))


def _copy_path(path: str) -> None:
    from PySide6.QtWidgets import QApplication

    QApplication.clipboard().setText(path)


def _row_pixmap(image: QImage | None, ratio: float) -> QPixmap:
    """The thumbnail fitted into the row's frame (or a placeholder)."""
    size = THUMB * ratio
    pixmap = QPixmap(size)
    pixmap.setDevicePixelRatio(ratio)
    pixmap.fill(QColor(14, 16, 20))
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
    if image is not None:
        scaled = image.scaled(size, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        scaled.setDevicePixelRatio(ratio)
        painter.drawImage((THUMB.width() - scaled.width() / ratio) / 2,
                          (THUMB.height() - scaled.height() / ratio) / 2, scaled)
    painter.end()
    return pixmap


class ElidedLabel(QLabel):
    """One line of text, shortened with "…" to the width it has (so it never widens its row)."""

    def __init__(self, text: str, mode: Any, parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self._mode = mode

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return QSize(20, super().minimumSizeHint().height())

    def paintEvent(self, _event: Any) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setPen(self.palette().color(self.foregroundRole()))
        painter.drawText(self.contentsRect(), Qt.AlignLeft | Qt.AlignVCenter,
                         self.fontMetrics().elidedText(self.text(), self._mode, self.contentsRect().width()))


class FilesPanel(QWidget):
    """The lists of open and closed boards; one instance per host window."""

    def __init__(self, ui: Any, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.ui = ui
        self.cache = ThumbnailCache()
        self.rows: list[FileRow] = []         # this window's boards
        self.other_rows: list[FileRow] = []   # boards of the other windows
        self.closed_rows: list[FileRow] = []
        self.headers: list[QWidget] = []
        self.setAcceptDrops(True)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 4, 6, 6)
        layout.setSpacing(4)
        self.toolbar = QWidget(self)
        tools = QHBoxLayout(self.toolbar)
        tools.setContentsMargins(0, 0, 0, 0)
        tools.setSpacing(4)
        self.save_all = self._tool("Save All", "file.save_all", "Save every board with unsaved changes")
        self.close_all = self._tool("Close All", "file.close_all", "Close every board in this window. Unsaved "
                                    "changes are kept in the Closed list")
        tools.addWidget(self.save_all)
        tools.addWidget(self.close_all)
        tools.addStretch(1)
        layout.addWidget(self.toolbar)
        self.scroll = QScrollArea(self)
        self.scroll.setObjectName("filesScroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)  # the names shorten instead
        self.scroll.setFrameShape(QFrame.NoFrame)
        host = QWidget(self.scroll)
        host.setObjectName("filesHost")
        self.list_layout = QVBoxLayout(host)
        self.list_layout.setContentsMargins(0, 0, 0, 0)
        self.list_layout.setSpacing(3)
        self.list_layout.addStretch(1)
        self.scroll.setWidget(host)
        layout.addWidget(self.scroll)
        self.empty = QLabel("No boards open in this window.\n"
                            "Open one (File > Open) and it appears here.", self)
        self.empty.setObjectName("filesEmpty")
        self.empty.setAlignment(Qt.AlignCenter)
        self.empty.setWordWrap(True)
        layout.addWidget(self.empty)
        self.refresh()

    def _tool(self, text: str, command: str, tip: str) -> QToolButton:
        button = QToolButton(self.toolbar)
        button.setText(text)
        button.setToolTip(tip)
        button.setFocusPolicy(Qt.NoFocus)
        # Both rebuild the list the button is in: let the click finish first.
        button.clicked.connect(lambda: QTimer.singleShot(0, lambda: self.ui.app.run_command(command)))
        return button

    def sizeHint(self) -> QSize:  # noqa: N802
        """As tall as its rows (the sidebar gives it that height, up to a share)."""
        margins = self.layout().contentsMargins()
        inner = self.list_layout.sizeHint().height() if self._any() else self.empty.heightForWidth(260)
        if not self.toolbar.isHidden():
            inner += self.toolbar.sizeHint().height() + self.layout().spacing()
        return QSize(300, inner + margins.top() + margins.bottom())

    def _any(self) -> bool:
        return bool(self.rows or self.other_rows or self.closed_rows)

    def _add(self, widget: QWidget) -> None:
        self.list_layout.insertWidget(self.list_layout.count() - 1, widget)
        widget.show()

    def _header(self, text: str, toggles: bool = False) -> None:
        """The title of a section; the Closed one folds its rows away."""
        header: Any
        if toggles:
            header = QToolButton(self.scroll.widget())
            header.setArrowType(Qt.DownArrow if self._closed_shown() else Qt.RightArrow)
            header.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
            header.setAutoRaise(True)
            header.setFocusPolicy(Qt.NoFocus)
            header.clicked.connect(lambda: QTimer.singleShot(0, self.toggle_closed))
        else:
            header = QLabel(self.scroll.widget())
        header.setText(text)
        header.setObjectName("filesSection")
        header.setStyleSheet("#filesSection { color: #8b93a1; font-size: 11px; font-weight: bold;"
                             " border: none; background: transparent; padding: 4px 2px 1px 2px; }")
        self.headers.append(header)
        self._add(header)

    def _closed_shown(self) -> bool:
        return bool(self.ui.settings.value(CLOSED_SHOWN_SETTING, True, type=bool))

    def toggle_closed(self) -> None:
        self.ui.settings.setValue(CLOSED_SHOWN_SETTING, not self._closed_shown())
        self.refresh()

    def _row(self, board: dict[str, Any], where: str) -> FileRow:
        files = self.ui.service("files")
        path = board["path"]
        row = FileRow(path, files.board_image(path), self.scroll.widget(), board["name"], where,
                      files.in_library(path))
        row.set_state(bool(board.get("active")) and where == HERE, board["unsaved"])
        row.command_requested.connect(self._run)
        if not row.draft:
            row.set_color(files.file_color(path))
        if where == HERE:
            row.clicked.connect(self._on_click)
            row.double_clicked.connect(self._on_double_click)
            row.open_in_new_window.connect(self._open_new_window)
            row.dropped_on.connect(self._on_drop)
            row.set_missing(files.file_missing(path))
            row.locate_requested.connect(lambda p: self.ui.app.run_command("file.relocate", p))
            row.color_requested.connect(lambda p, n: self.ui.app.run_command("file.set_color", p, n))
            row.close_requested.connect(lambda p: self.ui.app.run_command("file.close", p))
            row.close_others_requested.connect(lambda p: self.ui.app.run_command("file.close_others", p))
            row.close_all_requested.connect(lambda: self.ui.app.run_command("file.close_all"))
            row.other_windows = lambda: [(title, record["id"]) for title, record in files.windows.titled()]
            row.menu_extras = self._menu_extras
        elif where == OTHER:
            row.clicked.connect(lambda p, _m: self._run("file.switch_to", p))
        else:
            row.clicked.connect(lambda p, _m: self._run("file.reopen", p))
            row.close_requested.connect(lambda p: self._run("file.forget_closed", p))
        self._add(row)
        return row

    def _run(self, command: str, path: str) -> None:
        """What a row's menu asks for, once the menu and the click are over (the list is rebuilt)."""
        if command == "bring":
            run = lambda: self.ui.service("files").windows.bring_here(path)  # noqa: E731
        elif command.startswith("move:"):
            run = lambda: self.ui.app.run_command("file.move_to_window", path, command[5:])  # noqa: E731
        else:
            run = lambda: self.ui.app.run_command(command, path)  # noqa: E731
        QTimer.singleShot(0, run)

    def refresh(self) -> None:
        """Re-read the boards (this window's in their fixed order); keep the scroll position."""
        bar = self.scroll.verticalScrollBar()
        position = bar.value()
        for widget in [*self.rows, *self.other_rows, *self.closed_rows, *self.headers]:
            self.list_layout.removeWidget(widget)
            widget.hide()
            widget.deleteLater()
        self.rows, self.other_rows, self.closed_rows, self.headers = [], [], [], []
        files = self.ui.service("files")
        files.check_availability()  # background, throttled: never blocks the panel
        boards, others, closed = files.open_boards(), files.windows.titled(), files.closed_boards()
        if boards:
            self._header(f"OPEN \u00b7 {len(boards)}" if not others else f"THIS WINDOW \u00b7 {len(boards)}")
            self.rows = [self._row(board, HERE) for board in boards]
        for title, record in others:
            if record["boards"]:
                self._header(f"{title.upper()} \u00b7 {len(record['boards'])}")
                self.other_rows += [self._row(board, OTHER) for board in record["boards"]]
        if closed:
            unsaved = sum(b["unsaved"] for b in closed)
            self._header(f"CLOSED \u00b7 {len(closed)}" + (f" ({unsaved} unsaved)" if unsaved else ""), toggles=True)
            if self._closed_shown():
                self.closed_rows = [self._row(board, CLOSED) for board in closed]
        self.empty.setVisible(not self._any() and not closed)
        self.scroll.setVisible(self._any() or bool(closed))
        self.toolbar.setVisible(bool(boards))
        self._sync_tools(boards)
        self.updateGeometry()
        self.list_layout.activate()
        bar.setValue(min(position, bar.maximum()))

    def _sync_tools(self, boards: list[dict[str, Any]]) -> None:
        count = sum(b["unsaved"] for b in boards)
        self.save_all.setText(f"Save All ({count})" if count else "Save All")
        self.save_all.setEnabled(bool(count))

    def sync_unsaved(self) -> None:
        """Update the marks without rebuilding: which board is the current one, and which have
        unsaved changes."""
        boards = self.ui.service("files").open_boards()
        state = {b["path"]: b for b in boards}
        for row in self.rows:
            board = state.get(row.path)
            if board is not None:
                row.set_state(board["active"], board["unsaved"])
        self._sync_tools(boards)

    def dragEnterEvent(self, event: Any) -> None:  # noqa: N802
        if event.mimeData().hasFormat(ROW_MIME):
            event.acceptProposedAction()

    def dropEvent(self, event: Any) -> None:  # noqa: N802
        """A board dragged here from another window's list, dropped beside the rows."""
        self._on_drop(bytes(event.mimeData().data(ROW_MIME)).decode("utf-8"), "")
        event.acceptProposedAction()

    def _menu_extras(self, menu: QMenu, path: str) -> None:
        """Entries other plugins add to a row's menu (the Board Library's Show in Library)."""
        for extra in self.ui.contributions(ROW_MENU_POINT):
            try:
                extra(menu, path)
            except Exception:  # noqa: BLE001 - a broken extra never takes the menu down
                logging.getLogger(__name__).exception("A Files panel menu entry failed")

    def _on_click(self, path: str, _mods: Any) -> None:
        # Switching is prompt-free: unsaved work is a temporary state that resumes
        # when the user switches back.
        self.ui.app.run_command("file.switch_to", path)

    def _on_drop(self, dragged: str, target: str) -> None:
        if any(row.path == dragged for row in self.rows):
            if target:
                self.ui.app.run_command("file.reorder_open_files", dragged, target)
        elif not self.ui.service("files").windows.bring_here(dragged):  # from another window's list
            self._run("file.reopen", dragged)  # or from this one's Closed list

    def _on_double_click(self, path: str, mods: Any) -> None:
        pref = open_preference(self.ui.settings)
        shift = bool(mods & Qt.ShiftModifier)
        new_window = (pref == "new") != shift  # Shift forces the opposite of the preference
        if new_window:
            self._open_new_window(path)
        else:
            self.ui.app.run_command("file.switch_to", path)

    def _open_new_window(self, path: str) -> None:
        self.ui.app.run_command("file.open_in_new_window", path)


def activate_files_panel_ui(ui: Any) -> None:
    """Register the Files panel tab and keep its rows in sync with the session."""
    service = type("FilesPanelService", (), {"panels": []})()
    ui.provide_service("files_panel", service)
    ui.declare_extension_point(ROW_MENU_POINT, "callable(menu, path): more entries in a Files panel row's menu")

    def make_panel(_parent: Any = None) -> FilesPanel:
        panel = FilesPanel(ui)
        service.panels.append(panel)
        return panel

    def dispose_panel(panel: QWidget) -> None:
        if panel in service.panels:
            service.panels.remove(panel)

    ui.panel(PanelType(id="files", title="Files", icon="files", color="#e8863c", factory=make_panel,
                       dispose=dispose_panel, order=30, tab_group="browse", popup_keys=("Alt+F",), popup_size=(300, 420),
                       float_size=(300, 380), stretch=0, max_share=0.4,
                       keywords="recent files boards scenes open closed switch windows unsaved save all"))

    def refresh_all(_event: Any = None) -> None:
        for panel in list(service.panels):
            panel.refresh()

    def sync_unsaved(_event: Any = None) -> None:
        for panel in list(service.panels):
            panel.sync_unsaved()

    # The list changes when a file is opened/saved (recent order) or the document changes.
    ui.on_ui("canvas.refreshed", lambda _e: [p.sync_unsaved() for p in list(service.panels)])
    ui.on("revision.changed", sync_unsaved)
    ui.on("document.replaced", refresh_all)
    ui.on("scene.saved", refresh_all)
    ui.on("scene.opened", refresh_all)
    ui.on_ui("files.changed", refresh_all)
    ui.on_ui("files.windows_changed", refresh_all)

    def availability_changed(_event: Any = None) -> None:
        files = ui.service("files")
        for panel in list(service.panels):
            for row in panel.rows:
                row.set_missing(files.file_missing(row.path))

    ui.on_ui("files.availability_changed", availability_changed)

    def color_changed(event: Any) -> None:
        # Only the colour strip of the one row: no rebuild, so thumbnails are not touched.
        path = (event.payload if hasattr(event, "payload") else event or {}).get("path")
        color = ui.service("files").file_color(path) if path else None
        for panel in list(service.panels):
            for row in panel.rows:
                if row.path == path:
                    row.set_color(color)

    ui.on_ui("files.color_changed", color_changed)

    # A row dragged onto a canvas does nothing (as before its drag carried the file's URL, which
    # would otherwise open the file through the scene drop).
    ui.contribute("ingest.handlers", IngestHandler("file.row", -20, lambda m: m.hasFormat(ROW_MIME),
                                                   lambda m: None, lambda *_a: "handled"), order=-20)

    # ---- Commands -----------------------------------------------------------------------------

    def open_in_new_window(path: str | None = None) -> bool:
        """Give a board a window of its own (default: the current one). It moves there with its
        unsaved changes; a board is only ever open in one window."""
        files = ui.service("files")
        ident = board_ident(path) if path else files.current_board()
        if ident is None:
            ui.status("There is nothing on this board yet")
            return False
        if files.unlisted(ident):
            ui.status("The agent's board stays in the window of its agent")
            return False
        return files.windows.open_new(ident)

    def set_open_pref(value: str) -> str:
        """Set the *Open files on double-click* preference ("current" or "new")."""
        return set_open_preference(ui.settings, value)

    def _open() -> list[str]:
        return [b["path"] for b in ui.service("files").open_boards()]

    def cycle(direction: int = 1) -> bool:
        """Go to the next/previous board in the Files panel's order (this window's)."""
        files = _open()
        if not files:
            ui.status("No boards open in this window")
            return False
        current = ui.service("files").current_board()
        if current in files:
            index = (files.index(current) + direction) % len(files)
        else:
            index = 0 if direction > 0 else len(files) - 1
        ui.app.run_command("file.switch_to", files[index])
        return True

    def jump(n: int) -> bool:
        """Jump to the n-th open file (1-based)."""
        files = _open()
        if not 1 <= n <= len(files):
            ui.status(f"No open file #{n}")
            return False
        ui.app.run_command("file.switch_to", files[n - 1])
        return True

    ui.command("open_in_new_window", open_in_new_window, undoable=False)
    ui.command("set_open_pref", set_open_pref, undoable=False, echo=False)
    ui.command("cycle", cycle, undoable=False)
    ui.command("jump", jump, undoable=False)

    a = ui.action
    a("file.open_in_new_window", "file.open_in_new_window", "Open in New Window",
      keywords="detach pop out separate window scene move", category="File", icon="float",
      enabled=lambda: len(_open()) > 1)
    a("file.pref_current", "file.set_open_pref", "Open on Double-Click: Current Window",
      args=("current",), keywords="preference double click opening", category="File", group="file.open_pref",
      checked=lambda: open_preference(ui.settings) == "current")
    a("file.pref_new", "file.set_open_pref", "Open on Double-Click: New Window",
      args=("new",), keywords="preference double click opening", category="File", group="file.open_pref",
      checked=lambda: open_preference(ui.settings) == "new")
    a("file.cycle", "file.cycle", "Next Open Board", args=(1,),
      keywords="cycle next previous open switch", category="File", icon="next_file")
    for n in range(1, 10):
        a(f"file.jump_{n}", "file.jump", f"Open Board {n}", args=(n,),
          keywords=f"jump open file {n} switch", category="File")

    ui.menu("canvas", "file.open_in_new_window", path="File/Files && Paths", group="file.close", order=3)
    ui.menu("canvas", "file.cycle", path="File/Files && Paths", group="file.close", order=0)
    ui.menu("canvas", "file.pref_current", path="File/Preferences/File Opening", group="file.open_pref", order=0)
    ui.menu("canvas", "file.pref_new", path="File/Preferences/File Opening", group="file.open_pref", order=1)
    ui.place_submenu("canvas", "File/Preferences/File Opening", "file.watch", 0, icon="folder")

    # Keybindings (all free per the design doc's keymap audit).
    ui.bind("Ctrl+Shift+O", "file.open_in_new_window")
    for n in range(1, 10):
        ui.bind(f"Ctrl+Shift+{n}", f"file.jump_{n}")