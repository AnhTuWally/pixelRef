"""FFmpeg video assembly, audio loudness mixing, YouTube chapters and thumbnails."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any

from . import BUILD_DIR, IMAGES_DIR
from .schema import EpisodeSpec, load_episode, load_manifest
from .tts import probe_duration


def clip_to_gif(
    video_mp4: Path,
    out_gif: Path,
    *,
    start_s: float = 0.0,
    duration_s: float = 0.0,
    fps: int = 12,
    width: int = 960,
) -> Path:
    """Convert a recorded beat MP4 slice into a crisp, compact animated GIF via two-pass palette."""
    out_gif.parent.mkdir(parents=True, exist_ok=True)
    cmd = ["ffmpeg", "-y"]
    if start_s > 0.0:
        cmd.extend(["-ss", f"{start_s:.3f}"])
    if duration_s > 0.0:
        cmd.extend(["-t", f"{duration_s:.3f}"])
    vf = (
        f"fps={fps},scale={width}:-1:flags=lanczos,"
        f"split[s0][s1];[s0]palettegen=max_colors=128:stats_mode=diff[p];"
        f"[s1][p]paletteuse=dither=bayer:bayer_scale=3"
    )
    cmd.extend(["-i", str(video_mp4), "-vf", vf, "-loop", "0", str(out_gif)])
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    return out_gif


def _fmt_yt_timestamp(seconds: float) -> str:
    total = max(0, int(round(seconds)))
    hh, rem = divmod(total, 3600)
    mm, ss = divmod(rem, 60)
    if hh > 0:
        return f"{hh}:{mm:02d}:{ss:02d}"
    return f"{mm:02d}:{ss:02d}"


def _mux_beat(
    video_in: Path,
    audio_in: Path,
    target_duration: float,
    out_mp4: Path,
    *,
    width: int = 1920,
    height: int = 1080,
    fps: int = 30,
    tempo: float = 1.0,
    pause_before: float = 0.0,
    fade_in_s: float = 0.0,
    fade_out_s: float = 0.0,
    draft: bool = False,
) -> float:
    """Conform one beat clip (automated or manual) + audio into uniform 1080p/30fps/AAC MP4."""
    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    fade_filters = ""
    if fade_in_s > 0.0:
        fade_filters += f",fade=t=in:st=0:d={fade_in_s:.3f}"
    if fade_out_s > 0.0 and target_duration > fade_out_s:
        fade_filters += f",fade=t=out:st={max(0.0, target_duration - fade_out_s):.3f}:d={fade_out_s:.3f}"
    vf = (
        f"scale={width}:{height}:force_original_aspect_ratio=decrease,"
        f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=#1e1b24,"
        f"fps={fps}{fade_filters},format=yuv420p"
    )
    tempo_filter = f"atempo={tempo:.3f}," if abs(tempo - 1.0) > 0.005 else ""
    delay_ms = max(0, int(round(pause_before * 1000)))
    delay_filter = f"adelay={delay_ms}:all=1," if delay_ms > 0 else ""
    af = f"{tempo_filter}{delay_filter}apad=whole_dur={target_duration:.3f},aresample=48000"
    cmd = [
        "ffmpeg",
        "-y",
        "-i",
        str(video_in),
        "-i",
        str(audio_in),
        "-t",
        f"{target_duration:.3f}",
        "-vf",
        vf,
        "-af",
        af,
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast" if draft else "medium",
        "-crf",
        "24" if draft else "18",
        "-c:a",
        "aac",
        "-b:a",
        "192k",
        "-ac",
        "2",
        "-ar",
        "48000",
        "-movflags",
        "+faststart",
        str(out_mp4),
    ]
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    return probe_duration(out_mp4)


def _concat_clips(
    muxed_paths: list[Path],
    out_mp4: Path,
    music_path: Path | None = None,
    *,
    music_volume: float = 0.08,
) -> None:
    """Concatenate uniform beat MP4s and mix a steady, gentle low-level background music bed."""
    concat_file = out_mp4.parent / "concat_list.txt"
    lines = [f"file '{p.resolve().as_posix()}'" for p in muxed_paths]
    concat_file.write_text("\n".join(lines) + "\n", encoding="utf-8")

    raw_concat = out_mp4.parent / f"{out_mp4.stem}_raw.mp4" if music_path else out_mp4
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(concat_file),
            "-c",
            "copy",
            "-movflags",
            "+faststart",
            str(raw_concat),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )

    if music_path and music_path.exists():
        total_dur = probe_duration(raw_concat)
        fade_start = max(0.0, total_dur - 2.5)
        filter_complex = (
            f"[0:a]aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,"
            f"loudnorm=I=-16:TP=-1.5:LRA=11[vo];"
            f"[1:a]aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,"
            f"volume={music_volume:.3f},afade=t=in:st=0:d=1.2,afade=t=out:st={fade_start:.2f}:d=2.5[bg];"
            f"[vo][bg]amix=inputs=2:duration=first:normalize=0:dropout_transition=2,"
            f"alimiter=limit=0.95[aout]"
        )
        cmd = [
            "ffmpeg",
            "-y",
            "-i",
            str(raw_concat),
            "-stream_loop",
            "-1",
            "-i",
            str(music_path),
            "-filter_complex",
            filter_complex,
            "-map",
            "0:v",
            "-map",
            "[aout]",
            "-c:v",
            "copy",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-ar",
            "48000",
            "-ac",
            "2",
            "-movflags",
            "+faststart",
            str(out_mp4),
        ]
        subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)


def _write_youtube_package(
    ep: EpisodeSpec,
    chapter_starts: list[tuple[str, float]],
    total_duration: float,
    final_mp4: Path,
    srt_path: Path,
    thumb_path: Path,
) -> Path:
    """Write YouTube metadata, exact chapter timestamps, description & tags to youtube.md."""
    yt_path = ep.path.parent / "youtube.md"
    chapters_block = "\n".join(f"{_fmt_yt_timestamp(ts)} {title}" for title, ts in chapter_starts)
    tags = ", ".join(ep.tags or ["pixelRef", "reference board", "digital art", "PureRef alternative", "art tutorial"])

    is_wf = ep.id.startswith("wf")
    # Per-episode `youtube: {titles: [...], intro: "..."}` in episode.yaml; the defaults suit any episode.
    yt = ep.youtube or {}
    titles = [str(t) for t in yt.get("titles") or []] or [
        ep.title,
        f"{ep.short_title} | pixelRef Tutorial Episode {ep.number:02d}",
    ]
    title_ideas = "\n".join(f"{i}. **{t}**" for i, t in enumerate(titles, 1))
    if yt.get("intro"):
        intro = str(yt["intro"]).strip()
    elif ep.number == 1:
        intro = ("In this cosy, zero-jargon walkthrough, we take our first steps in **pixelRef** — no scary menus, "
                 "no tech talk, just a comfy canvas for your art references!")
    else:
        intro = (f"Episode {ep.number} of our cosy, zero-jargon **pixelRef** series — no scary menus, no tech talk, "
                 "just a comfy canvas for your art references!")
    if yt.get("shortcuts"):
        shortcuts = "\n".join(f"- {line}" for line in yt["shortcuts"])
    elif ep.number == 1:
        shortcuts = '- `Ctrl + V` — Paste a picture straight from your clipboard\n- `Scroll Wheel` — Zoom smoothly in and out\n- `Space + Drag` (or Middle-Drag) — Glide around the canvas\n- `Shift + F` — Rescue yourself! Frame every picture on the board\n- `F` — Zoom straight to the picture you clicked\n- `Ctrl + S` — Save your board as one neat `.pxref` file'
    else:  # the keycaps the episode shows, once each, labelled with their step
        seen: dict[str, str] = {}
        for beat in ep.beats:
            for action in beat.actions:
                key = action.params.get("keycap") or (action.params.get("text") if action.type == "set_keycap" else None)
                if key and key not in seen:
                    seen[key] = beat.title.split("·", 1)[-1].strip()
        shortcuts = "\n".join(f"- `{k}` — {v}" for k, v in seen.items())
    pinned = str(yt.get("pinned") or "").strip() or (
        "Have you tried making your first board yet? Drop a comment if you got stuck on anything — or tell me what kind of art you're collecting references for! 🎨✨" if ep.number == 1
        else f"Which trick from {ep.short_title} will you try first? Tell me in the comments what you'd like to see next! 🎨✨")
    if is_wf:
        content = f"""# YouTube Publishing Package — {ep.title}

**Length:** {_fmt_yt_timestamp(total_duration)}  
**Video File:** `{final_mp4.as_posix()}`  
**Captions:** `{srt_path.as_posix()}`  
**Thumbnail:** `{thumb_path.as_posix()}`  

---

## Title Ideas (Pick One)
1. **{ep.title}**
2. **Asset Look Dev Contact Sheet — Multi-AOV EXR & OCIO Templates in pixelRef**
3. **Stop Rebuilding Lookdev Contact Sheets — pixelRef Workflow Guide {ep.number:02d}**

---

## Video Description (Copy & Paste)

{ep.summary or ep.subtitle}

### Practice Along
- Written guide & animated walkthrough: https://anhtuwally.github.io/pixelRef/docs/aov-contact-sheets.html
- Local storyboard & practice pack: `docs/tutorials/site/{ep.slug}/index.html`
- Practice boards: `docs/tutorials/boards/wf01_basic.pxref`, `docs/tutorials/boards/wf01_template.pxref`, `docs/tutorials/boards/wf01_aov_grid.pxref`

### Chapters
{chapters_block}

### Helpful Shortcuts From Today
- `Ctrl + Alt + E` — Export the active Render Area to PNG / JPEG / TIFF
- `Right-click → Search` — Jump straight to Render Area, Make Template, Fill Template & Batch Export
- `Tab` — Tuck side panels away for a clean full-board view
- `Shift + F` — Frame every item on the board
- `Ctrl + S` — Save your template board (including OCIO colour settings)

---

## Pinned Comment Idea
> Which renderer do you output your EXR AOVs from — multi-layer EXR or one file per pass? Grab the starter pack and let me know what template workflows you want to see next!

## Tags
`{tags}`
"""
    else:
        content = f"""# YouTube Publishing Package — {ep.title}

**Length:** {_fmt_yt_timestamp(total_duration)}  
**Video File:** `{final_mp4.as_posix()}`  
**Captions:** `{srt_path.as_posix()}`  
**Thumbnail:** `{thumb_path.as_posix()}`  

---

## Title Ideas (Pick One)
{title_ideas}

---

## Video Description (Copy & Paste)

{ep.summary or ep.subtitle}

{intro}

### Practice Along
- Written guide & screenshots: `docs/tutorials/episodes/{ep.slug}/tutorial.md`
- Practice board file: `docs/tutorials/boards/{ep.board}`

### Chapters
{chapters_block}

### Helpful Shortcuts From Today
{shortcuts}

---

## Pinned Comment Idea
> {pinned}

## Tags
`{tags}`
"""
    yt_path.write_text(content, encoding="utf-8")
    return yt_path


def _beat_fade_window(
    beat_rows: list[dict[str, Any]],
    beats_by_id: dict[str, Any],
    b_idx: int,
) -> tuple[float, float]:
    """Compute gentle fade-in / fade-out durations around title and outro cards."""
    n_beats = len(beat_rows)
    first_acts = beats_by_id[beat_rows[0]["id"]].actions if (beat_rows and beat_rows[0]["id"] in beats_by_id) else []
    last_acts = beats_by_id[beat_rows[-1]["id"]].actions if (beat_rows and beat_rows[-1]["id"] in beats_by_id) else []
    has_title = any(a.type == "title_card" for a in first_acts)
    has_outro = any(a.type == "outro_card" for a in last_acts)
    f_in = 0.35 if b_idx == 0 else (0.25 if (b_idx == 1 and has_title) else (0.30 if (b_idx == n_beats - 1 and has_outro) else 0.0))
    f_out = 0.25 if (b_idx == 0 and has_title) else (0.25 if (b_idx == n_beats - 2 and has_outro) else (0.45 if b_idx == n_beats - 1 else 0.0))
    return f_in, f_out


def mux_beats(
    ep_id_or_slug: str,
    *,
    beats: list[str] | set[str] | None = None,
    unapproved_only: bool = False,
    force: bool = True,
    draft: bool = False,
    out_root: Path | None = None,
) -> list[Path]:
    """Fast-mux targeted or unapproved beat clips into ``muxed/<beat>.mp4``."""
    manifest = load_manifest()
    ep = load_episode(ep_id_or_slug)
    ep_build = (out_root or BUILD_DIR) / ep.id
    timings_path = ep_build / "audio" / "timings.json"
    if not timings_path.exists():
        raise FileNotFoundError(f"Missing {timings_path}; run `tts` first.")
    timings = json.loads(timings_path.read_text(encoding="utf-8"))

    clips_dir = ep_build / "clips"
    manual_dir = ep_build / "manual_clips"
    muxed_dir = ep_build / "muxed"
    width = int(manifest.video.get("width", 1920))
    height = int(manifest.video.get("height", 1080))
    fps = 15 if draft else int(manifest.video.get("fps", 30))
    tempo = float(manifest.tts.get("tempo", 1.0))

    beats_by_id = {b.id: b for b in ep.beats}
    selected: set[str] | None = None
    if beats is not None:
        selected = {str(b).strip() for b in beats if str(b).strip()}
        unknown = sorted(selected - set(beats_by_id))
        if unknown:
            raise ValueError(f"Unknown beat id(s) for {ep.id!r}: {unknown}")
    if unapproved_only:
        from .review_server import unapproved_beats

        unapp = set(unapproved_beats(ep))
        selected = unapp if selected is None else (selected & unapp)

    beat_rows = timings["beats"]
    muxed_outputs: list[Path] = []
    for b_idx, entry in enumerate(beat_rows):
        bid = entry["id"]
        if selected is not None and bid not in selected:
            continue
        manual_clip = manual_dir / f"{bid}.mp4"
        auto_clip = clips_dir / f"{bid}.mp4"
        video_src = manual_clip if manual_clip.exists() else auto_clip
        if not video_src.exists():
            continue
        audio_src = Path(entry["audio_path"])
        muxed_out = muxed_dir / f"{bid}.mp4"
        src_mtime = max(video_src.stat().st_mtime, audio_src.stat().st_mtime)
        if not force and muxed_out.exists() and muxed_out.stat().st_mtime >= src_mtime:
            muxed_outputs.append(muxed_out)
            continue
        f_in, f_out = _beat_fade_window(beat_rows, beats_by_id, b_idx)
        _mux_beat(
            video_src,
            audio_src,
            float(entry["total_duration"]),
            muxed_out,
            width=width,
            height=height,
            fps=fps,
            tempo=tempo,
            pause_before=float(entry.get("pause_before", 0.0)),
            fade_in_s=f_in,
            fade_out_s=f_out,
            draft=draft,
        )
        muxed_outputs.append(muxed_out)
    return muxed_outputs


def edit_episode(
    ep_id_or_slug: str,
    *,
    music_path: Path | None = None,
    no_music: bool = False,
    out_root: Path | None = None,
    gif_dir: Path | None = None,
    skip_gifs: bool = False,
    force: bool = False,
) -> dict[str, Any]:
    """Assemble final 1080p MP4, thumbnail PNG and youtube.md cleanly (reusing up-to-date muxed chunks)."""
    manifest = load_manifest()
    ep = load_episode(ep_id_or_slug)
    ep_build = (out_root or BUILD_DIR) / ep.id
    timings_path = ep_build / "audio" / "timings.json"
    if not timings_path.exists():
        raise FileNotFoundError(f"Missing {timings_path}; run `tts` first.")
    timings = json.loads(timings_path.read_text(encoding="utf-8"))

    clips_dir = ep_build / "clips"
    manual_dir = ep_build / "manual_clips"
    muxed_dir = ep_build / "muxed"
    width = int(manifest.video.get("width", 1920))
    height = int(manifest.video.get("height", 1080))
    fps = int(manifest.video.get("fps", 30))

    rec_manifest_path = ep_build / "recording_manifest.json"
    beat_quality: dict[str, str] = {}
    if rec_manifest_path.exists():
        try:
            beat_quality = dict(json.loads(rec_manifest_path.read_text(encoding="utf-8")).get("beat_quality", {}))
        except Exception:
            beat_quality = {}

    chapter_titles = {c.id: c.title for c in ep.chapters}
    beats_by_id = {b.id: b for b in ep.beats}
    gifs_out_dir = gif_dir or (IMAGES_DIR / ep.id)
    generated_gifs: list[Path] = []
    chapter_starts: list[tuple[str, float]] = []
    seen_chapters: set[str] = set()
    muxed_paths: list[Path] = []
    elapsed = 0.0

    beat_rows = timings["beats"]
    for b_idx, entry in enumerate(beat_rows):
        bid = entry["id"]
        chap_id = entry["chapter"]
        if chap_id not in seen_chapters:
            seen_chapters.add(chap_id)
            chapter_starts.append((chapter_titles.get(chap_id, chap_id), elapsed))

        manual_clip = manual_dir / f"{bid}.mp4"
        auto_clip = clips_dir / f"{bid}.mp4"
        video_src = manual_clip if manual_clip.exists() else auto_clip
        if not video_src.exists():
            raise FileNotFoundError(f"Missing video clip for beat {bid!r}: {auto_clip}")

        beat_spec = beats_by_id.get(bid)
        if not skip_gifs and beat_spec is not None and beat_spec.gif:
            gif_path = gifs_out_dir / f"{beat_spec.gif}.gif"
            if force or not gif_path.exists() or gif_path.stat().st_mtime < video_src.stat().st_mtime:
                clip_to_gif(
                    video_src,
                    gif_path,
                    start_s=beat_spec.gif_start,
                    duration_s=beat_spec.gif_duration,
                    fps=beat_spec.gif_fps,
                    width=beat_spec.gif_width,
                )
            generated_gifs.append(gif_path)

        muxed_out = muxed_dir / f"{bid}.mp4"
        audio_src = Path(entry["audio_path"])
        src_mtime = max(video_src.stat().st_mtime, audio_src.stat().st_mtime)
        if not force and muxed_out.exists() and muxed_out.stat().st_mtime >= src_mtime and beat_quality.get(bid) != "draft":
            actual_dur = probe_duration(muxed_out)
        else:
            tempo = float(manifest.tts.get("tempo", 1.0))
            f_in, f_out = _beat_fade_window(beat_rows, beats_by_id, b_idx)
            actual_dur = _mux_beat(
                video_src,
                audio_src,
                float(entry["total_duration"]),
                muxed_out,
                width=width,
                height=height,
                fps=fps,
                tempo=tempo,
                pause_before=float(entry.get("pause_before", 0.0)),
                fade_in_s=f_in,
                fade_out_s=f_out,
            )
        muxed_paths.append(muxed_out)
        elapsed += actual_dur

    final_mp4 = ep_build / f"{ep.id}_final.mp4"
    music_cfg = manifest.music or {}
    resolved_music = music_path
    if resolved_music is None and not no_music and music_cfg.get("enabled", True):
        from .music import ensure_cosy_bgm

        resolved_music = ensure_cosy_bgm()
    _concat_clips(
        muxed_paths,
        final_mp4,
        music_path=resolved_music,
        music_volume=float(music_cfg.get("volume", 0.08)),
    )

    # Thumbnail generation (requires Qt QImage/QPainter; safe headless)
    thumb_path = ep_build / f"{ep.id}_thumbnail.png"
    rec_manifest_path = ep_build / "recording_manifest.json"
    hero_path = ""
    if rec_manifest_path.exists():
        hero_path = json.loads(rec_manifest_path.read_text(encoding="utf-8")).get("hero_screenshot", "")

    if not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY"):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

    from PySide6.QtGui import QImage
    from .art import render_thumbnail, render_title_card

    is_wf = ep.id.startswith("wf")
    card_badge = f"WORKFLOW {ep.number:02d}" if is_wf else f"EPISODE {ep.number:02d}"
    hero_img = QImage(hero_path) if hero_path and Path(hero_path).exists() else render_title_card(
        width, height, card_badge, ep.title, ep.subtitle, manifest.theme
    )
    render_thumbnail(
        hero_img,
        ep.number,
        ep.short_title if hasattr(ep, "short_title") else ep.title,
        ep.subtitle or "Beginner Artist Guide",
        thumb_path,
        manifest.theme,
        badge_text=f"WF {ep.number:02d}" if is_wf else None,
    )

    srt_path = ep_build / f"{ep.id}.srt"
    yt_path = _write_youtube_package(ep, chapter_starts, elapsed, final_mp4, srt_path, thumb_path)
    return {
        "video": final_mp4,
        "srt": srt_path,
        "thumbnail": thumb_path,
        "youtube": yt_path,
        "gifs": generated_gifs,
    }


def build_audio_preview(
    ep_id_or_slug: str,
    *,
    music_path: Path | None = None,
    no_music: bool = False,
    out_root: Path | None = None,
) -> Path:
    """Assemble full voice + steady low-level BGM preview MP3 in seconds without rendering video."""
    manifest = load_manifest()
    ep = load_episode(ep_id_or_slug)
    ep_build = (out_root or BUILD_DIR) / ep.id
    timings_path = ep_build / "audio" / "timings.json"
    if not timings_path.exists():
        raise FileNotFoundError(f"Missing {timings_path}; run `tts {ep.id}` first.")
    timings = json.loads(timings_path.read_text(encoding="utf-8"))

    preview_dir = ep_build / "audio" / "padded"
    preview_dir.mkdir(parents=True, exist_ok=True)
    tempo = float(manifest.tts.get("tempo", 1.0))
    tempo_filter = f"atempo={tempo:.3f}," if abs(tempo - 1.0) > 0.005 else ""

    padded_parts: list[Path] = []
    for entry in timings["beats"]:
        bid = entry["id"]
        src_audio = Path(entry["audio_path"])
        target_dur = float(entry["total_duration"])
        delay_ms = max(0, int(round(float(entry.get("pause_before", 0.0)) * 1000)))
        delay_filter = f"adelay={delay_ms}:all=1," if delay_ms > 0 else ""
        padded = preview_dir / f"{bid}_pad.wav"
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-i",
                str(src_audio),
                "-t",
                f"{target_dur:.3f}",
                "-af",
                f"{tempo_filter}{delay_filter}apad=whole_dur={target_dur:.3f},aresample=48000",
                "-ar",
                "48000",
                "-ac",
                "2",
                str(padded),
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        padded_parts.append(padded)

    concat_txt = preview_dir / "concat.txt"
    concat_txt.write_text("\n".join(f"file '{p.resolve().as_posix()}'" for p in padded_parts) + "\n", encoding="utf-8")
    voice_only = preview_dir / f"{ep.id}_voice_only.wav"
    subprocess.run(
        ["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(concat_txt), "-c", "copy", str(voice_only)],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )

    music_cfg = manifest.music or {}
    resolved_music = music_path
    if resolved_music is None and not no_music and music_cfg.get("enabled", True):
        from .music import ensure_cosy_bgm

        resolved_music = ensure_cosy_bgm()

    out_mp3 = ep_build / f"{ep.id}_audio_preview.mp3"
    if resolved_music and resolved_music.exists():
        total_dur = probe_duration(voice_only)
        fade_start = max(0.0, total_dur - 2.5)
        vol = float(music_cfg.get("volume", 0.08))
        filter_complex = (
            f"[0:a]aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,"
            f"loudnorm=I=-16:TP=-1.5:LRA=11[vo];"
            f"[1:a]aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,"
            f"volume={vol:.3f},afade=t=in:st=0:d=1.2,afade=t=out:st={fade_start:.2f}:d=2.5[bg];"
            f"[vo][bg]amix=inputs=2:duration=first:normalize=0:dropout_transition=2,"
            f"alimiter=limit=0.95[aout]"
        )
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-i",
                str(voice_only),
                "-stream_loop",
                "-1",
                "-i",
                str(resolved_music),
                "-filter_complex",
                filter_complex,
                "-map",
                "[aout]",
                "-c:a",
                "libmp3lame",
                "-b:a",
                "192k",
                str(out_mp3),
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
    else:
        subprocess.run(
            ["ffmpeg", "-y", "-i", str(voice_only), "-af", "loudnorm=I=-16:TP=-1.5:LRA=11", "-b:a", "192k", str(out_mp3)],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
    return out_mp3
