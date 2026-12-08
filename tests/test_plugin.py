"""plugin.py：按 MaiBot 加载器方式加载、manifest 用宿主模型校验、配置、隐藏工具 hook、watch_video 与 /watch 处理流程（假 ctx）。

需要 MaiBot 的 python-env（有 maibot_sdk）。宿主 manifest 模型只读导入，不写入 MaiBot 目录（-B 运行）。
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from types import SimpleNamespace

from _util import FAKE_WATCH, PLUGIN_DIR, host_manifest_model, load_plugin_entry, mod, run

M = load_plugin_entry()
J = M.JobOutcome
BV = "https://www.bilibili.com/video/BV1xx411c7mD"
BV_KEY = "bilibili:BV1xx411c7mD:p1"


class FakeMessage:
    def __init__(self, by_id=None, recent=None):
        self.by_id, self.recent, self.calls = by_id or {}, recent or [], []

    async def get_by_id(self, message_id, *, chat_id="", **kw):
        self.calls.append(("get_by_id", message_id, chat_id))
        return self.by_id.get(message_id)

    async def get_recent(self, chat_id, limit=10):
        self.calls.append(("get_recent", chat_id, limit))
        return self.recent


class FakeMaisaka:
    def __init__(self):
        self.appended, self.triggered = [], []
        outer = self

        class Ctx:
            async def append(self, stream_id, content, **kw):
                outer.appended.append((stream_id, content, kw))
                return {"success": True}

        class Pro:
            async def trigger(self, stream_id, intent, **kw):
                outer.triggered.append((stream_id, intent, kw))
                return {"success": True}

        self.context, self.proactive = Ctx(), Pro()


class FakePipeline:
    def __init__(self, delay=0.0, ok=True, style="brief"):
        self.delay, self.ok, self.style, self.calls = delay, ok, style, []

    async def process(self, ref, question=""):
        self.calls.append((ref.key_str, question))
        await asyncio.sleep(self.delay)
        if not self.ok:
            return J(False, f"[视频理解结果] 没能看成 {ref.key_str}", ref.key_str, "测试视频", error_kind="live", reason="这是直播")
        rec = {"title": "测试视频", "platform": "bilibili", "tier": "full", "summary": "【概述】\n讲猫。\n【关键信息】\n· 猫", "style": self.style}
        return J(True, f"[视频理解结果] {ref.key_str}", ref.key_str, "测试视频", record=rec)


class PipelineFactory:
    """替换 ``plugin._pipeline``：按 style 记录每次新建的假流水线。"""

    def __init__(self, **kw):
        self.kw, self.made = kw, []

    def __call__(self, style="brief", level=None):
        fp = FakePipeline(style=style, **self.kw)
        fp.level = level
        self.made.append(fp)
        return fp


def make_plugin(
    tmp: Path, *, groups=("123",), sync_wait=45, message=None, streams=None, cooldown=0, quota=30, command=None, caps=None,
    watch_long=None,
):
    p = M.create_plugin()
    p.set_plugin_config(
        {
            "plugin": {"enabled": True, "config_version": "1.4.0"},
            "watch_long": dict(watch_long or {"enabled": False}),  # 默认不碰本机真实的 watch-long
            "access": {"allowed_groups": list(groups), "allow_private": False},
            "watch": {"watch_script": str(FAKE_WATCH), "cookies_file": ""},
            "limits": {"sync_wait_seconds": sync_wait, "per_stream_cooldown_seconds": cooldown, "daily_quota": quota},
            "claude_cli": {"executable": str(tmp / "no-claude.exe")},
            "understanding": {"backend": "auto"},
            "command": dict(command or {}),
        }
    )
    caps = dict(caps or {})
    calls = []

    async def call_capability(name, timeout_ms=None, **kw):
        if name == "chat.get_all_streams":
            return streams if streams is not None else []
        calls.append((name, kw))
        res = caps.get(name, True)
        if isinstance(res, BaseException):
            raise res
        return res(kw) if callable(res) else res

    ctx = SimpleNamespace(
        cap_calls=calls,
        logger=logging.getLogger("plugin.local.video-understanding.test"),
        paths=SimpleNamespace(data_dir=tmp / "data", runtime_dir=tmp / "runtime"),
        maisaka=FakeMaisaka(),
        message=message or FakeMessage(),
        llm=SimpleNamespace(generate=None),
        call_capability=call_capability,
    )
    p._set_context(ctx)
    return p, ctx


class LoadAndManifest(unittest.TestCase):
    def test_components(self):
        p = M.create_plugin()
        comps = {c["name"]: c for c in p.get_components()}
        self.assertEqual(set(comps), {"watch_video", "video_understanding_tool_scope", "watch"})
        cmd = json.dumps(comps["watch"], ensure_ascii=False, default=str)
        self.assertIn("COMMAND", cmd.upper())
        self.assertIn("/watch", cmd)
        tool = comps["watch_video"]
        self.assertEqual(str(tool.get("type") or tool.get("component_type")), "TOOL")
        blob = json.dumps(tool, ensure_ascii=False, default=str)
        self.assertIn("visible", blob)
        for name in ("url", "msg_id", "question"):
            self.assertIn(name, blob)

    def test_manifest_with_host_model(self):
        PluginManifest = host_manifest_model()
        if PluginManifest is None:
            self.skipTest("找不到 MaiBot 源码目录")
        data = json.loads((PLUGIN_DIR / "_manifest.json").read_text(encoding="utf-8"))
        m = PluginManifest.model_validate(data)
        self.assertEqual(m.id, "local.video-understanding")
        caps = set(m.capabilities)
        self.assertTrue({"maisaka.context.append", "maisaka.proactive.trigger", "message.get_by_id", "message.get_recent", "llm.generate", "chat.get_all_streams"} <= caps)
        self.assertTrue({"send.text", "send.forward", "send.image", "render.html2png"} <= caps)

    def test_config_defaults_and_example(self):
        cfg = M.VideoUnderstandingConfig()
        self.assertEqual(cfg.access.allowed_groups, [])  # 默认对所有群关闭
        self.assertFalse(cfg.access.allow_private)
        self.assertEqual(cfg.understanding.backend, "auto")
        self.assertEqual((cfg.claude_cli.model, cfg.claude_cli.detail_model), ("sonnet", "opus"))
        self.assertEqual((cfg.claude_cli.max_budget_usd, cfg.claude_cli.detail_max_budget_usd), (1.0, 3.0))
        self.assertEqual(cfg.limits.sync_wait_seconds, 45)
        self.assertEqual((cfg.command.enabled, cfg.command.output, cfg.command.thumbnails), (True, "forward", 6))
        self.assertEqual(cfg.plugin.config_version, "1.4.0")
        wl = cfg.watch_long
        self.assertEqual((wl.enabled, wl.profile, wl.min_minutes, wl.max_minutes, wl.asr_fallback), (True, "review", 10.0, 120.0, "allow"))
        self.assertEqual((wl.job_timeout_seconds, wl.claude_timeout_seconds, wl.zoom_frames), (3600, 1800, 30))
        self.assertEqual((cfg.limits.job_timeout_seconds, cfg.limits.download_retries), (1500, 1))
        self.assertEqual(cfg.command.detail_level, "standard")
        d = cfg.detail_length
        self.assertEqual(
            [(d.brief_ratio, d.brief_min, d.brief_max), (d.standard_ratio, d.standard_min, d.standard_max), (d.full_ratio, d.full_min, d.full_max)],
            [(0.05, 150, 1200), (0.2, 300, 4000), (0.4, 500, 6000)],
        )
        f = cfg.frames
        self.assertEqual((f.brief_per_minute, f.brief_min, f.brief_max), (3.0, 8, 20))
        self.assertEqual((f.detail_per_minute, f.detail_min, f.detail_max), (5.0, 12, 50))
        self.assertEqual((cfg.understanding.max_attached_frames, cfg.claude_cli.extra_seconds_per_frame), (24, 6.0))
        self.assertNotIn("max_frames", cfg.watch.model_dump())
        example = tomllib.loads((PLUGIN_DIR / "config.example.toml").read_text(encoding="utf-8"))
        parsed = M.VideoUnderstandingConfig.model_validate(example)
        self.assertEqual(parsed.model_dump(), cfg.model_dump())  # 示例与默认值一致
        self.assertEqual(M.AccessSection(allowed_groups=[123, " 456 "]).allowed_groups, ["123", "456"])
        self.assertEqual(M.AccessSection(allowed_groups="123，456").allowed_groups, ["123", "456"])

    def test_no_bytecode_in_plugin_dir(self):
        self.assertEqual(list(PLUGIN_DIR.rglob("__pycache__")), [])


class HandlerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="vu-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def _with_plugin(self, body, **kw):
        async def go():
            p, ctx = make_plugin(self.tmp, **kw)
            await p.on_load()
            try:
                return await body(p, ctx)
            finally:
                await p.on_unload()

        return run(go())

    def test_closed_by_default(self):
        async def body(p, ctx):
            fake = FakePipeline()
            p._pipeline = lambda: fake
            r = await p.watch_video(url=BV, stream_id="s1", group_id="123")
            self.assertFalse(r["success"])
            self.assertIn("没有开放", r["content"])
            r = await p.watch_video(url=BV, stream_id="s2", group_id="")
            self.assertFalse(r["success"])
            self.assertEqual(fake.calls, [])

        self._with_plugin(body, groups=())

    def test_sync_success_then_cache(self):
        async def body(p, ctx):
            fake = FakePipeline()
            p._pipeline = lambda: fake
            r = await p.watch_video(url=f"{BV}?share_source=qq", question="讲了啥", stream_id="s1", group_id="123")
            self.assertTrue(r["success"], r)
            self.assertIn(BV_KEY, r["content"])
            self.assertEqual(fake.calls, [(BV_KEY, "讲了啥")])
            # 写入缓存后再问：不再处理
            await p._cache.put(BV_KEY, {"platform": "bilibili", "title": "缓存标题", "canonical_url": BV + "/", "tier": "full", "summary": "缓存总结"})
            r2 = await p.watch_video(url=BV, stream_id="s1", group_id="123")
            self.assertTrue(r2["success"])
            self.assertIn("缓存总结", r2["content"])
            self.assertIn("之前看过", r2["content"])
            self.assertEqual(len(fake.calls), 1)

        self._with_plugin(body)

    def test_background_and_reinjection(self):
        async def body(p, ctx):
            fake = FakePipeline(delay=0.3)
            p._pipeline = lambda: fake
            r = await p.watch_video(url=BV, stream_id="s1", group_id="123")
            self.assertTrue(r["success"])
            self.assertIn("后台", r["content"])
            self.assertIn("不要编造", r["content"])
            # 同一视频再次请求：合并到同一任务
            r2 = await p.watch_video(url=BV, stream_id="s1", group_id="123")
            self.assertIn("后台", r2["content"])
            await asyncio.sleep(0.6)
            self.assertEqual(len(fake.calls), 1)
            self.assertEqual(len(ctx.maisaka.appended), 1)
            sid, content, kw = ctx.maisaka.appended[0]
            self.assertEqual(sid, "s1")
            self.assertTrue(content[0]["data"].startswith("[视频理解结果·后台完成]"))
            self.assertEqual(len(ctx.maisaka.triggered), 1)

        self._with_plugin(body, sync_wait=0)

    def test_background_failure_also_reinjected(self):
        async def body(p, ctx):
            p._pipeline = lambda: FakePipeline(delay=0.2, ok=False)
            await p.watch_video(url=BV, stream_id="s1", group_id="123")
            await asyncio.sleep(0.5)
            self.assertTrue(ctx.maisaka.appended[0][1][0]["data"].startswith("[视频理解结果·后台失败]"))
            self.assertEqual(len(ctx.maisaka.triggered), 1)

        self._with_plugin(body, sync_wait=0)

    def test_locate_by_msg_id_card_and_reply(self):
        card = {"meta": {"news": {"title": "卡片标题", "jumpUrl": "https://www.youtube.com/watch?v=jNQXAC9IVRw"}}}
        msgs = {
            "-5": {"message_info": {"additional_config": {"platform_card_payloads": [{"payload": json.dumps(card)}]}}},
            "-6": {"raw_message": [{"type": "reply", "data": {"target_message_id": "-5"}}, {"type": "text", "data": "你看看这个"}]},
        }
        message = FakeMessage(by_id=msgs)

        async def body(p, ctx):
            fake = FakePipeline()
            p._pipeline = lambda: fake
            r = await p.watch_video(msg_id="-6", stream_id="s1", group_id="123")
            self.assertTrue(r["success"], r)
            self.assertEqual(fake.calls[0][0], "youtube:jNQXAC9IVRw:p1")
            self.assertIn(("get_by_id", "-5", "s1"), message.calls)

        self._with_plugin(body, message=message)

    def test_locate_recent_newest_first(self):
        recent = [
            {"processed_plain_text": "旧的 https://www.youtube.com/watch?v=jNQXAC9IVRw"},
            {"processed_plain_text": f"新的 {BV}"},
            {"processed_plain_text": "闲聊"},
        ]
        message = FakeMessage(recent=recent)

        async def body(p, ctx):
            fake = FakePipeline()
            p._pipeline = lambda: fake
            r = await p.watch_video(stream_id="s1", group_id="123")
            self.assertTrue(r["success"], r)
            self.assertEqual(fake.calls[0][0], BV_KEY)

        self._with_plugin(body, message=message)

    def test_nothing_found_and_unsupported(self):
        async def body(p, ctx):
            p._pipeline = lambda: FakePipeline()
            r = await p.watch_video(stream_id="s1", group_id="123")
            self.assertFalse(r["success"])
            self.assertIn("没找到", r["content"])
            r = await p.watch_video(url="https://live.bilibili.com/123", stream_id="s1", group_id="123")
            self.assertFalse(r["success"])
            self.assertIn("直播间", r["content"])

        self._with_plugin(body)

    def test_rate_limit(self):
        async def body(p, ctx):
            p._pipeline = lambda: FakePipeline()
            r = await p.watch_video(url=BV, stream_id="s1", group_id="123")
            self.assertTrue(r["success"])
            r = await p.watch_video(url="https://www.youtube.com/watch?v=jNQXAC9IVRw", stream_id="s1", group_id="123")
            self.assertFalse(r["success"])
            self.assertIn("秒后", r["content"])

        self._with_plugin(body, cooldown=60)

    def test_startup_self_check(self):
        async def body(p, ctx):
            await p._ready
            msgs = [m for _, m in p._issues]
            self.assertFalse(any("watch.py" in m for m in msgs), msgs)  # 假脚本 --help 正常
            self.assertTrue(any("claude" in m for m in msgs))  # 配了不存在的 claude.exe

        self._with_plugin(body)

    def test_startup_self_check_watch_long(self):
        fake_wa = Path(__file__).with_name("fake_watch_adaptive.py")

        async def body(p, ctx):
            await p._ready
            msgs = [m for _, m in p._issues]
            # 假脚本钉的哈希是全 0 / 全 1，和假 watch 目录里的文件对不上 → 提示补丁漂移、长视频回落 watch
            self.assertTrue(any("watch-long" in m and "回落 watch" in m for m in msgs), msgs)

        self._with_plugin(body, watch_long={"enabled": True, "script": str(fake_wa), "python_exe": sys.executable})

        async def body_missing(p, ctx):
            await p._ready
            self.assertTrue(any("找不到 watch-long 脚本" in m for _, m in p._issues))

        self._with_plugin(body_missing, watch_long={"enabled": True, "script": str(self.tmp / "nope.py")})

    def test_stale_detail_cache(self):
        p, _ = make_plugin(self.tmp, watch_long={"enabled": True})
        self.assertTrue(p._stale_detail({"tier": "transcript", "duration_s": 1800}))
        self.assertTrue(p._stale_detail({"tier": "full", "duration_s": 1200}))
        self.assertFalse(p._stale_detail({"tier": "adaptive", "duration_s": 1800}))
        self.assertFalse(p._stale_detail({"tier": "full", "duration_s": 300}))  # 短视频本来就用 watch
        self.assertFalse(p._stale_detail({"tier": "metadata", "duration_s": 3 * 3600}))  # 超过 watch-long 上限
        p, _ = make_plugin(self.tmp, watch_long={"enabled": False})
        self.assertFalse(p._stale_detail({"tier": "transcript", "duration_s": 1800}))

    def test_pipeline_wiring_models(self):
        p, _ = make_plugin(self.tmp, watch_long={"enabled": True})
        brief = p._pipeline(M.STYLE_BRIEF)
        detail = p._pipeline(M.STYLE_DETAIL)
        self.assertIsNone(brief.settings.adaptive)  # 自主观看不走 watch-long
        self.assertIsNotNone(detail.settings.adaptive)
        self.assertEqual(brief.understander.claude.settings.model, "sonnet")
        self.assertEqual(detail.understander.claude.settings.model, "opus")
        self.assertEqual(detail.understander.claude.settings.max_budget_usd, 3.0)
        self.assertEqual(detail.understander.claude.settings.long_max_budget_usd, 8.0)
        self.assertEqual(detail.understander.settings.zoom_frames, 30)


class CommandTests(unittest.TestCase):
    """/watch 指令：校验后立刻返回（拦截），后台定位 → 观看（详细版）→ 发合并转发 / 卡片 / 文本 → 记进上下文。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="vu-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def _with_plugin(self, body, **kw):
        async def go():
            p, ctx = make_plugin(self.tmp, **kw)
            await p.on_load()
            try:
                return await body(p, ctx)
            finally:
                await p.on_unload()

        return run(go())

    @staticmethod
    async def settle(p, rounds=40):
        for _ in range(rounds):
            await asyncio.sleep(0.02)
            if not p._bg and not (p._jobs and p._jobs.active_count()) and not (p._jobs and p._jobs._delivery_tasks):
                return

    @staticmethod
    def sent(ctx, name):
        return [kw for n, kw in ctx.cap_calls if n == name]

    def test_closed_or_not_command_does_not_intercept(self):
        async def body(p, ctx):
            p._pipeline = PipelineFactory()
            self.assertEqual(await p.watch_command(text=f"/watch {BV}", stream_id="s1", group_id="999"), (False, "未开放的聊天", False))
            self.assertEqual(await p.watch_command(text=f"帮我 /watch {BV}", stream_id="s1", group_id="123"), (False, None, False))
            await self.settle(p)
            self.assertEqual(ctx.cap_calls, [])
            self.assertEqual(p._pipeline.made, [])

        self._with_plugin(body)

    def test_disabled_by_config(self):
        async def body(p, ctx):
            self.assertEqual(await p.watch_command(text="/watch", stream_id="s1", group_id="123"), (False, None, False))

        self._with_plugin(body, command={"enabled": False})

    def test_help(self):
        async def body(p, ctx):
            self.assertEqual(await p.watch_command(text="/watch 帮助", stream_id="s1", group_id="123"), (True, None, True))
            await self.settle(p)
            texts = self.sent(ctx, "send.text")
            self.assertEqual(len(texts), 1)
            self.assertIn("/watch 用法", texts[0]["text"])

        self._with_plugin(body)

    def test_success_forward_and_remember(self):
        async def body(p, ctx):
            p._pipeline = PipelineFactory(delay=0.05)
            r = await p.watch_command(text=f"/watch {BV} 猫叫什么", stream_id="s1", group_id="123")
            self.assertEqual(r, (True, None, True))
            await self.settle(p)
            made = p._pipeline.made
            self.assertEqual([fp.style for fp in made], ["detail"])
            self.assertEqual(made[0].calls, [(BV_KEY, "猫叫什么")])
            texts = [kw["text"] for kw in self.sent(ctx, "send.text")]
            self.assertEqual(len(texts), 1)
            self.assertIn("收到，开始看", texts[0])
            fwd = self.sent(ctx, "send.forward")
            self.assertEqual(len(fwd), 1)
            self.assertEqual(fwd[0]["stream_id"], "s1")
            nodes = fwd[0]["messages"]
            self.assertIn("【视频详解】《测试视频》", nodes[0]["segments"][0]["content"])
            self.assertTrue(any("【概述】" in n["segments"][0]["content"] for n in nodes))
            # 记进上下文，但不唤醒 planner
            self.assertEqual(len(ctx.maisaka.appended), 1)
            self.assertTrue(ctx.maisaka.appended[0][1][0]["data"].startswith("[视频详解·已发到群里]"))
            self.assertEqual(ctx.maisaka.triggered, [])

        self._with_plugin(body)

    def test_detail_cache_hit_and_shared_with_tool(self):
        async def body(p, ctx):
            p._pipeline = PipelineFactory()
            rec = {"platform": "bilibili", "title": "缓存标题", "canonical_url": BV + "/", "tier": "full", "summary": "【概述】\n缓存的详细解读", "question": ""}
            await p._cache.put(BV_KEY + "#detail-standard", rec)
            await p.watch_command(text=f"/watch {BV}", stream_id="s1", group_id="123")
            await self.settle(p)
            self.assertEqual(p._pipeline.made, [])
            self.assertEqual(self.sent(ctx, "send.text"), [])  # 命中缓存：不发「开始看」
            nodes = self.sent(ctx, "send.forward")[0]["messages"]
            self.assertIn("之前看过", nodes[0]["segments"][0]["content"])
            # planner 的工具也能用详细版缓存
            r = await p.watch_video(url=BV, stream_id="s1", group_id="123")
            self.assertTrue(r["success"])
            self.assertIn("缓存的详细解读", r["content"])
            self.assertEqual(p._pipeline.made, [])
            # 换了问题：重新看
            await p.watch_command(text=f"/watch {BV} 新问题", stream_id="s1", group_id="123")
            await self.settle(p)
            self.assertEqual(len(p._pipeline.made), 1)
            self.assertEqual(p._pipeline.made[0].level, "standard")

        self._with_plugin(body)

    def test_level_override(self):
        async def body(p, ctx):
            p._pipeline = PipelineFactory()
            old = {"platform": "bilibili", "title": "旧的详细版", "canonical_url": BV + "/", "tier": "full", "summary": "【概述】\n旧的长解读", "question": ""}
            await p._cache.put(BV_KEY + "#detail", old)  # 之前的详细版 = 详尽档
            await p.watch_command(text=f"/watch 详 {BV}", stream_id="s1", group_id="123")
            await self.settle(p)
            self.assertEqual(p._pipeline.made, [])  # 详尽档命中旧缓存
            await p.watch_command(text=f"/watch 简 {BV}", stream_id="s1", group_id="123")
            await self.settle(p)
            self.assertEqual([(m.style, m.level) for m in p._pipeline.made], [("detail", "brief")])
            self.assertEqual(p._pipeline.made[0].calls[0], (BV_KEY, ""))  # 档位词不算提问
            # 「简单说说」不是档位词：整句当提问，按配置的档位
            await p.watch_command(text=f"/watch {BV} 简单说说", stream_id="s1", group_id="123")
            await self.settle(p)
            self.assertEqual(p._pipeline.made[-1].level, "full")
            self.assertEqual(p._pipeline.made[-1].calls[0], (BV_KEY, "简单说说"))

        self._with_plugin(body, command={"detail_level": "full", "remember_in_context": False})

    def test_failure_message(self):
        async def body(p, ctx):
            p._pipeline = PipelineFactory(ok=False)
            await p.watch_command(text=f"/watch {BV}", stream_id="s1", group_id="123")
            await self.settle(p)
            texts = [kw["text"] for kw in self.sent(ctx, "send.text")]
            self.assertEqual(texts[-1], "没能看成《测试视频》：这是直播。")
            self.assertEqual(self.sent(ctx, "send.forward"), [])
            self.assertEqual(ctx.maisaka.appended, [])

        self._with_plugin(body)

    def test_forward_fails_falls_back_to_text(self):
        async def body(p, ctx):
            p._pipeline = PipelineFactory()
            await p.watch_command(text=f"/watch {BV}", stream_id="s1", group_id="123")
            await self.settle(p)
            texts = [kw["text"] for kw in self.sent(ctx, "send.text")]
            self.assertEqual(len(self.sent(ctx, "send.forward")), 1)
            self.assertTrue(any(t.startswith("【视频详解】") for t in texts), texts)
            self.assertIn("文字", ctx.maisaka.appended[0][1][0]["data"])

        self._with_plugin(body, caps={"send.forward": False})

    def test_forward_timeout_does_not_duplicate(self):
        async def body(p, ctx):
            p._pipeline = PipelineFactory()
            await p.watch_command(text=f"/watch {BV}", stream_id="s1", group_id="123")
            await self.settle(p)
            texts = [kw["text"] for kw in self.sent(ctx, "send.text")]
            self.assertFalse(any(t.startswith("【视频详解】") for t in texts), texts)
            self.assertEqual(ctx.maisaka.appended, [])

        self._with_plugin(body, caps={"send.forward": TimeoutError("[E_TIMEOUT] cap.call 超时")})

    def test_image_mode_and_fallback(self):
        async def body(p, ctx):
            p._pipeline = PipelineFactory()
            await p.watch_command(text=f"/watch {BV}", stream_id="s1", group_id="123")
            await self.settle(p)
            render = self.sent(ctx, "render.html2png")
            self.assertEqual(len(render), 1)
            self.assertEqual(render[0]["selector"], "#card")
            self.assertFalse(render[0]["allow_network"])
            self.assertIn("测试视频", render[0]["html"])
            self.assertEqual(self.sent(ctx, "send.image")[0]["image_base64"], "UE5H")
            self.assertEqual(self.sent(ctx, "send.forward"), [])

        self._with_plugin(
            body,
            command={"output": "image"},
            caps={"render.html2png": {"success": True, "result": {"image_base64": "UE5H", "mime_type": "image/png"}}},
        )

        async def body2(p, ctx):
            p._pipeline = PipelineFactory()
            await p.watch_command(text=f"/watch {BV}", stream_id="s1", group_id="123")
            await self.settle(p)
            self.assertEqual(self.sent(ctx, "send.image"), [])
            self.assertEqual(len(self.sent(ctx, "send.forward")), 1)  # 渲染失败回落合并转发

        self._with_plugin(
            body2, command={"output": "image"}, caps={"render.html2png": {"success": False, "error": "no browser"}}
        )

    def test_reply_to_card(self):
        card = {"meta": {"news": {"title": "卡片标题", "jumpUrl": "https://www.youtube.com/watch?v=jNQXAC9IVRw"}}}
        msgs = {"-5": {"message_info": {"additional_config": {"platform_card_payloads": [{"payload": json.dumps(card)}]}}}}
        message = FakeMessage(by_id=msgs)
        cmd_msg = {
            "processed_plain_text": "[回复了张三的消息: [小程序]] /watch",
            "raw_message": [{"type": "reply", "data": {"target_message_id": "-5"}}, {"type": "text", "data": "/watch"}],
        }

        async def body(p, ctx):
            p._pipeline = PipelineFactory()
            r = await p.watch_command(text=cmd_msg["processed_plain_text"], stream_id="s1", group_id="123", message=cmd_msg)
            self.assertEqual(r, (True, None, True))
            await self.settle(p)
            self.assertEqual(p._pipeline.made[0].calls[0][0], "youtube:jNQXAC9IVRw:p1")
            self.assertIn(("get_by_id", "-5", "s1"), message.calls)

        self._with_plugin(body, message=message)

    def test_nothing_found_and_rate_limit(self):
        async def body(p, ctx):
            p._pipeline = PipelineFactory()
            await p.watch_command(text="/watch", stream_id="s1", group_id="123")
            await self.settle(p)
            self.assertIn("没能确定要看哪个视频", self.sent(ctx, "send.text")[-1]["text"])
            await p.watch_command(text=f"/watch {BV}", stream_id="s1", group_id="123")
            await self.settle(p)
            await p.watch_command(text="/watch https://www.youtube.com/watch?v=jNQXAC9IVRw", stream_id="s1", group_id="123")
            await self.settle(p)
            self.assertIn("秒后", self.sent(ctx, "send.text")[-1]["text"])
            self.assertEqual(len(p._pipeline.made), 1)

        self._with_plugin(body, cooldown=60)


class HookTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="vu-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_hide_for_unknown_and_disallowed(self):
        streams = [
            {"session_id": "allowed", "group_id": "123", "is_group_session": True},
            {"session_id": "other", "group_id": "999", "is_group_session": True},
        ]
        tools = [{"type": "function", "function": {"name": "watch_video"}}, {"type": "function", "function": {"name": "reply"}}]

        async def go():
            p, ctx = make_plugin(self.tmp, streams=streams)
            await p.on_load()
            try:
                await asyncio.sleep(0.05)  # 后台刷新会话映射
                kw = {"session_id": "allowed", "tool_definitions": list(tools), "messages": ["m"]}
                self.assertIsNone(await p.tool_scope_hook(**kw))
                for sid in ("other", "unknown"):
                    out = await p.tool_scope_hook(session_id=sid, tool_definitions=list(tools), messages=["m"])
                    self.assertEqual(out["action"], "continue")
                    mk = out["modified_kwargs"]
                    self.assertEqual([t["function"]["name"] for t in mk["tool_definitions"]], ["reply"])
                    self.assertEqual(mk["messages"], ["m"])  # 其它参数原样保留
                    self.assertEqual(mk["session_id"], sid)
                # 列表里没有 watch_video：不改动
                self.assertIsNone(await p.tool_scope_hook(session_id="other", tool_definitions=[tools[1]]))
            finally:
                await p.on_unload()

        run(go())


if __name__ == "__main__":
    unittest.main()
