"""A repeat, with no model, is only as good as the page still being about the same thing. When it is not, the model is asked."""

from contextlib import closing

import pytest

from compass import Compass
from compass.act_agent import same_for
from compass.act_runner import best_by_place
from compass.evidence import RefusalError, compare_datasets, load_json_evidence
from atlas.compass.pagedoc import Page
from compass.store import goal_key
from compass.verify import _another_things
from tests.test_compass_actions import Actor
from tests.test_compass_steps_that_fit import again, site  # noqa: F401


@pytest.fixture
def ask(tmp_path, site):  # noqa: F811
    """Learns the task on the first page and gives the answers of the repeats on the others, "" where the model is asked."""
    def run(task, visits, evidence, answer, params=None, new=None):
        pages = {}
        url, _ = site(lambda path, q, _: pages.get(path, "<h1>Report archive</h1>") if path != "/" or "/" in pages else "")
        a = Actor([])
        with closing(Compass(db_path=tmp_path / "c.sqlite", complete=a)) as e:
            out = []
            for i, (path, html) in enumerate(visits):
                pages["/" + path.split("#")[0]] = "<h1>Report archive</h1>" + html
                if i == 0:
                    a.turns = [{"done": True, "answer": answer, "evidence": evidence, "params": params or {}}]
                    assert e.act(task.format(**(params or {})), url + path, fallback=False).answer == answer
                else:
                    got = again(e, a, task.format(**(new or params or {})), url + path)
                    out.append(got.answer if got.ok and not got.model_calls else "")
            return out
    return run


def test_two_pages_with_the_same_question(tmp_path, site):  # noqa: F811
    price = {"/east": "$18", "/west": "$29"}
    url, _ = site(lambda path, q, _: f"<h1>Report archive</h1><p>Price: {price.get(path, '$0')}</p>")
    a = Actor([])
    with closing(Compass(db_path=tmp_path / "c.sqlite", complete=a)) as e:
        for path, v in price.items():
            a.turns = [{"done": True, "answer": v, "evidence": "Price: " + v, "params": {}}]
            assert e.act("What is the price?", url + path[1:], fallback=False).answer == v
        for path, v in price.items():  # the second route has not taken the place of the first
            got = again(e, a, "What is the price?", url + path[1:])
            assert (got.answer, got.model_calls) == (v, 0), got


def test_a_page_named_after_the_hash(ask):
    page = "<p></p><script>document.querySelector('p').textContent = 'Price: ' + (location.hash === '#/east' ? '$18' : '$29')</script>"
    assert ask("What is the price?", [("#/east", page), ("#/east", page), ("#/west", page)], "Price: $18", "$18") == ["$18", ""]
    assert goal_key("x", "http://a.b/c#prices") == goal_key("x", "http://a.b/c") != goal_key("x", "http://a.b/c#/d")


def test_the_year_the_task_names_stays(ask):
    year = "<p>{} revenue: {}</p>"
    assert ask("What was the revenue for 2024?", [("", year.format(2024, "$905")), ("", year.format(2024, "$911")), ("", year.format(2025, "$998"))],
               "2024 revenue: $905", "$905") == ["$911", ""]


@pytest.mark.parametrize("one, other", [("1.5", "2.5"), ("1,500", "2,500")])
def test_the_weight_the_task_names_stays(ask, one, other):
    line = "<p>{} kg price: {}</p>"
    assert ask(f"What is the price for {one} kg?", [("", line.format(one, "$18")), ("", line.format(other, "$29"))], f"{one} kg price: $18", "$18") == [""]


@pytest.mark.parametrize("one, other", [("1.5", "2.5"), ("1,500", "2,500"), ("500", "2,500")])
@pytest.mark.parametrize("space", [" ", ""])
def test_the_weight_in_the_heading_stays(ask, one, other, space):
    page = "<h2>{}" + space + "kg</h2><p>Price: {}</p>"
    assert ask(f"What is the price for {one}{space}kg?", [("", page.format(one, "$18")), ("", page.format(one, "$19")), ("", page.format(other, "$29"))], "Price: $18", "$18") == ["$19", ""]


@pytest.mark.parametrize("params", [{}, {"item": "Alpha"}])
def test_a_longer_name_is_another_one(ask, params):
    page = "<h2>{}</h2><p>In stock</p><p>Price: {}</p>"
    assert ask("What is the price of Alpha?", [("", page.format("Alpha", "$18")), ("", page.format("Alphabet", "$29"))], "Price: $18", "$18", params) == [""]


def test_the_year_stays_for_another_name_too(ask):
    line = "<p>{} revenue in {}: {}</p>"
    assert ask("What was the revenue of {item} for 2024?", [("", line.format("Alpha", 2024, "$18")), ("", line.format("Bravo", 2025, "$29"))],
               "Alpha revenue in 2024: $18", "$18", {"item": "Alpha"}, {"item": "Bravo"}) == [""]


def test_what_was_asked_for_is_gone(ask):
    card = "<article><b>{}</b><p>Price: {}</p></article>"
    a, b = card.format("Alpha", "$18"), card.format("Bravo", "$29")
    assert ask("What is the price of Alpha?", [("", a + b), ("", b + a), ("", b), ("", b + "<p>Alpha is sold out</p>")], "Price: $18", "$18", {"item": "Alpha"}) == ["$18", "", ""]


def test_the_highest_may_be_another_one_by_now(ask):
    rows = "<tr><td>Alpha</td><td>{}</td></tr><tr><td>Bravo</td><td>600</td></tr></table>"
    for path, table in (("", "<table><tr><th>Branch</th><th>Sales</th></tr>" + rows), ("prices", "<table>" + rows)):
        assert ask(f"Which branch had the highest sales{path and ' of all'}?", [(path, table.format(n)) for n in (800, 800, 400)], "Alpha 800", "Alpha") == ["Alpha", ""]


@pytest.mark.parametrize("name, url, puts_in_order", [
    ("Allow all", "/sales", False), ("Orders", "/sales", False), ("", "/sales?region=Highland", False), ("", "/sales?of={q}", False),
    ("High priority", "/sales", False), ("", "/sales?priority=high", False), ("", "/sales?order=12345", False),
    ("Price: low to high", "/sales", True), ("", "/sales?sortBy=sales", True), ("", "/sales?order_by=sales", True), ("", "/sales?s=price_desc", True)])
def test_what_puts_a_list_in_order(name, url, puts_in_order):
    skill = {"summary": "Which branch had the highest sales?", "start_url": "http://x.example" + url, "answer": {"kind": "pattern", "post": " 800", "el": {}},
             "steps": [{"verb": "click", "target": {"name": name}}] if name else []}
    assert best_by_place(skill, True) is not puts_in_order


def test_the_price_of_what_is_recommended_beside_it():
    page = Page("u", "u", 200, "text/html", "<h1>Banana</h1><aside><h2>Cherry</h2><p>Price: $4.90</p></aside><h2>Banana</h2><p>Price: $0.95</p>")
    assert _another_things("$4.90", {"item": "banana"}, [page]) == "$4.90" and not _another_things("$0.95", {"item": "banana"}, [page])
    cherry = "<aside><h2>Cherry</h2><p>Price: $4.90</p></aside>"
    for own in ("<h2>Banana</h2><h3>Details</h3><p>Price: $0.95</p>", "<h2>Banana</h2><p>Price: $<span>0.95</span></p>", "<h2>Banana</h2><p>Price: $0.95</p><p>Shipping: $4.90</p>"):
        for html in (f"{cherry}<main>{own}</main>", f"<main>{own}</main>{cherry}"):
            page = Page("u", "u", 200, "text/html", f"<h1>Banana</h1>{html}")
            assert _another_things("$4.90", {"item": "banana"}, [page]) and not _another_things("$0.95", {"item": "banana"}, [page]), html
    for fine in ("<p>Shipping: $4.90</p><h2>Details</h2><p>Price: $0.95</p>", f"<p>Price: $0.95</p>{cherry}", "<table><tr><td>1 May</td><td>$3 each</td></tr><tr><td>2 May</td><td>$0.95 each</td></tr></table>", "<table><tr><td>Cherry</td><td>$4.90</td></tr><tr><td>Banana</td><td>$0.95</td></tr></table>"):
        assert not _another_things("$0.95", {"item": "banana"}, [Page("u", "u", 200, "text/html", f"<h1>Banana</h1>{fine}")]), fine
    case = Page("u", "u", 200, "text/html", "<main><h1>iPhone 15</h1><p>Price: $799</p><aside><h3>iPhone 15 Case</h3><p>Price: $29</p></aside></main>")
    assert _another_things("$29", {"item": "iPhone 15"}, [case]) and not _another_things("$799", {"item": "iPhone 15"}, [case])
    parts = Page("u", "u", 200, "text/html", "<h1>Banana</h1><section><h2>Pricing</h2><p>Price: $0.95</p></section><aside><p>Cherry</p><p>Price: $4.90</p></aside>")
    assert not _another_things("$0.95", {"item": "banana"}, [parts])
    cherry = "<aside><h2>Cherry</h2><p>Price: $4.90</p></aside>"
    for html in (f"<h1>Banana</h1><section><h2>Pricing</h2><p>Price: $0.95</p></section>{cherry}", f"<h1>Banana</h1>{cherry}<p>Price: $0.95</p>"):
        page = Page("u", "u", 200, "text/html", html)
        assert _another_things("$4.90", {"item": "banana"}, [page]) and not _another_things("$0.95", {"item": "banana"}, [page]), html
    for html in ("<main><h1>Apple iPhone 15 (128GB)</h1><p>Price: $799</p></main><aside><h2>Used</h2><h3>iPhone 15</h3><p>Price: $599</p></aside>",
                 "<h2>iPhone 15 Unlocked</h2><p>Price: $799</p><h2>iPhone 15 Case</h2><p>Price: $29</p>"):
        assert not _another_things("$799", {"item": "iPhone 15"}, [Page("u", "u", 200, "text/html", html)]), html


def test_the_clients_own_gaps_say_what_changes():
    task = "What is the fare from {city} to Paris?"
    job = same_for(task + " On Monday", "https://a.example/?from={city}&to=Paris", {"city": "Paris", "day": "Monday"}, ["London"])[0]
    assert (job["task"], job["url"]) == ("What is the fare from London to Paris? On Monday", "https://a.example/?from=London&to=Paris")
    assert same_for("Fare from Rome", "https://a.example/", {"city": "Rome"}, ["London"])[0]["task"] == "Fare from London"


def test_the_others_values_are_written_as_an_address_writes_them():
    jobs = same_for("Fare from {city} to Paris?", "https://a.example/?from={city}&to=Paris", {"city": "Rome"}, ["AT&T Inc", "C#"])
    assert [j["url"] for j in jobs] == ["https://a.example/?from=AT%26T%20Inc&to=Paris", "https://a.example/?from=C%23&to=Paris"]
    assert same_for("Stars of {repo}?", "https://a.example/{repo}", {"repo": "vuejs/core"}, ["a/b"])[0]["url"] == "https://a.example/a/b"
    assert same_for("Stars of vuejs/core?", "https://a.example/vuejs/core", {"repo": "vuejs/core"}, ["a/b"])[0]["url"] == "https://a.example/a/b"


def test_a_record_numbered_zero_and_other_dollars():
    load = lambda *rows: load_json_evidence([{"id": i, "price": p, "shipping": "Free"} for i, p in rows], field_paths={"price": "price", "shipping": "shipping"})  # noqa: E731
    assert compare_datasets(load((0, "$2"), (1, "$10"))).to_dict()["ranked"][0]["key"] == "0"
    for other in ("CAD $12", "HKD $12", "C$12", "HK $12", "a$12"):
        with pytest.raises(RefusalError):
            compare_datasets(load((1, other), (2, "USD $10")))
    assert compare_datasets(load((1, "NOW $12"), (2, "it's $10"))).to_dict()["ranked"][0]["key"] == "2"
    assert compare_datasets(load((1, "US$12"), (2, "$10"))).to_dict()["ranked"][0]["key"] == "2"
