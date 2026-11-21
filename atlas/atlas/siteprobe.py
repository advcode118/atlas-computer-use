"""Is the site itself up and open to us? One plain GET, no model, no bypass.

Used to tell OUR failures from the site's: a server error (5xx, Cloudflare 52x) or a bot challenge / block page is
the site's state, not something a better script can fix. Callers stop repairing on it, and benchmarks count such
rows as external instead of as Atlas failures. The probe sends an ordinary request (no stealth headers): if the site
refuses it, that refusal is the answer.
"""
from __future__ import annotations

import re
import threading
import time

CHALLENGE = re.compile(r"(?i)just a moment|robot challenge|attention required|access denied|are you a robot|"
                       r"checking your browser|verify you are human|captcha|ddos protection|request blocked")
_CACHE: dict[str, tuple[float, dict]] = {}
_LOCK = threading.Lock()
TTL_S = 120.0


def verdict(status: int | None, title: str = "", error: str = "") -> str:
    """ok | site_down | bot_challenge | refused | unreachable, from a status code and the page title."""
    if status is None:
        return "unreachable" if error else "ok"
    if status >= 500:
        return "site_down"
    if CHALLENGE.search(title or ""):
        return "bot_challenge"
    if status in (401, 403, 429):
        return "refused"  # may only refuse plain clients (a browser can still get in): not counted as external
    return "ok"


def _title(html: str) -> str:
    m = re.search(r"(?is)<title[^>]*>(.*?)</title>", html or "")
    return " ".join(m.group(1).split())[:200] if m else ""


def probe(url: str, timeout: float = 10.0, fetch=None) -> dict:
    """{"url", "status", "title", "verdict", "error"}; cached per URL for TTL_S (one probe per site per burst)."""
    now = time.time()
    with _LOCK:
        hit = _CACHE.get(url)
        if hit and now - hit[0] < TTL_S:
            return hit[1]
    status, title, error = None, "", ""
    try:
        if fetch is None:
            import httpx
            r = httpx.get(url, timeout=timeout, follow_redirects=True)
            status, body = r.status_code, r.text[:20000]
        else:
            status, body = fetch(url)
        title = _title(body)
    except Exception as e:  # noqa: BLE001 - DNS, TLS, timeout: the site is not reachable from here
        error = f"{type(e).__name__}: {str(e)[:160]}"
    out = {"url": url, "status": status, "title": title, "verdict": verdict(status, title, error), "error": error}
    with _LOCK:
        _CACHE[url] = (now, out)
    return out


def external_reason(p: dict) -> str | None:
    """A short reason when the probe shows the failure is the site's, else None."""
    if p["verdict"] in ("ok", "refused"):
        return None
    detail = f"HTTP {p['status']}" if p["status"] is not None else p["error"]
    return f"{p['verdict']}: {detail}" + (f" ({p['title']!r})" if p["title"] else "")
