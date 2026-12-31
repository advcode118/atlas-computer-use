"""How open models are asked. They get the same prompts and the same questions as any model, in another form.

Asked in the usual form, DeepSeek V4.1 Flash took whatever choice stood first: it wrote "the plural is knives" and then `null`,
or that the page shows the answer and then an empty list of steps. Thinking first did not help and took most of the time. What
does: no `null` among the choices, a few words on what it sees before it decides, and a plain yes or no. On the same pages it
then read 13 of 13 results instead of 2, still none that was not there, in 0.7 s instead of 4.7 s.
"""
from __future__ import annotations

import copy
from typing import Any

_TEXT, _BOOL = {"type": "string"}, {"type": "boolean"}
QUICK_S = {"route": 4.0, "pick": 4.0, "read": 6.0, "act": 10.0}  # nearly all replies take 1 or 2 s: past this one has stalled
LONG_S = 40.0  # a call that was given this long writes out a list

EXTRA = {
    "route": """
`why` comes first, at most 12 words: what the new task wants, and what the nearest route gives.
A route with `params` whose steps lead to the page the new task needs is a `route`, also when the new task asks for something else on that page. `same` is true only when the very same thing is reported (the same field, role, unit and period), else false.
Another item, year, amount or filter for a route without `params`, or for a step without a {gap}, is a `like`: change those steps. null only when no route even begins the way.""",
    "pick": """
`why` comes first, at most 12 words: which choice is that thing, or why none is.""",
    "read": """
- `seen` comes first, at most 15 words: which thing or page this is, and what it says of the value asked for. `proven`: whether PAGE TEXT proves that exactly this task is complete. If it is false, `answer` and `evidence` are ""; there is no `result` null.""",
    "act": """
- `next` comes after `note` and says what `then` is: "result" when PAGE TEXT shown now already has what the task asks for and nothing is left to do, "steps" when something is still to be done (never with an empty list), "impossible".""",
}


def _first(schema: dict[str, Any], after: str = "", **fields: dict[str, Any]) -> dict[str, Any]:
    """The same object with ``fields`` before the rest, or right behind the field ``after``."""
    old = schema["properties"]
    head = {after: old[after]} if after else {}
    props = {**head, **fields, **old}
    return {**schema, "required": list(props), "properties": props}


def asked(name: str, system: str, schema: dict[str, Any], effort: str, most_s: float) -> tuple[str, dict[str, Any], str, float]:
    """The system text, reply form, effort and time limit for an open model. Questions it does not know stay as they are."""
    if name not in EXTRA:
        return system, schema, effort, most_s
    schema = copy.deepcopy(schema)
    if name == "route":
        for one in schema["properties"]["use"]["anyOf"]:
            if "route" in one.get("properties", {}):
                one.update(_first(one, "route", same=_BOOL))
    if name == "read":
        result = schema["properties"]["result"]
        result["anyOf"] = [x for x in result["anyOf"] if x.get("type") != "null"]
    fields = {"route": {"why": _TEXT}, "pick": {"why": _TEXT}, "read": {"seen": _TEXT, "proven": _BOOL},
              "act": {"next": {"type": "string", "enum": ["steps", "result", "impossible"]}}}[name]
    return system + EXTRA[name], _first(schema, "note" if name == "act" else "", **fields), "none", most_s if most_s > LONG_S else min(most_s, QUICK_S[name])


def understood(name: str, reply: dict[str, Any]) -> dict[str, Any]:
    """The reply in the usual form."""
    data = reply.get("json")
    if name not in EXTRA or not isinstance(data, dict):
        return reply
    data = {k: v for k, v in data.items() if k not in ("why", "seen", "next")}
    if name == "read" and not data.pop("proven", True):
        data["result"] = None
    return {**reply, "json": data}
