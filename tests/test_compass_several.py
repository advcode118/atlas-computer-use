"""Tasks that ask for more than one value: a list with its facts, or several facts about one thing."""
from __future__ import annotations

import pytest

from benchmarks.actions_v1 import fixture
from compass import several
from compass.actions import whole_at
from tests.test_compass_actions import Actor, _eng

pytestmark = pytest.mark.filterwarnings("ignore")


@pytest.fixture
def shop():
    fx = fixture.ShopFixture()
    yield fx
    fx.close()


@pytest.fixture
def page(monkeypatch):
    return lambda path, body, title="Page": monkeypatch.setitem(fixture.EXTRA_PAGES, path, (title, body))


def cards(*things, extra=""):
    return "<h1>Kitchen</h1><ul class=grid>" + "".join(
        f"<li class='card'><h3><a href='/x{i}'>{n}</a></h3>{'<b class=sale>Sale</b>' if i % 2 else ''}<p class=price>{p}</p></li>" for i, (n, p) in enumerate(things)) + f"</ul>{extra}<p>End</p>"


TABLE = {"names": ["name", "price"], "rows": [["Kettle", "$31.00"], ["Toaster", "$44.50"], ["Blender", "$31.00"]]}


def _go(eng, shop, path, say):
    return eng.act(f"On {shop.url}{path} {say}", f"{shop.url}{path}", commit_approved=True, fallback=False)


def test_a_list_is_given_as_rows_and_read_again_without_a_model(tmp_path, shop, page):
    page("/kit", cards(("Kettle", "$31.00"), ("Toaster", "$44.50"), ("Blender", "$31.00")))
    actor = Actor([{"done": True, "table": TABLE}, {"read": {"table": {**TABLE, "rows": [["Iron", "$9.00"], ["Fan", "$12.00"]]}}}])
    eng = _eng(tmp_path, actor)
    say = "give me the name and price of every product"
    r = _go(eng, shop, "/kit", say)
    assert r.answer == "Kettle, $31.00\nToaster, $44.50\nBlender, $31.00" and r.metadata["data"][1] == {"name": "Toaster", "price": "$44.50"}
    page("/kit", cards(("Pan", "$8.00"), ("Pot", "$14.50"), ("Wok", "$8.00"), extra="<p>New</p>"))
    r = _go(eng, shop, "/kit", say)
    assert r.answer == "Pan, $8.00\nPot, $14.50\nWok, $8.00" and r.model_calls == 0 and r.metadata["data"][2] == {"name": "Wok", "price": "$8.00"}
    page("/kit", cards(("Iron", "$9.00"), ("Fan", "$12.00")))  # one fewer: still every product the page has
    r = _go(eng, shop, "/kit", say)
    assert r.answer == "Iron, $9.00\nFan, $12.00" and r.model_calls == 0
    eng.close()


def test_the_first_so_many_are_still_that_many_in_a_longer_list(tmp_path, shop, page):
    page("/kit", cards(("Kettle", "$31.00"), ("Toaster", "$44.50"), ("Blender", "$31.00"), ("Pan", "$8.00")))
    eng = _eng(tmp_path, Actor([{"done": True, "table": TABLE}]))
    say = "give me the names and prices of the first three products"
    assert _go(eng, shop, "/kit", say).model_calls == 1
    page("/kit", cards(*[(f"Item {c}", f"${n}.00") for n, c in enumerate("ABCDEF", 1)]))
    r = _go(eng, shop, "/kit", say)
    assert r.answer == "Item A, $1.00\nItem B, $2.00\nItem C, $3.00" and r.model_calls == 0
    eng.close()


def test_things_the_model_chose_are_chosen_again(tmp_path, shop, page):
    page("/kit", cards(("Kettle", "$31.00"), ("Blender", "$33.00"), ("Toaster", "$44.50")))
    cheap = lambda *rows: {"names": ["name", "price"], "rows": [list(r) for r in rows]}  # noqa: E731
    eng = _eng(tmp_path, Actor([{"done": True, "table": cheap(("Kettle", "$31.00"), ("Blender", "$33.00"))},
                                {"read": {"table": cheap(("Pot", "$14.50"), ("Wok", "$8.00"))}}]))
    say = "list the two products under $40 with their prices"
    assert _go(eng, shop, "/kit", say).model_calls == 1
    page("/kit", cards(("Pan", "$88.00"), ("Pot", "$14.50"), ("Wok", "$8.00")))
    r = _go(eng, shop, "/kit", say)
    assert r.answer == "Pot, $14.50\nWok, $8.00" and r.model_calls == 1
    eng.close()


def test_a_list_for_another_search_word(tmp_path, shop, page):
    page("/find", """<input id=q aria-label=Search><button onclick="go()">Find</button><h2 id=h></h2><table id=t></table><script>
      const all = {tea: [['Assam', 4], ['Sencha', 6]], jam: [['Fig', 3], ['Plum', 5]], oil: [['Olive', 9], ['Nut', 7], ['Sesame', 8]]};
      function go(){ const w = q.value; h.textContent = 'Results for ' + w; t.innerHTML = '<tr><th>Name</th><th>Stock</th></tr>' + all[w].map(r => `<tr><td>${r[0]}</td><td>${r[1]} left</td></tr>`).join(''); }</script>""")
    rows = lambda *r: {"table": {"names": ["name", "stock"], "rows": [list(x) for x in r]}}  # noqa: E731
    actor = Actor([{"steps": [("fill", ("textbox", "Search"), "tea"), ("click", ("button", "Find"), "")], "last": True, "params": {"word": "tea"}},
                   {"read": rows(("Assam", "4"), ("Sencha", "6"))}])  # a longer list for another word is no reason to ask
    eng = _eng(tmp_path, actor)
    for word, want, calls in (("tea", "Assam, 4\nSencha, 6", 2), ("jam", "Fig, 3\nPlum, 5", 0), ("oil", "Olive, 9\nNut, 7\nSesame, 8", 0)):
        r = _go(eng, shop, "/find", f"search for {word} and list each result with its stock")
        assert r.answer == want and r.model_calls == calls, (word, r.answer, r.metadata)
    eng.close()


def test_rows_with_the_same_name(tmp_path, shop, page):
    years = lambda *r: "<table><tr><th>Team</th><th>Wins</th></tr>" + "".join(f"<tr><td>{a}</td><td>{b}</td></tr>" for a, b in r) + "</table>"  # noqa: E731
    page("/ice", years(("Bruins", "44"), ("Bruins", "36"), ("Bruins", "44")))
    eng = _eng(tmp_path, Actor([{"done": True, "table": {"names": ["team", "wins"], "rows": [["Bruins", "44"], ["Bruins", "36"], ["Bruins", "44"]]}}]))
    assert _go(eng, shop, "/ice", "list every row with its team and wins").model_calls == 1
    page("/ice", years(("Kings", "46"), ("Kings", "35"), ("Kings", "39")))
    r = _go(eng, shop, "/ice", "list every row with its team and wins")
    assert r.answer == "Kings, 46\nKings, 35\nKings, 39" and r.model_calls == 0
    eng.close()


def test_two_facts_about_one_thing(tmp_path, shop, page):
    for name, price, sku in (("kettle", "$31.00", "K-77"), ("toaster", "$44.50", "T-19")):
        page(f"/p/{name}", f"<h1>{name.title()}</h1><p>Price: {price}</p><dl><dt>SKU</dt><dd>{sku}</dd></dl>")
    page("/all", "<h1>All</h1><a href=/p/kettle>Kettle</a> <a href=/p/toaster>Toaster</a>")
    eng = _eng(tmp_path, Actor([{"steps": [("click", ("link", "Kettle"), "")], "last": True, "params": {"product": "Kettle"}},
                                {"read": {"table": {"names": ["price", "SKU"], "rows": [["$31.00", "K-77"]]}, "evidence": "Price: $31.00\nK-77"}}]))
    for name, want, calls in (("Kettle", {"price": "$31.00", "SKU": "K-77"}, 2), ("Kettle", {"price": "$31.00", "SKU": "K-77"}, 0),
                              ("Toaster", {"price": "$44.50", "SKU": "T-19"}, 0)):
        r = _go(eng, shop, "/all", f"open {name} and tell me its price and SKU")
        assert r.metadata.get("data") == want and r.model_calls == calls, (name, r.answer, r.metadata)
    assert r.answer == "price: $44.50\nSKU: T-19"
    eng.close()


def test_several_facts_in_the_card_of_what_the_task_names(tmp_path, shop, page):
    lands = (("Andorra", "Andorra la Vella", "84000"), ("Albania", "Tirana", "2986952"), ("Chad", "N'Djamena", "10543464"))
    page("/lands", "<h1>Countries</h1><div>" + "".join(f"<div class=country><h3>{n}</h3><div><strong>Capital:</strong> <span>{c}</span><br><strong>Population:</strong> <span>{p}</span></div></div>"
                                                       for n, c, p in lands) + "</div>")
    eng = _eng(tmp_path, Actor([{"done": True, "params": {"country": "Albania"}, "evidence": "Capital: Tirana\nPopulation: 2986952",
                                 "table": {"names": ["capital", "population"], "rows": [["Tirana", "2986952"]]}}, {"impossible": "no such country"}]))
    for name, want, calls in (("Albania", "Tirana", 1), ("Chad", "N'Djamena", 0), ("Andorra", "Andorra la Vella", 0), ("Narnia", None, 1)):
        r = _go(eng, shop, "/lands", f"what are the capital and population of {name}?")
        assert ((r.metadata.get("data") or {}).get("capital"), r.model_calls) == (want, calls), (name, r.answer, r.metadata)
    eng.close()


def test_a_fact_on_the_start_page_for_another_name_needs_no_model(tmp_path, shop, page):
    page("/lands", "<h1>Countries</h1><div>" + "".join(f"<div class=country><h3>{n}</h3><p><strong>Capital:</strong> <span>{c}</span></p></div>"
                                                       for n, c in (("Andorra", "Andorra la Vella"), ("Albania", "Tirana"), ("Chad", "N'Djamena"))) + "</div>")
    eng = _eng(tmp_path, Actor([{"done": True, "params": {"country": "Albania"}, "answer": "Tirana", "evidence": "Capital: Tirana"}, {"impossible": "not listed"}]))
    for name, want, calls in (("Albania", "Tirana", 1), ("Chad", "N'Djamena", 0), ("Andorra", "Andorra la Vella", 0), ("Narnia", None, 1)):
        r = _go(eng, shop, "/lands", f"what is the capital of {name}?")
        assert (r.answer, r.model_calls) == (want, calls), (name, r.answer, r.metadata)
    eng.close()


def test_names_cut_short_are_given_whole_when_the_page_has_them(tmp_path, shop, page):
    page("/cut", "<ul>" + "".join(f"<li><a href=/x title='{full}'>{short}</a> <b>{p}</b></li>" for short, full, p in (("A Light in ...", "A Light in the Attic", "$5"), ("Olio", "Olio", "$6"))) + "</ul>")
    eng = _eng(tmp_path, Actor([{"done": True, "table": {"names": ["title", "price"], "rows": [["A Light in ...", "$5"], ["Olio", "$6"]]}}]))
    for calls in (1, 0):
        r = _go(eng, shop, "/cut", "list each title and price")
        assert r.answer == "A Light in the Attic, $5\nOlio, $6" and r.model_calls == calls
    eng.close()


def test_a_value_the_page_does_not_show_is_sent_back(tmp_path, shop, page):
    page("/kit", cards(("Kettle", "$31.00"), ("Toaster", "$44.50"), ("Blender", "$31.00")))
    actor = Actor([{"done": True, "table": {**TABLE, "rows": [["Kettle", "$31.00"], ["Toaster", "$4.50"]]}}, {"done": True, "table": TABLE}])
    eng = _eng(tmp_path, actor)
    r = _go(eng, shop, "/kit", "list the products with their prices")
    assert r.ok and r.model_calls == 2 and "'$4.50' is not on the page" in actor.seen[1]
    eng.close()


def test_the_form_of_a_table():
    one = several.tidy({"answer": "", "evidence": "Price: $5", "table": {"names": ["price"], "rows": [["$5"]]}})
    assert one == {"answer": "$5", "evidence": "Price: $5"}  # one value is an ordinary answer
    assert several.tidy({"answer": "x", "table": {"names": [], "rows": []}}) == {"answer": "x"}
    got = several.tidy({"table": {"names": ["a", "a"], "rows": [["1", "2"], ["3"], []]}})["table"]
    assert got == {"names": ["a", "a 2"], "rows": [["1", "2"], ["3", ""]]}
    text = "\n".join(["Kettle", "$31.00", *["filler"] * 30, "Toaster", "$44.50"])
    say = lambda *rows: several.lines_of({"names": ["n", "p"], "rows": [list(r) for r in rows]}, "", text, whole_at)[1]  # noqa: E731
    assert not say(("Kettle", "$31.00"), ("Toaster", "$44.50")) and "row 1" in say(("Kettle", "$44.50"), ("Toaster", "$31.00"))


def test_a_word_of_the_task_and_a_task_that_decides():
    assert several.from_task("Travel", "books in travel and Music") and not several.from_task("Travel", "travellers") and not several.from_task("5", "the first 5")
    for task in ("which is cheaper, A or B?", "is A taller than B", "who has more points, A or B"):
        assert several.decides(task), task
    for task in ("compare the prices of A and B", "capital and population of Chad"):
        assert not several.decides(task), task
    assert several.decides("prices of the Best Pan and the Pot") and not several.decides("prices of the Best Pan and the Pot", ["Best Pan"])


def test_when_a_place_in_a_list_may_be_trusted():
    for task in ("list the products under $20", "the three cheapest books", "books with free delivery", "the 5 most popular", "the last two posts"):
        assert several.picks(task, {}), task
    for task in ("the first five titles", "search for tea and list each result with its stock", "name and price of every product", "the latest 3 stories"):
        assert not several.picks(task, {}), task
    assert several.picks("the books in Travel", {}) and not several.picks("the books in Travel", {"category": "Travel"})
    assert several.says_how_many("the first 5 titles", 5) and several.says_how_many("the top five", 5)
    assert not several.says_how_many("titles under $5 at https://x.org/5", 5) and not several.says_how_many("the first 15", 5)


def test_a_name_on_two_lines_is_one_answer(tmp_path, shop, page):
    page("/runners", "<h1>Runners</h1>" + "".join(f"<div><div>{n}</div><a href=/r{n}><div>{a}</div><div>{b}</div></a></div>" for n, a, b in ((1, "Karsten", "WARHOLM"), (2, "Yasmani", "COPELLO"))))
    say = "who is ranked 2nd?"
    eng = _eng(tmp_path, actor := Actor([{"done": True, "answer": "Karsten COPELLO", "evidence": "COPELLO"}, {"done": True, "answer": "Yasmani COPELLO", "evidence": "COPELLO"},
                                         {"read": {"answer": "Yasmani COPELLO", "evidence": "COPELLO"}}]))
    r = _go(eng, shop, "/runners", say)
    assert r.answer == "Yasmani COPELLO" and r.model_calls == 2 and "NOT DONE YET" in actor.seen[1], r.metadata
    r = _go(eng, shop, "/runners", say)
    assert r.answer == "Yasmani COPELLO" and r.model_calls == 1, r.metadata
    eng.close()
