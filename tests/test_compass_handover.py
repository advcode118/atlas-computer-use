"""After what was sent may Browser Use start the task again? After a search, a filter or a visitor count, yes; after anything that may be a deed,
no. Only the request itself tells: names do not ("In den Warenkorb", "Get tickets"), and a deed may be sent long after the click."""
from http.server import BaseHTTPRequestHandler
from types import SimpleNamespace

import pytest

from benchmarks.actions_v1 import fixture
from compass.actions import no_deed
from compass.browser_use import FallbackOutcome
from tests.test_compass_actions import Actor, _eng
from tests.test_compass_several import shop  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore")
SITE = "https://www.parl.ca"


@pytest.mark.parametrize("url, body, kind, same", [
    ("/legisinfo/en/searchResults?parlsession=39-2", "{}", "xhr", True), ("/legisinfo/en/searchRefiners", "", "xhr", True), ("/search", "q=pay+gap", "document", True),
    ("/api/filter", "", "fetch", False), ("/index/_msearch", "{}", "fetch", True), ("/cdn-cgi/challenge-platform/h/g/jsd/oneshot/17", "", "xhr", True),
    ("/wp-json/complianz/v1/track", "", "fetch", True), ("https://bam.eu01.nr-data.net/jserrors/1/NRJS-09", "", "xhr", True), ("https://ad.doubleclick.net/x", "x", "fetch", True),
    ("/p", "", "fetch", False), ("/research/apply", "", "fetch", False), ("/events", "title=x", "fetch", False), ("/stats", "", "fetch", False), ("/track", "", "document", False),
    ("/search/cart/add", "", "fetch", False), ("/search/saved", "", "fetch", False), ("/search", "action=add_to_cart&id=3", "fetch", False), ("/search?do=vote", "", "fetch", False),
    ("/search", '{"query": "mutation { add }"}', "fetch", False), ("/graphql", '{"operationName": "AddToCart"}', "fetch", False), ("/suggestions", "text=x", "fetch", False),
    ("/wp-admin/admin-ajax.php", "action=load_more", "fetch", False), ("https://formspree.io/f/abc", "", "fetch", False), ("/find-a-doctor/request", "", "fetch", False)])
def test_what_is_only_a_question_or_a_count(url, body, kind, same):
    full = url if url.startswith("http") else SITE + url
    assert no_deed(SimpleNamespace(url=full, method="POST", resource_type=kind, post_data=body, frame=SimpleNamespace(url=SITE + "/bills"))) == same


@pytest.mark.parametrize("url, body, head", [
    ("/product/water-filter-jug/", "quantity=1&add-to-cart=12", {}), ("/submit-query", "msg=hi", {}), ("/executive-search/", "input_3=hi", {}), ("/search/12/hold", "", {}),
    ("/Search.aspx", "__EVENTTARGET=ctl00%24btnReserve", {}), ("/search", "[12]", {"next-action": "7f3a"}), ("/search?/addToBasket", "id=12", {}), ("/search", "email=a%40b.org", {}),
    ("/search", '------x\r\nContent-Disposition: form-data; name="action"\r\n\r\nadd_to_cart', {"content-type": "multipart/form-data; boundary=x"}),
    ("/search.xhtml", "javax.faces.ViewState=-88%3A12&list%3A3%3Aj_idt45=", {}), ("/Search.aspx", "__VIEWSTATE=dDw&ctl00%24grid%24ctl03%24b1=1", {}),
    ("/product/google-pixel/", "add-to-cart=12&quantity=1", {}), ("/product/pixel/", "add-to-cart=12", {}), ("/product/eye-track", "add-to-cart=12", {}),
    ("/api/track/12/rate", "5", {}), ("/tracking/12/notify", "mail=a@b.org", {}), ("/api/marketing-consent", "mail=a@b.org", {}),
    ("https://sentry.io/api/embed/error-page/", "comments=hi", {}), ("https://insights.hotjar.com/api/v2/survey/3", "{}", {})])
def test_a_deed_at_an_address_that_sounds_like_a_search_or_a_count(url, body, head):
    full = url if url.startswith("http") else SITE + url
    assert not no_deed(SimpleNamespace(url=full, method="POST", resource_type="fetch", post_data=body, headers=head, frame=SimpleNamespace(url=SITE + "/bills")))


def test_a_search_stays_one_whatever_is_looked_for():
    for body in ("sortOrder=asc", "q=order of the phoenix", '{"term": "book prices", "page": 2}'):
        assert no_deed(SimpleNamespace(url=SITE + "/search", method="POST", resource_type="fetch", post_data=body, headers={}, frame=SimpleNamespace(url=SITE)))


def test_a_lookup_that_changes_something_is_a_deed():
    for method in ("PUT", "PATCH", "DELETE"):
        for path in ("/search", "/track"):
            assert not no_deed(SimpleNamespace(url=SITE + path, method=method, resource_type="fetch", post_data="", frame=SimpleNamespace(url=SITE)))


SEND = "fetch('%s',{method:'POST',body:'x'}).then(()=>o.textContent='Done')"
CLICK, WAIT, OVER = (lambda role, name: {"steps": [("click", (role, name), "")]}), (lambda s: {"steps": [("wait", None, s)]}), {"impossible": "it is not shown"}


@pytest.mark.parametrize("html, turns, handed", [
    ("<label><input type=checkbox onchange=\"%s\">Royal assent received</label>" % (SEND % "/searchResults"), [CLICK("checkbox", "Royal assent received")], True),
    ("<script>addEventListener('load',()=>%s)</script>" % (SEND % "/cdn-cgi/rum"), [CLICK("link", "More")], True),
    ("<script>addEventListener('load',()=>fetch('http://127.0.0.1:47999/p',{method:'POST',body:'x',mode:'no-cors'}).catch(()=>0))</script>", [CLICK("link", "More")], True),
    ("<script>addEventListener('load',()=>fetch('http://127.0.0.1:47999/p',{method:'POST',body:new Uint8Array([31,139,8,0,255,254]),mode:'no-cors'}).catch(()=>0))</script>",
     [CLICK("link", "More")], True),
    ("<a href='?add-to-cart=12' onclick=\"event.preventDefault();%s\">In den Warenkorb</a>" % (SEND % "/p"), [CLICK("link", "In den Warenkorb")], False),
    ("<article><button>Comparer</button><button onclick=\"%s\">Ajouter au panier</button></article>" % (SEND % "/p"), [CLICK("button", "Ajouter au panier")], False),
    ("<label><input type=radio onchange=\"%s\">5 stars</label>" % (SEND % "/p"), [CLICK("radio", "5 stars")], False),
    ("<button onclick=\"setTimeout(()=>%s,4500)\">Reserve it</button>" % (SEND % "/p"), [CLICK("button", "Reserve it"), WAIT("1"), WAIT("1"), WAIT("4")], False),
    ("<form action=/p method=post><button>Absenden</button></form>", [CLICK("button", "Absenden")], False),
], ids=["a filter", "a visitor count", "a counter that is not there", "the same, packed", "a link that fills the basket", "a button beside one that compares", "a vote", "sent late", "a form"])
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
