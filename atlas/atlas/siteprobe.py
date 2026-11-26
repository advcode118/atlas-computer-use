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
from urllib.parse import urljoin, urlparse

import httpcore
import httpx

_HTTPX_GET = httpx.get
_HTTPX_STREAM = httpx.stream
_HTTPX_CLIENT = httpx.Client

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


def _pin_key(host) -> str:
    """Canonical connection-pool host key, matching httpcore's ASCII/IDNA form."""
    if isinstance(host, bytes):
        host = host.decode("ascii", "replace")
    host = (host or "").strip("[]").split("%", 1)[0].rstrip(".").lower()
    try:
        return host.encode("idna").decode("ascii")
    except UnicodeError:
        return host


class _PinnedNetworkBackend:
    """A synchronous httpcore network backend that connects to pre-validated addresses while httpx keeps the
    logical URL (and therefore Host, SNI, TLS verification and cookie scoping) unchanged."""

    def __init__(self, inner=None):
        self.pins: dict[str, str] = {}
        self.inner = inner or httpcore.SyncBackend()

    def pin(self, host: str, ip) -> None:
        self.pins[_pin_key(host)] = str(ip)

    def connect_tcp(self, host: str, port: int, timeout=None, local_address=None, socket_options=None):
        key = _pin_key(host)
        pinned = self.pins.get(key)
        if pinned is None:
            raise httpcore.ConnectError(f"no validated pinned address for {key or host}")
        return self.inner.connect_tcp(pinned, port, timeout=timeout, local_address=local_address,
                                      socket_options=socket_options)

    def connect_unix_socket(self, path: str, timeout=None, socket_options=None):
        return self.inner.connect_unix_socket(path, timeout=timeout, socket_options=socket_options)

    def sleep(self, seconds: float) -> None:
        self.inner.sleep(seconds)


class _PinnedHTTPTransport(httpx.HTTPTransport):
    """Direct HTTP transport using the pinned backend. Proxies are intentionally not used: a proxy, not this
    process, would choose the remote address, so connection pinning cannot be enforced through one."""

    def __init__(self, backend: _PinnedNetworkBackend):
        self._pool = httpcore.ConnectionPool(
            ssl_context=httpx.create_ssl_context(verify=True, trust_env=True),
            max_connections=10,
            max_keepalive_connections=0,
            keepalive_expiry=0,
            http1=True,
            http2=False,
            retries=0,
            network_backend=backend,
        )


def _pinned_transport(backend: _PinnedNetworkBackend):
    return _PinnedHTTPTransport(backend)


def _pin_validated_ip(backend: _PinnedNetworkBackend, url: str) -> None:
    p, ips, err = _checked_url(url)
    if err:
        raise ValueError(err)
    backend.pin(p.hostname or "", ips[0])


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


def _stream_request(client, url: str, timeout: float):
    kwargs = {"timeout": timeout, "follow_redirects": False}
    if httpx.get is not _HTTPX_GET:
        return _as_context(httpx.get(url, **_supported_kwargs(httpx.get, kwargs)))
    if httpx.stream is not _HTTPX_STREAM:
        return _as_context(httpx.stream("GET", url, **_supported_kwargs(httpx.stream, kwargs)))
    return _as_context(client.stream("GET", url, **_supported_kwargs(client.stream, kwargs)))


def _strip_userinfo(url: str) -> str:
    p = urlparse(url)
    if not p.username and not p.password:
        return url
    host = p.hostname or ""
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    netloc = f"{host}:{p.port}" if p.port else host
    return p._replace(netloc=netloc).geturl()


def _fetch_capped(url: str, timeout: float) -> tuple[int, str]:
    """GET with manual redirect validation and at most MAX_BODY_BYTES read from the final response."""
    current = _strip_userinfo(url)
    backend = _PinnedNetworkBackend()
    client_kwargs = {"follow_redirects": False, "timeout": timeout, "transport": _pinned_transport(backend)}
    with httpx.Client(**_supported_kwargs(httpx.Client, client_kwargs)) as client:
        for _ in range(MAX_REDIRECTS + 1):
            current = _strip_userinfo(current)
            _pin_validated_ip(backend, current)
            with _stream_request(client, current, timeout) as r:
                with contextlib.suppress(Exception):
                    client.cookies.clear()  # the probe is stateless; redirects do not carry a jar across hosts
                if r.is_redirect and r.headers.get("location"):
                    current = _strip_userinfo(urljoin(current, r.headers["location"]))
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
