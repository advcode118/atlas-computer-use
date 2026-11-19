"""Model-written Playwright scripts, grounded in the stored map, checked against what the script actually saw.

Why this exists (docs/CODEGEN_REVIEW.md): the plan DSL + deterministic codegen is fast and cheap but blind. It
cannot click tabs or widgets, read a value out of prose, pick between near-identical links it has never seen, or
read a page that only exists after a submit. Here a model writes the script body instead, using the map's verified
selectors, URLs and forms, and every run is checked before an answer is returned:

  write (1 call) -> static guard -> run -> grounding checks in code -> verifier (1 call) -> accept
                                                                  +-> repair with the observation (<= 2 more writes)

Accuracy levers, in order of how much they matter:
  1. The writer sees verified selectors, real URLs and form fields, so it rarely guesses.
  2. Code rejects answers that are not verbatim on the final page, wrong-host endings and crashed runs (no model).
  3. A separate verifier call sees the final URL, headings, links and page text, and must quote the answer span
     from the page; code checks the quote. It can say "continue: click X", which fixes "stopped one hop short".
  4. Repairs get that observation, so the second script is written with eyes open.
A verified script is saved; the same task on the same site can re-run it with no model call (reuse=True).
"""
from __future__ import annotations

import ast
import hashlib
import json
import re
import time
from pathlib import Path
from urllib.parse import urlparse

from . import llm, lookup, store
from .actions import catalog
from .codegen import classify
from .runtime import forms_summary, run_script, site_of
from .sites import registrable

ROOT = Path(__file__).resolve().parent.parent
RT = (Path(__file__).parent / "rt.py").read_text(encoding="utf-8")
OUT = ROOT / "generated"

WRITER = """You write ONE Python function `run(page)` that completes a browser task on ONE website with Playwright
(sync API). The site was mapped BEFOREHAND: page kinds, verified CSS selectors, real URLs, links and forms are
listed below. Use them; do not explore. Return JSON {"reasoning": "<=3 short lines", "code": "def run(page):\\n ..."}.

Available without import (already defined): goto(page, url); read_field(page, sel, attr="text");
read_list(page, item_sel, {"name": ("rel_sel", "text"|"href"|attr)}, limit); read_kv(page, table_sel, key=None);
follow(page, link_sel, match_text); search_form(page, input_sel, query); find_text(page, phrase) -> str of the
row/item/paragraph containing phrase; page_title(page); fill_form(page, {selector: value}, submit_sel);
re, json, time. Anything else via the Playwright `page` object (page.get_by_role, page.get_by_text, page.locator,
.click(), .fill(), page.wait_for_load_state("networkidle"), page.wait_for_selector, page.url).

Rules:
- Start with goto(page, START_URL) unless a known page URL takes you straight to the target (prefer that: fewer steps).
- END ON THE PAGE THAT SHOWS THE ANSWER (or the page the task asks to open). Never navigate away after reading.
- Return the answer as a str copied VERBATIM from that page. Follow the task's answer format; by default return just
  the value as written (e.g. "1.8m", "0xE2 0x98 0x83", "v3.2.1"), not a sentence. Never compose, reformat, convert or
  translate it. If the page states the value more than once, use the mention whose wording best matches the task.
  For "open page X" tasks return page_title(page).
- Prefer map selectors and known URLs. When a needed element is not in the map, locate it by visible text or role
  (page.get_by_role("link", name=..., exact=True), page.get_by_text(...)); after clicks that change content, wait
  (wait_for_load_state("networkidle") or wait_for_selector).
- Never sign in, never type a password or any credential, even one shown on the page: signing in is not your job.
  If the page needs a sign-in, raise RuntimeError("SIGN_IN_REQUIRED").
- Stay on the site. No other imports, no files, no network calls besides the page. Under 40 lines. Raise
  RuntimeError("why") if the page is not what you expected instead of returning a guess."""

VERIFIER = """You check whether a browser script finished a task. You see the task, the script's answer, and what
was on the final page (URL, headings, links, text). Be strict: a wrong "pass" is much worse than a "fail".
Return JSON {"verdict": "pass"|"fail", "answer_span": "...", "reason": "...", "next": "..."}.
- pass only if the final page is the page the task asks for AND it shows the requested value.
- answer_span: copy, character for character from the page text, exactly the requested value as written there,
  following the task's answer format (default: the bare value such as "1.8m", not a sentence; for "open page"
  tasks: the page's main heading). If the page states it more than once in different forms, pick the mention whose
  wording best matches the task. Empty if the value is not on the page.
- fail: say in `next` exactly what to do instead (e.g. "click the link 'Entire play' on this page", "open URL ...",
  "the value is on the page linked 'Older releases'"), using links you can see."""

OBS_JS = r"""() => {
  const root = document.querySelector("main, [role=main], #content, article") || document.body;
  const vis = (e) => { const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
  const all = [...document.querySelectorAll("a[href]")].filter(vis);  // links in the main area first, then the rest
  const ordered = [...all.filter((a) => root.contains(a)), ...all.filter((a) => !root.contains(a))];
  const links = ordered.map((a) => [(a.innerText || "").replace(/\s+/g, " ").trim().slice(0, 80), a.href]).filter(([t]) => t);
  const ctl = [...document.querySelectorAll("button, [role=tab], [role=button], summary")].filter(vis)
    .map((b) => (b.innerText || b.getAttribute("aria-label") || "").replace(/\s+/g, " ").trim().slice(0, 60)).filter(Boolean);
  return {links: links.slice(0, 80), controls: [...new Set(ctl)].slice(0, 30)};
}"""

ALLOWED_IMPORTS = {"re", "json", "time", "math"}
BANNED_NAMES = {"open", "exec", "eval", "compile", "__import__", "globals", "locals", "vars", "input", "breakpoint",
                "os", "sys", "subprocess", "socket", "shutil", "pathlib", "requests", "httpx", "urllib"}


class GuardError(Exception):
    pass


ENTER = {"fill", "type", "press_sequentially", "insert_text", "press"}  # calls that put a value into a field
CREDENTIAL = re.compile(r"(?i)pass(word|wd|code)?\b|type=.?password|credential|secret")


def guard(code: str, task_text: str = "") -> None:
    """Static checks on model code before it runs: one run(page), no file/process/network escape hatches."""
    try:
        tree = ast.parse(code)
    except SyntaxError as e:
        raise GuardError(f"syntax error line {e.lineno}: {e.msg}")
    funcs = [n for n in tree.body if isinstance(n, ast.FunctionDef)]
    if not any(f.name == "run" and len(f.args.args) == 1 for f in funcs):
        raise GuardError("must define exactly `def run(page):` at top level")
    for n in ast.walk(tree):
        # Entering credentials is banned; detecting a sign-in form (count(), is_visible()) and raising is fine.
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in ENTER:
            if n.func.attr in ("type", "insert_text") and isinstance(n.func.value, ast.Attribute) and n.func.value.attr == "keyboard":
                raise GuardError("scripts never type with the raw keyboard (credentials risk); use fill() on a known field")
            if any(isinstance(c, ast.Constant) and isinstance(c.value, str) and CREDENTIAL.search(c.value) for c in ast.walk(n)):
                # Allowed only when the value is a literal the USER wrote in the task (e.g. "register with password
                # Demo1234"); never one read from the page, invented, or held in a variable.
                vals = [k.value for k in n.keywords if k.arg in ("value", "text")] or n.args[-1:]
                v = vals[0] if vals else None
                if not (isinstance(v, ast.Constant) and isinstance(v.value, str) and v.value and v.value in task_text):
                    raise GuardError("scripts never enter passwords or credentials unless the task itself gives the "
                                     "value (raise SIGN_IN_REQUIRED instead)")
        if isinstance(n, (ast.Import, ast.ImportFrom)):
            mods = [a.name.split(".")[0] for a in n.names] if isinstance(n, ast.Import) else [(n.module or "").split(".")[0]]
            if any(mo not in ALLOWED_IMPORTS for mo in mods):
                raise GuardError(f"import not allowed: {mods}")
        if isinstance(n, ast.Name) and n.id in BANNED_NAMES:
            raise GuardError(f"name not allowed: {n.id}")
        if isinstance(n, ast.Attribute) and n.attr.startswith("__"):
            raise GuardError(f"dunder attribute not allowed: {n.attr}")
        if isinstance(n, ast.Attribute) and n.attr in ("new_page", "new_context", "set_input_files", "route", "expose_function"):
            raise GuardError(f"page method not allowed: {n.attr}")


def map_context(m: dict, task_text: str, start_url: str) -> str:
    """The map, with selectors, for a script writer (the DSL planner only sees names)."""
    L = [f"Site {m['site']} (base {m['base_url']}). START_URL = {start_url}", "Page kinds (URL regex; verified selectors with stability on unseen pages):"]
    hits, _ = lookup.search(m["site"], task_text, k=8)
    cat = {a["name"]: a for a in catalog(m)}
    hot = {cat[h["action"]].get("template") for h in hits if h["action"] in cat} | {(classify(m, start_url) or {}).get("id")}
    for t in m["templates"]:
        L.append(f"- {t['id']}: {t.get('purpose', '')[:110]} URL {t['patterns'][0]}")
        if t["id"] not in hot and len(m["templates"]) > 12:
            continue  # keep the prompt short on big sites: selectors only for page kinds the lookup ranked
        for f in t["fields"][:10]:
            L.append(f"    field {f['name']}: {f['selector']!r} attr={f.get('attr', 'text')} stab={f.get('stability')}")
        for l in t["lists"][:4]:
            fl = ", ".join(f"{f['name']}={f['rel']!r}/{f.get('attr', 'text')}" for f in l["fields"][:6])
            L.append(f"    list {l['name']}: items {l['item_selector']!r} -> {fl}")
        for k in t["kv"][:3]:
            L.append(f"    kv {k['name']}: {k['selector']!r} keys {k.get('example_keys', [])[:8]}")
        for c in m["connectors"]:
            if c["from"] == t["id"] and c.get("labelled"):
                L.append(f"    links {c['name']} -> {c['to']}: {c['link_sel']!r} e.g. {c.get('sample_texts', [])[:3]}")
    acts = [a for a in m.get("site_actions", []) if not a.get("blocked")]
    if acts:
        L.append("Site search/actions:")
        for a in acts:
            L.append(f"- {a['name']} ({a['kind']}): {a.get('description', '')[:90]} "
                     + (f"input {a.get('input_selector')!r} form {a.get('form_selector')!r} lands on {a.get('lands_on')}" if a["kind"] == "form"
                        else f"url {a.get('url_template') or a.get('url')}"))
    pages, _ = lookup.search_pages(m["site"], task_text, k=20)
    if pages:
        L.append("Known pages ranked for this task (visited = crawled; link = seen as a link, text in brackets):")
        L += [f"- {p['url']} [{'visited' if p['visited'] else 'link'}] {p['label'][:100]}" for p in pages]
    fs = forms_summary(m, start_url)
    if fs:
        L.append(fs)
        sel = []  # field selectors for forms on the start page / ranked pages (fill_form needs selectors)
        want = {start_url.rstrip("/")} | {p["url"].rstrip("/") for p in pages[:5]}
        for p in m.get("pages", []):
            if p["url"].rstrip("/") in want:
                for f in p.get("forms", []):
                    flds = "; ".join(f"{k!r}: {v['selector']!r}" for k, v in list(f["fields"].items())[:14])
                    sel.append(f"  {f['id']} @ {p['url']}: form {f.get('selector')!r}, submit {f.get('submit')!r}; fields {flds}")
        if sel:
            L.append("Form field selectors:")
            L += sel[:8]
    return "\n".join(L)


def observe_text(res: dict, limit: int = 6000) -> str:
    links = "\n".join(f"  [{t}] {h}" for t, h in (res.get("final_links") or [])[:60])
    ctl = ", ".join(res.get("final_controls") or [])
    return (f"Final URL: {res.get('final_url')}\nTitle: {res.get('final_title')}\nError: {res.get('error')}\n"
            f"Answer returned: {res.get('answer')!r}\nLinks on the page:\n{links}\nButtons/tabs: {ctl}\n"
            f"Page text (headings first):\n{(res.get('final_text') or '')[:limit]}")


def fold(s) -> str:
    return " ".join(str(s or "").split()).casefold()


def grounding(res: dict, site: str) -> str | None:
    """Code checks that need no model. Returns a failure reason or None."""
    if res.get("error"):
        return f"script error: {res['error']}"
    ans = res.get("answer")
    if ans in (None, "", "None", "[]") or not str(ans).strip():
        return "empty answer"
    host = urlparse(res.get("final_url") or "").netloc
    if not host or registrable(host) != registrable(urlparse("https://" + site).netloc or site):
        return f"ended off-site at {res.get('final_url')}"
    if fold(ans) not in fold(res.get("final_text")):
        return f"answer {str(ans)[:120]!r} is not verbatim on the final page"
    return None


def write_file(site: str, task_text: str, code: str, shot: int) -> Path:
    h = hashlib.sha1(f"{site}|{task_text}|{shot}|{code}".encode()).hexdigest()[:8]
    slug = re.sub(r"[^a-z0-9]+", "_", task_text.lower())[:40].strip("_")
    d = OUT / site / "model"
    d.mkdir(parents=True, exist_ok=True)
    hdr = "# Atlas model-written script (shot %d). Task: %s\n" % (shot, " ".join(task_text[:200].split()))
    src = hdr + RT + "\n\n" + code.strip() + "\n\n\n" + f"_OBS_JS = {OBS_JS!r}\n" + OBS_MAIN + "\n"
    p = d / f"{slug}_{h}.py"
    p.write_text(src, encoding="utf-8")
    return p


# The model scripts also report what was on the final page (links, buttons) so a repair is written with eyes open.
OBS_MAIN = '''
def _run_obs(page):
    try:
        return run(page)
    finally:
        try:
            o = page.evaluate(_OBS_JS)
            print("ATLAS_OBS " + json.dumps(o))
        except Exception:
            pass


if __name__ == "__main__":
    main(_run_obs)
'''


def execute(path: Path, timeout: int = 90, key: str | None = None) -> dict:
    return run_script(str(path), timeout=timeout, key=key)


def solve_script(task: dict, model: str, max_writes: int = 3, verify_model: str | None = None, reuse: bool = False) -> dict:
    t0 = time.perf_counter()
    site = site_of(task)
    m = store.get(site)
    start = task.get("start_url") or (m and m["base_url"])
    out = {"arm": "script", "model": model, "answer": None, "shots": 0, "llm_calls": 0, "usd": 0.0, "llm_s": 0.0,
           "ok_run": False, "verified": False, "scripts": [], "errors": [], "map_version": m and m.get("version")}
    if not m:
        out["errors"].append(f"no active map for {site}")
        out["latency_s"] = round(time.perf_counter() - t0, 2)
        return out

    def spend(r):
        out["llm_calls"] += 1
        out["usd"] += r["usd"]
        out["llm_s"] += r["latency_s"]

    if reuse:
        hit = store.verified_script(site, task["task"])
        if hit and Path(hit).exists():
            res = execute(Path(hit), key=site)
            if grounding(res, site) is None:
                out.update(answer=res["answer"], ok_run=True, verified=True, reused=hit, last_run=res, shots=1)
                out["scripts"].append(hit)
                out["latency_s"] = round(time.perf_counter() - t0, 2)
                return out
            out["errors"].append(f"cached script failed: {grounding(res, site)}")

    ctx = map_context(m, task["task"], start) + f"\n\nTask: {task['task']}" + \
        (f"\nAnswer format: {task['answer_format']}" if task.get("answer_format") else "")
    feedback = ""
    for shot in range(1, max_writes + 1):
        r = llm.call(model, WRITER, ctx + feedback, max_out=3000, tag=f"script:{task.get('id', '')}")
        spend(r)
        code = (r["json"] or {}).get("code") or ""
        try:
            guard(code, task["task"])
        except GuardError as e:
            out["errors"].append(f"guard: {e}")
            feedback = f"\n\nYour previous code was rejected before running: {e}. Return corrected code."
            continue
        path = write_file(site, task["task"], code, shot)
        out["scripts"].append(str(path))
        out["shots"] += 1
        res = execute(path, key=site)
        out["last_run"] = res
        why = grounding(res, site)
        if "SIGN_IN_REQUIRED" in str(res.get("error") or ""):
            out["errors"].append(f"shot {shot}: needs a signed-in state; map and run with auth_state (no repair)")
            out["needs_sign_in"] = True
            break
        if why is None:
            vin = (f"Task: {task['task']}\n" + (f"Answer format: {task['answer_format']}\n" if task.get("answer_format") else "")
                   + observe_text(res))
            vj = {}
            for _ in range(2):  # an unreadable verdict is asked again, never counted as a "fail"
                v = llm.call(verify_model or model, VERIFIER, vin, max_out=800, tag=f"verify:{task.get('id', '')}")
                spend(v)
                vj = v["json"] if isinstance(v["json"], dict) and v["json"].get("verdict") in ("pass", "fail") else {}
                if vj:
                    break
                out["errors"].append(f"shot {shot}: unreadable verdict: {(v.get('text') or '')[:200]!r}")
            out.setdefault("verdicts", []).append(vj)
            span = (vj.get("answer_span") or "").strip()
            if vj.get("verdict") == "pass":
                # The verifier's quote is the answer when it is verbatim on the page (tighter than what the script
                # returned); otherwise keep the script's grounded answer.
                if span and fold(span) in fold(res.get("final_text")):
                    res["answer"] = span
                out.update(answer=res["answer"], ok_run=True, verified=True)
                store.save_verified_script(site, task["task"], str(path))
                break
            why = f"verifier: {vj.get('reason', 'fail')}. Next: {vj.get('next', '')}"
        out["errors"].append(f"shot {shot}: {why}")
        feedback = (f"\n\nYour previous code:\n{code}\nIt did not finish the task: {why}\n"
                    f"What the script saw at the end:\n{observe_text(res, 4000)}\nWrite corrected code.")
    if not out["verified"] and out.get("last_run"):
        # Abstain: an unverified answer is never returned (the caller falls back), and graders see no answer.
        out["last_run"] = {**out["last_run"], "unverified_answer": out["last_run"].get("answer"), "answer": None,
                           "error": "UNVERIFIED: " + (out["errors"][-1] if out["errors"] else "")}
    out["usd"] = round(out["usd"], 6)
    out["latency_s"] = round(time.perf_counter() - t0, 2)
    return out
