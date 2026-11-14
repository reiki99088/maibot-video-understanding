"""单测公共：把 ``plugin/`` 当包导入；不联网、不发消息。"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

from vu_import import PLUGIN_DIR, load_plugin_entry, mod  # noqa: E402,F401

FIXTURES = ROOT / "docs" / "fixtures"
FAKE_WATCH = Path(__file__).with_name("fake_watch.py")


def run(coro):
    return asyncio.run(coro)


MAIBOT_ROOT = Path(sys.executable).resolve().parent.parent / "modules" / "MaiBot"


def host_manifest_model():
    """只读导入宿主的 PluginManifest；找不到 MaiBot 源码返回 None。

    宿主的日志模块在导入时会在当前目录建 ``logs/`` 并一直占用文件句柄，
    所以导入期间切到一个固定的临时目录（每次复用，不累积）。
    """
    import os
    import tempfile

    if not MAIBOT_ROOT.is_dir():
        return None
    cwd = Path(tempfile.gettempdir()) / "vu-test-host-cwd"
    cwd.mkdir(exist_ok=True)
    old_cwd = os.getcwd()
    sys.path.insert(0, str(MAIBOT_ROOT))
    os.chdir(cwd)
    try:
        from src.plugin_runtime.runner.manifest_validator import PluginManifest
    finally:
        os.chdir(old_cwd)
        sys.path.remove(str(MAIBOT_ROOT))
    return PluginManifest


# 单测里不输出插件日志（失败路径会故意触发 warning / exception 日志）
import logging  # noqa: E402

logging.getLogger("plugin").setLevel(logging.CRITICAL + 1)
