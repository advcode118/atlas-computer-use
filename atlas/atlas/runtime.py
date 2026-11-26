"""Answer a task from a stored map: lookup → ONE planner call → validate → codegen → run.
A second planner call happens only if the plan doesn't fit the map or the script fails."""
from __future__ import annotations

import atexit
import contextlib
import json
import os
import queue
import secrets
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import auth, llm, lookup, store
from .actions import catalog
from .codegen import PlanError, generate
from .sites import site_key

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
        for listing in t["lists"]:
            L.append(f"    list {listing['name']}: items have " + ", ".join(f["name"] + (" (TRUNCATED, avoid)" if f.get("truncated") else "") for f in listing["fields"]))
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
               task_text: str = "") -> dict:
    """key = map key ("<site>" or "<site>#<state>"): a signed-in state's cookies are handed to the script via a
    temporary file named in ATLAS_STORAGE_STATE (never written into the script). params = slot values for a
    parameterised script, passed as JSON in ATLAS_PARAMS. Safe to call from several threads (atlas/batch.py):
    the state file goes in the script's own env, not os.environ."""
    with auth.state_file(key) if key else contextlib.nullcontext(os.environ.get("ATLAS_STORAGE_STATE")) as ss:
        old_task = getattr(_TASK_TEXT, "value", "")
        _TASK_TEXT.value = task_text
        try:
            return _run_script(path, timeout, params, ss)
        finally:
            _TASK_TEXT.value = old_task


_TASK_TEXT = threading.local()

WORKER_ENV = ("ATLAS_STORAGE_STATE", "ATLAS_SIMULATE", "ATLAS_BLOCK_MEDIA", "ATLAS_CONTACT", "ATLAS_PARAMS",
              "ATLAS_RESULT_TOKEN", "ATLAS_TRUSTED_TASK", "ATLAS_ACTION_TIMEOUT_MS")

# Child scripts and browser workers get an allowlisted environment, never the parent process's secrets
# (OPENAI_API_KEY, ANTHROPIC_API_KEY, AWS_*, GITHUB_TOKEN, tokens in arbitrary variables, ...).
CHILD_ENV_KEYS = {
    "PATH", "PATHEXT", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "OS", "TEMP", "TMP", "TMPDIR",
    "HOME", "USERPROFILE", "LOCALAPPDATA", "APPDATA", "PUBLIC", "ALLUSERSPROFILE", "PROGRAMFILES",
    "PROGRAMFILES(X86)", "PROGRAMW6432", "COMMONPROGRAMFILES", "COMMONPROGRAMFILES(X86)", "COMMONPROGRAMW6432",
    "DRIVERDATA", "NUMBER_OF_PROCESSORS", "USERNAME", "USERDOMAIN", "COMPUTERNAME",
    "PYTHONPATH", "PYTHONIOENCODING", "PYTHONUTF8", "PYTHONUNBUFFERED", "PYTHONHOME", "LD_LIBRARY_PATH",
    "LANG", "LC_ALL", "LC_CTYPE", "TZ", "DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "XDG_RUNTIME_DIR",
    "DBUS_SESSION_BUS_ADDRESS", "SSL_CERT_FILE", "REQUESTS_CA_BUNDLE",
    "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "no_proxy",
    "ATLAS_SIMULATE", "ATLAS_STORAGE_STATE", "ATLAS_BLOCK_MEDIA", "ATLAS_PARAMS", "ATLAS_RESULT_TOKEN",
    "ATLAS_CONTACT", "ATLAS_ALLOW_PRIVATE", "ATLAS_TRUSTED_TASK", "ATLAS_ACTION_TIMEOUT_MS",
}
CHILD_ENV_PREFIXES = ("PLAYWRIGHT_",)


COLD_RUNNER = r"""
import contextlib
import importlib.util
import json
import os
import sys
import tempfile

rt_path, script_path = sys.argv[1], sys.argv[2]
token = os.environ.pop("ATLAS_RESULT_TOKEN", "")
orig_stdout = os.dup(1)


def emit(out):
    line = "ATLAS_RESULT " + ((token + " ") if token else "") + json.dumps(out, ensure_ascii=False) + "\n"
    os.write(orig_stdout, line.encode("utf-8", "replace"))


@contextlib.contextmanager
def captured_stdout():
    capture = tempfile.TemporaryFile(mode="w+b")
    os.dup2(capture.fileno(), 1)
    try:
        yield
    finally:
        try:
            sys.stdout.flush()
        except Exception:
            pass
        os.dup2(orig_stdout, 1)
        capture.close()


out = None
try:
    spec = importlib.util.spec_from_file_location("atlas_trusted_rt", rt_path)
    if spec is None or spec.loader is None:
        raise RuntimeError("cannot load trusted runtime")
    rt = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rt)
    trusted_run_cold = rt.run_cold
    with captured_stdout():
        sys.argv = [script_path]
        ns = {"__name__": "atlas_script", "__file__": script_path}
        with open(script_path, encoding="utf-8") as f:
            src = f.read()
        exec(compile(src, script_path, "exec"), ns)
        for helper_name, helper in vars(rt).items():
            if callable(helper) and getattr(helper, "__module__", None) == rt.__name__:
                ns[helper_name] = helper
        run = ns.get("run")
        if not callable(run):
            raise RuntimeError("saved script has no callable run()")
        out = trusted_run_cold(run)
        if not isinstance(out, dict):
            raise RuntimeError("trusted runner returned a non-dict result")
except BaseException as e:
    out = {"answer": None, "error": "script runner: %s: %s" % (type(e).__name__, str(e)[:300])}
try:
    emit(out)
finally:
    os.close(orig_stdout)
"""


def child_env(extra: dict | None = None) -> dict:
    """A minimal environment for generated-script/browser subprocesses. Allowlist-only by construction."""
    env = {k: v for k, v in os.environ.items()
           if k in CHILD_ENV_KEYS or any(k.startswith(p) for p in CHILD_ENV_PREFIXES)}
    env["PYTHONIOENCODING"] = "utf-8"
    for k, v in (extra or {}).items():
        if v is None:
            env.pop(k, None)
        else:
            env[k] = str(v)
    return env


def kill_process_tree(p: subprocess.Popen) -> None:
    """Kill a script/worker process AND its browser/node grandchildren, then wait for the leader to exit."""
    if p.poll() is None:
        with contextlib.suppress(Exception):
            if os.name == "nt":
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True, timeout=10)
            else:
                os.killpg(p.pid, signal.SIGKILL)
    with contextlib.suppress(Exception):
        p.wait(timeout=10)


class _Worker:
    """Client for atlas/worker.py (a warm Chromium in its own process). Killed and respawned on timeout/crash."""

    def __init__(self, script: str | None = None):
        self.script = script or str(Path(__file__).with_name("worker.py"))
        self.p = None
        self.q = None
        self.lock = threading.Lock()

    def _start(self):
        self.p = subprocess.Popen([sys.executable, "-I", self.script],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                  text=True, encoding="utf-8", env=child_env(),
                                  start_new_session=os.name != "nt")
        self.q = queue.Queue()
        threading.Thread(target=lambda p=self.p, q=self.q: [q.put(line) for line in p.stdout] + [q.put(None)],
                         daemon=True).start()
        ready = self.q.get(timeout=60)
        if not ready or not json.loads(ready).get("ready"):
            raise RuntimeError("worker did not start")

    def kill(self):
        if self.p:
            kill_process_tree(self.p)
        self.p = None

    def run(self, path: str, env: dict, timeout: float) -> dict | None:
        """Result dict, or None when the script must use the cold path (saved before the worker existed)."""
        with self.lock:
            try:
                if not self.p or self.p.poll() is not None:
                    self._start()
                self.p.stdin.write(json.dumps({"path": path, "env": env}) + "\n")
                self.p.stdin.flush()
            except (BrokenPipeError, OSError, RuntimeError, json.JSONDecodeError, queue.Empty) as e:
                self.kill()
                return {"answer": None, "error": f"worker unavailable: {type(e).__name__}"}
            try:
                line = self.q.get(timeout=timeout)
            except queue.Empty:
                self.kill()
                return {"answer": None, "error": f"TIMEOUT after {timeout}s"}
            if line is None:  # EOF: the worker process died or closed its protocol stream
                self.kill()
                return {"answer": None, "error": "worker crashed"}
            try:
                reply = json.loads(line)
            except json.JSONDecodeError:
                self.kill()
                return {"answer": None, "error": "worker protocol error"}
            if reply.get("cold"):
                return None
            return reply["result"] if reply.get("ok") else {"answer": None, "error": reply.get("error")}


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

    def run(self, path: str, env: dict, timeout: float) -> dict | None:
        w = self.take()
        try:
            return w.run(path, env, timeout)
        finally:
            self.free.put(w)

    def kill(self):
        for w in self.workers:
            w.kill()


WORKER = _Pool()
atexit.register(WORKER.kill)


def _run_script(path: str, timeout=90, params: dict | None = None, state: str | None = None) -> dict:
    t0 = time.perf_counter()
    token = secrets.token_hex(16)
    task_text = getattr(_TASK_TEXT, "value", "")
    base_env = {k: os.environ.get(k) for k in WORKER_ENV} | {"ATLAS_PARAMS": json.dumps(params or {}),
                                                             "ATLAS_STORAGE_STATE": state or "",
                                                             "ATLAS_RESULT_TOKEN": token,
                                                             "ATLAS_TRUSTED_TASK": task_text}
    if os.environ.get("ATLAS_WORKER", "1") == "1":  # on: replay_bench 20 Nov, median 2.2 s -> 0.94 s, same answers
        res = WORKER.run(str(Path(path).resolve()), base_env, timeout)
        if res is not None:
            res["wall_s"] = round(time.perf_counter() - t0, 2)
            res["warm"] = True
            return res
    try:
        env = child_env(base_env)
        rt = str(Path(__file__).resolve().with_name("rt.py"))
        p = subprocess.Popen([sys.executable, "-I", "-c", COLD_RUNNER, rt, path],
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             text=True, encoding="utf-8", env=env, start_new_session=os.name != "nt")
        try:
            stdout, stderr = p.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            kill_process_tree(p)
            stdout, stderr = p.communicate()
            res = {"answer": None, "error": f"TIMEOUT after {timeout}s"}
        else:
            tokened = [ln for ln in stdout.splitlines() if ln.startswith(f"ATLAS_RESULT {token} ")]
            if tokened:
                # The trusted shim emits after generated code has finished; take the last line so anything a
                # stray process managed to write earlier cannot take precedence over it.
                res = json.loads(tokened[-1][len(f"ATLAS_RESULT {token} "):])
            else:
                res = {"answer": None, "error": (stderr or "no result")[-400:]}
    except (OSError, json.JSONDecodeError) as e:
        res = {"answer": None, "error": f"script runner: {type(e).__name__}: {str(e)[:300]}"}
    res["wall_s"] = round(time.perf_counter() - t0, 2)
    return res


def site_of(task: dict) -> str:
    """Map key for a task: the site, plus the login state when the task runs signed in (one map per state)."""
    site = task.get("site") or site_key(task["start_url"])
    return auth.keyed(site, task.get("auth_state"))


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
        res = run_script(path, key=site, task_text=task["task"])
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
