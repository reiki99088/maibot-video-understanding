# 方案：让 watch 下载更低分辨率的素材

> 只是方案，`watch` skill 的脚本没有改动。

## 现状

`~/.agents/skills/watch/scripts/download.py` 第 172 行写死了格式：

```python
fmt = 'ba/bestaudio' if audio_only else 'bv*[height<=720]+ba/b[height<=720]/bv+ba/b'
```

- 有视频画面时，取**不超过 720p 的最好画质**，再加上最好的音轨。
- 只要文字稿时（`--detail transcript`）只下音轨。

插件调 watch.py 时，抽出的帧最宽 512 像素（`--resolution 512`）。所以 720p（1280 宽）的画面信息绝大部分在缩小时被丢掉了：
- 480p（852 宽）缩到 512 已经足够。
- 360p（640 宽）也够，但 B站 360p 码率很低，字幕和小字会糊。

B站同一视频的 480p 文件通常只有 720p 的一半左右。下载节点不稳定时，文件越小，越不容易中途断掉，这能缓解问题，但治不了根。真正的慢是 B站分到的 P2P 加速节点（`mcdn.bilivideo.cn`）超时、断连，yt-dlp 默认要重试 10 次才放弃。

## 方案 A（推荐）：给 watch.py 加一个 `--max-height` 参数

默认值仍是 720，不传就和现在完全一样。插件传 `--max-height 480`。

`download.py`：

```diff
 def download_url(url: str, out_dir: Path, audio_only: bool = False, *, context=None,
-                 cookies_file=None, cookies_from_browser=None) -> dict:
+                 cookies_file=None, cookies_from_browser=None, max_height: int = 720) -> dict:
     auth = auth_args(cookies_file, cookies_from_browser)
 ...
-    fmt = 'ba/bestaudio' if audio_only else 'bv*[height<=720]+ba/b[height<=720]/bv+ba/b'
-    cmd = [*_common(run, auth), '-N', '8', '-f', fmt, '--merge-output-format', 'mp4',
+    h = int(max_height)
+    fmt = 'ba/bestaudio' if audio_only else f'bv*[height<={h}]+ba/b[height<={h}]/bv+ba/b'
+    # -S res:h：上面的过滤都落空、走到兜底的 bv+ba 时，挑最接近 h 的，而不是最高画质
+    cmd = [*_common(run, auth), '-N', '8', '-f', fmt, '-S', f'res:{h}', '--merge-output-format', 'mp4',
```

`watch.py`：

```diff
     ap.add_argument("--resolution", type=int, default=512, help="Frame width in pixels (default 512)")
+    ap.add_argument("--max-height", type=int, default=720,
+                    help="Highest video height to download (default 720); frames are scaled to --resolution anyway")
 ...
             media = download(args.source, work / "download", audio_only=audio_only,
-                             **({"context": dl, **auth} if url_source else {}))
+                             **({"context": dl, "max_height": args.max_height, **auth} if url_source else {}))
```

- 第 49 行 Gemini 分支的 `download(...)` 也可以照样加上，不加就保持 720。
- 插件这边：给 `[watch]` 配置加一个 `max_height = 480`，`watch_runner.py` 在命令行里加上 `--max-height 480`。
- 还要加一步兼容检查：先用 `watch.py --help` 判断有没有这个参数，没有就不传，免得旧版 watch 直接报错。

如果想顺便让坏节点更早放弃、把时间留给插件的重试（重新请求时常会换到别的节点），可以在 `_common()` 里加 `--retries 3 --fragment-retries 3`（默认各 10 次；单次读超时默认 20 秒，不用动）。这样一个坏节点大约 1 分多钟就放弃，而不是五六分钟。

## 方案 B：不改 watch，插件自己给 yt-dlp 一份配置

yt-dlp 会读 `XDG_CONFIG_HOME/yt-dlp/config` 里的用户配置。已在本机 yt-dlp 2026.10.26 上验证：设了这个环境变量，`-v` 会显示 `User config "...\yt-dlp\config": ['-S', 'res:480']`。

插件给 watch.py 子进程设 `XDG_CONFIG_HOME=<插件数据目录>`，在那里放一份：

```
-S res:480
--retries 3
--fragment-retries 3
```

watch 命令行里的 `-f 'bv*[height<=720]+ba/...'` 仍然生效，只是"最好"的排序改成了"不超过 480 里最高的"，结果就是下 480p。

- **好处**：只改插件，watch 升级也不受影响。
- **代价**：
  - 这是借用 yt-dlp 的配置机制，不如显式参数直观。
  - 会盖掉用户自己放在 `%XDG_CONFIG_HOME%\yt-dlp\` 的配置（本机目前没有用户配置）。
  - watch.py 里其他调用 yt-dlp 的地方（取元数据、字幕）也会读到这份配置，不过 `-S` 和超时设置对它们没有副作用。

## 建议

- 能改 watch 就用方案 A：显式、默认行为不变，别处用 watch 也不受影响。
- 不想动 watch，就用方案 B，我可以在插件里做成一个开关，比如 `watch.max_download_height = 480`，填 0 表示不限制。
