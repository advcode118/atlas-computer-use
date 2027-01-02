"""Choosing from a whole list by a number in it: the cheapest, those under $20, the five longest, how many there are.

The model says once what to go by; the choosing is done here, each time over every thing that the list has. A column
is only compared when it is certain what its numbers mean: one unit, one number that differs, one decimal mark. Dates are
compared when each is a whole one that can only be read one way."""
from __future__ import annotations

import re
from datetime import date
from typing import Any

from compass.fields import as_field

HOWS = ("lowest", "highest", "less than", "at most", "more than", "at least", "count")
SCHEMA: dict[str, Any] = {"type": "array", "items": {
    "type": "object", "additionalProperties": False, "required": ["by", "how", "value"],
    "properties": {"by": {"type": "string"}, "how": {"type": "string", "enum": list(HOWS)}, "value": {"type": "string"}}}}
HELP = (
    "`pick`: when the task chooses from a whole list by a number or date that each thing shows (the cheapest, the 3 longest, all under $20, the newest), or asks how many there are, do not "
    "choose or count yourself, and do not page on: write the first 5 rows as they stand on the page, whether they fit or not, with the name, that number and what else is asked for, "
    "set `more`, and say what to go by, e.g. [{\"by\": \"price\", \"how\": \"less than\", \"value\": \"20\"}, {\"by\": \"price\", \"how\": \"lowest\", \"value\": \"\"}]. `by` is one of `names`; `value` is the "
    "task's limit; lowest is the oldest of dates, highest the newest; for lowest and highest `want` is how many (1 for \"the cheapest\") and `value` is \"\", or \"2\" with `want` 1 for only the second in that order (\"the second highest\"), \"3\" for only the third; {\"by\": \"\", \"how\": \"count\", \"value\": \"\"} last gives how many there are. "
    "Every thing that is asked for must be in it: a task that also chooses by something else is not for `pick`. Else [].")

_NUM = re.compile(r"(?<![\d.,])[-+\u2212]?(?:\d{1,3}(?:[ .,'\u2019]\d{3})+(?!\d)(?:[.,]\d+)?|\d+(?:[.,]\d+)?)")
_BIG = {"k": 1e3, "m": 1e6, "mn": 1e6, "b": 1e9, "bn": 1e9}
_MONEY = "$\u20ac\u00a3\u00a5\u20b9"


def _mark(numbers: list[str]) -> str:
    """The decimal mark these numbers are written with; an error when they do not tell."""
    ends = {m[1] for n in numbers if (m := re.search(r"([.,])(\d+)$", n)) and (
        len(m[2]) != 3 or {".": ",", ",": "."}[m[1]] in n[:m.start()] or re.match(r"\D?0[.,]", n))}
    if len(ends) > 1:
        raise ValueError("they are written with two kinds of decimal mark")
    if ends:
        return ends.pop()
    if any(re.search(r"\.\d{3}$", n) for n in numbers) and not any(n.count(".") > 1 for n in numbers):
        raise ValueError("a point in them may stand for thousands or for decimals")
    return "," if any("." in n for n in numbers) else "."


def _value(n: str, mark: str) -> float:
    n = re.sub(r"[ '\u2019]", "", n).replace("\u2212", "-").replace("." if mark == "," else ",", "")
    return float(n.replace(",", "."))


def _day(text: str) -> float:
    return float(date.fromisoformat(as_field("date", text)).toordinal())


def amounts(texts: list[str]) -> tuple[list[float | None], str, str]:
    """The number each text gives (None for an empty one), what else they all say, and their decimal mark. Dates: their days."""
    if any(re.search(r"\d{4}", t) and re.search(r"\d\D+\d", t) for t in texts):
        try:
            return [_day(t) if t.strip() else None for t in texts], "date", "."
        except ValueError as exc:
            if "two dates" in str(exc):
                raise
    free = {i for i, t in enumerate(texts) if t.strip().lower() == "free"}
    found = {i: _NUM.findall(t) for i, t in enumerate(texts) if t.strip() and i not in free}
    if not found:
        raise ValueError("there is no number in them")
    if len({len(f) for f in found.values()}) > 1 or not all(found.values()):
        odd = next(texts[i] for i, f in found.items() if len(f) != 1)
        raise ValueError(f"{odd[:40]!r} is not one number like the others")
    places = range(len(next(iter(found.values()))))
    at = [p for p in places if len({f[p] for f in found.values()}) > 1] or [0]
    if len(at) > 1:
        raise ValueError(f"{texts[next(iter(found))][:40]!r} holds more than one number")
    mark = _mark([f[at[0]] for f in found.values()])
    rest: dict[int, str] = {}
    big: dict[int, str] = {}
    for i, f in found.items():
        said = _NUM.sub("#", texts[i]).lower()
        if m := re.search(r"# ?(k|mn?|bn?)\b", said):
            big[i] = m[1]
        rest[i] = said
    scaled = any(v == "k" for v in big.values()) or any(c in t for t in rest.values() for c in _MONEY)
    plain = lambda t, i: re.sub(r"(?<=[a-z]{2})s\b|[^\w#%" + _MONEY + "]", "", re.sub(r"# ?(?:k|mn?|bn?)\b", "#", t) if scaled and i in big else t)  # noqa: E731
    units = {plain(t, i) for i, t in rest.items()}
    if len(units) > 1:
        a, b = sorted(units)[:2]
        raise ValueError(f"they do not all say the same beside the number ({a!r}, {b!r})")
    out: list[float | None] = [0.0 if i in free else None for i in range(len(texts))]
    for i, f in found.items():
        out[i] = _value(f[at[0]], mark) * (_BIG[big[i]] if scaled and i in big else 1)
    return out, units.pop(), mark


def _limit(value: str, unit: str, mark: str) -> float:
    if unit == "date":
        return _day(value)
    got = _NUM.findall(value)
    if len(got) != 1:
        raise ValueError(f"the limit {value!r} is not one number")
    said = re.sub(r"[\W#_]", "", _NUM.sub("#", value).lower())
    n = got[0]
    if re.search(r"[.,]\d+$", n):  # written the task's way, which need not be the page's
        try:
            mark = _mark([n])
        except ValueError:
            pass
    scale = 1.0
    if said in _BIG and said not in re.findall(r"[a-z]+", unit):
        scale, said = _BIG[said], ""
    if said and said.rstrip("s") not in unit:
        raise ValueError(f"the limit {value!r} is in another unit than the list ({unit!r})")
    if any(c in value and c not in unit for c in _MONEY):
        raise ValueError(f"the limit {value!r} is in another currency than the list")
    return _value(n, mark) * scale


def choose(rows: list[list[str]], names: list[str], pick: list[dict[str, str]], top: int) -> tuple[list[str], list[list[str]]]:
    """The names and rows that ``pick`` leaves of a whole list, in page order for limits and best first for lowest and highest.
    Things that do not show the number are not among them. Raises ValueError, in words, when it cannot be told."""
    left = [r for r in rows if any(r)]
    for p in sorted(pick, key=lambda p: (p["how"] == "count", p["how"] in ("lowest", "highest"))):
        if p["how"] == "count":
            return ["count"], [[str(len(left))]]
        if p["by"] not in names:
            raise ValueError(f"`by` {p['by']!r} is not one of the names {names}")
        c = names.index(p["by"])
        try:
            nums, unit, mark = amounts([r[c] for r in rows])  # what a column means is told by all of it
        except ValueError as exc:
            raise ValueError(f"the values under {p['by']!r} cannot be compared: {exc}") from None
        of = dict(zip(map(id, rows), nums))
        left = [r for r in left if of[id(r)] is not None]
        if p["how"] in ("lowest", "highest"):
            left.sort(key=lambda r: of[id(r)], reverse=p["how"] == "highest")
            n, place = max(1, top), place_of(p)
            if place > 1:
                left = _only(left, [of[id(r)] for r in left], place, n)
                continue
            left = [r for r in left if of[id(r)] == of[id(left[0])]] if n == 1 and left else left[:n]  # two at the same price are both the cheapest
        else:
            limit = _limit(p["value"], unit, mark)
            fits = {"less than": float.__lt__, "at most": float.__le__, "more than": float.__gt__, "at least": float.__ge__}[p["how"]]
            left = [r for r in left if fits(of[id(r)], limit)]
    if not left:
        raise ValueError(f"none of the {len(rows)} things in the list fits")
    return names, left


def place_of(p: dict[str, str]) -> int:
    """2 for only the second highest or lowest, 0 when no place is given."""
    return int(p["value"]) if p["how"] in ("lowest", "highest") and re.fullmatch(r"[1-9]\d?", p["value"]) else 0


def _only(rows: list[list[str]], nums: list[float], place: int, want: int) -> list[list[str]]:
    """The one row at ``place`` of ``rows`` in order. Two with the same number there, or before it, leave open which is meant."""
    if want > 1:
        raise ValueError(f"only the one in place {place}, or the first {want}? `want` 1 with `value` \"{place}\" for the one, `value` \"\" for the first {want}")
    if len(rows) < place:
        raise ValueError(f"only {len(rows)} things in the list show that number")
    if len(set(nums[:place + 1])) < len(nums[:place + 1]):
        raise ValueError(f"some of the first {place + 1} have the same number: which is in place {place} cannot be told")
    return [rows[place - 1]]


_ORDINALS = ("second", "third", "fourth", "fifth", "sixth", "seventh", "eighth", "ninth", "tenth")


def places(task: str) -> set[int]:
    """The places that a task names: 2 for "the second highest", "the 2nd oldest" or "the runner-up"."""
    return {2 if m[2] else int(m[1]) if m[1] else _ORDINALS.index(m[3].lower()) + 2
            for m in re.finditer(rf"\b(?:(\d+)(?:st|nd|rd|th)|(runners?-up)|({'|'.join(_ORDINALS)}))\b", task, re.I)} - {1}


def rule(pick: list[dict[str, str]], want: int) -> str:
    """``pick`` in words: "highest Latitude, only the one in place 2"."""
    return "; ".join("how many there are" if p["how"] == "count" else f"{p['by']} {p['how']} {p['value']}" if p["how"] not in ("lowest", "highest") else
                     f"{p['how']} {p['by']}, " + (f"only the one in place {n}" if (n := place_of(p)) > 1 else "only the first" if want < 2 else f"the first {want}") for p in pick)


def checked(pick: Any, names: list[str]) -> list[dict[str, str]]:
    """The model's ``pick`` in its proper form, with each ``by`` as the table names it."""
    out = []
    for p in pick if isinstance(pick, list) else []:
        if isinstance(p, dict) and p.get("how") in HOWS:
            by = str(p.get("by") or "").strip()
            out.append({"by": next((n for n in names if n.lower() == by.lower()), by), "how": p["how"], "value": str(p.get("value") or "").strip()})
    return out


_CLOCK = re.compile(r"(\d{1,3}):([0-5]\d)(?::([0-5]\d))?")
_NOON = re.compile(r"(0?[1-9]|1[0-2]):([0-5]\d) ?([ap])(?:\.?m\.?)?", re.I)
_HOURS = re.compile(r"(\d+) ?h(?:rs?|ours?)?\.?(?:,? ?(\d+) ?m(?:ins?|inutes?)?\.?)?|(\d+) ?m(?:ins?|inutes?)\.?", re.I)


def _lengths(texts: list[str], how: str = "") -> tuple[list[float], str] | None:
    """Lengths of time ("16:49", "2 h 35 min") in the smallest unit they are written with, and the form, when all have the same."""
    if all(m := [_CLOCK.fullmatch(t.strip()) for t in texts]) and len({x[3] is None for x in m}) == 1:
        return [int(x[1]) * 60 + int(x[2]) if x[3] is None else int(x[1]) * 3600 + int(x[2]) * 60 + int(x[3]) for x in m], "0:00" if m[0][3] is None else "0:00:00"
    if how == "difference" and all(m := [_NOON.fullmatch(t.strip()) for t in texts]):  # "7:44a", "12:05 PM": times of day
        return [(int(x[1]) % 12 + 12 * (x[3].lower() == "p")) * 60 + int(x[2]) for x in m], "0:00"
    if all(m := [_HOURS.fullmatch(t.strip()) for t in texts]):
        return [int(x[1] or 0) * 60 + int(x[2] or x[3] or 0) for x in m], "0 h 0 min"
    return None


def _sum(how: str, texts: list[str]) -> tuple[float, str, int, str]:
    """The difference or total of what ``texts`` say, the unit of it, its decimals and the decimal mark."""
    if times := _lengths(texts, how):
        (nums, unit), mark, places = times, ".", 0
    else:
        nums, unit, mark = amounts(texts)
        ends = [re.search(rf"(?:{re.escape(mark)}(\d+))?$", n)[1] or "" for t in texts for n in _NUM.findall(t)]
        if None in nums or unit != "date" and len(ends) != len(texts) or unit == "date" and how == "total":
            raise ValueError("they are not one number each")
        places = 0 if unit == "date" else max(map(len, ends))
    return round(sum(nums) if how == "total" else nums[0] - nums[1], places), unit, places, mark


def comes_to(how: str, texts: list[str], task: str = "") -> str:
    """The difference or total itself, of plain numbers, as the page writes numbers. "" when its unit is a choice (minutes or hours), or it is below 0.
    Times that can only be hours and minutes ("7:59a", "1 h 5 min") come to minutes when that is all the task asks for."""
    try:
        out, unit, places, mark = _sum(how, texts)
    except ValueError:
        return ""
    if re.search(r"\bmin(?:ute)?s?\b", task, re.I) and not re.search(r"\bh(?:ou)?rs?\b|\bsec(?:ond)?s?\b", task, re.I) and all(_NOON.fullmatch(t.strip()) or _HOURS.fullmatch(t.strip()) for t in texts):
        unit = "#"
    if not re.fullmatch(rf"[{_MONEY}]?#", unit) or out < 0 or len(texts) < 2 or how == "difference" and len(texts) != 2:
        return ""
    return unit.replace("#", f"{out:.{places}f}".replace(".", mark))


def worked(how: str, texts: list[str], answer: str) -> dict[str, Any]:
    """Does ``answer`` come out of ``texts``? Returns what a repeat needs to work it out again. Raises ValueError, in words, if not."""
    if len(texts) < 2 or how != "total" and len(texts) != 2 or not all(texts):
        raise ValueError("a difference is of two values, a total of two or more")
    given = _NUM.findall(answer)
    if len(given) > 1 or ":" in answer or answer.strip() and not given:
        raise ValueError(f"`worked` {answer[:40]!r} is not one number; give it in the unit that the task asks for")
    try:
        out, unit, _, mark = _sum(how, texts)
    except ValueError as exc:
        raise ValueError(f"the {how} cannot be worked out: {exc}") from None
    if not given:
        raise ValueError(f"`worked` is empty: the {how} of {' and '.join(texts)} is {out:g}; give it in `worked`, in the unit that the task asks for")
    try:
        its = _mark(given)
    except ValueError:
        its = mark  # "1.234" is written as the page writes it
    said = re.search(r"(?<![^\W\d_])([hms])(?=(?:ours?|rs?|ins?|inutes?|ecs?|econds?)?(?![^\W\d_]))", answer.lower())
    for scale, called in {"0:00": {1: "ms", 60: "hm"}, "0:00:00": {1: "s", 60: "m", 3600: "h"}, "0 h 0 min": {1: "m", 60: "h"}}.get(unit, {1: "hms"}).items():
        if abs(out / scale - _value(given[0], its)) < 1e-6 and (not said or said[1] in called) and not any(c in answer and c not in unit for c in _MONEY):
            work = {"how": how, "scale": scale, "unit": unit, "mark": mark, "sign": (out > 0) - (out < 0), "said": answer.replace(given[0], "{}", 1)}
            return work if worked_again(work, texts) == answer else {**work, "sign": 0}  # written another way: not to be copied
    other = "difference" if how == "total" else "total"
    if len(texts) == 2 and comes_to(other, texts) == answer:  # the right sum under the wrong name
        raise ValueError(f"the {how} of {' and '.join(texts)} is not {answer[:40]}, their {other} is: if that is what the task asks for, `how` must be \"{other}\"")
    raise ValueError(f"the {how} of {' and '.join(texts)} is not {answer[:40]}" + (
        f", it is {out:g}{' days' if unit == 'date' else ''}; if the task asks how far apart they are, give {texts[1]} first" if how == "difference" and out < 0 else "") + (
        "; for a number of years give the years alone" if unit == "date" else ""))


def plainly(work: dict[str, Any], texts: list[str]) -> str:
    """The same sum for the same values, written without marks between thousands: "5642" of "2,870 feet" and "2,772 feet"."""
    out, _, places, _ = _sum(work["how"], texts)
    said = f"{abs(out) / work['scale']:.{max(places, 2)}f}"
    return work["said"].replace("{}", said.rstrip("0").rstrip("."), 1)


def worked_again(work: dict[str, Any], texts: list[str]) -> str | None:
    """The same sum for other values. None when they are of another kind, or when it comes out the other way round."""
    try:
        out, unit, places, mark = _sum(work["how"], texts)
    except ValueError:
        return None
    out, places = out / work["scale"], 2 if work["scale"] > 1 else places
    if (unit, mark) != (work["unit"], work["mark"]) or not out or (out > 0) != (work["sign"] > 0) or abs(out - round(out, places)) > 1e-6:
        return None
    said = f"{out:{',' if any(re.search(r'[0-9][ .,][0-9]{3}(?![0-9])', t) for t in texts) and unit != 'date' else ''}.{places}f}"
    said = said.rstrip("0").rstrip(".") if work["scale"] > 1 else said
    return work["said"].replace("{}", said.translate({44: ".", 46: ","}) if mark == "," else said, 1)
