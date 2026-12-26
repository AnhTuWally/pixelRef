"""Live, humanized 1920x1080 pixelRef screen recorder synced to TTS beat durations."""

from __future__ import annotations

import json
import math
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from . import ASSETS_DIR, BOARDS_DIR, BUILD_DIR, IMAGES_DIR, ROOT
from .board_builder import ensure_all_sample_assets
from .exr_art import ensure_aov_pack
from .schema import ActionSpec, BeatSpec, EpisodeSpec, load_episode, load_manifest


def _ease_in_out(t: float) -> float:
    t = max(0.0, min(1.0, t))
    return t * t * (3.0 - 2.0 * t)


def _bezier_point(
    p0: tuple[float, float],
    p2: tuple[float, float],
    t: float,
    arc_ratio: float = 0.14,
) -> tuple[float, float]:
    """Quadratic Bezier curve with a subtle perpendicular organic arc."""
    e = _ease_in_out(t)
    dx = p2[0] - p0[0]
    dy = p2[1] - p0[1]
    dist = math.hypot(dx, dy)
    if dist < 2.0:
        return (p0[0] + dx * e, p0[1] + dy * e)
    # Gentle consistent arc perpendicular to direction of travel
    nx, ny = -dy / dist, dx / dist
    lift = min(70.0, dist * arc_ratio)
    cx = (p0[0] + p2[0]) * 0.5 + nx * lift
    cy = (p0[1] + p2[1]) * 0.5 + ny * lift
    inv = 1.0 - e
    return (
        inv * inv * p0[0] + 2.0 * inv * e * cx + e * e * p2[0],
        inv * inv * p0[1] + 2.0 * inv * e * cy + e * e * p2[1],
    )


def _qimage_to_bgra_bytes(image: Any, expected_w: int, expected_h: int) -> bytes:
    from PySide6.QtGui import QImage

    argb = image
    if argb.width() != expected_w or argb.height() != expected_h:
        argb = argb.scaled(expected_w, expected_h)
    if argb.format() != QImage.Format_ARGB32:
        argb = argb.convertToFormat(QImage.Format_ARGB32)
    stride = argb.bytesPerLine()
    row_bytes = expected_w * 4
    buf = bytes(argb.constBits())
    if stride == row_bytes:
        return buf[: row_bytes * expected_h]
    out = bytearray(row_bytes * expected_h)
    for y in range(expected_h):
        src_off = y * stride
        dst_off = y * row_bytes
        out[dst_off : dst_off + row_bytes] = buf[src_off : src_off + row_bytes]
    return bytes(out)


class TutorialRecorder:
    """Drives the real pixelRef Qt window and captures live 1920x1080 frames to FFmpeg."""

    def __init__(
        self,
        *,
        mode: str = "offscreen",
        width: int = 1920,
        height: int = 1080,
        fps: int = 30,
        draft: bool = False,
    ) -> None:
        if mode == "offscreen":
            os.environ["QT_QPA_PLATFORM"] = "offscreen"
        else:
            os.environ.pop("QT_QPA_PLATFORM", None)
        os.environ["PIXELREF_TILES"] = "0"
        if sys.platform == "win32":
            os.environ.setdefault("QT_QPA_FONTDIR", os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts"))

        tests_dir = str(ROOT / "tests")
        if tests_dir not in sys.path:
            sys.path.insert(0, tests_dir)
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))

        from PySide6.QtCore import QSettings
        from PySide6.QtWidgets import QGraphicsView
        from harness import APP, Harness

        # The test harness turns the magnet off so unrelated test drags move freely; a recording shows the
        # app as an artist first meets it, magnet on.
        QSettings().setValue("plugins/magnet/enabled", True)

        self.APP = APP
        self.h = Harness()
        self.width = width
        self.height = height
        self.fps = fps
        self.draft = draft
        self.preset = "ultrafast" if draft else "medium"
        self.crf = 24 if draft else 18
        self.h.window.resize(width, height)
        self.h.app.set_status("")
        view = self.view()
        if view is not None:
            view.setCacheMode(QGraphicsView.CacheNone)
        self.settle(0.5)

        self.cursor_pos: tuple[float, float] = (width * 0.52, height * 0.52)
        self.theme: dict[str, str] = {}
        self.last_action_log: list[dict[str, Any]] = []

    def close(self) -> None:
        self.h.close()

    def settle(self, seconds: float = 0.25) -> None:
        end = time.time() + seconds
        while time.time() < end:
            self.APP.processEvents()
            time.sleep(0.005)

    def run(self, command: str, *args: Any, **kwargs: Any) -> Any:
        if not args and not kwargs and command in self.h.app.actions.specs:
            return self.h.app.trigger(command)
        return self.h.app.run_command(command, *args, **kwargs)

    def view(self) -> Any:
        return self.h.app.active_view()

    def _dispatch_hover(self, win_x: float, win_y: float) -> None:
        """Send a real Qt MouseMove event to whichever widget sits under the virtual cursor."""
        from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
        from PySide6.QtGui import QMouseEvent

        pos = QPoint(int(round(win_x)), int(round(win_y)))
        target = self.h.window.childAt(pos) or self.h.window
        local = target.mapFrom(self.h.window, pos)
        global_pt = self.h.window.mapToGlobal(pos)
        ev = QMouseEvent(
            QEvent.MouseMove,
            QPointF(local),
            QPointF(global_pt),
            Qt.NoButton,
            Qt.NoButton,
            Qt.NoModifier,
        )
        self.APP.sendEvent(target, ev)

    def _has_animated_canvas_items(self) -> bool:
        """Check whether the live scene holds animated QMovie items needing frame-time advancement."""
        view = self.view()
        scene_obj = view.scene() if view is not None else None
        if scene_obj is None:
            return False
        for item in scene_obj.items():
            movie = getattr(item, "_movie", None) or getattr(item, "movie", None)
            if callable(movie):
                try:
                    movie = movie()
                except Exception:
                    movie = None
            if movie is not None:
                return True
        return False

    def _settle_layout(self, passes: int = 4) -> None:
        """Flush posted events (layout requests, deferred zero-timers) until widget geometry is stable."""
        for _ in range(passes):
            self.APP.sendPostedEvents()
            self.APP.processEvents()
            time.sleep(0.005)

    def _grab_window_frame(self, *, live_tick: bool = True) -> Any:
        """Pump Qt events (advancing live GIFs/animations) and grab a fresh window frame."""
        from PySide6.QtCore import QPoint
        from PySide6.QtGui import QPainter
        from PySide6.QtWidgets import QWidget

        if live_tick and not self.draft and self._has_animated_canvas_items():
            # Let QMovie / QTimer animations (like dancing cat GIF) tick smoothly forward
            time.sleep(0.025)
        self.APP.processEvents()
        image = self.h.window.grab().toImage()
        painter = QPainter(image)
        view = self.view()
        if view is not None and view.isVisible():
            vp = view.viewport()
            canvas_img = view.render_frame(overlays=True)
            vp_pos = self.h.window.mapFromGlobal(vp.mapToGlobal(QPoint(0, 0)))
            painter.drawImage(vp_pos, canvas_img)
            for child in vp.children():
                if isinstance(child, QWidget) and child.isVisible():
                    pos = self.h.window.mapFromGlobal(child.mapToGlobal(QPoint(0, 0)))
                    painter.drawPixmap(pos, child.grab())
            for child in view.children():
                if isinstance(child, QWidget) and child is not vp and child.isVisible():
                    pos = self.h.window.mapFromGlobal(child.mapToGlobal(QPoint(0, 0)))
                    painter.drawPixmap(pos, child.grab())
        for widget in self.APP.topLevelWidgets():
            if widget is self.h.window or not widget.isVisible():
                continue
            pos = self.h.window.mapFromGlobal(widget.mapToGlobal(QPoint(0, 0)))
            painter.drawPixmap(pos, widget.grab())
        painter.end()
        return image

    def _find_inspector(self) -> Any:
        from pixelref.builtins.inspector import Inspector

        for insp in self.h.window.findChildren(Inspector):
            if insp.isVisible() and insp.width() > 4 and insp.height() > 4:
                return insp
        return None

    def _find_widget(self, target: str) -> Any:
        from PySide6.QtWidgets import QWidget

        if target.startswith("inspector:"):
            section_key = target.split(":", 1)[1]
            insp = self._find_inspector()
            if insp is not None:
                sec = insp.sections.get(section_key)
                if sec is not None and sec.isVisible():
                    return sec
            return None

        alias_map = {
            "start_panel": "startPanel",
            "minimap": "minimap",
            "zoom_bar": "zoomBlock",
            "panel_tabs": "panelRail",
            "sidebar": "panelSidebar",
        }
        obj_name = alias_map.get(target, target)
        win = self.h.window
        for child in win.findChildren(QWidget, obj_name):
            if child.isVisible() and child.width() > 4 and child.height() > 4:
                return child
        if hasattr(self.h.app, "panels") and hasattr(self.h.app.panels, "panel"):
            panel = self.h.app.panels.panel(target)
            if panel is not None and panel.isVisible():
                return panel
        if hasattr(self.h.app, "panels") and hasattr(self.h.app.panels, "sections"):
            sec = self.h.app.panels.sections.get(target)
            if sec is not None and sec.isVisible():
                return sec
        return None

    def _find_widget_rect(self, target: str) -> Any:
        from PySide6.QtCore import QPoint, QRectF

        found = self._find_widget(target)
        if found is None:
            return None
        top_left = self.h.window.mapFromGlobal(found.mapToGlobal(QPoint(0, 0)))
        rect = QRectF(top_left.x(), top_left.y(), found.width(), found.height())
        if target.startswith("inspector:"):
            insp = self._find_inspector()
            if insp is not None:
                vp = insp.scroll.viewport()
                vp_tl = self.h.window.mapFromGlobal(vp.mapToGlobal(QPoint(0, 0)))
                vp_rect = QRectF(vp_tl.x(), vp_tl.y(), vp.width(), vp.height())
                clipped = rect.intersected(vp_rect)
                if not clipped.isEmpty():
                    return clipped
        return rect

    def _widget_win_center(self, widget: Any) -> tuple[float, float]:
        from PySide6.QtCore import QPoint

        pt = self.h.window.mapFromGlobal(widget.mapToGlobal(widget.rect().center()))
        return (float(pt.x()), float(pt.y()))

    def _scene_to_win(self, sx: float, sy: float) -> tuple[float, float]:
        from PySide6.QtCore import QPoint, QPointF

        view = self.view()
        vp = view.viewport()
        vp_pt = view.to_viewport(QPointF(sx, sy))
        wpt = self.h.window.mapFromGlobal(vp.mapToGlobal(QPoint(int(round(vp_pt.x())), int(round(vp_pt.y())))))
        return (float(wpt.x()), float(wpt.y()))

    def _win_to_vp(self, wx: float, wy: float) -> tuple[Any, Any]:
        from PySide6.QtCore import QPoint, QPointF

        vp = self.view().viewport()
        g = self.h.window.mapToGlobal(QPoint(int(round(wx)), int(round(wy))))
        l = vp.mapFromGlobal(g)
        return QPointF(l), QPointF(g)

    def _find_node_rect(self, node_name: str) -> Any:
        from PySide6.QtCore import QPoint, QPointF, QRectF

        item = self.h.app.canvas.item(node_name)
        if item is None:
            return None
        view = self.view()
        vp = view.viewport()
        poly = item.scene_polygon()
        pts = [view.to_viewport(QPointF(pt.x(), pt.y())) for pt in poly]
        if not pts:
            return None
        xs = [p.x() for p in pts]
        ys = [p.y() for p in pts]
        tl = self.h.window.mapFromGlobal(vp.mapToGlobal(QPoint(int(min(xs)), int(min(ys)))))
        br = self.h.window.mapFromGlobal(vp.mapToGlobal(QPoint(int(max(xs)), int(max(ys)))))
        return QRectF(tl.x(), tl.y(), max(20.0, br.x() - tl.x()), max(20.0, br.y() - tl.y()))

    def _frame_board(
        self,
        nodes: Any = None,
        *,
        zoom_scale: float = 1.0,
        tab_padding: bool = False,
    ) -> None:
        from PySide6.QtCore import QRectF

        view = self.view()
        if tab_padding:
            canvas = self.h.app.canvas
            if nodes:
                target_list = [nodes] if isinstance(nodes, str) else list(nodes)
                items = [canvas.item(self.h.session.scene.resolve(n)) for n in target_list]
                items = [i for i in items if i is not None]
            else:
                items = [i for i in canvas.visible_content_items() if view.display.shows(i.node_name)]
            bounds = QRectF()
            for item in items:
                bounds = bounds.united(item.mapRectToScene(item.boundingRect()))
            if not bounds.isNull():
                bounds = bounds.adjusted(-24.0, -48.0, 24.0, 56.0)
                view.fit_rect(bounds, margin=48.0)
        elif nodes:
            target_list = [nodes] if isinstance(nodes, str) else list(nodes)
            self.run("navigation.frame", target_list)
        else:
            self.run("navigation.frame_all")
        if abs(float(zoom_scale) - 1.0) > 1e-4:
            view.set_zoom(view.zoom_level() * float(zoom_scale))
        self.APP.processEvents()

    def _spawn_ffmpeg(self, out_mp4: Path) -> subprocess.Popen[bytes]:
        out_mp4.parent.mkdir(parents=True, exist_ok=True)
        cmd = [
            "ffmpeg",
            "-y",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "bgra",
            "-s",
            f"{self.width}x{self.height}",
            "-r",
            str(self.fps),
            "-i",
            "-",
            "-an",
            "-c:v",
            "libx264",
            "-preset",
            self.preset,
            "-crf",
            str(self.crf),
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            str(out_mp4),
        ]
        return subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)

    def _emit_frame(
        self,
        proc: subprocess.Popen[bytes],
        base_image: Any,
        *,
        cursor_pos: tuple[float, float] | None,
        cursor_style: str = "arrow",
        drag_ghost: dict[str, Any] | None = None,
        flip_effect: dict[str, Any] | None = None,
        lock_badge: dict[str, Any] | None = None,
        click_ripple_t: float | None,
        keycap_text: str,
        keycap_alpha: float,
        keycap_pulse_t: float | None = None,
        spotlight_rect: Any,
        spotlight_label: str,
        pulse_point: dict[str, Any] | None = None,
        save_screenshot_slot: list[Any] | None = None,
    ) -> None:
        from .art import paint_overlays

        frame = base_image.copy()
        paint_overlays(
            frame,
            cursor_pos=cursor_pos,
            cursor_style=cursor_style,
            drag_ghost=drag_ghost,
            flip_effect=flip_effect,
            lock_badge=lock_badge,
            click_ripple_t=click_ripple_t,
            keycap_text=keycap_text,
            keycap_alpha=keycap_alpha,
            keycap_pulse_t=keycap_pulse_t,
            spotlight_rect=spotlight_rect,
            spotlight_label=spotlight_label,
            pulse_point=pulse_point,
            theme=self.theme,
        )
        if save_screenshot_slot is not None:
            save_screenshot_slot[0] = frame.copy()
        assert proc.stdin is not None
        proc.stdin.write(_qimage_to_bgra_bytes(frame, self.width, self.height))

    def _save_webp(self, image: Any, dest: Path) -> None:
        from PySide6.QtGui import QImageWriter

        dest.parent.mkdir(parents=True, exist_ok=True)
        writer = QImageWriter(str(dest))
        writer.setFormat(b"webp")
        writer.setQuality(90)
        if not writer.write(image):
            raise RuntimeError(f"Failed to save screenshot {dest}: {writer.errorString()}")

    def _load_preview_image(self, fpath: Path) -> tuple[Any, int, int]:
        """Return (QImage_preview, source_width, source_height) for regular images or EXRs."""
        from PySide6.QtCore import QSize
        from PySide6.QtGui import QImage

        src_img = QImage(str(fpath))
        if (src_img.isNull() or src_img.width() <= 1) and fpath.suffix.lower() == ".exr":
            try:
                from pixelref.builtins.exr.reader import ExrReader

                reader = ExrReader(str(fpath), {})
                sz = reader.size()
                if sz.isValid():
                    img_w, img_h = max(1, sz.width()), max(1, sz.height())
                    reader.setScaledSize(QSize(320, max(1, int(round(320 * img_h / img_w)))))
                    return reader.read(), img_w, img_h
            except Exception:
                pass
            return QImage(), 1024, 576
        return src_img, max(1, src_img.width()), max(1, src_img.height())

    def record_beat(
        self,
        beat: BeatSpec,
        duration_s: float,
        out_mp4: Path,
        assets: dict[str, Path],
        screenshot_dir: Path | None = None,
        chapter_index: int = 1,
    ) -> Path | None:
        """Execute beat choreography across exact frame count matching ``duration_s``."""
        from PySide6.QtCore import QEvent, QPoint, QPointF, QRectF, Qt
        from PySide6.QtGui import QImage, QKeyEvent, QMouseEvent

        from .art import render_chapter_card, render_outro_card, render_title_card

        total_frames = max(15, int(round(duration_s * self.fps)))
        proc = self._spawn_ffmpeg(out_mp4)
        frames_written = 0
        spotlight_rect: QRectF | None = None
        spotlight_node: str | None = None
        spotlight_label = ""
        pulse_point_scene: tuple[float, float] | None = None
        pulse_point_label = ""
        last_captured_frame: list[Any] = [None]
        card_mode: ActionSpec | None = None
        active_menus: list[Any] = []
        active_keycap = beat.keycap
        keycap_override_active = False
        keycap_pulse_start: int | None = None
        PULSE_FRAMES = 14
        action_log: list[dict[str, Any]] = []

        def wait_until_time(target_s: float, *, drift: bool = False) -> None:
            target_frame = min(total_frames, max(frames_written, int(round(float(target_s) * self.fps))))
            n_w = target_frame - frames_written
            if n_w > 0:
                cx0, cy0 = self.cursor_pos

                def _hold_u(_i: int, t: float, d=drift, x0=cx0, y0=cy0) -> Any:
                    if d:
                        self.cursor_pos = (
                            x0 + math.sin(t * math.pi * 2.0) * 8.0,
                            y0 + math.cos(t * math.pi * 2.0) * 4.0,
                        )
                        self._dispatch_hover(*self.cursor_pos)
                    return self._grab_window_frame(live_tick=True)

                write_step_frames(n_w, render_fn=_hold_u)

        def keycap_envelope(frame_idx: int) -> float:
            if not active_keycap:
                return 0.0
            fade = min(8, total_frames // 5)
            if keycap_override_active:
                if frame_idx > total_frames - fade:
                    return max(0.0, (total_frames - frame_idx) / max(1, fade))
                return 1.0
            start_frame = max(0, int(round(beat.keycap_start * self.fps)))
            if frame_idx < start_frame:
                return 0.0
            if frame_idx - start_frame < fade:
                return (frame_idx - start_frame) / max(1, fade)
            if frame_idx > total_frames - fade:
                return max(0.0, (total_frames - frame_idx) / max(1, fade))
            return 1.0

        def pulse_at(frame_idx: int) -> float | None:
            if keycap_pulse_start is None:
                return None
            dt = frame_idx - keycap_pulse_start
            if 0 <= dt < PULSE_FRAMES:
                return dt / float(PULSE_FRAMES)
            return None

        def node_corner_win(node_name: str, corner: str = "tr", offset_px: float = 0.0) -> tuple[float, float]:
            item = self.h.app.canvas.item(node_name)
            if item is None:
                return self.cursor_pos
            view = self.view()
            vp = view.viewport()
            st = item.sceneTransform()
            cr = item.content_rect()
            pts = {"tl": cr.topLeft(), "tr": cr.topRight(), "br": cr.bottomRight(), "bl": cr.bottomLeft()}
            c_vp = view.to_viewport(st.map(cr.center()))
            k_vp = view.to_viewport(st.map(pts.get(corner, cr.topRight())))
            c_win = self.h.window.mapFromGlobal(vp.mapToGlobal(QPoint(int(round(c_vp.x())), int(round(c_vp.y())))))
            k_win = self.h.window.mapFromGlobal(vp.mapToGlobal(QPoint(int(round(k_vp.x())), int(round(k_vp.y())))))
            dx, dy = float(k_win.x() - c_win.x()), float(k_win.y() - c_win.y())
            dist = math.hypot(dx, dy) or 1.0
            return (float(k_win.x()) + (dx / dist) * offset_px, float(k_win.y()) + (dy / dist) * offset_px)

        def crop_local_to_win(item: Any, lx: float, ly: float) -> tuple[float, float]:
            view = self.view()
            vp = view.viewport()
            vp_pt = view.to_viewport(item.sceneTransform().map(QPointF(lx, ly)))
            win_pt = self.h.window.mapFromGlobal(vp.mapToGlobal(QPoint(int(round(vp_pt.x())), int(round(vp_pt.y())))))
            return (float(win_pt.x()), float(win_pt.y()))

        def write_step_frames(
            n_frames: int,
            *,
            render_fn: Any,
            show_cursor: bool = True,
            cursor_style: str = "arrow",
            drag_ghost: dict[str, Any] | None = None,
            flip_effect: dict[str, Any] | None = None,
            lock_badge: dict[str, Any] | None = None,
            ripple_frames: int = 0,
        ) -> None:
            nonlocal frames_written, spotlight_rect
            capture_target = (
                min(total_frames - 1, int(round(beat.screenshot_time * self.fps)))
                if beat.screenshot_time >= 0.0
                else int(total_frames * 0.86)
            )
            for i in range(n_frames):
                if frames_written >= total_frames:
                    break
                if frames_written == 0:
                    # Setup actions at t=0 (opening a board, soloing the Attribute Editor...) leave layout
                    # requests and zero-timers pending; flush them so frame 0 doesn't show a half-laid-out
                    # dock that snaps into place on frame 1.
                    self._settle_layout()
                t_local = i / max(1, n_frames - 1)
                img = render_fn(i, t_local)
                if spotlight_node is not None:
                    spotlight_rect = self._find_node_rect(spotlight_node)
                ripple_t = (i / max(1, ripple_frames)) if (ripple_frames > 0 and i < ripple_frames) else None
                pulse_arg = None
                if pulse_point_scene is not None:
                    pulse_arg = {
                        "pos": self._scene_to_win(pulse_point_scene[0], pulse_point_scene[1]),
                        "label": pulse_point_label,
                        "phase": (frames_written / max(1.0, float(self.fps))) * 2.2,
                    }
                self._emit_frame(
                    proc,
                    img,
                    cursor_pos=self.cursor_pos if show_cursor else None,
                    cursor_style=cursor_style,
                    drag_ghost=drag_ghost,
                    flip_effect=flip_effect,
                    lock_badge=lock_badge,
                    click_ripple_t=ripple_t,
                    keycap_text=active_keycap,
                    keycap_alpha=keycap_envelope(frames_written),
                    keycap_pulse_t=pulse_at(frames_written),
                    spotlight_rect=spotlight_rect,
                    spotlight_label=spotlight_label,
                    pulse_point=pulse_arg,
                    save_screenshot_slot=last_captured_frame if frames_written <= capture_target else None,
                )
                frames_written += 1

        def move_cursor_smooth(dest: tuple[float, float], dur_s: float) -> None:
            start = self.cursor_pos
            n_frames = min(max(4, int(round(dur_s * self.fps))), max(0, total_frames - frames_written))
            if n_frames <= 0:
                self.cursor_pos = dest
                return

            def _move(_i: int, t: float, s: tuple[float, float] = start, d: tuple[float, float] = dest) -> Any:
                self.cursor_pos = _bezier_point(s, d, t)
                self._dispatch_hover(*self.cursor_pos)
                return self._grab_window_frame(live_tick=True)

            write_step_frames(n_frames, render_fn=_move)

        def smooth_frame_camera(
            target_nodes: list[str] | None,
            dur_s: float,
            *,
            zoom_scale: float = 1.0,
            tab_padding: bool = False,
        ) -> None:
            view = self.view()
            cam0 = view.camera()
            c0 = list(cam0["center"])
            z0 = float(cam0["zoom"])
            rot0 = float(cam0["rotation"])
            self._frame_board(target_nodes, zoom_scale=zoom_scale, tab_padding=tab_padding)
            cam1 = view.camera()
            c1 = list(cam1["center"])
            z1 = float(cam1["zoom"])
            rot1 = float(cam1["rotation"])
            # Restore immediately so we can glide smoothly across frames
            view.set_camera(c0, z0, rot0, animate=False)
            self.APP.processEvents()

            n_frames = min(max(6, int(round(dur_s * self.fps))), max(0, total_frames - frames_written))
            if n_frames <= 0:
                view.set_camera(c1, z1, rot1, animate=False)
                return

            def _glide(_i: int, t: float) -> Any:
                e = _ease_in_out(t)
                cx = c0[0] + (c1[0] - c0[0]) * e
                cy = c0[1] + (c1[1] - c0[1]) * e
                zz = z0 * ((z1 / max(1e-5, z0)) ** e)
                view.set_camera([cx, cy], zz, rot0 + (rot1 - rot0) * e, animate=False)
                return self._grab_window_frame(live_tick=True)

            write_step_frames(n_frames, render_fn=_glide)

        try:
            for action in beat.actions:
                if frames_written >= total_frames:
                    break
                atype = action.type
                params = action.params
                act_t0 = frames_written / float(self.fps)

                if atype in ("title_card", "chapter_card", "outro_card"):
                    card_mode = action
                    rem = max(1, total_frames - frames_written)

                    def _draw_card(_i: int, _t: float, act: ActionSpec = action) -> QImage:
                        phase = frames_written / max(1, total_frames)
                        if act.type == "title_card":
                            return render_title_card(
                                self.width,
                                self.height,
                                act.params.get("badge", "EPISODE 01"),
                                act.params.get("heading", ""),
                                act.params.get("subheading", ""),
                                self.theme,
                                t=phase,
                                style=str(act.params.get("style", "")),
                            )
                        if act.type == "chapter_card":
                            return render_chapter_card(
                                self.width,
                                self.height,
                                int(act.params.get("number", chapter_index)),
                                act.params.get("title", ""),
                                self.theme,
                                t=phase,
                            )
                        return render_outro_card(
                            self.width,
                            self.height,
                            act.params.get("heading", "Your Turn to Play!"),
                            act.params.get("try_it", ""),
                            act.params.get("next_ep", ""),
                            self.theme,
                            t=phase,
                            style=str(act.params.get("style", "")),
                        )

                    write_step_frames(rem, render_fn=_draw_card, show_cursor=False)
                    continue

                if atype == "new_empty_board":
                    self.h.app.set_status("")
                    self.h.session.mark_saved()
                    self.run("file.clear_recent")
                    self.run("file.new")
                    self.h.refresh()
                    self.settle(0.35)
                elif atype == "open_board":
                    self.h.app.set_status("")
                    bpath = BOARDS_DIR / params["board"]
                    self.run("file.open_path", str(bpath), confirm=False)
                    self.h.refresh()
                    self.settle(0.5)
                elif atype == "status_toast":
                    self.h.app.set_status(str(params.get("text", "")))
                elif atype == "import_image":
                    akey = params.get("asset", "")
                    fpath = assets.get(akey) or (ASSETS_DIR / akey)
                    pos = params.get("translate", [1120, 185])
                    w_target = float(params.get("width", 440))
                    rot = float(params.get("rotate", 0.0))
                    src_img, img_w, img_h = self._load_preview_image(fpath)
                    h_target = w_target * (img_h / img_w)

                    view = self.view()
                    vp = view.viewport()
                    scene_pt = QPointF(float(pos[0]) + w_target * 0.5, float(pos[1]) + h_target * 0.5)
                    vp_pt = view.to_viewport(scene_pt)
                    win_pt = self.h.window.mapFromGlobal(vp.mapToGlobal(QPoint(int(round(vp_pt.x())), int(round(vp_pt.y())))))
                    drop_pt = (float(win_pt.x()), float(win_pt.y()))

                    if bool(params.get("drag_drop", False)):
                        raw_from = params.get("drag_from", [-100, 280])
                        start_pt = (float(raw_from[0]), float(raw_from[1]))
                        drag_dur = float(params.get("drag_duration", 2.6))
                        label = str(params.get("label") or fpath.name)
                        z0 = float(view.camera().get("zoom", 1.0))
                        ghost_w = max(150.0, min(320.0, w_target * z0 * 0.72))
                        ghost_h = ghost_w * (img_h / img_w)
                        n_drag = min(max(12, int(round(drag_dur * self.fps))), max(0, total_frames - frames_written))
                        if n_drag > 0:
                            ghost: dict[str, Any] = {
                                "image": src_img,
                                "pos": start_pt,
                                "width": ghost_w,
                                "height": ghost_h,
                                "label": label,
                                "opacity": 0.76,
                            }

                            def _drag_ghost(_i: int, t: float, s: tuple[float, float] = start_pt, d: tuple[float, float] = drop_pt) -> Any:
                                self.cursor_pos = _bezier_point(s, d, t, arc_ratio=0.10)
                                ghost["pos"] = self.cursor_pos
                                self._dispatch_hover(*self.cursor_pos)
                                return self._grab_window_frame(live_tick=True)

                            write_step_frames(
                                n_drag,
                                render_fn=_drag_ghost,
                                cursor_style="grab",
                                drag_ghost=ghost,
                            )
                    else:
                        move_cursor_smooth(drop_pt, 0.55)

                    name = self.run("image.import_image", str(fpath), pos, params.get("name"), None, False)
                    self.run("set_attr", name, "scale", [w_target / img_w, w_target / img_w])
                    if rot:
                        self.run("set_attr", name, "rotate", rot)
                    self.run("select", [name])
                    self.h.refresh()
                    rect = self._find_node_rect(name)
                    if rect is not None:
                        self.cursor_pos = (rect.center().x(), rect.center().y())
                    write_step_frames(
                        min(16, max(0, total_frames - frames_written)),
                        render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True),
                        cursor_style="arrow",
                        drag_ghost=None,
                        ripple_frames=14,
                    )
                elif atype == "import_movie":
                    import shutil as _shutil
                    import tempfile as _tmp

                    akey = str(params.get("asset", ""))
                    fpath = assets.get(akey) or (ASSETS_DIR / akey)
                    pos = params.get("translate", [420, 400])
                    w_target = float(params.get("width", 340))
                    # Extract first frame for drag ghost preview
                    tmp_png = Path(_tmp.gettempdir()) / f"pr_mov_ghost_{fpath.stem}.png"
                    ffmpeg = _shutil.which("ffmpeg")
                    if ffmpeg and fpath.exists():
                        subprocess.run(
                            [ffmpeg, "-y", "-loglevel", "error", "-i", str(fpath), "-frames:v", "1", str(tmp_png)],
                            capture_output=True,
                        )
                    if tmp_png.exists():
                        src_img, img_w, img_h = self._load_preview_image(tmp_png)
                    else:
                        src_img = QImage(320, 180, QImage.Format_RGB32)
                        src_img.fill(QColor(48, 54, 68))
                        img_w, img_h = 320, 180
                    h_target = w_target * (img_h / max(1, img_w))

                    view = self.view()
                    vp = view.viewport()
                    scene_pt = QPointF(float(pos[0]) + w_target * 0.5, float(pos[1]) + h_target * 0.5)
                    vp_pt = view.to_viewport(scene_pt)
                    win_pt = self.h.window.mapFromGlobal(vp.mapToGlobal(QPoint(int(round(vp_pt.x())), int(round(vp_pt.y())))))
                    drop_pt = (float(win_pt.x()), float(win_pt.y()))

                    if bool(params.get("drag_drop", True)):
                        raw_from = params.get("drag_from", [-100, 320])
                        start_pt = (float(raw_from[0]), float(raw_from[1]))
                        drag_dur = float(params.get("drag_duration", 2.2))
                        label = str(params.get("label") or fpath.name)
                        z0 = float(view.camera().get("zoom", 1.0))
                        ghost_w = max(160.0, min(320.0, w_target * z0 * 0.78))
                        ghost_h = ghost_w * (img_h / max(1, img_w))
                        n_drag = min(max(12, int(round(drag_dur * self.fps))), max(0, total_frames - frames_written))
                        if n_drag > 0:
                            ghost: dict[str, Any] = {
                                "image": src_img,
                                "pos": start_pt,
                                "width": ghost_w,
                                "height": ghost_h,
                                "label": label,
                                "opacity": 0.80,
                            }

                            def _drag_mov(_i: int, t: float, s: tuple[float, float] = start_pt, d: tuple[float, float] = drop_pt) -> Any:
                                self.cursor_pos = _bezier_point(s, d, t, arc_ratio=0.10)
                                ghost["pos"] = self.cursor_pos
                                self._dispatch_hover(*self.cursor_pos)
                                return self._grab_window_frame(live_tick=True)

                            write_step_frames(n_drag, render_fn=_drag_mov, cursor_style="grab", drag_ghost=ghost)
                    else:
                        move_cursor_smooth(drop_pt, 0.5)

                    name = self.run("movie.import_movie", str(fpath), pos, params.get("name"), False)
                    self.h.refresh()
                    cur_bounds = self.h.app.session.world_bounds(name) or [0.0, 0.0, 480.0, 270.0]
                    cur_w = max(1.0, float(cur_bounds[2]))
                    cur_sc = self.h.app.session.scene.get_attr(name, "scale") or [1.0, 1.0]
                    factor = w_target / cur_w
                    self.run("set_attr", name, "scale", [float(cur_sc[0]) * factor, float(cur_sc[1]) * factor])
                    self.run("select", [name])
                    try:
                        self.run("playback.play", [name])
                    except Exception:
                        pass
                    self.h.refresh()
                    rect = self._find_node_rect(name)
                    if rect is not None:
                        self.cursor_pos = (rect.center().x(), rect.center().y())
                    write_step_frames(
                        min(18, max(0, total_frames - frames_written)),
                        render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True),
                        cursor_style="arrow",
                        drag_ghost=None,
                        ripple_frames=14,
                    )
                elif atype == "enter_3d_orbit":
                    node = str(params["node"])
                    svc = self.h.app.session.services.get("model3d")
                    if not bool(params.get("already_editing", False)):
                        dest = self._resolve_point(node=node)
                        move_cursor_smooth(dest, float(params.get("move_duration", 0.45)))
                        self.run("select", [node])
                        key_lbl = str(params.get("keycap", "Double-Click")).strip()
                        if key_lbl:
                            active_keycap = key_lbl
                            keycap_override_active = True
                            keycap_pulse_start = frames_written
                        write_step_frames(
                            min(12, max(0, total_frames - frames_written)),
                            render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True),
                            ripple_frames=12,
                        )
                        if svc is not None:
                            svc.set_editing(node, True)
                            self.h.refresh()
                            self.APP.processEvents()
                        if key_lbl:
                            keycap_override_active = False
                            active_keycap = ""
                    # Orbit drag inside 3D View Mode
                    view = self.view()
                    vp = view.viewport()
                    delta = params.get("delta", [180, -40])
                    start = self.cursor_pos
                    end = (start[0] + float(delta[0]), start[1] + float(delta[1]))

                    def _vp_ev3d(kind: Any, win_xy: tuple[float, float], buttons: Any) -> None:
                        wp = QPoint(int(round(win_xy[0])), int(round(win_xy[1])))
                        local = vp.mapFrom(self.h.window, wp)
                        btn = Qt.LeftButton if kind != QEvent.MouseMove else Qt.NoButton
                        ev = QMouseEvent(kind, QPointF(local), QPointF(vp.mapToGlobal(local)), btn, buttons, Qt.NoModifier)
                        self.APP.sendEvent(vp, ev)

                    _vp_ev3d(QEvent.MouseButtonPress, start, Qt.LeftButton)
                    n_orb = min(max(10, int(round(float(params.get("orbit_duration", 1.8)) * self.fps))),
                                max(0, total_frames - frames_written))

                    def _orb_step(_i: int, t: float, a=start, b=end) -> Any:
                        e = _ease_in_out(t)
                        self.cursor_pos = (a[0] + (b[0] - a[0]) * e, a[1] + (b[1] - a[1]) * e)
                        _vp_ev3d(QEvent.MouseMove, self.cursor_pos, Qt.LeftButton)
                        return self._grab_window_frame(live_tick=True)

                    write_step_frames(n_orb, render_fn=_orb_step, cursor_style="grab")
                    _vp_ev3d(QEvent.MouseButtonRelease, self.cursor_pos, Qt.NoButton)
                    self.APP.processEvents()
                    if bool(params.get("exit_after", True)) and svc is not None:
                        write_step_frames(min(8, max(0, total_frames - frames_written)),
                                          render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True))
                        svc.set_editing(None, False)
                        self.h.refresh()
                        self.APP.processEvents()
                elif atype == "play_youtube_preview":
                    from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPen

                    node = str(params["node"])
                    poster_key = str(params.get("poster", "yt_lLWEXRAnQd0_poster.jpg"))
                    fpath = assets.get(poster_key) or (ASSETS_DIR / poster_key)
                    poster_img, pw, ph = self._load_preview_image(fpath)
                    dur_s = float(params.get("duration", 2.8))
                    n_play = min(max(10, int(round(dur_s * self.fps))), max(0, total_frames - frames_written))
                    nr = self._find_node_rect(node)
                    if nr is not None and not nr.isNull() and n_play > 0:
                        rx, ry, rw, rh = int(round(nr.left())), int(round(nr.top())), int(round(nr.width())), int(round(nr.height()))

                        def _draw_yt(_i: int, t: float) -> Any:
                            base = self._grab_window_frame(live_tick=True)
                            img = base.copy()
                            p = QPainter(img)
                            p.setRenderHint(QPainter.Antialiasing, True)
                            p.setRenderHint(QPainter.SmoothPixmapTransform, True)
                            p.setClipRect(rx, ry, rw, rh)
                            # Gentle live-motion zoom/pan over the Bob Ross painting frame
                            zoom = 1.0 + 0.08 * t
                            sw = max(1, int(pw / zoom))
                            sh = max(1, int(ph / zoom))
                            sx = int((pw - sw) * (0.35 + 0.35 * t))
                            sy = int((ph - sh) * 0.45)
                            p.drawImage(QRectF(rx, ry, rw, rh), poster_img, QRectF(sx, sy, sw, sh))
                            # YouTube bottom player scrubber bar
                            bar_h = 34
                            p.fillRect(rx, ry + rh - bar_h, rw, bar_h, QColor(12, 14, 18, 200))
                            prog_w = max(4, int((rw - 16) * (0.04 + 0.14 * t)))
                            p.fillRect(rx + 8, ry + rh - bar_h + 4, rw - 16, 4, QColor(255, 255, 255, 70))
                            p.fillRect(rx + 8, ry + rh - bar_h + 4, prog_w, 4, QColor(255, 32, 32))
                            p.setPen(QColor(255, 255, 255))
                            p.setFont(QFont("DejaVu Sans", 10, QFont.Bold))
                            sec = int(round(t * 3))
                            p.drawText(rx + 14, ry + rh - 10, f"⏸  0:{sec:02d} / 27:14")
                            p.end()
                            return img

                        write_step_frames(n_play, render_fn=_draw_yt)
                elif atype == "set_keycap":
                    if params.get("clear"):
                        active_keycap = ""
                    else:
                        active_keycap = str(params.get("text", ""))
                        keycap_override_active = True
                        if params.get("pulse", True):
                            keycap_pulse_start = frames_written
                elif atype == "command":
                    if "keycap" in params:
                        active_keycap = str(params["keycap"])
                        keycap_override_active = True
                        keycap_pulse_start = frames_written
                    elif params.get("pulse_keycap"):
                        keycap_pulse_start = frames_written
                    self.run(params["name"], *params.get("args", []), **params.get("kwargs", {}))
                    self.h.refresh()
                elif atype == "select":
                    if params.get("clear"):
                        self.run("select", clear=True)
                    else:
                        self.run("select", list(params.get("nodes", [])))
                    self.h.app.canvas.refresh(force=True)
                    self.APP.processEvents()
                elif atype == "frame":
                    targets = None if params.get("all") else list(params.get("nodes", []))
                    self._frame_board(
                        targets,
                        zoom_scale=float(params.get("zoom_scale", 1.0)),
                        tab_padding=bool(params.get("tab_padding", False)),
                    )
                    self.settle(0.15)
                elif atype == "smooth_frame":
                    targets = None if params.get("all") else list(params.get("nodes", []))
                    smooth_frame_camera(
                        targets,
                        float(params.get("duration", 0.8)),
                        zoom_scale=float(params.get("zoom_scale", 1.0)),
                        tab_padding=bool(params.get("tab_padding", False)),
                    )
                elif atype == "toggle_panel":
                    self.run("panels.toggle_all")
                    if params.get("clear_highlight"):
                        spotlight_node = None
                        spotlight_rect = None
                        spotlight_label = ""
                    self.APP.processEvents()
                elif atype == "hide_panels":
                    if not self.h.app.panels.hidden_all:
                        self.run("panels.toggle_all")
                    if params.get("clear_highlight", True):
                        spotlight_node = None
                        spotlight_rect = None
                        spotlight_label = ""
                    self.APP.processEvents()
                elif atype == "highlight_widget":
                    spotlight_node = None
                    if params.get("clear"):
                        spotlight_rect = None
                        spotlight_label = ""
                    else:
                        target = params["target"]
                        spotlight_label = params.get("label", "")
                        spotlight_rect = QRectF(*target) if isinstance(target, list) and len(target) == 4 else self._find_widget_rect(str(target))
                        if spotlight_rect is not None and params.get("move_cursor", True):
                            move_cursor_smooth((spotlight_rect.center().x(), spotlight_rect.center().y()), float(params.get("duration", 0.45)))
                elif atype == "highlight_node":
                    if params.get("clear"):
                        spotlight_node = None
                        spotlight_rect = None
                        spotlight_label = ""
                    else:
                        spotlight_node = params["node"]
                        spotlight_label = params.get("label", "")
                        spotlight_rect = self._find_node_rect(spotlight_node)
                elif atype == "pulse_point":
                    if params.get("clear"):
                        pulse_point_scene = None
                        pulse_point_label = ""
                    else:
                        sc = params.get("scene", [0.0, 0.0])
                        pulse_point_scene = (float(sc[0]), float(sc[1]))
                        pulse_point_label = str(params.get("label", ""))
                elif atype == "inspector_scroll":
                    from PySide6.QtCore import QPoint

                    insp = self._find_inspector()
                    if insp is not None:
                        for key in params.get("collapse", []):
                            sec = insp.sections.get(str(key))
                            if sec is not None and hasattr(sec, "set_expanded"):
                                sec.blockSignals(True)
                                sec.set_expanded(False)
                                sec.blockSignals(False)
                        section_key = params.get("section")
                        target_sec = insp.section(str(section_key)) if section_key else None
                        if target_sec is not None and hasattr(target_sec, "set_expanded"):
                            target_sec.blockSignals(True)
                            target_sec.set_expanded(True)
                            target_sec.blockSignals(False)
                        self.APP.processEvents()
                        if target_sec is not None and target_sec.isVisible():
                            insp.scroll.ensureWidgetVisible(target_sec, 0, 12)
                            y = target_sec.mapTo(insp.box, QPoint(0, 0)).y()
                            insp.scroll.verticalScrollBar().setValue(max(0, y - 6))
                        else:
                            insp.scroll.verticalScrollBar().setValue(0)
                        self.APP.processEvents()
                elif atype == "move_cursor":
                    dest = self._resolve_point(params.get("to"), params.get("widget"), params.get("node"))
                    if "spot" in params and params.get("node"):  # a place on the node: [0..1 across, 0..1 down]
                        box = self._find_node_rect(params["node"])
                        dest = (box.left() + box.width() * float(params["spot"][0]),
                                box.top() + box.height() * float(params["spot"][1]))
                    move_cursor_smooth(dest, float(params.get("duration", 0.7)))
                elif atype == "cursor_wiggle":
                    dur_s = float(params.get("duration", 1.5))
                    amp = float(params.get("amplitude", 52.0))
                    n_frames = min(max(8, int(round(dur_s * self.fps))), max(0, total_frames - frames_written))
                    cx0, cy0 = self.cursor_pos

                    def _wiggle(_i: int, t: float) -> Any:
                        ang = t * math.pi * 4.0
                        self.cursor_pos = (
                            cx0 + math.sin(ang) * amp,
                            cy0 + math.sin(ang * 2.0) * (amp * 0.42),
                        )
                        return self._grab_window_frame(live_tick=True)

                    write_step_frames(n_frames, render_fn=_wiggle)
                elif atype in ("click", "double_click"):
                    dest = self._resolve_point(params.get("to"), params.get("widget"), params.get("node"))
                    move_cursor_smooth(dest, float(params.get("duration", 0.45)))
                    if "node" in params:
                        self.run("select", [params["node"]])
                    write_step_frames(
                        min(12, max(0, total_frames - frames_written)),
                        render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True),
                        ripple_frames=12,
                    )
                    if atype == "double_click" and "node" in params:
                        smooth_frame_camera([params["node"]], float(params.get("zoom_duration", 0.65)))
                elif atype == "canvas_drag":
                    # A real drag through the canvas (press / moves / release on the viewport), so
                    # interactive feedback such as magnet gap bands or the swap socket appears.
                    view = self.view()
                    vp = view.viewport()

                    def _vp_event(kind: Any, win_xy: tuple[float, float], buttons: Any, mods: Any) -> None:
                        wp = QPoint(int(round(win_xy[0])), int(round(win_xy[1])))
                        local = vp.mapFrom(self.h.window, wp)
                        btn = Qt.LeftButton if kind != QEvent.MouseMove else Qt.NoButton
                        ev = QMouseEvent(kind, QPointF(local), QPointF(vp.mapToGlobal(local)), btn, buttons, mods)
                        self.APP.sendEvent(vp, ev)

                    def _drag_mods(obj: Any) -> Any:
                        mods = Qt.NoModifier
                        if obj.get("ctrl"):
                            mods |= Qt.ControlModifier
                        if obj.get("shift"):
                            mods |= Qt.ShiftModifier
                        if obj.get("alt"):
                            mods |= Qt.AltModifier
                        return mods

                    if "from_scene" in params:
                        fs = params["from_scene"]
                        start = self._scene_to_win(float(fs[0]), float(fs[1]))
                    elif "from_title_of" in params:  # a backdrop, by its title bar
                        bd = self.h.app.canvas.item(str(params["from_title_of"]))
                        grip = bd.mapToScene(QPointF(bd.pill().width * 0.5, bd.header_height() * 0.5))
                        start = self._scene_to_win(grip.x(), grip.y())
                    else:
                        start = self._resolve_point(params.get("from"), None, params.get("node"))
                    drag_cursor = str(params.get("cursor_style", "grab"))
                    path_steps = list(params.get("path", []))
                    press_mods = _drag_mods(params)
                    if press_mods == Qt.NoModifier and path_steps:
                        press_mods = _drag_mods(path_steps[0])
                    move_cursor_smooth(start, float(params.get("move_duration", 0.45)))
                    _vp_event(QEvent.MouseButtonPress, start, Qt.LeftButton, press_mods)
                    self.APP.processEvents()
                    if "pulse_scene" in params:
                        ps = params["pulse_scene"]
                        pulse_point_scene = (float(ps[0]), float(ps[1]))
                        pulse_point_label = str(params.get("pulse_label", ""))
                    pos = start
                    for step in path_steps:
                        mods = _drag_mods(step)
                        if "circle_radius" in step:
                            r = float(step["circle_radius"])
                            n_mv = min(max(8, int(round(float(step.get("duration", 2.0)) * self.fps))),
                                       max(0, total_frames - frames_written))

                            def _circle_step(_i: int, t: float, a=pos, rad=r, m=mods) -> Any:
                                ang = 2.0 * math.pi * _ease_in_out(t)
                                self.cursor_pos = (a[0] + rad * (1.0 - math.cos(ang)), a[1] - rad * math.sin(ang))
                                _vp_event(QEvent.MouseMove, self.cursor_pos, Qt.LeftButton, m)
                                return self._grab_window_frame(live_tick=True)

                            write_step_frames(n_mv, render_fn=_circle_step, cursor_style=drag_cursor)
                            dest = pos
                        else:
                            if "beside" in step:
                                # Put the dragged item next to another item's side, `gap` px apart on screen, or
                                # `world_gap` canvas px apart (what the magnet's 0/10/20 px gaps are measured in).
                                other = self._find_node_rect(step["beside"])
                                mine = self._find_node_rect(params["node"]) if params.get("node") else None
                                hw = mine.width() / 2 if mine is not None else 0.0
                                hh = mine.height() / 2 if mine is not None else 0.0
                                if "world_gap" in step:
                                    gap = float(step["world_gap"]) * float(self.view().zoom_level())
                                else:
                                    gap = float(step.get("gap", 30.0))
                                cx, cy = other.center().x(), other.center().y()
                                dest = {
                                    "right": (other.right() + gap + hw, cy),
                                    "left": (other.left() - gap - hw, cy),
                                    "below": (cx, other.bottom() + gap + hh),
                                    "above": (cx, other.top() - gap - hh),
                                }[str(step.get("side", "right"))]
                                if mine is not None:  # keep the grab point's offset from the item's (current) centre
                                    dest = (dest[0] + pos[0] - mine.center().x(), dest[1] + pos[1] - mine.center().y())
                            elif "node" in step:
                                dest = self._resolve_point(None, None, step["node"])
                                off = step.get("offset", [0.0, 0.0])
                                dest = (dest[0] + float(off[0]), dest[1] + float(off[1]))
                            elif "scene" in step:
                                sc = step["scene"]
                                dest = self._scene_to_win(float(sc[0]), float(sc[1]))
                            elif "to" in step:
                                dest = (float(step["to"][0]), float(step["to"][1]))
                            else:
                                d = step.get("delta", [0.0, 0.0])
                                dest = (pos[0] + float(d[0]), pos[1] + float(d[1]))
                            n_mv = min(max(4, int(round(float(step.get("duration", 0.8)) * self.fps))),
                                       max(0, total_frames - frames_written))

                            def _drag_step(_i: int, t: float, a=pos, b=dest, m=mods) -> Any:
                                e = _ease_in_out(t)
                                self.cursor_pos = (a[0] + (b[0] - a[0]) * e, a[1] + (b[1] - a[1]) * e)
                                _vp_event(QEvent.MouseMove, self.cursor_pos, Qt.LeftButton, m)
                                return self._grab_window_frame(live_tick=True)

                            write_step_frames(n_mv, render_fn=_drag_step, cursor_style=drag_cursor)
                        pos = dest
                        hold_s = float(step.get("hold", 0.0))
                        if hold_s > 0:
                            n_hold = min(int(round(hold_s * self.fps)), max(0, total_frames - frames_written))

                            def _hold_step(_i: int, _t: float, p=pos, m=mods) -> Any:
                                _vp_event(QEvent.MouseMove, p, Qt.LeftButton, m)
                                return self._grab_window_frame(live_tick=True)

                            write_step_frames(n_hold, render_fn=_hold_step, cursor_style=drag_cursor)
                    _vp_event(QEvent.MouseButtonRelease, pos, Qt.NoButton, press_mods)
                    if "pulse_scene" in params:
                        pulse_point_scene = None
                        pulse_point_label = ""
                    self.APP.processEvents()
                elif atype == "canvas_polyline":
                    from PySide6.QtGui import QKeyEvent

                    view = self.view()
                    vp = view.viewport()
                    pts_scene = [self._scene_to_win(float(p[0]), float(p[1])) for p in params.get("points_scene", [])]
                    if len(pts_scene) >= 2:
                        def _poly_ev(kind: Any, win_xy: tuple[float, float], btn: Any, buttons: Any) -> None:
                            wp = QPoint(int(round(win_xy[0])), int(round(win_xy[1])))
                            local = vp.mapFrom(self.h.window, wp)
                            ev = QMouseEvent(kind, QPointF(local), QPointF(vp.mapToGlobal(local)), btn, buttons, Qt.NoModifier)
                            self.APP.sendEvent(vp, ev)

                        poly_cursor = str(params.get("cursor_style", "cross"))
                        step_dur = float(params.get("step_duration", 0.45))
                        hold_s = float(params.get("click_hold", 0.12))
                        move_cursor_smooth(pts_scene[0], float(params.get("move_duration", 0.4)))
                        _poly_ev(QEvent.MouseButtonPress, pts_scene[0], Qt.LeftButton, Qt.LeftButton)
                        _poly_ev(QEvent.MouseButtonRelease, pts_scene[0], Qt.LeftButton, Qt.NoButton)
                        self.APP.processEvents()
                        pos = pts_scene[0]
                        for dest in pts_scene[1:]:
                            n_mv = min(max(4, int(round(step_dur * self.fps))), max(0, total_frames - frames_written))

                            def _poly_mv(_i: int, t: float, a=pos, b=dest) -> Any:
                                e = _ease_in_out(t)
                                self.cursor_pos = (a[0] + (b[0] - a[0]) * e, a[1] + (b[1] - a[1]) * e)
                                _poly_ev(QEvent.MouseMove, self.cursor_pos, Qt.NoButton, Qt.NoButton)
                                return self._grab_window_frame(live_tick=True)

                            write_step_frames(n_mv, render_fn=_poly_mv, cursor_style=poly_cursor)
                            pos = dest
                            _poly_ev(QEvent.MouseButtonPress, pos, Qt.LeftButton, Qt.LeftButton)
                            _poly_ev(QEvent.MouseButtonRelease, pos, Qt.LeftButton, Qt.NoButton)
                            self.APP.processEvents()
                            n_hold = min(max(0, int(round(hold_s * self.fps))), max(0, total_frames - frames_written))
                            if n_hold > 0:
                                write_step_frames(
                                    n_hold,
                                    render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True),
                                    cursor_style=poly_cursor,
                                )
                        self.APP.sendEvent(vp, QKeyEvent(QEvent.KeyPress, Qt.Key_Return, Qt.NoModifier))
                        self.APP.sendEvent(vp, QKeyEvent(QEvent.KeyRelease, Qt.Key_Return, Qt.NoModifier))
                        self.APP.processEvents()
                elif atype == "minimap_drag":
                    mm = self._find_widget("minimap")
                    waypoints = list(params.get("waypoints", [[0.25, 0.35], [0.75, 0.35], [0.75, 0.75], [0.5, 0.5]]))
                    if mm is not None and len(waypoints) >= 2:
                        def _mm_pt(uv: list[float]) -> tuple[QPoint, tuple[float, float]]:
                            u = max(0.14, min(0.86, float(uv[0])))
                            v = max(0.24, min(0.86, float(uv[1])))
                            lx = int(round(mm.width() * u))
                            ly = int(round(mm.height() * v))
                            local_pt = QPoint(lx, ly)
                            win_pt = self.h.window.mapFromGlobal(mm.mapToGlobal(local_pt))
                            return local_pt, (float(win_pt.x()), float(win_pt.y()))

                        lp0, wp0 = _mm_pt(waypoints[0])
                        move_cursor_smooth(wp0, 0.5)
                        press = QMouseEvent(
                            QEvent.MouseButtonPress,
                            QPointF(lp0),
                            QPointF(mm.mapToGlobal(lp0)),
                            Qt.LeftButton,
                            Qt.LeftButton,
                            Qt.NoModifier,
                        )
                        self.APP.sendEvent(mm, press)
                        total_drag_s = float(params.get("duration", 4.4))
                        seg_s = total_drag_s / max(1, len(waypoints) - 1)
                        for w_idx in range(len(waypoints) - 1):
                            lp_a, wp_a = _mm_pt(waypoints[w_idx])
                            lp_b, wp_b = _mm_pt(waypoints[w_idx + 1])
                            n_seg = min(max(6, int(round(seg_s * self.fps))), max(0, total_frames - frames_written))
                            if n_seg <= 0:
                                break

                            def _drag_seg(_i: int, t: float, la=lp_a, lb=lp_b, wa=wp_a, wb=wp_b) -> Any:
                                e = _ease_in_out(t)
                                lx = la.x() + (lb.x() - la.x()) * e
                                ly = la.y() + (lb.y() - la.y()) * e
                                lpt = QPointF(lx, ly)
                                mev = QMouseEvent(
                                    QEvent.MouseMove,
                                    lpt,
                                    QPointF(mm.mapToGlobal(lpt.toPoint())),
                                    Qt.NoButton,
                                    Qt.LeftButton,
                                    Qt.NoModifier,
                                )
                                self.APP.sendEvent(mm, mev)
                                self.cursor_pos = (wa[0] + (wb[0] - wa[0]) * e, wa[1] + (wb[1] - wa[1]) * e)
                                return self._grab_window_frame(live_tick=True)

                            write_step_frames(n_seg, render_fn=_drag_seg)
                        lp_last, _ = _mm_pt(waypoints[-1])
                        rel = QMouseEvent(
                            QEvent.MouseButtonRelease,
                            QPointF(lp_last),
                            QPointF(mm.mapToGlobal(lp_last)),
                            Qt.LeftButton,
                            Qt.NoButton,
                            Qt.NoModifier,
                        )
                        self.APP.sendEvent(mm, rel)
                elif atype == "smooth_zoom":
                    view = self.view()
                    cam = view.camera()
                    c0 = list(cam["center"])
                    z0 = float(cam["zoom"])
                    rot = float(cam["rotation"])
                    z1 = float(params.get("to_zoom", z0 * float(params.get("factor", 1.8))))
                    c1 = list(params.get("center", c0))
                    if "node" in params:
                        item = self.h.app.canvas.item(params["node"])
                        if item is not None:
                            br = item.sceneBoundingRect()
                            c1 = [br.center().x(), br.center().y()]
                    n_frames = min(max(10, int(round(float(params.get("duration", 1.8)) * self.fps))), max(0, total_frames - frames_written))

                    def _zoom(_i: int, t: float) -> Any:
                        e = _ease_in_out(t)
                        cx = c0[0] + (c1[0] - c0[0]) * e
                        cy = c0[1] + (c1[1] - c0[1]) * e
                        zz = z0 * ((z1 / max(1e-5, z0)) ** e)
                        view.set_camera([cx, cy], zz, rot, animate=False)
                        return self._grab_window_frame(live_tick=True)

                    write_step_frames(n_frames, render_fn=_zoom)
                elif atype == "smooth_pan":
                    view = self.view()
                    vp = view.viewport()
                    cam = view.camera()
                    c0 = list(cam["center"])
                    z0 = float(cam["zoom"])
                    rot = float(cam["rotation"])
                    if "delta" in params:
                        dx, dy = params["delta"]
                        c1 = [c0[0] + float(dx), c0[1] + float(dy)]
                    else:
                        c1 = [float(params["to"][0]), float(params["to"][1])]
                    n_frames = min(max(10, int(round(float(params.get("duration", 1.8)) * self.fps))), max(0, total_frames - frames_written))
                    grab = bool(params.get("grab", True))
                    win_pt0 = QPoint(int(round(self.cursor_pos[0])), int(round(self.cursor_pos[1])))
                    vp_pt0 = vp.mapFromGlobal(self.h.window.mapToGlobal(win_pt0))
                    grab_scene = view.to_scene(QPointF(vp_pt0))

                    def _pan(_i: int, t: float) -> Any:
                        e = _ease_in_out(t)
                        cx = c0[0] + (c1[0] - c0[0]) * e
                        cy = c0[1] + (c1[1] - c0[1]) * e
                        view.set_camera([cx, cy], z0, rot, animate=False)
                        vp_pt = view.to_viewport(grab_scene)
                        win_pt = self.h.window.mapFromGlobal(vp.mapToGlobal(QPoint(int(round(vp_pt.x())), int(round(vp_pt.y())))))
                        self.cursor_pos = (
                            max(80.0, min(self.width - 80.0, float(win_pt.x()))),
                            max(80.0, min(self.height - 80.0, float(win_pt.y()))),
                        )
                        return self._grab_window_frame(live_tick=True)

                    write_step_frames(
                        n_frames,
                        render_fn=_pan,
                        ripple_frames=10 if grab else 0,
                        cursor_style="grab" if grab else "arrow",
                    )
                elif atype == "context_menu_search":
                    if params.get("clear_selection"):
                        self.run("select", clear=True)
                    dest = self._resolve_point(params.get("to"), params.get("widget"), params.get("node"))
                    move_cursor_smooth(dest, float(params.get("move_duration", 0.55)))
                    if "keycap" in params:
                        active_keycap = str(params["keycap"])
                        keycap_override_active = True
                        keycap_pulse_start = frames_written
                    if params.get("select_node"):
                        self.run("select", [params["select_node"]])
                    if bool(params.get("click_ripple", True)):
                        write_step_frames(
                            min(10, max(0, total_frames - frames_written)),
                            render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True),
                            ripple_frames=10,
                        )
                    view = self.view()
                    vp = view.viewport()
                    win_pt = QPoint(int(round(self.cursor_pos[0])), int(round(self.cursor_pos[1])))
                    global_pt = self.h.window.mapToGlobal(win_pt)
                    vp_pt = vp.mapFromGlobal(global_pt)
                    self.h.app.menu_scene_pos = view.to_scene(QPointF(vp_pt))
                    menu = self.h.app.menus.build("canvas", view)
                    menu.popup(global_pt)
                    active_menus.append(menu)
                    self.APP.processEvents()

                    def _anchor_menu() -> None:
                        mw = max(menu.width(), menu.sizeHint().width(), 280)
                        mh = max(menu.height(), menu.sizeHint().height(), 160)
                        lx = max(16, min(self.width - mw - 16, win_pt.x() + 4))
                        ly = max(16, min(self.height - mh - 16, win_pt.y() + 4))
                        if win_pt.y() + 4 + mh > self.height - 16:
                            ly = max(16, win_pt.y() - mh - 4)
                        menu.move(self.h.window.mapToGlobal(QPoint(lx, ly)))
                        self.APP.processEvents()

                    _anchor_menu()

                    open_hold = float(params.get("open_hold", 1.5))
                    n_open = min(max(4, int(round(open_hold * self.fps))), max(0, total_frames - frames_written))
                    if n_open > 0:
                        write_step_frames(n_open, render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True))

                    query = str(params.get("query", "crop"))
                    type_dur = float(params.get("type_duration", 1.1))
                    n_type = min(max(int(round(len(query) * 0.1 * self.fps)), int(round(type_dur * self.fps))), max(0, total_frames - frames_written))  # >= 0.1 s/char at any fps
                    if query and n_type > 0:
                        last_len = [0]

                        def _type_step(_i: int, t: float, q: str = query, m: Any = menu) -> Any:
                            cnt = max(1, min(len(q), int(math.ceil(t * len(q) + 1e-6))))
                            if cnt != last_len[0]:
                                last_len[0] = cnt
                                m.field.setText(q[:cnt])
                                m.adjustSize()
                                _anchor_menu()
                            return self._grab_window_frame(live_tick=True)

                        write_step_frames(n_type, render_fn=_type_step)

                    click_first = bool(params.get("click_first", False))
                    match_text = str(params.get("match_text", "")).strip().lower()
                    if click_first:
                        visible_acts = [a for a in menu.actions() if a.isVisible() and a.isEnabled() and a.text().strip()]
                        first_act = None
                        if match_text:
                            first_act = next((a for a in visible_acts if match_text in a.text().lower()), None)
                        if first_act is None and visible_acts:
                            first_act = visible_acts[0]
                        if first_act is not None:
                            ar = menu.actionGeometry(first_act)
                            act_pt = self.h.window.mapFromGlobal(menu.mapToGlobal(ar.center()))
                            move_cursor_smooth((float(act_pt.x()), float(act_pt.y())), 0.35)
                            menu.setActiveAction(first_act)
                            self.APP.processEvents()

                    result_hold = float(params.get("result_hold", 2.2))
                    n_res = min(max(4, int(round(result_hold * self.fps))), max(0, total_frames - frames_written))
                    if n_res > 0:
                        write_step_frames(
                            n_res,
                            render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True),
                            ripple_frames=min(8, n_res) if click_first else 0,
                        )

                    if "keycap" in params:
                        keycap_override_active = False
                        active_keycap = ""
                    menu.close()
                    if menu in active_menus:
                        active_menus.remove(menu)
                    self.h.app.menu_scene_pos = None
                    self.APP.processEvents()
                    if params.get("execute_action"):
                        self.run(
                            str(params["execute_action"]),
                            *list(params.get("execute_args", [])),
                            **dict(params.get("execute_kwargs", {})),
                        )
                        self.h.refresh()
                elif atype == "show_shortcuts_dialog":
                    from PySide6.QtWidgets import QDialog

                    if "keycap" in params:
                        active_keycap = str(params["keycap"])
                        keycap_override_active = True
                        keycap_pulse_start = frames_written
                    self.run("help.shortcuts")
                    self.APP.processEvents()
                    dlg = next(
                        (w for w in self.APP.topLevelWidgets() if isinstance(w, QDialog) and w is not self.h.window and w.isVisible()),
                        None,
                    )
                    if dlg is not None:
                        win_center = self.h.window.mapToGlobal(QPoint(self.width // 2, self.height // 2))
                        dlg.move(win_center.x() - dlg.width() // 2, win_center.y() - dlg.height() // 2)
                        self.APP.processEvents()
                    open_hold = float(params.get("open_hold", 1.6))
                    n_open = min(max(4, int(round(open_hold * self.fps))), max(0, total_frames - frames_written))
                    if n_open > 0:
                        write_step_frames(n_open, render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True))
                    query = str(params.get("query", ""))
                    if query and dlg is not None and hasattr(dlg, "editor"):
                        type_dur = float(params.get("type_duration", 1.2))
                        n_type = min(max(int(round(len(query) * 0.1 * self.fps)), int(round(type_dur * self.fps))), max(0, total_frames - frames_written))  # >= 0.1 s/char at any fps
                        last_len = [0]

                        def _type_dlg(_i: int, t: float, q: str = query, ed: Any = dlg.editor) -> Any:
                            cnt = max(1, min(len(q), int(math.ceil(t * len(q) + 1e-6))))
                            if cnt != last_len[0]:
                                last_len[0] = cnt
                                ed.search.setText(q[:cnt])
                                self.APP.processEvents()
                            return self._grab_window_frame(live_tick=True)

                        if n_type > 0:
                            write_step_frames(n_type, render_fn=_type_dlg)
                    res_hold = float(params.get("result_hold", 2.6))
                    n_res = min(max(4, int(round(res_hold * self.fps))), max(0, total_frames - frames_written))
                    if n_res > 0:
                        write_step_frames(n_res, render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True))
                    if dlg is not None:
                        dlg.close()
                        self.APP.processEvents()
                elif atype == "popup_panel":
                    panel_id = str(params["panel"])
                    if "keycap" in params:
                        active_keycap = str(params["keycap"])
                        keycap_override_active = True
                        keycap_pulse_start = frames_written
                    self.run(f"panels.popup.{panel_id}")
                    self.APP.processEvents()
                    dur_s = float(params.get("duration", 2.4))
                    n_pop = min(max(6, int(round(dur_s * self.fps))), max(0, total_frames - frames_written))
                    if n_pop > 0:
                        write_step_frames(n_pop, render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True))
                    for w in list(self.APP.topLevelWidgets()):
                        if w is not self.h.window and w.isVisible() and w.objectName() == "panelPopup":
                            w.close()
                    self.APP.processEvents()
                elif atype == "close_popups":
                    for w in list(self.APP.topLevelWidgets()):
                        if w is not self.h.window and w.isVisible():
                            w.close()
                    self.APP.processEvents()
                elif atype == "click_file_row":
                    from pixelref.builtins.file.panel import FileRow

                    board_name = str(params["board"])
                    files_sec = self._find_widget("files")
                    target_row = None
                    if files_sec is not None:
                        candidates = getattr(files_sec, "rows", None) or files_sec.findChildren(FileRow)
                        for row in candidates:
                            if row.isVisible() and Path(row.path).name == board_name:
                                target_row = row
                                break
                    if target_row is not None:
                        center_global = target_row.mapToGlobal(QPoint(target_row.width() // 2, target_row.height() // 2))
                        win_pt = self.h.window.mapFromGlobal(center_global)
                        move_cursor_smooth((float(win_pt.x()), float(win_pt.y())), float(params.get("move_duration", 0.55)))
                        if "keycap" in params:
                            active_keycap = str(params["keycap"])
                            keycap_override_active = True
                            keycap_pulse_start = frames_written
                        write_step_frames(
                            min(10, max(0, total_frames - frames_written)),
                            render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True),
                            ripple_frames=10,
                        )
                        self.run("file.switch_to", target_row.path)
                        self.run("navigation.frame_all")
                        self.h.refresh()
                elif atype == "file_row_set_color":
                    from PySide6.QtWidgets import QMenu
                    from pixelref.builtins.file.panel import FileRow, PALETTE, _swatch_icon

                    board_name = str(params["board"])
                    color_name = str(params.get("color", "blue"))
                    files_sec = self._find_widget("files")
                    target_row = None
                    if files_sec is not None:
                        candidates = getattr(files_sec, "rows", None) or files_sec.findChildren(FileRow)
                        for row in candidates:
                            if row.isVisible() and Path(row.path).name == board_name:
                                target_row = row
                                break
                    if target_row is not None:
                        row_left_global = target_row.mapToGlobal(QPoint(0, target_row.height() // 2))
                        row_center_global = target_row.mapToGlobal(QPoint(target_row.width() // 2, target_row.height() // 2))
                        row_center_win = self.h.window.mapFromGlobal(row_center_global)
                        move_cursor_smooth(
                            (float(row_center_win.x()), float(row_center_win.y())),
                            float(params.get("move_duration", 0.45)),
                        )
                        if "keycap" in params:
                            active_keycap = str(params["keycap"])
                            keycap_override_active = True
                            keycap_pulse_start = frames_written
                        write_step_frames(
                            min(10, max(0, total_frames - frames_written)),
                            render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True),
                            ripple_frames=10,
                        )

                        menu = QMenu(self.h.window)
                        menu.setStyleSheet(self.h.app.stylesheet)
                        menu.addAction("Open in New Window")
                        menu.addAction("Reveal in Explorer")
                        menu.addAction("Copy Path")
                        menu.addSeparator()
                        set_col_act = menu.addAction("Set Colour\t›")
                        colours = QMenu(self.h.window)
                        colours.setStyleSheet(self.h.app.stylesheet)
                        target_act = None
                        for cname, swatch in PALETTE.items():
                            act_c = colours.addAction(_swatch_icon(swatch), cname.title())
                            act_c.setCheckable(True)
                            act_c.setChecked(cname == target_row.color_name)
                            if cname == color_name:
                                target_act = act_c
                        rem = menu.addAction("Remove Colour")
                        rem.setEnabled(bool(target_row.color_name))
                        menu.addSeparator()
                        menu.addAction("Close")
                        menu.addAction("Close Others")
                        menu.addAction("Close All")

                        menu.adjustSize()
                        menu_sz = menu.sizeHint()
                        win_tl = self.h.window.mapToGlobal(QPoint(0, 0))
                        files_rect = self._find_widget_rect("files")
                        row_left_win = self.h.window.mapFromGlobal(row_left_global)
                        anchor_x = int(files_rect.left()) if files_rect is not None else row_left_win.x()
                        mx = max(12, min(self.width - menu_sz.width() - 12, anchor_x - menu_sz.width() - 8))
                        my = max(12, min(self.height - menu_sz.height() - 12, row_center_win.y() - menu_sz.height() // 2))
                        menu_pos = QPoint(win_tl.x() + mx, win_tl.y() + my)
                        menu.popup(menu_pos)
                        menu.move(menu_pos)
                        active_menus.append(menu)
                        self.APP.processEvents()

                        menu_hold = float(params.get("menu_hold", 0.7))
                        n_m1 = min(max(4, int(round(menu_hold * 0.45 * self.fps))), max(0, total_frames - frames_written))
                        if n_m1 > 0:
                            write_step_frames(n_m1, render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True))

                        set_col_rect = menu.actionGeometry(set_col_act)
                        sc_win = self.h.window.mapFromGlobal(menu.mapToGlobal(set_col_rect.center()))
                        move_cursor_smooth((float(sc_win.x()), float(sc_win.y())), 0.25)
                        menu.setActiveAction(set_col_act)
                        self.APP.processEvents()

                        n_m2 = min(max(4, int(round(menu_hold * 0.55 * self.fps))), max(0, total_frames - frames_written))
                        if n_m2 > 0:
                            write_step_frames(n_m2, render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True))

                        colours.adjustSize()
                        sub_sz = colours.sizeHint()
                        sx = max(12, min(self.width - sub_sz.width() - 12, mx - sub_sz.width() - 4))
                        sy = max(12, min(self.height - sub_sz.height() - 12, my + set_col_rect.top()))
                        sub_pos = QPoint(win_tl.x() + sx, win_tl.y() + sy)
                        colours.popup(sub_pos)
                        colours.move(sub_pos)
                        active_menus.append(colours)
                        self.APP.processEvents()

                        if target_act is not None:
                            t_rect = colours.actionGeometry(target_act)
                            t_win = self.h.window.mapFromGlobal(colours.mapToGlobal(t_rect.center()))
                            move_cursor_smooth((float(t_win.x()), float(t_win.y())), 0.25)
                            colours.setActiveAction(target_act)
                            self.APP.processEvents()

                        sub_hold = float(params.get("submenu_hold", 0.9))
                        n_sub = min(max(4, int(round(sub_hold * self.fps))), max(0, total_frames - frames_written))
                        if n_sub > 0:
                            write_step_frames(n_sub, render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True))

                        write_step_frames(
                            min(8, max(0, total_frames - frames_written)),
                            render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True),
                            ripple_frames=8,
                        )
                        for m in (colours, menu):
                            m.close()
                            if m in active_menus:
                                active_menus.remove(m)
                        self.APP.processEvents()
                        target_row.color_requested.emit(target_row.path, color_name)
                        self.h.refresh()
                elif atype == "marquee_select":
                    nodes = list(params.get("nodes", []))
                    if nodes:
                        self.run("select", clear=True)
                        self.h.app.canvas.refresh(force=True)
                        self.APP.processEvents()
                        rects = [r for r in (self._find_node_rect(n) for n in nodes) if r is not None]
                        if rects:
                            pad = float(params.get("pad", 42.0))
                            min_x = min(r.left() for r in rects) - pad
                            min_y = min(r.top() for r in rects) - pad
                            max_x = max(r.right() for r in rects) + pad
                            max_y = max(r.bottom() for r in rects) + pad
                            view = self.view()
                            vp = view.viewport()
                            win_start = (float(min_x), float(min_y))
                            win_end = (float(max_x), float(max_y))
                            move_cursor_smooth(win_start, float(params.get("move_duration", 0.45)))

                            def _win_to_vp(wx: float, wy: float) -> tuple[QPointF, QPointF]:
                                g = self.h.window.mapToGlobal(QPoint(int(round(wx)), int(round(wy))))
                                l = vp.mapFromGlobal(g)
                                return QPointF(l), QPointF(g)

                            lp0, gp0 = _win_to_vp(*win_start)
                            self.APP.sendEvent(
                                vp,
                                QMouseEvent(QEvent.MouseButtonPress, lp0, gp0, Qt.LeftButton, Qt.LeftButton, Qt.NoModifier),
                            )
                            self.APP.processEvents()

                            dur_s = float(params.get("duration", 1.4))
                            n_drag = min(max(10, int(round(dur_s * self.fps))), max(0, total_frames - frames_written))

                            def _drag_box(_i: int, t: float) -> Any:
                                e = _ease_in_out(t)
                                cx_m = win_start[0] + (win_end[0] - win_start[0]) * e
                                cy_m = win_start[1] + (win_end[1] - win_start[1]) * e
                                self.cursor_pos = (cx_m, cy_m)
                                lp_m, gp_m = _win_to_vp(cx_m, cy_m)
                                self.APP.sendEvent(
                                    vp,
                                    QMouseEvent(QEvent.MouseMove, lp_m, gp_m, Qt.NoButton, Qt.LeftButton, Qt.NoModifier),
                                )
                                self.APP.processEvents()
                                return self._grab_window_frame(live_tick=True)

                            write_step_frames(n_drag, render_fn=_drag_box, cursor_style="arrow")
                            lp1, gp1 = _win_to_vp(*win_end)
                            self.APP.sendEvent(
                                vp,
                                QMouseEvent(QEvent.MouseButtonRelease, lp1, gp1, Qt.LeftButton, Qt.NoButton, Qt.NoModifier),
                            )
                            self.h.app.canvas.refresh(force=True)
                            self.APP.processEvents()
                elif atype == "duplicate_node":
                    src = str(params["source"])
                    target_name = str(params.get("name", ""))
                    self.run("select", [src])
                    self.h.refresh()
                    self.APP.processEvents()
                    if bool(params.get("move_cursor_to_source", True)):
                        move_cursor_smooth(self._resolve_point(node=src), 0.25)
                    key_label = str(params.get("keycap", "Ctrl + D"))
                    if key_label:
                        active_keycap = key_label
                        keycap_override_active = True
                        keycap_pulse_start = frames_written
                    copies = self.run("clipboard.duplicate", [src])
                    dup = copies[0] if copies else ""
                    if dup and target_name and dup != target_name:
                        self.run("rename", dup, target_name)
                        dup = target_name
                    if dup:
                        self.run("select", [dup])
                        self.h.refresh()
                        self.APP.processEvents()
                        n_pop = min(max(3, int(round(0.18 * self.fps))), max(0, total_frames - frames_written))
                        if n_pop > 0:
                            write_step_frames(
                                n_pop,
                                render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True),
                                ripple_frames=min(6, n_pop),
                            )
                        move_to = params.get("move_to")
                        if move_to is not None:
                            t0 = list(self.h.session.scene.get_node(dup).attrs.get("translate", [0.0, 0.0]))
                            tx, ty = float(move_to[0]), float(move_to[1])
                            dx_m, dy_m = tx - float(t0[0]), ty - float(t0[1])
                            m_dur = float(params.get("move_duration", 0.45))
                            n_mv = min(max(6, int(round(m_dur * self.fps))), max(0, total_frames - frames_written))
                            with self.h.session.undo.chunk("Move"):
                                def _move_dup(_i: int, t: float, dn=dup, base=t0, ddx=dx_m, ddy=dy_m) -> Any:
                                    e = _ease_in_out(t)
                                    self.h.session.scene.set_attr(dn, "translate", [float(base[0]) + ddx * e, float(base[1]) + ddy * e])
                                    self.h.app.canvas.refresh(force=True)
                                    self.APP.processEvents()
                                    self.cursor_pos = self._resolve_point(node=dn)
                                    return self._grab_window_frame(live_tick=True)

                                if n_mv > 0:
                                    write_step_frames(n_mv, render_fn=_move_dup, cursor_style="grab")
                        if key_label:
                            keycap_override_active = False
                            active_keycap = ""
                        if "target_width" in params and params["target_width"] is not None:
                            item_d = self.h.app.canvas.item(dup)
                            s0 = list(self.h.session.scene.get_node(dup).attrs.get("scale", [1.0, 1.0]))
                            cur_w = (item_d.content_rect().width() * float(s0[0])) if item_d is not None else float(params["target_width"])
                            factor = float(params["target_width"]) / max(1.0, float(cur_w))
                            move_cursor_smooth(node_corner_win(dup, "br", 0.0), 0.25)
                            r_dur = float(params.get("resize_duration", 0.85))
                            n_rz = min(max(8, int(round(r_dur * self.fps))), max(0, total_frames - frames_written))
                            with self.h.session.undo.chunk("Scale"):
                                def _resize_dup(_i: int, t: float, dn=dup, base_s=s0, f=factor) -> Any:
                                    k = 1.0 + (f - 1.0) * _ease_in_out(t)
                                    self.h.session.scene.set_attr(dn, "scale", [float(base_s[0]) * k, float(base_s[1]) * k])
                                    self.h.app.canvas.refresh(force=True)
                                    self.APP.processEvents()
                                    self.cursor_pos = node_corner_win(dn, "br", 0.0)
                                    return self._grab_window_frame(live_tick=True)

                                if n_rz > 0:
                                    write_step_frames(n_rz, render_fn=_resize_dup, cursor_style="grab")
                        if bool(params.get("settle", True)):
                            self.run("backdrops.settle", [dup])
                            self.h.refresh()
                            self.APP.processEvents()
                    elif key_label:
                        keycap_override_active = False
                        active_keycap = ""
                elif atype == "smooth_move":
                    nodes = list(params.get("nodes") or ([params["node"]] if "node" in params else []))
                    if nodes:
                        onto_node = params.get("onto_node")
                        if onto_node:
                            r_src = self.h.session.world_bounds(nodes[0])
                            r_dst = self.h.session.world_bounds(str(onto_node))
                            if r_src is not None and r_dst is not None:
                                src_cx, src_cy = r_src[0] + r_src[2] * 0.5, r_src[1] + r_src[3] * 0.5
                                dst_cx, dst_cy = r_dst[0] + r_dst[2] * 0.5, r_dst[1] + r_dst[3] * 0.5
                                ox, oy = [float(v) for v in params.get("offset", [0.0, 0.0])]
                                dx, dy = (dst_cx + ox) - src_cx, (dst_cy + oy) - src_cy
                            else:
                                dx, dy = [float(v) for v in params.get("delta", [0.0, 0.0])]
                        else:
                            dx, dy = [float(v) for v in params.get("delta", [0.0, 0.0])]
                        dur_s = float(params.get("duration", 1.2))
                        self.run("select", nodes)
                        self.h.app.canvas.refresh(force=True)
                        self.APP.processEvents()
                        if params.get("move_cursor", True):
                            move_cursor_smooth(self._resolve_point(node=nodes[0]), 0.45)
                        t0_map = {
                            n: list(self.h.session.scene.get_node(n).attrs.get("translate", [0.0, 0.0]))
                            for n in nodes
                        }
                        n_frames = min(max(8, int(round(dur_s * self.fps))), max(0, total_frames - frames_written))
                        with self.h.session.undo.chunk("Move"):
                            def _move_nodes(_i: int, t: float) -> Any:
                                e = _ease_in_out(t)
                                for n in nodes:
                                    t0 = t0_map[n]
                                    self.h.session.scene.set_attr(n, "translate", [t0[0] + dx * e, t0[1] + dy * e])
                                self.h.app.canvas.refresh(force=True)
                                self.APP.processEvents()
                                self.cursor_pos = self._resolve_point(node=nodes[0])
                                return self._grab_window_frame(live_tick=True)

                            write_step_frames(n_frames, render_fn=_move_nodes, cursor_style="grab")
                elif atype == "smooth_scale":
                    node = params["node"]
                    factor = float(params.get("factor", 1.38))
                    dur_s = float(params.get("duration", 1.4))
                    self.run("select", [node])
                    self.h.app.canvas.refresh(force=True)
                    self.APP.processEvents()
                    move_cursor_smooth(node_corner_win(node, "br", 0.0), 0.5)
                    s0 = list(self.h.session.scene.get_node(node).attrs.get("scale", [1.0, 1.0]))
                    n_frames = min(max(8, int(round(dur_s * self.fps))), max(0, total_frames - frames_written))
                    with self.h.session.undo.chunk("Scale"):
                        def _scale_node(_i: int, t: float) -> Any:
                            k = 1.0 + (factor - 1.0) * _ease_in_out(t)
                            self.h.session.scene.set_attr(node, "scale", [s0[0] * k, s0[1] * k])
                            self.h.app.canvas.refresh(force=True)
                            self.APP.processEvents()
                            self.cursor_pos = node_corner_win(node, "br", 0.0)
                            return self._grab_window_frame(live_tick=True)

                        write_step_frames(n_frames, render_fn=_scale_node, cursor_style="grab")
                elif atype == "smooth_rotate":
                    from pixelref.plugin_api import xform

                    node = params["node"]
                    dur_s = float(params.get("duration", 1.3))
                    move_cur = bool(params.get("move_cursor", True))
                    self.run("select", [node])
                    self.h.app.canvas.refresh(force=True)
                    self.APP.processEvents()

                    scene = self.h.session.scene
                    nd = scene.get_node(node)
                    r0 = float(nd.attrs.get("rotate", 0.0))
                    delta_deg = float(params["delta"]) if "delta" in params else (float(params.get("to_angle", 0.0)) - r0)
                    t_api = self.h.session.services.get("transform")
                    center = t_api.content_center(node) if t_api is not None else None
                    w0 = xform.world_matrix(scene, node)
                    inv_p = xform.parent_world_matrix(scene, nd.parent).inverted()

                    if move_cur:
                        move_cursor_smooth(node_corner_win(node, "tr", 18.0), 0.5)
                    n_frames = min(max(6, int(round(dur_s * self.fps))), max(0, total_frames - frames_written))
                    with self.h.session.undo.chunk("Rotate"):
                        def _rotate_node(_i: int, t: float) -> Any:
                            d_ang = delta_deg * _ease_in_out(t)
                            if center is not None and inv_p is not None:
                                delta_m = xform.rotated_about(center[0], center[1], d_ang)
                                scene.set_attrs(node, xform.attrs_for_matrix(w0 @ delta_m @ inv_p, nd.attrs))
                            else:
                                scene.set_attr(node, "rotate", r0 + d_ang)
                            self.h.app.canvas.refresh(force=True)
                            self.APP.processEvents()
                            if move_cur:
                                self.cursor_pos = node_corner_win(node, "tr", 18.0)
                            return self._grab_window_frame(live_tick=True)

                        write_step_frames(
                            n_frames,
                            render_fn=_rotate_node,
                            cursor_style="rotate" if move_cur else "arrow",
                        )
                elif atype == "flip_feedback":
                    node = params["node"]
                    axis = str(params.get("axis", "h"))
                    dur_s = float(params.get("duration", 0.7))
                    if "keycap" in params:
                        active_keycap = str(params["keycap"])
                        keycap_override_active = True
                        keycap_pulse_start = frames_written
                    self.run("select", [node])
                    self.h.app.canvas.refresh(force=True)
                    self.APP.processEvents()
                    self.run("transform.flip_h" if axis == "h" else "transform.flip_v")
                    self.h.refresh()
                    frect = self._find_node_rect(node)
                    n_fb = min(max(6, int(round(dur_s * self.fps))), max(0, total_frames - frames_written))
                    if n_fb > 0 and frect is not None:
                        fe: dict[str, Any] = {"rect": frect, "axis": axis, "t": 0.0}

                        def _flip_frame(_i: int, t: float, f: dict[str, Any] = fe) -> Any:
                            f["t"] = t
                            return self._grab_window_frame(live_tick=True)

                        write_step_frames(n_fb, render_fn=_flip_frame, flip_effect=fe)
                elif atype == "smooth_crop":
                    node = params["node"]
                    target_rect = [float(v) for v in params["rect"]]
                    dur_s = float(params.get("duration", 2.2))
                    open_hold = float(params.get("open_hold", 0.7))
                    commit_hold = float(params.get("commit_hold", 0.6))
                    self.run("select", [node])
                    self.h.app.canvas.refresh(force=True)
                    self.APP.processEvents()

                    self.run("crop.start")
                    self.APP.processEvents()
                    tool = self.h.app.tools.active
                    item = self.h.app.canvas.item(node)
                    if tool is None or getattr(tool, "id", "") != "crop" or item is None:
                        raise RuntimeError("Failed to activate pixelRef CropTool for smooth_crop")

                    full = item.full_rect()
                    full_w, full_h = float(full.width()), float(full.height())
                    tx, ty, tw, th = target_rect

                    n_open = min(max(4, int(round(open_hold * self.fps))), max(0, total_frames - frames_written))
                    if n_open > 0:
                        write_step_frames(n_open, render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True))

                    # Phase 1: drag top-left crop handle inward
                    move_cursor_smooth(crop_local_to_win(item, 0.0, 0.0), 0.4)
                    n_p1 = min(max(8, int(round(dur_s * 0.45 * self.fps))), max(0, total_frames - frames_written))

                    def _crop_tl(_i: int, t: float) -> Any:
                        e = _ease_in_out(t)
                        rx = tx * e
                        ry = ty * e
                        tool._set_box(QRectF(rx, ry, full_w - rx, full_h - ry))
                        tool._box_status()
                        self.h.app.update_views()
                        self.APP.processEvents()
                        self.cursor_pos = crop_local_to_win(item, rx, ry)
                        return self._grab_window_frame(live_tick=True)

                    if n_p1 > 0:
                        write_step_frames(n_p1, render_fn=_crop_tl, cursor_style="grab")

                    # Phase 2: drag bottom-right crop handle inward onto target face
                    move_cursor_smooth(crop_local_to_win(item, full_w, full_h), 0.35)
                    n_p2 = min(max(8, int(round(dur_s * 0.55 * self.fps))), max(0, total_frames - frames_written))

                    def _crop_br(_i: int, t: float) -> Any:
                        e = _ease_in_out(t)
                        brx = full_w + (tx + tw - full_w) * e
                        bry = full_h + (ty + th - full_h) * e
                        tool._set_box(QRectF(tx, ty, max(4.0, brx - tx), max(4.0, bry - ty)))
                        tool._box_status()
                        self.h.app.update_views()
                        self.APP.processEvents()
                        self.cursor_pos = crop_local_to_win(item, brx, bry)
                        return self._grab_window_frame(live_tick=True)

                    if n_p2 > 0:
                        write_step_frames(n_p2, render_fn=_crop_br, cursor_style="grab")

                    n_hold = min(max(4, int(round(commit_hold * self.fps))), max(0, total_frames - frames_written))
                    if n_hold > 0:
                        write_step_frames(n_hold, render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True))

                    active_keycap = "Enter"
                    keycap_override_active = True
                    keycap_pulse_start = frames_written
                    tool.finish(apply=True)
                    self.h.refresh()
                elif atype == "drag_locked_attempt":
                    node = params["node"]
                    dx, dy = [float(v) for v in params.get("delta", [90.0, -35.0])]
                    dur_s = float(params.get("duration", 1.8))
                    badge_text = str(params.get("label", "Locked!"))
                    rect = self._find_node_rect(node)
                    start_pt = (rect.center().x(), rect.center().y()) if rect is not None else self.cursor_pos
                    move_cursor_smooth(start_pt, 0.45)
                    n_try = min(max(10, int(round(dur_s * self.fps))), max(0, total_frames - frames_written))
                    badge: dict[str, Any] = {"pos": start_pt, "text": badge_text, "t": 0.0}

                    def _tug(_i: int, t: float, s: tuple[float, float] = start_pt) -> Any:
                        # Tug outward then snap cursor back while locked picture stays frozen
                        pull = math.sin(t * math.pi)
                        self.cursor_pos = (s[0] + dx * pull, s[1] + dy * pull)
                        badge["pos"] = self.cursor_pos
                        badge["t"] = t
                        return self._grab_window_frame(live_tick=True)

                    write_step_frames(n_try, render_fn=_tug, cursor_style="grab", lock_badge=badge)
                elif atype == "ensure_inspector":
                    if self.h.app.panels.hidden_all:
                        self.h.app.panels.hidden_all = False
                        self.h.app.panels.update()
                    if params.get("solo", False):
                        for pid in list(self.h.app.panels.types):
                            if pid != "inspector":
                                self.h.app.panels.set_mode(pid, "hidden")
                    if "panel_width" in params:
                        self.h.app.panels.set_width(int(params["panel_width"]))
                    self.h.app.panels.set_mode("inspector", "docked")
                    if "select" in params:
                        sel = params["select"]
                        if sel is None or sel == []:
                            self.run("select", clear=True)
                        else:
                            nodes = [sel] if isinstance(sel, str) else list(sel)
                            self.run("select", nodes)
                    self.h.refresh()
                    self.APP.processEvents()
                    sec_key = str(params.get("section", ""))
                    panel = self.h.app.panels.mains.get("inspector") if hasattr(self.h.app, "panels") else None
                    if panel is not None:
                        if sec_key and hasattr(panel, "section"):
                            sec = panel.section(sec_key)
                            self.APP.processEvents()
                            if sec_key == "exr_view" and sec is not None:
                                for fld in (getattr(sec, "exposure", None), getattr(sec, "gamma", None)):
                                    if fld is not None and hasattr(fld, "setAlignment"):
                                        fld.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
                            if sec is not None and hasattr(panel, "scroll"):
                                panel.scroll.ensureWidgetVisible(sec, 0, 16)
                                panel.scroll.horizontalScrollBar().setValue(0)
                                self.APP.processEvents()
                    if bool(params.get("frame_all", False)):
                        self._frame_board(
                            None,
                            zoom_scale=float(params.get("frame_zoom_scale", 1.0)),
                            tab_padding=bool(params.get("tab_padding", False)),
                        )
                    hold_s = float(params.get("duration", 0.6))
                    n_h = min(max(1, int(round(hold_s * self.fps))), max(0, total_frames - frames_written)) if hold_s > 0 else 0
                    insp_key = str(params.get("keycap", "")).strip()
                    if insp_key and n_h > 0:
                        active_keycap = insp_key
                        keycap_override_active = True
                        keycap_pulse_start = frames_written
                    if n_h > 0:
                        write_step_frames(n_h, render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True))
                    if insp_key and n_h > 0:
                        keycap_override_active = False
                        active_keycap = ""
                elif atype == "set_exr_view":
                    node = str(params["node"])
                    self.run("select", [node])
                    self.h.refresh()
                    self.APP.processEvents()
                    panel = self.h.app.panels.mains.get("inspector") if hasattr(self.h.app, "panels") else None
                    exr_sec = panel.section("exr_view") if panel is not None and hasattr(panel, "section") else None
                    exp_w = getattr(exr_sec, "exposure", None) if exr_sec is not None else None
                    if params.get("move_to_inspector", False):
                        if exp_w is not None:
                            move_cursor_smooth(self._widget_win_center(exp_w), 0.30)
                        else:
                            sec_rect = self._find_widget_rect("inspector")
                            if sec_rect is not None:
                                move_cursor_smooth((sec_rect.center().x(), sec_rect.top() + 260.0), 0.35)
                    elif params.get("move_to_node", False):
                        rect = self._find_node_rect(node)
                        if rect is not None:
                            move_cursor_smooth((rect.center().x(), rect.center().y()), 0.45)
                    if "keycap" in params:
                        active_keycap = str(params["keycap"])
                        keycap_override_active = True
                        keycap_pulse_start = frames_written
                    view_kwargs = {k: params[k] for k in ("layer", "channel", "colorspace", "exposure", "gamma") if k in params}
                    if view_kwargs:
                        self.run("exr.set_view", [node], **view_kwargs)
                    self.h.refresh()
                    self.APP.processEvents()
                    if panel is not None and exr_sec is not None and hasattr(panel, "scroll"):
                        if exp_w is not None:
                            panel.scroll.ensureWidgetVisible(exp_w, 0, 20)
                        else:
                            panel.scroll.ensureWidgetVisible(exr_sec, 0, 16)
                        panel.scroll.horizontalScrollBar().setValue(0)
                    self.APP.processEvents()
                    prev_spot, prev_lbl = spotlight_rect, spotlight_label
                    if "label" in params and exp_w is not None:
                        wtl = self.h.window.mapFromGlobal(exp_w.mapToGlobal(QPoint(0, 0)))
                        sw = min(float(exp_w.width()), max(40.0, self.width - wtl.x() - 18.0))
                        spotlight_rect = QRectF(wtl.x(), wtl.y(), sw, exp_w.height())
                        spotlight_label = str(params["label"])
                    hold_s = float(params.get("duration", 1.2))
                    n_h = min(max(4, int(round(hold_s * self.fps))), max(0, total_frames - frames_written))
                    if n_h > 0:
                        write_step_frames(n_h, render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True), ripple_frames=min(6, n_h))
                    spotlight_rect, spotlight_label = prev_spot, prev_lbl
                elif atype == "show_make_template":
                    from pixelref.builtins.templates.ui import MakeTemplateDialog
                    from PySide6.QtWidgets import QAbstractButton, QScrollArea

                    area = str(params.get("area", ""))
                    if not area:
                        areas = [n.name for n in self.h.session.scene.iter_nodes() if n.node_type == "render_area"]
                        area = areas[0] if areas else ""
                    ui_ctx = self.h.app.session.plugins.records["templates"].ui_context
                    if area and ui_ctx is not None:
                        dlg = MakeTemplateDialog(ui_ctx, area)
                        set_fields = params.get("set_fields") or {}
                        animate_fields = bool(params.get("animate_fields", False))
                        if isinstance(set_fields, dict) and set_fields and not animate_fields:
                            for r in dlg.rows:
                                node_id = r.get("node")
                                if node_id in set_fields:
                                    r["check"].setChecked(True)
                                    r["field"].setText(str(set_fields[node_id]))
                            dlg.validate()
                        dlg.resize(int(params.get("width", 880)), int(params.get("height", 600)))
                        win_tl = self.h.window.mapToGlobal(QPoint(0, 0))
                        dx = int((self.width - dlg.width()) // 2)
                        dy = int((self.height - dlg.height()) // 2)
                        dlg.move(win_tl.x() + dx, win_tl.y() + dy)
                        dlg.show()
                        dlg.raise_()
                        self.APP.processEvents()
                        move_cursor_smooth((float(dx + 240), float(dy + 130)), 0.4)
                        hold_1 = float(params.get("open_hold", 1.2 if animate_fields else 1.8))
                        n_1 = min(max(4, int(round(hold_1 * self.fps))), max(0, total_frames - frames_written))
                        if n_1 > 0:
                            write_step_frames(n_1, render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True))
                        if isinstance(set_fields, dict) and set_fields and animate_fields:
                            scroller = dlg.findChild(QScrollArea)
                            if bool(params.get("untick_others", False)):
                                for r in dlg.rows:
                                    if frames_written >= total_frames:
                                        break
                                    if r.get("node") in set_fields or r.get("check") is None or not r["check"].isChecked():
                                        continue
                                    if scroller is not None:
                                        scroller.ensureWidgetVisible(r["check"])
                                        self.APP.processEvents()
                                    move_cursor_smooth(self._widget_win_center(r["check"]), 0.24)
                                    r["check"].setChecked(False)
                                    dlg.validate()
                                    self.APP.processEvents()
                                    n_un = min(5, max(0, total_frames - frames_written))
                                    if n_un > 0:
                                        write_step_frames(n_un, render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True), ripple_frames=min(5, n_un))
                            brisk = len(set_fields) >= 3
                            move_dur = 0.24 if brisk else 0.30
                            type_mult = 1 if brisk else 2
                            min_type = 8 if brisk else 10
                            for node_id, field_name in set_fields.items():
                                if frames_written >= total_frames:
                                    break
                                row = next((r for r in dlg.rows if r.get("node") == node_id), None)
                                if row is None:
                                    continue
                                if not row["check"].isChecked():
                                    if scroller is not None:
                                        scroller.ensureWidgetVisible(row["check"])
                                        self.APP.processEvents()
                                    move_cursor_smooth(self._widget_win_center(row["check"]), move_dur)
                                    row["check"].setChecked(True)
                                    dlg.validate()
                                    self.APP.processEvents()
                                    n_ck = min(6, max(0, total_frames - frames_written))
                                    if n_ck > 0:
                                        write_step_frames(n_ck, render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True), ripple_frames=min(6, n_ck))
                                if scroller is not None:
                                    scroller.ensureWidgetVisible(row["field"])
                                    self.APP.processEvents()
                                move_cursor_smooth(self._widget_win_center(row["field"]), move_dur)
                                text_val = str(field_name)
                                n_tp = min(max(len(text_val) * type_mult, min_type), max(0, total_frames - frames_written))
                                last_c = [-1]

                                def _type_tmpl(_i: int, t: float, fw=row["field"], tv=text_val) -> Any:
                                    cnt = max(1, min(len(tv), int(math.ceil(t * len(tv) + 1e-6))))
                                    if cnt != last_c[0]:
                                        last_c[0] = cnt
                                        fw.setText(tv[:cnt])
                                        dlg.validate()
                                        self.APP.processEvents()
                                    return self._grab_window_frame(live_tick=True)

                                if n_tp > 0:
                                    write_step_frames(n_tp, render_fn=_type_tmpl, cursor_style="ibeam")
                        highlight_unticked = params.get("highlight_unticked") or []
                        if highlight_unticked and frames_written < total_frames:
                            scroller = dlg.findChild(QScrollArea)
                            unticked_hold_s = float(params.get("unticked_hold", 1.2))
                            for node_id in highlight_unticked:
                                if frames_written >= total_frames:
                                    break
                                r_ut = next((r for r in dlg.rows if r.get("node") == node_id), None)
                                if r_ut is None or r_ut.get("check") is None:
                                    continue
                                if scroller is not None:
                                    scroller.ensureWidgetVisible(r_ut["check"])
                                    self.APP.processEvents()
                                move_cursor_smooth(self._widget_win_center(r_ut["check"]), 0.4)
                                n_ut = min(max(4, int(round(unticked_hold_s * self.fps))), max(0, total_frames - frames_written))
                                if n_ut > 0:
                                    write_step_frames(n_ut, render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True))
                        if bool(params.get("tour_rows", False)):
                            scroller = dlg.findChild(QScrollArea)
                            slot_rows = [r for r in dlg.rows if r.get("check") is not None and r["check"].isChecked()]
                            static_rows = [r for r in dlg.rows if r.get("check") is not None and not r["check"].isChecked()]
                            for idx_r, r in enumerate(slot_rows[:3]):
                                if frames_written >= total_frames:
                                    break
                                if scroller is not None:
                                    scroller.ensureWidgetVisible(r["field"])
                                    self.APP.processEvents()
                                move_cursor_smooth(self._widget_win_center(r["field"]), 0.45)
                                if idx_r == 0:
                                    spotlight_rect = self._find_widget_rect_obj(r["field"]) if False else None
                                write_step_frames(min(18, max(0, total_frames - frames_written)), render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True))
                            if static_rows and frames_written < total_frames:
                                sr = static_rows[0]
                                if scroller is not None:
                                    scroller.ensureWidgetVisible(sr["check"])
                                    self.APP.processEvents()
                                move_cursor_smooth(self._widget_win_center(sr["check"]), 0.55)
                                write_step_frames(min(30, max(0, total_frames - frames_written)), render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True))
                            pick_btn = next(
                                (b for b in dlg.findChildren(QAbstractButton) if "Pick Words" in b.text()),
                                None,
                            )
                            if pick_btn is not None and frames_written < total_frames:
                                if scroller is not None:
                                    scroller.ensureWidgetVisible(pick_btn)
                                    self.APP.processEvents()
                                move_cursor_smooth(self._widget_win_center(pick_btn), 0.65)
                                write_step_frames(min(48, max(0, total_frames - frames_written)), render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True), ripple_frames=10)
                        ok_btn = getattr(dlg, "ok", None)
                        ok_dest = self._widget_win_center(ok_btn) if ok_btn is not None else (float(dx + dlg.width() - 120), float(dy + dlg.height() - 32))
                        move_cursor_smooth(ok_dest, 0.45)
                        hold_2 = float(params.get("confirm_hold", 1.0))
                        n_2 = min(max(4, int(round(hold_2 * self.fps))), max(0, total_frames - frames_written))
                        if n_2 > 0:
                            write_step_frames(n_2, render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True), ripple_frames=8)
                        if bool(params.get("apply", False)):
                            dlg._accept()
                            self.h.refresh()
                            self.APP.processEvents()
                        dlg.close()
                        dlg.deleteLater()
                        self.APP.processEvents()
                        if bool(params.get("apply", False)):
                            after_hold = float(params.get("after_hold", 1.8))
                            n_after = min(max(4, int(round(after_hold * self.fps))), max(0, total_frames - frames_written))
                            if n_after > 0:
                                write_step_frames(n_after, render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True))
                elif atype == "show_fill_template":
                    self.run("templates.fill_form")
                    self.APP.processEvents()
                    from pixelref.builtins.templates.ui import FillForm

                    dlg = next((w for w in self.APP.topLevelWidgets() if isinstance(w, FillForm) and w.isVisible()), None)
                    if dlg is not None:
                        dlg.resize(int(params.get("width", 660)), int(params.get("height", 680)))
                        win_tl = self.h.window.mapToGlobal(QPoint(0, 0))
                        dx = self.width - dlg.width() - 32
                        dy = 84
                        dlg.move(win_tl.x() + dx, win_tl.y() + dy)
                        dlg.sync(force=True)
                        self.APP.sendPostedEvents(None, 52)  # flush DeferredDelete from previous board's FillForm
                        self.APP.processEvents()
                        move_cursor_smooth((float(dx + 220), float(dy + 140)), 0.45)
                        open_hold = float(params.get("open_hold", 1.2))
                        n_open = min(max(4, int(round(open_hold * self.fps))), max(0, total_frames - frames_written))
                        if n_open > 0:
                            write_step_frames(n_open, render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True))
                        for step in params.get("steps", []):
                            if frames_written >= total_frames:
                                break
                            if "wait_until" in step:
                                wait_until_time(float(step["wait_until"]))
                            if "type_fields" in step:
                                from PySide6.QtWidgets import QScrollArea

                                scroller = dlg.findChild(QScrollArea)
                                for fname, fval in step["type_fields"].items():
                                    if frames_written >= total_frames:
                                        break
                                    row_w = dlg.rows.get(fname)
                                    edit_w = row_w.get("edit") if row_w else None
                                    if edit_w is not None:
                                        if scroller is not None:
                                            scroller.ensureWidgetVisible(edit_w)
                                            self.APP.processEvents()
                                        pt = self.h.window.mapFromGlobal(edit_w.mapToGlobal(edit_w.rect().center()))
                                        move_cursor_smooth((float(pt.x()), float(pt.y())), 0.35)
                                        edit_w.setFocus()
                                        text_val = str(fval)
                                        n_type = min(max(len(text_val) * 2, 8), max(0, total_frames - frames_written))
                                        last_cnt = [-1]

                                        def _type_field(_i: int, t: float, ew=edit_w, tv=text_val, fn=fname) -> Any:
                                            cnt = max(1, min(len(tv), int(math.ceil(t * len(tv) + 1e-6))))
                                            if cnt != last_cnt[0]:
                                                last_cnt[0] = cnt
                                                ew.setText(tv[:cnt])
                                                self.APP.processEvents()
                                            return self._grab_window_frame(live_tick=True)

                                        if n_type > 0:
                                            write_step_frames(n_type, render_fn=_type_field, cursor_style="ibeam")
                                    self.run("templates.fill", {fname: str(fval)})
                                    self.h.refresh()
                                    dlg.sync(force=True)
                                    self.APP.processEvents()
                            if "drop_wells" in step:
                                from PySide6.QtWidgets import QScrollArea

                                scroller = dlg.findChild(QScrollArea)
                                for drop in step["drop_wells"]:
                                    if frames_written >= total_frames:
                                        break
                                    if "wait_until" in drop:
                                        wait_until_time(float(drop["wait_until"]))
                                    fname = str(drop["field"])
                                    akey = str(drop["asset"])
                                    fpath = assets.get(akey) or (ASSETS_DIR / akey)
                                    src_img, img_w, img_h = self._load_preview_image(fpath)
                                    row_w = dlg.rows.get(fname)
                                    well = row_w.get("well") if row_w else None
                                    if well is not None and scroller is not None:
                                        scroller.ensureWidgetVisible(well)
                                        self.APP.processEvents()
                                    if well is not None:
                                        wpt = self.h.window.mapFromGlobal(well.mapToGlobal(well.rect().center()))
                                        drop_pt = (float(wpt.x()), float(wpt.y()))
                                    else:
                                        drop_pt = (float(dx + 160), float(dy + 260))
                                    raw_from = drop.get("drag_from", [dx - 160, drop_pt[1] + 70])
                                    start_pt = (float(raw_from[0]), float(raw_from[1]))
                                    drag_dur = float(drop.get("duration", 1.2))
                                    ghost_w = 136.0
                                    ghost_h = ghost_w * (img_h / max(1, img_w))
                                    ghost: dict[str, Any] = {
                                        "image": src_img,
                                        "pos": start_pt,
                                        "width": ghost_w,
                                        "height": ghost_h,
                                        "label": str(drop.get("label") or fpath.name),
                                        "opacity": 0.84,
                                    }
                                    n_drag = min(max(8, int(round(drag_dur * self.fps))), max(0, total_frames - frames_written))

                                    def _drag_well(_i: int, t: float, s=start_pt, d=drop_pt, g=ghost) -> Any:
                                        self.cursor_pos = _bezier_point(s, d, t, arc_ratio=0.08)
                                        g["pos"] = self.cursor_pos
                                        return self._grab_window_frame(live_tick=True)

                                    if n_drag > 0:
                                        write_step_frames(n_drag, render_fn=_drag_well, cursor_style="grab", drag_ghost=ghost)
                                    dlg._set_image(fname, str(fpath))
                                    self.h.refresh()
                                    dlg.sync(force=True)
                                    self.APP.processEvents()
                                    self.cursor_pos = drop_pt
                                    hold_after = float(drop.get("hold", 0.55))
                                    n_after = min(max(4, int(round(hold_after * self.fps))), max(0, total_frames - frames_written))
                                    if n_after > 0:
                                        write_step_frames(
                                            n_after,
                                            render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True),
                                            cursor_style="arrow",
                                            drag_ghost=None,
                                            ripple_frames=min(10, n_after),
                                        )
                            if "file" in step:
                                fpath = assets.get(step["file"]) or (ROOT / str(step["file"]))
                                self.run("templates.fill_file", str(fpath))
                                self.h.refresh()
                                dlg.sync(force=True)
                                self.APP.processEvents()
                            elif "inputs" in step:
                                data = dict(step["inputs"])
                                base_dir = str(assets["pack_dir"]) if "pack_dir" in assets else str(ASSETS_DIR)
                                self.run("templates.fill", data, base_dir=base_dir)
                                self.h.refresh()
                                dlg.sync(force=True)
                                self.APP.processEvents()
                            if "cursor_y" in step and "drop_wells" not in step and "type_fields" not in step:
                                move_cursor_smooth((float(dx + 280), float(dy + float(step["cursor_y"]))), 0.4)
                            step_hold = float(step.get("hold", 0.8 if ("drop_wells" in step or "type_fields" in step) else 1.6))
                            n_s = min(max(2, int(round(step_hold * self.fps))), max(0, total_frames - frames_written))
                            if n_s > 0:
                                write_step_frames(n_s, render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True), ripple_frames=8 if "drop_wells" not in step else 0)
                        if bool(params.get("click_more", False)) and frames_written < total_frames:
                            from PySide6.QtWidgets import QAbstractButton

                            more_btn = next(
                                (b for b in dlg.findChildren(QAbstractButton) if "More" in b.text()),
                                None,
                            )
                            if more_btn is not None:
                                move_cursor_smooth(self._widget_win_center(more_btn), 0.55)
                                prev_spot, prev_lbl = spotlight_rect, spotlight_label
                                m_tl = self.h.window.mapFromGlobal(more_btn.mapToGlobal(QPoint(0, 0)))
                                spotlight_rect = QRectF(m_tl.x(), m_tl.y(), more_btn.width(), more_btn.height())
                                spotlight_label = str(params.get("more_label", "⋯ More → Load Inputs… (or any past PNG)"))
                                n_more = min(max(8, int(round(float(params.get("more_hold", 2.2)) * self.fps))), max(0, total_frames - frames_written))
                                if n_more > 0:
                                    write_step_frames(n_more, render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True), ripple_frames=10)
                                spotlight_rect, spotlight_label = prev_spot, prev_lbl
                        if bool(params.get("click_batch", False)) and frames_written < total_frames:
                            from PySide6.QtWidgets import QAbstractButton

                            batch_btn = next(
                                (b for b in dlg.findChildren(QAbstractButton) if "Batch" in b.text()),
                                None,
                            )
                            if batch_btn is not None:
                                move_cursor_smooth(self._widget_win_center(batch_btn), 0.55)
                                prev_spot, prev_lbl = spotlight_rect, spotlight_label
                                b_tl = self.h.window.mapFromGlobal(batch_btn.mapToGlobal(QPoint(0, 0)))
                                spotlight_rect = QRectF(b_tl.x(), b_tl.y(), batch_btn.width(), batch_btn.height())
                                spotlight_label = str(params.get("batch_label", "Batch… (Multi-EXR Export)"))
                                n_b = min(max(6, int(round(float(params.get("batch_hold", 1.2)) * self.fps))), max(0, total_frames - frames_written))
                                if n_b > 0:
                                    write_step_frames(n_b, render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True), ripple_frames=10)
                                spotlight_rect, spotlight_label = prev_spot, prev_lbl
                        dlg.close()
                        self.APP.processEvents()
                elif atype == "show_batch_dialog":
                    from pixelref.builtins.templates.batch import BatchDialog
                    from PySide6.QtWidgets import QAbstractButton

                    ui_ctx = self.h.app.session.plugins.records["templates"].ui_context
                    if ui_ctx is not None:
                        dlg = BatchDialog(ui_ctx)
                        dlg.resize(int(params.get("width", 960)), int(params.get("height", 500)))
                        win_tl = self.h.window.mapToGlobal(QPoint(0, 0))
                        dx = self.width - dlg.width() - 32
                        dy = self.height - dlg.height() - 48
                        dlg.move(win_tl.x() + dx, win_tl.y() + dy)
                        if "sheets_file" in params:
                            spath = assets.get(params["sheets_file"]) or (ROOT / str(params["sheets_file"]))
                            sheets = self.run("templates.read_sheets", str(spath))
                            dlg.base_dir = str(Path(spath).parent)
                            dlg.set_sheets(sheets)
                        elif "folder" in params:
                            fpath = assets.get(params["folder"]) or (ROOT / str(params["folder"]))
                            sheets = self.run("templates.folder_sheets", str(fpath))
                            dlg.base_dir = str(fpath)
                            dlg.set_sheets(sheets)
                        if "pattern" in params and "type_pattern" not in params:
                            dlg.pattern.setText(str(params["pattern"]))
                        dlg.show()
                        dlg.raise_()
                        self.APP.processEvents()
                        move_cursor_smooth((float(dx + 320), float(dy + 150)), 0.45)
                        open_hold = float(params.get("open_hold", 1.4))
                        n_open = min(max(4, int(round(open_hold * self.fps))), max(0, total_frames - frames_written))
                        if n_open > 0:
                            write_step_frames(n_open, render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True))
                        for row_spec in params.get("show_rows", []):
                            if frames_written >= total_frames:
                                break
                            if isinstance(row_spec, dict) and "wait_until" in row_spec:
                                wait_until_time(float(row_spec["wait_until"]))
                            r_idx = int(row_spec.get("row", 0)) if isinstance(row_spec, dict) else int(row_spec)
                            r_hold = float(row_spec.get("hold", 1.8)) if isinstance(row_spec, dict) else 1.8
                            if 0 <= r_idx < dlg.table.rowCount():
                                dlg.table.setCurrentCell(r_idx, 0)
                                row_y = dy + 115 + r_idx * 32
                                move_cursor_smooth((float(dx + 220), float(row_y)), 0.35)
                                dlg.show_row()
                                self.h.refresh()
                                self.APP.processEvents()
                            n_r = min(max(4, int(round(r_hold * self.fps))), max(0, total_frames - frames_written))
                            if n_r > 0:
                                write_step_frames(n_r, render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True), ripple_frames=8)
                        if "pattern_wait_until" in params and frames_written < total_frames:
                            wait_until_time(float(params["pattern_wait_until"]))
                        if "type_pattern" in params and frames_written < total_frames:
                            pat_val = str(params["type_pattern"])
                            move_cursor_smooth(self._widget_win_center(dlg.pattern), 0.4)
                            dlg.pattern.setFocus()
                            dlg.pattern.clear()
                            n_pat = min(max(len(pat_val), 12), max(0, total_frames - frames_written))
                            last_p = [-1]

                            def _type_pat(_i: int, t: float, pw=dlg.pattern, pv=pat_val) -> Any:
                                cnt = max(1, min(len(pv), int(math.ceil(t * len(pv) + 1e-6))))
                                if cnt != last_p[0]:
                                    last_p[0] = cnt
                                    pw.setText(pv[:cnt])
                                    self.APP.processEvents()
                                return self._grab_window_frame(live_tick=True)

                            if n_pat > 0:
                                write_step_frames(n_pat, render_fn=_type_pat, cursor_style="ibeam")
                            n_ph = min(15, max(0, total_frames - frames_written))
                            if n_ph > 0:
                                write_step_frames(n_ph, render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True))
                        if "export_wait_until" in params and frames_written < total_frames:
                            wait_until_time(float(params["export_wait_until"]))
                        if bool(params.get("hover_export_all", False)) and frames_written < total_frames:
                            exp_btn = getattr(dlg, "export_button", None) or next(
                                (b for b in dlg.findChildren(QAbstractButton) if "Export All" in b.text()),
                                None,
                            )
                            if exp_btn is not None:
                                move_cursor_smooth(self._widget_win_center(exp_btn), 0.45)
                                n_ex = min(20, max(0, total_frames - frames_written))
                                if n_ex > 0:
                                    write_step_frames(n_ex, render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True), ripple_frames=min(10, n_ex))
                        dlg.close()
                        dlg.deleteLater()
                        self.APP.processEvents()
                elif atype == "show_render_preview":
                    area = params.get("area")
                    if bool(params.get("click_button", False)) and area:
                        item = self.h.app.canvas.item(str(area))
                        if item is not None:
                            tr_scene = item.mapToScene(item.content_rect().topRight())
                            wx, wy = self._scene_to_win(tr_scene.x(), tr_scene.y())
                            move_cursor_smooth((wx - 145.0, wy - 16.0), 0.5)
                            write_step_frames(min(8, max(0, total_frames - frames_written)), render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True), ripple_frames=8)
                    self.run("render_area.preview", area)
                    self.APP.processEvents()
                    from pixelref.builtins.render_area.ui import RenderPreview

                    prev = next((w for w in self.APP.topLevelWidgets() if isinstance(w, RenderPreview) and w.isVisible()), None)
                    if prev is not None:
                        prev.resize(int(params.get("width", 1180)), int(params.get("height", 740)))
                        win_tl = self.h.window.mapToGlobal(QPoint(0, 0))
                        dx = int((self.width - prev.width()) // 2)
                        dy = int((self.height - prev.height()) // 2)
                        prev.move(win_tl.x() + dx, win_tl.y() + dy)
                        prev.refresh(force=True)
                        self.APP.processEvents()
                        move_cursor_smooth((float(dx + prev.width() // 2), float(dy + prev.height() // 2)), 0.4)
                    dur_s = float(params.get("duration", 2.2))
                    n_p = min(max(6, int(round(dur_s * self.fps))), max(0, total_frames - frames_written))
                    if n_p > 0:
                        write_step_frames(n_p, render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True))
                    if prev is not None:
                        prev.close()
                        self.APP.processEvents()
                elif atype == "draw_render_area":
                    from PySide6.QtCore import QEvent
                    from PySide6.QtGui import QMouseEvent

                    if bool(params.get("skip_tool_click", False)):
                        if not self.h.app.tools.active or getattr(self.h.app.tools.active, "id", "") != "render_area":
                            self.h.app.tools.activate("render_area")
                            self.APP.processEvents()
                    else:
                        self.h.app.panels.hidden_all = False
                        if bool(params.get("solo_tools", True)):
                            for pid in list(self.h.app.panels.types):
                                if pid != "tool_palette":
                                    self.h.app.panels.set_mode(pid, "hidden")
                        self.h.app.panels.set_mode("tool_palette", "docked")
                        self.APP.processEvents()
                        tp = self.h.app.panels.mains.get("tool_palette")
                        btn = tp.buttons.get("render_area.make") if tp is not None and hasattr(tp, "buttons") else None
                        if btn is not None:
                            if hasattr(tp, "scroll"):
                                tp.scroll.ensureWidgetVisible(btn, 0, 20)
                                self.APP.processEvents()
                            move_cursor_smooth(self._widget_win_center(btn), 0.5)
                            prev_spot, prev_lbl = spotlight_rect, spotlight_label
                            btl = self.h.window.mapFromGlobal(btn.mapToGlobal(QPoint(0, 0)))
                            spotlight_rect = QRectF(btl.x(), btl.y(), btn.width(), btn.height())
                            spotlight_label = str(params.get("tool_label", "Tools → Render Area"))
                            write_step_frames(min(8, max(0, total_frames - frames_written)), render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True), ripple_frames=8)
                            btn.click()
                            self.APP.processEvents()
                            if hasattr(tp, "scroll"):
                                tp.scroll.ensureWidgetVisible(btn, 0, 20)
                                self.APP.processEvents()
                            move_cursor_smooth(self._widget_win_center(btn), 0.25)
                            btl = self.h.window.mapFromGlobal(btn.mapToGlobal(QPoint(0, 0)))
                            spotlight_rect = QRectF(btl.x(), btl.y(), btn.width(), btn.height())
                            write_step_frames(min(12, max(0, total_frames - frames_written)), render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True))
                            spotlight_rect, spotlight_label = prev_spot, prev_lbl
                        else:
                            self.h.app.tools.activate("render_area")
                            self.APP.processEvents()

                    raw_s = params.get("start", [260, 210])
                    raw_e = params.get("end", [1220, 750])
                    win_s = (float(raw_s[0]), float(raw_s[1]))
                    win_e = (float(raw_e[0]), float(raw_e[1]))
                    move_cursor_smooth(win_s, 0.45)

                    before_areas = {n.name for n in self.h.session.scene.iter_nodes() if n.node_type == "render_area"}
                    vp = self.view().viewport()
                    lp0, gp0 = self._win_to_vp(*win_s)
                    self.APP.sendEvent(vp, QMouseEvent(QEvent.MouseButtonPress, lp0, gp0, Qt.LeftButton, Qt.LeftButton, Qt.NoModifier))
                    self.APP.processEvents()
                    drag_dur = float(params.get("drag_duration", 2.2))
                    n_drag = min(max(12, int(round(drag_dur * self.fps))), max(0, total_frames - frames_written))

                    def _drag_ra(_i: int, t: float, s=win_s, e_pt=win_e) -> Any:
                        e = _ease_in_out(t)
                        cx_m = s[0] + (e_pt[0] - s[0]) * e
                        cy_m = s[1] + (e_pt[1] - s[1]) * e
                        self.cursor_pos = (cx_m, cy_m)
                        lp_m, gp_m = self._win_to_vp(cx_m, cy_m)
                        self.APP.sendEvent(vp, QMouseEvent(QEvent.MouseMove, lp_m, gp_m, Qt.NoButton, Qt.LeftButton, Qt.NoModifier))
                        self.APP.processEvents()
                        return self._grab_window_frame(live_tick=True)

                    if n_drag > 0:
                        write_step_frames(n_drag, render_fn=_drag_ra, cursor_style="arrow")
                    lp1, gp1 = self._win_to_vp(*win_e)
                    self.APP.sendEvent(vp, QMouseEvent(QEvent.MouseButtonRelease, lp1, gp1, Qt.LeftButton, Qt.NoButton, Qt.NoModifier))
                    self.APP.processEvents()
                    self.h.app.tools.activate("select")
                    self.h.refresh()

                    after_areas = [n.name for n in self.h.session.scene.iter_nodes() if n.node_type == "render_area" and n.name not in before_areas]
                    created_name = after_areas[0] if after_areas else ""
                    if created_name and "title" in params:
                        self.run("set_attr", created_name, "title", str(params["title"]))
                    if created_name:
                        self.run("select", [created_name])
                    fa = params.get("frame_after", True)
                    if fa == "smooth":
                        smooth_frame_camera(None, 0.7, tab_padding=True)
                    elif bool(fa):
                        self._frame_board(None, tab_padding=bool(params.get("tab_padding", True)))
                    self.h.refresh()
                    self.APP.processEvents()
                    settle_s = float(params.get("release_hold", 0.3))
                    n_rel = min(max(4, int(round(settle_s * self.fps))), max(0, total_frames - frames_written))
                    if n_rel > 0:
                        write_step_frames(n_rel, render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True))

                    if bool(params.get("tab_highlight", False)) and created_name and frames_written < total_frames:
                        if "tab_wait_until" in params:
                            wait_until_time(float(params["tab_wait_until"]))
                        item = self.h.app.canvas.item(created_name)
                        if item is not None:
                            tab_sc = item.mapToScene(item.tab_rect().center())
                            tab_w = self._scene_to_win(tab_sc.x(), tab_sc.y())
                            move_cursor_smooth(tab_w, 0.45)
                            prev_spot, prev_lbl = spotlight_rect, spotlight_label
                            spotlight_rect = self._find_node_rect(created_name)
                            spotlight_label = str(params.get("tab_label", "Render Area Tab · Name & Pixel Size"))
                            n_th = min(max(6, int(round(float(params.get("tab_hold", 1.8)) * self.fps))), max(0, total_frames - frames_written))
                            if n_th > 0:
                                write_step_frames(n_th, render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True))
                            spotlight_rect, spotlight_label = prev_spot, prev_lbl

                    if "resize_delta" in params and created_name and frames_written < total_frames:
                        if "resize_wait_until" in params:
                            wait_until_time(float(params["resize_wait_until"]))
                        item = self.h.app.canvas.item(created_name)
                        if item is not None:
                            cr = item.content_rect()
                            # Grab the middle-right resize handle (clear of minimap & top-right pills)
                            mr_sc = item.mapToScene(QPointF(cr.right(), cr.center().y()))
                            h_start = self._scene_to_win(mr_sc.x(), mr_sc.y())
                            rd = params["resize_delta"]
                            h_end = (h_start[0] + float(rd[0]), h_start[1] + float(rd[1]))
                            move_cursor_smooth(h_start, 0.45)
                            lp_s, gp_s = self._win_to_vp(*h_start)
                            self.APP.sendEvent(vp, QMouseEvent(QEvent.MouseButtonPress, lp_s, gp_s, Qt.LeftButton, Qt.LeftButton, Qt.NoModifier))
                            self.APP.processEvents()
                            r_dur = float(params.get("resize_duration", 2.0))
                            n_res = min(max(10, int(round(r_dur * self.fps))), max(0, total_frames - frames_written))

                            def _drag_resize(_i: int, t: float, s=h_start, e_pt=h_end) -> Any:
                                e = _ease_in_out(t)
                                cx_m = s[0] + (e_pt[0] - s[0]) * e
                                cy_m = s[1] + (e_pt[1] - s[1]) * e
                                self.cursor_pos = (cx_m, cy_m)
                                lp_m, gp_m = self._win_to_vp(cx_m, cy_m)
                                self.APP.sendEvent(vp, QMouseEvent(QEvent.MouseMove, lp_m, gp_m, Qt.NoButton, Qt.LeftButton, Qt.NoModifier))
                                self.APP.processEvents()
                                return self._grab_window_frame(live_tick=True)

                            if n_res > 0:
                                write_step_frames(n_res, render_fn=_drag_resize, cursor_style="grab")
                            lp_e, gp_e = self._win_to_vp(*h_end)
                            self.APP.sendEvent(vp, QMouseEvent(QEvent.MouseButtonRelease, lp_e, gp_e, Qt.LeftButton, Qt.NoButton, Qt.NoModifier))
                            self.h.refresh()
                            self.APP.processEvents()
                            n_after_rz = min(max(12, int(round(0.8 * self.fps))), max(0, total_frames - frames_written))
                            if n_after_rz > 0:
                                write_step_frames(n_after_rz, render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True))
                elif atype == "rename_render_area_tab":
                    node_name = str(params.get("node", ""))
                    if not node_name:
                        areas = [n.name for n in self.h.session.scene.iter_nodes() if n.node_type == "render_area"]
                        node_name = areas[0] if areas else ""
                    new_title = str(params["title"])
                    item = self.h.app.canvas.item(node_name) if node_name else None
                    if item is not None:
                        tab_sc = item.mapToScene(item.tab_rect().center())
                        move_cursor_smooth(self._scene_to_win(tab_sc.x(), tab_sc.y()), 0.4)
                        active_keycap = str(params.get("keycap", "Double-Click"))
                        keycap_override_active = True
                        keycap_pulse_start = frames_written
                        write_step_frames(min(10, max(0, total_frames - frames_written)), render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True), ripple_frames=10)
                        n_type = min(max(len(new_title) * 2, 16), max(0, total_frames - frames_written))
                        last_t = [-1]

                        def _type_tab(_i: int, t: float, nn=node_name, tv=new_title) -> Any:
                            cnt = max(1, min(len(tv), int(math.ceil(t * len(tv) + 1e-6))))
                            if cnt != last_t[0]:
                                last_t[0] = cnt
                                self.run("set_attr", nn, "title", tv[:cnt])
                                self.h.refresh()
                                self.APP.processEvents()
                            return self._grab_window_frame(live_tick=True)

                        if n_type > 0:
                            write_step_frames(n_type, render_fn=_type_tab, cursor_style="ibeam")
                        keycap_override_active = False
                        active_keycap = ""
                elif atype == "click_inspector_control":
                    from PySide6.QtWidgets import QAbstractButton, QCheckBox, QComboBox, QFormLayout, QLabel, QScrollArea, QWidget

                    if "select" in params:
                        sel = params["select"]
                        if sel is None or sel == []:
                            self.run("select", clear=True)
                        else:
                            self.run("select", [sel] if isinstance(sel, str) else list(sel))
                        self.h.refresh()
                        self.APP.processEvents()
                    insp = self.h.app.panels.mains.get("inspector")
                    sec_key = str(params.get("section", "render_area"))
                    ctrl_name = str(params.get("control", ""))
                    target_w = None
                    scroll_parent = insp
                    if sec_key == "quick_edit":
                        try:
                            self.run("quick_edit.toggle", True)
                        except Exception:
                            pass
                        self.h.refresh()
                        self.APP.processEvents()
                        bar = self.view().findChild(QWidget, "quickEditBar")
                        if bar is not None and hasattr(bar, "editors"):
                            target_w = bar.editors.get(ctrl_name) or bar.editors.get(ctrl_name.lower())
                        scroll_parent = None
                    elif sec_key == "tool_options":
                        tools_p = self.h.app.panels.mains.get("tools")
                        scroll_parent = tools_p
                        if tools_p is not None:
                            for fl in tools_p.findChildren(QFormLayout):
                                for r in range(fl.rowCount()):
                                    li = fl.itemAt(r, QFormLayout.LabelRole)
                                    fi = fl.itemAt(r, QFormLayout.FieldRole)
                                    lw = li.widget() if li else None
                                    if lw is None or fi is None:
                                        continue
                                    ltxt = lw.text() if isinstance(lw, QLabel) else " ".join(c.text() for c in lw.findChildren(QLabel))
                                    if ctrl_name.lower() in ltxt.lower():
                                        target_w = fi.widget()
                                        break
                                if target_w is not None:
                                    break
                            if target_w is None:
                                target_w = next((cb for cb in tools_p.findChildren(QCheckBox) if ctrl_name.lower() in cb.text().lower()), None)
                    elif insp is not None:
                        if sec_key == "color":
                            cp = next((p for p in getattr(insp, "empty_panels", []) if type(p).__name__ == "ColorPanel"), None)
                            if cp is not None:
                                target_w = getattr(cp, ctrl_name, None)
                        elif sec_key == "render_area":
                            sec = insp.section("render_area")
                            if sec is not None:
                                target_w = getattr(sec, ctrl_name.lower(), None)
                                if target_w is None:
                                    target_w = next((b for b in sec.findChildren(QAbstractButton) if ctrl_name.lower() in b.text().lower()), None)
                        elif sec_key == "exr_view":
                            sec = insp.section("exr_view")
                            if sec is not None:
                                exr_map = {
                                    "layer": "layer",
                                    "channel": "channel",
                                    "input": "colorspace",
                                    "colorspace": "colorspace",
                                    "exposure": "exposure",
                                    "gamma": "gamma",
                                }
                                target_w = getattr(sec, exr_map.get(ctrl_name.lower(), ctrl_name.lower()), None)
                        else:
                            sec = insp.section(sec_key)
                            if sec is not None and hasattr(sec, "form") and isinstance(sec.form, QFormLayout):
                                for r in range(sec.form.rowCount()):
                                    li = sec.form.itemAt(r, QFormLayout.LabelRole)
                                    fi = sec.form.itemAt(r, QFormLayout.FieldRole)
                                    lw = li.widget() if li else None
                                    if lw is None or fi is None:
                                        continue
                                    if isinstance(lw, QLabel):
                                        ltxt = lw.text()
                                    elif hasattr(lw, "label") and isinstance(lw.label, QLabel):
                                        ltxt = lw.label.text()
                                    else:
                                        ltxt = " ".join(c.text() for c in lw.findChildren(QLabel))
                                    if ctrl_name.lower() in ltxt.lower():
                                        target_w = fi.widget()
                                        break
                    if target_w is not None:
                        if scroll_parent is not None and hasattr(scroll_parent, "scroll"):
                            scroll_parent.scroll.ensureWidgetVisible(target_w, 0, 48)
                            scroll_parent.scroll.horizontalScrollBar().setValue(0)
                        elif scroll_parent is not None:
                            for sa in scroll_parent.findChildren(QScrollArea):
                                if sa.isAncestorOf(target_w):
                                    sa.ensureWidgetVisible(target_w, 0, 48)
                                    break
                        self._settle_layout()

                        def _checkbox_win_center(cb: QCheckBox) -> tuple[float, float]:
                            from PySide6.QtWidgets import QStyle, QStyleOptionButton
                            opt = QStyleOptionButton()
                            opt.initFrom(cb)
                            ind = cb.style().subElementRect(QStyle.SE_CheckBoxIndicator, opt, cb)
                            local_pt = ind.center() if ind.isValid() else QPoint(8, cb.height() // 2)
                            pt = self.h.window.mapFromGlobal(cb.mapToGlobal(local_pt))
                            return (float(pt.x()), float(pt.y()))

                        if isinstance(target_w, QCheckBox):
                            click_pos = _checkbox_win_center(target_w)
                        else:
                            click_pos = self._widget_win_center(target_w)
                        move_cursor_smooth(click_pos, float(params.get("move_duration", 0.4)))
                        if bool(params.get("toggle", False)) and isinstance(target_w, QCheckBox):
                            target_w.click()
                            self._settle_layout()
                            self.cursor_pos = _checkbox_win_center(target_w)
                            if frames_written < total_frames:
                                write_step_frames(min(6, max(0, total_frames - frames_written)), render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True), ripple_frames=6)
                    if bool(params.get("show_popup", False)) and isinstance(target_w, QComboBox) and frames_written < total_frames:
                        write_step_frames(min(6, max(0, total_frames - frames_written)), render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True), ripple_frames=6)
                        try:
                            target_w.showPopup()
                            self.APP.processEvents()
                            popup_win = target_w.view().window() if target_w.view() is not None else None
                            if popup_win is not None and popup_win is not self.h.window:
                                wtl = self.h.window.mapToGlobal(self.h.window.mapFromGlobal(target_w.mapToGlobal(QPoint(0, 0))))
                                max_px = self.h.window.mapToGlobal(QPoint(self.width - popup_win.width() - 12, 0)).x()
                                px = min(wtl.x(), max_px)
                                py = wtl.y() - popup_win.height() - 4
                                win_top = self.h.window.mapToGlobal(QPoint(0, 12)).y()
                                if py < win_top:
                                    py = wtl.y() + target_w.height() + 4
                                popup_win.move(px, py)
                                self.APP.processEvents()
                            popup_open_s = float(params.get("popup_open_hold", 0.45))
                            n_po = min(max(3, int(round(popup_open_s * self.fps))), max(0, total_frames - frames_written))
                            if n_po > 0:
                                write_step_frames(n_po, render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True))
                            want = str(params.get("select_text", "")).strip()
                            if not want and "exr_view" in params:
                                ev_p = params["exr_view"]
                                want = str(ev_p.get("layer") or ev_p.get("colorspace") or "")
                            if want:
                                match_idx = -1
                                for idx_i in range(target_w.count()):
                                    d_val = str(target_w.itemData(idx_i) or "")
                                    t_val = target_w.itemText(idx_i)
                                    if d_val == want or want.lower() == t_val.lower():
                                        match_idx = idx_i
                                        break
                                if match_idx < 0:
                                    for idx_i in range(target_w.count()):
                                        d_val = str(target_w.itemData(idx_i) or "")
                                        t_val = target_w.itemText(idx_i)
                                        if want.lower() in d_val.lower() or want.lower() in t_val.lower():
                                            match_idx = idx_i
                                            break
                                if match_idx >= 0 and frames_written < total_frames:
                                    v = target_w.view()
                                    if v is not None and v.model() is not None:
                                        m_idx = v.model().index(match_idx, 0)
                                        v.scrollTo(m_idx)
                                        v.setCurrentIndex(m_idx)
                                        self.APP.processEvents()
                                        ir = v.visualRect(m_idx)
                                        if ir.isValid():
                                            ipt = self.h.window.mapFromGlobal(v.viewport().mapToGlobal(ir.center()))
                                            move_cursor_smooth((float(ipt.x()), float(ipt.y())), 0.35)
                                    popup_hold_s = float(params.get("popup_hold", 0.55))
                                    n_ph = min(max(4, int(round(popup_hold_s * self.fps))), max(0, total_frames - frames_written))
                                    if n_ph > 0:
                                        write_step_frames(n_ph, render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True), ripple_frames=min(8, n_ph))
                        finally:
                            target_w.hidePopup()
                            self.APP.processEvents()
                    if "keycap" in params:
                        active_keycap = str(params["keycap"])
                        keycap_override_active = True
                        keycap_pulse_start = frames_written
                    if "exr_view" in params:
                        ev = dict(params["exr_view"])
                        node = str(ev.pop("node"))
                        self.run("exr.set_view", [node], **ev)
                    if "command" in params:
                        cmd = params["command"]
                        self.run(str(cmd["name"]), *cmd.get("args", []), **cmd.get("kwargs", {}))
                    if bool(params.get("frame_all", False)):
                        self._frame_board(
                            None,
                            zoom_scale=float(params.get("frame_zoom_scale", 1.0)),
                            tab_padding=bool(params.get("tab_padding", False)),
                        )
                    self.h.refresh()
                    self.APP.processEvents()
                    prev_spot, prev_lbl = spotlight_rect, spotlight_label
                    if target_w is not None and "label" in params:
                        wtl = self.h.window.mapFromGlobal(target_w.mapToGlobal(QPoint(0, 0)))
                        sw = min(float(target_w.width()), max(40.0, self.width - wtl.x() - 18.0))
                        spotlight_rect = QRectF(wtl.x(), wtl.y(), sw, target_w.height())
                        spotlight_label = str(params["label"])
                    hold_s = float(params.get("hold", 1.2))
                    n_ch = min(max(4, int(round(hold_s * self.fps))), max(0, total_frames - frames_written))
                    if n_ch > 0:
                        write_step_frames(n_ch, render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True), ripple_frames=min(8, n_ch))
                    spotlight_rect, spotlight_label = prev_spot, prev_lbl
                    if "keycap" in params:
                        keycap_override_active = False
                        active_keycap = ""
                elif atype == "create_text_typed":
                    node_name = str(params.get("node", "Text_Note"))
                    attrs = dict(params.get("attrs", {}))
                    full_text = str(params.get("text", attrs.pop("text", "")))
                    pos = attrs.get("translate", [100.0, 100.0])
                    wpt = self._scene_to_win(float(pos[0]), float(pos[1]))
                    move_cursor_smooth(wpt, 0.4)
                    show_caret = bool(params.get("show_caret", True))
                    text_keycap = str(params.get("keycap", "")).strip()
                    if text_keycap:
                        active_keycap = text_keycap
                        keycap_override_active = True
                        keycap_pulse_start = frames_written
                        self.h.app.set_status("Add Text (T) · Type your note · Esc or click outside to finish")
                        n_kh = min(max(4, int(round(float(params.get("keycap_hold", 0.65)) * self.fps))), max(0, total_frames - frames_written))
                        if n_kh > 0:
                            write_step_frames(n_kh, render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True), ripple_frames=min(10, n_kh))
                    else:
                        write_step_frames(min(6, max(0, total_frames - frames_written)), render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True), ripple_frames=6)
                    attrs["text"] = "|" if show_caret else ""
                    self.run("create_node", "annotation_text", node_name, attrs=attrs)
                    self.run("select", [node_name])
                    self.h.refresh()
                    dur_s = float(params.get("duration", 1.6))
                    n_tt = min(max(len(full_text) * 2, int(round(dur_s * self.fps))), max(0, total_frames - frames_written))
                    last_tt = [-1]

                    def _type_canvas(_i: int, t: float, nn=node_name, ft=full_text, caret=show_caret) -> Any:
                        cnt = max(1, min(len(ft), int(math.ceil(t * len(ft) + 1e-6))))
                        if cnt != last_tt[0]:
                            last_tt[0] = cnt
                            shown = (ft[:cnt] + "|") if (caret and cnt < len(ft)) else ft[:cnt]
                            self.run("set_attr", nn, "text", shown)
                            self.h.refresh()
                            self.APP.processEvents()
                        return self._grab_window_frame(live_tick=True)

                    if n_tt > 0:
                        write_step_frames(n_tt, render_fn=_type_canvas, cursor_style="ibeam")
                    self.run("set_attr", node_name, "text", full_text)
                    self.run("select", clear=True)
                    if text_keycap:
                        keycap_override_active = False
                        active_keycap = ""
                        self.h.app.set_status("")
                    self.h.refresh()
                    self.APP.processEvents()
                elif atype == "wait":
                    rem = max(0, total_frames - frames_written)
                    dur_opt = params.get("duration", params.get("seconds"))
                    n_wait = min(rem, max(1, int(round(float(dur_opt) * self.fps)))) if dur_opt is not None else rem
                    if n_wait > 0:
                        drift = bool(params.get("drift", False))
                        cx0, cy0 = self.cursor_pos

                        def _hold(_i: int, t: float, d=drift, x0=cx0, y0=cy0) -> Any:
                            if d:
                                self.cursor_pos = (x0 + math.sin(t * math.pi * 2.0) * 8.0, y0 + math.cos(t * math.pi * 2.0) * 4.0)
                                self._dispatch_hover(*self.cursor_pos)
                            return self._grab_window_frame(live_tick=True)

                        write_step_frames(n_wait, render_fn=_hold)
                elif atype == "wait_until":
                    wait_until_time(float(params["time"]), drift=bool(params.get("drift", False)))
                elif atype == "quick_edit_color":
                    from PySide6.QtGui import QColor
                    from PySide6.QtWidgets import QPushButton, QWidget as _QW
                    from pixelref.ui.color_dialog import active as _active_picker

                    node = str(params["node"])
                    color = [int(c) for c in params["color"]]
                    target_qc = QColor(color[0], color[1], color[2])
                    target_hex = target_qc.name().upper()
                    try:
                        self.run("quick_edit.toggle", True)
                    except Exception:
                        pass
                    self.run("select", [node])
                    self.h.refresh()
                    self.APP.processEvents()
                    bar = self.view().findChild(_QW, "quickEditBar")
                    color_w = bar.editors.get("color") if bar is not None and hasattr(bar, "editors") else None
                    if color_w is not None and color_w.isVisible():
                        move_cursor_smooth(self._widget_win_center(color_w), float(params.get("move_duration", 0.35)))
                        n_clk = min(6, max(0, total_frames - frames_written))
                        if n_clk > 0:
                            write_step_frames(n_clk, render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True), ripple_frames=n_clk)
                        dlg = None
                        try:
                            cur_col = self.h.session.scene.get_attr(node, "color") or [128, 134, 144]
                            dlg = _active_picker().create(color_w, QColor(int(cur_col[0]), int(cur_col[1]), int(cur_col[2])), "Color")
                            dlg.adjustSize()
                            win_tl = self.h.window.mapToGlobal(QPoint(0, 0))
                            sw_tl = color_w.mapToGlobal(QPoint(0, 0))
                            sw_bl = color_w.mapToGlobal(QPoint(0, color_w.height() + 6))
                            px = max(win_tl.x() + 12, min(sw_bl.x(), win_tl.x() + self.width - dlg.width() - 12))
                            py = sw_bl.y()
                            if py + dlg.height() > win_tl.y() + self.height - 12:
                                py = max(win_tl.y() + 12, sw_tl.y() - dlg.height() - 8)
                            dlg.move(px, py)
                            dlg.show()
                            dlg.move(px, py)
                            self.APP.processEvents()
                        except Exception:
                            dlg = None
                        n_open = min(max(3, int(round(float(params.get("open_hold", 0.35)) * self.fps))), max(0, total_frames - frames_written))
                        if n_open > 0:
                            write_step_frames(n_open, render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True))
                        swatch_btn = None
                        if dlg is not None and dlg.isVisible():
                            btns = [b for b in dlg.findChildren(QPushButton) if b.isVisible() and b.toolTip().startswith("#")]
                            swatch_btn = next((b for b in btns if b.toolTip().upper().startswith(target_hex)), None)
                            if swatch_btn is None and btns:
                                def _dist(b: QPushButton) -> int:
                                    c = QColor(b.toolTip().split()[0])
                                    return (c.red() - color[0]) ** 2 + (c.green() - color[1]) ** 2 + (c.blue() - color[2]) ** 2
                                swatch_btn = min(btns, key=_dist)
                        prev_spot, prev_lbl = spotlight_rect, spotlight_label
                        if swatch_btn is not None and swatch_btn.isVisible():
                            move_cursor_smooth(self._widget_win_center(swatch_btn), 0.35)
                            if "label" in params:
                                stl = self.h.window.mapFromGlobal(swatch_btn.mapToGlobal(QPoint(0, 0)))
                                spotlight_rect = QRectF(stl.x() - 3.0, stl.y() - 3.0, swatch_btn.width() + 6.0, swatch_btn.height() + 6.0)
                                spotlight_label = str(params["label"])
                            n_rip = min(8, max(0, total_frames - frames_written))
                            if n_rip > 0:
                                write_step_frames(n_rip, render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True), ripple_frames=n_rip)
                        if "keycap" in params:
                            active_keycap = str(params["keycap"])
                            keycap_override_active = True
                            keycap_pulse_start = frames_written
                        self.run("set_attr", node, "color", color)
                        self.h.refresh()
                        self.APP.processEvents()
                        n_hold = min(max(3, int(round(float(params.get("hold", 0.45)) * self.fps))), max(0, total_frames - frames_written))
                        if n_hold > 0:
                            write_step_frames(n_hold, render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True))
                        spotlight_rect, spotlight_label = prev_spot, prev_lbl
                        if dlg is not None:
                            dlg.close()
                            dlg.deleteLater()
                            self.APP.processEvents()
                    else:
                        self.run("set_attr", node, "color", color)
                        self.h.refresh()
                        self.APP.processEvents()
                    if "keycap" in params:
                        keycap_override_active = False
                        active_keycap = ""
                elif atype == "find_search":
                    query = str(params.get("query", ""))
                    if "keycap" in params:
                        active_keycap = str(params["keycap"])
                        keycap_override_active = True
                        keycap_pulse_start = frames_written
                    self.run("find.show")
                    self.APP.processEvents()
                    panel = self.h.app.panels.mains.get("find") if hasattr(self.h.app, "panels") else None
                    if panel is None or not panel.isVisible():
                        for tl in self.APP.topLevelWidgets():
                            if tl.isVisible():
                                if type(tl).__name__ == "FindPanel":
                                    panel = tl
                                    break
                                for ch in tl.findChildren(type(self.h.window).__mro__[1]):
                                    if type(ch).__name__ == "FindPanel" and ch.isVisible():
                                        panel = ch
                                        break
                                if panel is not None and panel.isVisible():
                                    break
                    if panel is not None and hasattr(panel, "field"):
                        move_cursor_smooth(self._widget_win_center(panel.field), 0.35)
                        n_pre = min(max(3, int(round(0.30 * self.fps))), max(0, total_frames - frames_written))
                        if n_pre > 0:
                            write_step_frames(n_pre, render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True))
                        n_type = min(max(4, int(round(float(params.get("type_duration", 0.9)) * self.fps))), max(0, total_frames - frames_written))
                        if "type_wait_until" in params:
                            wait_until_time(float(params["type_wait_until"]))
                            n_type = min(n_type, max(0, total_frames - frames_written))
                        if n_type > 0 and query:
                            def _type_find(i: int, _t: float) -> Any:
                                chars = min(len(query), max(1, int(math.ceil((i + 1) / float(n_type) * len(query)))))
                                panel.field.setText(query[:chars])
                                self.APP.processEvents()
                                return self._grab_window_frame(live_tick=True)

                            write_step_frames(n_type, render_fn=_type_find, cursor_style="ibeam")
                        prev_spot, prev_lbl = spotlight_rect, spotlight_label
                        if "label" in params and hasattr(panel, "results"):
                            panel.run()  # results are up before the row is ringed
                            if panel.results.count():
                                row = panel.results.visualItemRect(panel.results.item(0))
                                at = self.h.window.mapFromGlobal(panel.results.viewport().mapToGlobal(row.topLeft()))
                                spotlight_rect = QRectF(at.x(), at.y(), row.width(), row.height())
                                spotlight_label = str(params["label"])
                        if "enter_wait_until" in params:
                            # Hold on the results, then really press Enter in the field when it's said.
                            active_keycap = ""
                            wait_until_time(float(params["enter_wait_until"]))
                            active_keycap = "Enter"
                            keycap_override_active = True
                            keycap_pulse_start = frames_written
                            write_step_frames(3, render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True))
                            for kind in (QEvent.KeyPress, QEvent.KeyRelease):
                                self.APP.sendEvent(panel.field, QKeyEvent(kind, Qt.Key_Return, Qt.NoModifier, "\r"))
                            want = params.get("locate")
                            if want and list(self.h.session.selection.names) != [str(want)]:
                                raise RuntimeError(f"{beat.id}: Enter in Find went to {self.h.session.selection.names}, not {want}")
                        n_res = 0 if "enter_wait_until" in params else min(max(3, int(round(float(params.get("result_hold", 0.8)) * self.fps))), max(0, total_frames - frames_written))
                        if n_res > 0:
                            write_step_frames(n_res, render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True))
                        spotlight_rect, spotlight_label = prev_spot, prev_lbl
                    locate = params.get("locate")
                    if locate and "enter_wait_until" not in params:
                        self.run("find.locate", str(locate))
                    if panel is not None:
                        win = panel.window()
                        if win is not self.h.window:
                            win.close()
                    self.h.refresh()
                    self.APP.processEvents()
                    if "enter_wait_until" in params:  # leave the Enter key up long enough to read
                        n_key = int(round(float(params.get("enter_hold", 1.2)) * self.fps))
                        write_step_frames(n_key, render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True))
                    if "keycap" in params:
                        keycap_override_active = False
                        active_keycap = ""
                elif atype == "mock_browser_open":
                    from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPainterPath

                    node = params.get("node")
                    if node:
                        move_cursor_smooth(self._resolve_point(node=str(node)), 0.38)
                    key_lbl = str(params.get("keycap", "Ctrl + Click")).strip()
                    if key_lbl:
                        active_keycap = key_lbl
                        keycap_override_active = True
                        keycap_pulse_start = frames_written
                    n_clk = min(6, max(0, total_frames - frames_written))
                    if n_clk > 0:
                        write_step_frames(n_clk, render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True), ripple_frames=n_clk)
                    url_txt = str(params.get("url", "https://cozyrefs.example/winter-cabin"))
                    title_txt = str(params.get("title", "Reference Board"))
                    thumbs: list[QImage] = []
                    for rel in params.get("images", []):
                        p = assets.get(rel) or (ASSETS_DIR / str(rel))
                        if p.exists():
                            thumbs.append(self._load_preview_image(p)[0])
                    n_show = min(max(8, int(round(float(params.get("duration", 2.3)) * self.fps))), max(0, total_frames - frames_written))
                    if n_show > 0:
                        def _draw_browser(_i: int, _t: float) -> Any:
                            base = self._grab_window_frame(live_tick=True)
                            img = base.copy()
                            p = QPainter(img)
                            p.setRenderHint(QPainter.Antialiasing, True)
                            p.setRenderHint(QPainter.SmoothPixmapTransform, True)
                            p.fillRect(img.rect(), QColor(14, 16, 22, 140))
                            bw, bh = 1120, 620
                            bx, by = (img.width() - bw) // 2, (img.height() - bh) // 2
                            card = QPainterPath()
                            card.addRoundedRect(bx, by, bw, bh, 18, 18)
                            p.fillPath(card, QColor(36, 40, 50, 250))
                            p.setPen(QColor(98, 108, 128, 220))
                            p.drawPath(card)
                            # Top chrome bar
                            hdr = QPainterPath()
                            hdr.addRoundedRect(bx, by, bw, 56, 18, 18)
                            p.fillPath(hdr, QColor(48, 53, 66, 255))
                            p.fillRect(bx, by + 36, bw, 20, QColor(48, 53, 66, 255))
                            for ci, col in enumerate((QColor(238, 106, 94), QColor(244, 191, 79), QColor(97, 196, 84))):
                                p.setPen(Qt.NoPen)
                                p.setBrush(col)
                                p.drawEllipse(bx + 22 + ci * 24, by + 20, 14, 14)
                            # URL pill
                            p.setBrush(QColor(26, 29, 38, 240))
                            p.setPen(QColor(82, 90, 108))
                            p.drawRoundedRect(bx + 120, by + 13, bw - 160, 30, 10, 10)
                            p.setPen(QColor(168, 212, 255))
                            p.setFont(QFont("DejaVu Sans", 12))
                            p.drawText(bx + 136, by + 33, url_txt)
                            # Page title
                            p.setPen(QColor(255, 240, 204))
                            p.setFont(QFont("DejaVu Sans", 17, QFont.Bold))
                            p.drawText(bx + 36, by + 102, title_txt)
                            # Thumbnails row
                            if thumbs:
                                gap = 24
                                slot_w = (bw - 72 - gap * (len(thumbs) - 1)) // len(thumbs)
                                slot_h = 420
                                sy = by + 132
                                for ti, th in enumerate(thumbs):
                                    sx = bx + 36 + ti * (slot_w + gap)
                                    scaled = th.scaled(slot_w, slot_h, Qt.KeepAspectRatio, Qt.SmoothTransformation)
                                    px = sx + (slot_w - scaled.width()) // 2
                                    py = sy + (slot_h - scaled.height()) // 2
                                    p.drawImage(px, py, scaled)
                            p.end()
                            return img

                        write_step_frames(n_show, render_fn=_draw_browser)
                    if key_lbl:
                        keycap_override_active = False
                        active_keycap = ""
                elif atype == "mock_paint_ghost":
                    from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPainterPath, QPen

                    key_lbl = str(params.get("keycap", "")).strip()
                    stroke_key_lbl = str(params.get("stroke_keycap", "")).strip()
                    stroke_start = float(params.get("stroke_start", 0.0))
                    if key_lbl:
                        active_keycap = key_lbl
                        keycap_override_active = True
                        keycap_pulse_start = frames_written
                    paint_stroke = bool(params.get("paint_stroke", False))
                    opacity = float(params.get("opacity", 0.34))
                    n_show = min(max(8, int(round(float(params.get("duration", 2.8)) * self.fps))), max(0, total_frames - frames_written))
                    if n_show > 0:
                        base_frame = self._grab_window_frame(live_tick=True).copy()
                        node_name = str(params.get("node", "")).strip()
                        nr = self._find_node_rect(node_name) if node_name else None
                        if nr is not None and not nr.isNull():
                            l, tp, nw, nh = float(nr.left()), float(nr.top()), float(nr.width()), float(nr.height())
                            anchors = [
                                (l + 0.245 * nw, tp + 0.455 * nh),
                                (l + 0.340 * nw, tp + 0.315 * nh),
                                (l + 0.428 * nw, tp + 0.195 * nh),
                                (l + 0.525 * nw, tp + 0.315 * nh),
                                (l + 0.625 * nw, tp + 0.440 * nh),
                            ]
                        else:
                            cx0, cy0 = base_frame.width() * 0.5, base_frame.height() * 0.5
                            anchors = [
                                (cx0 - 150, cy0 + 40),
                                (cx0 - 70, cy0 - 70),
                                (cx0 + 10, cy0 - 120),
                                (cx0 + 95, cy0 - 65),
                                (cx0 + 155, cy0 + 40),
                            ]
                        # Subdivide with deterministic hand-sketch jitter to mimic a human artist's loose stroke
                        import random as _rand

                        rng = _rand.Random(42)
                        stroke_pts: list[tuple[float, float]] = []
                        sketch_pts2: list[tuple[float, float]] = []
                        steps_per_seg = 18
                        for si in range(len(anchors) - 1):
                            ax, ay = anchors[si]
                            bx, by = anchors[si + 1]
                            for k in range(steps_per_seg):
                                u = k / float(steps_per_seg)
                                px = ax + (bx - ax) * u
                                py = ay + (by - ay) * u
                                wob_x = math.sin(u * math.pi * 2.5 + si) * 2.2 + rng.uniform(-2.4, 2.4)
                                wob_y = math.cos(u * math.pi * 2.0 + si) * 2.2 + rng.uniform(-2.4, 2.4)
                                stroke_pts.append((px + wob_x, py + wob_y))
                                sketch_pts2.append((px - wob_x * 0.7 + rng.uniform(-3.0, 3.0),
                                                    py + wob_y * 0.8 + rng.uniform(-3.0, 3.0)))
                        stroke_pts.append(anchors[-1])
                        sketch_pts2.append((anchors[-1][0] + 2.0, anchors[-1][1] - 2.0))
                        switched_key = [False]

                        def _draw_ghost(idx: int, t: float) -> Any:
                            nonlocal active_keycap, keycap_pulse_start
                            if stroke_key_lbl and t >= stroke_start and not switched_key[0]:
                                switched_key[0] = True
                                active_keycap = stroke_key_lbl
                                keycap_pulse_start = frames_written
                            img = QImage(base_frame.size(), QImage.Format_RGB32)
                            img.fill(QColor(34, 37, 46))
                            p = QPainter(img)
                            p.setRenderHint(QPainter.Antialiasing, True)
                            # Mock paint app title bar & toolbar
                            p.fillRect(0, 0, img.width(), 44, QColor(24, 27, 34))
                            p.setPen(QColor(210, 218, 232))
                            p.setFont(QFont("DejaVu Sans", 12, QFont.Bold))
                            p.drawText(20, 28, "Paint Studio — Cabin_Tracing.kra")
                            p.fillRect(0, 44, 68, img.height() - 44, QColor(28, 31, 39))
                            for bi in range(6):
                                p.setPen(Qt.NoPen)
                                p.setBrush(QColor(72, 132, 212) if bi == 1 else QColor(52, 57, 70))
                                p.drawRoundedRect(12, 66 + bi * 54, 44, 42, 8, 8)
                            # White/cream paint canvas
                            cw, ch = 1220, 820
                            cx, cy = (img.width() - cw) // 2 + 24, (img.height() - ch) // 2 + 16
                            p.setBrush(QColor(250, 246, 238))
                            p.setPen(QPen(QColor(18, 20, 26), 2))
                            p.drawRoundedRect(cx, cy, cw, ch, 8, 8)
                            # Animated brush stroke on the paint canvas underneath
                            drawing_now = paint_stroke and t >= stroke_start
                            if drawing_now:
                                denom = max(0.05, 1.0 - stroke_start)
                                prog = min(1.0, max(0.0, (t - stroke_start) / denom))
                                total_seg = len(stroke_pts) - 1
                                f_idx = prog * total_seg
                                s_idx = min(total_seg - 1, int(f_idx))
                                frac = f_idx - s_idx
                                path = QPainterPath()
                                path.moveTo(*stroke_pts[0])
                                for sx, sy in stroke_pts[1:s_idx + 1]:
                                    path.lineTo(sx, sy)
                                ax, ay = stroke_pts[s_idx]
                                bx, by = stroke_pts[s_idx + 1]
                                cur_x = ax + (bx - ax) * frac
                                cur_y = ay + (by - ay) * frac
                                path.lineTo(cur_x, cur_y)
                                p.setPen(QPen(QColor(235, 92, 68), 6.0, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
                                p.setBrush(Qt.NoBrush)
                                p.drawPath(path)
                                # Secondary light sketchy pencil pass for organic hand-drawn feel
                                path2 = QPainterPath()
                                path2.moveTo(*sketch_pts2[0])
                                for sx, sy in sketch_pts2[1:s_idx + 1]:
                                    path2.lineTo(sx, sy)
                                p.setPen(QPen(QColor(235, 92, 68, 130), 3.0, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
                                p.drawPath(path2)
                                self.cursor_pos = (float(cur_x), float(cur_y))
                            # Translucent pixelRef overlay (Ghost Mode)
                            p.setOpacity(opacity)
                            p.drawImage(0, 0, base_frame)
                            p.end()
                            return img

                        write_step_frames(n_show, render_fn=_draw_ghost, cursor_style="cross" if paint_stroke else "arrow")
                    if key_lbl or stroke_key_lbl:
                        keycap_override_active = False
                        active_keycap = ""
                elif atype == "mock_screen_pick":
                    from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPainterPath, QPen

                    key_lbl = str(params.get("keycap", "Ctrl + Alt + I")).strip()
                    if key_lbl:
                        active_keycap = key_lbl
                        keycap_override_active = True
                        keycap_pulse_start = frames_written
                    n_show = min(max(8, int(round(float(params.get("duration", 3.2)) * self.fps))), max(0, total_frames - frames_written))
                    if n_show > 0:
                        base_frame = self._grab_window_frame(live_tick=True).copy()
                        wx, wy, ww, wh = 1040, 120, 790, 760
                        swatches = [
                            (QColor(255, 143, 171), "#FF8FAB", "rgb(255, 143, 171)"),
                            (QColor(255, 180, 162), "#FFB4A2", "rgb(255, 180, 162)"),
                            (QColor(255, 224, 138), "#FFE08A", "rgb(255, 224, 138)"),
                            (QColor(205, 180, 219), "#CDB4DB", "rgb(205, 180, 219)"),
                        ]
                        target_pt = (float(wx + 170), float(wy + 320))
                        start_pt = self.cursor_pos

                        def _draw_screen_pick(_i: int, t: float) -> Any:
                            img = base_frame.copy()
                            p = QPainter(img)
                            p.setRenderHint(QPainter.Antialiasing, True)
                            # Mock external browser window on the right side of the screen
                            card = QPainterPath()
                            card.addRoundedRect(wx, wy, ww, wh, 16, 16)
                            p.fillPath(card, QColor(34, 38, 48, 250))
                            p.setPen(QPen(QColor(96, 108, 132), 2))
                            p.drawPath(card)
                            # Browser title bar
                            hdr = QPainterPath()
                            hdr.addRoundedRect(wx, wy, ww, 52, 16, 16)
                            p.fillPath(hdr, QColor(46, 51, 64, 255))
                            p.fillRect(wx, wy + 34, ww, 18, QColor(46, 51, 64, 255))
                            for ci, col in enumerate((QColor(238, 106, 94), QColor(244, 191, 79), QColor(97, 196, 84))):
                                p.setPen(Qt.NoPen)
                                p.setBrush(col)
                                p.drawEllipse(wx + 22 + ci * 24, wy + 18, 14, 14)
                            p.setPen(QColor(180, 216, 255))
                            p.setFont(QFont("DejaVu Sans", 11))
                            p.drawText(wx + 116, wy + 32, "Web Browser — Sunset Inspiration")
                            # Sunset palette swatches inside external browser
                            p.setPen(QColor(245, 240, 232))
                            p.setFont(QFont("DejaVu Sans", 15, QFont.Bold))
                            p.drawText(wx + 36, wy + 104, "Sunset Palette Reference")
                            for si, (col, _hx, _rb) in enumerate(swatches):
                                sx = wx + 36 + (si % 2) * 365
                                sy = wy + 132 + (si // 2) * 280
                                p.setPen(QPen(QColor(255, 255, 255, 45), 1.5))
                                p.setBrush(col)
                                p.drawRoundedRect(sx, sy, 335, 240, 12, 12)
                            # Move cursor smoothly onto the coral swatch
                            mv = min(1.0, t / 0.45)
                            e = _ease_in_out(mv)
                            cx = start_pt[0] + (target_pt[0] - start_pt[0]) * e
                            cy = start_pt[1] + (target_pt[1] - start_pt[1]) * e
                            self.cursor_pos = (cx, cy)
                            # Live colour loupe + hex pill beside cursor
                            if mv >= 0.4:
                                col, hx, rb = swatches[0]
                                lx, ly = int(cx) + 22, int(cy) + 22
                                p.setPen(QPen(QColor(255, 255, 255, 220), 2))
                                p.setBrush(col)
                                p.drawRoundedRect(lx, ly, 76, 76, 10, 10)
                                p.setPen(Qt.NoPen)
                                p.setBrush(QColor(22, 24, 30, 235))
                                p.drawRoundedRect(lx, ly + 82, 230, 34, 8, 8)
                                p.setPen(QColor(245, 245, 248))
                                p.setFont(QFont("DejaVu Sans Mono", 11, QFont.Bold))
                                p.drawText(lx + 10, ly + 104, f"{hx} · {rb}")
                            p.end()
                            return img

                        write_step_frames(n_show, render_fn=_draw_screen_pick, cursor_style="cross")
                    if key_lbl:
                        keycap_override_active = False
                        active_keycap = ""
                elif atype == "click_branch_collapse":
                    from pixelref.plugin_api.ui import fold as _fold

                    node = str(params["node"])
                    collapsed = bool(params.get("collapsed", True))
                    self.run("select", [node])
                    self.h.refresh()
                    self.APP.processEvents()
                    item = self.h.app.canvas.item(node)
                    view = self.view()
                    branches = self.h.app.session.services.get("branches")
                    if item is not None:
                        box = view.mapFromScene(item.scene_content_rect()).boundingRect().toRectF()
                        label_txt = f"+{len(branches.folded(node))}" if (branches and branches.is_collapsed(node)) else "−"
                        w = _fold.button_width(label_txt)
                        centers = []
                        if branches is not None:
                            for t in branches.state.out.get(node, []):
                                ti = self.h.app.canvas.item(t)
                                if ti is not None:
                                    centers.append(ti.scene_content_rect().center())
                        dx, dy = 1.0, 0.0
                        if centers:
                            mx = sum(c.x() for c in centers) / len(centers)
                            my = sum(c.y() for c in centers) / len(centers)
                            mean = view.to_viewport(QPointF(mx, my))
                            dx, dy = mean.x() - box.center().x(), mean.y() - box.center().y()
                        if abs(dx) >= abs(dy):
                            preferred = "right" if dx >= 0 else "left"
                        else:
                            preferred = "bottom" if dy >= 0 else "top"
                        opposite = {"right": "left", "left": "right", "top": "bottom", "bottom": "top"}[preferred]
                        sides = dict.fromkeys([preferred, "right", "left", opposite])
                        btn_rect = _fold.first_uncovered(view, [_fold.on_side(box, side, w) for side in sides])
                        bc = btn_rect.center()
                        win_pt = self.h.window.mapFromGlobal(view.viewport().mapToGlobal(QPoint(int(round(bc.x())), int(round(bc.y())))))
                        target_pt = (float(win_pt.x()), float(win_pt.y()))
                    else:
                        target_pt = self._resolve_point(node=node)
                    move_cursor_smooth(target_pt, float(params.get("move_duration", 0.5)))
                    prev_spot, prev_lbl = spotlight_rect, spotlight_label
                    spotlight_rect = QRectF(target_pt[0] - 18.0, target_pt[1] - 18.0, 36.0, 36.0)
                    spotlight_label = str(params.get("label", "Collapse (−)"))
                    n_rip = min(10, max(0, total_frames - frames_written))
                    if n_rip > 0:
                        write_step_frames(n_rip, render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True), ripple_frames=n_rip)
                    self.run("links.collapse_branch", [node], collapsed)
                    self.h.refresh()
                    self.APP.processEvents()
                    n_hold = min(max(3, int(round(float(params.get("hold", 0.4)) * self.fps))), max(0, total_frames - frames_written))
                    if n_hold > 0:
                        write_step_frames(n_hold, render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True))
                    spotlight_rect, spotlight_label = prev_spot, prev_lbl
                elif atype == "add_tag_live":
                    node = str(params["node"])
                    tag = str(params["tag"]).strip()
                    if self.h.app.panels.hidden_all:
                        self.h.app.panels.hidden_all = False
                        self.h.app.panels.update()
                    for pid in list(self.h.app.panels.types):
                        if pid != "inspector":
                            self.h.app.panels.set_mode(pid, "hidden")
                    self.h.app.panels.set_width(340)
                    self.h.app.panels.set_mode("inspector", "docked")
                    self.run("select", [node])
                    self.h.refresh()
                    self.APP.processEvents()
                    insp = self.h.app.panels.mains.get("inspector")
                    sec = insp.section("tags") if insp is not None and hasattr(insp, "section") else None
                    if sec is not None and hasattr(insp, "scroll"):
                        insp.scroll.ensureWidgetVisible(sec, 0, 20)
                        insp.scroll.horizontalScrollBar().setValue(0)
                        self.APP.processEvents()
                    if sec is not None and hasattr(sec, "edit"):
                        sec.edit.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
                        sec.edit.clear()
                        move_cursor_smooth(self._widget_win_center(sec.edit), 0.35)
                        n_clk = min(6, max(0, total_frames - frames_written))
                        if n_clk > 0:
                            write_step_frames(n_clk, render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True), ripple_frames=n_clk)
                        n_type = min(max(4, int(round(float(params.get("type_duration", 0.65)) * self.fps))), max(0, total_frames - frames_written))
                        if n_type > 0 and tag:
                            def _type_tag(i: int, _t: float) -> Any:
                                chars = min(len(tag), max(1, int(math.ceil((i + 1) / float(n_type) * len(tag)))))
                                sec.edit.setText(tag[:chars])
                                if insp is not None and hasattr(insp, "scroll"):
                                    insp.scroll.horizontalScrollBar().setValue(0)
                                self.APP.processEvents()
                                return self._grab_window_frame(live_tick=True)

                            write_step_frames(n_type, render_fn=_type_tag, cursor_style="ibeam")
                        if hasattr(sec, "_add_typed"):
                            sec._add_typed()
                        if tag not in (self.h.session.scene.get_attr(node, "tags") or []):
                            self.run("add_tags", [tag], [node])
                        self.h.refresh()
                        self.APP.processEvents()
                        prev_spot, prev_lbl = spotlight_rect, spotlight_label
                        if "label" in params:
                            stl = self.h.window.mapFromGlobal(sec.mapToGlobal(QPoint(0, 0)))
                            spotlight_rect = QRectF(stl.x(), stl.y(), min(float(sec.width()), max(40.0, self.width - stl.x() - 12.0)), sec.height())
                            spotlight_label = str(params["label"])
                        n_hold = min(max(3, int(round(float(params.get("hold", 0.65)) * self.fps))), max(0, total_frames - frames_written))
                        if n_hold > 0:
                            write_step_frames(n_hold, render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True))
                        spotlight_rect, spotlight_label = prev_spot, prev_lbl
                    else:
                        self.run("add_tags", [tag], [node])
                    self.h.app.panels.hidden_all = True
                    self.h.app.panels.update()
                    self.run("select", clear=True)
                    self.h.refresh()
                    self.APP.processEvents()
                elif atype == "click_checklist_item":
                    node = str(params["node"])
                    index = int(params.get("index", 0))
                    item = self.h.app.canvas.item(node)
                    if item is not None and hasattr(item, "document"):
                        doc = item.document()
                        block = doc.findBlockByNumber(index)
                        br = doc.documentLayout().blockBoundingRect(block)
                        local_pt = QPointF(br.left() + 8.0, br.center().y()) if br.isValid() else QPointF(16.0, 16.0 + index * 20.0)
                        scene_pt = item.mapToScene(local_pt)
                        vp = self.view().to_viewport(scene_pt)
                        win_pt = self.h.window.mapFromGlobal(self.view().viewport().mapToGlobal(QPoint(int(round(vp.x())), int(round(vp.y())))))
                        target_pt = (float(win_pt.x()), float(win_pt.y()))
                    else:
                        target_pt = self._resolve_point(node=node)
                    move_cursor_smooth(target_pt, float(params.get("move_duration", 0.35)))
                    prev_spot, prev_lbl = spotlight_rect, spotlight_label
                    if "label" in params:
                        spotlight_rect = QRectF(target_pt[0] - 18.0, target_pt[1] - 16.0, 36.0, 32.0)
                        spotlight_label = str(params["label"])
                    n_rip = min(int(params.get("ripple", 8)), max(0, total_frames - frames_written))
                    if n_rip > 0:
                        write_step_frames(n_rip, render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True), ripple_frames=n_rip)
                    self.run("text.toggle_check", node, index)
                    self.h.refresh()
                    self.APP.processEvents()
                    n_hold = min(max(2, int(round(float(params.get("hold", 0.28)) * self.fps))), max(0, total_frames - frames_written))
                    if n_hold > 0:
                        write_step_frames(n_hold, render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True))
                    spotlight_rect, spotlight_label = prev_spot, prev_lbl
                elif atype == "click_backdrop_collapse":
                    from pixelref.plugin_api.ui import fold as _fold

                    node = str(params["node"])
                    collapsed = bool(params.get("collapsed", True))
                    self.run("select", [node])
                    self.h.refresh()
                    self.APP.processEvents()
                    item = self.h.app.canvas.item(node)
                    view = self.view()
                    if item is not None:
                        layout = item.pill()
                        end = min(layout.width, item.content_rect().width())
                        anchor = view.to_viewport(item.mapToScene(QPointF(end, item.header_height() / 2.0)))
                        btn_vp = QPoint(int(round(anchor.x() + 6.0 + _fold.SIZE / 2.0)), int(round(anchor.y())))
                        win_pt = self.h.window.mapFromGlobal(view.viewport().mapToGlobal(btn_vp))
                        target_pt = (float(win_pt.x()), float(win_pt.y()))
                    else:
                        target_pt = self._resolve_point(node=node)
                    move_cursor_smooth(target_pt, float(params.get("move_duration", 0.45)))
                    prev_spot, prev_lbl = spotlight_rect, spotlight_label
                    spotlight_rect = QRectF(target_pt[0] - 18.0, target_pt[1] - 18.0, 36.0, 36.0)
                    spotlight_label = str(params.get("label", "Collapse (−)"))
                    key_lbl = str(params.get("keycap", "−")).strip()
                    if key_lbl:
                        active_keycap = key_lbl
                        keycap_override_active = True
                        keycap_pulse_start = frames_written
                    n_rip = min(10, max(0, total_frames - frames_written))
                    if n_rip > 0:
                        write_step_frames(n_rip, render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True), ripple_frames=n_rip)
                    self.run("backdrops.collapse", [node], collapsed)
                    self.h.refresh()
                    self.APP.processEvents()
                    n_hold = min(max(3, int(round(float(params.get("hold", 0.35)) * self.fps))), max(0, total_frames - frames_written))
                    if n_hold > 0:
                        write_step_frames(n_hold, render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True))
                    spotlight_rect, spotlight_label = prev_spot, prev_lbl
                    if key_lbl:
                        keycap_override_active = False
                        active_keycap = ""
                elif atype == "mock_paint_ghost":
                    from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPainterPath, QPen

                    key_lbl = str(params.get("keycap", "")).strip()
                    stroke_key_lbl = str(params.get("stroke_keycap", "")).strip()
                    stroke_start = float(params.get("stroke_start", 0.0))
                    if key_lbl:
                        active_keycap = key_lbl
                        keycap_override_active = True
                        keycap_pulse_start = frames_written
                    paint_stroke = bool(params.get("paint_stroke", False))
                    opacity = float(params.get("opacity", 0.34))
                    n_show = min(max(8, int(round(float(params.get("duration", 2.8)) * self.fps))), max(0, total_frames - frames_written))
                    if n_show > 0:
                        base_frame = self._grab_window_frame(live_tick=True).copy()
                        node_name = str(params.get("node", "")).strip()
                        nr = self._find_node_rect(node_name) if node_name else None
                        if nr is not None and not nr.isNull():
                            l, tp, nw, nh = float(nr.left()), float(nr.top()), float(nr.width()), float(nr.height())
                            anchors = [
                                (l + 0.245 * nw, tp + 0.455 * nh),
                                (l + 0.340 * nw, tp + 0.315 * nh),
                                (l + 0.428 * nw, tp + 0.195 * nh),
                                (l + 0.525 * nw, tp + 0.315 * nh),
                                (l + 0.625 * nw, tp + 0.440 * nh),
                            ]
                        else:
                            cx0, cy0 = base_frame.width() * 0.5, base_frame.height() * 0.5
                            anchors = [
                                (cx0 - 150, cy0 + 40),
                                (cx0 - 70, cy0 - 70),
                                (cx0 + 10, cy0 - 120),
                                (cx0 + 95, cy0 - 65),
                                (cx0 + 155, cy0 + 40),
                            ]
                        # Subdivide with deterministic hand-sketch jitter to mimic a human artist's loose stroke
                        import random as _rand

                        rng = _rand.Random(42)
                        stroke_pts: list[tuple[float, float]] = []
                        sketch_pts2: list[tuple[float, float]] = []
                        steps_per_seg = 18
                        for si in range(len(anchors) - 1):
                            ax, ay = anchors[si]
                            bx, by = anchors[si + 1]
                            for k in range(steps_per_seg):
                                u = k / float(steps_per_seg)
                                px = ax + (bx - ax) * u
                                py = ay + (by - ay) * u
                                wob_x = math.sin(u * math.pi * 2.5 + si) * 2.2 + rng.uniform(-2.4, 2.4)
                                wob_y = math.cos(u * math.pi * 2.0 + si) * 2.2 + rng.uniform(-2.4, 2.4)
                                stroke_pts.append((px + wob_x, py + wob_y))
                                sketch_pts2.append((px - wob_x * 0.7 + rng.uniform(-3.0, 3.0),
                                                    py + wob_y * 0.8 + rng.uniform(-3.0, 3.0)))
                        stroke_pts.append(anchors[-1])
                        sketch_pts2.append((anchors[-1][0] + 2.0, anchors[-1][1] - 2.0))
                        switched_key = [False]

                        def _draw_ghost(idx: int, t: float) -> Any:
                            nonlocal active_keycap, keycap_pulse_start
                            if stroke_key_lbl and t >= stroke_start and not switched_key[0]:
                                switched_key[0] = True
                                active_keycap = stroke_key_lbl
                                keycap_pulse_start = frames_written
                            img = QImage(base_frame.size(), QImage.Format_RGB32)
                            img.fill(QColor(34, 37, 46))
                            p = QPainter(img)
                            p.setRenderHint(QPainter.Antialiasing, True)
                            # Mock paint app title bar & toolbar
                            p.fillRect(0, 0, img.width(), 44, QColor(24, 27, 34))
                            p.setPen(QColor(210, 218, 232))
                            p.setFont(QFont("DejaVu Sans", 12, QFont.Bold))
                            p.drawText(20, 28, "Paint Studio — Cabin_Tracing.kra")
                            p.fillRect(0, 44, 68, img.height() - 44, QColor(28, 31, 39))
                            for bi in range(6):
                                p.setPen(Qt.NoPen)
                                p.setBrush(QColor(72, 132, 212) if bi == 1 else QColor(52, 57, 70))
                                p.drawRoundedRect(12, 66 + bi * 54, 44, 42, 8, 8)
                            # White/cream paint canvas
                            cw, ch = 1220, 820
                            cx, cy = (img.width() - cw) // 2 + 24, (img.height() - ch) // 2 + 16
                            p.setBrush(QColor(250, 246, 238))
                            p.setPen(QPen(QColor(18, 20, 26), 2))
                            p.drawRoundedRect(cx, cy, cw, ch, 8, 8)
                            # Animated brush stroke on the paint canvas underneath
                            drawing_now = paint_stroke and t >= stroke_start
                            if drawing_now:
                                denom = max(0.05, 1.0 - stroke_start)
                                prog = min(1.0, max(0.0, (t - stroke_start) / denom))
                                total_seg = len(stroke_pts) - 1
                                f_idx = prog * total_seg
                                s_idx = min(total_seg - 1, int(f_idx))
                                frac = f_idx - s_idx
                                path = QPainterPath()
                                path.moveTo(*stroke_pts[0])
                                for sx, sy in stroke_pts[1:s_idx + 1]:
                                    path.lineTo(sx, sy)
                                ax, ay = stroke_pts[s_idx]
                                bx, by = stroke_pts[s_idx + 1]
                                cur_x = ax + (bx - ax) * frac
                                cur_y = ay + (by - ay) * frac
                                path.lineTo(cur_x, cur_y)
                                p.setPen(QPen(QColor(235, 92, 68), 6.0, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
                                p.setBrush(Qt.NoBrush)
                                p.drawPath(path)
                                # Secondary light sketchy pencil pass for organic hand-drawn feel
                                path2 = QPainterPath()
                                path2.moveTo(*sketch_pts2[0])
                                for sx, sy in sketch_pts2[1:s_idx + 1]:
                                    path2.lineTo(sx, sy)
                                p.setPen(QPen(QColor(235, 92, 68, 130), 3.0, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
                                p.drawPath(path2)
                                self.cursor_pos = (float(cur_x), float(cur_y))
                            # Translucent pixelRef overlay (Ghost Mode)
                            p.setOpacity(opacity)
                            p.drawImage(0, 0, base_frame)
                            p.end()
                            return img

                        write_step_frames(n_show, render_fn=_draw_ghost, cursor_style="cross" if paint_stroke else "arrow")
                    if key_lbl or stroke_key_lbl:
                        keycap_override_active = False
                        active_keycap = ""
                elif atype == "mock_screen_pick":
                    from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPainterPath, QPen

                    key_lbl = str(params.get("keycap", "Ctrl + Alt + I")).strip()
                    if key_lbl:
                        active_keycap = key_lbl
                        keycap_override_active = True
                        keycap_pulse_start = frames_written
                    n_show = min(max(8, int(round(float(params.get("duration", 3.2)) * self.fps))), max(0, total_frames - frames_written))
                    if n_show > 0:
                        base_frame = self._grab_window_frame(live_tick=True).copy()
                        wx, wy, ww, wh = 1040, 120, 790, 760
                        swatches = [
                            (QColor(255, 143, 171), "#FF8FAB", "rgb(255, 143, 171)"),
                            (QColor(255, 180, 162), "#FFB4A2", "rgb(255, 180, 162)"),
                            (QColor(255, 224, 138), "#FFE08A", "rgb(255, 224, 138)"),
                            (QColor(205, 180, 219), "#CDB4DB", "rgb(205, 180, 219)"),
                        ]
                        target_pt = (float(wx + 170), float(wy + 320))
                        start_pt = self.cursor_pos

                        def _draw_screen_pick(_i: int, t: float) -> Any:
                            img = base_frame.copy()
                            p = QPainter(img)
                            p.setRenderHint(QPainter.Antialiasing, True)
                            # Mock external browser window on the right side of the screen
                            card = QPainterPath()
                            card.addRoundedRect(wx, wy, ww, wh, 16, 16)
                            p.fillPath(card, QColor(34, 38, 48, 250))
                            p.setPen(QPen(QColor(96, 108, 132), 2))
                            p.drawPath(card)
                            # Browser title bar
                            hdr = QPainterPath()
                            hdr.addRoundedRect(wx, wy, ww, 52, 16, 16)
                            p.fillPath(hdr, QColor(46, 51, 64, 255))
                            p.fillRect(wx, wy + 34, ww, 18, QColor(46, 51, 64, 255))
                            for ci, col in enumerate((QColor(238, 106, 94), QColor(244, 191, 79), QColor(97, 196, 84))):
                                p.setPen(Qt.NoPen)
                                p.setBrush(col)
                                p.drawEllipse(wx + 22 + ci * 24, wy + 18, 14, 14)
                            p.setPen(QColor(180, 216, 255))
                            p.setFont(QFont("DejaVu Sans", 11))
                            p.drawText(wx + 116, wy + 32, "Web Browser — Sunset Inspiration")
                            # Sunset palette swatches inside external browser
                            p.setPen(QColor(245, 240, 232))
                            p.setFont(QFont("DejaVu Sans", 15, QFont.Bold))
                            p.drawText(wx + 36, wy + 104, "Sunset Palette Reference")
                            for si, (col, _hx, _rb) in enumerate(swatches):
                                sx = wx + 36 + (si % 2) * 365
                                sy = wy + 132 + (si // 2) * 280
                                p.setPen(QPen(QColor(255, 255, 255, 45), 1.5))
                                p.setBrush(col)
                                p.drawRoundedRect(sx, sy, 335, 240, 12, 12)
                            # Move cursor smoothly onto the coral swatch
                            mv = min(1.0, t / 0.45)
                            e = _ease_in_out(mv)
                            cx = start_pt[0] + (target_pt[0] - start_pt[0]) * e
                            cy = start_pt[1] + (target_pt[1] - start_pt[1]) * e
                            self.cursor_pos = (cx, cy)
                            # Live colour loupe + hex pill beside cursor
                            if mv >= 0.4:
                                col, hx, rb = swatches[0]
                                lx, ly = int(cx) + 22, int(cy) + 22
                                p.setPen(QPen(QColor(255, 255, 255, 220), 2))
                                p.setBrush(col)
                                p.drawRoundedRect(lx, ly, 76, 76, 10, 10)
                                p.setPen(Qt.NoPen)
                                p.setBrush(QColor(22, 24, 30, 235))
                                p.drawRoundedRect(lx, ly + 82, 230, 34, 8, 8)
                                p.setPen(QColor(245, 245, 248))
                                p.setFont(QFont("DejaVu Sans Mono", 11, QFont.Bold))
                                p.drawText(lx + 10, ly + 104, f"{hx} · {rb}")
                            p.end()
                            return img

                        write_step_frames(n_show, render_fn=_draw_screen_pick, cursor_style="cross")
                    if key_lbl:
                        keycap_override_active = False
                        active_keycap = ""
                elif atype == "click_branch_collapse":
                    from pixelref.plugin_api.ui import fold as _fold

                    node = str(params["node"])
                    collapsed = bool(params.get("collapsed", True))
                    self.run("select", [node])
                    self.h.refresh()
                    self.APP.processEvents()
                    item = self.h.app.canvas.item(node)
                    view = self.view()
                    branches = self.h.app.session.services.get("branches")
                    if item is not None:
                        box = view.mapFromScene(item.scene_content_rect()).boundingRect().toRectF()
                        label_txt = f"+{len(branches.folded(node))}" if (branches and branches.is_collapsed(node)) else "−"
                        w = _fold.button_width(label_txt)
                        centers = []
                        if branches is not None:
                            for t in branches.state.out.get(node, []):
                                ti = self.h.app.canvas.item(t)
                                if ti is not None:
                                    centers.append(ti.scene_content_rect().center())
                        dx, dy = 1.0, 0.0
                        if centers:
                            mx = sum(c.x() for c in centers) / len(centers)
                            my = sum(c.y() for c in centers) / len(centers)
                            mean = view.to_viewport(QPointF(mx, my))
                            dx, dy = mean.x() - box.center().x(), mean.y() - box.center().y()
                        if abs(dx) >= abs(dy):
                            preferred = "right" if dx >= 0 else "left"
                        else:
                            preferred = "bottom" if dy >= 0 else "top"
                        opposite = {"right": "left", "left": "right", "top": "bottom", "bottom": "top"}[preferred]
                        sides = dict.fromkeys([preferred, "right", "left", opposite])
                        btn_rect = _fold.first_uncovered(view, [_fold.on_side(box, side, w) for side in sides])
                        bc = btn_rect.center()
                        win_pt = self.h.window.mapFromGlobal(view.viewport().mapToGlobal(QPoint(int(round(bc.x())), int(round(bc.y())))))
                        target_pt = (float(win_pt.x()), float(win_pt.y()))
                    else:
                        target_pt = self._resolve_point(node=node)
                    move_cursor_smooth(target_pt, float(params.get("move_duration", 0.5)))
                    prev_spot, prev_lbl = spotlight_rect, spotlight_label
                    spotlight_rect = QRectF(target_pt[0] - 18.0, target_pt[1] - 18.0, 36.0, 36.0)
                    spotlight_label = str(params.get("label", "Collapse (−)"))
                    n_rip = min(10, max(0, total_frames - frames_written))
                    if n_rip > 0:
                        write_step_frames(n_rip, render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True), ripple_frames=n_rip)
                    self.run("links.collapse_branch", [node], collapsed)
                    self.h.refresh()
                    self.APP.processEvents()
                    n_hold = min(max(3, int(round(float(params.get("hold", 0.4)) * self.fps))), max(0, total_frames - frames_written))
                    if n_hold > 0:
                        write_step_frames(n_hold, render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True))
                    spotlight_rect, spotlight_label = prev_spot, prev_lbl
                elif atype == "add_tag_live":
                    node = str(params["node"])
                    tag = str(params["tag"]).strip()
                    if self.h.app.panels.hidden_all:
                        self.h.app.panels.hidden_all = False
                        self.h.app.panels.update()
                    for pid in list(self.h.app.panels.types):
                        if pid != "inspector":
                            self.h.app.panels.set_mode(pid, "hidden")
                    self.h.app.panels.set_width(340)
                    self.h.app.panels.set_mode("inspector", "docked")
                    self.run("select", [node])
                    self.h.refresh()
                    self.APP.processEvents()
                    insp = self.h.app.panels.mains.get("inspector")
                    sec = insp.section("tags") if insp is not None and hasattr(insp, "section") else None
                    if sec is not None and hasattr(insp, "scroll"):
                        insp.scroll.ensureWidgetVisible(sec, 0, 20)
                        insp.scroll.horizontalScrollBar().setValue(0)
                        self.APP.processEvents()
                    if sec is not None and hasattr(sec, "edit"):
                        sec.edit.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
                        sec.edit.clear()
                        move_cursor_smooth(self._widget_win_center(sec.edit), 0.35)
                        n_clk = min(6, max(0, total_frames - frames_written))
                        if n_clk > 0:
                            write_step_frames(n_clk, render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True), ripple_frames=n_clk)
                        n_type = min(max(4, int(round(float(params.get("type_duration", 0.65)) * self.fps))), max(0, total_frames - frames_written))
                        if n_type > 0 and tag:
                            def _type_tag(i: int, _t: float) -> Any:
                                chars = min(len(tag), max(1, int(math.ceil((i + 1) / float(n_type) * len(tag)))))
                                sec.edit.setText(tag[:chars])
                                if insp is not None and hasattr(insp, "scroll"):
                                    insp.scroll.horizontalScrollBar().setValue(0)
                                self.APP.processEvents()
                                return self._grab_window_frame(live_tick=True)

                            write_step_frames(n_type, render_fn=_type_tag, cursor_style="ibeam")
                        if hasattr(sec, "_add_typed"):
                            sec._add_typed()
                        if tag not in (self.h.session.scene.get_attr(node, "tags") or []):
                            self.run("add_tags", [tag], [node])
                        self.h.refresh()
                        self.APP.processEvents()
                        prev_spot, prev_lbl = spotlight_rect, spotlight_label
                        if "label" in params:
                            stl = self.h.window.mapFromGlobal(sec.mapToGlobal(QPoint(0, 0)))
                            spotlight_rect = QRectF(stl.x(), stl.y(), min(float(sec.width()), max(40.0, self.width - stl.x() - 12.0)), sec.height())
                            spotlight_label = str(params["label"])
                        n_hold = min(max(3, int(round(float(params.get("hold", 0.65)) * self.fps))), max(0, total_frames - frames_written))
                        if n_hold > 0:
                            write_step_frames(n_hold, render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True))
                        spotlight_rect, spotlight_label = prev_spot, prev_lbl
                    else:
                        self.run("add_tags", [tag], [node])
                    self.h.app.panels.hidden_all = True
                    self.h.app.panels.update()
                    self.run("select", clear=True)
                    self.h.refresh()
                    self.APP.processEvents()
                elif atype == "title_dialog":
                    # Commands that ask for a title first (New Sub-canvas, K for a backdrop): the app's own
                    # dialog, driven from inside its event loop.
                    from PySide6.QtCore import QTimer
                    from PySide6.QtWidgets import QDialogButtonBox, QInputDialog, QLineEdit

                    title = str(params["text"])
                    dialog_errors: list[Exception] = []
                    if "keycap" in params:
                        active_keycap = str(params["keycap"])
                        keycap_override_active = True
                        keycap_pulse_start = frames_written

                    prev_spot, prev_lbl = spotlight_rect, spotlight_label

                    def _drive_dialog() -> None:
                        nonlocal spotlight_rect, spotlight_label
                        dlg = next((w for w in self.APP.topLevelWidgets()
                                    if isinstance(w, QInputDialog) and w.isVisible()), None)
                        if dlg is None:
                            return
                        try:
                            dlg.resize(max(360, dlg.width()), dlg.height())
                            origin = self.h.window.mapToGlobal(QPoint(0, 0))
                            dlg.move(origin.x() + (self.width - dlg.width()) // 2, origin.y() + int(self.height * 0.24))
                            field = dlg.findChild(QLineEdit)
                            # Offscreen there is no window frame: ring the dialog and show its window title.
                            at = self.h.window.mapFromGlobal(dlg.mapToGlobal(QPoint(0, 0)))
                            spotlight_rect = QRectF(at.x(), at.y(), dlg.width(), dlg.height())
                            spotlight_label = dlg.windowTitle()
                            move_cursor_smooth(self._widget_win_center(field), float(params.get("move_duration", 0.4)))
                            n_type = max(4, int(round(float(params.get("type_duration", 0.7)) * self.fps)))

                            def _type_title(i: int, _t: float) -> Any:
                                field.setText(title[:max(1, math.ceil((i + 1) / n_type * len(title)))])
                                return self._grab_window_frame(live_tick=True)

                            write_step_frames(n_type, render_fn=_type_title, cursor_style="ibeam")
                            field.setText(title)
                            ok = dlg.findChild(QDialogButtonBox).button(QDialogButtonBox.Ok)
                            move_cursor_smooth(self._widget_win_center(ok), 0.35)
                            write_step_frames(8, render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True), ripple_frames=8)
                        except Exception as exc:  # noqa: BLE001 - re-raised once the modal loop has ended
                            dialog_errors.append(exc)
                        finally:
                            dlg.accept()

                    QTimer.singleShot(0, _drive_dialog)
                    self.run(params["name"])
                    spotlight_rect, spotlight_label = prev_spot, prev_lbl
                    if dialog_errors:
                        raise dialog_errors[0]
                    self.h.refresh()
                    self.APP.processEvents()
                    if "keycap" in params:
                        keycap_override_active = False
                        active_keycap = ""
                elif atype in ("enter_subcanvas", "click_breadcrumb"):
                    # Real clicks on the canvas: a double-click on a card, or a click on a breadcrumb segment.
                    view = self.view()
                    vp = view.viewport()
                    if atype == "enter_subcanvas":
                        target_pt = self._resolve_point(node=str(params["node"]))
                        kinds = (QEvent.MouseButtonPress, QEvent.MouseButtonRelease,
                                 QEvent.MouseButtonDblClick, QEvent.MouseButtonRelease)
                    else:
                        target_pt = self._breadcrumb_point(str(params["label"]))
                        kinds = (QEvent.MouseButtonPress, QEvent.MouseButtonRelease)
                    move_cursor_smooth(target_pt, float(params.get("move_duration", 0.5)))
                    if "keycap" in params:
                        active_keycap = str(params["keycap"])
                        keycap_override_active = True
                        keycap_pulse_start = frames_written
                    write_step_frames(8, render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True), ripple_frames=8)
                    before_level = self.run("subcanvas.level")
                    local, glob = self._win_to_vp(*target_pt)
                    for kind in kinds:
                        held = Qt.NoButton if kind == QEvent.MouseButtonRelease else Qt.LeftButton
                        self.APP.sendEvent(vp, QMouseEvent(kind, local, glob, Qt.LeftButton, held, Qt.NoModifier))
                    self.h.refresh()
                    self.APP.processEvents()
                    if self.run("subcanvas.level") == before_level:
                        raise RuntimeError(f"{beat.id}: {atype} {params} did not change the level")
                    write_step_frames(8, render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True), ripple_frames=8)
                elif atype == "point_breadcrumb":
                    spotlight_node = None
                    pt = self._breadcrumb_point(str(params["label"]))
                    move_cursor_smooth((pt[0] + 90.0, pt[1] + 90.0), float(params.get("duration", 0.6)))
                    spotlight_rect = self._breadcrumb_rect()
                    spotlight_label = str(params.get("tag", ""))
                elif atype == "type_title":
                    # A sub-canvas's Title in the Attribute Editor, typed live.
                    from PySide6.QtWidgets import QWidget

                    node = str(params["node"])
                    title = str(params["text"])
                    attr_name = str(params.get("attr", "title"))
                    self.h.app.panels.hidden_all = False
                    for pid in list(self.h.app.panels.types):
                        if pid != "inspector":
                            self.h.app.panels.set_mode(pid, "hidden")
                    self.h.app.panels.set_width(340)
                    self.h.app.panels.set_mode("inspector", "docked")
                    self.h.app.panels.update()
                    self.run("select", [node])
                    self.h.refresh()
                    self._settle_layout()
                    insp = self._find_inspector()
                    sec = insp.section("attributes")
                    editor = next(w for w in sec.findChildren(QWidget) if type(w).__name__ == "TextEditor")
                    insp.scroll.ensureWidgetVisible(editor, 0, 60)
                    self._settle_layout()
                    move_cursor_smooth(self._widget_win_center(editor), 0.45)
                    n_type = max(4, int(round(float(params.get("type_duration", 0.8)) * self.fps)))

                    def _type_node_title(i: int, _t: float) -> Any:
                        self.run("set_attr", node, attr_name, title[:max(1, math.ceil((i + 1) / n_type * len(title)))])
                        self.h.refresh()
                        return self._grab_window_frame(live_tick=True)

                    write_step_frames(n_type, render_fn=_type_node_title, cursor_style="ibeam")
                    write_step_frames(int(round(float(params.get("hold", 0.5)) * self.fps)),
                                      render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True))
                    self.h.app.panels.hidden_all = True
                    self.h.app.panels.update()
                    self._settle_layout()

                detail_val = (
                    params.get("label")
                    or params.get("control")
                    or params.get("query")
                    or params.get("asset")
                    or params.get("node")
                    or params.get("select")
                    or params.get("section")
                    or params.get("time")
                    or params.get("name")
                    or ""
                )
                action_log.append({
                    "type": atype,
                    "start_s": round(act_t0, 3),
                    "end_s": round(frames_written / float(self.fps), 3),
                    "detail": str(detail_val),
                })

            self.last_action_log = action_log

            # Fill any remaining beat frames live (keeping GIFs animating smoothly)
            if frames_written < total_frames and card_mode is None:
                write_step_frames(
                    total_frames - frames_written,
                    render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True),
                )

            assert proc.stdin is not None
            proc.stdin.close()
            stderr = proc.stderr.read().decode("utf-8", errors="replace") if proc.stderr else ""
            rc = proc.wait()
            if rc != 0:
                raise RuntimeError(f"FFmpeg failed encoding {out_mp4} (code {rc}):\n{stderr}")
        finally:
            from shiboken6 import isValid

            try:
                active_tool = self.h.app.tools.active
                if active_tool is not None and getattr(active_tool, "id", "") == "crop":
                    active_tool.finish(apply=False)
            except Exception:
                pass
            for m in list(active_menus):
                try:
                    m.close()
                except Exception:
                    pass
            for w in list(self.APP.topLevelWidgets()):
                # Closing one window can delete another that is still in the list.
                if isValid(w) and w is not self.h.window and w.isVisible():
                    try:
                        w.close()
                    except Exception:
                        pass
            self.h.app.menu_scene_pos = None
            if proc.poll() is None:
                proc.kill()

        if beat.screenshot and screenshot_dir is not None and last_captured_frame[0] is not None:
            shot_path = screenshot_dir / f"{beat.screenshot}.webp"
            self._save_webp(last_captured_frame[0], shot_path)
            return shot_path
        return None

    def _resolve_point(
        self,
        to: list[float] | None = None,
        widget: str | None = None,
        node: str | None = None,
    ) -> tuple[float, float]:
        if to is not None:
            return (float(to[0]), float(to[1]))
        if widget is not None:
            rect = self._find_widget_rect(widget)
            if rect is not None:
                return (rect.center().x(), rect.center().y())
        if node is not None:
            rect = self._find_node_rect(node)
            if rect is not None:
                return (rect.center().x(), rect.center().y())
        return self.cursor_pos

    def _breadcrumb_rect(self) -> Any:
        """The whole breadcrumb, in window pixels."""
        from PySide6.QtCore import QRectF
        from pixelref.builtins.subcanvas.ui import Breadcrumb

        view = self.view()
        box, _parts = Breadcrumb(None, self.h.session.services.get("subcanvas.levels")).layout(view)
        top_left = self.h.window.mapFromGlobal(view.viewport().mapToGlobal(box.topLeft().toPoint()))
        return QRectF(top_left.x(), top_left.y(), box.width(), box.height())

    def _breadcrumb_point(self, label: str) -> tuple[float, float]:
        """Where the breadcrumb segment ``label`` (e.g. ``Board``) is, in window pixels."""
        from pixelref.builtins.subcanvas.ui import Breadcrumb

        view = self.view()
        _box, parts = Breadcrumb(None, self.h.session.services.get("subcanvas.levels")).layout(view)
        for rect, text, _board in parts:
            if text == label:
                pt = self.h.window.mapFromGlobal(view.viewport().mapToGlobal(rect.center().toPoint()))
                return (float(pt.x()), float(pt.y()))
        raise ValueError(f"No breadcrumb segment {label!r}; showing {[t for _r, t, _b in parts]}")


def resolve_beat_anchors(beat: BeatSpec, t_entry: dict[str, Any]) -> BeatSpec:
    """Return ``beat`` with narration-anchored action times resolved to seconds."""
    import dataclasses

    from .align import AnchorError, beat_words, resolve_actions

    words = beat_words(t_entry, beat.narration)
    try:
        actions = resolve_actions(beat.actions, words)
    except AnchorError as exc:
        raise AnchorError(f"{beat.id}: {exc}") from exc
    total = float(t_entry.get("total_duration", 0.0))
    for act in actions:
        if act.type == "wait_until" and total and float(act.params.get("time", 0.0)) > total:
            print(f"warning: {beat.id}: wait_until {act.params['time']:.2f}s is past the beat end ({total:.2f}s)")
    return dataclasses.replace(beat, actions=actions)


def record_episode(
    ep_id_or_slug: str,
    *,
    mode: str = "offscreen",
    out_root: Path | None = None,
    screenshot_dir: Path | None = None,
    only_missing: bool = False,
    beats: list[str] | set[str] | None = None,
    unapproved_only: bool = False,
    draft: bool = False,
) -> dict[str, Any]:
    """Record selected or all beats of an episode synchronized to timings.json."""
    manifest = load_manifest()
    ep: EpisodeSpec = load_episode(ep_id_or_slug)
    ep_build = (out_root or BUILD_DIR) / ep.id
    timings_path = ep_build / "audio" / "timings.json"
    if not timings_path.exists():
        raise FileNotFoundError(f"Missing timings.json at {timings_path}; run `tts` first.")
    timings = json.loads(timings_path.read_text(encoding="utf-8"))

    assets = ensure_all_sample_assets()
    assets.update(ensure_aov_pack())
    clips_dir = ep_build / "clips"
    clips_dir.mkdir(parents=True, exist_ok=True)
    shots_out = screenshot_dir or (IMAGES_DIR / ep.id)

    chapter_index_by_id = {c.id: idx + 1 for idx, c in enumerate(ep.chapters)}
    beats_by_id = {b.id: b for b in ep.beats}

    selected_ids: set[str] | None = None
    if beats is not None:
        selected_ids = {str(b).strip() for b in beats if str(b).strip()}
        unknown = sorted(selected_ids - set(beats_by_id))
        if unknown:
            raise ValueError(f"Unknown beat id(s) for {ep.id!r}: {unknown}")
    if unapproved_only:
        from .review_server import unapproved_beats

        unapp = set(unapproved_beats(ep))
        for bid in beats_by_id:
            if not (clips_dir / f"{bid}.mp4").exists():
                unapp.add(bid)
        selected_ids = unapp if selected_ids is None else (selected_ids & unapp)

    width = int(manifest.video.get("width", 1920))
    height = int(manifest.video.get("height", 1080))
    fps = 15 if draft else int(manifest.video.get("fps", 30))

    prev_manifest_path = ep_build / "recording_manifest.json"
    prev_manifest: dict[str, Any] = {}
    if (only_missing or selected_ids is not None) and prev_manifest_path.exists():
        try:
            prev_manifest = json.loads(prev_manifest_path.read_text(encoding="utf-8"))
        except Exception:
            prev_manifest = {}
    prev_timelines: dict[str, list[dict[str, Any]]] = dict(prev_manifest.get("action_timelines", {}))
    prev_shots: dict[str, str] = dict(prev_manifest.get("screenshots", {}))
    prev_quality: dict[str, str] = dict(prev_manifest.get("beat_quality", {}))

    recorder = TutorialRecorder(mode=mode, width=width, height=height, fps=fps, draft=draft)
    recorder.theme = dict(manifest.theme)
    hero_shot: Path | None = None
    saved_shots: dict[str, str] = {}
    action_timelines: dict[str, list[dict[str, Any]]] = {}
    beat_quality: dict[str, str] = {}
    recorded_ids: list[str] = []
    try:
        for t_entry in timings["beats"]:
            bid = t_entry["id"]
            beat = beats_by_id[bid]
            clip_path = clips_dir / f"{bid}.mp4"
            expected_shot = (shots_out / f"{beat.screenshot}.webp") if beat.screenshot else None
            skip_subset = selected_ids is not None and bid not in selected_ids
            skip_existing = only_missing and clip_path.exists() and (expected_shot is None or expected_shot.exists())
            if skip_subset or skip_existing:
                if bid in prev_timelines:
                    action_timelines[bid] = prev_timelines[bid]
                if bid in prev_quality:
                    beat_quality[bid] = prev_quality[bid]
                elif clip_path.exists():
                    beat_quality[bid] = "hq"
                if expected_shot is not None and expected_shot.exists():
                    saved_shots[beat.id] = str(expected_shot)
                    if beat.hero_screenshot or hero_shot is None:
                        hero_shot = expected_shot
                elif bid in prev_shots:
                    saved_shots[beat.id] = prev_shots[bid]
                continue
            beat = resolve_beat_anchors(beat, t_entry)
            shot = recorder.record_beat(
                beat,
                float(t_entry["total_duration"]),
                clip_path,
                assets,
                screenshot_dir=shots_out,
                chapter_index=chapter_index_by_id.get(beat.chapter, 1),
            )
            recorded_ids.append(bid)
            action_timelines[beat.id] = list(recorder.last_action_log)
            beat_quality[beat.id] = "draft" if draft else "hq"
            if shot is not None:
                saved_shots[beat.id] = str(shot)
                if beat.hero_screenshot or hero_shot is None:
                    hero_shot = shot
    finally:
        recorder.close()

    manifest_out = {
        "episode": ep.id,
        "hero_screenshot": str(hero_shot) if hero_shot else str(prev_manifest.get("hero_screenshot", "")),
        "screenshots": saved_shots,
        "action_timelines": action_timelines,
        "beat_quality": beat_quality,
        "recorded_beats": recorded_ids,
    }
    (ep_build / "recording_manifest.json").write_text(json.dumps(manifest_out, indent=2), encoding="utf-8")
    return manifest_out
