"""Subprocess wrapper for a generated baseline script. Run as:  python -I baseline_runner.py <script.py> <user_agent>

Launches headless Chromium, calls the script's run(page), and prints one result line:
__ATLAS_RESULT__{"answer": ..., "final_url": ..., "error": ...}
Standalone on purpose (python -I ignores cwd and PYTHONPATH), so it imports nothing from atlas.
"""
import importlib.util
import json
import re
import sys
import time
import traceback
import urllib.parse

from playwright.sync_api import sync_playwright


def main():
    script, ua = sys.argv[1], sys.argv[2]
    out = {"answer": None, "final_url": None, "error": None}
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
        browser.close()
    sys.stdout.flush()
    print("__ATLAS_RESULT__" + json.dumps(out), flush=True)


if __name__ == "__main__":
    main()
