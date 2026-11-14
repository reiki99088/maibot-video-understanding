"""M0 探针插件的离线冒烟：加载、manifest、vlm 探测（假 llm）、钩子链、context.append 观测。不跑 watch / claude。"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import logging
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from _util import ROOT, host_manifest_model, run

PROBE_DIR = ROOT / "tools" / "m0_probe_plugin"


def load_probe():
    name = "_vu_m0_probe_test"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, str(PROBE_DIR / "plugin.py"), submodule_search_locations=[str(PROBE_DIR)])
    m = importlib.util.module_from_spec(spec)
    sys.modules[name] = m
    spec.loader.exec_module(m)
    return m


class ProbeSmoke(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="vu-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_manifest(self):
        PluginManifest = host_manifest_model()
        if PluginManifest is None:
            self.skipTest("找不到 MaiBot 源码目录")
        PluginManifest.model_validate(json.loads((PROBE_DIR / "_manifest.json").read_text(encoding="utf-8")))

    def test_run(self):
        M = load_probe()
        appended, llm_calls = [], []

        async def generate(prompt, **kw):
            llm_calls.append((prompt, kw))
            return {"success": True, "response": " ".join(f"{i:02d}" for i in range(1, 13))}

        async def append(sid, content, **kw):
            appended.append((sid, content[0]["data"]))
            return {"success": True}

        async def call_capability(name, timeout_ms=None, **kw):
            return [{"session_id": "sess-A", "group_id": "G7319024", "is_group_session": True}]

        async def go():
            p = M.create_plugin()
            p.set_plugin_config(
                {"plugin": {"enabled": True, "config_version": "1.0.0"}, "probe": {"start_delay_seconds": 0, "run_watch": False, "run_claude": False, "target_group": "G7319024", "project_dir": str(ROOT)}}
            )
            ctx = SimpleNamespace(
                logger=logging.getLogger("plugin.local.vu-m0-probe.test"),
                paths=SimpleNamespace(data_dir=self.tmp / "data", runtime_dir=self.tmp / "rt"),
                llm=SimpleNamespace(generate=generate),
                maisaka=SimpleNamespace(context=SimpleNamespace(append=append)),
                call_capability=call_capability,
            )
            p._set_context(ctx)
            await p.on_load()
            await asyncio.wait_for(p._task, 60)
            # 钩子链：EARLY 加标记工具 → LATE 看到并删掉
            items = [{"role": "user", "content": appended[0][1]}]
            kw = {"session_id": "sess-A", "tool_definitions": [{"type": "function", "function": {"name": "reply"}}], "items": items}
            early = await p.probe_early(**kw)
            late = await p.probe_late(**early["modified_kwargs"])
            self.assertEqual([t["function"]["name"] for t in late["modified_kwargs"]["tool_definitions"]], ["reply"])
            await p.on_unload()
            return p

        p = run(go())
        r = p.results
        self.assertTrue(r["M0-1_vlm_12_images"]["ok"])
        self.assertTrue(r["M0-1_vlm_12_images"]["read_all_in_order"])
        self.assertEqual(r["M0-1_vlm_12_images"]["images_sent"], 12)
        prompt, kw = llm_calls[0]
        self.assertEqual(kw["task_name"], "vlm")
        self.assertEqual(sum(1 for c in prompt[0]["content"] if c["type"] == "image_url"), 12)
        self.assertTrue(r["M0-2_watch_in_runner"]["skipped"])
        self.assertTrue(r["M0-5_context_append"]["ok"])
        self.assertEqual(appended[0][0], "sess-A")
        self.assertTrue(r["M0-6_hook_chain"]["ok"])
        self.assertTrue(r["M0-5_seen_in_planner"]["ok"])
        saved = json.loads((self.tmp / "data" / "m0_results.json").read_text(encoding="utf-8"))
        self.assertNotIn("G7319024", json.dumps(saved))  # 结果里不写群号
        self.assertFalse((self.tmp / "rt").exists() and any((self.tmp / "rt").iterdir()))


if __name__ == "__main__":
    unittest.main()
