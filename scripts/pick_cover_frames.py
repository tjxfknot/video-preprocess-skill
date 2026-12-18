#!/usr/bin/env python3
"""Extract candidate cover frames from stable talking-head moments, build a numbered contact sheet,
and place AI-selected frames onto an independent Jianying track."""

from __future__ import annotations

import argparse
import json
import math
import shutil
import subprocess
import tempfile
from pathlib import Path


def pick_font() -> str | None:
    for candidate in (
        "/System/Library/Fonts/Helvetica.ttc",
        "/System/Library/Fonts/Supplemental/Arial.ttf",
        "/System/Library/Fonts/PingFang.ttc",
        "C:/Windows/Fonts/arial.ttf",
        "C:/Windows/Fonts/msyh.ttc",
    ):
        if Path(candidate).is_file():
            return candidate
    return None


def probe_video(src: Path) -> tuple[float, int, int]:
    res = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "format=duration:stream=width,height",
            "-of",
            "json",
            str(src),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    info = json.loads(res.stdout)
    dur = float(info["format"]["duration"])
    st = info["streams"][0]
    return dur, int(st["width"]), int(st["height"])


def choose_sample_times(total_dur: float, count: int, spec_path: Path | None) -> list[float]:
    if spec_path and spec_path.is_file():
        spec = json.loads(spec_path.read_text(encoding="utf-8"))
        cuts = [[float(a), float(b)] for a, b in spec.get("cuts", []) if float(b) - float(a) >= 0.4]
        if cuts:
            anchors: list[float] = []
            # 优先从各保留段首尾气口附近取样，再按段均匀补齐
            step = max(1, len(cuts) // count)
            for idx in range(0, len(cuts), step):
                s, e = cuts[idx]
                anchors.append(round(min(e - 0.12, s + 0.15), 3))
                if len(anchors) >= count:
                    break
            if len(anchors) < count:
                # 从较长保留段中段补齐
                for s, e in sorted(cuts, key=lambda x: -(x[1] - x[0])):
                    mid = round((s + e) / 2.0, 3)
                    if all(abs(mid - a) > 1.0 for a in anchors):
                        anchors.append(mid)
                    if len(anchors) >= count:
                        break
            return sorted(anchors[:count])

    lo, hi = total_dur * 0.05, total_dur * 0.95
    if count <= 1:
        return [round(total_dur / 2.0, 3)]
    return [round(lo + (hi - lo) * i / (count - 1), 3) for i in range(count)]


def cmd_extract(args: argparse.Namespace) -> int:
    src = args.src.expanduser().resolve()
    work = args.work.expanduser().resolve()
    cand_dir = work / "cover_candidates"
    cand_dir.mkdir(parents=True, exist_ok=True)

    spec_path = args.spec or (work / "rough_cut_spec.json")
    total_dur, width, height = probe_video(src)
    times = choose_sample_times(total_dur, args.count, spec_path if spec_path.is_file() else None)

    font = pick_font()
    candidates = []
    with tempfile.TemporaryDirectory(prefix="cover-thumbs-") as tmp:
        tmp_dir = Path(tmp)
        for i, t in enumerate(times, start=1):
            out_png = cand_dir / f"cand_{i:02d}.png"
            win_start = max(0.0, t - 0.12)
            subprocess.run(
                [
                    "ffmpeg", "-y", "-loglevel", "error",
                    "-ss", str(win_start), "-i", str(src), "-t", "0.30",
                    "-vf", "thumbnail=n=9", "-frames:v", "1", str(out_png),
                ],
                check=False,
            )
            if not out_png.is_file() or out_png.stat().st_size == 0:
                subprocess.run(
                    ["ffmpeg", "-y", "-loglevel", "error", "-ss", str(t), "-i", str(src), "-frames:v", "1", str(out_png)],
                    check=True,
                )

            thumb = tmp_dir / f"t_{i:02d}.png"
            label = f"#{i:02d}  {t:.1f}s"
            vf = "scale=360:640:force_original_aspect_ratio=decrease,pad=360:640:(ow-iw)/2:(oh-ih)/2:black"
            if font:
                vf += f",drawtext=fontfile='{font}':text='{label}':x=12:y=12:fontsize=28:fontcolor=white:box=1:boxcolor=black@0.75:boxborderw=8"
            else:
                vf += f",drawtext=text='{label}':x=12:y=12:fontsize=28:fontcolor=white:box=1:boxcolor=black@0.75:boxborderw=8"
            subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(out_png), "-vf", vf, str(thumb)], check=True)

            candidates.append({
                "id": i,
                "source_t": t,
                "file": str(out_png),
                "width": width,
                "height": height,
            })

        cols = 6
        rows = math.ceil(len(candidates) / cols)
        sheet_path = cand_dir / "candidates_sheet.jpg"
        subprocess.run(
            [
                "ffmpeg", "-y", "-loglevel", "error",
                "-pattern_type", "glob", "-i", str(tmp_dir / "t_*.png"),
                "-vf", f"tile={cols}x{rows}", "-q:v", "2", str(sheet_path),
            ],
            check=True,
        )

    (cand_dir / "candidates.json").write_text(json.dumps(candidates, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({
        "status": "ok",
        "count": len(candidates),
        "sheet": str(sheet_path),
        "candidates_json": str(cand_dir / "candidates.json"),
    }, ensure_ascii=False))
    return 0


def cmd_select(args: argparse.Namespace) -> int:
    work = args.work.expanduser().resolve()
    cand_dir = work / "cover_candidates"
    cand_list = json.loads((cand_dir / "candidates.json").read_text(encoding="utf-8"))
    by_id = {int(c["id"]): c for c in cand_list}

    pick_ids = [int(x.strip()) for x in args.picks.split(",") if x.strip()]
    if not pick_ids:
        raise ValueError("picks cannot be empty")
    reasons = [r.strip() for r in args.reasons.split("|")] if args.reasons else []

    out_dir = work / "cover_frames"
    out_dir.mkdir(parents=True, exist_ok=True)

    picks_meta = []
    overlays = []
    cur_t = 0.0
    for idx, cid in enumerate(pick_ids, start=1):
        if cid not in by_id:
            raise ValueError(f"Candidate id {cid} not found in candidates.json")
        c = by_id[cid]
        src_png = Path(c["file"])
        dst_png = out_dir / f"cover_{idx:02d}_t{c['source_t']:.1f}s.png"
        shutil.copy2(src_png, dst_png)
        reason = reasons[idx - 1] if idx - 1 < len(reasons) else ""
        picks_meta.append({
            "rank": idx,
            "candidate_id": cid,
            "source_t": c["source_t"],
            "file": str(dst_png),
            "reason": reason,
        })
        overlays.append({
            "file": str(dst_png),
            "track": args.track_name,
            "start": round(cur_t, 3),
            "end": round(cur_t + args.each_sec, 3),
            "x": 0.0,
            "y": 0.0,
            "scale": 1.0,
        })
        cur_t += args.each_sec

    (work / "cover_picks.json").write_text(json.dumps(picks_meta, ensure_ascii=False, indent=2), encoding="utf-8")

    spec_path = args.spec or (work / "spec_with_captions.json")
    if spec_path.is_file():
        spec = json.loads(spec_path.read_text(encoding="utf-8"))
        dur = float(spec.get("duration", cur_t))
        for ov in overlays:
            ov["end"] = min(dur, ov["end"])
        existing = [o for o in spec.get("overlays", []) if o.get("track") != args.track_name]
        spec["overlays"] = existing + overlays
        spec_path.write_text(json.dumps(spec, ensure_ascii=False, indent=2), encoding="utf-8")

    if args.revision:
        patch = {"revision": args.revision, "add": {"overlays": overlays}}
        (work / "patch_add_covers.json").write_text(json.dumps(patch, ensure_ascii=False, indent=2), encoding="utf-8")

    print(json.dumps({
        "status": "ok",
        "selected": len(picks_meta),
        "cover_picks": str(work / "cover_picks.json"),
        "track": args.track_name,
        "range_s": [0.0, round(cur_t, 3)],
    }, ensure_ascii=False))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_ext = sub.add_parser("extract", help="Extract candidate cover frames and build contact sheet")
    p_ext.add_argument("--src", required=True, type=Path)
    p_ext.add_argument("--work", required=True, type=Path)
    p_ext.add_argument("--spec", type=Path, default=None)
    p_ext.add_argument("--count", type=int, default=24)

    p_sel = sub.add_parser("select", help="Save selected cover frames and add Jianying overlay track")
    p_sel.add_argument("--work", required=True, type=Path)
    p_sel.add_argument("--picks", required=True, help="Comma-separated candidate IDs, e.g. 2,6,10,14,18,22")
    p_sel.add_argument("--reasons", default="", help="Pipe-separated reasons for each pick")
    p_sel.add_argument("--each-sec", type=float, default=2.0)
    p_sel.add_argument("--track-name", default="封面候选静帧")
    p_sel.add_argument("--spec", type=Path, default=None)
    p_sel.add_argument("--revision", default=None)

    args = ap.parse_args()
    return cmd_extract(args) if args.cmd == "extract" else cmd_select(args)


if __name__ == "__main__":
    raise SystemExit(main())
