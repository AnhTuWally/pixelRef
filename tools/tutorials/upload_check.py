"""Upload check (M6): is the final cut ready for YouTube?

Checks the file YouTube will get, not the beats: format, audio/video sync, loudness, that no narration
starts on a cut, and a YouTube simulation (the audio re-encoded the way YouTube streams it, compared
with the original at every beat's first word, where a hard start gets clipped). Results go to
``build/tutorials/<ep>/upload_check.json`` with the final file's timestamp, so a re-render makes them stale.

Statuses: ``pass``, ``warn`` (look at it), ``fail`` (fix before uploading), ``info``.
"""

from __future__ import annotations

import json
import re
import subprocess
import time
from pathlib import Path
from typing import Any

import numpy as np

from . import BUILD_DIR
from .schema import EpisodeSpec, load_manifest

MIN_SPEECH_LEAD_S = 0.15  # narration must start at least this long after its beat's cut
LOUDNESS_RANGE = (-18.0, -12.0)  # LUFS; YouTube plays at about -14 and turns louder videos down
TRUE_PEAK_MAX = -1.0  # dBTP
SIM_SR = 48000
# A word's start after a YouTube-style re-encode: the share of its loudness (10 ms steps, first 150 ms)
# that went missing. Codecs keep the envelope even when the waveform differs; a clipped start loses it.
SIM_WARN, SIM_FAIL = 0.3, 0.5
AV_TAIL_OK_S = 0.25  # audio may run this much past the last frame (the music's tail) without drift


def _probe(path: Path) -> dict[str, Any]:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries",
         "stream=codec_type,codec_name,profile,width,height,pix_fmt,r_frame_rate,sample_rate,channels,start_time,duration,bit_rate"
         ":format=duration,bit_rate", "-of", "json", str(path)],
        capture_output=True, text=True, check=True).stdout
    return json.loads(out)


def _pcm(path: Path, sr: int = SIM_SR, args: list[str] | None = None) -> np.ndarray:
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), *(args or []), "-ac", "1", "-ar", str(sr),
                          "-f", "f32le", "-"], capture_output=True, check=True).stdout
    return np.frombuffer(raw, np.float32)


def _check(cid: str, label: str, status: str, detail: str, **extra: Any) -> dict[str, Any]:
    return {"id": cid, "label": label, "status": status, "detail": detail, **extra}


def beat_starts(ep: EpisodeSpec, ep_build: Path) -> list[tuple[dict[str, Any], float]]:
    """Each beat's timings row and where its clip starts in the cut (the muxed clips' real lengths)."""
    rows = json.loads((ep_build / "audio" / "timings.json").read_text(encoding="utf-8"))["beats"]
    out, t = [], 0.0
    for row in rows:
        out.append((row, t))
        clip = ep_build / "muxed" / f"{row['id']}.mp4"
        dur = None
        if clip.exists():
            try:
                dur = float(_probe(clip)["format"]["duration"])
            except (subprocess.CalledProcessError, KeyError, ValueError):
                dur = None
        t += dur if dur is not None else float(row["total_duration"])
    return out


def check_format(info: dict[str, Any], want_fps: int, want_size: tuple[int, int]) -> list[dict[str, Any]]:
    streams = {s["codec_type"]: s for s in info.get("streams", [])}
    v, a = streams.get("video"), streams.get("audio")
    checks = []
    if v is None or a is None:
        return [_check("format", "Video and audio streams", "fail", "The file needs one video and one audio stream.")]
    num, den = (int(x) for x in v.get("r_frame_rate", "0/1").split("/"))
    fps = num / den if den else 0.0
    problems = []
    if v.get("codec_name") != "h264":
        problems.append(f"video codec {v.get('codec_name')} (want H.264)")
    if v.get("pix_fmt") != "yuv420p":
        problems.append(f"pixel format {v.get('pix_fmt')} (want yuv420p)")
    if (int(v.get("width", 0)), int(v.get("height", 0))) != want_size:
        problems.append(f"{v.get('width')}x{v.get('height')} (want {want_size[0]}x{want_size[1]})")
    if abs(fps - want_fps) > 0.01:
        problems.append(f"{fps:g} fps (want {want_fps})")
    if a.get("codec_name") != "aac" or int(a.get("sample_rate", 0)) != 48000 or int(a.get("channels", 0)) != 2:
        problems.append(f"audio {a.get('codec_name')} {a.get('sample_rate')} Hz × {a.get('channels')} (want AAC 48 kHz stereo)")
    detail = "; ".join(problems) or (f"H.264 {v.get('width')}x{v.get('height')} {fps:g} fps yuv420p · "
                                     f"AAC {int(a['sample_rate']) // 1000} kHz stereo")
    checks.append(_check("format", "Format YouTube expects", "fail" if problems else "pass", detail))

    vd, ad = float(v.get("duration", 0)), float(a.get("duration", 0))
    vs, as_ = float(v.get("start_time", 0)), float(a.get("start_time", 0))
    gap = abs((vs + vd) - (as_ + ad))
    status = "pass" if gap <= AV_TAIL_OK_S and abs(vs - as_) < 0.05 else ("warn" if gap < 0.5 else "fail")
    checks.append(_check("sync", "Audio and video line up", status,
                         f"video {vd:.2f}s from {vs:.3f}s · audio {ad:.2f}s from {as_:.3f}s"
                         + (" (a short audio tail at the end is fine)" if status == "pass" and gap > 0.05 else "")))
    kbps = float(v.get("bit_rate") or info["format"].get("bit_rate") or 0) / 1000
    checks.append(_check("bitrate", "Video bitrate", "info",
                         f"{kbps / 1000:.1f} Mbps. Low is normal for a mostly still screen at CRF 18; YouTube re-encodes anyway."))
    return checks


def check_loudness(path: Path) -> dict[str, Any]:
    log = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(path), "-af", "ebur128=peak=true",
                          "-f", "null", "-"], capture_output=True, text=True).stderr
    summary = log[log.rfind("Summary:"):]
    i_m = re.search(r"I:\s+(-?[\d.]+) LUFS", summary)
    p_m = re.search(r"True peak:\s+Peak:\s+(-?[\d.]+|-inf) dBFS", summary)
    if not i_m:
        return _check("loudness", "Loudness", "warn", "Couldn't measure loudness.")
    lufs = float(i_m.group(1))
    peak = float(p_m.group(1)) if p_m and p_m.group(1) != "-inf" else -99.0
    lo, hi = LOUDNESS_RANGE
    status = "pass"
    notes = []
    if not lo <= lufs <= hi:
        status = "warn"
        notes.append("quiet: YouTube won't turn it up" if lufs < lo else "loud: YouTube will turn it down")
    if peak > 0.0:
        status = "fail"
        notes.append("clips (peak above 0 dBFS)")
    elif peak > TRUE_PEAK_MAX:
        status = "warn" if status == "pass" else status
        notes.append(f"peak above {TRUE_PEAK_MAX:g} dBTP can distort after re-encoding")
    return _check("loudness", "Loudness", status,
                  f"{lufs:.1f} LUFS, true peak {peak:.1f} dBTP (target about -14 LUFS, peak ≤ {TRUE_PEAK_MAX:g})"
                  + (f": {'; '.join(notes)}" if notes else ""), lufs=lufs, peak=peak)


def check_lead_ins(starts: list[tuple[dict[str, Any], float]]) -> dict[str, Any]:
    late = []
    for row, t0 in starts:
        words = row.get("words") or []
        if words and float(words[0]["start"]) < MIN_SPEECH_LEAD_S:
            late.append({"t": round(t0, 2), "beat": row["id"], "lead": float(words[0]["start"]), "word": words[0]["word"]})
    if not late:
        return _check("lead_in", "No narration starts on a cut", "pass",
                      f"every beat's first word is at least {MIN_SPEECH_LEAD_S:g}s after its cut")
    return _check("lead_in", "No narration starts on a cut", "fail",
                  ", ".join(f"{x['beat']} “{x['word']}” at +{x['lead']:.2f}s" for x in late)
                  + ": re-run tts (it adds a lead-in) and re-render", t=late[0]["t"], items=late)


def check_youtube_sim(path: Path, starts: list[tuple[dict[str, Any], float]], work: Path) -> dict[str, Any]:
    """Re-encode the audio as YouTube streams it (Opus, and AAC for older players) and compare every beat's
    first word with the original."""
    work.mkdir(parents=True, exist_ok=True)
    orig = _pcm(path)
    worst: list[dict[str, Any]] = []
    for codec, ext, args in (("opus", "webm", ["-c:a", "libopus", "-b:a", "128k"]),
                             ("aac", "m4a", ["-c:a", "aac", "-b:a", "128k"])):
        sim_file = work / f"youtube_sim.{ext}"
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(path), "-vn", *args, str(sim_file)], check=True)
        sim = _pcm(sim_file)
        for row, t0 in starts:
            words = row.get("words") or []
            if not words:
                continue
            onset = t0 + float(words[0]["start"])
            a, b = int((onset - 0.03) * SIM_SR), int((onset + 0.12) * SIM_SR)
            if a < 0 or b > min(len(orig), len(sim)):
                continue
            def env(x: np.ndarray) -> np.ndarray:
                n = len(x) // 480 * 480
                return np.sqrt(np.mean(x[:n].reshape(-1, 480) ** 2, axis=1))  # 10 ms steps

            ref = env(orig[a:b])
            if float(ref.max()) < 1e-3:
                continue
            best = 9.0  # allow the codec a few ms of delay either way
            for shift in range(-int(0.004 * SIM_SR), int(0.004 * SIM_SR) + 1, 48):
                seg = sim[a + shift:b + shift]
                if len(seg) != b - a:
                    continue
                lost = np.clip(ref - env(seg), 0.0, None)
                best = min(best, float(lost.max() / ref.max()))
            worst.append({"t": round(onset, 2), "beat": row["id"], "word": words[0]["word"], "codec": codec,
                          "lost": round(best, 3)})
    if not worst:
        return _check("youtube_sim", "First words survive YouTube's re-encode", "warn", "No narration onsets to test.")
    worst.sort(key=lambda x: -x["lost"])
    top = worst[0]
    status = "fail" if top["lost"] >= SIM_FAIL else "warn" if top["lost"] >= SIM_WARN else "pass"
    flagged = [w for w in worst if w["lost"] >= SIM_WARN]
    detail = (f"worst: {top['beat']} “{top['word']}” ({top['codec']}, {top['lost']:.0%} of its start lost)"
              if status == "pass" else
              "; ".join(f"{w['beat']} “{w['word']}” {w['codec']} {w['lost']:.0%} lost" for w in flagged[:6]))
    return _check("youtube_sim", "First words survive YouTube's re-encode", status,
                  f"Opus and AAC 128 kbps, every beat's first word compared with the original · {detail}",
                  t=top["t"], items=worst[:12])


def check_black(path: Path) -> dict[str, Any]:
    log = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(path), "-vf",
                          "blackdetect=d=0.5:pix_th=0.10", "-an", "-f", "null", "-"], capture_output=True, text=True).stderr
    spans = [(float(a), float(b)) for a, b in re.findall(r"black_start:([\d.]+) black_end:([\d.]+)", log)]
    if not spans:
        return _check("black", "No black stretches", "pass", "no black stretch of 0.5 s or more")
    return _check("black", "No black stretches", "warn",
                  ", ".join(f"{a:.1f}–{b:.1f}s" for a, b in spans[:6]), t=round(spans[0][0], 2))


def run_upload_check(ep: EpisodeSpec, out_root: Path | None = None) -> dict[str, Any]:
    ep_build = (out_root or BUILD_DIR) / ep.id
    final = ep_build / f"{ep.id}_final.mp4"
    if not final.exists():
        raise FileNotFoundError(f"No final cut yet: {final} (run render)")
    started = time.time()
    try:
        video = load_manifest().video
    except Exception:  # noqa: BLE001
        video = {}
    want_fps = int(video.get("fps", 30))
    want_size = (int(video.get("width", 1920)), int(video.get("height", 1080)))
    starts = beat_starts(ep, ep_build)
    checks = [
        *check_format(_probe(final), want_fps, want_size),
        check_loudness(final),
        check_lead_ins(starts),
        check_youtube_sim(final, starts, ep_build / "upload_check"),
        check_black(final),
    ]
    order = {"fail": 3, "warn": 2, "pass": 1, "info": 0}
    overall = max((c["status"] for c in checks), key=lambda s: order[s])
    result = {
        "episode": ep.id,
        "file": str(final),
        "final_mtime": final.stat().st_mtime,
        "checked_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "seconds": round(time.time() - started, 1),
        "overall": "pass" if overall == "info" else overall,
        "checks": checks,
    }
    (ep_build / "upload_check.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    return result


def load_upload_check(ep: EpisodeSpec, out_root: Path | None = None) -> dict[str, Any] | None:
    """The last check, with ``stale`` set when the final cut changed after it."""
    ep_build = (out_root or BUILD_DIR) / ep.id
    path, final = ep_build / "upload_check.json", ep_build / f"{ep.id}_final.mp4"
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    data["stale"] = not final.exists() or abs(final.stat().st_mtime - float(data.get("final_mtime", 0))) > 1e-3
    return data


def report_text(result: dict[str, Any]) -> str:
    icon = {"pass": "✓", "warn": "!", "fail": "✗", "info": "·"}
    lines = [f"Upload check {result['episode']}: {result['overall'].upper()} ({result['checked_at']})"]
    for c in result["checks"]:
        lines.append(f"  {icon[c['status']]} {c['label']}: {c['detail']}")
    return "\n".join(lines)
