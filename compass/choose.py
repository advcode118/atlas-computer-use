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
    "task's limit; lowest is the oldest of dates, highest the newest; for lowest and highest `want` is how many (1 for \"the cheapest\"); {\"by\": \"\", \"how\": \"count\", \"value\": \"\"} last gives how many there are. "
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
            n = max(1, top)
            left = [r for r in left if of[id(r)] == of[id(left[0])]] if n == 1 and left else left[:n]  # two at the same price are both the cheapest
        else:
            limit = _limit(p["value"], unit, mark)
            fits = {"less than": float.__lt__, "at most": float.__le__, "more than": float.__gt__, "at least": float.__ge__}[p["how"]]
            left = [r for r in left if fits(of[id(r)], limit)]
    if not left:
        raise ValueError(f"none of the {len(rows)} things in the list fits")
    return names, left


def checked(pick: Any, names: list[str]) -> list[dict[str, str]]:
    """The model's ``pick`` in its proper form, with each ``by`` as the table names it."""
    out = []
    for p in pick if isinstance(pick, list) else []:
        if isinstance(p, dict) and p.get("how") in HOWS:
            by = str(p.get("by") or "").strip()
            out.append({"by": next((n for n in names if n.lower() == by.lower()), by), "how": p["how"], "value": str(p.get("value") or "").strip()})
    return out
