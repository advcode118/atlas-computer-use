"""Offline unit and browser tests for W3 core fixes (rt.py, llm.py, contract.py)."""
from __future__ import annotations

import json
import threading
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest

from atlas import contract, llm, rt
from atlas import scriptgen as sg


# ---------------------------------------------------------------------------
# 1. rt.py: LIST_JS, RESULT_LIST_JS, read_list, read_results_list normalization
# ---------------------------------------------------------------------------


def test_normalize_list_fields_accepts_all_documented_formats():
    # List of {name, rel, attr} dicts passes through cleanly (with defaults for missing keys).
    listed = [
        {"name": "part", "rel": "td:nth-child(1)", "attr": "text"},
        {"name": "link", "rel": "a", "attr": "href"},
        {"name": "raw"},
    ]
    assert rt._normalize_list_fields(listed) == [
        {"name": "part", "rel": "td:nth-child(1)", "attr": "text"},
        {"name": "link", "rel": "a", "attr": "href"},
        {"name": "raw", "rel": None, "attr": "text"},
    ]

    # Dict with tuples, lists, CSS selector strings, attribute names, data-/aria-, and None.
    mixed = {
        "title": ("a.title", "text"),
        "url": ["a.title", "href"],
        "price": ".price",
        "self_text": "text",
        "self_href": "href",
        "self_src": "src",
        "self_val": "value",
        "self_cls": "class",
        "self_id": "id",
        "sku": "data-sku",
        "label": "aria-label",
        "whole": None,
        "empty": "",
        "nested": {"rel": "span.meta", "attr": "data-rank"},
    }
    assert rt._normalize_list_fields(mixed) == [
        {"name": "title", "rel": "a.title", "attr": "text"},
        {"name": "url", "rel": "a.title", "attr": "href"},
        {"name": "price", "rel": ".price", "attr": "text"},
        {"name": "self_text", "rel": None, "attr": "text"},
        {"name": "self_href", "rel": None, "attr": "href"},
        {"name": "self_src", "rel": None, "attr": "src"},
        {"name": "self_val", "rel": None, "attr": "value"},
        {"name": "self_cls", "rel": None, "attr": "class"},
        {"name": "self_id", "rel": None, "attr": "id"},
        {"name": "sku", "rel": None, "attr": "data-sku"},
        {"name": "label", "rel": None, "attr": "aria-label"},
        {"name": "whole", "rel": None, "attr": "text"},
        {"name": "empty", "rel": None, "attr": "text"},
        {"name": "nested", "rel": "span.meta", "attr": "data-rank"},
    ]


@pytest.fixture(scope="module")
def browser():
    pw = pytest.importorskip("playwright.sync_api")
    with pw.sync_playwright() as p:
        b = p.chromium.launch(headless=True)
        try:
            yield b
        finally:
            b.close()


LIST_FIXTURE_HTML = """
<html><body><main>
  <section id="results">
    <article class="card featured" id="c-1" data-sku="SKU-101" aria-label="First card">
      <a class="title" href="https://shop.test/item/1">Alpha Widget</a>
      <span class="price">$19.99</span>
    </article>
    <article class="card" id="c-2" data-sku="SKU-202" aria-label="Second card">
      <a class="title" href="https://shop.test/item/2">Beta Gadget</a>
      <span class="price">$29.50</span>
    </article>
  </section>
</main></body></html>
"""


def test_read_list_and_js_normalize_dict_and_selector_specs_in_browser(browser):
    ctx = browser.new_context()
    try:
        page = ctx.new_page()
        page.set_content(LIST_FIXTURE_HTML)

        # Dict format documented in WRITER prompt: tuple, list, selector string, attr string, data-/aria-, None.
        dict_fields = {
            "title": ("a.title", "text"),
            "url": ["a.title", "href"],
            "price": ".price",
            "sku": "data-sku",
            "label": "aria-label",
            "card_id": "id",
            "card_class": "class",
            "summary": None,
        }
        expected = [
            {
                "title": "Alpha Widget",
                "url": "https://shop.test/item/1",
                "price": "$19.99",
                "sku": "SKU-101",
                "label": "First card",
                "card_id": "c-1",
                "card_class": "card featured",
                "summary": "Alpha Widget $19.99",
            },
            {
                "title": "Beta Gadget",
                "url": "https://shop.test/item/2",
                "price": "$29.50",
                "sku": "SKU-202",
                "label": "Second card",
                "card_id": "c-2",
                "card_class": "card",
                "summary": "Beta Gadget $29.50",
            },
        ]
        assert rt.read_list(page, "article.card", dict_fields) == expected
        assert rt.read_results_list(page, "article.card", dict_fields, results_selector="#results") == expected

        # Direct page.evaluate without Python pre-normalization verifies defensive JS normalization too.
        raw_js_fields = {
            "title": ["a.title", "text"],
            "url": ["a.title", "href"],
            "price": ".price",
            "sku": "data-sku",
            "label": "aria-label",
            "card_id": "id",
            "card_class": "class",
            "summary": None,
        }
        assert page.evaluate(rt.LIST_JS, ["article.card", raw_js_fields, 10]) == expected
        assert page.evaluate(rt.RESULT_LIST_JS, ["article.card", raw_js_fields, "#results", 10]) == expected

        # Legacy list-of-dicts format remains supported.
        list_fields = [
            {"name": "title", "rel": "a.title", "attr": "text"},
            {"name": "sku", "rel": None, "attr": "data-sku"},
        ]
        assert rt.read_list(page, "article.card", list_fields, limit=1) == [
            {"title": "Alpha Widget", "sku": "SKU-101"}
        ]
        assert rt.read_results_list(page, "article.card.none", dict_fields, results_selector="#results") == []
    finally:
        ctx.close()


# ---------------------------------------------------------------------------
# 2. rt.py: ANSWER_CONTEXT_JS prose fallback (p, pre, blockquote)
# ---------------------------------------------------------------------------


def test_answer_context_js_falls_back_to_prose_blocks_for_scalar_answers(browser, monkeypatch):
    monkeypatch.setenv("ATLAS_EFFECT_CLASS", "read_only")
    monkeypatch.setenv("ATLAS_PARAMS", json.dumps({"__atlas_allowed_host": "example.test",
                                                   "__max_external_operations": 0}))
    long_para = "LIMIT_OVERFLOW " + ("padding " * 160)
    html = f"""<html><body><main>
      <h1>Reference Manual</h1>
      <p>The default value of MAX_CONNECTIONS is <code>4096</code> connections.</p>
      <pre>DEFAULT_PORT = 8443</pre>
      <blockquote>Legacy timeout is 750ms in compatibility mode.</blockquote>
      <ul><li><p>Structured list item with token LIST_VAL_99.</p></li></ul>
      <p>{long_para}</p>
      <nav><p>Nav mentions NAV_TOKEN_11.</p></nav>
      <footer><p>Footer mentions FOOTER_TOKEN_22.</p></footer>
      <aside><pre>ASIDE_TOKEN_33</pre></aside>
    </main></body></html>"""

    def run_scalar(ans):
        def run(page):
            page.set_content(html)
            return ans
        return rt.run_in_browser(browser, run)

    res_p = run_scalar("4096")
    ctxs_p = (res_p.get("final_answer_contexts") or {}).get("contexts") or []
    assert any("MAX_CONNECTIONS" in c["row"] and "4096" in c["row"] for c in ctxs_p)

    res_pre = run_scalar("8443")
    ctxs_pre = (res_pre.get("final_answer_contexts") or {}).get("contexts") or []
    assert any(c["row"] == "DEFAULT_PORT = 8443" for c in ctxs_pre)

    res_bq = run_scalar("750ms")
    ctxs_bq = (res_bq.get("final_answer_contexts") or {}).get("contexts") or []
    assert any("Legacy timeout is 750ms" in c["row"] for c in ctxs_bq)

    # Structured <li> takes precedence over nested <p>.
    res_li = run_scalar("LIST_VAL_99")
    ctxs_li = (res_li.get("final_answer_contexts") or {}).get("contexts") or []
    assert any("Structured list item with token LIST_VAL_99." == c["row"] for c in ctxs_li)

    # >1000 char prose paragraph is bounded out.
    res_long = run_scalar("LIMIT_OVERFLOW")
    ctxs_long = (res_long.get("final_answer_contexts") or {}).get("contexts") or []
    assert ctxs_long and all(c["row"] == "" for c in ctxs_long)

    # Prose inside nav, footer, aside is skipped.
    for token in ("NAV_TOKEN_11", "FOOTER_TOKEN_22", "ASIDE_TOKEN_33"):
        res_skip = run_scalar(token)
        ctxs_skip = (res_skip.get("final_answer_contexts") or {}).get("contexts") or []
        assert ctxs_skip and all(c["row"] == "" for c in ctxs_skip)


# ---------------------------------------------------------------------------
# 3. llm.py: Pooled keep-alive httpx.Client + monkeypatch compatibility
# ---------------------------------------------------------------------------


def _setup_llm_ledger(monkeypatch, tmp_path):
    key = tmp_path / "openai.key"
    key.write_text("sk-test-key", encoding="utf-8")
    monkeypatch.setattr(llm, "KEY_FILE", key)
    monkeypatch.setattr(llm, "LEDGER", tmp_path / "ledger.json")
    monkeypatch.setattr(llm, "CAP_USD", 15.0)


def _ok_openai_payload(text: str = '{"ok": true}') -> dict:
    return {
        "output": [{"type": "message", "content": [{"type": "output_text", "text": text}]}],
        "usage": {"input_tokens": 100, "output_tokens": 20},
        "status": "completed",
    }


def test_llm_pooled_http_client_limits_thread_safety_and_lifecycle():
    llm._close_http_client()
    try:
        assert llm._HTTP_CLIENT_LIMITS.max_keepalive_connections == 16
        assert llm._HTTP_CLIENT_LIMITS.max_connections == 32

        with ThreadPoolExecutor(max_workers=8) as pool:
            clients = list(pool.map(lambda _: llm._http_client(), range(16)))
        first = clients[0]
        assert isinstance(first, httpx.Client)
        assert not first.is_closed
        assert all(c is first for c in clients)

        llm._close_http_client()
        assert first.is_closed
        recreated = llm._http_client()
        assert recreated is not first
        assert not recreated.is_closed
    finally:
        llm._close_http_client()


def test_llm_call_uses_pooled_client_across_sequential_calls(monkeypatch, tmp_path):
    _setup_llm_ledger(monkeypatch, tmp_path)
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append({
            "url": str(request.url),
            "auth": request.headers.get("authorization"),
            "thread": threading.get_ident(),
        })
        return httpx.Response(200, json=_ok_openai_payload('{"step": ' + str(len(seen)) + '}'))

    mock_client = httpx.Client(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(llm, "_HTTP_CLIENT", mock_client)
    try:
        r1 = llm.call("gpt-6.1-sol", "sys", "return json 1", max_out=50, timeout=12)
        r2 = llm.call("gpt-6.1-sol", "sys", "return json 2", max_out=50, timeout=12)
        assert r1["json"] == {"step": 1}
        assert r2["json"] == {"step": 2}
        assert len(seen) == 2
        assert all(s["url"] == "https://api.openai.com/v1/responses" for s in seen)
        assert all(s["auth"] == "Bearer sk-test-key" for s in seen)
    finally:
        mock_client.close()


def test_llm_call_delegates_to_monkeypatched_httpx_post(monkeypatch, tmp_path):
    _setup_llm_ledger(monkeypatch, tmp_path)
    patched_calls = []

    class FakeResp:
        status_code = 200
        text = "ok"

        def json(self):
            return _ok_openai_payload('{"via": "monkeypatch"}')

    def fake_post(url, **kwargs):
        patched_calls.append((url, kwargs))
        return FakeResp()

    # Even if a pooled client is present, monkeypatching httpx.post must bypass it.
    poison_client = httpx.Client(
        transport=httpx.MockTransport(lambda req: pytest.fail("must use monkeypatched httpx.post"))
    )
    monkeypatch.setattr(llm, "_HTTP_CLIENT", poison_client)
    monkeypatch.setattr(llm.httpx, "post", fake_post)
    try:
        res = llm.call("gpt-6.1-sol", "sys", "return json", max_out=50, timeout=7)
        assert res["json"] == {"via": "monkeypatch"}
        assert len(patched_calls) == 1
        assert patched_calls[0][1]["timeout"] == 7
    finally:
        poison_client.close()


# ---------------------------------------------------------------------------
# 4. contract.py: _ZERO_RESULTS_RE canonical 404 / not-found absence cues
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("text", [
    "No results found",
    "0 results",
    "Nothing found",
    "0 found",
    "Page not found",
    "This page could not be found.",
    "The page you requested was not found",
    "404 Not Found",
    "404 - Page Not Found",
    "404: Not Found",
    "404 — Not Found",
    "HTTP 404 Not Found",
    "Error 404: Page not found",
    "Not Found (404)",
    "Package 'nonexistent-pkg' not found",
    "Crate zzz-missing not found",
    "Not found: foo-bar",
    "User alice_99 was not found",
    "Repository nonexistent-repo could not be found",
])
def test_zero_results_evidence_accepts_canonical_404_and_target_bound_not_found(text):
    assert contract.zero_results_evidence(text) is True


@pytest.mark.parametrize("text", [
    "Not found",
    "Error: Not found",
    "Sorry, this could not be found",
    "If key is not found, returns None",
    "Returns 404 Not Found when the resource does not exist",
    "Raises KeyError if not found",
    "When item is not found in cache",
    "We have not found any regressions in this release",
    "Cart: 0 items",
    "Item not found in cart",
    "Product not found in wishlist",
    "Item was found",
    "Latest additions",
    "A long documentation paragraph " + ("word " * 45) + "was not found in the index.",
])
def test_zero_results_evidence_rejects_false_positive_not_found_and_commerce_lines(text):
    assert contract.zero_results_evidence(text) is False


def test_zero_results_evidence_still_rejects_related_region_for_404_cues():
    page = "Product Alpha $12\nRelated items\nPage not found"
    assert contract.zero_results_evidence(page, "Related items\nPage not found") is False


def test_validate_verified_absence_accepts_404_page_with_bound_target_and_rejects_bare_not_found():
    spec = contract.StepSpec.from_task({
        "task": "Does zzz-missing exist?",
        "site": "example.test",
        "start_url": "https://example.test/",
        "id": "absence-404",
        "task_kind": "extract_records",
        "output_schema": {"type": "array", "fields": ["name"]},
    })
    res = {
        "answer": [],
        "final_url": "https://example.test/packages/zzz-missing",
        "final_text": "404 Not Found\nPackage zzz-missing not found",
        "full_text": "404 Not Found\nPackage zzz-missing not found",
        "final_links": [],
        "requests": [],
    }
    vj_ok = {
        "verdict": "pass",
        "absence": {
            "verified": True,
            "query": "zzz-missing",
            "evidence_span": "404 Not Found",
            "scope": "exhaustive_index",
        },
    }
    why, details = sg.validate_verified_absence({"task": "Does zzz-missing exist?"}, res, vj_ok, "example.test", spec)
    assert why is None and details is not None

    res_bare = dict(res, final_text="Not found", full_text="Not found")
    vj_bare = {
        "verdict": "pass",
        "absence": {
            "verified": True,
            "query": "zzz-missing",
            "evidence_span": "Not found",
            "scope": "exhaustive_index",
        },
    }
    why_bare, details_bare = sg.validate_verified_absence(
        {"task": "Does zzz-missing exist?"}, res_bare, vj_bare, "example.test", spec
    )
    assert details_bare is None and why_bare and "evidence span itself" in why_bare


def test_llm_call_forwards_effort_for_anthropic_models(monkeypatch):
    from atlas import providers
    seen = []

    def fake_complete(model, system, prompt, **kw):
        seen.append(model)
        return providers.LLMResponse(
            text='{"ok": true}', json={"ok": True}, usd=0.001, latency_s=0.1,
            tokens={"in": 10, "out": 5}, provider="anthropic", model="claude-sonnet-5-5",
            billing_mode="api",
        )

    monkeypatch.setattr(providers, "complete", fake_complete)
    llm.call("anthropic:claude-sonnet-5-5", "sys", "user", effort="low")
    llm.call("anthropic:claude-sonnet-5-5@medium", "sys", "user", effort="low")
    assert seen == ["anthropic:claude-sonnet-5-5@low", "anthropic:claude-sonnet-5-5@medium"]
