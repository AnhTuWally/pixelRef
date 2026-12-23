"""The Qt side of the image plugin."""

from __future__ import annotations

import base64
import hashlib
import logging
import os
import re
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Any

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QPointF, QSize, Qt, QUrl
from PySide6.QtGui import QColor, QColorSpace, QImage, QImageIOHandler, QImageReader, QMovie, QPainter, QPen, QPixmap
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest
from PySide6.QtWidgets import QFileDialog

from pixelref.plugin_api import perf
from pixelref.plugin_api.contracts import FileImporter, IngestHandler, InspectorSection, PaletteButton, SelectionInfo
from pixelref.plugin_api.ui import widgets as w
from pixelref.plugin_api.web import web_urls

from . import MIME_EXTENSIONS
from .iccread import SRGB as ICC_SRGB, read_icc
from .items import PixmapItem, prune_frame_cache
from .source import ImageHandle, level_for, open_handle


def decode_image(data: bytes) -> QImage:
    """Decode image bytes, honouring EXIF orientation like files on disk."""
    buffer = QBuffer()
    buffer.setData(QByteArray(data))
    buffer.open(QIODevice.ReadOnly)
    reader = QImageReader(buffer)
    reader.setAutoTransform(True)
    with perf.span("image.decode"):
        return reader.read()


def png_bytes(image: QImage) -> bytes:
    buffer = QBuffer()
    buffer.open(QIODevice.WriteOnly)
    image.save(buffer, "PNG")
    return bytes(buffer.data())


# Formats pixelRef recognises but only a plugin decodes: (label, what to do), by MIME type.
UNREADABLE_HINTS = {"image/x-exr": ("OpenEXR", "Switch on EXR Support in Window → Plugins…")}
UNREADABLE_EXTS = {".exr": "image/x-exr"}
FRAME_HANDLES = 512  # sequence frames whose handles (and decoded levels) are kept


class PlaceholderReader:
    """Draws a "can't show this yet" card, quacking like the QImageReader an ImageHandle uses."""

    def __init__(self, size: QSize, text: str) -> None:
        self._size = QSize(size)
        self._scaled = QSize(size)
        self._text = text

    def canRead(self) -> bool:  # noqa: N802
        return True

    def size(self) -> QSize:
        return QSize(self._size)

    def transformation(self) -> Any:
        return QImageIOHandler.Transformation.TransformationNone

    def supportsOption(self, option: Any) -> bool:  # noqa: N802
        return option == QImageIOHandler.ImageOption.ScaledSize

    def setAutoTransform(self, _on: bool) -> None:  # noqa: N802
        pass

    def setQuality(self, _quality: int) -> None:  # noqa: N802
        pass

    def setScaledSize(self, size: QSize) -> None:  # noqa: N802
        self._scaled = QSize(size)

    def read(self) -> QImage:
        image = QImage(self._scaled, QImage.Format_ARGB32_Premultiplied)
        image.fill(QColor("#1a1c21"))
        painter = QPainter(image)
        painter.setPen(QPen(QColor("#3d4452"), max(1, self._scaled.width() // 300)))
        painter.drawRect(image.rect().adjusted(0, 0, -1, -1))
        font = painter.font()
        font.setPixelSize(max(6, min(self._scaled.width() // 24, self._scaled.height() // 8)))
        painter.setFont(font)
        painter.setPen(QPen(QColor("#8a93a6")))
        painter.drawText(image.rect(), int(Qt.AlignCenter | Qt.TextWordWrap), self._text)
        painter.end()
        return image


FLOAT_FORMATS = {QImage.Format_RGBX16FPx4, QImage.Format_RGBA16FPx4, QImage.Format_RGBA16FPx4_Premultiplied,
                 QImage.Format_RGBX32FPx4, QImage.Format_RGBA32FPx4, QImage.Format_RGBA32FPx4_Premultiplied}
DEEP_FORMATS = FLOAT_FORMATS | {QImage.Format_RGBX64, QImage.Format_RGBA64, QImage.Format_RGBA64_Premultiplied,
                                QImage.Format_Grayscale16}


def profile_summary(profile: bytes | None) -> dict[str, Any] | None:
    """What colour management needs to know of an embedded ICC profile (``iccread.read_icc``):
    ``name``, ``primaries``, ``transfer`` and ``gamma`` (Qt's names), ``srgb`` (it is sRGB),
    ``valid`` (Qt can use it), ``digest`` and the profile bytes (``data``). None: no profile."""
    if profile is None:
        return None
    if profile == ICC_SRGB:
        return {"name": "sRGB", "primaries": "SRgb", "transfer": "SRgb", "gamma": 0.0, "srgb": True,
                "valid": True, "digest": "srgb", "data": b""}
    space = QColorSpace.fromIccProfile(QByteArray(profile))
    valid = space.isValid()
    primaries = space.primaries().name if valid else ""
    transfer = space.transferFunction().name if valid else ""
    srgb = valid and primaries == "SRgb" and transfer == "SRgb"
    gamma = round(float(space.gamma()), 2) if valid and transfer == "Gamma" else 0.0
    return {"name": (space.description() if valid else "") or ("unknown profile" if not valid else "ICC profile"),
            "primaries": primaries, "transfer": transfer, "gamma": gamma,
            "srgb": srgb, "valid": valid, "digest": hashlib.sha1(profile).hexdigest()[:12], "data": profile}


class StoredPixels:
    """Recent decodes of colour-managed images as stored (before colour), least recently used
    first, within ``limit`` bytes: a view, look, grade or rule change puts them through the new
    colour again (``color.reapply``) instead of decoding the file again."""

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.entries: OrderedDict[tuple, QImage] = OrderedDict()
        self.bytes = 0
        self.reads = 0  # files actually decoded (tests)
        self._lock = threading.Lock()

    def get(self, key: tuple) -> QImage | None:
        with self._lock:
            image = self.entries.get(key)
            if image is not None:
                self.entries.move_to_end(key)
            return image

    def put(self, key: tuple, image: QImage) -> None:
        size = image.sizeInBytes()
        if size > self.limit // 2:
            return  # one huge image would push everything else out
        with self._lock:
            old = self.entries.pop(key, None)
            if old is not None:
                self.bytes -= old.sizeInBytes()
            self.entries[key] = image
            self.bytes += size
            while self.bytes > self.limit and len(self.entries) > 1:
                _key, dropped = self.entries.popitem(last=False)
                self.bytes -= dropped.sizeInBytes()

    def clear(self) -> None:
        with self._lock:
            self.entries.clear()
            self.bytes = 0


STORED = StoredPixels(int(os.environ.get("PIXELREF_STORED_MEMORY_MB", "384") or 384) * 1024 * 1024)


def stored_key(key: tuple) -> tuple | None:
    """What identifies an image's stored pixels: its source (a file with its modification time and
    size, so an edited file decodes again), None when that can't be told."""
    if key[0] == "asset":
        return ("asset", key[1])
    try:
        stat = os.stat(key[0])
    except (OSError, TypeError, ValueError):
        return None
    return (key[0], stat.st_mtime_ns, stat.st_size)


class ColorReader:
    """A ``QImageReader`` whose ``read()`` puts the picture through colour management
    (an ``image.color`` contribution). Everything else is the reader's. With ``source`` (see
    :func:`stored_key`) the decode as stored is kept in :data:`STORED`, so the next colour change
    re-applies instead of decoding again."""

    def __init__(self, reader: Any, apply: Any, state: Any, source: tuple | None = None) -> None:
        self._reader = reader
        self._apply = apply
        self._state = state
        self._source = source

    def __getattr__(self, name: str) -> Any:
        return getattr(self._reader, name)

    def read(self) -> QImage:
        key = None
        if self._source is not None:
            scaled = self._reader.scaledSize()
            key = self._source + (scaled.width(), scaled.height(), bool(self._reader.autoTransform()))
        image = STORED.get(key) if key is not None else None
        span = "color.reapply"
        if image is None:
            span = "image.color"
            image = self._reader.read()
            if image.isNull():
                return image
            STORED.reads += 1
            if key is not None:
                STORED.put(key, image)
        with perf.span(span):
            try:
                return self._apply(image, self._state)
            except Exception:  # noqa: BLE001  (shown as decoded rather than not at all)
                logging.getLogger(__name__).exception("image colour failed")
                return image


class PixmapCache:
    """Image pixels by source (embedded asset or linked file): an ``ImageHandle`` for
    still images (decoded in the background at the size they're drawn, see .source),
    whole pixmaps for animations and for files only Qt's full decode can read."""

    def __init__(self, session: Any) -> None:
        self.session = session
        self.pixmaps: dict[tuple[str, Any], QPixmap] = {}
        self.handles: dict[tuple[str, Any], ImageHandle | None] = {}  # None: use load()
        self.frame_handles: OrderedDict[tuple, ImageHandle | None] = OrderedDict()  # see shared_handle
        self.infos: dict[tuple, dict[str, Any]] = {}  # header facts by source key (see color_info)
        # What placeholder cards say, by MIME type (a plugin may change it: forget_placeholders() after).
        self.hints: dict[str, tuple[str, str]] = dict(UNREADABLE_HINTS)
        # (name, attrs) -> the attrs the image's pixels are made from: the colour plugin fills in the
        # look it inherits from a backdrop around it. None: the node's own attrs.
        self.look_resolver: Any = None

    def color_attrs(self, name: str, attrs: dict[str, Any]) -> dict[str, Any]:
        """The attrs to decode node ``name`` with (its own, plus an inherited look; see ``look_resolver``).
        Pass these, not ``node.attrs``, to :meth:`handle` and :meth:`load` for what the board shows."""
        resolver = self.look_resolver
        if resolver is None:
            return attrs
        try:
            return resolver(name, attrs)
        except Exception:  # noqa: BLE001  (shown without the inherited look rather than not at all)
            logging.getLogger(__name__).exception("image look failed")
            return attrs

    def source_key(self, attrs: dict[str, Any]) -> tuple[str, Any] | None:
        asset_id = str(attrs.get("asset", "") or "")
        if asset_id:
            return ("asset", asset_id)
        path_value = str(attrs.get("path", "") or "")
        if not path_value:
            return None
        path = self.session.resolve_path(path_value)
        try:
            return (str(path.resolve()), path.stat().st_mtime_ns)
        except OSError:
            return None

    def decoders(self) -> list[Any]:
        return list(self.session.extensions.contributions("image.decoders"))

    def decoder_for(self, attrs: dict[str, Any]) -> Any:
        """The ``image.decoders`` contribution that reads this image, or None (Qt reads it)."""
        decoders = self.decoders()
        if not decoders:
            return None
        asset_id = str(attrs.get("asset", "") or "")
        if asset_id:
            asset = self.session.scene.get_asset(asset_id)
            mime = asset.mime if asset is not None else ""
            return next((d for d in decoders if mime in d.mimes), None)
        suffix = Path(str(attrs.get("path", "") or "")).suffix.lower()
        return next((d for d in decoders if suffix in d.exts), None) if suffix else None

    def kind(self, attrs: dict[str, Any]) -> str:
        """The image's MIME type when pixelRef needs a plugin to read it ("image/x-exr"), else ""."""
        asset_id = str(attrs.get("asset", "") or "")
        if asset_id:
            asset = self.session.scene.get_asset(asset_id)
            mime = asset.mime if asset is not None else ""
        else:
            mime = UNREADABLE_EXTS.get(Path(str(attrs.get("path", "") or "")).suffix.lower(), "")
        return mime if mime in self.hints else ""

    def color(self) -> Any:
        """The ``image.color`` contribution (colour management of the images Qt reads), or None."""
        return next(iter(self.session.extensions.contributions("image.color")), None)

    def color_info(self, attrs: dict[str, Any], key: tuple | None = None) -> dict[str, Any]:
        """Header facts of an image Qt reads (``ImageColor.key``'s ``info``), read without
        decoding and kept by source: ``ext``, ``mime``, ``float``, ``deep`` and ``icc`` (its
        embedded colour profile, see ``profile_summary``, or None)."""
        key = key if key is not None else self.source_key(attrs)
        if key is None:
            return {"ext": "", "mime": "", "float": False, "deep": False, "icc": None}
        key = tuple(key[:2])
        info = self.infos.get(key)
        if info is not None:
            return info
        if key[0] == "asset":
            asset = self.session.scene.get_asset(key[1])
            mime = asset.mime if asset is not None else ""
            ext = MIME_EXTENSIONS.get(mime, "")
            buffer = QBuffer()
            buffer.setData(QByteArray(asset.data if asset is not None else b""))
            buffer.open(QIODevice.ReadOnly)
            fmt = QImageReader(buffer).imageFormat()
            profile = read_icc(asset.data) if asset is not None else None
        else:
            ext = Path(key[0]).suffix.lower()
            mime = next((m for m, e in MIME_EXTENSIONS.items() if e == ext), "")
            fmt = QImageReader(key[0]).imageFormat()
            profile = read_icc(key[0])
        info = {"ext": ext, "mime": mime, "float": fmt in FLOAT_FORMATS, "deep": fmt in DEEP_FORMATS,
                "icc": profile_summary(profile)}
        self.infos[key] = info
        return info

    def color_key(self, attrs: dict[str, Any], key: tuple | None = None, qt_reads: bool | None = None) -> tuple:
        """What colour management does to an image Qt reads (``()``: nothing)."""
        color = self.color()
        key = key if key is not None else self.source_key(attrs)
        if qt_reads is None:
            qt_reads = self.decoder_for(attrs) is None
        if color is None or key is None or not qt_reads or self.kind(attrs):
            return ()
        try:
            return tuple(color.key(attrs, self.color_info(attrs, key)))
        except Exception:  # noqa: BLE001  (a colour error shows the image as decoded)
            logging.getLogger(__name__).exception("image colour key failed")
            return ()

    def _key(self, attrs: dict[str, Any]) -> tuple[tuple | None, Any]:
        key = self.source_key(attrs)
        if key is None:
            return None, None
        decoder = self.decoder_for(attrs)
        if decoder is not None:
            key = key + tuple(decoder.view_key(attrs))  # each view (exposure, layer…) decodes separately
        else:
            color = self.color_key(attrs, key, qt_reads=True)
            if color:
                key = key + ("color",) + color  # each colour view decodes separately
        return key, decoder

    def handle(self, attrs: dict[str, Any]) -> ImageHandle | None:
        """The image's handle, or None for animations, missing and unreadable images (use load())."""
        key, decoder = self._key(attrs)
        if key is None:
            return None
        if key in self.handles:
            return self.handles[key]
        handle = self._open(key, attrs, decoder)
        if handle is not None and (decoder is not None or len(key) > 2):
            handle.stand_in = self._other_view(key, handle, self.handles)
        self.handles[key] = handle
        return handle

    @staticmethod
    def _other_view(key: tuple, handle: ImageHandle, handles: Any) -> ImageHandle | None:
        """A decoded handle of the same source with another view (exposure, layer…), if any,
        the most recently added first."""
        for other_key, other in reversed(list(handles.items())):
            if other is not None and other.levels and other_key[:2] == key[:2] and other.size == handle.size:
                return other
        return None

    def shared_handle(self, attrs: dict[str, Any]) -> ImageHandle | None:
        """A handle kept in a least-recently-used set of its own, not pruned with the board's
        images: sequence frames, which come and go as a sequence plays. Items rebuilt after
        an edit find the frames they had still decoded."""
        key, decoder = self._key(attrs)
        if key is None:
            return None
        if key in self.frame_handles:
            self.frame_handles.move_to_end(key)
            return self.frame_handles[key]
        handle = self._open(key, attrs, decoder)
        if handle is not None and (decoder is not None or len(key) > 2):
            handle.stand_in = self._other_view(key, handle, self.frame_handles)
        self.frame_handles[key] = handle
        while len(self.frame_handles) > FRAME_HANDLES:
            _old_key, old = self.frame_handles.popitem(last=False)
            if old is not None:
                old.forget()
        return handle

    def _open(self, key: tuple, attrs: dict[str, Any], decoder: Any) -> ImageHandle | None:
        if decoder is not None:
            view = dict(attrs)  # the view as it is now; changing it makes another handle
            if key[0] == "asset":
                asset = self.session.scene.get_asset(key[1])
                if asset is None:
                    return None
                source: Any = asset.data
            else:
                source = key[0]
            try:
                extra = (decoder.snapshot(view),) if decoder.snapshot is not None else ()
                return open_handle(key, lambda: decoder.open_reader(source, view, *extra))
            except Exception:  # noqa: BLE001  (a broken file shows as missing)
                logging.getLogger(__name__).exception("image decoder %s failed", decoder.id)
                return None
        kind = self.kind(attrs)
        if kind:
            return self._placeholder_handle(key, attrs, kind)
        handle = self._open_qt(key)
        if handle is None or len(key) <= 2:
            return handle
        color = self.color()  # a colour view: each full read goes through it
        if color is None:
            return handle
        try:
            state = color.snapshot(dict(attrs), self.color_info(attrs, key))
        except Exception:  # noqa: BLE001
            logging.getLogger(__name__).exception("image colour snapshot failed")
            return handle
        plain = handle.open_reader
        source = stored_key(key)
        handle.open_reader = lambda: ColorReader(plain(), color.apply, state, source)
        return handle

    def _open_qt(self, key: tuple) -> ImageHandle | None:
        """A handle for an image Qt reads, as decoded (no colour management)."""
        if key[0] == "asset":
            asset = self.session.scene.get_asset(key[1])
            if asset is None or asset.mime in self.ANIMATED:
                return None

            def open_reader(data: bytes = asset.data) -> QImageReader:
                # A copy only while it decodes: a lasting QByteArray would double the board's memory.
                source = QBuffer()
                source.setData(QByteArray(data))
                source.open(QIODevice.ReadOnly)
                reader = QImageReader(source)
                reader._source = source  # keep the buffer alive while reading
                return reader

            return open_handle(key, open_reader)
        if Path(key[0]).suffix.lower() not in (".gif", ".webp"):
            return open_handle(key, lambda path=key[0]: QImageReader(path))
        return None

    def _placeholder_handle(self, key: tuple, attrs: dict[str, Any], kind: str) -> ImageHandle | None:
        """A card at the image's real size (from its header) saying which plugin shows it."""
        from pixelref.core.imagesize import file_image_size, image_size

        if key[0] == "asset":
            asset = self.session.scene.get_asset(key[1])
            size = image_size(asset.data) if asset is not None else None
            name = asset.name if asset is not None else ""
        else:
            size = file_image_size(key[0])
            name = Path(key[0]).name
        if not size or size[0] <= 0 or size[1] <= 0:
            return None
        label, hint = self.hints[kind]
        stored = QSize(int(size[0]), int(size[1]))
        text = f"{label}\n{name}\n{hint}" if name else f"{label}\n{hint}"
        handle = open_handle(("placeholder",) + key, lambda: PlaceholderReader(stored, text))
        if handle is not None:
            handle.placeholder = True
        return handle

    def size(self, attrs: dict[str, Any]) -> tuple[int, int] | None:
        """The image's size from its header (decoding it only when its format can't tell)."""
        handle = self.handle(attrs)
        if handle is not None:
            return handle.size.width(), handle.size.height()
        pixmap, key = self.load(attrs)
        return (pixmap.width(), pixmap.height()) if key is not None else None

    def thumbnail(self, attrs: dict[str, Any], side: int) -> QPixmap:
        """The image decoded at about ``side`` pixels (at least), at once."""
        handle = self.handle(attrs)
        if handle is None:
            return self.load(attrs)[0]
        longest = max(handle.size.width(), handle.size.height())
        return handle.picture_now(level_for(side / max(1, longest), handle.max_level))

    def forget_placeholders(self) -> None:
        """Drop the "needs a plugin" cards, so they're drawn again (their text changed)."""
        for handles in (self.handles, self.frame_handles):
            for key in [k for k, h in handles.items() if h is not None and h.placeholder]:
                handles.pop(key).forget()

    def clear(self) -> None:
        """Forget every decoded image (another document was opened)."""
        for handle in self.handles.values():
            if handle is not None:
                handle.forget()
        self.handles.clear()
        for handle in self.frame_handles.values():
            if handle is not None:
                handle.forget()
        self.frame_handles.clear()
        self.pixmaps.clear()
        self.infos.clear()

    def load(self, attrs: dict[str, Any]) -> tuple[QPixmap, tuple[str, Any] | None]:
        """Pixmap for an image node at full size, decoded now: its embedded asset, or else its linked file."""
        handle = self.handle(attrs)
        if handle is not None:
            pixmap = handle.full()
            if not pixmap.isNull():
                return pixmap, handle.key
        asset_id = str(attrs.get("asset", "") or "")
        if not asset_id:
            return self._load_file(str(attrs.get("path", "") or ""))
        key = ("asset", asset_id)
        cached = self.pixmaps.get(key)
        if cached is not None:
            return cached, key
        asset = self.session.scene.get_asset(asset_id)
        image = decode_image(asset.data) if asset is not None else QImage()
        if image.isNull():
            return self.placeholder("embedded image"), None
        with perf.span("image.to_pixmap"):
            pixmap = QPixmap.fromImage(image)
        self.pixmaps[key] = pixmap
        return pixmap, key

    def _load_file(self, path_value: str) -> tuple[QPixmap, tuple[str, Any] | None]:
        if not path_value:
            return self.placeholder(""), None
        path = self.session.resolve_path(path_value)
        try:
            key = (str(path.resolve()), path.stat().st_mtime_ns)
        except OSError:
            return self.placeholder(path_value), None
        cached = self.pixmaps.get(key)
        if cached is not None:
            return cached, key
        reader = QImageReader(str(path))
        reader.setAutoTransform(True)  # honour EXIF orientation of photos
        with perf.span("image.decode"):
            image = reader.read()
        if image.isNull():
            return self.placeholder(path_value), None
        with perf.span("image.to_pixmap"):
            pixmap = QPixmap.fromImage(image)
        self.pixmaps[key] = pixmap
        return pixmap, key

    @staticmethod
    def placeholder(path_value: str) -> QPixmap:
        ph = QPixmap(300, 200)
        ph.fill(QColor("#1a1c21"))
        painter = QPainter(ph)
        painter.setPen(QPen(QColor("#3d4452"), 1))
        painter.drawRect(ph.rect().adjusted(1, 1, -2, -2))
        painter.setPen(QPen(QColor("#606878")))
        name = Path(path_value).name if path_value else "No file"
        painter.drawText(ph.rect(), Qt.AlignCenter, f"Missing\n{name}")
        painter.end()
        return ph

    ANIMATED = {"image/gif": b"gif", "image/webp": b"webp"}

    def attach_gif(self, item: PixmapItem, attrs: dict[str, Any]) -> None:
        """Animate GIFs and animated WebPs, whether embedded or linked."""
        asset = self.session.scene.get_asset(str(attrs.get("asset", "") or ""))
        if asset is not None:
            fmt = self.ANIMATED.get(asset.mime)
            if fmt is None:
                return
            buffer = QBuffer()
            buffer.setData(QByteArray(asset.data))
            buffer.open(QIODevice.ReadOnly)
            movie = QMovie(buffer, QByteArray(fmt))
            data = buffer.data()

            def open_reader(data: QByteArray = data, fmt: bytes = fmt) -> QImageReader:
                source = QBuffer()
                source.setData(data)
                source.open(QIODevice.ReadOnly)
                reader = QImageReader(source, QByteArray(fmt))
                reader._source = source  # keep the buffer alive while reading
                return reader
        else:
            path = self.session.resolve_path(str(attrs.get("path", "")))
            if path.suffix.lower() not in (".gif", ".webp") or not path.exists():
                return
            movie = QMovie(str(path))

            def open_reader(path: str = str(path)) -> QImageReader:
                return QImageReader(path)
        if movie.isValid() and movie.frameCount() != 1:
            if asset is not None:
                item._movie_buffer = buffer  # the movie reads from it lazily; keep it alive
            item.set_frame_source(open_reader)
            item.set_movie(movie)
            for hook in self.movie_hooks():
                try:
                    hook(item)
                except Exception:  # noqa: BLE001
                    logging.getLogger(__name__).exception("image.movie_hooks contribution failed")

    def movie_hooks(self) -> list[Any]:
        return list(self.session.extensions.contributions("image.movie_hooks"))

    def prune(self, used: set[Any]) -> None:
        for key in list(self.pixmaps):
            if key not in used:
                del self.pixmaps[key]
        for key in list(self.handles):
            if key not in used:
                handle = self.handles.pop(key)
                if handle is not None:
                    handle.forget()


class ImageSection(w.InspectorSection):
    def __init__(self, ui: Any, parent: Any) -> None:
        super().__init__("image", "Image", parent)
        self.ui = ui
        self._name: str | None = None

    def refresh(self, info: SelectionInfo) -> None:
        # Its rows come from other plugins (inspector.rows: crop, storage…);
        # grayscale and the other effects have their own section.
        self._name = info.names[0] if info.single else None


MIN_ALLOCATION_LIMIT_MB = 2048


def activate_image_ui(ui: Any) -> None:
    session = ui.session
    canvas = ui.canvas
    # Qt refuses to decode images over 256 MB (e.g. 8200 × 8200 RGBA) by default;
    # a reference board must show big scans and panoramas, not "Missing".
    limit = QImageReader.allocationLimit()
    if 0 < limit < MIN_ALLOCATION_LIMIT_MB:
        QImageReader.setAllocationLimit(MIN_ALLOCATION_LIMIT_MB)  # process-wide; other windows share it
    cache = PixmapCache(session)
    api = session.services.require("images")
    headless_sizer = api.sizer

    def pixmap_size(attrs: dict[str, Any]) -> tuple[int, int] | None:
        return cache.size(attrs)

    api.sizer = pixmap_size
    ui.track(lambda: setattr(api, "sizer", headless_sizer))
    ui.provide_service("image_cache", cache)
    ui.declare_extension_point("image.decoders",
                               "ImageDecoder: reads an image format Qt can't (EXR…), at the levels drawn")
    ui.declare_extension_point("image.color",
                               "ImageColor: colour-manages the images Qt reads (view, LUT, display)")
    ui.declare_extension_point("image.movie_hooks",
                               "callable(item): called when an animated image's item starts its movie")

    def final_render() -> bool:
        return canvas.rendering_final > 0

    def factory(_canvas: Any, node: dict[str, Any]) -> PixmapItem:
        attrs = cache.color_attrs(node["name"], node.get("attrs", {}))
        handle = cache.handle(attrs)
        if handle is not None:  # decoded when it's drawn, at the size it's drawn
            item = PixmapItem(node["name"], handle=handle)
            item.cache_key = handle.key
            item.final_render = final_render
            item.set_crop(attrs.get("crop"))
            return item
        pixmap, key = cache.load(attrs)
        item = PixmapItem(node["name"], pixmap)
        item.cache_key = key
        item.set_crop(attrs.get("crop"))
        cache.attach_gif(item, attrs)
        return item

    def describe(name: str, node: dict[str, Any]) -> list[str]:
        attrs = node.get("attrs", {})
        parts = []
        item = canvas.item(name)
        if isinstance(item, PixmapItem):
            rect = item.crop_rect()
            parts.append(f"{rect.width():.0f} × {rect.height():.0f} px")
        asset = session.scene.get_asset(str(attrs.get("asset", "") or ""))
        if asset is not None:
            kind = MIME_EXTENSIONS.get(asset.mime, "").lstrip(".").upper() or "image"
            parts.append(f"{kind} · embedded {w.format_size(asset.size)}")
        elif attrs.get("path"):
            kind = Path(str(attrs["path"])).suffix.lstrip(".").upper()
            parts.append(f"{kind} · linked file" if kind else "linked file")
        if cache.kind(attrs) and cache.decoder_for(attrs) is None:
            parts.append("needs a plugin to show")
        return parts

    def double_click(view: Any, item: Any) -> bool:
        bounds = canvas.scene_bounds([item])
        if not bounds.isNull():
            view.fit_rect(bounds)
        return True

    ui.node_ui("image", factory=factory, label="Image", icon="image", badge=("#c9a96e", "I"),
               describe=describe, double_click=double_click)

    def prune(_event: Any) -> None:
        used = {getattr(item, "cache_key", None) for item in canvas.items.values()}
        used.discard(None)
        cache.prune(used)
        prune_frame_cache(used)

    # After every refresh (not just full rebuilds), so deleted images free their pixmaps.
    ui.on_ui("canvas.refreshed", prune)

    # ---- Inspector -------------------------------------------------------------------------

    ui.contribute("inspector.sections", InspectorSection(
        key="image", title="Image", order=30,
        applies=lambda info: info.single and info.node["type"] == "image",
        build=lambda parent, _inspector: ImageSection(ui, parent),
    ))

    # ---- Ingest ------------------------------------------------------------------------------

    network = QNetworkAccessManager()
    ui.track(network.deleteLater)

    def local_paths(mime: Any) -> list[Path]:
        exts = api.supported_exts()
        paths: list[Path] = []
        for url in mime.urls() if mime.hasUrls() else []:
            if not url.isLocalFile():
                continue
            path = Path(url.toLocalFile())
            if path.is_dir():
                paths.extend(sorted(p for p in path.iterdir() if p.suffix.lower() in exts))
            elif path.suffix.lower() in exts:
                paths.append(path)
        return paths

    def describe_files(mime: Any) -> str | None:
        if not mime.hasUrls():
            return None
        local = [u.toLocalFile() for u in mime.urls() if u.isLocalFile()]
        exts = api.supported_exts()
        images = [f for f in local if Path(f).suffix.lower() in exts]
        folders = [f for f in local if "." not in f.replace("\\", "/").rsplit("/", 1)[-1]]
        if images:
            return f"Drop to add {len(images)} image{'s' if len(images) != 1 else ''}"
        if folders:
            return "Drop to add the images in this folder"
        if any(not u.isLocalFile() for u in mime.urls()):
            return "Drop to download and add the image"
        return None

    def ingest_files(_view: Any, pos: QPointF, mime: Any) -> Any:
        paths = local_paths(mime)
        if not paths:
            return None
        return len(api.create_row(paths, pos.x(), pos.y())), 0

    def ingest_raw(_view: Any, pos: QPointF, mime: Any) -> Any:
        for raw_format, ext in (("image/gif", ".gif"), ("image/webp", ".webp")):
            if mime.hasFormat(raw_format):
                raw = bytes(mime.data(raw_format))
                if raw:
                    api.create_from_bytes(raw, "Pasted", pos.x(), pos.y(), f"pasted{ext}")
                    return 1, 0
        return None

    def ingest_bitmap(_view: Any, pos: QPointF, mime: Any) -> Any:
        if not mime.hasImage():
            return None
        image_data = mime.imageData()
        if image_data is None:
            return None
        image = image_data if isinstance(image_data, QImage) else QPixmap(image_data).toImage()
        if image.isNull():
            return None
        api.create_from_bytes(png_bytes(image), "Pasted", pos.x(), pos.y(), "pasted.png")
        return 1, 0

    def html_sources(mime: Any) -> list[str]:
        html = mime.html() if mime.hasHtml() else ""
        return re.findall(r"""<img[^>]+src\s*=\s*["']([^"']+)["']""", html or "", flags=re.IGNORECASE)

    def decode_data_url(url: str) -> tuple[bytes, str] | None:
        match = re.match(r"data:image/([\w.+-]+);base64,(.*)", url, flags=re.DOTALL)
        if not match:
            return None
        ext = {"jpeg": ".jpg", "svg+xml": ".svg"}.get(match.group(1).lower(), f".{match.group(1).lower()}")
        try:
            return base64.b64decode(match.group(2)), ext
        except ValueError:
            return None

    def ingest_inline(_view: Any, pos: QPointF, mime: Any) -> Any:
        inline = [src for src in html_sources(mime) if src.startswith("data:image/")]
        added = 0
        for offset, src in enumerate(inline):
            data = decode_data_url(src)
            if data:
                api.create_from_bytes(data[0], "Web", pos.x() + offset * 30, pos.y() + offset * 30, f"web{data[1]}")
                added += 1
        return (added, 0) if added else None

    def remote_urls(mime: Any) -> list[QUrl]:
        urls = [QUrl(src) for src in html_sources(mime) if src.startswith("http")]
        return urls or web_urls(mime)

    def ingest_remote(_view: Any, pos: QPointF, mime: Any) -> Any:
        urls = remote_urls(mime)
        if not urls:
            return None
        text = mime.text().strip() if mime.hasText() else ""
        download(urls[:20], pos, fallback_text=text)
        return "handled"

    def download(urls: list[QUrl], pos: QPointF, fallback_text: str = "") -> None:
        for index, url in enumerate(urls):
            request = QNetworkRequest(url)
            request.setHeader(QNetworkRequest.KnownHeaders.UserAgentHeader, "Mozilla/5.0 (pixelRef)")
            request.setAttribute(QNetworkRequest.Attribute.RedirectPolicyAttribute,
                                 QNetworkRequest.RedirectPolicy.NoLessSafeRedirectPolicy)
            reply = network.get(request)
            position = pos + QPointF(index * 30.0, index * 30.0)
            reply.finished.connect(
                lambda r=reply, p=position, t=fallback_text if len(urls) == 1 else "": downloaded(r, p, t)
            )
        ui.status(f"Downloading {len(urls)} image(s)…")

    def fallback_note(text: str, pos: QPointF) -> None:
        notes = session.services.get("notes")
        if notes is not None:
            with session.undo.chunk("Paste text"):
                notes.create(text, pos.x(), pos.y(), wrap=True)
            session.notify_changed("paste")

    def downloaded(reply: QNetworkReply, pos: QPointF, fallback_text: str) -> None:
        reply.deleteLater()
        url = reply.url().toString()
        if reply.error() != QNetworkReply.NetworkError.NoError:
            ui.status(f"Download failed: {reply.errorString()}")
            if fallback_text:
                fallback_note(fallback_text, pos)
            return
        data = bytes(reply.readAll())
        image = QImage()
        if not image.loadFromData(data):
            if fallback_text:
                fallback_note(fallback_text, pos)
            else:
                ui.status(f"Not an image: {url}")
            return
        content_type = str(reply.header(QNetworkRequest.KnownHeaders.ContentTypeHeader) or "").lower()
        known = {"png": ".png", "jpeg": ".jpg", "jpg": ".jpg", "gif": ".gif", "webp": ".webp", "bmp": ".bmp"}
        ext = next((value for key, value in known.items() if key in content_type), None)
        if ext is None:
            suffix = Path(reply.url().path()).suffix.lower()
            ext = suffix if suffix in api.supported_exts() else None
        if ext is None:
            data, ext = png_bytes(image), ".png"  # unknown container (e.g. AVIF): re-encode
        url_name = Path(reply.url().path()).name
        stem = Path(url_name).stem or "Web"
        filename = url_name if Path(url_name).suffix else f"{stem}{ext}"
        with session.undo.chunk("Add web image"):
            name = api.create_from_bytes(data, stem, pos.x(), pos.y(), filename)
        session.notify_changed("download")
        if session.scene.has(name):
            ui.app.run_command("select", [name])
        ui.status(f"Downloaded {Path(reply.url().path()).name or url}")

    for handler in (
        IngestHandler("image.files", 10, lambda m: bool(m.hasUrls()), describe_files, ingest_files),
        IngestHandler("image.raw", 20, lambda m: m.hasFormat("image/gif") or m.hasFormat("image/webp"),
                      lambda m: "Drop to add the image", ingest_raw),
        IngestHandler("image.bitmap", 30, lambda m: m.hasImage(), lambda m: "Drop to add the image", ingest_bitmap),
        IngestHandler("image.inline", 40, lambda m: m.hasHtml(), lambda m: "Drop to add the image", ingest_inline),
        IngestHandler("image.remote", 50, lambda m: True, lambda m: None, ingest_remote),
    ):
        ui.contribute("ingest.handlers", handler, order=handler.order)
    ui.contribute("file.importers", FileImporter("image", api.supported_exts))

    # ---- Clipboard export --------------------------------------------------------------------

    def export_to_clipboard(names: list[str], mime: Any) -> None:
        images = [canvas.item(n) for n in names
                  if isinstance(canvas.item(n), PixmapItem) and canvas.item(n).node_type == "image"]
        if len(images) == 1:
            item = images[0]
            rect = item.crop_rect().toRect()
            cpath = item.crop_path()
            if cpath is not None and not rect.isEmpty():
                cutout = QImage(rect.size(), QImage.Format_ARGB32_Premultiplied)
                cutout.fill(Qt.transparent)
                p = QPainter(cutout)
                p.setRenderHint(QPainter.Antialiasing, True)
                p.translate(-rect.x(), -rect.y())
                p.setClipPath(cpath)
                p.drawPixmap(0, 0, item.pixmap())
                p.end()
                mime.setImageData(cutout)
            else:
                mime.setImageData(item.pixmap().copy(rect).toImage())
        linked = [session.resolve_path(str(canvas.nodes[i.node_name]["attrs"].get("path", "")))
                  for i in images if not canvas.nodes[i.node_name]["attrs"].get("asset")]
        if linked:
            mime.setUrls([QUrl.fromLocalFile(str(path)) for path in linked])

    ui.contribute("clipboard.exporters", export_to_clipboard)

    # ---- Actions -----------------------------------------------------------------------------

    def insert_images_dialog() -> None:
        """Choose image files and add them in a row at the view centre."""
        patterns = " ".join(f"*{ext}" for ext in sorted(api.supported_exts()))
        paths, _ = QFileDialog.getOpenFileNames(ui.app.main_window(), "Insert Images", "", f"Images ({patterns})")
        if not paths:
            return
        view = ui.app.active_view()
        center = view.center() if view is not None else QPointF()
        names = ui.app.run_command("image.import_images", paths, [center.x(), center.y()])
        if names:
            ui.status(f"Added {len(names)} image(s)")

    ui.command("insert_dialog", insert_images_dialog, undoable=False)
    ui.action("image.insert", "image.insert_dialog", "Insert Images…", icon="image",
              keywords="add import picture photo file", category="File")
    ui.action("image.grayscale", "image.toggle_grayscale", "Toggle Grayscale",
              keywords="greyscale black white monochrome desaturate", category="Transform", icon="grayscale")
    ui.bind("Ctrl+I", "image.insert")
    ui.bind("Shift+G", "image.grayscale")

    def selection_has_image() -> bool:
        return any(canvas.nodes.get(n, {}).get("type") == "image" for n in session.selection.names)

    ui.menu("canvas", "image.insert", path="Add", group="add.core", order=0, when="selection.count == 0")
    ui.menu("canvas", "image.insert", path="File/Import", group="file.import", order=0)
    ui.menu("canvas", "image.grayscale", path="Image", group="image", order=20, when=selection_has_image)
    ui.place_submenu("canvas", "Image", "item", 0, icon="image")
    ui.contribute("palette.buttons", PaletteButton("image.insert", "Image", "image", order=10))
