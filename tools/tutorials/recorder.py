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

    def __init__(self, *, mode: str = "offscreen", width: int = 1920, height: int = 1080, fps: int = 30) -> None:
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

        from PySide6.QtWidgets import QGraphicsView
        from harness import APP, Harness

        self.APP = APP
        self.h = Harness()
        self.width = width
        self.height = height
        self.fps = fps
        self.h.window.resize(width, height)
        self.h.app.set_status("")
        view = self.view()
        if view is not None:
            view.setCacheMode(QGraphicsView.CacheNone)
        self.settle(0.5)

        self.cursor_pos: tuple[float, float] = (width * 0.52, height * 0.52)
        self.theme: dict[str, str] = {}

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

    def _grab_window_frame(self, *, live_tick: bool = True) -> Any:
        """Pump Qt events (advancing live GIFs/animations) and grab a fresh window frame."""
        from PySide6.QtCore import QPoint
        from PySide6.QtGui import QPainter
        from PySide6.QtWidgets import QWidget

        if live_tick:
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

    def _find_widget(self, target: str) -> Any:
        from PySide6.QtWidgets import QWidget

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
        return QRectF(top_left.x(), top_left.y(), found.width(), found.height())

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
            "medium",
            "-crf",
            "18",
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
        from PySide6.QtGui import QImage, QMouseEvent

        from .art import render_chapter_card, render_outro_card, render_title_card

        total_frames = max(15, int(round(duration_s * self.fps)))
        proc = self._spawn_ffmpeg(out_mp4)
        frames_written = 0
        spotlight_rect: QRectF | None = None
        spotlight_node: str | None = None
        spotlight_label = ""
        last_captured_frame: list[Any] = [None]
        card_mode: ActionSpec | None = None
        active_menus: list[Any] = []
        active_keycap = beat.keycap
        keycap_override_active = False
        keycap_pulse_start: int | None = None
        PULSE_FRAMES = 14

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
            for i in range(n_frames):
                if frames_written >= total_frames:
                    break
                t_local = i / max(1, n_frames - 1)
                img = render_fn(i, t_local)
                if spotlight_node is not None:
                    spotlight_rect = self._find_node_rect(spotlight_node)
                ripple_t = (i / max(1, ripple_frames)) if (ripple_frames > 0 and i < ripple_frames) else None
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
                    save_screenshot_slot=last_captured_frame if frames_written <= int(total_frames * 0.86) else None,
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

        def smooth_frame_camera(target_nodes: list[str] | None, dur_s: float) -> None:
            view = self.view()
            cam0 = view.camera()
            c0 = list(cam0["center"])
            z0 = float(cam0["zoom"])
            rot0 = float(cam0["rotation"])
            if target_nodes:
                self.run("navigation.frame", target_nodes)
            else:
                self.run("navigation.frame_all")
            self.APP.processEvents()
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
                        )

                    write_step_frames(rem, render_fn=_draw_card, show_cursor=False)
                    continue

                if atype == "new_empty_board":
                    self.h.app.set_status("")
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
                    src_img = QImage(str(fpath))
                    img_w = max(1, src_img.width())
                    img_h = max(1, src_img.height())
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

                    name = self.run("image.import_image", str(fpath), translate=pos, centered=False)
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
                    if params.get("all"):
                        self.run("navigation.frame_all")
                    else:
                        self.run("navigation.frame", list(params.get("nodes", [])))
                    self.settle(0.15)
                elif atype == "smooth_frame":
                    targets = None if params.get("all") else list(params.get("nodes", []))
                    smooth_frame_camera(targets, float(params.get("duration", 0.8)))
                elif atype == "toggle_panel":
                    self.run("panels.toggle_all")
                    if params.get("clear_highlight"):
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
                elif atype == "move_cursor":
                    dest = self._resolve_point(params.get("to"), params.get("widget"), params.get("node"))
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

                    open_hold = float(params.get("open_hold", 1.5))
                    n_open = min(max(4, int(round(open_hold * self.fps))), max(0, total_frames - frames_written))
                    if n_open > 0:
                        write_step_frames(n_open, render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True))

                    query = str(params.get("query", "crop"))
                    type_dur = float(params.get("type_duration", 1.1))
                    n_type = min(max(len(query) * 3, int(round(type_dur * self.fps))), max(0, total_frames - frames_written))
                    if query and n_type > 0:
                        last_len = [0]

                        def _type_step(_i: int, t: float, q: str = query, m: Any = menu) -> Any:
                            cnt = max(1, min(len(q), int(math.ceil(t * len(q) + 1e-6))))
                            if cnt != last_len[0]:
                                last_len[0] = cnt
                                m.field.setText(q[:cnt])
                                m.adjustSize()
                                self.APP.processEvents()
                            return self._grab_window_frame(live_tick=True)

                        write_step_frames(n_type, render_fn=_type_step)

                    result_hold = float(params.get("result_hold", 2.2))
                    n_res = min(max(4, int(round(result_hold * self.fps))), max(0, total_frames - frames_written))
                    if n_res > 0:
                        write_step_frames(n_res, render_fn=lambda _i, _t: self._grab_window_frame(live_tick=True))

                    menu.close()
                    if menu in active_menus:
                        active_menus.remove(menu)
                    self.h.app.menu_scene_pos = None
                    self.APP.processEvents()
                    if params.get("execute_action"):
                        self.run(str(params["execute_action"]))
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
                        n_type = min(max(len(query) * 3, int(round(type_dur * self.fps))), max(0, total_frames - frames_written))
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
                elif atype == "smooth_move":
                    nodes = list(params.get("nodes") or ([params["node"]] if "node" in params else []))
                    if nodes:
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
                elif atype == "wait":
                    rem = max(0, total_frames - frames_written)
                    dur_opt = params.get("duration")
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
                if w is not self.h.window and w.isVisible():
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


def record_episode(
    ep_id_or_slug: str,
    *,
    mode: str = "offscreen",
    out_root: Path | None = None,
    screenshot_dir: Path | None = None,
) -> dict[str, Any]:
    """Record every beat of an episode synchronized to timings.json."""
    manifest = load_manifest()
    ep: EpisodeSpec = load_episode(ep_id_or_slug)
    ep_build = (out_root or BUILD_DIR) / ep.id
    timings_path = ep_build / "audio" / "timings.json"
    if not timings_path.exists():
        raise FileNotFoundError(f"Missing timings.json at {timings_path}; run `tts` first.")
    timings = json.loads(timings_path.read_text(encoding="utf-8"))

    assets = ensure_all_sample_assets()
    clips_dir = ep_build / "clips"
    clips_dir.mkdir(parents=True, exist_ok=True)
    shots_out = screenshot_dir or (IMAGES_DIR / ep.id)

    chapter_index_by_id = {c.id: idx + 1 for idx, c in enumerate(ep.chapters)}
    beats_by_id = {b.id: b for b in ep.beats}

    width = int(manifest.video.get("width", 1920))
    height = int(manifest.video.get("height", 1080))
    fps = int(manifest.video.get("fps", 30))

    recorder = TutorialRecorder(mode=mode, width=width, height=height, fps=fps)
    recorder.theme = dict(manifest.theme)
    hero_shot: Path | None = None
    saved_shots: dict[str, str] = {}
    try:
        for t_entry in timings["beats"]:
            bid = t_entry["id"]
            beat = beats_by_id[bid]
            clip_path = clips_dir / f"{bid}.mp4"
            shot = recorder.record_beat(
                beat,
                float(t_entry["total_duration"]),
                clip_path,
                assets,
                screenshot_dir=shots_out,
                chapter_index=chapter_index_by_id.get(beat.chapter, 1),
            )
            if shot is not None:
                saved_shots[beat.id] = str(shot)
                if beat.hero_screenshot or hero_shot is None:
                    hero_shot = shot
    finally:
        recorder.close()

    manifest_out = {
        "episode": ep.id,
        "hero_screenshot": str(hero_shot) if hero_shot else "",
        "screenshots": saved_shots,
    }
    (ep_build / "recording_manifest.json").write_text(json.dumps(manifest_out, indent=2), encoding="utf-8")
    return manifest_out
