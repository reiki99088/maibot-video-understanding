"""假的 watch_adaptive.py：按 FAKE_WA_SCENARIO 模拟 ``run`` / ``contact`` 的输出（JSON + manifest + 帧 + 联系表）。

FAKE_WA_LOG 若设置，每次调用追加一行 JSON（argv、WATCH_COOKIES_FILE、TMPDIR、cwd），供断言。
场景：ok | captions（退出码 4，帧照样发布）| final（3）| refused（2）| hang | badframes（帧数对不上）
| outside（manifest 指向目录外的帧）| nocontact（联系表失败）。
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

UPSTREAM_PINS = {'watch.py': '0000000000000000000000000000000000000000000000000000000000000000',
                 'download.py': '1111111111111111111111111111111111111111111111111111111111111111'}

N_FRAMES = 4
DURATION = 1800.0


def emit(obj: dict) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=1))


def cmd_run(argv: list[str], scenario: str) -> int:
    url = argv[1]
    out = Path(argv[argv.index("--out") + 1])
    if out.exists():
        emit({"error": f"{out} exists", "exit_code": 2})
        return 2
    for bad in ("--reuse", "--reuse-from", "--replace", "--accept-source-gaps", "--allow-drift"):
        if bad in argv:
            emit({"error": f"forbidden flag {bad}", "exit_code": 2})
            return 2
    if scenario == "hang":
        time.sleep(120)
        return 0
    if scenario == "refused":
        emit({"error": "upstream watch drifted from the pinned hashes", "exit_code": 2})
        return 2
    if scenario == "final":
        print("[wa] final check failed", file=sys.stderr)
        emit({"error": "final PTS check failed after repair: gap 75s", "exit_code": 3})
        return 3
    frames_dir = out / "frames"
    frames_dir.mkdir(parents=True)
    frames = []
    for i in range(N_FRAMES):
        p = frames_dir / f"a00_{i:05d}.jpg"
        p.write_bytes(b"\xff\xd8fakejpeg")
        pts = 30.0 + i * 450.0
        frames.append({"path": str(p.resolve()), "pts": pts, "kind": "deictic" if i == 1 else "change",
                       "protected": i == 1, "reason": "deictic: 这个地方" if i == 1 else "scene change"})
    if scenario == "outside":
        frames[0]["path"] = str(Path(os.environ.get("TMPDIR") or out).parent / "elsewhere.jpg")
    captions = scenario != "captions"
    tr = [{"start": 1.2, "end": 3.0, "text": "大家好，今天拆解相机处理器"},
          {"start": 1201.5, "end": 1204.0, "text": "这里就是 EXPEED7 的核心"}] if captions else []
    segments = [
        {"index": 1, "start": 0.0, "end": 900.0, "chapters": [], "frames": frames[:2], "transcript": tr[:1]},
        {"index": 2, "start": 900.0, "end": DURATION, "chapters": [], "frames": frames[2:], "transcript": tr[1:]},
    ]
    n = N_FRAMES + (1 if scenario == "badframes" else 0)
    manifest = {
        "tool": "watch_adaptive",
        "video": {"source": url, "title": "长视频测试", "uploader": "测试UP", "duration": DURATION},
        "transcript": {"source": "captions (zh, automatic, bilibili AI ai-zh)" if captions else None,
                       "caption_problem": None if captions else "no caption track"},
        "stats": {"frames": n},
        "final_check": {"passed": True, "ok": True, "problems": []},
        "segments": segments,
        "contacts": [],
    }
    (out / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    (out / ".watch_adaptive_owner").write_text("{}", encoding="utf-8")
    code = 0 if captions else 4
    emit({"manifest": str((out / "manifest.json").resolve()), "exit_code": code, "frames": n,
          "per_minute": {"min": 0, "median": 1, "max": 2}, "max_gap_sec": 450.0,
          "final_check": {"ok": True, "passed": True, "problems": []},
          "warnings": [], "transcript_source": manifest["transcript"]["source"],
          "caption_problem": None if captions else "no caption track", "caption_kind": None if captions else "no_tracks"})
    return code


def cmd_contact(argv: list[str], scenario: str) -> int:
    job = Path(argv[1])
    if scenario == "nocontact":
        emit({"error": "ffmpeg tile failed", "exit_code": 1})
        return 1
    mpath = job / "manifest.json"
    man = json.loads(mpath.read_text(encoding="utf-8"))
    frames = [f for sg in man["segments"] for f in sg["frames"]]
    cdir = job / "contact" / "full"
    cdir.mkdir(parents=True)
    sheet = cdir / "sheet_01.jpg"
    sheet.write_bytes(b"\xff\xd8fakesheet")
    lines = ["# Contact sheets · full", "", "| # | time | mark | frame |", "|---|---|---|---|"]
    lines += [f"| {i} | 00:00 | {'P' if f.get('protected') else ''} | `{f['path']}` |" for i, f in enumerate(frames, 1)]
    (cdir / "index.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    entry = {"label": "full", "sheets": [{"path": str(sheet.resolve()), "from": frames[0]["pts"], "to": frames[-1]["pts"],
                                          "first_index": 1, "count": len(frames)}],
             "index": str((cdir / "index.md").resolve())}
    man["contacts"].append(entry)
    mpath.write_text(json.dumps(man, ensure_ascii=False), encoding="utf-8")
    emit({"contact": "full", "frames": len(frames), "sheets": [str(sheet.resolve())], "index": entry["index"]})
    return 0


def main() -> int:
    argv = sys.argv[1:]
    scenario = os.environ.get("FAKE_WA_SCENARIO", "ok")
    log = os.environ.get("FAKE_WA_LOG")
    if log:
        with open(log, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"argv": argv, "cookies": os.environ.get("WATCH_COOKIES_FILE"),
                                 "tmpdir": os.environ.get("TMPDIR"), "cwd": os.getcwd()}, ensure_ascii=False) + "\n")
    if argv[0] == "run":
        return cmd_run(argv, scenario)
    if argv[0] == "contact":
        return cmd_contact(argv, scenario)
    return 2


if __name__ == "__main__":
    sys.exit(main())
