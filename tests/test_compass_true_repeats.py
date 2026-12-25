"""A repeat, with no model, is only as good as the page still being about the same thing. When it is not, the model is asked."""

from contextlib import closing

import pytest

from compass import Compass
from compass.act_agent import same_for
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


def test_the_year_stays_for_another_name_too(ask):
    line = "<p>{} revenue in {}: {}</p>"
    assert ask("What was the revenue of {item} for 2024?", [("", line.format("Alpha", 2024, "$18")), ("", line.format("Bravo", 2025, "$29"))],
               "Alpha revenue in 2024: $18", "$18", {"item": "Alpha"}, {"item": "Bravo"}) == [""]


def test_what_was_asked_for_is_gone(ask):
    card = "<article><b>{}</b><p>Price: {}</p></article>"
    a, b = card.format("Alpha", "$18"), card.format("Bravo", "$29")
    assert ask("What is the price of Alpha?", [("", a + b), ("", b + a), ("", b), ("", b + "<p>Alpha is sold out</p>")], "Price: $18", "$18", {"item": "Alpha"}) == ["$18", "", ""]


def test_the_highest_may_be_another_one_by_now(ask):
    table = "<table><tr><th>Branch</th><th>Sales</th></tr><tr><td>Alpha</td><td>{}</td></tr><tr><td>Bravo</td><td>600</td></tr></table>"
    assert ask("Which branch had the highest sales?", [("", table.format(n)) for n in (800, 800, 400)], "Alpha 800", "Alpha") == ["Alpha", ""]


def test_the_price_of_what_is_recommended_beside_it():
    page = Page("u", "u", 200, "text/html", "<h1>Banana</h1><aside><h2>Cherry</h2><p>Price: $4.90</p></aside><h2>Banana</h2><p>Price: $0.95</p>")
    assert _another_things("$4.90", {"item": "banana"}, [page]) == "$4.90" and not _another_things("$0.95", {"item": "banana"}, [page])
    own = Page("u", "u", 200, "text/html", "<h1>Banana</h1><h2>Details</h2><p>Price: $0.95</p><h2>Cherry</h2><p>Price: $4.90</p>")
    assert not _another_things("$0.95", {"item": "banana"}, [own])  # nothing like it stands right under the name: no reason to doubt


def test_the_clients_own_gaps_say_what_changes():
    task = "What is the fare from {city} to Paris?"
    assert same_for(task, task.format(city="Paris"), "https://a.example/", {"city": "Paris"}, ["London"])[0]["task"] == "What is the fare from London to Paris?"
    assert same_for("Fare from Rome", "Fare from Rome", "https://a.example/", {"city": "Rome"}, ["London"])[0]["task"] == "Fare from London"


def test_a_record_numbered_zero_and_other_dollars():
    load = lambda *rows: load_json_evidence([{"id": i, "price": p, "shipping": "Free"} for i, p in rows], field_paths={"price": "price", "shipping": "shipping"})  # noqa: E731
    assert compare_datasets(load((0, "$2"), (1, "$10"))).to_dict()["ranked"][0]["key"] == "0"
    for other in ("CAD $12", "C$12", "HK$12", "A$12"):
        with pytest.raises(RefusalError):
            compare_datasets(load((1, other), (2, "USD $10")))
    assert compare_datasets(load((1, "US$12"), (2, "$10"))).to_dict()["ranked"][0]["key"] == "2"
