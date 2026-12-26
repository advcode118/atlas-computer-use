"""Tests for parallel multi-leg read-only replays (keep + goto) and parallel multi-link ``peek`` inspection."""
from __future__ import annotations

import threading
import time
from unittest.mock import patch

import pytest

from compass.act_runner import split_parallel_legs
from compass.actions import Tab
from tests.test_compass_actions import Actor, _eng
from tests.test_compass_several import page, shop  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore")


def test_split_parallel_legs_eligibility_and_safety():
    """Only read-only multi-leg keep+goto routes on the same site without acting URLs or commits are split."""
    good_skill = {
        "site": "example.test",
        "start_url": "https://example.test/list",
        "steps": [
            {"verb": "click", "target": {"role": "link", "name": "{a}"}, "value": "", "after": {"url": "/a"}},
            {"verb": "keep", "value": "price of {a}", "fact": {"kind": "pattern", "pre": "Price: ", "post": "", "answer": "$10"}},
            {"verb": "goto", "value": "https://example.test/list"},
            {"verb": "click", "target": {"role": "link", "name": "{b}"}, "value": "", "after": {"url": "/b"}},
        ],
        "answer": {"kind": "several", "names": ["A", "B"], "cells": [[{"kept": 0}, {"fact": {"kind": "pattern"}}]]},
    }
    legs = split_parallel_legs(good_skill, {"a": "Alpha", "b": "Beta"})
    assert legs is not None and len(legs) == 2
    assert legs[0]["start_url"] == "https://example.test/list" and len(legs[0]["steps"]) == 2 and not legs[0]["is_final"]
    assert legs[1]["start_url"] == "https://example.test/list" and len(legs[1]["steps"]) == 1 and legs[1]["is_final"]
    assert legs[1]["offset"] == 3

    # Refuses committing or sending routes
    sends_skill = {**good_skill, "steps": [{**good_skill["steps"][0], "sends": True}, *good_skill["steps"][1:]]}
    assert split_parallel_legs(sends_skill, {"a": "Alpha", "b": "Beta"}) is None

    commits_skill = {**good_skill, "steps": [{**good_skill["steps"][0], "commits": "buy"}, *good_skill["steps"][1:]]}
    assert split_parallel_legs(commits_skill, {"a": "Alpha", "b": "Beta"}) is None

    # Refuses acting URLs (/delete/12, /cancel/5)
    acting_skill = {**good_skill, "steps": [*good_skill["steps"][:2], {"verb": "goto", "value": "https://example.test/cancel/12"}, good_skill["steps"][3]]}
    assert split_parallel_legs(acting_skill, {"a": "Alpha", "b": "Beta"}) is None

    # Refuses cross-site goto
    cross_skill = {**good_skill, "steps": [*good_skill["steps"][:2], {"verb": "goto", "value": "https://other.test/list"}, good_skill["steps"][3]]}
    assert split_parallel_legs(cross_skill, {"a": "Alpha", "b": "Beta"}) is None

    # Refuses routes with back/switch_tab
    back_skill = {**good_skill, "steps": [*good_skill["steps"], {"verb": "back", "value": ""}]}
    assert split_parallel_legs(back_skill, {"a": "Alpha", "b": "Beta"}) is None

    # Refuses non-several answer spec
    plain_skill = {**good_skill, "answer": {"kind": "pattern", "pre": "Price: ", "post": ""}}
    assert split_parallel_legs(plain_skill, {"a": "Alpha", "b": "Beta"}) is None


def test_parallel_keep_replay_runs_legs_concurrently_and_preserves_order(tmp_path, shop, page):  # noqa: F811
    """Learn a 2-leg comparison route (keep + goto + worked difference), then replay both legs concurrently with 0 model calls."""
    page("/trails", "<h1>Trails</h1><a href='/t/alpha'>Alpha Trail</a> <a href='/t/beta'>Beta Trail</a> <a href='/t/gamma'>Gamma Trail</a>")
    page("/t/alpha", "<h1>Alpha Trail</h1><p>Duration: 45 min</p>")
    page("/t/beta", "<h1>Beta Trail</h1><p>Duration: 30 min</p>")
    page("/t/gamma", "<h1>Gamma Trail</h1><p>Duration: 70 min</p>")

    url = f"{shop.url}/trails"
    actor = Actor([
        {"steps": [("click", ("link", "Alpha Trail"), "")]},
        {"steps": [("keep", None, "Alpha Trail duration = 45 min"), ("goto", None, url)]},
        {"steps": [("click", ("link", "Beta Trail"), "")]},
        {
            "done": True,
            "worked": "15 min",
            "how": "difference",
            "of": ["45 min", "30 min"],
            "evidence": "Duration: 45 min\nDuration: 30 min",
            "params": {"first": "Alpha Trail", "second": "Beta Trail"},
        },
    ])
    eng = _eng(tmp_path, actor)
    r1 = eng.act(f"On {url} how much longer is Alpha Trail than Beta Trail?", url, fallback=False)
    assert r1.ok and r1.answer == "15 min", r1

    # Verify concurrent leg start on the replay by synchronizing Tab.__init__ with a barrier for the 2 legs!
    barrier = threading.Barrier(2, timeout=5.0)
    real_init = Tab.__init__

    def synced_init(self, web, u, **kw):
        barrier.wait()  # Would deadlock if the two legs ran sequentially!
        return real_init(self, web, u, **kw)

    with patch.object(Tab, "__init__", synced_init):
        r2 = eng.act(f"On {url} how much longer is Gamma Trail than Beta Trail?", url, fallback=False)

    assert r2.ok and r2.answer == "40 min", r2
    assert r2.model_calls == 0
    assert any(st.get("how") == "parallel leg" for st in (r2.metadata.get("trace") or {}).get("steps") or [])
    eng.close()


def test_parallel_keep_replay_falls_back_cleanly_when_non_final_leg_fails(tmp_path, shop, page):  # noqa: F811
    """If leg 0 fails softly during parallel execution, Compass falls back to sequential replay/repair without crashing."""
    page("/trails", "<h1>Trails</h1><a href='/t/alpha'>Alpha Trail</a> <a href='/t/beta'>Beta Trail</a>")
    page("/t/alpha", "<h1>Alpha Trail</h1><p>Duration: 45 min</p>")
    page("/t/beta", "<h1>Beta Trail</h1><p>Duration: 30 min</p>")

    url = f"{shop.url}/trails"
    actor = Actor([
        {"steps": [("click", ("link", "Alpha Trail"), "")]},
        {"steps": [("keep", None, "Alpha Trail duration = 45 min"), ("goto", None, url)]},
        {"steps": [("click", ("link", "Beta Trail"), "")]},
        {
            "done": True,
            "worked": "15 min",
            "how": "difference",
            "of": ["45 min", "30 min"],
            "evidence": "Duration: 45 min\nDuration: 30 min",
            "params": {"first": "Alpha Trail", "second": "Beta Trail"},
        },
        # Repair turn when Missing Item isn't on the page
        {"impossible": "Missing Item is not listed"},
    ])
    eng = _eng(tmp_path, actor)
    r1 = eng.act(f"On {url} how much longer is Alpha Trail than Beta Trail?", url, fallback=False)
    assert r1.ok and r1.answer == "15 min"

    r2 = eng.act(f"On {url} how much longer is Missing Item than Beta Trail?", url, fallback=False)
    assert not r2.ok and r2.status == "unsure" and "Missing Item" in (r2.reason or "")
    eng.close()


def test_peek_fetches_multiple_item_pages_in_parallel_and_grounds_answer(tmp_path, shop, page):  # noqa: F811
    """A single ``peek`` fetches multiple linked pages in parallel, injects excerpts, and grounds the final answer."""
    page("/squash", "<h1>Acorn Hybrid Squash</h1>"
         "<p><a href='/sq/mashed'>Mashed Potatoes</a></p>"
         "<p><a href='/sq/autumn'>Autumn Delight</a></p>"
         "<p><a href='/sq/starry'>Starry Night</a></p>")
    page("/sq/mashed", "<h1>Mashed Potatoes</h1><p>Days to maturity: 95 days</p>")
    page("/sq/autumn", "<h1>Autumn Delight</h1><p>Days to maturity: 80 days</p>")
    page("/sq/starry", "<h1>Starry Night</h1><p>Days to maturity: 90 days</p>")

    url = f"{shop.url}/squash"
    seen_prompts: list[str] = []

    def complete(**kw):
        prompt = kw["messages"][0]["content"]
        seen_prompts.append(prompt)
        if len(seen_prompts) == 1:
            # Find the 3 link element IDs from the observation
            ids = []
            for name in ("Mashed Potatoes", "Autumn Delight", "Starry Night"):
                line = next(x for x in prompt.split("\n") if f'"{name}"' in x)
                ids.append(line[1:line.index("]")])
            return {
                "json": {
                    "note": "Peek all three squash pages in parallel.",
                    "then": {
                        "steps": [{"verb": "peek", "el": -1, "value": ",".join(ids)}],
                        "expect": "", "answer": "", "last": False, "params": [],
                    },
                },
                "attempts": 1, "usd": 0.0,
            }
        # Turn 2: answer directly from peeked excerpts!
        return {
            "json": {
                "note": "Autumn Delight has the fewest days to maturity (80 days).",
                "then": {
                    "answer": "80 days",
                    "evidence": "Days to maturity: 80 days",
                    "params": [],
                },
            },
            "attempts": 1, "usd": 0.0,
        }

    eng = _eng(tmp_path, complete)
    t0 = time.monotonic()
    r = eng.act(f"On {url} which variety has the fewest days to maturity? Give the days.", url, fallback=False)
    elapsed = time.monotonic() - t0
    assert r.ok and r.answer == "80 days", (r, seen_prompts)
    assert r.model_calls == 2
    assert not r.learned  # peek runs are not saved as fragile replay routes
    assert "PEEKED PAGES" in seen_prompts[1]
    assert "Days to maturity: 80 days" in seen_prompts[1]
    assert "Days to maturity: 95 days" in seen_prompts[1]
    assert r.evidence and "/sq/autumn" in r.evidence[0].url
    assert elapsed < 15.0
    eng.close()


def test_peek_blocks_acting_urls_and_cross_site_links(tmp_path, shop, page):  # noqa: F811
    """``peek`` refuses acting URLs (/delete/1) and cross-site links without fetching them."""
    page("/items", "<h1>Items</h1>"
         "<p><a href='/delete/42'>Delete item 42</a></p>"
         "<p><a href='https://evil.example/steal'>External link</a></p>")
    url = f"{shop.url}/items"
    calls = 0

    def complete(**kw):
        nonlocal calls
        calls += 1
        prompt = kw["messages"][0]["content"]
        if calls == 1:
            line = next(x for x in prompt.split("\n") if '"Delete item 42"' in x)
            el_id = line[1:line.index("]")]
            return {
                "json": {
                    "note": "Try to peek an acting link.",
                    "then": {"steps": [{"verb": "peek", "el": -1, "value": el_id}], "expect": "", "answer": "", "last": False, "params": []},
                },
                "attempts": 1, "usd": 0.0,
            }
        if calls == 2:
            assert "acting or restricted" in prompt
            line = next(x for x in prompt.split("\n") if '"External link"' in x)
            el_id = line[1:line.index("]")]
            return {
                "json": {
                    "note": "Try to peek an external link.",
                    "then": {"steps": [{"verb": "peek", "el": -1, "value": el_id}], "expect": "", "answer": "", "last": False, "params": []},
                },
                "attempts": 1, "usd": 0.0,
            }
        assert "another site" in prompt
        return {"json": {"note": "Cannot peek either.", "then": {"impossible": "blocked"}}, "attempts": 1, "usd": 0.0}

    eng = _eng(tmp_path, complete)
    r = eng.act(f"On {url} inspect those links", url, fallback=False)
    assert not r.ok and calls == 3
    eng.close()
