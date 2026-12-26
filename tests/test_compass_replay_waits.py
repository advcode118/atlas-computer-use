"""What was tried to make saved steps and agent use faster, and the ways it went wrong: a page handed over, left or read before
it is done. Every page here changes a moment after it first looks finished. Also what may not go out when a window closes."""
from __future__ import annotations

import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, urlsplit

import pytest

from atlas.compass.pageweb import _NO_DATA, Web
from compass.act_agent import AgentActions
from compass.act_runner import site_of
from compass.actions import Tab, _path_matches
from compass.guards import only_reads
from tests.test_compass_actions import Actor, _eng

pytestmark = pytest.mark.filterwarnings("ignore")

LONG = "".join(f"<p>Line {n} of what the page says about its many things</p>" for n in range(60))


@pytest.fixture
def site():
    """``site(pages)``: a server for ``pages(path, query, cookie)``. It keeps what was asked in ``log``."""
    up = []

    def start(pages):
        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def answer(self):
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                at = urlsplit(self.path)
                srv.log.append((self.command, at.path))
                got = pages(at.path, dict(parse_qsl(at.query)), self.headers.get("Cookie") or "")
                cookie = got[1] if isinstance(got, tuple) else ""
                got = got[0] if isinstance(got, tuple) else got
                body = (f"<!doctype html><meta charset=utf-8><title>Page</title>{got}" if got.startswith("<") else got).encode()
                try:
                    self.send_response(302 if got.startswith("-> ") else 200)
                    if got.startswith("-> "):
                        self.send_header("Location", got[3:])
                    self.send_header("Content-Type", "text/javascript" if at.path.endswith(".js") else "text/html" if got.startswith("<") else "text/plain")
                    self.send_header("Cache-Control", "no-store")
                    if cookie:
                        self.send_header("Set-Cookie", cookie)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                except OSError:  # the page was left
                    pass
            do_GET = do_POST = do_PUT = do_DELETE = answer
        srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        srv.daemon_threads = True
        srv.log, srv.slow, srv.url = [], 0.0, f"http://127.0.0.1:{srv.server_port}"
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        up.append(srv)
        return srv
    yield start
    for srv in up:
        srv.shutdown()


def _agent(tmp_path):
    return AgentActions(_eng(tmp_path, Actor([])))


@pytest.mark.parametrize("active", [
    "<script>setTimeout(update, 180); function update(){document.querySelector('p').textContent='Price: 31'}; document.currentScript.remove()</script>",
    """<body onload="setTimeout(() => document.querySelector('p').textContent='Price: 31', 180)">""",
])
def test_plain_document_shortcut_never_carries_over_to_active_content(site, active):
    def pages(path, q, cookie):
        if path == "/":
            return "<h1>Choose a product</h1><a href='/details'>Details</a>"
        return f"{active}<h1>Product details</h1><p>Price: 10</p>"

    srv = site(pages)
    web = Web(srv.url)
    try:
        tab = Tab(web, srv.url)
        assert tab.on(lambda page: page.evaluate("window.__compassPlain"))
        tab.act("click", "a")
        assert "Price: 31" in tab.state()[1]
    finally:
        web.close()


def test_batch_rejects_identical_reload_and_missing_tracker(site, monkeypatch):
    srv = site(lambda *_: "<h1>Regional fares</h1><p>Rome: $11</p>")
    web = Web(srv.url, fresh=True)
    web.basic = None
    try:
        tab = Tab(web, srv.url + "/")
        assert tab.batch_ready()
        with monkeypatch.context() as patch:
            patch.setattr(tab, "_opened_at", time.monotonic() - 16)
            assert not tab.batch_ready()
        with monkeypatch.context() as patch:
            patch.setattr(tab.session, "_busy", None)
            assert not tab.batch_ready()
        tab.on(lambda page: page.evaluate("document.querySelector('p').textContent = 'Rome: $22'"))
        assert not tab.batch_ready()
        tab.on(lambda page: page.reload(wait_until="domcontentloaded"))
        tab.settle()
        assert tab.state() == (tab.start_url, tab.start_text)
        assert not tab.batch_ready()
    finally:
        web.close()


def test_shared_page_probe_checks_box_values_even_when_visible_text_is_unchanged(site):
    srv = site(lambda *_: "<p>Currency converter</p><label>Result<input readonly value='100'></label>")
    web = Web(srv.url, fresh=True)
    try:
        tab = Tab(web, srv.url + "/")
        assert tab.batch_ready()
        tab.on(lambda page: page.evaluate("document.querySelector('input').value = '105'"))
        assert not tab.batch_ready()
    finally:
        web.close()


def test_shared_answer_checks_reject_wrong_columns_old_prices_and_unsettled_numbers(site):
    srv = site(lambda *_: "<h1>Fares</h1><s>$43</s><table><tr><th>City</th><th>Fare</th></tr>"
               "<tr><td>Paris</td><td>$31</td></tr></table><p id=changing></p>")
    web = Web(srv.url, fresh=True)
    try:
        tab = Tab(web, srv.url + "/")
        assert tab.batch_check("$31", False, "fare", ["$31"], ["Paris"])
        assert not tab.batch_check("$31", False, "city", None, [])
        assert not tab.batch_check("$43", False, "", None, [])
        tab.on(lambda p: p.evaluate("document.getElementById('changing').textContent = '$98'"))
        assert not tab.batch_check("$98", False, "", None, [])
    finally:
        web.close()


def test_batch_rejects_a_send_completed_before_dom_ready(site):
    def page(path, *_):
        return ("<p>Regional fares: Rome $11</p><script>const req=new XMLHttpRequest();"
                "req.open('POST','/early',false);req.send('seen')</script>") if path == "/" else "ok"

    srv = site(page)
    web = Web(srv.url, fresh=True)
    try:
        tab = Tab(web, srv.url + "/")
        assert ("POST", "/early") in srv.log
        assert not tab.session._busy and not tab.batch_ready()
    finally:
        web.close()


def test_short_document_is_ready_but_a_pending_navigation_is_not(site, monkeypatch):
    srv = site(lambda path, q, cookie: "<p>Price: 35</p>" if path == "/" else "<p>Price: 42</p>")
    web = Web(srv.url)
    try:
        tab = Tab(web, srv.url)
        start = time.monotonic()
        tab.act("goto", "", srv.url + "/next")
        assert tab.state()[1] == "Price: 42"
        assert time.monotonic() - start < 1.5  # not the 2.5s blank-page timeout

        # No fetch/XHR requests, but another document is still on the way.
        busy = tab.session._busy
        assert not busy
        start = time.monotonic()
        monkeypatch.setattr(busy, "leaving", lambda: time.monotonic() - start < 0.25)
        tab.settle(most_s=0.1)
        assert time.monotonic() - start >= 0.25
    finally:
        web.close()


def _el(ag, out, name):
    return next(e["i"] for e in ag._sessions[out["session_id"]].obs["els"] if e["name"] == name)


def _replayed(tmp_path, srv, task, value, steps, line, other, slow):
    """The answer of a saved route for another value, once the site has become slower."""
    turns = [{"steps": [s]} for s in steps]
    eng = _eng(tmp_path, Actor([*turns, {"done": True, "answer": line.split(": ")[1], "evidence": line, "params": {"thing": value}}]))
    assert eng.act(task.format(thing=value), srv.url + "/", fallback=False).learned
    srv.slow = slow
    got = eng.act(task.format(thing=other), srv.url + "/", fallback=False)
    assert "replay" in str(got.source), got
    return got.answer


# ---- 1: what an element number stands for ------------------------------------------------------------------------------

@pytest.mark.parametrize("made", ["ticket", "box"])
def test_a_number_told_to_the_agent_still_means_the_same_when_a_late_list_has_come(tmp_path, site, made):
    """A list from the last visit is drawn first; the site's own comes 0.9 s later, in the same elements and another order."""
    one = {"ticket": "b=l.children[i]||l.appendChild(document.createElement('button'));b.textContent='Show '+x+' ticket';b.onclick=()=>o.textContent='Shown: '+x",
           "box": "b=l.children[i]||l.appendChild(document.createElement('input'));b.setAttribute('aria-label',x+' value');b.oninput=()=>o.textContent=b.getAttribute('aria-label')+' is '+b.value"}[made]

    def pages(path, q, cookie):
        if path == "/list":
            time.sleep(0.9)
            return "Beta,Alpha"
        return (f"<h1>Things</h1><div id=l></div><p id=o></p>{LONG}<script>const draw=t=>t.split(',').forEach((x,i)=>{{let {one}}});"
                "draw('Alpha,Beta');fetch('/list').then(r=>r.text()).then(draw)</script>")
    ag = _agent(tmp_path)
    out = ag.start("Use the one of Alpha", site(pages).url + "/")
    step = {"verb": "click", "el": _el(ag, out, "Show Alpha ticket")} if made == "ticket" else {"verb": "fill", "el": _el(ag, out, "Alpha value"), "value": "70"}
    time.sleep(1.2)
    page = ag.step(out["session_id"], [step])["page"]
    ag.close(out["session_id"])
    assert ("Shown: Alpha" if made == "ticket" else "Alpha value is 70") in page


# ---- 2: what a page still has to do before it is left --------------------------------------------------------------------

@pytest.mark.parametrize("by", ["script", "fetch", "handler", "middle"])
def test_a_page_is_not_left_before_it_has_set_what_the_next_one_needs(tmp_path, site, by):
    region = "document.cookie='region=uk;path=/'"
    tail = {"script": "<script src='/a.js'></script>", "middle": "<script src='/a.js'></script>", "fetch": "<script>fetch('/session').then(r=>r.text())</script>",
            "handler": "<script defer src='/a.js'></script>"}[by]
    js = {"handler": f"document.querySelectorAll('.s').forEach(a=>a.addEventListener('click',()=>{{{region}}}))"}.get(by, region)

    def pages(path, q, cookie):
        if path in ("/a.js", "/session"):
            time.sleep(srv.slow)
            return js if path == "/a.js" else ("ok", "region=uk; Path=/")
        if path == "/" and by == "middle":
            return f"<h1>Shops</h1><a href='/uk'>UK shop</a>{LONG}"
        if path in ("/", "/uk"):
            return f"<h1>Shop</h1><a class=s href='/p/tea'>tea</a> <a class=s href='/p/jam'>jam</a>{LONG}{tail}"
        return f"<h1>{path[3:]}</h1><p>Price: {(20 if 'region=uk' in cookie else 90) + len(path)}</p><p>Delivered within three days.</p>"
    srv = site(pages)
    steps = [*([("click", ("link", "UK shop"), "")] if by == "middle" else []), ("click", ("link", "tea"), "")]
    assert _replayed(tmp_path, srv, "Find the price of {thing}", "tea", steps, "Price: 26", "jam", 0.2 if by == "fetch" else 0.7) == "26"


# ---- 3: a page that stops reacting ---------------------------------------------------------------------------------------

def test_a_page_that_freezes_does_not_hold_up_the_next_task(tmp_path, site, monkeypatch):
    monkeypatch.setattr("compass.actions.CALL_S", 5.0)

    def pages(path, q, cookie):
        if path == "/slow":
            time.sleep(0.9)
            return "ok"
        return f"<h1>Fine</h1>{LONG}" if path == "/fine" else f"<h1>Heavy</h1>{LONG}<script>fetch('/slow').then(()=>{{for(;;);}})</script>"
    srv = site(pages)
    ag = _agent(tmp_path)
    out = ag.start("What is on the page?", srv.url + "/")
    if out.get("session_id"):
        time.sleep(1.5)
        ag.step(out["session_id"], [])
    t0 = time.monotonic()
    out = ag.start("What is on the fine page?", srv.url + "/fine")
    assert out["status"] == "driving" and "Fine" in out["page"] and time.monotonic() - t0 < 10
    ag.close(out["session_id"])


# ---- 4 and 7: whose doing a request is -----------------------------------------------------------------------------------

def _claims(path, q, cookie):
    if path == "/slow":
        time.sleep(0.8)
        return "ok"
    if path == "/":
        return f"<h1>Shop</h1>{LONG}<a href=/offer/tea>tea</a> <a href=/offer/jam>jam</a>"
    n = path[7:]
    return (f"<h1>{n}</h1>{LONG}<p>Price: {len(n) * 4}</p><p>Lasts {len(n)} days</p>"
            f"<script>fetch('/slow').then(()=>fetch('/api/claim/{n}',{{method:'POST',body:'x'}}))</script>") if path.startswith("/offer/") else "ok"


def test_what_a_page_posts_a_moment_after_it_opened_is_put_down_to_the_step(tmp_path, site):
    srv = site(_claims)
    ag = _agent(tmp_path)
    out = ag.start("What is the price on the tea offer?", srv.url + "/", values={"thing": "tea"})
    ag.step(out["session_id"], [{"verb": "click", "el": _el(ag, out, "tea")}])
    assert ag.done(out["session_id"], "12", "Price: 12", params=[{"name": "thing", "value": "tea"}])["learned"]
    (skill,) = ag.eng.store.action_skills_for_site(site_of(srv.url + "/"))
    assert skill["steps"][0].get("sends") and not only_reads(skill)
    srv.log.clear()
    out = ag.start("How long does the jam offer last?", srv.url + "/", values={"thing": "jam"})
    time.sleep(1.0)
    ag.close(out["session_id"])
    assert "saved_steps" not in out and not [x for x in srv.log if x[0] != "GET"]


def test_what_a_reloaded_page_posts_by_itself_is_not_put_down_to_the_next_step(tmp_path, site):
    seen = []

    def pages(path, q, cookie):
        if path != "/":
            time.sleep(0.7 if path == "/slow" else 0)
            return "ok"
        seen.append(path)
        late = "<script>fetch('/slow').then(()=>fetch('/settings/save',{method:'POST',body:'x'}).catch(()=>0))</script>" if len(seen) > 1 else ""
        return f"<h1>Rates</h1>{LONG}<button onclick='location.reload()'>Refresh</button><label>Rate <input oninput=\"o.textContent='Rate: '+this.value\"></label><p id=o></p>{late}"
    ag = _agent(tmp_path)
    out = ag.start("Which rate is shown for 850?", site(pages).url + "/")
    got = ag.step(out["session_id"], [{"verb": "click", "el": _el(ag, out, "Refresh")}, {"verb": "fill", "el": _el(ag, out, "Rate"), "value": "850"}])
    ag.close(out["session_id"])
    assert got["status"] == "driving" and len(got["did"]) == 2 and "Rate: 850" in got["page"]


# ---- 5: an answer that is still being worked out ---------------------------------------------------------------------------

def test_an_old_value_is_not_proven_while_the_new_one_is_on_its_way(tmp_path, site):
    """The price of the last visit stands there first. Only a line that says how far it is changes meanwhile."""
    waits = 1.9, 2.0, 0.3

    def pages(path, q, cookie):
        if path != "/":
            time.sleep(waits[int(path[1:]) - 1])
            return "Price: 20" if path == f"/{len(waits)}" else "ok"
        return (f"<h1>Tea</h1>{LONG}<p id=t>Signing you in</p><p id=o>Price: 10</p><script>(async()=>{{let x;for(const i of {[*range(1, len(waits) + 1)]})"
                "{x=await(await fetch('/'+i)).text();if(i==1)t.textContent='Signed in'}o.textContent=x})()</script>")
    ag = _agent(tmp_path)
    out = ag.start("What is the price of tea?", site(pages).url + "/")
    first = next(x for x in out["page"].split("\n") if x.startswith("Price: "))
    time.sleep(7 if first == "Price: 10" else 0)
    done = ag.done(out["session_id"], first.split(": ")[1], first)
    assert done["status"] != "verified" or done["answer"] == "20", done


@pytest.mark.parametrize("waits, thinks", [((2.9, 0.6), 3.5), ((2.9, 0.6, 0.6, 0.6), 3.5), ((4.5,), 0)])
def test_a_value_is_not_proof_while_the_page_still_waits_for_its_own_data(tmp_path, site, waits, thinks):
    """The page is handed over with the price of the last visit. What it asks for next waits until Compass looks at it again."""
    def pages(path, q, cookie):
        if path != "/":
            time.sleep(waits[int(path[1:]) - 1])
            return "Price: 20" if path == f"/{len(waits)}" else "ok"
        return (f"<h1>Tea</h1>{LONG}<p id=o>Price: 10</p><script>(async()=>{{let x;for(const i of {[*range(1, len(waits) + 1)]})"
                "x=await(await fetch('/'+i)).text();o.textContent=x})()</script>")
    ag = _agent(tmp_path)
    out = ag.start("What is the price of tea?", site(pages).url + "/")
    assert "Price: 10" in out["page"]
    time.sleep(thinks)
    done = ag.done(out["session_id"], "10", "Price: 10")
    assert done["status"] == "driving" and "Price: 20" in done["page"], done
    assert ag.done(out["session_id"], "20", "Price: 20")["status"] == "verified"


@pytest.mark.parametrize("asks", ["", "fetch('/news')", "setInterval(()=>fetch('/tick'),700)"])
def test_a_page_that_waits_for_nothing_or_listens_for_news_is_proven_soon(tmp_path, site, asks):
    def pages(path, q, cookie):
        if path == "/news":
            time.sleep(25)
        return "ok" if path != "/" else f"<h1>Tea</h1>{LONG}<p>Price: 10</p><script>{asks}</script>"
    ag = _agent(tmp_path)
    out = ag.start("What is the price of tea?", site(pages).url + "/")
    time.sleep(4)
    t0 = time.monotonic()
    assert ag.done(out["session_id"], "10", "Price: 10")["status"] == "verified"
    assert time.monotonic() - t0 < 1.5


@pytest.mark.parametrize("slow", [0.6, 1.5, 2.9, 4.5])
@pytest.mark.parametrize("by", ["link", "search"])
def test_saved_steps_do_not_prove_a_value_that_the_page_is_about_to_replace(tmp_path, site, slow, by):
    def pages(path, q, cookie):
        if path == "/now":
            time.sleep(srv.slow)
            return {"tea": "Price: 20", "jam": "Price: 31"}[q["x"]]
        if path == "/":
            return f"<h1>Shop</h1>{LONG}" + ("<a href='/p?x=tea'>tea</a> <a href='/p?x=jam'>jam</a>" if by == "link" else
                                             "<form action=/p><label>Find <input name=x></label><button>Search</button></form>")
        return f"<h1>{q['x']}</h1>{LONG}<p id=o>Price: 10</p><script>fetch('/now?x={q['x']}').then(r=>r.text()).then(x=>o.textContent=x)</script>"
    srv = site(pages)
    steps = [("click", ("link", "tea"), "")] if by == "link" else [("fill", ("textbox", "Find"), "tea"), ("click", ("button", "Search"), "")]
    assert _replayed(tmp_path, srv, "What is the price of {thing}?", "tea", steps, "Price: 20", "jam", slow) == "31"


# ---- 6: a first estimate -------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("ms", [300, 450])
def test_a_first_estimate_is_not_taken_for_the_total(tmp_path, site, ms):
    srv = site(lambda path, q, cookie: f"<h1>Sums</h1>{LONG}<label>Weight <input id=w></label><button onclick=\"o.textContent='Total: 1';"
               f"setTimeout(()=>o.textContent='Total: 1'+w.value,{srv.slow})\">Work out</button><p id=o></p>")
    steps = [("fill", ("textbox", "Weight"), "70"), ("click", ("button", "Work out"), "")]
    assert _replayed(tmp_path, srv, "Work out the total for weight {thing}", "70", steps, "Total: 170", "85", ms) == "185"


def test_a_short_page_is_not_read_before_its_total_has_come(site):
    srv = site(lambda path, q, cookie: "<h1>Basket</h1><p id=o>Total: 1 so far</p><script>setTimeout(()=>o.textContent='Total: 185',2500)</script>")
    web = Web("x " + srv.url)
    try:
        assert "Total: 185" in web.browser(srv.url + "/").page().text
    finally:
        web.close()


# ---- what may not go out when the window closes ----------------------------------------------------------------------------

@pytest.mark.parametrize("sends", [False, True])
@pytest.mark.parametrize("does", ["fetch('/account/7',{method:'DELETE'})", "fetch('/late',{method:'POST',body:'x'})", "location.href='/cancel/12'"])
def test_what_waits_for_a_yes_when_the_window_closes_is_not_sent(tmp_path, site, sends, does):
    srv = site(lambda path, q, cookie: f"<h1>Sums</h1>{LONG}<button onclick=\"setTimeout(()=>{{{does}}},1000)\">Work out</button>".replace("{{", "{").replace("}}", "}"))
    ag = _agent(tmp_path)
    out = ag.start("Work out the sum", srv.url + "/", allow_sends=sends)
    ag.step(out["session_id"], [{"verb": "click", "el": _el(ag, out, "Work out")}], ask=lambda about: False)
    time.sleep(1.2)  # nobody looks at the page meanwhile
    ag.close(out["session_id"])
    time.sleep(0.4)
    went = [x for x in srv.log if x[1] != "/favicon.ico"]
    assert went == [("GET", "/")] or sends and "'POST'" in does and len(went) == 2  # a task that may send may do that then too


@pytest.mark.parametrize("then", ["fetch('/order/confirm',{method:'POST',body:'x'})", "fetch('/account/7',{method:'DELETE'})"])
def test_what_would_follow_from_a_held_request_is_not_sent_at_close(tmp_path, site, then):
    """The server, not the clock, says when the page goes on: after the click is over, however slow the computer is."""
    go = threading.Event()

    def pages(path, q, cookie):
        if path == "/go":
            go.wait(20)
        return "ok" if path != "/" else f"<h1>Notes</h1>{LONG}<button onclick=\"fetch('/go').then(()=>fetch('/tok')).then(()=>{then})\">Send</button>"
    srv = site(pages)
    ag = _agent(tmp_path)
    out = ag.start("Send the note", srv.url + "/", allow_sends=True)
    ag.step(out["session_id"], [{"verb": "click", "el": _el(ag, out, "Send")}], ask=lambda about: True)
    go.set()
    time.sleep(0.5)
    before_close = list(srv.log)
    ag.close(out["session_id"])
    time.sleep(0.4)
    assert ("GET", "/go") in before_close and ("GET", "/tok") not in before_close
    assert ("GET", "/tok") in srv.log and not [x for x in srv.log if x[0] != "GET"]


@pytest.mark.parametrize("name, first", [("Send", 0), ("Save", 0), ("Send", 0.3)])
def test_what_was_allowed_and_comes_a_moment_after_the_click_is_not_lost_at_close(tmp_path, site, name, first):
    """The page says "Sent" at once and sends a moment later; whoever drives it thinks meanwhile, and closes."""
    does = "fetch('/note',{method:'POST',body:'x'})"
    srv = site(lambda path, q, cookie: f"<h1>Notes</h1>{LONG}<button onclick=\"o.textContent='Sent';setTimeout(()=>{does},800)\">{name}</button><p id=o></p>")
    ag = _agent(tmp_path)
    out = ag.start("Send the note", srv.url + "/", allow_sends=True)
    assert ag.step(out["session_id"], [{"verb": "click", "el": _el(ag, out, name)}], ask=lambda about: True)["status"] == "driving"
    time.sleep(2 + first)
    ag.close(out["session_id"])
    time.sleep(0.4)
    assert srv.log.count(("POST", "/note")) == 1


@pytest.fixture
def advert(site):
    """Another site (localhost, where the page is on 127.0.0.1) whose advert auction takes 1.4 s."""
    def pages(path, q, cookie):
        time.sleep(1.4)
        return "ok"
    return site(pages).url.replace("127.0.0.1", "localhost") + "/openrtb2/auction"


@pytest.mark.parametrize("comes", ["timer", "script", "frame"])
def test_a_page_kept_busy_by_an_advert_is_still_given_the_time_it_had(tmp_path, site, advert, comes):
    """What stands there first is from the last visit; the page's own comes after 1 s in a way that no request tells of."""
    show = {"timer": "setTimeout(()=>{o.textContent='Price: '+v},SLOW)",
            "script": "{const s=document.createElement('script');s.src='/late.js?v='+v;document.head.append(s)}",
            "frame": "{const f=document.createElement('iframe');f.src='/late.html?v='+v;f.hidden=true;document.body.append(f)}"}[comes]

    def pages(path, q, cookie):
        if path != "/":
            time.sleep(srv.slow)
            does = f"D.getElementById('o').textContent='Price: {q.get('v')}'"
            return does.replace("D.", "document.") if path.endswith(".js") else f"<script>{does.replace('D.', 'parent.document.')}</script>"
        return (f"<h1>Shop</h1>{LONG}<label>Find <input id=x></label><button onclick=\"const v={{tea:20,jam:31}}[x.value];o.textContent='Price: 10';"
                f"fetch('{advert}',{{mode:'no-cors'}}).then(r=>r.text());{show.replace('SLOW', str(srv.slow * 1000))}\">Search</button><p id=o></p>")
    steps = [("fill", ("textbox", "Find"), "tea"), ("click", ("button", "Search"), "")]
    srv = site(pages)
    assert _replayed(tmp_path, srv, "What is the price of {thing}? (localhost has the adverts)", "tea", steps, "Price: 20", "jam", 1.0) == "31"


@pytest.mark.parametrize("asks", ["fetch('/log')", "fetch('/log').then(r=>r.ok)"])
def test_an_answer_that_the_page_never_reads_is_not_waited_for_long(tmp_path, site, asks):
    srv = site(lambda path, q, cookie: "ok" if path != "/" else f"<h1>Tea</h1>{LONG}<p>Price: 10</p><script>setTimeout(()=>{asks},4000)</script>")
    ag = _agent(tmp_path)
    out = ag.start("What is the price of tea?", srv.url + "/")
    time.sleep(3)
    t0 = time.monotonic()
    assert ag.done(out["session_id"], "10", "Price: 10")["status"] == "verified" and time.monotonic() - t0 < 2.5


def test_a_frozen_page_is_closed_at_once_and_the_next_task_starts(tmp_path, site):
    srv = site(lambda path, q, cookie: f"<h1>Tea</h1>{LONG}<p>Price: 10</p>" + ("<script>setTimeout(()=>{for(;;);},900)</script>" if path == "/stuck" else ""))
    ag = _agent(tmp_path)
    out = ag.start("What is the price of tea?", srv.url + "/stuck")
    time.sleep(1.5)
    t0 = time.monotonic()
    ag.close(out["session_id"])
    assert time.monotonic() - t0 < 10
    assert "Price: 10" in ag.start("What is the price of tea?", srv.url + "/")["page"] and time.monotonic() - t0 < 20


def test_adverts_are_not_waited_for_and_any_other_site_is():
    of = lambda u: bool(_NO_DATA.search("".join(urlsplit(u)[1:3])))  # noqa: E731
    for u in ("https://mc.yandex.com/webvisor/215359?x=1", "https://g.ezoic.net/detroitchicago/ce.gif", "https://t.teads.tv/track?a=1", "https://region1.google-analytics.com/g/collect?v=2",
              "https://prebid-eu.production.adthrive.com/openrtb2/auction", "https://cdn.x.com/a/file-5928k-00004.ts", "https://o1.ingest.sentry.io/api/1/envelope/", "https://lb.eu-1-id5-sync.com/lb/v1", "https://region1.analytics.google.com/measurement/conversion?x=1"):
        assert of(u), u
    for u in ("https://api.shop.com/price/12", "https://api.parcels.com/track/12", "https://d1.cloudfront.net/data.json", "https://x.algolia.net/1/indexes/a/query", "https://firestore.googleapis.com/v1/a", "https://www.google.com/maps/data",
              "https://media.network.com/a", "https://teadsomething.com/a", "https://raw.x.com/main.ts", "https://a.tt.omtrdc.net/m2/x/mbox/json", "https://x.com/g/collect-points/leeds", "https://flag.lab.amplitude.com/v1/a", "https://www.criteria.com/list", "https://api.site.com/analytics/page/3", "https://shop.com/teads.tv/x"):
        assert not of(u), u


def test_what_a_step_was_allowed_to_send_has_gone_before_the_window_closes(tmp_path, site):
    srv = site(lambda path, q, cookie: f"<h1>Notes</h1>{LONG}<button onclick=\"fetch('/note',{{method:'POST',body:'x'}}).then(()=>o.textContent='Saved')\">Keep it</button><p id=o></p>")
    ag = _agent(tmp_path)
    out = ag.start("Keep the note", srv.url + "/", allow_sends=True)
    ag.step(out["session_id"], [{"verb": "click", "el": _el(ag, out, "Keep it")}], ask=lambda about: True)
    ag.close(out["session_id"])
    assert ("POST", "/note") in srv.log


# ---- a day in an address that nobody chose --------------------------------------------------------------------------------

@pytest.mark.parametrize(("day", "other", "said"), [("2026-08-04", "2027-03-18", "2026-08-04"), ("4 August 2026", "18 March 2027", "2026-08-04"), ("4 August 2026", "18 March 2027", "04.08.2026")])
def test_a_day_the_box_already_said_makes_no_route_for_another(tmp_path, site, day, other, said):
    """Only the name was typed: the next booking for another day would be for this one."""
    srv = site(lambda path, q, cookie: f"<h1>Booked</h1>{LONG}<p>Your number: 7741</p>" if path.startswith("/booked") else
               f"<h1>Inn</h1>{LONG}<input id=d aria-label=Arrival value={said}><input id=w aria-label=Name><button onclick=\"location='/booked/'+d.value+'/'+w.value\">Book</button>")
    actor = Actor([{"steps": [("fill", ("textbox", "Name"), "Adalbert"), ("click", ("button", "Book"), "")], "expect": "Your number: 7741", "answer": "7741",
                    "params": {"name": "Adalbert", "day": day}, "last": True}])
    eng = _eng(tmp_path, actor)
    assert eng.act(f"Book a room for Adalbert on {day} and tell me the number", srv.url + "/", commit_approved=True, fallback=False).ok
    actor.turns = [{"done": False, "impossible": "asked the model"}]
    r = eng.act(f"Book a room for Beatrice on {other} and tell me the number", srv.url + "/", commit_approved=True, fallback=False)
    assert not r.ok and not [x for x in srv.log if "Beatrice" in x[1]], (r.answer, srv.log)
    eng.close()


def test_a_day_that_was_typed_is_followed_for_another(tmp_path, site):
    srv = site(lambda path, q, cookie: f"<h1>Booked</h1>{LONG}<p>Your number: {path[8:18].replace('-', '')}</p>" if path.startswith("/booked") else
               f"<h1>Inn</h1>{LONG}<input id=d aria-label=Arrival><button onclick=\"location='/booked/'+d.value\">Book</button>")
    actor = Actor([{"steps": [("fill", ("textbox", "Arrival"), "2026-08-04"), ("click", ("button", "Book"), "")], "expect": "Your number: 20260804", "answer": "20260804",
                    "params": {"day": "2026-08-04"}, "last": True}])
    eng = _eng(tmp_path, actor)
    assert eng.act("Book a room on 2026-08-04 and tell me the number", srv.url + "/", commit_approved=True, fallback=False).ok
    r = eng.act("Book a room on 2027-03-18 and tell me the number", srv.url + "/", commit_approved=True, fallback=False)
    assert r.ok and r.answer == "20270318" and actor.calls == 1
    eng.close()


def test_a_page_for_another_day_is_not_the_one_asked_for():
    of = {"day": "18 March 2027"}
    assert _path_matches("/booked/{day:date10}/12", "https://a.com/booked/2027-03-18/14", of) and _path_matches("/on/{day}", "https://a.com/on/18_march_2027", of)
    assert not _path_matches("/booked/{day:date10}/12", "https://a.com/booked/2026-08-04/12", of)  # it kept the day it had


@pytest.mark.parametrize(("box", "value", "say", "task", "other"), [
    ("Guests", "120", "Booked", "with 120 guests", "with 150 guests"), ("Nights", "2", "Booked for 2 nights", "for 2 nights", "for 5 nights"),
    ("Arrival", "2026-08-04", "Booked for 2026-08-04", "on 2026-08-04", "on 2027-03-18"), ("Room", "Double", "Booked: Double", "in a Double room", "in a Single room")])
def test_nothing_is_booked_with_what_a_box_already_had(tmp_path, site, box, value, say, task, other):
    """Noted before, or said in the heading of the page that comes: neither is chosen, and the heading is seen too late."""
    srv = site(lambda path, q, cookie: f"<h1>{say}</h1>{LONG}<p>Your number: 7741</p>" if path.startswith("/booked") else
               f"<h1>Hall</h1>{LONG}<p>120 guests: $80.00</p><p>150 guests: $95.00</p><input id=d aria-label={box} value={value}><input id=w aria-label=Name>"
               "<button onclick=\"location='/booked/'+d.value+'/'+w.value\">Book</button>")
    keep = [("keep", None, "price = $80.00")] if box == "Guests" else []
    actor = Actor([{"steps": [*keep, ("fill", ("textbox", "Name"), "Adalbert"), ("click", ("button", "Book"), "")], "expect": "Your number: 7741", "answer": "7741",
                    "params": {"name": "Adalbert", "what": value}, "last": True}])
    eng = _eng(tmp_path, actor)
    assert eng.act(f"Book the hall for Adalbert {task} and tell me the number", srv.url + "/", commit_approved=True, fallback=False).ok
    actor.turns = [{"done": False, "impossible": "asked the model"}]
    r = eng.act(f"Book the hall for Beatrice {other} and tell me the number", srv.url + "/", commit_approved=True, fallback=False)
    assert not r.ok and not [x for x in srv.log if "Beatrice" in x[1]], (r.answer, srv.log)
    eng.close()
