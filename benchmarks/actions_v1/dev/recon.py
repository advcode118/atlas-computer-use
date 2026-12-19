"""Read answers for a new set with a plain scripted browser. No model, no cost; neither tool is run on the pages.

Edit SITES, then: PYTHONIOENCODING=utf-8 python benchmarks/actions_v1/dev/recon.py [name ...]
A site that shows a human check is left out of the set; it is never worked round.
"""
import asyncio
import re
import sys

from playwright.async_api import async_playwright

BOXES = ",".join(f"input[{k}]:visible" for k in ("type=search", "name=s", "name=q", "name=search", "type=text"))


async def none(page, value):
    """Only open the page."""


async def link(page, value):
    """Follow the link called ``value`` (else the first that holds it); "A>B" follows two."""
    for name in value.split(">"):
        links = await page.evaluate("()=>[...document.querySelectorAll('a[href]')].map(a=>[String(a.innerText||'').trim(),a.href])")
        hit = [x for x in links if x[0].lower() == name.lower()] or [x for x in links if name.lower() in x[0].lower()]
        print("   LINK", name, hit[:3])
        if hit:
            await page.goto(hit[0][1], wait_until="domcontentloaded")
            await page.wait_for_timeout(1500)


async def search(page, value):
    """Type into the first search box, press Enter, then follow the link called ``value``."""
    box = page.locator(BOXES).first
    await box.fill(value, timeout=8000)
    await box.press("Enter")
    await page.wait_for_timeout(3000)
    print("   SEARCH", page.url)
    await link(page, value)


# name: (start address, what to do, values, pattern of the facts to print)
SITES = {
    "example": ("https://example.com/", none, ["x"], r".{0,120}"),
}


async def main():
    only = sys.argv[1:]
    async with async_playwright() as p:
        browser, gate = await p.chromium.launch(), asyncio.Semaphore(4)

        async def one(name, value):
            url, do, _, rx = SITES[name]
            async with gate:
                ctx = await browser.new_context(locale="en-GB", viewport={"width": 1280, "height": 1600})
                page = await ctx.new_page()
                page.set_default_timeout(8000)
                try:
                    await page.goto(url, wait_until="domcontentloaded", timeout=25000)
                    await page.wait_for_timeout(1500)
                    await do(page, value)
                    await page.wait_for_timeout(2000)
                    text = re.sub(r"\s+", " ", await page.locator("body").inner_text())
                    got = " ## ".join([m.group(0) for m in re.finditer(rx, text)][:4]) or "NO MATCH " + text[:300]
                except Exception as exc:  # noqa: BLE001
                    got = "ERR " + str(exc)[:200].replace("\n", " ")
                print(f"{name} [{value}] {page.url[:100]}\n     {got}", flush=True)
                await ctx.close()
        await asyncio.gather(*(one(n, v) for n in SITES if not only or n in only for v in SITES[n][2]))
        await browser.close()


asyncio.run(main())
