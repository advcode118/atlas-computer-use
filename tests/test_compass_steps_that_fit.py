"""Saved steps on pages that are the same thing drawn or loaded a little differently."""

import json
import threading
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, unquote, urlsplit

import pytest

from compass import Compass
from compass.act_runner import best_by_place, names_row
from compass.actions import same_option, title_beside
from tests.test_compass_actions import Actor


@pytest.fixture
def site():
    servers = []

    def start(page) -> tuple[str, list[str]]:
        asked: list[str] = []

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                if "favicon" not in self.path:
                    asked.append(self.path)
                u = urlsplit(self.path)
                body = ("<!doctype html><meta charset=utf-8><title>T</title>" + page(unquote(u.path), dict(parse_qsl(u.query)), asked)).encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                asked.append("POST " + self.path)
                self.send_response(204)
                self.end_headers()

        s = ThreadingHTTPServer(("127.0.0.1", 0), H)
        s.daemon_threads = True
        threading.Thread(target=s.serve_forever, daemon=True).start()
        servers.append(s)
        return f"http://127.0.0.1:{s.server_port}/", asked

    yield start
    for s in servers:
        s.shutdown()


SEARCH = "<h1>Search</h1><form id=f action=/s><input name=q type=search aria-label=Name><button>Search</button></form>"


def turns(typed: str, answer: str, line: str, params: dict) -> list[dict]:
    return [{"steps": [("fill", ("textbox", "Name"), typed), ("click", ("button", "Search"), "")]},
            {"done": True, "answer": answer, "evidence": line, "expect": line, "params": params}]


def again(e: Compass, a: Actor, task: str, url: str):
    a.turns = [{"done": False, "impossible": "asked the model"}]
    return e.act(task, url, fallback=False)


CLIMATE = {"Ljubljana": ("14.6", "26.5", "117.0"), "Windhoek": ("5.1", "21.2", "0.3")}


def test_a_column_called_maximum_is_no_superlative(site, tmp_path):
    """"Mean daily maximum" is the name of a column, not a wish for the biggest number of the table."""
    def page(path, q, asked):
        if "q" not in q:
            return SEARCH
        lo, hi, rain = CLIMATE[q["q"]]
        return (f"<h1>{q['q']}</h1><table><tr><th>Month</th><th>Mean daily minimum (°C)</th><th>Mean daily maximum (°C)</th><th>Rain</th></tr>"
                f"<tr><td>Jun</td><td>1.0</td><td>2.0</td><td>3.0</td></tr><tr><td>Jul</td><td>{lo}</td><td>{hi}</td><td>{rain}</td></tr></table>")
    url, _ = site(page)
    ask = "look up {}. What is its mean daily maximum temperature in July according to the table?"
    a = Actor(turns("Ljubljana", "26.5", "Jul 14.6 26.5 117.0", {"city": "Ljubljana"}))
    with closing(Compass(db_path=tmp_path / "c.sqlite", complete=a)) as e:
        assert e.act(ask.format("Ljubljana"), url, fallback=False).learned
        assert again(e, a, ask.format("Windhoek"), url).answer == "21.2"


def test_the_highest_when_the_task_names_no_month():
    el = {"sel": "table > tr:nth-child(3) > td", "col": "highest temperature"}
    two = {"sel": "table > tbody > tr:nth-child(3) > td:nth-child(2)", "label": "jul", "asked": False}  # a table of two columns
    assert best_by_place({"summary": "what is the highest temperature in {city}?", "answer": {"el": two, "pre": "Jul "}, "steps": [], "start_url": "http://x/"})
    for more in ({}, {"around": "month rain highest temperature"}):
        assert best_by_place({"summary": "what is the highest temperature in {city}?", "answer": {"el": el, "pre": "Jul 14.6 ", **more}, "steps": [], "start_url": "http://x/"})


def test_the_highest_of_a_column_is_still_a_superlative():
    el = {"sel": "table > tr:nth-child(3) > td", "col": "mean daily maximum"}
    assert best_by_place({"summary": "the highest temperature between {a} and {b}", "answer": {"el": {**el, "col": "highest"}, "pre": "{a} "}, "steps": [], "start_url": "http://x/"})
    assert best_by_place({"summary": "the city with the highest mean daily maximum", "answer": {"el": el}, "steps": [], "start_url": "http://x/"})
    assert best_by_place({"summary": "the cheapest hotel", "answer": {"el": {**el, "col": "price"}}, "steps": [], "start_url": "http://x/"})
    assert not best_by_place({"summary": "mean daily maximum in July", "answer": {"el": el, "pre": "Jul 14.6 ", "one_row": True}, "steps": [], "start_url": "http://x/"})


CARS = {"Subaru Outback": ("OLD MODEL Subaru Outback Mar 2021 - Mar 2026 TESTED 2021", "88%"),
        "Isuzu D-MAX": ("Isuzu D-Max Sep 2022 - onwards TESTED 2022", "86%"), "Kia Rio": ("Kia Rio Jan 2017 - Mar 2021 TESTED 2017", "91%")}


def test_a_link_with_two_values_among_other_words_is_one_short_question(site, tmp_path):
    ids = list(CARS)

    def page(path, q, asked):
        if "q" in q:
            name = CARS[q["q"]][0]
            return (f"<h1>{q['q']}</h1><a href='/r/{ids.index(q['q'])}c5'>{name}</a> <a href='/r/9d9'>{q['q']} Jan 2010 - Feb 2022 TESTED 2010</a>")
        if path.startswith("/r/"):
            car = ids[int(path[3])]
            return f"<h1>{car}</h1><p>Adult Occupant Protection: {CARS[car][1]}</p>"
        return SEARCH
    url, _ = site(page)
    ask = "search for the {} and open the rating tested in {}. What is its Adult Occupant Protection score?"
    a = Actor([{"steps": [("fill", ("textbox", "Name"), "Subaru Outback"), ("click", ("button", "Search"), "")]},
               {"steps": [("click", ("link", CARS["Subaru Outback"][0]), "")]},
               {"done": True, "answer": "88%", "evidence": "Adult Occupant Protection: 88%", "expect": "x", "params": {"car": "Subaru Outback", "year": "2021"}}])

    def model(**kw):  # which of the links near it: the one that says when it was tested
        if kw.get("tag") != "act_pick":
            return a(**kw)
        ask_ = json.loads(kw["messages"][-1]["content"])
        el = next((c["el"] for c in ask_["choices"] if c["name"].endswith("TESTED " + ask_["thing"].split(", ")[1])), -1)
        return {"json": {"el": el}, "text": "", "usd": 0.0, "attempts": 1}
    with closing(Compass(db_path=tmp_path / "c.sqlite", complete=model)) as e:
        assert e.act(ask.format("Subaru Outback", 2021), url, fallback=False).learned
        got = again(e, a, ask.format("Isuzu D-MAX", 2022), url)
        assert got.answer == "86%" and got.model_calls == 1, got.metadata
        assert again(e, a, ask.format("Kia Rio", 2021), url).answer is None  # 2021 is only when it was last sold


def test_a_label_in_capitals_is_no_title():
    spec = {"kind": "pattern", "pre": "Listing Date: ", "post": ""}
    task = "On what date was {} first listed (the 'Listing Date')?"
    assert title_beside(spec, task.format("Smeaton's Tower"), {"b": "Smeaton's Tower"}) == ""
    assert title_beside({**spec, "pre": "The Murder on the Links ("}, "when did The Murder on the Links appear?", {}) == "The Murder on the Links"


def test_a_card_drawn_with_other_classes(site, tmp_path):
    songs = {"Torn": [("Torn", "Ava Max", "2", "x"), ("Torn", "Natalie Imbruglia", "21", "stats")],
             "Love": [("Love", "Paul Young", "13", "stats"), ("Love", "Nicky Thomas", "14", "figures"), ("Love", "Nobody", "", "stats")]}

    def page(path, q, asked):
        if "q" not in q:
            return SEARCH
        return "<h1>Results</h1>" + "".join(
            f"<div class=card><h3>{s}</h3><p>{who}</p><div class='{c}'><span>Peak: <b>{len(who)}</b></span>" + (f"<span>Weeks: <b>{w}</b></span>" if w else "") + "</div></div>"
            for s, who, w, c in songs[q["q"]])
    url, _ = site(page)
    ask = "How many weeks was the song '{}' by {} in the chart?"
    a = Actor(turns("Torn", "21", "Peak: 17Weeks: 21", {"song": "Torn", "artist": "Natalie Imbruglia"}))
    with closing(Compass(db_path=tmp_path / "c.sqlite", complete=a)) as e:
        assert e.act(ask.format("Torn", "Natalie Imbruglia"), url, fallback=False).learned
        assert "weeks:" in json.dumps(e.store.all_action_skills())
        assert again(e, a, ask.format("Love", "Nicky Thomas"), url).answer == "14"
        assert again(e, a, ask.format("Love", "Nobody"), url).answer is None  # its card has a peak and no weeks


@pytest.mark.parametrize("a, b, same", [("2025/26", "25/26", True), ("2025-2026", "2025/26", True), ("2024/25", "25/26", False), ("2025/26", "2025", False),
                                        ("12/10", "2012/10", False), ("1925/26", "25/26", False), ("99/100", "99/00", False), ("2099-2000", "2099/00", False)])
def test_a_tax_year_is_the_same_however_it_is_written(a, b, same):
    assert same_option(a, b) == same


@pytest.mark.parametrize("task, label, its", [
    ("highest temperature in Oslo in July", "Jul 14.6 ", True), ("open Oslo and tell me the highest temperature in August", "August ", True), ("highest temperature for aug in Oslo", "Aug ", True),
    ("highest temperature in Oslo between June and August", "June ", False), ("highest temperature in Oslo, June to August", "June ", False), ("highest temperature in Oslo in July, August", "July ", False),
    ("highest temperature in Oslo since July", "Jul ", False), ("highest temperature in Oslo in July or later", "Jul ", False), ("highest temperature since the start of July", "Jul ", False),
    ("highest temperature in Oslo from July onwards", "Jul ", False), ("highest temperature for July onwards", "Jul ", False), ("highest temperature in June or in July", "Jul ", False),
    ("highest temperature in July and later months", "Jul ", False), ("highest temperature in July, or later", "Jul ", False), ("what may be the highest temperature in Oslo", "May ", False), ("highest temperature in Oslo in July", "Oslo Jul ", False),
    ("highest rate in Oslo", "The Ritz 5 ", False), ("highest rate in Oslo", "High Season 5 ", False), ("lowest fare to Oslo in July", "Flight 2 ", False)])
def test_when_the_task_names_the_row(task, label, its):
    rows = "Jan\nJul\nMonth Mean Highest\n" + "\n".join(f"{m} 14.6 27" for m in ("May", "June", "July", "August"))
    assert names_row(task, label, rows) is its
    assert not names_row(task, label, rows + "\nJun 7\nJul 15 $70\nAug 3")  # several rows of one month


def test_a_search_box_with_suggestions_gets_the_moment_it_needs(site, tmp_path):
    rain = {"Ljubljana": "117.0", "Windhoek": "0.4"}

    def page(path, q, asked):
        if path.startswith("/city/"):
            return f"<h1>{path[6:]}</h1><p>Rain in July: {rain[path[6:]]}</p>"
        return ("<input id=q class=ui-autocomplete-input aria-label=City><button onclick='if (known) location=\"/city/\" + known'>Search</button>"
                "<script>let known = '', t; q.oninput = () => { clearTimeout(t); t = setTimeout(() => { known = q.value }, 300) }</script>")
    url, _ = site(page)
    a = Actor([{"steps": [("fill", ("textbox", "City"), "Ljubljana"), ("click", ("button", "Search"), "")]},
               {"done": True, "answer": "117.0", "evidence": "Rain in July: 117.0", "expect": "x", "params": {"city": "Ljubljana"}}])
    with closing(Compass(db_path=tmp_path / "c.sqlite", complete=a)) as e:
        assert e.act("how much rain has Ljubljana in July?", url, fallback=False).learned
        again = e.act("how much rain has Windhoek in July?", url, fallback=False)
        assert again.answer == "0.4" and again.model_calls == 0, again.metadata


@pytest.mark.parametrize("box", ["<div class={}><h4>{} chart</h4><span>Peak: <b>{}</b></span><span>Weeks: <b>{}</b></span></div>",
                                 "<div class={}><p class=title>{} chart</p><span>Peak: <b>{}</b></span><span>Weeks: <b>{}</b></span></div>",
                                 "<div class={}><h4>{} chart</h4><div class=in><span>Peak: <b>{}</b></span><span>Weeks: <b>{}</b></span></div></div>"])
@pytest.mark.parametrize("its, other", [("US", "UK"), ("2025", "2024")])
def test_the_weeks_in_the_chart_of_another_country_are_not_read(its, other, box, site, tmp_path):
    box = box.format

    def page(path, q, asked):
        if "q" not in q:
            return SEARCH
        cards = [("Ava Max", box("x", its, 7, 2)), ("Natalie Imbruglia", box("us", its, 17, 21))] if q["q"] == "Torn" else [
            ("Paul Young", box("us", its, 9, 13)), ("Nicky Thomas", box("uk", other, 12, 14))]
        return "<h1>Results</h1>" + "".join(f"<div class=card><h3>{q['q']}</h3><p>{who}</p>{b}</div>" for who, b in cards)
    url, _ = site(page)
    ask = "How many weeks was the song '{}' by {} in the " + its + " chart?"
    a = Actor(turns("Torn", "21", "Peak: 17Weeks: 21", {"song": "Torn", "artist": "Natalie Imbruglia"}))
    with closing(Compass(db_path=tmp_path / "c.sqlite", complete=a)) as e:
        assert e.act(ask.format("Torn", "Natalie Imbruglia"), url, fallback=False).learned
        assert again(e, a, ask.format("Love", "Paul Young"), url).answer == "13"
        assert again(e, a, ask.format("Love", "Nicky Thomas"), url).answer is None


@pytest.mark.parametrize("options, answer", [("<option value=pro label='Basic XL'>Basic</option><option value=Basic label=Basic>Standard</option><option value=c>Classic</option>", "150"),
                                             ("<option value=pro>basic</option><option value=Basic>Basic</option><option value=c>Classic</option>", "150"),
                                             ("<option value=c>24/25</option><option value=pro>2025/26</option><option value=x>26/27</option>", None),
                                             ("<option value=c>24/25</option><option value=pro>2025/26</option><option value=x>2026/27</option>", None)])
def test_an_option_is_what_the_list_shows(options, answer, site, tmp_path):
    def page(path, q, asked):
        if "m" in q:
            return f"<h1>Stock</h1><p>In stock: {dict(c='370', pro='220', Basic='150', x='9')[q['m']]}</p>"
        return f"<form><select name=m aria-label=Model>{options}</select><button>Look up</button></form>"
    url, _ = site(page)
    first, then = ("Classic", "Basic") if answer else ("24/25", "25/26")
    a = Actor([{"steps": [("choose", ("combobox", "Model"), first), ("click", ("button", "Look up"), "")]},
               {"done": True, "answer": "370", "evidence": "In stock: 370", "expect": "x", "params": {"code": first}}])
    with closing(Compass(db_path=tmp_path / "c.sqlite", complete=a)) as e:
        assert e.act(f"how many of model {first} are in stock?", url, fallback=False).learned
        assert again(e, a, f"how many of model {then} are in stock?", url).answer == answer


def test_an_option_whose_value_is_meant_to_the_letter(site, tmp_path):
    def page(path, q, asked):
        if "c" in q:
            return f"<h1>Stock</h1><p>In stock: {dict(zip(('25/26', '2025/26', '2024/25'), (150, 220, 370)))[q['c']]}</p>"
        return ("<form><select name=c aria-label=Code><option value='25/26'>25/26</option><option value='2025/26'>Widget (2025/26)</option>"
                "<option value='2024/25'>Widget (2024/25)</option></select><button>Look up</button></form>")
    url, _ = site(page)
    a = Actor([{"steps": [("choose", ("combobox", "Code"), "2024/25"), ("click", ("button", "Look up"), "")]},
               {"done": True, "answer": "370", "evidence": "In stock: 370", "expect": "x", "params": {"code": "2024/25"}}])
    with closing(Compass(db_path=tmp_path / "c.sqlite", complete=a)) as e:
        assert e.act("how many of product code 2024/25 are in stock?", url, fallback=False).learned
        assert again(e, a, "how many of product code 2025/26 are in stock?", url).answer in ("220", None)


def test_an_option_goes_by_its_name_before_its_value(site, tmp_path):
    def page(path, q, asked):
        if "plan" in q:
            return f"<h1>Pricing</h1><p>Monthly price: {dict(Basic='$25', b='$10', p='$50')[q['plan']]}</p>"
        return ("<h1>Plans</h1><form><select name=plan aria-label=Plan><option value=Basic>Basic Plus</option><option value=b>BASIC</option>"
                "<option value=p>PRO</option></select><button>Check</button></form>")
    url, _ = site(page)
    a = Actor([{"steps": [("choose", ("combobox", "Plan"), "PRO"), ("click", ("button", "Check"), "")]},
               {"done": True, "answer": "$50", "evidence": "Monthly price: $50", "expect": "x", "params": {"plan": "PRO"}}])
    with closing(Compass(db_path=tmp_path / "c.sqlite", complete=a)) as e:
        assert e.act("What is the monthly price of the PRO plan?", url, fallback=False).learned
        assert again(e, a, "What is the monthly price of the Basic plan?", url).answer == "$10"
