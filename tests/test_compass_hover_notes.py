"""Hover notes: CSS :hover and aria-describedby tooltips read safely, replayed without a model, with all other hidden text kept unread."""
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
    ".tooltip [class*='tooltiptext']{visibility:hidden;position:absolute;width:200px}"
    ".tooltip:hover [class*='tooltiptext']{visibility:visible}"
    "</style>"
)


def _euler_page(num: int, title: str, published: str, solvers: int, diff: str, body: str = "Find the answer.") -> tuple[str, str]:
    html = (
        f"{EULER_CSS}<div id=content><h2>{title}</h2>"
        f"<div id=problem_icons><a href='/minimal={num}'>HTML</a> "
        f"<span class=tooltip><img src='data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7' width=16 height=16>"
        f"<span class=tooltiptext_right>Published on {published} and solved by {solvers}<br>Difficulty: {diff}</span></span></div>"
        f"<div id=problem_info><h3>Problem {num}</h3></div>"
        f"<div class=problem_content><p>{body}</p></div></div>"
    )
    return f"#{num} {title}", html


def test_css_hover_note_is_read_answered_and_replayed_without_model(tmp_path, site, monkeypatch):  # noqa: F811
    """A CSS :hover visibility tooltip (as on problem pages) is marked to the model and replays on another page with 0 model calls."""
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/problem=79", _euler_page(79, "Passcode Derivation", "Friday, 17th September 2004, 06:00 pm", 46554, "Level 2 [7%]"))
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/problem=80", _euler_page(80, "Square Root Digital Expansion", "Thursday, 14th October 2004, 06:00 pm", 25432, "Level 5 [20%]"))
    eng, actor = _eng(tmp_path, [{
        "done": True,
        "answer": "Level 2 [7%]",
        "evidence": 'Hover note "Passcode Derivation": Difficulty: Level 2 [7%]',
        "params": {"problem": "79"},
    }])
    r1 = _go(eng, site, "what is the difficulty of problem 79?", "/problem=79")
    assert r1.answer == "Level 2 [7%]" and r1.learned, r1.reason
    assert 'Hover note "Passcode Derivation": Difficulty: Level 2 [7%]' in actor.seen[0]
    assert 'Hover note "Passcode Derivation": Published on Friday, 17th September 2004, 06:00 pm and solved by 46554' in actor.seen[0]

    r2 = _go(eng, site, "what is the difficulty of problem 80?", "/problem=80")
    assert (r2.answer, r2.model_calls) == ("Level 5 [20%]", 0), (r2.answer, r2.model_calls, r2.reason)
    eng.close()


def test_long_page_css_hover_note_and_link_navigation_replay(tmp_path, site, monkeypatch):  # noqa: F811
    """Even when the article container exceeds 1500 chars, the hover note still binds to its heading and replays after following a link."""
    long_body = " ".join(f"Sentence {i} describing the mathematical problem in detail." for i in range(60))
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/p-index", ("Problems", "<h1>Problems</h1><a href='/problem=54'>Problem 54</a> <a href='/problem=55'>Problem 55</a>"))
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/problem=54", _euler_page(54, "Poker Hands", "Friday, 10th October 2003, 06:00 pm", 44890, "Level 3 [9%]", long_body))
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/problem=55", _euler_page(55, "Lychrel Numbers", "Friday, 24th October 2003, 06:00 pm", 59112, "Level 1 [5%]", long_body))
    eng, _ = _eng(tmp_path, [
        {"steps": [("click", ("link", "Problem 54"), "")], "params": {"problem": "54"}},
        {"done": True, "answer": "Friday, 10th October 2003, 06:00 pm",
         "evidence": 'Hover note "Poker Hands": Published on Friday, 10th October 2003, 06:00 pm and solved by 44890',
         "params": {"problem": "54"}},
    ])
    r1 = _go(eng, site, "open Problem 54 and tell me when it was published", "/p-index")
    assert r1.answer == "Friday, 10th October 2003, 06:00 pm" and r1.learned, r1.reason
    r2 = _go(eng, site, "open Problem 55 and tell me when it was published", "/p-index")
    assert (r2.answer, r2.model_calls) == ("Friday, 24th October 2003, 06:00 pm", 0), (r2.answer, r2.model_calls, r2.reason)
    eng.close()


@pytest.mark.parametrize("kind, css, item_html", [
    ("display", ".tip{display:inline-block}.tip .t{display:none}.tip:hover .t{display:block}",
     "<span class=tip>Specs<span class=t>Weight: {val}</span></span>"),
    ("opacity_vis", ".tip{display:inline-block}.tip .t{opacity:0;visibility:hidden}.tip:hover .t{opacity:1;visibility:visible}",
     "<span class=tip>Specs<span class=t>Weight: {val}</span></span>"),
    ("sibling_plus", ".trig + .t{display:none}.trig:hover + .t{display:block}",
     "<span class=trig>Specs</span><span class=t>Weight: {val}</span>"),
    ("sibling_tilde", ".trig ~ .t{visibility:hidden}.trig:hover ~ .t{visibility:visible}",
     "<span class=trig>Specs</span><i>|</i><span class=t>Weight: {val}</span>"),
    ("aria_tooltip", "",
     "<button aria-describedby='tip-{id}'>Specs</button><span id='tip-{id}' role=tooltip hidden>Weight: {val}</span>"),
])
def test_hover_note_mechanisms_read_and_replay_per_item(tmp_path, site, monkeypatch, kind, css, item_html):  # noqa: F811
    """display:none, opacity+visibility, sibling combinators, and aria-describedby+role=tooltip all read and replay for another item."""
    cards = "".join(
        f"<div><h3>{name}</h3>{item_html.format(id=idx, val=val)}</div>"
        for idx, (name, val) in enumerate((("Red Kettle", "1.2 kg"), ("Blue Kettle", "1.5 kg")), 1)
    )
    monkeypatch.setitem(fixture.EXTRA_PAGES, f"/k-{kind}", ("Kettles", f"<style>{css}</style><h1>Kettles</h1>{cards}"))
    eng, actor = _eng(tmp_path, [
        {"done": True, "answer": "1.2 kg", "evidence": 'Hover note "Red Kettle, Specs": Weight: 1.2 kg', "params": {"product": "Red Kettle"}},
        {"impossible": "not found"},
    ])
    r1 = _go(eng, site, "tell me the weight of Red Kettle", f"/k-{kind}")
    assert r1.answer == "1.2 kg" and r1.learned, (kind, r1.reason, actor.seen)
    r2 = _go(eng, site, "tell me the weight of Blue Kettle", f"/k-{kind}")
    assert (r2.answer, r2.model_calls) == ("1.5 kg", 0), (kind, r2.answer, r2.model_calls, r2.reason)
    # A product that is not on the page must not get another item's hover note
    r3 = _go(eng, site, "tell me the weight of Pink Kettle", f"/k-{kind}")
    assert not r3.ok and r3.answer != "1.2 kg" and r3.answer != "1.5 kg", (kind, r3.answer)
    eng.close()


def test_head_owned_hover_note_never_matches_related_card(tmp_path, site, monkeypatch):  # noqa: F811
    """A route learned from the page heading's hover note must not falsely match a related item card on another page."""
    css = "<style>.tip{display:inline-block}.tip .t{display:none}.tip:hover .t{display:block}</style>"
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/item/1", ("Red Kettle", f"{css}<h1>Red Kettle</h1><span class=tip>Info<span class=t>Discount: 10%</span></span>"))
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/item/2", ("Blue Kettle", f"{css}<h1>Blue Kettle</h1><p>No discount.</p><aside><h3>Green Kettle</h3><span class=tip>Info<span class=t>Discount: 5%</span></span></aside>"))
    eng, actor = _eng(tmp_path, [
        {"done": True, "answer": "10%", "evidence": 'Hover note "Red Kettle, Info": Discount: 10%', "params": {"id": "1"}},
    ])
    r1 = _go(eng, site, "open item 1 and tell me its discount", "/item/1")
    assert r1.answer == "10%" and r1.learned, r1.reason
    actor.turns = [{"impossible": "no discount"}] * 3
    r2 = _go(eng, site, "open item 2 and tell me its discount", "/item/2")
    assert not r2.ok and r2.answer != "5%", (r2.answer, r2.model_calls, r2.reason)
    eng.close()


def test_hidden_text_that_is_not_a_hover_note_stays_unread_and_unprovable(tmp_path, site, monkeypatch):  # noqa: F811
    """Closed menus, templates, hidden errors, other tabs, cookie text, and prompt-injection traps stay unread and cannot prove an answer."""
    html = """<style>
      nav li ul { display: none; }
      nav li:hover ul { display: block; }
      .drop .menu { display: none; }
      .drop:hover .menu { display: block; }
      .tip { display: inline-block; }
      .tip .t { display: none; }
      .tip:hover .t { display: block; }
      .partial { display: inline-block; }
      .partial .t { opacity: 0; visibility: hidden; }
      .partial:hover .t { opacity: 1; }
      .zero-font { display: inline-block; }
      .zero-font .t { display: none; font-size: 0; }
      .zero-font:hover .t { display: block; }
      .sr-trap { display: inline-block; }
      .sr-trap .t { display: none; position: absolute; clip: rect(0, 0, 0, 0); }
      .sr-trap:hover .t { display: block; }
      body:hover .body-trap { display: block; }
      .body-trap { display: none; }
    </style>
    <h1>Safety Test</h1>
    <p>Visible price: $10</p>
    <nav><ul><li>Menu<ul><li><a href='/m1'>NAV_MENU_SECRET</a></li></ul></li></ul></nav>
    <div class=drop><span>Actions</span><div class=menu><a href='/a'>DROP_LINK_SECRET</a><button>DROP_BTN_SECRET</button></div></div>
    <template><p>TEMPLATE_SECRET</p></template>
    <div style='display:none'>HIDDEN_DISPLAY_TRAP</div>
    <div style='visibility:hidden'>HIDDEN_VIS_TRAP</div>
    <div class=error role=alert hidden>HIDDEN_ERROR_MSG</div>
    <div role=tabpanel hidden>OTHER_TAB_SECRET</div>
    <div class=cookie style='display:none'>COOKIE_BANNER_SECRET</div>
    <label>Code<input aria-describedby='err1'></label><span id='err1' hidden>ARIA_NON_TOOLTIP_ERR</span>
    <span class=tip style='display:none'>Ghost<span class=t>HIDDEN_TRIGGER_TRAP</span></span>
    <span aria-hidden=true><span class=tip>Ghost2<span class=t>ARIA_HIDDEN_TRIG_TRAP</span></span></span>
    <span class=tip>Inline<span class=t style='display:none'>INLINE_STYLE_TRAP</span></span>
    <span class=tip>Anc<span style='display:none'><span class=t>HIDDEN_ANC_TRAP</span></span></span>
    <span class=partial>Partial<span class=t>PARTIAL_HOVER_TRAP</span></span>
    <span class=zero-font>Zero<span class=t>ZERO_FONT_TRAP</span></span>
    <span class=sr-trap>Clip<span class=t>CLIP_TRAP</span></span>
    <div class=body-trap>BODY_HOVER_TRAP</div>
    """
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/hidden", ("Safety", html))
    url = f"{site.url}/hidden"
    tab = Tab(Web(f"check {url}", fresh=True), url)
    try:
        obs_text = tab.observe()["text"]
        _, state_text = tab.state()
    finally:
        tab.close()

    traps = [
        "NAV_MENU_SECRET", "DROP_LINK_SECRET", "DROP_BTN_SECRET", "TEMPLATE_SECRET",
        "HIDDEN_DISPLAY_TRAP", "HIDDEN_VIS_TRAP", "HIDDEN_ERROR_MSG", "OTHER_TAB_SECRET",
        "COOKIE_BANNER_SECRET", "ARIA_NON_TOOLTIP_ERR", "HIDDEN_TRIGGER_TRAP",
        "ARIA_HIDDEN_TRIG_TRAP", "INLINE_STYLE_TRAP", "HIDDEN_ANC_TRAP",
        "PARTIAL_HOVER_TRAP", "ZERO_FONT_TRAP", "CLIP_TRAP", "BODY_HOVER_TRAP",
    ]
    for trap in traps:
        assert trap not in obs_text, f"{trap} leaked into observe text"
        assert trap not in state_text, f"{trap} leaked into state text"
    assert "Hover note " not in obs_text and "Hover note " not in state_text

    # Confirm a model claiming a hidden trap fails proof
    eng, _ = _eng(tmp_path, [
        {"done": True, "answer": "HIDDEN_DISPLAY_TRAP", "evidence": "HIDDEN_DISPLAY_TRAP"},
        {"done": True, "answer": "OTHER_TAB_SECRET", "evidence": "OTHER_TAB_SECRET"},
        {"impossible": "not visible"},
    ])
    r = _go(eng, site, "what is the hidden secret?", "/hidden")
    assert not r.ok, r.answer
    eng.close()


def test_page_without_hover_notes_gives_byte_identical_text(site, monkeypatch):  # noqa: F811
    """A page with ordinary :hover styling and no hover notes produces exact, byte-identical text with no Hover note lines."""
    html = (
        "<style>a:hover{color:red} button:hover{opacity:0.8} .close:hover{opacity:0.5}</style>"
        "<h1>Plain Page</h1><p>Alpha line</p><p>Beta line</p><a href='/x'>Next</a><button class=close>Close</button>"
    )
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/plain-hover", ("Plain", html))
    url = f"{site.url}/plain-hover"
    tab = Tab(Web(f"plain {url}", fresh=True), url)
    try:
        obs = tab.observe()
        _, st = tab.state()
        raw_inner = tab.on(lambda t: t.evaluate("() => document.body.innerText"))
    finally:
        tab.close()
    assert obs["text"] == raw_inner
    assert st == raw_inner
    assert "Hover note " not in obs["text"]


def test_reading_hover_notes_never_clicks_submits_or_fires_events(site, monkeypatch):  # noqa: F811
    """Passive hover-note reading must never click, submit, or trigger mouse/pointer handlers."""
    html = (
        f"{EULER_CSS}<h1>Events</h1>"
        "<form id=f onsubmit='window.__events.push(\"submit\");return false'>"
        "<span class=tooltip id=t onclick='window.__events.push(\"click\")' "
        "onmouseenter='window.__events.push(\"mouseenter\")' onmouseover='window.__events.push(\"mouseover\")' "
        "onpointerenter='window.__events.push(\"pointerenter\")'>"
        "Info<span class=tooltiptext_right>Note: safe value 42</span></span>"
        "<button type=submit>Send</button></form>"
        "<script>window.__events=[];</script>"
    )
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/events", ("Events", html))
    url = f"{site.url}/events"
    tab = Tab(Web(f"events {url}", fresh=True), url)
    try:
        obs = tab.observe()
        _, st = tab.state()
        events = tab.on(lambda t: t.evaluate("() => window.__events"))
    finally:
        tab.close()
    assert 'Hover note "Events, Info": Note: safe value 42' in obs["text"]
    assert 'Hover note "Events, Info": Note: safe value 42' in st
    assert events == [], f"unexpected events fired: {events}"
