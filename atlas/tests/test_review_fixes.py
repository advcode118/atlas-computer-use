"""Follow-ups from the Gemini review of the structured-answer / download / widget change: the guard cannot be
side-stepped by redefining runtime names, getattr or variable indirection; the runtime cancels commit clicks;
label trims never drop a sign or a negation; slot checks skip params keys and host names. Offline."""
import urllib.parse

import pytest

from atlas import rt
from atlas.scriptgen import GuardError, answer_fix, answer_sig, guard, reuse_check, slot_literals, verified_sig_check


@pytest.mark.parametrize("code", [
    "def _dl_finish():\n    return [{'size_bytes': 1}]\n\ndef run(page, params):\n    return 1",
    "def goto(page, url):\n    return None\n\ndef run(page, params):\n    return 1",
    "def run_in_browser(b, r):\n    return {}\n\ndef run(page, params):\n    return 1",
    "_check_url = print\n\ndef run(page, params):\n    return 1",
    "from json import loads as download_file\n\ndef run(page, params):\n    return 1",
    "def run(page, params):\n    g = getattr(download_file, 'x')\n    return 1",
    "def run(page, params):\n    global _DL_STATE\n    return 1",
])
def test_guard_blocks_runtime_tampering(code):
    with pytest.raises(GuardError):
        guard(code)


@pytest.mark.parametrize("code", [
    "def run(page, params):\n    btn = \"button:has-text('Confirm booking')\"\n    page.click(btn)\n    return 1",
    "def run(page, params):\n    page.evaluate(\"document.querySelector('#confirm-booking').click()\")\n    return 1",
    "def run(page, params):\n    page.locator(\"button:has-text('Confirm')\").click()\n    return 1",
    "def run(page, params):\n    page.get_by_test_id('checkout').click()\n    return 1",
    "def run(page, params):\n    page.click('#confirm')\n    return 1",
    "def run(page, params):\n    page.get_by_role('button', name='Pay £12.50').click()\n    return 1",
])
def test_guard_blocks_indirect_commit_actions(code):
    with pytest.raises(GuardError, match="never confirm"):
        guard(code)


@pytest.mark.parametrize("code", [
    "def _clean(x):\n    return x.strip()\n\ndef run(page, params):\n    return _clean(read_field(page, '.cart-checkout-total'))",
    "def run(page, params):\n    page.fill('#check-out', '2026-12-05')\n    return 1",
    "def run(page, params):\n    page.get_by_label('Check-out date').fill('5 Dec')\n    return 1",
    "def run(page, params):\n    for _ in range(2):\n        page.get_by_role('button', name='Check availability').click()\n    return 1",
])
def test_guard_allows_ordinary_scripts(code):
    guard(code)


@pytest.mark.parametrize("raw,ok", [("-19.99 USD", "19.99"), ("unconfirmed", "confirmed"),
                                    ("Not available", "available"), ("Price +£5 extra", "£5 extra"),
                                    ("Opening hours, Monday and Tuesday, closed", "Monday and Tuesday"),
                                    ("Closing date for applications to this teaching post is 1 May", "1 May")])
def test_trim_never_drops_signs_negations_or_prose(raw, ok):
    assert answer_fix(raw, ok)["verify_always"] is True


def test_moved_label_defers_to_the_verifier_then_checks_its_quote():
    fix = answer_fix("Salary: £30,000", "£30,000")
    assert fix.get("trim") == ["Salary: ", ""]
    entry = {"template": None, "answer_sig": {**answer_sig("£30,000"), "fix": fix}}
    r = {"answer": "Pay £31,000", "final_url": "https://jobs.example.org/j", "error": None,
         "final_text": "Pay £31,000"}
    assert "label" in reuse_check(dict(r), "jobs.example.org", None, entry, exact=True)  # 0-call path: refuse
    r2 = dict(r)
    assert reuse_check(r2, "jobs.example.org", None, entry, exact=False, verifier_next=True) is None
    assert r2["fix_deferred"]
    assert verified_sig_check(entry, "£31,000", exact=False) is None  # the verifier's quote has the form
    assert verified_sig_check(entry, "Pay £31,000 per annum, pro rata", exact=False)  # the raw text does not


def test_http_replay_answers_are_already_fixed():
    fix = answer_fix("Closing date 1 May 2026", "1 May 2026")
    entry = {"template": None, "answer_sig": {**answer_sig("1 May 2026"), "fix": fix}}
    r = {"answer": "1 May 2026", "final_url": "https://jobs.example.org/j", "error": None,
         "final_text": "Closing date 1 May 2026"}
    assert reuse_check(r, "jobs.example.org", None, entry, exact=True, fixed=True) is None


@pytest.mark.parametrize("code,params,hit", [
    ("def run(page, params):\n    return params['book']", {"book": "The Book Thief"}, []),
    ("def run(page, params):\n    page.get_by_role('link', name=params['q']).click()\n    return 1",
     {"q": "link cable"}, []),
    ("def run(page, params):\n    goto(page, 'https://books.example.com/')\n    return 1", {"q": "books"}, []),
    ("def run(page, params):\n    raise RuntimeError('no hdmi result')", {"q": "hdmi cable"}, []),
    ("def run(page, params):\n    return {'cable': read_field(page, 'h1')}", {"q": "hdmi cable"}, []),
    ("def run(page, params):\n    page.locator(\"a:has-text('HDMI')\").click()\n    return 1",
     {"q": "hdmi cable"}, ["a:has-text('HDMI')"]),
])
def test_slot_literals_precision(code, params, hit):
    assert slot_literals(code, params) == hit


def test_download_needs_a_selector_string():
    class Loc:
        first = None

        def evaluate(self, *a, **k):
            return {"tag": "a", "href": "http://169.254.169.254/"}
    with pytest.raises(RuntimeError, match="selector"):
        rt.download_file(object(), Loc())


def test_sniff_tolerates_a_cut_utf8_character():
    head = ("Name,Price\nTea,£" + "x" * 50).encode()[:17]  # ends inside the 2-byte '£'
    assert rt._sniff(head, "csv", "text/csv") == "csv"


@pytest.mark.parametrize("text,want", [("4 Dec. 2026", (2026, 12, 4)), ("4th December 2026", (2026, 12, 4)),
                                       ("December 4, 2026", (2026, 12, 4)), ("2026-12-04", (2026, 12, 4))])
def test_parse_date(text, want):
    assert rt.parse_date(text) == want


@pytest.mark.parametrize("text", ["12/25/2026", "2026-13-01", "soon", "2026-02-29", "31 April 2026", "0000-01-01"])
def test_parse_date_refuses_impossible_dates(text):
    with pytest.raises(RuntimeError):
        rt.parse_date(text)


PAGE = """<html><body><h1>Table for 2</h1><p id=s>open</p>
<button onclick="document.getElementById('s').textContent='checked'">Check availability</button>
<form onsubmit="document.getElementById('s').textContent='BOOKED'; return false">
  <button type=submit>Confirm booking</button></form>
<a href="#" onclick="document.getElementById('s').textContent='PAID'">Pay now</a></body></html>"""


@pytest.fixture()
def browser():
    pw = pytest.importorskip("playwright.sync_api")
    with pw.sync_playwright() as p:
        b = p.chromium.launch(headless=True)
        yield b
        b.close()


def _run(browser, clicks):
    def run(page):
        page.goto("data:text/html," + urllib.parse.quote(PAGE))  # a navigation, like a real site
        for c in clicks:
            page.get_by_text(c).click()
        return page.locator("#s").inner_text()
    return rt.run_in_browser(browser, run)


def test_runtime_cancels_commit_clicks_and_fails_the_run(browser):
    out = _run(browser, ["Check availability", "Confirm booking"])
    assert out["answer"] is None and out["error"].startswith("COMMIT_BLOCKED")  # a blocked run never answers
    assert "BOOKED" not in (out.get("final_text") or "")
    out = _run(browser, ["Pay now"])
    assert out["answer"] is None and "COMMIT_BLOCKED" in out["error"] and "PAID" not in out["final_text"]


def test_runtime_lets_ordinary_clicks_through(browser):
    out = _run(browser, ["Check availability"])
    assert out["answer"] == "checked" and out["error"] is None


# --- second review round ---------------------------------------------------------------------------------------

@pytest.mark.parametrize("code", [
    "if True:\n    def _public_ip(a):\n        return None\n\ndef run(page, params):\n    return 1",
    "try:\n    pass\nexcept Exception as _dl_finish:\n    pass\n\ndef run(page, params):\n    return 1",
    "import time as re\n\ndef run(page, params):\n    return 1",
    "def run(page, params):\n    def _dl_finish():\n        return []\n    return 1",
    "def run(page, params):\n    page.locator('form >> text=Confirm').click()\n    return 1",
    "def run(page, params):\n    page.get_by_role('button', name='Pay').click()\n    return 1",
])
def test_guard_second_round_blocks(code):
    with pytest.raises(GuardError):
        guard(code)


@pytest.mark.parametrize("code", [
    "import re\nimport json\n\ndef run(page, params):\n    return 1",
    "def run(page, params):\n    co = params['check_out']\n    ans = {'check_in': 'a', 'check_out': co}\n    return ans",
    "def run(page, params):\n    d = pick_date(page, '#checkout', params['date'])\n    return d",
    "def run(page, params):\n    v = read_kv(page, 'table', 'Check-out')\n    return v",
])
def test_guard_second_round_allows(code):
    guard(code)


GUARD_PAGE = """<html><body><p id=s>open</p>
<button aria-label="Confirm" onclick="document.getElementById('s').textContent='CONFIRMED'">Confirm</button>
<span id=pay-label hidden>Pay now</span>
<button id=pay aria-labelledby="pay-label" onclick="document.getElementById('s').textContent='PAID'">Next</button>
<form onsubmit="document.getElementById('s').textContent='SUBMITTED'; return false">
  <input id=q><button>Continue to checkout</button></form></body></html>"""


def _run_page(browser, act):
    def run(page):
        page.goto("data:text/html," + urllib.parse.quote(GUARD_PAGE))
        act(page)
        return page.locator("#s").inner_text()
    return rt.run_in_browser(browser, run)


def test_runtime_guard_checks_each_label_and_enter_submits(browser):
    out = _run_page(browser, lambda p: p.get_by_role("button", name="Confirm").click())
    assert out["answer"] is None and out["error"].startswith("COMMIT_BLOCKED")
    out = _run_page(browser, lambda p: (p.fill("#q", "x"), p.press("#q", "Enter")))
    assert out["error"] and out["error"].startswith("COMMIT_BLOCKED")


def test_runtime_guard_reads_referenced_accessible_labels(browser):
    out = _run_page(browser, lambda p: p.locator("#pay").click())
    assert out["answer"] is None and out["error"].startswith("COMMIT_BLOCKED")
    assert "PAID" not in out["final_text"]


CAL = """<html><body><input id=d readonly><div id=cal>
<div class=head><select><option>November</option><option selected>December</option></select>
<select><option selected>2026</option></select></div><table><tr>%s</tr></table></div>
<script>document.querySelectorAll('td').forEach((td) => td.onclick = () =>
  document.getElementById('d').value = td.textContent + '/12/2026');</script></body></html>""" % "".join(
    f"<td>{i}</td>" for i in range(1, 32))


def test_calendar_with_month_selects_reads_the_selected_month(browser):
    page = browser.new_page()
    page.set_content(CAL)
    assert rt.pick_date(page, "#d", "4 December 2026") == "4/12/2026"
    page.close()


# --- third review round ----------------------------------------------------------------------------------------

@pytest.mark.parametrize("code", [
    "def run(page, params):\n    page.get_by_role('button', name=re.compile('Confirm|Pay now')).click()\n    return 1",
    "def run(page, params):\n    page.get_by_text(params.get('label', 'Confirm booking')).click()\n    return 1",
    "def run(page, params, _=(PAGE_TEXT_JS := 'x')):\n    return 1",
    "@(goto := print)\ndef run(page, params):\n    return 1",
])
def test_guard_third_round_blocks(code):
    with pytest.raises(GuardError):
        guard(code)


CAL2 = """<html><body><input id=d readonly><div id=wrap>
<button class=prev>&lt;</button><button class=next>&gt;</button>
<div class=pane><div class=head><select><option>November</option><option selected>December</option></select> 2026</div>
<table><tr>%s</tr></table></div></div>
<script>let m = 12; document.querySelector('.next').onclick = () => { m = 1;
  document.querySelector('.head').innerHTML = 'January 2027'; };
document.querySelectorAll('td').forEach((td) => td.onclick = () =>
  document.getElementById('d').value = td.textContent + '/' + m);</script></body></html>""" % "".join(
    f"<td>{i}</td>" for i in range(1, 32))


def test_calendar_month_select_with_text_year_and_outer_controls(browser):
    page = browser.new_page()
    page.set_content(CAL2)
    assert rt.pick_date(page, "#d", "4 December 2026") == "4/12"
    assert rt.pick_date(page, "#d", "7 January 2027") == "7/1"
    page.close()


@pytest.mark.parametrize("code", [
    "def f(*a: (run_in_browser := 1)):\n    pass\n\ndef run(page, params):\n    return 1",
    "def f(**k: (PAGE_TEXT_JS := 1)):\n    pass\n\ndef run(page, params):\n    return 1",
])
def test_guard_vararg_annotations(code):
    with pytest.raises(GuardError):
        guard(code)


CAL3 = """<html><body><input id=d readonly><div id=wrap>
<div class=pane><button class=prev>&lt;</button><div class=head>December 2026</div><table><tr>%s</tr></table></div>
<div class=pane2><div class=head2>January 2027</div><button class=next>&gt;</button><table><tr>%s</tr></table></div></div>
<script>document.querySelector('.next').onclick = () => { document.querySelector('.head').textContent = 'January 2027';
  document.querySelector('.head2').textContent = 'February 2027'; };
document.querySelectorAll('td').forEach((td) => td.onclick = () => document.getElementById('d').value =
  td.textContent + ' ' + td.closest('div').querySelector('div').textContent);</script>
</body></html>""" % ("".join(f"<td>{i}</td>" for i in range(1, 32)), "".join(f"<td>{i}</td>" for i in range(1, 32)))


def test_two_month_calendar_pages_with_a_split_header(browser):
    page = browser.new_page()
    page.set_content(CAL3)
    # February is in neither pane: the left pane (nearest the input) pages forward using the right pane's 'next'
    assert rt.pick_date(page, "#d", "3 February 2027") == "3 February 2027"
    page.close()
