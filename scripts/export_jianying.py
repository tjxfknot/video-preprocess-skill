#!/usr/bin/env python3
"""Build or revise a Jianying draft with independent editable subtitle and cover tracks."""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

BUNDLED_JIANYING_PY = Path(__file__).resolve().parent / "_jianying" / "jianying.py"


def pick_jianying_script() -> Path:
    env_script = os.environ.get("JIANYING_SCRIPT")
    if env_script and Path(env_script).is_file():
        return Path(env_script)
    if BUNDLED_JIANYING_PY.is_file():
        return BUNDLED_JIANYING_PY
    raise FileNotFoundError(f"Cannot find jianying.py at {BUNDLED_JIANYING_PY}")


def pick_python() -> str:
    candidates: list[str] = []
    if os.environ.get("VIDEO_PREP_PYTHON"):
        candidates.append(os.environ["VIDEO_PREP_PYTHON"])
    candidates.append(sys.executable)

    repo_root = Path(__file__).resolve().parent.parent
    for base in (Path.cwd(), repo_root):
        for rel in (".venv/bin/python", ".venv/Scripts/python.exe"):
            p = base / rel
            if p.is_file():
                candidates.append(str(p))

    for name in ("python3", "python"):
        found = shutil.which(name)
        if found:
            candidates.append(found)

    for py in candidates:
        try:
            subprocess.run([py, "-c", "import pyJianYingDraft"], check=True, capture_output=True)
            return py
        except Exception:
            continue
    raise RuntimeError("未找到 pyJianYingDraft，请先运行：pip install pyJianYingDraft")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--work", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path, help="New Jianying draft output folder (must not exist)")
    ap.add_argument("--spec", type=Path, default=None)
    ap.add_argument("--from-draft", type=Path, default=None, help="Optional existing plaintext draft for revise mode")
    ap.add_argument("--patch", type=Path, default=None)
    ap.add_argument("--copy-srt", action="store_true", help="Copy reviewed .srt alongside draft folder")
    args = ap.parse_args()

    work = args.work.expanduser().resolve()
    out = args.out.expanduser().absolute()
    jy_py = pick_jianying_script()
    py = pick_python()

    if args.from_draft:
        patch = (args.patch or (work / "patch_add_captions.json")).expanduser().resolve()
        cmd = [py, str(jy_py), "revise", str(args.from_draft.expanduser().resolve()), "--patch", str(patch), "--out", str(out)]
    else:
        spec = (args.spec or (work / "spec_with_captions.json")).expanduser().resolve()
        cmd = [py, str(jy_py), "build", "--spec", str(spec), "--work", str(work), "--out", str(out)]

    subprocess.run(cmd, check=True)
    subprocess.run([py, str(jy_py), "inspect", str(out)], check=True)

    srt_src = work / "subtitles_reviewed.srt"
    if args.copy_srt and srt_src.is_file():
        shutil.copy2(srt_src, out.parent / f"{out.name}.srt")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
