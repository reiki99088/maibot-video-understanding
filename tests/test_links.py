"""links.py：链接形态表、抽取（07 参考实现自测）、卡片文本粘连、消息结构、短链解析（假 fetcher）。"""

from __future__ import annotations

import asyncio
import json
import unittest

from _util import mod, run

L = mod("links")
X = "BV1xx411c7mD"
YT = "jNQXAC9IVRw"
BV_URL = f"https://www.bilibili.com/video/{X}/"
YT_URL = f"https://www.youtube.com/watch?v={YT}"

# (输入, platform, kind, video_id, 规范 URL, page, start_seconds, needs_resolve, is_short_link)
BILI_OK = [
    (f"https://www.bilibili.com/video/{X}", "video", X, BV_URL, None, None, False, False),
    (f"https://m.bilibili.com/video/{X}?p=3&t=62.5&share_source=qq&vd_source=abc", "video", X, BV_URL + "?p=3", 3, 62, False, False),
    ("bilibili.com/video/av170001", "video", "av170001", "https://www.bilibili.com/video/av170001/", None, None, False, False),
    (f"https://www.bilibili.com/s/video/{X}", "video", X, BV_URL, None, None, False, False),
    (f"https://b23.tv/{X}", "video", X, BV_URL, None, None, False, True),
    ("https://b23.tv/av170001", "video", "av170001", "https://www.bilibili.com/video/av170001/", None, None, False, True),
    ("https://b23.tv/Tst0005", "short", "Tst0005", "https://b23.tv/Tst0005", None, None, True, True),
    ("https://bili2233.cn/Tst0005", "short", "Tst0005", "https://bili2233.cn/Tst0005", None, None, True, True),
    (f"https://www.bilibili.com/video/{X}?p=1", "video", X, BV_URL, None, None, False, False),
    (f"https://www.bilibili.com/video/{X}?spm_id_from=333&bbid=1&buvid=2&mid=3&unique_k=4&ts=5", "video", X, BV_URL, None, None, False, False),
    ("https://www.bilibili.com/bangumi/play/ep12345", "bangumi", "ep12345", "https://www.bilibili.com/bangumi/play/ep12345", None, None, False, False),
    ("https://b23.tv/ep12345", "bangumi", "ep12345", "https://www.bilibili.com/bangumi/play/ep12345", None, None, False, True),
    (f"https://www.bilibili.com/festival/2024bnj?bvid={X}", "video", X, BV_URL, None, None, False, False),
    (f"https://www.bilibili.com/list/123?bvid={X}", "video", X, BV_URL, None, None, False, False),
    (f"https://www.bilibili.com/medialist/play/1?bvid={X}", "video", X, BV_URL, None, None, False, False),
    (f"https://player.bilibili.com/player.html?bvid={X}", "video", X, BV_URL, None, None, False, False),
    ("https://player.bilibili.com/player.html?aid=170001", "video", "av170001", "https://www.bilibili.com/video/av170001/", None, None, False, False),
]
BILI_NO = [
    ("https://www.bilibili.com/bangumi/play/ss123", "season"),
    ("https://www.bilibili.com/bangumi/media/md123", "season"),
    ("https://www.bilibili.com/cheese/play/ep1", "cheese"),
    ("https://live.bilibili.com/123", "live_room"),
    ("https://t.bilibili.com/123", "dynamic"),
    ("https://www.bilibili.com/opus/123", "dynamic"),
    ("https://m.bilibili.com/dynamic/123", "dynamic"),
    ("https://www.bilibili.com/read/cv123", "article"),
    ("https://www.bilibili.com/audio/au123", "audio"),
    ("https://space.bilibili.com/123", "space"),
    ("https://www.bilibili.com/blackboard/x.html", "activity"),
]
YT_OK = [
    (f"https://www.youtube.com/watch?v={YT}&list=PL1&si=x&t=1m30s", "video", YT, 90, False),
    (f"https://m.youtube.com/watch?v={YT}", "video", YT, None, False),
    (f"https://music.youtube.com/watch?v={YT}", "video", YT, None, False),
    (f"https://youtube.com/watch?v={YT}&feature=share&pp=abc", "video", YT, None, False),
    (f"https://youtu.be/{YT}?si=abc&t=90", "video", YT, 90, True),
    (f"https://www.youtube.com/shorts/{YT}", "shorts", YT, None, False),
    (f"https://www.youtube.com/live/{YT}", "live", YT, None, False),
    (f"https://www.youtube.com/embed/{YT}?start=5", "video", YT, 5, False),
    (f"https://www.youtube.com/v/{YT}", "video", YT, None, False),
    (f"https://www.youtube.com/e/{YT}", "video", YT, None, False),
    (f"https://www.youtube-nocookie.com/embed/{YT}", "video", YT, None, False),
    (f"https://www.youtube.com/watch?v={YT}#t=1h2m3s", "video", YT, 3723, False),
    (f"https://www.youtube.com/watch?v={YT}&time_continue=7", "video", YT, 7, False),
    ("https://youtu.be/-abcdefghi_", "video", "-abcdefghi_", None, True),
]
YT_NO = [
    ("https://www.youtube.com/watch?list=PL1", "playlist"),
    ("https://www.youtube.com/playlist?list=PL1", "playlist"),
    ("https://www.youtube.com/embed/videoseries?list=PL1", "playlist"),
    ("https://www.youtube.com/@handle", "channel"),
    ("https://www.youtube.com/channel/UCabc", "channel"),
    ("https://www.youtube.com/c/x", "channel"),
    ("https://www.youtube.com/user/x", "channel"),
    ("https://www.youtube.com/results?search_query=a", "other"),
    ("https://www.youtube.com/embed/live_stream?channel=UC1", "other"),
]
NOT_OURS = [
    f"https://www.bilibili.com:8080/video/{X}",
    f"https://user@www.bilibili.com/video/{X}",
    f"ftp://www.bilibili.com/video/{X}",
    f"https://gaming.youtube.com/watch?v={YT}",
    f"https://youtube.com.evil.com/watch?v={YT}",
    f"https://evil-bilibili.com/video/{X}",
    f"https://b23.tv.evil.com/{X}",
    "https://example.com/",
]


class ClassifyTable(unittest.TestCase):
    def test_bilibili_supported(self):
        for url, kind, vid, canon, page, start, needs, short in BILI_OK:
            with self.subTest(url=url):
                r = L.classify_url(url)
                self.assertIsNotNone(r)
                self.assertEqual(
                    (r.platform, r.kind, r.video_id, r.url, r.page, r.start_seconds, r.needs_resolve, r.is_short_link, r.supported),
                    ("bilibili", kind, vid, canon, page, start, needs, short, True),
                )

    def test_bilibili_rejected(self):
        for url, kind in BILI_NO:
            with self.subTest(url=url):
                r = L.classify_url(url)
                self.assertIsNotNone(r)
                self.assertEqual((r.platform, r.kind, r.supported, r.url), ("bilibili", kind, False, ""))
                self.assertTrue(r.reason)

    def test_youtube_supported(self):
        for url, kind, vid, start, short in YT_OK:
            with self.subTest(url=url):
                r = L.classify_url(url)
                self.assertIsNotNone(r)
                self.assertEqual(
                    (r.platform, r.kind, r.video_id, r.url, r.start_seconds, r.is_short_link, r.needs_resolve, r.supported),
                    ("youtube", kind, vid, f"https://www.youtube.com/watch?v={vid}", start, short, False, True),
                )

    def test_youtube_rejected(self):
        for url, kind in YT_NO:
            with self.subTest(url=url):
                r = L.classify_url(url)
                self.assertIsNotNone(r)
                self.assertEqual((r.platform, r.kind, r.supported), ("youtube", kind, False))

    def test_not_whitelisted(self):
        for url in NOT_OURS:
            with self.subTest(url=url):
                self.assertIsNone(L.classify_url(url))

    def test_canonical_url_is_safe_for_argv(self):
        for row in BILI_OK + [(u,) for u, *_ in YT_OK]:
            r = L.classify_url(row[0])
            self.assertTrue(r.url.startswith("https://"), r.url)
            self.assertNotIn(" ", r.url)
            for bad in ("share_source", "vd_source", "spm_id_from", "bbid", "buvid", "mid=", "si=", "list="):
                self.assertNotIn(bad, r.url)

    def test_key(self):
        a = L.classify_url(f"https://www.bilibili.com/video/{X}?p=2")
        self.assertEqual(a.key_str, f"bilibili:{X}:p2")
        self.assertEqual(L.classify_url(f"https://youtu.be/{YT}").key_str, f"youtube:{YT}:p1")


class ExtractReference07(unittest.TestCase):
    """07 调研报告第 5 节"④⑤ 落地前请先跑这组自测"的断言（原报告未实跑）。"""

    def test_text_two_links(self):
        got = [r.video_id for r in L.extract_video_links(f"看https://www.bilibili.com/video/{X}，好笑。还有b23.tv/Tst0001！")]
        self.assertEqual(got, [X, "Tst0001"])

    def test_miniapp_text_with_title(self):
        r = L.extract_video_links("[小程序] 哔哩哔哩：标题A 链接: https://b23.tv/Tst0002?share_medium=android&bbid=X")[0]
        self.assertEqual((r.url, r.needs_resolve, r.title_hint), ("https://b23.tv/Tst0002", True, "标题A"))

    def test_card_json_escapes(self):
        card = json.dumps(
            {
                "app": "com.tencent.miniapp_01",
                "meta": {
                    "detail_1": {
                        "title": "哔哩哔哩",
                        "desc": "标题B",
                        "url": "m.q.qq.com/a/s/x",
                        "qqdocurl": "https://b23.tv/Tst0003?bbid=1&ts=2",
                    }
                },
            }
        ).replace("/", chr(92) + "/")
        variants = (
            card,
            json.dumps({"type": "json", "data": {"data": card}}),
            json.dumps(card),
            card[:-9],
            "[CQ:json,data=" + card.replace("&", "&amp;").replace(",", "&#44;") + "]",
        )
        for t in variants:
            with self.subTest(t=t[:60]):
                self.assertEqual([x.video_id for x in L.extract_video_links(t)], ["Tst0003"])
        self.assertEqual(L.extract_video_links(card)[0].title_hint, "标题B")

    def test_dedupe_same_video(self):
        refs = L.extract_video_links(f"{X} https://m.bilibili.com/video/{X}?t=9 b23.tv/{X} xBV1xx411c7mD")
        self.assertEqual(len(refs), 1)

    def test_spoofed_hosts(self):
        self.assertEqual(
            L.extract_video_links("https://b23.tv.evil.com/abcd https://evil.com/b23.tv/abcd https://b23.tv@evil.com/abcd"), []
        )

    def test_page_kept(self):
        self.assertEqual(L.extract_video_links(f"https://www.bilibili.com/video/{X}?x=1&region=cn&p=4")[0].page, 4)


class ExtractMore(unittest.TestCase):
    def test_card_text_glued(self):
        # 适配器把卡片拼成文本时链接后面紧跟 [image] 之类
        for t in (
            "[哔哩哔哩] 测试标题：已观看49.7万次 链接: https://b23.tv/Tst0004[image]]",
            "[小程序] 哔哩哔哩：标题 链接:https://b23.tv/Tst0004",
            "链接:b23.tv/Tst0004。",
            "（https://b23.tv/Tst0004）",
            "「https://b23.tv/Tst0004」",
        ):
            with self.subTest(t=t):
                refs = L.extract_video_links(t)
                self.assertEqual([r.video_id for r in refs], ["Tst0004"])
                self.assertEqual(refs[0].url, "https://b23.tv/Tst0004")

    def test_title_hint_from_tuwen_text(self):
        r = L.extract_video_links("[哔哩哔哩] 测试标题：已观看49.7万次 链接: https://b23.tv/Tst0005")[0]
        self.assertTrue(r.needs_resolve)
        self.assertIn("测试标题", r.title_hint or "")

    def test_youtube_text(self):
        refs = L.extract_video_links(f"快看 https://youtu.be/{YT}?si=Zz_TRACK 哈哈")
        self.assertEqual([(r.platform, r.video_id, r.url) for r in refs], [("youtube", YT, YT_URL)])

    def test_unsupported_reported_only_when_asked(self):
        t = "https://live.bilibili.com/123 和 https://www.youtube.com/playlist?list=PL1"
        self.assertEqual(L.extract_video_links(t), [])
        self.assertEqual(len(L.extract_video_links(t, include_unsupported=True)), 2)

    def test_dict_and_list_input(self):
        payload = {"meta": {"news": {"title": "标题C", "jumpUrl": "https://b23.tv/AbCdEf1", "tag": "哔哩哔哩"}}}
        self.assertEqual([r.video_id for r in L.extract_video_links(payload)], ["AbCdEf1"])
        self.assertEqual([r.video_id for r in L.extract_video_links([payload, {"x": YT_URL}])], ["AbCdEf1", YT])

    def test_non_text_and_garbage(self):
        self.assertEqual(L.extract_video_links(None), [])
        self.assertEqual(L.extract_video_links(12345), [])
        self.assertEqual(L.extract_video_links("bilibili 没有链接 BV12345"), [])
        self.assertEqual(L.extract_video_links("a" * 300000), [])

    def test_bare_bv(self):
        self.assertEqual([r.video_id for r in L.extract_video_links(f"推荐 {X} 好看")], [X])
        self.assertEqual(L.extract_video_links(f"x{X}y"), [])

    def test_html_entities_not_overdecoded(self):
        r = L.extract_video_links(f"https://www.bilibili.com/video/{X}?a=1&amp;p=2&region=cn")[0]
        self.assertEqual(r.page, 2)


class ExtractFromMessage(unittest.TestCase):
    def test_card_payload(self):
        card = {"app": "com.tencent.miniapp_01", "meta": {"detail_1": {"desc": "标题D", "qqdocurl": "https://b23.tv/Card123"}}}
        msg = {
            "message_info": {"additional_config": {"platform_card_payloads": [{"payload": json.dumps(card)}]}},
            "raw_message": [{"type": "text", "data": "[小程序] 哔哩哔哩：标题D"}],
            "processed_plain_text": "[小程序] 哔哩哔哩：标题D",
        }
        refs, replies = L.extract_from_message(msg)
        self.assertEqual([r.video_id for r in refs], ["Card123"])
        self.assertEqual(refs[0].title_hint, "标题D")
        self.assertEqual(replies, [])

    def test_additional_config_as_string(self):
        msg = {
            "message_info": {
                "additional_config": json.dumps({"platform_card_payloads": [{"payload": {"jumpUrl": YT_URL}}]})
            }
        }
        self.assertEqual([r.video_id for r in L.extract_from_message(msg)[0]], [YT])

    def test_forward_and_reply(self):
        msg = {
            "raw_message": [
                {"type": "reply", "data": {"target_message_id": -42, "target_message_content": "看这个 b23.tv/RpLy001"}},
                {"type": "forward", "data": [{"content": [{"type": "text", "data": f"转发里的 {YT_URL}"}]}]},
                {"type": "text", "data": "你们看看"},
            ]
        }
        refs, replies = L.extract_from_message(msg)
        self.assertEqual(sorted(r.video_id for r in refs), sorted(["RpLy001", YT]))
        self.assertEqual(replies, ["-42"])

    def test_plain_text_fallback(self):
        msg = {"raw_message": [{"type": "image", "data": "x"}], "processed_plain_text": f"{X}"}
        self.assertEqual([r.video_id for r in L.extract_from_message(msg)[0]], [X])

    def test_garbage(self):
        self.assertEqual(L.extract_from_message(None), ([], []))
        self.assertEqual(L.extract_from_message({"message_info": {"additional_config": "{bad"}}), ([], []))


class ShortLinks(unittest.TestCase):
    """短链解析：注入假 fetcher，不联网（07 报告里这部分原本未实跑）。"""

    def _fetcher(self, table):
        calls = []

        def fetch(host, path, timeout):
            calls.append((host, path))
            return table[(host, path)]

        return fetch, calls

    def test_resolves_to_bilibili(self):
        loc = f"https://www.bilibili.com/video/{X}?p=1&share_medium=iphone&mid=SECRET&bbid=Y"
        fetch, calls = self._fetcher({("b23.tv", "/Tst0005"): (302, loc)})
        self.assertEqual(run(L.resolve_short_link("https://b23.tv/Tst0005", fetch=fetch)), loc)
        self.assertEqual(calls, [("b23.tv", "/Tst0005")])

    def test_query_not_forwarded(self):
        fetch, calls = self._fetcher({("b23.tv", "/Tst0005"): (302, BV_URL)})
        run(L.resolve_short_link("b23.tv/Tst0005?share_source=qq&bbid=1", fetch=fetch))
        self.assertEqual(calls, [("b23.tv", "/Tst0005")])

    def test_relative_and_multi_hop(self):
        fetch, calls = self._fetcher(
            {("bili2233.cn", "/Aa1"): (301, "https://b23.tv/Bb2"), ("b23.tv", "/Bb2"): (302, f"//www.bilibili.com/video/{X}")}
        )
        out = run(L.resolve_short_link("https://bili2233.cn/Aa1", fetch=fetch))
        self.assertEqual(out, f"https://www.bilibili.com/video/{X}")
        self.assertEqual(len(calls), 2)

    def test_ssrf_rejections(self):
        cases = [
            ("https://b23.tv/x1", (302, "http://127.0.0.1/admin")),
            ("https://b23.tv/x2", (302, "https://evil.com/video/BV1")),
            ("https://b23.tv/x3", (302, "https://www.bilibili.com.evil.com/x")),
            ("https://b23.tv/x4", (302, "https://user@www.bilibili.com/x")),
            ("https://b23.tv/x5", (302, "https://www.bilibili.com:8443/x")),
            ("https://b23.tv/x6", (302, "file:///etc/passwd")),
            ("https://b23.tv/x7", (200, None)),  # 无效短码实测返回 200
            ("https://b23.tv/x8", (302, None)),
        ]
        for url, resp in cases:
            with self.subTest(url=url, resp=resp):
                fetch, _ = self._fetcher({("b23.tv", "/" + url.rsplit("/", 1)[1]): resp})
                with self.assertRaises(L.ShortLinkError):
                    run(L.resolve_short_link(url, fetch=fetch))

    def test_never_requests_non_short_hosts(self):
        def fetch(host, path, timeout):  # 不应被调用
            raise AssertionError("不应发请求")

        for url in ("https://evil.com/abc", "https://b23.tv/../../x", "https://b23.tv/abc/def", "https://b23.tv:8080/abc"):
            with self.subTest(url=url), self.assertRaises(L.ShortLinkError):
                run(L.resolve_short_link(url, fetch=fetch))
        # bilibili.com 本身直接返回，不发请求
        self.assertEqual(run(L.resolve_short_link(BV_URL, fetch=fetch)), BV_URL)

    def test_too_many_hops(self):
        fetch, _ = self._fetcher({("b23.tv", "/Loop1"): (302, "https://b23.tv/Loop1")})
        with self.assertRaises(L.ShortLinkError):
            run(L.resolve_short_link("https://b23.tv/Loop1", fetch=fetch, max_hops=3))

    def test_network_errors_wrapped(self):
        def fetch(host, path, timeout):
            raise ConnectionResetError("x")

        with self.assertRaises(L.ShortLinkError):
            run(L.resolve_short_link("https://b23.tv/Err1", fetch=fetch))

    def test_internal_fetch_refuses_other_hosts(self):
        with self.assertRaises(L.ShortLinkError):
            L._fetch_location("evil.com", "/x", 1)

    def test_resolve_all_merges_and_strips_tracking(self):
        loc = f"https://www.bilibili.com/video/{X}?p=1&share_medium=iphone&mid=SECRET_UID"
        fetch, _ = self._fetcher({("b23.tv", "/Tst0005"): (302, loc), ("b23.tv", "/Dead001"): (200, None)})
        refs = L.extract_video_links(
            f"[哔哩哔哩] 标题E：已观看1万次 链接: https://b23.tv/Tst0005 还有 {BV_URL} 和 b23.tv/Dead001", include_unsupported=True
        )
        out = run(L.resolve_all(refs, fetch=fetch))
        ok = [r for r in out if r.supported]
        bad = [r for r in out if not r.supported]
        self.assertEqual([r.key_str for r in ok], [f"bilibili:{X}:p1"])
        self.assertEqual(ok[0].url, BV_URL)
        self.assertIn("标题E", ok[0].title_hint or "")
        self.assertNotIn("SECRET_UID", repr(ok[0]))
        self.assertEqual(len(bad), 1)
        self.assertIn("200", bad[0].reason)

    def test_short_link_to_non_video(self):
        fetch, _ = self._fetcher({("b23.tv", "/Live001"): (302, "https://live.bilibili.com/123?x=1")})
        r = run(L.resolve_ref(L.classify_url("https://b23.tv/Live001"), fetch=fetch))
        self.assertFalse(r.supported)
        self.assertEqual(r.kind, "live_room")


if __name__ == "__main__":
    unittest.main()
