"""A value as a person writes it ("24 December 2026", "2:30 pm", "1,500"), in the form a typed input box takes."""
from __future__ import annotations

import re
from datetime import date

_MONTHS = {m: i for i, m in enumerate("january february march april may june july august september october november december".split(), 1)}
_WORD = r"([^\W\d_]{3,9})\.?"


def _month(word: str) -> int:
    word = word.lower()
    return next((i for m, i in _MONTHS.items() if m == word or len(word) >= 3 and m.startswith(word) or word == "sept" and i == 9), 0)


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
        return _date(text)
    if kind == "time":
        return _time(text)
    if kind == "datetime-local":
        m = re.fullmatch(r"(.+?)(?:T|,? at |, | )(\d{1,2}(?:[:.h]\d{2}){0,2}\s*(?:[ap]\.?m\.?)?)", text, re.I)
        if not m:
            raise ValueError(f"{text!r} needs a date and a time; write it as YYYY-MM-DDTHH:MM")
        return f"{_date(m[1])}T{_time(m[2])}"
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
