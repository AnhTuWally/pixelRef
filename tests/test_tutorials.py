"""Tests for the pixelRef tutorial pipeline (schema, live shortcuts, boards, TTS & video)."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from harness import Harness, tmp_dir  # noqa: E402
from tools.tutorials.board_builder import build_episode_boards  # noqa: E402
from tools.tutorials.editor import clip_to_gif, edit_episode  # noqa: E402
from tools.tutorials.recorder import TutorialRecorder  # noqa: E402
from tools.tutorials.schema import (  # noqa: E402
    EpisodeSpec,
    load_episode,
    load_manifest,
    load_pronunciation,
    parse_script_md,
    validate_episode,
)
from tools.tutorials.tts import get_engine, normalize_for_tts, synthesize_episode  # noqa: E402


def test_manifest_and_episode01_valid_against_live_keymap() -> None:
    manifest = load_manifest()
    assert manifest.locale == "en-AU"
    assert manifest.tts["engine"] == "gemini-tts"
    assert manifest.tts["voice"] == "voice_oeiuak50xmbi"
    assert manifest.music["enabled"] is True
    assert len(manifest.episodes) == 14

    errors = validate_episode("ep01", check_shortcuts=True)
    assert errors == [], f"Unexpected validation errors: {errors}"

    ep2_errors = validate_episode("ep02", check_shortcuts=True)
    assert ep2_errors == [], f"Unexpected ep02 validation errors: {ep2_errors}"

    ep3_errors = validate_episode("ep03", check_shortcuts=True)
    assert ep3_errors == [], f"Unexpected ep03 validation errors: {ep3_errors}"


def test_cosy_bgm_generates_clean_stereo_wav() -> None:
    import wave
    from tools.tutorials.music import generate_cosy_bgm

    wav_path = tmp_dir() / "cosy_test.wav"
    generate_cosy_bgm(wav_path)
    assert wav_path.exists() and wav_path.stat().st_size > 100_000
    with wave.open(str(wav_path), "rb") as wf:
        assert wf.getnchannels() == 2
        assert wf.getframerate() == 48000
        assert wf.getnframes() > 48000 * 30


def test_tts_pronunciation_and_dry_run_captions() -> None:
    rules = load_pronunciation()
    spoken = normalize_for_tts("Press Ctrl+Z in pixelRef, or open a .pxref and .pur file!", rules)
    assert "Control Zed" in spoken
    assert "Pixel Ref" in spoken
    assert "dot P X ref" in spoken
    assert "dot purr" in spoken

    ep = load_episode("ep01")
    out_root = tmp_dir()
    timings = synthesize_episode(ep, engine_name="dry-run", force=True, out_root=out_root)
    assert len(timings["beats"]) == len(ep.beats)

    srt = out_root / "ep01" / "ep01.srt"
    vtt = out_root / "ep01" / "ep01.vtt"
    assert srt.exists() and "WEBVTT" in vtt.read_text(encoding="utf-8")
    assert all(Path(b["audio_path"]).exists() for b in timings["beats"])


def test_ep01_boards_build_and_open_cleanly() -> None:
    out_dir = tmp_dir()
    built = build_episode_boards("ep01", out_dir=out_dir)  # never into the committed docs/tutorials/boards
    assert len(built) == 2
    start_board, end_board = built
    assert start_board.exists() and end_board.exists()
    assert start_board.parent == out_dir and end_board.parent == out_dir

    h = Harness()
    try:
        assert h.open(start_board)
        start_images = h.nodes_of("image")
        assert len(start_images) == 4
        assert "photo_fennec" in start_images

        assert h.open(end_board)
        end_images = h.nodes_of("image")
        assert len(end_images) == 6
    finally:
        h.close()


def test_recorder_and_editor_smoke_mp4() -> None:
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        from harness import skip

        skip("ffmpeg/ffprobe not installed")

    out_root = tmp_dir()
    ep_full = load_episode("ep01")
    mini = EpisodeSpec(
        id="ep01",
        slug=ep_full.slug,
        track=1,
        number=1,
        title="Smoke Test",
        short_title="Smoke Test",
        subtitle="Quick smoke test",
        board=ep_full.board,
        end_board=ep_full.end_board,
        chapters=ep_full.chapters[:2],
        beats=ep_full.beats[:2],
        path=out_root / "ep01_smoke" / "episode.yaml",
    )
    mini.path.parent.mkdir(parents=True, exist_ok=True)
    # Use dry-run TTS for fast offline test
    timings = synthesize_episode(mini, engine_name="dry-run", force=True, out_root=out_root)
    clips_dir = out_root / "ep01" / "clips"
    shots_dir = out_root / "shots"

    rec = TutorialRecorder(mode="offscreen", width=1280, height=720, fps=15)
    try:
        from tools.tutorials.board_builder import ensure_all_sample_assets

        assets = ensure_all_sample_assets()
        for t_entry, beat in zip(timings["beats"], mini.beats):
            rec.record_beat(
                beat,
                min(1.6, float(t_entry["total_duration"])),
                clips_dir / f"{beat.id}.mp4",
                assets,
                screenshot_dir=shots_dir,
            )
    finally:
        rec.close()

    assert (shots_dir / "01_start_panel.webp").exists()
    assert (clips_dir / "b01_welcome.mp4").exists()

    probe = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "stream=codec_type,codec_name,width,height",
            "-of",
            "json",
            str(clips_dir / "b01_welcome.mp4"),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    info = json.loads(probe.stdout)
    v_stream = next(s for s in info["streams"] if s["codec_type"] == "video")
    assert v_stream["codec_name"] == "h264"
    assert v_stream["width"] == 1280 and v_stream["height"] == 720

    gif_out = out_root / "smoke.gif"
    clip_to_gif(clips_dir / "b01_welcome.mp4", gif_out, duration_s=1.0, fps=10, width=640)
    assert gif_out.exists() and gif_out.stat().st_size > 5_000


def test_script_md_overrides_episode_narration() -> None:
    sample_md = tmp_dir() / "script.md"
    sample_md.write_text(
        """# Title
<!-- hidden comment -->
## b01_welcome
> [On screen: Title card]

Hey there... um, welcome in!

---

## b02_start_panel (optional note)
> [On screen: Start card]
Look at this cosy card.
""",
        encoding="utf-8",
    )
    parsed = parse_script_md(sample_md)
    assert parsed["b01_welcome"] == "Hey there... um, welcome in!"
    assert parsed["b02_start_panel"] == "Look at this cosy card."

    ep = load_episode("ep01")
    assert "um, twenty reference photos" in ep.beats[0].narration


def test_gemini_tts_engine_registration_and_cache_key() -> None:
    engine = get_engine("gemini-tts")
    assert engine.name == "gemini-tts"
    assert engine.extension == ".wav"
    assert engine.voice == "voice_oeiuak50xmbi"

    k1 = engine.cache_key("Hello Pixel Ref!")
    k2 = engine.cache_key("Hello Pixel Ref! Again.")
    assert k1 != k2

    styled = get_engine("gemini-tts")
    styled.style = "calm and quiet"  # type: ignore[attr-defined]
    assert styled.cache_key("Hello Pixel Ref!") != k1
