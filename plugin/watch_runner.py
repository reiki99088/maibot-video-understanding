"""调用 watch skill 的 ``watch.py``：定位二进制、组装子进程环境、超时与杀进程树、报告解析、清理。

契约见 docs/research/06-watch脚本子进程调用契约.md。要点：
- 必须显式 ``--engine local``（本机配了 Gemini key，防止视频被上传）；
- 每次把 B站 cookie jar **复制**进本次目录再传 ``--cookies <副本>``；非 B站传 ``--cookies ""``
  （按 watch.py:159-162 与 download.py:29-36，空串会屏蔽 ``.env`` 里配置的 jar）；
- ``cwd`` 是本次专用目录，避免读到别处的 ``.env``；
- 没有总超时，由本模块控制；超时用 ``taskkill /T /F`` 杀整棵进程树；
- 退出码不可作为成败依据，只看报告内容。
"""

from __future__ import annotations

import asyncio
import glob
import json
import math
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional, Sequence

__all__ = [
    "WatchSettings",
    "WatchReport",
    "FrameInfo",
    "ProcessResult",
    "WatchRun",
    "WatchError",
    "TOOL_NAMES",
    "discover_tools",
    "build_watch_env",
    "build_watch_argv",
    "run_process",
    "kill_process_tree",
    "parse_report",
    "choose_tier",
    "FrameDensity",
    "frame_budget",
    "FRAMES_HARD_MAX",
    "failure_hint",
    "WatchRunner",
    "cleanup_dir",
    "cleanup_stale_runs",
]

TOOL_NAMES = ("yt-dlp", "ffmpeg", "ffprobe", "deno")
_IS_WIN = sys.platform == "win32"
_CREATE_FLAGS = (subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP) if _IS_WIN else 0


class WatchError(Exception):
    """watch 流程中的可预期失败；``kind`` 用于给 planner 的分类提示。"""

    def __init__(self, message: str, kind: str = "error") -> None:
        super().__init__(message)
        self.kind = kind


# ───────── 配置 ─────────


@dataclass
class WatchSettings:
    watch_script: str = "~/.agents/skills/watch/scripts/watch.py"
    python_exe: str = ""  # 空 = sys.executable（即 MaiBot 的 python-env）
    extra_path_dirs: list[str] = field(default_factory=list)
    cookies_file: str = "~/.config/watch/www.bilibili.com_cookies.txt"
    max_frames: int = 12  # 没按时长算出帧数时的兜底值；正常由 frame_budget 按每次的时长给出
    resolution: int = 512
    probe_timeout_seconds: int = 90
    full_max_minutes: float = 15.0
    transcript_max_minutes: float = 60.0

    def script_path(self) -> Path:
        return Path(os.path.expandvars(os.path.expanduser(self.watch_script)))

    def cookies_path(self) -> Optional[Path]:
        if not self.cookies_file.strip():
            return None
        return Path(os.path.expandvars(os.path.expanduser(self.cookies_file.strip())))

    def python(self) -> str:
        return self.python_exe.strip() or sys.executable


# ───────── 二进制定位 ─────────


def _exe(name: str) -> str:
    return name + ".exe" if _IS_WIN else name


def discover_tools(extra_dirs: Sequence[str] = (), *, env_path: Optional[str] = None) -> dict[str, Optional[str]]:
    """定位 yt-dlp / ffmpeg / ffprobe / deno。

    顺序：配置的目录 → 当前 PATH → ``%LOCALAPPDATA%\\Microsoft\\WinGet\\Links`` →
    ``WinGet\\Packages`` 下的安装目录。MaiBot 进程启动早于这几个工具的安装，
    它的 PATH 里很可能没有它们，所以后两步是必要的。阻塞的文件系统操作，调用方应放线程里跑。
    """
    found: dict[str, Optional[str]] = {}
    dirs = [os.path.expandvars(os.path.expanduser(d)) for d in extra_dirs if str(d).strip()]
    local = os.environ.get("LOCALAPPDATA", "")
    winget_links = os.path.join(local, "Microsoft", "WinGet", "Links") if local else ""
    winget_pkgs = os.path.join(local, "Microsoft", "WinGet", "Packages") if local else ""
    for name in TOOL_NAMES:
        hit: Optional[str] = None
        for d in dirs:
            p = os.path.join(d, _exe(name))
            if os.path.isfile(p):
                hit = p
                break
        if hit is None:
            hit = shutil.which(name, path=env_path if env_path is not None else os.environ.get("PATH", ""))
        if hit is None and winget_links:
            p = os.path.join(winget_links, _exe(name))
            if os.path.isfile(p):
                hit = p
        if hit is None and winget_pkgs and os.path.isdir(winget_pkgs):
            patterns = (
                os.path.join(winget_pkgs, "*", _exe(name)),
                os.path.join(winget_pkgs, "*", "*", "bin", _exe(name)),
                os.path.join(winget_pkgs, "*", "*", _exe(name)),
            )
            for pat in patterns:
                cands = sorted(glob.glob(pat))
                if cands:
                    hit = cands[-1]  # 版本目录名排序后取最后一个
                    break
        found[name] = hit
    return found


def tool_dirs(found: dict[str, Optional[str]]) -> list[str]:
    out: list[str] = []
    for path in found.values():
        if path:
            d = os.path.dirname(os.path.abspath(path))
            if d not in out:
                out.append(d)
    return out


def build_watch_env(prepend_dirs: Sequence[str], base: Optional[dict[str, str]] = None) -> dict[str, str]:
    """子进程环境：继承当前环境，前置工具目录到 PATH，强制 UTF-8。

    显式移除 ``WATCH_ENGINE``，配合命令行的 ``--engine local`` 双保险。
    """
    env = dict(os.environ if base is None else base)
    path_key = next((k for k in env if k.upper() == "PATH"), "PATH")
    old = env.pop(path_key, "")
    parts = [d for d in prepend_dirs if d]
    env["PATH"] = os.pathsep.join([*parts, old]) if old else os.pathsep.join(parts)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env.pop("WATCH_ENGINE", None)
    for k in [k for k in env if k.upper().startswith("MAIBOT_")]:
        env.pop(k, None)
    return env


# ───────── 子进程 ─────────


@dataclass
class ProcessResult:
    returncode: Optional[int]
    stdout: str
    stderr: str
    timed_out: bool = False
    elapsed: float = 0.0


async def kill_process_tree(pid: int) -> None:
    """Windows 下 ``taskkill /T /F``；杀 python 不会带走 yt-dlp/ffmpeg 子进程。"""
    if _IS_WIN:
        try:
            killer = await asyncio.create_subprocess_exec(
                "taskkill",
                "/PID",
                str(pid),
                "/T",
                "/F",
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            await asyncio.wait_for(killer.wait(), 15)
        except (OSError, asyncio.TimeoutError):
            pass
    else:  # pragma: no cover - 本插件只在 Windows 上运行
        try:
            os.killpg(pid, 9)
        except OSError:
            pass


async def run_process(
    argv: Sequence[str],
    *,
    timeout: float,
    cwd: Optional[str] = None,
    env: Optional[dict[str, str]] = None,
    stdin_data: Optional[bytes] = None,
) -> ProcessResult:
    """参数列表形式启动子进程（不经 shell），带总超时；超时或被取消时杀整棵进程树。"""
    started = time.monotonic()
    proc = await asyncio.create_subprocess_exec(
        *argv,
        stdin=asyncio.subprocess.PIPE if stdin_data is not None else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        cwd=cwd,
        env=env,
        creationflags=_CREATE_FLAGS,
        **({} if _IS_WIN else {"start_new_session": True}),
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(stdin_data), timeout=max(1.0, timeout))
    except asyncio.TimeoutError:
        await kill_process_tree(proc.pid)
        try:
            await asyncio.wait_for(proc.wait(), 10)
        except asyncio.TimeoutError:
            pass
        return ProcessResult(proc.returncode, "", "", timed_out=True, elapsed=time.monotonic() - started)
    except BaseException:  # 取消（插件卸载）时也要杀进程树
        await asyncio.shield(kill_process_tree(proc.pid))
        raise
    return ProcessResult(
        proc.returncode,
        out.decode("utf-8", "replace").replace("\r\n", "\n"),
        err.decode("utf-8", "replace").replace("\r\n", "\n"),
        elapsed=time.monotonic() - started,
    )


# ───────── 报告解析 ─────────

_M = re.M
RE_HEADER = re.compile(r"^- \*\*(?P<key>[^*:]+):\*\* ?(?P<val>.*)$", _M)
RE_DURATION = re.compile(r"^(?P<clock>(?:\d+:)?\d{2}:\d{2}) \((?P<sec>\d+(?:\.\d+)?)s\)")
RE_FRAME = re.compile(r"^- `(?P<path>[^`]+\.jpg)` \(t=(?P<t>(?:\d+:)?\d{2}:\d{2}), reason=(?P<reason>[\w-]+)\)$", _M)
RE_FRAMES_DIR = re.compile(r"^Frames live at: `(?P<dir>[^`]+)`$", _M)
RE_TR_COUNT = re.compile(r"^(?P<n>\d+) segments(?: in range)? \(via (?P<via>.+)\)$")
RE_TR_LINE = re.compile(r"^\[(?P<m>\d{2,}):(?P<s>\d{2})\] (?P<text>.*)$", _M)
RE_GAP = re.compile(r"^  - (?P<a>(?:\d+:)?\d{2}:\d{2}) → (?P<b>(?:\d+:)?\d{2}:\d{2})$", _M)
RE_WARNING = re.compile(r"^> \*\*Warning:\*\* (?P<msg>.+)$", _M)
RE_WORKDIR = re.compile(r"^_Work dir: `(?P<dir>[^`]+)` — delete when done\._$", _M)
RE_ERR_WORKDIR = re.compile(r"^\[watch\] working dir: (?P<dir>.+)$", _M)


@dataclass
class FrameInfo:
    path: str
    t: str
    reason: str


@dataclass
class WatchReport:
    source: str = ""
    title: str = ""
    uploader: str = ""
    duration_s: Optional[float] = None
    duration_clock: str = ""
    result: str = ""  # "" | partial evidence | unavailable evidence
    visual_status: str = ""
    detail: str = ""
    frames: list[FrameInfo] = field(default_factory=list)
    frames_dir: str = ""
    transcript_via: str = ""
    transcript_state: str = ""  # 无文字稿时的状态串（missing / failed / …）
    transcript_segments: list[tuple[int, str]] = field(default_factory=list)
    transcript_gaps: list[tuple[str, str]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    unavailable: list[str] = field(default_factory=list)
    work_dir: str = ""
    info: dict[str, Any] = field(default_factory=dict)  # video.info.json 的白名单字段
    # watch-long（adaptive_runner）专用；watch.py 的报告里这些都是空的
    engine: str = "watch"  # watch | watch-long
    read_root: str = ""  # 理解模型允许读取的目录（watch-long：整个 job 目录，含帧和联系表）
    contact_sheets: list[Any] = field(default_factory=list)  # adaptive_runner.ContactSheet
    frame_index: dict[str, int] = field(default_factory=dict)  # 规范化帧路径 → 联系表上的序号

    @property
    def has_frames(self) -> bool:
        return bool(self.frames)

    @property
    def has_transcript(self) -> bool:
        return bool(self.transcript_segments)

    @property
    def evidence(self) -> str:
        if self.has_frames and self.has_transcript:
            return "frames+transcript"
        if self.has_frames:
            return "frames-only"
        if self.has_transcript:
            return "transcript-only"
        if self.title or self.info.get("description"):
            return "metadata-only"
        return "none"

    def transcript_text(self, char_limit: int = 30000) -> tuple[str, bool]:
        """返回 ``(文字稿, 是否截断)``，每行 ``[MM:SS] 文本``。"""
        lines: list[str] = []
        total = 0
        truncated = False
        for sec, text in self.transcript_segments:
            line = f"[{sec // 60:02d}:{sec % 60:02d}] {text}"
            if total + len(line) + 1 > char_limit:
                truncated = True
                break
            lines.append(line)
            total += len(line) + 1
        return "\n".join(lines), truncated


def _split_sections(text: str) -> dict[str, str]:
    """按 ``## 标题`` 与结尾的 ``---\\n_Work dir`` 切段；键 ``_header`` 是第一节之前的部分。"""
    body = text
    tail = ""
    m = re.search(r"\n---\n_Work dir: ", body)
    if m:
        body, tail = body[: m.start()], body[m.start() :]
    parts = re.split(r"^## (.+)$", body, flags=_M)
    out = {"_header": parts[0], "_tail": tail}
    for i in range(1, len(parts) - 1, 2):
        out[parts[i].strip()] = parts[i + 1]
    return out


def _parse_header(header: str, rep: WatchReport) -> None:
    """头部键值，值可能有续行（错误文本多行）。"""
    current: Optional[str] = None
    values: dict[str, list[str]] = {}
    for line in header.split("\n"):
        m = RE_HEADER.match(line)
        if m:
            current = m.group("key").strip()
            values.setdefault(current, []).append(m.group("val"))
            continue
        w = RE_WARNING.match(line)
        if w:
            rep.warnings.append(w.group("msg").strip())
            current = None
            continue
        g = RE_GAP.match(line)
        if g and current == "Transcript status":
            rep.transcript_gaps.append((g.group("a"), g.group("b")))
            continue
        if current and line.strip() and not line.startswith(("#", ">")):
            values[current][-1] += "\n" + line.rstrip()
    get = lambda k: (values.get(k) or [""])[0].strip()  # noqa: E731
    rep.source = get("Source")
    rep.title = get("Title")
    rep.uploader = get("Uploader")
    rep.result = get("Result")
    rep.visual_status = get("Visual status")
    rep.detail = get("Detail")
    dm = RE_DURATION.match(get("Duration"))
    if dm:
        rep.duration_clock = dm.group("clock")
        rep.duration_s = float(dm.group("sec"))
    tr = get("Transcript")
    tm = RE_TR_COUNT.match(tr)
    if tm:
        rep.transcript_via = tm.group("via")
    else:
        rep.transcript_state = tr


def parse_report(text: str) -> WatchReport:
    """解析 watch.py 的 markdown 报告（容忍 ``\\r\\n``、缺节、多行错误）。"""
    text = (text or "").replace("\r\n", "\n")
    rep = WatchReport()
    secs = _split_sections(text)
    _parse_header(secs.get("_header", ""), rep)

    frames_sec = secs.get("Frames", "")
    fd = RE_FRAMES_DIR.search(frames_sec)
    if fd:
        rep.frames_dir = fd.group("dir")
    rep.frames = [FrameInfo(m.group("path"), m.group("t"), m.group("reason")) for m in RE_FRAME.finditer(frames_sec)]

    tr_sec = secs.get("Transcript", "")
    if rep.transcript_via:
        block = re.search(r"```\n(.*?)\n```", tr_sec, re.S)
        body = block.group(1) if block else tr_sec
        segs: list[tuple[int, str]] = []
        for m in RE_TR_LINE.finditer(body):
            txt = m.group("text").strip()
            if txt:
                segs.append((int(m.group("m")) * 60 + int(m.group("s")), txt))
        rep.transcript_segments = segs

    unavail = secs.get("Unavailable evidence", "")
    if unavail:
        items: list[str] = []
        for line in unavail.strip("\n").split("\n"):
            if line.startswith("- "):
                items.append(line[2:].rstrip())
            elif items and line.strip():
                items[-1] += "\n" + line.rstrip()
        rep.unavailable = items

    wd = RE_WORKDIR.search(secs.get("_tail", ""))
    if wd:
        rep.work_dir = wd.group("dir")
    return rep


_INFO_KEYS = (
    "id",
    "title",
    "uploader",
    "channel",
    "duration",
    "is_live",
    "live_status",
    "was_live",
    "upload_date",
    "view_count",
    "like_count",
    "description",
    "tags",
    "categories",
    "extractor_key",
)


def read_info_json(work_dir: str) -> dict[str, Any]:
    """读 ``<work>/download/run-*/video.info.json`` 的白名单字段（不含 webpage_url 等可能带追踪参数的键）。"""
    if not work_dir:
        return {}
    for path in sorted(glob.glob(os.path.join(work_dir, "download", "run-*", "video.info.json"))):
        try:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        info = {k: data.get(k) for k in _INFO_KEYS if data.get(k) is not None}
        if isinstance(info.get("description"), str):
            info["description"] = info["description"][:2000]
        if isinstance(info.get("tags"), list):
            info["tags"] = [str(t)[:40] for t in info["tags"][:15]]
        return info
    return {}


# ───────── 分档与失败分类 ─────────


def choose_tier(duration_s: Optional[float], settings: WatchSettings, *, is_live: bool = False) -> str:
    """``full`` / ``transcript`` / ``metadata`` / ``reject``（阈值见 PLAN 4.4 与决策 D7）。"""
    if is_live or duration_s is None or duration_s <= 0:
        return "reject"
    minutes = duration_s / 60.0
    if minutes <= settings.full_max_minutes:
        return "full"
    if minutes <= settings.transcript_max_minutes:
        return "transcript"
    return "metadata"


FRAMES_HARD_MAX = 50  # 单个视频最多抽多少帧（配置项的上界也是它；与 watch efficient 档的上限一致）


@dataclass
class FrameDensity:
    """按时长定抽帧上限：``时长（分钟）× per_minute``，再夹在 ``[min_frames, max_frames]`` 之间。"""

    per_minute: float = 3.0
    min_frames: int = 8
    max_frames: int = 20


def frame_budget(duration_s: Optional[float], density: FrameDensity) -> int:
    """这次最多抽多少帧。只是上限：watch.py 先按镜头切换挑、再去掉几乎重复的画面，静态视频会更少。

    时长未知时取下限；下限大于上限时以上限为准；结果总在 ``[1, FRAMES_HARD_MAX]``。
    """
    hi = max(1, min(FRAMES_HARD_MAX, int(density.max_frames)))
    lo = max(1, min(hi, int(density.min_frames)))
    if not duration_s or duration_s <= 0:
        return lo
    n = math.floor(duration_s / 60.0 * max(0.0, float(density.per_minute)) + 0.5)
    return max(lo, min(hi, n))


_HINTS = (
    ("requires authentication", "auth", "这个视频需要登录或权限才能看（可能是会员专享、已删除或仅粉丝可见）"),
    ("rate limiting", "rate_limit", "视频网站暂时限制了访问频率，过一会儿再试"),
    ("No generic fix for a 403", "forbidden", "视频网站拒绝了访问（403）"),
    ("Deno/EJS", "js_runtime", "缺少 YouTube 需要的 JavaScript 运行时（deno）"),
    ("blocks the destination", "blocked", "网络无法访问视频网站"),
    ("trusted CA", "tls", "TLS 证书校验失败"),
    ("Cannot run yt-dlp", "missing_tool", "找不到 yt-dlp"),
    ("ffmpeg is not installed", "missing_tool", "找不到 ffmpeg"),
    ("geo-restricted", "unavailable", "视频可能已删除或有地区限制"),
    ("may be deleted", "unavailable", "视频可能已删除或有地区限制"),
    ("Video unavailable", "unavailable", "视频不可用（可能已删除或设为私密）"),
    ("Private video", "unavailable", "这是私密视频"),
    ("HTTP Error 404", "unavailable", "视频不存在（404）"),
    ("HTTP Error 412", "rate_limit", "B站风控拦截了请求（412），过一会儿再试"),
    # 下载途中断连 / 超时：多半是 B站分到了不稳定的 P2P 加速节点（mcdn.bilivideo.cn），重新请求常会换节点
    ("Read timed out", "network", "下载视频时网络不稳定（下载节点超时或断连）"),
    ("UNEXPECTED_EOF", "network", "下载视频时网络不稳定（下载节点超时或断连）"),
    ("Connection reset", "network", "下载视频时网络不稳定（下载节点超时或断连）"),
    ("ConnectionResetError", "network", "下载视频时网络不稳定（下载节点超时或断连）"),
    ("Connection aborted", "network", "下载视频时网络不稳定（下载节点超时或断连）"),
    ("Remote end closed connection", "network", "下载视频时网络不稳定（下载节点超时或断连）"),
    ("IncompleteRead", "network", "下载视频时网络不稳定（下载节点超时或断连）"),
    ("timed out", "network", "下载视频时网络不稳定（下载节点超时或断连）"),
    ("Giving up after", "network", "下载视频时网络不稳定（下载节点超时或断连）"),
)


def failure_hint(report: Optional[WatchReport], stderr: str = "") -> tuple[str, str]:
    """返回 ``(kind, 中文说明)``；只依据英文 hint 关键词（yt-dlp 的中文报错可能是乱码）。"""
    blob = "\n".join([*(report.unavailable if report else []), report.visual_status if report else "", stderr[-4000:]])
    for needle, kind, text in _HINTS:
        if needle.lower() in blob.lower():
            return kind, text
    return "unknown", "视频没能下载或解析"


# ───────── 目录清理 ─────────


def cleanup_dir(path: str | os.PathLike[str], retries: int = 3) -> bool:
    """阻塞操作，调用方放线程里跑。ffmpeg/yt-dlp 刚退出时文件可能还被占用，稍等重试。"""
    p = Path(path)
    for i in range(retries):
        if not p.exists():
            return True
        shutil.rmtree(p, ignore_errors=True)
        if not p.exists():
            return True
        time.sleep(0.5 * (i + 1))
    return not p.exists()


def cleanup_stale_runs(runs_root: str | os.PathLike[str]) -> int:
    """``on_load`` 时清理上一次 Runner 遗留的临时目录（Runner 重启会丢后台任务）。"""
    root = Path(runs_root)
    if not root.is_dir():
        return 0
    n = 0
    for child in root.iterdir():
        if child.is_dir() and cleanup_dir(child, retries=1):
            n += 1
    return n


# ───────── 组装 argv ─────────


def build_watch_argv(
    settings: WatchSettings,
    url: str,
    *,
    mode: str,
    out_dir: str,
    cookies: Optional[str],
    max_frames: Optional[int] = None,
) -> list[str]:
    """``mode``：``probe``（transcript + no-whisper）、``full``（efficient 抽帧）、``transcript``。

    ``cookies=None`` 时传 ``--cookies ""``，屏蔽 ``.env`` 里配置的 B站 jar。
    ``max_frames`` 只用于 ``full``；不传则用 ``settings.max_frames``。
    """
    if not url.startswith("https://"):
        raise WatchError("内部错误：只允许传规范化后的 https URL", "internal")
    argv = [settings.python(), str(settings.script_path()), url, "--engine", "local", "--out-dir", out_dir]
    if mode == "probe":
        argv += ["--detail", "transcript", "--no-whisper"]
    elif mode == "full":
        argv += [
            "--detail",
            "efficient",
            "--max-frames",
            str(max(1, min(FRAMES_HARD_MAX, int(max_frames or settings.max_frames)))),
            "--resolution",
            str(int(settings.resolution)),
        ]
    elif mode == "transcript":
        argv += ["--detail", "transcript"]
    else:
        raise WatchError(f"内部错误：未知模式 {mode}", "internal")
    argv += ["--cookies", cookies or ""]
    return argv


# ───────── 一次完整的 watch 运行 ─────────


@dataclass
class WatchRun:
    mode: str
    report: WatchReport
    process: ProcessResult
    out_dir: str


class WatchRunner:
    """每个视频任务一个实例：管理本次专用目录（cwd、cookie 副本、out-dir）。

    用法::

        runner = WatchRunner(settings, runs_root, tools)
        try:
            probe = await runner.run("probe", url, platform, timeout=90)
            ...
        finally:
            await runner.cleanup()
    """

    def __init__(self, settings: WatchSettings, runs_root: str | os.PathLike[str], tools: dict[str, Optional[str]]):
        self.settings = settings
        self.run_dir = Path(runs_root) / f"run-{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:8]}"
        self.tools = tools
        self._env: Optional[dict[str, str]] = None

    def _prepare(self) -> None:
        self.run_dir.mkdir(parents=True, exist_ok=True)

    def _copy_cookies(self, platform: str) -> Optional[str]:
        """只对 B站链接带 cookie；每次复制一份，避免并发写坏原 jar、YouTube cookie 混入。"""
        if platform != "bilibili":
            return None
        src = self.settings.cookies_path()
        if not src or not src.is_file():
            return None
        dst = self.run_dir / "cookies.txt"
        shutil.copyfile(src, dst)
        return str(dst)

    def cookies_source(self, platform: str) -> Optional[str]:
        """给 watch-long 用：原 Cookie 文件路径（它自己会复制私有副本，不改原文件）；只对 B站。"""
        if platform != "bilibili":
            return None
        src = self.settings.cookies_path()
        return str(src) if src and src.is_file() else None

    def prepare(self) -> None:
        self._prepare()

    def env(self) -> dict[str, str]:
        if self._env is None:
            dirs = [*(os.path.expandvars(os.path.expanduser(d)) for d in self.settings.extra_path_dirs), *tool_dirs(self.tools)]
            self._env = build_watch_env(dirs)
        return self._env

    async def run(
        self, mode: str, url: str, platform: str, *, timeout: float, max_frames: Optional[int] = None
    ) -> WatchRun:
        await asyncio.to_thread(self._prepare)
        out_dir = self.run_dir / mode
        await asyncio.to_thread(out_dir.mkdir, parents=True, exist_ok=True)
        cookies = await asyncio.to_thread(self._copy_cookies, platform)
        argv = build_watch_argv(
            self.settings, url, mode=mode, out_dir=str(out_dir), cookies=cookies, max_frames=max_frames
        )
        try:
            proc = await run_process(argv, timeout=timeout, cwd=str(self.run_dir), env=self.env())
        finally:
            if cookies:  # 用完立刻删，后面的理解阶段（claude CLI）不应看到它
                await asyncio.to_thread(_unlink_quiet, cookies)
        if proc.timed_out:
            raise WatchError(f"处理超时（{int(timeout)} 秒）", "timeout")
        report = parse_report(proc.stdout)
        if not report.work_dir:
            m = RE_ERR_WORKDIR.search(proc.stderr)
            if m:
                report.work_dir = m.group("dir").strip()
        if not proc.stdout.strip():
            tail = proc.stderr.strip().splitlines()[-1:] or [f"退出码 {proc.returncode}"]
            raise WatchError(f"watch.py 没有输出报告：{tail[0][:300]}", "no_report")
        # 报告里的路径不可信：工作目录、帧文件都必须在本次目录里，且帧文件确实存在
        root = os.path.normcase(os.path.abspath(self.run_dir))
        if report.work_dir and not os.path.normcase(os.path.abspath(report.work_dir)).startswith(root + os.sep):
            report.work_dir = ""
        report.info = await asyncio.to_thread(read_info_json, report.work_dir)
        report.frames = [
            f
            for f in report.frames
            if os.path.normcase(os.path.abspath(f.path)).startswith(root + os.sep) and os.path.isfile(f.path)
        ]
        if report.frames_dir and not os.path.normcase(os.path.abspath(report.frames_dir)).startswith(root + os.sep):
            report.frames_dir = ""
        return WatchRun(mode, report, proc, str(out_dir))

    async def cleanup(self) -> bool:
        return await asyncio.to_thread(cleanup_dir, self.run_dir)


def _unlink_quiet(path: str) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass


# ───────── 自检 ─────────


async def self_check(settings: WatchSettings, tools: dict[str, Optional[str]]) -> list[tuple[str, str]]:
    """返回 ``[(level, message)]``，level 为 ``error`` / ``warning`` / ``info``。不输出 cookie 内容。"""
    issues: list[tuple[str, str]] = []
    script = settings.script_path()
    if not script.is_file():
        issues.append(("error", f"找不到 watch.py：{script}"))
    else:
        try:
            res = await run_process([settings.python(), str(script), "--help"], timeout=30, cwd=str(script.parent))
            if res.timed_out:
                issues.append(("warning", "watch.py --help 超时"))
            elif "--engine" not in res.stdout:
                issues.append(("error", "watch.py --help 输出异常，可能版本不兼容"))
            elif "siliconflow" not in res.stdout:
                issues.append(
                    (
                        "warning",
                        "watch.py 的 --whisper 可选值里没有 siliconflow：硅基流动补丁可能被 `npx skills update` 覆盖，"
                        "请按 ~/.config/watch/patches/README.txt 重新打补丁",
                    )
                )
        except OSError as exc:
            issues.append(("error", f"无法运行 watch.py：{exc}"))
        download = script.parent / "download.py"
        try:
            patched = "caption-status" in await asyncio.to_thread(download.read_text, encoding="utf-8")
        except (OSError, ValueError):
            patched = False
        if not patched:
            issues.append(
                (
                    "warning",
                    "watch 的 download.py 里没有 B站字幕补丁（caption-status）：可能被 `npx skills update` 覆盖，"
                    "B站视频会退回语音转写；请按 ~/.config/watch/patches/README.txt 重新打补丁",
                )
            )
    for name in TOOL_NAMES:
        if not tools.get(name):
            level = "error" if name in ("yt-dlp", "ffmpeg", "ffprobe") else "warning"
            issues.append((level, f"找不到 {name}，请在配置 watch.extra_path_dirs 里填它所在的目录"))
    cookies = settings.cookies_path()
    if cookies and not cookies.is_file():
        issues.append(("warning", "B站 cookie 文件不存在，B站视频将不带登录态下载（画质与可用性可能受限）"))
    return issues
