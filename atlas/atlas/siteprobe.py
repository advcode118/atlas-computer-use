"""Is the site itself up and open to us? One plain GET, no model, no bypass.

Used to tell OUR failures from the site's: a server error (5xx, Cloudflare 52x) or a bot challenge / block page is
the site's state, not something a better script can fix. Callers stop repairing on it, and benchmarks count such
rows as external instead of as Atlas failures. The probe sends an ordinary request (no stealth headers): if the site
refuses it, that refusal is the answer.
"""
from __future__ import annotations

import ipaddress
import os
import re
import socket
import threading
import time
from urllib.parse import urljoin, urlparse

CHALLENGE = re.compile(r"(?i)just a moment|robot challenge|attention required|access denied|are you a robot|"
                       r"checking your browser|verify you are human|captcha|ddos protection|request blocked")
_CACHE: dict[str, tuple[float, dict]] = {}
_LOCK = threading.Lock()
TTL_S = 120.0
MAX_BODY_BYTES = 64 * 1024
MAX_CACHE = 512
MAX_REDIRECTS = 5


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


def _ip_blocked(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return bool(ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_unspecified or
                ip.is_multicast or ip.is_reserved)


def _url_error(url: str) -> str | None:
    """None when the URL is safe to request; otherwise a short validation error."""
    try:
        p = urlparse(url)
    except ValueError as e:
        return f"invalid_url: {e}"
    if p.scheme not in ("http", "https"):
        return "invalid_url: scheme must be http or https"
    host = p.hostname
    if not host:
        return "invalid_url: missing host"
    if os.environ.get("ATLAS_ALLOW_PRIVATE") == "1":
        return None
    try:
        ip = ipaddress.ip_address(host.strip("[]"))
        ips = [ip]
    except ValueError:
        ips = []
        try:
            infos = socket.getaddrinfo(host, p.port, type=socket.SOCK_STREAM)
            for info in infos:
                try:
                    ip = ipaddress.ip_address(info[4][0])
                except ValueError:
                    continue
                if ip not in ips:
                    ips.append(ip)
        except OSError:
            ips = []  # DNS failure is reported by the fetch itself; tests may inject fetch without DNS
    if any(_ip_blocked(ip) for ip in ips):
        return "blocked_private_address"
    return None


def _read_capped_response(resp) -> bytes:
    chunks, total = [], 0
    for chunk in resp.iter_bytes(8192):
        room = MAX_BODY_BYTES - total
        if room <= 0:
            break
        part = chunk[:room]
        chunks.append(part)
        total += len(part)
        if len(chunk) > room:
            break
    return b"".join(chunks)


def _fetch_capped(url: str, timeout: float) -> tuple[int, str]:
    """GET with manual redirect validation and at most MAX_BODY_BYTES read from the final response."""
    import httpx
    current = url
    with httpx.Client(follow_redirects=False, timeout=timeout) as client:
        for _ in range(MAX_REDIRECTS + 1):
            err = _url_error(current)
            if err:
                raise ValueError(err)
            with client.stream("GET", current) as r:
                if r.is_redirect and r.headers.get("location"):
                    current = urljoin(str(r.url), r.headers["location"])
                    continue
                body = _read_capped_response(r)
                encoding = r.encoding or "utf-8"
                return r.status_code, body.decode(encoding, "replace")
    raise RuntimeError("too many redirects")


def _cache_set(url: str, now: float, out: dict) -> None:
    with _LOCK:
        if len(_CACHE) >= MAX_CACHE and url not in _CACHE:
            oldest = min(_CACHE, key=lambda u: _CACHE[u][0])
            del _CACHE[oldest]
        _CACHE[url] = (now, out)


def probe(url: str, timeout: float = 10.0, fetch=None) -> dict:
    """{"url", "status", "title", "verdict", "error"}; cached per URL for TTL_S (one probe per site per burst)."""
    now = time.time()
    with _LOCK:
        hit = _CACHE.get(url)
        if hit and now - hit[0] < TTL_S:
            return hit[1]
    status, title, error = None, "", ""
    error = _url_error(url) or ""
    if not error:
        try:
            if fetch is None:
                status, body = _fetch_capped(url, timeout)
            else:
                status, body = fetch(url)
                if isinstance(body, bytes):
                    body = body[:MAX_BODY_BYTES].decode("utf-8", "replace")
                else:
                    body = str(body)[:MAX_BODY_BYTES]
            title = _title(body)
        except Exception as e:  # noqa: BLE001 - DNS, TLS, timeout: the site is not reachable from here
            error = f"{type(e).__name__}: {str(e)[:160]}"
    out = {"url": url, "status": status, "title": title, "verdict": verdict(status, title, error), "error": error}
    _cache_set(url, now, out)
    return out


def external_reason(p: dict) -> str | None:
    """A short reason when the probe shows the failure is the site's, else None."""
    if p["verdict"] in ("ok", "refused"):
        return None
    detail = f"HTTP {p['status']}" if p["status"] is not None else p["error"]
    return f"{p['verdict']}: {detail}" + (f" ({p['title']!r})" if p["title"] else "")
