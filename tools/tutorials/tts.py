"""Pluggable Text-to-Speech synthesis, caching, pronunciation and SRT/VTT captions."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import re
import subprocess
import time
import urllib.error
import urllib.request
import wave
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any

from . import BUILD_DIR, ROOT
from .align import align_audio, aligner_available, aligner_id, time_script_words
from .schema import BeatSpec, EpisodeSpec, SeriesManifest, load_manifest, load_pronunciation


def normalize_for_tts(text: str, rules: list[dict[str, str]] | None = None) -> str:
    """Rewrite UI symbols/shortcuts into natural spoken Australian English."""
    if rules is None:
        rules = load_pronunciation()
    out = re.sub(r"\s+", " ", text).strip()
    for rule in rules:
        out = re.sub(rule["pattern"], rule["replace"], out)
    return re.sub(r"\s+", " ", out).strip()


# A narration that starts loud on its first sample (TTS engines sometimes clip their own lead-in) must not
# start on the cut: video transcoders (YouTube's) can swallow the first syllable. Such beats get at least
# this much silence first, whatever their pause_before.
MIN_LEAD_S = 0.2
LOUD_ONSET_RMS = 0.02  # over the first 30 ms


def onset_rms(audio_path: Path, window_s: float = 0.03) -> float:
    """Loudness of the first *window_s* of a clip (0 = silent)."""
    try:
        raw = subprocess.run(
            ["ffmpeg", "-v", "error", "-i", str(audio_path), "-t", f"{window_s:.3f}", "-ac", "1", "-ar", "16000",
             "-f", "s16le", "-"], capture_output=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        return 0.0
    n = len(raw) // 2
    if not n:
        return 0.0
    import array

    samples = array.array("h", raw[: n * 2])
    return (sum(x * x for x in samples) / n) ** 0.5 / 32768.0


def lead_in(pause_before: float, onset: float) -> float:
    """The silence a beat really gets before its narration."""
    return max(pause_before, MIN_LEAD_S) if onset >= LOUD_ONSET_RMS else pause_before


def probe_duration(media_path: Path) -> float:
    """Measure exact audio/video duration in seconds via ffprobe."""
    proc = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(media_path),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    return float(proc.stdout.strip())


class TTSEngine(ABC):
    name: str
    extension: str

    def __init__(self, voice: str, rate: str = "+0%", pitch: str = "+0Hz") -> None:
        self.voice = voice
        self.rate = rate
        self.pitch = pitch

    def cache_key(self, spoken_text: str) -> str:
        payload = f"{self.name}|{self.voice}|{self.rate}|{self.pitch}|{spoken_text}".encode("utf-8")
        return hashlib.sha256(payload).hexdigest()[:16]

    @abstractmethod
    def synthesize(self, spoken_text: str, out_path: Path) -> list[dict[str, Any]]:
        """Write audio to ``out_path`` and return word/phrase cues (start_s, end_s, text)."""


class EdgeTTSEngine(TTSEngine):
    name = "edge-tts"
    extension = ".mp3"

    async def _run(self, spoken_text: str, out_path: Path) -> list[dict[str, Any]]:
        import edge_tts

        comm = edge_tts.Communicate(
            spoken_text,
            voice=self.voice,
            rate=self.rate,
            pitch=self.pitch,
            boundary="WordBoundary",
        )
        cues: list[dict[str, Any]] = []
        audio_bytes = bytearray()
        async for chunk in comm.stream():
            ctype = chunk.get("type")
            if ctype == "audio":
                audio_bytes.extend(chunk["data"])
            elif ctype in ("WordBoundary", "SentenceBoundary"):
                offset_s = float(chunk.get("offset", 0)) / 10_000_000.0
                dur_s = float(chunk.get("duration", 0)) / 10_000_000.0
                word = str(chunk.get("text", "")).strip()
                if word:
                    cues.append({"start": offset_s, "end": offset_s + dur_s, "text": word})
        out_path.write_bytes(bytes(audio_bytes))
        return cues

    def synthesize(self, spoken_text: str, out_path: Path) -> list[dict[str, Any]]:
        return asyncio.run(self._run(spoken_text, out_path))


class DryRunTTSEngine(TTSEngine):
    """Offline zero-dependency engine writing silent WAVs sized to natural speech speed."""

    name = "dry-run"
    extension = ".wav"

    def synthesize(self, spoken_text: str, out_path: Path) -> list[dict[str, Any]]:
        words = [w for w in spoken_text.split() if w]
        duration = max(1.6, len(words) / 2.4)
        sample_rate = 24000
        n_frames = int(round(duration * sample_rate))
        with wave.open(str(out_path), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sample_rate)
            wf.writeframes(b"\x00\x00" * n_frames)
        step = duration / max(1, len(words))
        return [{"start": i * step, "end": (i + 1) * step, "text": w} for i, w in enumerate(words)]


class OpenAITTSEngine(TTSEngine):
    name = "openai"
    extension = ".mp3"

    def synthesize(self, spoken_text: str, out_path: Path) -> list[dict[str, Any]]:
        api_key = os.environ.get("OPENAI_API_KEY", "")
        if not api_key:
            raise RuntimeError("OPENAI_API_KEY environment variable is required for --tts-engine openai")
        import urllib.request

        req = urllib.request.Request(
            "https://api.openai.com/v1/audio/speech",
            data=json.dumps({
                "model": "gpt-4o-mini-tts",
                "voice": self.voice or "nova",
                "input": spoken_text,
            }).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
        )
        with urllib.request.urlopen(req, timeout=60) as resp:
            out_path.write_bytes(resp.read())
        return []


class ElevenLabsTTSEngine(TTSEngine):
    name = "elevenlabs"
    extension = ".mp3"

    def synthesize(self, spoken_text: str, out_path: Path) -> list[dict[str, Any]]:
        api_key = os.environ.get("ELEVENLABS_API_KEY", "")
        if not api_key:
            raise RuntimeError("ELEVENLABS_API_KEY environment variable is required for --tts-engine elevenlabs")
        import urllib.request

        voice_id = self.voice
        req = urllib.request.Request(
            f"https://api.elevenlabs.io/v1/text-to-speech/{voice_id}",
            data=json.dumps({"text": spoken_text, "model_id": "eleven_multilingual_v2"}).encode("utf-8"),
            headers={
                "xi-api-key": api_key,
                "Content-Type": "application/json",
                "Accept": "audio/mpeg",
            },
        )
        with urllib.request.urlopen(req, timeout=60) as resp:
            out_path.write_bytes(resp.read())
        return []


class LocalCommandTTSEngine(TTSEngine):
    """Run an external local TTS CLI (e.g. piper or kokoro) via PIXELREF_TTS_CMD."""

    name = "local-cmd"
    extension = ".wav"

    def synthesize(self, spoken_text: str, out_path: Path) -> list[dict[str, Any]]:
        template = os.environ.get("PIXELREF_TTS_CMD", "")
        if not template:
            raise RuntimeError(
                "PIXELREF_TTS_CMD must be set for --tts-engine local-cmd (placeholders: {out}, {voice})"
            )
        cmd = template.format(out=str(out_path), voice=self.voice)
        subprocess.run(cmd, input=spoken_text, text=True, shell=True, check=True)
        return []


def _load_env_var(name: str) -> str:
    """Return env var value from process environment or repo-root .env file."""
    val = os.environ.get(name, "").strip()
    if val:
        return val
    env_path = ROOT / ".env"
    if env_path.exists():
        for raw_line in env_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, raw_val = line.split("=", 1)
            if key.strip() == name:
                cleaned = raw_val.strip().strip('"').strip("'").strip()
                if cleaned:
                    return cleaned
    return ""


class GeminiTTSEngine(TTSEngine):
    """Expressive natural TTS via Google AI Studio / Gemini Interactions API."""

    name = "gemini-tts"
    extension = ".wav"

    DEFAULT_MODEL = "gemini-3.8-flash-tts"
    DEFAULT_VOICE = "voice_oeiuak50xmbi"
    DEFAULT_STYLE = "warm, confident, and cheerfully enthusiastic with a relaxed natural pace"
    ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/interactions"

    def __init__(
        self,
        voice: str = DEFAULT_VOICE,
        rate: str = "+0%",
        pitch: str = "+0Hz",
        *,
        model: str | None = None,
        style: str | None = None,
    ) -> None:
        super().__init__(voice=voice or self.DEFAULT_VOICE, rate=rate, pitch=pitch)
        self.model = model or self.DEFAULT_MODEL
        self.style = style or self.DEFAULT_STYLE

    def cache_key(self, spoken_text: str) -> str:
        payload = f"{self.name}|{self.model}|{self.voice}|{self.style}|{spoken_text}".encode("utf-8")
        return hashlib.sha256(payload).hexdigest()[:16]

    def synthesize(self, spoken_text: str, out_path: Path) -> list[dict[str, Any]]:
        api_key = _load_env_var("GEMINI_API_KEY")
        if not api_key:
            raise RuntimeError("GEMINI_API_KEY must be set in the environment or repo .env for --engine gemini-tts")

        payload = {
            "model": self.model,
            "store": False,
            "input": [
                {
                    "type": "user_input",
                    "content": [
                        {
                            "type": "text",
                            "text": spoken_text,
                            "annotations": [
                                {
                                    "type": "speech_metadata",
                                    "style": self.style,
                                }
                            ],
                        }
                    ],
                }
            ],
            "response_format": {"type": "audio"},
            "generation_config": {
                "speech_config": [{"voice": self.voice}],
            },
        }
        body_bytes = json.dumps(payload).encode("utf-8")
        backoffs = (2, 5)
        transient_codes = {429, 500, 502, 503, 504}
        resp_data: dict[str, Any] | None = None

        for attempt in range(len(backoffs) + 1):
            req = urllib.request.Request(
                self.ENDPOINT,
                data=body_bytes,
                headers={
                    "x-goog-api-key": api_key,
                    "Content-Type": "application/json",
                },
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=120) as resp:
                    resp_data = json.loads(resp.read().decode("utf-8"))
                break
            except urllib.error.HTTPError as exc:
                err_text = exc.read().decode("utf-8", errors="replace")[:400]
                if exc.code in transient_codes and attempt < len(backoffs):
                    time.sleep(backoffs[attempt])
                    continue
                raise RuntimeError(f"Gemini TTS API error (HTTP {exc.code}): {err_text}") from None
            except (urllib.error.URLError, TimeoutError) as exc:
                if attempt < len(backoffs):
                    time.sleep(backoffs[attempt])
                    continue
                raise RuntimeError(f"Gemini TTS network error: {type(exc).__name__}") from None

        if resp_data is None:
            raise RuntimeError("Gemini TTS failed without a response payload.")

        audio_b64: str | None = None
        for step in resp_data.get("steps", []):
            if step.get("type") == "model_output":
                for part in step.get("content", []):
                    if part.get("type") == "audio" and part.get("data"):
                        audio_b64 = str(part["data"])

        if not audio_b64:
            raise RuntimeError("Gemini TTS response did not contain an audio output block.")

        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(base64.b64decode(audio_b64))
        if out_path.stat().st_size <= 0:
            raise RuntimeError(f"Gemini TTS wrote an empty audio file: {out_path}")
        with wave.open(str(out_path), "rb") as wf:
            if wf.getnframes() <= 0:
                raise RuntimeError(f"Gemini TTS returned a WAV with 0 audio frames: {out_path}")
        return []


class Qwen3TTSEngine(TTSEngine):
    """Local GPU expressive voice via Qwen3-TTS VoiceDesign + consistent Base voice clone."""

    name = "qwen3-tts"
    extension = ".wav"

    DEFAULT_ANCHOR_TEXT = (
        "Hey there! Grab a coffee, get comfy, and let's set up a really lovely "
        "reference board together — I promise it's way easier than it looks."
    )
    DEFAULT_INSTRUCT = (
        "A warm, charming Australian woman in her late twenties with a natural, "
        "gently playful and confident conversational voice. Authentic relaxed Australian "
        "accent, medium-warm vocal tone (not high-pitched or childish), subtle smile in "
        "her voice like a friendly indie illustrator chatting over coffee, smooth natural "
        "cadence and expressive inflection."
    )

    def __init__(
        self,
        voice: str = "aussie_artist_v2",
        rate: str = "+0%",
        pitch: str = "+0Hz",
        *,
        instruct: str | None = None,
        anchor_text: str | None = None,
        force_anchor: bool = False,
    ) -> None:
        super().__init__(voice=voice, rate=rate, pitch=pitch)
        self.instruct = instruct or self.DEFAULT_INSTRUCT
        self.anchor_text = anchor_text or self.DEFAULT_ANCHOR_TEXT
        self.force_anchor = force_anchor

    def cache_key(self, spoken_text: str) -> str:
        payload = f"{self.name}|{self.voice}|{self.instruct}|{spoken_text}".encode("utf-8")
        return hashlib.sha256(payload).hexdigest()[:16]

    def _venv_python(self) -> Path:
        py = ROOT / ".venv-tts" / "Scripts" / "python.exe"
        if not py.exists():
            py = ROOT / ".venv-tts" / "bin" / "python"
        if not py.exists():
            raise RuntimeError(
                "Missing .venv-tts environment for qwen3-tts. Create .venv-tts with torch + qwen-tts first."
            )
        return py

    def synthesize(self, spoken_text: str, out_path: Path) -> list[dict[str, Any]]:
        self.synthesize_batch([{"id": out_path.stem, "text": spoken_text, "out_wav": str(out_path)}])
        return []

    def synthesize_batch(self, items: list[dict[str, str]]) -> None:
        if not items:
            return
        anchor_dir = BUILD_DIR / "voice_anchor"
        anchor_dir.mkdir(parents=True, exist_ok=True)
        anchor_wav = anchor_dir / f"{self.voice}.wav"
        job_path = anchor_dir / "qwen_job.json"
        job_payload = {
            "hf_cache": str(BUILD_DIR / "hf_cache"),
            "anchor_wav": str(anchor_wav),
            "anchor_text": self.anchor_text,
            "voice_instruct": self.instruct,
            "force_anchor": self.force_anchor,
            "seed": 2031,
            "items": items,
        }
        job_path.write_text(json.dumps(job_payload, indent=2), encoding="utf-8")
        worker = Path(__file__).resolve().parent / "qwen_tts_worker.py"
        subprocess.run([str(self._venv_python()), str(worker), "--job", str(job_path)], check=True)


def get_engine(
    engine_name: str | None = None,
    manifest: SeriesManifest | None = None,
    voice: str | None = None,
) -> TTSEngine:
    manifest = manifest or load_manifest()
    tts_cfg = manifest.tts
    chosen = (engine_name or tts_cfg.get("engine", "qwen3-tts")).lower()
    chosen_voice = voice or tts_cfg.get("voice", "aussie_artist_v2")
    rate = tts_cfg.get("rate", "+0%")
    pitch = tts_cfg.get("pitch", "+0Hz")
    if chosen in ("gemini-tts", "gemini"):
        gemini_voice = (
            voice
            or (tts_cfg.get("voice") if tts_cfg.get("engine") in ("gemini-tts", "gemini") else None)
            or tts_cfg.get("gemini_voice")
            or GeminiTTSEngine.DEFAULT_VOICE
        )
        return GeminiTTSEngine(
            voice=gemini_voice,
            rate=rate,
            pitch=pitch,
            model=tts_cfg.get("model"),
            style=tts_cfg.get("style"),
        )
    if chosen == "qwen3-tts":
        return Qwen3TTSEngine(
            voice=chosen_voice,
            rate=rate,
            pitch=pitch,
            instruct=tts_cfg.get("instruct"),
            anchor_text=tts_cfg.get("anchor_text"),
        )
    engines: dict[str, type[TTSEngine]] = {
        "edge-tts": EdgeTTSEngine,
        "dry-run": DryRunTTSEngine,
        "openai": OpenAITTSEngine,
        "elevenlabs": ElevenLabsTTSEngine,
        "local-cmd": LocalCommandTTSEngine,
    }
    if chosen not in engines:
        raise ValueError(
            f"Unknown TTS engine {chosen!r}; expected one of {sorted(['qwen3-tts', 'gemini-tts', *engines])}"
        )
    return engines[chosen](voice=chosen_voice, rate=rate, pitch=pitch)


AUDITION_SAMPLE_TEXT = (
    "Hey there... grab a coffee, and get comfy. "
    "Um, let's see — oh wait, wrong folder... haha, okay, there we go. "
    "Let's put together a really lovely reference board in Pixel Ref. "
    "Take your time — I promise it's way easier than it looks."
)

AUDITION_CANDIDATES: list[dict[str, Any]] = [
    {
        "name": "aussie_velvet",
        "seed": 3101,
        "instruct": (
            "A warm, subtly sultry Australian woman in her late twenties with a smooth, "
            "velvety, slightly breathy voice. Authentic relaxed Australian accent, rich "
            "low-medium register, slow unhurried pace with gentle pauses, intimate cosy "
            "late-night studio feel and a soft playful smile."
        ),
    },
    {
        "name": "aussie_husky",
        "seed": 3202,
        "instruct": (
            "A charming, slightly husky Australian woman in her early thirties with an "
            "effortlessly alluring, warm conversational voice. Authentic relaxed Australian "
            "accent, soft raspy warmth, slow unhurried delivery like an artist friend "
            "chatting over coffee or wine, confident and lightly teasing."
        ),
    },
    {
        "name": "aussie_silky_playful",
        "seed": 3303,
        "instruct": (
            "A captivating, warm Australian woman in her late twenties with a silky, "
            "softly expressive and subtly flirty tone. Relaxed authentic Australian accent, "
            "smooth low-mid voice, slow calm unhurried cadence with playful warmth and "
            "genuine natural pauses."
        ),
    },
    {
        "name": "aussie_mellow_warm",
        "seed": 3404,
        "instruct": (
            "A mellow, deeply soothing Australian woman around thirty with a warm, "
            "attractive, slightly smoky conversational voice. Authentic relaxed Australian "
            "accent, slow unhurried speaking pace, calm and charming with gentle humour "
            "and effortless natural inflection."
        ),
    },
]


def audition_voices(
    *,
    sample_text: str | None = None,
    out_dir: Path | None = None,
) -> list[Path]:
    """Generate 4 slow, warm/sultry Australian voice candidates into build/tutorials/auditions/."""
    aud_dir = out_dir or (BUILD_DIR / "auditions")
    aud_dir.mkdir(parents=True, exist_ok=True)
    text = sample_text or AUDITION_SAMPLE_TEXT
    engine = Qwen3TTSEngine()
    job_path = aud_dir / "audition_job.json"
    candidates = [
        {
            "name": c["name"],
            "seed": c["seed"],
            "instruct": c["instruct"],
            "text": text,
            "out_wav": str(aud_dir / f"{c['name']}.wav"),
        }
        for c in AUDITION_CANDIDATES
    ]
    job_payload = {
        "mode": "audition",
        "hf_cache": str(BUILD_DIR / "hf_cache"),
        "candidates": candidates,
    }
    job_path.write_text(json.dumps(job_payload, indent=2), encoding="utf-8")
    worker = Path(__file__).resolve().parent / "qwen_tts_worker.py"
    subprocess.run([str(engine._venv_python()), str(worker), "--job", str(job_path)], check=True)
    return [Path(c["out_wav"]) for c in candidates]


def select_audition_voice(candidate_name: str) -> Path:
    """Promote an auditioned voice clip to the series voice anchor in series_manifest.yaml."""
    import shutil
    import yaml
    from . import MANIFEST_PATH

    aud_wav = BUILD_DIR / "auditions" / f"{candidate_name}.wav"
    aud_meta = aud_wav.with_suffix(".json")
    if not aud_wav.exists() or not aud_meta.exists():
        raise FileNotFoundError(
            f"Audition clip {aud_wav} not found. Run `python -m tools.tutorials audition` first."
        )
    meta = json.loads(aud_meta.read_text(encoding="utf-8"))
    anchor_dir = BUILD_DIR / "voice_anchor"
    anchor_dir.mkdir(parents=True, exist_ok=True)
    dest_anchor = anchor_dir / f"{candidate_name}.wav"
    shutil.copy2(aud_wav, dest_anchor)

    raw_manifest = yaml.safe_load(MANIFEST_PATH.read_text(encoding="utf-8"))
    raw_manifest.setdefault("tts", {})
    raw_manifest["tts"]["engine"] = "qwen3-tts"
    raw_manifest["tts"]["voice"] = candidate_name
    raw_manifest["tts"]["instruct"] = meta["instruct"]
    raw_manifest["tts"]["anchor_text"] = meta["anchor_text"]
    MANIFEST_PATH.write_text(yaml.safe_dump(raw_manifest, sort_keys=False, allow_unicode=True), encoding="utf-8")
    return dest_anchor


def _group_subtitle_cues(words: list[dict[str, Any]], max_words: int = 9) -> list[dict[str, Any]]:
    """Group timed script words into comfortable ~9-word subtitle phrases."""
    cues: list[dict[str, Any]] = []
    current: list[dict[str, Any]] = []

    def _flush() -> None:
        if current:
            t0 = float(current[0]["start"])
            t1 = max(t0 + 0.4, float(current[-1]["end"]))
            cues.append({"start": round(t0, 3), "end": round(t1, 3), "text": " ".join(w["word"] for w in current)})

    for w in words:
        current.append(w)
        ends_sentence = str(w["word"]).endswith((".", "!", "?", "—", ":"))
        if len(current) >= max_words or (ends_sentence and len(current) >= 4):
            _flush()
            current = []
    _flush()
    # Keep cues from overlapping after the 0.4 s minimum.
    for a, b in zip(cues, cues[1:]):
        a["end"] = min(a["end"], b["start"])
    return cues


def _fmt_srt_time(seconds: float) -> str:
    ms = max(0, int(round(seconds * 1000)))
    hh, rem = divmod(ms, 3_600_000)
    mm, rem = divmod(rem, 60_000)
    ss, milli = divmod(rem, 1000)
    return f"{hh:02d}:{mm:02d}:{ss:02d},{milli:03d}"


def _fmt_vtt_time(seconds: float) -> str:
    return _fmt_srt_time(seconds).replace(",", ".")


def write_captions(timings: dict[str, Any], out_dir: Path, ep_id: str) -> tuple[Path, Path]:
    """Write episode-wide .srt and .vtt caption files from timings data."""
    srt_lines: list[str] = []
    vtt_lines: list[str] = ["WEBVTT", ""]
    idx = 1
    offset = 0.0
    for beat in timings["beats"]:
        for cue in beat.get("cues", []):
            t0 = offset + float(cue["start"])
            t1 = offset + float(cue["end"])
            text = cue["text"]
            srt_lines.extend([str(idx), f"{_fmt_srt_time(t0)} --> {_fmt_srt_time(t1)}", text, ""])
            vtt_lines.extend([f"{_fmt_vtt_time(t0)} --> {_fmt_vtt_time(t1)}", text, ""])
            idx += 1
        offset += float(beat["total_duration"])

    srt_path = out_dir / f"{ep_id}.srt"
    vtt_path = out_dir / f"{ep_id}.vtt"
    srt_path.write_text("\n".join(srt_lines), encoding="utf-8")
    vtt_path.write_text("\n".join(vtt_lines), encoding="utf-8")
    return srt_path, vtt_path


def synthesize_episode(
    ep: EpisodeSpec,
    *,
    engine_name: str | None = None,
    voice: str | None = None,
    force: bool = False,
    out_root: Path | None = None,
) -> dict[str, Any]:
    """Synthesize cached per-beat narration audio, timings.json and SRT/VTT captions."""
    manifest = load_manifest()
    rules = load_pronunciation()
    engine = get_engine(engine_name, manifest, voice)
    if ep.tts_style and hasattr(engine, "style"):
        engine.style = ep.tts_style  # type: ignore[attr-defined]

    ep_build_dir = (out_root or BUILD_DIR) / ep.id
    audio_dir = ep_build_dir / "audio"
    audio_dir.mkdir(parents=True, exist_ok=True)
    cache_path = audio_dir / "cache.json"
    cache: dict[str, Any] = json.loads(cache_path.read_text(encoding="utf-8")) if cache_path.exists() else {}

    pending_items: list[dict[str, str]] = []
    prepared: list[dict[str, Any]] = []
    for beat in ep.beats:
        spoken = normalize_for_tts(beat.narration, rules)
        key = engine.cache_key(spoken)
        audio_file = audio_dir / f"{beat.id}{engine.extension}"
        cached = cache.get(beat.id)
        needs_synth = not (
            not force
            and cached
            and cached.get("hash") == key
            and audio_file.exists()
            and audio_file.stat().st_size > 0
        )
        if needs_synth:
            pending_items.append({"id": beat.id, "text": spoken, "out_wav": str(audio_file), "hash": key})
        prepared.append({
            "beat": beat,
            "spoken": spoken,
            "key": key,
            "audio_file": audio_file,
            "cached": cached,
            "needs_synth": needs_synth,
        })

    word_cues_map: dict[str, list[dict[str, Any]]] = {}
    if pending_items and hasattr(engine, "synthesize_batch"):
        engine.synthesize_batch(pending_items)  # type: ignore[attr-defined]
    else:
        for item in pending_items:
            word_cues_map[item["id"]] = engine.synthesize(item["text"], Path(item["out_wav"]))

    tempo = float(manifest.tts.get("tempo", 1.0)) or 1.0
    use_aligner = aligner_available()
    beat_entries: list[dict[str, Any]] = []
    for row in prepared:
        beat = row["beat"]
        audio_file = row["audio_file"]
        if not row["needs_synth"]:
            cached = row["cached"]
            word_cues = cached.get("word_cues", [])
            audio_dur = float(cached["audio_duration"])
        else:
            word_cues = word_cues_map.get(beat.id, [])
            audio_dur = probe_duration(audio_file)
            cache[beat.id] = {
                "hash": row["key"],
                "spoken": row["spoken"],
                "audio_duration": audio_dur,
                "word_cues": word_cues,
            }

        timing_source = "engine" if word_cues else "estimated"
        if not word_cues and use_aligner:
            entry = cache.setdefault(beat.id, {})
            aligned = entry.get("aligned")
            if not (aligned and aligned.get("hash") == row["key"] and aligned.get("aligner") == aligner_id()):
                got = align_audio(audio_file, prompt=row["spoken"])
                aligned = {"hash": row["key"], "aligner": aligner_id(), "word_cues": got} if got else None
                if aligned:
                    entry["aligned"] = aligned
            if aligned and aligned.get("word_cues"):
                word_cues = aligned["word_cues"]
                timing_source = "aligned"

        entry = cache.setdefault(beat.id, {})
        if entry.get("onset_hash") != row["key"] or "onset_rms" not in entry:
            entry["onset_rms"], entry["onset_hash"] = round(onset_rms(audio_file), 4), row["key"]
        lead = lead_in(beat.pause_before, float(entry["onset_rms"]))
        if lead > beat.pause_before:
            print(f"  {beat.id}: narration starts loud; {lead:.2f}s lead-in (pause_before {beat.pause_before:g})")

        words = time_script_words(beat.narration, word_cues, audio_dur)
        for w in words:
            w["start"] = round(lead + w["start"] / tempo, 3)
            w["end"] = round(lead + w["end"] / tempo, 3)
        cues = _group_subtitle_cues(words)
        total_dur = round(lead + audio_dur + beat.pause_after, 3)
        beat_entries.append(
            {
                "id": beat.id,
                "chapter": beat.chapter,
                "audio_path": str(audio_file),
                "audio_duration": round(audio_dur, 3),
                "pause_before": round(lead, 3),
                "pause_after": round(beat.pause_after, 3),
                "total_duration": total_dur,
                "narration": beat.narration,
                "spoken_text": row["spoken"],
                "cues": cues,
                "word_timing": timing_source,
                "words": words,
            }
        )

    cache_path.write_text(json.dumps(cache, indent=2), encoding="utf-8")
    timings = {
        "episode": ep.id,
        "engine": engine.name,
        "voice": engine.voice,
        "fps": int(manifest.video.get("fps", 30)),
        "beats": beat_entries,
    }
    timings_path = audio_dir / "timings.json"
    timings_path.write_text(json.dumps(timings, indent=2), encoding="utf-8")
    write_captions(timings, ep_build_dir, ep.id)
    # Not persisted: which beats got new audio this run (review state uses it).
    timings["synthesized"] = [item["id"] for item in pending_items]
    return timings
