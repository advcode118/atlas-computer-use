"""Saved steps on pages that are the same thing drawn or loaded a little differently."""

import json
import threading
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, unquote, urlsplit

import pytest

from compass import Compass
from compass.act_runner import best_by_place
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
    assert best_by_place({"summary": "the city with the highest mean daily maximum", "answer": {"el": el}, "steps": [], "start_url": "http://x/"})
    assert best_by_place({"summary": "the cheapest hotel", "answer": {"el": {**el, "col": "price"}}, "steps": [], "start_url": "http://x/"})
    assert not best_by_place({"summary": "mean daily maximum in July", "answer": {"el": el, "pre": "Jul 14.6 "}, "steps": [], "start_url": "http://x/"})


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


def test_best_by_place_does_not_treat_the_or_high_or_acting_param_as_named_row():
    el = {"sel": "table > tr:nth-child(3) > td", "col": "highest rate"}
    # "between June and August": the row has the first, and that the page says the last is no reason to call it the only one
    assert best_by_place({"summary": "the highest temperature in {city} between {start} and {end}", "answer": {"el": {**el, "col": "highest"}, "pre": "{start} "},
                          "shown": {"end": "August"}, "steps": [{"verb": "fill", "value": "{city}"}], "start_url": "http://x/"})
    assert best_by_place({"summary": "what is the highest rate in {city}?", "answer": {"el": el, "pre": "The Ritz 5 "}, "steps": [], "start_url": "http://x/"})
    assert best_by_place({"summary": "what is the highest rate in {city}?", "answer": {"el": el, "pre": "High Season 5 "}, "steps": [], "start_url": "http://x/"})
    assert best_by_place({"summary": "what is the highest rate in {city}?", "answer": {"el": el, "pre": "{city} Jul 117 "},
                          "steps": [{"verb": "fill", "value": "{city}"}], "start_url": "http://x/"})
    assert best_by_place({"summary": "what is the highest rate in {city}?", "answer": {"el": el, "pre": "City 5 "},
                          "steps": [{"verb": "fill", "value": "{city}"}], "start_url": "http://x/"})
    assert not best_by_place({"summary": "what is the highest temperature in {city} in {month}?",
                              "answer": {"el": {"sel": "table > tr:nth-child(7) > td", "col": "highest temperature"}, "pre": "{month} "},
                              "steps": [{"verb": "fill", "value": "{city}"}], "start_url": "http://x/"})


@pytest.mark.parametrize("task, best", [("highest temperature in {city} between June and August", True), ("highest temperature in {city} in June or August", True),
                                        ("highest temperature in {city} in July and August", True), ("open {city} and tell me the highest temperature in August", False),
                                        ("highest temperature in {city}, June to August", True), ("highest temperature in {city} in summer (June-August)", True),
                                        ("highest temperature in {city} in June, July, August", True), ("highest temperature in {city} in August, July", True),
                                        ("find the highest temperature in August and tell me it for {city}", False), ("highest temperature for aug in {city}", False)])
def test_a_task_that_names_several_rows_names_none(task, best):
    el = {"sel": "table > tr:nth-child(3) > td", "col": "Highest"}
    assert best_by_place({"summary": task, "answer": {"el": el, "pre": "August "}, "steps": [], "start_url": "http://x/"}) is best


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


def test_the_weeks_in_the_chart_of_another_country_are_not_read(site, tmp_path):
    box = "<div class={}><h4>{} chart</h4><span>Peak: <b>{}</b></span><span>Weeks: <b>{}</b></span></div>".format

    def page(path, q, asked):
        if "q" not in q:
            return SEARCH
        cards = [("Ava Max", box("x", "US", 7, 2)), ("Natalie Imbruglia", box("us", "US", 17, 21))] if q["q"] == "Torn" else [
            ("Paul Young", box("us", "US", 9, 13)), ("Nicky Thomas", box("uk", "UK", 12, 14))]
        return "<h1>Results</h1>" + "".join(f"<div class=card><h3>{q['q']}</h3><p>{who}</p>{b}</div>" for who, b in cards)
    url, _ = site(page)
    ask = "How many weeks was the song '{}' by {} in the US chart?"
    a = Actor(turns("Torn", "21", "Peak: 17Weeks: 21", {"song": "Torn", "artist": "Natalie Imbruglia"}))
    with closing(Compass(db_path=tmp_path / "c.sqlite", complete=a)) as e:
        assert e.act(ask.format("Torn", "Natalie Imbruglia"), url, fallback=False).learned
        assert again(e, a, ask.format("Love", "Paul Young"), url).answer == "13"
        assert again(e, a, ask.format("Love", "Nicky Thomas"), url).answer is None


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
