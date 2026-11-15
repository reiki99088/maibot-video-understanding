"""离线渲染 /watch 的图片卡片：读 e2e 保存的 record_full.json，生成 card.html 与 card.png。在插件目录之外运行。

用法（MaiBot 的 python-env）::

    python -B tools/render_card.py <record_full.json> [输出目录] [--cache]

截图方式与宿主 ``render.html2png`` 一致：视口 760 宽、``device_scale_factor=1.5``、只截 ``#card``、不访问外网。
用本机 Playwright 自带的 Chromium，不发任何消息。
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from vu_import import mod  # noqa: E402

detail = mod("detail")


async def render_png(page: str, out_png: Path) -> None:
    from playwright.async_api import async_playwright

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        try:
            ctx = await browser.new_context(viewport={"width": 760, "height": 900}, device_scale_factor=1.5)
            await ctx.route("**/*", lambda route: route.abort() if not route.request.url.startswith("data:") else route.continue_())
            tab = await ctx.new_page()
            await tab.set_content(page, wait_until="load")
            await tab.locator("#card").screenshot(path=str(out_png))
        finally:
            await browser.close()


async def main() -> int:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if not args:
        print(__doc__)
        return 2
    rec = json.loads(Path(args[0]).read_text(encoding="utf-8"))
    out = Path(args[1]) if len(args) > 1 else Path(args[0]).parent
    out.mkdir(parents=True, exist_ok=True)
    page = detail.card_html(rec, from_cache="--cache" in sys.argv)
    (out / "card.html").write_text(page, encoding="utf-8")
    await render_png(page, out / "card.png")
    from PIL import Image

    with Image.open(out / "card.png") as im:
        print(f"{out / 'card.png'}  {im.size[0]}x{im.size[1]}  {(out / 'card.png').stat().st_size // 1024} KB")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
