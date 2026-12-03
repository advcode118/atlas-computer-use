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
import codecs
import contextvars
import copy
import ipaddress
import json
import math
import os
import re
import socket
import time
import unicodedata
import urllib.parse
from html import escape as html_escape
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
REDIRECT_STATUSES = {301, 302, 303, 307, 308}
MAX_REDIRECT_HOPS = 5
CONTEXT_K = (12, 24, 48, 72)  # literal context tried on each side of the answer, shortest first

# Inline CSS that makes text invisible or whose effect this static parser cannot disprove. Declarations are parsed
# property-by-property so border-color/background-position and custom properties do not match them accidentally.
_IMPORTANT_TAIL = re.compile(r"(?:\s*!\s*important\b)+\s*$", re.IGNORECASE)
_CSS_NUMBER = re.compile(r"^([+-]?(?:\d+(?:\.\d+)?|\.\d+)(?:e[+-]?\d+)?)([a-z%]*)$", re.IGNORECASE)
_TITLE_SKIPPED_ANCESTORS = {"svg", "math", "iframe", "template", "noscript"}


def _style_declarations(style: str) -> list[str]:
    """Split inline CSS on top-level semicolons, keeping function arguments and quoted text intact."""
    declarations, current = [], []
    quote = None
    escaped = False
    depth = 0
    text = style or ""
    i = 0
    while i < len(text):
        ch = text[i]
        if escaped:
            current.append(ch)
            escaped = False
        elif quote:
            current.append(ch)
            if ch == "\\":
                escaped = True
            elif ch == quote:
                quote = None
        elif ch == "\\":
            current.append(ch)
            escaped = True
        elif ch == "/" and text[i + 1:i + 2] == "*":
            end = text.find("*/", i + 2)
            i = len(text) if end < 0 else end + 2
            continue
        elif ch in {"'", '"'}:
            quote = ch
            current.append(ch)
        elif ch == "(":
            depth += 1
            current.append(ch)
        elif ch == ")":
            depth = max(0, depth - 1)
            current.append(ch)
        elif ch == ";" and depth == 0:
            declarations.append("".join(current))
            current = []
        else:
            current.append(ch)
        i += 1
    declarations.append("".join(current))
    return declarations


def _css_unescape(text: str) -> str:
    def replacement(match):
        digits, escaped_char = match.groups()
        if digits:
            try:
                return chr(int(digits, 16))
            except ValueError:
                return "\ufffd"
        return escaped_char

    return re.sub(r"\\(?:([0-9a-fA-F]{1,6})\s?|(.))", replacement, text, flags=re.DOTALL)


def _css_number_value(value: str) -> float | None:
    match = _CSS_NUMBER.fullmatch(value.strip())
    if not match:
        return None
    try:
        return float(match.group(1))
    except ValueError:
        return None


def _css_zero(value: str, *, negative_is_zero: bool = False) -> bool | None:
    """Whether a simple numeric CSS value computes to zero; None means this parser cannot tell."""
    number = _css_number_value(value)
    if number is None:
        return None
    return number <= 0 if negative_is_zero else number == 0


def _css_color_hidden(value: str) -> bool:
    """Whether a color declaration is transparent/alpha-zero or too indirect for static disproof."""
    if value == "transparent":
        return True
    if value in {"inherit", "initial", "unset", "revert", "revert-layer", "currentcolor"}:
        return True
    if "var(" in value or "env(" in value:
        return True
    if value.startswith("#"):
        digits = value[1:]
        if len(digits) not in {3, 4, 6, 8} or not re.fullmatch(r"[0-9a-f]+", digits):
            return True
        if len(digits) == 4:
            return int(digits[-1], 16) == 0
        if len(digits) == 8:
            return int(digits[-2:], 16) == 0
        return False
    if re.match(r"^(?:rgba?|hsla?|hwb|lab|lch|oklab|oklch|color)\(", value):
        inside = value[value.find("(") + 1:value.rfind(")")] if value.endswith(")") else ""
        if not inside:
            return True
        alpha = None
        if "/" in inside:
            alpha = inside.rsplit("/", 1)[1].strip()
        else:
            pieces = [piece.strip() for piece in inside.split(",")]
            if len(pieces) >= 4:
                alpha = pieces[-1]
        if alpha is None:
            return False
        zero = _css_zero(alpha, negative_is_zero=True)
        return zero is not False
    return not bool(re.fullmatch(r"[a-z][a-z-]*", value))


def _large_negative_position(value: str) -> bool:
    if value == "auto":
        return False
    number = _css_number_value(value)
    if number is None:
        return True
    return number <= -100


def _visibility_declaration_hidden(prop: str, raw_value: str) -> bool:
    """Fail closed on a visibility-affecting declaration whose computed effect cannot be disproved."""
    value = _IMPORTANT_TAIL.sub("", _css_unescape(raw_value)).strip()
    if not value or "!" in value:
        return True
    lowered = " ".join(value.lower().split())
    if prop == "display":
        if lowered == "none":
            return True
        return not bool(re.fullmatch(r"[a-z][a-z -]*", lowered))
    if prop == "visibility":
        return lowered in {"hidden", "collapse"} or lowered not in {"visible"}
    if prop == "opacity":
        zero = _css_zero(lowered, negative_is_zero=True)
        return zero is not False
    if prop in {"font-size", "height", "width"}:
        zero = _css_zero(lowered)
        return zero is not False
    if prop == "color":
        return _css_color_hidden(lowered)
    if prop == "clip-path":
        return lowered != "none"
    if prop == "clip":
        return lowered != "auto"
    return _large_negative_position(lowered)


def _inline_style_hidden(style: str) -> bool:
    for declaration in _style_declarations(style):
        prop, separator, value = declaration.partition(":")
        prop = _css_unescape(prop).strip().lower()
        if not separator or prop not in {
            "display", "visibility", "opacity", "font-size", "color", "clip-path", "clip",
            "height", "width", "text-indent", "left", "top",
        }:
            continue
        if _visibility_declaration_hidden(prop, value):
            return True
    return False


def WIDE_ON() -> bool:
    return os.environ.get("ATLAS_HTTP_WIDE", "1") != "0"  # safe rules are reusable across processes by default


class Node:
    __slots__ = ("tag", "attrs", "kids", "parent", "hidden", "_css_analysis", "_css_hidden")

    def __init__(self, tag, attrs, parent):
        self.tag, self.attrs, self.kids, self.parent = tag, attrs, [], parent
        self._css_analysis = None
        self._css_hidden = None
        style = attrs.get("style") or ""
        aria = (attrs.get("aria-hidden") or "").strip().lower()
        self.hidden = ("hidden" in attrs or aria in {"true", "1", "yes"}
                       or (tag in {"dialog", "details"} and "open" not in attrs)
                       or _inline_style_hidden(style))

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


_HIDING_CSS_PROPS = {
    "display", "visibility", "opacity", "font-size", "color", "clip-path", "clip",
    "height", "width", "text-indent", "left", "top",
}
_CSS_CONTAINER_AT_RULES = {"@media", "@supports", "@layer", "@scope", "@container", "@starting-style"}
_CSS_IGNORED_BLOCK_AT_RULES = {
    "@font-face", "@keyframes", "@-webkit-keyframes", "@page", "@property", "@counter-style",
    "@viewport", "@font-feature-values",
}
_HIDING_CSS_HINT = re.compile(
    r"(?:display|visibility|opacity|clip-path|clip|font-size|color|height|width|text-indent|left|top)\s*:",
    re.IGNORECASE,
)


def _css_strip_comments(text: str) -> str:
    out = []
    quote = None
    escaped = False
    i = 0
    while i < len(text or ""):
        ch = text[i]
        if escaped:
            out.append(ch)
            escaped = False
        elif quote:
            out.append(ch)
            if ch == "\\":
                escaped = True
            elif ch == quote:
                quote = None
        elif ch == "\\":
            out.append(ch)
            escaped = True
        elif ch in {"'", '"'}:
            quote = ch
            out.append(ch)
        elif ch == "/" and text[i + 1:i + 2] == "*":
            end = text.find("*/", i + 2)
            if end < 0:
                break
            i = end + 2
            continue
        else:
            out.append(ch)
        i += 1
    return "".join(out)


def _css_block_end(text: str, start: int) -> int | None:
    """Index of the brace closing a block opened just before ``start``; quotes are not structure."""
    depth = 1
    quote = None
    escaped = False
    i = start
    while i < len(text):
        ch = text[i]
        if escaped:
            escaped = False
        elif quote:
            if ch == "\\":
                escaped = True
            elif ch == quote:
                quote = None
        elif ch == "\\":
            escaped = True
        elif ch in {"'", '"'}:
            quote = ch
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return None


def _scan_css_rules(css: str, at_context: tuple[str, ...] = ()) -> tuple[list[dict], bool, bool]:
    """Small conservative stylesheet scanner: ordinary rules, nested conditional rules, imports, malformed input.

    It is not a CSS engine. Its only job is to find element rules whose declarations can hide text. At-rules
    whose bodies are not element rules (@keyframes, @font-face, @page, ...) are skipped so animation keyframes
    such as ``from { opacity: 0 }`` are never mistaken for element hiding.
    """
    rules = []
    imported = False
    malformed = False
    i = 0
    while i < len(css):
        while i < len(css) and css[i].isspace():
            i += 1
        if i >= len(css):
            break
        start = i
        quote = None
        escaped = False
        depth = 0
        while i < len(css):
            ch = css[i]
            if escaped:
                escaped = False
            elif quote:
                if ch == "\\":
                    escaped = True
                elif ch == quote:
                    quote = None
            elif ch == "\\":
                escaped = True
            elif ch in {"'", '"'}:
                quote = ch
            elif ch in "([":
                depth += 1
            elif ch in ")]":
                depth = max(0, depth - 1)
            elif depth == 0 and ch in ";{":
                break
            i += 1
        prelude = css[start:i].strip()
        if i >= len(css):
            malformed = malformed or bool(prelude)
            break
        if css[i] == ";":
            if re.match(r"@import\b", prelude, re.IGNORECASE):
                imported = True
            i += 1
            continue
        end = _css_block_end(css, i + 1)
        closed = end is not None
        body = css[i + 1:end if closed else len(css)]
        malformed = malformed or not closed
        if prelude.startswith("@"):
            name = prelude.split(None, 1)[0].lower()
            if name.startswith("@import"):
                imported = True
            elif name in _CSS_IGNORED_BLOCK_AT_RULES:
                pass
            else:
                nested, nested_import, nested_malformed = _scan_css_rules(body, at_context + (prelude,))
                rules.extend(nested)
                imported = imported or nested_import
                malformed = malformed or nested_malformed
                if name not in _CSS_CONTAINER_AT_RULES and nested and _HIDING_CSS_HINT.search(body):
                    malformed = True
        elif prelude:
            nested_rules, nested_malformed = _scan_style_rule_body(body, prelude, at_context)
            rules.extend(nested_rules)
            malformed = malformed or nested_malformed
        if not closed:
            break
        i = end + 1
    return rules, imported, malformed


def _css_split_commas(text: str) -> list[str]:
    parts = []
    current = []
    quote = None
    escaped = False
    depth = 0
    for ch in text or "":
        if escaped:
            current.append(ch)
            escaped = False
        elif quote:
            current.append(ch)
            if ch == "\\":
                escaped = True
            elif ch == quote:
                quote = None
        elif ch == "\\":
            current.append(ch)
            escaped = True
        elif ch in {"'", '"'}:
            quote = ch
            current.append(ch)
        elif ch in "([":
            depth += 1
            current.append(ch)
        elif ch in ")]":
            depth = max(0, depth - 1)
            current.append(ch)
        elif ch == "," and depth == 0:
            parts.append("".join(current).strip())
            current = []
        else:
            current.append(ch)
    parts.append("".join(current).strip())
    return [part for part in parts if part]


def _nested_selector_text(parent: str, nested: str) -> str:
    parents = _css_split_commas(parent)
    children = _css_split_commas(nested)
    resolved = []
    for outer in parents:
        for inner in children:
            if "&" in inner:
                resolved.append(inner.replace("&", outer))
            elif inner.startswith((">", "+", "~")):
                resolved.append(outer + inner)
            else:
                resolved.append(outer + " " + inner)
    return ", ".join(x for x in resolved if x.strip())


def _scan_style_rule_body(body: str, selector_text: str, at_context: tuple[str, ...]) -> tuple[list[dict], bool]:
    """Declarations and nested rules in one style-rule body.

    CSS nesting is valid stylesheet syntax, so treating nested braces as inert declaration text would fail open.
    This scanner resolves the common nested-selector forms and conservatively marks malformed nesting ambiguous.
    """
    rules = []
    declarations = []
    malformed = False
    i = 0
    start = 0
    while i < len(body):
        quote = None
        escaped = False
        depth = 0
        while i < len(body):
            ch = body[i]
            if escaped:
                escaped = False
            elif quote:
                if ch == "\\":
                    escaped = True
                elif ch == quote:
                    quote = None
            elif ch == "\\":
                escaped = True
            elif ch in {"'", '"'}:
                quote = ch
            elif ch in "([":
                depth += 1
            elif ch in ")]":
                depth = max(0, depth - 1)
            elif depth == 0 and ch in ";{":
                break
            i += 1
        piece = body[start:i].strip()
        if i >= len(body):
            if piece:
                declarations.append(piece)
            break
        if body[i] == ";":
            if piece:
                declarations.append(piece)
            i += 1
            start = i
            continue
        end = _css_block_end(body, i + 1)
        closed = end is not None
        inner = body[i + 1:end if closed else len(body)]
        malformed = malformed or not closed
        if piece:
            nested_parent = selector_text if piece.startswith("@") else _nested_selector_text(selector_text, piece)
            nested_context = at_context + ((piece,) if piece.startswith("@") else ())
            nested_rules, nested_bad = _scan_style_rule_body(inner, nested_parent, nested_context)
            rules.extend(nested_rules)
            malformed = malformed or nested_bad
        else:
            malformed = True
        if not closed:
            start = len(body)
            break
        i = end + 1
        start = i
    if declarations:
        rules.insert(0, {"selector_text": selector_text, "declarations": declarations, "at_context": at_context})
    return rules, malformed


def _css_enclosed(text: str, start: int) -> tuple[str | None, int | None]:
    """(contents, index after close) for a bracket/parenthesis opened at ``start``."""
    opening = text[start:start + 1]
    closing = {"[": "]", "(": ")"}.get(opening)
    if closing is None:
        return None, None
    depth = 0
    quote = None
    escaped = False
    i = start
    while i < len(text):
        ch = text[i]
        if escaped:
            escaped = False
        elif quote:
            if ch == "\\":
                escaped = True
            elif ch == quote:
                quote = None
        elif ch == "\\":
            escaped = True
        elif ch in {"'", '"'}:
            quote = ch
        elif ch == opening:
            depth += 1
        elif ch == closing:
            depth -= 1
            if depth == 0:
                return text[start + 1:i], i + 1
        i += 1
    return None, None


def _consume_css_ident(text: str, start: int) -> tuple[str, int]:
    i = start
    while i < len(text):
        ch = text[i]
        if ch == "\\":
            i += 1
            if i >= len(text):
                break
            if re.match(r"[0-9a-fA-F]", text[i]):
                count = 0
                while i < len(text) and count < 6 and re.match(r"[0-9a-fA-F]", text[i]):
                    i += 1
                    count += 1
                if i < len(text) and text[i].isspace():
                    i += 1
            else:
                i += 1
            continue
        if ch.isalnum() or ch in {"_", "-"} or ord(ch) >= 128:
            i += 1
            continue
        break
    return text[start:i], i


def _parse_attribute_simple(content: str) -> tuple:
    match = re.match(r"^([^\s~|^$*=\]]+)\s*(?:(~=|\|=|\^=|\$=|\*=|=)\s*(.*?)\s*)?$",
                     (content or "").strip(), re.DOTALL)
    if not match:
        return ("unknown",)
    name, op, raw_value = match.groups()
    name = _css_unescape(name).split("|")[-1].lower()
    if op is None:
        return ("attr", name, None, None, False)
    value = (raw_value or "").strip()
    insensitive = False
    flag = re.search(r"\s+([iIsS])$", value)
    if flag:
        insensitive = flag.group(1).lower() == "i"
        value = value[:flag.start()].rstrip()
    if len(value) >= 2 and value[:1] == value[-1:] and value[:1] in "\"'":
        value = value[1:-1]
    return ("attr", name, op, _css_unescape(value), insensitive)


def _parse_type_selector(text: str, pos: int, simples: list) -> tuple[int, bool]:
    token = ""
    if pos < len(text) and text[pos] == "|":
        pos += 1
    elif pos < len(text) and text[pos] == "*":
        token = "*"
        pos += 1
    else:
        token, pos = _consume_css_ident(text, pos)
    if pos < len(text) and text[pos] == "|" and text[pos + 1:pos + 2] != "=":
        pos += 1
        if pos < len(text) and text[pos] == "*":
            token = "*"
            pos += 1
        else:
            token, pos = _consume_css_ident(text, pos)
    if not token:
        return pos, False
    simples.append(("universal",) if token == "*" else ("tag", _css_unescape(token).lower()))
    return pos, True


def _parse_compound_selector(text: str) -> dict | None:
    simples = []
    pseudo_element = False
    i = 0
    if i < len(text) and text[i] not in "#.[" and not text.startswith(":"):
        i, ok = _parse_type_selector(text, i, simples)
        if not ok:
            return None
    elif text.startswith("|"):
        i, ok = _parse_type_selector(text, i, simples)
        if not ok:
            return None
    while i < len(text):
        ch = text[i]
        if ch in "#.":
            ident, end = _consume_css_ident(text, i + 1)
            if not ident:
                return None
            simples.append(("id" if ch == "#" else "class", _css_unescape(ident)))
            i = end
        elif ch == "[":
            content, end = _css_enclosed(text, i)
            if content is None or end is None:
                return None
            simples.append(_parse_attribute_simple(content))
            i = end
        elif ch == ":":
            double = text[i + 1:i + 2] == ":"
            pos = i + (2 if double else 1)
            ident, end = _consume_css_ident(text, pos)
            if not ident:
                return None
            name = _css_unescape(ident).lower()
            arg = None
            if end < len(text) and text[end] == "(":
                arg, end = _css_enclosed(text, end)
                if arg is None or end is None:
                    return None
            if double or name in {"before", "after", "first-line", "first-letter"}:
                pseudo_element = True
            else:
                simples.append(("pseudo", name, arg))
            i = end
        else:
            return None
    if not simples and not pseudo_element:
        return None
    return {"simples": simples, "pseudo_element": pseudo_element}


def _selector_tokens(selector: str) -> list[str] | None:
    """Alternating compound/combinator tokens for one complex selector, or None when malformed."""
    tokens = []
    buf = []
    quote = None
    parens = 0
    brackets = 0
    saw_space = False
    malformed = False
    text = (selector or "").strip()
    i = 0

    def flush():
        if buf:
            tokens.append("".join(buf))
            buf.clear()

    while i < len(text):
        ch = text[i]
        depth = parens + brackets
        if quote:
            buf.append(ch)
            if ch == "\\" and i + 1 < len(text):
                buf.append(text[i + 1])
                i += 1
            elif ch == quote:
                quote = None
        elif ch == "\\":
            buf.append(ch)
            i += 1
            if i >= len(text):
                malformed = True
                break
            if re.match(r"[0-9a-fA-F]", text[i]):
                count = 0
                while i < len(text) and count < 6 and re.match(r"[0-9a-fA-F]", text[i]):
                    buf.append(text[i])
                    i += 1
                    count += 1
                if i < len(text) and text[i].isspace():
                    buf.append(text[i])
                    i += 1
            else:
                buf.append(text[i])
                i += 1
            continue
        elif ch in {"'", '"'}:
            quote = ch
            buf.append(ch)
        elif ch == "(":
            parens += 1
            buf.append(ch)
        elif ch == ")":
            parens -= 1
            if parens < 0:
                malformed = True
                break
            buf.append(ch)
        elif ch == "[":
            brackets += 1
            buf.append(ch)
        elif ch == "]":
            brackets -= 1
            if brackets < 0:
                malformed = True
                break
            buf.append(ch)
        elif depth == 0 and ch.isspace():
            flush()
            saw_space = True
        elif depth == 0 and ch in ">+~":
            flush()
            if not tokens or tokens[-1] in {" ", ">", "+", "~"}:
                malformed = True
                break
            tokens.append(ch)
            saw_space = False
        else:
            if saw_space:
                if tokens and tokens[-1] not in {" ", ">", "+", "~"}:
                    tokens.append(" ")
                saw_space = False
            buf.append(ch)
        i += 1
    flush()
    if malformed or quote or parens or brackets or not tokens or len(tokens) % 2 == 0:
        return None
    combinators = {" ", ">", "+", "~"}
    for index, token in enumerate(tokens):
        if (index % 2 == 0) == (token in combinators):
            return None
    return tokens


def _attribute_matches(node: Node, name: str, op: str | None, value: str | None, insensitive: bool) -> bool:
    if name not in node.attrs:
        return False
    if op is None:
        return True
    actual = str(node.attrs.get(name) or "")
    wanted = str(value or "")
    if insensitive:
        actual, wanted = actual.casefold(), wanted.casefold()
    if op == "=":
        return actual == wanted
    if op == "~=":
        return wanted in actual.split()
    if op == "|=":
        return actual == wanted or actual.startswith(wanted + "-")
    if op == "^=":
        return bool(wanted) and actual.startswith(wanted)
    if op == "$=":
        return bool(wanted) and actual.endswith(wanted)
    if op == "*=":
        return bool(wanted) and wanted in actual
    return False


def _compound_matches(node: Node, parsed: dict) -> bool:
    if not isinstance(node, Node) or node.tag == "#root":
        return False
    for simple in parsed.get("simples") or []:
        kind = simple[0]
        if kind == "universal":
            continue
        if kind == "tag":
            if node.tag != simple[1]:
                return False
        elif kind == "id":
            if str(node.attrs.get("id") or "") != simple[1]:
                return False
        elif kind == "class":
            if simple[1] not in (node.attrs.get("class") or "").split():
                return False
        elif kind == "attr":
            if not _attribute_matches(node, *simple[1:]):
                return False
        elif kind == "pseudo":
            # State/structure pseudo-classes this static parser cannot disprove remain possible. That is a
            # conservative over-match for a hiding rule, never permission to treat a hidden node as visible.
            if simple[1] == "root" and node.tag != "html":
                return False
        elif kind == "unknown":
            continue
    return True


def _previous_elements(node: Node) -> list[Node]:
    parent = node.parent
    if not isinstance(parent, Node):
        return []
    siblings = [k for k in parent.kids if isinstance(k, Node)]
    try:
        index = siblings.index(node)
    except ValueError:
        return []
    return siblings[:index]


def _selector_matches_at(node: Node, compounds: list[dict], combinators: list[str], index: int) -> bool:
    if not _compound_matches(node, compounds[index]):
        return False
    if index == 0:
        return True
    combinator = combinators[index - 1]
    if combinator == ">":
        return isinstance(node.parent, Node) and _selector_matches_at(node.parent, compounds, combinators, index - 1)
    if combinator == " ":
        parent = node.parent
        while isinstance(parent, Node):
            if _selector_matches_at(parent, compounds, combinators, index - 1):
                return True
            parent = parent.parent
        return False
    previous = _previous_elements(node)
    if combinator == "+":
        return bool(previous) and _selector_matches_at(previous[-1], compounds, combinators, index - 1)
    if combinator == "~":
        return any(_selector_matches_at(sib, compounds, combinators, index - 1) for sib in reversed(previous))
    return False


def _selector_could_match(node: Node, selector: str) -> bool:
    """Whether ``selector`` matches or cannot be statically disproved for this element.

    Unsupported or malformed selector syntax is ambiguity: because the declaration is hiding CSS, ambiguity
    resolves toward hiding. Pseudo-element rules are the exception because they never hide the real element's
    text itself.
    """
    tokens = _selector_tokens(selector)
    if tokens is None:
        return True
    raw_compounds = tokens[::2]
    combinators = tokens[1::2]
    compounds = [_parse_compound_selector(part) for part in raw_compounds]
    if any(part is None for part in compounds):
        return True
    if any(part.get("pseudo_element") for part in compounds):
        return False
    return _selector_matches_at(node, compounds, combinators, len(compounds) - 1)


def _selector_list_could_match(node: Node, selector_text: str) -> bool:
    selectors = _css_split_commas(selector_text)
    if not selectors:
        return True
    return any(_selector_could_match(node, selector) for selector in selectors)


def _stylesheet_declaration_hidden(prop: str, raw_value: str) -> bool:
    """Whether one embedded-stylesheet declaration hides text or is too dynamic to disprove.

    Inline styles stay deliberately stricter (``_visibility_declaration_hidden``). For a stylesheet rule we can
    use static CSS knowledge to avoid calling ordinary visible values hidden: ``font-size: medium``,
    ``width: auto`` and ``color: inherit`` do not themselves hide text. Dynamic values remain fail-closed.
    """
    value = _IMPORTANT_TAIL.sub("", _css_unescape(raw_value)).strip()
    if not value or "!" in value:
        return True
    lowered = " ".join(value.lower().split())
    dynamic = any(fn in lowered for fn in ("var(", "calc(", "env("))
    inherited_uncertain = lowered in {"inherit", "unset", "revert", "revert-layer"}
    if prop == "display":
        return lowered == "none" or dynamic or not bool(re.fullmatch(r"[a-z][a-z -]*", lowered))
    if prop == "visibility":
        return lowered in {"hidden", "collapse"} or dynamic or (lowered != "visible" and lowered != "initial")
    if prop == "opacity":
        zero = _css_zero(lowered, negative_is_zero=True)
        if zero is not None:
            return zero
        if lowered == "initial":
            return False
        return True
    if prop == "font-size":
        zero = _css_zero(lowered)
        if zero is not None:
            return zero
        if dynamic or inherited_uncertain:
            return True
        if lowered in {"xx-small", "x-small", "small", "medium", "large", "x-large", "xx-large", "xxx-large",
                       "smaller", "larger", "initial"}:
            return False
        return True
    if prop == "color":
        if lowered in {"inherit", "initial", "unset", "revert", "revert-layer", "currentcolor"}:
            return False
        return _css_color_hidden(lowered)
    if prop == "clip-path":
        return lowered != "none"
    if prop == "clip":
        return lowered != "auto"
    if prop in {"height", "width"}:
        zero = _css_zero(lowered)
        if zero is not None:
            return zero
        if dynamic or inherited_uncertain:
            return True
        if lowered == "auto" or lowered.endswith("content"):
            return False
        return True
    return _large_negative_position(lowered)


def _css_rule_hides(rule: dict) -> bool:
    for declaration in rule.get("declarations") or []:
        prop, separator, value = declaration.partition(":")
        prop = _css_unescape(prop).strip().lower()
        if separator and prop in _HIDING_CSS_PROPS and _stylesheet_declaration_hidden(prop, value):
            return True
    return False


def _root_of(n: Node) -> Node:
    while isinstance(n.parent, Node):
        n = n.parent
    return n


def _css_analysis(root: Node) -> dict:
    top = _root_of(root)
    if top._css_analysis is not None:
        return top._css_analysis
    rules = []
    imported = False
    ambiguous = False
    for style in walk(top):
        if style.tag != "style":
            continue
        # Template/noscript/iframe contents are inert in the browser-proved document (or belong to another
        # document). Their text must not become hiding rules for the outer page. SVG <style> remains active:
        # unlike those containers it is part of this document's CSS cascade.
        if _closest(style, {"template", "noscript", "iframe"}) is not None:
            continue
        css = _css_strip_comments(_raw_text(style))
        parsed, imports, malformed = _scan_css_rules(css)
        imported = imported or imports or bool(re.search(r"@import\b", css, re.IGNORECASE))
        rules.extend(rule for rule in parsed if _css_rule_hides(rule))
        ambiguous = ambiguous or (malformed and bool(_HIDING_CSS_HINT.search(css)))
    top._css_analysis = {"rules": rules, "import": imported, "ambiguous": ambiguous}
    return top._css_analysis


def _css_node_hidden(n: Node) -> bool:
    """Whether an embedded stylesheet hiding rule matches (or ambiguously may match) this element."""
    if not isinstance(n, Node) or n.tag == "#root":
        return False
    if n._css_hidden is not None:
        return n._css_hidden
    analysis = _css_analysis(n)
    hidden = bool(analysis.get("ambiguous"))
    if not hidden:
        hidden = any(_selector_list_could_match(n, rule.get("selector_text") or "")
                     for rule in analysis.get("rules") or [])
    n._css_hidden = hidden
    return hidden


def rendered(n) -> bool:
    """Whether this node is inside a rendered subtree given the HTML's own evidence."""
    while isinstance(n, Node):
        if n.tag in SKIP or n.hidden or _css_node_hidden(n):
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


def visibility_uncertain(root: Node, node: Node | None = None, *,
                         browser_visibility_verified: bool = False) -> bool:
    """Whether visibility still depends on CSS this static parse cannot inspect.

    Embedded hiding rules are no longer blanket uncertainty: they are analyzed element-by-element in
    ``rendered``. External stylesheets remain uncertain without verified browser evidence. ``@import`` is
    fail-closed even with that evidence because the static parser cannot bound which imported rules apply.
    """
    analysis = _css_analysis(root)
    if analysis.get("import") or analysis.get("ambiguous"):
        return True
    external = any(n.tag == "link" and "stylesheet" in (n.attrs.get("rel") or "").lower() for n in walk(root))
    has_hiding_style = bool(analysis.get("rules"))
    if (external or has_hiding_style) and not browser_visibility_verified:
        return True
    if node is not None:
        current = node
        while isinstance(current, Node):
            if _css_node_hidden(current):
                return True
            current = current.parent
    return False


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


def _raw_text(n) -> str:
    """textContent-like text independent of visibility (currently needed for <title>, which CSS cannot hide)."""
    if isinstance(n, str):
        return n
    if not isinstance(n, Node):
        return ""
    return "".join(_raw_text(k) for k in n.kids)


def _document_title_node(n: Node) -> bool:
    """Whether a <title> is in the HTML document tree rather than embedded SVG/MathML or inert content."""
    parent = n.parent
    while isinstance(parent, Node):
        if parent.tag in _TITLE_SKIPPED_ANCESTORS:
            return False
        parent = parent.parent
    return True


def page_title(root: Node) -> str:
    """The first document HTML title, normalized like the browser's document.title evidence channel."""
    n = next((x for x in walk(root) if x.tag == "title" and _document_title_node(x)), None)
    return norm(_raw_text(n)) if n is not None else ""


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
    """Any non-read HTTP request in the browser run makes static HTTP compilation ineligible.

    The compact run log is [method, url, main-frame nav, sends-slot]; dict rows are the richer
    equivalent. Unlike the older heuristic, even a third-party beacon is enough: compilation is a
    zero-write proof, not a write-classification judgement.
    """
    del final_url  # host heuristics are intentionally no longer part of the zero-write proof
    for row in requests or []:
        if isinstance(row, dict):
            if row.get("disposition") == "local_abort":
                continue
            method = str(row.get("method") or "").upper()
            url = str(row.get("url") or "")
        else:
            try:
                method, url = str(row[0]).upper(), str(row[1])
            except (TypeError, IndexError):
                return "run request log is malformed"
        if method not in READ_METHODS:
            host = urllib.parse.urlsplit(url).netloc or url
            return f"run sent a {method} request to {host}"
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


def _path_units(path: str) -> list[dict]:
    """Raw path segments with their exact positions; decoding uses unquote, never unquote_plus."""
    units = []
    pos = 0
    for index, raw in enumerate((path or "").split("/")):
        start, end = pos, pos + len(raw)
        units.append({"index": index, "raw": raw, "decoded": urllib.parse.unquote(raw),
                      "start": start, "end": end})
        pos = end + 1
    return units


def _query_units(query: str) -> list[dict]:
    """Complete query parameter values in order, decoded with parse_qsl semantics.

    Raw scanning only preserves positions and exact keys; the decoded key/value pair itself comes
    from parse_qsl whenever possible. Empty ``&`` separators carry no pair and consume no value.
    """
    logical = iter(urllib.parse.parse_qsl(query or "", keep_blank_values=True))
    units = []
    pos = 0
    for pair_index, pair in enumerate((query or "").split("&") if query else []):
        start = pos
        pos += len(pair) + 1
        if pair == "":
            continue
        eq = pair.find("=")
        raw_key = pair[:eq] if eq >= 0 else pair
        raw_value = pair[eq + 1:] if eq >= 0 else ""
        try:
            key, value = next(logical)
        except StopIteration:
            key, value = urllib.parse.unquote_plus(raw_key), urllib.parse.unquote_plus(raw_value)
        value_start = start + eq + 1 if eq >= 0 else start + len(pair)
        units.append({"pair_index": pair_index, "key": key, "raw_key": raw_key, "value": value,
                      "raw_value": raw_value, "raw_pair": pair, "has_equals": eq >= 0,
                      "start": value_start, "end": start + len(pair)})
    return units


def _parsed_url_units(url: str):
    parts = urllib.parse.urlsplit(str(url))
    return parts, {"path": _path_units(parts.path or ""), "query": _query_units(parts.query or "")}


def _match_unit_form(donor: str, raw: str, decoded: str, component: str) -> str | None:
    """The donor spelling represented by one complete decoded path segment/query value, if any."""
    donor = str(donor)
    if not donor:
        return None
    if decoded == donor:
        if raw == donor:
            return "raw"
        if component == "query" and "+" in raw:
            return "quote_plus"
        return "quote"
    for form, spelling in _url_form_pairs(donor):
        if form in {"raw", "quote", "quote_plus"}:
            continue  # decoded==donor above is the only safe raw/encoded identity
        if decoded == spelling or raw == spelling:
            return form
    return None


def _unit_raw_and_decoded(unit: dict, component: str) -> tuple[str, str]:
    if component == "path":
        return str(unit.get("raw") or ""), str(unit.get("decoded") or "")
    return str(unit.get("raw_value") or ""), str(unit.get("value") or "")


def _unit_key(unit: dict, component: str):
    return unit.get("index") if component == "path" else unit.get("pair_index")


def _loc_for_unit(component: str, unit: dict, form: str) -> dict:
    loc = {"component": component, "start": unit["start"], "end": unit["end"], "form": form}
    if component == "path":
        loc["index"] = unit["index"]
    else:
        loc.update({"key": unit.get("key") or "", "pair_index": unit["pair_index"]})
    return loc


def derive_url_slots(template: str | None, donor_params: dict | None) -> dict[str, list[dict]]:
    """Unique COMPLETE path-segment/query-value donor matches; ambiguous slots get no positions."""
    names = [str(k) for k in (donor_params or {})]
    out = {name: [] for name in names}
    if not template:
        return out
    try:
        _parts, units = _parsed_url_units(str(template))
    except ValueError:
        return out
    for name in names:
        donor = str((donor_params or {}).get(name) or "")
        matches = []
        for component in ("path", "query"):
            for unit in units[component]:
                raw, decoded = _unit_raw_and_decoded(unit, component)
                if not raw:
                    continue
                form = _match_unit_form(donor, raw, decoded, component)
                if form:
                    matches.append(_loc_for_unit(component, unit, form))
        # One donor value in two places may be coincidence rather than the same slot.  Fail closed;
        # caller-supplied metadata can still explicitly cover multiple complete occurrences.
        if len(matches) == 1:
            out[name] = matches
    return out


def _valid_url_locs(locs) -> list[dict]:
    valid = []
    for loc in locs or []:
        if not isinstance(loc, dict) or loc.get("component") not in {"path", "query"}:
            return []
        component = loc["component"]
        form = str(loc.get("form") or "raw")
        if form not in {"raw", "quote", "quote_plus", "dash", "underscore", "compact"}:
            return []
        clean = {"component": component, "form": form}
        for key in ("start", "end", "index", "pair_index"):
            if key in loc:
                try:
                    clean[key] = int(loc.get(key))
                except (TypeError, ValueError):
                    return []
                if clean[key] < 0:
                    return []
        if ("start" in clean) != ("end" in clean):
            return []
        if "start" in clean and clean["end"] <= clean["start"]:
            return []
        if component == "path" and "index" not in clean and "start" not in clean:
            return []
        if component == "query" and "pair_index" not in clean and "start" not in clean:
            return []
        if component == "query" and "key" in loc:
            if not isinstance(loc.get("key"), str):
                return []
            clean["key"] = loc["key"]
        valid.append(clean)
    return valid


def _url_components(url: str):
    parts = urllib.parse.urlsplit(str(url))
    return parts, {"path": parts.path or "", "query": parts.query or "", "fragment": parts.fragment or ""}


def _unit_matches_loc(unit: dict, loc: dict, component: str) -> bool:
    if component == "path":
        if "index" in loc and unit.get("index") != loc["index"]:
            return False
    else:
        if "pair_index" in loc and unit.get("pair_index") != loc["pair_index"]:
            return False
        if "key" in loc and unit.get("key") != loc["key"]:
            return False
    if "start" in loc and (unit.get("start"), unit.get("end")) != (loc["start"], loc["end"]):
        return False
    return True


def _unit_for_loc(units: dict, loc: dict) -> dict | None:
    component = loc["component"]
    found = [unit for unit in units[component] if _unit_matches_loc(unit, loc, component)]
    return found[0] if len(found) == 1 else None


def _slot_units(url: str, donor: str) -> list[tuple[str, dict, str]]:
    """All complete path/query units that represent ``donor`` in a known slot spelling."""
    try:
        _parts, units = _parsed_url_units(url)
    except ValueError:
        return []
    found = []
    for component in ("path", "query"):
        for unit in units[component]:
            raw, decoded = _unit_raw_and_decoded(unit, component)
            if not raw:
                continue
            form = _match_unit_form(donor, raw, decoded, component)
            if form:
                found.append((component, unit, form))
    return found


def _slot_occurs_in_url(url: str, donor: str) -> bool:
    return bool(donor and _slot_units(url, donor))


def _uncovered_slot_in_url(url: str, donor: str, locs) -> bool:
    try:
        _parts, units = _parsed_url_units(url)
    except ValueError:
        return True
    found = _slot_units(url, donor)
    if not found:
        return False
    valid = _valid_url_locs(locs)
    covered = set()
    for loc in valid:
        unit = _unit_for_loc(units, loc)
        if unit is not None:
            covered.add((loc["component"], _unit_key(unit, loc["component"])))
    return any((component, _unit_key(unit, component)) not in covered for component, unit, _form in found)


def _decode_layers(value: str, rounds: int = 4) -> list[str]:
    """A value and its repeated percent-decodings, bounded against nested-encoding tricks."""
    out = [str(value)]
    cur = str(value)
    for _ in range(rounds):
        nxt = urllib.parse.unquote(cur)
        if nxt == cur:
            break
        out.append(nxt)
        cur = nxt
    return out


def _path_replacement_error(value: str, rendered: str) -> str | None:
    forms = list(dict.fromkeys(_decode_layers(str(value)) + _decode_layers(str(rendered))))
    if any(x in {".", ".."} for x in forms):
        return "path slot value is a routing dot segment"
    if any(ch in x for x in forms for ch in ("/", "\\", "?", "#")):
        return "path slot value contains a routing-sensitive character"
    if any("%2f" in x.casefold() or "%5c" in x.casefold() for x in forms):
        return "path slot value contains an encoded path separator"
    if any(unicodedata.category(ch) in {"Cc", "Cf"} for x in forms for ch in x):
        return "path slot value contains a control character"
    return None


def _validate_rendered_url(template_parts, rendered_url: str) -> str | None:
    try:
        parts = urllib.parse.urlsplit(rendered_url)
        if parts.scheme.lower() != template_parts.scheme.lower():
            return "rendered URL scheme changed"
        if parts.username is not None or parts.password is not None:
            return "rendered URL contains userinfo"
        if canonical_host_key(rendered_url) != canonical_host_key(urllib.parse.urlunsplit(template_parts)):
            return "rendered URL host changed"
        if any(unicodedata.category(ch) in {"Cc", "Cf"} for ch in (parts.path or "") + (parts.query or "")):
            return "rendered URL contains a literal control character"
        if any(urllib.parse.unquote(seg) in {".", ".."} for seg in (parts.path or "").split("/") if seg):
            return "rendered URL path contains a routing dot segment"
    except (ValueError, TypeError) as e:
        return f"rendered URL is invalid: {e}"
    return None


def render_url_with_params(template: str, donor_params: dict, target_params: dict, url_slots: dict) -> tuple[str | None, str | None]:
    """Render COMPLETE path segments/query values, never scheme, host, parameter names or substrings."""
    try:
        parts, units = _parsed_url_units(template)
    except ValueError as e:
        return None, f"URL template is invalid: {e}"
    if not isinstance(target_params, dict):
        return None, "target params must be an object"
    replacements = {"path": {}, "query": {}}
    for name, old in (donor_params or {}).items():
        if name not in target_params:
            return None, f"slot {name!r} is missing from target params"
        old = str(old)
        new_value = target_params.get(name)
        if new_value is None or isinstance(new_value, (dict, list, tuple, set, bool)):
            return None, f"slot {name!r} target value is not scalar"
        new = str(new_value)
        if not new.strip():
            return None, f"slot {name!r} target value is empty"
        if new == old:
            continue
        locs = _valid_url_locs((url_slots or {}).get(name))
        if not locs:
            if _slot_occurs_in_url(template, old):
                return None, f"slot {name!r} has no valid recorded complete URL component"
            continue
        if _uncovered_slot_in_url(template, old, locs):
            return None, f"slot {name!r} has an unrecorded complete occurrence in the URL"
        for loc in locs:
            component = loc["component"]
            unit = _unit_for_loc(units, loc)
            if unit is None:
                return None, f"slot {name!r} recorded URL location is not a complete {component} component"
            raw, decoded = _unit_raw_and_decoded(unit, component)
            if _match_unit_form(old, raw, decoded, component) != loc["form"]:
                return None, f"slot {name!r} recorded URL component does not contain its donor value"
            rendered_value = _value_as_form(new, loc["form"], component)
            if not rendered_value:
                return None, f"slot {name!r} target value renders as an empty URL component"
            if component == "path":
                unsafe = _path_replacement_error(new, rendered_value)
                if unsafe:
                    return None, unsafe
            key = _unit_key(unit, component)
            if key in replacements[component]:
                return None, f"recorded URL substitutions overlap in {component}"
            replacements[component][key] = rendered_value

    path_parts = (parts.path or "").split("/")
    for index, value in replacements["path"].items():
        if index >= len(path_parts):
            return None, "recorded path segment index is outside the URL path"
        path_parts[index] = value
    query_pairs = (parts.query or "").split("&") if parts.query else []
    for pair_index, value in replacements["query"].items():
        if pair_index >= len(query_pairs):
            return None, "recorded query pair index is outside the URL query"
        pair = query_pairs[pair_index]
        eq = pair.find("=")
        query_pairs[pair_index] = (pair[:eq + 1] + value) if eq >= 0 else (pair + "=" + value)
    rendered_url = urllib.parse.urlunsplit((parts.scheme, parts.netloc, "/".join(path_parts),
                                            "&".join(query_pairs), parts.fragment))
    invalid = _validate_rendered_url(parts, rendered_url)
    if invalid:
        return None, invalid
    return rendered_url, None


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
    rows = []
    for row in requests:
        method, url, nav, _status = _request_row_parts(row)
        if method is None:
            return None, "run request log is malformed"
        rows.append((method, url, nav))
    navs = [u for method, u, nav in rows if method == "GET" and nav and not _same_url(u, final_url)]
    hits = [u for u in navs
            if any(v in urllib.parse.unquote_plus(urllib.parse.urlsplit(u).query).casefold() for v in vals)]
    if not hits:
        return None, "the query did not go out in a GET URL"
    return hits[-1], "ok"


class OutboundURLBlocked(Exception):
    """A URL was rejected before any bytes were sent to it."""

    def __init__(self, url: str, reason: str):
        self.url = str(url or "")
        self.reason = str(reason or "blocked")
        super().__init__(f"{self.reason}: {self.url}")


def canonical_host_key(value) -> str:
    """Canonical ``host[:port]`` for an http(s) URL or a bare host authority.

    Bare Atlas site keys may carry a login-state suffix (``host#state`` or the reviewer's
    ``host@state`` spelling); the host key deliberately excludes that qualifier. Userinfo in a
    real URL is never canonicalized away: it is invalid as an outbound target.
    """
    text = str(value or "").strip()
    if not text:
        raise ValueError("empty host")
    scheme = None
    if "://" in text:
        try:
            parts = urllib.parse.urlsplit(text)
        except ValueError as e:
            raise ValueError(f"invalid URL authority: {e}") from e
        scheme = parts.scheme.lower()
        if scheme not in ("http", "https"):
            raise ValueError("URL scheme must be http or https")
        if parts.username is not None or parts.password is not None:
            raise ValueError("URL must not contain userinfo")
    else:
        bare = text.split("#", 1)[0].split("@", 1)[0].strip()
        if not bare or any(ch in bare for ch in "/?"):
            raise ValueError("site must be a bare host[:port] authority")
        try:
            parts = urllib.parse.urlsplit("//" + bare)
        except ValueError as e:
            raise ValueError(f"invalid host authority: {e}") from e
    host = parts.hostname
    if not host:
        raise ValueError("URL has no host")
    try:
        port = parts.port
    except ValueError as e:
        raise ValueError(f"invalid port: {e}") from e
    host = host.rstrip(".").lower()
    if not host:
        raise ValueError("URL has no host")
    default = (scheme == "http" and port == 80) or (scheme == "https" and port == 443)
    if port is None or default:
        return host
    return f"[{host}]:{port}" if ":" in host else f"{host}:{port}"


def _split_host_key(key: str) -> tuple[str, str | None]:
    if key.startswith("["):
        end = key.find("]")
        if end > 0:
            host = key[1:end]
            rest = key[end + 1:]
            if rest.startswith(":") and rest[1:].isdigit():
                return host, rest[1:]
            return host, None
    host, sep, port = key.rpartition(":")
    if sep and host and port.isdigit() and ":" not in host:
        return host, port
    return key, None


def _www_alias_base(host: str) -> str | None:
    """Registered-domain-style host with one leading ``www.`` removed, when www is a safe conventional alias."""
    text = str(host or "").split("%", 1)[0].rstrip(".").lower()
    if not text or text == "localhost" or _ip_literal(text) is not None:
        return None
    base = text[4:] if text.startswith("www.") else text
    # Single-label intranet hosts and IP literals have no conventional www alias. Requiring a dotted non-IP base
    # keeps the rule to ordinary public-domain spellings such as sqlite.org/www.sqlite.org without special-casing.
    if "." not in base or base == "localhost" or _ip_literal(base) is not None:
        return None
    return base


def _host_matches_pattern(key: str, pattern: str, *, allow_www_alias: bool = False) -> bool:
    host, port = _split_host_key(key)
    if pattern.startswith("*."):
        suffix = pattern[2:]
        suffix_host, suffix_port = _split_host_key(suffix)
        return port == suffix_port and host.endswith("." + suffix_host)
    if key == pattern:
        return True
    if not allow_www_alias:
        return False
    pattern_host, pattern_port = _split_host_key(pattern)
    host_base = _www_alias_base(host)
    pattern_base = _www_alias_base(pattern_host)
    return bool(host_base and pattern_base) and port == pattern_port and host_base == pattern_base


def _host_policy_is_auto_derived(site, allowed_hosts, fallback_url) -> bool:
    """Whether a one-host compile policy merely restates its site key (so www/bare spelling is incidental).

    Explicit multi-host or wildcard envelopes remain exact. Direct ``fetch``/``validate_outbound_url`` callers
    also remain exact when they pass ``allowed_hosts`` themselves; compile/replay callers must separately mark
    a same-shaped policy as automatically derived before this shape check can enable the conventional alias.
    """
    if allowed_hosts is None:
        return True
    try:
        raw = [allowed_hosts] if isinstance(allowed_hosts, str) else list(allowed_hosts)
        patterns = [_canonical_allow_pattern(x) for x in raw]
        base_key = canonical_host_key(site if site is not None else fallback_url)
    except (TypeError, ValueError):
        return False
    return len(patterns) == 1 and not patterns[0].startswith("*.") and patterns[0] == base_key


def _canonical_allow_pattern(value) -> str:
    text = str(value or "").strip()
    if text.startswith("*."):
        return "*." + canonical_host_key(text[2:])
    return canonical_host_key(text)


def _allowed_host_patterns(site=None, allowed_hosts=None, fallback_url=None) -> list[str]:
    if allowed_hosts is not None:
        if isinstance(allowed_hosts, str):
            raw = [allowed_hosts]
        else:
            try:
                raw = list(allowed_hosts)
            except TypeError as e:
                raise ValueError("allowed_hosts must be an iterable of hosts") from e
        if not raw:
            raise ValueError("allowed_hosts is empty")
        return [_canonical_allow_pattern(x) for x in raw]
    base = site if site is not None else fallback_url
    if base is None or not str(base).strip():
        return []
    return [canonical_host_key(base)]


def _host_is_local_test(host: str) -> bool:
    host = str(host or "").split("%", 1)[0].rstrip(".").lower()
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _public_ip(ip) -> bool:
    return bool(ip.is_global and not ip.is_multicast and not ip.is_unspecified)


def _ip_literal(host: str):
    try:
        return ipaddress.ip_address(str(host or "").split("%", 1)[0])
    except ValueError:
        return None


def validate_outbound_url(url, *, site=None, allowed_hosts=None, allow_www_alias: bool = False) -> str:
    """Validate one outbound URL before a connection attempt and return its canonical host key.

    The policy is fail-closed: only http(s), no userinfo, an exact canonical host match (or an
    explicit ``*.`` wildcard in ``allowed_hosts``), and no non-public IP literal or resolution.
    A loopback configured site is the only local-test exception, and only for a loopback target.
    """
    text = str(url or "")
    try:
        parts = urllib.parse.urlsplit(text)
    except ValueError as e:
        raise OutboundURLBlocked(text, f"invalid URL ({e})") from e
    if parts.scheme.lower() not in ("http", "https"):
        raise OutboundURLBlocked(text, "URL scheme is not http/https")
    if parts.username is not None or parts.password is not None:
        raise OutboundURLBlocked(text, "URL contains userinfo")
    if not parts.hostname:
        raise OutboundURLBlocked(text, "URL has no host")
    try:
        target_key = canonical_host_key(text)
        patterns = _allowed_host_patterns(site=site, allowed_hosts=allowed_hosts, fallback_url=text)
    except ValueError as e:
        raise OutboundURLBlocked(text, f"invalid outbound host policy ({e})") from e
    if not patterns or not any(_host_matches_pattern(target_key, p, allow_www_alias=allow_www_alias)
                               for p in patterns):
        raise OutboundURLBlocked(text, f"host {target_key!r} is outside the allowed site host set")

    try:
        configured_key = canonical_host_key(site if site is not None else text)
        configured_host, _port = _split_host_key(configured_key)
    except ValueError:
        configured_host = ""
    configured_local = _host_is_local_test(configured_host)
    host, _target_port = _split_host_key(target_key)
    ip = _ip_literal(host)
    target_local = host.rstrip(".").lower() == "localhost" or bool(ip and ip.is_loopback)
    if ip is not None:
        if not _public_ip(ip) and not (configured_local and target_local):
            raise OutboundURLBlocked(text, f"host {host!r} is a non-public IP address")
        return target_key

    try:
        port = parts.port or (443 if parts.scheme.lower() == "https" else 80)
    except ValueError as e:
        raise OutboundURLBlocked(text, f"invalid port ({e})") from e
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError) as e:
        if _TRANSPORT is not None:
            return target_key  # an injected offline transport never opens a real socket
        raise OutboundURLBlocked(text, f"host {host!r} could not be resolved safely") from e
    ips = []
    for info in infos:
        try:
            ips.append(ipaddress.ip_address(str(info[4][0]).split("%", 1)[0]))
        except (IndexError, TypeError, ValueError):
            continue
    if not ips:
        if _TRANSPORT is not None:
            return target_key
        raise OutboundURLBlocked(text, f"host {host!r} resolved to no usable addresses")
    if any(not _public_ip(ip) for ip in ips) and not (configured_local and target_local):
        raise OutboundURLBlocked(text, f"host {host!r} resolves to a non-public IP address")
    return target_key


def structured_request_audit(rows) -> list[dict]:
    """Dict form of the compact request rows, with sequence/redirect-hop order made explicit."""
    out = []
    for i, row in enumerate(rows or []):
        if isinstance(row, dict):
            method = row.get("method")
            url = row.get("url")
            nav = row.get("navigation", row.get("nav", row.get("main_frame_navigation", False)))
            sends_slot = row.get("sends_slot", row.get("sends_slot_value", False))
            extra = {k: row[k] for k in ("status", "kind") if k in row}
        else:
            try:
                method, url, nav, *sent = row
            except (TypeError, ValueError):
                continue
            sends_slot = bool(sent[0]) if sent else False
            extra = {}
        out.append({"sequence": i, "method": str(method or "").upper(), "url": str(url or ""),
                    "navigation": bool(nav), "sends_slot": bool(sends_slot), **extra})
    return out


class _Sends(list):
    """URLs a replay's fetches actually put on the wire (each redirect hop is its own request)."""
    observed = False  # set by the real fetch; a stand-in fetch (tests) that logs nothing counts as one GET

    def __init__(self):
        super().__init__()
        self.observed = False
        self.responses = []


_SEND_LOG: contextvars.ContextVar[_Sends | None] = contextvars.ContextVar("atlas_compiled_sends", default=None)
_FETCH_POLICY: contextvars.ContextVar[dict | None] = contextvars.ContextVar("atlas_compiled_fetch_policy", default=None)
_TRANSPORT: httpx.BaseTransport | None = None  # offline tests inject an httpx.MockTransport


def _html_encoding(label) -> str | None:
    """A browser-style text encoding label, rejecting Python codecs that are not HTML character encodings."""
    text = str(label or "").strip().strip("\"'").lower()
    if not text:
        return None
    try:
        name = codecs.lookup(text).name
    except (LookupError, ValueError):
        return None
    if name in {"utf-8", "utf-16", "utf-16-le", "utf-16-be", "shift_jis", "euc_jp", "gbk", "gb2312",
                "big5", "koi8-r", "mac-roman"}:
        return name
    if re.fullmatch(r"cp125[0-8]", name) or re.fullmatch(r"iso8859-(?:[1-9]|1[0-6])", name):
        return name
    return None


def _detect_html_encoding(content: bytes) -> str | None:
    """BOM or first-4KB <meta> encoding detection, mirroring the browser evidence a raw httpx read misses."""
    if content.startswith(codecs.BOM_UTF8):
        return "utf-8"
    if content.startswith(codecs.BOM_UTF16_LE) or content.startswith(codecs.BOM_UTF16_BE):
        return "utf-16"
    head = content[:4096].decode("ascii", errors="ignore")

    def attrs(tag: str) -> dict:
        out = {}
        for m in re.finditer(r"([A-Za-z_:][\w:.-]*)\s*=\s*(\"[^\"]*\"|'[^']*'|[^\s>]+)", tag):
            value = m.group(2)
            if len(value) >= 2 and value[:1] == value[-1:] and value[:1] in "\"'":
                value = value[1:-1]
            out.setdefault(m.group(1).casefold(), value)
        return out

    for tag in re.findall(r"<meta\b[^>]*>", head, flags=re.I):
        at = attrs(tag)
        label = at.get("charset", "")
        if not label and at.get("http-equiv", "").casefold() == "content-type":
            m = re.search(r"\bcharset\s*=\s*([^\s;]+)", at.get("content", ""), flags=re.I)
            label = m.group(1) if m else ""
        enc = _html_encoding(label)
        if enc:
            return enc
    return None


def _html_response_text(response: httpx.Response) -> str:
    """Decode HTML as closely as a browser does: header charset, BOM/meta detection, then UTF-8."""
    content = response.content
    enc = _html_encoding(getattr(response, "charset_encoding", None)) or _detect_html_encoding(content) or "utf-8"
    try:
        return content.decode(enc, errors="replace")
    except (LookupError, UnicodeError):
        return content.decode("utf-8", errors="replace")


def fetch(url: str, timeout: float = 15.0, *, site=None, allowed_hosts=None) -> tuple[str, str, int]:
    """GET ``url`` with redirects handled manually, bounded, and authorized before every hop."""
    policy = _FETCH_POLICY.get() or {}
    if site is None:
        site = policy.get("site")
    if allowed_hosts is None:
        allowed_hosts = policy.get("allowed_hosts")
    if site is None:
        site = str(url or "")  # pin the first configured/entry host; a redirect may never widen it
    if "allow_www_alias" in policy:
        allow_www_alias = bool(policy.get("allow_www_alias"))
    else:
        # With no explicit caller envelope the host policy is auto-derived from the page itself, so a bare/www
        # spelling redirect is incidental. An explicit direct-fetch envelope stays exact unless compilation
        # proved that its sole host was merely the verified site key.
        allow_www_alias = allowed_hosts is None
    sends = _SEND_LOG.get()
    if sends is not None:
        sends.observed = True

    def on_request(request: httpx.Request) -> None:  # runs for every request sent, redirect hops included
        if sends is not None:
            sends.append(str(request.url))

    current = str(url or "")
    hops = 0
    with httpx.Client(headers={"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9"}, timeout=timeout,
                      follow_redirects=False, transport=_TRANSPORT, event_hooks={"request": [on_request]}) as cl:
        while True:
            validate_outbound_url(current, site=site, allowed_hosts=allowed_hosts,
                                  allow_www_alias=allow_www_alias)
            r = cl.get(current)
            if sends is not None:
                sends.responses.append({"url": current, "status": r.status_code})
            location = r.headers.get("location") if r.status_code in REDIRECT_STATUSES else None
            if location:
                if hops >= MAX_REDIRECT_HOPS:
                    raise OutboundURLBlocked(current, f"too many redirect hops (>{MAX_REDIRECT_HOPS})")
                nxt = urllib.parse.urljoin(str(r.url) or current, location)
                validate_outbound_url(nxt, site=site, allowed_hosts=allowed_hosts,
                                      allow_www_alias=allow_www_alias)  # before the next connection
                hops += 1
                current = nxt
                continue
            ctype = r.headers.get("content-type", "")
            media_type = ctype.split(";", 1)[0].strip().lower()
            body = ""
            if "html" in ctype.lower():
                body = _html_response_text(r)
            elif media_type == "text/plain":
                disposition = r.headers.get("content-disposition", "").split(";", 1)[0].strip().lower()
                if disposition != "attachment":
                    body = ("<!doctype html><html><body><pre>" + html_escape(_html_response_text(r))
                            + "</pre></body></html>")
            return body, str(r.url) or current, r.status_code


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


def _extract_single(root: Node, spec: dict) -> tuple[str | None, int]:
    """(value, hits) for one scalar extraction spec: title, whole element text, or a context-regex piece."""
    if spec.get("source") == "title":
        title = page_title(root)
        return (title or None), 1 if title else 0
    got = [n for n in select(root, spec["selector"]) if rendered(n)]
    if not spec.get("context"):
        return (norm(text_of(got[0])) if len(got) == 1 else None), len(got)
    rx = re.compile(spec["context"])
    hits = [m.group(1) for g in got for m in rx.finditer(norm(text_of(g)))]
    return (hits[0] if len(hits) == 1 else None), len(hits)


def _structured_specs(entry: dict) -> dict:
    fields = entry.get("fields")
    if not isinstance(fields, dict) or not fields:
        return {}
    if any(not isinstance(name, str) or not isinstance(spec, dict) for name, spec in fields.items()):
        return {"": {}}  # malformed entries fail closed rather than falling back to a scalar shape
    return fields


def extract(root: Node, entry: dict) -> tuple[object | None, int]:
    """(answer, hits): one scalar extraction, or every field of a structured object extraction.

    A structured extraction is all-or-nothing: if any field misses, the answer is a miss, never a partial object.
    ``hits`` is the sum of per-field candidate hits and is diagnostic only.
    """
    fields = _structured_specs(entry)
    if fields:
        out, total = {}, 0
        for name, spec in fields.items():
            if not name or not isinstance(spec, dict):
                return None, 0
            try:
                value, hits = _extract_single(root, spec)
            except (KeyError, TypeError, re.error):
                return None, total
            total += hits
            if value is None:
                return None, total
            out[name] = value
        return out, total
    try:
        return _extract_single(root, entry)
    except (KeyError, TypeError, re.error):
        return None, 0


def _closest(n, tags) -> Node | None:
    while isinstance(n, Node) and n.tag != "#root":
        if n.tag in tags:
            return n
        n = n.parent
    return None


def _kid_nodes(n: Node) -> list[Node]:
    return [k for k in n.kids if isinstance(k, Node)]


def _row_text(n: Node, allow_prose: bool = True) -> str:
    """Record text around ``n`` (same rule as rt.ANSWER_CONTEXT_JS): row/list item/dt-dd group, or scalar prose."""
    r = _closest(n, {"tr", "li", "dt", "dd"})
    if r is None and allow_prose:
        r = _closest(n, {"p", "pre", "blockquote"})
    if r is None or _closest(r, {"footer", "nav", "aside"}) is not None:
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


def answer_contexts(root: Node, node: Node, allow_prose: bool = True) -> list[dict]:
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
    return [{"row": _row_text(node, allow_prose=allow_prose), "column": _column_header(node), "sections": chain}]


def answer_node(root: Node, entry: dict) -> Node | None:
    """The single rendered element one scalar extraction spec read the answer from, else None."""
    if entry.get("source") == "title" or _structured_specs(entry):
        return None
    try:
        got = [n for n in select(root, entry["selector"]) if rendered(n)]
        if not entry.get("context"):
            return got[0] if len(got) == 1 else None
        rx = re.compile(entry["context"])
    except (KeyError, TypeError, re.error):
        return None
    holders = [g for g in got for _m in rx.finditer(norm(text_of(g)))]
    return holders[0] if len(holders) == 1 else None


def answer_field_nodes(root: Node, entry: dict) -> dict[str, Node]:
    """The extraction node of every structured-answer field that has one (title extractions have none)."""
    out = {}
    for name, spec in _structured_specs(entry).items():
        node = answer_node(root, spec)
        if node is not None:
            out[name] = node
    return out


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


def _request_row_parts(row):
    if isinstance(row, dict):
        status = row.get("status")
        return (str(row.get("method") or "").upper(), str(row.get("url") or ""),
                bool(row.get("navigation", row.get("nav", row.get("main_frame_navigation", False)))), status)
    try:
        method, url, nav, *rest = row
    except (TypeError, ValueError):
        return None, "", False, None
    status = rest[1] if len(rest) > 1 and isinstance(rest[1], int) else None
    return str(method).upper(), str(url), bool(nav), status


def _successful_get_navigation(requests, site=None, final_url=None, allowed_hosts=None) -> bool:
    """Whether the run log contains an observed main-frame GET navigation to the configured site."""
    if not isinstance(requests, (list, tuple)) or not requests:
        return False
    try:
        wanted = canonical_host_key(site if site is not None else final_url)
    except ValueError:
        return False
    for row in requests:
        if isinstance(row, dict) and row.get("disposition", "sent") != "sent":
            continue
        method, url, nav, status = _request_row_parts(row)
        if method != "GET" or not nav or not url:
            continue
        try:
            key = canonical_host_key(url)
            same_host = (_host_matches_pattern(key, wanted, allow_www_alias=True)
                         and (allowed_hosts is None or any(_host_matches_pattern(key, p)
                              for p in _allowed_host_patterns(allowed_hosts=allowed_hosts))))
        except ValueError:
            same_host = False
        ok_status = status is None or (isinstance(status, int) and 200 <= status < 400)
        if same_host and ok_status:
            return True
    return False


def _auth_code_refusal(code: str) -> str | None:
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return None
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = _call_name(node.func)
        if name in {"add_cookies", "set_cookie", "storage_state"}:
            return "script installs cookie/storage auth"
        if name == "set_extra_http_headers":
            return "script installs request headers (potential auth)"
        for kw in node.keywords:
            if kw.arg == "storage_state" and not (isinstance(kw.value, ast.Constant) and kw.value.value in (None, "")):
                return "script installs cookie/storage auth"
    return None


def _site_auth_refusal(site) -> str | None:
    if site is None or not str(site).strip():
        return None
    text = str(site).strip()
    if "://" in text:
        try:
            parts = urllib.parse.urlsplit(text)
        except ValueError:
            return "site URL is invalid"
        if parts.username is not None or parts.password is not None:
            return "site URL carries userinfo"
        text = parts.netloc
    for sep in ("#", "@"):
        if sep in text:
            host, state = text.split(sep, 1)
            if not host.strip():
                return "site has no host"
            return f"site is auth-qualified ({state.strip() or 'non-anonymous'})"
    return None


def _compile_eligibility_refusal(code: str, site, auth_state, effect_class, write_observed: bool,
                                 requests_truncated: bool, requests) -> str | None:
    if os.environ.get("ATLAS_STORAGE_STATE"):
        return "signed-in run"
    why = _site_auth_refusal(site)
    if why:
        return why
    if auth_state is not None and str(auth_state).strip().casefold() not in {"", "anon"}:
        return f"auth_state {auth_state!r} is not anonymous"
    why = _auth_code_refusal(code)
    if why:
        return why
    if effect_class is not None and str(effect_class).strip().casefold() != "read_only":
        return f"effect_class {effect_class!r} is not read_only"
    if write_observed:
        return "browser run observed a write"
    if requests_truncated:
        return "browser run request log is truncated"
    if requests is not None:
        if not isinstance(requests, (list, tuple)):
            return "run request log is malformed"
        why = write_refusal(requests, "")
        if why:
            return why
    return None


def _status_ok(status) -> bool:
    try:
        return 200 <= int(status) < 300
    except (TypeError, ValueError):
        return False


def _http_status_reason(status, url: str, what: str = "GET") -> str:
    try:
        code = int(status)
    except (TypeError, ValueError):
        code = 0
    if 300 <= code < 400:
        return f"{what} ended at redirect status {code} without an authorized 2xx destination"
    return f"{what} returned HTTP {code}"


def external_block_for_status(status, url: str) -> dict | None:
    try:
        code = int(status)
    except (TypeError, ValueError):
        return None
    reasons = {401: "authentication required", 403: "forbidden", 429: "rate limited", 451: "unavailable for legal reasons"}
    if code in reasons:
        return {"source": "compiled_http", "kind": "http_status", "status": code, "url": str(url or ""),
                "reason": f"HTTP {code}: {reasons[code]}"}
    if 500 <= code <= 599:
        return {"source": "compiled_http", "kind": "server_error", "status": code, "url": str(url or ""),
                "reason": f"HTTP {code}: server error"}
    return None


def _fetch_error(e: BaseException) -> str:
    text = str(e)
    return f"{type(e).__name__}: {text}" if text else type(e).__name__


def _compileable_answer(answer) -> tuple[object | None, str | None]:
    """Normalize a compileable scalar/object answer, or explain why this answer kind cannot be HTTP-compiled."""
    def scalar(value, what="answer"):
        if value is None or isinstance(value, (bool, dict, list, tuple, set)):
            return None, f"{what} is not a compileable scalar text value"
        if isinstance(value, float) and not math.isfinite(value):
            return None, f"{what} is not a finite number"
        text = norm(str(value))
        return (text, None) if text else (None, f"empty {what}")

    if isinstance(answer, (list, tuple, set)):
        return None, "record/list answers cannot be compiled to static HTTP replay"
    if isinstance(answer, dict):
        if not answer or len(answer) > 12:
            return None, f"structured answer needs 1-12 fields, got {len(answer)}"
        out = {}
        for key, value in answer.items():
            if not isinstance(key, str) or not key.strip():
                return None, "a structured answer field has no name"
            text, why = scalar(value, f"field {key!r}")
            if why:
                return None, why
            out[key] = text
        return out, None
    return scalar(answer)


def _extracted_equal(got, want) -> bool:
    """Exact static reproduction of the normalized verified answer (case-sensitive, whitespace-normalized)."""
    if isinstance(want, dict):
        return (isinstance(got, dict) and set(got) == set(want)
                and all(_extracted_equal(got.get(k), v) for k, v in want.items()))
    return not isinstance(got, (dict, list)) and norm(str(got if got is not None else "")) == str(want)


def _extractor_agrees(root: Node, entry: dict, want) -> bool:
    """Static extraction must independently reproduce the verified browser answer exactly."""
    try:
        got, hits = extract(root, entry)
    except Exception:  # noqa: BLE001 - a malformed candidate is simply not compileable
        return False
    return bool(hits and got is not None and _extracted_equal(got, want))


def _scalar_extraction_spec(root: Node, want: str, params: dict | None, wide: bool,
                            allow_body: bool = True) -> dict | None:
    """One independently verified static extraction spec for a scalar value."""
    if allow_body:
        hits = [n for n in walk(root) if rendered(n) and norm(text_of(n)) == want]
        for n in sorted(hits, key=lambda n: -len(list(walk(n)))):  # outermost element with exactly this text
            sel = selector_for(n)
            got = select(root, sel)
            if len(got) == 1 and norm(text_of(got[0])) == want:
                spec = {"selector": sel}
                if _extractor_agrees(root, spec, want):
                    return spec
        cx = context_rule(root, want, params) if wide else None
        if cx:
            meta = getattr(cx, "meta", {}) or {}
            spec = {"selector": cx[0], "context": cx[1],
                    **({"context_template": meta, "context_params": meta.get("keyed_params") or []} if meta else {})}
            if _extractor_agrees(root, spec, want):
                return spec
    if page_title(root) == want:
        spec = {"source": "title"}
        if _extractor_agrees(root, spec, want):
            return spec
    return None


def build(code: str, final_url: str, answer: str, requests=None, params: dict | None = None,
          wide: bool | None = None, url_slots: dict | None = None, *, site=None, allowed_hosts=None,
          auth_state=None, effect_class=None, write_observed: bool = False, requests_truncated: bool = False,
          require_navigation: bool = False, audit: list | None = None,
          allowed_hosts_auto_derived: bool = False) -> tuple[dict | None, str]:
    """Compile one verified run. Returns (entry, reason).

    ``build`` remains the low-level compatible compiler: absent optional evidence is not invented.  The
    strict entry point is ``compile_one``/``maybe_compile``, which requires an observed successful GET
    navigation. Whenever auth/effect/write/request evidence is supplied here it is enforced for every arm.
    """
    wide = WIDE_ON() if wide is None else wide
    why = _compile_eligibility_refusal(code, site if site is not None else final_url, auth_state, effect_class,
                                       write_observed, requests_truncated, requests)
    if why:
        return None, why
    navigation_proven = _successful_get_navigation(requests, site=site, final_url=final_url,
                                                   allowed_hosts=None if allowed_hosts_auto_derived else allowed_hosts)
    if (require_navigation or requests is not None) and not navigation_proven:
        if allowed_hosts is not None and _successful_get_navigation(requests, site=site, final_url=final_url):
            return None, "observed navigation is outside the allowed site host set"
        return None, "no observed successful GET navigation to the site in the run request log"
    try:
        allowed_patterns = ([_canonical_allow_pattern(x) for x in
                             ([allowed_hosts] if isinstance(allowed_hosts, str) else list(allowed_hosts))]
                            if allowed_hosts is not None else None)
    except (TypeError, ValueError) as e:
        return None, f"invalid allowed_hosts policy: {e}"
    try:
        site_key = canonical_host_key(site if site is not None else final_url)
    except ValueError:
        site_key = None  # legacy tests use relative stand-ins with a fake fetch; real fetch still fails closed

    want, answer_why = _compileable_answer(answer)
    if answer_why:
        return None, answer_why

    if not isinstance(allowed_hosts_auto_derived, bool):
        return None, "allowed_hosts_auto_derived must be a bool"
    compile_requests = audit if isinstance(audit, list) else []
    policy_site = site if site is not None else final_url
    auto_derived = (allowed_hosts_auto_derived
                    and _host_policy_is_auto_derived(site, allowed_hosts, final_url))
    token = _FETCH_POLICY.set({"site": policy_site,
                               "allowed_hosts": allowed_hosts,
                               "allow_www_alias": auto_derived})
    try:
        hops = []
        if is_action_script(code):
            if not wide:
                return None, "script performs an action (fill/press/submit)"
            hop, why = search_hop(code, requests, params, final_url)
            if not hop:
                return None, why
            if not _same_url(hop, final_url):
                try:
                    html, url, status = _logged_fetch(hop, compile_requests)
                except Exception as e:  # noqa: BLE001
                    return None, f"search fetch failed: {_fetch_error(e)}"
                if not _status_ok(status):
                    return None, _http_status_reason(status, url, "GET search results")
                if not html or not links_to(parse(html), url, final_url):
                    return None, f"GET search results ({status}) do not link the final page"
                hops = [hop]
        try:
            html, url, status = "", final_url, 0
            probe_audit = None
            # Inside compile build (never replay), reuse a fresh preflight probe body when fetch is unmocked,
            # saving a redundant network round-trip on the cold save critical path.
            if getattr(fetch, "__module__", "") == __name__ and not hops:
                from . import siteprobe  # noqa: PLC0415
                probe = siteprobe.cached_compile_probe(
                    final_url, None if auto_derived else allowed_hosts,
                    lambda u: validate_outbound_url(u, site=policy_site, allowed_hosts=allowed_hosts,
                                                    allow_www_alias=auto_derived))
                if probe:
                    html, url, status = probe["body_text"], probe["final_url"], probe["status"]
                    if probe.get("content_type") == "text/plain":
                        html = "<!doctype html><html><body><pre>" + html_escape(html) + "</pre></body></html>"
                    probe_audit = {"source": "probe_cache", "url": final_url, "final_url": url,
                                   "redirect_chain": list(probe.get("redirect_chain", []))}
            if not html:
                html, url, status = _logged_fetch(final_url, compile_requests)
        except Exception as e:  # noqa: BLE001
            return None, f"fetch failed: {_fetch_error(e)}"
        if not _status_ok(status):
            return None, _http_status_reason(status, url)
        if not html:
            return None, "GET returned a 2xx response without HTML"
        root = parse(html)
        uncertain = visibility_uncertain(root, browser_visibility_verified=bool(navigation_proven))
        text = page_text(root)
        title = page_title(root)
        values = list(want.values()) if isinstance(want, dict) else [want]
        if any(v.casefold() not in text.casefold() and title.casefold() != v.casefold() for v in values):
            return None, "answer not in the GET page text (needs JS or the browser)"
        base = {"url": final_url, "final_url": url, "answer": answer, **({"hops": hops} if hops else {}),
                "compile_requests": list(compile_requests),
                "compile_request_audit": structured_request_audit(compile_requests)}
        if probe_audit:
            base["compile_probe_audit"] = probe_audit
        if navigation_proven:
            base["browser_visibility_verified"] = True
        if site_key:
            base["site"] = site_key
        if allowed_patterns is not None:
            base["allowed_hosts"] = allowed_patterns
            if auto_derived:
                base["allowed_hosts_auto_derived"] = True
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
        if isinstance(want, dict):
            specs = {}
            for field, value in want.items():
                spec = _scalar_extraction_spec(root, value, params, wide, allow_body=not uncertain)
                if spec is None:
                    if uncertain:
                        return None, "page visibility depends on CSS; use the browser path"
                    return None, f"field {field!r} has no exact static extraction"
                specs[field] = spec
            entry = {**base, "fields": specs}
            if _extractor_agrees(root, entry, want):
                return entry, "ok"
            return None, "structured static extraction did not reproduce every answer field exactly"

        spec = _scalar_extraction_spec(root, want, params, wide, allow_body=not uncertain)
        if spec is not None:
            entry = {**base, **spec}
            if _extractor_agrees(root, entry, want):
                return entry, "ok"
        if uncertain:
            return None, "page visibility depends on CSS; use the browser path"
        return None, "no element whose whole text is the answer, with a unique selector"
    finally:
        _FETCH_POLICY.reset(token)


def compile_one(code: str, final_url: str, answer: str, requests=None, params: dict | None = None,
                wide: bool | None = None, url_slots: dict | None = None, *, allowed_hosts=None, auth_state=None,
                effect_class=None, write_observed: bool = False, requests_truncated: bool = False,
                site=None, audit: list | None = None,
                allowed_hosts_auto_derived: bool = False) -> tuple[dict | None, str]:
    """Strict compilation entry point for all compiler arms.

    Unlike legacy ``build`` with absent evidence, this never treats an empty or missing run log as a
    successful GET search/navigation proof. Auth, effect, write and truncation evidence is fail-closed.
    """
    return build(code, final_url, answer, requests=requests, params=params, wide=wide, url_slots=url_slots,
                 site=site, allowed_hosts=allowed_hosts, auth_state=auth_state, effect_class=effect_class,
                 write_observed=write_observed, requests_truncated=requests_truncated,
                 require_navigation=True, audit=audit, allowed_hosts_auto_derived=allowed_hosts_auto_derived)


def maybe_compile(code: str, final_url: str, answer: str, requests=None, params: dict | None = None,
                  wide: bool | None = None, url_slots: dict | None = None, *, allowed_hosts=None, auth_state=None,
                  effect_class=None, write_observed: bool = False, requests_truncated: bool = False,
                  site=None, audit: list | None = None,
                  allowed_hosts_auto_derived: bool = False) -> tuple[dict | None, str]:
    """Alias for ``compile_one`` kept for compiler-arm callers that use the older name."""
    return compile_one(code, final_url, answer, requests=requests, params=params, wide=wide, url_slots=url_slots,
                       allowed_hosts=allowed_hosts, auth_state=auth_state, effect_class=effect_class,
                       write_observed=write_observed, requests_truncated=requests_truncated,
                       site=site, audit=audit, allowed_hosts_auto_derived=allowed_hosts_auto_derived)


def _context_template_has_slot(template: dict, slot: str) -> bool:
    if not isinstance(template, dict):
        return False
    return any(isinstance(part, dict) and part.get("slot") == slot
               for side in ("left_parts", "right_parts") for part in template.get(side) or [])


def _all_extraction_specs(entry: dict) -> list[dict]:
    fields = _structured_specs(entry)
    return list(fields.values()) if fields else [entry]


def _spec_context_keyed(spec: dict, slot: str) -> bool:
    return (slot in set(spec.get("context_params") or [])
            and _context_template_has_slot(spec.get("context_template"), slot))


def _render_context_templates(entry: dict, params: dict) -> None:
    if entry.get("context_template"):
        entry["context"] = render_context_template(entry["context_template"], params)
    for spec in _structured_specs(entry).values():
        if spec.get("context_template"):
            spec["context"] = render_context_template(spec["context_template"], params)


def prepare_replay_entry(entry: dict, params: dict | None = None) -> tuple[dict | None, str | None]:
    """Render a compiled donor binding for target params only when target identity is strong.

    A parameterized call must provide every donor slot with a non-empty scalar value.  For every changed
    slot there must be explicit proof that the slot drives a complete URL path segment/query value or the
    extraction context; otherwise replay fails closed so a donor answer cannot be returned for a new target.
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
        missing = sorted(name for name in donor if name not in params)
        if missing:
            return None, "parameterized replay params are missing slot(s): " + ",".join(missing)
        target = {}
        for name in donor:
            value = params.get(name)
            if value is None or isinstance(value, (dict, list, tuple, set, bool)):
                return None, f"parameterized replay param {name!r} is not scalar"
            value = str(value)
            if not value.strip():
                return None, f"parameterized replay param {name!r} is empty"
            target[name] = value
    else:
        return None, "parameterized replay params must be an object"
    changed = {name for name, value in target.items() if str(value) != str(donor.get(name, ""))}
    if not donor or not changed:
        _render_context_templates(out, target)
        return out, None

    final_slots = out.get("url_slots") if isinstance(out.get("url_slots"), dict) else {}
    hop_slots = out.get("hop_url_slots") if isinstance(out.get("hop_url_slots"), list) else []

    def has_position(slot):
        if _valid_url_locs(final_slots.get(slot)):
            return True
        return any(_valid_url_locs((slots or {}).get(slot)) for slots in hop_slots if isinstance(slots, dict))

    def context_keyed(slot):
        return any(_spec_context_keyed(spec, slot) for spec in _all_extraction_specs(out))

    for slot in sorted(changed):
        if not has_position(slot) and not context_keyed(slot):
            return None, (f"parameterized replay target identity is not strong: changed slot {slot!r} is neither "
                          "URL-bound nor extraction-context keyed")

    nav = {str(x) for x in (out.get("navigation_params") or []) if str(x) in donor}
    urls = [str(out.get("url") or "")] + [str(u) for u in out.get("hops") or []]
    for name, value in donor.items():
        if any(_slot_occurs_in_url(u, str(value)) for u in urls) or has_position(name):
            nav.add(name)

    context_only = changed - nav
    fields = _structured_specs(out)
    if context_only and fields:
        # On a navigation-invariant page the compiler cannot prove that independently keyed rows form one
        # joint target identity. Fail closed unless every field is keyed by every context-bound changed slot.
        for slot in sorted(context_only):
            for field, spec in fields.items():
                if not _spec_context_keyed(spec, slot):
                    return None, (f"parameterized replay target identity is not strong: structured field {field!r} "
                                  f"is not extraction-context keyed by changed slot {slot!r}")

    changed_nav = nav & changed
    if changed_nav:
        if not all(has_position(slot) for slot in changed_nav):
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
    _render_context_templates(out, target)
    out["params"] = target
    return out, None


def replay(entry: dict, params: dict | None = None, *, allowed_hosts=None, site: str | None = None,
           allowed_hosts_auto_derived: bool | None = None) -> dict:
    """Same result shape as a browser run (answer, final_url, final_text, error, run_s)."""
    t0 = time.perf_counter()
    visited = []
    sent = []  # what this replay really sent, for the attempt audit (never the configured hops)

    def done(**kw):
        return {"visited_urls": visited, "requests": sent, "request_audit": structured_request_audit(sent), **kw}

    if (entry.get("context") or entry.get("hops")) and not WIDE_ON():
        return done(answer=None, error="compiled by a wide rule while ATLAS_HTTP_WIDE=0", run_s=0.0)
    entry, prep_error = prepare_replay_entry(entry, params)
    if prep_error:
        return done(answer=None, error=prep_error + "; browser fallback", run_s=0.0)

    def status_result(prefix: str, status, url: str):
        block = external_block_for_status(status, url)
        error = _http_status_reason(status, url, prefix) + "; browser fallback"
        return done(answer=None, final_url=url, final_text="", error=error,
                    **({"external_block": block} if block else {}),
                    run_s=round(time.perf_counter() - t0, 3), http=True)

    if allowed_hosts_auto_derived is not None and not isinstance(allowed_hosts_auto_derived, bool):
        return done(answer=None, error="allowed_hosts_auto_derived must be a bool or None", run_s=0.0)
    caller_hosts = allowed_hosts is not None
    policy_hosts = allowed_hosts if caller_hosts else entry.get("allowed_hosts")
    policy_site = site or entry.get("site") or entry.get("url")
    if caller_hosts:
        auto_derived = bool(allowed_hosts_auto_derived)
    elif policy_hosts is not None:
        # Compile metadata must explicitly mark a same-shaped envelope as automatically derived;
        # absent/legacy metadata is exact (fail closed).  The shape check below also prevents a
        # multi-host or wildcard entry from gaining an alias merely by carrying the flag.
        auto_derived = entry.get("allowed_hosts_auto_derived") is True
    else:
        auto_derived = True  # no explicit envelope: the policy is derived from the verified site itself
    auto_derived = auto_derived and _host_policy_is_auto_derived(policy_site, policy_hosts, entry.get("url"))
    token = _FETCH_POLICY.set({"site": policy_site,
                               "allowed_hosts": policy_hosts,
                               "allow_www_alias": auto_derived})
    try:
        try:
            for hop in entry.get("hops") or []:  # the search results must still link the final page
                html, url, status = _logged_fetch(hop, sent)
                _append_visited(visited, url)
                if not _status_ok(status):
                    return status_result("search hop GET", status, url)
                if not html or not links_to(parse(html), url, entry["url"]):
                    return done(answer=None, error=f"search hop no longer links the final page (status {status})",
                                run_s=round(time.perf_counter() - t0, 3), http=True)
            html, url, status = _logged_fetch(entry["url"], sent)
            _finish_visited(visited, url)
        except Exception as e:  # noqa: BLE001
            return done(answer=None, error=f"fetch: {_fetch_error(e)}", run_s=round(time.perf_counter() - t0, 3))
        if not _status_ok(status):
            return status_result("final GET", status, url)
        root = parse(html) if html else None
        css_independent = bool(root) and all(spec.get("source") == "title" for spec in _all_extraction_specs(entry))
        if (root and visibility_uncertain(root, browser_visibility_verified=bool(entry.get("browser_visibility_verified")))
                and not css_independent):
            return done(answer=None, final_url=url, final_text=page_text(root),
                        error="page visibility depends on CSS; use the browser path",
                        run_s=round(time.perf_counter() - t0, 3), http=True)
        ans, hits = extract(root, entry) if root else (None, 0)
        title = page_title(root) if root else ""
        text = page_text(root) if root else ""
        primary = primary_heading(root) if root else ""
        scalar_ans = ans is not None and not isinstance(ans, (dict, list))
        around = answer_around(page_full(root), ans) if root and scalar_ans and len(text) >= 200000 else ""
        contexts = {}
        if root and isinstance(ans, dict):
            nodes = answer_field_nodes(root, entry)
            field_contexts = {name: {"answer": ans.get(name), "contexts": answer_contexts(root, node, allow_prose=False)}
                              for name, node in nodes.items() if name in ans}
            if field_contexts:
                contexts["final_answer_field_contexts"] = field_contexts
                contexts["final_answer_contexts"] = {
                    "answer": copy.deepcopy(ans),
                    "fields": [{"field": name, "value": copy.deepcopy(ans.get(name)),
                                "contexts": item["contexts"]}
                               for name, item in field_contexts.items()],
                }
        elif root and scalar_ans:
            holder = answer_node(root, entry)
            if holder is not None:
                contexts["final_answer_contexts"] = {"answer": ans, "contexts": answer_contexts(root, holder)}
        if entry.get("fields"):
            miss = f"structured selectors matched {hits} pieces (status {status})"
        else:
            miss = f"selector matched {hits} {'pieces' if entry.get('context') else 'elements'} (status {status})"
        return done(answer=ans, final_url=url, final_text=text, final_title=title,
                    final_primary_heading=primary,
                    **({"full_text": around} if around else {}),
                    **contexts,
                    error=None if ans else miss,
                    run_s=round(time.perf_counter() - t0, 3), http=True)
    finally:
        _FETCH_POLICY.reset(token)


def same_answer(a, b) -> bool:
    """Canary comparison for scalar and structured answers, independent of dict insertion order/repr spelling."""
    if isinstance(a, dict) or isinstance(b, dict):
        return (isinstance(a, dict) and isinstance(b, dict) and set(a) == set(b)
                and all(same_answer(a[k], b[k]) for k in a))
    if isinstance(a, (list, tuple)) or isinstance(b, (list, tuple)):
        return (isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)) and len(a) == len(b)
                and all(same_answer(x, y) for x, y in zip(a, b)))
    left = norm("" if a is None else str(a)).casefold()
    right = norm("" if b is None else str(b)).casefold()
    return left == right


def dumps(entry: dict) -> str:
    return json.dumps(entry, ensure_ascii=False)
