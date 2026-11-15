"""端到端：链接/分享文本 → 抽取与短链解析 → watch.py → claude CLI 总结。在插件目录之外运行。

用法（MaiBot 的 python-env）::

    python -B tools/e2e_watch.py "<链接或整段分享文本>" [...] [--question 问题] [--strip-path] [--keep]
    python -B tools/e2e_watch.py "<链接>" --detail --out <目录> [--render]

- ``--detail``：走 /watch 指令的详细解读（style=detail，带缩略图），打印合并转发各节点的文字；
  ``--out`` 把记录、合并转发节点和卡片 HTML 存到目录；``--render`` 再用本机 Playwright 把卡片渲染成 PNG
  （与宿主 render.html2png 同样的 #card 截图，用来看卡片效果）。

- ``--frames N``：固定抽帧上限为 N（对比不同帧数的效果用）；不传则按插件默认的抽帧密度
  （简版每分钟 3 帧、8～20；``--detail`` 每分钟 5 帧、12～40）。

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
import json
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from vu_import import mod  # noqa: E402

links = mod("links")
watch_runner = mod("watch_runner")
understanding = mod("understanding")
pipeline = mod("pipeline")
result_cache = mod("result_cache")
detail = mod("detail")
length_plan = mod("length_plan")
LEVEL_DEFAULTS = {
    "brief": length_plan.LengthRatio(0.05, 150, 1200),
    "standard": length_plan.LengthRatio(0.2, 300, 4000),
    "full": length_plan.LengthRatio(0.4, 500, 6000),
}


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
    style = understanding.STYLE_DETAIL if args.detail else understanding.STYLE_BRIEF
    if args.frames:
        density = watch_runner.FrameDensity(0, args.frames, args.frames)
    elif args.detail:
        density = watch_runner.FrameDensity(5.0, 12, 40)
    else:
        density = watch_runner.FrameDensity(3.0, 8, 20)
    us = understanding.UnderstandingSettings(backend="claude_cli", style=style)
    if args.detail:
        us.summary_max_chars = 9000
        us.detail_level = args.level
        us.length = LEVEL_DEFAULTS[args.level]
    pl = pipeline.VideoPipeline(
        watch_settings=ws,
        settings=pipeline.PipelineSettings(
            job_timeout_seconds=900,
            probe_timeout_seconds=90,
            style=style,
            thumbnails=6 if args.detail else 0,
            frames=density,
            detail_level=args.level,
        ),
        runs_root=str(root / "runs"),
        tools=lambda: tools,
        understander=understanding.Understander(
            us,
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
            f"tier={r['tier']} evidence={r['evidence']} backend={r['backend']} "
            f"frames={r['frame_count']}/{r.get('frame_budget')} "
            f"transcript_via={r['transcript_via']!r} cost={r['cost_usd']} truncated={r['transcript_truncated']}"
        )
        if r.get("target_chars"):
            print(f"篇幅={r.get('detail_level')} 素材={r.get('material_chars')}字 目标={r['target_chars']}字 实际={len(r.get('summary') or '')}字")
    print("-" * 70)
    if args.detail and outcome.ok and outcome.record:
        await show_detail(outcome.record, args)
    else:
        print(outcome.content)
    left = list((root / "runs").glob("*")) if (root / "runs").exists() else []
    print("-" * 70)
    print("临时目录残留：", [p.name for p in left] or "无")
    cached = await pl.cache.get(pipeline.cache_key(ref.key_str, style)) if pl.cache else None
    print("缓存命中：", bool(cached))
    return outcome.ok


async def show_detail(rec: dict, args: argparse.Namespace) -> None:
    nodes = detail.forward_nodes(rec)
    print(f"合并转发 {len(nodes)} 个节点；截图 {len(rec.get('thumbs') or [])} 张；正文 {len(rec.get('summary') or '')} 字")
    for i, n in enumerate(nodes):
        texts = [s["content"] for s in n["segments"] if s["type"] == "text"]
        imgs = sum(1 for s in n["segments"] if s["type"] == "image")
        print(f"\n── 节点 {i + 1}" + (f"（{imgs} 张图）" if imgs else "") + " ──")
        print("".join(texts).strip())
    if not args.out:
        return
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    slim = {k: v for k, v in rec.items() if k != "thumbs"}
    slim["thumbs"] = [{"t": t.get("t"), "b64_bytes": len(t.get("b64") or "")} for t in rec.get("thumbs") or []]
    (out / "record.json").write_text(json.dumps(slim, ensure_ascii=False, indent=2), encoding="utf-8")
    # 含截图 base64 的完整记录：给 tools/render_card.py 离线重渲染卡片用
    (out / "record_full.json").write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
    page = detail.card_html(rec)
    (out / "card.html").write_text(page, encoding="utf-8")
    print(f"\n已保存 record.json / record_full.json / card.html 到 {out}")
    if args.render:
        from render_card import render_png

        await render_png(page, out / "card.png")
        print(f"卡片已渲染：{out / 'card.png'}")


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("inputs", nargs="+")
    ap.add_argument("--question", default="")
    ap.add_argument("--strip-path", action="store_true")
    ap.add_argument("--keep", action="store_true")
    ap.add_argument("--detail", action="store_true", help="走 /watch 的详细解读")
    ap.add_argument("--out", default="", help="--detail 时保存记录 / 卡片的目录")
    ap.add_argument("--render", action="store_true", help="--detail --out 时用本机 Playwright 渲染卡片 PNG")
    ap.add_argument("--frames", type=int, default=0, help="固定抽帧上限（对比用）；默认按抽帧密度")
    ap.add_argument("--level", choices=list(LEVEL_DEFAULTS), default="standard", help="--detail 的篇幅档位（默认比例与插件默认配置一致）")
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
