#!/usr/bin/env python3
"""Plan rough-cut intervals from silences/NG ranges and map Whisper words to the new timeline."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
from pathlib import Path


def probe_duration_fps(src: Path) -> tuple[float, float]:
    res = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration:stream=codec_type,r_frame_rate", "-of", "json", str(src)],
        capture_output=True, text=True, check=True,
    )
    info = json.loads(res.stdout)
    dur = float(info["format"]["duration"])
    fps = 30.0
    for s in info.get("streams", []):
        if s.get("codec_type") == "video" and s.get("r_frame_rate"):
            num, den = s["r_frame_rate"].split("/")
            if float(den) > 0:
                fps = round(float(num) / float(den), 3)
                break
    return dur, fps


def parse_ranges(text: str) -> list[tuple[float, float]]:
    out: list[tuple[float, float]] = []
    for part in text.split(","):
        part = part.strip()
        if not part:
            continue
        a, b = part.split("-", 1)
        out.append((float(a), float(b)))
    return sorted(out)


def detect_silences(audio: Path, noise: str, min_dur: float) -> list[tuple[float, float]]:
    res = subprocess.run(
        ["ffmpeg", "-i", str(audio), "-af", f"silencedetect=noise={noise}:d={min_dur}", "-f", "null", "-"],
        capture_output=True, text=True, check=True,
    )
    silences: list[list[float | None]] = []
    for line in res.stderr.splitlines():
        ms = re.search(r"silence_start:\s*([0-9.]+)", line)
        me = re.search(r"silence_end:\s*([0-9.]+)", line)
        if ms:
            silences.append([float(ms.group(1)), None])
        elif me and silences:
            silences[-1][1] = float(me.group(1))
    return [(s, e) for s, e in silences if e is not None]


def map_words(whisper_path: Path, cuts: list[list[float]]) -> list[dict]:
    w = json.loads(whisper_path.read_text(encoding="utf-8"))
    mapped_cuts = []
    acc = 0.0
    for idx, (s, e) in enumerate(cuts):
        mapped_cuts.append((idx, s, e, acc, acc + (e - s)))
        acc += e - s

    words = []
    for seg in w.get("segments", []):
        for wd in seg.get("words", []):
            ws, we = float(wd["start"]), float(wd["end"])
            mid = (ws + we) / 2.0
            for idx, cs, ce, ns, ne in mapped_cuts:
                if cs - 0.05 <= mid <= ce + 0.05:
                    clamped_s = max(cs, min(ce, ws))
                    clamped_e = max(cs, min(ce, we))
                    new_s = round(ns + (clamped_s - cs), 3)
                    new_e = round(ns + (clamped_e - cs), 3)
                    if new_e <= new_s:
                        new_e = round(min(ne, new_s + 0.08), 3)
                    words.append({"cut_idx": idx, "start": new_s, "end": new_e, "word": wd["word"]})
                    break
    return words


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--src", required=True, type=Path)
    ap.add_argument("--work", required=True, type=Path)
    ap.add_argument("--audio", type=Path, default=None)
    ap.add_argument("--whisper", type=Path, default=None)
    ap.add_argument("--noise", default="-32dB")
    ap.add_argument("--min-silence", type=float, default=0.35)
    ap.add_argument("--gap-normal", type=float, default=0.19)
    ap.add_argument("--gap-major", type=float, default=0.235)
    ap.add_argument("--major-times", default="")
    ap.add_argument("--drop-ranges", default="")
    ap.add_argument("--trim-head", type=float, default=0.0)
    ap.add_argument("--trim-tail", type=float, default=0.0)
    ap.add_argument("--cuts-json", type=Path, default=None)
    ap.add_argument("--no-cut", action="store_true")
    ap.add_argument("--preview-audio", action="store_true")
    args = ap.parse_args()

    work = args.work.expanduser().resolve()
    work.mkdir(parents=True, exist_ok=True)
    audio = (args.audio or (work / "audio_16k.wav")).expanduser().resolve()
    whisper_path = (args.whisper or (work / "whisper_words.json")).expanduser().resolve()

    probe_file = work / "media_probe.json"
    if probe_file.is_file():
        probe = json.loads(probe_file.read_text(encoding="utf-8"))
        total_dur, fps = float(probe["duration"]), float(probe.get("fps", 30))
    else:
        probe_target = audio if audio.is_file() else args.src.expanduser().resolve()
        total_dur, fps = probe_duration_fps(probe_target)

    removes: list[tuple[float, float, str]] = []
    if args.no_cut:
        cuts = [[0.0, round(total_dur, 3)]]
    elif args.cuts_json:
        raw_spec = json.loads(args.cuts_json.expanduser().resolve().read_text(encoding="utf-8"))
        cuts = [[round(float(a), 3), round(float(b), 3)] for a, b in raw_spec["cuts"]]
        fps = float(raw_spec.get("fps", fps))
    else:
        if not audio.is_file():
            raise FileNotFoundError(f"Audio not found for silence detection: {audio}")
        major_set = {float(x) for x in args.major_times.split(",") if x.strip()}
        drops = parse_ranges(args.drop_ranges) if args.drop_ranges else []
        silences = detect_silences(audio, args.noise, args.min_silence)

        events: list[tuple[str, float, float]] = []
        for ss, se in silences:
            if se <= args.trim_head + 0.1 or ss >= total_dur - args.trim_tail - 0.1:
                continue
            if any(ds - 0.15 <= ss <= de + 0.15 for ds, de in drops):
                continue
            events.append(("silence", ss, se))
        for ds, de in drops:
            events.append(("drop", ds, de))
        events.sort(key=lambda x: x[1])

        cuts = []
        cur = args.trim_head
        tail_end = total_dur - args.trim_tail
        for kind, ss, se in events:
            if kind == "drop":
                ke, next_ks, reason = round(ss, 3), round(se, 3), "手动指定删减/NG段"
            else:
                is_major = any(abs(ss - m) < 0.15 for m in major_set)
                gap = args.gap_major if is_major else args.gap_normal
                t_pad = round(gap * 0.48, 3) if is_major else round(gap * 0.34, 3)
                h_pad = round(gap - t_pad, 3)
                if (se - ss) - gap < 0.08:
                    continue
                ke, next_ks = round(ss + t_pad, 3), round(se - h_pad, 3)
                reason = f"{'大转折' if is_major else '句间'}气口 {gap:.3f}s"
            if ke > cur + 0.15:
                cuts.append([round(cur, 3), ke])
                removes.append((ke, next_ks, reason))
                cur = next_ks
        if tail_end > cur + 0.15:
            cuts.append([round(cur, 3), round(tail_end, 3)])

    dur = round(sum(e - s for s, e in cuts), 3)
    spec = {"duration": dur, "fps": int(round(fps)), "source": str(args.src), "cuts": cuts}
    (work / "rough_cut_spec.json").write_text(json.dumps(spec, ensure_ascii=False, indent=2), encoding="utf-8")

    md = [f"# 粗剪切点清单", f"- 原片：`{args.src}`（`{total_dur:.3f}s`）", f"- 粗剪时长：`{dur:.3f}s`（共 `{len(cuts)}` 段）", ""]
    if removes:
        md.extend(["| 删减起止 (s) | 时长 (s) | 说明 |", "| --- | --- | --- |"])
        for rs, re_, rsn in removes:
            md.append(f"| {rs:.3f} – {re_:.3f} | {re_ - rs:.3f} | {rsn} |")
    (work / "cut_manifest.md").write_text("\n".join(md), encoding="utf-8")

    mapped_count = 0
    if whisper_path.is_file():
        words = map_words(whisper_path, cuts)
        mapped_count = len(words)
        (work / "mapped_words.json").write_text(json.dumps(words, ensure_ascii=False, indent=2), encoding="utf-8")
        # 按停顿 >0.35s 粗分行方便 AI 审校阅读
        lines, buf, line_start = [], [], None
        for w in words:
            if line_start is None:
                line_start = w["start"]
            if buf and w["start"] - buf[-1]["end"] > 0.35:
                lines.append(f"[{line_start:6.2f} -> {buf[-1]['end']:6.2f}] " + "".join(x["word"] for x in buf))
                buf, line_start = [], w["start"]
            buf.append(w)
        if buf:
            lines.append(f"[{line_start:6.2f} -> {buf[-1]['end']:6.2f}] " + "".join(x["word"] for x in buf))
        (work / "mapped_transcript.txt").write_text("\n".join(lines), encoding="utf-8")

    if args.preview_audio and audio.is_file():
        fc = ";".join(f"[0:a]atrim=start={s}:end={e},asetpts=PTS-STARTPTS[a{i}]" for i, (s, e) in enumerate(cuts))
        fc += ";" + "".join(f"[a{i}]" for i in range(len(cuts))) + f"concat=n={len(cuts)}:v=0:a=1[aout]"
        subprocess.run(
            ["ffmpeg", "-y", "-loglevel", "error", "-i", str(audio), "-filter_complex", fc, "-map", "[aout]", "-b:a", "128k", str(work / "rough_cut_audio_preview.mp3")],
            check=True,
        )

    print(json.dumps({"status": "ok", "cuts": len(cuts), "duration": dur, "mapped_words": mapped_count}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
