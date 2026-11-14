"""开放范围：群白名单（空 = 对所有会话关闭）+ 是否开放私聊。

planner hook（``maisaka.planner.before_request``）只拿得到 ``session_id``，拿不到群号，
所以这里维护一张 ``session_id → (是否群聊, 群号)`` 的映射：
- 工具被调用时 Host 会注入 ``stream_id`` 与 ``group_id``，顺手学习；
- 另由插件在后台用 ``chat.get_all_streams`` 定期刷新（hook 里不做任何 RPC，保证不拖慢 planner）。
未知会话一律视为不开放（工具被隐藏；即使被调用，handler 也会拒绝）。

日志里不输出群号。
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Iterable, Optional

__all__ = ["AccessPolicy", "SessionInfo", "filter_tool_definitions", "tool_def_name"]


@dataclass(frozen=True)
class SessionInfo:
    is_group: bool
    group_id: str = ""


def _norm_ids(values: Iterable[Any]) -> frozenset[str]:
    out = set()
    for v in values or ():
        s = str(v).strip()
        if s:
            out.add(s)
    return frozenset(out)


class AccessPolicy:
    def __init__(self, allowed_groups: Iterable[Any] = (), allow_private: bool = False, *, refresh_interval: float = 300.0):
        self.allowed_groups = _norm_ids(allowed_groups)
        self.allow_private = bool(allow_private)
        self.refresh_interval = float(refresh_interval)
        self._sessions: dict[str, SessionInfo] = {}
        self._last_refresh = 0.0

    def update(self, allowed_groups: Iterable[Any], allow_private: bool) -> None:
        self.allowed_groups = _norm_ids(allowed_groups)
        self.allow_private = bool(allow_private)

    @property
    def closed(self) -> bool:
        return not self.allowed_groups and not self.allow_private

    # ── 判定 ──
    def allowed_ids(self, *, group_id: str = "", is_group: Optional[bool] = None) -> bool:
        gid = str(group_id or "").strip()
        if is_group is None:
            is_group = bool(gid)
        if is_group:
            return gid in self.allowed_groups
        return self.allow_private

    def allowed_session(self, session_id: str) -> Optional[bool]:
        """已知会话返回 True/False；未知返回 None（调用方按不开放处理并安排刷新）。"""
        info = self._sessions.get(str(session_id or ""))
        if info is None:
            return None
        return self.allowed_ids(group_id=info.group_id, is_group=info.is_group)

    # ── 学习与刷新 ──
    def learn(self, session_id: str, *, group_id: str = "", is_group: Optional[bool] = None) -> None:
        sid = str(session_id or "").strip()
        if not sid:
            return
        gid = str(group_id or "").strip()
        self._sessions[sid] = SessionInfo(bool(gid) if is_group is None else bool(is_group), gid)

    def learn_streams(self, streams: Any) -> int:
        """吃 ``chat.get_all_streams`` 的返回（列表，元素含 session_id/stream_id、group_id、is_group_session）。"""
        n = 0
        if not isinstance(streams, list):
            return 0
        for s in streams:
            if not isinstance(s, dict):
                continue
            sid = str(s.get("session_id") or s.get("stream_id") or "").strip()
            if not sid:
                continue
            gid = str(s.get("group_id") or "").strip()
            is_group = s.get("is_group_session")
            if is_group is None:
                is_group = bool(gid) or str(s.get("chat_type") or "").lower() == "group"
            self._sessions[sid] = SessionInfo(bool(is_group), gid)
            n += 1
        self._last_refresh = time.monotonic()
        return n

    def needs_refresh(self, now: Optional[float] = None) -> bool:
        now = time.monotonic() if now is None else now
        return now - self._last_refresh >= self.refresh_interval

    def refresh_due_for_unknown(self, now: Optional[float] = None, min_gap: float = 30.0) -> bool:
        now = time.monotonic() if now is None else now
        return now - self._last_refresh >= min_gap


def tool_def_name(tool: Any) -> str:
    if not isinstance(tool, dict):
        return ""
    fn = tool.get("function")
    if isinstance(fn, dict) and fn.get("name"):
        return str(fn.get("name"))
    return str(tool.get("name") or "")


def filter_tool_definitions(tools: Any, names: Iterable[str]) -> tuple[Any, int]:
    """返回 ``(过滤后的列表, 移除个数)``；非列表原样返回。"""
    if not isinstance(tools, list):
        return tools, 0
    drop = set(names)
    kept = [t for t in tools if tool_def_name(t) not in drop]
    return kept, len(tools) - len(kept)
