"""An option of a list the page draws itself, with no ``<select>`` behind it, and the same route for another option."""
from __future__ import annotations

import pytest

from tests.test_compass_actions import Actor, _eng
from tests.test_compass_several import _go, page, shop  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore")

DATA = """<p id=o></p><script>const all = ['France', 'French Guiana', 'Chad', 'Peru', 'Papua New Guinea', 'Guinea', 'Zambia'], box = document.querySelector('#c');
const took = t => { o.innerText = 'Shipping to ' + t + ' costs $' + (10 + all.indexOf(t)); };</script>"""
ARIA = """<h1>Post</h1><button id=c aria-haspopup=listbox aria-expanded=false aria-controls=l aria-label=Country>Pick one</button><ul id=l role=listbox hidden></ul>""" + DATA + """<script>
box.onclick = () => { l.hidden = !l.hidden; box.setAttribute('aria-expanded', !l.hidden); l.innerHTML = all.map(t => '<li role=option>' + t + '</li>').join(''); };
l.onclick = e => { l.hidden = true; box.setAttribute('aria-expanded', false); box.innerText = e.target.innerText; took(e.target.innerText); };</script>"""
# The box is a dot under the value that shows, the options carry no roles, and they come up a little later at the end of the page.
COVERED = """<h1>Post</h1><div id=w style="position:relative;width:200px;height:30px;border:1px solid"><div id=v style="position:absolute;inset:0;z-index:2">Select...</div>
<input id=c role=combobox aria-label=Country style="width:2px;border:0;padding:0"></div><ul><li>Peru is far away</li><li>Chad</li></ul>""" + DATA + """<script>
w.onmousedown = () => setTimeout(() => { const d = document.createElement('div'); d.id = 'm'; d.style = 'position:absolute;top:200px;background:#fff';
  d.innerHTML = all.map(t => '<div class="css-1-option">' + t + '</div>').join(''); document.body.append(d); d.onclick = e => { v.innerText = e.target.innerText; took(v.innerText); d.remove(); }; }, 300);</script>"""
# Nothing shows until something is typed, and what is found comes from elsewhere.
LOOKUP = """<h1>Post</h1><label>Country <input id=c role=combobox aria-autocomplete=list></label><ul id=l role=listbox hidden></ul>""" + DATA + """<script>
box.oninput = () => { l.hidden = true; const q = box.value.toLowerCase(); setTimeout(() => { const hit = all.filter(t => q && t.toLowerCase().includes(q)); l.hidden = !hit.length;
  l.innerHTML = hit.map(t => '<li role=option>' + t + '</li>').join(''); }, 500); };
l.onclick = e => { l.hidden = true; box.value = e.target.innerText; took(box.value); };</script>"""
# Only the rows in view exist.
LONG = """<h1>Post</h1><div id=c role=combobox aria-label=Country aria-expanded=false tabindex=0>Pick one</div>
<div id=l role=listbox hidden style="height:100px;width:200px;overflow-y:auto;position:relative"><div style="height:4500px"></div></div>""" + DATA + """<script>
for (let n = 0; n < 143; n++) all.splice(n < 70 ? 0 : all.length, 0, 'Island ' + n); const base = 10 - all.indexOf('France');
const rows = () => { l.querySelectorAll('[role=option]').forEach(e => e.remove()); const at = Math.floor(l.scrollTop / 30); for (let n = at; n < Math.min(at + 5, all.length); n++) {
  const d = document.createElement('div'); d.setAttribute('role', 'option'); d.style = 'position:absolute;height:30px;top:' + n * 30 + 'px'; d.innerText = all[n];
  d.onclick = () => { l.hidden = true; box.innerText = all[n]; o.innerText = 'Shipping to ' + all[n] + ' costs $' + (base + n); }; l.append(d); } };
l.onscroll = rows; box.onclick = () => { l.hidden = false; box.setAttribute('aria-expanded', 'true'); rows(); };</script>"""


@pytest.mark.parametrize("html, who", [(ARIA, ("button", "Country")), (COVERED, ("combobox", "Country")), (LOOKUP, ("combobox", "Country")), (LONG, ("combobox", "Country"))],
                         ids=["roles", "covered", "lookup", "long"])
def test_an_option_and_then_another(tmp_path, shop, page, html, who):  # noqa: F811
    page("/post", html)
    line = "Shipping to Peru costs $13"
    actor = Actor([{"steps": [("choose", who, "Peru")], "last": True, "params": {"country": "Peru"}, "answer": "$13", "evidence": line},
                   {"done": True, "answer": "$13", "evidence": line, "params": {"country": "Peru"}}])
    eng = _eng(tmp_path, actor)
    say = "tell me what shipping to {} costs"
    r = _go(eng, shop, "/post", say.format("Peru"))
    assert r.answer == "$13", (r.reason, r.metadata["trace"]["steps"])
    assert ("(opens a list: choose from it)" in actor.seen[0]) is (html is not LOOKUP)  # a search box suggests too: that one is typed in
    for country, price in (("France", "$10"), ("Guinea", "$15"), ("Zambia", "$16")):  # not French Guiana, nor Papua New Guinea
        r = _go(eng, shop, "/post", say.format(country))
        assert (r.answer, r.model_calls) == (price, 0), (country, r.reason, r.metadata["trace"]["steps"])
    r = _go(eng, shop, "/post", say.format("Atlantis"))
    assert r.answer is None
    eng.close()


@pytest.mark.parametrize("asked", ["papua new guineas", "Islands 40"])
def test_a_long_list_is_read_quickly_for_a_name_written_another_way(tmp_path, shop, page, asked):  # noqa: F811
    page("/post", LONG)
    eng = _eng(tmp_path, Actor([{"steps": [("choose", ("combobox", "Country"), asked)], "last": True}, {"steps": [], "impossible": "enough"}]))
    r = _go(eng, shop, "/post", f"tell me what shipping to {asked} costs")
    step = r.metadata["trace"]["steps"][0]
    assert step["ok"] and step["ms"] < 3000, step
    eng.close()


def test_what_the_list_offers_is_said(tmp_path, shop, page):  # noqa: F811
    page("/post", ARIA)
    actor = Actor([{"steps": [("choose", ("button", "Country"), "Atlantis")]}, {"steps": [], "impossible": "not there"}])
    eng = _eng(tmp_path, actor)
    _go(eng, shop, "/post", "tell me what shipping to Atlantis costs")
    assert "no option is called 'Atlantis'; it offers: 'France', 'French Guiana'" in actor.seen[1], actor.seen[1][:1500]
    eng.close()


def test_an_option_that_deletes_is_not_chosen(tmp_path, shop, page):  # noqa: F811
    page("/post", """<button id=c aria-haspopup=listbox>Actions</button><ul id=l role=listbox hidden><li role=option onclick="o.innerText='Gone'">Delete account</li></ul><p id=o>Here</p>
      <script>c.onclick = () => { l.hidden = false; }</script>""")
    actor = Actor([{"steps": [("choose", ("button", "Actions"), "Delete account")]}, {"steps": [], "impossible": "stopped"}])
    eng = _eng(tmp_path, actor)
    _go(eng, shop, "/post", "pick Delete account")
    assert "open the list and click it" in actor.seen[1] and "Gone" not in actor.seen[1], actor.seen[1][:1500]
    eng.close()


def test_busy_click_handler_after_click_action_done_succeeds(tmp_path, shop, page):  # noqa: F811
    """Click closes the menu, starts a navigation and blocks the main thread past the 1300 ms click timeout."""
    page("/busy", """<h1>Post</h1><button id=c aria-haspopup=listbox aria-expanded=false aria-controls=l aria-label=Country>Pick one</button>
      <ul id=l role=listbox hidden></ul><script>
      c.onclick = () => { l.hidden = false; c.setAttribute('aria-expanded', 'true'); l.innerHTML = '<li role=option>France</li><li role=option>Peru</li>'; };
      l.onclick = e => { const o = e.target.closest('[role=option]'); if (!o) return;
        l.hidden = true; c.setAttribute('aria-expanded', 'false');
        location.href = '/chosen?c=' + encodeURIComponent(o.innerText);
        const t = Date.now(); while (Date.now() - t < 1600) {} };</script>""")
    page("/chosen", "<h1>Chosen</h1><p>Shipping to Peru costs $13</p>")
    actor = Actor([{"steps": [("choose", ("button", "Country"), "Peru")], "last": True, "params": {"country": "Peru"},
                    "answer": "$13", "evidence": "Shipping to Peru costs $13"},
                   {"done": True, "answer": "$13", "evidence": "Shipping to Peru costs $13", "params": {"country": "Peru"}}])
    eng = _eng(tmp_path, actor)
    r = _go(eng, shop, "/busy", "tell me what shipping to Peru costs")
    assert r.answer == "$13", (r.reason, r.metadata["trace"]["steps"])
    eng.close()


def test_click_that_times_out_while_performing_is_not_retried_and_not_counted_done(tmp_path, shop, page):  # noqa: F811
    """A busy click handler with no navigation times out in 'performing click': never clicked twice, never counted done."""
    from atlas.compass.pageweb import Web
    from compass.actions import Tab

    page("/stuck", """<h1>Post</h1><button id=c aria-haspopup=listbox aria-expanded=false aria-controls=l aria-label=Country>Pick one</button>
      <ul id=l role=listbox hidden><li role=option>Peru</li></ul><p id=cnt>0</p><script>
      let n = 0;
      c.onclick = () => { l.hidden = false; c.setAttribute('aria-expanded', 'true'); };
      l.onclick = () => { n++; cnt.textContent = String(n); const t = Date.now(); while (Date.now() - t < 1600) {} };</script>""")
    web = Web("x " + shop.url)
    try:
        tab = Tab(web, shop.url + "/stuck", brisk=True)
        sel = tab.resolve({"role": "button", "name": "Country"})["sel"]
        with pytest.raises(Exception):
            tab.act("choose", sel, "Peru")
        assert tab.on(lambda t: t.locator("#cnt").inner_text()) == "1"
        tab.close()
    finally:
        web.close()


def test_list_that_closes_before_click_fails(tmp_path, shop, page):  # noqa: F811
    """A list that closes itself without choosing must fail and never report the choice as made."""
    page("/closes", """<h1>Post</h1><button id=c aria-haspopup=listbox aria-expanded=false aria-controls=l aria-label=Country>Pick one</button>
      <ul id=l role=listbox hidden></ul><p id=o>Shipping to None costs $0</p><script>
      c.onclick = () => { l.hidden = false; c.setAttribute('aria-expanded', 'true'); l.innerHTML = '<li role=option>Peru</li>';
        setTimeout(() => { l.hidden = true; l.innerHTML = ''; c.setAttribute('aria-expanded', 'false'); }, 15); };</script>""")
    actor = Actor([{"steps": [("choose", ("button", "Country"), "Peru")]}, {"steps": [], "impossible": "closed"}])
    eng = _eng(tmp_path, actor)
    r = _go(eng, shop, "/closes", "tell me what shipping to Peru costs")
    assert r.answer is None and not r.metadata["trace"]["steps"][0]["ok"]
    eng.close()


def test_options_that_arrive_one_second_late(tmp_path, shop, page):  # noqa: F811
    page("/late", """<h1>Post</h1><button id=c aria-haspopup=listbox aria-expanded=false aria-controls=l aria-label=Country>Pick one</button>
      <ul id=l role=listbox hidden></ul>""" + DATA + """<script>
      box.onclick = () => { l.hidden = false; box.setAttribute('aria-expanded', 'true'); l.innerHTML = '<li role=option>Loading...</li>';
        setTimeout(() => { l.innerHTML = all.map(t => '<li role=option>' + t + '</li>').join(''); }, 1000); };
      l.onclick = e => { const t = e.target.innerText; if (t === 'Loading...') return;
        l.hidden = true; box.setAttribute('aria-expanded', 'false'); box.innerText = t; took(t); };</script>""")
    actor = Actor([{"steps": [("choose", ("button", "Country"), "Peru")], "last": True, "params": {"country": "Peru"},
                    "answer": "$13", "evidence": "Shipping to Peru costs $13"},
                   {"done": True, "answer": "$13", "evidence": "Shipping to Peru costs $13", "params": {"country": "Peru"}}])
    eng = _eng(tmp_path, actor)
    r = _go(eng, shop, "/late", "tell me what shipping to Peru costs")
    assert r.answer == "$13", (r.reason, r.metadata["trace"]["steps"])
    eng.close()


@pytest.mark.parametrize("delay_ms", [10, 60])
def test_list_redrawn_just_after_opening_with_new_order(tmp_path, shop, page, delay_ms):  # noqa: F811
    """Option elements are replaced in a different order right after opening; the right option is still chosen."""
    page("/redraw", """<h1>Post</h1><button id=c aria-haspopup=listbox aria-expanded=false aria-controls=l aria-label=Country>Pick one</button>
      <ul id=l role=listbox hidden></ul>""" + DATA + f"""<script>
      const draw = xs => {{ l.innerHTML = ''; xs.forEach(t => {{ const li = document.createElement('li'); li.setAttribute('role', 'option'); li.textContent = t; l.append(li); }}); }};
      box.onclick = () => {{ l.hidden = false; box.setAttribute('aria-expanded', 'true'); draw(all);
        setTimeout(() => draw([...all].reverse()), {delay_ms}); }};
      l.onclick = e => {{ const t = e.target.innerText; l.hidden = true; box.setAttribute('aria-expanded', 'false'); box.innerText = t; took(t); }};</script>""")
    actor = Actor([{"steps": [("choose", ("button", "Country"), "Peru")], "last": True, "params": {"country": "Peru"},
                    "answer": "$13", "evidence": "Shipping to Peru costs $13"},
                   {"done": True, "answer": "$13", "evidence": "Shipping to Peru costs $13", "params": {"country": "Peru"}}])
    eng = _eng(tmp_path, actor)
    r = _go(eng, shop, "/redraw", "tell me what shipping to Peru costs")
    assert r.answer == "$13", (r.reason, r.metadata["trace"]["steps"])
    eng.close()


def test_option_below_the_fold_in_virtualized_list(tmp_path, shop, page):  # noqa: F811
    page("/virt", LONG)
    actor = Actor([{"steps": [("choose", ("combobox", "Country"), "Island 125")], "last": True, "params": {"country": "Island 125"},
                    "answer": "$72", "evidence": "Shipping to Island 125 costs $72"},
                   {"done": True, "answer": "$72", "evidence": "Shipping to Island 125 costs $72", "params": {"country": "Island 125"}}])
    eng = _eng(tmp_path, actor)
    r = _go(eng, shop, "/virt", "tell me what shipping to Island 125 costs")
    assert r.answer == "$72", (r.reason, r.metadata["trace"]["steps"])
    eng.close()


@pytest.mark.parametrize("mode", ["redraw", "reload"])
def test_dropdown_that_redraws_or_reloads_before_dependent_next_step(tmp_path, shop, page, mode):  # noqa: F811
    if mode == "redraw":
        page("/dep", """<h1>Post</h1><div id=w><button id=c aria-haspopup=listbox aria-expanded=false aria-controls=l aria-label=Country>Pick one</button></div>
          <ul id=l role=listbox hidden></ul><div id=next></div><p id=o></p><script>
          const price = {Peru: '$13', France: '$10'};
          const wire = b => { b.onclick = () => { l.hidden = false; b.setAttribute('aria-expanded', 'true'); l.innerHTML = '<li role=option>France</li><li role=option>Peru</li>'; }; };
          wire(c);
          l.onclick = e => { const t = e.target.innerText; l.hidden = true;
            setTimeout(() => { w.innerHTML = '<button id=c aria-haspopup=listbox aria-expanded=false aria-controls=l aria-label=Country>' + t + '</button>';
              wire(document.getElementById('c'));
              next.innerHTML = '<button id=go>Show quote</button>';
              document.getElementById('go').onclick = () => { o.innerText = 'Quote for ' + t + ': ' + price[t]; }; }, 80); };</script>""")
    else:
        page("/dep", """<h1>Post</h1><button id=c aria-haspopup=listbox aria-expanded=false aria-controls=l aria-label=Country>Pick one</button>
          <ul id=l role=listbox hidden></ul><script>
          c.onclick = () => { l.hidden = false; c.setAttribute('aria-expanded', 'true'); l.innerHTML = '<li role=option>France</li><li role=option>Peru</li>'; };
          l.onclick = e => { l.hidden = true; location.href = '/dep2?c=' + encodeURIComponent(e.target.innerText); };</script>""")
        page("/dep2", """<h1>Step 2</h1><button id=go>Show quote</button><p id=o></p><script>
          const c = new URLSearchParams(location.search).get('c'), price = {Peru: '$13', France: '$10'};
          go.onclick = () => { o.innerText = 'Quote for ' + c + ': ' + price[c]; };</script>""")
    actor = Actor([{"steps": [("choose", ("button", "Country"), "Peru")]},
                   {"steps": [("click", ("button", "Show quote"), "")], "last": True, "params": {"country": "Peru"},
                    "answer": "$13", "evidence": "Quote for Peru: $13"},
                   {"done": True, "answer": "$13", "evidence": "Quote for Peru: $13", "params": {"country": "Peru"}}])
    eng = _eng(tmp_path, actor)
    r = _go(eng, shop, "/dep", "get the quote for Peru")
    assert r.answer == "$13", (r.reason, r.metadata["trace"]["steps"])
    r2 = _go(eng, shop, "/dep", "get the quote for France")
    assert (r2.answer, r2.model_calls) == ("$10", 0), (r2.reason, r2.metadata["trace"]["steps"])
    eng.close()


def test_two_options_with_nearly_the_same_name(tmp_path, shop, page):  # noqa: F811
    """Ambiguous near-identical names fail; distinct prefix names ('France' vs 'French Guiana') still pick strictly."""
    page("/near", """<h1>Post</h1><button id=c aria-haspopup=listbox aria-expanded=false aria-controls=l aria-label=Place>Pick one</button>
      <ul id=l role=listbox hidden></ul><p id=o></p><script>
      c.onclick = () => { l.hidden = false; c.setAttribute('aria-expanded', 'true');
        l.innerHTML = '<li role=option>Malaga</li><li role=option>Málaga</li><li role=option>Yard</li><li role=option>Yards</li>'; };
      l.onclick = e => { l.hidden = true; o.innerText = 'Picked: ' + e.target.innerText; };</script>""")
    # "Yard" matches both "Yard" and "Yards" via same_option -> exact match "Yard" breaks tie? No: _called checks _low(x)==_low(value)!
    # "Yards" vs "yards" (case-only duplicate) is genuinely ambiguous; "Málaga" vs "Malaga" picks exact.
    page("/ambig", """<h1>Post</h1><button id=c aria-haspopup=listbox aria-expanded=false aria-controls=l aria-label=Place>Pick one</button>
      <ul id=l role=listbox hidden></ul><p id=o>None</p><script>
      c.onclick = () => { l.hidden = false; c.setAttribute('aria-expanded', 'true');
        l.innerHTML = '<li role=option>Paris</li><li role=option>paris</li>'; };
      l.onclick = e => { l.hidden = true; o.innerText = 'Picked: ' + e.target.innerText; };</script>""")
    actor = Actor([{"steps": [("choose", ("button", "Place"), "Paris")]}, {"steps": [], "impossible": "ambiguous"}])
    eng = _eng(tmp_path, actor)
    r = _go(eng, shop, "/ambig", "pick Paris")
    assert r.answer is None and "2 options are called 'Paris'" in actor.seen[1], actor.seen[1][:1200]
    eng.close()

    actor2 = Actor([{"steps": [("choose", ("button", "Place"), "Malaga")], "last": True, "answer": "Malaga", "evidence": "Picked: Malaga"},
                    {"done": True, "answer": "Malaga", "evidence": "Picked: Malaga"}])
    eng2 = _eng(tmp_path / "b", actor2)
    r2 = _go(eng2, shop, "/near", "pick Malaga")
    assert r2.answer == "Malaga", (r2.reason, r2.metadata["trace"]["steps"])
    eng2.close()


def test_option_whose_click_asks_for_approval_still_stops(tmp_path, shop, page):  # noqa: F811
    """An option that commits by name or triggers an unapproved POST is still stopped by guards."""
    from compass.act_agent import AgentActions

    page("/buy", """<h1>Order</h1><button id=c aria-haspopup=listbox aria-expanded=false aria-controls=l aria-label=Action>Choose</button>
      <ul id=l role=listbox hidden><li role=option>Place order</li><li role=option>Standard</li></ul><p id=o>Idle</p><script>
      c.onclick = () => { l.hidden = false; c.setAttribute('aria-expanded', 'true'); };
      l.onclick = () => { fetch('/order/confirm', {method: 'POST', body: 'go'}).catch(() => 0); };</script>""")
    actor = Actor([{"steps": [("choose", ("button", "Action"), "Place order")]}, {"steps": [], "impossible": "stopped"}])
    eng = _eng(tmp_path, actor)
    r = _go(eng, shop, "/buy", "choose Place order")
    assert r.answer is None and "open the list and click it" in actor.seen[1], actor.seen[1][:1200]
    eng.close()

    ag = AgentActions(_eng(tmp_path / "b", Actor([])))
    s = ag.start("Choose Standard", shop.url + "/buy")
    el = next(e["i"] for e in ag._sessions[s["session_id"]].obs["els"] if e["name"] == "Action")
    got = ag.step(s["session_id"], [{"verb": "choose", "el": el, "value": "Standard"}])
    ag.close(s["session_id"])
    assert got["status"] == "approval_required" and not any(w["path"] == "/order/confirm" for w in shop.writes), got


def test_pick_option_keeps_post_click_wait_when_caller_does_not_settle(tmp_path, shop, page):  # noqa: F811
    from atlas.compass.pageweb import Web
    from compass.actions import Tab
    from compass.lists import pick_option

    page("/direct", ARIA)
    waits: list[int] = []
    web = Web("x " + shop.url)
    try:
        tab = Tab(web, shop.url + "/direct", brisk=True)
        sel = tab.resolve({"role": "button", "name": "Country"})["sel"]

        def run(t):
            loc = t.locator(sel).first
            return pick_option(t, loc, "Peru", lambda ms: (waits.append(ms), t.wait_for_timeout(ms)), lambda _o: "")

        assert tab.on(run) == ""
        assert 120 in waits
        tab.close()
    finally:
        web.close()
