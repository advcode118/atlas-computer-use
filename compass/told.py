"""What an agent is told: as little as it needs. Every character it reads is paid for again on each later turn.

``view`` is the page with what hardly ever matters left out (and said to be), ``matches`` finds what was left out, ``brief`` is
a result without its trace, and ``as_text`` writes both without the escapes that JSON puts around a page.
"""
from __future__ import annotations

import json
import re
from collections import Counter
from typing import Any

from compass.actions import _low, render_observation

LINK_CHARS = 400  # of links that say nothing of the task
NEAR_CHARS = 800  # of links that do
CONTROL_CHARS = 1800  # of boxes, buttons and lists
RESULT_CONTROLS = 1200  # on a result page saved steps already reached
ALIKE = ("close", "?", "\u00d7", "x", "more", "share", "read more", "")  # told once
_SKIP_LINK = re.compile(r"^\s*skip to (?:main |the )?(?:content|navigation|footer|search|about)\b", re.I)
_NAV_KEEP = re.compile(
    r"^(?:next(?:\s+page)?|prev(?:ious)?(?:\s+page)?|back|continue|more|load more|show more|view all|see all|page\s+\d+|[1-9]\d?|[<>«»←→‹›])$",
    re.I,
)
_STATEFUL_CHROME = re.compile(
    r"\b(?:cart|basket|bag|checkout|account|profile|sign ?out|log ?out|sign ?in|log ?in|menu|notifications?|inbox|messages?)\b",
    re.I,
)
_FILE_HREF = re.compile(r"\.(?:pdf|csv|xlsx?|zip|json|xml|docx?|txt)(?:$|[?#])", re.I)
_NEAR_INFO = re.compile(r"[\d$£€¥@:]")
_ACT_BTN = re.compile(r"\b(?:order|buy|pay|checkout|remove|delete|cancel|unsubscribe|confirm|submit|send|post|apply)\b", re.I)
_KEEP_CHROME_LINE = re.compile(
    r"\b(?:error|fail(?:ed|ure)?|warn(?:ing)?|invalid|declined|denied|expired|overdue|alert|notice|"
    r"free|total|subtotal|shipping|tax|discount|refund|non-?refundable|out of stock|sold out|unavailable|"
    r"confirm|approved|pending|cancelled|canceled|cart|basket|bag|item|signed in|logged in|welcome back)\b",
    re.I,
)
MENU = 5  # this many lines in a row that only name links are a menu
TEXT, MORE = 1000, 700  # the start of the text, and lines further down that speak of the task
FOUND = 1200
OPTIONS = 6  # of a list to choose from
NEW = 700  # characters of what a step changed outside the short page


def _about(e: dict, words: list[str]) -> bool:
    said = _low(f"{e.get('name') or ''} {e.get('value') or ''} {(e.get('near') or '') if e['role'] != 'link' else ''}")
    return any(w in said for w in words)


def _few(e: dict, words: list[str]) -> dict:
    """An element with only some of a long list to choose from: those that speak of the task, or the first."""
    every = e.get("options") or []
    if len(every) <= OPTIONS:
        return e
    some = [x for x in every if any(w in _low(x) for w in words)][:OPTIONS] or every[:OPTIONS]
    return {**e, "options": some, "many": max(len(every), e.get("many") or 0), "value": str(e.get("value") or "")[:60]}


def _cut(
    els: list[dict],
    words: list[str],
    found: bool = False,
    *,
    skip_chrome: set[tuple[str, str, str, str, str]] | None = None,
    origin: str = "",
    result: bool = False,
) -> list[dict]:
    """The elements worth telling, in page order: a dialog's, those that speak of the task, main-page controls before
    header/nav/footer chrome, then the others while there is room. ``found``/``result``: the page already shows the
    answer or looked-for text, so unrelated menus do not matter (task links are kept)."""
    room = {
        "link": 0 if (found or result) else LINK_CHARS,
        "about": NEAR_CHARS,
        "control": RESULT_CONTROLS if (found or result) else CONTROL_CHARS,
    }
    els = [_few(e, words) for e in els]
    beside = Counter(e.get("near") for e in els)
    alike = Counter((e["role"], _low(e.get("name"))) for e in els)

    def _clean(e: dict) -> dict:
        out_e = dict(e)
        role, name_raw = out_e["role"], str(out_e.get("name") or "")
        name_low = _low(name_raw)
        letters = len(re.findall(r"[^\W\d_]", name_raw))
        unique = alike[(role, name_low)] == 1
        about = _about(out_e, words)
        href = str(out_e.get("href") or "")
        href_low = _low(href)
        keep_href = (
            about
            or not unique
            or letters <= 2
            or href_low.startswith(("http", "mailto:", "tel:"))
            or "?" in href
            or bool(_FILE_HREF.search(href))
            or any(w in href_low for w in words)
        )
        if role == "link" and not keep_href:
            out_e["href"] = ""
        else:
            out_e["href"] = "" if re.match(r"#|javascript:", href) else href[:60] + "\u2026" if len(href) > 70 and not about else href
        near = str(out_e.get("near") or "")
        near_low = _low(near)
        near_about = any(w in near_low for w in words)
        drop_near = (
            not near
            or near_low in name_low
            or (beside[out_e.get("near")] > 3 and unique and role in ("link", "button", "tab", "menuitem") and not near_about)
            or (role == "link" and unique and len(name_raw.strip()) >= 3 and not near_about)
            or (
                role in ("button", "tab", "menuitem")
                and unique
                and len(name_raw.strip()) >= 8
                and not near_about
                and not _NEAR_INFO.search(near)
                and not _ACT_BTN.search(name_low)
            )
        )
        out_e["near"] = "" if drop_near else near[:60]
        return out_e

    cleaned = [_clean(e) for e in els]
    seen: set[tuple[str, str]] = set()
    keep = set()
    order = sorted(
        enumerate(cleaned),
        key=lambda x: (
            not x[1].get("in_dialog"),
            not _about(els[x[0]], words),
            bool(x[1].get("chrome")) and x[1]["role"] in ("link", "button", "img") and not _NAV_KEEP.match(_low(x[1].get("name"))),
            x[0],
        ),
    )
    for i, e in order:
        raw_href = str(els[i].get("href") or "")
        raw_near = _low(els[i].get("near"))
        name, about = _low(e.get("name")), _about(els[i], words)
        if not e.get("in_dialog") and not about:
            if e["role"] == "link" and _SKIP_LINK.match(name):
                continue
            if (
                skip_chrome
                and e.get("chrome")
                and e["role"] == "link"
                and not _NAV_KEEP.match(name)
                and not _STATEFUL_CHROME.search(name)
                and (origin, e["role"], name, raw_href, raw_near) in skip_chrome
            ):
                continue
        if (found or result) and not e.get("in_dialog") and (e["role"] == "img" or e["role"] == "button" and (e["role"], name) in seen and not about):
            continue  # one "View" of the twenty
        if (found or result) and e["role"] == "button":
            seen.add((e["role"], name))
        if name in ALIKE and not e.get("in_dialog"):
            if (e["role"], name) in seen:
                continue
            seen.add((e["role"], name))
        if e["role"] == "link" and re.match(r"https?:|/", raw_href):
            if (name, raw_href) in seen:
                continue  # the same way to the same page
            seen.add((name, raw_href))
        nav_link = bool(_NAV_KEEP.match(name)) and not ((found or result) and name.isdigit())
        kind = "control" if e["role"] != "link" or nav_link else "about" if about else "link"
        size = 20 + len(e.get("name") or "") + len(e.get("href") or "") + len(str(e.get("options") or "")) + len(e.get("near") or "")
        if room[kind] >= size:
            room[kind] -= size
            keep.add(i)
    return [cleaned[i] for i in sorted(keep)]


def _listed(els: list[dict], lines: list[str]) -> set[int]:
    """The lines of the page that are only what a closed list offers, which is told with the list."""
    at: set[int] = set()
    for e in els:
        some = [_low(x) for x in (e.get("first_opts") or e.get("options") or [])]
        many = max(len(some), e.get("many") or 0)
        starts = [n for n, x in enumerate(lines) if x == some[0] and lines[n:n + len(some)] == some] if len(some) >= MENU else []
        for n in starts:  # those not known by name only up to the last one, or a price below the list goes with them
            at.update(range(n, n + (many if lines[n + many - 1:n + many] == [_low(e.get("last"))] else len(some))))
    return at


def view(
    obs: dict[str, Any],
    *,
    whole: bool = False,
    look: str = "",
    skip_chrome: set[tuple[str, str, str, str, str]] | None = None,
    result: bool = False,
) -> str:
    """The page for an agent. ``whole``: with nothing left out. ``look``: words it searches for; where they are found, the lines
    around them stand for the text of the page."""
    if whole:
        return render_observation({**obs, "els": [_few(e, obs.get("words") or []) for e in obs.get("els") or []]})
    words = [w for w in obs.get("words") or [] if len(w) > 2]
    els, raw_text = obs.get("els") or [], str(obs.get("text") or "")
    chrome_text = str(obs.get("chrome_text") or "")
    if chrome_text and len(raw_text) > len(chrome_text) + 40:
        # Drop pure boilerplate lines from top-level header/nav/footer chrome; leave main, aside, alerts, toasts, and any line with data/status intact.
        in_chrome = {_low(x) for x in chrome_text.split("\n") if _low(x)}
        text = "\n".join(
            ln for ln in raw_text.split("\n")
            if (low_ln := _low(ln)) not in in_chrome
            or ln.startswith(("Box ", "Picture ", "Hover note ", "Dialog: "))
            or ":" in ln
            or bool(_NEAR_INFO.search(ln))
            or bool(_KEEP_CHROME_LINE.search(ln))
            or any(w in low_ln for w in words)
        )
    else:
        text = raw_text
    near = _around(raw_text, look, loose=False) if look else []
    from urllib.parse import urlsplit
    origin = urlsplit(str(obs.get("url") or "")).netloc.lower()
    kept = _cut(els, words, bool(near), skip_chrome=skip_chrome, origin=origin, result=result)
    names = {_low(e.get("name")) for e in els if e["role"] in ("link", "radio", "checkbox", "button", "tab", "menuitem")} - {""}
    boxes = {_low(f'Box "{e.get("name")}": {e["value"]}') for e in kept if e.get("value")}  # told with the element
    listed = _listed(els, [_low(x) for x in text.split("\n")])
    out: list[str] = []
    run: list[str] = []

    def end_run() -> None:
        if sum(bool(_low(x)) for x in run) < MENU or any(w in _low(x) for x in run for w in words):
            out.extend(run)
        run.clear()
    for n, line in enumerate(text.split("\n")):
        if _low(line) in boxes or n in listed:
            continue
        if not _low(line) or _low(line) in names:
            run.append(line)
        else:
            end_run()
            out.append(line)
    end_run()
    short = re.sub(r"\n\s*\n\s*", "\n", "\n".join(out)).strip()
    if near:
        said = render_observation({**obs, "els": kept, "text": "", "full": 0}) + short[:120] + "\n\u2026\nLINES THAT SAY " + json.dumps(look, ensure_ascii=False) + ":\n" + "\n".join(near)
    else:
        said = render_observation({**obs, "els": kept, "text": short, "full": 0}, max_text=TEXT, more=MORE)
        if look:
            said += f"\n(No line says {json.dumps(look, ensure_ascii=False)}.)"
    if len(kept) < len(els) or near or len(short) > TEXT or (obs.get("full") or 0) > len(text):
        said += f"\n({len(els) - len(kept)} more elements/text omitted; use look or steps=[])"
    return said


def fresh_lines(was: dict[str, Any], now: dict[str, Any], shown: str) -> str:
    """What the page says since the last step and the short page leaves out: the result of a calculator far down, a message."""
    if str(was.get("url") or "").partition("?")[0].partition("#")[0] != str(now.get("url") or "").partition("?")[0].partition("#")[0]:
        return ""
    old, seen = {_low(x) for x in str(was.get("text") or "").split("\n")}, _low(shown)
    lines = [x for x in str(now.get("text") or "").split("\n") if _low(x)]
    new = [i for i, x in enumerate(lines) if _low(x) not in old]
    if not new or len(new) > len(lines) / 2 or all(_low(lines[i]) in seen for i in new):
        return ""
    out: list[str] = []
    new = [i for i in new if _low(lines[i]) not in seen]
    for n, i in enumerate(new):
        if i and (not n or new[n - 1] != i - 1) and lines[i - 1] not in out[-1:]:
            out.append(lines[i - 1][:200])  # its label is often the line above it
        out.append(lines[i][:200])
        if sum(map(len, out)) > NEW:
            out.append("\u2026")
            break
    return "\nNEW ON THE PAGE:\n" + "\n".join(out)


def _around(text: str, what: str, most: int = FOUND, loose: bool = True) -> list[str]:
    """The lines that say ``what`` ("a | b": either), with those around them. Not ``loose``: a number or a short word only as a
    whole one ("19" is not in "1902")."""
    lines, low = [x for x in text.split("\n") if x.strip()], _low(text)
    want = [w for w in (_low(x) for x in what.split("|")) if w]
    says = lambda x: any(w in x if loose or len(w) > 3 and not w.isdigit() else re.search(rf"(?<![\w.]){re.escape(w)}(?![\w]|\.\d)", x) for w in want)  # noqa: E731
    if not says(low):
        return []
    keep: list[int] = []
    for i, x in enumerate(lines):
        if says(_low(x)):
            keep += [k for k in range(max(0, i - 2), min(len(lines), i + 3)) if k not in keep]
        if sum(len(lines[k][:400]) for k in keep) > most:
            break
    out, last = [], -1
    for i in sorted(keep):
        if out and i != last + 1:
            out.append("\u2026")
        out.append(lines[i][:400])
        last = i
    return out


def matches(obs: dict[str, Any], what: str) -> str:
    """The elements and lines of the whole page that say ``what``."""
    want = [w for w in (_low(x) for x in what.split("|")) if w]
    text = str(obs.get("text") or "")

    def found(want: list[str]) -> tuple[list[dict], list[str]]:
        hit = lambda x: any(w in _low(x) for w in want)  # noqa: E731
        return [e for e in obs.get("els") or [] if hit(e.get("name") or "") or hit(str(e.get("value") or "")) or
                hit(e.get("near") or "") and e["role"] != "link"], _around(text, "|".join(want))
    els, lines = found(want)
    if not els and not lines:  # not in these words: any of them
        els, lines = found([w for w in re.findall(r"[^\W_]{3,}", _low(what))])
    out = [x for x in render_observation({"url": obs.get("url"), "title": "", "els": els[:25], "text": ""}).split("\n") if x.startswith("[")]
    return "\n".join([*out, *lines]) or f"nothing on this page says {what!r}"


def brief(res: dict[str, Any]) -> dict[str, Any]:
    """A finished task without its trace: what it found, where, and the route it can be forgotten by."""
    if "elapsed_s" not in res or "evidence" not in res:
        return res
    ev, meta = (res.get("evidence") or [{}])[0], res.get("metadata") or {}
    out = {"ok": res.get("ok", res.get("status") == "verified"), "status": res.get("status"), "answer": res.get("answer"),
           **({"answers": res["answers"]} if res.get("answers") else {})}
    if meta.get("data") is not None:
        out["data"] = meta["data"]
    out.update({"evidence": ev.get("snippet"), "url": ev.get("url"), "by": "saved route" if res.get("reused") and "replay" in str(res.get("source")) else "you"})
    for k in ("others", "skill_id", "reason", "note", "session_open", "session_id", "downloads"):
        if res.get(k):
            out[k] = res[k]
    if out["by"] == "you":
        out["saved"] = bool(res.get("learned"))
    out.update({k: meta[k] for k in ("picture", "picture_error", "downloads") if meta.get(k)})
    return out


def as_text(res: dict[str, Any]) -> str:
    """One line of JSON, then the page as it is."""
    res = dict(res)
    page = res.pop("page", None)
    head = json.dumps(res, ensure_ascii=False, separators=(",", ":"), default=str)
    return head if page is None else f"{head}\n{page}"
