"""Tests for PR 4: compact intermediate action schema, input-transform preflight, evidence-driven wait recovery, and Trace phases."""
from __future__ import annotations

import time

from compass.actions import bad_transform, fill_in
from compass.act_runner import ACT_SCHEMA
from compass.engine import Compass
from tests.test_compass_actions import Actor, shop  # noqa: F401
from tests.test_compass_several import page  # noqa: F401


def _eng(tmp_path, complete) -> Compass:
    return Compass(
        db_path=tmp_path / "compass.sqlite",
        complete=complete,
        api_key="test-key",
        headless=True,
    )


def test_compact_intermediate_steps_schema_and_runtime_acceptance(tmp_path, shop, page):  # noqa: F811
    """ACT_SCHEMA accepts compact intermediate {"steps": [...]} without empty expect/answer/last/params boilerplate."""
    branches = ACT_SCHEMA["properties"]["then"]["anyOf"]
    # Every anyOf branch must have a distinct first property key for OpenAI Structured Outputs strict-mode compatibility
    first_keys = [next(iter(b["properties"])) for b in branches]
    assert len(first_keys) == len(set(first_keys)), first_keys
    assert any(set(b["required"]) == {"steps"} and b["additionalProperties"] is False for b in branches)
    assert any({"steps", "expect", "answer", "last", "params"} <= set(b["required"]) for b in branches)

    page("/c-start", "<h1>Start</h1><a href='/c-end'>Next</a>")
    page("/c-end", "<h1>End</h1><p>Code: COMPACT-7</p>")
    url = f"{shop.url}/c-start"
    calls = 0

    def complete(**kw):
        nonlocal calls
        calls += 1
        prompt = kw["messages"][0]["content"]
        if calls == 1:
            line = next(x for x in prompt.split("\n") if '"Next"' in x)
            el_id = int(line[1:line.index("]")])
            # Compact intermediate reply: NO expect, answer, last, or params keys!
            return {
                "json": {"note": "Open Next", "then": {"steps": [{"verb": "click", "el": el_id, "value": ""}]}},
                "attempts": 1, "usd": 0.0,
            }
        return {
            "json": {"note": "Done", "then": {"answer": "COMPACT-7", "evidence": "Code: COMPACT-7", "params": []}},
            "attempts": 1, "usd": 0.0,
        }

    eng = _eng(tmp_path, complete)
    r = eng.act(f"On {url} click Next and report the Code", url, fallback=False)
    assert r.ok and r.answer == "COMPACT-7", r
    assert "learn" in r.metadata["trace"]["phases"]
    tr = r.metadata["trace"]
    assert sum(tr["phases"].values()) <= tr["elapsed_s"] + 0.05
    assert tr["unaccounted_s"] >= 0.0
    eng.close()


def test_last_first_strips_wrapping_punctuation_and_bad_transform_preflight():
    """{:last} and {:first} strip outer delimiters without corrupting leading decimals, and bad_transform uses as_field."""
    assert fill_in("{loc:last}", {"loc": "Hobart (TAS 7000)"}) == "7000"
    assert fill_in("{loc:last}", {"loc": "Melbourne 3000"}) == "3000"
    assert fill_in("{loc:first}", {"loc": "(TAS) Hobart"}) == "TAS"
    assert fill_in("{name:last}", {"name": "Harry Kane"}) == "Kane"
    assert fill_in("{rate:last}", {"rate": "Rate .125"}) == ".125"

    num_skill = {
        "steps": [
            {"verb": "fill", "target": {"role": "textbox", "name": "Postcode", "type": "number"}, "value": "{loc:last}"},
        ],
    }
    assert not bad_transform(num_skill, {"loc": "Hobart (TAS 7000)"})
    assert not bad_transform(num_skill, {"loc": "Rate .125"})
    assert not bad_transform(num_skill, {"loc": "Total 1,200.50"})
    assert not bad_transform(num_skill, {"loc": "Total 1,200,000"})
    assert not bad_transform(num_skill, {"loc": "Scale 1e3"})
    assert bad_transform(num_skill, {"loc": "Hobart (TAS)"})  # "TAS" is non-numeric for type=number!
    assert bad_transform(
        {"steps": [{"verb": "fill", "target": {"role": "textbox", "name": "Rim"}, "value": "{size:n3of3}"}]},
        {"size": "205/55"},
    )


def test_evidence_driven_recovery_exits_fast_on_static_page_and_waits_for_waking_page(tmp_path, shop, page):  # noqa: F811
    """After two wait turns, a completely static page without waking/loading signals exits in ~3-6s instead of 45s WAKE_S,
    while a genuinely waking page (/asleep) still waits and succeeds."""
    page("/static-dead", "<h1>Service Notice</h1><p>Nothing further to load.</p>")
    static_url = f"{shop.url}/static-dead"

    nap = {"steps": [("wait", None, "0.2")]}
    actor_static = Actor([nap, nap, {"impossible": "page never changed"}])
    eng1 = _eng(tmp_path / "s1", actor_static)
    t0 = time.monotonic()
    r_static = eng1.act(f"On {static_url} wait for results", static_url, fallback=False)
    static_elapsed = time.monotonic() - t0
    assert not r_static.ok
    assert static_elapsed < 12.0, f"Static page stalled for {static_elapsed:.1f}s instead of bounded STILL_WAIT_S!"
    assert r_static.metadata["trace"]["phases"].get("wait", 0.0) > 0.0
    eng1.close()

    # Sleeping page (/asleep) with waking text + ticking counter MUST still wait and succeed without extra model calls
    actor_wake = Actor([nap, nap, {"done": True, "answer": "sunny", "evidence": "Today: sunny"}])
    eng2 = _eng(tmp_path / "s2", actor_wake)
    r_wake = eng2.act(f"On {shop.url}/asleep tell me the weather", f"{shop.url}/asleep", fallback=False)
    assert r_wake.ok and r_wake.answer == "sunny" and actor_wake.calls == 3, r_wake
    assert r_wake.metadata["trace"]["phases"].get("wait", 0.0) > 0.0
    eng2.close()


def test_trace_phases_record_pick_and_read_without_double_counting(tmp_path, shop, page):  # noqa: F811
    """Trace phases attribute pick, read, and learn separately without inflating replay time."""
    page("/p-list", "<h1>Goods</h1><a href='/p-a'>Kettle</a> <a href='/p-b'>Toaster Pro</a>")
    page("/p-a", "<h1>Kettle</h1><p>Price: $31.00</p>")
    page("/p-b", "<h1>Toaster Pro</h1><p>Price: $24.00</p>")
    url = f"{shop.url}/p-list"

    def complete(**kw):
        tag = kw.get("tag")
        prompt = kw["messages"][0]["content"]
        if tag == "act_pick":
            import json
            payload = json.loads(prompt)
            choice = next(c for c in payload["choices"] if "Toaster" in c["name"])
            time.sleep(0.15)
            return {"json": {"el": choice["el"]}, "attempts": 1, "usd": 0.0}
        if "DONE SO FAR:" not in prompt:
            line = next(x for x in prompt.split("\n") if '"Kettle"' in x)
            el_id = int(line[1:line.index("]")])
            return {"json": {"note": "Click Kettle", "then": {"steps": [{"verb": "click", "el": el_id, "value": ""}]}}, "attempts": 1, "usd": 0.0}
        return {"json": {"note": "Done", "then": {"answer": "$31.00", "evidence": "Price: $31.00", "params": ["product=Kettle"]}}, "attempts": 1, "usd": 0.0}

    eng = _eng(tmp_path, complete)
    r1 = eng.act(f"On {url} what is the price of Kettle?", url, fallback=False)
    assert r1.ok and r1.answer == "$31.00"
    r2 = eng.act(f"On {url} what is the price of Toaster?", url, fallback=False)
    assert r2.ok and r2.answer == "$24.00"
    tr2 = r2.metadata["trace"]
    phases = tr2["phases"]
    assert phases.get("pick", 0.0) >= 0.1
    assert sum(phases.values()) <= tr2["elapsed_s"] + 0.05
    assert tr2["unaccounted_s"] >= 0.0
    eng.close()
