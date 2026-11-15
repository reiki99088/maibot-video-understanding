"""客观理解结果缓存：按去重键落盘到 ``ctx.paths.data_dir/cache``，默认保留 30 天。

这是技术缓存而不是记忆：跨群复用，只省下重复下载与理解的开销（PLAN 4.8、5.8）。
M2 的见闻库（``videos`` 表）可以直接吃这里的记录。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import time
import uuid
from pathlib import Path
from typing import Any, Optional

__all__ = ["ResultCache", "CACHE_VERSION", "TMP_STALE_SECONDS"]

CACHE_VERSION = 1
TMP_STALE_SECONDS = 3600.0  # 超过这么久的 .tmp 才算写入中断留下的垃圾


class ResultCache:
    def __init__(self, root: str | os.PathLike[str], ttl_days: float = 30.0) -> None:
        self.root = Path(root)
        self.ttl_seconds = max(0.0, float(ttl_days)) * 86400

    def _path(self, key: str) -> Path:
        # Windows 文件名不区分大小写，而 YouTube id 区分：附上精确键的短哈希
        safe = re.sub(r"[^A-Za-z0-9_-]", "_", key)[:80]
        digest = hashlib.sha1(key.encode("utf-8")).hexdigest()[:10]
        return self.root / f"{safe}_{digest}.json"

    def _get_sync(self, key: str) -> Optional[dict[str, Any]]:
        p = self._path(key)
        try:
            with open(p, encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            return None
        if not isinstance(data, dict) or data.get("key") != key or data.get("version") != CACHE_VERSION:
            return None
        if self.ttl_seconds and time.time() - float(data.get("created_at") or 0) > self.ttl_seconds:
            return None
        return data

    def _put_sync(self, key: str, record: dict[str, Any]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        data = {**record, "key": key, "version": CACHE_VERSION, "created_at": record.get("created_at") or time.time()}
        p = self._path(key)
        # 临时文件名每次都不同：同一个键可能被两个任务同时写（如 /watch 与 watch_video 同时看完同一个视频），
        # 共用一个 .tmp 会互相把对方的文件改名走（FileNotFoundError）或撞上占用（PermissionError）
        tmp = p.with_name(f"{p.stem}.{os.getpid()}-{uuid.uuid4().hex[:8]}.tmp")
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=1)
        # Windows 上刚写完的文件可能被杀毒 / 索引短暂占用，os.replace 会拒绝访问：稍等重试
        for attempt in range(5):
            try:
                os.replace(tmp, p)
                return
            except PermissionError:
                if attempt == 4:
                    try:
                        os.remove(tmp)
                    except OSError:
                        pass
                    raise
                time.sleep(0.05 * (attempt + 1))

    def _purge_sync(self) -> int:
        if not self.root.is_dir() or not self.ttl_seconds:
            return 0
        n = 0
        now = time.time()
        for p in self.root.glob("*.json"):
            try:
                with open(p, encoding="utf-8") as fh:
                    created = float(json.load(fh).get("created_at") or 0)
            except (OSError, ValueError, AttributeError):
                created = 0
            if now - created > self.ttl_seconds:
                try:
                    p.unlink()
                    n += 1
                except OSError:
                    pass
        # 只清理早已没人写的临时文件：加载时的清理和刚到的写入可能同时进行，新的 .tmp 可能正在被改名
        for p in self.root.glob("*.tmp"):
            try:
                if now - p.stat().st_mtime > TMP_STALE_SECONDS:
                    p.unlink()
            except OSError:
                pass
        return n

    async def get(self, key: str) -> Optional[dict[str, Any]]:
        return await asyncio.to_thread(self._get_sync, key)

    async def put(self, key: str, record: dict[str, Any]) -> None:
        await asyncio.to_thread(self._put_sync, key, record)

    async def purge(self) -> int:
        return await asyncio.to_thread(self._purge_sync)
