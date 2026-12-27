"""One task for many things: the first finds the way, the others go it side by side with no model; nothing is ever sent."""
from __future__ import annotations

from contextlib import closing

import pytest

from compass import cli
from compass.act_agent import same_for
from compass.act_runner import ActionRunner
from compass.each import tasks_for
from tests.test_compass_actions import Actor, _eng, _mcp_call
from tests.test_compass_replay_waits import site  # noqa: F401
from tests.test_compass_several import _go, page, shop  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore")
PRICES = {"Kettle": "$31.00", "Toaster": "$22.50", "Blue Lamp": "$9.99", "Mixer": "$60.00"}
SAY = "open the page of {product} and tell me its price"


def test_a_cold_batch_learns_normally_and_reads_the_same_live_page(tmp_path, site):  # noqa: F811
    price = "$42"
    srv = site(lambda *_: f"<h1>Fares</h1><p>Rome: $11</p><p>New York: {price}</p><p>Paris: $17</p>")
    task = "How much  does a ticket to {city} cost?"
    actor = Actor([{"done": True, "answer": "$11", "evidence": "Rome: $11", "params": {"city": "Rome"}}])
    with closing(_eng(tmp_path, actor)) as eng:
        got = eng.act_each(task, ["Rome", "New York", "Paris"], srv.url + "/")
        assert [r.answer for r in got] == ["$11", "$42", "$17"]
        assert got[0].learned and got[0].model_calls == 1
        assert all(r.metadata.get("shared_page") and r.evidence and not r.model_calls for r in got[1:])
        assert srv.log.count(("GET", "/")) == 1
        price = "$48"
        again = eng.act_each(task, ["New York", "Rome"], srv.url + "/", saved_only=True)
        assert [r.answer for r in again] == ["$48", "$11"]
        assert all(r.ok and not r.model_calls for r in again)


def test_missing_sibling_runs_normally_without_losing_the_other_reads(tmp_path, site):  # noqa: F811
    srv = site(lambda *_: "<h1>Fares</h1><p>Rome: $11</p><p>Paris: $17</p>")
    actor = Actor([{"done": True, "answer": "$11", "evidence": "Rome: $11", "params": {"city": "Rome"}},
                   {"impossible": "not listed"}])
    with closing(_eng(tmp_path, actor)) as eng:
        first, missing, last = eng.act_each("What is the fare for {city}?", ["Rome", "Lima", "Paris"], srv.url + "/")
        assert first.learned and not missing.ok and not missing.metadata.get("shared_page")
        assert last.answer == "$17" and last.metadata.get("shared_page")
        assert srv.log.count(("GET", "/")) == 2


def test_exact_repeats_still_follow_the_named_row(tmp_path, site):  # noqa: F811
    sites = {"North Yard": ("Blue", 27), "West Mill": ("Red", 33), "East Depot": ("Orange", 94)}

    def capacities(*_):
        return "<table><tr><th>Site</th><th>Area</th><th>Capacity</th></tr>" + "".join(
            f"<tr><td><div>{name}</div></td><td>Zone {zone}</td><td>{n}</td></tr>"
            for name, (zone, n) in sites.items()) + "</table>"

    url = site(capacities).url + "/"
    task = "How much capacity does {site} have? Just the number."
    actor = Actor([{"done": True, "answer": "27", "evidence": "Zone Blue 27", "params": {"site": "North Yard"}}])
    with closing(_eng(tmp_path, actor)) as eng:
        assert [r.answer for r in eng.act_each(task, sites, url)] == ["27", "33", "94"]
        sites["West Mill"] = ("Red", 38)
        sites["North Yard"] = sites.pop("North Yard")
        again = eng.act_each(task, sites, url, at_once=2)
        assert [r.answer for r in again] == ["38", "94", "27"]
        assert all(r.source == "action_exact_replay" and r.evidence and not r.model_calls for r in again)
        assert all(name in r.evidence[0].snippet and r.answer in r.evidence[0].snippet for name, r in zip(sites, again))
        del sites["West Mill"]
        missing, other = eng.act_each(task, ["West Mill", "East Depot"], url, saved_only=True)
        assert not missing.ok and other.answer == "94" and not (missing.model_calls or other.model_calls)


def test_named_cell_keeps_the_full_line_as_proof_when_the_seed_is_elsewhere(tmp_path, site):  # noqa: F811
    def schedule(*_):
        return "<table><thead><tr><th>Service</th><th>Platform</th><th>Arrival</th></tr></thead><tbody>" + "".join(
            f"<tr><td><a href='#'>{route}</a></td><td>West Hall</td><td>{time}</td></tr>"
            for route, time in [("Pine Local", "10:45"), ("Pine Express", "10:45"), ("Elm Local", "14:15"),
                                ("Elm Express", "14:15")]) + "</tbody></table>"

    url = site(schedule).url + "/"
    task = "What time does {service} arrive?"
    actor = Actor([{"done": True, "answer": "10:45", "evidence": "Pine Express West Hall 10:45",
                    "params": {"service": "Pine Express"}}])
    with closing(_eng(tmp_path, actor)) as eng:
        seed, other = eng.act_each(task, ["Pine Express", "Elm Express"], url)
        assert seed.learned and other.answer == "14:15" and not other.model_calls
        assert "Elm Express" in other.evidence[0].snippet


def test_named_column_does_not_absorb_a_new_note_or_follow_a_moved_header(tmp_path, site):  # noqa: F811
    headers = ["Product", "Region", "Weight", "Note"]

    def products(*_):
        return "<table><tr>" + "".join(f"<th>{h}</th>" for h in headers) + "</tr>" + (
            "<tr><td>Oak</td><td>North</td><td>10 kg</td><td></td></tr>"
            "<tr><td>Maple</td><td>North</td><td>14 kg</td><td>Free delivery</td></tr></table>")

    url = site(products).url + "/"
    task = "What weight is listed for {product}?"
    actor = Actor([{"done": True, "answer": "10 kg", "evidence": "Oak North 10 kg", "params": {"product": "Oak"}}])
    with closing(_eng(tmp_path, actor)) as eng:
        first, second = eng.act_each(task, ["Oak", "Maple"], url)
        assert first.learned and second.answer == "14 kg" and not second.model_calls
        again, = eng.act_each(task, ["Maple"], url, saved_only=True)
        assert again.answer == "14 kg" and "Maple" in again.evidence[0].snippet
        headers[2:] = ["Note", "Weight"]
        moved, = eng.act_each(task, ["Maple"], url, saved_only=True)
        assert not moved.ok


def test_row_labels_distinguished_by_case_never_bind_to_a_sibling_position(tmp_path, site):  # noqa: F811
    stock = [("West Tray", "west_tray"), ("West TRAY", "bulk_west"), ("East Tray", "single_east"), ("East TRAY", "bulk_east")]

    def products(*_):
        return "<table><thead><tr><th>ID</th><th>Package</th><th>SKU</th></tr></thead><tbody>" + "".join(
            f"<tr><td>{i}</td><td>{name}</td><td><code>{sku}</code></td></tr>"
            for i, (name, sku) in enumerate(stock)) + "</tbody></table>"

    url = site(products).url + "/"
    task = "What SKU is listed for {package}?"
    actor = Actor([{"done": True, "answer": "west_tray", "evidence": "0 West Tray west_tray",
                    "params": {"package": "West Tray"}}])
    with closing(_eng(tmp_path, actor)) as eng:
        # Each batch deduplicates its inputs case-insensitively.
        got = eng.act_each(task, ["West Tray", "East Tray"], url)
        got += eng.act_each(task, ["West TRAY", "East TRAY"], url, saved_only=True)
        assert [r.answer for r in got] == ["west_tray", "single_east", "bulk_west", "bulk_east"]
        assert sum(r.model_calls for r in got) == 1
        stock.reverse()
        stock.remove(("West Tray", "west_tray"))
        stock.append(("East TRAY", "discontinued"))
        missing, ambiguous = eng.act_each(task, ["West Tray", "East TRAY"], url, saved_only=True)
        moved, = eng.act_each(task, ["East Tray"], url, saved_only=True)
        assert not missing.ok and not ambiguous.ok
        assert moved.answer == "single_east" and "East Tray" in moved.evidence[0].snippet


def test_same_value_in_other_rows_does_not_disqualify_a_named_cell(tmp_path, site):  # noqa: F811
    stock = [("Red Widget", "17"), ("Blue Widget", "29"), ("Green Widget", "29")]

    def products(*_):
        return "<table><tr><th>Product</th><th>Stock</th><th>Depot</th></tr>" + "".join(
            f"<tr><td><a href='#'>{name}</a></td><td>{n}</td><td>Central</td></tr>" for name, n in stock) + "</table>"

    url = site(products).url + "/"
    task = "How many units of {product} are in stock?"
    actor = Actor([{"done": True, "answer": "17", "evidence": "Red Widget 17 Central", "params": {"product": "Red Widget"}}])
    with closing(_eng(tmp_path, actor)) as eng:
        first, second = eng.act_each(task, ["Red Widget", "Blue Widget"], url)
        assert first.learned and second.answer == "29" and not second.model_calls
        assert "Blue Widget" in second.evidence[0].snippet
        stock.append(("Green Widget", "38"))
        ambiguous, = eng.act_each(task, ["Green Widget"], url, saved_only=True)
        assert not ambiguous.ok


def test_warm_workers_read_queued_items_from_fresh_tabs(tmp_path, site):  # noqa: F811
    cities = ["Rome", "Madrid", "Paris", "New York", "Sydney", "London", "Berlin", "Oslo"]
    fares = {city: f"${i}" for i, city in enumerate(cities, 11)}
    srv = site(lambda *_: "<h1>Fares</h1>" + "".join(f"<p>{c}: {v}</p>" for c, v in fares.items()))
    task = "What is the fare for {city}?"
    actor = Actor([{"done": True, "answer": "$11", "evidence": "Rome: $11", "params": {"city": "Rome"}}])
    with closing(_eng(tmp_path, actor)) as eng:
        first = eng.act_each(task, cities, srv.url + "/")
        assert all(r.ok for r in first)
        srv.log.clear()
        fares["London"] = "$88"
        got = eng.act_each(task, cities[::-1], srv.url + "/", at_once=2, learn=False)
        assert [(r.metadata["thing"], r.answer) for r in got] == [(city, fares[city]) for city in reversed(cities)]
        assert all(r.evidence and r.source == "action_exact_replay" and not r.model_calls for r in got)
        assert sum(bool(r.metadata.get("shared_page")) for r in got) == len(cities) - 2
        assert srv.log.count(("GET", "/")) == 2


def test_warm_worker_returns_claimed_item_on_callback_error(tmp_path, site, monkeypatch):  # noqa: F811
    attempts = []

    def fail(*args, **kw):
        attempts.append(args[3])
        raise RuntimeError("sibling failed")

    cities = ["Rome", "Paris", "Oslo", "Dublin", "Lima"]
    srv = site(lambda *_: "<h1>Fares</h1>" + "".join(f"<p>{c}: ${i}</p>" for i, c in enumerate(cities, 11)))
    actor = Actor([{"done": True, "answer": "$11", "evidence": "Rome: $11", "params": {"city": "Rome"}}])
    with closing(_eng(tmp_path, actor)) as eng:
        task = "What is the fare for {city}?"
        assert eng.act_each(task, cities[:1], srv.url + "/")[0].learned
        monkeypatch.setattr(ActionRunner, "read_sibling", fail)
        got = eng.act_each(task, cities, srv.url + "/", at_once=2)
        assert [r.answer for r in got] == ["$11", "$12", "$13", "$14", "$15"]
        assert len(attempts) == len(set(attempts))
        assert any(r.metadata["trace"].get("shared_page_error") == "RuntimeError" for r in got)
        assert not any(r.model_calls for r in got)


def test_batch_error_is_traced_without_disclosing_page_data(tmp_path, site, monkeypatch):  # noqa: F811
    def fail(*args):
        raise RuntimeError("private page data")

    monkeypatch.setattr(ActionRunner, "read_sibling", fail)
    srv = site(lambda *_: "<h1>Fares</h1><p>Rome: $11</p><p>Paris: $17</p>")
    actor = Actor([{"done": True, "answer": "$11", "evidence": "Rome: $11", "params": {"city": "Rome"}}])
    with closing(_eng(tmp_path, actor)) as eng:
        first, second = eng.act_each("What is the fare for {city}?", ["Rome", "Paris"], srv.url + "/")
        assert first.learned and second.answer == "$17" and not second.model_calls
        assert first.metadata["trace"]["shared_page_error"] == "RuntimeError"
        assert "private page data" not in str(first.to_dict())
        assert srv.log.count(("GET", "/")) == 2


def test_a_table_is_not_self_verifying(tmp_path, site):  # noqa: F811
    srv = site(lambda *_: "<h1>Archive</h1><table><tr><th>City</th><th>Fare</th></tr>"
                          "<tr><td>Rome</td><td>$11</td></tr><tr><td>Paris</td><td>$17</td></tr></table>")
    with closing(_eng(tmp_path, Actor([{"impossible": "archived"}] * 2))) as eng:
        got = eng.act_each("What is the fare for {city}?", ["Rome", "Paris"], srv.url + "/")
        assert all(not r.ok and r.model_calls == 1 for r in got)


def test_a_changed_seed_document_is_not_shared(tmp_path, site):  # noqa: F811
    def page_at(path, *_):
        return ("<h1>Fares</h1><p>Rome: $11</p><p id=other>Paris: $10</p>"
                "<script>setTimeout(()=>other.textContent='Paris: $31',500)</script>")
    srv = site(page_at)
    actor = Actor([{"done": True, "answer": "$11", "evidence": "Rome: $11", "params": {"city": "Rome"}}])
    with closing(_eng(tmp_path, actor)) as eng:
        first, second = eng.act_each("What is the fare for {city}?", ["Rome", "Paris"], srv.url + "/")
        assert first.learned and not second.metadata.get("shared_page")
        assert second.answer == "$31"
        assert srv.log.count(("GET", "/")) == 2


@pytest.fixture
def goods(page):  # noqa: F811
    page("/goods", "<h1>Goods</h1>" + "".join(f"<p><a href='/g/{k.replace(' ', '-')}'>{k}</a></p>" for k in PRICES))
    for k, v in PRICES.items():
        page(f"/g/{k.replace(' ', '-')}", f"<h1>{k}</h1><p>Price: {v}</p><form method=post action=/buy><button>Buy now</button></form>")


def first(name="Kettle", **more):
    return [{"steps": [("click", ("link", name), "")], "last": True}, {"done": True, "answer": PRICES[name], "evidence": f"Price: {PRICES[name]}", **more}]


def test_the_first_finds_the_way_for_the_others(tmp_path, shop, goods):  # noqa: F811
    eng = _eng(tmp_path, Actor(first()))  # the model does not say that the product is a value: the caller did
    got = eng.act_each(f"On {shop.url}/goods {SAY}", [*PRICES, "kettle"], f"{shop.url}/goods")
    assert [(r.metadata["thing"], r.answer) for r in got] == list(PRICES.items())  # once each, in order
    assert got[0].model_calls and not any(r.model_calls for r in got[1:])
    eng.close()


def test_one_that_is_not_there_does_not_stop_the_others(tmp_path, shop, goods):  # noqa: F811
    eng = _eng(tmp_path, Actor(first()))
    assert eng.act_each(SAY, ["Kettle"], f"{shop.url}/goods")[0].ok
    got = eng.act_each(SAY, ["Toaster", "Wardrobe", "Mixer"], f"{shop.url}/goods", saved_only=True)
    assert [r.answer for r in got] == ["$22.50", None, "$60.00"] and sum(r.model_calls for r in got) == 0
    assert "saved route" in got[1].reason
    late = eng.act_each(SAY, ["Toaster", "Mixer"], f"{shop.url}/goods", saved_only=True, total_s=1)
    assert [r.status for r in late] == ["skipped", "skipped"]
    eng.close()


def test_nothing_is_sent_for_a_whole_list(tmp_path, shop, goods):  # noqa: F811
    eng = _eng(tmp_path, Actor([{"steps": [("click", ("link", "Kettle"), "")], "last": True}, {"steps": [("click", ("button", "Buy now"), "")]}] * 3))
    got = eng.act_each("open {product} and get one", ["Kettle", "Toaster"], f"{shop.url}/goods")
    assert not any(r.ok for r in got) and all(r.status == "approval_required" for r in got), [(r.status, r.reason) for r in got]
    with pytest.raises(TypeError):
        eng.act_each(SAY, ["Kettle"], f"{shop.url}/goods", commit_approved=True)
    eng.close()


def test_the_tasks_that_are_made():
    got = tasks_for("On https://x.org/s?q={city} find {city}, {country}", "https://x.org/s?q={city}", [{"city": "S\u00e3o Paulo", "country": "Brazil"}])
    assert got[0][2:] == ("On https://x.org/s?q=S%C3%A3o%20Paulo find S\u00e3o Paulo, Brazil", "https://x.org/s?q=S%C3%A3o%20Paulo")
    for task, url, things in (("the price", "", ["a"]), (SAY, "", []), (SAY, "", [""]), (SAY, "https://x.org/{other}", ["a"]), (SAY, "", [{"b": 1}]), (SAY, "", range(201))):
        with pytest.raises(ValueError):
            tasks_for(task, url, things)


def number(text, name):
    line = next(x for x in text.split("\n") if f'"{name}"' in x)
    return int(line[1:line.index("]")])


def test_an_agent_does_one_and_gets_the_rest_in_one_call(tmp_path, shop, goods):  # noqa: F811
    call, store = _mcp_call(tmp_path)
    url, rest = f"{shop.url}/goods", [{"product": k} for k in ("Toaster", "Wardrobe", "Mixer")]
    one = call("act_start", task=SAY, start_url=url, values={"product": "Kettle"}, others=rest, look="price")
    assert one["status"] == "driving" and "3 other(s)" in one["hint"], one
    call("act_step", session_id=one["session_id"], steps=[{"verb": "click", "el": number(one["page"], "Kettle"), "value": ""}])
    out = call("act_done", session_id=one["session_id"], answer="$31.00", evidence="Price: $31.00")
    got = {r["product"]: r for r in out["others"]}
    assert out["answer"] == "$31.00" and got["Toaster"]["answer"] == "$22.50" and got["Mixer"]["answer"] == "$60.00", out
    assert "answer" not in got["Wardrobe"] and got["Wardrobe"]["session_id"], out  # it stays open for the agent to look
    assert call("act_close", session_id=got["Wardrobe"]["session_id"])["closed"]
    again = call("act_start", task=SAY, start_url=url, values={"product": "Mixer"}, others=[{"product": "Kettle"}, {"product": "Blue Lamp"}, {"product": "mixer"}])
    assert again["answer"] == "$60.00" and [r["answer"] for r in again["others"]] == ["$31.00", "$9.99"], again
    store.close()


def test_others_with_a_page_of_their_own(tmp_path, shop, page):  # noqa: F811
    """The address has only the site's own number for each: the page says whose it is."""
    firms = {"00502851": ("Greggs", "1951"), "00445790": ("Tesco", "1947"), "01709784": ("Wetherspoon", "1983")}
    for n, (name, year) in firms.items():
        page(f"/company/{n}", f"<title>{name}</title><h1>{name}</h1><dl><dt>Incorporated in</dt><dd>{year}</dd></dl>")
    call, store = _mcp_call(tmp_path)
    at = lambda n: f"{shop.url}/company/{n}"  # noqa: E731
    say = "tell me when {firm} was incorporated"
    refused = call("act_start", task=say, start_url=f"{shop.url}/firm/greggs-502851", values={"firm": "Greggs"}, others=[{"firm": "Tesco"}])
    assert "its own start_url" in refused["error"], refused
    one = call("act_start", task=say, start_url=at("00502851"), values={"firm": "Greggs"}, look="incorporated",
               others=[{"firm": "Tesco", "start_url": at("00445790")}, {"firm": "Wetherspoon", "start_url": at("00445790")}])
    assert "1951" in one["page"], one
    out = call("act_done", session_id=one["session_id"], answer="1951", evidence="1951")
    tesco, other = out["others"]
    assert tesco["answer"] == "1947" and "answer" not in other, out  # Tesco's page is no answer about Wetherspoon
    assert "1947" in other["not_proven"], other
    later = call("act_start", task="In which year was Wetherspoon incorporated?", start_url=at("01709784"), values={"firm": "Wetherspoon"})
    assert later["answer"] == "1983" or later["status"] == "driving", later
    same = call("act_start", task=say, start_url=at("01709784"), values={"firm": "Wetherspoon"})
    assert same["answer"] == "1983" and same["by"] == "saved route", same
    exact = call("act_start", task=say, start_url=at("00502851"), values={"firm": "Greggs"})
    assert exact["answer"] == "1951" and exact["by"] == "saved route", exact
    store.close()


def test_what_is_refused_of_others():
    first = {"firm": "Greggs", "year": "2020"}
    got = same_for("sales of {firm} in {year}", "https://x.org/s?q=Greggs", first, ["Tesco", {"firm": "Tesco"}, {"year": "2021"}, {"firm": "Boots", "start_url": "https://x.org/b"}])
    assert [(j["task"], j["url"], j["thing"]) for j in got] == [
        ("sales of Tesco in 2020", "https://x.org/s?q=Tesco", {"firm": "Tesco"}), ("sales of Greggs in 2021", "https://x.org/s?q=Greggs", {"year": "2021"}),
        ("sales of Boots in 2020", "https://x.org/b", {"firm": "Boots"})]
    for values, others in (({}, ["Tesco"]), (first, [{"town": "York"}]), (first, ["x"] * 51), ({"firm": "Greggs", "month": "May"}, [{"month": "June"}])):
        with pytest.raises(ValueError):
            same_for("sales of Greggs in 2020", "https://x.org/s", values, others)


def test_the_command_line(tmp_path, shop, goods, capsys):  # noqa: F811
    eng = _eng(tmp_path, Actor(first()))
    eng.act_each(SAY, ["Kettle"], f"{shop.url}/goods")
    db = str(eng.store.path)
    eng.close()
    with pytest.raises(SystemExit) as end:
        cli.main(["act", SAY, "--url", f"{shop.url}/goods", "--each", "Toaster", "--each", "Mixer", "--db", db])
    assert end.value.code == 0 and capsys.readouterr().out == "Toaster\t$22.50\nMixer\t$60.00\n"
    with pytest.raises(SystemExit) as end:
        cli.main(["act", SAY, "--each", "Toaster", "--allow-sends", "--db", db])
    assert end.value.code == 2
