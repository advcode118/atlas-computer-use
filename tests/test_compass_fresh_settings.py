"""A repeated form route that ran with the saved task's settings must not leave stale calculated inputs when the model takes over."""
from __future__ import annotations

import re
from typing import Any

import pytest

from benchmarks.actions_v1 import fixture
from tests.test_compass_actions import Actor, _eng

pytestmark = pytest.mark.filterwarnings("ignore")

LOAN_CALC = """<h1>Loan Calculator</h1>
<label for=pv>Loan Amount?:</label><input id=pv type=tel value="32500">
<label for=n>Number of Payments? (#):</label><input id=n type=tel value="48">
<label for=r>Annual Interest Rate?:</label><input id=r type=tel value="4.5">
<label for=pmt>Payment Amount?:</label><input id=pmt type=tel value="0">
<label for=cmp>Compounding?:</label><select id=cmp><option>Monthly</option><option>Quarterly</option><option>Semiannually</option></select>
<label for=amort>Amortization Method?:</label><select id=amort><option>Normal</option><option>Fixed Principal</option></select>
<label for=ti>Total Interest:</label><input id=ti type=tel value="0.00" disabled>
<label for=tpi>Total Principal &amp; Interest:</label><input id=tpi type=tel value="0.00" disabled>
<button id=calc type=button onclick="calc()">Calculate</button>
<script>
function calc() {
  const pv = parseFloat(document.getElementById('pv').value.replace(/[^0-9.]/g, '')) || 0;
  const n = parseInt(document.getElementById('n').value, 10) || 0;
  const rate = parseFloat(document.getElementById('r').value.replace(/[^0-9.]/g, '')) || 0;
  let pmt = parseFloat(document.getElementById('pmt').value.replace(/[^0-9.]/g, '')) || 0;
  const cmp = document.getElementById('cmp').value;
  const amort = document.getElementById('amort').value;
  const rm = cmp === 'Semiannually' ? Math.pow(1 + rate / 200, 1 / 6) - 1
           : cmp === 'Quarterly' ? Math.pow(1 + rate / 400, 1 / 3) - 1
           : rate / 1200;
  let interest = 0;
  if (amort === 'Normal') {
    if (pmt === 0) {
      pmt = Math.round((pv * rm / (1 - Math.pow(1 + rm, -n))) * 100) / 100;
      document.getElementById('pmt').value = pmt.toFixed(2);
    }
    let bal = pv;
    for (let i = 0; i < n; i++) {
      const intr = Math.round(bal * rm * 100) / 100;
      interest += intr;
      const prin = i < n - 1 ? Math.round((pmt - intr) * 100) / 100 : bal;
      bal = Math.round((bal - prin) * 100) / 100;
    }
  } else {
    let fixedP = pmt;
    if (fixedP === 0) {
      fixedP = Math.round((pv / n) * 100) / 100;
      document.getElementById('pmt').value = fixedP.toFixed(2);
    }
    let bal = pv;
    for (let i = 0; i < n && bal > 0; i++) {
      const intr = Math.round(bal * rm * 100) / 100;
      interest += intr;
      const prin = (pmt === 0 && i === n - 1) ? bal : Math.min(bal, fixedP);
      bal = Math.round((bal - prin) * 100) / 100;
    }
  }
  document.getElementById('ti').value = interest.toFixed(2);
  document.getElementById('tpi').value = (pv + interest).toFixed(2);
}
</script>"""


@pytest.fixture
def shop():
    fx = fixture.ShopFixture()
    yield fx
    fx.close()


@pytest.fixture
def page(monkeypatch):
    return lambda path, body, title="Page": monkeypatch.setitem(fixture.EXTRA_PAGES, path, (title, body))


class LoanModel(Actor):
    """Realistic stand-in for the loan calculator: scripts the first visit, routes the second via ``use``,
    and on repair only changes inputs that differ from what the page currently shows (leaving Payment Amount untouched,
    just as the live model did in F1r and P9r)."""

    def __init__(self, turns: list[dict], route_use: dict[str, Any] | None = None, read_reply: dict[str, Any] | None = None):
        super().__init__(turns)
        self.route_use = route_use
        self.read_reply = read_reply
        self.submitted_with_hint: list[str] = []

    def __call__(self, **kw: Any) -> dict[str, Any]:
        tag = kw.get("tag")
        if tag == "act_route":
            use = self.route_use
            self.route_use = None
            return {"json": {"use": use}, "text": "", "usd": 0.001, "attempts": 1}
        if tag == "act_read" and self.read_reply is not None:
            reply, self.read_reply = self.read_reply, None
            self.reads.append(kw["messages"][-1]["content"])
            return {"json": {"result": reply or None}, "text": "", "usd": 0.0005, "attempts": 1}
        if tag == "act" and not self.turns:
            msg = kw["messages"][-1]["content"]
            self.submitted_with_hint.append(msg)
            self.turns.append(self._solve_from_page(msg))
        return super().__call__(**kw)

    @staticmethod
    def _solve_from_page(msg: str) -> dict[str, Any]:
        by_name = {name: val for _, name, val in re.findall(r'\[(\d+)\] (?:textbox|combobox) "([^"]+)"[^\n]*?value="([^"]*)"', msg)}
        want_fill = [("Loan Amount?:", "40000"), ("Number of Payments? (#):", "48"), ("Annual Interest Rate?:", "5.25")]
        want_choose = [("Compounding?:", "Quarterly"), ("Amortization Method?:", "Fixed Principal")]
        steps: list[tuple] = []
        for label, target in want_fill:
            if by_name.get(label) != target:
                steps.append(("fill", ("textbox", label), target))
        for label, target in want_choose:
            if by_name.get(label) != target:
                steps.append(("choose", ("combobox", label), target))
        if steps:
            steps.append(("click", ("button", "Calculate"), ""))
            return {"steps": steps, "params": {"loan_amount": "40000", "payments": "48", "rate": "5.25"}}
        m = re.search(r'Box "Total Interest:": ([0-9.,]+)', msg)
        assert m, f"no Total Interest in:\n{msg}"
        return {"done": True, "answer": m.group(1), "evidence": f'Box "Total Interest:": {m.group(1)}',
                "params": {"loan_amount": "40000", "payments": "48", "rate": "5.25"}}


FIRST_VISIT = [
    {"steps": [
        ("fill", ("textbox", "Loan Amount?:"), "25000"),
        ("fill", ("textbox", "Number of Payments? (#):"), "60"),
        ("fill", ("textbox", "Annual Interest Rate?:"), "6.5"),
        ("choose", ("combobox", "Compounding?:"), "Semiannually"),
        ("click", ("button", "Calculate"), ""),
    ]},
    {"done": True, "answer": "4288.67", "evidence": 'Box "Total Interest:": 4288.67',
     "params": {"loan_amount": "25000", "payments": "60", "rate": "6.5"}},
]

TASK_1 = "Calculate the total interest on a loan of 25000 over 60 monthly payments at a 6.5% annual interest rate with semiannual compounding and normal amortization."
TASK_2 = "What is the total interest paid on a 40000 loan repaid in 48 monthly installments at 5.25% annual interest using quarterly compounding and the Fixed Principal amortization method?"


def test_related_repeat_on_stateful_calculator_starts_fresh_instead_of_keeping_stale_payment(tmp_path, shop, page):
    """Reproduces p22_fincalc_02 (F1r/P9r): replay calculates with Semiannually+Normal, leaving Payment Amount
    non-zero; after act_read declines the result, Compass must start from a fresh page so the calculator solves
    Payment Amount anew (4268.88) instead of keeping the stale payment (3856.16)."""
    page("/loan", LOAN_CALC)
    actor = LoanModel(list(FIRST_VISIT), route_use={"route": "1", "same": True, "values": ["40000", "48", "5.25"]})
    eng = _eng(tmp_path, actor)
    r1 = eng.act(TASK_1, f"{shop.url}/loan", fallback=False)
    assert r1.ok and r1.answer == "4288.67" and r1.learned, r1.metadata

    r2 = eng.act(TASK_2, f"{shop.url}/loan", fallback=False)
    assert r2.ok and r2.answer == "4268.88", (r2.answer, r2.reason, r2.metadata)
    assert actor.submitted_with_hint and "Do not repeat what is already done" not in actor.submitted_with_hint[0]
    assert 'textbox "Payment Amount?:"' in actor.submitted_with_hint[0] and 'value="0"' in [
        ln for ln in actor.submitted_with_hint[0].splitlines() if 'textbox "Payment Amount?:"' in ln
    ][0]

    # The newly learned route replays cleanly without a model on new numbers.
    task_3 = TASK_2.replace("40000", "50000")
    r3 = eng.act(task_3, f"{shop.url}/loan", fallback=False)
    assert r3.ok and r3.answer == "5336.04" and r3.model_calls == 0, (r3.answer, r3.model_calls, r3.metadata)
    eng.close()


def test_like_whole_plan_that_fails_read_starts_fresh_on_stateful_calculator(tmp_path, shop, page):
    """When a `like` plan with whole=True runs Calculate on default Normal amortization and act_read declines,
    Compass must also start fresh so the stale Payment Amount is cleared before the model chooses Fixed Principal."""
    page("/loan", LOAN_CALC.replace("type=tel", "type=text"))
    like_use = {"like": "1", "steps": ["40000", "48", "5.25", "Quarterly", ""],
                "params": ["loan_amount=40000", "payments=48", "rate=5.25"], "whole": True}
    actor = LoanModel(list(FIRST_VISIT), route_use=like_use)
    eng = _eng(tmp_path, actor)
    assert eng.act(TASK_1, f"{shop.url}/loan", fallback=False).answer == "4288.67"

    r2 = eng.act(TASK_2, f"{shop.url}/loan", fallback=False)
    assert r2.ok and r2.answer == "4268.88", (r2.answer, r2.reason, r2.metadata)
    assert actor.submitted_with_hint and 'value="0"' in [
        ln for ln in actor.submitted_with_hint[0].splitlines() if 'textbox "Payment Amount?:"' in ln
    ][0]
    eng.close()


def test_ordinary_and_same_settings_related_repeats_do_not_reload(tmp_path, shop, page):
    """Ordinary repeats and related repeats whose act_read succeeds must not reload or take extra turns."""
    page("/loan", LOAN_CALC)
    actor = LoanModel(
        list(FIRST_VISIT),
        route_use={"route": "1", "same": True, "values": ["40000", "48", "5.25"]},
        read_reply={"answer": "44384.73", "evidence": 'Box "Total Principal & Interest:": 44384.73'},
    )
    eng = _eng(tmp_path, actor)
    assert eng.act(TASK_1, f"{shop.url}/loan", fallback=False).answer == "4288.67"

    # Ordinary template repeat: 0 model calls, 1 page load.
    r_same = eng.act(TASK_1.replace("25000", "30000"), f"{shop.url}/loan", fallback=False)
    assert r_same.ok and r_same.model_calls == 0 and r_same.source == "action_template_replay", r_same.metadata

    # Related question with same settings answered by act_read: no reload, no act turns.
    r_rel = eng.act(
        "What is the total principal and interest on a 40000 loan over 48 monthly payments at 5.25% with semiannual compounding and normal amortization?",
        f"{shop.url}/loan", fallback=False,
    )
    assert r_rel.ok and r_rel.answer == "44384.73" and not actor.submitted_with_hint, (r_rel.answer, r_rel.metadata)
    eng.close()


def test_sends_are_never_reloaded_after_unread_replay(tmp_path, shop, page):
    """A form step that sends a POST must never be reloaded and retried when act_read returns None."""
    def form_html(label: str) -> str:
        return (
            '<h1>Submit Form</h1><label for=item>Item:</label><input id=item value="">'
            '<button id=go type=button onclick="fetch(\'/cart/add\', {method:\'POST\', '
            'headers:{\'Content-Type\':\'application/x-www-form-urlencoded\'}, body:\'id=p1\'}).then(() => {'
            f' document.getElementById(\'out\').textContent = \'{label}: \' + document.getElementById(\'item\').value; }})">Send</button>'
            '<p id=out></p>'
        )

    page("/postform", form_html("Submitted"))
    turns = [
        {"steps": [("fill", ("textbox", "Item:"), "Alpha"), ("click", ("button", "Send"), "")],
         "expect": "Submitted: Alpha", "answer": "Alpha", "params": {"item": "Alpha"}},
        {"done": True, "answer": "Beta", "evidence": "Recorded: Beta", "params": {"item": "Beta"}},
    ]
    actor = Actor(turns)
    eng = _eng(tmp_path, actor)
    r1 = eng.act("Submit Alpha on the form and report the submitted item", f"{shop.url}/postform", commit_approved=True, fallback=False)
    assert r1.ok and r1.answer == "Alpha" and len(shop.writes) == 1, (r1.metadata, shop.writes)

    # Change the output label so replay's answer_spec fails (answer_missing) after the POST; act_read returns None,
    # and the model must see "Recorded: Beta" on the same page without reloading or sending a second POST.
    page("/postform", form_html("Recorded"))
    r2 = eng.act("Submit Beta on the form and report the submitted item", f"{shop.url}/postform", commit_approved=True, fallback=False)
    assert r2.ok and r2.answer == "Beta" and len(shop.writes) == 2, (r2.metadata, shop.writes)
    eng.close()
