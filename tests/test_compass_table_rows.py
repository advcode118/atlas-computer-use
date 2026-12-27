"""Rows of a table: shown when the task names them, and read again without a question; and what may not be taken for granted meanwhile."""
from __future__ import annotations

import re
import time

import pytest

from atlas.compass.pageweb import Web
from compass.actions import Tab, render_observation
from compass.engine import Compass
from tests.test_compass_actions import shop  # noqa: F401
from tests.test_compass_several import page  # noqa: F401

FILLER = "<p>Plenty of other words about nothing much stand here.</p>" * 8
KEEP = "<script>setTimeout(() => 0, 1)</script>"  # a page with a script is watched until it is at rest


class Model:
    """Answers by what the prompt shows, after ``wait`` seconds."""

    def __init__(self, say, wait=0.6):
        self.say, self.wait, self.asked = say, wait, []

    def __call__(self, **kw):
        text = kw["messages"][0]["content"]
        self.asked.append((time.monotonic(), text))
        then = self.say(text)
        time.sleep(self.wait)
        return {"text": "", "json": {"note": "", "then": then}, "usd": 0.001, "attempts": 1}


def number(text, name):
    return int(re.search(rf'\[(\d+)\][^\n]*"{re.escape(name)}"', text)[1])


def eng(tmp_path, model):
    return Compass(db_path=tmp_path / "compass.sqlite", complete=model, api_key="test-key", headless=True)


def result(answer, evidence):
    return {"answer": answer, "evidence": evidence, "params": []}


def turns(r):
    return r.metadata["trace"]["turns"]


def test_an_early_value_that_is_gone_is_never_an_answer(tmp_path, shop, page):  # noqa: F811
    page("/kettle", KEEP + f"<h1>Kettle</h1><p id=x>3 kg</p>{FILLER}<script>setTimeout(() => x.innerText = '4 kg', 200)</script>")
    model = Model(lambda t: result("4 kg", "4 kg") if "4 kg" in t else result("3 kg", "3 kg"))
    e = eng(tmp_path, model)
    r = e.act("How heavy is it?", f"{shop.url}/kettle", fallback=False)
    assert r.answer == "4 kg"
    e.close()


def test_a_click_goes_to_the_same_link_when_the_numbers_have_moved(tmp_path, shop, page):  # noqa: F811
    page("/list", KEEP + f"<div id=x></div><a href='/one'>Kettle</a> <a href='/two'>Toaster</a>{FILLER}"
         "<script>setTimeout(() => x.innerHTML = '<a href=/ad aria-label=Newest style=display:inline-block;width:9px;height:9px></a> <a href=/ad2 aria-label=Careers style=display:inline-block;width:9px;height:9px></a>', 200)</script>")
    page("/one", "<p>Colour: red</p>")
    page("/two", "<p>Colour: blue</p>")
    page("/ad", "<p>Colour: wrong</p>")
    model = Model(lambda t: result("blue", "Colour: blue") if "Colour: blue" in t else {"steps": [{"verb": "click", "el": number(t, "Toaster"), "value": ""}]})
    e = eng(tmp_path, model)
    r = e.act("Which colour has the toaster?", f"{shop.url}/list", fallback=False)
    assert r.answer == "blue" and not turns(r)[0].get("spec_hit")
    e.close()


def test_a_click_is_chosen_again_when_another_thing_fits_by_then(tmp_path, shop, page):  # noqa: F811
    page("/kettles", KEEP + FILLER + "<h1>Kettles</h1><article><a href='/alto'>Alto</a><p id=a>$40</p></article><article><a href='/nova'>Nova</a><p id=b>$60</p></article>"
         "<script>setTimeout(() => { a.innerText = '$65'; b.innerText = '$35' }, 200)</script>")
    page("/alto", "<p>Colour: red</p>")
    page("/nova", "<p>Colour: blue</p>")

    def say(t):
        for x in ("red", "blue"):
            if f"Colour: {x}" in t:
                return result(x, f"Colour: {x}")
        return {"steps": [{"verb": "click", "el": number(t, "Alto" if "$40" in t else "Nova"), "value": ""}]}
    e = eng(tmp_path, Model(say))
    assert e.act("What colour is the kettle under $50?", f"{shop.url}/kettles", fallback=False).answer == "blue"
    e.close()


@pytest.mark.parametrize("was,late,task", [
    ("Kettle price: 40 USD", "Now 25 USD", "What is the current price of the kettle?"), ("Kettle price: $40", "Now free", "What is the current price of the kettle?"),
    ("Weight: 3 kg", "Updated: 4 kg", "What is the weight?"), ("Stock: in stock", "Sold out", "Is it in stock?")])
def test_an_early_answer_is_not_used_when_the_page_says_anything_else_by_then(tmp_path, shop, page, was, late, task):  # noqa: F811
    page("/kettle", KEEP + f"<h1>Kettle</h1><p>{was}</p>{FILLER}<p id=x></p><script>setTimeout(() => x.innerText = '{late}', 200)</script>")
    e = eng(tmp_path, Model(lambda t: result(late, late) if late in t else result(was.split(": ")[1], was)))
    assert e.act(task, f"{shop.url}/kettle", fallback=False).answer == late
    e.close()


def test_a_row_is_known_by_a_cell_that_is_not_its_first(tmp_path, shop, page):  # noqa: F811
    rows = "".join(f"<tr><td><img src=data:, width=16 height=16></td><td><a href='/{n}'>{n}</a></td><td>2024</td><td>{size}</td><td>{about}</td></tr>"
                   for n, size, about in (("CHANGES", "711K", ""), ("LICENSE", "16K", ""), ("app.tar.xz", "5.3M", "Source Code"), ("NEWS", "16K", "The LICENSE")))
    page("/files", f"<h1>Files</h1><table><tr><th></th><th>Name</th><th>Date</th><th>Size</th><th>Description</th></tr>{rows}</table>")
    sizes = {"CHANGES": "711K", "LICENSE": "16K", "app.tar.xz": "5.3M", "NEWS": "16K"}

    def say(t):
        name = next(n for n in sizes if n in t.split("\n")[0])
        return {"answer": sizes[name], "evidence": next(x for x in t.split("\n") if name in x and sizes[name] in x and "\t" in x), "params": ["file=" + name]}
    model = Model(say, 0)
    e = eng(tmp_path, model)
    for _ in range(2):
        got = e.act_each("What size is listed for {file}?", list(sizes), f"{shop.url}/files")
        assert [r.answer for r in got] == list(sizes.values())
    assert len(model.asked) == 1
    page("/files", f"<table><tr><th>Name</th><th>Size</th></tr>{rows.replace('CHANGES', 'LICENSE')}</table>")  # two rows of that name
    assert e.act_each("What size is listed for {file}?", ["LICENSE"], f"{shop.url}/files")[0].model_calls > 0
    e.close()


def test_two_rows_that_differ_in_case_and_two_tables_with_the_same_row(tmp_path, shop, page):  # noqa: F811
    table = lambda name, *rows: f"<h2>{name}</h2><table><tr><th>Key</th><th>Meaning</th><th>Command</th></tr>" + "".join(  # noqa: E731
        "<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in rows) + "</table>"
    page("/keys", table("Normal keys", ("w", "Next word", "go_word"), ("W", "Next WORD", "go_long"), ("e", "End", "go_end"))
         + table("Select keys", ("w", "Next word", "extend_word"), ("e", "End", "go_end")))
    right = {"End": "go_end", "Next word": "go_word", "Next WORD": "go_long"}

    def say(t):
        name = next(n for n in right if n in t.split("\n")[0])
        return {"answer": right[name], "evidence": next(x for x in t.split("\n") if f"\t{name}\t{right[name]}" in x), "params": ["what=" + name]}
    model = Model(say, 0)
    e = eng(tmp_path, model)
    for _ in range(2):
        got = [r.answer for names in (("End", "Next word"), ("Next WORD",)) for r in e.act_each(
            "In the Normal keys table, which command has the meaning {what}?", names, f"{shop.url}/keys")]
        assert got == list(right.values())
    e.close()


def test_who_is_first_is_read_after_the_list_was_put_in_order(tmp_path, shop, page):  # noqa: F811
    page("/people", f"<h1>Search results</h1>{FILLER}<div id=l><p><a href='/alice'>Alice</a></p><p id=b><a href='/brian'>Brian</a></p></div><script>setTimeout(() => l.prepend(b), 200)</script>")
    page("/alice", f"{FILLER}<p>Department: Biology</p>")
    page("/brian", f"{FILLER}<p>Department: Physics</p>")

    def say(t):
        for x in ("Biology", "Physics"):
            if f"Department: {x}" in t:
                return result(x, f"Department: {x}")
        return {"steps": [{"verb": "click", "el": min(number(t, "Alice"), number(t, "Brian")), "value": ""}]}
    e = eng(tmp_path, Model(say, 0.3))
    assert e.act("What is the department of the first search result?", f"{shop.url}/people", fallback=False).answer == "Physics"
    e.close()


SETTINGS = "<h2>{}</h2><table><tr><th>Setting</th><th>Default</th><th>Owner</th></tr>{}</table>"


@pytest.mark.parametrize("before,after", [
    # the name stands in another column too, there in the very same letters
    (("Production", ("Alpha", 10, "A"), ("beta", 20, "B"), ("Gamma", 99, "Beta")), None),
    # another table has taken the place of the one that the task names
    (("Production", ("Alpha", 10, "A")), ("Staging", ("Alpha", 10, "A"), ("Beta", 99, "B")))])
def test_a_saved_table_is_read_by_its_own_column_and_name(tmp_path, shop, page, before, after):  # noqa: F811
    show = lambda name, *rows: page("/defaults", SETTINGS.format(name, "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in rows)))  # noqa: E731
    show(*before)
    model = Model(lambda t: {"answer": "10", "evidence": next(x for x in t.split("\n") if "Alpha" in x and "10" in x), "params": ["setting=Alpha"]}
                  if "setting Alpha" in t else {"impossible": "not here"}, 0)
    e = eng(tmp_path, model)
    ask = lambda x: e.act(f"In the Production table, what is the Default for setting {x}?", f"{shop.url}/defaults", fallback=False)  # noqa: E731
    assert ask("Alpha").answer == "10"
    if after:
        show(*after)
    r = ask("Beta")
    assert (r.answer == "20" and r.model_calls == 0) if not after else r.status != "verified", (r.status, r.answer)
    e.close()


def test_two_tables_of_one_name_in_two_parts_of_a_page(tmp_path, shop, page):  # noqa: F811
    part = lambda name, *rows: f"<h2>{name}</h2><table><caption>Settings</caption><tr><th>Setting</th><th>Default</th><th>Owner</th></tr>" + "".join(  # noqa: E731
        "<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in rows) + "</table>"
    page("/both", part("Production", ("Alpha", 10, "A"), ("beta", 20, "D")) + part("Staging", ("Alpha", 10, "A"), ("Beta", 99, "B")))
    model = Model(lambda t: {"answer": "10", "evidence": next(x for x in t.split("\n") if "Alpha" in x and "10" in x), "params": ["setting=Alpha"]}
                  if "setting Alpha" in t else {"impossible": "not here"}, 0)
    e = eng(tmp_path, model)
    got = [e.act(f"In the Production table, what is the Default for setting {x}?", f"{shop.url}/both", fallback=False).answer for x in ("Alpha", "Beta")]
    assert got == ["10", "20"]
    e.close()


@pytest.mark.parametrize("task,body,late,first,then", [
    ("What is the cost of the selected shipping method?", "<h2>Shipping</h2><p><label><input type=radio name=ship checked>Standard: $5</label></p><p><label><input type=radio name=ship id=b>Express: $15</label></p>", "b.checked = true", "$5", "$15"),
    ("Which size is available?", "<p>Sizes: Small, Large</p><button id=s>Small</button><button id=l disabled>Large</button>", "s.disabled = true; l.disabled = false", "Small", "Large")])
def test_an_early_answer_is_not_used_when_only_a_control_is_other_by_then(tmp_path, shop, page, task, body, late, first, then):  # noqa: F811
    page("/buy", KEEP + FILLER + body + f"<script>setTimeout(() => {{ {late} }}, 200)</script>")

    def say(t):  # goes by what is checked, or can be clicked
        line = next(x for x in t.split("\n") if x.lstrip().startswith("[") and ("Standard" in x or "Small" in x))
        now = first if ("unchecked" not in line if first == "$5" else "disabled" not in line) else then
        return result(now, {"$5": "Standard: $5", "$15": "Express: $15"}.get(now, "Sizes: Small, Large"))
    e = eng(tmp_path, Model(say))
    assert e.act(task, f"{shop.url}/buy", fallback=False).answer == then
    e.close()


@pytest.mark.parametrize("learn", ["Alpha", "Gamma"])
@pytest.mark.parametrize("live", ["Production", "Production (US)", "Prod"])
def test_a_row_that_the_task_knows_by_two_cells_is_not_saved_by_one(tmp_path, shop, page, learn, live):  # noqa: F811
    rows = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in (
        (live, "Alpha", "10", "A"), (live, "beta", "20", "D"), (live, "Gamma", "30", "E"), ("Staging", "Alpha", "10", "A"), ("Staging", "Beta", "99", "B")))
    page("/env", f"<h1>Settings</h1><table><tr><th>Environment</th><th>Setting</th><th>Default</th><th>Owner</th></tr>{rows}</table>")
    said = {"Alpha": "10", "Beta": "20", "Gamma": "30"}

    def say(t):
        name = next(n for n in said if f"setting {n}?" in t)
        line = next(x for x in t.split("\n") if "Prod" in x and name.lower() in x.lower() and said[name] in x)
        return {**result(said[name], line), "params": [f"setting={name}"]}
    e = eng(tmp_path, Model(say))
    for name in (learn, "Beta"):
        r = e.act(f"In Production, what is the Default for setting {name}?", f"{shop.url}/env", fallback=False)
        assert r.answer == said[name], (r.status, r.answer)
    e.close()


def test_a_repeat_waits_for_what_a_choice_changes_last(tmp_path, shop, page):  # noqa: F811
    show = lambda day, ms: page("/ship", '<h2>Shipping calculator</h2><select aria-label="Destination" onchange="area.innerText=`Shipping to ${this.value}`; '  # noqa: E731
                                f'setTimeout(() => eta.innerText=`Estimated delivery: {day}`, {ms})"><option>United States</option><option>Canada</option></select>'
                                "<p id=area>Shipping to United States</p><p id=eta>Estimated delivery: Friday</p>")
    show("Friday", 0)
    e = eng(tmp_path, Model(lambda t: result("Friday", "Estimated delivery: Friday") if "Shipping to Canada" in t else
                            {"steps": [{"verb": "choose", "el": number(t, "Destination"), "value": "Canada"}]}))
    ask = lambda: e.act("Select Canada and tell me the estimated delivery day.", f"{shop.url}/ship", fallback=False)  # noqa: E731
    assert ask().answer == "Friday"
    show("Monday", 920)
    r = ask()
    assert r.answer == "Monday" and r.model_calls == 0, (r.status, r.answer, r.model_calls)
    e.close()


@pytest.mark.parametrize("task,answer,line,body", [
    ("Who wrote this article?", "Maya Chen", "By Maya Chen", "<header><h1>Tracing the Tides</h1><p>By Maya Chen</p></header><main><p>{}</p></main>"),
    ("Which static site generator does this blog use?", "Hugo", "Built with Hugo", "<main><p>{}</p></main><footer>Built with Hugo</footer>")])
def test_what_the_head_and_foot_of_a_page_say_is_shown(tmp_path, shop, page, task, answer, line, body):  # noqa: F811
    page("/post", body.format("The shoreline shifts with each passing season, changing which communities can use these paths."))
    e = eng(tmp_path, Model(lambda t: result(answer, line) if line in t.partition("PAGE TEXT")[2] else {"impossible": "not said"}))
    assert e.act(task, f"{shop.url}/post", fallback=False).answer == answer
    e.close()


@pytest.mark.parametrize("how", ["hidden", "style='display:none'", "style='opacity:0'"])
def test_a_cell_that_nobody_sees_names_no_row(tmp_path, shop, page, how):  # noqa: F811
    page("/stock", "<h2>Inventory</h2><table><tr><th>SKU</th><th>Product</th><th>Price</th></tr><tr><td>101</td><td>Kettle</td><td>$30</td></tr>"
         f"<tr><td>102</td><td>toaster</td><td>$45</td></tr><tr><td>103</td><td {how}>Toaster</td><td>$99</td></tr></table>")
    right = {"Kettle": "$30", "Toaster": "$45"}

    def say(t):
        name = next(n for n in right if f"product {n}?" in t)
        return {**result(right[name], next(x for x in t.split("\n") if name.lower() in x.lower() and right[name] in x)), "params": [f"product={name}"]}
    e = eng(tmp_path, Model(say))
    assert [e.act(f"What is the Price of product {n}?", f"{shop.url}/stock", fallback=False).answer for n in right] == list(right.values())
    e.close()


def test_a_repeat_scrolls_where_the_first_visit_did(tmp_path, shop, page):  # noqa: F811
    show = lambda day: page("/eta", f"<div style='height:1900px'>Shipping options</div><p id=eta>Estimated delivery: Friday</p><script>addEventListener('scroll', () => eta.innerText = 'Estimated delivery: {day}')</script>")  # noqa: E731
    show("Friday")
    asked = []
    e = eng(tmp_path, Model(lambda t: asked.append(1) or ({"steps": [{"verb": "scroll", "el": -1, "value": "down"}]} if len(asked) == 1 else result("Friday", "Estimated delivery: Friday")), 0))
    ask = lambda: e.act("What is the estimated delivery day?", f"{shop.url}/eta", fallback=False)  # noqa: E731
    assert ask().answer == "Friday"
    show("Monday")
    assert ask().answer != "Friday"
    e.close()


PRICES = "<table><tr><th>{}</th></tr>{}</table>"


def table(heads, *rows):
    return PRICES.format("</th><th>".join(heads.split(",")), "".join("<tr><td>" + "</td><td>".join(x.split(",")) + "</td></tr>" for x in rows))


def ask_each(e, url, task, right):
    """The first is learned, and each after it has to be right, whoever reads it."""
    for name, value in right.items():
        r = e.act(task.format(name), url, fallback=False)
        assert r.answer == value, (name, r.status, r.answer, r.model_calls)
    e.close()


def reads(right, where=""):
    def say(t):
        name = next(n for n in right if f"product {n}?" in t)
        lines = t.partition("PAGE TEXT")[2].split("\n")
        lines = lines[next((n for n, x in enumerate(lines) if x.strip() == where), 0):]
        return {**result(right[name], next(x for x in lines if name in x and right[name] in x)), "params": [f"product={name}"]}
    return Model(say, 0)


@pytest.mark.parametrize("flip", [False, True])
@pytest.mark.parametrize("head", ["Price", "CAD price"])
def test_a_saved_row_is_never_of_another_table_than_the_one_named(tmp_path, shop, page, flip, head):  # noqa: F811
    parts = ["<h2>Canada</h2>" + table(f"Product,{head},List Price", "Kettle,$30,$30", "Toaster,$45,$55"),
             "<h2>United States</h2>" + table("Product,Price,List Price", "Kettle,$30,$50", "Toaster,$99,$110")]
    page("/two", "".join(parts[::-1] if flip else parts))
    right = {"Kettle": "$30", "Toaster": "$45"}
    ask_each(eng(tmp_path, reads(right, "Canada")), f"{shop.url}/two", "In Canada, what is the price of product {}?", right)


@pytest.mark.parametrize("rows", [
    ("Portland Downtown,Kettle,$30", "Portland Downtown,Toaster (new),$45", "Seattle,Toaster,$99"),
    ("Portland Downtown,Kettle,$30", "Portland Downtown,Toaster - 2 slice,$45", "Seattle,Toaster,$99"),
    ("Portland Downtown,Kettle,$30", "Seattle,Toaster,$99", *(f"Bend,Widget {n},$10" for n in range(404)), "Portland Downtown,Toaster,$45")])
def test_a_place_that_the_task_names_in_part_is_not_forgotten(tmp_path, shop, page, rows):  # noqa: F811
    page("/stores", "<h2>Inventory</h2>" + table("Store,Product,Price", *rows))
    right = {"Kettle": "$30", "Toaster": "$45"}

    def say(t):
        name = next(n for n in right if f"product {n}?" in t)
        return {**result(right[name], next(x.replace("\t", " ") for x in rows_said if name in x and "Portland" in x)), "params": [f"product={name}"]}
    rows_said = [x.replace(",", "\t") for x in rows]
    ask_each(eng(tmp_path, Model(say, 0)), f"{shop.url}/stores", "In Portland, what is the price of product {}?", right)


@pytest.mark.parametrize("flip", [False, True])
def test_a_caption_that_two_tables_share_names_neither(tmp_path, shop, page, flip):  # noqa: F811
    said = lambda *rows: table("Product,Price,List Price", *rows).replace("<table>", "<table><caption>Retail prices</caption>")  # noqa: E731
    parts = ["<h2>Canada</h2>" + said("Kettle,$30,$30", "Toaster,$45,$55"), "<h2>United States</h2>" + said("Kettle,$30,$50", "Toaster,$99,$110")]
    page("/shared", "".join(parts[::-1] if flip else parts))
    right = {"Kettle": "$30", "Toaster": "$45"}
    ask_each(eng(tmp_path, reads(right, "Canada")), f"{shop.url}/shared", "In the Canada retail prices table, what is the price of product {}?", right)


@pytest.mark.parametrize("last", [False, True])
@pytest.mark.parametrize("place,here,other,more", [("NY", "NY Downtown", "CA Downtown", "Department"), ("the UK", "UK London", "US Chicago", "Department"),
                                                   ("Retail", "Retail South", "Wholesale", "Retail category"), ("OR", "OR Bend", "ME Bath", "Department")])
def test_a_place_of_two_letters_is_not_forgotten(tmp_path, shop, page, last, place, here, other, more):  # noqa: F811
    rows = [(here, "Kettle", "$30"), (here, "Toaster (new)", "$45"), (other, "Toaster", "$99")]
    page("/places", "<h2>Inventory</h2>" + (table(f"Product,Price,Store,{more}", *(f"{b},{c},{a},x" for a, b, c in rows)) if last
                                            else table(f"Store,Product,Price,{more}", *(f"{a},{b},{c},x" for a, b, c in rows))))
    right = {"Kettle": "$30", "Toaster": "$45"}
    ask_each(eng(tmp_path, reads(right)), f"{shop.url}/places", "In " + place + ", what is the price of product {}?", right)


@pytest.mark.parametrize("heads,cells", [("<th>Currency</th><th hidden>Mid</th><th>Buy</th><th>Sell</th>", "<td>EUR</td><td hidden>1.08</td><td>1.05</td><td>1.12</td>"),
                                         ("<th>Currency</th><th hidden>Mid</th><th>Buy</th><th>Sell</th>", "<td>EUR</td><td>1.08</td><td hidden>1.05</td><td>1.12</td>"),
                                         ("<th>Currency</th><th style='opacity:0'>Mid</th><th>Buy</th><th>Sell</th>", "<td>EUR</td><td style='opacity:0'>1.08</td><td>1.05</td><td>1.12</td>"),
                                         ("<th>Currency</th><th>Mid</th><th>Buy</th><th>Sell</th>", "<td>EUR</td><td></td><td>1.05</td><td>1.12</td>"),
                                         ("<th>Currency</th><th colspan=2>Mid</th><th>Buy</th>", "<td>EUR</td><td>1</td><td>1.05</td><td>1.12</td>")])
def test_a_row_is_shown_only_when_each_value_stands_under_its_head(tmp_path, shop, page, heads, cells):  # noqa: F811
    page("/fx", "".join(f"<p>Paragraph {n}: Daily currency exchange information applicable to all retail and corporate customers.</p>" for n in range(62))
         + f"<h2>Banknotes</h2><table><tr>{heads}</tr><tr>{cells}</tr></table>")
    web = Web(f"{shop.url}/fx", fresh=True)
    tab = Tab(web, f"{shop.url}/fx")
    tab.asks = "What is the buying rate for EUR?"
    said = render_observation(tab.observe())
    web.close()
    assert ("Currency | Buy | Sell):\nEUR 1.05 1.12" in said) if cells.startswith("<td>EUR</td><td hidden") else "ROW OF THE TABLE" not in said


@pytest.mark.parametrize("heads,rows,kind,right", [
    ("Owner,Setting,Default", ("Alpha,Alpha,10", "Beta,Gamma,99", "B,Beta,20"), "setting", {"Alpha": "10", "Beta": "20"}),
    ("State,City,Population", ("New York,New York,8258035", "Washington,Seattle,755078", "District of Columbia,Washington,678972"), "city", {"New York": "8258035", "Washington": "678972"}),
    ("State,City,Population", ("New York,New York City,8258035", "Washington,Seattle,755078", "District of Columbia,Washington,678972"), "city", {"New York": "8258035", "Washington": "678972"}),
    ("Brand,Product,Price", ("Sprite,Sprite,$2", "Pepsi,Pepsi Max,$3", "PepsiCo,Pepsi,$1.50"), "product", {"Sprite": "$2", "Pepsi": "$1.50"})])
def test_a_name_that_two_columns_could_mean_is_not_saved(tmp_path, shop, page, heads, rows, kind, right):  # noqa: F811
    page("/names", "<h2>Overview</h2>" + table(heads, *rows))
    what = heads.split(",")[-1]

    def say(t):
        name = next(n for n in right if f"{kind} {n}?" in t)
        return {**result(right[name], next(x.replace(",", " ") for x in rows if name in x and right[name] in x)), "params": [f"{kind}={name}"]}
    ask_each(eng(tmp_path, Model(say, 0)), f"{shop.url}/names", f"What is the {what} of {kind} {{}}?", right)


def test_a_row_further_down_is_shown_under_the_heads_of_its_own_table(tmp_path, shop, page):  # noqa: F811
    page("/rates", "".join(f"<p>Paragraph {n}: Daily currency exchange information applicable to all retail and corporate customers.</p>" for n in range(62))
         + "<h2>Transfers</h2>" + table("Currency,Buy,Sell", "CAD,0.67,0.73") + "<h2>Banknotes</h2>" + table("Currency,Sell,Buy", "EUR,<p>1.12</p><p>net</p>,1.05"))
    web = Web(f"{shop.url}/rates", fresh=True)
    tab = Tab(web, f"{shop.url}/rates")
    plain = render_observation(tab.observe())
    tab.asks = "What is the buying rate for EUR?"
    said = render_observation(tab.observe())
    assert said.startswith(plain) and said[len(plain):].strip().split("\n") == ['ROW OF THE TABLE "banknotes" (columns: Currency | Sell | Buy):', "EUR 1.12 net 1.05"], said[len(plain):]
    web.close()
