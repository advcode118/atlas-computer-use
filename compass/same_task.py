"""Do two tasks ask for the very same thing? Only then may a saved route's answer stand as this task's answer without a model.

Nothing here knows which words are dangerous. The words of both must be the same, in the same order, once those are gone that ask for
nothing wherever they stand (articles, "please") or where they stand (the "find" that opens a sentence, but not the one of "find depth";
the "open" of "open its page", but not of "open price"). A word nobody thought of stays, and makes it another task.
"""
from __future__ import annotations

import re

_URL = re.compile(r"(?:\b(?:go to|open|visit|on|at|from|in|via|using|according to)\s+)?https?://\S+?(?=[,.;:!?)]*(?:\s|$))", re.I)
_GAP = r"\{\w+\}"
_END = r"(?=\s*(?:[,.;:!?]|$|(?:and|then)\b))"
_WHOSE = r"(?:the|its|his|her|their|that|this)"
_PAGE = r"(?:own\s+)?(?:page|site|website|web page|home ?page|start page)"
# where to look, only where the words end there: "on its page,", and never "on the page 3" or "on the site area"
_WHERE = [(re.compile(a), b) for a, b in (
    (rf"\b(?:on|from|in|at|via|using|with)\s+{_WHOSE}\s+{_PAGE}{_END}", " "),
    (rf"\b(?:open|go to|visit|see)\s+{_WHOSE}\s+{_PAGE}{_END}", " "),
    (rf"\b(?:open|go to|visit|see)\s+{_WHOSE}\s+{_PAGE}\s+(?:of|for|about)\s+(?=(?:the\s+)?(?:\w+\s+)?{_GAP})", "find "))]
_ASKING = re.compile(r"(^|[,.;:!?]|\band|\bthen)\s*(?:(?:please|(?:can|could|would|will) you|i (?:want|need|would like|'d like) (?:you )?to(?: know)?)\s+)+")
# the same, written another way
_SPELT = [(re.compile(rf"\b(?:{a})\b"), b) for a, b in (("how many", "number of"), ("max|highest", "maximum"), ("min|lowest", "minimum"), ("avg", "average"),
                                                        ("colour", "color"), ("licence", "license"), ("e-mail", "email"), ("what's", "what is"))]
_VERBS = frozenset("find tell give get look determine identify calculate compute provide".split())  # what opens a request
_VERBS_THAT_ARE_MORE = frozenset("report open show search return check read see view use select choose click press enter work go list state".split())  # "return fare", "list price"
_HERS = frozenset("the a an its his her their me what which how when where who whose for up out to it that".split())  # what follows such a verb, not such a noun
_BE = frozenset("is are was were".split())


def words(task: str, values: dict[str, str], site: str = "", named: frozenset[str] = frozenset()) -> list[str]:
    """What a task says, in order, with {name} for each of its values. ``named``: the values that both sides call the same, of which
    "the plugin" in "the plugin {plugin}" says nothing more."""
    from compass.act_agent import without_site
    text = without_site(_URL.sub(" ", task), site)
    for n, v in sorted(((n, str(v)) for n, v in values.items() if str(v).strip()), key=lambda x: -len(x[1])):
        text = re.sub(rf"(?<![^\W_])(?<!\{{){re.escape(v)}(?![^\W_]|\}})", "{" + n + "}", text, flags=re.I)
    text = re.sub(r"\s+", " ", text.casefold().replace("\u2019", "'")).strip()
    text = re.sub(r"\b(?:on|at|from|in|via|using|with|to|according to)\s*(?=[,.;:!?]|$)", " ", text)  # what is left of "on https://..."
    for n in named:
        text = re.sub(rf"\b(?:(?:for |with |whose )?(?:the )?{re.escape(n.casefold())} (?:is |was |of )|{re.escape(n.casefold())} )(?=\{{{re.escape(n.casefold())}\}})", "", text)
    for rx, to in [*_SPELT, *_WHERE]:
        text = rx.sub(to, text)
    text = _ASKING.sub(r"\1 ", text)
    gaps = re.findall(_GAP, text)
    if len(gaps) == 1:  # one thing: "find {x} and tell me what it weighs" is about it, and so is its "it"
        one = gaps[0]
        rest = re.sub(rf"^\W*(?:find|open|look up|search for) (?:the )?{re.escape(one)}\s*(?:[,.;]\s*(?:and |then )*|and |then )(?=\S)", "", text)
        if rest != text:
            text = re.sub(r"\b(?:it|he|she|they|him|them)\b(?! up\b)", one, rest)
        text = re.sub(rf"(?:\bdoes |\bdo )?(?:the )?{re.escape(one)} belongs?(?: to)?\b", f"of {one}", text)
        text = re.sub(rf"\b(?:of|for|about) (?:the )?{re.escape(one)}(?=\s*(?:[,.;:!?]|$|and\b))|(?:the )?{re.escape(one)}'s\b", " ", text)
    text = re.sub(r"\b(?:what |which )([a-z]+) (?:a|an|the) ([a-z]+) has\b", r"\2 \1", text)  # "what volume a box has"
    text = re.sub(rf"\b(?:for|with|whose) (?=[a-z]+ (?:is |of )?{_GAP})", " ", text)  # "for length {a}", "whose length is {a}"
    text = re.sub(rf"\b(?:is|are|was|were) ({_GAP}) (?=[a-z]+(?:ed|en|wn|ght|lt|ld|de|rn|un)\b)", r"\1 is ", text)  # "when was {x} built", "when {x} was built"
    text = re.sub(rf"\b(?:is|was|of) (?={_GAP})", " ", text)
    raw = re.findall(rf"{_GAP}|'s\b|[^\W_]+(?:[-'][^\W_]+)*|[$\u20ac\u00a3\u00a5%\u00b0]|[,.;:!?]", text)
    out: list[str] = []
    begins, spoke = True, False  # at the start of a sentence; right after the verb that opens it
    for i, w in enumerate(raw):
        nxt, last = raw[i + 1] if i + 1 < len(raw) else "", raw[i - 1] if i else ""
        if re.fullmatch(r"[,.;:!?]", w):
            begins, spoke = True, False
            continue
        if begins and w in ("and", "then"):
            continue
        joined, asks = last in ("and", "then"), nxt in _HERS or nxt.startswith("{")
        if (begins or joined) and (w in _VERBS and (asks or not joined) or w in _VERBS_THAT_ARE_MORE and asks):
            begins, spoke = False, True
            continue
        if spoke and (w in ("me", "for", "up", "out") or w == "it" and nxt == "up"):
            continue  # "look it up", "search for"
        opens, begins, spoke = begins or spoke, False, False
        if w in ("what", "which") or w in _BE and (opens or last in ("what", "which") or not nxt or re.fullmatch(r"[,.;:!?]", nxt)):
            continue
        if w in ("a", "an", "the", "its", "his", "their", "then", "and", "do", "does", "did") or w == "her" and re.match(r"\w", nxt) or (
                w in ("called", "named", "for", "in", "on", "at", "about") and (nxt.startswith("{") or nxt in ("a", "an", "the") and raw[i + 2:i + 3] and raw[i + 2].startswith("{"))):
            continue
        out.append("is" if w in _BE else w)
    return out


def _with_gaps(said: str, values: dict[str, str]) -> str:
    """"2 adults and 2 children": two values that were alike left no gaps when the route was saved, but each stands beside its own name."""
    for n in values:
        if "{" + n + "}" not in said and len(re.findall(number := rf"(?<![\w.,$\u20ac\u00a3\u00a5])\d+ (?={re.escape(n)}\b)", said)) == 1:
            said = re.sub(number, "{" + n + "} ", said)
    return said


def surely_same(task: str, said: str, values: dict[str, str], site: str = "", named: frozenset[str] = frozenset()) -> bool:
    """``said``: the saved wording with its gaps; ``values``: the values of ``task`` under the names of those gaps, ``named`` those the
    client calls just so too."""
    gaps = lambda t: set(re.findall(_GAP, t))  # noqa: E731
    said = _with_gaps(said, values)
    if gaps(said) != {"{" + n + "}" for n in values}:
        return False
    mine = words(task, values, site, named)
    return bool([w for w in mine if w[0] != "{"]) and mine == words(said, {}, site, named)


_SAY_LITTLE = frozenset("in of for on at it".split())


def hides_other(task: str, said: str, values: dict[str, str], site: str = "", named: frozenset[str] = frozenset()) -> bool:
    """Is one task more than the other in other words? Yes when a small word of one is not in the other ("sold to", "sold by", "was sold"),
    when a word stands right beside a shared one and the other task has none like it ("old price", "return fare"), when one word is
    in another form ("rating", "ratings"), and when the shared
    words stand the other way round. Then the answer to the one is not even given as a likely one."""
    from compass.act_agent import _LITTLE, _PLAINLY, _stem
    small = (_PLAINLY | _LITTLE | {"is"}) - _SAY_LITTLE
    when = lambda t: re.sub(r"\b(?:in |on )?(?:which|what) (?:year|date|day)\b", "when", t, flags=re.I)  # noqa: E731
    a, b = words(when(task), values, site, named), words(when(_with_gaps(said, values)), {}, site, named)
    if (set(a) ^ set(b)) & small or (" number of " in f" {' '.join(a)} ") != (" number of " in f" {' '.join(b)} "):
        return True
    if {_stem(w) for w in set(a) - set(b)} & {_stem(w) for w in set(b) - set(a)} - {_stem(w) for n in values for w in re.findall(r"[a-z]+", n.lower())}:
        return True
    both = {w for w in set(a) & set(b) if w[0] != "{" and w not in _SAY_LITTLE}
    if [w for w in dict.fromkeys(a) if w in both] != [w for w in dict.fromkeys(b) if w in both]:
        return True
    gaps = re.findall(_GAP, _with_gaps(said, values))
    for asked, mine, other in ((True, a, b), (False, b, a)):
        has = {_stem(w) for w in other}
        for i, w in enumerate(mine):
            back = 2 if mine[i - 1:i] == ["of"] else 1  # "brands of laptops" are no laptops, "listed in stock" is more than listed
            on = 2 if mine[i + 1:i + 2] and mine[i + 1] in _SAY_LITTLE and mine[i + 1] != "of" else 1
            before, after = mine[max(i - back, 0):max(i - back + 1, 0)], mine[i + on:i + on + 1]
            if w in gaps and asked:  # "the Toaster used"; what stands before a thing may just be what to do with it, unless it is a value the route has no use for
                before = [n for n in before if n[0] == "{"]
            elif w not in both:
                continue
            if any(n not in _SAY_LITTLE and _stem(n) not in has and n not in gaps for n in before + after):
                return True
    return False
