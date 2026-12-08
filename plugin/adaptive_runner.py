"""调用 watch-long 的 ``watch_adaptive.py``：按画面信息量自适应抽帧（无总帧数上限）+ 联系表。

用于 /watch 的长视频（默认 10～120 分钟）。结果转换成 :class:`WatchReport`，后面的理解、截图、缓存照旧。

Sol 终验（Documents/watch-research/F-Sol终验.md）遗留的 4 个问题靠调用约束绕开：
- 每次都用本次临时目录下的**新** ``--out``，用完整个删掉；不用 ``--reuse`` / ``--reuse-from`` / ``--replace``
  （跨站点 BV 复用、覆盖他人 job 都不会发生）；
- 不用 ``contact --overwrite``（联系表覆盖与回滚问题不涉及）；
- 不传 ``--accept-source-gaps``：最终检查没通过（退出码 3）就回落 watch；
- 字幕预检的退出码 4 / 5 不据此判断 Cookie，只当"没拿到字幕"；只要 manifest 已发布、``final_check.passed``，帧照样用；
- 不传 ``--allow-drift``：上游 watch 文件和钉住的 SHA-256 不一致时它会拒绝（退出码 2），插件回落 watch 并在自检里提示。
另外核对 manifest 里每一帧都在 job 目录内且文件存在、数量和 ``stats.frames`` 一致（ffmpeg flush 宽容可能少帧却报成功）。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from .watch_runner import FrameInfo, WatchReport, build_watch_env, run_process

__all__ = [
    "AdaptiveSettings",
    "AdaptiveError",
    "AdaptiveResult",
    "ContactSheet",
    "AdaptiveRunner",
    "PROFILES",
    "build_run_argv",
    "build_contact_argv",
    "parse_json_output",
    "manifest_to_report",
    "read_upstream_pins",
    "check_upstream_pins",
    "adaptive_self_check",
]

PROFILES = ("review", "interview", "tutorial", "game", "market")
EXIT_OK, EXIT_ERROR, EXIT_REFUSED, EXIT_FINAL_CHECK, EXIT_CAPTIONS, EXIT_UPSTREAM = 0, 1, 2, 3, 4, 5
_EXIT_KIND = {
    EXIT_ERROR: "adaptive_error",
    EXIT_REFUSED: "adaptive_refused",
    EXIT_FINAL_CHECK: "adaptive_final_check",
    EXIT_UPSTREAM: "adaptive_upstream",
}
CONTACT_TIMEOUT_SECONDS = 300.0

# 只有一个 watch-long 在跑（Sol：单实例）。JobManager 本身也是单并发，这里再保一道。
_LOCK = asyncio.Lock()


@dataclass
class AdaptiveSettings:
    enabled: bool = True
    script: str = r"%LOCALAPPDATA%\hermes\scripts\watch_adaptive.py"
    python_exe: str = r"%LOCALAPPDATA%\hermes\tools\python-3.14.9+20261021-win32-x64\python.exe"
    profile: str = "review"
    min_minutes: float = 10.0  # 超过这个时长才用 watch-long（更短的用 watch）
    max_minutes: float = 120.0  # 超过这个时长不用 watch-long（回到 watch 的分档）
    asr_fallback: str = "allow"  # 没字幕时是否让上游 watch 做语音转写（硅基流动）
    job_timeout_seconds: float = 3600.0  # 走 watch-long 的视频总时限（下载 + 抽帧 + 理解）
    zoom_frames: int = 30  # 理解时最多再单独打开多少张原图细看
    transcript_char_limit: int = 120000
    claude_timeout_seconds: float = 1800.0
    claude_max_budget_usd: float = 8.0

    def script_path(self) -> Path:
        return Path(os.path.expandvars(os.path.expanduser(self.script.strip())))

    def python_path(self) -> Path:
        return Path(os.path.expandvars(os.path.expanduser(self.python_exe.strip())))

    def applies(self, duration_s: Optional[float]) -> bool:
        if not self.enabled or not duration_s or duration_s <= 0:
            return False
        minutes = duration_s / 60.0
        return self.min_minutes < minutes <= self.max_minutes


class AdaptiveError(Exception):
    """watch-long 没跑成；``kind`` 用于日志，调用方据此回落 watch。"""

    def __init__(self, message: str, kind: str = "adaptive_error", exit_code: Optional[int] = None) -> None:
        super().__init__(message)
        self.kind = kind
        self.exit_code = exit_code


@dataclass
class ContactSheet:
    path: str
    start: float
    end: float
    first_index: int
    count: int


@dataclass
class AdaptiveResult:
    report: WatchReport
    exit_code: int
    job_dir: str
    stats: dict[str, Any] = field(default_factory=dict)
    caption_problem: str = ""
    warnings: list[str] = field(default_factory=list)
    contact_error: str = ""
    elapsed: float = 0.0


# ───────── argv / 输出解析 ─────────


def build_run_argv(settings: AdaptiveSettings, url: str, out_dir: str) -> list[str]:
    if not url.startswith("https://"):
        raise AdaptiveError("内部错误：只允许传规范化后的 https URL", "internal")
    profile = settings.profile if settings.profile in PROFILES else "review"
    asr = settings.asr_fallback if settings.asr_fallback in ("allow", "deny") else "allow"
    return [
        str(settings.python_path()),
        str(settings.script_path()),
        "run",
        url,
        "--profile",
        profile,
        "--out",
        out_dir,
        "--asr-fallback",
        asr,
    ]


def build_contact_argv(settings: AdaptiveSettings, job_dir: str) -> list[str]:
    return [str(settings.python_path()), str(settings.script_path()), "contact", job_dir]


def parse_json_output(stdout: str) -> dict[str, Any]:
    """子命令在 stdout 打一个 JSON 对象（``indent=1``，跨多行）；容忍前后有杂行。"""
    s = (stdout or "").strip()
    if not s:
        return {}
    try:
        data = json.loads(s)
    except ValueError:
        start, end = s.find("{"), s.rfind("}")
        if start < 0 or end <= start:
            return {}
        try:
            data = json.loads(s[start : end + 1])
        except ValueError:
            return {}
    return data if isinstance(data, dict) else {}


def _clock(sec: float) -> str:
    s = max(0, int(sec))
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60:02d}:{s % 60:02d}"


def _inside(path: str, root: str) -> bool:
    try:
        p = os.path.normcase(os.path.abspath(path))
    except (TypeError, ValueError):
        return False
    r = os.path.normcase(os.path.abspath(root))
    return p.startswith(r + os.sep)


def _num(x: Any, default: float = 0.0) -> float:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return default
    return v if v == v and v not in (float("inf"), float("-inf")) else default


_INDEX_ROW = re.compile(r"^\|\s*(\d+)\s*\|[^|]*\|[^|]*\|\s*`([^`]+)`\s*\|\s*$", re.M)


def read_contact_index(index_md: str) -> dict[str, int]:
    """联系表 index.md 的 ``| # | time | mark | `path` |`` → ``{规范化路径: 序号}``。"""
    try:
        text = Path(index_md).read_text(encoding="utf-8")
    except (OSError, ValueError):
        return {}
    return {os.path.normcase(os.path.abspath(m.group(2))): int(m.group(1)) for m in _INDEX_ROW.finditer(text)}


def manifest_to_report(manifest: dict[str, Any], job_dir: str, url: str) -> WatchReport:
    """manifest.json → WatchReport：帧（按时间顺序，带 [P] 标记）、文字稿、来源、时长。

    帧路径必须在 job 目录内且文件存在；否则抛 :class:`AdaptiveError`（不完整的证据不用）。
    """
    video = manifest.get("video") if isinstance(manifest.get("video"), dict) else {}
    segments = manifest.get("segments") if isinstance(manifest.get("segments"), list) else []
    rep = WatchReport(source=url)
    rep.title = str(video.get("title") or "")
    rep.uploader = str(video.get("uploader") or "")
    duration = _num(video.get("duration"))
    if duration > 0:
        rep.duration_s = duration
        rep.duration_clock = _clock(duration)
    frames: list[tuple[float, FrameInfo]] = []
    segs: list[tuple[int, str]] = []
    missing: list[str] = []
    seen: set[str] = set()
    for sg in segments:
        if not isinstance(sg, dict):
            continue
        for f in sg.get("frames") or []:
            if not isinstance(f, dict):
                continue
            path = str(f.get("path") or "")
            key = os.path.normcase(os.path.abspath(path)) if path else ""
            if not path or key in seen:
                continue
            seen.add(key)
            if not _inside(path, job_dir) or not os.path.isfile(path):
                missing.append(path)
                continue
            pts = _num(f.get("pts"))
            reason = str(f.get("reason") or f.get("kind") or "selected")[:60]
            if f.get("protected"):
                reason += " [P]"
            frames.append((pts, FrameInfo(path, _clock(pts), reason)))
        for x in sg.get("transcript") or []:
            if isinstance(x, dict) and str(x.get("text") or "").strip():
                segs.append((int(_num(x.get("start"))), str(x["text"]).strip()))
    stats = manifest.get("stats") if isinstance(manifest.get("stats"), dict) else {}
    expected = stats.get("frames")
    if missing:
        raise AdaptiveError(f"manifest 里有 {len(missing)} 帧不在 job 目录内或文件不存在", "adaptive_incomplete")
    if isinstance(expected, int) and expected != len(frames):
        raise AdaptiveError(f"帧数对不上：manifest 统计 {expected} 帧，实际 {len(frames)} 帧", "adaptive_incomplete")
    if not frames:
        raise AdaptiveError("watch-long 没有产出任何帧", "adaptive_incomplete")
    frames.sort(key=lambda x: x[0])
    rep.frames = [f for _, f in frames]
    rep.frames_dir = str(Path(job_dir) / "frames")
    segs.sort(key=lambda x: x[0])
    rep.transcript_segments = segs
    tr = manifest.get("transcript") if isinstance(manifest.get("transcript"), dict) else {}
    if segs:
        rep.transcript_via = str(tr.get("source") or "captions")
    else:
        rep.transcript_state = str(tr.get("caption_problem") or "missing")[:200]
    rep.work_dir = job_dir
    rep.engine = "watch-long"
    rep.read_root = job_dir
    return rep


# ───────── 上游补丁钉值 ─────────

_PINS_RE = re.compile(r"UPSTREAM_PINS\s*=\s*\{(.*?)\}", re.S)
_PIN_RE = re.compile(r"""['"]([\w.]+)['"]\s*:\s*['"]([0-9a-fA-F]{64})['"]""")


def read_upstream_pins(script: Path) -> dict[str, str]:
    """从 watch_adaptive.py 源码里读 ``UPSTREAM_PINS``（watch 三个文件打补丁后的 SHA-256）；唯一的真值来源。"""
    try:
        text = script.read_text(encoding="utf-8")
    except (OSError, ValueError):
        return {}
    m = _PINS_RE.search(text)
    return {k: v.lower() for k, v in _PIN_RE.findall(m.group(1))} if m else {}


def _sha256(path: Path) -> Optional[str]:
    try:
        h = hashlib.sha256()
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return None


def check_upstream_pins(watch_scripts_dir: Path, pins: dict[str, str]) -> list[str]:
    """返回不一致的文件描述（空 = 全部一致）。阻塞，调用方放线程里跑。"""
    bad = []
    for name, pin in sorted(pins.items()):
        got = _sha256(watch_scripts_dir / name)
        if got != pin:
            bad.append(f"{name}（{'缺失' if got is None else got[:7]} ≠ {pin[:7]}）")
    return bad


def adaptive_self_check(settings: AdaptiveSettings, watch_script: Path) -> list[tuple[str, str]]:
    """阻塞，调用方放线程里跑。watch-long 不可用只是警告：/watch 长视频会回落 watch。"""
    issues: list[tuple[str, str]] = []
    if not settings.enabled:
        return issues
    script, py = settings.script_path(), settings.python_path()
    if not script.is_file():
        issues.append(("warning", f"找不到 watch-long 脚本 {script}：/watch 长视频将回落 watch"))
        return issues
    if not py.is_file():
        issues.append(("warning", f"找不到 watch-long 用的 Python {py}：/watch 长视频将回落 watch"))
    pins = read_upstream_pins(script)
    if not pins:
        issues.append(("warning", "watch_adaptive.py 里没读到 UPSTREAM_PINS，无法核对 watch 补丁"))
        return issues
    bad = check_upstream_pins(watch_script.parent, pins)
    if bad:
        issues.append(
            (
                "warning",
                "watch skill 文件和 watch-long 钉住的哈希不一致："
                + "、".join(bad)
                + "。watch-long 会拒绝运行（长视频回落 watch）；B站字幕/硅基流动补丁可能被 `npx skills update` 覆盖，"
                "请按 ~/.config/watch/patches/README.txt 重打补丁并更新钉值",
            )
        )
    return issues


# ───────── 运行 ─────────


class AdaptiveRunner:
    """一次 watch-long 运行：``run`` → 核对 manifest → ``contact`` → WatchReport。

    ``run_dir`` 是插件本次任务的临时目录（由 WatchRunner 管理、结束时整个删除）。
    """

    def __init__(self, settings: AdaptiveSettings, *, env: dict[str, str]) -> None:
        self.settings = settings
        self.env = env

    def _env(self, run_dir: Path, cookies_file: Optional[str]) -> dict[str, str]:
        env = dict(self.env)
        # watch_adaptive 自己复制一份私有 Cookie 副本给 yt-dlp（原文件不改）；非 B站传空串 = 不带 Cookie
        env["WATCH_COOKIES_FILE"] = cookies_file or ""
        env.pop("WATCH_COOKIES_FROM_BROWSER", None)
        env["TMPDIR"] = str(run_dir)  # Cookie 副本等临时文件落在本次目录里，随任务清理
        return env

    async def run(
        self, url: str, run_dir: Path, *, cookies_file: Optional[str], timeout: float
    ) -> AdaptiveResult:
        s = self.settings
        if not s.script_path().is_file():
            raise AdaptiveError(f"找不到 watch-long 脚本：{s.script_path()}", "adaptive_missing")
        if not s.python_path().is_file():
            raise AdaptiveError(f"找不到 watch-long 用的 Python：{s.python_path()}", "adaptive_missing")
        out = run_dir / "adaptive"
        if out.exists():
            raise AdaptiveError("内部错误：watch-long 输出目录已存在（每次必须用新目录）", "internal")
        await asyncio.to_thread(run_dir.mkdir, parents=True, exist_ok=True)
        env = self._env(run_dir, cookies_file)
        async with _LOCK:
            proc = await run_process(build_run_argv(s, url, str(out)), timeout=timeout, cwd=str(run_dir), env=env)
            if proc.timed_out:
                raise AdaptiveError(f"watch-long 超时（{int(timeout)} 秒）", "timeout")
            data = parse_json_output(proc.stdout)
            code = proc.returncode if proc.returncode is not None else -1
            if code not in (EXIT_OK, EXIT_CAPTIONS, EXIT_UPSTREAM) or not data.get("manifest"):
                tail = (data.get("error") or (proc.stderr.strip().splitlines() or [""])[-1])
                raise AdaptiveError(
                    f"watch-long 退出码 {code}：{str(tail)[:300]}", _EXIT_KIND.get(code, "adaptive_error"), code
                )
            mpath = str(data.get("manifest"))
            if not _inside(mpath, str(out)) or not os.path.isfile(mpath):
                raise AdaptiveError("watch-long 的 manifest 不在本次目录里", "adaptive_incomplete", code)
            fc = data.get("final_check") if isinstance(data.get("final_check"), dict) else {}
            if not fc.get("passed"):
                raise AdaptiveError("watch-long 最终检查没通过", "adaptive_final_check", code)
            try:
                manifest = await asyncio.to_thread(lambda: json.loads(Path(mpath).read_text(encoding="utf-8")))
            except (OSError, ValueError) as exc:
                raise AdaptiveError(f"读不了 manifest：{exc}", "adaptive_incomplete", code) from None
            try:
                report = await asyncio.to_thread(manifest_to_report, manifest, str(out), url)
            except AdaptiveError as exc:
                exc.exit_code = code
                raise
            result = AdaptiveResult(
                report=report,
                exit_code=code,
                job_dir=str(out),
                stats=data,
                caption_problem=str(data.get("caption_problem") or ""),
                warnings=[str(w) for w in data.get("warnings") or []],
                elapsed=proc.elapsed,
            )
            # 联系表：失败不致命（理解时改为均匀挑原图）
            cproc = await run_process(
                build_contact_argv(s, str(out)), timeout=CONTACT_TIMEOUT_SECONDS, cwd=str(run_dir), env=env
            )
            cdata = parse_json_output(cproc.stdout)
            if cproc.timed_out or cproc.returncode != 0 or not cdata.get("sheets"):
                result.contact_error = (
                    "联系表超时" if cproc.timed_out else f"联系表失败（退出码 {cproc.returncode}）：{str(cdata.get('error') or '')[:200]}"
                )
                return result
            await asyncio.to_thread(self._attach_contact, report, manifest, cdata, str(out))
            if not report.contact_sheets:
                result.contact_error = "联系表路径不在本次目录里或文件不存在"
            return result

    @staticmethod
    def _attach_contact(report: WatchReport, manifest: dict[str, Any], cdata: dict[str, Any], job_dir: str) -> None:
        """从 manifest 重新读到的 contacts 记录里取每张表的时间范围；序号来自 index.md。"""
        mpath = Path(job_dir) / "manifest.json"
        try:
            man = json.loads(mpath.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            man = manifest
        entries = [c for c in man.get("contacts") or [] if isinstance(c, dict) and c.get("label") == cdata.get("contact")]
        sheets_meta = entries[-1].get("sheets") if entries else []
        sheets: list[ContactSheet] = []
        for i, path in enumerate(cdata.get("sheets") or []):
            path = str(path)
            if not _inside(path, job_dir) or not os.path.isfile(path):
                return
            meta = sheets_meta[i] if i < len(sheets_meta or []) and isinstance(sheets_meta[i], dict) else {}
            sheets.append(
                ContactSheet(
                    path=path,
                    start=_num(meta.get("from")),
                    end=_num(meta.get("to")),
                    first_index=int(_num(meta.get("first_index"), i * 25 + 1)),
                    count=int(_num(meta.get("count"), 0)),
                )
            )
        index = read_contact_index(str(cdata.get("index") or "")) if cdata.get("index") else {}
        report.contact_sheets = sheets
        report.frame_index = {
            os.path.normcase(os.path.abspath(f.path)): index.get(os.path.normcase(os.path.abspath(f.path)), i + 1)
            for i, f in enumerate(report.frames)
        }
