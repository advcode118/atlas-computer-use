"""A user name and password written in the start address: they open the page and are kept nowhere."""
from __future__ import annotations

import base64
import http.server
import re
import threading

import pytest

from compass.act_agent import AgentActions
from compass.sessions import split_login
from tests.test_compass_actions import Actor, _eng

pytestmark = pytest.mark.filterwarnings("ignore")
SECRET = "hunt&r2zz"


@pytest.fixture
def intranet():
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            ok = self.headers.get("Authorization") == "Basic " + base64.b64encode(f"bob:{SECRET}".encode()).decode()
            body = (b"<h1>Intranet</h1><a href=/sales>Sales</a>" if self.path == "/" else b"<h1>Sales</h1><p>Total sold: 815</p>") if ok else b"no"
            self.send_response(200 if ok else 401)
            if not ok:
                self.send_header("WWW-Authenticate", 'Basic realm="intranet"')
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server.server_port
    server.shutdown()


@pytest.mark.parametrize("url, clean, login", [
    ("https://bob:p%40ss@Shop.test:443/a?b=c@d", "https://Shop.test:443/a?b=c@d", ("bob", "p@ss", "https://shop.test")),
    ("http://bob@10.0.0.1:8080", "http://10.0.0.1:8080", ("bob", "", "http://10.0.0.1:8080")),
    ("https://medium.test/@bob", "https://medium.test/@bob", None),
    ("https://shop.test/?mail=a@b.test", "https://shop.test/?mail=a@b.test", None),
])
def test_the_sign_in_is_taken_out_of_an_address(url, clean, login):
    got = split_login(url, f"On {url} read it, mail me@x.test")
    assert got[:2] == (clean, f"On {clean} read it, mail me@x.test")
    assert got[2] == (login and dict(zip(("username", "password", "origin"), login)))


def _kept(folder) -> list[str]:
    return [f.name for f in folder.rglob("*") if f.is_file() and any(x in f.read_bytes() for x in (SECRET.encode(), b"hunt%26r2zz"))]


@pytest.mark.parametrize("in_task_only", [False, True])
def test_a_page_behind_a_sign_in_box_opens_and_the_password_is_kept_nowhere(tmp_path, intranet, in_task_only):
    url = f"http://bob:hunt%26r2zz@127.0.0.1:{intranet}/"
    actor = Actor([{"steps": [("click", ("link", "Sales"), "")], "expect": "Total sold: {answer}", "answer": "815"}])
    eng = _eng(tmp_path, actor)
    for calls in (1, 0):
        res = eng.act(f"On {url} open Sales and tell me the total sold", "" if in_task_only else url, fallback=False, trace_dir=tmp_path / "traces")
        assert (res.answer, res.model_calls) == ("815", calls), res.reason
        assert "r2zz" not in str(res.to_dict())
    eng.close()
    assert _kept(tmp_path) == [] and not any("r2zz" in seen for seen in actor.seen)


def test_without_the_right_password_the_run_says_so_and_asks_no_model(tmp_path, intranet):
    actor = Actor([])
    eng = _eng(tmp_path, actor)
    for who, why in (("", "asks for a user name"), ("bob:wrong0ne@", "did not accept")):
        res = eng.act("tell me the total sold", f"http://{who}127.0.0.1:{intranet}/", fallback=False)
        assert res.answer is None and why in res.reason and "wrong0ne" not in str(res.to_dict())
    assert actor.calls == 0
    assert "cannot sign in" in eng.run("what was the total sold?", f"http://bob:x@127.0.0.1:{intranet}/").reason
    eng.close()


def test_an_agent_can_use_such_an_address_too(tmp_path, intranet):
    eng = _eng(tmp_path, Actor([]))
    acts = AgentActions(eng, trace_dir=str(tmp_path / "traces"))
    out = acts.start("open Sales and tell me the total sold", f"http://bob:hunt%26r2zz@127.0.0.1:{intranet}/")
    assert out["status"] == "driving" and "r2zz" not in str(out)
    acts.step(out["session_id"], [{"verb": "click", "el": next(int(n) for n in re.findall(r"\[(\d+)\] link", str(out)))}])
    done = acts.done(out["session_id"], answer="815", evidence="Total sold: 815")
    assert done["ok"], done
    assert acts.start("tell me the total sold", f"http://127.0.0.1:{intranet}/")["status"] == "signed_out"
    eng.close()
    assert _kept(tmp_path) == []
