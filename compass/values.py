"""The values of a task: as the task itself writes them, and as they went into a page's boxes."""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections import Counter
from typing import Any

from atlas.compass.pageweb import squash
from compass.actions import AMOUNT


def gap_name(name: Any) -> str:
    """The client's name for a value as the name of a gap: "home value" -> home_value. Names in other letters stay apart."""
    plain = "".join(c for c in unicodedata.normalize("NFKD", str(name or "")) if not unicodedata.combining(c))
    out = re.sub(r"[^A-Za-z0-9_]+", "_", plain).strip("_")[:30]
    if any(c.isalpha() and not c.isascii() for c in plain):
        out = f"{out or 'v'}_{hashlib.sha256(plain.encode()).hexdigest()[:6]}"
    return (f"v_{out}" if not out[:1].isalpha() else out)[:40]


def as_said(value: str, task: str) -> str:
    """A value as the task writes it ("27450" is "27,450" there), or "" when it does not say it."""
    apart = re.sub(r"(?<![\d,.])\d{1,3}(?:[ \u00a0\u202f]\d{3})+(?![\d,])", lambda m: m[0] if m[0] == value else re.sub(r"\s", ",", m[0]), task.casefold())
    if re.search(rf"(?<![^\W_])(?<!\d[,.]){re.escape(value.casefold())}(?![^\W_]|[,.]\d)", apart):  # never the "450" of "27,450" or "27 450"
        return value
    bare = lambda x: re.sub(r"[,\s$\u20ac\u00a3%]", "", x)  # noqa: E731
    if re.fullmatch(r"\d+(?:\.\d+)?", bare(value)):
        return next((m for m in re.findall(r"\d{1,3}(?:[ \u00a0\u202f]\d{3})+(?![\d,])(?:\.\d+)?|\d+(?:,\d+)*(?:\.\d+)?", task) if bare(m) == bare(value)), "")
    if value.casefold() in task.casefold() and not re.search(r"\d", value):
        return value
    if AMOUNT.fullmatch(value):  # "10km" in a list is the "10 km" of the task
        said = re.findall(r"(?<![\w.,])" + re.sub(r"(?<=\d) ?(?=[^\W\d_])", " ?", value) + r"(?!\w)", task, re.I)
        return said[0] if len(said) == 1 else ""
    return ""


def as_written(value: str, task: str) -> str:
    """A value that a model copied from the task, as the task writes it ("aidanova" for "AIDAnova", "298,000" for "298000"); "" when it is not there."""
    if re.search(r"\d", value) and (said := as_said(value, task)) != value:  # a number is a whole one: never the "450" of "27,450"
        return said
    whole = rf"(?<![^\W_])(?<![^\W_][-\u2013&/.]){re.escape(value)}(?![^\W_]|[-\u2013&/.][^\W_]|[+#])"  # nor the "Titan" of "Titan-X"
    found = re.search(whole, task) or re.search(whole, task, re.I)
    if found and value:
        return found[0]
    return value if value in task and _NO_SPACES.search(value) else ""  # never the "Titan" of "Titanic"


_NO_SPACES = re.compile("[\u0e00-\u0eff\u1000-\u109f\u1780-\u17ff\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]")  # scripts that write words without spaces, or with endings


def _bare(value: Any) -> str:
    return re.sub(r"[,\s$\u20ac\u00a3%]", "", str(value or "")).casefold()


def typed_values(task: str, recorded: list[dict[str, Any]]) -> list[dict[str, str]]:
    """What was typed or chosen that the task says, for a client that named no values: called after the boxes it went into."""
    out: dict[str, str] = {}
    times: Counter[str] = Counter()  # the 2 of "the square of 2" typed twice: nobody knows which of them is the task's
    last = None
    for row in recorded:
        this = (_bare(row.get("value")), json.dumps(row.get("target") or {}, sort_keys=True, default=str)) if row.get("verb") in ("fill", "choose") else None
        times[this[0] if this and this != last else ""] += 1  # typed again at once is a correction
        last = this
    for row in recorded:
        value, target = squash(str(row.get("value") or "")), row.get("target") or {}
        if row.get("verb") not in ("fill", "choose") or times[_bare(value)] > 1 or target.get("type") == "password" or len(value) < 2 and not value.isdigit():
            continue
        said = as_said(value, task)
        if said and said not in out.values() and len(re.findall(rf"(?<![\w.,]){re.escape(said.casefold())}(?![\w]|[.,]\d)", task.casefold())) == 1:
            name = gap_name(target.get("name")).lower() if re.search("[A-Za-z]", str(target.get("name") or "")) else ""
            out[name if name and name not in out else f"value_{len(out) + 1}"] = said
    return [{"name": k, "value": v} for k, v in out.items()]
