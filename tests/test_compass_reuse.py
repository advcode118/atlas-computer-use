"""Saved routes used for other values and other wordings, and how fast: what sets 17 to 20 showed was slow or wrong."""
from __future__ import annotations

import json
import time

import pytest

from benchmarks.actions_v1 import fixture
from compass.act_runner import ActionRunner
from compass.actions import DISMISS, _path_matches, _short_gaps, acting_params, fill_in, names_in, names_it, part_of, telling_line, templatize
from compass.pieces import _gaps, _renamed
from tests.test_compass_actions import Actor, _asks, _each, _eng

pytestmark = pytest.mark.filterwarnings("ignore")


@pytest.fixture
def shop():
    fx = fixture.ShopFixture()
    yield fx
    fx.close()


@pytest.fixture
def page(monkeypatch):
    return lambda path, body, title="Page": monkeypatch.setitem(fixture.EXTRA_PAGES, path, (title, body))


class Router(Actor):
    """An Actor whose routing call answers with the values it is given, for the first route offered."""

    def __init__(self, turns, routes, wait=0.0):
        super().__init__(turns)
        self.routes, self.wait, self.asked = list(routes), wait, 0

    def __call__(self, **kw):
        if kw.get("tag") != "act_route":
            return super().__call__(**kw)
        self.asked += 1
        time.sleep(self.wait)
        got, r = json.loads(kw["messages"][-1]["content"])["routes"], self.routes.pop(0)
        return {"json": {"use": {"route": got[0]["route"], "values": r} if got and r is not None else None}, "text": "", "usd": 0.001, "attempts": 1}


def test_an_answer_under_its_label_is_not_another_row_of_the_table_below(tmp_path, shop, page):
    """Set 20 gave the interest of year 6 for a sum over 10 years: the answer had been known by its place in a table."""
    page("/savings", """<input id=y aria-label=Years><button onclick="run()">Calculate</button><div id=o></div><script>
        function run(){ const n = +document.getElementById('y').value; let rows = '';
          for (let i = 1; i <= n; i++) rows += `<tr><td>${i}</td><td>$${i * 101}.00</td></tr>`;
          document.getElementById('o').innerHTML = `<table><tbody id=t>${rows}</tbody></table><div>Total interest</div><div>$${n * 101}.00</div><div>Balance</div>`; }
        </script>""")
    _asks(tmp_path, shop, [{"steps": [("fill", ("textbox", "Years"), "6"), ("click", ("button", "Calculate"), "")], "last": True, "params": {"years": "6"}},
                           {"read": {"answer": "$606.00", "evidence": "$606.00"}}], "/savings", "work out the total interest over {0} years",
          [(["6"], "$606.00", 2), (["10"], "$1010.00", 0), (["3"], "$303.00", 0)])


def test_which_label_the_task_asks_for():
    task = "how much interest do I earn in total over 6 years"
    assert names_it("Total interest earned", task, {}) and names_it("Interest", task, {})
    assert not names_it("Interest rate basis", task, {}) and not names_it("Balance", task, {}) and not names_it("{years}", task, {"years": "6"})


def test_a_link_the_task_names_is_followed_whatever_stood_beside_the_first_one(tmp_path, shop, page):
    card = lambda n, club, to: (f"<div class=card><a href='{to}'><img alt='{n}' width=20 height=20></a> <a href='#'>{n}</a> <a href='{to}'>{n}</a> <span>{club}</span></div>")  # noqa: E731
    page("/players", card("Harry Kane", "Bayern", "/p-kane") + card("Virgil van Dijk", "Liverpool", "/p-dijk")
         + card("Danny Ward", "Leicester", "/p-ward1") + card("Danny Ward", "Cardiff", "/p-ward2"))
    page("/p-kane", "<p>Born in: London</p>", "Harry Kane")
    page("/p-dijk", "<p>Born in: Breda</p>", "Virgil van Dijk")
    page("/p-ward1", "<p>Born in: Wrexham</p>", "Danny Ward")
    page("/p-ward2", "<p>Born in: Bradford</p>", "Danny Ward")
    _asks(tmp_path, shop,
          [{"steps": [("click", ("link", "Harry Kane"), "")], "last": True, "params": {"player": "Harry Kane"}},
           {"read": {"answer": "London", "evidence": "Born in: London"}}, {"impossible": "two players have that name"}],
          "/players", "open {0} and say where the player was born",
          [(["Harry Kane"], "London", 2), (["Virgil van Dijk"], "Breda", 0), (["Danny Ward"], None, 1)])


def test_a_product_name_may_go_on_with_details_but_not_with_another_word(tmp_path, shop, page):
    page("/laptops", "".join(f"<p><a href='{to}'>{n}</a></p>" for n, to in (
        ("Combo Set - Black (MK270)", "/l1"), ('Chromebook 11 3120 (11.6", 4GB RAM)', "/l2"), ("Phone 15 Pro (256GB)", "/l3"), ("IdeaPad 14 Laptop", "/l4"))))
    for i, price in enumerate((33, 700, 999, 199), 1):
        page(f"/l{i}", f"<p>Price: ${price}</p>")
    _asks(tmp_path, shop, [{"steps": [("click", ("link", "Combo Set - Black (MK270)"), "")], "last": True, "params": {"product": "Combo Set"}},
                           {"read": {"answer": "$33", "evidence": "Price: $33"}}, {"impossible": "only the Pro"}, {"impossible": "only the 14"}],
          "/laptops", "open the {0} and tell me the price",
          [(["Combo Set"], "$33", 2), (["Chromebook 11"], "$700", 0), (["Phone 15"], None, 1), (["IdeaPad 1"], None, 1)])


def test_a_part_of_a_value_that_was_typed_is_that_part_of_the_next_one(tmp_path, shop, page):
    page("/boats", """<input id=q aria-label=Number><button onclick="location='/boats?no=' + document.getElementById('q').value">Find</button><p id=o></p>
        <script>const n = new URLSearchParams(location.search).get('no'); const all = {96: '1 Aug 1940', 552: '14 Sep 1940'};
        if (n) document.getElementById('o').innerText = 'Launched: ' + (all[n] || 'unknown boat');</script>""")
    _asks(tmp_path, shop, [{"steps": [("fill", ("textbox", "Number"), "96"), ("click", ("button", "Find"), "")], "last": True, "params": {"boat": "U-96"}},
                           {"read": {"answer": "1 Aug 1940", "evidence": "Launched: 1 Aug 1940"}}], "/boats", "find the submarine {0} and say when it was launched",
          [(["U-96"], "1 Aug 1940", 2), (["U-552"], "14 Sep 1940", 0)])
    assert part_of("96", {"boat": "U-96"}) == "{boat:digits}" and part_of("Kane", {"p": "Harry Kane"}) == "{p:last}"
    assert not part_of("5", {"t": "5.5 years"}) and part_of("5", {"t": "5 years"}) == "{t:count}" and not part_of("Kane", {"a": "Harry Kane", "b": "Will Kane"})
    assert fill_in("{t:digits}", {"t": "5.5 years"}) == "" and fill_in("/{n:last}", {"n": "Harry Kane"}) == "/Kane"
    assert _gaps({"v": "{boat:digits} {boat}"}) == ["boat"] and _renamed("{boat:digits}", {"boat": "b"}) == "{b:digits}"


def test_each_number_with_a_unit_is_the_number_of_the_next_one_in_that_unit_only(tmp_path, shop, page):
    page("/dose", """<input id=h aria-label="Height (cm)"><input id=w aria-label="Weight (kg)"><input id=n aria-label=Years>
        <button onclick="o.innerText = 'Dose: ' + (+h.value + 2 * w.value + 3 * n.value) + ' units'">Work out</button><p id=o></p>""")
    fill = lambda h, w, n, t="": {"steps": [("fill", ("textbox", "Height (cm)"), h), ("fill", ("textbox", "Weight (kg)"), w), ("fill", ("textbox", "Years"), n),  # noqa: E731
                                      ("click", ("button", "Work out"), "")], "last": True, "params": {"height": f"{h} cm", "weight": f"{w} kg", "time": t or f"{n} years"}}
    read = lambda x: {"read": {"answer": f"{x} units", "evidence": f"Dose: {x} units"}}  # noqa: E731
    _asks(tmp_path, shop, [fill("178", "82", "5"), read(357), fill("180", "68", "7"), read(337), fill("180", "70", "1", "12 months"), read(323)], "/dose",
          "work out the dose for a height of {0}, a weight of {1} and {2} of use",
          [(["178 cm", "82 kg", "5 years"], "357 units", 2), (["165 cm", "66kg", "9 years"], "324 units", 0), (["201 cm", "104 kg", "12 years"], "445 units", 0),
           (["180 cm", "150 lb", "7 years"], "337 units", 2), (["180 cm", "70 kg", "12 months"], "323 units", 3)])
    assert [part_of(t, {"v": v}) for t, v in (("82", "82kg"), ("2", "2 juin"), ("5", "5 May"), ("6", "U-6"), ("82", "1,082 kg"))] == ["{v:count}", "", "", "", ""]
    assert not part_of("82", {"a": "82 kg", "b": "82 cm"}) and fill_in("{v:count}", {"v": "71 juin"}) == ""


@pytest.mark.parametrize("first", ["Vermont", "VT"])
def test_the_code_a_list_gives_a_choice_may_be_another_one_in_the_address(tmp_path, shop, page, first):
    page("/banks", """<select id=pick aria-label=State><option value="">All</option><option value=VT>Vermont</option><option value=ME>Maine</option><option value=NH>New Hampshire</option></select>
        <button onclick="location = '/banks?kind=all&st=' + document.getElementById('pick').value">Search</button><p id=o></p><script>
        const s = new URLSearchParams(location.search).get('st'); if (s) o.innerText = 'Oldest: ' + ({VT: 1831, ME: 1869, NH: 1833})[s]</script>""")
    _asks(tmp_path, shop, [{"steps": [("choose", ("combobox", "State"), first), ("click", ("button", "Search"), "")], "last": True, "params": {"state": first}},
                           {"read": {"answer": "1831", "evidence": "Oldest: 1831"}}], "/banks", "search the banks in {0} and tell me the year of the oldest one",
          [([first], "1831", 2), (["Maine"], "1869", 0), (["New Hampshire"], "1833", 0), (["me"], "1869", 0)])


def test_a_page_headed_by_the_thing_may_give_its_town_with_a_code_and_a_postcode(tmp_path, shop, page):
    page("/lenders", """<select id=pick aria-label=State><option value="">All</option><option value=ME>Maine</option><option value=VA>Virginia</option><option value=TX>Texas</option></select>
        <input id=q aria-label=Name><button onclick="location = '/lender?st=' + document.getElementById('pick').value + '&name=' + encodeURIComponent(document.getElementById('q').value)">Search</button>""")
    page("/lender", """<h1 id=h></h1><div class=facts><div class=row><div class=k>Address</div><div class=v id=a></div></div>
        <div class=row><div class=k>Established</div><div class=v id=d></div></div><div class=row><div class=k>Class</div><div class=v id=c></div></div></div><script>
        const n = new URLSearchParams(location.search).get('name'), x = ({'Skowhegan Savings Bank': ['Skowhegan, ME 04976', '10/02/1869'], 'Bank of Botetourt': ['Buchanan, VA 24066', '09/27/1899'],
          'First Paris Bank': ['Paris, KY 40361', '03/04/1921']})[n]; h.innerText = n; a.innerText = x[0]; d.innerText = x[1]; c.innerText = 'Savings, state chartered. Bank office: ' + x[0].split(',')[0]</script>""")
    steps = [("choose", ("combobox", "State"), "Maine"), ("fill", ("textbox", "Name"), "Skowhegan Savings Bank"), ("click", ("button", "Search"), "")]
    _asks(tmp_path, shop, [{"steps": steps, "last": True, "params": {"bank": "Skowhegan Savings Bank", "town": "Skowhegan", "state": "Maine"}},
                           {"read": {"answer": "10/02/1869", "evidence": "10/02/1869"}}, {"read": {"answer": "", "evidence": ""}}, {"impossible": "that bank is in Kentucky"}], "/lenders",
          "on what date was {0} ({1}, {2}) established?",
          [(["Skowhegan Savings Bank", "Skowhegan", "Maine"], "10/02/1869", 2), (["Bank of Botetourt", "Buchanan", "Virginia"], "09/27/1899", 0),
           (["First Paris Bank", "Paris", "Texas"], None, 0)])


def test_a_year_that_every_row_has_does_not_say_which_row_is_meant(tmp_path, shop, page):
    page("/seasons", "<p>Seasons</p><a href=/season-1970>1970</a> <a href=/season-1956>1956</a>")
    match = lambda a, b, day, n: f"<p>{a} 4.8 10.13 13.16 14.17 101 Sat {day} 2:30 PM Att: {n} Venue: M.C.G.</p><p>{b} 1.3 4.5 9.8 12.10 82</p>"  # noqa: E731
    page("/season-1970", match("Carlton", "Essendon", "05-Sep-1970", "80,000") + match("St Kilda", "Fitzroy", "12-Sep-1970", "91,000") + match("Hawthorn", "Geelong", "19-Sep-1970", "95,000")
         + "<h2>Grand Final</h2>" + match("Collingwood", "Carlton", "26-Sep-1970", "121,696"), "1970")
    page("/season-1956", match("Footscray", "Geelong", "01-Sep-1956", "60,000") + match("Collingwood", "Footscray", "08-Sep-1956", "94,104") + match("Essendon", "Carlton", "02-Sep-1956", "31,000")
         + "<h2>Grand Final</h2>" + match("Melbourne", "Collingwood", "15-Sep-1956", "115,902"), "1956")
    line = "Collingwood 4.8 10.13 13.16 14.17 101 Sat 26-Sep-1970 2:30 PM Att: 121,696 Venue: M.C.G."
    _asks(tmp_path, shop, [{"steps": [("click", ("link", "1970"), "")], "last": True, "params": {"year": "1970", "match": "VFL Grand Final"}}, {"read": {"answer": "121,696", "evidence": "Att: 121,696"}},
                           {"read": {"answer": "115,902", "evidence": line.replace("Collingwood", "Melbourne").replace("26-Sep-1970", "15-Sep-1956").replace("121,696", "115,902")}}],
          "/seasons", "what was the attendance at the {0} VFL Grand Final?", [(["1970"], "121,696", 2), (["1970"], "121,696", 0), (["1956"], "115,902", 1)])


@pytest.mark.parametrize("who", ["2 people", "a couple"])
def test_a_number_typed_twice_is_not_taken_from_an_amount(tmp_path, shop, page, who):
    page("/stay", """<input id=p aria-label=People><input id=w aria-label=Weeks><button onclick="o.innerText = 'Total: ' + (100 * p.value + 7 * w.value) + ' euros'">Work out</button><p id=o></p>""")
    fill = lambda w: {"steps": [("fill", ("textbox", "People"), "2"), ("fill", ("textbox", "Weeks"), w), ("click", ("button", "Work out"), "")], "last": True, "params": {"stay": f"{w} weeks"}}  # noqa: E731
    read = lambda n: {"read": {"answer": f"{n} euros", "evidence": f"Total: {n} euros"}}  # noqa: E731
    _asks(tmp_path, shop, [fill("2"), read(214), fill("4"), read(228)], "/stay", f"work out the total for {who} who stay {{0}}",
          [(["2 weeks"], "214 euros", 2), (["4 weeks"], "228 euros", 3)])


@pytest.mark.parametrize("late", ["VT", ""])
def test_an_address_with_the_code_of_another_choice_is_not_the_one_asked_for(tmp_path, shop, page, late):
    page("/slow-banks", """<select id=pick aria-label=State onchange="const v = this.value; setTimeout(() => st = v, v === 'ME' ? 1500 : 0)"><option value=VT>Vermont</option><option value=ME>Maine</option>
        <option value=NH>New Hampshire</option></select><button onclick="location = '/slow-banks?st=' + st">Search</button><p id=o></p><script>
        let st = 'LATE'; const s = new URLSearchParams(location.search).get('st'); if (s !== null) o.innerText = 'Oldest: ' + (({VT: 1831, ME: 1869, NH: 1833})[s] || 1782)</script>""".replace("LATE", late))
    _asks(tmp_path, shop, [{"steps": [("choose", ("combobox", "State"), "New Hampshire"), ("click", ("button", "Search"), "")], "last": True, "params": {"state": "New Hampshire"}},
                           {"read": {"answer": "1833", "evidence": "Oldest: 1833"}}, {"impossible": "another state"}], "/slow-banks", "search the banks in {0} and tell me the year of the oldest one",
          [(["New Hampshire"], "1833", 2), (["Maine"], None, 1)])


def test_the_code_of_a_choice_is_no_known_word_in_a_name(tmp_path, shop, page):
    page("/shops", """<select id=pick aria-label=Country><option value="">Any</option><option value=DE>Germany</option><option value=SE>Sweden</option></select>
        <button onclick="location = '/offer?c=' + pick.value">Show</button>""")
    page("/offer", """<p>Offer of the week</p><div><div><div>Phone</div><div id=p></div></div><div><div>Price</div><div id=e></div></div></div><script>
        [p.innerText, e.innerText] = location.search.includes('DE') ? ['Galaxy', '900 euros'] : ['iPhone SE', '500 euros']</script>""")
    _asks(tmp_path, shop, [{"steps": [("choose", ("combobox", "Country"), "Germany"), ("click", ("button", "Show"), "")], "last": True, "params": {"country": "Germany", "phone": "Galaxy"}},
                           {"read": {"answer": "900 euros", "evidence": "900 euros"}}, {"read": {"answer": "", "evidence": ""}}, {"impossible": "only the iPhone SE is on offer"}], "/shops",
          "open the offer for {0} and tell me the price of the {1}", [(["Germany", "Galaxy"], "900 euros", 2), (["Sweden", "iPhone"], None, 0)])


def test_another_part_of_a_film_beside_the_cinema_is_another_film(tmp_path, shop, page):
    page("/cinemas", "<p>Cinemas</p><a href=/leeds>Odeon Leeds</a> <a href=/york>Odeon York</a>")
    for at, c, f, t in (("leeds", "Odeon Leeds", "Dune", "18:00"), ("york", "Odeon York", "Toy Story 3", "14:30")):
        page(f"/{at}", f"<h1>{c}</h1><div><div class=row><div class=k>Film</div><div class=v>{f}</div></div><div class=row><div class=k>Starts</div><div class=v>{t}</div></div></div>", c)
    _asks(tmp_path, shop, [{"steps": [("click", ("link", "Odeon Leeds"), "")], "last": True, "params": {"cinema": "Odeon Leeds", "film": "Dune"}},
                           {"read": {"answer": "18:00", "evidence": "18:00"}}, {"read": {"answer": "", "evidence": ""}}, {"impossible": "it only shows Toy Story 3"}], "/cinemas",
          "open the cinema {0} and tell me when {1} starts", [(["Odeon Leeds", "Dune"], "18:00", 2), (["Odeon York", "Toy Story"], None, 0)])


def test_an_amount_over_a_thousand_is_typed_as_a_box_for_numbers_takes_it(tmp_path, shop, page):
    page("/tax", """<form action=/tax><input name=p aria-label=Price type=number><button>Work out</button></form><p id=o></p>
        <script>const p = new URLSearchParams(location.search).get('p'); if (p) o.innerText = 'Tax due: ' + p / 10</script>""")
    actor = Router([{"steps": [("fill", ("textbox", "Price"), "385000"), ("click", ("button", "Work out"), "")], "last": True, "params": {"price": "\u00a3385,000"}},
                    {"read": {"answer": "38500", "evidence": "Tax due: 38500"}}], [["\u00a31,200,000"], ["\u00a3900"], ["750,000"]])
    eng = _eng(tmp_path, actor)
    assert eng.act("what is the tax on a house of \u00a3385,000?", f"{shop.url}/tax", fallback=False).answer == "38500"
    for task, want in (("tax on a house of \u00a31,200,000?", "120000"), ("the tax if I pay \u00a3900 for it", "90"), ("house for 750,000, tax?", "75000")):
        r = eng.act(task, f"{shop.url}/tax", fallback=False)
        assert (r.answer, actor.calls) == (want, 1), (task, r.metadata)
    eng.close()


@pytest.mark.parametrize("typed, value, answer, others", [
    ("1,200", "$1,200", "Found: Lamp $1,200", [("$1,200", "Found: Lamp $1,200"), ("$2,500", "Found: Sofa $2,500")]),  # with the comma it was typed with
    ("\u20ac1,200", "1,200", "Fee in euro: 1,200", [("1,200", "Fee in euro: 1,200"), ("2,500", "Fee in euro: 2,500")]),  # and with its sign
    ("1200", "$1,200", "Found: Desk 1200", [("$1.200", None), ("$2,50,000", None)])])  # not one that can be read in two ways
def test_an_amount_is_typed_again_as_it_was_typed(tmp_path, shop, page, typed, value, answer, others):
    page("/box", """<input id=q aria-label=Price><button onclick="const v = q.value; o.innerText = v.includes('\u20ac') ? 'Fee in euro: ' + v.slice(1) :
        'Found: ' + (['Lamp $1,200', 'Desk 1200', 'Sofa $2,500', 'Vase 2500'].find(x => x.includes(v)) || 'nothing')">Find</button><p id=o></p>""")
    actor = Router([{"steps": [("fill", ("textbox", "Price"), typed), ("click", ("button", "Find"), "")], "last": True, "params": {"price": value}},
                    {"read": {"answer": answer, "evidence": answer}}, *[{"impossible": "asked the model"}] * 4], [[v] for v, _ in others])
    eng = _eng(tmp_path, actor)
    assert eng.act(f"find the price {value}", f"{shop.url}/box", fallback=False).answer == answer
    for v, want in others:
        assert eng.act(f"find the price {v}", f"{shop.url}/box", fallback=False).answer in (want, None), v
    eng.close()


@pytest.mark.parametrize("budget, item, other", [("$1,200", "1200", "1300"), ("$1,200", "1,200", "1,300"), ("$250", "250", "300")])
def test_the_item_in_an_address_is_not_the_budget(tmp_path, shop, page, budget, item, other):
    page("/list", "<input aria-label=Budget id=b><input aria-label=Item id=i><button onclick=\"t.innerText='found '+i.value+' for '+b.value\">Show</button><p id=t></p>")
    page("/item", "<p id=o></p><script>const i = new URLSearchParams(location.search).get('id'); if (i) o.innerText = 'Price: $' + (+i - 100)</script>")
    n = lambda x: int(x.replace(",", ""))  # noqa: E731
    actor = Actor([{"steps": [("fill", ("textbox", "Budget"), budget), ("fill", ("textbox", "Item"), item), ("click", ("button", "Show"), "")]},
                   {"steps": [("goto", None, f"{shop.url}/item?id={n(item)}")], "last": True, "params": {"budget": budget, "item": item}},
                   {"read": {"answer": f"${n(item) - 100}", "evidence": f"Price: ${n(item) - 100}"}}, *[{"impossible": "asked the model"}] * 2])
    eng = _eng(tmp_path, actor)
    for x in (item, other):
        assert eng.act(f"with a budget of {budget}, what is the price of item {x}?", f"{shop.url}/list", fallback=False).answer == f"${n(x) - 100}"
    eng.close()


def test_what_the_model_looks_for_is_shown_when_a_long_page_is_cut(tmp_path, shop, page):
    page("/mixer", "<h1>Mixer</h1>" + "".join(f"<p>Review {i}: a fine thing, and it went well with the rest of what we have here</p>" for i in range(400)) + "<p>Height: 40 cm</p><p>Width: 38 cm</p><p>Weight: 9 kg</p><p>Depth: 33.5 cm</p>")
    actor = Actor([{"steps": [("scroll", None, "Depth:")]}, {"done": True, "answer": "33.5 cm", "evidence": "Depth: 33.5 cm"}])
    eng = _eng(tmp_path, actor)
    assert eng.act("how many cm deep is the mixer?", f"{shop.url}/mixer", fallback=False).answer == "33.5 cm"
    assert "Depth: 33.5" not in actor.seen[0] and "Depth: 33.5" in actor.seen[1]
    eng.close()


def _genre(page, shop):
    page("/books", "<p>Books</p>" + "".join(f"<a href='/book-{n.lower()}'>{n}</a> " for n in ("Dune", "Emma", "Ulysses", "Dracula")))
    for n, g in (("Dune", "sf"), ("Emma", "romance"), ("Ulysses", "novel"), ("Dracula", "horror")):
        page(f"/book-{n.lower()}", f"<p>Genre: {g}</p>", n)
    return [{"steps": [("click", ("link", "Dune"), "")], "last": True, "params": {"book": "Dune"}}, {"read": {"answer": "sf", "evidence": "Genre: sf"}}]


def test_a_wording_that_led_to_a_route_needs_no_model_the_next_time(tmp_path, shop, page):
    actor = Router(_genre(page, shop), [["Emma"], ["Dracula"]])
    eng = _eng(tmp_path, actor)
    ask = lambda t: eng.act(t, f"{shop.url}/books", fallback=False)  # noqa: E731
    assert ask("open the book Dune and tell me its genre").answer == "sf"
    r = ask("what kind of book is Emma? I want the genre")
    assert r.answer == "romance" and r.metadata["route"] == "routed" and r.model_calls == 1
    r = ask("what kind of book is Ulysses? I want the genre")
    assert r.answer == "novel" and r.metadata["route"] == "alias" and r.model_calls == 0, r.metadata
    # half a sentence is no value: that goes to the model
    ask("what kind of book is the one my sister told me about last week called Dracula? I want the genre")
    assert actor.asked == 2
    eng.close()


def test_no_wording_is_kept_of_a_route_with_a_password_or_one_that_names_too_little():
    kept = []

    class Eng:
        model = "gpt-6.2-sol"
        store = type("S", (), {"save_action_skill": staticmethod(lambda s: kept.append(s["aliases"][0]))})
    run = ActionRunner(Eng, trace_dir=None)
    route = {"summary": "open {b} and tell me its genre", "params": ["b"]}
    run._also_said({**route, "secret_params": ["b"]}, "what genre is the book Emma", {"b": "Emma"})
    run._also_said(route, "Emma genre", {"b": "Emma"})
    assert not kept
    run._also_said(route, "what genre is the book Emma", {"b": "Emma"})
    assert kept == ["what genre is the book {b}"]


def test_a_route_for_one_thing_is_not_used_for_another(tmp_path, shop, page):
    page("/start", "<p>Travel</p>")
    for n, c in (("estonia", "372"), ("iceland", "354")):
        page(f"/wiki-{n}", f"<p>Country code: +{c}</p>", n)
    # the model named no value, so the route can only ever open Estonia
    actor = Router([{"steps": [("goto", None, f"{shop.url}/wiki-estonia")], "last": True}, {"read": {"answer": "+372", "evidence": "Country code: +372"}},
                    {"steps": [("goto", None, f"{shop.url}/wiki-iceland")], "last": True}, {"read": {"answer": "+354", "evidence": "Country code: +354"}}], [[], [], []])
    eng = _eng(tmp_path, actor)
    ask = lambda t: eng.act(t, f"{shop.url}/start", fallback=False)  # noqa: E731
    assert ask("find the dialling code of Estonia").answer == "+372"
    assert ask("what is the code to call Iceland").answer == "+354"
    assert names_in("What is the code for Estonia? Tell me") == {"estonia"} == names_in("find the dialling code of Estonia")
    eng.close()


def test_the_page_opens_while_the_route_is_looked_for(tmp_path, shop, page):
    actor = Router(_genre(page, shop), [["Emma"], None], wait=1.5)
    eng = _eng(tmp_path, actor)
    ask = lambda t, **kw: eng.act(t, f"{shop.url}/books", fallback=False, **kw)  # noqa: E731
    ask("open the book Dune and tell me its genre")
    r = ask("what kind of book is Emma? I want the genre")
    assert r.answer == "romance"
    assert r.metadata["trace"]["open_s"] < 0.2, r.metadata["trace"]  # it was open when the route was known
    # nothing fits: the model goes on in the page that was opened
    actor.turns = [{"steps": [("click", ("link", "Dracula"), "")], "last": True}, {"read": {"answer": "horror", "evidence": "Genre: horror"}}]
    assert ask("is Dracula a scary one, by its genre").answer == "horror"
    eng.close()


def test_a_blank_page_between_two_views_is_not_shown_to_the_model(tmp_path, shop, page):
    page("/app", """<div id=r><a href="/app?p=1" onclick="event.preventDefault(); history.pushState({}, '', '/app?p=1'); r.innerHTML = '';
        setTimeout(() => { r.innerHTML = '<p>Stock level: 42 pieces in the shop</p>' }, 900)">Kettle</a> """ + "<p>Many other things</p>" * 20 + "</div>")
    actor = Actor([{"steps": [("click", ("link", "Kettle"), "")]}, {"done": True, "answer": "42", "evidence": "Stock level: 42 pieces in the shop"}])
    eng = _eng(tmp_path, actor)
    r = eng.act("open the Kettle and tell me the stock level", f"{shop.url}/app", fallback=False)
    assert r.answer == "42" and actor.calls == 2 and "Stock level" in actor.seen[1]
    eng.close()


def test_a_request_that_never_ends_does_not_hold_a_saved_route(tmp_path, shop, page):
    hang = "<script>fetch('http://10.255.255.1/x').catch(() => 0); setInterval(() => fetch('http://10.255.255.1/x').catch(() => 0), 900)</script>"
    page("/books", hang + "<a href='/book-dune'>Dune</a> <a href='/book-emma'>Emma</a>")
    page("/book-dune", hang + "<p>Genre: sf</p>")
    page("/book-emma", hang + "<p>Genre: romance</p>")
    actor = Actor([{"steps": [("click", ("link", "Dune"), "")], "last": True, "params": {"book": "Dune"}}, {"read": {"answer": "sf", "evidence": "Genre: sf"}}])
    eng = _eng(tmp_path, actor)
    (first, _), (again, _) = _each(eng, actor, shop, "/books", "On {u}/books open {b} and tell me the genre", {"b": "Dune"}, {"b": "Emma"})
    assert again.answer == "romance" and again.model_calls == 0
    assert again.metadata["trace"]["steps"][0]["ms"] < 1500, again.metadata["trace"]
    eng.close()


def test_a_saved_wait_is_over_when_the_next_control_is_there(tmp_path, shop, page):
    page("/late", """<div id=r>Loading</div><script>setTimeout(() => { r.innerHTML = "<button onclick=\\"o.innerText='Total: 7'\\">Add up</button>" }, 500)</script><p id=o></p>""")
    actor = Actor([{"steps": [("wait", None, "3")]}, {"steps": [("click", ("button", "Add up"), "")], "last": True}, {"read": {"answer": "7", "evidence": "Total: 7"}}])
    eng = _eng(tmp_path, actor)
    (first, _), (again, _) = _each(eng, actor, shop, "/late", "On {u}/late add up and tell me the total", {}, {})
    assert first.learned and again.answer == "7" and again.model_calls == 0
    steps = again.metadata["trace"]["steps"]
    assert steps[0]["verb"] != "wait" or steps[0]["ms"] < 2000, steps
    eng.close()


def test_a_notice_is_only_closed_when_it_is_in_the_way(tmp_path, shop, page):
    note = "<div style='position:fixed;%s;background:#eee;z-index:9' id=c>We use cookies <button onclick='c.remove()'>Accept all cookies</button></div>"
    work = "<input id=q aria-label=Word><button onclick=\"o.innerText = 'Found ' + q.value\">Look</button><p id=o></p>"
    for path, where, how in (("/corner", "bottom:0;left:0", "not in the way"), ("/wall", "inset:0", None)):
        page(path, work + note % where)
        actor = Actor([{"steps": [("click", ("button", "Accept all cookies"), ""), ("fill", ("textbox", "Word"), "Fig"), ("click", ("button", "Look"), "")],
                        "expect": "Found {answer}", "answer": "x", "params": {"word": "Fig"}}])
        (tmp_path / path[1:]).mkdir()
        eng = _eng(tmp_path / path[1:], actor)
        (first, _), (again, _) = _each(eng, actor, shop, path, "On {u}" + path + " look for {w} and tell me what is found", {"w": "Fig"}, {"w": "Pear"})
        assert first.learned and again.answer == "Pear" and again.model_calls == 0, again.metadata
        assert again.metadata["trace"]["steps"][0].get("how") == how or how is None
        eng.close()
    assert DISMISS.search("Accept & continue") and DISMISS.search("Continue with Recommended Cookies") and not DISMISS.search("Accept")


def test_the_same_words_on_another_result_page_are_the_answer(tmp_path, shop, page):
    page("/bmi", """<input id=w aria-label=Weight><button onclick="location = (+w.value > 80 ? '/bmi-over' : +w.value > 9 ? '/bmi-normal' : '/bmi-error') + '?w=' + w.value">Go</button>""")
    for kind in ("over", "normal"):
        page(f"/bmi-{kind}", f"<p>Weight class {kind}</p><p id=o></p><script>o.innerText = 'You have a BMI of ' + (new URLSearchParams(location.search).get('w') / 4)</script>")
    page("/bmi-error", "<p>That is no weight. An average BMI is 22</p>")
    _asks(tmp_path, shop, [{"steps": [("fill", ("textbox", "Weight"), "88"), ("click", ("button", "Go"), "")], "last": True, "params": {"w": "88"}},
                           {"read": {"answer": "22", "evidence": "You have a BMI of 22"}}, {"impossible": "no weight"}],
          "/bmi", "work out the BMI for a weight of {0}", [(["88"], "22", 2), (["60"], "15", 0), (["1"], None, 1)])


def test_an_address_encoded_twice_is_the_same_address():
    assert _path_matches("/search?q={q}", "http://x/search?q=celeste%252Baida", {"q": "celeste+aida"}) or _path_matches(
        "/a/{q}", "http://x/a/celeste%2520aida", {"q": "celeste aida"})
    assert templatize("U-96 and 96", {"b": "U-96"}) == "{b} and 96"


def test_an_address_with_a_plus_for_each_space_is_known_again():
    assert templatize("/search/&q=nessun%2Bdorma%2B", {"a": "Nessun dorma"}, url=True) == "/search/&q={a}"
    assert _path_matches("/search/&q={a}", "http://x/search/&q=celeste%2Baida%2B", {"a": "Celeste Aida"})
    assert not _path_matches("/lang/{a}", "http://x/lang/c%2B%2B", {"a": "C"}) and _path_matches("/lang/{a}", "http://x/lang/C%2B%2B", {"a": "C++"})


def test_a_name_written_surname_first_and_the_letter_of_an_index(tmp_path, shop, page):
    page("/aces", "<a href='/aces-b'>B</a> <a href='/aces-m'>M</a> <a href='/aces-c'>C</a>")
    page("/aces-b", "<a href='/ace-1'>Ball, Albert</a> <a href='/ace-2'>Bishop, William</a>")
    page("/aces-c", "<a href='/ace-3'>Collishaw, Raymond</a>")
    for i, (n, v) in enumerate((("Albert Ball", 44), ("William Bishop", 72), ("Raymond Collishaw", 60)), 1):
        page(f"/ace-{i}", f"<h2>{n}</h2><p>Victories: {v}</p>", n)
    _asks(tmp_path, shop, [{"steps": [("click", ("link", "B"), "")]}, {"steps": [("click", ("link", "Ball, Albert"), "")], "last": True, "params": {"ace": "Albert Ball"}},
                           {"read": {"answer": "44", "evidence": "Victories: 44"}}], "/aces", "open the page of {0} and tell me the victories",
          [(["Albert Ball"], "44", 3), (["William Bishop"], "72", 0)])
    page("/cats", "<a href='/cats-s'>S</a> <a href='/cats-b'>B</a>")
    page("/cats-s", "<a href='/cat-1'>Sphynx</a>")
    page("/cats-b", "<a href='/cat-2'>Birman</a>")
    page("/cat-1", "<p>Origin: Canada</p>", "Sphynx")
    page("/cat-2", "<p>Origin: France</p>", "Birman")
    (tmp_path / "b").mkdir()
    _asks(tmp_path / "b", shop, [{"steps": [("click", ("link", "S"), "")]}, {"steps": [("click", ("link", "Sphynx"), "")], "last": True, "params": {"cat": "Sphynx"}},
                                 {"read": {"answer": "Canada", "evidence": "Origin: Canada"}}], "/cats", "open the page of the breed {0} and tell me the origin",
          [(["Sphynx"], "Canada", 3), (["Birman"], "France", 0)])


def test_a_route_that_types_fixed_numbers_is_not_used_for_other_numbers(tmp_path, shop, page):
    page("/lcm", """<input id=n aria-label=Numbers><button onclick="o.innerText = 'Result: ' + ({'21, 36': 252, '45, 60': 180})[n.value]">Work out</button><p id=o></p>""")
    first = {"steps": [("fill", ("textbox", "Numbers"), "21, 36"), ("click", ("button", "Work out"), "")], "last": True, "params": {"what": "least common multiple"}}
    actor = Router([first, {"read": {"answer": "252", "evidence": "Result: 252"}},
                    {**first, "steps": [("fill", ("textbox", "Numbers"), "45, 60"), ("click", ("button", "Work out"), "")]}, {"read": {"answer": "180", "evidence": "Result: 180"}}],
                   [["least common multiple"]] * 3)
    eng = _eng(tmp_path, actor)
    ask = lambda t: eng.act(t, f"{shop.url}/lcm", fallback=False)  # noqa: E731
    assert ask("find the least common multiple of 21 and 36").answer == "252"
    assert ask("what is the least common multiple of 45 and 60?").answer == "180"
    eng.close()


def test_a_fact_said_twice_is_read_in_the_list_where_it_was(tmp_path, shop, page):
    gem = lambda facts, long: "<dl class=top>" + "".join(f"<div><dt>{k}</dt><dd>{v}</dd></div>" for k, v in facts) + f"</dl><p>more</p><dl class=low><div><dt>Crystal system</dt><dd>{long}</dd></div></dl>"  # noqa: E731
    page("/gems", "<a href='/gem-1'>Spinel</a> <a href='/gem-2'>Topaz</a>")
    page("/gem-1", gem([("Hardness", "7.5"), ("Crystal system", "Isometric")], "Isometric"), "Spinel")
    page("/gem-2", gem([("Hardness", "8"), ("Dispersion", "0.014"), ("Crystal system", "Orthorhombic")], "Orthorhombic - Dipyramidal"), "Topaz")
    _asks(tmp_path, shop, [{"steps": [("click", ("link", "Spinel"), "")], "last": True, "params": {"gem": "Spinel"}},
                           {"read": {"answer": "Isometric", "evidence": "Isometric"}}], "/gems", "open the gem {0} and tell me its crystal system",
          [(["Spinel"], "Isometric", 2), (["Topaz"], "Orthorhombic", 0)])


def test_a_ledger_lock_that_windows_is_still_removing_is_waited_for(tmp_path, monkeypatch):
    import os

    from compass.spend import SpendLedger
    real, denied = os.open, [1, 1]

    def busy(path, *a, **kw):
        if str(path).endswith(".lock") and denied:
            denied.pop()
            raise PermissionError(13, "Permission denied")
        return real(path, *a, **kw)
    monkeypatch.setattr(os, "open", busy)
    book = SpendLedger(tmp_path / "l.json", cap_usd=1)
    book.release(book.reserve(0.1))
    assert not denied and book.summary()["reserved_usd"] == 0


def test_an_amount_that_stands_in_several_places_is_known_by_the_label_asked_for(tmp_path, shop, page):
    page("/bag", "<a href='/bag-pen'>Pen</a> <a href='/bag-ink'>Ink</a>")
    for name, price, post, total in (("pen", 5, 0, 5), ("ink", 9, 4, 13)):
        page(f"/bag-{name}", f"<h2>{name.title()}</h2><div>Price</div><div>${price}.00</div><div>Shipping</div><div>${post}.00</div><div>Grand Total</div><div>${total}.00</div>")
    _asks(tmp_path, shop, [{"steps": [("click", ("link", "Pen"), "")], "last": True, "params": {"item": "Pen"}}, {"read": {"answer": "$5.00", "evidence": "$5.00"}}],
          "/bag", "open the {0} and say what the grand total comes to", [(["Pen"], "$5.00", 2), (["Ink"], "$13.00", 0)])


def test_a_route_that_works_for_the_rest_stays_when_one_value_needs_a_way_round(tmp_path):
    from compass.store import CompassStore
    store = CompassStore(tmp_path / "s.sqlite")
    route = lambda i: {"skill_id": f"act_{i}", "site": "x.test", "summary": f"open {{thing}} {i}", "params": ["thing"], "steps": [{"verb": "click"}]}  # noqa: E731
    store.save_action_skill(route(1))
    assert not store.action_skill_works("act_1")  # never yet
    store.mark_action_skill("act_1", True)
    store.mark_action_skill("act_1", False)
    assert store.action_skill_works("act_1")
    store.save_action_skill(route(2))
    assert [s["skill_id"] for s in store.action_skills_for_site("x.test")] == ["act_1", "act_2"]
    store.mark_action_skill("act_1", False)  # twice in a row: the site has changed
    assert not store.action_skill_works("act_1")
    assert [s["skill_id"] for s in store.action_skills_for_site("x.test")] == ["act_2", "act_1"]
    store.mark_action_skill("act_1", True)
    assert store.action_skill_works("act_1")


def test_a_human_check_is_known_by_what_it_asks():
    from compass.actions import challenge_on
    for said in ("Let's confirm you are human", "Verify you are human", "Please prove that you’re not a robot", "Make sure you're a human", "Performing security verification",
                 "the website verifies you are not a bot"):
        assert challenge_on(said), said
    for said in ("You are human after all", "Confirm your booking", "The robots are coming"):
        assert not challenge_on(said), said


def test_a_product_is_described_to_the_router_without_the_words_of_one_product():
    from compass.act_runner import _describe
    link = lambda name: _describe({"verb": "click", "target": {"role": "link", "name": name, "lead": "{product}"}})  # noqa: E731
    assert link("{product} - Black (MK270)") == 'click link "{product} ..."'
    assert link("{product} Reviews") == 'click link "{product} Reviews"'


def test_a_way_round_for_one_value_does_not_push_out_the_route_that_works(tmp_path, shop, page):
    from compass.actions import site_of
    names = {"ACME": "ACME", "BOLT": "BOLT", "CORK": "Cork & Sons (old name CORX)", "DUNE": "DUNE"}
    page("/firms", " ".join(f"<a href='/firm-{k.lower()}'>{v}</a>" for k, v in names.items()))
    for i, k in enumerate(names):
        page(f"/firm-{k.lower()}", f"<h2>{names[k]}</h2><p>Founded in 19{i}5</p>")
    actor = Actor([{"steps": [("click", ("link", "ACME"), "")], "expect": "Founded in 1905", "answer": "1905", "params": {"firm": "ACME"}}])
    eng = _eng(tmp_path, actor)
    ask = lambda k: eng.act(f"On {shop.url}/firms open the firm {k} and tell me the year it was founded", f"{shop.url}/firms", fallback=False)  # noqa: E731
    assert [ask(k).answer for k in ("ACME", "BOLT")] == ["1905", "1915"]
    first = eng.store.action_skills_for_site(site_of(shop.url))[0]["skill_id"]
    actor.turns = [{"pick": 0}, {"steps": [("click", ("link", "Cork & Sons (old name CORX)"), "")], "expect": "Founded in 1925", "answer": "1925", "params": {"firm": "CORX"}}]
    odd = ask("CORX LTD")
    assert odd.answer == "1925" and odd.source == "action_repair"
    assert eng.store.action_skills_for_site(site_of(shop.url))[0]["skill_id"] == first
    last = ask("DUNE")
    assert last.answer == "1935" and last.model_calls == 0
    eng.close()


def _rooms(order, names=("General", "Executive", "Luxury", "Delux")):
    prices = {"General": "1,250", "Executive": "2,250", "Luxury": "2,750", "Delux": "1,750"}
    return "".join(f"<div class=room><h3>{n} Rooms</h3><p>Two beds and a view.</p><div><span class=cost>${prices[n]}.00</span> /Per Night</div></div>" for n in order if n in names)


def test_a_price_is_read_from_the_card_of_what_the_task_names_not_from_the_first_one(tmp_path, shop, page):
    page("/hotel", "<a href='/rooms'>View rooms</a>")
    page("/rooms", _rooms(("General", "Delux", "Executive", "Luxury")))
    _asks(tmp_path, shop, [{"steps": [("click", ("link", "View rooms"), "")], "last": True, "params": {"room": "General Rooms"}},
                           {"read": {"answer": "$1,250.00", "evidence": "$1,250.00 /Per Night"}}, {"impossible": "no such room"}],
          "/hotel", "view the rooms and tell me the price per night of the {0}",
          [(["General Rooms"], "$1,250.00", 2), (["Executive Rooms"], "$2,250.00", 0), (["Luxury Rooms"], "$2,750.00", 0), (["Family Rooms"], None, 1)])


def test_a_line_that_several_things_have_is_no_proof(tmp_path, shop, page):
    page("/ships", "<a href='/ship-a'>Alba</a> <a href='/ship-b'>Bree</a> <a href='/ship-c'>Cora</a>")
    row = lambda what, y: f"<p>{what}</p><p>Launched in {y}</p>"  # noqa: E731
    page("/ship-a", "<h2>Alba</h2>" + row("This ship", 1901))
    page("/ship-b", "<h2>Bree</h2>" + row("This ship", 1902) + row("Her sister", 1950))
    page("/ship-c", "<h2>Cora</h2><section>" + row("Her sister", 1950) + row("This ship", 1903) + "</section>")
    _asks(tmp_path, shop, [{"steps": [("click", ("link", "Alba"), "")], "expect": "Launched in 1901", "answer": "1901", "params": {"ship": "Alba"}},
                           {"read": {"answer": "1902", "evidence": "Launched in 1902"}}, {"read": {"answer": "1903", "evidence": "Launched in 1903"}}],
          "/ships", "open {0} and tell me the year this ship was launched",
          [(["Alba"], "1901", 1), (["Bree"], "1902", 1), (["Cora"], "1903", 1)])


def test_a_card_that_starts_with_an_article_is_found_for_another_thing(tmp_path, shop, page):
    card = lambda n, more, to: f"<a href='{to}'><div>{n}</div><div>{more}</div></a> "  # noqa: E731
    page("/museum", card("The Burghley Nef", "Unknown 1527-1528 South Kensington", "/m-nef") + card("The Heneage Jewel", "Hilliard, Nicholas ca. 1600", "/m-jewel")
         + card("The Heneage Jewel Box", "Unknown 1900", "/m-box"))
    for to, n in (("nef", "M.60-1959"), ("jewel", "M.81-1935"), ("box", "X.1")):
        page(f"/m-{to}", f"<h2>{to}</h2><p>Accession number {n}</p>")
    _asks(tmp_path, shop, [{"steps": [("click", ("link", "The Burghley Nef Unknown 1527-1528 South Kensington"), "")], "last": True, "params": {"object": "Burghley Nef"}},
                           {"read": {"answer": "M.60-1959", "evidence": "Accession number M.60-1959"}}],
          "/museum", "open the {0} and tell me its accession number", [(["Burghley Nef"], "M.60-1959", 2), (["Heneage Jewel"], "M.81-1935", 0)])


def test_a_fact_in_a_run_on_line_is_known_by_its_own_label(tmp_path, shop, page):
    page("/recipes", "<a href='/r-1'>Stew</a> <a href='/r-2'>Rice</a> <a href='/r-3'>Soup</a>")
    page("/r-1", "<h2>Stew</h2><p>Serving:243gCalories:586cal (29%)Carbohydrates:9g (3%)Protein:39g (78%)Iron:4mg (22%)</p>")
    page("/r-2", "<h2>Rice</h2><p>Serving:465gCalories:441cal (22%)Carbohydrates:52g (17%)Protein:24g (48%)</p>")
    page("/r-3", "<h2>Soup</h2><p>Calories:90cal (4%)Fat:2g</p><p>With bread Calories:210cal (9%)Fat:3g</p>")
    _asks(tmp_path, shop, [{"steps": [("click", ("link", "Stew"), "")], "last": True, "params": {"recipe": "Stew"}},
                           {"read": {"answer": "586cal", "evidence": "Calories:586cal (29%)"}}, {"impossible": "which of the two?"}],
          "/recipes", "open {0} and tell me the calories per serving", [(["Stew"], "586cal", 2), (["Rice"], "441cal", 0), (["Soup"], None, 1)])


def test_an_address_that_goes_on_after_the_name_may_describe_another_thing():
    from compass.actions import _path_matches
    learned = "/item/O73113/the-{thing:slug}-salt-cellar-unknown"
    same = lambda to, v="Heneage Jewel": _path_matches(learned, "https://x.test" + to, {"thing": v}, ids_follow=True)  # noqa: E731
    assert same("/item/O33883/the-heneage-jewel-locket-hilliard-nicholas/")
    assert not same("/item/O33883/the-becket-casket-casket-unknown/")
    assert not same("/person/O33883/the-heneage-jewel-locket/") and not same("/item/O33883/more/the-heneage-jewel-locket/")
    assert not _path_matches(learned, "https://x.test/item/O33883/the-heneage-jewel-locket/", {"thing": "Heneage Jewel"})  # not chosen by name


def test_a_repeat_does_not_take_the_first_of_several_lines_of_one_shape(tmp_path, shop, page):
    """Set 22: "7 Game Series {answer}" fitted a dozen rows, and the exact repeat gave the winner of another year."""
    row = lambda year, won, lost: f"<tr><td>{year} World Series<br>7 Game Series</td><td>{won}<br>[2 - 1 in Series Play]</td><td>4</td><td>{lost}</td></tr>"  # noqa: E731
    page("/series", "<table>" + row(1979, "Pittsburgh Pirates", "Baltimore Orioles") + row(1986, "New York Mets", "Boston Red Sox")
         + row(1987, "Minnesota Twins", "St. Louis Cardinals") + "</table>")
    _asks(tmp_path, shop, [{"done": True, "answer": "New York Mets", "evidence": "7 Game Series New York Mets", "params": {"year": "1986"}},
                           {"done": True, "answer": "Minnesota Twins", "evidence": "7 Game Series Minnesota Twins"}],
          "/series", "tell me which team won the {0} World Series", [(["1986"], "New York Mets", 1), (["1986"], "New York Mets", 0), (["1987"], "Minnesota Twins", 1)])


def test_a_link_known_by_its_address_is_followed_from_a_closed_menu(tmp_path, shop, page):
    """Set 22: the tile that said "Tiger" was found by /tiger-shark/. For the next shark only the closed menu had such a link."""
    page("/sharks", """<nav style="display:none"><a href="/tiger-shark">Tiger Shark</a><a href="/nurse-shark">Nurse Shark</a></nav>
        <a href="/tiger-shark">Tiger</a> <a href="/lemon-shark">Lemon</a>""")
    for n, s in (("tiger", "Near Threatened"), ("lemon", "Vulnerable"), ("nurse", "Endangered")):
        page(f"/{n}-shark", f"<h2>{n.title()} Shark</h2><p>IUCN status: {s}</p>")
    _asks(tmp_path, shop, [{"steps": [("click", ("link", "Tiger"), "")], "last": True, "params": {"shark": "Tiger Shark"}},
                           {"read": {"answer": "Near Threatened", "evidence": "IUCN status: Near Threatened"}}],
          "/sharks", "open the page of the {0} and tell me its IUCN status",
          [(["Tiger Shark"], "Near Threatened", 2), (["Lemon Shark"], "Vulnerable", 0), (["Nurse Shark"], "Endangered", 0)])


def test_an_answer_is_known_by_the_line_that_says_it_and_not_by_one_that_happens_to_hold_it(tmp_path, shop, page):
    page("/verbs", """<label>Verb <input id=v></label><button onclick="go()">Find</button><div id=o></div><script>
      const all = {forgive: ['forgave', 'He touched lepers, forgave sinners.'], teach: ['taught', 'Subjects taught there include astronomy.'], steal: ['stole', 'Nobody stole it.']};
      function go(){ const [p, say] = all[v.value]; o.innerHTML = `<h2>What is the past tense of ${v.value}?</h2><p>The past tense of ${v.value} is <b>${p}</b>.</p><p>${say}</p><p>More: ${p} away</p>`; }</script>""")
    _asks(tmp_path, shop, [{"steps": [("fill", ("textbox", "Verb"), "forgive"), ("click", ("button", "Find"), "")], "last": True, "params": {"verb": "forgive"}},
                           {"read": {"answer": "forgave", "evidence": "He touched lepers, forgave sinners."}}],
          "/verbs", "look up the verb {0} and tell me its past tense", [(["forgive"], "forgave", 2), (["forgive"], "forgave", 0), (["teach"], "taught", 0), (["steal"], "stole", 0)])


def test_which_line_tells_the_answer():
    text = "The past tense of forgive is forgave.\nWhat is the present tense of forgave?\nHe forgave us.\nThe past participle of forgive is forgiven.\nprice list\nShe paid $5 there"
    say = lambda a, e, task="its past tense for forgive", **p: telling_line(a, e, text, task, p or {"verb": "forgive"})  # noqa: E731
    assert say("forgave", "He forgave us.") == "The past tense of forgive is forgave."
    assert say("forgave", "The past tense of forgive is forgave.") == "The past tense of forgive is forgave."
    assert say("$5", "She paid $5 there") == "She paid $5 there"  # nothing says it better
    assert telling_line("forgave", "He forgave us.", text, "its past tense", {}) == "He forgave us."  # no line names what was asked about


def test_the_go_button_beside_a_chosen_list_only_opens_the_rows(tmp_path, shop, page):
    page("/lights", "<form action=/lights-in><select name=state aria-label=State><option>Pick<option value=or>Oregon<option value=wa>Washington"
                    "</select><button>Go</button></form>")
    row = lambda n, town: f"<p><a href='#'><b>{n}</b><br><span>{town}</span></a></p>"  # noqa: E731
    page("/lights-in", "<div id=or hidden>" + row("Heceta Head", "Florence, OR") + row("Cape Blanco", "Port Orford, OR") + "</div><div id=wa hidden>"
         + row("Lime Kiln", "Friday Harbor, WA") + "</div><script>document.getElementById(location.search.slice(7)).hidden=false</script>")
    _asks(tmp_path, shop, [{"steps": [("choose", ("combobox", "State"), "Oregon"), ("click", ("button", "Go"), "")], "last": True,
                            "params": {"state": "Oregon", "light": "Heceta Head"}},
                           {"read": {"answer": "Florence, OR", "evidence": "Florence, OR"}}, {"impossible": "not in the list"}],
          "/lights", "choose {0} in the list of states, press Go and tell me the town of the {1} lighthouse",
          [(["Oregon", "Heceta Head"], "Florence, OR", 2), (["Oregon", "Cape Blanco"], "Port Orford, OR", 0),
           (["Washington", "Lime Kiln"], "Friday Harbor, WA", 0), (["Oregon", "Lime Kiln"], None, 1)])


def test_a_button_that_does_something_is_not_a_go_button():
    def acts(name, **more):
        step = {"verb": "click", "target": {"role": "button", "name": name}, "after": {"url": "https://x.test/list"}, **more}
        return "thing" in acting_params({"steps": [{"verb": "choose", "value": "{size}"}, step], "answer": {"kind": "literal", "beside": {"param": "thing"}}})
    assert all(map(acts, ("Go", "Search", "Show results", "View all", "Apply filters", "GO »")))
    assert not any(map(acts, ("Add", "Add to cart", "Go to checkout", "View cart", "Show interest", "Submit", "Search and book")))
    assert not acts("Go", sends=True)


class Picker(Router):
    """A Router that also answers which of a few links is meant: the one whose name starts so ("" for none of them)."""

    def __init__(self, turns, picks, routes=()):
        super().__init__(turns, routes)
        self.picks, self.choices = list(picks), []

    def __call__(self, **kw):
        if kw.get("tag") != "act_pick":
            return super().__call__(**kw)
        self.choices = json.loads(kw["messages"][-1]["content"])["choices"]
        name, near = (*self.picks.pop(0).split(" @ "), "")[:2]
        el = next((c["el"] for c in self.choices if name and c["name"].startswith(name) and near in c["near"]), -1)
        return {"json": {"el": el}, "text": "", "usd": 0.001, "attempts": 1}


def _laptops(page):
    names = {"kb": "Logi Combo - Black (MK270)", "t4": "Lenovo T460S Ultra Thin 14 inch", "t5": "Lenovo T560 Laptop", "ph": "Fone 15 Pro", "px": "Fone 15 Pro Max"}
    page("/lap", "".join(f"<h3><a href='/lap-{k}'>{n}</a></h3>" for k, n in names.items()))
    for i, (k, n) in enumerate(names.items()):
        page(f"/lap-{k}", f"<h2>{n}</h2><a href='/bag-{k}'>Add to bag</a>")
        page(f"/bag-{k}", f"<h2>Your bag</h2><p>{n}</p><p>Grand total: ${31 + i}.00</p>")


def test_one_question_when_a_name_is_not_certain_and_none_the_next_time(tmp_path, shop, page):
    _laptops(page)
    actor = Picker([{"steps": [("click", ("link", "Logi Combo - Black (MK270)"), "")], "params": {"product": "Logi Combo"}},
                    {"steps": [("click", ("link", "Add to bag"), "")], "expect": "Grand total: {answer}", "answer": "$31.00"},
                    {"impossible": "no such phone"}], ["Lenovo T460S", ""])
    eng = _eng(tmp_path, actor)
    ask = lambda n: eng.act(f"On {shop.url}/lap put the {n} in the bag and tell me the grand total", f"{shop.url}/lap", commit_approved=True, fallback=False)  # noqa: E731
    for n, total, calls in (("Logi Combo", "$31.00", 2), ("Lenovo T460S", "$32.00", 1), ("Lenovo T460S", "$32.00", 0)):
        r = ask(n)
        assert r.answer == total and r.model_calls == calls, (n, r.answer, r.metadata)
    assert {c["name"] for c in actor.choices} == {"Lenovo T460S Ultra Thin 14 inch", "Lenovo T560 Laptop"}  # only those that could be it
    assert not ask("Fone 15").ok  # neither the Pro nor the Pro Max: nothing is clicked for it
    eng.close()


def test_two_of_one_name_are_told_apart_by_what_stands_beside_them(tmp_path, shop, page):
    page("/firms", "".join(f"<div><h3><a href='/firm/{i}'>{n}</a></h3><p>{w}</p></div>" for i, n, w in (
        (11, "ACME PLC", "Company 11, Leeds"), (22, "BOLT PLC", "Registration refused"), (23, "BOLT PLC", "Company 23, York"))))
    for i, y in ((11, 1985), (22, 1931), (23, 1992)):
        page(f"/firm/{i}", f"<h2>Company {i}</h2><p>Incorporated on {y}</p>")
    actor = Picker([{"steps": [("click", ("link", "ACME PLC"), "")], "expect": "Incorporated on {answer}", "answer": "1985", "params": {"firm": "ACME PLC"}}],
                   ["BOLT PLC @ York"])
    eng = _eng(tmp_path, actor)
    for n, y, calls in (("ACME PLC", "1985", 1), ("BOLT PLC", "1992", 1), ("BOLT PLC", "1992", 0)):
        r = eng.act(f"On {shop.url}/firms open {n} and tell me the year it was incorporated", f"{shop.url}/firms", commit_approved=True, fallback=False)
        assert r.answer == y and r.model_calls == calls, (n, r.answer, r.metadata)
    eng.close()


def test_a_total_is_known_by_its_label_and_not_by_the_line_of_one_product(tmp_path, shop, page):
    page("/pans", "<a href='/pan-a'>Wok</a> <a href='/pan-b'>Pot</a>")
    for k, line, total in (("a", "Wok - Black (MK270)", "$33.00"), ("b", "Pot, steel, 3 litres", "$41.00")):
        page(f"/pan-{k}", f"<table><tr><td>{line}</td><td>{total}</td></tr></table><p>Total products</p><p>{total}</p><p>Grand Total</p><p>{total}</p>")
    _asks(tmp_path, shop, [{"steps": [("click", ("link", "Wok"), "")], "last": True, "params": {"pan": "Wok"}},
                           {"read": {"answer": "$33.00", "evidence": "Wok - Black (MK270) $33.00"}}],
          "/pans", "open the {0} and tell me the grand total", [(["Wok"], "$33.00", 2), (["Pot"], "$41.00", 0)])


def test_an_agent_clicks_the_one_link_and_the_saved_route_does_the_rest(tmp_path, shop, page):
    from compass.act_agent import AgentActions
    _laptops(page)
    acts = AgentActions(_eng(tmp_path, Actor([])))
    say, url = f"On {shop.url}/lap put the {{}} in the bag and tell me the grand total", f"{shop.url}/lap"

    def click(got, name, **more):
        el = next(int(x.split("]")[0].strip(" [")) for x in got["page"].split("\n") if x.strip().startswith("[") and f'"{name}' in x)
        return acts.step(got["session_id"], [{"verb": "click", "el": el, "value": ""}], **more)
    got = click(click(acts.start(say.format("Logi Combo"), url), "Logi Combo"), "Add to bag")
    assert acts.done(got["session_id"], "$31.00", "Grand total: $31.00", [{"name": "product", "value": "Logi Combo"}])["learned"]
    asked = acts.start(say.format("Lenovo T460S"), url)
    assert asked["status"] == "driving" and "resume=true" in asked["hint"], asked
    asked = acts.step(asked["session_id"], [])  # only looks
    done = click(asked, "Lenovo T460S", resume=True)
    assert done["status"] == "verified" and done["answer"] == "$32.00" and not acts._sessions, {k: v for k, v in done.items() if k != "page"}
    again = acts.start(say.format("Lenovo T460S"), url)
    assert again["status"] == "verified" and again["answer"] == "$32.00" and again["elapsed_s"] > 0.2
    # clicked without resume: the client goes on by itself, and a late resume does nothing
    other = click(acts.start(say.format("Fone 15"), url), "Fone 15 Pro")
    late = click(other, "Add to bag", resume=True)
    assert late["status"] == "driving" and "nothing to resume" in late["note"] and "Grand total: $34.00" in late["page"], late
    acts.close(late["session_id"])
    acts.eng.close()


def test_a_row_is_known_by_a_label_that_only_holds_the_value(tmp_path, shop, page):
    def row(y, won, lost, right=False):
        cells = [f"<td class=team><strong>{won}</strong><br>[2 - 1 in Series Play]</td>", f"<td class=team>{lost}</td>"]
        return f"<tr><td><a href='/s{y}'>{y} World Series</a><br>7 Game Series</td>{''.join(cells[::-1] if right else cells)}</tr>"
    page("/cups-won", "<a href='/series'>World Series</a>")
    page("/series", "<h1>Winners since 1903</h1><table><tr><td>Series<td>National League<td>American League</tr>" + row(1969, "New York Mets", "Orioles") + row(1979, "Pittsburgh Pirates", "Orioles")
         + row(1986, "New York Mets", "Boston Red Sox") + row(1987, "Minnesota Twins", "St. Louis Cardinals", right=True) + "</table><p>Attendance of the 1994 season</p>")
    _asks(tmp_path, shop, [{"steps": [("click", ("link", "World Series"), "")], "last": True, "params": {"year": "1986"}},
                           {"read": {"answer": "New York Mets", "evidence": "7 Game Series New York Mets"}}, {"impossible": "no series that year"}],
          "/cups-won", "open the World Series page and tell me which team won the {0} World Series",
          [(["1986"], "New York Mets", 2), (["1979"], "Pittsburgh Pirates", 0), (["1987"], "Minnesota Twins", 0), (["1969"], "New York Mets", 0), (["1994"], None, 1)])


@pytest.mark.parametrize("heads, calls", [(("National League", "American League"), 3), (("Winning team", "Losing team"), 0)])
def test_one_of_several_cells_alike_is_learned_only_under_a_heading_that_is_asked_for(tmp_path, shop, page, heads, calls):
    row = lambda y, a, b: f"<tr><td>{y} World Series</td><td>{a}</td><td>{b}</td></tr>"  # noqa: E731
    page("/cups-won", "<a href='/series'>World Series</a>")
    page("/series", f"<h1>Results</h1><table><tr><th>Series<th>{heads[0]}<th>{heads[1]}</tr>" + row(1986, "Mets", "Red Sox") + row(1987, "Twins", "Cardinals") + "</table>")
    _asks(tmp_path, shop, [{"steps": [("click", ("link", "World Series"), "")], "last": True, "params": {"year": "1986"}},
                           {"read": {"answer": "Mets", "evidence": "1986 World Series Mets Red Sox"}},
                           {"steps": [("click", ("link", "World Series"), "")], "last": True, "params": {"year": "1987"}}, {"read": {"answer": "Twins", "evidence": "1987 World Series Twins Cardinals"}}],
          "/cups-won", "open the World Series page and tell me the winning team of the {0} World Series", [(["1986"], "Mets", 2), (["1987"], "Twins", calls)])


def test_a_count_in_the_margin_is_not_the_answer_for_another_thing(tmp_path, shop, page):  # noqa: F811
    page("/pk", """<input id=q aria-label=Search><button onclick="go()">Find</button><div id=out></div><script>const card = (n, l) =>
      `<li><h3><a href=/x>${n}</a></h3><ul><li>Name: ${n}</li><li>License: <code>${l}</code></li></ul></li>`;
      const all = {jq: [['jq', 'MIT'], ['jql', 'MIT']], tmux: [['tmux', 'BSD'], ['tmuxp', 'MIT'], ['tmuxai', 'MIT']]};
      function go(){ out.innerHTML = '<h4>Licenses</h4><p>MIT</p><p>2</p><ul>' + all[q.value].map(x => card(...x)).join('') + '</ul>'; }</script>""")
    find = [("fill", ("textbox", "Search"), "jq"), ("click", ("button", "Find"), "")]
    _asks(tmp_path, shop, [{"steps": find, "last": True, "params": {"name": "jq"}}, {"read": {"answer": "MIT", "evidence": "MIT"}},
                           {"read": {"answer": "BSD", "evidence": "License: BSD"}}],
          "/pk", "search for {0} and tell me the license of the package called exactly {0}", [(["jq"], "MIT", 2), (["tmux"], "BSD", 0)])


def test_the_heading_before_a_name_in_some_code():
    text = "409 CONFLICT\nThe request could not be completed due to a conflict with the state.\n.NET HTTP Status Enum HttpStatusCode.Conflict\nGo http.StatusConflict"
    task, code = "open the page for the status code 409 and tell me the name of that status", ".NET HTTP Status Enum HttpStatusCode.Conflict"
    assert telling_line("Conflict", code, text, task, {"code": "409"}) == "409 CONFLICT"
    assert telling_line("Conflict", code, text.replace("409", "410"), task, {"code": "409"}) == code


def test_a_line_that_was_there_before_the_typing_is_no_answer_for_other_values(tmp_path, shop, page):  # noqa: F811
    page("/lcm", "<input aria-label=Numbers oninput=\"o.textContent='Typing'\"><p id=o>Ready</p><p>Example: the LCM of 24 and 36?</p>")
    turn = lambda a, b: [{"steps": [("fill", ("textbox", "Numbers"), f"{a}, {b}")], "params": {"a": a, "b": b}},  # noqa: E731
                         {"done": True, "answer": "36", "evidence": "Example: the LCM of 24 and 36?", "params": {"a": a, "b": b}}]
    eng = _eng(tmp_path, Actor([*turn("12", "18"), {"steps": [], "impossible": "no result"}]))
    ask = lambda a, b: eng.act(f"On {shop.url}/lcm work out the LCM of {a} and {b}", f"{shop.url}/lcm", fallback=False)  # noqa: E731
    assert ask("12", "18").answer == "36"
    assert ask("21", "35").answer is None
    eng.close()


@pytest.mark.parametrize("task, params, said", [
    ("find jq and open the package called jq", {"p": "jq"}, "find {p} and open the package called {p}"),
    ("choose IN in the list and look IN up", {"c": "IN"}, "choose IN in the list and look IN up"),
    ("show 3 things on page 3", {"n": "3"}, "show 3 things on page 3"),
])
def test_a_two_letter_name_is_a_gap_each_time_it_is_said(task, params, said):
    assert _short_gaps(task, params) == said
