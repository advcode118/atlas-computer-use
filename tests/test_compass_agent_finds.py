"""Found by driving real sites as an agent does: late suggestions, a page's own log, and a button that something slid in beside."""
from __future__ import annotations

import time

import pytest

from compass.act_agent import AgentActions
from compass.act_runner import _as_said
from tests.test_compass_actions import Actor, _eng
from tests.test_compass_reuse import Picker
from tests.test_compass_several import page, shop  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore")

# Suggestions come 350 ms after the typing, between the box and the button. A click writes to the site's heat map.
HOMES = """<h1>Homes</h1><input id=q aria-label=Place><div id=s></div><p>Draw your search area</p><button id=go>Search</button><p id=o></p><script>
q.oninput = () => setTimeout(() => { s.innerHTML = ['York, North Yorkshire', 'York Station'].map(t => '<button>' + t + '</button>').join(''); }, 350);
s.onclick = e => { q.value = e.target.innerText; s.innerHTML = ''; }; go.onclick = () => { fetch('/scripts/logheatmap.php', {method: 'POST', body: 'x'}).catch(() => 0); o.innerText = '41 homes in ' + q.value; };</script>"""


@pytest.fixture
def agent(tmp_path, shop, page):  # noqa: F811
    a = AgentActions(_eng(tmp_path, Actor([])))
    yield lambda path, html, task: (page(path, html), a, a.start(f"On {shop.url}{path} {task}", f"{shop.url}{path}"))[1:]


def at(shown, name):
    return next(int(x[1:x.index("]")]) for x in shown["page"].split("\n") if x.startswith("[") and f'"{name}"' in x)


def test_suggestions_are_in_the_same_look(agent):
    a, s = agent("/homes", HOMES, "tell me how many homes there are in York")
    r = a.step(s["session_id"], [{"verb": "fill", "el": at(s, "Place"), "value": "York"}])
    assert "York Station" in r["page"], r["page"]


def test_a_button_that_something_slid_in_beside(agent):
    a, s = agent("/homes", HOMES.replace("350", "900"), "tell me how many homes there are in York")
    r = a.step(s["session_id"], [{"verb": "fill", "el": at(s, "Place"), "value": "York"}])
    time.sleep(1.8)
    r = a.step(s["session_id"], [{"verb": "click", "el": at(s, "Search"), "value": ""}])
    assert r["ok"] and "41 homes in York" in r["page"], r  # and the site's own log of the click did not stop it


def test_the_same_button_beside_another_thing_is_still_refused(agent):
    card = "<h1>Shop</h1><div><p id=n>Kettle one</p><button onclick=\"o.innerText = 'Took ' + n.innerText\">Take</button></div><p id=o></p><script>setTimeout(() => n.innerText = 'Toaster two', 700)</script>"
    a, s = agent("/card", card, "take the kettle")
    time.sleep(1.8)
    r = a.step(s["session_id"], [{"verb": "click", "el": at(s, "Take"), "value": ""}])
    assert not r["ok"] and "Took" not in r["page"], r


def test_a_closed_drawer_is_not_on_the_page(agent):
    drawer = "<div style='position:fixed;top:0;%s;width:300px;height:100%%'><div><button>Bakerloo</button><a href=/x>My lines</a></div></div>"
    far = "<div style='height:3000px'></div><button>Far down</button>"
    for side, there in (("left:100%", False), ("right:100%", False), ("top:100%", False), ("right:0", True)):
        _a, s = agent("/drawer", "<h1>Trains</h1>" + drawer % side + far, "tell me the heading")
        assert ('"Bakerloo"' in s["page"], '"Far down"' in s["page"]) == (there, True), side


def test_an_answer_with_other_marks_between_its_words(agent):
    assert _as_said("Alpha, 3 June", "ALPHA - 3 June 1976") == "ALPHA - 3 June" and not _as_said("Alpha 3", "Alpha 1 of 3") and not _as_said("Alpha 3", "Alpha 31")
    a, s = agent("/co", "<h1>Companies</h1><p>01261512 - Incorporated on 3 June 1976</p>", "tell me the number and when it was incorporated")
    r = a.done(s["session_id"], "01261512, incorporated on 3 June 1976", "01261512 - Incorporated on 3 June 1976")
    assert r["ok"] and r["answer"] == "01261512 - Incorporated on 3 June 1976", r


def test_a_site_that_says_no_is_named(agent):
    a, s = agent("/no", "<h1>Access Denied</h1><p>You don't have permission to access this page on this server.</p><p>Reference #18.84</p>", "tell me the price of a kettle")
    assert "refuses this browser" in s["note"]
    long = "<p>Our kettles are made in Leeds and sold in every town in the north of the country.</p>" * 20
    for html in ("<h1>What 403 Forbidden means</h1><p>You have been blocked is one wording</p>" + long, "<h1>Kettles</h1><p>Access for all</p>"):
        a, s = agent("/yes", html, "tell me the price of a kettle")
        assert "note" not in s, s


def test_no_model_is_paid_to_read_a_refusal(tmp_path, shop, page):  # noqa: F811
    page("/no", "<h1>Access Denied</h1><p>You don't have permission to access this page on this server.</p>")
    actor = Actor([])
    r = _eng(tmp_path, actor).act(f"On {shop.url}/no tell me the price of a kettle", f"{shop.url}/no", fallback=False)
    assert not r.ok and actor.calls == 0 and "refuses" in str(r.reason), r


RELEASES = """<h1>Releases</h1><script>customElements.define('relative-time', class extends HTMLElement { connectedCallback() {
 this.attachShadow({mode: 'open'}).innerHTML = '<span>' + this.getAttribute('says') + '</span>'; } });</script>%s"""
RELEASE = "<div><h2>%s</h2><p>robot released this <relative-time says='%s' title='%s'>fallback</relative-time> <b>%s</b></p></div>"


def test_a_date_drawn_by_a_component_stands_in_its_line(tmp_path, shop, page):  # noqa: F811
    def show(*rows):
        page("/rel", RELEASES % "".join(RELEASE % (v, ago, at, "commit") for v, ago, at in rows))
    old = ("v1.0", "3 weeks ago", "Dec 1, 2026, 19:43 GMT+0")
    show(("v1.1", "4 days ago", "Dec 18, 2026, 00:10 GMT+0"), old)
    actor = Actor([{"done": True, "answer": "Dec 18, 2026", "evidence": "robot released this 4 days ago (Dec 18, 2026, 00:10 GMT+0) commit"}])
    eng = _eng(tmp_path, actor)
    ask = (f"On {shop.url}/rel tell me the date of the latest release", f"{shop.url}/rel")
    r = eng.act(*ask, fallback=False)
    assert r.ok and r.answer == "Dec 18, 2026" and actor.calls == 1, (r, r.reason)
    show(("v1.2", "yesterday", "Jan 7, 2027, 10:00 GMT+0"), ("v1.1", "3 weeks ago", "Dec 18, 2026, 00:10 GMT+0"), old)
    r = eng.act(*ask, fallback=False)
    assert r.ok and r.answer == "Jan 7, 2027" and actor.calls == 1, (r.answer, r.reason, actor.calls)
    page("/rel", (RELEASES % (RELEASE % ("v1.3", "just now", "Feb 2, 2027, 09:00 GMT+0", "commit"))).replace("robot", "ada") +
         RELEASE % ("v1.2", "last month", "Jan 7, 2027, 10:00 GMT+0", "commit"))
    r = eng.act(*ask, fallback=False)
    assert not r.ok and actor.calls == 2, (r.answer, r.reason)  # the newest is ada's: the older line by robot is no answer


def test_a_thing_named_only_in_the_address(tmp_path, shop, page):  # noqa: F811
    for who, stars in (("ada/engine", "310 stars"), ("bob/kettle", "42 stars")):
        page(f"/{who}/about", f"<h1>{who}</h1><p>Rated {stars} so far</p>")
    actor = Actor([{"done": True, "answer": "310 stars", "evidence": "Rated 310 stars so far", "params": {"repo": "ada/engine"}}])
    eng = _eng(tmp_path, actor)
    for who, stars in (("ada/engine", "310 stars"), ("bob/kettle", "42 stars")):
        r = eng.act(f"On {shop.url}/{who}/about tell me how many stars it has", f"{shop.url}/{who}/about", fallback=False)
        assert r.ok and r.answer == stars and actor.calls == 1, (who, r.answer, r.reason, actor.calls)


# Enter takes the first offer, and does nothing while there is none. The offers take longer each time the page is opened.
OFFERS = """<h1>Ways</h1><label>From <input id=q role=combobox aria-autocomplete=list></label><ul id=s></ul><p id=o></p><script>
const wait = %d; q.oninput = () => { s.innerHTML = ''; setTimeout(() => { s.innerHTML = '<li role=option>' + q.value + ', England</li>'; }, wait); };
q.onkeydown = e => { if (e.key == 'Enter' && s.children.length) { o.innerText = 'Starting in ' + q.value + ', England: ' + q.value.length * 7 + ' miles'; } };</script>"""


def test_enter_before_the_offers_are_in(tmp_path, shop, page):  # noqa: F811
    page("/ways", OFFERS % 0)
    box = ("combobox", "From")
    actor = Actor([{"steps": [("fill", box, "Leeds"), ("press", box, "Enter")], "params": {"town": "Leeds"}},
                   {"done": True, "answer": "35 miles", "evidence": "Starting in Leeds, England: 35 miles", "params": {"town": "Leeds"}}])
    eng = _eng(tmp_path, actor)
    ask = lambda t: (f"On {shop.url}/ways tell me how far it is from {t}", f"{shop.url}/ways")  # noqa: E731
    assert eng.act(*ask("Leeds"), fallback=False).answer == "35 miles"
    page("/ways", OFFERS % 700)
    r = eng.act(*ask("Oxford"), fallback=False)
    assert r.ok and r.answer == "42 miles" and actor.calls == 2, (r.answer, r.reason, r.metadata.get("replay_failed"))


def test_enter_under_a_cookie_wall(tmp_path, shop, page):  # noqa: F811
    page("/tube", """<h1>Videos</h1><input id=q aria-label=Search><p id=o></p><div id=w role=dialog aria-label=Cookies style="position:fixed;inset:0;background:#fff">
<p>We use cookies.</p><button aria-label="Reject the use of cookies and other data for the purposes described" onclick="w.remove()">Reject all</button><button onclick="w.remove(); q.remove()">Accept all</button></div>
<script>q.onkeydown = e => { if (e.key == 'Enter' && !document.getElementById('w')) o.innerText = 'First video: folding a ' + q.value; }</script>""")
    box = ("textbox", "Search")
    actor = Actor([{"steps": [("fill", box, "kettle"), ("press", box, "Enter")], "expect": "First video: {answer}", "answer": "folding a x", "params": {"what": "kettle"}}])
    eng = _eng(tmp_path, actor)
    for what in ("kettle", "bicycle"):
        r = eng.act(f"On {shop.url}/tube search for {what} and tell me the first video", f"{shop.url}/tube", fallback=False)
        assert r.ok and r.answer == "folding a " + what and actor.calls == 1, (r.answer, r.reason, actor.calls)


TOWNS = """<h1>Towns</h1><input id=q role=combobox aria-label=Where autocomplete=off><ul role=listbox id=l></ul><button onclick="go()">Search</button><script>
const all = [['Prague','Czech Republic',19],['Budapest','Hungary',27],['Vienna','Austria',31],['Vienna','Virginia, USA',88]]; let on = null;
q.oninput = () => { l.innerHTML = ''; all.filter(a => q.value && a[0].startsWith(q.value)).forEach(a => { const li = document.createElement('li'); li.setAttribute('role', 'option'); __NAME__
  li.onclick = () => { on = a; q.value = a[0] + ', ' + a[1]; l.innerHTML = ''; }; l.append(li); }); };
const go = () => { location.href = on ? '/found?q=' + encodeURIComponent(on[0] + ', ' + on[1]) + '&country=' + encodeURIComponent(on[1]) + '&city=' + on[0] + '&kind=city&id=' + on[2] : '/found?q=' + q.value; };</script>"""


@pytest.mark.parametrize("how, first", [("li.setAttribute('aria-label', a[0]); li.innerHTML = '<b>' + a[0] + '</b><br>' + a[1];", "Prague"),
                                         ("li.innerHTML = '<b>' + a[0] + '</b>, ' + a[1];", "Prague, Czech Republic")])
def test_what_a_suggestion_adds_may_differ_in_the_address(tmp_path, shop, page, how, first):  # noqa: F811
    page("/towns", TOWNS.replace("__NAME__", how))
    page("/found", "<p id=o></p><script>const p = new URLSearchParams(location.search); o.innerText = 'Showing ' + (p.get('id') || 0) + ' places in ' + p.get('q');</script>")
    actor = Picker([{"steps": [("fill", ("combobox", "Where"), "Prague")]}, {"steps": [("click", ("option", first), ""), ("click", ("button", "Search"), "")], "last": True, "params": {"town": "Prague"}},
                   {"done": True, "answer": "19", "evidence": "Showing 19 places in Prague, Czech Republic", "params": {"town": "Prague"}}], [])
    eng = _eng(tmp_path, actor)
    for town, n in (("Prague", "19"), ("Budapest", "27")):
        r = eng.act(f"On {shop.url}/towns tell me how many places there are in {town}", f"{shop.url}/towns", fallback=False)
        assert r.ok and r.answer == n, (town, r.answer, r.reason, r.metadata["trace"]["steps"])
    assert r.model_calls == 0
    actor.picks += ["Vienna, Austria" if "," in first else "Vienna @ Austria"]
    for calls in (1, 0):  # two places are called so: one short question, once
        r = eng.act(f"On {shop.url}/towns tell me how many places there are in Vienna", f"{shop.url}/towns", fallback=False)
        assert (r.ok, r.answer, r.model_calls) == (True, "31", calls), (r.answer, r.reason, r.metadata["trace"]["steps"])
    eng.close()


@pytest.mark.parametrize("deaf, press", [(400, True), (1900, True), (1900, False)])
def test_offers_from_before_the_typing_are_not_taken(tmp_path, shop, page, deaf, press):  # noqa: F811
    """The list first offers the place one is at; it hears of what is typed once its script is there."""
    page("/near", """<h1>Near</h1><input id=q role=combobox aria-label=Where aria-expanded=true autocomplete=off><ul role=listbox id=l></ul><p id=o></p><script>
const show = xs => l.innerHTML = xs.map(x => '<li role=option>' + x + '</li>').join(''), take = x => { q.value = x; l.innerHTML = ''; o.innerText = 'First event in ' + x + ': ' + x.length; };
q.onfocus = () => { if (!q.value) show(['West Berkshire']); };
setTimeout(() => { q.oninput = () => setTimeout(() => show(['Leeds', 'Oslo'].filter(x => q.value && x.startsWith(q.value))), 150); }, __DEAF__);
q.onkeydown = e => { if (e.key === 'Enter' && l.children.length) take(l.children[0].innerText); }; l.onclick = e => take(e.target.innerText);</script>""".replace("__DEAF__", str(deaf)))
    box = ("combobox", "Where")
    ends = {"last": True, "answer": "5", "evidence": "First event in Leeds: 5", "params": {"town": "Leeds"}}
    turns = [{"steps": [("fill", box, "Leeds"), ("press", box, "Enter")], **ends}] if press else [{"steps": [("fill", box, "Leeds")]}, {"steps": [("click", ("option", "Leeds"), "")], **ends}]
    eng = _eng(tmp_path, Actor([*turns, {"done": True, **ends}]))
    for town, n in (("Leeds", "5"), ("Oslo", "4")):
        r = eng.act(f"On {shop.url}/near tell me the first event in {town}", f"{shop.url}/near", fallback=False)
        assert r.ok and r.answer == n, (town, r.answer, r.reason, r.metadata["trace"]["steps"])
    eng.close()


def test_places_of_the_same_name_can_be_told_apart(tmp_path, shop, page):  # noqa: F811
    page("/trip", """<h1>Trip</h1><input role=combobox aria-label=Where><button>Pick a colour</button><ul role=listbox><li role=option aria-label=Vienna><button><b>Vienna</b><br>Austria</button></li>
<li role=option aria-label=Vienna><button><b>Vienna</b><br>Virginia, USA</button></li><li role=option>Vienna Woods</li></ul>""")
    actor = Actor([{"steps": [("fill", ("button", "Pick a colour"), "red")]}, {"steps": [], "impossible": "only looking"}])
    eng = _eng(tmp_path, actor)
    eng.act("tell me the first place", f"{shop.url}/trip", fallback=False)
    seen = [x.partition("] ")[2] for x in actor.seen[0].split("\n") if "option " in x]
    assert seen[:2] == ['option "Vienna" near "Austria"', 'option "Vienna" near "Virginia, USA"'], seen
    assert "nothing can be typed into it" in actor.seen[1]
    eng.close()


def test_a_sign_in_offer_over_a_box_is_put_away(tmp_path, shop, page):  # noqa: F811
    page("/deals", """<h1>Deals</h1><label>Place <input id=q></label><label>Kind <select id=k><option>Any<option>Quiet</select></label><button onclick="o.innerText = q.value + ' ' + k.value + ': 12 rooms'">Go</button><p id=o></p>
<div id=w role=dialog aria-label="Sign in, save money" style="position:fixed;inset:0;background:#fff"><p>Sign in to save 10% or more</p><button aria-label="Dismiss sign in information." onclick="w.remove()">x</button></div>""")
    steps = [("fill", ("textbox", "Place"), "Bath"), ("choose", ("combobox", "Kind"), "Quiet"), ("click", ("button", "Go"), "")]
    actor = Actor([{"steps": steps, "expect": "Bath Quiet: {answer}", "answer": "12 rooms", "params": {"place": "Bath"}}])
    eng = _eng(tmp_path, actor)
    for place in ("Bath", "Oslo"):
        r = eng.act(f"On {shop.url}/deals tell me how many quiet rooms {place} has", f"{shop.url}/deals", fallback=False)
        assert r.ok and r.answer == "12 rooms" and actor.calls == 1, (r.answer, r.reason, actor.calls, r.metadata["trace"]["steps"])
    eng.close()


@pytest.mark.parametrize("said, tells", [("Page.goto: net::ERR_HTTP2_PROTOCOL_ERROR at https://x.example/\nCall log:", "refuses this browser"),
                                         ("net::ERR_NAME_NOT_RESOLVED at https://x.example/", "no site at that address"), ("net::ERR_CERT_DATE_INVALID", "certificate"), ("Timeout 25000ms", "Timeout 25000ms")])
def test_why_a_site_did_not_open(said, tells):
    from compass.actions import not_opened
    assert tells in not_opened(RuntimeError(said)) and "Call log" not in not_opened(RuntimeError(said))


def test_a_site_that_answers_late_is_waited_for(tmp_path, shop, page):  # noqa: F811
    """The next page was asked for, and nothing on this one moves meanwhile."""
    page("/homes", "<h1>Homes</h1><input id=q aria-label=Where onkeydown=\"if (event.key === 'Enter') setTimeout(() => { location.href = '/slow-page?wait=4.5&town=' + q.value; }, 700)\"><p>0 results</p>")
    box = ("textbox", "Where")
    actor = Actor([{"steps": [("fill", box, "Leeds"), ("press", box, "Enter")], "expect": "Total: {answer}", "answer": "77", "params": {"town": "Leeds"}}])
    eng = _eng(tmp_path, actor)
    for town in ("Leeds", "York"):
        r = eng.act(f"On {shop.url}/homes tell me how many homes there are in {town}", f"{shop.url}/homes", fallback=False)
        assert r.ok and r.answer == "77" and actor.calls == 1 and (town == "Leeds" or r.model_calls == 0), (town, r.answer, r.reason, r.metadata["trace"]["steps"])
    eng.close()
