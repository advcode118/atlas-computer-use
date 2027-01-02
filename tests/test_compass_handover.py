"""After what was sent may Browser Use start the task again? After a search, a filter or a visitor count, yes; after anything that may be a deed,
no. Only the request itself tells: names do not ("In den Warenkorb", "Get tickets"), and a deed may be sent long after the click."""
from http.server import BaseHTTPRequestHandler
from types import SimpleNamespace

import pytest

from benchmarks.actions_v1 import fixture
from compass.actions import no_deed
from compass.browser_use import FallbackOutcome
from compass.spend import AuthenticationError, BudgetExceeded
from tests.test_compass_actions import Actor, _eng
from tests.test_compass_several import shop  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore")
SITE = "https://www.parl.ca"


def sent(url, body="", kind="fetch", method="POST"):
    return SimpleNamespace(url=url if url.startswith("http") else SITE + url, method=method, resource_type=kind, post_data=body, frame=SimpleNamespace(url=SITE + "/bills"))


@pytest.mark.parametrize("url", ["/legisinfo/en/searchResults?parlsession=39-2", "/legisinfo/en/searchRefiners", "/index/_msearch", "/api/autocomplete",
                                 "/cdn-cgi/challenge-platform/h/g/jsd/oneshot/17", "/~partytown/proxytown", "/wp-json/complianz/v1/track", "/stats/matomo.php", "https://bam.eu01.nr-data.net/jserrors/1/NRJS-09", "https://ad.doubleclick.net/x",
                                 "https://region1.google-analytics.com/g/collect"])
def test_what_is_only_a_question_or_a_count(url):
    assert no_deed(sent(url)) and no_deed(sent(url, "q=order of the phoenix")) and no_deed(sent(url, '{"term": "book prices"}'))
    assert not no_deed(sent(url, kind="document")) and not any(no_deed(sent(url, method=m)) for m in ("PUT", "PATCH", "DELETE"))


@pytest.mark.parametrize("url, body", [
    # addresses that sound like a question or a count, and where real sites take orders, messages and votes
    ("/p", ""), ("/search", "q=pay+gap"), ("/search", "action=add_to_cart"), ("/search?/addToBasket", "id=12"), ("/search.data", "intent=addToCart"), ("/Search.aspx", "__EVENTTARGET=b"),
    ("/search.xhtml", "javax.faces.ViewState=1"), ("/search/12/hold", ""), ("/search/cart/add", ""), ("/executive-search/", "input_3=hi"), ("/submit-query", "msg=hi"), ("/research/apply", ""),
    ("/product/water-filter-jug/", "add-to-cart=12"), ("/product/google-pixel/", "add-to-cart=12"), ("/product/rum/", "add-to-cart=12"), ("/find-a-doctor/request", ""),
    ("/api/track/12/rate", "5"), ("/tracking/12/notify", "mail=a@b.org"), ("/api/v1/playlists/42/track", "{}"), ("/tracking", "[12]"), ("/events", "title=x"), ("/stats", ""),
    ("/api/marketing-consent", "mail=a@b.org"), ("/graphql", '{"operationName": "AddToCart"}'), ("/wp-admin/admin-ajax.php", "action=load_more"), ("/suggestions", "text=x"),
    ("/searchResults", '{"query": "mutation { add }"}'), ("/checkout/searchResults", ""),
    ("https://www.googleapis.com/calendar/v3/calendars/primary/events", '{"summary": "x"}'), ("https://api.eventbriteapi.com/v3/events/9/orders/", "{}"), ("https://formspree.io/f/abc", ""),
    ("https://payments.partner.io/v1/collect/order", "{}"), ("https://sentry.io/api/embed/error-page/", "comments=hi"), ("https://insights.hotjar.com/api/v2/survey/3", "{}")])
def test_in_doubt_it_is_a_deed(url, body):
    assert not no_deed(sent(url, body))


def test_a_results_page_that_posts_to_itself_may_be_a_shop():
    request = sent("/search-results", "add-to-cart=12")
    assert no_deed(request)
    request.frame.url = SITE + "/search-results?q=lamp"
    assert not no_deed(request)


SEND = "fetch('%s',{method:'POST',body:'x'}).then(()=>o.textContent='Done')"
CLICK, WAIT, OVER = (lambda role, name: {"steps": [("click", (role, name), "")]}), (lambda s: {"steps": [("wait", None, s)]}), {"impossible": "it is not shown"}


@pytest.mark.parametrize("html, turns, handed", [
    ("<label><input type=checkbox onchange=\"%s\">Royal assent received</label>" % (SEND % "/searchResults"), [CLICK("checkbox", "Royal assent received")], True),
    ("<script>addEventListener('load',()=>%s)</script>" % (SEND % "/p"), [CLICK("link", "More")], True),
    ("<button onclick=\"fetch('http://127.0.0.1:47999/p',{method:'POST',body:'x',mode:'no-cors'}).catch(()=>0)\">Show all</button>", [CLICK("button", "Show all")], True),
    ("<form action=/p method=post target=_blank><button>Absenden</button></form>", [CLICK("button", "Absenden")], False),
    ("<a href='?add-to-cart=12' onclick=\"event.preventDefault();%s\">In den Warenkorb</a>" % (SEND % "/p"), [CLICK("link", "In den Warenkorb")], False),
    ("<article><button>Comparer</button><button onclick=\"%s\">Ajouter au panier</button></article>" % (SEND % "/p"), [CLICK("button", "Ajouter au panier")], False),
    ("<label><input type=radio onchange=\"%s\">5 stars</label>" % (SEND % "/p"), [CLICK("radio", "5 stars")], False),
    ("<button onclick=\"setTimeout(()=>%s,4500)\">Reserve it</button>" % (SEND % "/p"), [CLICK("button", "Reserve it"), WAIT("1"), WAIT("1"), WAIT("4")], False),
    ("<form action=/p method=post><button>Absenden</button></form>", [CLICK("button", "Absenden")], False),
], ids=["a filter", "sent as the page opens", "a counter that is not there", "a form that opens a tab", "a link that fills the basket",
        "a button beside one that compares", "a vote", "sent late", "a form"])
def test_only_what_may_be_a_deed_stops_the_handover(tmp_path, shop, monkeypatch, html, turns, handed):  # noqa: F811
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/bills", ("Bills", f"<h1>Bills</h1>{html}<p id=o>nothing yet</p><a href='#o'>More</a>"))
    asked = []

    def hand_over(task, url, **kw):
        asked.append(task)
        return FallbackOutcome(ok=True, answer="245", visited_urls=[], final_url=url, elapsed_s=0.1, model_calls=1, usd=0.0)

    eng = _eng(tmp_path, Actor([*turns, OVER, OVER, OVER]))
    r = eng.act(f"On {shop.url}/bills how many days did the longest bill take?", f"{shop.url}/bills", fallback_runner=hand_over, commit_approved=True)
    eng.close()
    assert bool(asked) == handed and r.answer == ("245" if handed else None) and len(shop.writes) == ("47999" not in html), (r.reason, shop.writes)
    assert handed or "after sending data" in r.reason and "POST" in r.metadata["no_fallback"]


def test_an_order_whose_answer_may_not_be_shown_was_still_sent(tmp_path, shop, monkeypatch):  # noqa: F811
    """The browser calls it blocked, but what is blocked is the answer."""
    real = BaseHTTPRequestHandler.end_headers

    def end_headers(self):
        if self.command == "POST":
            self.send_header("X-Frame-Options", "DENY")
        real(self)

    monkeypatch.setattr(BaseHTTPRequestHandler, "end_headers", end_headers)
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/bills", ("Bills", "<h1>Bills</h1><iframe name=f width=50 height=50></iframe><form method=post action=/p target=f><button>Absenden</button></form>"))
    eng = _eng(tmp_path, Actor([CLICK("button", "Absenden"), OVER, OVER, OVER]))
    r = eng.act(f"On {shop.url}/bills how many days did the longest bill take?", f"{shop.url}/bills", commit_approved=True,
                fallback_runner=lambda *a, **kw: pytest.fail("started again after an order"))
    eng.close()
    assert len(shop.writes) == 1 and "after sending data" in r.reason


QUESTION = "On {}/bills how many days did the longest bill take?"


def _sends_and_is_stuck(tmp_path, shop, monkeypatch, asks_for, task=QUESTION, **kw):  # noqa: F811
    """A search that posts to an address nobody can judge, as on olimex.com, and then no answer."""
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/bills", ("Bills", "<h1>Bills</h1><form action=/p method=post><input name=q aria-label=Words><button>Search</button></form>"))
    handed, actor = [], Actor([CLICK("button", "Search"), OVER, OVER, OVER])
    actor.asks_for, asked, play = asks_for, [], actor.__call__

    def complete(**k):
        if k.get("tag") == "act_deed":
            asked.append(k["messages"][-1]["content"])
            if isinstance(asks_for, Exception):
                raise asks_for
        return play(**k)

    def hand_over(task, url, **k):
        handed.append(task)
        return FallbackOutcome(ok=True, answer="245", visited_urls=[], final_url=url, elapsed_s=0.1, model_calls=1, usd=0.0)

    eng = _eng(tmp_path, complete)
    r = eng.act(task.format(shop.url), f"{shop.url}/bills", fallback_runner=hand_over, commit_approved=True, **kw)
    eng.close()
    assert len(shop.writes) == 1
    return r, handed, asked


def test_a_task_that_only_asks_is_handed_over_whatever_was_sent(tmp_path, shop, monkeypatch):  # noqa: F811
    r, handed, asked = _sends_and_is_stuck(tmp_path, shop, monkeypatch, "answer")
    assert r.answer == "245" and len(handed) == len(asked) == 1
    assert "nothing yet" not in asked[0] and "Bills" not in asked[0], "only the user's words are judged, never the page's"


@pytest.mark.parametrize("asks_for", ["deed", "", None, "Answer", ["answer"], {"answer": 1}, ValueError("cut off")], ids=str)
def test_in_doubt_the_task_asks_for_a_deed(tmp_path, shop, monkeypatch, asks_for):  # noqa: F811
    r, handed, asked = _sends_and_is_stuck(tmp_path, shop, monkeypatch, asks_for)
    assert not handed and len(asked) == 1 and r.answer is None and "after sending data" in r.reason


@pytest.mark.parametrize("task", ["Buy the lamp on {}/bills and tell me the total", "Subscribe to the list on {}/bills. How many readers has it?"])
def test_a_task_that_begins_with_a_deed_is_not_even_asked_about(tmp_path, shop, monkeypatch, task):  # noqa: F811
    r, handed, asked = _sends_and_is_stuck(tmp_path, shop, monkeypatch, "answer", task)
    assert not handed and not asked and "after sending data" in r.reason


def test_nobody_is_asked_when_there_is_no_one_to_hand_over_to(tmp_path, shop, monkeypatch):  # noqa: F811
    r, handed, asked = _sends_and_is_stuck(tmp_path, shop, monkeypatch, "answer", fallback=False)
    assert not handed and not asked and r.answer is None


def test_in_a_session_another_browser_does_not_know_what_was_done(tmp_path, shop, monkeypatch):  # noqa: F811
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/bills", ("Bills", "<h1>Bills</h1><form action=/p method=post><button>Search</button></form>"))
    actor = Actor([CLICK("button", "Search"), OVER, OVER, OVER])
    actor.asks_for = "answer"
    eng = _eng(tmp_path, actor)
    with eng.session(f"{shop.url}/bills", commit_approved=True) as live:
        r = live.act("What is the total now?", fallback=True, fallback_runner=lambda *a, **kw: pytest.fail("another browser has another basket"))
    eng.close()
    assert len(shop.writes) == 1 and "after sending data" in r.reason


def test_a_refused_key_still_says_that_something_was_sent(tmp_path, shop, monkeypatch):  # noqa: F811
    class RefusedAfterSend(Actor):
        def __call__(self, **kw):
            if self.calls:
                raise AuthenticationError("OpenAI HTTP 401: no such key")
            return super().__call__(**kw)

    monkeypatch.setitem(
        fixture.EXTRA_PAGES,
        "/kit",
        ("Kit", "<h1>Kit</h1><button onclick=\"fetch('/order',{method:'POST'}).then(()=>o.textContent='Thanks')\">Add to basket</button><p id=o></p>"),
    )
    eng = _eng(tmp_path, RefusedAfterSend([CLICK("button", "Add to basket")]))
    try:
        r = eng.act(
            f"On {shop.url}/kit what is the total?",
            f"{shop.url}/kit",
            commit_approved=True,
            fallback=True,
            fallback_runner=lambda *a, **kw: pytest.fail("must not hand over after auth error"),
        )
    finally:
        eng.close()
    assert len(shop.writes) == 1 and r.answer is None
    assert r.status == "unsure", f"got status={r.status!r}, reason={r.reason!r}, meta={r.metadata!r}"
    assert "after sending data" in (r.reason or ""), f"sent warning dropped: reason={r.reason!r}"
    assert "no_fallback" in (r.metadata or {}), f"no_fallback metadata dropped: {r.metadata!r}"


def test_no_money_for_the_question_still_says_that_something_was_sent(tmp_path, shop, monkeypatch):  # noqa: F811
    monkeypatch.setitem(
        fixture.EXTRA_PAGES,
        "/bills",
        ("Bills", "<h1>Bills</h1><form action=/p method=post><button>Search</button></form>"),
    )
    actor = Actor([CLICK("button", "Search"), OVER, OVER, OVER])
    play = actor.__call__

    def complete(**kw):
        if kw.get("tag") == "act_deed":
            raise BudgetExceeded("budget exhausted on act_deed")
        return play(**kw)

    eng = _eng(tmp_path, complete)
    try:
        r = eng.act(
            f"On {shop.url}/bills how many days did the longest bill take?",
            f"{shop.url}/bills",
            commit_approved=True,
            fallback=True,
            fallback_runner=lambda *a, **kw: FallbackOutcome(ok=True, answer="245", visited_urls=[], final_url="", elapsed_s=0.1, model_calls=1, usd=0.0),
        )
    finally:
        eng.close()
    assert len(shop.writes) == 1 and r.answer is None
    assert r.status == "unsure", f"got status={r.status!r}, reason={r.reason!r}, meta={r.metadata!r}"
    assert "after sending data" in (r.reason or ""), f"sent warning dropped: reason={r.reason!r}"
