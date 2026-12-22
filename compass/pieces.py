"""Saved routes taken apart into pieces that a new task on the same site can put together in another way.

A piece is a run of saved steps that ends where the page changes or something is sent: signing in, searching, opening one
item. It has inputs (the values its steps take), the page it starts on and the page it ends on. Two pieces join when one
ends on the page the other starts on, so the pieces of a site form a directed graph and a task is a path through it.

Pieces are worked out from the saved routes each time, never stored, so a repaired route repairs its pieces too. A piece
that commits to something (see ``compass.guards``) is never offered: what cannot be taken back is not done on the word of
a small planning call.
"""
from __future__ import annotations

import copy
import hashlib
import json
import re
from typing import Any

from compass.actions import _path_key, fill_in

MOST = 14  # pieces offered at once
_GAP = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)((?::\w+)?)\}")


def _gaps(x: Any) -> list[str]:
    """The inputs a step or a part of one uses, in order, each once."""
    return list(dict.fromkeys(m.group(1) for m in _GAP.finditer(json.dumps(x, ensure_ascii=False, sort_keys=True))))


def _renamed(x: Any, names: dict[str, str]) -> Any:
    if isinstance(x, str):
        return _GAP.sub(lambda m: "{" + names.get(m.group(1), m.group(1)) + m.group(2) + "}", x)
    if isinstance(x, list):
        return [_renamed(v, names) for v in x]
    if isinstance(x, dict):
        return {k: _renamed(v, names) for k, v in x.items()}
    return x


def pieces_of(route: dict[str, Any]) -> list[dict[str, Any]]:
    out, steps = [], []
    route = {**route, "steps": [s for s in route.get("steps") or [] if s.get("verb") != "keep"]}  # what one task noted is no other's
    for i, step in enumerate(route["steps"]):
        steps.append(step)
        if "url" in (step.get("after") or {}) or step.get("sends") or i == len(route["steps"]) - 1:
            inputs = [n for n in _gaps(steps) if n in (route.get("params") or [])]
            last = steps[-1]
            same = {n: f"v{k}" for k, n in enumerate(inputs)}  # the same steps in two routes are one piece, whatever the names
            out.append({
                "piece_id": "p_" + hashlib.sha256(json.dumps(_renamed(steps, same), sort_keys=True).encode()).hexdigest()[:10],
                "inputs": inputs, "steps": steps, "starts": steps[0].get("before") or "",
                "ends": (last.get("after") or {}).get("url", last.get("before") or ""),  # "" is the front page
                "sends": any(s.get("sends") for s in steps), "commits": any(s.get("commits") for s in steps)})
            steps = []
    return out


def pieces_for(routes: list[dict[str, Any]], start_url: str, *, may_send: bool) -> list[dict[str, Any]]:
    """The pieces of a site's routes that can be reached from the start page, nearest first."""
    every: dict[str, dict] = {}
    for route in routes:
        for p in pieces_of(route):
            if not p["commits"] and (may_send or not p["sends"]):
                every.setdefault(p["piece_id"], p)
    out: list[dict] = []
    here = [_path_key(start_url)]
    while here and len(out) < MOST:
        found = [p for p in every.values() if p not in out and any(_could_be(p["starts"], page) for page in here)]
        out += found
        here = [p["ends"] for p in found]
    return out[:MOST]


def _could_be(a: str, b: str) -> bool:
    """Can two page addresses with gaps be the same page?"""
    def rx(t: str) -> str:
        return "^" + "[^/?&]+".join(re.escape(x) for x in re.split(r"\{[^{}]*\}", t)) + "/?$"
    plain = [_GAP.sub("x", x).replace("{*}", "x") for x in (a, b)]
    return bool(re.match(rx(a), plain[1], re.I) or re.match(rx(b), plain[0], re.I))


def join(pieces: list[dict[str, Any]], picks: list[dict[str, Any]], task: str, start_url: str) -> dict[str, Any] | None:
    """The steps of the picked pieces as one route, as far as they hold: each starts where the one before it ended, and
    every input has a value that stands in the task word for word. Nothing if not even the first one does."""
    by_id = {p["piece_id"]: p for p in pieces}
    steps: list[dict] = []
    values: dict[str, str] = {}
    used: list[str] = []
    page = _path_key(start_url)
    for pick in picks:
        piece = by_id.get(str(pick.get("piece_id") or ""))
        given = {str(p.get("name") or ""): str(p.get("value") or "") for p in pick.get("params") or []}
        if piece is None or set(piece["inputs"]) - set(given) or any(not given[n] or given[n] not in task for n in piece["inputs"]):
            break
        if not _could_be(fill_in(piece["starts"], given), page):
            break
        names = {}
        for n in piece["inputs"]:  # two pieces may call different things by one name, and one thing by two
            names[n] = next((k for k, v in values.items() if v == given[n]), "") or next(
                k for k in (n, *(f"{n}_{i}" for i in range(2, 99))) if k not in values)
            values[names[n]] = given[n]
        steps += _renamed(copy.deepcopy(piece["steps"]), names)
        used.append(piece["piece_id"])
        page = fill_in(piece["ends"], given)
    if not steps:
        return None
    return {"skill_id": "", "summary": "", "start_url": start_url, "steps": steps, "params": sorted(values), "values": values,
            "pieces": used, "all": len(used) == len(picks)}


def list_pieces(pieces: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Pieces as a model is shown them."""
    from compass.act_runner import _describe

    return [{"piece_id": p["piece_id"], "steps": [_describe(x) for x in p["steps"]][:10], "inputs": p["inputs"],
             "starts_on": p["starts"], "ends_on": p["ends"]} for p in pieces]
