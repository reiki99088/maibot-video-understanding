# watch 技能包：让 Agent 看懂视频

一套可以直接装给 Agent 使用、也可以被程序当命令行工具接入的看视频技能：给一个 B站 / YouTube（以及 yt-dlp 支持的其他站点）链接或本地视频，产出**带时间点的画面帧 + 文字稿**，由 Agent 自己的模型来看、来写。

| 技能 | 作用 | 什么时候用 |
|---|---|---|
| [`skills/video-understanding`](skills/video-understanding/SKILL.md) | 路由 + 流程 + 踩坑清单 | 收到视频链接时先读它，它决定用下面哪个 |
| [`skills/watch`](skills/watch/SKILL.md) | 底层引擎：yt-dlp 下载、ffmpeg 抽帧、字幕 / 语音转写（上游 claude-video v0.3.2 + 两个本地补丁） | 10 分钟以内，或只看某一段（`--start/--end`） |
| [`skills/watch-long`](skills/watch-long/SKILL.md) | 长视频加强：按画面信息量自适应抽帧（无总帧数上限）、联系表、按区间细看 | 10 分钟以上、要“看完整” |

本地补丁：
- **硅基流动转写**：没字幕的视频用硅基流动 SenseVoice 转写（中文强、国内可达）。
- **B站字幕**：登录后优先用 B站 AI 字幕 `ai-zh`，不再一律走转写；不会误取弹幕。

## 安装

需要 Python 3.10+、ffmpeg / ffprobe、yt-dlp，YouTube 还需要 deno。

```bash
python install.py                          # 复制 3 个技能到 ~/.agents/skills，缺配置时生成 ~/.config/watch/.env
python install.py --target ~/.claude/skills   # 或者装到别的技能目录（可重复 --target）
python install.py --check --selftest       # 核对依赖、补丁、钉值，并跑补丁单测和 watch-long 自测（约 3 分钟）
```

然后编辑 `~/.config/watch/.env`（模板见 [config/watch.env.example](config/watch.env.example)）：

- `SILICONFLOW_API_KEY`：没字幕时转写用。也可以换成 groq / openai / 本地 whisperx。
- `WATCH_COOKIES_FILE`：B站 Cookie 文件（Netscape 格式），有它才拿得到 B站 AI 字幕。
- `WATCH_ENGINE=local`：保持 local。设了 `GEMINI_API_KEY` 又用 auto 时，watch 会把视频上传给 Google。

`install.py` 只复制文件和生成空模板，不写任何 key 或 Cookie。

## 给 Agent 用

装好后 Agent 会看到三个技能。收到视频链接时读 `video-understanding`，按它的分流：

- 短视频：`python <skills>/watch/scripts/watch.py "<url>" --engine local --detail efficient --out-dir <临时目录>`，读报告里列出的帧和文字稿。
- 长视频：按 `watch-long` 的步骤 `run` → `contact` → 看联系表 → `drill` 细看 → 通读文字稿后一次写完。

## 给程序接入

把两个脚本当子进程调用，解析报告 / JSON，再把帧和文字稿交给自己的模型。完整契约（参数、报告格式、manifest 字段、退出码、安全规则、提示词写法）见 **[docs/integration.md](docs/integration.md)**。

参考实现：本仓库 `main` 分支的 MaiBot 插件（QQ 群里的 `watch_video` 工具和 `/watch` 指令），`plugin/watch_runner.py`、`plugin/adaptive_runner.py`、`plugin/pipeline.py`。

## 使用 watch-long 必须遵守

watch-long 经过四轮独立复核，结论是“有限试用”，还剩 4 个问题。按下面的规则用就都碰不到（详见 [docs/provenance.md](docs/provenance.md)）：

- 每次用**新的** `--out` 目录，用完删掉；
- 不用 `--reuse`、`--reuse-from`、`--replace`、`--accept-source-gaps`、`--allow-drift`，也不用 `contact --overwrite`；
- 退出码 1、2、3、5 回落到 watch；退出码 4 只表示没字幕，帧照样能用；
- 使用前核对 manifest 里的帧都在目录内、文件存在、数量和 `stats.frames` 一致；
- 同一时间只跑一个。

## 目录

```
skills/watch/                上游 watch（已打补丁），LICENSE 为上游 MIT
skills/watch-long/           watch_adaptive.py、SKILL.md、references/note-standard.md
skills/video-understanding/  路由与流程、references/long-video-adaptive-sampling.md（设计说明）
patches/                     两个补丁、补丁前原件、补丁单测；升级上游后重新打补丁的步骤
config/watch.env.example     ~/.config/watch/.env 模板
install.py                   安装与检查
docs/integration.md          程序接入契约
docs/provenance.md           版本、补丁、钉值、复核记录
```

## 升级上游 watch

升级会覆盖补丁。按 [patches/README.md](patches/README.md) 重新打补丁、跑单测，再更新 `watch_adaptive.py` 里的 `UPSTREAM_PINS`。钉值对不上时 watch-long 会拒绝运行（退出码 2），`install.py --check` 也会报出来。

## 许可

- `skills/watch/`：MIT，© 2026 Bradley Bonanno（[bradautomates/claude-video](https://github.com/bradautomates/claude-video)），本地补丁同样按 MIT 提供。
- 其余部分：MIT，见 [LICENSE](LICENSE)。
