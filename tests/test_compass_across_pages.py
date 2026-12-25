"""Tasks whose facts stand on several pages: each is noted on its own page and read there again on a repeat."""
from __future__ import annotations

import pytest

from benchmarks.actions_v1 import fixture
from tests.test_compass_actions import Actor, _eng

pytestmark = pytest.mark.filterwarnings("ignore")
THINGS = {"Kettle": ("$31.00", "K-77"), "Toaster": ("$44.50", "T-19"), "Blender": ("$52.25", "B-02"), "Pan": ("$8.00", "P-5")}


@pytest.fixture
def shop(monkeypatch):
    for name, (price, sku) in THINGS.items():
        monkeypatch.setitem(fixture.EXTRA_PAGES, f"/p/{name.lower()}", (name, f"<h1>{name}</h1><p>Price: {price}</p><p>SKU {sku}</p><a href=/all>All products</a>"))
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/all", ("All", "<h1>All products</h1>" + " ".join(f"<a href=/p/{n.lower()}>{n}</a>" for n in THINGS)))
    fx = fixture.ShopFixture()
    yield fx
    fx.close()


def _go(eng, shop, say, path="/all"):
    return eng.act(f"On {shop.url}{path} {say}", f"{shop.url}{path}", commit_approved=True, fallback=False)


def _compare(a, b):
    return [{"steps": [("click", ("link", a), "")], "params": {"first": a, "second": b}},
            {"steps": [("keep", None, f"price of {a} = {THINGS[a][0]}"), ("click", ("link", "All products"), "")]},
            {"steps": [("click", ("link", b), "")]},
            {"done": True, "table": {"names": ["product", "price"], "rows": [[a, THINGS[a][0]], [b, THINGS[b][0]]]}}]


def test_two_things_are_compared_and_two_others_without_a_model(tmp_path, shop):
    eng = _eng(tmp_path, Actor(_compare("Kettle", "Toaster")))
    for a, b, calls in (("Kettle", "Toaster", 4), ("Kettle", "Toaster", 0), ("Blender", "Pan", 0), ("Toaster", "Kettle", 0)):
        r = _go(eng, shop, f"compare the prices of {a} and {b}")
        assert r.answer == f"{a}, {THINGS[a][0]}\n{b}, {THINGS[b][0]}" and r.model_calls == calls, (a, b, r.answer, r.metadata)
    assert r.metadata["data"][0] == {"product": "Toaster", "price": "$44.50"}
    eng.close()


def test_a_price_that_changed_is_read_afresh_and_one_that_went_is_noticed(tmp_path, shop, monkeypatch):
    eng = _eng(tmp_path, Actor([*_compare("Kettle", "Toaster"), {"impossible": "Kettle has no price now"}]))
    say = "compare the prices of Kettle and Toaster"
    assert _go(eng, shop, say).ok
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/p/kettle", ("Kettle", "<h1>Kettle</h1><p>Price: $29.00</p><a href=/all>All products</a>"))
    r = _go(eng, shop, say)
    assert r.answer == "Kettle, $29.00\nToaster, $44.50" and r.model_calls == 0
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/p/kettle", ("Kettle", "<h1>Kettle</h1><p>Sold out</p><a href=/all>All products</a>"))
    r = _go(eng, shop, say)
    assert not r.ok and r.metadata["replay_failed"] == {"at": 1, "why": "answer_missing"}
    eng.close()


def test_two_things_at_one_price_keep_their_own(tmp_path, shop, monkeypatch):
    def at(name, price):
        monkeypatch.setitem(fixture.EXTRA_PAGES, f"/p/{name.lower()}", (name, f"<h1>{name}</h1><p>Price: {price}</p><a href=/all>All products</a>"))
    at("Kettle", "$9.00")
    at("Toaster", "$9.00")
    turns = _compare("Kettle", "Toaster")
    turns[1]["steps"][0] = ("keep", None, "price of Kettle = $9.00")
    turns[3]["table"]["rows"] = [["Kettle", "$9.00"], ["Toaster", "$9.00"]]
    eng = _eng(tmp_path, Actor([*turns, {"read": {"table": {"names": ["product", "price"], "rows": [["Kettle", "$8.00"], ["Toaster", "$7.00"]]}}}]))
    say = "compare the prices of Kettle and Toaster"
    assert _go(eng, shop, say).ok
    at("Kettle", "$8.00")
    at("Toaster", "$7.00")
    r = _go(eng, shop, say)
    assert r.answer == "Kettle, $8.00\nToaster, $7.00", r.metadata  # the last one was not noted, so the model may be needed; never $8.00 twice
    eng.close()


def test_which_of_two_is_decided_afresh_from_the_values_noted(tmp_path, shop, monkeypatch):
    turns = _compare("Kettle", "Toaster")
    turns[2:] = [{"steps": [("click", ("link", "Toaster"), "")]}, {"steps": [("keep", None, "price of Toaster = $44.50")], "last": True},
                 {"done": True, "answer": "Kettle", "evidence": "$31.00"}]
    actor = Actor([*turns, {"read": {"answer": "Toaster", "evidence": ""}}, {"read": {"answer": "Pan", "evidence": ""}}])
    eng = _eng(tmp_path, actor)
    say = "tell me which is cheaper, the {} or the {}?"
    r = _go(eng, shop, say.format("Kettle", "Toaster"))
    assert r.answer == "Kettle" and "price of Toaster: Price: $44.50" in r.evidence[0].snippet, r.metadata
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/p/kettle", ("Kettle", "<h1>Kettle</h1><p>Price: $99.00</p><a href=/all>All products</a>"))
    r = _go(eng, shop, say.format("Kettle", "Toaster"))
    assert r.answer == "Toaster" and r.model_calls == 1 and "Noted with keep: price of Kettle = $99.00" in actor.reads[-1]
    r = _go(eng, shop, say.format("Blender", "Pan"))
    assert r.answer == "Pan" and r.model_calls == 1 and "price of Blender = $52.25" in actor.reads[-1]
    eng.close()


def test_the_name_of_a_row_is_the_task_s_own_word_and_not_read_off_the_page(tmp_path, monkeypatch):
    menu = "".join(f"<li><a href=/c/{n.lower()}>{n}</a></li>" for n in ("Travel", "Mystery", "Music"))  # every page lists them all
    for n, first in (("Travel", "Himalayas"), ("Mystery", "Sharp Objects"), ("Music", "Rip it Up")):
        monkeypatch.setitem(fixture.EXTRA_PAGES, f"/c/{n.lower()}", (n, f"<ul>{menu}</ul><h1>{n}</h1><p>First: {first}</p>"))
    monkeypatch.setitem(fixture.EXTRA_PAGES, "/cats", ("Cats", f"<ul>{menu}</ul>"))
    fx = fixture.ShopFixture()
    eng = _eng(tmp_path, Actor([{"steps": [("click", ("link", "Travel"), "")], "last": True, "params": {"category": "Travel"}},
                                {"read": {"table": {"names": ["category", "first book"], "rows": [["Travel", "Himalayas"]]}, "evidence": "Travel\nFirst: Himalayas"}}]))
    for cat, book, calls in (("Travel", "Himalayas", 2), ("Mystery", "Sharp Objects", 0), ("Music", "Rip it Up", 0)):
        r = _go(eng, fx, f"give me the category and the first book of {cat}", "/cats")
        assert r.metadata.get("data") == {"category": cat, "first book": book} and r.model_calls == calls, (r.answer, r.metadata)
    eng.close()
    fx.close()


def test_what_the_page_does_not_show_is_not_noted_and_one_page_s_note_is_not_forgotten(tmp_path, shop):
    turns = _compare("Kettle", "Toaster")
    turns[1:1] = [{"steps": [("keep", None, "price of Kettle = $13.00"), ("click", ("link", "All products"), "")]}]
    actor = Actor(turns)
    eng = _eng(tmp_path, actor)
    r = _go(eng, shop, "compare the prices of Kettle and Toaster")
    assert r.ok and r.model_calls == 5 and "keep 'price of Kettle = $13.00' -> FAILED: '$13.00' is not on the page" in actor.seen[2]
    eng.close()


def test_a_value_of_an_earlier_page_that_was_not_noted_does_not_count(tmp_path, shop):
    turns = _compare("Kettle", "Toaster")
    turns[1]["steps"] = turns[1]["steps"][1:]
    eng = _eng(tmp_path, Actor([*turns, {"impossible": "lost"}]))
    r = _go(eng, shop, "compare the prices of Kettle and Toaster")
    assert not r.ok and "impossible" in str(r.reason)
    eng.close()


def test_a_client_notes_values_too(tmp_path, shop):
    from compass.act_agent import AgentActions
    acts = AgentActions(_eng(tmp_path, Actor([])))
    say, url = f"On {shop.url}/all give me the price of Kettle and the SKU of Pan", f"{shop.url}/all"

    def el(page, name):
        return next(int(x.split("]")[0].strip(" [")) for x in page.split("\n") if x.strip().startswith("[") and f'"{name}"' in x)
    s = acts.start(say, url)
    sid = s["session_id"]
    s = acts.step(sid, [{"verb": "click", "el": el(s["page"], "Kettle"), "value": ""}])
    s = acts.step(sid, [{"verb": "keep", "el": -1, "value": "price = $31.00"}, {"verb": "click", "el": el(s["page"], "All products"), "value": ""}])
    s = acts.step(sid, [{"verb": "click", "el": el(s["page"], "Pan"), "value": ""}])
    got = acts.done(sid, "", "", [{"name": "first", "value": "Kettle"}, {"name": "second", "value": "Pan"}], table={"names": ["price", "SKU"], "rows": [["$31.00", "P-5"]]})
    assert got["ok"] and got["metadata"]["data"] == {"price": "$31.00", "SKU": "P-5"} and got["learned"], got
    again = acts.start(say.replace("Kettle", "Blender").replace("Pan", "Toaster"), url)
    assert again["status"] == "verified" and again["metadata"]["data"] == {"price": "$52.25", "SKU": "T-19"}, again
    acts.eng.close()


def test_a_difference_is_worked_out_again_from_the_two_pages(tmp_path, shop):
    turns = _compare("Toaster", "Kettle")
    turns[3] = {"done": True, "worked": "$14.50", "how": "difference", "of": ["$44.50", "$31.00"], "evidence": "Price: $44.50\nPrice: $31.00"}
    turns[4:] = [{**turns[3], "worked": "$13.50"}, {"impossible": "the Pan costs less"}]
    eng = _eng(tmp_path, actor := Actor(turns))
    for a, b, want, calls in (("Toaster", "Kettle", "$13.50", 5), ("Toaster", "Kettle", "$13.50", 0), ("Blender", "Pan", "$44.25", 0), ("Pan", "Blender", None, 2)):
        r = _go(eng, shop, f"how many dollars more is the {a} than the {b}?")
        assert (r.answer, r.model_calls) == (want, calls) and "data" not in r.metadata, (a, b, r.answer, r.metadata)
    assert "NOT DONE YET: the difference of $44.50 and $31.00 is not $14.50" in " ".join(actor.seen)  # its own sum was wrong
    eng.close()


def test_the_name_of_a_field_is_no_choice(tmp_path, shop, monkeypatch):
    """"Max Vehicle Length: 50" is what the page calls it, whatever the site."""
    def at(name, length):
        monkeypatch.setitem(fixture.EXTRA_PAGES, f"/p/{name.lower()}", (name, f"<h1>{name}</h1><p>Max Vehicle Length: {length}</p><a href=/all>All products</a>"))
    for name, length in (("Toaster", 50), ("Kettle", 35)):
        at(name, length)
    turns = [{"steps": [("click", ("link", "Toaster"), "")]}, {"steps": [("keep", None, "length of Toaster = 50"), ("click", ("link", "All products"), "")]}, {"steps": [("click", ("link", "Kettle"), "")]},
             {"done": True, "worked": "15", "how": "difference", "of": ["50", "35"], "evidence": "Max Vehicle Length: 50\nMax Vehicle Length: 35", "params": {"first": "Toaster", "second": "Kettle"}}]
    eng = _eng(tmp_path, Actor(turns))
    for calls in (4, 0):
        r = _go(eng, shop, "how many feet longer is the maximum vehicle length of the Toaster than that of the Kettle?")
        assert (r.answer, r.model_calls) == ("15", calls), r.metadata
    eng.close()


def test_a_total_is_worked_out_again_only_for_the_same_task_on_the_same_page(tmp_path, shop, monkeypatch):
    def at(name, price, more=""):
        monkeypatch.setitem(fixture.EXTRA_PAGES, f"/p/{name.lower()}", (name, f"<h1>{name}</h1><p>Price: {price}</p><p>Signature: $4.60</p>{more}<a href=/all>All products</a>"))
    at("Kettle", "$31.00")
    at("Pan", "$8.00")
    turn = lambda a, p, s: {"done": True, "worked": s, "how": "total", "of": [p, "$4.60"], "evidence": f"Price: {p}\nSignature: $4.60", "params": {"product": a}}  # noqa: E731
    eng = _eng(tmp_path, Actor([{"steps": [("click", ("link", "Kettle"), "")]}, turn("Kettle", "$31.00", "$35.60"), {"read": turn("Kettle", "$32.00", "$36.60")}, {"read": turn("Pan", "$8.00", "$12.60")}]))
    say = "what is the total price of the {} with signature?"
    for name, want, calls in (("Kettle", "$35.60", 2), ("Kettle", "$35.60", 0), ("Kettle", "$36.60", 1), ("Pan", "$12.60", 1)):
        if want == "$36.60":
            at("Kettle", "$32.00", "<p>Handling: $2.00</p>")
        r = _go(eng, shop, say.format(name))
        assert (r.answer, r.model_calls) == (want, calls), (name, r.answer, r.metadata)
    eng.close()


def test_a_difference_from_the_cheapest_is_not_worked_out_by_place(tmp_path, shop):
    turns = _compare("Toaster", "Pan")
    turns[3] = {"done": True, "worked": "36.5", "how": "difference", "of": ["$44.50", "$8.00"], "evidence": "Price: $44.50\nPrice: $8.00"}
    turns[4:] = [{"read": turns[3]}]
    eng = _eng(tmp_path, Actor(turns))
    for calls in (4, 1):
        r = _go(eng, shop, "how many dollars more is the Toaster than the cheapest product?")
        assert (r.answer, r.model_calls) == ("36.5", calls), r.metadata
    eng.close()
