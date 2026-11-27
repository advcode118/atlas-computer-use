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


_WINDOWS_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)),
                     *(f"LPT{i}" for i in range(1, 10))}


def _encode_component(value: str) -> str:
    """One validated auth key component as a case-safe Windows file-name component.

    Lowercase letters, digits and the ordinary `. _ - @` characters stay readable. Uppercase ASCII letters are
    percent-encoded even though Windows allows them, so `Member` and `member` can never collide on a
    case-insensitive filesystem; every other unsafe or non-ASCII character is UTF-8 percent-encoded."""
    stem = value.split(".", 1)[0].upper() if isinstance(value, str) else ""
    if (not isinstance(value, str) or not value or value in (".", "..") or "/" in value or "\\" in value
            or value.endswith((".", " ")) or stem in _WINDOWS_RESERVED or SEP in value):
        raise ValueError(f"unsafe auth filesystem component: {value!r}")
    out = []
    for ch in value:
        if "A" <= ch <= "Z":
            out.append(f"%{ord(ch):02X}")
        elif ch.isascii() and ("a" <= ch <= "z" or ch.isdigit() or ch in "._-@"):
            out.append(ch)
        else:
            out.extend(f"%{b:02X}" for b in ch.encode("utf-8"))
    return "".join(out)


def fs_name(value: str) -> str:
    """A reversible filesystem-safe name for a site or signed-in site#state key.

    Ordinary lowercase domains and state names (`member`, `alice@provider`) are unchanged; hosts with ports and
    other unsafe characters are encoded. Empty names, `.`/`..`, path separators, trailing dots/spaces and Windows
    device names are rejected rather than silently mapped onto another path."""
    if not isinstance(value, str) or not value or value.count(SEP) > 1:
        raise ValueError(f"unsafe auth filesystem key: {value!r}")
    return SEP.join(_encode_component(part) for part in value.split(SEP))


def _strictly_inside(root: Path, candidate: Path) -> Path:
    """Resolve candidate and require it to be strictly inside root (including through any existing symlinks)."""
    try:
        root_resolved = Path(root).resolve(strict=False)
        resolved = Path(candidate).resolve(strict=False)
    except (OSError, RuntimeError) as e:
        raise ValueError(f"unsafe auth path root: {root!r}") from e
    try:
        resolved.relative_to(root_resolved)
    except ValueError as e:
        raise ValueError(f"auth path escapes its root: {candidate!r}") from e
    if resolved == root_resolved:
        raise ValueError(f"auth path is its root: {candidate!r}")
    return resolved


def confined_path(root: Path, *parts: str) -> Path:
    """A path below root that is still strictly inside root after resolving any existing symlinks."""
    return _strictly_inside(Path(root), Path(root).joinpath(*parts))


def auth_file(site: str, state: str) -> Path:
    """The storage-state file for a validated (site, state), confined strictly inside AUTH_DIR."""
    return confined_path(AUTH_DIR, _encode_component(site), f"{_encode_component(state)}.json")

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
    """Playwright storage state for a validated (site, state); None for anon.

    Raises ValueError for unsafe names and LookupError if a signed-in state has no sign-in."""
    f = auth_file(site, state)  # validates even for anon: bad names must never become path components
    if state == ANON:
        return None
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
def state_file_snapshot(key: str):
    """(temporary state path, exact storage-state snapshot) for one browser use, deleted afterwards."""
    with state_file(key) as path:
        if path is None:
            yield None, None
            return
        yield path, json.loads(Path(path).read_text(encoding="utf-8"))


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


def login_url(url) -> bool:
    """Whether a URL's path or query is a login/auth URL. The hostname is never matched: `auth.example`
    is a perfectly good host for ordinary signed-in pages."""
    try:
        parts = urllib.parse.urlsplit(str(url or ""))
    except (TypeError, ValueError):
        return False
    target = parts.path or "/"
    if parts.query:
        target += "?" + parts.query
    return bool(LOGIN_URL.search(target))


def logged_out(page, requested: str | None = None) -> bool:
    """Signed-out signal. With `requested`: we asked for a non-login URL and were sent to a login URL (the usual
    expiry redirect; a password box alone is not enough, a "change password" page has one too). Without it (checking
    a page that should be signed in, e.g. the map's base URL): a login URL or a visible password box."""
    try:
        at_login = login_url(page.url)
        if requested is not None:
            return at_login and not login_url(requested)
        return at_login or bool(page.evaluate(LOGGED_OUT_JS))
    except Exception:
        return False


def expired_run(res: dict, key: str | None) -> bool:
    """Whether a signed-in script result is an expired session, not ordinary script drift.

    New scripts report main-frame document statuses/URLs and a password-login-wall flag. A login URL anywhere in
    the main-frame redirect chain is enough on its own: a signed-in script has no legitimate reason to pass through
    one. When the runtime explicitly says `auth_wall` is false, that fresh evidence is authoritative; the loose
    legacy text/control fallback is only for older scripts that do not report the key at all."""
    if not is_signed_in(key):
        return False
    if res.get("saw_auth_expiry"):
        return True
    statuses = res.get("document_statuses") or []
    if not isinstance(statuses, (list, tuple)):
        statuses = []
    if any(s in (401, 403) for s in statuses) or res.get("final_status") in (401, 403):
        return True
    doc_urls = res.get("document_urls") or res.get("doc_urls") or []
    if isinstance(doc_urls, str):
        doc_urls = [doc_urls]
    if not isinstance(doc_urls, (list, tuple)):
        doc_urls = []
    if login_url(res.get("final_url")) or any(login_url(u) for u in doc_urls):
        return True
    if "auth_wall" in res:
        return bool(res.get("auth_wall"))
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


_MIN_SECRET_VALUE_LEN = 8
# Short, common values are page vocabulary, not secrets: exact-match redaction must never turn a consent cookie
# or language preference into [REDACTED] all over otherwise legitimate evidence and answers.
_COMMON_NONSECRET_VALUES = {"true", "false", "null", "none", "accepted", "english"}


def _secret_value(value: str) -> bool:
    return len(value) >= _MIN_SECRET_VALUE_LEN and value.casefold() not in _COMMON_NONSECRET_VALUES


def secret_values_from_state(st: dict | None) -> list[str]:
    """Cookie and localStorage values in one already-loaded storage-state snapshot."""
    values = []

    def walk(x):
        if isinstance(x, dict):
            for k, v in x.items():
                if k == "value" and isinstance(v, str) and _secret_value(v):
                    values.append(v)
                else:
                    walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)

    walk((st or {}).get("cookies"))
    walk((st or {}).get("origins"))
    return sorted(set(values), key=len, reverse=True)


def secret_values(key: str | None) -> list[str]:
    """Cookie and localStorage values belonging to a signed-in key (never raising; [] for anon/missing).

    Only exact values of at least eight characters are redaction secrets, excluding common boolean/language
    literals. Shorter or generic values are far too collision-prone to redact from ordinary page text."""
    if not is_signed_in(key):
        return []
    try:
        st = storage_state(*split(key))
    except Exception:
        return []
    return secret_values_from_state(st)


def contains_secret(value, secrets=()) -> bool:
    """Whether an exact session value appears anywhere in JSON-like data."""
    if isinstance(value, str):
        return any(bool(secret) and secret in value for secret in secrets or ())
    if isinstance(value, dict):
        return any(contains_secret(k, secrets) or contains_secret(v, secrets) for k, v in value.items())
    if isinstance(value, (list, tuple)):
        return any(contains_secret(v, secrets) for v in value)
    return False


def redact_exact_text(text, secrets=()):
    """Replace only exact session values in a string (never generic keyword-shaped text)."""
    if not isinstance(text, str):
        return text
    out = text
    for v in secrets or ():
        if v:
            out = out.replace(v, REDACTED)
    return out


def redact_exact_data(value, secrets=()):
    """Recursively replace only exact session values in JSON-like data."""
    if isinstance(value, str):
        return redact_exact_text(value, secrets)
    if isinstance(value, dict):
        return {(redact_exact_text(k, secrets) if isinstance(k, str) else k): redact_exact_data(v, secrets)
                for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact_exact_data(v, secrets) for v in value]
    return value


def redact_text(text, secrets=()):
    """Replace exact session values and common Authorization/cookie/password serialisations in a string."""
    if not isinstance(text, str):
        return text
    out = redact_exact_text(text, secrets)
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
    f = auth_file(site, state)  # validate before touching the browser or filesystem
    from playwright.sync_api import sync_playwright
    from .crawl import UA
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
