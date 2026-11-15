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


def host_source_dir() -> Path | None:
    """宿主源码所在目录（含 ``src/`` 包）；找不到返回 None。

    旧版一键包是 ``modules/MaiBot/src``；1.4.5 起改为 PyPI 安装，源码在
    ``modules/MaiBot/.onekey/environments/<id>/Lib/site-packages/src``。
    """
    if (MAIBOT_ROOT / "src" / "plugin_runtime").is_dir():
        return MAIBOT_ROOT
    for sp in sorted((MAIBOT_ROOT / ".onekey" / "environments").glob("*/Lib/site-packages")):
        if (sp / "src" / "plugin_runtime").is_dir():
            return sp
    return None


def host_manifest_model():
    """只读导入宿主的 PluginManifest；找不到 MaiBot 源码返回 None。

    宿主的日志模块在导入时会在当前目录建 ``logs/`` 并一直占用文件句柄，
    所以导入期间切到一个固定的临时目录（每次复用，不累积）。
    """
    import os
    import tempfile

    host = host_source_dir()
    if host is None:
        return None
    cwd = Path(tempfile.gettempdir()) / "vu-test-host-cwd"
    cwd.mkdir(exist_ok=True)
    old_cwd = os.getcwd()
    # 追加到末尾：只借用宿主的 ``src`` 包，依赖仍优先用当前测试环境里的
    sys.path.append(str(host))
    os.chdir(cwd)
    # 安装版宿主导入时要求指定实例目录；指向同一个临时目录，日志等不会写进真实实例
    old_instance = os.environ.get("MAIBOT_INSTANCE_DIR")
    os.environ["MAIBOT_INSTANCE_DIR"] = str(cwd)
    try:
        from src.plugin_runtime.runner.manifest_validator import PluginManifest
    finally:
        if old_instance is None:
            os.environ.pop("MAIBOT_INSTANCE_DIR", None)
        else:
            os.environ["MAIBOT_INSTANCE_DIR"] = old_instance
        os.chdir(old_cwd)
        sys.path.remove(str(host))
    return PluginManifest


# 单测里不输出插件日志（失败路径会故意触发 warning / exception 日志）
import logging  # noqa: E402

logging.getLogger("plugin").setLevel(logging.CRITICAL + 1)
