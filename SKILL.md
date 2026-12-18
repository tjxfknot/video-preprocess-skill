---
name: 视频预处理
description: 口播视频预处理流水线（v1.0）：原片转写、粗剪去气口删NG、AI审校字幕（错字/数据/敏感词）、词级时间戳精准对齐与短空隙无缝拉齐、挑选6张封面候选静帧放独立剪辑轨、生成带独立可编辑字幕轨的剪映草稿与标准 .srt。当用户说"视频预处理"、"粗剪加字幕"、"口播粗剪"、"去气口删NG"、"粗剪进剪映"、"生成审校字幕轨"、"单独做审校字幕"、"出个SRT"、"挑封面静帧"、"封面候选帧"、"选封面帧放轨道"时触发。
---

# 视频预处理

把实拍原片在**进剪映精修之前**处理干净：自动去气口与 NG 废片、AI 审校并听音核准字幕、程序化词级对齐与无缝衔接、视觉精选 6 张封面候选静帧，直出带独立可编辑字幕轨与封面候选轨的剪映草稿（及标准 `.srt`），消灭"导出看片再回剪映改错字"的返工循环。

## 模块化架构（围绕统一 `--work` 目录协作）

所有脚本只通过 `--work <工作目录>` 里的标准 JSON/SRT 交换数据，后续新增功能（如入库 DIT 体检、语音场记解析、降噪调色、安全框预审）只需往 `scripts/` 追加新脚本，不影响现有流水线：

```text
原片.mp4
  ├─► 1. transcribe_audio.py  ──► work/audio_16k.wav + whisper_words.json + media_probe.json
  ├─► 2. plan_rough_cut.py    ──► work/rough_cut_spec.json + mapped_words.json + cut_manifest.md
  ├─► 3. [AI 审校与断句]       ──► work/reviewed_lines.txt（纯文本，每行一句）+ subtitle_audit.md
  ├─► 4. align_subtitles.py   ──► work/captions_aligned.json + subtitles_reviewed.srt + spec_with_captions.json
  ├─► 5. pick_cover_frames.py ──► work/cover_candidates/ + [AI视觉精选6帧] ──► work/cover_picks.json + 封面轨
  └─► 6. export_jianying.py   ──► 全新剪映草稿（主视频轨 + 独立字幕轨 + 封面候选静帧轨）+ 同级 .srt
```

## 两种运行模式

### 模式 A：口播粗剪 + 审校字幕 + 封面候选帧进剪映（默认）
```bash
WORK=./work_dir
python3 scripts/transcribe_audio.py --src 原片.mp4 --work "$WORK"
python3 scripts/plan_rough_cut.py --src 原片.mp4 --work "$WORK" --preview-audio
# （AI 阅读 mapped_transcript.txt，对难词切 rough_cut_audio_preview.mp3 听音核准，输出每行一句 reviewed_lines.txt 与 subtitle_audit.md）
python3 scripts/align_subtitles.py --work "$WORK" --lines "$WORK/reviewed_lines.txt"
python3 scripts/pick_cover_frames.py extract --src 原片.mp4 --work "$WORK" --count 24
# （AI 查看 candidates_sheet.jpg 并复核高清单帧，选 6 张无闭眼/无遮挡/表情自然的帧）
python3 scripts/pick_cover_frames.py select --work "$WORK" --picks "2,6,10,14,18,22"
python3 scripts/export_jianying.py --work "$WORK" --out "./草稿库/成片_粗剪带字幕与封面帧_v1" --copy-srt
```

### 模式 B：已有成片单独做审校字幕（不粗剪）
```bash
WORK=./work_sub_only
python3 scripts/transcribe_audio.py --src 成片.mp4 --work "$WORK"
python3 scripts/plan_rough_cut.py --src 成片.mp4 --work "$WORK" --no-cut
# （AI 审校断句输出 reviewed_lines.txt）
python3 scripts/align_subtitles.py --work "$WORK" --lines "$WORK/reviewed_lines.txt"
# 若只需 SRT，至此已生成 work/subtitles_reviewed.srt；如需进剪映再跑 export_jianying.py
```

## 六条必守铁律

1. **严禁盲信 ASR**：遇到专业名词、院校/人名、数字或同音怪词，必须用 `ffmpeg` 从 `rough_cut_audio_preview.mp3` 切出片段听音核准；听不清的标「待核」，绝不脑补。
2. **严禁 AI 手填字幕时间戳**：AI 只负责输出每行一句的纯文本 `reviewed_lines.txt`（单条建议 8–16 字），时间轴必须 100% 由 `align_subtitles.py` 从词级时间戳反算绑定。
3. **短空隙无缝拉齐**：句间空隙 `<= 1.0s` 默认拉长上一句结尾无缝填满；真正 `> 1.0s` 的长无声停顿保留空白。
4. **核心数据与敏感词只标黄不擅改**：在 `subtitle_audit.md` 里列出数字待核项与平台敏感词提醒，字幕正文严格忠实于口播原话。
5. **绝不覆盖已有剪映草稿**：`export_jianying.py` 强制要求全新草稿名；已被新版剪映保存加密的草稿（`mode: "editor"`）禁止强行回写 JSON。
6. **封面选帧硬标准**：必须亲眼看 `candidates_sheet.jpg` 并复核高清单帧，剔除闭眼/半闭眼、张大嘴/歪嘴、手挡脸/遮挡、运动模糊；优先眼神直视镜头、表情自然、姿态舒展且上方/侧方留白适合排封面大字的帧。精选结果落盘在 `work/cover_picks.json`（预留给未来自动封面制作），默认放在剪映独立轨 `封面候选静帧` 片头 `0s` 起（每张 `2s`，不拉长总时长，选完一键删/隐藏）。
