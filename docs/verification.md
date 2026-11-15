# 验证记录：M0 实验 + M1 理解主链路 + /watch 指令

日期：2026-11-14。环境：MaiBot 1.3.16，python-env 为 Python 3.12.10，maibot_sdk 2.17.0，Windows 11。

本文分两部分：**已验证**（有命令、有结果）和**待人工验收**（需要装进运行中的实例或在群里实测）。插件尚未拷进 `plugins\`。

---

## 一、已验证

### 1. 单元测试（离线，不发消息）

```bash
cd C:\CodeSpace\maibot-video-understanding
"C:\Users\<user>\AppData\Roaming\MaiBotOneKeyDesktop\<instance>\python-env\python.exe" -B -m unittest discover -s tests
```

结果：**200 个测试全部通过**，用时约 25 秒（2026-11-15，加入下载网络失败重试后）。MaiBot 1.4.5 起改为 PyPI 安装，宿主源码在 `modules\MaiBot\.onekey\environments\<id>\Lib\site-packages\src`；测试会自动找这两种位置，导入时把 `MAIBOT_INSTANCE_DIR` 指到临时目录（安装版宿主要求指定实例目录，这样不会往真实实例写日志）。用 `-B` 运行，`plugin\` 里不会生成 `__pycache__`（有专门的测试检查这一点）。

| 测试文件 | 覆盖 |
|---|---|
| `test_links.py`（36） | B站链接形态 17 例可处理 + 11 例拒绝；YouTube 14 例可处理 + 9 例拒绝；8 例仿冒域、端口、userinfo；07 调研报告第 5 节原本**未实跑**的抽取自测全部断言；卡片文本粘连（`链接: https://b23.tv/Tst0004[image]]`、全角括号、句号）；消息结构（卡片 payload、字符串形式的 additional_config、合并转发、回复、纯文本兜底）；短链解析（假 fetcher：多跳、相对跳转、8 种 SSRF 拒绝、不向非短链域发请求、跳转次数上限、网络错误包装、落地追踪参数不外泄、短链指向直播间） |
| `test_watch_runner.py`（25） | 真实报告样例 `docs/fixtures/watch-report-youtube-short.md`（6 帧、6 段字幕）、CRLF、多行错误、探测无字幕、垃圾输入；分档边界；失败分类；argv（`--engine local`、`--cookies ""`、拒绝非 https）；环境（PATH 前置、去掉 `WATCH_ENGINE` 和 `MAIBOT_*`）；工具发现顺序；**抽帧密度**（对照表 5 个时长 × 两套密度、时长未知取下限、下限大于上限、总上限 40、四舍五入、只有 full 模式带 `--max-frames`）；**用假 watch.py 子进程**驱动 WatchRunner：cwd、Cookie 副本只给 B站且用完即删、原文件不动、报告里目录外的帧被丢弃、info.json 只取白名单键、无报告、2 秒超时杀进程树、清理；自检 |
| `test_understanding.py`（37） | 提示词随机边界（字幕里伪造的边界无效）、附图模式不暴露路径、截断；claude argv（`Read(<帧目录>/**)`、`dontAsk`、无帧时 `--tools ""`）；环境白名单（`ANTHROPIC_*`、各种 API key、Cookie 路径都不传）；输出解析；claude 后端（替换 run_process）：stdin 传提示词、无帧时用新建空目录作 cwd 且用完删除、`is_error`/超预算/空结果/超时都判失败、帧跨目录拒绝；internal 后端（假 llm + Pillow 生成的真 JPEG）：多图消息结构、视觉失败降级文字稿、RPC 异常、帧预算抽稀；自动回落顺序；详细版提示词（固定小标题、无画面 / 无提问时的分支、简版不受影响、internal 透传 style 与 max_tokens）；缩略图编码（480 边长、坏图返回 None）；帧多时的处理（均匀抽取、claude 超时按帧数放宽且封顶 600 秒、提示词允许一次并行读多张、internal 一次最多附 24 张且提示词里的张数与实际附图一致） |
| `test_jobs_cache_access.py`（21） | 同键合并、排队上限、全局串行、等待超时不取消、后台订阅回灌（同流只一次、已完成立即回灌）、异常转失败、卸载时取消并通知；每日配额和冷却；回灌内容 ≤2800 字、失败也唤醒、append 失败仍 trigger；缓存大小写敏感键、TTL、损坏文件、同一个键 16 路并发写入、清理只删一小时前的临时文件；白名单（空 = 全关）、会话映射、工具过滤 |
| `test_pipeline.py`（19） | 假 watch.py + 假理解后端跑完整流程：短视频完整观看、30 分钟只听文字稿、2 小时只看简介（不调模型）、视频不存在、直播、超时、无报告、理解失败不写缓存；**每个场景结束后临时目录都清空**；详细版单独缓存（`#detail`）、记录问题与缩略图、缩略图均匀挑选；按时长算出的帧数上限真的传给 watch.py（19 秒视频：简版 8、详细版 12、每分钟 60 帧时 19），只听文字稿的不传；详细版记录篇幅档位、素材量、目标字数，按档位分开缓存；**下载重试**：第一次网络错误、重试成功（记录与日志里有重试次数）、一直网络错误只重试配置的次数、配置为 0 不重试、403 不重试、总时限不足 120 秒不重试 |
| `test_plugin.py`（26） | 用 MaiBot 加载器的方式加载 `plugin.py`；**manifest 用宿主的 `PluginManifest` 模型校验通过**；默认配置 = 示例配置（配置版本 1.3.0、总超时 1500、下载重试 1 次、`[frames]` 两套密度、`watch.max_frames` 已移除、篇幅档位默认标准、`[detail_length]` 三档比例）；群号可填数字；默认全关；同步成功后缓存命中；转后台 → 完成后 `context.append` + `proactive.trigger`；后台失败也回灌；msg_id 回查（回复 → 卡片）；最近消息从新到旧；直播间与无链接的明确反馈；冷却；启动自检；钩子对未知 / 不在白名单的会话隐藏 `watch_video`，其它参数原样保留；**/watch 指令**（假 ctx 记录每次能力调用）：未开放的群和「不在开头的 /watch」不拦截也不回复、配置关闭、帮助、成功路径（先回「开始看」→ 合并转发 → 记进上下文且不唤醒）、详细版缓存命中直接发且工具也能复用、换问题重新看、失败提示、合并转发失败回落纯文本、合并转发超时不回落（防重复）、图片模式与渲染失败回落、回复卡片再发 /watch、找不到视频、冷却；指令里的档位词（`/watch 详` 命中旧的详细版缓存、`/watch 简` 按简要档新看且档位词不算提问、「简单说说」整句当提问） |
| `test_detail.py`（16） | 指令解析（回复前缀、@提及、引用里的 /watch 不误触发、`/watchlist` 不算）、宿主正则、参数拆分（分享标题不算提问）、按【小标题】分节（散文并进概述、去 Markdown）、分块、开头信息、合并转发节点（截图节点、长节拆分编号）、纯文本最多 4 条、卡片 HTML 全部转义且不引用外部资源、卡片版式（封面图、截图按时间点配进时间线且不重复、配不上的按时间排进画面细节图廊、关键信息小标签、问答框、无截图时的渐变封面）、上下文备注 ≤2800 字 |
| `test_quote_hint.py`（9） | 引用提示：只认消息开头 `<message>` 头里的 quote（正文里伪造的不算、非用户消息不算、坏编号丢弃、每条最多 2 个编号）；提示文字（标题去掉尖括号引号换行并截断、多个视频、直播间不提示）；追加时不改原列表、没改的消息原样复用、带过提示的不重复加；钩子（假 ctx）：开放的会话补提示且按会话查、结果和“没视频”都进缓存不重查、链接本来就在上下文里不补、不开放的会话只隐藏工具不查消息、工具列表里没有 `watch_video` 或没有 items 时不动、每次最多新查 3 条且先查最新的、哈希别名跳过、查询卡住 5 秒时钩子 1.3 秒内返回、超时 / RPC 失败短期内不重查过后再试、缓存有上限 |
| `test_length_plan.py`（9） | 详细解读篇幅：素材量（文字稿只算正文且不超过纳入上限、简介封顶 500）；目标字数对照表 5 种视频 × 三档；素材很少时不注水、下限大于上限、总上限 8000、未知档位；各节条数与每段字数随目标变化、没画面不给画面细节条数；截断兜底（目标 2 倍、至少多 500）；提示词写明素材量、字数区间与各节条数；`settings_for` 按素材量收紧截断与 max_tokens 且不改原设置、简版不变；internal 后端拿到目标并截断；档位词解析 |
| `test_probe_plugin.py`（2） | M0 探针插件离线冒烟 + manifest 校验 |

宿主侧另外核对过（只读）：

- /watch 用到的指令组件：宿主用 `re.search` 在 `processed_plain_text` 上匹配指令，命中后在 planner 之前执行；插件返回 `(成功, 文本, 拦截)`，返回的文本**只写日志、不会发到群里**，所以「开始看」和结果都由插件自己调 `send.*` 发；RPC 默认等 60 秒，所以 handler 只校验就转后台（`src/chat/message_receive/bot.py:283-397`、`src/plugin_runtime/component_query.py:475-560`）。
- `send.forward` 的节点格式是 `{nickname, user_id, segments:[{type:text|image, content}]}`，图片 content 是 base64（`src/plugin_runtime/capabilities/core.py:569-640`）；本实例已装的贴吧搬运插件在用合并转发。
- `render.html2png`：`bot_config.toml` 的 `[plugin_runtime.render]` 已开启，python-env 装有 Playwright，本机有 Chromium；另有 3 个已装插件在用它出图。SDK 的 `ctx.render.html2png` 包装不收 RPC 超时（默认 30 秒），插件改用 `call_capability(..., timeout_ms=55000)`。

M1 部分：6 个能力名都在 `src/plugin_runtime/capabilities/registry.py` 里注册；`maisaka.planner.before_request` 的载荷是 `items / item_schema_version / tool_definitions / selected_history_count / built_message_count / selection_reason / session_id`，宿主在钩子之后用返回的 `tool_definitions` 替换候选工具（`src/maisaka/chat_loop_service.py:1256-1290`）。

### 2. 真实端到端（插件目录之外，`tools/e2e_watch.py`）

链路：分享文本 → 抽取 → 短链解析 → watch.py → claude CLI（haiku）→ 缓存。理解后端只用 claude_cli（internal 需要 MaiBot 进程内的 `ctx.llm`）。`--strip-path` 把子进程 PATH 精简成系统目录，模拟 MaiBot 进程里没有 yt-dlp / deno。

| 输入 | 结果 |
|---|---|
| `https://youtu.be/jNQXAC9IVRw?si=…` | 成功。完整观看，12 帧 + 字幕，34.5 秒，$0.0023；临时目录无残留；第二次查询缓存命中 |
| iOS 图文卡片文本 `[哔哩哔哩] 测试标题：已观看49.7万次 链接: https://b23.tv/Tst0005` | 成功。短链 0.6 秒解析为 `BV1xxxxxxxxx`；09:37 视频，12 帧 + 硅基流动转写，127.7 秒，$0.0036；无残留 |

（本轮改动后的复跑结果见文末“复跑记录”。）

/watch 详细版（`--detail --out <目录> --render`，2026-11-15）：

| 输入 | 结果 |
|---|---|
| 一个 05:54 的 B站萌宠视频 | 成功。full 档，12 帧 + 硅基流动转写，105.8 秒，$0.0062；详细解读 2314 字，按【概述】【内容时间线】（11 段带时间点）【画面细节】【关键信息】分节，画面细节里有只看画面才知道的信息（监控水印时间、房间布置、猫的毛色）；合并转发 6 个节点 + 4 张截图（每张约 36 KB base64）；用本机 Playwright 按宿主同样的方式渲染卡片，1080×4145 PNG，约 1.5 MB，排版正常；无残留；详细版缓存命中 |
| 同一视频，图文穿插的新卡片版式 | 复跑时 B站返回限流（短时间内第三次下载同一视频；插件按 `rate_limit` 明确报失败，480 秒，无残留），没有继续请求。改用上一次真实结果离线渲染（`tools/render_card.py`）：1080×5822，约 1.8 MB；3 张截图分别配到 01:50 / 03:19 / 04:56 三段时间线下，与画面内容对得上。另用构造数据渲染了“无截图”（渐变封面）和“截图多于时间线”（多余截图按时间排进图廊）两种情况 |

### 3. M0 结论

| 项 | 状态 | 结论 |
|---|---|---|
| M0-1 vlm 一次 12 张图 | **待人工验收** | 需要在 Runner 里调 `ctx.llm.generate`，探针插件已备好 |
| M0-2 Runner 里调 watch.py、PATH 前置 | **Runner 外已验证**，Runner 内待验收 | `asyncio.create_subprocess_exec` 调 watch.py 正常。PATH 只留系统目录时，`discover_tools` 在 WinGet Packages 里找到 yt-dlp、ffmpeg / ffprobe（yt-dlp.FFmpeg 构建）、deno 并前置，端到端成功 |
| M0-3 B站带 Cookie 的字幕轨 | **已验证** | 带 Cookie 时 B站有 `danmaku` 和 `ai-zh` 两条轨，但 watch 取元数据时用的是 `--no-write-subs`，而 yt-dlp 的 B站字幕是延迟获取的，所以 watch 看不到任何字幕轨，探测报告是 “fallback disabled; no captions available”。**不会误选弹幕轨**；B站视频一律走硅基流动转写。AI 字幕（`ai-zh`）可以留到 M4 再用 |
| M0-4 YouTube 不带 B站 Cookie | **已验证** | `--cookies ""` 能屏蔽 `.env` 里配置的 jar：把 `WATCH_COOKIES_FILE` 指向不存在的路径，传空串的那次退出码 0 且拿到字幕；不传的那次在 yt-dlp `save_cookies` 处失败。插件只给 B站链接带 Cookie 副本 |
| M0-5 `context.append` 进入下一轮 planner | **待人工验收** | 需要运行中的实例和一个群；探针在指定群注入一条中性标记（不发消息、不调 trigger），然后在 before_request 的 items 里找它 |
| M0-6 planner 钩子写法生效 | **代码已核对**，实例内待验收 | 宿主代码确认用钩子返回的 `tool_definitions` 替换候选工具；探针用 EARLY 钩子加一个标记工具、LATE 钩子确认收到并删掉，验证钩子链在本实例生效 |
| M0-7 claude CLI 子进程 | **Runner 外已验证**，Runner 内待验收 | 见下表 |

M0-7 的实测（`tools/m0_claude_probe.py`，Runner 外）：

| 情况 | 结果 |
|---|---|
| stdin 传提示词 | 正常 |
| `--allowedTools "Read(<帧目录>/**)"` + `--permission-mode dontAsk` | 读帧目录外的文件被拒（`permission_denials` 有记录）；对照组用裸 `Read` 规则能读到目录外文件，说明测试本身有效 |
| 无帧时 `--tools ""` | 正常，模型没有任何工具 |
| 超时杀进程树 | 杀完无 claude.exe 残留 |
| 12 帧 + 3 万字文字稿 | 12 秒，$0.006，13 轮 |
| 网关不通 | 不设重试上限时会挂很久；设 `CLAUDE_CODE_MAX_RETRIES=2` 后 2.5 秒返回，`is_error=True`、`subtype="success"`、结果文本 “API Error: Connection refused…”，插件按失败处理并回落 internal |
| 不存在的模型名 | 网关会回退到默认模型而不是报错（所以模型名写错不会被发现，配置里默认用 `haiku`） |

### 4. 与 PLAN 的差异

- `watch_video` 的 `timeout_ms` 用 180000 而不是 900000：工具 handler 本身最多等“自检 ≤20 秒 + 短链 ≤10 秒 + 同步预算 ≤100 秒”，超出就转后台，后台任务不占工具超时，所以没必要让 planner 最长挂 15 分钟。
- claude CLI 增加了 `max_retries`（默认 2）配置：不加的话网关不通时 CLI 会长时间重试，自动回落形同虚设。
- 链接抽取对多层转义的文本先扫“解码最彻底”的版本，避免 `&amp;p=2` 这类被当成没有分P。

---

## 二、待人工验收

### A. M0 探针（需要装进实例，触发一次全体插件重启）

`tools/m0_probe_plugin/` 是一次性探针插件（id `local.vu-m0-probe`），被测代码从本项目目录只读导入（不生成 .pyc）。加载 20 秒后自动跑：

- M0-1：合成 12 张编号图，一次发给 `vlm` 槽位，要求按顺序读出编号；
- M0-2：Runner 里定位工具、自检，并对一个 19 秒的 YouTube 视频完整跑一次 watch.py；
- M0-7：Runner 里用 claude CLI 读这 12 张图 + 3 万字文字稿，再测 1 秒超时后有没有遗留进程；
- M0-6：钩子链（在之后的任意一次 planner 请求里记录）；
- M0-5：只有在 `config.toml` 的 `probe.target_group` 填了群号才跑：往该群上下文注入一行中性标记（不发消息），等该群下一次 planner 请求时检查标记是否在 items 里。

结果写在 `data\plugins\local.vu-m0-probe\m0_results.json`（不含群号）并打日志 `[M0]`。跑完把探针目录删掉即可（又一次重启）。花费：claude 约 $0.01，vlm 一次调用，YouTube 下载约 1 MB。

### B. M1 实机验收（PLAN §8）

装入插件并在白名单群里：

1. 纯链接、PC 分享文本、手机小程序卡片、iOS 图文卡片、YouTube 链接各一条，麦麦能说出只有看过才知道的内容。
2. 30 分钟视频走后台，期间群聊不阻塞，完成后被唤醒并回应。
3. 失效链接、直播间链接、超长视频都有明确且不编造的反馈。
4. 不在白名单的群里 planner 看不到 `watch_video`。
5. internal 后端：把 `understanding.backend` 临时改成 `internal`，确认 `vlm` 一次 12 帧能用（与 M0-1 重合）。

### B2. /watch 指令实机验收

1. 白名单群里：`/watch 链接`、回复一条 B站小程序卡片再发 `/watch`、只发 `/watch`，都先收到「开始看」，看完收到一条合并转发，点开有截图和分节正文；planner 没有额外回复。
2. 合并转发在 QQ 手机端和电脑端都能正常展开（NapCat 对插件合并转发里的 base64 图片）。
3. 把 `command.output` 改成 `image`：收到一张长图卡片，手机上看清楚不清楚。
4. 发完后在群里问「刚才那个视频里……」，麦麦能接上（上下文里的「[视频详解·已发到群里]」）。
5. 非白名单群发 `/watch`：没有任何反应，planner 照常处理这条消息。

### C. 安装状态

- 2026-11-15 已装进 `MaiBot\plugins\local_video-understanding`，开放 1 个试运行群（群号只在插件的 `config.toml` 白名单里），私聊关闭。M0 探针没装。
- 整个目录移进去不会触发重载（宿主只看 `.py` / `_manifest.json` 的变动），需要再原样重写一次 `_manifest.json`。

---

## 复跑记录

### 下载网络失败重试、总超时 1500 秒（2026-11-15）

B站有时把下载分到不稳定的 P2P 加速节点（`mcdn.bilivideo.cn:8082`），日志里是 `Read timed out` / `SSL: UNEXPECTED_EOF`，yt-dlp 自己重试 10 次才放弃，一次就要五六分钟；与是否带 Cookie 无关。改为：这类错误单独归为“网络不稳定”，完整观看和只听文字稿两档在拿不到需要的东西时按 `limits.download_retries`（默认 1）重新跑一次 watch.py（重新请求常会换节点）；403、412、视频不存在等不重试；总时限只剩不到 120 秒时不重试。总超时默认 900 → 1500 秒。完成日志里有 `下载重试=N`。

降低下载分辨率的方案见 [watch-low-res-proposal.md](watch-low-res-proposal.md)（未改 watch skill）。

### 详细解读篇幅按素材量压缩（2026-11-15）

原来 `/watch` 固定写 1500～3500 字，时间线条数不限，10 分钟视频就能写出 24 条时间线，图片卡片很长。改为：素材量 = 文字稿字数 + 不同画面数 × 50 + 简介（≤500）；目标字数 = 素材量 × 档位比例（简要 5% / 标准 20% / 详尽 40%），夹在上下限之间且不超过素材量；提示词给出目标字数和各节条数、每段字数。默认标准档，指令里可写 `/watch 简`、`/watch 详` 临时换档。配置版本 1.2.0，用宿主升级函数（AST 摘取，离线）升级已安装的 1.1.0 配置：群白名单与其它旧值都保留，新项取默认值。

真实对比（`tools/e2e_watch.py --detail --render --level standard`，claude CLI haiku，40 帧）：

| 视频 | 素材量 | 目标 | 实际 | 卡片高度 | 说明 |
|---|---|---|---|---|---|
| 《Big Buck Bunny》10:35，无对白（改前，固定字数） | — | 1500～3500 | 2175 字，时间线 24 条 | 6591 像素 | |
| 同上，标准档第一版提示词 | 2356 | 471 | 773 字 | — | 超出 64%，截断兜底（当时是目标 1.5 倍）把最后一节切掉 |
| 同上，标准档第二版提示词 | 2353 | 471 | 653 字，时间线 3 段 | 2850 像素 | 超出 39%，各节完整 |
| 口播讲解视频 9:37（第一版提示词） | 5293 | 1059 | 1263 字，时间线 6 段 | 4341 像素 | 超出 19% |

第二版提示词：每节给出字数（概述约 N 字、时间线每段约 N 字、画面细节和关键信息每条一句话），并写明“字数是硬要求，宁可少写”；截断兜底放宽到目标的 2 倍（至少多 500 字），只防写得离谱。模型对字数只能大致遵守，短目标时会超出三四成。
另外：口播视频这次总用时 888.6 秒（上次同一视频 127.7 秒），慢在下载，离 900 秒总超时很近；与篇幅改动无关。


### 引用视频消息时说找不到（2026-11-15）

现象：群友引用一条较早的 B站链接消息、@麦麦让它看，麦麦调 `view_forward_message` 去查，然后说找不到。
原因：宿主给 planner 的消息只带被引用消息的编号（`<message … quote="编号">`），不带内容；那条链接消息已经被上下文压缩进摘要，摘要里没提链接，planner 不知道引用的是视频。宿主没有“显示引用内容”的开关。
修改：`maisaka.planner.before_request` 钩子在开放的会话里按编号查被引用的消息，有视频且链接不在这次上下文里时，在引用它的消息末尾追加一行提示，指向 `watch_video(msg_id=…)`；`watch_video` 的说明里也加了“把 quote 里的编号填进 msg_id”。
验证：
- 用宿主自己的 `deserialize_prompt_items`（只读导入）往返补过提示的 items：没改的那条保留原对象，补过的那条内容一致。
- 拿出问题那次的真实 planner 请求记录（`logs/maisaka_prompt/planner/…`，19 个 item）跑解析：找到 2 条带引用的消息，其中就有“让麦麦看”的那条，编号是 9 位数字、原消息不在上下文里。
- 重装后只重启一次，插件加载、开放群数 1、自检通过。实际群里的效果要等下一次引用视频时再看。


### 抽帧密度（2026-11-15）

原来所有视频固定最多 12 帧，改为按时长算：时长（分钟）× 每分钟帧数，再夹在上下限之间。自主观看每分钟 3 帧、8～20；`/watch` 每分钟 5 帧、12～40。
配置版本升到 1.1.0，`[frames]` 取代 `watch.max_frames`。用宿主 `runner_main.py` 里的升级函数（AST 摘取，离线）把已安装的 1.0.0 配置升级：群白名单原样保留，其它已有设置不变，`max_frames` 被移除，`[frames]` 取默认值。

真实对比（`tools/e2e_watch.py --detail --render`，claude CLI haiku）：Blender 开源短片《Big Buck Bunny》YouTube 4K 60fps 版，10:35，几乎没有对白（文字稿只有零星音效转写），最能看出画面帧数的差别。

| | 固定 12 帧（`--frames 12`） | 按密度（`/watch`：10 分钟 → 40 帧） |
|---|---|---|
| 实际帧数 / 上限 | 12 / 12 | 40 / 40 |
| 总用时（下载 + 转写 + 理解） | 86.1 秒 | 101.9 秒 |
| 花费 | $0.0036 | $0.0080 |
| 正文 | 1810 字，时间线 12 条 | 2175 字，时间线 24 条 |
| 内容 | 片头 1 分钟（溪流、洞穴、兔子出洞、闻花、躺草地、拿果子）完全缺失，时间线从 01:05 直接跳到 03:01 | 剧情连贯，片头各段都在；片尾字幕读出了更多制作人员 |

帧数翻了三倍多，用时只多 16 秒：提示词允许一次并行读多张后，claude 的读图轮数没有按张数线性增长。放宽后的超时是 240 + 28 × 6 = 408 秒，实际远没用到。两次都无残留、缓存命中。

顺带修了一个偶发的单测错误，它对应一个真实的竞态：插件加载时后台清理缓存目录，会删掉所有 `.tmp`，刚好和一次写缓存撞上时，写入的临时文件被删，`os.replace` 报 `FileNotFoundError`（之前看到的 `PermissionError` 也是同类）。现在每次写入用唯一的临时文件名，清理只删一小时以前的 `.tmp`。


2026-11-14，所有代码改动之后，`--strip-path` 复跑两条真实端到端：

| 输入 | 结果 |
|---|---|
| `https://youtu.be/jNQXAC9IVRw?si=abc` | 成功。full 档，12 帧 + 字幕，31.2 秒，$0.0020；无残留；缓存命中 |
| iOS 图文卡片文本（`b23.tv/Tst0005`） | 成功。短链 0.6 秒解析；full 档，12 帧 + 硅基流动转写，**520.2 秒**（上一次 127.7 秒），$0.0035；无残留；缓存命中 |

B站这次慢了约 4 倍，日志里没有报错或重试，原因未定位（可能是 B站下载或硅基流动转写的网络波动）。在插件里这种情况会超过 45 秒同步预算转后台，仍在 900 秒总超时之内；实机验收时要留意 B站视频的实际耗时。
