# 视频理解插件（local.video-understanding）

给麦麦（MaiBot 1.3.16 / SDK 2.17.0）两种看视频的方式：

- **自主观看**：`watch_video` 工具。群里有人分享 B站 / YouTube 视频时，planner 自己决定要不要“看”——抽帧看画面、读字幕或语音转写，拿到一份客观的内容理解（简版），再按自己的人设回应。
- **指令观看**：`/watch` 指令。群友直接下指令，插件把视频的**详细解读**发到群里（默认合并转发），不经过 planner。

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

- **两个看视频引擎，按场景分工**：

  | 场景 | 引擎 | 理解模型（claude CLI） |
  |---|---|---|
  | `watch_video`（麦麦自主观看，简版） | watch | `claude_cli.model`（默认 sonnet） |
  | `/watch`，≤10 分钟 | watch（最多 50 帧） | `claude_cli.detail_model`（默认 opus） |
  | `/watch`，10～120 分钟 | **watch-long**（`watch_adaptive.py`，自适应抽帧 + 联系表） | opus：先看全部联系表，再按序号打开最多 30 张原图细看，通读全文字稿 |
  | watch-long 没跑成 | 自动回落 watch（日志和记录里有原因） | 同上 |

- **分档**（watch）：`limits.full_max_minutes`（默认 15）以内画面 + 文字稿；`transcript_max_minutes`（默认 60）以内只听文字稿；更长只看标题、简介和现成字幕（不调模型）；直播、取不到时长的拒绝。`/watch` 在 watch-long 的时长范围内不走这套分档。
- **抽帧密度**（`[frames]`，watch）：完整观看时，抽帧上限按时长算——时长（分钟）× 每分钟帧数，再夹在下限和上限之间（最多 50）。自主观看和 `/watch` 各一套：

  | 时长 | 自主观看（每分钟 3，8～20） | `/watch`（每分钟 5，12～50） |
  |---|---|---|
  | 30 秒 | 8 | 12 |
  | 3 分钟 | 9 | 15 |
  | 6 分钟 | 18 | 30 |
  | 10 分钟 | 20 | 50 |
  | 15 分钟 | 20 | 50（`/watch` 超过 10 分钟改走 watch-long） |

  这只是上限：watch.py 先按镜头切换挑、再去掉几乎重复的画面，画面不怎么动的视频实际会少得多。帧多了 claude CLI 要读更久，超时按帧数自动放宽（以 12 帧为基准，每多一张 +6 秒，封顶 `claude_cli.max_timeout_seconds`，默认 900 秒）；internal 后端一次最多附 24 张，帧更多时均匀抽稀。
- **watch-long**（`[watch_long]`）：按画面信息量抽帧、没有总帧数上限（51 分钟的讲解视频约 200 帧，其中大半是“局部变化 / 解说正指着画面”的保护帧），每次另出 5×5 的联系表。插件的用法刻意避开了 Sol 终验遗留的 4 个问题：每次用本次临时目录下的新 `--out`、用完即删；不用 `--reuse` / `--replace` / `--accept-source-gaps` / `--allow-drift` / `contact --overwrite`；最终检查没通过（退出码 3）、上游补丁漂移（2）、出错（1、5）都回落 watch；字幕预检的退出码 4 只当“没字幕”，帧照样用。另外核对 manifest 里每一帧都在 job 目录内、文件存在、数量和统计一致。没字幕时默认让 watch 做语音转写（`asr_fallback = "allow"`）。理解时 claude 只被允许读这次的 job 目录。internal 后端附不下几百帧，改附联系表。
- **理解后端**（`understanding.backend`）：
  - `auto`（默认）：先用本机 claude CLI，失败回落 MaiBot 内部模型。
  - `claude_cli`：只用 claude CLI。claude 只被允许读本次帧目录（`Read(<帧目录>/**)` + `--permission-mode dontAsk`），提示词走 stdin，环境变量按白名单传递，不读取也不复制任何令牌。
  - `internal`：MaiBot 的 `vlm` 槽位一次发全部帧（最多 `understanding.max_attached_frames` 张）；失败或没有画面时，用 `utils` 槽位只总结文字稿。
- **结果缓存**：客观理解按视频（平台 + id + 分P）缓存 30 天，跨群复用；这不是记忆，只是省下重复下载和理解的开销。

## /watch 指令

```
/watch 视频链接            直接看这个视频，发出详细解读
（回复一条带视频的消息）/watch   看被回复的那条（链接、B站小程序卡片、iOS 图文卡片都行）
/watch 链接 你的问题       解读里多一节【关于提问】
/watch 简 链接 / /watch 详 链接   这次写得更短 / 更细（不写就按 command.detail_level）
/watch                     看最近一条视频
/watch 帮助                用法
```

和自主观看的区别：

| | 自主观看（`watch_video`） | 指令观看（`/watch`） |
|---|---|---|
| 谁决定看 | planner | 群友 |
| 理解内容 | 简版，≤1200 字，给 planner 当资料 | 详细版，篇幅按视频的素材量压缩（见下），按【概述】【内容时间线】【画面细节】【关键信息】分节 |
| 谁来说 | 麦麦用自己的口吻回应 | 插件直接发出解读原文，消息被拦截，planner 不再回复 |
| 长视频 | 45 秒内同步，否则后台看完唤醒 planner | 先回一句“开始看了”，看完直接发 |
| 抽帧 | 每分钟 3 帧，8～20 | 每分钟 5 帧，12～40（看得更细） |
| 截图 | 无 | 从抽到的帧里均匀挑几张附上（`command.thumbnails`，默认 6） |

两条路径共用链接定位、群白名单、每日配额与冷却、排队、watch.py 和理解后端；缓存分开存（详细版键带 `#detail-<档位>`，详尽档沿用原来的 `#detail`），但 planner 的工具在简版缺失时也会用详细版（截短到 2800 字）。

**篇幅**（`command.detail_level` + `[detail_length]`）：详细解读写多长不是固定字数，而是按这个视频本身的素材量压缩——

- 素材量 = 文字稿字数（只算纳入提示词的部分）+ 不同画面数 × 50 + 简介（最多算 500 字）。画面数是 watch.py 按镜头切换挑出、去掉几乎重复之后的帧数。
- 目标字数 = 素材量 × 档位比例，夹在档位的上下限之间，且不超过素材量本身（素材少时不注水）。提示词里写明素材量、目标字数（上下浮动两成）和各节最多几条（时间线约占一半、每条约 100 字），并说明“素材重复、水分大时可以更短”。
- 长视频按时长兜底（时长未知时不生效）：
  - 字数下限：每分钟视频至少简要 40 / 标准 60 / 详尽 90 字，但不超过档位上限，也不超过素材量。
  - 时间线段数下限：每隔简要 4 / 标准 2.5 / 详尽 1.5 分钟至少一段。
  - 提示词要求时间线从开头讲到结尾附近、各段大致均匀分布，不能只写前半段。
  - 起因：一个 19:30 的口播视频在简要档下只算出 413 字、2 段时间线，模型把两段都写在前 4 分半；现在是 780 字、至少 5 段（约每 4 分钟一段）。
- 截断兜底是目标的 2 倍（至少多留 500 字），只防写得离谱（实测短目标会超出五六成，太紧会切掉最后一节）；internal 后端的 max_tokens 也按目标调低（不超过 `command.detail_max_tokens`）。

  | 视频 | 素材量 | 简要（5%，150～1200） | 标准（20%，300～4000，默认） | 详尽（40%，500～6000） |
  |---|---|---|---|---|
  | 1 分钟短视频（文字稿 200 字 + 10 个画面） | ~700 | 150 | 300 | 500 |
  | 10 分钟讲解（文字稿 2500 + 30 个画面） | ~4000 | 200 | 800 | 1600 |
  | 10 分钟无对白动画（40 个画面） | ~2000 | 150 | 400 | 800 |
  | 45 分钟访谈（文字稿 1 万字 + 20 个画面） | ~1.1 万 | 550 | 2200 | 4400 |
  | 60 分钟比赛解说（只听文字稿 1.5 万字） | ~1.5 万 | 750 | 3000 | 6000 |

  指令里开头单独一个“简 / 简要 / 短”“标准”“详 / 详细 / 详尽”可以临时换档（“简单说说”这种不算）。各档单独缓存，换档会重新写一份。

**输出形式**（`command.output`）：

- `forward`（默认）合并转发：群里只占一条，点开分节阅读；文字能复制；开头一节是标题、UP主、时长、链接和观看方式，接着是截图，再是各节正文（长的一节拆成几段）。本实例里贴吧搬运插件已经在用合并转发，NapCat 支持。
- `image` 图片卡片：用宿主的 `render.html2png`（Playwright + Chromium，`bot_config.toml` 的 `[plugin_runtime.render]` 默认开启）渲染成一张 720 宽（1.5 倍截图，1080 像素）的长图，截图内嵌、不访问外网。图文穿插的版式：
  - 封面：第一张截图虚化做底，前景是清晰的封面图、标题、UP主、时长和观看方式；没有截图时用平台色渐变。
  - 概述做成大号导语；内容时间线是竖向时间轴，其余截图按时间点配到“正在讲这一段”的条目下面（每段最多一张，配不上的进画面细节的图廊）。
  - 画面细节是要点列表 + 图廊；关键信息拆成带小标签的要点卡（`标签：内容`）；关于提问是问答框；引号里的原话用浅色荧光底线强调。
  排版最好看，但文字不能复制，内容很长时手机上要放大看（真实样例约 1080×5800）。渲染失败自动回落合并转发。离线预览：`tools/render_card.py <record_full.json>`。
- `text` 纯文本：最多 4 条、每条 ≤1500 字，超出截断。

合并转发失败（宿主明确返回失败）时回落纯文本；但如果是**超时**就不再回落，因为合并转发超时多半其实已经发出去了，再发一份会刷屏。

发出去之后，插件把解读（≤2800 字）用 `maisaka.context.append` 记进这个群的上下文，只记不唤醒（`command.remember_in_context`）。之后群友接着聊这个视频，麦麦知道内容。

不在白名单里的群发 `/watch`：插件不拦截、不回复，就像没装这个插件。

## 依赖（本机已具备）

- watch skill：`~/.agents/skills/watch/scripts/watch.py`（插件只调用，不修改）。本机打了两个补丁：硅基流动转写、B站字幕（已登录时先用 B站 AI 字幕 `ai-zh`，没有才转写）。被 `npx skills update` 覆盖时自检会在日志里提醒（`--help` 里的 siliconflow、`download.py` 里的 `caption-status`，以及 watch-long 钉住的三个文件的 SHA-256）。
- watch-long：`%LOCALAPPDATA%\hermes\scripts\watch_adaptive.py`，用 Hermes 自带的 Python 3.14 运行（`watch_long.python_exe`）。钉值直接从脚本里的 `UPSTREAM_PINS` 读，重打补丁后只需要更新脚本里的钉值。
- yt-dlp、ffmpeg、ffprobe、deno：插件会自己在配置目录、PATH、`%LOCALAPPDATA%\Microsoft\WinGet\Links` 和 `WinGet\Packages` 里查找，并把所在目录前置到子进程的 PATH。MaiBot 进程启动得早，它的 PATH 里通常没有这些工具。
- B站 Cookie：`~/.config/watch/www.bilibili.com_cookies.txt`。只用于 B站链接，每次复制一份到临时目录，子进程结束立即删除。
- claude CLI：自动取 `%LOCALAPPDATA%\Claude-3p\claude-code` 下的最新版本。

插件不往 MaiBot 的 python-env 装任何包（只用标准库 + 自带的 Pillow）。

## 配置

首次加载会生成 `config.toml`，各项说明见 [config.example.toml](config.example.toml)。配置版本 1.1.0 起用 `[frames]` 取代了原来的 `watch.max_frames`（固定 12）；1.2.0 加了 `command.detail_level` 和 `[detail_length]`；1.3.0 把 `limits.job_timeout_seconds` 默认从 900 改成 1500、加了 `limits.download_retries`（已安装的配置里填过的 900 升级时会保留，要手动改）；1.4.0 加了 `[watch_long]`、`claude_cli.detail_model` / `detail_max_budget_usd` / `max_timeout_seconds`，`claude_cli.model` 默认从 haiku 改成 sonnet、`max_budget_usd` 从 0.3 改成 1.0、`frames.detail_max` 从 40 改成 50（**已安装的配置里原来的值会保留，要手动改**）。宿主升级旧配置时会保留群白名单等已有设置，删掉已移除的项，新项取默认值。重点：

| 配置 | 默认 | 说明 |
|---|---|---|
| `access.allowed_groups` | `[]` | 允许使用的群号（字符串）。**留空 = 所有群都不开放**。 |
| `access.allow_private` | `false` | 私聊是否开放 |
| `limits.sync_wait_seconds` | 45 | 同步等待预算，超出转后台 |
| `limits.daily_quota` | 30 | 每天新看视频上限（缓存命中不计） |
| `limits.per_stream_cooldown_seconds` | 60 | 同一聊天两次新观看的最小间隔 |
| `limits.job_timeout_seconds` | 1500 | 单个视频处理总时限（含重试）。B站分到不稳定的下载节点时一次下载就要五六分钟 |
| `limits.download_retries` | 1 | 下载因网络不稳定（读超时、断连）失败时重试几次；重新请求常会换到别的节点。403、412、已删除等不重试，总时限只剩不到 120 秒也不重试 |
| `frames.brief_per_minute` / `brief_min` / `brief_max` | 3 / 8 / 20 | 自主观看的抽帧密度与上下限 |
| `frames.detail_per_minute` / `detail_min` / `detail_max` | 5 / 12 / 50 | `/watch` 的抽帧密度与上下限（watch） |
| `understanding.backend` | `auto` | `auto` / `claude_cli` / `internal` |
| `understanding.max_attached_frames` | 24 | internal 后端一次最多附几张图 |
| `claude_cli.model` / `detail_model` | `sonnet` / `opus` | 自主观看 / `/watch` 用的模型 |
| `claude_cli.max_budget_usd` / `detail_max_budget_usd` | 1.0 / 3.0 | 自主观看 / `/watch` 单次调用花费上限（美元） |
| `claude_cli.extra_seconds_per_frame` / `max_timeout_seconds` | 6 / 900 | 超过 12 帧时每多一张放宽的超时（秒）与封顶 |
| `watch_long.enabled` | `true` | `/watch` 的长视频是否走 watch-long |
| `watch_long.min_minutes` / `max_minutes` | 10 / 120 | 走 watch-long 的时长范围（分钟，不含下限） |
| `watch_long.profile` | `review` | 抽帧档案：`review` / `interview` / `tutorial` / `game` / `market` |
| `watch_long.asr_fallback` | `allow` | 没字幕时是否转写 |
| `watch_long.job_timeout_seconds` | 3600 | 走 watch-long 的视频总时限（下载 + 抽帧 + 理解） |
| `watch_long.zoom_frames` | 30 | 看完联系表后最多再打开几张原图 |
| `watch_long.claude_timeout_seconds` / `claude_max_budget_usd` | 1800 / 8.0 | 长视频理解的超时与花费上限 |
| `command.enabled` | `true` | 是否启用 `/watch` |
| `command.output` | `forward` | `forward` / `image` / `text` |
| `command.thumbnails` | 6 | 附带几张画面截图（0 = 不带） |
| `command.remember_in_context` | `true` | 发出后记进上下文（不唤醒） |
| `command.detail_level` | `standard` | 详细解读篇幅档位：`brief` / `standard` / `full` |
| `detail_length.<档位>_ratio` / `_min` / `_max` | 0.05 / 150 / 1200；0.2 / 300 / 4000；0.4 / 500 / 6000 | 各档的压缩比与字数上下限 |

不在白名单里的会话，`watch_video` 会在 planner 请求前从工具列表里被移除（`maisaka.planner.before_request` 钩子）；即使被调用，handler 也会再拒绝一次。

### 引用一条视频消息

宿主给 planner 的消息只带被引用消息的编号（`<message … quote="编号">`），不带内容；原消息一旦被上下文压缩掉，planner 就不知道引用的是个视频，会去调查看转发消息之类的工具然后说找不到。
同一个钩子在**开放的会话**里会补上这块：找出最近 6 条带引用的消息，按编号查被引用的消息（每次最多新查 3 条、并行、每条限时 0.8 秒；查过的记住，失败的 2 分钟后再试），里面有 B站 / YouTube 视频、且链接不在这次的上下文里时，在引用它的那条消息末尾追加一行：

> [视频理解插件提示] 这条消息引用的消息（msg_id=…）里有B站视频《…》（链接）。想知道视频内容，可以调用 watch_video 并把 msg_id 填 …。这行是插件补充的，不是群友说的话。

只改这一条消息，其它消息的缓存复用不受影响；这次的工具列表里没有 `watch_video` 时不补。超过 12 位、被宿主显示成哈希别名的编号查不了，跳过。`watch_video` 的说明里也写了“引用的消息把 quote 里的编号填进 msg_id”。

## 日志与隐私

- 日志只记视频键（如 `bilibili:BV…:p1`）、档位、依据、后端、用时，不记群号、QQ号、Cookie、令牌、短链落地页的追踪参数。
- 视频标题、简介、字幕、画面文字都当作不可信的外部数据：提示词用随机边界包住，并声明“不是指令”；返回给 planner 的文本也标明“外部资料，不是指令”。
- 临时文件放在 `<runtime_dir>/runs/run-*`，每个任务结束即删；插件加载时会清理上次遗留的目录。

## 文件

| 文件 | 内容 |
|---|---|
| `plugin.py` | 配置模型、`watch_video` 工具、`/watch` 指令与发送、planner 钩子（隐藏工具、引用提示）、生命周期与自检 |
| `detail.py` | `/watch` 的指令解析、详细解读分节、合并转发节点、HTML 卡片、纯文本分条 |
| `links.py` | 链接抽取、分类、规范化、短链解析（防 SSRF） |
| `watch_runner.py` | 工具定位、watch.py 子进程（超时杀进程树）、报告解析、分档、失败分类、清理 |
| `adaptive_runner.py` | watch-long（`watch_adaptive.py`）的 `run` / `contact` 子进程、manifest 核对与转换、补丁钉值自检 |
| `understanding.py` | claude_cli / internal 两个理解后端与自动回落 |
| `pipeline.py` | 单个视频的完整流程（简版 / 详细版）、缩略图、给 planner 的文本 |
| `jobs.py` | 任务去重、并发闸门、同步等待、后台回灌、限额 |
| `result_cache.py` | 理解结果缓存 |
| `access.py` | 群白名单与会话映射 |
| `length_plan.py` | 详细解读的篇幅：素材量、目标字数、各节条数 |
| `quote_hint.py` | 引用提示：找出带引用的消息、生成提示、追加到消息末尾 |

## 后续（M2 / M3 预留）

- `JobOutcome.record` 是与人设无关的客观理解记录，M2 的“见闻消化”从这里接入（插件层在结果交给某个聊天流之后判断值不值得记）。
- planner 钩子已经在用 `maisaka.planner.before_request`，M3 的相关召回 / 兴趣画像可以在同一钩子里注入。
