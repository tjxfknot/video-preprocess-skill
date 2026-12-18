#!/usr/bin/env python3
"""生成剪映分轨草稿，检查当前保存版本，仅在新副本上续剪。"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import uuid

SEC = 1_000_000


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def save_json(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2), encoding="utf-8")


def saved_files(folder):
    """Select the current timeline. draft_info can be an obsolete initial export."""
    files = []
    project_file = folder / "Timelines/project.json"
    if project_file.is_file():
        project = read_json(project_file)
        timelines = [t["id"] for t in project["timelines"] if not t.get("is_marked_delete")]
        if len(timelines) != 1 or timelines[0] != project["main_timeline_id"]:
            raise ValueError("多时间线工程请在剪映内复制并续剪，不能仅修改单条时间线")
        tid = timelines[0]
        if not tid or Path(tid).name != tid or tid == "..":
            raise ValueError("时间线目录无效")
        files.append(project_file)
        timeline = folder / "Timelines" / tid
        selected = timeline / "draft_content.json"
        if not selected.exists():
            selected = timeline / "draft_info.json"
        files.append(selected)
    root = folder / "draft_content.json"
    if not root.exists():
        root = folder / "draft_info.json"
    files.append(root)
    for name in ("draft_meta_info.json", "timeline_layout.json"):
        if (folder / name).is_file():
            files.append(folder / name)
    return files


def snapshot(folder):
    files = saved_files(folder)
    digest = hashlib.sha256()
    documents = []
    for path in files:
        raw = path.read_bytes()
        digest.update(str(path.relative_to(folder)).encode())
        digest.update(hashlib.sha256(raw).digest())
        if path.name in {"draft_content.json", "draft_info.json"}:
            if not raw:
                raise ValueError("剪映还在保存，稍后重试")
            documents.append(raw)
    decoded = []
    for raw in documents:
        if not raw.lstrip().startswith((b"{", b"\xef\xbb\xbf{")):
            return digest.hexdigest(), None
        data = json.loads(raw)
        if not isinstance(data.get("tracks"), list) or not data.get("materials"):
            raise ValueError("找不到有效的时间线或素材表")
        decoded.append(data)
    if len(decoded) > 1 and decoded[0] != decoded[1]:
        raise ValueError("根目录和当前时间线内容不同，请在剪映内核对已保存版本")
    return digest.hexdigest(), decoded[0]


def index_materials(data):
    return {m["id"]: m for group in ("videos", "audios", "texts")
            for m in data["materials"].get(group, [])}


def clip_summary(seg, media):
    tr = seg["target_timerange"]
    row = {"id": seg["id"], "start": tr["start"] / SEC, "duration": tr["duration"] / SEC}
    if seg.get("source_timerange"):
        row["source_start"] = seg["source_timerange"]["start"] / SEC
    if media.get("path"):
        row["file"] = Path(media["path"]).name
    if media.get("content") and media["type"] in ("text", "subtitle"):
        row["text"] = json.loads(media["content"])["text"]
    if seg.get("clip"):
        row.update(seg["clip"]["transform"])
        row["scale"] = seg["clip"]["scale"]
    if "volume" in seg:
        row["volume"] = seg["volume"]
    return row


def inspect_project(folder):
    revision, data = snapshot(folder)
    result = {"project": str(folder), "revision": revision}
    if data is None or (folder / "Timelines").exists():
        result.update(mode="editor", notice="当前保存版本需在剪映内打开。用首页的复制功能保留人工修改，再在副本中读轨道、续剪。")
    else:
        media = index_materials(data)
        tracks = []
        for track in data["tracks"]:
            clips = [clip_summary(s, media.get(s["material_id"], {})) for s in track["segments"]]
            tracks.append({"track": track.get("name"), "type": track["type"], "clips": clips})
        result.update(mode="file", duration=data["duration"] / SEC, tracks=tracks)
    return result


@contextmanager
def staging_for(dest):
    if not dest.parent.is_dir():
        raise ValueError("请指定现有的剪映草稿库或测试目录")
    if dest.exists() or dest.is_symlink() or dest.name.startswith("."):
        raise ValueError(f"请使用全新的草稿名，不能覆盖或隐藏草稿：{dest.name}")
    with tempfile.TemporaryDirectory(prefix=".jy-build-", dir=dest.parent) as work:
        staging = Path(work)
        yield staging
        if dest.exists() or dest.is_symlink():
            raise FileExistsError(dest)
        staging.rename(dest)
        _unhide_and_chmod(dest)


def _unhide_and_chmod(dest: Path) -> None:
    """Clear macOS UF_HIDDEN inherited from dot-prefixed temp dirs and set 755."""
    try:
        os.chmod(dest, 0o755)
    except OSError:
        pass
    uf_hidden = getattr(stat, "UF_HIDDEN", 0)
    if not uf_hidden or not hasattr(os, "chflags"):
        return
    for item in [dest, *dest.rglob("*")]:
        try:
            st = os.stat(item, follow_symlinks=False)
            if st.st_flags & uf_hidden:
                os.chflags(item, st.st_flags & ~uf_hidden)
        except OSError:
            pass


def staging_file(path, dest, staging):
    return staging / path.relative_to(dest) if path.is_relative_to(dest) else path


def check_media(data, dest, staging):
    for m in index_materials(data).values():
        if not m.get("path"):
            continue
        path = Path(m["path"])
        if not path.is_absolute():
            raise ValueError(f"不支持相对路径或云素材：{path.name}，请在剪映中复制续剪")
        local = staging_file(path, dest, staging)
        if not local.is_file() or not local.stat().st_size:
            raise FileNotFoundError(f"缺少素材：{path}")


def check_circle_masks(data):
    """新版剪映可能优先使用 common_mask，同一圆形的两套数据必须一致。"""
    materials = data["materials"]
    common = {m["id"]: m for m in materials.get("common_mask", [])}
    for mask in materials.get("masks", []):
        if mask.get("resource_type") != "circle" or mask["id"] not in common:
            continue
        a, b = mask["config"], common[mask["id"]]["config"]
        for key in ("width", "height", "centerX", "centerY"):
            if not math.isclose(a[key], b[key], abs_tol=1e-6):
                raise ValueError(f"圆形蒙版 {key} 的两份数据不一致，请在剪映核对后再生成副本")


def write_project(data, staging, dest):
    from pyJianYingDraft.assets import get_asset_path

    check_circle_masks(data)
    check_media(data, dest, staging)
    stamp = time.time_ns() // 1000
    data.update(id=str(uuid.uuid4()).upper(), name=dest.name, create_time=stamp, update_time=stamp)
    meta = read_json(get_asset_path("DRAFT_META_TEMPLATE"))
    meta.update(draft_name=dest.name, draft_id=str(uuid.uuid4()).upper(),
                draft_fold_path=str(dest), draft_root_path=str(dest.parent),
                tm_duration=data["duration"], tm_draft_create=stamp, tm_draft_modified=stamp)
    first = next((t["segments"][0] for t in data["tracks"] if t["type"] == "video" and t["segments"]), None)
    if not first:
        raise ValueError("工程没有可用的视频片段")
    cover = staging / "draft_cover.jpg"
    source = staging_file(Path(index_materials(data)[first["material_id"]]["path"]), dest, staging)
    offset = (first.get("source_timerange") or {}).get("start", 0) / SEC
    subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-ss", str(offset),
                    "-i", source, "-frames:v", "1", "-vf", "scale=360:-2", str(cover)],
                   check=True, timeout=40)
    if cover.is_file():
        meta["draft_cover"] = cover.name
    save_json(staging / "draft_meta_info.json", meta)
    save_json(staging / "draft_content.json", data)
    shutil.copyfile(staging / "draft_content.json", staging / "draft_info.json")
    if snapshot(staging)[1] != data or read_json(staging / "draft_meta_info.json") != meta:
        raise ValueError("写入回读不一致，已取消发布")


def validate_revision(folder, revision):
    current, data = snapshot(folder)
    if current != revision:
        raise ValueError("源草稿已变化。重新 inspect 后按最新内容制定修改，旧指令已停止")
    return data


def replace_text(media, value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("字幕不能为空")
    rich = json.loads(media["content"])
    styles = rich.get("styles", [])
    if len(styles) != 1 or styles[0].get("range") != [0, len(rich["text"])]:
        raise ValueError("多样式字幕请在剪映内修改")
    rich["text"] = value
    styles[0]["range"] = [0, len(value)]
    media["content"] = json.dumps(rich, ensure_ascii=False)


def revise(data, changes):
    if not isinstance(changes, list) or not changes:
        raise ValueError("需要非空的 changes 数组")
    media = index_materials(data)
    clips = {}
    references = {}
    for track in data["tracks"]:
        for seg in track["segments"]:
            if seg["id"] in clips:
                raise ValueError("片段编号冲突，请转剪映处理")
            clips[seg["id"]] = (track, seg)
            mid = seg["material_id"]
            references[mid] = references.get(mid, 0) + 1
    touched = set()
    for patch in changes:
        if not isinstance(patch, dict) or not patch.keys() - {"id"}:
            raise ValueError("每条修改需包含片段 id 和要调整的字段")
        sid = patch.get("id")
        if sid not in clips or sid in touched:
            raise ValueError(f"片段不存在或重复指定：{sid}")
        touched.add(sid)
        track, seg = clips[sid]
        if track.get("attribute", 0) or seg.get("common_keyframes") or seg.get("keyframe_refs"):
            raise ValueError("锁定、隐藏或带关键帧的轨道请在剪映内修改")
        m = media[seg["material_id"]]
        if set(patch) - {"id", "start", "duration", "source_start", "text", "x", "y", "scale", "volume"}:
            raise ValueError("存在未支持的修改字段")
        for key in patch.keys() - {"text", "id"}:
            value = patch[key]
            if type(value) not in (float, int) or not math.isfinite(value):
                raise ValueError(f"{key} 需要有限数值")
        if "text" in patch:
            if track["type"] != "text" or references[seg["material_id"]] != 1:
                raise ValueError("只支持独立字幕修改")
            replace_text(m, patch["text"])
        if "volume" in patch:
            if track["type"] not in ("video", "audio") or not 0 <= patch["volume"] <= 10:
                raise ValueError("视频和音频可用的音量范围为 0 到 10")
            seg["volume"] = patch["volume"]
        for axis in ("x", "y"):
            if axis in patch:
                seg["clip"]["transform"][axis] = patch[axis]
        if "scale" in patch:
            if patch["scale"] <= 0:
                raise ValueError("缩放比例必须大于 0")
            seg["clip"]["scale"].update(x=patch["scale"], y=patch["scale"])
        if {"duration", "source_start", "start"} & patch.keys():
            change_range(seg, patch, m, data["duration"])
    for track in data["tracks"]:
        if not any(seg["id"] in touched for seg in track["segments"]):
            continue
        track["segments"].sort(key=lambda s: s["target_timerange"]["start"])
        end = 0
        for seg in track["segments"]:
            tr = seg["target_timerange"]
            if tr["start"] < end:
                raise ValueError("修改会让同轨片段重叠，请调整起止时间")
            end = tr["start"] + tr["duration"]


def change_range(seg, patch, m, duration):
    target = seg["target_timerange"]
    for key in ("start", "duration"):
        if key in patch:
            target[key] = round(patch[key] * SEC)
    if target["start"] < 0 or target["duration"] <= 0 or target["start"] + target["duration"] > duration:
        raise ValueError("时间范围超出当前工程")
    src = seg.get("source_timerange")
    if "source_start" in patch and not src:
        raise ValueError("此片段没有原片时间")
    if src and ("duration" in patch or "source_start" in patch):
        if seg.get("speed", 1) != 1 or seg.get("reverse"):
            raise ValueError("变速和倒放素材请在剪映内调时长")
        if "source_start" in patch:
            src["start"] = round(patch["source_start"] * SEC)
        src["duration"] = target["duration"]
        if src["start"] < 0 or src["start"] + src["duration"] > m["duration"]:
            raise ValueError("修改超出素材可用长度")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    build = commands.add_parser("build", help="按分镜和原片切点生成全新分轨草稿")
    build.add_argument("--spec", required=True, type=Path)
    build.add_argument("--work", required=True, type=Path)
    build.add_argument("--out", required=True, type=Path)
    inspect = commands.add_parser("inspect", help="只读当前保存版本及可用的片段信息")
    inspect.add_argument("project", type=Path)
    edit = commands.add_parser("revise", help="在新副本上按片段编号做局部修改")
    edit.add_argument("project", type=Path)
    edit.add_argument("--patch", required=True, type=Path)
    edit.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    if args.action == "inspect":
        return inspect_project(args.project.resolve(strict=True))
    dest = args.out.expanduser().absolute()
    dest = dest.parent.resolve(strict=True) / dest.name
    with staging_for(dest) as staging:
        if args.action == "build":
            from jianying_build import build_timeline
            data = build_timeline(read_json(args.spec), args.work, staging, dest)
            write_project(data, staging, dest)
        else:
            src = args.project.resolve(strict=True)
            if dest.is_relative_to(src):
                raise ValueError("新工程必须位于源工程之外")
            patch = read_json(args.patch)
            data = validate_revision(src, patch["revision"])
            if data is None or (src / "Timelines").exists():
                raise ValueError("请在剪映首页复制当前工程，在副本内继续，禁止套用旧导出")
            if set(patch) - {"revision", "changes", "add"} or not (patch.get("changes") or patch.get("add")):
                raise ValueError("修改单需提供 revision 和 changes 或 add")
            if "changes" in patch:
                revise(data, patch["changes"])
            copy_resources(data, src, staging, dest)
            if "add" in patch:
                from jianying_build import append_layers
                append_layers(data, patch["add"], args.patch.resolve().parent, staging, dest)
            write_project(data, staging, dest)
            validate_revision(src, patch["revision"])
    return {"project": str(dest), "duration": data["duration"] / SEC,
            "tracks": [{"name": t.get("name"), "clips": len(t["segments"])} for t in data["tracks"]],
            "revision": snapshot(dest)[0]}


def copy_resources(data, src, staging, dest):
    for item in index_materials(data).values():
        if not item.get("path"):
            continue
        path = Path(item["path"])
        if path.is_relative_to(src):
            relative = path.relative_to(src)
            if ".." in relative.parts or relative.parts[0] != "Resources" or not path.resolve().is_relative_to(src):
                raise ValueError("工程内部素材位置异常，请在剪映中复制续剪")
            output = staging / relative
            if not output.exists():
                output.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(path, output)
            item["path"] = str(dest / relative)


if __name__ == "__main__":
    try:
        print(json.dumps(main(), ensure_ascii=False, indent=2))
    except (ValueError, KeyError, IndexError, TypeError, OSError, ImportError, subprocess.SubprocessError) as exc:
        sys.exit(f"剪映草稿操作已停止：{exc}")
