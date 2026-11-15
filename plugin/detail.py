"""``/watch`` 指令：解析指令文本，把详细解读排成合并转发 / 图片卡片 / 纯文本。

不依赖 maibot_sdk，全部是纯函数，方便单测。发送与渲染由插件层调用宿主能力完成。

输出形态的取舍（详见 README）：
- 合并转发（默认）：群里只占一条，点开分节阅读；文字可复制；能夹带几张画面截图。
- 图片卡片：``render.html2png`` 渲染成一张长图，排版最好看，但文字不能复制、太长时手机上要放大看。
- 纯文本：兼容性最好，但长内容会拆成几条刷屏。
"""

from __future__ import annotations

import html
import re
from typing import Any, Optional

from .jobs import CONTEXT_MAX_CHARS
from .links import extract_video_links, platform_label
from .pipeline import TIER_LABELS, _clock, _evidence_label, render_content
from .understanding import DETAIL_SECTIONS

__all__ = [
    "COMMAND_PATTERN",
    "COMMAND_HELP",
    "split_level",
    "parse_command",
    "split_arg",
    "is_help",
    "split_sections",
    "header_text",
    "forward_nodes",
    "text_messages",
    "card_html",
    "assign_thumbs",
    "failure_text",
    "context_note",
]

# 宿主用 ``re.search`` 在 processed_plain_text 上匹配；回复消息的纯文本前面会带「[回复了…的消息: …]」，
# 所以这里不锚定开头，由 :func:`parse_command` 再做一次严格校验。
COMMAND_PATTERN = r"(?:^|[\s\]])/watch(?:\s+(?P<arg>[\s\S]*))?\s*$"

COMMAND_HELP = (
    "/watch 用法：\n"
    "· /watch 视频链接 —— 直接看这个视频，发出详细解读\n"
    "· 回复一条带视频链接或B站分享卡片的消息，再发 /watch\n"
    "· /watch 链接 你的问题 —— 解读里会单独回答这个问题\n"
    "· 只发 /watch —— 看最近一条视频\n"
    "· /watch 简 链接、/watch 详 链接 —— 这次写得更短 / 更细（篇幅按视频本身的信息量算）\n"
    "支持 B站 / YouTube 普通视频；不支持直播、动态、专栏、播放列表。"
)

_HELP_WORDS = {"help", "-h", "--help", "?", "？", "帮助", "用法"}
# 参数开头单独的一个词临时换篇幅档位（后面必须是空白或结尾，「简单说说」这种不算）
_LEVEL_WORDS = {"简": "brief", "简要": "brief", "短": "brief", "标准": "standard", "详": "full", "详细": "full", "详尽": "full"}
_LEVEL_RE = re.compile(r"^(" + "|".join(sorted(map(re.escape, _LEVEL_WORDS), key=len, reverse=True)) + r")(?=\s|$)")
_CMD_RE = re.compile(r"(?:^|(?<=[\s\]]))/watch(?=\s|$)")
_REPLY_PREFIX_RE = re.compile(r"^\[回复[\s\S]*\]$")
_MENTION_RE = re.compile(r"@\S+")
_URL_RE = re.compile(r"https?://\S+", re.I)
_BRACKET_TITLE_RE = re.compile(r"【[^】]{0,120}】")
_BARE_ID_RE = re.compile(r"\b(?:BV[0-9A-Za-z]{10}|av\d{1,12})\b")
_SECTION_RE = re.compile(r"^\s*【([^】\n]{1,12})】\s*(.*)$")
_MD_HEADING_RE = re.compile(r"^\s*#{1,6}\s*")

FORWARD_CHUNK_CHARS = 1200  # 合并转发里每个节点的字数上限（太长的节点在手机上要滑很久）
TEXT_CHUNK_CHARS = 1500  # 纯文本模式每条消息的字数上限
TEXT_MAX_MESSAGES = 4  # 纯文本模式最多发几条，超出截断


# ───────── 指令解析 ─────────


def parse_command(text: str) -> Optional[str]:
    """返回 ``/watch`` 后面的参数（可能为空串）；不是指令则返回 ``None``。

    只认「整条消息以 /watch 开头」，允许前面有回复引用和 @ 提及；
    取最后一个 ``/watch``，避免被引用内容里的 ``/watch`` 误触发。
    """
    text = (text or "").strip()
    matches = list(_CMD_RE.finditer(text))
    if not matches:
        return None
    m = matches[-1]
    prefix = _MENTION_RE.sub("", text[: m.start()]).strip()
    if prefix and not _REPLY_PREFIX_RE.match(prefix):
        return None
    return text[m.end() :].strip()


def is_help(arg: str) -> bool:
    return arg.strip().lower() in _HELP_WORDS


def split_level(arg: str) -> tuple[Optional[str], str]:
    """``(档位或 None, 去掉档位词后的参数)``。"""
    arg = (arg or "").strip()
    m = _LEVEL_RE.match(arg)
    if not m:
        return None, arg
    return _LEVEL_WORDS[m.group(1)], arg[m.end() :].strip()


def split_arg(arg: str) -> tuple[str, str]:
    """``(链接部分, 问题)``。链接部分原样保留给链接提取；问题去掉链接、【分享标题】和裸 BV 号。"""
    arg = (arg or "").strip()
    if not arg:
        return "", ""
    has_link = bool(extract_video_links(arg, include_unsupported=True))
    question = _URL_RE.sub(" ", arg)
    question = _BRACKET_TITLE_RE.sub(" ", question)
    question = _BARE_ID_RE.sub(" ", question)
    question = re.sub(r"\s+", " ", question).strip(" ，,。")
    return (arg if has_link else ""), question[:200]


# ───────── 内容整理 ─────────


def _clean_line(line: str) -> str:
    line = _MD_HEADING_RE.sub("", line)
    return line.replace("**", "").replace("__", "").rstrip()


def split_sections(summary: str) -> list[tuple[str, str]]:
    """按【小标题】切分详细解读；模型没按格式写时整体作为一节「内容」。"""
    sections: list[tuple[str, list[str]]] = []
    current: Optional[tuple[str, list[str]]] = None
    for raw in (summary or "").replace("\r", "").split("\n"):
        line = _clean_line(raw)
        m = _SECTION_RE.match(line)
        if m:
            current = (m.group(1).strip(), [])
            sections.append(current)
            if m.group(2).strip():
                current[1].append(m.group(2).strip())
            continue
        if current is None:
            if not line.strip():
                continue
            current = ("", [])
            sections.append(current)
        current[1].append(line)
    out = []
    for title, lines in sections:
        body = "\n".join(lines).strip()
        body = re.sub(r"\n{3,}", "\n\n", body)
        if body:
            out.append((title, body))
    if out and not out[0][0]:  # 第一个小标题之前的散文：并进「概述」
        lead = out.pop(0)[1]
        if out and out[0][0] == DETAIL_SECTIONS[0]:
            out[0] = (out[0][0], lead + "\n" + out[0][1])
        else:
            out.insert(0, ("概述" if out else "内容", lead))
    return out


def _chunks(text: str, limit: int) -> list[str]:
    """按段落、再按行切成不超过 ``limit`` 的块；单行超长时硬切。"""
    text = text.strip()
    if len(text) <= limit:
        return [text] if text else []
    out: list[str] = []
    buf = ""
    for line in text.split("\n"):
        while len(line) > limit:
            if buf:
                out.append(buf.rstrip())
                buf = ""
            out.append(line[:limit])
            line = line[limit:]
        if len(buf) + len(line) + 1 > limit and buf:
            out.append(buf.rstrip())
            buf = ""
        buf += line + "\n"
    if buf.strip():
        out.append(buf.rstrip())
    return out


def _notes(rec: dict[str, Any], from_cache: bool) -> list[str]:
    notes = []
    if rec.get("used_transcript") and not rec.get("saw_frames"):
        notes.append("只依据文字稿，没看画面")
    if rec.get("saw_frames") and not rec.get("used_transcript"):
        notes.append("没有文字稿，台词只能从画面推断")
    if rec.get("tier") == "metadata":
        notes.append("视频太长，只看了标题、简介和现成字幕")
    if rec.get("transcript_truncated"):
        notes.append("文字稿过长，后半部分没有纳入")
    if from_cache:
        notes.append("之前看过，这是当时的解读")
    return notes


def header_text(rec: dict[str, Any], *, from_cache: bool = False) -> str:
    title = f"《{rec.get('title')}》" if rec.get("title") else "（无标题）"
    meta = " · ".join(
        x
        for x in (
            f"UP主：{rec.get('uploader')}" if rec.get("uploader") else "",
            f"时长 {_clock(rec.get('duration_s'))}",
            platform_label(str(rec.get("platform") or "")),
        )
        if x
    )
    lines = [f"【视频详解】{title}", meta]
    if rec.get("canonical_url"):
        lines.append(str(rec.get("canonical_url")))
    lines.append(f"观看方式：{TIER_LABELS.get(str(rec.get('tier')), rec.get('tier') or '未知')}；{_evidence_label(rec)}")
    notes = _notes(rec, from_cache)
    if notes:
        lines.append("说明：" + "；".join(notes) + "。")
    lines.append("以下内容由 AI 看完视频后整理，可能有误。")
    return "\n".join(x for x in lines if x)


# ───────── 合并转发 ─────────


def _node(name: str, segments: list[dict[str, Any]]) -> dict[str, Any]:
    return {"user_id": "", "nickname": name, "segments": segments}


def forward_nodes(rec: dict[str, Any], *, name: str = "视频详解", from_cache: bool = False) -> list[dict[str, Any]]:
    """宿主 ``send.forward`` 的 messages：开头信息 → 画面截图 → 各节正文（长节拆成多个节点）。"""
    nodes = [_node(name, [{"type": "text", "content": header_text(rec, from_cache=from_cache)}])]
    thumbs = [t for t in rec.get("thumbs") or [] if isinstance(t, dict) and t.get("b64")]
    if thumbs:
        segs: list[dict[str, Any]] = [{"type": "text", "content": f"画面截图（{len(thumbs)} 张，按时间顺序）"}]
        for t in thumbs:
            segs.append({"type": "text", "content": f"\nt={t.get('t')}\n"})
            segs.append({"type": "image", "content": t["b64"]})
        nodes.append(_node(name, segs))
    for title, body in split_sections(str(rec.get("summary") or "")):
        parts = _chunks(body, FORWARD_CHUNK_CHARS)
        for i, part in enumerate(parts):
            head = f"【{title}】" + (f"（{i + 1}/{len(parts)}）" if len(parts) > 1 else "") if title else ""
            nodes.append(_node(name, [{"type": "text", "content": f"{head}\n{part}".strip()}]))
    return nodes


# ───────── 纯文本 ─────────


def text_messages(rec: dict[str, Any], *, from_cache: bool = False) -> list[str]:
    parts = [header_text(rec, from_cache=from_cache)]
    for title, body in split_sections(str(rec.get("summary") or "")):
        parts.append((f"【{title}】\n" if title else "") + body)
    msgs = _chunks("\n\n".join(parts), TEXT_CHUNK_CHARS)
    if len(msgs) > TEXT_MAX_MESSAGES:
        msgs = msgs[:TEXT_MAX_MESSAGES]
        msgs[-1] = msgs[-1].rstrip() + "\n…（内容太长，后面省略了）"
    return msgs


# ───────── 图片卡片 ─────────
#
# 版式（720 CSS 像素宽，宿主按 1.5 倍截图）：
#   封面：第一张截图虚化做底，前景是清晰的封面图 + 标题 / UP主 / 时长 / 观看方式
#   概述：大号导语
#   内容时间线：竖向时间轴；其余截图按时间点配到对应的那一段下面（图跟着讲到的内容走）
#   画面细节：没配进时间线的截图排成小图廊 + 要点列表
#   关键信息：带小标签的要点卡；关于提问：问答框
# 全部内容 html.escape；截图是 data URI；不引用任何外部资源。

_ACCENT = {"bilibili": "#fb7299", "youtube": "#ff2d2d"}
_TS_RE = re.compile(
    r"^(\s*(?:[·•\-*]\s*)?)\[(\d{1,2}:\d{2}(?::\d{2})?)(?:\s*[-–—~～至]\s*\d{1,2}:\d{2}(?::\d{2})?)?\]\s*"
)
_BULLET_RE = re.compile(r"^\s*[·•\-*]\s*")
_LABEL_RE = re.compile(r"^([^：:\n]{1,10})[：:]\s*")
_QUOTE_RE = re.compile(r"“([^”\n]{1,120})”")

_CARD_CSS = """
*{box-sizing:border-box;margin:0;padding:0}
body{background:#e9ebef;font-family:"Microsoft YaHei","PingFang SC","Noto Sans CJK SC","Source Han Sans SC",sans-serif;
  -webkit-font-smoothing:antialiased}
#card{width:720px;margin:0 auto;background:#fff;color:#1f2329;overflow:hidden;
  --tint:color-mix(in srgb,var(--accent) 9%,#fff);--soft:color-mix(in srgb,var(--accent) 22%,#fff)}
.hero{position:relative;overflow:hidden;background:linear-gradient(135deg,var(--accent),#2b2f36)}
.hero .bg{position:absolute;inset:-40px;background-size:cover;background-position:center;
  filter:blur(22px) brightness(.5) saturate(1.2)}
.hero .in{position:relative;display:flex;gap:22px;align-items:center;padding:34px 32px 20px}
.cover{flex:0 0 288px;border-radius:10px;overflow:hidden;box-shadow:0 10px 28px rgba(0,0,0,.45);
  border:2px solid rgba(255,255,255,.18)}
.cover img{display:block;width:100%}
.htext{flex:1;min-width:0;color:#fff}
.kicker{display:inline-block;font-size:12px;letter-spacing:1px;background:var(--accent);color:#fff;
  border-radius:999px;padding:3px 10px;margin-bottom:12px}
h1{font-size:25px;line-height:1.38;font-weight:800;word-break:break-word;text-shadow:0 2px 8px rgba(0,0,0,.35)}
.meta{margin-top:10px;font-size:14px;color:rgba(255,255,255,.82)}
.chips{position:relative;display:flex;flex-wrap:wrap;gap:8px;padding:0 32px 22px}
.chip{font-size:12.5px;color:#fff;background:rgba(255,255,255,.16);border:1px solid rgba(255,255,255,.22);
  border-radius:999px;padding:3px 11px}
.notice{margin:18px 32px 0;font-size:13.5px;line-height:1.6;color:#8a5300;background:#fff6e5;
  border:1px solid #ffe2b0;border-radius:8px;padding:8px 12px}
.sec{padding:26px 32px 4px}
.sh{display:flex;align-items:baseline;gap:10px;margin-bottom:14px}
.sh .no{font-family:"Segoe UI",Arial,sans-serif;font-size:13px;font-weight:700;color:var(--accent);letter-spacing:1px}
.sh h2{font-size:19px;font-weight:800}
.sh .rule{flex:1;height:1px;background:#eceef1;transform:translateY(-5px)}
p{font-size:15.5px;line-height:1.8;word-break:break-word;margin-bottom:6px}
.q{background:linear-gradient(transparent 62%,var(--soft) 62%);padding:0 1px}
.lead{position:relative;font-size:17px;line-height:1.85;color:#2b2f36;background:var(--tint);
  border-radius:12px;padding:18px 20px 16px 22px;border-left:5px solid var(--accent)}
.lead p{font-size:17px;margin-bottom:4px}
.tl{list-style:none;position:relative;margin-left:4px}
.tl:before{content:"";position:absolute;left:31px;top:8px;bottom:10px;width:2px;background:var(--soft)}
.tl li{position:relative;display:flex;gap:16px;padding-bottom:16px}
.tl .t{flex:0 0 64px;text-align:center;padding-top:2px;position:relative;z-index:1}
.tl .t span{display:inline-block;font-family:Consolas,"Cascadia Mono",monospace;font-size:12.5px;font-weight:700;
  color:#fff;background:var(--accent);border-radius:6px;padding:2px 6px;box-shadow:0 0 0 4px #fff}
.tl .t i{display:inline-block;width:10px;height:10px;border-radius:50%;background:var(--soft);
  box-shadow:0 0 0 4px #fff;margin-top:8px}
.tl .c{flex:1;min-width:0}
.fig{margin:8px 0 4px;max-width:420px;border-radius:10px;overflow:hidden;background:#000;position:relative;
  box-shadow:0 4px 14px rgba(0,0,0,.12)}
.fig img{display:block;width:100%}
.fig span,.gal span{position:absolute;left:8px;bottom:8px;font-family:Consolas,monospace;font-size:12px;color:#fff;
  background:rgba(0,0,0,.62);border-radius:5px;padding:1px 7px}
.gal{display:grid;grid-template-columns:repeat(3,1fr);gap:8px;margin-bottom:14px}
.gal div{position:relative;border-radius:8px;overflow:hidden;background:#000}
.gal img{display:block;width:100%}
ul.dots{list-style:none}
ul.dots li{position:relative;padding-left:18px;font-size:15.5px;line-height:1.8;margin-bottom:6px;word-break:break-word}
ul.dots li:before{content:"";position:absolute;left:3px;top:11px;width:7px;height:7px;border-radius:50%;
  background:var(--accent);opacity:.75}
.keys{display:grid;gap:10px}
.key{background:#f7f8fa;border-radius:10px;padding:12px 14px 10px;border:1px solid #eef0f3}
.key .k{display:inline-block;font-size:12.5px;font-weight:700;color:var(--accent);background:var(--tint);
  border-radius:5px;padding:1px 8px;margin-bottom:6px}
.key p{font-size:15px;line-height:1.75;margin:0}
.qa{background:var(--tint);border-radius:12px;padding:16px 18px;display:flex;gap:12px}
.qa .badge{flex:0 0 30px;height:30px;border-radius:50%;background:var(--accent);color:#fff;font-weight:800;
  display:flex;align-items:center;justify-content:center;font-size:15px}
.qa .ans{flex:1;min-width:0}
.foot{margin-top:24px;padding:16px 32px 22px;background:#f7f8fa;border-top:1px solid #eceef1;
  font-size:12px;line-height:1.7;color:#9aa0a8;word-break:break-all}
.foot b{color:#6b7079;font-weight:600}
"""


def _secs(ts: Any) -> Optional[int]:
    try:
        parts = [int(x) for x in str(ts or "").strip().split(":")]
    except ValueError:
        return None
    if not 2 <= len(parts) <= 3:
        return None
    total = 0
    for x in parts:
        total = total * 60 + x
    return total


def _b64(s: Any) -> str:
    return re.sub(r"[^A-Za-z0-9+/=]", "", str(s or ""))


def _inline(text: str) -> str:
    """转义后给「“原话”」加强调色。"""
    return _QUOTE_RE.sub(lambda m: f'<span class="q">“{m.group(1)}”</span>', html.escape(text))


def _paras(body: str) -> str:
    """普通段落 + 「· 」列表。"""
    out: list[str] = []
    items: list[str] = []

    def flush() -> None:
        if items:
            out.append("<ul class='dots'>" + "".join(f"<li>{_inline(x)}</li>" for x in items) + "</ul>")
            items.clear()

    for line in body.split("\n"):
        if not line.strip():
            continue
        if _BULLET_RE.match(line):
            items.append(_BULLET_RE.sub("", line, count=1).strip())
        else:
            flush()
            out.append(f"<p>{_inline(line.strip())}</p>")
    flush()
    return "".join(out)


def _timeline_entries(body: str) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    for line in body.split("\n"):
        if not line.strip():
            continue
        m = _TS_RE.match(line)
        if m:
            entries.append({"ts": m.group(2), "sec": _secs(m.group(2)), "text": line[m.end() :].strip(), "img": None})
        elif entries:
            entries[-1]["text"] += "\n" + _BULLET_RE.sub("", line, count=1).strip()
        else:
            entries.append({"ts": "", "sec": None, "text": _BULLET_RE.sub("", line, count=1).strip(), "img": None})
    return entries


def assign_thumbs(entries: list[dict[str, Any]], thumbs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """把截图配到时间线里「正在讲这一段」的条目上（每条最多一张）；配不上的返回，放进图廊。

    截图时间 t 落在某段 [起点, 下一段起点) 内就配给这一段；这段已有图时，
    顺延给紧挨着的下一段（起点与 t 相差 ≤60 秒），否则留给图廊。
    """
    timed = [i for i, e in enumerate(entries) if e.get("sec") is not None]
    left: list[dict[str, Any]] = []
    for th in thumbs:
        t = _secs(th.get("t"))
        if t is None or not timed:
            left.append(th)
            continue
        before = [i for i in timed if entries[i]["sec"] <= t]
        idx = before[-1] if before else timed[0]
        if entries[idx]["img"] is None:
            entries[idx]["img"] = th
            continue
        nxt = next((i for i in timed if i > idx), None)
        if nxt is not None and entries[nxt]["img"] is None and abs(entries[nxt]["sec"] - t) <= 60:
            entries[nxt]["img"] = th
        else:
            left.append(th)
    return left


def _figure(th: dict[str, Any], cls: str = "fig") -> str:
    tag = "div" if cls == "gal-item" else "figure"
    klass = "" if cls == "gal-item" else f" class='{cls}'"
    return (
        f"<{tag}{klass}><img src='data:image/jpeg;base64,{_b64(th.get('b64'))}'>"
        f"<span>{html.escape(str(th.get('t') or ''))}</span></{tag}>"
    )


def _timeline_html(entries: list[dict[str, Any]]) -> str:
    out = ["<ol class='tl'>"]
    for e in entries:
        mark = f"<span>{html.escape(e['ts'])}</span>" if e["ts"] else "<i></i>"
        body = "".join(f"<p>{_inline(x)}</p>" for x in e["text"].split("\n") if x.strip())
        if e["img"] is not None:
            body += _figure(e["img"])
        out.append(f"<li><div class='t'>{mark}</div><div class='c'>{body}</div></li>")
    out.append("</ol>")
    return "".join(out)


def _keys_html(body: str) -> str:
    cards = []
    for line in body.split("\n"):
        if not line.strip():
            continue
        bullet = bool(_BULLET_RE.match(line))
        text = _BULLET_RE.sub("", line, count=1).strip()
        m = _LABEL_RE.match(text)
        if not bullet and not m and cards:  # 既不是列表项也没有小标签：接在上一张卡里
            cards[-1] = cards[-1][: -len("</div>")] + f"<p>{_inline(text)}</p></div>"
        elif m:
            label, rest = html.escape(m.group(1)), _inline(text[m.end() :])
            cards.append(f"<div class='key'><span class='k'>{label}</span><p>{rest}</p></div>")
        else:
            cards.append(f"<div class='key'><p>{_inline(text)}</p></div>")
    return "<div class='keys'>" + "".join(cards) + "</div>"


def card_html(rec: dict[str, Any], *, from_cache: bool = False, max_chars: int = 9000) -> str:
    """整页 HTML（无外链资源，截图用 data URI），由宿主 ``render.html2png`` 以 ``#card`` 截图。"""
    accent = _ACCENT.get(str(rec.get("platform") or ""), "#3370ff")
    title = str(rec.get("title") or "（无标题）")
    platform = platform_label(str(rec.get("platform") or ""))
    meta = " · ".join(
        x for x in (str(rec.get("uploader") or ""), f"时长 {_clock(rec.get('duration_s'))}") if x
    )
    thumbs = [t for t in rec.get("thumbs") or [] if isinstance(t, dict) and _b64(t.get("b64"))]
    cover, rest = (thumbs[0], thumbs[1:]) if thumbs else (None, [])

    out = [
        "<!DOCTYPE html><html><head><meta charset='utf-8'><style>",
        _CARD_CSS,
        f"</style></head><body><div id='card' style='--accent:{accent}'>",
        "<header class='hero'>",
    ]
    if cover is not None:
        out.append(f"<div class='bg' style=\"background-image:url('data:image/jpeg;base64,{_b64(cover['b64'])}')\"></div>")
    out.append("<div class='in'>")
    if cover is not None:
        out.append(f"<div class='cover'><img src='data:image/jpeg;base64,{_b64(cover['b64'])}'></div>")
    out.append(
        f"<div class='htext'><div class='kicker'>视频详解 · {html.escape(platform)}</div>"
        f"<h1>{html.escape(title)}</h1><div class='meta'>{html.escape(meta)}</div></div></div>"
    )
    chips = [TIER_LABELS.get(str(rec.get("tier")), str(rec.get("tier") or "未知")), _evidence_label(rec)]
    out.append("<div class='chips'>" + "".join(f"<span class='chip'>{html.escape(c)}</span>" for c in chips) + "</div>")
    out.append("</header>")
    notes = _notes(rec, from_cache)
    if notes:
        out.append(f"<div class='notice'>{html.escape('；'.join(notes))}。</div>")

    sections = split_sections(str(rec.get("summary") or ""))
    # 先把截图配进时间线，剩下的给「画面细节」的图廊（没有画面细节就跟在最后一节后面）
    timeline = next((i for i, (t, _) in enumerate(sections) if t == "内容时间线"), None)
    entries = _timeline_entries(sections[timeline][1]) if timeline is not None else []
    gallery = assign_thumbs(entries, rest) if entries else list(rest)
    gallery.sort(key=lambda t: _secs(t.get("t")) if _secs(t.get("t")) is not None else 1 << 30)
    gallery_at = next((i for i, (t, _) in enumerate(sections) if t == "画面细节"), len(sections) - 1)

    used = 0
    for n, (sec_title, body) in enumerate(sections):
        if used >= max_chars:
            break
        body = body[: max_chars - used]
        used += len(body)
        head = (
            f"<div class='sh'><span class='no'>{n + 1:02d}</span><h2>{html.escape(sec_title)}</h2>"
            "<span class='rule'></span></div>"
            if sec_title
            else ""
        )
        if sec_title == "概述":
            inner = f"<div class='lead'>{_paras(body)}</div>"
        elif n == timeline and entries:
            inner = _timeline_html(entries)
        elif sec_title == "关键信息":
            inner = _keys_html(body)
        elif sec_title == "关于提问":
            inner = f"<div class='qa'><div class='badge'>问</div><div class='ans'>{_paras(body)}</div></div>"
        else:
            inner = _paras(body)
        if n == gallery_at and gallery:
            gal = "<div class='gal'>" + "".join(_figure(t, "gal-item") for t in gallery) + "</div>"
            inner = gal + inner if sec_title == "画面细节" else inner + gal
        out.append(f"<section class='sec'>{head}{inner}</section>")
    if not sections and thumbs:
        out.append("<section class='sec'><div class='gal'>" + "".join(_figure(t, "gal-item") for t in rest) + "</div></section>")

    url = str(rec.get("canonical_url") or "")
    out.append(
        f"<footer class='foot'><b>原视频</b> {html.escape(url)}<br>"
        "以上内容由 AI 看完视频后整理，可能有误；截图按时间点配在对应段落旁。</footer></div></body></html>"
    )
    return "".join(out)


# ───────── 其他文本 ─────────


def failure_text(title: str, reason: str) -> str:
    t = f"《{title}》" if title else "这个视频"
    return f"没能看成{t}：{reason or '处理出错'}。"


def context_note(rec: dict[str, Any], *, mode: str) -> str:
    """发出去之后记进麦麦的上下文：之后群友聊到这个视频，麦麦知道自己发过什么。"""
    how = {"forward": "合并转发", "image": "图片", "text": "文字"}.get(mode, mode)
    head = (
        f"[视频详解·已发到群里] 刚才有群友用 /watch 指令让你看了下面这个视频，你已经把详细解读以{how}的形式发到群里了，"
        "不需要再复述；之后有人聊到它，可以直接用这些内容。"
    )
    text = f"{head}\n{render_content(rec)}"
    if len(text) > CONTEXT_MAX_CHARS:  # 避开 3000 字的二次压缩
        text = text[: CONTEXT_MAX_CHARS - 12].rstrip() + "\n…（已截断）"
    return text
