"""在插件目录之外把 ``plugin/`` 当成包导入（模拟 MaiBot 加载器的 submodule_search_locations）。

MaiBot 用 ``spec_from_file_location(<包名>, plugin.py, submodule_search_locations=[插件目录])`` 加载，
插件内部模块之间用相对导入；这里建一个同样结构的空包，便于单测与工具脚本只导入子模块。
"""

from __future__ import annotations

import importlib
import importlib.util
import sys
import types
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parents[1]
PLUGIN_DIR = PROJECT_DIR / "plugin"
PKG = "vu_plugin"


def load_pkg() -> types.ModuleType:
    pkg = sys.modules.get(PKG)
    if pkg is None:
        pkg = types.ModuleType(PKG)
        pkg.__path__ = [str(PLUGIN_DIR)]  # type: ignore[attr-defined]
        pkg.__package__ = PKG
        sys.modules[PKG] = pkg
    return pkg


def mod(name: str) -> types.ModuleType:
    load_pkg()
    return importlib.import_module(f"{PKG}.{name}")


def load_plugin_entry(name: str = "_maibot_plugin_local_video_understanding_test") -> types.ModuleType:
    """完整模拟加载器：把 plugin.py 作为包根执行（需要 maibot_sdk，即 python-env）。"""
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(
        name, str(PLUGIN_DIR / "plugin.py"), submodule_search_locations=[str(PLUGIN_DIR)]
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module
