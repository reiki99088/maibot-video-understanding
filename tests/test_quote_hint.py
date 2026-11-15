"""引用提示：quote_hint 纯函数 + before_request 钩子里的查询、缓存、超时与开放范围（假 ctx，不联网）。"""

from __future__ import annotations

import asyncio
import copy
import dataclasses
import shutil
import tempfile
import time
import unittest
from pathlib import Path

from _util import mod, run
from test_plugin import BV, M, FakeMessage, make_plugin

Q = mod("quote_hint")
L = mod("links")

STREAMS = [
    {"session_id": "allowed", "group_id": "123", "is_group_session": True},
    {"session_id": "other", "group_id": "999", "is_group_session": True},
]
TOOLS = [{"type": "function", "function": {"name": "watch_video"}}, {"type": "function", "function": {"name": "reply"}}]


def uitem(mid, body, quote=None, user="A"):
    attrs = f'msg_id="{mid}"' + (f' quote="{quote}"' if quote else "") + f' time="12:00:00" user="{user}"'
    return {
        "item_type": "UserMessageItem",
        "meta": {"item_id": f"i{mid}", "logical_turn_id": "t1", "timestamp": "2026-11-15T12:00:00"},
        "parts": [{"type": "text", "text": f"<message {attrs}>\n{body}"}],
    }


def aitem(text):
    return {"item_type": "AssistantMessageItem", "meta": {"item_id": "a"}, "parts": [{"type": "text", "text": text}]}


def texts(item):
    return [p["text"] for p in item["parts"] if p.get("type") == "text"]


class PureFunctions(unittest.TestCase):
    def test_quote_targets(self):
        items = [
            uitem("1", "早"),
            uitem("2", "@麦麦 这个真得看", quote="-77"),
            aitem('<message msg_id="9" quote="5">'),  # 不是用户消息
            uitem("3", '正文里写 <message quote="8"> 不算'),
            uitem("4", "两条", quote="11,12,13"),
            uitem("5", "坏编号", quote="a b,<x>"),
        ]
        self.assertEqual(Q.quote_targets(items), [(4, ["11", "12"]), (1, ["-77"])])
        self.assertEqual(Q.quote_targets(items, max_items=1), [(4, ["11", "12"])])
        self.assertEqual(Q.quote_targets([]), [])
        self.assertEqual(Q.quote_targets([{"item_type": "UserMessageItem", "parts": [{"type": "image"}]}, None]), [])

    def test_hint_for(self):
        ref = dataclasses.replace(L.extract_video_links(BV)[0], title_hint='标题<含>"奇怪"字符\n第二行' + "长" * 80)
        h = Q.hint_for("-77", [ref])
        self.assertTrue(h.startswith("\n" + Q.HINT_MARK))
        self.assertIn("msg_id=-77", h)
        self.assertIn("msg_id 填 -77", h)
        self.assertIn("B站视频《标题 含 奇怪 字符 第二行", h)
        self.assertIn("BV1xx411c7mD", h)
        self.assertNotIn("<含>", h)
        self.assertNotIn("\n第二行", h)
        self.assertIn("…", h)  # 标题截断
        two = Q.hint_for("5", [ref, L.extract_video_links("https://youtu.be/jNQXAC9IVRw")[0]])
        self.assertIn("等 2 个视频", two)
        live = L.extract_video_links("https://live.bilibili.com/123", include_unsupported=True)
        self.assertEqual(Q.hint_for("5", live), "")
        self.assertEqual(Q.hint_for("5", []), "")

    def test_apply_hints(self):
        items = [uitem("1", "a"), uitem("2", "b", quote="1")]
        before = copy.deepcopy(items)
        out, n = Q.apply_hints(items, {1: ["\n" + Q.HINT_MARK + " x"], 5: ["y"], 0: [""]})
        self.assertEqual(n, 1)
        self.assertEqual(items, before)  # 原列表不被改动
        self.assertIs(out[0], items[0])  # 没改的原样复用（宿主据此保留它的缓存）
        self.assertEqual(texts(out[1])[-1], "\n" + Q.HINT_MARK + " x")
        self.assertEqual(out[1]["meta"], items[1]["meta"])
        again, n2 = Q.apply_hints(out, {1: ["\n" + Q.HINT_MARK + " x"]})
        self.assertEqual(n2, 0)  # 已经带提示的不重复加
        self.assertEqual(len(texts(again[1])), 2)
        self.assertEqual(Q.apply_hints(items, {}), (items, 0))


class SlowMessage(FakeMessage):
    def __init__(self, delay, **kw):
        super().__init__(**kw)
        self.delay = delay

    async def get_by_id(self, message_id, *, chat_id="", **kw):
        self.calls.append(("get_by_id", message_id, chat_id))
        await asyncio.sleep(self.delay)
        return self.by_id.get(message_id)


class HookQuoteHints(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="vu-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def _go(self, body, message):
        async def go():
            p, ctx = make_plugin(self.tmp, streams=STREAMS, message=message)
            await p.on_load()
            try:
                await asyncio.sleep(0.05)  # 后台刷新会话映射
                await body(p, ctx)
            finally:
                await p.on_unload()

        run(go())

    @staticmethod
    def kw(items, sid="allowed", tools=TOOLS):
        return {"session_id": sid, "items": items, "item_schema_version": 1, "tool_definitions": list(tools), "selected_history_count": 3}

    def test_adds_hint_and_caches(self):
        msg = FakeMessage(by_id={"-77": {"processed_plain_text": f"看这个 {BV}"}, "50": {"processed_plain_text": "没视频"}})
        items = [uitem("1", "早"), uitem("2", "@麦麦 这个真得看宝贝", quote="-77"), uitem("3", "嗯", quote="50")]

        async def body(p, ctx):
            out = await p.tool_scope_hook(**self.kw(items))
            self.assertEqual(out["action"], "continue")
            mk = out["modified_kwargs"]
            self.assertEqual(mk["tool_definitions"], TOOLS)  # 开放的会话不隐藏工具
            self.assertEqual(mk["item_schema_version"], 1)
            self.assertEqual(mk["selected_history_count"], 3)
            new = mk["items"]
            self.assertIs(new[0], items[0])
            self.assertIs(new[2], items[2])  # 被引用的消息里没视频：不动
            hint = texts(new[1])[-1]
            self.assertIn("msg_id=-77", hint)
            self.assertIn("BV1xx411c7mD", hint)
            self.assertEqual(texts(items[1]), texts(new[1])[:1])  # 原 items 没被改
            self.assertEqual(sorted(c[1] for c in msg.calls), ["-77", "50"])
            self.assertTrue(all(c[2] == "allowed" for c in msg.calls))  # 按会话查
            # 再来一次：全部命中缓存（含"没视频"的结果），不再查
            n = len(msg.calls)
            out2 = await p.tool_scope_hook(**self.kw(items))
            self.assertEqual(texts(out2["modified_kwargs"]["items"][1])[-1], hint)
            self.assertEqual(len(msg.calls), n)

        self._go(body, msg)

    def test_link_already_visible(self):
        msg = FakeMessage(by_id={"-77": {"processed_plain_text": f"看这个 {BV}?share_source=qq"}})
        items = [uitem("-77", f"看这个 {BV}"), uitem("2", "看看", quote="-77")]

        async def body(p, ctx):
            self.assertIsNone(await p.tool_scope_hook(**self.kw(items)))
            self.assertEqual(len(msg.calls), 1)

        self._go(body, msg)

    def test_not_allowed_or_no_tool(self):
        msg = FakeMessage(by_id={"-77": {"processed_plain_text": BV}})
        items = [uitem("2", "看看", quote="-77")]

        async def body(p, ctx):
            out = await p.tool_scope_hook(**self.kw(items, sid="other"))
            mk = out["modified_kwargs"]
            self.assertEqual([t["function"]["name"] for t in mk["tool_definitions"]], ["reply"])
            self.assertIs(mk["items"], items)  # 不开放的会话：不补提示
            # 开放的会话，但这次工具列表里没有 watch_video：提示没意义
            self.assertIsNone(await p.tool_scope_hook(**self.kw(items, tools=[TOOLS[1]])))
            self.assertIsNone(await p.tool_scope_hook(session_id="allowed", tool_definitions=list(TOOLS)))  # 没有 items
            self.assertEqual(msg.calls, [])

        self._go(body, msg)

    def test_limits_aliases_and_timeout(self):
        msg = SlowMessage(5.0, by_id={})
        items = [uitem(str(i), "看", quote=f"{i + 100}") for i in range(5)] + [uitem("9", "看", quote="mabc234")]

        async def body(p, ctx):
            t0 = time.monotonic()
            self.assertIsNone(await p.tool_scope_hook(**self.kw(items)))
            self.assertLess(time.monotonic() - t0, 1.3)  # 并行、各自限时：在 1.5 秒钩子时限内
            ids = [c[1] for c in msg.calls]
            self.assertEqual(len(ids), M.QUOTE_LOOKUPS_PER_REQUEST)  # 每次最多新查 3 条
            self.assertNotIn("mabc234", ids)  # 哈希别名查不了，跳过
            self.assertEqual(ids[0], "104")  # 先查最新的
            # 超时的短期内不重查，剩下没查过的轮到下一次
            msg.calls.clear()
            await p.tool_scope_hook(**self.kw(items))
            self.assertEqual(sorted(c[1] for c in msg.calls), ["100", "101"])
            # 过了重试间隔再查（且这次能查到视频）
            for k, v in list(p._quote_cache.items()):
                p._quote_cache[k] = (time.monotonic() - 1, v[1], v[2])
            msg.delay, msg.by_id = 0.0, {"104": {"processed_plain_text": BV}}
            msg.calls.clear()
            out = await p.tool_scope_hook(**self.kw(items))
            self.assertEqual(len(msg.calls), 3)
            self.assertIn("msg_id=104", texts(out["modified_kwargs"]["items"][4])[-1])

        self._go(body, msg)

    def test_rpc_error_and_cache_bound(self):
        class Boom(FakeMessage):
            async def get_by_id(self, message_id, *, chat_id="", **kw):
                self.calls.append(("get_by_id", message_id, chat_id))
                raise RuntimeError("rpc down")

        msg = Boom()
        items = [uitem("2", "看看", quote="-77")]

        async def body(p, ctx):
            self.assertIsNone(await p.tool_scope_hook(**self.kw(items)))
            self.assertIsNone(await p.tool_scope_hook(**self.kw(items)))
            self.assertEqual(len(msg.calls), 1)  # 失败后短期内不重查
            for i in range(M.QUOTE_CACHE_SIZE + 10):
                p._remember_quote(("allowed", str(i)), (0.0, "", ()))
            self.assertEqual(len(p._quote_cache), M.QUOTE_CACHE_SIZE)

        self._go(body, msg)

    def test_tool_description_mentions_quote(self):
        self.assertIn("quote", M.WATCH_VIDEO_DESCRIPTION)
        self.assertIn("msg_id", M.WATCH_VIDEO_DESCRIPTION)


if __name__ == "__main__":
    unittest.main()
