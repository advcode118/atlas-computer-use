"""A route learned on one thing, done for another whose link, search result or row looks different."""
from __future__ import annotations

import re

import pytest

from compass.actions import _ctx_rx, route_skill, template_regex
from tests.test_compass_actions import Actor, _eng
from tests.test_compass_several import _go, page, shop  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore")


def run(tmp_path, shop, start, say, steps, params, answer, line, others):  # noqa: F811
    """Learns with ``steps`` and ``params``, then asks for each of ``others``: (values, the answer or None for "asks the model")."""
    turns = [{"steps": s, "last": n == len(steps) - 1, "params": params, "answer": answer, "evidence": line} for n, s in enumerate(steps)]
    eng = _eng(tmp_path, Actor([*turns, {"done": True, "answer": answer, "evidence": line, "params": params}]))
    first = _go(eng, shop, start, say.format(*params.values()))
    assert first.answer == answer, first.reason
    for values, wanted in others:
        r = _go(eng, shop, start, say.format(*values))
        assert r.answer == wanted, (values, r.answer, r.reason, r.metadata["trace"]["steps"])
        assert r.model_calls == 0 or wanted is None
    eng.close()


def fact(name, value, label="Origin"):
    return f"<h1>{name}</h1><table><tr><td>{label}</td><td>{value}</td></tr></table>"


def test_a_picture_is_known_by_its_whole_address(tmp_path, shop, page):  # noqa: F811
    pic = lambda k: f"<a href='/cat?id={k}'><svg width=40 height=40><rect width=40 height=40 /></svg></a>"  # noqa: E731
    page("/pics", "<h1>Pets</h1>" + "".join(pic(k) for k in ("FISH", "CATS", "FISH", "BIRDS", "CATS")))
    page("/cat", "<h1 id=h></h1><p id=p></p><script>const c = new URLSearchParams(location.search).get('id'); h.innerText = c; p.innerText = 'Kinds: ' + c.length;</script>")
    # the pictures have no name, so the model picks one by its place in the list
    eng = _eng(tmp_path, Actor([{"steps": [("click", ("link", ""), "")], "last": True, "params": {"kind": "FISH"}, "answer": "4", "evidence": "Kinds: 4"},
                                {"done": True, "answer": "4", "evidence": "Kinds: 4", "params": {"kind": "FISH"}}]))
    say = "open the category {} and tell me how many kinds there are"
    assert _go(eng, shop, "/pics", say.format("FISH")).answer == "4"
    for kind, n in (("FISH", "4"), ("BIRDS", "5")):
        r = _go(eng, shop, "/pics", say.format(kind))
        assert (r.answer, r.model_calls) == (n, 0), (kind, r.reason)
    eng.close()


FIND = """<h1>Cheeses</h1><input id=q name=q aria-label=Search><button onclick="location.href='/find?q=' + encodeURIComponent(q.value)">Look up</button><div id=out></div>
<script>const w = new URLSearchParams(location.search).get('q'); if (w === 'Cotija') location.replace('/cotija'); else if (w) out.innerHTML = '<p>Results for ' + w + '</p>' + RESULTS;</script>"""


@pytest.mark.parametrize("results, wanted", [
    ("<a href=\"/tieton-halloumi\">Tieton Halloumi</a> <a href=\"/halloumi\">Halloumi</a> <a href=\"/halloumi\">Halloumi</a>", "Cyprus"),
    ("<a href=\"/tieton-halloumi\">Tieton Halloumi</a> <a href=\"/light\">Halloumi Light</a>", None),
    ("<a href=\"/halloumi\">Halloumi</a> <a href=\"/blog/halloumi\">Halloumi</a>", None)])
def test_the_search_lists_what_it_found_this_time(tmp_path, shop, page, results, wanted):  # noqa: F811
    page("/find", FIND.replace("RESULTS", repr(results)))
    page("/cotija", fact("Cotija", "Mexico"))
    page("/halloumi", fact("Halloumi", "Cyprus"))
    page("/tieton-halloumi", fact("Tieton Halloumi", "United States"))
    page("/light", fact("Halloumi Light", "Denmark"))
    page("/blog/halloumi", fact("Halloumi", "a blog"))
    run(tmp_path, shop, "/find", "search for {}, open its page and tell me its origin", [[("fill", ("textbox", "Search"), "Cotija"), ("click", ("button", "Look up"), "")]],
        {"cheese": "Cotija"}, "Mexico", "Origin Mexico", [(["Halloumi"], wanted)])


ROWS = "<table><tr><th>Order</th><th>Customer</th></tr>{}</table>"


@pytest.mark.parametrize("extra, wanted", [("", "Delhi"), ("<tr><td><a href='/order/INV-0099'>INV-0099</a></td><td>Bilal Khan</td></tr>", None)])
def test_a_code_in_the_row_of_what_the_task_names(tmp_path, shop, page, extra, wanted):  # noqa: F811
    orders = {"INV-0042": ("Ada Byron", "London"), "INV-0043": ("Bilal Khan", "Delhi"), "INV-0050": ("Chen Li", "Taipei")}
    page("/orders", "<h1>Orders</h1>" + ROWS.format("".join(f"<tr><td><a href='/order/{k}'>{k}</a></td><td>{who}</td></tr>" for k, (who, _) in orders.items()) + extra))
    for k, (_, city) in orders.items():
        page(f"/order/{k}", fact(f"Order {k}", city, "Ship to"))
    run(tmp_path, shop, "/orders", "open the order of {} and tell me where it ships to", [[("click", ("link", "INV-0042"), "")]],
        {"who": "Ada Byron"}, "London", "Ship to London", [(["Ada Byron"], "London"), (["Bilal Khan"], wanted)])


def test_an_address_the_model_opened_itself(tmp_path, shop, page):  # noqa: F811
    cards = {"Blue Dragon": (7485, 3000), "Dark Mage": (4007, 2500)}
    page("/cards", "<h1>Cards</h1>" + "".join(f"<a href='/card/{k.lower().replace(' ', '-')}-{n}'><b>{k}</b> LIGHT / {n}</a> " for k, (n, _) in cards.items()))
    for k, (n, atk) in cards.items():
        page(f"/card/{k.lower().replace(' ', '-')}-{n}", fact(k, atk, "ATK"))
    run(tmp_path, shop, "/cards", "open the card {} and tell me its ATK", [[("goto", None, f"{shop.url}/card/blue-dragon-7485")]], {"card": "Blue Dragon"}, "3000", "ATK 3000",
        [(["Blue Dragon"], "3000"), (["Dark Mage"], "2500"), (["Red Dragon"], None)])


@pytest.mark.parametrize("more, wanted", [("", "61"), ("<a href='/ace/other'>Mannock, Edward Paul</a>", None)])
def test_surname_first_with_more_given_names(tmp_path, shop, page, more, wanted):  # noqa: F811
    page("/aces", f"<h1>Aces</h1><a href='/ace/ball'>Ball, Albert</a> <a href='/ace/mannock'>Mannock, Edward Corringham</a> {more}")
    page("/ace/ball", fact("Albert Ball", 44, "Victories"))
    page("/ace/mannock", fact("Edward Corringham Mannock", 61, "Victories"))
    page("/ace/other", fact("Edward Paul Mannock", 7, "Victories"))
    run(tmp_path, shop, "/aces", "open the ace {} and tell me his victories", [[("click", ("link", "Ball, Albert"), "")]], {"ace": "Albert Ball"}, "44", "Victories 44",
        [(["Edward Mannock"], wanted)])


def test_a_short_code_and_a_number_around_the_name(tmp_path, shop, page):  # noqa: F811
    page("/el", "<h1>Elements</h1><a href='/element/74'>W Tungsten#74</a> <a href='/element/76'>Os Osmium#76</a> <a href='/element/99'>Not Osmiumlike#99</a>")
    page("/element/74", fact("Tungsten", 183.8, "Weight"))
    page("/element/76", fact("Osmium", 190.2, "Weight"))
    run(tmp_path, shop, "/el", "open the element {} and tell me its weight", [[("click", ("link", "W Tungsten#74"), "")]], {"element": "Tungsten"}, "183.8", "Weight 183.8",
        [(["Osmium"], "190.2"), (["Gallium"], None)])


def test_the_row_of_a_name_the_model_did_not_call_a_value(tmp_path, shop, page):  # noqa: F811
    lists = {"Wales": (("Cardiff", "Cardiff City", "Millennium Stadium", "74,500"), ("Swansea", "Swansea City", "Liberty Stadium", "20,520")),
             "Norway": (("Oslo", "Lyn", "Bislett Stadion", "15,400"), ("Bergen", "Brann", "Brann Stadion", "17,967"), ("Molde", "Molde FK", "Aker Stadion", "11,249"))}
    page("/lands", "<h1>Lands</h1>" + "".join(f"<a href='/land/{k.lower()}'>{k}</a> " for k in lists))
    for k, rows in lists.items():
        page(f"/land/{k.lower()}", f"<h1>{k}</h1><table><tr><th>City</th><th>Club</th><th>Stadium</th><th>Cap.</th></tr>" + "".join(
            "<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in rows) + "</table>")
    eng = _eng(tmp_path, Actor([{"steps": [("click", ("link", "Wales"), "")], "last": True, "params": {"land": "Wales"}, "answer": "20,520", "evidence": "Swansea Swansea City Liberty Stadium 20,520"},
                                {"done": True, "answer": "20,520", "evidence": "Swansea Swansea City Liberty Stadium 20,520", "params": {"land": "Wales"}}]))
    say = "open the stadiums of {} and tell me the capacity of {}"
    assert _go(eng, shop, "/lands", say.format("Wales", "Liberty Stadium")).answer == "20,520"
    r = _go(eng, shop, "/lands", say.format("Norway", "Brann Stadion"))
    assert (r.answer, r.model_calls) == ("17,967", 0), r.reason
    eng.close()


def test_a_side_list_of_the_same_word_is_not_the_answers_label(tmp_path, shop, page):  # noqa: F811
    def pack(name, lic, first):
        page(f"/p/{name}", f"<div><h4>Licenses</h4><p>{first}</p><p>Other</p></div><h1>{name}</h1><ul><li>Version: 1</li><li>License: <span>{lic}</span></li></ul>")
    page("/packs", "<h1>Packs</h1><a href='/p/jq'>jq</a> <a href='/p/tmux'>tmux</a>")
    pack("jq", "MIT", "MIT")
    pack("tmux", "BSD", "GPL")
    run(tmp_path, shop, "/packs", "open the package {} and tell me its license", [[("click", ("link", "jq"), "")]], {"pack": "jq"}, "MIT", "License: MIT", [(["tmux"], "BSD")])


def test_a_small_number_before_a_percent_sign_is_a_value():
    skill = route_skill(site="x.example", start_url="https://x.example/", task="work out 15% of 80 and tell me the result", params={"a": "15", "b": "80"}, steps=[],
                        answer_spec={"kind": "literal"}, secret_params=set())
    assert skill["summary"] == "work out {a}% of {b} and tell me the result"
    assert template_regex(skill["summary"]).match("work out 8% of 450 and tell me the result").groupdict() == {"a": "8", "b": "450"}


def test_a_number_beside_the_answer_may_have_decimals_or_not():
    rx = re.compile("^" + _ctx_rx("Density: 3.6 - 4, Average = ") + r"\s*(\S+)$")
    assert rx.match("Density: 2.77 - 2.8, Average = 2.82").group(1) == "2.82"
    assert not rx.match("Weight: 2.7 - 2.8, Average = 2.82")
