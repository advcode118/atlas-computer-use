"""Actions with no API key: an MCP client's own model drives, Compass records, checks and saves the route.

The client calls ``start`` (a saved route replays at once, with no model anywhere), then ``step`` with element
numbers from the page it was shown, then ``done`` with the line that proves the result. The steps are recorded and
saved exactly as when Compass's own model drives (``act_runner.ActionRunner``), so the next run is a replay.
"""
from __future__ import annotations

import difflib
import hashlib
import json
import re
import secrets
import threading
import time
import unicodedata
from collections import Counter
from dataclasses import dataclass, field, replace
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote, unquote_plus, urlsplit
from typing import TYPE_CHECKING, Any, Callable

from atlas.compass.pageweb import Web, squash
from compass import sessions, several, told
from compass.act_runner import ActionRunner, _params_from, called_like, commit_steps
from compass.actions import (
    AMOUNT,
    _low,
    _PLACE_WORDS,
    own_page,
    Tab,
    Trace,
    acting_params,
    fill_in,
    hide_in_addresses,
    same_kind,
    same_place_asked,
    says_fixed,
    is_external,
    not_opened,
    likeliest,
    turned_away,
    site_of,
    spans_for,
    task_words,
    templatize,
)
from compass.approvals import Yes, binding
from compass.fields import _UNITS as UNITS, PART_FORMS, by_speed, dates_in, kind_of, month_of, only_counts
from compass.guards import only_reads
from compass.pieces import join, list_pieces, pieces_for
from compass.store import goal_key
from compass.verify import PageEvidence, check_safe_request

if TYPE_CHECKING:
    from compass.engine import Compass

SESSION_S = 1800.0  # how long one session may take in all
IDLE_S = 600.0  # a session nobody touched for this long is closed
READ_S = 180.0  # the same for a page that saved steps led to: mostly it is read and left
MOST_STEPS = 20  # in one call: every box of a form and the button after them


@dataclass
class _Session:
    sid: str
    task: str
    url: str
    site: str
    key: str
    commit_approved: bool
    web: Web
    tab: Tab
    trace: Trace
    obs: dict = field(default_factory=dict)
    shown: str = ""  # the page as the client was last shown it
    recorded: list[dict] = field(default_factory=list)
    history: list[str] = field(default_factory=list)
    prefix: list[dict] = field(default_factory=list)
    values: dict = field(default_factory=dict)
    repairs: str = ""  # skill_id of the saved route this session carries on from
    why: str = ""  # why that route's check failed
    given: dict[str, str] = field(default_factory=dict)  # the values of the task, as the client named them when it began
    more: list[dict[str, Any]] = field(default_factory=list)  # the same task for other things, done once this one is
    look: str = ""
    draft: str = ""  # skill_id of the steps kept from this session while nobody has confirmed an answer
    offered: bool = False  # opened beside an offer of saved routes, one of which may be chosen instead
    rest: tuple[dict, str] | None = None  # the route and how it was found, when it can go on after the one step that failed
    prior_turns: list[dict[str, Any]] = field(default_factory=list)
    seen_chrome: set[tuple[str, str, str, str, str]] = field(default_factory=set)  # site header/nav/footer links actually shown
    touched: float = field(default_factory=time.monotonic)
    started: float = field(default_factory=time.monotonic)


def what_changed(before: str, now: str) -> str:
    """The page as only what is new in it, or "" when the whole of it is as short or it is another page. Element numbers are part of
    the lines, so one that is left out still has the number it had."""
    old, new = before.split("\n"), now.split("\n")
    if not before or old[0].partition("#")[0] != new[0].partition("#")[0]:
        return ""
    out = [*new[:2], ALL_BUT]
    for tag, i, j, k, n in difflib.SequenceMatcher(None, old[2:], new[2:], autojunk=False).get_opcodes():
        if tag != "equal":
            i, j, k, n = i + 2, j + 2, k + 2, n + 2
            out += [f"after: {new[k - 1][:100]}"] + [f"- {x}" for x in old[i:j]] + [f"+ {x}" for x in new[k:n]]
    if len(out) == 3:
        out.append("(nothing changed)")
    text = "\n".join(out)
    return text if len(text) < len(now) / 2 else ""


# words of a task that say nothing of what it asks for
_PLAINLY = frozenset("the and for with from that this its tell what which into page open site website search find look report give gives then there called "
                     "named are you out how get show return determine identify using use given listed shown value result answer please want know need calculate compute work "
                     "press click choose select button our "
                     "convert enter provide check belongs see read according does will would can could should has have had was were been when where who whose".split())


def gap_name(name: Any) -> str:
    """The client's name for a value as the name of a gap: "home value" -> home_value. Names in other letters stay apart."""
    plain = "".join(c for c in unicodedata.normalize("NFKD", str(name or "")) if not unicodedata.combining(c))
    out = re.sub(r"[^A-Za-z0-9_]+", "_", plain).strip("_")[:30]
    if any(c.isalpha() and not c.isascii() for c in plain):
        out = f"{out or 'v'}_{hashlib.sha256(plain.encode()).hexdigest()[:6]}"
    return (f"v_{out}" if not out[:1].isalpha() else out)[:40]


# words that ask for the same
_ALIKE = [(re.compile(rf"\b(?:{a})\b"), b) for a, b in {
    "how many|count": "number", "lowest|smallest|minimal": "minimum", "highest|largest|biggest|greatest|max": "maximum", "avg": "average", "costs?|prices|priced": "price",
    "sign(?:ing|ed)? (?:in|on)|log(?:ging|ged)? (?:in|on)": "login", "put": "add", "wrote|written by|writer": "author", "annual(?:ly)?": "yearly"}.items()]


def _alike(text: str) -> str:
    for rx, word in _ALIKE:
        text = rx.sub(word, text)
    return text


def _stem(w: str) -> str:
    """"belongs" and "belonging" as "belong", and never "capitol" as "capital" or "authority" as "author"."""
    if len(w) > 3 and w.isalpha() and not w.endswith(("us", "is", "ss")):
        w = re.sub(r"ies$", "y", w) if w.endswith("ies") else w.removesuffix("s")
    return re.sub(r"(?<=\w{4})(?:ing|ed|e)$", "", w)


_TOOL = frozenset(("calculator", "tool", "converter"))
_LITTLE = frozenset("a i to of in is it at on an as by be do or if me my we us go so up its the and for with from that this then there".split())


def as_said(value: str, task: str) -> str:
    """A value as the task writes it ("27450" is "27,450" there), or "" when it does not say it."""
    bare = lambda x: re.sub(r"[,\s$\u20ac\u00a3%]", "", x)  # noqa: E731
    task = re.sub(r"\((-?\d+),(-?\d{1,2})\)", r"(\1, \2)", task)  # the point (2,1)
    task = re.sub(r"((?<![^\W_])[^\W\d_]+[ _]?\d) (?=\d{3}(?!\d))", lambda m: m[0] if bare(value) != re.sub(r"\D", "", task[m.end():m.end() + 3]) else m[1] + ": ", task)  # "r1 150 ohm" and "resistance 1 100 ohms"
    apart = re.sub(r"(?<![\d,.])\d{1,3}(?:[ \u00a0\u202f]\d{3})+(?![\d,])", lambda m: m[0] if m[0] == value else re.sub(r"\s", ",", m[0]), task.casefold())
    if re.search(rf"(?<![^\W_])(?<!\d[,.]){re.escape(value.casefold())}(?![^\W_]|[,.]\d)", apart):  # never the "450" of "27,450" or "27 450"
        return value
    if re.fullmatch(r"\d+(?:\.\d+)?", bare(value)):
        return next((m for m in re.findall(r"\d{1,3}(?:[ \u00a0\u202f]\d{3})+(?![\d,])(?:\.\d+)?|\d+(?:,\d+)*(?:\.\d+)?", task) if bare(m) == bare(value)), "")
    if value.casefold() in task.casefold() and not re.search(r"\d", value):
        return value
    if AMOUNT.fullmatch(value):  # "10km" in a list is the "10 km" of the task
        said = re.findall(r"(?<![\w.,])" + re.sub(r"(?<=\d) ?(?=[^\W\d_])", " ?", value) + r"(?!\w)", task, re.I)
        return said[0] if len(said) == 1 else ""
    return ""


def typed_values(task: str, recorded: list[dict[str, Any]]) -> list[dict[str, str]]:
    """What was typed or chosen that the task says, for a client that named no values: called after the boxes it went into."""
    out: dict[str, str] = {}
    for row in recorded:
        value, target = squash(str(row.get("value") or "")), row.get("target") or {}
        if row.get("verb") not in ("fill", "choose") or target.get("type") == "password" or len(value) < 2 and not value.isdigit():
            continue
        said = as_said(value, task)
        if said and said not in out.values() and len(re.findall(rf"(?<![\w.,]){re.escape(said.casefold())}(?![\w]|[.,]\d)", task.casefold())) == 1:
            name = gap_name(target.get("name")).lower() if re.search("[A-Za-z]", str(target.get("name") or "")) else ""
            out[name if name and name not in out else f"value_{len(out) + 1}"] = said
    return [{"name": k, "value": v} for k, v in out.items()]


def named_values(task: str, given: dict[str, str], recorded: list[dict[str, Any]]) -> list[dict[str, str]]:
    """The values as the client named them when it began. Where it chose "10km" for its "10 km road", the amount alone is the value."""
    typed, out = typed_values(task, recorded), dict(given)
    for row in typed if given else []:
        inside = [k for k, v in out.items() if row["value"].casefold() in v.casefold()]
        if AMOUNT.fullmatch(row["value"]) and re.search(r"[^\W\d_]", row["value"]) and len(inside) == 1 and out[inside[0]].casefold() != row["value"].casefold() and not any(
                squash(str(x.get("value") or "")).casefold() == out[inside[0]].casefold() for x in recorded):
            out[inside[0]] = row["value"]
    return [{"name": k, "value": v} for k, v in out.items()] or typed


def without_site(task: str, site: str) -> str:
    """The task without the name of the site: "on LibriVox", "in The Wood Database". Only that whole name: the "wood" of
    "wood density" on wood-database.com and the "python version" on python.org ask for something."""
    label = re.sub(r"[^a-z0-9]", "", re.sub(r"^www\.|[.:][^.]*$", "", site.casefold()))
    words = list(re.finditer(r"[^\W_]+", task))
    for i in range(len(words)) if label else ():
        for k in (4, 3, 2, 1):
            these = words[i:i + k]
            if len(these) == k and "".join(m[0] for m in these).casefold() == label and (k > 1 or i and words[i - 1][0].casefold() in ("on", "at", "via", "from", "using", "to")):
                return task[:these[0].start()] + " " + without_site(task[these[-1].end():], site)
    return task


def says(task: str, values: dict[str, str], site: str = "", names: bool = False) -> frozenset[str]:
    """What is left of a task without its values, its common words and the name of the ``site``: what it is about and asks for.
    The name a value was given ("salary" of {salary}) says nothing, unless ``names``."""
    rest = squash(re.sub(r"https?://\S+|\b(?:[\w-]+\.)+(?:com|org|net|gov|edu|io|co|uk|de|fr|eu)\b(?!\.\w)", " ", re.sub(r"\{[^{}]*\}", " ", without_site(task, site)))).casefold()
    named = set() if names else {w for n in values for w in re.findall(r"[a-z]+", n.lower())}
    for v in sorted((squash(str(v)).casefold() for v in values.values()), key=len, reverse=True):
        rest = re.sub(rf"(?<![^\W_]){re.escape(v)}(?![^\W_])", " ", rest) if v else rest
    words = [w for w in re.findall(r"[^\W_]+", _alike(re.sub(r"(?<=\w)['\u2019](?:s|t|d|m|ll|re|ve)\b", "", rest))) if w not in _LITTLE]
    # "Open the {breed}" and "Show the {breed}" are told apart by the words that say little elsewhere
    return frozenset(_stem(w) for w in words if w not in _PLAINLY and w not in named) or frozenset(map(_stem, words))


def asks_two(task: str, other: frozenset[str]) -> bool:
    """Does the task ask for one more thing than those words do: "the price and rating of", "the price, rating"?"""
    text = _alike(re.sub(r"https?://\S+", " ", task).casefold())
    pairs = re.findall(r"(?=(?<![^\W_])([^\W_]+)(?:,|,? and|,? or) (?:the |its |an? )?([^\W_]+))", text)
    return any({_stem(w) for w in p} - other for p in pairs if not set(p) & (_PLAINLY | _LITTLE))


def set_already(obs: dict[str, Any], given: dict[str, str], steps: list[dict[str, Any]], done: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """The boxes of a form that already say what the task names ("Pea gravel" in a list), as steps of their own when the client
    fills in the others: left out, the saved route would keep that value for a task with another one. A number says little: the box
    has to go by its name as well ("Rooms: 2" is not the two children). ``done``: the steps of this task before these."""
    if not any(x.get("verb") in ("fill", "choose") for x in steps):
        return []
    els = obs.get("els") or []
    want = Counter(squash(v).casefold() for v in given.values() if squash(v))
    typed = Counter(squash(str(x.get("value") or "")).casefold() for x in [*(done or []), *steps] if x.get("verb") in ("fill", "choose"))
    out = []
    for v_low, need in want.items():
        if typed[v_low] >= need:
            continue
        at = [i for i, e in enumerate(els) if e.get("role") in ("combobox", "textbox", "spinbutton", "listbox") and squash(str(e.get("value") or "")).casefold() == v_low and not any(x.get("el") == i for x in steps)]
        if re.search(r"\d", v_low) or len(v_low) < 4:
            at = [i for i in at if any(called_like(n, f"{els[i].get('name') or ''} {els[i].get('near') or ''}") for n, v in given.items() if squash(v).casefold() == v_low)]
        if len(at) == 1:
            out.append({"verb": "choose" if els[at[0]].get("options") else "fill", "el": at[0], "value": str(els[at[0]]["value"])})
    return out


def asks_other(a: str, b: str, values: dict[str, str]) -> bool:
    """Do two tasks ask for different things, though they have the same words or nearly: when and where someone was born, miles to km
    and km to miles, before and after tax?"""
    def of(text: str) -> tuple[set[str], set[str], set[tuple[str, str]]]:
        text = re.sub(r"https?://\S+|\{[^{}]*\}", " ", text).casefold()
        for v in sorted((str(v).casefold() for v in values.values() if v), key=len, reverse=True):
            text = re.sub(rf"(?<![^\W_]){re.escape(v)}(?![^\W_])", " ", text)
        text = re.sub(r"\b(?:what|which) (?:time|date|day|year)\b", "when", re.sub(r"\b(?:what|which) (?:city|town|place|country)\b", "where", text))
        return (set(re.findall(r"\b(?:when|where|who|whose|why)\b", text)), set(re.findall(r"\b(?:before|after|with|without|including|excluding|net|gross)\b", text)),
                {(_stem(x), _stem(y)) for x, y in re.findall(r"\b([^\W\d_]+) (?:to|into) (?:an? |the )?([^\W\d_]+)", text)})
    (asks, sides, turns), (asks_b, sides_b, turns_b) = of(a), of(b)
    return bool(asks and asks_b and not asks & asks_b) or any((x in sides and y in sides_b and x not in sides_b) or (y in sides and x in sides_b and y not in sides_b) for x, y in (
        ("before", "after"), ("with", "without"), ("including", "excluding"), ("net", "gross"))) or any(x != y and (y, x) in turns_b for x, y in turns)


def which(task: str, values: dict[str, str]) -> set[str]:
    """The words of a task that say which one of several is meant ("second", "cheapest", "not", a number)."""
    rest = re.sub(r"https?://\S+|\{[^{}]*\}", " ", task).casefold()
    for v in sorted((str(v).casefold() for v in values.values()), key=len, reverse=True):
        rest = rest.replace(v, " ")
    rest = _alike(rest)
    return set(_PLACE_WORDS.findall(rest)) | set(re.findall(r"\b(?!(?:inter|for|requ|gu|t|w|r|n|v|p|ch|harv|cont|prot|manif|inv|arr|sugg|dig|cr|hon|mod)est\b)\w+est\b|\b(?:minimum|maximum|average|mean|total|per|monthly|yearly|weekly|daily|\w+n't)\b", rest))


def reads_like(skill: dict, url: str, values: dict[str, str]) -> bool:
    """May a route that only reads the page it starts on read ``url`` too, a page of that site just as deep whose heading names every
    one of ``values`` (which is seen once it is open)? Its answer must be known by the page's own words, with no other value in them."""
    a, b = urlsplit(skill.get("start_url") or ""), urlsplit(url)
    x, y = a.path.strip("/").split("/"), b.path.strip("/").split("/")
    words = {w for v in values.values() for w in re.findall(r"[^\W_]{3,}", v.casefold())}
    differ = [(p.lower(), t.lower()) for p, t in zip(x, y) if "{" not in p and p.lower() != t.lower()]
    if len(differ) > ("{" not in a.path) or any(not any(w in t for w in words) and not (re.search(r"\d", p) and re.search(r"\d", t)) for p, t in differ):
        return False  # "/food/12/compare" for "/food/{id}/list": the same thing's other page
    gaps = set(re.findall(r"\{(\w+)", json.dumps({k: v for k, v in (skill.get("answer") or {}).items() if k != "beside"})))
    return not skill.get("steps") and bool(values) and (skill.get("answer") or {}).get("kind") == "pattern" and gaps <= set(values) and site_of(skill["start_url"]) == site_of(url) and len(x) == len(y) and (a.path != b.path or a.query != b.query) and b.path.strip("/") != ""


def leads_there(skill: dict, url: str, values: dict[str, str]) -> bool:
    """May a route that starts on a page of its own be followed when the client would have begun at ``url``? Yes for an address that is
    about the very thing ("/search?q=Kettle", "/kettle/"), one above or below the start, and one of the kind the route comes to ("/company/00445790" where it opened
    "/company/00514961")."""
    saved = skill.get("start_url") or ""
    if "{" in urlsplit(saved).path or own_page(skill) or not set(re.findall(r"\{(\w+)", urlsplit(saved).query)) <= set(values) or site_of(saved) != site_of(url):
        return False
    here = urlsplit(url).path.strip("/").lower().split("/")
    for step in skill.get("steps") or []:
        there = str((step.get("after") or {}).get("url") or "").partition("?")[0].strip("/").lower().split("/")
        if len(there) == len(here) > 1 and there[:-1] == here[:-1]:
            return True
    a, b = urlsplit(saved).path.strip("/").lower(), urlsplit(url).path.strip("/").lower()
    plain = lambda t: re.sub(r"[\W_]+", " ", unquote_plus(t)).casefold()  # noqa: E731
    return not a or not b or f"{a}/".startswith(f"{b}/") or f"{b}/".startswith(f"{a}/") or any(
        len(v) > 3 and plain(v).strip() in plain(url) for v in values.values())


def _expand_months(values: dict[str, str], params: list[str]) -> dict[str, str]:
    """If the client passed combined month-year values ("October 1995") and the route has separate month/year params,
    expand them so both styles match without extra turns."""
    has_my = any("month" in p.lower() for p in params) and any("year" in p.lower() for p in params)
    if not has_my:
        return values
    out: dict[str, str] = {}
    for k, v in values.items():
        if (d := month_of(v)) is not None and f"{k}_month" not in values and f"{k}_year" not in values:
            out[f"{k}_month"] = PART_FORMS["monthname"](v)
            out[f"{k}_year"] = str(d.year)
        else:
            out[k] = v
    return out


def _strip_prefixed_sign(vals: dict[str, str], summary: str) -> dict[str, str]:
    """If the route's summary already has a currency sign right before {param} ("${amount}"), strip a duplicate sign from the value."""
    out = dict(vals)
    for k, v in list(out.items()):
        if len(v) > 1 and v[0] in "$£€¥" and re.fullmatch(r"\d[\d.,]*", v[1:].strip()) and f"{v[0]}{{{k}}}" in summary:
            out[k] = v[1:].strip()
    return out


def fitted(params: list[str], values: dict[str, str], summary: str = "", task: str = "") -> dict[str, str] | None:
    """The client's values under the names a saved route has for them: by name, and what is left when only one way is open and nothing
    says that it is another thing. ``summary``: the route's own words; a value that is one of them is part of what the route does."""
    said = re.sub(r"\{[^{}]*\}", " ", summary)
    plain = lambda n: re.sub(r"[^a-z0-9]", "", n.lower())  # noqa: E731
    left, out = dict(_expand_months(values, params)), {}
    for p in params:
        hit = next((n for n in left if plain(n) == plain(p)), None) or next(
            (n for n in left if len(plain(n)) > 3 and (plain(n) in plain(p) or plain(p) in plain(n) and len(plain(p)) > 3)), None)
        if hit:
            out[p] = left.pop(hit)
    left = {n: v for n, v in left.items() if not re.search(rf"(?<![^\W_]){re.escape(str(v).casefold())}(?![^\W_])", said.casefold())}
    rest = [p for p in params if p not in out]
    if len(rest) == 1 and len(left) == 1 and not _named_apart(rest[0], next(iter(left)), summary, task):
        out[rest[0]] = left.popitem()[1]
    return out if len(out) == len(params) and not left else None


def _named_apart(p: str, n: str, summary: str, task: str) -> bool:
    """Is what the client calls ``n`` another thing than the gap ``p``: one of another sort ("diameter", "radius"), one that the route names
    elsewhere ("to find the output voltage"), or one with a word of its own where the route has one too?"""
    words = lambda x: {_stem(w) for w in re.findall(r"[^\W\d_]{3,}", x.casefold().replace("_", " "))} - _LITTLE  # noqa: E731
    before, _, after = summary.partition("{" + p + "}")
    mine, its = words(n) - words(p), words(p) - words(n)
    near = words(" ".join([*before.split()[-3:], *after.split()[:1]]))
    text = words(re.sub(r"\{[^{}]*\}", " ", summary))
    return _other_thing(p, n) or bool(mine & text - near) or bool(mine & words(task) - text and its & text - words(task))


_KIN = [{"from", "start", "begin", "since", "between", "old", "initial", "original"}, {"to", "end", "until", "till", "through", "new", "final"}, {"checkin", "arrival", "arrive"}, {"checkout", "departure", "leave"}]


_UNIT_OF = {**{_stem(w): u for w, u in UNITS.items()}, **UNITS}


def _same_word(a: str, b: str) -> bool:
    """"cal" and "calorie", "hr" and "hour", "volt" and "voltage"."""
    a, b = (_UNIT_OF.get(x, x) for x in (a, b))
    return a == b or min(len(a), len(b)) > 2 and (a.startswith(b) or b.startswith(a))


def _counted_in(text: str, spot: str) -> str:
    """The unit a number stands with everywhere in the text, "$" or "volt", or "" when it has none or more than one."""
    text = by_speed(text.casefold())
    units = {m[1] or m[2] or _stem(m[3] or "") for m in re.finditer(
        rf"([$\u20ac\u00a3]?)(?<![\w.,]){re.escape(spot.casefold())}(?![\w]|[.,]\d)[ -]?(?:degrees? )?(?:(%)|([^\W\d_]+))?", text)}
    return "" if len(units) != 1 or units & _LITTLE else units.pop()


# what the same number is called, and what is measured alike but is another thing
_SAME = [{_stem(w) for w in x.split()} for x in ("mean average avg", "rate interest apr", "principal loan amount borrow", "speed velocity", "mass weight", "depth thickness", "value number quantity input")]
_APART = [{_stem(w) for w in x.split()} for x in ("radius diameter circumference perimeter", "length width height depth thickness", "mean average variance deviation median mode",
                                   "payment loan principal deposit balance", "gross net", "price discount tax tip", "voltage current resistance power", "energy mass velocity speed force")]
_ANY_NUMBER = {_stem(w) for w in "value number quantity input amount figure n x".split()}
_ORDER = {_stem(w) for w in "first second third fourth".split()}
_COUNT_WORDS = {w: str(n) for n, w in enumerate("two three four five six seven eight nine ten eleven twelve".split(), 2)}


def _in_digits(task: str, values: dict[str, str]) -> str:
    """The task with "three years" as "3 years", when the client gave 3 and the task has it in words only."""
    for v in values.values():
        word = next((w for w, n in _COUNT_WORDS.items() if n == v), "")
        if word and not as_said(v, task) and len(re.findall(rf"\b{word}\b", task, re.I)) == 1:
            task = re.sub(rf"\b{word}\b", v, task, flags=re.I)
    return task


def _spelled(text: str) -> str:
    """Its units in one spelling: "square metres", "m\u00b2" and "m2"; "metres per second" and "m/s"."""
    one = lambda w: UNITS.get(w, w)  # noqa: E731
    text = re.sub(r"\b(square|cubic) ([^\W\d_]+)", lambda m: one(m[2]) + ("2" if m[1] == "square" else "3"), text.casefold())
    text = re.sub(r"\b([^\W\d_]+)([\u00b2\u00b3])", lambda m: one(m[1]) + ("2" if m[2] == "\u00b2" else "3"), text)
    text = re.sub(r"(?<=[^\W\d_])(?: ?/ ?| per )(?=[^\W\d_])", " / ", text)
    text = re.sub(r"\bkm/h\b|\bkp?mh\b|\bkph\b", "km / hour", re.sub(r"\bmph\b", "mi / hour", text))
    text = re.sub(r"(?<= / )[sh]\b", lambda m: {"s": "second", "h": "hour"}[m[0]], text)
    return re.sub(r"(?<![^\W\d_])[^\W\d_]+(?![^\W\d_])", lambda m: m[0] if m[0] in ("in", "c", "f") else one(m[0]), text)


def _other_thing(p: str, n: str) -> bool:
    """Is the client's name for a value that of another thing than the gap's: a "diameter" for a "{radius}"?"""
    a, b = ({_stem(w) for w in re.findall(r"[a-z]+", x.lower())} for x in (p, n))
    return any(a & k and b & k and not a & b & k and not any(a & k & same and b & k & same for same in _SAME) for k in _APART)


def _short_for(p: str, n: str) -> bool:
    """"sd" for "standard deviation", "h" for "height"; never "a", "b", "x", which only number the boxes."""
    for short, long in ((p, n), (n, p)):
        words = re.findall(r"[a-z]+", long.lower())
        if short.lower() == "".join(w[0] for w in words) and (len(words) > 1 or len(long) > 2 and short.lower() not in "abcxyzn"):
            return True
    return False


def _numbered(names: list[str]) -> list[str]:
    """Names that only number their values, in that order: "r1" and "r2", "first" and "second", "a" and "b"; else none."""
    for series in (["first", "second", "third", "fourth"], ["a", "b", "c", "d"], ["x", "y", "z"]):
        if len(names) > 1 and set(names) == set(series[:len(names)]):
            return series[:len(names)]
    got = sorted((int(m[2]), m[1], n) for n in names if (m := re.fullmatch(r"([a-z_]+?)_?(\d)", n.lower())))
    return [n for *_, n in got] if len(names) == len(got) > 1 and len({m for _, m, _ in got}) == 1 and [i for i, *_ in got] == list(range(1, len(got) + 1)) else []


def _measured(route: dict, task: str, given: dict[str, str]) -> tuple[dict[str, str], dict[str, str]]:
    """What the numbers of a route and of a task are counted in, by name: "$", "volt", or "" when that is not said."""
    unit = lambda text, v: next((x for x in "$\u20ac\u00a3%" if x in v), "") or _counted_in(text, _bare(v))  # noqa: E731
    kinds, units = route.get("kinds") or {}, route.get("units") or {}
    return ({p: units.get(p) or _counted_in(route["summary"], "{" + p + "}") for p in route.get("params") or [] if kinds.get(p) == "number"},
            {n: unit(task, v) for n, v in given.items() if kind_of(v) == "number"})


def _clash(route: dict, task: str, vals: dict[str, str]) -> bool:
    """Is a number of the task counted in something else than the route's: "90 feet" for "{amount} metres", "5 volts" for "{r2} ohms"?"""
    want, have = _measured(route, task, vals)
    if any(p in vals and _spelled(vals[p]) != _spelled(v) for p, v in (route.get("counted") or {}).items()):
        return True  # learned in mph, and no box says so
    known = lambda u: u in _UNIT_OF or any(_same_word(u, x) for x in want.values() if x)  # noqa: E731
    return any(u and x and known(u) and known(x) and not _same_word(x, u) and not {_UNIT_OF.get(x, x), _UNIT_OF.get(u, u)} <= {"pound", "\u00a3", "lb"}
               for p, u in want.items() if (x := have.get(p, "")))


def _unit_after(task: str, value: str) -> str:
    """The unit that a number of the task stands with, as it says it: "Fahrenheit", "miles per hour"."""
    m = re.search(rf"(?<![\w.,]){re.escape(_bare(value))} ?(?:degrees? )?(\u00b0?[^\W\d_]+(?:(?: per |/)[^\W\d_]+)?)(?![\w/])", task, re.I)
    return m[1] if m and re.split(r" per |/", m[1].casefold())[0] in UNITS else ""


def _bare(v: str) -> str:
    return re.sub(r"^[$\u20ac\u00a3] ?| ?%$", "", v)


def _means_else(route: dict, task: str, p: str, n: str, value: str) -> bool:
    """Does something say that this number of the task is not what goes in the gap: the word it follows, the client's own name for it,
    or what it is counted in? A "diameter 18 m" is no "radius of {radius} m", and a "$425 payment" no "{loan}" of a route that finds the payment."""
    words = lambda x: [_stem(w) for w in re.findall(r"[^\W\d_]+", x.casefold())]  # noqa: E731
    among = lambda w, those: any(_same_word(w, x) for x in those)  # noqa: E731
    said, mine = words(route["summary"].replace("_", " ")), words(task)  # with the names of its gaps
    want, have = _measured(route, task, {n: value})
    u, x = want.get(p, ""), have.get(n, "")
    before, _, after = task.partition(_bare(value))
    name, its = [w for w in words(n.replace("_", " ")) if w not in _ANY_NUMBER | _ORDER], words(p.replace("_", " "))
    if not u and x not in _UNIT_OF and set(its) <= _ANY_NUMBER and not _other_thing(p, n):
        return False  # "15% of {number}": 850 voters are a number too
    if _other_thing(p, n) or x and not (_same_word(x, u) if u else among(x, said) or among(x, _LITTLE)):
        return True
    around = [*words(re.split(r"\d", before)[-1])[-3:], *words(re.split(r"\d", after)[0])[:3]]
    beside = words(" ".join(re.findall(r"\{" + re.escape(p) + r"\}((?:\W+\w+){0,3})", route["summary"])))
    if not _short_for(p, n) and any(among(w, words(re.sub(r"\{[^{}]*\}", " ", route["summary"]))) and not among(w, [*its, *beside]) for w in name):
        return True  # the route has that word for something else
    called = re.search(r"([^\W\d_]+)(?: (?:of|is|was)|[:=])? ?(?:an? |the )?[$\u20ac\u00a3]?$", before)  # "a diameter of 18 m", never "drove for 18 m"
    near = words(called[1]) if called and called[1].casefold() not in _LITTLE | _PLAINLY else []
    if u and x and (not name or any(_same_word(w, u) for w in name)):  # "draws 5 amps", "the first resistor, 50 ohms": the unit says it, but for a "diameter"
        near, name = [w for w in near if any(w in k for k in _APART)], []
    other = [w for w in [*near, *(x for x in name if among(x, mine))] if not among(w, said) and not _short_for(p, w) and not any(w in k and set(its) & k for k in _SAME)]
    return bool(other) and not any(among(w, its) for w in around)


def by_unit(route: dict, task: str, left: dict[str, str], gaps: list[str]) -> dict[str, str]:
    """Which of the client's numbers goes in which gap by what it is counted in ("9 volts" for "{voltage} volts"), as {gap: name}.
    Then the one number nobody else has a use for goes in the one gap left. Never when something says it is another thing."""
    want, have = _measured(route, task, left)
    want, out = {p: u for p, u in want.items() if p in gaps}, {}
    for p, u in want.items():
        fit = [n for n, x in have.items() if u and x and _same_word(x, u)]
        if len(fit) == 1 and sum(bool(x) and _same_word(x, u) for x in want.values()) == 1 and not _means_else(route, task, p, fit[0], left[fit[0]]):
            out[p] = fit[0]
    rest, idle = [p for p in want if p not in out], [n for n in have if n not in out.values()]
    if task and len(rest) == len(idle) == 1 and not _means_else(route, task, rest[0], idle[0], left[idle[0]]):
        out[rest[0]] = idle[0]
    return out


def loosely(route: dict, given: dict[str, str], task: str = "") -> tuple[dict[str, str], dict[str, str]] | None:
    """The client's values for a saved route that may be asked another question: (one for each of its gaps, those it has none for),
    by name, by what they are called elsewhere, then by what they are, as long as only one fits. None when a gap that a step needs
    stays empty: a name that only the page says may be missing."""
    plain = lambda n: re.sub(r"[^a-z0-9]", "", n.lower())  # noqa: E731
    parts = lambda n: {_stem(x) for x in re.split(r"[^a-z0-9]+", n.lower()) if x}  # noqa: E731
    kinds, left, out = route.get("kinds") or {}, dict(_expand_months(given, route.get("params") or [])), {}
    ways = [lambda p, n: plain(p) == plain(n), lambda p, n: any(parts(p) & k and parts(n) & k for k in _KIN), lambda p, n: bool(parts(p) & parts(n)),
            lambda p, n: bool(task) and kinds.get(p) == "number" and (_short_for(p, n) or any(parts(p) & k and parts(n) <= k for k in _SAME)) and not _means_else(route, task, p, n, given[n]),
            lambda p, n: kinds.get(p) in ("day", "month", "time", "code")]  # a bare number says too little of what it is

    def _kind_ok(p: str, n: str, v: str) -> bool:
        want_k, got_k = kinds.get(p), kind_of(v)
        if want_k in (None, got_k):
            return True
        return plain(p) == plain(n) and {want_k, got_k} == {"code", "number"}

    for same in ways:
        for p in [p for p in route.get("params") or [] if p not in out]:
            fit = [n for n, v in left.items() if _kind_ok(p, n, v) and same(p, n)]
            rivals = [q for q in route["params"] if q not in out and q != p and len(fit) == 1 and _kind_ok(q, fit[0], left[fit[0]]) and same(q, fit[0])]
            if len(fit) == 1 and not rivals:
                out[p] = left.pop(fit[0])
    for turn in range(3 if task else 0):  # "r1" and "r2" for "{first}" and "{second}", said in that order in both
        if turn == 1:
            for p, n in by_unit(route, task, left, [p for p in route.get("params") or [] if p not in out]).items():
                out[p] = left.pop(n)
            continue
        gaps = _numbered([p for p in route.get("params") or [] if p not in out and kinds.get(p) == "number"])
        mine = _numbered([n for n, v in left.items() if kind_of(v) == "number"])
        rising = lambda text, those: (at := [text.find(x) for x in those]) == sorted(set(at)) and at[0] >= 0  # noqa: E731
        if len(gaps) == len(mine) > 1 and rising(route["summary"], ["{" + p + "}" for p in gaps]) and rising(task, [left[n] for n in mine]) and not any(
                _means_else(route, task, p, "", left[n]) for p, n in zip(gaps, mine)):
            out.update((p, left.pop(n)) for p, n in zip(gaps, mine))
    for p in [p for p in route.get("params") or [] if p not in out and kinds.get(p) == "words"] if task else []:
        said = re.search(r"\{(\w+)\} ?(?:degrees? )?\{" + p + r"\}", route["summary"])  # "{speed} {speed_unit}"
        if said and said[1] in out and (unit := _unit_after(task, out[said[1]])):
            out[p] = unit
    for p in [p for p in route.get("params") or [] if p not in out and kinds.get(p) == "day"]:
        day = dates_in(task)
        parts = [n for n, v in left.items() if len(day) == 1 and re.search(rf"(?<![^\W_]){re.escape(v)}(?![^\W_])", day[0], re.I)]
        if len(parts) > 1 and kind_of(day[0]) == "day":  # day, month and year apart
            out[p] = day[0]
            left = {n: v for n, v in left.items() if n not in parts}
    if task and _clash(route, task, out):
        return None
    needed = acting_params({**route, "shown": None})
    if len(rest := [p for p in route.get("params") or [] if p not in out and p in needed]) == 1:
        # the one word nobody else has a use for
        said = re.sub(r"\{[^{}]*\}", " ", route["summary"])
        fit = [n for n, v in left.items() if kinds.get(rest[0]) == kind_of(v) != "number" and not as_said(v, said)]
        if len(fit) == 1:
            out[rest[0]] = left.pop(fit[0])
    if needed <= set(out) and len(idle := [p for p in route.get("shown") or {} if p not in out]) == 1 and len(left) == 1 and kind_of(next(iter(left.values()))) == "words":
        out[idle[0]] = left.popitem()[1]  # the page has to say it, whatever it is
    return (_strip_prefixed_sign(out, route.get("summary") or ""), left) if needed <= set(out) else None


AT_ONCE, OTHERS_S, MOST = 4, 40.0, 50  # other things side by side, the seconds in which they begin (a client waits about a minute), and how many


def in_address(address: str, values: dict[str, str]) -> str:
    """The values in the gaps of an address, written as one writes them: "AT%26T"; in the path "vuejs/core" stays two parts."""
    return re.sub(r"\{([^{}]{1,60})\}", lambda m: quote(values[m[1]], safe="" if "?" in address[:m.start()] else "/") if m[1] in values else m[0], address)


def same_for(task: str, start_url: str, values: dict[str, str], others: list[Any]) -> list[dict[str, Any]]:
    """The task of the first thing (it and the address may still have their gaps) for each of the others, each once."""
    if not others:
        return []
    if not values:
        raise ValueError("name the first thing in `values`, each of these has the same names")
    if len(others) > MOST:
        raise ValueError(f"at most {MOST} in one call")
    names = {f"v{i}": k for i, k in enumerate(values)}
    mine = {n: values[k] for n, k in names.items()}
    of = {k: n for n, k in names.items()}

    def gapped(text: str, **how: Any) -> str:  # the client's own gaps say where a value changes: "from {city} to Paris"
        rest = {n: v for n, v in mine.items() if "{" + names[n] + "}" not in text}
        return templatize(re.sub(r"\{([^{}]{1,60})\}", lambda m: "{" + of[m[1]] + "}" if m[1] in of else m[0], text), rest, **how)

    text, at = gapped(task), gapped(start_url, url=True)
    jobs, seen = [], {tuple(v.casefold() for v in values.values())}
    for other in others:
        thing = dict(other) if isinstance(other, dict) else {next(iter(values)): other}
        thing.update(thing.pop("values")) if isinstance(thing.get("values"), dict) else None
        url = str(thing.pop("start_url", "") or thing.pop("url", "") or "")
        if extra := set(thing) - set(values):
            raise ValueError(f"{', '.join(sorted(extra))}: not a name in `values`")
        new = {k: squash(str(thing.get(k, v))) for k, v in values.items()}
        changed = {n for n, k in names.items() if new[k].casefold() != values[k].casefold()}
        if missing := [names[n] for n in changed if "{" + n not in text]:
            raise ValueError(f"the task does not say the value of {', '.join(missing)} word for word")
        if tuple(v.casefold() for v in new.values()) in seen:
            continue
        seen.add(tuple(v.casefold() for v in new.values()))
        if not url and own_page({"start_url": at}):
            raise ValueError("start_url is the page of the first thing alone: give each of these its own start_url, or start where all can be found")
        fresh = {n: new[k] for n, k in names.items()}
        there = in_address(at, fresh)
        jobs.append({"thing": {k: new[k] for n, k in names.items() if n in changed}, "task": fill_in(text, fresh), "url": url or fill_in(there, fresh), "values": new})
    return jobs


ALL_BUT = "(Rest unchanged; '-' gone, '+' new; steps=[] for all.)"


def _with_passwords(params: list[dict[str, str]], recorded: list[dict], task: str) -> list[dict[str, str]]:
    """The client's params, plus any typed password from the task it left out: steps are only saved with a gap there."""
    out = list(params)
    for row in recorded:
        value = str(row.get("value") or "")
        if (row.get("target") or {}).get("type") != "password" or not re.search(rf"(?<!\w){re.escape(value)}(?!\w)", task):
            continue
        if value and not any(str(p.get("value")) == value for p in out):
            taken = {p.get("name") for p in out}
            out.append({"name": next(n for n in ("password", *(f"password_{i}" for i in range(2, 99))) if n not in taken), "value": value})
    return out


class AgentActions:
    def __init__(self, engine: "Compass", *, trace_dir: str | None = None, download_dir: str | None = None):
        self.eng = engine
        self.runner = ActionRunner(engine, trace_dir=trace_dir, download_dir=download_dir)
        self._sessions: dict[str, _Session] = {}
        self._lock = threading.Lock()
        self._yes = Yes()  # for saved routes, asked about before anything is open

    # ---- the tools ------------------------------------------------------------------------------------------------------

    def _has_readonly_route(self, task: str, start_url: str, values: dict[str, str] | None = None, skill_id: str = "") -> bool:
        """True when ``(task, start_url)`` deterministically matches a saved read-only route (no guess/ahead, no sends).

        Mirrors ``_start`` precedence: if ``_route`` already selects a non-related skill that is not read-only,
        do NOT fall through to ``_by_values``. Any parsing/store error returns False so per-item error handling stays intact.
        """
        try:
            url, clean_task, basic = sessions.split_login((start_url or "").strip(), squash(task))
            if basic or skill_id == "new":
                return False
            if not url:
                found = re.findall(r"https?://[^\s\"'<>`]+", clean_task)
                url = found[0].rstrip(".,)") if found else ""
            if not url and skill_id:
                saved = self.eng.store.load_action_skill(skill_id) or {}
                if own_page(saved):
                    return False
                url = fill_in(saved.get("start_url") or "", {k: str(v) for k, v in (values or {}).items()})
            parsed = urlsplit(url)
            if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
                return False
            if check_safe_request(clean_task, url, commit_approved=False):
                return False
            norm_vals = {gap_name(k): squash(str(v)) for k, v in (values or {}).items() if squash(str(v))}
            given = {k: said for k, v in norm_vals.items() if (said := as_said(v, clean_task))}
            norm_vals = {**norm_vals, **given}
            site, key = site_of(url), goal_key(clean_task, url, False)
            skill, _, how = self._route(clean_task, url, site, key, skill_id, norm_vals)
            if skill is not None and how != "related":
                return how in ("exact", "template", "alias") and only_reads(skill)
            if not skill_id and given:
                skill, _, how, _, _, _ = self._by_values(clean_task, url, site, given)
                if skill is not None and how == "template":
                    return only_reads(skill)
            return False
        except Exception:  # noqa: BLE001 - malformed URL or store error falls through to normal per-item handling
            return False

    def start(self, task: str, start_url: str = "", *, values: dict[str, str] | None = None, others: list[Any] | None = None,
              look: str = "", **how: Any) -> dict[str, Any]:
        """``_start``, for one thing or for several. ``others``: the values of the same task for more things ({"product": "Toaster"},
        with a ``start_url`` of its own when it has a page of its own). They are read once the way for the first one is known, a few
        side by side, in the call that finishes the first. They only read: nothing is sent for them."""
        began = time.monotonic()
        if values is not None and not isinstance(values, dict):
            return {"ok": False, "status": "error", "error": "values is an object: {name: the value as the task writes it}"}
        gaps = {str(k): squash(str(v)) for k, v in (values or {}).items()}
        as_given = task, start_url
        task, start_url = re.sub(r"\{([^{}]{1,60})\}", lambda m: gaps.get(m[1], m[0]), task or ""), in_address(start_url or "", gaps)
        try:
            jobs = same_for(*as_given, gaps, others or [])
        except ValueError as exc:
            return {"ok": False, "status": "error", "error": f"others: {exc}"}
        can_parallel = (
            bool(jobs)
            and not how.get("session")
            and not how.get("continue_session")
            and not how.get("pieces")
            and not how.get("allow_sends")
            and how.get("ask") is None
            and not how.get("confirmed")
            and not how.get("approved")
            and self._has_readonly_route(task, start_url, values=values, skill_id=str(how.get("skill_id") or ""))
            and all(self._has_readonly_route(j["task"], j["url"], values=j["values"]) for j in jobs)
        )
        if can_parallel:
            out, other_rows = self._start_parallel(task, start_url, values, jobs, look, began, how)
            if out.get("status") in ("verified", "likely"):
                out["others"] = other_rows
            if look and out.get("session_id") in self._sessions:
                self._sessions[out["session_id"]].look = look
            if jobs and out.get("status") == "driving":
                self._sessions[out["session_id"]].more = jobs
                out["hint"] = (out.get("hint", "") + f" Do this one; act_done then does the {len(jobs)} other(s) the same way and gives you all the answers.").strip()
            return out
        out = self._start(task, start_url, values=values, look=look, **how)
        if jobs and out.get("status") in ("verified", "likely"):
            out["others"] = self._others(jobs, look, began, how.get("session") or "")
        if look and out.get("session_id") in self._sessions:
            self._sessions[out["session_id"]].look = look
        if jobs and out.get("status") == "driving":
            self._sessions[out["session_id"]].more = jobs
            out["hint"] = (out.get("hint", "") + f" Do this one; act_done then does the {len(jobs)} other(s) the same way and gives you all the answers.").strip()
        return out

    def _one_other(self, job: dict[str, Any], look: str, began: float, session: str = "", *,
                   defer_session: bool = False, speculative: bool = False) -> tuple[dict[str, Any], _Session | None, tuple[str, Any] | None]:
        row = dict(job["thing"])
        if time.monotonic() - began > OTHERS_S:
            return {**row, "error": "no time left for this one: give it to act_start again"}, None, None
        mine = AgentActions(self.eng)
        how: dict[str, Any] = {"values": job["values"], "look": look, "session": session}
        if speculative:
            how["mutate_store"] = False
        popped: _Session | None = None
        handed_off = False
        try:
            got = mine._start(job["task"], job["url"], **how)
            rec = got.pop("_deferred_record", None)
            if got.get("status") in ("verified", "likely"):
                line = str((got.get("evidence") or [{}])[0].get("snippet") or "")
                sure = {} if got["status"] == "verified" else {"likely": f"the answer to {got.get('answers')!r}"}
                return {**row, "answer": got.get("answer"), **sure, **({"evidence": line[:160]} if line and line != got.get("answer") else {}),
                        **({"data": got["metadata"]["data"]} if (got.get("metadata") or {}).get("data") else {})}, None, rec
            if got.get("status") != "driving":
                return {**row, "error": str(got.get("error") or got.get("status"))[:200]}, None, None
            popped = mine._sessions.pop(got["session_id"])
            item = {**row, "not_proven": told.matches(popped.obs, look)[:900] if look else "", "session_id": popped.sid}
            if defer_session:
                handed_off = True
                return item, popped, None
            with self._lock:
                self._sessions[popped.sid] = popped
            handed_off = True
            return item, None, None
        except Exception as exc:  # noqa: BLE001 - one thing's trouble is not the others'
            return {**row, "error": f"{type(exc).__name__}: {exc}"[:200]}, None, None
        finally:
            if popped is not None and not handed_off:
                self._shut(popped.tab, popped.web)
            for leftover in list(mine._sessions.values()):
                mine._sessions.pop(leftover.sid, None)
                self._shut(leftover.tab, leftover.web)

    def _start_parallel(self, task: str, start_url: str, values: dict[str, str] | None, jobs: list[dict[str, Any]],
                        look: str, began: float, how: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        """Run item 1 and read-only ``others`` in one concurrent wave when a saved route already covers them."""
        other_results: list[tuple[dict[str, Any], _Session | None, tuple[str, Any] | None]] = []
        registered = False
        try:
            with ThreadPoolExecutor(min(AT_ONCE, 1 + len(jobs))) as pool:
                first_fut = pool.submit(self._start, task, start_url, values=values, look=look, **how)
                other_futs = [pool.submit(self._one_other, job, look, began, "", defer_session=True, speculative=True) for job in jobs]
                try:
                    out = first_fut.result()
                finally:
                    for job, f in zip(jobs, other_futs):
                        try:
                            other_results.append(f.result())
                        except Exception as exc:  # noqa: BLE001 - preserve one result row per job
                            other_results.append(({**dict(job["thing"]), "error": f"{type(exc).__name__}: {exc}"[:200]}, None, None))
            if out.get("status") in ("verified", "likely"):
                for _, _, rec in other_results:
                    if rec is not None:
                        site_rec, res_rec, trace_rec = rec
                        try:
                            self.runner._save_trace(trace_rec)
                            self.eng._record(site_rec, res_rec)
                        except Exception:  # noqa: BLE001 - best-effort telemetry must not break an accepted batch
                            pass
                with self._lock:
                    for _, s, _ in other_results:
                        if s is not None:
                            self._sessions[s.sid] = s
                registered = True
                return out, [row for row, _, _ in other_results]
            return out, []
        finally:
            if not registered:
                for _, s, _ in other_results:
                    if s is not None:
                        self._shut(s.tab, s.web)

    def _others(self, jobs: list[dict[str, Any]], look: str, began: float, session: str = "") -> list[dict[str, Any]]:
        """The same task for other things by the saved way. One it does not work for comes back open, with what its page says."""
        with ThreadPoolExecutor(1 if session else AT_ONCE) as pool:
            return [row for row, _, _ in pool.map(lambda j: self._one_other(j, look, began, session), jobs)]

    def _start(self, task: str, start_url: str = "", *, allow_sends: bool = False, skill_id: str = "",
              values: dict[str, str] | None = None, session: str = "", confirmed: bool = False,
              pieces: list[dict[str, Any]] | None = None, continue_session: str = "",
              ask: Callable[[dict[str, Any]], bool] | None = None, approved: str = "", picture: bool = False, look: str = "",
              mutate_store: bool = True) -> dict[str, Any]:
        """Replay a saved route, continue an open stateful session, or open the page for the client to drive.

        ``values``: the words of the task that another task like it would change, by name. They lead to a saved route whatever
        else the task says, and are what the route is saved with. ``look``: words the client expects beside the answer.
        ``skill_id``: the saved route to follow, or "new" for none of those that were offered.

        What commits needs the user's yes to exactly that: from ``ask``, or ``approved``/``confirmed`` for what an earlier
        call stopped at and showed (see ``compass.approvals.Yes``)."""
        self._sweep()
        url, task, basic = sessions.split_login((start_url or "").strip(), squash(task))
        if continue_session:
            s = self._get(continue_session)
            if s is None or not s.tab.is_alive():
                if s is not None:
                    self._end(s, "session_lost")
                return {
                    "ok": False,
                    "status": "session_lost",
                    "error": "browser session was lost or closed; call act_start without continue_session to start fresh",
                }
            s.shown = ""  # another task: it may be another reader, so the whole page
            s.seen_chrome.clear()
            cur_url, cur_text = s.tab.state()
            blocked = check_safe_request(task, cur_url or s.url, commit_approved=allow_sends)
            if blocked:
                return {"ok": False, "status": "approval_required", "error": blocked}
            s.task = task
            s.commit_approved = bool(allow_sends)  # for this task; the last one's does not carry over
            s.web.yes.turn()
            self._allow(s)
            s.tab.words = task_words(task)
            s.tab.start_url = cur_url or s.tab.start_url
            s.tab.start_text = cur_text
            s.recorded.clear()
            s.history.clear()
            s.prefix.clear()
            s.values.clear()
            s.repairs = ""
            s.why = ""
            s.rest = None
            s.started = time.monotonic()
            login_obj = getattr(s.web, "login", None)
            s.trace = Trace(
                mode="session_continue",
                task_hash=s.key[:12],
                site=s.site,
                start_url=cur_url or s.url,
                private=login_obj is not None,
            )
            if login_obj is not None:
                s.trace.hide.extend(sessions.private_secrets(login_obj))
            if gone := self._signed_out(s.tab, s.web, cur_url or s.url, close_on_fail=False):
                return gone
            out = self._page(s, status="driving")
            if s.prior_turns:
                out["prior_turns"] = list(s.prior_turns[-6:])
                out["hint"] = "Continuing in the same live browser session (filters, open tabs, and downloads remain active)."
            return out
        if not url:
            import re

            found = re.findall(r"https?://[^\s\"'<>`]+", task)
            url = found[0].rstrip(".,)") if found else ""
        if not url and skill_id not in ("", "new"):
            saved = self.eng.store.load_action_skill(skill_id) or {}
            if own_page(saved):
                return {"ok": False, "status": "error", "error": "this route starts on the page of the thing itself: give its address as start_url"}
            url = fill_in(saved.get("start_url") or "", {k: str(v) for k, v in (values or {}).items()})
        if not url:
            return {"ok": False, "status": "error", "error": "an action task needs a start address"}
        parsed_url = urlsplit(url)
        if parsed_url.scheme.lower() not in ("http", "https") or not parsed_url.netloc:
            return {"ok": False, "status": "error", "error": "that is not a valid address; give a full http:// or https:// address"}
        blocked = check_safe_request(task, url, commit_approved=allow_sends)
        if blocked:
            return {"ok": False, "status": "approval_required", "error": blocked}
        values = {gap_name(k): squash(str(v)) for k, v in (values or {}).items() if squash(str(v))}
        given = {k: said for k, v in values.items() if (said := as_said(v, task))}
        values = {**values, **given}
        site, key = site_of(url), goal_key(f"{task} #{session}" if session else task, url, allow_sends)
        login = None
        if session:
            try:
                login = sessions.load(site, session)
            except sessions.SessionError as exc:
                return {"ok": False, "status": "error", "error": str(exc)}
            site = login.key
        web = Web(task + " " + url, commit_approved=allow_sends, deadline=time.monotonic() + SESSION_S, fresh=True,
                  state=login.state if login else None, choice=self.eng.browser)
        web.basic = basic
        web.pictures = picture
        web.login = login
        web.yes = Yes()
        web.yes.turn(ask)
        if allow_sends:
            web.confirm = web.yes  # ordinary sends go; what commits needs its own yes from the user
        near: list[dict[str, Any]] = []
        afresh = lambda: self._start(task, start_url, allow_sends=allow_sends, skill_id="new", values=values, confirmed=confirmed, ask=ask,  # noqa: E731
                                     approved=approved, picture=picture, look=look)
        try:
            if skill_id:  # the page that was opened beside the offer of saved routes has done its work
                for s in [x for x in list(self._sessions.values()) if x.offered and (x.task, x.url) == (task, url) and not x.history]:
                    self._end(s, "")
            skill, vals, how = self._route(task, url, site, key, "" if skill_id == "new" else skill_id, values)
            vals = {n: str(given[n]) if n in given and (only_counts(str(v), str(given[n])) or str(v).casefold() in (f"{d} {given[n]}".casefold() for d in ("degree", "degrees"))) else v
                    for n, v in (vals or {}).items()}
            if (skill is None or how == "related") and skill_id in ("", "new") and given:
                other = (skill, vals, how)
                skill, vals, how, near, guess, ahead = self._by_values(task, url, site, given, values) if not skill_id else (None, {}, "", [], None, None)
                if skill is None and other[0]:
                    skill, vals, how = other
                if skill is None and guess and not skill_id and not pieces and mutate_store:
                    if (out := self._replay(task, url, site, key, allow_sends, web, *guess, "likely", mutate_store=mutate_store))["status"] == "approval_required":
                        return afresh()
                    if out["status"] == "verified":
                        out.update(ok=True, status="likely")
                        out["answers"] = fill_in(guess[0]["summary"], guess[1])
                        out["note"] = "This is the answer to the task in `answers`. If you were asked something else, call act_start again with skill_id=\"new\""
                    return out
                if skill is None and ahead and not skill_id and not pieces and login is None and mutate_store:
                    out = self._replay(task, url, site, key, allow_sends, web, *ahead, "ahead", look, mutate_store=mutate_store)
                    return afresh() if out["status"] == "approval_required" else out
            if how == "ahead" and login is not None:
                skill = None  # in someone's account a page may change something by being opened
            if not mutate_store and (skill is None or how not in ("exact", "template", "alias") or not only_reads(skill)):
                # Binding re-check right before speculative replay: refuse if ranking shifted to a non-read-only or unvalidated route.
                web.close()
                return {"ok": False, "status": "error", "error": "speculative route is unavailable or not read-only"}
            if skill_id not in ("", "new") and skill is None:
                web.close()
                return {"ok": False, "status": "error", "error": "that route does not fit this task: every one of its "
                        "params needs a value copied word for word from the task, and one that starts on the page of a thing needs that page as start_url (skill_id=\"new\" starts without a saved route)"}
            if skill is not None:
                about = commit_steps(skill, vals, url) if allow_sends else None
                if about:
                    with self._lock:
                        self._yes.turn(None, confirmed=confirmed, approved=approved)
                        said = self._yes(about)
                        if not said:
                            self._yes.shown = binding(about)
                    if not said and ask is not None:
                        said = ask(about) is True
                        if not said:
                            web.close()
                            return {"ok": False, "status": "declined", "confirm": about, "note": "the user said no; nothing was opened"}
                    if not said:
                        web.close()
                        return {"ok": False, "status": "approval_required", "confirm": about, "held": True,
                                "error": "the saved route for this task commits to something", "note": "nothing was opened"}
                out = self._replay(task, url, site, key, allow_sends, web, skill, vals, how, look, mutate_store=mutate_store)
                return afresh() if web.held else out
            offered = pieces_for(likeliest([r for r in self.eng.store.action_skills_for_site(site) if r.get("steps")], task, 40), url, may_send=allow_sends)
            if pieces:
                joined = join(offered, [{"piece_id": p.get("piece_id"), "params": [{"name": k, "value": v} for k, v in (p.get("values") or {}).items()]}
                                        for p in pieces], task, url)
                if joined is None or not joined["all"]:
                    web.close()
                    return {"ok": False, "status": "error", "error": "those pieces do not fit: each must start on the page the one before "
                            "it ends on (the first on the start page), with a value copied word for word from the task for every input"}
                return self._replay(task, url, site, key, allow_sends, web, joined, joined["values"], "pieces")
            trace = Trace(mode="cold", task_hash=key[:12], site=site, start_url=url, private=login is not None)
            if login is not None:
                trace.hide.extend(sessions.private_secrets(login))
            tab = Tab(web, url, download_dir=self.runner.download_dir)
            if login is not None:
                tab.account = login.account or login.name
            if gone := self._signed_out(tab, web, url):
                return gone
            if tab.locked():
                web.close()
                return {"ok": False, "status": "signed_out", "error": sessions.locked(tab)}
        except Exception as exc:  # noqa: BLE001
            web.close()
            return {"ok": False, "status": "external" if is_external(exc) else "error", "error": not_opened(exc)}
        s = self._open(task, url, site, key, allow_sends, web, tab, trace)
        s.given, s.look = given, look
        if look:
            tab.words = [*task_words(look), *tab.words]
        out = self._page(s, status="driving", look=look)
        # one that only reads the kind of page that is open now saves nothing
        near = [x for x in near if (x.pop("steps") or not x.pop("here"))]
        routes = near if near or skill_id == "new" else [{"skill_id": r["skill_id"], "task": r["summary"], "params": r.get("params") or []}
                  for r in likeliest([r for r in self.eng.store.action_skills_for_site(site)
                                      if r.get("steps") and set(r.get("params") or []) <= acting_params(r) and says_fixed(r, task)], task, 4)]
        if routes:
            s.offered = True
            out["saved_routes"] = routes
            out["hint"] = "If a saved_route matches this task, call act_start with its skill_id and values; else use act_step."
        sending = [p for p in offered if p["sends"] and not all(st.get("asks") for st in p["steps"] if st.get("sends"))]
        if sending:
            out["saved_pieces"] = list_pieces(sending)
            out["hint"] = (out.get("hint", "") + " Or use saved_pieces via pieces=[{piece_id, values}] to run those first steps.").strip()
        return out

    def step(self, session_id: str, steps: list[dict[str, Any]], confirmed: bool = False, *,
             ask: Callable[[dict[str, Any]], bool] | None = None, approved: str = "", hold: bool = False, resume: bool = False) -> dict[str, Any]:
        """Do steps on the open page. ``resume``: then let the saved route that stopped at this step do the rest. ``hold``: at a commit, leave the page and its numbers as they are and give back the
        steps not done yet, to be sent again with ``approved`` once the user has said yes."""
        s = self._get(session_id)
        if s is None or not s.tab.is_alive():
            if s is not None:
                self._end(s, "session_lost")
            return {"ok": False, "status": "session_lost", "error": "no live session (it closed or timed out); call act_start again"}
        self.runner._task, self.runner._named = s.task, {}
        looks = [str(x.get("value") or "") for x in steps if x.get("verb") == "look"]
        if looks and len(looks) == len(steps):
            s.obs = s.tab.observe()
            s.touched = time.monotonic()
            return {"ok": True, "status": "driving", "session_id": s.sid, "page": "\n".join(told.matches(s.obs, x) for x in looks)}
        sees = [x for x in steps if x.get("verb") == "see"]
        if sees and len(sees) == len(steps):  # nothing is done, and the numbers stay as they are
            s.touched = time.monotonic()
            return self._seen(s, {"ok": True, "status": "driving", "session_id": s.sid}, sees[-1])
        steps = [x for x in steps if x.get("verb") not in ("look", "see")]
        s.look = looks[-1] if looks else s.look
        steps = [*[x for x in set_already(s.obs, s.given, steps, s.recorded) if not any(
            r.get("verb") in ("fill", "choose") and (r.get("target") or {}).get("name") == s.obs["els"][x["el"]].get("name") for r in s.recorded)], *steps]
        if not steps:
            s.shown = ""  # asks for the whole page
        done_before = len(s.history)
        if getattr(s.web, "spoiled", False) and (gone := self._signed_out(s.tab, s.web, s.url, close_on_fail=False)):
            return gone  # still signed out, or in the wrong account: do nothing there
        if s.web._sends_nothing:
            self._allow(s)  # these are the client's own steps again
        s.web.yes.turn(ask, confirmed=confirmed, approved=approved)  # for these steps only
        try:
            batch_ok, stop = self.runner._run_batch(s.tab, s.obs, steps, s.trace, s.recorded, s.history, most=MOST_STEPS)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "status": "error", "session_id": session_id, "error": str(exc)[:300]}
        if stop and stop.get("confirm"):
            s.trace.failure = s.trace.outcome = ""
            s.touched = time.monotonic()  # someone may have thought about it for a while
            declined = s.web.yes.declined
            s.web.yes.shown = "" if declined else binding(stop["confirm"])
            if hold:
                return {"ok": False, "status": "approval_required", "session_id": s.sid, "confirm": stop["confirm"], "held": steps[stop["at"]:]}
            out = self._page(s, status="declined" if declined else "approval_required", ok=False)
            out.update(confirm=stop["confirm"], did=s.history[done_before:], note="that step was not done"
                       + (": the user said no. Do not try it again unless they ask for it" if declined else ""))
            return out
        if stop:
            self._end(s, "approval_required")
            return {"ok": False, "status": "approval_required", "error": stop.get("why"),
                    "note": "the step would send data; ask the user, then start again with allow_sends=true"}
        if gone := self._signed_out(s.tab, s.web, s.url, close_on_fail=False):
            return gone
        rest, s.rest = s.rest, None if steps else s.rest  # a look at the page changes nothing
        if resume and rest and batch_ok and len(s.recorded) == 1 and s.recorded[0]["verb"] == "click" and s.recorded[0].get("target"):
            return self._go_on(s, *rest)
        out = self._page(s, status="driving", ok=batch_ok or not steps, whole=not steps)
        did = list(s.history[done_before:])
        if batch_ok and did:
            did[-1] = did[-1].partition("; now at ")[0]
        out["did"] = did
        if batch_ok and did:
            self._keep_draft(s)
        if batch_ok and (left := steps[len(out["did"]):]):
            out["not_done"] = [f"{x.get('verb')} el {x.get('el')}" for x in left]  # its value may be a password
        if resume:
            out["note"] = "nothing to resume: carry on with act_step, then act_done"
        if sees and batch_ok:
            out = self._seen(s, out, {"value": sees[-1].get("value")})
            if "image" in out and sees[-1].get("el") not in (None, -1):  # the numbers were those of the page before the steps
                out["picture"] += "; not the element: ask for one in a call of its own"
        return out

    def _keep_draft(self, s: _Session) -> None:
        """Keep the steps so far: a client often answers the user from the page and never calls ``done``. They never give an answer and
        are never offered; a task like this one has them done ahead and reads the page itself (``_by_values``)."""
        web = s.web
        if s.repairs or s.prior_turns or s.trace.mode not in ("cold", "ahead") or not s.recorded or getattr(web, "login", None) or getattr(web, "basic", None):
            return
        kept: list[dict[str, Any]] = []
        text = str(s.obs.get("text") or "")
        try:
            self.runner._learn(s.task, s.url, s.site, s.key, {
                "draft": kept, "answer": "", "evidence": "", "params": _params_from({"params": named_values(s.task, s.given, s.recorded)}, s.task),
                "verdict": True, "beside": {}, "answer_el": None, "recorded": s.recorded, "prefix": s.prefix, "final_url": str(s.obs.get("url") or ""),
                "final_text": text, "start_text": s.tab.start_text}, base_values=s.values)
        except Exception:  # noqa: BLE001 - what cannot be kept is done again next time
            return
        if s.draft:
            self.eng.store.drop_action_draft(s.draft)
        s.draft = kept[0]["skill_id"] if kept else ""
        if kept:
            self.eng.store.save_action_draft({**kept[0], "draft": True})

    def _seen(self, s: _Session, out: dict[str, Any], step: dict[str, Any]) -> dict[str, Any]:
        """The result with ``image``, a picture of what the window shows, or of the element that ``step`` names."""
        i = None if step.get("el") in (None, -1) else step["el"]
        if i is not None and type(i) is not int or i is not None and i not in {e.get("i") for e in s.obs.get("els") or []}:
            return {**out, "ok": False, "error": f"see: there is no element {i} on the page"}
        try:
            image, about = s.tab.see(f'[data-compass-i="{i}"]' if i is not None else "", str(step.get("value") or ""))
        except Exception as exc:  # noqa: BLE001 - too large, hidden, or gone
            return {**out, "ok": False, "error": str(exc)[:300]}
        return {**out, "image": image, "picture": about}

    def done(self, session_id: str, answer: str, evidence: str, params: list[dict[str, str]] | None = None,
             *, table: dict[str, Any] | None = None, keep_open: bool = False) -> dict[str, Any]:
        began, s = time.monotonic(), self._get(session_id)
        if s is None or not s.tab.is_alive():
            if s is not None:
                self._end(s, "session_lost")
            return {"ok": False, "status": "session_lost", "error": "no live session (it closed or timed out); call act_start again"}
        self.runner._task, self.runner._named = s.task, {}
        data = several.tidy({"answer": answer, "evidence": evidence, "table": table,
                             "params": _with_passwords([{**p, "name": gap_name(p.get("name"))} for p in params or []]
                                                       or named_values(s.task, s.given, s.recorded), s.recorded, s.task)})
        ok, why = self.runner._proven(s.tab, data)
        if not ok:
            if s.tab.strayed:
                s.tab.strayed, why = False, f"{why}. The page now shows a later part of the list; go back to its start"
            out = self._page(s, status="driving", ok=False)
            out["error"] = f"not proven: {why}"
            return out
        out = self.runner._finish(s.tab, s.task, data, s.recorded, s.prefix, s.values)
        branch = s.why in ("no_change", "answer_missing")
        learned = (not s.prior_turns) and self.runner._learn(
            s.task, s.url, s.site, s.key, {**out, "seen": s.web.seen, "struck": s.tab.struck(str(out["answer"]))}, base_values=s.values,
            replaces="" if (branch or not s.repairs) else s.repairs,
        )
        if learned and s.draft:
            self.eng.store.drop_action_draft(s.draft)
        s.trace.outcome = "done"
        files: dict[str, Any] = {}
        s.tab.tell_files(files, s.trace)
        res = self._result(s, "verified", "action_agent_repair" if s.repairs else "action_agent", answer=out["answer"],
                           evidence=self.runner._ev(out), learned=learned, reused=bool(s.repairs))
        res.update(files)
        if keep_open:
            s.prior_turns.append({
                "task": s.task,
                "answer": out["answer"],
                "url": out.get("final_url") or self.runner._url(s.tab),
                "downloads": [d["filename"] for d in s.tab.downloads],
            })
            s.touched = time.monotonic()
            res["session_open"] = True
            res["session_id"] = s.sid
        else:
            self._end(s, None)
        if not learned and not s.prior_turns:
            res["note"] = ("the route was not saved: a step could not be pinned to one element, or a password was not "
                           "in the task (passwords are never stored)")
        if s.more:
            res["others"] = self._others(s.more, s.look, began, getattr(getattr(s.web, "login", None), "name", "") or "")
        return res

    def close(self, session_id: str) -> dict[str, Any]:
        s = self._get(session_id)
        if s is None:
            return {"ok": True, "closed": False}
        if s.draft:  # it gave up: these steps led nowhere
            self.eng.store.drop_action_draft(s.draft)
        s.trace.outcome = s.trace.outcome or "abandoned"
        s.trace.failure = s.trace.failure or "gave_up"
        self._end(s, "abandoned")
        return {"ok": True, "closed": True}

    # ---- inside -----------------------------------------------------------------------------------------------------------

    def _route(self, task: str, url: str, site: str, key: str, skill_id: str, values: dict[str, str]):
        if not skill_id:
            return self.runner._find_route(task, url, site, key, None, 0.0, {}, allow_model=False)
        skill = self.eng.store.load_action_skill(skill_id)
        if not skill or skill.get("site") != site or not set(skill.get("params") or []) <= acting_params(skill) or \
                not says_fixed(skill, task):
            return None, {}, ""
        vals = {n: str(v) for n, v in values.items() if n in (skill.get("params") or []) and as_said(squash(str(v)), task)}
        if set(vals) != set(skill.get("params") or []) or own_page(skill) and not same_kind(skill["start_url"], url):
            return None, {}, ""
        # What the route knows nothing of ("72 months", "EUR") may make it another task: the client then reads the page itself
        fixed = re.sub(r"\{[^{}]*\}", " ", skill["summary"])
        unknown = {n: str(v) for n, v in values.items() if str(v) and n not in vals and v not in vals.values() and not as_said(str(v), fixed)}
        if unknown:
            return ({**skill, "unused": unknown}, vals, "ahead") if only_reads(skill) else (None, {}, "")
        # from its own start page, wherever the client would have begun
        return skill, vals, "template" if self._asks_same(skill, task, vals) else "routed"

    @staticmethod
    def _asks_same(skill: dict, task: str, vals: dict[str, str]) -> bool:
        mine = says(task, vals, skill.get("site") or "")
        return bool(mine) and any(mine == says(x, vals, skill.get("site") or "") for x in [skill["summary"], *(skill.get("aliases") or [])])

    def _by_values(self, task: str, url: str, site: str, given: dict[str, str], values: dict[str, str] | None = None) -> tuple[dict | None, dict[str, str], str, list[dict[str, Any]], tuple[dict, dict] | None, tuple[dict, dict] | None]:
        """The saved route for a task whose values the client has named, whatever words it is in: the one that asks for the same
        with gaps for just these values. Else those that may be meant, for the client to choose from, and the one of them that can
        be followed at once, since the client is told which question it answers. Last, the one whose steps
        can be done with these values whatever is asked: the client then reads the page they lead to."""
        near: list[tuple[float, dict]] = []
        fit: list[tuple[dict, dict]] = []
        digits = _in_digits(task, values or {})
        worded = {n: said for n, v in (values or {}).items() if (said := as_said(v, digits))} if digits != task else given
        ahead, step_ahead = -1.0, None  # the route whose steps lead on, whatever is asked
        for r in [*self.eng.store.action_skills_for_site(site), *self.eng.store.action_drafts(site)]:
            # may only be done ahead: what nobody confirmed, and what was asked for in another form ("two decimals")
            draft = bool(r.get("draft")) or not says_fixed(r, task)
            if not (r.get("steps") or r.get("params")) or draft and (step_ahead or not says_fixed({"fixed": [_spelled(x) for x in set(r.get("fixed") or []) - set(r.get("form") or [])]}, _spelled(task))):
                continue
            if not set(r.get("params") or []) <= acting_params(r):
                if not draft and (mine := says(task, given)) and reads_like(r, url, given) and any(mine == says(x, given, site) and not asks_other(task, x, given) for x in [r["summary"], *(r.get("aliases") or [])]):
                    return {**r, "about": sorted(given), "read_at": url}, given, "template", [], None, None
                continue
            vals = fitted(r.get("params") or [], given, r["summary"], task)
            if vals is not None and _clash(r, task, vals):
                vals = None
            if vals is not None:
                vals = _strip_prefixed_sign(vals, r["summary"])
            here = vals is not None and (self.runner._start_ok(r, url, vals) or same_kind(r["start_url"], url) or leads_there(r, url, vals))
            mine = says(task, vals or given, site)
            wordings = [says(x, vals or given, site) for x in [r["summary"], *(r.get("aliases") or [])] if not asks_other(task, x, vals or given)]
            if not wordings:
                continue
            if not draft and vals and mine and mine in wordings and here:
                return r, vals, "template", [], None, None
            if not draft and mine and mine in wordings and not here and reads_like(r, url, given):
                return {**r, "about": sorted(given), "read_at": url}, {**given, **(vals or {})}, "template", [], None, None
            alike = max(len(mine & w) / (min(len(mine), len(w)) or 1) for w in wordings)
            loose = loosely(r, worded, digits) if r.get("params") and only_reads(r) else None
            if loose and alike > ahead and (self.runner._start_ok(r, url, loose[0]) or same_kind(r["start_url"], url) or leads_there(r, url, loose[0])):
                ahead, step_ahead = alike, ({**r, "shown": {n: v for n, v in (r.get("shown") or {}).items() if n in loose[0]}, "unused": {n: v for n, v in loose[1].items() if not as_said(v, r["summary"])}}, loose[0])
            if draft:
                continue
            if alike >= 0.5 or vals is not None and (alike > 0 or same_kind(r["start_url"], url)):
                near.append((alike + (vals is not None), r))
                want, have = _measured(r, task, vals or {})
                same_unit = {x for p, x in have.items() if x and want.get(p) and _same_word(x, want[p])}  # "45 dollars" for "$45"
                if vals and here and any(mine <= w and not asks_two(r["summary"], mine) or w <= mine and (mine - w <= _TOOL | same_unit or not r.get("steps")) and not asks_two(task, w | says(" ".join(given.values()), {})) for w in wordings if w and mine):  # each with words of its own asks for something else; a form gives more than one result ("the intercept" beside the slope)
                    fit.append((r, vals))
        near.sort(key=lambda x: -x[0])
        if len(fit) == 1:  # "the discount on ... with {discount} off" is not the sale price
            a, b = (says(x, {**given, **fit[0][1]}, site, names=True) for x in (task, fit[0][0]["summary"]))
            fit = fit if a <= b or b <= a or any((mine := says(task, fit[0][1], site)) == says(x, fit[0][1], site) for x in fit[0][0].get("aliases") or []) else []
        guess = fit[0] if len(fit) == 1 and which(task, fit[0][1]) == which(fit[0][0]["summary"], {}) and only_reads(fit[0][0]) else None
        return None, {}, "", [{"skill_id": r["skill_id"], "task": r["summary"], "params": r.get("params") or [], "steps": len(r["steps"]),
                               "here": same_kind(r["start_url"], url) or reads_like(r, url, given)} for _, r in near[:6]], guess, step_ahead

    def _replay(self, task, url, site, key, allow_sends, web, skill, values, how, look: str = "", *, mutate_store: bool = True) -> dict[str, Any]:
        store = self.eng.store
        self.runner._task = task
        login = getattr(web, "login", None)
        trace = Trace(mode="replay", task_hash=key[:12], site=site, start_url=url,
                      planned_steps=len(skill["steps"]), private=login is not None)
        if login is not None:
            trace.hide.extend(sessions.private_secrets(login))
        alts = [x for x in store.action_skills_for_site(site) if x["skill_id"] != skill["skill_id"]
                and x["summary"] == skill["summary"] and how not in ("related", "ahead")
                and (mutate_store or only_reads(x))]
        begin = url if skill.get("read_at") or same_kind(skill.get("start_url") or "", url) else ""
        if not begin and how != "exact" and own_page(skill):
            begin = fill_in(skill["start_url"], values)  # the number in it may be another one's: the page has to say whose it is
        # an address the route's own does not lead to ("/breeds/list" for "/breeds/{breed}") may be another thing's: it or its heading has to name this one
        said = re.sub(r"[-_+./&=?]+", " ", unquote_plus(urlsplit(url).path + "?" + urlsplit(url).query)).casefold()
        headed = own_page(skill) or bool(begin) and not any(re.search(rf"(?<![^\W_]){re.escape(re.sub(r'[-_+./&=?]+', ' ', v).strip().casefold())}(?![^\W_])", said) for v in values.values())
        if how in ("likely", "ahead"):  # what was allowed was allowed for this task: these steps may only do what needs nobody's yes
            web._approved, web.confirm, web._sends_nothing, web.held = False, None, True, []
        got = self.runner._replay(web, skill, values, trace, alts, begin=begin, headed=headed, by_position=how != "routed" or same_place_asked(skill, task, values),
                                  exact=how == "exact", account=(login.account or login.name) if login is not None else "")
        held = {"ok": False, "status": "approval_required", "error": "the page went to an address that acts while saved steps were done ahead"}
        if web.held:  # not the page it was: nothing is read from it
            self._shut(got[0], web)
            return held
        out = self._replayed(task, url, site, key, allow_sends, web, trace, values, how, got, look=look, mutate_store=mutate_store)
        if web.held and (s := self._get(out.get("session_id") or "")):
            self._end(s, "")
            return held
        web.held = None  # the client has the page: from here on it is one as any other
        return out

    def _go_on(self, s: _Session, skill: dict, how: str) -> dict[str, Any]:
        """The client did the one step the saved route could not: the route does the others, on this page."""
        at = len(s.prefix)
        step = self.runner.picked_step(skill["steps"][at], s.recorded[0]["target"], s.values)
        if not s.recorded[0]["target"].get("weak"):
            s.tab.picked[at] = (self.runner._named_by(skill["steps"][at], s.values), step)
        s.prefix.append(step)
        s.recorded.clear()
        s.trace.mode = "replay"
        alts = [x for x in self.eng.store.action_skills_for_site(s.site) if x["skill_id"] != skill["skill_id"] and x["summary"] == skill["summary"] and how != "related"]
        got = self.runner._replay(s.web, skill, s.values, s.trace, alts, by_position=how != "routed" or same_place_asked(skill, s.task, s.values),
                                  exact=how == "exact", tab=s.tab, start=at + 1)
        return self._replayed(s.task, s.url, s.site, s.key, s.commit_approved, s.web, s.trace, s.values, how, got, s)

    def _replayed(self, task, url, site, key, allow_sends, web, trace, values, how, got, s: _Session | None = None, look: str = "", *, mutate_store: bool = True) -> dict[str, Any]:
        """The result of a replay, or the page where it stopped for the client to go on from (``s``: in the session it has)."""
        store = self.eng.store
        tab, ok, why, answer, line, skill = got
        if how == "pieces":
            trace.mode = "pieces"
        elif how == "ahead" and tab is not None and (ok or why == "answer_missing"):
            return self._ahead_of(task, url, site, key, allow_sends, web, trace, values, tab, skill, (answer or None) if ok else None, line, look)
        elif ok:
            if mutate_store:
                store.mark_action_skill(skill["skill_id"], True)
            if skill.get("read_at"):  # read for this one page: nothing new is known of the route
                how = "related"
            if mutate_store and tab.picked and getattr(web, "login", None) is None:
                self.runner._keep_picks(skill, tab.picked)
            if mutate_store and how in ("routed", "template"):
                self.runner._also_said(skill, task, values)
            if mutate_store and how not in ("exact", "related", "likely"):
                spans = spans_for(task, values)
                if spans is not None:
                    store.save_action_pointer(key, skill["skill_id"], spans)
            trace.outcome = "done"
            if s is not None:
                with self._lock:
                    self._sessions.pop(s.sid, None)
            s = _Session("", task, url, site, key, allow_sends, web, tab, trace)
            ev = [PageEvidence(url=self.runner._url(tab), title="", status=200, opened_with="replay", snippet=line[:240],
                               captured_at=time.time())]
            res = self._result(s, "verified", f"action_{how}_replay", answer=answer, evidence=ev, reused=True,
                               skill_id=skill["skill_id"], record_run=mutate_store)
            self._shut(tab, web)
            return res
        if mutate_store and skill.get("draft"):
            store.drop_action_draft(skill["skill_id"])
        if mutate_store and how != "pieces" and how != "ahead" and (how != "related" or why != "answer_missing"):
            store.mark_action_skill(skill["skill_id"], False)
        if gone := self._signed_out(tab, web, url):
            return gone
        if (why == "approval" and not trace.confirm) or tab is None:
            self._shut(tab, web)
            return {"ok": False, "status": "approval_required" if why == "approval" else "error",
                    "error": "a saved step sends data; ask the user, then start again with allow_sends=true"
                    if why == "approval" else f"the saved route failed: {why}"}
        # A 0-step read-only route that failed on a different URL should not strand the client in a repair on the wrong page.
        if not skill.get("steps") and not trace.confirm and how != "pieces":
            if url and self.runner._url(tab).partition("#")[0] != url.partition("#")[0]:
                tab.session.go(url)
                tab.settle()
            trace.mode = "cold"
            s = s or self._open(task, url, site, key, allow_sends, web, tab, trace)
            s.look = look
            if look:
                tab.words = [*task_words(look), *tab.words]
            return self._page(s, status="driving", look=look)
        # carry on from where the route stopped, as a repair
        prefix = [dict(tab.picked[i][1] if i in tab.picked else skill["steps"][i]) for i in range(len(skill["steps"]) if ok else trace.failed_at or 0)]
        if why == "no_change" and trace.failed_at is not None:
            acted = dict(skill["steps"][trace.failed_at])
            acted["_after_raw"] = trace.steps[-1].get("observed_after") or {}
            prefix.append(acted)
        trace.mode = "repair"
        s = s or self._open(task, url, site, key, allow_sends, web, tab, trace)
        s.prefix, s.values, s.repairs, s.why = prefix, dict(values), "" if how in ("related", "ahead") or why == "list_changed" and how != "exact" else skill["skill_id"], why
        stop_status = ("declined" if web.yes.declined else "approval_required") if trace.confirm else "driving"
        out = self._page(s, status=stop_status, ok=not trace.confirm)
        out["hint"] = self.runner._repair_hint(skill, trace, why, tab)
        at = trace.failed_at or 0
        if how not in ("pieces", "ahead", "likely") and why in ("target_missing", "target_ambiguous") and at < len(skill["steps"]) and self.runner._named_by(
                skill["steps"][at], values) and not any(x.get("commits") for x in skill["steps"][at:]):
            s.rest = (skill, how)
            out["hint"] += (f"\nOnly the name was not certain. If what this step should click is on the page, send that one click with act_step(resume=true): "
                            f"the saved route then does the other {len(skill['steps']) - at - 1} step(s) and reads the answer.")
        if how == "pieces" and ok:
            out["hint"] = f"The saved pieces did their {len(prefix)} step(s). Do what is left of the task from this page with act_step, then act_done."
        if trace.confirm:
            declined = web.yes.declined
            web.yes.shown = "" if declined else binding(trace.confirm)
            out.update(ok=False, status=stop_status, confirm=trace.confirm,
                       hint="The saved route was followed up to a step that commits to something, which was not done"
                       + (": the user said no." if declined else ". Do it with act_step if the user wants it."))
            trace.confirm, trace.failure = None, ""
        return out

    def _ahead_of(self, task, url, site, key, allow_sends, web, trace, values, tab, skill, answer, line, look) -> dict[str, Any]:
        """The saved steps were done with the values of a task in other words, or one that asks something else: the client reads the
        page they lead to. Nothing is said to be proven, and what the route had no use for is named."""
        trace.mode = "ahead"
        s = self._open(task, url, site, key, allow_sends, web, tab, trace)
        s.prefix, s.values, s.given, s.look, s.offered = [dict(x) for x in skill["steps"]], dict(values), {**(skill.get("unused") or {}), **values}, look, True
        if look:
            tab.words = [*task_words(look), *tab.words]
        said = {**(skill.get("unused") or {}), **values}
        named = says(task, said, names=True) - says(task, said) - says(skill["summary"], said, names=True)  # "the discount on ... with {discount} off"
        mine, its = which(task, said), which(skill["summary"], {})  # a number of its own summary is a value that was not told apart
        more = says(task, said) - says(skill["summary"], said) - _TOOL  # "find y_c for a = 18, b = 9" is not the area
        if more or skill.get("unused") or not says_fixed(skill, task) or named or asks_other(task, skill["summary"], said) or mine - its or any(not x[0].isdigit() for x in its - mine):
            answer = None  # the page may well have it, but not where the other one's stood
        out = self._page(s, status="driving", look=look, result=answer is not None)
        out["saved_steps"] = {"for": skill["summary"], "done_with": values, **({"not_used": skill["unused"]} if skill.get("unused") else {}),
                              **({"its_answer": answer, **({"on_the_line": squash(line)[:200]} if line and squash(line) != answer else {})} if answer is not None else {})}
        out["hint"] = ("Saved steps ran with your values. If this page answers the task, tell the user; act_done is only needed to save this wording."
                       + (" Mind not_used: set it with act_step if it changes the answer." if skill.get("unused") else ""))
        return out

    def _signed_out(self, tab: Tab | None, web: Web, url: str, *, close_on_fail: bool = True) -> dict[str, Any] | None:
        login = getattr(web, "login", None)
        if login is None or tab is None:
            return None
        kind, why = sessions.check_session_health(tab, login, url)
        web.spoiled = bool(kind)
        if not kind:
            return None
        if close_on_fail:
            self._shut(tab, web)
        if kind == "wrong_account":
            return {"ok": False, "status": "wrong_account", "error": f"WRONG_ACCOUNT: {why}"}
        return {"ok": False, "status": "signed_out", "error": sessions.ended(login, why)}

    @staticmethod
    def _allow(s: _Session) -> None:
        """What the user allowed for this task: ordinary sends go, what commits needs its own yes."""
        s.web._approved, s.web._sends_nothing = s.commit_approved, False
        s.web.confirm = s.tab.confirm = s.web.yes if s.commit_approved else None
        s.web._stops = s.tab.stops if s.commit_approved else None

    def _open(self, task, url, site, key, allow_sends, web, tab, trace) -> _Session:
        tab.words = task_words(task)
        s = _Session(secrets.token_hex(8), task, url, site, key, allow_sends, web, tab, trace)
        with self._lock:
            self._sessions[s.sid] = s
        return s

    def _page(self, s: _Session, *, status: str, ok: bool = True, whole: bool = False, look: str = "", result: bool = False) -> dict[str, Any]:
        was, s.obs, look = s.obs, s.tab.observe(), look or s.look
        s.touched = time.monotonic()
        if status in ("approval_required", "declined"):
            whole, look, result = True, "", False
        same_page = bool(was) and str(was.get("url") or "").partition("#")[0] == str(s.obs.get("url") or "").partition("#")[0]
        origin = urlsplit(str(s.obs.get("url") or "")).netloc.lower()
        before, s.shown = s.shown, told.view(s.obs, whole=whole, look=look, skip_chrome=None if (whole or same_page) else s.seen_chrome, result=result)
        shown_ids = {int(m) for m in re.findall(r"(?m)^\[(\d+)\] ", s.shown)}
        s.seen_chrome.update(
            (origin, e["role"], _low(e.get("name")), str(e.get("href") or ""), _low(e.get("near")))
            for e in s.obs.get("els") or []
            if e.get("chrome") and e["role"] == "link" and e.get("i") in shown_ids
        )
        page = ("" if whole else what_changed(before, s.shown)) or s.shown
        out = {"ok": ok, "status": status, "session_id": s.sid, "page": hide_in_addresses(page + (told.fresh_lines(was, s.obs, page) if was and not whole else ""), s.trace.hide)}
        if why := turned_away(s.obs, s.tab.status()):
            out["note"] = why
        return out

    def _get(self, sid: str) -> _Session | None:
        self._sweep()
        with self._lock:
            s = self._sessions.get(sid)
        if s is not None:
            s.touched = time.monotonic()
        return s

    def _end(self, s: _Session, failure: str | None) -> None:
        with self._lock:
            self._sessions.pop(s.sid, None)
        if failure:
            s.trace.failure = s.trace.failure or failure
            s.trace.outcome = s.trace.outcome or "failed"
            s.trace.sent = list(s.tab.sent)
            self.runner._save_trace(s.trace.to_dict())
        self._shut(s.tab, s.web)

    def _sweep(self) -> None:
        now = time.monotonic()
        with self._lock:
            stale = [s for s in self._sessions.values() if now - s.touched > (READ_S if s.trace.mode == "ahead" and not s.history else IDLE_S)]
        for s in stale:
            s.trace.failure = s.trace.failure or "timeout"
            self._end(s, "timeout")

    @staticmethod
    def _shut(tab: Tab | None, web: Web) -> None:
        if tab is not None:
            if getattr(web, "login", None) is not None and not getattr(web, "spoiled", False):  # else nothing of it is kept
                sessions.refresh(web.login, tab)
            try:
                tab.close()
            except Exception:  # noqa: BLE001
                pass
        try:
            web.close()
        except Exception:  # noqa: BLE001
            pass

    def _result(self, s: _Session, status: str, source: str, *, answer: Any, evidence: list, reused: bool = False,
                learned: bool = False, skill_id: str | None = None, record_run: bool = True) -> dict[str, Any]:
        from compass.engine import CompassResult

        s.trace.sent = list(s.tab.sent) if s.tab is not None else []
        evidence = [replace(e, url=hide_in_addresses(e.url, s.trace.hide)) for e in evidence]
        trace = s.trace.to_dict()
        res = CompassResult(status=status, answer=answer, source=source, reused=reused, learned=learned,
                            skill_id=skill_id, reason=None, evidence=evidence, elapsed_s=max(time.monotonic() - s.started, trace.get("elapsed_s") or 0.0), model_calls=0, usd=0.0,
                            metadata={"kind": "action", "trace": trace, **({"data": s.tab.table} if status == "verified" and
                                                                                   s.tab is not None and s.tab.table is not None else {})})
        if record_run:
            self.runner._save_trace(trace)
            self.eng._record(s.site, res)
        if status == "verified" and s.web.pictures:
            folder = self.runner.download_dir
            res.metadata.update(self.runner._photo(s.tab, Path(folder) / f"{re.sub(r'[^a-z0-9.-]', '_', s.site)}.png") if folder else
                                {"picture_error": "this server keeps no files; start it with --downloads DIR"})
        out = res.to_dict()
        if not record_run:
            out["_deferred_record"] = (s.site, res, trace)
        out["steps"] = [{k: x.get(k) for k in ("verb", "value", "check", "ms")} | {"target": (x.get("target") or {}).get("name")}
                        for x in trace.get("steps") or []]
        return out
