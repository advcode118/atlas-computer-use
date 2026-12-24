"""A saved route is asked for something that only looks like what it was learned with: another currency, another kind of code, a page
the site shows instead, a box that happened to hold the same number. It may say nothing, never another thing's answer."""
from __future__ import annotations

import threading
import time
import types
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, unquote, urlsplit

import pytest

from compass.act_agent import AgentActions
from compass.act_runner import ActionRunner, called_like, straight_there
from compass.fields import in_boxes, makes, month_of, other_make
from tests.test_compass_actions import Actor, _eng

pytestmark = pytest.mark.filterwarnings("ignore")

BOX = "<label>{0} <input type={2} aria-label='{0}' value='{1}'></label>"
DO = "<button onclick=\"const b=[...document.querySelectorAll('input')].map(x=>+x.value);o.textContent={}\">Work out</button><p id=o></p>"
FORM = "<h1>Search</h1><form action=/r><label>Find <input name=q></label><button>Search</button></form>"


def _found(pages):
    """A site with a search box: what it says of each thing, and of one it does not have."""
    def at(path, q):
        return FORM if path == "/" else pages.get(q.get("q", ""), pages.get(None, ""))
    return at


def _yen_of(path, q):
    if path == "/":
        return "<h1>To yen</h1><form action=/r><label>Find <input name=q></label><label>From <select name=c><option>USD<option>EUR</select></label><button>Search</button></form>"
    return f"<h1>Result</h1><p>In yen: {float(q['q']) * {'USD': 150, 'EUR': 170}[q['c']]:.0f}</p>"


def _protein(path, q):
    return ("<h1>Protein</h1><label>Weight <input id=w aria-label=Weight></label><select id=u aria-label=Unit><option>lb<option>kg</select>"
            "<button onclick=\"o.textContent='Protein: '+(w.value*(u.selectedIndex?1.6:0.73)).toFixed(0)\">Work out</button><p id=o></p>")


def _km(path, q):
    return ("<h1>Miles and km</h1><label>Value <input id=a aria-label=Value></label><button onclick=\"o.textContent='Result: '+(a.value*1.609).toFixed(1)\">Miles to km</button>"
            "<button onclick=\"o.textContent='Result: '+(a.value/1.609).toFixed(1)\">Km to miles</button><p id=o></p>")


def _sale_price(path, q):
    return ("<h1>Sale price</h1><label>Price <input id=w aria-label=Price></label><label>Percent off <input id=h aria-label='Percent off'></label>"
            "<button onclick=\"o.textContent='Sale price: $'+(w.value*(1-h.value/100)).toFixed(0)\">Work out</button><p id=o></p>")


def _table(name, heads, cells):
    return f"<h1>{name}</h1><table><tr>" + "".join(f"<th>{x}</th>" for x in heads) + "</tr><tr>" + "".join(f"<td>{x}</td>" for x in cells) + "</tr></table>"


def _items(name, *prices):
    return f"<h1>{name}</h1><ul>" + "".join(f"<li><b>{n}</b> <span>{x}</span></li>" for n, x in zip(("Alpha", "Beta", "Gamma"), prices, strict=True)) + "</ul>"


def _hotel(path, q):
    return "<h1>Hotel</h1>" + "".join(BOX.format(n, v, "number") for n, v in (("Children", 0), ("Adults", 1), ("Rooms", 2))) + DO.format("'Price: '+(b[0]*10+b[1]*50+b[2]*100)")


def _subnet(path, q):
    return "<h1>Subnet</h1>" + "".join(BOX.format(n, "", "text") for n in ("Octet 1", "Octet 2", "Octet 3", "Octet 4", "Prefix")) + DO.format("'Hosts: '+(2**(32-b[4])-2)")


def _yen(path, q):
    return FORM if path == "/" else f"<h1>Result</h1><p>In yen: {float(q['q'].replace(',', '')) * 150:.0f}</p>"


def _papers(path, q):
    said = {"2616": "Fielding", "2119": "Bradner", "793": "Postel"}
    n = path.removeprefix("/doc/")
    if path == "/r":
        n = q["q"].split()[-1]
        return f"<h1>Results</h1><p>{'Result' if n in said else 'No result'} for {q['q']}{'' if n in said else '. Did you mean RFC 2616?'}</p><p>Author: {said.get(n, 'Fielding')}</p>"
    return FORM if path == "/" else f"<h1>Document {n if n in said else 2616}</h1><p>Author: {said.get(n, 'Fielding')}</p>" if n != "404" else None


def _shop(path, q):
    if path == "/":
        return "<h1>Shop</h1><label>Postcode <input id=z aria-label=Postcode></label><button onclick=\"document.cookie='z='+z.value+';path=/'\">Find store</button><a href=/p/kettle>Kettle</a>"
    here, web = {"kettle": (45, 30), "toaster": (70, 50)}[path.removeprefix("/p/")]
    return f"<h1>{path[3:]}</h1><p id=o></p><script>o.textContent='Price: $'+(document.cookie.includes('10001')?{here}:{web})</script>"


def _reviews(path, q):
    cards = {"tea": [("Top rated", 3, 11, "Ada"), ("Best value", 8, 12, "Bob")], "jam": [("Top rated", 9, 21, "Cyd"), ("Best value", 3, 22, "Dan")]}
    if path == "/r":
        return "<h1>Results for " + q["q"] + "</h1>" + "".join(f"<div class=card><h3>{a}</h3><p><a href='/by/{i}'>{n} reviews</a></p></div>" for a, n, i, _ in cards[q["q"]])
    return FORM if path == "/" else next(f"<h1>Reviews</h1><p>First reviewer: {who}</p>" for r in cards.values() for _, _, i, who in r if path == f"/by/{i}")


def _index(path, q):
    if path == "/":
        return "<h1>Index</h1><form action=/r onsubmit=\"m.value=y.value+'01'\"><select id=y aria-label=Year>" + "".join(
            f"<option>{y}" for y in range(1880, 2026)) + "</select><input type=hidden id=m name=year1><button>Search</button></form>"
    year = int(q["year1"][:4])
    return f"<h1>Result</h1><p>Index: {year * 3}</p>" if year >= 1913 else ("/r?year1=191301",)


def _runs_up(path, q):
    if path == "/":
        return FORM
    return (f"<h1>Loan</h1><p>Monthly: <b id=o>$0.00</b></p><script>const to={float(q['q'].replace(',', '')) / 100},t0=Date.now(),f=()=>{{const k=Math.min(1,(Date.now()-t0)/1500);"
            "o.textContent='$'+(to*(1-(1-k)**3)).toFixed(2);if(k<1)requestAnimationFrame(f)};setTimeout(f,100)</script>")


def _few(path, q):
    """A small number that stands still on every step of its way: 9, 10, 11 of 12."""
    return _runs_up(path, q).replace("'$'+(to*(1-(1-k)**3)).toFixed(2)", "Math.floor(100*to*(1-(1-k)**3)+1e-9)+' cars'").replace("$0.00", "0 cars").replace("Monthly", "Needed")


def _rate(path, q):
    return ("<h1>Loan</h1><label>Amount <input id=a aria-label=Amount></label><label>Rate <input id=r aria-label=Rate></label>"
            "<button onclick=\"o.textContent='Interest: '+(a.value*r.value/100).toFixed(1)\">Work out</button><p id=o></p>")


HUTS = {"Dawn Hut": [("Pine Park", "Hawke Bay", 20)], "Crow Hut": [("Pine Park", "Hawke Bay", 7), ("Snow Park", "Alps", 10)], "Fern Hut": [("Snow Park Annex", "Alps", 4)], "Moss Hut": [("Snow Park", "Alps", 6), ("Snow Park", "Coast", 8)]}


def _huts(path, q):
    if path == "/":
        return FORM
    if path == "/r":
        return "<h1>Results</h1>" + "".join(f"<p><a href='/hut/{h}/{p}/{r}'>{h}: {p}, {r} region</a></p>" for h, x in HUTS.items() if q["q"].split()[0] in h or h == "Dawn Hut" for p, r, _ in x)
    _, _, h, p, r = unquote(path).split("/")
    return f"<h1>{h}</h1><p>{p}</p><p>Bunks: {next(n for a, b, n in HUTS[h] if (a, b) == (p, r))}</p>"


def _pays(path, q):
    return ("<h1>Loan calculator</h1><label>Loan <input aria-label=Loan></label><label>Rate <input aria-label=Rate></label><label>Months <input aria-label=Months></label><button onclick=\"const [l,r,m]="
            "[...document.querySelectorAll('input')].map(x=>+x.value.replace(',','')),i=r/1200;o.textContent='Monthly payment: $'+(l*i/(1-(1+i)**-m)).toFixed(2)\">Work out</button><p id=o></p>")


def _late(path, q):
    return ("<h1>Loan</h1>" + BOX.format("Amount", 100, "text") + BOX.format("Years", 10, "text") + "<p id=o>Interest: 50</p><script>const [a,y]=document.querySelectorAll('input'),"
            "f=t=>()=>{const n=a.value*y.value*0.05;setTimeout(()=>o.textContent='Interest: '+n,t)};a.oninput=f(50);y.oninput=f(1200)</script>")


@pytest.fixture
def site():
    up = []

    def start(pages):
        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):  # noqa: N802
                at = urlsplit(self.path)
                got = None if "favicon" in at.path else pages(unquote(at.path), dict(parse_qsl(at.query)))
                if isinstance(got, tuple):
                    self.send_response(302)
                    self.send_header("Location", got[0])
                    return self.end_headers()
                body = f"<!doctype html><meta charset=utf-8><title>Page</title>{got or '<h1>Not found</h1><p>Author: Nobody</p>'}".encode()
                self.send_response(200 if got else 404)
                self.send_header("Content-Type", "text/html")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
        srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        up.append(srv)
        return f"http://127.0.0.1:{srv.server_port}"
    yield start
    for srv in up:
        srv.shutdown()


OCTETS = [("fill", "Octet 1", "192"), ("fill", "Octet 2", "168"), ("fill", "Octet 3", "40"), ("fill", "Octet 4", "0"), ("fill", "Prefix", "26"), ("click", "Work out", "")]
SEARCH = ("click", "Search", "")
# pages, task, first values, the steps, the line that holds the answer, then other values with the answer or None for "say nothing"
CASES = {
    "the same number in two boxes": (_hotel, "Hotel price for {adults} adults and {children} children", {"adults": "2", "children": "2"}, [
        ("fill", "Children", "2"), ("fill", "Adults", "2"), ("click", "Work out", "")], "Price: 320", [({"adults": "2", "children": "3"}, "330"), ({"adults": "4", "children": "1"}, "410")]),
    "a currency": (_yen, "Convert {amount} to yen", {"amount": "$250"}, [("fill", "Find", "250"), SEARCH], "In yen: 37500", [
        ({"amount": "$300"}, "45000"), ({"amount": "300"}, "45000"), ({"amount": "€300"}, None), ({"amount": "£300"}, None), ({"amount": "$700k"}, None)]),
    "letters before a number": (_papers, "Find the author of {doc}", {"doc": "RFC 2119"}, [("goto", "", "/doc/2119")], "Author: Bradner", [
        ({"doc": "RFC 793"}, "Postel"), ({"doc": "BCP 793"}, None), ({"doc": "RFC 9999"}, None), ({"doc": "RFC 404"}, None)]),
    "did you mean": (_papers, "Find the author of {doc}", {"doc": "RFC 2119"}, [("fill", "Find", "RFC 2119"), SEARCH], "Author: Bradner", [({"doc": "RFC 793"}, "Postel"), ({"doc": "RFC 9999"}, None)]),
    "a click that only set something": (_shop, "Price of the {thing} at the store near 10001", {"thing": "kettle"}, [
        ("fill", "Postcode", "10001"), ("click", "Find store", ""), ("goto", "", "/p/kettle")], "Price: $45", [({"thing": "toaster"}, "$70"), ({"thing": "kettle"}, "$45")]),
    "the same link in another card": (_reviews, "Who is the first reviewer of the top rated {thing}?", {"thing": "tea"}, [
        ("fill", "Find", "tea"), SEARCH, ("click", "3 reviews", "")], "First reviewer: Ada", [({"thing": "jam"}, "Cyd")]),
    "a year the site changes": (_index, "What was the index in {year}?", {"year": "1990"}, [("choose", "Year", "1990"), SEARCH], "Index: 5970", [({"year": "2001"}, "6003"), ({"year": "1890"}, None)]),
    "what stands between numbers": (_subnet, "Find the usable hosts of {net}", {"net": "192.168.40.0/26"}, OCTETS, "Hosts: 62", [
        ({"net": "10.0.0.0/24"}, "254"), ({"net": "10.0.0.0-26"}, None), ({"net": "v1.2.3-rc4.20"}, None)]),
    "when and where": (_found({"Ada Lovelace": "<h1>Ada Lovelace</h1><p>Date of birth: 10 December 1815</p><p>Place: London</p>", "Marie Curie": "<h1>Marie Curie</h1><p>Date of birth: 7 November 1867</p><p>Place: Warsaw</p>"}),
        "When was {person} born?", {"person": "Ada Lovelace"}, [("fill", "Find", "Ada Lovelace"), SEARCH], "Date of birth: 10 December 1815", [
            ("Where was {person} born?", {"person": "Marie Curie"}, None), ({"person": "Marie Curie"}, "7 November 1867")]),
    "miles to km and back": (_km, "Convert {a} miles to km", {"a": "50"}, [("fill", "Value", "50"), ("click", "Miles to km", "")], "Result: 80.5", [
        ("Convert {a} km to miles", {"a": "30"}, None), ("How many miles are {a} km?", {"a": "30"}, None), ({"a": "30"}, "48.3")]),
    "another unit": (_protein, "How much protein does a {weight} person need?", {"weight": "180 lb"}, [("fill", "Weight", "180"), ("click", "Work out", "")], "Protein: 131", [
        ({"weight": "100 kg"}, None), ({"weight": "150 lb"}, "110"), ({"weight": "150 pounds"}, "110")]),
    "a currency after the number": (_yen_of, "Convert {amount} to yen", {"amount": "$250"}, [("fill", "Find", "250"), SEARCH], "In yen: 37500", [
        ("How much is {amount} \u20ac in yen?", {"amount": "300"}, None), ("How many yen is {amount} euros?", {"amount": "300"}, None), ("Yen for {amount} million dollars", {"amount": "2"}, None),
        ("Convert {amount} dollars to yen", {"amount": "45"}, "6750"), ({"amount": "$1250.50"}, "187575")]),
    "the name of a value is what is asked": (_sale_price, "What is the sale price of a {price} item with {discount} off?", {"price": "$50", "discount": "20%"}, [
        ("fill", "Price", "50"), ("fill", "Percent off", "20"), ("click", "Work out", "")], "Sale price: $40", [
            ("What is the discount on a {price} item with {discount} off?", {"price": "$80", "discount": "10%"}, None), ({"price": "$80", "discount": "10%"}, "$72")]),
    "nothing found, but look at these": (_found({"Kettle": "<h1>Search</h1><p>Price: $30</p>", "Toaster": "<h1>Search</h1><p>Price: $45</p><p>I couldn't find a better one.</p>",
        "Teapot": "<h1>Search</h1><p><s>Price: $70</s></p><p>Now: $50</p>", "Mug": "<h1>Search</h1><p>Your search did not match any products.</p><p>Price: $30</p>", None: "<h1>Search</h1><p>0 results for it</p><p>Popular</p><p>Price: $30</p>"}),
        "What is the price of {item}?", {"item": "Kettle"}, [("fill", "Find", "Kettle"), SEARCH], "Price: $30", [
            ({"item": "Blender"}, None), ({"item": "Mug"}, None), ({"item": "Teapot"}, None), ({"item": "Toaster"}, "$45")]),
    "a list in another order": (_found({"laptops": _items("laptops", "$900", "$400", "$700"), "phones": _items("phones", "$300", "$500", "$200")}), "What does the cheapest item in {kind} cost?", {"kind": "laptops"}, [
        ("fill", "Find", "laptops"), SEARCH], ": $400", [({"kind": "phones"}, None)]),
    "columns in another order": (_found({"Norway": _table("Norway", ("Year", "GDP", "Population"), ("2024", "480", "5.5")), "Chile": _table("Chile", ("Year", "Population", "GDP"), ("2024", "19.6", "330")),
        "Peru": _table("Peru", ("Year", "GDP", "Population"), ("2024", "267", "34.4"))}), "What is the GDP of {country}?", {"country": "Norway"}, [("fill", "Find", "Norway"), SEARCH], ": 480", [
            ({"country": "Chile"}, None), ({"country": "Peru"}, "267")]),
    "still counting": (_found({"red": "<h1>red</h1><p>Found: 17 cars</p>", "blue": "<h1>blue</h1><p id=o>Found: 0 cars</p><script>setTimeout(()=>o.textContent='Found: 23 cars',900)</script>"}),
        "How many {color} cars are listed?", {"color": "red"}, [("fill", "Find", "red"), SEARCH], "Found: 17 cars", [({"color": "blue"}, "23 cars")]),
    "another airline": (_found({"BA117": "<h1>Flight BA117</h1><p>Status: On time</p>", "AA100": "<h1>Flight AA100</h1><p>Status: Delayed</p>", "AF117": "<h1>Flight BA117</h1><p>Status: On time</p>"}),
        "What is the status of flight {flight}?", {"flight": "BA117"}, [("fill", "Find", "BA117"), SEARCH], "Status: On time", [({"flight": "AA100"}, "Delayed"), ({"flight": "AF117"}, None)]),
    "a number that runs up to its value": (_runs_up, "What is the monthly cost of a {amount} loan?", {"amount": "18000"}, [("fill", "Find", "18000"), SEARCH, ("wait", "", "2")], "Monthly: $180.00", [
        ({"amount": "40000"}, "$400.00"), ({"amount": "26600"}, "$266.00")]),
    "a small number that runs up": (_few, "How many cars for {amount} people?", {"amount": "7"}, [("fill", "Find", "7"), SEARCH, ("wait", "", "2")], "Needed: 7 cars", [
        ({"amount": "12"}, "12 cars"), ({"amount": "31"}, "31 cars")]),
    "a rate that looks like a time": (_rate, "Interest on {amount} at {rate}%", {"amount": "2000", "rate": "5.5"}, [("fill", "Amount", "2000"), ("fill", "Rate", "5.5"), ("click", "Work out", "")], "Interest: 110.0", [
        ({"amount": "4000", "rate": "6.25"}, "250.0"), ({"amount": "4000", "rate": "10"}, "400.0")]),
    "a link with words of the first thing in it": (_huts, "How many bunks does {hut} in {park} have?", {"hut": "Dawn Hut", "park": "Pine Park"}, [
        ("fill", "Find", "Dawn Hut"), SEARCH, ("click", "Dawn Hut: Pine Park, Hawke Bay region", "")], "Bunks: 20", [
        ({"hut": "Crow Hut", "park": "Snow Park"}, "10"), ({"hut": "Fern Hut", "park": "Snow Park"}, None), ({"hut": "Moss Hut", "park": "Snow Park"}, None)]),
    "a calculation the other way round": (_pays, "Find monthly payment on ${loan} at {interest}% over {months} months", {"loan": "18,500", "interest": "6.4", "months": "48"}, [
        ("fill", "Loan", "18,500"), ("fill", "Rate", "6.4"), ("fill", "Months", "48"), ("click", "Work out", "")], "Monthly payment: $437.87", [
        ("Calculate loan amount from ${payment} monthly payment at {interest}% over {months} months", {"payment": "425", "interest": "7.2", "months": "54"}, None),
        ("Calculate loan amount from ${amount} monthly payment at {interest}% over {months} months", {"amount": "425", "interest": "7.2", "months": "54"}, None),
        ("Loan that costs ${amount} a month at {interest}% over {months} months", {"amount": "425", "interest": "7.2", "months": "54"}, None),
        ("Find monthly payment on ${principal} at {rate}% a year over {term} months", {"principal": "23,750", "rate": "7.9", "term": "60"}, "$480.43")]),
    "who beat whom": (_found({t: f"<h1>{t}</h1><p>Beat: {a}</p><p>Lost to: {b}</p>" for t, a, b in (("Leeds", "Derby", "Luton"), ("Fulham", "Bolton", "Wigan"))}), "Which team did {team} beat?", {"team": "Leeds"}, [
        ("fill", "Find", "Leeds"), SEARCH], "Beat: Derby", [("Which team beat {team}?", {"team": "Fulham"}, None), ({"team": "Fulham"}, "Bolton"), ("Tell me which team {team} beat", {"team": "Fulham"}, "Bolton")]),
    "a result that comes late": (_late, "Interest on {amount} over {years} years", {"amount": "300", "years": "20"}, [("fill", "Amount", "300"), ("fill", "Years", "20"), ("wait", "", "2")], "Interest: 300", [
        ({"amount": "500", "years": "30"}, "750")]),
}


@pytest.mark.parametrize("case", CASES)
def test_another_thing_never_gets_this_ones_answer(tmp_path, site, case):
    pages, task, first, steps, line, asked = CASES[case]
    url, acts = site(pages), AgentActions(_eng(tmp_path, Actor([])))
    sid = acts.start(task.format(**first), f"{url}/", values=first)["session_id"]
    for verb, name, value in steps:
        el = next(iter(e["i"] for e in acts._sessions[sid].obs["els"] if name and e.get("name") == name), -1)
        got = acts.step(sid, [{"verb": verb, "el": el, "value": url + value if verb == "goto" else value}])
        assert got["ok"], got
    answer = line.split(": ")[1]
    assert acts.done(sid, answer, line.removeprefix(": "))["learned"]
    for *other, values, truth in asked:
        out = acts.start((other or [task])[0].format(**values), f"{url}/", values=values)
        ahead = (out.get("saved_steps") or {}).get("its_answer")  # the page is handed over, with nothing claimed
        assert out.get("answer") in ((truth,) if truth and ahead is None else (None,)) and ahead in (None, truth), (values, out)
        if out.get("session_id"):
            acts.close(out["session_id"])
        time.sleep(0.05)


def test_a_number_counts_only_when_a_second_look_reads_the_same():
    looks = []
    still = types.SimpleNamespace(counting=lambda said, ms: looks.append(ms) or False)
    assert not ActionRunner._rests(still, "$1,227.31", False, lambda: "$1,970.30")  # it had moved on before anything was looked at
    assert not ActionRunner._rests(still, "$1,227.31", False, lambda: None) and ActionRunner._rests(still, "$1,970.30", True, lambda: "$1,970.30")
    assert looks[0] < looks[-1]  # one that was seen to move rests longer
    assert not ActionRunner._rests(types.SimpleNamespace(counting=lambda said, ms: True), "11", False, lambda: "11")


def test_how_a_value_is_written():
    was = makes(["{doc:digits}"], {"doc": "RFC 2616"}, "")
    assert not other_make(was, {"doc": "rfc-793"}, "") and not other_make(was, {"doc": "793"}, "the author of 793") and other_make(was, {"doc": "793"}, "the author of BCP 793") == "doc"
    assert not other_make(was, {"doc": "125"}, "the title of weakness ID 125") and other_make(was, {"doc": "125"}, "ID 125 (CVE-125)") == "doc"
    was = makes(["{net:n1of5}"], {"net": "10.0.0.0/8"}, "")
    assert not other_make(was, {"net": "subnet 172.16.8.0/23"}, "") and other_make(was, {"net": "version 1.2.3.4-5"}, "") == "net"
    assert not other_make(makes(["{book}"], {"book": "Celsius 233"}, ""), {"book": "Emma"}, "") and other_make(makes(["{doc:digits}"], {"doc": "RFC 2616"}, ""), {"doc": "Emma"}, "")
    was = makes(["{n}"], {"n": "40"}, "twice 40")
    assert not other_make(was, {"n": "55"}, "twice 55") and other_make(was, {"n": "55"}, "twice £55") and other_make(was, {"n": "55%"}, "twice 55%") and other_make(was, {"n": "1/2"}, "twice 1/2")
    assert not other_make(makes(["{zip}"], {"zip": "59718", "city": "LA"}, "LA 59718"), {"zip": "10001", "city": "NYC"}, "NYC 10001")
    assert month_of("2011/12") is None and month_of("2011/10").month == 10
    assert called_like("children", "Number of children") and called_like("price", "Car price ($)") and not called_like("children", "Rooms") and not called_like("year", "Yield")


def test_three_sizes_with_decimals_are_three_boxes():
    rows = [{"verb": "fill", "value": v, "target": {"name": n, "tag": "input"}} for n, v in (("Length", "1.5"), ("Width", "2.5"), ("Height", "3"))]
    assert [r.get("gap") for r in in_boxes(rows, {"size": "1.5x2.5x3 cm"})] == ["{size:n1of3}", "{size:n2of3}", "{size:n3of3}"]


def test_a_search_that_typed_plain_words_is_not_left_out():
    go = {"verb": "goto", "value": "https://a.com/p/{thing}"}
    find = {"verb": "click", "target": {"name": "Find"}}
    assert straight_there([{"verb": "fill", "value": "10001", "target": {}}, find, go], "https://a.com/")[0]["verb"] == "fill"
    assert straight_there([{"verb": "fill", "value": "{thing}", "target": {}}, find, go], "https://a.com/")[0]["verb"] == "goto"
