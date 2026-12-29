"""What a model is shown of a page before it writes code, and the addresses a question names."""
from __future__ import annotations

import json
import re
from urllib.parse import urlsplit

from .pageweb import Page, squash

_COMMON = {"return", "json", "keys", "only", "these", "page", "pages", "with", "that", "this", "from", "open", "object",
           "other", "text", "each", "have", "https", "http", "site", "www", "shown", "count", "number", "string",
           "integer", "exactly", "using", "then", "their", "which", "there", "where", "when", "must", "should", "into"}
_FILE_ENDINGS = {"html", "htm", "csv", "json", "xml", "txt", "pdf", "php", "py", "js", "md", "zip", "png", "jpg",
                 "gz", "bz", "xz", "tgz", "tar"}


def goal_urls(goal: str) -> list[str]:
    """Addresses the goal spells out: full URLs, host/path, and /paths that follow a named host."""
    found: list[str] = []
    host = None
    token = re.compile(r"https?://[^\s\"'<>`]+|(?<![\w@./-])(?:[a-z0-9-]+\.)+[a-z]{2,24}(?::\d+)?(?:/[^\s\"'<>`]*)?"
                       r"|(?<![\w/.<:])/[A-Za-z0-9][^\s\"'<>`]*", re.I)
    for m in token.finditer(goal):
        raw = m.group(0).rstrip(".,;:!?]}»’”")
        while raw.endswith(")") and raw.count(")") > raw.count("("):
            raw = raw[:-1].rstrip(".,;:!?")
        if raw.startswith("/"):
            if host is None or not re.search(r"[A-Za-z]{2}", raw):
                continue
            url = f"https://{host}{raw}"
        else:
            url = raw if re.match(r"https?://", raw, re.I) else "https://" + raw
            parts = urlsplit(url)
            if (parts.hostname or "").rsplit(".", 1)[-1].lower() in _FILE_ENDINGS:
                continue
            host = parts.netloc
        if url not in found:
            found.append(url)
    with_path = {urlsplit(u).netloc for u in found if urlsplit(u).path not in ("", "/")}
    return [u for u in found if urlsplit(u).path not in ("", "/") or urlsplit(u).netloc not in with_path]


_STEPS = re.compile(r"\b(?:search|filter|select|choose|pick|sort|click|press|type|enter|tick|check ?box|drop ?down|menu|tab|"
                    r"button|load more|show more|next page|slider|toggle)", re.I)


def controls(page: Page, most: int = 40) -> str:
    """The fields, menus and buttons of a page with a target each can be reached by."""
    out: list[str] = []
    for el in page.soup.select("input, select, textarea, button, [role=button], [role=tab], [role=combobox]"):
        kind = (el.get("type") or el.get("role") or el.name).lower()
        if kind == "hidden" or el.find_parent(["footer"]):
            continue
        label = el.get("aria-label") or el.get("placeholder") or el.get("title") or ""
        if not label and el.get("id") and (named := page.soup.find("label", attrs={"for": el["id"]})):
            label = named.get_text(" ", strip=True)
        label = squash(label or el.get_text(" ", strip=True) or el.get("value") or "")[:60]
        target = f"#{el['id']}" if el.get("id") else f"{el.name}[name={el['name']!r}]" if el.get("name") else ""
        if not (target or label):
            continue
        extra = ""
        if el.name == "select":
            label = label if el.get("aria-label") else ""
            options = [squash(o.get_text(" ", strip=True))[:40] for o in el.find_all("option")]
            extra = f" options={options[:15]}" + (f" and {len(options) - 15} more" if len(options) > 15 else "")
        line = f"  {kind} {target} {label!r}{extra}"
        if line not in out:
            out.append(line)
        if len(out) >= most:
            break
    return "\n--- controls (kind, selector, label)\n" + "\n".join(out)[:5000] if out else ""


def digest(page: Page, goal: str, room: int) -> str:
    """What a solver sees of a page before writing code: all of a short page, the telling parts of a long one."""
    head = f"### {page.url}\nstatus {page.status}, {page.content_type.split(';')[0] or 'unknown type'}"
    if page.asked.rstrip("/") != page.url.rstrip("/"):
        head += f" (asked for {page.asked})"
    if page.rendered:
        head += ", opened in a browser because the plain page was empty or refused (use render=True)"
    body = page.text
    if page.is_html:
        head += f", title {page.title!r}, {len(body)} chars of text, {len(page.links)} links"
        tables = []
        for i, t in enumerate(page.tables[:30]):
            sample = "".join(f"\n    {json.dumps(r, ensure_ascii=False)[:420]}" for r in [*t.rows[:2], *t.rows[-1:]])
            tables.append(f"  tables[{i}] caption={t.caption[:120]!r} "
                          f"header={json.dumps(t.header, ensure_ascii=False)[:420]} "
                          f"{len(t.rows)} rows, first two and last:{sample}")
        if tables:
            head += "\n" + "\n".join(tables)[: room // 2]
    elif "json" in page.content_type or body[:1] in "[{":
        head += f", {len(body)} chars of JSON"
    else:
        head += f", {len(body)} chars, {body.count(chr(10))} lines"
    if page.is_html and _STEPS.search(goal):
        head += controls(page)
    left = max(1500, room - len(head))
    if len(body) <= left:
        return f"{head}\n--- text\n{body}"
    words = {w.casefold() for w in re.findall(r"[A-Za-z][\w'-]{3,}|\d{3,}", goal)} - _COMMON
    scored = []
    for i, line in enumerate(body.splitlines()):
        low = line.casefold()
        hits = sum(w in low for w in words)
        if hits:
            scored.append((-hits, i, line[:300]))
    keep, used = [], 0
    for _, i, line in sorted(scored)[:200]:
        if used + len(line) > left // 2:
            break
        keep.append((i, line))
        used += len(line) + 8
    lines = "\n".join(f"{i}: {line}" for i, line in sorted(keep))
    return (f"{head}\n--- start of text\n{body[:left // 2]}\n--- [cut: {len(body)} chars in all] lines sharing words "
            f"with the question (line number: text)\n{lines}")
