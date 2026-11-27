"""Login states: one map per (site, login state), because signed-in pages differ (new page kinds, menus, forms).

A login state is a name: "anon" (signed out, the default) or e.g. "member", "admin", "alex@github". A map for a
signed-in state is stored under the key "<site>#<state>" and is built, verified, checked for staleness and run
with that state's cookies. Where cookies come from (first hit wins):
  1. a Playwright storage-state file  data/auth/<site>/<state>.json  (gitignored; `python -m atlas auth save`
     opens a real browser window so a person signs in, then saves it), or
  2. Spider's encrypted session store (spider/src/spider/store/sessions.py) for states named "<user>@<provider>",
     when SPIDER_SESSION_DB and SPIDER_SESSION_KEY are set. Same sign-ins Spider's MCP tools already use.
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
import json
import os
import re
import sys
import tempfile
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
AUTH_DIR = Path(os.environ.get("ATLAS_AUTH_DIR", ROOT / "data" / "auth"))
ANON = "anon"
SEP = "#"


def fs_name(value: str) -> str:
    """A reversible filesystem-safe name for a site key, leaving ordinary domains unchanged.
    Hosts with ports cannot be directory names on Windows."""
    return urllib.parse.quote(value, safe="._#-")

# Signed-in crawls may read account pages, but never follow these.
LOGGED_IN_DENY = (r"(?i)(log-?out|sign-?out|log_out|sign_out|logoff|/log-?in\b|/sign-?in\b|/login|/signin|/delete|/remove|/destroy|deactivate|"
                  r"unsubscribe|/cancel|revoke|disconnect|close-?account|/reset|confirm|"
                  r"[?&](action|do|op)=(delete|remove|logout|edit))|"
                  r"\.(pdf|zip|gz|tgz|tar|exe|dmg|msi|deb|rpm|jpg|jpeg|png|gif|svg|webp|mp4|mp3|css|js|xml|json|txt)(\?|$)|^mailto:")
LOGIN_URL = re.compile(r"(?i)/(log-?in|sign-?in|signin|login|auth|sso)(/|$|\?|\.)")

LOGGED_OUT_JS = r"""() => {
  const vis = (e) => { const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
  return [...document.querySelectorAll("input[type=password]")].some(vis);
}"""


def keyed(site: str, state: str | None) -> str:
    return site if not state or state == ANON else f"{site}{SEP}{state}"


def split(key: str) -> tuple[str, str]:
    site, _, state = key.partition(SEP)
    return site, state or ANON


def is_signed_in(key: str | None) -> bool:
    return bool(key) and split(key)[1] != ANON


def _spider_cookies(site: str, state: str) -> dict | None:
    db, key = os.environ.get("SPIDER_SESSION_DB"), os.environ.get("SPIDER_SESSION_KEY")
    if "@" not in state or not db or not key:
        return None
    src = ROOT.parent / "spider" / "src"
    if str(src) not in sys.path:
        sys.path.append(str(src))
    from spider.store.sessions import EncryptedSessionStore  # AGPL code, merged under spider/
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
    if state == ANON:
        return None
    f = AUTH_DIR / fs_name(site) / f"{state}.json"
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
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(st, fh)
        yield path
    finally:
        with contextlib.suppress(OSError):
            os.remove(path)


@contextlib.contextmanager
def signed_in(key: str):
    """Within this block every Atlas browser context (crawl, verify, stale check, generated scripts) uses the
    state's cookies. The temporary file is deleted afterwards."""
    with state_file(key) as path:
        if path is None:
            yield None
            return
        old = os.environ.get("ATLAS_STORAGE_STATE")
        try:
            os.environ["ATLAS_STORAGE_STATE"] = path
            yield path
        finally:
            if old is None:
                os.environ.pop("ATLAS_STORAGE_STATE", None)
            else:
                os.environ["ATLAS_STORAGE_STATE"] = old


def ctx_kwargs() -> dict:
    """Extra browser.new_context() arguments: the current login state's cookies, if any."""
    p = os.environ.get("ATLAS_STORAGE_STATE")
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


def expired_run(res: dict, key: str | None) -> bool:
    """Whether a signed-in script result is an expired session, not ordinary script drift.

    New scripts report main-frame document statuses and a password-login-wall flag. Redirects to a login URL are
    enough on their own: a signed-in script has no legitimate reason to end there. Older saved scripts lack the
    new metadata, so a visible sign-in button plus sign-in copy is the fallback login-wall signal."""
    if not is_signed_in(key):
        return False
    statuses = res.get("document_statuses") or []
    if not isinstance(statuses, (list, tuple)):
        statuses = []
    if any(s in (401, 403) for s in statuses) or res.get("final_status") in (401, 403):
        return True
    if LOGIN_URL.search(str(res.get("final_url") or "")):
        return True
    if res.get("auth_wall"):
        return True
    text = str(res.get("final_text") or "")[:6000]
    controls = " ".join(str(x) for x in res.get("final_controls") or [])
    rx = re.compile(r"(?i)(sign\s*in|log\s*in|login)")
    return bool(rx.search(text) and rx.search(controls))


REDACTED = "[REDACTED]"
_SENSITIVE_KEY = re.compile(r"(?i)(authorization|cookie|password|passwd|secret|token|session|storage_state)")
_ALWAYS_SECRET_KEY = re.compile(r"(?i)(authorization|cookie|password|passwd|storage_state)")
_AUTHORIZATION_HEADER = re.compile(
    r"(?i)(authorization\s*[:=]\s*(?:bearer\s+)?)([^\s,\"';&\]})]+)")
_SENSITIVE_ASSIGNMENT = re.compile(
    r"(?i)((?:authorization|cookie|password|passwd|secret|token|session)\s*[:=]\s*[\"']?)([^\s,\"';&\]})]+)")


def secret_values(key: str | None) -> list[str]:
    """Cookie and localStorage values belonging to a signed-in key (never raising; [] for anon/missing)."""
    if not is_signed_in(key):
        return []
    try:
        st = storage_state(*split(key))
    except Exception:
        return []
    values = []

    def walk(x):
        if isinstance(x, dict):
            for k, v in x.items():
                if k == "value" and isinstance(v, str) and len(v) >= 4:
                    values.append(v)
                else:
                    walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)

    walk((st or {}).get("cookies"))
    walk((st or {}).get("origins"))
    return sorted(set(values), key=len, reverse=True)


def redact_text(text, secrets=()):
    """Replace exact session values and common Authorization/cookie/password serialisations in a string."""
    if not isinstance(text, str):
        return text
    out = text
    for v in secrets or ():
        if v:
            out = out.replace(v, REDACTED)
    out = _AUTHORIZATION_HEADER.sub(lambda m: m.group(1) + REDACTED, out)
    return _SENSITIVE_ASSIGNMENT.sub(lambda m: m.group(1) + REDACTED, out)


def redact_data(value, secrets=()):
    """Recursively redact secrets from JSON-like data. Values under sensitive keys are always scrubbed."""
    if isinstance(value, str):
        return redact_text(value, secrets)
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            key = str(k)
            if isinstance(v, str) and _ALWAYS_SECRET_KEY.search(key):
                out[k] = REDACTED
            elif isinstance(v, str) and _SENSITIVE_KEY.search(key) and v in (secrets or ()):
                out[k] = REDACTED
            else:
                out[k] = redact_data(v, secrets)
        return out
    if isinstance(value, (list, tuple)):
        return [redact_data(v, secrets) for v in value]
    return value


def state_config(cfg: dict) -> dict:
    """Crawl config for a signed-in state: account pages allowed, logout/destructive links never followed."""
    return {**cfg, "deny": LOGGED_IN_DENY, "signed_in": True}


def save_interactive(site: str, state: str, url: str | None = None) -> Path:
    """Open a visible browser at the site's login page; a person signs in; the cookies are saved for `state`."""
    from playwright.sync_api import sync_playwright
    from .crawl import UA
    f = AUTH_DIR / fs_name(site) / f"{state}.json"
    f.parent.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as pw:
        b = pw.chromium.launch(headless=False)
        ctx = b.new_context(user_agent=UA)
        page = ctx.new_page()
        page.goto(url or f"https://{site}/")
        input(f"Sign in to {site} as {state!r} in the browser window, then press Enter here… ")
        ctx.storage_state(path=str(f))
        b.close()
    return f
