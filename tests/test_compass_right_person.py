"""A search by surname lists several people. A repeat has to answer for the one the task names, or ask the model."""

import json
import threading
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, urlsplit

import pytest

from compass import Compass
from compass.act_runner import somebody_else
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
    "the losses of one are the wins of the other": ("<div class=card><h3>{n}</h3><dl><dt>Wins</dt><dd>{i}</dd><dt>Losses</dt><dd>5</dd></dl></div>", {"sutovsky": [("Emil Sutovsky", "7")], "cramling": [("Anna Cramling", "5"), ("Pia Cramling", "3")]},
                                                    "how many wins does {} have?", ("Emil Sutovsky", "7"), {"Pia Cramling": "3"}),
    "the first number is in the other": ("<div class=card><h3>{n}</h3><dl><dt>Wins</dt><dd>{i}</dd></dl></div>", {"sutovsky": [("Emil Sutovsky", "7")], "cramling": [("Anna Cramling", "1"), ("Pia Cramling", "15")]},
                                         "how many wins does {} have?", ("Emil Sutovsky", "7"), {"Pia Cramling": "15"}),
    "the answer is a name too": (ROW, {"sutovsky": [("Emil Sutovsky", "Jan Timman")], "cramling": [("Anna Cramling", "Pia Cramling"), ("Pia Cramling", "Nona Berg")], "short": [("Nadia Berg", "Nigel Short")]},
                                 "who was the last opponent of {}?", ("Emil Sutovsky", "Jan Timman"), {"Pia Cramling": "Nona Berg", "Nigel Short": None}),
    "longer names with more words": (ROW, {"pixel 9": [("Google Pixel 9 128GB", "$799")], "iphone 15": [("Apple iPhone 15 Pro 128GB", "$1199"), ("Apple iPhone 15 128GB", "$699")], "iphone 16": [("iPhone 16 Pro", "$1299")]},
                                     PRICE, ("Pixel 9", "$799"), {"iPhone 15": "$699", "iPhone 16": None}),
    "her daughter": ("<div class=c><p>{n}</p><p>{i}</p></div>", {"sutovsky": [("GM Emil Sutovsky</p><p>Coach of GM Jan Timman", "2802007")],
                                                               "cramling": [("WFM Anna Cramling</p><p>Daughter of GM Pia Cramling", "32009232"), ("GM Pia Cramling</p><p>Coach of Juan Bellon", "1700030")]},
                     FIDE, ("Emil Sutovsky", "2802007"), {"Pia Cramling": "1700030"}),
    "the first match of somebody": (ROW, {"sutovsky": [("GM Emil Sutovsky", "1998")], "cramling": [("WFM Anna Cramling", "2015"), ("GM Pia Cramling", "1977")]},
                                    "in what year was the first match of {}?", ("Emil Sutovsky", "1998"), {"Pia Cramling": "1977"}),
    "the number before its label": ("<div class=card><h3>{n}</h3><p><b>{i}</b> wins</p><p><b>15</b> losses</p></div>", {"sutovsky": [("Emil Sutovsky", "37")], "cramling": [("Anna Cramling", "15"), ("Pia Cramling", "23")]},
                                    "how many wins does {} have?", ("Emil Sutovsky", "37"), {"Pia Cramling": "23"}),
    "only another one of the series": (ROW, {"pixel 9": [("Pixel 9", "$799")], "galaxy s24": [("Galaxy S24+", "$999")], "toy story": [("Toy Story 3", "$9")], "audi q5": [("Audi Q5 Sportback", "$50,000")]},
                                       PRICE, ("Pixel 9", "$799"), {"Galaxy S24": None, "Toy Story": None, "Audi Q5": None}),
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


def test_a_line_that_names_it_is_enough(search, tmp_path):
    rows = {"forgive": [("forgive", "forgave")], "teach": [("teach", "taught")], "steal": [("steel", "steeled")]}
    url = search(listing("<div><p>The past tense of {n} is {i}.</p><ul><li>Forms: <b>{i}</b></li></ul></div>", rows, "<h2>What is the past tense of {q}?</h2>"))
    a = Actor([{"steps": [("fill", ("textbox", "Name"), "forgive"), ("click", ("button", "Search"), "")]},
               {"done": True, "answer": "forgave", "evidence": "The past tense of forgive is forgave.", "params": {"verb": "forgive"}}])
    with closing(Compass(db_path=tmp_path / "c.sqlite", complete=a)) as e:
        assert e.act("what is the past tense of forgive?", url, fallback=False).learned
        for verb, want in (("teach", "taught"), ("steal", None)):
            a.turns = [{"done": False, "impossible": "asked the model"}]
            assert e.act(f"what is the past tense of {verb}?", url, fallback=False).answer == want


def test_a_line_that_only_repeats_the_search(search, tmp_path):
    url = search(lambda q: "<h2>{}</h2><p>The FIDE ID of {} is {}.</p>".format(*{"sutovsky": ("Emil Sutovsky", q, "2802007"), "short": ("Nadia Short", q, "400999")}[q.lower().split()[-1]]))
    a = Actor([{"steps": [("fill", ("textbox", "Name"), "Emil Sutovsky"), ("click", ("button", "Search"), "")]},
               {"done": True, "answer": "2802007", "evidence": "The FIDE ID of Emil Sutovsky is 2802007.", "params": {"player": "Emil Sutovsky"}}])
    with closing(Compass(db_path=tmp_path / "c.sqlite", complete=a)) as e:
        assert e.act(FIDE.format("Emil Sutovsky"), url, fallback=False).learned
        a.turns = [{"done": False, "impossible": "asked the model"}]
        assert e.act(FIDE.format("Nigel Short"), url, fallback=False).answer is None


def test_the_mark_after_a_name_is_no_part_of_the_answer(search, tmp_path):
    url = search(listing("<tr><td>{n}</td><td>{i}</td><td>15</td></tr>", {"rye bread": [("Rye bread", "62")], "red lentils": [("Red lentils #", "21")]}))
    assert repeats(url, tmp_path / "c.sqlite", "what is the index of {}?", ("Rye bread", "62"), ["Red lentils"], "Rye bread", "Rye bread 62 15") == {"Red lentils": "21"}


def test_a_heading_that_repeats_the_search_says_nothing(search, tmp_path):
    rows = {"emil sutovsky": [("Sutovsky, Emil", "2802007")], "nigel short": [("Short, N.", "400999")]}
    url = search(listing("<li><b>{n}</b> <span>{i}</span></li>", rows, "<section><h2>Players named {q}</h2>"))
    assert repeats(url, tmp_path / "c.sqlite", FIDE, ("Emil Sutovsky", "2802007"), ["Nigel Short"], "Emil Sutovsky") == {"Nigel Short": None}


def test_the_button_of_another_one_is_not_what_was_asked_for(search, tmp_path):
    shape = "<div class=c><h3>{n}</h3><p>GM</p><button onclick=\"this.nextElementSibling.textContent='{i}'\">Show ID</button><span></span></div>"
    url = search(listing(shape, CRAMLINGS, "<h2>Results for {q}</h2>"))
    a = Actor([{"steps": [("fill", ("textbox", "Name"), "Emil Sutovsky"), ("click", ("button", "Search"), "")]}, {"steps": [("click", ("button", "Show ID"), "")]},
               {"done": True, "answer": "2802007", "evidence": "2802007", "params": {"player": "Emil Sutovsky"}}])
    with closing(Compass(db_path=tmp_path / "c.sqlite", complete=a)) as e:
        assert e.act(FIDE.format("Emil Sutovsky"), url, fallback=False).learned
        for name, want in (("Pia Cramling", "1700030"), ("Nigel Short", None)):
            a.turns = [{"done": False, "impossible": "asked the model"}]
            assert e.act(FIDE.format(name), url, fallback=False).answer == want


def test_the_table_on_the_page_of_another_one(search, tmp_path):
    years = "<table><tr><th>Year</th><th>Rapid</th><th>Blitz</th></tr><tr><td>2023</td><td>{i}</td><td>99</td></tr><tr><td>2024</td><td>98</td><td>97</td></tr></table>"
    url = search(lambda q: (lambda n, i: f"<h2>{n}</h2>" + years.replace("{i}", i))(*{"sutovsky": ("Sutovsky, Emil", "2611"), "short": ("Short, Nadia", "1811")}[q.lower().split()[-1]]))
    say, who = "what was the {} rating of {} in {}?", {"player": "Emil Sutovsky", "format": "Rapid", "year": "2023"}
    a = Actor([{"steps": [("fill", ("textbox", "Name"), "Sutovsky"), ("click", ("button", "Search"), "")]}, {"done": True, "answer": "2611", "evidence": "2611", "params": who}])
    with closing(Compass(db_path=tmp_path / "c.sqlite", complete=a)) as e:
        assert e.act(say.format("Rapid", "Emil Sutovsky", "2023"), url, fallback=False).learned
        a.turns = [{"done": False, "impossible": "asked the model"}]
        assert e.act(say.format("Rapid", "Nigel Short", "2023"), url, fallback=False).answer is None


@pytest.mark.parametrize("typed", ["Sutovsky", "Emil Sutovsky"])
def test_a_record_shown_in_boxes_on_the_same_page_is_not_of_the_first_who_is_called_so(typed, tmp_path, shop, page):  # noqa: F811
    page("/who", "<h1>Players</h1><input id=q aria-label=Name><button onclick=\"const r = {sutovsky: ['Emil Sutovsky', '2802007'], cramling: ['Anna Cramling', '32009232']}[q.value.toLowerCase().split(' ').pop()]; "
                 "a.value = r[0]; b.value = r[1]\">Search</button><p>Found: <input id=a aria-label=Player> <input id=b aria-label=FIDE></p>")
    assert repeats(shop.url + "/who", tmp_path / "c.sqlite", FIDE, ("Emil Sutovsky", "2802007"), ["Pia Cramling"], typed, 'Box "FIDE": 2802007') == {"Pia Cramling": None}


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


def test_first_score_shown_for_someone_still_checks_whose_it_is(search, tmp_path):
    url = search(listing(ROW, CRAMLINGS, "<h2>Results for {q}</h2>"))
    assert repeats(url, tmp_path / "c.sqlite", "What is the first score shown for {}?", ("Emil Sutovsky", "2802007"), ["Nigel Short"], "Emil Sutovsky") == {"Nigel Short": None}


def test_an_autocomplete_option_click_still_checks_whose_result_it_is(tmp_path):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            u = urlsplit(self.path)
            if u.path == "/ta-s":
                q = dict(parse_qsl(u.query)).get("search", "")
                card = "<div class=c><h3>Emil Sutovsky</h3><p>Federation: SWE</p><p>2802007</p></div>" if "sutovsky" in q.lower() else "<div class=c><h3>Nadia Short</h3><p>Federation: SWE</p><p>400999</p></div>"
                body = f"<!doctype html><meta charset=utf-8><title>T</title><h2>Results for {q}</h2>{card}".encode()
            else:
                body = (b"<!doctype html><meta charset=utf-8><title>T</title><h1>Players</h1>"
                        b"<input id=q aria-label=Name oninput=\"o.textContent=q.value;o.style.display='block'\">"
                        b"<div id=o role=option style='display:none' onclick=\"location='/ta-s?search='+encodeURIComponent(this.textContent)\"></div>")
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    s = ThreadingHTTPServer(("127.0.0.1", 0), H)
    s.daemon_threads = True
    threading.Thread(target=s.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{s.server_port}/"
        a = Actor([{"steps": [("fill", ("textbox", "Name"), "Emil Sutovsky")]},
                   {"steps": [("click", ("option", "Emil Sutovsky"), "")]},
                   {"done": True, "answer": "2802007", "evidence": "2802007", "expect": "2802007", "params": {"player": "Emil Sutovsky"}}])
        with closing(Compass(db_path=tmp_path / "c.sqlite", complete=a)) as e:
            assert e.act("What is the FIDE ID of Emil Sutovsky?", url, fallback=False).learned
            a.turns = [{"done": False, "impossible": "asked the model"}]
            assert e.act("What is the FIDE ID of Nigel Short?", url, fallback=False).answer is None
    finally:
        s.shutdown()


def test_flat_fallback_beside_does_not_bypass_right_person_check(search, tmp_path):
    def body(q: str) -> str:
        who, val = ("Emil Sutovsky", "2802007") if "sutovsky" in q.lower() else ("Nadia Short", "400999")
        return f"<h2>Results for {q}</h2><h3>{who}</h3><p>rating: <span>{val}</span></p><h3>Other</h3><p>rating: <span>0000000</span></p>"
    assert repeats(search(body), tmp_path / "c.sqlite", "What is the rating of {}?", ("Emil Sutovsky", "2802007"), ["Nigel Short"], "Emil Sutovsky", "rating: 2802007") == {"Nigel Short": None}


def test_a_quote_line_under_a_longer_variant_heading_is_rejected(search, tmp_path):
    def body(q: str) -> str:
        head, val = ("Pixel 9", "$799") if "pixel" in q.lower() else ("iPhone 15 Pro", "$1199")
        return f"<h2>{head}</h2><p>Quote for {q}: {val}</p>"
    assert repeats(search(body), tmp_path / "c.sqlite", "What is the quote for {}?", ("Pixel 9", "$799"), ["iPhone 15"], "Pixel 9", "Quote for Pixel 9: $799") == {"iPhone 15": None}


def test_swapped_name_without_comma_is_another_person(search, tmp_path):
    rows = {"emil sutovsky": [("Emil Sutovsky", "1977")], "paul george": [("George Paul", "1955")]}
    assert repeats(search(listing(ROW, rows, "<h2>Results for {q}</h2>")), tmp_path / "c.sqlite", "What is the birth year of {}?", ("Emil Sutovsky", "1977"), ["Paul George"], "Emil Sutovsky") == {"Paul George": None}


def test_same_element_answer_still_rejects_extra_variant_word(search, tmp_path):
    rows = {"pixel 9": [("Pixel 9", "Pixel 9 Standard")], "galaxy s24": [("Galaxy S24", "Galaxy S24+ Standard")]}
    url = search(listing("<div class=c><p>Model</p><p>{i}</p></div>", rows, "<h2>Results for {q}</h2>"))
    assert repeats(url, tmp_path / "c.sqlite", "What is the full edition name of {}?", ("Pixel 9", "Pixel 9 Standard"), ["Galaxy S24"], "Pixel 9") == {"Galaxy S24": None}


def test_uppercase_h1_still_rejects_swapped_name(search, tmp_path):
    def body(q: str) -> str:
        who, val = ("Emil Sutovsky", "1977") if "sutovsky" in q.lower() else ("George Paul", "1955")
        return f"<style>h1{{text-transform:uppercase}}</style><div class=p><h1>{who}</h1><h2>Results for {q}</h2><div><div><div><div><div><p>Born: <span>{val}</span></p></div></div></div></div></div></div>"
    assert repeats(search(body), tmp_path / "c.sqlite", "What is the birth year of {}?", ("Emil Sutovsky", "1977"), ["Paul George"], "Emil Sutovsky") == {"Paul George": None}


def test_quote_line_under_swapped_name_heading_is_rejected(search, tmp_path):
    def body(q: str) -> str:
        who, val = ("Emil Sutovsky", "$799") if "sutovsky" in q.lower() else ("George Paul", "$1199")
        return f"<h2>{who}</h2><p>Quote for {q}: {val}</p>"
    assert repeats(search(body), tmp_path / "c.sqlite", "What is the quote for {}?", ("Emil Sutovsky", "$799"), ["Paul George"], "Emil Sutovsky", "Quote for Emil Sutovsky: $799") == {"Paul George": None}


def test_a_line_that_ends_in_a_longer_name_is_about_something_else(search, tmp_path):
    def body(q: str) -> str:
        return "<p>17 reviews for Pixel 9</p>" if "pixel" in q.lower() else "<p>42 reviews for iPhone 15 Pro</p>"
    assert repeats(search(body), tmp_path / "c.sqlite", "How many reviews has {}?", ("Pixel 9", "17"), ["iPhone 15"], "Pixel 9", "17 reviews for Pixel 9") == {"iPhone 15": None}


@pytest.mark.parametrize("under", ["<h2>{q} biography</h2><p>The FIDE ID of {q} is {i}.</p>", "<h2>Short biography</h2><p>The FIDE ID of {q} is {i}.</p>",
                                   "<section><h2>Results for {q}</h2><table><tr><td>FIDE ID<td>{i}</table></section>"])
def test_a_heading_under_the_name_that_was_there_before_too(under, search, tmp_path):
    ids = {"Emil Sutovsky": "2802007", "Nigel Short": "400025"}
    line = "The FIDE ID of Emil Sutovsky is 2802007." if "{q} is" in under else "FIDE ID 2802007"
    assert repeats(search(lambda q: f"<h1>{q}</h1>" + under.format(q=q, i=ids[q])), tmp_path / "c.sqlite", "What is the FIDE ID of {}?", ("Emil Sutovsky", "2802007"),
                   ["Nigel Short"], "Emil Sutovsky", line) == {"Nigel Short": "400025"}


def test_a_heading_with_the_same_word_after_every_name(search, tmp_path):
    prices = {"Pixel 9": "$799", "iPhone 15": "$999"}
    assert repeats(search(lambda q: f"<h1>{q} overview</h1><p>Quote for {q}: {prices[q]}</p>"), tmp_path / "c.sqlite", "What is the quote for {}?", ("Pixel 9", "$799"),
                   ["iPhone 15"], "Pixel 9", "Quote for Pixel 9: $799") == {"iPhone 15": "$999"}


def test_which_headings_name_something_else():
    known = {"the", "past", "tense", "of", "is", "what", "in", "for"}
    for h, n in (("Nadia Short", "Nigel Short"), ("GEORGE PAUL", "Paul George"), ("iPhone 15 case", "iPhone 15"), ("Paul George (politician)", "Paul George"), ("Nadia, daughter of Nigel Short", "Nigel Short"), ("iPhone 15 Pro", "iPhone 15"), ("IPHONE 15 PRO", "iPhone 15"), ("Galaxy S24+", "Galaxy S24"), ("Paris, Texas", "Paris"),
                 ("Son of Nigel Short", "Nigel Short"), ("Return of the Jedi", "Jedi")):
        assert somebody_else(h, n, known), h
    for h, n in (("What's the past tense of teach? Here's the word you're looking for.", "teach"), ("Weather in Paris", "Paris"),
                 ("Pixel 9: prices", "Pixel 9"), ("Short, Nigel", "Nigel Short"), ("SHORT Nigel", "Nigel Short"), ("Results for Nadia Short", "Nigel Short"), ("Nigel Short", "Nigel Short")):
        assert not somebody_else(h, n, known), h


def test_a_sentence_for_a_heading_is_nobody_else(search, tmp_path):
    def body(q: str) -> str:
        return f"<h1>What is the past tense of {q}?</h1><h2>What's the past tense of {q}? Here's the word you're looking for.</h2><p>The past tense of {q} is {dict(forgive='forgave', teach='taught')[q]}.</p>"
    assert repeats(search(body), tmp_path / "c.sqlite", "What is the past tense of {}?", ("forgive", "forgave"), ["teach"], "forgive", "The past tense of forgive is forgave.") == {"teach": "taught"}


def test_the_title_of_a_drawn_chart_says_whose_table_it_is(search, tmp_path):
    def body(q: str) -> str:
        who, val, top = {"Ljubljana": ("Ljubljana", "26.5", 30), "Windhoek": ("Windhoek", "21.2", 25), "Santiago": ("Santiago de Cuba", "31.0", 40)}[q]
        return (f"<div class=page><div class=chart><svg width=300 height=60 font-size=11><text y=20 font-size=16>{who}</text><text y=40>Temp</text><text y=55>{top}</text></svg></div>"
                f"<table><tr><th>Month</th><th>Rainfall</th></tr><tr><td>Jun</td><td>{top - 1}</td></tr><tr><td>Jul</td><td>{val}</td></tr></table></div>")
    assert repeats(search(body), tmp_path / "c.sqlite", "What is the rainfall in Jul in {}?", ("Ljubljana", "26.5"), ["Windhoek", "Santiago"], "Ljubljana", "Jul 26.5") == {
        "Windhoek": "21.2", "Santiago": None}


def test_a_name_in_the_legend_of_a_chart_is_not_whose_table_it_is(search, tmp_path):
    def body(q: str) -> str:
        who, val, other = ("Emil Sutovsky", "2600", "") if "Emil" in q else ("Anna Cramling", "2200", "<text y=55>Pia Cramling</text>")
        return (f"<div class=page><div class=chart><svg width=300 height=60 font-size=11><text y=20 font-size=16>Rating</text><text y=40>{who}</text>{other}</svg></div>"
                f"<table><tr><td>Best</td><td>{val}</td></tr></table></div>")
    assert repeats(search(body), tmp_path / "c.sqlite", "What is the best rating of {}?", ("Emil Sutovsky", "2600"), ["Pia Cramling"], "Emil Sutovsky", "Best 2600") == {"Pia Cramling": None}


def test_the_opponent_in_a_card_is_not_the_player(search, tmp_path):
    def body(q: str) -> str:
        who, other, val = ("Sutovsky, Emil", "Timman, Jan", "2611") if "Emil" in q else ("Cramling, Anna", "Cramling, Pia", "2200")
        return f"<h2>Results for {q}</h2><div class=card><p>Player</p><b>{who}</b><p>Opponent</p><b>{other}</b><p>Player rating</p><p>{val}</p></div>"
    assert repeats(search(body), tmp_path / "c.sqlite", "What is the player rating of {}?", ("Emil Sutovsky", "2611"), ["Pia Cramling"], "Emil Sutovsky") == {"Pia Cramling": None}


def test_a_line_that_repeats_the_search_under_the_heading_of_somebody_else(search, tmp_path):
    def body(q: str) -> str:
        who, val = ("Emil Sutovsky", "2802007") if "Emil" in q else ("Nadia Short", "400999")
        return f"<h2>{who}</h2><p>The FIDE ID of {q} is {val}.</p>"
    assert repeats(search(body), tmp_path / "c.sqlite", "What is the FIDE ID of {}?", ("Emil Sutovsky", "2802007"), ["Pia Cramling"], "Emil Sutovsky",
                   "The FIDE ID of Emil Sutovsky is 2802007.") == {"Pia Cramling": None}
