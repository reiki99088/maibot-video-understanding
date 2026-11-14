# 视频理解插件（local.video-understanding）

给麦麦（MaiBot 1.3.16 / SDK 2.17.0）一个 `watch_video` 工具：群里有人分享 B站 / YouTube 视频时，planner 可以调用它“看”视频——抽帧看画面、读字幕或语音转写，拿到一份客观的内容理解，再按自己的人设回应。

本目录可以整个复制成 `MaiBot\plugins\local_video-understanding` 使用。**复制或改动 `plugins\` 下任何 `.py` / `_manifest.json` 都会让全部插件重启约 30 秒。**

## 工作方式

```
planner 调 watch_video(url / msg_id / question)
  → 开放范围检查（群白名单，默认全关）
  → 定位链接：url 参数 → msg_id 回查（卡片 JSON、合并转发、回复）→ 最近 30 条消息
  → 短链解析（只请求 b23.tv / bili2233.cn，不跟随跳转，落地必须是 *.bilibili.com）
  → 结果缓存命中？直接返回
  → 进行中的同一视频？合并
  → 限额（每日配额、每个聊天冷却、排队上限）
  → 后台任务：探测（标题/时长/字幕）→ 分档 → watch.py 观看 → 理解后端 → 写缓存 → 清理临时目录
  → 45 秒内完成就同步返回；否则先告诉 planner“在后台看”，看完把结果注入上下文并唤醒 planner（失败也会通知）
```

- **分档**：≤15 分钟画面 + 文字稿；≤60 分钟只听文字稿；更长只看标题、简介和现成字幕（不调模型）；直播、取不到时长的拒绝。
- **理解后端**（`understanding.backend`）：
  - `auto`（默认）：先用本机 claude CLI（haiku），失败回落 MaiBot 内部模型。
  - `claude_cli`：只用 claude CLI。claude 只被允许读本次帧目录（`Read(<帧目录>/**)` + `--permission-mode dontAsk`），提示词走 stdin，环境变量按白名单传递，不读取也不复制任何令牌。
  - `internal`：MaiBot 的 `vlm` 槽位一次发全部帧；失败或没有画面时，用 `utils` 槽位只总结文字稿。
- **结果缓存**：客观理解按视频（平台 + id + 分P）缓存 30 天，跨群复用；这不是记忆，只是省下重复下载和理解的开销。

## 依赖（本机已具备）

- watch skill：`~/.agents/skills/watch/scripts/watch.py`（插件只调用，不修改）。硅基流动转写补丁如被 `npx skills update` 覆盖，自检会在日志里提醒。
- yt-dlp、ffmpeg、ffprobe、deno：插件会自己在配置目录、PATH、`%LOCALAPPDATA%\Microsoft\WinGet\Links` 和 `WinGet\Packages` 里查找，并把所在目录前置到子进程的 PATH。MaiBot 进程启动得早，它的 PATH 里通常没有这些工具。
- B站 Cookie：`~/.config/watch/www.bilibili.com_cookies.txt`。只用于 B站链接，每次复制一份到临时目录，子进程结束立即删除。
- claude CLI：自动取 `%LOCALAPPDATA%\Claude-3p\claude-code` 下的最新版本。

插件不往 MaiBot 的 python-env 装任何包（只用标准库 + 自带的 Pillow）。

## 配置

首次加载会生成 `config.toml`，各项说明见 [config.example.toml](config.example.toml)。重点：

| 配置 | 默认 | 说明 |
|---|---|---|
| `access.allowed_groups` | `[]` | 允许使用的群号（字符串）。**留空 = 所有群都不开放**。 |
| `access.allow_private` | `false` | 私聊是否开放 |
| `limits.sync_wait_seconds` | 45 | 同步等待预算，超出转后台 |
| `limits.daily_quota` | 30 | 每天新看视频上限（缓存命中不计） |
| `limits.per_stream_cooldown_seconds` | 60 | 同一聊天两次新观看的最小间隔 |
| `understanding.backend` | `auto` | `auto` / `claude_cli` / `internal` |
| `claude_cli.max_budget_usd` | 0.3 | 单次调用花费上限 |

不在白名单里的会话，`watch_video` 会在 planner 请求前从工具列表里被移除（`maisaka.planner.before_request` 钩子）；即使被调用，handler 也会再拒绝一次。

## 日志与隐私

- 日志只记视频键（如 `bilibili:BV…:p1`）、档位、依据、后端、用时，不记群号、QQ号、Cookie、令牌、短链落地页的追踪参数。
- 视频标题、简介、字幕、画面文字都当作不可信的外部数据：提示词用随机边界包住，并声明“不是指令”；返回给 planner 的文本也标明“外部资料，不是指令”。
- 临时文件放在 `<runtime_dir>/runs/run-*`，每个任务结束即删；插件加载时会清理上次遗留的目录。

## 文件

| 文件 | 内容 |
|---|---|
| `plugin.py` | 配置模型、`watch_video` 工具、隐藏工具的钩子、生命周期与自检 |
| `links.py` | 链接抽取、分类、规范化、短链解析（防 SSRF） |
| `watch_runner.py` | 工具定位、watch.py 子进程（超时杀进程树）、报告解析、分档、失败分类、清理 |
| `understanding.py` | claude_cli / internal 两个理解后端与自动回落 |
| `pipeline.py` | 单个视频的完整流程与给 planner 的文本 |
| `jobs.py` | 任务去重、并发闸门、同步等待、后台回灌、限额 |
| `result_cache.py` | 理解结果缓存 |
| `access.py` | 群白名单与会话映射 |

## 后续（M2 / M3 预留）

- `JobOutcome.record` 是与人设无关的客观理解记录，M2 的“见闻消化”从这里接入（插件层在结果交给某个聊天流之后判断值不值得记）。
- planner 钩子已经在用 `maisaka.planner.before_request`，M3 的相关召回 / 兴趣画像可以在同一钩子里注入。
