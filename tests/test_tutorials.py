"""Tests for the pixelRef tutorial pipeline (schema, live shortcuts, boards, TTS & video)."""

from __future__ import annotations

import functools
import json
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from harness import Harness, skip, tmp_dir  # noqa: E402
from tools.tutorials.board_builder import build_episode_boards  # noqa: E402
from tools.tutorials.editor import clip_to_gif, edit_episode  # noqa: E402
from tools.tutorials.recorder import TutorialRecorder  # noqa: E402
from tools.tutorials.schema import (  # noqa: E402
    EpisodeSpec,
    collect_live_shortcuts,
    load_episode,
    load_manifest,
    load_pronunciation,
    parse_script_md,
    validate_episode,
)
from tools.tutorials.tts import get_engine, normalize_for_tts, synthesize_episode  # noqa: E402


def _need_ffmpeg() -> None:
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        skip("ffmpeg/ffprobe not installed")


def test_manifest_and_episode01_valid_against_live_keymap() -> None:
    manifest = load_manifest()
    assert manifest.locale == "en-AU"
    assert manifest.tts["engine"] == "gemini-tts"
    assert manifest.tts["voice"] == "voice_oeiuak50xmbi"
    assert manifest.music["enabled"] is True
    assert len(manifest.episodes) == 14

    live = collect_live_shortcuts()  # starts the app: once for the three
    errors = validate_episode("ep01", check_shortcuts=True, live_shortcuts=live)
    assert errors == [], f"Unexpected validation errors: {errors}"

    ep2_errors = validate_episode("ep02", check_shortcuts=True, live_shortcuts=live)
    assert ep2_errors == [], f"Unexpected ep02 validation errors: {ep2_errors}"

    ep3_errors = validate_episode("ep03", check_shortcuts=True, live_shortcuts=live)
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


@functools.cache
def _ep01_dry_run():
    """ep01 spoken by the dry-run engine: (episode, output folder, timings). Its 13 beats start ffmpeg and
    ffprobe once each, so the tests that only read the result share it."""
    _need_ffmpeg()
    ep, out_root = load_episode("ep01"), tmp_dir()
    return ep, out_root, synthesize_episode(ep, engine_name="dry-run", force=True, out_root=out_root)


def test_tts_pronunciation() -> None:
    rules = load_pronunciation()
    spoken = normalize_for_tts(
        "Press Ctrl+Z, Alt+', or Ctrl+Up in pixelRef, or open GIF, GIFs, .pxref, and .pur files!", rules
    )
    assert "Control Zed" in spoken
    assert "Alt Apostrophe" in spoken
    assert "Control Up" in spoken
    assert "Pixel Ref" in spoken
    assert "jif," in spoken
    assert "jifs," in spoken
    assert "dot P X ref" in spoken
    assert "dot purr" in spoken


def test_dry_run_captions() -> None:
    ep, out_root, timings = _ep01_dry_run()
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
    _need_ffmpeg()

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


def test_wf01_aov_pack_boards_and_storyboard_html(monkeypatch) -> None:
    from pixelref.builtins.exr.decode import layer_table
    from pixelref.core.imagesize import file_exr_info
    from tools.tutorials import board_builder
    from tools.tutorials.exr_art import ensure_aov_pack
    from tools.tutorials.storyboard import render_gh_pages_html, render_storyboard_html

    assert validate_episode("wf01", check_shortcuts=True) == []

    pack_dir = tmp_dir()
    pack = ensure_aov_pack(out_dir=pack_dir)
    for key in ("copper_v003", "jade_v002", "obsidian_v004"):
        info = file_exr_info(str(pack[key]))
        assert info is not None and info.size == (1024, 576)
        assert list(layer_table(info).keys()) == ["", "diffuse", "normal", "specular", "Z"]

    # The boards use this pack: by default the builder writes the committed one's lists again.
    monkeypatch.setattr(board_builder, "ensure_aov_pack", lambda force=False: pack)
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

    _need_ffmpeg()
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


def test_chunk_review_workflow_state_draft_mux_and_range_server(monkeypatch) -> None:
    import threading
    import urllib.request
    from http.server import ThreadingHTTPServer

    from tools.tutorials.editor import mux_beats
    from tools.tutorials import recorder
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

    _need_ffmpeg()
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
    # ep01 needs no AOV pack, and the default writes the committed one's lists again.
    monkeypatch.setattr(recorder, "ensure_aov_pack", dict)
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
        assert "Review Studio" in html_body and "data-stage=\"voice\"" in html_body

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




def test_word_timing_maps_spoken_engine_cues_onto_script_words() -> None:
    from tools.tutorials.align import time_script_words

    narration = "Open pixelRef and press Ctrl+Z now."
    # Engine cues follow the *spoken* text (pronunciation rules split/rename words).
    spoken = ["Open", "Pixel", "Ref", "and", "press", "Control", "Zed", "now"]
    cues = [{"start": i * 0.5, "end": i * 0.5 + 0.4, "text": w} for i, w in enumerate(spoken)]
    words = time_script_words(narration, cues, audio_duration=4.0)

    assert [w["token"] for w in words] == ["open", "pixelref", "and", "press", "ctrlz", "now"]
    by_tok = {w["token"]: w for w in words}
    assert by_tok["open"]["start"] == 0.0
    assert by_tok["press"]["start"] == 2.0  # matched exactly
    assert by_tok["now"]["start"] == 3.5
    # Unmatched words are interpolated between their matched neighbours.
    assert 0.4 <= by_tok["pixelref"]["start"] < by_tok["and"]["start"] == 1.5
    assert 2.4 <= by_tok["ctrlz"]["start"] < 3.5
    starts = [w["start"] for w in words]
    assert starts == sorted(starts)

    # No cues: estimated across the audio, still ordered and inside it.
    est = time_script_words(narration, [], audio_duration=3.0)
    assert len(est) == 6 and est[0]["start"] == 0.0 and est[-1]["end"] <= 3.0


def test_narration_anchors_resolve_validate_and_suggest() -> None:
    from tools.tutorials.align import (
        AnchorError,
        check_anchor,
        resolve_actions,
        suggest_anchor,
        time_script_words,
    )
    from tools.tutorials.schema import ActionSpec

    narration = "Right-click anywhere, type render, then drag across your board to draw a frame."
    cues = [{"start": i * 0.5, "end": i * 0.5 + 0.45, "text": t} for i, t in enumerate(
        "right click anywhere type render then drag across your board to draw a frame".split())]
    words = time_script_words(narration, cues, 8.0)
    for w in words:  # beat-relative timeline: shift by pause_before
        w["start"] += 0.3
        w["end"] += 0.3

    actions = [
        ActionSpec("context_menu_search", {"at": "Right-click", "query": "render"}),
        ActionSpec("draw_render_area", {
            "at": {"at": "drag across", "offset": -0.2},
            "tab_wait_until": "draw a frame",
            "resize_wait_until": {"at": "draw a frame", "edge": "end", "offset": 0.1},
        }),
        ActionSpec("show_fill_template", {"drops": [{"wait_until": "your board"}, {"wait_until": 1.25}]}),
        ActionSpec("wait_until", {"time": "type render"}),
    ]
    out = resolve_actions(actions, words)
    assert [a.type for a in out] == [
        "wait_until", "context_menu_search", "wait_until", "draw_render_area", "show_fill_template", "wait_until"]
    assert out[0].params == {"time": 0.3} and "at" not in out[1].params
    assert out[2].params["time"] == round(0.3 + 3.0 - 0.2, 3)
    assert out[3].params["tab_wait_until"] == 0.3 + 5.5
    assert out[3].params["resize_wait_until"] == round(0.3 + 6.5 + 0.45 + 0.1, 3)
    assert out[4].params["drops"] == [{"wait_until": 0.3 + 4.0}, {"wait_until": 1.25}]
    assert out[5].params["time"] == 0.3 + 1.5
    assert actions[1].params["tab_wait_until"] == "draw a frame"  # originals untouched

    assert check_anchor(narration, "drag across") is None
    assert "not found" in check_anchor(narration, "drop it here")
    assert "not found" in check_anchor(narration, {"at": "render", "occurrence": 2})
    try:
        resolve_actions([ActionSpec("wait_until", {"time": "nowhere"})], words)
    except AnchorError as exc:
        assert "nowhere" in str(exc)
    else:
        raise AssertionError("missing anchor should raise")

    sug = suggest_anchor(0.3 + 3.1, words)
    assert sug == {"at": "drag across", "offset": 0.1}


def test_tts_timings_carry_word_times_and_captions_follow_them() -> None:
    ep, _out_root, timings = _ep01_dry_run()
    for entry, beat in zip(timings["beats"], ep.beats):
        assert entry["word_timing"] == "engine"
        words = entry["words"]
        assert words and words[0]["start"] >= beat.pause_before
        assert words[-1]["end"] <= entry["total_duration"]
        cues = entry["cues"]
        assert cues[0]["start"] == words[0]["start"]
        assert " ".join(c["text"] for c in cues) == " ".join(w["word"] for w in words)
        assert all(a["end"] <= b["start"] for a, b in zip(cues, cues[1:]))


def _tmp_episode(n_beats: int = 2) -> EpisodeSpec:
    """ep01's first beats, pointed at a temp folder so review.json/script.md stay out of the repo."""
    real = load_episode("ep01")
    work = tmp_dir()
    return EpisodeSpec(
        id=real.id, slug=real.slug, track=real.track, number=real.number, title=real.title,
        short_title=real.short_title, subtitle=real.subtitle, board="", end_board="",
        chapters=real.chapters, beats=real.beats[:n_beats], path=work / "episode.yaml",
    )


def test_notes_fixed_takes_a_fix_per_note() -> None:
    from tools.tutorials.review_server import _note_when, parse_note_fixes

    pairs = parse_note_fixes(['n22=Anchored picker; check b05 4.2s', "n27", 'n30=width = 479px'], "shared")
    assert pairs == [("n22", "Anchored picker; check b05 4.2s"), ("n27", "shared"), ("n30", "width = 479px")]
    assert parse_note_fixes(["n1="], "shared") == [("n1", "")]
    try:
        parse_note_fixes(["=oops"])
    except ValueError as exc:
        assert "Missing note id" in str(exc)
    else:
        raise AssertionError("an empty note id must be refused")
    assert _note_when(0.0) == "0:00.0 whole beat?" and _note_when(75.25) == "1:15.2"


def test_note_types_whole_beat_and_house_rules(tmp_path: Path) -> None:
    from tools.tutorials import review_server
    from tools.tutorials.review_server import add_note, add_rule, load_review, read_rules

    ep = _tmp_episode()
    b1 = ep.beats[0].id
    q = add_note(ep, b1, stage="picture", kind="motion", t=3.2, text="Ctrl+F or the toolbar icon?", note_type="question")
    w = add_note(ep, b1, stage="picture", kind="timing", t=7.5, text="slow every move", note_type="change", whole=True)
    assert (q["type"], q["whole"], q["t"]) == ("question", False, 3.2)
    assert (w["type"], w["whole"], w["t"]) == ("change", True, 0.0)
    items = load_review(ep)["chunks"][b1]["items"]
    assert [(i["type"], i["whole"]) for i in items] == [("question", False), ("change", True)]
    try:
        add_note(ep, b1, stage="picture", kind="motion", t=0, text="x", note_type="rant")
    except ValueError as exc:
        assert "not one of" in str(exc)
    else:
        raise AssertionError("unknown note types must be refused")
    assert review_server._note_label(items[0]) == "QUESTION picture/motion (open)"
    assert review_server._note_when(0.0, True) == "whole beat"

    rules = tmp_path / "rules.md"
    rules.write_text("# Review rules\n\n## Picture rules\n\n1. Do every action live.\n", encoding="utf-8")
    assert add_rule("  popovers open   by their control ", source="wf02 n22", path=rules) == \
        "- popovers open by their control *(from wf02 n22)*"
    add_rule("no clipped text", path=rules)
    text = read_rules(rules)
    assert text.count("## Added from reviews") == 1
    assert text.endswith("- popovers open by their control *(from wf02 n22)*\n- no clipped text\n")
    assert read_rules(tmp_path / "missing.md") == ""


def test_note_sketch_marks_and_report(tmp_path: Path) -> None:
    from tools.tutorials.review_server import add_note, clean_marks, load_review, marks_text, save_note_sketch

    marks = clean_marks([
        {"type": "box", "x0": 0.7, "y0": 0.48, "x1": 0.52, "y1": 0.33},
        {"type": "arrow", "x0": -1, "y0": 0.5, "x1": 0.6, "y1": 2},          # clamped to the frame
        {"type": "pen", "pts": [[0.1, 0.1], [0.2, 0.15], [0.3, 0.1]]},
        {"type": "pen", "pts": [[0.1, 0.1]]},                                 # too short: dropped
        {"type": "laser", "x0": 0, "y0": 0, "x1": 1, "y1": 1},                # unknown: dropped
        "junk",
    ])
    assert [m["type"] for m in marks] == ["box", "arrow", "pen"]
    assert marks[1] == {"type": "arrow", "x0": 0.0, "y0": 0.5, "x1": 0.6, "y1": 1.0}
    text = marks_text(marks)
    assert "box x 0.52-0.70, y 0.33-0.48" in text and "pointing at (0.60, 1.00)" in text and "scribble" in text

    ep = _tmp_episode()
    b1 = ep.beats[0].id
    item = add_note(ep, b1, stage="picture", kind="glitch", t=4.2, text="picker should sit by the swatch")
    jpeg = b"\xff\xd8\xff\xe0" + b"0" * 64
    saved = save_note_sketch(ep, item["id"], jpeg, marks, out_root=tmp_path)
    assert saved["sketch"] == f"notes/{item['id']}.jpg" and saved["marks"] == marks
    assert (tmp_path / ep.id / "notes" / f"{item['id']}.jpg").read_bytes() == jpeg
    stored = load_review(ep)["chunks"][b1]["items"][0]
    assert stored["sketch"] == saved["sketch"] and stored["marks"] == marks
    for bad, msg in ((b"GIF89a", "JPEG or PNG"), (jpeg, "Bad note id")):
        try:
            save_note_sketch(ep, "n1" if msg != "Bad note id" else "../x", bad, out_root=tmp_path)
        except ValueError as exc:
            assert msg in str(exc)
        else:
            raise AssertionError(f"expected {msg!r}")


def test_review_notes_block_approval_and_track_rebuilds() -> None:
    from tools.tutorials.review_server import (
        add_note,
        load_review,
        mark_rebuilt,
        set_chunk_review,
        set_note_state,
    )

    ep = _tmp_episode()
    b1, b2 = ep.beats[0].id, ep.beats[1].id

    # Voice stage: a script note blocks approval until it is fixed.
    n1 = add_note(ep, b1, stage="voice", kind="script", t=2.4, text="say 'board' not 'canvas'")
    assert n1["id"] == "n1" and load_review(ep)["chunks"][b1]["voice_status"] == "changes"
    try:
        set_chunk_review(ep, b1, stage="voice", status="approved")
    except ValueError as exc:
        assert "n1" in str(exc)
    else:
        raise AssertionError("approval with open notes must be refused")
    try:
        add_note(ep, b1, stage="voice", kind="motion", t=0, text="x")
    except ValueError as exc:
        assert "not valid for stage" in str(exc)
    else:
        raise AssertionError("motion is a picture-stage kind")

    # Re-voicing moves changes -> rebuilt; fixing then approving closes the note.
    assert mark_rebuilt(ep, [b1], "voice") == {b1: "rebuilt"}
    set_note_state(ep, ["n1"], "fixed", fix="reworded line 2")
    set_chunk_review(ep, b1, stage="voice", status="approved")
    chunk = load_review(ep)["chunks"][b1]
    assert chunk["voice_status"] == "approved" and chunk["items"][0]["state"] == "done"
    assert chunk["items"][0]["fix"] == "reworded line 2"

    # Picture stage is independent; re-voicing an approved beat invalidates both stages.
    n2 = add_note(ep, b2, stage="picture", kind="timing", t=1.0, text="menu opens late")
    assert n2["id"] == "n2"
    set_note_state(ep, ["n2"], "done")
    set_chunk_review(ep, b2, stage="picture", status="approved")
    set_chunk_review(ep, b2, stage="voice", status="approved")
    mark_rebuilt(ep, [b2], "voice")
    chunk = load_review(ep)["chunks"][b2]
    assert chunk["voice_status"] == "pending" and chunk["status"] == "pending"

    # Reopening a note sends its stage back to changes.
    set_note_state(ep, ["n2"], "open")
    assert load_review(ep)["chunks"][b2]["status"] == "changes"

    # Old review.json files (status + notes only) still load; approved picture implies approved voice.
    import json as _json

    from tools.tutorials.review_server import review_path_for

    review_path_for(ep).write_text(_json.dumps({"chunks": {b1: {"status": "approved", "notes": "old"}}}), encoding="utf-8")
    old = load_review(ep)["chunks"]
    assert old[b1] == {
        "status": "approved",
        "voice_status": "approved",
        "script_status": "approved",
        "notes": "old",
        "items": [],
    }
    assert old[b2]["voice_status"] == "pending"


def test_write_script_narration_keeps_cues_comments_and_line_endings() -> None:
    from tools.tutorials.schema import parse_script_md, write_script_narration

    path = tmp_dir() / "script.md"
    src = (
        "# Title\r\n\r\n<!--\r\n  header\r\n-->\r\n\r\n## b01_hi\r\n> [On screen: card]\r\n<!-- keep\r\n me -->\r\n\r\n"
        "Old words here.\r\n\r\n---\r\n\r\n## b02_next\r\n\r\nSecond beat.\r\n"
    )
    path.write_bytes(src.encode("utf-8"))
    write_script_narration(path, "b01_hi", "Brand new\n line!")
    write_script_narration(path, "b03_added", "Appended beat.")
    text = path.read_bytes().decode("utf-8")
    assert "\n" not in text.replace("\r\n", "")  # CRLF kept everywhere
    assert "> [On screen: card]" in text and "<!-- keep\r\n me -->" in text and "---" in text
    assert parse_script_md(path) == {"b01_hi": "Brand new line!", "b02_next": "Second beat.", "b03_added": "Appended beat."}


def test_scaffold_new_episode_validates() -> None:
    import tools.tutorials.scaffold as scaffold
    from tools.tutorials import schema

    tmp_eps = tmp_dir()
    orig_s, orig_v = scaffold.EPISODES_DIR, schema.EPISODES_DIR
    scaffold.EPISODES_DIR = schema.EPISODES_DIR = tmp_eps
    try:
        made = scaffold.scaffold_episode("ep05")
        assert sorted(p.name for p in made) == ["episode.yaml", "script.md", "tutorial.md"]
        assert schema.validate_episode("ep05", check_shortcuts=False) == []
        ep = schema.load_episode("ep05")
        assert [b.id for b in ep.beats] == ["b01_intro_card", "b02_first_step", "b03_outro_card"]
        assert "Ep 06" in ep.beats[-1].actions[0].params["next_ep"]
        try:
            scaffold.scaffold_episode("ep05")
        except SystemExit as exc:
            assert "already exists" in str(exc)
        else:
            raise AssertionError("must not overwrite an existing episode")
    finally:
        scaffold.EPISODES_DIR, schema.EPISODES_DIR = orig_s, orig_v


def test_review_api_notes_narration_and_jobs() -> None:
    import threading
    import urllib.error
    import urllib.request
    from http.server import ThreadingHTTPServer

    from tools.tutorials import review_server

    _need_ffmpeg()
    ep = _tmp_episode()
    out_root = tmp_dir()
    synthesize_episode(ep, engine_name="dry-run", force=True, out_root=out_root)
    b1 = ep.beats[0].id

    # Bind the handler to the temp episode and keep jobs from running real CLI commands.
    submitted: list[tuple[str, str, list[str]]] = []
    orig_load, orig_submit = review_server.load_episode, review_server.JobQueue.submit
    review_server.load_episode = lambda _x: ep
    review_server.JobQueue.submit = lambda self, kind, beat, args: submitted.append((kind, beat, args)) or {"id": 1}
    srv = ThreadingHTTPServer(("127.0.0.1", 0), review_server.make_review_handler("ep01", out_root=out_root))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"

    def post(path: str, body: dict) -> tuple[int, dict]:
        req = urllib.request.Request(base + path, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    try:
        st = json.loads(urllib.request.urlopen(base + "/api/state").read())
        row = st["beats"][0]
        assert row["audio_url"].startswith("/media/audio/") and row["words"] and row["voice_status"] == "pending"
        assert st["counts"]["voice"]["pending"] == 2 and "picture" in st["counts"]

        code, res = post("/api/note", {"beat_id": b1, "stage": "voice", "kind": "voice", "t": 1.2, "text": "too fast"})
        assert code == 200 and res["item"]["id"] == "n1"
        code, res = post("/api/review", {"beat_id": b1, "stage": "voice", "status": "approved"})
        assert code == 400 and "open" in res["error"]

        st = json.loads(urllib.request.urlopen(base + "/api/state").read())
        item = st["beats"][0]["items"][0]
        assert item["said"] and "[" in item["said"]  # context: words around 1.2s, current word bracketed

        code, _ = post("/api/narration", {"beat_id": b1, "text": "A brand new opening line."})
        assert code == 200 and submitted[-1] == ("voice", b1, ["tts", "ep01"])
        assert "A brand new opening line." in (ep.path.parent / "script.md").read_text(encoding="utf-8")
        code, _ = post("/api/rebuild", {"beat_id": b1, "stage": "picture"})
        assert code == 200 and submitted[-1] == ("picture", b1, ["chunk", "ep01", b1, "--draft"])
        code, res = post("/api/rebuild", {"beat_id": "nope"})
        assert code == 400

        report = review_server.open_notes_report("ep01", out_root=out_root)
        assert "n1" in report and "too fast" in report and "said:" in report
    finally:
        srv.shutdown()
        srv.server_close()
        review_server.load_episode, review_server.JobQueue.submit = orig_load, orig_submit


def _fake_passing_check(ep: EpisodeSpec, out_root: Path) -> Path:
    """A final cut file and an upload check made on it, so the package may be approved."""
    final = out_root / ep.id / f"{ep.id}_final.mp4"
    final.parent.mkdir(parents=True, exist_ok=True)
    final.write_bytes(b"not really a video")
    (out_root / ep.id / "upload_check.json").write_text(json.dumps(
        {"overall": "pass", "final_mtime": final.stat().st_mtime, "checks": []}), encoding="utf-8")
    return final


def test_publish_text_saves_to_yaml_block_and_fills_chapters() -> None:
    import dataclasses

    import yaml

    from tools.tutorials.publish import default_description, publish_fields
    from tools.tutorials.review_server import load_review, save_publish, set_publish_status

    _need_ffmpeg()
    ep = _tmp_episode()
    # A CRLF episode.yaml with a comment: saving must keep both and touch only the youtube: block.
    ep.path.write_bytes(b'id: "ep01"\r\n# keep me\r\ntitle: "T"\r\n\r\nchapters:\r\n  - id: c1\r\n')
    out_root = tmp_dir()
    synthesize_episode(ep, engine_name="dry-run", force=True, out_root=out_root)

    fields = publish_fields(ep, out_root)
    assert fields["title"] == ep.title and fields["chapters"].startswith("00:00 ")
    assert fields["chapters"] in fields["description"] and "{chapters}" not in fields["description"]

    _fake_passing_check(ep, out_root)
    set_publish_status(ep, "approved", out_root)
    result = save_publish(ep, {
        "title": "My title", "titles": [ep.title, "Alt one"], "tags": "a, b ,, c",
        "description": "Hi\n\n{chapters}\n\n{pinned}", "pinned": "Question?",
    })
    raw = ep.path.read_bytes()
    assert b"# keep me\r\n" in raw and b"\n" not in raw.replace(b"\r\n", b"")
    block = yaml.safe_load(raw.decode())["youtube"]
    assert block["title"] == "My title" and block["titles"] == ["Alt one"]  # generated suggestions aren't stored
    assert block["tags"] == ["a", "b", "c"] and block["description"].startswith("Hi")
    assert load_review(ep)["publish"]["status"] == "pending"  # changed text needs approving again
    assert sorted(result["saved"]) == ["description", "pinned", "tags", "title", "titles"]

    ep2 = dataclasses.replace(ep, youtube=block)
    filled = publish_fields(ep2, out_root)["description"]
    assert filled.startswith("Hi\n\n00:00 ") and filled.endswith("Question?")

    # Saving the generated default stores nothing, so the default keeps following the episode.
    ep3 = dataclasses.replace(ep, youtube={})
    save_publish(ep3, {"description": default_description(ep3)})
    assert "description" not in yaml.safe_load(ep.path.read_bytes().decode())["youtube"]


def test_loud_narration_onset_gets_a_lead_in_and_review_shows_waveforms() -> None:
    from tools.tutorials.review_server import _REVIEW_HTML
    from tools.tutorials.tts import MIN_LEAD_S, lead_in

    # Speech that starts on its first sample never starts on the cut; quiet starts keep their pause.
    assert lead_in(0.0, 0.3) == MIN_LEAD_S
    assert lead_in(0.35, 0.3) == 0.35
    assert lead_in(0.0, 0.001) == 0.0
    assert "attachWave" in _REVIEW_HTML and "data-wave" in _REVIEW_HTML and 'id="fullWave"' in _REVIEW_HTML


def test_upload_check_gates_approval_and_flags_narration_on_a_cut() -> None:
    import os

    from tools.tutorials.review_server import set_publish_status
    from tools.tutorials.upload_check import check_lead_ins, load_upload_check

    ep = _tmp_episode()
    out_root = tmp_dir()
    for expected in ("Run the upload check", None, "changed"):
        if expected is None:
            final = _fake_passing_check(ep, out_root)
        elif expected == "changed":  # a re-render after the check makes it stale
            os.utime(final, (final.stat().st_atime, final.stat().st_mtime + 10))
        try:
            set_publish_status(ep, "approved", out_root)
        except ValueError as exc:
            assert expected is not None, exc
            assert (expected == "changed" and load_upload_check(ep, out_root)["stale"]) or expected in str(exc)
        else:
            assert expected is None

    # ep04's outro before the fix: "Your" on the cut's first sample.
    rows = [({"id": "b11", "words": [{"word": "Select", "start": 0.3}]}, 140.0),
            ({"id": "b12", "words": [{"word": "Your", "start": 0.0}]}, 157.2)]
    res = check_lead_ins(rows)
    assert res["status"] == "fail" and res["t"] == 157.2 and "b12" in res["detail"]
    assert check_lead_ins(rows[:1])["status"] == "pass"


def test_script_storyboard_stage_and_helpers() -> None:
    from tools.tutorials.review_server import (
        _REVIEW_HTML,
        add_note,
        load_review,
        set_chunk_review,
        set_note_state,
    )
    from tools.tutorials.schema import ActionSpec, BeatSpec
    from tools.tutorials.script_board import (
        _pick_frames,
        beat_signature,
        estimate_duration,
        parse_script_cues,
        planned_actions,
    )

    assert 'data-stage="script"' in _REVIEW_HTML
    assert "data-save-script" in _REVIEW_HTML
    assert "buildAllFrames" in _REVIEW_HTML

    ep = _tmp_episode()
    # Script cues parse from > [On screen: ...] lines in script.md
    script = tmp_dir() / "script.md"
    assert parse_script_cues(script) == {}, "no script yet"
    script.write_text("## b01\nHello.\n> [On screen: The board]\n> Zooms in\n## b02\nBye.\n", encoding="utf-8")
    assert parse_script_cues(script) == {"b01": "The board Zooms in"}

    beat = BeatSpec(
        id="b02_demo",
        chapter="main",
        narration="Press A to draw an arrow, then press Escape when you are done.",
        actions=[
            ActionSpec(type="open_board", params={"board": "demo.pxref"}),
            ActionSpec(type="command", params={"name": "tools.set", "args": ["arrow"], "keycap": "A", "at": "Press A"}),
            ActionSpec(type="command", params={"name": "escape", "keycap": "Esc", "at": "press Escape"}),
        ],
    )
    assert estimate_duration(beat) >= 4.0
    sig1 = beat_signature(beat)
    assert len(sig1) == 12
    planned = planned_actions(beat)
    assert planned[0]["setup"] is True
    assert planned[1]["at"] == "Press A" and "[A]" in planned[1]["summary"]

    frames = _pick_frames(
        beat,
        [
            {"type": "open_board", "start_s": 0.0, "end_s": 0.1, "detail": "demo.pxref"},
            {"type": "command", "start_s": 0.5, "end_s": 1.5, "detail": "tools.set"},
            {"type": "command", "start_s": 2.4, "end_s": 3.0, "detail": "escape"},
        ],
        5.0,
    )
    assert frames[0]["label"] == "opening shot"
    assert any(f["at"] == "Press A" for f in frames)

    # Script stage review: notes block approval until resolved, independent of voice/picture
    set_chunk_review(ep, ep.beats[0].id, status="approved", stage="script")
    assert load_review(ep)["chunks"][ep.beats[0].id]["script_status"] == "approved"
    note = add_note(ep, ep.beats[0].id, stage="script", kind="visual", t=1.2, text="Tighten framing")
    assert load_review(ep)["chunks"][ep.beats[0].id]["script_status"] == "changes"
    set_note_state(ep, [note["id"]], "done")
    set_chunk_review(ep, ep.beats[0].id, status="approved", stage="script")
    assert load_review(ep)["chunks"][ep.beats[0].id]["script_status"] == "approved"


def test_youtube_upload_and_credentials(monkeypatch) -> None:
    import json as _json
    import time as _time

    from tools.tutorials.review_server import _REVIEW_HTML
    from tools.tutorials.youtube_upload import (
        auth_status,
        disconnect_youtube,
        load_upload_defaults,
        load_upload_record,
        parse_playlist_id,
        save_client_secrets,
        token_path,
        upload_episode,
    )

    assert parse_playlist_id("https://www.youtube.com/playlist?list=PLabc123") == "PLabc123"
    assert parse_playlist_id("PLrawID99") == "PLrawID99"
    assert parse_playlist_id("") == ""

    for route in ("/api/youtube_credentials", "/api/youtube_auth", "/api/youtube_upload"):
        assert route in _REVIEW_HTML

    base = tmp_dir()
    out_root = tmp_dir()
    assert auth_status(base)["ready"] is False

    try:
        save_client_secrets('{"not_installed": {}}', base)
        raise AssertionError("Expected invalid client secrets to fail")
    except ValueError:
        pass

    save_client_secrets(
        _json.dumps({"installed": {"client_id": "cid-123", "client_secret": "sec-456"}}),
        base,
    )
    assert auth_status(base)["has_client_secrets"] is True
    assert auth_status(base)["ready"] is False

    tpath = token_path(base)
    tpath.write_text(
        _json.dumps({"access_token": "tok-abc", "refresh_token": "ref-xyz", "expires_at": _time.time() + 3600}),
        encoding="utf-8",
    )
    assert auth_status(base)["ready"] is True

    ep = _tmp_episode()
    ep_build = out_root / ep.id
    ep_build.mkdir(parents=True, exist_ok=True)
    (ep_build / f"{ep.id}_final.mp4").write_bytes(b"fake-mp4-bytes")
    (ep_build / f"{ep.id}_thumbnail.png").write_bytes(b"fake-png-bytes")
    (ep_build / f"{ep.id}.srt").write_text("1\n00:00:00,000 --> 00:00:01,000\nHi\n", encoding="utf-8")

    calls: list[tuple[str, str]] = []

    class _Resp:
        def __init__(self, status_code: int, payload: dict | None = None, headers: dict | None = None, text: str = ""):
            self.status_code = status_code
            self._payload = payload or {}
            self.headers = headers or {}
            self.text = text

        @property
        def ok(self) -> bool:
            return 200 <= self.status_code < 300

        def json(self) -> dict:
            return self._payload

    init_payloads: list[dict] = []

    def fake_post(url: str, **kwargs):
        calls.append(("POST", url))
        if "videos" in url:
            init_payloads.append(kwargs.get("json", {}))
            return _Resp(200, headers={"Location": "https://upload.example/resumable"})
        if "thumbnails" in url:
            return _Resp(200, {"items": []})
        if "captions" in url:
            return _Resp(200, {"id": "cap1"})
        if "playlistItems" in url:
            return _Resp(200, {"id": "pli1"})
        raise AssertionError(f"Unexpected POST {url}")

    def fake_put(url: str, **kwargs):
        calls.append(("PUT", url))
        return _Resp(200, {"id": "ytVid123"})

    monkeypatch.setattr("tools.tutorials.youtube_upload.requests.post", fake_post)
    monkeypatch.setattr("tools.tutorials.youtube_upload.requests.put", fake_put)

    rec = upload_episode(
        ep.id,
        privacy="unlisted",
        language="en-AU",
        playlist="https://www.youtube.com/playlist?list=PLseries99",
        out_root=out_root,
        base_dir=base,
    )
    assert rec["video_id"] == "ytVid123"
    assert rec["url"] == "https://youtu.be/ytVid123"
    assert rec["language"] == "en-AU"
    assert rec["playlist_id"] == "PLseries99" and rec["playlist_added"] is True
    assert rec["thumbnail_uploaded"] is True and rec["captions_uploaded"] is True
    assert init_payloads[0]["snippet"]["defaultLanguage"] == "en-AU"
    assert init_payloads[0]["snippet"]["defaultAudioLanguage"] == "en-AU"
    assert load_upload_defaults(base)["playlist"] == "https://www.youtube.com/playlist?list=PLseries99"
    assert load_upload_record(ep, out_root)["video_id"] == "ytVid123"
    assert ("PUT", "https://upload.example/resumable") in calls

    disconnect_youtube(base)
    assert auth_status(base)["ready"] is False


def test_next_stage_endpoint() -> None:
    import json as _json
    import threading
    import urllib.error
    import urllib.request
    from http.server import ThreadingHTTPServer

    from tools.tutorials import review_server
    from tools.tutorials.schema import load_episode

    assert "nextStageBtn" in review_server._REVIEW_HTML
    assert "/api/next_stage" in review_server._REVIEW_HTML
    assert "jobBanner" in review_server._REVIEW_HTML
    assert "playDoneChime" in review_server._REVIEW_HTML
    assert "Notification" in review_server._REVIEW_HTML

    ep = load_episode("ep01")
    out_root = tmp_dir()
    submitted: list[tuple[str, str, list[str]]] = []
    orig_load, orig_submit = review_server.load_episode, review_server.JobQueue.submit
    review_server.load_episode = lambda _x: ep
    review_server.JobQueue.submit = lambda self, kind, beat, args: submitted.append((kind, beat, args)) or {"id": len(submitted)}
    srv = ThreadingHTTPServer(("127.0.0.1", 0), review_server.make_review_handler("ep01", out_root=out_root))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"

    def post(path: str, body: dict) -> tuple[int, dict]:
        req = urllib.request.Request(base + path, data=_json.dumps(body).encode("utf-8"), method="POST")
        req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req) as resp:
                return resp.status, _json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            return exc.code, _json.loads(exc.read())

    try:
        code, res = post("/api/next_stage", {"stage": "script"})
        assert code == 200 and res["next_stage"] == "voice"
        assert submitted[-1] == ("voice", "", ["tts", ep.id])

        submitted.clear()
        code, res = post("/api/next_stage", {"stage": "voice"})
        assert code == 200 and res["next_stage"] == "picture"
        assert submitted[0][0] == "picture" and submitted[0][2][:2] == ["chunk", ep.id]
        assert "--skip-tts" in submitted[0][2] and "--draft" in submitted[0][2]

        submitted.clear()
        code, res = post("/api/next_stage", {"stage": "picture"})
        assert code == 200 and res["next_stage"] == "publish"
        assert [s[2] for s in submitted] == [["record", ep.id], ["edit", ep.id], ["check", ep.id]]

        code, _ = post("/api/next_stage", {"stage": "publish"})
        assert code == 400
    finally:
        srv.shutdown()
        review_server.load_episode, review_server.JobQueue.submit = orig_load, orig_submit


def test_publish_feedback_notes_and_approval_gate() -> None:
    from tools.tutorials.review_server import (
        _REVIEW_HTML,
        add_note,
        load_review,
        open_notes_report,
        set_note_state,
        set_publish_status,
    )

    assert "data-pub-noteinput" in _REVIEW_HTML
    assert "data-pub-free" in _REVIEW_HTML

    ep = _tmp_episode()
    out_root = tmp_dir()
    _fake_passing_check(ep, out_root)

    n1 = add_note(ep, ep.beats[0].id, stage="picture", kind="motion", t=1.2, text="Beat note")
    n2 = add_note(ep, "publish", stage="publish", kind="video", t=42.5, text="Trim end card fade")
    assert n1["id"] == "n1" and n2["id"] == "n2"
    assert load_review(ep)["publish"]["status"] == "changes"

    try:
        set_publish_status(ep, "approved", out_root)
        raise AssertionError("expected ValueError for open publish note")
    except ValueError as exc:
        assert "open publish note" in str(exc) and "n2" in str(exc)

    set_publish_status(ep, None, out_root, notes="Check thumbnail contrast on mobile")
    rev = load_review(ep)
    assert rev["publish"]["notes"] == "Check thumbnail contrast on mobile"
    assert rev["publish"]["status"] == "changes"

    # open_notes_report includes publish notes (both unfiltered and stage="publish")
    from tools.tutorials import review_server
    orig_load = review_server.load_episode
    review_server.load_episode = lambda _x: ep
    try:
        full_rep = open_notes_report(ep.id, out_root=out_root)
        pub_rep = open_notes_report(ep.id, stage="publish", out_root=out_root)
        assert "n2 [0:42.5] publish/video (open): Trim end card fade" in full_rep
        assert "n1" in full_rep and "n1" not in pub_rep
        assert "n2 [0:42.5] publish/video (open): Trim end card fade" in pub_rep
    finally:
        review_server.load_episode = orig_load

    set_note_state(ep, ["n2"], "fixed", fix="Shortened fade")
    assert set_publish_status(ep, "approved", out_root) == "approved"
    rev = load_review(ep)
    assert rev["publish"]["items"][0]["state"] == "done"

    set_note_state(ep, ["n2"], "open")
    assert load_review(ep)["publish"]["status"] == "changes"


def test_agent_dispatch_and_send_to_agent_endpoint(monkeypatch) -> None:
    import json
    import sys
    import threading
    import urllib.error
    import urllib.request
    from http.server import ThreadingHTTPServer

    from tools.tutorials import agent_dispatch, review_server

    # 1) Backend detection precedence & overrides
    monkeypatch.setattr(agent_dispatch.shutil, "which", lambda _cmd: None)
    assert agent_dispatch.detect_agent({})["backend"] == "none"
    assert agent_dispatch.detect_agent({"ANTIGRAVITY_LS_ADDRESS": "127.0.0.1:9", "ANTIGRAVITY_CSRF_TOKEN": "tok"})["backend"] == "antigravity"
    assert agent_dispatch.detect_agent({"PIXELREF_AGENT_CMD": "echo {episode}", "ANTIGRAVITY_LS_ADDRESS": "127.0.0.1:9", "ANTIGRAVITY_CSRF_TOKEN": "tok"})["backend"] == "command"
    monkeypatch.setattr(agent_dispatch.shutil, "which", lambda cmd: "/usr/bin/claude" if cmd == "claude" else None)
    assert agent_dispatch.detect_agent({})["backend"] == "claude"
    assert agent_dispatch.detect_agent({"PIXELREF_AGENT_BACKEND": "none"})["backend"] == "none"
    assert agent_dispatch.resolve_model("auto", {"voice"}, {}) == "flash"
    assert agent_dispatch.resolve_model("auto", {"picture"}, {}) == "pro"
    assert agent_dispatch.resolve_model("flash", {"picture"}, {}) == "flash"
    assert agent_dispatch.resolve_model("auto", {"voice"}, {"PIXELREF_ANTIGRAVITY_MODEL": "pro"}) == "pro"

    # 2) Antigravity dispatch (mocked ConversationService)
    calls: list[tuple[str, dict]] = []

    class _FakeResp:
        def __init__(self, data: dict) -> None:
            self._raw = json.dumps(data).encode("utf-8")

        def read(self) -> bytes:
            return self._raw

        def __enter__(self):
            return self

        def __exit__(self, *_a) -> None:
            pass

    def _fake_urlopen(req, timeout=30):
        method = req.full_url.rsplit("/", 1)[-1]
        body = json.loads(req.data.decode("utf-8"))
        calls.append((method, body))
        if method == "CreateConversation":
            return _FakeResp({"conversation": {"id": "conv-123"}})
        return _FakeResp({"state": {"runState": "RUN_STATE_IDLE"}})

    with monkeypatch.context() as m:
        prog: list[str] = []
        m.setattr(agent_dispatch.urllib.request, "urlopen", _fake_urlopen)
        ok, msg = agent_dispatch.dispatch_to_agent(
            "ep08",
            "Fix n1",
            env={"ANTIGRAVITY_LS_ADDRESS": "127.0.0.1:4321", "ANTIGRAVITY_CSRF_TOKEN": "secret", "ANTIGRAVITY_PROJECT_ID": "proj-1"},
            poll_interval=0.0,
            on_progress=prog.append,
        )
        assert ok and "conv-123" in msg
        assert [c[0] for c in calls] == ["CreateConversation", "GetConversation"]
        assert calls[0][1]["projectId"] == "proj-1"
        assert calls[0][1]["model"] == "pro"
        assert any("conv-123" in ln for ln in prog)

        # Network error is caught cleanly without raising
        m.setattr(agent_dispatch.urllib.request, "urlopen", lambda *_a, **_k: (_ for _ in ()).throw(OSError("connection refused")))
        ok_err, msg_err = agent_dispatch.dispatch_to_agent(
            "ep08",
            "Fix n1",
            env={"ANTIGRAVITY_LS_ADDRESS": "127.0.0.1:4321", "ANTIGRAVITY_CSRF_TOKEN": "secret"},
            poll_interval=0.0,
        )
        assert not ok_err and "connection refused" in msg_err

    # Windows paths keep their backslashes, quoted or not; elsewhere a backslash still escapes.
    split = agent_dispatch.split_command
    assert split(r'C:\tools\agent.exe "D:\my files\x.txt" --n 1', windows=True) == [
        r"C:\tools\agent.exe", r"D:\my files\x.txt", "--n", "1"]
    assert split(r"run my\ file '#1'", windows=False) == ["run", "my file", "#1"]

    # 3) Custom command dispatch with {prompt_file} & live stdout + error exit
    cmd_prog: list[str] = []
    ok_cmd, msg_cmd = agent_dispatch.dispatch_to_agent(
        "ep08",
        "Hello prompt",
        env={"PIXELREF_AGENT_CMD": f'"{sys.executable}" -c "import sys; print(open(sys.argv[1]).read())" {{prompt_file}}'},
        on_progress=cmd_prog.append,
    )
    assert ok_cmd and "Hello prompt" in msg_cmd and any("Hello prompt" in ln for ln in cmd_prog)
    ok_fail, msg_fail = agent_dispatch.dispatch_to_agent(
        "ep08",
        "Fail",
        env={"PIXELREF_AGENT_CMD": f'"{sys.executable}" -c "import sys; print(\'boom\'); sys.exit(2)"'},
    )
    assert not ok_fail and "exited with code 2" in msg_fail and "boom" in msg_fail

    # 4) /api/send_to_agent endpoint via make_review_handler
    tmp_out = tmp_dir()
    ep_dir = tmp_out / "ep"
    ep_dir.mkdir()
    (ep_dir / "episode.yaml").write_text(
        'id: "ep99"\ntrack: 1\nnumber: 99\ntitle: "Agent Test"\n'
        'chapters:\n  - id: main\n    title: "Main"\n'
        'beats:\n  - id: b01\n    chapter: main\n    title: "One"\n    actions: []\n',
        encoding="utf-8",
    )
    ep = review_server.load_episode(str(ep_dir))
    ctx_prompt = agent_dispatch.build_agent_prompt("ep99", "# Open notes", ep=ep, open_beat_ids={"b01"})
    assert "Episode Context Pack:" in ctx_prompt and "- id: b01" in ctx_prompt
    monkeypatch.setattr(review_server, "load_episode", lambda _x: ep)
    monkeypatch.setattr(review_server, "detect_agent", lambda: {"available": True, "backend": "command", "label": "Custom Agent"})
    monkeypatch.setattr(review_server, "dispatch_to_agent", lambda eid, prompt, **_kw: (True, f"dispatched {eid}"))

    srv = ThreadingHTTPServer(("127.0.0.1", 0), review_server.make_review_handler("ep99", out_root=tmp_out))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_port}"
    try:
        # 400 when no open notes exist
        req0 = urllib.request.Request(f"{base}/api/send_to_agent", data=b"{}", headers={"Content-Type": "application/json"}, method="POST")
        try:
            urllib.request.urlopen(req0)
            raise AssertionError("expected 400 when no open notes")
        except urllib.error.HTTPError as exc:
            assert exc.code == 400

        # Add an open note, then POST /api/send_to_agent -> 200
        review_server.add_note(ep, "b01", stage="picture", kind="timing", t=1.2, text="Fix timing")
        req1 = urllib.request.Request(f"{base}/api/send_to_agent", data=b"{}", headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req1) as resp:
            res = json.loads(resp.read().decode("utf-8"))
        assert res["agent"]["backend"] == "command"
        assert res["job"]["kind"] == "agent"
    finally:
        srv.shutdown()
        srv.server_close()
