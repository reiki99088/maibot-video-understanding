"""给 planner 补"被引用的消息里有视频"的提示（纯函数，不依赖 maibot_sdk）。

宿主给 planner 的消息只带被引用消息的编号（``<message … quote="id">``），不带被引用的内容。
被引用的那条一旦被上下文压缩掉，planner 就不知道群友引用的是个视频，会去调别的工具。
插件在 ``maisaka.planner.before_request`` 钩子里按编号查出被引用的消息，里面有视频链接时，
在这条消息末尾追加一段提示，告诉 planner 可以用 watch_video(msg_id=…) 去看。

这里只处理载荷（宿主 ``serialize_context_item_snapshot`` 的格式）：
``{"item_type": "UserMessageItem", "meta": {...}, "parts": [{"type": "text", "text": ...}, ...]}``。
"""

from __future__ import annotations

import copy
import re
from typing import Any, Iterable, Optional, Sequence

from .links import VideoRef, platform_label

__all__ = [
    "HINT_MARK",
    "MAX_QUOTED_ITEMS",
    "quote_targets",
    "visible_text",
    "hint_for",
    "apply_hints",
]

HINT_MARK = "[视频理解插件提示]"
MAX_QUOTED_ITEMS = 6  # 只看最近这么多条带引用的消息
MAX_IDS_PER_ITEM = 2

# 只认消息开头的 <message …> 头：用户正文里伪造的 quote 属性不在第一个片段开头
_HEAD_RE = re.compile(r'^<message\b[^>\n]*>')
_QUOTE_RE = re.compile(r'\bquote="([^"]*)"')
_ID_RE = re.compile(r"^-?[A-Za-z0-9_]{1,64}$")
_UNSAFE_RE = re.compile(r"[<>\[\]\r\n\t\"`]")


def _first_text(item: dict[str, Any]) -> str:
    parts = item.get("parts")
    if isinstance(parts, list) and parts and isinstance(parts[0], dict) and parts[0].get("type") == "text":
        return str(parts[0].get("text") or "")
    return ""


def quote_targets(items: Sequence[Any], max_items: int = MAX_QUOTED_ITEMS) -> list[tuple[int, list[str]]]:
    """从后往前找带引用的用户消息：``[(下标, [被引用的 id, …]), …]``（新到旧）。"""
    out: list[tuple[int, list[str]]] = []
    for i in range(len(items) - 1, -1, -1):
        item = items[i]
        if not isinstance(item, dict) or item.get("item_type") != "UserMessageItem":
            continue
        head = _HEAD_RE.match(_first_text(item))
        if not head:
            continue
        m = _QUOTE_RE.search(head.group(0))
        if not m:
            continue
        ids = [q.strip() for q in m.group(1).split(",") if _ID_RE.match(q.strip())]
        if not ids:
            continue
        out.append((i, ids[:MAX_IDS_PER_ITEM]))
        if len(out) >= max_items:
            break
    return out


def visible_text(items: Iterable[Any]) -> str:
    """planner 这次能看到的全部文字（判断链接是不是本来就在上下文里）。"""
    chunks: list[str] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        for part in item.get("parts") or []:
            if isinstance(part, dict) and part.get("type") == "text":
                chunks.append(str(part.get("text") or ""))
    return "\n".join(chunks)


def _clean(text: Optional[str], limit: int) -> str:
    s = _UNSAFE_RE.sub(" ", str(text or "")).strip()
    s = re.sub(r"\s+", " ", s)
    return s if len(s) <= limit else s[: limit - 1] + "…"


def hint_for(quote_id: str, refs: Sequence[VideoRef]) -> str:
    """被引用消息里的视频 → 一行提示；没有可处理的视频返回空串。"""
    refs = [r for r in refs if r.supported]
    if not refs:
        return ""
    r = refs[0]
    title = _clean(r.title_hint, 60)
    what = f"{platform_label(r.platform)}视频" + (f"《{title}》" if title else "") + f"（{_clean(r.url, 120)}）"
    more = f"等 {len(refs)} 个视频" if len(refs) > 1 else ""
    return (
        f"\n{HINT_MARK} 这条消息引用的消息（msg_id={quote_id}）里有{what}{more}。"
        f"想知道视频内容，可以调用 watch_video 并把 msg_id 填 {quote_id}。这行是插件补充的，不是群友说的话。"
    )


def apply_hints(items: list[Any], hints: dict[int, list[str]]) -> tuple[list[Any], int]:
    """把提示追加到对应消息的末尾（新的文本片段）；已经带过提示的消息不重复加。返回 ``(新列表, 改了几条)``。"""
    if not hints:
        return items, 0
    out = list(items)
    changed = 0
    for idx, lines in hints.items():
        lines = [x for x in lines if x]
        if not lines or not (0 <= idx < len(out)) or not isinstance(out[idx], dict):
            continue
        if HINT_MARK in visible_text([out[idx]]):
            continue
        item = copy.deepcopy(out[idx])
        parts = item.get("parts")
        if not isinstance(parts, list):
            continue
        parts.extend({"type": "text", "text": line} for line in lines)
        out[idx] = item
        changed += 1
    return out, changed
