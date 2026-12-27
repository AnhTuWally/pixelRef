"""Scene thumbnails and the start panel.

Saving a scene renders the board into a small JPEG kept in the file's
``thumbnail`` section (near the top of the file, so it can be read without
loading the scene). On an empty board each canvas view shows the start panel:
Open, and the recent files with their thumbnails, names, folders and dates. It is
glass (``ui/glass.py``) in front of the last board's picture, or of the one pointed at.
"""

from __future__ import annotations

import base64
import logging
from datetime import datetime
from pathlib import Path
from typing import Any

from PySide6.QtCore import QBuffer, QByteArray, QEvent, QIODevice, QObject, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QImage, QPainter, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLayout,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from pixelref.plugin_api import APP_VERSION, read_thumbnail
from pixelref.plugin_api.ui import glass, logo_pixmap
from pixelref.ui.icons import icon_file

from .start_glass import Backdrop, fitted, rounded, style
from .workspace import path_key

THUMBNAIL_SIZE = 320       # longest side of the stored thumbnail, in pixels
CARD_THUMB = QSize(144, 86)
RESUME_THUMB = QSize(64, 38)
CARD_MARGIN = 5
MAX_CARDS = 6
CARD_ROWS_POINT = "start.card_rows"  # callables () -> (title, [file paths]) or None: rows above Recent


# ---- Thumbnails ------------------------------------------------------------------------------------


def render_thumbnail(canvas: Any, max_side: int = THUMBNAIL_SIZE) -> dict[str, Any] | None:
    """The board as a thumbnail section, or None when it's empty."""
    items = [item for item in canvas.visible_content_items()
             if not any(getattr(p, "is_content", False) for p in _ancestors(item))]
    if not items:
        return None
    image = canvas.render_items(items, opaque=True, max_side=max_side, final=False)
    if image is None or image.isNull():
        return None
    data = QByteArray()
    buffer = QBuffer(data)
    buffer.open(QIODevice.WriteOnly)
    image.convertToFormat(QImage.Format_RGB32).save(buffer, "JPG", 82)
    buffer.close()
    return {"mime": "image/jpeg", "width": image.width(), "height": image.height(), "encoding": "base64",
            "data": base64.b64encode(bytes(data)).decode("ascii"),
            "updated": datetime.now().isoformat(timespec="seconds")}


def _ancestors(item: Any) -> list[Any]:
    found, parent = [], item.parentItem()
    while parent is not None:
        found.append(parent)
        parent = parent.parentItem()
    return found


def thumbnail_image(section: dict[str, Any] | None) -> QImage | None:
    if not section or section.get("encoding", "base64") != "base64":
        return None
    try:
        raw = base64.b64decode(section.get("data", ""), validate=True)
    except (ValueError, TypeError):
        return None
    image = QImage()
    return image if image.loadFromData(raw) and not image.isNull() else None


class ThumbnailCache:
    """Recent files' thumbnails, re-read only when a file changes."""

    def __init__(self) -> None:
        self._cache: dict[str, tuple[float, QImage | None]] = {}

    def get(self, path: str) -> QImage | None:
        try:
            mtime = Path(path).stat().st_mtime
        except OSError:
            return None
        cached = self._cache.get(path)
        if cached is not None and cached[0] == mtime:
            return cached[1]
        image = thumbnail_image(read_thumbnail(path))
        self._cache[path] = (mtime, image)
        return image


# ---- The start panel -----------------------------------------------------------------------------------


LIBRARY_COLOR = "#c9a86a"  # the Board Library's own colour


class RecentCard(QFrame):
    """One recent file: thumbnail, name, folder and date. Click to open it."""

    clicked = Signal(str)
    pointed = Signal(object)  # its picture when the pointer comes, None when it leaves

    def __init__(self, path: str, image: QImage | None, parent: QWidget | None = None,
                 in_library: bool = False) -> None:
        super().__init__(parent)
        self.path = path
        self.in_library = in_library
        self.image = image
        self.setObjectName("recentCard")
        self.is_open = False
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedWidth(CARD_THUMB.width() + 2 * CARD_MARGIN + 2)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(CARD_MARGIN, CARD_MARGIN, CARD_MARGIN, CARD_MARGIN)
        layout.setSpacing(2)
        self.thumb = QLabel(self)
        self.thumb.setObjectName("recentThumb")
        self.thumb.setFixedSize(CARD_THUMB)
        self.thumb.setAlignment(Qt.AlignCenter)
        self.thumb.setPixmap(_card_pixmap(image, self.devicePixelRatioF()))
        file = Path(path)
        self.name = QLabel(self)
        self.name.setObjectName("recentName")
        bold = QFont(self.font())
        bold.setBold(True)
        self.name.setText(QFontMetrics(bold).elidedText(file.stem, Qt.ElideRight, CARD_THUMB.width() - 2))
        self.folder = QLabel(self)
        self.folder.setObjectName("recentPath")
        if in_library:  # the library's own folder says nothing: show its mark instead
            self.folder.setText(f"<img src='{icon_file('library', 12, LIBRARY_COLOR)}'> Library")
        else:
            self.folder.setText(self.folder.fontMetrics().elidedText(
                file.parent.name or str(file.parent), Qt.ElideMiddle, CARD_THUMB.width() // 2 - 6))
        self.when = self.saved = ""
        try:
            saved = datetime.fromtimestamp(file.stat().st_mtime)
        except OSError:
            pass
        else:
            now = datetime.now()
            self.when = (saved.strftime("%H:%M") if saved.date() == now.date() else
                         f"{saved.day} {saved:%b}" if saved.year == now.year else f"{saved:%b %Y}")
            self.saved = saved.strftime("%d %b %Y, %H:%M")
        self.date = QLabel(self)
        self.date.setObjectName("recentPath")
        layout.addWidget(self.thumb)
        layout.addWidget(self.name)
        line = QHBoxLayout()
        line.setSpacing(4)
        line.addWidget(self.folder)
        line.addStretch(1)
        line.addWidget(self.date)
        layout.addLayout(line)
        self.set_open(False)

    def enterEvent(self, event: Any) -> None:  # noqa: N802
        super().enterEvent(event)
        self.pointed.emit(self.image)

    def leaveEvent(self, event: Any) -> None:  # noqa: N802
        super().leaveEvent(event)
        self.pointed.emit(None)

    def set_open(self, is_open: bool) -> None:
        """Mark a file that is already in this window's Files list: clicking switches to it."""
        self.is_open = is_open
        self.date.setText("Already open" if is_open else self.when)
        self.setToolTip(f"{'Switch to' if is_open else 'Open'} {self.path}"
                        + (f"\nSaved {self.saved}" if self.saved else ""))

    def mousePressEvent(self, event: Any) -> None:  # noqa: N802
        # Take the press: ignored, it would reach the canvas below, which would then
        # never see the matching release and act as if the button stayed down.
        event.accept()

    def mouseReleaseEvent(self, event: Any) -> None:  # noqa: N802
        event.accept()
        if event.button() == Qt.LeftButton and self.rect().contains(event.position().toPoint()):
            path = self.path
            # Open once this click is over (opening rebuilds the board under the pointer).
            QTimer.singleShot(0, lambda: self.clicked.emit(path))


class ResumeCard(QFrame):
    """The Untitled draft kept from the last close (Session Resume is off, so it
    wasn't reopened automatically). Click to bring it back."""

    clicked = Signal()

    def __init__(self, image: QImage | None, subtitle: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("resumeCard")
        self.setCursor(Qt.PointingHandCursor)
        self.setToolTip("Resume the Untitled board you were working on last")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(CARD_MARGIN, CARD_MARGIN, CARD_MARGIN, CARD_MARGIN)
        layout.setSpacing(8)
        self.thumb = QLabel(self)
        self.thumb.setObjectName("recentThumb")
        self.thumb.setFixedSize(RESUME_THUMB)
        self.thumb.setAlignment(Qt.AlignCenter)
        self.thumb.setPixmap(_card_pixmap(image, self.devicePixelRatioF(), RESUME_THUMB))
        self.name = QLabel("Resume Last Session", self)
        self.name.setObjectName("recentName")
        self.folder = QLabel("Untitled board · unsaved", self)
        self.folder.setObjectName("recentPath")
        self.date = QLabel(subtitle, self)
        self.date.setObjectName("recentPath")
        layout.addWidget(self.thumb)
        texts = QVBoxLayout()
        texts.setSpacing(0)
        line = QHBoxLayout()
        line.setSpacing(8)
        line.addWidget(self.name)
        line.addWidget(self.folder)
        line.addStretch(1)
        texts.addLayout(line)
        texts.addWidget(self.date)
        layout.addLayout(texts, 1)

    def update_content(self, image: QImage | None, subtitle: str) -> None:
        self.thumb.setPixmap(_card_pixmap(image, self.devicePixelRatioF(), RESUME_THUMB))
        self.date.setText(subtitle)

    def mousePressEvent(self, event: Any) -> None:  # noqa: N802
        event.accept()

    def mouseReleaseEvent(self, event: Any) -> None:  # noqa: N802
        event.accept()
        if event.button() == Qt.LeftButton and self.rect().contains(event.position().toPoint()):
            QTimer.singleShot(0, self.clicked.emit)


def _card_pixmap(image: QImage | None, ratio: float, size: QSize = CARD_THUMB) -> QPixmap:
    """The thumbnail fitted into the card's frame (or a placeholder)."""
    if image is not None:
        return rounded(fitted(image, size, ratio), 5.0)
    pixmap = QPixmap(size * ratio)
    pixmap.setDevicePixelRatio(ratio)
    pixmap.fill(QColor(8, 11, 19, 150))
    painter = QPainter(pixmap)
    painter.setPen(QColor("#a9b6c3"))
    painter.drawText(0, 0, size.width(), size.height(), Qt.AlignCenter, "No preview" if size.width() > 80 else "–")
    painter.end()
    return rounded(pixmap, 5.0)


STYLE = """
#startPanel { background: transparent; border: none; }
#startPanel QLabel, #startPanel QCheckBox, #startPanel QWidget#startGrid { background: transparent; }
#startTitle { color: #ffffff; font-size: 14px; font-weight: bold; }
#startHint { color: #ccd5e0; font-size: 11px; }
#startVersion { color: #b3bfcd; font-size: 11px; }
#startSection { color: #e4eaf2; font-size: 11px; font-weight: bold; }
#recentCard { background: rgba(255, 255, 255, 12); border: 1px solid rgba(255, 255, 255, 26); border-radius: 9px; }
#recentCard:hover { background: rgba(@edge, 40); border-color: rgba(@edge, 230); }
#resumeCard { background: rgba(@fill, 60); border: 1px solid rgba(@fill, 220); border-radius: 9px; }
#resumeCard:hover { background: rgba(@fill, 110); }
#recentName { color: #ffffff; font-weight: bold; }
#recentPath { color: #b3bfcd; font-size: 11px; }
#resumeCheckbox { color: #d5dce6; font-size: 11px; }
#setupHint { color: #b3bfcd; font-size: 11px; }
#startPanel QPushButton { color: #ffffff; background: rgba(255, 255, 255, 22); border: 1px solid rgba(255, 255, 255, 48);
    border-radius: 6px; padding: 3px 10px; }
#startPanel QPushButton:hover { background: rgba(@edge, 50); border-color: rgba(@edge, 220); }
#startPanel QPushButton#startOpenButton { background: rgba(@fill, 200); border-color: rgba(@fill, 255); font-weight: bold; }
#startPanel QPushButton#startOpenButton:hover { background: rgba(@fill, 255); border-color: rgba(255, 255, 255, 190); }
"""
RADIUS = 11.0
HOVER_MS = 110  # pointing at a card this long shows its board behind the panel
SETUP_HINT = ('<a href="setup" style="color:#a9cbf7; text-decoration:none;">{text}</a>'
              ' &nbsp;·&nbsp; <a href="hide" style="color:#b3bfcd; text-decoration:none;">Hide</a>')


class StartPanel(QFrame):
    """Shown over an empty board: Open… and the recent files."""

    def __init__(self, ui: Any, view: Any, cache: ThumbnailCache) -> None:
        super().__init__(view.viewport())
        self.ui = ui
        self.view = view
        self.cache = cache
        self.setObjectName("startPanel")
        self.setStyleSheet(style(STYLE))
        self.backdrop = Backdrop(self, self._repaint)
        self._latest: QImage | None = None  # the picture behind it while no card is pointed at
        self._pointed: QImage | None = None
        self._hover = QTimer(self)
        self._hover.setSingleShot(True)
        self._hover.setInterval(HOVER_MS)
        self._hover.timeout.connect(lambda: self.backdrop.show(self._pointed or self._latest))
        glass.look.changed.connect(self._look_changed)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 9)
        layout.setSpacing(6)
        # The panel is always exactly as big as its contents (fonts from the style
        # sheet, cards added later): a size computed once goes stale and clips.
        layout.setSizeConstraint(QLayout.SetFixedSize)
        header = QHBoxLayout()
        header.setSpacing(8)
        logo = QLabel(self)
        logo.setPixmap(logo_pixmap(30, self.devicePixelRatioF()))
        titles = QVBoxLayout()
        titles.setSpacing(0)
        self.title = QLabel("Your board is empty", self)
        self.title.setObjectName("startTitle")
        self.hint = QLabel(self)
        self.hint.setObjectName("startHint")
        self.version = QLabel(f"pixelRef {APP_VERSION}", self)
        self.version.setObjectName("startVersion")
        titles.addWidget(self.title)
        titles.addWidget(self.hint)
        header.addWidget(logo, 0, Qt.AlignVCenter)
        header.addLayout(titles, 1)
        self.open_button = QPushButton("Open…", self)
        self.open_button.setObjectName("startOpenButton")
        self.open_button.setFocusPolicy(Qt.NoFocus)
        self.open_button.clicked.connect(lambda: ui.app.run_command("file.open"))
        self.guide_button = QPushButton("Getting Started", self)
        self.guide_button.setObjectName("gettingStartedButton")
        self.guide_button.setToolTip("A short tour of pixelRef: the basic and advanced features")
        self.guide_button.setFocusPolicy(Qt.NoFocus)
        self.guide_button.clicked.connect(lambda: ui.app.run_command("help.getting_started"))
        header.addWidget(self.guide_button, 0, Qt.AlignVCenter)
        header.addWidget(self.open_button, 0, Qt.AlignVCenter)
        layout.addLayout(header)
        self.resume_checkbox = QCheckBox("Resume Last Session on Launch", self)
        self.resume_checkbox.setObjectName("resumeCheckbox")
        self.resume_checkbox.setFocusPolicy(Qt.NoFocus)
        self.resume_checkbox.setToolTip(
            "Reopen the files you had open, and the board you were on, next time pixelRef starts")
        self.resume_checkbox.toggled.connect(lambda checked: ui.app.run_command("file.set_resume_enabled", checked))
        # A one-line link, shown only while a plugin (Windows Integration) says something is left to set up.
        self.setup_hint = QLabel(self)
        self.setup_hint.setObjectName("setupHint")
        self.setup_hint.setTextFormat(Qt.RichText)
        self.setup_hint.setTextInteractionFlags(Qt.LinksAccessibleByMouse)
        self.setup_hint.linkActivated.connect(self._setup_link)
        self.setup_hint.hide()
        layout.addWidget(self.setup_hint)
        # Rows other plugins offer (the Board Library's Favourites): one row of cards each, above Recent.
        self.extra_host = QWidget(self)
        self.extra_host.setObjectName("startGrid")
        self.extra_layout = QVBoxLayout(self.extra_host)
        self.extra_layout.setContentsMargins(0, 0, 0, 0)
        self.extra_layout.setSpacing(6)
        self.extra_host.hide()
        layout.addWidget(self.extra_host)
        self.extra_cards: list[RecentCard] = []
        self.recent_title = QLabel("Recent", self)
        self.recent_title.setObjectName("startSection")
        layout.addWidget(self.recent_title)
        self.grid_host = QWidget(self)
        self.grid_host.setObjectName("startGrid")
        self.grid = QGridLayout(self.grid_host)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setSpacing(6)
        layout.addWidget(self.grid_host)
        footer = QHBoxLayout()
        footer.setSpacing(12)
        footer.addWidget(self.resume_checkbox)
        footer.addStretch(1)
        footer.addWidget(self.version)
        layout.addLayout(footer)
        self.cards: list[RecentCard] = []
        self.resume_card: ResumeCard | None = None
        self._filter = _ResizeWatcher(self)
        view.viewport().installEventFilter(self._filter)
        self.hide()

    # ---- The glass -----------------------------------------------------------------------------

    def paintEvent(self, _event: Any) -> None:  # noqa: N802
        painter = QPainter(self)
        self.backdrop.paint_panel(painter, self.geometry(), RADIUS)
        painter.end()

    def paint_behind(self, painter: QPainter) -> None:
        """Called by the view, which paints its messages on top."""
        self.backdrop.paint(painter)

    def _repaint(self) -> None:
        if self.isVisible():
            self.view.viewport().update()
            self.update()

    def _card_pointed(self, image: QImage | None) -> None:
        self._pointed = image
        self._hover.start()

    def _look_changed(self) -> None:
        self.backdrop.refresh()
        sheet = style(STYLE)
        if sheet != self.styleSheet():
            self.setStyleSheet(sheet)

    def hideEvent(self, event: Any) -> None:  # noqa: N802
        super().hideEvent(event)
        self._hover.stop()
        self._pointed = None
        if self.isHidden():  # (not just the view in another workspace)
            self.backdrop.clear()

    # The panel is a card over the board: clicks on it never reach the canvas.
    def mousePressEvent(self, event: Any) -> None:  # noqa: N802
        event.accept()

    def mouseReleaseEvent(self, event: Any) -> None:  # noqa: N802
        event.accept()

    def mouseDoubleClickEvent(self, event: Any) -> None:  # noqa: N802
        event.accept()

    def sync_resume_checkbox(self) -> None:
        """Reflect the Session Resume setting. It is always shown: this is where someone looking
        at an empty board for the first time can find (and turn off) restoring their workspace."""
        recovery = self.ui.service("recovery")
        if recovery is None:
            return
        blocked = self.resume_checkbox.blockSignals(True)
        self.resume_checkbox.setChecked(recovery.resume_enabled)
        self.resume_checkbox.blockSignals(blocked)

    def sync_setup_hint(self) -> None:
        """The quiet "Set up pixelRef for Windows…" line: only while the windows_shell service has
        something to offer (not set up, and the user hasn't hidden the hint)."""
        service = self.ui.service("windows_shell")
        text = service.hint() if service is not None else ""
        if text:
            self.setup_hint.setText(SETUP_HINT.format(text=text))
            self.setup_hint.setToolTip(service.hint_tooltip())
        self.setup_hint.setVisible(bool(text))

    def _setup_link(self, link: str) -> None:
        service = self.ui.service("windows_shell")
        if service is None:
            return
        if link == "hide":
            service.hide_hint()
        else:
            service.show_settings()
        self.sync_setup_hint()

    def _update_resume_card(self) -> None:
        """A kept Untitled draft, offered back when Session Resume itself is off
        (it reopens the draft automatically when the setting is on)."""
        recovery = self.ui.service("recovery")
        info = recovery.resumable_untitled() if recovery is not None else None
        if info is None:
            if self.resume_card is not None:
                self.layout().removeWidget(self.resume_card)
                self.resume_card.deleteLater()
                self.resume_card = None
            return
        image = thumbnail_image(read_thumbnail(str(info["path"])))
        when = str(info.get("saved_at", "")).replace("T", " ")
        subtitle = f"{info.get('items', '?')} items · autosaved {when}"
        if self.resume_card is None:
            self.resume_card = ResumeCard(image, subtitle, self)
            self.resume_card.clicked.connect(lambda: self.ui.app.run_command("file.resume_last_session"))
            self.layout().insertWidget(1, self.resume_card)  # under the header
        else:
            self.resume_card.update_content(image, subtitle)

    def card_rows(self) -> list[tuple[str, list[str]]]:
        """The rows other plugins offer (``start.card_rows``) that have cards to show."""
        rows = []
        for provider in self.ui.contributions(CARD_ROWS_POINT):
            try:
                row = provider()
            except Exception:  # noqa: BLE001 - a broken provider never hides the start panel
                logging.getLogger(__name__).exception("A start panel row failed")
                continue
            if row and row[1]:
                rows.append((str(row[0]), list(row[1])))
        return rows

    def _fill_extra_rows(self, columns: int, opened: set[str]) -> None:
        while self.extra_layout.count():
            widget = self.extra_layout.takeAt(0).widget()
            if widget is not None:
                widget.hide()
                widget.deleteLater()
        self.extra_cards = []
        rows = self.card_rows()
        for title, paths in rows:
            label = QLabel(title, self.extra_host)
            label.setObjectName("startSection")
            self.extra_layout.addWidget(label)
            line = QWidget(self.extra_host)
            line.setObjectName("startGrid")
            grid = QHBoxLayout(line)
            grid.setContentsMargins(0, 0, 0, 0)
            grid.setSpacing(self.grid.spacing())
            for path in paths[:columns]:
                card = RecentCard(path, self.cache.get(path), line, self.ui.service("files").in_library(path))
                card.set_open(path_key(path) in opened)
                card.clicked.connect(self._open_card)
                card.pointed.connect(self._card_pointed)
                grid.addWidget(card)
                self.extra_cards.append(card)
            grid.addStretch(1)
            self.extra_layout.addWidget(line)
        self.extra_host.setVisible(bool(rows))

    def reload(self) -> None:
        """Re-read the recent files (and any changed thumbnails), as many as fit."""
        for card in self.cards:
            self.grid.removeWidget(card)
            card.hide()
            card.deleteLater()
        self.cards = []
        self.sync_resume_checkbox()
        self.sync_setup_hint()
        self._update_resume_card()
        files_service = self.ui.service("files")
        opened = {path_key(p) for p in files_service.open_files_list()}
        files = files_service.recent_files()[:MAX_CARDS]
        lines = [line for line in self.ui.app.welcome_lines() if line != self.title.text()]
        self.hint.setText(" · ".join(lines) if files else "\n".join(lines))
        viewport = self.view.viewport().rect()
        columns = max(1, min(3, (viewport.width() - 60) // (CARD_THUMB.width() + 22)))
        self._fill_extra_rows(columns, opened)
        # A small view gets fewer rows of cards (none if even one row won't fit). Worked
        # out up front: Qt keeps stale size hints for widgets just removed from a layout.
        self.recent_title.setVisible(bool(files))
        self.grid_host.setVisible(False)
        rows = 0
        if files:
            probe = RecentCard(files[0], None)
            probe.setStyleSheet(style(STYLE))
            probe.ensurePolished()
            card_height = probe.sizeHint().height()
            probe.deleteLater()
            room = viewport.height() - 16 - self._height() - self.layout().spacing()
            spacing = self.grid.spacing()
            rows = max(0, (room + spacing) // (card_height + spacing))
        files = files[:rows * columns]
        for index, path in enumerate(files):
            card = RecentCard(path, self.cache.get(path), self.grid_host,
                              self.ui.service("files").in_library(path))
            card.set_open(path_key(path) in opened)
            card.clicked.connect(self._open_card)
            card.pointed.connect(self._card_pointed)
            self.grid.addWidget(card, index // columns, index % columns)
            # Now, not on the next event loop pass (the layout's default), so the panel's
            # size counts it straight away.
            card.show()
            self.cards.append(card)
        self.recent_title.setVisible(bool(self.cards))
        self.grid_host.setVisible(bool(self.cards))
        self.layout().activate()
        self.backdrop.resize(viewport.size())
        self._latest = next((card.image for card in (*self.cards, *self.extra_cards) if card.image is not None), None)
        self._pointed = None
        self._hover.stop()
        self.backdrop.show(self._latest, fade=False)
        self.place()

    def _open_card(self, path: str) -> None:
        # A file that is already open is switched to, never loaded a second time.
        opened = {path_key(p) for p in self.ui.service("files").open_files_list()}
        self.ui.app.run_command("file.switch_to" if path_key(path) in opened else "file.open_path", path)

    def _height(self) -> int:
        """The panel's height as laid out now (style sheet fonts included)."""
        self.ensurePolished()
        self.layout().invalidate()
        return self.layout().totalSizeHint().height()

    def place(self) -> None:
        viewport = self.view.viewport().rect()
        self.move(max(8, (viewport.width() - self.width()) // 2), max(8, (viewport.height() - self.height()) // 2))

    def resizeEvent(self, event: Any) -> None:  # noqa: N802
        super().resizeEvent(event)
        self.place()  # stays centred as its contents settle


class _ResizeWatcher(QObject):
    def __init__(self, panel: StartPanel) -> None:
        super().__init__(panel)
        self.panel = panel

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:  # noqa: N802
        # The number of columns follows the width; a view coming into sight (another
        # workspace shown) may have a new size since the panel was laid out.
        if event.type() in (QEvent.Resize, QEvent.Show) and not self.panel.isHidden():
            self.panel.reload()
        return False


def activate_start_ui(ui: Any) -> None:
    session = ui.session
    canvas = ui.canvas
    app = ui.app
    cache = ThumbnailCache()
    panels: dict[str, StartPanel] = {}

    # ---- Thumbnail on save ----------------------------------------------------------------

    def store_thumbnail(scene_session: Any, _path: Any) -> None:
        """scene.before_save: keep a picture of the board in the file."""
        canvas.flush_pending(handlers=False)
        section = render_thumbnail(canvas)
        if section is None:
            scene_session.scene.sections.pop("thumbnail", None)
        else:
            scene_session.scene.sections["thumbnail"] = section

    ui.contribute("scene.before_save", store_thumbnail)
    ui.declare_extension_point(CARD_ROWS_POINT, "callable() -> (title, [file paths]) or None: start panel card rows")

    def thumbnail(path: str | None = None, save_to: str | None = None) -> dict[str, Any] | None:
        """A scene file's thumbnail (default: the open scene's file): its size and date,
        and with ``save_to`` the picture written out as an image file."""
        source = path or (str(session.scene_path) if session.scene_path else None)
        section = read_thumbnail(source) if source else None
        if section is None:
            return None
        if save_to:
            image = thumbnail_image(section)
            if image is None or not image.save(str(save_to)):
                return None
        return {k: v for k, v in section.items() if k != "data"}

    ui.command("thumbnail", thumbnail, undoable=False, echo=False)

    # ---- Start panel on empty boards ------------------------------------------------------------

    def wanted(view: Any) -> bool:
        tool = app.tools.active
        return (canvas.scene_is_empty() and view.display.show_overlays
                and tool is not None and tool.id == app.tools.default_id)

    def attach(name: str) -> None:
        view = app.views.get(name)
        if view is None or name in panels:
            return
        panel = StartPanel(ui, view, cache)
        panels[name] = panel
        view.welcome_widget = panel
        update(name)

    def detach(name: str) -> None:
        panel = panels.pop(name, None)
        if panel is not None:
            view = app.views.get(name)
            if view is not None and view.welcome_widget is panel:
                view.welcome_widget = None
            panel.deleteLater()

    def update(name: str | None = None) -> None:
        for view_name in ([name] if name else list(panels)):
            panel, view = panels.get(view_name), app.views.get(view_name)
            if panel is None or view is None:
                continue
            # isHidden(), not isVisible(): views in other workspaces are hidden, so their
            # panels never count as visible, yet must still be shown or hidden.
            show = wanted(view)
            if show and panel.isHidden():
                if view.isVisible():
                    panel.reload()
                # else: _ResizeWatcher fills it when the view comes into sight. Every view of every
                # workspace is made at startup; reading the recent boards' pictures for each took a while.
                panel.show()
                panel.raise_()
            elif not show and not panel.isHidden():
                panel.hide()
                view.viewport().update()

    for name in list(app.views):
        attach(name)
    ui.on_ui("view.created", lambda e: attach(e.payload["name"]))
    ui.on_ui("view.removed", lambda e: detach(e.payload["name"]))
    for event in ("canvas.refreshed", "tool.changed", "view.display_changed"):
        ui.on_ui(event, lambda _e: update())

    def on_command_finished(event: Any) -> None:
        # Keep a visible panel's checkbox in sync with the File menu's own toggle.
        if event.payload.get("command") in ("file.toggle_resume", "file.set_resume_enabled"):
            for panel in panels.values():
                panel.sync_resume_checkbox()

    ui.on_ui("command.finished", on_command_finished)

    def dispose() -> None:
        for name in list(panels):
            detach(name)

    ui.track(dispose)
    ui.provide_service("start_panel", type("StartPanels", (), {"panels": panels, "update": staticmethod(update)})())
