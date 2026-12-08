"""watch-long 接入：adaptive_runner（假 watch_adaptive.py 子进程）、钉值自检、流水线分流与回落、理解层的联系表提示词。"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

from _util import FAKE_WATCH, mod, run

A = mod("adaptive_runner")
P = mod("pipeline")
L = mod("links")
U = mod("understanding")
W = mod("watch_runner")
C = mod("result_cache")

FAKE_WA = Path(__file__).with_name("fake_watch_adaptive.py")
BV = "https://www.bilibili.com/video/BV1xx411c7mD"
META = U.VideoMeta(platform="bilibili", canonical_url=BV, title="长视频测试", duration_s=1800.0)


class EnvMixin:
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="vu-wa-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.log = self.tmp / "wa.log"
        self._saved = {k: os.environ.get(k) for k in ("FAKE_WA_SCENARIO", "FAKE_WA_LOG", "FAKE_WATCH_SCENARIO")}
        self.addCleanup(self._restore)
        os.environ["FAKE_WA_LOG"] = str(self.log)

    def _restore(self):
        for k, v in self._saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def calls(self):
        if not self.log.exists():
            return []
        return [json.loads(x) for x in self.log.read_text(encoding="utf-8").splitlines() if x.strip()]

    def settings(self, **kw):
        base = dict(script=str(FAKE_WA), python_exe=sys.executable, claude_timeout_seconds=60, job_timeout_seconds=600)
        base.update(kw)
        return A.AdaptiveSettings(**base)


class RunnerTests(EnvMixin, unittest.TestCase):
    def _run(self, scenario, cookies="C:/cookies/bili.txt", timeout=60, **kw):
        os.environ["FAKE_WA_SCENARIO"] = scenario
        run_dir = self.tmp / "run-1"
        runner = A.AdaptiveRunner(self.settings(**kw), env=W.build_watch_env([]))
        return run(runner.run(BV, run_dir, cookies_file=cookies, timeout=timeout)), run_dir

    def test_ok(self):
        res, run_dir = self._run("ok")
        rep = res.report
        self.assertEqual((res.exit_code, rep.engine, rep.title, rep.duration_s), (0, "watch-long", "长视频测试", 1800.0))
        self.assertEqual([f.t for f in rep.frames], ["00:30", "08:00", "15:30", "23:00"])
        self.assertTrue(rep.frames[1].reason.endswith("[P]"))
        self.assertEqual(rep.transcript_segments, [(1, "大家好，今天拆解相机处理器"), (1201, "这里就是 EXPEED7 的核心")])
        self.assertIn("bilibili AI", rep.transcript_via)
        self.assertEqual(rep.read_root, str(run_dir / "adaptive"))
        self.assertEqual(len(rep.contact_sheets), 1)
        sheet = rep.contact_sheets[0]
        self.assertEqual((sheet.first_index, sheet.count, sheet.start, sheet.end), (1, 4, 30.0, 1380.0))
        self.assertEqual(sorted(rep.frame_index.values()), [1, 2, 3, 4])
        self.assertEqual(res.contact_error, "")
        run_call, contact_call = self.calls()
        argv = run_call["argv"]
        self.assertEqual(argv[:2], ["run", BV])
        self.assertEqual(argv[argv.index("--profile") + 1], "review")
        self.assertEqual(argv[argv.index("--asr-fallback") + 1], "allow")
        self.assertEqual(argv[argv.index("--out") + 1], str(run_dir / "adaptive"))
        for bad in ("--reuse", "--reuse-from", "--replace", "--accept-source-gaps", "--allow-drift"):
            self.assertNotIn(bad, argv)
        self.assertEqual(run_call["cookies"], "C:/cookies/bili.txt")  # 原路径交给它，它自己复制私有副本
        self.assertEqual(run_call["tmpdir"], str(run_dir))
        self.assertEqual(contact_call["argv"], ["contact", str(run_dir / "adaptive")])  # 不带 --overwrite

    def test_youtube_no_cookie(self):
        _, _ = self._run("ok", cookies=None)
        self.assertEqual(self.calls()[0]["cookies"], "")

    def test_profile_and_asr(self):
        self._run("ok", profile="interview", asr_fallback="deny")
        argv = self.calls()[0]["argv"]
        self.assertEqual((argv[argv.index("--profile") + 1], argv[argv.index("--asr-fallback") + 1]), ("interview", "deny"))

    def test_captions_missing_still_uses_frames(self):
        res, _ = self._run("captions")
        self.assertEqual(res.exit_code, 4)
        self.assertEqual(len(res.report.frames), 4)
        self.assertFalse(res.report.has_transcript)
        self.assertEqual(res.caption_problem, "no caption track")

    def test_failures(self):
        for scenario, kind, code in (
            ("final", "adaptive_final_check", 3),
            ("refused", "adaptive_refused", 2),
            ("badframes", "adaptive_incomplete", 0),
            ("outside", "adaptive_incomplete", 0),
        ):
            with self.subTest(scenario):
                shutil.rmtree(self.tmp / "run-1", True)
                with self.assertRaises(A.AdaptiveError) as cm:
                    self._run(scenario)
                self.assertEqual((cm.exception.kind, cm.exception.exit_code), (kind, code))

    def test_timeout(self):
        with self.assertRaises(A.AdaptiveError) as cm:
            self._run("hang", timeout=2)
        self.assertEqual(cm.exception.kind, "timeout")

    def test_contact_failure_not_fatal(self):
        res, _ = self._run("nocontact")
        self.assertEqual(res.report.contact_sheets, [])
        self.assertIn("联系表失败", res.contact_error)
        self.assertEqual(len(res.report.frames), 4)

    def test_missing_script_and_existing_out(self):
        with self.assertRaises(A.AdaptiveError) as cm:
            self._run("ok", script=str(self.tmp / "nope.py"))
        self.assertEqual(cm.exception.kind, "adaptive_missing")
        (self.tmp / "run-1" / "adaptive").mkdir(parents=True)
        with self.assertRaises(A.AdaptiveError) as cm:
            self._run("ok")
        self.assertEqual(cm.exception.kind, "internal")
        self.assertEqual(self.calls(), [])

    def test_applies(self):
        s = A.AdaptiveSettings(min_minutes=10, max_minutes=120)
        self.assertFalse(s.applies(600))  # 正好 10 分钟仍用 watch
        self.assertTrue(s.applies(601))
        self.assertTrue(s.applies(7200))
        self.assertFalse(s.applies(7201))
        self.assertFalse(s.applies(None))
        self.assertFalse(A.AdaptiveSettings(enabled=False).applies(1800))

    def test_parse_json_output(self):
        self.assertEqual(A.parse_json_output('[wa] log\n{\n "a": 1\n}\n'), {"a": 1})
        self.assertEqual(A.parse_json_output("garbage"), {})
        self.assertEqual(A.parse_json_output(""), {})


class PinsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="vu-pins-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.watch_dir = self.tmp / "scripts"
        self.watch_dir.mkdir()
        for name in ("watch.py", "download.py"):
            (self.watch_dir / name).write_bytes(f"# {name}\n".encode())

    def _script(self, pins):
        body = "UPSTREAM_PINS = {" + ",\n                 ".join(f"'{k}': '{v}'" for k, v in pins.items()) + "}\n"
        p = self.tmp / "watch_adaptive.py"
        p.write_text("VERSION = 'x'\n" + body, encoding="utf-8")
        return p

    def real_pins(self):
        return {n: hashlib.sha256((self.watch_dir / n).read_bytes()).hexdigest() for n in ("watch.py", "download.py")}

    def test_read_and_check(self):
        self.assertEqual(set(A.read_upstream_pins(FAKE_WA)), {"watch.py", "download.py"})
        pins = self.real_pins()
        script = self._script(pins)
        self.assertEqual(A.read_upstream_pins(script), pins)
        self.assertEqual(A.check_upstream_pins(self.watch_dir, pins), [])
        (self.watch_dir / "download.py").write_bytes(b"changed")
        bad = A.check_upstream_pins(self.watch_dir, pins)
        self.assertEqual(len(bad), 1)
        self.assertIn("download.py", bad[0])

    def test_self_check(self):
        watch_py = self.watch_dir / "watch.py"
        s = A.AdaptiveSettings(script=str(self._script(self.real_pins())), python_exe=sys.executable)
        self.assertEqual(A.adaptive_self_check(s, watch_py), [])
        (self.watch_dir / "watch.py").write_bytes(b"upstream update")
        issues = A.adaptive_self_check(s, watch_py)
        self.assertEqual([lvl for lvl, _ in issues], ["warning"])
        self.assertIn("重打补丁", issues[0][1])
        s.python_exe = str(self.tmp / "no-python.exe")
        self.assertTrue(any("Python" in m for _, m in A.adaptive_self_check(s, watch_py)))
        s.script = str(self.tmp / "nope.py")
        self.assertIn("找不到 watch-long 脚本", A.adaptive_self_check(s, watch_py)[0][1])
        s.enabled = False
        self.assertEqual(A.adaptive_self_check(s, watch_py), [])


class Recorder:
    name = "claude_cli"

    def __init__(self):
        self.seen = []

    async def understand(self, meta, report, question, settings):
        self.seen.append({"engine": report.engine, "frames": len(report.frames), "sheets": len(report.contact_sheets),
                          "tier": meta.tier, "transcript": report.has_transcript,
                          "frames_exist": all(os.path.isfile(f.path) for f in report.frames)})
        return U.Understanding("【概述】长视频", self.name, bool(report.frames), report.has_transcript, cost_usd=1.2,
                               notes=["claude model=opus turns=9"])


class PipelineRoutingTests(EnvMixin, unittest.TestCase):
    def _go(self, watch_scenario, wa_scenario="ok", style=U.STYLE_DETAIL, adaptive=True):
        os.environ["FAKE_WATCH_SCENARIO"] = watch_scenario
        os.environ["FAKE_WA_SCENARIO"] = wa_scenario
        backend = Recorder()
        ws = W.WatchSettings(watch_script=str(FAKE_WATCH), python_exe=sys.executable, cookies_file="")
        pipe = P.VideoPipeline(
            watch_settings=ws,
            settings=P.PipelineSettings(job_timeout_seconds=120, probe_timeout_seconds=60, style=style,
                                        adaptive=self.settings() if adaptive else None),
            runs_root=str(self.tmp / "runs"),
            tools=lambda: {},
            understander=U.Understander(U.UnderstandingSettings(backend="claude_cli", style=style), claude=backend),
            cache=C.ResultCache(self.tmp / "cache"),
        )
        out = run(pipe.process(L.classify_url(BV)))
        runs = self.tmp / "runs"
        self.assertEqual(list(runs.iterdir()) if runs.exists() else [], [], "临时目录（含 watch-long 输出）必须清理干净")
        return out, backend

    def test_long_detail_uses_watch_long(self):
        out, b = self._go("long")
        self.assertTrue(out.ok, out.content)
        self.assertEqual(b.seen, [{"engine": "watch-long", "frames": 4, "sheets": 1, "tier": "adaptive",
                                   "transcript": True, "frames_exist": True}])
        rec = out.record
        self.assertEqual((rec["tier"], rec["engine"], rec["frame_count"], rec["contact_sheets"]), ("adaptive", "watch-long", 4, 1))
        self.assertEqual(rec["adaptive"]["profile"], "review")
        self.assertIn("B站 AI 字幕", P._evidence_label(rec))
        self.assertIn("自适应抽帧", P.render_content(rec))
        self.assertEqual(len(self.calls()), 2)  # run + contact

    def test_watch_long_failure_falls_back_to_watch(self):
        out, b = self._go("long", wa_scenario="final")
        self.assertTrue(out.ok, out.content)
        self.assertEqual((b.seen[0]["engine"], b.seen[0]["tier"]), ("watch", "transcript"))
        self.assertEqual(out.record["engine"], "watch")
        self.assertTrue(any("watch-long 没跑成" in n for n in out.record["engine_notes"]))

    def test_captions_missing_noted(self):
        out, b = self._go("long", wa_scenario="captions")
        self.assertTrue(out.ok)
        self.assertEqual((b.seen[0]["engine"], b.seen[0]["transcript"]), ("watch-long", False))
        self.assertTrue(any("没拿到字幕" in n for n in out.record["engine_notes"]))

    def test_brief_and_short_stay_on_watch(self):
        out, b = self._go("long", style=U.STYLE_BRIEF, adaptive=False)
        self.assertEqual(b.seen[0]["engine"], "watch")
        out, b = self._go("short")
        self.assertEqual((b.seen[0]["engine"], b.seen[0]["tier"]), ("watch", "full"))
        self.assertEqual(self.calls(), [])  # 都没调 watch-long


def make_long_report(root: Path, n=4, sheets=True) -> W.WatchReport:
    (root / "frames").mkdir(parents=True, exist_ok=True)
    rep = W.WatchReport(source=BV, title="长视频测试", duration_s=1800.0)
    for i in range(n):
        p = root / "frames" / f"a{i:03d}.jpg"
        p.write_bytes(b"x")
        rep.frames.append(W.FrameInfo(str(p), f"{i:02d}:00", "change" + (" [P]" if i == 1 else "")))
    rep.transcript_segments = [(1, "开场"), (1700, "结尾")]
    rep.transcript_via = "captions (zh, automatic, bilibili AI ai-zh)"
    rep.engine, rep.read_root = "watch-long", str(root)
    if sheets:
        (root / "contact" / "full").mkdir(parents=True, exist_ok=True)
        sp = root / "contact" / "full" / "sheet_01.jpg"
        sp.write_bytes(b"x")
        rep.contact_sheets = [A.ContactSheet(str(sp), 0.0, 1500.0, 1, n)]
        rep.frame_index = {os.path.normcase(os.path.abspath(f.path)): i for i, f in enumerate(rep.frames, 1)}
    return rep


class FakeRun:
    def __init__(self):
        self.calls = []

    async def __call__(self, prompt, frames_dir, *, timeout=None, settings=None):
        self.calls.append({"prompt": prompt, "dir": frames_dir, "timeout": timeout, "settings": settings})
        return U.ClaudeResult("【概述】ok", 2.5, 12, [], 300.0)


class UnderstandingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="vu-wa-u-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_prompt_with_contact_sheets(self):
        rep = make_long_report(self.tmp)
        prompt, _ = U.build_prompt(META, rep, frames_mode="paths", style=U.STYLE_DETAIL, zoom_frames=30, nonce="n")
        self.assertIn("先用 Read 按顺序把 1 张联系表全部看完", prompt)
        self.assertIn("最多 30 张", prompt)
        self.assertIn("联系表 1：#1～#4，00:00～25:00", prompt)
        self.assertIn("帧索引（共 4 帧", prompt)
        self.assertIn("- #2 t=01:00 P ", prompt)
        self.assertIn("不要先分段总结再拼起来", prompt)
        self.assertNotIn("同时发起多个 Read（比如一次 6～8 张）", prompt)

    def test_claude_reads_job_root_with_long_budget(self):
        rep = make_long_report(self.tmp)
        cs = U.ClaudeCliSettings(model="opus", max_budget_usd=3.0, long_max_budget_usd=8.0, long_timeout_seconds=1800)
        b = U.ClaudeCliBackend(cs, executable="C:/fake/claude.exe")
        fake = FakeRun()
        b.run = fake
        settings = U.UnderstandingSettings(style=U.STYLE_DETAIL)
        u = run(b.understand(META, rep, "", settings))
        call = fake.calls[0]
        self.assertEqual(call["dir"], str(self.tmp))
        self.assertEqual((call["settings"].max_budget_usd, call["timeout"]), (8.0, 1800))
        self.assertTrue(u.saw_frames)
        self.assertIn("model=opus", u.notes[0])
        argv = U.build_claude_argv("claude.exe", call["settings"], call["dir"])
        self.assertIn(f"Read({self.tmp.as_posix()}/**)", argv)
        self.assertEqual(argv[argv.index("--max-budget-usd") + 1], "8")

    def test_claude_refuses_paths_outside_root(self):
        rep = make_long_report(self.tmp / "job")
        outside = self.tmp / "other.jpg"
        outside.write_bytes(b"x")
        rep.frames.append(W.FrameInfo(str(outside), "29:00", "change"))
        b = U.ClaudeCliBackend(U.ClaudeCliSettings(), executable="C:/fake/claude.exe")
        b.run = FakeRun()
        with self.assertRaises(U.BackendError):
            run(b.understand(META, rep, "", U.UnderstandingSettings()))

    def test_no_contact_sheets_picks_even_frames(self):
        rep = make_long_report(self.tmp, n=100, sheets=False)
        b = U.ClaudeCliBackend(U.ClaudeCliSettings(), executable="C:/fake/claude.exe")
        fake = FakeRun()
        b.run = fake
        run(b.understand(META, rep, "", U.UnderstandingSettings(long_fallback_frames=60)))
        self.assertIn("帧图片（共 60 张", fake.calls[0]["prompt"])

    def test_settings_for_long_transcript(self):
        rep = make_long_report(self.tmp)
        und = U.Understander(U.UnderstandingSettings(transcript_char_limit=30000, long_transcript_char_limit=120000))
        self.assertEqual(und.settings_for(META, rep).transcript_char_limit, 120000)
        rep.engine = "watch"
        self.assertEqual(und.settings_for(META, rep).transcript_char_limit, 30000)

    def test_internal_attaches_contact_sheets(self):
        from PIL import Image

        rep = make_long_report(self.tmp, n=30)
        Image.new("RGB", (1600, 900), (90, 90, 90)).save(rep.contact_sheets[0].path, format="JPEG")
        calls = []

        async def gen(prompt, **kw):
            calls.append(prompt)
            return {"success": True, "response": "联系表总结"}

        u = run(U.InternalBackend(gen).understand(META, rep, "", U.UnderstandingSettings()))
        parts = calls[0][1]["content"]
        self.assertEqual(sum(1 for p in parts if p["type"] == "image_url"), 1)
        self.assertIn("联系表：共 1 张", parts[0]["text"])
        self.assertTrue(any(p.get("text", "").startswith("[联系表 t=") for p in parts))
        self.assertTrue(any("附联系表 1 张代替 30 帧" in n for n in u.notes))

    def test_transcript_label(self):
        self.assertEqual(P.transcript_label("captions (zh, automatic, bilibili AI ai-zh)"), "B站 AI 字幕")
        self.assertEqual(P.transcript_label("captions (en, manual, original)"), "字幕")
        self.assertEqual(P.transcript_label("whisper (siliconflow)"), "语音转写")
        self.assertEqual(P.transcript_label(""), "文字稿")


if __name__ == "__main__":
    unittest.main()
