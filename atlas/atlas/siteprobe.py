"""Is the site itself up and open to us? One plain GET, no model, no bypass.

Used to tell OUR failures from the site's: a server error (5xx, Cloudflare 52x) or a bot challenge / block page is
the site's state, not something a better script can fix. Callers stop repairing on it, and benchmarks count such
rows as external instead of as Atlas failures. The probe sends an ordinary request (no stealth headers): if the site
refuses it, that refusal is the answer.
"""
from __future__ import annotations

import contextlib
import inspect
import ipaddress
import os
import re
import socket
import threading
import time
from urllib.parse import urljoin, urlparse, urlunparse

import httpx

_HTTPX_GET = httpx.get
_HTTPX_STREAM = httpx.stream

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


def _host_ips(host: str, port: int | None = None) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    host = (host or "").strip("[]").split("%", 1)[0]
    try:
        return [ipaddress.ip_address(host)]
    except ValueError:
        pass
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError:
        return []
    ips = []
    for info in infos:
        try:
            ip = ipaddress.ip_address(info[4][0])
        except ValueError:
            continue
        if ip not in ips:
            ips.append(ip)
    return ips


def _checked_url(url: str):
    try:
        p = urlparse(url)
        port = p.port
    except ValueError as e:
        return None, [], f"invalid_url: {e}"
    if p.scheme not in ("http", "https"):
        return None, [], "invalid_url: scheme must be http or https"
    host = p.hostname
    if not host:
        return None, [], "invalid_url: missing host"
    ips = _host_ips(host, port)
    if not ips:
        return None, [], "dns_resolution_failed"
    if os.environ.get("ATLAS_ALLOW_PRIVATE") != "1" and any(_ip_blocked(ip) for ip in ips):
        return None, [], "blocked_private_address"
    return p, ips, None


def _url_error(url: str) -> str | None:
    """None when the URL is safe to request; otherwise a short validation error."""
    return _checked_url(url)[2]


def _syntax_url_error(url: str) -> str | None:
    try:
        p = urlparse(url)
    except ValueError as e:
        return f"invalid_url: {e}"
    if p.scheme not in ("http", "https"):
        return "invalid_url: scheme must be http or https"
    if not p.hostname:
        return "invalid_url: missing host"
    if os.environ.get("ATLAS_ALLOW_PRIVATE") != "1":
        try:
            ip = ipaddress.ip_address(p.hostname.strip("[]"))
        except ValueError:
            return None
        if _ip_blocked(ip):
            return "blocked_private_address"
    return None


def _pinned_target(url: str):
    """Validated URL rewritten to the resolved address, with Host/SNI still naming the original host."""
    p, ips, err = _checked_url(url)
    if err:
        raise ValueError(err)
    ip = ips[0]
    host = p.hostname or ""
    ip_text = f"[{ip}]" if ip.version == 6 else str(ip)
    netloc = ip_text + (f":{p.port}" if p.port else "")
    pinned = urlunparse((p.scheme, netloc, p.path, p.params, p.query, ""))
    default_port = 443 if p.scheme == "https" else 80
    host_header = host if not p.port or p.port == default_port else f"{host}:{p.port}"
    try:
        literal_ip = ipaddress.ip_address(host.strip("[]").split("%", 1)[0])
    except ValueError:
        literal_ip = None
    if literal_ip and literal_ip.version == 6:
        host_header = f"[{host.strip('[]')}]" + (f":{p.port}" if p.port and p.port != default_port else "")
    headers = {"Host": host_header}
    extensions = {"sni_hostname": host} if p.scheme == "https" else {}
    return pinned, headers, extensions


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


def _supported_kwargs(fn, kwargs: dict) -> dict:
    try:
        params = inspect.signature(fn).parameters.values()
    except (TypeError, ValueError):
        return kwargs
    if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params):
        return kwargs
    names = {p.name for p in params}
    return {k: v for k, v in kwargs.items() if k in names}


def _as_context(obj):
    return obj if hasattr(obj, "__enter__") else contextlib.nullcontext(obj)


def _stream_request(client, url: str, headers: dict, extensions: dict, timeout: float):
    kwargs = {"headers": headers, "timeout": timeout, "follow_redirects": False, "extensions": extensions}
    if httpx.get is not _HTTPX_GET:
        return _as_context(httpx.get(url, **_supported_kwargs(httpx.get, kwargs)))
    if httpx.stream is not _HTTPX_STREAM:
        return _as_context(httpx.stream("GET", url, **_supported_kwargs(httpx.stream, kwargs)))
    return _as_context(client.stream("GET", url, **_supported_kwargs(client.stream, kwargs)))


def _fetch_capped(url: str, timeout: float) -> tuple[int, str]:
    """GET with manual redirect validation and at most MAX_BODY_BYTES read from the final response."""
    current = url
    with httpx.Client(follow_redirects=False, timeout=timeout) as client:
        for _ in range(MAX_REDIRECTS + 1):
            pinned, headers, extensions = _pinned_target(current)
            with _stream_request(client, pinned, headers, extensions, timeout) as r:
                if r.is_redirect and r.headers.get("location"):
                    current = urljoin(current, r.headers["location"])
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
    error = (_url_error(url) if fetch is None else _syntax_url_error(url)) or ""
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
