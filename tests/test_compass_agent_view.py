"""What an agent is told is short, and the values it names lead to a saved route in any words."""
from __future__ import annotations

import json
import re

import pytest

from compass import told
from compass.act_agent import AgentActions, fitted, gap_name, leads_there, own_page, same_kind, says
from compass.actions import telling_line
from tests.test_compass_actions import Actor, _eng
from tests.test_compass_several import page, shop  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore")
MENU = "".join(f"<a href=/menu/{n}>Department {n}</a><br>" for n in range(120))
FILL = "".join(f"<p>Paragraph {n} of the terms, which nobody reads.</p>" for n in range(90))


def number(text, name):
    return int(re.search(r"\[(\d+)\] \w+ \"" + re.escape(name) + '"', text)[1])


@pytest.fixture()
def dogs(page):  # noqa: F811
    for name, group in (("Whippet", "Hound"), ("Samoyed", "Working"), ("Shih Tzu", "Toy")):
        slug = name.lower().replace(" ", "-")
        page(f"/breeds/{slug}", f"<title>{name}</title><h1>{name}</h1><dl><dt>Breed group</dt><dd>{group} Group</dd><dt>Height</dt><dd>{len(name)}0 cm</dd></dl>")
    page("/breeds/list", "<title>All breeds</title><h1>All breeds</h1><dl><dt>Breed group</dt><dd>Every Group</dd></dl><p>See also Samoyed</p>")


def learn(acts, shop):  # noqa: F811
    got = acts.start("Open the page of the breed Whippet and tell me which breed group it belongs to", f"{shop.url}/breeds/whippet", values={"breed": "Whippet"}, look="group")
    assert got["status"] == "driving" and "Hound Group" in got["page"], got
    out = acts.done(got["session_id"], "Hound Group", "Hound Group")
    assert out["ok"] and out["learned"], out


def test_named_values_find_the_route_in_other_words_and_at_the_things_own_address(tmp_path, shop, dogs):  # noqa: F811
    acts = AgentActions(_eng(tmp_path, Actor([])))
    learn(acts, shop)
    out = acts.start("Find the breed group of the Samoyed", f"{shop.url}/breeds/samoyed", values={"breed": "Samoyed"})
    assert out["status"] == "verified" and out["answer"] == "Working Group" and out["reused"], out
    # words that may mean the same: the steps are done and the page is shown, with no answer claimed
    like = acts.start("Say in which group of breeds the kennel club puts the Samoyed", f"{shop.url}/breeds/samoyed", values={"breed": "Samoyed"})
    assert like["status"] == "driving" and "answer" not in like and "its_answer" not in like["saved_steps"] and "Working Group" in like["page"], like
    named = acts.start("Show me the breed group for the Samoyed", f"{shop.url}/breeds/samoyed", values={"dog": "Samoyed"})
    assert named["status"] == "driving" and "answer" not in named and "Working Group" in named["page"], named  # a name of its own may be another thing
    second = acts.start("Say in which second group of breeds the kennel club puts the Samoyed", f"{shop.url}/breeds/samoyed", values={"breed": "Samoyed"})
    assert second["status"] == "driving" and "answer" not in second, second  # "second" is another question
    # another question about the same kind of thing is offered, never answered
    other = acts.start("Find the height of the Shih Tzu", f"{shop.url}/breeds/shih-tzu", values={"breed": "Shih Tzu"})
    assert other["status"] == "driving" and "80 cm" in other["page"] and "saved_routes" not in other, other  # reading is all that route does, and here is the page
    new = acts.start("Find the height of the Shih Tzu", f"{shop.url}/breeds/shih-tzu", values={"breed": "Shih Tzu"}, skill_id="new")
    assert new["status"] == "driving" and "80 cm" in new["page"], new
    # chosen for another question, it claims nothing, nor when that is asked again: "how tall is it" is no "how many floors"
    offered = acts.eng.store.all_action_skills()[0]["skill_id"]
    for more in ({"skill_id": offered}, {}):
        tall = acts.start("How tall does the Shih Tzu get?", f"{shop.url}/breeds/shih-tzu", values={"breed": "Shih Tzu"}, **more)
        assert tall["status"] == "driving" and "answer" not in tall and "80 cm" in tall["page"], tall
        acts.close(tall["session_id"])
    # chosen from those offered, it is followed, and these words are known once the client has confirmed the answer
    task = "To which family of breeds does the Shih Tzu go?"
    out = acts.start(task, f"{shop.url}/breeds/shih-tzu", values={"breed": "Shih Tzu"}, skill_id=offered)
    assert out["status"] == "driving" and "answer" not in out and "Toy Group" in out["page"], out
    assert acts.done(out["session_id"], "Toy Group", "Toy Group")["learned"]
    out = acts.start(task, f"{shop.url}/breeds/shih-tzu", values={"breed": "Shih Tzu"})
    assert out["status"] == "verified" and out["answer"] == "Toy Group", out


def test_an_address_that_is_not_about_the_thing_gives_no_answer(tmp_path, shop, dogs):  # noqa: F811
    acts = AgentActions(_eng(tmp_path, Actor([])))
    learn(acts, shop)
    out = acts.start("Open the page of the breed Samoyed and tell me which breed group it belongs to", f"{shop.url}/breeds/list", values={"breed": "Samoyed"})
    assert out["status"] == "driving" and "answer" not in out, out  # the page says "Every Group", and only names the Samoyed further down


def test_words_that_change_the_question_are_never_dropped():
    v = {"breed": "Whippet"}
    base = says("Open the page of the breed Whippet and tell me which breed group it belongs to", v)
    assert base == says("Find the group of the Whippet", v) == says("Which group does the {breed} belong to?", v) - {"belong"}
    for other in ("Find the height of the Whippet", "Find the second group of the Whippet", "Find the group the Whippet is not in", "Find the group of the Whippet in 1990"):
        assert says(other, v) != base, other
    assert fitted(["salary", "tax_year"], {"tax year": "2024", "salary": "1"}) == {"salary": "1", "tax_year": "2024"}
    assert fitted(["title", "year"], {"act": "Theft Act", "year": "1968"}) == {"title": "Theft Act", "year": "1968"}
    assert fitted(["amount"], {"amount": "5", "how": "monthly"}, "interest on compounded monthly") == {"amount": "5"} and fitted(["amount"], {"amount": "5", "how": "weekly"}, "compounded monthly") is None
    assert fitted(["title", "year"], {"act": "Theft Act 1968"}) is None and fitted(["from", "to"], {"a": "Rome", "b": "Oslo"}) is None


def test_addresses_of_one_kind():
    assert same_kind("https://x.org/breeds/{breed:slug}/", "https://x.org/breeds/samoyed")
    assert not same_kind("https://x.org/breeds/{breed:slug}/", "https://x.org/cats/samoyed") and not same_kind("https://x.org/breeds/", "https://x.org/breeds/")
    assert leads_there({"start_url": "https://x.org/find"}, "https://x.org/search?q=Shih+Tzu", {"breed": "Shih Tzu"})
    assert leads_there({"start_url": "https://x.org/tools/bmi"}, "https://x.org/", {}) and not leads_there({"start_url": "https://x.org/tools/bmi"}, "https://x.org/tools/bmr", {"kg": "82"})
    assert own_page({"start_url": "https://x.org/art/jan-van-eyck-{painting:slug}"}) and not own_page({"start_url": "https://x.org/breeds/{breed:slug}"})


def test_a_long_page_is_told_shortly_and_the_rest_can_be_found(tmp_path, shop, page):  # noqa: F811
    page("/long", f"<title>Shop</title><h1>Shop</h1>{MENU}<input aria-label='Item'><button onclick=\"out.textContent='Total: $31.00'\">Work out</button>"
                  f"<p id=out>Total: none yet</p>{FILL}<p>Delivery: 3 days</p><p>Returns: 14 days</p>")
    acts = AgentActions(_eng(tmp_path, Actor([])))
    one = acts.start(f"On {shop.url}/long work out the total", f"{shop.url}/long", look="delivery")
    sid, text = one["session_id"], one["page"]
    assert len(text) < 5000 and '"Work out"' in text and '"Item"' in text and "Delivery: 3 days" in text and "more elements" in text, text
    found = acts.step(sid, [{"verb": "look", "el": -1, "value": "department 77 | returns"}])["page"]
    assert '"Department 77"' in found and "Returns: 14 days" in found and len(found) < 700, found
    assert "nothing on this page" in acts.step(sid, [{"verb": "look", "el": -1, "value": "zebra"}])["page"]
    out = acts.step(sid, [{"verb": "click", "el": number(text, "Work out"), "value": ""}, {"verb": "look", "el": -1, "value": "total"}])
    assert out["ok"] and "Total: $31.00" in out["page"], out
    whole = acts.step(sid, [])["page"]
    assert '"Department 100"' in whole and len(whole) > len(text) * 2
    done = told.brief(acts.done(sid, "$31.00", "Total: $31.00"))
    assert done["saved"] and "metadata" not in done and len(json.dumps(done)) < 400, done


def test_the_button_after_the_box_among_many_that_are_the_same(tmp_path, shop, page):  # noqa: F811
    row = "<p>{0} <input name='{0}' aria-label='{0}'><input type=button value='Convert'></p>"
    page("/units", "<title>Units</title><form>" + "".join(row.format(u) for u in ("chain", "furlong", "rod")) + "</form><p id=out>nothing yet</p><script>"
         "const by = {chain: 66, furlong: 660, rod: 16.5}; document.querySelectorAll('[type=button]').forEach(b => b.addEventListener('click', () => { const i = b.previousElementSibling;"
         " out.textContent = i.value ? 'In feet: ' + i.value * by[i.name] : 'empty box'; }))</script>")
    acts = AgentActions(_eng(tmp_path, Actor([])))
    one = acts.start("Convert 7 furlongs to feet", f"{shop.url}/units", values={"amount": "7", "unit": "furlongs"})
    box = number(one["page"], "furlong")
    acts.step(one["session_id"], [{"verb": "fill", "el": box, "value": "7"}, {"verb": "click", "el": box + 1, "value": ""}])
    assert acts.done(one["session_id"], "4620", "In feet: 4620")["learned"]
    out = acts.start("Convert 2 chains to feet", f"{shop.url}/units", values={"amount": "2", "unit": "chains"})
    assert out["status"] == "verified" and out["answer"] == "132", out


def test_a_number_with_its_unit_is_read_for_other_numbers_and_a_calculate_button_only_asks(tmp_path, shop, page):  # noqa: F811
    page("/vol", "<title>Volume</title><h1>Box volume</h1><form><input aria-label=Length name=a><input aria-label=Width name=b><button type=button id=go>Calculate</button></form><div id=out></div>"
                 "<script>go.onclick = async () => { await fetch('/calc', {method: 'POST', body: 'x'}).catch(() => 0); out.innerHTML = '<p>Results:</p><p>' + (a.value * b.value).toFixed(2) + ' cubic units.</p>'; };"
                 "const [a, b] = document.querySelectorAll('input');</script>")
    acts = AgentActions(_eng(tmp_path, Actor([])))
    one = acts.start("Find the box volume for length 12 and width 25", f"{shop.url}/vol", values={"length": "12", "width": "25"}, allow_sends=True)
    acts.step(one["session_id"], [{"verb": "fill", "el": number(one["page"], "Length"), "value": "12"}, {"verb": "fill", "el": number(one["page"], "Width"), "value": "25"},
                                  {"verb": "click", "el": number(one["page"], "Calculate"), "value": ""}])
    assert acts.done(one["session_id"], "300.00 cubic units", "300.00 cubic units.")["learned"]
    step = acts.eng.store.all_action_skills()[0]["steps"][-1]
    assert step["sends"] and step["asks"], step
    same = acts.start("Find the box volume for length 14 and width 30", f"{shop.url}/vol", values={"length": "14", "width": "30"}, allow_sends=True)
    assert same["status"] == "verified" and same["answer"] == "420.00 cubic units", same
    like = acts.start("Work out what volume a box has whose length is 11 and width 40", f"{shop.url}/vol", values={"length": "11", "width": "40"}, allow_sends=True)
    assert like["status"] == "verified" and like["answer"] == "440.00 cubic units", like


def test_a_sites_own_number_in_an_address_never_leads_to_another_things_answer(tmp_path, shop, page):  # noqa: F811
    """``/chip?name=Ryzen 4800H&id=4325`` is the page of number 4325, whatever name stands beside it."""
    page("/chip", "<title>Chips</title><div id=box></div><script>const all = {4325: ['Ryzen 5600G', '65 W'], 3676: ['Ryzen 4800H', '45 W']};"
                  "const [n, w] = all[new URLSearchParams(location.search).get('id')]; document.title = n;"
                  "box.innerHTML = `<h1>${n}</h1><p>Typical power: ${w}</p><h2>People also compare Ryzen 4800H and Ryzen 5600G</h2>`;</script>")
    page("/chips", "<title>All chips</title><h1>All chips</h1>")
    acts = AgentActions(_eng(tmp_path, Actor([])))
    at = lambda name, n: f"{shop.url}/chip?name={name.replace(' ', '+')}&id={n}"  # noqa: E731
    one = acts.start("Find the typical power of the Ryzen 5600G", at("Ryzen 5600G", 4325), values={"chip": "Ryzen 5600G"})
    assert acts.done(one["session_id"], "65 W", "Typical power: 65 W")["learned"]
    skill = acts.eng.store.all_action_skills()[0]
    assert own_page(skill), skill["start_url"]
    task, chip = "Find the typical power of the Ryzen 4800H", {"chip": "Ryzen 4800H"}
    right = acts.start(task, at("Ryzen 4800H", 3676), values=chip)
    assert right["status"] == "verified" and right["answer"] == "45 W", right
    for more in ({}, {"skill_id": skill["skill_id"]}):
        for url in (at("Ryzen 4800H", 4325), f"{shop.url}/chips", f"{shop.url}/"):  # the wrong number, and no number at all
            out = acts.start(task, url, values=chip, **more)
            assert out["status"] != "verified" and out.get("answer") != "65 W", (url, more, out)


def test_ids_in_addresses():
    for url in ("https://x.org/cpu.php?cpu={cpu}&id=4325", "https://x.org/{phone:slug}-10386.php", "https://x.org/p?name={n}&productId=88"):
        assert own_page({"start_url": url}), url
    for url in ("https://x.org/search?q={q}&page=1&delta=20", "https://x.org/rates?from=GBP&amount=1&date={day}", "https://x.org/r?year=2021&t={t}", "https://x.org/cpu?id=4325"):
        assert not own_page({"start_url": url}), url
    saved = "https://x.org/cpu.php?cpu={cpu}&id=4325"
    assert same_kind(saved, "https://x.org/cpu.php?cpu=A+B&id=77") and not same_kind(saved, "https://x.org/cpu.php?cpu=A+B") and not leads_there({"start_url": saved}, "https://x.org/", {"cpu": "A B"})
    company = {"start_url": "https://x.org/search?q={firm}", "steps": [{"after": {"url": "/company/00514961"}}]}
    assert leads_there(company, "https://x.org/company/00445790", {"firm": "Tesco"}) and not leads_there(company, "https://x.org/officers/00445790", {"firm": "Tesco"})
    assert not leads_there(company, "https://x.org/", {"name": "Tesco"})


def test_names_of_values_with_spaces_make_gaps(tmp_path, shop, dogs):  # noqa: F811
    acts = AgentActions(_eng(tmp_path, Actor([])))
    got = acts.start("Tell me the breed group of the Whippet", f"{shop.url}/breeds/whippet", values={"dog breed": "Whippet"})
    acts.done(got["session_id"], "Hound Group", "Hound Group")
    assert acts.eng.store.all_action_skills()[0]["params"] == ["dog_breed"]
    out = acts.start("Tell me the breed group of the Samoyed", f"{shop.url}/breeds/samoyed", values={"dog breed": "Samoyed"})
    assert out["status"] == "verified" and out["answer"] == "Working Group", out


def test_a_list_left_as_it_was_is_a_step_when_the_task_names_what_it_says(tmp_path, shop, page):  # noqa: F811
    page("/gravel", "<title>Gravel</title><h1>Gravel</h1><form id=f><label>Kind <select id=k><option>Pea gravel<option>River rock</select></label><label>Area <input id=a></label>"
                    "<button type=button id=go>Calculate</button></form>" + FILL + "<p>Load:</p><p id=out>none yet</p><script>go.onclick = () => { out.textContent = a.value * (k.selectedIndex + 2) + ' lb'; }</script>")
    acts = AgentActions(_eng(tmp_path, Actor([])))
    one = acts.start("Find the weight of pea gravel for an area of 340", f"{shop.url}/gravel", values={"kind": "pea gravel", "area": "340"})
    out = acts.step(one["session_id"], [{"verb": "fill", "el": number(one["page"], "Area"), "value": "340"}, {"verb": "click", "el": number(one["page"], "Calculate"), "value": ""}])
    assert "NEW ON THE PAGE" in out["page"] and "Load:\n680 lb" in out["page"], out["page"]
    assert acts.done(one["session_id"], "680 lb", "680 lb")["learned"]
    assert [s["verb"] for s in acts.eng.store.all_action_skills()[0]["steps"]] == ["choose", "fill", "click"]
    out = acts.start("Find the weight of river rock for an area of 100", f"{shop.url}/gravel", values={"kind": "river rock", "area": "100"})
    assert out["status"] == "verified" and out["answer"] == "300 lb", out


def test_a_guess_never_answers_another_question(tmp_path, shop, page):  # noqa: F811
    for name, wp, php in (("redirection", "6.7", "7.4"), ("wordfence", "4.7", "7.0")):
        page(f"/plugins/{name}", f"<title>{name}</title><h1>{name.title()}</h1><p>WordPress version: {wp}</p><p>PHP version: {php}</p>")
    acts = AgentActions(_eng(tmp_path, Actor([])))
    at = lambda n: f"{shop.url}/plugins/{n}"  # noqa: E731
    one = acts.start("Open the plugin Redirection and tell me the lowest WordPress version it needs", at("redirection"), values={"plugin": "Redirection"})
    assert acts.done(one["session_id"], "6.7", "WordPress version: 6.7")["learned"]
    near = acts.start("Open the plugin Wordfence and tell me the lowest PHP version it needs", at("wordfence"), values={"plugin": "Wordfence"})
    assert near["status"] == "driving" and "answer" not in near, near
    same = acts.start("What is the minimum WordPress version the plugin Wordfence needs?", at("wordfence"), values={"plugin": "Wordfence"})
    assert same["status"] == "verified" and same["answer"] == "4.7", same


def test_what_a_line_counts_is_read_for_another_thing(tmp_path, shop, page):  # noqa: F811
    for slug, name, line in (("Esox-lucius", "Esox lucius", "72,031 words (4 hours 22 minutes) with a reading ease of 64.1 (average)"), ("Tinca-tinca", "Tinca tinca", "186,392 words (11 hours) with a reading ease of 73.8 (easy)")):
        page(f"/book/{slug}.html", f"<title>{name}</title><h1>{name}</h1><p>{line}</p><p>3 readers</p>")
    page("/book/Salmo-salar.html", "<title>Salmo salar</title><h1>Salmo salar</h1><p>12 words of praise from a critic</p>")
    acts = AgentActions(_eng(tmp_path, Actor([])))
    one = acts.start("Tell me how many words Esox lucius has", f"{shop.url}/book/Esox-lucius.html", values={"book": "Esox lucius"})
    assert acts.done(one["session_id"], "72,031 words", "72,031 words (4 hours 22 minutes) with a reading ease of 64.1 (average)")["learned"]
    out = acts.start("Tell me how many words Tinca tinca has", f"{shop.url}/book/Tinca-tinca.html", values={"book": "Tinca tinca"})
    assert out["status"] == "verified" and out["answer"] == "186,392 words", out
    none = acts.start("Tell me how many words Salmo salar has", f"{shop.url}/book/Salmo-salar.html", values={"book": "Salmo salar"})
    assert none["status"] == "driving" and "answer" not in none, none  # "12 words of praise" is no count of them


def test_a_sum_that_has_the_answer_by_chance_is_no_proof():
    text = "Practice:\nWhat is 36 percent of 45\n15 percent of 240 is 36.\nTotal percent: 36"
    say = lambda line: telling_line("36", line, text, "work out what 15 percent of 240 is", {"x": "15", "y": "240"})  # noqa: E731
    assert say("What is 36 percent of 45") == "15 percent of 240 is 36." and say("Total percent: 36") == "Total percent: 36"


@pytest.mark.parametrize(("learned", "fact", "asked"), [
    ("What is the capital of Oslo", "Capital: Red", "What is the capitol of Bergen"),
    ("Tell me the author of Oslo", "Author: Red", "Tell me the authority of Bergen"),
    ("Open the Oslo", "Author: Red", "Show the Bergen"),
    ("Tell me the PHP version of Oslo", "PHP version: 7", "Tell me the OS version of Bergen"),
    ("Tell me the price and rating of Oslo", "Price: $12", "Tell me the rating of Bergen"),
    ("Tell me the price of Oslo", "Price: $12", "Tell me the price and the rating of Bergen"),
    ("How much vitamin C has Oslo", "Vitamin C: 3 mg", "How much vitamin D has Bergen"),
])
def test_a_question_that_only_looks_the_same_is_not_answered(tmp_path, shop, page, learned, fact, asked):  # noqa: F811
    facts = {"Capital": "Red", "Capitol": "Hall", "Author": "Red", "Authority": "4", "PHP version": "7", "OS version": "11", "Price": "$12", "Rating": "3.2", "Vitamin C": "3 mg", "Vitamin D": "1 mg"}
    for name in ("Oslo", "Bergen"):
        page(f"/of/{name.lower()}", f"<title>{name}</title><h1>{name}</h1>" + "".join(f"<p>{k}: {v}</p>" for k, v in facts.items()))
    acts = AgentActions(_eng(tmp_path, Actor([])))
    one = acts.start(learned, f"{shop.url}/of/oslo", values={"name": "Oslo"})
    assert acts.done(one["session_id"], fact.split(": ")[1], fact)["learned"]
    for more in ({}, {"skill_id": "new"}):
        out = acts.start(asked, f"{shop.url}/of/bergen", values={"name": "Bergen"}, **more)
        assert out["status"] == "driving" and "answer" not in out, out
    same = acts.start(learned.replace("Oslo", "Bergen"), f"{shop.url}/of/bergen", values={"name": "Bergen"})
    assert same["status"] == "verified" and same["answer"] == fact.split(": ")[1], same


def test_words_and_names_that_stay_apart():
    for a, b in (("belongs", "belong"), ("prices", "price"), ("sizes", "size"), ("companies", "company"), ("measuring", "measure")):
        assert says(f"the {a} of", {}) == says(f"the {b} of", {}), a
    assert len({gap_name(x) for x in ("\u0433\u043e\u0440\u043e\u0434", "\u0443\u043b\u0438\u0446\u0430", "\u4ef7\u683c")}) == 3 and gap_name("home value") == "home_value"


def test_values_that_are_no_object_are_refused(tmp_path, shop, dogs):  # noqa: F811
    acts = AgentActions(_eng(tmp_path, Actor([])))
    for bad in (["x"], "Oslo"):
        assert "values is an object" in acts.start("Find the Whippet", f"{shop.url}/breeds/whippet", values=bad)["error"]
