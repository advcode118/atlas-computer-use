"""Regression tests for large-page verifier excerpts, text start-page previews and warm timeout retries."""
import sys
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from atlas import scriptgen as sg  # noqa: E402
from atlas import siteprobe, store  # noqa: E402

_REAL_SITE_PROBE = siteprobe.probe


def _openssl_manpage_and_answers():
    names = (["asn1parse", "ca", "ciphers", "cms"]
             + [f"cmd{i:02d}" for i in range(4, 42)] + ["cmp", "x509", "verify"])
    answers = [{"command": name, "description": f"{name} command description row {i}"}
               for i, name in enumerate(names)]
    assert len(answers) == 45
    sentence = "The ca text can call case-sensitive calculations; "
    filler = "ordinary prose with neutral terms. "
    repeated = (sentence + filler * 22)[:760] * 6
    marker = "UNBOUNDED_SUBSTRING_CONTEXT can call case UNBOUNDED_END "
    description = repeated[:1800] + marker + repeated[1800:]
    assert description.count("ca") == 33
    prefix = "OPENSSL(1SSL) OpenSSL\n\nDESCRIPTION\n\n" + description + "\n"
    prefix += "ordinary filler text without command rows. " * 200
    if len(prefix) < 35000:
        prefix += "x" * (35000 - len(prefix))
    assert len(prefix) == 35000
    rows = ["STANDARD COMMANDS", ""]
    rows.extend(f"{row['command']} - {row['description']}" for row in answers)
    doc = prefix + "\n".join(rows) + "\n\n" + ("trailing unrelated text. " * 1800)
    assert len(doc) >= 60000
    assert doc.index("STANDARD COMMANDS") == 35000
    return doc, answers


def test_focused_verify_excerpt_openssl_large_records_start_middle_end():
    doc, answers = _openssl_manpage_and_answers()
    excerpt = sg._focused_verify_excerpt(
        doc, answers,
        {"task": "Extract every command record from the 'Standard Commands' section of the OpenSSL man page"})
    assert len(excerpt) <= 12000
    assert "STANDARD COMMANDS" in excerpt
    assert answers[0]["command"] == "asn1parse"
    row_indices = sg._focused_record_row_indices(len(answers))
    assert row_indices == [0, 1, 2, 21, 22, 42, 43, 44]
    for index in row_indices:
        row = answers[index]
        assert row["command"] in excerpt, (index, row["command"])
    assert "ca - ca command description row 1" in excerpt
    assert "cmp - cmp command description row 42" in excerpt


def test_focused_verify_excerpt_tiny_word_is_never_substring_matched():
    doc, answers = _openssl_manpage_and_answers()
    excerpt = sg._focused_verify_excerpt(doc, answers, {"task": "Read the Standard Commands rows"}, max_chars=12000)
    assert "UNBOUNDED_SUBSTRING_CONTEXT can call case" in doc[1500:4000]
    assert "UNBOUNDED_SUBSTRING_CONTEXT" not in excerpt
    assert len(excerpt) <= 18000
    assert "ca - ca command description row 1" in excerpt


def test_focused_verify_excerpt_includes_every_small_record_even_late_row():
    rows = [
        {"filename": "proj-6.0.0.tar.gz", "modified": "2018-12-30 15:13", "size": "110"},
        {"filename": "proj-7.0.0.tar.gz", "modified": "2019-01-30 15:13", "size": "120"},
        {"filename": "proj-8.0.0.tar.gz", "modified": "2020-01-30 15:13", "size": "130"},
        {"filename": "proj-9.0.0.tar.gz", "modified": "2021-01-30 15:13", "size": "140"},
    ]

    def pad(text, position):
        n = 0
        while len(text) < position:
            remaining = position - len(text)
            line = f"ordinary filler directory row {n:04d} neutral\n"
            n += 1
            text += line if len(line) <= remaining else line[:remaining - 1] + "\n"
        return text

    text = "Name Last modified Size\nParent Directory\n"
    positions = [1000, 8000, 15000, 22000]
    for position, row in zip(positions, rows):
        text = pad(text, position)
        text += f"{row['filename']} {row['modified']} {row['size']}\n"
    assert [text.index(row["filename"]) for row in rows] == positions
    while len(text) < 25000:
        text += "trailing ordinary filler row neutral\n"
    assert len(text) >= 25000

    for answer in (rows, {"files": rows}):
        excerpt = sg._focused_verify_excerpt(text, answer, {"task": "Extract the four release files"}, max_chars=8000)
        assert len(excerpt) <= 8000
        for row in rows:
            assert row["filename"] in excerpt
            assert row["modified"] in excerpt


def _static_probe(monkeypatch, content_type, body, final_url=None):
    def probe(url, timeout=10.0, include_body=False, allowed_hosts=None):
        if url.endswith("/robots.txt"):
            return {"status": 404, "verdict": "ok", "body_text": ""}
        return {"status": 200, "verdict": "ok", "body_text": body, "content_type": content_type,
                "final_url": final_url or url}

    monkeypatch.setattr(siteprobe, "probe", probe)


def test_live_start_page_digest_xhtml_and_structure_block(monkeypatch):
    html = """<?xml version="1.0" encoding="UTF-8"?>
    <html xmlns="http://www.w3.org/1999/xhtml"><head><title>Service registry</title></head>
    <body><h1>Service names</h1><table><tr><th>Service</th><th>Port</th></tr>
    <tr><td>domain</td><td>53</td></tr></table><p>Registry columns are visible.</p></body></html>"""
    _static_probe(monkeypatch, "application/xhtml+xml", html)
    digest = sg._live_start_page_digest("https://iana.test/assignments", site="iana.test",
                                        allowed_hosts=["iana.test"])
    assert digest["title"] == "Service registry"
    assert digest["headings"] == ["Service names"]
    assert digest["tables"][0]["headers"] == ["Service", "Port"]
    block = sg._start_page_structure_block(digest, "Which port belongs to domain?")
    assert "Service registry" in block and '"[0] Service", "[1] Port"' in block


def test_live_start_page_digest_plain_text_blocks_txt_structure(monkeypatch):
    body = ("# Blocks.txt\n# Unicode data file; semicolon separated\n\n"
            "0000..007F; Basic Latin\n0080..00FF; Latin-1 Supplement\n"
            "0100..017F; Latin Extended-A\n0180..024F; Latin Extended-B\n")
    _static_probe(monkeypatch, "text/plain; charset=utf-8", body)
    digest = sg._live_start_page_digest("https://unicode-preview.test/Public/Blocks.txt",
                                        site="unicode-preview.test", allowed_hosts=["unicode-preview.test"])
    assert digest["content_type"] == "text/plain"
    assert digest["total_lines"] == 7
    assert digest["total_chars"] == len(body)
    assert digest["comment_prefix"] == "#"
    assert digest["delimiter"] == ";" and digest["column_count"] == 2
    assert digest["comment_lines"][0]["text"] == "# Blocks.txt"
    assert digest["content_lines"][0]["text"] == "0000..007F; Basic Latin"
    block = sg._start_page_structure_block(digest, "Read the Unicode block ranges")
    assert 'content type: text/plain' in block
    assert 'probable delimiter: ";"; columns: 2' in block
    assert "L4: 0000..007F; Basic Latin" in block
    assert len(block) <= 2500


@pytest.mark.parametrize(
    ("content_type", "body", "expected"),
    [
        ("text/csv", "name,version\nalpha,1.0\nbeta,2.0\n", {"delimiter": ",", "column_count": 2}),
        ("application/json", '{"items": [{"name": "alpha", "version": "1.0"}], "count": 1}',
         {"json_root": "object"}),
    ],
)
def test_live_start_page_digest_text_csv_and_json_direct_body_fallback(monkeypatch, content_type, body, expected):
    _static_probe(monkeypatch, content_type, "")
    direct_calls = []

    def direct(url, timeout, allowed_hosts=None):
        direct_calls.append((url, allowed_hosts))
        return {"status": 200, "body_text": body, "content_type": content_type, "final_url": url}

    monkeypatch.setattr(sg, "_direct_text_body_probe", direct)
    digest = sg._live_start_page_digest("https://data-preview.org/download", site="data-preview.org")
    assert direct_calls and direct_calls[0][1] == ("data-preview.org", "www.data-preview.org")
    assert digest["content_type"] == content_type
    for key, value in expected.items():
        assert digest[key] == value
    if content_type == "application/json":
        assert digest["json_keys"] == ["items", "count"]
        assert "delimiter" not in digest
    block = sg._start_page_structure_block(digest, "Inspect the data format")
    assert "content type:" in block and len(block) <= 2500


def test_live_start_page_digest_application_xml_with_html_markup(monkeypatch):
    body = """<?xml version="1.0"?><html><head><title>XML registry</title></head>
    <body><table><tr><th>Name</th></tr><tr><td>alpha</td></tr></table></body></html>"""
    _static_probe(monkeypatch, "application/xml", "")
    monkeypatch.setattr(sg, "_direct_text_body_probe", lambda *a, **k: {
        "status": 200, "body_text": body, "content_type": "application/xml", "final_url": "https://xml.test/registry"})
    digest = sg._live_start_page_digest("https://xml.test/registry", site="xml.test", allowed_hosts=["xml.test"])
    assert digest["title"] == "XML registry"
    assert digest["tables"][0]["sample_rows"] == [["alpha"]]


def test_text_page_digest_clips_long_lines_and_preview_to_2500_chars():
    body = "# " + ("comment-" * 800) + "\n" + ("value;" * 900) + "\nshort;row\n"
    digest = sg._text_page_digest(body, "text/csv")
    assert digest["comment_prefix"] == "#"
    assert len(digest["text_preview"]) <= 2500
    assert len(digest["comment_lines"][0]["text"]) < 220
    assert len(digest["content_lines"][0]["text"]) < 220
    assert len(sg._start_page_structure_block(digest, "inspect rows")) <= 2500


def test_direct_text_body_probe_is_bounded_decoded_and_host_scoped(monkeypatch):
    monkeypatch.setattr(siteprobe, "PROBE_BODY_MAX_CHARS", 100)
    payload = b'{"items":["' + (b"alpha-beta" * 40) + b'"]}'
    streamed = []

    class StreamResponse:
        status_code = 200
        headers = {"content-type": "application/json; charset=utf-8"}
        encoding = "utf-8"
        url = "https://data-direct.test/feed.json"

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def iter_bytes(self):
            yield payload[:60]
            yield payload[60:]

    class StreamClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def stream(self, method, url):
            streamed.append((method, url))
            return StreamResponse()

    monkeypatch.setattr(httpx, "Client", StreamClient)
    assert sg._direct_text_body_probe("https://evil.example/feed.json", 1.0,
                                      allowed_hosts=("data-direct.test",)) == {}
    assert streamed == []
    got = sg._direct_text_body_probe("https://data-direct.test/feed.json", 1.0,
                                     allowed_hosts=("data-direct.test",))
    assert streamed == [("GET", "https://data-direct.test/feed.json")]
    assert got["status"] == 200 and len(got["body_text"]) <= 100
    assert got["content_type"] == "application/json"


class _ProbeResponse:
    def __init__(self, status_code, text="", headers=None):
        self.status_code = status_code
        self.text = text
        self.headers = headers or {}


def _install_redirect_client(monkeypatch, responses):
    requests = []

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, url):
            requests.append(url)
            return responses(url)

    monkeypatch.setattr(httpx, "Client", FakeClient)
    return requests


def test_live_start_page_digest_allows_www_apex_redirect_twin_but_not_arbitrary_hosts(monkeypatch):
    assert sg._www_twin_host_envelope(["unicode.org"]) == ("unicode.org", "www.unicode.org")
    assert sg._www_twin_host_envelope(["www.unicode.org"]) == ("unicode.org", "www.unicode.org")
    assert sg._www_twin_host_envelope(["unicode.org:8443"]) == ("unicode.org:8443", "www.unicode.org:8443")
    assert sg._www_twin_host_envelope(["*.unicode.org"]) == ("*.unicode.org",)
    # IP literals, local names, and special-use TLDs must never receive a www. twin.
    assert sg._www_twin_host_envelope(["127.0.0.1"]) == ("127.0.0.1",)
    assert sg._www_twin_host_envelope(["printer.local"]) == ("printer.local",)
    assert sg._www_twin_host_envelope(["unicode.test"]) == ("unicode.test",)
    body = "# Blocks.txt\n0000..007F; Basic Latin\n0080..00FF; Latin-1 Supplement\n"

    def ok_responses(url):
        if url.endswith("/robots.txt"):
            return _ProbeResponse(404, "")
        if url == "https://unicode-twin.org/Blocks.txt":
            return _ProbeResponse(301, "", {"location": "https://www.unicode-twin.org/Blocks.txt"})
        if url == "https://www.unicode-twin.org/Blocks.txt":
            return _ProbeResponse(200, body, {"content-type": "text/plain"})
        raise AssertionError(f"unexpected fetch {url}")

    monkeypatch.setattr(siteprobe, "probe", _REAL_SITE_PROBE)
    requests = _install_redirect_client(monkeypatch, ok_responses)
    # Site-derived preview (no explicit operator cap) allows public apex <-> www. redirect twin.
    digest = sg._live_start_page_digest("https://unicode-twin.org/Blocks.txt", site="unicode-twin.org")
    assert digest["content_type"] == "text/plain"
    assert digest["content_lines"][0]["text"] == "0000..007F; Basic Latin"
    assert "https://www.unicode-twin.org/Blocks.txt" in requests

    # Explicit operator allowed_hosts cap stays exact and blocks redirecting to the unlisted twin.
    requests_cap = _install_redirect_client(monkeypatch, ok_responses)
    assert sg._live_start_page_digest(
        "https://unicode-twin.org/Blocks.txt", site="unicode-twin.org", allowed_hosts=["unicode-twin.org"]
    ) is None
    assert "https://www.unicode-twin.org/Blocks.txt" not in requests_cap

    def evil_responses(url):
        if url.endswith("/robots.txt"):
            return _ProbeResponse(404, "")
        if url == "https://safe-twin.org/Blocks.txt":
            return _ProbeResponse(301, "", {"location": "https://evil-example.invalid/Blocks.txt"})
        if url == "https://evil-example.invalid/Blocks.txt":
            return _ProbeResponse(200, body, {"content-type": "text/plain"})
        raise AssertionError(f"unexpected fetch {url}")

    requests = _install_redirect_client(monkeypatch, evil_responses)
    assert sg._live_start_page_digest("https://safe-twin.org/Blocks.txt", site="safe-twin.org",
                                      allowed_hosts=["safe-twin.org"]) is None
    assert "https://evil-example.invalid/Blocks.txt" not in requests


def test_live_start_page_digest_skips_attachment_content_disposition(monkeypatch):
    monkeypatch.setattr(sg, "_robots_allows_preview", lambda *a, **k: True)
    monkeypatch.setattr(sg, "_preview_probe", lambda *a, **k: {
        "verdict": "ok", "status": 200, "body_text": "", "content_type": "text/csv",
        "content_disposition": 'attachment; filename="export.csv"',
        "final_url": "https://data-preview.org/export.csv",
    })
    direct_called = []
    monkeypatch.setattr(sg, "_direct_text_body_probe", lambda *a, **k: direct_called.append(a) or {})
    assert sg._live_start_page_digest(
        "https://data-preview.org/export.csv", site="data-preview.org", allowed_hosts=["data-preview.org"]
    ) is None
    assert not direct_called


def test_verify_max_output_is_scalar_500_and_structured_900(monkeypatch):
    seen = []

    def fake_call(model, system, user, **kw):
        seen.append(kw)
        return {"json": {"verdict": "pass", "answer_span": "42"}, "text": "{}", "usd": 0, "latency_s": 0}

    monkeypatch.setattr(sg.llm, "call", fake_call)
    base = {"error": None, "final_url": "https://x.test/", "final_title": "Answer",
            "final_text": "The answer is 42", "full_text": "", "final_links": [], "requests": []}
    for answer, expected in (("42", 500), ({"value": "42"}, 900), ([{"value": "42"}], 900)):
        seen.clear()
        sg._verify({"task": "read 42", "id": "v"}, {**base, "answer": answer}, "model",
                   lambda *a: None, {"errors": []}, "test")
        assert seen[0]["max_out"] == expected


def test_transient_timeout_classifier_is_precise():
    assert sg._transient_playwright_timeout_error("TimeoutError: Timeout 5000ms exceeded.")
    assert sg._transient_playwright_timeout_error("playwright._impl._errors.TimeoutError: Timeout 5000ms exceeded.")
    assert sg._transient_playwright_timeout_error("PlaywrightTimeoutError: waiting for response timed out")
    assert not sg._transient_playwright_timeout_error("Error: Timeout 5000ms exceeded.")
    assert not sg._transient_playwright_timeout_error("TimeoutError: INFRA_BROWSER_CRASH while waiting")
    assert not sg._transient_playwright_timeout_error("TimeoutError: POLICY_BLOCKED while waiting")
    assert not sg._transient_playwright_timeout_error("SyntaxError: invalid syntax")
    assert not sg._transient_playwright_timeout_error("GuardError: unsafe script")


def _run_result(start, answer="42", error=None, method="GET"):
    text = "The answer is 42" if not error else ""
    return {"answer": answer if not error else None, "error": error, "final_url": start,
            "final_title": "Answer", "final_text": text, "full_text": text, "final_links": [],
            "requests": [{"method": method, "url": start, "resource_type": "document"}],
            "evidence": [], "downloads": [], "run_s": 0.01}


def _exact_replay_world(monkeypatch, tmp_path):
    monkeypatch.setenv("ATLAS_HTTP", "0")
    monkeypatch.setenv("ATLAS_PATCH", "0")
    monkeypatch.setenv("ATLAS_INTENT", "0")
    monkeypatch.setattr(sg, "OUT", tmp_path / "generated")
    site = "timeout-replay.test"
    start = "https://timeout-replay.test/"
    script = tmp_path / "cached.py"
    script.write_text("def run(page, params):\n    return '42'\n", encoding="utf-8")
    sig = {**sg.answer_sig("42"), "_final_url": start, "_start_url": start, "_url_slot_map": {}}
    ix = {"key": "shapekey", "shape": "read answer", "slots": {}, "fixed": {}, "params": {},
          "path": str(script), "answer_sig": sig, "template": None, "shape_code_sha": "sha",
          "shape_map_version": 1}
    monkeypatch.setattr(store, "get", lambda s, version=None: {
        "site": s, "base_url": start, "version": 1, "templates": [], "pages": [], "links": [],
        "connectors": [], "site_actions": []})
    monkeypatch.setattr(store, "indexed_task", lambda *a, **k: ix)
    monkeypatch.setattr(store, "shapes_for", lambda *a, **k: [])
    monkeypatch.setattr(store, "shape_used", lambda *a, **k: None)
    monkeypatch.setattr(store, "get_verified_param_binding", lambda *a, **k: None)

    def forbidden_llm(*args, **kwargs):
        raise AssertionError("exact replay must not call the model")

    monkeypatch.setattr(sg.llm, "call", forbidden_llm)
    return site, start


def test_exact_replay_retries_transient_timeout_once_without_llm(monkeypatch, tmp_path):
    site, start = _exact_replay_world(monkeypatch, tmp_path)
    calls = []

    def fake_execute(path, **kwargs):
        calls.append((path, kwargs))
        if len(calls) == 1:
            return _run_result(start, error="TimeoutError: Timeout 5000ms exceeded.")
        return _run_result(start)

    monkeypatch.setattr(sg, "execute", fake_execute)
    task = {"id": "exact", "site": site, "start_url": start, "task": "Read the answer",
            "task_kind": "extract_value", "effect_class": "read_only"}
    out = sg.solve_script(task, "model", max_writes=0, reuse=True, legacy=False)
    assert len(calls) == 2
    assert out["verified"] is True and out["reuse"] == "exact"
    assert out["answer"] == "42" and out["llm_calls"] == 0
    assert out["transient_timeout_retries"] == 1


@pytest.mark.parametrize(
    ("error", "method", "write_flag"),
    [
        ("RuntimeError: table structure changed", "GET", False),
        ("TimeoutError: locator.click: overlay intercepts the button", "GET", False),
        ("TimeoutError: POLICY_BLOCKED while waiting", "GET", False),
        ("TimeoutError: Timeout 5000ms exceeded.", "POST", False),
        ("TimeoutError: Timeout 5000ms exceeded.", "GET", True),
    ],
)
def test_exact_replay_never_retries_non_timeout_or_write_observed(monkeypatch, tmp_path, error, method, write_flag):
    site, start = _exact_replay_world(monkeypatch, tmp_path)
    calls = []

    def fake_execute(path, **kwargs):
        calls.append((path, kwargs))
        res = _run_result(start, error=error, method=method)
        if write_flag:
            res["write_observed"] = True
        return res

    monkeypatch.setattr(sg, "execute", fake_execute)
    task = {"id": "exact-no-retry", "site": site, "start_url": start, "task": "Read the answer",
            "task_kind": "extract_value", "effect_class": "read_only"}
    out = sg.solve_script(task, "model", max_writes=0, reuse=True, legacy=False)
    assert len(calls) == 1
    assert out.get("transient_timeout_retries") is None
    assert out["verified"] is False


def test_mutating_task_never_replays_or_retries_cached_script(monkeypatch, tmp_path):
    site, start = _exact_replay_world(monkeypatch, tmp_path)
    calls = []
    monkeypatch.setattr(sg, "execute", lambda path, **kwargs: calls.append((path, kwargs)) or _run_result(start))
    task = {"id": "mutating-no-replay", "site": site, "start_url": start, "task": "Submit the form",
            "task_kind": "mutate", "effect_class": "session_write"}
    out = sg.solve_script(task, "model", max_writes=0, reuse=True, legacy=False)
    assert calls == []
    assert out.get("transient_timeout_retries") is None


@pytest.mark.parametrize("extra_fields", [
    {"mutations": [{"kind": "cookie_change", "names": ["cart_id"]}]},
    {"mutations": [{"kind": "cookie_change", "names": ["__cf_bm"], "carries_slot": True, "slot_names": ["__cf_bm"]}]},
    {"mutations": [{"kind": "storage_change", "keys": ["draft"]}]},
    # Top-level mutation after a worker restart populates attempts[] must still block retry!
    {"attempts": [{"requests": [["GET", "https://timeout-replay.test/", True, False]]}],
     "mutations": [{"kind": "storage_change", "keys": ["draft"]}]},
    {"requests": [{"malformed": True}]},
])
def test_exact_replay_timeout_never_retries_when_mutations_or_malformed_requests_occurred(
    monkeypatch, tmp_path, extra_fields
):
    site, start = _exact_replay_world(monkeypatch, tmp_path)
    calls = []

    def fake_execute(path, **kwargs):
        calls.append((path, kwargs))
        return {**_run_result(start, answer=None, error="TimeoutError: Timeout 15000ms exceeded."), **extra_fields}

    monkeypatch.setattr(sg, "execute", fake_execute)
    task = {"id": "exact-mutation-no-retry", "site": site, "start_url": start, "task": "Read the answer",
            "task_kind": "extract_value", "effect_class": "read_only"}
    out = sg.solve_script(task, "model", max_writes=0, reuse=True, legacy=False)
    assert len(calls) == 1
    assert out.get("transient_timeout_retries") is None
    assert out.get("audit_hard_stop")
    assert out["verified"] is False


def test_mutation_bearing_timeout_is_terminal_even_when_patch_and_writes_are_enabled(monkeypatch, tmp_path):
    site, start = _exact_replay_world(monkeypatch, tmp_path)
    monkeypatch.setenv("ATLAS_PATCH", "1")
    calls = []
    llm_calls = []

    def fake_execute(path, **kwargs):
        calls.append((path, kwargs))
        return {
            **_run_result(start, answer=None, error="TimeoutError: Timeout 15000ms exceeded."),
            "mutations": [{"kind": "storage_change", "keys": ["draft"]}],
        }

    monkeypatch.setattr(sg, "execute", fake_execute)
    monkeypatch.setattr(sg.llm, "call", lambda *a, **k: llm_calls.append(a) or {"text": "", "usd": 0.0})
    task = {"id": "exact-mutation-terminal", "site": site, "start_url": start, "task": "Read the answer",
            "task_kind": "extract_value", "effect_class": "read_only"}
    out = sg.solve_script(task, "model", max_writes=1, reuse=True, legacy=False)
    assert len(calls) == 1
    assert llm_calls == []
    assert out.get("audit_hard_stop")
    assert out["verified"] is False


def test_mutation_on_retry_timeout_is_terminal_and_never_reaches_repair(monkeypatch, tmp_path):
    site, start = _exact_replay_world(monkeypatch, tmp_path)
    monkeypatch.setenv("ATLAS_PATCH", "1")
    calls = []
    llm_calls = []

    def fake_execute(path, **kwargs):
        calls.append((path, kwargs))
        if len(calls) == 1:
            return _run_result(start, answer=None, error="TimeoutError: Timeout 15000ms exceeded.")
        return {
            **_run_result(start, answer=None, error="TimeoutError: Timeout 15000ms exceeded."),
            "mutations": [{"kind": "storage_change", "keys": ["draft"]}],
        }

    monkeypatch.setattr(sg, "execute", fake_execute)
    monkeypatch.setattr(sg.llm, "call", lambda *a, **k: llm_calls.append(a) or {"text": "", "usd": 0.0})
    task = {"id": "exact-retry-mutation-terminal", "site": site, "start_url": start, "task": "Read the answer",
            "task_kind": "extract_value", "effect_class": "read_only"}
    out = sg.solve_script(task, "model", max_writes=1, reuse=True, legacy=False)
    assert len(calls) == 2
    assert llm_calls == []
    assert out.get("audit_hard_stop")
    assert out["verified"] is False


def _verified_params_world(monkeypatch, tmp_path):
    monkeypatch.setenv("ATLAS_HTTP", "0")
    monkeypatch.setenv("ATLAS_PATCH", "0")
    monkeypatch.setenv("ATLAS_INTENT", "0")
    monkeypatch.setattr(sg, "OUT", tmp_path / "generated")
    monkeypatch.setattr(store, "DB", tmp_path / "store.db")
    monkeypatch.setattr(store, "DB_URL", None)
    site = "verified-timeout.test"
    start = "https://verified-timeout.test/"
    version = store.save(site, {"schema": "atlas/0.1", "site": site, "base_url": start, "created_at": store.now(),
                                "templates": [{"id": "category", "name": "category", "purpose": "record",
                                               "patterns": ["/category/{category}"],
                                               "regexes": [r"^/category/[^/]+$"]}],
                                "connectors": [], "site_actions": [], "pages": [], "links": []}, None, [], 0.0)
    store.activate(site, version, reason="test")
    script = tmp_path / "shape.py"
    script.write_text("def run(page, params):\n    return '42'\n", encoding="utf-8")
    donor_sig = {**sg.answer_sig("42"), "_final_url": f"{start}category/Mystery", "_start_url": start,
                 "_url_slot_map": {}}
    key = store.save_shape(site, "count {category} books", None, {"category": "Mystery"}, str(script),
                           donor_sig, "count Mystery books")
    assert key
    final_url = f"{start}category/Science"
    success = {"answer": "42", "error": None, "final_url": final_url, "final_title": "Science",
               "final_text": "Science books 42", "full_text": "Science books 42", "final_links": [],
               "requests": [{"method": "GET", "url": final_url, "resource_type": "document"}],
               "evidence": [], "downloads": [], "run_s": 0.01}
    binding_sig = {**sg.answer_sig("42"), "_final_url": final_url, "_start_url": start, "_url_slot_map": {}}
    identity = sg._build_record_identity(success, {"category": "Science"})
    assert store.save_verified_param_binding(site, key, "", {"category": "Science"}, binding_sig, "category",
                                             version, record_identity=identity)

    def forbidden_llm(*args, **kwargs):
        raise AssertionError("verified-param replay must not call the model")

    monkeypatch.setattr(sg.llm, "call", forbidden_llm)
    return site, start, key, final_url, success


def test_verified_params_replay_retries_transient_timeout_once_without_llm(monkeypatch, tmp_path):
    site, start, key, final_url, success = _verified_params_world(monkeypatch, tmp_path)
    calls = []

    def fake_execute(path, **kwargs):
        calls.append((path, kwargs))
        if len(calls) == 1:
            return _run_result(final_url, error="TimeoutError: Timeout 5000ms exceeded.")
        return dict(success)

    monkeypatch.setattr(sg, "execute", fake_execute)
    task = {"id": "verified-params", "site": site, "start_url": start, "task": "count science books",
            "task_kind": "extract_value", "effect_class": "read_only", "forced_params": {"category": "Science"}}
    out = sg.solve_script(task, "model", max_writes=0, reuse=True, legacy=False, shape_id=key)
    assert len(calls) == 2
    assert out["verified"] is True and out["reuse"] == "verified_params"
    assert out["answer"] == "42" and out["llm_calls"] == 0
    assert out["transient_timeout_retries"] == 1
