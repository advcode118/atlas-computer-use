"""Pages that send something only by being opened (a visitor count): their saved steps are done straight away, and nothing leaves while
they are. What the page did by itself is told apart from what the step did; where that is not certain, the step did it."""
from __future__ import annotations

import time

import pytest

from compass.act_runner import site_of
from compass.guards import only_reads
from tests.test_compass_replay_waits import LONG, _agent, _el, site  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore")

COUNT = "<script>fetch('/api/seen/'+location.pathname.split('/')[2],{method:'POST',body:'x'})</script>"


def _shop(offer=COUNT, link="", start=""):
    """A shop whose offers have ``offer`` in them. ``srv.offer``, ``srv.start``: what they and the first page have from now on."""
    def pages(path, q, cookie):
        if path == "/":
            return f"<h1>Shop</h1>{srv.start}{LONG}" + " ".join(f"<a href='/offer/{x}' {link}>{x}</a>" for x in ("tea", "jam", "rice"))
        if path.startswith("/offer/"):
            n = path[7:]
            return f"<h1>{n}</h1>{LONG}<p>Price: {len(n) * 4}</p><p>Lasts {len(n)} days</p>{srv.offer}"
        return srv.more.get(path, "ok")
    srv = pages.srv = type("S", (), {})()
    srv.offer, srv.start, srv.more = offer, start, {}
    return pages


def _open(tmp_path, site, offer=COUNT, link="", start="", more=None, **how):  # noqa: F811
    """The way to an offer is learned on a site as it is then. Gives the agent, the server, its pages and the saved route."""
    pages = _shop(offer, link, start)
    pages.srv.more = more or {}
    srv = site(pages)
    ag = _agent(tmp_path)
    out = ag.start("What is the price on the tea offer?", srv.url + "/", values={"thing": "tea"}, **how)
    assert out.get("session_id"), out
    ag.step(out["session_id"], [{"verb": "click", "el": _el(ag, out, "tea")}])
    got = ag.done(out["session_id"], "12", "Price: 12", params=[{"name": "thing", "value": "tea"}])
    assert got.get("learned"), got
    (skill,) = ag.eng.store.action_skills_for_site(site_of(srv.url + "/"))
    srv.log.clear()
    return ag, srv, pages.srv, skill


def _sent(srv):
    return [x for x in srv.log if x[0] not in ("GET", "HEAD", "OPTIONS")]


ASK = "How long does the jam offer last?"


# ---- whose doing it was ----------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("allow", [False, True])
@pytest.mark.parametrize("offer", [COUNT, COUNT + COUNT, "<script>setTimeout(()=>{const x=new XMLHttpRequest();x.open('POST','/api/seen/x');x.send('x')},150)</script>",
                                   "<iframe width=200 height=100 src='/inner'></iframe>"])
def test_what_the_opened_page_posts_by_itself_is_its_own(tmp_path, site, offer, allow):  # noqa: F811
    _, _, _, skill = _open(tmp_path, site, offer, more={"/inner": "<p>In</p><script>fetch('/api/seen/in',{method:'POST',body:'x'})</script>"}, allow_sends=allow)
    step = skill["steps"][0]
    assert step["sends"] and step["by_page"] and only_reads(skill), step


LINKS = {
    "a handler on the link": dict(link="onclick=\"fetch('/like',{method:'POST',body:'x',keepalive:true})\""),
    "a handler that answers before the page is left": dict(link="onclick=\"event.preventDefault();fetch('/like',{method:'POST',body:'x'}).then(()=>location.href=this.href)\""),
    "what the page before it had begun": dict(start="<script>setTimeout(()=>document.querySelector('a').onclick=()=>{const x=new XMLHttpRequest();x.open('POST','/like',false);x.send('x')},50)</script>"),
    "a page that sends the reader on": dict(offer="<script>if(!location.search){fetch('/api/seen',{method:'POST',body:'x'}).then(()=>location.search='?a=1')}</script>"),
    "a page that asks for what it shows": dict(offer="<script>fetch('/graphql',{method:'POST',body:'{}'})</script>"),
    "a route change within the page": dict(link="onclick=\"event.preventDefault();history.pushState({},'',this.href);fetch('/api/seen',{method:'POST',body:'x'});document.body.innerHTML='<h1>tea</h1><p>Price: 12</p><p>Lasts 3 days</p>'\""),
    "a frame's own form": dict(offer="<iframe name=f width=200 height=100></iframe><form id=g target=f action=/api/seen method=post><input name=a></form><script>g.submit()</script>"),
}


@pytest.mark.parametrize("what", LINKS)
def test_what_is_not_certainly_the_pages_own_is_put_down_to_the_step(tmp_path, site, what):  # noqa: F811
    ag, srv, _, skill = _open(tmp_path, site, **{"offer": COUNT, **LINKS[what]}, allow_sends=True)
    assert skill["steps"][0].get("sends") and not skill["steps"][0].get("by_page") and not only_reads(skill), skill["steps"]
    out = ag.start(ASK, srv.url + "/", values={"thing": "jam"})
    ag.close(out["session_id"])
    assert "saved_steps" not in out and not [x for x in _sent(srv) if x[1] == "/like"]


def test_a_button_that_opens_a_page_is_not_a_link(tmp_path, site):  # noqa: F811
    pages = _shop()
    real = lambda path, q, cookie: f"<h1>Shop</h1>{LONG}<button onclick=\"location.href='/offer/tea'\">Show tea</button>" if path == "/" else pages(path, q, cookie)  # noqa: E731
    srv, ag = site(real), _agent(tmp_path)
    out = ag.start("What is the price on the tea offer?", srv.url + "/", values={"thing": "tea"})
    ag.step(out["session_id"], [{"verb": "click", "el": _el(ag, out, "Show tea")}])
    assert ag.done(out["session_id"], "12", "Price: 12")["learned"]
    (skill,) = ag.eng.store.action_skills_for_site(site_of(srv.url + "/"))
    assert skill["steps"][0].get("sends") and not skill["steps"][0].get("by_page")


def test_an_address_that_was_opened_counts_like_a_link(tmp_path, site):  # noqa: F811
    srv, ag = site(_shop()), _agent(tmp_path)
    out = ag.start("What is the price on the tea offer?", srv.url + "/", values={"thing": "tea"})
    ag.step(out["session_id"], [{"verb": "goto", "value": srv.url + "/offer/tea"}])
    assert ag.done(out["session_id"], "12", "Price: 12")["learned"]
    (skill,) = ag.eng.store.action_skills_for_site(site_of(srv.url + "/"))
    assert skill["steps"][0]["verb"] == "goto" and skill["steps"][0]["by_page"] and only_reads(skill)


def test_every_other_reason_to_refuse_a_route_stays():
    def route(name="tea", url="/offer/{thing}", start="https://a.com/", summary="Find the price of {thing}", **x):
        return {"summary": summary, "start_url": start, "steps": [{"verb": "click", "sends": True, "by_page": True, "after": {"url": url}, "target": {"role": "link", "name": name}, **x}]}
    assert only_reads(route())
    for bad in (route(by_page=False), route(commits="pay"), route(verb="upload"), route(verb="press"), route(verb="fill"), route(after={}), route(url="/cancel/12"), route(url="/vote?x=1"),
                route(url="/claim/{thing}"), route(url="/post/12/like"), route(name="Like"), route(name="Claim offer"), route(name="Follow {thing}"), route(name="Add to cart"),
                route(start="https://a.com/cancel/{thing}"), route(summary="Unsubscribe {thing} from the newsletter")):
        assert not only_reads(bad), bad


# ---- nothing leaves while saved steps run ----------------------------------------------------------------------------------

POST = "{method:'POST',body:'x'}"
DOES = {
    "on load": f"<script>fetch('/api/claim',{POST})</script>",
    "later": f"<script>setTimeout(()=>fetch('/api/claim',{POST}),800)</script>",
    "twice": f"<script>fetch('/api/claim',{POST});setTimeout(()=>fetch('/api/claim',{POST}),300)</script>",
    "again and again": f"<script>setInterval(()=>fetch('/api/claim',{POST}).catch(()=>0),60)</script>",
    "beacon": "<script>navigator.sendBeacon('/api/claim','x')</script>",
    "beacon on leaving": "<script>for(const e of ['pagehide','unload','visibilitychange'])addEventListener(e,()=>navigator.sendBeacon('/api/claim','x'))</script>",
    "post on leaving": f"<script>for(const e of ['pagehide','unload','visibilitychange'])addEventListener(e,()=>fetch('/api/claim',{{method:'POST',body:'x',keepalive:true}}))</script>",
    "a post for later": "<script>if(window.fetchLater)fetchLater('/api/claim',{method:'POST',body:'x',activateAfter:100})</script>",
    "frame": "<iframe width=200 height=100 src='/inner'></iframe>",
    "form in a frame": "<iframe name=f width=200 height=100></iframe><form id=g target=f action=/api/claim method=post><input name=a></form><script>g.submit()</script>",
    "form": "<form id=g action=/api/claim method=post><input name=a></form><script>g.submit()</script>",
    "form later": "<form id=g action=/api/claim method=post><input name=a></form><script>setTimeout(()=>g.submit(),500)</script>",
    "form in a new tab": "<form id=g target=_blank action=/api/claim method=post><input name=a></form><script>g.submit()</script>",
    "popup": "<script>window.open('/inner')</script>",
    "worker": "<script>new Worker('/w.js')</script>",
    "shared worker": "<script>new SharedWorker('/w.js')</script>",
    "service worker": "<script>navigator.serviceWorker.register('/w.js')</script>",
    "put": "<script>fetch('/api/claim',{method:'PUT',body:'x'})</script>",
    "delete": "<script>fetch('/api/claim',{method:'DELETE'})</script>",
}
MORE = {"/inner": f"<p>In</p><script>fetch('/api/claim',{POST})</script>", "/w.js": f"fetch('/api/claim',{POST})"}


@pytest.mark.parametrize("where", ["offer", "start"])
@pytest.mark.parametrize("does", DOES)
def test_nothing_is_sent_while_saved_steps_run_nor_after(tmp_path, site, does, where):  # noqa: F811
    """Since the way was learned the page does something as soon as it is open."""
    ag, srv, now, skill = _open(tmp_path, site, more=MORE)
    assert only_reads(skill)
    setattr(now, where, DOES[does])
    began = []
    afresh, ag._start = ag._start, lambda *a, **k: (began.append(list(_sent(srv))) if k.get("skill_id") == "new" else None, afresh(*a, **k))[1]
    out = ag.start(ASK, srv.url + "/", values={"thing": "jam"})
    if began:  # it was not certain, and the page is opened the ordinary way: that is as it ever was
        assert began == [[]] and "saved_steps" not in out, (began, out)
        ag.close(out["session_id"])
        return
    assert "saved_steps" in out or "/inner" in out["page"] or "chrome-error" in out["page"], out  # a new tab is where the client goes on from
    time.sleep(0.9)
    ag.step(out["session_id"], [])  # a look at the page is no step
    ag.step(out["session_id"], [{"verb": "look", "value": "days"}])
    assert not _sent(srv)
    ag.close(out["session_id"])
    time.sleep(0.3)
    assert not _sent(srv)


def test_a_link_that_posts_when_it_is_clicked_does_not_when_the_steps_are_done_again(tmp_path, site):  # noqa: F811
    ag, srv, now, _ = _open(tmp_path, site)
    now.start = "<script>addEventListener('click',()=>{fetch('/like',{method:'POST',body:'x'});navigator.sendBeacon('/like','x')})</script>"
    out = ag.start(ASK, srv.url + "/", values={"thing": "jam"})
    ag.close(out["session_id"])
    time.sleep(0.3)
    assert "saved_steps" in out and not _sent(srv), out


@pytest.mark.parametrize("to", ["/cancel/12", "/vote?x=yes"])
def test_a_page_that_goes_on_to_an_address_that_acts_is_stopped(tmp_path, site, to):  # noqa: F811
    ag, srv, now, _ = _open(tmp_path, site)
    now.offer = f"<script>setTimeout(()=>location.href='{to}',100)</script>"
    went, afresh = [], ag._start
    ag._start = lambda *a, **k: (went.append([x for x in srv.log if x[1] == to.partition("?")[0]]) if k.get("skill_id") == "new" else None, afresh(*a, **k))[1]
    out = ag.start(ASK, srv.url + "/", values={"thing": "jam"})
    ag.close(out["session_id"])
    assert went in ([], [[]]) and not [x for x in srv.log if x[1] == to.partition("?")[0]], out


# ---- after the page was handed over ----------------------------------------------------------------------------------------

def test_what_was_held_back_does_not_go_out_because_the_client_looks_or_goes_on_with_another_task(tmp_path, site):  # noqa: F811
    ag, srv, now, _ = _open(tmp_path, site)
    now.offer = DOES["again and again"]
    out = ag.start(ASK, srv.url + "/", values={"thing": "jam"})
    assert "saved_steps" in out, out
    for allow in (False, True):
        more = ag.start("What does the jam offer cost?", continue_session=out["session_id"], allow_sends=allow)
        assert more["status"] == "driving", more
        time.sleep(0.4)
        ag.step(out["session_id"], [])
        assert not _sent(srv)
    ag.close(out["session_id"])
    time.sleep(0.3)
    assert not _sent(srv)


@pytest.mark.parametrize("step", [{"verb": "click", "el": 9999}, {"verb": "scroll", "value": "down"}])
def test_the_clients_first_step_lets_out_nothing_that_waited(tmp_path, site, step):  # noqa: F811
    """As on an ordinary visit: once the client has begun, a page may only post for a search."""
    ag, srv, now, _ = _open(tmp_path, site)
    now.offer = DOES["again and again"]
    out = ag.start(ASK, srv.url + "/", values={"thing": "jam"})
    time.sleep(0.5)
    ag.step(out["session_id"], [step])
    time.sleep(0.3)
    assert "saved_steps" in out and not _sent(srv)


def test_with_a_yes_to_sending_such_a_route_is_not_done_ahead(tmp_path, site):  # noqa: F811
    ag, srv, _, skill = _open(tmp_path, site)
    for more in ({}, {"skill_id": skill["skill_id"], "values": {"thing": "jam", "in": "days"}}):
        out = ag.start(ASK if not more else "How long does the jam offer last in days?", srv.url + "/", **{"values": {"thing": "jam"}, **more}, allow_sends=True)
        assert "saved_steps" not in out, out


def test_with_a_yes_a_page_that_begins_to_post_is_left_and_opened_the_ordinary_way(tmp_path, site):  # noqa: F811
    ag, srv, now, skill = _open(tmp_path, site, offer="")
    assert only_reads(skill) and not skill["steps"][0].get("sends")
    now.offer = DOES["on load"]
    out = ag.start(ASK, srv.url + "/", values={"thing": "jam"}, allow_sends=True)
    ag.close(out["session_id"])
    assert "saved_steps" not in out and not _sent(srv), out


@pytest.mark.parametrize("step", ["nothing there", "the user says no", "a real one"])
def test_with_a_yes_what_a_page_begins_to_post_later_waits_for_a_step_that_is_done(tmp_path, site, step):  # noqa: F811
    ag, srv, now, _ = _open(tmp_path, site, offer="")
    now.offer = f"<button>Delete account</button><button>More</button><script>setTimeout(()=>setInterval(()=>fetch('/api/claim',{POST}).catch(()=>0),40),4500)</script>"
    out = ag.start(ASK, srv.url + "/", values={"thing": "jam"}, allow_sends=True)
    assert "saved_steps" in out and "held_back" not in out, out
    time.sleep(4.5)
    el = 9999 if step == "nothing there" else _el(ag, out, "Delete account" if step == "the user says no" else "More")
    got = ag.step(out["session_id"], [{"verb": "click", "el": el}], ask=lambda about: False)
    time.sleep(0.3)
    assert not got["ok"] and not _sent(srv), got
    if step == "a real one":
        assert "held_back" in got and "skill_id" in str(got["did"]) + str(got["held_back"]), got
    ag.close(out["session_id"])
    time.sleep(0.2)
    assert not _sent(srv)


def test_a_page_that_posts_all_the_time_gets_none_out_as_an_ordinary_window_closes(tmp_path, site):  # noqa: F811
    srv, ag = site(lambda path, q, cookie: f"<h1>Tea</h1>{LONG}<button onclick=\"setInterval(()=>fetch('/like',{POST}).catch(()=>0),25)\">Go</button>"), _agent(tmp_path)
    for _ in range(3):
        out = ag.start("What is on the page?", srv.url + "/")
        ag.step(out["session_id"], [{"verb": "click", "el": _el(ag, out, "Go")}])
        ag.close(out["session_id"])
    time.sleep(0.2)
    assert not _sent(srv)


# ---- a page that lacks what it asked for -----------------------------------------------------------------------------------

def _finds(to, before="0 results"):
    return f"<p id=n>{before}</p><script>fetch('{to}',{{method:'POST',body:'x'}}).then(r=>r.text()).then(t=>n.textContent=t)</script>"


@pytest.mark.parametrize("before", ["0 results", "Results: 0", "Loading", ""])
@pytest.mark.parametrize("to", ["/search", "/api/items"])
def test_a_page_whose_search_was_held_back_gives_no_answer(tmp_path, site, to, before):  # noqa: F811
    """The way is learned while the page has its own results. Then it asks for them by a post."""
    ag, srv, now, _ = _open(tmp_path, site)
    now.offer, now.more = _finds(to, before), {to: "17 results"}
    for task in ("How many results are there for jam?", "Tell me the jam price", "How long does the jam offer last?"):
        out = ag.start(task, srv.url + "/", values={"thing": "jam"})
        assert out["status"] == "driving" and "answer" not in out and "its_answer" not in out.get("saved_steps", {}), out
        assert ("saved_steps" in out) is (to == "/api/items" and not before), out  # else it is seen that something is missing: afresh
        if "saved_steps" in out:
            assert "skill_id=\"new\"" in out["held_back"], out
            assert ag.done(out["session_id"], "12", "Price: 12")["status"] == "driving"
        ag.close(out["session_id"])


def test_an_answer_that_would_be_likely_is_not_given_when_something_was_held_back(tmp_path, site):  # noqa: F811
    ag, srv, now, skill = _open(tmp_path, site)
    ask = "Tell me the jam price"
    first = ag.start(ask, srv.url + "/", values={"thing": "jam"})
    assert "answer" not in first and "its_answer" not in first.get("saved_steps", {}) and first["held_back"], first
    ag.close(first["session_id"])
    now.offer = "<script>fetch('/g/collect',{method:'POST',body:'x'})</script>"  # nothing but a count
    second = ag.start(ask, srv.url + "/", values={"thing": "jam"})
    assert (second["status"], second["answer"]) == ("likely", "12"), second
    assert "held_back" not in second and not _sent(srv)


@pytest.mark.parametrize("short", [False, True])
def test_a_page_without_the_saved_line_is_only_kept_when_it_says_as_much_as_it_did(tmp_path, site, short):  # noqa: F811
    """What the offers cost is written another way now. Whether the page lacks something is told by how much it says."""
    pages = _shop()
    real = lambda path, q, cookie: pages(path, q, cookie) if path != "/offer/jam" else f"<h1>jam</h1>{'' if short else LONG}<p>Lasts 3 days</p>{COUNT}"  # noqa: E731
    srv, ag = site(real), _agent(tmp_path)
    out = ag.start("What is the price on the tea offer?", srv.url + "/", values={"thing": "tea"})
    ag.step(out["session_id"], [{"verb": "click", "el": _el(ag, out, "tea")}])
    assert ag.done(out["session_id"], "12", "Price: 12")["learned"]
    out = ag.start(ASK, srv.url + "/", values={"thing": "jam"})
    assert ("saved_steps" in out) is not short and ("held_back" in out) is not short and out["status"] == "driving", out
    ag.close(out["session_id"])


def test_the_note_goes_once_the_client_has_opened_another_page(tmp_path, site):  # noqa: F811
    ag, srv, now, _ = _open(tmp_path, site)
    now.offer = COUNT + "<a href='/offer/rice'>rice</a>"
    out = ag.start(ASK, srv.url + "/", values={"thing": "jam"})
    assert "act_start" in out["held_back"], out
    got = ag.done(out["session_id"], "3", "Lasts 3 days")
    assert got["status"] == "driving" and "held back" in got["error"], got
    out2 = ag.step(out["session_id"], [{"verb": "click", "el": _el(ag, out, "rice")}])
    assert "held_back" not in out2, out2
    assert ag.done(out["session_id"], "4", "Lasts 4 days")["status"] == "verified"
