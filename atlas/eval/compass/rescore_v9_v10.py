"""Re-score the saved v9 and v10 rows with every page a script opened counted. No model calls.

python rescore_v9_v10.py <raw-rows-dir> > rescore.json     (the dir holds v9run/ and v10run/ with the raw rows)

The old runner kept the Playwright MCP code blocks in the page text, so the addresses a script opened can be read back by
replaying that code against a stand-in page that only writes addresses down. Each address is then fetched once, for its
status and its text. The keys, the answers, the statuses and the graders are used as they were. Browser Use rows did not
keep their code, so they are only checked for credit given to error pages.

Two numbers per arm: `strict` never counts an error page, for any arm; `pages_only` adds the missing pages and changes
nothing else.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import re
import subprocess
import sys
from functools import lru_cache
from pathlib import Path

HERE = Path(__file__).resolve().parent
BLOCK = re.compile(r"### Ran Playwright code\s*```js\n(.*?)```", re.S)
STUB = r"""
const code = require('fs').readFileSync(0, 'utf8');
const urls = [];
let depth = 0;
const any = () => new Proxy(function () {}, { get: (t, k) => k === 'then' ? undefined : k === Symbol.toPrimitive ? () => '' : k === Symbol.iterator ? function* () {} : any(), apply: () => any() });
const parse = JSON.parse; JSON.parse = (x) => { try { return parse(x); } catch { return any(); } };
const note = (u) => { if (typeof u === 'string' && urls.length < 400) urls.push(u); };
const request = new Proxy({}, { get: (t, k) => async (u) => { note(u); return any(); } });
const page = new Proxy({}, { get: (t, k) => {
  if (k === 'then') return undefined;
  if (k === 'goto') return async (u) => { note(u); return any(); };
  if (k === 'request') return request;
  if (k === 'context') return () => new Proxy({}, { get: (a, b) => b === 'request' ? request : b === 'newPage' ? async () => page : any() });
  return any();
} });
const fetch = async (u) => { note(u); return any(); };
(async () => {
  try {
    const body = code.trim().replace(/;$/, '');
    await (new Function('page', 'fetch', `return (async () => { ${body.startsWith('await') || body.includes('await page') && !body.startsWith('async') && !body.startsWith('(') ? body : `const f = (${body}); if (typeof f === 'function') await f(page);`} })()`))(page, fetch);
  } catch (e) {}
  console.log(JSON.stringify(urls));
})();
setTimeout(() => { console.log(JSON.stringify(urls)); process.exit(0); }, 4000).unref();
"""


def load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def scripted(text: str) -> list[str]:
    """Addresses the saved code blocks would open."""
    found: list[str] = []
    for block in BLOCK.findall(text):
        run = subprocess.run(["node", "-e", STUB], input=block, capture_output=True, text=True, encoding="utf-8", timeout=30)
        lines = run.stdout.strip().splitlines()
        found += json.loads(lines[0]) if lines else []
    return [u for u in dict.fromkeys(found) if u.startswith("http")]


@lru_cache(maxsize=None)
def fetch(url: str) -> tuple[int, str]:
    """Status and text of a page in a plain headless Chromium, as the arms saw it."""
    from playwright.sync_api import Error, sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            page = browser.new_page()
            response = page.goto(url, wait_until="load", timeout=30_000)
            return (response.status if response else 0), page.evaluate("document.body ? document.body.innerText : ''")
        except Error:
            return 0, ""
        finally:
            browser.close()


def main(raw: Path) -> dict:
    frozen = load("frozen_grader", HERE / "triager_grader.py")
    out: dict = {}
    for version, sites in (("v9", "compass_heldout_v9"), ("v10", "compass_heldout_v10")):
        folder = HERE.parent / sites
        suite = {t["id"]: t for t in json.loads((folder / f"{sites}.json").read_text(encoding="utf-8"))["tasks"]}
        grade = load(f"overlay_{version}", folder / "heldout_grader.py").make_grade_run(frozen.grade_run)
        out[version] = {}
        for arm, name in (("playwright_mcp", "pmcp"), ("browser_use", "bu"), ("compass", "pilot")):
            path = raw / f"{version}run" / f"{name}.jsonl"
            if not path.exists():
                continue
            rows = [r for r in map(json.loads, path.read_bytes().splitlines()) if "passed" in r]
            result = {"raw_sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "passes": {}, "changes": []}
            for row in rows:
                task, run = suite[row["task_id"]], row["run_output"]
                totals = result["passes"].setdefault(str(row.get("pass_index") or 0), {"before": 0, "pages_only": 0, "strict": 0, "wrong": 0})
                before, pages_only, strict = bool(row["passed"]), bool(row["passed"]), bool(row["passed"])
                assert bool(grade(task, run)["passed"]) == before, (version, arm, row["task_id"], "the saved grade does not reproduce")
                if arm != "compass" and run.get("receipts"):
                    receipt = run["receipts"][0]
                    opened = scripted(receipt.get("page_text_excerpt") or "") if arm == "playwright_mcp" else []
                    new = [u for u in opened if u not in receipt["visited_urls"]]
                    good = [u for u in new if 200 <= fetch(u)[0] < 400] if not before else []

                    def regrade(visited: list[str], extra: list[str]) -> bool:
                        text = receipt.get("page_text_excerpt", "") + "\n".join(fetch(u)[1] for u in extra)
                        changed = {**receipt, "visited_urls": visited, "final_url": visited[-1] if visited else "", "page_text_excerpt": text}
                        return bool(grade(task, {**run, "visited_urls": visited, "nav_log": visited, "receipts": [changed]})["passed"])

                    if not before:
                        pages_only = strict = regrade(receipt["visited_urls"] + good, good)
                    else:
                        # Only the pages the task requires can change a pass.
                        needed = [u for u in receipt["visited_urls"] if any(re.search(p, re.sub(r"^https?://", "", u)) for p in
                                  task.get("required_url_patterns") or task.get("live_evidence", {}).get("required_url_patterns") or [])]
                        errors = [u for u in needed if fetch(u)[0] in (404, 410)]
                        if errors:
                            strict = regrade([u for u in receipt["visited_urls"] if u not in errors], [])
                    if pages_only != before or strict != before:
                        result["changes"].append({"task": row["task_id"], "pass": row.get("pass_index") or 0, "before": before,
                                                  "pages_only": pages_only, "strict": strict, "pages_added": len(good)})
                totals["before"] += before
                totals["pages_only"] += pages_only
                totals["strict"] += strict
                totals["wrong"] += bool(row["false_accept"])
            out[version][arm] = result
    return out


if __name__ == "__main__":
    print(json.dumps(main(Path(sys.argv[1])), indent=2))
