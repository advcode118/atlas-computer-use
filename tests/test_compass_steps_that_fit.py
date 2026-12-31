"""Saved steps on pages that are the same thing drawn or loaded a little differently."""

import json
import threading
import time
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, unquote, urlsplit

import pytest

from compass import Compass
from compass.act_runner import best_by_place
from compass.actions import asked_for, same_option, title_beside
from compass.lists import _called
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
                asked.append(self.command + " " + self.path)
                self.send_response(204)
                self.end_headers()

            do_DELETE = do_POST  # noqa: N815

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




def test_the_highest_when_the_task_names_no_month():
    el = {"sel": "table > tr:nth-child(3) > td", "col": "highest temperature"}
    two = {"sel": "table > tbody > tr:nth-child(3) > td:nth-child(2)", "label": "jul", "asked": False}  # a table of two columns
    assert best_by_place({"summary": "what is the highest temperature in {city}?", "answer": {"el": two, "pre": "Jul "}, "steps": [], "start_url": "http://x/"})
    for more in ({}, {"around": "month rain highest temperature"}):
        assert best_by_place({"summary": "what is the highest temperature in {city}?", "answer": {"el": el, "pre": "Jul 14.6 ", **more}, "steps": [], "start_url": "http://x/"})


def test_the_highest_of_a_column_is_still_a_superlative():
    el = {"sel": "table > tr:nth-child(3) > td", "col": "mean daily maximum"}
    assert best_by_place({"summary": "the highest temperature between {a} and {b}", "answer": {"el": {**el, "col": "highest"}, "pre": "{a} "}, "steps": [], "start_url": "http://x/"})
    for span in ("in July", "since July", "in Jul. or later", "for the two months starting in July"):
        assert best_by_place({"summary": f"the highest temperature in {{city}} {span}", "answer": {"el": {**el, "col": "highest"}, "pre": "Jul 14.6 "}, "steps": [], "start_url": "http://x/"})
    assert best_by_place({"summary": "the maximum value in the mean daily maximum column", "answer": {"el": el}, "steps": [], "start_url": "http://x/"})
    assert best_by_place({"summary": "the maximum average price in {city}", "answer": {"el": {**el, "col": "maximum average price"}}, "steps": [], "start_url": "http://x/"})
    assert best_by_place({"summary": "the city with the highest mean daily maximum", "answer": {"el": el}, "steps": [], "start_url": "http://x/"})
    assert best_by_place({"summary": "the mean daily maximum in the hottest month in {city}", "answer": {"el": el}, "steps": [], "start_url": "http://x/"})
    assert not best_by_place({"summary": "the highest price in {city}", "answer": {"el": {**el, "col": "highest price"}}, "steps": [], "start_url": "http://x/?sort=desc"})
    own = {**el, "col": "highest mountain", "label": "mountains", "asked": False}
    assert not best_by_place({"summary": "the highest mountain in {c}", "answer": {"el": own, "beside": {"param": "c", "up": 1, "rel": "td:nth-child(2)"}}, "steps": [], "start_url": "http://x/"})
    assert best_by_place({"summary": "the cheapest hotel", "answer": {"el": {**el, "col": "price"}}, "steps": [], "start_url": "http://x/"})
    assert best_by_place({"summary": "mean daily maximum in July", "answer": {"el": el, "pre": "Jul 14.6 "}, "steps": [], "start_url": "http://x/"})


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
    began = time.monotonic()  # a museum's description took minutes
    assert title_beside({**spec, "pre": "The Great Hall Of Mirrors " * 200 + "The Murder on the Links ("}, "when did The Murder on the Links appear?", {}) == "The Murder on the Links"
    assert time.monotonic() - began < 5


@pytest.mark.parametrize("a, b, same", [("2025/26", "25/26", True), ("2025-2026", "2025/26", True), ("2024/25", "25/26", False), ("2025/26", "2025", False),
                                        ("12/10", "2012/10", False), ("1925/26", "25/26", False), ("99/100", "99/00", False), ("2099-2000", "2099/00", False)])
def test_a_tax_year_is_the_same_however_it_is_written(a, b, same):
    assert same_option(a, b) == same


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


def test_a_heading_with_both_values_beside_a_line_with_one(site, tmp_path):
    songs = {"Torn": ("Natalie Imbruglia", "21"), "Disco 2000": ("Pulp", "14")}

    def page(path, q, asked):
        if "q" not in q:
            return SEARCH
        who, weeks = songs[q["q"]]
        return f"<div class=card><h2>{q['q']} - {who}</h2><p>Chart weeks for {q['q']}: <span>{weeks}</span></p></div>"
    url, _ = site(page)
    ask = "How many chart weeks did {} by {} have?"
    a = Actor(turns("Torn", "21", "Chart weeks for Torn: 21", {"song": "Torn", "artist": "Natalie Imbruglia"}))
    with closing(Compass(db_path=tmp_path / "c.sqlite", complete=a)) as e:
        assert e.act(ask.format("Torn", "Natalie Imbruglia"), url, fallback=False).learned
        assert again(e, a, ask.format("Disco 2000", "Pulp"), url).answer == "14"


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


def test_a_short_year_in_a_list_the_page_draws():
    assert _called([(x, [], False) for x in ("24/25", "2025/26", "26/27")], "25/26") == []  # codes
    assert _called([(x, [], False) for x in ("2024/25", "2025/26 (current)", "2025/26")], "25/26") == [2]


def test_the_short_word_a_row_is_called_by():
    assert asked_for("Fee", "the lowest fee for Starter", {}) and not asked_for("The", "the lowest fee for Starter", {})
    assert all(asked_for(x, "the highest temperature in July in Oslo", {"city": "Oslo"}) for x in ("Jul", "jul.")) and not asked_for("Jul", "the highest temperature in Oslo", {"city": "Oslo"})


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
