#!/usr/bin/env python3
"""Install / check the watch skill bundle (watch + watch-long + video-understanding).

    python install.py                       # copy the 3 skills into ~/.agents/skills, then --check
    python install.py --target DIR [--target DIR2]   # other skill roots (e.g. ~/.claude/skills)
    python install.py --mode link           # symlink instead of copy (needs symlink rights on Windows)
    python install.py --force               # replace existing skills (old ones are renamed *.bak-<time>)
    python install.py --check [--json]      # only check an existing install
    python install.py --selftest            # also run the patch tests and the watch-long selftest (~3 min)

Stdlib only. Never writes keys or cookies; creates ~/.config/watch/.env from config/watch.env.example
only if it does not exist yet.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SKILLS = ("watch", "watch-long", "video-understanding")
TOOLS = ("yt-dlp", "ffmpeg", "ffprobe", "deno")
ENV_FILE = Path.home() / ".config" / "watch" / ".env"
IGNORE = shutil.ignore_patterns("__pycache__", "*.pyc")


def sha256(path: Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def read_pins(script: Path) -> dict[str, str]:
    try:
        text = script.read_text(encoding="utf-8")
    except OSError:
        return {}
    m = re.search(r"UPSTREAM_PINS\s*=\s*\{(.*?)\}", text, re.S)
    return dict(re.findall(r"['\"]([\w.]+)['\"]\s*:\s*['\"]([0-9a-f]{64})['\"]", m.group(1))) if m else {}


def install(target: Path, mode: str, force: bool) -> list[str]:
    done = []
    target.mkdir(parents=True, exist_ok=True)
    for name in SKILLS:
        src, dst = ROOT / "skills" / name, target / name
        if dst.exists() or dst.is_symlink():
            if src.resolve() == dst.resolve():
                done.append(f"{dst} already points at this bundle")
                continue
            if not force:
                raise SystemExit(f"{dst} exists; pass --force to replace it (it will be renamed, not deleted)")
            bak = dst.with_name(f"{name}.bak-{time.strftime('%Y%m%d-%H%M%S')}")
            dst.rename(bak)
            done.append(f"renamed old {dst.name} -> {bak.name}")
        if mode == "link":
            dst.symlink_to(src, target_is_directory=True)
        else:
            shutil.copytree(src, dst, ignore=IGNORE)  # byte-exact copy: pins depend on raw bytes
        done.append(f"{mode} {src} -> {dst}")
    if not ENV_FILE.exists():
        ENV_FILE.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / "config" / "watch.env.example", ENV_FILE)
        if os.name != "nt":
            os.chmod(ENV_FILE, 0o600)
        done.append(f"created {ENV_FILE} from the example: fill in SILICONFLOW_API_KEY / WATCH_COOKIES_FILE")
    return done


def check(target: Path) -> dict:
    watch, wl = target / "watch", target / "watch-long"
    res: dict = {"target": str(target), "python": sys.version.split()[0], "ok": True, "problems": [], "warnings": []}

    def bad(msg: str) -> None:
        res["ok"] = False
        res["problems"].append(msg)

    if sys.version_info < (3, 10):
        bad("Python 3.10+ required")
    for name in SKILLS:
        if not (target / name / "SKILL.md").is_file():
            bad(f"missing skill {name} under {target}")
    res["tools"] = {t: shutil.which(t) for t in TOOLS}
    for t in ("yt-dlp", "ffmpeg", "ffprobe"):
        if not res["tools"][t]:
            bad(f"{t} not on PATH")
    if not res["tools"]["deno"]:
        res["warnings"].append("deno not on PATH: YouTube downloads may fail (yt-dlp needs a JS runtime)")
    pins = read_pins(wl / "scripts" / "watch_adaptive.py")
    res["pins"] = {}
    for f, pin in pins.items():
        got = sha256(watch / "scripts" / f)
        res["pins"][f] = "ok" if got == pin else f"MISMATCH ({(got or 'missing')[:12]} != {pin[:12]})"
        if got != pin:
            bad(f"watch/scripts/{f} differs from the pin in watch_adaptive.py (line endings changed? patches lost?)")
    if not pins:
        bad("could not read UPSTREAM_PINS from watch-long/scripts/watch_adaptive.py")
    try:
        dl = (watch / "scripts" / "download.py").read_text(encoding="utf-8")
        if "caption-status" not in dl:
            bad("download.py lacks the Bilibili subtitle patch (caption-status)")
    except OSError:
        bad("watch/scripts/download.py missing")
    try:
        out = subprocess.run([sys.executable, str(watch / "scripts" / "watch.py"), "--help"], capture_output=True,
                             text=True, encoding="utf-8", errors="replace", timeout=60).stdout
        if "siliconflow" not in out:
            bad("watch.py --help lacks siliconflow (SiliconFlow patch lost)")
    except (OSError, subprocess.TimeoutExpired) as exc:
        bad(f"cannot run watch.py --help: {exc}")
    res["env_file"] = str(ENV_FILE) if ENV_FILE.exists() else None
    if ENV_FILE.exists():
        keys = {}
        for line in ENV_FILE.read_text(encoding="utf-8", errors="replace").splitlines():
            m = re.match(r"\s*([A-Z_]+)\s*=\s*(.*?)\s*$", line)
            if m:
                keys[m.group(1)] = m.group(2).strip().strip('"')
        backend = keys.get("WATCH_WHISPER_BACKEND", "auto")
        need = {"siliconflow": "SILICONFLOW_API_KEY", "groq": "GROQ_API_KEY", "openai": "OPENAI_API_KEY"}.get(backend)
        if need and not keys.get(need) and not os.environ.get(need):
            res["warnings"].append(f"WATCH_WHISPER_BACKEND={backend} but {need} is empty: videos without captions get no transcript")
        if keys.get("WATCH_ENGINE", "auto") != "local" and keys.get("GEMINI_API_KEY"):
            res["warnings"].append("WATCH_ENGINE is not 'local' and GEMINI_API_KEY is set: watch.py may upload videos to Google "
                                   "unless callers pass --engine local")
        cj = keys.get("WATCH_COOKIES_FILE")
        if not cj:
            res["warnings"].append("WATCH_COOKIES_FILE empty: Bilibili AI subtitles unavailable (falls back to ASR)")
        elif not Path(os.path.expanduser(cj)).is_file():
            res["warnings"].append("WATCH_COOKIES_FILE points at a missing file")
    else:
        res["warnings"].append(f"{ENV_FILE} missing: run install.py (without --check) to create it")
    return res


def selftest(target: Path) -> bool:
    env = dict(os.environ, WATCH_SCRIPTS=str(target / "watch" / "scripts"), PYTHONUTF8="1")
    ok = True
    for argv in ([sys.executable, str(ROOT / "patches" / "test_bilibili_subs.py")],
                 [sys.executable, str(target / "watch-long" / "scripts" / "watch_adaptive.py"), "selftest"]):
        print("$", " ".join(argv[1:]), flush=True)
        r = subprocess.run(argv, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace")
        tail = [ln for ln in (r.stderr + r.stdout).splitlines() if re.match(r"^(Ran |OK|FAILED)", ln)]
        print("  " + " | ".join(tail[-2:]) + f"  (exit {r.returncode})", flush=True)
        ok = ok and r.returncode == 0
    return ok


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--target", action="append", help="skill root (repeatable; default ~/.agents/skills)")
    ap.add_argument("--mode", choices=("copy", "link"), default="copy")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--check", action="store_true", help="only check, do not install")
    ap.add_argument("--selftest", action="store_true", help="also run the bundle's tests (~3 min)")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    targets = [Path(os.path.expanduser(t)).resolve() for t in (a.target or ["~/.agents/skills"])]
    ok = True
    for t in targets:
        if not a.check:
            for line in install(t, a.mode, a.force):
                print(line)
        res = check(t)
        if a.json:
            print(json.dumps(res, ensure_ascii=False, indent=1))
        else:
            print(f"[{'OK' if res['ok'] else 'PROBLEMS'}] {t}")
            for p in res["problems"]:
                print("  problem:", p)
            for w in res["warnings"]:
                print("  warning:", w)
        ok = ok and res["ok"]
        if a.selftest and res["ok"]:
            ok = selftest(t) and ok
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
