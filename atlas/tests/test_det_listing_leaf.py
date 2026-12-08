"""Offline tests for the opt-in deterministic directory-listing writer."""
from __future__ import annotations

import http.server
import json
import tempfile
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from atlas import det_listing, runtime
from atlas import scriptgen as sg

FIXTURES = Path(__file__).parent / "fixtures" / "listings"

CASES = {
    "gnu_gzip.html": {
        "kind": "table", "columns": {"name": 1, "date": 2, "size": 3},
        "targets": ["gzip-1.2.4.tar.gz", "gzip-1.2.4.shar"],
        "expected": [
            {"filename": "gzip-1.2.4.tar.gz", "date": "1993-08-20 03:00", "size": "215K"},
            {"filename": "gzip-1.2.4.shar", "date": "1993-09-17 03:00", "size": "770K"},
        ],
    },
    "lighttpd_releases.html": {
        "kind": "table", "columns": {"name": 0, "date": 1, "size": 2},
        "targets": ["lighttpd-1.4.40.tar.xz", "lighttpd-1.4.50.tar.xz"],
        "expected": [
            {"filename": "lighttpd-1.4.40.tar.xz", "date": "2016-Jul-16 10:28:53", "size": "606.9K"},
            {"filename": "lighttpd-1.4.50.tar.xz", "date": "2018-Aug-13 04:09:06", "size": "701.6K"},
        ],
    },
    "osgeo_proj.html": {
        "kind": "table", "columns": {"name": 0, "date": 2, "size": 1},
        "targets": ["proj-4.4.0.tar.gz", "proj-4.4.1.tar.gz"],
        "expected": [
            {"filename": "proj-4.4.0.tar.gz", "date": "2007-Mar-29 18:33", "size": "224.9 KiB"},
            {"filename": "proj-4.4.1.tar.gz", "date": "2007-Mar-29 18:33", "size": "225.9 KiB"},
        ],
    },
    "python_ftp_3_12.html": {
        "kind": "pre", "columns": {"name": 0, "date": 1, "size": 2},
        "targets": ["Python-3.12.0.tar.xz", "Python-3.12.0.tgz"],
        "expected": [
            {"filename": "Python-3.12.0.tar.xz", "date": "02-Oct-2023 12:33", "size": "20575020"},
            {"filename": "Python-3.12.0.tgz", "date": "02-Oct-2023 12:33", "size": "27195214"},
        ],
    },
    "redis_releases.html": {
        "kind": "pre", "columns": {"name": 0, "date": 1, "size": 2},
        "targets": ["redis-6.2.0.tar.gz", "redis-7.0.0.tar.gz"],
        "expected": [
            {"filename": "redis-6.2.0.tar.gz", "date": "22-Feb-2021 21:43", "size": "2435539"},
            {"filename": "redis-7.0.0.tar.gz", "date": "27-Apr-2022 13:46", "size": "2943054"},
        ],
    },
    "zlib_fossils.html": {
        "kind": "table", "columns": {"name": 1, "date": 2, "size": 3},
        "targets": ["zlib-1.2.11.tar.gz", "zlib-1.2.8.tar.gz"],
        "expected": [
            {"filename": "zlib-1.2.11.tar.gz", "date": "2017-01-15 10:36", "size": "593K"},
            {"filename": "zlib-1.2.8.tar.gz", "date": "2013-04-28 17:25", "size": "558K"},
        ],
    },
}


def fixture_html(name):
    return (FIXTURES / name).read_text(encoding="utf-8", errors="replace")


def task_for(targets):
    return ("Extract the exact directory rows for " + ", ".join(targets) +
            ", including filename, displayed date, and verbatim displayed size.")


def spec_for(targets, start_url, fields=("filename", "date", "size"), schema_extra=None):
    schema = {"fields": list(fields), "min_items": len(targets), "max_items": len(targets)}
    schema.update(schema_extra or {})
    return {"task": task_for(targets), "site": start_url.split("//", 1)[1].rstrip("/"),
            "start_url": start_url, "id": "det-listing-test", "task_kind": "extract_records",
            "effect_class": "read_only", "output_schema": schema}


@pytest.mark.parametrize("name", sorted(CASES))
def test_recognizes_fixture_and_maps_header_columns(name):
    case = CASES[name]
    plan = det_listing.recognize_listing(fixture_html(name), "https://example.test/")
    assert plan is not None
    assert plan["kind"] == case["kind"]
    for semantic, index in case["columns"].items():
        assert plan["columns"][semantic] == index
    assert len(plan["rows"]) >= len(case["targets"])
    for target in case["targets"]:
        assert target in plan["names"]

    payload = det_listing.listing_writer_payload(
        spec_for(case["targets"], "https://example.test/"), fixture_html(name), "https://example.test/")
    assert payload is not None
    assert list(payload["params"].values()) == case["targets"]
    assert sg.guard(payload["code"], spec_for(case["targets"], "https://example.test/")["task"]) is None


class ListingHandler(http.server.BaseHTTPRequestHandler):
    body = b""

    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path not in ("/", "/index.html"):
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(self.body)))
        self.end_headers()
        self.wfile.write(self.body)


@pytest.fixture
def listing_server():
    class Handler(ListingHandler):
        pass

    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        yield SimpleNamespace(handler=Handler, port=server.server_port,
                              url=f"http://127.0.0.1:{server.server_port}")
        server.shutdown()
        thread.join(timeout=2)


@pytest.mark.parametrize("name", sorted(CASES))
def test_generated_script_runs_against_real_runtime_and_returns_verbatim_values(name, listing_server, tmp_path, monkeypatch):
    case = CASES[name]
    raw = (FIXTURES / name).read_bytes()
    listing_server.handler.body = raw
    html = raw.decode("utf-8", errors="replace")
    base = listing_server.url + "/"
    spec = spec_for(case["targets"], base)
    payload = det_listing.listing_writer_payload(spec, html, base)
    assert payload is not None

    monkeypatch.setattr(sg, "OUT", tmp_path)
    path = sg.write_file(spec["site"], spec["task"], payload["code"], 1)
    params = dict(payload["params"])
    params["__atlas_allowed_host"] = base.split("//", 1)[1].rstrip("/")
    result = runtime.run_script(str(path), timeout=30, key=spec["site"], params=params,
                                start_url=base, allowed_hosts=[base])

    assert result["error"] is None
    assert result["answer"] == case["expected"]
    assert len(result.get("evidence") or []) == len(case["targets"])
    for row, entry in zip(case["expected"], result["evidence"]):
        quote = str(entry.get("quote") or "")
        assert row["filename"] in quote
        assert row["date"] in quote
        assert row["size"] in quote


def test_integer_byte_script_returns_typed_int_with_real_runtime(listing_server, tmp_path, monkeypatch):
    raw = (FIXTURES / "redis_releases.html").read_bytes()
    listing_server.handler.body = raw
    html = raw.decode("utf-8", errors="replace")
    base = listing_server.url + "/"
    target = "redis-6.2.0.tar.gz"
    spec = spec_for([target], base, fields=("filename", "last_modified", "bytes"),
                    schema_extra={"types": {"bytes": "integer"}})
    payload = det_listing.listing_writer_payload(spec, html, base)
    assert payload is not None
    monkeypatch.setattr(sg, "OUT", tmp_path)
    path = sg.write_file(spec["site"], spec["task"], payload["code"], 1)
    params = dict(payload["params"])
    params["__atlas_allowed_host"] = base.split("//", 1)[1].rstrip("/")
    result = runtime.run_script(str(path), timeout=30, key=spec["site"], params=params,
                                start_url=base, allowed_hosts=[base])
    assert result["error"] is None
    assert result["answer"] == [{"filename": target, "last_modified": "22-Feb-2021 21:43", "bytes": 2435539}]
    assert isinstance(result["answer"][0]["bytes"], int)


def test_unrecognised_pages_and_unmappable_fields_return_none():
    html = fixture_html("gnu_gzip.html")
    targets = CASES["gnu_gzip.html"]["targets"]
    assert det_listing.recognize_listing("<html><body><p>ordinary prose</p></body></html>", "https://x/") is None
    assert det_listing.listing_writer_payload(spec_for(targets, "https://x/"), "<html><body>none</body></html>", "https://x/") is None
    assert det_listing.listing_writer_payload(spec_for(targets, "https://x/", fields=("filename", "sha256")), html, "https://x/") is None
    missing = det_listing.listing_writer_payload(spec_for(["gzip-not-named-9.9.tar.gz"], "https://x/"), html, "https://x/")
    assert missing is not None
    assert "raise RuntimeError('missing directory row: ' + target)" in missing["code"]
    too_few = spec_for(targets, "https://x/", schema_extra={"min_items": 3, "max_items": 5})
    assert det_listing.listing_writer_payload(too_few, html, "https://x/") is None
    gz_bytes = spec_for(targets, "https://x/", fields=("filename", "bytes"),
                        schema_extra={"properties": {"bytes": {"type": "integer"}}})
    assert det_listing.listing_writer_payload(gz_bytes, html, "https://x/") is None


def test_simple_td_header_listing_is_recognised():
    html = """<html><head><title>Index of /files</title></head><body><table>
    <tr><td>Name</td><td>Last modified</td><td>Size</td></tr>
    <tr><td><a href="a-1.tar.gz">a-1.tar.gz</a></td><td>01-Jan-2024 00:00</td><td>10K</td></tr>
    <tr><td><a href="a-2.tar.gz">a-2.tar.gz</a></td><td>02-Jan-2024 00:00</td><td>11K</td></tr>
    </table></body></html>"""
    spec = spec_for(["a-1.tar.gz"], "https://x/")
    payload = det_listing.listing_writer_payload(spec, html, "https://x/")
    assert payload is not None
    assert payload["params"] == {"target_1": "a-1.tar.gz"}


def test_unambiguous_versions_resolve_to_exact_archive_names():
    html = fixture_html("redis_releases.html")
    spec = spec_for([], "https://x/", fields=("filename", "date", "bytes"),
                    schema_extra={"min_items": 2, "max_items": 2, "types": {"bytes": "integer"}})
    spec["task"] = "Extract rows for versions 6.2.0 and 7.0.0 with filename, date, and bytes."
    payload = det_listing.listing_writer_payload(spec, html, "https://x/")
    assert payload is not None
    assert list(payload["params"].values()) == ["redis-6.2.0.tar.gz", "redis-7.0.0.tar.gz"]

    lighttpd = fixture_html("lighttpd_releases.html")
    spec["output_schema"] = {"fields": ["filename", "date", "size"], "min_items": 2, "max_items": 2}
    spec["task"] = "Extract rows for versions 1.4.40 and 1.4.50 with filename, date, and size."
    assert det_listing.listing_writer_payload(spec, lighttpd, "https://x/") is None  # multiple archive types: uncertain
    spec["task"] = "Extract rows for .tar.xz versions 1.4.40 and 1.4.50 with filename, date, and size."
    payload = det_listing.listing_writer_payload(spec, lighttpd, "https://x/")
    assert payload is not None
    assert list(payload["params"].values()) == ["lighttpd-1.4.40.tar.xz", "lighttpd-1.4.50.tar.xz"]


def test_uncertain_task_shapes_return_none():
    html = fixture_html("redis_releases.html")
    targets = CASES["redis_releases.html"]["targets"]
    spec = spec_for(targets, "https://x/")
    spec["task"] += " Exclude rc versions and sort alphabetically."
    assert det_listing.listing_writer_payload(spec, html, "https://x/") is None


def test_integer_byte_size_is_supported_for_plain_fixed_width_pre_listings():
    html = fixture_html("redis_releases.html")
    targets = CASES["redis_releases.html"]["targets"]
    spec = spec_for(targets, "https://x/", fields=("filename", "last_modified", "bytes"),
                    schema_extra={"properties": {"bytes": {"type": "integer"}}})
    payload = det_listing.listing_writer_payload(spec, html, "https://x/")
    assert payload is not None
    assert "integer_fields" in payload["code"]
    assert "int(digits)" in payload["code"]


def llm_payload(payload):
    return {"json": payload, "text": json.dumps(payload), "usd": 0.0, "latency_s": 0.0}


def run_res(answer, base):
    return {"answer": answer, "final_url": base, "final_text": json.dumps(answer),
            "full_text": json.dumps(answer), "final_title": "Index", "final_links": [],
            "requests": [], "console_errors": [], "evidence": [], "downloads": [], "run_s": 0.01}


def install_solve_fakes(monkeypatch, answer, base):
    calls = {"write": [], "verify": []}

    def fake_llm(model, system, user, **kw):
        if system == sg.WRITER:
            calls["write"].append(user)
            return llm_payload({"shape": "writer fallback", "params": {},
                                "code": "def run(page, params):\n    return []"})
        if system == sg.VERIFIER:
            calls["verify"].append(user)
            return llm_payload({"verdict": "pass", "answer_span": "", "reason": "grounded"})
        raise AssertionError("unexpected llm prompt")

    monkeypatch.setattr(sg.llm, "call", fake_llm)
    monkeypatch.setattr(sg, "OUT", Path(tempfile.mkdtemp()))
    monkeypatch.setattr(sg, "run_script", lambda path, **kw: run_res(answer, base))
    monkeypatch.setattr(sg.store, "get", lambda site: {"site": site, "base_url": base, "version": 1,
                                                       "templates": [], "pages": [], "links": [],
                                                       "connectors": [], "site_actions": []})
    monkeypatch.setattr(sg, "map_context", lambda *a, **k: "map context")
    monkeypatch.setattr(sg.store, "save_shape", lambda *a, **k: "shape-key")
    monkeypatch.setattr(sg.store, "index_task", lambda *a, **k: True)
    return calls


def test_deterministic_solve_skips_writer_llm_and_marks_output(monkeypatch):
    name = "redis_releases.html"
    case = CASES[name]
    base = "http://127.0.0.1:8123/"
    html = fixture_html(name)
    spec = spec_for(case["targets"], base)
    monkeypatch.setenv("ATLAS_DETERMINISTIC_LISTING", "1")
    monkeypatch.setattr(sg, "_live_listing_html", lambda *a, **k: {"html": html, "final_url": base})
    calls = install_solve_fakes(monkeypatch, case["expected"], base)

    out = sg.solve_script(spec, "model", max_writes=2, reuse=False)
    assert out["det_listing"] is True
    assert out["writer_llm_calls"] == 0
    assert calls["write"] == []
    assert calls["verify"]
    assert out["answer"] == case["expected"]


def test_flag_off_path_is_unchanged_and_never_previews(monkeypatch):
    name = "redis_releases.html"
    case = CASES[name]
    base = "http://127.0.0.1:8123/"
    spec = spec_for(case["targets"], base)
    monkeypatch.delenv("ATLAS_DETERMINISTIC_LISTING", raising=False)

    def forbidden_preview(*a, **k):
        raise AssertionError("deterministic preview must be gated")

    monkeypatch.setattr(sg, "_live_listing_html", forbidden_preview)
    calls = install_solve_fakes(monkeypatch, case["expected"], base)
    out = sg.solve_script(spec, "model", max_writes=1, reuse=False)
    assert "det_listing" not in out
    assert "writer_llm_calls" not in out
    assert len(calls["write"]) == 1


def test_failed_deterministic_attempt_falls_back_to_writer(monkeypatch):
    name = "redis_releases.html"
    case = CASES[name]
    base = "http://127.0.0.1:8123/"
    html = fixture_html(name)
    spec = spec_for(case["targets"], base)
    monkeypatch.setenv("ATLAS_DETERMINISTIC_LISTING", "1")
    monkeypatch.setattr(sg, "_live_listing_html", lambda *a, **k: {"html": html, "final_url": base})
    calls = install_solve_fakes(monkeypatch, case["expected"], base)

    results = [run_res([], base), run_res(case["expected"], base)]
    runs = []

    def fake_run_script(path, **kw):
        runs.append(kw)
        return results[len(runs) - 1]

    monkeypatch.setattr(sg, "run_script", fake_run_script)
    out = sg.solve_script(spec, "model", max_writes=1, reuse=False)
    assert len(runs) == 2
    assert len(calls["write"]) == 1
    assert out["writer_llm_calls"] == 1
    assert out["det_listing_attempted"] is True
    assert "det_listing" not in out


def test_deterministic_solve_end_to_end_uses_real_runtime(monkeypatch, listing_server, tmp_path):
    name = "redis_releases.html"
    case = CASES[name]
    raw = (FIXTURES / name).read_bytes()
    listing_server.handler.body = raw
    base = listing_server.url + "/"
    html = raw.decode("utf-8", errors="replace")
    spec = spec_for(case["targets"], base)
    monkeypatch.setenv("ATLAS_DETERMINISTIC_LISTING", "1")
    monkeypatch.setattr(sg, "_live_listing_html", lambda *a, **k: {"html": html, "final_url": base})
    calls = {"write": [], "verify": []}

    def fake_llm(model, system, user, **kw):
        if system == sg.WRITER:
            calls["write"].append(user)
            return llm_payload({"shape": "must not be used", "params": {},
                                "code": "def run(page, params):\n    return []"})
        if system == sg.VERIFIER:
            calls["verify"].append(user)
            return llm_payload({"verdict": "pass", "answer_span": "", "reason": "grounded"})
        raise AssertionError("unexpected llm prompt")

    monkeypatch.setattr(sg.llm, "call", fake_llm)
    monkeypatch.setattr(sg, "OUT", tmp_path)
    monkeypatch.setattr(sg.store, "get", lambda site: {"site": site, "base_url": base, "version": 1,
                                                       "templates": [], "pages": [], "links": [],
                                                       "connectors": [], "site_actions": []})
    monkeypatch.setattr(sg, "map_context", lambda *a, **k: "map context")
    monkeypatch.setattr(sg.store, "save_shape", lambda *a, **k: "shape-key")
    monkeypatch.setattr(sg.store, "index_task", lambda *a, **k: True)

    out = sg.solve_script(spec, "model", max_writes=1, reuse=False)
    assert out["answer"] == case["expected"]
    assert out["det_listing"] is True
    assert out["writer_llm_calls"] == 0
    assert calls["write"] == []
    assert calls["verify"]
    assert len((out.get("last_run") or {}).get("evidence") or []) == len(case["targets"])
