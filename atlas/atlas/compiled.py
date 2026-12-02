"""HTTP replay: answer an exact repeat with one GET and an HTML parse, no browser.

Built OFFLINE from a task the browser path already answered and the verifier passed (task_index row). A row is
compiled only when all of these hold, else it stays on the browser path:
  * the script never types, fills, presses or submits (an action must really happen; a GET of the success page
    would fake it). Clicks and goto are fine: they only decide which URL the answer is on.
  * a plain GET of the verified final URL returns HTML whose text contains the verified answer;
  * the answer is the whole text of exactly one element, found again by a selector (nearest id ancestor, then
    tag+class steps) that yields exactly the verified answer on that HTML.
At replay: GET, same selector, then the same code checks as every reuse (answer on the page text, answer form).
Any miss returns None and the caller uses the browser. Every CANARY_EVERY-th replay also runs the browser and
compares; a mismatch disables the compiled row. The page text here is an innerText approximation (scripts, styles,
hidden elements dropped), so the canary is what keeps it honest.

The safe wide rules are on by default (ATLAS_HTTP_WIDE=0 opts out), each with the same replay checks and canary:
  * context: the answer is one exact piece of a short element's text. Stored: the element's selector and a regex of
    literal text on both sides (>= 12 chars, or the element's edge) around the answer's character shape; it must
    match exactly once across the selector's elements. When a task slot value is in that element, the context must
    include it, so the piece is keyed on the task, as the script was.
  * search: the script's only action is ONE typed query (plus Enter / a select), the query went out in a GET URL,
    and the run (rt.run_in_browser logs requests) sent no non-GET request that carries a slot value or goes to
    the answer's host. Replay GETs that results URL, requires the final URL to be linked from it, then reads the
    final page. When the final URL itself is that GET search URL, no intermediate hop is required. Real forms
    (2+ typed values, fill_form, checks, uploads, keys other than Enter, actions in loops), signed-in runs and
    action scripts without a request log stay on the browser. Scripts without actions are judged as before
    (clicks and goto only pick the URL); the request log is not applied to them.

Parameterized shape reuse stores the donor params plus positional URL spans at compile time. A target-parameter
replay re-renders only path/query/fragment spans whose donor spelling and encoding were recorded; scheme and host
are immutable. It is attempted only when every navigation-dependent slot has such a position, or the URL is
invariant and the extraction context is keyed by every target slot value. Uncertainty or an extraction miss is a
clean browser fallback, never a guessed answer.
"""
from __future__ import annotations

import ast
import contextvars
import json
import os
import re
import time
import urllib.parse
from html.parser import HTMLParser

import httpx

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
SKIP = {"script", "style", "noscript", "template", "head", "svg", "iframe"}
VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
BLOCK = {"p", "div", "li", "tr", "td", "th", "h1", "h2", "h3", "h4", "h5", "h6", "section", "article", "header",
         "footer", "main", "nav", "ul", "ol", "table", "dd", "dt", "pre", "blockquote", "br", "figcaption"}
ACTION_CALLS = {"fill", "type", "press", "press_sequentially", "insert_text", "check", "uncheck", "set_checked",
                "select_option", "set_input_files", "fill_form", "search_form", "dispatch_event", "tap",
                "choose", "type_and_pick", "pick_date", "download_file"}
CANARY_EVERY = 10
TYPE_CALLS = {"fill", "type", "press_sequentially", "insert_text", "search_form"}  # calls that send typed text
SEARCH_CALLS = TYPE_CALLS | {"press", "select_option"}  # the only actions a GET search may use
READ_METHODS = {"GET", "HEAD", "OPTIONS"}
CONTEXT_K = (12, 24, 48, 72)  # literal context tried on each side of the answer, shortest first


def WIDE_ON() -> bool:
    return os.environ.get("ATLAS_HTTP_WIDE", "1") != "0"  # safe rules are reusable across processes by default


class Node:
    __slots__ = ("tag", "attrs", "kids", "parent", "hidden")

    def __init__(self, tag, attrs, parent):
        self.tag, self.attrs, self.kids, self.parent = tag, attrs, [], parent
        style = (attrs.get("style") or "").replace(" ", "").lower()
        aria = (attrs.get("aria-hidden") or "").strip().lower()
        self.hidden = ("hidden" in attrs or aria in {"true", "1", "yes"}
                       or (tag in {"dialog", "details"} and "open" not in attrs)
                       or "display:none" in style or "visibility:hidden" in style or "visibility:collapse" in style)

    @property
    def classes(self):
        return tuple(sorted((self.attrs.get("class") or "").split()))


class _Tree(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = Node("#root", {}, None)
        self.cur = self.root

    def handle_starttag(self, tag, attrs):
        n = Node(tag, {k: (v or "") for k, v in attrs}, self.cur)
        self.cur.kids.append(n)
        if tag not in VOID:
            self.cur = n

    def handle_endtag(self, tag):
        c = self.cur
        while c is not self.root and c.tag != tag:
            c = c.parent
        if c is not self.root:
            self.cur = c.parent

    def handle_data(self, data):
        self.cur.kids.append(data)


def parse(html: str) -> Node:
    t = _Tree()
    t.feed(html)
    return t.root


def rendered(n) -> bool:
    """Whether this node is inside a rendered subtree given the HTML's own evidence."""
    while isinstance(n, Node):
        if n.tag in SKIP or n.hidden:
            return False
        n = n.parent
    return True


def text_of(n, out=None) -> str:
    """innerText approximation: skip non-rendered and hidden subtrees, newline around block elements."""
    top = out is None
    out = [] if top else out
    if isinstance(n, str):
        out.append(n)
    elif rendered(n):
        if n.tag in BLOCK:
            out.append("\n")
        for k in n.kids:
            text_of(k, out)
        if n.tag in BLOCK:
            out.append("\n")
    return "".join(out) if top else ""


def visibility_uncertain(root: Node) -> bool:
    """External or embedded CSS can hide/show nodes in ways this static HTML parse cannot prove."""
    return any(n.tag == "style" or (n.tag == "link" and "stylesheet" in (n.attrs.get("rel") or "").lower())
               for n in walk(root))


def norm(s: str) -> str:
    return " ".join((s or "").split())


def walk(n):
    if isinstance(n, Node):
        yield n
        for k in n.kids:
            yield from walk(k)


def page_text(root: Node) -> str:
    """Headings first, then main || body, 200,000 chars (PAGE_TEXT_GRADE_CAP): what the browser path grades on."""
    heads = [norm(text_of(n)) for n in walk(root) if n.tag in ("h1", "h2", "h3", "h4", "h5", "h6") and rendered(n)]
    main = next((n for n in walk(root) if n.tag == "main"), None) or next((n for n in walk(root) if n.tag == "body"), root)
    body = "\n".join(norm(line) for line in text_of(main).split("\n") if line.strip())
    heads = "\n".join(h for h in heads[:400] if h)
    return ((heads + "\n" + body) if heads and body else (heads or body))[:200000]


def primary_heading(root: Node) -> str:
    """The only distinct heading at the top level present (same rule as rt.PAGE_TEXT_JS), else ""."""
    levelled = [(int(n.tag[1]), norm(text_of(n))) for n in walk(root)
                 if n.tag in ("h1", "h2", "h3", "h4", "h5", "h6") and rendered(n)]
    levelled = [x for x in levelled if x[1]]
    if not levelled:
        return ""
    top = min(level for level, _text in levelled)
    tops = list(dict.fromkeys(text for level, text in levelled if level == top))
    return tops[0] if len(tops) == 1 else ""


def answer_around(full: str, ans, width: int = 3000) -> str:
    """The text around the answer's first occurrence in the whole body (same as rt.ANSWER_AROUND_JS)."""
    flat = " ".join(full.split())
    i = flat.casefold().find(" ".join(str(ans).split()).casefold())
    return "" if i < 0 else flat[max(0, i - width): i + len(str(ans)) + width]


def page_full(root: Node) -> str:
    """The whole main || body text (Atlas's own grounding on long pages; graders read page_text)."""
    main = next((n for n in walk(root) if n.tag == "main"), None) or next((n for n in walk(root) if n.tag == "body"), root)
    return "\n".join(norm(line) for line in text_of(main).split("\n") if line.strip())[:400000]


def selector_for(n: Node) -> dict:
    steps = []
    c = n
    while c.parent is not None and c.tag != "#root":
        if c.attrs.get("id") and c is not n:
            return {"id": c.attrs["id"], "steps": list(reversed(steps))}
        steps.append([c.tag, list(c.classes)])
        c = c.parent
    return {"id": None, "steps": list(reversed(steps))}


def select(root: Node, sel: dict) -> list[Node]:
    if sel.get("id"):
        start = [n for n in walk(root) if n.attrs.get("id") == sel["id"]]
    else:
        start = [root]
    cur = start
    for tag, classes in sel["steps"]:
        nxt = []
        for c in cur:
            nxt += [k for k in c.kids if isinstance(k, Node) and k.tag == tag and list(k.classes) == classes]
        cur = nxt
    return cur


def is_action_script(code: str) -> bool:
    for n in ast.walk(ast.parse(code)):
        if isinstance(n, ast.Call):
            f = n.func
            name = f.attr if isinstance(f, ast.Attribute) else f.id if isinstance(f, ast.Name) else ""
            if name in ACTION_CALLS:
                return True
            if isinstance(f, ast.Attribute) and (f.attr == "keyboard" or _is_raw_keyboard_call(f)):
                return True
    return False


def _call_name(f) -> str:
    return f.attr if isinstance(f, ast.Attribute) else f.id if isinstance(f, ast.Name) else ""


def _is_raw_keyboard_call(f) -> bool:
    """Whether a call target is anywhere below ``page.keyboard`` (including keyboard.press)."""
    cur = f
    while isinstance(cur, ast.Attribute):
        if cur.attr == "keyboard":
            return True
        cur = cur.value
    return False


def search_refusal(code: str) -> str | None:
    """None if the script's only action is one typed query (Enter or a select may follow), else why not."""
    tree = ast.parse(code)
    for loop in (n for n in ast.walk(tree) if isinstance(n, (ast.For, ast.While, ast.comprehension))):
        if any(isinstance(c, ast.Call) and _call_name(c.func) in ACTION_CALLS for c in ast.walk(loop)):
            return "an action inside a loop"
    typed = 0
    for n in ast.walk(tree):
        if not isinstance(n, ast.Call):
            continue
        name = _call_name(n.func)
        if isinstance(n.func, ast.Attribute) and _is_raw_keyboard_call(n.func):
            return "raw keyboard call"
        if name in ACTION_CALLS and name not in SEARCH_CALLS:
            return f"action {name}"
        if name == "press":
            key = n.args[-1] if n.args else None
            if not (isinstance(key, ast.Constant) and key.value == "Enter"):
                return "a key press other than Enter"
        typed += name in TYPE_CALLS
    return None if typed == 1 else f"{typed} typed values (a search types exactly one)"


def _same_url(a: str, b: str) -> bool:
    def k(u):
        return urllib.parse.urldefrag(u)[0].rstrip("/")
    return k(a) == k(b)


def _nav_url(value) -> str:
    try:
        url = urllib.parse.urldefrag(str(value or ""))[0]
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return ""
    return url if parts.scheme in ("http", "https") and parts.netloc else ""


def _append_visited(urls: list[str], value) -> None:
    url = _nav_url(value)
    if url and url not in urls and len(urls) < 50:
        urls.append(url)


def _finish_visited(urls: list[str], value) -> None:
    url = _nav_url(value)
    if not url or url in urls:
        return
    if len(urls) >= 50:
        urls.pop()
    urls.append(url)


def links_to(root: Node, base: str, target: str) -> bool:
    return any(_same_url(urllib.parse.urljoin(base, n.attrs["href"]), target)
               for n in walk(root) if n.tag == "a" and n.attrs.get("href"))


def write_refusal(requests, final_url: str) -> str | None:
    """A non-GET request that sends a slot value (anywhere) or goes to the answer's host is a possible write.
    Background beacons to other hosts that carry no slot value are not. Rows without the flag count as writes."""
    host = urllib.parse.urlsplit(final_url).netloc.lower()
    for m, u, nav, *sent in requests or []:
        if m not in READ_METHODS and (not sent or sent[0] or urllib.parse.urlsplit(u).netloc.lower() == host):
            return f"run sent a {m} request to {urllib.parse.urlsplit(u).netloc}"
    return None


def _exact_spans(text: str, needle: str) -> list[tuple[int, int]]:
    if not text or not needle:
        return []
    return [(m.start(), m.start() + len(needle)) for m in re.finditer(r"(?=" + re.escape(needle) + r")", text)]


def _url_form_pairs(value) -> list[tuple[str, str]]:
    text = str(value)
    parts = re.findall(r"[a-z0-9]+", text.casefold())
    pairs = [("raw", text), ("quote", urllib.parse.quote(text, safe="")),
             ("quote_plus", urllib.parse.quote_plus(text))]
    if parts:
        pairs += [("dash", "-".join(parts)), ("underscore", "_".join(parts)), ("compact", "".join(parts))]
    return [(form, spelling) for form, spelling in pairs if spelling]


def _value_as_form(value: str, form: str, component: str) -> str:
    if form == "quote":
        return urllib.parse.quote(value, safe="")
    if form == "quote_plus":
        return urllib.parse.quote_plus(value)
    parts = re.findall(r"[a-z0-9]+", value.casefold())
    if form == "dash":
        return "-".join(parts)
    if form == "underscore":
        return "_".join(parts)
    if form == "compact":
        return "".join(parts)
    if component == "query":
        return urllib.parse.quote_plus(value) if re.search(r"[\s&#=+%]", value) else value
    return urllib.parse.quote(value, safe="") if re.search(r"[\s/?#%]", value) else value


def derive_url_slots(template: str | None, donor_params: dict | None) -> dict[str, list[dict]]:
    """Unique positional donor-value spans in path/query/fragment; ambiguous slots get no positions."""
    names = [str(k) for k in (donor_params or {})]
    out = {name: [] for name in names}
    if not template:
        return out
    try:
        parts = urllib.parse.urlsplit(str(template))
    except ValueError:
        return out
    components = {"path": parts.path or "", "query": parts.query or "", "fragment": parts.fragment or ""}
    per_slot = {}
    for name in names:
        donor = str((donor_params or {}).get(name) or "")
        per_component = {}
        for component, text in components.items():
            by_span = {}
            for form, spelling in _url_form_pairs(donor):
                for start, end in _exact_spans(text, spelling):
                    by_span.setdefault((start, end), form)
            per_component[component] = [] if len(by_span) != 1 else [
                (next(iter(by_span))[0], next(iter(by_span))[1], next(iter(by_span.values())))]
        per_slot[name] = per_component
    for component in components:
        occupants = [(name, span) for name in names for span in per_slot.get(name, {}).get(component, [])]
        for i, (name, span) in enumerate(occupants):
            for other, other_span in occupants[i + 1:]:
                if name != other and span[0] < other_span[1] and other_span[0] < span[1]:
                    per_slot[name][component] = per_slot[other][component] = []
    for name in names:
        out[name] = [{"component": component, "start": start, "end": end, "form": form}
                     for component in ("path", "query", "fragment")
                     for start, end, form in per_slot.get(name, {}).get(component, [])]
    return out


def _valid_url_locs(locs) -> list[dict]:
    valid = []
    for loc in locs or []:
        if not isinstance(loc, dict) or loc.get("component") not in {"path", "query", "fragment"}:
            return []
        try:
            start, end = int(loc.get("start")), int(loc.get("end"))
        except (TypeError, ValueError):
            return []
        form = str(loc.get("form") or "raw")
        if form not in {"raw", "quote", "quote_plus", "dash", "underscore", "compact"} or start < 0 or end <= start:
            return []
        valid.append({"component": loc["component"], "start": start, "end": end, "form": form})
    return valid


def _url_components(url: str):
    parts = urllib.parse.urlsplit(str(url))
    return parts, {"path": parts.path or "", "query": parts.query or "", "fragment": parts.fragment or ""}


def _slot_occurs_in_url(url: str, donor: str) -> bool:
    if not donor:
        return False
    try:
        _parts, components = _url_components(url)
    except ValueError:
        return False
    return any(spelling in text for text in components.values() for _form, spelling in _url_form_pairs(donor))


def _uncovered_slot_in_url(url: str, donor: str, locs) -> bool:
    try:
        _parts, components = _url_components(url)
    except ValueError:
        return True
    valid = _valid_url_locs(locs)
    by_component = {}
    for loc in valid:
        by_component.setdefault(loc["component"], set()).add((loc["start"], loc["end"]))
    for component, text in components.items():
        covered = by_component.get(component, set())
        for _form, spelling in _url_form_pairs(donor):
            for span in _exact_spans(text, spelling):
                if span not in covered:
                    return True
    return False


def render_url_with_params(template: str, donor_params: dict, target_params: dict, url_slots: dict) -> tuple[str | None, str | None]:
    """Positionally render one URL, never the scheme/host, with whitelisted per-component encodings."""
    try:
        parts, components = _url_components(template)
    except ValueError as e:
        return None, f"URL template is invalid: {e}"
    replacements = {"path": [], "query": [], "fragment": []}
    for name, old in (donor_params or {}).items():
        old, new = str(old), str((target_params or {}).get(name, old))
        if new == old:
            continue
        locs = _valid_url_locs((url_slots or {}).get(name))
        if not locs:
            if _slot_occurs_in_url(template, old):
                return None, f"slot {name!r} has no valid recorded URL position"
            continue
        if _uncovered_slot_in_url(template, old, locs):
            return None, f"slot {name!r} has an unrecorded occurrence in the URL"
        expected_forms = dict(_url_form_pairs(old))
        for loc in locs:
            component = loc["component"]
            expected = expected_forms.get(loc["form"], old)
            if components[component][loc["start"]:loc["end"]] != expected:
                return None, f"slot {name!r} recorded URL span does not contain its donor value"
            replacements[component].append((loc["start"], loc["end"], _value_as_form(new, loc["form"], component)))
    rendered = {}
    for component, text in components.items():
        ordered = sorted(replacements[component], reverse=True)
        for (start, end, _new), (next_start, next_end, _next) in zip(ordered, ordered[1:]):
            if next_end > start:
                return None, f"recorded URL substitution spans overlap in {component}"
        out = text
        for start, end, new in ordered:
            out = out[:start] + new + out[end:]
        rendered[component] = out
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc, rendered["path"], rendered["query"],
                                    rendered["fragment"])), None


def _param_references(node) -> tuple[set[str], set[str]]:
    slots, names = set(), set()
    for n in ast.walk(node):
        if isinstance(n, ast.Subscript) and isinstance(n.value, ast.Name) and n.value.id == "params":
            key = n.slice
            if isinstance(key, ast.Constant) and isinstance(key.value, str):
                slots.add(key.value)
        elif isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "get":
            if isinstance(n.func.value, ast.Name) and n.func.value.id == "params" and n.args:
                key = n.args[0]
                if isinstance(key, ast.Constant) and isinstance(key.value, str):
                    slots.add(key.value)
        elif isinstance(n, ast.Name) and n.id != "params":
            names.add(n.id)
    return slots, names


def navigation_params(code: str, params: dict | None) -> set[str]:
    """Conservative static approximation of slots that influence navigation or browser actions."""
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return set((params or {}).keys())
    var_deps = {}
    for _round in range(6):
        changed = False
        for n in ast.walk(tree):
            if not isinstance(n, (ast.Assign, ast.AnnAssign)):
                continue
            value = getattr(n, "value", None)
            if value is None:
                continue
            slots, names = _param_references(value)
            deps = set(slots)
            for name in names:
                deps.update(var_deps.get(name, set()))
            targets = n.targets if isinstance(n, ast.Assign) else [n.target]
            for target in targets:
                if isinstance(target, ast.Name) and var_deps.get(target.id) != deps:
                    var_deps[target.id] = deps
                    changed = True
        if not changed:
            break
    nav_calls = {"goto", "click", "fill", "type", "press", "press_sequentially", "insert_text", "check", "uncheck",
                 "select_option", "fill_form", "search_form", "get_by_role", "get_by_text", "get_by_label",
                 "get_by_placeholder", "locator", "tap", "dispatch_event"}
    out = set()
    for n in ast.walk(tree):
        if not isinstance(n, ast.Call):
            continue
        if _call_name(n.func) not in nav_calls and not (isinstance(n.func, ast.Attribute) and _is_raw_keyboard_call(n.func)):
            continue
        slots, names = _param_references(n)
        out.update(slots)
        for name in names:
            out.update(var_deps.get(name, set()))
    return out & set((params or {}).keys())


def search_hop(code: str, requests, params: dict | None, final_url: str) -> tuple[str | None, str]:
    """(results URL, "ok") if the run was a read-only GET search with one typed query, else (None, why)."""
    why = search_refusal(code)
    if why:
        return None, f"script performs an action ({why})"
    if requests is None:
        return None, "script performs an action and the run has no request log"
    why = write_refusal(requests, final_url)
    if why:
        return None, why
    vals = [str(v).casefold() for v in (params or {}).values() if str(v).strip()]
    final_query = urllib.parse.unquote_plus(urllib.parse.urlsplit(final_url).query).casefold()
    if vals and any(v in final_query for v in vals):
        return final_url, "ok"  # the final GET is itself the search-results URL; no intermediate hop is required
    navs = [u for m, u, nav, *_ in requests if nav and not _same_url(u, final_url)]
    hits = [u for u in navs
            if any(v in urllib.parse.unquote_plus(urllib.parse.urlsplit(u).query).casefold() for v in vals)]
    if not hits:
        return None, "the query did not go out in a GET URL"
    return hits[-1], "ok"


class _Sends(list):
    """URLs a replay's fetches actually put on the wire (each redirect hop is its own request)."""
    observed = False  # set by the real fetch; a stand-in fetch (tests) that logs nothing counts as one GET


_SEND_LOG: contextvars.ContextVar[_Sends | None] = contextvars.ContextVar("atlas_compiled_sends", default=None)
_TRANSPORT: httpx.BaseTransport | None = None  # offline tests inject an httpx.MockTransport


def fetch(url: str, timeout: float = 15.0) -> tuple[str, str, int]:
    sends = _SEND_LOG.get()
    if sends is not None:
        sends.observed = True

    def on_request(request: httpx.Request) -> None:  # runs for every request sent, redirect hops included
        if sends is not None:
            sends.append(str(request.url))

    with httpx.Client(headers={"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9"}, timeout=timeout,
                      follow_redirects=True, transport=_TRANSPORT, event_hooks={"request": [on_request]}) as cl:
        r = cl.get(url)
    ctype = r.headers.get("content-type", "")
    return (r.text if "html" in ctype else ""), str(r.url), r.status_code


def _logged_fetch(url: str, requests: list) -> tuple[str, str, int]:
    """fetch(url), appending each request it actually sent (incl. redirects and a send that then failed) to
    requests as [method, url, main-frame nav, sends a slot value]. A fetch never reached logs nothing."""
    sends = _Sends()
    token = _SEND_LOG.set(sends)
    try:
        return fetch(url)
    finally:
        _SEND_LOG.reset(token)
        requests.extend(["GET", u, True, False] for u in (sends if sends.observed else [url]))


def _shape(ans: str) -> str:
    """Regex of the answer's character runs: digits, letters, single spaces; other characters literally."""
    out = []
    for m in re.finditer(r"\d+|[^\W\d_]+|\s+|.", ans):
        t = m.group(0)
        out.append(r"\d+" if t.isdigit() else r"[^\W\d_]+" if t.isalpha() else " " if t.isspace() else re.escape(t))
    return "".join(out)


def extract(root: Node, entry: dict) -> tuple[str | None, int]:
    """(answer, hits): the whole text of the one selected element, or the one match of the context regex."""
    got = [n for n in select(root, entry["selector"]) if rendered(n)]
    if not entry.get("context"):
        return (norm(text_of(got[0])) if len(got) == 1 else None), len(got)
    rx = re.compile(entry["context"])
    hits = [m.group(1) for g in got for m in rx.finditer(norm(text_of(g)))]
    return (hits[0] if len(hits) == 1 else None), len(hits)


def _closest(n, tags) -> Node | None:
    while isinstance(n, Node) and n.tag != "#root":
        if n.tag in tags:
            return n
        n = n.parent
    return None


def _kid_nodes(n: Node) -> list[Node]:
    return [k for k in n.kids if isinstance(k, Node)]


def _row_text(n: Node) -> str:
    """Record text around ``n`` (same rule as rt.ANSWER_CONTEXT_JS): its table row, list item or dt/dd group."""
    r = _closest(n, {"tr", "li", "dt", "dd"})
    if r is None:
        return ""
    if r.tag in ("dt", "dd"):
        sibs = _kid_nodes(r.parent)
        i = sibs.index(r)
        while r.tag == "dd" and i > 0 and sibs[i - 1].tag == "dd":
            i -= 1
        while i > 0 and sibs[i - 1].tag == "dt":
            i -= 1
        parts, seen_dd = [], False
        for sib in sibs[i:]:
            if sib.tag not in ("dt", "dd") or (sib.tag == "dt" and seen_dd):
                break
            seen_dd = seen_dd or sib.tag == "dd"
            parts.append(norm(text_of(sib)))
        text = " ".join(parts)
    else:
        text = norm(text_of(r))
    return text if len(text) <= 1000 else ""


def _column_header(n: Node) -> str:
    cell = _closest(n, {"td", "th"})
    table = _closest(cell, {"table"}) if cell is not None else None
    tr = cell.parent if cell is not None else None
    if table is None or tr is None or tr.tag != "tr":
        return ""

    def cells(row):
        return [k for k in _kid_nodes(row) if k.tag in ("td", "th")]

    def span(c):
        try:
            return max(1, int(c.attrs.get("colspan") or 1))
        except ValueError:
            return 1
    rows = [x for x in walk(table) if x.tag == "tr" and _closest(x.parent, {"table"}) is table]
    head_rows = [x for x in rows if _closest(x, {"thead"}) is not None]
    head = head_rows[-1] if head_rows else (rows[0] if rows and cells(rows[0])
                                            and all(c.tag == "th" for c in cells(rows[0])) else None)
    if head is None or head is tr:
        return ""
    idx = 0
    for c in cells(tr):
        if c is cell:
            break
        idx += span(c)
    j = 0
    for c in cells(head):
        if j <= idx < j + span(c):
            return norm(text_of(c))[:200]
        j += span(c)
    return ""


def answer_contexts(root: Node, node: Node) -> list[dict]:
    """Row, column-header and outline-section context of the element the answer was read from (the same evidence
    rt.ANSWER_CONTEXT_JS captures in the browser), for scriptgen's answer-local target identity."""
    order = {id(x): i for i, x in enumerate(walk(root))}
    scope = next((x for x in walk(root) if x.tag == "main"), None) or next((x for x in walk(root) if x.tag == "body"),
                                                                            root)
    heads = [x for x in walk(scope) if x.tag in ("h1", "h2", "h3", "h4", "h5", "h6") and rendered(x)
             and _closest(x, {"nav", "aside"}) is None]
    chain, level, at = [], 7, order.get(id(node), -1)
    for h in reversed(heads):
        if level <= 1:
            break
        inside = _closest(node, {h.tag}) is h
        text = norm(text_of(h))[:200]
        if inside or order.get(id(h), 1 << 60) >= at or not text:
            continue
        if int(h.tag[1]) < level:
            chain.append(text)
            level = int(h.tag[1])
    return [{"row": _row_text(node), "column": _column_header(node), "sections": chain}]


def answer_node(root: Node, entry: dict) -> Node | None:
    """The single rendered element ``extract`` read the answer from, else None."""
    got = [n for n in select(root, entry["selector"]) if rendered(n)]
    if not entry.get("context"):
        return got[0] if len(got) == 1 else None
    rx = re.compile(entry["context"])
    holders = [g for g in got for _m in rx.finditer(norm(text_of(g)))]
    return holders[0] if len(holders) == 1 else None


class _ContextRule(tuple):
    def __new__(cls, selector, regex, meta):
        obj = super().__new__(cls, (selector, regex))
        obj.meta = meta
        return obj


def _context_parts(text: str, params: dict | None) -> tuple[list[dict], list[str]]:
    """Literal/slot parts for one context side; only unique non-overlapping donor occurrences are keyed."""
    occupants = []
    for name, value in (params or {}).items():
        value = norm(str(value))
        found = _exact_spans(text, value)
        if len(found) == 1:
            occupants.append((found[0][0], found[0][1], str(name)))
    occupants.sort()
    for (start, end, _n), (next_start, _end2, _n2) in zip(occupants, occupants[1:]):
        if next_start < end:
            return [{"text": text}], []
    parts, pos, keyed = [], 0, []
    for start, end, name in occupants:
        if start > pos:
            parts.append({"text": text[pos:start]})
        parts.append({"slot": name})
        keyed.append(name)
        pos = end
    if pos < len(text):
        parts.append({"text": text[pos:]})
    return parts or [{"text": ""}], sorted(set(keyed))


def render_context_template(template: dict, params: dict) -> str:
    def side(parts):
        out = []
        for part in parts or []:
            if "slot" in part:
                out.append(norm(str((params or {}).get(part["slot"], ""))))
            else:
                out.append(str(part.get("text") or ""))
        return "".join(out)
    left, right = side(template.get("left_parts")), side(template.get("right_parts"))
    return (("^" if template.get("left_anchor") else "") + re.escape(left) + "(" + str(template.get("answer_shape") or "")
            + ")" + re.escape(right) + ("$" if template.get("right_anchor") else ""))


def context_rule(root: Node, want: str, params: dict | None) -> tuple[dict, str] | None:
    """(selector, regex) for the smallest element holding the answer once, with the shortest literal context that
    picks it out alone across all elements the selector matches; None if there is none."""
    if len(norm(want)) < 3 and not any(ch.isdigit() for ch in norm(want)):
        return None  # tiny alphabetic pieces are too shape-generic outside a whole element
    vals = [norm(str(v)) for v in (params or {}).values() if norm(str(v))]
    cands = []
    for n in walk(root):
        if n.tag == "#root" or not rendered(n):
            continue
        t = norm(text_of(n))
        if t.count(want) == 1 and len(t) <= 2000:
            cands.append((len(t), n, t))
    cands.sort(key=lambda x: x[0])
    for _, n, t in cands[:40]:
        i = t.index(want)
        j = i + len(want)
        sel = selector_for(n)
        if not any(g is n for g in select(root, sel)):
            continue
        need = [v for v in vals if v in t[:i] + "\0" + t[j:]]  # slot values next to the answer must be in context
        for k in CONTEXT_K:
            left, right = t[max(0, i - k):i], t[j:j + k]
            if need and not any(v in left or v in right for v in need):
                continue
            if len(re.findall(r"\w", left + right)) < 3:  # the answer's shape alone must never pick the piece
                continue
            rx = (("^" if i <= k else "") + re.escape(left) + "(" + _shape(want) + ")" + re.escape(right)
                  + ("$" if j + k >= len(t) else ""))
            if extract(root, {"selector": sel, "context": rx}) == (want, 1):
                left_parts, left_keyed = _context_parts(left, params)
                right_parts, right_keyed = _context_parts(right, params)
                meta = {"left_parts": left_parts, "right_parts": right_parts, "answer_shape": _shape(want),
                        "left_anchor": i <= k, "right_anchor": j + k >= len(t),
                        "keyed_params": sorted(set(left_keyed + right_keyed))}
                return _ContextRule(sel, rx, meta)
    return None


def _clean_donor_params(params: dict | None) -> dict[str, str]:
    out = {}
    for name, value in (params or {}).items():
        if isinstance(name, str) and value is not None and not isinstance(value, (dict, list, tuple, set, bool)):
            out[name] = str(value)
    return dict(sorted(out.items()))


def _url_slot_metadata(final_url: str, hops: list[str], donor_params: dict, url_slots) -> tuple[dict, list[dict]]:
    """Normalize caller-whitelisted URL slots, or derive positional spans from the verified donor URLs."""
    if url_slots is None:
        return derive_url_slots(final_url, donor_params), [derive_url_slots(h, donor_params) for h in hops]
    if not isinstance(url_slots, dict):
        return {name: [] for name in donor_params}, [derive_url_slots(h, donor_params) for h in hops]
    if any(key in url_slots for key in ("final", "url", "hops", "hop_url_slots")):
        final = url_slots.get("final", url_slots.get("url", {}))
        hop_slots = url_slots.get("hops", url_slots.get("hop_url_slots", []))
        if not isinstance(hop_slots, list):
            hop_slots = []
        return (final if isinstance(final, dict) else {},
                [x if isinstance(x, dict) else {} for x in hop_slots])
    return url_slots, [derive_url_slots(h, donor_params) for h in hops]


def build(code: str, final_url: str, answer: str, requests=None, params: dict | None = None,
          wide: bool | None = None, url_slots: dict | None = None) -> tuple[dict | None, str]:
    """Compile one verified run. Returns (entry, reason). requests = the run's [method, url, main-frame nav] log;
    wide=None reads ATLAS_HTTP_WIDE."""
    wide = WIDE_ON() if wide is None else wide
    hops = []
    if is_action_script(code):
        if not wide:
            return None, "script performs an action (fill/press/submit)"
        if os.environ.get("ATLAS_STORAGE_STATE"):
            return None, "signed-in run"
        hop, why = search_hop(code, requests, params, final_url)
        if not hop:
            return None, why
        if not _same_url(hop, final_url):
            try:
                html, url, status = fetch(hop)
            except Exception as e:  # noqa: BLE001
                return None, f"search fetch failed: {type(e).__name__}"
            if status != 200 or not html or not links_to(parse(html), url, final_url):
                return None, f"GET search results ({status}) do not link the final page"
            hops = [hop]
    if not norm(answer):
        return None, "empty answer"
    try:
        html, url, status = fetch(final_url)
    except Exception as e:  # noqa: BLE001
        return None, f"fetch failed: {type(e).__name__}"
    if status != 200 or not html:
        return None, f"GET returned {status} / not HTML"
    root = parse(html)
    if visibility_uncertain(root):
        return None, "page visibility depends on CSS; use the browser path"
    want = norm(answer)
    if want.casefold() not in page_text(root).casefold():
        return None, "answer not in the GET page text (needs JS or the browser)"
    base = {"url": final_url, "final_url": url, "answer": answer, **({"hops": hops} if hops else {})}
    donor_params = _clean_donor_params(params)
    if donor_params:
        final_slots, hop_slots = _url_slot_metadata(final_url, hops, donor_params, url_slots)
        urls = [final_url] + list(hops)
        url_dependent = {name for name, donor in donor_params.items()
                         if any(_slot_occurs_in_url(u, donor) for u in urls)}
        base.update({"params": donor_params, "url_slots": final_slots,
                     "navigation_params": sorted(navigation_params(code, donor_params) | url_dependent)})
        if hops:
            base["hop_url_slots"] = hop_slots
    hits = [n for n in walk(root) if rendered(n) and norm(text_of(n)) == want]
    for n in sorted(hits, key=lambda n: -len(list(walk(n)))):  # outermost element with exactly this text
        sel = selector_for(n)
        got = select(root, sel)
        if len(got) == 1 and norm(text_of(got[0])) == want:
            return {**base, "selector": sel}, "ok"
    cx = context_rule(root, want, params) if wide else None
    if cx:
        meta = getattr(cx, "meta", {}) or {}
        return {**base, "selector": cx[0], "context": cx[1],
                **({"context_template": meta, "context_params": meta.get("keyed_params") or []} if meta else {})}, "ok"
    return None, "no element whose whole text is the answer, with a unique selector"


def prepare_replay_entry(entry: dict, params: dict | None = None) -> tuple[dict | None, str | None]:
    """Render a compiled donor binding for target params only when target identity is strong.

    URL-dependent slots must all have valid recorded positions.  If the final URL is invariant, every changed
    target slot must instead key the extraction context.  Any uncertainty returns a miss so the browser path runs.
    """
    out = json.loads(json.dumps(entry, ensure_ascii=False))
    donor = _clean_donor_params(out.get("params") if isinstance(out.get("params"), dict) else {})
    if params is None:
        target = dict(donor)
    elif isinstance(params, dict):
        extra = sorted(str(k) for k in params if k not in donor)
        if extra and not donor:
            return None, "compiled entry carries no donor parameter binding"
        if extra:
            return None, "parameterized replay params contain unknown slot(s): " + ",".join(extra)
        target = dict(donor)
        for name, value in params.items():
            if name in donor:
                if value is None or isinstance(value, (dict, list, tuple, set, bool)):
                    return None, f"parameterized replay param {name!r} is not scalar"
                target[name] = str(value)
    else:
        return None, "parameterized replay params must be an object"
    changed = {name for name, value in target.items() if str(value) != str(donor.get(name, ""))}
    if not donor or not changed:
        if out.get("context_template"):
            out["context"] = render_context_template(out["context_template"], target)
        return out, None

    final_slots = out.get("url_slots") if isinstance(out.get("url_slots"), dict) else {}
    hop_slots = out.get("hop_url_slots") if isinstance(out.get("hop_url_slots"), list) else []
    nav = set(out.get("navigation_params") or [])
    # URL evidence is part of navigation dependence even for older/manual entries without static metadata.
    urls = [str(out.get("url") or "")] + [str(u) for u in out.get("hops") or []]
    for name, value in donor.items():
        if any(_slot_occurs_in_url(u, str(value)) for u in urls):
            nav.add(name)
    if nav:
        def has_position(slot):
            if _valid_url_locs(final_slots.get(slot)):
                return True
            return any(_valid_url_locs((slots or {}).get(slot)) for slots in hop_slots if isinstance(slots, dict))
        if not all(has_position(slot) for slot in nav):
            return None, "parameterized replay target identity is not strong: a navigation slot lacks a URL position"
        rendered_hops = []
        for index, hop in enumerate(out.get("hops") or []):
            slots = hop_slots[index] if index < len(hop_slots) and isinstance(hop_slots[index], dict) else {}
            rendered, error = render_url_with_params(hop, donor, target, slots)
            if error:
                return None, "parameterized hop URL render failed: " + error
            rendered_hops.append(rendered)
        rendered_url, error = render_url_with_params(str(out.get("url") or ""), donor, target, final_slots)
        if error:
            return None, "parameterized final URL render failed: " + error
        out["hops"] = rendered_hops
        out["url"] = rendered_url
    else:
        keyed = set(out.get("context_params") or [])
        if not out.get("context_template") or not set(target) <= keyed:
            return None, "parameterized replay target identity is not strong: extraction context is not slot-keyed"
    if out.get("context_template"):
        out["context"] = render_context_template(out["context_template"], target)
    out["params"] = target
    return out, None


def replay(entry: dict, params: dict | None = None) -> dict:
    """Same result shape as a browser run (answer, final_url, final_text, error, run_s)."""
    t0 = time.perf_counter()
    visited = []
    sent = []  # what this replay really sent, for the attempt audit (never the configured hops)
    if (entry.get("context") or entry.get("hops")) and not WIDE_ON():
        return {"answer": None, "error": "compiled by a wide rule while ATLAS_HTTP_WIDE=0", "run_s": 0.0,
                "visited_urls": visited, "requests": sent}
    entry, prep_error = prepare_replay_entry(entry, params)
    if prep_error:
        return {"answer": None, "error": prep_error + "; browser fallback", "run_s": 0.0,
                "visited_urls": visited, "requests": sent}
    try:
        for hop in entry.get("hops") or []:  # the search results must still link the final page
            html, url, status = _logged_fetch(hop, sent)
            _append_visited(visited, url)
            if not html or not links_to(parse(html), url, entry["url"]):
                return {"answer": None, "error": f"search hop no longer links the final page (status {status})",
                        "run_s": round(time.perf_counter() - t0, 3), "visited_urls": visited, "requests": sent}
        html, url, status = _logged_fetch(entry["url"], sent)
        _finish_visited(visited, url)
    except Exception as e:  # noqa: BLE001
        return {"answer": None, "error": f"fetch: {type(e).__name__}", "run_s": round(time.perf_counter() - t0, 3),
                "visited_urls": visited, "requests": sent}
    root = parse(html) if html else None
    if root and visibility_uncertain(root):
        return {"answer": None, "final_url": url, "final_text": page_text(root),
                "error": "page visibility depends on CSS; use the browser path",
                "run_s": round(time.perf_counter() - t0, 3), "http": True,
                "visited_urls": visited, "requests": sent}
    ans, hits = extract(root, entry) if root else (None, 0)
    title = next((norm("".join(k for k in n.kids if isinstance(k, str)))
                    for n in walk(root) if n.tag == "title"), "") if root else ""
    text = page_text(root) if root else ""
    primary = primary_heading(root) if root else ""
    around = answer_around(page_full(root), ans) if root and ans and len(text) >= 200000 else ""
    holder = answer_node(root, entry) if root and ans else None
    contexts = ({"final_answer_contexts": {"answer": ans, "contexts": answer_contexts(root, holder)}}
                if holder is not None else {})
    return {"answer": ans, "final_url": url, "final_text": text, "final_title": title,
            "final_primary_heading": primary,
            **({"full_text": around} if around else {}),
            **contexts,
            "error": None if ans else f"selector matched {hits} {'pieces' if entry.get('context') else 'elements'} "
                                      f"(status {status})",
            "run_s": round(time.perf_counter() - t0, 3), "http": True, "visited_urls": visited, "requests": sent}

def same_answer(a, b) -> bool:
    return norm(str(a or "")).casefold() == norm(str(b or "")).casefold()


def dumps(entry: dict) -> str:
    return json.dumps(entry, ensure_ascii=False)

