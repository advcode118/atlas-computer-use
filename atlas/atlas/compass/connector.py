"""Browser sessions and skill replay for the Compass connector.

The client's model decides what to do. This module never calls a model. A skill run
returns an answer only when the live page still satisfies the skill's check.
"""
from __future__ import annotations

import hashlib
import os
import queue
import re
import secrets
import threading
import time
from concurrent.futures import Future
from typing import Any, Protocol
from urllib.parse import unquote, urlsplit

from .memory_store import MemoryStore
from .safety import external_commit_intent, validate_start_url
from .volatility import volatility

VIEW_CAP = 6000
TEXT_CAP = 20000
NAME_CAP = 80
MAX_NODES = 40
_SLOT = re.compile(r"\{\{([A-Za-z][A-Za-z0-9_]*)\}\}")
_SELECTOR = re.compile(r"^[A-Za-z0-9_#.\[\]=\"'\-\s,>*:+()]+$")
# A group that itself contains a quantifier, then is quantified again: (a+)+ and the like.
_NESTED_QUANTIFIER = re.compile(r"\((?:[^()\\]|\\.)*[+*](?:[^()\\]|\\.)*\)(?:[+*?]|\{)")
_SIDE = re.compile(
    r"\b(buy|purchase|checkout|check out|place order|pay now|add to cart|add to bag|add to basket|"
    r"book now|complete purchase|confirm booking|confirm payment|proceed to (?:payment|checkout)|"
    r"continue to payment|place your order)\b",
    re.IGNORECASE,
)
_BLOCKED_PATH = re.compile(
    r"(?:^|[/?#=])(?:checkout|check-out|payment|payments|cart|booking|bookings|purchase|purchases|pay)"
    r"(?:[./?#=&]|$)",
    re.IGNORECASE,
)
_ROLE = {
    "a": "link",
    "button": "button",
    "select": "combobox",
    "textarea": "textbox",
    "input": "textbox",
    "h1": "heading",
    "h2": "heading",
    "h3": "heading",
    "label": "label",
}


def content_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:32]


def provenance(run_id: str = "") -> dict[str, str]:
    """Who wrote a memory row. The connector itself has no model."""
    commit = os.environ.get("COMPASS_GIT_COMMIT") or "unknown"
    return {"run_id": run_id, "git_commit": commit, "model": "none"}


def _host(url: str) -> str:
    return (urlsplit(url).hostname or "").lower()


def _landmarks(snap: dict) -> list[str]:
    """Do not retain raw page labels or use item positions as identities."""
    return sorted(content_hash(f"{node['role']}\0{node['name']}")
                  for node in snap.get("nodes", ())
                  if node.get("role") in {"link", "button", "combobox", "textbox", "searchbox"}
                  and node.get("name") and node.get("type") != "password")


def _check_route(snap: dict, route: str, expected: list[str]) -> None:
    if snap.get("url") != route or volatility(route, snap.get("text", "")) == "high":
        raise ValueError("changed or volatile route; browse normally")
    current = _landmarks(snap)
    if not expected or current != expected:
        if set(current).intersection(expected):
            raise ValueError("partial landmark match; re-learn this navigation step")
        raise ValueError("missing navigation landmarks; browse normally")


def _blocked_url(url: str) -> str | None:
    reason = validate_start_url(url)
    if reason:
        return reason
    parts = urlsplit(url)
    blob = "?".join((
        unquote(parts.path or ""),
        unquote(parts.query or ""),
    )) + "#" + unquote(parts.fragment or "")
    if _BLOCKED_PATH.search(blob):
        return "that address is a checkout, payment, cart, or booking path"
    return None


def _blocked_control(name: str) -> str | None:
    if _SIDE.search(name or ""):
        return "that control submits a purchase, payment, or booking"
    if external_commit_intent(f"click {name}"):
        return "that control asks for an external commit"
    return None


def compile_step_pattern(pattern: str) -> re.Pattern[str]:
    """Compile a skill pattern that cannot nest quantifiers."""
    if not pattern or len(pattern) > 200 or _NESTED_QUANTIFIER.search(pattern):
        raise ValueError("pattern")
    return re.compile(pattern)


def render_template(template: str, inputs: dict[str, str]) -> str:
    """Fill {{slots}}. Missing or unsafe values raise; nothing is left as a guess."""
    def replace(match: re.Match[str]) -> str:
        key = match.group(1)
        if key not in inputs:
            raise KeyError(key)
        value = inputs[key]
        if not isinstance(value, str) or "\n" in value or "{{" in value or len(value) > 500:
            raise ValueError(key)
        return value

    rendered = _SLOT.sub(replace, template)
    if "{{" in rendered:
        raise ValueError("unresolved slot")
    return rendered


def _site_key(site: str) -> str:
    return (site or "").lower().removeprefix("https://").removeprefix("http://").split("/")[0]


def format_view(url: str, title: str, nodes: list[dict[str, Any]]) -> tuple[str, dict[str, dict[str, Any]]]:
    lines = [f"url: {url}", f"title: {title}"]
    refs: dict[str, dict[str, Any]] = {}
    for index, node in enumerate(nodes[:MAX_NODES], start=1):
        ref = f"e{index}"
        kind = str(node.get("type") or "")
        # Password values used to arrive in `name` via el.value. Never show that text.
        name = "" if kind.lower() == "password" else " ".join(str(node.get("name") or "").split())[:NAME_CAP]
        role = str(node.get("role") or "generic")
        lines.append(f"{ref} {role} {name!r}")
        refs[ref] = {"role": role, "name": name, "nth": int(node.get("nth") or 0), "type": kind}
    text = "\n".join(lines)
    if len(text) > VIEW_CAP:
        text = text[:VIEW_CAP] + "\n... truncated"
    return text, refs


class PagePort(Protocol):
    def open(self, url: str) -> str: ...
    def snapshot(self, session_id: str) -> dict[str, Any]: ...
    def click(self, session_id: str, role: str, name: str, nth: int) -> None: ...
    def fill(self, session_id: str, role: str, name: str, nth: int, text: str) -> None: ...
    def choose(self, session_id: str, role: str, name: str, nth: int, option: str) -> None: ...
    def goto(self, session_id: str, url: str) -> None: ...
    def wait_text(self, session_id: str, text: str) -> None: ...
    def count(self, session_id: str, selector: str) -> int: ...
    def read_role(self, session_id: str, role: str, name: str) -> str: ...
    def close(self, session_id: str) -> None: ...
    def sweep(self, ttl_s: float) -> list[str]: ...
    def close_all(self) -> None: ...


def new_session_id() -> str:
    """Unguessable id for one connector browser session."""
    return secrets.token_urlsafe(16)


class PlaywrightPort:
    """One Chromium, owned by one thread. Every call is queued onto that thread."""

    def __init__(self) -> None:
        self._jobs: queue.Queue = queue.Queue()
        self._thread = threading.Thread(target=self._loop, name="compass-connector-browser", daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            pages: dict[str, Any] = {}
            touched: dict[str, float] = {}
            while True:
                item = self._jobs.get()
                if item is None:
                    break
                fn, future = item
                try:
                    future.set_result(fn(browser, pages, touched))
                except BaseException as exc:  # noqa: BLE001 - handed back to the tool caller
                    future.set_exception(exc)
            for page in pages.values():
                try:
                    page.context.close()
                except Exception:  # noqa: BLE001 - shutdown cleanup
                    continue
            browser.close()

    def _call(self, fn, timeout: float = 45.0):
        future: Future = Future()
        self._jobs.put((fn, future))
        return future.result(timeout)

    def open(self, url: str) -> str:
        def run(browser, pages, touched):
            context = browser.new_context()
            page = context.new_page()
            page.goto(url, wait_until="domcontentloaded", timeout=20000)
            session_id = new_session_id()
            pages[session_id] = page
            touched[session_id] = time.monotonic()
            return session_id
        return self._call(run)

    def snapshot(self, session_id: str) -> dict[str, Any]:
        def run(_browser, pages, touched):
            page = _need(pages, touched, session_id)
            raw = page.evaluate(_SNAPSHOT_JS)
            nodes = _with_nth(raw.get("nodes") or [])
            return {"url": page.url, "title": raw.get("title") or "", "text": raw.get("text") or "", "nodes": nodes}
        return self._call(run)

    def click(self, session_id: str, role: str, name: str, nth: int) -> None:
        def run(_browser, pages, touched):
            page = _need(pages, touched, session_id)
            page.get_by_role(role, name=name, exact=True).nth(nth).click(timeout=8000)
        self._call(run)

    def fill(self, session_id: str, role: str, name: str, nth: int, text: str) -> None:
        def run(_browser, pages, touched):
            page = _need(pages, touched, session_id)
            locator = page.get_by_role(role, name=name, exact=True).nth(nth)
            kind = locator.get_attribute("type") or ""
            if kind.lower() == "password":
                raise PermissionError("refusing to type into a password field")
            locator.fill(text, timeout=8000)
        self._call(run)

    def choose(self, session_id: str, role: str, name: str, nth: int, option: str) -> None:
        def run(_browser, pages, touched):
            page = _need(pages, touched, session_id)
            page.get_by_role(role, name=name, exact=True).nth(nth).select_option(label=option, timeout=8000)
        self._call(run)

    def goto(self, session_id: str, url: str) -> None:
        def run(_browser, pages, touched):
            page = _need(pages, touched, session_id)
            page.goto(url, wait_until="domcontentloaded", timeout=20000)
        self._call(run)

    def wait_text(self, session_id: str, text: str) -> None:
        def run(_browser, pages, touched):
            page = _need(pages, touched, session_id)
            page.get_by_text(text).first.wait_for(timeout=5000)
        self._call(run)

    def count(self, session_id: str, selector: str) -> int:
        def run(_browser, pages, touched):
            page = _need(pages, touched, session_id)
            return int(page.locator(selector).count())
        return self._call(run)

    def read_role(self, session_id: str, role: str, name: str) -> str:
        def run(_browser, pages, touched):
            page = _need(pages, touched, session_id)
            locator = page.get_by_role(role, name=name, exact=True)
            found = locator.count()
            if found != 1:
                raise LookupError(f"{found} matches")
            return " ".join((locator.inner_text(timeout=8000) or "").split())
        return self._call(run)

    def close(self, session_id: str) -> None:
        def run(_browser, pages, touched):
            page = pages.pop(session_id, None)
            touched.pop(session_id, None)
            if page is not None:
                page.context.close()
        self._call(run)

    def sweep(self, ttl_s: float) -> list[str]:
        def run(_browser, pages, touched):
            now = time.monotonic()
            stale = [key for key, seen in touched.items() if now - seen > ttl_s]
            for key in stale:
                page = pages.pop(key, None)
                touched.pop(key, None)
                if page is not None:
                    page.context.close()
            return stale
        return self._call(run)

    def close_all(self) -> None:
        self._jobs.put(None)
        self._thread.join(timeout=5)


def _need(pages, touched, session_id: str):
    page = pages.get(session_id)
    if page is None:
        raise KeyError(session_id)
    touched[session_id] = time.monotonic()
    return page


def _with_nth(nodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: dict[tuple[str, str], int] = {}
    ready = []
    for node in nodes:
        tag = str(node.get("tag") or "")
        role = _ROLE.get(tag, str(node.get("role") or tag or "generic"))
        name = " ".join(str(node.get("name") or "").split())[:NAME_CAP]
        if not name:
            continue
        key = (role, name)
        nth = seen.get(key, 0)
        seen[key] = nth + 1
        ready.append({"role": role, "name": name, "nth": nth, "type": node.get("type") or ""})
    return ready


_SNAPSHOT_JS = """
() => {
  const take = (el) => {
    const type = String(el.getAttribute('type') || el.type || '').toLowerCase();
    const password = String(el.tagName || '').toUpperCase() === 'INPUT' && type === 'password';
    const labeled = el.innerText || el.getAttribute('aria-label') || el.getAttribute('placeholder') || '';
    const value = password ? '' : (typeof el.value === 'string' ? el.value : '');
    return String(labeled || value).replace(/\\s+/g, ' ').trim().slice(0, 80);
  };
  const nodes = [];
  for (const el of document.querySelectorAll('a,button,input,select,textarea,h1,h2,h3,label')) {
    const box = el.getBoundingClientRect();
    if (box.width < 1 || box.height < 1) continue;
    const fieldType = String(el.getAttribute('type') || el.type || '').toLowerCase();
    nodes.push({tag: el.tagName.toLowerCase(), type: fieldType, name: take(el)});
    if (nodes.length >= 40) break;
  }
  const text = document.body ? document.body.innerText.slice(0, 20000) : '';
  return {title: document.title || '', text, nodes};
}
"""


class Connector:
    """Tool operations. Errors are dictionaries, so a client can keep going."""

    def __init__(self, store: MemoryStore, pages: PagePort, *, ttl_s: float = 120.0):
        self.store = store
        self.pages = pages
        self.ttl_s = ttl_s
        self._refs: dict[str, dict[str, dict[str, Any]]] = {}
        self._lock = threading.Lock()

    def _sweep(self) -> None:
        closed = self.pages.sweep(self.ttl_s)
        if not closed:
            return
        with self._lock:
            for session_id in closed:
                self._refs.pop(session_id, None)

    def session_open(self, url: str) -> dict[str, Any]:
        blocked = _blocked_url(url)
        if blocked:
            return {"ok": False, "error": blocked}
        try:
            self._sweep()
            session_id = self.pages.open(url)
            return self._view(session_id, record_map=True)
        except Exception as exc:  # noqa: BLE001 - tool result, not a crash
            return {"ok": False, "error": _short(exc)}

    def page_read(self, session_id: str) -> dict[str, Any]:
        try:
            return self._view(session_id, record_map=True)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": _short(exc)}

    def page_act(self, session_id: str, action: str, ref: str = "", text: str = "", url: str = "", option: str = "") -> dict[str, Any]:
        try:
            if action == "close":
                self.pages.close(session_id)
                with self._lock:
                    self._refs.pop(session_id, None)
                return {"ok": True, "session_id": session_id, "closed": True}
            target = self._ref(session_id, ref) if ref else None
            if action == "click":
                if target is None:
                    return {"ok": False, "error": "click needs a ref from the latest view"}
                blocked = _blocked_control(target["name"])
                if blocked:
                    return {"ok": False, "error": blocked}
                self.pages.click(session_id, target["role"], target["name"], target["nth"])
            elif action == "type":
                if target is None:
                    return {"ok": False, "error": "type needs a ref from the latest view"}
                if (target.get("type") or "") == "password":
                    return {"ok": False, "error": "refusing to type into a password field"}
                self.pages.fill(session_id, target["role"], target["name"], target["nth"], text)
            elif action == "select":
                if target is None:
                    return {"ok": False, "error": "select needs a ref from the latest view"}
                self.pages.choose(session_id, target["role"], target["name"], target["nth"], option or text)
            elif action == "navigate":
                blocked = _blocked_url(url)
                if blocked:
                    return {"ok": False, "error": blocked}
                self.pages.goto(session_id, url)
            elif action == "wait":
                self.pages.wait_text(session_id, text)
            else:
                return {"ok": False, "error": "action must be click, type, select, navigate, wait, or close"}
            return self._view(session_id, record_map=True)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": _short(exc)}

    def save_skill(
        self,
        *,
        session_id: str,
        name: str,
        intent: str,
        inputs: list[dict[str, Any]],
        steps: list[dict[str, Any]],
        skill_id: str = "",
    ) -> dict[str, Any]:
        try:
            snap = self.pages.snapshot(session_id)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": _short(exc)}
        site = _host(snap["url"])
        if not site or not name or not steps:
            return {"ok": False, "error": "name, steps, and an open page are required"}
        if volatility(snap["url"], snap.get("text", "")) == "high":
            return {"ok": False, "error": "volatile pages require normal browsing"}
        fields = {
            "goto": ("url",), "click": ("role", "name"), "type": ("role", "name", "text"),
            "select": ("role", "name", "option"), "wait": ("text",), "count": ("selector",),
            "read_text": ("role", "name"), "read_match": ("pattern",),
        }
        prepared = []
        for step in steps:
            if not isinstance(step, dict) or step.get("op") not in fields:
                return {"ok": False, "error": "a step op is not allowed"}
            op = step["op"]
            if op == "goto" and (prepared or _host(step.get("url", "")) != site
                                 or volatility(step.get("url", "")) == "high"):
                return {"ok": False, "error": "a skill needs one stable same-site route"}
            if op in {"type", "select", "wait"} and not _SLOT.fullmatch(str(step.get("option" if op == "select" else "text", ""))):
                return {"ok": False, "error": "provide live values through named inputs"}
            if step.get("nth") or any(not isinstance(step[k], str) for k in fields[op] if k in step):
                return {"ok": False, "error": "use unique role and label landmarks"}
            if op == "read_match" and re.search(r"\d|[$\u00a3\u20ac]", step.get("pattern", "")):
                return {"ok": False, "error": "literal prices and numbers are not skill steps"}
            prepared.append({"op": op, **{k: step[k] for k in fields[op] if k in step}})
        if prepared[0]["op"] != "goto":
            return {"ok": False, "error": "the first step must name a route"}
        marks = _landmarks(snap)
        saved = self.store.save_skill(
            site=site,
            name=name[:120],
            intent=intent[:2000],
            inputs=[{"name": str(item.get("name") or "")} for item in inputs if item.get("name")],
            steps=prepared,
            check={"require_live_page": True, "landmarks": marks},
            provenance=provenance(),
            content_hash=content_hash(repr(prepared)),
            skill_id=skill_id or None,
        )
        return {"ok": True, "skill_id": saved["skill_id"], "version": saved["version"], "site": site}

    def find_skill(self, site: str, intent: str) -> dict[str, Any]:
        return {"ok": True, "skills": self.store.find_skills(_site_key(site), intent)}

    def run_skill(self, skill_id: str, inputs: dict[str, str]) -> dict[str, Any]:
        """Replay steps on a fresh page. Unsure beats a remembered answer."""
        record = self.store.skill(skill_id)
        if record is None:
            return {"ok": False, "error": "unknown skill"}
        values = {str(key): str(value) for key, value in inputs.items()}
        for item in record["inputs"]:
            if item.get("name") not in values:
                return {"ok": False, "error": f"missing input {item.get('name')}"}
        session_id = ""
        try:
            first = ""
            for step in record["steps"]:
                if step.get("op") == "goto":
                    first = render_template(str(step.get("url") or ""), values)
                    break
            if not first:
                return self._unsure(record, "the skill has no page to open", "")
            blocked = _blocked_url(first)
            if blocked:
                return self._unsure(record, blocked, "")
            marks = record["check"].get("landmarks")
            if not marks or _host(first) != record["site"] or volatility(first) == "high":
                return self._unsure(record, "need a stable route and fresh navigation landmarks", "")
            session_id = self.pages.open(first)
            answer, kind = self._replay(session_id, record["steps"], values, first, marks)
            snap = self.pages.snapshot(session_id)
            _check_route(snap, first, marks)
            landed = _blocked_url(snap.get("url") or "")
            if landed:
                return self._unsure(record, landed, snap.get("url") or "")
            page_text = snap.get("text") or ""
            page_hash = content_hash(page_text)
            if kind != "count" and answer is not None and _equals_input(answer, values):
                answer = None
            if answer is None or not _grounded(answer, page_text, kind):
                self.store.note_skill_check(skill_id, "unsure", page_hash)
                self.store.save_map(
                    site=record["site"], url=snap["url"], body={"title": snap.get("title") or "", "names": []},
                    content_hash=page_hash, provenance=provenance(),
                )
                return self._unsure(record, "the live page did not contain the checked answer", snap["url"], page_text)
            self.store.note_skill_check(skill_id, "pass", page_hash)
            trace_id = self.store.add_trace("skill_run", {
                "skill_id": skill_id, "version": record["version"], "url": snap["url"], "answer": answer,
            })
            excerpt = _excerpt(page_text, answer)
            return {
                "ok": True, "status": "answer", "answer": answer, "skill_id": skill_id,
                "version": record["version"], "trace_id": trace_id,
                "evidence": {"url": snap["url"], "excerpt": excerpt},
                "stale": False,
            }
        except Exception as exc:  # noqa: BLE001
            return self._unsure(record, _short(exc), "")
        finally:
            if session_id:
                try:
                    self.pages.close(session_id)
                except Exception:  # noqa: BLE001 - the answer is already decided
                    session_id = ""

    def get_site_map(self, site: str) -> dict[str, Any]:
        found = self.store.get_site_map(_site_key(site))
        found["ok"] = True
        return found

    def report_failure(self, site: str, intent: str, reason: str) -> dict[str, Any]:
        saved = self.store.report_failure(site=_site_key(site), intent=intent[:2000], reason=reason[:500], body={})
        saved["ok"] = True
        return saved

    def trace_get(self, trace_id: str) -> dict[str, Any]:
        found = self.store.get_trace(trace_id)
        if found is None:
            return {"ok": False, "error": "unknown trace"}
        found["ok"] = True
        return found

    def _replay(self, session_id: str, steps: list[dict[str, Any]], values: dict[str, str],
                route: str, landmarks: list[str]) -> tuple[str | None, str]:
        answer: str | None = None
        kind = ""
        for step in steps:
            op = step.get("op")
            snap = self.pages.snapshot(session_id)
            _check_route(snap, route, landmarks)
            if op in {"click", "type", "select"}:
                role = step.get("role") or {"click": "link", "type": "textbox", "select": "combobox"}[op]
                label = render_template(step.get("name", ""), values)
                if landmarks.count(content_hash(f"{role}\0{label}")) != 1:
                    raise ValueError("ambiguous navigation landmark")
            if op == "goto":
                url = render_template(str(step.get("url") or ""), values)
                blocked = _blocked_url(url)
                if blocked:
                    raise PermissionError(blocked)
                self.pages.goto(session_id, url)
            elif op == "click":
                name = render_template(str(step.get("name") or ""), values)
                blocked = _blocked_control(name)
                if blocked:
                    raise PermissionError(blocked)
                self.pages.click(session_id, str(step.get("role") or "link"), name, int(step.get("nth") or 0))
            elif op == "type":
                self.pages.fill(
                    session_id, str(step.get("role") or "textbox"),
                    render_template(str(step.get("name") or ""), values), int(step.get("nth") or 0),
                    render_template(str(step.get("text") or ""), values),
                )
            elif op == "select":
                self.pages.choose(
                    session_id, str(step.get("role") or "combobox"),
                    render_template(str(step.get("name") or ""), values), int(step.get("nth") or 0),
                    render_template(str(step.get("option") or ""), values),
                )
            elif op == "wait":
                self.pages.wait_text(session_id, render_template(str(step.get("text") or ""), values))
            elif op == "count":
                selector = str(step.get("selector") or "")
                if not _SELECTOR.fullmatch(selector):
                    raise ValueError("selector is not a plain CSS selector")
                answer = str(self.pages.count(session_id, selector))
                kind = "count"
            elif op == "read_text":
                kind = "text"
                answer = self.pages.read_role(
                    session_id, str(step.get("role") or "heading"),
                    render_template(str(step.get("name") or ""), values),
                )
            elif op == "read_match":
                kind = "text"
                pattern = render_template(str(step.get("pattern") or ""), {k: re.escape(v) for k, v in values.items()})
                compiled = compile_step_pattern(pattern)
                text = self.pages.snapshot(session_id).get("text") or ""
                matches = compiled.finditer(text)
                found = next(matches, None)
                answer = None if found is None or next(matches, None) else _match_value(found, values)
            else:
                raise ValueError("step op is not allowed")
        return answer, kind

    def _unsure(self, record: dict[str, Any], reason: str, url: str, page_text: str = "") -> dict[str, Any]:
        self.store.note_skill_check(record["skill_id"], "unsure", content_hash(page_text) if page_text else "")
        self.store.report_failure(site=record["site"], intent=record["intent"], reason=reason, body={"url": url})
        trace_id = self.store.add_trace("unsure", {"skill_id": record["skill_id"], "reason": reason, "url": url})
        excerpt = _excerpt(page_text, "") if page_text else ""
        return {
            "ok": True, "status": "unsure", "reason": reason, "skill_id": record["skill_id"],
            "version": record["version"], "trace_id": trace_id,
            "evidence": {"url": url, "excerpt": excerpt},
        }

    def _view(self, session_id: str, *, record_map: bool) -> dict[str, Any]:
        snap = self.pages.snapshot(session_id)
        view, refs = format_view(snap["url"], snap.get("title") or "", snap.get("nodes") or [])
        with self._lock:
            self._refs[session_id] = refs
        if record_map:
            names = [
                " ".join(str(node.get("name") or "").split())[:NAME_CAP]
                for node in (snap.get("nodes") or [])
                if str(node.get("type") or "").lower() != "password" and str(node.get("name") or "").strip()
            ]
            text = snap.get("text") or ""
            self.store.save_map(
                site=_host(snap["url"]),
                url=snap["url"],
                body={"title": snap.get("title") or "", "names": names[:30]},
                content_hash=content_hash(text[:2000]),
                provenance=provenance(session_id),
            )
        return {"ok": True, "session_id": session_id, "url": snap["url"], "view": view}

    def _ref(self, session_id: str, ref: str) -> dict[str, Any] | None:
        with self._lock:
            return dict(self._refs.get(session_id, {}).get(ref) or {}) or None


def _equals_input(answer: str, values: dict[str, str]) -> bool:
    """True when the text is just a slot value, including one wrapped in regex punctuation."""
    folded = " ".join(answer.split()).casefold()
    if not folded:
        return False
    for raw in values.values():
        candidate = " ".join(str(raw).split()).casefold()
        plain = " ".join(re.sub(r"[^\w]+", " ", candidate).split())
        if folded == candidate or (plain and folded == plain):
            return True
    return False


def _match_value(found: re.Match[str], values: dict[str, str]) -> str | None:
    """Use the last capture that is not a slot. A match of the slot itself is not an answer."""
    groups = [" ".join(group.split()) for group in found.groups() if group and group.strip()]
    if not groups:
        whole = " ".join(found.group(0).split())
        return None if _equals_input(whole, values) else whole
    for group in reversed(groups):
        if not _equals_input(group, values):
            return group
    return None


def _grounded(answer: str, page_text: str, kind: str) -> bool:
    """A counted answer is the live count. Any other answer must be written on the page."""
    folded = " ".join(answer.split())
    if not folded or not page_text.strip():
        return False
    if kind == "count":
        return folded.isdigit()
    hay = " ".join(page_text.split())
    return folded in hay


def _excerpt(page_text: str, answer: str) -> str:
    hay = " ".join(page_text.split())
    if not hay:
        return ""
    if answer:
        at = hay.casefold().find(" ".join(answer.split()).casefold())
        if at >= 0:
            start = max(0, at - 80)
            return hay[start:start + 240]
    return hay[:240]


def _short(exc: BaseException) -> str:
    text = f"{type(exc).__name__}: {exc}"
    return text[:300]
