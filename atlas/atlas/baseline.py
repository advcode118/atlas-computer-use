"""Status-quo arm: an LLM writes a Playwright script one-shot from the task + a compact digest of the start page,
with up to two repair shots that see the error, the previous script and a digest of where it ended."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

from . import llm
from .auth import ctx_kwargs
from .runtime import child_env, kill_process_tree
from .crawl import UA, Recorder, visit

ROOT = Path(__file__).resolve().parents[1]
GEN = ROOT / "generated" / "baseline"
RUNNER = Path(__file__).parent / "baseline_runner.py"
RUN_TIMEOUT_S = 90
MAX_DIGEST_CHARS = 20000  # ~6k tokens

SYSTEM = """You write Python scripts that use the Playwright SYNC API to answer a question about a website.
Reply with one JSON object: {"code": "<python source>"}.
The code must define `def run(page) -> str` where `page` is an already-open Playwright sync Page (Chromium).
Rules:
- The first browser action in run() is page.goto(START_URL) with the start URL given.
- Put all imports at the top of the code. Use only the Playwright page API and the Python standard library (re, json, urllib.parse, ...). Do not launch a browser, do not use requests/httpx.
- Return ONLY the answer as a short string (a title, a price, a number, a date, a name) - no explanation, no print().
- Follow links / pagination / search as needed. Never submit forms that create, buy or change anything.
- The whole run must finish within 60 seconds; default element timeouts are 15 s.
- Prefer robust selectors seen in the page digest; check for None before using a query result."""


def _cut(s, n):
    s = s or ""
    return s if len(s) <= n else s[:n] + "…"


def compact_digest(d: dict, max_chars: int = MAX_DIGEST_CHARS, all_forms: bool = False) -> str:
    """Trim a crawl digest to what a script writer needs. GET forms only, unless all_forms (form-filling tasks)."""
    def build(k):  # k shrinks the lists when the result is too long
        return {
            "url": d.get("url"), "title": d.get("title"),
            "headings": [f"{h['tag']} {h['sel']} :: {h['text']}" for h in d.get("headings", [])[:int(14 * k) or 3]],
            "item_groups": [{
                "item_sel": g["item_sel"], "count": g["count"], "sample": _cut(g.get("sample_text"), 100),
                "fields": [{x: f[x] for x in ("rel", "text", "href", "title") if f.get(x)} for f in g.get("fields", [])[:6]],
            } for g in d.get("item_groups", [])[:int(8 * k) or 2]],
            "kv_tables": [{"sel": t["sel"], "n_rows": t["n_rows"], "rows": t["rows"][:int(12 * k) or 4]}
                          for t in d.get("kv_tables", [])[:3]],
            "text_leaves": [f"{x['sel']} :: {x['text']}" for x in d.get("text_leaves", [])[:int(25 * k) or 5]],
            "forms": [{"sel": f["sel"], "action": f["action"], "submit": f.get("submit"),
                       "inputs": [{x: i[x] for x in ("sel", "name", "type", "placeholder") if i.get(x)} for i in f["inputs"][:4]]}
                      for f in d.get("forms", []) if all_forms or f.get("method") == "get"][:3],
            "link_groups": [{"sel": g["sel"], "n": len(g["hrefs"]),
                             "samples": [[_cut(t, 40), _cut(h, 90)] for t, h in list(zip(g["texts"], g["hrefs"]))[:int(4 * k) or 2]]}
                            for g in d.get("link_groups", [])[:int(16 * k) or 4]],
        }
    for k in (1.0, 0.7, 0.5, 0.3, 0.15):
        s = json.dumps(build(k), ensure_ascii=False, separators=(",", ":"))
        if len(s) <= max_chars:
            return s
    return s[:max_chars]


class _Browser:
    """One headless browser per baseline run, only for digests (the script itself runs in a subprocess)."""

    def __init__(self, all_forms: bool = False):
        self.all_forms = all_forms

    def __enter__(self):
        self.pw = sync_playwright().start()
        self.browser = self.pw.chromium.launch(headless=True)
        return self

    def digest(self, url: str) -> str:
        ctx = self.browser.new_context(user_agent=UA, viewport={"width": 1280, "height": 900}, **ctx_kwargs())
        try:
            page = ctx.new_page()
            return compact_digest(visit(page, Recorder(page), url), all_forms=self.all_forms)
        except Exception as e:
            return json.dumps({"url": url, "digest_error": str(e)[:300]})
        finally:
            ctx.close()

    def __exit__(self, *a):
        self.browser.close()
        self.pw.stop()


def extract_code(resp: dict) -> str | None:
    j = resp.get("json")
    if isinstance(j, dict) and isinstance(j.get("code"), str) and "def run" in j["code"]:
        return j["code"]
    m = re.search(r"```(?:python)?\s*\n(.*?)```", resp.get("text", ""), re.S)
    if m and "def run" in m.group(1):
        return m.group(1)
    return None


def execute(script: Path) -> dict:
    """Run a generated script in a fresh, isolated interpreter with a hard timeout (kills the process tree)."""
    flags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    p = subprocess.Popen([sys.executable, "-I", str(RUNNER), str(script), UA], stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", creationflags=flags,
                         start_new_session=os.name != "nt", env=child_env())
    try:
        out, err = p.communicate(timeout=RUN_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        kill_process_tree(p)
        p.communicate()
        return {"answer": None, "final_url": None, "final_text": None, "error": f"timeout after {RUN_TIMEOUT_S}s"}
    for line in reversed(out.splitlines()):
        if line.startswith("__ATLAS_RESULT__"):
            return json.loads(line[len("__ATLAS_RESULT__"):])
    return {"answer": None, "final_url": None, "final_text": None, "error": f"runner crashed (exit {p.returncode}): {err.strip()[-800:]}"}


def safe_file_component(value) -> str:
    """A task id safe to use in one filename: no separators, shell noise, or parent traversal."""
    s = re.sub(r"[^A-Za-z0-9._-]+", "_", str(value or "task")).strip("_") or "task"
    if ".." in s:
        raise ValueError(f"task id is not safe in a filename: {value!r}")
    return s[:120]


def _prompt(task: dict, digest: str) -> str:
    return (f"Task: {task['task']}\nSTART_URL: {task['start_url']}\n\n"
            f"Compact digest of the start page (selectors were computed in the browser):\n{digest}\n\n"
            'Return JSON {"code": "..."} with the full script.')


def _repair_prompt(task: dict, start_digest: str, code: str, res: dict, end_digest: str | None) -> str:
    problem = res.get("error") or f"run() returned an empty answer ({res.get('answer')!r})"
    s = (f"Task: {task['task']}\nSTART_URL: {task['start_url']}\n\n"
         f"Your previous script:\n```python\n{code}\n```\n\nIt failed: {_cut(problem, 1500)}\n"
         f"The page was at: {res.get('final_url')}\n\n")
    if end_digest:
        s += f"Compact digest of that page:\n{end_digest}\n\n"
    s += f"Compact digest of the start page:\n{start_digest}\n\n" if end_digest is None else ""
    return s + 'Fix the script. Return JSON {"code": "..."} with the full script.'


def run_baseline(task: dict, model: str, max_shots: int = 3, system: str = SYSTEM, all_forms: bool = False) -> dict:
    """final_url / final_text / run_error describe the page the LAST executed script left (for page-state graders
    such as the CU dev3 one). `system` and `all_forms` let a task set change the rules (e.g. dev3 allows demo-form
    submits); the defaults are the books/wiki behaviour."""
    t0 = time.perf_counter()
    out = {"arm": "baseline", "model": model, "answer": None, "shots": 0, "llm_calls": 0, "usd": 0.0,
           "latency_s": None, "llm_s": 0.0, "ok_run": False, "scripts": [], "errors": [],
           "final_url": None, "final_text": None, "run_error": None}
    GEN.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    with _Browser(all_forms) as br:
        start_digest = br.digest(task["start_url"])
        prompt = _prompt(task, start_digest)
        for shot in range(1, max_shots + 1):
            out["shots"] = shot
            try:
                resp = llm.call(model, system, prompt, max_out=8000, effort="medium", json_mode=True,
                                tag=f"baseline:{task.get('id')}:s{shot}")
            except llm.BudgetExceeded:
                raise
            except Exception as e:
                out["errors"].append(f"shot {shot} llm: {str(e)[:300]}")
                break
            out["llm_calls"] += 1
            out["usd"] += resp["usd"]
            out["llm_s"] += resp["latency_s"]
            code = extract_code(resp)
            if not code:
                res = {"answer": None, "final_url": None,
                       "error": f"no code in model output (status {resp.get('status')}): {_cut(resp.get('text'), 300)}"}
                out["errors"].append(f"shot {shot}: {res['error']}")
                prompt = _prompt(task, start_digest) + "\n\nYour previous reply had no usable code. Reply with JSON {\"code\": \"...\"}."
                continue
            task_id = safe_file_component(task.get("id", "task"))
            model_id = safe_file_component(model)
            path = GEN / f"{task_id}_{model_id}_{stamp}_s{shot}.py"
            path.write_text(f"# task: {task['task']}\n# start_url: {task['start_url']}\n{code}\n", encoding="utf-8")
            out["scripts"].append(str(path))
            res = execute(path)
            out["final_url"], out["final_text"], out["run_error"] = res.get("final_url"), res.get("final_text"), res.get("error")
            ans = (res.get("answer") or "").strip()
            if ans and not res.get("error"):
                out["answer"], out["ok_run"] = ans, True
                break
            out["errors"].append(f"shot {shot}: {_cut(res.get('error') or 'empty answer', 600)}")
            end = res.get("final_url")
            end_digest = br.digest(end) if end and end.startswith("http") and end != task["start_url"] else None
            prompt = _repair_prompt(task, start_digest, code, res, end_digest)
    out["usd"] = round(out["usd"], 6)
    out["llm_s"] = round(out["llm_s"], 2)
    out["latency_s"] = round(time.perf_counter() - t0, 2)
    return out


if __name__ == "__main__":  # python -m atlas.baseline <task_id> [model]
    import importlib.util
    spec = importlib.util.spec_from_file_location("truth", ROOT / "eval" / "truth.py")
    truth = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(truth)
    t = next(x for x in truth.load_tasks() if x["id"] == sys.argv[1])
    print(json.dumps(run_baseline(t, sys.argv[2] if len(sys.argv) > 2 else "gpt-6-luna"), indent=1))
