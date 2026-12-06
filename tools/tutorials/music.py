"""Copyright-safe procedural cosy & playful background music loop for pixelRef tutorials."""

from __future__ import annotations

import math
import wave
from pathlib import Path

import numpy as np

from . import BUILD_DIR


def _midi_to_hz(midi: float) -> float:
    return 440.0 * (2.0 ** ((midi - 69.0) / 12.0))


def _karplus_strong(freq_hz: float, dur_s: float, sr: int, rng: np.random.Generator, brightness: float = 0.52) -> np.ndarray:
    """Warm plucked ukulele / kalimba string using damped Karplus-Strong synthesis."""
    n_samples = max(1, int(round(dur_s * sr)))
    period = max(2, int(round(sr / max(20.0, freq_hz))))
    # Softly smoothed initial pluck (avoids harsh metallic click)
    exc = rng.uniform(-1.0, 1.0, size=period).astype(np.float64)
    exc = np.convolve(exc, [0.25, 0.5, 0.25], mode="same")
    buf = np.zeros(n_samples + period, dtype=np.float64)
    buf[:period] = exc
    decay = 0.9945
    b = max(0.05, min(0.95, brightness))
    for i in range(period, len(buf)):
        buf[i] = decay * (b * buf[i - period] + (1.0 - b) * buf[i - period + 1])
    out = buf[:n_samples]
    # Gentle attack & release envelope
    atk = min(n_samples, int(0.006 * sr))
    if atk > 1:
        out[:atk] *= np.linspace(0.0, 1.0, atk)
    rel = min(n_samples, int(0.08 * sr))
    if rel > 1:
        out[-rel:] *= np.linspace(1.0, 0.0, rel)
    return out


def _marimba_note(freq_hz: float, dur_s: float, sr: int) -> np.ndarray:
    """Warm wooden marimba / celesta chime with gentle harmonic overtone."""
    n_samples = max(1, int(round(dur_s * sr)))
    t = np.arange(n_samples, dtype=np.float64) / sr
    env1 = np.exp(-t * 4.8)
    env2 = np.exp(-t * 14.0)
    tone = 0.78 * np.sin(2.0 * math.pi * freq_hz * t) * env1 + 0.22 * np.sin(2.0 * math.pi * (freq_hz * 2.0) * t) * env2
    atk = min(n_samples, int(0.005 * sr))
    if atk > 1:
        tone[:atk] *= np.linspace(0.0, 1.0, atk)
    rel = min(n_samples, int(0.05 * sr))
    if rel > 1:
        tone[-rel:] *= np.linspace(1.0, 0.0, rel)
    return tone


def _rhodes_chord(midis: list[int], dur_s: float, sr: int) -> np.ndarray:
    """Soft, warm electric-piano pad under 1.5 kHz so narration stays crystal clear."""
    n_samples = max(1, int(round(dur_s * sr)))
    t = np.arange(n_samples, dtype=np.float64) / sr
    sig = np.zeros(n_samples, dtype=np.float64)
    for m in midis:
        f = _midi_to_hz(m)
        sig += 0.85 * np.sin(2.0 * math.pi * f * t) + 0.15 * np.sin(2.0 * math.pi * (f * 2.0) * t) * np.exp(-t * 3.0)
    sig /= max(1, len(midis))
    atk = min(n_samples, int(0.08 * sr))
    rel = min(n_samples, int(0.25 * sr))
    env = np.exp(-t * 0.75)
    if atk > 1:
        env[:atk] *= np.linspace(0.0, 1.0, atk)
    if rel > 1:
        env[-rel:] *= np.linspace(1.0, 0.0, rel)
    # Gentle tremolo warmth
    trem = 0.90 + 0.10 * np.sin(2.0 * math.pi * 3.2 * t)
    return sig * env * trem


def _add_stereo(buf: np.ndarray, sig: np.ndarray, start_idx: int, gain: float, pan: float = 0.0) -> None:
    """Mix mono ``sig`` into circular stereo ``buf`` with seamless loop wrap-around."""
    total = buf.shape[0]
    g_l = gain * math.sqrt(0.5 * (1.0 - max(-1.0, min(1.0, pan))))
    g_r = gain * math.sqrt(0.5 * (1.0 + max(-1.0, min(1.0, pan))))
    n = len(sig)
    end = start_idx + n
    if end <= total:
        buf[start_idx:end, 0] += sig * g_l
        buf[start_idx:end, 1] += sig * g_r
    else:
        first = total - start_idx
        buf[start_idx:total, 0] += sig[:first] * g_l
        buf[start_idx:total, 1] += sig[:first] * g_r
        rem = min(total, n - first)
        buf[:rem, 0] += sig[first : first + rem] * g_l
        buf[:rem, 1] += sig[first : first + rem] * g_r


def generate_cosy_bgm(out_path: Path, sample_rate: int = 48000, bpm: float = 104.0) -> Path:
    """Generate a seamless 16-bar playful F-major ukulele & marimba loop."""
    rng = np.random.default_rng(4207)
    beat_s = 60.0 / bpm
    bar_s = beat_s * 4.0
    n_bars = 16
    loop_s = bar_s * n_bars
    total_samples = int(round(loop_s * sample_rate))
    buf = np.zeros((total_samples, 2), dtype=np.float64)

    # Warm, cheerful 16-bar F major progression (2 bars per chord in A, 1-2 bars in B)
    # Fmaj7 -> Dm7 -> Gm7 -> C9 | Bbmaj7 -> Am7 -> Gm7 -> C7sus4
    chords = [
        # Bar 0-7 (A section)
        ([53, 57, 60, 64], 41),  # Fmaj7 (bass F2)
        ([53, 57, 60, 64], 41),
        ([50, 57, 60, 65], 38),  # Dm7
        ([50, 57, 60, 65], 38),
        ([55, 58, 62, 65], 43),  # Gm7
        ([55, 58, 62, 65], 43),
        ([52, 58, 62, 67], 48),  # C9
        ([52, 58, 62, 67], 48),
        # Bar 8-15 (B section: lifts nicely!)
        ([58, 62, 65, 69], 46),  # Bbmaj7
        ([58, 62, 65, 69], 46),
        ([57, 60, 64, 67], 45),  # Am7
        ([57, 60, 64, 67], 45),
        ([55, 58, 62, 65], 43),  # Gm7
        ([55, 58, 62, 65], 43),
        ([53, 58, 60, 67], 48),  # C7sus4
        ([52, 58, 60, 67], 48),  # C7 resolve
    ]

    # Playful bouncy marimba motif (bar_idx, beat_offset, midi, dur_beats)
    melody = [
        (0, 0.0, 77, 0.7), (0, 1.5, 81, 0.5), (0, 2.5, 79, 0.8),
        (1, 0.5, 76, 0.6), (1, 2.0, 72, 1.1),
        (2, 0.0, 74, 0.7), (2, 1.5, 77, 0.5), (2, 2.5, 81, 0.8),
        (3, 1.0, 79, 1.2), (3, 3.0, 77, 0.6),
        (4, 0.0, 79, 0.7), (4, 1.5, 82, 0.5), (4, 2.5, 81, 0.8),
        (5, 0.5, 77, 0.7), (5, 2.0, 74, 1.0),
        (6, 0.0, 76, 0.6), (6, 1.0, 79, 0.6), (6, 2.0, 84, 1.0),
        (7, 0.5, 81, 0.8), (7, 2.0, 79, 1.3),
        # B section
        (8, 0.0, 82, 0.7), (8, 1.5, 81, 0.6), (8, 2.5, 77, 0.8),
        (9, 0.5, 79, 0.7), (9, 2.0, 81, 1.1),
        (10, 0.0, 84, 0.7), (10, 1.5, 81, 0.5), (10, 2.5, 79, 0.8),
        (11, 0.5, 76, 0.7), (11, 2.0, 72, 1.1),
        (12, 0.0, 74, 0.7), (12, 1.0, 77, 0.6), (12, 2.5, 82, 0.8),
        (13, 0.5, 81, 0.7), (13, 2.0, 79, 1.0),
        (14, 0.0, 77, 0.8), (14, 1.5, 79, 0.7), (14, 2.5, 81, 0.9),
        (15, 0.5, 79, 0.9), (15, 2.5, 76, 1.1),
    ]

    arp_pattern = [0, 1, 2, 3, 2, 1, 3, 2]

    for bar_idx, (chord_midis, bass_midi) in enumerate(chords):
        bar_start = int(round(bar_idx * bar_s * sample_rate))

        # 1. Warm Rhodes chord pad
        pad = _rhodes_chord(chord_midis, bar_s * 0.96, sample_rate)
        _add_stereo(buf, pad, bar_start, gain=0.16, pan=-0.12)

        # 2. Gentle warm bass pulse on beats 1 and 3
        for b_off, g in ((0.0, 0.24), (2.0, 0.16), (2.5, 0.11)):
            idx = int(round((bar_idx * bar_s + b_off * beat_s) * sample_rate))
            n_b = int(round(beat_s * 1.1 * sample_rate))
            tb = np.arange(n_b, dtype=np.float64) / sample_rate
            fb = _midi_to_hz(bass_midi)
            bass = np.sin(2.0 * math.pi * fb * tb) * np.exp(-tb * 3.2)
            atk = min(n_b, int(0.012 * sample_rate))
            bass[:atk] *= np.linspace(0.0, 1.0, atk)
            _add_stereo(buf, bass, idx, gain=g, pan=0.0)

        # 3. Plucked ukulele/kalimba eighth-note arpeggios
        for step, chord_slot in enumerate(arp_pattern):
            note_midi = chord_midis[chord_slot] + 12
            idx = int(round((bar_idx * bar_s + step * 0.5 * beat_s) * sample_rate))
            pluck = _karplus_strong(_midi_to_hz(note_midi), beat_s * 1.15, sample_rate, rng, brightness=0.45)
            pan = -0.35 if step % 2 == 0 else 0.35
            _add_stereo(buf, pluck, idx, gain=0.13, pan=pan)

        # 4. Feather-light brushed shaker on offbeats ("&" of each beat)
        for off in (0.5, 1.5, 2.5, 3.5):
            idx = int(round((bar_idx * bar_s + off * beat_s) * sample_rate))
            n_sh = int(round(0.045 * sample_rate))
            noise = rng.normal(0.0, 1.0, size=n_sh)
            # Band-emphasize high soft brush
            sh = np.diff(noise, prepend=0.0) * np.exp(-np.arange(n_sh) / (0.012 * sample_rate))
            _add_stereo(buf, sh, idx, gain=0.018, pan=0.22)

    # 5. Playful marimba melody sparkles
    for bar_idx, b_off, midi, dur_b in melody:
        idx = int(round((bar_idx * bar_s + b_off * beat_s) * sample_rate))
        note = _marimba_note(_midi_to_hz(midi), dur_b * beat_s, sample_rate)
        pan = 0.18 if bar_idx % 2 == 0 else -0.18
        _add_stereo(buf, note, idx, gain=0.17, pan=pan)

    # Gentle stereo delay ambience (wraps cleanly across loop boundary!)
    d1 = int(0.28 * sample_rate)
    d2 = int(0.43 * sample_rate)
    wet = np.zeros_like(buf)
    wet[:, 0] = 0.14 * np.roll(buf[:, 1], d1) + 0.09 * np.roll(buf[:, 0], d2)
    wet[:, 1] = 0.14 * np.roll(buf[:, 0], d1) + 0.09 * np.roll(buf[:, 1], d2)
    buf = buf + wet

    # Soft limiter & normalize peak to -3 dBFS
    peak = float(np.max(np.abs(buf))) or 1.0
    buf = np.tanh(buf / peak * 1.15)
    norm_peak = float(np.max(np.abs(buf))) or 1.0
    target_amp = 10.0 ** (-3.0 / 20.0)
    buf *= target_amp / norm_peak

    pcm = np.clip(buf * 32767.0, -32768.0, 32767.0).astype("<i2")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(out_path), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm.tobytes())
    return out_path


def ensure_cosy_bgm(force: bool = False, out_root: Path | None = None) -> Path:
    """Return path to cached cosy playful background music WAV, generating if needed."""
    dest = (out_root or (BUILD_DIR / "music")) / "bg_music_cosy.wav"
    if force or not dest.exists() or dest.stat().st_size == 0:
        generate_cosy_bgm(dest)
    return dest
