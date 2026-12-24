"""A task in other words, matched to a saved route without a model, or not at all.

The words left of the task once its names and numbers are taken out must be the words of the saved task, the fact it reports in
the same order, and nothing may be over: a word nobody knows ("refurbished", "not", "twice") may make it another task, and the
router is asked then. What a value is, is only sure where it is written as a name or a number is: capitals and digits.
"""
from __future__ import annotations

import re
from typing import Any

from compass.act_agent import _LITTLE, _PLAINLY, _alike, _stem, asks_other, asks_two, says, which, without_site
from compass.actions import _ASKS, _URL_IN_TEXT, says_fixed
from compass.fields import kind_of
from compass.guards import only_reads

_GAP = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]{0,39})\}")
# Words that ask for nothing by themselves. Never a noun that could be the fact ("value", "name", "number", "list", "record").
_PLAIN = (_PLAINLY | _LITTLE | frozenset("go type its their his her it they he she him them i my me say said see visit please using has have had is are was were did".split())) - frozenset(
    "value result answer named called number up down out".split())
_ANY_THING = frozenset("item product thing called".split())  # right before a name they say nothing of it
_AUX = frozenset("is are was were has have had does did do be been gives give lists list shows show says say belongs".split())
_ME = frozenset("i i'm i'd i've i'll i\u2019m i\u2019d i\u2019ve i\u2019ll".split())
_IT = frozenset("it they he she him them".split())
_BEFORE_THING = frozenset("of for in on at to from about by with called named the a an".split())  # "the genre of X": which thing, not who does what
_IN_NAMES = frozenset("of the de van der den la le du von da di del al".split())
_GOES_ON = frozenset("and in on at from is was are were has have does did according".split())  # after a name that is complete
_NOT_BEFORE = frozenset("my your our me you and or to not".split())  # may be the first word of a name in small letters
_ENTRY = r"(?:page|profile|entry|site|website|lists?|table|catalogue|catalog|database|converter|calculator|tool|search|search box)"
# where to look, which says nothing of what is asked: "on its page", "with the converter", "in the list"
_WHERE = re.compile(rf"\b(?:on|from|in|at|with|using|use|via|open|see|check|and) (?:its|the|their|his|her|that|this) (?:own )?{_ENTRY}(?: for| of| about| to(?= find| get| work))?\b(?! (?:of|number|price|size|name))|"
                    r"\b(?:that |which )?(?:its|the|their|his|her) page (?:gives|shows|lists|says|has)\b|\b(?:listed|shown|given|stated)(?: (?:there|here|for (?:it|them|him|her)))?\b|"
                    r"\b(?:its |the |their |his |her )?(?:page about|page of|page for|page|(?:entry|profile) (?:about|of|for))\b")
_SAME = [(re.compile(a), b) for a, b in (  # other words for the same
    (r"\blook(?:ing)? (?:it |them )?up\b", "find"), (r"\bnamed\b", "called"), (r"\bwho(?: has| had)? (?:wrote|written)\b", "the author of"),
    (r"\bwhen (was|were|is|are|did|does|do)\b", r"the date \1"), (r"\bwhere (?:was|were) (?=[^,.;:?!]*\bborn\b)", "the place was "),
    (r"\bborn\b", "birth"), (r"\b(?:died|die|dies)\b", "death"), (r"\bat what\b", "what"), (r"(?<=\w{4}at)(?:ion|ed)\b", ""))]


def _plain(text: str) -> str:
    text = re.sub(r"(?<=\w)['\u2019]s\b", " its ", _URL_IN_TEXT.sub(" ", text).casefold())
    for rx, word in _SAME:
        text = rx.sub(word, text)
    return re.sub(r"\s+", " ", _WHERE.sub(" ", re.sub(r"\s+", " ", _alike(text))))


def _bones(text: str, own: frozenset[str] = frozenset()) -> list[str]:
    """The words of a text that ask for something, in order, with "*" where the thing itself does something or has it done ("which team
    {team} beat"). ``own``: what kind of thing it is ("the poet was born"), which stands for the thing."""
    words = re.findall(r"\*|[^\W_]+(?:-[^\W_]+)*|[,.;:?!]", _GAP.sub(" * ", _plain(text)))
    out: list[str] = []
    for i, w in enumerate(words):
        before = words[i - 1] if i else ""
        after = next((x for x in words[i + 1:] if x not in ("a", "an", "the")), "")
        if w == "*" or w in _IT or before in ("the", "this", "that") and _stem(w) in own:  # never "which team"
            passive = after in ("is", "was", "are", "were", "birth", "death") or before in ("is", "was", "are", "were")  # "it was formed", "they died", but "it beat"
            does = after and after not in ",.;:?!" and after not in _PLAIN and not after.isdigit()
            done = before and before not in _BEFORE_THING | _PLAIN and re.match(r"\w", before) and after not in _AUX
            if not passive and (does or done):
                out.append("*")
        elif re.match(r"\w", w) and w not in _PLAIN and w.removesuffix("s") not in _PLAIN and not (after == "*" and w in _ANY_THING):
            out.append("-".join(_stem(x) for x in w.split("-")))
        elif w in ",.;:?!" and out and out[-1] != "|":
            out.append("|")
    return out


def _fact(said: str) -> str:
    """What a saved task reports: what follows its last "tell me", or all of it."""
    last = max(_ASKS.finditer(said.casefold()), key=lambda m: m.end(), default=None)
    return said[last.end():] if last and len(said) == len(said.casefold()) else said


def _asked(text: str) -> set[str]:
    return set(re.findall(r"\b(?:when|where|who|whom|whose|why|how|much|not|no|or|if|than|both|each|all|any)\b", _GAP.sub(" ", _plain(text))))


def _turns(text: str) -> set[tuple[str, str]]:
    """What goes to what: ("feet", "meter") of "12 feet to meters"."""
    plain = _GAP.sub(" ", _plain(text))
    return {(_stem(a), _stem(b)) for a, b in re.findall(r"([^\W\d_]+) (?:to|into|from|than|per) (?:an? |the )?([^\W\d_]+)", plain) if a not in _PLAIN and b not in _PLAIN}


def runs(text: str, said: str) -> list[tuple[int, int]] | None:
    """Where the names and numbers of a task are, or None when it is not clear where one begins or ends. ``said``: the saved task,
    whose own capitals ("IUCN status") are no names."""
    if re.search(r"[\"\u201c\u201d\u2018`{}]|(?<!\w)'|'(?!\w)", text):
        return None
    own = {w.strip(".,?!;:()") for w in _GAP.sub(" ", _URL_IN_TEXT.sub(" ", said)).split()}
    known = set(_bones(said))
    out: list[tuple[int, int]] = []
    first = -1  # a name that begins a sentence: "Encode Hello" may be one
    start, joined, link = True, False, None  # at the start of a sentence; right after a name; the little words since it
    for m in re.finditer(r"\S+", text):
        raw = m.group(0)
        lead = len(raw) - len(raw.lstrip("("))
        core = raw[lead:].rstrip(".,?!;:)")
        a, b = m.start() + lead, m.start() + lead + len(core)
        closed = len(raw) > lead + len(core)
        cap = re.search(r"\d", core) or core != core.lower()
        if not core or not cap or core.casefold() in _ME:
            word = core.casefold()
            link = link if joined and link is not None and word in _IN_NAMES and not closed and not lead else None
            joined = joined and link is not None
        elif start and not re.search(r"\d", core) and (core.casefold() in _PLAIN | {"use", "using"} or _stem(core.casefold()) in known):
            # "Find Dalmatian": the next word must not be part of a name with it
            nxt = re.match(r"\s+(\S+)", text[m.end():])
            if nxt and not closed and nxt[1] not in own and nxt[1] != nxt[1].lower():
                return None
            joined, link = False, None
        elif core in own:
            nxt = re.match(r"\s+(\S+)", text[m.end():])
            if (joined and not lead) or nxt and not closed and (re.search(r"\d", nxt[1]) or nxt[1] != nxt[1].lower()) and nxt[1].strip(".,?!;:()") not in own:
                return None  # "World Series 1988" may be one name
            joined, link = False, None
        else:
            if not re.fullmatch(r"[^\W_](?:[\w.,&/+\u2019'-]*[^\W_])?\+*", core) or re.search(r"['\u2019]s$", core):
                return None
            if joined and not lead:
                if first == len(out):
                    return None
                out[-1] = (out[-1][0], b)
            else:
                out.append((a, b))
                first = len(out) if start and not re.search(r"\d", core) else first
            joined, link = not closed, [] if not closed else None
        start = bool(re.search(r"[.?!:]\)?$", raw))
    return out


def _whole(text: str, a: int, b: int, known: set[str]) -> bool:
    """Is the value all of the name? Not when a word goes on after it that could be a part of it ("encode Hello you")."""
    after, before = re.match(r"\s*(\S+)", text[b:]), re.search(r"(\S+)\s*$", text[:a])
    nxt, was = after[1] if after else "?", before[1].casefold() if before else "the"
    word = nxt.casefold().strip(".,?!;:)")
    return (not nxt[0].isalpha() or word in _GOES_ON or _stem(_plain(word).strip()) in known) and was.strip("(") not in _NOT_BEFORE


def _beside(text: str, a: int, b: int) -> set[str]:
    """The nearest words that say something on each side of a value, not past a comma or an "and"."""
    got = set()
    for part in (re.split(r"[,;.?!]|\band\b", text[:a])[-1].split()[::-1], re.split(r"[,;.?!]|\band\b", text[b:])[0].split()):
        got |= set([_stem(w.casefold()) for w in part if re.fullmatch(r"[^\W\d_]+", w) and w.casefold() not in _PLAIN][:1])
    return got


def _named(skill: dict[str, Any], said: str, text: str, at: list[tuple[int, int]]) -> dict[str, str] | None:
    """Each name or number of the task under the gap it belongs in: by what it is, and two of a kind by the word beside them."""
    params = skill.get("params") or []
    if len(at) != len(params) or not params:
        return None
    kinds, values = skill.get("kinds") or {}, [text[a:b] for a, b in at]
    if any(n not in kinds or len(re.findall(rf"\{{{n}\}}", said)) != 1 for n in params) or len({v.casefold() for v in values}) != len(values):
        return None
    out: dict[str, str] = {}
    spots = {m.group(1): m.span() for m in _GAP.finditer(said)}
    for kind in {kinds[n] for n in params}:
        gaps, mine = [n for n in params if kinds[n] == kind], [i for i, v in enumerate(values) if kind_of(v) == kind]
        if len(gaps) != len(mine):
            return None
        if len(gaps) == 1:
            out[gaps[0]] = values[mine[0]]
            continue
        near = {n: _beside(said, *spots[n]) for n in gaps}
        have = {i: _beside(text, *at[i]) for i in mine}
        for i in mine:
            fit = [n for n in gaps if have[i] & (near[n] - set().union(*(near[o] for o in gaps if o != n)))]
            if len(fit) != 1 or fit[0] in out:
                return None
            out[fit[0]] = values[i]
    return out


def _is_site(word: str, own: str) -> bool:
    """"Tate" on tate.org.uk, "the museum" on metmuseum.org."""
    w = word.casefold()
    return w == own.split(".")[0] or len(w) > 5 and any(p.endswith(w) for p in own.split("."))


def values_for(skill: dict[str, Any], task: str, site: str = "") -> dict[str, str] | None:
    """The values of ``task`` for a saved route, when it asks for just what the route does. None in any doubt."""
    if skill.get("secret_params") or not only_reads(skill) or not says_fixed(skill, task):
        return None
    text = without_site(_URL_IN_TEXT.sub(" ", task), site)
    own = re.sub(r"^www\.|[.:][^.]*$", "", site.casefold())
    text = re.sub(r"(?:,? according to|\bon|\bfrom|\bat) (?:the )?(\w+)(?=[\s,.?!]*$)|\bthe (\w+)(?= gives\b)|\b(\w+)(?= gives\b)", lambda m: " the page " if _is_site(next(filter(None, m.groups())), own) else m[0], text)
    if any(values := _one(skill, said, text, site) for said in [skill["summary"], *(skill.get("aliases") or [])]):
        return values if all(v in task for v in values.values()) else None
    return None


def _one(skill: dict[str, Any], said: str, text: str, site: str) -> dict[str, str] | None:
    said = without_site(_URL_IN_TEXT.sub(" ", said), site)
    at = runs(text, said)
    known = set(_bones(said))
    values = _named(skill, said, text, at) if at and all(_whole(text, a, b, known) for a, b in at) else None
    if not values:
        return None
    asks = text
    for a, b in sorted(at or [], reverse=True):
        name = next(n for n, v in values.items() if v == text[a:b])
        asks = asks[:a] + "{" + name + "}" + asks[b:]
    own = frozenset(_stem(w) for n in values for w in re.findall(r"[a-z]{3,}", n.lower()))  # "the poet {poet}"
    fact, whole, mine = _fact(said), [x for x in _bones(said) if x not in "*|"], [x for x in _bones(asks) if x not in "*|"]
    bones = [x for x in _bones(fact, own) if x != "|"]
    want = " ".join(bones)
    if not [x for x in bones if x != "*"] or f" {want} " not in f" {' '.join(_bones(asks, own))} ":
        return None  # it reports another fact, or puts it in a way that may mean another
    if set(mine) - set(whole) or {x for x in whole if x not in mine} - own - {"exactly", "exact", "call"}:
        return None
    if _asked(asks) != _asked(said) or _turns(asks) != _turns(said) or which(text, values) != which(said, {}) or asks_other(text, said, values) or asks_two(asks, frozenset(says(said, {}))):
        return None
    return values
