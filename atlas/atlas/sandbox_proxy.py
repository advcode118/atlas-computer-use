"""Loopback-only per-worker egress proxy with an atomic host allowlist."""
from __future__ import annotations

import base64
import contextlib
import ipaddress
import json
import secrets
import select
import socket
import threading
import time
import urllib.parse
from collections.abc import Iterable

_PROXY_USER = "atlas"
_UNSET = object()
_HOP_BY_HOP = {"proxy-authorization", "proxy-connection"}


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


def _host_matches(host: str, pattern: str) -> bool:
    if pattern == host:
        return True
    return pattern.startswith("*.") and host.endswith("." + pattern[2:])


def _split_host_port(authority: str, default_port: int) -> tuple[str, int]:
    value = authority.strip()
    if value.startswith("["):
        end = value.find("]")
        if end < 0:
            raise ValueError("bad IPv6 authority")
        host = value[1:end]
        rest = value[end + 1:]
        port = int(rest[1:]) if rest.startswith(":") and rest[1:].isdigit() else default_port
    elif value.count(":") == 1:
        host, port_text = value.rsplit(":", 1)
        port = int(port_text) if port_text.isdigit() else default_port
    else:
        host, port = value, default_port
    if not 1 <= int(port) <= 65535:
        raise ValueError("bad port")
    return normalize_host(host), int(port)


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
        self._allowed_hosts = frozenset()
        self._allow_loopback = False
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

    def set_allowed_hosts(self, hosts: Iterable[object] | object, allow_loopback: bool = False) -> None:
        if isinstance(hosts, (str, bytes)) or not isinstance(hosts, Iterable):
            hosts = [hosts]
        normalized = frozenset(h for h in (normalize_host(host) for host in hosts) if h)
        with self._policy_lock:
            self._allowed_hosts = normalized
            self._allow_loopback = bool(allow_loopback)

    def blocked_requests(self) -> list[dict]:
        with self._blocked_lock:
            return [dict(item) for item in self._blocked]

    def stop(self) -> None:
        self._stopping.set()
        sock = self._sock
        self._sock = None
        if sock is not None:
            with contextlib.suppress(OSError):
                sock.close()
        with self._sockets_lock:
            sockets = list(self._open_sockets)
        for open_sock in sockets:
            self._close_socket(open_sock)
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

    def _policy(self) -> tuple[frozenset[str], bool]:
        with self._policy_lock:
            return self._allowed_hosts, self._allow_loopback

    def _allowed(self, host: str) -> bool:
        allowed, _ = self._policy()
        return any(_host_matches(host, pattern) for pattern in allowed)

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
        reason = {403: "Forbidden", 407: "Proxy Authentication Required", 400: "Bad Request", 502: "Bad Gateway"}.get(status, "Error")
        head = (f"HTTP/1.1 {status} {reason}\r\nContent-Type: application/json\r\nContent-Length: {len(body)}\r\n"
                f"Connection: close\r\n{extra_headers}\r\n").encode("ascii")
        with contextlib.suppress(OSError):
            conn.sendall(head + body)

    def _read_request(self, conn: socket.socket) -> tuple[bytes, bytes]:
        data = b""
        while b"\r\n\r\n" not in data:
            if len(data) > 65536:
                raise ValueError("proxy request headers too large")
            chunk = conn.recv(4096)
            if not chunk:
                raise EOFError("client closed")
            data += chunk
        end = data.index(b"\r\n\r\n") + 4
        return data[:end], data[end:]

    def _check_target(self, host: str, port: int) -> tuple[list[tuple], str | None]:
        _allowed, allow_loopback = self._policy()
        permit_loopback = allow_loopback and host in {"localhost", "127.0.0.1", "::1"}
        try:
            infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except OSError as e:
            raise _Denied("dns_resolution_failed") from e
        usable = []
        saw_forbidden = False
        seen = set()
        for info in infos:
            family, _socktype, _proto, _canon, sockaddr = info
            ip_text = str(sockaddr[0])
            key = (family, ip_text, int(sockaddr[1]))
            if key in seen:
                continue
            seen.add(key)
            try:
                ip = ipaddress.ip_address(ip_text)
            except ValueError:
                saw_forbidden = True
                continue
            if _ip_blocked_reason(ip, permit_loopback):
                saw_forbidden = True
                continue
            usable.append(info)
        if not usable:
            raise _Denied("ssrf_private_or_metadata" if saw_forbidden else "dns_resolution_failed")
        return usable, None

    def _connect_target(self, host: str, port: int) -> socket.socket:
        infos, _ = self._check_target(host, port)
        last_error: OSError | None = None
        for family, _socktype, _proto, _canon, sockaddr in infos:
            upstream = socket.socket(family, socket.SOCK_STREAM)
            try:
                upstream.settimeout(8.0)
                upstream.connect(sockaddr)
                return upstream
            except OSError as e:
                last_error = e
                with contextlib.suppress(OSError):
                    upstream.close()
        raise _Denied("connect_failed") from last_error

    def _authenticated(self, headers: dict[str, str]) -> bool:
        if not self.auth_token:
            return True
        supplied = headers.get("proxy-authorization", "")
        return bool(supplied) and secrets.compare_digest(supplied, self.auth_header)

    def _handle_client(self, conn: socket.socket, addr: object) -> None:
        upstream: socket.socket | None = None
        self._track(conn)
        try:
            conn.settimeout(0.5)
            header, rest = self._read_request(conn)
            try:
                text = header.decode("latin-1")
                lines = text.split("\r\n")
                method, target, version = lines[0].split(" ", 2)
                method = method.upper()
                headers = {}
                for line in lines[1:]:
                    if not line or ":" not in line:
                        continue
                    name, value = line.split(":", 1)
                    headers[name.strip().lower()] = value.strip()
            except (ValueError, UnicodeError):
                self._send_response(conn, 400, "bad proxy request")
                return
            if not self._authenticated(headers):
                self._send_response(conn, 407, "proxy authentication required",
                                    "Proxy-Authenticate: Basic realm=\"atlas\"\r\n")
                return

            if method == "CONNECT":
                kind = "CONNECT"
                rewrite = None
                try:
                    host, port = _split_host_port(target, 443)
                except ValueError:
                    self._send_response(conn, 400, "bad CONNECT authority")
                    return
            else:
                kind = "HTTP"
                host = port = 0
                rewrite = None
                try:
                    parts = urllib.parse.urlsplit(target)
                    if parts.scheme.lower() in ("http", "https") and parts.hostname:
                        host = normalize_host(parts.hostname)
                        port = parts.port or (443 if parts.scheme.lower() == "https" else 80)
                        path = urllib.parse.urlunsplit(("", "", parts.path or "/", parts.query, ""))
                    else:
                        host, port = _split_host_port(headers.get("host", ""), 80)
                        path = target or "/"
                    if not host:
                        raise ValueError("missing target host")
                    kept = [line for line in lines[1:] if line and line.split(":", 1)[0].strip().lower() not in _HOP_BY_HOP]
                    rewrite = ("\r\n".join([f"{method} {path} {version}"] + kept) + "\r\n\r\n").encode("latin-1") + rest
                except (ValueError, UnicodeError):
                    self._send_response(conn, 400, "bad proxy target")
                    return

            if not self._allowed(host):
                self._record_blocked(kind=kind, host=host, port=port, reason="host_not_allowed", client=addr,
                                     method=method, target=target)
                self._send_response(conn, 403, "egress host blocked")
                return
            try:
                upstream = self._connect_target(host, int(port))
            except _Denied as e:
                self._record_blocked(kind=kind, host=host, port=port, reason=e.reason, client=addr,
                                     method=method, target=target)
                self._send_response(conn, 403, "egress target blocked")
                return
            self._track(upstream)
            try:
                if method == "CONNECT":
                    conn.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                    initial = rest
                else:
                    initial = rewrite or rest
                if initial:
                    upstream.sendall(initial)
                self._tunnel(conn, upstream)
            except (OSError, TimeoutError):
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
