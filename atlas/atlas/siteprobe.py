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
BODY_LIMIT = 20000


def _challenge_evidence(title: str = "", body: str = "") -> str:
    """The bounded title/body marker that made this look like a challenge, or empty."""
    for text in (title or "", (body or "")[:BODY_LIMIT]):
        m = CHALLENGE.search(text)
        if m:
            start = max(0, m.start() - 35)
            return " ".join(text[start:m.end() + 35].split())[:140]
    return ""


def verdict(status: int | None, title: str = "", error: str = "", body: str = "") -> str:
    """ok | site_down | bot_challenge | refused | unreachable, from status plus bounded title/body evidence."""
    if status is None:
        return "unreachable" if error else "ok"
    if status >= 500:
        return "site_down"
    if CHALLENGE.search(title or "") or CHALLENGE.search((body or "")[:BODY_LIMIT]):
        return "bot_challenge"
    if status in (401, 403, 429):
        return "refused"  # may only refuse plain clients (a browser can still get in): not counted as external
    return "ok"


def _title(html: str) -> str:
    m = re.search(r"(?is)<title[^>]*>(.*?)</title>", html or "")
    return " ".join(m.group(1).split())[:200] if m else ""


def external_detail(p: dict, stage: str = "probe") -> dict | None:
    """Structured form of external_reason; None when the probe is not an external site condition."""
    if p.get("verdict") in (None, "ok", "refused"):
        return None
    evidence = p.get("evidence") or p.get("title") or p.get("error") or ""
    return {"kind": p.get("verdict"), "status": p.get("status"), "url": p.get("url"),
            "stage": stage, "evidence": evidence[:200]}


def probe(url: str, timeout: float = 10.0, fetch=None) -> dict:
    """{"url", "status", "title", "verdict", "error"}; cached per URL for TTL_S (one probe per site per burst)."""
    now = time.time()
    with _LOCK:
        hit = _CACHE.get(url)
        if hit and now - hit[0] < TTL_S:
            return hit[1]
    status, title, error, body = None, "", "", ""
    try:
        if fetch is None:
            import httpx
            r = httpx.get(url, timeout=timeout, follow_redirects=True)
            status, body = r.status_code, r.text[:BODY_LIMIT]
        else:
            status, body = fetch(url)
            body = (body or "")[:BODY_LIMIT]
        title = _title(body)
    except Exception as e:  # noqa: BLE001 - DNS, TLS, timeout: the site is not reachable from here
        error = f"{type(e).__name__}: {str(e)[:160]}"
    evidence = _challenge_evidence(title, body) or title or error
    out = {"url": url, "status": status, "title": title, "verdict": verdict(status, title, error, body),
           "error": error, "evidence": evidence}
    detail = external_detail(out, stage="probe")
    if detail:
        out["external_detail"] = detail
    with _LOCK:
        _CACHE[url] = (now, out)
    return out


def external_reason(p: dict) -> str | None:
    """A short reason when the probe shows the failure is the site's, else None."""
    if p["verdict"] in ("ok", "refused"):
        return None
    detail = f"HTTP {p['status']}" if p["status"] is not None else p["error"]
    return f"{p['verdict']}: {detail}" + (f" ({p['title']!r})" if p["title"] else "")
