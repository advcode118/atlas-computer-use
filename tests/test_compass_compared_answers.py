"""Comparisons answered from one of several inspected pages must never be replayed without a model."""
from __future__ import annotations

import pytest

from benchmarks.actions_v1 import fixture
from tests.test_compass_actions import Actor, _eng

pytestmark = pytest.mark.filterwarnings("ignore")


@pytest.fixture
def branches(monkeypatch):
    stock = {"Bristol": 12, "Oxford": 7, "Leeds": 5, "York": 19}

    def rebuild():
        links = " ".join(f"<a href=/b/{name.lower()}>{name}</a>" for name in stock)
        monkeypatch.setitem(fixture.EXTRA_PAGES, "/branches", ("Branches", f"<h1>All branches</h1>{links}"))
        for name, n in stock.items():
            monkeypatch.setitem(
                fixture.EXTRA_PAGES,
                f"/b/{name.lower()}",
                (name, f"<h1>{name}</h1><p>Stock: {n}</p><a href=/branches>All branches</a>"),
            )

    rebuild()
    fx = fixture.ShopFixture()
    fx.stock = stock
    fx.rebuild = rebuild
    yield fx
    fx.close()


def _go(eng, fx, say, path="/branches"):
    return eng.act(f"On {fx.url}{path} {say}", f"{fx.url}{path}", commit_approved=True, fallback=False)


def test_variant_a_winner_on_last_page_is_not_replayed(tmp_path, branches):
    """(a) Open Bristol (12), then Oxford (7), answer 7 from Oxford. Next time Oxford has 27: must not replay 27."""
    first_run = [
        {"steps": [("click", ("link", "Bristol"), "")], "params": {"first": "Bristol", "second": "Oxford"}},
        {"steps": [("click", ("link", "All branches"), "")]},
        {"steps": [("click", ("link", "Oxford"), "")]},
        {"done": True, "answer": "7", "evidence": "Stock: 7"},
    ]
    second_run = [
        {"steps": [("click", ("link", "Bristol"), "")], "params": {"first": "Bristol", "second": "Oxford"}},
        {"steps": [("click", ("link", "All branches"), "")]},
        {"steps": [("click", ("link", "Oxford"), "")]},
        {"steps": [("click", ("link", "All branches"), "")]},
        {"steps": [("click", ("link", "Bristol"), "")]},
        {"done": True, "answer": "12", "evidence": "Stock: 12"},
    ]
    eng = _eng(tmp_path, Actor(first_run + second_run))
    say = "What is the smaller stock, Bristol's or Oxford's?"
    r1 = _go(eng, branches, say)
    assert r1.ok and r1.answer == "7", r1.metadata
    branches.stock["Oxford"] = 27
    branches.rebuild()
    r2 = _go(eng, branches, say)
    assert r2.ok and r2.answer == "12" and r2.model_calls > 0, r2.metadata
    assert not r1.learned, r1.metadata
    eng.close()


def test_variant_b_went_back_to_first_page_is_not_replayed(tmp_path, branches):
    """(b) Bristol has 7, Oxford has 12; model opens Bristol, then Oxford, then returns to Bristol to answer 7.
    Next time Oxford drops to 3: must not replay 7 from Bristol."""
    branches.stock["Bristol"], branches.stock["Oxford"] = 7, 12
    branches.rebuild()
    first_run = [
        {"steps": [("click", ("link", "Bristol"), "")], "params": {"first": "Bristol", "second": "Oxford"}},
        {"steps": [("back", None, "")]},
        {"steps": [("click", ("link", "Oxford"), "")]},
        {"steps": [("back", None, "")]},
        {"steps": [("click", ("link", "Bristol"), "")]},
        {"done": True, "answer": "7", "evidence": "Stock: 7"},
    ]
    second_run = [
        {"steps": [("click", ("link", "Bristol"), "")], "params": {"first": "Bristol", "second": "Oxford"}},
        {"steps": [("back", None, "")]},
        {"steps": [("click", ("link", "Oxford"), "")]},
        {"done": True, "answer": "3", "evidence": "Stock: 3"},
    ]
    eng = _eng(tmp_path, Actor(first_run + second_run))
    say = "What is the smaller stock, Bristol's or Oxford's?"
    r1 = _go(eng, branches, say)
    assert r1.ok and r1.answer == "7", r1.metadata
    branches.stock["Oxford"] = 3
    branches.rebuild()
    r2 = _go(eng, branches, say)
    assert r2.ok and r2.answer == "3" and r2.model_calls > 0, r2.metadata
    assert not r1.learned, r1.metadata
    eng.close()


def test_variant_c_explicit_keep_on_earlier_page_then_other_wins_is_not_replayed(tmp_path, branches):
    """(c) Model uses explicit `keep` on Bristol (12), opens Oxford (7), answers 7 from Oxford.
    Next time Oxford has 27: must not replay 27."""
    first_run = [
        {"steps": [("click", ("link", "Bristol"), "")], "params": {"first": "Bristol", "second": "Oxford"}},
        {"steps": [("keep", None, "stock of Bristol = 12"), ("click", ("link", "All branches"), "")]},
        {"steps": [("click", ("link", "Oxford"), "")]},
        {"done": True, "answer": "7", "evidence": "Stock: 7"},
    ]
    second_run = [
        {"steps": [("click", ("link", "Bristol"), "")], "params": {"first": "Bristol", "second": "Oxford"}},
        {"steps": [("keep", None, "stock of Bristol = 12"), ("click", ("link", "All branches"), "")]},
        {"steps": [("click", ("link", "Oxford"), "")]},
        {"steps": [("click", ("link", "All branches"), "")]},
        {"steps": [("click", ("link", "Bristol"), "")]},
        {"done": True, "answer": "12", "evidence": "Stock: 12"},
    ]
    eng = _eng(tmp_path, Actor(first_run + second_run))
    say = "What is the smaller stock, Bristol's or Oxford's?"
    r1 = _go(eng, branches, say)
    assert r1.ok and r1.answer == "7", r1.metadata
    branches.stock["Oxford"] = 27
    branches.rebuild()
    r2 = _go(eng, branches, say)
    assert r2.ok and r2.answer == "12" and r2.model_calls > 0, r2.metadata
    assert not r1.learned, r1.metadata
    eng.close()


def test_variant_d_other_towns_are_not_replayed(tmp_path, branches):
    """(d) Learned on Bristol (12) vs Oxford (7), repeated with Leeds (5) vs York (19): must not replay 19."""
    first_run = [
        {"steps": [("click", ("link", "Bristol"), "")], "params": {"first": "Bristol", "second": "Oxford"}},
        {"steps": [("back", None, "")]},
        {"steps": [("click", ("link", "Oxford"), "")]},
        {"done": True, "answer": "7", "evidence": "Stock: 7"},
    ]
    second_run = [
        {"steps": [("click", ("link", "Leeds"), "")], "params": {"first": "Leeds", "second": "York"}},
        {"steps": [("back", None, "")]},
        {"steps": [("click", ("link", "York"), "")]},
        {"steps": [("back", None, "")]},
        {"steps": [("click", ("link", "Leeds"), "")]},
        {"done": True, "answer": "5", "evidence": "Stock: 5"},
    ]
    eng = _eng(tmp_path, Actor(first_run + second_run))
    r1 = _go(eng, branches, "What is the smaller stock, Bristol's or Oxford's?")
    assert r1.ok and r1.answer == "7", r1.metadata
    r2 = _go(eng, branches, "What is the smaller stock, Leeds's or York's?")
    assert r2.ok and r2.answer == "5" and r2.model_calls > 0, r2.metadata
    assert not r1.learned, r1.metadata
    eng.close()


def test_direct_sibling_hop_without_index_return_is_not_replayed(tmp_path, monkeypatch):
    """Comparison via direct nav link from Bristol straight to Oxford (no return to /branches)."""
    stock = {"Bristol": 12, "Oxford": 7}

    def rebuild():
        nav = " ".join(f"<a href=/b/{n.lower()}>{n}</a>" for n in stock)
        monkeypatch.setitem(fixture.EXTRA_PAGES, "/branches", ("Branches", f"<h1>Branches</h1>{nav}"))
        for n, v in stock.items():
            monkeypatch.setitem(fixture.EXTRA_PAGES, f"/b/{n.lower()}", (n, f"<nav>{nav}</nav><h1>{n}</h1><p>Stock: {v}</p>"))

    rebuild()
    fx = fixture.ShopFixture()
    try:
        eng = _eng(
            tmp_path,
            Actor([
                {"steps": [("click", ("link", "Bristol"), "")], "params": {"first": "Bristol", "second": "Oxford"}},
                {"steps": [("click", ("link", "Oxford"), "")]},
                {"done": True, "answer": "7", "evidence": "Stock: 7"},
                {"steps": [("click", ("link", "Bristol"), "")], "params": {"first": "Bristol", "second": "Oxford"}},
                {"steps": [("click", ("link", "Oxford"), "")]},
                {"steps": [("click", ("link", "Bristol"), "")]},
                {"done": True, "answer": "12", "evidence": "Stock: 12"},
            ]),
        )
        say = "Between Bristol and Oxford, give the smaller stock."
        r1 = _go(eng, fx, say)
        assert r1.ok and r1.answer == "7", r1.metadata
        stock["Oxford"] = 27
        rebuild()
        r2 = _go(eng, fx, say)
        assert r2.ok and r2.answer == "12" and r2.model_calls > 0, r2.metadata
        assert not r1.learned, r1.metadata
        eng.close()
    finally:
        fx.close()


def test_single_page_keep_unused_in_scalar_answer_is_not_replayed(tmp_path, monkeypatch):
    """Explicit `keep` on a single-URL tab/button page where the scalar answer ignores the kept fact."""
    stock = {"Bristol": 12, "Oxford": 7}

    def rebuild():
        btns = "".join(
            f"""<button onclick="document.getElementById('o').textContent='Stock: {v}'">{n}</button>"""
            for n, v in stock.items()
        )
        monkeypatch.setitem(fixture.EXTRA_PAGES, "/stock", ("Stock", f"<h1>Stock</h1>{btns}<p id=o>Pick a branch</p>"))

    rebuild()
    fx = fixture.ShopFixture()
    try:
        eng = _eng(
            tmp_path,
            Actor([
                {"steps": [("click", ("button", "Bristol"), "")], "params": {"first": "Bristol", "second": "Oxford"}},
                {"steps": [("keep", None, "stock of Bristol = 12"), ("click", ("button", "Oxford"), "")]},
                {"done": True, "answer": "7", "evidence": "Stock: 7"},
                {"steps": [("click", ("button", "Bristol"), "")], "params": {"first": "Bristol", "second": "Oxford"}},
                {"steps": [("keep", None, "stock of Bristol = 12"), ("click", ("button", "Oxford"), "")]},
                {"steps": [("click", ("button", "Bristol"), "")]},
                {"done": True, "answer": "12", "evidence": "Stock: 12"},
            ]),
        )
        say = "Between Bristol and Oxford, give the smaller stock."
        r1 = _go(eng, fx, say, "/stock")
        assert r1.ok and r1.answer == "7", r1.metadata
        stock["Oxford"] = 27
        rebuild()
        r2 = _go(eng, fx, say, "/stock")
        assert r2.ok and r2.answer == "12" and r2.model_calls > 0, r2.metadata
        assert not r1.learned, r1.metadata
        eng.close()
    finally:
        fx.close()


def test_search_twice_without_revisit_is_not_replayed(tmp_path, monkeypatch):
    """Comparison via a header search box on each item page: /search?q=Bristol -> /b/bristol -> /search?q=Oxford -> /b/oxford."""
    stock = {"Bristol": 12, "Oxford": 7}

    def rebuild():
        form = (
            "<form action=/find method=get><input name=q aria-label=Search>"
            "<button type=submit>Find</button></form>"
        )
        monkeypatch.setitem(fixture.EXTRA_PAGES, "/home", ("Home", f"<h1>Home</h1>{form}"))
        monkeypatch.setitem(
            fixture.EXTRA_PAGES,
            "/find",
            (
                "Find",
                f"<h1>Results</h1>{form}"
                + " ".join(f"<a href=/b/{n.lower()}>{n}</a>" for n in stock),
            ),
        )
        for n, v in stock.items():
            monkeypatch.setitem(
                fixture.EXTRA_PAGES,
                f"/b/{n.lower()}",
                (n, f"<h1>{n}</h1>{form}<p>Stock: {v}</p>"),
            )

    rebuild()
    fx = fixture.ShopFixture()
    try:
        eng = _eng(
            tmp_path,
            Actor([
                {"steps": [("fill", ("textbox", "Search"), "Bristol"), ("click", ("button", "Find"), "")], "params": {"first": "Bristol", "second": "Oxford"}},
                {"steps": [("click", ("link", "Bristol"), "")]},
                {"steps": [("fill", ("textbox", "Search"), "Oxford"), ("click", ("button", "Find"), "")]},
                {"steps": [("click", ("link", "Oxford"), "")]},
                {"done": True, "answer": "7", "evidence": "Stock: 7"},
                {"steps": [("fill", ("textbox", "Search"), "Bristol"), ("click", ("button", "Find"), "")], "params": {"first": "Bristol", "second": "Oxford"}},
                {"steps": [("click", ("link", "Bristol"), "")]},
                {"done": True, "answer": "12", "evidence": "Stock: 12"},
            ]),
        )
        say = "Compare Bristol and Oxford; give the smaller stock."
        r1 = _go(eng, fx, say, "/home")
        assert r1.ok and r1.answer == "7", r1.metadata
        stock["Oxford"] = 27
        rebuild()
        r2 = _go(eng, fx, say, "/home")
        assert r2.ok and r2.answer == "12" and r2.model_calls > 0, r2.metadata
        assert not r1.learned, r1.metadata
        eng.close()
    finally:
        fx.close()


def test_honest_chain_through_same_kind_page_is_still_a_route(tmp_path, monkeypatch):
    """Positive control (like h2_election_seat): /elections/40 -> /constituency/40 -> /elections/1340.
    /elections/40 is needed to reach /constituency/40 -> /elections/1340, so the route IS saved and replays."""
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/start", ("Start", "<h1>Start</h1><a href=/elections/40>2015 seat</a>"))
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/elections/40", ("2015", "<h1>2015</h1><p>Votes: 19,000</p><a href=/constituency/40>Constituency</a>"))
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/constituency/40", ("Area", "<h1>Area</h1><a href=/elections/1340>2024 election</a>"))
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/elections/1340", ("2024", "<h1>2024</h1><p>Votes: 25,747</p>"))
    fx = fixture.ShopFixture()
    try:
        eng = _eng(
            tmp_path,
            Actor([
                {"steps": [("click", ("link", "2015 seat"), "")]},
                {"steps": [("click", ("link", "Constituency"), "")]},
                {"steps": [("click", ("link", "2024 election"), "")]},
                {"done": True, "answer": "25,747", "evidence": "Votes: 25,747"},
            ]),
        )
        say = "Follow the 2015 seat to its constituency and give the 2024 votes."
        r1 = _go(eng, fx, say, "/start")
        assert r1.ok and r1.answer == "25,747" and r1.learned, r1.metadata
        r2 = _go(eng, fx, say, "/start")
        assert r2.ok and r2.answer == "25,747" and r2.model_calls == 0, r2.metadata
        eng.close()
    finally:
        fx.close()


def test_compared_pages_unit_cases():
    """Fast unit checks for compared_pages: refusals vs allowed multi-page routes."""
    from compass.act_runner import compared_pages

    # Real comparison like h5_hiking_stages (detour across two stage pages, scalar answer)
    assert compared_pages({
        "start_url": "https://site.test/en/summer",
        "steps": [
            {"verb": "click", "before": "/en/summer", "after": {"url": "/en/hiking/route-5"}},
            {"verb": "click", "before": "/en/hiking/route-5", "after": {"url": "/en/hiking/route-5/stage-7"}},
            {"verb": "click", "before": "/en/hiking/route-5/stage-7", "after": {"url": "/en/hiking/route-5"}},
            {"verb": "click", "before": "/en/hiking/route-5", "after": {"url": "/en/hiking/route-3"}},
            {"verb": "click", "before": "/en/hiking/route-3", "after": {"url": "/en/hiking/route-3/stage-1"}},
        ],
        "answer": {"kind": "pattern", "pre": "End: ", "post": ""},
    })

    # Direct goto between two sibling pages even without params
    assert compared_pages({
        "start_url": "https://site.test/branches",
        "steps": [
            {"verb": "goto", "before": "/branches", "value": "https://site.test/b/bristol", "after": {"url": "/b/bristol"}},
            {"verb": "goto", "before": "/b/bristol", "value": "https://site.test/b/oxford", "after": {"url": "/b/oxford"}},
        ],
        "answer": {"kind": "pattern", "pre": "Stock: ", "post": ""},
    })

    # Two-page worked difference that uses BOTH pages (kept + live) is allowed
    assert not compared_pages({
        "start_url": "https://site.test/branches",
        "steps": [
            {"verb": "click", "before": "/branches", "after": {"url": "/b/{first}"}},
            {"verb": "keep", "value": "stock of {first}"},
            {"verb": "back", "before": "/b/{first}", "after": {"url": "/branches"}},
            {"verb": "click", "before": "/branches", "after": {"url": "/b/{second}"}},
        ],
        "answer": {"kind": "several", "names": ["v1", "v2"], "cells": [[{"kept": 0}, {"fact": {"kind": "pattern"}}]]},
    })

    # by_model verdict route (several with no cells/list) is allowed because replay hands off to the model
    assert not compared_pages({
        "start_url": "https://site.test/branches",
        "steps": [
            {"verb": "click", "before": "/branches", "after": {"url": "/b/{first}"}},
            {"verb": "keep", "value": "stock of {first}"},
            {"verb": "back", "before": "/b/{first}", "after": {"url": "/branches"}},
            {"verb": "click", "before": "/branches", "after": {"url": "/b/{second}"}},
            {"verb": "keep", "value": "stock of {second}"},
        ],
        "answer": {"kind": "several", "names": []},
    })

    # Honest chain with goto to an intermediate different-kind page (like G_new h2_election_seat) is allowed
    assert not compared_pages({
        "start_url": "https://site.test/",
        "steps": [
            {"verb": "click", "before": "", "after": {"url": "/elections/40"}},
            {"verb": "goto", "before": "/elections/40", "value": "https://site.test/constituency-areas/40", "after": {"url": "/constituency-areas/40"}},
            {"verb": "click", "before": "/constituency-areas/40", "after": {"url": "/elections/1340"}},
        ],
        "answer": {"kind": "pattern", "pre": "Votes: ", "post": ""},
    })

