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
from .pageweb import BrowserChoice
from .safety import external_commit_intent, validate_start_url

VIEW_CAP = 6000
TEXT_CAP = 20000
# Page text sent to the client. The refs list alone hides most answers (a version in a <span>).
READ_CAP = 4000
NO_BROWSER = (
    "Compass found no browser. Install Chrome, or run: "
    "uvx playwright install chromium (pip installs: playwright install chromium)"
)
NAME_CAP = 80
MAX_NODES = 40
_SLOT = re.compile(r"\{\{([A-Za-z][A-Za-z0-9_]*)\}\}")
_SELECTOR = re.compile(r"^[A-Za-z0-9_#.\[\]=\"'\-\s,>*:+()]+$")
# A group that itself contains a quantifier, then repeats: (a+)+ and the like. (a+)? runs at most once, so it is fine.
_NESTED_QUANTIFIER = re.compile(r"\((?:[^()\\]|\\.)*[+*](?:[^()\\]|\\.)*\)(?:[+*]|\{)")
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

    def __init__(self, choice: BrowserChoice | None = None) -> None:
        self._choice = choice or BrowserChoice()
        self._window = {k: v for k, v in self._choice.window().items() if (k, v) != ("locale", BrowserChoice.locale)}
        self._jobs: queue.Queue = queue.Queue()
        self._thread = threading.Thread(target=self._loop, name="compass-connector-browser", daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as pw:
            try:
                browser = self._choice.start(pw)
            except Exception as exc:  # noqa: BLE001 - told to each caller
                why = NO_BROWSER if not self._choice.name else str(exc)[:300]
                while (item := self._jobs.get()) is not None:
                    item[1].set_exception(RuntimeError(why))
                return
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
            context = browser.new_context(**self._window)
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

    def page_read(self, session_id: str, find: str = "") -> dict[str, Any]:
        try:
            return self._view(session_id, record_map=True, find=find)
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
        prepared = []
        for step in steps:
            if not isinstance(step, dict) or step.get("op") not in {"goto", "click", "type", "select", "wait", "count", "read_text", "read_match"}:
                return {"ok": False, "error": "a step op is not allowed"}
            if step["op"] == "read_match":
                try:
                    compile_step_pattern(_SLOT.sub("x", str(step.get("pattern") or "")))
                except (ValueError, re.error) as exc:
                    return {"ok": False, "error": (
                        f"read_match pattern rejected ({_short(exc)}). It must be a valid Python regex of 1-200 characters "
                        "with no repeated group that contains + or *, such as (a+)+"
                    )}
            prepared.append({key: step[key] for key in step if key in {"op", "url", "role", "name", "text", "option", "selector", "nth", "pattern"}})
        page_hash = content_hash(snap.get("text") or "")
        saved = self.store.save_skill(
            site=site,
            name=name[:120],
            intent=intent[:2000],
            inputs=[{"name": str(item.get("name") or "")} for item in inputs if item.get("name")],
            steps=prepared,
            check={"require_live_page": True},
            provenance={**provenance(), "page_hash": page_hash, "saved_url": snap["url"]},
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
            session_id = self.pages.open(first)
            answer, kind = self._replay(session_id, record["steps"], values)
            snap = self.pages.snapshot(session_id)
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
                "skill_id": skill_id, "version": record["version"], "status": "ok", "kind": kind, "grounded": True,
            })
            excerpt = _excerpt(page_text, answer)
            return {
                "ok": True, "status": "answer", "answer": answer, "skill_id": skill_id,
                "version": record["version"], "trace_id": trace_id,
                "evidence": {"url": snap["url"], "excerpt": excerpt},
                "stale": page_hash != str(record["provenance"].get("page_hash") or ""),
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

    def _replay(self, session_id: str, steps: list[dict[str, Any]], values: dict[str, str]) -> tuple[str | None, str]:
        answer: str | None = None
        kind = ""
        for step in steps:
            op = step.get("op")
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
                pattern = render_template(str(step.get("pattern") or ""), values)
                compiled = compile_step_pattern(pattern)
                text = self.pages.snapshot(session_id).get("text") or ""
                found = compiled.search(text)
                answer = None if found is None else _match_value(found, values)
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

    def _view(self, session_id: str, *, record_map: bool, find: str = "") -> dict[str, Any]:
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
        page_text = snap.get("text") or ""
        return {
            "ok": True, "session_id": session_id, "url": snap["url"], "view": view,
            "text": _around(page_text, find) if find.strip() else page_text[:READ_CAP],
            "text_truncated": len(page_text) > READ_CAP,
        }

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
    return folded.casefold() in hay.casefold()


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


def _around(page_text: str, phrase: str, *, limit: int = 5) -> str:
    """Up to `limit` excerpts of the live page around a phrase, for pages longer than READ_CAP."""
    parts: list[str] = []
    end = 0
    for hit in re.finditer(re.escape(phrase.strip()), page_text, re.IGNORECASE):
        if hit.start() < end:
            continue
        end = hit.end() + 300
        parts.append(page_text[max(0, hit.start() - 150):end].strip())
        if len(parts) == limit:
            break
    return "\n...\n".join(parts) or f"{phrase!r} is not in the page text"


def _short(exc: BaseException) -> str:
    text = f"{type(exc).__name__}: {exc}"
    return text[:300]
