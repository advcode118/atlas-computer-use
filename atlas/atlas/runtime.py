"""Answer a task from a stored map: lookup → ONE planner call → validate → codegen → run.
A second planner call happens only if the plan doesn't fit the map or the script fails."""
from __future__ import annotations

import atexit
import contextlib
import hashlib
import json
import os
import queue
import subprocess
import sys
import threading
import time
import uuid
import weakref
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
        for lst in t["lists"]:
            L.append(f"    list {lst['name']}: items have " + ", ".join(f["name"] + (" (TRUNCATED, avoid)" if f.get("truncated") else "") for f in lst["fields"]))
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


def _storage_state_fingerprint(state: str | None) -> str:
    if not state:
        return ""
    try:
        path = Path(state)
        if not path.is_file():
            return ""
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return ""


def _session_identity(auth_key: str | None, state: str | None) -> str:
    return json.dumps([auth_key or "", _storage_state_fingerprint(state)], separators=(",", ":"))


def _commit_blocked() -> dict:
    return {"answer": None, "error": "COMMIT_BLOCKED: external_commit requires explicit approval",
            "blocked_policy": True, "wall_s": 0.0}


def _external_commit_blocked(effect_class: str | None, commit_approved: bool) -> bool:
    approved = commit_approved is True
    return str(effect_class or "").strip().casefold() == "external_commit" and not approved


def run_script(path: str, timeout=90, key: str | None = None, params: dict | None = None,
               session_id: str | None = None, effect_class: str | None = None,
               commit_approved: bool = False, deadline: float | None = None) -> dict:
    """key = map key ("<site>" or "<site>#<state>"): a signed-in state's cookies are handed to the script via a
    temporary file named in ATLAS_STORAGE_STATE (never written into the script). params = slot values for a
    parameterised script, passed as JSON in ATLAS_PARAMS. Safe to call from several threads (atlas/batch.py):
    the state file goes in the script's own env, not os.environ.

    session_id is a workflow-continuity handle within one trusted caller, not a multi-tenant OS isolation
    boundary. When it is set, the worker request carries a deterministic session_identity derived from
    (auth key, storage-state fingerprint), and the worker fails closed rather than reusing a context across
    authenticated identities."""
    if _external_commit_blocked(effect_class, commit_approved):
        return _commit_blocked()
    with auth.state_file(key) if key else contextlib.nullcontext(os.environ.get("ATLAS_STORAGE_STATE")) as ss:
        if session_id is None and effect_class is None and not commit_approved:
            return _run_script(path, timeout, params, ss, **({"deadline": deadline} if deadline is not None else {}))
        return _run_script(path, timeout, params, ss, session_id=session_id, effect_class=effect_class,
                           commit_approved=commit_approved, auth_key=key, **({"deadline": deadline} if deadline is not None else {}))


WORKER_ENV = ("ATLAS_STORAGE_STATE", "ATLAS_SIMULATE", "ATLAS_BLOCK_MEDIA", "ATLAS_CONTACT", "ATLAS_COMMIT_GUARD",
              "ATLAS_DOWNLOAD_EGRESS_NETS", "ATLAS_ACTION_TIMEOUT_MS", "ATLAS_EFFECT_CLASS",
              "ATLAS_COMMIT_APPROVED", "ATLAS_ALLOWED_HOSTS")
INFRA_RESTARTS_DEFAULT = 3
_INFRA_ERROR_SIGNATURES = (
    ("target crashed", "target_crashed"),
    ("target page, context or browser has been closed", "target_closed"),
    ("browser has been closed", "browser_closed"),
    ("browser disconnected", "browser_disconnected"),
)


def _infra_crash_kind(result: dict | None) -> str | None:
    """Infrastructure crash kind for a worker result, or None for an ordinary script failure."""
    if not isinstance(result, dict):
        return None
    if result.get("infra_error") and isinstance(result.get("infra_kind"), str):
        if result["infra_kind"] in {"worker_queue_deadline", "session_queue_deadline"}:
            return None
        return result["infra_kind"]
    error = str(result.get("error") or "").casefold()
    for signature, kind in _INFRA_ERROR_SIGNATURES:
        if signature in error:
            return kind
    if result.get("browser_connected") is False:
        return "browser_disconnected"
    if error.strip() == "worker crashed":
        return "worker_crashed"
    if result.get("worker_exited"):
        return "worker_process_exit"
    return None


def _infra_restart_limit() -> int:
    try:
        return max(0, int(os.environ.get("ATLAS_INFRA_RESTARTS", INFRA_RESTARTS_DEFAULT)))
    except (TypeError, ValueError):
        return INFRA_RESTARTS_DEFAULT


def _read_only_retryable(effect_class: str | None, session_id: str | None) -> bool:
    return session_id is None and str(effect_class or "read_only").strip().casefold() == "read_only"


_READ_METHODS = {"GET", "HEAD", "OPTIONS"}


def _request_log_copy(result: dict):
    log = result.get("requests")
    if not isinstance(log, (list, tuple)):
        return None
    return [list(req) if isinstance(req, (list, tuple)) else req for req in log]


def _attempt_audit_entry(result: dict, kind: str | None = None) -> dict:
    """The part of one worker attempt needed for the network audit, detached from the result dict."""
    entry = {"error": result.get("error"), "requests": _request_log_copy(result),
             "requests_lost": bool(result.get("requests_lost")),
             "requests_truncated": bool(result.get("requests_truncated")),
             "redirect_chain": list(result.get("redirect_chain") or [])}
    if kind or result.get("infra_kind"):
        entry["infra_kind"] = kind or result.get("infra_kind")
    if result.get("request_audit_incomplete"):
        entry["request_audit_incomplete"] = True
    if result.get("not_dispatched"):
        entry["not_dispatched"] = True
    return entry


def _crash_attempt_provably_read_only(result: dict) -> bool:
    """True only when this crashed attempt's surviving request log proves no write was dispatched."""
    log = result.get("requests")
    if not isinstance(log, (list, tuple)) or result.get("requests_lost") or result.get("requests_truncated"):
        return False
    for req in log:
        method = req[0] if isinstance(req, (list, tuple)) and req else req.get("method") if isinstance(req, dict) else None
        if str(method or "").upper() not in _READ_METHODS:
            return False
    return True


def _infra_error_message(result: dict) -> str:
    detail = str(result.get("error") or "").strip()
    if detail.startswith("INFRA_"):
        return detail
    kind = result.get("infra_kind")
    if kind == "browser_disconnected":
        prefix = "INFRA_BROWSER_DISCONNECTED"
    elif kind in ("worker_crashed", "worker_process_exit"):
        prefix = "INFRA_WORKER_CRASH"
    else:
        prefix = "INFRA_BROWSER_CRASH"
    return f"{prefix}: {detail}" if detail else prefix


class _WorkerWaitTimedOut(Exception):
    """The absolute script deadline expired before this worker attempt was dispatched."""


def _deadline_remaining(deadline: float | None, timeout: float) -> float:
    if deadline is None:
        return float(timeout)
    left = float(deadline) - time.monotonic()
    if left <= 0:
        raise _WorkerWaitTimedOut()
    return max(0.001, min(float(timeout), left))


class _SessionTombstonedBeforeDispatch(Exception):
    pass


class _WorkerDeadlineBeforeDispatch(Exception):
    pass


def _worker_reply_object(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError(f"duplicate worker reply key: {key}")
        out[key] = value
    return out


def _valid_worker_reply_shape(reply) -> bool:
    """Validate the worker envelope before trusting replay or audit semantics."""
    if not isinstance(reply, dict) or not isinstance(reply.get("ok"), bool):
        return False
    for key in ("cold", "browser_connected", "not_dispatched"):
        if key in reply and not isinstance(reply.get(key), bool):
            return False
    keys = set(reply)
    if "browser_connected" in keys:
        if reply.get("browser_connected") is not False:
            return False
        keys = keys - {"browser_connected"}
    if reply.get("cold") is True:
        # The only safe cold sentinel is emitted before user code runs. Any audit/error/result
        # payload contradicts that proof and must fail closed instead of replaying. A post-check
        # browser_connected=False marker is metadata, not evidence of execution.
        return reply.get("ok") is False and keys == {"ok", "cold"}
    if reply.get("ok") is True:
        return (keys == {"ok", "result"} and isinstance(reply.get("result"), dict) and
                "not_dispatched" not in reply["result"])
    if not isinstance(reply.get("error"), str):
        return False
    if keys == {"ok", "error"}:
        return True
    # A pre-dispatch disconnect is the only failure shape that may authorize retry: it must
    # explicitly prove zero requests through the internal protocol's exact envelope.
    return (set(reply) == {"ok", "error", "browser_connected", "not_dispatched", "requests"} and
            reply.get("browser_connected") is False and
            reply.get("not_dispatched") is True and
            reply.get("requests") == [])


class _Worker:
    """Client for atlas/worker.py (a warm Chromium in its own process). Killed and respawned on timeout/crash."""

    def __init__(self, script: str | None = None):
        self.script = script or str(Path(__file__).with_name("worker.py"))
        self.p = None
        self.q = None
        self.lock = threading.Lock()
        self.dead = False
        self.generation = 0

    def _start(self, deadline: float | None = None):
        self.p = subprocess.Popen([sys.executable, "-I", self.script],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                  text=True, encoding="utf-8", env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        self.q = queue.Queue()
        threading.Thread(target=lambda p=self.p, q=self.q: [q.put(line_out) for line_out in p.stdout] + [q.put(None)],
                         daemon=True).start()
        ready = self.q.get(timeout=_deadline_remaining(deadline, 60))
        if not ready or not json.loads(ready).get("ready"):
            raise RuntimeError("worker did not start")
        self.dead = False
        self.generation += 1

    def kill(self):
        self.dead = True
        if self.p:
            with contextlib.suppress(Exception):
                self.p.kill()
        self.p = None

    def run(self, path: str, env: dict, timeout: float, session_id: str | None = None,
            session_identity: str | None = None, existing_session: bool = False,
            deadline: float | None = None) -> dict | None:
        """Result dict, or None when a stateless script must use the cold path."""
        wait_left = float(deadline) - time.monotonic() if deadline is not None else None
        acquired = self.lock.acquire() if wait_left is None else (wait_left > 0.0 and self.lock.acquire(timeout=wait_left))
        if not acquired:
            return {"answer": None, "error": "TIMEOUT: leaf deadline exhausted before worker dispatch",
                    "requests": [], "not_dispatched": True, "infra_error": True,
                    "infra_kind": "worker_queue_deadline"}
        try:
            if not self.p or self.p.poll() is not None:
                if existing_session:
                    return {"answer": None,
                            "error": f"SESSION_LOST: worker holding session {session_id!r} exited",
                            "session_alive": False, "not_dispatched": True, "requests": []}
                try:
                    self._start(deadline=deadline)
                except Exception as e:  # noqa: BLE001 - no script request was written yet: provably zero dispatch
                    self.kill()
                    return {"answer": None, "error": f"INFRA_WORKER_START_FAILED: {type(e).__name__}: {str(e)[:240]}",
                            "requests": [], "not_dispatched": True,
                            "infra_error": True, "infra_kind": "worker_start_failed"}
            if deadline is not None and time.monotonic() >= float(deadline):
                return {"answer": None, "error": "TIMEOUT: leaf deadline exhausted before worker dispatch",
                        "requests": [], "not_dispatched": True, "infra_error": True,
                        "infra_kind": "worker_queue_deadline"}
            request = {"path": path, "env": env, "session_id": session_id}
            if session_id:
                request["session_identity"] = session_identity or ""
            serialized = json.dumps(request) + chr(10)
            if deadline is not None and time.monotonic() >= float(deadline):
                return {"answer": None, "error": "TIMEOUT: leaf deadline exhausted before worker dispatch",
                        "requests": [], "not_dispatched": True, "infra_error": True,
                        "infra_kind": "worker_queue_deadline"}
            try:
                if session_id:
                    write_lock = _session_write_lock(session_id)
                    wait_left = float(deadline) - time.monotonic() if deadline is not None else None
                    acquired = write_lock.acquire() if wait_left is None else (wait_left > 0.0 and write_lock.acquire(timeout=wait_left))
                    if not acquired:
                        raise _WorkerDeadlineBeforeDispatch()
                    try:
                        with _SESSION_HANDLES_LOCK:
                            tombstoned = session_id in _SESSION_CLOSE_TOMBSTONES
                        if tombstoned:
                            raise _SessionTombstonedBeforeDispatch()
                        if deadline is not None and time.monotonic() >= float(deadline):
                            raise _WorkerDeadlineBeforeDispatch()
                        self.p.stdin.write(serialized)
                        self.p.stdin.flush()
                    finally:
                        write_lock.release()
                else:
                    self.p.stdin.write(serialized)
                    self.p.stdin.flush()
                line = self.q.get(timeout=_deadline_remaining(deadline, timeout))
            except _WorkerDeadlineBeforeDispatch:
                return {"answer": None, "error": "TIMEOUT: leaf deadline exhausted before worker dispatch",
                        "requests": [], "not_dispatched": True, "infra_error": True,
                        "infra_kind": "worker_queue_deadline"}
            # requests_lost: the script may have navigated or written before it died, but its request log is gone
            except _WorkerWaitTimedOut:
                self.kill()
                return {"answer": None, "error": "TIMEOUT: leaf deadline exhausted", "requests_lost": True,
                        "infra_error": True, "infra_kind": "worker_timeout"}
            except queue.Empty:
                self.kill()
                return {"answer": None, "error": f"TIMEOUT after {timeout}s", "requests_lost": True}
            except _SessionTombstonedBeforeDispatch:
                return {"answer": None, "error": f"SESSION_LOST: session {session_id!r} was closed or lost",
                        "session_alive": False, "not_dispatched": True, "requests": []}
            except (BrokenPipeError, OSError, ValueError):
                self.kill()
                return {"answer": None, "error": "worker crashed", "requests_lost": True,
                        "infra_error": True, "infra_kind": "worker_crashed"}
            if line is None:
                self.kill()
                return {"answer": None, "error": "worker crashed", "requests_lost": True,
                        "infra_error": True, "infra_kind": "worker_crashed"}
            try:
                reply = json.loads(line, object_pairs_hook=_worker_reply_object)
            except ValueError:
                self.kill()
                return {"answer": None, "error": "malformed worker reply", "requests_lost": True,
                        "infra_error": True, "infra_kind": "worker_protocol_error"}
            if not _valid_worker_reply_shape(reply):
                self.kill()
                return {"answer": None, "error": "malformed worker reply", "requests_lost": True,
                        "infra_error": True, "infra_kind": "worker_protocol_error"}
            if reply.get("cold"):
                return None
            out = reply["result"] if reply.get("ok") else {"answer": None, "error": reply["error"]}
            if "browser_connected" in reply:
                out["browser_connected"] = reply["browser_connected"]
            if reply.get("not_dispatched"):
                out["not_dispatched"] = True
                out["requests"] = list(reply.get("requests", []))
                out["infra_error"] = True
                out.setdefault("infra_kind", "browser_disconnected_before_run")
            return out
        finally:
            self.lock.release()

    def close_session(self, session_id: str, timeout: float = 15.0) -> bool:
        with self.lock:
            if not self.p or self.p.poll() is not None:
                return False
            try:
                self.p.stdin.write(json.dumps({"op": "close_session", "session_id": session_id}) + "\n")
                self.p.stdin.flush()
                line = self.q.get(timeout=timeout)
            except (queue.Empty, BrokenPipeError, OSError, ValueError):
                self.kill()
                return False
            if line is None:
                self.kill()
                return False
            try:
                reply = json.loads(line, object_pairs_hook=_worker_reply_object)
            except ValueError:
                return False
            return bool(reply.get("ok") and reply.get("closed"))


class _Pool:
    """ATLAS_WORKERS=N warm workers (default 1: one Chromium, as before). A run takes a free worker (started on
    first need, up to N) and hands it back; each worker is still killed and respawned on its own timeout/crash.
    Separate processes, not one browser with N contexts: worker.py sets the script's env vars process-wide while
    it runs (ATLAS_PARAMS, cookies), and a timeout kills the whole process, which must not take other tasks down."""

    def __init__(self, factory=_Worker):
        self.factory = factory
        self.workers: list = []
        self.busy: set = set()
        self.lock = threading.Lock()
        self.cond = threading.Condition(self.lock)
        self.session_workers: dict[str, _Worker] = {}
        self.session_generations: dict[str, int] = {}
        self.dead_sessions: set[str] = set()
        self.closed_sessions: set[str] = set()

    def _limit(self) -> int:
        try:
            return max(1, int(os.environ.get("ATLAS_WORKERS") or 1))
        except (TypeError, ValueError):
            return 1

    def _free_locked(self):
        for w in self.workers:
            if w not in self.busy:
                return w
        if len(self.workers) < self._limit():
            w = self.factory()
            self.workers.append(w)
            return w
        return None

    def take(self, pinned=None, deadline: float | None = None):
        with self.cond:
            if pinned is not None:
                while pinned in self.busy:
                    self.cond.wait(timeout=_deadline_remaining(deadline, 10 ** 6))
                self.busy.add(pinned)
                return pinned
            while True:
                w = self._free_locked()
                if w is not None:
                    self.busy.add(w)
                    return w
                self.cond.wait(timeout=_deadline_remaining(deadline, 10 ** 6))

    def _take_session(self, session_id: str, with_state: bool = False, deadline: float | None = None):
        def done(w, existing: bool):
            return (w, existing) if with_state else w

        with self.cond:
            while True:
                if (session_id in self.dead_sessions or session_id in self.closed_sessions
                        or _session_close_requested(session_id)):
                    return done(None, False)
                w = self.session_workers.get(session_id)
                if w is not None and w not in self.workers:
                    self.session_workers.pop(session_id, None)
                    self.session_generations.pop(session_id, None)
                    self.dead_sessions.add(session_id)
                    w = None
                if w is not None:
                    if w in self.busy:
                        pass
                    elif self._dead(w):
                        self._drop_sessions_locked(w)
                        if session_id in self.dead_sessions:
                            return done(None, False)
                        w = None
                    else:
                        self.busy.add(w)
                        return done(w, True)
                if w is None:
                    for candidate in self.workers:
                        if candidate not in self.busy and self._dead(candidate):
                            self._drop_sessions_locked(candidate)
                    w = self._free_locked()
                    if w is not None:
                        self.busy.add(w)
                        self.session_workers[session_id] = w
                        self.session_generations[session_id] = getattr(w, "generation", 0)
                        return done(w, False)
                self.cond.wait(timeout=_deadline_remaining(deadline, 10 ** 6))

    def release(self, w) -> None:
        with self.cond:
            self.busy.discard(w)
            self.cond.notify_all()

    @staticmethod
    def _dead(w) -> bool:
        if getattr(w, "dead", False):
            return True
        if not hasattr(w, "p"):
            return False
        if w.p is None:
            return bool(getattr(w, "generation", 0))
        try:
            return w.p.poll() is not None
        except Exception:  # noqa: BLE001
            return False

    def _drop_sessions_locked(self, w, max_generation: int | None = None) -> None:
        for sid, owner in list(self.session_workers.items()):
            if owner is w:
                if max_generation is not None and self.session_generations.get(sid, 0) > max_generation:
                    continue
                self.session_workers.pop(sid, None)
                self.session_generations.pop(sid, None)
                self.dead_sessions.add(sid)

    @staticmethod
    def _session_lost(session_id: str) -> dict:
        return {"answer": None, "error": f"SESSION_LOST: worker holding session {session_id!r} exited",
                "session_alive": False, "not_dispatched": True, "requests": []}

    @staticmethod
    def _session_closed(session_id: str) -> dict:
        return {"answer": None, "error": f"SESSION_LOST: session {session_id!r} was closed or lost",
                "session_alive": False, "not_dispatched": True, "requests": []}

    def _finish_run_result(self, w, result: dict | None, generation: int, report_restarts: bool) -> dict | None:
        if result is None:
            return None
        if report_restarts and bool(generation) and generation != getattr(w, "generation", generation):
            result["_worker_restarted"] = True
        kind = _infra_crash_kind(result)
        try:
            process_exited = hasattr(w, "p") and w.p is not None and w.p.poll() is not None
        except Exception:  # noqa: BLE001
            process_exited = True
        if kind is None and process_exited:
            kind = "worker_process_exit"
            result["worker_exited"] = True
        if kind is not None:
            w.kill()
            result["answer"] = None
            result["infra_error"] = True
            result["infra_kind"] = kind
        return result

    def run(self, path: str, env: dict, timeout: float, session_id: str | None = None,
            session_identity: str | None = None, report_restarts: bool = False,
            deadline: float | None = None) -> dict | None:
        try:
            if session_id:
                w, existing_session = self._take_session(session_id, with_state=True, **({"deadline": deadline} if deadline is not None else {}))
            else:
                w, existing_session = self.take(**({"deadline": deadline} if deadline is not None else {})), False
        except _WorkerWaitTimedOut:
            return {"answer": None, "error": "TIMEOUT: deadline exhausted while waiting for a worker",
                    "requests": [], "not_dispatched": True}
        if w is None:
            with self.cond:
                dead = session_id in self.dead_sessions
            return self._session_lost(session_id) if dead else self._session_closed(session_id)
        generation = getattr(w, "generation", 0)
        result = None
        try:
            if session_id:
                if existing_session:
                    try:
                        process_gone = w.p is None or w.p.poll() is not None
                    except Exception:  # noqa: BLE001 - fail closed when the process state cannot be read
                        process_gone = True
                    with self.cond:
                        stale = (self.session_workers.get(session_id) is not w or
                                 getattr(w, "generation", 0) != self.session_generations.get(session_id))
                    if process_gone or stale:
                        with self.cond:
                            self._drop_sessions_locked(w)
                            self.session_workers.pop(session_id, None)
                            self.session_generations.pop(session_id, None)
                            self.dead_sessions.add(session_id)
                        return self._session_lost(session_id)
                result = w.run(path, env, timeout, session_id=session_id, session_identity=session_identity,
                               existing_session=existing_session, deadline=deadline)
                result = self._finish_run_result(w, result, generation, report_restarts)
                if not existing_session and result is not None:
                    with self.cond:
                        if self.session_workers.get(session_id) is w and not self._dead(w):
                            self.session_generations[session_id] = getattr(w, "generation", 0)
                return result
            return self._finish_run_result(w, w.run(path, env, timeout, deadline=deadline), generation, report_restarts)
        finally:
            if session_id and not existing_session and isinstance(result, dict) and result.get("not_dispatched"):
                with self.cond:
                    if self.session_workers.get(session_id) is w:
                        self.session_workers.pop(session_id, None)
                        self.session_generations.pop(session_id, None)
            cur_gen = getattr(w, "generation", generation)
            restarted = bool(generation) and generation != cur_gen
            if self._dead(w):
                with self.cond:
                    self._drop_sessions_locked(w)
            elif restarted:
                with self.cond:
                    self._drop_sessions_locked(w, max_generation=generation)
            self.release(w)

    def close_session(self, session_id: str) -> bool:
        with self.cond:
            w = self.session_workers.get(session_id)
        if w is None:
            return False
        w = self.take(pinned=w)
        try:
            closed = w.close_session(session_id)
        finally:
            dead = self._dead(w)
            with self.cond:
                if dead:
                    self._drop_sessions_locked(w)
                else:
                    self.session_workers.pop(session_id, None)
                    self.session_generations.pop(session_id, None)
                    self.closed_sessions.add(session_id)
            self.release(w)
        return closed

    def kill(self):
        with self.cond:
            workers = list(self.workers)
            self.session_workers.clear()
            self.session_generations.clear()
        for w in workers:
            w.kill()


WORKER = _Pool()
atexit.register(WORKER.kill)


_SESSION_HANDLES: weakref.WeakValueDictionary[str, "SessionHandle"] = weakref.WeakValueDictionary()
_SESSION_HANDLES_LOCK = threading.Lock()
_SESSION_CLOSE_TOMBSTONES: set[str] = set()
_SESSION_CLOSE_REQUESTS: set[str] = set()
_SESSION_DISPATCH_LOCKS: dict[str, threading.Lock] = {}
_SESSION_WRITE_LOCKS: dict[str, threading.Lock] = {}




def _session_write_lock(session_id: str) -> threading.Lock:
    with _SESSION_HANDLES_LOCK:
        lock = _SESSION_WRITE_LOCKS.get(session_id)
        if lock is None:
            lock = threading.Lock()
            _SESSION_WRITE_LOCKS[session_id] = lock
        return lock

def _session_lifecycle_lock(session_id: str) -> threading.Lock:
    with _SESSION_HANDLES_LOCK:
        lock = _SESSION_DISPATCH_LOCKS.get(session_id)
        if lock is None:
            lock = threading.Lock()
            _SESSION_DISPATCH_LOCKS[session_id] = lock
        return lock


def close_session(session_id: str) -> bool:
    # Closing is one-way even when disposal fails: a late worker must never reopen the same id.
    # If a dispatch currently owns the lifecycle lock, report unproven disposal instead of waiting
    # beyond the caller's cleanup deadline or falsely claiming the session is gone.
    with _SESSION_HANDLES_LOCK:
        _SESSION_CLOSE_REQUESTS.add(session_id)
    write_lock = _session_write_lock(session_id)
    if write_lock.acquire(blocking=False):
        try:
            with _SESSION_HANDLES_LOCK:
                _SESSION_CLOSE_TOMBSTONES.add(session_id)
        finally:
            write_lock.release()
    # If the write lock is busy, that write is already admitted and may settle; the retained
    # close request still prevents later writes and triggers disposal when settlement is observed.
    with WORKER.cond:
        WORKER.cond.notify_all()
    lock = _session_lifecycle_lock(session_id)
    if not lock.acquire(blocking=False):
        return False
    try:
        closed = WORKER.close_session(session_id)
        if closed:
            with _SESSION_HANDLES_LOCK:
                handle = _SESSION_HANDLES.get(session_id)
            if handle is not None:
                handle.opened = False
        return closed
    finally:
        lock.release()


def _session_close_tombstoned(session_id: str | None) -> bool:
    if not session_id:
        return False
    with _SESSION_HANDLES_LOCK:
        return session_id in _SESSION_CLOSE_TOMBSTONES



def _session_close_requested(session_id: str | None) -> bool:
    if not session_id:
        return False
    with _SESSION_HANDLES_LOCK:
        return session_id in _SESSION_CLOSE_REQUESTS or session_id in _SESSION_CLOSE_TOMBSTONES


def _mark_session_handle_opened(session_id: str | None) -> None:
    if not session_id:
        return
    with _SESSION_HANDLES_LOCK:
        handle = _SESSION_HANDLES.get(session_id)
    if handle is not None:
        handle.opened = True


class SessionHandle:
    def __init__(self, session_id: str | None = None):
        self.session_id = session_id or uuid.uuid4().hex
        self.opened = False
        with _SESSION_HANDLES_LOCK:
            _SESSION_HANDLES[self.session_id] = self

    def __enter__(self) -> str:
        return self.session_id

    def close(self) -> bool:
        # SessionHandle is lazy: merely allocating an id does not create a browser context.
        # Tombstone either way so a late worker cannot open the id after cleanup.
        with _SESSION_HANDLES_LOCK:
            _SESSION_CLOSE_REQUESTS.add(self.session_id)
        write_lock = _session_write_lock(self.session_id)
        if write_lock.acquire(blocking=False):
            try:
                with _SESSION_HANDLES_LOCK:
                    _SESSION_CLOSE_TOMBSTONES.add(self.session_id)
            finally:
                write_lock.release()
        with WORKER.cond:
            WORKER.cond.notify_all()
        lock = _session_lifecycle_lock(self.session_id)
        if not lock.acquire(blocking=False):
            return False  # dispatch is in progress; disposal is unproven, not successful
        try:
            if not self.opened:
                return True
            closed = WORKER.close_session(self.session_id)
            if closed:
                self.opened = False
            return closed
        finally:
            lock.release()

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()


def open_session(session_id: str | None = None) -> SessionHandle:
    return SessionHandle(session_id)


def _run_script(path: str, timeout=90, params: dict | None = None, state: str | None = None,
                session_id: str | None = None, effect_class: str | None = None,
                commit_approved: bool = False, auth_key: str | None = None,
                deadline: float | None = None) -> dict:
    if _external_commit_blocked(effect_class, commit_approved):
        return _commit_blocked()
    t0 = time.perf_counter()
    deadline = float(deadline) if deadline is not None else time.monotonic() + float(timeout)
    if session_id and os.environ.get("ATLAS_WORKER", "1") != "1":
        return {"answer": None, "error": "persistent session_id requires ATLAS_WORKER=1"}
    effect_env = {}
    if effect_class is not None:
        effect_env["ATLAS_EFFECT_CLASS"] = effect_class
        effect_env["ATLAS_COMMIT_APPROVED"] = "1" if commit_approved is True else "0"
    elif commit_approved is True:
        effect_env["ATLAS_COMMIT_APPROVED"] = "1"
    if os.environ.get("ATLAS_WORKER", "1") == "1":  # on: replay_bench 20 Nov, median 2.2 s -> 0.94 s, same answers
        env = {k: os.environ.get(k) for k in WORKER_ENV} | effect_env | {"ATLAS_PARAMS": json.dumps(params or {}),
                                                                         "ATLAS_STORAGE_STATE": state or ""}
        session_identity = _session_identity(auth_key, state) if session_id else ""
        if _session_close_requested(session_id):
            return {"answer": None, "error": f"SESSION_LOST: session '{session_id}' was closed or lost",
                    "not_dispatched": True, "requests": [], "infra_error": True,
                    "infra_kind": "session_closed_before_dispatch"}
        retryable = _read_only_retryable(effect_class, session_id)
        restart_cap = _infra_restart_limit()
        infra_restarts = 0
        restart_credit = False
        attempt_audit = []
        session_lock = _session_lifecycle_lock(session_id) if session_id else None
        while True:
            if session_id and _session_close_requested(session_id):
                res = {"answer": None, "error": f"SESSION_LOST: session '{session_id}' was closed or lost",
                       "not_dispatched": True, "requests": [], "infra_error": True,
                       "infra_kind": "session_closed_before_dispatch"}
            elif session_lock is not None:
                wait_left = float(deadline) - time.monotonic()
                acquired = wait_left > 0.0 and session_lock.acquire(timeout=wait_left)
                if not acquired:
                    res = {"answer": None, "error": "TIMEOUT: leaf deadline exhausted before session dispatch",
                           "not_dispatched": True, "requests": [], "infra_error": True,
                           "infra_kind": "session_queue_deadline"}
                else:
                    try:
                        if _session_close_requested(session_id):
                            res = {"answer": None, "error": f"SESSION_LOST: session '{session_id}' was closed or lost",
                                   "not_dispatched": True, "requests": [], "infra_error": True,
                                   "infra_kind": "session_closed_before_dispatch"}
                        elif time.monotonic() >= float(deadline):
                            res = {"answer": None, "error": "TIMEOUT: leaf deadline exhausted before session dispatch",
                                   "not_dispatched": True, "requests": [], "infra_error": True,
                                   "infra_kind": "session_queue_deadline"}
                        else:
                            res = WORKER.run(str(Path(path).resolve()), env, timeout, session_id=session_id,
                                             session_identity=session_identity, report_restarts=True, deadline=deadline)
                            if res is not None and not res.get("not_dispatched"):
                                _mark_session_handle_opened(session_id)
                    finally:
                        session_lock.release()
                        if _session_close_requested(session_id):
                            with contextlib.suppress(Exception):
                                close_session(session_id)
            else:
                res = WORKER.run(str(Path(path).resolve()), env, timeout, session_id=session_id,
                                 session_identity=session_identity, report_restarts=True, deadline=deadline)
            if res is None:
                break
            if res.pop("_worker_restarted", False):
                if restart_credit:
                    restart_credit = False
                else:
                    infra_restarts += 1
            elif restart_credit:
                restart_credit = False
            kind = _infra_crash_kind(res)
            if kind is not None:
                res["infra_error"] = True
                res.setdefault("infra_kind", kind)
                res["error"] = _infra_error_message(res)
                attempt_audit.append(_attempt_audit_entry(res, kind))
                # A crash after a possible write is not retryable: the retry would repeat the write and then
                # erase the first attempt from the audit. Even a surviving POST log is incomplete here because
                # the crash itself prevents proving what else the dying target dispatched.
                provably_read_only = _crash_attempt_provably_read_only(res)
                if retryable and provably_read_only and infra_restarts < restart_cap:
                    infra_restarts += 1
                    restart_credit = True
                    continue
                if not provably_read_only:
                    res["request_audit_incomplete"] = True
                    res["requests_truncated"] = True  # fail closed: the crash makes the audit unverifiable
                    attempt_audit[-1]["request_audit_incomplete"] = True
                    attempt_audit[-1]["requests_truncated"] = True
            if attempt_audit:
                if kind is None:
                    attempt_audit.append(_attempt_audit_entry(res))
                # Every worker attempt stays represented, including repeated identical GET-only crashes.
                res["attempts"] = list(attempt_audit)
            res["infra_restarts"] = infra_restarts
            res["wall_s"] = round(time.perf_counter() - t0, 2)
            res["warm"] = True
            return res
        if session_id:
            return {"answer": None, "error": "persistent session_id cannot fall back to cold execution",
                    "wall_s": round(time.perf_counter() - t0, 2), "infra_restarts": infra_restarts}
    if (params or {}).get("__atlas_allowed_hosts") is not None or "ATLAS_ALLOWED_HOSTS" in os.environ:
        # The standalone file can embed an older runtime. Only the worker injects today's transport guard.
        return {"answer": None, "error": "HOST_POLICY_BLOCKED: strict host envelope requires the trusted worker",
                "not_dispatched": True, "requests": [], "wall_s": round(time.perf_counter() - t0, 2)}
    try:
        env = {**os.environ, **effect_env, "PYTHONIOENCODING": "utf-8", "ATLAS_PARAMS": json.dumps(params or {}),
               "ATLAS_STORAGE_STATE": state or ""}
        p = subprocess.run([sys.executable, "-I", path], capture_output=True, text=True, encoding="utf-8",
                           timeout=_deadline_remaining(deadline, timeout), env=env)
        # the LAST result line: rt prints it after the script has finished
        line = next((line_out for line_out in reversed(p.stdout.splitlines()) if line_out.startswith("ATLAS_RESULT ")), None)
        res = json.loads(line[len("ATLAS_RESULT "):]) if line else {"answer": None, "error": (p.stderr or "no result")[-400:]}
        obs = next((line_out for line_out in p.stdout.splitlines() if line_out.startswith("ATLAS_OBS ")), None)
        if obs:  # model-written scripts also report the final page's links and buttons
            o = json.loads(obs[len("ATLAS_OBS "):])
            res["final_links"], res["final_controls"] = o.get("links"), o.get("controls")
    except subprocess.TimeoutExpired:
        res = {"answer": None, "error": f"TIMEOUT after {timeout}s", "requests_lost": True}
    res.setdefault("infra_restarts", 0)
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
