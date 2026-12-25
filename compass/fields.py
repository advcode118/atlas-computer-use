"""A value as a person writes it ("24 December 2026", "2:30 pm", "1,500"), in the form a typed input box takes."""
from __future__ import annotations

import re
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import date, timedelta
from itertools import permutations
from typing import Any, Callable
from urllib.parse import quote_plus

_MONTHS = {m: i for i, m in enumerate("january february march april may june july august september october november december".split(), 1)}
_WORD = r"([^\W\d_]{3,9})\.?"


def _month(word: str) -> int:
    word = word.lower()
    return next((i for m, i in _MONTHS.items() if m == word or len(word) >= 3 and m.startswith(word) or word == "sept" and i == 9), 0)


# The months as pages in other languages name them, January first; "/" between two names of one month.
_ELSEWHERE = [{n: i for i, names in enumerate(row.split(), 1) for n in names.split("/")} for row in (
    "januar/j\u00e4nner februar/feber m\u00e4rz april mai juni juli august september oktober november dezember",
    "janvier f\u00e9vrier mars avril mai juin juillet ao\u00fbt septembre octobre novembre d\u00e9cembre",
    "enero febrero marzo abril mayo junio julio agosto septiembre/setiembre octubre noviembre diciembre",
    "gennaio febbraio marzo aprile maggio giugno luglio agosto settembre ottobre novembre dicembre",
    "janeiro fevereiro mar\u00e7o abril maio junho julho agosto setembro outubro novembro dezembro",
    "januari februari maart april mei juni juli augustus september oktober november december",
    "januari februari mars april maj juni juli augusti september oktober november december",
    "januar februar marts/mars april mai/maj juni juli august september oktober november december/desember",
    "stycze\u0144 luty marzec kwiecie\u0144 maj czerwiec lipiec sierpie\u0144 wrzesie\u0144 pa\u017adziernik listopad grudzie\u0144",
    "tammikuu helmikuu maaliskuu huhtikuu toukokuu kes\u00e4kuu hein\u00e4kuu elokuu syyskuu lokakuu marraskuu joulukuu")]


def same_month(a: Any, b: Any) -> bool:
    """"March" and "M\u00e4rz"."""
    a, b = (str(x).strip().casefold() for x in (a, b))
    of = lambda x: {t[x] for t in (_MONTHS, *_ELSEWHERE) if x in t}  # noqa: E731
    return bool(of(a) & of(b))


def lists_months(names: list[str]) -> bool:
    """Are these the months, in whatever language? "Mars" among the planets is no March."""
    return sum(any(str(n).strip().casefold() in t for t in (_MONTHS, *_ELSEWHERE)) for n in names) > 3


def month_of(text: str) -> date | None:
    """The first day of a month that the task names with its year: "March 2021", "2021-03"."""
    m = re.fullmatch(rf"{_WORD},? (\d{{4}})|(\d{{4}})[-/](\d{{1,2}})|(\d{{1,2}})/(\d{{4}})", str(text).strip())
    if not m:
        return None
    if m[3] and int(m[4]) == (int(m[3]) + 1) % 100:
        return None  # "2011/12" is a season
    n, year = (_month(m[1]), m[2]) if m[1] else (int(m[4]), m[3]) if m[3] else (int(m[5]), m[6])
    return date(int(year), n, 1) if 1 <= n <= 12 and int(year) > 0 else None


def kind_of(value: str) -> str:
    """What a value is, to tell which box it belongs in: a "day", a "month", a "time", a "number", a "code" or "words"."""
    v = str(value).strip()
    if when(v):
        return "day"
    if month_of(v):
        return "month"
    if re.fullmatch(r"\d{1,2}(?::\d{2}){1,2}", v) or clock(v):
        return "time"
    if re.fullmatch(r"[$\u20ac\u00a3]? ?-?\d[\d.,]*(?: ?(?:%|[^\W\d_]{1,8}))?", v):
        return "number"
    return "code" if re.search(r"\d", v) else "words"


def _code_parts(value: str) -> list[str]:
    s = str(value)
    return re.findall(r"\d+", s) if re.search(r"\d\.\d+\.\d", s) else re.findall(r"\d+(?:\.\d+)?", s)


_UNITS = {w: one for one, words in {
    "$": "$ usd dollar dollars", "\u20ac": "\u20ac eur euro euros", "\u00a3": "\u00a3 gbp quid", "pound": "pound pounds", "\u00a5": "\u00a5 jpy yen", "inr": "\u20b9 inr rupee rupees", "cny": "cny yuan rmb",
    "aud": "aud", "cad": "cad", "chf": "chf franc francs", "sek": "sek", "nok": "nok", "dkk": "dkk", "%": "% percent",
    "lb": "lb lbs", "kg": "kg kgs kilo kilos kilogram kilograms", "g": "g gram grams", "oz": "oz ounce ounces", "stone": "stone stones", "tonne": "tonne tonnes ton tons",
    "mi": "mi mile miles", "km": "km kilometer kilometers kilometre kilometres", "m": "m meter meters metre metres", "cm": "cm centimeter centimeters centimetre centimetres",
    "mm": "mm millimeter millimeters millimetre millimetres", "ft": "ft foot feet", "yd": "yd yard yards", "in": "in inch inches", "acre": "acre acres", "ha": "ha hectare hectares",
    "l": "l litre litres liter liters", "ml": "ml millilitre millilitres milliliter milliliters", "gal": "gallon gallons", "cup": "cup cups", "tbsp": "tbsp tablespoon tablespoons", "tsp": "tsp teaspoon teaspoons",
    "c": "c \u00b0c celsius", "f": "f \u00b0f fahrenheit", "k": "\u00b0k kelvin", "mph": "mph", "kph": "kph kmh", "kb": "kb", "mb": "mb", "gb": "gb", "tb": "tb",
    "year": "year years yr yrs", "month": "month months", "week": "week weeks", "day": "day days", "hour": "hour hours hr hrs", "minute": "minute minutes min mins", "second": "seconds sec secs"}.items()
    for w in words.split()}
_MONEY = {"$", "\u20ac", "\u00a3", "\u00a5", "inr", "cny", "aud", "cad", "chf", "sek", "nok", "dkk"}
_TIMES = {"year", "month", "week", "day", "hour", "minute", "second"}
_COUNTED = re.compile(r"[ \u00a0-]?(?:(hundred|thousand|million|billion|trillion|bn|mn)\b[ \u00a0-]?)?(?:degrees )?(\u00b0?[^\W\d_]{1,12}(?![\w])|[%$\u20ac\u00a3\u00a5\u20b9])?", re.I)


def _counts(value: str, task: str) -> tuple[str, str, bool]:
    """What a number counts, as a scale and a unit ("million", "$"), and whether the value says so itself: "180 lb", or 180 in "for 180 lb"."""
    v = value.strip()
    if m := re.fullmatch(r"\D{0,3}[\d.,]*\d(?P<rest>\D+)", v):
        got = _COUNTED.fullmatch(m["rest"])
        if got and (got[1] or _UNITS.get((got[2] or "").casefold())):
            return (got[1] or "").casefold(), _UNITS.get((got[2] or "").casefold(), ""), True
        return "", "", False
    if not re.fullmatch(r"\D{0,3}\d[\d.,]*", v):
        return "", "", False
    m = re.search(r"(?<![\w.,])" + re.escape(v) + r"(?![\w]|[.,]\d)", task)
    got = _COUNTED.match(task, m.end()) if m else None
    if not got:
        return "", "", False
    unit = _UNITS.get((got[2] or "").casefold(), "")
    if unit == "in" and got[2].casefold() == "in" and not re.match(r"\s*(?:$|[?.,;)]|and\b|x\b|by\b|tall\b|high\b|wide\b|long\b)", task[got.end():]):
        unit = ""  # "300 in yen"
    return (got[1] or "").casefold(), unit, False


def only_counts(said: str, value: str) -> bool:
    """Is this the value and only what it counts: "45 dollars", where the client gave 45? The task still says which."""
    got = _COUNTED.fullmatch(said[len(value):]) if value and said != value and said.startswith(value) and value[-1].isdigit() else None
    return bool(got and _UNITS.get((got[2] or "").casefold()))


def _same_unit(a: str, b: str) -> bool:
    return a == b or {a, b} in ({"pound", "lb"}, {"pound", "\u00a3"})


def _make(value: str, task: str, whole: bool = True) -> dict[str, str]:
    """What a value is besides its number: the currency sign it has (or has in the task), the letters before it ("RFC"), and with
    ``whole`` all that stands between its numbers ("#.#.#.#/#", also of "subnet 10.0.0.0/8")."""
    v = str(value).strip()
    m = re.match(r"[$\u00a3\u20ac\u00a5]", v) or re.search(r"([$\u00a3\u20ac\u00a5])\s?" + re.escape(v) + r"(?![\w])(?![.,]\d)", task)
    lead = re.fullmatch(r"([^\W\d_]{1,5})[-\u2010\u2011 ]?\d+", v) or re.search(  # "BCP 2616" in the task, with 2616 as the value
        r"(?<![\w-])(?!(?:ID|NO|NR|NUM|CODE)\b)" + (r"(?![A-Z]{2}\b)" if re.fullmatch(r"\d{5}", v) else "")  # "CA 94103"
        + r"([A-Z]{2,5})[- ]?" + re.escape(v) + r"(?!\w)", task) if re.search(r"\d$", v) else None
    scale, unit, own = _counts(v, task)
    sign = re.sub(r"[^$\u00a3\u20ac\u00a5]", "", m[0])[:1] if m else unit if unit in _MONEY or unit == "%" else ""
    return {"scale": scale, "unit": "" if unit == sign else unit, "own": own, "sign": sign, "lead": lead[1].casefold() if lead else "", "kind": kind_of(v),
            **({"frame": re.sub(r"\s+", "", re.sub(r"\d+", "#", re.sub(r"^(?:[^\W\d_]+\s+)+(?=\d)", "", v.casefold())))} if whole else {})}


def makes(steps: Any, values: dict[str, str], task: str) -> dict[str, dict[str, str]]:
    """How the values that ``steps`` use were written when the route was learned, for ``other_make``. Numbers and codes only: a part of
    them may be all that is typed, and what is left out then says nothing on the page."""
    said, out = str(steps), {}
    for n, v in values.items():
        parts = set(re.findall(r"\{" + re.escape(n) + r"(?::(\w+))?\}", said))
        if parts and re.search(r"\d", str(v)) and kind_of(v) in ("number", "code"):
            out[n] = {**_make(v, task, any(re.fullmatch(r"n\d+of\d+", p) for p in parts)), "part": "plain" if "plain" in parts else "all" if parts == {""} else ""}
    return out


def other_make(learned: dict[str, dict[str, str]], values: dict[str, str], task: str) -> str:
    """The value that is no other one of the same sort: pounds for dollars, BCP 793 for RFC 2616, "v1.2.3-4" for an address. One
    without the sign or the letters may be the same sort, and so may a name without a number ("Celsius 233", "Emma") where all of it is typed."""
    for n, was in learned.items():
        if n not in values:
            continue
        now = _make(values[n], task, "frame" in was)
        if any(now["lead"] and now["lead"] in str(v).casefold().split() for k, v in values.items() if k != n):
            now["lead"] = ""  # it is a value of its own ("NYC 10001")
        full = was["part"] == "all"  # all of it is typed, with whatever it says of itself
        if not (full and now["own"]) and "unit" in was and (now["scale"] != was["scale"] or now["unit"] and not _same_unit(now["unit"], was["unit"] or was["sign"]) and (
                was["unit"] or was["sign"] or now["unit"] not in _TIMES)):
            return n
        if full and re.match(r"[^\W\d_]", str(values[n]).strip()):
            now["lead"] = ""  # "AA100" for "BA117"
        if now["sign"] and not _same_unit(now["sign"], was["sign"] or was.get("unit") or "") or was["lead"] and now["lead"] and now["lead"] != was["lead"] or now.get("frame") != was.get("frame") or (
                now["kind"] not in ("number", was["kind"]) and not (was["part"] == "all" and was["kind"] == "code")) or was["part"] == "plain" and was["kind"] == "number" and not re.fullmatch(
                r"[$\u00a3\u20ac\u00a5]? ?\d[\d.,]*(?: ?[%$\u00a3\u20ac\u00a5])?", str(values[n]).strip()):
            return n
    return ""


def _numbers(n: int, of: int) -> Callable[[str], str]:
    return lambda v: got[n] if kind_of(v) == "code" and len(got := _code_parts(v)) == of else ""  # not of "27,450" or a date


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


_DAY, _TO = r"\d{1,2}(?:st|nd|rd|th)?", r"(?: ?[-\u2013\u2014] ?| (?:to|until|till|through|and) )"
# Two days of which the first leaves out what the second says: "14 to 16 March 2027", "March 14-16", "28 December to 3 January 2028".
_SHORT_SPAN = re.compile(rf"(?<![\w/.:-])(?:({_DAY})(?: of)?( {_NAMED})?({_TO})({_DAY})(?: of)? ({_NAMED})(,? \d{{4}})?|({_NAMED}) ({_DAY})({_TO})({_NAMED} )?({_DAY})(,? \d{{4}})?)(?![\w:/])", re.I)


def span(text: str) -> tuple[date, date] | None:
    """The first and the last day of a stay or a period written as one: "14 to 16 March 2027", "from 5 January until 9 January"."""
    said = re.sub(r"^(?:from|between) ", "", re.sub(r"\s+", " ", str(text)).strip(), flags=re.I)
    if m := _SHORT_SPAN.fullmatch(said):
        named = lambda day, month, year: f"{re.sub('[a-z]', '', day.lower())} {month.strip(' .')}{' ' + year.strip(' ,') if year else ''}"  # noqa: E731
        one, month1, two, month2, year = (m[1], m[2] or m[5], m[4], m[5], m[6]) if m[1] else (m[8], m[7], m[11], m[10] or m[7], m[12])
        last = when(named(two, month2, year))
        first = when(named(one, month1, str(last.year))) if last else None
        if first and first > last and first.month != last.month:
            first = when(named(one, month1, str(last.year - 1)))
        return (first, last) if first and first < last else None
    for m in re.finditer(r" (?:to|until|till|through|and) | ?[-\u2013\u2014] ?", said, re.I):
        first, last = when(said[:m.start()]), when(said[m.end():])
        if first and last:
            return (first, last) if first < last else None
    return None


def _spans(task: str) -> list[re.Match]:
    return [m for m in _SHORT_SPAN.finditer(task) if (m[6] or not (m[2] or m[10])) and span(m[0]) and (
        " and " not in m[0].lower() or re.search(r"\bbetween (?:the )?$", task[:m.start()], re.I))]


def dates_in(task: str) -> list[str]:
    """The dates a task names, as it writes them; two of them as one when the first is not whole without the second."""
    task = re.sub(r"https?://\S+", lambda m: " " * len(m[0]), task)
    whole = _spans(task)
    for m in whole:
        task = task[:m.start()] + " " * len(m[0]) + task[m.end():]
    return [m[0] for m in whole] + [d for m in _IN_TASK.finditer(task) if when(d := m[1] or m[2])]


def whole_days(task: str, values: dict[str, str]) -> dict[str, str]:
    """``values``, where a route for two dates took "14" and "16 May 2027" from "14 to 16 May 2027": the first as the day it means."""
    for m in _spans(task):
        parts = re.split(_TO, m[0], maxsplit=1, flags=re.I)
        names = [next((n for n, v in values.items() if str(v).lower() == p.lower()), None) for p in parts]
        if len(parts) == 2 and None not in names and (days := span(m[0])):
            values = {**values, **{n: f"{d.day} {_names('month', d)} {d.year}" for n, d in zip(names, days)}}
    return values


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


def _end(form: Callable[[str], str], n: int) -> Callable[[str], str]:
    return lambda text: form(days[n].isoformat()) if (days := span(text)) else ""


def as_said(day: date) -> str:
    return f"{_names('day', day)} {day.day} {_names('month', day)} {day.year} ({day.isoformat()})"


def _names(kind: str, day: date) -> str:
    return (list(_MONTHS)[day.month - 1] if kind == "month" else _WEEKDAYS[day.weekday()]).capitalize()


# How a page may write a day. The longest are looked for first.
DATE_FORMS: dict[str, Callable[[str], str]] = {
    f"date{i}": _said(fmt) for i, fmt in enumerate((
        "%A, %B %-d, %Y", "%A, %-d %B %Y", "%A %-d %B %Y", "%a, %b %-d, %Y", "%a, %-d %b %Y", "%a %-d %b %Y", "%B %-d, %Y", "%-d %B %Y", "%b %-d, %Y", "%-d %b %Y",
        "%Y-%m-%d", "%Y/%m/%d", "%Y%m%d", "%d/%m/%Y", "%m/%d/%Y", "%d.%m.%Y", "%d-%m-%Y", "%m-%d-%Y", "%-d/%-m/%Y", "%-m/%-d/%Y", "%-d.%-m.%Y"))}


# The first and the last day of a period that the task writes as one.
SPAN_FORMS: dict[str, Callable[[str], str]] = {f"{end}{form[4:]}": _end(say, n) for n, end in enumerate(("from", "to")) for form, say in DATE_FORMS.items()}


# How a page may write only the month of a day, or of a month: in a month box, over a calendar, in an address.
MONTH_FORMS: dict[str, Callable[[str], str]] = {
    f"ofmonth{i}": lambda text, say=_said(fmt): say(d.isoformat()) if (d := when(text) or month_of(text)) else "" for i, fmt in enumerate((
        "%Y-%m", "%m/%Y", "%Y/%m", "%B %Y", "%B, %Y", "%b %Y"))}
ONLY_MONTH = {*MONTH_FORMS, "month", "month2", "monthname", "mon", "year", "year2"}  # forms that leave out which day it is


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
    **{form: lambda v, say=say, form=form: say(d) if (d := when(v) or form[0] in "my" and month_of(v)) else "" for kinds in _BOXES.values() for form, say in kinds.items()},
    **{f"n{n + 1}of{of}": _numbers(n, of) for of in (2, 3, 4, 5, 6) for n in range(of)},  # 65 of 215/65R16, 40 of 192.168.40.0/26
    **{form: lambda v, say=say: say(int(at[:2]), int(at[3:])) if (at := clock(v)) else "" for kinds in _TIME_BOXES.values() for form, say in kinds.items()}}
_CALLED = {"day": r"day|dd?|jour|tag|d[i\u00ed]a|giorno|dag", "month": r"month|mm?|mois|monat|mes|mese|maand", "year": r"year|yy(?:yy)?|ann[e\u00e9]e|jahr|a[n\u00f1]o|anno|jaar",
           "hour": r"hours?|hh?|heure|stunde|hora|ora|uur", "minute": r"min(?:ute)?s?|mm", "half": r"am ?/? ?pm|meridiem|period"}


def in_boxes(rows: list[dict], params: dict[str, str]) -> list[dict]:
    """The steps of a first visit; where a date or a time of the task was put into one box for each part ("5", "3", "2027"),
    each of them with the ``gap`` it stands for. Which box is which goes by what was typed there and what the box is called."""
    rows, done = list(rows), set()
    typed = [n for n, r in enumerate(rows) if r.get("verb") in ("fill", "choose") and str(r.get("value") or "").strip() and not r.get("gap")]
    for name, said in params.items():
        got = [] if kind_of(said) != "code" else _code_parts(said)
        for at in range(len(typed) - len(got) + 1) if 1 < len(got) < 7 and not (clock(said) and len(got) == 2) else ():
            these = typed[at:at + len(got)]  # each number of "215/65R16" into a box of its own, one after the other
            if not done & set(these) and [str(rows[n]["value"]).strip() for n in these] == got and (name, "done") not in done:
                for k, n in enumerate(these, 1):
                    rows[n] = {**rows[n], "gap": f"{{{name}:n{k}of{len(got)}}}"}
                done |= {*these, (name, "done")}
        kinds, needs = (_BOXES, "month") if when(said) else ({k: _BOXES[k] for k in ("month", "year")}, "month") if month_of(said) else (_TIME_BOXES, "hour") if clock(said) else ({}, "")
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
    return bool(want) and (want.lower() == str(typed).strip().lower() or same_month(want, typed))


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
        days = span(value)
        if not (day := when(value)) and not days and not clock(value) and not numeral:
            continue
        for form, say in (NUMBER_FORMS if numeral else DATE_FORMS if day else SPAN_FORMS if days else TIME_FORMS).items():
            meant = day or days and days[form.startswith("to")]
            if meant and meant.day == meant.month and "date" + re.sub(r"\D", "", form) in _TWO_WAYS:
                continue
            for shown in dict.fromkeys((say(value), quote_plus(say(value)))) if url else (say(value),):
                if shown and shown in text:
                    rx = re.compile(r"(\{[^{}]*\})|(?<!\w)" + re.escape(shown) + r"(?!\w)")
                    text = rx.sub(lambda m, gap="{" + name + ":" + form + "}": m[1] or gap, text)  # noqa: B023
    firsts = [(n, d.replace(day=1)) for n, v in (params.items() if _OF_MONTHS.get() else ()) for d in (span(v) or [when(v) or month_of(v)]) if d]
    for name, first in firsts:
        if [d for _, d in firsts].count(first) > 1 or span(params[name]):
            continue  # two days in one month: nobody can say whose month it is
        for form, say in MONTH_FORMS.items():
            shown = say(first.isoformat())
            for w in dict.fromkeys((shown, quote_plus(shown))) if url else (shown,):  # never a part of a whole date
                rx = re.compile(r"(\{[^{}]*\})|(?<![^\W_])(?<!\d[-/. ])(?<!\d\. )(?<!\d(?:st|nd|rd|th) )(?<!\d of )(?<!\d(?:st|nd|rd|th) of )" + re.escape(w) + r"(?!\w)(?![-/.]\d)")
                text = rx.sub(lambda m, gap="{" + name + ":" + form + "}": m[1] or gap, text)  # noqa: B023
    return text


def period_gap(text: str, params: dict[str, str]) -> str:
    """The gap for a period typed in other words than the task's: "5 to 9 May" for "between 5 and 9 May". "" when it is none."""
    if len(text) > 60 or not (days := span(text)):
        return ""
    if whole := next((n for n, v in params.items() if span(v) == days), None):
        return "{" + whole + "}"
    ends = [next((n for n, v in params.items() if when(v) == d), None) for d in days]
    return "" if None in ends else "{" + ends[0] + "} to {" + ends[1] + "}"


_TWO_WAYS = {f"date{i}" for i in (13, 14, 16, 17, 18, 19)}  # 05/05/2027 does not say which comes first
def dated(text: str, value: str) -> bool:
    """Does ``text`` name the day, the time or both days of a period that ``value`` means, in any form?"""
    kinds = [DATE_FORMS] if when(value) else [{f: s for f, s in SPAN_FORMS.items() if f.startswith(end)} for end in ("from", "to")] if span(value) else [TIME_FORMS] if clock(value) else []
    return bool(kinds) and all(any((x := say(value)) and re.search(rf"(?<!\w){re.escape(x)}(?!\w)", text, re.I) for say in forms.values()) for forms in kinds)


_OF_MONTHS: ContextVar[bool] = ContextVar("of_months", default=False)


@contextmanager
def of_months(on: bool) -> Any:
    """Whether MONTH_FORMS make gaps meanwhile: only in what is saved of a task that looks something up."""
    was = _OF_MONTHS.set(on)
    try:
        yield
    finally:
        _OF_MONTHS.reset(was)


def as_month(text: str) -> bool:
    """Is this a month of a year that MONTH_FORMS write now?"""
    return _OF_MONTHS.get() and month_of(text) is not None


def forms_of(params: dict[str, str]) -> dict[str, str]:
    """For each day or time of a task that is written there as a page writes it, the gap that keeps to that form: on a page that
    says "14 March 2027", another task's "tomorrow" has to be written out too."""
    out = {}
    for name, value in params.items():
        day = when(value)
        for form, say in (DATE_FORMS if day else TIME_FORMS if clock(value) else MONTH_FORMS if as_month(value) else {}).items():
            if say(value) == value and not (day and day.day == day.month and form in _TWO_WAYS):
                out["{" + name + "}"] = "{" + name + ":" + form + "}"
                break
    return out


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
