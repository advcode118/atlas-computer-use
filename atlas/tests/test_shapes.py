"""Offline checks for reuse by task shape: slot checks, answer-form checks on replay, shape store, and the
exact -> shape -> write order in solve_script (fake model, fake browser; no spend, no network)."""
from pathlib import Path

import pytest

from atlas import scriptgen as sg
from atlas import store
from atlas.scriptgen import answer_fix, answer_sig, check_params, clean_answer, fix_shape, reuse_check, sig_mismatch

TASK = "What does the book 'Sharp Objects' cost?"


def test_slot_kept_when_verbatim_and_read():
    code = "def run(page, params):\n    return params['title']"
    assert check_params(code, {"title": "Sharp Objects"}, TASK) == ({"title": "Sharp Objects"}, {})
    code = "def run(page, params):\n    return params.get('title')"
    assert check_params(code, {"title": "Sharp Objects"}, TASK) == ({"title": "Sharp Objects"}, {})


def test_slot_not_verbatim_is_fixed_not_rejected():
    code = "def run(page, params):\n    return params['title']"
    assert check_params(code, {"title": "Sharp Object (novel)"}, TASK) == ({}, {"title": "Sharp Object (novel)"})


def test_slot_never_read_is_fixed_not_rejected():
    """Guru99 on 20 Nov: slots declared, code never read them; the script was right for its own task."""
    assert check_params("def run(page, params):\n    return 1", {"title": "Sharp Objects"}, TASK) == \
        ({}, {"title": "Sharp Objects"})


def test_value_also_used_as_a_literal_is_kept():
    """fileformat 'suit', letcode 'total': a short slot value also appears in a selector. Not a reason to reject."""
    code = "def run(page, params):\n    t = params['kind']\n    return read_field(page, '.suit')"
    assert check_params(code, {"kind": "suit"}, "Find the heart suit symbol") == ({"kind": "suit"}, {})


def test_no_params_is_fine():
    assert check_params("def run(page, params):\n    return 1", {}, TASK) == ({}, {})
    assert check_params("def run(page, params):\n    return 1", None, TASK) == ({}, {})


def test_fixed_slots_are_written_into_the_shape():
    assert fix_shape("price of the book {title} in {genre}", {"genre": "Mystery"}) == "price of the book {title} in Mystery"


@pytest.mark.parametrize("raw,clean", [
    ("GDScript reference", "GDScript reference"),
    ("Using signals ¶", "Using signals"),
    ("​#ff6666", "#ff6666"),
    ("#ff6666", "#ff6666"),
    (None, None),
])
def test_clean_answer(raw, clean):
    assert clean_answer(raw) == clean


def test_guard_accepts_params_signature():
    sg.guard("def run(page, params):\n    return params['x']")


def test_colorhexa_replay_is_refused():
    """Replay 2 on dev3: the verified answer was '#ff6666' (verifier quote), the script itself returns 'ff6666'.
    Without the verifier on replay, the bare value passed the on-page check and graded wrong."""
    sig = {**answer_sig("#ff6666"), "fix": {"wrap": None, "verify_always": True}}
    assert sig_mismatch(sig, "ff6666", exact=True)


def test_wrap_learned_from_the_verified_run_is_reapplied():
    fix = answer_fix("ff6666", "#ff6666")
    assert fix == {"wrap": ["#", ""], "verify_always": False}
    entry = {"template": None, "answer_sig": {**answer_sig("#ff6666"), "fix": fix}}
    res = {"answer": "ff6666", "final_url": "https://www.colorhexa.com/ff6666",
           "final_text": "Color #ff6666 hex is a light shade of red"}
    assert reuse_check(res, "colorhexa.com", None, entry, exact=True) is None
    assert res["answer"] == "#ff6666"


def test_tighter_verifier_quote_learns_a_label_trim():
    """A digit-free label the script returned around the value is trimmed in code on replay (no verifier call)."""
    assert answer_fix("1.8m diameter mirror", "1.8m") == {"wrap": None, "trim": ["", " diameter mirror"],
                                                           "verify_always": False}
    assert answer_fix("Closing date 1 December 2026 at 9am", "1 December 2026 at 9am")["trim"] == ["Closing date ", ""]


@pytest.mark.parametrize("raw,quote", [
    ("Born 10 December 1815 in London", "1815"),  # digits around the value are data, not a label
    ("47.82 GBP", "£47.82"),                       # the quote is not inside the script's return
    ("£5 or £5 each", "£5"),                       # the value occurs twice: which one is ambiguous
])
def test_other_tighter_quotes_still_force_verify_on_reuse(raw, quote):
    assert answer_fix(raw, quote)["verify_always"] is True


@pytest.mark.parametrize("verified,new,exact,bad", [
    ("£51.77", "£12.30", False, False),
    ("£51.77", "51.77", False, True),        # currency sign lost
    ("3 bytes", "MEDIUMINT", False, False),  # digits vs text is allowed for a new value
    ("1024", "unknown", False, True),        # number vs text never
    ("v3.2.1", "v3.2.1 released on 4 May 2021 with many changes to the parser and docs", True, True),
])
def test_answer_form(verified, new, exact, bad):
    assert bool(sig_mismatch(answer_sig(verified), new, exact)) is bad


def test_shape_store_cycle_is_tied_to_active_version(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB", tmp_path / "t.db")
    c = store.conn()
    c.execute("INSERT INTO active VALUES ('s.org', 3, 'now', 'test')")
    c.commit()
    script = tmp_path / "x.py"
    script.write_text("def run(page, params):\n    return 'x'\n", encoding="utf-8")
    k = store.save_shape("s.org", "price of the book {title}", "book", {"title": "Sharp Objects"}, str(script),
                         answer_sig("£47.82"), TASK)
    assert [s["key"] for s in store.shapes_for("s.org")] == [k]
    store.index_task("s.org", TASK, k, {"title": "Sharp Objects"}, answer_sig("£47.82"))
    # exact reuse keys on the original text; a case/space variant is not an exact hit (it goes through shape reuse)
    assert store.indexed_task("s.org", "what does the book 'sharp objects'  cost?") is None
    ix = store.indexed_task("s.org", TASK)
    assert ix["params"] == {"title": "Sharp Objects"}
    assert open(ix["path"], encoding="utf-8").read() == script.read_text(encoding="utf-8")
    store.shape_used("s.org", k, True)
    assert store.shapes_for("s.org")[0]["uses"] == 1
    c.execute("UPDATE active SET version=4 WHERE site='s.org'")  # re-map -> shapes and index are not reused
    c.commit()
    assert store.shapes_for("s.org") == [] and store.indexed_task("s.org", TASK) is None


class Fake:
    """Scripted model replies by prompt kind, and a fake browser keyed by the slot value."""

    def __init__(self, pages):
        self.pages, self.calls = pages, []

    def call(self, model, system, user, **kw):
        kind = "match" if system is sg.MATCHER else "verify" if system is sg.VERIFIER else "write"
        self.calls.append(kind)
        if kind == "write":
            j = {"shape": "price of the book {title}", "params": {"title": "Sharp Objects"},
                 "code": "def run(page, params):\n    return find_text(page, params['title'])"}
        elif kind == "match":
            j = {"key": self.key, "params": {"title": self.title}}
        else:
            j = {"verdict": "pass", "answer_span": ""}
        return {"json": j, "text": "", "usd": 0.001, "latency_s": 0.01}

    def execute(self, path, key=None, params=None, timeout=90):
        title = (params or {}).get("title")
        ans, text = self.pages[title]
        return {"answer": ans, "final_url": "https://books.toscrape.com/catalogue/x/index.html", "final_text": text,
                "error": None, "run_s": 0.5}


def test_solve_script_exact_then_shape(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB", tmp_path / "t.db")
    monkeypatch.setattr(store, "SCRIPT_CACHE", tmp_path / "cache")
    monkeypatch.setattr(sg, "OUT", tmp_path / "gen")
    m = {"site": "books.toscrape.com", "base_url": "https://books.toscrape.com/", "version": 1, "templates": [],
         "connectors": [], "site_actions": [], "pages": [], "links": []}
    monkeypatch.setattr(store, "get", lambda site: m)
    monkeypatch.setattr(sg, "map_context", lambda *a: "MAP")
    monkeypatch.setattr(sg, "final_template", lambda m, url: "book")
    c = store.conn()
    c.execute("INSERT INTO active VALUES ('books.toscrape.com', 1, 'now', 'test')")
    c.commit()
    fake = Fake({"Sharp Objects": ("£47.82", "Sharp Objects £47.82 In stock"),
                 "Tipping the Velvet": ("£53.74", "Tipping the Velvet £53.74 In stock")})
    monkeypatch.setattr(sg.llm, "call", fake.call)
    from atlas import recordbind

    def execute(*a, **k):
        # Zero-call exact replay of an identity slot ('title') needs record-bound identity: the fake run carries
        # the harness-owned record snapshot every real browser run has (built from its page text).
        res = fake.execute(*a, **k)
        html = f"<html><body><main><p>{res['final_text']}</p></main></body></html>"
        res["record_snapshots"] = [recordbind.snapshot_from_html(html, res["final_url"])]
        return res
    monkeypatch.setattr(sg, "execute", execute)
    task = {"id": "t1", "site": "books.toscrape.com", "start_url": "https://books.toscrape.com/", "task": TASK}

    first = sg.solve_script(task, "fake", reuse=True)
    assert first["verified"] and first["reuse"] is None and fake.calls == ["write", "verify"]
    assert set(first["timing_s"]) >= {"write_llm", "verify_llm", "exec", "browser_run", "store", "total"}

    fake.calls.clear()
    again = sg.solve_script(task, "fake", reuse=True)
    assert again["reuse"] == "exact" and again["llm_calls"] == 0 and again["answer"] == "£47.82"

    fake.key, fake.title = first["shape_key"], "Tipping the Velvet"
    other = {**task, "id": "t2", "task": "What does the book 'Tipping the Velvet' cost?"}
    got = sg.solve_script(other, "fake", reuse=True)
    # same wording as the verified task, other title: slots filled by pattern, no match call; verifier still runs
    assert got["reuse"] == "shape" and fake.calls == ["verify"] and got["answer"] == "£53.74"
    assert got["match"]["by"] == "template"
    assert Path(got["scripts"][0]).read_bytes() == Path(first["scripts"][0]).read_bytes()  # same script, new slot value

    fake.calls.clear()  # the new task is now an exact repeat too
    assert sg.solve_script(other, "fake", reuse=True)["reuse"] == "exact" and fake.calls == []


def test_fixed_slot_is_still_passed_to_the_script(tmp_path, monkeypatch):
    """A slot the writer named but that is not reusable (not verbatim in the task) still reaches the script."""
    monkeypatch.setattr(store, "DB", tmp_path / "t.db")
    monkeypatch.setattr(sg, "OUT", tmp_path / "gen")
    m = {"site": "books.toscrape.com", "base_url": "https://books.toscrape.com/", "version": 1, "templates": []}
    monkeypatch.setattr(store, "get", lambda site: m)
    monkeypatch.setattr(sg, "map_context", lambda *a: "MAP")
    monkeypatch.setattr(sg, "final_template", lambda m, url: "book")
    c = store.conn()
    c.execute("INSERT INTO active VALUES ('books.toscrape.com', 1, 'now', 'test')")
    c.commit()
    fake = Fake({"Sharp Objects (novel)": ("£47.82", "Sharp Objects £47.82 In stock")})
    real_call = fake.call

    def call(model, system, user, **kw):
        r = real_call(model, system, user, **kw)
        if system is sg.WRITER:
            r["json"]["params"] = {"title": "Sharp Objects (novel)"}
        return r
    monkeypatch.setattr(sg.llm, "call", call)
    monkeypatch.setattr(sg, "execute", fake.execute)
    task = {"id": "t1", "site": "books.toscrape.com", "start_url": "https://books.toscrape.com/", "task": TASK}
    got = sg.solve_script(task, "fake", reuse=True)
    assert got["verified"] and got["params"] == {"title": "Sharp Objects (novel)"}
    sh = store.shapes_for("books.toscrape.com")[0]
    assert sh["slots"] == {} and sh["fixed"] == {"title": "Sharp Objects (novel)"}
    assert "{title}" not in sh["shape"]
    assert sg.solve_script(task, "fake", reuse=True)["reuse"] == "exact"


def test_template_fill_matches_same_wording_with_other_values():
    from atlas.scriptgen import template_fill
    shapes = [{"key": "k1", "slots": {"title": "Sharp Objects"}, "example_task": TASK},
              {"key": "k2", "slots": {"pkg": "nginx"}, "example_task": "Search the packages for nginx and open it."}]
    hit, p = template_fill("What does the book  'Tipping the Velvet' cost?", shapes)
    assert hit["key"] == "k1" and p == {"title": "Tipping the Velvet"}
    assert template_fill("How much is 'Tipping the Velvet'?", shapes) == (None, {})  # reworded: the model matches


def test_template_fill_refuses_ambiguous_hits():
    from atlas.scriptgen import template_fill
    shapes = [{"key": "a", "slots": {"t": "Sharp Objects"}, "example_task": TASK},
              {"key": "b", "slots": {"t": "Sharp Objects"}, "example_task": TASK}]
    assert template_fill("What does the book 'X' cost?", shapes) == (None, {})


def test_verify_always_replay_defers_the_form_check_to_the_verifier_quote():
    """The Pi Hut on 23 Nov: the script returned the cart's 'Total £1.00 GBP incl. VAT' row, the verifier quoted
    '£1.00'. The raw return never has the quoted form, so the exact repeat was refused before the verifier ran and
    every repeat paid for a repair. A caller that runs the verifier next now checks the form on its quote."""
    sig = {**answer_sig("£1.00"), "fix": answer_fix("1.00 GBP", "£1.00")}
    assert sig["fix"]["verify_always"] is True
    entry = {"template": None, "answer_sig": sig}
    res = {"answer": "1.00 GBP", "final_url": "https://thepihut.com/cart",
           "final_text": "Cart ... Total £1.00 (1.00 GBP) incl. VAT"}
    assert reuse_check(dict(res), "thepihut.com", None, entry, exact=True, verifier_next=True) is None
    assert sg.verified_sig_check(entry, "£1.00", exact=True) is None
    assert sg.verified_sig_check(entry, "Total", exact=True)  # a quote of the wrong form is still refused


def test_zero_call_checks_keep_the_strict_raw_form_check():
    """Drift sweep and HTTP replay call reuse_check with no verifier after it: nothing is deferred for them."""
    sig = {**answer_sig("£1.00"), "fix": {"wrap": None, "verify_always": True}}
    res = {"answer": "Total £1.00 GBP incl. VAT", "final_url": "https://thepihut.com/cart",
           "final_text": "Total £1.00 GBP incl. VAT"}
    assert reuse_check(res, "thepihut.com", None, {"template": None, "answer_sig": sig}, exact=True)


def test_verify_always_replay_still_needs_grounding():
    sig = {**answer_sig("£1.00"), "fix": {"wrap": None, "verify_always": True}}
    res = {"answer": "£9.99", "final_url": "https://thepihut.com/cart", "final_text": "Total £1.00 GBP"}
    entry = {"template": None, "answer_sig": sig}
    assert reuse_check(res, "thepihut.com", None, entry, exact=True, verifier_next=True)


def test_plain_entries_keep_the_raw_form_check():
    entry = {"template": None, "answer_sig": {**answer_sig("£51.77"), "fix": {"wrap": ["", ""], "verify_always": False}}}
    res = {"answer": "51.77", "final_url": "https://books.toscrape.com/x", "final_text": "price 51.77"}
    assert reuse_check(res, "books.toscrape.com", None, entry, exact=True, verifier_next=True)
    assert sg.verified_sig_check(entry, "51.77", exact=True) is None  # only verify_always entries are re-checked


def _verify_always_world(tmp_path, monkeypatch, quotes):
    """Script returns '47.82 GBP'; the page shows '£47.82 (47.82 GBP)'; the verifier quotes from `quotes` in turn."""
    monkeypatch.setattr(store, "DB", tmp_path / "t.db")
    monkeypatch.setattr(sg, "OUT", tmp_path / "gen")
    monkeypatch.setenv("ATLAS_HTTP", "0")
    monkeypatch.setenv("ATLAS_PATCH", "0")
    monkeypatch.setenv("ATLAS_INTENT", "0")
    m = {"site": "books.toscrape.com", "base_url": "https://books.toscrape.com/", "version": 1, "templates": []}
    monkeypatch.setattr(store, "get", lambda site: m)
    monkeypatch.setattr(sg, "map_context", lambda *a: "MAP")
    monkeypatch.setattr(sg, "final_template", lambda m, url: "book")
    c = store.conn()
    c.execute("INSERT INTO active VALUES ('books.toscrape.com', 1, 'now', 'test')")
    c.commit()
    fake = Fake({"Sharp Objects": ("47.82 GBP", "Sharp Objects Price: £47.82 (47.82 GBP) In stock")})
    real_call = fake.call
    q = list(quotes)

    def call(model, system, user, **kw):
        r = real_call(model, system, user, **kw)
        if system is sg.VERIFIER:
            r["json"]["answer_span"] = q.pop(0)
        return r
    monkeypatch.setattr(sg.llm, "call", call)
    monkeypatch.setattr(sg, "execute", fake.execute)
    return fake, {"id": "t1", "site": "books.toscrape.com", "start_url": "https://books.toscrape.com/", "task": TASK}


def test_exact_repeat_of_a_verify_always_task_runs_the_verifier_and_accepts(tmp_path, monkeypatch):
    fake, task = _verify_always_world(tmp_path, monkeypatch, ["£47.82", "£47.82"])
    first = sg.solve_script(task, "fake", reuse=True)
    assert first["answer"] == "£47.82" and first["reuse"] is None
    fake.calls.clear()
    again = sg.solve_script(task, "fake", reuse=True)
    assert again["reuse"] == "exact" and fake.calls == ["verify"] and again["answer"] == "£47.82"
    assert not again["errors"]


def test_exact_repeat_refuses_a_verifier_quote_of_the_wrong_form(tmp_path, monkeypatch):
    fake, task = _verify_always_world(tmp_path, monkeypatch, ["£47.82", "Price", "£47.82", "£47.82"])
    sg.solve_script(task, "fake", reuse=True)
    fake.calls.clear()
    again = sg.solve_script(task, "fake", reuse=True)
    assert again["reuse"] != "exact"
    assert any("exact replay refused: answer form changed" in e for e in again["errors"])
