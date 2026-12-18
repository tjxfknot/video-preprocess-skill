#!/usr/bin/env python3
"""Extract 16kHz mono WAV, probe media metadata, and run Whisper word-level transcription."""

from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path


def probe_media(src: Path) -> tuple[float, float]:
    res = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration:stream=codec_type,r_frame_rate",
            "-of",
            "json",
            str(src),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    info = json.loads(res.stdout)
    duration = float(info["format"]["duration"])
    fps = 30.0
    for s in info.get("streams", []):
        if s.get("codec_type") == "video" and s.get("r_frame_rate"):
            num, den = s["r_frame_rate"].split("/")
            if float(den) > 0:
                fps = round(float(num) / float(den), 3)
                break
    return duration, fps


def pick_whisper_model(requested: str) -> str:
    if requested != "auto":
        return requested
    cache_dir = Path.home() / ".cache" / "whisper"
    for candidate in ("medium", "small", "base"):
        if (cache_dir / f"{candidate}.pt").is_file():
            return candidate
    return "base"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--src", required=True, type=Path, help="Source video or audio file")
    ap.add_argument("--work", required=True, type=Path, help="Working directory")
    ap.add_argument("--model", default="auto", choices=("auto", "medium", "small", "base"))
    ap.add_argument("--language", default="zh")
    ap.add_argument("--prompt", default="", help="Optional initial_prompt for domain terms")
    args = ap.parse_args()

    src = args.src.expanduser().resolve()
    work = args.work.expanduser().resolve()
    work.mkdir(parents=True, exist_ok=True)

    duration, fps = probe_media(src)
    wav_path = work / "audio_16k.wav"
    if src != wav_path:
        subprocess.run(
            ["ffmpeg", "-y", "-loglevel", "error", "-i", str(src), "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(wav_path)],
            check=True,
        )

    import whisper

    model_name = pick_whisper_model(args.model)
    model = whisper.load_model(model_name, device="cpu")
    kwargs = {"language": args.language, "word_timestamps": True}
    if args.prompt.strip():
        kwargs["initial_prompt"] = args.prompt.strip()
    result = model.transcribe(str(wav_path), **kwargs)

    (work / "whisper_words.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = [f"[{s['start']:7.2f} -> {s['end']:7.2f}] {s['text'].strip()}" for s in result.get("segments", [])]
    (work / "whisper_transcript.txt").write_text("\n".join(lines), encoding="utf-8")
    probe = {"source": str(src), "duration": round(duration, 3), "fps": fps, "model": model_name}
    (work / "media_probe.json").write_text(json.dumps(probe, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"status": "ok", "model": model_name, "duration": probe["duration"], "segments": len(lines)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
