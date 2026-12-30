"""While saved steps are done ahead of the client no address that acts is opened, not by a frame nor by a redirect either: the client
then gets a fresh page. The server's own log tells what came."""
from __future__ import annotations

import time

import pytest

from tests.test_compass_replay_waits import LONG, _agent, _el, site  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore")

ASK = "How long does the jam offer last?"  # done ahead with the steps saved for the price


def _learned(tmp_path, site, more=None):  # noqa: F811
    """A way to an offer, saved when its page did nothing else. ``now.offer``, ``now.start``: what the pages have from then on."""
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


def _cancelled(log):
    return [x for x in log if x[1] == "/cancel/12"]


CANCEL = {"/cancel/12": "<h1>Cancelled</h1>"}


@pytest.mark.parametrize("to", ["/cancel/12", "/hop"])
@pytest.mark.parametrize("does", ["<iframe width=200 height=100 src='{}'></iframe>", "<script>location.href='{}'</script>", "<script>setTimeout(()=>location.href='{}',50)</script>"])
def test_an_address_that_acts_is_not_opened_by_a_frame_nor_by_a_redirect(tmp_path, site, does, to):  # noqa: F811
    ag, srv, now, began = _learned(tmp_path, site, {**CANCEL, "/hop": "-> /cancel/12"})
    now.offer = does.format(to)
    out = ag.start(ASK, srv.url + "/", values={"thing": "jam"})
    assert len(began) == 1 and not _cancelled(began[0]), (began, out)
    assert out["status"] == "driving" and "saved_steps" not in out, out


@pytest.mark.parametrize("to", ["/hop", "/on"])
def test_nor_by_a_frame_of_another_site(tmp_path, site, to, monkeypatch):  # noqa: F811
    ag, srv, now, began = _learned(tmp_path, site, {**CANCEL, "/hop": "-> /cancel/12", "/on": "<p>In</p><script>setTimeout(()=>location.href='/hop',50)</script>"})
    now.offer = f"<iframe width=200 height=100 src='{srv.url.replace('127.0.0.1', 'localhost')}{to}'></iframe>"
    monkeypatch.setattr("atlas.compass.pageweb.public_addresses", lambda *a, **k: ["127.0.0.1"])  # else only what the task names is opened there
    out = ag.start(ASK, srv.url + "/", values={"thing": "jam"})
    assert len(began) == 1 and not _cancelled(began[0]) and "saved_steps" not in out, (began, out)


def test_no_page_is_shown_that_opened_such_an_address(tmp_path, site):  # noqa: F811
    ag, srv, now, began = _learned(tmp_path, site, {**CANCEL, "/hop": "-> /cancel/12"})
    other = "Tell me the jam price"
    out = ag.start(other, srv.url + "/", values={"thing": "jam"})
    assert "saved_steps" in out and "answer" not in out and "Price: 12" in out["page"], out
    ag.close(out["session_id"])
    now.offer = "<iframe width=200 height=100 src='/hop'></iframe>"
    out = ag.start(other, srv.url + "/", values={"thing": "jam"})
    assert "saved_steps" not in out and "answer" not in out and len(began) == 1 and not _cancelled(began[0]), (out, began)


@pytest.mark.parametrize("frame", ["/inner", "/on"])
def test_other_frames_and_redirects_and_what_a_page_posts_by_itself_are_as_ever(tmp_path, site, frame):  # noqa: F811
    ag, srv, now, began = _learned(tmp_path, site, {"/inner": "<p>In the frame</p>", "/on": "-> /inner"})
    now.offer = f"<iframe width=200 height=100 src='{frame}'></iframe><script>fetch('/api/seen',{{method:'POST',body:'x'}})</script>"
    out = ag.start(ASK, srv.url + "/", values={"thing": "jam"})
    assert "saved_steps" in out and "Lasts 3 days" in out["page"] and not began, out
    assert ("GET", "/inner") in srv.log and ("POST", "/api/seen") in srv.log, srv.log


def test_a_page_the_client_opens_itself_is_as_ever_also_after_a_run_ahead(tmp_path, site):  # noqa: F811
    ag, srv, now, began = _learned(tmp_path, site, {**CANCEL, "/hop": "-> /cancel/12"})
    out = ag.start(ASK, srv.url + "/", values={"thing": "jam"})
    assert "saved_steps" in out and not began, out
    now.offer = "<iframe width=200 height=100 src='/hop'></iframe>"
    ag.step(out["session_id"], [{"verb": "goto", "value": srv.url + "/offer/rice"}])
    time.sleep(0.3)
    assert len(_cancelled(srv.log)) == 1 and not began, srv.log
