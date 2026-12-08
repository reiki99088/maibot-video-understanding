# watch 的本地补丁（上游 bradautomates/claude-video v0.3.2）

`skills/watch/` 里放的已经是**打好补丁**的文件，正常安装用不到本目录。只有在升级上游 watch、需要重新打补丁时才用。

| 文件 | 内容 |
|---|---|
| `orig/` | 打补丁前的上游原件（`download.py` 的 git blob 为 `fc8d0ff`） |
| `siliconflow.diff` | 硅基流动（SiliconFlow SenseVoice）转写后端：改 `SKILL.md`、`config.py`、`setup.py`、`watch.py`、`whisper.py` |
| `bilibili-subs.diff` | B站字幕补丁 v3：只改 `scripts/download.py`（与上一个不重叠），`index fc8d0ff..9226a57` |
| `test_bilibili_subs.py` | B站字幕补丁的单测：mock yt-dlp 的 fixture + 本机真 yt-dlp 离线 `--load-info-json` 回归（31 项；没装 yt-dlp 时跳过 4 项真 yt-dlp 回归） |

## 升级上游后重新打补丁

在 Git Bash（或任何 POSIX shell）里，`B` 是本包根目录，`S` 是安装好的 watch 技能目录：

```bash
B=<bundle>; S=<skills>/watch
cd "$S"
git hash-object scripts/download.py      # 应为 fc8d0ff…（上游原件）；不是就先看上游改了什么
git apply -p1 --include=SKILL.md "$B/patches/siliconflow.diff"
git apply -p1 --directory=scripts --exclude=scripts/SKILL.md "$B/patches/siliconflow.diff"
git apply -p1 --directory=scripts --check "$B/patches/bilibili-subs.diff" \
  && git apply -p1 --directory=scripts "$B/patches/bilibili-subs.diff"
WATCH_SCRIPTS="$S/scripts" python "$B/patches/test_bilibili_subs.py" -v   # 应全部 OK
```

- 已打过时 `git apply -R --check --directory=scripts bilibili-subs.diff` 返回 0，且 `download.py` 的 hash-object 为 `9226a57…`。
- 正向和反向 check 都失败 = 上游改了 `download.py`：不要硬贴，参照 diff 手动移植后再跑单测；`watch.py --help` 没变不能算通过。

## 升级门禁（钉值）

`skills/watch-long/scripts/watch_adaptive.py` 的 `UPSTREAM_PINS` 钉住打完补丁后三个文件原始字节的 SHA-256：

```
watch.py    2035d89cc916272174bbc129cfc84a0465f7c3ed027190e69aada905fa207835
download.py afaff16dbb4cd0f2de175ea6586e75a1da412b92f9aa08031ca9c1741668ece2
runtime.py  0993c9f0a8b668a71411fd6d5058d2fef91e8d1c93a26797d85cf024a50301fe
```

不一致时 `run` / `captions` 默认拒绝（退出码 2，提示重打补丁，**不是** Cookie 问题）。重打补丁并通过单测后，把新哈希写回 `UPSTREAM_PINS`。

注意钉值是按**原始字节**算的：本仓库用 `.gitattributes` 关掉了行尾转换（这些文件是 CRLF），不要用会改行尾的方式复制它们。`install.py --check` 会核对钉值。

## bilibili-subs.diff 做了什么

依据 yt-dlp 2026.10.26 源码与离线实测：

- **根因**：上游 `download.py` 首次探测带 `--no-write-subs`，B站提取器懒加载字幕，info.json 的 `subtitles` 为空，于是总是走语音转写。
- **继承 `--all-subs` 的防护**：B站没有 `automatic_captions`，所以 B站一律用 `--no-write-subs --write-auto-subs --sub-langs -all`，三处都用：
  1. 首次探测：除已知 YouTube 主机外一律 `-J --simulate`（模拟模式不写任何字幕 / 弹幕 / info 文件，info JSON 取自 stdout）。YouTube 首探保持上游原样。
  2. 二次定向探测：`--list-subs` + 上述开关（不写文件）。
  3. 媒体下载：加载剥除字幕字段的 `video.media.info.json`，再加上述开关。
- **选轨**：排除 `danmaku`、xml、`live_chat`。原语言已知时原语人工 → 原语 AI 优先；未知时人工 `zh-*` → `ai-zh` → 其他人工 → 其他 AI。显式 `--sub-lang` 为精确匹配。
- `ai-*` 轨道保留物理来源 `subtitles`，报告标签为 `kind=automatic`、`provenance="bilibili AI ai-zh"`。
- **字幕状态可见**：`fetch_captions` 在 stderr 打一行机器可读的
  `[watch] caption-status: {"state": selected|no_tracks|login_required|error, "need_login_subtitle": bool, "tracks": [...], "warnings": [...]}`。
  B站 API 报 `need_login_subtitle` 且无轨时额外写入 errors（报告的 "Unavailable evidence" 可见）。
- **代价**：B站每次多一次元数据请求（约 4 秒）。AI 字幕需要登录 Cookie。补丁本身不阻止上游回退语音转写；“不走云转写”由 `watch-long` 的 `--asr-fallback deny`（默认）负责。
