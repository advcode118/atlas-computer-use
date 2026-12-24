"""How long a replay waits. It may go on from a page that is still loading only where the next address is certain and nothing on
that page can still matter; and the page an answer is read from has to stand still as long as ever."""
from __future__ import annotations

import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, urlsplit

import pytest

from compass.act_agent import AgentActions
from compass.act_runner import ActionRunner
from compass.actions import Tab, known_address
from tests.test_compass_actions import Actor, _eng
from atlas.compass.pageweb import BrowserChoice, BrowserThread, Web

pytestmark = pytest.mark.filterwarnings("ignore")

FILLER = "".join(f"<p>Paragraph {n} about the shop and what it has to say of itself.</p>" for n in range(12))
SLOW = "<script src='/slow.js'></script>"  # nothing after it is read before it is here
SLOW_S = 2.5


@pytest.fixture
def site():
    up = []

    def start(pages, slow_js=""):
        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):  # noqa: N802
                at = urlsplit(self.path)
                js = at.path == "/slow.js"
                if js:
                    time.sleep(srv.slow)
                got = slow_js if js else pages(at.path, dict(parse_qsl(at.query)), self.headers.get("Cookie") or "")
                body = (got if js or not got.startswith("<") else f"<!doctype html><meta charset=utf-8><title>Page</title>{got}").encode()
                try:
                    self.send_response(200)
                    self.send_header("Content-Type", "text/javascript" if js else "text/html")
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                except OSError:  # the page was left
                    pass
            do_POST = do_GET
        srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        srv.slow, srv.url = 0.0, f"http://127.0.0.1:{srv.server_port}"
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        up.append(srv)
        return srv
    yield start
    for srv in up:
        srv.shutdown()


def _learn(tmp_path, srv, task, value, steps, line):
    turns = [{"steps": [s]} for s in steps]
    eng = _eng(tmp_path, Actor([*turns, {"done": True, "answer": line.split(": ")[1], "evidence": line, "params": {"thing": value}}]))
    got = eng.act(task.format(thing=value), srv.url + "/", fallback=False)
    assert got.learned, got.reason
    return eng


def _again(eng, srv, task, value):
    """The answer of a repeat with no model, and how long it took."""
    eng._call_llm = lambda *a, **k: pytest.fail("the model was asked")
    t0 = time.monotonic()
    got = eng.act(task.format(thing=value), srv.url + "/", fallback=False)
    return got.answer, time.monotonic() - t0


def _shop(path, q, cookie):
    if path == "/":
        return f"<h1>Shop</h1><a href='/p/tea'>tea</a> <a href='/p/jam'>jam</a>{FILLER}{SLOW}<p>end</p>"
    return f"<h1>{path[3:]}</h1><p>Price: {len(path) * 7 + ord(path[-1])}</p><p>Delivered within three days.</p>"


@pytest.mark.parametrize("step", [("click", ("link", "tea"), ""), ("goto", None, "/p/tea")])
def test_a_known_address_is_opened_while_the_start_page_still_loads(tmp_path, site, step):
    srv = site(_shop)
    task = "Find the price of {thing}"
    if step[0] == "goto":
        step = ("goto", None, srv.url + "/p/tea")
    eng = _learn(tmp_path, srv, task, "tea", [step], "Price: 139")
    srv.slow = SLOW_S
    answer, took = _again(eng, srv, task, "jam")
    assert answer == "151" and took < SLOW_S


def test_a_page_that_keeps_what_was_typed_is_not_left_before_it_has(tmp_path, site):
    """The page after the postcode notes the shop in a script at its end; the price goes by that note."""
    def pages(path, q, cookie):
        if path == "/":
            return "<h1>Shop</h1><form action=/near><label>Postcode <input name=zip></label><button>Find store</button></form>"
        if path == "/near":
            return f"<h1>Store {q['zip']}</h1><a href='/p/tea'>tea</a> <a href='/p/jam'>jam</a>{FILLER}{SLOW}"
        return f"<h1>{path[3:]}</h1><p>Price: {(20 if 'near=1' in cookie else 90) + len(path)}</p><p>Delivered within three days.</p>"
    srv = site(pages, "document.cookie='near=1;path=/'")
    task = "Find the price of {thing} at the store near 10001"
    eng = _learn(tmp_path, srv, task, "tea", [("fill", ("textbox", "Postcode"), "10001"), ("click", ("button", "Find store"), ""), ("click", ("link", "tea"), "")], "Price: 26")
    srv.slow = 1.0
    assert _again(eng, srv, task, "jam")[0] == "26"


def test_a_line_that_the_start_page_shows_too_is_no_answer(tmp_path, site):
    """"Price: 10" stands on every page of the shop. Where the page of the thing gives no price, nothing is said."""
    def pages(path, q, cookie):
        if path == "/":
            return f"<h1>Shop</h1><p>Price: 10</p><a href='/p/tea'>tea</a> <a href='/p/jam'>jam</a>{FILLER}{SLOW}"
        return "<h1>tea</h1><p>Price: 44</p><p>Delivered soon.</p>" if path == "/p/tea" else "<h1>jam</h1><p>Price: 10</p><p>Delivered soon.</p>"
    srv = site(pages)
    task = "Find the price of {thing}"
    eng = _learn(tmp_path, srv, task, "tea", [("click", ("link", "tea"), "")], "Price: 44")
    srv.slow = 1.0
    eng._call_llm = lambda *a, **k: {"json": {"done": False, "steps": [], "answer": "", "impossible": "nothing", "params": []}, "usd": 0.0}
    assert eng.act(task.format(thing="jam"), srv.url + "/", fallback=False).answer is None


def test_an_address_is_known_only_if_nothing_is_left_open():
    link = {"verb": "click", "target": {"role": "link", "name": "{thing}"}, "after": {"url": "/p/{thing}"}}
    assert known_address(link, {"thing": "tea"}) == "/p/tea" and known_address(link, {}) == ""
    assert known_address({**link, "after": {"url": "/p/812"}}, {"thing": "tea"}) == ""  # that was the number of the one it was learned with
    assert known_address({**link, "after": {"url": "/p?q={*}"}}, {"thing": "tea"}) == ""
    assert not any(known_address({**link, **x}, {"thing": "tea"}) for x in ({"sends": True}, {"commits": "Buy"}, {"verb": "fill"}, {"target": {"role": "button", "name": "tea"}}))
    goto = {"verb": "goto", "value": "https://a.com/p/{thing}", "after": {"url": "/p/{thing}"}}
    route = {"start_url": "https://a.com/", "steps": [goto]}
    assert ActionRunner._first_soon(route, {"thing": "tea"})
    assert not ActionRunner._first_soon({**route, "start_url": "https://a.com/?currency=eur"}, {"thing": "tea"})
    assert not ActionRunner._first_soon({**route, "steps": [goto, {**link, "after": {"url": ""}}]}, {"thing": "tea"})  # it comes back to the start page


def test_a_page_at_rest_need_not_come_to_rest_again_but_one_that_moved_must(site):
    srv = site(lambda path, q, cookie: "<h1>Sum</h1><button onclick=\"setTimeout(()=>o.textContent='Sum: 12',400)\">Work out</button><p id=o>Sum: 0</p>")
    web = Web("x " + srv.url, commit_approved=True, fresh=True)
    try:
        tab = Tab(web, srv.url + "/")
        t0 = time.monotonic()
        tab.settle(go_on=True)
        again = time.monotonic() - t0
        t0 = time.monotonic()
        tab.settle()
        assert again < 0.2 < time.monotonic() - t0
        tab.act("click", "button")
        tab.wait_until(lambda _u, t: "12" in t, 3.0)
        t0 = time.monotonic()
        tab.settle(go_on=True)  # it changed since: the whole time once more
        assert time.monotonic() - t0 >= 0.2
        tab.act("click", "button")
        tab._ask, tab.settle = (lambda *a: None), (lambda **k: None)
        tab.act("click", "button")
        assert tab._rest is None  # what stood still before a step says nothing about after it
    finally:
        web.close()


@pytest.mark.parametrize(("late", "most"), [(0, 3.5), (1200, 6.0)])
def test_a_short_page_is_read_once_it_has_loaded_and_stands_still(site, late, most):
    srv = site(lambda path, q, cookie: f"<h1>Swag shop</h1><p id=o>Please sign in to go on</p><script>if({late})setTimeout(()=>o.textContent='Signed in as Ada',{late})</script>")
    web = Web("x " + srv.url)
    try:
        t0 = time.monotonic()
        page = web.browser(srv.url + "/").page()
        assert ("Signed in as Ada" if late else "Please sign in") in page.text and time.monotonic() - t0 < most
    finally:
        web.close()


def test_the_window_kept_ready_is_used_by_one_task_alone(site):
    srv = site(lambda path, q, cookie: f"<h1>Sent: {cookie or 'nothing'}</h1><p id=o></p><script>o.textContent='Here '+navigator.language;document.cookie='who=ada'</script>")
    thread = BrowserThread()

    def visit(choice=None):
        web = Web("x " + srv.url, fresh=True, browser=thread, choice=choice)
        tab = Tab(web, srv.url + "/")
        text, window = tab.state()[1], tab.session._own_context
        web.close()
        return text, window

    def ready():
        return thread.run(lambda _b: thread._spare and thread._spare[2])

    first, one = visit()
    kept = ready()
    second, two = visit()
    assert "Sent: nothing" in first and "Sent: nothing" in second and kept is two is not one
    third, other = visit(BrowserChoice(locale="fr-FR"))
    assert "Here fr-FR" in third and "Sent: nothing" in third and other not in (one, two, kept)


LONG = "".join(f"<p>Line {n} of what the page says about its many things</p>" for n in range(60))


def _agent(tmp_path, srv, task):
    ag = AgentActions(_eng(tmp_path, Actor([])))
    return ag, ag.start(task, srv.url + "/", allow_sends=True)


def test_an_agent_gets_a_page_whose_words_stand_still_and_hears_that_more_may_come(tmp_path, site):
    def pages(path, q, cookie):
        if path == "/slow":
            time.sleep(2.0)
            return "In stock: 12"
        return f"<h1>Shop</h1>{LONG}<p id=o>In stock: 0</p><script>fetch('/slow').then(r=>r.text()).then(t=>o.textContent=t)</script>"
    srv = site(pages)
    ag, out = _agent(tmp_path, srv, "How many are in stock?")
    try:
        assert out["status"] == "driving" and "still be loading" in out["note"], out
        early = ag.done(out["session_id"], "0", "In stock: 0")  # the number was still on its way: it is not proven by what stood there first
        assert early["status"] == "driving" and "not proven" in early["error"] and "In stock: 12" in early["page"]
        assert ag.done(out["session_id"], "12", "In stock: 12")["status"] == "verified"
    finally:
        ag.close(out["session_id"])


def test_a_second_look_waits_for_the_rest_of_the_page(tmp_path, site):
    def pages(path, q, cookie):
        if path == "/slow":
            time.sleep(1.6)
            return "Opening hours: 9 to 5"
        return f"<h1>Library</h1>{LONG}<p id=o></p><script>fetch('/slow').then(r=>r.text()).then(t=>o.textContent=t)</script>"
    srv = site(pages)
    ag, out = _agent(tmp_path, srv, "When is it open?")
    try:
        assert "9 to 5" not in out["page"] and "note" in out
        out = ag.step(out["session_id"], [{"verb": "look", "el": -1, "value": "hours"}])
        assert "9 to 5" in out["page"]
    finally:
        ag.close(out["session_id"])


def test_a_step_within_a_page_waits_for_what_it_asked_for(tmp_path, site):
    def pages(path, q, cookie):
        if path == "/sum":
            time.sleep(0.9)
            return "Sum: 12"
        return (f"<h1>Sums</h1>{LONG}<button onclick=\"fetch('/sum').then(r=>r.text()).then(t=>o.textContent=t)\">Work out</button><p id=o>Sum: 0</p>")
    srv = site(pages)
    ag, out = _agent(tmp_path, srv, "What is the sum?")
    try:
        el = next(e["i"] for e in ag._sessions[out["session_id"]].obs["els"] if e["name"] == "Work out")
        assert "Sum: 12" in ag.step(out["session_id"], [{"verb": "click", "el": el}])["page"]
    finally:
        ag.close(out["session_id"])


def test_what_a_page_sends_as_it_loads_is_not_taken_for_the_work_of_a_step(tmp_path, site):
    def pages(path, q, cookie):
        if path == "/slow":
            time.sleep(0.8)
            return "ok"
        return (f"<h1>Rates</h1>{LONG}<label>Rate <input oninput=\"o.textContent='Rate: '+this.value\"></label><p id=o></p>"
                "<script>fetch('/slow').then(()=>fetch('/settings/save',{method:'POST',body:'x'}).catch(()=>0))</script>")
    ag = AgentActions(_eng(tmp_path, Actor([])))
    out = ag.start("Which rate is shown for 850?", site(pages).url + "/")
    try:
        box = next(e["i"] for e in ag._sessions[out["session_id"]].obs["els"] if e["role"] == "textbox")
        out = ag.step(out["session_id"], [{"verb": "fill", "el": box, "value": "850"}])
        assert out["status"] == "driving" and "Rate: 850" in out["page"], out
    finally:
        ag.close(out.get("session_id") or "")


def test_a_page_goes_on_loading_while_the_agent_thinks(tmp_path, site):
    asked = []

    def pages(path, q, cookie):
        if path != "/":
            asked.append(path)
            time.sleep(0.4)
            return "ok"
        return f"<h1>Rates</h1>{LONG}<p id=o></p><script>(async()=>{{for(const p of ['/one','/two','/three'])await(await fetch(p)).text();o.textContent='Rate: 850'}})()</script>"
    ag = AgentActions(_eng(tmp_path, Actor([])))
    out = ag.start("What is the rate?", site(pages).url + "/")
    try:
        assert "850" not in out["page"]
        time.sleep(2.0)
        assert asked == ["/one", "/two", "/three"]
        t0 = time.monotonic()
        out = ag.step(out["session_id"], [{"verb": "look", "el": -1, "value": "rate"}])
        assert "Rate: 850" in out["page"] and time.monotonic() - t0 < 1.0
    finally:
        ag.close(out["session_id"])


def test_what_waits_for_a_yes_when_the_window_closes_is_not_sent(site):
    posted = []

    def pages(path, q, cookie):
        posted.extend([path] if path == "/late" else [])
        return "<h1>Sums</h1><button onclick=\"setTimeout(()=>fetch('/late',{method:'POST',body:'x'}),700)\">Work out the sum of these</button>"
    srv = site(pages)
    web = Web("x " + srv.url, fresh=True)
    web._sends_nothing = True
    tab = Tab(web, srv.url + "/")
    tab.act("click", "button")
    time.sleep(1.0)  # nobody looks at the page meanwhile
    tab.close()
    time.sleep(0.3)
    web.close()
    assert not posted
