#!/usr/bin/env python3
"""Composite rendered parts with base talking-head, SFX, ducked BGM, and run audio/frame QA."""

from __future__ import annotations

import argparse
import json
import math
import os
import platform
import random
import re
import shutil
import struct
import subprocess
import time
import wave
from pathlib import Path


def find_bin(name: str) -> str:
    found = shutil.which(name)
    if found:
        return found
    for candidate in (f"/opt/homebrew/bin/{name}", f"/usr/local/bin/{name}"):
        if os.path.exists(candidate):
            return candidate
    raise FileNotFoundError(f"Cannot find {name} in PATH.")


def pick_encoder() -> list[str]:
    if platform.system() == "Darwin":
        return ["-c:v", "h264_videotoolbox", "-b:v", "10M"]
    return ["-c:v", "libx264", "-preset", "veryfast", "-crf", "18"]


def write_stereo_wav(path: Path, buf: list[float], sr: int = 48000) -> None:
    pcm = bytearray()
    for s in buf:
        ival = int(max(-0.95, min(0.95, s)) * 32767.0)
        pcm.extend(struct.pack("<hh", ival, ival))
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(bytes(pcm))


def synthesize_sfx(out_wav: Path, duration: float, cues: list[dict]) -> None:
    sr = 48000
    n = int(math.ceil(duration * sr))
    buf = [0.0] * n
    rng = random.Random(42)

    for c in cues:
        ct, tp = float(c["t"]), c.get("type", "pop")
        start = int(ct * sr)
        if tp in ("stamp", "boom"):
            length, phase = int(0.22 * sr), 0.0
            for i in range(length):
                if start + i >= n:
                    break
                u = i / length
                phase += 2.0 * math.pi * (115.0 - 73.0 * (u ** 0.55)) / sr
                buf[start + i] += 0.44 * math.sin(phase) * math.exp(-10.0 * u)
        elif tp == "whoosh":
            length, lp = int(0.32 * sr), 0.0
            for i in range(length):
                if start + i >= n:
                    break
                u = i / length
                lp += (0.03 + 0.18 * math.sin(math.pi * u)) * (rng.uniform(-1.0, 1.0) - lp)
                buf[start + i] += 0.25 * (math.sin(math.pi * u) ** 1.1) * math.exp(-1.4 * u) * lp
        elif tp == "chime":
            length = int(0.45 * sr)
            for i in range(length):
                if start + i >= n:
                    break
                u = i / length
                env = min(1.0, u / 0.04) * math.exp(-4.8 * u)
                buf[start + i] += 0.22 * env * (0.5 * math.sin(2.0 * math.pi * 587.33 * (i / sr)) + 0.5 * math.sin(2.0 * math.pi * 880.0 * (i / sr)))
        else:
            length, phase = int(0.14 * sr), 0.0
            for i in range(length):
                if start + i >= n:
                    break
                u = i / length
                phase += 2.0 * math.pi * (300.0 + 360.0 * (1.0 - (1.0 - u) ** 2.2)) / sr
                buf[start + i] += 0.34 * math.sin(math.pi * min(1.0, u * 6.0)) * math.sin(phase) * math.exp(-6.5 * u)

    write_stereo_wav(out_wav, buf, sr)


def synthesize_bgm(out_wav: Path, duration: float, mood: str) -> None:
    sr = 48000
    n = int(math.ceil(duration * sr))
    buf = [0.0] * n
    chords = [[110.0, 164.81, 220.0], [98.0, 146.83, 196.0]] if mood == "dark" else [[220.0, 261.63, 329.63], [174.61, 220.0, 261.63]]
    lp = 0.0
    for i in range(n):
        t = i / sr
        c = chords[int(t // 2.5) % len(chords)]
        lt = t % 2.5
        val = sum(math.sin(2.0 * math.pi * f * t) for f in c) / len(c)
        lp += 0.12 * (0.30 * min(1.0, lt / 0.1) * math.exp(-0.5 * lt) * val - lp)
        buf[i] = lp * min(1.0, t / 0.5) * min(1.0, (duration - t) / 0.8)
    write_stereo_wav(out_wav, buf, sr)


def measure_ebur128(ffmpeg: str, mp4_path: Path) -> dict:
    res = subprocess.run([ffmpeg, "-i", str(mp4_path), "-af", "ebur128=peak=true", "-f", "null", "-"], capture_output=True, text=True, check=True)
    mi = re.findall(r"I:\s*([-\d.]+)\s*LUFS", res.stderr)
    mtp = re.findall(r"Peak:\s*([-\d.]+)\s*dBFS", res.stderr)
    return {"integrated_lufs": float(mi[-1]) if mi else None, "true_peak_dbfs": float(mtp[-1]) if mtp else None}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", required=True, type=Path)
    ap.add_argument("--spec", required=True, type=Path)
    ap.add_argument("--work", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--mood", choices=("dark", "bright"), default="bright")
    ap.add_argument("--qa-sheet", type=Path, default=None)
    args = ap.parse_args()

    ffmpeg = find_bin("ffmpeg")
    spec = json.loads(args.spec.read_text(encoding="utf-8"))
    args.out.parent.mkdir(parents=True, exist_ok=True)

    sfx_wav = args.work / "sfx.wav"
    bgm_wav = args.work / "bgm.wav"
    synthesize_sfx(sfx_wav, float(spec["duration"]), spec.get("sfx_cues", []))
    synthesize_bgm(bgm_wav, float(spec["duration"]), args.mood)

    inputs = ["-i", str(args.base)]
    v_chains, seg_labels = [], []
    for idx, part in enumerate(spec["parts"], start=1):
        ext = "mov" if part.get("alpha") else "mp4"
        pfile = args.work / f"{part['name']}_{'alpha' if part.get('alpha') else 'opaque'}.{ext}"
        inputs.extend(["-i", str(pfile)])
        if part.get("alpha"):
            v_chains.append(f"[0:v]trim=start_frame={part['start_frame']}:end_frame={part['end_frame']},setpts=PTS-STARTPTS[b{idx}];[b{idx}][{idx}:v]overlay=0:0:shortest=1[seg{idx}]")
        else:
            v_chains.append(f"[{idx}:v]setpts=PTS-STARTPTS[seg{idx}]")
        seg_labels.append(f"[seg{idx}]")

    sfx_idx = len(spec["parts"]) + 1
    bgm_idx = sfx_idx + 1
    inputs.extend(["-i", str(sfx_wav), "-i", str(bgm_wav)])

    def run_comp(use_limiter: bool) -> float:
        t0 = time.perf_counter()
        ac = "loudnorm=I=-16:TP=-2.0:LRA=7" + (",alimiter=limit=0.85:level=false" if use_limiter else "")
        fc = ";".join(v_chains) + (
            f";{''.join(seg_labels)}concat=n={len(seg_labels)}:v=1:a=0[vout];"
            f"[0:a]volume=1.5,asplit=2[sp_mix][sp_sc];"
            f"[{bgm_idx}:a]volume=0.14[bgm_raw];"
            f"[bgm_raw][sp_sc]sidechaincompress=threshold=0.03:ratio=4:attack=30:release=350[bgm_duck];"
            f"[sp_mix][bgm_duck][{sfx_idx}:a]amix=inputs=3:duration=first:normalize=0,{ac}[aout]"
        )
        subprocess.run([
            ffmpeg, "-y", "-loglevel", "error", *inputs, "-filter_complex", fc,
            "-map", "[vout]", "-map", "[aout]", *pick_encoder(), "-pix_fmt", "yuv420p",
            "-r", str(spec.get("fps", 30)), "-movflags", "+faststart",
            "-c:a", "aac", "-b:a", "192k", "-ar", "48000", str(args.out),
        ], check=True)
        return round(time.perf_counter() - t0, 3)

    wall = run_comp(False)
    aqa = measure_ebur128(ffmpeg, args.out)
    if aqa["true_peak_dbfs"] is not None and aqa["true_peak_dbfs"] >= -1.0:
        wall = run_comp(True)
        aqa = measure_ebur128(ffmpeg, args.out)

    if args.qa_sheet:
        qa_dir = args.work / "qa_final"
        qa_dir.mkdir(parents=True, exist_ok=True)
        dur = float(spec["duration"])
        for i in range(12):
            ts = round(((i + 0.5) / 12) * dur, 2)
            subprocess.run([ffmpeg, "-y", "-loglevel", "error", "-ss", str(ts), "-i", str(args.out), "-frames:v", "1", str(qa_dir / f"f_{i+1:02d}.png")], check=True)
        subprocess.run([ffmpeg, "-y", "-loglevel", "error", "-pattern_type", "glob", "-i", str(qa_dir / "f_*.png"), "-vf", "scale=360:640,tile=4x3", str(args.qa_sheet)], check=True)

    print(json.dumps({"status": "ok", "output": str(args.out), "composite_wall_s": wall, "size_mb": round(args.out.stat().st_size / (1024 * 1024), 2), "audio_qa": aqa}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
