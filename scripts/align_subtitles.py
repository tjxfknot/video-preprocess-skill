#!/usr/bin/env python3
"""Align reviewed subtitle lines to word-level timestamps and fill short gaps seamlessly."""

from __future__ import annotations

import argparse
import difflib
import json
import re
from pathlib import Path


def norm_text(s: str) -> str:
    return re.sub(r"[^\u4e00-\u9fffA-Za-z0-9]", "", s)


def fmt_srt(sec: float) -> str:
    ms = round(sec * 1000)
    h, rem = divmod(ms, 3600000)
    m, rem = divmod(rem, 60000)
    s, ms = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--work", required=True, type=Path)
    ap.add_argument("--lines", required=True, type=Path, help="Plain text file, one subtitle per line")
    ap.add_argument("--spec", type=Path, default=None)
    ap.add_argument("--words", type=Path, default=None)
    ap.add_argument("--max-gap-fill", type=float, default=1.0)
    ap.add_argument("--y", type=float, default=-0.56)
    ap.add_argument("--min-dur", type=float, default=0.35)
    ap.add_argument("--revision", default=None, help="Optional draft revision to also emit patch_add_captions.json")
    args = ap.parse_args()

    work = args.work.expanduser().resolve()
    spec = json.loads((args.spec or (work / "rough_cut_spec.json")).expanduser().resolve().read_text(encoding="utf-8"))
    words = json.loads((args.words or (work / "mapped_words.json")).expanduser().resolve().read_text(encoding="utf-8"))
    duration = float(spec["duration"])

    raw_lines = [ln.strip() for ln in args.lines.expanduser().resolve().read_text(encoding="utf-8").splitlines() if ln.strip()]
    if not raw_lines:
        raise ValueError("lines file is empty")

    asr_chars: list[dict] = []
    for w in words:
        t = norm_text(w["word"])
        if not t:
            continue
        ws, we = float(w["start"]), float(w["end"])
        step = (we - ws) / len(t)
        for i, ch in enumerate(t):
            asr_chars.append({"ch": ch, "start": ws + i * step, "end": ws + (i + 1) * step})

    clean_chars: list[str] = []
    cap_spans: list[tuple[int, int, str]] = []
    for text in raw_lines:
        nt = norm_text(text)
        if not nt:
            continue
        s_idx = len(clean_chars)
        clean_chars.extend(list(nt))
        cap_spans.append((s_idx, len(clean_chars), text))

    sm = difflib.SequenceMatcher(None, "".join(clean_chars), "".join(c["ch"] for c in asr_chars), autojunk=False)
    anchors = [(b.a + k, b.b + k) for b in sm.get_matching_blocks() for k in range(b.size)]

    mapped: list[tuple[float, float] | None] = [None] * len(clean_chars)
    for ci, ai in anchors:
        mapped[ci] = (asr_chars[ai]["start"], asr_chars[ai]["end"])

    sentinels = [(-1, -1)] + anchors + [(len(clean_chars), len(asr_chars))]
    for idx in range(len(sentinels) - 1):
        c0, a0 = sentinels[idx]
        c1, a1 = sentinels[idx + 1]
        gap_c = c1 - c0 - 1
        if gap_c <= 0:
            continue
        a_lo, a_hi = max(0, a0 + 1), min(len(asr_chars) - 1, a1 - 1)
        if a_hi < a_lo:
            ref = asr_chars[min(len(asr_chars) - 1, max(0, a0))]
            for k in range(1, gap_c + 1):
                mapped[c0 + k] = (ref["start"], ref["end"])
        else:
            span_a = a_hi - a_lo + 1
            for k in range(1, gap_c + 1):
                ai = min(a_hi, a_lo + int(((k - 0.5) / gap_c) * span_a))
                mapped[c0 + k] = (asr_chars[ai]["start"], asr_chars[ai]["end"])

    aligned = []
    for c_start, c_end, text in cap_spans:
        t0 = max(0.0, mapped[c_start][0])
        t1 = min(duration, mapped[c_end - 1][1])
        if t1 - t0 < args.min_dur:
            t1 = min(duration, t0 + args.min_dur)
        aligned.append({"start": round(t0, 3), "end": round(t1, 3), "text": text, "y": args.y})

    filled, max_gap, kept_long = 0, 0.0, 0
    for i in range(len(aligned) - 1):
        cur, nxt = aligned[i], aligned[i + 1]
        if cur["end"] > nxt["start"]:
            mid = round((cur["end"] + nxt["start"]) / 2.0, 3)
            cur["end"] = max(cur["start"] + args.min_dur, mid)
            nxt["start"] = min(nxt["end"] - args.min_dur, cur["end"])
        else:
            gap = round(nxt["start"] - cur["end"], 3)
            if 0.0 < gap <= args.max_gap_fill:
                cur["end"] = nxt["start"]
                filled += 1
                max_gap = max(max_gap, gap)
            elif gap > args.max_gap_fill:
                kept_long += 1

    if aligned and 0.0 < duration - aligned[-1]["end"] <= args.max_gap_fill:
        aligned[-1]["end"] = round(duration, 3)

    for i, item in enumerate(aligned):
        assert 0.0 <= item["start"] < item["end"] <= duration, f"Bounds error at {i}: {item}"
        if i > 0:
            prev = aligned[i - 1]
            prev_end_us = round(prev["start"] * 1_000_000) + round((prev["end"] - prev["start"]) * 1_000_000)
            cur_start_us = round(item["start"] * 1_000_000)
            assert prev_end_us <= cur_start_us, f"Microsecond overlap at {i}: {prev_end_us} > {cur_start_us}"

    (work / "captions_aligned.json").write_text(json.dumps(aligned, ensure_ascii=False, indent=2), encoding="utf-8")
    srt_lines = [f"{i}\n{fmt_srt(it['start'])} --> {fmt_srt(it['end'])}\n{it['text']}\n" for i, it in enumerate(aligned, 1)]
    (work / "subtitles_reviewed.srt").write_text("\n".join(srt_lines), encoding="utf-8")

    full_spec = dict(spec)
    full_spec["captions"] = aligned
    (work / "spec_with_captions.json").write_text(json.dumps(full_spec, ensure_ascii=False, indent=2), encoding="utf-8")

    if args.revision:
        patch = {"revision": args.revision, "add": {"captions": aligned}}
        (work / "patch_add_captions.json").write_text(json.dumps(patch, ensure_ascii=False, indent=2), encoding="utf-8")

    print(json.dumps({
        "status": "ok",
        "captions": len(aligned),
        "anchor_ratio": round(len(anchors) / len(clean_chars), 3),
        "filled_gaps": filled,
        "max_filled_gap": round(max_gap, 3),
        "kept_long_gaps": kept_long,
        "end_s": aligned[-1]["end"],
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
