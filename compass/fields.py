"""A value as a person writes it ("24 December 2026", "2:30 pm", "1,500"), in the form a typed input box takes."""
from __future__ import annotations

import re
from datetime import date, timedelta
from itertools import permutations
from typing import Any, Callable
from urllib.parse import quote_plus

_MONTHS = {m: i for i, m in enumerate("january february march april may june july august september october november december".split(), 1)}
_WORD = r"([^\W\d_]{3,9})\.?"


def _month(word: str) -> int:
    word = word.lower()
    return next((i for m, i in _MONTHS.items() if m == word or len(word) >= 3 and m.startswith(word) or word == "sept" and i == 9), 0)


_WEEKDAYS = "monday tuesday wednesday thursday friday saturday sunday".split()
_COUNT = {w: i for i, w in enumerate("zero one two three four five six seven eight nine ten".split())} | {"a": 1, "an": 1}
_NAMED = r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.?"
_WEEKDAY = "(?:" + "|".join(_WEEKDAYS) + ")"
_NEAR = (r"(?:the )?day after tomorrow|(?:the )?day before yesterday|today|tonight|tomorrow|yesterday|in (?:\d{1,3}|" + "|".join(_COUNT) + r") (?:days?|weeks?)|"
         r"(?:\d{1,3}|" + "|".join(_COUNT) + r") (?:days?|weeks?) (?:from (?:now|today)|ago)")
_WRITTEN = (r"\d{4}-\d{1,2}-\d{1,2}|\d{1,2}[/.]\d{1,2}[/.]\d{4}|\d{1,2}(?:st|nd|rd|th)?(?: of)? " + _NAMED + r"(?:,? \d{4})?(?!\w)|" + _NAMED + r" \d{1,2}(?:st|nd|rd|th)?(?:,? \d{4})?(?![\w:])")
_IN_TASK = re.compile(rf"(?<![\w/.-])(?:({_NEAR}|{_WRITTEN})|(?:on|this|coming) ({_WEEKDAY}))(?!\w|['\u2019]s\b)", re.I)
# Said of the day the task is done on. "next Friday" can be two days: what a route typed for it is good for that once.
_MOVES = re.compile(rf"\b(?:{_NEAR}|(?:on|this|next|last|coming|past) (?:{_WEEKDAY}|week(?:end)?|month|year))\b", re.I)


def today() -> date:
    return date.today()


def when(text: str) -> date | None:
    """The day that a date in a task means, or None when that is not certain. Counted from today: "tomorrow", "in 3 days",
    "Friday" (the next one), "14 March" (the next one)."""
    said = re.sub(r"\s+", " ", str(text)).strip().lower()
    now = today()
    if m := re.fullmatch(r"(?:the )?(day after tomorrow|day before yesterday|today|tonight|tomorrow|yesterday)", said):
        return now + timedelta({"day after tomorrow": 2, "tomorrow": 1, "yesterday": -1, "day before yesterday": -2}.get(m[1], 0))
    if m := re.fullmatch(r"(?:in )?(\w+) (day|week)s?( from now| from today| ago)?", said):
        count = int(m[1]) if m[1].isdigit() else _COUNT.get(m[1], -1)
        if count >= 0 and (said.startswith("in ") or m[3]):
            return now + timedelta(count * (7 if m[2] == "week" else 1) * (-1 if m[3] == " ago" else 1))
        return None
    if said in _WEEKDAYS:
        return now + timedelta((_WEEKDAYS.index(said) - now.weekday() - 1) % 7 + 1)
    if re.fullmatch(rf"\d{{1,2}}(?:st|nd|rd|th)?(?: of)? {_NAMED}|{_NAMED} \d{{1,2}}(?:st|nd|rd|th)?", said):
        for year in range(now.year, now.year + 9):  # the next one; 29 February may be years away
            try:
                if (day := date.fromisoformat(_date(f"{said} {year}"))) >= now:
                    return day
            except ValueError:
                continue
        return None
    try:
        return date.fromisoformat(_date(said))
    except ValueError:
        return None


def dates_in(task: str) -> list[str]:
    """The dates a task names, as it writes them."""
    task = re.sub(r"https?://\S+", lambda m: " " * len(m[0]), task)
    return [d for m in _IN_TASK.finditer(task) if when(d := m[1] or m[2])]


def moves(task: str) -> bool:
    """Does the task name a day by how far it is from today?"""
    return bool(_MOVES.search(re.sub(r"https?://\S+", " ", task)))


def _said(fmt: str) -> Callable[[str], str]:
    def give(text: str) -> str:
        day = when(text)
        if day is None:
            return ""
        out = fmt.replace("%-d", str(day.day)).replace("%-m", str(day.month))
        for code, name in (("%B", _names("month", day)), ("%b", _names("month", day)[:3]), ("%A", _names("day", day)), ("%a", _names("day", day)[:3])):
            out = out.replace(code, name)  # in English, whatever the language of this computer
        return day.strftime(out)
    return give


def as_said(day: date) -> str:
    return f"{_names('day', day)} {day.day} {_names('month', day)} {day.year} ({day.isoformat()})"


def _names(kind: str, day: date) -> str:
    return (list(_MONTHS)[day.month - 1] if kind == "month" else _WEEKDAYS[day.weekday()]).capitalize()


# How a page may write a day. The longest are looked for first.
DATE_FORMS: dict[str, Callable[[str], str]] = {
    f"date{i}": _said(fmt) for i, fmt in enumerate((
        "%A, %B %-d, %Y", "%A, %-d %B %Y", "%A %-d %B %Y", "%a, %b %-d, %Y", "%a, %-d %b %Y", "%a %-d %b %Y", "%B %-d, %Y", "%-d %B %Y", "%b %-d, %Y", "%-d %b %Y",
        "%Y-%m-%d", "%Y/%m/%d", "%Y%m%d", "%d/%m/%Y", "%m/%d/%Y", "%d.%m.%Y", "%d-%m-%Y", "%m-%d-%Y", "%-d/%-m/%Y", "%-m/%-d/%Y", "%-d.%-m.%Y"))}


_A_TIME = re.compile(r"(?<![\w:./-])(\d{1,2}(?:[:.]\d{2})?\s?[ap](?:m\b|\.m\.)|\d{1,2}:\d{2}|noon|midnight)(?![\w:])", re.I)


def times_in(task: str) -> list[str]:
    """The times of day a task names, as it writes them."""
    return [t for t in _A_TIME.findall(re.sub(r"https?://\S+", " ", task)) if clock(t)]


def clock(text: str) -> str:
    """"7 pm" as "19:00", or "" when it is no time of day."""
    try:
        return _time(str(text))[:5]
    except ValueError:
        return ""


def _told(form: Callable[[int, int], str]) -> Callable[[str], str]:
    return lambda text: form(int(at[:2]), int(at[3:])) if (at := clock(text)) else ""


_HALF = lambda h: "AM" if h < 12 else "PM"  # noqa: E731
# How a page may write a time of day. The longest are looked for first.
TIME_FORMS: dict[str, Callable[[str], str]] = {f"time{i}": _told(form) for i, form in enumerate((
    lambda h, m: f"{h % 12 or 12:02d}:{m:02d} {_HALF(h)}", lambda h, m: f"{h % 12 or 12}:{m:02d} {_HALF(h)}", lambda h, m: f"{h % 12 or 12:02d}:{m:02d} {_HALF(h).lower()}",
    lambda h, m: f"{h % 12 or 12}:{m:02d} {_HALF(h).lower()}", lambda h, m: f"{h % 12 or 12}:{m:02d}{_HALF(h)}", lambda h, m: f"{h % 12 or 12}:{m:02d}{_HALF(h).lower()}",
    lambda h, m: "" if m else f"{h % 12 or 12} {_HALF(h)}", lambda h, m: "" if m else f"{h % 12 or 12} {_HALF(h).lower()}", lambda h, m: "" if m else f"{h % 12 or 12}{_HALF(h).lower()}",
    lambda h, m: f"{h:02d}:{m:02d}", lambda h, m: f"{h}:{m:02d}", lambda h, m: f"{h:02d}.{m:02d}"))}


# One part of a day or a time, for a page that asks for each in its own box.
_BOXES: dict[str, dict[str, Callable[[date], str]]] = {
    "day": {"day": lambda d: str(d.day), "day2": lambda d: f"{d.day:02d}"},
    "month": {"month": lambda d: str(d.month), "month2": lambda d: f"{d.month:02d}", "monthname": lambda d: _names("month", d), "mon": lambda d: _names("month", d)[:3]},
    "year": {"year": lambda d: str(d.year), "year2": lambda d: f"{d.year % 100:02d}"}}
_TIME_BOXES: dict[str, dict[str, Callable[[int, int], str]]] = {
    "hour": {"hour": lambda h, m: str(h), "hour2": lambda h, m: f"{h:02d}", "hour12": lambda h, m: str(h % 12 or 12), "hour122": lambda h, m: f"{h % 12 or 12:02d}"},
    "minute": {"minute2": lambda h, m: f"{m:02d}", "minute": lambda h, m: str(m)}, "half": {"half": lambda h, m: _HALF(h)}}
PART_FORMS: dict[str, Callable[[str], str]] = {
    **{form: lambda v, say=say: say(d) if (d := when(v)) else "" for kinds in _BOXES.values() for form, say in kinds.items()},
    **{form: lambda v, say=say: say(int(at[:2]), int(at[3:])) if (at := clock(v)) else "" for kinds in _TIME_BOXES.values() for form, say in kinds.items()}}
_CALLED = {"day": r"day|dd?|jour|tag|d[i\u00ed]a|giorno|dag", "month": r"month|mm?|mois|monat|mes|mese|maand", "year": r"year|yy(?:yy)?|ann[e\u00e9]e|jahr|a[n\u00f1]o|anno|jaar",
           "hour": r"hours?|hh?|heure|stunde|hora|ora|uur", "minute": r"min(?:ute)?s?|mm", "half": r"am ?/? ?pm|meridiem|period"}


def in_boxes(rows: list[dict], params: dict[str, str]) -> list[dict]:
    """The steps of a first visit; where a date or a time of the task was put into one box for each part ("5", "3", "2027"),
    each of them with the ``gap`` it stands for. Which box is which goes by what was typed there and what the box is called."""
    rows, done = list(rows), set()
    typed = [n for n, r in enumerate(rows) if r.get("verb") in ("fill", "choose") and str(r.get("value") or "").strip()]
    for name, said in params.items():
        kinds, needs = (_BOXES, "month") if when(said) else (_TIME_BOXES, "hour") if clock(said) else ({}, "")
        for size in (3, 2) if kinds else ():
            for at in range(len(typed) - size + 1):
                these = typed[at:at + size]
                if done & set(these) or (name, "done") in done:
                    continue
                fits = [ways for ways in permutations(kinds, size) if needs in ways and all(_fits(kinds[k], rows[n], said, k) for k, n in zip(ways, these))]
                if len(fits) == 1:
                    for kind, n in zip(fits[0], these):
                        rows[n] = {**rows[n], "gap": "{" + name + ":" + next(f for f in kinds[kind] if _is(PART_FORMS[f](said), rows[n]["value"])) + "}"}
                if fits:  # when it could be either way round ("5", "5"), nothing is made of it
                    done |= {*these, (name, "done")}
    return rows


def _is(want: str, typed: Any) -> bool:
    return bool(want) and want.lower() == str(typed).strip().lower()


def _fits(forms: dict, row: dict, said: str, kind: str) -> bool:
    called = str((row.get("target") or {}).get("name") or "").lower()
    other = any(re.search(rf"(?<!\w)(?:{rx})(?!\w)", called) for k, rx in _CALLED.items() if k != kind)
    own = re.search(rf"(?<!\w)(?:{_CALLED[kind]})(?!\w)", called)
    return any(_is(PART_FORMS[f](said), row["value"]) for f in forms) and bool(own or not other)


# "12500" where the page writes "12,500", and the other way round.
def _count(text: str) -> int:
    said = str(text).strip()
    return int(said.replace(",", "")) if re.fullmatch(r"[1-9]\d{0,11}|[1-9]\d{0,2}(?:,\d{3})+", said) else 0


NUMBER_FORMS: dict[str, Callable[[str], str]] = {
    "grouped": lambda v: f"{n:,}" if (n := _count(v)) else "", "bare": lambda v: str(n) if (n := _count(v)) else ""}


def date_gaps(text: str, params: dict[str, str], url: bool = False) -> str:
    """``text`` with each day or time that one of the task means as a gap, in the form it has here: "23/12/2026" for "tomorrow",
    "19:00" for "7 pm"."""
    for name, value in params.items():
        numeral = _count(value) > 999
        if not (day := when(value)) and not clock(value) and not numeral:
            continue
        for form, say in (NUMBER_FORMS if numeral else DATE_FORMS if day else TIME_FORMS).items():
            if day and day.day == day.month and form in _TWO_WAYS:
                continue
            for shown in dict.fromkeys((say(value), quote_plus(say(value)))) if url else (say(value),):
                if shown and shown in text:
                    rx = re.compile(r"(\{[^{}]*\})|(?<!\w)" + re.escape(shown) + r"(?!\w)")
                    text = rx.sub(lambda m, gap="{" + name + ":" + form + "}": m[1] or gap, text)  # noqa: B023
    return text


_TWO_WAYS = {f"date{i}" for i in (13, 14, 16, 17, 18, 19)}  # 05/05/2027 does not say which comes first
A_DATE = re.compile(rf"\d{{4}}[-/]\d{{1,2}}[-/]\d{{1,2}}|\d{{1,2}}[-/.]\d{{1,2}}[-/.]\d{{2,4}}|(?<!\d)20\d{{6}}(?!\d)|\b\d{{1,2}} {_NAMED}\b|\b{_NAMED} \d{{1,2}}\b", re.I)


def _date(text: str) -> str:
    text = re.sub(r"^(?:mon|tues?|wed(?:nes)?|thu(?:rs)?|fri|sat(?:ur)?|sun)(?:day)?\.?,?\s+", "", text.strip(), flags=re.I)
    day = month = year = 0
    if m := re.fullmatch(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})", text):
        year, month, day = map(int, m.groups())
    elif m := re.fullmatch(r"(\d{1,2})(?:st|nd|rd|th)?(?: of)?[ -]" + _WORD + r",?[ -](\d{4})", text, re.I):
        day, month, year = int(m[1]), _month(m[2]), int(m[3])
    elif m := re.fullmatch(_WORD + r" (\d{1,2})(?:st|nd|rd|th)?,? (\d{4})", text, re.I):
        month, day, year = _month(m[1]), int(m[2]), int(m[3])
    elif m := re.fullmatch(r"(\d{1,2})[-/.](\d{1,2})[-/.](\d{4})", text):
        a, b, year = map(int, m.groups())
        if a <= 12 and b <= 12 and a != b:
            raise ValueError(f"{text!r} can be two dates; write it as YYYY-MM-DD")
        day, month = (b, a) if b > 12 else (a, b)
    try:
        return date(year, month, day).isoformat()
    except ValueError:
        raise ValueError(f"{text!r} is no whole date; write it as YYYY-MM-DD") from None


def _time(text: str) -> str:
    text = {"noon": "12:00", "midnight": "00:00"}.get(text.strip().lower(), text)
    m = re.fullmatch(r"(\d{1,2})(?:[:.h](\d{2}))?(?::(\d{2}))?\s*([ap])\.?m\.?|(\d{1,2})[:.h](\d{2})(?::(\d{2}))?", text.strip(), re.I)
    if m:
        hour, minute, half = int(m[1] or m[5]), int(m[2] or m[6] or 0), (m[4] or "").lower()
        if half and 1 <= hour <= 12:
            hour = hour % 12 + (12 if half == "p" else 0)
        elif half:
            hour = 99
        if hour < 24 and minute < 60:
            return f"{hour:02d}:{minute:02d}" + (f":{m[3] or m[7]}" if m[3] or m[7] else "")
    raise ValueError(f"{text!r} is no time; write it as HH:MM")


def as_field(kind: str, value: str) -> str:
    """``value`` as an ``<input type=kind>`` holds it. Raises ValueError, with what to write instead, when it is not clear."""
    text = re.sub(r"\s+", " ", str(value)).strip()
    if not text:
        return text
    if kind == "date":
        return day.isoformat() if (day := when(text)) else _date(text)
    if kind == "time":
        return _time(text)
    if kind == "datetime-local":
        m = re.fullmatch(r"(.+?)(?:T|,? at |, | )(\d{1,2}(?:[:.h]\d{2}){0,2}\s*(?:[ap]\.?m\.?)?)", text, re.I)
        if not m:
            raise ValueError(f"{text!r} needs a date and a time; write it as YYYY-MM-DDTHH:MM")
        return f"{day.isoformat() if (day := when(m[1])) else _date(m[1])}T{_time(m[2])}"
    if kind == "month":
        if m := re.fullmatch(_WORD + r",? (\d{4})", text):
            if _month(m[1]):
                return f"{m[2]}-{_month(m[1]):02d}"
        if m := re.fullmatch(r"(\d{1,2})[/.-](\d{4})", text):
            return f"{m[2]}-{int(m[1]):02d}"
        return text
    if kind == "number" and re.fullmatch(r"[-+]?\d{1,3}(?:,\d{3})+(?:\.\d+)?", text):
        return text.replace(",", "")
    return str(value)
