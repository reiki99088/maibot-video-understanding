"""任务去重、并发闸门、同步等待预算与后台回灌。

- 同一视频（去重键）的并发请求合并到同一个任务；
- 全局 ``concurrency`` 路并行（默认 1），另有排队上限 ``queue_size``（默认 3）；
- 工具先在同步预算内等结果；超时就登记后台回灌，任务完成后对每个登记的聊天流
  ``maisaka.context.append`` 注入结果 + ``maisaka.proactive.trigger`` 唤醒 planner；
  **失败也要回灌**，否则 planner 会一直等；
- Runner 重启会丢后台任务（不做恢复）。
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Awaitable, Callable, Optional

__all__ = [
    "JobOutcome",
    "Job",
    "QueueFullError",
    "JobManager",
    "RateLimiter",
    "BackgroundNotifier",
    "SOURCE_KIND",
]

logger = logging.getLogger("plugin.local.video-understanding.jobs")

SOURCE_KIND = "plugin:local.video-understanding"
CONTEXT_MAX_CHARS = 2800  # 避开 tool_result_condense 的 3000 字阈值


@dataclass
class JobOutcome:
    """一个视频任务的结果（成功或失败都有）。``content`` 是给 planner 的文本。"""

    ok: bool
    content: str
    video_key: str = ""
    title: str = ""
    error_kind: str = ""
    from_cache: bool = False
    record: Optional[dict[str, Any]] = None  # 成功时的客观理解记录（M2 见闻消化的输入）
    reason: str = ""  # 失败时给人看的原因（不含给 planner 的提示语）


class QueueFullError(Exception):
    pass


@dataclass
class _Subscriber:
    stream_id: str
    deliver: Callable[[str, JobOutcome], Awaitable[None]]


@dataclass
class Job:
    key: str
    future: "asyncio.Future[JobOutcome]"
    created_at: float = field(default_factory=time.time)
    started_at: Optional[float] = None
    task: Optional["asyncio.Task[None]"] = None
    subscribers: list[_Subscriber] = field(default_factory=list)
    label: str = ""

    @property
    def done(self) -> bool:
        return self.future.done()

    @property
    def running(self) -> bool:
        return self.started_at is not None and not self.done


class JobManager:
    """按去重键管理视频任务。所有方法都在同一个事件循环里调用（插件 Runner 的循环）。"""

    def __init__(self, *, concurrency: int = 1, queue_size: int = 3) -> None:
        self.concurrency = max(1, int(concurrency))
        self.queue_size = max(0, int(queue_size))
        self._sem = asyncio.Semaphore(self.concurrency)
        self._jobs: dict[str, Job] = {}
        self._delivery_tasks: set[asyncio.Task[Any]] = set()
        self._closed = False

    # ── 查询 ──
    def get(self, key: str) -> Optional[Job]:
        job = self._jobs.get(key)
        return job if job and not job.done else None

    def active_count(self) -> int:
        return sum(1 for j in self._jobs.values() if not j.done)

    def snapshot(self) -> list[dict[str, Any]]:
        return [
            {"key": j.key, "label": j.label, "running": j.running, "subscribers": len(j.subscribers)}
            for j in self._jobs.values()
            if not j.done
        ]

    # ── 提交 ──
    def submit(self, key: str, work: Callable[[], Awaitable[JobOutcome]], *, label: str = "") -> tuple[Job, bool]:
        """返回 ``(job, is_new)``；同键任务进行中时合并。容量满抛 ``QueueFullError``。"""
        if self._closed:
            raise QueueFullError("插件正在卸载")
        existing = self.get(key)
        if existing is not None:
            return existing, False
        if self.active_count() >= self.concurrency + self.queue_size:
            raise QueueFullError("排队的视频太多")
        loop = asyncio.get_running_loop()
        job = Job(key=key, future=loop.create_future(), label=label)
        self._jobs[key] = job
        job.task = asyncio.create_task(self._run(job, work), name=f"video-job:{key}")
        return job, True

    async def _run(self, job: Job, work: Callable[[], Awaitable[JobOutcome]]) -> None:
        outcome: JobOutcome
        try:
            async with self._sem:
                job.started_at = time.time()
                outcome = await work()
        except asyncio.CancelledError:
            outcome = JobOutcome(False, "视频没能看完：插件被重载或停止了。", video_key=job.key, error_kind="cancelled")
            self._finish(job, outcome)
            raise
        except Exception as exc:  # work 应自行兜底；这里是最后一道保险
            logger.exception("视频任务异常：%s", job.label or job.key)
            outcome = JobOutcome(
                False, f"视频没能看成：内部错误（{type(exc).__name__}）。", video_key=job.key, error_kind="internal"
            )
        self._finish(job, outcome)

    def _finish(self, job: Job, outcome: JobOutcome) -> None:
        if not job.future.done():
            job.future.set_result(outcome)
        if self._jobs.get(job.key) is job:
            del self._jobs[job.key]
        subs, job.subscribers = job.subscribers, []
        for sub in subs:
            self._spawn_delivery(sub, outcome)

    def _spawn_delivery(self, sub: _Subscriber, outcome: JobOutcome) -> None:
        async def _go() -> None:
            try:
                await sub.deliver(sub.stream_id, outcome)
            except Exception:
                logger.exception("后台回灌失败")

        t = asyncio.create_task(_go(), name="video-job-deliver")
        self._delivery_tasks.add(t)
        t.add_done_callback(self._delivery_tasks.discard)

    # ── 等待 ──
    async def wait(self, job: Job, timeout: float) -> Optional[JobOutcome]:
        """在预算内等结果；超时返回 None，不取消任务。"""
        if job.future.done():
            return job.future.result()
        done, _ = await asyncio.wait({job.future}, timeout=max(0.0, timeout))
        return job.future.result() if done else None

    def subscribe(self, job: Job, stream_id: str, deliver: Callable[[str, JobOutcome], Awaitable[None]]) -> None:
        """登记后台回灌；同一聊天流只登记一次。任务若已结束则立即回灌。"""
        sub = _Subscriber(stream_id, deliver)
        if job.future.done():
            self._spawn_delivery(sub, job.future.result())
            return
        if any(s.stream_id == stream_id for s in job.subscribers):
            return
        job.subscribers.append(sub)

    # ── 生命周期 ──
    async def shutdown(self, timeout: float = 10.0) -> None:
        self._closed = True
        tasks = [j.task for j in self._jobs.values() if j.task and not j.task.done()]
        for t in tasks:
            t.cancel()
        if tasks:
            await asyncio.wait(tasks, timeout=timeout)
        if self._delivery_tasks:
            await asyncio.wait(list(self._delivery_tasks), timeout=timeout)


class RateLimiter:
    """每日配额（按本地日期重置）+ 每个聊天流的冷却。只统计真正新开的观看任务，缓存命中不计。重启即清零。"""

    def __init__(self, daily_quota: int = 30, cooldown_seconds: float = 60.0, *, clock: Callable[[], float] = time.time):
        self.daily_quota = int(daily_quota)
        self.cooldown_seconds = float(cooldown_seconds)
        self._clock = clock
        self._day: Optional[date] = None
        self._count = 0
        self._last: dict[str, float] = {}

    def _roll(self) -> None:
        today = date.fromtimestamp(self._clock())
        if today != self._day:
            self._day, self._count = today, 0

    def check(self, stream_id: str) -> Optional[str]:
        """返回拒绝原因；None 表示放行。"""
        self._roll()
        if self.daily_quota > 0 and self._count >= self.daily_quota:
            return f"今天已经看了 {self._count} 个视频，达到每日上限"
        last = self._last.get(stream_id)
        if last is not None and self.cooldown_seconds > 0:
            wait = self.cooldown_seconds - (self._clock() - last)
            if wait > 0:
                return f"刚看过一个视频，请 {int(wait) + 1} 秒后再试"
        return None

    def record(self, stream_id: str) -> None:
        self._roll()
        self._count += 1
        self._last[stream_id] = self._clock()

    @property
    def used_today(self) -> int:
        self._roll()
        return self._count


class BackgroundNotifier:
    """后台任务完成后：``context.append`` 注入完整结果 + ``proactive.trigger`` 唤醒 planner。

    ``maisaka`` 是 ``self.ctx.maisaka``（鸭子类型：``.context.append`` / ``.proactive.trigger``）。
    """

    def __init__(self, maisaka: Any, *, source_kind: str = SOURCE_KIND) -> None:
        self.maisaka = maisaka
        self.source_kind = source_kind

    @staticmethod
    def context_text(outcome: JobOutcome) -> str:
        head = "[视频理解结果·后台完成]" if outcome.ok else "[视频理解结果·后台失败]"
        text = f"{head}\n{outcome.content}".strip()
        if len(text) > CONTEXT_MAX_CHARS:
            text = text[: CONTEXT_MAX_CHARS - 12].rstrip() + "\n…（已截断）"
        return text

    @staticmethod
    def intent(outcome: JobOutcome) -> str:
        title = f"《{outcome.title}》" if outcome.title else ""
        if outcome.ok:
            return (
                f"你之前用 watch_video 请求观看的视频{title}已经看完，完整结果在上下文里那条"
                "「[视频理解结果·后台完成]」消息中。请结合当时的群聊决定是否回应、怎么回应；"
                "如果话题已经过去或没人在等，可以不说话。"
            )
        return (
            f"你之前用 watch_video 请求观看的视频{title}没能看成，原因见上下文里那条"
            "「[视频理解结果·后台失败]」消息。如果之前答应过群友去看，可以简短说明没看成；不要编造视频内容。"
        )

    async def deliver(self, stream_id: str, outcome: JobOutcome) -> bool:
        text = self.context_text(outcome)
        ok = True
        try:
            res = await self.maisaka.context.append(
                stream_id,
                [{"type": "text", "data": text}],
                visible_text=text,
                source_kind=self.source_kind,
            )
            if isinstance(res, dict) and res.get("success") is False:
                ok = False
                logger.warning("context.append 失败：%s", str(res.get("error"))[:200])
        except Exception as exc:
            ok = False
            logger.warning("context.append 异常：%s", exc)
        try:
            res = await self.maisaka.proactive.trigger(
                stream_id,
                self.intent(outcome),
                reason="视频理解完成" if outcome.ok else "视频理解失败",
                priority="normal",
            )
            if isinstance(res, dict) and res.get("success") is False:
                ok = False
                logger.warning("proactive.trigger 失败：%s", str(res.get("error"))[:200])
        except Exception as exc:
            ok = False
            logger.warning("proactive.trigger 异常：%s", exc)
        return ok
