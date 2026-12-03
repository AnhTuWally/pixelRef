"""Online videos (YouTube, Vimeo): link parsing, adding a link, saving, and the player that sits
over the canvas view. No network: the link lookup is answered by the test, and the web player is a
plain widget (Qt WebEngine can't start on the offscreen platform)."""

from __future__ import annotations

from harness import APP, TMP, make
from PySide6.QtCore import QMimeData, QPointF, QUrl
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QWidget
from pixelref.builtins.webvideo import embed_url, node_size, parse_time, parse_video_url, watch_url
from pixelref.builtins.webvideo.items import WebVideoItem, WebVideoPlayer, cover_source, player_page
from pixelref.plugin_api import CommandError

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
    """Stands in for the QWebEngineView: records what it was asked to load."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.loaded: list[str] = []

    def load_video(self, embed: str) -> None:
        self.loaded.append(embed)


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
    page = player_page(embed_url("youtube", VIDEO) + '"><script>')
    assert "<script>" not in page and "referrerpolicy" in page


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
        assert player.web.loaded == [item.embed_url()]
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
