"""A search by surname lists several people. A repeat has to answer for the one the task names, or ask the model."""

import json
import threading
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, urlsplit

import pytest

from compass import Compass
from tests.test_compass_actions import Actor

PEOPLE = {
    "sutovsky": [("Sutovsky", "Emil", "2802007")],
    "cramling": [("Cramling Bellon", "Anna", "32009232"), ("Cramling", "Pia", "1700030"), ("Cramling", "Dan", "1700049")],
    "sadler": [("Sadler", "Ann", "452815"), ("Sadler", "Matthew D", "400173")],
    "short": [("Short", "Nadia", "400999")],
}
FORMS = {"last, first": lambda x, f: f"{x}, {f}", "first last": lambda x, f: f"{f} {x}", "LAST First": lambda x, f: f"{x.upper()} {f}"}
SHAPES = {
    "divs": "<div class=row><div class=id>{i}</div><div class=nm>{n}</div><div>SWE</div></div>",
    "cards": "<div class=c><h3>{n}</h3><p>Federation: SWE</p><p>FIDE ID</p><p>{i}</p></div>",
}


@pytest.fixture
def players():
    servers = []

    def start(form: str, shape: str) -> str:
        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                q = dict(parse_qsl(urlsplit(self.path).query)).get("search", "")
                rows = PEOPLE.get(q.lower().split()[-1], []) if q else []
                found = f"<h2>Results for {q}</h2>" + "".join(SHAPES[shape].format(n=FORMS[form](x, f), i=i) for x, f, i in rows) if q else ""
                body = ("<!doctype html><meta charset=utf-8><title>T</title><h1>Players</h1><form action=/s><input name=search type=search "
                        f"aria-label=Name><button>Search</button></form>{found}").encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        s = ThreadingHTTPServer(("127.0.0.1", 0), H)
        s.daemon_threads = True
        threading.Thread(target=s.serve_forever, daemon=True).start()
        servers.append(s)
        return f"http://127.0.0.1:{s.server_port}/"

    yield start
    for s in servers:
        s.shutdown()


def turns(typed: str, name: str, fide: str) -> list[dict]:
    return [{"steps": [("fill", ("textbox", "Name"), typed), ("click", ("button", "Search"), "")]},
            {"done": True, "answer": fide, "evidence": fide, "expect": fide, "params": {"player": name}}]


def ask(e: Compass, a: Actor, url: str, name: str):
    a.turns = [{"done": False, "impossible": "asked the model"}]
    return e.act(f"what is the FIDE ID of the grandmaster {name}?", url, fallback=False).answer


@pytest.mark.parametrize("typed", ["Sutovsky", "Emil Sutovsky"])
@pytest.mark.parametrize("shape", list(SHAPES))
@pytest.mark.parametrize("form", list(FORMS))
def test_a_repeat_never_answers_for_another_person(players, tmp_path, form, shape, typed):
    url, a = players(form, shape), Actor(turns(typed, "Emil Sutovsky", "2802007"))
    with closing(Compass(db_path=tmp_path / "c.sqlite", complete=a)) as e:
        assert e.act("what is the FIDE ID of the grandmaster Emil Sutovsky?", url, fallback=False).learned
        assert ask(e, a, url, "Emil Sutovsky") == "2802007"  # the same task again needs no model
        # Pia is the second of three, Matthew is listed with a middle initial, of the Shorts only Nadia is there
        assert ask(e, a, url, "Pia Cramling") == (None if form == "LAST First" else "1700030")
        assert ask(e, a, url, "Matthew Sadler") in (None, "400173")
        assert ask(e, a, url, "Nigel Short") is None


def test_a_route_saved_before_is_learned_anew(players, tmp_path):
    url, a = players("last, first", "cards"), Actor(turns("Emil Sutovsky", "Emil Sutovsky", "2802007"))
    with closing(Compass(db_path=tmp_path / "c.sqlite", complete=a)) as e:
        assert e.act("what is the FIDE ID of the grandmaster Emil Sutovsky?", url, fallback=False).learned
        (skill,) = e.store.all_action_skills()
        assert skill["answer"].pop("whose") == {"player": 1}
        skill["answer"].pop("beside", None)
        e.store.save_action_skill(skill)
        assert "whose" not in json.dumps(e.store.all_action_skills())
        assert ask(e, a, url, "Matthew Sadler") is None
