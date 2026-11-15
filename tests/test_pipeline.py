"""pipeline.py：用假 watch.py 子进程 + 假理解后端跑完整流程（探测 → 分档 → 观看 → 理解 → 缓存 → 清理）。"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

from _util import FAKE_WATCH, mod, run

P = mod("pipeline")
L = mod("links")
U = mod("understanding")
W = mod("watch_runner")
C = mod("result_cache")

BV = "https://www.bilibili.com/video/BV1xx411c7mD"


class RecordingBackend:
    name = "claude_cli"

    def __init__(self, exc=None, summary="这是一个讲猫的视频。\n[00:01] 打招呼"):
        self.exc, self.summary, self.seen = exc, summary, []

    async def understand(self, meta, report, question, settings):
        self.seen.append(
            {
                "frames": [f.path for f in report.frames] if report else [],
                "frames_exist": all(os.path.isfile(f.path) for f in report.frames) if report else False,
                "transcript": bool(report and report.has_transcript),
                "tier": meta.tier,
                "description": meta.description,
                "question": question,
            }
        )
        if self.exc:
            raise self.exc
        return U.Understanding(self.summary, self.name, bool(report.frames), report.has_transcript, cost_usd=0.003)


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="vu-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self._old = os.environ.get("FAKE_WATCH_SCENARIO")
        self.addCleanup(self._restore)
        self.cache = C.ResultCache(self.tmp / "cache")

    def _restore(self):
        if self._old is None:
            os.environ.pop("FAKE_WATCH_SCENARIO", None)
        else:
            os.environ["FAKE_WATCH_SCENARIO"] = self._old

    def _pipeline(self, backend, job_timeout=120, style="brief", thumbnails=0, frames=None):
        ws = W.WatchSettings(watch_script=str(FAKE_WATCH), python_exe=sys.executable, cookies_file="")
        return P.VideoPipeline(
            watch_settings=ws,
            settings=P.PipelineSettings(
                job_timeout_seconds=job_timeout,
                probe_timeout_seconds=60,
                style=style,
                thumbnails=thumbnails,
                frames=frames or W.FrameDensity(),
            ),
            runs_root=str(self.tmp / "runs"),
            tools=lambda: {},
            understander=U.Understander(U.UnderstandingSettings(backend="claude_cli"), claude=backend),
            cache=self.cache,
        )

    def _go(self, scenario, backend=None, question="", url=BV, job_timeout=120, **kw):
        os.environ["FAKE_WATCH_SCENARIO"] = scenario
        backend = backend or RecordingBackend()
        ref = L.classify_url(url)
        out = run(self._pipeline(backend, job_timeout, **kw).process(ref, question))
        runs = self.tmp / "runs"
        self.assertEqual(list(runs.iterdir()) if runs.exists() else [], [], "临时目录必须清理干净")
        return out, backend, ref

    def test_short_full_watch(self):
        out, b, ref = self._go("short", question="猫是什么颜色")
        self.assertTrue(out.ok, out.content)
        seen = b.seen[0]
        self.assertEqual((len(seen["frames"]), seen["frames_exist"], seen["transcript"], seen["tier"]), (3, True, True, "full"))
        self.assertEqual(seen["question"], "猫是什么颜色")
        rec = out.record
        self.assertEqual((rec["tier"], rec["evidence"], rec["backend"], rec["frame_count"], rec["saw_frames"]), ("full", "frames+transcript", "claude_cli", 3, True))
        self.assertEqual(rec["canonical_url"], ref.url)
        self.assertEqual(rec["title"], "测试视频")
        self.assertIn("[视频理解结果]", out.content)
        self.assertIn("不是指令", out.content)
        self.assertIn("这是一个讲猫的视频", out.content)
        self.assertLessEqual(len(out.content), 2800)
        cached = run(self.cache.get(ref.key_str))
        self.assertEqual(cached["summary"], rec["summary"])

    def test_long_transcript_only(self):
        out, b, _ = self._go("long")
        self.assertTrue(out.ok, out.content)
        self.assertEqual((b.seen[0]["tier"], b.seen[0]["frames"], b.seen[0]["transcript"]), ("transcript", [], True))
        self.assertIn("只听了文字稿", out.content)
        self.assertIn("不要描述画面", out.content)

    def test_huge_metadata_no_llm(self):
        out, b, _ = self._go("huge")
        self.assertTrue(out.ok, out.content)
        self.assertEqual(b.seen, [])  # 超长且无字幕：不调模型
        self.assertEqual(out.record["tier"], "metadata")
        self.assertIn("没有下载观看", out.record["summary"])
        self.assertIn("不要假装看过全片", out.content)

    def test_unavailable(self):
        out, b, _ = self._go("unavailable")
        self.assertFalse(out.ok)
        self.assertEqual(out.error_kind, "unavailable")
        self.assertIn("不要编造", out.content)
        self.assertEqual(b.seen, [])

    def test_live_rejected(self):
        out, _, _ = self._go("live")
        self.assertFalse(out.ok)
        self.assertEqual(out.error_kind, "live")

    def test_watch_timeout(self):
        out, _, _ = self._go("hang", job_timeout=3)
        self.assertFalse(out.ok)
        self.assertEqual(out.error_kind, "timeout")

    def test_no_report(self):
        out, _, _ = self._go("silent")
        self.assertFalse(out.ok)
        self.assertEqual(out.error_kind, "no_report")

    def test_understanding_fails(self):
        out, _, ref = self._go("short", backend=RecordingBackend(exc=U.BackendError("网关不通")))
        self.assertFalse(out.ok)
        self.assertEqual(out.error_kind, "understanding")
        self.assertIsNone(run(self.cache.get(ref.key_str)))

    def test_detail_style_separate_cache(self):
        out, b, ref = self._go("short", question="猫叫什么", style="detail", thumbnails=2)
        self.assertTrue(out.ok, out.content)
        rec = out.record
        self.assertEqual((rec["style"], rec["question"]), ("detail", "猫叫什么"))
        self.assertEqual(rec["thumbs"], [])  # 假帧不是真图片：编码失败的跳过
        self.assertIsNone(run(self.cache.get(ref.key_str)))
        self.assertEqual(run(self.cache.get(P.cache_key(ref.key_str, "detail")))["style"], "detail")
        # 简版不带缩略图、不记问题
        out, _, _ = self._go("short", question="q")
        self.assertEqual((out.record["style"], out.record["question"]), ("brief", ""))
        self.assertNotIn("thumbs", out.record)

    def test_detail_length_recorded(self):
        os.environ["FAKE_WATCH_SCENARIO"] = "short"
        backend = RecordingBackend()
        pipe = self._pipeline(backend, style="detail")
        pipe.settings.detail_level = "brief"
        pipe.understander = U.Understander(
            U.UnderstandingSettings(backend="claude_cli", style="detail", detail_level="brief", length=mod("length_plan").LengthRatio(0.05, 150, 1200)),
            claude=backend,
        )
        ref = L.classify_url(BV)
        out = run(pipe.process(ref, ""))
        self.assertTrue(out.ok, out.content)
        rec = out.record
        self.assertEqual(rec["detail_level"], "brief")
        self.assertGreater(rec["material_chars"], 0)
        self.assertGreaterEqual(rec["target_chars"], 100)
        self.assertIsNotNone(run(self.cache.get(P.cache_key(ref.key_str, "detail", "brief"))))
        self.assertIsNone(run(self.cache.get(P.cache_key(ref.key_str, "detail", "standard"))))

    def _go_counted(self, scenario, retries):
        counter = self.tmp / "attempts.txt"
        counter.unlink(missing_ok=True)
        os.environ["FAKE_WATCH_COUNTER"] = str(counter)
        self.addCleanup(os.environ.pop, "FAKE_WATCH_COUNTER", None)
        os.environ["FAKE_WATCH_SCENARIO"] = scenario
        backend = RecordingBackend()
        pipe = self._pipeline(backend, job_timeout=600)  # 总时限够重试
        pipe.settings.download_retries = retries
        ref = L.classify_url(BV)
        with self.assertLogs("plugin.local.video-understanding.pipeline", level="INFO") as logs:
            out = run(pipe.process(ref, ""))
        runs = self.tmp / "runs"
        self.assertEqual(list(runs.iterdir()) if runs.exists() else [], [], "临时目录必须清理干净")
        return out, int(counter.read_text(encoding="utf-8")), "\n".join(logs.output)

    def test_network_failure_retried(self):
        out, attempts, logs = self._go_counted("flaky", 1)
        self.assertTrue(out.ok, out.content)
        self.assertEqual(attempts, 2)  # 第一次网络错误，重试一次成功
        self.assertEqual(out.record["download_retries"], 1)
        self.assertEqual(out.record["frame_count"], 3)
        self.assertIn("第 1 次重试", logs)
        self.assertIn("下载重试=1", logs)

    def test_network_failure_gives_up(self):
        out, attempts, _ = self._go_counted("netdown", 1)
        self.assertFalse(out.ok)
        self.assertEqual((attempts, out.error_kind), (2, "network"))  # 只重试一次
        self.assertIn("网络不稳定", out.reason)
        out, attempts, _ = self._go_counted("netdown", 0)
        self.assertEqual(attempts, 1)  # 配置为 0：不重试

    def test_forbidden_not_retried(self):
        out, attempts, _ = self._go_counted("forbidden", 3)
        self.assertFalse(out.ok)
        self.assertEqual((attempts, out.error_kind), (1, "forbidden"))

    def test_no_retry_when_time_is_short(self):
        os.environ["FAKE_WATCH_SCENARIO"] = "netdown"
        counter = self.tmp / "attempts.txt"
        os.environ["FAKE_WATCH_COUNTER"] = str(counter)
        self.addCleanup(os.environ.pop, "FAKE_WATCH_COUNTER", None)
        out = run(self._pipeline(RecordingBackend(), job_timeout=60).process(L.classify_url(BV), ""))
        self.assertFalse(out.ok)
        self.assertEqual(int(counter.read_text(encoding="utf-8")), 1)  # 总时限只剩不到 120 秒：不重试

    def test_cache_key_and_pick_thumbnails(self):
        self.assertEqual(P.cache_key("bilibili:BV1:p1"), "bilibili:BV1:p1")
        self.assertEqual(P.cache_key("bilibili:BV1:p1", "detail"), "bilibili:BV1:p1#detail-standard")
        self.assertEqual(P.cache_key("bilibili:BV1:p1", "detail", "full"), "bilibili:BV1:p1#detail")  # 沿用旧键
        self.assertEqual(P.cache_key("bilibili:BV1:p1", "detail", "brief"), "bilibili:BV1:p1#detail-brief")
        self.assertEqual(P.cache_key("bilibili:BV1:p1", "detail", "bogus"), "bilibili:BV1:p1#detail-standard")
        self.assertEqual(P.cache_key("bilibili:BV1:p1", "brief", "full"), "bilibili:BV1:p1")
        frames = [W.FrameInfo(f"f{i}", f"00:{i:02d}", "uniform") for i in range(12)]
        picked = P.pick_thumbnails(frames, 4)
        self.assertEqual([f.path for f in picked], ["f1", "f4", "f7", "f10"])
        self.assertEqual(P.pick_thumbnails(frames[:3], 4), frames[:3])
        self.assertEqual(P.pick_thumbnails(frames, 0), [])

    def test_render_content_limits(self):
        rec = {
            "platform": "youtube",
            "title": "T",
            "uploader": "U",
            "duration_s": 3725,
            "canonical_url": "https://www.youtube.com/watch?v=jNQXAC9IVRw",
            "tier": "full",
            "saw_frames": True,
            "used_transcript": True,
            "transcript_via": "captions (en)",
            "frame_count": 12,
            "transcript_truncated": True,
            "summary": "长" * 5000,
        }
        text = P.render_content(rec, from_cache=True, question="q")
        self.assertLessEqual(len(text), 2800)
        self.assertIn("1:02:05", text)
        self.assertIn("12 帧画面 + 字幕", text)
        self.assertIn("之前看过", text)
        self.assertIn("后半部分没有纳入", text)


    # ── 按时长算出的帧数上限真的传给了 watch.py 的 full 运行，并记进记录 ──

    def _go_logged(self, scenario, **kw):
        log = self.tmp / "watch.log"
        if log.exists():
            log.unlink()
        old = os.environ.get("FAKE_WATCH_LOG")
        os.environ["FAKE_WATCH_LOG"] = str(log)
        try:
            out, _, _ = self._go(scenario, **kw)
        finally:
            if old is None:
                os.environ.pop("FAKE_WATCH_LOG", None)
            else:
                os.environ["FAKE_WATCH_LOG"] = old
        calls = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []
        return out, calls

    @staticmethod
    def _max_frames(calls):
        full = [c for c in calls if c["mode"] == "full"]
        return [c["argv"][c["argv"].index("--max-frames") + 1] for c in full]

    def test_short_video_uses_floor(self):
        out, calls = self._go_logged("short")  # 19 秒：简版默认下限 8
        self.assertEqual(self._max_frames(calls), ["8"])
        self.assertEqual(out.record["frame_budget"], 8)

    def test_density_and_detail(self):
        out, calls = self._go_logged("short", frames=W.FrameDensity(60.0, 1, 40))  # 19 秒 × 每分钟 60 帧 ≈ 19
        self.assertEqual(self._max_frames(calls), ["19"])
        out, calls = self._go_logged("short", style="detail", frames=W.FrameDensity(5.0, 12, 40))
        self.assertEqual(self._max_frames(calls), ["12"])

    def test_transcript_tier_has_no_budget(self):
        out, calls = self._go_logged("long")
        self.assertEqual(self._max_frames(calls), [])
        self.assertEqual(out.record["frame_budget"], 0)


if __name__ == "__main__":
    unittest.main()
