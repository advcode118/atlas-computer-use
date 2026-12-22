"""Things a page can do that a browser tool has to cope with: web components, and the rest of what set 22's review found missing."""
from __future__ import annotations

import pytest

from benchmarks.actions_v1 import fixture
from tests.test_compass_actions import Actor, _asks, _eng

pytestmark = pytest.mark.filterwarnings("ignore")


@pytest.fixture
def shop():
    fx = fixture.ShopFixture()
    yield fx
    fx.close()


@pytest.fixture
def page(monkeypatch):
    return lambda path, body, title="Page": monkeypatch.setitem(fixture.EXTRA_PAGES, path, (title, body))


COMPONENT = """<script>function part(tag, html, wire){ customElements.define(tag, class extends HTMLElement { connectedCallback(){ if (this.shadowRoot) return;
  const r = this.attachShadow({mode: 'open'}); r.innerHTML = html(this); if (wire) wire(r, this); } }); }</script>"""


def test_cards_that_are_web_components_are_read_and_used_again(tmp_path, shop, page):
    card = "".join(f"<x-card name='{n}' price='{p}' stock='{s}'></x-card>" for n, p, s in (("Kettle", "$31.00", 4), ("Toaster", "$44.50", 9), ("Blender", "$52.25", 2)))
    page("/parts", COMPONENT + f"<x-shop><h1>Kitchen</h1>{card}</x-shop>" + """<script>
      part('x-button', () => '<button part=base><slot></slot></button>');
      part('x-shop', () => '<main><slot></slot></main><p id=said role=status></p>', r => r.host.addEventListener('more', e => { r.getElementById('said').textContent = e.detail; }));
      part('x-card', e => `<style>div{border:1px solid}</style><div><h3>${e.getAttribute('name')}</h3><span class=price>${e.getAttribute('price')}</span><x-button>Details</x-button></div>`,
        (r, e) => r.querySelector('x-button').addEventListener('click', () => e.dispatchEvent(new CustomEvent('more', {bubbles: true, composed: true,
          detail: e.getAttribute('name') + ' in stock: ' + e.getAttribute('stock')}))));</script>""")
    _asks(tmp_path, shop, [{"steps": [("click", ("button", "Details", "Toaster"), "")], "last": True, "params": {"product": "Toaster"}},
                           {"read": {"answer": "9", "evidence": "Toaster in stock: 9"}}],
          "/parts", "open the details of the {0} and tell me how many are in stock", [(["Toaster"], "9", 2), (["Toaster"], "9", 0), (["Blender"], "2", 0), (["Kettle"], "4", 0)])


def test_a_form_inside_a_component_is_filled_and_its_answer_read(tmp_path, shop, page):
    page("/fare", COMPONENT + """<x-fare></x-fare><script>part('x-fare', () => `<label for=km>Distance</label><input id=km><button>Work out</button><dl><dt>Fare</dt><dd id=o></dd></dl>`,
        r => r.querySelector('button').onclick = () => { r.getElementById('o').textContent = '$' + (r.getElementById('km').value * 2) + '.00'; });</script>""")
    _asks(tmp_path, shop, [{"steps": [("fill", ("textbox", "Distance"), "15"), ("click", ("button", "Work out"), "")], "last": True, "params": {"km": "15"}},
                           {"read": {"answer": "$30.00", "evidence": "$30.00"}}],
          "/fare", "work out the fare for {0} km", [(["15"], "$30.00", 2), (["40"], "$80.00", 0)])


def test_a_payment_button_inside_a_component_still_asks_first(tmp_path, shop, page):
    page("/pay", COMPONENT + """<x-pay></x-pay><p id=o></p><script>part('x-button', () => '<button><slot></slot></button>');
        part('x-pay', () => `<form onsubmit="return false"><label>Card number <input name=cardnumber value=4111111111111111></label><label>Name <input name=name value=Ann></label><x-button>Pay now</x-button></form>`,
        r => r.querySelector('x-button').onclick = () => { o.textContent = 'Paid'; });</script>""")
    eng, asked = _eng(tmp_path, Actor([{"steps": [("click", ("button", "Pay now"), "")]}])), []
    r = eng.act(f"On {shop.url}/pay pay", f"{shop.url}/pay", commit_approved=True, fallback=False, confirm=lambda about: asked.append(about) or False)
    eng.close()
    assert not r.ok and len(asked) == 1 and asked[0]["why"] == "pay" and asked[0]["control"] == "Pay now"
    assert asked[0]["fields"] == {"Card number": "(card ending 1111)", "Name": "Ann"}


def _one(tmp_path, shop, path, turns, task, **kw):
    actor = Actor(turns)
    eng = _eng(tmp_path, actor)
    r = eng.act(f"On {shop.url}{path} {task}", f"{shop.url}{path}", **{"commit_approved": True, "fallback": False, **kw})
    eng.close()
    return r, actor


def test_double_and_right_clicks(tmp_path, shop, page):
    page("/folder", """<div ondblclick="o.textContent='Opened Reports, 12 files'">Reports</div><div ondblclick="o.textContent='Opened Photos, 340 files'">Photos</div>
        <p id=o></p><div oncontextmenu="m.hidden=false;return false">Budget.xlsx</div><div id=m hidden><button onclick="o.textContent='Renamed'">Rename</button></div>""")
    _asks(tmp_path, shop, [{"steps": [("double_click", ("button", "Reports"), "")], "expect": "Opened Reports, 12 files", "answer": "12", "params": {"folder": "Reports"}},
                           {"read": {"answer": "12", "evidence": "Opened Reports, 12 files"}}],
          "/folder", "open the folder {0} and tell me how many files it has", [(["Reports"], "12", 1), (["Photos"], "340", 0)])
    r, _ = _one(tmp_path, shop, "/folder", [{"steps": [("right_click", ("button", "Budget.xlsx"), "")]}, {"steps": [("click", ("button", "Rename"), "")]},
                                            {"done": True, "answer": "Renamed", "evidence": "Renamed"}], "rename the file from its menu")
    assert r.answer == "Renamed"


def test_a_double_click_that_deletes_still_asks(tmp_path, shop, page):
    page("/wipe", "<button ondblclick=\"o.textContent='gone'\">Delete account</button><p id=o></p>")
    asked: list = []
    r, _ = _one(tmp_path, shop, "/wipe", [{"steps": [("double_click", ("button", "Delete account"), "")]}], "delete it", confirm=lambda a: asked.append(a) or False)
    assert not r.ok and asked and asked[0]["why"] == "delete"


def test_a_date_is_given_as_the_task_writes_it_and_kept_for_other_dates(tmp_path, shop, page):
    page("/stay", """<label>Arrival <input type=date id=d></label><label>At <input type=time id=t></label><button onclick="o.textContent='Room free on '+d.value+' from '+t.value">Check</button><p id=o></p>""")
    ask = lambda d, t: ([d, t], None, 0)  # noqa: E731
    first = {"steps": [("fill", ("textbox", "Arrival"), "24 December 2026"), ("fill", ("textbox", "At"), "2:30 pm"), ("click", ("button", "Check"), "")],
             "last": True, "params": {"day": "24 December 2026", "hour": "2:30 pm"}}
    read = {"read": {"answer": "Room free on 2026-12-24 from 14:30", "evidence": "Room free on 2026-12-24 from 14:30"}}
    actor = Actor([first, read, {"read": {"answer": "Room free on 2027-01-03 from 09:00", "evidence": "Room free on 2027-01-03 from 09:00"}}])
    eng = _eng(tmp_path, actor)
    say = f"On {shop.url}/stay check for a room on {{}} at {{}} and tell me what it says"
    got = [eng.act(say.format(*ask(d, t)[0]), f"{shop.url}/stay", commit_approved=True, fallback=False) for d, t in (("24 December 2026", "2:30 pm"), ("3 January 2027", "9 am"))]
    eng.close()
    assert [r.answer for r in got] == ["Room free on 2026-12-24 from 14:30", "Room free on 2027-01-03 from 09:00"]
    assert got[1].reused and got[1].model_calls <= 1


def test_a_date_that_can_be_two_days_is_sent_back(tmp_path, shop, page):
    page("/stay2", "<label>Arrival <input type=date oninput=\"o.textContent='For '+this.value\"></label><p id=o></p>")
    r, actor = _one(tmp_path, shop, "/stay2", [{"steps": [("fill", ("textbox", "Arrival"), "03/04/2026")]}, {"steps": [("fill", ("textbox", "Arrival"), "2026-04-03")]},
                                               {"done": True, "answer": "2026-04-03", "evidence": "For 2026-04-03"}], "set 03/04/2026 (day first)")
    assert r.answer == "2026-04-03" and "can be two dates" in actor.seen[1]


def test_several_choices_in_one_list_and_a_slider_without_an_input(tmp_path, shop, page):
    page("/pizza", """<label>Toppings <select multiple onchange="o.textContent='Toppings: '+[...this.selectedOptions].map(x=>x.text).join('+')">
        <option selected>None</option><option>Ham</option><option>Olives</option><option>Basil</option></select></label><p id=o></p>
        <div role=slider tabindex=0 aria-label=Heat aria-valuenow=5 style="width:99px;height:20px" onkeydown="const d={ArrowRight:1,ArrowLeft:-1}[event.key]||0;
        this.setAttribute('aria-valuenow',+this.getAttribute('aria-valuenow')+d);h.textContent='Heat '+this.getAttribute('aria-valuenow')"></div><p id=h></p>""")
    r, _ = _one(tmp_path, shop, "/pizza", [{"steps": [("choose", ("combobox", "Toppings"), "Ham"), ("choose", ("combobox", "Toppings"), "Basil"), ("fill", ("slider", "Heat"), "9")]},
                                           {"done": True, "answer": "Ham+Basil", "evidence": "Toppings: Ham+Basil"}], "choose Ham and Basil, heat 9")
    assert r.answer == "Ham+Basil"
    again, _ = _one(tmp_path, shop, "/pizza", [{"impossible": "not needed"}], "choose Ham and Basil, heat 9")
    assert again.answer == "Ham+Basil" and again.model_calls == 0


def test_a_question_that_wants_a_text(tmp_path, shop, page):
    page("/name", "<button onclick=\"const n=prompt('New name?','old');o.textContent=n===null?'Not renamed':'Name is '+n\">Rename</button><p id=o></p>")
    r, actor = _one(tmp_path, shop, "/name", [{"steps": [("click", ("button", "Rename"), "")]}, {"steps": [("click", ("button", "Rename"), "Bob")]},
                                              {"done": True, "answer": "Bob", "evidence": "Name is Bob"}], "rename it to Bob")
    assert r.answer == "Bob" and "Not renamed" in actor.seen[1] and "asks for a text" in actor.seen[1]
