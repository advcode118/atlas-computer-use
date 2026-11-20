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
"""
from __future__ import annotations

import ast
import json
import time
from html.parser import HTMLParser

import httpx

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
SKIP = {"script", "style", "noscript", "template", "head", "svg", "iframe"}
VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
BLOCK = {"p", "div", "li", "tr", "td", "th", "h1", "h2", "h3", "h4", "h5", "h6", "section", "article", "header",
         "footer", "main", "nav", "ul", "ol", "table", "dd", "dt", "pre", "blockquote", "br", "figcaption"}
ACTION_CALLS = {"fill", "type", "press", "press_sequentially", "insert_text", "check", "uncheck", "set_checked",
                "select_option", "set_input_files", "fill_form", "search_form", "dispatch_event", "tap"}
CANARY_EVERY = 10


class Node:
    __slots__ = ("tag", "attrs", "kids", "parent", "hidden")

    def __init__(self, tag, attrs, parent):
        self.tag, self.attrs, self.kids, self.parent = tag, attrs, [], parent
        style = (attrs.get("style") or "").replace(" ", "").lower()
        self.hidden = "hidden" in attrs or "display:none" in style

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


def text_of(n, out=None) -> str:
    """innerText approximation: skip non-rendered and hidden subtrees, newline around block elements."""
    top = out is None
    out = [] if top else out
    if isinstance(n, str):
        out.append(n)
    elif n.tag not in SKIP and not n.hidden:
        if n.tag in BLOCK:
            out.append("\n")
        for k in n.kids:
            text_of(k, out)
        if n.tag in BLOCK:
            out.append("\n")
    return "".join(out) if top else ""


def norm(s: str) -> str:
    return " ".join((s or "").split())


def walk(n):
    if isinstance(n, Node):
        yield n
        for k in n.kids:
            yield from walk(k)


def page_text(root: Node) -> str:
    """Headings first, then main || body, 8000 chars: the same composition the browser path grades on."""
    heads = [norm(text_of(n)) for n in walk(root) if n.tag in ("h1", "h2", "h3", "h4", "h5", "h6")]
    main = next((n for n in walk(root) if n.tag == "main"), None) or next((n for n in walk(root) if n.tag == "body"), root)
    body = "\n".join(norm(l) for l in text_of(main).split("\n") if l.strip())
    heads = "\n".join(h for h in heads[:400] if h)
    return ((heads + "\n" + body) if heads and body else (heads or body))[:8000]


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
            if isinstance(f, ast.Attribute) and f.attr == "keyboard":
                return True
    return False


def fetch(url: str, timeout: float = 15.0) -> tuple[str, str, int]:
    r = httpx.get(url, headers={"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9"}, timeout=timeout,
                  follow_redirects=True)
    ctype = r.headers.get("content-type", "")
    return (r.text if "html" in ctype else ""), str(r.url), r.status_code


def build(code: str, final_url: str, answer: str) -> tuple[dict | None, str]:
    """Compile one verified run. Returns (entry, reason)."""
    if is_action_script(code):
        return None, "script performs an action (fill/press/submit)"
    try:
        html, url, status = fetch(final_url)
    except Exception as e:  # noqa: BLE001
        return None, f"fetch failed: {type(e).__name__}"
    if status != 200 or not html:
        return None, f"GET returned {status} / not HTML"
    root = parse(html)
    want = norm(answer)
    if want.casefold() not in page_text(root).casefold():
        return None, "answer not in the GET page text (needs JS or the browser)"
    hits = [n for n in walk(root) if n.tag not in SKIP and norm(text_of(n)) == want]
    for n in sorted(hits, key=lambda n: -len(list(walk(n)))):  # outermost element with exactly this text
        sel = selector_for(n)
        got = select(root, sel)
        if len(got) == 1 and norm(text_of(got[0])) == want:
            return {"url": final_url, "final_url": url, "selector": sel, "answer": answer}, "ok"
    return None, "no element whose whole text is the answer, with a unique selector"


def replay(entry: dict) -> dict:
    """Same result shape as a browser run (answer, final_url, final_text, error, run_s)."""
    t0 = time.perf_counter()
    try:
        html, url, status = fetch(entry["url"])
    except Exception as e:  # noqa: BLE001
        return {"answer": None, "error": f"fetch: {type(e).__name__}", "run_s": round(time.perf_counter() - t0, 3)}
    root = parse(html) if html else None
    got = select(root, entry["selector"]) if root else []
    ans = norm(text_of(got[0])) if len(got) == 1 else None
    title = next((norm(text_of(n)) for n in walk(root) if n.tag == "title"), "") if root else ""
    return {"answer": ans, "final_url": url, "final_text": page_text(root) if root else "", "final_title": title,
            "error": None if ans else f"selector matched {len(got)} elements (status {status})",
            "run_s": round(time.perf_counter() - t0, 3), "http": True}


def same_answer(a, b) -> bool:
    return norm(str(a or "")).casefold() == norm(str(b or "")).casefold()


def dumps(entry: dict) -> str:
    return json.dumps(entry, ensure_ascii=False)

