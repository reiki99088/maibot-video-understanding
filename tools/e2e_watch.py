"""端到端：链接/分享文本 → 抽取与短链解析 → watch.py → claude CLI 总结。在插件目录之外运行。

用法（MaiBot 的 python-env）::

    python -B tools/e2e_watch.py "<链接或整段分享文本>" [...] [--question 问题] [--strip-path] [--keep]

- ``--strip-path``：子进程 PATH 只保留系统目录，模拟 MaiBot 进程里没有 yt-dlp / deno 的情况，
  验证插件自己发现并前置工具目录（M0 第 2 项）。
- 不发任何消息；理解后端只用 claude_cli（internal 需要 MaiBot 进程内的 ctx.llm，不在这里测）。
- 输出不含 cookie、令牌；B站短链落地页的追踪参数不打印。
"""

from __future__ import annotations

import argparse
import asyncio
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from vu_import import mod  # noqa: E402

links = mod("links")
watch_runner = mod("watch_runner")
understanding = mod("understanding")
pipeline = mod("pipeline")
result_cache = mod("result_cache")


async def run_one(text: str, args: argparse.Namespace, root: Path, tools: dict) -> bool:
    print("=" * 70)
    print("输入：", text[:120])
    refs = links.extract_video_links(text, include_unsupported=True)
    print("抽取：", [(r.platform, r.kind, r.video_id, r.needs_resolve, r.title_hint) for r in refs])
    t0 = time.monotonic()
    refs = await links.resolve_all(refs)
    print(f"解析短链后（{time.monotonic() - t0:.1f}s）：", [(r.key_str, r.url, r.supported, r.reason) for r in refs])
    ok_refs = [r for r in refs if r.supported]
    if not ok_refs:
        print("没有可处理的视频链接")
        return False
    ref = ok_refs[0]
    ws = watch_runner.WatchSettings()
    pl = pipeline.VideoPipeline(
        watch_settings=ws,
        settings=pipeline.PipelineSettings(job_timeout_seconds=900, probe_timeout_seconds=90),
        runs_root=str(root / "runs"),
        tools=lambda: tools,
        understander=understanding.Understander(
            understanding.UnderstandingSettings(backend="claude_cli"),
            claude=understanding.ClaudeCliBackend(understanding.ClaudeCliSettings()),
        ),
        cache=result_cache.ResultCache(root / "cache"),
    )
    t0 = time.monotonic()
    outcome = await pl.process(ref, args.question)
    print(f"\n结果 ok={outcome.ok} kind={outcome.error_kind or '-'} 用时 {time.monotonic() - t0:.1f}s")
    if outcome.record:
        r = outcome.record
        print(
            f"tier={r['tier']} evidence={r['evidence']} backend={r['backend']} frames={r['frame_count']} "
            f"transcript_via={r['transcript_via']!r} cost={r['cost_usd']} truncated={r['transcript_truncated']}"
        )
    print("-" * 70)
    print(outcome.content)
    left = list((root / "runs").glob("*")) if (root / "runs").exists() else []
    print("-" * 70)
    print("临时目录残留：", [p.name for p in left] or "无")
    cached = await pl.cache.get(ref.key_str) if pl.cache else None
    print("缓存命中：", bool(cached))
    return outcome.ok


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("inputs", nargs="+")
    ap.add_argument("--question", default="")
    ap.add_argument("--strip-path", action="store_true")
    ap.add_argument("--keep", action="store_true")
    args = ap.parse_args()

    if args.strip_path:
        sysroot = os.environ.get("SystemRoot", r"C:\Windows")
        os.environ["PATH"] = os.pathsep.join([os.path.join(sysroot, "System32"), sysroot])
        print("已把 PATH 精简为系统目录：", os.environ["PATH"])
    tools = await asyncio.to_thread(watch_runner.discover_tools, [])
    print("工具定位：", {k: (Path(v).parent.name if v else None) for k, v in tools.items()})
    issues = await watch_runner.self_check(watch_runner.WatchSettings(), tools)
    print("自检：", issues or "全部通过")

    root = Path(tempfile.mkdtemp(prefix="vu-e2e-"))
    try:
        results = [await run_one(t, args, root, tools) for t in args.inputs]
    finally:
        if not args.keep:
            shutil.rmtree(root, ignore_errors=True)
    print("\n汇总：", ["成功" if r else "失败" for r in results])
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
