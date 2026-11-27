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
import ipaddress
import json
import os
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
AUTH_DIR = Path(os.environ.get("ATLAS_AUTH_DIR", ROOT / "data" / "auth"))
ANON = "anon"
SEP = "#"

# Signed-in crawls may read account pages, but never follow these.
LOGGED_IN_DENY = (r"(?i)(log-?out|sign-?out|log_out|sign_out|logoff|/log-?in\b|/sign-?in\b|/login|/signin|/delete|/remove|/destroy|deactivate|"
                  r"unsubscribe|/cancel|revoke|disconnect|close-?account|/reset|confirm|"
                  r"[?&](action|do|op)=(delete|remove|logout|edit))|"
                  r"\.(pdf|zip|gz|tgz|tar|exe|dmg|msi|deb|rpm|jpg|jpeg|png|gif|svg|webp|mp4|mp3|css|js|xml|json|txt)(\?|$)|^mailto:")
LOGIN_URL = re.compile(r"(?i)/(log-?in|sign-?in|signin|login|auth|sso)(/|$|\?|\.)")

_STATE_RE = re.compile(r"^[A-Za-z0-9._-]+(?:@[A-Za-z0-9._-]+)?$")
_HOST_LABEL_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$")
_WINDOWS_RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)),
                     *(f"lpt{i}" for i in range(1, 10))}


def _port(port_text: str) -> int:
    if not port_text.isdigit():
        raise ValueError("port must be numeric")
    port = int(port_text)
    if not 1 <= port <= 65535:
        raise ValueError("port outside 1..65535")
    return port


def _valid_dns_host(host: str) -> bool:
    if not host or len(host) > 253 or host.startswith(".") or host.endswith("."):
        return False
    labels = host.split(".")
    return all(_HOST_LABEL_RE.fullmatch(label) for label in labels)


def parse_authority(site: str) -> tuple[str, int | None]:
    """Parse a network authority as DNS host, IPv4, or bracketed IPv6, with an optional port."""
    if not isinstance(site, str) or not site or any(ch in site for ch in "/\\?#@%") or any(ch.isspace() for ch in site):
        raise ValueError(f"unsafe auth site: {site!r}")
    port = None
    if site.startswith("["):
        end = site.find("]")
        if end <= 1:
            raise ValueError(f"unsafe auth site: {site!r}")
        host_text, rest = site[1:end], site[end + 1:]
        if rest:
            if not rest.startswith(":"):
                raise ValueError(f"unsafe auth site: {site!r}")
            port = _port(rest[1:])
        try:
            host = ipaddress.IPv6Address(host_text).compressed
        except ValueError as e:
            raise ValueError(f"unsafe auth site: {site!r}") from e
        return host, port

    if "[" in site or "]" in site or site.count(":") > 1:
        raise ValueError(f"unsafe auth site: {site!r}")
    host = site
    if ":" in site:
        host, port_text = site.rsplit(":", 1)
        port = _port(port_text)
    if not host:
        raise ValueError(f"unsafe auth site: {site!r}")
    if re.fullmatch(r"[0-9.]+", host):
        try:
            return ipaddress.IPv4Address(host).compressed, port
        except ValueError as e:
            raise ValueError(f"unsafe auth site: {site!r}") from e
    if not _valid_dns_host(host):
        raise ValueError(f"unsafe auth site: {site!r}")
    return host.lower(), port


def validate_state(state: str) -> None:
    """Reject state names that are not safe single file-name components."""
    if not isinstance(state, str) or not _STATE_RE.fullmatch(state) or state in (".", ".."):
        raise ValueError(f"unsafe auth state: {state!r}")


def validate_site(site: str) -> None:
    """Reject site names that are not valid network authorities."""
    parse_authority(site)


def encode_component(value: str) -> str:
    """Encode one validated auth key component as a Windows-safe file-name component."""
    out = []
    for i, ch in enumerate(value):
        trailing_dot = ch == "." and i == len(value) - 1
        if not trailing_dot and (ch.isascii() and (ch.isalnum() or ch in "._-@")):
            out.append(ch)
        else:
            out.append(f"%{ord(ch):02X}")
    encoded = "".join(out)
    stem = encoded.split(".", 1)[0].lower()
    if not encoded or encoded in (".", "..") or stem in _WINDOWS_RESERVED:
        raise ValueError(f"unsafe filesystem component: {value!r}")
    return encoded


def _ensure_inside(root: Path, candidate: Path) -> None:
    try:
        root_resolved = Path(root).resolve(strict=False)
        candidate_resolved = Path(candidate).resolve(strict=False)
    except (OSError, RuntimeError) as e:
        raise ValueError(f"unsafe auth path root: {root!r}") from e
    try:
        candidate_resolved.relative_to(root_resolved)
    except ValueError as e:
        raise ValueError(f"auth path escapes its root: {candidate!r}") from e
    if candidate_resolved == root_resolved:
        raise ValueError(f"auth path is its root: {candidate!r}")


def validate_path_parts(site: str, state: str) -> None:
    validate_site(site)
    validate_state(state)
    encode_component(site)
    encode_component(state)


def auth_file(site: str, state: str) -> Path:
    """The encoded storage-state path, verified to stay inside AUTH_DIR."""
    validate_path_parts(site, state)
    f = AUTH_DIR / encode_component(site) / f"{encode_component(state)}.json"
    _ensure_inside(AUTH_DIR, f)
    return f


def export_dir(root: Path, key: str) -> Path:
    """The encoded export directory for a map key, verified to stay strictly inside root."""
    site, state = split(key)
    name = encode_component(site)
    if SEP in key:
        name += SEP + encode_component(state)
    directory = Path(root) / name
    _ensure_inside(Path(root), directory)
    return directory

LOGGED_OUT_JS = r"""() => {
  const vis = (e) => { const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
  return [...document.querySelectorAll("input[type=password]")].some(vis);
}"""


def keyed(site: str, state: str | None) -> str:
    validate_site(site)
    if state is None or state == ANON:
        return site
    validate_state(state)
    return f"{site}{SEP}{state}"


def split(key: str) -> tuple[str, str]:
    if not isinstance(key, str) or not key:
        raise ValueError(f"unsafe auth key: {key!r}")
    site, sep, state = key.partition(SEP)
    if not sep:
        state = ANON
    elif not state:
        raise ValueError(f"empty auth state in key: {key!r}")
    validate_site(site)
    validate_state(state)
    return site, state


def _spider_cookies(site: str, state: str) -> dict | None:
    db, key = os.environ.get("SPIDER_SESSION_DB"), os.environ.get("SPIDER_SESSION_KEY")
    if "@" not in state or not db or not key:
        return None
    src = ROOT.parent / "spider" / "src"
    if str(src) not in sys.path:
        sys.path.append(str(src))
    from spider.store.sessions import EncryptedSessionStore  # AGPL code, merged under spider/
    from .sites import registrable
    host, _port = parse_authority(site)  # cookie domain matching must never see a :port suffix
    try:
        ip = ipaddress.ip_address(host)
        cookie_host = host
        browser_domain = f"[{ip.compressed}]" if ip.version == 6 else "." + cookie_host
    except ValueError:
        cookie_host = registrable(host)
        browser_domain = "." + cookie_host
    user, provider = state.split("@", 1)
    store = EncryptedSessionStore(db, key)
    try:
        jar = store.get(user, cookie_host, provider) or store.get(user, host, provider)
    finally:
        store.close()
    if not jar:
        return None
    return {"cookies": [{"name": k, "value": v, "domain": browser_domain, "path": "/", "secure": True, "httpOnly": True,
                         "sameSite": "Lax"} for k, v in jar.items()], "origins": []}


def storage_state(site: str, state: str) -> dict | None:
    """Playwright storage state for (site, state); None for anon. Raises if a signed-in state has no sign-in."""
    validate_path_parts(site, state)
    if state == ANON:
        return None
    f = auth_file(site, state)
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


def state_config(cfg: dict) -> dict:
    """Crawl config for a signed-in state: account pages allowed, logout/destructive links never followed."""
    return {**cfg, "deny": LOGGED_IN_DENY, "signed_in": True}


def save_interactive(site: str, state: str, url: str | None = None) -> Path:
    """Open a visible browser at the site's login page; a person signs in; the cookies are saved for `state`."""
    validate_path_parts(site, state)
    from playwright.sync_api import sync_playwright
    from .crawl import UA
    f = auth_file(site, state)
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
