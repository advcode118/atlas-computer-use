"""Offline checks for the ATLAS_HTTP_WIDE compile rules (atlas/compiled.py): saved HTML fixtures, fetch faked."""
from pathlib import Path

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


def test_wide_is_off_by_default(monkeypatch):
    monkeypatch.delenv("ATLAS_HTTP_WIDE", raising=False)
    monkeypatch.setattr(c, "fetch", pages({"u": SPEC}))
    assert not c.WIDE_ON()
    entry, why = c.build(READ, "u", "2017-08-01", params={"v": "0.28"})
    assert entry is None and "whole text" in why
    monkeypatch.setattr(c, "fetch", pages({SEARCH_URL: RESULTS, FINAL: DETAILS}))
    entry, why = c.build(SEARCH, FINAL, "nginx 1.30.7-1", requests=LOG, params={"package": "nginx"})
    assert entry is None and "action" in why
    # a row compiled by a wide rule is not served once the switch is off again
    monkeypatch.setattr(c, "fetch", pages({"u": SPEC}))
    entry, why = c.build(READ, "u", "2017-08-01", params={"v": "0.28"}, wide=True)
    assert why == "ok"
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


def test_background_beacon_to_another_host_is_not_a_write(monkeypatch):
    monkeypatch.setattr(c, "fetch", pages({SEARCH_URL: RESULTS, FINAL: DETAILS}))
    log = LOG + [["POST", "https://stats.example.net/collect", False, False]]
    entry, why = c.build(SEARCH, FINAL, "nginx 1.30.7-1", requests=log, params={"package": "nginx"}, wide=True)
    assert why == "ok"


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


def test_a_read_only_click_script_that_posted_to_the_site_is_refused_when_wide(monkeypatch):
    monkeypatch.setattr(c, "fetch", pages({FINAL: DETAILS}))
    code = "def run(page, params):\n    goto(page, 'u')\n    page.click('#add-to-cart')\n    return read_field(page, 'h2')"
    log = [["GET", FINAL, True, False], ["POST", BASE + "cart", False, False]]
    entry, why = c.build(code, FINAL, "nginx 1.30.7-1", requests=log, params={}, wide=True)
    assert entry is None and "POST" in why
    entry, why = c.build(code, FINAL, "nginx 1.30.7-1", requests=log[:1], params={}, wide=True)
    assert why == "ok"


def test_empty_answer_is_never_compiled(monkeypatch):
    monkeypatch.setattr(c, "fetch", pages({"u": SPEC}))
    entry, why = c.build(READ, "u", "", wide=False)
    assert entry is None and why == "empty answer"
