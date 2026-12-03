"""Online videos (YouTube, Vimeo): link parsing, adding a link, saving, and the player that sits
over the canvas view. No network: the link lookup is answered by the test, and the web player is a
plain widget (Qt WebEngine can't start on the offscreen platform)."""

from __future__ import annotations

from harness import APP, TMP, make
from PySide6.QtCore import QMimeData, QPointF, QUrl
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QWidget
from pixelref.builtins.webvideo import (check_bookmarks, embed_url, format_time, node_size, parse_time,
                                        parse_video_url, watch_url)
from pixelref.builtins.webvideo.items import WebVideoItem, cover_source
from pixelref.builtins.webvideo.player import WebVideoPlayer, player_page, timeline_rect
from pixelref.plugin_api import CommandError, SceneError

VIDEO = "dQw4w9WgXcQ"


def _link_mime(url: str, as_text: bool = False) -> QMimeData:
    mime = QMimeData()
    if as_text:
        mime.setText(url)
    else:
        mime.setUrls([QUrl(url)])
    return mime


def _poster_bytes() -> bytes:
    from PySide6.QtCore import QBuffer, QIODevice

    image = QImage(64, 48, QImage.Format_RGB32)
    image.fill(QColor("#3070c0"))
    buffer = QBuffer()
    buffer.open(QIODevice.WriteOnly)
    image.save(buffer, "PNG")
    return bytes(buffer.data())


class FakeWeb(QWidget):
    """Stands in for the QWebEngineView: records what it was asked to do, and plays a pretend
    120-second video whose time the test sets."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.loaded: list[tuple[str, str, int]] = []
        self.calls: list[tuple[str, object]] = []
        self.page_state = {"ready": True, "time": 0.0, "duration": 120.0, "playing": True, "rate": 1.0,
                           "muted": False, "error": 0}

    def load_video(self, provider: str, video_id: str, start: int = 0) -> None:
        self.loaded.append((provider, video_id, start))
        self.page_state["time"] = float(start)

    def request_state(self, callback) -> None:
        callback(dict(self.page_state))

    def seek(self, seconds: float, ahead: bool = True) -> None:
        self.calls.append(("seek", seconds) if ahead else ("scrub", seconds))
        self.page_state["time"] = seconds

    def set_paused(self, paused: bool) -> None:
        self.calls.append(("paused", paused))
        self.page_state["playing"] = not paused

    def set_rate(self, rate: float) -> None:
        self.calls.append(("rate", rate))
        self.page_state["rate"] = rate

    def set_muted(self, muted: bool) -> None:
        self.calls.append(("muted", muted))
        self.page_state["muted"] = muted

    def grab_frame(self) -> QImage:
        image = QImage(320, 180, QImage.Format_RGB32)
        image.fill(QColor("#c04040"))
        return image


# ---- Links ---------------------------------------------------------------------------------------


def test_parse_youtube_links():
    cases = {
        f"https://www.youtube.com/watch?v={VIDEO}": ("youtube", VIDEO, 0, False),
        f"https://www.youtube.com/watch?v={VIDEO}&t=1m30s": ("youtube", VIDEO, 90, False),
        f"https://youtu.be/{VIDEO}?t=42": ("youtube", VIDEO, 42, False),
        f"https://m.youtube.com/watch?v={VIDEO}#t=90": ("youtube", VIDEO, 90, False),
        f"https://music.youtube.com/watch?v={VIDEO}&list=x": ("youtube", VIDEO, 0, False),
        f"https://youtube.com/shorts/{VIDEO}": ("youtube", VIDEO, 0, True),
        f"https://www.youtube.com/embed/{VIDEO}?start=10": ("youtube", VIDEO, 10, False),
        f"https://www.youtube.com/live/{VIDEO}": ("youtube", VIDEO, 0, False),
        f"https://www.youtube-nocookie.com/embed/{VIDEO}": ("youtube", VIDEO, 0, False),
    }
    for url, expected in cases.items():
        ref = parse_video_url(url)
        assert ref is not None, url
        assert (ref.provider, ref.video_id, ref.start, ref.vertical) == expected, (url, ref)


def test_parse_vimeo_links():
    assert parse_video_url("https://vimeo.com/76979871").video_id == "76979871"
    assert parse_video_url("https://vimeo.com/channels/staffpicks/76979871").video_id == "76979871"
    assert parse_video_url("https://vimeo.com/76979871/abcdef1234").video_id == "76979871/abcdef1234"
    ref = parse_video_url("https://player.vimeo.com/video/76979871?h=abcdef12#t=1m")
    assert (ref.provider, ref.video_id, ref.start) == ("vimeo", "76979871/abcdef12", 60)


def test_other_links_are_not_videos():
    for url in ("https://www.youtube.com/watch?v=short", "https://www.youtube.com/@channel",
                "https://example.com/clip.mp4", "https://vimeo.com/about", "youtube.com/watch?v=" + VIDEO,
                "ftp://youtu.be/" + VIDEO, "", "not a link"):
        assert parse_video_url(url) is None, url


def test_times_and_player_urls():
    assert parse_time("90") == 90 and parse_time("1h2m3s") == 3723 and parse_time("01:30") == 90
    assert parse_time("soon") == 0
    assert embed_url("youtube", VIDEO, 5).startswith(f"https://www.youtube-nocookie.com/embed/{VIDEO}?")
    assert "start=5" in embed_url("youtube", VIDEO, 5)
    assert embed_url("vimeo", "1/abcdef12") == "https://player.vimeo.com/video/1?h=abcdef12&autoplay=1"
    assert watch_url("youtube", VIDEO, 7) == f"https://www.youtube.com/watch?v={VIDEO}&t=7s"
    page = player_page("youtube", VIDEO, 12)
    assert "iframe_api" in page and f'"{VIDEO}"' in page and "start: 12" in page and "controls: 1" in page
    vimeo = player_page("vimeo", "76979871/abcdef12", 3)
    assert "player.vimeo.com/api/player.js" in vimeo and "h=abcdef12&amp;autoplay=1" in vimeo and "controls=0" not in vimeo
    assert format_time(83.47, fraction=True) == "1:23.4" and format_time(3725) == "1:02:05"
    assert check_bookmarks([12.345, 3, 12.35, 0]) == [0.0, 3.0, 12.35]
    try:
        check_bookmarks([-1])
        raise AssertionError("should have raised")
    except SceneError:
        pass


def test_sizes_and_poster_cropping():
    assert node_size(16 / 9) == (480.0, 270.0)
    width, height = node_size(9 / 16)
    assert height == 480.0 and abs(width - 270.0) < 1e-6
    from PySide6.QtCore import QRectF

    # YouTube's 4:3 posters lose their letterbox bars in a 16:9 frame.
    source = cover_source(480, 360, QRectF(0, 0, 480, 270))
    assert abs(source.height() - 270.0) < 1e-6 and abs(source.top() - 45.0) < 1e-6


# ---- Nodes ---------------------------------------------------------------------------------------


def test_add_url_command_creates_a_node():
    h = make()
    try:
        assert "webvideo" in h.run("node_types")
        name = h.run("webvideo.add_url", f"https://youtu.be/{VIDEO}?t=12", [100.0, 50.0])
        attrs = h.attrs(name)
        assert (attrs["provider"], attrs["video_id"], attrs["start"]) == ("youtube", VIDEO, 12)
        assert attrs["embeddable"] is True and attrs["poster"] == ""
        h.refresh()
        assert isinstance(h.item(name), WebVideoItem)
        try:
            h.run("webvideo.add_url", "https://example.com/page", [0.0, 0.0])
            raise AssertionError("should have raised")
        except CommandError as exc:
            assert "Not a YouTube or Vimeo link" in str(exc)
    finally:
        h.close()


def test_dropping_or_pasting_a_link_looks_it_up():
    h = make()
    try:
        adder = h.service("webvideo.ui")["adder"]
        asked: list[tuple[list[str], QPointF]] = []
        adder.add = lambda urls, pos: asked.append((urls, pos))
        before = set(h.scene.nodes)
        h.drop(QPointF(10.0, 20.0), _link_mime(f"https://www.youtube.com/watch?v={VIDEO}"))
        h.drop(QPointF(10.0, 20.0), _link_mime("https://vimeo.com/76979871", as_text=True))
        assert [urls for urls, _pos in asked] == [[f"https://www.youtube.com/watch?v={VIDEO}"],
                                                   ["https://vimeo.com/76979871"]]
        assert set(h.scene.nodes) == before, "the node comes once the lookup answers, not at the drop"
    finally:
        h.close()


def test_a_finished_lookup_adds_one_undoable_node_with_its_poster():
    h = make()
    try:
        adder = h.service("webvideo.ui")["adder"]
        name = adder.finish(f"https://youtu.be/{VIDEO}", QPointF(0.0, 0.0), title="A Talk: on clouds!",
                            poster=_poster_bytes(), embeddable=False)
        attrs = h.attrs(name)
        assert name.startswith("A Talk on clouds")
        assert attrs["title"] == "A Talk: on clouds!" and attrs["embeddable"] is False
        assert attrs["poster"] and h.scene.get_asset(attrs["poster"]) is not None
        assert h.sel() == [name]
        h.undo()
        assert not h.has(name)
    finally:
        h.close()


def test_saved_and_opened_again():
    h = make()
    try:
        adder = h.service("webvideo.ui")["adder"]
        name = adder.finish(f"https://youtube.com/shorts/{VIDEO}", QPointF(0.0, 0.0), title="Short",
                            poster=_poster_bytes())
        path = TMP / "webvideo.pxref"
        assert h.save_to(path)
        assert h.open(path)
        attrs = h.attrs(name)
        assert attrs["video_id"] == VIDEO and attrs["title"] == "Short"
        assert abs(attrs["aspect"] - 9 / 16) < 1e-4
        assert h.scene.get_asset(attrs["poster"]) is not None, "the poster is embedded in the board"
        h.refresh()
        rect = h.item(name).boundingRect()
        assert rect.height() > rect.width()
    finally:
        h.close()


# ---- The player ----------------------------------------------------------------------------------


def _player(opened: list[str] | None = None) -> WebVideoPlayer:
    return WebVideoPlayer(make_view=FakeWeb, open_external=(opened.append if opened is not None else None))


def test_player_sits_on_the_item_and_follows_the_camera():
    h = make()
    try:
        name = h.run("webvideo.add_url", f"https://youtu.be/{VIDEO}", [0.0, 0.0])
        h.refresh()
        view, item = h.view, h.item(name)
        view.fit_rect(h.app.canvas.scene_bounds([item]))
        APP.processEvents()
        player = _player()
        assert player.play(view, item, "https://example.com")
        assert player.web.loaded == [("youtube", VIDEO, 0)]
        assert item.playing and player.is_playing(item)
        expected = view.mapFromScene(item.mapToScene(item.boundingRect())).boundingRect()
        assert player.web.geometry() == expected
        view.pan_by(QPointF(40.0, 0.0))
        view.flush_pan()
        APP.processEvents()
        moved = view.mapFromScene(item.mapToScene(item.boundingRect())).boundingRect()
        assert player.web.geometry() == moved and moved != expected
        player.stop()
        assert not item.playing and player.web is None
    finally:
        h.close()


def test_escape_in_the_player_stops_it():
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    h = make()
    try:
        name = h.run("webvideo.add_url", f"https://youtu.be/{VIDEO}", [0.0, 0.0])
        h.refresh()
        h.view.fit_rect(h.app.canvas.scene_bounds([h.item(name)]))
        player = h.service("webvideo.ui")["player"]  # the app's own: its Esc handler is registered
        player._make_view = FakeWeb
        h.select([name])
        h.run("webvideo.play")
        assert player.is_playing(h.item(name))
        web = player.web
        h.window.activateWindow()
        web.setFocus()
        APP.processEvents()
        QTest.keyClick(web, Qt.Key_Escape)
        APP.processEvents()
        assert player.web is None and not h.item(name).playing
    finally:
        h.close()


def test_player_closes_when_rotated_or_discarded():
    h = make()
    try:
        name = h.run("webvideo.add_url", f"https://youtu.be/{VIDEO}", [0.0, 0.0])
        h.refresh()
        view, item = h.view, h.item(name)
        view.fit_rect(h.app.canvas.scene_bounds([item]))
        player = _player()
        assert player.play(view, item)
        view.set_camera(rotation=30.0)
        APP.processEvents()
        assert player.web is None, "a web page can't be rotated: the poster is back"
        view.set_camera(rotation=0.0)
        APP.processEvents()
        assert player.play(view, item)
        h.scene.delete_node(name)
        h.refresh()
        APP.processEvents()
        assert player.web is None
    finally:
        h.close()


def test_videos_that_cant_be_embedded_open_in_the_browser():
    h = make()
    try:
        adder = h.service("webvideo.ui")["adder"]
        name = adder.finish(f"https://youtu.be/{VIDEO}", QPointF(0.0, 0.0), embeddable=False)
        h.refresh()
        opened: list[str] = []
        player = _player(opened)
        assert not player.play(h.view, h.item(name), watch_url("youtube", VIDEO))
        assert opened == [watch_url("youtube", VIDEO)] and player.web is None
    finally:
        h.close()


def test_no_webengine_falls_back_to_the_browser():
    h = make()
    try:
        name = h.run("webvideo.add_url", f"https://youtu.be/{VIDEO}", [0.0, 0.0])
        h.refresh()
        opened: list[str] = []

        def broken(_parent):
            raise ImportError("No module named 'PySide6.QtWebEngineWidgets'")

        player = WebVideoPlayer(make_view=broken, open_external=opened.append)
        assert not player.play(h.view, h.item(name), "https://youtu.be/x")
        assert opened == ["https://youtu.be/x"] and not h.item(name).playing
    finally:
        h.close()


# ---- Timeline: bookmarks, start time, frames -----------------------------------------------------


def _settle() -> None:
    """Let the canvas catch up the way it does in the app (its deferred, incremental refresh; the
    harness's refresh() rebuilds every item, which would close the player)."""
    for _ in range(5):
        APP.processEvents()


def _playing(h, url: str = f"https://youtu.be/{VIDEO}"):
    """A video playing over the main view through the app's own player (with its timeline)."""
    name = h.run("webvideo.add_url", url, [0.0, 0.0])
    h.refresh()
    h.view.fit_rect(h.app.canvas.scene_bounds([h.item(name)]), margin=200)
    APP.processEvents()
    player = h.service("webvideo.ui")["player"]
    player._make_view = FakeWeb
    h.select([name])
    h.run("webvideo.play")
    assert player.is_playing(h.item(name))
    # Whether the site's title and controls cover the picture depends on the clock and the mouse:
    # the tests say so themselves (by default: nothing covers it).
    player.overlay_likely = lambda: False
    player.poll()
    return name, player


def test_timeline_sits_above_the_player_and_shows_the_time():
    from PySide6.QtCore import QRect

    h = make()
    try:
        _name, player = _playing(h)
        bar, web = player.timeline, player.web
        assert bar is not None and bar.isVisible()
        assert bar.geometry().bottom() < web.geometry().top(), "above the player when there is room"
        web.page_state["time"] = 83.47
        player.poll()
        assert bar.time_label.text() == "1:23.4 / 2:00"
        assert bar.play_button.text() == "❚❚"
        # No room above: the bar goes over the player's top edge, inside the view; never narrower than 620.
        rect = timeline_rect(QRect(100, 10, 400, 225), QRect(0, 0, 800, 330), 34)
        assert rect.top() >= 10 and rect.bottom() < 235 and rect.width() == 620 and rect.left() >= 0
        player.stop()
        assert player.timeline is None
    finally:
        h.close()


def test_play_pause_step_speed_and_mute():
    h = make()
    try:
        _name, player = _playing(h)
        web = player.web
        web.page_state["time"] = 10.0
        player.poll()
        player.toggle_play()
        assert web.calls[-1] == ("paused", True) and player.timeline.play_button.text() == "▶"
        player.step(1)
        assert web.calls[-1][0] == "seek" and abs(web.calls[-1][1] - (10.0 + 1 / 30)) < 1e-6
        web.page_state["playing"] = True
        player.poll()
        player.step(-1)
        assert ("paused", True) in web.calls[-2:], "stepping pauses first"
        player.cycle_rate()
        assert web.calls[-1] == ("rate", 0.25) and player.timeline.rate_button.text() == "¼×"
        player.cycle_rate()
        player.cycle_rate()
        assert web.calls[-1] == ("rate", 1.0)
        player.toggle_mute()
        assert web.calls[-1] == ("muted", True) and player.state["muted"]
        player.seek(500.0)
        assert web.calls[-1] == ("seek", 120.0), "seeking stays inside the video"
    finally:
        h.close()


def test_bookmarks_and_start_time_keep_the_video_playing():
    h = make()
    try:
        name, player = _playing(h)
        item, web = h.item(name), player.web
        web.page_state["time"] = 42.123
        player.poll()
        h.run("webvideo.bookmark")
        _settle()
        assert h.attr(name, "bookmarks") == [42.12]
        assert h.item(name) is item and player.is_playing(item), "a live attribute: same item, still playing"
        assert item.bookmarks == [42.12]
        web.page_state["time"] = 7.9
        player.poll()
        h.run("webvideo.bookmark")
        h.run("webvideo.set_start")
        _settle()
        assert h.attr(name, "bookmarks") == [7.9, 42.12] and h.attr(name, "start") == 7
        assert player.is_playing(item) and item.start == 7
        # Jumping: next from 7.9 is 42.12; previous from there is the bookmark at 7.9.
        player.jump_bookmark(1)
        assert web.calls[-1] == ("seek", 42.12)
        player.poll()
        player.jump_bookmark(-1)
        assert web.calls[-1] == ("seek", 7.9)
        player.remove_bookmark(42.12)
        assert h.attr(name, "bookmarks") == [7.9]
        h.undo()
        _settle()
        assert h.attr(name, "bookmarks") == [7.9, 42.12] and item.bookmarks == [7.9, 42.12]
        assert player.is_playing(item), "undoing a bookmark doesn't stop the video either"
        # Another attribute (not live) still rebuilds the item, which closes the player.
        h.run("set_attrs", name, {"title": "Renamed"})
        _settle()
        assert not player.is_playing()
    finally:
        h.close()


def test_the_track_seeks_and_finds_markers():
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest

    h = make()
    try:
        name, player = _playing(h)
        h.run("set_attrs", name, {"bookmarks": [30.0], "start": 90})
        _settle()
        track = player.timeline.track
        assert abs(track.time_at(track.x_for(60.0)) - 60.0) < 0.5
        assert track.mark_at(track.x_for(30.0) + 3) == ("bookmark", 30.0)
        assert track.mark_at(track.x_for(90.0)) == ("start", 90.0)
        assert track.mark_at(track.x_for(60.0)) is None
        QTest.mouseClick(track, Qt.LeftButton, pos=QPoint(round(track.x_for(30.0)), track.height() // 2))
        assert player.web.calls[-1] == ("seek", 30.0), "clicking a bookmark goes to it exactly"
        QTest.mouseClick(track, Qt.LeftButton, pos=QPoint(round(track.x_for(60.0)), track.height() // 2))
        seeks = [c for c in player.web.calls if c[0] == "seek"]
        assert abs(seeks[-1][1] - 60.0) < 0.5 and player.web.calls[-1] == ("paused", False)
    finally:
        h.close()


def test_the_playhead_stays_where_it_was_sent_while_the_page_still_reports_the_old_time():
    import pixelref.builtins.webvideo.player as player_module

    h = make()
    try:
        _name, player = _playing(h)
        web = player.web
        web.page_state["time"] = 10.0
        player.poll()
        player.seek(80.0)
        stale = dict(web.page_state, time=10.2)  # the site hasn't moved yet
        player._on_state(stale)
        assert player.current_time() == 80.0, "no jump back to the old time"
        # Steps add up from where it was sent, not from the stale report (paused, a stale
        # report one step away isn't taken for having arrived).
        player.step(1)
        player._on_state(dict(stale, time=10.25, playing=False))
        player.step(1)
        player._on_state(dict(stale, time=80.0 + 1 / 30, playing=False))
        assert abs(player.current_time() - (80.0 + 2 / 30)) < 1e-6
        # Once the page reports a time near it, the page's time counts again.
        player._on_state(dict(web.page_state, time=80.0 + 2 / 30, playing=False))
        player.toggle_play()
        player._on_state(dict(web.page_state, time=80.4, playing=True))
        assert player.current_time() == 80.4
        player._on_state(dict(web.page_state, time=81.0))
        assert player.current_time() == 81.0
        # A seek the site never makes doesn't hold the playhead forever.
        player.seek(30.0)
        player._seek_hold["until"] = 0.0
        player._on_state(dict(web.page_state, time=12.0))
        assert player.current_time() == 12.0
        assert player_module.SEEK_HOLD_S > 1.0
    finally:
        h.close()


def test_dragging_the_playhead_pauses_follows_the_mouse_and_resumes():
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest

    h = make()
    try:
        _name, player = _playing(h)
        web = player.web
        track = player.timeline.track
        middle = track.height() // 2
        web.page_state["time"] = 5.0
        player.poll()
        assert player.state["playing"]
        QTest.mousePress(track, Qt.LeftButton, pos=QPoint(round(track.x_for(20.0)), middle))
        assert ("paused", True) in web.calls, "scrubbing pauses"
        QTest.mouseMove(track, QPoint(round(track.x_for(50.0)), middle))
        assert abs(player.current_time() - 50.0) < 0.5, "the playhead follows the mouse at once"
        # The page's reports (time and playing) don't move the playhead under the mouse.
        player._on_state(dict(web.page_state, time=5.2, playing=True))
        assert abs(player.current_time() - 50.0) < 0.5 and not player.state["playing"]
        track._flush_seek()
        assert web.calls[-1][0] == "scrub", "while dragging: quick seeks"
        QTest.mouseRelease(track, Qt.LeftButton, pos=QPoint(round(track.x_for(70.0)), middle))
        seek = [c for c in web.calls if c[0] == "seek"][-1]
        assert abs(seek[1] - 70.0) < 0.5 and web.calls[-1] == ("paused", False), "a real seek, then plays on"
        assert player.state["playing"] and player._scrub is None
        # Paused before the drag: stays paused after it.
        player.toggle_play()
        QTest.mousePress(track, Qt.LeftButton, pos=QPoint(round(track.x_for(40.0)), middle))
        QTest.mouseRelease(track, Qt.LeftButton, pos=QPoint(round(track.x_for(40.0)), middle))
        assert web.calls[-1][0] == "seek" and not player.state["playing"]
    finally:
        h.close()


def test_grab_frame_adds_an_image_beside_the_video():
    h = make()
    try:
        name, player = _playing(h)
        player.web.page_state["time"] = 83.4
        player.poll()
        before = set(h.scene.nodes)
        h.run("webvideo.grab_frame")
        created = [n for n in h.scene.nodes if n not in before]
        assert len(created) == 1 and h.type_of(created[0]) == "image"
        image = created[0]
        assert image.endswith("@ 1:23"), image
        _settle()
        video_rect = h.item(name).sceneBoundingRect()
        image_rect = h.item(image).sceneBoundingRect()
        assert image_rect.left() > video_rect.right() and abs(image_rect.top() - video_rect.top()) < 0.5
        assert abs(image_rect.width() - video_rect.width()) < 0.5, "as wide as the video on the board"
        metadata = h.attr(image, "metadata")
        assert metadata["source"] == f"https://www.youtube.com/watch?v={VIDEO}&t=83s"
        assert metadata["time"] == "1:23.4"
        assert player.is_playing(h.item(name))
        h.run("webvideo.grab_frame")
        second = [n for n in h.scene.nodes if n not in before and n != image][0]
        _settle()
        assert h.item(second).sceneBoundingRect().top() > image_rect.bottom(), "the next grab goes below"
        h.undo()
        assert not h.has(second) and h.has(image)
    finally:
        h.close()


def test_grabbing_while_paused_plays_up_to_the_frame_without_the_pause_overlay():
    h = make()
    try:
        name, player = _playing(h)
        web = player.web
        web.page_state.update({"time": 50.0, "playing": False})
        player.poll()
        before = set(h.scene.nodes)
        assert player.grab_frame()
        assert ("muted", True) in web.calls and ("seek", 45.0) in web.calls and web.calls[-1] == ("paused", False)
        assert not player.timeline.grab_button.isEnabled(), "the controls wait for the grab"
        assert not player.grab_frame(), "one grab at a time"
        # The first answer can still have the old time: nothing is captured until it has rewound.
        web.page_state.update({"time": 50.0, "playing": True})
        player._on_state(dict(web.page_state))
        assert set(h.scene.nodes) == before
        web.page_state["time"] = 46.0
        player.poll()
        assert set(h.scene.nodes) == before
        web.page_state["time"] = 50.01
        player.poll()
        created = [n for n in h.scene.nodes if n not in before]
        assert len(created) == 1 and created[0].endswith("@ 0:50")
        assert web.calls[-3:] == [("muted", False), ("paused", True), ("seek", 50.0)], web.calls[-3:]
        assert player.state["playing"] is False and player.current_time() == 50.0
        assert player.is_playing(h.item(name)) and player.timeline.grab_button.isEnabled()
    finally:
        h.close()


def test_the_picture_counts_as_clear_only_after_playing_on_smoothly():
    h = make()
    try:
        _name, player = _playing(h)
        web = player.web
        del player.overlay_likely  # the real check (the helper had it say "clear")
        player._settled_at = 0.0  # (time since the last disturbance: these steps are instant)

        def report(seconds: float, playing: bool = True) -> None:
            web.page_state.update({"time": seconds, "playing": playing})
            player.poll()

        report(10.0)
        assert player.overlay_likely(), "just started counting"
        for t in (10.5, 11.5, 12.5, 13.5, 14.5):
            report(t)
        assert player.overlay_likely(), "4.5 s of playing isn't enough"
        report(15.5)
        assert not player.overlay_likely(), "5 s played smoothly: clear"
        report(15.5)  # stalled to load: the site shows its controls again when it goes on
        report(16.0)
        assert player.overlay_likely()
        for t in range(17, 22):
            report(float(t))
        assert not player.overlay_likely()
        report(60.0)  # a jump (a seek made in the site's own controls)
        assert player.overlay_likely()
        for t in range(61, 67):
            report(float(t))
        assert not player.overlay_likely()
        player.toggle_play()
        report(66.0, playing=False)
        assert player.overlay_likely(), "paused: the pause overlay shows"
        # So a grab while paused always replays up to the frame.
        calls = len(web.calls)
        player.grab_frame()
        assert ("seek", 61.0) in web.calls[calls:]
    finally:
        h.close()


def test_grabs_wait_for_the_site_overlay_to_fade_when_it_may_cover_the_picture():
    h = make()
    try:
        _name, player = _playing(h)
        web = player.web
        covered = [True]
        player.overlay_likely = lambda: covered[0]
        # Playing, just after a seek: replay from 5 s before, catch the frame, keep playing.
        web.page_state.update({"time": 30.0, "playing": True})
        player.poll()
        before = set(h.scene.nodes)
        player.grab_frame()
        assert ("seek", 25.0) in web.calls and set(h.scene.nodes) == before
        web.page_state["time"] = 26.0
        player.poll()
        web.page_state["time"] = 30.0
        player.poll()
        assert len([n for n in h.scene.nodes if n not in before]) == 1
        assert web.calls[-1] == ("muted", False), "it keeps playing: no pause or seek back"
        assert player.state["playing"] is True
        # Having played up to the frame, the picture is clear: the next grab is at once.
        covered[0] = False
        before = set(h.scene.nodes)
        calls = len(web.calls)
        player.grab_frame()
        assert len(web.calls) == calls and len([n for n in h.scene.nodes if n not in before]) == 1
        # Paused: replays.
        covered[0] = True
        player.toggle_play()
        player.poll()
        calls = len(web.calls)
        player.grab_frame()
        assert ("muted", True) in web.calls[calls:], "replays instead of using a covered picture"
    finally:
        h.close()


def test_a_video_that_refuses_embedding_while_loading_opens_in_the_browser():
    h = make()
    try:
        _name, player = _playing(h)
        opened: list[str] = []
        player._open_external = opened.append
        player.web.page_state["error"] = 150
        player.poll()
        assert not player.is_playing() and opened and opened[0].startswith("https://www.youtube.com/watch")
    finally:
        h.close()


def test_timeline_commands_need_a_playing_video():
    h = make()
    try:
        name = h.run("webvideo.add_url", f"https://youtu.be/{VIDEO}", [0.0, 0.0])
        h.run("webvideo.bookmark")
        h.run("webvideo.grab_frame")
        assert h.attrs(name).get("bookmarks", []) == []
        assert h.nodes_of("image") == []
    finally:
        h.close()
