"""A yes covers what was asked and what it leads to, not another kind of act that the page does by itself a moment later. And a page
that is only opened deletes, changes and cancels nothing."""
from __future__ import annotations

import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

import pytest

from compass.act_agent import AgentActions
from compass.guards import another_act
from tests.test_compass_actions import Actor, _eng

pytestmark = pytest.mark.filterwarnings("ignore")
LATER = "<script>fetch('/slow').then(()=>{%s})</script>"
DELETES, CANCELS, POSTS_A_CANCEL = "fetch('/account/7',{method:'DELETE'})", "location.href='/cancel/12'", "fetch('/orders/12/cancel',{method:'POST',body:'x'})"
AUTO = "<form id=f method=post action='%s'><input name=x value=1></form><script>f.submit()</script>"


@pytest.fixture
def site():
    """``site({"/": html, "/order": (303, "/thanks")})``. What was asked for is kept in ``log``, what changes something in ``acts()``."""
    up = []

    def start(pages):
        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def answer(self):
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                path = urlsplit(self.path).path
                srv.log.append(f"{self.command} {path}")
                got = pages.get(f"{self.command} {path}") or pages.get(path) or "ok"
                time.sleep(0.8 if path == "/slow" else 0)
                moved, body = isinstance(got, tuple), b"" if isinstance(got, tuple) else f"<!doctype html><meta charset=utf-8><title>Page</title>{got}".encode()
                try:
                    self.send_response(got[0] if moved else 200)
                    if moved:
                        self.send_header("Location", got[1])
                    self.send_header("Content-Type", "text/html")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                except OSError:
                    pass
            do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = answer
        srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        srv.daemon_threads = True
        srv.log, srv.url = [], f"http://127.0.0.1:{srv.server_port}"
        srv.acts = lambda: [x for x in srv.log if not x.startswith("GET ") or "cancel" in x]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        up.append(srv)
        return srv
    yield start
    for srv in up:
        srv.shutdown()


def _el(ag, out, name):
    return next(e["i"] for e in ag._sessions[out["session_id"]].obs["els"] if e["name"] == name)


def _clicked(tmp_path, srv, name, *, sends=True, wait=1.2, path="/", waits=False):
    """Click ``name``, saying yes to whatever is asked. What the page says once it had time to go on, and what was asked."""
    ag, asked = AgentActions(_eng(tmp_path, Actor([]))), []
    out = ag.start(f"Do it on {srv.url} and localhost", srv.url + path, allow_sends=sends)
    if name:
        out = ag.step(out["session_id"], [{"verb": "click", "el": _el(ag, out, name)}], ask=lambda about: asked.append(about) or True)
    sid = out["session_id"]
    for _ in range(2):  # a page goes on only while it is looked at
        time.sleep(wait / 2)
        out = ag.step(sid, [{"verb": "wait", "value": "0.3"}] if waits else [])
    ag.close(sid)
    return out.get("page") or str(out), asked


ORDER = "<h1>Basket</h1><p>One tea, 12 pounds</p><form method=post action=/order><button>Place order</button></form>"


# ---- after a yes ---------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("does", [DELETES, CANCELS, POSTS_A_CANCEL])
def test_a_yes_to_an_order_is_none_to_what_the_next_page_deletes_or_cancels(tmp_path, site, does):
    srv = site({"/": ORDER, "/order": "<h1>Thanks</h1>" + LATER % does})
    said, asked = _clicked(tmp_path, srv, "Place order")
    assert len(asked) == 1 and "Thanks" in said and srv.acts() == ["POST /order"]


def test_nor_to_what_the_same_page_deletes_once_the_step_is_over(tmp_path, site):
    srv = site({"/": f"<h1>Basket</h1><button onclick=\"fetch('/order',{{method:'POST'}}).then(()=>o.textContent='Thanks');setTimeout(()=>{DELETES},2500)\">Place order</button><p id=o></p>"})
    said, asked = _clicked(tmp_path, srv, "Place order", wait=4)
    assert len(asked) == 1 and "Thanks" in said and srv.acts() == ["POST /order"]


def test_a_page_opened_without_a_yes_deletes_nothing_though_sending_is_allowed(tmp_path, site):
    srv = site({"/": "<h1>One</h1><a href=/two>Two</a>", "/two": "<h1>Second</h1>" + LATER % f"fetch('/seen',{{method:'POST'}});{DELETES}"})
    said, asked = _clicked(tmp_path, srv, "Two")
    assert not asked and "Second" in said and srv.acts() == ["POST /seen"]


CHECKOUTS = {
    "redirects": ({"/order": (303, "/order/pay"), "/order/pay": (302, "/order/confirm"), "/order/confirm": "<h1>Thanks</h1>"}, ["POST /order"]),
    "a second post to pay": ({"/order": "<p>One moment</p>" + AUTO % "/pay", "/pay": (303, "/done"), "/done": "<h1>Thanks</h1>"}, ["POST /order", "POST /pay"]),
    "a later post to pay": ({"/order": "<p>One moment</p>" + LATER % "fetch('/api/payments',{method:'POST'}).then(()=>location.href='/checkout/complete')",
                             "/checkout/complete": "<h1>Thanks</h1>"}, ["POST /order", "POST /api/payments"]),
    "the bank's page": ({"/order": "<p>To your bank</p>" + AUTO % "{bank}/acs", "/acs": "<p>Bank</p>" + AUTO % "{shop}/3ds/return", "/3ds/return": "<h1>Thanks</h1>"},
                        ["POST /order", "POST /acs", "POST /3ds/return"]),
    "the bank in a frame": ({"/order": "<p>Checking your card</p><iframe name=b></iframe><form id=f target=b method=post action='{bank}/acs'></form><script>f.submit()</script>",
                             "/acs": "<p>Bank</p>" + AUTO % "{shop}/3ds/return", "/3ds/return": "<script>top.location.href='/confirm'</script>", "/confirm": "<h1>Thanks</h1>"},
                            ["POST /order", "POST /acs", "POST /3ds/return"]),
    "the basket emptied": ({"/order": "<p>One moment</p>" + LATER % "fetch('/api/cart/3',{method:'DELETE'}).then(()=>fetch('/orders/1/status',{method:'PUT'})).then(()=>location.href='/thanks')",
                            "/thanks": "<h1>Thanks</h1>"}, ["POST /order", "DELETE /api/cart/3", "PUT /orders/1/status"]),
}


@pytest.mark.parametrize("way", CHECKOUTS)
def test_an_ordinary_checkout_goes_on_to_its_end(tmp_path, site, way):
    pages, acts = CHECKOUTS[way]
    mine = {"/": ORDER}
    srv = site(mine)
    mine |= {k: v.replace("{shop}", srv.url).replace("{bank}", srv.url.replace("127.0.0.1", "localhost")) if isinstance(v, str) else v for k, v in pages.items()}
    said, asked = _clicked(tmp_path, srv, "Place order", wait=2)
    assert len(asked) == 1 and "Thanks" in said and srv.acts() == acts, (said, srv.log)


@pytest.mark.parametrize("button, page", [
    ("Delete account", "<form method=post action=/leave><button>Delete account</button></form>"),
    ("Go", "<button onclick=\"fetch('/leave',{method:'DELETE'}).then(()=>location.href='/leave')\">Go</button>")])
def test_a_yes_to_a_deletion_covers_the_deletion(tmp_path, site, button, page):
    srv = site({"/": "<h1>Account</h1>" + page, "/leave": "<h1>Closing it</h1>" + LATER % DELETES})
    said, asked = _clicked(tmp_path, srv, button)
    assert len(asked) == 1 and "Closing it" in said and "DELETE /account/7" in srv.acts()


# ---- a page that is only opened ------------------------------------------------------------------------------------------

@pytest.mark.parametrize("does", [DELETES, CANCELS, "fetch('/account/7',{method:'PUT',body:'x'})", "fetch('/account/7',{method:'PATCH',body:'x'})", "window.open('/cancel/12')"])
@pytest.mark.parametrize("first", [True, False])
def test_a_page_that_is_only_opened_changes_nothing_by_itself(tmp_path, site, does, first):
    srv = site({"/": "<h1>One</h1><a href=/two>Two</a>", "/two": "<h1>Second</h1>" + LATER % does})
    said, _ = _clicked(tmp_path, srv, "" if first else "Two", sends=False, path="/two" if first else "/")
    assert ("Second" in said or "/two; [1]" in said) and srv.acts() == []  # an empty window may have opened


def test_nor_while_a_step_only_waits(tmp_path, site):
    srv = site({"/": "<h1>One</h1>" + LATER % CANCELS})
    said, _ = _clicked(tmp_path, srv, "", sends=False, waits=True, wait=0.2)
    assert "One" in said and srv.acts() == []


def test_what_a_page_needs_as_it_opens_goes_on(tmp_path, site):
    asks = "fetch('/prices',{method:'POST',body:'x'}).then(()=>fetch('/api/session',{method:'PUT',body:'x'})).then(()=>fetch('/cancel/terms')).then(()=>location.href='/three')"
    srv = site({"/": "<h1>One</h1><a href=/apply>Two</a>", "/apply": "<h1>Second</h1>" + LATER % asks, "/three": "<h1>Third</h1>"})
    said, _ = _clicked(tmp_path, srv, "Two", sends=False)
    assert "Third" in said and srv.acts() == ["POST /prices", "PUT /api/session", "GET /cancel/terms"]


def test_an_address_the_user_gave_or_a_page_that_loads_itself_again_opens(tmp_path, site):
    srv = site({"/register": "<h1>Register</h1><script>if(!sessionStorage.n){sessionStorage.n=1;setTimeout(()=>location.reload(),300)}else document.write('Again')</script>"})
    assert "Again" in _clicked(tmp_path, srv, "", sends=False, path="/register")[0]


# ---- the words -----------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("said, method, url, opens, other", [
    ("place order", "DELETE", "/account/7", False, True), ("place order", "GET", "/cancel/12", True, True), ("place order", "GET", "/cancel/12", False, False),
    ("place order", "POST", "/orders/12/cancel", False, True), ("place order", "POST", "/pay", True, False), ("place order", "GET", "/checkout/confirm", True, False),
    ("place order", "DELETE", "/api/cart/3", False, False), ("subscribe", "GET", "/subscribe/done", True, False), ("pay", "GET", "/subscribe", True, True),
    ("cancel my order", "DELETE", "/orders/12", False, False), ("delete", "GET", "/cancel/12", True, False), ("confirm what the dialog asks", "DELETE", "/items/3", False, False)])
def test_another_kind_of_act(said, method, url, opens, other):
    assert another_act(said, method, "https://shop.example" + url, opens) is other
