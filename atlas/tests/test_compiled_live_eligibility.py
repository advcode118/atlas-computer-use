"""Offline regressions for compiling ordinary live-style pages to safe HTTP replay."""

import httpx
import pytest

from atlas import compiled as c

READ = "def run(page, params):\n    goto(page, 'u')\n    return read_field(page, 'p')"
URL = "https://docs.test/page"
HOST = "docs.test"


def pages(by_url):
    def fetch(url, timeout=15.0):
        html = by_url.get(url)
        return (html or "", url, 200 if html else 404)
    return fetch


def compile_strict(monkeypatch, html, answer="Answer", url=URL, **kwargs):
    monkeypatch.setattr(c, "fetch", pages({url: html}))
    log = [["GET", url, True, False]]
    return c.compile_one(READ, url, answer, requests=log, site="docs.test", allowed_hosts=["docs.test"], **kwargs)


def test_browser_verified_run_compiles_external_stylesheet_and_benign_embedded_css(monkeypatch):
    html = """<html><head><link rel="stylesheet" href="/site.css">
    <style>body { color: #222 } .note { display: block; margin: 1em }</style></head>
    <body><main><p>Answer</p></main></body></html>"""
    monkeypatch.setattr(c, "fetch", pages({URL: html}))

    entry, why = c.build(READ, URL, "Answer")
    assert entry is None and "visibility" in why

    log = [["GET", URL, True, False]]
    entry, why = c.compile_one(READ, URL, "Answer", requests=log, site=HOST, allowed_hosts=[HOST])
    assert why == "ok" and entry["browser_visibility_verified"] is True
    result = c.replay(entry)
    assert result["answer"] == "Answer" and result["error"] is None


@pytest.mark.parametrize("selector", [
    "#answer",
    ".answer",
    "p.answer",
    "main .answer",
    "p[data-hidden]",
    "*[data-hidden]",
])
def test_embedded_hiding_rules_fail_closed_when_their_selector_matches(selector):
    html = f"""<html><body><style>{selector} {{ display: none }}</style>
    <main><p id="answer" class="answer" data-hidden="1">Answer</p></main></body></html>"""
    root = c.parse(html)
    node = next(n for n in c.walk(root) if n.tag == "p")
    assert not c.rendered(node)
    assert "Answer" not in c.page_text(root)


@pytest.mark.parametrize("declaration", [
    "display: none",
    "visibility: hidden",
    "opacity: 0",
    "opacity: 0.0",
    "clip-path: inset(50%)",
    "font-size: 0",
    "font-size: 0px",
    "opacity: var(--zero)",
    "opacity: calc(0)",
    "font-size: calc(0px)",
    "display: var(--display)",
])
def test_embedded_hiding_declarations_are_statically_hidden_or_fail_closed(declaration):
    html = f"""<html><body><style>.answer {{ {declaration} }}</style>
    <main><p class="answer">Answer</p></main></body></html>"""
    root = c.parse(html)
    node = next(n for n in c.walk(root) if n.tag == "p")
    assert not c.rendered(node)
    assert "Answer" not in c.page_text(root)


def test_targeted_css_analysis_ignores_nonmatching_rules_and_uses_visible_duplicates(monkeypatch):
    unrelated = """<html><head><style>.missing { display: none }</style></head>
    <body><main><p>Answer</p></main></body></html>"""
    entry, why = compile_strict(monkeypatch, unrelated)
    assert why == "ok" and entry

    duplicated = """<html><head><style>.hidden { display: none }</style></head>
    <body><main><div class="hidden"><p>Answer</p></div><section><p>Answer</p></section></main></body></html>"""
    entry, why = compile_strict(monkeypatch, duplicated)
    assert why == "ok" and entry
    assert c.replay(entry)["answer"] == "Answer"


def test_benign_embedded_style_no_longer_blocks_bare_build(monkeypatch):
    html = """<html><head><style>
    body { color: #222; width: auto } .answer { display: block; font-size: medium; color: inherit }
    </style></head><body><main><p class="answer">Answer</p></main></body></html>"""
    monkeypatch.setattr(c, "fetch", pages({URL: html}))
    entry, why = c.build(READ, URL, "Answer")
    assert why == "ok" and entry and "browser_visibility_verified" not in entry


def test_nested_and_escaped_stylesheet_hiding_rules_are_not_missed():
    nested = """<html><body><style>.holder { .answer { display: none } }</style>
    <div class="holder"><p class="answer">Answer</p></div></body></html>"""
    root = c.parse(nested)
    node = next(n for n in c.walk(root) if n.tag == "p")
    assert not c.rendered(node)

    escaped = r'<html><body><style>.hid\64 en{display:none}</style><p class="hidden">Answer</p></body></html>'
    root = c.parse(escaped)
    node = next(n for n in c.walk(root) if n.tag == "p")
    assert not c.rendered(node)


def test_css_import_remains_fail_closed_even_with_browser_visibility_proof(monkeypatch):
    html = """<html><head><style>@import url("/site.css");</style></head>
    <body><main><p>Answer</p></main></body></html>"""
    entry, why = compile_strict(monkeypatch, html)
    assert entry is None and "visibility" in why

    proven = {"url": URL, "selector": {"id": "holder", "steps": [["p", []]]},
              "browser_visibility_verified": True}
    monkeypatch.setattr(c, "fetch", pages({URL: '<html><head><style>@import url("/x.css")</style></head>'
                                            '<body><div id="holder"><p>Answer</p></div></body></html>'}))
    assert "visibility" in c.replay(proven)["error"]


@pytest.mark.parametrize("container", ["template", "noscript", "iframe"])
def test_inert_container_styles_do_not_hide_outer_document_text(monkeypatch, container):
    html = (f'<html><body><{container}><style>.answer{{display:none}}</style></{container}>'
            '<main><p class="answer">Answer</p></main></body></html>')
    entry, why = compile_strict(monkeypatch, html)
    assert why == "ok" and entry


def test_svg_style_is_document_css_and_still_hides_matching_html():
    html = """<html><body><svg><style>p { display: none }</style></svg>
    <main><p>Answer</p></main></body></html>"""
    root = c.parse(html)
    node = next(n for n in c.walk(root) if n.tag == "p")
    assert not c.rendered(node)


def test_scalar_prose_answer_context_falls_back_to_p_pre_and_blockquote():
    for tag in ("p", "pre", "blockquote"):
        html = f"<html><body><main><{tag}>Release answer context</{tag}></main></body></html>"
        root = c.parse(html)
        node = next(n for n in c.walk(root) if n.tag == tag)
        assert c.answer_contexts(root, node)[0]["row"] == "Release answer context"


@pytest.mark.parametrize("container", ["nav", "footer", "aside"])
def test_scalar_prose_answer_context_excludes_chrome_containers(container):
    html = f"<html><body><{container}><p>Navigation answer</p></{container}></body></html>"
    root = c.parse(html)
    node = next(n for n in c.walk(root) if n.tag == "p")
    assert c.answer_contexts(root, node)[0]["row"] == ""


def test_long_and_structured_prose_rows_do_not_use_scalar_fallback():
    long_text = "x" * 1001
    root = c.parse(f"<html><body><main><p>{long_text}</p></main></body></html>")
    node = next(n for n in c.walk(root) if n.tag == "p")
    assert c.answer_contexts(root, node)[0]["row"] == ""

    root = c.parse("<html><body><main><p>Answer</p></main></body></html>")
    node = next(n for n in c.walk(root) if n.tag == "p")
    assert c.answer_contexts(root, node)[0]["row"] == "Answer"
    assert c.answer_contexts(root, node, allow_prose=False)[0]["row"] == ""


def test_text_plain_is_wrapped_safely_and_can_compile(monkeypatch):
    def handler(request):
        return httpx.Response(200, content=b"Answer <not-html> & text",
                              headers={"content-type": "text/plain; charset=utf-8"})

    monkeypatch.setattr(c, "_TRANSPORT", httpx.MockTransport(handler))
    html, url, status = c.fetch("https://docs.test/rfc.txt")
    assert status == 200 and url == "https://docs.test/rfc.txt"
    assert html == "<!doctype html><html><body><pre>Answer &lt;not-html&gt; &amp; text</pre></body></html>"

    def exact_handler(request):
        return httpx.Response(200, content=b"Answer", headers={"content-type": "text/plain"})

    monkeypatch.setattr(c, "_TRANSPORT", httpx.MockTransport(exact_handler))
    log = [["GET", "https://docs.test/rfc.txt", True, False]]
    entry, why = c.compile_one(READ, "https://docs.test/rfc.txt", "Answer", requests=log,
                               site=HOST, allowed_hosts=[HOST])
    assert why == "ok" and entry
    assert c.replay(entry)["answer"] == "Answer"


def test_text_plain_attachment_is_not_treated_as_html(monkeypatch):
    def handler(request):
        return httpx.Response(200, content=b"Answer", headers={
            "content-type": "text/plain",
            "content-disposition": 'attachment; filename="answer.txt"',
        })

    monkeypatch.setattr(c, "_TRANSPORT", httpx.MockTransport(handler))
    html, _url, status = c.fetch("https://docs.test/answer.txt")
    assert status == 200 and html == ""


def test_www_alias_is_allowed_for_auto_derived_compile_hosts_but_not_strict_fetch_envelopes(monkeypatch):
    start = "https://sqlite.org/spec"
    final = "https://www.sqlite.org/spec"
    page = '<html><body><main><p>Answer</p></main></body></html>'

    def handler(request):
        if str(request.url) == start:
            return httpx.Response(302, headers={"location": final})
        if str(request.url) == final:
            return httpx.Response(200, html=page)
        return httpx.Response(404)

    monkeypatch.setattr(c, "_TRANSPORT", httpx.MockTransport(handler))
    with pytest.raises(c.OutboundURLBlocked, match="outside the allowed site host set"):
        c.fetch(start, site="sqlite.org", allowed_hosts=["sqlite.org"])

    log = [["GET", final, True, False]]
    entry, why = c.compile_one(READ, start, "Answer", requests=log,
                               site="sqlite.org", allowed_hosts=["sqlite.org"],
                               allowed_hosts_auto_derived=True)
    assert why == "ok" and entry["final_url"] == final
    assert entry["allowed_hosts_auto_derived"] is True
    assert c.replay(entry)["answer"] == "Answer"

    explicit_entry, explicit_why = c.compile_one(READ, start, "Answer", requests=log,
                                                 site="sqlite.org", allowed_hosts=["sqlite.org"])
    assert explicit_entry is None and "outside the allowed site host set" in explicit_why

    explicit_replay = c.replay(entry, allowed_hosts=["sqlite.org"])
    assert explicit_replay["answer"] is None
    assert "outside the allowed site host set" in explicit_replay["error"]


def test_multi_host_compile_envelope_does_not_widen_www_alias(monkeypatch):
    start = "https://sqlite.org/spec"
    final = "https://www.sqlite.org/spec"

    def handler(request):
        if str(request.url) == start:
            return httpx.Response(302, headers={"location": final})
        return httpx.Response(200, html='<html><body><p>Answer</p></body></html>')

    monkeypatch.setattr(c, "_TRANSPORT", httpx.MockTransport(handler))
    log = [["GET", final, True, False]]
    entry, why = c.compile_one(READ, start, "Answer", requests=log,
                               site="sqlite.org", allowed_hosts=["sqlite.org", "example.org"])
    assert entry is None and "outside the allowed site host set" in why
