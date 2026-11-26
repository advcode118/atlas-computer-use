"""Login states: one map per (site, login state), because signed-in pages differ (new page kinds, menus, forms).

A login state is a name: "anon" (signed out, the default) or e.g. "member", "admin", "alex@github". A map for a
signed-in state is stored under the key "<site>#<state>" and is built, verified, checked for staleness and run
with that state's cookies. Where cookies come from (first hit wins):
  1. a Playwright storage-state file  data/auth/<site>/<state>.json  (gitignored; `python -m atlas auth save`
     opens a real browser window so a person signs in, then saves it), or
  2. Spider's encrypted session store (spider/src/spider/store/sessions.py, vendored or installed) for states
     named "<user>@<provider>", when SPIDER_SESSION_DB and SPIDER_SESSION_KEY are set. Same sign-ins Spider's
     MCP tools already use.
Cookies never go into a map, a generated script or a log: every browser context reads them from the file named in
ATLAS_STORAGE_STATE, which exists only while a crawl/check/script runs.

Safety while signed in: the crawl never follows logout or destructive links (LOGGED_IN_DENY) and only probes
search boxes. Signed-in maps hold personal data (page titles, link texts, sample values), so they are marked
private and exported to maps_private/ (gitignored), never maps/.
SPECULATIVE: one map per state, shared by every user in that state, needs those personal values scrubbed first;
not built (maps here are per state on this machine).
"""
from __future__ import annotations

import contextlib
import contextvars
import json
import os
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _default_auth_dir() -> Path:
    from .store import data_root
    configured = os.environ.get("ATLAS_AUTH_DIR")
    return Path(configured) if configured else data_root() / "data" / "auth"


AUTH_DIR = _default_auth_dir()
_AUTH_DIR_AT_IMPORT = AUTH_DIR
ANON = "anon"
SEP = "#"

# Signed-in crawls may read account pages, but never follow these.
LOGGED_IN_DENY_BODY = (r"(log-?out|sign-?out|log_out|sign_out|logoff|/log-?in\b|/sign-?in\b|/login|/signin|/delete|/remove|/destroy|deactivate|"
                       r"unsubscribe|/cancel|revoke|disconnect|close-?account|/reset|confirm|"
                       r"[?&](action|do|op)=(delete|remove|logout|edit))|"
                       r"\.(pdf|zip|gz|tgz|tar|exe|dmg|msi|deb|rpm|jpg|jpeg|png|gif|svg|webp|mp4|mp3|css|js|xml|json|txt)(\?|$)|^mailto:")
LOGGED_IN_DENY = r"(?i)(?:" + LOGGED_IN_DENY_BODY + ")"
LOGIN_URL = re.compile(r"(?i)/(log-?in|sign-?in|signin|login|auth|sso)(/|$|\?|\.)")

_STATE_RE = re.compile(r"[A-Za-z0-9._-]+(?:@[A-Za-z0-9._-]+)?")
_BAD_PART = re.compile(r"[\x00-\x1f\x7f]")
_UNSET = object()
_STORAGE_STATE: contextvars.ContextVar = contextvars.ContextVar("atlas_storage_state", default=_UNSET)


def validate_path_parts(site: str, state: str) -> None:
    """Reject host/state names that could escape or damage the auth directory."""
    for label, value in (("site", site), ("state", state)):
        if not isinstance(value, str) or not value or ".." in value or "/" in value or "\\" in value or _BAD_PART.search(value):
            raise ValueError(f"unsafe auth {label}: {value!r}")
    if not _STATE_RE.fullmatch(state):
        raise ValueError(f"unsafe auth state: {state!r}")


def _auth_dir() -> Path:
    """The auth directory: an explicit AUTH_DIR monkeypatch/override when present, else the current data root."""
    return Path(AUTH_DIR) if AUTH_DIR != _AUTH_DIR_AT_IMPORT else _default_auth_dir()


def current_storage_state() -> str | None:
    """The active storage-state file for this context, falling back to the process environment."""
    value = _STORAGE_STATE.get()
    if value is not _UNSET:
        return value or None
    return os.environ.get("ATLAS_STORAGE_STATE") or None


@contextlib.contextmanager
def anonymous():
    """Explicitly anonymous execution: ignore even a process-wide ATLAS_STORAGE_STATE in this context."""
    token = _STORAGE_STATE.set("")
    try:
        yield
    finally:
        _STORAGE_STATE.reset(token)


def _private_file(path) -> None:
    """Best-effort owner-only permissions (a no-op where the filesystem does not support chmod)."""
    with contextlib.suppress(OSError, NotImplementedError):
        os.chmod(path, 0o600)

LOGGED_OUT_JS = r"""() => {
  const vis = (e) => { const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
  return [...document.querySelectorAll("input[type=password]")].some(vis);
}"""


def keyed(site: str, state: str | None) -> str:
    return site if not state or state == ANON else f"{site}{SEP}{state}"


def split(key: str) -> tuple[str, str]:
    site, _, state = key.partition(SEP)
    return site, state or ANON


def _spider_cookies(site: str, state: str) -> dict | None:
    db, key = os.environ.get("SPIDER_SESSION_DB"), os.environ.get("SPIDER_SESSION_KEY")
    if "@" not in state or not db or not key:
        return None
    src = ROOT.parent / "spider" / "src"
    try:
        if src.is_dir() and str(src) not in sys.path:
            sys.path.append(str(src))
        from spider.store.sessions import EncryptedSessionStore  # AGPL code, if spider/ is vendored or installed
    except ImportError:
        return None  # spider/ is not vendored in this tree
    from .sites import registrable
    user, provider = state.split("@", 1)
    store = EncryptedSessionStore(db, key)
    try:
        jar = store.get(user, registrable(site), provider) or store.get(user, site, provider)
    finally:
        store.close()
    if not jar:
        return None
    dom = "." + registrable(site)
    return {"cookies": [{"name": k, "value": v, "domain": dom, "path": "/", "secure": True, "httpOnly": True,
                         "sameSite": "Lax"} for k, v in jar.items()], "origins": []}


def storage_state(site: str, state: str) -> dict | None:
    """Playwright storage state for (site, state); None for anon. Raises if a signed-in state has no sign-in."""
    validate_path_parts(site, state)
    if state == ANON:
        return None
    f = _auth_dir() / site / f"{state}.json"
    if f.exists():
        return json.loads(f.read_text(encoding="utf-8"))
    got = _spider_cookies(site, state)
    if got:
        return got
    raise LookupError(f"no sign-in for {site} as {state!r}: run `python -m atlas auth save {site} {state}` "
                      f"(or connect it in Spider and set SPIDER_SESSION_DB / SPIDER_SESSION_KEY)")


@contextlib.contextmanager
def state_file(key: str):
    """The state's cookies in a temporary file (path, or None when anonymous), deleted afterwards. Touches no
    environment variable, so concurrent runs (atlas/batch.py) cannot hand one site's cookies to another."""
    site, state = split(key)
    st = storage_state(site, state)
    if st is None:
        yield None
        return
    fd, path = tempfile.mkstemp(prefix="atlas-auth-", suffix=".json")
    try:
        _private_file(path)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(st, fh)
        yield path
    finally:
        with contextlib.suppress(OSError):
            os.remove(path)


@contextlib.contextmanager
def signed_in(key: str):
    """Within this block every Atlas browser context (crawl, verify, stale check, generated scripts) uses the
    state's cookies. The temporary file is deleted afterwards. The path is context-local, not process-global."""
    with state_file(key) as path:
        token = _STORAGE_STATE.set(path)
        try:
            yield path
        finally:
            _STORAGE_STATE.reset(token)


def ctx_kwargs() -> dict:
    """Extra browser.new_context() arguments: the current login state's cookies, if any."""
    p = current_storage_state()
    return {"storage_state": p} if p else {}


def logged_out(page, requested: str | None = None) -> bool:
    """Signed-out signal. With `requested`: we asked for a non-login URL and were sent to a login URL (the usual
    expiry redirect; a password box alone is not enough, a "change password" page has one too). Without it (checking
    a page that should be signed in, e.g. the map's base URL): a login URL or a visible password box."""
    try:
        at_login = bool(LOGIN_URL.search(page.url))
        if requested is not None:
            return at_login and not LOGIN_URL.search(requested)
        return at_login or bool(page.evaluate(LOGGED_OUT_JS))
    except Exception:
        return False


def _without_flag_group(regex: str) -> str:
    return regex[4:] if regex.startswith("(?i)") else regex


def signed_in_config(cfg: dict) -> dict:
    """Crawl config for a signed-in state: the site's own deny rules plus logout/destructive rules."""
    original = str(cfg.get("deny") or "")
    deny = LOGGED_IN_DENY if not original else \
        r"(?i)(?:" + _without_flag_group(original) + "|" + LOGGED_IN_DENY_BODY + ")"
    return {**cfg, "deny": deny, "signed_in": True}


def state_config(cfg: dict) -> dict:
    """Legacy signed-in crawl config (kept for existing callers); new code uses signed_in_config."""
    return {**cfg, "deny": LOGGED_IN_DENY, "signed_in": True}


def save_interactive(site: str, state: str, url: str | None = None) -> Path:
    """Open a visible browser at the site's login page; a person signs in; the cookies are saved for `state`."""
    from playwright.sync_api import sync_playwright
    from .crawl import UA
    validate_path_parts(site, state)
    f = _auth_dir() / site / f"{state}.json"
    f.parent.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as pw:
        b = pw.chromium.launch(headless=False)
        ctx = b.new_context(user_agent=UA)
        page = ctx.new_page()
        page.goto(url or f"https://{site}/")
        input(f"Sign in to {site} as {state!r} in the browser window, then press Enter here… ")
        ctx.storage_state(path=str(f))
        _private_file(f)
        b.close()
    return f
