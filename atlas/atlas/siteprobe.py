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
from contextlib import contextmanager
from urllib.parse import urljoin, urlparse

CANONICAL_CHALLENGE_TITLE = re.compile(
    r"(?i)^\s*(?:just a moment\.{0,3}|attention required!?|verify you are human|access denied|"
    r"are you a robot|checking your browser|robot challenge|request blocked)")
CHALLENGE = CANONICAL_CHALLENGE_TITLE  # backwards-compatible alias used by atlas.look
TECHNICAL_CHALLENGE = re.compile(r"(?i)cf-challenge|challenges\.cloudflare\.com|g-recaptcha|h-captcha|turnstile")
TECHNICAL_CHALLENGE_MARKUP = re.compile(
    r"(?is)<[^>]*(?:cf-challenge|challenges\.cloudflare\.com|g-recaptcha|h-captcha|cf-turnstile|turnstile)[^>]*>")
CHALLENGE_CORROBORATION = re.compile(
    r"(?i)captcha|cloudflare|ddos protection|checking your browser|verify you are human|are you a robot|"
    r"robot challenge|request blocked|cf-challenge|challenges\.cloudflare\.com|g-recaptcha|h-captcha|turnstile")
_CACHE: dict[str, tuple[float, dict]] = {}
_LOCK = threading.Lock()
TTL_S = 120.0
BODY_LIMIT = 20000
PROBE_BODY_MAX_CHARS = 262144
INTERSTITIAL_LIMIT = 6000


def _is_readable_probe_ctype(ctype: str) -> bool:
    """True for inline HTML, XHTML, plain-text, CSV, or JSON responses suitable for HTTP bootstrap."""
    base = (ctype or "").split(";", 1)[0].strip().lower()
    return (
        not base
        or base in ("text/html", "application/xhtml+xml", "text/plain", "text/csv", "application/json")
        or base.endswith(("+html", "+json"))
    )


def _snippet(text: str, m) -> str:
    start = max(0, m.start() - 35)
    return " ".join(text[start:m.end() + 35].split())[:140]


def _challenge_evidence(title: str = "", body: str = "") -> str:
    """The corroborating interstitial evidence, never a lone prose mention in an ordinary page."""
    bounded = (body or "")[:BODY_LIMIT]
    if CANONICAL_CHALLENGE_TITLE.search(title or ""):
        return " ".join((title or "").split())[:140]
    m = TECHNICAL_CHALLENGE.search(bounded) or CHALLENGE_CORROBORATION.search(bounded)
    return _snippet(bounded, m) if m else ""


def _bot_challenge(status: int, title: str, body: str) -> bool:
    """Conservative challenge detection: a canonical interstitial title corroborated by a non-200 status or
    challenge markup/text, or technical challenge markup on a short/blocked response. Prose about CAPTCHA or
    Cloudflare on a normal 200 help/article page is not a challenge."""
    bounded = (body or "")[:BODY_LIMIT]
    non_200 = status != 200
    short_interstitial = len(bounded) <= INTERSTITIAL_LIMIT
    if CANONICAL_CHALLENGE_TITLE.search(title or "") and (non_200 or CHALLENGE_CORROBORATION.search(bounded)):
        return True
    return bool(TECHNICAL_CHALLENGE_MARKUP.search(bounded) and (non_200 or short_interstitial))


def verdict(status: int | None, title: str = "", error: str = "", body: str = "") -> str:
    """ok | site_down | bot_challenge | refused | unreachable, from status plus bounded title/body evidence."""
    if status is None:
        return "unreachable" if error else "ok"
    if status >= 500:
        return "site_down"
    if _bot_challenge(status, title or "", body or ""):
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


def _host_parts(value) -> tuple[str, int | None] | None:
    """Canonical ``(host, non-default-port)`` for an http(s) URL or bare operator host entry."""
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    explicit_scheme = "://" in text
    try:
        parsed = urlparse(text if explicit_scheme else "//" + text)
    except ValueError:
        return None
    scheme = parsed.scheme.lower() if explicit_scheme else ""
    if explicit_scheme and scheme not in ("http", "https"):
        return None
    if "@" in parsed.netloc:
        return None
    try:
        port = parsed.port
    except ValueError:
        return None
    if port == 0:
        return None
    host = (parsed.hostname or "").lower().rstrip(".")
    if not host:
        return None
    if port is not None and {"http": 80, "https": 443}.get(scheme) == port:
        port = None
    return host, port


def normalize_allowed_hosts(allowed_hosts) -> tuple[str, ...] | None:
    """Canonical exact operator host entries; invalid entries grant nothing, and ``None`` means no envelope."""
    if allowed_hosts is None:
        return None
    if isinstance(allowed_hosts, str):
        values = (allowed_hosts,)
    else:
        try:
            values = tuple(allowed_hosts)
        except TypeError:
            values = (str(allowed_hosts),)
    canonical = set()
    for raw in values:
        if not isinstance(raw, str):
            continue
        text = raw.strip()
        wildcard = text.startswith("*.")
        if wildcard:
            text = text[2:]
        if not text or any(ch in text for ch in "/?#@"):
            continue
        parts = _host_parts(text)
        if parts is None:
            continue
        host, port = parts
        canonical.add(("*." if wildcard else "") + host + (f":{port}" if port is not None else ""))
    return tuple(sorted(canonical))


def host_allowed(value: str, allowed_hosts: tuple[str, ...] | None) -> bool:
    """Exact operator-envelope membership, with no implicit www./bare-host widening.

    An explicit ``*.example.com[:port]`` entry matches descendant subdomains on the same canonical
    port only; the apex still requires its own exact entry.
    """
    if allowed_hosts is None:
        return True
    target = _host_parts(value)
    if target is None:
        return False
    target_host, target_port = target
    for pattern in normalize_allowed_hosts(allowed_hosts) or ():
        wildcard = pattern.startswith("*.")
        parts = _host_parts(pattern[2:] if wildcard else pattern)
        if parts is None:
            continue
        pattern_host, pattern_port = parts
        if wildcard:
            if target_port == pattern_port and target_host.endswith("." + pattern_host):
                return True
        elif (target_host, target_port) == (pattern_host, pattern_port):
            return True
    return False


def redirect_target_allowed(source_url: str, target_url: str, allowed_hosts: tuple[str, ...] | None) -> bool:
    """Whether one redirect hop may be fetched under the active host policy."""
    if allowed_hosts is not None:
        return host_allowed(target_url, allowed_hosts)
    from .sites import same_host
    return same_host(target_url, source_url)


def _cache_key(url: str, allowed_hosts: tuple[str, ...] | None):
    envelope = normalize_allowed_hosts(allowed_hosts)
    return url if envelope is None else (url, envelope)


@contextmanager
def _client_response(client, url: str):
    if hasattr(client, "stream"):
        with client.stream("GET", url) as response:
            yield response
    else:
        yield client.get(url)


def _bounded_response_text(response, max_chars: int = PROBE_BODY_MAX_CHARS) -> str:
    if not hasattr(response, "iter_bytes"):
        return (response.text or "")[:max_chars]
    chunks = []
    remaining = max_chars * 4
    for chunk in response.iter_bytes():
        if not chunk:
            continue
        take = chunk[:remaining]
        chunks.append(take)
        remaining -= len(take)
        if remaining <= 0:
            break
    raw = b"".join(chunks)
    encoding = getattr(response, "encoding", None) or "utf-8"
    try:
        text = raw.decode(encoding, errors="replace")
    except (LookupError, TypeError):
        text = raw.decode("utf-8", errors="replace")
    return text[:max_chars]


def probe(url: str, timeout: float = 10.0, fetch=None, allowed_hosts: tuple[str, ...] | None = None,
          include_body: bool = True) -> dict:
    """{"url", "status", "title", "verdict", "error"}; cached per URL and host envelope for TTL_S.
    On HTTP 200 ok responses, also retains ``final_url``, ``content_type``, and (when ``include_body``
    is True for inline HTML/plain-text) ``body_text`` capped at ``PROBE_BODY_MAX_CHARS``."""
    now = time.time()
    envelope = normalize_allowed_hosts(allowed_hosts)
    key = _cache_key(url, envelope)
    with _LOCK:
        hit = _CACHE.get(key)
        if hit and now - hit[0] < TTL_S:
            cached = hit[1]
            if include_body or "body_text" not in cached:
                return cached
            return {k: v for k, v in cached.items() if k != "body_text"}
    status, title, error, body, full_body = None, "", "", "", ""
    content_type, content_disposition, final_url = "", "", url
    policy_blocked = False
    blocked_redirect = ""
    redirect_chain = []
    if envelope is not None and not host_allowed(url, envelope):
        error = "initial URL host is outside the operator allowed host scope"
        policy_blocked = True
    else:
        try:
            if fetch is None:
                import httpx
                current = url
                with httpx.Client(timeout=timeout, follow_redirects=False) as client:
                    for _hop in range(10):
                        with _client_response(client, current) as r:
                            status = r.status_code
                            content_type = r.headers.get("content-type", "")
                            content_disposition = r.headers.get("content-disposition", "")
                            full_body = (_bounded_response_text(r, PROBE_BODY_MAX_CHARS)
                                         if (_is_readable_probe_ctype(content_type) or status != 200) else "")
                            body = full_body[:BODY_LIMIT]
                            final_url = current
                            location = r.headers.get("location", "")
                            if r.status_code not in (301, 302, 303, 307, 308) or not location:
                                break
                        target = urljoin(current, location)
                        redirect_chain.append(target)
                        try:
                            may_follow = redirect_target_allowed(current, target, envelope)
                        except Exception as e:  # noqa: BLE001 - a redirect-policy failure must fail closed
                            may_follow = False
                            policy_error = f"{type(e).__name__}: {str(e)[:100]}"
                        else:
                            policy_error = ""
                        if not may_follow:
                            error = f"redirect target is outside the allowed host scope: {target[:160]}"
                            if policy_error:
                                error += f" (policy check failed: {policy_error})"
                            policy_blocked = True
                            blocked_redirect = target
                            break
                        current = target
                    else:
                        error = "TooManyRedirects: exceeded 10 redirect hops"
                title = _title(body)
            else:
                res = fetch(url)
                if isinstance(res, tuple) and len(res) >= 3:
                    status, raw_body, content_type = res[0], res[1], res[2] or ""
                    final_url = res[3] if len(res) >= 4 and res[3] else url
                else:
                    status, raw_body = res
                full_body = (raw_body or "")[:PROBE_BODY_MAX_CHARS]
                body = full_body[:BODY_LIMIT]
                title = _title(body)
        except Exception as e:  # noqa: BLE001 - DNS, TLS, timeout: the site is not reachable from here
            error = f"{type(e).__name__}: {str(e)[:160]}"
    evidence = _challenge_evidence(title, body) or title or error
    out = {"url": url, "status": status, "title": title,
           "verdict": "refused" if policy_blocked else verdict(status, title, error, body),
           "error": error, "evidence": evidence}
    if status is not None and not policy_blocked:
        out["final_url"] = final_url
        out["content_type"] = content_type.split(";", 1)[0].strip().lower() if content_type else ""
        if content_disposition:
            out["content_disposition"] = content_disposition
        if (out["verdict"] == "ok" and status == 200
                and _is_readable_probe_ctype(content_type)
                and "attachment" not in content_disposition.lower()):
            out["body_text"] = full_body
    if redirect_chain:
        out["redirect_chain"] = redirect_chain
    if policy_blocked:
        out["policy_blocked"] = True
        if blocked_redirect:
            out["blocked_redirect"] = blocked_redirect
    detail = external_detail(out, stage="probe")
    if detail:
        out["external_detail"] = detail
    with _LOCK:
        _CACHE[key] = (now, out)
    if not include_body and "body_text" in out:
        return {k: v for k, v in out.items() if k != "body_text"}
    return out

def external_reason(p: dict) -> str | None:
    """A short reason when the probe shows the failure is the site's, else None."""
    if p["verdict"] in ("ok", "refused"):
        return None
    detail = f"HTTP {p['status']}" if p["status"] is not None else p["error"]
    return f"{p['verdict']}: {detail}" + (f" ({p['title']!r})" if p["title"] else "")
