"""Offline regressions for structured/static HTTP replay compilation fixes."""

import httpx
import pytest

from atlas import compiled as c

READ = "def run(page, params):\n    goto(page, 'u')\n    return read_field(page, 'p')"
KV_HTML = """<html><body><div id="content"><table>
<tr><th>Release date</th><td>September 13, 2022</td></tr>
<tr><th>Total characters</th><td>149,186</td></tr>
</table></div></body></html>"""
KV_ANSWER = {"release_date": "September 13, 2022", "total_characters": "149,186"}


@pytest.fixture(autouse=True)
def wide_and_anonymous(monkeypatch):
    monkeypatch.setenv("ATLAS_HTTP_WIDE", "1")
    monkeypatch.delenv("ATLAS_STORAGE_STATE", raising=False)


def pages(by_url):
    def fetch(url, timeout=15.0):
        html = by_url.get(url)
        return (html or "", url, 200 if html else 404)
    return fetch


def compile_kv(monkeypatch, html=KV_HTML, answer=None, **kwargs):
    monkeypatch.setattr(c, "fetch", pages({"u": html}))
    return c.build(READ, "u", KV_ANSWER if answer is None else answer, **kwargs)


def test_dict_answer_compiles_replays_and_captures_per_field_answer_contexts(monkeypatch):
    entry, why = compile_kv(monkeypatch)
    assert why == "ok" and set(entry["fields"]) == set(KV_ANSWER)
    assert all(spec.get("context") for spec in entry["fields"].values())  # labels key the row context

    result = c.replay(entry)
    assert result["answer"] == KV_ANSWER and result["error"] is None
    contexts = result["final_answer_field_contexts"]
    assert contexts["release_date"]["answer"] == "September 13, 2022"
    assert "Release date" in contexts["release_date"]["contexts"][0]["row"]
    assert "Total characters" in contexts["total_characters"]["contexts"][0]["row"]
    captured = result["final_answer_contexts"]
    assert captured["answer"] == KV_ANSWER and captured["answer"] is not result["answer"]
    assert {item["field"]: item["value"] for item in captured["fields"]} == KV_ANSWER
    result["answer"]["release_date"] = "mutated after capture"
    assert captured["answer"]["release_date"] == "September 13, 2022"

    # The structured extraction is all-or-nothing: when one keyed row is gone it is a clean browser fallback.
    changed = KV_HTML.replace("Total characters", "Character total")
    monkeypatch.setattr(c, "fetch", pages({"u": changed}))
    miss = c.replay(entry)
    assert miss["answer"] is None and miss["error"]


def test_dict_fields_extracted_from_prose_by_context(monkeypatch):
    html = """<html><body><main>
    <p>Unicode 15.0.0 was released on September 13, 2022.</p>
    <p>Unicode 15.0.0 adds a total of 149,186 characters.</p>
    </main></body></html>"""
    entry, why = compile_kv(monkeypatch, html)
    assert why == "ok" and c.replay(entry)["answer"] == KV_ANSWER
    assert all(spec.get("context_template") for spec in entry["fields"].values())


def test_dict_compilation_is_fail_closed_for_unsupported_or_ungrounded_fields(monkeypatch):
    for bad in (
        {},
        {"x": True},
        {"x": ["a"]},
        {"x": {"nested": "a"}},
        {"x": ""},
        {"x": "a", "": "b"},
    ):
        entry, why = compile_kv(monkeypatch, answer=bad)
        assert entry is None and why

    entry, why = compile_kv(monkeypatch, answer={"present": "149,186", "absent": "not on the page"})
    assert entry is None and "not in the GET page text" in why

    ambiguous = "<html><body><p>Answer</p><p>Answer</p></body></html>"
    entry, why = compile_kv(monkeypatch, ambiguous, {"a": "Answer"})
    assert entry is None and why

    entry, why = compile_kv(monkeypatch, answer=[{"name": "Alpha"}])
    assert entry is None and "record/list answers" in why


def test_exact_title_is_css_independent_but_body_text_still_requires_visibility_proof(monkeypatch):
    html = """<html><head><title>Exact Title</title><link rel="stylesheet" href="/x.css"></head>
    <body><p>Body answer</p></body></html>"""
    monkeypatch.setattr(c, "fetch", pages({"u": html}))

    entry, why = c.build(READ, "u", "Exact Title")
    assert why == "ok" and entry["source"] == "title"
    result = c.replay(entry)
    assert result["answer"] == "Exact Title" and result["error"] is None

    entry, why = c.build(READ, "u", "Body answer")
    assert entry is None and "visibility" in why
    entry, why = c.build(READ, "u", "Exact")  # title grounding is exact-title only, never a substring
    assert entry is None and "not in the GET page text" in why
    entry, why = c.build(READ, "u", {"title": "Exact Title", "body": "Body answer"})
    assert entry is None and "visibility" in why


def test_svg_title_is_not_document_title_and_replay_refuses_it(monkeypatch):
    html = '<html><head></head><body><svg><title>Wrong</title></svg><p>Visible</p></body></html>'
    assert c.page_title(c.parse(html)) == ""
    assert c.page_title(c.parse('<html><body><svg><title>Wrong</title></svg><title>Right</title></body></html>')) == "Right"

    monkeypatch.setattr(c, "fetch", pages({"u": html}))
    entry, why = c.build(READ, "u", "Wrong")
    assert entry is None and why
    result = c.replay({"url": "u", "source": "title"})
    assert result["answer"] is None and result["error"]


@pytest.mark.parametrize("style", [
    "opacity:0",
    "opacity: 0.0;",
    "font-size: 0px",
    "color: transparent",
    "clip-path: inset(50%)",
    "clip: rect(0 0 0 0)",
    "height: 0px",
    "width: 0",
    "opacity: 0.0 ! IMPORTANT",
    "font-size: 0px !important",
    "height: 0px !important",
    "width: 0 !important",
    "color: rgba(0, 0, 0, 0) !important",
    "text-indent: -999px",
    "left: -1000px",
    "top: -999px",
])
def test_inline_hiding_styles_are_not_rendered(style):
    root = c.parse(f'<html><body><div style="{style}"><span>Alpha</span></div></body></html>')
    node = next(n for n in c.walk(root) if n.tag == "div")
    assert node.hidden and not c.rendered(node)


def test_inline_opacity_zero_duplicate_does_not_win_over_visible_answer(monkeypatch):
    html = ('<html><body><div style="opacity:0"><span>Alpha</span></div>'
            '<div><span>Alpha</span></div></body></html>')
    monkeypatch.setattr(c, "fetch", pages({"u": html}))
    entry, why = c.build(READ, "u", "Alpha")
    assert why == "ok"
    result = c.replay(entry)
    assert result["answer"] == "Alpha" and result["error"] is None


@pytest.mark.parametrize("style", [
    "opacity: 0 !important",
    "display: none !important",
    "visibility: hidden !important",
    "color: transparent !important",
])
def test_important_inline_hiding_styles_do_not_compile_or_replay(monkeypatch, style):
    hidden_html = (f'<html><body><div style="{style}"><p>Hidden answer</p></div>'
                   '<p>visible filler</p></body></html>')
    assert "Hidden answer" not in c.page_text(c.parse(hidden_html))

    monkeypatch.setattr(c, "fetch", pages({"u": hidden_html}))
    entry, why = c.build(READ, "u", "Hidden answer")
    assert entry is None and "not in the GET page text" in why

    visible_html = '<html><body><p>Hidden answer</p><p>visible filler</p></body></html>'
    monkeypatch.setattr(c, "fetch", pages({"u": visible_html}))
    entry, why = c.build(READ, "u", "Hidden answer")
    assert why == "ok" and entry

    monkeypatch.setattr(c, "fetch", pages({"u": hidden_html}))
    result = c.replay(entry)
    assert result["answer"] is None and result["error"]
    assert "Hidden answer" not in result["final_text"]


def test_meta_declared_windows_1252_html_is_decoded_like_the_browser(monkeypatch):
    html = '<html><head><meta charset="windows-1252"></head><body><p>“Quoted value”</p></body></html>'
    payload = html.encode("cp1252")

    def handler(request):
        return httpx.Response(200, content=payload, headers={"content-type": "text/html"})

    def no_dns(host, port, type=0):
        raise OSError("offline")

    monkeypatch.setattr(c, "_TRANSPORT", httpx.MockTransport(handler))
    monkeypatch.setattr(c.socket, "getaddrinfo", no_dns)
    entry, why = c.build(READ, "https://encoding.test/x", "“Quoted value”")
    assert why == "ok"
    assert c.replay(entry)["answer"] == "“Quoted value”"


def test_same_answer_compares_structure_not_python_repr_and_handles_zero():
    assert c.same_answer({"b": "1", "a": " X "}, {"a": "x", "b": 1})
    assert not c.same_answer({"a": "x"}, {"a": "y"})
    assert not c.same_answer({"a": "x"}, {"a": "x", "b": "1"})
    assert c.same_answer(["a", {"b": "2"}], ["A", {"b": 2}])
    assert not c.same_answer(["a", "b"], ["b", "a"])
    assert c.same_answer(0, "0")
    assert not c.same_answer(None, "0")


def test_compile_one_keeps_anonymous_read_only_complete_audit_invariants(monkeypatch):
    final = "https://shop.test/item"
    html = '<html><body><main><p>Answer</p></main></body></html>'
    monkeypatch.setattr(c, "fetch", pages({final: html}))
    log = [["GET", final, True, False]]
    base = {"requests": log, "site": "shop.test", "allowed_hosts": ["shop.test"],
            "auth_state": "anon", "effect_class": "read_only"}
    entry, why = c.compile_one(READ, final, "Answer", **base)
    assert why == "ok" and entry

    refusals = [
        ({"requests": []}, "no observed successful GET navigation"),
        ({"requests": log + [["POST", "https://shop.test/beacon", False, False]]}, "POST"),
        ({"write_observed": True}, "observed a write"),
        ({"requests_truncated": True}, "truncated"),
        ({"auth_state": "member"}, "not anonymous"),
        ({"effect_class": "session_write"}, "not read_only"),
        ({"site": "shop.test#member"}, "auth-qualified"),
    ]
    for override, expected in refusals:
        kwargs = {**base, **override}
        entry, why = c.compile_one(READ, final, "Answer", **kwargs)
        assert entry is None and expected in why
    monkeypatch.setenv("ATLAS_STORAGE_STATE", "state.json")
    entry, why = c.compile_one(READ, final, "Answer", **base)
    assert entry is None and "signed-in" in why


def test_get_search_accepts_dict_request_rows_and_still_requires_get_navigation(monkeypatch):
    base = "https://pkgs.test/"
    search = base + "?q=nginx"
    final = base + "pkg/nginx"
    results = '<html><body><a href="https://pkgs.test/pkg/nginx">nginx</a></body></html>'
    details = '<html><body><main><h1>nginx 1.30</h1></main></body></html>'
    monkeypatch.setattr(c, "fetch", pages({search: results, final: details}))
    code = ("def run(page, params):\n"
            "    goto(page, 'https://pkgs.test/')\n"
            "    page.fill('#q', params['package'])\n"
            "    page.press('#q', 'Enter')\n"
            "    return read_field(page, 'h1')")
    log = [
        {"method": "GET", "url": base, "navigation": True},
        {"method": "GET", "url": search, "navigation": True},
        {"method": "GET", "url": final, "navigation": True},
    ]
    entry, why = c.build(code, final, "nginx 1.30", requests=log, params={"package": "nginx"}, wide=True)
    assert why == "ok" and entry["hops"] == [search]
    assert c.replay(entry)["answer"] == "nginx 1.30"

    head_log = [dict(row, method="HEAD") for row in log]
    entry, why = c.build(code, final, "nginx 1.30", requests=head_log, params={"package": "nginx"}, wide=True)
    assert entry is None and ("GET" in why or "navigation" in why)


def test_structured_parameterized_replay_is_url_bound_or_fails_closed(monkeypatch):
    donor_url = "https://docs.test/spec/9110"
    target_url = "https://docs.test/spec/9114"
    donor_html = '<html><body><main><h1>HTTP Semantics</h1><p class="group">Core</p></main></body></html>'
    target_html = '<html><body><main><h1>HTTP/3</h1><p class="group">Core</p></main></body></html>'
    monkeypatch.setattr(c, "fetch", pages({donor_url: donor_html, target_url: target_html}))
    donor_answer = {"title": "HTTP Semantics", "group": "Core"}
    entry, why = c.build(READ, donor_url, donor_answer, params={"rfc": "9110"}, wide=True)
    assert why == "ok"

    # Exact/donor-parameter reuse needs no model and unchanged parameters render the same URL.
    assert c.replay(entry)["answer"] == donor_answer
    # A changed parameter with a complete recorded path segment re-renders the URL and re-reads the target page.
    changed = c.replay(entry, params={"rfc": "9114"})
    assert changed["answer"] == {"title": "HTTP/3", "group": "Core"} and changed["error"] is None

    # Without a URL position, independent multi-slot row contexts are not proof of joint target identity.
    rfc_html = """<html><body><ul>
    <li><strong>RFC 9110</strong>: <a href="/9110">HTTP Semantics</a></li>
    <li><strong>RFC 9114</strong>: <a href="/9114">HTTP/3</a></li>
    </ul></body></html>"""
    monkeypatch.setattr(c, "fetch", pages({"u": rfc_html}))
    answer = {"rfc_9110": "HTTP Semantics", "rfc_9114": "HTTP/3"}
    params = {"rfc_1": "RFC 9110", "rfc_2": "RFC 9114"}
    entry, why = c.build(READ, "u", answer, params=params, wide=True)
    assert why == "ok"
    result = c.replay(entry, params={"rfc_1": "RFC 9204", "rfc_2": "RFC 9114"})
    assert result["answer"] is None and "target identity is not strong" in result["error"]


def test_scalar_numeric_answer_compiles_and_canary_comparison_accepts_the_same_number(monkeypatch):
    html = '<html><body><main><p>0</p></main></body></html>'
    monkeypatch.setattr(c, "fetch", pages({"u": html}))
    entry, why = c.build(READ, "u", 0)
    assert why == "ok"
    result = c.replay(entry)
    assert result["answer"] == "0" and c.same_answer(0, result["answer"])
