"""What an agent is told is short, and the values it names lead to a saved route in any words."""
from __future__ import annotations

import json
import re

import pytest

from compass import told
from compass.act_agent import AgentActions, fitted, leads_there, own_page, same_kind, says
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
    page("/breeds/list", "<title>All breeds</title><h1>All breeds</h1><dl><dt>Breed group</dt><dd>Every Group</dd></dl>")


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
    # words that may mean the same: answered, with the question it is the answer to
    like = acts.start("Say in which group of breeds the kennel club puts the Samoyed", f"{shop.url}/breeds/samoyed", values={"breed": "Samoyed"})
    assert like["status"] == "verified" and like["answers"] == "Open the page of the breed Samoyed and tell me which breed group it belongs to" and "new" in like["note"], like
    second = acts.start("Say in which second group of breeds the kennel club puts the Samoyed", f"{shop.url}/breeds/samoyed", values={"breed": "Samoyed"})
    assert second["status"] == "choose", second  # "second" is another question
    # another question about the same kind of thing is offered, never answered
    other = acts.start("Find the height of the Shih Tzu", f"{shop.url}/breeds/shih-tzu", values={"breed": "Shih Tzu"})
    assert other["status"] == "choose" and "{breed}" in other["saved_routes"][0]["task"] and "session_id" not in other, other
    new = acts.start("Find the height of the Shih Tzu", f"{shop.url}/breeds/shih-tzu", values={"breed": "Shih Tzu"}, skill_id="new")
    assert new["status"] == "driving" and "80 cm" in new["page"], new
    # chosen from those offered, it is followed, and these words are known from then on
    task = "To which family of breeds does the Shih Tzu go?"
    offered = acts.start(task, f"{shop.url}/breeds/shih-tzu", values={"breed": "Shih Tzu"})["saved_routes"][0]["skill_id"]
    for more in ({"skill_id": offered}, {}):
        out = acts.start(task, f"{shop.url}/breeds/shih-tzu", values={"breed": "Shih Tzu"}, **more)
        assert out["status"] == "verified" and out["answer"] == "Toy Group", out


def test_an_address_that_is_not_about_the_thing_gives_no_answer(tmp_path, shop, dogs):  # noqa: F811
    acts = AgentActions(_eng(tmp_path, Actor([])))
    learn(acts, shop)
    out = acts.start("Open the page of the breed Samoyed and tell me which breed group it belongs to", f"{shop.url}/breeds/list", values={"breed": "Samoyed"})
    assert out["status"] == "driving" and "answer" not in out, out  # the page says "Every Group", and nothing of a Samoyed


def test_words_that_change_the_question_are_never_dropped():
    v = {"breed": "Whippet"}
    base = says("Open the page of the breed Whippet and tell me which breed group it belongs to", v)
    assert base == says("Find the group of the Whippet", v) == says("Which group does the {breed} belong to?", v) - {"belon"}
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
