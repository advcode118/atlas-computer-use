"""Structured multi-field answers (every field grounded on its own), download evidence, label trims on replay,
hard-coded slot words, and the never-commit guard. Offline: fake browser, fake model."""
import pytest

from atlas import scriptgen as sg
from atlas import store
from atlas.scriptgen import (GuardError, answer_fix, answer_sig, apply_quote, grounding, guard, reuse_check,
                             sig_mismatch, slot_literals)

JOB = ("Teacher of Maths\nSt Example School, London\nSalary\nMPS/UPS + Inner London\nClosing date\n"
       "1 December 2026 at 9am")


def run(ans, text=JOB, **kw):
    return {"answer": ans, "final_url": "https://jobs.example.gov.uk/jobs/teacher-of-maths", "final_text": text,
            "error": None, "requests": [], **kw}


FIELDS = {"job_title": "Teacher of Maths", "school": "St Example School, London",
          "salary": "MPS/UPS + Inner London", "closing_date": "1 December 2026 at 9am"}


def test_every_field_grounded_passes():
    assert grounding(run(dict(FIELDS)), "jobs.example.gov.uk") is None


def test_one_ungrounded_field_of_four_fails():
    bad = {**FIELDS, "salary": "£45,000"}  # plausible, but not on the page
    why = grounding(run(bad), "jobs.example.gov.uk")
    assert why and "salary" in why


@pytest.mark.parametrize("ans", [{}, {"a": ""}, {"a": None}, {"a": ["x"]}, {"": "Teacher of Maths"},
                                 {f"f{i}": "Teacher of Maths" for i in range(13)}])
def test_malformed_structured_answers_fail(ans):
    assert grounding(run(ans), "jobs.example.gov.uk")


def test_structured_answer_off_site_fails():
    r = {**run(dict(FIELDS)), "final_url": "https://evil.example.com/x"}
    assert "off-site" in grounding(r, "jobs.example.gov.uk")


def test_clean_answer_turns_numbers_into_text():
    assert sg.clean_answer({"size_bytes": 556288, "ok": True}) == {"size_bytes": "556288", "ok": True}


DL = {"filename": "N1_1026.pdf", "extension": "pdf", "file_type": "pdf", "content_type": "application/pdf",
      "size_bytes": 556288, "sha256": "ab" * 32}


def test_download_values_ground_fields_not_on_the_page():
    r = {"answer": {"filename": "N1_1026.pdf", "file_type": "pdf", "size_bytes": "556288"},
         "final_url": "https://www.example.gov.uk/government/publications/form-n1", "final_text": "Form N1",
         "error": None, "downloads": [DL]}
    assert grounding(r, "www.example.gov.uk") is None
    r["answer"]["size_bytes"] = "556289"  # one byte off: not what Atlas measured, not on the page
    assert "size_bytes" in grounding(r, "www.example.gov.uk")
    del r["downloads"]  # no recorded download: the same values are ungrounded
    r["answer"]["size_bytes"] = "556288"
    assert grounding(r, "www.example.gov.uk")


def test_download_values_must_match_exactly_not_as_a_substring():
    r = {"answer": "5562", "final_url": "https://www.example.gov.uk/p", "final_text": "Form", "error": None,
         "downloads": [DL]}
    assert grounding(r, "www.example.gov.uk")


def test_empty_download_size_is_grounded():
    r = run({"size_bytes": "0"}, text="Form N1", downloads=[{**DL, "size_bytes": 0}])
    assert grounding(r, "jobs.example.gov.uk") is None


def test_verifier_field_quotes_replace_only_grounded_values():
    r = run({**FIELDS, "closing_date": "Closing date 1 December 2026 at 9am"},
            text=JOB.replace("Closing date\n", "Closing date "))
    apply_quote(r, {"verdict": "pass", "answer_fields": {"closing_date": "1 December 2026 at 9am",
                                                          "salary": "£99,999", "nope": "x"}})
    assert r["answer"]["closing_date"] == "1 December 2026 at 9am"
    assert r["answer"]["salary"] == FIELDS["salary"] and "nope" not in r["answer"]


def test_structured_form_and_fix_per_field():
    sig = {**answer_sig(FIELDS), "fix": answer_fix(FIELDS, FIELDS)}
    assert set(sig["fields"]) == set(FIELDS) and sig["fix"]["verify_always"] is False
    assert sig_mismatch(sig, dict(FIELDS), exact=True) is None
    assert "fields changed" in sig_mismatch(sig, {"job_title": "x"}, exact=True)
    assert sig_mismatch(sig, "Teacher of Maths", exact=True)
    assert sig_mismatch(answer_sig("£1.00"), {"a": "£1.00"}, exact=True)


def test_label_trim_is_reapplied_on_replay_and_refused_when_the_label_moves():
    fix = answer_fix("Closing date 1 December 2026 at 9am", "1 December 2026 at 9am")
    entry = {"template": None, "answer_sig": {**answer_sig("1 December 2026 at 9am"), "fix": fix}}
    r = run("Closing date 1 December 2026 at 9am", text=JOB.replace("Closing date\n", "Closing date "))
    assert reuse_check(r, "jobs.example.gov.uk", None, entry, exact=True) is None
    assert r["answer"] == "1 December 2026 at 9am"
    r2 = run("Deadline 1 December 2026 at 9am", text="Deadline 1 December 2026 at 9am")
    assert "label" in reuse_check(r2, "jobs.example.gov.uk", None, entry, exact=True)


def test_structured_trim_per_field():
    raw = {"cart_total": "Total £1.00 GBP incl. VAT", "item_name": "HDMI Cable 1m"}
    ok = {"cart_total": "£1.00", "item_name": "HDMI Cable 1m"}
    fix = answer_fix(raw, ok)
    assert fix["verify_always"] is False and fix["fields"]["cart_total"]["trim"] == ["Total ", " GBP incl. VAT"]
    entry = {"template": None, "answer_sig": {**answer_sig(ok), "fix": fix}}
    r = {"answer": dict(raw), "final_url": "https://shop.example.com/cart", "error": None,
         "final_text": "HDMI Cable 1m £1.00 Total £1.00 GBP incl. VAT"}
    assert reuse_check(r, "shop.example.com", None, entry, exact=True) is None and r["answer"] == ok


@pytest.mark.parametrize("code,params,hit", [
    ("def run(page, params):\n    ok = [w for w in ['hdmi'] if w]\n    return 1", {"query": "hdmi cable"}, ["hdmi"]),
    ("def run(page, params):\n    page.get_by_text('London Kensington').click()\n    return 1",
     {"location": "London"}, ["London Kensington"]),
    ("def run(page, params):\n    goto(page, 'https://w.org/wiki/Ada_Lovelace')\n    return 1",
     {"name": "Ada Lovelace"}, ["https://w.org/wiki/Ada_Lovelace"]),
    ("def run(page, params):\n    return read_field(page, '.suit')", {"kind": "suit"}, []),  # a class name
    ("def run(page, params):\n    w = params['query'].lower().split()\n    return 1", {"query": "hdmi cable"}, []),
    ("def run(page, params):\n    return find_text(page, 'Closing date')", {"keyword": "maths"}, []),
])
def test_slot_literals(code, params, hit):
    assert slot_literals(code, params) == hit


@pytest.mark.parametrize("call", ["page.get_by_role('button', name='Confirm booking').click()",
                                  "page.click('button.checkout')", "page.get_by_text('Place order').click()",
                                  "page.locator('text=Pay now').click()", "page.get_by_role('button', name='Confirm').click()",
                                  "page.locator('button', has_text='Proceed to checkout').click()"])
def test_guard_never_commits(call):
    with pytest.raises(GuardError, match="never confirm"):
        guard(f"def run(page, params):\n    {call}\n    return 1")


@pytest.mark.parametrize("call", ["page.get_by_role('button', name='Check availability').click()",
                                  "page.get_by_role('button', name='Add to cart').click()",
                                  "page.get_by_text('Confirm my choices').click()",
                                  "page.get_by_role('button', name='Search').click()"])
def test_guard_allows_non_committing_actions(call):
    guard(f"def run(page, params):\n    {call}\n    return 1")


@pytest.mark.parametrize("name", ["_DL_STATE", "_dl_finish", "_public_ip"])
def test_guard_keeps_scripts_off_the_download_records(name):
    with pytest.raises(GuardError, match="not allowed"):
        guard(f"def run(page, params):\n    x = {name}\n    return 1")


class _Fake:
    def __init__(self, answer, text):
        self.answer, self.text, self.calls = answer, text, []

    def call(self, model, system, user, **kw):
        kind = "verify" if system is sg.VERIFIER else "write"
        self.calls.append(kind)
        j = ({"shape": "closing date of {keyword} job", "params": {"keyword": "maths"},
              "code": "def run(page, params):\n    return find_text(page, 'Closing date')"} if kind == "write"
             else {"verdict": "pass", "answer_span": "1 December 2026 at 9am"})
        return {"json": j, "text": "", "usd": 0.0, "latency_s": 0.01}

    def execute(self, path, key=None, params=None, timeout=90):
        return run(self.answer, text=self.text)


def test_label_trimmed_task_repeats_with_zero_model_calls(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB", tmp_path / "t.db")
    monkeypatch.setattr(sg, "OUT", tmp_path / "gen")
    monkeypatch.setenv("ATLAS_HTTP", "0")
    m = {"site": "jobs.example.gov.uk", "base_url": "https://jobs.example.gov.uk/", "version": 1, "templates": []}
    monkeypatch.setattr(store, "get", lambda site: m)
    monkeypatch.setattr(sg, "map_context", lambda *a: "MAP")
    monkeypatch.setattr(sg, "final_template", lambda m, url: "job")
    c = store.conn()
    c.execute("INSERT INTO active VALUES ('jobs.example.gov.uk', 1, 'now', 'test')")
    c.commit()
    text = JOB.replace("Closing date\n", "Closing date ")
    fake = _Fake("Closing date 1 December 2026 at 9am", text)
    monkeypatch.setattr(sg.llm, "call", fake.call)
    monkeypatch.setattr(sg, "execute", fake.execute)
    task = {"id": "t", "site": "jobs.example.gov.uk", "task": "Search for \"maths\" jobs and return the closing date."}
    first = sg.solve_script(task, "fake", reuse=True)
    assert first["answer"] == "1 December 2026 at 9am" and fake.calls == ["write", "verify"]
    fake.calls.clear()
    again = sg.solve_script(task, "fake", reuse=True)
    assert again["reuse"] == "exact" and fake.calls == [] and again["answer"] == "1 December 2026 at 9am"
