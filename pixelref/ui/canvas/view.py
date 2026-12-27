"""Canvas views: one QGraphicsScene shown by any number of views.

A :class:`CanvasView` owns no interaction logic of its own. It converts Qt
events into pipeline events (see :mod:`.input`), draws the background and
the overlays plugins contribute, and manages its camera (pan / zoom /
rotation) and display settings. Every view of a session shares the same
scene, selection and document.
"""

from __future__ import annotations

import math
import os
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import (QAbstractAnimation, QCoreApplication, QEvent, QLineF, QMimeData, QPoint, QPointF, QRect, QRectF, QSize, Qt,
                            QTimer, QVariantAnimation, Signal)
from PySide6.QtGui import (
    QColor, QCursor, QGuiApplication, QImage, QPainter, QPainterPath, QPen, QPixmap, QPolygonF, QTransform,
)
from PySide6.QtWidgets import QGraphicsItem, QGraphicsScene, QGraphicsView, QWidget

from ...core import perf
from ..glass import BESIDE, REST_MS, SMALL, frosted, paint_sheet
from ..icons import logo_pixmap
from ..theme import ACCENT, TEXT_LIGHT
from ..widgets import color_from
from .display import BackgroundSpec, DisplaySettings
from .gpu import make_viewport
from .input import DEFAULT, HANDLED, KeyEvent, PointerEvent, WheelEvent
from .items import NodeItemMixin, rendering_for
from .paint import paint_banner
from .tiles import TileCache, tiles_mode

if TYPE_CHECKING:
    from ..app import App

PATTERNS = ("lines", "dots", "crosses", "checker", "none")

_FRAME_INTERVAL_MS: int | None = None


def frame_interval_ms() -> int:
    """Timer interval (ms) that paces one step per display frame.

    Derived from the primary screen's refresh rate (60 Hz -> 17 ms,
    120 Hz -> 8 ms) with an 8 ms floor for timer overhead. Falls back to
    16 ms when no screen is available (offscreen/headless). Cached: the
    refresh rate does not change mid-session.
    """
    global _FRAME_INTERVAL_MS
    if _FRAME_INTERVAL_MS is None:
        screen = QGuiApplication.primaryScreen()
        rate = screen.refreshRate() if screen is not None else 0.0
        _FRAME_INTERVAL_MS = max(8, round(1000.0 / rate)) if rate > 0 else 16
    return _FRAME_INTERVAL_MS


class CanvasScene(QGraphicsScene):
    """The one item scene of a session (shared by all canvas views).

    The canvas is endless for the user (every view scrolls over ``EXTENT``; see CanvasView), but the
    scene's own rect is kept close to the board. Qt's item index (a BSP tree) divides the *scene rect*
    into cells: over the whole extent one cell is bigger than most boards, so every hit test and every
    tile render looked at every item (6.6 ms per ``view.items(pos)`` and 7.2 ms per tile on 3000 items,
    against 0.02 and 0.33 ms with a fitted rect). Items outside the rect still work; they only index
    less well until the rect is fitted again (``fit_index``, after each canvas refresh).
    """

    EXTENT = 1_000_000.0
    INDEX_MIN = 4096.0  # half size of the index rect of an empty board
    INDEX_SLACK = 16.0  # the index rect is fitted again when it is this many times larger (in area) than needed

    # Scene areas whose pixels changed (what view tile caches drop). Like
    # ``changed``, except that removing items reports where they were: Qt
    # reports any removal as a change of the whole scene.
    # (``object``: the list goes to the listeners as it is. Declared as ``list`` it was converted to a
    # Qt list and back for every listener, milliseconds each with the thousands of rects of a big drag.)
    content_changed = Signal(object)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setSceneRect(-self.INDEX_MIN, -self.INDEX_MIN, 2 * self.INDEX_MIN, 2 * self.INDEX_MIN)
        self._removed: list[QRectF] = []
        self._muted = False
        self._fit_timer = QTimer(self)
        self._fit_timer.setSingleShot(True)
        self._fit_timer.setInterval(50)
        self._fit_timer.timeout.connect(self.fit_index)
        self.changed.connect(self._on_changed)

    @classmethod
    def extent_rect(cls) -> QRectF:
        """The area views can scroll over (the canvas is effectively infinite in every direction)."""
        return QRectF(-cls.EXTENT, -cls.EXTENT, 2 * cls.EXTENT, 2 * cls.EXTENT)

    def schedule_fit_index(self) -> None:
        """Items were added, removed or moved: fit the index rect to the board soon (once per burst)."""
        if not self._fit_timer.isActive():
            self._fit_timer.start()

    def fit_index(self) -> None:
        """Fit the scene rect (what Qt's item index divides) to the items, with room to move them."""
        self._fit_timer.stop()
        bounds = self.itemsBoundingRect()
        if bounds.isNull() or not bounds.isValid():
            wanted = QRectF(-self.INDEX_MIN, -self.INDEX_MIN, 2 * self.INDEX_MIN, 2 * self.INDEX_MIN)
        else:
            pad = max(self.INDEX_MIN / 2.0, 0.5 * max(bounds.width(), bounds.height()))
            wanted = bounds.adjusted(-pad, -pad, pad, pad).intersected(self.extent_rect())
        current = self.sceneRect()
        if (current.contains(bounds) and not bounds.isNull()
                and current.width() * current.height() <= self.INDEX_SLACK * wanted.width() * wanted.height()):
            return  # still a good fit: setting the rect makes Qt index every item again
        if wanted != current:
            self.setSceneRect(wanted)

    def remove_items(self, items: list[QGraphicsItem]) -> None:
        """Remove items, reporting only their areas as changed (not the whole scene)."""
        if not items:
            return
        # Flush pending moves/additions before removeItem() collapses scene updates into whole-scene.
        self.flush_changes()
        removed_any = False
        for item in items:
            if item.scene() is self:  # not when it went with its parent, removed just before
                rect = item.boundingRect() | item.childrenBoundingRect()
                self._removed.append(item.mapRectToScene(rect))
                self.removeItem(item)
                removed_any = True
        if removed_any:
            # Flush the removal's whole-scene update now so later edits in the same tick aren't swallowed.
            self.flush_changes()

    def flush_changes(self) -> None:
        """Report pending item changes now. Qt processes dirty items (and emits ``changed``)
        from queued calls, so a paint right after an edit would otherwise use stale tiles."""
        for _ in range(2):  # processing dirty items queues the emission of ``changed``
            QCoreApplication.sendPostedEvents(self, QEvent.MetaCall)

    @contextmanager
    def unchanged_pixels(self) -> Iterator[None]:
        """Item changes made inside repaint nothing: no ``content_changed`` for them.

        Qt marks an item for repaint whenever its selected state changes, but items here never draw
        their selection (the view paints outlines on top), so selecting a thousand items would drop
        and re-render every tile under them for nothing. Changes pending from before are reported first.
        """
        self.flush_changes()
        self._muted = True
        try:
            yield
            self.flush_changes()
        finally:
            self._muted = False

    def _on_changed(self, rects: list[QRectF]) -> None:
        if self._muted:
            return
        removed, self._removed = self._removed, []
        # Qt reports "everything changed" as the scene rect, which is only the index rect here.
        whole = self.sceneRect()
        if removed:
            rects = [r for r in rects if not r.contains(whole)] + removed
        elif any(r.contains(whole) for r in rects):
            rects = [self.extent_rect()]
        self.content_changed.emit(rects)


def pattern_color(spec: BackgroundSpec) -> QColor:
    """Pattern colour: custom, or a subtle contrast to the background."""
    if spec.pattern_color is not None:
        return QColor(*spec.pattern_color)
    bg = QColor(*spec.color)
    # Dots and crosses are small marks, so they need a little more contrast than lines.
    strong = spec.pattern in ("dots", "crosses")
    if bg.lightnessF() < 0.5:
        amount = 0.12 if strong else 0.06
        mix = lambda c: round(c + (255 - c) * amount)  # noqa: E731  slightly lighter
    else:
        amount = 0.78 if strong else 0.9
        mix = lambda c: round(c * amount)  # noqa: E731  slightly darker
    return QColor(mix(bg.red()), mix(bg.green()), mix(bg.blue()))


def grid_step(spec: BackgroundSpec, zoom: float) -> float:
    """Scene distance between the pattern's grid lines at *zoom*: the grid size, made coarser
    (×4, or ×2 for the checkerboard) until the lines are at least ~16px (8px) apart on screen.
    Snapping uses this too, so items land on the lines you see."""
    checker = spec.pattern == "checker"
    zoom = zoom or 1.0
    step = float(max(4, spec.grid_size))
    while step * zoom < (8.0 if checker else 16.0):
        step *= 2.0 if checker else 4.0
    return step


def draw_background(painter: QPainter, rect: QRectF, spec: BackgroundSpec) -> None:
    painter.fillRect(rect, QColor(*spec.color))
    pattern = spec.pattern if spec.pattern in PATTERNS else "lines"
    if pattern == "none":
        return
    transform = painter.worldTransform()
    zoom = math.hypot(transform.m11(), transform.m12()) or 1.0
    step = grid_step(spec, zoom)
    color = pattern_color(spec)
    left = math.floor(rect.left() / step) * step
    top = math.floor(rect.top() / step) * step
    xs = [left + i * step for i in range(int((rect.right() - left) / step) + 2)]
    ys = [top + j * step for j in range(int((rect.bottom() - top) / step) + 2)]
    if pattern == "checker":
        painter.save()
        painter.setPen(Qt.NoPen)
        painter.setBrush(color)
        painter.drawRects([QRectF(x, y, step, step) for x in xs for y in ys
                           if (round(x / step) + round(y / step)) % 2])
        painter.restore()
        return
    if pattern == "lines":
        pen = QPen(color)
        pen.setCosmetic(True)
        painter.setPen(pen)
        for x in xs:
            painter.drawLine(QPointF(x, rect.top()), QPointF(x, rect.bottom()))
        for y in ys:
            painter.drawLine(QPointF(rect.left(), y), QPointF(rect.right(), y))
        return
    if pattern == "dots":
        pen = QPen(color, 2.5, Qt.SolidLine, Qt.RoundCap)
        pen.setCosmetic(True)
        painter.setPen(pen)
        painter.drawPoints(QPolygonF([QPointF(x, y) for x in xs for y in ys]))
        return
    pen = QPen(color, 1.0)  # crosses
    pen.setCosmetic(True)
    painter.setPen(pen)
    arm = 4.0 / zoom
    # One batched call: thousands of per-cross drawLine calls are slow on every zoom step.
    lines = []
    for x in xs:
        for y in ys:
            lines.append(QLineF(x - arm, y, x + arm, y))
            lines.append(QLineF(x, y - arm, x, y + arm))
    painter.drawLines(lines)


_SHORTCUT_OVERRIDE = QEvent.ShortcutOverride  # (enum lookups are slow per event)


class CanvasView(QGraphicsView):
    MIN_ZOOM = 0.01
    MAX_ZOOM = 64.0
    # Zooming out may go below MIN_ZOOM until the board fits in this share of the view, but
    # never below FLOOR_ZOOM, where a 2000 px view already shows the whole scene rect.
    ZOOM_OUT_FIT = 0.1
    FLOOR_ZOOM = 0.001

    camera_changed = Signal()

    def __init__(self, app: "App", name: str = "", parent: QWidget | None = None) -> None:
        super().__init__(app.canvas.scene, parent)
        # The view scrolls over the whole extent; the scene's own rect only serves Qt's item index.
        self.setSceneRect(CanvasScene.extent_rect())
        self.app = app
        self.view_name = name
        self.display = DisplaySettings()
        # Views with the same link group share one camera ("" = not linked); see App.linked_views.
        self.link_group = ""
        # A widget a plugin shows on the empty board instead of the painted welcome card.
        self.welcome_widget: QWidget | None = None
        # Per-view settings of plugins, keyed by plugin id (saved with the tile, e.g. the minimap's corner).
        self.plugin_state: dict[str, Any] = {}
        self._hide_overlay = False
        self._drop_hint: str | None = None
        self._rendering_gray = False
        self._gray_cache: QImage | None = None
        self._gray_cache_key: tuple[int, int, float, float, float, float, float, float] | None = None
        self._animation: QVariantAnimation | None = None
        self._toast: dict[str, Any] | None = None
        self._toast_timer = QTimer(self)
        self._toast_timer.setSingleShot(True)
        self._toast_timer.timeout.connect(self._clear_toast)
        self._notice: dict[str, Any] | None = None  # top-left, kept until answered (see show_notice)
        self._frost_timer = QTimer(self)
        self._frost_timer.setSingleShot(True)
        self._frost_timer.setInterval(REST_MS)
        self._frost_timer.timeout.connect(self._frost_messages)
        self.camera_changed.connect(self._message_moved)
        self._shortcuts: list[Any] = []
        self._camera_center = QPointF(0.0, 0.0)
        self._camera_zoom = 1.0
        self._camera_rotation = 0.0
        self._camera_flip_x = False
        self._camera_flip_y = False
        self._applying_camera = False
        # A view that hasn't been shown has no real size yet, so centring it is
        # meaningless: remember the camera and apply it once it is on screen.
        self._pending_camera: tuple[QPointF, float, float, bool, bool] | None = None
        self._current_marker: str | None = None
        self._glide_target: float | None = None
        self._glide_anchor = QPointF()
        self._glide_scene = QPointF()
        self._glide_clock = 0.0
        self._glide_timer = QTimer(self)
        # Pace the glide to the display's refresh rate: one step per frame, so
        # every step can produce a visible one (vsync paces the display, not the
        # work). The easing below is time-based, so the glide feel is unchanged.
        self._glide_timer.setInterval(frame_interval_ms())
        self._glide_timer.setTimerType(Qt.PreciseTimer)
        self._glide_timer.timeout.connect(self._glide_step)
        self._cameras_of: Any = None
        self._cameras: list[str] = []
        # Board extent for min_zoom(): measured lazily, dropped when geometry may have changed
        # (invalidate_content_bounds). A repaint-only scene change (decode delivery, GIF frame) only
        # marks it stale; stale bounds are re-measured at most once per BOUNDS_REMEASURE_S, as a safety
        # net for geometry changes that bypass the refresh hooks. Measuring walks every item (42 ms on
        # 5000) and min_zoom() runs once per wheel notch.
        self._content_bounds: QRectF | None = None
        self._bounds_serial = -1  # canvas.geometry_serial the bounds were measured at
        self._bounds_stale = False
        self._bounds_time = 0.0
        self._camera_batching = 0
        self._nav_stamp = 0.0  # monotonic time of the last camera movement / zoom change (see zooming())
        self._zoom_stamp = 0.0
        self._stamp_zoom = 0.0
        self._pan_pending: QPointF | None = None  # see pan_input

        viewport = make_viewport()
        if viewport is not None:  # GPU drawing (see .gpu)
            self.setViewport(viewport)
        self.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        self.setDragMode(QGraphicsView.NoDrag)
        self.setTransformationAnchor(QGraphicsView.AnchorUnderMouse)
        self.setResizeAnchor(QGraphicsView.AnchorViewCenter)
        self.setViewportUpdateMode(QGraphicsView.FullViewportUpdate)
        self.setCacheMode(QGraphicsView.CacheBackground)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setFrameShape(QGraphicsView.NoFrame)
        self.setAcceptDrops(True)
        self.setFocusPolicy(Qt.StrongFocus)
        self.viewport().setMouseTracking(True)
        self.viewport()._pixelref_view = self  # items look the view up when painting
        self.horizontalScrollBar().valueChanged.connect(self._camera_moved)
        self.verticalScrollBar().valueChanged.connect(self._camera_moved)
        self.tiles = TileCache(self)
        # The greyscale cache is keyed on the camera only: drop it when any item repaints.
        app.canvas.scene.content_changed.connect(self._on_scene_changed)

    def _on_scene_changed(self, rects: list[QRectF]) -> None:
        self._bounds_stale = True
        self._invalidate_gray_cache()
        if self.app.canvas.lift is not None:
            self.app.canvas.lift.touch()
        if not self.isVisible():
            # A view nobody sees (another workspace, a hidden tab) keeps no tiles up to date: finding
            # the tiles under thousands of changed rects, per hidden view, is wasted on every frame
            # of a drag. It renders what it shows when it is shown again.
            self.tiles.drop()
            return
        self.tiles.invalidate(rects)

    def _invalidate_gray_cache(self, *_args: Any) -> None:
        self._gray_cache = None
        self._gray_cache_key = None

    # Scenes with fewer items paint directly. Benchmarked (tests/bench_interactive.py): tiles cut
    # paint ~5 ms -> ~2 ms already at 3-20 items and pan 40+ ms -> ~18 ms at 150-200, whatever the
    # image size, so only near-empty scenes are not worth a tile cache.
    TILE_MIN_ITEMS = 10

    def uses_tiles(self) -> bool:
        """Paint from the tile cache (see .tiles): busy scenes, axis-aligned cameras."""
        mode = tiles_mode()
        if mode == "0" or self._hide_overlay:
            return False
        if mode != "1" and len(self.app.canvas.items) < self.TILE_MIN_ITEMS:
            return False
        return self.tiles.applicable()

    # ---- Coordinates -----------------------------------------------------------------

    def to_scene(self, pos: QPointF | QPoint) -> QPointF:
        inverse, _ok = self.viewportTransform().inverted()
        return inverse.map(QPointF(pos))

    def to_viewport(self, scene_point: QPointF) -> QPointF:
        return self.viewportTransform().map(scene_point)

    def to_scene_polygon(self, rect: QRectF) -> QPolygonF:
        inverse, _ok = self.viewportTransform().inverted()
        return inverse.map(QPolygonF(rect))

    def visible_scene_rect(self) -> QRectF:
        return self.to_scene_polygon(QRectF(self.viewport().rect())).boundingRect()

    def _pick_target(self, node: NodeItemMixin) -> NodeItemMixin:
        """A click on a child of a compound item (a stroke in a drawing) picks the compound."""
        target = node
        parent = node.parentItem()
        while parent is not None:
            if isinstance(parent, NodeItemMixin) and parent.captures_children and not getattr(parent, "editing", False):
                target = parent
            parent = parent.parentItem()
        return target

    def node_item_at(self, pos: QPoint) -> Any:
        """The content item a click at a viewport position picks: one a plugin puts first
        (``canvas.pickers``, e.g. a frame covered by an image), else the top-most visible one."""
        item = self.claimed_item_at(pos)
        return item if item is not None else self.top_item_at(pos)

    def claimed_item_at(self, pos: QPoint) -> Any:
        """The item a plugin puts first at a viewport position (``canvas.pickers``), or None."""
        for picker in self.app.session.extensions.contributions("canvas.pickers"):
            item = picker(self, pos)
            if item is not None:
                return item
        return None

    def top_item_at(self, pos: QPoint) -> Any:
        """Top-most visible content item under a viewport position (the one Qt gives a press to)."""
        for item in self.items(pos):
            node = item
            while node is not None and not isinstance(node, NodeItemMixin):
                node = node.parentItem()
            if (node is not None and node.is_content and node.isVisible() and not node.ghosted
                    and self.display.shows(node.node_name)):
                return self._pick_target(node)
        return None

    def content_items_in(self, viewport_rect: QRectF) -> set[Any]:
        """Selectable content items intersecting a viewport rectangle (rubber band)."""
        path = QPainterPath()
        path.addPolygon(self.to_scene_polygon(viewport_rect))
        hits = set()
        for item in self.scene().items(path, Qt.IntersectsItemShape):
            if (isinstance(item, NodeItemMixin) and item.is_content and item.flags() & QGraphicsItem.ItemIsSelectable
                    and item.isVisible() and self.display.shows(item.node_name)):
                hits.add(item)
        return hits

    # ---- Camera ------------------------------------------------------------------------------

    def zoom_level(self) -> float:
        t = self.transform()
        return math.hypot(t.m11(), t.m12())

    BOUNDS_REMEASURE_S = 3.0

    def invalidate_content_bounds(self) -> None:
        """The board's geometry may have changed (items added, removed, moved, resized): the next
        min_zoom() measures it again, and the tile cache plans its overview again."""
        self._content_bounds = None
        self.tiles.content_geometry_changed()

    def sync_geometry(self) -> None:
        """Notice items moved since the board was measured (``canvas.geometry_serial``). Checked where
        the bounds are used, instead of every view being told for every item of every drag step."""
        serial = self.app.canvas.geometry_serial
        if serial != self._bounds_serial:
            self._bounds_serial = serial
            self.invalidate_content_bounds()

    def min_zoom(self) -> float:
        """How far zooming out may go: MIN_ZOOM, or further until the board fits in
        ZOOM_OUT_FIT of the view (so a board spread wide can still be seen whole)."""
        self.sync_geometry()
        now = time.monotonic()
        if self._content_bounds is None or (self._bounds_stale and now - self._bounds_time > self.BOUNDS_REMEASURE_S):
            canvas = self.app.canvas
            self._content_bounds = canvas.scene_bounds(canvas.visible_content_items())
            self._bounds_stale = False
            self._bounds_time = now
        bounds = self._content_bounds
        if bounds.isNull() or bounds.width() <= 0.0 or bounds.height() <= 0.0:
            return self.MIN_ZOOM
        size = self.viewport().rect()
        fit = min(size.width() / bounds.width(), size.height() / bounds.height())
        return max(self.FLOOR_ZOOM, min(self.MIN_ZOOM, fit * self.ZOOM_OUT_FIT))

    def _clamp_zoom_out(self, target: float, current: float) -> float:
        """Clamp an interactive zoom; a camera already below the limit (the board shrank)
        stays where it is rather than jumping in."""
        return max(min(self.min_zoom(), current), min(self.MAX_ZOOM, target))

    def rotation(self) -> float:
        t = self.transform()
        return math.degrees(math.atan2(t.m12(), t.m11()))

    def center(self) -> QPointF:
        if self._pan_pending is not None:
            self.flush_pan()
        if self._pending_camera is not None:
            return QPointF(self._pending_camera[0])
        # QRectF centre (w/2, h/2), not QRect's ((w-1)/2): reading the camera back
        # after set_camera must give the same point, or bookmarks would drift.
        return self.to_scene(QRectF(self.viewport().rect()).center())

    @property
    def linked(self) -> set[str]:
        """Names of the other views sharing this view's camera."""
        return {v.view_name for v in self.app.linked_views(self)}

    def camera(self) -> dict[str, Any]:
        if self._pan_pending is not None:
            self.flush_pan()
        return {"center": [round(self._camera_center.x(), 3), round(self._camera_center.y(), 3)],
                "zoom": round(self._camera_zoom, 6), "rotation": round(self._camera_rotation, 4),
                "flip_x": self._camera_flip_x, "flip_y": self._camera_flip_y}

    def set_camera(self, center: Any = None, zoom: float | None = None, rotation: float | None = None,
                   animate: bool = False, flip_x: bool | None = None, flip_y: bool | None = None) -> None:
        if self._pan_pending is not None:
            self.flush_pan()
        target_center = QPointF(float(center[0]), float(center[1])) if center is not None else self._camera_center
        target_zoom = max(self.FLOOR_ZOOM, min(self.MAX_ZOOM, float(zoom))) if zoom is not None else self._camera_zoom
        target_rotation = float(rotation) if rotation is not None else self._camera_rotation
        target_flip_x = self._camera_flip_x if flip_x is None else bool(flip_x)
        target_flip_y = self._camera_flip_y if flip_y is None else bool(flip_y)
        if not self.isVisible():
            self._pending_camera = (QPointF(target_center), target_zoom, target_rotation, target_flip_x, target_flip_y)
            self._apply_camera(target_center, target_zoom, target_rotation, target_flip_x, target_flip_y)
            return
        self._pending_camera = None
        if animate:
            self._animate_camera(target_center, target_zoom, target_rotation, target_flip_x, target_flip_y)
            return
        self._stop_animation()
        self._apply_camera(target_center, target_zoom, target_rotation, target_flip_x, target_flip_y)

    def flip(self, horizontal: bool = True, vertical: bool = False) -> dict[str, Any]:
        if self._pan_pending is not None:
            self.flush_pan()
        self._camera_flip_x = self._camera_flip_x ^ bool(horizontal)
        self._camera_flip_y = self._camera_flip_y ^ bool(vertical)
        self._apply_camera(self._camera_center, self._camera_zoom, self._camera_rotation,
                           self._camera_flip_x, self._camera_flip_y)
        return self.camera()

    def _apply_pending_camera(self, clear: bool = True) -> None:
        pending = self._pending_camera
        if pending is None or not self.isVisible():
            return
        if clear:
            self._pending_camera = None
        self._apply_camera(*pending)

    def showEvent(self, event) -> None:  # noqa: ANN001, N802
        super().showEvent(event)
        if self._pending_camera is not None:
            self._apply_pending_camera(clear=False)
            QTimer.singleShot(0, self, self._apply_pending_camera)  # not once the view is gone

    def _apply_camera(self, center: QPointF, zoom: float, rotation: float,
                      flip_x: bool = False, flip_y: bool = False) -> None:
        if self._pan_pending is not None:
            self.flush_pan()
        self._camera_center = QPointF(center)
        self._camera_zoom = max(self.FLOOR_ZOOM, min(self.MAX_ZOOM, float(zoom)))
        self._camera_rotation = float(rotation)
        self._camera_flip_x = bool(flip_x)
        self._camera_flip_y = bool(flip_y)
        transform = QTransform()
        transform.rotate(self._camera_rotation)
        transform.scale(
            self._camera_zoom * (-1.0 if self._camera_flip_x else 1.0),
            self._camera_zoom * (-1.0 if self._camera_flip_y else 1.0),
        )
        self._applying_camera = True
        with self._camera_batch():
            self.setTransform(transform)
            self.centerOn(self._camera_center)
        self._applying_camera = False
        self._camera_moved()

    def _stop_animation(self) -> None:
        """A direct camera change wins over a running camera animation (its next step would undo it)."""
        if self._animation is not None:
            self._animation.stop()
        self._glide_timer.stop()
        self._glide_target = None

    def _animate_camera(self, center: QPointF, zoom: float, rotation: float,
                       flip_x: bool = False, flip_y: bool = False, duration: int = 280) -> None:
        start_center, start_zoom, start_rotation = self._camera_center, self._camera_zoom, self._camera_rotation
        if self._animation is not None:
            self._animation.stop()
            self._animation.deleteLater()  # parented to the view: would pile up one per camera jump
        animation = QVariantAnimation(self)
        animation.setStartValue(0.0)
        animation.setEndValue(1.0)
        animation.setDuration(duration)

        def step(value: float) -> None:
            t = float(value)
            ease = t * t * (3 - 2 * t)
            z = start_zoom * (zoom / start_zoom) ** ease if start_zoom > 0 else zoom
            c = start_center + (center - start_center) * ease
            r = start_rotation + (rotation - start_rotation) * ease
            self._apply_camera(c, z, r, flip_x, flip_y)

        animation.valueChanged.connect(step)
        animation.finished.connect(lambda: self._apply_camera(center, zoom, rotation, flip_x, flip_y))
        self._animation = animation
        animation.start()

    def zoom_by(self, factor: float, around_cursor: bool = True) -> None:
        if self._pan_pending is not None:
            self.flush_pan()
        current = self.zoom_level() or 1.0
        target = self._clamp_zoom_out(current * factor, current)
        if abs(target - current) < 1e-12:
            return
        self._stop_animation()
        if not around_cursor:
            self.setTransformationAnchor(QGraphicsView.AnchorViewCenter)
        with self._camera_batch():
            self.scale(target / current, target / current)
        self.setTransformationAnchor(QGraphicsView.AnchorUnderMouse)
        self._camera_moved(sync_state=True)

    # ---- Smooth (wheel) zoom ---------------------------------------------------------------
    #
    # A wheel notch moves a target zoom; the camera eases towards it a little
    # every frame, keeping the point under the cursor in place. Notches arriving
    # mid-glide add to the target, so spinning the wheel zooms in one flowing move.

    GLIDE_TIME = 0.05  # seconds: the time constant of the glide (≈ 150 ms to settle)

    def glide_zoom(self, factor: float, pos: QPointF | None = None) -> None:
        """Zoom by ``factor`` smoothly about ``pos`` (viewport coordinates; default: the centre)."""
        if self._pan_pending is not None:
            self.flush_pan()
        if self._animation is not None:
            self._animation.stop()
        start = self._glide_target if self._glide_target is not None else (self.zoom_level() or 1.0)
        self._glide_target = self._clamp_zoom_out(start * factor, start)
        self._glide_anchor = QPointF(pos) if pos is not None else QRectF(self.viewport().rect()).center()
        # The scene point to keep under the anchor, fixed for the glide: measuring it
        # again each step would let whole-pixel scrolling round it away.
        self._glide_scene = self.to_scene(self._glide_anchor)
        if not self._glide_timer.isActive():
            self._glide_clock = time.perf_counter()
            self._glide_timer.start()
            self._glide_step()

    def _glide_step(self) -> None:
        target = self._glide_target
        current = self.zoom_level() or 1.0
        if target is None:
            self._glide_timer.stop()
            return
        now = time.perf_counter()
        elapsed, self._glide_clock = now - self._glide_clock, now
        remaining = math.log(target / current)
        if abs(remaining) < 0.003:  # within 0.3%: land on the target
            step = remaining
        else:
            step = remaining * (1.0 - math.exp(-max(elapsed, 0.004) / self.GLIDE_TIME))
        anchor, scene_point = self._glide_anchor, self._glide_scene
        factor = math.exp(step)
        self.setTransformationAnchor(QGraphicsView.NoAnchor)
        with self._camera_batch():
            self.scale(factor, factor)
            self.setTransformationAnchor(QGraphicsView.AnchorUnderMouse)
            drift = self.to_viewport(scene_point) - anchor
            hbar, vbar = self.horizontalScrollBar(), self.verticalScrollBar()
            hbar.setValue(hbar.value() + round(drift.x()))
            vbar.setValue(vbar.value() + round(drift.y()))
        self._camera_moved(sync_state=True)
        if step == remaining:
            self._glide_timer.stop()
            self._glide_target = None

    def set_zoom(self, level: float) -> None:
        self.set_camera(zoom=level)

    def fit_rect(self, rect: QRectF, margin: float = 40.0) -> None:
        if self._pan_pending is not None:
            self.flush_pan()
        if rect.isNull() or rect.width() <= 0.0 or rect.height() <= 0.0:
            return
        self._stop_animation()
        # The stored rotation, not rotation(): a flipped transform reads back as
        # rotation + 180°, which would turn a mirror into an upside-down view.
        rotation = self._camera_rotation
        with self._camera_batch():
            self.fitInView(rect.adjusted(-margin, -margin, margin, margin), Qt.KeepAspectRatio)
        zoom = self.zoom_level()
        if abs(rotation) > 1e-6 or zoom > self.MAX_ZOOM or zoom < self.FLOOR_ZOOM:
            self._apply_camera(rect.center(), max(self.FLOOR_ZOOM, min(self.MAX_ZOOM, zoom)), rotation,
                               self._camera_flip_x, self._camera_flip_y)
        self._camera_moved(sync_state=True)

    def pan_by(self, delta: QPointF) -> None:
        if self._pan_pending is not None:
            self.flush_pan()
        self._stop_animation()
        hbar, vbar = self.horizontalScrollBar(), self.verticalScrollBar()
        with self._camera_batch():
            hbar.setValue(hbar.value() - round(delta.x()))
            vbar.setValue(vbar.value() - round(delta.y()))
        self._camera_moved(sync_state=True)

    PAN_COALESCE = os.environ.get("PIXELREF_PAN_COALESCE", "1").strip() != "0"

    def pan_input(self, delta: QPointF) -> None:
        """Pan by a pointer drag. Deltas arriving within one pass of the event loop are applied
        together by one ``pan_by``: each costs ~2.4 ms, so a mouse reporting faster than ~400 Hz
        would otherwise queue events faster than they can be handled. The camera is brought up to
        date before anything reads or sets it (``flush_pan``); scripts use ``pan_by``, which is
        immediate."""
        if not self.PAN_COALESCE:
            self.pan_by(delta)
            return
        if self._pan_pending is None:
            self._pan_pending = QPointF(delta)
            QTimer.singleShot(0, self, self.flush_pan)
        else:
            self._pan_pending += delta

    def flush_pan(self) -> None:
        """Apply the pan deltas collected by ``pan_input``."""
        delta, self._pan_pending = self._pan_pending, None
        if delta is not None:
            self.pan_by(delta)

    @contextmanager
    def _camera_batch(self) -> Iterator[None]:
        """Scrollbar changes inside do not report a camera change each: the caller reports one when
        it is done (a pan used to emit ``camera_changed`` three times, and every emission is
        followed by the bus event, the minimap and every linked view)."""
        self._camera_batching += 1
        try:
            yield
        finally:
            self._camera_batching -= 1

    ZOOM_QUIET_S = 0.08  # glide steps arrive every frame: this bridges the gaps between discrete zoom steps

    def zooming(self) -> bool:
        """The zoom is changing: a glide or camera animation runs, or the zoom changed a moment ago.
        The tile cache does not render new levels synchronously meanwhile (see tiles.TileCache.paint)."""
        animation = self._animation
        if self._glide_timer.isActive() or (animation is not None and animation.state() == QAbstractAnimation.Running):
            return True
        return time.monotonic() - self._zoom_stamp < self.ZOOM_QUIET_S

    def camera_idle(self, quiet: float = ZOOM_QUIET_S) -> bool:
        """The camera has not moved for ``quiet`` seconds and is not animating."""
        return not self.zooming() and time.monotonic() - self._nav_stamp >= quiet

    def _camera_moved(self, *_args: Any, sync_state: bool = False) -> None:
        if self._camera_batching and not sync_state:
            return
        if (sync_state or _args) and not self._applying_camera:
            # Keep stored values aligned with viewport interaction (scroll/pan/zoom).
            self._camera_center = self.center()
            self._camera_zoom = self.zoom_level()
        self._gray_cache = None
        self._gray_cache_key = None
        now = time.monotonic()
        self._nav_stamp = now
        if abs(self._camera_zoom - self._stamp_zoom) > 1e-9 * max(1.0, self._camera_zoom):
            self._stamp_zoom = self._camera_zoom
            self._zoom_stamp = now
        self.camera_changed.emit()

    def resizeEvent(self, event) -> None:  # noqa: ANN001
        super().resizeEvent(event)
        if self._pending_camera is not None:
            self._apply_pending_camera(clear=False)
        self._gray_cache = None
        self._gray_cache_key = None
        self._camera_moved()

    # ---- Background ---------------------------------------------------------------------------

    def background_spec(self) -> BackgroundSpec:
        spec = self.app.background_spec()
        if self.display.background is not None:
            spec = BackgroundSpec(color=tuple(self.display.background), pattern=spec.pattern,
                                  grid_size=spec.grid_size, pattern_color=spec.pattern_color)
        if not self.display.show_grid:
            spec = BackgroundSpec(color=spec.color, pattern="none", grid_size=spec.grid_size,
                                  pattern_color=spec.pattern_color)
        return spec

    def drawBackground(self, painter: QPainter, rect) -> None:  # noqa: ANN001
        draw_background(painter, QRectF(rect), self.background_spec())

    def refresh_background(self) -> None:
        self._invalidate_gray_cache()
        self.tiles.clear()
        self.resetCachedContent()
        self.viewport().update()

    # ---- Pointer --------------------------------------------------------------------------

    def _dispatch_pointer(self, kind: str, event: Any) -> None:
        e = PointerEvent(self, kind, event)
        with self.app.canvas.event_guard():
            result = self.app.input.pointer(e)
            if result == HANDLED:
                event.accept()
            elif result == DEFAULT or result is None:
                getattr(super(), {"press": "mousePressEvent", "move": "mouseMoveEvent", "hover": "mouseMoveEvent",
                                  "release": "mouseReleaseEvent", "double": "mouseDoubleClickEvent"}[e.kind])(event)
            if e.kind == "hover":
                cursor = e.cursor
                tool = self.app.tools.active
                if cursor is None:
                    cursor = tool.current_cursor() if tool is not None else Qt.ArrowCursor
                self.viewport().setCursor(cursor)
            elif kind == "release" and self.app.input.captured(self) is None:
                tool = self.app.tools.active
                self.viewport().setCursor(tool.current_cursor() if tool is not None else Qt.ArrowCursor)

    def mousePressEvent(self, event) -> None:  # noqa: ANN001
        if event.button() == Qt.LeftButton and self._press_toast(event.position()):
            event.accept()
            return
        if event.button() == Qt.LeftButton and event.modifiers() & Qt.AltModifier:
            pos = event.position()
            if pos.x() <= 16 or pos.x() >= self.width() - 16:
                self.flip(horizontal=True, vertical=False)
                event.accept()
                return
            if pos.y() <= 16 or pos.y() >= self.height() - 16:
                self.flip(horizontal=False, vertical=True)
                event.accept()
                return
        self.app.wm.focus_view_widget(self)
        self._dispatch_pointer("press", event)

    def mouseMoveEvent(self, event) -> None:  # noqa: ANN001
        self._dispatch_pointer("move", event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: ANN001
        self._dispatch_pointer("release", event)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: ANN001
        self._dispatch_pointer("double", event)

    def leaveEvent(self, event) -> None:  # noqa: ANN001
        super().leaveEvent(event)
        self.app.input.leave(self)

    # ---- Keyboard & wheel --------------------------------------------------------------------

    def event(self, event) -> bool:  # noqa: ANN001
        if event.type() == _SHORTCUT_OVERRIDE:
            tool = self.app.tools.active
            if tool is not None and tool.claims_key(event.key(), event.modifiers()):
                event.accept()  # the key comes to keyPressEvent (and the tool) instead
                return True
        return super().event(event)

    def keyPressEvent(self, event) -> None:  # noqa: ANN001
        with self.app.canvas.event_guard():
            result = self.app.input.key(KeyEvent(self, "press", event))
        if result == HANDLED:
            event.accept()
            return
        super().keyPressEvent(event)

    def keyReleaseEvent(self, event) -> None:  # noqa: ANN001
        result = self.app.input.key(KeyEvent(self, "release", event))
        if result == HANDLED:
            event.accept()
            return
        super().keyReleaseEvent(event)

    def focusOutEvent(self, event) -> None:  # noqa: ANN001
        self.app.input.leave(self)
        super().focusOutEvent(event)

    def wheelEvent(self, event) -> None:  # noqa: ANN001
        e = WheelEvent(self, event)
        if e.steps == 0.0:
            event.accept()
            return
        with self.app.canvas.event_guard():
            self.app.input.wheel(e)
        event.accept()

    # ---- Drag and drop ------------------------------------------------------------------------

    def _ingest(self) -> Any:
        return self.app.session.services.get("ingest")

    def describe_drop(self, mime_data: QMimeData) -> str:
        ingest = self._ingest()
        return ingest.describe(mime_data) if ingest is not None else ""

    def dragEnterEvent(self, event) -> None:  # noqa: ANN001
        ingest = self._ingest()
        if ingest is not None and ingest.accepts(event.mimeData()):
            self._drop_hint = ingest.describe(event.mimeData())
            self.viewport().update()
            event.acceptProposedAction()
            return
        event.ignore()

    def dragLeaveEvent(self, event) -> None:  # noqa: ANN001
        self._drop_hint = None
        self.viewport().update()
        super().dragLeaveEvent(event)

    def dragMoveEvent(self, event) -> None:  # noqa: ANN001
        ingest = self._ingest()
        if ingest is not None and ingest.accepts(event.mimeData()):
            event.acceptProposedAction()
            return
        event.ignore()

    def dropEvent(self, event) -> None:  # noqa: ANN001
        ingest = self._ingest()
        if ingest is None or not ingest.accepts(event.mimeData()):
            event.ignore()
            return
        scene_pos = self.to_scene(event.position())
        self._drop_hint = None
        self.viewport().update()
        event.acceptProposedAction()
        ingest.drop(self, scene_pos, event.mimeData())

    # ---- Painting ------------------------------------------------------------------------------

    def grab_clean(self, rect: QRect | None = None) -> QImage:
        """The rendered canvas without overlays (what the colour picker samples)."""
        image = self.render_frame(overlays=False)
        if rect is None:
            return image
        ratio = image.devicePixelRatio()
        part = image.copy(QRect(round(rect.x() * ratio), round(rect.y() * ratio),
                                max(1, round(rect.width() * ratio)), max(1, round(rect.height() * ratio))))
        part.setDevicePixelRatio(ratio)
        return part

    def render_frame(self, overlays: bool = True) -> QImage:
        """What the viewport shows, painted in software (grabs: an OpenGL viewport's own
        grab doesn't run the view's painting reliably)."""
        self.app.canvas.scene.flush_changes()
        size = self.viewport().size()
        ratio = self.devicePixelRatioF()
        image = QImage(max(1, round(size.width() * ratio)), max(1, round(size.height() * ratio)),
                       QImage.Format_ARGB32_Premultiplied)
        image.setDevicePixelRatio(ratio)
        image.fill(QColor(*self.background_spec().color))
        painter = QPainter(image)
        try:
            if self.display.grayscale:
                painter.drawImage(QPointF(0, 0), self._gray_image())
            else:
                self._paint_scene(painter)
            if overlays and not self._hide_overlay:
                painter.setRenderHint(QPainter.Antialiasing, True)
                self._paint_overlays(painter)
        finally:
            painter.end()
        return image

    def render_part(self, rect: QRect, scale: float) -> QImage:
        """The board at ``rect`` of the viewport, ``scale`` times its size, without overlays (the
        glass of what lies over it)."""
        image = QImage(max(1, round(rect.width() * scale)), max(1, round(rect.height() * scale)), QImage.Format_RGB32)
        image.fill(QColor(*self.background_spec().color))
        painter = QPainter(image)
        painter.scale(scale, scale)
        painter.translate(-rect.topLeft())
        self._paint_scene(painter, painter.worldTransform())
        painter.end()
        return image

    def _paint_scene(self, painter: QPainter, base: QTransform | None = None) -> None:
        """Background and items, in viewport coordinates: from tiles when they apply. ``base``: the
        transform ``painter`` has, if any."""
        if self.uses_tiles():
            self.app.canvas.scene.flush_changes()
            self.tiles.paint(painter, base)
            return
        size = self.viewport().size()
        painter.setRenderHints(self.renderHints(), True)
        self._rendering_gray = True  # render() must not re-enter the greyscale path
        try:
            with rendering_for(self):  # what this view shows (render() paints items with no widget)
                self.render(painter, QRectF(0, 0, size.width(), size.height()), self.viewport().rect())
        finally:
            self._rendering_gray = False

    def _scene_image(self, gray: bool = False) -> QImage:
        size = self.viewport().size()
        ratio = self.devicePixelRatioF()
        image = QImage(QSize(max(1, round(size.width() * ratio)), max(1, round(size.height() * ratio))),
                       QImage.Format_ARGB32_Premultiplied)
        image.setDevicePixelRatio(ratio)
        image.fill(Qt.transparent)
        painter = QPainter(image)
        try:
            self._paint_scene(painter)
        finally:
            painter.end()
        if gray:
            image = image.convertToFormat(QImage.Format_Grayscale8)
            image.setDevicePixelRatio(ratio)
        return image

    def paintEvent(self, event) -> None:  # noqa: ANN001
        with perf.span("view.paint"):
            self._paint_event(event)

    def _paint_event(self, event) -> None:  # noqa: ANN001
        if not self._rendering_gray:
            # Flush pending item updates so tiles, grayscale cache, and cached overlays stay current.
            self.app.canvas.scene.flush_changes()
        if self.display.grayscale and not self._rendering_gray:
            self._paint_grayscale()
            painter = QPainter(self.viewport())
        elif not self._rendering_gray and self.uses_tiles():
            painter = QPainter(self.viewport())
            self.tiles.paint(painter)
        else:
            super().paintEvent(event)
            painter = QPainter(self.viewport())
        if self.app.canvas.lift is not None and not self._rendering_gray:
            self.app.canvas.lift.paint(self, painter)
        if self._hide_overlay or self._rendering_gray:
            painter.end()
            return
        painter.setRenderHint(QPainter.Antialiasing, True)
        try:
            self._paint_overlays(painter)
        finally:
            painter.end()

    def _paint_grayscale(self) -> None:
        target = QPainter(self.viewport())
        try:
            target.drawImage(QPointF(0, 0), self._gray_image())
        finally:
            target.end()

    def _gray_image(self) -> QImage:
        """The scene in greyscale, cached until the camera moves or anything repaints."""
        self.app.canvas.scene.flush_changes()
        size = self.viewport().size()
        transform = self.viewportTransform()
        key = (max(1, size.width()), max(1, size.height()), self.devicePixelRatioF(), transform.m11(),
               transform.m12(), transform.m21(), transform.m22(), transform.m31(), transform.m32())
        if self._gray_cache is None or self._gray_cache_key != key:
            self._gray_cache = self._scene_image(gray=True)
            self._gray_cache_key = key
        return self._gray_cache

    def _paint_overlays(self, painter: QPainter) -> None:
        tool = self.app.tools.active
        if tool is not None and tool.exclusive_overlay:
            tool.paint_overlay(self, painter)
            return
        behind = getattr(self.welcome_widget, "paint_behind", None)
        if behind is not None and self.welcome_widget.isVisible():
            behind(painter)  # (messages come on top of it)
        if self._drop_hint:
            self._paint_drop_hint(painter)
        elif (tool is not None and tool.id == self.app.tools.default_id and self.app.canvas.scene_is_empty()
              and (self.welcome_widget is None or not self.welcome_widget.isVisible())):
            self._paint_welcome(painter)
        if self._toast is not None:
            self._paint_toast(painter, self._toast)
        if self._notice is not None:
            self._paint_toast(painter, self._notice, corner=True)
        if self.display.show_markers:
            self._paint_view_markers(painter)
        if self.display.show_overlays:
            if tool is not None:
                text = tool.banner(self)
                if text:
                    paint_banner(painter, self.viewport().width(), text)
            for _order, painter_fn in self.app.overlay_painters():
                painter_fn(self, painter)
        if tool is not None:
            tool.paint_overlay(self, painter)

    def _camera_names(self) -> list[str]:
        """Camera nodes (view markers), found again only when the canvas refreshed: walking
        every node on every frame cost more than drawing the markers on a big board."""
        nodes = self.app.canvas.nodes  # a new dict after each refresh
        if self._cameras_of is not nodes:
            self._cameras_of = nodes
            self._cameras = [name for name, node in nodes.items() if node.get("type") == "camera"]
        return self._cameras

    def _paint_view_markers(self, painter: QPainter) -> None:
        if not self.display.show_markers:
            return
        scene = self.app.session.scene
        # Every marker in the scene, in its colour, labelled "N  name" (N = its Ctrl+N key);
        # the view's current marker (what Update overwrites) is larger, ringed and bold.
        for index, name in enumerate(self._camera_names()):
            if not scene.has(name):
                continue
            node = scene.get_node(name)
            if node.name in self.display.hidden:
                continue
            if not bool(self.app.session.compute(node.name, "world_visibility")):
                continue
            center = node.attrs.get("translate") or node.attrs.get("center") or [0.0, 0.0]
            try:
                world = QPointF(float(center[0]), float(center[1]))
            except (TypeError, ValueError, IndexError):
                continue
            pos = self.to_viewport(world)
            active = self._current_marker == node.name
            radius = 8.0 if active else 6.0
            locked = bool(node.attrs.get("locked", 0))
            color = color_from(node.attrs.get("color"), (96, 178, 255))
            fill = QColor(color)
            fill.setAlpha(230 if active else 170)
            painter.save()
            painter.setRenderHint(QPainter.Antialiasing, True)
            painter.setPen(QPen(color.darker(160), 1.5))
            painter.setBrush(fill)
            painter.drawEllipse(QRectF(pos.x() - radius, pos.y() - radius, radius * 2.0, radius * 2.0))
            if active:
                painter.setPen(QPen(QColor("#f3f6ff"), 2.0))
                painter.setBrush(Qt.NoBrush)
                painter.drawEllipse(QRectF(pos.x() - radius - 3.5, pos.y() - radius - 3.5,
                                          (radius + 3.5) * 2.0, (radius + 3.5) * 2.0))
            label = (f"{index + 1}  " if index < 9 else "") + node.name + (" (locked)" if locked else "")
            font = painter.font()
            font.setBold(active)
            painter.setFont(font)
            text_rect = QRectF(pos.x() + radius + 6.0, pos.y() - 10.0, 260.0, 20.0)
            painter.setPen(QColor(0, 0, 0, 160))
            painter.drawText(text_rect.translated(1.0, 1.0), Qt.AlignLeft | Qt.AlignVCenter, label)
            painter.setPen(QColor("#f3f6ff") if active else color.lighter(130))
            painter.drawText(text_rect, Qt.AlignLeft | Qt.AlignVCenter, label)
            painter.restore()

    def _paint_drop_hint(self, painter: QPainter) -> None:
        rect = QRectF(self.viewport().rect()).adjusted(10, 10, -10, -10)
        painter.save()
        painter.setPen(QPen(ACCENT, 2.0, Qt.DashLine))
        painter.setBrush(QColor(61, 142, 240, 28))
        painter.drawRoundedRect(rect, 12, 12)
        font = painter.font()
        font.setPointSizeF(font.pointSizeF() * 1.4)
        font.setBold(True)
        painter.setFont(font)
        painter.setPen(TEXT_LIGHT)
        painter.drawText(rect, Qt.AlignCenter, self._drop_hint or "")
        painter.restore()

    def _paint_welcome(self, painter: QPainter) -> None:
        """Centered hint on an empty board."""
        lines = self.app.welcome_lines()
        painter.save()
        metrics = painter.fontMetrics()
        width = max(metrics.horizontalAdvance(line) for line in lines) + 48
        height = 64 + 22 + len(lines) * (metrics.height() + 6) + 24
        rect = QRectF((self.viewport().width() - width) / 2.0, (self.viewport().height() - height) / 2.0, width, height)
        painter.setPen(QPen(QColor("#2e3240"), 1.0))
        painter.setBrush(QColor(20, 22, 27, 210))
        painter.drawRoundedRect(rect, 12, 12)
        logo = logo_pixmap(48, self.devicePixelRatioF())
        if not logo.isNull():
            painter.drawPixmap(QPointF(rect.center().x() - 24, rect.top() + 18), logo)
        title_font = painter.font()
        title_font.setBold(True)
        title_font.setPointSizeF(title_font.pointSizeF() * 1.25)
        painter.setFont(title_font)
        painter.setPen(QColor("#e6e9ef"))
        y = rect.top() + 18 + 56
        painter.drawText(QRectF(rect.left(), y, rect.width(), 24), Qt.AlignCenter, "Your board is empty")
        painter.setFont(self.font())
        y += 30
        for index, line in enumerate(lines):
            painter.setPen(QColor("#aeb4bf") if index == 0 else QColor("#6f7787"))
            painter.drawText(QRectF(rect.left(), y, rect.width(), metrics.height()), Qt.AlignCenter, line)
            y += metrics.height() + 6
        painter.restore()

    # ---- Toasts --------------------------------------------------------------------------------

    def show_toast(self, text: str, color: QColor | None = None, duration_ms: int = 2600,
                   actions: list[tuple[str, Any]] | None = None) -> None:
        """A message at the bottom of the view. ``actions`` ((label, callback) pairs)
        add buttons and a dismiss cross; ``duration_ms=0`` keeps it until one is clicked."""
        self._toast = {"text": text, "color": QColor(color) if color is not None else None,
                       "actions": list(actions or []), "hits": []}
        if duration_ms > 0:
            self._toast_timer.start(duration_ms)
        else:
            self._toast_timer.stop()
        self._frost(self._toast)
        self.viewport().update()

    def _clear_toast(self) -> None:
        self._toast = None
        self.viewport().update()

    def show_notice(self, text: str, actions: list[tuple[str, Any]], on_dismiss: Any = None) -> None:
        """A question in the top-left corner that waits for an answer without blocking: it stays
        until one of ``actions`` ((label, callback) pairs) or its dismiss cross (``on_dismiss``) is
        clicked, and ordinary toasts don't replace it."""
        self._notice = {"text": text, "color": None, "actions": list(actions), "hits": [],
                        "dismiss": on_dismiss}
        self._frost(self._notice, corner=True)
        self.viewport().update()

    def notice_text(self) -> str | None:
        return self._notice["text"] if self._notice is not None else None

    def clear_notice(self) -> None:
        if self._notice is not None:
            self._notice = None
            self.viewport().update()

    def _press_toast(self, pos: QPointF) -> bool:
        """Click on a toast's button (or its dismiss cross): run it. True when the click was used."""
        for toast, clear in ((self._notice, self.clear_notice), (self._toast, self._clear_toast)):
            if toast is None:
                continue
            for rect, callback in toast["hits"]:
                if rect.contains(pos):
                    clear()
                    if callback is None:
                        callback = toast.get("dismiss")
                    if callback is not None:
                        callback()
                    return True
        return False

    def _message_moved(self) -> None:
        if self._toast is not None or self._notice is not None:
            self._frost_timer.start()

    def _frost_messages(self) -> None:
        for message, corner in ((self._toast, False), (self._notice, True)):
            if message is not None:
                self._frost(message, corner)
        self.viewport().update()

    def _frost(self, toast: dict[str, Any], corner: bool = False) -> None:
        """Take the picture behind a message, for its glass."""
        if not self.isVisible():
            return
        rect = self._toast_layout(toast, self.viewport().fontMetrics(), corner)[0]
        area = rect.toAlignedRect().adjusted(-BESIDE, -BESIDE, BESIDE, BESIDE).intersected(self.viewport().rect())
        if not area.isEmpty():
            part = QPixmap.fromImage(self.render_part(area, 1 / SMALL))
            toast["glass"], toast["area"] = frosted(part, area.width(), area.height()), QRectF(area)

    def _toast_layout(self, toast: dict[str, Any], metrics: Any, corner: bool) -> tuple[QRectF, list[int], int]:
        """Where a message goes, the widths of its buttons and the room they take together."""
        has_swatch = toast["color"] is not None
        height = metrics.height() + 16
        actions = toast["actions"]
        button_widths = [metrics.horizontalAdvance(label) + 20 for label, _cb in actions]
        buttons_width = sum(w + 6 for w in button_widths) + (height - 6 if actions else 0)
        width = metrics.horizontalAdvance(toast["text"]) + 28 + (height if has_swatch else 0) + buttons_width
        if corner:
            from .fold import floating_widgets

            rect = QRectF(18, 18, width, height)
            for obstacle in sorted(floating_widgets(self), key=lambda r: r.top()):
                if rect.intersects(obstacle):
                    rect.moveTop(obstacle.bottom() + 4)  # below a minimap moved to this corner, say
        else:
            rect = QRectF((self.viewport().width() - width) / 2.0, self.viewport().height() - height - 18,
                          width, height)
        return rect, button_widths, buttons_width

    def _paint_toast(self, painter: QPainter, toast: dict[str, Any], corner: bool = False) -> None:
        rect, button_widths, buttons_width = self._toast_layout(toast, painter.fontMetrics(), corner)
        height, actions, has_swatch = rect.height(), toast["actions"], toast["color"] is not None
        painter.save()
        paint_sheet(painter, rect, toast.get("glass"), toast.get("area", QRectF()), 7.0)
        text_rect = rect.adjusted(14, 0, -14 - buttons_width, 0)
        if has_swatch:
            swatch = QRectF(rect.left() + 10, rect.top() + 6, height - 12, height - 12)
            painter.setPen(QPen(QColor("#ffffff"), 1))
            painter.setBrush(toast["color"])
            painter.drawRoundedRect(swatch, 3, 3)
            text_rect.setLeft(swatch.right() + 8)
        painter.setPen(TEXT_LIGHT)
        painter.drawText(text_rect, Qt.AlignVCenter | Qt.AlignLeft, toast["text"])
        hits: list[tuple[QRectF, Any]] = []
        x = rect.right() - buttons_width - 8
        for (label, callback), bw in zip(actions, button_widths):
            button = QRectF(x, rect.top() + 5, bw, height - 10)
            painter.setPen(QPen(ACCENT, 1.0))
            painter.setBrush(QColor(30, 42, 66, 190))
            painter.drawRoundedRect(button, 4, 4)
            painter.setPen(TEXT_LIGHT)
            painter.drawText(button, Qt.AlignCenter, label)
            hits.append((button, callback))
            x += bw + 6
        if actions:
            cross = QRectF(x, rect.top() + 5, height - 10, height - 10)
            painter.setPen(QColor("#8a93a3"))
            painter.drawText(cross, Qt.AlignCenter, "✕")
            hits.append((cross, None))
        toast["hits"] = hits
        painter.restore()


def cursor_pos_in(view: CanvasView) -> QPoint | None:
    pos = view.viewport().mapFromGlobal(QCursor.pos())
    return pos if view.viewport().rect().contains(pos) else None


