"""What was tried to make saved steps and agent use faster, and the ways it went wrong: a page handed over, left or read before
it is done. Every page here changes a moment after it first looks finished. Also what may not go out when a window closes, and
the window kept ready for the next task."""
from __future__ import annotations

import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, urlsplit

import pytest

from atlas.compass.pageweb import BrowserChoice, BrowserThread, Web
from compass.act_agent import AgentActions
from compass.act_runner import site_of
from compass.actions import Tab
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

@pytest.mark.parametrize("waits, tells", [((1.0, 1.0, 1.0), 3), ((1.9, 2.0, 0.3), 1)])
def test_an_old_value_is_not_proven_while_the_new_one_is_on_its_way(tmp_path, site, waits, tells):
    """The price of the last visit stands there first. Only a line that says how far it is changes meanwhile."""
    def pages(path, q, cookie):
        if path != "/":
            time.sleep(waits[int(path[1:]) - 1])
            return "Price: 20" if path == f"/{len(waits)}" else "ok"
        return (f"<h1>Tea</h1>{LONG}<p id=t>Step</p><p id=o>Price: 10</p><script>(async()=>{{let x;for(const i of {[*range(1, len(waits) + 1)]})"
                "{x=await(await fetch('/'+i)).text();if(i<=" + str(tells) + ")t.textContent='Step'+'.'.repeat(i)}o.textContent=x})()</script>")
    ag = _agent(tmp_path)
    out = ag.start("What is the price of tea?", site(pages).url + "/")
    first = next(x for x in out["page"].split("\n") if x.startswith("Price: "))
    time.sleep(7 if first == "Price: 10" else 0)
    done = ag.done(out["session_id"], first.split(": ")[1], first)
    assert done["status"] != "verified" or done["answer"] == "20", done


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
    assert [x for x in srv.log if x[1] != "/favicon.ico"] == [("GET", "/")]


def test_what_a_step_was_allowed_to_send_has_gone_before_the_window_closes(tmp_path, site):
    srv = site(lambda path, q, cookie: f"<h1>Notes</h1>{LONG}<button onclick=\"fetch('/note',{{method:'POST',body:'x'}}).then(()=>o.textContent='Saved')\">Keep it</button><p id=o></p>")
    ag = _agent(tmp_path)
    out = ag.start("Keep the note", srv.url + "/", allow_sends=True)
    ag.step(out["session_id"], [{"verb": "click", "el": _el(ag, out, "Keep it")}], ask=lambda about: True)
    ag.close(out["session_id"])
    assert ("POST", "/note") in srv.log


# ---- the window kept ready -----------------------------------------------------------------------------------------------

def test_the_window_kept_ready_is_used_by_one_task_alone(site):
    srv = site(lambda path, q, cookie: f"<h1>Sent: {cookie or 'nothing'}</h1><p id=o></p><script>o.textContent='Here '+navigator.language+' had '+(localStorage.w||'nothing');"
               "localStorage.w='1';document.cookie='who=ada'</script>")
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
    assert "Sent: nothing" in first and "Sent: nothing" in second and "had nothing" in second and kept is two is not one
    third, other = visit(BrowserChoice(locale="fr-FR"))
    assert "Here fr-FR" in third and "Sent: nothing" in third and other not in (one, two, kept)
