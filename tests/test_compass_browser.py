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
