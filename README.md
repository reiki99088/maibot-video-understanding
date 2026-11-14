# maibot-video-understanding

MaiBot（麦麦，1.3.16 / SDK 2.17.0）的视频理解插件：给 planner 一个 `watch_video` 工具，看懂群里分享的 B站 / YouTube 视频。

- 抽帧看画面 + 字幕 / 语音转写，复用本机的 watch skill（`watch.py`）。
- 理解后端两条链路，用 `understanding.backend` 切换：`claude_cli`（本机 claude CLI，只允许读本次帧目录）、`internal`（MaiBot 自己的 `vlm` / `utils` 模型槽位）、`auto`（先 CLI，失败回落原生）。
- 短视频同步返回；长视频转后台，看完注入上下文并唤醒 planner，失败也会通知。
- 群白名单控制开放范围，默认全部关闭。

插件说明见 [plugin/README.md](plugin/README.md)，验证情况见 [docs/verification.md](docs/verification.md)。

## 目录

| 路径 | 内容 |
|---|---|
| `plugin/` | 插件本体，整个复制成 `MaiBot/plugins/local_video-understanding` 即可使用 |
| `tests/` | 离线单元测试（不联网、不发消息），含一个假的 `watch.py` |
| `tools/e2e_watch.py` | 在插件目录之外跑真实端到端：分享文本 → 短链解析 → watch.py → claude CLI |
| `tools/m0_claude_probe.py` | claude CLI 无头调用的权限与故障实验 |
| `tools/m0_probe_plugin/` | 一次性探针插件，在运行中的 MaiBot 里验证 vlm 多图、子进程、planner 钩子、上下文注入 |
| `docs/` | 验证记录与 watch 报告样例 |

## 运行测试

用 MaiBot 自带的 Python 环境（需要 `maibot_sdk` 和 Pillow），`-B` 避免在插件目录生成 `__pycache__`：

```bash
<MaiBot python-env>/python.exe -B -m unittest discover -s tests
```

注意：不要在 MaiBot 的 `plugins/` 目录里开发或跑测试，那里任何 `.py` / `_manifest.json` 变动都会让全部插件重启。
