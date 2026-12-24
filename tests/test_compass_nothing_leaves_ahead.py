"""While saved steps are done ahead of the client nothing is sent, and a page that wanted to send something says nothing for certain:
the client then gets a fresh page. The server's own log tells what came."""
from __future__ import annotations

import time

import pytest

from tests.test_compass_replay_waits import LONG, _agent, _el, site  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore")

POST = "{method:'POST',body:'x'}"
CLAIM = f"<script>fetch('/api/claim',{POST})</script>"
ASK = "How long does the jam offer last?"  # done ahead with the steps saved for the price


def _learned(tmp_path, site, more=None, how=None):  # noqa: F811
    """A way to an offer, saved when no page sent anything. ``now.offer``, ``now.start``: what the pages have from then on."""
    now = type("Now", (), {"offer": "", "start": ""})()

    def pages(path, q, cookie):
        if path == "/":
            return f"<h1>Shop</h1>{now.start}{LONG}" + " ".join(f"<a href='/offer/{x}'>{x}</a>" for x in ("tea", "jam", "rice"))
        if path.startswith("/offer/"):
            n = path[7:]
            return f"<h1>{n}</h1>{LONG}<p>Price: {len(n) * 4}</p><p>Lasts {len(n)} days</p>{now.offer}"
        return (more or {}).get(path, "ok")
    srv = site(pages)
    ag = _agent(tmp_path)
    out = ag.start("What is the price on the tea offer?", srv.url + "/", values={"thing": "tea"})
    ag.step(out["session_id"], [{"verb": "click", "el": _el(ag, out, "tea")}])
    assert ag.done(out["session_id"], "12", "Price: 12", params=[{"name": "thing", "value": "tea"}])["learned"]
    srv.log.clear()
    began, start = [], ag._start  # what had come when a fresh page was opened

    def _start(*a, **k):
        if k.get("skill_id") == "new":
            time.sleep(0.3)
            began.append(list(srv.log))
        return start(*a, **k)
    ag._start = _start
    return ag, srv, now, began


def _sent(log):
    return [x for x in log if x[0] not in ("GET", "HEAD", "OPTIONS")]


DOES = {
    "on load": CLAIM,
    "twice": CLAIM + CLAIM,
    "put": "<script>fetch('/api/claim',{method:'PUT',body:'x'})</script>",
    "delete": "<script>fetch('/api/claim',{method:'DELETE'})</script>",
    "a price from an address like a counter's": f"<script>fetch('/api/pixel/price',{POST})</script>",
    "a counter that is not known": f"<script>fetch('/shop/counter/jam',{POST})</script>",
    "a search": f"<script>fetch('/api/search',{POST})</script>",
    "frame": "<iframe width=200 height=100 src='/inner'></iframe>",
    "worker": "<script>new Worker('/w.js')</script>",
    "form": "<form id=g action=/api/claim method=post><input name=a></form><script>g.submit()</script>",
    "form in a frame": "<iframe name=f width=200 height=100></iframe><form id=g target=f action=/api/claim method=post><input name=a></form><script>g.submit()</script>",
}
MORE = {"/inner": f"<p>In</p>{CLAIM}", "/w.js": f"fetch('/api/claim',{POST})"}


@pytest.mark.parametrize("where", ["offer", "start"])
@pytest.mark.parametrize("does", DOES)
def test_what_a_page_sends_by_itself_does_not_leave_and_the_client_gets_a_fresh_page(tmp_path, site, does, where):  # noqa: F811
    ag, srv, now, began = _learned(tmp_path, site, MORE)
    setattr(now, where, DOES[does])
    out = ag.start(ASK, srv.url + "/", values={"thing": "jam"})
    assert len(began) == 1 and not _sent(began[0]), (began, out)
    assert out["status"] == "driving" and "saved_steps" not in out, out  # its page is what an ordinary visit gives


@pytest.mark.parametrize("does", ["navigator.sendBeacon('/api/claim','x')", "navigator.serviceWorker.register('/w.js')",
                                  "for(const e of ['pagehide','unload','visibilitychange'])addEventListener(e,()=>fetch('/api/claim',{method:'POST',body:'x',keepalive:true}))"])
def test_nor_does_what_no_visit_ever_sends(tmp_path, site, does):  # noqa: F811
    """Refused on every page the client opens too, so the page misses nothing by it."""
    ag, srv, now, began = _learned(tmp_path, site, MORE)
    now.offer = f"<script>{does}</script>"
    out = ag.start(ASK, srv.url + "/", values={"thing": "jam"})
    time.sleep(0.3)
    assert "saved_steps" in out and not began and not _sent(srv.log), (out, srv.log)


@pytest.mark.parametrize("path", ["/g/collect?v=2&en=page_view", "/cdn-cgi/rum", "https://aceeeddb.akstat.io/"])
def test_known_visitor_statistics_do_not_leave_either_but_are_nothing_the_page_needs(tmp_path, site, path):  # noqa: F811
    ag, srv, now, began = _learned(tmp_path, site)
    now.start = now.offer = f"<script>fetch('{path}',{POST})</script>"
    out = ag.start(ASK, srv.url + "/", values={"thing": "jam"})
    assert "saved_steps" in out and "Lasts 3 days" in out["page"] and not began and not _sent(srv.log), (out, srv.log)


def test_no_answer_is_likely_on_a_page_that_was_held_back(tmp_path, site):  # noqa: F811
    """The price that stands there is the old one until the page has asked for today's."""
    ag, srv, now, began = _learned(tmp_path, site, {"/api/pixel/price": "77"})
    likely = "Tell me the jam price"
    out = ag.start(likely, srv.url + "/", values={"thing": "jam"})
    assert out["status"] == "likely" and out["answer"] == "12", out
    now.offer = "<script>fetch('/api/pixel/price',{method:'POST'}).then(r=>r.text()).then(t=>{for(const p of document.querySelectorAll('p'))if(/^Price/.test(p.textContent))p.textContent='Price: '+t})</script>"
    srv.log.clear()
    out = ag.start(likely, srv.url + "/", values={"thing": "jam"})
    assert out["status"] == "driving" and "answer" not in out and len(began) == 1 and not _sent(began[0]), (out, began)


CANCEL = {"/cancel/12": "<h1>Cancelled</h1>"}


@pytest.mark.parametrize("to", ["/cancel/12", "/hop"])
@pytest.mark.parametrize("does", ["<iframe width=200 height=100 src='{}'></iframe>", "<script>location.href='{}'</script>", "<script>setTimeout(()=>location.href='{}',50)</script>"])
def test_an_address_that_acts_is_not_opened_by_a_frame_nor_by_a_redirect(tmp_path, site, does, to):  # noqa: F811
    ag, srv, now, began = _learned(tmp_path, site, {**CANCEL, "/hop": "-> /cancel/12"})
    now.offer = does.format(to)
    out = ag.start(ASK, srv.url + "/", values={"thing": "jam"})
    assert len(began) == 1 and not [x for x in began[0] if x[1] == "/cancel/12"], (began, out)
    assert out["status"] == "driving" and "saved_steps" not in out, out


def test_nothing_changes_for_a_page_the_client_opens_itself_nor_after_the_page_was_handed_over(tmp_path, site):  # noqa: F811
    ag, srv, now, began = _learned(tmp_path, site)
    now.offer = f"<script>setTimeout(()=>fetch('/api/seen',{POST}),4000)</script>"
    out = ag.start(ASK, srv.url + "/", values={"thing": "jam"})
    assert "saved_steps" in out and not _sent(srv.log), out
    now.offer = CLAIM
    ag.step(out["session_id"], [{"verb": "goto", "value": srv.url + "/offer/rice"}])
    time.sleep(0.3)
    assert [x[1] for x in _sent(srv.log)] == ["/api/claim"] and not began
