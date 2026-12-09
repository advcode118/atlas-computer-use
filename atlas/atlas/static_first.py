"""Static-first preflight for read-only leaf extraction.

The browser runtime (rt.py) owns execution; this module decides, before dispatch, whether the start document is
server-rendered enough to be worth a static-DOM run. A miss is always a clean browser fallback.
"""
from __future__ import annotations

import os
import re
import urllib.parse
from html.parser import HTMLParser

from . import auth, compiled, contract, rt as rt_impl, sandbox_proxy, siteprobe

_FLAG_VALUES = {"1", "true", "yes", "on"}
_GENERIC_LABELS = {"answer", "value", "result", "name", "title", "text", "url", "link", "date", "count", "number"}
_STOPWORDS = set("""
a an and are as at be by can could did do does for from had has have how i in into is it its me of on or please
show tell that the their them then these this those to what whats when where which who whom whose why will with would you your
""".split())
_SHELL_MARKERS = re.compile(
    r"(?i)(?:you need to enable javascript|javascript is required|please enable javascript|loading(?:\.{3}|\s*\.\.\.)?|"
    r"this app works best with javascript|webpack-style runtime|application error)")
_SHELL_ROOTS = re.compile(r"(?is)<div[^>]+id=[\"'](?:root|app|__next|__nuxt)[\"'][^>]*>\s*</div>")


class _TitleParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.in_title = False
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag.lower() == "title":
            self.in_title = True

    def handle_endtag(self, tag):
        if tag.lower() == "title":
            self.in_title = False

    def handle_data(self, data):
        if self.in_title:
            self.parts.append(data)


def enabled() -> bool:
    return str(os.environ.get("ATLAS_STATIC_FIRST") or "").strip().casefold() in _FLAG_VALUES


def spec_eligible(spec: contract.StepSpec) -> bool:
    if not enabled() or not spec.start_url or spec.session_id:
        return False
    if spec.effect_class != "read_only" or spec.task_kind == "mutate":
        return False
    if (spec.auth_state or auth.ANON) != auth.ANON:
        return False
    try:
        parts = urllib.parse.urlsplit(spec.start_url)
    except ValueError:
        return False
    return parts.scheme in ("http", "https") and bool(parts.netloc)


def _origin_text(host: str, port: int | None) -> str:
    if not host:
        return ""
    if ":" in host and not host.startswith("[") and not host.startswith("*."):
        host = f"[{host}]"
    return f"{host}:{port}" if port is not None else host


def _scope_hosts(spec: contract.StepSpec, site: str | None) -> list[str]:
    """Caller-derived host scope, matching runtime.py's egress derivation. Explicit caps stay exact."""
    explicit = spec.allowed_hosts if spec.allowed_hosts is not None else spec.operator_allowed_hosts
    if spec.allowed_hosts is not None and spec.operator_allowed_hosts is not None:
        return []  # host-set intersection is nontrivial; static-first fails closed rather than widening either cap
    if explicit is not None:
        values = explicit if isinstance(explicit, (list, tuple)) and not isinstance(explicit, str) else [explicit]
        origins = [sandbox_proxy.normalize_origin(v) for v in values]
    else:
        bare_site = auth.split(site or spec.site or "")[0] if (site or spec.site) else ""
        origins = [sandbox_proxy.normalize_origin(v) for v in (bare_site, spec.start_url) if v]
        origins = sandbox_proxy.expand_origin_aliases(origins)
    out = []
    for host, port in origins:
        text = _origin_text(host, port)
        if text and text not in out:
            out.append(text)
    return out


def config_for(spec: contract.StepSpec, site: str | None = None, timeout: float = 10.0) -> dict | None:
    if not spec_eligible(spec):
        return None
    hosts = _scope_hosts(spec, site)
    if not hosts:
        return None
    start_host = (urllib.parse.urlsplit(spec.start_url).hostname or "").lower()
    allow_local = start_host == "localhost"
    if not allow_local:
        try:
            import ipaddress
            allow_local = ipaddress.ip_address(start_host.strip("[]")).is_loopback
        except ValueError:
            allow_local = False
    return {"enabled": True, "hosts": hosts, "timeout": timeout, "allow_local": allow_local}


def _html_title(html: str) -> str:
    parser = _TitleParser()
    try:
        parser.feed(html[:200000])
    except Exception:  # noqa: BLE001
        pass
    return " ".join(" ".join(parser.parts).split())[:200]


def _fold(text: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9]+", " ", str(text or "").casefold()).split())


def _label_present(label: str, folded_text: str) -> bool:
    folded = _fold(label)
    if not folded:
        return False
    if folded in folded_text:
        return True
    # Table headers often put a unit on a separate line/column ("Path Width" ... "km"), so exact contiguity is
    # too strict for machine field names such as width_km. Require every substantive label token instead.
    tokens = [token for token in folded.split() if len(token) > 1]
    return bool(tokens) and all(re.search(rf"(?:^|\s){re.escape(token)}(?:\s|$)", folded_text) for token in tokens)


def _schema_labels(schema: dict | None) -> list[str]:
    shape = contract.normalized_output_schema(schema)
    labels = []
    for name in [*shape["required"], *shape["allowed"]]:
        clean = str(name or "").strip()
        if clean and clean.casefold() not in _GENERIC_LABELS and clean not in labels:
            labels.append(clean)
    return labels[:12]


def _task_cues(task: str) -> tuple[list[str], list[str]]:
    """(exact phrases, distinctive tokens) usable as weak target-header evidence when no schema labels exist."""
    text = str(task or "")
    phrases = []
    for quoted in re.findall(r"[\"'`](.{3,100}?)[\"'`]", text):
        clean = " ".join(quoted.split())
        if clean and clean not in phrases:
            phrases.append(clean)
    for match in re.finditer(r"\b((?:[A-Z][\w&'.-]*(?:\s+|$)){2,5})", text):
        clean = " ".join(match.group(1).split()).strip()
        if len(clean) >= 5 and clean.casefold() not in {"the", "what"} and clean not in phrases:
            phrases.append(clean)
    tokens = []
    for token in re.findall(r"[A-Za-z][A-Za-z0-9_-]{3,}", text):
        folded = _fold(token)
        if len(folded) < 4 or folded in _STOPWORDS or folded in tokens:
            continue
        tokens.append(folded)
    return phrases[:6], tokens[:12]


def _static_text(html: str) -> str:
    try:
        return compiled.page_text(compiled.parse(html))
    except Exception:  # noqa: BLE001 - parser failure means the page is not a safe static extraction source
        return ""


def assess(spec: contract.StepSpec, fetch: dict) -> dict:
    """Preflight verdict for one resolved static GET. Conservative: uncertainty means browser fallback."""
    status = int(fetch.get("status") or 0)
    ctype = str(fetch.get("content_type") or "").lower()
    html = str(fetch.get("text") or "")
    title = _html_title(html)
    verdict = siteprobe.verdict(status, title=title, body=html[:20000])
    final_url = str(fetch.get("final_url") or spec.start_url or "")
    base = {"status": status, "final_url": final_url, "sha256": fetch.get("sha256") or "",
            "redirect_chain": list(fetch.get("redirect_chain") or []), "title": title, "verdict": verdict}
    if verdict == "bot_challenge":
        base["external_block"] = {"source": "static_main_frame", "kind": "bot_challenge", "status": status,
                                  "url": final_url, "title": title,
                                  "reason": "plain-GET main-frame document is a canonical bot-challenge interstitial"}
        base["eligible"] = False
        base["reason"] = "bot challenge"
        return base
    if verdict in {"site_down", "unreachable"}:
        base["external_block"] = {"source": "static_main_frame", "kind": "server_error" if status >= 500 else verdict,
                                  "status": status, "url": final_url, "title": title,
                                  "reason": f"plain-GET main-frame document received HTTP {status}" if status else "plain-GET main-frame document was unreachable"}
        base["eligible"] = False
        base["reason"] = verdict
        return base
    if len(base["redirect_chain"]) > 1:
        # Browser route interception cannot intercept Chromium's follow-up request after a fulfilled redirect
        # (Playwright limitation), so redirects use the live browser path. The chain is still recorded above.
        base.update(eligible=False, reason="redirected document uses browser fallback")
        return base
    if status != 200:
        base.update(eligible=False, reason=f"HTTP {status}")
        return base
    media_type = ctype.split(";", 1)[0].strip()
    if "html" not in ctype:
        base.update(eligible=False, reason=f"document content type {media_type or 'unknown'}")
        return base
    if "attachment" in str((fetch.get("headers") or {}).get("content-disposition") or "").lower():
        base.update(eligible=False, reason="attachment document")
        return base
    text = _static_text(html)
    folded = _fold(text)
    base["visible_chars"] = len(folded)
    shell = bool(_SHELL_MARKERS.search(text) or _SHELL_MARKERS.search(html)
                 or (_SHELL_ROOTS.search(html) and len(folded) < 500))
    if shell and len(folded) < 500:
        base.update(eligible=False, reason="JavaScript application shell")
        return base
    if not folded or len(folded) < 30:
        base.update(eligible=False, reason="empty or near-empty static DOM")
        return base
    labels = _schema_labels(spec.output_schema)
    if labels:
        hits = [label for label in labels if _label_present(label, folded)]
        required = contract.normalized_output_schema(spec.output_schema)["required"]
        required = [x for x in required if x in labels]
        required_hits = [label for label in required if _label_present(label, folded)]
        enough = (all(_label_present(label, folded) for label in required) if required
                  else len(hits) >= max(1, min(2, len(labels))))
        base["target_labels"] = labels
        base["target_label_hits"] = hits
        if not enough:
            base.update(eligible=False, reason="target labels absent from static text")
            return base
    else:
        phrases, tokens = _task_cues(spec.task)
        phrase_hits = [p for p in phrases if _label_present(p, folded)]
        token_hits = [t for t in tokens if t in folded]
        base["target_phrase_hits"] = phrase_hits
        base["target_token_hits"] = token_hits
        if len(folded) < 240 and not phrase_hits and len(token_hits) < 2:
            base.update(eligible=False, reason="sparse static page without target header evidence")
            return base
        if not phrase_hits and len(token_hits) < min(2, max(1, len(tokens))):
            base.update(eligible=False, reason="task target cues absent from static text")
            return base
    base.update(eligible=True, reason="server-rendered target content present", static_text_chars=len(text))
    return base


def preflight(spec: contract.StepSpec, site: str | None = None, timeout: float = 10.0) -> dict:
    cfg = config_for(spec, site=site, timeout=timeout)
    if cfg is None:
        return {"eligible": False, "reason": "step not eligible"}
    try:
        fetch = rt_impl.static_fetch_resolve(spec.start_url, cfg)
    except Exception as e:  # noqa: BLE001 - any fetch uncertainty is a browser fallback
        return {"eligible": False, "reason": str(e)[:220], "config": cfg}
    out = assess(spec, fetch)
    out["config"] = cfg
    out["_fetch"] = fetch  # process-local handoff for the optional static execution cache; filtered from receipts
    return out


def external_result(preflight_result: dict, task_start_url: str = "") -> dict:
    """A run-shaped external-block observation when the plain document itself is a challenge/server error."""
    final_url = str(preflight_result.get("final_url") or task_start_url or "")
    status = int(preflight_result.get("status") or 0)
    chain = list(preflight_result.get("redirect_chain") or ([final_url] if final_url else []))
    doc = {"url": final_url, "status": status}
    if len(chain) > 1:
        doc["redirect_chain"] = chain
    return {"answer": None, "error": None, "final_url": final_url, "final_text": preflight_result.get("title") or "",
            "full_text": "", "final_title": preflight_result.get("title") or "", "final_links": [],
            "requests": [{"method": "GET", "url": final_url, "navigation": True}],
            "document_responses": [doc], "final_document_response": dict(doc),
            "redirect_chain": chain, "external_block": dict(preflight_result.get("external_block") or {}),
            "evidence": [], "downloads": [], "run_s": 0.0,
            "static_first": {"mode": "plain_get", "final_document": {"url": final_url, "status": status,
                             "sha256": preflight_result.get("sha256") or ""},
                             "redirect_chain": chain}}
