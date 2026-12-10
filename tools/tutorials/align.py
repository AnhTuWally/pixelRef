"""Word timing for narration, and narration-anchored action times.

Actions in ``episode.yaml`` can be timed by what the narrator says instead of by
hand-tuned seconds, so a re-synthesised or re-worded beat stays in sync::

    - type: draw_render_area
      at: "drag across"                 # start when the voice says these words
      tab_wait_until: "magic export"    # any *wait_until field takes a phrase too
      resize_wait_until: {at: "exact pixel size", edge: end, offset: -0.3}

Word times come from, in order of preference:

1. ``aligned``   - forced alignment of the synthesised audio (``faster-whisper``,
                   optional: ``pip install faster-whisper``)
2. ``engine``    - word boundaries reported by the TTS engine (edge-tts, dry-run)
3. ``estimated`` - spread across the audio by character count (always available)

Engine/aligner words follow the *spoken* text (after pronunciation rules) and
may split or merge words, so they are mapped back onto the *script* words with a
sequence match; unmatched script words are interpolated between their matched
neighbours. Anchor phrases are always matched against the script words the
author wrote.
"""

from __future__ import annotations

import difflib
import os
import re
from pathlib import Path
from typing import Any

ALIGN_MODEL_ENV = "PIXELREF_ALIGN_MODEL"
DEFAULT_ALIGN_MODEL = "base.en"

_TOKEN_SPLIT = re.compile(r"[\s\-–—/]+")
_TOKEN_STRIP = re.compile(r"[^\w']+")


def tokenize(text: str) -> list[str]:
    """Lower-case word tokens; hyphens, dashes and slashes split words."""
    out: list[str] = []
    for raw in _TOKEN_SPLIT.split(text or ""):
        tok = _TOKEN_STRIP.sub("", raw.lower()).strip("'")
        if tok:
            out.append(tok)
    return out


def script_words(text: str) -> list[str]:
    """Display words of ``text`` in the same split as :func:`tokenize` (one per token)."""
    out: list[str] = []
    for raw in _TOKEN_SPLIT.split(text or ""):
        if _TOKEN_STRIP.sub("", raw.lower()).strip("'"):
            out.append(raw)
    return out


# ---------------------------------------------------------------------------
# Forced alignment (optional)
# ---------------------------------------------------------------------------

_MODEL: Any = None
_MODEL_FAILED = False


def aligner_available() -> bool:
    try:
        import faster_whisper  # noqa: F401
    except Exception:
        return False
    return True


def aligner_id() -> str:
    return f"faster-whisper:{os.environ.get(ALIGN_MODEL_ENV, DEFAULT_ALIGN_MODEL)}"


def _load_audio_16k(audio_path: Path) -> Any:
    """Decode to 16 kHz mono float32 with ffmpeg (avoids faster-whisper's PyAV path, which breaks
    across PyAV releases)."""
    import subprocess

    import numpy as np

    raw = subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-i", str(audio_path), "-ac", "1", "-ar", "16000", "-f", "f32le", "-"],
        check=True,
        stdout=subprocess.PIPE,
    ).stdout
    return np.frombuffer(raw, dtype=np.float32)


def align_audio(audio_path: Path, prompt: str = "") -> list[dict[str, Any]] | None:
    """Return word cues ``[{start, end, text}]`` for ``audio_path``, or None without an aligner."""
    global _MODEL, _MODEL_FAILED
    if _MODEL_FAILED:
        return None
    try:
        from faster_whisper import WhisperModel
    except Exception:
        return None
    try:
        if _MODEL is None:
            _MODEL = WhisperModel(
                os.environ.get(ALIGN_MODEL_ENV, DEFAULT_ALIGN_MODEL), device="auto", compute_type="int8"
            )
        segments, _info = _MODEL.transcribe(
            _load_audio_16k(audio_path),
            language="en",
            word_timestamps=True,
            initial_prompt=prompt[:400] or None,
            vad_filter=False,
            beam_size=5,
        )
        cues: list[dict[str, Any]] = []
        for seg in segments:
            for w in seg.words or []:
                text = str(w.word).strip()
                if text:
                    cues.append({"start": float(w.start), "end": float(w.end), "text": text})
        return cues
    except Exception as exc:  # noqa: BLE001
        print(f"warning: forced alignment failed ({exc}); falling back to estimated word timing")
        _MODEL_FAILED = True
        return None


# ---------------------------------------------------------------------------
# Script word timing
# ---------------------------------------------------------------------------


def _estimate(words: list[str], t0: float, t1: float) -> list[tuple[float, float]]:
    weights = [len(w) + 1 for w in words]
    total = float(sum(weights)) or 1.0
    span = max(0.0, t1 - t0)
    out: list[tuple[float, float]] = []
    cursor = t0
    for w in weights:
        d = span * (w / total)
        out.append((cursor, cursor + d))
        cursor += d
    return out


def time_script_words(
    narration: str,
    word_cues: list[dict[str, Any]],
    audio_duration: float,
) -> list[dict[str, Any]]:
    """Give every script word of ``narration`` an audio-relative ``start``/``end``.

    ``word_cues`` (engine or aligner output, spoken text) are matched onto the
    script tokens; with no cues the times are estimated by character count.
    """
    display = script_words(narration)
    # script_words() splits exactly like tokenize(), so each display word is one token.
    tokens = [tokenize(w)[0] for w in display]
    n = len(tokens)
    if n == 0:
        return []
    times: list[tuple[float, float] | None] = [None] * n

    cue_tokens: list[str] = []
    cue_times: list[tuple[float, float]] = []
    for cue in word_cues or []:
        parts = tokenize(str(cue.get("text", "")))
        if not parts:
            continue
        s, e = float(cue["start"]), float(cue["end"])
        step = (e - s) / len(parts)
        for i, p in enumerate(parts):
            cue_tokens.append(p)
            cue_times.append((s + i * step, s + (i + 1) * step))

    if cue_tokens:
        sm = difflib.SequenceMatcher(a=tokens, b=cue_tokens, autojunk=False)
        for block in sm.get_matching_blocks():
            for k in range(block.size):
                times[block.a + k] = cue_times[block.b + k]

    # Fill gaps between known anchors (or audio bounds) by character weight.
    i = 0
    while i < n:
        if times[i] is not None:
            i += 1
            continue
        j = i
        while j < n and times[j] is None:
            j += 1
        left = times[i - 1][1] if i > 0 and times[i - 1] else 0.0
        right = times[j][0] if j < n and times[j] else float(audio_duration)
        if right < left:
            right = left
        for k, span in enumerate(_estimate(display[i:j], left, right)):
            times[i + k] = span
        i = j

    out: list[dict[str, Any]] = []
    prev_end = 0.0
    for w, tok, span in zip(display, tokens, times):
        assert span is not None
        s = max(prev_end, min(float(span[0]), audio_duration))
        e = max(s, min(float(span[1]), audio_duration))
        out.append({"word": w, "token": tok, "start": round(s, 3), "end": round(e, 3)})
        prev_end = s
    return out


# ---------------------------------------------------------------------------
# Anchors
# ---------------------------------------------------------------------------


class AnchorError(ValueError):
    pass


def is_anchor(value: Any) -> bool:
    return isinstance(value, str) or (isinstance(value, dict) and "at" in value)


def _anchor_parts(spec: Any) -> tuple[str, float, str, int]:
    if isinstance(spec, str):
        return spec, 0.0, "start", 1
    if isinstance(spec, dict):
        edge = str(spec.get("edge", "start"))
        if edge not in ("start", "end"):
            raise AnchorError(f"anchor edge must be 'start' or 'end', got {edge!r}")
        return str(spec["at"]), float(spec.get("offset", 0.0)), edge, int(spec.get("occurrence", 1))
    raise AnchorError(f"not an anchor: {spec!r}")


def find_phrase(tokens: list[str], phrase: str, occurrence: int = 1) -> tuple[int, int] | None:
    """Return ``(first, last)`` token indexes of the ``occurrence``-th match of ``phrase``."""
    needle = tokenize(phrase)
    if not needle:
        return None
    seen = 0
    for i in range(len(tokens) - len(needle) + 1):
        if tokens[i : i + len(needle)] == needle:
            seen += 1
            if seen == occurrence:
                return i, i + len(needle) - 1
    return None


def check_anchor(narration: str, spec: Any) -> str | None:
    """Return an error message if ``spec`` cannot be found in ``narration``."""
    try:
        phrase, _off, _edge, occ = _anchor_parts(spec)
    except (AnchorError, KeyError, TypeError, ValueError) as exc:
        return str(exc)
    if find_phrase(tokenize(narration), phrase, occ) is None:
        nth = f" (occurrence {occ})" if occ != 1 else ""
        return f"anchor {phrase!r}{nth} not found in narration"
    return None


def resolve_anchor(spec: Any, words: list[dict[str, Any]]) -> float:
    """Seconds (beat-relative, same timeline as ``words``) for a number or phrase anchor."""
    if isinstance(spec, (int, float)) and not isinstance(spec, bool):
        return float(spec)
    phrase, offset, edge, occ = _anchor_parts(spec)
    hit = find_phrase([w["token"] for w in words], phrase, occ)
    if hit is None:
        raise AnchorError(f"anchor {phrase!r} not found in narration")
    t = words[hit[0]]["start"] if edge == "start" else words[hit[1]]["end"]
    return max(0.0, round(float(t) + offset, 3))


def _is_time_key(key: str, action_type: str | None) -> bool:
    return key == "wait_until" or key.endswith("_wait_until") or (action_type == "wait_until" and key == "time")


def iter_time_fields(action_type: str, params: dict[str, Any]):
    """Yield ``(container, key, value)`` for every timing field in an action (recursively)."""

    def walk(node: Any, atype: str | None):
        if isinstance(node, dict):
            for k, v in list(node.items()):
                if _is_time_key(str(k), atype):
                    yield node, k, v
                elif isinstance(v, (dict, list)):
                    yield from walk(v, None)
        elif isinstance(node, list):
            for item in node:
                yield from walk(item, None)

    if "at" in params:
        yield params, "at", params["at"]
    yield from walk(params, action_type)


def resolve_actions(actions: list[Any], words: list[dict[str, Any]]) -> list[Any]:
    """Copy ``ActionSpec`` list with every anchor resolved to seconds.

    ``at:`` on an action becomes a ``wait_until`` inserted just before it.
    """
    import copy

    from .schema import ActionSpec

    out: list[Any] = []
    for act in actions:
        params = copy.deepcopy(act.params)
        at_spec = params.pop("at", None)
        for container, key, value in list(iter_time_fields(act.type, params)):
            if is_anchor(value):
                container[key] = resolve_anchor(value, words)
        if at_spec is not None:
            out.append(ActionSpec(type="wait_until", params={"time": resolve_anchor(at_spec, words)}))
        out.append(ActionSpec(type=act.type, params=params))
    return out


def beat_words(t_entry: dict[str, Any], narration: str) -> list[dict[str, Any]]:
    """Beat-relative word times from a timings.json entry (estimated if the entry predates words)."""
    words = t_entry.get("words")
    if words:
        return list(words)
    pb = float(t_entry.get("pause_before", 0.0))
    est = time_script_words(narration, [], float(t_entry.get("audio_duration", 0.0)))
    for w in est:
        w["start"] = round(w["start"] + pb, 3)
        w["end"] = round(w["end"] + pb, 3)
    return est


_FILLER = frozenset(
    "a an the and or but so to of in on at is it its your you you'll you're this that now then just "
    "with for from by as be are was let's here's".split()
)


def suggest_anchor(t: float, words: list[dict[str, Any]], max_words: int = 4) -> dict[str, Any] | None:
    """Suggest a phrase anchor reproducing time ``t``: a nearby content word, shortest unique phrase."""
    if not words:
        return None
    tokens = [w["token"] for w in words]
    order = sorted(range(len(words)), key=lambda i: abs(float(words[i]["start"]) - t))
    candidates = [i for i in order if tokens[i] not in _FILLER] + [i for i in order if tokens[i] in _FILLER]
    for idx in candidates[:6]:
        for n in range(2, max_words + 1):
            if idx + n > len(tokens):
                break
            phrase = " ".join(tokens[idx : idx + n])
            if find_phrase(tokens, phrase) == (idx, idx + n - 1):
                offset = round(t - float(words[idx]["start"]), 2)
                return {"at": phrase, "offset": offset} if abs(offset) >= 0.05 else {"at": phrase}
    return None


def describe_beat_timing(beat: Any, t_entry: dict[str, Any]) -> list[str]:
    """Human-readable timing report for one beat (used by ``timeline``)."""
    words = beat_words(t_entry, beat.narration)
    total = float(t_entry.get("total_duration", 0.0))
    src = t_entry.get("word_timing", "estimated")
    lines = [f"{beat.id}  {total:.2f}s  word timing: {src}"]
    for idx, act in enumerate(beat.actions):
        for _c, key, value in iter_time_fields(act.type, act.params):
            label = f"  [{idx}] {act.type}.{key}"
            if is_anchor(value):
                try:
                    t = resolve_anchor(value, words)
                    lines.append(f"{label:<44} {t:6.2f}s  <- {value!r}")
                except AnchorError as exc:
                    lines.append(f"{label:<44}  ERROR  {exc}")
            else:
                t = float(value)
                late = "  PAST BEAT END" if total and t > total else ""
                sug = suggest_anchor(t, words)
                hint = f"  suggest: {sug}" if sug else ""
                lines.append(f"{label:<44} {t:6.2f}s{late}{hint}")
    return lines
