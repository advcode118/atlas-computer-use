"""Offline checks for the ATLAS_HTTP_WIDE compile rules (atlas/compiled.py): saved HTML fixtures, fetch faked."""
from pathlib import Path
import socket

import httpx
import pytest

from atlas import compiled as c

FIX = Path(__file__).parent / "fixtures" / "http"
SPEC = (FIX / "spec_versions.html").read_text(encoding="utf-8")
TAGS = (FIX / "tag_table.html").read_text(encoding="utf-8")
RESULTS = (FIX / "pkg_search.html").read_text(encoding="utf-8")
DETAILS = (FIX / "pkg_details.html").read_text(encoding="utf-8")
READ = "def run(page, params):\n    goto(page, 'u')\n    return find_text(page, params['v'])"
BASE = "https://pkgs.example.org/packages/"
FINAL = BASE + "extra/x86_64/nginx/"
SEARCH_URL = BASE + "?repo=Extra&q=nginx"
SEARCH = ("def run(page, params):\n    goto(page, 'https://pkgs.example.org/packages/')\n"
          "    search_form(page, 'input#q', params['package'])\n"
          "    page.get_by_role('link', name=params['package'], exact=True).click()\n    return read_field(page, 'h2')")
LOG = [["GET", BASE, True, False], ["GET", SEARCH_URL, True, False], ["GET", FINAL, True, False]]


@pytest.fixture(autouse=True)
def wide_on(monkeypatch):
    monkeypatch.setenv("ATLAS_HTTP_WIDE", "1")
    monkeypatch.delenv("ATLAS_STORAGE_STATE", raising=False)


def pages(by_url):
    def fetch(u, timeout=15.0):
        html = by_url.get(u)
        return (html or "", u, 200 if html else 404)
    return fetch


def test_wide_is_on_by_default_and_respects_explicit_opt_out(monkeypatch):
    monkeypatch.delenv("ATLAS_HTTP_WIDE", raising=False)
    monkeypatch.setattr(c, "fetch", pages({"u": SPEC}))
    assert c.WIDE_ON()
    entry, why = c.build(READ, "u", "2017-08-01", params={"v": "0.28"})
    assert entry is not None and why == "ok"

    # Explicitly setting ATLAS_HTTP_WIDE=0 disables wide compilation and blocks serving wide rows.
    monkeypatch.setenv("ATLAS_HTTP_WIDE", "0")
    assert not c.WIDE_ON()
    entry_off, why_off = c.build(READ, "u", "2017-08-01", params={"v": "0.28"})
    assert entry_off is None and "whole text" in why_off
    monkeypatch.setattr(c, "fetch", pages({SEARCH_URL: RESULTS, FINAL: DETAILS}))
    entry_s, why_s = c.build(SEARCH, FINAL, "nginx 1.30.7-1", requests=LOG, params={"package": "nginx"})
    assert entry_s is None and "action" in why_s
    monkeypatch.setattr(c, "fetch", pages({"u": SPEC}))
    r = c.replay(entry)
    assert r["answer"] is None and "ATLAS_HTTP_WIDE=0" in r["error"]


def test_context_rule_reads_a_piece_of_a_list_item(monkeypatch):
    monkeypatch.setattr(c, "fetch", pages({"u": SPEC}))
    entry, why = c.build(READ, "u", "2017-08-01", params={"v": "0.28"}, wide=True)
    assert why == "ok" and entry["context"].startswith("^0\\.28")  # keyed on the slot value, as the script was
    assert c.replay(entry)["answer"] == "2017-08-01"
    # a new version above it moves nothing; the date of a changed entry is read fresh
    monkeypatch.setattr(c, "fetch", pages({"u": SPEC.replace("<ul>", '<ul>\n<li><a href="/0.32/">0.32</a> '
                                                                   "(2026-01-01) (view changes | test cases)</li>")}))
    assert c.replay(entry)["answer"] == "2017-08-01"
    monkeypatch.setattr(c, "fetch", pages({"u": SPEC.replace("2017-08-01", "2017-08-02")}))
    assert c.replay(entry)["answer"] == "2017-08-02"


def test_context_rule_misses_when_the_keyed_row_is_gone(monkeypatch):
    monkeypatch.setattr(c, "fetch", pages({"u": TAGS}))
    entry, why = c.build(READ, "u", "0x0005", params={"v": "GPSAltitudeRef"}, wide=True)
    assert why == "ok" and "GPSAltitudeRef" in entry["context"]  # whole-text td is not unique: 7 cells match
    assert c.replay(entry)["answer"] == "0x0005"
    gone = TAGS.replace("<td>GPSAltitudeRef</td>", "<td>GPSAltitudeReference</td>")
    monkeypatch.setattr(c, "fetch", pages({"u": gone.replace("GPSAltitudeReference", "GPSAltRef")}))
    r = c.replay(entry)
    assert r["answer"] is None and "0 pieces" in r["error"]  # never the neighbour's 0x0006


def test_context_rule_needs_literal_text_not_just_the_answer_shape(monkeypatch):
    html = ("<html><body><table><tr><td>float</td><td>~6-9 digits</td></tr>"
            "<tr><td>decimal</td><td>28-29 digits</td></tr></table></body></html>")
    monkeypatch.setattr(c, "fetch", pages({"u": html}))
    entry, why = c.build(READ, "u", "28-29 digits", params={"t": "decimal"}, wide=True)
    assert why == "ok" and "decimal" in entry["context"]  # the row, keyed on the slot, not the cell's shape alone
    entry, why = c.build(READ, "u", "28-29 digits", params={}, wide=True)
    assert entry is None or "decimal" in entry["context"]


def test_context_rule_refuses_an_ambiguous_piece(monkeypatch):
    html = "<html><body><ul><li>Release 3.2.2 is final</li><li>Release 3.2.2 is final</li></ul></body></html>"
    monkeypatch.setattr(c, "fetch", pages({"u": html}))
    entry, why = c.build(READ, "u", "3.2.2", params={}, wide=True)
    assert entry is None


def test_get_search_compiles_and_replays_with_the_hop(monkeypatch):
    monkeypatch.setattr(c, "fetch", pages({SEARCH_URL: RESULTS, FINAL: DETAILS}))
    entry, why = c.build(SEARCH, FINAL, "nginx 1.30.7-1", requests=LOG, params={"package": "nginx"}, wide=True)
    assert why == "ok" and entry["hops"] == [SEARCH_URL]
    r = c.replay(entry)
    assert r["answer"] == "nginx 1.30.7-1" and r["error"] is None
    # results no longer link the page the browser opened: miss, the browser runs the search
    monkeypatch.setattr(c, "fetch", pages({SEARCH_URL: RESULTS.replace("x86_64/nginx/", "x86_64/nginx2/"),
                                           FINAL: DETAILS}))
    r = c.replay(entry)
    assert r["answer"] is None and "hop" in r["error"]


def test_any_background_post_blocks_compilation_even_without_a_slot(monkeypatch):
    monkeypatch.setattr(c, "fetch", pages({SEARCH_URL: RESULTS, FINAL: DETAILS}))
    log = LOG + [["POST", "https://stats.example.net/collect", False, False]]
    entry, why = c.build(SEARCH, FINAL, "nginx 1.30.7-1", requests=log, params={"package": "nginx"}, wide=True)
    assert entry is None and "POST" in why


def test_write_and_submit_scripts_are_refused(monkeypatch):
    monkeypatch.setattr(c, "fetch", pages({SEARCH_URL: RESULTS, FINAL: DETAILS}))
    p = {"package": "nginx"}
    form = ("def run(page, params):\n    page.fill('#name', 'Alex')\n    page.fill('#email', 'a@b.c')\n"
            "    page.fill('#msg', 'hello there')\n    page.click('#send')\n    return read_field(page, 'h2')")
    cases = {
        "contact form (3 typed values)": (form, LOG),
        "fill_form helper": ("def run(page, params):\n    fill_form(page, {}, {'q': 'nginx'}, '#go')\n    return 1", LOG),
        "checkbox": (SEARCH.replace("    page.get_by_role", "    page.check('#agree')\n    page.get_by_role"), LOG),
        "typing in a loop": ("def run(page, params):\n    for v in params.values():\n        page.fill('#q', v)\n"
                             "    return 1", LOG),
        "key other than Enter": (SEARCH.replace("search_form(page, 'input#q', params['package'])",
                                                "page.fill('#q', params['package'])\n    page.press('#q', 'Tab')"), LOG),
        "POST carrying the query": (SEARCH, LOG + [["POST", "https://api.example.net/save", False, True]]),
        "POST to the site's host": (SEARCH, LOG + [["POST", BASE + "subscribe", False, False]]),
        "POST row without the flag": (SEARCH, LOG + [["POST", "https://api.example.net/save", False]]),
        "query sent only by XHR": (SEARCH, [["GET", BASE, True, False], ["GET", FINAL, True, False]]),
        "no request log": (SEARCH, None),
    }
    for name, (code, log) in cases.items():
        entry, why = c.build(code, FINAL, "nginx 1.30.7-1", requests=log, params=p, wide=True)
        assert entry is None, name
    monkeypatch.setenv("ATLAS_STORAGE_STATE", "state.json")  # signed-in run
    entry, why = c.build(SEARCH, FINAL, "nginx 1.30.7-1", requests=LOG, params=p, wide=True)
    assert entry is None and "signed-in" in why


def test_empty_answer_is_never_compiled(monkeypatch):
    monkeypatch.setattr(c, "fetch", pages({"u": SPEC}))
    entry, why = c.build(READ, "u", "", wide=False)
    assert entry is None and why == "empty answer"


def _answer_entry(url):
    return {"url": url, "selector": {"id": "holder", "steps": [["p", []]]}, "answer": "Answer"}


def test_manual_redirects_are_authorized_bounded_and_audited(monkeypatch):
    start, final = "https://service.test/start", "https://service.test/final"
    page = '<html><body><div id="holder"><p>Answer</p></div></body></html>'

    def redirects(req):
        if str(req.url) == start:
            return httpx.Response(302, headers={"location": final})
        return httpx.Response(200, html=page)

    monkeypatch.setattr(c, "_TRANSPORT", httpx.MockTransport(redirects))
    result = c.replay(_answer_entry(start))
    assert result["answer"] == "Answer" and result["error"] is None
    assert result["requests"] == [["GET", start, True, False], ["GET", final, True, False]]
    assert [row["url"] for row in result["request_audit"]] == [start, final]

    entry, why = c.build(READ, start, "Answer")
    assert why == "ok" and entry["final_url"] == final
    assert [row["url"] for row in entry["compile_request_audit"]] == [start, final]

    sent = []

    def offsite(req):
        sent.append(str(req.url))
        return httpx.Response(302, headers={"location": "https://evil.test/final"})

    monkeypatch.setattr(c, "_TRANSPORT", httpx.MockTransport(offsite))
    result = c.replay(_answer_entry(start))
    assert result["answer"] is None and "outside the allowed site host set" in result["error"]
    assert sent == [start]  # the unauthorized redirect target was rejected before any connection

    def loop(req):
        return httpx.Response(302, headers={"location": start})

    monkeypatch.setattr(c, "_TRANSPORT", httpx.MockTransport(loop))
    result = c.replay(_answer_entry(start))
    assert result["answer"] is None and "too many redirect hops" in result["error"]
    assert len(result["requests"]) == 6  # the first request plus five authorized redirect hops


def test_non_public_ip_literals_and_resolutions_are_blocked_with_loopback_exception(monkeypatch):
    sent = []

    def handler(req):
        sent.append(str(req.url))
        return httpx.Response(200, html="<html><body>ok</body></html>")

    monkeypatch.setattr(c, "_TRANSPORT", httpx.MockTransport(handler))
    with pytest.raises(c.OutboundURLBlocked, match="non-public IP"):
        c.fetch("https://192.168.1.10/x", allowed_hosts=["192.168.1.10"])
    assert sent == []

    def private_resolution(host, port, type=socket.SOCK_STREAM):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.8", port))]

    monkeypatch.setattr(socket, "getaddrinfo", private_resolution)
    with pytest.raises(c.OutboundURLBlocked, match="resolves to a non-public IP"):
        c.fetch("https://service.test/x")
    assert sent == []

    monkeypatch.undo()  # restore the socket before the loopback MockTransport check
    monkeypatch.setattr(c, "_TRANSPORT", httpx.MockTransport(handler))
    html, url, status = c.fetch("http://127.0.0.1:8080/x")
    assert status == 200 and url == "http://127.0.0.1:8080/x" and html


def test_http_error_replies_never_extract_and_carry_external_blocks(monkeypatch):
    for status, kind in ((403, "http_status"), (500, "server_error")):
        monkeypatch.setattr(c, "_TRANSPORT", httpx.MockTransport(
            lambda req, status=status: httpx.Response(status, html='<html><body><div id="holder"><p>Answer</p></div></body></html>')))
        result = c.replay(_answer_entry("https://service.test/x"))
        assert result["answer"] is None and result["error"]
        assert result["external_block"] == {"source": "compiled_http", "kind": kind, "status": status,
                                            "url": "https://service.test/x",
                                            "reason": result["external_block"]["reason"]}
        entry, why = c.build(READ, "https://service.test/x", "Answer")
        assert entry is None and f"HTTP {status}" in why


def test_compile_one_enforces_eligibility_for_click_only_scripts(monkeypatch):
    final = "https://shop.test/item"
    html = '<html><body><div id="holder"><p>Answer</p></div></body></html>'
    monkeypatch.setattr(c, "fetch", pages({final: html}))
    click_only = ("def run(page, params):" + chr(10) + "    page.get_by_role('link', name='Item').click()" + chr(10) +
                  "    return read_field(page, 'p')")
    log = [["GET", final, True, False]]
    entry, why = c.compile_one(click_only, final, "Answer", requests=log)
    assert why == "ok" and entry["compile_requests"] and entry["compile_request_audit"]

    entry, why = c.compile_one(click_only, final, "Answer")
    assert entry is None and "no observed successful GET navigation" in why

    refusals = [
        ({"requests": []}, "no observed successful GET navigation"),
        ({"requests": log + [["POST", "https://other.test/beacon", False, False]]}, "POST"),
        ({"requests": log, "write_observed": True}, "observed a write"),
        ({"requests": log, "requests_truncated": True}, "truncated"),
        ({"requests": log, "auth_state": "member"}, "not anonymous"),
        ({"requests": log, "effect_class": "session_write"}, "not read_only"),
        ({"requests": log, "site": "shop.test@anon"}, "auth-qualified"),
        ({"requests": log, "site": "shop.test#member"}, "auth-qualified"),
    ]
    for kwargs, expected in refusals:
        entry, why = c.compile_one(click_only, final, "Answer", **kwargs)
        assert entry is None and expected in why
    monkeypatch.setenv("ATLAS_STORAGE_STATE", "state.json")
    entry, why = c.compile_one(click_only, final, "Answer", requests=log)
    assert entry is None and "signed-in" in why
    monkeypatch.delenv("ATLAS_STORAGE_STATE")
    entry, why = c.build(click_only, final, "Answer", requests=[], wide=True)
    assert entry is None and "no observed successful GET navigation" in why
    entry, why = c.compile_one("def run(page, params):" + chr(10) +
                               "    page.context.add_cookies([{'name':'s','value':'x','url':'https://shop.test'}])" + chr(10) +
                               "    return read_field(page, 'p')", final, "Answer", requests=log)
    assert entry is None and "cookie/storage auth" in why


def test_url_binding_uses_complete_components_and_rejects_routing_values():
    donor = {"title": "Sharp Objects", "q": "nginx"}
    path_url = "https://x.test/book/sharp-objects"
    slots = c.derive_url_slots(path_url, donor)
    assert slots["title"][0]["component"] == "path"
    rendered, error = c.render_url_with_params(path_url, donor, {**donor, "title": "Dark Places"}, slots)
    assert error is None and rendered == "https://x.test/book/dark-places"
    for bad in ("../x", "a/b", "a" + chr(92) + "b", "x%2Fy", "x%252f", "x%5cy", "x%250a", "line" + chr(10)):
        rendered, error = c.render_url_with_params(path_url, donor, {**donor, "title": bad}, slots)
        assert rendered is None and error

    query_url = "https://x.test/search?q=nginx&x=1"
    slots = c.derive_url_slots(query_url, donor)
    assert slots["q"][0]["key"] == "q"
    rendered, error = c.render_url_with_params(query_url, donor, {**donor, "q": "a b"}, slots)
    assert error is None and rendered == "https://x.test/search?q=a+b&x=1"

    # Donor text inside a larger segment or in a query NAME is not a bindable value component.
    assert c.derive_url_slots("https://x.test/book/prefix-sharp-objects-suffix", donor)["title"] == []
    assert c.derive_url_slots("https://x.test/search?nginx=1", donor)["q"] == []
    # Path decoding is percent-only: '+' is literal there, while parse_qsl treats it as a query space.
    assert c.derive_url_slots("https://x.test/book/a+b", {"v": "a b"})["v"] == []
    assert c.derive_url_slots("https://x.test/book/a+b", {"v": "a+b"})["v"]
    assert c.derive_url_slots("https://x.test/search?q=a+b", {"v": "a b"})["v"]
