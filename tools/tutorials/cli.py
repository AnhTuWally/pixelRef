"""Command-line interface for the pixelRef tutorial pipeline."""

from __future__ import annotations

import argparse
import time
from pathlib import Path

from . import EPISODES_DIR
from .board_builder import BUILDERS, build_episode_boards
from .editor import build_audio_preview, edit_episode, mux_beats
from .recorder import record_episode
from .review_server import mark_rebuilt, open_notes_report, parse_note_fixes, serve_review_studio, set_note_state
from .scaffold import scaffold_episode
from .schema import collect_live_shortcuts, load_episode, validate_episode
from .script_board import build_storyboard
from .storyboard import generate_storyboard
from .tts import audition_voices, select_audition_voice, synthesize_episode


def _all_episode_ids() -> list[str]:
    if not EPISODES_DIR.exists():
        return []
    return [p.name for p in sorted(EPISODES_DIR.iterdir()) if p.is_dir() and (p / "episode.yaml").exists()]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tools.tutorials", description="pixelRef tutorial & video pipeline")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_val = sub.add_parser("validate", help="Validate episode scripts, assets and live shortcuts")
    p_val.add_argument("episode", nargs="?", help="Episode ID or slug (default: all)")
    p_val.add_argument("--no-shortcuts", action="store_true", help="Skip live keymap check")
    p_val.add_argument("--check-boards", action="store_true", help="Require generated .pxref boards to exist")

    p_brd = sub.add_parser("boards", help="Generate companion .pxref boards")
    p_brd.add_argument("episode", nargs="?", help="Episode ID (default: all implemented)")
    p_brd.add_argument("--force-assets", action="store_true", help="Repaint procedural art cards")

    p_tts = sub.add_parser("tts", help="Synthesise narration audio and SRT/VTT captions")
    p_tts.add_argument("episode", help="Episode ID or slug")
    p_tts.add_argument("--engine", "--tts-engine", dest="engine", help="TTS engine (gemini-tts, qwen3-tts, edge-tts, dry-run, ...)")
    p_tts.add_argument("--voice", help="Override TTS voice id")
    p_tts.add_argument("--force", action="store_true", help="Ignore audio cache")

    p_aud = sub.add_parser("audition", help="Generate 4 slow, warm/sultry Aussie voice audition clips")
    p_aud.add_argument("--text", help="Custom audition sentence")

    p_use = sub.add_parser("use-voice", help="Promote an auditioned voice clip as the series voice anchor")
    p_use.add_argument("name", help="Candidate name (e.g. aussie_velvet, aussie_husky, ...)")

    p_prev = sub.add_parser("preview-audio", help="Build fast MP3 preview of voice + background music (no video)")
    p_prev.add_argument("episode", help="Episode ID or slug")
    p_prev.add_argument("--music", type=Path, help="Optional background music track")
    p_prev.add_argument("--no-music", action="store_true", help="Disable background music")

    p_rec = sub.add_parser("record", help="Record 1920x1080 pixelRef UI clips & tutorial screenshots")
    p_rec.add_argument("episode", help="Episode ID or slug")
    p_rec.add_argument("--mode", choices=("offscreen", "window"), default="offscreen")
    p_rec.add_argument("--only-missing", action="store_true", help="Record only beats whose MP4/screenshot is missing")
    p_rec.add_argument("--beat", action="append", dest="beats", help="Record specific beat ID(s) (repeatable or comma-separated)")
    p_rec.add_argument("--unapproved", action="store_true", help="Record only beats not marked approved in review.json")
    p_rec.add_argument("--draft", action="store_true", help="Fast 15fps ultrafast preview encode")

    p_ed = sub.add_parser("edit", help="Assemble final MP4, thumbnail and youtube.md")
    p_ed.add_argument("episode", help="Episode ID or slug")
    p_ed.add_argument("--music", type=Path, help="Optional background music track")
    p_ed.add_argument("--no-music", action="store_true", help="Disable automatic background music")
    p_ed.add_argument("--skip-gifs", action="store_true", help="Skip GIF extraction for faster final assembly")
    p_ed.add_argument("--force", action="store_true", help="Force re-muxing all beats instead of reusing unchanged clips")

    p_chunk = sub.add_parser("chunk", help="Fast rebuild of specific or unapproved chunk(s) for Chunk Review Studio")
    p_chunk.add_argument("episode", help="Episode ID or slug")
    p_chunk.add_argument("beats", nargs="*", help="Beat ID(s) to rebuild (or use --unapproved)")
    p_chunk.add_argument("--unapproved", action="store_true", help="Rebuild all beats not yet marked approved in review.json")
    p_chunk.add_argument("--draft", action="store_true", help="Fast 15fps ultrafast encode (~3-5x faster)")
    p_chunk.add_argument("--skip-tts", action="store_true", help="Skip cached TTS synthesis step")
    p_chunk.add_argument("--no-edit", action="store_true", help="Record clip only; skip muxing into Review Studio MP4")
    p_chunk.add_argument("--mode", choices=("offscreen", "window"), default="offscreen")

    p_rev = sub.add_parser("review", help="Launch local Chunk Review Studio browser server with HTTP Range seeking")
    p_rev.add_argument("episode", help="Episode ID or slug")
    p_rev.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    p_rev.add_argument("--port", type=int, default=8765, help="Bind port (default: 8765)")

    p_ren = sub.add_parser("render", help="Run validate -> boards -> tts -> record -> edit end-to-end")
    p_ren.add_argument("episode", help="Episode ID or slug")
    p_ren.add_argument("--tts-engine", dest="engine", help="TTS engine (gemini-tts, qwen3-tts, edge-tts, dry-run, ...)")
    p_ren.add_argument("--voice", help="Override TTS voice id")
    p_ren.add_argument("--mode", choices=("offscreen", "window"), default="offscreen")
    p_ren.add_argument("--force", action="store_true", help="Force regenerate cached TTS audio")
    p_ren.add_argument("--music", type=Path, help="Optional background music track")
    p_ren.add_argument("--no-music", action="store_true", help="Disable automatic background music")

    p_new = sub.add_parser("new", help="Scaffold an episode folder from its series_manifest.yaml entry")
    p_new.add_argument("episode", help="Episode ID from series_manifest.yaml (e.g. ep04)")

    p_notes = sub.add_parser("notes", help="List open review notes with what was said/done at each time; mark fixes")
    p_notes.add_argument("episode", help="Episode ID or slug")
    p_notes.add_argument("--stage", choices=("script", "voice", "picture"), help="Only one review stage")
    p_notes.add_argument("--fixed", nargs="+", metavar="NOTE", help='Mark note(s) fixed for the reviewer to re-check; give each its own fix: n3="what changed"')
    p_notes.add_argument("--done", nargs="+", metavar="NOTE", help="Mark note id(s) done")
    p_notes.add_argument("--reopen", nargs="+", metavar="NOTE", help="Mark note id(s) open again")
    p_notes.add_argument("--fix", default="", help="With --fixed: fix text for ids given without their own (prefer n3=\"...\" per note)")

    p_chk = sub.add_parser("check", help="Upload check: is the final cut ready for YouTube? (format, loudness, lead-ins, re-encode)")
    p_chk.add_argument("episode", help="Episode ID or slug")

    p_yta = sub.add_parser("youtube-auth", help="Connect (or disconnect) a YouTube account via Google OAuth 2.0")
    p_yta.add_argument("--no-browser", action="store_true", help="Print the auth URL instead of opening a browser")
    p_yta.add_argument("--disconnect", action="store_true", help="Remove the saved YouTube token")

    p_up = sub.add_parser("upload", help="Upload the episode's final cut, thumbnail and captions to YouTube")
    p_up.add_argument("episode", help="Episode ID or slug")
    p_up.add_argument("--privacy", choices=("unlisted", "private", "public"), default="unlisted")
    p_up.add_argument("--language", default="", help="BCP-47 video & captions language (default: series locale, e.g. en-AU)")
    p_up.add_argument("--playlist", default="", help="YouTube playlist URL or ID to add the video to")
    p_up.add_argument("--no-thumbnail", action="store_true", help="Skip uploading the custom thumbnail")
    p_up.add_argument("--no-captions", action="store_true", help="Skip uploading the .srt captions")

    p_tl = sub.add_parser("timeline", help="Show action times against narration words; suggest phrase anchors")
    p_tl.add_argument("episode", help="Episode ID or slug")
    p_tl.add_argument("--beat", action="append", dest="beats", help="Only these beat ID(s)")
    p_tl.add_argument("--words", action="store_true", help="Also list every narration word with its time")

    p_fr = sub.add_parser("frames", help="Build offline storyboard screenshots for M1 Script review (no TTS needed)")
    p_fr.add_argument("episode", help="Episode ID or slug (e.g. ep05)")
    p_fr.add_argument("beats", nargs="*", help="Optional beat ID(s) to rebuild (default: all)")
    p_fr.add_argument("--mode", choices=("offscreen", "window"), default="offscreen")

    p_sb = sub.add_parser("storyboard", help="Build Stage-1 GIF storyboard website (validate -> boards -> record -> GIFs -> HTML)")
    p_sb.add_argument("episode", help="Episode ID or slug (e.g. wf01)")
    p_sb.add_argument("--mode", choices=("offscreen", "window"), default="offscreen")
    p_sb.add_argument("--force", action="store_true", help="Force regenerate EXRs, boards, and timings")
    p_sb.add_argument("--skip-record", action="store_true", help="Reuse existing recorded beat clips if present")
    p_sb.add_argument("--only-missing", action="store_true", help="Record only beats whose MP4/screenshot is missing")
    p_sb.add_argument("--gh-pages", type=Path, help="Also export tutorial HTML + GIFs + pack into a gh-pages directory")

    args = parser.parse_args(argv)

    if args.cmd == "validate":
        targets = [args.episode] if args.episode else _all_episode_ids()
        live = None if args.no_shortcuts else collect_live_shortcuts()
        all_errors: list[str] = []
        for t in targets:
            errs = validate_episode(t, check_shortcuts=not args.no_shortcuts, live_shortcuts=live, check_boards=args.check_boards)
            all_errors.extend(errs)
        if all_errors:
            for e in all_errors:
                print(f"ERROR: {e}")
            return 1
        print(f"Validated {len(targets)} episode(s) with 0 errors.")
        return 0

    if args.cmd == "boards":
        built = build_episode_boards(args.episode, force_assets=args.force_assets)
        for p in built:
            print("built board:", p)
        return 0

    if args.cmd == "tts":
        ep = load_episode(args.episode)
        timings = synthesize_episode(ep, engine_name=args.engine, voice=args.voice, force=args.force)
        total = sum(b["total_duration"] for b in timings["beats"])
        print(f"synthesised {len(timings['beats'])} beats ({total:.1f}s) using {timings['engine']} [{timings['voice']}]")
        if timings["synthesized"]:
            print("new audio:", ", ".join(timings["synthesized"]))
            mark_rebuilt(ep, timings["synthesized"], "voice")
        return 0

    if args.cmd == "audition":
        clips = audition_voices(sample_text=args.text)
        for p in clips:
            print("audition clip:", p)
        return 0

    if args.cmd == "use-voice":
        dest = select_audition_voice(args.name)
        print("promoted voice anchor:", dest)
        return 0

    if args.cmd == "preview-audio":
        mp3 = build_audio_preview(args.episode, music_path=args.music, no_music=args.no_music)
        print("audio preview:", mp3)
        return 0

    if args.cmd == "record":
        sel_beats = [b.strip() for raw in (args.beats or []) for b in raw.split(",") if b.strip()] or None
        out = record_episode(
            args.episode,
            mode=args.mode,
            only_missing=args.only_missing,
            beats=sel_beats,
            unapproved_only=args.unapproved,
            draft=args.draft,
        )
        print(f"recorded {args.episode}: {len(out.get('recorded_beats', []))} beat(s) ({'draft' if args.draft else 'hq'})")
        return 0

    if args.cmd == "edit":
        out = edit_episode(
            args.episode,
            music_path=args.music,
            no_music=args.no_music,
            skip_gifs=args.skip_gifs,
            force=args.force,
        )
        for k, v in out.items():
            print(f"{k}: {v}")
        return 0

    if args.cmd == "chunk":
        t0 = time.time()
        ep = load_episode(args.episode)
        errs = validate_episode(ep.id, check_shortcuts=False)
        if errs:
            for e in errs:
                print(f"ERROR: {e}")
            return 1
        if not args.skip_tts:
            synth = synthesize_episode(ep)["synthesized"]
            if synth:
                mark_rebuilt(ep, synth, "voice")
        sel_beats = [b.strip() for raw in args.beats for b in raw.split(",") if b.strip()] or None
        if sel_beats is None and not args.unapproved:
            raise SystemExit("Specify beat ID(s) or --unapproved for `chunk`.")
        rec_out = record_episode(
            ep.id,
            mode=args.mode,
            beats=sel_beats,
            unapproved_only=args.unapproved,
            draft=args.draft,
        )
        recorded = rec_out.get("recorded_beats", [])
        muxed = []
        if not args.no_edit and recorded:
            muxed = mux_beats(
                ep.id,
                beats=recorded,
                force=True,
                draft=args.draft,
            )
        if recorded:
            mark_rebuilt(ep, recorded, "picture")
        dt = time.time() - t0
        print(
            f"chunk {ep.id}: recorded {len(recorded)} beat(s) ({recorded}), "
            f"muxed {len(muxed)} clip(s) [{'draft' if args.draft else 'hq'}] in {dt:.1f}s"
        )
        return 0

    if args.cmd == "review":
        serve_review_studio(args.episode, host=args.host, port=args.port)
        return 0

    if args.cmd == "render":
        ep = load_episode(args.episode)
        errs = validate_episode(ep.id)
        if errs:
            for e in errs:
                print(f"ERROR: {e}")
            return 1
        if ep.id in BUILDERS:
            for p in build_episode_boards(ep.id):
                print("built board:", p)
        timings = synthesize_episode(ep, engine_name=args.engine, voice=args.voice, force=args.force)
        total = sum(b["total_duration"] for b in timings["beats"])
        print(f"synthesised {len(timings['beats'])} beats ({total:.1f}s) using {timings['engine']} [{timings['voice']}]")
        record_episode(ep.id, mode=args.mode)
        out = edit_episode(ep.id, music_path=args.music, no_music=args.no_music)
        for k, v in out.items():
            print(f"{k}: {v}")
        return 0

    if args.cmd == "new":
        for path in scaffold_episode(args.episode):
            print("created:", path)
        return 0

    if args.cmd == "notes":
        ep = load_episode(args.episode)
        for note_id, fix in parse_note_fixes(args.fixed or [], args.fix):
            for item in set_note_state(ep, [note_id], "fixed", fix=fix):
                print(f"{item['id']} -> fixed" + (f": {fix}" if fix else " (no fix text: say what changed)"))
        for ids, state in ((args.done, "done"), (args.reopen, "open")):
            if ids:
                for item in set_note_state(ep, ids, state):
                    print(f"{item['id']} -> {state}")
        if not (args.fixed or args.done or args.reopen):
            print(open_notes_report(ep.id, stage=args.stage))
        return 0

    if args.cmd == "check":
        from .upload_check import report_text, run_upload_check

        result = run_upload_check(load_episode(args.episode))
        print(report_text(result))
        return 1 if result["overall"] == "fail" else 0

    if args.cmd == "timeline":
        import json

        from . import BUILD_DIR
        from .align import beat_words, describe_beat_timing

        ep = load_episode(args.episode)
        timings_path = BUILD_DIR / ep.id / "audio" / "timings.json"
        if not timings_path.exists():
            raise SystemExit(f"Missing {timings_path}; run `tts {ep.id}` first.")
        entries = {b["id"]: b for b in json.loads(timings_path.read_text(encoding="utf-8"))["beats"]}
        wanted = {b.strip() for raw in (args.beats or []) for b in raw.split(",") if b.strip()}
        for beat in ep.beats:
            if (wanted and beat.id not in wanted) or beat.id not in entries:
                continue
            for line in describe_beat_timing(beat, entries[beat.id]):
                print(line)
            if args.words:
                print("    " + "  ".join(f"{w['word']}@{w['start']:.2f}" for w in beat_words(entries[beat.id], beat.narration)))
        return 0

    if args.cmd == "frames":
        sel_beats = [b.strip() for raw in args.beats for b in raw.split(",") if b.strip()] or None
        out = build_storyboard(args.episode, beats=sel_beats, mode=args.mode)
        if out["recorded"]:
            mark_rebuilt(load_episode(args.episode), out["recorded"], "script")
        print(f"storyboard frames: {out['storyboard']} ({len(out['recorded'])} beat(s))")
        return 0

    if args.cmd == "youtube-auth":
        from .youtube_upload import disconnect_youtube, run_oauth_flow

        if args.disconnect:
            disconnect_youtube()
            print("YouTube token removed.")
            return 0
        run_oauth_flow(open_browser=not args.no_browser)
        print("YouTube connected.")
        return 0

    if args.cmd == "upload":
        from .youtube_upload import upload_episode

        rec = upload_episode(
            args.episode,
            privacy=args.privacy,
            language=args.language,
            playlist=args.playlist,
            upload_thumbnail=not args.no_thumbnail,
            upload_captions=not args.no_captions,
        )
        print(f"uploaded: {rec['url']} ({rec['privacy']})")
        print(f"studio:   {rec['studio_url']}")
        if rec.get("playlist_url") and rec.get("playlist_added"):
            print(f"playlist: {rec['playlist_url']}")
        for w in rec.get("warnings", []):
            print(f"warning:  {w}")
        return 0

    if args.cmd == "storyboard":
        out = generate_storyboard(
            args.episode,
            mode=args.mode,
            force=args.force,
            skip_record=args.skip_record,
            only_missing=args.only_missing,
            gh_pages_dir=args.gh_pages,
        )
        print(f"storyboard html: {out['html']}")
        if out.get("gh_pages"):
            print(f"gh-pages html: {out['gh_pages']['html']}")
        print(f"generated {len(out['gifs'])} GIF(s) and {len(out['renders'])} render(s)")
        return 0

    return 1
