"""Offline unit and integration tests for reusable per-site parameterised skills in the code pilot."""
from __future__ import annotations

import http.server
import threading
from types import SimpleNamespace

import pytest

from atlas.compass import progrun
from atlas.compass.pageweb import BrowserThread, Page, Web
from atlas.compass.skills import (
    SkillStore,
    extract_skill_meta,
    normalize_output,
    parse_route_decision,
    requested_keys,
    validate_replay_result,
)


# ---- Local multi-entity fixture server ------------------------------------------------------------------------

ITEMS = {
    "2023": {
        "title": "State of the Global Climate 2023",
        "date": "19 March 2024",
        "count": 4,
        "summary": "Warmest year 2023",
    },
    "2024": {
        "title": "State of the Global Climate 2024",
        "date": "19 March 2025",
        "count": 5,
        "summary": "Warmest year 2024",
    },
}


class MultiItemHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _send(self, status: int, body: str) -> None:
        raw = body.encode("utf-8")
        self.send_response(status)
        self.send_header("content-type", "text/html; charset=utf-8")
        self.send_header("content-length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        with self.server.lock:
            self.server.hits.append(self.path)
        if self.path == "/":
            links = "".join(
                f'<li><a href="/pub/{yr}">{info["title"]}</a></li>' for yr, info in ITEMS.items()
            )
            self._send(200, f"<html><head><title>World Meteorological Org</title></head><body><h1>Publications</h1><ul>{links}</ul></body></html>")
            return
        if self.path.startswith("/pub/"):
            yr = self.path.split("/pub/", 1)[1].strip("/")
            info = ITEMS.get(yr)
            if not info:
                self._send(404, "not found")
                return
            self._send(
                200,
                f"<html><head><title>{info['title']} | World Meteorological Org</title></head>"
                f"<body><h1>{info['title']}</h1>"
                f"<div id='pub-date'>{info['date']}</div>"
                f"<div id='msg-count'>{info['count']}</div>"
                f"<div id='summary'>{info['summary']}</div></body></html>",
            )
            return
        if self.path == "/spa":
            with self.server.lock:
                n = self.server.hits.count("/spa")
            self._send(
                200,
                f"<html><body><div id='out'></div><script>document.getElementById('out').textContent='render-{n}';</script></body></html>",
            )
            return
        self._send(404, "missing")


@pytest.fixture
def site_server():
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), MultiItemHandler) as server:
        server.lock = threading.Lock()
        server.hits = []
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        yield SimpleNamespace(url=f"http://127.0.0.1:{server.server_port}", server=server)
        server.shutdown()
        thread.join()


def _param_skill_code(base_url: str) -> str:
    return f'''# skill: Look up a climate publication by title on World Meteorological Org and extract its date, count, and summary.
# reading: Copy publication date verbatim as shown on the page.
PARAMS = {{"publication_title": "State of the Global Climate 2023"}}
PARAM_HINTS = {{"publication_title": "Full publication title as listed on the homepage"}}

def solve(web, params=PARAMS):
    home = web.get({base_url + '/'!r})
    assert home.status == 200
    target = params["publication_title"].strip().lower()
    matches = [u for t, u in home.links if t.strip().lower() == target]
    assert len(matches) == 1, f"publication not found: {{target}}"
    page = web.get(matches[0])
    assert page.status == 200
    h1 = page.soup.find("h1").get_text(strip=True)
    assert h1.lower() == target
    return {{
        "publication_date": page.select("#pub-date")[0].get_text(strip=True),
        "message_count": int(page.select("#msg-count")[0].get_text(strip=True)),
        "summary": page.select("#summary")[0].get_text(strip=True),
    }}
'''


# ---- Unit tests: worker params, normaliser, candidate retrieval, safety ---------------------------------------


def test_progrun_passes_params_to_parameterised_solve(site_server):
    code = _param_skill_code(site_server.url)
    web = Web(f"open {site_server.url}/")
    run = progrun.run(code, web, timeout_s=10, params={"publication_title": "State of the Global Climate 2024"})
    assert run.error == "" and run.has_value
    assert run.value == {
        "publication_date": "19 March 2025",
        "message_count": 5,
        "summary": "Warmest year 2024",
    }
    assert progrun.typed_in(
        'def solve(web, params):\n    return {"found": False, "searched_name": params["name"]}',
        {"found": False, "searched_name": "Bernie Sanders"},
        "Check if candidate exists.",
        params={"name": "Bernie Sanders"},
    ) == []


def test_normalize_output_dates_lists_wrappers_and_key_map():
    raw = {
        "publication_date": "2024-03-19",
        "authors": "Alice, Bob",
        "lib": "library(lists)",
        "baseline": "above the 1850-1900 baseline",
    }
    out = normalize_output(
        raw,
        key_map={"publication_date": "pub_date", "lib": "library_name"},
        format_rules={
            "pub_date": "date_d_month_yyyy",
            "authors": "list_str",
            "library_name": "bare_name",
            "baseline": "strip_prefix:above the ",
        },
    )
    assert out == {
        "pub_date": "19 March 2024",
        "authors": ["Alice", "Bob"],
        "library_name": "lists",
        "baseline": "1850-1900 baseline",
    }
    assert normalize_output({"d": "19 March 2024"}, format_rules={"d": "date_iso"}) == {"d": "2024-03-19"}
    assert normalize_output({"d": "19 March 2024"}, format_rules={"d": "date_month_yyyy"}) == {"d": "March 2024"}


def test_requested_keys_parses_explicit_key_lists():
    assert requested_keys("Return JSON keys: publication_date, key_message_count, baseline_text.") == [
        "publication_date", "key_message_count", "baseline_text"
    ]
    assert requested_keys("Return JSON with exactly the key answer.") == ["answer"]


def test_skill_store_matches_prose_only_reworded_goal_without_url(tmp_path):
    store = SkillStore(tmp_path)
    pages = [
        Page("https://wmo.int/", "https://wmo.int/", 200, "text/html",
             "<title>State of the Global Climate 2023 | World Meteorological Organization</title><p>ok</p>"),
    ]
    code = "# skill: Read WMO State of the Global Climate publication.\nPARAMS = {'year': 2023}\ndef solve(web, params=PARAMS): return {'publication_date': '19 March 2024'}"
    skill = extract_skill_meta(
        code,
        "On the World Meteorological Organization website (https://wmo.int/), open State of the Global Climate 2023.",
        {"publication_date": "19 March 2024"},
        pages,
        ["wmo.int"],
    )
    store.save_skill(skill)

    # Reworded goal with NO URL in text!
    cands = store.candidates("Use WMO's web page for the State of the Global Climate 2023 publication.", set())
    assert len(cands) == 1
    assert cands[0]["skill_id"] == skill["skill_id"]

    # Unrelated unseen site returns no candidates (zero wasted router calls on cold).
    assert store.candidates("On https://example-unseen.org/ find the latest rocket launch date.", {"example-unseen.org"}) == []


def test_parse_route_decision_enforces_high_confidence_and_no_missing_fields():
    cand = {
        "skill_id": "sk1",
        "has_params": True,
        "params_schema": {"year": "4-digit year (type: int, example: 2023)"},
        "example_params": {"year": 2023},
        "output_keys": ["title"],
    }
    sk, params, _, _, why = parse_route_decision(
        {"decision": "replay", "skill_id": "sk1", "confidence": "medium",
         "params": [{"name": "year", "value_json": "2024"}], "key_map": [], "format_rules": [],
         "missing_fields": [], "reason": "maybe"},
        [cand],
    )
    assert sk is None and "below high" in why

    sk, params, _, _, why = parse_route_decision(
        {"decision": "replay", "skill_id": "sk1", "confidence": "high",
         "params": [{"name": "year", "value_json": "2024"}], "key_map": [], "format_rules": [],
         "missing_fields": ["extra_metric"], "reason": "missing field"},
        [cand],
    )
    assert sk is None and "missing fields" in why

    sk, params, kmap, frules, _ = parse_route_decision(
        {"decision": "replay", "skill_id": "sk1", "confidence": "high",
         "params": [{"name": "year", "value_json": "2024"}],
         "key_map": [{"from_key": "title", "to_key": "headline"}],
         "format_rules": [{"key": "headline", "rule": "verbatim"}],
         "missing_fields": [], "reason": "exact match"},
        [cand],
    )
    assert sk is not None and params == {"year": 2024} and kmap == {"title": "headline"} and frules == {"headline": "verbatim"}


def test_warm_browser_context_reuses_context_and_reloads_live(site_server):
    thread = BrowserThread()
    try:
        web1 = Web(f"open {site_server.url}/spa", browser=thread)
        p1 = web1.get(site_server.url + "/spa", render=True)
        web2 = Web(f"open {site_server.url}/spa", browser=thread)
        p2 = web2.get(site_server.url + "/spa", render=True)
        assert "render-1" in p1.text
        assert "render-2" in p2.text
        assert thread.warm_reuses >= 1
    finally:
        web1.close()
        web2.close()


# ---- End-to-end Pilot tests: cold -> exact, reworded, sibling, fallback, safety -------------------------------


def test_validate_replay_result_rejects_empty_pages_and_missing_keys():
    skill = {
        "output_keys": ["a", "b"],
        "example_params": {"x": "1"},
        "example_answer": {"a": "hello", "b": 2},
    }
    ok_page = Page("https://x.test/", "https://x.test/", 200, "text/html", "<p>hi</p>")
    err_page = Page("https://x.test/", "https://x.test/", 404, "text/html", "not found")
    assert validate_replay_result(skill, {"x": "2"}, {"a": "world", "b": 3}, [err_page], "Return JSON keys: a, b.") != ""
    assert validate_replay_result(skill, {"x": "2"}, {"a": "world"}, [ok_page], "Return JSON keys: a, b.") != ""
    assert validate_replay_result(skill, {"x": "2"}, {"a": None, "b": 3}, [ok_page], "Return JSON keys: a, b.") != ""
    assert validate_replay_result(skill, {"x": "2"}, {"a": "world", "b": 3}, [ok_page], "Return JSON keys: a, b.") == ""


def test_delta_params_and_failure_deprioritization(tmp_path):
    cand = {
        "skill_id": "sk1",
        "has_params": True,
        "params_schema": {"entity": "Entity (type: str)", "year": "Year (type: int)"},
        "example_params": {"entity": "Alpha", "year": 2023},
        "output_keys": ["title"],
    }
    # Delta override of only 'year' preserves 'entity' from example_params
    sk, params, _, _, _ = parse_route_decision(
        {"decision": "replay", "skill_id": "sk1", "confidence": "high",
         "params": [{"name": "year", "value_json": "2024"}],
         "key_map": [], "format_rules": [], "missing_fields": [], "reason": "next year"},
        [cand],
    )
    assert sk is not None and params == {"entity": "Alpha", "year": 2024}

    # Explicit null override for an optional param is permitted (live skill decides whether it's required)
    sk_null, params_null, _, _, _ = parse_route_decision(
        {"decision": "replay", "skill_id": "sk1", "confidence": "high",
         "params": [{"name": "entity", "value_json": "null"}],
         "key_map": [], "format_rules": [], "missing_fields": [], "reason": "optional absent"},
        [cand],
    )
    assert sk_null is not None and params_null == {"entity": None, "year": 2023}

    # Unknown param name is rejected cleanly
    sk_bad, _, _, _, why = parse_route_decision(
        {"decision": "replay", "skill_id": "sk1", "confidence": "high",
         "params": [{"name": "nonexistent", "value_json": "1"}],
         "key_map": [], "format_rules": [], "missing_fields": [], "reason": "bad"},
        [cand],
    )
    assert sk_bad is None and "unknown param" in why

    # Failed skill ranks below healthy skill for the same site
    store = SkillStore(tmp_path)
    s1 = {"skill_id": "s_old", "sites": ["example.org"], "site_aliases": ["example"], "summary": "read item",
          "has_params": True, "program": "def solve(web, p): return {}", "saved_at": 100.0}
    s2 = {"skill_id": "s_new", "sites": ["example.org"], "site_aliases": ["example"], "summary": "read item v2",
          "has_params": True, "program": "def solve(web, p): return {}", "saved_at": 101.0}
    store.save_skill(s1)
    store.save_skill(s2)
    store.mark_skill_failure("s_old")
    ranked = store.candidates("On https://example.org/ read item", {"example.org"})
    assert [c["skill_id"] for c in ranked] == ["s_new", "s_old"]
