"""Check every built direction at desktop and phone width, and take the pictures for index.html. Run after build.py."""
import asyncio
import io
import sys
from pathlib import Path

from PIL import Image
from playwright.async_api import async_playwright

DIST = Path(__file__).resolve().parent / "dist"
OUT = Path(sys.argv[1]) if len(sys.argv) > 1 else None


async def check(browser, x: str, tag: str, w: int, h: int, still: bool) -> bool:
    page = await browser.new_page(viewport={"width": w, "height": h}, reduced_motion="reduce" if still else "no-preference")
    bad: list[str] = []
    page.on("pageerror", lambda e: bad.append(str(e)))
    page.on("requestfailed", lambda r: r.url.startswith("file") and not r.url.endswith(".mp4") and bad.append(r.url))
    await page.goto((DIST / f"{x}.html").as_uri(), wait_until="load")
    if not still:  # the real race: scroll to it if needed, let both recordings finish, then inspect one run
        await page.evaluate("document.querySelector('#film').scrollIntoView()")
        await page.wait_for_function("document.querySelector('#race-toggle').dataset.state === 'ended'", timeout=45000)
        clocks = await page.evaluate("['again','bu'].map(k => document.querySelector('#race-clock-' + k).textContent).join(' / ')")
        if x == "b":
            await page.evaluate("scrollTo(0, 0)")
            Image.open(io.BytesIO(await page.screenshot())).convert("RGB").resize((1080, 675)).save(DIST / "shot-b.jpg", quality=86)
        await page.click(".run[data-run=first]")
        shown = await page.evaluate("[document.querySelector('#single-stage').offsetHeight > 100, document.querySelector('#race-stage').offsetHeight > 100]")
        await page.click(".tabs #python")
        panel = await page.is_visible("#p-python")
        ok = clocks == "1.8s / 18.2s" and shown == [True, x == "b"] and panel and not bad
        print(x, "race", clocks, "| inspector, race shown", shown, "| tabs", panel, "|", bad or "no errors", "|", "ok" if ok else "FAILED")
        await page.close()
        return ok
    over = await page.evaluate("document.documentElement.scrollWidth - innerWidth")
    if tag == "desktop" and x != "b":
        Image.open(io.BytesIO(await page.screenshot())).convert("RGB").resize((1080, 675)).save(DIST / f"shot-{x}.jpg", quality=86)
    if OUT:
        await page.screenshot(path=OUT / f"{x}-{tag}.png", full_page=True)
    ok = not bad and (over <= 0 or x == "now")
    print(x, tag, "sideways overflow", over, "|", bad or "no errors", "|", "ok" if ok else "FAILED")
    await page.close()
    return ok


async def main() -> None:
    async with async_playwright() as p:
        browser = await p.chromium.launch()
        jobs = [check(browser, x, t, w, h, True) for x in ["now", *"abcde"] for t, w, h in (("desktop", 1440, 900), ("phone", 390, 844), ("small", 360, 740))]
        done = await asyncio.gather(*jobs)
        done += await asyncio.gather(*(check(browser, x, "race", 1440, 900, False) for x in "abcde"))
        await browser.close()
    sys.exit(0 if all(done) else 1)


asyncio.run(main())
