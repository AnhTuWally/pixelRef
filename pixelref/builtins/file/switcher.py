"""The board switcher: hold Ctrl and press Tab to go through the open boards, let go to switch.

The boards come in the order they were last used, so one quick Ctrl+Tab goes back to the board you
came from. Boards open in other pixelRef windows follow, grouped by window; choosing one brings its
window to the front.
"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QEvent, QObject, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QApplication, QWidget

from .panel import ACCENT, ORANGE

CARD = QSize(168, 134)
PICTURE = QSize(152, 88)
GAP = 10
MARGIN = 16
HEADING = 24
MAX_COLUMNS = 5
RELEASE_POLL_MS = 25      # letting go of Ctrl may reach another widget, or no widget at all
FRESH_PICTURE_MS = 150    # a quick Ctrl+Tab is over before the current board needs a new picture
HOLD_KEYS = Qt.ControlModifier | Qt.AltModifier | Qt.MetaModifier


class BoardSwitcher(QWidget):
    """The pop-up over the main window. ``groups`` is [(heading, [board, ...]), ...]."""

    def __init__(self, ui: Any, parent: QWidget, groups: list[tuple[str, list[dict[str, Any]]]], on_done: Any) -> None:
        super().__init__(parent)
        self.ui = ui
        self.on_done = on_done
        self.groups = [g for g in groups if g[1]]
        self.boards = [board for _title, boards in self.groups for board in boards]
        self.index = 0
        self.held = False
        self.done = False
        files = ui.service("files")
        self.images = [files.board_image(b["path"]) for b in self.boards]
        self.setFocusPolicy(Qt.StrongFocus)
        self.setMouseTracking(True)
        self.setAccessibleName("Switch board")
        self.poll = QTimer(self)
        self.poll.setInterval(RELEASE_POLL_MS)
        self.poll.timeout.connect(self._check_released)
        self._arrange()
        parent.installEventFilter(self)

    # ---- Layout -------------------------------------------------------------------------------

    def _arrange(self) -> None:
        """Place the cards, group by group, in the middle of the window."""
        area = self.parentWidget().size()
        room = max(1, (area.width() - 2 * MARGIN - 20 + GAP) // (CARD.width() + GAP))
        self.columns = max(1, min(MAX_COLUMNS, room, max((len(b) for _t, b in self.groups), default=1)))
        self.cards: list[QRectF] = []
        self.headings: list[tuple[QRectF, str]] = []
        y = float(MARGIN)
        width = self.columns * (CARD.width() + GAP) - GAP
        titled = len(self.groups) > 1
        for title, boards in self.groups:
            if titled:
                self.headings.append((QRectF(MARGIN, y, width, HEADING - 6), title))
                y += HEADING
            for i in range(len(boards)):
                self.cards.append(QRectF(MARGIN + (i % self.columns) * (CARD.width() + GAP),
                                         y + (i // self.columns) * (CARD.height() + GAP), CARD.width(), CARD.height()))
            y += -(-len(boards) // self.columns) * (CARD.height() + GAP)
        self.content = QSize(int(width + 2 * MARGIN), int(y - GAP + MARGIN))
        height = min(self.content.height(), area.height() - 20)
        self.setGeometry((area.width() - self.content.width()) // 2, (area.height() - height) // 2,
                         self.content.width(), height)

    @property
    def offset(self) -> float:
        """How far the cards are scrolled so that the chosen one is visible."""
        over = self.content.height() - self.height()
        if over <= 0 or not self.cards:
            return 0.0
        return min(over, max(0.0, self.cards[self.index].bottom() + MARGIN - self.height()))

    # ---- Choosing -----------------------------------------------------------------------------

    def begin(self, direction: int, held: bool) -> None:
        """Show with the board used before this one chosen (backwards: the last one)."""
        on_a_board = bool(self.boards and self.boards[0].get("active"))
        self.index = (0 if not on_a_board else 1 % len(self.boards)) if direction > 0 else len(self.boards) - 1
        self.held = held
        self.show()
        self.raise_()
        self.setFocus()
        if held:
            self.poll.start()
        QTimer.singleShot(FRESH_PICTURE_MS, self._fresh_picture)

    def _fresh_picture(self) -> None:
        """The current board as it looks now, not as it was last saved."""
        if self.done or not self.boards or not self.boards[0].get("active"):
            return
        from .start import render_thumbnail, thumbnail_image

        try:
            self.images[0] = thumbnail_image(render_thumbnail(self.ui.canvas)) or self.images[0]
        except Exception:  # noqa: BLE001  (only a picture)
            return
        self.update()

    def step(self, by: int) -> None:
        self.index = (self.index + by) % len(self.boards)
        self.update()

    def _check_released(self) -> None:
        if self.held and not QApplication.queryKeyboardModifiers() & HOLD_KEYS:
            self.accept()

    def accept(self) -> None:
        self._finish(self.boards[self.index] if self.boards else None)

    def cancel(self) -> None:
        self._finish(None)

    def _finish(self, board: dict[str, Any] | None) -> None:
        if self.done:
            return
        self.done = True
        self.poll.stop()
        self.parentWidget().removeEventFilter(self)
        self.hide()
        self.deleteLater()
        self.on_done(board)

    # ---- Events -------------------------------------------------------------------------------

    def event(self, event: QEvent) -> bool:
        if event.type() == QEvent.ShortcutOverride:
            event.accept()  # every key is this pop-up's while it is open
            return True
        if event.type() == QEvent.KeyPress and event.key() in (Qt.Key_Tab, Qt.Key_Backtab):
            back = event.key() == Qt.Key_Backtab or bool(event.modifiers() & Qt.ShiftModifier)
            self.step(-1 if back else 1)
            return True
        return super().event(event)

    def keyPressEvent(self, event: Any) -> None:  # noqa: N802
        key = event.key()
        steps = {Qt.Key_Right: 1, Qt.Key_Left: -1, Qt.Key_Down: self.columns, Qt.Key_Up: -self.columns}
        if key in steps:
            target = self.index + steps[key]
            self.step(steps[key] if abs(steps[key]) == 1 or 0 <= target < len(self.boards) else 0)
        elif key in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space):
            self.accept()
        elif key == Qt.Key_Escape:
            self.cancel()

    def keyReleaseEvent(self, event: Any) -> None:  # noqa: N802
        if self.held and event.key() in (Qt.Key_Control, Qt.Key_Alt, Qt.Key_Meta) and not event.isAutoRepeat():
            self.accept()

    def _card_at(self, pos: Any) -> int | None:
        return next((i for i, r in enumerate(self.cards) if r.contains(pos.x(), pos.y() + self.offset)), None)

    def mouseMoveEvent(self, event: Any) -> None:  # noqa: N802
        self.setCursor(Qt.PointingHandCursor if self._card_at(event.position()) is not None else Qt.ArrowCursor)

    def mousePressEvent(self, event: Any) -> None:  # noqa: N802
        event.accept()

    def mouseReleaseEvent(self, event: Any) -> None:  # noqa: N802
        card = self._card_at(event.position())
        if card is not None:
            self.index = card
            self.accept()

    def focusOutEvent(self, _event: Any) -> None:  # noqa: N802
        self.cancel()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802
        if event.type() == QEvent.Resize:
            self._arrange()
        return super().eventFilter(watched, event)

    # ---- Painting -----------------------------------------------------------------------------

    def paintEvent(self, _event: Any) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        painter.setPen(QPen(QColor(255, 255, 255, 36), 1))
        painter.setBrush(QColor(24, 27, 33, 246))
        painter.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 10, 10)
        painter.translate(0, -self.offset)
        small = painter.font()
        small.setPixelSize(11)
        plain = painter.font()
        plain.setPixelSize(12)
        painter.setFont(small)
        painter.setPen(QColor("#8b93a1"))
        for rect, title in self.headings:
            painter.drawText(rect, Qt.AlignLeft | Qt.AlignVCenter, title)
        for i, (rect, board, image) in enumerate(zip(self.cards, self.boards, self.images)):
            chosen = i == self.index
            painter.setPen(QPen(QColor(ACCENT), 2) if chosen else QPen(QColor(255, 255, 255, 20), 1))
            painter.setBrush(QColor(110, 168, 254, 40) if chosen else QColor(255, 255, 255, 8))
            painter.drawRoundedRect(rect, 6, 6)
            frame = QRectF(rect.x() + 8, rect.y() + 8, PICTURE.width(), PICTURE.height())
            painter.fillRect(frame, QColor(14, 16, 20))
            if image is not None and not image.isNull():
                size = image.size().scaled(PICTURE, Qt.KeepAspectRatio)
                painter.drawImage(QRectF(frame.center().x() - size.width() / 2, frame.center().y() - size.height() / 2,
                                         size.width(), size.height()), image)
            text = QRectF(frame.x(), frame.bottom() + 5, frame.width(), 28)
            if board["unsaved"]:
                painter.setPen(Qt.NoPen)
                painter.setBrush(QColor(ORANGE))
                painter.drawEllipse(QRectF(text.right() - 9, text.center().y() - 4, 8, 8))
                text.setRight(text.right() - 14)
            painter.setFont(plain)
            painter.setPen(QColor("#ffffff" if chosen else "#d5d9e0"))
            name = painter.fontMetrics().elidedText(board["name"], Qt.ElideRight, int(text.width()))
            painter.drawText(text, Qt.AlignLeft | Qt.AlignVCenter, name)
        painter.end()


def activate_switcher(ui: Any) -> None:
    open_now: dict[str, BoardSwitcher | None] = {"switcher": None}

    def groups() -> list[tuple[str, list[dict[str, Any]]]]:
        """This window's boards, last used first, then each other window's."""
        files = ui.service("files")
        found = [("This window", sorted(files.open_boards(), key=lambda b: (not b["active"], -b["used"])))]
        for title, record in files.windows.titled():
            found.append((title, sorted(record["boards"], key=lambda b: -b["used"])))
        return found

    def chosen(board: dict[str, Any] | None) -> None:
        open_now["switcher"] = None
        view = ui.app.active_view()
        if view is not None:
            view.setFocus()
        if board is not None and not board.get("active"):
            path = board["path"]
            QTimer.singleShot(0, lambda: ui.app.run_command("file.switch_to", path))

    def switcher(direction: int = 1) -> bool:
        """Show the open boards to choose from, last used first. Opened with Ctrl+Tab it switches
        when Ctrl is let go; otherwise choose with the arrow keys and Enter, or a click."""
        current = open_now["switcher"]
        if current is not None:
            current.step(1 if direction > 0 else -1)
            return True
        window = ui.app.main_window()
        found = groups()
        if window is None or not any(boards for _title, boards in found):
            ui.status("No boards open")
            return False
        ui.canvas.flush_pending()
        popup = open_now["switcher"] = BoardSwitcher(ui, window, found, chosen)
        # As they were when the key was pressed: after a quick tap they may be up by now, and the
        # pop-up then switches at its first look.
        popup.begin(direction, held=bool(QApplication.keyboardModifiers() & HOLD_KEYS))
        return True

    def dispose() -> None:
        if open_now["switcher"] is not None:
            open_now["switcher"].cancel()

    ui.track(dispose)
    ui.command("switcher", switcher, undoable=False, echo=False)
    ui.provide_service("board_switcher", type("Switcher", (), {
        "current": staticmethod(lambda: open_now["switcher"]), "groups": staticmethod(groups)}))
    a = ui.action
    a("file.switcher", "file.switcher", "Switch Board…", keywords="open boards files recent tab next previous windows",
      category="File", icon="next_file")
    a("file.switcher_back", "file.switcher", "Switch Board Backwards…", args=(-1,), keywords="open boards previous tab",
      category="File")
    ui.menu("canvas", "file.switcher", path="File", group="file", order=3)
    ui.bind("Ctrl+Tab", "file.switcher")
    ui.bind("Ctrl+Shift+Tab", "file.switcher_back")
