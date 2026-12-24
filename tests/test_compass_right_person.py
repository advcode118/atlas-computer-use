"""A search by surname lists several people. A repeat has to answer for the one the task names, or ask the model."""

import json
import threading
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, urlsplit

import pytest

from compass import Compass
from tests.test_compass_actions import Actor
from tests.test_compass_several import page, shop  # noqa: F401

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
        assert skill["answer"].pop("whose") ["player"]["up"] == 1
        skill["answer"].pop("beside", None)
        e.store.save_action_skill(skill)
        assert "whose" not in json.dumps(e.store.all_action_skills())
        assert ask(e, a, url, "Matthew Sadler") is None


ROW = "<div class=c><h3>{n}</h3><p>Federation: SWE</p><p>{i}</p></div>"
CRAMLINGS = {"sutovsky": [("Emil Sutovsky", "2802007")], "cramling": [("Anna Cramling Bellon", "32009232"), ("Pia Cramling", "1700030")], "short": [("Nadia Short", "400999")]}
FIDE = "what is the FIDE ID of the grandmaster {}?"
PRICE = "what is the price of the {}?"
OTHER_PAGES = {  # how the page lists them, the rows per search, the task, the first visit, the repeats and what they may answer besides asking the model
    "a list without boxes": ("<h3>{n}</h3><p>{i}</p>", CRAMLINGS, FIDE, ("Emil Sutovsky", "2802007"), {"Pia Cramling": "1700030", "Nigel Short": None}),
    "a name row over a data row": ("<tr><td colspan=2>{n}</td></tr><tr><td>Sweden</td><td>{i}</td></tr>", CRAMLINGS, FIDE, ("Emil Sutovsky", "2802007"), {"Pia Cramling": "1700030"}),
    "a name over two rows": ("<tr><td rowspan=2>{n}</td><td>GM</td></tr><tr><td>{i}</td></tr>", CRAMLINGS, FIDE, ("Emil Sutovsky", "2802007"), {"Pia Cramling": "1700030"}),
    "a label in each card": ("<div class=card><h3>{n}</h3><dl><dt>FIDE ID</dt><dd>{i}</dd></dl></div>", CRAMLINGS, FIDE, ("Emil Sutovsky", "2802007"), {"Pia Cramling": "1700030"}),
    "initials only": ("<li><b>{n}</b> <span>{i}</span></li>", {"sutovsky": [("Sutovsky, E.", "2802007")], "cramling": [("Cramling, A.", "32009232"), ("Cramling, P.", "1700030")]},
                      FIDE, ("Emil Sutovsky", "2802007"), {"Pia Cramling": "1700030"}),
    "long cards": ("<div class=c><h3>{n}</h3><p>" + "Long biography text. " * 90 + "</p><p>{i}</p></div>", CRAMLINGS, FIDE, ("Emil Sutovsky", "2802007"), {"Pia Cramling": "1700030"}),
    "short names": (ROW, {"lee": [("Yan Lee", "1111")], "li bo": [("Xu Bo", "5550"), ("Li Bo", "5551")], "李娜": [("李娜娜", "2220")]}, FIDE, ("Yan Lee", "1111"), {"Li Bo": "5551", "李娜": None}),
    "a longer name first": (ROW, {"pixel 9": [("Google Pixel 9", "$799")], "iphone 15": [("iPhone 15 Pro", "$1199"), ("iPhone 15", "$699")],
                                 "galaxy s24": [("Galaxy A55, trade in your S24", "$399"), ("Galaxy S24", "$650")]}, PRICE, ("Pixel 9", "$799"), {"iPhone 15": "$699", "Galaxy S24": "$650"}),
    "named in another one's answer": (ROW, {"sutovsky": [("Emil Sutovsky", "beat Jan Timman")], "cramling": [("Anna Cramling", "lost to Pia Cramling"), ("Pia Cramling", "beat Nona Berg")], "short": [("Nadia Short", "lost to Nigel Short")]},
                                      "how did the last game of {} end?", ("Emil Sutovsky", "beat Jan Timman"), {"Pia Cramling": "beat Nona Berg", "Nigel Short": None}),
    "both ways round": (ROW, {"emil sutovsky": [("Emil Sutovsky", "1977")], "james henry": [("Henry, James", "1843"), ("James Henry", "1798")]},
                        "what is the birth year of {}?", ("Emil Sutovsky", "1977"), {"James Henry": "1798"}),
}


def listing(shape: str, rows: dict, head: str = ""):
    """The page of what a search finds, by the whole text or by its last word."""
    def found_by(q: str) -> str:
        found = "".join(shape.format(n=n, i=i) for n, i in rows.get(q.lower()) or rows.get(q.lower().split()[-1], []))
        return head.format(q=q) + (f"<table>{found}</table>" if shape.startswith("<tr") else f"<div class=list>{found}</div>") + ("</section>" if "<section" in head else "")
    return found_by


@pytest.fixture
def search():
    servers = []

    def start(show) -> str:
        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                q = dict(parse_qsl(urlsplit(self.path).query)).get("search", "")
                body = ("<!doctype html><meta charset=utf-8><title>T</title><h1>Search</h1><form action=/s><input name=search type=search "
                        f"aria-label=Name><button>Search</button></form>{show(q) if q else ''}").encode()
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


def repeats(url: str, db, task: str, first: tuple[str, str], names, typed: str, evidence: str = "") -> dict:
    a = Actor([{"steps": [("fill", ("textbox", "Name"), typed), ("click", ("button", "Search"), "")]},
               {"done": True, "answer": first[1], "evidence": evidence or first[1], "expect": first[1], "params": {"thing": first[0]}}])
    with closing(Compass(db_path=db, complete=a)) as e:
        assert e.act(task.format(first[0]), url, fallback=False).learned
        got = {}
        for n in names:
            a.turns = [{"done": False, "impossible": "asked the model"}]
            got[n] = e.act(task.format(n), url, fallback=False).answer
        return got


@pytest.mark.parametrize("whole", [True, False])
@pytest.mark.parametrize("which", list(OTHER_PAGES))
def test_other_pages_never_answer_for_another_one_either(search, tmp_path, which, whole):
    shape, rows, task, first, want = OTHER_PAGES[which]
    if not whole and first[0].split()[-1].lower() not in rows:
        pytest.skip("this page finds nothing by the last word")
    got = repeats(search(listing(shape, rows)), tmp_path / "c.sqlite", task, first, want, first[0] if whole else first[0].split()[-1])
    assert all(got[n] in (None, x) for n, x in want.items()), got


def test_a_heading_that_repeats_the_search_says_nothing(search, tmp_path):
    rows = {"emil sutovsky": [("Sutovsky, Emil", "2802007")], "nigel short": [("Short, N.", "400999")]}
    url = search(listing("<li><b>{n}</b> <span>{i}</span></li>", rows, "<section><h2>Players named {q}</h2>"))
    assert repeats(url, tmp_path / "c.sqlite", FIDE, ("Emil Sutovsky", "2802007"), ["Nigel Short"], "Emil Sutovsky") == {"Nigel Short": None}


def test_a_record_shown_in_boxes_on_the_same_page_is_not_of_the_first_who_is_called_so(tmp_path, shop, page):  # noqa: F811
    page("/who", "<h1>Players</h1><input id=q aria-label=Name><button onclick=\"const r = {sutovsky: ['Emil Sutovsky', '2802007'], cramling: ['Anna Cramling', '32009232']}[q.value.toLowerCase()]; "
                 "a.value = r[0]; b.value = r[1]\">Search</button><p>Found: <input id=a aria-label=Player> <input id=b aria-label=FIDE></p>")
    assert repeats(shop.url + "/who", tmp_path / "c.sqlite", FIDE, ("Emil Sutovsky", "2802007"), ["Pia Cramling"], "Sutovsky", 'Box "FIDE": 2802007') == {"Pia Cramling": None}


def test_the_first_result_is_whatever_comes_first(search, tmp_path):
    rows = {"wireless mouse": [("Logitech M185 Wireless Mouse", "$12")], "running shoes": [("Nike Pegasus 41", "$120")], "laptops": [("Lenovo Laptop E14", "$600")]}
    url = search(listing(ROW, rows, "<h2>Results for {q}</h2>"))
    assert repeats(url, tmp_path / "c.sqlite", "what is the price of the first result for {}?", ("wireless mouse", "$12"), ["running shoes", "laptops"],
                   "wireless mouse") == {"running shoes": "$120", "laptops": "$600"}


def test_the_name_in_a_table_row_is_still_read_without_the_model(search, tmp_path):
    url = search(listing("<tr><td>{n}</td><td>{i}</td></tr>", CRAMLINGS))
    assert repeats(url, tmp_path / "c.sqlite", FIDE, ("Emil Sutovsky", "2802007"), ["Pia Cramling"], "Sutovsky") == {"Pia Cramling": "1700030"}


FOUND_AGAIN = {  # repeats that an earlier form of the check gave to the model for no reason
    "the maker is called like the film": ("<div class=card><div class=title>{n}</div><div class=maker>{n} LLC</div><p>PG</p><p>{i}</p></div>",
                                          {"whiplash": [("Whiplash", "49066")], "coraline": [("Coraline", "45001")]}, "Whiplash", "Coraline"),
    "a mark beside the number": ("<tr><td>{n}</td><td><i>#</i> <b>{i}</b></td><td>15</td></tr>",
                                 {"rye bread": [("Rye bread", "62")], "red lentils": [("Red lentils", "21")]}, "Rye bread", "Red lentils"),
    "a page about one thing": ("<h1>{n}</h1><p>" + "A long story about it. " * 80 + "</p><ul><li>Network</li><li>More of {n} here</li></ul><div><div><div><div><div><p>{i}</p></div></div></div></div></div>",
                               {"breaking bad": [("Breaking Bad", "48 minutes")], "twin peaks": [("Twin Peaks", "53 minutes")]}, "Breaking Bad", "Twin Peaks"),
}


@pytest.mark.parametrize("which", list(FOUND_AGAIN))
def test_its_own_answer_is_still_read_without_the_model(search, tmp_path, which):
    shape, rows, first, then = FOUND_AGAIN[which]
    said = rows[then.lower()][0][1]
    got = repeats(search(listing(shape, rows)), tmp_path / "c.sqlite", "what is the number or length given for {}?", (first, rows[first.lower()][0][1]), [then], first)
    assert said in str(got[then])
