"""Signed-in browser sessions: the user signs in once in a real window, and later runs start signed in.

What is kept is what the browser keeps (cookies and site storage), never a password. Each session is one file per site
and name under ``~/.compass/sessions`` (or ``COMPASS_SESSIONS_DIR``), and holds only what belongs to that site. Whoever
can read the file can use the account, so it stays on this machine and is never printed, traced or sent anywhere.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import secrets
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable
from urllib.parse import unquote, urlsplit

from atlas.compass.pageweb import registrable
from compass.actions import site_of

_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,39}")
_SIGN_IN = re.compile(r"(?:^|[/._-])(?:log-?in|log_in|sign-?in|sign_in|signon|sso|authenticate|oauth2?|sessions?/new)(?:[/._-]|$)", re.I)
_EXPIRED_TEXT = re.compile(
    r"\b(?:session (?:has )?expired|please sign in again|please log in again|sign in to continue|"
    r"log in to continue|re-?authenticate|two-factor authentication|enter (?:your )?(?:verification|mfa|2fa) code)\b",
    re.I,
)
_ACCOUNT_BANNER = re.compile(
    r"(?:signed in as|logged in as|active account|account|user)\s*:\s*([A-Za-z0-9._%+-]+(?:@[A-Za-z0-9.-]+)?)",
    re.I,
)
_LOGIN_URL = re.compile(r"(?i)\b(https?)://([^\s/?#\"'<>]+)@([^\s/?#@\"'<>]+)")
_KEYS = re.compile(r"token|auth|session|user|jwt", re.I)


def split_login(url: str, task: str = "") -> tuple[str, str, dict[str, str] | None]:
    """The address and the task without the ``name:password@`` an address may start with, and that sign-in for the browser.

    It is for the address's own site only, and it is used for the run and then gone: never saved, traced or shown to a model."""
    found = _LOGIN_URL.match(url) or _LOGIN_URL.search(task)
    login = None
    if found:
        scheme, who, host = found.groups()
        name, _, password = who.partition(":")
        origin = urlsplit(f"{scheme}://{host}".lower())
        port = {("http", ":80"): "", ("https", ":443"): ""}.get((origin.scheme, origin.netloc[len(origin.hostname or ""):]))
        login = {"username": unquote(name), "password": unquote(password),
                 "origin": f"{origin.scheme}://{origin.hostname if port == '' else origin.netloc}"}
    clean = lambda text: _LOGIN_URL.sub(r"\1://\3", text)  # noqa: E731
    return clean(url), clean(task), login


def locked(tab) -> str:
    """Why nothing can be done on a page behind the browser's own sign-in box."""
    if getattr(tab.session._web, "basic", None):
        return "the site did not accept the user name and password in the start address"
    return "the site asks for a user name and password before it shows anything; the start address can hold them: https://name:password@site/"


class SessionError(ValueError):
    """There is no such session, or it cannot be used."""


@dataclass
class Session:
    site: str
    name: str
    state: dict[str, Any]
    account: str = ""

    @property
    def key(self) -> str:
        """Routes learned signed in are kept apart: the same address shows another page to another account."""
        return f"{self.site}#{self.name}"


def folder() -> Path:
    return Path(os.environ.get("COMPASS_SESSIONS_DIR") or Path.home() / ".compass" / "sessions")


def _file(site: str, name: str) -> Path:
    if not _NAME.fullmatch(name or ""):
        raise SessionError("a session name is 1 to 40 letters, digits, - or _")
    if not site:
        raise SessionError("a session needs the address of its site")
    return folder() / f"{re.sub(r'[^a-z0-9.-]', '_', site.lower())}--{name}.json"


def _of_site(host: str, site: str) -> bool:
    host = (host or "").lstrip(".").lower()
    return (registrable(host) or host) == site.partition(":")[0]


def only_site(state: dict[str, Any], site: str) -> dict[str, Any]:
    """The part of a browser's state that belongs to ``site``: signing in through another site leaves its cookies out."""
    return {"cookies": [c for c in state.get("cookies") or [] if _of_site(c.get("domain") or "", site)],
            "origins": [o for o in state.get("origins") or [] if _of_site(urlsplit(o.get("origin") or "").hostname or "", site)]}


def save(site: str, name: str, state: dict[str, Any], *, account: str = "") -> Path:
    path = _file(site, name)
    state = only_site(state, site)
    if not state["cookies"] and not state["origins"]:
        raise SessionError(f"nothing to keep: {site} stored no cookies or data in this browser")
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_suffix(f".{secrets.token_hex(4)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)  # nobody else may read it, not even for a moment
    payload: dict[str, Any] = {"site": site, "name": name, "saved_at": time.time(), "state": state}
    if account:
        payload["account"] = str(account).strip()
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f)
        os.replace(tmp, path)
    finally:
        with contextlib.suppress(OSError):
            tmp.unlink()
    return path


def load(site: str, name: str) -> Session:
    path = _file(site, name)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return Session(site, name, data["state"], account=str(data.get("account") or ""))
    except FileNotFoundError:
        have = [s["name"] for s in saved() if s["site"] == site]
        raise SessionError(f"no session {name!r} for {site}" + (f" (there is: {', '.join(have)})" if have else "")
                           + f"; the user can make one with: compass login https://{site} --as {name}") from None
    except (ValueError, KeyError, TypeError, OSError) as exc:
        raise SessionError(f"session {name!r} for {site} cannot be read ({type(exc).__name__}); sign in again") from None


def private_secrets(session: Session) -> list[str]:
    """Sensitive cookie/storage tokens from a private session that must never appear in traces or logs."""
    out: list[str] = []
    for c in (session.state or {}).get("cookies") or []:
        val = str(c.get("value") or "").strip()
        if len(val) >= 6:
            out.append(val)
    for o in (session.state or {}).get("origins") or []:
        for item in o.get("localStorage") or []:
            key = str(item.get("name") or "")
            val = str(item.get("value") or "").strip()
            if len(val) >= 6 and _KEYS.search(key):
                out.append(val)
    return list(dict.fromkeys(out))


_AUTH_SNAPSHOT_JS = """() => {
  const pw = [...document.querySelectorAll('input[type=password]')].some(el => {
    const r = el.getBoundingClientRect();
    const s = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none';
  });
  const el = document.querySelector('[data-account],[data-user-email],[data-username]');
  const domAccount = el ? (el.getAttribute('data-account') || el.getAttribute('data-user-email') || el.getAttribute('data-username') || '') : '';
  const body = document.body ? document.body.innerText : '';
  return { url: location.href, has_password: pw, dom_account: domAccount, body_head: body.slice(0, 6000) };
}"""


def _auth_snapshot(tab: Any) -> dict[str, Any]:
    return tab.on(lambda t: t.evaluate(_AUTH_SNAPSHOT_JS)) or {}


def check_session_health(
    tab: Any,
    session: Session | None,
    start_url: str,
    *,
    expected_account: str = "",
) -> tuple[str, str]:
    """Single-RPC check for wrong account or session expiry/sign-out.

    Returns ``("wrong_account", reason)``, ``("signed_out", reason)``, or ``("", "")``.
    """
    want = (expected_account or (session.account if session is not None else "")).strip()
    try:
        snap = _auth_snapshot(tab)
    except Exception:  # noqa: BLE001
        return "", ""
    body = str(snap.get("body_head") or "")
    if want:
        dom_acct = str(snap.get("dom_account") or "").strip()
        if dom_acct and dom_acct.casefold() != want.casefold():
            return "wrong_account", f"wrong account: expected {want!r}, page reports {dom_acct!r}"
        for m in _ACCOUNT_BANNER.finditer(body):
            found = m.group(1).strip()
            if found and found.casefold() != want.casefold():
                return "wrong_account", f"wrong account: expected {want!r}, page shows {found!r}"
    url = str(snap.get("url") or "")
    asked, now = urlsplit(start_url), urlsplit(url)
    if not _SIGN_IN.search(asked.path):
        same_page = (asked.hostname, asked.path.rstrip("/")) == (now.hostname, now.path.rstrip("/"))
        if not same_page and _SIGN_IN.search(now.path):
            return "signed_out", f"the site asks to sign in again ({now.hostname}{now.path})"
        if snap.get("has_password"):
            return "signed_out", f"the site asks to sign in again ({now.hostname}{now.path})"
        if _EXPIRED_TEXT.search(body[:4000]):
            return "signed_out", f"the session expired or requires re-authentication ({now.hostname}{now.path})"
    return "", ""


def account_mismatch(tab: Any, session: Session | None, *, expected_account: str = "") -> str:
    """Detect if the live page belongs to a different signed-in account than expected."""
    want = (expected_account or (session.account if session is not None else "")).strip()
    if not want:
        return ""
    try:
        snap = _auth_snapshot(tab)
        dom_acct = str(snap.get("dom_account") or "").strip()
        if dom_acct and dom_acct.casefold() != want.casefold():
            return f"wrong account: expected {want!r}, page reports {dom_acct!r}"
        for m in _ACCOUNT_BANNER.finditer(str(snap.get("body_head") or "")):
            found = m.group(1).strip()
            if found and found.casefold() != want.casefold():
                return f"wrong account: expected {want!r}, page shows {found!r}"
    except Exception:  # noqa: BLE001
        pass
    return ""


def saved() -> list[dict[str, Any]]:
    """Site, name, age, and optional account label of each session; never what is in it."""
    out = []
    for path in sorted(folder().glob("*--*.json")):
        with contextlib.suppress(ValueError, KeyError, TypeError, OSError):
            data = json.loads(path.read_text(encoding="utf-8"))
            out.append({
                "site": data["site"],
                "name": data["name"],
                "saved_at": data["saved_at"],
                "account": str(data.get("account") or ""),
            })
    return out


def forget(site: str, name: str) -> bool:
    try:
        _file(site, name).unlink()
        return True
    except FileNotFoundError:
        return False


def still_in(old: dict[str, Any], new: dict[str, Any]) -> bool:
    """Does the browser still hold what kept the user signed in? Signing out drops it, and must not be saved."""
    def held(state: dict) -> set:
        now = time.time()
        cookies = {("c", c["name"], c.get("domain")) for c in state.get("cookies") or []
                   if c.get("httpOnly") and not 0 < (c.get("expires") or -1) < now}
        return cookies | {("s", o.get("origin"), x.get("name")) for o in state.get("origins") or []
                          for x in o.get("localStorage") or [] if _KEYS.search(x.get("name") or "")}
    return held(old) <= held(new)


def browser_state(context: Any) -> dict[str, Any]:
    try:
        return context.storage_state(indexed_db=True)
    except TypeError:  # an older Playwright
        return context.storage_state()


def refresh(session: Session, tab: Any) -> None:
    """Keep what the site renewed during a run. Many sites swap the token on use and refuse the old one afterwards."""
    with contextlib.suppress(Exception):
        new = only_site(tab.on(lambda t: browser_state(t.context)), session.site)
        if new != session.state and still_in(session.state, new) and _file(session.site, session.name).exists():
            save(session.site, session.name, new, account=session.account)


def signed_out(tab: Any, start_url: str) -> str:
    """Why the page now open shows that the session has ended, or nothing.

    Detects both sign-in redirects AND same-URL session expiry / MFA / password gates in one RPC.
    """
    try:
        snap = _auth_snapshot(tab)
        url = str(snap.get("url") or "")
        asked, now = urlsplit(start_url), urlsplit(url)
        if _SIGN_IN.search(asked.path):
            return ""
        same_page = (asked.hostname, asked.path.rstrip("/")) == (now.hostname, now.path.rstrip("/"))
        if not same_page and _SIGN_IN.search(now.path):
            return f"the site asks to sign in again ({now.hostname}{now.path})"
        if snap.get("has_password"):
            return f"the site asks to sign in again ({now.hostname}{now.path})"
        if _EXPIRED_TEXT.search(str(snap.get("body_head") or "")[:4000]):
            return f"the session expired or requires re-authentication ({now.hostname}{now.path})"
    except Exception:  # noqa: BLE001 - the page is gone: something else will say so
        pass
    return ""


def ended(session: Session, why: str) -> str:
    return (f"SIGNED_OUT: {why}. The session {session.name!r} has ended; the user can renew it with: "
            f"compass login https://{session.site} --as {session.name}")


def sign_in(
    url: str,
    name: str = "default",
    *,
    wait: Callable[[], Any],
    headless: bool = False,
    account: str = "",
) -> Path:
    """Open a window at ``url``, let the user sign in there, and keep the session once ``wait()`` returns."""
    from playwright.sync_api import sync_playwright

    site = site_of(url)
    _file(site, name)  # a bad name is refused before anyone signs in
    done = threading.Event()
    failed: list[BaseException] = []

    def waiting() -> None:
        try:
            wait()
        except BaseException as exc:  # noqa: BLE001 - told to the caller below
            failed.append(exc)
        done.set()

    with sync_playwright() as p:
        browser = None
        for kind in ([{}] if headless else [{"channel": "chrome"}, {"channel": "msedge"}, {}]):  # the user's own kind first
            try:
                browser = p.chromium.launch(headless=headless, **kind)
                break
            except Exception as exc:  # noqa: BLE001
                error = exc
        if browser is None:
            raise SessionError(f"no browser window could be opened: {str(error)[:200]}")
        context = browser.new_context()
        context.new_page().goto(url, wait_until="domcontentloaded")
        threading.Thread(target=waiting, daemon=True).start()
        while not done.is_set():
            try:
                context.pages[-1].wait_for_timeout(200)
            except Exception:  # noqa: BLE001
                if not browser.is_connected() or not context.pages:
                    raise SessionError("the window was closed before the session was kept; leave it open until then") from None
        if failed:
            raise SessionError("cancelled; nothing was kept")
        state = browser_state(context)
        browser.close()
    return save(site, name, state, account=account)
