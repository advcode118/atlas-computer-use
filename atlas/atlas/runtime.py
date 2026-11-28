"""Answer a task from a stored map: lookup → ONE planner call → validate → codegen → run.
A second planner call happens only if the plan doesn't fit the map or the script fails."""
from __future__ import annotations

import atexit
import contextlib
import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
from pathlib import Path
from urllib.parse import urlparse

from . import auth, llm, lookup, store
from .actions import catalog
from .codegen import PlanError, generate

PLANNER = """You plan browser tasks on ONE website using its stored map. You never write code or CSS.
The map was built BEFOREHAND: the site was crawled, its page kinds, links, forms and search were recorded and
verified in advance. Trust it; do not plan exploration. Pick known pages, connectors and actions directly.
Return JSON {"steps": [...], "answer": {...}} where steps use ONLY these ops:
 {"do":"open","template":T,"params":{slot: value}}      open a page kind (only kinds marked OPENABLE; give url params if listed)
 {"do":"follow","connector":"C7","match":"link text"}  follow a connector FROM the current page kind (it pages through results by itself);
                                                         next_page connectors need no match
 {"do":"read","template":T,"fields":["price"]}          read fields on the current page
 {"do":"list","template":T,"list":"books","limit":50,"all_pages":false}  read a list on the current page
 {"do":"kv","template":T,"kv":"infobox","key":"Born"}  read one labelled row of a key-value table
 {"do":"api","action":"name","params":{...}}            call a site JSON action (no browser; fastest)
 {"do":"search","action":"name","params":{"query":"..."}}  use the site's search box
 {"do":"open_url","url":"..."}                         open a page from 'Known pages' (copy the URL exactly; fastest way to reach a deep page)
 {"do":"find_text","contains":"phrase"}                return the table row / list item / paragraph on the current page containing the phrase
 {"do":"page_title"}                                    return the current page's main heading (h1) or title
 {"do":"fill_form","form":"F1","values":{"field key": "value"},"submit":true}   fill a form on the current page (keys exactly as listed)
"answer": {"from": step_index, "op": "get|first|find|count|count_where|sum|min_by|max_by|join", "field": "name", "by": "numeric field for min/max",
           "match_field": "for find: item field to match", "equals": "for find: value to match"}
 get = a field of a read record (or the kv value); list results need first/find/count/count_where/sum/min_by/max_by/join.
 sum adds a numeric field over all items; count_where counts items whose match_field equals `equals`.
Rules: each read/list/kv must run on the page kind the previous open/follow landed on. Prefer api actions and
direct opens over clicking through. Use exact names from the map. Use the fewest steps.
To reach a specific page, prefer open_url with a matching known page. If the value is not a mapped field, use
find_text with the key phrase from the task. For tasks that end on a page ("open the page about X"), finish with
page_title as the answer. Search actions land on the site's results page; read its list next."""


def site_summary(m: dict, hits: list[dict]) -> str:
    cat = {a["name"]: a for a in catalog(m)}
    L = [f"Site {m['site']} (base {m['base_url']})", "Page kinds:"]
    for t in m["templates"]:
        openable = [a for a in cat.values() if a["kind"] == "open" and a["template"] == t["id"]]
        op = ""
        if openable:
            ps = openable[0]["params"]
            op = " OPENABLE" + (f" with params {[p['name'] + ': ' + p['description'] for p in ps]}" if ps else "")
        L.append(f"- {t['id']}{op}: {t.get('purpose', '')} URL {t['patterns'][0]}")
        if t["fields"]:
            L.append("    fields: " + ", ".join(f"{f['name']}{'?' if f.get('optional') else ''}" for f in t["fields"]))
        for line in t["lists"]:
            L.append(f"    list {line['name']}: items have " + ", ".join(f["name"] + (" (TRUNCATED, avoid)" if f.get("truncated") else "") for f in line["fields"]))
        for k in t["kv"]:
            L.append(f"    kv {k['name']}: keys like {k.get('example_keys', [])[:10]}")
        for c in m["connectors"]:
            if c["from"] == t["id"] and c.get("labelled"):
                L.append(f"    connector {c['id']} {c['name']} ({c.get('role')}) → {c['to']}, match by {c.get('match_by')}, e.g. {c.get('sample_texts', [])[:3]}")
    if m.get("site_actions"):
        L.append("Site actions:")
        for a in m["site_actions"]:
            if a.get("blocked"):
                continue  # e.g. the site's bot policy refuses unidentified non-browser clients
            L.append(f"- {a['name']} ({a['kind']}): {a.get('description', '')} params {[p.get('name') for p in a.get('params', [])]}"
                     + (f" returns items with {list(a.get('fields', {}))}" if a["kind"] == "http_json" else ""))
    if hits:
        L.append("Most relevant (lookup): " + ", ".join(h["action"] for h in hits[:6]))
    return "\n".join(L)


def forms_summary(m: dict, start_url: str) -> str:
    """Forms on the start page first, then forms on other known pages (multi-page flows: search → choose → buy)."""
    pages = sorted(m.get("pages", []), key=lambda p: p["url"].rstrip("/") != (start_url or "").rstrip("/"))
    L, seen = [], set()
    for p in pages:
        for f in p.get("forms", []):
            if f["id"] in seen or len(L) >= 14:
                continue
            seen.add(f["id"])
            fl = ", ".join(f"{k!r} ({v['type']}{': ' + str(v['options'][:6]) if v.get('options') else ''})" for k, v in list(f["fields"].items())[:14])
            here = " (START PAGE)" if p["url"].rstrip("/") == (start_url or "").rstrip("/") else ""
            L.append(f"Form {f['id']} on {p['url']}{here} (submit {f.get('submit_text')!r}): fields {fl}")
    head = "Forms (form ids are site-wide; fill a form while on its page; after a submit you are on the next page):"
    return chr(10).join([head] + L) if L else ""


def pages_summary(site: str, task_text: str) -> str:
    hits, _ = lookup.search_pages(site, task_text, k=14)
    if not hits:
        return ""
    return "Known pages (from the map's index; visited = crawled, else seen as a link):\n" + "\n".join(
        f"- {h['url']}  [{'visited' if h['visited'] else 'link'}] {h['label'][:90]}" for h in hits)


def run_script(path: str, timeout=90, key: str | None = None, params: dict | None = None,
               confirm_action=None) -> dict:
    """key = map key ("<site>" or "<site>#<state>"): a signed-in state's cookies are handed to the script via a
    temporary file named in ATLAS_STORAGE_STATE (never written into the script). params = slot values for a
    parameterised script, passed as JSON in ATLAS_PARAMS. Safe to call from several threads (atlas/batch.py):
    the state file goes in the script's own env, not os.environ."""
    with auth.state_file(key) if key else contextlib.nullcontext(os.environ.get("ATLAS_STORAGE_STATE")) as ss:
        return _run_script(path, timeout, params, ss, confirm_action=confirm_action)


WORKER_ENV = ("ATLAS_STORAGE_STATE", "ATLAS_SIMULATE", "ATLAS_BLOCK_MEDIA", "ATLAS_CONTACT",
              "ATLAS_DOWNLOAD_EGRESS_NETS", "ATLAS_ACTION_TIMEOUT_MS")


def _approval_transcript_entry(request: dict) -> tuple:
    """The exact approved capability the parent sent: nonce + operation binding, never merely a yes/no.

    The last item records whether the approved request itself was submit-eligible. It is not proof that a submit
    happened; it only prevents a fill-only approval from being relabelled as a submitted login by child stdout."""
    return (str(request.get("nonce") or ""), str(request.get("action_kind") or ""),
            str(request.get("action_sha") or ""), str(request.get("url") or ""),
            bool(request.get("submitted")))


def _reconcile_approved_actions(res: dict, transcript: list[tuple]) -> dict:
    """Only actions whose exact nonce/kind/hash/url the parent itself approved may leave the harness.

    This is what makes script stdout on the cold path non-authoritative: a forged approved_actions entry without a
    matching parent-side confirmation is removed. Each parent approval is consumed at most once, so a duplicated
    child nonce cannot duplicate the action. submitted=True survives only when the child runtime observed a submit
    AND the parent's approved request for that same nonce was submit-eligible. The nonce is stripped before returning."""
    by_nonce: dict[str, list[tuple]] = {}
    for entry in transcript or []:
        if not isinstance(entry, tuple) or len(entry) < 4:
            continue
        normalized = (str(entry[0]), str(entry[1]), str(entry[2]), str(entry[3]),
                      bool(entry[4]) if len(entry) > 4 else False)
        by_nonce.setdefault(normalized[0], []).append(normalized)
    approved = []
    for action in res.get("approved_actions") or []:
        if not isinstance(action, dict):
            continue
        key = _approval_transcript_entry(action)
        entries = by_nonce.get(key[0]) or []
        pos = next((i for i, entry in enumerate(entries) if entry[:4] == key[:4]), None)
        if pos is None:
            continue
        parent_entry = entries.pop(pos)
        clean = dict(action)
        clean.pop("nonce", None)
        clean["submitted"] = bool(action.get("submitted")) and parent_entry[4]
        approved.append(clean)
    if approved:
        res["approved_actions"] = approved
    else:
        res.pop("approved_actions", None)
    return res


def _drain_lines(stream, q: queue.Queue) -> None:
    """Read lines into q and always signal EOF, even if decoding or the pipe raises."""
    try:
        for line in stream:
            q.put(line)
    except Exception:  # noqa: BLE001
        pass
    finally:
        q.put(None)


class _Worker:
    """Client for atlas/worker.py (a warm Chromium in its own process). Killed and respawned on timeout/crash."""

    def __init__(self, script: str | None = None):
        self.script = script or str(Path(__file__).with_name("worker.py"))
        self.p = None
        self.q = None
        self.lock = threading.Lock()

    def _start(self):
        self.p = subprocess.Popen([sys.executable, "-X", "utf8", "-I", self.script],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                  text=True, encoding="utf-8", errors="replace",
                                  env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        self.q = queue.Queue()
        threading.Thread(target=_drain_lines, args=(self.p.stdout, self.q), daemon=True).start()
        ready = self.q.get(timeout=60)
        if not ready or not json.loads(ready).get("ready"):
            raise RuntimeError("worker did not start")

    def kill(self):
        if self.p:
            with contextlib.suppress(Exception):
                self.p.kill()
        self.p = None

    def run(self, path: str, env: dict, timeout: float, confirm_action=None) -> dict | None:
        """Result dict, or None when the script must use the cold path (saved before the worker existed)."""
        with self.lock:
            if not self.p or self.p.poll() is not None:
                self._start()
            self.p.stdin.write(json.dumps({"path": path, "env": env}) + "\n")
            self.p.stdin.flush()
            deadline = time.monotonic() + timeout
            transcript = []
            while True:
                try:
                    line = self.q.get(timeout=max(0.001, deadline - time.monotonic()))
                except queue.Empty:
                    self.kill()
                    return {"answer": None, "error": f"TIMEOUT after {timeout}s"}
                if line is None:
                    self.kill()
                    return {"answer": None, "error": "worker crashed"}
                reply = json.loads(line)
                if "confirm_request" not in reply:
                    break
                pause = time.monotonic()
                approval = None
                if confirm_action is not None:
                    try:
                        approval = confirm_action(reply["confirm_request"])
                    except Exception:  # noqa: BLE001 - confirmer failure is a refusal
                        approval = None
                if isinstance(approval, dict) and approval.get("approved") is True:
                    transcript.append(_approval_transcript_entry(reply["confirm_request"]))
                try:
                    self.p.stdin.write(json.dumps({"confirm_reply": approval}) + "\n")
                    self.p.stdin.flush()
                except (BrokenPipeError, OSError):
                    self.kill()
                    return {"answer": None, "error": "worker crashed during confirmation"}
                deadline += time.monotonic() - pause  # a person's decision time is not script execution time
            if reply.get("cold"):
                return None
            res = reply["result"] if reply.get("ok") else {"answer": None, "error": reply.get("error")}
            return _reconcile_approved_actions(res, transcript)


class _Pool:
    """ATLAS_WORKERS=N warm workers (default 1: one Chromium, as before). A run takes a free worker (started on
    first need, up to N) and hands it back; each worker is still killed and respawned on its own timeout/crash.
    Separate processes, not one browser with N contexts: worker.py sets the script's env vars process-wide while
    it runs (ATLAS_PARAMS, cookies), and a timeout kills the whole process, which must not take other tasks down."""

    def __init__(self, factory=_Worker):
        self.factory = factory
        self.workers: list = []
        self.free: queue.Queue = queue.Queue()
        self.lock = threading.Lock()

    def take(self):
        with self.lock:
            if self.free.empty() and len(self.workers) < max(1, int(os.environ.get("ATLAS_WORKERS") or 1)):
                self.workers.append(self.factory())
                return self.workers[-1]
        return self.free.get()

    def run(self, path: str, env: dict, timeout: float, confirm_action=None) -> dict | None:
        w = self.take()
        try:
            return w.run(path, env, timeout, confirm_action=confirm_action)
        finally:
            self.free.put(w)

    def kill(self):
        for w in self.workers:
            w.kill()


WORKER = _Pool()
atexit.register(WORKER.kill)


def _cold_result(stdout: str, stderr: str) -> dict:
    # the LAST result line: rt prints it after the script has finished
    result_line = next((x for x in reversed(stdout.splitlines()) if x.startswith("ATLAS_RESULT ")), None)
    res = json.loads(result_line[len("ATLAS_RESULT "):]) if result_line else {"answer": None, "error": (stderr or "no result")[-400:]}
    obs = next((x for x in stdout.splitlines() if x.startswith("ATLAS_OBS ")), None)
    if obs:  # model-written scripts also report the final page's links and buttons
        o = json.loads(obs[len("ATLAS_OBS "):])
        res["final_links"], res["final_controls"] = o.get("links"), o.get("controls")
    return res


def _run_cold_interactive(path: str, timeout: float, env: dict, confirm_action) -> dict:
    """Cold subprocess with the stdin/stdout confirmation bridge; human decision time pauses the timeout."""
    env = {**env, "ATLAS_CONFIRM_STDIO": "1"}
    p = subprocess.Popen([sys.executable, "-X", "utf8", "-I", path], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", env=env)
    out_q: queue.Queue = queue.Queue()
    err_parts: list[str] = []
    threading.Thread(target=_drain_lines, args=(p.stdout, out_q), daemon=True).start()
    threading.Thread(target=lambda: err_parts.extend(p.stderr.readlines()), daemon=True).start()
    lines: list[str] = []
    transcript = []
    deadline = time.monotonic() + timeout
    timed_out = False
    while True:
        try:
            line = out_q.get(timeout=max(0.001, deadline - time.monotonic()))
        except queue.Empty:
            timed_out = True
            break
        if line is None:
            break
        if not line.startswith("ATLAS_CONFIRM_REQUEST "):
            lines.append(line)
            continue
        pause = time.monotonic()
        approval = None
        try:
            request = json.loads(line[len("ATLAS_CONFIRM_REQUEST "):])
            approval = confirm_action(request)
        except Exception:  # noqa: BLE001 - confirmer failure is a refusal
            request, approval = {}, None
        if isinstance(approval, dict) and approval.get("approved") is True:
            transcript.append(_approval_transcript_entry(request))
        try:
            p.stdin.write(json.dumps({"confirm_reply": approval}) + "\n")
            p.stdin.flush()
        except (BrokenPipeError, OSError):
            break
        deadline += time.monotonic() - pause
    if timed_out:
        p.kill()
    try:
        p.wait(timeout=2)
    except subprocess.TimeoutExpired:
        p.kill()
        p.wait()
    if timed_out:
        return {"answer": None, "error": f"TIMEOUT after {timeout}s"}
    return _reconcile_approved_actions(_cold_result("".join(lines), "".join(err_parts)), transcript)


LEGACY_MAIN_ENTRYPOINT_RX = re.compile(
    r"\n[ \t]*if\s+__name__\s*==\s*(['\"])__main__\1\s*:\s*\n[ \t]+main\s*\([^\n]*\)\s*\Z")


def _strip_legacy_entrypoint(body: str) -> str:
    """Remove the trailing main(run) entrypoint from pre-confirmation scripts before adding the modern wrapper."""
    return LEGACY_MAIN_ENTRYPOINT_RX.sub("", body).strip()


def _current_rt_sha() -> str:
    rt_src = (Path(__file__).parent / "rt.py").read_text(encoding="utf-8")
    return __import__("hashlib").sha256(rt_src.encode("utf-8")).hexdigest()[:16]


def _confirmation_runtime_path(path: str) -> str:
    """Rewrap any cached script whose embedded runtime is not exactly the current rt.py digest."""
    p = Path(path)
    try:
        src = p.read_text(encoding="utf-8")
    except OSError:
        return str(p)
    rt_src = (Path(__file__).parent / "rt.py").read_text(encoding="utf-8")
    rt_sha = __import__("hashlib").sha256(rt_src.encode("utf-8")).hexdigest()[:16]
    marker = f"# ATLAS_RT_SHA: {rt_sha}"
    if src.startswith(marker + "\n"):
        return str(p)
    if "# --- end helpers ---" not in src:
        return str(p)
    body = _strip_legacy_entrypoint(src.split("# --- end helpers ---")[-1].split("_OBS_JS =")[0].strip())
    if "def run" not in body:
        return str(p)
    digest = __import__("hashlib").sha256(src.encode("utf-8")).hexdigest()[:12]
    upgraded = p.with_name(f"{p.stem}.confirmed-{digest}.py")
    wrapper = ("\n\n\nPARAMS = json.loads(__import__(\"os\").environ.get(\"ATLAS_PARAMS\") or \"{}\")\n"
               "_atlas_original_run = run\n\n\n"
               "def run(page):\n"
               "    return _atlas_original_run(page, PARAMS) if _atlas_original_run.__code__.co_argcount >= 2 else _atlas_original_run(page)\n\n\n"
               'if __name__ == "__main__":\n    main(run)\n')
    text = marker + "\n# Re-wrapped with the current human-confirmed-action runtime.\n" + rt_src + "\n\n" + body + wrapper
    if not upgraded.exists() or upgraded.read_text(encoding="utf-8") != text:
        upgraded.write_text(text, encoding="utf-8", newline="")
    return str(upgraded)


def _run_script(path: str, timeout=90, params: dict | None = None, state: str | None = None,
                confirm_action=None) -> dict:
    path = _confirmation_runtime_path(path)
    t0 = time.perf_counter()
    if os.environ.get("ATLAS_WORKER", "1") == "1":  # on: replay_bench 20 Nov, median 2.2 s -> 0.94 s, same answers
        env = {k: os.environ.get(k) for k in WORKER_ENV} | {"ATLAS_PARAMS": json.dumps(params or {}),
                                                            "ATLAS_STORAGE_STATE": state or ""}
        res = WORKER.run(str(Path(path).resolve()), env, timeout, confirm_action=confirm_action)
        if res is not None:
            res["wall_s"] = round(time.perf_counter() - t0, 2)
            res["warm"] = True
            return res
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", "ATLAS_PARAMS": json.dumps(params or {}),
           "ATLAS_STORAGE_STATE": state or ""}
    if confirm_action is not None:
        res = _run_cold_interactive(str(path), timeout, env, confirm_action)
    else:
        try:
            p = subprocess.run([sys.executable, "-X", "utf8", "-I", path], capture_output=True, text=True,
                               encoding="utf-8", errors="replace", timeout=timeout, env=env)
            res = _reconcile_approved_actions(_cold_result(p.stdout, p.stderr), [])
        except subprocess.TimeoutExpired:
            res = {"answer": None, "error": f"TIMEOUT after {timeout}s"}
    res["wall_s"] = round(time.perf_counter() - t0, 2)
    return res


def site_of(task: dict) -> str:
    """Map key for a task: the site, plus the login state when the task runs signed in (one map per state)."""
    return auth.keyed(task.get("site") or urlparse(task["start_url"]).netloc, task.get("auth_state"))


def solve(task: dict, model: str, max_calls: int = 2) -> dict:
    t0 = time.perf_counter()
    site = site_of(task)
    m = store.get(site)
    out = {"arm": "map", "model": model, "answer": None, "shots": 0, "llm_calls": 0, "usd": 0.0, "llm_s": 0.0,
           "ok_run": False, "scripts": [], "errors": [], "map_version": m and m.get("version")}
    if not m:
        out["errors"].append(f"no active map for {site}" + (" (map this login state first: python -m atlas map "
                             f"{auth.split(site)[0]} --state {auth.split(site)[1]})" if auth.SEP in site else ""))
        out["latency_s"] = round(time.perf_counter() - t0, 2)
        return out
    hits, ms = lookup.search(site, task["task"])
    out["lookup_ms"] = round(ms, 2)
    extra = "\n".join(x for x in (pages_summary(site, task["task"]), forms_summary(m, task.get("start_url"))) if x)
    base = site_summary(m, hits) + ("\n" + extra if extra else "") + \
        f"\n\nTask: {task['task']}\nThe user is on: {task.get('start_url', m['base_url'])}" + \
        (f"\nAnswer format: {task['answer_format']}" if task.get("answer_format") else "")
    feedback = ""
    while out["llm_calls"] < max_calls:
        r = llm.call(model, PLANNER, base + feedback, max_out=2500, tag=f"plan:{task.get('id', '')}")
        out["llm_calls"] += 1
        out["usd"] += r["usd"]
        out["llm_s"] += r["latency_s"]
        plan = r["json"] or {}
        out.setdefault("plans", []).append(plan)
        try:
            src, path = generate(m, plan, task["task"], task.get("start_url"))
        except PlanError as e:
            out["errors"].append(f"plan: {e}")
            feedback = f"\n\nYour previous plan {json.dumps(plan)} was rejected: {e}. Fix it."
            continue
        out["scripts"].append(path)
        out["shots"] += 1
        res = run_script(path, key=site)
        out["last_run"] = res
        if res.get("answer") not in (None, "", "None", "[]") and not res.get("error"):
            out["answer"], out["ok_run"] = res["answer"], True
            break
        out["errors"].append(f"run: {res.get('error') or 'empty answer'} at {res.get('final_url')}")
        feedback = (f"\n\nYour previous plan {json.dumps(plan)} ran but failed: {res.get('error') or 'empty answer'} "
                    f"(ended at {res.get('final_url')}). Fix the plan.")
    out["usd"] = round(out["usd"], 6)
    out["latency_s"] = round(time.perf_counter() - t0, 2)
    return out
