# video-preprocess-skill（视频预处理 Agent Skill · v1.0）

> 把口播视频的「粗剪去气口删 NG + AI 审校与词级无缝对齐字幕 + 6 张封面候选静帧」前移到**进剪映之前**一次做完，直接生成带独立可编辑字幕轨和封面候选轨的剪映草稿（及标准 `.srt`），消灭"导出看错字再回剪映返工"的循环。

## 核心能力

1. **自动粗剪去气口删 NG**：本地 `ffmpeg` 静音检测 + 保留长原片引用（随时可拉回），自动过滤重说废段并把词级时间戳映射到粗剪新时间轴。
2. **AI 审校 + 词级无缝对齐字幕**：AI 只管核对错别字、专有名词、敏感词与断句；时间轴 100% 由程序从词级时间戳反算，句间 `<= 1.0s` 短空隙自动拉长上一句结尾无缝填平。
3. **视觉精选 6 张封面候选静帧**：自动在口播稳定气口抽 24 帧拼接触表，AI 筛除闭眼、张大嘴、挡脸和模糊帧后挑出 6 张高清静帧，放进剪映独立轨道 `封面候选静帧`（片头 `0–12s` 一字排开，不拉长总时长，选完一键删除或隐藏），并输出 `cover_picks.json` 预留给未来自动封面制作。
4. **单包自包含，Mac / Windows 通用**：内置剪映草稿构建模块，无需额外安装其他 Skill。

## 目录结构

```text
video-preprocess-skill/
├── SKILL.md                   # Agent 技能指令（工作流、铁律与触发词）
├── README.md                  # 本说明文档
├── LICENSE                    # MIT License
└── scripts/
    ├── transcribe_audio.py    # 音频提取 + Whisper 词级转写
    ├── plan_rough_cut.py      # 静音气口粗剪 + 词级时间戳映射
    ├── align_subtitles.py     # 审校文本词级对齐 + 短空隙无缝拉齐 + SRT
    ├── pick_cover_frames.py   # 24 帧接触表抽取 + 精选 6 张封面静帧入轨
    ├── export_jianying.py     # 生成/追加多轨剪映草稿并结构验收
    └── _jianying/             # 自包含剪映草稿底层模块
```

## 3 步快速安装

1. **安装系统依赖 FFmpeg**：
   - macOS：`brew install ffmpeg`
   - Windows：`winget install Gyan.FFmpeg`
2. **安装 Python 依赖**（建议 Python 3.10+）：
   ```bash
   pip install openai-whisper pyJianYingDraft
   ```
3. **放入你的 AI Agent 技能目录**：
   将本仓库文件夹放到以下任意位置即可被自动发现：
   - 通用共享目录：`~/.agents/shared-skills/视频预处理`
   - Codex：`~/.codex/skills/视频预处理`
   - Claude Code：`~/.claude/skills/视频预处理`

## 常用口令示例

- **整套预处理进剪映**：
  > 「帮我做视频预处理，原片是 `xxx.mp4`，粗剪去气口删 NG、加审校字幕，再挑 6 张封面静帧放进剪映草稿。」
- **已有成片单独做审校字幕**：
  > 「这条成片 `xxx.mp4` 帮我单独做审校字幕，出一个 `.srt`。」

## 注意事项

- 新版剪映（Mac 11.8+ 等）在客户端打开并保存草稿后，最新的 `draft_content.json` 会变成加密格式；本工具只负责**新建草稿**或在**未加密明文草稿副本**上追加轨道，绝不覆盖已有草稿。

## 致谢与协议

- 感谢 [FFmpeg](https://ffmpeg.org/)、[OpenAI Whisper](https://github.com/openai/whisper) 与 [pyJianYingDraft](https://github.com/GuanYixuan/pyJianYingDraft) 提供的开源基础能力。
- 本项目基于 [MIT License](LICENSE) 开源，作者：**停机修复 (tjxf)**。
