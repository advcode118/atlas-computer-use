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


VALUE_SPECS = [
    (
        "python_ftp_3_8.html",
        "Read the directory listing row for Python-3.8.0.tgz and extract its filename, displayed modification date, and exact integer byte size.",
        {"fields": ["filename", "date", "bytes"],
         "field_types": {"filename": "string", "date": "string", "bytes": "integer"}},
        {"filename": "Python-3.8.0.tgz", "date": "14-Oct-2019 16:24", "bytes": 23949883},
    ),
    (
        "haproxy_2_4_src.html",
        "Read the filename, displayed modification date, and displayed size of haproxy-2.4.0.tar.gz in this directory listing.",
        {"fields": ["filename", "date", "size"]},
        {"filename": "haproxy-2.4.0.tar.gz", "date": "14-May-2021 07:39", "size": "3.4M"},
    ),
    (
        "gnupg_libgcrypt.html",
        "Extract the filename, displayed date and displayed size of the libgcrypt-1.10.0.tar.bz2 entry.",
        {"fields": ["filename", "date", "size"]},
        {"filename": "libgcrypt-1.10.0.tar.bz2", "date": "2022-02-01", "size": "3M"},
    ),
    (
        "cairo_releases.html",
        "Extract the filename and displayed date for the cairo-1.16.0.tar.xz directory entry.",
        {"fields": ["filename", "date"]},
        {"filename": "cairo-1.16.0.tar.xz", "date": "2018-10-19 20:26"},
    ),
]

ALL_ROWS_SPECS = [
    (
        "cpan_src_5.html",
        "Extract every file row from the archive index, preserving exact filename, displayed date, and displayed size.",
        {"fields": ["filename", "date", "size"], "min_items": 1},
        3428,
        {"filename": "CA-97.17.sperl", "date": "1997-11-17 08:01", "size": "28K"},
        {"filename": "perl5.005_04.tar.gz.sha256.txt", "date": "2011-06-17 16:14", "size": "64"},
    ),
    (
        "gnupg_gnupg.html",
        "Extract every file row from the directory listing with its exact filename and displayed modification date.",
        {"fields": ["filename", "date"]},
        575,
        {"filename": "GnuPG-FAQ.old.txt", "date": "2012-12-19"},
        {"filename": "gnupg-w32-2.4.7_20241125.tar.xz.sig", "date": "2024-11-25"},
    ),
    (
        "busybox_downloads.html",
        "Extract every file row from the downloads directory in default listing order, preserving exact file names and displayed last-modified text.",
        {"fields": ["file_name", "last_modified"], "min_items": 1, "strict_fields": True},
        288,
        {"file_name": "BusyBox.1", "last_modified": "2009-10-02 09:23"},
        {"file_name": "busybox_with_common_bc.tar.bz2", "last_modified": "2018-12-07 22:57"},
    ),
]


def live_spec(fixture_name, task_text, schema, kind, base):
    return {"task": task_text, "site": base.split("//", 1)[1].rstrip("/"), "start_url": base,
            "id": "det-listing-live-shape", "task_kind": kind, "effect_class": "read_only",
            "output_schema": schema}


def run_listing_payload(spec, payload, base, tmp_path, monkeypatch, timeout=45):
    monkeypatch.setattr(sg, "OUT", tmp_path)
    path = sg.write_file(spec["site"], spec["task"], payload["code"], 1)
    params = dict(payload["params"])
    params["__atlas_allowed_host"] = spec["site"]
    return runtime.run_script(str(path), timeout=timeout, key=spec["site"], params=params,
                              start_url=base, allowed_hosts=[base])


@pytest.mark.parametrize("fixture_name,task_text,schema,expected", VALUE_SPECS)
def test_extract_value_directory_row_specs_run_verbatim(fixture_name, task_text, schema, expected,
                                                        listing_server, tmp_path, monkeypatch):
    raw = (FIXTURES / fixture_name).read_bytes()
    listing_server.handler.body = raw
    html = raw.decode("utf-8", errors="replace")
    base = listing_server.url + "/"
    spec = live_spec(fixture_name, task_text, schema, "extract_value", base)
    payload = det_listing.listing_writer_payload(spec, html, base)
    assert payload is not None
    assert len(payload["params"]) == 1
    assert sg.guard(payload["code"], task_text) is None

    result = run_listing_payload(spec, payload, base, tmp_path, monkeypatch)
    assert result["error"] is None
    assert result["answer"] == expected
    assert len(result.get("evidence") or []) == 1
    quote = result["evidence"][0]["quote"]
    assert expected["filename"] in quote
    assert expected["date"] in quote
    if "size" in expected:
        assert expected["size"] in quote
    if "bytes" in expected:
        assert str(expected["bytes"]) in quote


@pytest.mark.parametrize("fixture_name,task_text,schema,count,first,last", ALL_ROWS_SPECS)
def test_every_file_row_specs_run_in_page_order(fixture_name, task_text, schema, count, first, last,
                                                listing_server, tmp_path, monkeypatch):
    raw = (FIXTURES / fixture_name).read_bytes()
    listing_server.handler.body = raw
    html = raw.decode("utf-8", errors="replace")
    base = listing_server.url + "/"
    spec = live_spec(fixture_name, task_text, schema, "extract_records", base)
    payload = det_listing.listing_writer_payload(spec, html, base)
    assert payload is not None
    assert payload["params"] == {}
    assert sg.guard(payload["code"], task_text) is None

    result = run_listing_payload(spec, payload, base, tmp_path, monkeypatch)
    assert result["error"] is None
    answer = result["answer"]
    assert len(answer) == count
    assert answer[0] == first
    assert answer[-1] == last
    assert all(isinstance(row, dict) for row in answer)

    plan = det_listing.recognize_listing(html, base)
    file_rows = [row for row in plan["rows"] if not row.get("directory")]
    assert len(file_rows) == count
    semantics = {field: det_listing._field_semantic(field) for field in schema["fields"]}
    expected_all = [{field: row[semantics[field]] for field in schema["fields"]} for row in file_rows]
    assert answer == expected_all
    name_field = schema["fields"][0]
    assert not any(row[name_field].endswith("/") for row in answer)
    assert all(row[name_field] != "Name" for row in answer)
    assert len(result.get("evidence") or []) == 0


def test_busybox_truncated_apache_names_are_recovered_from_href():
    html = fixture_html("busybox_downloads.html")
    plan = det_listing.recognize_listing(html, "https://www.busybox.net/downloads/")
    assert plan is not None
    assert "busybox_with_common_bc.tar.bz2" in plan["names"]
    assert "busybox_with_common_..>" not in plan["names"]


def test_extract_value_and_complete_listing_uncertainty_returns_none():
    html = fixture_html("gnupg_libgcrypt.html")
    base = "https://www.gnupg.org/ftp/gcrypt/libgcrypt/"
    spec = live_spec("gnupg_libgcrypt.html", VALUE_SPECS[2][1] + " Also include libgcrypt-1.11.0.tar.bz2.",
                     VALUE_SPECS[2][2], "extract_value", base)
    assert det_listing.listing_writer_payload(spec, html, base) is None

    html = fixture_html("cpan_src_5.html")
    base = "https://www.cpan.org/src/5.0/"
    spec = live_spec("cpan_src_5.html", ALL_ROWS_SPECS[0][1] + " Include perl5.005_04.tar.gz.",
                     ALL_ROWS_SPECS[0][2], "extract_records", base)
    assert det_listing.listing_writer_payload(spec, html, base) is None

    spec = live_spec("cpan_src_5.html", "Extract every file row except the .sig files.",
                     ALL_ROWS_SPECS[0][2], "extract_records", base)
    assert det_listing.listing_writer_payload(spec, html, base) is None

    spec = live_spec("cpan_src_5.html", "Extract every file row whose name contains perl5.",
                     ALL_ROWS_SPECS[0][2], "extract_records", base)
    assert det_listing.listing_writer_payload(spec, html, base) is None


def test_generic_every_row_means_file_rows_and_small_listings_keep_row_evidence(listing_server, tmp_path, monkeypatch):
    raw = (FIXTURES / "haproxy_2_4_src.html").read_bytes()
    listing_server.handler.body = raw
    html = raw.decode("utf-8", errors="replace")
    base = listing_server.url + "/"
    schema = {"fields": ["filename", "date", "size"], "min_items": 1}
    spec = live_spec("haproxy_2_4_src.html",
                     "Extract every row from this directory listing, preserving filename, displayed date, and displayed size.",
                     schema, "extract_records", base)
    payload = det_listing.listing_writer_payload(spec, html, base)
    assert payload is not None

    result = run_listing_payload(spec, payload, base, tmp_path, monkeypatch)
    assert result["error"] is None
    assert len(result["answer"]) == 113
    assert all(not row["filename"].endswith("/") for row in result["answer"])
    assert len(result.get("evidence") or []) == 113


def test_headerless_ftp_table_requires_repeated_strict_shape():
    one_row = """<html><body><table class="ftp">
    <tr><td></td><td><a href="a.tar.bz2">a.tar.bz2</a></td><td><abbr>2024-01-01</abbr></td><td align="right"><abbr>4M</abbr></td></tr>
    </table></body></html>"""
    assert det_listing.recognize_listing(one_row, "https://x/") is None

    malformed = """<html><body><table class="ftp">
    <tr><td>icon</td><td><a href="a.tar.bz2">a.tar.bz2</a></td><td><abbr>2024-01-01</abbr></td><td><abbr>4M</abbr></td></tr>
    <tr><td></td><td><a href="b.tar.bz2">b.tar.bz2</a></td><td><abbr>2024-01-02</abbr></td><td><abbr>5M</abbr></td></tr>
    <tr><td></td><td><a href="c.tar.bz2">c.tar.bz2</a></td><td><abbr>2024-01-03</abbr></td><td><abbr>6M</abbr></td></tr>
    </table></body></html>"""
    assert det_listing.recognize_listing(malformed, "https://x/") is None


def test_deterministic_extract_value_solve_skips_writer_llm(monkeypatch):
    base = "http://127.0.0.1:8123/"
    html = fixture_html("python_ftp_3_8.html")
    task_text, schema, expected = VALUE_SPECS[0][1], VALUE_SPECS[0][2], VALUE_SPECS[0][3]
    spec = live_spec("python_ftp_3_8.html", task_text, schema, "extract_value", base)
    monkeypatch.setenv("ATLAS_DETERMINISTIC_LISTING", "1")
    monkeypatch.setattr(sg, "_live_listing_html", lambda *a, **k: {"html": html, "final_url": base})
    calls = install_solve_fakes(monkeypatch, expected, base)

    out = sg.solve_script(spec, "model", max_writes=2, reuse=False)
    assert out["det_listing"] is True
    assert out["writer_llm_calls"] == 0
    assert calls["write"] == []
    assert calls["verify"]
    assert out["answer"] == expected
