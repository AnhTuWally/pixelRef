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


def test_wf01_aov_pack_boards_and_storyboard_html() -> None:
    from pixelref.builtins.exr.decode import layer_table
    from pixelref.core.imagesize import file_exr_info
    from tools.tutorials.exr_art import ensure_aov_pack
    from tools.tutorials.storyboard import render_gh_pages_html, render_storyboard_html

    assert validate_episode("wf01", check_shortcuts=True) == []

    pack_dir = tmp_dir()
    pack = ensure_aov_pack(out_dir=pack_dir)
    for key in ("copper_v003", "jade_v002", "obsidian_v004"):
        info = file_exr_info(str(pack[key]))
        assert info is not None and info.size == (1024, 576)
        assert list(layer_table(info).keys()) == ["", "diffuse", "normal", "specular", "Z"]

    boards_dir = tmp_dir()
    built = build_episode_boards("wf01", out_dir=boards_dir)
    assert len(built) == 4
    assert (boards_dir / "wf01_basic.pxref").exists()
    tmpl_board = boards_dir / "wf01_template.pxref"
    assert tmpl_board.exists()

    # Check multi-EXR batch sheet validation and OCIO colour preservation on the template board
    check = subprocess.run(
        [
            sys.executable,
            "-m",
            "pixelref",
            "render",
            str(tmpl_board),
            "--sheets",
            str(pack["lookdev_batch_json"]),
            "--check",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "3 sheets OK" in check.stdout

    # Verify OCIO board settings and slot-level Raw lock survive opening
    h = Harness()
    try:
        assert h.open(tmpl_board)
        ocio_info = h.run("ocio.info")
        assert ocio_info["mode"] == "ocio"
        assert ocio_info["input"] == "ACEScg"
        assert ocio_info["source"] == "board"
        assert h.attr("slot_normal", "colorspace") == "Raw"
        assert h.attr("slot_depth", "colorspace") == "Raw"
        assert h.attr("slot_depth", "exposure") == -2.5
    finally:
        h.close()

    ep = load_episode("wf01")
    timings = synthesize_episode(ep, engine_name="dry-run", force=True, out_root=tmp_dir())
    site_out = tmp_dir()
    html_file = render_storyboard_html(ep, timings, site_dir=site_out)
    html_text = html_file.read_text(encoding="utf-8")
    assert "Artist Guide" in html_text
    assert "Video Storyboard" in html_text
    assert "b02_search_render_area" in html_text
    assert "b03_config_title_preset" in html_text
    assert "b08_add_macbeth" in html_text
    assert "b10_pick_aov_passes" in html_text
    assert "b15_outro_card" in html_text

    gh_dir = tmp_dir()
    gh_html = render_gh_pages_html(ep, timings, gh_pages_dir=gh_dir)
    gh_text = gh_html.read_text(encoding="utf-8")
    assert gh_html.name == "aov-contact-sheets.html"
    assert "../assets/css/style.css" in gh_text
    assert "../tutorials/" in gh_text
    assert "Video Storyboard" in gh_text


def test_chunk_review_workflow_state_draft_mux_and_range_server() -> None:
    import threading
    import urllib.request
    from http.server import ThreadingHTTPServer

    from tools.tutorials.editor import mux_beats
    from tools.tutorials.recorder import record_episode
    from tools.tutorials.review_server import (
        load_review,
        make_review_handler,
        review_path_for,
        save_review,
        set_chunk_review,
        unapproved_beats,
    )

    ep_real = load_episode("wf01")
    work = tmp_dir()
    # Point a shallow copy at tmp_dir so review.json stays isolated from repo files
    ep_tmp = EpisodeSpec(
        id=ep_real.id,
        slug=ep_real.slug,
        track=ep_real.track,
        number=ep_real.number,
        title=ep_real.title,
        short_title=ep_real.short_title,
        subtitle=ep_real.subtitle,
        board=ep_real.board,
        end_board=ep_real.end_board,
        chapters=ep_real.chapters,
        beats=ep_real.beats[:2],
        path=work / "episode.yaml",
    )

    rev = load_review(ep_tmp)
    assert len(rev["chunks"]) == 2
    assert unapproved_beats(ep_tmp) == ["b01_intro_card", "b02_search_render_area"]
    set_chunk_review(ep_tmp, "b01_intro_card", status="approved", notes="Looks sharp")
    save_review(ep_tmp, load_review(ep_tmp))
    assert review_path_for(ep_tmp).exists()
    assert unapproved_beats(ep_tmp) == ["b02_search_render_area"]

    # Selective draft recording + fast single-beat muxing in isolated out_root
    out_root = tmp_dir()
    mini = EpisodeSpec(
        id="ep01",
        slug="ep01-first-board",
        track=1,
        number=1,
        title="Draft Chunk Test",
        short_title="Draft Test",
        subtitle="Fast draft test",
        board="",
        end_board="",
        chapters=load_episode("ep01").chapters[:1],
        beats=load_episode("ep01").beats[:1],
        path=work / "ep01_episode.yaml",
    )
    synthesize_episode(mini, engine_name="dry-run", force=True, out_root=out_root)
    rec = record_episode("ep01", beats=["b01_welcome"], draft=True, out_root=out_root)
    assert rec["recorded_beats"] == ["b01_welcome"]
    assert rec["beat_quality"]["b01_welcome"] == "draft"
    muxed = mux_beats("ep01", beats=["b01_welcome"], draft=True, out_root=out_root)
    assert len(muxed) == 1 and muxed[0].exists()

    # HTTP server + 206 Byte-Range streaming check
    handler = make_review_handler("ep01", out_root=out_root)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        html_body = urllib.request.urlopen(f"http://127.0.0.1:{port}/").read().decode("utf-8")
        assert "Chunk Review Studio" in html_body

        state = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/state").read().decode("utf-8"))
        assert state["total_beats"] >= 1
        b01_row = next(r for r in state["beats"] if r["id"] == "b01_welcome")
        assert b01_row["quality"] == "draft" and b01_row["media_url"]

        req = urllib.request.Request(
            f"http://127.0.0.1:{port}{b01_row['media_url']}",
            headers={"Range": "bytes=0-511"},
        )
        with urllib.request.urlopen(req) as resp:
            assert resp.status == 206
            assert resp.headers.get("Accept-Ranges") == "bytes"
            assert len(resp.read()) == 512
    finally:
        srv.shutdown()
        srv.server_close()


