"""Run a browser action task: saved route first (no model), then the model from wherever the page is, then Browser Use.

See ``compass.actions`` for what a step is and how it is checked.
"""
from __future__ import annotations

import contextlib
import contextvars
import functools
import hashlib
import inspect
import itertools
import json
import os
import re
import threading
import time
import unicodedata
from collections import Counter
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from urllib.parse import parse_qsl, unquote, unquote_plus, urlsplit
from typing import TYPE_CHECKING, Any, Callable

from atlas.compass.pageweb import BrowserStuck, NeedsApproval, PageError, Web, _needs_browser, acts_when_opened, commits_request, squash
from compass import again, choose, sessions, several
from compass.again import face as page_face
from compass.calendars import with_days
from compass.fields import A_DATE, as_said, dated, dates_in, in_boxes, kind_of, makes, moves, other_make, times_in
from compass import fields
from compass.actions import (
    as_typed,
    on_start,
    AMOUNT,
    ALL_VERBS,
    DISMISS,
    NO_TARGET,
    Gone,
    by_number,
    check_after,
    counted_fact,
    cuts_a_word,
    drop_text,
    _same_page,
    Tab,
    title_beside,
    typed_gaps,
    untracked,
    acting_params,
    asked_for,
    bad_transform,
    in_a_pair,
    inline_fact,
    labels_of,
    line_below,
    names_in,
    says_name,
    without_tokens,
    hide_in_addresses,
    names_it,
    numbered_link,
    numbered_page,
    other_question,
    own_page,
    own_part,
    part_of,
    likeliest,
    lines_around,
    lone_letter,
    pinned,
    value_in,
    Trace,
    _bounded,
    _decoded,
    _key,
    _low,
    _mask,
    _one_thing,
    _PARTS,
    _path_key,
    _path_matches,
    _scrub,
    _shown,
    _URL_IN_TEXT,
    chosen_by_task,
    excerpt,
    expected_line,
    fill_in,
    is_external,
    line_under,
    _NEWEST,
    COVERABLE,
    make_answer_spec,
    on_top,
    observed_change,
    not_opened,
    open_fields,
    open_words,
    out_of_place,
    also_called,
    card_under,
    place_under,
    read_card,
    read_answer,
    read_on,
    TEXT_CHARS,
    in_section,
    named_over,
    said_in_heads,
    section_of,
    render_observation,
    turned_away,
    route_skill,
    run_step,
    BROUGHT,
    listed_for_another,
    mirrored,
    is_title,
    names_page,
    no_such_part,
    said_aside,
    shows_other,
    whole_in,
    same_kind,
    same_step,
    same_place_asked,
    says_fixed,
    site_of,
    spans_for,
    task_words,
    telling_line,
    template_regex,
    short_in_name,
    templatize,
    whole_at,
    without_unit,
)
from compass.browser_use import FallbackOutcome, HandoffContext, run_browser_use_sync, validate_fallback_outcome
from compass.lists import NO_LIST
from compass.pieces import could_be
from compass.spend import AuthenticationError, BudgetExceeded, is_nebius, price_usd
from compass.store import goal_key, page_in
from compass.values import as_written, typed_values
from compass.verify import PageEvidence, check_safe_request
from compass.visual import VisualError, capture_visual_crop
from compass.guards import changes_something, only_reads

if TYPE_CHECKING:
    from compass.engine import Compass, CompassResult

ACT_SYSTEM = """You operate a web browser to complete the user's task on a live site. Each turn you see the page as it is now: numbered elements and the visible text. Reply with JSON only.

- `steps`: the next actions, in order, at most 6. Batch steps that stay on the same page (fill several fields, then click the button). A step that opens another page must be the last one. Verbs: click, double_click, right_click, fill (value = text to type; it replaces what is there; a date or time as the task writes it, also for a box or button that opens a calendar; a slider's number), choose (value = the option's label, in a select or in anything that opens a list; in a list that takes several, each further choose adds one), check, uncheck, press (value = a key such as Enter; el = the field, or -1), goto (value = a full address on this site; el = -1), hover (shows a menu or a note), scroll (el = -1 and value "down" or "up" for one screen, or value = text to bring into view; or el = an element to bring into view), back (el = -1), switch_tab (value = a tab number from TABS; el = -1), close_tab (el = -1), upload (el = a file input or the button that opens the file box; value = a file path given in the task), drag (el = what to drag; value = the number of the element to drop it on, or the exact visible text of the place), wait (value = seconds, at most 5; el = -1), click_at (LAST RESORT for `<canvas>`/visual widgets listed under VISUAL REGIONS when no numbered DOM control covers it; el = -1, value = "x,y" viewport coordinates inside the listed rect). keep (el = -1; when the task needs values from several pages: notes one that this page shows before you leave it; value = "name = the value as the page shows it", such as "price of Blue Tee = $18.50"; put the values it goes by in `params`), peek (el = -1; read-only parallel check of 2 to 10 same-site links shown now when you must compare or inspect several item pages: value = comma-separated element numbers, e.g. "12,13,14"; their excerpts appear on the next turn without leaving this page). A click that opens a new tab moves there by itself. Alerts and confirms are accepted; what they said shows as a "Dialog:" line.
- Use only element numbers shown now. Do exactly what the task asks and nothing else: never submit, buy, delete, post or change anything the task did not ask for. Use only credentials given in the task, or shown on the page for that purpose.
- `then` is one of: intermediate `steps` only (`{"steps":[...]}` when more turns remain and there is no `expect`/`last`/`params` to record yet); closing `steps` with `expect`, `answer`, `last`, and `params`; the result (`answer`/`table`/`worked`), only when the PAGE TEXT shown now proves the task is complete; or `impossible`.
- The result: `answer` is only the value the task asks you to report, as it appears on the page (e.g. "$18.50", "Welcome back, alice!"; never a sentence of your own), and `evidence` is the one whole line copied from PAGE TEXT that shows it. Instructions or examples printed on the page prove nothing. What a text box holds that you did not type is a line too (Box "Result": 42); `evidence` is that whole line, `answer` what the box holds. Picture "Blue Kettle": Sold out is what a picture, a symbol or a tooltip beside that name says; it is a line as well.
""" + several.HELP + """ When a table is asked for, `expect` stays "".
- `expect`: fill this in whenever your steps should finish the task: the line the page will then show that proves it. It is checked against the real page: right saves a turn, wrong costs nothing. If you know the result (a message, a price shown now), give the exact line and put the result in `answer`. If not, put {answer} where the unknown value goes, beside the words such a page shows with it ("Cart total: {answer}", "SKU {answer}"), and put a made-up example of its form in `answer` ("$0.00"). "" only when your steps do not finish the task or you cannot guess the words.
- `last`: true when nothing is left to do after your steps but read the result off the page they lead to (a search that opens the thing itself, a filter, a sum). Someone then reads it without you, so say it whenever it holds. false when you must still choose something on the next page.
- Something in PAGE TEXT that acts like a button but has no number: click with el = -1 and value = its exact text; when several places say it, add " @ " and a whole line from the same card or row ("Add to bag @ Blue Tee").
- `impossible`: a short reason when the task cannot be done here (a human check or captcha, credentials that were not given, the item does not exist).
- `params`: with the result, expect or last, (also with keep) every value copied verbatim from the task that a similar task would change (item names, search words, quantities, user names, passwords, form values), each as "snake_case_name=value". [] if none.
- `note`: under 15 words.

Examples of the closing fields:
- "choose Lyon and Turin, find trains and tell me the price of the 09:15 train": choose, choose, click "Find trains"; expect "" (the words beside the price are unknown), last true, params ["from=Lyon", "to=Turin", "train=09:15"].
- "add the Blue Tee to the cart and tell me the total": click "Add to cart" in its card; expect "Cart total: {answer}", answer "$0.00", last true, params ["product=Blue Tee"].
- "log in as kim with password sun9 and tell me the message": fill, fill, click "Log in"; expect "Welcome, kim!", answer "Welcome, kim!", last true, params ["user=kim", "password=sun9"].
- "search for Desk Lamp, open it and tell me its price": fill, click "Search"; expect "", last false (the lamp must still be opened from the list), params []."""

def _obj(**fields: dict[str, Any]) -> dict[str, Any]:
    return {"type": "object", "additionalProperties": False, "required": list(fields), "properties": fields}


_TEXT, _TEXTS = {"type": "string"}, {"type": "array", "items": {"type": "string"}}
_STEPS_SCHEMA = {"type": "array", "items": _obj(verb={"type": "string", "enum": [
    "click", "fill", "choose", "check", "uncheck", "press", "goto", "hover", "scroll", "back", "switch_tab", "close_tab", "upload", "drag",
    "wait", "click_at", "double_click", "right_click", "keep", "peek"]}, el={"type": "integer"}, value=_TEXT)}
# Every word of a reply takes time: intermediate steps omit empty expect/answer/last/params boilerplate.
# Each anyOf branch starts with a distinct first key for OpenAI Structured Outputs strict-mode compatibility.
ACT_SCHEMA = _obj(note=_TEXT, then={"anyOf": [
    _obj(steps=_STEPS_SCHEMA),
    _obj(expect=_TEXT, answer=_TEXT, last={"type": "boolean"}, params=_TEXTS, steps=_STEPS_SCHEMA),
    _obj(answer=_TEXT, evidence=_TEXT, params=_TEXTS),
    _obj(table=several.SCHEMA, evidence=_TEXT, params=_TEXTS),
    _obj(**several.WORKED, evidence=_TEXT, params=_TEXTS),
    _obj(impossible=_TEXT)]})

READ_SYSTEM = """You read the result of a browser task whose steps have just been done. You see the page's text as it is now. Reply with JSON only, on one line without spaces between its parts.

- `result`: only when PAGE TEXT proves that exactly this task is complete: the right page or thing, with every choice the task names. If anything is missing, still loading, or in doubt, null: someone will then look at the page itself.
- `answer`: only the value the task asks to report, as it appears on the page (e.g. "$18.50", "Welcome back, alice!"; never a sentence of your own).
- `evidence`: the one whole line copied from PAGE TEXT that shows it. Instructions or examples printed on the page prove nothing. A line like Box "Result": 42 is what a text box on the page holds. Picture "Blue Kettle": Sold out is what a picture, a symbol or a tooltip beside that name says; it is a line as well.
""" + several.HELP

READ_SCHEMA = _obj(result={"anyOf": [{"type": "null"}, _obj(answer=_TEXT, evidence=_TEXT), _obj(table=several.SCHEMA, evidence=_TEXT),
                                      _obj(**several.WORKED, evidence=_TEXT)]})
NO_VERDICT = ("the check of it came to no end. See that every box and setting of the page is as the task wants, also those that the page filled in "
              "itself, and that the answer follows from them.")
CHECK_SYSTEM = """Another model was given a browser task and has claimed an answer. Check that answer against what is shown: the TASK, what was DONE and NOTED, and the PAGE TEXT it was read from.
Go through what the task asks, part by part: the right thing (the winner, not the runner-up), the right row, column, date, unit and period, and for a count, rank, highest or lowest, every item in turn. ITS RANK, COUNTED, where given, is exact for the rows of that table: an answer that it speaks against is a fault.
What an earlier page showed is not shown to you: take what was done there as done, unless this page speaks against it. Different wording, formatting or units that say the same are no fault.
"(further down)" and "(more text below)" in PAGE TEXT are gaps. When a highest, lowest, rank or count is claimed and the list that shows it stands in PAGE TEXT with a gap, that is a fault: say that the list has to be sorted, filtered or read whole with `pick`. Not so where ITS RANK, COUNTED, tells the place that the task asks for: every row of the table was counted, also those in a gap. Then do not count again; see only that the table is the right one and has no further pages. A list that stood on an earlier page is no fault: it was read there.
`check`: that going-through, short. `fault`: what is wrong, in one sentence, or "" when nothing shown speaks against the answer."""
RULE_SYSTEM = """A browser task asks for something out of a list. Code read the whole list, compared every row exactly and chose by the RULE. Do not check its reading or comparing. Judge only whether that rule is what the TASK asks for:
the same order (highest or lowest), the same place ("the second highest" is only the one in place 2, never the first), the same number of things, the right column, and every other condition of the task either in the rule or already met by what was DONE, such as a filter that was set, or by the page itself.
More columns than asked for are no fault. `check`: that, short. `fault`: what is wrong with the rule, in one sentence, or "" when nothing is."""
CHECK_SCHEMA = _obj(check=_TEXT, fault=_TEXT)
CHECK_CHARS = 30_000  # of the page's text: a list that the other model saw with gaps is whole here
CHECK_S = 12.0  # half of them take less than 2 s, 9 of 10 less than 7 s
DEED_SYSTEM = """You are shown a browser task that a person gave. Do not do it: judge whether it asks that something be DONE, or only that something be found out.
Done is whatever lasts or reaches somebody: something put in a basket, ordered, paid, booked, reserved, sent, posted, written to somebody or to a chat bot, signed up or in for, subscribed, voted, rated, saved, uploaded, changed, cancelled or deleted. Also when that is only one part of the task, when it is asked for politely or as a wish ("I'd like two tickets", "one large pizza, please") or a question ("could you get me one?"), and when the answer exists only after doing it ("what booking number do I get?").
Found out is everything else: opening pages, searching, filtering, sorting, comparing, counting, and filling in a calculator or a search form to read what it shows. A question about deeds ("how do I cancel?", "how many were sold?") only finds out.
`asks_for`: "deed" or "answer". When you are not sure: "deed"."""
DEED_SCHEMA = _obj(asks_for={"type": "string", "enum": ["deed", "answer"]})
ONE_BY_ONE = ("The facts are all there: no more steps, give `worked` again now, with each single number that is added as an item of its own in `of` "
              "(a score of 4:3 is two items, \"4\" and \"3\") and the same lines in `evidence`")
MOST_REFUSALS = 4  # of one and the same answer, for the same reason
NOT_SO = "NOT DONE YET: a second look at your answer says: {} Look at PAGE TEXT again; give the answer that it proves, or go on."
ONWARD = re.compile(r"(?:go to )?(?:the )?next(?: page| \d+| results?)?|more results", re.I)
MOST_DOUBTS = 3  # answers of one run that a second look found wrong
TURN_S = 20.0  # a reply takes 3 to 5 s; past this it is asked for again
TABLE_S = 45.0  # one that writes out a list takes longer
SHORT_S = 8.0  # the same for the router and for reading a result: 98 of 100 of those take less than 6 s
_EXAMPLE = re.compile(r"\((?:(?:for )?example|for instance|e\.\s?g\.|eg|such as|(?:in the )?form(?:at)?)(?!\w)[^()]*\)", re.I)
ORDINALS = ("first", "second", "third", "fourth", "fifth", "sixth", "seventh", "eighth", "ninth", "tenth", "eleventh", "twelfth")
READ_CHARS = 8000  # of the page's text
COUNTS_S = 4.0  # and a number that runs up to its value, to get there
ANSWER_WAIT_S = 1.5  # how long a replay gives the page to show the answer after the last step

ROUTE_SYSTEM = """Decide whether ONE saved browser route does exactly the new task on the same site, with different values.
The new task may be worded in any other way: only what has to be done and what is reported count. `use` is a `route` only if you are sure of both: the route's steps, with the new values, do the task, and the same thing is reported. If several routes fit, take the first. `values`: one for every name in the `params` of that route, in their order, each copied verbatim from the new task.

A route without `params` in the list is never a `route`.

If no route does the whole task, `use` may be `like`: the route whose steps, or the first of them, lead furthest into the new task once some are changed. `steps`: one entry for each of its steps, in order, for as many as the new task needs. "" leaves a step as it is. Else the entry is the new text for what the step names or types, written as this site writes it ("Vitamin C (mg)" for "Zinc (mg)"); a step with a {gap} always needs one. "?" is for a thing that can only be told by looking at the page (the cheapest, one the task does not name), for a control `near` the name of another product, person or entry than this task's, and for a value to be noted. Stop before the first step that the new task does not need. `params`: every value copied verbatim from the new task that a similar task would change, each as "snake_case_name=value". `whole`: true only when these steps do everything the task asks, so that only the result is left to read. null if no route is like it.
Write the JSON on one line, without spaces between its parts."""

PICK_SYSTEM = """A saved browser route clicks the thing a task names. This time no name on the page matches it for certain. Say which of the numbered `choices` is that very thing.
A name that only goes on with details of the same thing (size, colour, equipment, the seller's wording), or writes it another way (surname first, an abbreviation), is that thing. Another model, version, edition, person or company is not. Use what stands beside each (`near`) and the rest of the task to tell equal names apart.
`el` is its number, or -1 when none is it or when two would fit equally well. Reply with JSON only."""

PICK_SCHEMA: dict[str, Any] = {"type": "object", "additionalProperties": False, "required": ["el"], "properties": {"el": {"type": "integer"}}}
PICKS = 100  # how many things a route remembers the link of

ROUTE_SCHEMA = _obj(use={"anyOf": [{"type": "null"}, _obj(route=_TEXT, values=_TEXTS), _obj(
    like=_TEXT, steps=_TEXTS, params=_TEXTS, whole={"type": "boolean"})]})

_GAP = re.compile(r"\{\w+(?::\w+)?\}")
_PARAM_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,39}$")


OPEN_TURNS = 2  # open models take smaller steps, at a second and a tenth of a cent each
STUCK_TURNS = 3  # this many turns in a row with nothing new on the page
NO_PROGRESS_LIMIT = 3  # repeating the exact same failing or no-op step this many times stops early
WAKE_S = 45.0  # how long a page that says it is still starting may take, waited for without the model
STILL_WAIT_S = 3.0  # bounded wait when a page is completely static with no loading/waking/ticking signals
_WAKING_RE = re.compile(
    r"\b(?:waking|starting|booting|loading|please wait|just a moment|initializing|preparing|spinning up|connecting|building|compiling)\b|\.{3}|\u2026",
    re.I,
)
ALIASES, ALIAS_WORDS = 12, 8  # other wordings kept with a route, and the longest value they may match
RELOAD_S = 8.0  # after this much of it, a page with an address of its own is opened once more, as a person would


A_FIRST = re.compile(r"\b(?:first|top|1st) (?:\w+ )?(?:results?|hits?|match|listing|item|product|entry) (?:for|when)\b|\b(?:first|top|1st) (?:\w+ )?still shown\b(?! for\b)|\bsearch\w*\b[^.?!]*\b(?:first|top|1st) (?:search )?(?:results?|hits?)\b", re.I)  # whatever that one is called


# "Nigel Short", "Pixel 9", "S24 Ultra": one of them may be called nearly so. Not "RFC 793" nor "orchid-42", which are one thing
A_FULL_NAME = re.compile(r"[^\W\d_]{2,}.*?[\W_][^\W\d_]{2,}|[a-z] \w*\d|\d\w* [^\W\d_]{2,}")


AN_ECHO = re.compile(r"\b(?:results?|search\w*|match\w*|found|showing|named|called|query)\b", re.I)


def _bare(s: Any) -> str:
    """"Troms\u00f8" as "tromso"."""
    s = _low(s).translate(str.maketrans({"\u00f8": "o", "\u0142": "l", "\u0111": "d", "\u00df": "ss", "\u00e6": "ae"}))
    return "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))


def _a_name(value: Any) -> bool:
    """Words, and not a day or an amount: those are written in too many ways to look for them in a row."""
    v = str(value or "")
    return bool(re.search(r"[^\W\d_]{3,}|[^\W\d_]{2,}\W+[^\W\d_]{2,}|[^\W\d_\u0000-\u024f]{2,}", v)) and not re.match(r"\W?\d", v) and not A_DATE.search(v) and not fields.when(v) and also_called(v) == [v]


def in_full(text: str, name: str) -> bool:
    """Does a line of the page give this person's name with more given names in it ("Edward Corringham Mannock")?"""
    first, _, last = squash(name).rpartition(" ")
    return bool(first) and bool(re.search(rf"(?<!\w){re.escape(first)}(?: [^\W\d_][\w.'\u2019-]*){{1,3}} {re.escape(last)}(?!\w)", text, re.I))


def _params_from(reply: dict[str, Any], task: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for p in reply.get("params") or []:
        name, value = str(p.get("name") or ""), str(p.get("value") or "")
        if _PARAM_NAME.match(name) and value and value in task and name not in out:
            out[name] = value
    return out


def _marks_for(lines: list[str], params: dict[str, str], secrets_: set[str], answers: list[str] | None = None) -> list[str]:
    """Lines a step made appear (or go), as the check will look for them: with the task's values as gaps (the
    results for another search), and also as they were seen, since a step may show the values whatever the task
    (a menu that lists every product). Either counts on a replay. A line holding a password is kept only with gaps.
    A line that holds the answer ("2024 = MMXXIV") holds another one next time: ``{*}`` stands for it, if enough of the
    line is left to know it by."""
    out: list[str] = []
    for x in lines:
        t = templatize(x, params)
        out.append(t)
        if t != x and not any(v and v in x for v in secrets_):
            out.append(x)
        pre, hit, post = next((t.partition(a) for a in answers or [] if len(a) > 1 and a in t), (t, "", ""))
        if hit and "{*}" not in t and (_GAP.search(pre + post) or len(re.findall(r"[^\W\d_]", pre + post)) > 2):
            out.append(pre + "{*}" + post)
    return list(dict.fromkeys(out))


_NEITHER = re.compile(r"\b(?:without|no|not|omit(?:ting)?|exclud(?:e|ing)|leav(?:e|ing) out)(?: (?:the|an?|any))?(?: (?:units?|symbols?|signs?|commas?|points?|spaces?|currency|percent(?:age)?|uncertaint(?:y|ies)|brackets|footnotes?|"
                      r"thousands?|separators?|punctuation|prefix(?:es)?|suffix(?:es)?|[^\w\s,.;]+)){1,3},? or\b", re.I)  # "no commas or units" leaves nothing to choose


def straight_there(steps: list[dict], start_url: str) -> list[dict]:
    """Leave out a search that came to nothing: when the model then went to an address made of the same values, that
    address is all the route needs. Only typing, waiting and closing banners before it may go, and nothing that sent."""
    at = next((i for i, s in reversed(list(enumerate(steps))) if s["verb"] == "goto" and "{" in str(s.get("value") or "")), 0)
    before, gaps = steps[:at], lambda x: set(re.findall(r"\{(\w+)", json.dumps(x)))  # noqa: E731
    if not at or site_of(str(steps[at]["value"])) != site_of(start_url) or any(  # what was typed as plain words (a postcode) may have set something
            s["verb"] == "fill" and "{" not in str(s.get("value") or "") for s in before) or any(
            s.get("sends") or s.get("commits") or (s.get("target") or {}).get("type") == "password" or not (
                s["verb"] in ("fill", "press", "wait", "scroll", "hover")
                or DISMISS.search(str((s.get("target") or {}).get("name") or ""))
                or s["verb"] == "click" and not s.get("after") and re.search(r"\b(?:search|find|look ?up|go)\b", str((s.get("target") or {}).get("name") or ""), re.I))
            for s in before) or not gaps([s.get("value") for s in before]) <= gaps(steps[at]["value"]):
        return steps
    return [{**steps[at], "before": ""}, *steps[at + 1:]]


# What a site says when it shows something else than what was asked for.
NO_RESULT = re.compile(r"\bno (?:exact |matching |search )?(?:results?|match(?:es)?|items?|products?|entries|records?)\b(?! (?:in|to|for (?:its|his|her|their|the))\b)(?<!has no items)|"
                       r"\bno [\w'\u2019 -]{1,30} (?:was |were )?found\b|(?<![\d.,])0 (?:results?|matches|(?:items?|products?) found)\b|\bnothing (?:was )?(?:found|matched)\b|"
                       r"\bdid(?: not|n['\u2019]t) match any\b|\bdo(?:es)?(?: not|n['\u2019]t) exist\b|\bdid you mean\b|\bshowing results for\b|"
                       r"\b(?:we|sorry,?) could(?: not|n['\u2019]t) find\b|\bpage (?:was )?not found\b", re.I)


def found_none(text: str) -> bool:
    """Does the page say that there is no such thing? A report says "no change was found" somewhere in a long paragraph: that is no message."""
    return any(len(x) <= 300 or not re.match(r"no .* found$", m[0], re.I) for x in text.split("\n") for m in NO_RESULT.finditer(x))


def says_number(text: str, value: str) -> bool:
    """Does the page say the number of a code or id ("2616" of "RFC 2616")? One of two digits may stand anywhere."""
    n = _PARTS["digits"](str(value))
    return len(n) > 2 and re.search(rf"(?<!\d){n}(?!\d)", re.sub(r"(?<=\d),(?=\d{{3}})", "", text)) is not None


def by_model(spec: dict) -> bool:
    """Does a model have to choose or read the facts of this saved answer itself?"""
    return spec.get("kind") == "several" and not spec.get("cells") and not spec.get("list")


def same_text(text: str) -> str:
    return hashlib.sha256(squash(text).encode()).hexdigest()[:16]


A_BEST = re.compile(r"\b(?:cheapest|dearest|priciest|lowest|highest|smallest|largest|biggest|longest|shortest|tallest|hottest|coldest|warmest|coolest|wettest|driest|sunniest|windiest|busiest|fastest|slowest|richest|poorest|strongest|weakest|heaviest|lightest|deepest|steepest|oldest|youngest|(?<!at )(?:most|least) (?!recent)\w+|min(?:imum)?|max(?:imum)?)\b", re.I)
# Exclude ordinary words ending in -est locally: "lowest interest" is still a pick.
A_PICK = re.compile(
    r"\b(?:most|least|best|worst|top|max(?:imum)?|min(?:imum)?|runner-up|ranked|(?!(?:interest|request|forest|harvest|digest|contest|invest|suggest|(?:north|south)-?west)\b)\w{3,}est|"
    r"(?<!the )(?!(?:oth|rath)er\b)\w+er\b[^.?]* than)\b", re.I)


def without_examples(task: str) -> str:
    """The task without what it gives in brackets as an example of the form: "(for example, 15 April 1707)" is no date it asks about."""
    return _EXAMPLE.sub(" ", task)


def best_by_place(skill: dict, again: bool = False) -> bool:
    """Was "the cheapest" learned as, say, the second one of a list that nothing put in order? Elsewhere it is another one. The first
    one may well stand first because the list is in that order. ``again``: the same question later: then only steps that put it in order count."""
    spec = skill.get("answer") or {}
    el = spec.get("el") or {}
    of = {_low(x) for x in A_BEST.findall(str(skill.get("summary") or ""))}
    column = bool(of) and of <= {_low(x) for x in A_BEST.findall(str(el.get("col") or ""))}  # "the highest temperature in {city}" was in the row of July there
    ways = [[s.get("value"), (s.get("target") or {}).get("name"), (s.get("after") or {}).get("url")] for s in skill["steps"]]
    if not of or not column and A_BEST.search(" ".join(str(spec.get(k) or "") for k in ("pre", "post", "above", "under", "around"))):  # "Lowest price: $100"
        return False
    if again:
        return not el.get("asked") and not re.search(r"(?<![a-z])(?:sort|rank|order(?:ed)?(?=[ _-]?by|=(?!\d))|(?:low|high|cheap)est(?![a-z])|(?:low|high)\W+(?:to\W+)?(?:low|high)(?![a-z])|(?:a|de)sc(?:ending)?(?![a-z]))", json.dumps([ways, urlsplit(skill["start_url"]).query]), re.I)
    return bool(any(int(n) > 0 for n in re.findall(r"(?:^|[ >])(?:li|tr|article|section|div|a)\b[^ >]*:nth-child\((\d+)\)", str(el.get("sel") or "")))
                and not (el.get("label") and (el.get("asked") is not False or str((spec.get("beside") or {}).get("rel")).startswith("td"))) and not el.get("lead")  # "Jul 27.3", where no month was asked for
                and not re.search(r"sort|order|rank|low|high|cheap|price|asc\b|desc\b", json.dumps(ways + [skill["start_url"]]), re.I))


def _norm_page(url: str) -> str:
    p = urlsplit(url or "")
    return "/" + p.path.strip("/") + ("?" + p.query if p.query else "")


def _page_skel(url: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    p = urlsplit(url or "")
    segs = tuple(re.sub(r"\d+", "#", _GAP.sub("{*}", s)) for s in p.path.split("/") if s)
    return segs, tuple(sorted({k for k, _ in parse_qsl(p.query, keep_blank_values=True)}))


def _same_dir(u1: str, u2: str) -> bool:
    (s1, q1), (s2, q2) = _page_skel(u1), _page_skel(u2)
    return q1 == q2 and len(s1) == len(s2) >= 2 and (s1[:-1] == s2[:-1] or len(s1) >= 3 and s1[0] == s2[0] and s1[-1] == s2[-1])


def compared_pages(skill: dict) -> bool:
    """Did the run note a fact with ``keep`` that the saved answer ignores, or inspect another page of the same kind as an
    answer page that was not part of the answer and not needed to reach it (skipped by a backtrack, a direct jump between
    same-kind pages, or a fresh search)? Such a route chose a winner once and would replay the wrong one when values change."""
    ans = skill.get("answer") or {}
    if ans.get("kind") == "several" and not ans.get("cells") and not ans.get("list"):
        return False  # replay always hands off to the model to read
    steps = skill.get("steps") or []
    cur = _norm_page(str(skill.get("start_url") or ""))
    visits: list[tuple[str, int]] = [(cur, -1)]
    keep_pages: list[str] = []

    def moved(to: str, i: int) -> None:  # by step ``i``. A form that writes each box into its address is still the same page
        nonlocal cur
        if to == cur:
            return
        if i >= 0 and steps[i].get("verb") in ("fill", "choose", "check", "uncheck") and to.split("?")[0] == cur.split("?")[0]:
            visits.pop()
        cur = to
        visits.append((cur, i))
    for i, st in enumerate(steps):
        if st.get("before"):
            moved(_norm_page(str(st["before"])), i - 1)
        if st.get("verb") == "keep":
            keep_pages.append(cur)
        elif aft := (st.get("after") or {}).get("url"):
            moved(_norm_page(str(aft)), i)
    used_keeps: set[int] = set()
    used_pages: set[str] = set()
    if ans.get("kind") == "several" and ans.get("cells"):
        reads_final = False
        for row in ans["cells"]:
            for cell in row:
                if isinstance(cell, dict) and isinstance(cell.get("kept"), int):
                    used_keeps.add(cell["kept"])
                    if 0 <= cell["kept"] < len(keep_pages):
                        used_pages.add(keep_pages[cell["kept"]])
                elif isinstance(cell, dict) and "fact" in cell:
                    reads_final = True
        if reads_final or not used_pages:
            used_pages.add(visits[-1][0])
    else:
        used_pages.add(visits[-1][0])
    if len(used_keeps) < len(keep_pages):
        return True
    urls = [u for u, _ in visits]
    skels = [_page_skel(u) for u in urls]
    last_used = max(i for i, u in enumerate(urls) if u in used_pages)
    for j, (q, enter_i) in enumerate(visits):
        if q in used_pages:
            continue
        q_skel = skels[j]
        for a in used_pages:
            same_skel = q_skel == _page_skel(a)
            if not (same_skel or _same_dir(q, a)):
                continue
            if j > last_used:
                return True
            before_u, after_u = set(urls[:j]), set(urls[j + 1 : last_used + 1])
            before_s, after_s = set(skels[:j]) - {q_skel}, set(skels[j + 1 : last_used + 1]) - {q_skel}
            if (before_u & after_u) or (before_s & after_s):
                return True
            nxt_u, exit_i = visits[j + 1]
            if _page_skel(nxt_u) == q_skel or 0 <= exit_i < len(steps) and steps[exit_i].get("verb") == "goto" and _same_dir(q, nxt_u):
                return True
            if same_skel and any(s.get("verb") == "fill" for s in steps[enter_i + 1 : exit_i + 1]):
                return True
    return False


def called_like(name: str, box: str) -> bool:
    """Does a box go by the name a value was given: "children" and "Number of children", "price" and "Car price ($)"?"""
    a, b = (re.findall(r"[a-z]{3,}", re.sub(r"([a-z])([A-Z])", r"\1 \2", str(x)).lower()) for x in (name, box))
    return any(x[:4] == y[:4] and (x.startswith(y) or y.startswith(x) or len(x) > 4 < len(y)) for x in a for y in b)


def _param_for(value: str, params: dict[str, str], *, password: bool, used: set[str], box: str = "", alike: list | None = None) -> str | None:
    """Which parameter a typed value is. Two can share a value (user name "user", password "user"; two adults and two children): a
    password box takes the one named like a password, a box the one it is named like, and one not used yet goes before one that was.
    Those that nothing tells apart are put in ``alike``."""
    names = [n for n, v in params.items() if v == value]
    if len(names) < 2:
        return names[0] if names else None
    def rank(n: str) -> tuple:
        pw = bool(re.search(r"pass|pwd|secret", n, re.I))
        return (pw != password, not called_like(n, box))
    names.sort(key=lambda n: (*rank(n), n in used))
    same = [n for n in names if rank(n) == rank(names[0])]
    if alike is not None and len(same) > 1:
        alike.append(same)
    return names[0]


def _searches(row: dict) -> bool:
    """Is the box of this step one to search with? What is typed in any other may change what its page says, even when it is not sent."""
    box = row.get("target") or {}
    return box.get("type") == "search" or box.get("role") == "searchbox" or bool(
        re.search(r"(?i)search|find|look ?up|suche|recherch|busca|buscar|cerca|zoek|s\u00f8g|s\u00f6k", f"{box.get('name') or ''}"))


def _words(text: str) -> set[str]:
    return set(re.findall(r"[^\W_]+", unquote_plus(text).lower()))


def _shares(name: str, value: str, line: str) -> int:
    """How many words of a note's ``name``, its value and numbers left out, stand in ``line``."""
    return sum(len(w) > 2 and not w.isdigit() and whole_at(w, line) >= 0 and not cuts_a_word(w, line) for w in _words(name) - _words(value))


def _planned(done: list[str], asked: list[tuple[dict, str]]) -> int:
    """How many of the steps ``asked`` for were done, one for each; 0 when it was something else. One turn notes all there is to note on a page."""
    kinds = [[v if v in ("fill", "keep", "scroll", "wait", "hover") else "click" for v in vs] for vs in (done, [s["verb"] for s, _ in asked])]
    if done and set(done) == {"keep"}:
        return len(list(itertools.takewhile(lambda v: v == "keep", kinds[1])))
    return len(done) if kinds[0] == kinds[1][:len(done)] else 0


def _forms_own(step: dict, before: dict) -> bool:
    """Is it the button of the search box that the step before filled in? What stands beside it is a suggestion."""
    return (step.get("target") or {}).get("type") == "submit" and (before.get("target") or {}).get("type") == "search"


def _beside(step: dict, before: dict) -> str:
    """What stood beside a button or a box: which thing it was for."""
    near = str((step.get("target") or {}).get("near") or "")
    return f' near "{near[:40]}"' if near and step["target"].get("role") in ("button", "textbox", "spinbutton", "combobox", "checkbox", "radio") and not _forms_own(step, before) else ""


def _did(step: dict, url: str, after: dict) -> str:
    """A step that was done, for the model that did it. An arrow in a tree has no name: what stood beside it, and what came or went, tell it from the others."""
    t = step.get("target") or {}
    bare = step["verb"] == "click" and t and not t.get("name")
    near = f' near "{t["near"][:60]}"' if bare and t.get("near") else ""
    came = next((f"; {said}: " + ", ".join(f'"{x[:60]}"' for x in after[k][:3]) for k, said in (("appear", "now there"), ("gone", "no longer there")) if bare and after.get(k)), "")
    return f"- {_describe(step)}{near} -> ok" + (f"; now at {untracked(url)}" if url and url != step.get("url_before") else "") + came


def _describe(step: dict) -> str:
    t = step.get("target") or {}
    # what follows the code in a suggestion ("59718 Bozeman, MT") belongs to that one code, and so does what follows a
    # product's name ("... - Black (MK270)"), but not a plain word ("{team} Roster")
    name = t.get("name", "")
    rest = name[len(t["lead"]):] if t.get("lead") else ""
    if t.get("lead") and (t.get("role") == "option" or re.search(r"\d", rest) or len(rest.split()) > 5):
        name = f'{t["lead"]} ...'
    what = f'{t.get("role", "")} "{name}"' if t else ""
    t2 = step.get("target2") or {}
    if t2:
        what += f' onto {t2.get("role", "")} "{t2.get("name", "")}"'
    v = step.get("value")
    if (t.get("type") == "password") and v:
        v = "(secret)"
    return " ".join(x for x in (step.get("verb", ""), what, f"= {json.dumps(v)}" if v else "") if x)


def picture_path(path: str | os.PathLike) -> Path:
    path = Path(path)
    if path.suffix.lower() not in (".png", ".jpg", ".jpeg", ".pdf"):
        raise ValueError(f"picture {path.name!r}: the name must end in .png, .jpg or .pdf")
    return path


def commit_steps(skill: dict, values: dict, url: str) -> dict[str, Any] | None:
    """What a saved route commits to, in words, to be asked about before it starts."""
    steps = [_describe({**s, "target": fill_in(s.get("target"), values), "value": fill_in(s.get("value"), values)})
             for s in skill["steps"] if s.get("commits")]
    return {"action": "follow a saved route", "why": ", ".join(dict.fromkeys(s["commits"] for s in skill["steps"] if s.get("commits"))),
            "control": "", "page": url, "dialog": "", "steps": steps, "task": fill_in(skill.get("summary") or "", values)} if steps else None


def _as_said(answer: str, evidence: str) -> str:
    """The answer in the page's own words when only the marks between them differ: "01261512, incorporated on 3 June 1976" for
    "01261512 - Incorporated on 3 June 1976"."""
    parts = [re.escape(x) for x in re.split(r"[\s,;:|()\u2013\u2014-]+", answer) if x]
    m = re.search(r"(?<!\w)" + r"[\s,;:|()\u2013\u2014-]+".join(parts) + r"(?!\w)", evidence, re.I) if len(parts) > 1 else None
    return m.group(0) if m else ""


# What a task may want left out of the page's words, each by an example of it, and where it stands.
_LEFT_OUT = {**{f"1{c}000": rf"(?<=\d){c}(?=(?:\d{{2,3}}{c})*\d{{3}}(?!\d))" for c in ",'\u2019\u00a0\u202f"}, ", ": ",(?= )", **{f" {w}": rf" {w}(?= )" for w in ("at", "on", "of", "the")}}

_ISO = "YYYY-MM-DD"


def _plainer(answer: str, evidence: str) -> tuple[str, list[str]]:
    """The place in the line that the answer is, and what was left out of it: "4288.67" of "\u00a34,288.67" (the comma), "15 April 2021 13:15" of
    "15 April 2021 at 13:15" (the "at"). The task may ask for that form. Nothing else may differ."""
    if re.fullmatch(r"\d{4}-\d\d-\d\d", answer):  # a day that the line has in words: no other day can be meant
        said = [d for d in dates_in(evidence) if without(d, [_ISO]) == answer]
        return (said[0], [_ISO]) if len(said) == 1 else ("", [])
    gap = "(?:" + "|".join(x for k, x in _LEFT_OUT.items() if k[0] == "1") + ")?"
    words = [gap.join(n[1]) + re.escape(n[2]) if (n := re.fullmatch(r"(\d{4,})((?:\.\d+)?)", w)) else re.escape(w) for w in answer.split()]
    m = re.search(r"(?<![\w.,])" + ",?(?: (?:at|on|of|the))? ".join(words) + r"(?!\w|[.,]\d)", evidence, re.I) if words else None
    left = [k for k, x in _LEFT_OUT.items() if re.search(x, m[0], re.I)] if m else []
    return (m[0], left) if m and _low(without(m[0], left)) == _low(answer) else ("", [])


def without(answer: str, left_out: list[str] | None) -> str:
    """The page's words in the form that the task had them in: see ``_plainer``."""
    for k in left_out or []:
        if k == _ISO:  # only of a whole date with the month in letters: "03/04/2007" is two days
            day = fields.when(answer) if re.search(r"[^\W\d_]{3}", answer) and re.search(r"\b\d{4}\b", answer) else None
            answer = day.isoformat() if day else answer
            continue
        answer = re.sub(_LEFT_OUT.get(k) or r"(?!)", "", str(answer), flags=re.I)
    return answer


def _numbers_in(line: str) -> list[str]:
    """Each whole number of a line. Not the 50 of "-50", nor the 52 of "B52"."""
    return re.findall(r"(?<![\w.,+\u2212-])\d+(?:[.,]\d+)*(?![\w])", line)


_A_SIZE = re.compile(r"\(?N ?U ?(?:[x\u00d7*] ?N ?U ?){1,2}\)? ?U".replace("N", r"\d+(?:[.,]\d+)?").replace("U", r"([^\W\d_]{1,11}|[\"\u2033\u2032'])?"), re.I)


def _one_side_each(a: str, b: str) -> bool:
    """Are both sizes in the same unit ("(98 x 28)mm", "100 x 90 mm")? Then one number of each may be added up. Not "98 mm" and "10 cm", nor "1:30"."""
    units = [{u.lower() for u in m.groups() if u} if (m := _A_SIZE.fullmatch(squash(x))) else None for x in (a, b)]
    return None not in units and units[0] == units[1] and len(units[0]) < 2


def _over_lines(answer: str, evidence: str, text: str) -> bool:
    """Is the answer two or three whole lines right after each other ("Karsten", "WARHOLM"), with the evidence among them or next to them?"""
    lines = [_low(x) for x in text.split("\n") if _low(x)]
    return any(" ".join(lines[i:i + n]) == _low(answer) and _low(evidence) in [_low(answer), *lines[max(0, i - 2):i + n + 2]]
               for n in (2, 3) for i in range(len(lines) - n + 1))


_ONE_TIME = re.compile(r"one.?time|\botp\b|passcode|\bpin\b|(?:verification|security|authenticat\w+|login|sign.?in|sms|2fa|confirmation) ?code", re.I)  # codes that let someone in


def _is_secret(target: dict | None) -> bool:
    """Is it a box for a password or a one-time code? What goes into it is in no trace."""
    return bool(target) and (target.get("type") == "password" or bool(_ONE_TIME.search(str(target.get("name") or ""))))




def _page_of(url: Any) -> tuple[str, ...]:
    return tuple(urlsplit(str(url or ""))[:3])


def _columns(row: list[tuple[str, str]]) -> str:
    return ", ".join(f"{head} = {cell}" for head, cell in row[:12] if head)


_CRASHED = re.compile(r"\b(?:Target|Page) crashed\b")
_PRIVATE = re.compile(r"pass|pwd|secret|token|pin|card|e-?mail|phone|(?<![a-z])(?:key|api)(?![a-z])", re.I)  # a value of such a name is not kept as a plain word


MAX_SPEC_WASTE = 2  # cap discarded speculative act/pick calls per run
MAX_PEEK = 10  # max same-site links inspected in parallel by one ``peek`` step
PEEK_KEEP = 12  # max peeked pages retained and shown in prompt
PEEK_PROMPT_CHARS = 10000  # total prompt budget shared fairly across retained peeked pages
MAX_PARALLEL_LEGS = 4  # max independent read-only replay legs run concurrently
PARALLEL_LEG_VERBS = frozenset({"click", "goto", "scroll", "hover", "wait", "keep"})

_PEEK_TOKEN_RE = re.compile(r"[^\W_]{3,}")


def _tok_matches_word(tok: str, w: str) -> bool:
    if tok == w:
        return True
    if len(w) == 3:
        return tok == f"{w}s"
    return (len(w) >= 4 and tok.startswith(w)) or (len(tok) >= 4 and w.startswith(tok))


def _line_matches_words(low_line: str, words: list[str]) -> bool:
    return bool(words) and any(_tok_matches_word(tok, w) for tok in _PEEK_TOKEN_RE.findall(low_line) for w in words)


def _strip_peek_chrome(
    text: str,
    words: list[str],
    live_lines: set[str],
    all_lines_list: list[list[str]],
    own_names: set[str],
) -> str:
    """Drop only exact positional common header prefix and footer suffix across peeked pages (never interior lines or proof text)."""
    lines = [ln for ln in text.split("\n") if squash(ln)]
    if len(lines) < 4:
        return text
    norms = [squash(ln) for ln in lines]
    total_peeked = len(all_lines_list)

    if total_peeked >= 2:
        # Exact positional prefix shared by ALL peeked pages (handles header banners/cart counts like "New for 2027" / "0").
        min_len = min(len(xs) for xs in all_lines_list)
        head_end = 0
        while head_end < min_len:
            n = norms[head_end]
            if n in own_names or not all(xs[head_end] == n for xs in all_lines_list):
                break
            if (any(ch.isdigit() for ch in n) or _line_matches_words(_low(n), words)) and n not in live_lines:
                break
            head_end += 1
        # Backtrack past any trailing task-word lines at the prefix boundary so category/label headings stay intact.
        while head_end > 0 and _line_matches_words(_low(norms[head_end - 1]), words):
            head_end -= 1
        if head_end < 3:
            head_end = 0

        # Exact positional suffix shared by ALL peeked pages (never strips task-relevant lines or diverging statuses).
        tail_count = 0
        max_tail = min_len - head_end
        while tail_count < max_tail:
            n = norms[len(lines) - 1 - tail_count]
            if n in own_names or _line_matches_words(_low(n), words) or not all(xs[len(xs) - 1 - tail_count] == n for xs in all_lines_list):
                break
            if live_lines and n not in live_lines:
                break
            if any(ch.isdigit() for ch in n) and n not in live_lines:
                break
            tail_count += 1
        # If the suffix stopped right at a shared short bare task-word label (e.g. "Availability" -> "Sold out" identical on all pages), preserve its value line.
        tail_start = len(lines) - tail_count
        if (
            tail_count > 0
            and tail_start > head_end
            and len(norms[tail_start - 1]) <= 32
            and not any(ch.isdigit() for ch in norms[tail_start - 1])
            and _line_matches_words(_low(norms[tail_start - 1]), words)
            and all(len(xs) > tail_count and xs[len(xs) - 1 - tail_count] == norms[tail_start - 1] for xs in all_lines_list)
        ):
            tail_start += 1
            tail_count -= 1
        if tail_count < 3:
            tail_start = len(lines)
    else:
        # Single peeked page: strip only leading/trailing >=3-line runs matching live_lines with no digits or task words.
        def _single_edge(idx: int) -> bool:
            n = norms[idx]
            return bool(live_lines) and n in live_lines and n not in own_names and not any(ch.isdigit() for ch in n) and not _line_matches_words(_low(n), words)

        head_end = 0
        while head_end < len(lines) and _single_edge(head_end):
            head_end += 1
        if head_end < 3:
            head_end = 0
        tail_start = len(lines)
        while tail_start > head_end and _single_edge(tail_start - 1):
            tail_start -= 1
        if (
            tail_start < len(lines)
            and tail_start > head_end
            and len(norms[tail_start - 1]) <= 32
            and not any(ch.isdigit() for ch in norms[tail_start - 1])
            and _line_matches_words(_low(norms[tail_start - 1]), words)
        ):
            tail_start += 1
        if (len(lines) - tail_start) < 3:
            tail_start = len(lines)

    kept = lines[head_end:tail_start]
    return "\n".join(kept) if kept else text


def _peek_excerpt(
    cleaned: str,
    words: list[str],
    doc_freq: dict[str, int],
    total_peeked: int,
    limit: int,
) -> str:
    """Budget-bounded, multi-page-aware excerpt that prioritizes lines varying across peeked pages and short factual lines."""
    if len(cleaned) <= limit:
        return cleaned
    lines = cleaned.split("\n")
    if total_peeked >= 2:  # no room for all of it: the menu that every page begins with tells none of them apart
        lines = list(itertools.dropwhile(lambda ln: doc_freq.get(squash(ln), 1) >= total_peeked, lines)) or lines
    head_cap = min(320, max(120, limit // 3))
    head_lines: list[str] = []
    head_used = 0
    head_end_idx = 0

    if len(lines[0]) > head_cap:
        if len(lines[0]) <= limit:
            head_lines.append(lines[0])
            head_used = len(lines[0])
            head_end_idx = 1
        else:
            # Oversized first line: if a task word appears inside lines[0][head_cap:limit], keep through that match.
            first_slice = lines[0][:limit]
            target_cap = head_cap
            if words:
                for m in _PEEK_TOKEN_RE.finditer(_low(first_slice)):
                    tok = m.group(0)
                    if any(_tok_matches_word(tok, w) for w in words):
                        target_cap = max(target_cap, min(limit, m.end() + 40))
            head_lines.append(lines[0][:target_cap])
            head_used = len(head_lines[0])
            head_end_idx = 1
    else:
        for i, ln in enumerate(lines):
            need = len(ln) + (1 if head_lines else 0)
            if head_lines and head_used + need > head_cap:
                break
            head_lines.append(ln)
            head_used += need
            head_end_idx = i + 1

    tail = lines[head_end_idx:]
    if not tail:
        return "\n".join(head_lines)[:limit]

    sep = "…(further down)"
    rem = limit - head_used
    if rem <= len(sep) + 10:
        return "\n".join(head_lines)[:limit]

    norms = [squash(ln) for ln in tail]
    lows = [_low(n) for n in norms]
    said: dict[str, list[int]] = {}
    for i, lx in enumerate(lows):
        if not lx:
            continue
        for tok in set(_PEEK_TOKEN_RE.findall(lx)):
            for w in words:
                if _tok_matches_word(tok, w):
                    said.setdefault(w, []).append(i)

    worth: dict[int, float] = {}
    for hits in said.values():
        uniq = set(hits)
        inv = 1.0 / len(uniq)
        for i in uniq:
            worth[i] = worth.get(i, 0.0) + inv

    scores: dict[int, float] = {}
    all_norms = [squash(ln) for ln in lines]
    all_lows = [_low(n) for n in all_norms]
    for i, n in enumerate(norms):
        if not n:
            continue
        base = worth.get(i, 0.0)
        freq = doc_freq.get(n, 1)
        freq_frac = (freq / total_peeked) if total_peeked >= 2 else 0.0
        shared_all = total_peeked >= 2 and freq >= total_peeked
        has_digit = any(ch.isdigit() for ch in n)
        abs_i = head_end_idx + i
        near_label = (
            has_digit
            and len(n) <= 60
            and any(
                0 < len(all_norms[b]) <= 80 and _line_matches_words(all_lows[b], words)
                for b in range(max(0, abs_i - 5), abs_i)
            )
        )
        if base <= 0.0 and not near_label and not (total_peeked >= 2 and freq_frac < 0.75 and has_digit and len(n) <= 120):
            continue
        s = base / max(1.0, len(n) / 40.0)
        if total_peeked >= 2:
            novelty = 1.0 - freq_frac  # 0.0 when identical on all pages, up to (N-1)/N when unique
            if shared_all:
                s *= 0.1 if (len(n) > 150 and not has_digit) else 0.25
            else:
                s *= 1.0 + 3.0 * novelty
                if has_digit and len(n) <= 80:
                    s += 0.4 * novelty
        if near_label:
            s += 1.5
        scores[i] = s

    if not scores:
        # No task/varying hits below head: fill the remaining budget sequentially with whole lines.
        out = list(head_lines)
        used = head_used
        for ln in tail:
            need = len(ln) + 1
            if used + need > limit:
                break
            out.append(ln)
            used += need
        return "\n".join(out)[:limit]

    picked: dict[int, str] = {}

    def _rendered_len(cand_idx: int, cand_line: str) -> int:
        idxs = sorted([*picked.keys(), cand_idx])
        total = head_used
        prev = -1
        for k in idxs:
            if prev < 0 or k != prev + 1:
                total += 1 + len(sep)
            line_s = cand_line if k == cand_idx else picked[k]
            total += 1 + len(line_s)
            prev = k
        return total

    def _try_add(idx: int) -> bool:
        if idx < 0 or idx >= len(tail) or idx in picked or not norms[idx]:
            return False
        ln = norms[idx]
        if _rendered_len(idx, ln) <= limit:
            picked[idx] = ln
            return True
        # If a scored line exceeds remaining space, take a match-centered slice so facts past char 600 are preserved.
        base_len = _rendered_len(idx, "")
        avail_line = limit - base_len
        if avail_line < 40 or idx not in scores:
            return False
        low_ln = _low(ln)
        hit_pos = -1
        if words:
            for m in _PEEK_TOKEN_RE.finditer(low_ln):
                if any(_tok_matches_word(m.group(0), w) for w in words):
                    hit_pos = m.start()
                    break
        if hit_pos < 0:
            dm = re.search(r"\d", ln)
            hit_pos = dm.start() if dm else 0
        start = max(0, min(len(ln) - avail_line, hit_pos - avail_line // 3))
        piece = ln[start:start + avail_line]
        if _rendered_len(idx, piece) <= limit:
            picked[idx] = piece
            return True
        return False

    for i in sorted(scores, key=lambda idx: (-scores[idx], idx)):
        if not _try_add(i):
            continue
        # Attach concise nearby label/value context without pulling in long repeated tooltips.
        for nb in (i - 1, i + 1):
            if 0 <= nb < len(tail) and len(norms[nb]) <= 120 and norms[nb] not in ("×", "x", "-", "|"):
                _try_add(nb)
        # If separated from its short heading by a tooltip/close-icon (e.g. "Days To Maturity" -> tooltip -> "×" -> "83 days"), attach that heading.
        if any(ch.isdigit() for ch in norms[i]) and (i - 1 < 0 or not _line_matches_words(lows[i - 1], words)):
            for back in range(i - 2, max(-1, i - 6), -1):
                if 0 < len(norms[back]) <= 80 and _line_matches_words(lows[back], words):
                    _try_add(back)
                    break

    out = list(head_lines)
    prev = -1
    for k in sorted(picked):
        if prev < 0 or k != prev + 1:
            out.append(sep)
        out.append(picked[k])
        prev = k
    return "\n".join(out)[:limit]


def _render_peeked(peeked: list[dict[str, Any]], words: list[str], live_text: str = "") -> str:
    """Render all retained peeked pages with edge chrome stripped and strict per-page task-focused budgets."""
    shown = peeked[-PEEK_KEEP:]
    if not shown:
        return ""
    live_lines = {squash(ln) for ln in live_text.split("\n") if squash(ln)}
    all_lines_list = [[squash(ln) for ln in pk["text"].split("\n") if squash(ln)] for pk in shown]
    doc_freq: dict[str, int] = {}
    for xs in all_lines_list:
        for norm in set(xs):
            doc_freq[norm] = doc_freq.get(norm, 0) + 1
    header_line = "PEEKED PAGES (read-only parallel excerpts):"
    avail = PEEK_PROMPT_CHARS - len(header_line) - 2 * len(shown)
    share = max(300, avail // len(shown))
    blocks: list[str] = [header_line]
    for pk in shown:
        raw_url = str(pk.get("url") or "")
        url_disp = raw_url if len(raw_url) <= 160 else raw_url[:157] + "..."
        label_disp = f"the next part of the list on {pk['part'][:160]}, which was not opened:" if pk.get("part") else str(pk.get("name") or pk.get("title") or "")[:80]
        head = f'[{pk["el"]}] {label_disp} ({url_disp})'
        per_page = min(6000 if pk.get("part") else 2400, share)
        body_budget = max(120, per_page - len(head) - 1)
        own_names = {squash(str(pk.get("name") or "")), squash(str(pk.get("title") or ""))} - {""}
        cleaned = _strip_peek_chrome(pk["text"], words, live_lines, all_lines_list, own_names)
        body = _peek_excerpt(cleaned, words, doc_freq, len(shown), body_budget)
        blocks.append(f"{head}\n{body}"[:per_page])
    return "\n\n".join(blocks)


def split_parallel_legs(skill: dict, values: dict[str, str], begin: str = "") -> list[dict[str, Any]] | None:
    """Split a read-only multi-leg saved route (``keep`` followed by ``goto`` to an independent URL) into parallel legs.

    Restricted to demonstrably independent pure navigation/read verbs (no stateful ``fill``/``choose``/``check`` inputs)
    and URL-verifiable split ``goto`` transitions. Returns 2..MAX_PARALLEL_LEGS leg dicts, or None to run sequentially.
    """
    steps = skill.get("steps") or []
    if len(steps) < 3 or not only_reads(skill):
        return None
    spec = skill.get("answer") or {}
    if spec.get("kind") != "several" or (spec.get("list") or {}).get("more"):
        return None
    if any(
        st.get("verb") not in PARALLEL_LEG_VERBS
        or st.get("commits")
        or st.get("sends")
        or (
            st.get("verb") == "click"
            and not ((st.get("target") or {}).get("role") == "link" and bool((st.get("after") or {}).get("url")))
        )
        for st in steps
    ):
        return None
    splits = [k for k in range(1, len(steps)) if steps[k].get("verb") == "goto" and steps[k - 1].get("verb") == "keep"]
    if not (1 <= len(splits) <= MAX_PARALLEL_LEGS - 1):
        return None
    root_site = site_of(skill.get("start_url") or "")
    first_url = begin or fill_in(skill.get("start_url") or "", values)
    if not first_url or _GAP.search(first_url):
        return None
    legs: list[dict[str, Any]] = []
    prev_start = 0
    leg_url = first_url
    goto_step: dict | None = None
    for idx, sp in enumerate([*splits, len(steps)]):
        leg_steps = steps[prev_start:sp]
        is_final = idx == len(splits)
        if not leg_steps or (not is_final and not any(st.get("verb") == "keep" for st in leg_steps)):
            return None
        legs.append({
            "index": idx,
            "start_url": leg_url,
            "steps": leg_steps,
            "offset": prev_start,
            "is_final": is_final,
            "goto_step": goto_step,
            "split_at": sp if not is_final else None,
        })
        if not is_final:
            goto_step = steps[sp]
            goto_after = goto_step.get("after") or {}
            # A split goto opens in a fresh tab with no prior page text, so non-URL after checks cannot be verified.
            if any(goto_after.get(k) for k in ("appear", "gone", "any")):
                return None
            next_url = fill_in(str(goto_step.get("value") or ""), values)
            parsed = urlsplit(next_url)
            if (
                not next_url
                or _GAP.search(next_url)
                or parsed.scheme.lower() not in ("http", "https")
                or not parsed.netloc
                or (root_site and site_of(next_url) != root_site)
                or acts_when_opened(next_url)
                or commits_request("GET", next_url, True)
            ):
                return None
            leg_url = next_url
            prev_start = sp + 1
    return legs if len(legs) >= 2 else None


class ActionRunner:
    def __init__(self, engine: "Compass", *, effort: str = "low", max_turns: int = 12,
                 trace_dir: str | os.PathLike | None = None, enable_vision: bool = False,
                 download_dir: str | os.PathLike | None = None, picture: str | os.PathLike | None = None):
        self.eng = engine
        self.picture = picture_path(picture) if picture else None
        self.download_dir = download_dir
        self._task = ""
        self._said_twice: set[str] = set()  # answers that were called into question once
        self._to_take_apart: list[str] = []  # noted values of more than one number ("98 x 28 mm"), of which it was asked for the single ones
        self._from_note: dict[str, Any] | None = None  # a fact of an earlier page that the answer takes
        self._must_check = False  # the answer counts only with a second look at it
        self._sent_back = False  # to the page where the answer was noted
        self._sent_before = False  # by a repeat that came to nothing, before the task was solved anew
        self._given: dict[str, str] = {}  # those the caller named
        self._named: dict[str, str] = {}  # the task's values, as named so far
        self._ahead: Future | None = None  # the start page, being opened while the model looks for a route
        self._early: list[tuple[tuple, Future]] = []  # what was asked about the page while it was still watched, and the replies
        self._spec_act: list[tuple[int, Future, list[bool]]] = []  # (prompt_chars, future, [metered]) for exact-once spend accounting
        self._spec_pick: list[tuple[str, Future, list[bool]]] = []  # (payload_json, future, [metered]) for speculative _which picks
        self._spec_waste = 0  # shared per-run discarded speculative call budget across act + pick
        self._waited = 0.0  # seconds spent waiting for someone's yes or no, not yet given back to the run
        self.effort = effort
        self.max_turns = max_turns * (OPEN_TURNS if is_nebius(engine.model) else 1)
        self.enable_vision = bool(enable_vision)
        env_dir = os.environ.get("COMPASS_TRACE_DIR", "")
        self.trace_dir = Path(trace_dir) if trace_dir else (Path(env_dir) if env_dir else None)

    # ---- entry ------------------------------------------------------------------------------------------------------

    def run(self, task: str, start_url: str, *, commit_approved: bool, fallback: bool, learn: bool, max_time_s: float,
            fallback_runner: Callable[..., FallbackOutcome] | None, session: str = "",
            confirm: Callable[[dict], bool] | None = None, given: dict[str, str] | None = None, saved_only: bool = False) -> "CompassResult":
        """``given``: values of the task that are known to change from one task to the next. ``saved_only``: go by a saved route
        or not at all; no model is called."""
        from compass.engine import CompassResult, _Meter

        self._given = dict(given or {})
        self._early = []
        self._spec_act = []
        self._spec_pick = []
        self._spec_waste = 0
        started = time.monotonic()
        deadline = started + max_time_s
        meter = _Meter()
        url, task, basic = sessions.split_login((start_url or "").strip(), squash(task))
        if not url:
            found = re.findall(r"https?://[^\s\"'<>`]+", task)
            url = found[0].rstrip(".,)") if found else ""
        site = site_of(url)
        notes: dict[str, Any] = {"model": self.eng.model, "kind": "action"}
        tab: Tab | None = None

        def result(status: str, source: str, *, answer: Any = None, reason: str = "", trace: Trace | None = None,
                   evidence: list | None = None, reused: bool = False, learned: bool = False, skill_id: str | None = None):
            if status == "verified" and tab is not None and self.picture:
                notes.update(self._photo(tab, self.picture))
            if status == "verified" and tab is not None and tab.table is not None:
                notes["data"] = tab.table
            if tab is not None:
                tab.tell_files(notes, trace)
            self._count_open(meter)
            if trace is not None:
                trace.hide.extend([basic["password"]] if basic else [])
                evidence = [replace(e, url=hide_in_addresses(e.url, trace.hide)) for e in evidence or []]
                notes["trace"] = trace.to_dict()
                self._save_trace(notes["trace"])
            res = CompassResult(status=status, answer=answer, source=source, reused=reused, learned=learned, skill_id=skill_id,
                                reason=reason or None, evidence=evidence or [], elapsed_s=time.monotonic() - started,
                                model_calls=meter.calls, usd=meter.usd, metadata=notes)
            self.eng._record(site, res)
            return res

        if not url:
            return result("error", "unsure", reason="an action task needs a start address")
        parsed_url = urlsplit(url)
        if parsed_url.scheme.lower() not in ("http", "https") or not parsed_url.netloc:
            return result("error", "unsure", reason="that is not a valid address; give a full http:// or https:// address")
        commit_approved = commit_approved or confirm is not None  # ordinary sends go; what commits is asked about
        blocked = check_safe_request(task, url, commit_approved=commit_approved)
        if blocked:
            return result("approval_required", "approval_required", reason=blocked)

        login = None
        if session:
            try:
                login = sessions.load(site, session)
            except sessions.SessionError as exc:
                return result("error", "unsure", reason=str(exc))
            site, notes["session"] = login.key, session
        if fallback and (login is not None or basic or not commit_approved or confirm is not None):
            # Browser Use would not be signed in, and nothing there stops it from sending or asks first
            fallback, notes["no_fallback"] = False, ("signed-in runs stay in Compass" if login is not None or basic else
                                                     "Browser Use cannot be kept from sending, so it only runs when all sends are approved")

        def ended():
            return self._ended(tab, login, url, notes, trace, result) if login is not None and tab is not None else None

        key = goal_key(f"{task} #{session}" if session else task, url, commit_approved)
        def a_web() -> Web:
            web = Web(task + " " + url, commit_approved=commit_approved, deadline=deadline, fresh=True,
                      state=login.state if login else None, choice=self.eng.browser)
            web.basic = basic
            web.pictures = bool(self.picture)
            return web
        web = a_web()
        self._waited, self._sent_before = 0.0, False
        self._ahead, pool = None, ThreadPoolExecutor(1)
        ask = web.confirm = self._asks(confirm, web)
        try:
            # 0. this very task, and every page it took still says the same
            t_route = time.monotonic()
            alone = login is None and not basic and ask is None and not self.enable_vision
            if alone and not self._reads_itself(task, url, site, key) and (saved := self.eng.store.load_again(key)) and saved["day"] in ("", again.today()):
                trace = Trace(mode="replay", task_hash=key[:12], site=site, start_url=url, planned_steps=len(saved["steps"]), private=False, began=t_route)
                self._task, got = task, None
                if not saved.get("asks"):  # for a task that only asks, what it may send is what solving it anew may send
                    web._approved, web._sends_nothing, web.held = False, True, []  # whatever the site has become, this only reads
                with contextlib.suppress(Exception):  # whatever goes wrong, the task is solved as if nothing was saved
                    tab = self._open(web, url)
                    got = again.repeat(tab, saved, task, trace, deadline)
                self.eng.store.mark_again(key, bool(got))
                if got:
                    trace.outcome, notes["route"] = "done", "exact"
                    ev = [PageEvidence(url=self._url(tab), title="", status=200, opened_with="replay", snippet=got[1][:240], captured_at=time.time())]
                    return result("verified", "action_exact_replay", answer=got[0], trace=trace, evidence=ev, reused=True)
                if tab is not None and (tab.did or not set(trace.sent) <= set(tab.sent)):  # nobody else starts the task a third time
                    self._sent_before, fallback, notes["no_fallback"] = True, False, "a repeat had already sent data" + (f": {tab.did[0]}" if tab.did else "")
                notes["replay_failed"] = {"at": sum(x["verb"] != "look" for x in trace.steps), "why": trace.steps[-1]["check"] if trace.steps else "page_changed"}
                if tab is not None:
                    tab.close()
                    tab = None
                web.close()
                web = a_web()
                web.confirm = ask
            # 1. a saved route: exact repeat, same-shaped task, or the router's pick
            def ahead() -> None:  # the page is needed whatever the model says: open it meanwhile
                self._ahead = pool.submit(Tab, web, url, download_dir=self.download_dir)
            skill, values, how = self._find_route(task, url, site, key, meter, deadline, notes, allow_model=not saved_only,
                                                  ahead=None if ask is not None else ahead)
            values = fields.whole_days(task, values or {})
            route_s = time.monotonic() - t_route
            if saved_only and skill is None:
                return result("unsure", "no_route", reason="no saved route does this task yet")
            like, skill = (skill, None) if how == "like" else (None, skill)
            if skill is not None:
                self._task = task  # what the saved steps are checked against
                trace = Trace(mode="replay", task_hash=key[:12], site=site, start_url=url,
                              planned_steps=len(skill["steps"]), private=login is not None, began=t_route)
                if login is not None:
                    trace.hide.extend(sessions.private_secrets(login))
                trace.record_phase("route", route_s)
                notes["route"] = how
                if ask is not None and (about := commit_steps(skill, values, url)):  # asked before anything is opened
                    if not ask(about):
                        notes["confirm"] = about
                        return result("approval_required", "approval_required", trace=trace,
                                      reason="APPROVAL_REQUIRED: the saved route commits to something: " + "; ".join(about["steps"]))
                    deadline += self._take_waited()
                alts = [s for s in self.eng.store.action_skills_for_site(site) if s["skill_id"] != skill["skill_id"]
                        and s["summary"] == skill["summary"] and how != "related"]
                t_rep = time.monotonic()
                pick_before = trace.phases.get("pick", 0.0)
                read_before = trace.phases.get("read", 0.0)
                tab, ok, why, answer, line, skill = self._replay(web, skill, values, trace, alts,
                                                                 by_position=how not in ("routed", "alias") or same_place_asked(skill, task, values),
                                                                 exact=how == "exact", begin=url if (by_id := ":id}" in skill["start_url"]) else "", headed=by_id,
                                                                 pick=None if saved_only else functools.partial(self._which, task=task, trace=trace, meter=meter, deadline=deadline),
                                                                 early=functools.partial(self._read_early, task, meter, deadline) if not saved_only and (skill["steps"] or how == "exact") else None,  # only where it is looked at below
                                                                 account=(login.account or login.name) if login is not None else "")
                inner_s = (trace.phases.get("pick", 0.0) - pick_before) + (trace.phases.get("read", 0.0) - read_before)
                trace.record_phase("replay", max(0.0, time.monotonic() - t_rep - inner_s))
                if ok:
                    self.eng.store.mark_action_skill(skill["skill_id"], True)
                    if tab.picked and learn and login is None and how != "related":
                        self._keep_picks(skill, tab.picked)
                    if how == "routed" and learn and login is None:
                        self._also_said(skill, task, values)
                    if how not in ("exact", "related") and learn:
                        spans = spans_for(task, values)
                        if spans is not None:
                            self.eng.store.save_action_pointer(key, skill["skill_id"], spans)
                    trace.outcome = "done"
                    ev = [PageEvidence(url=self._url(tab), title="", status=200, opened_with="replay", snippet=line[:240],
                                       captured_at=time.time())]
                    return result("verified", f"action_{how}_replay", answer=without(answer, (skill.get("answer") or {}).get("left_out")), trace=trace, evidence=ev, reused=True,
                                  skill_id=skill["skill_id"])
                away = tab.refused() if tab is not None and why not in ("approval", "frozen") else ""
                if away:  # nothing is wrong with the route: the site is not there, or not for this browser
                    trace.failure, trace.outcome = "external", "human_check"
                elif why != "external" and (how != "related" or why != "answer_missing") and not (tab is not None and tab.other_row):  # that question was never the route's own, nor is another order of rows
                    self.eng.store.mark_action_skill(skill["skill_id"], False)
                notes["replay_failed"] = {"at": trace.failed_at, "why": why}
                deadline += self._take_waited()
                if why == "approval":
                    notes.update({"confirm": trace.confirm} if trace.confirm else {})
                    return result("approval_required", "approval_required", trace=trace, reason="APPROVAL_REQUIRED: "
                                  + (trace.steps[-1].get("error") or "a saved step sends data"))
                if why == "frozen":
                    return self._after_failure({"why": "the page stopped reacting"}, trace, tab, task, url, fallback,
                                               fallback_runner, meter, deadline, notes, result, learn)
                if gone := ended():
                    return gone
                if away and saved_only:
                    return result("unsure", "replay_failed", trace=trace, reason=away)
                if away:
                    return self._after_failure({"why": away}, trace, tab, task, url, fallback, fallback_runner, meter, deadline, notes,
                                               result, learn)
                if saved_only:
                    return result("unsure", "replay_failed", trace=trace, reason=f"the saved route did not get to the answer ({why})")
                # 2a. repair: the model carries on from the page as it is now
                if tab is not None:
                    prefix = [dict(tab.picked[i][1] if i in tab.picked else skill["steps"][i]) for i in range(trace.failed_at or 0)]
                    if why == "no_change" and trace.failed_at is not None:
                        # that step was done; it just led somewhere else. Keep it, with what it led to.
                        acted = dict(skill["steps"][trace.failed_at])
                        acted["_after_raw"] = trace.steps[-1].get("observed_after") or {}
                        prefix.append(acted)
                    trace.mode = "repair"
                    rest = [fill_in(s, values) for s in skill["steps"][len(prefix):]] if why in ("target_missing", "target_ambiguous", "list_changed") else []
                    out = self._cold(tab, task, url, trace, meter, deadline, prefix=prefix, values=values,
                                     like=self._plan(rest, ["?"] + [""] * len(rest[1:]), task),
                                     hint=self._repair_hint(skill, trace, why, tab),
                                     read_first=len(prefix) == len(skill["steps"]) and bool(prefix or how == "exact"),
                                     fresh_if_unread=why == "answer_missing", other_asked=skill["summary"] if how == "related" and notes.get("route_reject") else "")
                    if out["ok"]:
                        # the page changed under the route: replace it. The route worked but led elsewhere (a wrong
                        # password, an empty result): that is another branch, kept beside the first. So is a way round for
                        # one other value (a name two companies have) when the route has worked for the rest: what is
                        # missing then goes by that value, where a changed site misses a control of its own.
                        lost = "".join((x.get("target") or {}).get("name", "") for x in skill["steps"][trace.failed_at or 0:][:1])
                        branch = why in ("no_change", "answer_missing") or why == "list_changed" and how != "exact" or how == "related" or (
                            how != "exact" and bool(_GAP.search(lost)) and self.eng.store.action_skill_works(skill["skill_id"]))
                        t_learn = time.monotonic()
                        learned = learn and self._learn(task, url, site, key, out, base_values=out.get("values") or None,
                                                        replaces="" if branch else skill["skill_id"])
                        if learn:
                            trace.record_phase("learn", time.monotonic() - t_learn)
                        trace.outcome = "done"
                        return result("verified", "action_repair", answer=without(out["answer"], out.get("left_out")), trace=trace,
                                      evidence=self._ev(out), reused=True, learned=learned, skill_id=skill["skill_id"])
                    return self._after_failure(out, trace, tab, task, url, fallback, fallback_runner, meter, deadline,
                                               notes, result, learn)

            # 2. first visit
            if like:
                notes["route"] = how
            trace = Trace(mode="like" if like else "cold", planned_steps=len(like["plan"]) if like else 0, task_hash=key[:12], site=site, start_url=url, private=login is not None, began=t_route)
            if login is not None:
                trace.hide.extend(sessions.private_secrets(login))
            trace.record_phase("route", route_s)
            if fallback and self.eng.store.stuck_before(site, task, url):
                trace.failure, trace.outcome = "known_stuck", "skipped"
                return self._fallback_or_fail(task, url, trace, fallback, fallback_runner, meter, deadline, notes, result,
                                              reason="Compass got stuck on a task like this here")
            try:
                t_open = time.monotonic()
                tab = self._open(web, url)
                if login is not None:
                    tab.account = login.account or login.name
                trace.open_s = trace.at()
                trace.record_phase("open", time.monotonic() - t_open)
            except Exception as exc:  # noqa: BLE001
                trace.failure, trace.outcome = ("external" if is_external(exc) else "open_failed"), "failed"
                notes["open_error"] = str(exc)[:300]
                trace.turn(turn=-1, error=str(exc)[:200])
                return self._fallback_or_fail(task, url, trace, fallback, fallback_runner, meter, deadline, notes, result,
                                              reason=f"could not open the start page{' after sending data' if self._sent_before else ''}: {not_opened(exc)}")
            if gone := ended():
                return gone
            out = self._cold(tab, task, url, trace, meter, deadline, like=like)
            if out["ok"]:
                t_learn = time.monotonic()
                if learn and alone and (last := (len(out.get("recorded") or []), tab.state()[1], page_face(tab.observe_readonly()))) not in tab.looks[-1:]:
                    tab.looks.append(last)  # the page that the answer was taken from
                learned = learn and self._learn(task, url, site, key, out)
                if learn and alone and not self._reads_itself(task, url, site, key) and (saved := again.remember(task, url, out, tab)):
                    plain = again.plainly_reads(task, url, out, tab)
                    if plain or self._only_a_question(task, trace, meter, deadline):
                        self.eng.store.save_again(key, site, {**saved, "asks": not plain})
                if learn:
                    trace.record_phase("learn", time.monotonic() - t_learn)
                trace.outcome = "done"
                return result("verified", "action_like" if like else "action_cold", answer=without(out["answer"], out.get("left_out")), trace=trace, evidence=self._ev(out),
                              reused=bool(like), learned=learned)
            return self._after_failure(out, trace, tab, task, url, fallback, fallback_runner, meter, deadline, notes,
                                       result, learn)
        except BudgetExceeded as exc:
            return result("error", "unsure", reason=f"budget: {exc}")
        except AuthenticationError as exc:
            return result("error", "unsure", reason=str(exc))
        finally:
            if self._ahead is not None:  # opened for nothing
                with contextlib.suppress(Exception):
                    self._ahead.result().close()
            pool.shutdown(wait=False)
            if tab is not None:
                if login is not None and not notes.get("signed_out") and not notes.get("wrong_account"):
                    sessions.refresh(login, tab)
                tab.close()
            try:
                web.close()
            except Exception:  # noqa: BLE001
                pass

    def _reads_itself(self, task: str, url: str, site: str, key: str) -> bool:
        """Is there a saved route for this very task that finds the answer without a model?"""
        skill, _, how = self._find_route(task, url, site, key, None, 0.0, {}, allow_model=False)
        return how in ("exact", "template") and not by_model(skill.get("answer") or {})

    def _take_waited(self) -> float:
        waited, self._waited = self._waited, 0.0
        return waited

    # ---- finding and replaying a saved route --------------------------------------------------------------------------

    def _find_route(self, task: str, url: str, site: str, key: str, meter, deadline: float, notes: dict, *,
                    allow_model: bool = True, ahead: Callable[[], None] | None = None):
        store = self.eng.store
        ptr = store.load_action_pointer(key)
        if ptr:
            skill = store.load_action_skill(ptr["skill_id"])
            if skill:
                values = {n: task[a:b] for n, (a, b) in (ptr.get("spans") or {}).items()}
                if set(values) >= set(skill.get("params") or []) and self._start_ok(skill, url, values):
                    return skill, values, "exact"
        # a route can take other values only if every value steers a step; else it is good for its own task alone
        # one without steps reads the start page, in the card or the line of the value ("the capital of {country}")
        saved = [s for s in store.action_skills_for_site(site) if s.get("steps") or s.get("params")]
        skills = [s for s in saved if set(s.get("params") or []) <= acting_params(s)]
        low_task = _low(task)
        aligned = len(low_task) == len(task)
        for s, said in [(s, s["summary"]) for s in skills] + [(s, x) for s in skills for x in s.get("aliases") or []]:
            rx = template_regex(said, s.get("numbers") or [])
            m = rx.match(low_task) if rx else None
            if m and said != s["summary"] and any(len(str(v).split()) > ALIAS_WORDS for v in m.groupdict().values()):
                continue  # a gap in a loose wording that swallowed half a sentence is no value
            if m and set(s.get("params") or []) <= set(rx.groupindex):
                # take each value with the task's own capitalisation
                values = {}
                for name in s.get("params") or []:
                    a, b = m.span(name)
                    values[name] = (task[a:b] if aligned and 0 <= a < b else m.group(name)).strip()
                if not all(values.values()) or bad_transform(s, fields.whole_days(task, values)):
                    continue
                if self._start_ok(s, url, values):
                    return s, values, "template" if said == s["summary"] else "alias"
        for s in likeliest([s for s in skills if s["steps"] and says_fixed(s, task)], task, 40) if aligned else []:
            # the way is known, only the question at its end is new: a name on the page may answer it, else one look at the text
            m, names = other_question(s["summary"], low_task) or (None, [])
            values = {n: task[slice(*m.span(n))].strip() for n in s.get("params") or [] if n in m.re.groupindex} if m else {}
            if m and set(values) == set(s.get("params") or []) and all(values.values()) and self._start_ok(s, url, values) and not changes_something(s["steps"]):
                return {**s, "answer": {"kind": "fact", "names": names}}, values, "related"
        if not allow_model:  # an MCP client maps a reworded task itself (act_start with a skill_id)
            return None, {}, ""
        # one small model call to map a reworded task onto a saved route, or say how a saved route is changed for it
        whole = [s for s in skills if says_fixed(s, task)]
        starts = lambda s: same_kind(s["start_url"], url) if ":id}" in s["start_url"] else could_be(_path_key(s["start_url"]), _path_key(url))  # noqa: E731
        skills = likeliest([s for s in saved if s["steps"] and starts(s)], task, 8)  # reading the start page takes the model no longer than this
        if not skills:
            return None, {}, ""
        if ahead:
            ahead()
        # numbers for the ids and values without their names: every word the model writes takes time
        listing = [{"route": str(n), "task": s["summary"], **({"params": s.get("params") or []} if s in whole else {}),
                    "steps": [_describe(x) + _beside(x, b) for x, b in zip(s["steps"], [{}, *s["steps"]])][:14]} for n, s in enumerate(skills, 1)]
        try:
            reply = self.eng._call_llm(meter, system=ROUTE_SYSTEM, max_out=600, effort="low", tag="act_route",
                                       deadline=deadline, most_s=SHORT_S, json_schema=ROUTE_SCHEMA, schema_name="route",
                                       messages=[{"role": "user", "content": json.dumps({
                                           "new_task": task, "start_url": url, "routes": listing})}])
        except (TimeoutError, BudgetExceeded):
            raise
        except Exception as exc:  # noqa: BLE001
            notes["route_error"] = str(exc)[:200]
            return None, {}, ""
        data = (reply.get("json") or {}).get("use") or {}
        said_id = re.fullmatch(r"\s*(?:route\s*)?(\d+)\s*", str(data.get("route", data.get("like"))), re.I)  # "3", "route 3"; "-1" is none
        number = said_id[1] if said_id else ""
        pick = next((s for s, x in zip(skills, listing) if x["route"] == number), None)

        def fitted(route: dict) -> list[dict]:
            was = _GAP.sub(" ", route["summary"])
            names = names_in(was) - _words(task)
            return [self._by_name(*x, names, {*task_words(was), *names} - _words(task), _words(task)) for x in zip(route["steps"], [{}, *route["steps"]])]

        def as_like(texts: list[str], said: list[str], all_of_it: bool):
            like = self._plan(fitted(pick), texts, task)
            return ({**like, "whole": like["whole"] and all_of_it, "said": said}, {}, "like") if like else (None, {}, "")
        if pick is not None and "like" in data:
            return as_like(data.get("steps") or [], data.get("params") or [], bool(data.get("whole")))
        if pick is None or pick not in whole:
            return None, {}, ""
        params, said = pick.get("params") or [], [str(v) for v in data.get("values") or []]
        if len(said) == len(params):
            said = [w if "same" in data or w == v else "" for v, w in ((v, as_written(v.removeprefix(n + "="), task)) for n, v in zip(params, said))]
        values = {n: v for n, v in zip(params, said) if v} if len(said) == len(params) else {}
        plain = lambda t, vals: set(re.findall(r"(?<![\w.])\d[\d.,]*\b", _URL_IN_TEXT.sub(" ", functools.reduce(  # noqa: E731
            lambda x, v: x.replace(v, " "), sorted(vals, key=len, reverse=True), without_examples(t)))))
        other = plain(_GAP.sub(" ", pick["summary"]), []) != plain(task, values.values())  # "the LCM of 21 and 36" typed as it was
        if other or data.get("same") is False:
            notes["route_reject"] = "the route is for other numbers" if other else "the route reports something else"
            if not params or set(values) != set(params) or not self._start_ok(pick, url, values) or bad_transform(pick, fields.whole_days(task, values)):
                return None, {}, ""
            if changes_something(pick["steps"]):
                return None, {}, ""
            if not any(x["old"] for x in fitted(pick)):  # its steps lead there: only what the page then says is read anew
                return {**pick, "answer": {"kind": "fact", "names": []}}, values, "related"
            given = fields.whole_days(task, values)
            return as_like([str(fill_in(x, given)) if _GAP.search(x) else "" for x in (
                str(x.get("value") or "") if x["verb"] in ("fill", "choose", "goto") else str((x.get("target") or {}).get("name") or "") for x in pick["steps"])],
                [f"{n}={v}" for n, v in values.items()], True)
        if not pick.get("params") and names_in(pick["summary"]) != names_in(task):
            notes["route_reject"] = "the route is for one thing only, and the task names another"
            return None, {}, ""
        if set(values) != set(pick.get("params") or []) or not self._start_ok(pick, url, values) or bad_transform(pick, fields.whole_days(task, values)):
            notes["route_reject"] = "values not all copied from the task"
            return None, {}, ""
        if "same" in data and changes_something(pick["steps"]):
            notes["route_reject"] = "the route changes something, and only the model says that the task asks for it"
            return None, {}, ""
        if "same" in data:  # an open model's word is no proof that it asks for the same thing: the page is read, and what it says is saved with this wording
            return {**pick, "answer": {"kind": "fact", "names": []}}, values, "related"
        return pick, values, "routed"

    def _also_said(self, skill: dict, task: str, values: dict[str, str]) -> None:
        """This wording led to the saved route and its answer was found there: next time it needs no model to see that."""
        self._task = task
        said = templatize(task, values)
        words = re.findall(r"[^\W\d_]{3,}", re.sub(r"\{[^{}]*\}", " ", _URL_IN_TEXT.sub(" ", said)))
        if skill.get("secret_params") or len(words) < 2 or any(said.count("{" + n + "}") != 1 for n in skill.get("params") or []) or re.search(
                r"\}\W?\{", said) or not says_fixed(skill, task):
            return
        old = skill.get("aliases") or []
        if said != skill["summary"] and said not in old:
            self.eng.store.save_action_skill({**skill, "aliases": [said, *old][:ALIASES]})

    def _open(self, web: Web, url: str, brisk: bool = False) -> Tab:
        """The start page: the one opened while the model looked for a route, if there is one."""
        ahead, self._ahead = self._ahead, None
        if ahead is not None:
            tab = ahead.result()
            if tab.start_url == url or tab.start_url.rstrip("/") == url.rstrip("/"):
                tab.brisk = brisk
                return tab
            tab.close()
        return Tab(web, url, brisk=brisk, download_dir=self.download_dir)

    @staticmethod
    def _by_name(step: dict, before: dict, names: set[str], words: set[str], now: set[str]) -> dict:
        """A saved step as it can be used for another task, that has no longer the ``names`` and ``words``. What stood beside a control,
        or its place on the page, may be another thing's: it goes by its name and its own label ("Year:"). Where a value of
        the task or such words stood beside it (not one of many), somebody has to look, unless it is the button of the form that the
        step before filled in. ``old``: the step itself has such a word, so it needs a new text."""
        target = step.get("target") or {}
        typed, value = step["verb"] in ("fill", "choose"), _words(_GAP.sub(" ", str(step.get("value") or "")))
        step = {**step, "old": bool(names & _words(str(target.get("name"))) or words & value or typed and value - now  # "LHR", when the task says Paris
                                    or step["verb"] == "goto" and {x for x in value - now if x.isdigit() or re.search(rf"\b{x.upper()}\b", step["value"])})}
        others = lambda x: len(x) > 0 and (3 * len((words if typed else names) & x) >= len(x) or x <= words)  # noqa: E731 - a button's words may only be put another way ("Food groups")
        if not target or step["verb"] == "press" or target.get("type") == "search":
            return step
        label = str(target.get("near") or "")
        beside = [str(target.get(k) or "") for k in ("near", "within")]
        own = ("near", "nth", "count") if label.endswith(":") and not _GAP.search(label) else ()
        return {**step, "target": {k: target[k] for k in ("role", "name", "tag", "type", "plain", "frame", "lead", *own) if k in target},
                "look": any(_GAP.search(x) or others(_words(x)) for x in beside) and not _forms_own(step, before)}

    @staticmethod
    def _plan(steps: list[dict], texts: list[str], task: str) -> dict[str, Any] | None:
        """Saved steps as ``texts`` change them, up to the first that may do more than look something up: that is not done on
        the word of a small planning call, nor after a step that somebody else did. ``whole``: that is all of them."""
        plan: list[tuple[dict, str]] = []
        for step, text in zip(steps, map(str, texts)):
            target, verb = step.get("target") or {}, step["verb"]
            if verb == "keep" or step.get("look") or step.get("old") and not text:
                text = "?"
            step = {k: step[k] for k in ("verb", "target", "value", "after", "before", "sends", "asks", "commits", "target2", "value_from_page", "of") if step.get(k)}
            if verb == "goto" and text != "?":
                was, to = step["value"], text or step["value"]
                if (step.get("before") or "").partition("?")[0] == _path_key(step["value"]).partition("?")[0]:  # the same page in another order: whatever page that is now
                    step["moved"] = urlsplit(to).path not in ("", urlsplit(was).path)
                    was, to = urlsplit(was).query, urlsplit(to).query
                    text = "?" + to
                if any(x not in _words(task) or re.fullmatch(r"\d\d?", x) and not re.search(rf"\d\.{x}(?!\d)|(?<!\d){x}\.\d", task) for x in _words(to) - _words(was)):
                    break  # an address made up for the occasion: "3 towns" does not make /vote/3 the right vote
            if text != "?":
                name = text if text and verb not in ("fill", "choose", "goto") else str(target.get("name") or "")
                name = re.sub(r"^\W*(?:next|previous)\b", "", name, flags=re.I) if target.get("role") == "link" else name
                if step.get("target2") or step.get("value_from_page") or _GAP.search(text or f'{target.get("name")} {step.get("value")}') or not only_reads(
                        {"steps": [{**step, "target": {**target, "name": name}, "sends": step.get("sends") and not step.get("asks")}]}):
                    break
            plan.append((step, text))
        whole = len(plan) == len(texts)
        while plan and plan[-1][1] == "?":  # nothing follows: that is an ordinary turn
            plan.pop()
            whole = False
        return {"plan": plan, "whole": whole} if plan else None

    def _go_on(self, tab: Tab, plan: list[tuple[dict, str]], trace: Trace, recorded: list[dict], history: list[str]) -> tuple[bool, dict | None]:
        """Do the planned steps up to the next one that needs a look, as if the model had just given them. What does not
        work out ends the plan. Returns (all done, a result to stop with)."""
        while plan and plan[0][1] != "?":
            step, text = plan.pop(0)
            verb, el = step["verb"], None
            if step.get("of") and not text and _path_key(tab.url()) == step.get("before") and not tab.wait_until(lambda _u, t: same_text(t) == step["of"], 2.0):  # noqa: B023
                plan.insert(0, (step, "?"))
                return False, None
            if step.get("target"):
                el = self._spot(tab, step, "" if verb in ("fill", "choose") else text, 9000 + len(recorded))
                if el is None:
                    history.append(f"- {_describe(step)}" + (f" ({text})" if text and verb not in ("fill", "choose") else "") + ": not found; nothing done")
                    plan.clear()
                    return False, None
            value = text if text and (verb in ("fill", "choose") or el is None) else str(step.get("value") or "")
            if step.get("moved") and urlsplit(tab.url()).path == urlsplit(step["value"]).path:  # no step before this one led to the other page
                plan.clear()
                return False, None
            if value.startswith("?") and verb == "goto":
                value = tab.url().partition("#")[0].partition("?")[0] + value
            web = tab.session._web
            allowed, web._approved, tab.confirm = (web._approved, tab.confirm), False, None  # a yes was for the task: a planned step sends nothing and asks nobody
            try:
                ok, stop = self._run_batch(tab, {"url": tab.url(), "els": [el] if el else []}, [{"verb": verb, "el": el["i"] if el else -1, "value": value}],
                                           trace, recorded, history, offers=not plan or plan[0][1] == "?" or (plan[0][0].get("target") or {}).get("role") in ("option", "menuitem"))
            finally:
                web._approved, tab.confirm = allowed
            if stop and stop.get("approval"):  # the page may try again by itself: this run goes no further, or it is sent twice
                trace.failure, trace.outcome, trace.confirm = "planned_send", "", None
                stop = {"ok": False, "why": "a saved step wanted to send something this time"}
            then, now = ({"url", "appear", "gone"} & set((s.get("after") or {}) if s else ()) for s in (step, (recorded or [None])[-1]))
            if stop or not ok or then and (not now or "url" in then - now):  # it did not do what it did for the saved task
                plan.clear()
                return False, stop
        return not plan, None

    @staticmethod
    def _spot(tab: Tab, step: dict, text: str, no: int) -> dict | None:
        """The one element on the page that a planned step is about; ``text``: what it is called this time."""
        spec = {k: v for k, v in step["target"].items() if not _GAP.search(json.dumps(v))}
        if text:
            spec = {"role": spec.get("role"), "name": text, "near": "", "cands": [], "tag": "", "plain": spec.get("plain"), "frame": spec.get("frame")}
        end = time.monotonic() + 2.0
        while True:
            if (tab.refind if text else tab.renumber)(spec, no) and (el := tab.live_spec(no)):
                return {"i": no, **el, **{k: spec[k] for k in ("frame", "plain") if spec.get(k)}}
            if text:  # "Magnesium" for "Magnesium (Mg)", or the other way about; "Kettle" is not "Kettle Pro"
                bare = lambda x: _low(re.sub(r"\s*\([^()]*\)$", "", x))  # noqa: E731
                lead = _low(text.removesuffix("...")) + " " if text.endswith(" ...") and step["target"].get("lead") else None  # "1940 ..." as in "1940 (13th)"
                rest = lambda n, a: set(re.findall(r"[^\W\d_]{3,}", _low(n)[len(a):]))  # noqa: E731 - "(13th)", not "Qualifiers for juniors"
                like = [e for e in tab.observe()["els"] if e["role"] == spec["role"] and (
                    _low(e["name"]).startswith(lead) and rest(e["name"], lead) <= rest(step["target"]["name"], step["target"]["lead"]) if lead else bare(e["name"]) == _low(text) or _low(e["name"]) == bare(text))]
                if len(like) == 1:
                    return like[0]
            if time.monotonic() > end:
                return None
            tab.on(lambda t: t.wait_for_timeout(200))

    @staticmethod
    def _start_ok(skill: dict, url: str, values: dict) -> bool:
        if ":id}" in (skill.get("start_url") or ""):
            return same_kind(skill["start_url"], url)
        start = fill_in(skill.get("start_url") or "", values)
        return _low(_path_key(start) + page_in(start)) == _low(_path_key(url) + page_in(url)) and site_of(start) == site_of(url)

    def _replay_parallel_legs(
        self,
        web: Web,
        skill: dict,
        values: dict,
        trace: Trace,
        legs: list[dict[str, Any]],
        *,
        by_position: bool,
        exact: bool,
        pick: Callable | None,
        begin: str,
        headed: bool,
    ) -> tuple[Tab | None, bool, str, bool] | None:
        """Execute independent read-only legs concurrently on separate tabs.

        Returns:
          - ``(final_tab, True, "", False)`` when all legs finished (caller runs final answer verification on ``final_tab``).
          - ``(final_tab, False, why, False)`` when non-final legs succeeded and the final leg failed (repair from ``final_tab``).
          - ``(None, False, why, True)`` on hard stop (approval/external/frozen) that must not be retried sequentially.
          - ``None`` when a non-final leg failed softly and the caller should fall back to normal sequential replay.
        """
        t_start = time.monotonic()
        abandon_lock = threading.Lock()
        abandoned = False

        def run_leg(leg: dict[str, Any]) -> dict[str, Any]:
            is_final = bool(leg["is_final"])
            # Every leg runs read-only on its own isolated Web instance so no worker (even a timed-out one) can mutate caller's ``web``.
            leg_web = Web(
                getattr(web, "_goal", "") or leg["start_url"],
                commit_approved=False,
                deadline=getattr(web, "_deadline", None),
                fresh=True,
                choice=getattr(web, "_choice", None),
            )
            if is_final:
                leg_web.pictures = bool(getattr(web, "pictures", False))
            leg_trace = Trace(
                mode="replay",
                task_hash=trace.task_hash,
                site=trace.site,
                start_url=leg["start_url"],
                planned_steps=len(leg["steps"]),
            )
            leg_tab: Tab | None = None
            keep_tab = False
            try:
                on_page = {(st.get("after") or {}).get("url") for st in leg["steps"]} <= {None, "", _path_key(leg["start_url"])}
                # Do not steal caller's self._ahead (which belongs to caller's web, not leg_web).
                leg_tab = Tab(leg_web, leg["start_url"], brisk=not on_page, download_dir=self.download_dir)
                leg_tab._owns_web = True
                leg_tab.brisk = True
                leg_tab.said_numbers = re.findall(r"\d+(?:[.,]\d+)*", _GAP.sub(" ", _URL_IN_TEXT.sub(" ", skill.get("summary") or "")))
                if skill.get("seen"):
                    leg_tab.load_pictures()
                if leg["steps"] and leg["steps"][0]["verb"] != "goto":
                    leg_tab.ready()
                # Check leg-0 begin heading/address guards
                if leg["index"] == 0 and begin:
                    told = _low(" ".join(leg_tab.state()) + " " + re.sub(r"[-_/+]|%20", " ", leg_tab.url()))
                    here = [v for n, v in values.items() if n not in (skill.get("about") or [])]
                    at, path = urlsplit(skill["start_url"]).path, unquote(urlsplit(begin).path)
                    other = [] if _low(unquote(fill_in(at, values))) == _low(path) else [v for n, v in values.items() if "{" + n in at and "{" + n + ":id}" not in at]
                    if not all(re.search(_bounded(_low(v)), told) for v in here) or headed and here and not leg_tab.is_headed(here) or not all(
                            names_page(v, leg_tab.head()) or whole_in(v, path) for v in other) or skill.get("titled") and (headed or other) and not any(
                            is_title(v, leg_tab.head()) for v in values.values()):
                        return {"ok": False, "why": "off_route", "failed_at": 0, "trace": leg_trace, "tab": None, "kept": [], "picked": {}}
                # Validate split goto destination against recorded after-URL and own_page heading guards.
                goto_step = leg.get("goto_step")
                if goto_step:
                    cur_u, cur_t = leg_tab.state()
                    if (goto_step.get("after") or {}).get("url") and not check_after(
                            goto_step, cur_u, cur_t, values, ids_follow=chosen_by_task(goto_step)):
                        return {"ok": False, "why": "no_change", "failed_at": 0, "trace": leg_trace, "tab": None, "kept": [], "picked": {}}
                    if not exact and own_page({"start_url": goto_step.get("value")}) and not leg_tab.is_headed(
                            [str(v) for n, v in values.items() if "{" + n in str(goto_step.get("value") or "")]):
                        return {"ok": False, "why": "off_route", "failed_at": 0, "trace": leg_trace, "tab": None, "kept": [], "picked": {}}

                steps = leg["steps"]
                offset = int(leg["offset"])
                landed: tuple[str, str] | None = None
                follow = False
                i = 0
                while i < len(steps):
                    step = steps[i]
                    t0 = time.monotonic()
                    who = self._named_by(step, values)
                    if who and (known := (skill.get("picks") or {}).get(who, {}).get(str(offset + i))):
                        step = {**step, "target": known, "picked": True}
                    if step["verb"] == "keep":
                        ok = self._keep_again(leg_tab, skill, step, values, by_position, exact)
                        leg_trace.add(verb="keep", value=fill_in(step["value"], values), ok=ok, check="passed" if ok else "answer_missing",
                                      ms=round((time.monotonic() - t0) * 1000), url=self._url(leg_tab))
                        if ok:
                            i += 1
                            continue
                        keep_tab = is_final
                        return {"ok": False, "why": "answer_missing", "failed_at": i, "trace": leg_trace,
                                "tab": leg_tab if is_final else None, "kept": list(leg_tab.kept), "picked": dict(leg_tab.picked)}
                    try:
                        if step["verb"] == "wait" and self._ready(leg_tab, steps, i, values):
                            ok, why, info = True, "", {"how": "no need to wait"}
                        elif step.get("of") and not leg_tab.wait_until(lambda _u, t: same_text(t) == step["of"], 2.0):  # noqa: B023
                            ok, why, info = False, "list_changed", {}
                        elif self._out_of_the_way(leg_tab, steps, i, values):
                            ok, why, info = True, "", {"how": "not in the way"}
                        else:
                            do = functools.partial(run_step, leg_tab, values=values, check=True, branches=[],
                                                   ids_follow=follow, landed=landed, prev=steps[i - 1] if i else None,
                                                   cleared=False)
                            ok, why, info = do(step)
                            if not ok and why in ("target_missing", "target_ambiguous") and who and is_final and pick and (
                                    it := pick(leg_tab, steps[i], values)):
                                step = it
                                ok, why, info = do(step)
                                info["how"] = "asked which"
                                if ok:
                                    leg_tab.picked[i] = (who, step)
                        landed = info.pop("landed", None) or landed
                    except NeedsApproval as exc:
                        ok, why, info = False, "approval", {"error": str(exc)[:200]}
                        leg_trace.confirm = getattr(exc, "about", None)
                    except BrowserStuck as exc:
                        ok, why, info = False, "frozen", {"error": str(exc)[:200]}
                    except Exception as exc:  # noqa: BLE001
                        ok, why, info = False, "external" if is_external(exc) else "step_error", {"error": str(exc)[:200]}
                        if why == "step_error" and (step.get("after") or {}).get("url") and _path_matches(
                                step["after"]["url"], self._url(leg_tab), values, ids_follow=follow or chosen_by_task(step)) and not \
                                _path_matches(step.get("before") or "", self._url(leg_tab), values, ids_follow=follow):
                            ok, why = True, ""
                    leg_trace.add(verb=step["verb"], target=step.get("target"), value=fill_in(step.get("value"), values),
                                  ok=ok, check=why or "passed", ms=round((time.monotonic() - t0) * 1000), url=self._url(leg_tab), **info)
                    if not ok and self._not_needed(leg_tab, steps, i, why, values, follow or chosen_by_task(step)):
                        leg_trace.steps[-1].update(ok=True, check="passed", how="not needed")
                        follow = follow or chosen_by_task(step)
                        i += 2 if why == "no_change" else 1
                        continue
                    if not ok and why == "no_change" and i + 1 < len(steps) and self._jumped(leg_tab, steps[i + 1], step, values):
                        leg_trace.steps[-1].update(ok=True, check="passed", how="went straight to the next page")
                        follow = True
                        i += 2
                        continue
                    if not ok:
                        keep_tab = is_final and why not in ("approval", "external", "frozen")
                        return {"ok": False, "why": why, "failed_at": i, "trace": leg_trace,
                                "tab": leg_tab if keep_tab else None, "kept": list(leg_tab.kept), "picked": dict(leg_tab.picked)}
                    if step["verb"] == "goto" and not exact and own_page({"start_url": step.get("value")}) and not leg_tab.is_headed(
                            [str(v) for n, v in values.items() if "{" + n in str(step.get("value") or "")]):
                        keep_tab = is_final
                        return {"ok": False, "why": "off_route", "failed_at": i, "trace": leg_trace,
                                "tab": leg_tab if is_final else None, "kept": list(leg_tab.kept), "picked": dict(leg_tab.picked)}
                    follow = follow or chosen_by_task(step) or bool(step.get("typed")) and not _path_matches(
                        step["after"]["url"], leg_tab.state()[0], values)
                    i += 1
                keep_tab = is_final
                return {"ok": True, "why": "", "failed_at": None, "trace": leg_trace,
                        "tab": leg_tab if is_final else None, "kept": list(leg_tab.kept), "picked": dict(leg_tab.picked),
                        "end_url": self._url(leg_tab), "end_follow": follow, "end_landed": landed}
            except NeedsApproval as exc:
                leg_trace.confirm = getattr(exc, "about", None)
                leg_trace.add(verb="goto", value=leg["start_url"], ok=False, check="approval", ms=0, url=leg["start_url"], error=str(exc)[:200])
                return {"ok": False, "why": "approval", "failed_at": 0, "trace": leg_trace, "tab": None, "kept": [], "picked": {}}
            except BrowserStuck as exc:
                leg_trace.add(verb="goto", value=leg["start_url"], ok=False, check="frozen", ms=0, url=leg["start_url"], error=str(exc)[:200])
                return {"ok": False, "why": "frozen", "failed_at": 0, "trace": leg_trace, "tab": None, "kept": [], "picked": {}}
            except Exception as exc:  # noqa: BLE001
                why = "external" if is_external(exc) else "open_failed"
                leg_trace.add(verb="goto", value=leg["start_url"], ok=False, check=why, ms=0, url=leg["start_url"], error=str(exc)[:200])
                return {"ok": False, "why": why, "failed_at": 0, "trace": leg_trace, "tab": None, "kept": [], "picked": {}}
            finally:
                with abandon_lock:
                    if abandoned:
                        keep_tab = False
                if leg_tab is not None and not keep_tab:
                    with contextlib.suppress(Exception):
                        leg_tab.close()
                if not keep_tab:
                    with contextlib.suppress(Exception):
                        leg_web.close()

        def _close_abandoned(f: Future) -> None:
            try:
                res = f.result()
                if isinstance(res, dict) and (t := res.get("tab")) is not None:
                    t.close()
            except Exception:  # noqa: BLE001
                pass

        leg_pool = ThreadPoolExecutor(len(legs))
        futs = [leg_pool.submit(run_leg, leg) for leg in legs]
        leg_outcomes: list[dict[str, Any]] = []
        wait_limit = max(5.0, (getattr(web, "_deadline", None) or (time.monotonic() + 60.0)) - time.monotonic() + 5.0)
        try:
            for leg, fut in zip(legs, futs):
                left = max(0.5, wait_limit - (time.monotonic() - t_start))
                try:
                    leg_outcomes.append(fut.result(timeout=left))
                except Exception as exc:  # noqa: BLE001
                    with abandon_lock:
                        abandoned = True
                    fut.add_done_callback(_close_abandoned)
                    leg_outcomes.append({"ok": False, "why": "open_failed", "failed_at": 0, "trace": Trace(mode="replay"),
                                         "tab": None, "kept": [], "picked": {}, "error": str(exc)[:200]})
        finally:
            leg_pool.shutdown(wait=False)

        final_outcome = leg_outcomes[-1]
        final_tab: Tab | None = final_outcome.get("tab")

        # Hard stop in any leg (approval/external/frozen): preserve failing leg's trace/index and never retry sequentially.
        for leg, outcome in zip(legs, leg_outcomes):
            if not outcome["ok"] and outcome["why"] in ("approval", "external", "frozen"):
                if final_tab is not None:
                    with contextlib.suppress(Exception):
                        final_tab.close()
                if outcome["trace"].confirm:
                    trace.confirm = outcome["trace"].confirm
                for st_row in outcome["trace"].steps:
                    trace.add(**{k: v for k, v in st_row.items() if k not in ("i", "at")})
                if not trace.steps:
                    trace.add(verb="goto", value=leg["start_url"], ok=False, check=outcome["why"], ms=0,
                              url=leg["start_url"], error=outcome.get("error") or outcome["why"])
                trace.failed_at = int(leg["offset"]) + int(outcome["failed_at"] or 0)
                trace.failure = outcome["why"]
                return None, False, outcome["why"], True

        # If any non-final leg failed softly, OR a split goto's recorded ``before`` page did not match the previous leg's end URL,
        # close final_tab and fall back cleanly to sequential replay (caller's ``web`` was never mutated by any worker).
        before_mismatch = False
        for prev_outcome, leg in zip(leg_outcomes, legs[1:]):
            goto_step = leg.get("goto_step") or {}
            if prev_outcome["ok"] and goto_step.get("before"):
                prev_url = str(prev_outcome.get("end_url") or "")
                if not prev_url or not (
                    _same_page(goto_step["before"], prev_outcome.get("end_landed"), prev_url)
                    or _path_matches(goto_step["before"], prev_url, values, ids_follow=bool(prev_outcome.get("end_follow")))
                ):
                    before_mismatch = True
                    break
        if any(not o["ok"] for o in leg_outcomes[:-1]) or before_mismatch:
            if final_tab is not None:
                with contextlib.suppress(Exception):
                    final_tab.close()
            return None

        # All non-final legs succeeded! Merge kept values, global picks, and trace steps in exact leg order.
        combined_kept: list[dict[str, str]] = []
        combined_picked: dict[int, tuple[str, dict]] = {}
        trace.open_s = round(time.monotonic() - t_start, 2)
        for leg, outcome in zip(legs, leg_outcomes):
            if leg.get("goto_step") is not None:
                trace.add(verb="goto", value=leg["start_url"], ok=True, check="passed", ms=0, url=leg["start_url"], how="parallel leg")
            for st_row in outcome["trace"].steps:
                trace.add(**{k: v for k, v in st_row.items() if k not in ("i", "at")})
            combined_kept.extend(outcome["kept"])
            for local_idx, pick_item in outcome["picked"].items():
                combined_picked[int(leg["offset"]) + int(local_idx)] = pick_item
        if final_tab is not None:
            final_tab.kept = combined_kept
            final_tab.picked = combined_picked

        if not final_outcome["ok"]:
            if final_tab is not None:
                # Re-attach caller's send/confirm policy only after the final leg has settled and been accepted for repair.
                final_tab.web._approved = bool(getattr(web, "_approved", False))
                orig_confirm = getattr(web, "confirm", None)
                if orig_confirm is not None:
                    def _sync_confirm(about: dict[str, Any], _orig=orig_confirm, _fw=final_tab.web) -> bool:
                        ok_c = _orig(about)
                        _fw._deadline = web._deadline
                        return ok_c
                    final_tab.confirm = final_tab.web.confirm = _sync_confirm
                    final_tab.web._stops = final_tab.stops
            trace.failed_at = int(legs[-1]["offset"]) + int(final_outcome["failed_at"] or 0)
            trace.failure = final_outcome["why"]
            trace.sent = list(final_tab.sent) if final_tab is not None else []
            return final_tab, False, final_outcome["why"], False

        return final_tab, True, "", False

    def _replay(self, web: Web, skill: dict, values: dict, trace: Trace, alts: list[dict] | None = None,
                by_position: bool = False, exact: bool = False, account: str = "", pick: Callable | None = None, tab: Tab | None = None, start: int = 0, begin: str = "", headed: bool = False,
                early: Callable[[Tab, str, str, str], None] | None = None):
        """Do the saved steps and read the answer. ``tab``, ``start``: the page as it is after the steps before ``start``.
        ``begin``: the page of the thing the task names, where the client knows its address: it has to say the values,
        and with ``headed`` (the address has the site's own number for the thing in it) in its heading.
        ``early``: asks the model to read the page while the answer is still waited for."""
        alts = list(alts or [])
        if tab is not None:
            trace.failed_at, trace.failure, tab.brisk = None, "", True
        parallel_done = False
        if (
            tab is None
            and start == 0
            and not account
            and not alts
            and "pieces" not in skill
            and not getattr(web, "_state", None)
            and not getattr(web, "basic", None)
            and getattr(web, "held", None) is None
            and not no_such_part(skill, values)
            and not other_make(skill.get("makes") or {}, values, self._task)
            and not any(len({_low(values.get(n)) for n in names}) > 1 for names in skill.get("alike") or [])
            and (legs := split_parallel_legs(skill, values, begin=begin)) is not None
        ):
            par = self._replay_parallel_legs(
                web, skill, values, trace, legs,
                by_position=by_position, exact=exact, pick=pick, begin=begin, headed=headed,
            )
            if par is not None:
                tab, par_ok, par_why, _hard = par
                if not par_ok:
                    return tab, False, par_why, None, "", skill
                parallel_done = True
        if not parallel_done:
            try:
                t0 = time.monotonic()
                on_page = {(st.get("after") or {}).get("url") for st in skill["steps"]} <= {None, "", _path_key(skill["start_url"])}
                if tab is None:
                    tab = self._open(web, begin or fill_in(skill["start_url"], values), brisk=not on_page)
                    tab.brisk = True
                    if account:
                        tab.account = account
                    trace.open_s = round(time.monotonic() - t0, 2)
            except Exception as exc:  # noqa: BLE001
                trace.failed_at, trace.failure = 0, "external" if is_external(exc) else "open_failed"
                return None, False, trace.failure, None, "", skill
            tab.said_numbers = re.findall(r"\d+(?:[.,]\d+)*", _GAP.sub(" ", _URL_IN_TEXT.sub(" ", skill.get("summary") or "")))
            if skill.get("seen"):  # it was learned with the images loaded, and something may show only then
                tab.load_pictures()
            if skill["steps"] and skill["steps"][0]["verb"] != "goto" and not start:
                tab.ready()
            if begin:
                told = _low(" ".join(tab.state()) + " " + re.sub(r"[-_/+]|%20", " ", tab.url()))
                here = [v for n, v in values.items() if n not in (skill.get("about") or [])]  # for those see _is_about
                at, path = urlsplit(skill["start_url"]).path, unquote(urlsplit(begin).path)
                # an address that is not just what the route's own would be ("...-by-ernest-bramah-jr") may be another one's
                other = [] if _low(unquote(fill_in(at, values))) == _low(path) else [v for n, v in values.items() if "{" + n in at and "{" + n + ":id}" not in at]
                if not all(re.search(_bounded(_low(v)), told) for v in here) or headed and here and not tab.is_headed(here) or not all(
                        names_page(v, tab.head()) or whole_in(v, path) for v in other) or skill.get("titled") and (headed or other) and not any(
                        is_title(v, tab.head()) for v in values.values()):
                    trace.failed_at, trace.failure = 0, "off_route"
                    return tab, False, "off_route", None, "", skill
            if not start:
                if no_such_part(skill, values) or other_make(skill.get("makes") or {}, values, self._task) or any(
                        len({_low(values.get(n)) for n in names}) > 1 for names in skill.get("alike") or []):
                    trace.failed_at, trace.failure = 0, "off_route"
                    return tab, False, "off_route", None, "", skill
                if as_typed(skill["steps"]):  # its scripts have to be there for the typing, and the example it shows is no answer
                    tab.brisk = False
                    tab.wait_loaded()
                    tab.settle()
                    tab.brisk, (tab.began, tab.start_text) = True, tab.state()
                tab.stood = [v for sk in [skill, *alts] for v in self._stood(tab, sk, values)]  # a counter that says 0 until the text is in
        before, i = tab.stood, len(skill["steps"]) if parallel_done else start
        boxes = [n for n, s in enumerate(skill["steps"]) if s["verb"] in ("fill", "choose")]
        shows = lambda text: [x for x in text.split("\n") if not any(x.startswith(f"Box {json.dumps(n, ensure_ascii=False)}:") for n in typed_in)]  # noqa: E731
        typed_in = {fill_in((skill["steps"][n].get("target") or {}).get("name") or "", values) for n in boxes}
        before_last = None  # what a page that works out its result at every box showed before the last one
        landed: tuple[str, str] | None = None  # the page a link was followed to: as recorded, as it is
        if start and (led := (skill["steps"][start - 1].get("after") or {}).get("url")):
            landed = (led, tab.url())
        asis = not start
        follow = start > 0  # once a link chosen by a task value was followed, ids in addresses follow that value
        while i < len(skill["steps"]):
            step = skill["steps"][i]
            # other saved routes that did exactly this so far and this step too, but saw something else come of it
            twins = [a for a in alts if len(a["steps"]) > i and all(same_step(x, y) for x, y in zip(a["steps"][: i + 1], skill["steps"][: i + 1]))]
            t0 = time.monotonic()
            if len(boxes) > 1 and i == boxes[-1] == len(skill["steps"]) - 1:
                tab.wait_until(lambda _u, t: shows(t) != shows(tab.start_text), 0.6)
                before_last = shows(tab.state()[1])
            who = self._named_by(step, values)
            if who and (known := (skill.get("picks") or {}).get(who, {}).get(str(i))):
                step = {**step, "target": known, "picked": True}
            if step["verb"] == "keep":
                ok = not any(s.get("how") == BROUGHT for s in trace.steps) and self._keep_again(tab, skill, step, values, by_position, exact)
                trace.add(verb="keep", value=fill_in(step["value"], values), ok=ok, check="passed" if ok else "answer_missing",
                          ms=round((time.monotonic() - t0) * 1000), url=self._url(tab))
                if ok:
                    i += 1
                    continue
                trace.failed_at, trace.failure = i, "answer_missing"
                trace.sent = list(tab.sent)
                return tab, False, "answer_missing", None, "", skill
            try:
                if step["verb"] == "wait" and self._ready(tab, skill["steps"], i, values):
                    ok, why, info = True, "", {"how": "no need to wait"}
                elif step.get("of") and not tab.wait_until(lambda _u, t: same_text(t) == step["of"], 2.0):  # noqa: B023
                    ok, why, info = False, "list_changed", {}
                elif self._out_of_the_way(tab, skill["steps"], i, values):
                    ok, why, info = True, "", {"how": "not in the way"}
                else:
                    pick_miss = None
                    miss_fired = False
                    pick_consumed = False
                    if who and pick and not step.get("commits") and self._spec_waste < MAX_SPEC_WASTE:
                        pick_kw = getattr(pick, "keywords", None) or {}
                        if all(k in pick_kw for k in ("task", "meter", "deadline")):
                            def _on_miss(t: Tab, _sp: dict) -> None:
                                nonlocal miss_fired
                                miss_fired = self._pick_early(
                                    t, skill["steps"][i], values,
                                    task=pick_kw["task"], meter=pick_kw["meter"], deadline=pick_kw["deadline"],
                                )
                            pick_miss = _on_miss
                    do = functools.partial(run_step, tab, values=values, check=True, branches=[a["steps"][i] for a in twins],
                                           ids_follow=follow, landed=landed, prev=skill["steps"][i - 1] if i else None,
                                           then=skill["steps"][i + 1] if not exact and listed_for_another(skill["steps"], i) else None,
                                           cleared=bool(step.get("commits")))  # yes was said to these before the start
                    try:
                        ok, why, info = do(step, on_miss=pick_miss)
                        if not ok and why in ("target_missing", "target_ambiguous") and who and pick and not step.get("commits"):
                            pick_consumed = True
                            it = pick(tab, skill["steps"][i], values)
                            if it:
                                step = it
                                ok, why, info = do(step)
                                info["how"] = "asked which"
                                if ok:
                                    tab.picked[i] = (who, step)
                    finally:
                        if miss_fired and not pick_consumed:
                            self._spec_waste += 1
                landed = info.pop("landed", None) or landed
                asis = asis and ok and bool(info.get("stood"))
                if asis and i == len(skill["steps"]) - 1:  # the page came as the steps leave it: what it showed from the start is the answer to them
                    tab.start_text, tab.stood, before = "", [], []
            except NeedsApproval as exc:
                ok, why, info = False, "approval", {"error": str(exc)[:200]}
                trace.confirm = getattr(exc, "about", None)
            except BrowserStuck as exc:
                ok, why, info = False, "frozen", {"error": str(exc)[:200]}
            except Exception as exc:  # noqa: BLE001
                ok, why, info = False, "external" if is_external(exc) else "step_error", {"error": str(exc)[:200]}
                if why == "step_error" and (step.get("after") or {}).get("url") and _path_matches(
                        step["after"]["url"], self._url(tab), values, ids_follow=follow or chosen_by_task(step)) and not \
                        _path_matches(step.get("before") or "", self._url(tab), values, ids_follow=follow):
                    ok, why = True, ""  # the click was reported late, but the page it leads to is open
            if _is_secret(step.get("target")):
                trace.hide.extend(str(values[n]) for n in re.findall(r"\{(\w+)(?::\w+)?\}", str(step.get("value") or "")) if n in values)
            trace.add(verb=step["verb"], target=step.get("target"), value=fill_in(step.get("value"), values) if not
                      _is_secret(step.get("target")) else "(secret)", ok=ok, check=why or "passed",
                      ms=round((time.monotonic() - t0) * 1000), url=self._url(tab), **info)
            if not ok and self._not_needed(tab, skill["steps"], i, why, values, follow or chosen_by_task(step)):
                # an advert that did not come up this time, or a banner that is not there: go on after it
                trace.steps[-1].update(ok=True, check="passed", how="not needed")
                follow = follow or chosen_by_task(step)
                i += 2 if why == "no_change" else 1
                continue
            if not ok and why == "no_change" and i == len(skill["steps"]) - 1 and "pieces" not in skill and not any(s.get("how") == BROUGHT for s in trace.steps) and (
                    skill.get("answer") or {}).get("kind") != "fact" and not skill.get("shown") and (got := self._elsewhere(tab, skill, step, values, exact)):
                trace.steps[-1].update(ok=True, check="passed", how="another page, the same words")
                trace.sent = list(tab.sent)
                return tab, True, "", *got, skill
            if not ok and why == "no_change" and i + 1 < len(skill["steps"]) and self._jumped(tab, skill["steps"][i + 1], step, values):
                trace.steps[-1].update(ok=True, check="passed", how="went straight to the next page")
                follow = True
                i += 2
                continue
            if not ok and why == "no_change" and (hit := self._from_results(tab, skill["steps"], i, values)):
                i, step, ok = i + (hit is skill["steps"][min(i + 1, len(skill["steps"]) - 1)]), hit, True
                trace.steps[-1].update(ok=True, check="passed", how="a list of results")
                trace.add(verb="click", target=hit["target"], ok=True, check="passed", how="the result of that name", url=self._url(tab))
            if not ok:
                trace.failed_at, trace.failure = i, why
                trace.sent = list(tab.sent)
                return tab, False, why, None, "", skill
            if step["verb"] == "goto" and not exact and own_page({"start_url": step.get("value")}) and not tab.is_headed(
                    [str(v) for n, v in values.items() if "{" + n in step["value"]]):
                trace.failed_at, trace.failure = i, "off_route"  # the site's own number in that address is of another thing
                return tab, False, "off_route", None, "", skill
            follow = follow or chosen_by_task(step) or bool(step.get("typed")) and not _path_matches(
                step["after"]["url"], tab.state()[0], values)
            if info.get("branch") is not None:
                skill = twins[info["branch"]]  # carry on along the branch the page took
                trace.steps[-1]["branch"] = skill["skill_id"]
                trace.planned_steps = len(skill["steps"])
            i += 1
        if "pieces" in skill:  # the first part of another task: what it shows is for the model to read
            trace.sent = list(tab.sent)
            return tab, True, "", None, "", skill
        reacted = True
        if not (skill.get("answer") or {}).get("fresh") and on_start(tab) and any(
                s["verb"] in ("fill", "choose") for s in skill["steps"]):
            # The answer may already have stood on the start page (a list that gets filtered, perhaps a moment after the
            # typing): it counts only once the page has answered what was typed, and has come to rest.
            reacted = tab.wait_until(lambda _u, t: t != tab.start_text, 3.0)
            tab.settle(quiet_ms=600)
        if as_typed(skill["steps"]) and not start and on_start(tab) and not tab.wait_until(lambda _u, t: t != tab.start_text, 3.0):
            trace.failed_at, trace.failure, trace.sent = len(skill["steps"]), "answer_missing", list(tab.sent)
            return tab, False, "answer_missing", None, "", skill  # it did not answer what was typed: it still shows its own example
        if before_last not in (None, shows(tab.start_text)):  # it answered the boxes before: what it shows may still be their answer
            tab.wait_until(lambda _u, t: shows(t) != before_last, 3.0)
        trace.sent = list(tab.sent)
        if not (skill["steps"] and (skill["steps"][-1].get("after") or {}).get("url")):
            tab.brisk = False
            tab.settle()  # a result that appears within the page may come from anywhere
        tab.catch_up()
        if any(s.get("how") == BROUGHT for s in trace.steps):  # the page may be about something else: whoever reads it looks for himself
            trace.failed_at, trace.failure = len(skill["steps"]), "answer_missing"
            return tab, False, "answer_missing", None, "", skill
        spec = skill.get("answer") or {}
        for_model = by_model(spec)
        if (spec.get("list") or {}).get("more"):
            rows, off = tab.read_on(dict(spec["list"]), web._left(120.0)) if reacted and (exact or by_position) else ([], "")
            trace.add(verb="read", ok=bool(rows), check=off or "passed", how="to the end")
            if rows:
                table = {"names": [fill_in(n, values) for n in spec["names"]], "rows": rows}
                try:
                    if any(p["how"] in ("lowest", "highest") for p in spec.get("pick") or []) and choose.places(self._task) != choose.places(str(skill.get("summary") or "")):
                        raise ValueError("another place in the order is asked for")
                    line = self._chosen(table, [{**p, "by": fill_in(p["by"], values), "value": fill_in(p["value"], values)} for p in spec.get("pick") or []], spec.get("top") or 0)
                    tab.table = several.as_data(table)
                    return tab, True, "", several.in_words(table), line, skill
                except ValueError as exc:
                    trace.steps[-1].update(ok=False, check=str(exc))
            trace.failed_at, trace.failure = len(skill["steps"]), "answer_missing"
            if tab.strayed:  # in the middle of the list: whoever carries on starts afresh
                tab.act("goto", "", begin or fill_in(skill["start_url"], values))
                tab.settle()
                tab.strayed, trace.failed_at = False, 0
            return tab, False, "answer_missing", None, "", skill
        typed = on_start(tab) and any(s["verb"] in ("fill", "choose") for s in skill["steps"])
        cands = [c for c in [skill, *(a for a in alts if len(a["steps"]) == len(skill["steps"]) and all(same_step(x, y) for x, y in zip(a["steps"], skill["steps"])))]
                 if (not best_by_place(c, True) or c["answer"].get("page") if exact else not best_by_place(c)) and not compared_pages(c)]
        end = time.monotonic() + (0 if for_model or not cands else ANSWER_WAIT_S)
        none = lambda x: re.fullmatch(r"\D*0(?:[.,]0+)?\D*", str(x or "")) is not None  # noqa: E731
        tab.other_row = False
        first: tuple | None = None  # "0 cars" where there were 17: it may still be counting
        most = time.monotonic() + COUNTS_S
        while True:
            moves = False  # a script is still writing the number
            text = tab.state()[1]
            here = same_text(text) if exact else ""
            for cand in cands:
                if exact and best_by_place(cand, True) and cand["answer"]["page"] != here:
                    continue  # "the highest": another one may be it by now
                answer, line, how = self._read(tab, cand, text, values, by_position, exact, before)
                if tab.other_row:
                    break
                if answer is not None and not exact and how == "line" and typed and _low(answer) == _low(cand["answer"].get("answer")) and _low(line) in {
                        _low(x) for x in tab.start_text.split("\n")} and "{" not in str(cand["answer"].get("pre")) + str(cand["answer"].get("post")):
                    continue  # other values were typed, and here is the same answer in a line that was there before: it proves nothing
                if answer is not None and (reacted or how in ("beside", "card")) and self._is_about(tab, cand, values):
                    if not cand.get("struck") and tab.struck(answer):
                        continue  # what it cost before the sale
                    if (col := fill_in((cand["answer"].get("el") or {}).get("col") or "", values)) and tab.under_another(answer, col):
                        continue
                    if not exact and tab.on_other_card([_low(x) for x in (line.split(": ", 1) if how == "label" else [line or answer])], [str(v) for v in values.values() if v]):
                        continue
                    if not tab.rested(answer):
                        first, moves, end = None, True, min(most, time.monotonic() + ANSWER_WAIT_S)  # between two looks it may read as nothing
                        break
                    first = tab, True, "", tab.uncut([answer]).get(answer, answer), line, cand
                    if none(answer) and not none(cand["answer"].get("answer")) and time.monotonic() < end:
                        break
                    if how != "line":
                        trace.add(verb="read", check="passed", ok=True, how=how)
                    return first
            if tab.other_row:  # the row that was learned is about something else here: whoever asked looks for himself, and nothing else is read
                first = None
                break
            if moves and time.monotonic() < most:
                continue
            # the last step may still be at work ("Adding..."): look again when the page changes, for a moment
            if exact and not tab.loading() and all((c["answer"].get("page") or here) != here for c in cands):
                break  # nothing more is coming that makes it the page it was
            still = early and (lambda u, t: early(tab, self._repair_hint(skill, trace, "answer_missing", tab), u, t))
            if time.monotonic() > end or not tab.wait_until(lambda _u, t: t != text, end - time.monotonic(), still=still):  # noqa: B023
                break
        if first:
            return first
        trace.failed_at, trace.failure = len(skill["steps"]), "answer_missing"
        return tab, False, "answer_missing", None, "", skill

    @staticmethod
    def _is_about(tab: Tab, skill: dict, values: dict[str, str]) -> bool:
        """Does the heading of the page have the values that steered nothing on the way here? One may stand in its address
        instead ("/kai-lungs-golden-hours-by-ernest-bramah/"), as long as another is in the heading."""
        (at, text, *_), head = tab.state(), tab.head()
        path = unquote(urlsplit(at).path)
        if any(re.fullmatch(r"\D*\d{3,}", str(values.get(n) or "").strip()) and not says_number(text, values[n]) for n in skill.get("says_number") or []) or (
                skill.get("says_none") is False and found_none(text)) or tab.status() >= 400 or any(not value_in(text, {"v": v}) for v in skill.get("says") or []):
            return False
        bare = lambda x: re.sub(r"[\W_]+", "", str(x)).casefold()  # noqa: E731
        for n, was in (skill.get("makes") or {}).items():  # "AA100" for "BA117": the page has to say all of it
            if was["part"] == "all" and was["lead"] and (m := re.fullmatch(r"([^\W\d_]{1,5})[-\u2010\u2011 ]?\d+", str(values.get(n) or "").strip())) and (
                    m[1].casefold() != was["lead"]) and bare(values[n]) not in bare(text):
                return False
        said = [str(values.get(n) or "") for n in skill.get("about") or []]
        if skill.get("shown") and shows_other(skill, values, text):
            return False
        return not said or any((is_title if skill.get("titled") else names_page)(v, head) for v in values.values() if v) and all(names_page(v, head) or whole_in(v, path) for v in said)

    @staticmethod
    def _named_by(step: dict, values: dict[str, str]) -> str:
        """The value of the task that says by name what this step clicks."""
        t = step.get("target") or {}
        gaps = dict.fromkeys(re.findall(r"\{(\w+)\}", str(t.get("name") or ""))) if step["verb"] == "click" else {}
        return " | ".join(_low(values.get(n)) for n in gaps) if all(values.get(n) for n in gaps) else ""

    @staticmethod
    def _pick_payload(task: str, step: dict, values: dict[str, str], obs: dict[str, Any]) -> tuple[list[tuple[int, dict]], str]:
        t = step["target"]
        value = ", ".join(str(values.get(n)) for n in dict.fromkeys(re.findall(r"\{(\w+)\}", t["name"])))
        parts = lambda x: set(re.findall(r"[^\W_]{2,}|\d", _low(x)))  # noqa: E731
        near = [(len(parts(e.get("name")) & parts(value)), e) for e in obs.get("els") or [] if e.get("role") == t.get("role")]
        near = sorted((x for x in near if x[0]), key=lambda x: -x[0])[:25]
        if not near:
            return [], ""
        payload = json.dumps(
            {"task": task, "thing": value, "choices": [{"el": e["i"], "name": e["name"], "near": e.get("near") or ""} for _, e in near]},
            ensure_ascii=False,
        )
        return near, payload

    def _pick_early(self, tab: Tab, step: dict, values: dict[str, str], *, task: str, meter, deadline: float) -> bool:
        """Speculatively start ``_which`` while deterministic resolution keeps polling; deterministic match always wins."""
        from compass.engine import _Meter

        if self._spec_waste >= MAX_SPEC_WASTE or deadline - time.monotonic() < 8:
            return False
        tab.words = task_words(task)
        obs = tab.observe_readonly()
        near, payload = self._pick_payload(task, step, values, obs)
        if not near or not payload or any(k == payload for k, _, _ in self._spec_pick):
            return False
        reply: Future = Future()
        metered = [False]
        caller_ctx = contextvars.copy_context()

        def ask() -> None:
            local_meter = _Meter()
            try:
                res = self.eng._call_llm(
                    local_meter, system=PICK_SYSTEM, max_out=300, effort="low", tag="act_pick",
                    deadline=deadline, most_s=SHORT_S, json_schema=PICK_SCHEMA, schema_name="pick",
                    messages=[{"role": "user", "content": payload}],
                )
                with meter.lock:
                    if not metered[0]:
                        metered[0] = True
                        meter.calls += local_meter.calls
                        meter.usd += local_meter.usd
                        meter.model_s += local_meter.model_s
                reply.set_result(res)
            except Exception as exc:  # noqa: BLE001
                with meter.lock:
                    if not metered[0]:
                        metered[0] = True
                        meter.calls += local_meter.calls
                        meter.usd += local_meter.usd
                        meter.model_s += local_meter.model_s
                reply.set_exception(exc)

        self._spec_pick.append((payload, reply, metered))
        threading.Thread(target=caller_ctx.run, args=(ask,), daemon=False).start()
        return True

    def _which(self, tab: Tab, step: dict, values: dict[str, str], *, task: str, trace: Trace, meter, deadline: float) -> dict | None:
        """The step again, on the element the model says is meant: one short question about the few that could be it, where
        doing the rest of the route afresh takes several long ones. None when there is nothing to choose or no clear choice."""
        tab.words = task_words(task)
        obs = tab.observe()
        near, payload = self._pick_payload(task, step, values, obs)
        if not near:
            if self._spec_pick:
                self._spec_waste += 1
            return None
        early = next((fut for k, fut, _ in reversed(self._spec_pick) if k == payload), None)
        if early is None and self._spec_pick:
            self._spec_waste += 1
        t0, el = time.monotonic(), None
        try:
            reply = early.result() if early is not None else self.eng._call_llm(
                meter, system=PICK_SYSTEM, max_out=300, effort="low", tag="act_pick", deadline=deadline, most_s=SHORT_S,
                json_schema=PICK_SCHEMA, schema_name="pick", messages=[{"role": "user", "content": payload}],
            )
            el = next((e for _, e in near if e["i"] == (reply.get("json") or {}).get("el")), None)
        except Exception as exc:  # noqa: BLE001 - the longer way is still open
            trace.record_phase("pick", time.monotonic() - t0)
            trace.turn(pick=True, error=str(exc)[:200], early=early is not None)
            return None
        trace.record_phase("pick", time.monotonic() - t0)
        trace.turn(pick=True, s=round(time.monotonic() - t0, 2), of=len(near),
                   note=str((el or {}).get("name") or "none of them")[:120], early=early is not None)
        if el is None:
            return None
        target = self._spec(tab, el, el["i"])
        if target.get("weak"):
            return None
        return self.picked_step(step, target, values)

    @staticmethod
    def picked_step(step: dict, target: dict, values: dict[str, str]) -> dict:
        """A saved step on the element that was said to be the one meant."""
        return {**step, "target": {**target, "name": templatize(target.get("name") or "", values), "near": templatize(target.get("near") or "", values)}, "picked": True}

    def _keep_picks(self, skill: dict, picked: dict[int, tuple[str, dict]]) -> None:
        """What a thing is called on this page, for the next task that names it."""
        picks = dict(skill.get("picks") or {})
        for i, (who, step) in picked.items():
            picks[who] = {**picks.pop(who, {}), str(i): step["target"]}
        skill["picks"] = dict(list(picks.items())[-PICKS:])
        self.eng.store.save_action_skill(skill)

    def _keep_again(self, tab: Tab, skill: dict, step: dict, values: dict, by_position: bool, exact: bool) -> bool:
        """Note the same fact of this page as when the route was saved, once the page shows it."""
        end = time.monotonic() + ANSWER_WAIT_S
        most = end + COUNTS_S
        tab.other_row = False
        while True:
            text = tab.state()[1]
            answer, line, _ = self._read(tab, {**skill, "answer": step["fact"]}, text, values, by_position, exact)
            if tab.other_row:
                return False
            if answer is not None and not tab.rested(answer):
                if time.monotonic() > most:
                    return False
                end = time.monotonic() + ANSWER_WAIT_S
                continue
            if answer is not None:
                tab.kept.append({"name": fill_in(step["value"], values), "answer": answer, "line": line})
                return True
            if time.monotonic() > end or not tab.wait_until(lambda _u, t: t != text, end - time.monotonic()):  # noqa: B023
                return False

    def _jumped(self, tab: Tab, nxt: dict, step: dict, values: dict) -> bool:
        """Did this step open the page that only the click after it led to when the route was learned ("Pyramids" has one page, where "Mort" had a
        list of two)? That page's address must be the saved one with this task's own value in it, and the click must do nothing but open it."""
        plain = lambda x: re.sub(r"[\s_-]+", "-", _low(_decoded(x)))  # noqa: E731
        to = (nxt.get("after") or {}).get("url") or ""
        return nxt["verb"] == "click" and "{" in to and to != (step.get("after") or {}).get("url") and not (
            nxt.get("sends") or nxt.get("commits") or nxt.get("branch")) and plain(fill_in(to, values)) == plain(_path_key(self._url(tab)))

    def _from_results(self, tab: Tab, steps: list[dict], i: int, values: dict[str, str]) -> dict | None:
        """The search opened the thing's own page when the route was saved, and lists what it found this time. If one of those
        is called exactly what was searched for, that is the page: opens it, and gives the step that did. That may be the next
        saved one, when the list has the link that the page in between had."""
        step, box = steps[i], steps[i - 1] if i else {}
        gap = re.fullmatch(r"\{(\w+)\}", str(box.get("value") or ""))
        if step["verb"] not in ("click", "press") or box.get("verb") != "fill" or not gap or chosen_by_task(step) or not (
                step.get("after") or {}).get("url") or step.get("commits"):
            return None
        said, now = str(values.get(gap.group(1)) or ""), self._url(tab)
        if len(said) < 3 or _low(said) not in _low(unquote_plus(urlsplit(now).query)):
            return None  # not the results for it
        hit = {"verb": "click", "target": {"role": "link", "name": gap.group(0), "lead": gap.group(0), "near": "", "cands": []},
               "value": "", "after": {"url": step["after"]["url"]}}
        then = steps[i + 1] if i + 1 < len(steps) else {}
        for st in [hit, *([then] if then.get("verb") == "click" and gap.group(0) in str((then.get("target") or {}).get("name") or "") else [])]:
            with contextlib.suppress(Exception):
                if run_step(tab, st, values, check=True)[0]:
                    return st
            if self._url(tab) != now:
                break  # it went somewhere else: this page is not the list any more
        return None

    def _elsewhere(self, tab: Tab, skill: dict, step: dict, values: dict, exact: bool) -> tuple[str, str] | None:
        """The last step led to another page than when it was saved (/result/normal, now /result/overweight), and what
        the answer was known by stands there too: words of its own, not a place. Never after a step that commits to something."""
        spec, goal = skill.get("answer") or {}, (step.get("after") or {}).get("url") or ""
        here = _path_key(tab.state()[0])
        kept = {x for x in fill_in(goal, values).partition("?")[2].split("&") if x} if "{" in goal else set()
        if not goal or "{" in goal.partition("?")[0] or kept - set(here.partition("?")[2].split("&")) or step.get("commits") or tab.status() >= 400 or \
                here == _path_key(tab.start_url) or here.partition("?")[0].count("/") != goal.partition("?")[0].count("/"):
            return None
        if spec.get("kind") != "pattern" or spec.get("row") or len(re.findall(r"[^\W\d_]{3,}", _GAP.sub(" ", f"{spec.get('pre')} {spec.get('post')}"))) < 2:
            return None
        tab.settle()
        tab.catch_up()
        answer, line, _ = self._read(tab, skill, tab.state()[1], values, False, exact)
        return (answer, line) if answer is not None else None

    @staticmethod
    def _ready(tab: Tab, steps: list[dict], i: int, values: dict) -> bool:
        """A pause the model took before opening what the task names: over as soon as that is there."""
        after = steps[i + 1] if i + 1 < len(steps) else {}
        name = str((after.get("target") or {}).get("name") or "")
        if after.get("verb") not in ("click", "fill", "choose", "check", "uncheck") or not after.get("target") or after.get("commits") or i and steps[i - 1].get("commits"):
            return False  # what was said yes to may still be on its way
        named = after["verb"] == "click" and "{" in name
        spec = fill_in(after["target"], values)
        spec["firm"] = {"name": [str(v) for n, v in values.items() if "{" + n in name]}
        most = re.sub(r"[^\d.]", "", str(steps[i].get("value") or "")) or "1"
        end = time.monotonic() + min(5.0, float(most))
        face, since = "", time.monotonic()
        while time.monotonic() < end:
            if tab.resolve(spec).get("ok"):
                if named:
                    return True
                # any page may have such a button ("Next"): the page must also have come to rest
                now = tab.state()[1]
                if now != face:
                    face, since = now, time.monotonic()
                elif time.monotonic() - since > 0.4 and not tab.loading():
                    return True
            tab.on(lambda t: t.wait_for_timeout(100))
        return False

    @staticmethod
    def _out_of_the_way(tab: Tab, steps: list[dict], i: int, values: dict) -> bool:
        """Is this step only there to close a notice, and can the next one be done without it?"""
        step, after = steps[i], steps[i + 1] if i + 1 < len(steps) else {}
        if step["verb"] != "click" or step.get("sends") or step.get("commits") or (step.get("after") or {}).get("url") or (
                step.get("target") or {}).get("frame") or not DISMISS.search(str((step.get("target") or {}).get("name") or "")):
            return False
        if after.get("verb") not in ("click", "fill", "choose") or not after.get("target") or after.get("commits") or (
                after["target"].get("frame")):
            return False
        spec = fill_in(after["target"], values)
        spec["firm"] = {"name": [str(v) for n, v in values.items() if "{" + n in str(after["target"].get("name") or "")]}
        got = tab.resolve(spec)
        return bool(got.get("ok")) and not tab.covered(got["sel"])

    @staticmethod
    def _not_needed(tab: Tab, steps: list[dict], i: int, why: str, values: dict, follow: bool) -> bool:
        """A failed step that the route can do without: closing a banner that is not there, or a step that went straight
        to the address the next one (closing an advert) was recorded to reach."""
        name = (steps[i].get("target") or {}).get("name") or ""
        if why == "off_route" and _path_key(tab.state()[0]).partition("?")[0] != str(steps[i].get("before") or "").partition("?")[0]:
            return False
        if why in ("target_missing", "off_route"):  # the last step only when it answers a cookie notice: "Close" may be what was asked for
            return bool(DISMISS.search(name)) and (i + 1 < len(steps) or bool(re.search(r"cookie|consent|^(?:accept|reject|allow|decline) all$", name, re.I)))
        if why != "no_change" or i + 1 >= len(steps) or not DISMISS.search((steps[i + 1].get("target") or {}).get("name") or ""):
            return False
        goal = (steps[i + 1].get("after") or {}).get("url")
        return bool(goal) and _path_matches(goal, tab.state()[0], values, ids_follow=follow)

    @staticmethod
    def _stood(tab: Tab, skill: dict, values: dict) -> list[str]:
        """What stands in the answer's place before the route starts, when the answer is known to be new on the page."""
        spec = skill.get("answer") or {}
        if not spec.get("fresh") or not spec.get("el"):
            return []
        el = fill_in(spec["el"], values)
        return [v for v in (tab.read_el(el), tab.read_label(el["label"], bool(el.get("block"))) if el.get("label") else None) if v]

    @staticmethod
    def _read(tab: Tab, skill: dict, text: str, values: dict, by_position: bool, exact: bool,
              before: list[str] | None = None) -> tuple[str | None, str, str]:
        """The answer on the page now, the line it stands on and how it was found; nothing when there is any doubt."""
        asked = {str(ORDINALS.index(w.lower()) + 1) for w in re.findall(r"[a-z]+", str(skill.get("summary") or ""), re.I) if w.lower() in ORDINALS}
        spec = {**(skill.get("answer") or {}), "said": {n.replace(",", "") for n in tab.said_numbers} | asked}  # "the first quarter" is not in the line of "Q4"
        if spec.get("unit"):  # "300 cubic units" is the whole line: the number is another one, what it counts is not
            got = ActionRunner._read(tab, {**skill, "answer": {k: v for k, v in spec.items() if k != "unit"}}, text, values, by_position, exact, before)
            return (got[0] + spec["unit"], *got[1:]) if got[0] and re.fullmatch(r"\d[\d.,]*", got[0]) else (None, "", "")
        if spec.get("kind") == "fact":
            if not tab.is_about([str(v) for v in values.values()]):
                return None, "", ""
            return next(((v, f"{n}: {v}", "label") for n in spec["names"] if (v := tab.read_fact(n))), (None, "", ""))
        old = {_low(x) for x in [*tab.start_text.split("\n"), *(before or [])]} if spec.get("fresh") else set()
        if not on_start(tab):
            old = set()  # another page: a price that the start page also shows is this page's own here
        if exact and any(not says_name(text, x) for x in spec.get("on_page") or []) or any(
                not value_in(text, {n: values.get(n) or ""}) and not any(value_in(text, {n: x}) for x in also_called(str(values.get(n) or ""))) and not dated(text, str(values.get(n) or "")) and not (
                    "{" + n + ":surname}" in json.dumps(skill["steps"]) and in_full(text, str(values.get(n) or ""))) for n in spec.get("named") or [] if n not in (skill.get("about") or [])):  # for those see _is_about
            return None, "", ""  # the page named what was asked for when this was learned; this one does not
        if spec.get("section"):  # its row is in one of several alike tables: the others are not looked at
            text = in_section(spec["section"], text, tab.sections(), values)
            if text is None:
                return None, "", ""
            spec, old = {**spec, "fresh": False}, set()
            lines = [_low(x) for x in text.split("\n")]
            got = ActionRunner._read_its(tab, spec, skill, text, values, by_position, exact, before, old)
            return got if got[0] is not None and any(_low(got[0]) in x for x in lines) else (None, "", "")
        return ActionRunner._read_its(tab, spec, skill, text, values, by_position, exact, before, old)

    @staticmethod
    def _read_its(tab: Tab, spec: dict, skill: dict, text: str, values: dict, by_position: bool, exact: bool, before: list[str] | None,
                  old: set[str]) -> tuple[str | None, str, str]:
        """The same, and what was found has to be this task's own. A search for "Cramling" lists Anna before Pia,
        where the one for Emil Sutovsky had found him alone, and "Results for Nigel Short" may head a list with only Nadia."""
        got = ActionRunner._read_in(tab, spec, skill, text, values, by_position, exact, before, old)
        if spec.get("over") and got[2] in ("line", "position") and not (
                _low(got[1]) == _low(own := line_under(spec["over"], text, values)) or got[2] == "position" and whole_at(got[0], own) >= 0):
            return None, "", ""  # not under the words of the task that it stood under
        if got[2] in ("position", "beside") and not spec.get("cross"):
            way = fill_in(spec["beside"], values) if spec.get("beside") else None
            if not tab.in_its_row(fill_in(spec["el"], values) if spec.get("el") else None, str(values.get((way or {}).get("param")) or ""), way if got[2] == "beside" else None):
                tab.other_row = True
                return None, "", ""
        if exact or got[0] is None or got[2] not in ("position", "line", "beside", "card", "label") or A_FIRST.search(str(skill.get("summary") or "")):
            return got
        # a button in the card of that name was pressed: what came of it is about that one. A cell known by its row and its column was
        # looked for by both names. And where the answer was the name itself ("Found Nerds"), it has to be that again
        whose, el = spec.get("whose") or {}, fill_in(spec["el"], values) if spec.get("el") else None
        if el and re.match(r"[#*\u2020\u2021\u00a7]+ ", got[0]) and (cell := tab.read_el(el)) and squash(cell) == re.sub(r"^\S+ ", "", got[0]):
            got = (cell, *got[1:])  # the mark belongs to the name before it ("Red lentils # 21")
        # "The past tense of teach is taught." / "Quote for Widget Beta: $42.50" / "1 results for steel bottle":
        # the line says whose it is in the same words as when it was learned, and nothing else
        pre, post = str(spec.get("pre") or ""), str(spec.get("post") or "")
        line = set()
        if got[2] == "line":
            if re.search(r"\}(?: \w+[^{}]*|:) $", pre) and _low(got[1]).startswith(_low(fill_in(pre, values) + got[0])):
                line |= set(re.findall(r"\{(\w+)\}", pre))
            if re.search(r"^(?: \w+| ?[-:\u2013\u2014|] )[^{}]*\{", post) and _low(got[1]) == _low(fill_in(pre, values) + got[0] + fill_in(post, values)):
                line |= set(re.findall(r"\{(\w+)\}", post))
        if line and (headed := spec.get("headed")):  # unless a heading named it as well and now names another one: then the line only repeats the search
            heads = {_bare(h) for _, h in tab.heads()}
            was = str(spec.get("answer") or got[0])
            was = was if _GAP.fullmatch(was) else fill_in(was, values)
            its = lambda h: {_bare(h), _bare(h.replace(was, got[0]))}  # noqa: E731 - "{item} ($799)": with its own price
            if any(n in headed and not any(its(fill_in(h, values)) & heads for h in headed[n]) for n in line):
                return None, "", ""
        typed = json.dumps([st.get("value") for st in skill.get("steps") or [] if st.get("verb") == "fill"])
        if any("{" + n + ":end}" in typed and not tab.is_headed([str(v)]) for n, v in values.items()):
            return None, "", ""  # "direct" was looked up for "d3.direct": that is the end of other names too
        card = {(st.get("target") or {}).get("within") for st in skill.get("steps") or [] if st.get("verb") in ("click", "press", "check")}
        links = {(st.get("target") or {}).get("name") for st in skill.get("steps") or [] if st.get("verb") == "click"
                 and (st.get("target") or {}).get("role") == "link" and not (st.get("target") or {}).get("lead")
                 and not (st.get("target") or {}).get("last_first")
                 and (m := re.fullmatch(r"\{(\w+)\}", str((st.get("target") or {}).get("name") or ""))) and "{" + m[1] not in typed}
        if links and not on_start(tab):  # a plain link of that exact name (no search box) opened its own page
            card |= links
        line |= set(re.findall(r"\{(\w+)\}", " ".join(spec.get("section") or [])))  # the heading with that name was looked up, and only what is under it read
        if not whose and got[2] == "card" and spec.get("card") and (pre or post):
            line |= set(re.findall(r"\{(\w+)\}", str(spec["card"][0] or "")))  # read_card matched a line equal to this exact name
        every, values = values, {n: v for n, v in values.items() if n not in line and "{" + n + "}" not in card and n not in (spec.get("cross") or {}).values() and not (
            (whose.get(n) or {}).get("self") and _low(v) == _low(got[0]))}
        boxes = [x for x in text.split("\n") if x.startswith('Box "') and not any(_low(x).endswith(": " + _low(v)) for v in values.values() if v)]
        if got[1].startswith('Box "') and len(boxes) == 1 and on_start(tab) and not re.search(r"\{\w+:", typed):
            return got  # what a converter makes of the typed words, on the same page: no record of somebody, which has more boxes
        if ups := {n: k for n, k in whose.items() if _a_name(values.get(n))}:
            if any(not w or w.get("self") for w in ups.values()):
                return None, "", ""
            return got if tab.is_its(el, got[0], every, ups, got[2] in ("beside", "card", "label")) else (None, "", "")
        for n, v in values.items():
            if not A_FULL_NAME.search(str(v or "")) or not _a_name(v):
                continue
            if "whose" not in spec:  # saved before this was looked at: once more by the model, which saves it anew
                if got[2] == "position" and "{" + n in typed:
                    return None, "", ""
            elif "{" + n in typed and not tab.is_headed([str(v)]):
                return None, "", ""  # nothing by the answer said whose it is; a page that has the whole name for its heading does
        return got

    @staticmethod
    def _read_in(tab: Tab, spec: dict, skill: dict, text: str, values: dict, by_position: bool, exact: bool, before: list[str] | None,
                 old: set[str]) -> tuple[str | None, str, str]:
        fresh = lambda v: v if v and _low(v) not in old else None  # noqa: E731
        in_place = lambda v, row=False: v if v and (exact or not out_of_place(  # noqa: E731
            spec.get("around") or {}, v, text, values, str(skill.get("summary") or ""), row=row)) else None
        if spec.get("kind") == "several":
            rows_ = None
            if spec.get("cells"):
                rows_, line = [], ""
                for r in spec["cells"]:
                    got = [("", "") if c.get("kept", 0) is None else (tab.kept[c["kept"]]["answer"], tab.kept[c["kept"]]["line"]) if "kept" in c else
                           (fill_in(c["text"], values), "") if "text" in c else
                           ActionRunner._read(tab, {**skill, "answer": c["fact"]}, text, values, by_position, exact, before)[:2] for c in r]
                    if any(g[0] is None for g in got):
                        return None, "", ""
                    rows_.append([str(g[0]) for g in got])
                    line = " | ".join(dict.fromkeys(filter(None, [line, *(g[1] for g in got)])))
            elif spec.get("list") and (exact or by_position):
                rows_ = several.rows_now(spec["list"], tab.read_list(spec["list"]))
                line = " | ".join(rows_[0]) if rows_ else ""
            if not rows_:
                return None, "", ""
            if spec.get("work"):
                if spec["work"]["unit"].startswith("0:00") and re.search(r"next day|overnight|\+ ?1(?!\d)", text, re.I):
                    return None, "", ""  # it arrives a day later: two times of day do not say how long that is
                said = choose.worked_again(spec["work"], rows_[0])
                return (said, line, "worked") if said else (None, "", "")
            table = {"names": [fill_in(n, values) for n in spec["names"]], "rows": rows_}
            tab.table = several.as_data(table)
            return several.in_words(table), line, "table"
        if cross := spec.get("cross"):  # "18 to 20" over the column, "April 2025" before the row
            row, col = (str(values.get(cross[k]) or "") for k in ("row", "col"))
            got = tab.read_cross(row, col) if row and col else None
            return (got, f"{row} | {col}: {got}", "beside") if got else (None, "", "")
        every: list[str] = []
        answer, line = read_answer(spec, text, values, start_text=tab.start_text, every_one=every)
        el = fill_in(spec.get("el") or {}, values)
        gaps = lambda *xs: set(re.findall(r"\{(\w+)(?::\w+)?\}", " ".join(str(x or "") for x in xs)))  # noqa: E731
        acting = acting_params({**skill, "answer": {}})
        alike = len({_low(x) for x in every}) > 1  # "7 Game Series {answer}" fits a dozen rows, on a repeat too
        if alike and skill.get("read_at"):
            return None, "", ""  # another page, where nothing says which of them is meant
        if spec.get("head") and (answer is None or alike):  # several lines begin like the heading ("425 Too Early"), or it has another first name
            kind, nth, count = spec["head"]
            said = said_in_heads(spec, tab.heads(), kind, values)
            if len(said) == count:
                return said[nth], said[nth], "heading"
        if spec.get("card") and (answer is None or alike):
            got, said = read_card(spec, spec["card"], text, values)
            if got:
                return got, said, "card"
        if spec.get("newest"):  # an older one by the same name further down is no answer
            return (*top, "line") if (top := on_top(spec, text, values)) and (exact or by_position) else (None, "", "")
        if spec.get("kind") == "pattern" and answer is not None:
            way = fill_in(spec.get("beside"), values) if spec.get("beside") else None
            # the value steers no step, it only names the card the answer is in: each card has such a line
            only = bool(way) and way["param"] not in acting | gaps(spec.get("pre"), spec.get("post"))
            if not alike and (exact or not (only or spec.get("row"))):
                own = _low(tab.read_beside(str(values.get(way["param"]) or ""), way)) if way and not exact else ""
                if own and own not in _low(line) and _low(answer) not in own:
                    return None, "", ""  # the card of what the task names says something else than this line does
                return answer, line, "line"
            # a table row known only by the data in it, or a line like others: the answer must also stand where it
            # stood, there or in the row that says what the task names
            there = [tab.read_el(el)] if el and (exact or not only) else []
            there += [tab.read_beside(str(values.get(way["param"]) or ""), way)] if way else []
            if way and alike and not exact and not there[-1]:
                return None, "", ""  # two rows with that name say two things: the place where another one's row stood settles nothing
            if exact and spec.get("place"):
                there.append(read_answer({**spec, "fresh": False}, line_under(spec["place"], text, values), values)[0])
            if way and (way.get("name") or only and spec.get("row")) and there[-1] and not exact:
                return there[-1], there[-1], "beside"  # in the row labelled with the value, whatever comes first in its line
            for said in filter(None, there):
                got = next((x for x in every or [answer] if _low(x) == _low(said)), None)
                if got:
                    return got, said, "beside"
            return None, "", ""
        # values that only name the answer's row: what stands in its place on another page may belong to another name
        rows = set() if exact else gaps(spec.get("pre"), spec.get("post"), spec.get("line")) - acting - gaps(
            (spec.get("el") or {}).get("label"))
        if el.get("asked"):  # the fact the task asks for, by what the page calls it, wherever it stands now
            # said twice in different words ("Orthorhombic", further down "Orthorhombic - Dipyramidal"): the one in the
            # learned place, which is only read when it stands under that same label
            value = fresh(tab.read_label(el["label"], bool(el.get("block"))) or (None if el.get("block") else tab.read_el(el)))
            if value:
                return value, value, "label"
            if not exact:
                return None, "", ""
        way = fill_in(spec.get("beside"), values) if spec.get("beside") else None
        if way and not rows - {way["param"]}:  # in the card or row of what the task names
            value = in_place(fresh(tab.read_beside(str(values.get(way["param"]) or ""), way)), row=True)
            if value:
                return value, value, "beside"
            if way["param"] not in acting:
                return None, "", ""  # only that card tells one value's answer from another's
        # The same element, read again (the second book of another category). Only when the task was matched word
        # for word, so the position it asks for is the one saved; never after a model mapped a reworded task.
        # Not if the learned answer stood in several places alike ("Burst", a tag and the class): which one was meant?
        # Under a table's head: the first one is the first, and a row that says the task's words is known by them (``in_its_row``).
        by_position = by_position and not rows
        twice = not exact and bool(el.get("many"))
        if twice and el.get("over"):
            twice = not el.get("says") and not re.search(r"\b(?:first|top|1st)\b", str(skill.get("summary") or ""), re.I)
        value = in_place(fresh(tab.read_el(el))) if el else None
        if answer is None:
            tab.other_row = tab.other_row or bool(value and by_position and twice and el.get("over"))
            return (value, value, "position") if value and by_position and not twice else (None, "", "")
        # The learned words are on the page. For another value they prove nothing by themselves: the author of the last
        # book may also be listed here. They must stand where the answer stood, or be a message without numbers.
        if exact or "{" in str(spec.get("line") or ""):
            return answer, line, "line"
        if el:
            return (answer, line, "line") if value and _low(value) == _low(line) else (None, "", "")
        return (None, "", "") if re.search(r"\d", answer) else (answer, line, "line")

    @staticmethod
    def _repair_hint(skill: dict, trace: Trace, why: str, tab: Tab) -> str:
        done = [s for s in trace.steps if s.get("ok")]
        lines = [f"A saved route for a task like this already did {len(done)} step(s) on this page:"]
        lines += [f"  {i + 1}. {_describe(s)}" for i, s in enumerate(done[-8:])]
        if trace.failed_at is not None and trace.failed_at < len(skill["steps"]):
            lines.append(f"Its next step ({_describe(skill['steps'][trace.failed_at])}) failed its check: {why}.")
        elif (skill.get("answer") or {}).get("kind") == "fact":
            lines.append("All its steps passed. It was saved for another question about the same page.")
        else:
            lines.append("All its steps passed, but the result it expected is not on the page.")
        lines += [f"Noted with keep: {k['name']} = {k['answer']}" for k in tab.kept]
        lines.append("Do not repeat what is already done. Carry on from the page as it is now.")
        return "\n".join(lines)

    # ---- the model at the wheel -----------------------------------------------------------------------------------------

    def _cold(self, tab: Tab, task: str, url: str, trace: Trace, meter, deadline: float, **kw: Any) -> dict[str, Any]:
        try:
            return self._drive(tab, task, url, trace, meter, deadline, **kw)
        except (BudgetExceeded, AuthenticationError):
            raise
        except Exception as exc:  # noqa: BLE001
            if not _CRASHED.search(str(exc)) and tab.is_alive():
                raise
            trace.failure = "session_lost"  # a page too heavy for the browser: no answer, but no error of the caller's either
            return {"ok": False, "why": "the page crashed in the browser"}
        finally:
            tab.noted, tab.aside = [], []  # the next task in this tab starts with none

    def _drive(self, tab: Tab, task: str, url: str, trace: Trace, meter, deadline: float, *, prefix: list[dict] | None = None,
               values: dict | None = None, hint: str = "", read_first: bool = False, fresh_if_unread: bool = False, other_asked: str = "",
               like: dict | None = None) -> dict[str, Any]:
        self._task, tab.words, tab.brisk = task, task_words(task), False
        self._said_twice, self._from_note, self._sent_back, self._to_take_apart = set(), None, False, []
        if not prefix:
            tab.kept = []
        tab.peeked, tab.noted, tab.looks = [], [], []
        recorded: list[dict] = []
        history: list[str] = []
        unnoted: list[str] = []  # of the last turn
        refused: Counter = Counter()  # how often each answer was given and could not be proven
        anew = False  # the last turn gave an answer for the first time, and it was refused: now it may be put right
        remarks: list[tuple[str, str]] = []  # what an open model said at each turn, and of which page: shown to itself, never to whoever checks or reads

        def fresh_start(elsewhere: bool = False) -> bool:
            """Re-open the start page when saved form steps acted in place and the result did not answer the task:
            a calculator or form may keep a computed value from that run in its boxes when new settings are filled in.
            ``elsewhere``: also when they led to the page of another thing."""
            nonlocal prefix, values, hint
            done = [*(prefix or []), *recorded]
            here = _path_key(tab.url())
            if (tab.committed or any(s.get("sends") or s.get("commits") for s in done)
                    or not elsewhere and not any(s.get("verb") in ("fill", "choose", "check", "uncheck")
                               and (not (at := str(s.get("url_before") or s.get("before") or "")) and on_start(tab)
                                    or _path_key(fill_in(at, values or {})) == here)
                               for s in done)):
                return False
            try:
                if "#" in url and tab.url() == url:
                    tab.on(lambda t: t.reload(wait_until="domcontentloaded", timeout=25000))
                    tab.settle()
                else:
                    tab.act("goto", "", url)
            except PageError:
                return False
            tab._entered.clear()
            tab.kept, tab.noted, tab.aside = [], [], []
            tab.began, tab.start_text = tab.state()
            prefix, values, hint = [], None, ""
            recorded.clear()
            history.clear()
            return True

        def so_far(done: list[str] | None = None, but: str = "", mine: str = "") -> str:
            noted = list(dict.fromkeys(f"- {k['name']} = {k['answer']}" + (f" ({k['under']})" if k.get("under") else " (in several lines there)" if k.get("loose") else "" if _low(k["line"]) == _low(k["answer"]) else f" (the line there: {k['line'][:120]})") + (" (before that page was changed)" if k.get("old") else f" (noted at {q[:100]})" if (q := urlsplit(untracked(k["url"])).query) else "") + (f" (from the page behind {k['of'][:90]!r})" if k.get("of") else "") for k in tab.noted if k["url"] != but or k.get("old")))
            told = [x for at, x in remarks if at != mine][-6:] if mine else []  # of the page it has before it, the page itself speaks
            return "DONE SO FAR:\n" + "\n".join((history if done is None else done)[-12:]) + (
                "\n\nNOTED ON THE WAY (each was on its page: use them, there is no need to go back):\n" + "\n".join(noted[-60:]) if noted else "") + (
                "\n\nYOUR REMARKS SO FAR (no proof, but what they say is done need not be done again):\n" + "\n".join(f"- {x}" for x in told) if told else "") + (
                "\n\nNOT NOTED, for the page did not show it so (one value alone, exactly as PAGE TEXT writes it):\n" + "\n".join(f"- {squash(str(x))[:120]}" for x in unnoted) if mine and unnoted else "")

        feedback = ""
        if read_first:  # every saved step was done, only the result is in doubt: that takes a look at the text, no more
            got = self._look(tab, task, hint, trace, meter, deadline)
            if got and other_asked and is_nebius(self.eng.model):  # the way was another question's: it may end on the page of another thing
                way = f'{hint}\nThat route was saved for another task: "{other_asked}" What it picked on the way (an entry of a list, a person, a place) it picked for that task, not for this one.'
                feedback = self._misread(tab, task, got, way, trace, meter, deadline, must=True)
            elif got and A_PICK.search(task):
                feedback = self._misread(tab, task, got, hint, trace, meter, deadline)
            if feedback and fresh_start(elsewhere=bool(other_asked)):
                feedback = ""
            elif got and not feedback:
                return self._finish(tab, task, {**got, "params": []}, recorded, prefix, values)
            if fresh_if_unread:
                fresh_start()
        seen: set[int] = set()  # what the page has shown so far in this run
        idle = 0  # turns in a row that showed nothing new and entered nothing
        named: dict[str, Any] = {n.strip(): v.strip() for n, _, v in (p.partition("=") for p in (like or {}).get("said", []))}  # the task's values, as the model named them so far
        plan = (like or {}).get("plan", [])  # saved steps, changed for this task

        def go_on() -> dict[str, Any] | None:
            nonlocal feedback
            done, stop = self._go_on(tab, plan, trace, recorded, history)
            if done and like["whole"]:
                got = self._look(tab, task, so_far(), trace, meter, deadline)
                feedback = self._misread(tab, task, got, so_far(), trace, meter, deadline) if got and A_PICK.search(task) else ""
                if got and not feedback:
                    return self._finish(tab, task, {**got, "params": [{"name": k, "value": v} for k, v in named.items()]}, recorded, prefix, values)
                if fresh_start():
                    feedback = ""
                    named.clear()
            return stop

        if plan and (out := go_on()):
            return out
        before = 0  # steps recorded before the last turn
        face = ""
        again = False  # a page that never finished loading was opened once more
        last_noop_sig: tuple[Any, ...] | None = None
        noop_streak = 0
        pending_spec: tuple[str, tuple, Future] | None = None
        doubts = turn = 0
        last_items: tuple[Any, ...] | None = None  # the steps of the turn before, and how often they were done running
        same = 0
        urged = False  # told to try something before giving up
        with_notes: dict[str, None] = {}  # the pages where something shows a note on hover
        picks = is_nebius(self.eng.model) and bool(A_PICK.search(task))
        goes_on: dict[str, dict] = {}  # the pages whose list had a next part, with the link to it

        def read_rest() -> None:
            """"The latest" of the ten pieces on the first page is not the latest. The page with the answer says nothing of that, so the part
            that nobody opened is looked into, for the second look and for the turns after it."""
            here, took = self._url(tab), {k["url"] for k in tab.noted}
            came = next((r["url_before"] for r in reversed(recorded) if r.get("ok") and r.get("url_before") not in (None, here)), None)
            opened = {(r.get("url_before"), _low((r.get("target") or {}).get("name"))) for r in recorded if r.get("ok")}
            for u in [u for u, e in goes_on.items() if u != here and (u == came or u in took) and (u, _low(e["name"])) not in opened]:
                e = goes_on.pop(u)
                if self._peek(tab, {"url": u, "els": [e]}, str(e["i"]), trace)["ok"]:
                    tab.peeked[-1]["part"] = u

        def doubted(claim: dict[str, Any]) -> str:
            nonlocal doubts, anew
            read_rest()
            fault = self._second_look(tab, task, claim, so_far(but=self._url(tab)), trace, meter, deadline, 2 if turn > 1 else 1) if is_nebius(self.eng.model) else ""
            doubts += bool(fault)
            anew = anew or bool(fault)  # it has yet to hear this: the same page again is no going in circles
            return fault and NOT_SO.format(fault)
        for turn in range(self.max_turns):
            if doubts >= MOST_DOUBTS:
                trace.failure = "doubted"
                break
            spec_cand, pending_spec = pending_spec, None
            deadline += self._take_waited()
            if deadline - time.monotonic() < 8:
                if spec_cand is not None:
                    self._spec_waste += 1
                trace.failure = "timeout"
                break
            if tab.strayed:  # a list could not be read to its end, and the page stands somewhere in the middle of it
                if spec_cand is not None:
                    self._spec_waste += 1
                trace.failure = "list_not_whole"
                break
            try:
                t_obs = time.monotonic()
                obs = tab.observe()
                trace.record_phase("observe", time.monotonic() - t_obs)
            except Exception as exc:  # noqa: BLE001
                if spec_cand is not None:
                    self._spec_waste += 1
                if _CRASHED.search(str(exc)):
                    raise
                if not tab.is_alive():
                    trace.failure = "session_lost"
                else:
                    trace.failure = "frozen" if isinstance(exc, BrowserStuck) else "external" if is_external(exc) else "observe_error"
                break
            if why := turned_away(obs, tab.status()):
                if spec_cand is not None:
                    self._spec_waste += 1
                trace.failure = "external"
                trace.outcome = "human_check"
                return {"ok": False, "why": why}
            if tab.locked():
                if spec_cand is not None:
                    self._spec_waste += 1
                trace.failure, trace.outcome = "external", "signed_out"
                return {"ok": False, "why": sessions.locked(tab)}
            if turn > 1 and all(u.get("waited") for u in trace.turns[-2:]):
                # Two turns that only waited: wait here without more model calls.
                # Only commit to the full 45s WAKE_S stall when the page shows active loading, navigation, waking text, or ticking updates.
                t_wait = time.monotonic()
                busy = getattr(tab.session, "_busy", None)
                # Compare consecutive full tab.state() snapshots (not truncated obs text) so >200k-char static pages never look ticking.
                raw_before = tab.state()[1]
                waking = bool(
                    tab.loading()
                    or (busy is not None and busy.leaving())
                    or _WAKING_RE.search(raw_before)
                )

                def moved(most_s: float) -> bool:
                    nonlocal waking
                    def _changed(_u: str, t: str) -> bool:
                        nonlocal waking
                        if not waking and t != raw_before:
                            waking = True  # ticking counter/progress indicator -> treat as actively waking
                        return _mask(t) != face
                    return tab.wait_until(_changed, min(most_s, max(0.0, deadline - time.monotonic() - 30)))

                phase1_s = RELOAD_S if waking else STILL_WAIT_S
                if not moved(phase1_s):
                    if waking and phase1_s < RELOAD_S:
                        # Became active during initial probe (e.g. counter ticked); finish full RELOAD_S window.
                        if moved(RELOAD_S - phase1_s):
                            phase1_s = RELOAD_S
                    if _mask(tab.state()[1]) == face:
                        if not again and self._can_reopen(tab, [*(prefix or []), *recorded]):
                            again = True
                            with contextlib.suppress(PageError):
                                tab.act("goto", "", tab.url())
                            if not waking:
                                cur_t = tab.state()[1]
                                waking = bool(tab.loading() or (busy is not None and busy.leaving()) or _WAKING_RE.search(cur_t))
                        moved(WAKE_S - RELOAD_S if waking else STILL_WAIT_S)
                trace.record_phase("wait", time.monotonic() - t_wait)
                obs = tab.observe()
            obs_url = str(obs.get("url") or "")
            obs_text = str(obs.get("text") or "")
            if any(e.get("role") == "note" for e in obs.get("els") or []):
                with_notes[obs_url] = None
            goes_on.pop(obs_url, None)
            if picks and (onward := next((e for e in obs.get("els") or [] if e.get("href") and ONWARD.fullmatch(squash(str(e.get("name") or "")))), None)):
                with contextlib.suppress(Exception):  # where it leads can only be asked while its page is open
                    goes_on[obs_url] = {**onward, "to": tab.link_href(onward["i"])}
            obs_complete = int(obs.get("full") or 0) <= len(obs_text)
            face = _mask(obs_text if obs_complete else tab.state()[1])
            tab.looks.append((len(recorded), tab.state()[1], page_face(obs)))
            look = hash((obs.get("url"), read_on(obs_text, TEXT_CHARS, obs.get("reading") or ("", 0)), tuple(obs.get("screen") or []), _mask(obs.get("text")) if trace.turns and trace.turns[-1].get("waited") else obs.get("text")))
            entered = any(r["verb"] in ("fill", "choose", "check", "uncheck", "upload", "keep", "peek") for r in recorded[before:])
            idle = 0 if entered or look not in seen else idle + (not anew)
            anew = False
            seen.add(look)
            before = len(recorded)
            if idle >= STUCK_TURNS:  # it cannot find the way: hand over now, not after every turn is used up
                if spec_cand is not None:
                    self._spec_waste += 1
                trace.failure = "stuck"
                break
            msg = [f"TASK: {task}", f"START: {url}", *([f"TODAY: {as_said(fields.today())}"] if moves(task) or dates_in(task) else [])]
            if hint:
                msg.append(hint)
            if history:
                msg.append(so_far(mine=obs_url))
            if plan:
                asked = list(itertools.takewhile(lambda x: x[1] == "?", plan))  # noqa: B023
                msg.append("NOW: a saved route for a task like this did here: " + "; ".join(_describe(s) for s, _ in asked) + ". If that is what is needed next, do the first of these and, at once, those after it that need "
                           "nothing but this page, one step for each, for the thing or value that this task wants, and begin `note` with \"SAVED: \"; what comes after them is done for you. If something else comes first "
                           "(a panel to open, another page of the list), do that without the word. After it: " + "; ".join(f"{_describe(s)}{t and ' -> ' + t}" for s, t in plan[len(asked):]))
            if feedback:
                msg.append(feedback)
                feedback = ""
            if tab.peeked:
                msg.append(_render_peeked(tab.peeked, tab.words, obs_text))
            msg.append(render_observation(obs))
            prompt_text = "\n\n".join(msg)
            vision_meta: dict[str, Any] | None = None
            user_content: Any = prompt_text
            if self.enable_vision and obs.get("visuals"):
                first_vis = obs["visuals"][0]
                with contextlib.suppress(VisualError, Exception):
                    crop = capture_visual_crop(tab, selector=str(first_vis.get("selector") or ""), label=str(first_vis.get("label") or ""))
                    vision_meta = crop.to_dict()
                    user_content = [
                        {"type": "input_text", "text": prompt_text},
                        {"type": "input_image", "image_url": crop.data_url},
                    ]
            used_spec = False
            spec_future: Future | None = None
            if spec_cand is not None:
                spec_prompt, spec_sig, cand_fut = spec_cand
                if vision_meta is None and spec_prompt == prompt_text and spec_sig == self._el_sig(obs):
                    spec_future = cand_fut
                    used_spec = True
                else:
                    self._spec_waste += 1
            t0 = time.monotonic()
            try:
                if spec_future is not None:
                    reply = spec_future.result()
                else:
                    reply = self.eng._call_llm(meter, system=ACT_SYSTEM, messages=[{"role": "user", "content": user_content}],
                                               max_out=4000, effort=self.effort, tag="act", deadline=deadline,
                                               most_s=TABLE_S if several.asked(task) else TURN_S,
                                               json_schema=ACT_SCHEMA, schema_name="act", cache_system_only=True)
            except BudgetExceeded:
                raise
            except Exception as exc:  # noqa: BLE001
                if isinstance(exc, AuthenticationError) and not tab.sent and not self._sent_before:  # else the result has to say that something was sent
                    raise
                trace.record_phase("model", time.monotonic() - t0)
                trace.failure = "timeout" if isinstance(exc, TimeoutError) else "model_error"
                trace.turn(turn=turn, error=str(exc)[:200])
                break
            trace.record_phase("model", time.monotonic() - t0)
            data = reply.get("json") or {}
            then = data.pop("then", None) or {}
            data = several.tidy({"done": "evidence" in then, **data, **then})
            for p in data.get("params") or []:
                name, _, value = p.partition("=")
                if value.strip() not in named.values():
                    named.setdefault(name.strip(), value.strip())
            data["params"] = [{"name": k, "value": v} for k, v in named.items()]  # what an earlier turn named still holds
            data["answer"] = without_unit(str(data.get("answer") or ""), str(data.get("expect") or data.get("evidence") or ""))
            trace.turn(turn=turn, s=round(time.monotonic() - t0, 2), note=str(data.get("note", ""))[:120],
                       steps=len(data.get("steps") or []), done=bool(data.get("done")),
                       impossible=str(data.get("impossible") or "")[:160],
                       **({"spec_hit": True} if used_spec else {}),
                       **({"vision_crop": vision_meta} if vision_meta else {}))
            if data.get("steps") and all(s.get("verb") == "wait" for s in data["steps"]):
                trace.turns[-1]["waited"] = True
            unnoted = self._note(tab, notes) if (notes := data.pop("keep", None)) else []
            if is_nebius(self.eng.model) and (said := squash(str(data.get("note") or ""))[:160]) and said not in [x for _, x in remarks]:
                remarks.append((obs_url, said))
            unread = [u for u in with_notes if u not in {r.get("url_after") for r in recorded if r["verb"] == "hover"}]
            if data.get("impossible") and not urged and (unread or not (recorded or prefix)) and is_nebius(self.eng.model):  # open models give up before they tried
                urged = True
                feedback = f"NOT SO FAST: {f'{unread[-1]} has a note that only shows on hover, and it was not read' if unread else 'nothing was tried yet'} ({str(data['impossible'])[:120]}). " + (
                    "Hover it there first." if unread else "Use the page's filters, search box, menus or another page of this site first.")
                continue
            if data.get("impossible"):
                trace.failure, trace.outcome = "gave_up", "impossible"
                return {"ok": False, "why": f"impossible: {data['impossible']}"[:300]}
            if data.get("done") and not data.get("steps"):
                ok, why = self._proven(tab, data, insist=is_nebius(self.eng.model))
                if not ok and is_nebius(self.eng.model) and (put := self._put_right(tab, data, why)):
                    data, ok, self._must_check = put, True, True
                if ok and (feedback := doubted(data)):
                    continue
                if ok:
                    return self._finish(tab, task, data, recorded, prefix, values)
                if " stands under " in why:  # it has been told: the second time counts
                    self._said_twice.add(_low(data["answer"]))
                if not data.get("table") and len(tab.noted) > 1 and re.search(r"\d", data["answer"]):
                    why += "; a difference or total that no line shows goes in `worked`, with `of` the noted values themselves"
                refused[claim := (_low(data["answer"]), why)] += 1
                anew = refused.total() == 1
                idle = -1 if "what you noted on another page" in why else idle  # it is sent to a page it has seen: that is no going in circles
                if refused[claim] >= MOST_REFUSALS:  # it has nothing else to say
                    trace.failure = "stuck"
                    break
                feedback = f"NOT DONE YET: {why}." + ("" if why.endswith(ONE_BY_ONE) else " Look at PAGE TEXT again; only claim done with a line copied from it.")
                continue
            gap = "{answer}" in str(data.get("expect") or "")
            last = bool(data.get("last") or data.get("expect")) and bool(data.get("steps"))
            step_before_url, step_before_text = (obs_url, obs_text) if obs_complete and not last else tab.state()  # what an expected line is held against is read whole
            before_url, before_text = (step_before_url, step_before_text) if last else ("", "")
            batch_steps = data.get("steps") or []
            # what it scrolls to counts as well when a long page is cut for the next turn: "Depth:", where the task says "how deep"
            sought = task_words(" ".join(str(s.get("value") or "") for s in batch_steps if s.get("verb") == "scroll"))
            tab.words = list(dict.fromkeys([*task_words(task), *sought]))
            els_map = {e["i"]: e for e in obs.get("els") or []}
            sig_items = tuple(
                (
                    st.get("verb"),
                    (els_map.get(st.get("el")) or {}).get("role", ""),
                    (els_map.get(st.get("el")) or {}).get("name", ""),
                    str(st.get("value") or ""),
                )
                for st in batch_steps[:6]
            )
            rec_before = len(recorded)
            self._named = {**(values or {}), **_params_from(data, task)}
            spec_box: list[tuple[str, tuple, Future]] = []
            can_spec = (
                not self.enable_vision
                and not plan
                and not last
                and not gap
                and not data.get("expect")
                and bool(batch_steps)
                and self._spec_waste < MAX_SPEC_WASTE
                and turn + 1 < self.max_turns
                and deadline - time.monotonic() >= 10
                and batch_steps[-1].get("verb") not in ("wait", "scroll", "keep", "peek", "upload", "click_at")
            )
            # Capture runner thread's contextvars before entering Playwright's daemon thread.
            caller_ctx = contextvars.copy_context() if can_spec else None

            def _spec_start(snap: dict[str, Any], pred_row: dict[str, Any] | None, url_before: str) -> None:
                from compass.engine import _Meter

                if spec_box or self._spec_waste >= MAX_SPEC_WASTE:
                    return
                if turned_away(snap, tab.status()) or tab.locked() or deadline - time.monotonic() < 10:
                    return
                if pred_row is None:
                    pred_hist = list(history)  # already appended to history (e.g. post-fill settle)
                else:
                    snap_url = str(snap.get("url") or "")
                    changed = observed_change(url_before, pred_row["_was"], snap_url or url_before, str(snap.get("text") or ""))
                    pred_hist = [*history, _did({**pred_row, "url_before": url_before}, snap_url, changed)]
                pred_msg = [
                    f"TASK: {task}",
                    f"START: {url}",
                    *([f"TODAY: {as_said(fields.today())}"] if moves(task) or dates_in(task) else []),
                    *([hint] if hint else []),
                    so_far(pred_hist, mine=str(snap.get("url") or "")),
                    *([_render_peeked(tab.peeked, tab.words, str(snap.get("text") or ""))] if tab.peeked else []),
                    render_observation(snap),
                ]
                pred_prompt = "\n\n".join(pred_msg)
                pred_sig = self._el_sig(snap)
                fut: Future = Future()
                metered = [False]

                def ask() -> None:
                    local_meter = _Meter()
                    try:
                        res = self.eng._call_llm(
                            local_meter, system=ACT_SYSTEM, messages=[{"role": "user", "content": pred_prompt}],
                            max_out=4000, effort=self.effort, tag="act", deadline=deadline,
                            most_s=TABLE_S if several.asked(task) else TURN_S,
                            json_schema=ACT_SCHEMA, schema_name="act", cache_system_only=True,
                        )
                        with meter.lock:
                            if not metered[0]:
                                metered[0] = True
                                meter.calls += local_meter.calls
                                meter.usd += local_meter.usd
                                meter.model_s += local_meter.model_s
                        fut.set_result(res)
                    except Exception as exc:  # noqa: BLE001
                        with meter.lock:
                            if not metered[0]:
                                metered[0] = True
                                meter.calls += local_meter.calls
                                meter.usd += local_meter.usd
                                meter.model_s += local_meter.model_s
                        fut.set_exception(exc)

                self._spec_act.append((len(pred_prompt), fut, metered))
                spec_box.append((pred_prompt, pred_sig, fut))
                threading.Thread(target=caller_ctx.run, args=(ask,), daemon=False).start()

            batch_ok, stop = self._run_batch(tab, obs, batch_steps, trace, recorded, history,
                                             on_still=_spec_start if can_spec else None)
            if spec_box:
                if batch_ok and not stop:
                    pending_spec = spec_box[0]
                else:
                    self._spec_waste += 1
            if stop:
                return stop
            done = [r["verb"] for r in recorded[rec_before:]]
            if plan and not (batch_ok and len(done) == len(batch_steps) and not data.get("expect") and str(data.get("note")).startswith("SAVED") and (n := _planned(done, asked))):
                plan.clear()  # it went another way
            elif plan:
                del plan[:n]
                if out := go_on():
                    return out
                continue
            last_row = recorded[-1] if len(recorded) > rec_before else None
            # Shift-left no-progress loop detector: catch repeated identical failing or zero-effect actions even if a live clock ticks.
            if sig_items and not all(item[0] in ("wait", "scroll") for item in sig_items):
                if last_row is not None and "_text_after" in last_row:
                    step_after_url, step_after_text = str(last_row.get("url_after") or ""), str(last_row["_text_after"])
                else:
                    step_after_url, step_after_text = tab.state()
                no_effect = (not batch_ok) or (
                    step_after_url == step_before_url and _mask(step_after_text) == _mask(step_before_text)
                )
                cur_sig = (step_before_url, sig_items)
                if no_effect and batch_ok and cur_sig == last_noop_sig and squash(step_after_text) != squash(step_before_text):
                    # Only numbers changed. A clock goes on by itself; a quantity that went from 1 to 2 is what the step did.
                    now_text = tab.state()[1]
                    tab.on(lambda t: t.wait_for_timeout(1200))
                    no_effect = squash(tab.state()[1]) != squash(now_text)
                if no_effect:
                    if cur_sig == last_noop_sig:
                        noop_streak += 1
                    else:
                        last_noop_sig = cur_sig
                        noop_streak = 1
                    if noop_streak >= NO_PROGRESS_LIMIT:
                        trace.failure = "stuck"
                        trace.turns[-1]["no_progress"] = True
                        break
                    if noop_streak == NO_PROGRESS_LIMIT - 1:
                        feedback = (
                            "NO_PROGRESS: repeating the same action produced no change. "
                            "Check ALERTS, invalid fields, or an open dialog, and try a different control or stop."
                        )
                else:
                    last_noop_sig = None
                    noop_streak = 0
                same = same + 1 if sig_items == last_items else 1
                last_items = sig_items
                if same > 1 and not feedback and is_nebius(self.eng.model):
                    feedback = (f"THE SAME AGAIN: you have now done these steps {same} times running, and each time the page reacted. Unless you are paging on or "
                                "counting up, another time will not help: what it opened or changed stands on the page now. Use that (a thing that only PAGE TEXT "
                                "names is clicked with `el` -1 and its words as `value`), or go another way.")
            if gap:  # the answer is not known yet; what stands in `answer` is only an example of its form
                comes = lambda _u, t: bool(expected_line(data["expect"], str(data.get("answer") or ""), before_text, t))  # noqa: E731, B023
                if batch_ok:
                    tab.wait_until(comes, 4.0, quiet_s=1.2, still=functools.partial(self._read_early, task, meter, deadline, tab, so_far()))  # a site that answers late costs less than another turn
                got = expected_line(data["expect"], str(data.get("answer") or ""), before_text, tab.state()[1]) if batch_ok else None
                trace.turns[-1]["expect"] = "read" if got else "not read"
                data = {**data, "expect": "", "answer": ""}
                if got and self._proven(tab, {"evidence": got[1], "answer": got[0]}, allow_peek=False)[0]:
                    return self._finish(tab, task, {**data, "answer": got[0], "evidence": got[1]}, recorded, prefix, values)
            elif data.get("expect") and batch_ok:
                url_now, _ = tab.state()
                if _path_key(url_now) == _path_key(before_url) and _low(data["expect"]) in {_low(x) for x in before_text.split("\n")}:
                    trace.turns[-1]["expect"] = "was there before"  # it proves nothing about the steps: look again
                    continue
                claim = {"evidence": data["expect"], "answer": data.get("answer", ""), "params": data.get("params") or []}
                ok, why = self._proven(tab, claim, allow_peek=False)
                trace.turns[-1]["expect"] = "shown" if ok else why[:160]
                if ok and (feedback := doubted({**data, **claim})):
                    continue
                if ok:
                    return self._finish(tab, task, {**data, **claim}, recorded, prefix, values)
            elif batch_ok:
                trace.turns[-1]["expect"] = "none given"
            if last and batch_ok and tab.wait_until(lambda u, t: (u, t) != (before_url, before_text), 2.0):  # noqa: B023
                got = self._look(tab, task, so_far(), trace, meter, deadline)
                if got and not (A_PICK.search(task) and (feedback := doubted({**data, **got}))):
                    return self._finish(tab, task, {**data, **got}, recorded, prefix, values)
        else:
            trace.failure = trace.failure or "turn_limit"
        trace.failure = trace.failure or "gave_up"
        trace.sent = list(tab.sent)
        last_err = (trace.turns[-1].get("error") or "") if trace.turns else ""
        why = f"{trace.failure}: {last_err}" if trace.failure == "model_error" and last_err else trace.failure
        return {"ok": False, "why": why}

    @staticmethod
    def _can_reopen(tab: Tab, steps: list[dict]) -> bool:
        """Does the page stand at an address the last step led to, so that opening it again loses nothing? Never after
        a step that committed to something."""
        last = next((s for s in reversed(steps) if s.get("verb") != "wait"), {})
        return bool((last.get("_after_raw") or last.get("after") or {}).get("url")) and "#" not in tab.state()[0] and not (
            tab.committed or any(s.get("commits") for s in steps))

    def _second_look(self, tab: Tab, task: str, data: dict, done: str, trace: Trace, meter, deadline: float, looks: int) -> str:
        """What is wrong with an open model's answer, asked anew with time to think, ``looks`` times at once. One look finds 16 of 18 of its
        wrong answers and doubts 1 right one of 100. "" when nothing is, or when there is no time or no reply."""
        table = data.get("table") or {}
        rule = choose.rule(table["pick"], table.get("want") or 0) if table.get("pick") and table.get("list") else ""
        if table.get("list") and not rule or deadline - time.monotonic() < CHECK_S + 8:  # a list read by code, over pages that are gone
            return "there is no time to check it." if self._must_check else ""
        said = f"{data['answer']}\nWORKED OUT AS: the {table['how']} of {' and '.join(table['rows'][0])}" if table.get("work") else several.in_words(table) if table else without(str(data.get("answer") or ""), data.get("left_out")) or str(data.get("evidence") or "")
        row = tab.by_columns(str(data.get("answer") or ""), str(data.get("evidence") or "")) if not table else []
        first = str((table.get("rows") or [[""]])[0][0]) if table else str(data.get("answer") or "")  # worked out here, for a model misreads a long column
        ranks = tab.ranks(first, str(data.get("evidence") or "").split("\n")[0]) if A_PICK.search(task) and first else []
        note, t0 = self._from_note, time.monotonic()
        shown = "\n\n".join([
            f"TASK: {task}", f"TODAY: {as_said(fields.today())}", done, *([_render_peeked(tab.peeked, tab.words, "")] if tab.peeked else []),
            render_observation({**tab.observe(), "text": tab.state()[1]}, max_text=CHECK_CHARS, max_total=2 * CHECK_CHARS),
            f"CLAIMED ANSWER: {said}\nREAD FROM: {data.get('evidence') or ''}" + ("\n(noted on " + ", ".join(note["urls"]) + ")" if note and note.get("urls") else "")
            + (f"\nTHAT ROW BY ITS COLUMNS: {_columns(row)}" if row else "")
            + ("\nITS RANK, COUNTED: " + "; ".join(ranks) if ranks else "")]) if not rule else "\n\n".join([
                f"TASK: {task}", f"TODAY: {as_said(fields.today())}", done, f"PAGE: {tab.state()[0]}", "PAGE TEXT is left out: the whole list was read and compared by code, which is exact.",
                f"RULE IT CHOSE BY: {rule}", f"CLAIMED ANSWER: {said}\nREAD FROM: {table.get('line') or ''}"])

        def ask(_n: int) -> str:
            reply = self.eng._call_llm(meter, system=RULE_SYSTEM if rule else CHECK_SYSTEM, max_out=3000, effort="low", tag="act_check", deadline=deadline, most_s=CHECK_S,
                                       json_schema=CHECK_SCHEMA, schema_name="check", messages=[{"role": "user", "content": shown}])
            fault = (reply.get("json") or {}).get("fault")
            if not isinstance(fault, str):
                raise ValueError("no whole reply")  # cut off: nothing was checked
            return squash(fault)[:400]
        faults, endless = [], ""
        with ThreadPoolExecutor(looks) as pool:
            asked = [pool.submit(contextvars.copy_context().run, ask, n) for n in range(looks)]
        for one in asked:
            try:
                faults.append(one.result())
            except (BudgetExceeded, AuthenticationError):
                raise
            except ValueError as exc:  # it thought to its limit and came to no verdict: that is no "nothing is wrong"
                trace.turn(check=True, error=str(exc)[:200])
                endless = NO_VERDICT
            except Exception as exc:  # noqa: BLE001
                trace.turn(check=True, error=str(exc)[:200])
        trace.record_phase("check", time.monotonic() - t0)
        faults = faults or [endless or ("it could not be checked." if self._must_check else "")]
        trace.turn(check=True, s=round(time.monotonic() - t0, 2), doubted=any(faults))
        return next(filter(None, faults), "")

    def _misread(self, tab: Tab, task: str, got: dict, done: str, trace: Trace, meter, deadline: float, must: bool = False) -> str:
        """What a second look finds wrong with what ``_look`` read, as feedback for the next turn. The small call that reads names the
        highest where the second highest was asked for. Like the other answers, only those of an open model are looked at again."""
        if not is_nebius(self.eng.model):
            return ""
        self._must_check = must
        fault = self._second_look(tab, task, got, done, trace, meter, deadline, 1)
        return fault and NOT_SO.format(fault)

    def _look(self, tab: Tab, task: str, done: str, trace: Trace, meter, deadline: float) -> dict[str, Any] | None:
        """``_look_once``, and once more if it was not sure and the page has changed since (it was still at work)."""
        for _ in range(2):
            text = tab.state()[1]
            got = self._look_once(tab, task, done, trace, meter, deadline)
            if got or tab.strayed or tab.state()[1] == text:
                return got
        return None

    def _ask_to_read(self, task: str, done: str, page: tuple[str, str], words: list[str], meter, deadline: float) -> dict[str, Any]:
        url, text = page
        cut = "\n...(more text below)" if len(text) > READ_CHARS else ""
        return self.eng._call_llm(meter, system=READ_SYSTEM, max_out=4000, effort=self.effort, tag="act_read",
                                  deadline=deadline, most_s=TABLE_S if several.asked(task) else SHORT_S, json_schema=READ_SCHEMA, schema_name="read", cache_system_only=True,
                                  messages=[{"role": "user", "content": f"TASK: {task}\n\n{done}\n\nURL: {url}\nPAGE TEXT:\n{excerpt(text, words, READ_CHARS)}{cut}"}])

    def _read_early(self, task: str, meter, deadline: float, tab: Tab, done: str, url: str, text: str) -> None:
        """Ask for the result while the page is still watched. The reply counts only if ``_look_once`` finds it the same to the letter."""
        if len(self._early) < 2:
            reply: Future = Future()

            def ask() -> None:
                try:
                    reply.set_result(self._ask_to_read(task, done, (url, text), task_words(task), meter, deadline))
                except Exception as exc:  # noqa: BLE001 - raised where the reply is used, if it is
                    reply.set_exception(exc)
            self._early.append(((task, done, (url, text)), reply))
            threading.Thread(target=contextvars.copy_context().run, args=(ask,)).start()  # no daemon: a program that ends waits for it, or the money would be lost from the record

    @staticmethod
    def _el_sig(obs: dict[str, Any]) -> tuple:
        """Authoritative identity fingerprint of an observation: any element, text-field, alert, URL, or tab change mismatches."""
        return (
            str(obs.get("url") or ""),
            str(obs.get("title") or ""),
            tuple(obs.get("alerts") or ()),
            tuple((t.get("i"), t.get("url"), t.get("current")) for t in obs.get("tabs") or ()),
            tuple(
                (
                    e.get("i"), e.get("role"), e.get("name"), e.get("near") or "",
                    e.get("value"), e.get("checked"), e.get("disabled"),
                    e.get("in_dialog"), e.get("frame") or "", e.get("invalid") or "", e.get("href") or "",
                )
                for e in obs.get("els") or ()
            ),
        )

    def _count_open(self, meter) -> None:
        """An early or speculative question that is still on its way when the run ends costs money all the same (exact-once)."""
        for (task, done, (_, text)), reply in self._early:
            if not reply.done():
                meter.add(calls=1, usd=price_usd(self.eng.model, (len(READ_SYSTEM + task + done) + min(len(text), READ_CHARS)) // 3, 60))
        for prompt_chars, _reply, metered in self._spec_act:
            with meter.lock:
                if not metered[0]:
                    metered[0] = True
                    meter.calls += 1
                    meter.usd += price_usd(self.eng.model, (len(ACT_SYSTEM) + prompt_chars) // 3, 180)
        for payload, _reply, metered in self._spec_pick:
            with meter.lock:
                if not metered[0]:
                    metered[0] = True
                    meter.calls += 1
                    meter.usd += price_usd(self.eng.model, (len(PICK_SYSTEM) + len(payload)) // 3, 40)

    def _look_once(self, tab: Tab, task: str, done: str, trace: Trace, meter, deadline: float) -> dict[str, Any] | None:
        """Read the result with a small model call that sees only the page's text. It can only say "this line proves it",
        which is then checked like any other claim; when it is not sure the run goes on as if it had not been asked."""
        page = tab.state()
        t0 = time.monotonic()
        early = next((reply for key, reply in self._early if key == (task, done, page)), None)
        try:
            reply = early.result() if early else self._ask_to_read(task, done, page, tab.words, meter, deadline)
        except BudgetExceeded:
            raise
        except Exception as exc:  # noqa: BLE001
            trace.record_phase("read", time.monotonic() - t0)
            trace.turn(read=True, error=str(exc)[:200])
            return None
        trace.record_phase("read", time.monotonic() - t0)
        result = (reply.get("json") or {}).get("result")
        data = several.tidy(result or {})
        data["answer"] = without_unit(str(data.get("answer") or ""), str(data.get("evidence") or ""))
        why = "" if result else "not sure"
        if not data.get("table") and re.search(r"(?:\.{3}|\u2026)\s*$", str(data.get("answer") or "")):
            why = "the answer is cut short on the page"  # the whole of it may be in a tooltip, which this call cannot see
        if not why:
            why = self._proven(tab, data)[1] or ("" if squash(str(data.get("answer") or "")) else "no answer given")
        trace.turn(read=True, s=round(time.monotonic() - t0, 2), done=not why, why=why[:160], early=bool(early))
        return None if why else {"answer": str(data["answer"]), "evidence": str(data["evidence"]), "table": data.get("table"), "left_out": data.get("left_out")}

    def _run_batch(self, tab: Tab, obs: dict, steps: list[dict], trace: Trace, recorded: list[dict],
                   history: list[str], most: int = 6, offers: bool = True,
                   on_still: Callable[[dict[str, Any], dict[str, Any], str], None] | None = None) -> tuple[bool, dict | None]:
        """Do up to ``most`` steps on the page as ``obs`` showed it, recording each; stop at the first failure or new page.

        ``offers``: somebody looks at the page next, and wants to see what a box suggests for what was typed.
        Returns (all done, a result to stop with: approval needed)."""
        els = {e["i"]: e for e in obs.get("els") or []}
        start_url = obs.get("url") or ""
        batch_ok = bool(steps)
        capped = steps[:most]
        t_batch = time.monotonic()
        try:
            for step_pos, st in enumerate(capped):
                verb, idx, value = st.get("verb"), st.get("el"), str(st.get("value") or "")
                if verb not in ALL_VERBS:
                    history.append(f"- {verb!r}: unknown verb; nothing done")
                    batch_ok = False
                    break
                el = els.get(idx) if isinstance(idx, int) else None
                if verb == "press":
                    value = _key(value)
                if verb == "choose" and (el or {}).get("role") == "radio" and _low(value) in ("", _low(el.get("name") or "")):  # no list: a choice of its own
                    verb = "check"
                if verb == "click" and (el or {}).get("list") and value.strip() and _low(value) not in _low(el.get("name") or ""):  # "click Status = Passed": a click alone only opens the list
                    verb = "choose"
                if verb == "wait" and not re.fullmatch(r"\d+(?:\.\d+)?", value.strip()):  # ">2", "1 s"
                    value = (re.findall(r"\d+(?:\.\d+)?", value) or ["1"])[0]
                if verb in ("click", "double_click", "right_click") and el is None and value.strip():  # named by its text: it has no number
                    text, _, near = value.rpartition(" @ ") if " @ " in value else (value, "", "")
                    got = tab.text_el(text, near, max([*els, 0]) + 1)
                    if not got.get("el"):
                        history.append(f"- {verb} {value!r}: {got['n']} places say that; nothing done (add \" @ \" and a line from the same card)" if got.get("n", 0) > 1
                                       else f"- {verb} {value!r}: nothing on the page says that, so it is not needed; nothing done")
                        batch_ok = False
                        break
                    el, idx, value = got["el"], got["el"]["i"], ""
                    els[idx] = el
                if verb == "keep":
                    row = self._keep(tab, value, trace)
                    history.append(f"- keep {value!r} -> " + ("ok" if row["ok"] else f"FAILED: {row['error']}"))
                    if not row["ok"]:
                        batch_ok = False
                        break
                    recorded.append(row)
                    continue
                if verb == "peek":
                    row = self._peek(tab, obs, value, trace)
                    history.append(f"- peek {value!r} -> " + (row.get("summary") or "ok" if row["ok"] else f"FAILED: {row['error']}"))
                    if not row["ok"]:
                        batch_ok = False
                        break
                    recorded.append(row)
                    continue
                if verb not in NO_TARGET and el is None:
                    history.append(f"- {verb} [{idx}]: no such element; nothing done")
                    batch_ok = False
                    break
                if verb == "goto" and not value:
                    batch_ok = False
                    break
                if verb == "switch_tab" and not value.strip().isdigit():
                    history.append(f"- switch_tab {value!r}: tab index must be a number; nothing done")
                    batch_ok = False
                    break
                el2 = els.get(int(value)) if verb == "drag" and value.strip().isdigit() else None
                if verb == "drag" and el2 is None and (not value.strip() or value.strip().isdigit()):
                    history.append(f"- drag [{idx}]: value must be the number of the element to drop it on, or its exact "
                                   "visible text; nothing done")
                    batch_ok = False
                    break
                # Shift-left target integrity guard: before step 0 touches a control, verify the DOM didn't reorder or swap it.
                prefetched_live: dict[str, Any] | None = None
                if step_pos == 0 and el is not None and not el.get("plain") and verb in ("click", "check", "uncheck", "choose"):  # one named by its text was found just now
                    with contextlib.suppress(Exception):
                        prefetched_live = tab.live_spec(idx)
                    drift = tab.element_drift(el, idx, live=prefetched_live)
                    if drift:
                        history.append(f"- {verb} [{idx}]: STALE_TARGET ({drift}); nothing done")
                        trace.add(verb=verb, target={"role": el.get("role"), "name": el.get("name"), "near": el.get("near")},
                                  value=value, ok=False, check="stale_target", ms=0, url=self._url(tab), error=drift)
                        batch_ok = False
                        break
                is_final_step = step_pos == len(capped) - 1
                step_on_still = on_still if (is_final_step and on_still is not None and not (offers and verb == "fill")) else None
                row = self._do(tab, verb, el, idx, value, trace, el2=el2, prefetched_live=prefetched_live, on_still=step_on_still)
                if verb in COVERABLE and str(row.get("error") or "").startswith("covered by") and not el.get("frame"):
                    # a cookie notice: close it here, not with one more look by the model
                    shut = tab.way_out(f'[data-compass-i="{idx}"]', max([*els, 0]) + 1)
                    if shut:
                        els[shut["i"]] = shut
                        way = self._do(tab, "click", shut, shut["i"], "", trace)
                        history.append(f"- {_describe(way)} -> " + ("ok (it lay over the page)" if way.get("ok") else f"FAILED: {way.get('error', '')}"))
                        if way.get("ok"):
                            recorded.append(way)
                            if way.get("url_after") != start_url:
                                batch_ok = False
                                break
                            row = self._do(tab, verb, el, idx, value, trace, el2=el2)
                self._outdate(tab, row, recorded)
                history.append(_did(row, row["url_after"], row["after"]) if row.get("ok") else f"- {_describe(row)} -> FAILED: {row.get('error', '')}")
                if verb == "goto" and row.get("ok") and tab.status() in (404, 410):
                    history[-1] += f", but the site has no such page ({tab.status()}): it says nothing about what you look for"
                if row.get("approval"):
                    trace.failure, trace.outcome = "approval", "approval_required"
                    trace.sent = list(tab.sent)
                    trace.confirm = row.get("confirm")
                    return False, {"ok": False, "why": row.get("error", "approval required"), "approval": True, "confirm": row.get("confirm"),
                                   "at": step_pos}
                if row.get("frozen"):
                    trace.failure = "frozen"
                    return False, {"ok": False, "why": row["error"]}
                if not row.get("ok"):
                    batch_ok = False
                    break
                recorded.append(row)
                if row["verb"] != verb:
                    history.append("  what it opened is no list of options: take what you want in it from the page as it is now")
                    batch_ok = False
                    break
                if row.get("url_after") != start_url:
                    ahead = steps[step_pos + 1] if step_pos + 1 < len(steps[:most]) else {}
                    if urlsplit(str(row.get("url_after")))[:3] != urlsplit(start_url)[:3] or not tab.still_there(ahead.get("el")):
                        break
                    start_url = row["url_after"]  # the page only wrote the choice into its own address
            if offers and recorded and recorded[-1]["verb"] == "fill" and batch_ok:
                last_fill = recorded[-1]
                tab.fresh_offers(str(last_fill.get("value") or ""))
                # ``last_fill`` is already appended to ``history`` above; pass pred_row=None so it is not duplicated.
                fill_cb = (
                    (lambda snap: on_still(snap, None, str(last_fill.get("url_before") or "")))
                    if on_still is not None else None
                )
                tab.settle(quiet_ms=600, on_still=fill_cb)  # what a box suggests comes a moment after the typing, and whoever typed last wants to see it
            return batch_ok, None
        finally:
            trace.record_phase("act", time.monotonic() - t_batch)

    def _spec(self, tab: Tab, el: dict, idx: Any, *, prefetched_live: dict[str, Any] | None = None) -> dict:
        spec = {k: el.get(k) for k in ("role", "name", "near", "tag", "type", "cands")}
        try:
            live = prefetched_live if prefetched_live is not None else tab.live_spec(idx)  # reuse step-0 check when available
            if not live and tab.refind({**spec, **({"frame": el["frame"]} if el.get("frame") else {})}, idx):
                live = tab.live_spec(idx)
            if live:
                spec = {k: live.get(k) for k in ("role", "name", "near", "tag", "type", "cands")}
        except Exception:  # noqa: BLE001
            pass
        if el.get("frame"):
            spec["frame"] = el["frame"]
        if el.get("plain"):  # known by what it says, whatever label it has besides
            spec.update(plain=True, name=el.get("name"))
        try:
            for _ in range(5):
                hits = [int(x) for x in tab.probe(spec).get("idx") or [] if str(x).isdigit()]
                if idx in hits or el.get("plain"):
                    break
                tab.on(lambda t: t.wait_for_timeout(120))  # still fading in, or just renamed
                now = tab.live_spec(idx)
                if not now:
                    break
                spec.update({k: now.get(k) for k in ("role", "name", "near", "tag", "type", "cands")})
            if hits != [idx]:
                if idx in hits:
                    spec["nth"], spec["count"] = hits.index(idx), len(hits)
                else:
                    spec["weak"] = True
            if spec.get("name") and A_PICK.search(self._task) and len(tab.probe({k: v for k, v in spec.items() if k not in ("near", "cands", "nth", "count")}).get("idx") or []) > 1:
                spec["alike"] = True  # the "history" of one of ten standards: that the task says the word does not tell which (see _learn)
            if spec.get("name") and tab.first_named(spec, idx):
                spec["first_named"] = True  # kept only if the task names it (see _learn)
        except Exception:  # noqa: BLE001
            spec["weak"] = True
        try:
            # the card it stands in, by a line the task also says (kept only if that is one of the task's values)
            said = [x for x in tab.block_lines(idx) if _low(x) != _low(spec.get("name")) and value_in(self._task, {"x": x})]
            for line in sorted(said, key=len, reverse=True)[:3]:
                hits = [int(x) for x in tab.probe({**spec, "within": line}).get("idx") or [] if str(x).isdigit()]
                if idx in hits:
                    spec["within"], spec["spot"] = line, [hits.index(idx), len(hits)]
                    break
        except Exception:  # noqa: BLE001
            pass
        return spec

    def _do(self, tab: Tab, verb: str, el: dict | None, idx: Any, value: str, trace: Trace, *,
            el2: dict | None = None, prefetched_live: dict[str, Any] | None = None,
            on_still: Callable[[dict[str, Any], dict[str, Any], str], None] | None = None) -> dict[str, Any]:
        spec = self._spec(tab, el, idx, prefetched_live=prefetched_live) if el is not None else None
        if verb == "fill" and spec and value and _is_secret(spec):
            trace.hide.append(value)
        t0 = time.monotonic()
        row: dict[str, Any] = {"verb": verb, "target": spec, "value": value}
        if verb == "goto":  # the page it leaves may have the link itself: another thing's address can then be read there
            with contextlib.suppress(Exception):
                row["linked"] = bool(tab.resolve({"role": "link", "name": "", "goes": value, "goes_first": True, "numbered": True}).get("ok"))
        sel2 = ""
        if el2 is not None:
            row["target2"] = self._spec(tab, el2, el2["i"])
            row["value"] = value = ""
            sel2 = f'[data-compass-i="{el2["i"]}"]'
        elif verb == "drag":
            sel2 = drop_text(value)  # a place named by its text (a board column is rarely a control)
        try:
            if verb == "upload" and (not value or value not in self._task):
                raise PageError("a file to upload must be named in the task, word for word")
            before_url, before_text = tab.state()
            sel = f'[data-compass-i="{idx}"]' if el is not None else ""
            if el is not None:
                still = tab.count(sel)
                if not still:
                    got = tab.resolve(spec)
                    if not got.get("ok"):
                        raise PageError("the element is gone from the page")
                    sel = got["sel"]
            if verb == "fill" and spec and spec.get("type") == "password" and value and value not in self._task:
                row["value_from_page"] = tab.value_source(value)  # where the page shows it, if it does
            if verb == "click" and sel and (dates_in(self._task) or moves(self._task)):
                with contextlib.suppress(Exception):
                    seen = tab.in_calendar(sel)
                    row.update({"day": fields.date(*seen["day"]).isoformat()} if seen.get("day") else {"turn": True} if seen.get("turn") else {})
            sent_before, was = len(tab.sent), tab.cleared
            tab.begins, row["_was"] = [], before_text
            still_cb = (lambda snap: on_still(snap, row, before_url)) if on_still is not None else None
            try:
                tab.act(verb, sel, value, sel2, on_still=still_cb)
            except Gone:  # drawn again a moment ago: nothing was done yet
                got = tab.resolve(spec) if spec else {}
                if not got.get("ok"):
                    raise
                tab.act(verb, got["sel"], value, sel2, on_still=still_cb)
            except PageError as exc:
                if str(exc) != NO_LIST or tab.state()[1] == before_text:
                    raise
                row["verb"], row["value"] = verb, value = "click", ""  # it did open something: a repeat has to open it too
            finally:
                chosen, tab.begins = tab.begins, None
                del row["_was"]
            if chosen:
                row["value"] = value = chosen[-1]
            if verb == "choose" and (el or {}).get("tag") == "select":
                with contextlib.suppress(Exception):  # it may be gone already
                    text, own = tab.value_of(sel)[:2]
                    row["code"] = own if _low(own) != _low(text) else ""
            after_url, after_text = tab.state()
            after = observed_change(before_url, before_text, after_url, after_text) if verb not in ("fill", "choose") else {}
            row.update(ok=True, before=_path_key(before_url), after=after, url_before=before_url, url_after=after_url,
                       _text_after=after_text, _from=same_text(before_text), sends=tab.sent[sent_before:], asks=tab.only_asks,
                       commits=tab.committed or ("what was confirmed" if tab.cleared and not (was and verb in ("wait", "scroll")) else ""))
        except NeedsApproval as exc:
            row.update(ok=False, approval=True, error=str(exc)[:200], confirm=getattr(exc, "about", None))
        except BrowserStuck as exc:
            row.update(ok=False, frozen=True, error=str(exc)[:200])
        except Exception as exc:  # noqa: BLE001
            row.update(ok=False, error=str(exc).split("\n")[0][:200])
        row["ms"] = round((time.monotonic() - t0) * 1000)
        trace.add(verb=verb, target=spec, value=value, ok=row.get("ok", False), check="recorded" if row.get("ok") else "error",
                  ms=row["ms"], url=row.get("url_after", ""), error=row.get("error", ""))
        return row

    def _elsewhere_said(self, tab: Tab) -> dict[str, str]:
        """Values that need not stand on the page now, and what shows them: noted on earlier pages, or (then) named by the task."""
        return {**{_low(k["answer"]): k["line"] for k in tab.kept}, "": self._task} if tab.kept else {}

    def _verdict(self, tab: Tab, answer: str) -> bool:
        """"Which is cheaper, A or B?": the answer is one of the task's own names, and what decides it was noted on the way."""
        return len(tab.kept) > 1 and several.decides(self._task, self._named.values()) and several.from_task(squash(answer), self._task)

    def _peek(self, tab: Tab, obs: dict[str, Any], value: str, trace: Trace) -> dict[str, Any]:
        """Read-only parallel fetch of 1..MAX_PEEK same-site links currently shown in ``obs``."""
        t0 = time.monotonic()
        cur_url = str(obs.get("url") or self._url(tab))
        row: dict[str, Any] = {"verb": "peek", "value": squash(value)[:200], "ok": False, "url_before": cur_url, "url_after": cur_url}

        def fail(msg: str) -> dict[str, Any]:
            row["error"] = msg
            row["ms"] = round((time.monotonic() - t0) * 1000)
            trace.add(verb="peek", value=row["value"], ok=False, check="error", ms=row["ms"], url=cur_url, error=msg)
            return row

        if getattr(tab.web, "_state", None) is not None or getattr(tab.web, "basic", None) is not None:
            return fail("peek is only available on public, signed-out pages")
        raw_ids = [int(x) for x in re.findall(r"\d+", str(value or ""))]
        ids = list(dict.fromkeys(raw_ids))[:MAX_PEEK]
        if not ids:
            return fail('value must list element numbers of links shown now, e.g. "12,13,14"')
        els = {e["i"]: e for e in obs.get("els") or []}
        root_site = site_of(cur_url)
        targets: list[tuple[int, str, str]] = []
        seen_urls: set[str] = set()
        for el_id in ids:
            el = els.get(el_id)
            if el is None:
                return fail(f"element [{el_id}] is not on the page")
            # Query the browser-resolved e.href directly so long URLs (>100 chars), <base>, and iframe links resolve accurately.
            try:
                full_url = str(el.get("to") or tab.link_href(el_id) or "").strip()
            except Exception:  # noqa: BLE001
                full_url = ""
            if not full_url:
                return fail(f"element [{el_id}] has no http link to peek")
            parsed = urlsplit(full_url)
            if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
                return fail(f"element [{el_id}] does not point to a valid http(s) page")
            if parsed.fragment:
                return fail(f"element [{el_id}] uses a hash fragment link; click it instead of peeking")
            if root_site and site_of(full_url) != root_site:
                return fail(f"element [{el_id}] points to another site ({site_of(full_url)})")
            if acts_when_opened(full_url) or commits_request("GET", full_url, True) or check_safe_request(self._task, full_url, commit_approved=False):
                return fail(f"element [{el_id}] points to an acting or restricted address")
            try:
                tab.web._allowed(full_url)
            except Exception as exc:  # noqa: BLE001
                return fail(str(exc)[:160])
            if full_url not in seen_urls:
                seen_urls.add(full_url)
                targets.append((el_id, str(el.get("name") or ""), full_url))

        peek_web = Web(
            f"{self._task} {cur_url}".strip(),
            commit_approved=False,
            deadline=getattr(tab.web, "_deadline", None),
            fresh=True,
            choice=getattr(tab.web, "_choice", None),
        )
        try:
            urls = [u for _, _, u in targets]
            pages = peek_web.get_many(urls, render=False)
            by_url = {u: p for u, p in zip(urls, pages)}
            need_render = [
                u for u, p in by_url.items()
                if p.status < 400 and (_needs_browser(p) or len(squash(p.text)) < 80)
            ]
            if need_render:
                rendered = peek_web.get_many(need_render, render=True)
                for u, p in zip(need_render, rendered):
                    if p.status < 400 and len(squash(p.text)) >= len(squash(by_url[u].text)):
                        by_url[u] = p
        except Exception as exc:  # noqa: BLE001
            return fail(str(exc)[:200])
        finally:
            with contextlib.suppress(Exception):
                peek_web.close()

        loaded = 0
        for el_id, name, u in targets:
            p = by_url.get(u)
            if p is None or p.status >= 400 or not squash(p.text):
                continue
            tab.peeked = [x for x in tab.peeked if x["url"] != p.url]
            tab.peeked.append({"el": str(el_id), "name": name[:120], "url": p.url, "title": squash(p.title)[:120], "text": p.text})
            loaded += 1
        tab.peeked = tab.peeked[-PEEK_KEEP:]
        if not loaded:
            return fail("none of those links returned readable text")
        row.update(ok=True, ms=round((time.monotonic() - t0) * 1000), summary=f"peeked {loaded}/{len(targets)} page(s) in parallel")
        trace.add(verb="peek", value=row["value"], ok=True, check="passed", ms=row["ms"], url=cur_url, how=f"{loaded} parallel")
        return row

    def _keep(self, tab: Tab, value: str, trace: Trace) -> dict[str, Any]:
        """Note a value of the page as it is now, for the answer; the page must show it."""
        name, _, got = (x.strip() for x in value.partition("=" if "=" in value else ":"))
        text = tab.state()[1]
        lines, why = several.lines_of({"rows": [[squash(got)]]}, "", text, whole_at) if got else ([], 'value must be "name = value"')
        row: dict[str, Any] = {"verb": "keep", "value": squash(value)[:200], "ok": not why, "url_before": self._url(tab), "url_after": self._url(tab)}
        if why:
            row["error"] = why if not got else f'{why}: after the "=" goes one value only, exactly as PAGE TEXT writes it, without the words or unit beside it; once you know what to do next, go on without it'
        else:
            fact = {"answer": squash(got), "evidence": lines[0][0], **self._where(tab, squash(got), self._task, self._named)}
            row.update(value=name, fact=fact, final_text=text, start_text=tab.start_text)
            tab.kept.append({"name": name, "answer": fact["answer"], "line": fact["evidence"]})
        trace.add(verb="keep", value=value[:200], ok=not why, check=why or "passed", ms=0, url=row["url_after"])
        return row

    @staticmethod
    def _outdate(tab: Tab, row: dict, recorded: list[dict]) -> None:
        """What was noted on a page that a step changed in place may be something else now. "life in Sweden" stays true once Mexico is chosen in that
        same box, as an older fact; not once another box holds something else ("2010"), nor after a button that had no part in it. "?city=Oslo" after "?city=Rome" is another page."""
        spot = lambda u: u if re.search(r"#[!/]", u or "") else (u or "").partition("#")[0]  # noqa: E731 - "#" alone is a button
        here = spot(row.get("url_before"))
        own = lambda r: tuple(str((r.get("target") or {}).get(k) or "") for k in ("role", "name", "near", "cands", "nth"))  # noqa: E731 - two boxes may share a name, or have none
        if not row.get("ok") or row["verb"] in ("wait", "scroll", "hover", "peek"):
            return
        aside, tab.aside = tab.aside, []
        if spot(row.get("url_after")) != here:  # what was typed only led on, as in the search box that every page has: that page was never changed
            tab.noted = [k for k in aside if (k["name"], k["url"]) not in {(x["name"], x["url"]) for x in tab.noted}] + tab.noted
            return
        before = [r for r in recorded if r is not row and r.get("ok")]
        fills = [(i, own(r), str(r.get("value") or "")) for i, r in enumerate(before) if r.get("verb") in ("fill", "choose")]
        typed, its = row["verb"] in ("fill", "choose"), [v for _, o, v in fills if o == own(row)]
        if (row.get("url_after") != row.get("url_before") and urlsplit(row.get("url_after") or "").fragment or typed and its and _low(its[-1]) == _low(row.get("value"))) and (
                same_text(str(row.get("_text_after") or "")) == row.get("_from")):  # a link to a section, or what the box held already
            return
        pressed = [i for i, r in enumerate(before) if (r.get("verb"), own(r)) == (row["verb"], own(row)) and row["verb"] not in ("check", "uncheck")]
        put = its if typed else [v for i, o, v in fills if any(i < p < j for p in pressed for j, o2, _ in fills if o2 == o)]  # "Go", pressed for that value too
        still = {squash(x) for x in str(row.get("_text_after") or "").split("\n")}
        tab.aside = [dict(k) for k in aside or tab.noted if spot(k["url"]) == here and k["line"] in still] if typed and _searches(row) else []
        tab.noted = [k for k in tab.noted if spot(k["url"]) != here or any(len(v) > 2 and whole_at(v, k["name"]) >= 0 for v in put)]
        for k in tab.noted:
            k["old"] = k.get("old") or spot(k["url"]) == here

    def _note(self, tab: Tab, notes: list[str]) -> list[str]:
        """Facts an open model noted beside its steps, each from the page as it is now. They help this run only: an answer that needs them is never a route.
        Returns those that were not taken."""
        (url, text), left = tab.state(), []
        for said in notes[:40]:  # a list of dates, one for each bill: what is cut off here would be lost without a word
            name, _, got = (x.strip() for x in squash(str(said)).partition("=" if "=" in str(said) else ":"))
            got, its = self._of_note(name, got, text)
            at, of = url, ""
            if not its and got:  # of a page it only looked into: the one that the note names ("S-207 first reading"), or else the only one with it
                named = [p for p in tab.peeked if p["name"] and whole_at(p["name"], name) >= 0]
                there = [(p["url"], x) for p in named or tab.peeked if (x := self._of_note(name, got, p["text"])[1])]
                at, its = there[0] if len(there) == 1 else (url, [])
                of = next((f"{p['name']}: {p.get('title') or at}" for p in tab.peeked if its and p["url"] == at), "")
            if not its:
                left += [] if any(_low(name) == _low(k["name"]) and _low(got) in (_low(k["answer"]), _low(k["said"])) for k in tab.noted) else [said]  # noted before, on its page
                continue
            tab.noted = [k for k in tab.noted if not (k.get("old") and k["url"] == at and _low(k["name"]) == _low(name))]  # what it is now
            for fact, line in its:
                if not any((_low(k["name"]), _low(k["answer"]), k["url"]) == (_low(name), _low(fact), at) for k in tab.noted):
                    tab.noted.append({"name": name, "answer": fact, "line": line, "url": at, "said": got, "of": of, "under": tab.noted_under(name, fact, line) if at == url else "",
                                      "loose": got == fact and at == url and not _shares(name, fact, line) and len({x for x in map(squash, text.split("\n")) if whole_at(fact, x) >= 0}) > 1})
        return left

    def _of_note(self, name: str, got: str, text: str) -> tuple[str, list[tuple[str, str]]]:
        """What of the note ``name = got`` stands in ``text``, and the note as it was taken."""
        if any(c in _words(self._task) and whole_at(c, text) < 0 for c in _words(name) if re.fullmatch(r"[^\W\d_]+\d\w*", c)):
            return got, []  # "length of B177 = 30" noted where no B177 stands: it is a fact of something else
        for it in dict.fromkeys((got, got.rpartition(" = ")[0])):  # "ENG - CAM 3:2 (1:0) = 5 goals": what it made of it does not stand there, the fact does
            if it and (its := self._on_page(it, text, name)):
                return it, its
        if its := self._with_its_line(got, text):
            return its[0], [its]
        # "Stage 7: Turra - Vella, 28 km, 9 h 15 min, ends Vella": several facts in one. Those that stand on the page, each as it does
        parts = [] if dates_in(got) else [x for x in re.split(r"[,;] |\. ", got) if re.search(r"[^\W\d_]{2}|\d{3}|\d[.,:]\d|\d .*[^\W\d_]", x)]
        its = [y for x in parts for y in self._on_page(x.strip(), text)] if 1 < len(parts) <= 6 else []
        return got, its if len(its) > 1 else []

    @staticmethod
    def _with_its_line(got: str, text: str) -> tuple[str, str] | None:
        """"9 (UKR 6 9 12 27)": a value and, in brackets, the line of the page that it is from, as the notes are shown to it."""
        m = re.fullmatch(r"([^()]+?) \((?:(?:the )?line(?: there)?: )?(.+)\)", got)
        if not m or _low(m[1]) == _low(m[2]) or whole_at(m[1], m[2]) < 0:
            return None
        its = [x for x in map(squash, text.split("\n")) if whole_at(m[2], x) >= 0 and not cuts_a_word(m[2], x)]
        return (m[1], its[0]) if len(set(its)) == 1 else None

    @staticmethod
    def _on_page(got: str, text: str, name: str = "") -> list[tuple[str, str]]:
        """What of a note stands on the page, with its line: all of it, or the number of "50 ft" in a line "Length (ft): 50".
        Of several lines with it the one that shares the most words with the note's ``name``: "silver RUS = 23" is not from "AUS 23 29 27"."""
        lines = [x for x in (squash(x) for x in text.split("\n")) if x]
        code = r"(?<![^\W_])[^\W\d_]\d[\w.]*" if re.fullmatch(r"\d+", got) else r"(?!)"  # the 12 of "I12.0" is no number: a count the model made is not noted by it
        if whole := [x for x in lines if whole_at(got, re.sub(code, " ", x)) >= 0]:
            return [(got, min(whole, key=lambda x: (-_shares(name, got, x), len(x))))]
        if unit := re.fullmatch(r"([-+]?\d[\d.,:'\u2019]*) ([^\W\d_]+)\.?", got):  # the unit stands right before the number, as in a heading
            its = [x for x in lines if re.search(rf"(?<![^\W\d_]){re.escape(unit[2])}[\s.:)\]|]{{1,6}}{re.escape(unit[1])}(?![\d.,:]*\d)", x, re.I)]
            return [(unit[1], min(its, key=len))] if its else []
        if re.fullmatch(r"\d{4}-\d\d-\d\d", got) and (day := fields.when(got)):  # the same day, as the page writes it: "Wednesday, May 14, 2014"
            its = [(d, x) for x in lines for d in dates_in(x) if got[:4] in d and fields.when(d) == day]
            return [min(its, key=lambda y: len(y[1]))] if its else []
        return []

    @staticmethod
    def _numbers_of_lines(tab: Tab, data: dict, url: str, text: str, apart: list[str] | None = None) -> list[tuple[str, str]]:
        """(page, line) of each quoted line, if the numbers to add up are several of a line: every one has a place of its own in those lines,
        and each line is on the page or was noted. [] when not. Which of a line's numbers count was a choice: no route."""
        said = [x for x in {_low(x): squash(x) for x in str(data.get("evidence") or "").split("\n")}.values() if x]
        known = [*((url, squash(x)) for x in text.split("\n")), *((k["url"], k["line"]) for k in tab.noted)]
        if not said:  # asked for the single numbers of two noted values, it gives those and not the values again
            said, known = apart or [], [(k["url"], k["answer"]) for k in tab.noted]
        facts = [next(((u, x) for u, x in known if x and _low(x) == _low(line)), None) for line in said]
        left = Counter(n for line in said for n in _numbers_in(line))
        return facts if facts and None not in facts and not Counter(data["table"]["rows"][0]) - left else []

    @staticmethod
    def _adds_up(numbers: list[str], answer: str) -> bool:
        with contextlib.suppress(ValueError):
            choose.worked("total", numbers, answer)
            return True
        return False

    def _put_right(self, tab: Tab, data: dict, why: str) -> dict[str, Any] | None:
        """A right answer in the wrong form: several facts in one line ("Brazil nuts, 702 kcal"), or a number that is the difference or
        total of two noted facts and no others. In the form asked for it is proven like any, has to pass the second look, and is never a route."""
        answer = squash(str(data.get("answer") or ""))
        apart = why.startswith("the line ") and "is not on the page" in why  # the lines of two pages given as one: only a sum of what was noted there
        cut = why.startswith("that is only part of a number")  # the gap "1" of two years, with the line of one of them: "Born: 13 July 1934"
        if cut and (not re.fullmatch(r"\d", answer) or re.search(rf"\b{answer}[.,]\d|\d[.,]{answer}\b", str(data.get("evidence") or ""))):
            return None  # the 56 of "56.8%" or "568" was cut off: two facts that happen to be 56 apart say nothing
        if data.get("table") or not answer or not (apart or cut or why.startswith(("the answer is not in the evidence line", "no evidence line given"))):
            return None
        line, noted = squash(str(data.get("evidence") or "")), {_low(k["answer"]) for k in tab.noted}
        stands = lambda p: _low(p) in noted or whole_at(p, line) >= 0 and not cuts_a_word(p, line) and not re.search(rf"(?<![\d.,]){re.escape(p)}[.,]\d", line)  # noqa: E731
        parts = [x for x in re.split(r"\s*[,;]\s+|\s+and\s+", answer) if x]
        ways = [{"names": [f"value {i + 1}" if i else "value" for i in range(len(parts))], "rows": [parts]}] if not apart and 1 < len(parts) <= 6 and all(map(stands, parts)) else []
        if re.fullmatch(r"[\d.,]+(?: \w+)?", answer):
            facts, sums = list(dict.fromkeys(k["answer"] for k in tab.noted if re.search(r"\d", k["answer"]))), {}
            if apart:  # only the two lines that it gave, each with the one fact in it
                its, known = [], [tab.state()[1], *(t for _, t, _ in tab.looks), *(p["text"] for p in tab.peeked), *(k["line"] for k in tab.noted)]
                known = {_low(x) for t in known for x in map(squash, t.split("\n"))}
                for x in filter(None, map(squash, str(data.get("evidence") or "").split("\n"))):
                    if _low(x) not in known:  # it made this line up, or changed it
                        its.append("")
                        continue
                    days = [d for d in dates_in(x) if re.search(r"\d{4}", d)]  # of a page that was only looked into, nothing is noted
                    its.append(max((v for v in facts if whole_at(v, x) >= 0), key=len, default=days[0] if len(days) == 1 else ""))
                facts = its if len(its) == 2 and all(its) else []
            for how, two in itertools.product(("difference", "total"), itertools.permutations(facts, 2)):
                if cut and not any(whole_at(v, line) >= 0 for v in two):
                    continue
                with contextlib.suppress(ValueError):
                    choose.worked(how, list(two), answer)
                    sums.setdefault((how, frozenset(two)), {"names": ["value 1", "value 2"], "rows": [list(two)], "how": how})
            ways += list(sums.values()) if len(sums) == 1 else []
            if len(sums) > 1 and line:  # 39 + 9 and 30 + 18: the line that it gave has the 9
                ways += its if len(its := [t for t in sums.values() if any(whole_at(v, line) >= 0 for v in t["rows"][0])]) == 1 else []
            if not sums and not cut:  # the longer sides of "98 x 28 mm" and "100 x 90 mm": one number of each
                two = {(x, y, a, b) for a, b in itertools.combinations(facts, 2) if _one_side_each(a, b) and (apart or not line or whole_at(a, line) >= 0 or whole_at(b, line) >= 0)
                       for x, y in itertools.product(_numbers_in(a), _numbers_in(b)) if self._adds_up([x, y], answer)}
                if len(two) == 1:
                    (*singles, a, b), = two
                    self._to_take_apart, data = [a, b], {**data, "evidence": ""}
                    ways = [{"names": ["value 1", "value 2"], "rows": [list(singles)], "how": "total"}]
        for table in ways:
            put = {**data, "table": table}
            if self._proven(tab, put, insist=True)[0]:
                self._from_note = self._from_note or {"url": self._url(tab)}
                return put
        return None

    @staticmethod
    def _noted_value(tab: Tab, v: str) -> str:
        """``v``, or the noted fact it gives as "name = value" or as it was noted ("50 ft" for 50, "2014-05-14" for "May 14, 2014")."""
        return next((k["answer"] for k in tab.noted if _low(v) in (_low(f"{k['name']} = {k['answer']}"), *([_low(k["said"])] if re.fullmatch(rf"{re.escape(k['answer'])} [^\W\d_]+\.?|\d{{4}}-\d\d-\d\d", k["said"]) else []))), v)

    @staticmethod
    def _chosen(table: dict, pick: list[dict], top: int) -> str:
        """What the task picks from the whole list in ``table``, put in its place. Returns the line that shows it."""
        n = len(table["rows"])
        if pick:
            table["names"], table["rows"] = choose.choose(table["rows"], table["names"], pick, top)
        return " | ".join(table["rows"][0]) + (f" (of {n} in the list)" if pick else "")

    def _to_the_end(self, tab: Tab, table: dict, lines: list[list[str]]) -> str:
        """Read the rest of a list whose first rows the model gave, into ``table``. Returns what is wrong, if anything is."""
        rows, more, pick = table["rows"], table.get("more"), table.get("pick") or []
        if pick and not table.get("list") and len(rows) < 2:
            return "to `pick` from a list, give its first rows (at least 2) as they stand on the page"
        if table.get("list") or len(rows) < 2 or not more and (
                tab.told_more or tab.kept or not several.asked(self._task) or several.one_page(self._task) or several.says_how_many(self._task, len(rows))):
            return ""
        found = tab.learn_list(rows) if all(map(all, rows)) else None
        if not more:  # it says that this is all; does the page?
            to = tab.next_part(found, "") if found and found["count"] == found["before"] + len(rows) and not several.picks(self._task, self._named) else None
            tab.told_more = True
            if not to or to.get("dead"):
                return ""
            if not several.everything(self._task):
                return (f"a control {to['name']!r} follows the list. If the task wants what comes after it too, set `more` to it; if not, "
                        "answer the same again")
            table["want"], more = 0, to["name"]
        if not found:
            return "the rest of this list cannot be read for you: give every row that is asked for, with `more` \"\""
        spec = {**{k: v for k, v in found.items() if k != "count"}, "more": more, "want": 0 if pick else table["want"], "only": several.one_page(self._task)}
        got, why = tab.read_on(spec, tab.web._left(120.0))
        whole = lambda v, w: _low(v) == _low(w) or bool(cut := re.match(r"(.+?)\s*(?:\.{3}|\u2026)$", v)) and _low(w).startswith(_low(cut[1]))  # noqa: E731
        if not why and not all(whole(v, w) for r, g in zip(rows, got) for v, w in zip(r, g)):
            why = "the list read for you does not begin with the rows given"
        if not why:
            whole_list = {"names": table["names"], "rows": got}
            try:
                line = self._chosen(whole_list, pick, table["want"])
            except ValueError as exc:
                return str(exc)
            table.update(rows=whole_list["rows"], names=whole_list["names"], columns=table["names"], list=spec, line=line)
        return why

    def _match_table_rows(
        self, tab: Tab, table: dict, evidence: str, live_text: str, live_url: str, *, allow_peek: bool = True
    ) -> tuple[list[list[str]], str, bool, list[tuple[str, str]]]:
        """Verify table rows without ever crossing page boundaries between the live tab and peeked pages.

        Returns ``(lines, why, from_peek, sources)`` where ``sources`` is a list of ``(url, snippet)`` pairs.
        """
        elsewhere = self._elsewhere_said(tab)
        lines, why = several.lines_of(table, evidence, live_text, whole_at, elsewhere)
        if not why or not (allow_peek and tab.peeked):
            return lines, why, False, []
        if table.get("more") or table.get("pick"):
            return [], "more and pick require a live list on the page, not peeked pages", True, []
        sources: list[tuple[str, str]] = []
        peek_candidates = [(p["url"], p["text"]) for p in tab.peeked]
        # For a 1-row ``worked`` comparison across pages (e.g. difference of two prices), each operand may come from its own page.
        if table.get("how") and len(table.get("rows") or []) == 1:
            row_lines: list[str] = []
            candidates = [(live_url, live_text, elsewhere), *((u, t, None) for u, t in peek_candidates)]
            for cell in table["rows"][0]:
                if not cell:
                    row_lines.append("")
                    continue
                matched = None
                for src_url, src_text, extra in candidates:
                    c_lines, c_why = several.lines_of({"rows": [[cell]]}, "", src_text, whole_at, extra)
                    if not c_why and c_lines:
                        matched = (src_url, c_lines[0][0])
                        break
                if matched is None:
                    return [], f"the value {cell[:60]!r} is not on the page or any peeked page", True, []
                row_lines.append(matched[1])
                sources.append(matched)
            return [row_lines], "", True, sources
        # Normal tables: NEVER retry live_text row-by-row (would bypass several.lines_of's proximity check on live_text).
        # Match each row against ONE single peeked page, enforcing the same several.APART proximity check per row.
        matched_rows: list[list[str]] = []
        for row in table.get("rows") or []:
            row_match = None
            for src_url, src_text in peek_candidates:
                r_lines, r_why = several.lines_of({"names": table.get("names") or [], "rows": [row]}, "", src_text, whole_at, None)
                if r_why or not r_lines:
                    continue
                p_lines = [x for x in (squash(x) for x in src_text.split("\n")) if x]
                spots = [[k for k, x in enumerate(p_lines) if whole_at(v, x) >= 0] for v in row if v]
                if len(spots) > 1 and not any(
                    all(any(abs(k - k0) <= several.APART for k in s) for s in spots[1:]) for k0 in spots[0]
                ):
                    continue
                row_match = (src_url, r_lines[0])
                break
            if row_match is None:
                return [], f"no single peeked page shows the full row {row!r} together", True, []
            matched_rows.append(row_match[1])
            sources.append((row_match[0], " | ".join(dict.fromkeys(filter(None, row_match[1])))))
        return matched_rows, "", True, sources

    def _proven(self, tab: Tab, data: dict, *, allow_peek: bool = True, insist: bool = False) -> tuple[bool, str]:
        """``insist``: an open model's answer that gets a second look: what it was told about once, and says again, counts."""
        tab.catch_up()
        self._from_note, self._must_check = None, False
        if data.get("table"):
            live_url, live_text = tab.state()
            all_texts = [live_text, *(p["text"] for p in tab.peeked)] if allow_peek else [live_text]
            low_all = "\n".join(_low(t) for t in all_texts)
            lost = [v for r in data["table"]["rows"] for v in r if v and _low(v) not in low_all]
            if cut := tab.recut(lost) if lost else {}:  # whole titles, known from the pictures
                data["table"]["rows"] = [[cut.get(_low(v), v) for v in r] for r in data["table"]["rows"]]
            lines, why, from_peek, sources = self._match_table_rows(
                tab, data["table"], str(data.get("evidence") or ""), live_text, live_url, allow_peek=allow_peek
            )
            if why and tab.noted and not any(data["table"].get(x) for x in ("pick", "more", "list")):  # it may take the facts noted on earlier pages
                rows = [[self._noted_value(tab, v) for v in r] for r in data["table"]["rows"]]
                if not several.lines_of({**data["table"], "rows": rows}, "", live_text, whole_at, {**self._elsewhere_said(tab), **{_low(k[x]): k["line"] for x in ("line", "answer") for k in tab.noted}, "": self._task})[1]:
                    cells = [_low(v) for r in rows for v in r if v]
                    used = [k for k in tab.noted if _low(k["answer"]) in cells or _low(k["line"]) in cells]
                    said = [_low(k["answer"]) if _low(k["answer"]) in cells else _low(k["line"]) for k in used]
                    here = [next((x for x in live_text.split("\n") if whole_at(v, x) >= 0), "") for v in dict.fromkeys(cells) if cells.count(v) > said.count(v)]
                    self._from_note = {"url": (used or [{"url": live_url}])[0]["url"], "urls": list(dict.fromkeys(k["url"] for k in used)),
                                       "facts": [*((k["url"], k["line"]) for k in used), *((live_url, x) for x in here)]}
                    data["table"]["rows"], why, from_peek = rows, "", False
            if why and insist and data["table"].get("how") == "total" and (facts := self._numbers_of_lines(tab, data, live_url, live_text, self._to_take_apart)):  # "2:1" and "3:2": four numbers of two lines
                self._from_note, self._must_check, why, from_peek = {"url": facts[0][0], "urls": list(dict.fromkeys(u for u, _ in facts)), "facts": facts}, True, "", False
            if (how := data["table"].get("how")) and not why:
                its = [k for k in tab.noted if any(_low(k["answer"]) == _low(v) for v in data["table"]["rows"][0])]
                if len({m[1].lower() for k in its if (m := re.fullmatch(r"[\d.,:'\u2019+-]+ ([^\W\d_]+)\.?", k["said"]))}) > 1:
                    return False, "those two are noted in different units"
                if any(k.get("old") or k["url"] != live_url for k in its):  # it may stand here too, as something else: no route takes it from here
                    self._from_note = self._from_note or {"url": live_url}
                if insist and re.fullmatch(r":[0-5]\d", data["answer"]):  # ":39" between two times
                    data["answer"] = data["answer"][1:]
                if insist and not data["answer"] and (out := choose.comes_to(how, data["table"]["rows"][0], self._task)):  # all there but the sum itself
                    data["answer"], self._must_check = out, True
                try:
                    data["table"]["work"] = choose.worked(how, data["table"]["rows"][0], data["answer"])
                except ValueError as exc:
                    row, told = data["table"]["rows"][0], f"sum {_low(data['answer'])}"
                    if how == "total" and any(len(re.findall(r"\d+", v)) > 1 for v in row) and ("like the others" in str(exc) or "more than one number" in str(exc)):
                        self._to_take_apart = list(row) if len(row) == 2 and _one_side_each(*row) else []
                        return False, f"{exc}. {ONE_BY_ONE}"
                    if not insist or len(row) != 2 or how != "difference" or "how far apart" not in str(exc):
                        return False, str(exc)
                    if told not in self._said_twice:
                        self._said_twice.add(told)
                        return False, str(exc)
                    try:
                        data["table"]["work"] = choose.worked(how, row[::-1], data["answer"])
                    except ValueError:
                        return False, str(exc)
                    row.reverse()  # told once, it says the same: how far apart they are. That is no route: the next two may stand the other way round
                    self._from_note, self._must_check = self._from_note or {"url": live_url}, True
                    data["evidence"] = ""
            if not why and not from_peek and not self._from_note:
                why = self._to_the_end(tab, data["table"], lines)
            if not why and from_peek and sources:
                data["_peek_sources"] = sources
            return not why, why
        if self._verdict(tab, str(data.get("answer") or "")):
            return True, ""
        evidence = squash(str(data.get("evidence") or ""))
        answer = squash(str(data.get("answer") or ""))
        if not evidence:
            return False, "no evidence line given"
        _, text = tab.state()
        if answer and _low(answer) not in _low(text) and (cut := tab.recut([answer]).get(_low(answer))):  # the page cuts it short
            evidence = cut if _low(evidence) == _low(answer) else evidence
            answer = data["answer"] = cut
            data["evidence"] = evidence
        if _over_lines(answer, evidence, text) and tab.answer_el(answer):  # and one element says just that
            return True, ""
        source_text = text
        from_peek = False
        if not _shown(evidence, text, loose=False):
            hit_peek = next((p for p in reversed(tab.peeked) if _shown(evidence, p["text"], loose=False)), None) if allow_peek else None
            if hit_peek is None:
                noted = [k for k in tab.noted if k["url"].partition("#")[0] != tab.state()[0].partition("#")[0] and _low(answer) == _low(k["answer"])]
                if noted:  # which fact of which page it is was a choice: no route gives it again
                    self._sent_back = True
                    return False, f"{answer!r} is what you noted on another page, where the line says {noted[-1]['line'][:120]!r}. `goto` {noted[-1]['url']} and give the answer there"
                several_lines = "\n" in str(data.get("evidence") or "").strip()  # of two pages, as a rule
                return False, f"the line {evidence[:80]!r} is not on the page" + ("; for facts from several lines give `table`, for a difference or total `worked`, each with the values as noted" if several_lines else "")
            source_text = hit_peek["text"]
            from_peek = True
            data["_peek_url"] = hit_peek["url"]
        lines = [x for x in source_text.split("\n") if _low(x)]
        if from_peek:
            if not any(_low(x) == _low(evidence) for x in lines):
                return False, f"{evidence[:80]!r} must quote a whole line from the peeked page"
        elif not any(_low(x) == _low(evidence) for x in lines):
            start = {_low(x) for x in tab.start_text.split("\n")}
            holding = [x for x in lines if _low(evidence) in _low(x)]
            if holding and all(_low(x) in start for x in holding):
                return False, (f"{evidence[:80]!r} is only part of a longer line that was on the page before anything "
                               "was done (instructions or examples prove nothing); quote the whole line that shows the result")
        if answer and _low(answer) not in _low(evidence) and (said := _as_said(answer, evidence)):
            answer = data["answer"] = said
        elif answer and _low(answer) not in _low(evidence) and (plain := _plainer(answer, evidence))[1]:
            answer, data["left_out"] = plain
            data["answer"] = answer
        if answer and not (_low(answer) in _low(evidence) or (not from_peek and len(answer.split()) > 6)):
            return False, "the answer is not in the evidence line; for facts from several lines give `table`, for a difference or total `worked`"
        holding = [x for x in lines if _low(evidence) in _low(x)]
        if (holding and all(whole_at(evidence, x) < 0 for x in holding)) or \
                (answer and _low(answer) in _low(evidence) and whole_at(answer, evidence) < 0) or \
                insist and re.fullmatch(r"\d+", answer) and re.sub(rf"(?<![\d.,]){answer}\.\d{{1,2}}(?![\d.])", "", evidence) != evidence and \
                whole_at(answer, re.sub(rf"(?<![\d.,]){answer}\.\d{{1,2}}(?![\d.])", "", evidence)) < 0:  # "56" of "56.8%"
            return False, "that is only part of a number on the page; give the whole number"
        if answer and cuts_a_word(answer, evidence):
            return False, f"{answer[:40]!r} is only part of a longer word in that line; quote the line where it stands by itself (it may still be loading)"
        if answer and insist and not from_peek and _low(answer) not in self._said_twice and (other := tab.other_column(answer, evidence, self._task)):
            return False, f"{other}. If {answer!r} is right all the same, give it again"
        return True, ""

    @staticmethod
    def _where(tab: Tab, answer: str, task: str, params: dict[str, str]) -> dict[str, Any]:
        """Where on the page ``answer`` stands: its element, and the way to it from each value of the task."""
        if not answer or len(answer) > 200:
            return {"beside": {}, "answer_el": None, "cross": None}
        words = re.findall(r"[^\W\d_]{3,}", _low(templatize(re.sub(r"https?://\S+", " ", task), params)))
        ways = {n: tab.beside(answer, v, words) for n, v in params.items() if _low(v) not in _low(answer)}
        el = tab.answer_el(answer, words)
        for a, b in ([] if el else ('""', "\u201c\u201d", "''")):  # the whole element is the answer in quotes
            if el := tab.answer_el(a + answer + b, words):
                el["quoted"] = True
                break
        names = {n: v for n, v in params.items() if _a_name(v)}
        whose = {**(names and tab.whose(el, names) or {}), **{n: {"self": True} for n, v in names.items() if _low(v) == _low(answer)}}
        return {"beside": {n: way for n, way in ways.items() if way and ("head" not in way or asked_for(way.pop("head"), task, params))},
                "answer_el": el, "cross": tab.cross(answer, params), "whose": whose}

    def _finish(self, tab: Tab, task: str, data: dict, recorded: list[dict], prefix: list[dict] | None,
                values: dict | None) -> dict[str, Any]:
        url, text = tab.state()
        answer = squash(str(data.get("answer") or ""))
        params = _params_from(data, task)
        params.update({n: v for n, v in self._given.items() if v not in params.values() and v in task})
        asked = without_examples(task)
        params = {n: v for n, v in params.items() if n in self._given or value_in(asked, {n: v}) or not value_in(task, {n: v})}
        if not params and not values:  # the model named none: what was typed as the task says it is what another task would change
            params = _params_from({"params": [x for x in typed_values(task, recorded) if not fields.dates_in(x["value"]) and not fields.times_in(x["value"])]}, task)  # days have gaps of their own
        where = lambda v: self._where(tab, v, task, {**(values or {}), **params})  # noqa: E731
        tab.table = None
        table, evidence = data.get("table"), squash(str(data.get("evidence") or ""))
        for name, value in list(params.items()):  # "9 January 2027" of "5 to 9 January 2027" is no value of its own
            if name not in self._given and any(fields.span(d) and _low(value) in _low(d) and _low(value) != _low(d) for d in dates_in(task)):
                del params[name]
        for n, said in enumerate(d for d in dates_in(asked) if not any(_low(d) in _low(v) for v in params.values())):
            params[f"date{n or ''}"] = said  # "tomorrow": what was typed for it is worked out again each time
        for n, said in enumerate(t for t in times_in(asked) if not any(_low(t) in _low(v) for v in params.values())):
            params[f"time{n or ''}"] = said
        if not table and "title" not in params and answer and answer in evidence and (
                title := title_beside({"kind": "pattern", "pre": templatize(evidence.partition(answer)[0], known_values := {**(values or {}), **params})}, task, known_values)):
            params["title"] = title  # now, while the page can say in which row it stands
        known: dict[str, Any] = {}
        if table and table.get("list"):  # read to its end already, and the page may have moved on
            tab.table, answer, evidence = several.as_data(table), several.in_words(table), table["line"]
            known = {"table": table, "beside": {}, "answer_el": None, "list": table["list"]}
        elif table and self._from_note:
            tab.table, answer = (None, squash(str(data["answer"]))) if table.get("work") else (several.as_data(table), several.in_words(table))
            known = {"noted": True, "beside": {}, "answer_el": None, "noted_table": table}  # for the same task word for word (again.py); no route is made of it
            data["_peek_sources"] = self._from_note.get("facts")  # each fact with the page it stood on
            evidence = " | ".join(dict.fromkeys(line for _, line in data["_peek_sources"] or [] if line)) or evidence
        elif table:
            rows = table["rows"]
            lines, _, from_peek, peek_sources = self._match_table_rows(tab, table, str(data.get("evidence") or ""), text, url)
            if from_peek and peek_sources:
                data["_peek_sources"] = peek_sources
            whole = tab.uncut([v for r in rows for v in r])
            shown = {**table, "rows": [[whole.get(v, v) for v in r] for r in rows]}
            tab.table, answer = several.as_data(shown), several.in_words(shown)
            known = {"table": table, "beside": {}, "answer_el": None}
            if tab.kept:
                cells = [[self._cell(tab, v, x, where, r if len(rows) > 1 else [n], text) for n, v, x in zip(table["names"], r, ls)] for r, ls in zip(rows, lines)]
                known["cells"] = None if any(c is None for r in cells for c in r) else cells
                evidence = " | ".join(dict.fromkeys(k["line"] for k in tab.kept))
            elif len(rows) > 1:
                known["list"] = None if from_peek else (tab.learn_list(rows) if all(map(all, rows)) else None)
                evidence = " | ".join(lines[0]) if lines else ""
            else:
                known["cells"] = None if from_peek else ([[self._cell(tab, v, x, where, [], text) for v, x in zip(rows[0], lines[0])]] if all(rows[0]) else None)
                evidence = " | ".join(dict.fromkeys(filter(None, lines[0]))) if lines else ""
            if table.get("work"):
                tab.table, answer = None, squash(str(data["answer"]))
        elif (all_of_it := tab.uncut([answer]).get(answer)):
            known = {**where(answer), "as_shown": answer}
            answer = all_of_it
        elif _low(answer) not in _low(evidence) and _over_lines(answer, evidence, text):  # no line to know it by: the steps are saved, and the page is read each time
            known = {"verdict": True, "beside": {}, "answer_el": None}
        elif self._verdict(tab, answer):
            known = {"verdict": True, "beside": {}, "answer_el": None}
            evidence = " | ".join(dict.fromkeys(f'{k["name"]}: {k["line"]}' for k in tab.kept))
        peek_sources = data.get("_peek_sources") or []
        final_url = data.get("_peek_url") or (self._from_note or {}).get("url") or (peek_sources[0][0] if len({u for u, _ in peek_sources}) == 1 else url)
        known = {**(known or where(answer)), **({"noted": True} if self._sent_back or self._from_note else {})}
        return {"ok": True, "answer": answer or evidence, "evidence": evidence, "params": params, **known, "left_out": data.get("left_out"),
                "recorded": recorded, "prefix": prefix or [], "values": dict(values or {}), "final_url": final_url,
                **({"peek_evidence": peek_sources} if peek_sources else {}),
                "final_text": text, "start_text": tab.start_text, "sent": list(tab.sent), "heads": tab.heads(), "head": tab.head(), "sections": tab.sections()}

    def _cell(self, tab: Tab, value: str, line: str, where: Callable[[str], dict], about: list[str], text: str) -> dict[str, Any] | None:
        """Where one value of a table came from: a page noted earlier, the page now, or the task's own words. ``about``: the other
        words of its row. None when it could be more than one of these (two things at one price): a repeat has to tell them apart."""
        if not value:
            return {"kept": None}
        same = [i for i, k in enumerate(tab.kept) if _low(k["answer"]) == _low(value)]
        its = [i for i in same if any(w and _low(w) != _low(value) and _low(w) in _low(tab.kept[i]["name"]) for w in about)]
        if len(its) == 1 or len(same) == 1 and not any(whole_at(value, x) >= 0 for x in text.split("\n")):
            return {"kept": (its or same)[0]}
        if same:
            return None
        return {"text": value} if several.from_task(value, self._task) else {"answer": value, "evidence": line, **where(value)}

    # ---- saving what worked -----------------------------------------------------------------------------------------------

    def _learn(self, task: str, url: str, site: str, key: str, out: dict, *, base_values: dict | None = None,
               replaces: str = "", fixed: dict[str, str] | None = None) -> bool:
        if out.get("noted"):
            return False  # which facts of which pages it took was a choice, and may be another one next time
        if any(r.get("verb") == "peek" for r in out.get("recorded") or []):
            return False  # peek is a read-only parallel inspection step, not a replayed route step
        if any(without_tokens(x) != x for x in [url, *(str(r.get("value") or "") for r in out.get("recorded") or [] if r.get("verb") == "goto")]):
            return False  # a code to get in is not saved, and without it the way does not start
        out = {**out, "answer": out.get("as_shown") or out["answer"]}
        params = dict(base_values or {})
        params.update({k: v for k, v in (out.get("params") or {}).items() if k not in (fixed or {})})
        secret: set[str] = set()
        used: set[str] = set()
        steps: list[dict] = []
        fields: set[str] = set()  # form fields the task's values went into
        beside: set[str] = set()  # what a suggestion said of the thing the task names: "Czech Republic" of Prague
        answers = [v for row in out["table"]["rows"] for v in row] if out.get("table") else [out["answer"]]
        placed: set[str] = set()  # values that were typed, chosen or clicked by name so far
        typed = False  # has a value from the task been typed yet
        typed_in: dict[str, str] = {}  # box name -> the value that went into it
        units: dict[str, str] = {}  # "furlong" -> the gap for the box of that name, when the task says "furlongs"
        entered: list[str] = []  # the values typed on the page the route is on now
        typed_secrets = {str(r.get("value") or "") for r in out.get("recorded") or []
                         if (r.get("target") or {}).get("type") == "password"} - {""}
        parts: dict[str, str] = {}  # typed parts of a value, and the gap each stands for
        alike: list[list[str]] = []  # names of values that were the same, in boxes that do not say which is which
        composed: dict[str, str] = {}  # "year1" -> "{year}{*}", for year1=199001
        fixed_pages: set[str] = set()  # addresses that a number in them ties to one thing

        def address(u: str, own: bool = False) -> str:
            t = templatize(u, params, url=True)
            if own and pinned(t, url) and not any(x in u for x in typed_secrets):
                fixed_pages.add(_path_key(u))
            for said, gap in parts.items():  # "96" was typed for U-96: ?no=96, /boats/96
                t = re.sub(rf"(?<=[/=]){re.escape(said)}(?=[/&?#]|$)", lambda _m: gap, t)  # noqa: B023
            return u if _path_key(u) in fixed_pages else t
        for s in out.get("prefix") or []:
            s = dict(s)
            if "_after_raw" in s:
                raw = s.pop("_after_raw")
                s["after"] = {k: (templatize(v, params, url=True) if k == "url" else [templatize(x, params) for x in v])
                              for k, v in raw.items()}
            if (s.get("target") or {}).get("type") == "password":
                secret.update(re.findall(r"\{(\w+)(?::\w+)?\}", str(s.get("value") or "")))
            steps.append(s)
        out = {**out, "recorded": in_boxes(with_days(out.get("recorded") or [], params), params)}
        for at, row in enumerate(out.get("recorded") or []):
            if row.get("verb") == "click_at":
                return False  # raw coordinate clicks require a fresh visual lease and cannot be replayed blindly
            if row.get("verb") == "keep":
                steps.append({"verb": "keep", "value": templatize(row["value"], params), "fact": self._known_by(row["fact"], row, task, params)[0]})
                continue
            target = dict(row.get("target") or {}) or None
            value = row.get("value") or ""
            is_secret = bool(target and target.get("type") == "password")
            from_page = None
            target2 = dict(row.get("target2") or {}) or None
            if target2:
                if target2.get("weak"):
                    return False
                target2["name"] = templatize(target2.get("name") or "", params)
                target2["near"] = templatize(target2.get("near") or "", params)
                target2["cands"] = [c for c in target2.get("cands") or [] if not value_in(c, params)]
            box = (target or {}).get("tag") in ("input", "textarea", "select") and (target or {}).get("role") != "button"
            v_name = _param_for(value, params, password=is_secret, used=used, alike=alike,
                                box=" ".join(str((target or {}).get(k) or "") for k in ("name", "near")) if box else "") if value and not row.get("gap") else None
            part = row["gap"] if row.get("gap") else "" if v_name or not value or is_secret or not (box and row["verb"] == "fill" or row["verb"] == "choose" and AMOUNT.fullmatch(value)) else part_of(value, params)
            if part.endswith(":count}") and (len(re.findall(r"(?<![\w.,])" + re.escape(value) + r"(?!\d|[.,]\d)", task)) != 1 or sum(
                    _low(str(r.get("value") or "")) in (_low(value), _low(params[part[1:-7]])) for r in out["recorded"]) != 1):
                part = ""  # "2 people who stay 2 weeks": which of them was typed here?
            if part and not row.get("gap") and len(value) > 1:
                parts[value] = part
            if v_name:
                used.add(v_name)
                if box and row["verb"] in ("fill", "choose"):
                    typed_in[target.get("name") or ""] = v_name
            # A box is not called after what is typed in it: "Search (e.g. psd, docx)" only gives examples.
            words = {n: v for n, v in params.items() if not (box and typed_in.get(target.get("name") or "") == n)}
            if is_secret and value:
                name = v_name
                if name is None:
                    # a password that is not in the task is never stored; one the page itself shows is read there again
                    from_page = row.get("value_from_page")
                    if not from_page:
                        return False
                else:
                    secret.add(name)
            twins = False
            if target:
                spot, within, twins = target.pop("spot", None), target.pop("within", None), target.pop("alike", False)
                gap = next((n for n, v in params.items() if within and _low(v) == _low(within)), "")
                by_card = gap and "{" not in templatize(target.get("name") or "", params) and \
                    "{" not in templatize(target.get("near") or "", params)
                if by_card:  # the button in the card of the thing the task names, wherever that card is now
                    target["within"] = "{" + gap + "}"
                    for k in ("weak", "nth", "count", "first_named"):
                        target.pop(k, None)
                    if spot[1] > 1:
                        target["nth"], target["count"] = spot
                if target.get("weak"):
                    return False  # a step we could not pin to one element would replay unreliably
                target["name"] = parts.get(target.get("name") or "") if not box and ":end}" in parts.get(target.get("name") or "", "") else templatize(target.get("name") or "", words)
                target["near"] = units.get(target.get("near") or "") or templatize(target.get("near") or "", words)
                if box and (unit := [n for n, v in words.items() if fill_in("{" + n + ":one}", {n: _low(v)}) == _low(target["name"]) != ""]) and len(unit) == 1:
                    target["cands"] = [c for c in target.get("cands") or [] if not value_in(c, {"unit": target["name"]})]
                    units[target["name"]] = "{" + unit[0] + ":one}"
                    target["name"], target["near"] = units[target["name"]], ""
                if not box:
                    target["name"] = short_in_name(target["name"], words, task)
                    if row["verb"] == "click" and "{" not in target["name"] and target["name"]:
                        target["name"] = self._other_form(target["name"], words, (out.get("recorded") or [])[at + 1:], str(out.get("final_text") or ""))
                    letter = lone_letter(target["name"], task) if row["verb"] == "click" and not fixed and "letter" not in params else ""
                    if letter:
                        return self._learn(task, url, site, key, {**out, "params": {**(out.get("params") or {}), "letter": letter}},
                                           base_values=base_values, replaces=replaces)
                before_it = steps[-1] if steps else {}
                if row["verb"] == "click" and target.get("role") == "link" and _GAP.fullmatch(target["name"]) and "within" not in target and \
                        before_it.get("verb") in ("click", "hover") and not (before_it.get("after") or {}).get("url") and not DISMISS.search(
                        str((before_it.get("target") or {}).get("name") or "")) and all(s["verb"] in ("click", "hover") for s in steps):
                    target["menu"] = True  # the step before opened a menu: another value may stand in a part that stays closed
                # a selector that holds a task value (an address with the product in it) fits only that value
                target["cands"] = [c for c in target.get("cands") or [] if not value_in(c, params) and without_tokens(c) == c]
                if "{" not in target["name"]:
                    target.pop("first_named", None)
                lead = re.match(r"(?:(?:the|an?)\s+|[.#@])?\{\w+\}(?=\s+\S)", target["name"], re.I)
                if target.get("role") == "option" and (own := re.match(r"\{\w+\}(?=\s?[,(\u2013-])", target["name"])):
                    target["starts"] = own.group(0)  # "Prague, Czech Republic": the next one is in another country
                if lead:
                    target["lead"] = lead.group(0)  # the task value starts a longer name (a whole product card)
            leads = numbered_link(target, (row.get("after") or {}).get("url") or "", url, params) if row["verb"] == "click" and target else \
                numbered_page(value, url, params) if row["verb"] == "goto" and row.get("linked") else ""
            if leads and row["verb"] == "goto":  # the same as a click on that link
                row, target, value = {**row, "verb": "click"}, {"role": "link", "name": "", "near": "", "cands": []}, ""
            # an address the model wrote, or one behind a link that the task's words did not choose
            own = row["verb"] == "goto" or row["verb"] == "click" and not typed and not leads and not chosen_by_task({"target": target})
            step = {
                "verb": row["verb"],
                "target": target,
                "before": without_tokens(address(row.get("before") or "")),
                "value": ("{" + v_name + "}") if v_name else part if part else address(value, True) if row["verb"] == "goto" else typed_gaps(value, params),
                "after": {k: (without_tokens(address(v, own)) if k == "url" else _marks_for(v, params, typed_secrets, answers))
                          for k, v in (row.get("after") or {}).items()},
                **({"leads": leads} if leads else {}),
                **({"calendar": row["calendar"]} if row.get("calendar") else {}),
            }
            name = str((target or {}).get("name") or value)
            if (row["verb"] == "click" and target or row.get("linked")) and step["after"].get("url") and (
                    A_PICK.search(task) and "{" not in name and (_low(name) not in _low(task) or twins) or re.search(r"\bor\b", _NEITHER.sub(" ", task)) and not any(r["verb"] == "keep" for r in out["recorded"])):
                step["of"] = row.get("_from")  # "the one with the most iron", from a list: another one may be it once that says something else
            fields |= {m.group(1) for c in (row.get("target") or {}).get("cands") or [] for m in [re.search(r'\[name="([^"]+)"\]', c)]
                       if m and "{" in str(step["value"])}
            if row["verb"] in ("fill", "choose") and "{" in str(step["value"]) and len(str(value)) >= 4:
                after_u = (step.get("after") or {}).get("url") or ""
                if not after_u:
                    # capture composed query params (e.g. year1=199001 from year=1990) when the form submits later
                    for nxt in (out.get("recorded") or [])[at + 1:]:
                        nxt_u = (nxt.get("after") or {}).get("url") or ""
                        if "?" in nxt_u:
                            composed |= {k: "".join(step["value"] if i % 2 else "{*}" if x else "" for i, x in enumerate(re.split(f"({re.escape(str(value))})", v, maxsplit=1)))
                                         for k, v in parse_qsl(urlsplit(nxt_u).query) if str(value) in v and str(value) != v}
                            break
            if row.get("code") and "{" in str(step["value"]):  # "Vermont" is "VT" in the addresses from here on, wherever that was not so before
                old = parse_qsl(urlsplit(row.get("before") or "").query)
                later = [kv for nxt in out["recorded"][at + 1:] for kv in parse_qsl(urlsplit((nxt.get("after") or {}).get("url") or "").query)]
                step["code_in"] = sorted({k for k, v in later if v == row["code"] and (k, v) not in old and all(w == v for j, w in later if j == k)})
                composed |= dict.fromkeys(step["code_in"], "{*}")
            if row["verb"] in ("fill", "choose") and "{" in str(step["value"]) and at + 1 < len(out["recorded"]):  # "?d1=12&m1=4" as soon as a day is given
                said = dict(parse_qsl(urlsplit(address(now := out["recorded"][at + 1].get("before") or "")).query))
                fields |= {k for k in mirrored(row.get("before") or "", now) if "{" not in said.get(k, "")}
            if row["verb"] == "click" and target and target.get("role") == "option" and "{" in str(target.get("name") or ""):
                beside.update(w.strip() for k in ("name", "near") for w in re.split(r"\{[^{}]*\}|,| [-\u2013] ", str(target.get(k) or "")) if len(re.findall(r"[^\W\d_]", w)) > 2)
            for where in (step, step["after"]):
                for k in ("before", "url"):
                    for unit, gap in units.items() if isinstance(where.get(k), str) else ():
                        where[k] = re.sub(r"(?<==)" + re.escape(unit) + r"(?=&|$)", lambda _m, gap=gap: gap, where[k], flags=re.I)
                    for key, holds in composed.items() if isinstance(where.get(k), str) else ():
                        where[k] = re.sub(rf"(?<=[?&]){re.escape(key)}=[^&]*", lambda _m, key=key, holds=holds: f"{key}={holds}", where[k])
                    if isinstance(where.get(k), str):
                        where[k] = open_words(open_fields(where[k], fields), beside)
            if row["verb"] == "fill" and v_name and len(value) > 2:
                entered.append(v_name)
            if step["after"].get("url"):
                if entered and row["verb"] in ("click", "press") and not chosen_by_task(step) and re.search(
                        r"\d", re.sub(r"\{[^{}]*\}", "", step["after"]["url"])):
                    step["typed"] = entered  # the search box decides which page this leads to, by its number
                entered = []
            elif entered and step["after"].get("appear") and row["verb"] in ("click", "press") and not chosen_by_task(step):
                step["entered"], entered = entered, []  # the results within the page name what was typed
            if set(step["after"]) == {"gone"} and typed and "{" not in json.dumps(step["after"]["gone"]):
                step["after"]["any"] = True  # which lines go depends on the value typed before
            typed = typed or "{" in str(step["value"])
            own = json.dumps([step["value"], (target or {}).get("name")])
            if target and "{" not in own and set(re.findall(r"\{(\w+)(?::\w+)?\}", target.get("near") or "")) - placed:
                target["by_near"] = True  # only the text beside it says which one is meant
                if target.get("role") == "link" and re.fullmatch(r"\S*\d\S*", target["name"]) and _low(target["near"]).startswith(_low(target["name"]) + " ") and \
                        value_in(unquote_plus((row.get("after") or {}).get("url") or ""), {"code": target["name"]}):
                    target["code"] = True  # "INV-0042", in the row of what the task names: another row has a code of its own
            placed |= set(re.findall(r"\{(\w+)(?::\w+)?\}", own))
            if row["verb"] == "goto" and _one_thing(value, list(params.values())):
                step["one_thing"] = True
            if target2:
                step["target2"] = target2
            if from_page:
                step["value"], step["value_from_page"] = "", from_page
            if row.get("sends"):
                step["sends"] = True
                if row.get("asks") and not row.get("commits"):
                    step["asks"] = True
            if row.get("commits"):
                step["commits"] = row["commits"]
            steps.append(step)
        if not steps and (base_values or out.get("prefix")):
            return False
        steps = straight_there(steps, url)
        if out.get("table"):
            answer_spec = self._several(out, task, params)
        elif out.get("verdict"):
            answer_spec = {"kind": "several", "names": []}  # the steps and the notes are saved; the verdict is the model's
        else:
            out["acting"] = acting_params({"steps": steps, "start_url": templatize(url, params, url=True)})
            answer_spec, under = self._known_by(out, out, task, params)
            title = "" if fixed or under else title_beside(answer_spec, task, params)
            if title and "title" not in params:
                return self._learn(task, url, site, key, {**out, "params": {**(out.get("params") or {}), "title": title}},
                                   base_values=base_values, replaces=replaces)
        if out.get("left_out"):
            answer_spec["left_out"] = out["left_out"]
        for st in steps if not answer_spec.get("card") else ():
            st.pop("entered", None)  # "Leeds" in the offers under a box is no result yet
        moved = _path_key(out.get("final_url") or "").partition("?")[0] != _path_key(url).partition("?")[0]
        answer_spec["named"] = sorted(n for n, v in params.items() if n not in secret and len(v) > 2 and re.search(r"[^\W\d_]", v)
                                      and value_in(str(out.get("final_text") or ""), {n: v}) and (moved or not steps or _low(v) not in _low(out.get("start_text"))))
        answer_spec["on_page"] = sorted(x for x in names_in(_GAP.sub(" ", templatize(task, params))) if says_name(str(out.get("final_text") or ""), x))
        if answer_spec["kind"] == "pattern" and beside:
            answer_spec.update({k: open_words(answer_spec[k], beside) for k in ("pre", "post")})
        skill = route_skill(site=site, start_url=url, task=task, params=params, steps=steps, answer_spec=answer_spec,
                            secret_params=secret)
        if best_by_place(skill, True):
            skill["answer"]["page"] = same_text(out.get("final_text") or "")
        skill["kinds"] = {n: kind_of(v) for n, v in params.items() if n not in secret}
        used_in = json.dumps([[s.get("value"), (s.get("target") or {}).get("name"), s.get("after"), s.get("leads")] for s in steps] + [skill["start_url"]])
        skill["makes"] = makes(used_in, {n: v for n, v in params.items() if n not in secret}, task)
        if alike := [[n for n in names if n not in secret] for names in alike]:
            skill["alike"] = alike
        text = str(out.get("final_text") or "")
        # the number that chose the page, where the page says it: another one's has that one's number
        by_address = json.dumps([[s.get("value") if s["verb"] == "goto" else "", s.get("leads"), (s.get("after") or {}).get("url")] for s in steps] + [skill["start_url"]])
        skill["says_number"] = [n for n in skill["makes"] if "{" + n in by_address and says_number(text, params[n])]
        skill["says_none"] = found_none(text)
        skill |= {k: True for k in ("seen", "struck") if out.get(k)}
        if not moved and not any((s.get("after") or {}).get("url") for s in steps):
            skill["start_url"] = by_number(skill["start_url"], {n: v for n, v in params.items() if n not in secret}, "\n".join(x for k, x in out.get("heads") or [] if k == "H1"))
        if any(n not in secret and is_title(v, out.get("head") or "") for n, v in params.items()):
            skill["titled"] = True  # so is the page of another one: "Dune Messiah" is not the page of "Dune"
        about = [n for n, v in params.items() if n not in secret and n not in acting_params(skill) and names_page(v, out.get("head") or "") and not any(
            len(w) > len(v) and value_in(w, {n: v}) and not names_page(v, re.sub(re.escape(w), " ", out.get("head") or "", flags=re.I)) for w in params.values())]  # "Skowhegan" stands there for "Skowhegan Savings Bank"
        if about and ("{" in templatize(out.get("final_url") or "", params, url=True) or ":id}" in skill["start_url"]):
            skill["about"] = about  # it steers nothing, but the page of another one has that one's name in its heading
        if moves(task) and any(A_DATE.search(x := _GAP.sub(" ", str(said or ""))) or re.fullmatch(r"\d{1,2}", x.strip()) for s in steps for said in (
                s.get("value"), (s.get("target") or {}).get("name"), s.get("leads"))):
            return False  # "next Friday" was typed as a date that is another one next week
        if compared_pages(skill):
            return False  # another page of the same kind was inspected, or a kept fact ignored: another one may win next time
        # A value that steers no step ("the second book") cannot be another one on a replay. It stays in the saved task as a
        # plain word, so the route serves every task that has the same word there. Never for anything like a password.
        idle = {n: v for n, v in params.items() if n not in acting_params(skill) and n not in (base_values or {})}
        # "oral", where the task says "orally": it is that word which the next task has to say too
        in_words = {n: w[0] for n, v in idle.items() if len(v) > 2 and not value_in(task, {n: v}) and len(w := list({x for x in re.findall(r"\w+", _low(task)) if _low(v) in x})) == 1}
        # but one that the page of the answer says, and the start did not, tells whose page it is ("Sweden" of a skier): another one's says another
        shown = {n: v for n, v in idle.items() if n not in secret and n not in in_words and not _PRIVATE.search(n) and re.fullmatch(r"[^\W\d_][^\d_]{2,}", v) and value_in(str(out.get("final_text") or ""), {n: v}) and not (
            steps and not moved and value_in(str(out.get("start_text") or ""), {n: v}))} if acting_params(skill) and not out.get("table") else {}
        if shown:
            skill["shown"] = shown
            idle = {n: v for n, v in idle.items() if n not in shown}
        if idle and fixed is None and not secret & set(idle) and not any(_PRIVATE.search(n) for n in idle):
            return self._learn(task, url, site, key, out, base_values=base_values, replaces=replaces, fixed={n: in_words.get(n) or v for n, v in idle.items()})
        if fixed:
            skill["fixed"] = sorted(fixed.values())
            skill["says"] = [v for n, v in (out.get("params") or {}).items() if fixed.get(n, v) != v and value_in(str(out.get("final_text") or ""), {n: v})]  # "oral" is on the page too: another one's may say "intravenous"
        self.eng.store.save_action_skill(skill, replaces=replaces)
        spans = spans_for(task, params)
        if spans is not None:
            self.eng.store.save_action_pointer(key, skill["skill_id"], spans)
        return True

    @staticmethod
    def _known_by(got: dict, out: dict, task: str, params: dict[str, str]) -> tuple[dict[str, Any], tuple | None]:
        """What the answer ``got`` can be known by when the page is read again, and the line under which it stood."""
        got = {**got, "evidence": telling_line(got["answer"], got["evidence"], out.get("final_text") or "", task, params, out.get("start_text") or "")}
        under = line_below(got["answer"], got["evidence"], out.get("final_text") or "")
        if under and not asked_for(under[0], task, params):
            under = None
        answer_spec = make_answer_spec(got["answer"], under[1] if under else got["evidence"], out.get("final_text") or "", params,
                                       start_text=out.get("start_text") or "", el=dict(got["answer_el"]) if got.get("answer_el") else None)
        if under:
            if answer_spec["kind"] == "literal":  # the whole line is the answer
                answer_spec.update(kind="pattern", pre="", post="")
            answer_spec["above"] = templatize(under[0], params)
            answer_spec.pop("row", None)
        if answer_spec.get("row") and not re.search(r"[\d{]", answer_spec["pre"]) and names_it(answer_spec["pre"], task, params):
            del answer_spec["row"]  # "Copper, Cu | 0.754 mg | ...": the row is headed by what the task asks for, not by data
        if answer_spec["kind"] == "pattern" and not answer_spec.get("row") and re.fullmatch(r"\d[\d.,]*", answer_spec["answer"]) and \
                re.fullmatch(r"\s*\([^(){}]*\)", answer_spec["post"]) and asked_for(answer_spec["pre"], task, params):
            answer_spec["note"] = True  # what stands in the brackets is about this one answer
        if answer_spec["kind"] == "literal" and (around := lines_around(got["answer"], out.get("final_text") or "", params)):
            answer_spec["around"] = around
        beside = _GAP.sub(" ", str(answer_spec.get("pre") or "") + " " + str(answer_spec.get("post") or ""))
        # "Logi Combo - Black (MK270) $33.00" names the thing, but in words that only this one has: no line for another
        only_its = answer_spec["kind"] == "pattern" and not under and "{" in answer_spec["pre"] + answer_spec["post"] and bool(
            words := re.findall(r"[^\W\d_]{3,}", beside)) and not any(asked_for(w, task, params) for w in words)
        own = str((answer_spec.get("el") or {}).get("lead") or "")  # its own label, on the same line ("License: MIT")
        if (answer_spec["kind"] == "literal" or only_its) and not (own and names_it(own, task, params)):
            # the task asks for what the line above the answer (or under it) says: the answer is what stands there, on
            # any page. Its place among the page's cells would be another row's when the page has more of them.
            for side, label in labels_of(got["answer"], out.get("final_text") or ""):
                known = {**answer_spec, "kind": "pattern", "pre": "", "post": "", side: label}
                if names_it(label, task, params) and _low(read_answer(known, out.get("final_text") or "", params,
                                                                      start_text=out.get("start_text") or "")[0]) == _low(got["answer"]):
                    answer_spec = known
                    break
        counted = re.fullmatch(r"(\d[\d.,]*)( [^\W\d_][^\d{}]{1,30})", squash(got["answer"]))
        if answer_spec["kind"] == "literal" and counted and answer_spec.get("fresh") and not answer_spec.get("around") and squash(
                answer_spec["line"]).rstrip(" .") == squash(got["answer"]).rstrip(" ."):
            known = {**answer_spec, "kind": "pattern", "pre": "", "post": squash(answer_spec["line"])[len(counted[1]):], "answer": counted[1]}
            if read_answer(known, out.get("final_text") or "", params, start_text=out.get("start_text") or "")[0] == counted[1]:
                return {**{k: v for k, v in known.items() if k != "el"}, "unit": counted[2]}, None
        if got.get("whose") is not None:
            answer_spec["whose"] = {n: k for n, k in got["whose"].items() if n in params}
            heads = {templatize(h, params) for _, h in out.get("heads") or [] if not AN_ECHO.search(h)}
            answer_spec["headed"] = {n: its for n in params if (its := sorted(h for h in heads if "{" + n + "}" in h))}  # "{city} overview"
        if aside := said_aside(answer_spec, got["evidence"], out.get("final_text") or "", params):
            answer_spec["aside"] = aside
        if place := place_under(answer_spec, out.get("final_text") or "", params):
            answer_spec["place"] = place
        typed_in = [r for r in out.get("recorded") or [] if r.get("verb") == "fill"]
        opened = any(r.get("verb") == "click" and value_in(str((r.get("target") or {}).get("name") or ""), params) for r in out.get("recorded") or [])
        if card := card_under(answer_spec, out.get("final_text") or "", params, set() if opened else {
                n for n, v in params.items() if any(_low(r.get("value")) == _low(v) for r in typed_in)}):
            answer_spec["card"] = card
        if _NEWEST.search(task) and (top := on_top(answer_spec, out.get("final_text") or "", params)) and _low(top[0]) == _low(got["answer"]):
            answer_spec["newest"] = True
        if answer_spec["kind"] == "pattern" and (fact := inline_fact(answer_spec, task, params)):
            answer_spec["inline"] = fact
        elif answer_spec["kind"] == "pattern" and (fact := counted_fact(answer_spec, task, out.get("final_text") or "")):
            answer_spec["counts"] = fact
        elif answer_spec["kind"] == "pattern" and in_a_pair(answer_spec, task, params):
            answer_spec["pair"] = True
        if answer_spec["kind"] == "pattern" and _GAP.search(answer_spec["pre"] + answer_spec["post"]):
            for kind in dict.fromkeys(k for k, x in out.get("heads") or [] if _low(x) == _low(got["evidence"])):
                said = said_in_heads(answer_spec, out["heads"], kind, params)
                if [_low(x) for x in said].count(_low(got["answer"])) == 1:
                    answer_spec["head"] = [kind, [_low(x) for x in said].index(_low(got["answer"])), len(said)]
        if (label := (answer_spec.get("el") or {}).get("label")) is not None:
            answer_spec["el"]["asked"] = bool(answer_spec["el"].pop("whole", False)) and asked_for(label, task, params)
            answer_spec["el"]["label"] = templatize(label, params)
        if col := (answer_spec.get("el") or {}).get("col"):  # another value stands in another column
            answer_spec["el"]["col"] = "" if got.get("cross") else templatize(col, params)
        if lead := (answer_spec.get("el") or {}).get("lead"):
            answer_spec["el"]["lead"] = templatize(lead, params)
        near_name = min(((n, way) for n, way in (got.get("beside") or {}).items() if n in params),
                        # the closest: its own row, not the heading from which the answer is so many rows down
                        key=lambda x: x[1]["up"] + x[1]["rel"].count(" > "), default=None)
        if near_name:
            answer_spec["beside"] = {"param": near_name[0], **near_name[1]}
            if col := answer_spec["beside"].get("col"):
                answer_spec["beside"]["col"] = templatize(col, params)
            if (answer_spec.get("el") or {}).get("label") and not answer_spec["el"].get("block"):  # no table's head row
                answer_spec["beside"]["label"] = answer_spec["el"]["label"]
        if got.get("cross") and not under and set(got["cross"].values()) <= set(params):
            answer_spec["cross"] = got["cross"]
            return answer_spec, under
        own_card = answer_spec.get("card") or answer_spec.get("beside") and not (answer_spec["kind"] == "pattern" and _GAP.search(answer_spec["pre"] + answer_spec["post"]))
        if "acting" in out and not own_card and (part := section_of(got["evidence"], out.get("final_text") or "", out.get("sections") or [], task, params, out["acting"]) or (
                None if under or answer_spec.get("el") else own_part(answer_spec, got["evidence"], out.get("final_text") or "", out.get("sections") or [], params))):
            answer_spec["section"] = part
            for k in ("beside", "place", "head", "newest"):
                answer_spec.pop(k, None)
        for k in ("pre", "post"):  # "2 August  Monday  Summer bank holiday", "Tue, 13 August": another date is another day of the week
            if answer_spec["kind"] == "pattern" and _GAP.search(answer_spec[k]):
                answer_spec[k] = re.sub(r"\b(?:Mon|Tues|Wednes|Thurs|Fri|Satur|Sun)day\b|\b(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)(?=, )", lambda m: m[0] if _low(m[0]) in _low(task) else "{*:day}", answer_spec[k])
        if not under and not answer_spec.get("section") and (over := named_over(got["evidence"], out.get("final_text") or "", task, params)):
            answer_spec["over"] = over
            if answer_spec["kind"] == "literal" and over[1] == 1 and re.fullmatch(r"\d[\d.,]*", got["answer"]) and (
                    unit := re.fullmatch(re.escape(got["answer"]) + r"(\s*[^\d\n]{1,12})", str(answer_spec.get("line") or ""))):
                answer_spec.update(kind="pattern", pre="", post=unit[1], above=over[0])  # "37.3 Å²" right under "Topological Polar Surface Area", which the task asks for
        return answer_spec, under

    def _several(self, out: dict, task: str, params: dict[str, str]) -> dict[str, Any]:
        """The same for an answer of several values: each fact by itself, or a list by the block that repeats."""
        table = out["table"]
        spec: dict[str, Any] = {"kind": "several", "names": [templatize(n, params) for n in table["names"]]}
        if work := table.get("work"):
            # worked out again only for a page's one value and those noted before, or for a difference of two rows that the task
            # names each by a word of its own: who "the leader" or "the cheapest" is, and what a total is of, may be another by then
            at = [c for r in out.get("cells") or [[{}]] for c in r]
            said = [set(task_words(task)) & _words(str(c.get("evidence") or "")) for c in at if "kept" not in c]
            if not work["sign"] or A_BEST.search(task) or any("text" in c for c in at) or len(said) > 1 and (
                    work["how"] == "total" or not all(x - set().union(*said[:i], *said[i + 1:]) for i, x in enumerate(said))):
                return spec
            spec["work"] = work
        if out.get("cells"):
            if several.decides(task, params.values()) and any("text" in c for r in out["cells"] for c in r):
                return spec  # one of the things the task names may be the answer: the model decides each time
            return {**spec, "cells": [[c if "kept" in c else {"text": templatize(c["text"], params)} if "text" in c else
                                       {"fact": self._known_by(c, out, task, params)[0]} for c in r] for r in out["cells"]]}
        if table.get("pick"):
            top = table["want"]
            bare = {n: v.strip(" $€£¥₹") for n, v in params.items()}  # the task's "£20" is a limit of 20
            if top > 1 and not several.says_how_many(task, top) or any(choose.place_of(p) > 1 and choose.place_of(p) not in choose.places(task) for p in table["pick"]):
                return spec
            return {**spec, "names": [templatize(c, params) for c in table["columns"]], "list": out["list"], "top": top,
                    "pick": [{**p, "by": templatize(p["by"], params), "value": typed_gaps(p["value"], params if p["value"] in params.values() else bare)} for p in table["pick"]]}
        if len(table["rows"]) == 1:
            return spec
        found, n = out.get("list"), len(table["rows"])
        if (found or {}).get("more"):
            return spec if several.picks(task, params) or found["want"] and not several.says_how_many(task, found["want"]) else {**spec, "list": found}
        said = several.says_how_many(task, n)
        # Not when the model chose among the things, or left some out: then only it can say which ones count next time.
        if not found or several.picks(task, params) or not (said or found["count"] == found["before"] + n):
            return spec
        if not said:  # all that the page lists, however many those are next time
            return {**spec, "list": {**{k: v for k, v in found.items() if k != "count"}, "more": "here", "want": 0, "only": True}}
        return {**spec, "list": {**found, "rows": n, "said": said}}

    @staticmethod
    def _other_form(name: str, params: dict[str, str], later: list[dict], page: str = "") -> str:
        """The gap for a link that writes a value of the task another way: "Ball, Albert" for Albert Ball, or the "S" of an
        index of letters, when Sphynx is what was opened from there or stands on the ``page`` that it led to."""
        got = [n for n, v in params.items() if _low(fill_in("{" + n + ":surname}", {n: v})) == _low(name)]
        kind = "surname"
        if len(name) == 1 and name.isalpha():
            kind = "initial"
            last = all(r.get("verb") in ("scroll", "wait", "keep") for r in later)
            got = [n for n, v in params.items() if len(v) > 2 and _low(v[:1]) == _low(name) and (last and value_in(page, {n: v}) or any(
                r.get("verb") == "click" and _low((r.get("target") or {}).get("name")).startswith(_low(v)) for r in later))]
        return "{" + got[0] + ":" + kind + "}" if len(got) == 1 else name

    # ---- when it does not work ----------------------------------------------------------------------------------------------

    def _asks(self, confirm: Callable[[dict], bool] | None, web: Web) -> Callable[[dict], bool] | None:
        """``confirm`` as the browser calls it: only a real yes counts, and the time the user takes is not the run's."""
        if confirm is None:
            return None

        def ask(about: dict) -> bool:
            t0 = time.monotonic()
            try:
                return confirm(about) is True
            finally:
                took = time.monotonic() - t0
                self._waited += took
                web._deadline += took
        return ask

    @staticmethod
    def _ended(tab: Tab, login: sessions.Session | None, url: str, notes: dict, trace: Trace | None, result: Callable, *, account: str = "",
               done: bool = False):
        """The result to give if the page is of another account, or signed out (which no longer matters once the task is ``done``), else None."""
        kind, why = sessions.check_session_health(tab, login, url, expected_account=account)
        if kind == "wrong_account":
            notes["wrong_account"] = why
            return result("wrong_account", "wrong_account", reason=f"WRONG_ACCOUNT: {why}", trace=trace)
        if kind == "signed_out" and not done:
            notes["signed_out"] = True
            return result("signed_out", "unsure", reason=sessions.ended(login, why) if login is not None else f"SIGNED_OUT: {why}", trace=trace)
        return None

    def _after_failure(self, out, trace, tab, task, url, fallback, fallback_runner, meter, deadline, notes, result, learn, in_session=False):
        if out.get("approval"):
            notes.update({"confirm": out["confirm"]} if out.get("confirm") else {})
            return result("approval_required", "approval_required", reason=f"APPROVAL_REQUIRED: {out.get('why')}", trace=trace)
        trace.outcome = trace.outcome or "failed"
        if (self._sent_before or tab is None and trace.sent or tab is not None and (tab.did or not set(trace.sent) <= set(tab.sent))) and not (
                fallback and not in_session and self._only_a_question(task, trace, meter, deadline)):
            # something may have been done: starting again elsewhere could do it twice, unless the task asks for no deed at all. In a session
            # the question may be about what was done before ("what is the total now?"), and another browser knows nothing of that
            notes["no_fallback"] = "data was already sent in this run" + (f": {tab.did[0]}" if tab is not None and tab.did else "")
            return result("unsure", "unsure", reason=f"stopped after sending data: {out.get('why')}", trace=trace)
        return self._fallback_or_fail(task, url, trace, fallback, fallback_runner, meter, deadline, notes, result,
                                      reason=str(out.get("why") or "compass could not finish"), learn=learn, tab=tab)

    def _only_a_question(self, task: str, trace: Trace, meter, deadline: float) -> bool:
        """Does the task ask for nothing but an answer? Then another tool that starts it again has nothing to do twice. Only the user's own
        words are asked about, nothing of the page. In doubt it does not."""
        if not only_reads({"summary": task, "steps": []}):
            return False
        t0 = time.monotonic()
        try:
            reply = self.eng._call_llm(meter, system=DEED_SYSTEM, max_out=1500, effort="low", tag="act_deed", deadline=deadline, most_s=SHORT_S,
                                       json_schema=DEED_SCHEMA, schema_name="deed", messages=[{"role": "user", "content": f"THE TASK TO JUDGE:\n{task}\n\nDoes it ask for a deed or for an answer?"}])
            asks_for = (reply.get("json") or {}).get("asks_for")
        except Exception as exc:  # noqa: BLE001 - also with no money or no key: whoever asked still has to say what was sent, or has his answer
            asks_for = f"? {exc}"[:200]
        trace.turn(asks_for=asks_for, s=round(time.monotonic() - t0, 2))
        return asks_for == "answer"

    @staticmethod
    def _build_handoff(url: str, tab: Tab | None, trace: Trace, reason: str, remaining_s: float) -> HandoffContext:
        current = ActionRunner._url(tab)
        visited: list[str] = []
        for candidate in [url, *(str(s.get("url") or "") for s in trace.steps), current]:
            if candidate and candidate.startswith(("http://", "https://")) and candidate not in visited:
                visited.append(candidate)
        done_steps = [_describe(s) for s in trace.steps if s.get("ok")][-8:]
        if trace.hide:
            current = _scrub(current, trace.hide)
            visited = _scrub(visited, trace.hide)
            done_steps = _scrub(done_steps, trace.hide)
            reason = _scrub(reason, trace.hide)
        return HandoffContext(
            start_url=url,
            current_url=current,
            visited_urls=visited,
            completed_steps=done_steps,
            reason=reason,
            remaining_s=remaining_s,
            untrusted_hint=True,
        )

    @staticmethod
    def _accepts_handoff(fn: Callable[..., Any]) -> bool:
        try:
            sig = inspect.signature(fn)
        except (TypeError, ValueError):
            return False
        for p in sig.parameters.values():
            if p.name == "handoff" or p.kind == inspect.Parameter.VAR_KEYWORD:
                return True
        return False

    def _fallback_or_fail(self, task, url, trace, fallback, fallback_runner, meter, deadline, notes, result, *, reason: str,
                          learn: bool = False, tab: Tab | None = None):
        if trace.outcome == "human_check" or not fallback:
            return result("unsure", "unsure", reason=reason, trace=trace)
        left = max(20.0, deadline - time.monotonic())
        handoff = self._build_handoff(url, tab, trace, reason, left)
        notes["fallback_triggered"] = True
        notes["handoff"] = handoff.to_dict()
        t_fb = time.monotonic()
        if fallback_runner is not None:
            if self._accepts_handoff(fallback_runner):
                fb = fallback_runner(task, url, timeout_s=left, handoff=handoff)
            else:
                fb = fallback_runner(task, url, timeout_s=left)
        else:
            fb = run_browser_use_sync(task, url, model=self.eng.model, effort=self.eng.effort, api_key=self.eng.api_key,
                                      ledger=self.eng.ledger, timeout_s=left, headless=self.eng.headless,
                                      handoff=handoff, tag="compass_act_fallback")
        trace.record_phase("fallback", time.monotonic() - t_fb)
        fb = validate_fallback_outcome(fb, start_url=url)
        meter.add(calls=fb.model_calls, usd=fb.usd)
        notes["fallback_s"] = round(fb.elapsed_s, 3)
        if fb.invalid:
            trace.failure, trace.outcome = "invalid_run", "invalid_run"
            notes["invalid_run"] = fb.invalid_reason
            return result("invalid_run", "invalid_run", reason=f"INVALID_RUN: {fb.invalid_reason}", trace=trace)
        if not fb.ok or not fb.answer:
            return result("unsure", "unsure", reason=fb.error or reason, trace=trace)
        trace.mode = trace.mode + "+fallback"
        if learn and trace.failure in ("stuck", "turn_limit", "gave_up"):
            self.eng.store.save_stuck(site_of(url), task, url)  # go straight there next time
        return result("fallback", "browser_use_fallback", answer=fb.answer, trace=trace)

    # ---- bits -----------------------------------------------------------------------------------------------------------

    @staticmethod
    def _url(tab: Tab | None) -> str:
        if tab is None:
            return ""
        try:
            return tab.url()
        except Exception:  # noqa: BLE001
            return ""

    @staticmethod
    def _photo(tab: Tab, path: str | os.PathLike) -> dict[str, str]:
        """The answer stands whether or not a picture of the page could be taken."""
        try:
            return {"picture": tab.picture(path)}
        except Exception as exc:  # noqa: BLE001
            return {"picture_error": str(exc)[:200]}

    @staticmethod
    def _ev(out: dict) -> list[PageEvidence]:
        if peek_ev := out.get("peek_evidence"):
            now = time.time()
            seen: dict[str, list[str]] = {}
            for u, snip in peek_ev:
                seen.setdefault(str(u or ""), []).append(str(snip or ""))
            return [PageEvidence(url=u, title="", status=200, opened_with="peek",
                                 snippet=" | ".join(dict.fromkeys(filter(None, snips)))[:240], captured_at=now)
                    for u, snips in seen.items()]
        return [PageEvidence(url=out.get("final_url") or "", title="", status=200, opened_with="browser",
                             snippet=(out.get("evidence") or "")[:240], captured_at=time.time())]

    def _save_trace(self, trace: dict) -> None:
        if self.trace_dir is None:
            return
        try:
            self.trace_dir.mkdir(parents=True, exist_ok=True)
            (self.trace_dir / f"{trace['run_id']}.json").write_text(json.dumps(trace, ensure_ascii=False, default=str),
                                                                    encoding="utf-8")
        except OSError:
            pass


class LiveActionSession:
    """Stateful multi-turn browser session: keeps one live tab, active filters, open sub-tabs, downloads, and prior-turn
    memory across follow-up ``act()`` calls without restarting from the homepage.

    Reports ``status="session_lost"`` explicitly if the underlying browser tab dies or is closed instead of silently
    opening a fresh homepage tab.
    """

    def __init__(
        self,
        engine: "Compass",
        start_url: str,
        *,
        commit_approved: bool = False,
        session: str = "",
        expected_account: str = "",
        confirm: Callable[[dict[str, Any]], bool] | None = None,
        effort: str = "low",
        max_turns: int = 12,
        max_time_s: float = 600.0,
        trace_dir: str | os.PathLike | None = None,
        download_dir: str | os.PathLike | None = None,
        enable_vision: bool = False,
        owns_engine: bool = False,
    ):
        self.eng = engine
        self._owns_engine = owns_engine
        self.start_url, _, basic = sessions.split_login((start_url or "").strip())
        if not self.start_url:
            raise ValueError("LiveActionSession requires a start_url")
        self.base_commit_approved = bool(commit_approved or confirm is not None)
        self.confirm = confirm
        self.session_name = session
        self.runner = ActionRunner(engine, effort=effort, max_turns=max_turns, trace_dir=trace_dir, enable_vision=enable_vision)
        self.base_site = site_of(self.start_url)
        self.site = self.base_site
        self.login = sessions.load(self.base_site, session) if session else None
        if self.login is not None:
            self.site = self.login.key
        self.expected_account = (expected_account or (self.login.account if self.login is not None else "")).strip()
        self._deadline = time.monotonic() + max_time_s
        self.web = Web(
            self.start_url,
            commit_approved=self.base_commit_approved,
            deadline=self._deadline,
            fresh=True,
            state=self.login.state if self.login else None,
            choice=self.eng.browser,
        )
        self.web.basic = basic
        self.web.confirm = self.runner._asks(confirm, self.web)
        self.tab: Tab = Tab(self.web, self.start_url, download_dir=download_dir)
        if self.login is not None or self.expected_account:
            self.tab.account = self.expected_account or (self.login.name if self.login is not None else "")
        self.turns: list[dict[str, Any]] = []
        self._closed = False

    def __enter__(self) -> "LiveActionSession":
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.close()

    @property
    def url(self) -> str:
        return self.runner._url(self.tab) if not self._closed else ""

    @property
    def downloads(self) -> list[dict[str, Any]]:
        return list(self.tab.downloads)

    def is_alive(self) -> bool:
        return (not self._closed) and self.tab.is_alive()

    def observe(self) -> dict[str, Any]:
        self.runner._waited, self.runner._early = 0.0, []
        self.runner._spec_act, self.runner._spec_pick, self.runner._spec_waste = [], [], 0

        if not self.is_alive():
            raise PageError("browser session is closed or lost")
        return self.tab.observe()

    def state(self) -> tuple[str, str]:
        self.runner._waited, self.runner._early = 0.0, []
        self.runner._spec_act, self.runner._spec_pick, self.runner._spec_waste = [], [], 0

        if not self.is_alive():
            raise PageError("browser session is closed or lost")
        return self.tab.state()

    def _prior_memory_hint(self) -> str:
        if not self.turns:
            return ""
        lines = ["PRIOR TURNS IN THIS SAME LIVE BROWSER SESSION (the page, filters, tabs, and downloads remain active; "
                 "do NOT restart from the homepage unless asked):"]
        for i, t in enumerate(self.turns[-6:], 1):
            dl_note = f" | downloads: {', '.join(t['downloads'])}" if t.get("downloads") else ""
            lines.append(f"  {i}. Task: {t['task'][:160]} -> {t['status']}: {str(t.get('answer') or '')[:160]} (at {t['url']}){dl_note}")
        return "\n".join(lines)

    def act(
        self,
        task: str,
        *,
        commit_approved: bool | None = None,
        confirm: Callable[[dict[str, Any]], bool] | None = None,
        fallback: bool = False,
        fallback_runner: Callable[..., FallbackOutcome] | None = None,
        learn: bool = False,
        max_time_s: float = 180.0,
    ) -> "CompassResult":
        """Continue working inside the SAME live browser tab without restarting from the start page."""
        from compass.engine import CompassResult, _Meter

        started = time.monotonic()
        meter = _Meter()
        task = sessions.split_login("", squash(task))[1]
        effective_confirm = confirm if confirm is not None else self.confirm
        effective_commit = self.base_commit_approved if commit_approved is None else bool(commit_approved or effective_confirm is not None)
        notes: dict[str, Any] = {"model": self.eng.model, "kind": "action_session", "turn_index": len(self.turns) + 1}

        def result(status: str, source: str, *, answer: Any = None, reason: str = "", trace: Trace | None = None,
                   evidence: list | None = None, learned: bool = False):
            if status == "verified" and self.tab.table is not None:
                notes["data"] = self.tab.table
            self.tab.tell_files(notes, trace)
            self.runner._count_open(meter)
            if trace is not None:
                notes["trace"] = trace.to_dict()
                self.runner._save_trace(notes["trace"])
            res = CompassResult(
                status=status,
                answer=answer,
                source=source,
                reused=False,
                learned=learned,
                reason=reason or None,
                evidence=evidence or [],
                elapsed_s=time.monotonic() - started,
                model_calls=meter.calls,
                usd=meter.usd,
                metadata=notes,
            )
            self.eng._record(self.site, res)
            return res

        self.runner._waited, self.runner._early = 0.0, []
        self.runner._spec_act, self.runner._spec_pick, self.runner._spec_waste = [], [], 0

        if not self.is_alive():
            return result(
                "session_lost",
                "session_lost",
                reason="browser session was lost or closed; refusing to silently restart at the start page",
            )

        cur_url, cur_text = self.tab.state()
        blocked = check_safe_request(task, cur_url or self.start_url, commit_approved=effective_commit)
        if blocked:
            return result("approval_required", "approval_required", reason=blocked)

        # Keep live session policy synchronized for this turn.
        self.web._approved = effective_commit
        self.tab.confirm = self.web.confirm = self.runner._asks(effective_confirm, self.web)
        self.web._stops = self.tab.stops if effective_confirm is not None else None

        deadline = started + max_time_s
        if deadline > self.web._deadline:
            self.web._deadline = deadline

        # Update per-turn baseline so lines that appear in THIS follow-up turn count as new evidence,
        # while existing filters/tabs/downloads stay untouched.
        if self.turns:
            self.tab.start_url = cur_url or self.tab.start_url
            self.tab.start_text = cur_text
        self.tab.peeked = []
        dl_before = len(self.tab.downloads)
        key = goal_key(f"{task} #{self.session_name}" if self.session_name else task, cur_url or self.start_url, effective_commit)
        is_private = bool(self.login is not None or self.expected_account)
        trace = Trace(
            mode="session_continue" if self.turns else "session_start",
            task_hash=key[:12],
            site=self.site,
            start_url=cur_url or self.start_url,
            private=is_private,
        )
        if self.login is not None:
            trace.hide.extend(sessions.private_secrets(self.login))

        if is_private:
            if gone := self.runner._ended(self.tab, self.login, cur_url or self.start_url, notes, trace, result, account=self.expected_account):
                return gone

        out = self.runner._cold(
            self.tab,
            task,
            cur_url or self.start_url,
            trace,
            meter,
            deadline,
            hint=self._prior_memory_hint(),
        )
        new_downloads = [d["filename"] for d in self.tab.downloads[dl_before:]]
        if is_private and self.is_alive():
            if gone := self.runner._ended(self.tab, self.login, cur_url or self.start_url, notes, trace, result, account=self.expected_account,
                                          done=bool(out["ok"])):
                return gone
        if out["ok"]:
            learned = learn and not self.turns and self.runner._learn(task, self.start_url, self.site, key, out)
            trace.outcome = "done"
            self.turns.append({
                "task": task,
                "status": "verified",
                "answer": out["answer"],
                "url": out.get("final_url") or self.runner._url(self.tab),
                "downloads": new_downloads,
            })
            return result("verified", "action_session", answer=without(out["answer"], out.get("left_out")), trace=trace,
                          evidence=self.runner._ev(out), learned=learned)

        if out.get("approval"):
            notes.update({"confirm": out["confirm"]} if out.get("confirm") else {})
            return result("approval_required", "approval_required",
                          reason=f"APPROVAL_REQUIRED: {out.get('why')}", trace=trace)
        if out.get("why") == "session_lost" or not self.is_alive():
            trace.failure, trace.outcome = "session_lost", "failed"
            return result(
                "session_lost",
                "session_lost",
                reason="browser session was lost during turn; refusing to silently restart",
                trace=trace,
            )

        # Fallback only if caller opted in AND no sends occurred and not signed-in/confirm-gated
        allow_fb = bool(fallback and self.login is None and effective_commit and effective_confirm is None)
        res = self.runner._after_failure(out, trace, self.tab, task, cur_url or self.start_url, allow_fb,
                                         fallback_runner, meter, deadline, notes, result, learn=False, in_session=True)
        self.turns.append({
            "task": task,
            "status": res.status,
            "answer": res.answer,
            "url": self.runner._url(self.tab),
            "downloads": new_downloads,
        })
        return res

    def resume_auth(
        self,
        reauth_fn: Callable[[str, str], dict[str, Any] | None] | None = None,
        *,
        expected_account: str = "",
        url: str = "",
    ) -> dict[str, Any]:
        """Safely resume a private session after sign-in/MFA expiry.

        Stops safely on user cancel (``cancelled``), site mismatch (``site_mismatch``), wrong account
        (``wrong_account``), or lost browser/worker (``session_lost``). Never saves unverified state.
        """
        self.runner._waited, self.runner._early = 0.0, []
        self.runner._spec_act, self.runner._spec_pick, self.runner._spec_waste = [], [], 0

        if not self.is_alive():
            return {"ok": False, "status": "session_lost", "reason": "worker or browser tab was lost; cannot resume"}
        want_acct = (expected_account or self.expected_account).strip()
        try:
            if reauth_fn is not None:
                raw_state = reauth_fn(self.base_site, self.session_name or "default")
                if raw_state is None:
                    return {"ok": False, "status": "cancelled", "reason": "user cancelled re-authentication"}
                filtered = sessions.only_site(raw_state, self.base_site)
            else:
                reloaded = sessions.load(self.base_site, self.session_name)
                filtered = sessions.only_site(reloaded.state, self.base_site)
                if not want_acct and reloaded.account:
                    want_acct = reloaded.account
        except KeyboardInterrupt:
            return {"ok": False, "status": "cancelled", "reason": "user cancelled re-authentication"}
        except sessions.SessionError as exc:
            msg = str(exc)
            status = "cancelled" if "cancelled" in msg.lower() else "error"
            return {"ok": False, "status": status, "reason": msg}

        if not filtered.get("cookies") and not filtered.get("origins"):
            return {
                "ok": False,
                "status": "site_mismatch",
                "reason": f"re-authentication returned no cookies or storage for {self.base_site}",
            }

        target_url = (url or self.url or self.start_url).strip()
        try:
            def _apply_and_reload(page):
                ctx = page.context
                ctx.clear_cookies()
                if filtered.get("cookies"):
                    ctx.add_cookies(filtered["cookies"])
                page.goto(target_url, wait_until="domcontentloaded", timeout=25000)

            self.tab.on(_apply_and_reload, limit=30.0)
            self.tab.settle(most_s=4.0, quiet_ms=250)
        except Exception as exc:  # noqa: BLE001
            if not self.is_alive():
                return {"ok": False, "status": "session_lost", "reason": f"browser tab lost during resume: {exc}"}
            return {"ok": False, "status": "error", "reason": f"failed to reload page after resume: {exc}"}

        kind, why = sessions.check_session_health(self.tab, self.login, target_url, expected_account=want_acct)
        if kind == "wrong_account":
            with contextlib.suppress(Exception):
                self.tab.on(lambda page: page.context.clear_cookies())
            return {"ok": False, "status": kind, "reason": why}
        if kind == "signed_out":
            return {"ok": False, "status": kind, "reason": f"still signed out after re-authentication: {why}"}

        if self.session_name:
            self.login = sessions.Session(self.base_site, self.session_name, filtered, account=want_acct)
            with contextlib.suppress(sessions.SessionError):
                sessions.save(self.base_site, self.session_name, filtered, account=want_acct)
        self.expected_account = want_acct
        self.tab.account = want_acct or self.session_name
        return {"ok": True, "status": "resumed", "url": self.url, "account": want_acct}

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            if self.login is not None:
                sessions.refresh(self.login, self.tab)
        except Exception:  # noqa: BLE001
            pass
        try:
            self.tab.close()
        except Exception:  # noqa: BLE001
            pass
        try:
            self.web.close()
        except Exception:  # noqa: BLE001
            pass
        if self._owns_engine:
            try:
                self.eng.close()
            except Exception:  # noqa: BLE001
                pass
