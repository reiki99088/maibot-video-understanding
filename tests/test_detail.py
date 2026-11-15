"""detail.py：/watch 指令解析、详细解读分节、合并转发节点、纯文本分条、HTML 卡片、上下文备注。"""

from __future__ import annotations

import re
import unittest

from _util import mod

D = mod("detail")

SUMMARY = """一段没写小标题的开场。
【概述】
这是一个讲猫的视频，**结论**是猫很可爱。
## 【内容时间线】
[00:01] 打招呼
· [01:05] 介绍猫粮 <script>alert(1)</script>
【画面细节】橘猫，戴红色项圈。
【关键信息】
· 猫粮品牌：某某
"""

REC = {
    "platform": "bilibili",
    "title": "猫猫 & <测试>",
    "uploader": "UP主A",
    "duration_s": 95,
    "canonical_url": "https://www.bilibili.com/video/BV1xx411c7mD/",
    "tier": "full",
    "saw_frames": True,
    "used_transcript": True,
    "transcript_via": "captions (zh)",
    "frame_count": 12,
    "summary": SUMMARY,
    "thumbs": [{"t": "00:05", "b64": "QUJD"}, {"t": "01:00", "b64": "REVG"}],
}


class ParseCommand(unittest.TestCase):
    def test_plain_and_args(self):
        self.assertEqual(D.parse_command("/watch"), "")
        self.assertEqual(D.parse_command("  /watch  "), "")
        self.assertEqual(D.parse_command("/watch https://b23.tv/Tst0001 讲了啥"), "https://b23.tv/Tst0001 讲了啥")
        self.assertEqual(D.parse_command("/watch\nhttps://youtu.be/x"), "https://youtu.be/x")

    def test_reply_prefix_and_mentions(self):
        self.assertEqual(D.parse_command("[回复了张三的消息: 看这个 https://b23.tv/Tst0001] /watch"), "")
        self.assertEqual(D.parse_command("@麦麦 /watch 帮助"), "帮助")
        self.assertEqual(D.parse_command("[回复了张三的消息: [图片]] @麦麦 /watch 问题"), "问题")
        # 引用里出现 /watch：以最后一个为准
        self.assertEqual(D.parse_command("[回复了李四的消息: /watch https://b23.tv/Tst0002] /watch"), "")

    def test_not_command(self):
        for text in ("帮我看看 /watch", "/watchlist", "/watching 1", "看 /watch", "[回复了李四的消息: /watch xx] 好的", ""):
            self.assertIsNone(D.parse_command(text), text)

    def test_pattern_matches_host_search(self):
        pat = re.compile(D.COMMAND_PATTERN)
        self.assertIsNotNone(pat.search("/watch"))
        self.assertIsNotNone(pat.search("[回复了张三的消息: xx] /watch 问题"))
        self.assertIsNone(pat.search("/watchlist"))

    def test_help(self):
        for w in ("帮助", "help", "?", " -h "):
            self.assertTrue(D.is_help(w))
        self.assertFalse(D.is_help(""))

    def test_split_arg(self):
        self.assertEqual(D.split_arg(""), ("", ""))
        url, q = D.split_arg("https://www.bilibili.com/video/BV1xx411c7mD 这个猫是什么品种")
        self.assertIn("BV1xx411c7mD", url)
        self.assertEqual(q, "这个猫是什么品种")
        url, q = D.split_arg("【猫猫合集-哔哩哔哩】 https://b23.tv/Tst0001")
        self.assertTrue(url)
        self.assertEqual(q, "")  # 分享标题不算提问
        self.assertEqual(D.split_arg("只有问题没有链接"), ("", "只有问题没有链接"))
        self.assertLessEqual(len(D.split_arg("问" * 500)[1]), 200)


class Sections(unittest.TestCase):
    def test_split_sections(self):
        secs = D.split_sections(SUMMARY)
        self.assertEqual([t for t, _ in secs], ["概述", "内容时间线", "画面细节", "关键信息"])
        self.assertTrue(secs[0][1].startswith("一段没写小标题的开场"))  # 散文并进概述
        self.assertNotIn("**", secs[0][1])
        self.assertEqual(secs[2][1], "橘猫，戴红色项圈。")  # 小标题同行的内容

    def test_no_headings(self):
        self.assertEqual(D.split_sections("只有一段话。\n第二行"), [("内容", "只有一段话。\n第二行")])
        self.assertEqual(D.split_sections(""), [])

    def test_chunks(self):
        text = "\n".join(f"第{i}行" + "字" * 50 for i in range(100))
        parts = D._chunks(text, 500)
        self.assertTrue(all(len(p) <= 500 for p in parts))
        self.assertEqual("\n".join(parts).replace("\n", ""), text.replace("\n", ""))
        self.assertTrue(all(len(p) <= 100 for p in D._chunks("长" * 450, 100)))


class Outputs(unittest.TestCase):
    def test_header(self):
        h = D.header_text(REC)
        self.assertIn("【视频详解】《猫猫 & <测试>》", h)
        self.assertIn("UP主：UP主A", h)
        self.assertIn("01:35", h)
        self.assertIn("可能有误", h)
        self.assertIn("之前看过", D.header_text(REC, from_cache=True))
        self.assertIn("没看画面", D.header_text({**REC, "saw_frames": False}))

    def test_forward_nodes(self):
        nodes = D.forward_nodes(REC, name="视频详解")
        self.assertTrue(all(n["nickname"] == "视频详解" and n["segments"] for n in nodes))
        self.assertIn("【视频详解】", nodes[0]["segments"][0]["content"])
        imgs = [s for s in nodes[1]["segments"] if s["type"] == "image"]
        self.assertEqual([s["content"] for s in imgs], ["QUJD", "REVG"])
        texts = [n["segments"][0]["content"] for n in nodes[2:]]
        self.assertTrue(texts[0].startswith("【概述】"))
        self.assertEqual(len(texts), 4)
        # 没有截图：不出截图节点；长节拆分并编号
        long_rec = {**REC, "thumbs": [], "summary": "【内容时间线】\n" + "\n".join("[00:01] " + "字" * 100 for _ in range(30))}
        nodes = D.forward_nodes(long_rec)
        self.assertTrue(all(s["type"] == "text" for n in nodes for s in n["segments"]))
        self.assertIn("（1/", nodes[1]["segments"][0]["content"])
        self.assertTrue(all(len(n["segments"][0]["content"]) <= D.FORWARD_CHUNK_CHARS + 20 for n in nodes[1:]))

    def test_text_messages(self):
        msgs = D.text_messages(REC)
        self.assertEqual(len(msgs), 1)
        self.assertIn("【关键信息】", msgs[0])
        huge = {**REC, "summary": "【内容时间线】\n" + "\n".join("字" * 300 for _ in range(60))}
        msgs = D.text_messages(huge)
        self.assertEqual(len(msgs), D.TEXT_MAX_MESSAGES)
        self.assertIn("省略", msgs[-1])
        self.assertTrue(all(len(m) <= D.TEXT_CHUNK_CHARS + 20 for m in msgs))

    def test_card_html_escapes_and_inlines(self):
        page = D.card_html({**REC, "thumbs": [{"t": "00:00", "b64": "QUJD\"><script>"}, {"t": "<b>", "b64": "QQ=="}]})
        self.assertIn("猫猫 &amp; &lt;测试&gt;", page)
        self.assertNotIn("<script>", page)
        self.assertIn("<span>&lt;b&gt;</span>", page)  # 截图时间标签也转义（时间解析不了的进图廊）
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", page)
        self.assertIn("data:image/jpeg;base64,QUJDscript", page)  # base64 只保留合法字符
        self.assertIn("<div class='t'><span>01:05</span></div>", page)  # 时间线条目
        self.assertIn("id='card'", page)
        self.assertNotRegex(page, r"(?:src|href)=['\"]https?://")  # 不引用外部资源
        self.assertNotIn("url(http", page)
        self.assertIn("#fb7299", page)

    def test_card_layout(self):
        page = D.card_html(REC)
        # 第一张截图做封面（虚化底 + 清晰封面），第二张配进时间线，不重复出现在图廊
        self.assertIn("class='bg'", page)
        self.assertIn("<div class='cover'><img src='data:image/jpeg;base64,QUJD'>", page)
        self.assertEqual(page.count("base64,QUJD"), 2)
        self.assertEqual(page.count("base64,REVG"), 1)
        self.assertIn("<figure class='fig'><img src='data:image/jpeg;base64,REVG'>", page)
        self.assertNotIn("class='gal'", page)
        self.assertIn("class='lead'", page)  # 概述导语
        self.assertIn("<span class='k'>猫粮品牌</span>", page)  # 关键信息小标签
        for no, title in ((1, "概述"), (2, "内容时间线"), (3, "画面细节"), (4, "关键信息")):
            self.assertIn(f"<span class='no'>{no:02d}</span><h2>{title}</h2>", page)
        # 原话强调
        q = D.card_html({**REC, "summary": "【概述】\nUP主说“你好<b>”。"})
        self.assertIn('<span class="q">“你好&lt;b&gt;”</span>', q)
        # 没有截图：渐变封面，没有图
        bare = D.card_html({**REC, "thumbs": []})
        self.assertNotIn("<img", bare)
        self.assertNotIn("class='bg'", bare)
        # 问答框
        qa = D.card_html({**REC, "summary": SUMMARY + "【关于提问】\n是橘猫。"})
        self.assertIn("<div class='badge'>问</div>", qa)

    def test_assign_thumbs(self):
        entries = D._timeline_entries("[00:00] 开场\n补充一行\n· [01:00–01:30] 中段\n[03:00] 结尾")
        self.assertEqual([e["ts"] for e in entries], ["00:00", "01:00", "03:00"])
        self.assertEqual(entries[0]["text"], "开场\n补充一行")
        th = [{"t": t, "b64": "A"} for t in ("00:10", "00:20", "00:59", "02:00", "05:00", "xx")]
        left = D.assign_thumbs(entries, th)
        self.assertEqual([e["img"]["t"] for e in entries], ["00:10", "00:20", "02:00"])  # 00:20 顺延给下一段（相差 40 秒）
        self.assertEqual([t["t"] for t in left], ["00:59", "05:00", "xx"])
        # 多出来的进图廊，按时间排序
        rec = {**REC, "summary": "【内容时间线】\n[00:00] 开场\n【画面细节】\n· 亮", "thumbs": [{"t": "00:00", "b64": "Q09W"}] + th[:5]}
        page = D.card_html(rec)
        gal = page[page.index("class='gal'") :]
        order = [gal.index(f"<span>{t}</span>") for t in ("00:20", "00:59", "02:00", "05:00")]
        self.assertEqual(order, sorted(order))
        self.assertLess(page.index("class='gal'"), page.index("<li>亮</li>"))  # 图廊在画面细节开头

    def test_failure_and_context_note(self):
        self.assertEqual(D.failure_text("标题", "这是直播"), "没能看成《标题》：这是直播。")
        self.assertIn("这个视频", D.failure_text("", ""))
        note = D.context_note({**REC, "summary": "字" * 9000}, mode="forward")
        self.assertTrue(note.startswith("[视频详解·已发到群里]"))
        self.assertIn("合并转发", note)
        self.assertLessEqual(len(note), 2800)


if __name__ == "__main__":
    unittest.main()
