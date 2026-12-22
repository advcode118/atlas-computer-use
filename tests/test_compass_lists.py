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
