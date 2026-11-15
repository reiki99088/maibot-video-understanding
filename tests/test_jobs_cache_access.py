"""jobs.py / result_cache.py / access.py。"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path

from _util import mod, run

J = mod("jobs")
C = mod("result_cache")
A = mod("access")


def outcome(ok=True, content="结果", key="k", title="标题"):
    return J.JobOutcome(ok, content, key, title)


class JobManagerTests(unittest.TestCase):
    def test_dedupe_and_wait(self):
        async def go():
            m = J.JobManager(concurrency=1, queue_size=3)
            started = []

            async def work():
                started.append(1)
                await asyncio.sleep(0.05)
                return outcome()

            j1, new1 = m.submit("k", work)
            j2, new2 = m.submit("k", work)
            self.assertIs(j1, j2)
            self.assertEqual((new1, new2), (True, False))
            out = await m.wait(j1, 5)
            self.assertTrue(out.ok)
            self.assertEqual(len(started), 1)
            self.assertIsNone(m.get("k"))  # 完成后移出
            j3, new3 = m.submit("k", work)
            self.assertTrue(new3)
            await m.wait(j3, 5)

        run(go())

    def test_queue_full(self):
        async def go():
            m = J.JobManager(concurrency=1, queue_size=1)
            gate = asyncio.Event()

            async def work():
                await gate.wait()
                return outcome()

            m.submit("a", work)
            m.submit("b", work)
            with self.assertRaises(J.QueueFullError):
                m.submit("c", work)
            m.submit("a", work)  # 同键合并不占容量
            gate.set()
            await asyncio.sleep(0.05)
            m.submit("c", work)
            await m.shutdown()

        run(go())

    def test_concurrency_one(self):
        async def go():
            m = J.JobManager(concurrency=1, queue_size=5)
            running, peak = 0, 0

            async def work():
                nonlocal running, peak
                running += 1
                peak = max(peak, running)
                await asyncio.sleep(0.02)
                running -= 1
                return outcome()

            jobs = [m.submit(str(i), work)[0] for i in range(4)]
            await asyncio.gather(*(m.wait(j, 5) for j in jobs))
            self.assertEqual(peak, 1)

        run(go())

    def test_wait_timeout_does_not_cancel_and_subscribe_delivers(self):
        async def go():
            m = J.JobManager()
            delivered = []

            async def work():
                await asyncio.sleep(0.2)
                return outcome(content="后台结果")

            async def deliver(stream_id, out):
                delivered.append((stream_id, out.content))

            job, _ = m.submit("k", work)
            self.assertIsNone(await m.wait(job, 0.01))
            self.assertFalse(job.done)
            m.subscribe(job, "s1", deliver)
            m.subscribe(job, "s1", deliver)  # 同一流只登记一次
            m.subscribe(job, "s2", deliver)
            await m.wait(job, 5)
            await asyncio.sleep(0.05)
            self.assertEqual(sorted(delivered), [("s1", "后台结果"), ("s2", "后台结果")])
            # 已完成的任务：订阅即刻回灌
            m.subscribe(job, "s3", deliver)
            await asyncio.sleep(0.05)
            self.assertIn(("s3", "后台结果"), delivered)

        run(go())

    def test_work_exception_becomes_failure(self):
        async def go():
            m = J.JobManager()

            async def work():
                raise ValueError("boom")

            job, _ = m.submit("k", work)
            out = await m.wait(job, 5)
            self.assertFalse(out.ok)
            self.assertEqual(out.error_kind, "internal")

        run(go())

    def test_shutdown_cancels_and_notifies(self):
        async def go():
            m = J.JobManager()
            delivered = []

            async def work():
                await asyncio.sleep(30)
                return outcome()

            async def deliver(sid, out):
                delivered.append(out.error_kind)

            job, _ = m.submit("k", work)
            await asyncio.sleep(0.01)
            m.subscribe(job, "s", deliver)
            t0 = time.monotonic()
            await m.shutdown()
            self.assertLess(time.monotonic() - t0, 5)
            self.assertEqual(delivered, ["cancelled"])
            with self.assertRaises(J.QueueFullError):
                m.submit("x", work)

        run(go())


class RateLimiterTests(unittest.TestCase):
    def test_quota_and_cooldown(self):
        now = [1_700_000_000.0]
        r = J.RateLimiter(daily_quota=2, cooldown_seconds=60, clock=lambda: now[0])
        self.assertIsNone(r.check("a"))
        r.record("a")
        self.assertIn("秒后", r.check("a"))
        self.assertIsNone(r.check("b"))
        r.record("b")
        self.assertIn("上限", r.check("c"))
        now[0] += 86400  # 第二天重置
        self.assertIsNone(r.check("c"))
        self.assertEqual(r.used_today, 0)

    def test_unlimited(self):
        r = J.RateLimiter(daily_quota=0, cooldown_seconds=0)
        for _ in range(100):
            r.record("a")
        self.assertIsNone(r.check("a"))


class FakeMaisaka:
    def __init__(self, append_result=None, trigger_exc=None):
        self.appended, self.triggered = [], []
        outer = self

        class Ctx:
            async def append(self, stream_id, content, **kw):
                outer.appended.append((stream_id, content, kw))
                return append_result if append_result is not None else {"success": True}

        class Pro:
            async def trigger(self, stream_id, intent, **kw):
                if trigger_exc:
                    raise trigger_exc
                outer.triggered.append((stream_id, intent, kw))
                return {"success": True}

        self.context, self.proactive = Ctx(), Pro()


class NotifierTests(unittest.TestCase):
    def test_success(self):
        m = FakeMaisaka()
        ok = run(J.BackgroundNotifier(m).deliver("s1", outcome(content="内容" * 10)))
        self.assertTrue(ok)
        sid, content, kw = m.appended[0]
        self.assertEqual(sid, "s1")
        self.assertEqual(content[0]["type"], "text")
        self.assertTrue(content[0]["data"].startswith("[视频理解结果·后台完成]"))
        self.assertEqual(kw["source_kind"], J.SOURCE_KIND)
        self.assertEqual(kw["visible_text"], content[0]["data"])
        sid, intent, kw = m.triggered[0]
        self.assertIn("《标题》", intent)
        self.assertIn("后台完成", intent)

    def test_failure_still_wakes(self):
        m = FakeMaisaka()
        run(J.BackgroundNotifier(m).deliver("s1", outcome(ok=False, content="没看成")))
        self.assertTrue(m.appended[0][1][0]["data"].startswith("[视频理解结果·后台失败]"))
        self.assertIn("不要编造", m.triggered[0][1])

    def test_truncation(self):
        text = J.BackgroundNotifier.context_text(outcome(content="字" * 5000))
        self.assertLessEqual(len(text), J.CONTEXT_MAX_CHARS)
        self.assertTrue(text.endswith("（已截断）"))

    def test_partial_failures_reported(self):
        m = FakeMaisaka(append_result={"success": False, "error": "x"})
        self.assertFalse(run(J.BackgroundNotifier(m).deliver("s", outcome())))
        self.assertEqual(len(m.triggered), 1)  # append 失败也照样唤醒
        m2 = FakeMaisaka(trigger_exc=RuntimeError("rpc"))
        self.assertFalse(run(J.BackgroundNotifier(m2).deliver("s", outcome())))


class CacheTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="vu-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_roundtrip_and_case_sensitive_keys(self):
        c = C.ResultCache(self.tmp / "cache", ttl_days=30)
        run(c.put("youtube:AbCdEfGhIjK:p1", {"summary": "大写"}))
        run(c.put("youtube:abcdefghijk:p1", {"summary": "小写"}))
        self.assertEqual(run(c.get("youtube:AbCdEfGhIjK:p1"))["summary"], "大写")
        self.assertEqual(run(c.get("youtube:abcdefghijk:p1"))["summary"], "小写")
        self.assertIsNone(run(c.get("youtube:nope:p1")))
        self.assertEqual(len(list((self.tmp / "cache").glob("*.json"))), 2)

    def test_ttl_and_purge(self):
        c = C.ResultCache(self.tmp / "cache", ttl_days=1)
        run(c.put("old", {"summary": "x", "created_at": time.time() - 3 * 86400}))
        run(c.put("new", {"summary": "y"}))
        junk, fresh = self.tmp / "cache" / "junk.tmp", self.tmp / "cache" / "writing.tmp"
        junk.write_text("x")
        fresh.write_text("x")
        stale = time.time() - C.TMP_STALE_SECONDS - 60
        os.utime(junk, (stale, stale))
        self.assertIsNone(run(c.get("old")))
        self.assertEqual(run(c.purge()), 1)
        self.assertIsNotNone(run(c.get("new")))
        self.assertFalse(junk.exists())  # 中断留下的旧临时文件清掉
        self.assertTrue(fresh.exists())  # 可能正在写的新临时文件不动

    def test_corrupt_and_version(self):
        c = C.ResultCache(self.tmp / "cache")
        run(c.put("k", {"summary": "x"}))
        p = next((self.tmp / "cache").glob("*.json"))
        data = json.loads(p.read_text(encoding="utf-8"))
        data["version"] = 999
        p.write_text(json.dumps(data), encoding="utf-8")
        self.assertIsNone(run(c.get("k")))
        p.write_text("{bad", encoding="utf-8")
        self.assertIsNone(run(c.get("k")))
        self.assertIsNone(run(C.ResultCache(self.tmp / "missing").get("k")))

    def test_concurrent_puts_same_key(self):
        # 同一个键被多个任务同时写：每次写入用自己的临时文件，不会互相改名走或撞占用
        c = C.ResultCache(self.tmp / "cache")

        async def go():
            await asyncio.gather(*(c.put("same", {"summary": f"第{i}版"}) for i in range(16)))

        run(go())
        self.assertIn(run(c.get("same"))["summary"], {f"第{i}版" for i in range(16)})
        self.assertEqual([p.suffix for p in (self.tmp / "cache").iterdir()], [".json"])  # 没留下临时文件


class AccessTests(unittest.TestCase):
    def test_empty_whitelist_closed(self):
        a = A.AccessPolicy()
        self.assertTrue(a.closed)
        self.assertFalse(a.allowed_ids(group_id="123"))
        self.assertFalse(a.allowed_ids(group_id=""))

    def test_groups_and_private(self):
        a = A.AccessPolicy([123, " 456 "], allow_private=False)
        self.assertTrue(a.allowed_ids(group_id="123"))
        self.assertTrue(a.allowed_ids(group_id="456"))
        self.assertFalse(a.allowed_ids(group_id="789"))
        self.assertFalse(a.allowed_ids())
        a.update(["789"], True)
        self.assertFalse(a.allowed_ids(group_id="123"))
        self.assertTrue(a.allowed_ids())

    def test_sessions(self):
        a = A.AccessPolicy(["123"])
        self.assertIsNone(a.allowed_session("s-unknown"))
        n = a.learn_streams(
            [
                {"session_id": "s1", "group_id": "123", "is_group_session": True},
                {"session_id": "s2", "group_id": "999", "is_group_session": True},
                {"session_id": "s3", "group_id": "", "is_group_session": False},
                {"stream_id": "s4", "group_id": 123},
                {"no_id": 1},
                "garbage",
            ]
        )
        self.assertEqual(n, 4)
        self.assertEqual([a.allowed_session(s) for s in ("s1", "s2", "s3", "s4")], [True, False, False, True])
        a.learn("s5", group_id="123")
        self.assertTrue(a.allowed_session("s5"))
        self.assertEqual(a.learn_streams({"not": "list"}), 0)

    def test_refresh_timing(self):
        a = A.AccessPolicy(refresh_interval=300)
        self.assertTrue(a.needs_refresh())
        a.learn_streams([])
        self.assertFalse(a.needs_refresh())
        self.assertFalse(a.refresh_due_for_unknown())
        self.assertTrue(a.refresh_due_for_unknown(now=time.monotonic() + 31))

    def test_filter_tool_definitions(self):
        tools = [
            {"type": "function", "function": {"name": "watch_video"}},
            {"type": "function", "function": {"name": "reply"}},
            {"name": "watch_video"},
            "weird",
        ]
        kept, removed = A.filter_tool_definitions(tools, ["watch_video"])
        self.assertEqual(removed, 2)
        self.assertEqual([A.tool_def_name(t) for t in kept], ["reply", ""])
        self.assertEqual(A.filter_tool_definitions(None, ["watch_video"]), (None, 0))


if __name__ == "__main__":
    unittest.main()
