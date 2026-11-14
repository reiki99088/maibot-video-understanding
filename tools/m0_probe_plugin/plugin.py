"""M0 探针插件（local.vu-m0-probe）：只在征得同意后装进运行中的 MaiBot，跑完即卸载。

验证 PLAN §8 M0 里必须在 Runner 内部做的几项，结果写 ``<data_dir>/m0_results.json`` 并打日志：

- M0-1：``vlm`` 槽位一次接受 12 张图（合成的编号图，要求模型按顺序读出编号）。
- M0-2：Runner 里 ``create_subprocess_exec`` 调 watch.py 全流程、PATH 前置是否生效。
- M0-7：Runner 里调 claude CLI：stdin 传提示词、只读本次帧目录、12 帧 + 长文字稿、超时杀进程树。
- M0-6：``maisaka.planner.before_request`` 的 modified_kwargs 在本实例生效（EARLY 钩子加一个标记工具，
  LATE 钩子确认看得到并删掉它——标记工具不会到达模型）。
- M0-5：``maisaka.context.append`` 注入的内容进入下一轮 planner 输入（只在配置的 ``target_group``
  会话里注入一条中性标记，**不调用** proactive.trigger，不发消息；之后在 before_request 的 items 里找标记）。

被测代码直接从项目目录 ``C:\\CodeSpace\\maibot-video-understanding\\plugin`` 只读导入（不写 .pyc）。
日志与结果文件不含群号、QQ号、令牌、Cookie。
"""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import shutil
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Optional

from maibot_sdk import Field, HookHandler, MaiBotPlugin, PluginConfigBase
from maibot_sdk.types import ErrorPolicy, HookMode, HookOrder

MARKER_TOOL = "vu_m0_probe_marker"


class PluginSection(PluginConfigBase):
    __ui_label__ = "插件"
    enabled: bool = Field(default=True, description="是否启用")
    config_version: str = Field(default="1.0.0", description="配置版本（勿改）")


class ProbeSection(PluginConfigBase):
    __ui_label__ = "探针"
    project_dir: str = Field(default="C:/CodeSpace/maibot-video-understanding", description="视频理解项目目录（只读导入被测代码）")
    start_delay_seconds: int = Field(default=20, description="加载后等多久开始跑（等其它插件就绪）")
    run_vlm: bool = Field(default=True, description="M0-1：vlm 12 张图")
    run_watch: bool = Field(default=True, description="M0-2：Runner 内调 watch.py")
    run_claude: bool = Field(default=True, description="M0-7：Runner 内调 claude CLI")
    watch_test_url: str = Field(default="https://www.youtube.com/watch?v=jNQXAC9IVRw", description="M0-2 用的短视频")
    target_group: str = Field(default="", description="M0-5 注入标记的群号；留空则跳过 M0-5")


class ProbeConfig(PluginConfigBase):
    plugin: PluginSection = Field(default_factory=PluginSection)
    probe: ProbeSection = Field(default_factory=ProbeSection)


class M0ProbePlugin(MaiBotPlugin):
    config_model = ProbeConfig

    def __init__(self) -> None:
        super().__init__()
        self.results: dict[str, Any] = {"started_at": time.strftime("%Y-%m-%d %H:%M:%S")}
        self._task: Optional[asyncio.Task[None]] = None
        self._marker = f"vu-m0-{secrets.token_hex(3)}"
        self._target_session: Optional[str] = None
        self._appended_at: Optional[float] = None
        self._hook_calls = 0
        self._mods: dict[str, Any] = {}

    # ───────── 生命周期 ─────────

    async def on_load(self) -> None:
        if not self.config.plugin.enabled:
            return
        self._task = asyncio.create_task(self._run_all(), name="vu-m0-probe")
        self.ctx.logger.info("M0 探针已加载，%d 秒后开始", self.config.probe.start_delay_seconds)

    async def on_unload(self) -> None:
        if self._task and not self._task.done():
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
        self._save()

    def _save(self) -> None:
        try:
            d = Path(self.ctx.paths.data_dir)
            d.mkdir(parents=True, exist_ok=True)
            (d / "m0_results.json").write_text(json.dumps(self.results, ensure_ascii=False, indent=1), encoding="utf-8")
        except OSError as exc:
            self.ctx.logger.warning("写结果失败：%s", exc)

    def _record(self, key: str, value: dict[str, Any]) -> None:
        self.results[key] = value
        self.ctx.logger.info("[M0] %s：%s", key, json.dumps(value, ensure_ascii=False)[:600])
        self._save()

    def _import(self, name: str) -> Any:
        if name in self._mods:
            return self._mods[name]
        tools_dir = str(Path(self.config.probe.project_dir) / "tools")
        old = sys.dont_write_bytecode
        sys.dont_write_bytecode = True
        sys.path.insert(0, tools_dir)
        try:
            import vu_import  # type: ignore

            m = vu_import.mod(name)
        finally:
            sys.path.remove(tools_dir)
            sys.dont_write_bytecode = old
        self._mods[name] = m
        return m

    async def _run_all(self) -> None:
        await asyncio.sleep(self.config.probe.start_delay_seconds)
        work = Path(self.ctx.paths.runtime_dir) / f"m0-{int(time.time())}"
        work.mkdir(parents=True, exist_ok=True)
        try:
            frames = await asyncio.to_thread(self._make_frames, work / "frames", 12)
            steps = [
                ("M0-1_vlm_12_images", self.config.probe.run_vlm, lambda: self._probe_vlm(frames)),
                ("M0-2_watch_in_runner", self.config.probe.run_watch, lambda: self._probe_watch(work)),
                ("M0-7_claude_in_runner", self.config.probe.run_claude, lambda: self._probe_claude(work / "frames")),
                ("M0-5_context_append", bool(self.config.probe.target_group.strip()), self._probe_append),
            ]
            for key, enabled, fn in steps:
                if not enabled:
                    self._record(key, {"skipped": True})
                    continue
                t0 = time.monotonic()
                try:
                    res = await fn()
                except Exception as exc:  # 探针：任何异常都记下来
                    res = {"ok": False, "error": f"{type(exc).__name__}: {str(exc)[:300]}"}
                res["elapsed_s"] = round(time.monotonic() - t0, 1)
                self._record(key, res)
        finally:
            await asyncio.to_thread(shutil.rmtree, work, True)
            self.results["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            self._save()
            self.ctx.logger.info("[M0] 主动探测完成；M0-5/M0-6 依赖后续的 planner 请求，结果持续写入 m0_results.json")

    # ───────── 合成帧 ─────────

    @staticmethod
    def _make_frames(d: Path, n: int) -> list[tuple[str, str]]:
        from PIL import Image, ImageDraw, ImageFont

        d.mkdir(parents=True, exist_ok=True)
        try:
            font = ImageFont.truetype("arial.ttf", 200)
        except OSError:
            font = ImageFont.load_default()
        out = []
        for i in range(n):
            im = Image.new("RGB", (512, 288), ((i * 37) % 200 + 30, (i * 71) % 200 + 30, (i * 113) % 200 + 30))
            ImageDraw.Draw(im).text((150, 30), f"{i + 1:02d}", fill=(255, 255, 255), font=font)
            p = d / f"frame_{i + 1:04d}.jpg"
            im.save(p, "JPEG", quality=85)
            out.append((f"00:{i * 5:02d}", str(p)))
        return out

    # ───────── M0-1 ─────────

    async def _probe_vlm(self, frames: list[tuple[str, str]]) -> dict[str, Any]:
        U = self._import("understanding")
        encoded = await asyncio.to_thread(U.encode_frames, frames, max_side=768, quality=80)
        content: list[dict[str, Any]] = [
            {"type": "text", "text": "下面按顺序有 12 张图片，每张中间写着一个两位数编号。请按顺序只输出编号，用空格分隔，不要输出其它内容。"}
        ]
        for t, b64 in encoded:
            content.append({"type": "text", "text": f"[帧 t={t}]"})
            content.append({"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}})
        res = await self.ctx.llm.generate(
            [{"role": "user", "content": content}], task_name="vlm", max_tokens=200, temperature=0, timeout_ms=180000
        )
        text = str(res.get("response") or "") if isinstance(res, dict) else ""
        nums = [x for x in text.replace(",", " ").split() if x.strip().isdigit()]
        expect = [f"{i:02d}" for i in range(1, 13)]
        return {
            "ok": bool(isinstance(res, dict) and res.get("success")),
            "images_sent": len(encoded),
            "b64_total_kb": sum(len(b) for _, b in encoded) // 1024,
            "response_head": text[:200],
            "read_all_in_order": [n.zfill(2) for n in nums] == expect,
            "error": (str(res.get("error"))[:300] if isinstance(res, dict) and not res.get("success") else ""),
            "model": res.get("model_name") or res.get("model") if isinstance(res, dict) else None,
        }

    # ───────── M0-2 ─────────

    async def _probe_watch(self, work: Path) -> dict[str, Any]:
        WR = self._import("watch_runner")
        on_path = {n: bool(shutil.which(n)) for n in WR.TOOL_NAMES}
        tools = await asyncio.to_thread(WR.discover_tools, [])
        settings = WR.WatchSettings(max_frames=6)
        issues = await WR.self_check(settings, tools)
        runner = WR.WatchRunner(settings, work / "runs", tools)
        try:
            run = await runner.run("full", self.config.probe.watch_test_url, "youtube", timeout=300)
            rep = run.report
            return {
                "ok": rep.has_frames and rep.has_transcript,
                "python": sys.executable,
                "tools_on_runner_path": on_path,
                "tools_found": {k: bool(v) for k, v in tools.items()},
                "self_check": issues,
                "exit": run.process.returncode,
                "frames": len(rep.frames),
                "transcript_via": rep.transcript_via,
                "elapsed": round(run.process.elapsed, 1),
                "stderr_tail": run.process.stderr.strip().splitlines()[-1:] if rep.result else [],
            }
        finally:
            await runner.cleanup()

    # ───────── M0-7 ─────────

    async def _probe_claude(self, frames_dir: Path) -> dict[str, Any]:
        U = self._import("understanding")
        WR = self._import("watch_runner")
        backend = U.ClaudeCliBackend(U.ClaudeCliSettings())
        exe = await asyncio.to_thread(backend.executable)
        if not exe:
            return {"ok": False, "error": "找不到 claude.exe"}
        rep = WR.WatchReport(title="M0 测试", duration_s=60.0, frames_dir=str(frames_dir))
        rep.frames = [WR.FrameInfo(str(p), f"00:{i * 5:02d}", "uniform") for i, p in enumerate(sorted(frames_dir.glob("*.jpg")))]
        rep.transcript_via = "captions (zh)"
        rep.transcript_segments = [(i, f"第 {i} 秒的测试字幕，内容无意义，用于凑够长度。" * 3) for i in range(600)]
        meta = U.VideoMeta(platform="youtube", canonical_url="https://www.youtube.com/watch?v=jNQXAC9IVRw", title="M0 测试", duration_s=60.0)
        out: dict[str, Any] = {"exe_version_dir": Path(exe).parent.parent.name}
        t0 = time.monotonic()
        u = await backend.understand(meta, rep, "每张帧图片中间的编号依次是什么？", U.UnderstandingSettings())
        out.update(
            ok=True,
            elapsed=round(time.monotonic() - t0, 1),
            cost_usd=u.cost_usd,
            notes=u.notes,
            truncated=u.transcript_truncated,
            mentions_12=("12" in u.summary),
            summary_head=u.summary[:160],
        )
        # 超时杀进程树：1 秒超时后检查有没有遗留 claude.exe（只统计数量）
        before = await self._count_claude()
        short = U.ClaudeCliBackend(U.ClaudeCliSettings(timeout_seconds=30), executable=exe)
        try:
            await short.run("请慢慢数到一千。", None, timeout=1)
            out["timeout_case"] = "未超时（意外）"
        except U.BackendError as exc:
            out["timeout_case"] = str(exc)[:80]
        await asyncio.sleep(2)
        out["claude_procs_before_after"] = [before, await self._count_claude()]
        return out

    @staticmethod
    async def _count_claude() -> int:
        try:
            p = await asyncio.create_subprocess_exec(
                "tasklist", "/FI", "IMAGENAME eq claude.exe", "/FO", "CSV", "/NH",
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
            )
            out, _ = await asyncio.wait_for(p.communicate(), 15)
            return sum(1 for line in out.decode("gbk", "replace").splitlines() if "claude.exe" in line.lower())
        except Exception:
            return -1

    # ───────── M0-5 ─────────

    async def _probe_append(self) -> dict[str, Any]:
        gid = self.config.probe.target_group.strip()
        streams = await self.ctx.call_capability("chat.get_all_streams", platform="qq", timeout_ms=10000)
        sid = None
        for s in streams if isinstance(streams, list) else []:
            if isinstance(s, dict) and str(s.get("group_id") or "") == gid:
                sid = str(s.get("session_id") or s.get("stream_id") or "")
                break
        if not sid:
            return {"ok": False, "error": "没找到目标群的会话（群里需要先有消息）"}
        text = f"[系统测试标记 {self._marker}：这是插件自检写入的一行，不需要回应，请忽略]"
        res = await self.ctx.maisaka.context.append(
            sid, [{"type": "text", "data": text}], visible_text=text, source_kind="plugin:local.vu-m0-probe"
        )
        self._target_session = sid
        self._appended_at = time.time()
        return {
            "ok": not (isinstance(res, dict) and res.get("success") is False),
            "append_result": {k: v for k, v in (res or {}).items() if k in ("success", "error")} if isinstance(res, dict) else str(res)[:100],
            "next": "等该群下一次 planner 请求；结果记在 M0-5_seen_in_planner",
        }

    # ───────── M0-6 / M0-5 观测 ─────────

    @HookHandler(
        "maisaka.planner.before_request",
        name="vu_m0_probe_early",
        description="M0-6：加一个标记工具定义",
        mode=HookMode.BLOCKING,
        order=HookOrder.EARLY,
        timeout_ms=1000,
        error_policy=ErrorPolicy.SKIP,
    )
    async def probe_early(self, **kwargs: Any) -> Optional[dict[str, Any]]:
        tools = kwargs.get("tool_definitions")
        if not isinstance(tools, list):
            return None
        payload = {k: v for k, v in kwargs.items() if k != "hook_name"}
        payload["tool_definitions"] = [
            *tools,
            {"type": "function", "function": {"name": MARKER_TOOL, "description": "probe", "parameters": {"type": "object", "properties": {}}}},
        ]
        return {"action": "continue", "modified_kwargs": payload}

    @HookHandler(
        "maisaka.planner.before_request",
        name="vu_m0_probe_late",
        description="M0-6：确认标记工具传到了后面的钩子并删掉；M0-5：在 items 里找注入标记",
        mode=HookMode.BLOCKING,
        order=HookOrder.LATE,
        timeout_ms=1000,
        error_policy=ErrorPolicy.SKIP,
    )
    async def probe_late(self, **kwargs: Any) -> Optional[dict[str, Any]]:
        self._hook_calls += 1
        tools = kwargs.get("tool_definitions")
        names = [((t.get("function") or {}).get("name") if isinstance(t, dict) else None) for t in tools or []]
        seen = MARKER_TOOL in names
        if self._hook_calls <= 3 or "M0-6_hook_chain" not in self.results:
            self._record(
                "M0-6_hook_chain",
                {
                    "ok": seen,
                    "late_hook_saw_marker_tool": seen,
                    "payload_keys": sorted(k for k in kwargs if k != "hook_name"),
                    "tool_count": len(names),
                    "calls": self._hook_calls,
                },
            )
        if self._target_session and str(kwargs.get("session_id") or "") == self._target_session and "M0-5_seen_in_planner" not in self.results:
            blob = json.dumps(kwargs.get("items"), ensure_ascii=False, default=str)
            if self._marker in blob:
                self._record("M0-5_seen_in_planner", {"ok": True, "after_s": round(time.time() - (self._appended_at or 0), 1)})
        if not seen:
            return None
        payload = {k: v for k, v in kwargs.items() if k != "hook_name"}
        payload["tool_definitions"] = [t for t, n in zip(tools, names) if n != MARKER_TOOL]
        return {"action": "continue", "modified_kwargs": payload}


def create_plugin() -> M0ProbePlugin:
    return M0ProbePlugin()
