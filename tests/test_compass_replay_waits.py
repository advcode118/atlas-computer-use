"""What was tried to make saved steps and agent use faster, and the ways it went wrong: a page handed over, left or read before
it is done. Every page here changes a moment after it first looks finished. Also what may not go out when a window closes."""
from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, urlsplit

import pytest

from atlas.compass.pageweb import _NO_DATA, Web
from compass.act_agent import AgentActions
from compass.act_runner import site_of
from compass.actions import fill_in, templatize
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
                    self.send_response(200)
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
    srv = site(lambda path, q, cookie: "ok" if path != "/" else f"<h1>Notes</h1>{LONG}<button onclick=\"setTimeout(()=>fetch('/tok').then(()=>{then}),700)\">Send</button>")
    ag = _agent(tmp_path)
    out = ag.start("Send the note", srv.url + "/", allow_sends=True)
    ag.step(out["session_id"], [{"verb": "click", "el": _el(ag, out, "Send")}], ask=lambda about: True)
    time.sleep(1.2)
    ag.close(out["session_id"])
    time.sleep(0.4)
    assert not [x for x in srv.log if x[0] != "GET"]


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


# ---- another question at the end of a known way ---------------------------------------------------------------------------

def _asked_anew(tmp_path, site, late_ms, reads):
    """Learns the price of tea, then asks for something else about jam: the page has no label of that name, so the model reads it."""
    def pages(path, q, cookie):
        if path == "/":
            return f"<h1>Shop</h1>{LONG}<a href=/item/tea>tea</a> <a href=/item/jam>jam</a>"
        n = path[6:]
        say = f"Best within {len(n) * 4} days of opening {n}"
        return f"<h1>{n}</h1>{LONG}<p>Price: {len(n) * 4}</p><p id=o></p><script>setTimeout(()=>o.textContent={say!r},{late_ms})</script>"
    srv = site(pages)
    actor = Actor([{"steps": [("click", ("link", "tea"), "")], "expect": "Price: 12", "answer": "12", "params": {"thing": "tea"}, "last": True}])
    eng = _eng(tmp_path, actor)
    assert eng.act("Open tea and tell me its price", srv.url + "/", fallback=False).learned
    actor.turns = [{"read": x} for x in reads]
    r = eng.act("Open jam and tell me its shelf life", srv.url + "/", fallback=False)
    eng.close()
    return r, actor


READ = {"answer": "12 days", "evidence": "Best within 12 days of opening jam"}


def test_a_new_question_on_a_known_page_is_read_at_once(tmp_path, site):
    r, actor = _asked_anew(tmp_path, site, 0, [READ])
    assert r.ok and r.answer == "12 days" and r.metadata["route"] == "related" and len(actor.reads) == 1
    trace = r.metadata["trace"]
    last = [s for s in trace["steps"] if s["verb"] == "click"][-1]
    assert trace["phases"]["replay"] - (trace.get("open_s") or 0) - last["ms"] / 1000 < 1.2, trace  # no wait for a label that is not there


def test_what_comes_while_it_is_read_is_read_again(tmp_path, site):
    r, actor = _asked_anew(tmp_path, site, 1600, [{"sleep": 2.0}, READ])
    assert r.ok and r.answer == "12 days" and len(actor.reads) == 2 and "Best within" not in actor.reads[0]


# ---- a reworded question about a page that needs no steps -----------------------------------------------------------------

def test_a_reworded_question_about_a_table_is_answered_by_its_saved_route(tmp_path, site):
    rows = "".join(f"<tr><td>{ft}</td><td>{212 - ft / 500:.1f}</td><td>{100 - ft / 900:.1f}</td></tr>" for ft in (1000, 2000, 3000, 4000))
    srv = site(lambda path, q, cookie: f"<h1>Boiling points</h1>{LONG}<table><tr><th>Altitude (ft)</th><th>F</th><th>C</th></tr>{rows}</table>")
    actor = Actor([{"done": True, "answer": "97.8", "evidence": "2000\t208.0\t97.8", "params": {"height": "2000"}}])
    eng = _eng(tmp_path, actor)
    assert eng.act("Tell me the boiling point in C at an altitude of 2000 ft", srv.url + "/", fallback=False).learned
    (skill,) = eng.store.action_skills_for_site(site_of(srv.url + "/"))
    asked, picked = [], {"skill_id": skill["skill_id"], "params": [{"name": "height", "value": "4000"}], "pieces": [], "whole": False}
    turns = eng._complete

    def router(**kw):
        if kw.get("tag") != "act_route":
            return turns(**kw)
        asked.append(json.loads(kw["messages"][-1]["content"]))
        return {"json": picked, "text": "", "usd": 0.0, "attempts": 1}
    eng._complete = router
    r = eng.act("How hot is boiling water in C 4000 feet up?", srv.url + "/", fallback=False)
    assert r.ok and r.answer == "95.6" and r.source == "action_routed_replay" and actor.calls == 1
    assert asked[0]["routes"][0]["steps"] == ["read it on the start page"]
    picked = {"skill_id": "", "params": [], "pieces": [], "whole": False}  # the router says it is another question: the model reads the page
    actor.turns = [{"done": True, "answer": "204.0", "evidence": "4000\t204.0\t95.6", "params": {"height": "4000"}}]
    r = eng.act("How hot is boiling water in F 4000 feet up?", srv.url + "/", fallback=False)
    assert r.ok and r.answer == "204.0" and r.source == "action_cold" and actor.calls == 2
    eng.close()


def test_an_address_may_write_a_day_and_an_amount_in_its_own_way():
    of = {"start": "4 August 2026", "cycle": "28 days"}
    other = {"start": "18 March 2027", "cycle": "31"}
    for was, now in (("/results/28/4-8-2026", "/results/31/18-3-2027"), ("/r?from=2026-8-4&len=28", "/r?from=2027-3-18&len=31"), ("/r/28-of-128", "/r/28-of-128")):
        assert fill_in(templatize(was, of, url=True), other) == now
    assert templatize("/r/5-5-2026", {"start": "5 May 2026"}, url=True) == "/r/5-5-2026"  # which of the two comes first is not known
