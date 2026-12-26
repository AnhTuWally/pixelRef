"""YAML schema, loader and validator for the pixelRef tutorial series."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from . import ASSETS_DIR, BOARDS_DIR, EPISODES_DIR, MANIFEST_PATH, PRONUNCIATION_PATH, ROOT
from .align import check_anchor, is_anchor, iter_time_fields

SUPPORTED_ACTIONS = frozenset({
    "title_card",
    "chapter_card",
    "outro_card",
    "new_empty_board",
    "open_board",
    "import_image",
    "import_movie",
    "enter_3d_orbit",
    "play_youtube_preview",
    "command",
    "select",
    "frame",
    "smooth_frame",
    "smooth_zoom",
    "smooth_pan",
    "smooth_move",
    "smooth_scale",
    "smooth_rotate",
    "smooth_crop",
    "duplicate_node",
    "context_menu_search",
    "show_shortcuts_dialog",
    "popup_panel",
    "close_popups",
    "click_file_row",
    "file_row_set_color",
    "marquee_select",
    "flip_feedback",
    "drag_locked_attempt",
    "set_keycap",
    "minimap_drag",
    "cursor_wiggle",
    "status_toast",
    "move_cursor",
    "click",
    "double_click",
    "drag",
    "key",
    "toggle_panel",
    "hide_panels",
    "highlight_widget",
    "highlight_node",
    "inspector_scroll",
    "wait",
    "wait_until",
    "ensure_inspector",
    "set_exr_view",
    "show_make_template",
    "show_fill_template",
    "show_batch_dialog",
    "show_render_preview",
    "draw_render_area",
    "rename_render_area_tab",
    "click_inspector_control",
    "create_text_typed",
    "canvas_drag",
    "canvas_polyline",
    "pulse_point",
    "quick_edit_color",
    "find_search",
    "mock_browser_open",
    "mock_paint_ghost",
    "mock_screen_pick",
    "click_checklist_item",
    "click_backdrop_collapse",
    "click_branch_collapse",
    "add_tag_live",
    "title_dialog",
    "enter_subcanvas",
    "click_breadcrumb",
    "point_breadcrumb",
    "type_title",
})

# Mouse / pointer gestures that are not registered as QKeySequence shortcuts in Keymap.
GESTURE_KEYCAPS = frozenset({
    "Click",
    "Double-Click",
    "Drag & Drop",
    "Left-Drag",
    "Middle-Drag",
    "Right-Drag",
    "Right-Click",
    "Scroll Wheel",
    "Space + Drag",
    "Alt + Drag",
})


@dataclass
class ChapterSpec:
    id: str
    title: str


@dataclass
class ActionSpec:
    type: str
    params: dict[str, Any] = field(default_factory=dict)


@dataclass
class BeatSpec:
    id: str
    chapter: str
    narration: str
    pause_before: float = 0.0
    pause_after: float = 0.5
    keycap: str = ""
    keycap_start: float = 0.0
    screenshot: str = ""
    screenshot_time: float = -1.0
    hero_screenshot: bool = False
    gif: str = ""
    gif_start: float = 0.0
    gif_duration: float = 0.0
    gif_fps: int = 12
    gif_width: int = 960
    title: str = ""
    step_md: str = ""
    director_note: str = ""
    callout: str = ""
    actions: list[ActionSpec] = field(default_factory=list)


@dataclass
class EpisodeSpec:
    id: str
    slug: str
    track: int
    number: int
    title: str
    short_title: str
    subtitle: str
    board: str
    end_board: str
    chapters: list[ChapterSpec]
    beats: list[BeatSpec]
    path: Path
    tags: list[str] = field(default_factory=list)
    summary: str = ""
    tts_style: str = ""
    youtube: dict[str, Any] = field(default_factory=dict)  # optional: titles (list), intro (str)
    thumbnail: dict[str, Any] = field(default_factory=dict)  # optional: style, headline, tagline, stickers


@dataclass
class SeriesManifest:
    title: str
    subtitle: str
    locale: str
    version: str
    video: dict[str, Any]
    tts: dict[str, Any]
    theme: dict[str, str]
    tracks: list[dict[str, Any]]
    episodes: list[dict[str, Any]]
    music: dict[str, Any] = field(default_factory=dict)


def load_manifest(path: Path = MANIFEST_PATH) -> SeriesManifest:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    series = data["series"]
    return SeriesManifest(
        title=series["title"],
        subtitle=series.get("subtitle", ""),
        locale=series.get("locale", "en-AU"),
        version=str(series.get("version", "")),
        video=dict(data.get("video", {})),
        tts=dict(data.get("tts", {})),
        theme=dict(data.get("theme", {})),
        tracks=list(data.get("tracks", [])),
        episodes=list(data.get("episodes", [])),
        music=dict(data.get("music", {})),
    )


def load_pronunciation(path: Path = PRONUNCIATION_PATH) -> list[dict[str, str]]:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return list(data.get("rules", []))


def resolve_episode_dir(ep_id_or_slug: str) -> Path:
    direct = EPISODES_DIR / ep_id_or_slug
    if direct.is_dir():
        return direct
    for candidate in sorted(EPISODES_DIR.iterdir()) if EPISODES_DIR.exists() else []:
        if candidate.is_dir() and (candidate.name == ep_id_or_slug or candidate.name.startswith(f"{ep_id_or_slug}-")):
            return candidate
    raise FileNotFoundError(f"Episode folder not found for {ep_id_or_slug!r} in {EPISODES_DIR}")


def parse_script_md(path: Path) -> dict[str, str]:
    """Parse ``## <beat_id>`` sections from a human-editable ``script.md`` file.

    Lines beginning with ``>`` (visual stage directions), HTML comments, and
    ``---`` dividers are ignored so writers can focus purely on spoken cadence.
    """
    text = re.sub(r"<!--.*?-->", "", path.read_text(encoding="utf-8"), flags=re.DOTALL)
    sections: dict[str, str] = {}
    current_id: str | None = None
    buf: list[str] = []

    def _flush() -> None:
        if current_id is not None:
            joined = re.sub(r"\s+", " ", " ".join(buf)).strip()
            if joined:
                sections[current_id] = joined

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if line.startswith("## "):
            _flush()
            header = line[3:].strip()
            current_id = header.split()[0] if header else None
            buf = []
            continue
        if current_id is None:
            continue
        if not line or line.startswith(">") or line == "---" or line.startswith("#"):
            continue
        buf.append(line)
    _flush()
    return sections


def write_script_narration(script_path: Path, beat_id: str, narration: str) -> None:
    """Replace the spoken lines of ``## <beat_id>`` in ``script.md`` (stage directions are kept).

    The section is appended if missing. Line endings of an existing file are preserved.
    """
    text = script_path.read_bytes().decode("utf-8") if script_path.exists() else ""
    nl = "\r\n" if "\r\n" in text else "\n"
    lines = text.splitlines()
    body = [ln for ln in re.sub(r"\s+", " ", narration).strip().split("\n")]
    start = next(
        (i for i, ln in enumerate(lines) if ln.strip().startswith("## ") and ln.strip()[3:].split()[:1] == [beat_id]),
        None,
    )
    if start is None:
        if lines and lines[-1].strip():
            lines.append("")
        lines += [f"## {beat_id}", "", *body, ""]
    else:
        end = next((i for i in range(start + 1, len(lines)) if lines[i].strip().startswith("## ")), len(lines))
        section = lines[start + 1 : end]
        keep: list[str] = []
        in_comment = False
        for ln in section:
            st = ln.strip()
            if in_comment or st.startswith("<!--"):
                keep.append(ln)
                in_comment = "-->" not in st
            elif st.startswith(">") or st == "---":
                keep.append(ln)
        trailing_rule = bool(keep) and keep[-1].strip() == "---"
        if trailing_rule:
            keep = keep[:-1]
        new_section = [""] + ([*keep, ""] if keep else []) + body + [""] + (["---", ""] if trailing_rule else [])
        lines[start + 1 : end] = new_section
    script_path.write_bytes((nl.join(lines) + nl).encode("utf-8"))


def load_episode(ep_id_or_slug: str) -> EpisodeSpec:
    ep_dir = resolve_episode_dir(ep_id_or_slug)
    yaml_path = ep_dir / "episode.yaml"
    data = yaml.safe_load(yaml_path.read_text(encoding="utf-8"))
    script_md = ep_dir / "script.md"
    overrides = parse_script_md(script_md) if script_md.exists() else {}
    chapters = [ChapterSpec(id=c["id"], title=c["title"]) for c in data.get("chapters", [])]
    beats: list[BeatSpec] = []
    for raw in data.get("beats", []):
        actions = []
        for act in raw.get("actions", []):
            act_copy = dict(act)
            act_type = act_copy.pop("type")
            actions.append(ActionSpec(type=act_type, params=act_copy))
        bid = raw["id"]
        narration = overrides.get(bid, str(raw.get("narration", "")).strip())
        beats.append(
            BeatSpec(
                id=bid,
                chapter=raw["chapter"],
                narration=narration,
                pause_before=float(raw.get("pause_before", 0.0)),
                pause_after=float(raw.get("pause_after", 0.5)),
                keycap=str(raw.get("keycap", "")).strip(),
                keycap_start=float(raw.get("keycap_start", 0.0)),
                screenshot=str(raw.get("screenshot", "")).strip(),
                screenshot_time=float(raw.get("screenshot_time", -1.0)),
                hero_screenshot=bool(raw.get("hero_screenshot", False)),
                gif=str(raw.get("gif", "")).strip(),
                gif_start=float(raw.get("gif_start", 0.0)),
                gif_duration=float(raw.get("gif_duration", 0.0)),
                gif_fps=int(raw.get("gif_fps", 12)),
                gif_width=int(raw.get("gif_width", 960)),
                title=str(raw.get("title", "")).strip(),
                step_md=str(raw.get("step_md", "")).strip(),
                director_note=str(raw.get("director_note", "")).strip(),
                callout=str(raw.get("callout", "")).strip(),
                actions=actions,
            )
        )
    return EpisodeSpec(
        id=data["id"],
        slug=ep_dir.name,
        track=int(data.get("track", 1)),
        number=int(data.get("number", 1)),
        title=data["title"],
        short_title=str(data.get("short_title") or data["title"]),
        subtitle=str(data.get("subtitle", "")),
        board=str(data.get("board", "")),
        end_board=str(data.get("end_board", "")),
        chapters=chapters,
        beats=beats,
        path=yaml_path,
        tags=list(data.get("tags", [])),
        summary=str(data.get("summary", "")).strip(),
        tts_style=str(data.get("tts_style", "")).strip(),
        youtube=dict(data.get("youtube") or {}),
        thumbnail=dict(data.get("thumbnail") or {}),
    )


def _normalize_keycap(token: str) -> str:
    """Normalize 'Ctrl + Shift + Z' -> 'Ctrl+Shift+Z' for keymap comparison."""
    parts = [p.strip() for p in token.split("+") if p.strip()]
    return "+".join(parts)


def collect_live_shortcuts() -> set[str]:
    """Query pixelRef's live keymap bindings cleanly in headless mode."""
    import os
    import sys

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    tests_dir = str(ROOT / "tests")
    if tests_dir not in sys.path:
        sys.path.insert(0, tests_dir)
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))

    from harness import Harness

    h = Harness()
    try:
        from pixelref.ui.actions import normalize_sequence

        seqs = {normalize_sequence(b.sequence) for b in h.app.keymap.live_bindings()}
        # Standard Qt / tool shortcuts documented in the UI but not all in window keymap
        seqs.update({"Esc", "F1", "Shift+F1"})
        return seqs
    finally:
        h.close()


def _extract_keycap_tokens(keycap: str) -> list[str]:
    """Split a display keycap like 'Shift+F / F' into individual shortcut tokens."""
    if not keycap:
        return []
    return [part.strip() for part in re.split(r"\s*/\s*|\s*,\s*", keycap) if part.strip()]


def validate_episode(
    ep_id_or_slug: str,
    *,
    check_shortcuts: bool = True,
    live_shortcuts: set[str] | None = None,
    check_boards: bool = False,
) -> list[str]:
    """Return a list of human-readable validation errors (empty means valid)."""
    errors: list[str] = []
    try:
        ep = load_episode(ep_id_or_slug)
    except Exception as exc:  # noqa: BLE001
        return [f"Failed to load episode {ep_id_or_slug!r}: {exc}"]

    if not ep.chapters:
        errors.append(f"{ep.id}: no chapters defined")
    chapter_ids = {c.id for c in ep.chapters}
    if len(chapter_ids) != len(ep.chapters):
        errors.append(f"{ep.id}: duplicate chapter id")

    seen_beats: set[str] = set()
    if check_shortcuts and live_shortcuts is None:
        live_shortcuts = collect_live_shortcuts()

    if check_boards and ep.board:
        board_path = BOARDS_DIR / ep.board
        if not board_path.exists():
            errors.append(f"{ep.id}: missing starter board {board_path}")

    for beat in ep.beats:
        if beat.id in seen_beats:
            errors.append(f"{ep.id}: duplicate beat id {beat.id!r}")
        seen_beats.add(beat.id)
        if beat.chapter not in chapter_ids:
            errors.append(f"{ep.id}/{beat.id}: unknown chapter {beat.chapter!r}")
        if not beat.narration:
            errors.append(f"{ep.id}/{beat.id}: empty narration")
        if beat.pause_before < 0:
            errors.append(f"{ep.id}/{beat.id}: negative pause_before")
        if beat.pause_after < 0:
            errors.append(f"{ep.id}/{beat.id}: negative pause_after")

        if check_shortcuts and beat.keycap:
            assert live_shortcuts is not None
            for token in _extract_keycap_tokens(beat.keycap):
                if token in GESTURE_KEYCAPS:
                    continue
                compact = _normalize_keycap(token)
                if compact not in live_shortcuts:
                    errors.append(
                        f"{ep.id}/{beat.id}: keycap {token!r} (normalized {compact!r}) "
                        f"not found in live pixelRef keymap"
                    )

        for idx, action in enumerate(beat.actions):
            if action.type not in SUPPORTED_ACTIONS:
                errors.append(f"{ep.id}/{beat.id} action[{idx}]: unsupported action {action.type!r}")
            for _container, key, value in iter_time_fields(action.type, action.params):
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    continue
                if not is_anchor(value):
                    errors.append(f"{ep.id}/{beat.id} action[{idx}] {key}: expected seconds or a phrase, got {value!r}")
                    continue
                problem = check_anchor(beat.narration, value)
                if problem:
                    errors.append(f"{ep.id}/{beat.id} action[{idx}] {key}: {problem}")
            if action.type == "import_image":
                src = action.params.get("asset") or action.params.get("path")
                if src:
                    p = Path(src)
                    if not p.is_absolute():
                        candidate = ASSETS_DIR / src
                        if not candidate.exists() and not (ROOT / src).exists():
                            # assets may be created by board_builder; flag only if explicitly missing and non-generated
                            pass
            if action.type == "open_board":
                bname = action.params.get("board", "")
                if check_boards and bname and not (BOARDS_DIR / bname).exists():
                    errors.append(f"{ep.id}/{beat.id}: referenced board {bname!r} does not exist")

    return errors
