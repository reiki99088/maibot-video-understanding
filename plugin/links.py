"""B站 / YouTube 链接抽取、分类、规范化与短链解析（纯标准库，可离线单测）。

安全约定：
- 交给子进程的只能是 ``VideoRef.url``，它由白名单 host 加正则取出的 id **重建**，
  群友的原始字符串（以及追踪参数、分享者 UID）不会进入 argv、日志或提示词。
- 短链解析只向 ``b23.tv`` / ``bili2233.cn`` 发不跟随重定向的请求，
  ``Location`` 必须落在 ``*.bilibili.com`` 内，再分类一次（防 SSRF）。

参考：docs/research/07-链接形态与提取参考实现.md
"""

from __future__ import annotations

import asyncio
import http.client
import json
import re
import ssl
from dataclasses import dataclass, replace
from typing import Any, Callable, Iterable, Optional
from urllib.parse import parse_qs, unquote, urljoin, urlsplit

__all__ = [
    "VideoRef",
    "ShortLinkError",
    "classify_url",
    "extract_video_links",
    "extract_from_message",
    "dedupe",
    "resolve_short_link",
    "resolve_ref",
    "resolve_all",
    "platform_label",
]

SHORT_HOSTS = frozenset({"b23.tv", "bili2233.cn"})
BILI_HOSTS = frozenset({"bilibili.com", "www.bilibili.com", "m.bilibili.com"})
YT_HOSTS = frozenset(
    {
        "youtube.com",
        "www.youtube.com",
        "m.youtube.com",
        "music.youtube.com",
        "youtube-nocookie.com",
        "www.youtube-nocookie.com",
    }
)
BV = r"[Bb][Vv]1[1-9A-HJ-NP-Za-km-z]{9}"  # BV1 + 9 位 base58，共 12 位
YT_ID = r"[A-Za-z0-9_-]{11}"


@dataclass(frozen=True)
class VideoRef:
    """一条被识别出的视频引用。``supported=False`` 表示认识但不处理（附 ``reason``）。"""

    platform: str  # "bilibili" | "youtube"
    kind: str  # video | bangumi | short | shorts | live；拒绝类见 reason
    video_id: str  # BV… / av123 / ep123 / 11 位 id / 短码
    url: str  # 规范化 URL —— 唯一允许交给子进程的值
    raw: str = ""  # 原始命中片段，仅调试用，不要写日志（可能含分享者 UID）
    is_short_link: bool = False  # 来源域是 b23.tv / bili2233.cn / youtu.be
    needs_resolve: bool = False  # 必须先 resolve_short_link()
    page: Optional[int] = None  # 分 P，>=2 才有值
    start_seconds: Optional[int] = None
    title_hint: Optional[str] = None  # 卡片/文本里的标题：不可信，仅展示
    supported: bool = True
    reason: str = ""

    @property
    def key(self) -> tuple[str, str, int]:
        """去重键 ``(platform, video_id, page)``。"""
        return (self.platform, self.video_id, self.page or 1)

    @property
    def key_str(self) -> str:
        platform, vid, page = self.key
        return f"{platform}:{vid}:p{page}"


def platform_label(platform: str) -> str:
    return {"bilibili": "B站", "youtube": "YouTube"}.get(platform, platform)


def _int(s: Any, lo: int = 0, hi: int = 10**7) -> Optional[int]:
    try:
        v = int(float(s))
    except (TypeError, ValueError, OverflowError):
        return None
    return v if lo <= v <= hi else None


def _no(platform: str, kind: str, raw: str, reason: str, vid: str = "") -> VideoRef:
    return VideoRef(platform, kind, vid, "", raw, supported=False, reason=reason)


def _bili_video(vid: str, q: dict[str, str], raw: str, short: bool = False) -> VideoRef:
    vid = ("BV" if vid[:2].lower() == "bv" else "av") + vid[2:]
    page = _int(q.get("p") or q.get("page"), 2, 5000)
    url = f"https://www.bilibili.com/video/{vid}/" + (f"?p={page}" if page else "")
    return VideoRef("bilibili", "video", vid, url, raw, short, False, page, _int(q.get("t")))


# ───────── B站分类 ─────────
_B_VIDEO = re.compile(rf"^/(?:s/)?video/({BV}|[Aa][Vv]\d{{1,12}})(?![A-Za-z0-9])")
_B_PGC = re.compile(r"^/bangumi/play/(ep|ss)(\d{1,12})(?![0-9])")
_B_DIRECT = re.compile(rf"^/(?:({BV}|[Aa][Vv]\d{{1,12}})|(ep|ss)(\d{{1,12}}))(?![A-Za-z0-9])")
_B_CODE = re.compile(r"^/([A-Za-z0-9]{4,16})/?$")
_B_NO = (
    ("/read/", "article", "专栏文章，不是视频"),
    ("/opus/", "dynamic", "动态/图文，不是视频"),
    ("/dynamic/", "dynamic", "动态，不是视频"),
    ("/audio/", "audio", "音频，不支持"),
    ("/cheese/", "cheese", "付费课程，不支持"),
    ("/blackboard/", "activity", "活动页，不是视频"),
    ("/festival/", "activity", "活动页缺少 bvid"),
    ("/bangumi/media/", "season", "番剧介绍页，请发具体一集"),
)
_B_NO_HOST = {
    "live.bilibili.com": ("live_room", "直播间，不是视频"),
    "t.bilibili.com": ("dynamic", "动态，不是视频"),
    "space.bilibili.com": ("space", "个人空间，不是视频"),
}


def _pgc(prefix: str, num: str, raw: str, short: bool) -> VideoRef:
    if prefix == "ss":
        return _no("bilibili", "season", raw, "番剧整季(ss)，请发具体一集(ep)", "ss" + num)
    return VideoRef("bilibili", "bangumi", "ep" + num, f"https://www.bilibili.com/bangumi/play/ep{num}", raw, short)


def _classify_bili(host: str, path: str, q: dict[str, str], raw: str) -> VideoRef:
    if host in SHORT_HOSTS:
        m = _B_DIRECT.match(path)
        if m:
            return _bili_video(m.group(1), q, raw, True) if m.group(1) else _pgc(m.group(2), m.group(3), raw, True)
        m = _B_CODE.match(path)
        if m:
            return VideoRef("bilibili", "short", m.group(1), f"https://{host}/{m.group(1)}", raw, True, True)
        return _no("bilibili", "other", raw, "无法识别的短链")
    bvid = q.get("bvid") or ""
    if host in BILI_HOSTS:
        m = _B_VIDEO.match(path)
        if m:
            return _bili_video(m.group(1), q, raw)
        m = _B_PGC.match(path)
        if m:
            return _pgc(m.group(1), m.group(2), raw, False)
        if re.fullmatch(BV, bvid) and re.match(r"^/(festival|list|medialist)/", path):
            return _bili_video(bvid, q, raw)
        for prefix, kind, why in _B_NO:
            if path.startswith(prefix):
                return _no("bilibili", kind, raw, why)
        if path.startswith("/dynamic"):
            return _no("bilibili", "dynamic", raw, "动态，不是视频")
    elif host == "player.bilibili.com":
        if re.fullmatch(BV, bvid):
            return _bili_video(bvid, q, raw)
        if re.fullmatch(r"\d{1,12}", q.get("aid") or ""):
            return _bili_video("av" + q["aid"], q, raw)
    kind, why = _B_NO_HOST.get(host, ("other", "不是 B 站视频页"))
    return _no("bilibili", kind, raw, why)


# ───────── YouTube 分类 ─────────
_Y_PATH = re.compile(rf"^/(shorts|live|embed|v|e)/({YT_ID})(?![A-Za-z0-9_-])")
_Y_BE = re.compile(rf"^/({YT_ID})(?![A-Za-z0-9_-])")


def _yt_time(s: Optional[str]) -> Optional[int]:
    m = re.fullmatch(r"(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s?)?", s or "")
    if not m or not any(m.groups()):
        return None
    h, mi, se = (int(x or 0) for x in m.groups())
    return _int(h * 3600 + mi * 60 + se)


def _yt(vid: str, kind: str, q: dict[str, str], frag: str, raw: str, short: bool = False) -> VideoRef:
    t = _yt_time(q.get("t") or q.get("start") or q.get("time_continue") or (frag[2:] if frag.startswith("t=") else ""))
    return VideoRef("youtube", kind, vid, f"https://www.youtube.com/watch?v={vid}", raw, short, False, None, t)


def _classify_yt(host: str, path: str, q: dict[str, str], frag: str, raw: str) -> VideoRef:
    if host == "youtu.be":
        m = _Y_BE.match(path)
        return _yt(m.group(1), "video", q, frag, raw, True) if m else _no("youtube", "other", raw, "无法识别的 youtu.be 链接")
    if path.rstrip("/") == "/watch":
        if re.fullmatch(YT_ID, q.get("v") or ""):
            return _yt(q["v"], "video", q, frag, raw)
        return _no("youtube", "playlist", raw, "缺少视频 id（纯播放列表不支持）")
    m = _Y_PATH.match(path)
    if m and m.group(2) not in ("videoseries", "live_stream"):  # 恰好 11 位的保留字
        return _yt(m.group(2), {"shorts": "shorts", "live": "live"}.get(m.group(1), "video"), q, frag, raw)
    if path.startswith(("/playlist", "/embed/videoseries")):
        return _no("youtube", "playlist", raw, "播放列表，不支持")
    if path.startswith(("/@", "/channel/", "/c/", "/user/")):
        return _no("youtube", "channel", raw, "频道页，不是视频")
    return _no("youtube", "other", raw, "不是 YouTube 视频页")


def classify_url(url: str) -> Optional[VideoRef]:
    """None = 不在白名单域；``supported=False`` = 认识但不是可理解的视频。"""
    if not isinstance(url, str) or not url:
        return None
    raw = url
    if not re.match(r"https?://", url, re.I):
        if "://" in url[:16]:
            return None  # 其他协议
        url = "https://" + url.lstrip("/")
    try:
        sp = urlsplit(url)
        host, port = (sp.hostname or "").lower().rstrip("."), sp.port
    except ValueError:
        return None
    if sp.username or sp.password or port not in (None, 80, 443):
        return None
    q = {k: v[-1] for k, v in parse_qs(sp.query).items()}
    if host in SHORT_HOSTS or host == "bilibili.com" or host.endswith(".bilibili.com"):
        return _classify_bili(host, sp.path or "/", q, raw)
    if host in YT_HOSTS or host == "youtu.be":
        return _classify_yt(host, sp.path or "/", q, sp.fragment, raw)
    return None


# ───────── 抽取层 ─────────
_HOSTS = r"(?:[A-Za-z0-9-]+\.)*(?:bilibili\.com|b23\.tv|bili2233\.cn|youtube\.com|youtube-nocookie\.com|youtu\.be)"
# 带协议时 host 必须紧跟 ://（挡 https://evil.com/b23.tv/x、https://b23.tv@evil.com）；
# 无协议时左侧不能是 字母数字 . @ / _ = -；路径字符集仅 ASCII，
# 中文/全角标点/逗号/括号/方括号/引号/反斜杠天然截断（处理 "…链接[image]]" 粘连）。
URL_RE = re.compile(
    rf"(?:https?://|(?<![A-Za-z0-9.@/_=-]))({_HOSTS}(?::\d{{1,5}})?)(?![A-Za-z0-9-]|\.[A-Za-z0-9]|@)"
    r"((?:[/?#][A-Za-z0-9._~/?#@!$&*+;=%:-]*)?)",
    re.I,
)
ANY_URL_RE = re.compile(r"https?://[A-Za-z0-9._~/?#@!$&*+;=%:,()-]+", re.I)
BARE_BV_RE = re.compile(rf"(?<![A-Za-z0-9]){BV}(?![A-Za-z0-9])")
_ENT = re.compile(r"&(amp|quot|#\d{1,7}|#[xX][0-9a-fA-F]{1,6});")  # 只认带分号的实体
_ESC = re.compile("(?:" + re.escape(chr(92)) + r")+(/|u00[0-7][0-9a-fA-F])")  # \/  \\\/  &
_TITLE = (
    re.compile(r"\[小程序\]\s*[^：:\n]{1,20}[：:]\s*(.{1,200}?)\s*链接[:：]\s*$", re.S),  # snowluma miniapp_01
    re.compile(r"\[[^\[\]\n]{1,20}\]\s*(.{1,200}?)[：:][^：:\n]{0,80}链接[:：]\s*$", re.S),  # snowluma tuwen.lua
    re.compile(r"【([^【】\n]{1,200})】\s*$"),  # PC 网页复制
)
_URL_KEYS = ("qqdocurl", "jumpUrl", "jump_url", "url", "musicUrl")
_TRAILING_PUNCT = ".;:!?,"


def _ent(m: re.Match[str]) -> str:
    n = m.group(1)
    if n in ("amp", "quot"):
        return "&" if n == "amp" else chr(34)
    cp = int(n[2:], 16) if n[1] in "xX" else int(n[1:])
    return chr(cp) if 0 < cp < 0xD800 else m.group(0)


def _esc(m: re.Match[str]) -> str:
    s = m.group(1)
    return chr(int(s[1:], 16)) if s[0] == "u" else s


def _variants(text: str) -> list[str]:
    out = [text]
    for _ in range(4):  # 多层转义：CQ 码套 JSON 套 JSON
        nxt = _ESC.sub(_esc, _ENT.sub(_ent, out[-1]))
        if nxt == out[-1]:
            break
        out.append(nxt)
    if re.search("%3A%2F%2F", out[-1], re.I):  # 被整体 urlencode 塞进别的 URL 参数
        out.append(unquote(out[-1]))
    return out


def _title_before(text: str, pos: int) -> Optional[str]:
    window = text[max(0, pos - 300) : pos]
    for pat in _TITLE:
        m = pat.search(window)
        if m:
            title = m.group(1).strip()
            return title[:200] or None
    return None


def _scan(text: str, hint: Optional[str] = None) -> list[VideoRef]:
    out: list[VideoRef] = []
    for m in URL_RE.finditer(text):
        ref = classify_url("https://" + m.group(1) + m.group(2).rstrip(_TRAILING_PUNCT))
        if ref:
            out.append(replace(ref, raw=m.group(0)[:300], title_hint=hint or _title_before(text, m.start())))

    def blank(mm: re.Match[str]) -> str:  # URL 内部的 BV 不再当裸 BV
        return " " * len(mm.group(0))

    for m in BARE_BV_RE.finditer(URL_RE.sub(blank, ANY_URL_RE.sub(blank, text))):
        out.append(replace(_bili_video(m.group(0), {}, m.group(0)), title_hint=hint))
    return out


def _walk(obj: Any, out: list[VideoRef], depth: int = 0) -> None:
    if depth > 12:
        return
    if isinstance(obj, dict):
        hint = None
        if any(k in obj for k in _URL_KEYS):
            # miniapp_01: desc 是视频标题（title 是应用名）；tuwen/structmsg: title 是视频标题
            a, b = ("desc", "title") if "qqdocurl" in obj else ("title", "desc")
            hint = next((obj[k].strip()[:200] for k in (a, b) if isinstance(obj.get(k), str) and obj[k].strip()), None)
        for k, v in obj.items():
            if isinstance(v, str):
                _walk_str(v, out, depth, hint if k in _URL_KEYS else None)
            else:
                _walk(v, out, depth + 1)
    elif isinstance(obj, list):
        for v in obj[:500]:
            _walk(v, out, depth + 1)
    elif isinstance(obj, str):
        _walk_str(obj, out, depth, None)


def _walk_str(s: str, out: list[VideoRef], depth: int, hint: Optional[str]) -> None:
    if s.lstrip()[:1] in ("{", "[") and depth <= 12:  # 字符串里再套一层 JSON（json 段的 data.data）
        try:
            _walk(json.loads(s), out, depth + 1)
            return
        except (ValueError, RecursionError):
            pass  # 不是 JSON / 已损坏 → 正则兜底
    for v in reversed(_variants(s)):  # 先扫解码最彻底的版本：&amp;p=2 之类以解码结果为准
        out.extend(_scan(v, hint))


def dedupe(refs: Iterable[VideoRef]) -> list[VideoRef]:
    """同一视频（短链直达 / 长链 / 裸 BV / 不同追踪参数）合并；保留首次出现顺序并补全字段。"""
    merged: dict[tuple[Any, ...], VideoRef] = {}
    for r in refs:
        k = (r.supported, *r.key, "" if r.supported else (r.raw or r.reason))
        o = merged.get(k)
        merged[k] = (
            r
            if o is None
            else replace(
                o,
                title_hint=o.title_hint or r.title_hint,
                is_short_link=o.is_short_link and r.is_short_link,
                start_seconds=r.start_seconds if o.start_seconds is None else o.start_seconds,
            )
        )
    return list(merged.values())


def extract_video_links(text_or_json: Any, *, include_unsupported: bool = False, max_len: int = 200_000) -> list[VideoRef]:
    """纯文本 / CQ 码 / (多层转义的) JSON 字符串 / 嵌套 JSON → 去重、规范化后的 VideoRef 列表。"""
    if isinstance(text_or_json, (dict, list)):
        found: list[VideoRef] = []
        _walk(text_or_json, found, 0)
        refs = dedupe(found)
        return refs if include_unsupported else [r for r in refs if r.supported]
    if not isinstance(text_or_json, str):
        return []
    text = text_or_json[:max_len]
    found = []
    _walk_str(text, found, 0, None)
    for m in re.finditer(r"\[CQ:json,data=([^\]]+)\]", text):
        _walk_str(_ENT.sub(_ent, m.group(1)), found, 0, None)
    refs = dedupe(found)
    return refs if include_unsupported else [r for r in refs if r.supported]


# ───────── 消息结构（MessageDict）遍历 ─────────


def _segments_text_refs(segments: Any, refs: list[VideoRef], reply_ids: list[str], depth: int = 0) -> None:
    if depth > 6 or not isinstance(segments, list):
        return
    for seg in segments[:200]:
        if not isinstance(seg, dict):
            continue
        typ = str(seg.get("type") or "")
        data = seg.get("data")
        if typ == "text" and isinstance(data, str):
            refs.extend(extract_video_links(data, include_unsupported=True))
        elif typ == "forward" and isinstance(data, list):
            for node in data[:200]:
                if isinstance(node, dict):
                    _segments_text_refs(node.get("content"), refs, reply_ids, depth + 1)
        elif typ == "reply" and isinstance(data, dict):
            content = data.get("target_message_content")
            if isinstance(content, str):
                refs.extend(extract_video_links(content, include_unsupported=True))
            target = data.get("target_message_id")
            if target not in (None, ""):
                reply_ids.append(str(target))
        elif typ == "dict" and isinstance(data, (dict, list, str)):
            refs.extend(extract_video_links(data, include_unsupported=True))


def extract_from_message(message: Any) -> tuple[list[VideoRef], list[str]]:
    """从 Host 的 MessageDict 里取视频引用。

    顺序：小程序卡片原始 JSON（``platform_card_payloads``）→ 消息段（含合并转发节点、
    回复预览）→ ``processed_plain_text`` 兜底。返回 ``(refs, 被回复消息 id 列表)``，
    后者供调用方对被引用消息再查一次。
    """
    refs: list[VideoRef] = []
    reply_ids: list[str] = []
    if not isinstance(message, dict):
        return refs, reply_ids
    info = message.get("message_info")
    extra = info.get("additional_config") if isinstance(info, dict) else None
    if isinstance(extra, str):
        try:
            extra = json.loads(extra)
        except ValueError:
            extra = None
    if isinstance(extra, dict):
        payloads = extra.get("platform_card_payloads")
        if isinstance(payloads, list):
            for item in payloads[:20]:
                payload = item.get("payload") if isinstance(item, dict) else None
                if payload is not None:
                    refs.extend(extract_video_links(payload, include_unsupported=True))
    _segments_text_refs(message.get("raw_message"), refs, reply_ids)
    if not refs:
        text = message.get("processed_plain_text")
        if isinstance(text, str):
            refs.extend(extract_video_links(text, include_unsupported=True))
    return dedupe(refs), reply_ids


# ───────── 短链解析 ─────────
_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"

FetchLocation = Callable[[str, str, float], tuple[int, Optional[str]]]


class ShortLinkError(Exception):
    pass


def _fetch_location(host: str, path: str, timeout: float) -> tuple[int, Optional[str]]:
    """只向固定短链域发请求；不跟随重定向、不读 body、不走代理。"""
    if host not in SHORT_HOSTS:  # 双保险：调用方已校验
        raise ShortLinkError("不是 B 站短链域")
    for method in ("HEAD", "GET"):
        conn = http.client.HTTPSConnection(host, 443, timeout=timeout, context=ssl.create_default_context())
        try:
            conn.request(method, path, headers={"User-Agent": _UA, "Accept": "*/*"})
            resp = conn.getresponse()
            if method == "HEAD" and resp.status in (405, 501):
                continue
            return resp.status, resp.getheader("Location")
        finally:
            conn.close()
    return 0, None


async def resolve_short_link(
    url: str,
    *,
    timeout: float = 8.0,
    max_hops: int = 3,
    fetch: Optional[FetchLocation] = None,
) -> str:
    """b23.tv / bili2233.cn 短链 → ``*.bilibili.com`` 落地 URL（含追踪参数，须再过 classify_url）。

    防 SSRF：只请求白名单短域；Location 只接受 短域(继续) 或 *.bilibili.com(结束，且不去请求它)。
    """
    fetcher = fetch or _fetch_location
    cur = url if re.match(r"https?://", url, re.I) else "https://" + url.lstrip("/")
    for _ in range(max_hops):
        try:
            sp = urlsplit(cur)
            host, port = (sp.hostname or "").lower().rstrip("."), sp.port
        except ValueError:
            raise ShortLinkError("URL 非法") from None
        if sp.scheme.lower() not in ("http", "https") or sp.username or sp.password or port not in (None, 80, 443):
            raise ShortLinkError("URL 非法")
        if host == "bilibili.com" or host.endswith(".bilibili.com"):
            return cur
        m = re.match(r"^/([A-Za-z0-9]{1,16})/?$", sp.path)
        if host not in SHORT_HOSTS or not m:
            raise ShortLinkError("不是 B 站短链，或重定向目标不在白名单内")
        try:
            status, loc = await asyncio.wait_for(asyncio.to_thread(fetcher, host, "/" + m.group(1), timeout), timeout + 2)
        except ShortLinkError:
            raise
        except (OSError, asyncio.TimeoutError, http.client.HTTPException, ssl.SSLError) as exc:
            raise ShortLinkError(f"短链请求失败: {type(exc).__name__}") from None
        if status not in (301, 302, 303, 307, 308) or not loc:
            raise ShortLinkError(f"短链无效或已失效 (HTTP {status})")  # 无效短码实测返回 200
        cur = urljoin(f"https://{host}/", loc.strip())
    raise ShortLinkError("重定向次数过多")


async def resolve_ref(ref: VideoRef, **kw: Any) -> VideoRef:
    if not ref.needs_resolve:
        return ref
    try:
        got = classify_url(await resolve_short_link(ref.url, **kw))
    except ShortLinkError as exc:
        return replace(ref, supported=False, needs_resolve=False, reason=str(exc))
    if got is None or got.needs_resolve:
        return replace(ref, supported=False, needs_resolve=False, reason="短链指向非 B 站页面")
    # 落地页的 raw 含分享者 UID 等追踪参数，丢弃，只保留原短链片段
    return replace(got, raw=ref.raw, is_short_link=True, title_hint=ref.title_hint)


async def resolve_all(refs: Iterable[VideoRef], **kw: Any) -> list[VideoRef]:
    """解析全部短链后再去重（短链与长链指向同一视频时在这一步合并）。"""
    refs = list(refs)
    if not refs:
        return []
    return dedupe(await asyncio.gather(*(resolve_ref(r, **kw) for r in refs)))
