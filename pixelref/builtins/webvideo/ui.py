"""The Qt side of online videos: adding a link, the poster item, and playing it on the board.

Adding a link asks the site's oEmbed endpoint for the title and poster (and
learns whether the owner allows playing it on other sites), downloads the
poster, then creates the node with the poster embedded. When the lookup fails
(offline, a private video) the node is still made, with what is known.
"""

from __future__ import annotations

import json
from typing import Any

from PySide6.QtCore import QPointF, QUrl
from PySide6.QtGui import QDesktopServices, QGuiApplication, QImage
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest
from PySide6.QtWidgets import QInputDialog, QLineEdit

from pixelref.plugin_api.contracts import IngestHandler, PaletteButton
from pixelref.plugin_api.web import web_urls

from . import fallback_poster_url, oembed_url, parse_video_url, watch_url
from .items import WebVideoItem, WebVideoPlayer

TIMEOUT_MS = 15000
MAX_LINKS = 20
DENIED = {401, 403}  # oEmbed's answer for a video whose owner turned off embedding


def video_links(mime: Any) -> list[str]:
    """The YouTube and Vimeo links a drop or paste carries."""
    return [u.toString() for u in web_urls(mime) if parse_video_url(u.toString()) is not None]


class LinkAdder:
    """Looks a link up (title, poster, embeddable) and adds the node when the answers are in."""

    def __init__(self, ui: Any) -> None:
        self.ui = ui
        self.session = ui.session
        self.api = ui.session.services.require("webvideos")
        self.network = QNetworkAccessManager()
        self.pending: set[Any] = set()

    def add(self, urls: list[str], pos: QPointF) -> None:
        for index, url in enumerate(urls[:MAX_LINKS]):
            ref = parse_video_url(url)
            if ref is None:
                continue
            self._get(oembed_url(ref.provider, ref.video_id),
                      lambda reply, u=url, p=pos + QPointF(index * 30.0, index * 30.0): self._info(reply, u, p))
        self.ui.status(f"Adding {min(len(urls), MAX_LINKS)} online video(s)…")

    def _get(self, url: str, done: Any) -> None:
        request = QNetworkRequest(QUrl(url))
        request.setHeader(QNetworkRequest.KnownHeaders.UserAgentHeader, "Mozilla/5.0 (pixelRef)")
        request.setAttribute(QNetworkRequest.Attribute.RedirectPolicyAttribute,
                             QNetworkRequest.RedirectPolicy.NoLessSafeRedirectPolicy)
        request.setTransferTimeout(TIMEOUT_MS)
        reply = self.network.get(request)
        self.pending.add(reply)

        def finished() -> None:
            self.pending.discard(reply)
            reply.deleteLater()
            done(reply)

        reply.finished.connect(finished)

    def _info(self, reply: QNetworkReply, url: str, pos: QPointF) -> None:
        ref = parse_video_url(url)
        status = reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute)
        info: dict[str, Any] = {}
        if reply.error() == QNetworkReply.NetworkError.NoError:
            try:
                info = json.loads(bytes(reply.readAll()).decode("utf-8", "replace"))
            except ValueError:
                info = {}
        if not isinstance(info, dict):
            info = {}
        embeddable = status not in DENIED
        title = str(info.get("title") or "")
        aspect = None
        if ref.provider == "vimeo":  # YouTube's oEmbed sizes are always 16:9, even for Shorts
            try:
                width, height = float(info.get("width") or 0), float(info.get("height") or 0)
                aspect = width / height if width > 0 and height > 0 else None
            except (TypeError, ValueError):
                aspect = None
        poster = str(info.get("thumbnail_url") or "") or fallback_poster_url(ref.provider, ref.video_id)
        if not poster:
            self.finish(url, pos, title, b"", embeddable, aspect)
            return
        self._get(poster, lambda r: self.finish(url, pos, title, self._image_bytes(r), embeddable, aspect))

    @staticmethod
    def _image_bytes(reply: QNetworkReply) -> bytes:
        if reply.error() != QNetworkReply.NetworkError.NoError:
            return b""
        data = bytes(reply.readAll())
        return data if not QImage.fromData(data).isNull() else b""

    def finish(self, url: str, pos: QPointF, title: str = "", poster: bytes = b"", embeddable: bool = True,
               aspect: float | None = None) -> str:
        """Create the node (one undo step) and select it."""
        with self.session.undo.chunk("Add online video"):
            name = self.api.create(url, pos.x(), pos.y(), title=title, poster=poster, embeddable=embeddable,
                                   aspect=aspect)
        self.session.notify_changed("download")
        if self.session.scene.has(name):
            self.ui.app.run_command("select", [name])
        note = "" if embeddable else " (plays in the browser: its owner turned off playing it elsewhere)"
        self.ui.status(f"Added {title or 'online video'}{note}")
        return name

    def close(self) -> None:
        for reply in list(self.pending):
            reply.abort()
        self.pending.clear()
        self.network.deleteLater()


def activate_webvideo_ui(ui: Any) -> None:
    session = ui.session
    canvas = ui.canvas
    adder = LinkAdder(ui)
    ui.track(adder.close)
    player = WebVideoPlayer(open_external=lambda url: QDesktopServices.openUrl(QUrl(url)), status=ui.status)
    ui.track(player.stop)
    ui.provide_service("webvideo.ui", {"adder": adder, "player": player})

    def factory(_canvas: Any, node: dict[str, Any]) -> WebVideoItem:
        attrs = node.get("attrs", {})
        poster_id = str(attrs.get("poster", "") or "")
        poster = None
        if poster_id:
            asset = session.scene.get_asset(poster_id)
            if asset is not None:
                poster = QImage.fromData(asset.data)
        item = WebVideoItem(node["name"], str(attrs.get("provider", "youtube")), str(attrs.get("video_id", "")),
                            start=int(attrs.get("start", 0) or 0), title=str(attrs.get("title", "") or ""),
                            aspect=float(attrs.get("aspect", 16.0 / 9.0) or 16.0 / 9.0), poster=poster,
                            embeddable=bool(attrs.get("embeddable", True)))
        item.cache_key = (poster_id, "webvideo")
        return item

    def page_url(node: dict[str, Any]) -> str:
        attrs = node.get("attrs", {})
        return watch_url(str(attrs.get("provider", "youtube")), str(attrs.get("video_id", "")),
                         int(attrs.get("start", 0) or 0))

    def describe(_name: str, node: dict[str, Any]) -> list[str]:
        attrs = node.get("attrs", {})
        parts = ["YouTube" if attrs.get("provider") == "youtube" else "Vimeo"]
        if not attrs.get("embeddable", True):
            parts.append("plays in the browser")
        if attrs.get("start"):
            start = int(attrs["start"])
            parts.append(f"from {start // 60:d}:{start % 60:02d}")
        return parts

    def double_click(view: Any, item: Any) -> bool:
        if isinstance(item, WebVideoItem):
            if player.is_playing(item):
                player.stop()
            else:
                player.play(view, item, page_url(canvas.nodes.get(item.node_name, {})))
        return True

    ui.node_ui("webvideo", factory=factory, label="Online Video", icon="movie", badge=("#c96e6e", "V"),
               describe=describe, double_click=double_click)

    # ---- Ingest: before movie.files (15) and image.remote (50), which would try to download the page

    def describe_drop(mime: Any) -> str | None:
        links = video_links(mime)
        if links:
            return f"Drop to add {len(links)} online video{'s' if len(links) != 1 else ''}"
        return None

    def ingest(_view: Any, pos: QPointF, mime: Any) -> Any:
        links = video_links(mime)
        if not links:
            return None
        adder.add(links, pos)
        return "handled"

    handler = IngestHandler("webvideo.links", 14, lambda m: bool(video_links(m)), describe_drop, ingest)
    ui.contribute("ingest.handlers", handler, order=handler.order)

    # ---- Commands ----------------------------------------------------------------------------

    def selected_video() -> str | None:
        names = session.selection.names
        if len(names) == 1 and canvas.nodes.get(names[0], {}).get("type") == "webvideo":
            return names[0]
        return None

    def add_dialog() -> None:
        """Ask for a YouTube or Vimeo link (the clipboard's, when it holds one) and add it."""
        clip = QGuiApplication.clipboard().text().strip()
        guess = clip if parse_video_url(clip) else ""
        url, ok = QInputDialog.getText(ui.app.main_window(), "Add Online Video", "YouTube or Vimeo link:",
                                       QLineEdit.Normal, guess)
        if not ok or not url.strip():
            return
        if parse_video_url(url) is None:
            ui.status("Not a YouTube or Vimeo link")
            return
        view = ui.app.active_view()
        adder.add([url.strip()], view.center() if view is not None else QPointF())

    def play() -> None:
        """Play the selected online video on the board."""
        name = selected_video()
        view = ui.app.active_view()
        item = canvas.item(name) if name else None
        if view is not None and isinstance(item, WebVideoItem):
            player.play(view, item, page_url(canvas.nodes[name]))

    def open_in_browser() -> None:
        """Open the selected online video's page in the web browser."""
        name = selected_video()
        if name:
            QDesktopServices.openUrl(QUrl(page_url(canvas.nodes[name])))

    def copy_link() -> None:
        """Copy the selected online video's link (with its start time)."""
        name = selected_video()
        if name:
            QGuiApplication.clipboard().setText(page_url(canvas.nodes[name]))
            ui.status("Copied the video's link")

    ui.command("add_dialog", add_dialog, undoable=False)
    ui.command("play", play, undoable=False)
    def stop() -> None:
        """Stop the online video that is playing (the poster shows again)."""
        player.stop()

    ui.command("stop", stop, undoable=False)
    ui.command("open_in_browser", open_in_browser, undoable=False)
    ui.command("copy_link", copy_link, undoable=False)
    ui.action("webvideo.add", "webvideo.add_dialog", "Add Online Video…", icon="movie",
              keywords="youtube vimeo link url web online video stream", category="File")
    ui.action("webvideo.play", "webvideo.play", "Play Online Video", icon="movie",
              keywords="youtube vimeo play watch", category="Online Video")
    ui.action("webvideo.stop", "webvideo.stop", "Stop Online Video", keywords="youtube vimeo stop close",
              category="Online Video")
    ui.action("webvideo.open_in_browser", "webvideo.open_in_browser", "Open Video in Browser",
              keywords="youtube vimeo browser web page", category="Online Video")
    ui.action("webvideo.copy_link", "webvideo.copy_link", "Copy Video Link",
              keywords="youtube vimeo url clipboard", category="Online Video")

    has_video = lambda: selected_video() is not None  # noqa: E731
    ui.menu("canvas", "webvideo.add", path="File", group="file.import", order=2)
    ui.menu("canvas", "webvideo.play", group="item", order=20, when=has_video)
    ui.menu("canvas", "webvideo.open_in_browser", group="item", order=21, when=has_video)
    ui.menu("canvas", "webvideo.copy_link", group="item", order=22, when=has_video)
    ui.contribute("palette.buttons", PaletteButton("webvideo.add", "Online Video", "movie", order=12.5))

    def escape() -> bool:
        if player.is_playing():
            player.stop()
            return True
        return False

    ui.escape_handler(escape, order=-10)
