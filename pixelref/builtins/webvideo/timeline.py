"""The online video player's timeline: a bar above the player on the board.

Play/pause, a step of about one frame either way, the time, a scrub track with
the start time (green) and bookmarks (yellow) on it, and buttons to bookmark
the current time, start the video here, grab the frame on screen and change the
speed. Volume, quality and captions are in the site's own controls. Click a marker to go to it; right-click one to remove it or
make it the start; right-click the track to bookmark or start at that point.
"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QPointF, QRectF, QSize, QTimer, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen, QPolygonF
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QMenu, QToolButton, QToolTip, QWidget

from . import format_time

BAR_HEIGHT = 34
MARK_HIT_PX = 6
START_COLOR = QColor("#6ee7a0")
BOOKMARK_COLOR = QColor("#f2c14e")
SEEK_INTERVAL_MS = 120  # while scrubbing, the player seeks at most this often

STYLE = """
QFrame#webvideoTimeline { background: rgba(18, 19, 23, 235); border: 1px solid #3a3f4a; border-radius: 6px; }
QToolButton { color: #e8e8ea; background: transparent; border: none; border-radius: 4px; padding: 2px 6px; }
QToolButton:hover { background: #343a45; }
QToolButton:pressed { background: #454c59; }
QLabel { color: #c9ccd3; }
"""


class TimelineBar(QFrame):
    """The bar; ``player`` is the WebVideoPlayer it controls and reads."""

    def __init__(self, player: Any, parent: QWidget) -> None:
        super().__init__(parent)
        self.player = player
        self.setObjectName("webvideoTimeline")
        self.setStyleSheet(STYLE)
        self.setFocusPolicy(Qt.NoFocus)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(6, 3, 6, 3)
        layout.setSpacing(2)

        def button(text: str, tip: str, slot: Any) -> QToolButton:
            widget = QToolButton(self)
            widget.setText(text)
            widget.setToolTip(tip)
            widget.setFocusPolicy(Qt.NoFocus)
            widget.setAutoRaise(True)
            widget.clicked.connect(slot)
            layout.addWidget(widget)
            return widget

        self.play_button = button("❚❚", "Play / pause", player.toggle_play)
        self.back_button = button("◂", "Back about one frame", lambda: player.step(-1))
        self.forward_button = button("▸", "Forward about one frame", lambda: player.step(1))
        self.time_label = QLabel("0:00.0 / --:--", self)
        self.time_label.setMinimumWidth(96)
        layout.addWidget(self.time_label)
        self.track = TimelineTrack(self)
        layout.addWidget(self.track, 1)
        self.previous_button = button("◂◆", "Previous bookmark (or the start)", lambda: player.jump_bookmark(-1))
        self.next_button = button("◆▸", "Next bookmark", lambda: player.jump_bookmark(1))
        self.bookmark_button = button("◆ Mark", "Bookmark this time", player.add_bookmark)
        self.start_button = button("Start", "Start the video at this time from now on", player.set_start_here)
        self.grab_button = button("Grab", "Add the picture on screen to the board as an image, beside the video",
                                  player.grab_frame)
        self.rate_button = button("1×", "Playback speed (1×, ¼×, ½×)", player.cycle_rate)
        self.refresh()

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(620, BAR_HEIGHT)

    def set_busy(self, busy: bool) -> None:
        """While a paused grab plays up to its frame: the controls wait."""
        for child in self.findChildren(QToolButton):
            child.setEnabled(not busy)
        self.track.setEnabled(not busy)

    def refresh(self) -> None:
        state = self.player.state
        playing = bool(state.get("playing"))
        self.play_button.setText("❚❚" if playing else "▶")
        duration = self.player.duration()
        now = self.player.current_time()
        self.time_label.setText(f"{format_time(now, fraction=True)} / {format_time(duration) if duration else '--:--'}")
        rate = float(state.get("rate", 1.0) or 1.0)
        self.rate_button.setText({0.25: "¼×", 0.5: "½×"}.get(rate, f"{rate:g}×"))
        self.track.update()


class TimelineTrack(QWidget):
    """The scrub track: progress, the start marker, bookmarks and the playhead."""

    def __init__(self, bar: TimelineBar) -> None:
        super().__init__(bar)
        self.bar = bar
        self.setMinimumWidth(120)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.NoFocus)
        self._dragging = False
        self._pending: float | None = None
        self._seek_timer = QTimer(self)
        self._seek_timer.setSingleShot(True)
        self._seek_timer.setInterval(SEEK_INTERVAL_MS)
        self._seek_timer.timeout.connect(self._flush_seek)

    @property
    def player(self) -> Any:
        return self.bar.player

    # ---- Geometry ---------------------------------------------------------------------------

    def _groove(self) -> QRectF:
        return QRectF(6.0, self.height() / 2.0 - 2.0, max(1.0, self.width() - 12.0), 4.0)

    def x_for(self, seconds: float) -> float:
        groove, duration = self._groove(), self.player.duration()
        if duration <= 0:
            return groove.left()
        return groove.left() + groove.width() * max(0.0, min(1.0, seconds / duration))

    def time_at(self, x: float) -> float:
        groove, duration = self._groove(), self.player.duration()
        if duration <= 0:
            return 0.0
        return duration * max(0.0, min(1.0, (x - groove.left()) / groove.width()))

    def marks(self) -> list[tuple[str, float]]:
        item = self.player.item
        if item is None:
            return []
        found = [("bookmark", float(t)) for t in item.bookmarks]
        if item.start:
            found.append(("start", float(item.start)))
        return found

    def mark_at(self, x: float) -> tuple[str, float] | None:
        near = [(abs(self.x_for(t) - x), kind, t) for kind, t in self.marks()]
        near = [entry for entry in near if entry[0] <= MARK_HIT_PX]
        return min(near)[1:] if near else None

    # ---- Painting ---------------------------------------------------------------------------

    def paintEvent(self, _event: Any) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        groove = self._groove()
        known = self.player.duration() > 0
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor("#3a3f4a"))
        painter.drawRoundedRect(groove, 2, 2)
        if not known:
            return
        now = self.player.current_time()
        done = QRectF(groove.left(), groove.top(), self.x_for(now) - groove.left(), groove.height())
        painter.setBrush(QColor("#7aa2f7"))
        painter.drawRoundedRect(done, 2, 2)
        middle = self.height() / 2.0
        for kind, seconds in self.marks():
            x = self.x_for(seconds)
            if kind == "start":
                painter.setPen(QPen(START_COLOR, 2))
                painter.drawLine(QPointF(x, middle - 9), QPointF(x, middle + 9))
                painter.setPen(Qt.NoPen)
                painter.setBrush(START_COLOR)
                painter.drawPolygon(QPolygonF([QPointF(x, middle - 9), QPointF(x + 7, middle - 5.5),
                                               QPointF(x, middle - 2)]))
            else:
                painter.setPen(QPen(QColor(0, 0, 0, 160), 1))
                painter.setBrush(BOOKMARK_COLOR)
                diamond = QPainterPath()
                diamond.addPolygon(QPolygonF([QPointF(x, middle - 6), QPointF(x + 5, middle), QPointF(x, middle + 6),
                                              QPointF(x - 5, middle)]))
                diamond.closeSubpath()
                painter.drawPath(diamond)
        x = self.x_for(now)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor("#ffffff"))
        painter.drawEllipse(QPointF(x, middle), 5.0, 5.0)

    # ---- Mouse ------------------------------------------------------------------------------

    def mousePressEvent(self, event: Any) -> None:  # noqa: N802
        x = event.position().x()
        if event.button() == Qt.RightButton:
            self._menu(event)
            return
        if event.button() != Qt.LeftButton or self.player.duration() <= 0:
            return
        mark = self.mark_at(x)
        if mark is not None:
            self.player.seek(mark[1])
            return
        if not self.player.begin_scrub():
            return
        self._dragging = True
        self._scrub(x)

    def mouseMoveEvent(self, event: Any) -> None:  # noqa: N802
        x = event.position().x()
        if self._dragging:
            self._scrub(x)
            return
        if self.player.duration() > 0:
            mark = self.mark_at(x)
            label = (f"{'Start' if mark[0] == 'start' else 'Bookmark'} {format_time(mark[1], fraction=True)}"
                     if mark is not None else format_time(self.time_at(x), fraction=True))
            QToolTip.showText(event.globalPosition().toPoint(), label, self)

    def mouseReleaseEvent(self, event: Any) -> None:  # noqa: N802
        if self._dragging and event.button() == Qt.LeftButton:
            self._end_drag(self.time_at(event.position().x()))

    def hideEvent(self, event: Any) -> None:  # noqa: N802
        if self._dragging:  # let go of the video if the bar goes away mid-drag
            self._end_drag(self.player.current_time())
        super().hideEvent(event)

    def _end_drag(self, seconds: float) -> None:
        self._dragging = False
        self._seek_timer.stop()
        self._pending = None
        self.player.end_scrub(seconds)

    def _scrub(self, x: float) -> None:
        self._pending = self.time_at(x)
        self.player.state["time"] = self._pending  # the playhead follows the mouse at once
        self.bar.refresh()
        if not self._seek_timer.isActive():
            self._seek_timer.start()

    def _flush_seek(self) -> None:
        self._seek_timer.stop()
        if self._pending is not None and self._dragging:
            seconds, self._pending = self._pending, None
            self.player.scrub(seconds)

    def _menu(self, event: Any) -> None:
        if self.player.duration() <= 0:
            return
        x = event.position().x()
        mark = self.mark_at(x)
        menu = QMenu(self)
        if mark is not None:
            kind, seconds = mark
            menu.addAction(f"Go to {format_time(seconds, fraction=True)}", lambda: self.player.seek(seconds))
            if kind == "bookmark":
                menu.addAction("Remove Bookmark", lambda: self.player.remove_bookmark(seconds))
                menu.addAction("Start Here", lambda: self.player.set_start_here(seconds))
            else:
                menu.addAction("Start at the Beginning", lambda: self.player.set_start_here(0.0))
        else:
            seconds = self.time_at(x)
            menu.addAction(f"Bookmark {format_time(seconds, fraction=True)}",
                           lambda: self.player.actions.bookmark(self.player.item, round(seconds, 2)))
            menu.addAction(f"Start at {format_time(seconds)}", lambda: self.player.set_start_here(seconds))
        menu.popup(event.globalPosition().toPoint())
