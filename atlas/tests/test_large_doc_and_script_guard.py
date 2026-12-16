"""Large-document provenance and script-generation guard regressions."""
from __future__ import annotations

import json

import pytest

from atlas import rt
from atlas import scriptgen as sg


def test_answer_batch_needles_are_unique_and_capped_at_600():
    answer = [{"code": f"REC-{i:03d}"} for i in range(700)]
    answer.append({"code": "REC-000"})

    needles = rt._answer_batch_values(answer, "visible head")

    assert len(needles) == 600
    assert needles[0] == "REC-000" and needles[-1] == "REC-599"


def test_batch_js_captures_every_row_in_one_call_on_500kb_plaintext_table():
    pw = pytest.importorskip("playwright.sync_api")
    padding = "".join(f"PADDING {i:05d} " + "x" * 90 + "\n" for i in range(5000))
    rows = "".join(f"ROW-{i:03d}\tCategory {i:03d}\n" for i in range(200))
    html = "<html><body><main><pre>" + padding + rows + "</pre></main></body></html>"
    assert len(html) > 500_000
    answer = [{"code": f"ROW-{i:03d}", "category": f"Category {i:03d}"} for i in range(200)]
    needles = rt._answer_batch_values(answer, "visible head")
    assert len(needles) == 400

    with pw.sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            page.set_content(html)
            result = page.evaluate(rt.ANSWER_AROUND_BATCH_JS, needles)
        finally:
            browser.close()

    assert "found" not in result
    assert len(result["snippets"]) == 1  # consecutive table rows merge into one compact contiguous range
    assert all(isinstance(row, str) for row in result["snippets"])
    joined = "\n...\n".join(result["snippets"])
    assert len(joined) <= 250000
    assert "ROW-064\tCategory 064" in joined
    assert "ROW-199\tCategory 199" in joined
    assert all(f"ROW-{i:03d}\tCategory {i:03d}" in joined for i in range(200))


def test_answer_batch_values_caps_total_and_per_needle_chars():
    long_val = "A" * 1200
    items = [{"v": long_val}] + [{"v": f"VAL-{i:03d}-" + ("x" * 190)} for i in range(400)]

    needles = rt._answer_batch_values(items, "head")

    assert long_val not in needles
    assert all(len(n) <= 1000 for n in needles)
    assert sum(len(n) for n in needles) <= 60000
    assert len(needles) < 400


class BatchPage:
    def __init__(self, result):
        self.result = result
        self.calls = []

    def evaluate(self, script, arg=None):
        self.calls.append((script, arg))
        return self.result


def test_batched_answer_around_text_caps_joined_snippets_at_250000():
    page = BatchPage({"snippets": [{"text": "x" * 150000}, {"text": "y" * 150000}]})

    text = rt._batched_answer_around_text(page, ["needle"], "head", {"text_length": 300000}, "z" * 200000)

    assert len(text) == 250000
    assert len(page.calls) == 1


def test_writer_requires_raw_strings_for_evaluate_and_regex():
    assert "ALWAYS use Python raw strings" in sg.WRITER
    assert 'page.evaluate(r"""' in sg.WRITER
    assert 'page.wait_for_function(r"""' in sg.WRITER
    assert 're.compile(r"\\d+")' in sg.WRITER
    assert 're.search(r"\\s+", ...)' in sg.WRITER
    assert 'Never put `\\d`, `\\s`, `\\w` or `\\.` in a non-raw Python string.' in sg.WRITER


def test_guard_syntax_warning_hint_is_specific_and_syntax_errors_stay_fail_closed():
    bad_escape = "def run(page, params):\n    page.evaluate(\"/\\d+/\")\n    return 'x'\n"
    with pytest.raises(sg.GuardError) as exc:
        sg.guard(bad_escape)
    msg = str(exc.value)
    assert "syntax warning" in msg
    assert "use raw strings" in msg
    assert 'page.evaluate(r"""' in msg
    assert 're.compile(r"\\d+")' in msg
    assert "escape backslashes" in msg

    with pytest.raises(sg.GuardError, match="syntax error"):
        sg.guard("def run(page, params):\n    if True return 1\n")


def test_slot_literals_ignore_generic_single_digit_index_but_keep_embedded_identifier():
    index_code = "def run(page, params):\n    page_num = '1'\n    return params['page']\n"
    assert sg.slot_literals(index_code, {"page": "1"}) == []

    interaction_code = 'def run(page, params):\n    page.fill("#page", "1")\n    return params["page"]\n'
    assert sg.slot_literals(interaction_code, {"page": "1"}) == ["1"]

    local_var_code = 'def run(page, params):\n    qty = "2"\n    page.fill("#qty", qty)\n    return params["qty"]\n'
    assert sg.slot_literals(local_var_code, {"qty": "2"}) == ["2"]

    chained_var_code = 'def run(page, params):\n    raw = "2"\n    qty = raw\n    page.fill("#qty", qty)\n    return params["qty"]\n'
    assert sg.slot_literals(chained_var_code, {"qty": "2"}) == ["2"]

    select_code = 'def run(page, params):\n    page.select_option("#qty", "2")\n    return params["qty"]\n'
    assert sg.slot_literals(select_code, {"qty": "2"}) == ["2"]

    press_code = 'def run(page, params):\n    page.locator("#qty").press("2")\n    return params["qty"]\n'
    assert sg.slot_literals(press_code, {"qty": "2"}) == ["2"]

    hard = 'def run(page, params):\n    return "https://site/doc-8"\n'
    assert sg.slot_literals(hard, {"n": "8"}) == ["https://site/doc-8"]


@pytest.mark.parametrize("title,text", [
    ("Just a moment...", "Verify you are human"),
    ("Verify you are human", ""),
    ("Human verification", "I'm not a robot"),
    ("reCAPTCHA", "g-recaptcha"),
    ("hCaptcha", "h-captcha"),
    ("Altcha", "altcha-widget"),
    ("Security check", "cf-turnstile challenge-platform"),
])
def test_human_challenge_interstitials_are_external_blocks(title, text):
    block = rt.external_block_from_documents(
        [{"url": "https://example.test/", "status": 200}], title=title, text=text)

    assert block is not None
    assert block["kind"] == "bot_challenge"


def test_challenge_service_prose_is_not_an_external_block():
    long_prose = "Integration notes. Configure g-recaptcha, h-captcha, turnstile or altcha in your form. " * 60
    assert rt.external_block_from_documents(
        [{"url": "https://example.test/docs", "status": 200}],
        title="reCAPTCHA integration notes", text=long_prose) is None
    assert rt.external_block_from_documents(
        [{"url": "https://example.test/docs", "status": 200}],
        title="reCAPTCHA integration notes",
        text="This documentation explains how reCAPTCHA validation works.") is None


def test_rendered_turnstile_markup_is_captured_as_challenge_evidence():
    pw = pytest.importorskip("playwright.sync_api")
    html = "<html><head><title>Shop</title></head><body><main></main><div class='cf-turnstile'></div></body></html>"
    with pw.sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            page.set_content(html)
            data = page.evaluate(rt.PAGE_TEXT_JS)
        finally:
            browser.close()

    assert data["challenge_markers"] == ["turnstile"]
    block = rt.external_block_from_documents(
        [{"url": "https://example.test/", "status": 200}], title="Shop", text=data["text"],
        dom_markers=data["challenge_markers"])
    assert block is not None and block["kind"] == "bot_challenge"


def test_ordinary_short_page_with_background_recaptcha_script_or_form_widget_is_not_blocked():
    pw = pytest.importorskip("playwright.sync_api")
    script_only_html = (
        "<html><head><title>Store Hours</title>"
        "<script src='https://www.google.com/recaptcha/api.js'></script></head>"
        "<body><main><p>Open Mon-Fri 9:00 AM to 5:00 PM. Phone 555-0100.</p></main></body></html>"
    )
    form_widget_html = (
        "<html><head><title>Contact</title></head>"
        "<body><main><p>Email support@example.test or call 555-0100 during business hours.</p>"
        "<form><div class='g-recaptcha'></div></form></main></body></html>"
    )
    invisible_badge_html = (
        "<html><head><title>Empty</title></head>"
        "<body><div class='g-recaptcha' data-size='invisible'></div></body></html>"
    )
    with pw.sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            page.route("**/*", lambda route: route.abort())
            page.set_content(script_only_html)
            d1 = page.evaluate(rt.PAGE_TEXT_JS)
            page.set_content(form_widget_html)
            d2 = page.evaluate(rt.PAGE_TEXT_JS)
            page.set_content(invisible_badge_html)
            d3 = page.evaluate(rt.PAGE_TEXT_JS)
        finally:
            browser.close()

    assert d1["challenge_markers"] == []
    assert rt.external_block_from_documents(
        [{"url": "https://example.test/hours", "status": 200}],
        title="Store Hours", text=d1["text"], dom_markers=d1["challenge_markers"]) is None
    assert d2["challenge_markers"] == ["recaptcha"]
    assert rt.external_block_from_documents(
        [{"url": "https://example.test/contact", "status": 200}],
        title="Contact", text=d2["text"], dom_markers=d2["challenge_markers"]) is None
    assert d3["challenge_markers"] == []
    # Short contact page (<40 chars) with form widget and short FAQ mentioning "I am not a robot"
    # without a challenge widget must NEVER be classified as bot_challenge on HTTP 200.
    assert rt.external_block_from_documents(
        [{"url": "https://example.test/contact", "status": 200}],
        title="Contact", text="Contact us: 555-0100", dom_markers=["recaptcha"]) is None
    assert rt.external_block_from_documents(
        [{"url": "https://example.test/faq", "status": 200}],
        title="FAQ", text="Why do sites ask I am not a robot?", dom_markers=[]) is None
    assert rt.external_block_from_documents(
        [{"url": "https://example.test/faq", "status": 200}],
        title="reCAPTCHA FAQ", text="Why do sites ask I am not a robot?", dom_markers=[]) is None


def payload(obj):
    return {"json": obj, "text": json.dumps(obj), "usd": 0.0, "latency_s": 0.0}


def blocked_run_res():
    return {"answer": None, "error": None, "final_url": "https://example.test/", "final_text": "Verify you are human",
            "full_text": "Verify you are human", "final_title": "Just a moment...", "final_links": [],
            "requests": [], "console_errors": [], "evidence": [], "downloads": [], "run_s": 0.01,
            "external_block": {"source": "browser_main_frame", "kind": "bot_challenge", "status": 200,
                               "url": "https://example.test/",
                               "reason": "browser main-frame navigation ended on a canonical bot-challenge interstitial"}}


def install_writer_run(monkeypatch, tmp_path, results):
    calls = {"write": [], "verify": []}

    def fake_llm(model, system, user, **kw):
        if system == sg.WRITER:
            calls["write"].append(user)
            return payload({"shape": "search", "params": {},
                            "code": "def run(page, params):\n    return []"})
        if system == sg.VERIFIER:
            calls["verify"].append(user)
            return payload({"verdict": "pass", "answer_span": "", "reason": "", "next": ""})
        raise AssertionError(system)

    def fake_run_script(path, **kw):
        return results[min(len(calls["write"]) - 1, len(results) - 1)]

    monkeypatch.setattr(sg, "OUT", tmp_path / "generated")
    monkeypatch.setattr(sg.llm, "call", fake_llm)
    monkeypatch.setattr(sg, "run_script", fake_run_script)
    monkeypatch.setattr(sg.store, "get", lambda site: {"site": site, "base_url": "https://example.test/",
                                                       "version": 1, "templates": [], "pages": [], "links": [],
                                                       "connectors": [], "site_actions": []})
    monkeypatch.setattr(sg, "map_context", lambda *a, **k: "map context")
    monkeypatch.setattr(sg.store, "save_shape", lambda *a, **k: "shape-key")
    monkeypatch.setattr(sg.store, "index_task", lambda *a, **k: True)
    monkeypatch.setattr(sg, "maybe_compile", lambda *a, **k: None)
    return calls


def test_captcha_wall_stops_on_first_shot_without_verifier_or_repair(monkeypatch, tmp_path):
    calls = install_writer_run(monkeypatch, tmp_path, [blocked_run_res()])
    task = {"task": "Search for zzz", "site": "example.test", "start_url": "https://example.test/", "id": "captcha"}

    out = sg.solve_script(task, "model", reuse=False)

    assert out["external"] == "browser main-frame navigation ended on a canonical bot-challenge interstitial"
    assert out["external_block"]["kind"] == "bot_challenge"
    assert out["shots"] == 1
    assert len(calls["write"]) == 1
    assert calls["verify"] == []
    assert any("external block; no repair" in err for err in out["errors"])


def test_show_bounds_large_record_lists_and_page_text_captures_forms_and_over_300_links():
    import time
    from atlas import contract

    big = [{"range": f"{i:04X}", "age": f"{(i % 20) + 1}.0"} for i in range(2000)]
    rendered = sg._show(big)
    assert len(rendered) <= 10050
    assert "complete JSON list of 2000 records" in rendered
    assert not rendered.lstrip().startswith("{")

    doc = "\n".join(f"{r['range']} ; {r['age']} # comment padding " + ("x" * 50) for r in big)
    t0 = time.perf_counter()
    why = contract.validate_records_grounding(big, doc, notes_out=[])
    elapsed = time.perf_counter() - t0
    assert why is None
    assert elapsed < 1.5, f"2000-row grounding took too long: {elapsed:.2f}s"

    pw = pytest.importorskip("playwright.sync_api")
    links_html = "".join(f"<a href='/item-{i}'>Item {i}</a> " for i in range(420))
    html = (
        "<html><head><title>Registry</title></head><body><main>"
        "<form action='?' method='get'><input name='search' type='text'><button>Go</button></form>"
        + links_html + "</main></body></html>"
    )
    with pw.sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            page.set_content(html)
            data = page.evaluate(rt.PAGE_TEXT_JS)
        finally:
            browser.close()

    assert len(data["links"]) >= 420
    assert data["forms"] and data["forms"][0]["action"] == "?"
    assert "search" in data["forms"][0]["inputs"]
    assert ["form", "action", "?"] in data["attribute_details"]
    assert ["input", "name", "search"] in data["attribute_details"]
