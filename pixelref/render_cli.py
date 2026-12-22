"""``python -m pixelref render``: fill a template board from inputs files and render it, no window.

    python -m pixelref render BOARD.pxref [--inputs FILE ...] [--sheets FILE ...] [--folder DIR ...]
                                         [--template NAME ...] [--out DIR] [--format png|jpg|tif|pxref]
                                         [--name PATTERN] [--check]
                                         [--ocio CONFIG] [--display D] [--view V] [--look L]
                                         [--input-colorspace CS] [--builtin-color]
                                         [--color-preset NAME] [--lut FILE] [--lut-mode M] [--lut-space CS]
                                         [--apply-view-to scene|all] [--lut-on-display]

Each ``--inputs`` JSON file is one sheet (named after the file unless it says ``"file"``); a
``--sheets`` file (JSON, CSV or TSV) holds many; ``--folder`` makes a sheet of each folder in it.
With none, the template renders as designed (its samples). Every template on the board is rendered
for every sheet, or only those named by ``--template`` (a render area's title). Everything is
checked first: a problem stops the run before anything is written. The board file is not changed,
and neither are your preferences (the run works on a copy of them).

``--format pxref`` bakes each filled template into a board of its own instead of an image: the render
area with plain images (embedded) and texts, no fields left, ready to open and edit.

EXR images render through the board's colour view: its saved colour settings, else your
preferences, else ``$OCIO``. The colour options override that for this run only: a colour preset
first, then the single settings on top of it.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Any

FORMATS = {"png": ".png", "jpg": ".jpg", "jpeg": ".jpg", "tif": ".tif", "tiff": ".tif", "pxref": ".pxref"}


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="python -m pixelref render",
        description="Fill a template board from inputs files and render its templates to images, "
                    "or bake them into boards of their own (--format pxref).")
    p.add_argument("board", help="the template board (.pxref)")
    p.add_argument("--inputs", action="append", default=[], metavar="FILE",
                   help="a JSON inputs file: one sheet, named after the file (repeatable)")
    p.add_argument("--sheets", action="append", default=[], metavar="FILE",
                   help="many sheets: JSON ({\"sheets\": [...]}), CSV or TSV (repeatable)")
    p.add_argument("--folder", action="append", default=[], metavar="DIR",
                   help="a sheet per folder in DIR, images matched to fields by name (repeatable)")
    p.add_argument("--template", action="append", default=[], metavar="NAME",
                   help="render only this template (a render area's title; repeatable)")
    p.add_argument("--out", default="renders", metavar="DIR", help="where the files go (default: renders)")
    p.add_argument("--format", default="png", choices=sorted(FORMATS), help="png, jpg, tif, or pxref: a baked board (default: png)")
    p.add_argument("--name", default="", metavar="PATTERN",
                   help="file names for sheets without one: {{Field}} words, {{#}} the sheet's number")
    p.add_argument("--check", action="store_true", help="only check the inputs; render nothing")
    p.add_argument("--frame", type=int, default=None, metavar="N",
                   help="the frame Time nodes (Node Editor) are evaluated at (default: each one's start frame)")
    color = p.add_argument_group("colour (this run only)")
    color.add_argument("--ocio", metavar="CONFIG",
                       help="render EXRs through this OCIO config (a path or ocio://…; \"\" = $OCIO or the built-in one)")
    color.add_argument("--display", metavar="NAME", help="the OCIO display")
    color.add_argument("--view", metavar="NAME", help="the OCIO view")
    color.add_argument("--look", metavar="NAME", help="an OCIO look (\"\" = none)")
    color.add_argument("--input-colorspace", metavar="NAME",
                       help="the board's default input colour space (\"\" = from the config's file rules)")
    color.add_argument("--builtin-color", action="store_true",
                       help="no colour management: the built-in linear → sRGB view")
    color.add_argument("--color-preset", metavar="NAME", help="a colour preset (built-in, the studio's, yours)")
    color.add_argument("--lut", metavar="FILE", help="a LUT for the board (.cube, .3dl, .csp…; \"\" = none)")
    color.add_argument("--lut-mode", choices=("after_view", "replace_view"),
                       help="after_view: on top of the OCIO view; replace_view: from --lut-space through the LUT")
    color.add_argument("--lut-space", metavar="NAME", help="the colour space a replace_view LUT expects")
    color.add_argument("--apply-view-to", choices=("scene", "all"),
                       help="scene: EXRs and other scene images go through the view (photos and PNGs as they are); "
                            "all: every image")
    color.add_argument("--lut-on-display", action="store_true", default=None,
                       help="the board's LUT grades display images (photos, PNGs) too")
    return p


def set_color(run: Any, args: argparse.Namespace) -> str:
    """Apply the colour options; returns a line saying which view EXRs render through ("" if none given)."""
    given = {"config": args.ocio, "display": args.display, "view": args.view, "look": args.look,
             "input": args.input_colorspace, "lut": getattr(args, "lut", None),
             "lut_mode": getattr(args, "lut_mode", None), "lut_space": getattr(args, "lut_space", None),
             "apply_view_to": getattr(args, "apply_view_to", None),
             "lut_on_display": getattr(args, "lut_on_display", None)}
    preset = getattr(args, "color_preset", None)
    if args.builtin_color:
        if any(v is not None for v in given.values()) or preset:
            raise ValueError("--builtin-color can't be combined with OCIO options")
        run("ocio.set", mode="builtin")
        return "colour: built-in linear → sRGB"
    if preset:
        run("ocio.preset_apply", preset)
        if all(v is None for v in given.values()):
            info = run("ocio.info")
            if info.get("error"):
                raise ValueError(info["error"])
            if info["mode"] != "ocio":
                return f"colour: preset {preset} (built-in linear → sRGB)"
            return f"colour: preset {preset} · OCIO {info['config_used']} · {info['display_used']} / " \
                   f"{info['view_used']}" + (f" · LUT {info['lut_used']}" if info.get("lut_used") else "")
    if all(v is None for v in given.values()):
        return ""
    if not run("ocio.info")["available"]:
        raise ValueError("OpenColorIO isn't installed (pip install opencolorio, or Image → Install OCIO Support…)")
    if args.ocio is not None:  # the config first: display and view are checked against it
        run("ocio.set", mode="ocio", config=args.ocio)
    run("ocio.set", mode="ocio", **{k: v for k, v in given.items() if v is not None and k != "config"})
    info = run("ocio.info")
    if info.get("error"):
        raise ValueError(info["error"])
    return f"colour: OCIO {info['config_used']} · {info['display_used']} / {info['view_used']}" + (
        f" · look {info['look']}" if info.get("look") else "") + (
        f" · LUT {info['lut_used']}" if info.get("lut_used") else "") + (
        " · view on all images" if info.get("apply_view_to") == "all" else "")


def collect_sheets(run: Any, args: argparse.Namespace) -> list[dict[str, Any]]:
    sheets: list[dict[str, Any]] = []
    for path in args.inputs:
        found = run("templates.read_sheets", path)
        for sheet in found:
            if len(found) == 1 and not sheet.get("file"):
                sheet["file"] = Path(path).stem  # trinity.json → trinity.png
        sheets.extend(found)
    for path in args.sheets:
        sheets.extend(run("templates.read_sheets", path))
    for path in args.folder:
        sheets.extend(run("templates.folder_sheets", path))
    if not (args.inputs or args.sheets or args.folder):
        sheets.append({"file": Path(args.board).stem})  # the template as designed
    return sheets


# Plugins the user may have on that a render has no use for: they would start a web browser for the agent's
# terminal, and listen for agents as if this were the app.
NOT_IN_RENDERS = ("agent_panel", "agent_bridge")


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    board = Path(args.board)
    if not board.is_file():
        print(f"pixelref render: no such board: {board}", file=sys.stderr)
        return 2
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")  # no window, works without a display
    from .core.errors import CommandError
    from .core.plugins import DISABLED_KEY
    from .ui import create_app
    from .ui.settings import snapshot

    settings = snapshot()
    off = settings.value(DISABLED_KEY, [], list) or []
    settings.setValue(DISABLED_KEY, [*off, *(p for p in NOT_IN_RENDERS if p not in off)])
    app = create_app([sys.argv[0]], persist_layout=False, load_user_files=False, settings=settings)
    session = app.session
    hood = session.services.get("hood")
    if hood is not None and args.frame is not None:
        hood.frame_override = args.frame  # applied whenever the board is (re)opened
    try:
        try:
            app.run_command("open_scene", str(board.resolve()))
            if session.scene_path is None:
                print(f"pixelref render: could not open {board}", file=sys.stderr)
                return 1
            run = session.run
            try:
                said = set_color(run, args)
            except ValueError as exc:
                print(f"pixelref render: {exc}", file=sys.stderr)
                return 2
            if said:
                print(said, file=sys.stderr)
                if args.format == "pxref":
                    print("pixelref render: colour options don't change a baked board (its EXRs keep their own "
                          "view settings)", file=sys.stderr)
            if not run("templates.fields") and not args.check:
                print(f"pixelref render: {board.name} has no template fields; rendering its render areas as they are",
                      file=sys.stderr)
            sheets = collect_sheets(run, args)
            problems = run("templates.check_sheets", sheets)
            bad = [(i, p) for i, p in enumerate(problems) if p]
            for index, problem in bad:
                label = sheets[index].get("file") or f"sheet {index + 1}"
                print(f"pixelref render: {label}: {problem}", file=sys.stderr)
            if bad:
                return 1
            if args.check:
                print(f"{len(sheets)} sheet{'s' if len(sheets) != 1 else ''} OK")
                return 0

            def progress(done: int, total: int, name: str) -> bool:
                if name:
                    print(f"[{done + 1}/{total}] {name}", file=sys.stderr)
                return True

            written = run("templates.export_batch", sheets, str(Path(args.out).resolve()), FORMATS[args.format],
                          args.name, None, progress, args.template or None)
        except CommandError as exc:
            print(f"pixelref render: {exc}", file=sys.stderr)
            return 1
        for path in written:
            print(path)
        return 0
    finally:
        session.mark_saved()  # the board on disk is never changed
        app.close(force=True)
        # Without an event loop, nothing deletes what closing left for later; Qt must do it while the
        # application still exists (a web view deleted after it crashes the process at exit).
        from PySide6.QtCore import QCoreApplication, QEvent

        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)


if __name__ == "__main__":
    raise SystemExit(main())
