"""Isolated GPU worker running inside .venv-tts to synthesize Qwen3-TTS audio."""

from __future__ import annotations

import argparse
import gc
import json
import os
import random
from pathlib import Path
from typing import Any


def _trim_and_normalize(wav: Any, sr: int, pad_s: float = 0.08) -> Any:
    import numpy as np

    arr = np.asarray(wav, dtype=np.float32).squeeze()
    if arr.ndim > 1:
        arr = arr.mean(axis=-1)
    if arr.size == 0:
        return arr

    # Remove DC offset
    arr = arr - float(np.mean(arr))

    # Gentle energy-based silence trim while keeping natural breath padding
    abs_arr = np.abs(arr)
    peak = float(np.max(abs_arr)) or 1.0
    thresh = max(1e-4, peak * 0.012)
    active = np.where(abs_arr > thresh)[0]
    if active.size > 0:
        pad = int(round(pad_s * sr))
        start = max(0, int(active[0]) - pad)
        end = min(arr.size, int(active[-1]) + pad)
        arr = arr[start:end]

    # Gentle 10 ms edge fade to avoid any click
    fade = min(arr.size // 4, int(0.010 * sr))
    if fade > 1:
        arr[:fade] *= np.linspace(0.0, 1.0, fade, dtype=np.float32)
        arr[-fade:] *= np.linspace(1.0, 0.0, fade, dtype=np.float32)

    # Normalize peak to -1.0 dBFS
    peak = float(np.max(np.abs(arr))) or 1.0
    target = 10.0 ** (-1.0 / 20.0)
    arr = arr * (target / peak)
    return arr


def _set_seed(seed: int) -> None:
    import numpy as np
    import torch

    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)
    if torch.cuda.is_available():
        torch.cuda.manual_seed_all(seed)


def run_job(job_path: Path) -> None:
    job = json.loads(job_path.read_text(encoding="utf-8"))
    hf_cache = Path(job["hf_cache"])
    hf_cache.mkdir(parents=True, exist_ok=True)
    os.environ["HF_HOME"] = str(hf_cache)
    os.environ["HUGGINGFACE_HUB_CACHE"] = str(hf_cache / "hub")

    import soundfile as sf
    import torch
    from qwen_tts import Qwen3TTSModel

    device = "cuda:0" if torch.cuda.is_available() else "cpu"
    dtype = torch.bfloat16 if device.startswith("cuda") else torch.float32

    if job.get("mode") == "audition":
        candidates: list[dict[str, Any]] = list(job.get("candidates", []))
        design_model = Qwen3TTSModel.from_pretrained(
            "Qwen/Qwen3-TTS-12Hz-1.7B-VoiceDesign",
            device_map=device,
            dtype=dtype,
            attn_implementation="sdpa",
        )
        for cand in candidates:
            _set_seed(int(cand.get("seed", 3101)))
            wavs, sr = design_model.generate_voice_design(
                text=cand["text"],
                language="English",
                instruct=cand["instruct"],
                non_streaming_mode=True,
            )
            clean = _trim_and_normalize(wavs[0], sr, pad_s=0.10)
            out_wav = Path(cand["out_wav"])
            out_wav.parent.mkdir(parents=True, exist_ok=True)
            sf.write(str(out_wav), clean, sr)
            meta_path = out_wav.with_suffix(".json")
            meta_path.write_text(
                json.dumps(
                    {
                        "name": cand["name"],
                        "seed": int(cand.get("seed", 3101)),
                        "anchor_text": cand["text"],
                        "instruct": cand["instruct"],
                        "duration": round(len(clean) / sr, 3),
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
            print(f"[qwen3-tts] audition {cand['name']}: {len(clean) / sr:.2f}s -> {out_wav}")
        del design_model
        gc.collect()
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
        return

    anchor_wav = Path(job["anchor_wav"])
    anchor_text = job["anchor_text"]
    voice_instruct = job["voice_instruct"]
    force_anchor = bool(job.get("force_anchor", False))
    seed = int(job.get("seed", 2026))
    items: list[dict[str, str]] = list(job.get("items", []))

    # Stage A: Generate persistent expressive Australian voice anchor via VoiceDesign
    if force_anchor or not anchor_wav.exists() or anchor_wav.stat().st_size == 0:
        anchor_wav.parent.mkdir(parents=True, exist_ok=True)
        _set_seed(seed)
        design_model = Qwen3TTSModel.from_pretrained(
            "Qwen/Qwen3-TTS-12Hz-1.7B-VoiceDesign",
            device_map=device,
            dtype=dtype,
            attn_implementation="sdpa",
        )
        wavs, sr = design_model.generate_voice_design(
            text=anchor_text,
            language="English",
            instruct=voice_instruct,
            non_streaming_mode=True,
        )
        clean_anchor = _trim_and_normalize(wavs[0], sr, pad_s=0.10)
        sf.write(str(anchor_wav), clean_anchor, sr)
        print(f"[qwen3-tts] wrote voice anchor: {anchor_wav} ({len(clean_anchor) / sr:.2f}s)")
        del design_model
        gc.collect()
        if torch.cuda.is_available():
            torch.cuda.empty_cache()

    if not items:
        return

    # Stage B: Clone the anchor voice consistently across all episode beats
    base_model = Qwen3TTSModel.from_pretrained(
        "Qwen/Qwen3-TTS-12Hz-1.7B-Base",
        device_map=device,
        dtype=dtype,
        attn_implementation="sdpa",
    )
    clone_prompt = base_model.create_voice_clone_prompt(
        ref_audio=str(anchor_wav),
        ref_text=anchor_text,
        x_vector_only_mode=False,
    )

    for idx, item in enumerate(items):
        _set_seed(seed + 100 + idx)
        wavs, sr = base_model.generate_voice_clone(
            text=item["text"],
            language="English",
            voice_clone_prompt=clone_prompt,
            non_streaming_mode=True,
        )
        clean = _trim_and_normalize(wavs[0], sr, pad_s=0.07)
        out_path = Path(item["out_wav"])
        out_path.parent.mkdir(parents=True, exist_ok=True)
        sf.write(str(out_path), clean, sr)
        print(f"[qwen3-tts] {item['id']}: {len(clean) / sr:.2f}s -> {out_path.name}")

    del base_model
    gc.collect()
    if torch.cuda.is_available():
        torch.cuda.empty_cache()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--job", type=Path, required=True)
    args = parser.parse_args()
    run_job(args.job)


if __name__ == "__main__":
    main()
