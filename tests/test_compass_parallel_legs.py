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


def test_split_parallel_legs_rejects_stateful_verbs_and_non_url_goto_after():
    """Parallel leg splitting rejects stateful inputs (fill/choose/check) and non-URL goto after checks."""
    base = {
        "start_url": "https://example.test/goods",
        "steps": [
            {"verb": "click", "target": {"role": "link", "name": "{a}"}, "after": {"url": "/p/{a}"}},
            {"verb": "keep", "value": "a", "fact": {"kind": "pattern", "pre": "Price: ", "post": ""}},
            {"verb": "goto", "value": "https://example.test/goods", "after": {"url": "/goods"}},
            {"verb": "click", "target": {"role": "link", "name": "{b}"}, "after": {"url": "/p/{b}"}},
        ],
        "answer": {"kind": "several", "names": ["item", "price"], "cells": []},
    }
    assert split_parallel_legs(base, {"a": "Kettle", "b": "Toaster"}) is not None

    # Stateful button click (non-navigation) MUST be rejected
    with_button = {**base, "steps": [{"verb": "click", "target": {"role": "button", "name": "EUR"}, "after": {"appear": ["EUR"]}}, *base["steps"]]}
    assert split_parallel_legs(with_button, {"a": "Kettle", "b": "Toaster"}) is None

    with_fill = {**base, "steps": [{"verb": "fill", "target": {"role": "textbox", "name": "Currency"}, "value": "EUR"}, *base["steps"]]}
    assert split_parallel_legs(with_fill, {"a": "Kettle", "b": "Toaster"}) is None

    with_appear = {
        **base,
        "steps": [
            base["steps"][0], base["steps"][1],
            {"verb": "goto", "value": "https://example.test/goods", "after": {"appear": ["Loaded"]}},
            base["steps"][3],
        ],
    }
    assert split_parallel_legs(with_appear, {"a": "Kettle", "b": "Toaster"}) is None


def test_peek_prevents_cross_page_table_fabrication_and_enforces_whole_line_and_more_pick(tmp_path):
    """Peek never mixes values across two peeked pages into one table row, requires whole-line scalar grounding, and rejects more/pick."""
    from types import SimpleNamespace
    from compass.act_runner import ActionRunner

    eng = _eng(tmp_path, lambda **kw: {"json": {}, "attempts": 1, "usd": 0.0})
    runner = ActionRunner(eng)
    runner._task = "list each product and its price"

    fake_tab = SimpleNamespace(
        noted=[],
        catch_up=lambda: None,
        state=lambda: ("https://example.test/list", "Listing\nKettle\nToaster"),
        peeked=[
            {"el": "1", "name": "Kettle", "url": "https://example.test/p/kettle", "title": "Kettle", "text": "Kettle\nPrice: $31.00"},
            {"el": "2", "name": "Toaster", "url": "https://example.test/p/toaster", "title": "Toaster", "text": "Toaster\nPrice: $24.00"},
        ],
        kept=[],
        recut=lambda lost: {},
        answer_el=lambda a: None,
        start_text="Listing",
        told_more=False,
    )

    # Fabricated cross-page row (Kettle from page A + $24.00 from page B) MUST fail
    ok, why = runner._proven(fake_tab, {"table": {"names": ["Product", "Price"], "rows": [["Kettle", "$24.00"]], "want": 1}})
    assert not ok and "single peeked page" in why

    # Far-apart values on a peeked page (>14 lines apart) MUST fail proximity check
    far_tab = SimpleNamespace(
        **{**fake_tab.__dict__, "peeked": [{"el": "1", "name": "Far", "url": "https://example.test/p/far", "title": "Far",
                                            "text": "Kettle\n" + "\n".join(f"Spacer {i}" for i in range(25)) + "\nPrice: $31.00"}]}
    )
    ok_far, why_far = runner._proven(far_tab, {"table": {"names": ["Product", "Price"], "rows": [["Kettle", "$31.00"]], "want": 1}})
    assert not ok_far

    # allow_peek=False (action expect postcondition) MUST NOT pass using a previously peeked page
    ok_no_peek, _ = runner._proven(fake_tab, {"answer": "$31.00", "evidence": "Price: $31.00"}, allow_peek=False)
    assert not ok_no_peek

    # Genuine per-page rows succeed with per-page provenance
    data_ok = {"table": {"names": ["Product", "Price"], "rows": [["Kettle", "$31.00"], ["Toaster", "$24.00"]], "want": 2}}
    ok, why = runner._proven(fake_tab, data_ok)
    assert ok and not why
    assert [u for u, _ in data_ok["_peek_sources"]] == ["https://example.test/p/kettle", "https://example.test/p/toaster"]

    # more / pick on peeked tables MUST be rejected rather than silently skipped
    ok_more, why_more = runner._proven(fake_tab, {"table": {"names": ["Product", "Price"], "rows": [["Kettle", "$31.00"]], "more": "Next", "want": 0}})
    assert not ok_more and "more and pick" in why_more

    # Scalar peeked answer rejects substring-only evidence and non-verbatim >6 word answer
    ok_sub, why_sub = runner._proven(fake_tab, {"answer": "$31.00", "evidence": "$31.00"})
    assert not ok_sub and "whole line" in why_sub
    ok_long, why_long = runner._proven(fake_tab, {"answer": "one two three four five six seven", "evidence": "Price: $31.00"})
    assert not ok_long and "not in the evidence" in why_long
    ok_exact, why_exact = runner._proven(fake_tab, {"answer": "$31.00", "evidence": "Price: $31.00"})
    assert ok_exact and not why_exact
    eng.close()


def test_peek_resolves_long_urls_via_browser_and_clears_across_live_session_turns(tmp_path, shop, page):  # noqa: F811
    """Peek resolves >100-char hrefs via live DOM e.href and clears stale peeked excerpts between session turns."""
    long_slug = "x" * 130
    page(f"/long/{long_slug}", "<h1>Long Product</h1><p>Code: LONG-99</p>")
    page("/index", f"<h1>Index</h1><p><a href='/long/{long_slug}'>Long Item</a></p>")
    page("/other", "<h1>Other</h1><p>Nothing here</p>")
    url = f"{shop.url}/index"
    turn = 0

    def complete(**kw):
        nonlocal turn
        turn += 1
        prompt = kw["messages"][0]["content"]
        if turn == 1:
            line = next(x for x in prompt.split("\n") if '"Long Item"' in x)
            el_id = line[1:line.index("]")]
            return {"json": {"note": "Peek long link", "then": {"steps": [{"verb": "peek", "el": -1, "value": el_id}], "expect": "", "answer": "", "last": False, "params": []}}, "attempts": 1, "usd": 0.0}
        if turn == 2:
            assert "Code: LONG-99" in prompt
            return {"json": {"note": "Found", "then": {"answer": "LONG-99", "evidence": "Code: LONG-99", "params": []}}, "attempts": 1, "usd": 0.0}
        # Turn 3 (follow-up task in LiveActionSession): stale peeked page MUST NOT leak into prompt!
        assert "PEEKED PAGES" not in prompt and "Long Product" not in prompt
        return {"json": {"note": "Done", "then": {"answer": "Index", "evidence": "Index", "params": []}}, "attempts": 1, "usd": 0.0}

    eng = _eng(tmp_path, complete)
    sess = eng.session(url)
    try:
        r1 = sess.act("What is the code of Long Item?", fallback=False)
        assert r1.ok and r1.answer == "LONG-99"
        assert long_slug in r1.evidence[0].url
        r2 = sess.act("What is the heading of this page?", fallback=False)
        assert r2.ok and r2.answer == "Index"
        assert sess.tab.peeked == []
    finally:
        sess.close()
        eng.close()


def test_parallel_hard_stop_preserves_trace_and_acting_params_ignores_unused_keep(tmp_path, shop, page):  # noqa: F811
    """Parallel approval/frozen stops preserve failing trace steps (no IndexError); unused keep before fixed goto is not an acting param."""
    from compass.actions import Trace, acting_params
    from compass.act_runner import ActionRunner
    from atlas.compass.pageweb import NeedsApproval, Web

    # acting_params negative test: unused keep (not referenced in answer cells) before fixed detail goto must NOT preserve {a}
    unused_keep_skill = {
        "start_url": "https://example.test/goods",
        "params": ["a"],
        "steps": [
            {"verb": "click", "target": {"role": "link", "name": "{a}"}},
            {"verb": "keep", "value": "note", "fact": {"kind": "pattern", "pre": "Price: ", "post": ""}},
            {"verb": "goto", "value": "https://example.test/fixed-item-42", "one_thing": True},
        ],
        "answer": {"kind": "pattern", "pre": "Status: ", "post": ""},
    }
    assert "a" not in acting_params(unused_keep_skill)

    # Parallel approval hard-stop preserves trace steps & global failed_at without IndexError
    page("/p1", "<h1>P1</h1><p>Price: $10</p>")
    page("/p2", "<h1>P2</h1><p>Price: $20</p>")
    skill = {
        "skill_id": "s1", "summary": "compare {a} and {b}", "start_url": f"{shop.url}/p1",
        "steps": [
            {"verb": "click", "target": {"role": "link", "name": "View"}, "after": {"url": "/p1-view"}},
            {"verb": "keep", "value": "a", "fact": {"kind": "pattern", "pre": "Price: ", "post": ""}},
            {"verb": "goto", "value": f"{shop.url}/p2", "after": {"url": "/p2"}},
            {"verb": "click", "target": {"role": "link", "name": "Other"}, "after": {"url": "/p2-other"}},
        ],
        "answer": {"kind": "several", "names": ["x"], "cells": [[{"kept": 0}]]},
    }
    eng = _eng(tmp_path, lambda **kw: {"json": {}, "attempts": 1, "usd": 0.0})
    runner = ActionRunner(eng)
    legs = split_parallel_legs(skill, {"a": "P1", "b": "P2"})
    assert legs is not None
    web = Web(f"test {shop.url}", commit_approved=False, deadline=time.monotonic() + 30.0, fresh=True)
    trace = Trace(mode="replay", site="127.0.0.1", start_url=f"{shop.url}/p1", planned_steps=4)

    def boom_step(*args, **kwargs):
        raise NeedsApproval("needs yes to buy")

    try:
        with patch("compass.act_runner.run_step", side_effect=boom_step):
            res = runner._replay_parallel_legs(web, skill, {"a": "P1", "b": "P2"}, trace, legs,
                                               by_position=False, exact=False, pick=None, begin="", headed=False)
        assert res is not None
        tab_out, ok_out, why_out, hard_stop = res
        assert tab_out is None and not ok_out and why_out == "approval" and hard_stop
        assert trace.steps and trace.steps[-1].get("error")  # never empty -> no IndexError in caller!
        assert trace.failed_at in (0, 3)
        assert web._sends_nothing is False  # Web state restored when final_tab is None!
    finally:
        web.close()
        eng.close()

    # Hash-fragment SPA links must be rejected by peek (Web.get strips fragments)
    page("/spa", "<h1>SPA</h1><a href='/spa#/item/1'>Item 1</a>")
    spa_url = f"{shop.url}/spa"
    spa_calls = 0

    def spa_complete(**kw):
        nonlocal spa_calls
        spa_calls += 1
        prompt = kw["messages"][0]["content"]
        if spa_calls == 1:
            line = next(x for x in prompt.split("\n") if '"Item 1"' in x)
            el_id = line[1:line.index("]")]
            return {"json": {"note": "Try hash link", "then": {"steps": [{"verb": "peek", "el": -1, "value": el_id}], "expect": "", "answer": "", "last": False, "params": []}}, "attempts": 1, "usd": 0.0}
        assert "hash fragment" in prompt
        return {"json": {"note": "Rejected", "then": {"impossible": "hash link"}}, "attempts": 1, "usd": 0.0}

    eng2 = _eng(tmp_path / "spa", spa_complete)
    r_spa = eng2.act(f"On {spa_url} peek Item 1", spa_url, fallback=False)
    assert not r_spa.ok and spa_calls == 2
    eng2.close()


def test_render_peeked_strips_shared_chrome_and_shows_all_retained_pages():
    """Shared site nav chrome is stripped for display only; all 8+ peeked pages keep product titles, numbers, and task facts."""
    from compass.act_runner import _render_peeked
    from compass.actions import task_words

    nav_lines = [f"Navigation Category Menu Item {chr(65 + (i % 26))} Section" for i in range(60)]
    nav_block = "\n".join(nav_lines)
    footer_block = "\n".join([f"Footer Policy Information Link {chr(65 + (i % 26))}" for i in range(25)])
    live_text = nav_block + "\nCatalog\n" + "\n".join(f"Variety {chr(65 + i)}" for i in range(8)) + "\n" + footer_block
    days_list = [95, 92, 85, 85, 90, 88, 84, 80]
    peeked = [
        {
            "el": str(10 + i),
            "name": f"Variety {chr(65 + i)}",
            "url": f"https://example.test/v/{i}",
            "title": f"Variety {chr(65 + i)}",
            "text": f"{nav_block}\nVariety {chr(65 + i)}\nRich nutty flavor.\nDays to maturity: {d} days\n{footer_block}",
        }
        for i, d in enumerate(days_list)
    ]
    originals = [p["text"] for p in peeked]
    rendered = _render_peeked(peeked, task_words("shortest days to maturity among varieties"), live_text)

    # All 8 pages rendered (never drops pages 5..8), including shared 85-day lines and the final 80-day winner
    for i, d in enumerate(days_list):
        assert f"Variety {chr(65 + i)}" in rendered
        assert f"Days to maturity: {d} days" in rendered
    # Shared nav & footer chrome stripped from prompt display
    assert "Navigation Category Menu Item A Section" not in rendered
    assert "Footer Policy Information Link A" not in rendered
    # Stored proof texts are NEVER mutated
    assert [p["text"] for p in peeked] == originals

    # Interior repeated factual lines MUST NEVER be stripped (only edge header/footer chrome)
    plans = [
        {
            "el": "1",
            "name": "Plan A",
            "url": "https://example.test/plan-a",
            "title": "Plan A",
            "text": "Header Nav A\nHeader Nav B\nHeader Nav C\nPlan A\nMonthly fee\nNone\nInstallation\nOne-time charge\n$49\nFooter X\nFooter Y\nFooter Z",
        },
        {
            "el": "2",
            "name": "Plan B",
            "url": "https://example.test/plan-b",
            "title": "Plan B",
            "text": "Header Nav A\nHeader Nav B\nHeader Nav C\nPlan B\nMonthly fee\nNone\nInstallation\nOne-time charge\n$79\nFooter X\nFooter Y\nFooter Z",
        },
    ]
    live_plans = "Header Nav A\nHeader Nav B\nHeader Nav C\nPlan A\nPlan B\nFooter X\nFooter Y\nFooter Z"
    plan_out = _render_peeked(plans, task_words("what is the monthly fee"), live_plans)
    assert "Monthly fee\nNone\nInstallation\nOne-time charge\n$49" in plan_out
    assert "Monthly fee\nNone\nInstallation\nOne-time charge\n$79" in plan_out
    assert "Header Nav A" not in plan_out and "Footer X" not in plan_out

    # Strict 10,000-char budget enforcement even with 12 pages having 1,000-char URLs and long lines
    from compass.act_runner import PEEK_PROMPT_CHARS
    long_pages = [
        {
            "el": str(i),
            "name": f"Item {i}",
            "url": f"https://example.test/item/{i}/" + ("q" * 1000),
            "title": f"Item {i}",
            "text": f"Item {i}\n" + ("\n".join(f"Paragraph {k} " + ("word " * 90) for k in range(15))) + f"\nPrice: ${10 + i}.00",
        }
        for i in range(12)
    ]
    bounded = _render_peeked(long_pages, task_words("find the lowest price among items"), "")
    assert len(bounded) <= PEEK_PROMPT_CHARS
    for i in range(12):
        assert f"Price: ${10 + i}.00" in bounded

    # Long 400-char first line ending with "Price: $19" is preserved intact even when a later line matches "Price policy"
    long_first = ("Summary detail " * 25) + "Price: $19"
    assert len(long_first) > 350
    long_head_pages = [
        {
            "el": "1",
            "name": "Widget",
            "url": "https://example.test/widget",
            "title": "Widget",
            "text": long_first + "\n" + ("\n".join(f"Filler detail line {k} with extra text" for k in range(80))) + "\nPrice policy applies to orders.",
        }
    ]
    head_out = _render_peeked(long_head_pages, task_words("what is the price of Widget"), "")
    assert "Price: $19" in head_out

    # Shared factual suffixes (Availability / In stock vs Sold out) MUST NOT be stripped even when present in live catalog filters
    avail_pages = [
        {"el": str(i), "name": f"Prod {i}", "url": f"https://example.test/p/{i}", "title": f"Prod {i}",
         "text": f"Nav 1\nNav 2\nNav 3\nProd {i}\nAvailability\n{'In stock' if i < 2 else 'Sold out'}\nFooter 1\nFooter 2\nFooter 3"}
        for i in range(4)
    ]
    live_avail = "Nav 1\nNav 2\nNav 3\nFilter: Availability\nIn stock\nSold out\nFooter 1\nFooter 2\nFooter 3"
    avail_out = _render_peeked(avail_pages, task_words("check product availability and stock status"), live_avail)
    assert avail_out.count("In stock") == 2 and avail_out.count("Sold out") == 2
    assert "Footer 1" not in avail_out

    # Identical factual suffix on ALL pages ("Availability\nSold out\nFooter 1..3") still preserves "Sold out"
    all_sold = [
        {"el": str(i), "name": f"Prod {i}", "url": f"https://example.test/p/{i}", "title": f"Prod {i}",
         "text": f"Nav 1\nNav 2\nNav 3\nProd {i}\nAvailability\nSold out\nFooter 1\nFooter 2\nFooter 3"}
        for i in range(4)
    ]
    sold_out = _render_peeked(all_sold, task_words("check product availability"), live_avail)
    assert sold_out.count("Sold out") == 4 and "Footer 1" not in sold_out

    # Single-page suffix also preserves the value line immediately after a bare protected heading ("Availability\nSold out")
    single_live = "Nav A\nNav B\nNav C\nFilter: Availability\nSold out\nFooter A\nFooter B\nFooter C"
    single_page = [{"el": "0", "name": "Widget", "url": "https://example.test/p/0", "title": "Widget",
                    "text": "Nav A\nNav B\nNav C\nWidget\nAvailability\nSold out\nFooter A\nFooter B\nFooter C"}]
    single_sold = _render_peeked(single_page, task_words("check product availability"), single_live)
    assert "Sold out" in single_sold and "Footer A" not in single_sold

    # Oversized first line (> body_budget across 12 pages) preserves 3-letter task matches ("Fee: $19") as well as 4+ letter matches
    oversized = ("Summary detail " * 25) + "Fee: $19" + (" more" * 100)
    twelve_oversized = [
        {"el": str(i), "name": f"W{i}", "url": f"https://example.test/w/{i}", "title": f"W{i}",
         "text": (oversized if i == 0 else f"W{i}\nFee: ${20 + i}") + "\nFee policy applies."}
        for i in range(12)
    ]
    over_out = _render_peeked(twelve_oversized, task_words("what is the fee"), "")
    assert len(over_out) <= PEEK_PROMPT_CHARS
    assert "Fee: $19" in over_out

    # Over-budget scored line (>2400 chars) starting with "Feedback" does NOT false-match 3-letter "fee" and centers on "Fee: $19"
    huge_scored = "Widget\nFeedback summary: " + ("extended description prose " * 110) + "Fee: $19" + (" trailing notes" * 20)
    assert len(huge_scored) > 2600
    scored_out = _render_peeked(
        [{"el": "1", "name": "Widget", "url": "https://example.test/w", "title": "Widget", "text": huge_scored}],
        task_words("what is the fee for Widget"),
        "",
    )
    assert "Fee: $19" in scored_out

    # Tooltip-separated numeric spec value ("Days To Maturity" -> 445-char tooltip -> "×" -> "80 days") exceeds budget and beats shared boilerplate
    tooltip = "Average number of days from seeding date to harvest, within a specific crop group. " * 5
    shared_guide = "Bush to short-vine habits generally require 6ft between-row spacing and lots of space for varieties."
    extra_filler = "\n".join(f"Shared growing guidance paragraph {k} " + ("detail " * 15) for k in range(12))
    tooltip_pages = [
        {
            "el": str(i),
            "name": f"Squash {i}",
            "url": f"https://example.test/sq/{i}",
            "title": f"Squash {i}",
            "text": (
                f"Skip to main\nNew for 2027\nSign In\n0\nSquash {i}\nQuick Facts\nDays To Maturity\n"
                f"{tooltip}\n×\n{90 - i * 2} days\n{shared_guide}\n{extra_filler}\n"
                "Winter Squash Varieties Comparison Chart PDF\nFooter A\nFooter B\nFooter C"
            ),
        }
        for i in range(9)
    ]
    live_sq = "Skip to main\nNew for 2027\nSign In\n0\nFooter A\nFooter B\nFooter C"
    sq_out = _render_peeked(tooltip_pages, task_words("shortest days to maturity among squash varieties"), live_sq)
    assert len(sq_out) <= PEEK_PROMPT_CHARS
    assert "…(further down)" in sq_out  # confirms scoring path ran (each page exceeded per_page budget)
    assert "New for 2027" not in sq_out and "Footer A" not in sq_out
    for i in range(9):
        assert f"{90 - i * 2} days" in sq_out


def test_peek_many_boilerplate_pages_answers_in_two_turns(tmp_path, shop, page):  # noqa: F811
    """Peeking 8 boilerplate-heavy pages in one parallel burst surfaces the 8th page's fact without truncation or re-peeking."""
    nav_html = "<nav>" + "".join(f"<p>Catalog Navigation Department {chr(65 + (i % 26))} Link</p>" for i in range(45)) + "</nav>"
    varieties = [("Alpha", 95), ("Beta", 92), ("Gamma", 85), ("Delta", 85), ("Epsilon", 90), ("Zeta", 88), ("Eta", 84), ("Theta", 80)]
    links = []
    for slug, (name, days) in enumerate(varieties):
        page(f"/sq/{slug}", f"{nav_html}<main><h1>{name}</h1><p>Hybrid acorn squash.</p><p>Days to maturity: {days} days</p></main>")
        links.append(f"<a href='/sq/{slug}'>{name}</a>")
    page("/sq", f"{nav_html}<h1>Acorn Squash</h1>" + "".join(f"<p>{lk}</p>" for lk in links))
    url = f"{shop.url}/sq"
    turns = 0

    def complete(**kw):
        nonlocal turns
        turns += 1
        prompt = kw["messages"][0]["content"]
        if turns == 1:
            ids = []
            for name, _ in varieties:
                line = next(x for x in prompt.split("\n") if f'"{name}"' in x)
                ids.append(line[1:line.index("]")])
            return {"json": {"note": "Peek all 8 varieties", "then": {"steps": [{"verb": "peek", "el": -1, "value": ",".join(ids)}], "expect": "", "answer": "", "last": False, "params": []}}, "attempts": 1, "usd": 0.0}
        # Turn 2: ALL 8 varieties including Theta (80 days) are cleanly visible without nav chrome truncation
        for name, days in varieties:
            assert name in prompt and f"Days to maturity: {days} days" in prompt
        return {"json": {"note": "Theta is earliest", "then": {"answer": "80 days", "evidence": "Days to maturity: 80 days", "params": []}}, "attempts": 1, "usd": 0.0}

    eng = _eng(tmp_path, complete)
    res = eng.act("What is the shortest days to maturity among the Acorn Squash varieties?", url, fallback=False)
    assert res.ok and res.answer == "80 days" and turns == 2
    assert res.evidence and "/sq/7" in res.evidence[0].url
    eng.close()


def test_twelve_long_pages_each_show_the_step_the_task_names_first():
    """A menu with words of the task before every page, and many steps of one kind: "first reading" is the one asked for."""
    from compass.act_runner import _render_peeked
    from compass.actions import task_words

    menu = ["Skip to main content", "Parliament of Canada", "Visit Parliament", "Search bills", "Overview of bills", "Legislation at a glance", "Help", "Historical information"]
    steps = ("First", "Second", "Third")
    pages = [{"el": n, "name": f"S-{n}", "title": "", "url": f"https://x.test/bill/s-{n}", "text": "\n".join([
        *menu, f"S-{n}, 41st Parliament, 2nd session", f"An Act about matter {n}", f"This bill received royal assent on June {n}, 2015",
        *(x for house in ("Senate", "House of Commons") for i, step in enumerate(steps) for x in (
            f"{step} reading", "End of stage activities", f"{'Introduction and first' if (house, i) == ('Senate', 0) else step} reading, Monday, May {n}, 201{3 + i}", "Chamber sittings",
            *(f"Sitting {n}{i}{k}, Wednesday, May {k + 1}, 2014, debates of the {house}" for k in range(9)))) ])} for n in range(1, 13)]
    out = _render_peeked(pages, task_words("which senate public bill of the 41st Parliament took longest from first reading in the Senate to royal assent?"), "")
    for block in out.split("\n\n[")[1:]:
        assert "Introduction and first reading, Monday" in block and "received royal assent on June" in block and "Skip to main content" not in block, block
