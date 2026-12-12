"""Loopback-only per-worker egress proxy with an atomic host allowlist."""
from __future__ import annotations

import base64
import contextlib
import ipaddress
import json
import re
import secrets
import select
import socket
import threading
import time
import urllib.parse
from collections.abc import Iterable

_PROXY_USER = "atlas"
_UNSET = object()
_HOP_BY_HOP = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "proxy-connection",
    "te", "trailer", "transfer-encoding", "upgrade",
}
_TOKEN_RE = re.compile(r"^[!#$%&'*+.^_`|~0-9A-Za-z-]+$")
_MAX_REQUEST_BODY_BYTES = 8 * 1024 * 1024


def normalize_host(host: object) -> str:
    text = str(host or "").strip()
    if not text:
        return ""
    if "://" in text:
        try:
            text = urllib.parse.urlsplit(text).hostname or ""
        except ValueError:
            return ""
    elif text.startswith("[") and "]" in text:
        text = text[1:text.index("]")]
    elif text.count(":") == 1:
        maybe_host, maybe_port = text.rsplit(":", 1)
        if maybe_port.isdigit():
            text = maybe_host
    return text.strip().rstrip(".").lower()


def _valid_port(port: object) -> int | None:
    try:
        value = int(port)
    except (TypeError, ValueError):
        return None
    return value if 1 <= value <= 65535 else None


def _split_optional_host_port(text: str) -> tuple[str, int | None]:
    value = text.strip()
    if not value:
        return "", None
    if value.startswith("["):
        end = value.find("]")
        if end < 0:
            return "", None
        host = value[1:end]
        rest = value[end + 1:]
        if not rest:
            return host, None
        if not rest.startswith(":") or not rest[1:].isdigit():
            return "", None
        return host, _valid_port(rest[1:])
    if value.count(":") == 1:
        host, port_text = value.rsplit(":", 1)
        if not host or not port_text.isdigit():
            return "", None
        return host, _valid_port(port_text)
    return value, None


def normalize_origin(value: object) -> tuple[str, int | None]:
    """Normalize an allowlist entry to (host-or-wildcard, optional exact port)."""
    if isinstance(value, (list, tuple)) and len(value) == 2:
        host = normalize_host(value[0])
        if value[1] in (None, ""):
            return (host, None) if host else ("", None)
        port = _valid_port(value[1])
        return (host, port) if host and port is not None else ("", None)
    text = str(value or "").strip()
    if not text:
        return "", None
    if "://" in text:
        try:
            parts = urllib.parse.urlsplit(text)
            host = parts.hostname or ""
            port = parts.port
        except ValueError:
            return "", None
        if port is None:
            scheme = parts.scheme.lower()
            port = {"http": 80, "https": 443}.get(scheme)
        host = normalize_host(host)
        return (host, port) if host and port is not None else ("", None)
    host, port = _split_optional_host_port(text)
    host = normalize_host(host)
    return (host, port) if host else ("", None)


_SPECIAL_USE_TLDS = {
    "arpa", "corp", "example", "home", "internal", "intranet", "invalid", "lan", "local", "localhost", "onion", "test",
}
_DNS_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_PUBLIC_TLD_RE = re.compile(r"^(?:[a-z]{2,63}|xn--[a-z0-9-]{1,59})$")


def _ip_literal(host: str) -> bool:
    try:
        ipaddress.ip_address(host.strip("[]"))
        return True
    except ValueError:
        return False


def public_dns_hostname(host: object) -> bool:
    """True for a multi-label public DNS hostname eligible for exact www./apex aliasing.

    IP literals (including abbreviated numeric IPv4 spellings), loopback names, single-label names,
    wildcard expressions and special-use TLDs (.local, .arpa/.home.arpa, .internal, .test, .example)
    are not public DNS hostnames.
    """
    value = normalize_host(host)
    if not value or "*" in value:
        return False
    base = value[4:] if value.startswith("www.") else value
    if not base or "." not in base or base == "localhost" or _ip_literal(value) or _ip_literal(base):
        return False
    labels = base.split(".")
    if any(not _DNS_LABEL_RE.fullmatch(label) for label in labels):
        return False
    tld = labels[-1]
    if not _PUBLIC_TLD_RE.fullmatch(tld):
        return False
    return tld not in _SPECIAL_USE_TLDS


def www_apex_twin(host: object) -> str:
    """The one exact www./apex twin for a public DNS hostname, or empty when no twin may be inferred."""
    value = normalize_host(host)
    if not public_dns_hostname(value):
        return ""
    if value.startswith("www."):
        return value[4:]
    return "www." + value


def expand_origin_aliases(origins) -> list[tuple[str, int | None]]:
    """Expand public DNS origins by their exact www./apex twin, keeping ports strict.

    Scheme-derived default web origins are expanded to both 80 and 443 so a public site's ordinary
    http<->https redirect cannot fail closed. Bare port-independent origins stay port-independent,
    non-default ports remain exact, and loopback/IP/wildcard/special-use hosts are never aliased.
    """
    expanded = []

    def add(host: str, port: int | None) -> None:
        origin = (host, port)
        if origin not in expanded:
            expanded.append(origin)

    for item in origins or []:
        host, port = normalize_origin(item)
        if not host:
            continue
        add(host, port)
        twin = www_apex_twin(host)
        if not twin:
            continue
        if port is None:
            # Never widen an inferred www./apex twin to all 65535 ports; restrict inferred twins to web ports 80/443.
            add(twin, 80)
            add(twin, 443)
        elif port in (80, 443):
            other = 443 if port == 80 else 80
            add(host, other)
            add(twin, port)
            add(twin, other)
        else:
            add(twin, port)
    return expanded


def _host_matches(host: str, pattern: str) -> bool:
    if pattern == host:
        return True
    return pattern.startswith("*.") and host.endswith("." + pattern[2:])


def _split_host_port(authority: str, default_port: int) -> tuple[str, int]:
    value = authority.strip()
    if not value:
        raise ValueError("empty authority")
    if value.startswith("["):
        end = value.find("]")
        if end < 0:
            raise ValueError("bad IPv6 authority")
        host = value[1:end]
        rest = value[end + 1:]
        if not rest:
            port = default_port
        elif rest.startswith(":") and rest[1:].isdigit():
            port = int(rest[1:])
        else:
            raise ValueError("bad IPv6 authority port")
    elif value.count(":") == 1:
        host, port_text = value.rsplit(":", 1)
        if not host or not port_text or not port_text.isdigit():
            raise ValueError("bad authority port")
        port = int(port_text)
    elif value.count(":") > 1:
        raise ValueError("bare IPv6 authority")
    else:
        host, port = value, default_port
    port = _valid_port(port)
    host = normalize_host(host)
    if not host or port is None:
        raise ValueError("bad authority")
    return host, port


def _loopback_host(host: str) -> bool:
    value = normalize_host(host)
    if value == "localhost":
        return True
    try:
        return ipaddress.ip_address(value.strip("[]")).is_loopback
    except ValueError:
        return False


def _ip_blocked_reason(ip: ipaddress.IPv4Address | ipaddress.IPv6Address, allow_loopback: bool) -> str | None:
    if getattr(ip, "ipv4_mapped", None):
        ip = ip.ipv4_mapped
    if ip.is_loopback:
        return None if allow_loopback else "loopback"
    if ip.is_link_local:
        return "link_local_or_metadata"
    if ip.is_multicast:
        return "multicast"
    if ip.is_unspecified:
        return "unspecified"
    if ip.is_private:
        return "private"
    if ip.is_reserved or not ip.is_global:
        return "non_public"
    return None


class _Denied(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class _StreamBuffer:
    def __init__(self, sock: socket.socket):
        self.sock = sock
        self.data = bytearray()

    def _fill(self) -> None:
        chunk = self.sock.recv(4096)
        if not chunk:
            raise EOFError("peer closed")
        self.data.extend(chunk)

    def read_exact(self, count: int) -> bytes:
        while len(self.data) < count:
            self._fill()
        out = bytes(self.data[:count])
        del self.data[:count]
        return out

    def read_line(self, limit: int = 8192) -> bytes:
        while True:
            end = self.data.find(b"\r\n")
            if end >= 0:
                out = bytes(self.data[:end + 2])
                del self.data[:end + 2]
                return out
            if len(self.data) > limit:
                raise ValueError("line too large")
            self._fill()

    def read_headers(self, limit: int = 65536) -> bytes:
        while True:
            end = self.data.find(b"\r\n\r\n")
            if end >= 0:
                out = bytes(self.data[:end + 4])
                del self.data[:end + 4]
                return out
            if len(self.data) > limit:
                raise ValueError("proxy request headers too large")
            self._fill()

    def peek(self) -> bytes:
        return bytes(self.data)

    def take_rest(self) -> bytes:
        out = bytes(self.data)
        self.data.clear()
        return out

    def read_to_eof(self):
        if self.data:
            out = bytes(self.data)
            self.data.clear()
            yield out
        while True:
            try:
                chunk = self.sock.recv(65536)
            except socket.timeout:
                return
            if not chunk:
                return
            yield chunk


def _validate_crlf_header(raw: bytes) -> None:
    for index, value in enumerate(raw):
        if value == 10 and (index == 0 or raw[index - 1] != 13):
            raise ValueError("bare LF in HTTP header")
        if value == 13 and (index + 1 >= len(raw) or raw[index + 1] != 10):
            raise ValueError("bare CR in HTTP header")


def _header_lines(raw: bytes) -> list[str]:
    _validate_crlf_header(raw)
    if not raw.endswith(b"\r\n\r\n"):
        raise ValueError("unterminated HTTP header")
    try:
        text = raw[:-4].decode("latin-1")
    except UnicodeError as e:
        raise ValueError("bad HTTP header encoding") from e
    lines = text.split("\r\n")
    if any(not line for line in lines):
        raise ValueError("empty HTTP header line")
    return lines


def _parse_headers(lines: list[str]) -> list[tuple[str, str]]:
    headers = []
    counts = {}
    for line in lines:
        if line[0] in " \t" or ":" not in line:
            raise ValueError("bad HTTP header line")
        name, value = line.split(":", 1)
        name = name.strip()
        if not _TOKEN_RE.fullmatch(name):
            raise ValueError("bad HTTP header name")
        value = value.strip(" \t")
        if "\x00" in value:
            raise ValueError("NUL in HTTP header")
        lower = name.lower()
        counts[lower] = counts.get(lower, 0) + 1
        headers.append((lower, value))
    for singular in ("host", "content-length", "proxy-authorization"):
        if counts.get(singular, 0) > 1:
            raise ValueError(f"duplicate {singular} header")
    if "transfer-encoding" in counts:
        raise ValueError("transfer-encoding is not accepted")
    return headers


def _values(headers: list[tuple[str, str]], name: str) -> list[str]:
    return [value for lower, value in headers if lower == name]


def _parse_request_head(raw: bytes) -> tuple[str, str, str, list[tuple[str, str]]]:
    lines = _header_lines(raw)
    parts = lines[0].split(" ")
    if len(parts) != 3 or not all(parts):
        raise ValueError("bad proxy request line")
    method, target, version = parts[0].upper(), parts[1], parts[2]
    if not _TOKEN_RE.fullmatch(method) or version not in {"HTTP/1.0", "HTTP/1.1"}:
        raise ValueError("bad proxy request method or version")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in target):
        raise ValueError("control character in proxy target")
    return method, target, version, _parse_headers(lines[1:])


def _canonical_authority(host: str, port: int) -> str:
    shown = f"[{host}]" if ":" in host and not host.startswith("[") else host
    return f"{shown}:{port}" if int(port) != 80 else shown


def _request_target(target: str, headers: list[tuple[str, str]]) -> tuple[str, int, str]:
    host_values = _values(headers, "host")
    host_header = host_values[0] if host_values else ""
    try:
        parts = urllib.parse.urlsplit(target)
    except ValueError as e:
        raise ValueError("bad proxy target") from e
    if parts.scheme.lower() or target.startswith("//"):
        if parts.scheme.lower() != "http" or not parts.hostname or parts.username or parts.password:
            raise ValueError("unsupported absolute proxy target")
        host = normalize_host(parts.hostname)
        try:
            port = parts.port or 80
        except ValueError as e:
            raise ValueError("bad proxy target port") from e
        path = urllib.parse.urlunsplit(("", "", parts.path or "/", parts.query, ""))
        if host_header:
            header_host, header_port = _split_host_port(host_header, 80)
            if header_host != host or header_port != port:
                raise ValueError("Host header does not match request target")
    elif target.startswith("/") and not target.startswith("//"):
        if not host_header:
            raise ValueError("origin-form request requires Host")
        host, port = _split_host_port(host_header, 80)
        path = target or "/"
    else:
        raise ValueError("unsupported proxy request target")
    port = _valid_port(port)
    if not host or port is None:
        raise ValueError("bad proxy target host")
    return host, port, path


def _content_length(headers: list[tuple[str, str]]) -> int:
    values = _values(headers, "content-length")
    if not values:
        return 0
    value = values[0]
    if not value.isdigit():
        raise ValueError("bad Content-Length")
    return int(value)


def _forwarding_headers(headers: list[tuple[str, str]], host: str, port: int, body_len: int,
                        had_content_length: bool) -> list[str]:
    connection_tokens = set()
    for value in _values(headers, "connection"):
        connection_tokens.update(token.strip().lower() for token in value.split(",") if token.strip())
    lines = []
    for lower, value in headers:
        if lower in _HOP_BY_HOP or lower in connection_tokens or lower in {"host", "content-length"}:
            continue
        lines.append(f"{lower}: {value}")
    lines.insert(0, f"Host: {_canonical_authority(host, port)}")
    if body_len or had_content_length:
        lines.append(f"Content-Length: {body_len}")
    lines.append("Connection: close")
    return lines


def _parse_response_headers(lines: list[str]) -> list[tuple[str, str]]:
    headers = []
    for line in lines:
        if line[0] in " \t" or ":" not in line:
            raise ValueError("bad upstream header line")
        name, value = line.split(":", 1)
        name = name.strip()
        if not _TOKEN_RE.fullmatch(name):
            raise ValueError("bad upstream header name")
        headers.append((name.lower(), value.strip(" \t")))
    return headers


def _parse_response_head(raw: bytes) -> tuple[int, list[tuple[str, str]]]:
    lines = _header_lines(raw)
    parts = lines[0].split(" ", 2)
    if len(parts) < 2 or not parts[0].startswith("HTTP/") or not parts[1].isdigit():
        raise ValueError("bad upstream response line")
    return int(parts[1]), _parse_response_headers(lines[1:])


class _PolicyChanged(Exception):
    pass


class EgressProxy:
    """A small threaded HTTP/CONNECT proxy owned by the trusted harness process."""

    def __init__(self, auth_token: str | None | object = _UNSET):
        if auth_token is _UNSET:
            auth_token = secrets.token_urlsafe(24)
        self.auth_token = str(auth_token) if auth_token else ""
        self.port = 0
        self._sock: socket.socket | None = None
        self._accept_thread: threading.Thread | None = None
        self._stopping = threading.Event()
        self._policy_lock = threading.RLock()
        self._policy_cond = threading.Condition(self._policy_lock)
        self._active_policy_ops = 0
        self._policy_updating = False
        self._allowed_origins = frozenset()
        self._allow_loopback_origins = frozenset()
        self._policy_generation = 0
        self._blocked_lock = threading.RLock()
        self._blocked: list[dict] = []
        self._blocked_seq = 0
        self._threads_lock = threading.RLock()
        self._client_threads: set[threading.Thread] = set()
        self._sockets_lock = threading.RLock()
        self._open_sockets: set[socket.socket] = set()

    @property
    def running(self) -> bool:
        return self._sock is not None and not self._stopping.is_set()

    @property
    def proxy_url(self) -> str:
        auth = ""
        if self.auth_token:
            auth = f"{_PROXY_USER}:{urllib.parse.quote(self.auth_token, safe='')}@"
        return f"http://{auth}127.0.0.1:{self.port}"

    @property
    def auth_header(self) -> str:
        raw = f"{_PROXY_USER}:{self.auth_token}".encode("utf-8")
        return "Basic " + base64.b64encode(raw).decode("ascii")

    def start(self) -> EgressProxy:
        if self.running:
            return self
        self._stopping.clear()
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(("127.0.0.1", 0))
            sock.listen(64)
            sock.settimeout(0.2)
        except Exception:
            sock.close()
            raise
        self._sock = sock
        self.port = int(sock.getsockname()[1])
        self._accept_thread = threading.Thread(target=self._accept_loop, name=f"atlas-egress-{self.port}", daemon=True)
        self._accept_thread.start()
        return self

    @staticmethod
    def _items(value) -> list:
        if value is None:
            return []
        if isinstance(value, (str, bytes)):
            return [value]
        if (isinstance(value, tuple) and len(value) == 2 and not isinstance(value[0], (list, tuple))
                and (isinstance(value[1], int) or str(value[1]).isdigit())):
            return [value]
        if not isinstance(value, Iterable):
            return [value]
        return list(value)

    @staticmethod
    def _loopback_items(value) -> frozenset[tuple[str, int]]:
        out = set()
        for item in EgressProxy._items(value):
            if isinstance(item, (list, tuple)) and len(item) == 2:
                host, port = normalize_host(item[0]), _valid_port(item[1])
            else:
                host, port = normalize_origin(item)
            if host and port is not None:
                out.add((host, int(port)))
        return frozenset(out)

    def set_allowed_hosts(self, hosts: Iterable[object] | object,
                          allow_loopback_origins: Iterable[object] | object = None) -> None:
        origins = set()
        for item in self._items(hosts):
            host, port = normalize_origin(item)
            if host:
                origins.add((host, port))
        loopback_origins = self._loopback_items(allow_loopback_origins)
        with self._policy_cond:
            self._policy_updating = True
            self._allowed_origins = frozenset(origins)
            self._allow_loopback_origins = loopback_origins
            self._policy_generation += 1
            self._close_active_connections()
            try:
                while self._active_policy_ops > 0:
                    self._policy_cond.wait(timeout=0.05)
                    self._close_active_connections()
            finally:
                self._policy_updating = False
                self._policy_cond.notify_all()

    def blocked_requests(self) -> list[dict]:
        with self._blocked_lock:
            return [dict(item) for item in self._blocked]

    def stop(self) -> None:
        self._stopping.set()
        with self._policy_cond:
            self._policy_updating = True
            self._policy_generation += 1
            self._close_active_connections()
            try:
                deadline = time.monotonic() + 1.5
                while self._active_policy_ops > 0 and time.monotonic() < deadline:
                    self._policy_cond.wait(timeout=0.05)
                    self._close_active_connections()
            finally:
                self._policy_updating = False
                self._policy_cond.notify_all()
        sock = self._sock
        self._sock = None
        if sock is not None:
            with contextlib.suppress(OSError):
                sock.close()
        self._close_active_connections()
        accept = self._accept_thread
        if accept is not None and accept is not threading.current_thread():
            accept.join(timeout=1.0)
        deadline = time.monotonic() + 1.5
        while time.monotonic() < deadline:
            with self._threads_lock:
                threads = [t for t in self._client_threads if t.is_alive() and t is not threading.current_thread()]
            if not threads:
                break
            for thread in threads:
                thread.join(timeout=0.05)

    def _accept_loop(self) -> None:
        while not self._stopping.is_set():
            sock = self._sock
            if sock is None:
                return
            try:
                conn, addr = sock.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            thread = threading.Thread(target=self._handle_client, args=(conn, addr), daemon=True,
                                      name=f"atlas-egress-client-{self.port}")
            with self._threads_lock:
                self._client_threads.add(thread)
            thread.start()

    def _track(self, sock: socket.socket) -> None:
        with self._sockets_lock:
            self._open_sockets.add(sock)

    def _untrack(self, sock: socket.socket) -> None:
        with self._sockets_lock:
            self._open_sockets.discard(sock)

    @staticmethod
    def _close_socket(sock: socket.socket) -> None:
        with contextlib.suppress(OSError):
            sock.shutdown(socket.SHUT_RDWR)
        with contextlib.suppress(OSError):
            sock.close()

    def _close_active_connections(self) -> None:
        with self._sockets_lock:
            sockets = list(self._open_sockets)
        for open_sock in sockets:
            self._close_socket(open_sock)

    def _policy(self) -> tuple[frozenset[tuple[str, int | None]], frozenset[tuple[str, int]]]:
        with self._policy_lock:
            return self._allowed_origins, self._allow_loopback_origins

    def _policy_snapshot(self) -> tuple[frozenset[tuple[str, int | None]], frozenset[tuple[str, int]], int]:
        with self._policy_lock:
            return self._allowed_origins, self._allow_loopback_origins, self._policy_generation

    def _policy_generation_current(self, generation: int) -> bool:
        with self._policy_lock:
            return (not self._policy_updating) and self._policy_generation == generation

    @contextlib.contextmanager
    def _policy_op(self, generation: int, track: socket.socket | None = None):
        """Gate an egress socket operation against policy updates so revocation is atomic."""
        with self._policy_cond:
            if self._policy_updating or self._policy_generation != generation:
                raise _PolicyChanged()
            if track is not None:
                self._track(track)
            self._active_policy_ops += 1
        try:
            yield
        finally:
            with self._policy_cond:
                self._active_policy_ops -= 1
                if self._active_policy_ops == 0:
                    self._policy_cond.notify_all()

    def _loopback_origin_allowed(self, host: str, port: int, resolved_ip: str | None = None,
                                 policy: tuple[frozenset[tuple[str, int | None]], frozenset[tuple[str, int]]] | None = None) -> bool:
        candidates = {normalize_host(host)}
        if resolved_ip:
            candidates.add(normalize_host(resolved_ip))
        _allowed_origins, loopback_origins = policy or self._policy()
        return any((candidate, int(port)) in loopback_origins for candidate in candidates)

    def _allowed(self, host: str, port: int,
                 policy: tuple[frozenset[tuple[str, int | None]], frozenset[tuple[str, int]]] | None = None) -> bool:
        host = normalize_host(host)
        if _loopback_host(host):
            return self._loopback_origin_allowed(host, int(port), policy=policy)
        allowed, _loopback_origins = policy or self._policy()
        return any((origin_port is None or int(origin_port) == int(port)) and _host_matches(host, pattern)
                   for pattern, origin_port in allowed)

    def _record_blocked(self, *, kind: str, host: str, port: int, reason: str, client: object,
                        method: str = "", target: str = "") -> None:
        with self._blocked_lock:
            self._blocked_seq += 1
            self._blocked.append({
                "seq": self._blocked_seq,
                "time": round(time.time(), 6),
                "kind": kind,
                "host": host,
                "port": int(port),
                "reason": reason,
                "client": str(client),
                "method": method,
                "target": target[:300],
            })
            del self._blocked[:-1024]

    @staticmethod
    def _send_response(conn: socket.socket, status: int, text: str, extra_headers: str = "") -> None:
        body = json.dumps({"error": text}, separators=(",", ":")).encode("utf-8")
        reason = {403: "Forbidden", 407: "Proxy Authentication Required", 400: "Bad Request",
                  413: "Payload Too Large", 502: "Bad Gateway"}.get(status, "Error")
        head = (f"HTTP/1.1 {status} {reason}\r\nContent-Type: application/json\r\nContent-Length: {len(body)}\r\n"
                f"Connection: close\r\n{extra_headers}\r\n").encode("ascii")
        with contextlib.suppress(OSError):
            conn.sendall(head + body)

    def _check_target(self, host: str, port: int,
                      policy: tuple[frozenset[tuple[str, int | None]], frozenset[tuple[str, int]]] | None = None) -> tuple[list[tuple], str | None]:
        try:
            infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except OSError as e:
            raise _Denied("dns_resolution_failed") from e
        usable = []
        saw_forbidden = False
        seen = set()
        for info in infos:
            family, _socktype, _proto, _canon, sockaddr = info
            ip_text = str(sockaddr[0]).split("%")[0]
            key = (family, ip_text, int(sockaddr[1]))
            if key in seen:
                continue
            seen.add(key)
            try:
                ip = ipaddress.ip_address(ip_text)
            except ValueError:
                saw_forbidden = True
                continue
            allow_this_loopback = self._loopback_origin_allowed(host, int(port), resolved_ip=str(ip), policy=policy)
            if _ip_blocked_reason(ip, allow_this_loopback):
                saw_forbidden = True
                continue
            usable.append(info)
        if not usable:
            raise _Denied("ssrf_private_or_metadata" if saw_forbidden else "dns_resolution_failed")
        usable.sort(key=lambda info: 0 if info[0] == socket.AF_INET else 1)
        return usable, None

    def _connect_target(self, host: str, port: int,
                        policy: tuple[frozenset[tuple[str, int | None]], frozenset[tuple[str, int]]] | None = None,
                        generation: int | None = None) -> socket.socket:
        infos, _ = self._check_target(host, port, policy=policy)
        last_error: OSError | None = None
        for family, _socktype, _proto, _canon, sockaddr in infos:
            upstream = socket.socket(family, socket.SOCK_STREAM)
            try:
                upstream.settimeout(8.0)
                if generation is not None:
                    with self._policy_op(generation, track=upstream):
                        upstream.connect(sockaddr)
                else:
                    self._track(upstream)
                    upstream.connect(sockaddr)
                return upstream
            except _PolicyChanged:
                self._untrack(upstream)
                self._close_socket(upstream)
                raise
            except OSError as e:
                last_error = e
                self._untrack(upstream)
                self._close_socket(upstream)
                if generation is not None and not self._policy_generation_current(generation):
                    raise _PolicyChanged() from e
        raise _Denied("connect_failed") from last_error

    def _authenticated(self, headers: dict[str, str]) -> bool:
        if not self.auth_token:
            return True
        supplied = headers.get("proxy-authorization", "")
        return bool(supplied) and secrets.compare_digest(supplied, self.auth_header)

    @staticmethod
    def _plain_http_request_head(target: str, headers: list[tuple[str, str]]) -> tuple[str, int, str, int]:
        host, port, path = _request_target(target, headers)
        return host, port, path, _content_length(headers)

    @staticmethod
    def _plain_http_request(reader: _StreamBuffer, method: str, host: str, port: int, path: str,
                            headers: list[tuple[str, str]], body_len: int) -> bytes:
        body = reader.read_exact(body_len) if body_len else b""
        if reader.peek():
            raise ValueError("pipelined or trailing request bytes")
        had_content_length = bool(_values(headers, "content-length"))
        lines = [f"{method} {path} HTTP/1.1"]
        lines.extend(_forwarding_headers(headers, host, port, len(body), had_content_length))
        return ("\r\n".join(lines) + "\r\n\r\n").encode("latin-1") + body

    def _relay_exact(self, client: socket.socket, reader: _StreamBuffer, count: int) -> None:
        remaining = int(count)
        while remaining > 0:
            chunk = reader.read_exact(min(65536, remaining))
            client.sendall(chunk)
            remaining -= len(chunk)

    def _relay_chunked(self, client: socket.socket, reader: _StreamBuffer) -> None:
        while True:
            line = reader.read_line()
            client.sendall(line)
            try:
                size = int(line[:-2].split(b";", 1)[0].strip(), 16)
            except ValueError as e:
                raise ValueError("bad chunk size") from e
            if size:
                data = reader.read_exact(size + 2)
                if not data.endswith(b"\r\n"):
                    raise ValueError("bad chunk terminator")
                client.sendall(data)
            if size == 0:
                while True:
                    trailer = reader.read_line()
                    client.sendall(trailer)
                    if trailer == b"\r\n":
                        return

    def _relay_response(self, client: socket.socket, upstream: socket.socket, method: str) -> None:
        reader = _StreamBuffer(upstream)
        while True:
            head = reader.read_headers()
            status, headers = _parse_response_head(head)
            client.sendall(head)
            if 100 <= status < 200 and status != 101:
                continue
            transfer_values = ",".join(_values(headers, "transfer-encoding")).lower()
            lengths = _values(headers, "content-length")
            if method == "HEAD" or status in {204, 304}:
                return
            transfer_tokens = [token.strip() for token in transfer_values.split(",") if token.strip()]
            if lengths and transfer_tokens:
                raise ValueError("ambiguous upstream response framing")
            if "chunked" in transfer_tokens:
                if transfer_tokens[-1] != "chunked":
                    raise ValueError("chunked upstream response is not final")
                self._relay_chunked(client, reader)
                return
            if lengths:
                if len(lengths) != 1 or not lengths[0].isdigit():
                    raise ValueError("bad upstream Content-Length")
                self._relay_exact(client, reader, int(lengths[0]))
                return
            for chunk in reader.read_to_eof():
                client.sendall(chunk)
            return

    def _handle_client(self, conn: socket.socket, addr: object) -> None:
        upstream: socket.socket | None = None
        self._track(conn)
        try:
            conn.settimeout(8.0)
            reader = _StreamBuffer(conn)
            try:
                raw_head = reader.read_headers()
                method, target, _version, headers = _parse_request_head(raw_head)
            except (ValueError, UnicodeError):
                self._send_response(conn, 400, "bad proxy request")
                return
            header_map = {name: value for name, value in headers}
            if not self._authenticated(header_map):
                self._send_response(conn, 407, "proxy authentication required",
                                    "Proxy-Authenticate: Basic realm=\"atlas\"\r\n")
                return

            if method == "CONNECT":
                kind = "CONNECT"
                request_bytes = None
                body_len = 0
                path = ""
                if _values(headers, "content-length"):
                    self._send_response(conn, 400, "bad CONNECT framing")
                    return
                try:
                    host, port = _split_host_port(target, 443)
                except ValueError:
                    self._send_response(conn, 400, "bad CONNECT authority")
                    return
            else:
                kind = "HTTP"
                try:
                    host, port, path, body_len = self._plain_http_request_head(target, headers)
                except (ValueError, UnicodeError):
                    self._send_response(conn, 400, "bad proxy target")
                    return

            allowed_origins, loopback_origins, generation = self._policy_snapshot()
            policy = (allowed_origins, loopback_origins)
            if not self._allowed(host, int(port), policy=policy):
                self._record_blocked(kind=kind, host=host, port=port, reason="host_not_allowed", client=addr,
                                     method=method, target=target)
                self._send_response(conn, 403, "egress host blocked")
                return
            if method != "CONNECT" and body_len > _MAX_REQUEST_BODY_BYTES:
                self._record_blocked(kind=kind, host=host, port=port, reason="body_too_large", client=addr,
                                     method=method, target=target)
                self._send_response(conn, 413, "request body too large")
                return
            if method != "CONNECT":
                try:
                    request_bytes = self._plain_http_request(reader, method, host, int(port), path, headers, body_len)
                except (ValueError, UnicodeError, EOFError, TimeoutError):
                    self._send_response(conn, 400, "bad proxy target")
                    return
            def abort_policy_change() -> None:
                if upstream is not None:
                    self._untrack(upstream)
                    self._close_socket(upstream)
                self._record_blocked(kind=kind, host=host, port=port, reason="policy_changed", client=addr,
                                     method=method, target=target)
                self._send_response(conn, 403, "egress policy changed")

            try:
                upstream = self._connect_target(host, int(port), policy=policy, generation=generation)
            except _PolicyChanged:
                abort_policy_change()
                return
            except _Denied as e:
                self._record_blocked(kind=kind, host=host, port=port, reason=e.reason, client=addr,
                                     method=method, target=target)
                self._send_response(conn, 403, "egress target blocked")
                return

            try:
                if method == "CONNECT":
                    with self._policy_op(generation):
                        conn.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                        initial = reader.take_rest()
                        if initial:
                            upstream.sendall(initial)
                    self._tunnel(conn, upstream)
                else:
                    with self._policy_op(generation):
                        upstream.sendall(request_bytes or b"")
                    self._relay_response(conn, upstream, method)
            except _PolicyChanged:
                abort_policy_change()
                return
            except (OSError, TimeoutError, ValueError, EOFError):
                return
        except (EOFError, OSError, ValueError, TimeoutError):
            return
        finally:
            if upstream is not None:
                self._untrack(upstream)
                self._close_socket(upstream)
            self._untrack(conn)
            self._close_socket(conn)
            with self._threads_lock:
                self._client_threads.discard(threading.current_thread())

    def _tunnel(self, client: socket.socket, upstream: socket.socket) -> None:
        sockets = [client, upstream]
        pending = {client: bytearray(), upstream: bytearray()}
        for sock in sockets:
            sock.setblocking(False)
        while not self._stopping.is_set():
            read_from = [sock for sock in sockets if len(pending[upstream if sock is client else client]) < 1024 * 1024]
            write_to = [sock for sock in sockets if pending[sock]]
            try:
                readable, writable, _x = select.select(read_from, write_to, [], 0.2)
            except (OSError, ValueError):
                return
            for dest in writable:
                try:
                    sent = dest.send(pending[dest])
                except BlockingIOError:
                    continue
                except OSError:
                    return
                del pending[dest][:sent]
            for source in readable:
                try:
                    data = source.recv(65536)
                except BlockingIOError:
                    continue
                except OSError:
                    return
                if not data:
                    return
                dest = upstream if source is client else client
                pending[dest].extend(data)
