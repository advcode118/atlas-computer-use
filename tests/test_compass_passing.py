"""What shows for a moment only, what a copy button copies, and a code asked for one figure at a time."""
from __future__ import annotations

import time

import pytest

from tests.test_compass_actions import Actor, _eng, _on
from tests.test_compass_several import _go, page, shop  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore")

TOAST = """<h1>Drafts</h1><label>Title <input id=t></label><button onclick="setTimeout(() => { const d = document.createElement('div'); d.className = 'Toastify__toast'; d.innerText = 'Saved ' + t.value + ' as draft ' + (4400 + t.value.length);
  document.body.append(d); setTimeout(() => d.remove(), 250); }, 150)">Save</button>"""
SLIDES = """<div aria-live=polite id=s>Kettle $31</div><button id=b>Look</button><script>b.onclick = () => { s.innerHTML = '<p>Toaster $44</p>'; setTimeout(() => s.firstChild.innerText = 'Blender $20', 200); }</script>"""
COPY = "<h1>Install</h1><p>Pick a package</p>" + "".join(f"<div>{n} <button aria-label='Copy {n}' onclick=\"navigator.clipboard.writeText('npm i {n}@{v}').then(() => o.innerText = 'Done')\">Copy</button></div>"
                                                          for n, v in (("zed", "4.4.17"), ("yak", "2.0.1"))) + "<p id=o></p>"
CODE = """<form onsubmit='return false'><p>Code</p>__BOXES__</form><p id=o></p><script>const d = [...document.querySelectorAll('.d')]; d.forEach((x, i) => x.oninput = () => {
  if (__GO__ && x.value.length == x.maxLength && d[i + 1]) d[i + 1].focus(); if (d.every(y => y.value.length == y.maxLength)) o.innerText = 'Opened door ' + d.map(y => y.value).join(''); });</script>"""


def code(boxes, most, go):
    return CODE.replace("__BOXES__", "".join(f"<input class=d maxlength={most} aria-label='Part {i + 1}'>" for i in range(boxes))).replace("__GO__", go)


def test_a_message_that_is_gone_again(tmp_path, shop, page):  # noqa: F811
    page("/drafts", TOAST)
    done = {"last": True, "params": {"title": "Soup"}, "answer": "4404", "evidence": "Saved Soup as draft 4404"}
    eng = _eng(tmp_path, Actor([{"steps": [("fill", ("textbox", "Title"), "Soup"), ("click", ("button", "Save"), "")], **done}, {"done": True, **done}]))
    say = 'save a draft called "{}" and tell me its number'
    r = _go(eng, shop, "/drafts", say.format("Soup"))
    assert r.answer == "4404", (r.reason, r.metadata["trace"]["steps"])
    r = _go(eng, shop, "/drafts", say.format("Dumplings"))
    assert (r.answer, r.model_calls) == ("4409", 0), (r.reason, r.metadata["trace"]["steps"])
    eng.close()


def test_slides_that_went_by_are_not_kept(shop, page):  # noqa: F811
    page("/slides", SLIDES)

    def work(tab):
        n = next(e["i"] for e in tab.observe()["els"] if e["name"] == "Look")
        tab.act("click", f'[data-compass-i="{n}"]')
        time.sleep(0.4)
        assert "Blender $20" in tab.state()[1] and "Toaster" not in tab.state()[1]
    _on(shop, "/slides", work)


def test_what_a_copy_button_copies(tmp_path, shop, page):  # noqa: F811
    page("/install", COPY)
    done = {"last": True, "params": {"package": "zed"}, "answer": "npm i zed@4.4.17", "evidence": "Copied: npm i zed@4.4.17"}
    eng = _eng(tmp_path, Actor([{"steps": [("click", ("button", "Copy zed"), "")], **done}, {"done": True, **done}]))
    say = "copy the install command of {} and give it to me"
    r = _go(eng, shop, "/install", say.format("zed"))
    assert r.answer == "npm i zed@4.4.17", (r.reason, r.metadata["trace"]["steps"])
    r = _go(eng, shop, "/install", say.format("yak"))
    assert (r.answer, r.model_calls) == ("npm i yak@2.0.1", 0), (r.reason, r.metadata["trace"]["steps"])
    eng.close()


@pytest.mark.parametrize("html, first, other", [(code(6, 1, "true"), "493817", "220914"), (code(6, 1, "false"), "493817", "220914"), (code(4, 4, "false"), "4938 1720 5531 9042", "1111-2222-3333-4444")],
                         ids=["goes on", "stays", "fours"])
def test_a_code_in_several_boxes(tmp_path, shop, page, html, first, other):  # noqa: F811
    page("/door", html)
    bare = lambda c: "".join(x for x in c if x.isdigit())  # noqa: E731
    done = {"last": True, "params": {"code": first}, "answer": f"Opened door {bare(first)}", "evidence": f"Opened door {bare(first)}"}
    eng = _eng(tmp_path, Actor([{"steps": [("fill", ("textbox", "Part 1"), first)], **done}, {"done": True, **done}]))
    r = _go(eng, shop, "/door", f"open the door with the code {first} and tell me what it says")
    assert bare(first) in str(r.answer), (r.reason, r.metadata["trace"]["steps"])
    r = _go(eng, shop, "/door", f"open the door with the code {other} and tell me what it says")
    assert bare(other) in str(r.answer), (r.answer, r.reason, r.metadata["trace"]["steps"])
    eng.close()


def test_stars_go_by_what_they_say(shop, page):  # noqa: F811
    page("/rate", "<fieldset>" + "".join(f"<input type=radio name=r id=r{i} style='position:absolute;opacity:0' onchange=\"o.innerText='Rated {i}'\"><label for=r{i} title='{i} stars'>&#9733;</label>"
                                       for i in range(1, 6)) + "</fieldset><p id=o></p>")

    def work(tab):
        n = next(e["i"] for e in tab.observe()["els"] if e["name"] == "4 stars")
        tab.act("check", f'[data-compass-i="{n}"]')
        assert "Rated 4" in tab.state()[1]
    _on(shop, "/rate", work)


@pytest.mark.parametrize("box, typed, shows", [
    ("<label>Phone <input id=m></label><script>let d = ''; const draw = () => { m.value = d && '(' + d.slice(0, 3) + ') ' + d.slice(3, 6) + '-' + d.slice(6); o.innerText = 'Phone ' + m.value; };"
     "m.onkeydown = e => { if (/^\\d$/.test(e.key)) d += e.key; else if (e.key == 'Backspace') d = d.slice(0, -1); else if (e.key == 'Delete') d = ''; else return; e.preventDefault(); draw(); }; m.oninput = draw;</script>",
     "2025550143", "Phone (202) 555-0143"),
    ("<label>Amount <input id=m></label><script>m.oninput = () => { n = (window.n || 0) + 1; m.value = '$' + (+m.value.replace(/\\D/g, '')).toLocaleString('en-US'); o.innerText = m.value + ' in ' + n; }</script>", "12500", "$12,500 in 1")])
def test_a_box_that_goes_by_the_keys(shop, page, box, typed, shows):  # noqa: F811
    page("/mask", "<p id=o></p>" + box)

    def work(tab):
        n = next(e["i"] for e in tab.observe()["els"] if e["role"] == "textbox")
        tab.act("fill", f'[data-compass-i="{n}"]', typed)
        assert shows in tab.state()[1], tab.state()[1]
    _on(shop, "/mask", work)


def test_the_marks_a_box_puts_in_itself(tmp_path, shop, page):  # noqa: F811
    page("/pay", "<label>Amount <input id=m></label><button onclick=\"o.innerText = 'Paid ' + m.value + ' to Ann, fee ' + m.value.length\">Work it out</button><p id=o></p>"
         "<script>m.oninput = () => { m.value = '$' + (+m.value.replace(/\\D/g, '')).toLocaleString('en-US'); }</script>")
    done = {"last": True, "params": {"amount": "12500"}, "answer": "7", "evidence": "Paid $12,500 to Ann, fee 7"}
    eng = _eng(tmp_path, Actor([{"steps": [("fill", ("textbox", "Amount"), "12500"), ("click", ("button", "Work it out"), "")], **done}, {"done": True, **done}]))
    say = "tell me the fee for {}"
    r = _go(eng, shop, "/pay", say.format("12500"))
    assert r.answer == "7", (r.reason, r.metadata["trace"]["steps"])
    for amount, fee in (("990", "4"), ("1,250,000", "10")):
        r = _go(eng, shop, "/pay", say.format(amount))
        assert (r.answer, r.model_calls) == (fee, 0), (amount, r.reason, r.metadata["trace"]["steps"])
    eng.close()
