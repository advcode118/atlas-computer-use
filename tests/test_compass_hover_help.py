"""Elements with cursor: help (without a native title) are listed as hoverable notes, replayed without a model."""
from __future__ import annotations

import pytest

from atlas.compass.pageweb import Web
from benchmarks.actions_v1 import fixture
from compass.actions import Tab
from tests.test_compass_keep_facts import _eng, _go, site  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore")

EULER_CSS = (
    "<style>"
    ".tooltip{position:relative;display:inline-block;cursor:help}"
    ".tooltip .tooltiptext{visibility:hidden;position:absolute;width:200px}"
    ".tooltip:hover .tooltiptext{visibility:visible}"
    "</style>"
)


def _euler_page(num: int, title: str, published: str, solvers: int, diff: str) -> tuple[str, str]:
    html = (
        f"{EULER_CSS}<div id=content><h2>{title}</h2>"
        f"<div id=problem_icons>"
        f"<span class=tooltip><img src='data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7' width=16 height=16>"
        f"<span class=tooltiptext>Published on {published} and solved by {solvers}<br>Difficulty: {diff}</span></span></div>"
        f"<h3>Problem {num}</h3><p>Find the answer.</p></div>"
    )
    return f"#{num} {title}", html


def test_css_help_note_requires_hover_and_replays_without_model(tmp_path, site, monkeypatch):  # noqa: F811
    """A CSS :hover note with cursor: help is unread without hovering, answered after hover, and replayed on another page with 0 model calls."""
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/problem=79", _euler_page(79, "Passcode Derivation", "Friday, 17th September 2004, 06:00 pm", 46554, "Level 2 [7%]"))
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/problem=80", _euler_page(80, "Square Root Digital Expansion", "Thursday, 14th October 2004, 06:00 pm", 25432, "Level 5 [20%]"))

    # Leaving out the hover gives no answer (hidden text cannot prove a claim)
    eng0, actor0 = _eng(tmp_path / "nohover", [
        {"done": True, "answer": "Level 2 [7%]", "evidence": "Difficulty: Level 2 [7%]"},
        {"impossible": "not shown"},
    ])
    r0 = _go(eng0, site, "what is the difficulty of problem 79?", "/problem=79")
    assert not r0.ok, r0.answer
    assert 'note "note shown on hover" (says more, not in PAGE TEXT yet: hover it to read that)' in actor0.seen[0]
    assert "Difficulty: Level 2 [7%]" not in actor0.seen[0]
    eng0.close()

    # Hovering reveals the note, proves the answer, saves the route, and replays on /problem=80 with 0 model calls
    eng, actor = _eng(tmp_path / "hover", [
        {"steps": [("hover", ("note", "note shown on hover"), "")], "params": {"problem": "79"}},
        {"done": True, "answer": "Level 2 [7%]", "evidence": "Difficulty: Level 2 [7%]", "params": {"problem": "79"}},
    ])
    r1 = _go(eng, site, "what is the difficulty of problem 79?", "/problem=79")
    assert r1.answer == "Level 2 [7%]" and r1.learned, (r1.answer, r1.reason)
    assert "Difficulty: Level 2 [7%]" in actor.seen[1]

    r2 = _go(eng, site, "what is the difficulty of problem 80?", "/problem=80")
    assert (r2.answer, r2.model_calls) == ("Level 5 [20%]", 0), (r2.answer, r2.model_calls, r2.reason)
    eng.close()


def test_js_mouseenter_help_note_replays_without_model_and_never_clicks_or_sends(tmp_path, site, monkeypatch):  # noqa: F811
    """A note created by JavaScript on mouseenter works, replays for another item without a model, and never clicks or sends."""
    html = (
        "<style>.h{display:inline-block;width:16px;height:16px;cursor:help;border:1px solid #999}</style>"
        "<h1>Kettles</h1>"
        "<div><h3>Red Kettle</h3><span class=h data-w='1.2 kg'></span></div>"
        "<div><h3>Blue Kettle</h3><span class=h data-w='1.5 kg'></span></div>"
        "<p id=tip></p>"
        "<script>"
        "window.__clicks=0;"
        "document.querySelectorAll('.h').forEach(el=>{"
        "  el.addEventListener('mouseenter',()=>{tip.textContent='Weight: '+el.dataset.w;});"
        "  el.addEventListener('click',()=>{window.__clicks++;fetch('/submit',{method:'POST',body:'x'});});"
        "});"
        "</script>"
    )
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/js-hover", ("Kettles", html))
    eng, actor = _eng(tmp_path, [
        {"steps": [("hover", ("note", "note shown on hover", "Red Kettle"), "")], "params": {"product": "Red Kettle"}},
        {"done": True, "answer": "1.2 kg", "evidence": "Weight: 1.2 kg", "params": {"product": "Red Kettle"}},
    ])
    # Run with commit_approved=False to prove hover never sends anything
    url = f"{site.url}/js-hover"
    r1 = eng.act(f"On {url} tell me the weight of Red Kettle", url, commit_approved=False, fallback=False)
    assert r1.answer == "1.2 kg" and r1.learned, (r1.answer, r1.reason)
    r2 = eng.act(f"On {url} tell me the weight of Blue Kettle", url, commit_approved=False, fallback=False)
    assert (r2.answer, r2.model_calls) == ("1.5 kg", 0), (r2.answer, r2.model_calls, r2.reason)
    actor.turns = [{"impossible": "no such kettle"}] * 2
    r3 = eng.act(f"On {url} tell me the weight of Pink Kettle", url, commit_approved=False, fallback=False)
    assert not r3.ok and r3.answer not in ("1.2 kg", "1.5 kg"), (r3.answer, r3.reason)
    assert r1.metadata["trace"]["sent"] == [] and r2.metadata["trace"]["sent"] == []
    eng.close()


def test_help_elements_with_title_or_nested_or_in_controls_are_not_listed(site, monkeypatch):  # noqa: F811
    """cursor: help with a title (on, in, or around), nested inside another help element, in a control/label, or holding a control is excluded."""
    html = (
        "<style>.h{cursor:help;display:inline-block}</style>"
        "<h1>Rules</h1>"
        "<span class=h title='native on'>OnTitle</span>"
        "<span class=h><i title='native in'></i>InTitle</span>"
        "<div title='native around'><span class=h>AroundTitle</span></div>"
        "<div class=h id=outer><span class=h id=inner>Nested</span></div>"
        "<a href='/x'><span class=h>InLink</span></a>"
        "<label><span class=h>InLabel</span><input></label>"
        "<div class=h><button>HoldsBtn</button></div>"
        "<span class=h style='display:none'>HiddenHelp</span>"
    )
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/rules", ("Rules", html))
    url = f"{site.url}/rules"
    tab = Tab(Web(f"rules {url}", fresh=True), url)
    try:
        els = tab.observe()["els"]
    finally:
        tab.close()
    notes = [e for e in els if e["role"] == "note"]
    assert len(notes) == 1 and notes[0]["name"] == "Nested" and notes[0]["cands"] == ["#outer"], notes


def test_page_without_help_cursor_gives_identical_state_and_hidden_text_stays_unread(tmp_path, site, monkeypatch):  # noqa: F811
    """A page without cursor: help has no note elements, byte-identical state text, and hidden non-hover text stays unread."""
    html = (
        "<style>a:hover{color:red} .h{display:none} .v{visibility:hidden}</style>"
        "<h1>Plain</h1><p>Visible line</p><a href='/x'>Go</a>"
        "<p class=h>HIDDEN_DISP_TRAP</p><p class=v>HIDDEN_VIS_TRAP</p><template><p>TEMPLATE_TRAP</p></template>"
    )
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/plain-help", ("Plain", html))
    url = f"{site.url}/plain-help"
    tab = Tab(Web(f"plain {url}", fresh=True), url)
    try:
        obs = tab.observe()
        _, st = tab.state()
        raw = tab.on(lambda t: t.evaluate("() => document.body.innerText"))
    finally:
        tab.close()
    assert not any(e["role"] == "note" for e in obs["els"])
    assert obs["text"] == raw and st == raw
    for trap in ("HIDDEN_DISP_TRAP", "HIDDEN_VIS_TRAP", "TEMPLATE_TRAP"):
        assert trap not in obs["text"] and trap not in st
    eng, _ = _eng(tmp_path, [
        {"done": True, "answer": "HIDDEN_DISP_TRAP", "evidence": "HIDDEN_DISP_TRAP"},
        {"impossible": "not visible"},
    ])
    assert not _go(eng, site, "what is hidden?", "/plain-help").ok
    eng.close()


def test_giving_up_with_a_note_unread_is_sent_back_once(tmp_path, site, monkeypatch):  # noqa: F811
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/problem=79", _euler_page(79, "Passcode Derivation", "Friday, 17th September 2004, 06:00 pm", 46554, "Level 2 [7%]"))
    give_up = {"impossible": "no difficulty is shown"}
    for name, turns, answer in (("reads", [give_up, {"steps": [("hover", ("note", "note shown on hover"), "")]}, {"done": True, "answer": "Level 2 [7%]", "evidence": "Difficulty: Level 2 [7%]"}], "Level 2 [7%]"),
                                ("insists", [give_up, give_up], None),
                                ("has read it", [{"steps": [("hover", ("note", "note shown on hover"), "")]}, give_up], None)):
        eng, actor = _eng(tmp_path / name, list(turns))
        assert _go(eng, site, "what is the difficulty of problem 79?", "/problem=79").answer == answer, name
        assert ("has a note that only shows on hover" in actor.seen[1]) is (name != "has read it") and len(actor.seen) == len(turns)
        eng.close()


def test_a_day_asked_for_in_figures_is_proven_by_the_same_day_in_words(tmp_path, site, monkeypatch):  # noqa: F811
    for n, day in (("150", "Friday, 13th April 2007, 10:00 pm"), ("151", "Friday, 27th April 2007, 10:00 pm"), ("152", "Friday, 04/05/2007")):
        monkeypatch.setitem(fixture.EXTRA_PAGES, f"/problem/{n}", (f"Problem {n}", f"<h1>Problem {n}</h1><p>Published on {day}</p>"))
    say, line = "on what date was problem {} published? Answer as YYYY-MM-DD.", "Published on Friday, 13th April 2007, 10:00 pm"
    wrong, right = ({"done": True, "answer": x, "evidence": line, "params": {"n": "150"}} for x in ("2007-04-14", "2007-04-13"))
    eng, actor = _eng(tmp_path, [wrong, right, {"impossible": "x"}, {"impossible": "x"}])
    assert _go(eng, site, say.format(150), "/problem/150").answer == "2007-04-13" and "the answer is not in the evidence line" in actor.seen[1]
    r = _go(eng, site, say.format(151), "/problem/151")
    assert (r.answer, r.model_calls) == ("2007-04-27", 0), r.metadata
    assert _go(eng, site, say.format(152), "/problem/152").answer not in ("2007-05-04", "2007-04-05")  # which of the two days it is, nobody can tell
    eng.close()
