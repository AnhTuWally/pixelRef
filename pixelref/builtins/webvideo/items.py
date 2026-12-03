"""The online video item (a poster on the board) and the player that plays it in place.

Why the player is a widget over the view, not a graphics item: Qt WebEngine
composites on the GPU, and a ``QWebEngineView`` inside a ``QGraphicsProxyWidget``
is not supported (it renders blank or flickers, and can't be rotated). So the
board only ever holds the poster, an ordinary item that zooms, rotates and
exports like any other. Playing puts one shared web view on top of the canvas
view, over the item's on-screen rectangle, and keeps it there as the camera and
the item move. When the item can't be shown upright on screen (the view or the
item is rotated or flipped), or leaves the view, the player closes and the
poster is back.

QtWebEngine is only imported when something is first played. A build without
it, or a video whose owner turned off playback on other sites, opens the video
in the browser instead.
"""

from __future__ import annotations

import html
import logging
from typing import Any, Callable

from PySide6.QtCore import QObject, QPointF, QRect, QRectF, QTimer, QUrl, Qt
from PySide6.QtGui import QColor, QFont, QImage, QLinearGradient, QPainter, QPainterPath, QPen, QPolygonF
from PySide6.QtWidgets import QGraphicsItem, QWidget

from pixelref.plugin_api.ui import NodeItemMixin

from . import embed_url, node_size

log = logging.getLogger(__name__)

PLAYER_BASE_URL = "https://pixelref.local/"  # YouTube refuses embeds that send no referrer (error 153)
MIN_PLAYER_PX = 4  # a player smaller than this on screen is closed


class WebVideoItem(NodeItemMixin, QGraphicsItem):
    """An online video at rest: its poster, title and a play badge."""

    def __init__(self, node_name: str, provider: str, video_id: str, start: int = 0, title: str = "",
                 aspect: float = 16.0 / 9.0, poster: QImage | None = None, embeddable: bool = True) -> None:
        super().__init__()
        self._init_node(node_name, "webvideo", None)
        self.cache_key: Any = None
        self.provider = provider
        self.video_id = video_id
        self.start = int(start or 0)
        self.title = title
        self.embeddable = bool(embeddable)
        self._size = node_size(aspect)
        self._poster = poster if poster is not None and not poster.isNull() else None
        self.playing = False
        # Called with the item when it moves or is discarded (the player follows or closes).
        self.geometry_listeners: list[Callable[["WebVideoItem"], None]] = []
        self.setFlag(QGraphicsItem.ItemIsSelectable, True)
        self.setFlag(QGraphicsItem.ItemIsMovable, True)
        self.setFlag(QGraphicsItem.ItemSendsGeometryChanges, True)

    def embed_url(self) -> str:
        return embed_url(self.provider, self.video_id, self.start)

    def stop_movie(self) -> None:
        """The item is being rebuilt or discarded (same hook as a movie): close its player."""
        self._notify_geometry(discarded=True)

    def _notify_geometry(self, discarded: bool = False) -> None:
        for listener in list(self.geometry_listeners):
            try:
                listener(None if discarded else self)
            except Exception:  # noqa: BLE001
                log.exception("online video geometry listener failed")
        if discarded:
            self.geometry_listeners.clear()

    def set_playing(self, playing: bool) -> None:
        if self.playing != playing:
            self.playing = playing
            self.update()

    # ---- QGraphicsItem ------------------------------------------------------------------

    def boundingRect(self) -> QRectF:
        return QRectF(0.0, 0.0, self._size[0], self._size[1])

    def itemChange(self, change, value):  # noqa: ANN001
        if change in (QGraphicsItem.ItemPositionHasChanged, QGraphicsItem.ItemTransformHasChanged,
                      QGraphicsItem.ItemVisibleHasChanged):
            if change == QGraphicsItem.ItemPositionHasChanged:
                self._notify_moved()
            self._notify_geometry()
        return super().itemChange(change, value)

    def paint_content(self, painter: QPainter, option, widget=None) -> None:  # noqa: ANN001
        rect = self.boundingRect()
        painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.fillRect(rect, QColor("#111216"))
        if self._poster is not None:
            painter.drawImage(rect, self._poster, cover_source(self._poster.width(), self._poster.height(), rect))
        else:
            painter.setPen(QColor("#606878"))
            painter.drawText(rect.adjusted(12, 12, -12, -12), Qt.AlignCenter | Qt.TextWordWrap,
                             "YouTube video" if self.provider == "youtube" else "Vimeo video")
        if self.playing:
            return  # the player covers it; this shows only for the moment it opens
        self._paint_title(painter, rect)
        self._paint_badge(painter, rect)

    def _paint_title(self, painter: QPainter, rect: QRectF) -> None:
        if not self.title:
            return
        band = QRectF(rect.left(), rect.top(), rect.width(), min(rect.height(), 56.0))
        shade = QLinearGradient(band.topLeft(), band.bottomLeft())
        shade.setColorAt(0.0, QColor(0, 0, 0, 170))
        shade.setColorAt(1.0, QColor(0, 0, 0, 0))
        painter.fillRect(band, shade)
        font = QFont(painter.font())
        font.setPixelSize(15)
        painter.setFont(font)
        painter.setPen(QColor("#f2f2f2"))
        text = painter.fontMetrics().elidedText(self.title, Qt.ElideRight, int(rect.width() - 24))
        painter.drawText(band.adjusted(12, 8, -12, 0), Qt.AlignLeft | Qt.AlignTop, text)

    def _paint_badge(self, painter: QPainter, rect: QRectF) -> None:
        radius = max(10.0, min(34.0, min(rect.width(), rect.height()) * 0.12))
        center = rect.center()
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(0, 0, 0, 150) if self.embeddable else QColor(60, 60, 60, 170))
        painter.drawEllipse(center, radius, radius)
        painter.setBrush(QColor("#ffffff"))
        r = radius * 0.42
        triangle = QPolygonF([center + QPointF(-r * 0.7, -r), center + QPointF(-r * 0.7, r), center + QPointF(r, 0.0)])
        path = QPainterPath()
        path.addPolygon(triangle)
        painter.drawPath(path)
        if not self.embeddable:  # a small arrow: this one opens in the browser
            painter.setPen(QPen(QColor("#ffffff"), max(1.5, radius * 0.08)))
            corner = center + QPointF(radius * 0.95, -radius * 0.95)
            painter.drawLine(corner - QPointF(radius * 0.35, -radius * 0.35), corner)


def cover_source(width: int, height: int, target: QRectF) -> QRectF:
    """The part of a ``width`` × ``height`` image that fills ``target`` without stretching (centred).
    YouTube's posters are 4:3 with black bars around a 16:9 picture: this crops the bars away."""
    if width <= 0 or height <= 0 or target.width() <= 0 or target.height() <= 0:
        return QRectF(0, 0, max(0, width), max(0, height))
    want = target.width() / target.height()
    have = width / height
    if have > want:
        w = height * want
        return QRectF((width - w) / 2.0, 0.0, w, float(height))
    h = width / want
    return QRectF(0.0, (height - h) / 2.0, float(width), h)


def upright_screen_rect(view: Any, item: QGraphicsItem) -> QRect | None:
    """Where ``item`` is on ``view``'s viewport, when it shows there upright and unflipped (a web
    page can't be rotated or mirrored); None otherwise."""
    transform = item.sceneTransform() * view.transform()
    if abs(transform.m12()) > 1e-6 or abs(transform.m21()) > 1e-6:
        return None
    if transform.m11() <= 0 or transform.m22() <= 0:
        return None
    polygon = view.mapFromScene(item.mapToScene(item.boundingRect()))
    return polygon.boundingRect()


class WebVideoPlayer(QObject):
    """The one web player, shown over the canvas view on the item it plays.

    ``make_view(parent)`` builds the widget that shows a web page; the default makes a
    ``QWebEngineView``. Tests pass a plain widget factory (WebEngine can't start offscreen).
    """

    def __init__(self, make_view: Callable[[QWidget], Any] | None = None,
                 open_external: Callable[[str], None] | None = None,
                 status: Callable[[str], None] | None = None) -> None:
        super().__init__()
        self._make_view = make_view
        self._open_external = open_external or (lambda url: None)
        self._status = status or (lambda text: None)
        self.view: Any = None  # the canvas view it shows on
        self.item: WebVideoItem | None = None
        self.web: Any = None
        self._camera_connection: Any = None
        self._follow = QTimer(self)
        self._follow.setSingleShot(True)
        self._follow.setInterval(0)
        self._follow.timeout.connect(self.follow)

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
        self.view, self.item, self.web = view, item, web
        item.geometry_listeners.append(self._item_changed)
        signal = getattr(view, "camera_changed", None)
        if signal is not None:
            signal.connect(self.schedule_follow)
            self._camera_connection = signal
        load = getattr(web, "load_video", None)
        if callable(load):
            load(item.embed_url())
        item.set_playing(True)
        if not self.follow():
            return False
        web.show()
        web.raise_()
        web.setFocus()
        return True

    def stop(self) -> None:
        item, web, signal = self.item, self.web, self._camera_connection
        self.item = self.web = self.view = self._camera_connection = None
        self._follow.stop()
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
        if web is not None:
            try:
                web.hide()
                web.deleteLater()  # drops the page: sound stops with it
            except RuntimeError:
                pass

    def is_playing(self, item: Any = None) -> bool:
        return self.web is not None and (item is None or self.item is item)

    # ---- Following the item -------------------------------------------------------------

    def schedule_follow(self, *_args: Any) -> None:
        if self.web is not None:
            self._follow.start()

    def _item_changed(self, item: WebVideoItem | None) -> None:
        if item is None:  # discarded (deleted, or rebuilt because an attribute changed)
            self.stop()
        else:
            self.schedule_follow()

    def follow(self) -> bool:
        """Put the player on the item again; closes it when the item can't be shown. True if shown."""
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


def player_page(embed: str) -> str:
    """The page the web player loads: the site's embedded player, filling the widget."""
    return (
        "<!doctype html><html><head><meta charset='utf-8'>"
        "<meta name='referrer' content='strict-origin-when-cross-origin'>"
        "<style>html,body{margin:0;height:100%;background:#000;overflow:hidden}"
        "iframe{border:0;width:100%;height:100%;display:block}</style></head><body>"
        f"<iframe src=\"{html.escape(embed, quote=True)}\" referrerpolicy='strict-origin-when-cross-origin' "
        "allow='autoplay; encrypted-media; picture-in-picture' allowfullscreen></iframe>"
        "</body></html>"
    )


def make_web_view(parent: QWidget) -> Any:
    """A ``QWebEngineView`` for the player (imported here: only when a video is first played)."""
    # QtQuick first: the web view's insides are Qt Quick objects, and the app's own event filters
    # (Python) see their focus and key events. Without QtQuick's types loaded PySide can't wrap
    # those objects and crashes (segfault on the first setFocus into the player).
    import PySide6.QtQuick  # noqa: F401
    from PySide6.QtWebEngineCore import QWebEngineSettings
    from PySide6.QtWebEngineWidgets import QWebEngineView

    class PlayerView(QWebEngineView):
        def __init__(self, parent_widget: QWidget) -> None:
            # The default profile keeps nothing on disk in Qt 6 (off the record): no cookies or
            # history are left behind by watching a video.
            super().__init__(parent_widget)
            settings = self.settings()
            settings.setAttribute(QWebEngineSettings.PlaybackRequiresUserGesture, False)
            settings.setAttribute(QWebEngineSettings.FullScreenSupportEnabled, False)
            settings.setAttribute(QWebEngineSettings.PluginsEnabled, False)
            settings.setAttribute(QWebEngineSettings.LocalStorageEnabled, True)
            self.page().newWindowRequested.connect(self._open_outside)
            self.setContextMenuPolicy(Qt.NoContextMenu)
            self.page().setBackgroundColor(QColor("#000000"))

        def load_video(self, embed: str) -> None:
            self.setHtml(player_page(embed), QUrl(PLAYER_BASE_URL))

        def _open_outside(self, request: Any) -> None:
            # Links inside the player (the title, "Watch on YouTube") open in the browser.
            from PySide6.QtGui import QDesktopServices

            QDesktopServices.openUrl(request.requestedUrl())

    return PlayerView(parent)
