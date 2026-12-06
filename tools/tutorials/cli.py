"""Command-line interface for the pixelRef tutorial pipeline."""

from __future__ import annotations

import argparse
from pathlib import Path

from . import EPISODES_DIR
from .board_builder import BUILDERS, build_episode_boards
from .editor import build_audio_preview, edit_episode
from .recorder import record_episode
from .schema import collect_live_shortcuts, load_episode, validate_episode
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

    p_ed = sub.add_parser("edit", help="Assemble final MP4, thumbnail and youtube.md")
    p_ed.add_argument("episode", help="Episode ID or slug")
    p_ed.add_argument("--music", type=Path, help="Optional background music track")
    p_ed.add_argument("--no-music", action="store_true", help="Disable automatic background music")

    p_ren = sub.add_parser("render", help="Run validate -> boards -> tts -> record -> edit end-to-end")
    p_ren.add_argument("episode", help="Episode ID or slug")
    p_ren.add_argument("--tts-engine", dest="engine", help="TTS engine (gemini-tts, qwen3-tts, edge-tts, dry-run, ...)")
    p_ren.add_argument("--voice", help="Override TTS voice id")
    p_ren.add_argument("--mode", choices=("offscreen", "window"), default="offscreen")
    p_ren.add_argument("--force", action="store_true", help="Force regenerate cached TTS audio")
    p_ren.add_argument("--music", type=Path, help="Optional background music track")
    p_ren.add_argument("--no-music", action="store_true", help="Disable automatic background music")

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
        out = record_episode(args.episode, mode=args.mode)
        print(f"recorded {args.episode}: {len(out['screenshots'])} screenshots")
        return 0

    if args.cmd == "edit":
        out = edit_episode(args.episode, music_path=args.music, no_music=args.no_music)
        for k, v in out.items():
            print(f"{k}: {v}")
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

    return 1
