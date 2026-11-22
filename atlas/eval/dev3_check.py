"""Live check of the dev3 grader bridge. No model calls.

    cd atlas && python eval/dev3_check.py [task ids or kinds ...]   (default: 12 tasks, 2 per kind)

For each task, with the Atlas user agent (so bot blocks against our arms show up):
  1. start page + expected answer            -> must FAIL (wrong page, or the value isn't shown there yet)
  2. drive to the end state with the CU harness's own reproducer (bench/verify_dev3.py _interact, imported
     read-only), read the page with Atlas's PAGE_TEXT_JS                    -> expected answer must PASS
  3. same end page + the CU's plausible WRONG value (answer tasks)         -> must FAIL
  4. Atlas's page text must equal the CU harness's own read (collect_page_evidence) of the same page.
Sequential and polite: one browser, one task at a time.
"""
from __future__ import annotations

import asyncio
import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from atlas.baseline_runner import PAGE_TEXT_JS, compose_page_text  # noqa: E402
from atlas.crawl import UA  # noqa: E402

_spec = importlib.util.spec_from_file_location("atlas_eval_dev3", ROOT / "eval" / "dev3.py")
dev3 = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(dev3)

DEFAULT = ["dev3_nav_ffmpeg_ffprobe", "dev3_nav_mit_hamlet", "dev3_value_ffmpeg_codename", "dev3_value_mysql_mediumint",
           "dev3_search_hex_plug", "dev3_search_archlinux_nginx", "dev3_form_demoqa_textbox", "dev3_form_formy_complete",
           "dev3_title_die_nl", "dev3_title_mit_romeo", "dev3_spa_letcode_total", "dev3_spa_elm_repeat"]


def _verify_mod():
    old = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        dev3._cu()
        import bench.verify_dev3 as v
        return v
    finally:
        sys.dont_write_bytecode = old


async def _text(page) -> str:
    return compose_page_text(await page.evaluate(PAGE_TEXT_JS))


def _row(answer, url, text):
    return {"answer": answer, "final_url": url, "final_text": text, "run_error": None, "scripts": ["check"]}


async def check(browser, v, task) -> list[str]:
    cu = task["cu_task"]
    exp = cu["expected_answer"]
    problems = []
    ctx = await browser.new_context(user_agent=UA, viewport={"width": 1366, "height": 900})
    page = await ctx.new_page()
    page.set_default_timeout(45000)
    try:
        resp = await page.goto(task["start_url"], wait_until="domcontentloaded")
        await page.wait_for_timeout(2500)
        status = resp.status if resp else None
        g = dev3.grade(task, _row(exp, page.url, await _text(page)))
        if g["pass"] is not False:
            problems.append(f"start page graded {g['pass']} ({g['reason']})")
        await v._interact(page, cu)
        await page.wait_for_load_state("domcontentloaded")
        await page.wait_for_timeout(1000)
        text = await _text(page)
        g = dev3.grade(task, _row(exp, page.url, text))
        if g["pass"] is not True:
            problems.append(f"end page + expected answer graded {g['pass']} ({g['reason']}) at {page.url}")
        wrong = v.WRONG.get(task["id"])
        if wrong:
            g = dev3.grade(task, _row(wrong, page.url, text))
            if g["pass"] is not False:
                problems.append(f"wrong value {wrong!r} graded {g['pass']}")
        cu_text = (await dev3._cu()["script_first"].collect_page_evidence(page)).text
        if cu_text != text:
            problems.append(f"page text differs from the CU read (atlas {len(text)} chars, cu {len(cu_text)})")
        return [f"start HTTP {status}", page.url] + problems
    finally:
        await ctx.close()


async def main(want: list[str]) -> int:
    from playwright.async_api import async_playwright
    v = _verify_mod()
    tasks = dev3.load_tasks(want or DEFAULT)
    bad = 0
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        for t in tasks:
            try:
                info = await check(browser, v, t)
                ok = len(info) == 2
            except Exception as e:  # noqa: BLE001 - report and continue (site down, bot block, reproducer drift)
                info, ok = [f"{type(e).__name__}: {str(e)[:240]}"], False
            bad += not ok
            print(f"{'OK ' if ok else 'BAD'} {t['kind']:<6} {t['id']:<36} " + " | ".join(info), flush=True)
        await browser.close()
    print(f"TOTAL {len(tasks) - bad}/{len(tasks)} bridge checks passed")
    return bad


if __name__ == "__main__":
    sys.exit(1 if asyncio.run(main(sys.argv[1:])) else 0)
