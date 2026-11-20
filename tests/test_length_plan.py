"""/watch 详细解读的篇幅：素材量、目标字数、各节条数、提示词、截断与 token 上限、指令里的档位词（离线）。"""

from __future__ import annotations

import unittest

from _util import mod, run
from test_understanding import META, FakeLLM, make_report

LP = mod("length_plan")
U = mod("understanding")
W = mod("watch_runner")
D = mod("detail")

DEFAULTS = {
    "brief": LP.LengthRatio(0.05, 150, 1200),
    "standard": LP.LengthRatio(0.2, 300, 4000),
    "full": LP.LengthRatio(0.4, 500, 6000),
}


def targets(material):
    return tuple(LP.plan_length(material, DEFAULTS[lv], lv).target for lv in LP.LEVELS)


class Measure(unittest.TestCase):
    def test_measure(self):
        segs = [(0, " 大家好 "), (5, "今天讲猫"), (9, "")]
        m = LP.measure(segs, 4, "简介" * 400)
        self.assertEqual((m.transcript_chars, m.frames, m.description_chars), (7, 4, LP.DESCRIPTION_CAP))
        self.assertEqual(m.total, 7 + 4 * LP.CHARS_PER_FRAME + LP.DESCRIPTION_CAP)
        # 只算纳入提示词的部分
        self.assertEqual(LP.measure([(0, "字" * 50000)], 0, "", transcript_char_limit=30000).transcript_chars, 30000)
        self.assertEqual(LP.measure([], 0, "").total, 0)


class PlanLength(unittest.TestCase):
    def test_examples_from_plan(self):
        M = LP.Material
        # 45 分钟访谈：文字稿 1 万字 + 20 个画面 → 约 1.1 万
        self.assertEqual(targets(M(10000, 20, 0)), (550, 2200, 4400))
        # 60 分钟比赛解说，只听文字稿 1.5 万字
        self.assertEqual(targets(M(15000, 0, 0)), (750, 3000, 6000))
        # 10 分钟讲解：文字稿 2500 + 30 个画面
        self.assertEqual(targets(M(2500, 30, 0)), (200, 800, 1600))
        # 10 分钟无对白动画：40 个画面
        self.assertEqual(targets(M(0, 40, 0)), (150, 400, 800))
        # 1 分钟短视频：文字稿 200 + 10 个画面 → 下限
        self.assertEqual(targets(M(200, 10, 0)), (150, 300, 500))

    def test_no_padding_and_bounds(self):
        tiny = LP.Material(80, 1, 0)  # 素材 130 字
        self.assertEqual(targets(tiny), (130, 130, 130))  # 不超过素材本身
        self.assertEqual(LP.plan_length(LP.Material(10, 0, 0), DEFAULTS["full"]).target, LP.MIN_TARGET)
        huge = LP.Material(10**6, 0, 0)
        self.assertEqual(targets(huge), (1200, 4000, 6000))
        weird = LP.plan_length(huge, LP.LengthRatio(5.0, 99999, 50))  # 下限大于上限、超过总上限
        self.assertEqual(weird.target, 100)
        self.assertEqual(LP.plan_length(huge, LP.LengthRatio(1.0, 100, 99999)).target, LP.TARGET_HARD_MAX)
        self.assertEqual(LP.plan_length(huge, DEFAULTS["brief"], "bogus").level, LP.DEFAULT_LEVEL)

    def test_section_counts_scale(self):
        small = LP.plan_length(LP.Material(0, 40, 0), DEFAULTS["standard"])  # 400 字
        big = LP.plan_length(LP.Material(15000, 0, 0), DEFAULTS["full"])  # 6000 字
        self.assertEqual((small.timeline_entries, small.visual_items, small.key_items), (2, 2, 3))
        self.assertEqual((big.timeline_entries, big.visual_items, big.key_items), (30, 0, 12))  # 没画面：不给画面细节条数
        mid = LP.plan_length(LP.Material(10000, 20, 0), DEFAULTS["standard"])  # 2200 字
        self.assertEqual((mid.timeline_entries, mid.visual_items, mid.key_items), (11, 5, 8))
        self.assertEqual((mid.low, mid.high), (1760, 2640))

    def test_summary_limit(self):
        plan = LP.plan_length(LP.Material(0, 40, 0), DEFAULTS["standard"])  # 400
        self.assertEqual(LP.summary_limit(plan, 9000), 900)  # 至少多留 500
        self.assertEqual((plan.overview_chars, plan.entry_chars), (60, 100))
        plan = LP.plan_length(LP.Material(10000, 20, 0), DEFAULTS["standard"])  # 2200
        self.assertEqual(LP.summary_limit(plan, 9000), 4400)
        self.assertEqual((plan.overview_chars, plan.entry_chars), (330, 100))
        self.assertEqual(LP.summary_limit(plan, 2000), 2000)
        self.assertEqual(LP.summary_limit(None, 2400), 2400)


class LongReport:
    @staticmethod
    def make(n_segments=100, seg_chars=100, frames=0):
        rep = W.WatchReport(title="长视频", duration_s=2700.0)
        rep.transcript_via = "captions"
        rep.transcript_segments = [(i * 20, "字" * seg_chars) for i in range(n_segments)]
        rep.frames = [W.FrameInfo(f"C:/f/frame_{i:04d}.jpg", f"00:{i:02d}", "scene") for i in range(frames)]
        rep.frames_dir = "C:/f" if frames else ""
        return rep


class Prompting(unittest.TestCase):
    def test_prompt_states_material_and_counts(self):
        rep = LongReport.make(100, 100, frames=20)  # 1 万字 + 20 画面
        plan = LP.plan_length(LP.measure(rep.transcript_segments, 20, ""), DEFAULTS["standard"], "standard")
        p, _ = U.build_prompt(META, rep, frames_mode="paths", style=U.STYLE_DETAIL, plan=plan)
        self.assertIn("文字稿约 10000 字、20 个不同画面", p)
        self.assertIn("全文写 1760～2640 字（目标约 2200 字）", p)
        self.assertIn("不要超过 2640 字", p)
        self.assertIn("最多 11 段、每段约 100 字", p)
        self.assertIn("【概述】约 330 字", p)
        self.assertIn("字数是硬要求", p)
        self.assertIn("【画面细节】最多 5 条", p)
        self.assertIn("【关键信息】最多 8 条", p)
        self.assertIn("水分大时可以更短", p)

    def test_settings_for(self):
        rep = LongReport.make(100, 100)
        s = U.UnderstandingSettings(style=U.STYLE_DETAIL, summary_max_chars=9000, max_tokens=4096, detail_level="brief", length=DEFAULTS["brief"])
        got = U.Understander(s).settings_for(META, rep)
        self.assertEqual((got.length_plan.level, got.length_plan.target), ("brief", 500))
        self.assertEqual(got.summary_max_chars, 1000)
        self.assertEqual(got.max_tokens, 1900)  # 1000 × 1.3 + 600
        self.assertIsNone(s.length_plan)  # 原设置不被改
        self.assertEqual(s.summary_max_chars, 9000)
        full = U.Understander(U.UnderstandingSettings(style=U.STYLE_DETAIL, summary_max_chars=9000, max_tokens=4096, detail_level="full", length=DEFAULTS["full"]))
        self.assertEqual(full.settings_for(META, LongReport.make(150, 100)).max_tokens, 4096)  # 不超过配置
        brief_style = U.Understander(U.UnderstandingSettings())
        self.assertIs(brief_style.settings_for(META, rep), brief_style.settings)  # 简版不变

    def test_internal_backend_gets_plan_and_clamp(self):
        llm = FakeLLM([{"success": True, "response": "【概述】\n" + "很长的句子。\n" * 400}])
        s = U.UnderstandingSettings(
            backend="internal", style=U.STYLE_DETAIL, summary_max_chars=9000, max_tokens=4096, detail_level="standard", length=DEFAULTS["standard"]
        )
        u = run(U.Understander(s, internal=U.InternalBackend(llm)).understand(META, make_report()))
        prompt, kw = llm.calls[0]
        self.assertIn("目标约 100 字", prompt[1]["content"])  # 素材只有 49 字：不按下限注水，取最小目标
        self.assertEqual(kw["max_tokens"], 1500)
        self.assertLessEqual(len(u.summary), 600 + 20)  # 100 + 500，再加截断说明
        self.assertIn("已截断", u.summary)
        self.assertEqual(u.length_plan.target, 100)


class DurationFloor(unittest.TestCase):
    """长视频按时长兜底：简要档 5% 不至于把 20 分钟的视频压成几百字、两段时间线（2026-11-20 群里的实例）。"""

    CASE = LP.Material(6253, 40, 0)  # 19:30 的口播：文字稿约 6250 字 + 40 帧 → 素材 8253

    def test_regression_19min_talk(self):
        old = LP.plan_length(self.CASE, DEFAULTS["brief"], "brief")  # 不传时长：与原来一致
        self.assertEqual((old.target, old.timeline_entries, old.min_timeline_entries), (413, 2, 0))
        p = LP.plan_length(self.CASE, DEFAULTS["brief"], "brief", duration_s=1170)
        self.assertEqual(p.target, 780)  # 19.5 分钟 × 每分钟 40 字
        self.assertEqual((p.timeline_entries, p.min_timeline_entries), (5, 5))  # 每 4 分钟至少一段
        self.assertEqual(p.duration_s, 1170.0)

    def test_other_levels_and_bounds(self):
        std = LP.plan_length(self.CASE, DEFAULTS["standard"], "standard", duration_s=1170)
        self.assertEqual((std.target, std.timeline_entries, std.min_timeline_entries), (1651, 8, 8))  # 比例已够，不变
        full = LP.plan_length(self.CASE, DEFAULTS["full"], "full", duration_s=1170)
        self.assertEqual((full.target, full.timeline_entries, full.min_timeline_entries), (3301, 17, 13))
        # 时长下限不超过档位上限：60 分钟 × 40 = 2400 > 1200
        self.assertEqual(LP.plan_length(LP.Material(30000, 0, 0), DEFAULTS["brief"], "brief", duration_s=3600).target, 1200)
        # 不注水：素材只有 130 字时，30 分钟也只写 130 字、2 段
        tiny = LP.plan_length(LP.Material(80, 1, 0), DEFAULTS["brief"], "brief", duration_s=1800)
        self.assertEqual((tiny.target, tiny.timeline_entries), (130, 2))
        # 短视频不受影响
        short = LP.plan_length(LP.Material(200, 10, 0), DEFAULTS["brief"], "brief", duration_s=60)
        self.assertEqual((short.target, short.timeline_entries), (150, 2))
        # 无对白动画 10:35：只有 40 帧（素材 2000）→ 至少 424 字、3 段
        anim = LP.plan_length(LP.Material(0, 40, 0), DEFAULTS["brief"], "brief", duration_s=635)
        self.assertEqual((anim.target, anim.timeline_entries), (424, 3))
        # 时长未知 / 0：不生效
        self.assertEqual(LP.plan_length(self.CASE, DEFAULTS["brief"], "brief", duration_s=0).target, 413)
        self.assertEqual(LP.plan_length(LP.Material(10**6, 0, 0), DEFAULTS["full"], "full", duration_s=7200).timeline_entries, 30)

    def test_prompt_requires_full_coverage(self):
        rep = W.WatchReport(title="长视频", duration_s=1170.0)
        rep.transcript_via = "whisper"
        rep.transcript_segments = [(i * 10, "字" * 53) for i in range(118)]
        meta = U.VideoMeta(platform="bilibili", canonical_url=META.canonical_url, title="长视频", duration_s=1170.0)
        s = U.UnderstandingSettings(style=U.STYLE_DETAIL, detail_level="brief", length=DEFAULTS["brief"])
        got = U.Understander(s).settings_for(meta, rep)
        self.assertEqual((got.length_plan.target, got.length_plan.timeline_entries), (780, 5))
        p, _ = U.build_prompt(meta, rep, frames_mode="none", style=U.STYLE_DETAIL, plan=got.length_plan)
        self.assertIn("时间线必须覆盖整个视频，从开头一直讲到结尾附近", p)
        self.assertIn("不能只写前半段", p)
        self.assertIn("这个视频时长 19:30，至少写 5 段，大约每 4 分钟一段", p)
        # 时长未知：只有通用的覆盖要求
        plan = LP.plan_length(LP.Material(5000, 0, 0), DEFAULTS["standard"], "standard")
        p, _ = U.build_prompt(META, rep, frames_mode="none", style=U.STYLE_DETAIL, plan=plan)
        self.assertIn("不能只写前半段。", p)
        self.assertNotIn("至少写", p)


class LevelWords(unittest.TestCase):
    def test_split_level(self):
        self.assertEqual(D.split_level("简 https://b23.tv/x 讲了啥"), ("brief", "https://b23.tv/x 讲了啥"))
        self.assertEqual(D.split_level("详"), ("full", ""))
        self.assertEqual(D.split_level("详细 BV1xx"), ("full", "BV1xx"))
        self.assertEqual(D.split_level("标准\nBV1xx"), ("standard", "BV1xx"))
        self.assertEqual(D.split_level("简单说说"), (None, "简单说说"))
        self.assertEqual(D.split_level("详细说说结局"), (None, "详细说说结局"))
        self.assertEqual(D.split_level("BV1xx 简"), (None, "BV1xx 简"))
        self.assertEqual(D.split_level(""), (None, ""))
        self.assertIn("/watch 简", D.COMMAND_HELP)


if __name__ == "__main__":
    unittest.main()
