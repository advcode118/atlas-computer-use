"""Map a site on first contact when it has no active map (code-only labels: zero model calls).

Before 21 Nov a task on an unmapped site just failed with "no active map". Now solve_script calls ensure_map: it
registers a generic config from the task's start URL (sites.auto_config, no site-specific hints), crawls, labels
by code (nollm_map) and activates the map if it has anything usable. One mapper per site at a time; other tasks
for the same site wait for it. If the crawl only saw a bot challenge or a server error, the reason is returned as
external (the site's state, not an Atlas failure) and nothing is bypassed. ATLAS_AUTOMAP=0 turns this off.

A later task on the same still-unmapped site whose start URL the auto config does not have yet adds it as a seed (up
to MAX_SEEDS): that page may be the entry point the first crawl never reached (a search-first app, a deep page). A
failed attempt is remembered per (site, seeds) for ATLAS_AUTOMAP_RETRY_S seconds, so tasks do not re-crawl the same
failing seeds one after another; a new seed is a new attempt at once. Anonymous only: a signed-in key is never
auto-mapped (map that login state explicitly).
"""
from __future__ import annotations

import inspect
import json
import os
import re
import threading
import time
from collections import defaultdict
from html.parser import HTMLParser
from urllib.parse import urljoin, urlparse

from . import auth, crawl as _crawl, siteprobe, store
from .sites import DEFAULT_DENY, safe_site_filename, same_host, seed_denied

_LOCKS: dict[str, threading.Lock] = {}
_GUARD = threading.RLock()
MAX_SEEDS = 8
_FAILED: dict[tuple, tuple[float, dict]] = {}  # (site, sorted seeds) -> (when, info) of the last failed attempt
_STATIC_BOOTSTRAP_CACHE: dict[str, tuple[float, dict]] = {}
_STATIC_BOOTSTRAP_LOCK = threading.Lock()


def _bootstrap_cache_key(url: str) -> str:
    return str(url or "").split("#", 1)[0].rstrip("/")


def _remember_static_bootstrap(body: str, final_url: str, requested_url: str, content_type: str) -> None:
    if not body or not final_url:
        return
    entry = {"body_text": body, "final_url": final_url, "requested_url": requested_url,
             "content_type": content_type, "status": 200}
    with _STATIC_BOOTSTRAP_LOCK:
        for url in dict.fromkeys([_bootstrap_cache_key(final_url), _bootstrap_cache_key(requested_url)]):
            if url:
                _STATIC_BOOTSTRAP_CACHE[url] = (time.time(), dict(entry))


def fresh_static_bootstrap(url: str, ttl_s: float = siteprobe.TTL_S) -> dict | None:
    """A fresh static GET body already obtained for automap bootstrap, keyed by requested/final URL."""
    key = _bootstrap_cache_key(url)
    now = time.time()
    with _STATIC_BOOTSTRAP_LOCK:
        for cache_key, (ts, entry) in list(_STATIC_BOOTSTRAP_CACHE.items()):
            if now - ts >= ttl_s:
                _STATIC_BOOTSTRAP_CACHE.pop(cache_key, None)
        hit = _STATIC_BOOTSTRAP_CACHE.get(key)
        if hit and now - hit[0] < ttl_s:
            return dict(hit[1])
    return None


def ON() -> bool:
    return os.environ.get("ATLAS_AUTOMAP", "1") == "1"


def FAST_ON() -> bool:
    return os.environ.get("ATLAS_AUTOMAP_FAST", "1") == "1"


def _concrete_start_url(url: str | None) -> bool:
    """True for a task URL naming a page rather than merely the site root."""
    if not url:
        return False
    try:
        p = urlparse(url)
    except ValueError:
        return False
    return bool(p.path not in ("", "/") or p.query or p.fragment.startswith(("/", "!")))


def fast_crawl_config(cfg: dict, start_url: str | None = None) -> dict:
    """A tight first-contact crawl derived from cfg. The saved site config itself is never mutated.

    A concrete task page is the one page the map must understand. Keeping the browser fallback to that
    page (and disabling form probes, which would cold-load a landing) lets verification reuse the crawl
    evidence instead of launching a second Chromium instance.
    """
    concrete = _concrete_start_url(start_url)
    fast = dict(cfg)
    fast.update({
        "max_pages": 1 if concrete else min(cfg.get("max_pages", 60), int(os.environ.get("ATLAS_FAST_MAX_PAGES", "3"))),
        "per_shape": 1 if concrete else min(cfg.get("per_shape", 10), 2),
        "crawl_budget_s": float(os.environ.get("ATLAS_FAST_CRAWL_BUDGET_S", "5.0")),
        "mapping_budget_s": float(os.environ.get("ATLAS_FAST_MAP_BUDGET_S", os.environ.get("ATLAS_AUTOMAP_BUDGET_S", "8.0"))),
        "min_pages": 1,
        "delay_s": min(cfg.get("delay_s", 0.7), 0.1),
        "settle_ms": int(os.environ.get("ATLAS_FAST_SETTLE_MS", "450")),
        "block_media": True,
        "probe_terms": [] if concrete else (cfg.get("probe_terms") or [])[:1],
        "probe_focus_wait_ms": int(os.environ.get("ATLAS_FAST_PROBE_FOCUS_WAIT_MS", "25")),
        "probe_typing_delay_ms": int(os.environ.get("ATLAS_FAST_PROBE_TYPING_DELAY_MS", "5")),
        "probe_typing_wait_ms": int(os.environ.get("ATLAS_FAST_PROBE_TYPING_WAIT_MS", "100")),
        "probe_submit_wait_ms": int(os.environ.get("ATLAS_FAST_PROBE_SUBMIT_WAIT_MS", "100")),
        "verify_max_pages": 1,
        "verify_settle_ms": int(os.environ.get("ATLAS_FAST_VERIFY_SETTLE_MS", "450")),
        "verify_block_media": True,
    })
    return fast


# --- Static single-page bootstrap ---------------------------------------------------------------
# The browser digest is intentionally simple enough that a static, read-only HTML document can be
# digested without Chromium.  This parser keeps the same field names and selector style; it never
# executes JavaScript, fetches subresources, or follows links.

_STATIC_VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta",
                "param", "source", "track", "wbr"}
_STATIC_SKIP_TEXT = {"script", "style", "noscript"}
_STATIC_SKIP_SKEL = {"script", "style", "svg", "path", "noscript", "br", "span", "b", "i", "em", "strong"}
_STATIC_SENSITIVE_HIDDEN = re.compile(
    r"csrf|xsrf|token|auth|secret|password|passwd|session|key|nonce|state|sig|jwt|cookie|email|user|account", re.I)
_STATIC_ARTIFACT_EXT = re.compile(
    r"\.(pdf|zip|tar|gz|tgz|bz2|xz|7z|rar|csv|tsv|xls|xlsx|doc|docx|ppt|pptx|mp3|mp4|avi|mov|iso|dmg|exe|msi)(?:[?#]|$)",
    re.I)


def _cut(text: str, n: int = 120) -> str:
    text = re.sub(r"\s+", " ", text or "").strip()
    return text if len(text) <= n else text[:n] + "…"


def _ws(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


class _HTMLNode:
    __slots__ = ("tag", "attrs", "parent", "children", "text_parts")

    def __init__(self, tag: str, attrs: dict | None = None, parent: "_HTMLNode | None" = None):
        self.tag = tag
        self.attrs = attrs or {}
        self.parent = parent
        self.children: list[_HTMLNode] = []
        self.text_parts: list[str] = []


class _StaticHTMLParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = _HTMLNode("#document")
        self.stack = [self.root]
        self.has_script = False

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        clean = {str(k).lower(): ("" if v is None else str(v)) for k, v in attrs}
        node = _HTMLNode(tag, clean, self.stack[-1])
        self.stack[-1].children.append(node)
        if tag == "script":
            self.has_script = True
        if tag not in _STATIC_VOID:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        tag = tag.lower()
        clean = {str(k).lower(): ("" if v is None else str(v)) for k, v in attrs}
        self.stack[-1].children.append(_HTMLNode(tag, clean, self.stack[-1]))
        if tag == "script":
            self.has_script = True

    def handle_endtag(self, tag):
        tag = tag.lower()
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i].tag == tag:
                del self.stack[i:]
                break

    def handle_data(self, data):
        self.stack[-1].text_parts.append(data)


def _elements(node: _HTMLNode):
    for child in node.children:
        yield child
        yield from _elements(child)


def _contains(node: _HTMLNode, other: _HTMLNode) -> bool:
    cur = other.parent
    while cur is not None:
        if cur is node:
            return True
        cur = cur.parent
    return False


def _hidden(node: _HTMLNode) -> bool:
    cur = node
    while cur is not None:
        attrs = cur.attrs
        style = attrs.get("style", "")
        if ("hidden" in attrs or attrs.get("aria-hidden", "").lower() == "true"
                or re.search(r"(?i)(?:^|;)\s*display\s*:\s*none\b", style)
                or re.search(r"(?i)(?:^|;)\s*visibility\s*:\s*hidden\b", style)):
            return True
        cur = cur.parent
    return False


def _text(node: _HTMLNode, include_hidden: bool = False) -> str:
    parts = []

    def walk(cur):
        if cur.tag in _STATIC_SKIP_TEXT or (not include_hidden and _hidden(cur)):
            return
        parts.extend(cur.text_parts)
        for child in cur.children:
            walk(child)

    if node.tag != "#document" and (node.tag in _STATIC_SKIP_TEXT or (not include_hidden and _hidden(node))):
        return ""
    parts.extend(node.text_parts)
    for child in node.children:
        walk(child)
    return _ws(" ".join(parts))


def _ok_class(c: str) -> bool:
    return bool(c and len(c) < 40
                and not re.search(r"\d{4,}|^(active|selected|hover|focus|open|current|visible|hidden|js-)", c, re.I)
                and not re.match(r"^[a-z]{1,3}-[A-Za-z0-9]{5,}$", c))


def _generated_id(id_: str) -> bool:
    stripped = re.sub(r"^[a-z]{0,3}", "", id_)
    return bool(re.match(r"^[a-z]{0,3}[A-Za-z0-9]{1,6}$", id_) and re.search(r"[A-Z0-9]", stripped)
                and not re.match(r"^[a-z]+$", id_))


def _ok_id(id_: str) -> bool:
    return bool(id_ and len(id_) < 50 and (len(id_) >= 5 or re.search(r"[-_]", id_))
                and not re.search(r"\d{3,}|^[0-9]|[:.]", id_) and not _generated_id(id_))


def _css_ident(value: str) -> str:
    out = []
    for i, ch in enumerate(value or ""):
        if ch.isalnum() or ch in "_-":
            if i == 0 and ch.isdigit():
                out.append(f"\\{ord(ch):x} ")
            else:
                out.append(ch)
        else:
            out.append("\\" + ch)
    return "".join(out)


def _classes(node: _HTMLNode) -> list[str]:
    return [c for c in (node.attrs.get("class") or "").split() if _ok_class(c)]


def _one(node: _HTMLNode) -> str:
    tag = node.tag
    id_ = node.attrs.get("id", "")
    if _ok_id(id_):
        return tag + "#" + _css_ident(id_)
    cls = "".join("." + _css_ident(c) for c in _classes(node)[:2])
    return tag + cls


def _css_unescape(token: str) -> str:
    def repl(m):
        if m.group(1):
            try:
                return chr(int(m.group(1), 16))
            except ValueError:
                return ""
        return m.group(2) or ""
    return re.sub(r"\\([0-9a-fA-F]{1,6})\s?|\\(.)", repl, token)


def _matches_simple(node: _HTMLNode, simple: str) -> bool:
    m = re.match(r"^([a-zA-Z][a-zA-Z0-9_-]*)?((?:[#.](?:\\.|[^.#\s>]+))*)$", simple or "")
    if not m or node.tag == "#document":
        return False
    tag, tail = m.group(1) or "", m.group(2) or ""
    if tag and node.tag != tag.lower():
        return False
    pos = 0
    for tm in re.finditer(r"([#.])((?:\\.|[^.#\s>])+)", tail):
        if tm.start() != pos:
            return False
        value = _css_unescape(tm.group(2))
        if tm.group(1) == "#":
            if node.attrs.get("id", "") != value:
                return False
        elif value not in (node.attrs.get("class") or "").split():
            return False
        pos = tm.end()
    return pos == len(tail)


def _matches_selector(node: _HTMLNode, selector: str) -> bool:
    parts = (selector or "").split()
    if not parts or any(">" in part for part in parts) or not _matches_simple(node, parts[-1]):
        return False
    cur = node.parent
    for part in reversed(parts[:-1]):
        while cur is not None and not _matches_simple(cur, part):
            cur = cur.parent
        if cur is None:
            return False
        cur = cur.parent
    return True


def _count_selector(root: _HTMLNode, selector: str) -> int:
    try:
        return sum(1 for node in _elements(root) if _matches_selector(node, selector))
    except Exception:
        return -1


def _uniq(node: _HTMLNode, root: _HTMLNode, max_depth: int = 5) -> str:
    parts = [_one(node)]
    sel = parts[0]
    if _count_selector(root, sel) == 1:
        return sel
    cur = node.parent
    semantic = {"main", "article", "header", "footer", "nav", "aside", "table", "form", "ul", "ol", "dl", "section"}
    for _depth in range(max_depth):
        if cur is None or cur is root or cur.tag == "#document":
            break
        part = _one(cur)
        if part == cur.tag and cur.tag not in semantic:
            cur = cur.parent
            continue
        sel = part + " " + sel
        if _count_selector(root, sel) == 1:
            return sel
        if "#" in part:
            break
        cur = cur.parent
    return sel


def _first_tag(root: _HTMLNode, tag: str) -> _HTMLNode | None:
    return next((n for n in _elements(root) if n.tag == tag), None)


def _main_node(root: _HTMLNode) -> tuple[_HTMLNode, str]:
    body = _first_tag(root, "body") or root
    main = body
    for node in _elements(root):
        cls = set((node.attrs.get("class") or "").split())
        marker = (node.tag == "main" or node.attrs.get("role") == "main"
                  or node.attrs.get("id") in ("content", "main", "bodyContent")
                  or bool(cls & {"page_inner", "content"}))
        if marker and len(_text(node)) > 200:
            main = node
            break
    return main, "body" if main is body else _one(main)


def _chromeish(node: _HTMLNode) -> bool:
    cur = node
    while cur is not None:
        if cur.tag in ("nav", "form", "label") or cur.attrs.get("role") == "navigation":
            return True
        if set((cur.attrs.get("class") or "").split()) & {"vector-menu", "vector-dropdown", "mw-portlet"}:
            return True
        cur = cur.parent
    return False


def _static_title(root: _HTMLNode) -> str:
    title = _first_tag(root, "title")
    return _ws(" ".join(title.text_parts))[:200] if title else ""


def _skeleton(body: _HTMLNode) -> list[str]:
    seen, out = set(), []
    for n, node in enumerate(_elements(body)):
        if n >= 6000 or len(out) >= 1500:
            break
        if node.tag in _STATIC_SKIP_SKEL:
            continue
        id_ = node.attrs.get("id", "")
        if _ok_id(id_):
            token = node.tag + "#" + id_
            if token not in seen:
                seen.add(token)
                out.append(token)
        for c in _classes(node):
            token = node.tag + "." + c
            if token not in seen:
                seen.add(token)
                out.append(token)
    return out


def _heading_data(main: _HTMLNode, root: _HTMLNode) -> list[dict]:
    return [{"sel": _uniq(h, root), "tag": h.tag, "text": _cut(_text(h), 100)}
            for h in (n for n in _elements(main) if n.tag in ("h1", "h2", "h3"))][:20]


def _label_texts(root: _HTMLNode) -> tuple[dict[str, str], dict[int, str]]:
    by_for, by_node = {}, {}
    for label in (n for n in _elements(root) if n.tag == "label"):
        text = _cut(_text(label), 50)
        if label.attrs.get("for"):
            by_for[label.attrs["for"]] = text
        by_node[id(label)] = text
    return by_for, by_node


def _static_input(node: _HTMLNode, root: _HTMLNode, labels_for: dict[str, str]) -> dict:
    typ = (node.attrs.get("type") or ("text" if node.tag == "input" else node.tag)).lower()
    label = ""
    if node.attrs.get("id") and labels_for.get(node.attrs["id"]):
        label = labels_for[node.attrs["id"]]
    else:
        cur = node.parent
        while cur is not None:
            if cur.tag == "label":
                label = _cut(_text(cur), 50)
                break
            cur = cur.parent
    value = node.attrs.get("value", "") if node.tag != "textarea" else _text(node, include_hidden=True)
    sensitive_value = typ == "password" or "password" in (node.attrs.get("autocomplete") or "").lower()
    out = {
        "sel": _uniq(node, root), "visible": not _hidden(node) and typ != "hidden",
        "name": node.attrs.get("name", ""), "id": node.attrs.get("id", ""), "type": typ,
        "placeholder": node.attrs.get("placeholder", ""), "aria": node.attrs.get("aria-label", ""),
        "label": label, "value": "" if sensitive_value else _cut(value, 40),
        "readonly": "readonly" in node.attrs, "widget": None,
    }
    if node.tag == "select":
        options = []
        for opt in (c for c in _elements(node) if c.tag == "option"):
            if "disabled" in opt.attrs and "hidden" in opt.attrs:
                continue
            options.append(_cut(_text(opt), 30) + (" (disabled)" if "disabled" in opt.attrs else ""))
            if len(options) >= 15:
                break
        out["options"] = options
    return out


def _submit_control(form: _HTMLNode) -> _HTMLNode | None:
    controls = [n for n in _elements(form)
                if n.tag == "button" or (n.tag == "input" and (n.attrs.get("type") or "text").lower()
                                         in ("submit", "image", "button"))]
    if not controls:
        return None
    def said(n):
        return bool(_ws(_text(n) or n.attrs.get("value", "")))
    def is_submit(n):
        typ = (n.attrs.get("type") or ("submit" if n.tag == "button" else "text")).lower()
        return typ in ("submit", "image")
    for pred in (lambda n: is_submit(n) and not _hidden(n) and said(n),
                 lambda n: is_submit(n) and not _hidden(n),
                 lambda n: n.tag == "button" and not _hidden(n) and said(n),
                 lambda n: n.tag == "button" and not _hidden(n),
                 lambda n: not _hidden(n), is_submit, lambda n: n.tag == "button", lambda n: True):
        hit = next((n for n in controls if pred(n)), None)
        if hit is not None:
            return hit
    return None


def _static_forms(root: _HTMLNode, main: _HTMLNode) -> list[dict]:
    labels_for, _ = _label_texts(root)
    forms = [n for n in _elements(root) if n.tag == "form" and not _hidden(n)]
    loose = [n for n in _elements(main) if n.tag in ("input", "select", "textarea")
             and (n.attrs.get("type") or "").lower() != "hidden" and not _hidden(n)
             and not any((anc.tag == "form") for anc in _ancestors(n))]
    if len(loose) >= 2:
        box = loose[0].parent
        while box is not None and box is not main and not all(_contains(box, i) for i in loose):
            box = box.parent
        while box is not None and box is not main and not any(
                n.tag == "button" or (n.tag == "input" and (n.attrs.get("type") or "").lower() in ("submit", "image"))
                for n in _elements(box)):
            box = box.parent
        pseudo = box if box is not None and _contains(main, box) else main
        if pseudo is not None and pseudo not in forms:
            forms.append(pseudo)
    out = []
    for form in forms:
        method = (form.attrs.get("method") or "get").lower()
        inputs = [_static_input(n, root, labels_for) for n in _elements(form)
                  if n.tag in ("input", "select", "textarea") and (n.attrs.get("type") or "").lower() != "hidden"][:24]
        hidden = []
        for inp in (n for n in _elements(form) if n.tag == "input" and (n.attrs.get("type") or "").lower() == "hidden"):
            name = inp.attrs.get("name", "")
            if not name or _STATIC_SENSITIVE_HIDDEN.search(name):
                continue
            value = inp.attrs.get("value", "")
            hidden.append([name, value] if method == "get" and len(value) <= 120 else [name])
            if len(hidden) >= 12:
                break
        submit = _submit_control(form)
        out.append({
            "sel": _uniq(form, root), "method": method, "action": form.attrs.get("action", ""),
            "inputs": inputs, "hidden": hidden,
            "submit": _uniq(submit, root) if submit is not None else None,
            "submit_text": _cut(_text(submit) or submit.attrs.get("value", ""), 30) if submit is not None else None,
        })
    return out


def _ancestors(node: _HTMLNode):
    cur = node.parent
    while cur is not None:
        yield cur
        cur = cur.parent


def _hash_route(url: str) -> bool:
    fragment = url.split("#", 1)[1] if "#" in url else ""
    return fragment.startswith(("/", "!"))


def _pagination_hint(a: _HTMLNode) -> dict | None:
    rel = (a.attrs.get("rel") or "").lower().split()
    aria = _cut(a.attrs.get("aria-label") or a.attrs.get("title") or "", 60)
    text = _cut(_text(a), 40)
    words = (aria + " " + text).lower()
    token_text = " ".join((x.attrs.get("id", "") + " " + x.attrs.get("class", "")).strip()
                          for x in [a, *list(_ancestors(a))[:3]])
    pager = bool(re.search(r"(?:^|[^a-z])(pager|pagination|pagenav|page-nav|page_nav|pages)(?:[^a-z]|$)", token_text, re.I))
    numeric = bool(re.fullmatch(r"\d{1,4}", text))
    kind = ""
    if "next" in rel or re.search(r"\bnext\b|older|›|»", words):
        kind = "next"
    elif "prev" in rel or "previous" in rel or re.search(r"\bprev(?:ious)?\b|newer|‹|«", words):
        kind = "prev"
    elif numeric and pager:
        kind = "page"
    elif pager:
        kind = "pager"
    if not kind:
        return None
    return {"kind": kind, "rel": " ".join(rel), "aria": aria, "text": text, "numeric": numeric,
            "pager": pager, "suffix": ""}


def _static_links(root: _HTMLNode, body: _HTMLNode, final_url: str) -> tuple[list[dict], list[dict], list[dict], list[dict]]:
    links, groups_by_sel, pagination, artifacts = [], defaultdict(lambda: {"hrefs": [], "texts": [], "pagination": [], "downloads": []}), [], []
    artifact_seen = set()

    def box(node):
        if _ok_id(node.attrs.get("id", "")):
            return node.tag + "#" + _css_ident(node.attrs["id"])
        cls = "".join("." + _css_ident(c) for c in _classes(node)[:2])
        return node.tag + cls if cls else None

    for a in (n for n in _elements(root) if n.tag == "a" and n.attrs.get("href")):
        raw = a.attrs.get("href", "")
        if raw.strip().lower().startswith("javascript:"):
            continue
        href = urljoin(final_url, raw)
        same_page_anchor = ("#" in href and not _hash_route(href)
                            and href.split("#", 1)[0] == final_url.split("#", 1)[0])
        if not href or same_page_anchor:
            continue
        text = _cut(_text(a) or a.attrs.get("title", ""), 50)
        hint = _pagination_hint(a)
        if hint and len(pagination) < 80:
            pagination.append({"href": href, **hint})
        download = "download" in a.attrs
        artifact = _STATIC_ARTIFACT_EXT.search(urlparse(href).path)
        if (artifact or download) and href not in artifact_seen and len(artifacts) < 120:
            artifact_seen.add(href)
            artifacts.append({"url": href, "text": _cut(text or a.attrs.get("title", ""), 80),
                              "ext": artifact.group(1).lower() if artifact else ""})
        if len(links) < 120:
            links.append({"text": _cut(text, 80), "href": href})
        container = a.parent
        cs = None
        while container is not None and container is not body and not (cs := box(container)):
            container = container.parent
        group_sel = (cs or "body") + " " + _one(a)
        group = groups_by_sel[group_sel]
        if len(group["hrefs"]) < 80:
            group["hrefs"].append(href)
            group["texts"].append(text)
            group["pagination"].append(hint)
            group["downloads"].append(download)
    groups = []
    for sel, group in groups_by_sel.items():
        if _count_selector(root, sel) > 0:
            groups.append({"sel": sel, **group})
    groups.sort(key=lambda g: -len(g["hrefs"]))
    return links, groups[:120], pagination, artifacts


def _cell_texts(row: _HTMLNode) -> list[str]:
    return [_cut(_text(c), 80) for c in row.children if c.tag in ("td", "th")]


def _static_tables(main: _HTMLNode) -> list[dict]:
    out = []
    for table in (n for n in _elements(main) if n.tag == "table"):
        if _hidden(table) or _chromeish(table):
            continue
        rows = [n for n in _elements(table) if n.tag == "tr" and not any(anc.tag == "table" and anc is not table for anc in _ancestors(n))]
        headers = []
        start = 0
        thead = next((c for c in table.children if c.tag == "thead"), None)
        head_row = next((n for n in (thead.children if thead else []) if n.tag == "tr"), None)
        if head_row is not None:
            headers = _cell_texts(head_row)
            start = rows.index(head_row) + 1 if head_row in rows else 0
        if not headers and rows:
            first = [c for c in rows[0].children if c.tag in ("td", "th")]
            if first and all(c.tag == "th" for c in first):
                headers = [_cut(_text(c), 60) for c in first]
                start = 1
        sample_rows = []
        for row in rows[start:]:
            cells = _cell_texts(row)
            if any(cells):
                sample_rows.append(cells[:12])
            if len(sample_rows) >= 3:
                break
        if any(headers) or sample_rows:
            out.append({"headers": [_cut(h, 60) for h in headers[:12]], "sample_rows": sample_rows})
        if len(out) >= 4:
            break
    return out


def _static_kv_tables(root: _HTMLNode) -> list[dict]:
    out = []
    for table in (n for n in _elements(root) if n.tag in ("table", "dl")):
        rows = []
        if table.tag == "table":
            for tr in (n for n in _elements(table) if n.tag == "tr"):
                cells = [c for c in tr.children if c.tag in ("td", "th")]
                th = next((c for c in cells if c.tag == "th"), None)
                td = next((c for c in cells if c.tag == "td"), None)
                if th is not None and td is not None and _text(th) and _text(td):
                    rows.append([_cut(_text(th), 40), _cut(_text(td), 60)])
                elif len(cells) == 2 and all(c.tag == "td" for c in cells) and _text(cells[0]) and _text(cells[1]):
                    rows.append([_cut(_text(cells[0]), 40), _cut(_text(cells[1]), 60)])
        else:
            children = table.children
            for i, child in enumerate(children):
                dt = dd = None
                if child.tag == "dt":
                    dt = child
                    dd = next((x for x in children[i + 1:] if x.tag in ("dd", "dt") and (x.tag == "dd")), None)
                else:
                    dt = next((x for x in child.children if x.tag == "dt"), None)
                    dd = next((x for x in child.children if x.tag == "dd"), None)
                if dt is not None and dd is not None and _text(dt) and _text(dd):
                    rows.append([_cut(_text(dt), 40), _cut(_text(dd), 60)])
        if len(rows) >= 3:
            out.append({"sel": _uniq(table, root), "rows": rows[:14], "n_rows": len(rows)})
        if len(out) >= 4:
            break
    return out


def _scan_item_fields(row: _HTMLNode) -> list[dict]:
    fields, seen = [], set()
    is_row = row.tag == "tr"
    for node in _elements(row):
        if len(fields) >= 10:
            break
        tag = node.tag
        text = _text(node)
        cell = is_row and node.parent is row and tag in ("td", "th")
        has_attr = node.attrs.get("title") or node.attrs.get("alt") or node.attrs.get("href")
        if (not text and not has_attr and not node.attrs.get("class")) or (len(node.children) > 2 and tag != "a" and not cell):
            continue
        rel = _one(node)
        if sum(1 for x in _elements(row) if _matches_simple(x, rel)) != 1:
            if not cell:
                continue
            index = list(node.parent.children).index(node) + 1 if node in node.parent.children else 1
            rel = f":scope > {tag}:nth-child({index})"
        if rel in seen:
            continue
        seen.add(rel)
        field = {"rel": rel, "tag": tag, "text": _cut(text, 60)}
        if node.attrs.get("title"):
            field["title"] = node.attrs["title"]
        if node.attrs.get("href"):
            field["href"] = _cut(node.attrs["href"], 80)
        if node.attrs.get("class"):
            field["cls"] = _cut(node.attrs["class"], 40)
        fields.append(field)
    return fields


def _static_item_groups(main: _HTMLNode, root: _HTMLNode) -> list[dict]:
    groups, seen = [], set()
    for parent in _elements(main):
        children = list(parent.children)
        if len(children) < 3 or _chromeish(parent) or _hidden(parent):
            continue
        by_shape = defaultdict(list)
        for child in children:
            by_shape[_one(child)].append(child)
        for child_sel, items in by_shape.items():
            if len(items) < 3 or not _text(items[0]):
                continue
            item_sel = _uniq(parent, root) + " > " + child_sel
            if item_sel in seen:
                continue
            seen.add(item_sel)
            fields = []
            for row in (items[:3] if items[0].tag == "tr" else items[:1]):
                for field in _scan_item_fields(row):
                    if field["rel"] not in {f["rel"] for f in fields}:
                        fields.append(field)
                    if len(fields) >= 10:
                        break
            group = {"item_sel": item_sel, "count": len(items), "sample_text": _cut(_text(items[0]), 100),
                     "second_text": _cut(_text(items[1]), 60), "fields": fields}
            if items[0].tag == "tr":
                table = next((a for a in _ancestors(items[0]) if a.tag == "table"), None)
                header_row = next((n for n in (_elements(table) if table else []) if n.tag == "tr"), None)
                headers = []
                if header_row is not None:
                    cells = [c for c in header_row.children if c.tag in ("td", "th")]
                    if cells and all(c.tag == "th" for c in cells):
                        headers = [_cut(_text(c), 60) for c in cells]
                if any(headers):
                    group["table_headers"] = headers
            groups.append(group)
            if len(groups) >= 12:
                return groups
    return groups


def _static_heading_groups(main: _HTMLNode, main_sel: str) -> list[dict]:
    out = []
    for tag in ("h2", "h3"):
        items = [n for n in _elements(main) if n.tag == tag]
        if len(items) >= 2:
            out.append({"item_sel": main_sel + " " + tag, "count": len(items),
                        "samples": [_cut(_text(n), 40) for n in items[:6]]})
    return out


def _static_text_leaves(main: _HTMLNode, root: _HTMLNode) -> list[dict]:
    leaves, seen = [], set()
    skip = {"script", "style", "a", "li", "td", "tr", "tbody", "table", "ul", "ol", "input", "label",
            "button", "select", "header"}
    for node in _elements(main):
        if len(leaves) >= 40:
            break
        tag = node.tag
        if tag in skip or _chromeish(node) or _hidden(node) or any(a.tag == "sup" for a in _ancestors(node)):
            continue
        if len(node.children) == 1 and _text(node.children[0]) == _text(node) and tag == "div":
            continue
        if not (node.attrs.get("id") or node.attrs.get("class")) and not re.match(r"^h[1-4]$|^p$|^pre$", tag):
            continue
        if any(a.tag == "table" for a in _ancestors(node)):
            continue
        text = _text(node)
        class_only = (not text and isinstance(node.attrs.get("class"), str)
                      and len(node.attrs.get("class", "").split()) >= 2 and len(node.children) <= 6)
        if ((not text and not class_only) or (len(text) > 160 and tag not in ("p", "pre"))
                or (len(text) > 3000 and tag != "pre") or len(node.children) > 6):
            continue
        sel = _uniq(node, root)
        if sel in seen:
            continue
        count = _count_selector(root, sel)
        if count < 1 or count > 3:
            continue
        seen.add(sel)
        leaves.append({"sel": sel, "text": _cut(text, 80), "count": count,
                       "cls": _cut(node.attrs.get("class", ""), 40)})
    return leaves


def _static_buttons(main: _HTMLNode, root: _HTMLNode) -> list[dict]:
    out = []
    for node in _elements(main):
        role = node.attrs.get("role", "")
        if node.tag != "button" and role not in ("button", "tab", "switch", "spinbutton"):
            continue
        if _hidden(node) or any(a.tag in ("nav", "header", "footer") or a.attrs.get("role") == "navigation"
                                for a in _ancestors(node)):
            continue
        out.append({"sel": _uniq(node, root), "tag": node.tag, "role": role if node.tag != "button" else node.attrs.get("role", ""),
                    "text": _cut(_text(node), 40),
                    "aria": _cut(node.attrs.get("aria-label") or node.attrs.get("title") or "", 60)})
        if len(out) >= 24:
            break
    return out


def _plain_text_page(body: str, final_url: str, requested_url: str, ctype: str) -> dict:
    raw = (body or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    text = _ws(raw)
    return {
        "url": final_url, "final_url": final_url, "requested_url": requested_url, "status": 200,
        "title": "", "lang": "", "body_classes": [], "skeleton": [], "forms": [], "link_groups": [],
        "links": [], "headings": [], "heading_groups": [], "item_groups": [], "kv_tables": [],
        "text_leaves": ([{"sel": "pre", "text": _cut(text, 80), "count": 1, "cls": ""}] if text else []),
        "buttons": [], "terminal_artifacts": [], "pagination": [], "tables": [], "network": [],
        "shape": _crawl.shape(final_url), "content_type": ctype, "load_s": 0.0,
        "text_preview": raw[:3000], "static_bootstrap": "plain_text",
    }


def _html_bootstrap_page(body: str, final_url: str, requested_url: str, ctype: str) -> tuple[dict | None, str]:
    parser = _StaticHTMLParser()
    try:
        parser.feed(body)
        parser.close()
    except Exception:
        return None, "unparseable HTML"
    root = parser.root
    body_node = _first_tag(root, "body") or root
    main, main_sel = _main_node(root)
    visible = _text(main)
    if len(visible) < 80 and parser.has_script:
        return None, "client-rendered shell"
    headings = _heading_data(main, root)
    forms = _static_forms(root, main)
    links, link_groups, pagination, artifacts = _static_links(root, body_node, final_url)
    tables = _static_tables(main)
    buttons = _static_buttons(main, root)
    if not visible and not (forms or links or tables or buttons):
        return None, "empty static page"
    html_node = _first_tag(root, "html")
    page = {
        "url": final_url, "final_url": final_url, "requested_url": requested_url, "status": 200,
        "title": _static_title(root), "lang": (html_node.attrs.get("lang", "") if html_node else ""),
        "body_classes": _classes(body_node)[:30] if body_node.tag == "body" else [],
        "skeleton": _skeleton(body_node), "forms": forms, "link_groups": link_groups, "links": links,
        "headings": headings, "heading_groups": _static_heading_groups(main, main_sel),
        "item_groups": _static_item_groups(main, root), "kv_tables": _static_kv_tables(root),
        "text_leaves": _static_text_leaves(main, root), "buttons": buttons,
        "terminal_artifacts": artifacts, "pagination": pagination, "tables": tables, "network": [],
        "shape": _crawl.shape(final_url), "content_type": ctype, "load_s": 0.0,
        "text_preview": visible[:3000], "static_bootstrap": "html",
    }
    return page, ""


def _bootstrap_content_kind(ctype: str, body: str) -> str:
    base = (ctype or "").split(";", 1)[0].strip().lower()
    if base in ("text/plain", "text/csv", "application/json"):
        return "text/plain"
    if base in ("text/html", "application/xhtml+xml") or base.endswith("+html"):
        return "html"
    if not base and re.search(r"(?is)<\s*(?:html|body|head|main|article|form|h1|pre)\b", body or ""):
        return "html"
    return ""


_INLINE_STATIC_SEED_EXT = re.compile(r"\.(?:txt|json|csv)$", re.I)


def _inline_static_seed_url(url: str) -> bool:
    """Explicitly named inline documents eligible for the same seed exception as .txt."""
    try:
        return bool(_INLINE_STATIC_SEED_EXT.search(urlparse(url).path))
    except ValueError:
        return False


def _inline_static_seed_denied(cfg: dict, url: str) -> bool:
    """Deny check for an explicit inline-data seed, ignoring only its document extension.

    Sensitive path and action rules still apply exactly as seed_denied applies them; stripping the
    extension merely keeps an operator-supplied .json/.csv/.txt document from being rejected as a
    binary download before the probe's inline content type can be considered.
    """
    if cfg.get("deny") != DEFAULT_DENY or not _inline_static_seed_url(url):
        return seed_denied(cfg, url)
    try:
        parsed = urlparse(url)
    except ValueError:
        return seed_denied(cfg, url)
    extensionless = _INLINE_STATIC_SEED_EXT.sub("", parsed.path, count=1)
    return seed_denied(cfg, parsed._replace(path=extensionless).geturl())


def _bootstrap_allowed_target(cfg: dict, requested_url: str, final_url: str,
                              allowed_hosts: tuple[str, ...] | None) -> bool:
    """Scope check for the HTTP bootstrap's final URL, with the explicit-seed inline-document exception
    only where the crawler gives that same exception. Redirects otherwise remain subject to the ordinary
    deny list."""
    if allowed_hosts is not None and not siteprobe.host_allowed(final_url, allowed_hosts):
        return False
    canonical = next((u for u in [cfg.get("base_url"), *(cfg.get("seeds") or [])] if u), None)
    if not canonical or not same_host(final_url, canonical):
        return False
    if not re.search(cfg["allow"], final_url):
        return False
    same_document = _crawl.canonical_url(final_url) == _crawl.canonical_url(requested_url)
    explicit_static = same_document or _inline_static_seed_url(requested_url)
    denied = _inline_static_seed_denied(cfg, final_url) if explicit_static else bool(re.search(cfg["deny"], final_url))
    return not denied


def _single_page_bootstrap(site: str, cfg: dict, probe: dict, requested_url: str,
                           robots, allowed_hosts: tuple[str, ...] | None) -> tuple[dict | None, str]:
    """(crawl payload, rejection reason). A payload is a complete crawl-shaped document containing one
    statically digested page; no browser is launched or needed for it."""
    if not isinstance(probe, dict) or probe.get("verdict") != "ok" or probe.get("status") != 200:
        return None, "probe is not HTTP 200 ok"
    body = probe.get("body_text")
    if not isinstance(body, str) or not body.strip():
        return None, "probe body is empty or unavailable"
    if siteprobe.verdict(200, probe.get("title") or "", "", body) != "ok":
        return None, "challenge or interstitial page"
    if urlparse(requested_url).fragment.startswith(("/", "!")):
        return None, "fragment-routed pages require a browser"
    final_url = probe.get("final_url") or probe.get("url") or requested_url
    ctype = (probe.get("content_type") or "").split(";", 1)[0].strip().lower()
    kind = _bootstrap_content_kind(ctype, body)
    if not kind:
        return None, "content is not inline HTML, XHTML, text, CSV or JSON"
    if not _bootstrap_allowed_target(cfg, requested_url, final_url, allowed_hosts):
        return None, "final URL is outside crawl policy"
    if robots is not None and not robots.allowed(final_url):
        return None, "robots.txt disallow rule"
    if kind == "text/plain":
        page = _plain_text_page(body, final_url, requested_url, ctype or "text/plain")
        why = ""
    else:
        page, why = _html_bootstrap_page(body, final_url, requested_url, ctype or "text/html")
    if page is None:
        return None, why or "unusable static page"
    origin = urlparse(final_url)._replace(path="", params="", query="", fragment="").geturl()
    delay = robots.delay(final_url) if robots is not None else 0.0
    now = time.monotonic()
    artifacts = [{**a, "source": final_url} for a in (page.get("terminal_artifacts") or [])]
    _remember_static_bootstrap(body, final_url, requested_url, ctype)
    probe_requests = 1 + len(probe.get("redirect_chain") or []) if isinstance(probe, dict) else 1
    payload = {"site": site, "base_url": cfg.get("base_url"), "pages": [page], "probes": [], "errors": [],
               "blocks": [], "terminal_artifacts": artifacts, "robot_delay_s": delay,
               "robot_delays_by_origin": {origin: delay} if delay else {},
               "last_navigation_monotonic": now,
               "last_navigation_by_origin": {origin: now} if delay else {},
               "crawl_s": 0.0, "bootstrap": "single_page_http",
               "crawl_audit": {"complete": True, "total_requests": probe_requests, "write_requests": 0}}
    return payload, ""


def _bootstrap_probe_url(cfg: dict, start_url: str | None, fallback: str) -> str:
    """The task seed when it is one of the config's explicit seeds, otherwise the preflight seed."""
    if start_url:
        wanted = _seed_url(start_url)
        for seed in cfg.get("seeds") or []:
            if _seed_url(seed) == wanted:
                return wanted
    return fallback



def _accepted_kwargs(fn, kwargs: dict) -> dict:
    """Drop optional fast-mode kwargs a test double with the old fixed signature cannot accept."""
    if not kwargs:
        return kwargs
    try:
        params = inspect.signature(fn).parameters.values()
    except (TypeError, ValueError):
        return kwargs
    params = list(params)
    if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params):
        return kwargs
    return {k: v for k, v in kwargs.items() if any(p.name == k for p in params)}


def retry_s() -> float:
    try:
        return float(os.environ.get("ATLAS_AUTOMAP_RETRY_S", "900"))
    except ValueError:
        return 900.0


def _seed_url(url: str) -> str:
    """Canonical seed identity: lowercase scheme/host, no default port, root path; noise fragments stripped,
    while #/route and #!route remain distinct SPA locations."""
    try:
        p = urlparse(url)
    except ValueError:
        return url.split("#", 1)[0]
    scheme = p.scheme.lower()
    try:
        port = p.port
    except ValueError:
        port = None
    host = (p.hostname or "").lower()
    if host:
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        userinfo = ""
        if p.username:
            userinfo = p.username
            if p.password is not None:
                userinfo += ":" + p.password
            userinfo += "@"
        netloc = userinfo + host
        default_port = {"http": 80, "https": 443}.get(scheme)
        if port is not None and port != default_port:
            netloc += f":{port}"
    else:
        netloc = p.netloc.lower()
    fragment = p.fragment if p.fragment.startswith(("/", "!")) else ""
    return p._replace(scheme=scheme, netloc=netloc, path=p.path or "/", fragment=fragment).geturl()


def _canonical_site_seed(site: str) -> str:
    """Root URL of the configured site key, used when a first-contact start URL is outside that site's scope."""
    host = site.split("#", 1)[0]
    try:
        name = urlparse("//" + host).hostname or host
    except ValueError:
        name = host
    local = name in ("localhost", "127.0.0.1", "::1", "test") or name.endswith(".test")
    return _seed_url(f"{'http' if local else 'https'}://{host}/")


def _seed_in_scope(cfg: dict, url: str, allowed_hosts: tuple[str, ...] | None = None) -> bool:
    """A seed is in scope only on the config's own host (or its www./non-www. spelling). The broad auto-config
    allow regex intentionally covers subdomains for discovered links, but shared-hosting neighbours must never
    become seeds merely because that regex matches them."""
    if allowed_hosts is not None and not siteprobe.host_allowed(url, allowed_hosts):
        return False
    p = urlparse(url)
    if p.scheme not in ("http", "https") or not p.netloc or p.username or p.password:
        return False
    canonical = next((u for u in [cfg.get("base_url"), *(cfg.get("seeds") or [])] if u), None)
    if not canonical or not same_host(url, canonical):
        return False
    return bool(re.search(cfg["allow"], url)) and not _inline_static_seed_denied(cfg, url)


def with_seed(cfg: dict, url: str, allowed_hosts: tuple[str, ...] | None = None) -> tuple[dict, bool]:
    """(config, changed): an auto config with the task's start URL appended as a seed, when it is a same-host
    http(s) page the config does not have yet and there is room. Hand-written configs are never changed."""
    url = _seed_url(url)
    seeds = list(dict.fromkeys(_seed_url(s) for s in (cfg.get("seeds") or [])))
    if (not cfg.get("auto") or url in seeds or len(seeds) >= MAX_SEEDS
            or not _seed_in_scope(cfg, url, allowed_hosts)):
        return cfg, False
    return {**cfg, "seeds": seeds + [url]}, True


def _operator_scoped_cfg(cfg: dict, allowed_hosts: tuple[str, ...] | None) -> tuple[dict, list[str]]:
    """A copy of cfg whose explicit seeds are inside the exact operator envelope, plus the rejected seeds."""
    if allowed_hosts is None:
        return cfg, []
    seeds, blocked = [], []
    for raw in cfg.get("seeds") or []:
        seed = _seed_url(raw)
        if siteprobe.host_allowed(seed, allowed_hosts):
            if seed not in seeds:
                seeds.append(seed)
        else:
            blocked.append(str(raw))
    if seeds == list(cfg.get("seeds") or []):
        return cfg, blocked
    return {**cfg, "seeds": seeds}, blocked


def _prune_failed(now: float | None = None) -> None:
    now = time.time() if now is None else now
    ttl = retry_s()
    with _GUARD:
        for key, (when, _) in list(_FAILED.items()):
            if now - when >= ttl:
                _FAILED.pop(key, None)


def _remember_failure(key: tuple, info: dict) -> None:
    with _GUARD:
        _prune_failed()
        _FAILED[key] = (time.time(), dict(info))


def _forget_site_failures(site: str) -> None:
    with _GUARD:
        for key in list(_FAILED):
            if key[0] == site:
                _FAILED.pop(key, None)


def _crawl_block(site: str) -> str | None:
    """External reason when every page the crawl kept is a challenge, a refusal or a server error."""
    from .mapper import DATA
    p = DATA / f"crawl_{safe_site_filename(site)}.json"
    if not p.exists():
        return None
    crawl = json.loads(p.read_text(encoding="utf-8"))
    pages = crawl.get("pages", [])
    if not pages and crawl.get("errors"):
        # Nothing loaded in the browser while a plain GET of the start URL worked (checked before crawling): the site
        # refuses the browser (e.g. adaic.org resets HTTP/2 for headless Chromium). Not bypassed.
        e = crawl["errors"][0]
        return f"browser_blocked: {e['error'][:160]} (plain HTTP gets the page; not bypassed)"
    bad = []
    for pg in pages:
        v = siteprobe.verdict(pg.get("status"), pg.get("title") or "")
        if v == "ok":
            return None
        bad.append((v, pg.get("status"), pg.get("title")))
    if not bad:
        return None
    v, st, ti = bad[0]
    return f"{'bot_challenge' if v == 'refused' else v}: HTTP {st}" + (f" ({ti!r})" if ti else "") + \
        f" on all {len(bad)} crawled page(s)"


def _crawl_block_detail(site: str) -> dict | None:
    """Structured external detail for the crawl-block cases reported by _crawl_block."""
    from .mapper import DATA
    p = DATA / f"crawl_{safe_site_filename(site)}.json"
    if not p.exists():
        return None
    try:
        crawl = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    pages = crawl.get("pages", [])
    if not pages and crawl.get("errors"):
        e = crawl["errors"][0]
        return {"kind": "browser_blocked", "status": None, "url": e.get("url"), "stage": "crawl",
                "evidence": e.get("error", "")[:200]}
    bad = []
    for pg in pages:
        v = siteprobe.verdict(pg.get("status"), pg.get("title") or "")
        if v == "ok":
            return None
        bad.append((v, pg))
    if not bad:
        return None
    v, pg = bad[0]
    return {"kind": "bot_challenge" if v == "refused" else v, "status": pg.get("status"),
            "url": pg.get("url"), "stage": "crawl",
            "evidence": ((pg.get("title") or "") + f" on all {len(bad)} crawled page(s)")[:200]}


def _crawl_blocks(site: str) -> list[dict]:
    from .mapper import DATA
    p = DATA / f"crawl_{safe_site_filename(site)}.json"
    if not p.exists():
        return []
    try:
        blocks = json.loads(p.read_text(encoding="utf-8")).get("blocks") or []
    except (OSError, json.JSONDecodeError):
        return []
    return [b for b in blocks if isinstance(b, dict)]


def _match_url_key(url: str) -> str:
    return _seed_url(url)


def _crawl_has_ok_page(site: str, start_url: str | None = None) -> bool:
    """True only when the crawl recorded a reachable HTTP-200 same-site page for the task's start URL."""
    from .mapper import DATA
    p = DATA / f"crawl_{safe_site_filename(site)}.json"
    if not p.exists():
        return False
    try:
        crawl = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    wanted = _match_url_key(start_url) if start_url else None
    canonical = _canonical_site_seed(site)
    for pg in crawl.get("pages") or []:
        ctype = pg.get("content_type") or ""
        readable = not ctype or _crawl.readable_document_content_type(ctype)
        if readable and pg.get("status") == 200 and siteprobe.verdict(pg.get("status"), pg.get("title") or "") == "ok":
            final_url = pg.get("url") or ""
            req_url = pg.get("requested_url") or ""
            urls = [u for u in (req_url, final_url) if u]
            if not urls or any(not same_host(u, canonical) for u in urls):
                continue
            if wanted and wanted not in {_match_url_key(u) for u in urls}:
                continue
            return True
    return False


def _crawl_readonly_audit_clean(site: str) -> bool:
    """True only when the crawl artifact carries a complete all-request audit with zero writes."""
    try:
        from . import mapper as mapper_mod
        path = mapper_mod.DATA / f"crawl_{site}.json"
        if not path.exists():
            return False
        doc = json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 - malformed/absent audit metadata is fail-closed
        return False
    audit = doc.get("crawl_audit") if isinstance(doc, dict) else None
    return bool(isinstance(audit, dict) and audit.get("complete") is True and int(audit.get("write_requests") or 0) == 0)


def ensure_map(site: str, start_url: str | None, mapper=None, log=lambda *a: None,
               allow_mutating_seed: bool = False, force: bool = False,
               allowed_hosts: tuple[str, ...] | None = None) -> tuple[dict | None, dict]:
    """(active map or None, info). info: {"mapped": bool, "external": reason|None, "error": str|None, "cost": $}.
    start_url is probed and may be crawled before the task runs, so callers must pass only a URL they know is safe
    to load read-only. A mutation-bearing URL must not be passed merely because loading it is the task's action;
    allow_mutating_seed is an explicit escape hatch for callers that intentionally accept that side effect.
    force=True attempts a fresh map even when an active map exists; callers use it only with staleness evidence."""
    info = {"mapped": False, "external": None, "external_detail": None, "blocks": [], "error": None, "cost": 0.0}
    # Explicit operator host caps stay exact (never silently widened before probe/crawl).
    envelope = siteprobe.normalize_allowed_hosts(allowed_hosts)
    if envelope is not None and not siteprobe.host_allowed(site.split("#", 1)[0], envelope):
        info["error"] = "host outside operator allowed host scope"
        info["denied"] = True
        return None, info
    m = store.get(site)
    if (m and not force) or not ON() or not start_url:
        if not m:
            info["error"] = "no active map" + ("" if start_url else " and no start URL")
        info["blocks"] = _crawl_blocks(site)
        return m, info
    if force:
        info["forced"] = True
        info["previous_map_version"] = m.get("version") if isinstance(m, dict) else None
    if auth.split(site)[1] != auth.ANON:  # never crawl a signed-in key without its sign-in, logout guard and deny list
        info["error"] = f"no active map for signed-in key {site}: automap maps anonymous sites only (map this login state first)"
        return None, info
    with _GUARD:
        lock = _LOCKS.setdefault(site, threading.Lock())
    with lock:
        m = store.get(site)  # another task mapped (or force-remapped) it while this one waited
        if m and (not force or not isinstance(m, dict) or m.get("version") != info.get("previous_map_version")):
            info["blocks"] = _crawl_blocks(site)
            return m, info
        from .sites import SITES, auto_config, register
        cfg = SITES.get(site)
        first_contact = not cfg or not cfg.get("seeds")
        if first_contact:
            seed_url = _seed_url(start_url)
            canonical_cfg = auto_config(_canonical_site_seed(site))
            cfg = auto_config(seed_url) if _seed_in_scope(canonical_cfg, seed_url, envelope) else canonical_cfg
            changed = True
        else:
            cfg, changed = with_seed(cfg, start_url, allowed_hosts=envelope)
        if envelope is not None:
            cfg, blocked_seeds = _operator_scoped_cfg(cfg, envelope)
            if not siteprobe.host_allowed(start_url, envelope):
                blocked_seeds = [start_url] + blocked_seeds
            if blocked_seeds:
                info["operator_blocked_seeds"] = blocked_seeds
            if not cfg.get("seeds"):
                info["error"] = "no seed URL inside operator allowed host scope"
                info["denied"] = True
                return None, info
        key = (site, tuple(sorted(dict.fromkeys(_seed_url(s) for s in cfg["seeds"]))), envelope)
        now = time.time()
        _prune_failed(now)
        hit = _FAILED.get(key)
        if hit and not force and now - hit[0] < retry_s():  # same seeds failed a moment ago: do not crawl them again
            cached = {**hit[1], "cost": 0.0, "cached": True, "error": (hit[1].get("error") or "automap failed") +
                      f" (these {len(cfg['seeds'])} seed(s) failed {now - hit[0]:.0f} s ago; not re-crawled "
                      "until ATLAS_AUTOMAP_RETRY_S passes or a task brings a new start URL)"}
            if not cached.get("external") and (hit[1].get("error") or "").startswith("mapped, but no template"):
                if _crawl_has_ok_page(site, start_url):
                    cached["no_usable_templates"] = True
                else:
                    cached.pop("no_usable_templates", None)
            else:
                cached.pop("no_usable_templates", None)
            return None, cached
        probe_url = (cfg.get("seeds") or [cfg.get("base_url")])[0]
        probe_kwargs = {"allowed_hosts": envelope} if envelope is not None else {}
        fast_mode = FAST_ON() or _concrete_start_url(start_url)
        robots = _crawl.Robots(log, allowed_hosts=envelope) if fast_mode else None
        if fast_mode and robots is not None:
            # Overlap the read-only robots.txt fetch with siteprobe.probe() to shave a full network RTT off cold automap.
            from concurrent.futures import ThreadPoolExecutor  # noqa: PLC0415
            with ThreadPoolExecutor(max_workers=2) as pool:
                f_probe = pool.submit(siteprobe.probe, probe_url, **probe_kwargs)
                f_rob = pool.submit(robots.allowed, probe_url)
                pre = f_probe.result()
                try:
                    f_rob.result()
                except Exception:  # noqa: BLE001 - robots check will be re-evaluated deterministically below
                    pass
        else:
            pre = siteprobe.probe(probe_url, **probe_kwargs)
        if pre.get("policy_blocked"):
            info["error"] = pre.get("error") or "pre-crawl probe blocked by the operator allowed host scope"
            info["denied"] = True
            if pre.get("blocked_redirect"):
                info["blocked_redirect"] = pre["blocked_redirect"]
            return None, info
        why = siteprobe.external_reason(pre)
        if why:  # down or challenged right now: do not crawl, do not cache a broken crawl
            info["external"] = why
            info["external_detail"] = siteprobe.external_detail(pre, stage="pre_crawl")
            return None, info
        bootstrap_data, bootstrap_reason = None, "fast bootstrap disabled"
        if fast_mode:
            bootstrap_url = _bootstrap_probe_url(cfg, start_url, probe_url)
            if robots is None:
                robots = _crawl.Robots(log, allowed_hosts=envelope)
            if _seed_url(bootstrap_url) != _seed_url(probe_url):
                # An appended seed must not be fetched before the crawler's robots check. The bootstrap is
                # strictly a reuse of the preflight probe body, never a second pre-crawl GET.
                bootstrap_data, bootstrap_reason = None, "task seed was not the preflight probe"
            else:
                bootstrap_data, bootstrap_reason = _single_page_bootstrap(
                    site, cfg, pre, bootstrap_url, robots, envelope)
            if bootstrap_data is not None:
                info["fast_bootstrap"] = "single_page_http"
                info["readonly_audit_clean"] = True
            elif bootstrap_reason:
                log(f"  fast bootstrap skipped: {bootstrap_reason}")
        if changed:
            register(site, cfg)
        try:
            if mapper is None:
                # Code-only labellers, called directly: nollm_map.map_site_nollm swaps llm.call process-wide,
                # which would break other tasks' model calls in a parallel batch.
                from . import mapper as _mapper
                from .nollm_map import MODEL_TAG, label_templates, site_actions
                fast_kwargs = {"fast": fast_mode}
                crawl_cfg = None
                if fast_mode:
                    crawl_cfg = fast_crawl_config(cfg, start_url=start_url)
                    if _concrete_start_url(start_url):
                        wanted = _seed_url(start_url)
                        seeds = list(crawl_cfg.get("seeds") or [])
                        if wanted in seeds:
                            crawl_cfg["seeds"] = [wanted] + [s for s in seeds if s != wanted]
                elif envelope is not None:
                    crawl_cfg = dict(cfg)
                if crawl_cfg is not None:
                    if envelope is not None:
                        crawl_cfg["allowed_hosts"] = envelope
                    fast_kwargs["crawl_cfg"] = crawl_cfg
                if bootstrap_data is not None:
                    fast_kwargs["crawl_data"] = bootstrap_data
                if os.environ.get("ATLAS_AUTOMAP_BUDGET_S") and not FAST_ON():
                    fast_kwargs["mapping_budget_s"] = float(os.environ["ATLAS_AUTOMAP_BUDGET_S"])
                map_kwargs = _accepted_kwargs(_mapper.map_site, fast_kwargs)
                if envelope is not None and "crawl_cfg" not in map_kwargs:
                    info["error"] = "mapping implementation cannot enforce the operator allowed host scope"
                    info["denied"] = True
                    return None, info
                r = _mapper.map_site(site, model=MODEL_TAG, log=log, labeller=label_templates, actions=site_actions,
                                     recrawl=True, anonymous=True, **map_kwargs)
            else:
                r = mapper(site)
            info["cost"] = r.get("cost", 0.0)
        except Exception as e:  # noqa: BLE001 - a failed crawl leaves the task unanswered, never wrong
            info["error"] = f"mapping failed: {type(e).__name__}: {str(e)[:200]}"
            info["blocks"] = _crawl_blocks(site)
            _remember_failure(key, info)
            return None, info
        m = store.get(site)
        verify_audit = r.get("verify_audit") if isinstance(r, dict) else None
        verify_clean = bool(
            isinstance(verify_audit, dict)
            and verify_audit.get("complete") is True
            and int(verify_audit.get("write_requests") or 0) == 0
        )
        crawl_clean = bool(info.get("fast_bootstrap") == "single_page_http" or _crawl_readonly_audit_clean(site))
        if crawl_clean and verify_clean:
            info["readonly_audit_clean"] = True
        else:
            info.pop("readonly_audit_clean", None)
        info["blocks"] = _crawl_blocks(site)
        info["mapped"] = bool(m)
        if force and isinstance(m, dict):
            info["new_active_map"] = m.get("version") != info.get("previous_map_version")
        if m and FAST_ON():
            info["fast"] = True
        if not m:
            info["external"] = _crawl_block(site)
            info["external_detail"] = _crawl_block_detail(site)
            if not info["external"] and not info["error"]:
                info["error"] = "mapped, but no template had anything usable (map kept as candidate)"
                if _crawl_has_ok_page(site, start_url):
                    info["no_usable_templates"] = True
            _remember_failure(key, info)
        else:
            _forget_site_failures(site)
        return m, info
