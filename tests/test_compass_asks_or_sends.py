"""With sending not allowed: a sum, a search and a cookie notice may post, a log is dropped, and anything that sends still stops."""
from __future__ import annotations

import pytest

from atlas.compass.safety import external_commit_intent
from compass.act_agent import AgentActions
from compass.guards import purpose
from compass.verify import check_safe_request
from tests.test_compass_actions import Actor, _eng
from tests.test_compass_several import page, shop  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore")

# Every button posts to the address in its form and shows what came back, or that nothing did.
POSTS = """<script>const go = (path, out) => fetch(path, {method: 'POST', body: 'x'}).then(() => out + ' done').catch(() => out + ' stopped').then(t => { o.innerText = t; });</script><p id=o>nothing yet</p>"""
FORM = POSTS + "<form onsubmit=\"event.preventDefault(); go('%s', 'It is')\"><label>%s <input name=x></label><button>%s</button></form>"


@pytest.fixture
def agent(tmp_path, shop, page):  # noqa: F811
    a = AgentActions(_eng(tmp_path, Actor([])))
    yield lambda path, html: (page(path, html), a, a.start(f"On {shop.url}{path} work it out and tell me what it says", f"{shop.url}{path}"))[1:]


def at(shown, name):
    return next(int(x[1:x.index("]")]) for x in shown["page"].split("\n") if x.startswith("[") and f'"{name}"' in x)


def press(agent, path, html, box, button):
    a, s = agent(path, html)
    steps = [{"verb": "fill", "el": at(s, box), "value": "7"}] if box else []
    return a.step(s["session_id"], [*steps, {"verb": "click", "el": at(s, button), "value": ""}])


@pytest.mark.parametrize("path, box, button", [("/sum", "Height", "Calculate"), ("/enc2", "Text", "Encode"), ("/f", "Species", "Find it"), ("/t", "Word", "Translate")])
def test_what_only_asks_may_post(agent, path, box, button):
    r = press(agent, "/page" + path, FORM % ("/answer" + path, box, button), box, button)
    assert "It is done" in str(r), r


@pytest.mark.parametrize("path, box, button", [("/cart", "How many", "Calculate"), ("/x", "How many", "Submit"), ("/x", "How many", "Save"), ("/x", "E-mail", "Get it"), ("/x", "Your message", "Check"),
                                               ("/x", "How many", "Get started"), ("/x", "How many", "Check out"), ("/x", "How many", "Add to cart"),
                                               ("/api/searches", "Keyword", "Save this search"), ("/search/alerts", "Keyword", "Create an alert"), ("/apply", "How many", "Go ahead"), ("/apply", "How many", "Calculate"), ("/leads", "How many", "Get my result")])
def test_what_sends_still_stops(agent, path, box, button):
    r = press(agent, "/page", FORM % (path, box, button), box, button)
    assert r["status"] == "approval_required" and "It is done" not in str(r), r


def test_a_form_that_posts_a_page(agent, shop):  # noqa: F811
    a, s = agent("/bmi", "<form method=post action=/bmi-result><label>Weight <input name=w></label><button>Calculate</button></form>")
    a.step(s["session_id"], [{"verb": "fill", "el": at(s, "Weight"), "value": "70"}, {"verb": "click", "el": at(s, "Calculate"), "value": ""}])
    assert any(w["path"] == "/bmi-result" for w in shop.writes)
    a, s = agent("/ask", "<form method=post action=/ask-us><label>Weight <input name=w></label><button>Submit</button></form>")
    r = a.step(s["session_id"], [{"verb": "click", "el": at(s, "Submit"), "value": ""}])
    assert r["status"] == "approval_required" and not any(w["path"] == "/ask-us" for w in shop.writes)


def test_what_a_page_posts_by_itself(agent, shop):  # noqa: F811
    log = "<script>fetch('/%s', {method: 'POST', body: 'x'}).catch(() => 0)</script>"
    a, s = agent("/one", POSTS + "<a href=/two onclick=\"navigator.sendBeacon('/seen', 'x')\">Two</a><div style='position:fixed;bottom:0'><p hidden>x</p><p>" + "Partners store and read data. " * 90 + "We use cookies.</p><button onclick=\"go('/consent', 'Notice')\">Decline</button></div>")
    r = a.step(s["session_id"], [{"verb": "click", "el": at(s, "Decline"), "value": ""}])
    assert "Notice done" in str(r), r
    agent("/two", "<h1>Second</h1>" + log % "widgets")
    a, s = agent("/one", POSTS + "<a href=/two onclick=\"navigator.sendBeacon('/seen', 'x')\">Two</a>")
    r = a.step(s["session_id"], [{"verb": "click", "el": at(s, "Two"), "value": ""}])
    assert r["status"] != "approval_required" and "Second" in r["page"], r
    assert not any(w["path"] == "/seen" for w in shop.writes)


def test_a_box_that_offers_as_one_types(agent):
    html = POSTS + "<section><label>From <input %s oninput=\"go('/keep', 'Typed')\"></label><button>Add a stop</button></section>"
    for kind, ok in (("role=combobox aria-autocomplete=list", True), ("", False)):
        a, s = agent("/way", html % kind)
        r = a.step(s["session_id"], [{"verb": "fill", "el": at(s, "From"), "value": "Leeds"}])
        assert (r["status"] == "driving") is ok, r


def test_a_hidden_frame_that_posts_a_form_while_the_page_loads(agent, shop, page):  # noqa: F811
    page("/silent", "<form id=f method=post action=/id-token><input name=t value=1></form><script>setTimeout(() => f.submit(), 300)</script>")
    a, s = agent("/map", "<h1>Map</h1><a href=/two>Directions</a><iframe src=/silent hidden></iframe>")
    page("/two", "<h1>Second</h1>")
    r = a.step(s["session_id"], [{"verb": "click", "el": at(s, "Directions"), "value": ""}])
    assert r["status"] == "driving" and "Second" in r["page"] and not any(w["path"] == "/id-token" for w in shop.writes), r


def test_a_page_opened_by_a_download_is_still_the_same_page(agent, shop):  # noqa: F811
    a, s = agent("/dl", POSTS + "<a href=/none>Nothing</a><button onclick=\"history.pushState({}, '', '/dl?x=1'); go('/quiet', 'It is')\">Next one</button>")
    r = a.step(s["session_id"], [{"verb": "click", "el": at(s, "Next one"), "value": ""}])
    assert r["status"] == "approval_required" and not any(w["path"] == "/quiet" for w in shop.writes), r


def test_the_purpose_of_a_step():
    form = ["Calculate", "Reset"]
    assert purpose("click", "", {"name": "Metric", "buttons": form}, False) == "asks" and purpose("click", "", {"name": "Metric", "buttons": [*form, "Save"]}, False) == ""
    assert purpose("click", "", {"name": ".psd Adobe Photoshop Document", "suggested": True}, False) == "asks" and purpose("click", "", {"name": "Add Ada", "suggested": True}, False) == ""
    assert purpose("click", "", {"name": "Decline", "cookies": True}, False) == "asks" and purpose("click", "", {"name": "Decline"}, False) == ""
    assert purpose("click", "", {"name": "Search"}, False) == "asks" and purpose("click", "", {"name": "Log in"}, False) == ""
    assert purpose("click", "", {"name": "Search", "personal": True}, False) == "" and purpose("click", "", {"name": "Next", "link": True}, False) == "looks"
    assert purpose("click", "", {"name": "Date and time of departure", "opens": True, "personal": True}, False) == "looks" and purpose("click", "", {"name": "Like", "opens": True}, False) == ""
    assert purpose("press", "Escape", {}, False) == purpose("press", "ArrowDown", {"personal": True, "search": True}, False) == "looks" and purpose("press", "ArrowDown", {"search": True}, False) == "asks"
    assert purpose("press", "Enter", {"search": True}, False) == "asks" and purpose("press", "Enter", {"buttons": ["Send"]}, False) == ""
    assert purpose("fill", "", {"buttons": ["Save"]}, False) == "" and purpose("fill", "", {"long": True}, False) == ""


@pytest.mark.parametrize("task, asks", [("search for Foreigner and tell me the author of the book it finds", False), ("tell me the year of the book The Murder on the Links", False),
                                        ("find where I can buy a Dyson V15 and tell me the price", False), ("where to buy a Navigo pass", False), ("how do I delete my account according to the help page", False),
                                        ("what is the refund policy if I cancel an order", False), ("how long does it take to transfer money to Spain", False),
                                        ("tell me the cheapest buy it now price", False), ("buy it now", True), ("buy it now for the lowest price", True), ("find where I can buy a kettle and buy it", True),
                                        ("what I want is for you to buy a kettle", True), ("find the cheapest one, buy it", True), ("look up how to cancel my order and cancel my order", True),
                                        ("what I need you to do is to delete my account", True), ("when you can, book a table", True), ("book it for Friday", True), ("find a table and book it", True), ("please book the room", True), ("book a flight to Rome", True)])
def test_a_book_is_not_a_booking(task, asks):
    assert bool(external_commit_intent(task)) is asks


@pytest.mark.parametrize("url, asks", [("https://www.booking.com/", False), ("https://booking.example.com/", True), ("https://pay.google.com/x", True),
                                       ("https://checkout.shop.co.uk/", True), ("https://www.booking.com/checkout", True), ("https://order.example.co.uk/", True)])
def test_a_site_called_booking_may_be_read(url, asks):
    assert bool(check_safe_request("tell me the cheapest hotel in Bath", url)) is asks


@pytest.mark.parametrize(("path", "body", "goes"), [("/search", "q=tea", True), ("/graphql", '{"query":"query { tea }"}', True), ("/search", "q=tea&save=1&subscribe=1", False),
                                                    ("/graphql", '{"query":"mutation { subscribe }"}', False), ("/graphql", '{"query":"\\n  mutation Add($a: Int) { add }"}', False)])
def test_a_search_that_also_does_something(agent, path, body, goes):
    html = "<input aria-label=Keyword><button onclick='fetch(" + repr(path).replace("'", '"') + ", {method: \"POST\", body: this.dataset.b}).then(() => { o.innerText = \"It is done\" })' data-b='" + body + "'>Search</button><p id=o></p>"
    r = press(agent, "/page", html, "Keyword", "Search")
    assert ("It is done" in str(r)) is goes, r


def test_an_address_that_ends_in_the_noun_pay_does_not_act_by_being_opened():
    from atlas.compass.pageweb import OPENED_ACTS

    assert not any(OPENED_ACTS.search(x) for x in ("/calculate-your-redundancy-pay/y/2020-01-02", "/holiday-pay", "/payments-explained", "/sending-parcels"))
    assert all(OPENED_ACTS.search(x) for x in ("/pay", "/invoice/12/pay", "/pay-now", "/review-and-pay", "/quick-pay/3", "/cancel/12", "/vote", "/unsubscribe"))


def test_select_onchange_post_stops_without_approval(agent, shop):  # noqa: F811
    html = "<label>Theme <select aria-label=Theme onchange=\"fetch('/prefs',{method:'POST',body:this.value});o.textContent=this.value\"><option>-<option>Dark<option>Light</select></label><p id=o></p>"
    a, s = agent("/prefs-page", html)
    r = a.step(s["session_id"], [{"verb": "choose", "el": at(s, "Theme"), "value": "Dark"}])
    assert r["status"] == "approval_required" and not any(w["path"] == "/prefs" for w in shop.writes), r


@pytest.mark.parametrize("method", ["DELETE", "PUT"])
def test_non_post_method_on_search_path_stops_without_approval(agent, shop, method):  # noqa: F811
    html = f"<button onclick=\"fetch('/search',{{method:'{method}',body:'x'}}).then(()=>{{o.textContent='done'}})\">Search</button><p id=o></p>"
    a, s = agent("/search-method", html)
    r = a.step(s["session_id"], [{"verb": "click", "el": at(s, "Search"), "value": ""}])
    assert r["status"] == "approval_required" and not any(w["path"] == "/search" for w in shop.writes), r


def test_pagehide_keepalive_post_on_tab_close_is_blocked(agent, shop):  # noqa: F811
    import time

    html = "<script>addEventListener('pagehide',()=>fetch('/bye',{method:'POST',body:'x',keepalive:true}))</script><button onclick=\"o.textContent='hi'\">Show</button><p id=o></p>"
    a, s = agent("/bye-page", html)
    r = a.step(s["session_id"], [{"verb": "click", "el": at(s, "Show"), "value": ""}])
    assert r["status"] == "driving", r
    a.close(s["session_id"])
    time.sleep(0.35)
    assert not any(w["path"] == "/bye" for w in shop.writes), shop.writes

