"""After what was sent may Browser Use start the task again? After a search, a filter or a visitor count, yes. After what may be a deed, no."""
import pytest

from benchmarks.actions_v1 import fixture
from compass.browser_use import FallbackOutcome
from compass.guards import asks_for_a_deed
from tests.test_compass_actions import Actor, _eng
from tests.test_compass_several import shop  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore")
POST = "fetch('/p',{method:'POST',body:'x'}).then(()=>o.textContent='Done')"
CLICK, LOOK = lambda role, name: {"steps": [("click", (role, name), "")]}, {"steps": [("click", ("link", "More"), "")]}  # noqa: E731
OVER = {"impossible": "it is not shown"}


@pytest.mark.parametrize("html, turns, handed", [
    (f"<label><input type=checkbox onchange=\"{POST}\">Royal assent received</label>", [CLICK("checkbox", "Royal assent received")], True),
    (f"<form><button type=button>Next month</button><label><input type=checkbox onchange=\"{POST}\">Senate</label></form>", [CLICK("checkbox", "Senate")], True),
    (f"<label>Chamber<select onchange=\"{POST}\"><option>All<option>Senate</select></label>", [{"steps": [("choose", ("combobox", "Chamber"), "Senate")]}], True),
    (f"<button onclick=\"{POST}\">Search</button>", [CLICK("button", "Search")], True),
    (f"<script>addEventListener('load',()=>{POST})</script>", [LOOK], True),
    ("<a href='#' onclick=\"event.preventDefault();location='/bills2'\">39th Parliament</a>", [CLICK("link", "39th Parliament")], True),
    (f"<a href='#' onclick=\"event.preventDefault();{POST}.then(()=>location='/bills2')\">39th Parliament</a>", [CLICK("link", "39th Parliament")], False),
    ("<button onclick=\"location='/bills2'\">Place order</button>", [CLICK("button", "Place order")], False),
    (f"<button onclick=\"{POST}\">Add to basket</button>", [CLICK("button", "Add to basket")], False),
    (f"<a href=/cart onclick=\"event.preventDefault();{POST}\">Add to cart</a>", [CLICK("link", "Add to cart")], False),
    (f"<button onclick=\"{POST}\">Go ahead</button>", [CLICK("button", "Go ahead")], False),
    (f"<button onclick=\"setTimeout(()=>{POST},2500)\">Reserve it</button>", [CLICK("button", "Reserve it"), {"steps": [("wait", None, "3")]}], False),
    (f"<form onsubmit=\"event.preventDefault();{POST}\"><label>E-mail<input type=email></label><label><input type=checkbox onchange=\"{POST}\">News</label><button>OK</button></form>",
     [CLICK("checkbox", "News")], False),
    (f"<form onsubmit=\"event.preventDefault();{POST}\"><label><input type=checkbox onchange=\"{POST}\">Green</label><button>Order now</button></form>", [CLICK("checkbox", "Green")], False),
], ids=["a filter to tick", "a filter beside a calendar", "a filter to choose from", "a search", "a visitor count", "what the next page posts", "a post and then the next page", "an order that the next page posts", "a basket", "a link that posts", "an unknown button", "a late post", "beside an e-mail address", "part of an order"])
def test_only_what_may_be_a_deed_stops_the_handover(tmp_path, shop, monkeypatch, html, turns, handed):  # noqa: F811
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/bills", ("Bills", f"<h1>Bills</h1>{html}<p id=o>nothing yet</p><a href='#o'>More</a>"))
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/bills2", ("Bills 2", "<h1>Bills of the 39th</h1><p id=o></p>" + ("" if ".then(()=>location" in html else f"<script>addEventListener('load',()=>{POST})</script>")))
    asked = []

    def hand_over(task, url, **kw):
        asked.append(task)
        return FallbackOutcome(ok=True, answer="245", visited_urls=[], final_url=url, elapsed_s=0.1, model_calls=1, usd=0.0)

    eng = _eng(tmp_path, Actor([*turns, OVER, OVER, OVER]))
    r = eng.act(f"On {shop.url}/bills how many days did the longest bill take?", f"{shop.url}/bills", fallback_runner=hand_over, commit_approved=True)
    eng.close()
    assert bool(asked) == handed and r.answer == ("245" if handed else None) and len(shop.writes) == 1, (r.reason, shop.writes)
    assert handed or "after sending data" in r.reason


def test_a_task_that_is_a_deed_is_never_started_again(tmp_path, shop, monkeypatch):  # noqa: F811
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/bills", ("Bills", f"<h1>Bills</h1><button onclick=\"{POST}\">Search</button><p id=o></p>"))
    eng = _eng(tmp_path, Actor([CLICK("button", "Search"), OVER, OVER, OVER]))
    r = eng.act("Subscribe to the newsletter on bills and tell me what it says", f"{shop.url}/bills", fallback_runner=lambda *a, **k: 1 / 0, commit_approved=True)
    eng.close()
    assert "after sending data" in r.reason


@pytest.mark.parametrize("task, deed", [
    ("Order two lamps and tell me the total", True), ("Please send the form and give me the number", True), ("Follow this page and say what it shows", True),
    ("How many bills got royal assent?", False), ("canada 41st parliament: longest senate bill, days?", False), ("In which order did the kings reign?", False)])
def test_which_tasks_are_deeds(task, deed):
    assert asks_for_a_deed(task, "https://example.org/") == deed
