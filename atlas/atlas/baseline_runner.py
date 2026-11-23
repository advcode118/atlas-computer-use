"""Subprocess wrapper for a generated baseline script. Run as:  python -I baseline_runner.py <script.py> <user_agent>

Launches headless Chromium, calls the script's run(page), and prints one result line:
__ATLAS_RESULT__{"answer": ..., "final_url": ..., "final_text": ..., "error": ...}
Standalone on purpose (python -I ignores cwd and PYTHONPATH), so it imports nothing from atlas.

final_text is the page the script left, read the way the CU benchmark's grader reads it (bench/script_first.py
_PAGE_EVIDENCE_JS + page_text_from_evidence): h1-h6 headings, then (main || body).innerText, capped at
PAGE_TEXT_GRADE_CAP = 200,000 chars since 23 Nov 2026 (was 8000), the same for every arm. Other runners (the map arm) can import PAGE_TEXT_JS / page_text() from here so both arms are graded on
the same text.
"""
import importlib.util
import json
import re
import sys
import time
import traceback
import urllib.parse

from playwright.sync_api import sync_playwright

# Same value as bench/measurement.py PAGE_TEXT_GRADE_CAP (graded and stored page text, every arm). rt.py and
# compiled.py carry the same literal; atlas/tests/test_dev3_bridge.py checks they all match.
PAGE_TEXT_GRADE_CAP = 200_000
# Same fields and caps as the CU harness's page read (headings: first 400, each whitespace-folded, <=160 chars).
PAGE_TEXT_JS = r"""() => {
  const root = document.querySelector("main") || document.body;
  const raw = root ? (root.innerText || root.textContent || "") : "";
  return {
    text: raw.slice(0, 200000),
    headings: Array.from(document.querySelectorAll("h1, h2, h3, h4, h5, h6")).slice(0, 400).map((node) => {
      return (node.innerText || node.textContent || "").replace(/\s+/g, " ").trim().slice(0, 160);
    }).filter(Boolean)
  };
}"""


def compose_page_text(data) -> str:
    """Headings, then the body, capped: the CU harness's page_text_from_evidence."""
    data = data if isinstance(data, dict) else {}
    lines = [" ".join(h.split()) for h in data.get("headings") or [] if isinstance(h, str) and h.strip()]
    body = data.get("text") if isinstance(data.get("text"), str) else ""
    if lines:
        text = "\n".join(lines)
        if body.strip():
            text = f"{text}\n{body}"
    else:
        text = body
    return text[:PAGE_TEXT_GRADE_CAP]


def page_text(page) -> str | None:
    """CU-style text of a sync Playwright page, or None when the page can't be read."""
    try:
        return compose_page_text(page.evaluate(PAGE_TEXT_JS))
    except Exception:
        return None


def main():
    script, ua = sys.argv[1], sys.argv[2]
    out = {"answer": None, "final_url": None, "final_text": None, "error": None}
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        page = browser.new_context(user_agent=ua, viewport={"width": 1280, "height": 900}).new_page()
        page.set_default_timeout(15000)
        try:
            spec = importlib.util.spec_from_file_location("generated_script", script)
            mod = importlib.util.module_from_spec(spec)
            # Forgiving about forgotten stdlib imports so the baseline isn't penalised for a trivial NameError.
            mod.__dict__.update(re=re, json=json, time=time, urllib=urllib)
            spec.loader.exec_module(mod)
            ans = mod.run(page)
            out["answer"] = None if ans is None else str(ans)
        except Exception as e:
            tb = traceback.format_exc().strip().splitlines()
            out["error"] = f"{type(e).__name__}: {str(e)[:600]}\n" + "\n".join(tb[-6:])[-1200:]
        try:
            out["final_url"] = page.url
        except Exception:
            pass
        out["final_text"] = page_text(page)
        browser.close()
    sys.stdout.flush()
    print("__ATLAS_RESULT__" + json.dumps(out), flush=True)


if __name__ == "__main__":
    main()
