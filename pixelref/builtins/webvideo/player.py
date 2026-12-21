"""Playing an online video on the board, with a small timeline under it.

Why the player is a widget over the view, not a graphics item: Qt WebEngine
composites on the GPU, and a ``QWebEngineView`` inside a ``QGraphicsProxyWidget``
is not supported (it renders blank or flickers, and can't be rotated). So
playing puts one shared web view on top of the canvas view, over the item's
on-screen rectangle, and keeps it there as the camera and the item move. When
the item can't be shown upright on screen (the view or the item is rotated or
flipped), or leaves the view, the player closes and the poster is back.

The page in the web view drives the site's player through its JavaScript API
(YouTube's IFrame API, Vimeo's player.js). The site's own controls stay, for
what only they can do (quality, captions, volume). The timeline above the player (``timeline.py``) reads
the time from it a few times a second and plays, pauses, seeks and steps it;
it also adds bookmarks, sets the start time and grabs the frame on screen, which
change the node through ``actions`` (the UI half).

QtWebEngine is only imported when something is first played. A build without
it, or a video whose owner turned off playback on other sites, opens the video
in the browser instead.
"""

from __future__ import annotations

import html
import json
import logging
import time
from typing import Any, Callable, Protocol

from PySide6.QtCore import QObject, QRect, QTimer, QUrl, Qt
from PySide6.QtGui import QColor, QCursor, QImage
from PySide6.QtWidgets import QWidget

from . import embed_url
from .items import WebVideoItem, upright_screen_rect

log = logging.getLogger(__name__)

PLAYER_BASE_URL = "https://pixelref.local/"  # YouTube refuses embeds that send no referrer (error 153)
MIN_PLAYER_PX = 4  # a player smaller than this on screen is closed
POLL_MS = 200
GRAB_POLL_MS = 30  # while catching a frame, ask for the time this often
# The sites show their title and controls over the picture for a few seconds after playing starts,
# resumes or seeks, and while the mouse is over the player (YouTube: about 4-5 s; measured).
OVERLAY_S = 5.0
# A grab while the overlay may show plays (muted) from this much before the frame and catches it.
GRAB_LEAD = 5.0
GRAB_TIMEOUT_MS = 10000
# After a seek the page goes on reporting the old time until the site has moved: the playhead stays
# at the new time until the page reports one this close to it, or this long has passed.
SEEK_SETTLE_S = 0.75  # while playing (it moves on from the new time)
SEEK_SETTLE_PAUSED_S = 0.015  # while paused it lands on it (a stale time can be one 1/30 s step away)
SEEK_HOLD_S = 2.5
FRAME_STEP = 1.0 / 30.0  # the sites don't say a video's frame rate: a step is about one frame at 30 fps
RATES = (0.25, 0.5, 1.0)
EMBED_ERRORS = {101, 150, 153}  # YouTube: the owner doesn't allow playing it on other sites


class PlayerActions(Protocol):
    """What the timeline's buttons change on the board (the UI half implements these)."""

    def bookmark(self, item: WebVideoItem, seconds: float) -> None: ...
    def remove_bookmark(self, item: WebVideoItem, seconds: float) -> None: ...
    def set_start(self, item: WebVideoItem, seconds: float) -> None: ...
    def grab(self, item: WebVideoItem, image: QImage, seconds: float) -> None: ...


class NoActions:
    def bookmark(self, item: WebVideoItem, seconds: float) -> None:
        pass

    def remove_bookmark(self, item: WebVideoItem, seconds: float) -> None:
        pass

    def set_start(self, item: WebVideoItem, seconds: float) -> None:
        pass

    def grab(self, item: WebVideoItem, image: QImage, seconds: float) -> None:
        pass


class WebVideoPlayer(QObject):
    """The one web player, shown over the canvas view on the item it plays, with its timeline.

    ``make_view(parent)`` builds the widget that shows the player page; the default makes a
    ``QWebEngineView`` (``make_web_view``). It must offer ``load_video(provider, video_id, start)``,
    ``request_state(callback)``, ``seek(seconds)``, ``set_paused(bool)``, ``set_rate(rate)``,
    ``set_muted(bool)`` and ``grab_frame() -> QImage``. Tests pass a stand-in.
    """

    def __init__(self, make_view: Callable[[QWidget], Any] | None = None,
                 open_external: Callable[[str], None] | None = None,
                 status: Callable[[str], None] | None = None, actions: PlayerActions | None = None,
                 timeline: bool = True) -> None:
        super().__init__()
        self._make_view = make_view
        self._open_external = open_external or (lambda url: None)
        self._status = status or (lambda text: None)
        self.actions: PlayerActions = actions or NoActions()
        self._with_timeline = timeline
        self.view: Any = None  # the canvas view it shows on
        self.item: WebVideoItem | None = None
        self.web: Any = None
        self.timeline: Any = None
        self.external_url = ""
        # What the page last reported: time, duration (seconds), playing, rate, muted, ready, error.
        self.state: dict[str, Any] = {}
        self._camera_connection: Any = None
        self._follow = QTimer(self)
        self._follow.setSingleShot(True)
        self._follow.setInterval(0)
        self._follow.timeout.connect(self.follow)
        self._poll = QTimer(self)
        self._poll.setInterval(POLL_MS)
        self._poll.timeout.connect(self.poll)
        # A grab of a paused video in progress: {"target", "lead", "rewound", "muted"} (see grab_frame).
        self._grabbing: dict[str, Any] | None = None
        self._settled_at = 0.0  # time.monotonic() before which the site's overlay may well show
        # The video time from which it has played smoothly (no seek, stall, pause or jump since),
        # and the last time it reported: see overlay_likely().
        self._smooth_from: float | None = None
        self._last_time: float | None = None
        self._seek_hold: dict[str, float] | None = None  # {"target", "until"}: see seek()
        self._scrub: dict[str, Any] | None = None  # {"resume"}: while the timeline's playhead is dragged
        self._grab_timeout = QTimer(self)
        self._grab_timeout.setSingleShot(True)
        self._grab_timeout.setInterval(GRAB_TIMEOUT_MS)
        self._grab_timeout.timeout.connect(lambda: self._finish_grab(timed_out=True))

    # ---- Starting and stopping ----------------------------------------------------------

    def play(self, view: Any, item: WebVideoItem, external_url: str = "") -> bool:
        """Play ``item`` over ``view``. False when it opened in the browser instead (or couldn't play)."""
        if self.item is item and self.view is view and self.web is not None:
            return True
        self.stop()
        if not item.embeddable:
            self._external(external_url, "This video can only be played on its own site: opened in the browser")
            return False
        if upright_screen_rect(view, item) is None:
            self._status("Online videos play only when shown upright: reset the view's rotation and flips first")
            return False
        web = self._create_web(view.viewport())
        if web is None:
            self._external(external_url, "This build can't play online videos on the board: opened in the browser")
            return False
        self.view, self.item, self.web, self.external_url = view, item, web, external_url
        self.state = {"time": float(item.start), "duration": 0.0, "playing": False, "rate": 1.0, "muted": False,
                      "ready": False, "error": 0}
        item.geometry_listeners.append(self._item_changed)
        signal = getattr(view, "camera_changed", None)
        if signal is not None:
            signal.connect(self.schedule_follow)
            self._camera_connection = signal
        if self._with_timeline:
            from .timeline import TimelineBar

            self.timeline = TimelineBar(self, view.viewport())
            if getattr(web, "testAttribute", None) and web.testAttribute(Qt.WA_NativeWindow):
                # A native player covers every plain sibling: the timeline (over the player's top
                # edge when there is no room above it) has to be one too, to show over it.
                self.timeline.setAttribute(Qt.WA_NativeWindow, True)
        web.load_video(item.provider, item.video_id, item.start)
        item.set_playing(True)
        if not self.follow():
            return False
        web.show()
        web.raise_()
        if self.timeline is not None:
            self.timeline.show()
            self.timeline.raise_()
        web.setFocus()
        self.unsettle()
        self._poll.start()
        return True

    def stop(self) -> None:
        item, web, timeline, signal = self.item, self.web, self.timeline, self._camera_connection
        self.item = self.web = self.view = self.timeline = self._camera_connection = None
        self._grabbing = None
        self._seek_hold = None
        self._scrub = None
        self._smooth_from = self._last_time = None
        self._grab_timeout.stop()
        self._follow.stop()
        self._poll.stop()
        self._poll.setInterval(POLL_MS)
        if signal is not None:
            try:
                signal.disconnect(self.schedule_follow)
            except (RuntimeError, TypeError):
                pass
        if item is not None:
            try:
                item.geometry_listeners.remove(self._item_changed)
            except ValueError:
                pass
            item.set_playing(False)
        for widget in (timeline, web):
            if widget is not None:
                try:
                    widget.hide()
                    widget.deleteLater()  # dropping the page stops the sound with it
                except RuntimeError:
                    pass

    def is_playing(self, item: Any = None) -> bool:
        return self.web is not None and (item is None or self.item is item)

    # ---- What the page reports ----------------------------------------------------------

    def poll(self) -> None:
        if self.web is not None:
            try:
                if self.web.isVisible() and self.web.rect().contains(self.web.mapFromGlobal(QCursor.pos())):
                    self.unsettle()  # the site shows its controls while the mouse is over the player
                self.web.request_state(self._on_state)
            except RuntimeError:
                self.stop()

    def unsettle(self) -> None:
        """The site may be showing its title and controls over the picture for a while."""
        self._settled_at = time.monotonic() + OVERLAY_S
        self._smooth_from = None

    def overlay_likely(self) -> bool:
        """Whether the site's title and controls may cover the picture. It is clear only once the
        video has played on smoothly for a while (the sites show them again when playing resumes
        after a seek, a pause or a stall to load) with the mouse off it."""
        if time.monotonic() < self._settled_at or self._smooth_from is None:
            return True
        rate = float(self.state.get("rate", 1.0) or 1.0)
        return self.current_time() - self._smooth_from < OVERLAY_S * rate

    def _track_smoothness(self) -> None:
        now = self.current_time()
        last, self._last_time = self._last_time, now
        if not self.state.get("playing") or self._scrub is not None or self._seek_hold is not None:
            self._smooth_from = None
        elif last is None or not 0.0 < now - last <= 1.0:
            # A jump, or no progress since the last report (stalled to load): start counting again.
            self._smooth_from = now
        elif self._smooth_from is None:
            self._smooth_from = last

    def _on_state(self, state: Any) -> None:
        if self.web is None or not isinstance(state, dict):
            return
        state = dict(state)
        if self._scrub is not None:
            state.pop("time", None)  # the playhead is where the mouse is
            state.pop("playing", None)
        hold = self._seek_hold
        if hold is not None and "time" in state:
            reported = state["time"]
            playing = state.get("playing", self.state.get("playing"))
            near = SEEK_SETTLE_S if playing else SEEK_SETTLE_PAUSED_S
            arrived = isinstance(reported, (int, float)) and abs(reported - hold["target"]) <= near
            if arrived or time.monotonic() > hold["until"]:
                self._seek_hold = None
            else:
                state.pop("time")  # still the time from before the seek
        self.state.update({key: state[key] for key in ("time", "duration", "playing", "rate", "muted", "ready",
                                                       "error") if key in state})
        error = self.state.get("error")
        if error in EMBED_ERRORS:
            url = self.external_url
            self.stop()
            self._external(url, "This video can only be played on its own site: opened in the browser")
            return
        self._track_smoothness()
        grabbing = self._grabbing
        if grabbing is not None:
            now = self.current_time()
            # Only once the seek back has shown (the first answers can still have the old time).
            if now < grabbing["target"] - grabbing["lead"] / 2.0:
                grabbing["rewound"] = True
            if grabbing["rewound"] and self.state.get("playing") and now >= grabbing["target"] - 0.02:
                self._finish_grab()
                return
        if self.timeline is not None:
            self.timeline.refresh()

    def current_time(self) -> float:
        return float(self.state.get("time", 0.0) or 0.0)

    def duration(self) -> float:
        return float(self.state.get("duration", 0.0) or 0.0)

    # ---- Controls (the timeline's buttons, and commands) --------------------------------

    def toggle_play(self) -> None:
        if self.web is not None and self._grabbing is None:
            playing = bool(self.state.get("playing"))
            if playing:
                self._pause()
            else:
                self.web.set_paused(False)
                self.state["playing"] = True
                self.unsettle()
            self._refresh()

    def _pause(self) -> None:
        self.web.set_paused(True)
        self.state["playing"] = False
        self._smooth_from = None

    def seek(self, seconds: float, final: bool = True) -> None:
        """Go to ``seconds``. ``final=False`` while scrubbing: a quick seek within what has loaded
        (the release seeks for real)."""
        if self.web is None:
            return
        duration = self.duration()
        seconds = max(0.0, min(seconds, duration) if duration > 0 else seconds)
        if final:
            self.web.seek(seconds)
        else:
            self.web.seek(seconds, ahead=False)
        self.state["time"] = seconds
        self._seek_hold = {"target": seconds, "until": time.monotonic() + SEEK_HOLD_S}
        self.unsettle()
        self._refresh()

    def begin_scrub(self) -> bool:
        """The timeline's playhead is grabbed: pause until it is let go. False while a grab runs."""
        if self.web is None or self._grabbing is not None:
            return False
        playing = bool(self.state.get("playing"))
        if self._scrub is None:
            self._scrub = {"resume": playing}
            if playing:
                self.web.set_paused(True)
                self.state["playing"] = False
        return True

    def scrub(self, seconds: float) -> None:
        """The playhead is dragged to ``seconds`` (shown at once; the seek can lag behind)."""
        if self._scrub is not None:
            self.seek(seconds, final=False)

    def end_scrub(self, seconds: float) -> None:
        scrubbing, self._scrub = self._scrub, None
        if scrubbing is None or self.web is None:
            return
        self.seek(seconds)
        if scrubbing["resume"]:
            self.web.set_paused(False)
            self.state["playing"] = True
            self._refresh()

    def step(self, frames: int) -> None:
        """Pause and move by about ``frames`` frames (the sites don't say the frame rate)."""
        if self.web is None:
            return
        if self._grabbing is not None:
            return
        if self.state.get("playing"):
            self._pause()
        self.seek(self.current_time() + frames * FRAME_STEP)

    def jump_bookmark(self, direction: int) -> None:
        """Seek to the next (1) or previous (-1) bookmark, or the start time."""
        if self.item is None:
            return
        now = self.current_time()
        marks = sorted(set(self.item.bookmarks) | ({float(self.item.start)} if self.item.start else set()))
        if direction > 0:
            ahead = [t for t in marks if t > now + 0.05]
            target = ahead[0] if ahead else None
        else:
            behind = [t for t in marks if t < now - 0.5]  # a little back: from just past one, go before it
            target = behind[-1] if behind else 0.0
        if target is not None:
            self.seek(target)

    def cycle_rate(self) -> None:
        if self.web is None:
            return
        rate = float(self.state.get("rate", 1.0) or 1.0)
        later = [r for r in RATES if r > rate + 1e-6]
        new = later[0] if later else RATES[0]
        self.web.set_rate(new)
        self.state["rate"] = new
        self._refresh()

    def toggle_mute(self) -> None:
        if self.web is not None:
            muted = not bool(self.state.get("muted"))
            self.web.set_muted(muted)
            self.state["muted"] = muted
            self._refresh()

    def add_bookmark(self) -> None:
        if self.item is not None:
            self.actions.bookmark(self.item, round(self.current_time(), 2))

    def remove_bookmark(self, seconds: float) -> None:
        if self.item is not None:
            self.actions.remove_bookmark(self.item, seconds)

    def set_start_here(self, seconds: float | None = None) -> None:
        if self.item is not None:
            self.actions.set_start(self.item, self.current_time() if seconds is None else seconds)

    def grab_frame(self) -> bool:
        """The frame on screen as a new image on the board. False when nothing could be captured
        (or a grab is already under way).

        The sites cover the picture with their title and controls when paused, for a few seconds
        after playing starts, resumes or seeks, and while the mouse is over the player, and don't
        let a page turn that off. So the picture is taken at once only while it has played on
        smoothly for a while with the mouse off it. Otherwise the grab plays, muted, from a few
        seconds before the frame, catches the picture as it reaches it (within a frame or two),
        then goes back to pausing there (or playing on)."""
        if self.web is None or self.item is None or self._grabbing is not None:
            return False
        playing = bool(self.state.get("playing"))
        target = self.current_time()
        if playing and not self.overlay_likely():
            return self._capture(target)
        lead = min(GRAB_LEAD, target)
        self._seek_hold = None  # the grab follows the reported time itself
        # Right at the beginning there is nothing to rewind to: play from 0 and catch it at once.
        self._grabbing = {"target": target, "lead": lead, "rewound": lead < 0.1, "resume": playing,
                          "muted": bool(self.state.get("muted"))}
        self.web.set_muted(True)
        self.web.seek(target - lead)
        self.web.set_paused(False)
        self._poll.setInterval(GRAB_POLL_MS)
        self._grab_timeout.start()
        self._status("Grabbing the frame: playing up to it, muted, while the site's title and controls "
                     "fade (a few seconds; keep the mouse off the video)…")
        if self.timeline is not None:
            self.timeline.set_busy(True)
        return True

    def _finish_grab(self, timed_out: bool = False) -> None:
        grabbing, self._grabbing = self._grabbing, None
        self._grab_timeout.stop()
        self._poll.setInterval(POLL_MS)
        if self.timeline is not None:
            self.timeline.set_busy(False)
        if grabbing is None or self.web is None:
            return
        image = None if timed_out else self.web.grab_frame()
        if image is not None and not image.isNull():
            self.actions.grab(self.item, image, self.current_time())
        self.web.set_muted(grabbing["muted"])
        self.state["muted"] = grabbing["muted"]
        if grabbing["resume"] and not timed_out:
            # Playing on: it played undisturbed up to here, so the picture is clear now.
            self._smooth_from = self.current_time() - OVERLAY_S * float(self.state.get("rate", 1.0) or 1.0)
        else:
            self.web.set_paused(True)
            self.web.seek(grabbing["target"])
            self.state.update({"playing": False, "time": grabbing["target"]})
            self._smooth_from = None
        if timed_out:
            self._status("Couldn't catch the frame: the video didn't play. Grab it while it plays instead")
        self._refresh()

    def _capture(self, seconds: float) -> bool:
        image = self.web.grab_frame()
        if image is None or image.isNull():
            self._status("Couldn't capture the video's picture")
            return False
        if is_blank(image) and self.state.get("ready"):
            self._status("The captured frame came out black: this graphics setup may not allow capturing the player")
        self.actions.grab(self.item, image, seconds)
        return True

    def _refresh(self) -> None:
        if self.timeline is not None:
            self.timeline.refresh()

    # ---- Following the item -------------------------------------------------------------

    def schedule_follow(self, *_args: Any) -> None:
        if self.web is not None:
            self._follow.start()

    def _item_changed(self, item: WebVideoItem | None) -> None:
        if item is None:  # discarded (deleted, or rebuilt because an attribute changed)
            self.stop()
        else:
            self.schedule_follow()
            self._refresh()  # bookmarks or the start time may have changed

    def follow(self) -> bool:
        """Put the player (and its timeline) on the item again; closes it when the item can't be
        shown. True if shown."""
        view, item, web = self.view, self.item, self.web
        if view is None or item is None or web is None:
            return False
        try:
            visible = item.scene() is not None and item.isVisible() and item.scene() is view.scene()
            rect = upright_screen_rect(view, item) if visible else None
            viewport = view.viewport().rect()
        except RuntimeError:  # the view or the item was deleted
            self.stop()
            return False
        if rect is None:
            self.stop()
            self._status("Stopped the online video: it can play only while shown upright on the board")
            return False
        if rect.width() < MIN_PLAYER_PX or rect.height() < MIN_PLAYER_PX or not rect.intersects(viewport):
            self.stop()
            return False
        web.setGeometry(rect)
        if self.timeline is not None:
            self.timeline.setGeometry(timeline_rect(rect, viewport, self.timeline.sizeHint().height()))
        return True

    # ---- Helpers ------------------------------------------------------------------------

    def _external(self, url: str, message: str) -> None:
        if url:
            self._open_external(url)
            self._status(message)

    def _create_web(self, parent: QWidget) -> Any:
        try:
            if self._make_view is not None:
                return self._make_view(parent)
            return make_web_view(parent)
        except Exception:  # noqa: BLE001  (no WebEngine in this build, or it failed to start)
            log.exception("could not start the web player")
            return None


def timeline_rect(player: QRect, viewport: QRect, height: int, gap: int = 6, min_width: int = 620) -> QRect:
    """Where the timeline goes: above the player (the selection's quick editor bar sits below it),
    at least ``min_width`` wide, kept inside the viewport (over the player's top edge when there is
    no room above it)."""
    width = min(max(player.width(), min_width), viewport.width())
    left = player.center().x() - width // 2
    left = max(viewport.left(), min(left, viewport.right() + 1 - width))
    top = player.top() - gap - height
    if top < viewport.top():
        top = max(player.top(), viewport.top()) + gap
    top = min(top, viewport.bottom() + 1 - height)
    return QRect(left, top, width, height)


def is_blank(image: QImage) -> bool:
    """Whether a captured picture is all black (a capture the graphics driver refused)."""
    small = image.scaled(8, 8, Qt.IgnoreAspectRatio, Qt.FastTransformation)
    return all(small.pixelColor(x, y).value() < 8 for x in range(8) for y in range(8))


# ---- The page in the web view -----------------------------------------------------------------------

_STATE_JS = "window.px ? JSON.stringify(window.px) : null"

_YOUTUBE_JS = """
var player = null;
function onYouTubeIframeAPIReady() {
  player = new YT.Player('player', {
    host: 'https://www.youtube-nocookie.com', videoId: VIDEO_ID, width: '100%', height: '100%',
    playerVars: {autoplay: 1, start: START, controls: 1, rel: 0, playsinline: 1, iv_load_policy: 3,
                 disablekb: 1, fs: 0, origin: location.origin},
    events: {
      onReady: function () { px.ready = true; player.playVideo(); },
      onError: function (e) { px.error = e.data; }
    }
  });
}
setInterval(function () {
  if (!px.ready) return;
  px.time = player.getCurrentTime(); px.duration = player.getDuration();
  var s = player.getPlayerState(); px.playing = (s === 1 || s === 3);
  px.rate = player.getPlaybackRate(); px.muted = player.isMuted();
}, 40);
function pxSeek(t, ahead) { if (px.ready) { player.seekTo(t, ahead !== false); px.time = t; } }
function pxPaused(p) { if (px.ready) { p ? player.pauseVideo() : player.playVideo(); } }
function pxRate(r) { if (px.ready) player.setPlaybackRate(r); }
function pxMuted(m) { if (px.ready) { m ? player.mute() : player.unMute(); } }
"""

_VIMEO_JS = """
var player = new Vimeo.Player(document.getElementById('player'));
player.ready().then(function () { px.ready = true; player.play().catch(function () {}); });
player.on('error', function (e) { px.error = e.name || 'error'; });
function ignore() {}
setInterval(function () {
  if (!px.ready) return;
  player.getCurrentTime().then(function (t) { px.time = t; }, ignore);
  player.getDuration().then(function (d) { px.duration = d; }, ignore);
  player.getPaused().then(function (p) { px.playing = !p; }, ignore);
  player.getPlaybackRate().then(function (r) { px.rate = r; }, ignore);
  player.getMuted().then(function (m) { px.muted = m; }, ignore);
}, 60);
function pxSeek(t, ahead) { player.setCurrentTime(t).catch(ignore); px.time = t; }
function pxPaused(p) { (p ? player.pause() : player.play()).catch(ignore); }
function pxRate(r) { player.setPlaybackRate(r).catch(ignore); }
function pxMuted(m) { player.setMuted(m).catch(ignore); }
"""


def player_page(provider: str, video_id: str, start: int = 0) -> str:
    """The page the web player loads: the site's player filling the widget, driven by its JS API.
    ``window.px`` holds what the player reports; ``pxSeek``/``pxPaused``/``pxRate``/``pxMuted`` drive it."""
    head = ("<!doctype html><html><head><meta charset='utf-8'>"
            "<meta name='referrer' content='strict-origin-when-cross-origin'>"
            "<style>html,body{margin:0;height:100%;background:#000;overflow:hidden}"
            "#player,iframe{border:0;width:100%;height:100%;display:block}</style>"
            "<script>window.px = {ready: false, time: 0, duration: 0, playing: false, rate: 1, muted: false,"
            " error: 0};</script></head><body>")
    if provider == "vimeo":
        src = embed_url("vimeo", video_id, start)
        body = (f"<iframe id='player' src=\"{html.escape(src, quote=True)}\" "
                "referrerpolicy='strict-origin-when-cross-origin' "
                "allow='autoplay; encrypted-media; picture-in-picture'></iframe>"
                "<script src='https://player.vimeo.com/api/player.js'></script>"
                f"<script>{_VIMEO_JS}</script>")
    else:
        # The id is checked to be 11 letters, digits, - or _ (parse_video_url): safe inside the script.
        script = _YOUTUBE_JS.replace("VIDEO_ID", json.dumps(video_id)).replace("START", str(int(start)))
        body = ("<div id='player'></div><script src='https://www.youtube.com/iframe_api'></script>"
                f"<script>{script}</script>")
    return head + body + "</body></html>"


def make_web_view(parent: QWidget) -> Any:
    """A ``QWebEngineView`` for the player (imported here: only when a video is first played)."""
    # QtQuick first: the web view's insides are Qt Quick objects, and the app's own event filters
    # (Python) see their focus and key events. Without QtQuick's types loaded PySide can't wrap
    # those objects and crashes (segfault on the first setFocus into the player).
    import PySide6.QtQuick  # noqa: F401
    from PySide6.QtWebEngineCore import QWebEngineSettings
    from PySide6.QtWebEngineWidgets import QWebEngineView

    from pixelref.ui.canvas import gpu

    gpu.gl_available()  # decided before Qt Quick first draws: with the GL canvas, Quick uses OpenGL too

    class PlayerView(QWebEngineView):
        def __init__(self, parent_widget: QWidget) -> None:
            # The default profile keeps nothing on disk in Qt 6 (off the record): no cookies or
            # history are left behind by watching a video.
            super().__init__(parent_widget)
            # Its own native window. Over the canvas's OpenGL viewport (a QOpenGLWidget) Qt composites
            # the window's GPU widgets only when the canvas itself repaints, so a web view drawn the
            # usual way showed the video black or frozen while it went on playing (and grabbed it
            # black). A native window is composited by the OS, frame by frame. Its ancestors become
            # native too: kept out of them (WA_DontCreateNativeAncestors), the canvas stops showing
            # its own changes while the player is up.
            self.setAttribute(Qt.WA_NativeWindow, True)
            settings = self.settings()
            settings.setAttribute(QWebEngineSettings.PlaybackRequiresUserGesture, False)
            settings.setAttribute(QWebEngineSettings.FullScreenSupportEnabled, False)
            settings.setAttribute(QWebEngineSettings.PluginsEnabled, False)
            settings.setAttribute(QWebEngineSettings.LocalStorageEnabled, True)
            self.page().newWindowRequested.connect(self._open_outside)
            self.setContextMenuPolicy(Qt.NoContextMenu)
            self.page().setBackgroundColor(QColor("#000000"))

        def load_video(self, provider: str, video_id: str, start: int = 0) -> None:
            self.setHtml(player_page(provider, video_id, start), QUrl(PLAYER_BASE_URL))

        def request_state(self, callback: Callable[[Any], None]) -> None:
            def parsed(text: Any) -> None:
                try:
                    callback(json.loads(text) if isinstance(text, str) else None)
                except ValueError:
                    callback(None)

            self.page().runJavaScript(_STATE_JS, 0, parsed)

        def _call(self, function: str, *values: Any) -> None:
            arguments = ", ".join(json.dumps(value) for value in values)
            self.page().runJavaScript(f"window.{function} && {function}({arguments})", 0)

        def seek(self, seconds: float, ahead: bool = True) -> None:
            """``ahead=False`` (while scrubbing): YouTube seeks only within what it has loaded."""
            self._call("pxSeek", float(seconds), bool(ahead))

        def set_paused(self, paused: bool) -> None:
            self._call("pxPaused", bool(paused))

        def set_rate(self, rate: float) -> None:
            self._call("pxRate", float(rate))

        def set_muted(self, muted: bool) -> None:
            self._call("pxMuted", bool(muted))

        def grab_frame(self) -> QImage:
            return self.grab().toImage()

        def _open_outside(self, request: Any) -> None:
            # Links inside the player (the title, "Watch on YouTube") open in the browser.
            from PySide6.QtGui import QDesktopServices

            QDesktopServices.openUrl(request.requestedUrl())

    return PlayerView(parent)
