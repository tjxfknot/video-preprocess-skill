"""从包装清单构建可编辑的剪映时间线。只把程序生成的音效写入临时草稿。"""

from __future__ import annotations

import json
import math
import subprocess
import uuid
from functools import lru_cache
from pathlib import Path

import pyJianYingDraft as jy

if __package__:
    from .composite_video import synthesize_sfx
else:
    from composite_video import synthesize_sfx


# 与 composite_video.synthesize_sfx 各分支的有效时长一致。
_SFX_SECONDS = {"boom": 0.22, "stamp": 0.22, "whoosh": 0.32, "chime": 0.45, "pop": 0.14, "tick": 0.14}


def _number(value, field: str) -> float:
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError(f"{field} 需要有限数值")
    return float(value)


def _integer(value, field: str) -> int:
    n = _number(value, field)
    if n < 0 or not n.is_integer():
        raise ValueError(f"{field} 需要非负整数")
    return int(n)


def _us(value, field: str) -> int:
    seconds = _number(value, field)
    if seconds < 0:
        raise ValueError(f"{field} 不能为负数")
    return round(seconds * jy.SEC)


def _path(work: Path, value, field: str) -> Path:
    if not isinstance(value, (str, Path)) or not str(value).strip():
        raise ValueError(f"{field} 需要本地文件路径")
    path = (work / Path(value).expanduser()).resolve()
    if not path.is_file() or not path.stat().st_size:
        raise FileNotFoundError(f"{field} 素材不存在或为空：{path}")
    return path


def _items(spec: dict, key: str) -> list[dict]:
    items = spec.get(key, [])
    if not isinstance(items, list) or not all(isinstance(i, dict) for i in items):
        raise ValueError(f"{key} 需要对象列表")
    return items


def _original(spec: dict, work: Path) -> tuple[Path, list]:
    # 来源与切点成对使用，防止套用其他原片的旧报告。
    info = spec
    if "source" not in spec and "cuts" not in spec:
        report = work / "base_probe_and_silences.json"
        if report.is_file():
            info = json.loads(report.read_text(encoding="utf-8"))
    if not isinstance(info, dict) or "source" not in info or "cuts" not in info:
        raise ValueError("请同时提供原片 source 和切点 cuts，或重新运行 prepare_base.py 生成含两项的报告")
    if not isinstance(info["cuts"], list) or not info["cuts"]:
        raise ValueError("cuts 需要至少一组原片起止秒数")
    return _path(work, info["source"], "source"), info["cuts"]


@lru_cache(maxsize=64)
def _display_size(path: str, mtime_ns: int) -> tuple[int, int]:
    """剪映按显示方向解释蒙版，手机竖拍的编码宽高可能仍是横屏。"""
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
         "stream=width,height:stream_tags=rotate:stream_side_data=rotation",
         "-of", "json", path], check=True, capture_output=True, text=True,
    )
    stream = json.loads(result.stdout)["streams"][0]
    w, h = stream["width"], stream["height"]
    rotation = next((item["rotation"] for item in stream.get("side_data_list", [])
                     if "rotation" in item), stream.get("tags", {}).get("rotate", 0))
    if round(float(rotation)) % 180 == 90:
        return h, w
    return w, h


def _circle(seg: jy.VideoSegment, options, field: str) -> None:
    if options is False or options is None:
        return
    if options is True:
        options = {}
    if not isinstance(options, dict):
        raise ValueError(f"{field} 需要布尔值或蒙版参数对象")
    if seg.material_instance.material_type == "video":
        path = seg.material_instance.path
        seg.material_size = _display_size(path, Path(path).stat().st_mtime_ns)
    width, height = seg.material_size
    size = _number(options.get("size", min(width / height, 1.0)), f"{field}.size")
    feather = _number(options.get("feather", 0), f"{field}.feather")
    if not 0 < size <= 1 or not 0 <= feather <= 100:
        raise ValueError(f"{field} 要求 0 < size ≤ 1 且 0 ≤ feather ≤ 100")
    seg.add_mask(
        jy.MaskType.圆形, size=size, feather=feather,
        center_x=_number(options.get("center_x", 0), f"{field}.center_x"),
        center_y=_number(options.get("center_y", 0), f"{field}.center_y"),
    )


def _add_tracks(script: jy.ScriptFile, kind, label: str, clips: list, *, split=False) -> None:
    """轨道按调用顺序排列。音效或画中画相交时保留两段各自的尾部。"""
    lanes = []
    for clip in sorted(clips, key=lambda c: c.target_timerange.start):
        for index, (track, end) in enumerate(lanes):
            if end <= clip.target_timerange.start:
                lanes[index] = (track, clip.end)
                break
        else:
            if lanes and not split:
                raise ValueError(f"{label} 在 {clip.target_timerange.start / jy.SEC:.6f} 秒处重叠")
            name = f"{len(script.tracks) + 1:02d}_{label}"
            track = script.append_track(jy.TrackSpec(kind, name))
            lanes.append((track, clip.end))
        script.add_segment(clip, track)


def _audio_tracks(script: jy.ScriptFile, spec: dict, work: Path, staging: Path, destination: Path) -> None:
    duration = script.duration
    sounds = {}
    effects = []
    for i, cue in enumerate(_items(spec, "sfx_cues")):
        start = _us(cue.get("t"), f"sfx_cues[{i}].t")
        name = cue.get("type", "pop")
        if start >= duration:
            raise ValueError(f"sfx_cues[{i}] 起点必须早于成片末尾")
        if not isinstance(name, str) or name not in _SFX_SECONDS:
            raise ValueError(f"sfx_cues[{i}].type 不支持 {name!r}，可选 {', '.join(_SFX_SECONDS)}")
        if name not in sounds:
            relative = Path("Resources") / f"sfx_{name}_{uuid.uuid4().hex[:8]}.wav"
            local = staging / relative
            local.parent.mkdir(parents=True, exist_ok=True)
            synthesize_sfx(local, _SFX_SECONDS[name], [{"type": name, "t": 0}])
            sound = jy.AudioMaterial(str(local))
            sound.path = str(destination / relative)
            sounds[name] = sound
        sound = sounds[name]
        length = min(sound.duration, duration - start)
        if length <= 0:
            raise ValueError(f"合成音效 {name} 无有效时长")
        effects.append(jy.AudioSegment(sound, jy.Timerange(start, length), volume=0.35))
    _add_tracks(script, jy.TrackType.audio, "卡点音效", effects, split=True)

    if spec.get("bgm") is not None:
        music = jy.AudioMaterial(str(_path(work, spec["bgm"], "bgm")))
        if music.duration < jy.SEC / script.fps:
            raise ValueError("背景音乐不足一帧，无法循环铺底")
        clips = [
            jy.AudioSegment(music, jy.Timerange(t, min(music.duration, duration - t)), volume=0.14)
            for t in range(0, duration, music.duration)
        ]
        _add_tracks(script, jy.TrackType.audio, "背景音乐", clips)


def build_timeline(spec: dict, work: Path, staging: Path, destination: Path) -> dict:
    """在内存组装时间线。调用方负责把 staging 发布到 destination 并写草稿元数据。"""
    if not isinstance(spec, dict):
        raise ValueError("spec 需要 JSON 对象")
    work, staging, destination = (Path(p).resolve() for p in (work, staging, destination))
    fps = _integer(spec.get("fps", 30), "fps")
    expected = _us(spec.get("duration"), "duration")
    if fps == 0 or expected == 0:
        raise ValueError("fps 和 duration 必须大于零")
    tolerance = math.ceil(jy.SEC / fps)
    frames = _integer(spec.get("total_frames", round(expected * fps / jy.SEC)), "total_frames")
    if frames == 0 or abs(round(frames * jy.SEC / fps) - expected) > tolerance:
        raise ValueError("total_frames、fps 与 duration 不一致")
    script = jy.ScriptFile(1080, 1920, fps, maintrack_adsorb=True)
    script.content["id"] = str(uuid.uuid4()).upper()

    material = _material_cache()
    path, cuts = _original(spec, work)
    original = material(path)
    if original.material_type != "video" or original.duration <= 0:
        raise ValueError("source 需要有有效时长的原始视频")
    main = []
    duration = 0
    for i, pair in enumerate(cuts):
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            raise ValueError(f"cuts[{i}] 需要 [开始秒数, 结束秒数]")
        start, end = (_us(t, f"cuts[{i}]") for t in pair)
        if end > original.duration + tolerance or start >= min(end, original.duration):
            raise ValueError(f"cuts[{i}] 区间无效，原片长 {original.duration / jy.SEC:g} 秒")
        length = min(end, original.duration) - start
        main.append(jy.VideoSegment(
            original, jy.Timerange(duration, length), source_timerange=jy.Timerange(start, length)
        ))
        duration += length
    if abs(duration - expected) > tolerance:
        raise ValueError(f"原片切点合计 {duration / jy.SEC:g} 秒，与 duration 相差超过一帧")
    _add_tracks(script, jy.TrackType.video, "原片口播", main)
    _add_layers(script, spec, work, staging, destination, frames, material)
    return json.loads(script.dumps())


def append_layers(data: dict, layers: dict, work: Path, staging: Path, destination: Path) -> None:
    """新图层单独组装，只追加轨道和素材，不重建旧轨道及其未知字段。"""
    allowed = {"overlays", "parts", "captions", "sfx_cues", "bgm"}
    if not isinstance(layers, dict) or set(layers) - allowed or not any(layers.values()):
        raise ValueError("add 只接收非空的包装、叠加、字幕、音效或音乐清单")
    canvas = data["canvas_config"]
    fps = _integer(data["fps"], "fps")
    script = jy.ScriptFile(canvas["width"], canvas["height"], fps, maintrack_adsorb=False)
    script.duration = data["duration"]
    frames = round(script.duration * fps / jy.SEC)
    _add_layers(script, layers, work, staging, destination, frames, _material_cache())
    additions = json.loads(script.dumps())
    for group, entries in additions["materials"].items():
        if entries:
            data["materials"].setdefault(group, []).extend(entries)
    for track in additions["tracks"]:
        index = len(data["tracks"])
        track["name"] = f"{index+1:02d}_续剪_{track['name'].split('_', 1)[-1]}"
        for seg in track["segments"]:
            seg["render_index"] = index
        data["tracks"].append(track)


def _material_cache():
    @lru_cache(maxsize=None)
    def material(path: Path) -> jy.VideoMaterial:
        return jy.VideoMaterial(str(path))
    return material


def _add_layers(script, spec, work, staging, destination, frames, material):
    fps = script.fps
    duration = script.duration
    tolerance = math.ceil(jy.SEC / fps)

    def interval(start: int, end: int, field: str) -> jy.Timerange:
        if end > duration + tolerance or start >= min(end, duration):
            raise ValueError(f"{field} 区间无效，成片长 {duration / jy.SEC:g} 秒")
        return jy.Timerange(start, min(end, duration) - start)

    def seconds(item: dict, field: str) -> jy.Timerange:
        return interval(_us(item.get("start"), f"{field}.start"),
                        _us(item.get("end"), f"{field}.end"), field)

    def visual(file, target, field, options):
        media = material(_path(work, file, f"{field}.file"))
        offset = _us(options.get("source_start", 0), f"{field}.source_start")
        if media.material_type == "photo" and offset:
            raise ValueError(f"{field} 静态图不能指定非零 source_start")
        available = media.duration - offset
        if available <= 0 or available + tolerance < target.duration:
            raise ValueError(f"{field} 素材 {media.material_name} 可用时长不足")
        scale = _number(options.get("scale", 1), f"{field}.scale")
        if scale <= 0:
            raise ValueError(f"{field}.scale 必须大于零")
        seg = jy.VideoSegment(
            media, target, volume=0.0,
            source_timerange=jy.Timerange(offset, min(available, target.duration)),
            clip_settings=jy.ClipSettings(
                scale_x=scale, scale_y=scale,
                transform_x=_number(options.get("x", 0), f"{field}.x"),
                transform_y=_number(options.get("y", 0), f"{field}.y"),
            ),
        )
        _circle(seg, options.get("circle"), f"{field}.circle")
        return seg

    parts = []
    for i, part in enumerate(_items(spec, "parts")):
        field = f"parts[{i}]"
        first = _integer(part.get("start_frame"), f"{field}.start_frame")
        last = _integer(part.get("end_frame"), f"{field}.end_frame")
        if last > frames:
            raise ValueError(f"{field}.end_frame 超过 total_frames")
        target = interval(round(first * jy.SEC / fps), round(last * jy.SEC / fps), field)
        file = part.get("file")
        if file is None:
            if not isinstance(part.get("name"), str) or not part["name"].strip():
                raise ValueError(f"{field} 需要 name 或 file")
            if not isinstance(part.get("alpha", False), bool):
                raise ValueError(f"{field}.alpha 需要布尔值")
            file = part["name"] + ("_alpha.mov" if part.get("alpha") else "_opaque.mp4")
        parts.append(visual(file, target, field, {}))
    _add_tracks(script, jy.TrackType.video, "包装动效", parts)

    layers = {}
    for i, item in enumerate(_items(spec, "overlays")):
        field = f"overlays[{i}]"
        label = item.get("track", "叠加素材")
        if not isinstance(label, str) or not label.strip():
            raise ValueError(f"{field}.track 需要非空的轨道名称")
        seg = visual(item.get("file"), seconds(item, field), field, item)
        layers.setdefault(label.strip(), []).append(seg)
    for label, clips in layers.items():
        _add_tracks(script, jy.TrackType.video, label, clips, split=True)

    captions = []
    for i, item in enumerate(_items(spec, "captions")):
        field = f"captions[{i}]"
        if not isinstance(item.get("text"), str) or not item["text"].strip():
            raise ValueError(f"{field}.text 需要非空字幕")
        captions.append(jy.TextSegment(
            item["text"], seconds(item, field),
            style=jy.TextStyle(size=7, bold=True, align=1, auto_wrapping=True),
            border=jy.TextBorder(width=35),
            clip_settings=jy.ClipSettings(transform_y=_number(item.get("y", -0.44), f"{field}.y")),
        ))
    _add_tracks(script, jy.TrackType.text, "可编辑字幕", captions)
    _audio_tracks(script, spec, work, staging, destination)
