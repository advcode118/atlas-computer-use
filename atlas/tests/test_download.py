"""rt.download_file: GET only, public hosts only (every redirect hop too), size cap, an <a href> on the page,
a per-run sandbox dir that is deleted; metadata measured from the bytes and headers. Local HTTP server only."""
import hashlib
import http.server
import json
import os
import urllib.parse
import socket
import threading

import pytest

from atlas import rt

PDF = b"%PDF-1.7\n" + b"x" * 5000 + b"\n%%EOF\n"
CSV = ("Name,Population" + chr(10) + "Alabama,5024279" + chr(10) + "Alaska,733391" + chr(10)).encode()
JSON_DOC = b'{"meta":{"name":"Example dataset","row_count":2}}'


class _H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path.startswith("/apportionment.csv"):
            self.send_response(200)
            self.send_header("Content-Type", "text/csv; charset=utf-8")
            self.send_header("Content-Length", str(len(CSV)))
            self.end_headers()
            self.wfile.write(CSV)
        elif self.path.startswith("/meta.json"):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(JSON_DOC)))
            self.end_headers()
            self.wfile.write(JSON_DOC)
        elif self.path == "/redirect-csv":
            self.send_response(302)
            self.send_header("Location", "/apportionment.csv")
            self.end_headers()
        elif self.path == "/redirect-offhost":
            self.send_response(302)
            self.send_header("Location", "http://example.com/apportionment.csv")
            self.end_headers()
        elif self.path.startswith("/form.pdf"):
            self.send_response(200)
            self.send_header("Content-Type", "application/pdf")
            self.send_header("Content-Length", str(len(PDF)))
            self.end_headers()
            self.wfile.write(PDF)
        elif self.path == "/named":
            self.send_response(200)
            self.send_header("Content-Type", "application/pdf")
            self.send_header("Content-Disposition", 'attachment; filename="../../etc/N1 claim.pdf"')
            self.end_headers()
            self.wfile.write(PDF)
        elif self.path == "/big":
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.end_headers()  # no Content-Length: the streaming cap must stop it
            self.wfile.write(b"0" * 4096)
        elif self.path == "/incomplete":
            self.send_response(200)
            self.send_header("Content-Length", str(len(PDF) + 1))
            self.end_headers()
            self.wfile.write(PDF)
        elif self.path == "/redirect-private":
            self.send_response(302)
            self.send_header("Location", "http://169.254.169.254/latest/meta-data")
            self.end_headers()
        else:
            self.send_response(404)
            self.end_headers()


@pytest.fixture()
def server():
    s = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _H)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{s.server_port}"
    s.shutdown()


class _Loc:
    def __init__(self, tag, href):
        self.tag, self.href = tag, href
        self.first = self

    def evaluate(self, js, timeout=None):
        return {"tag": self.tag, "href": self.href}


class _Page:
    url = "https://www.example.gov/publications/form"

    def __init__(self, tag, href):
        self._loc = _Loc(tag, href)

    def locator(self, sel):
        return self._loc


@pytest.fixture()
def public_loopback(monkeypatch):
    """Treat 127.0.0.1 (the test server) as public; every other private address stays blocked."""
    real = rt._public_ip

    def fake(addr):
        if str(addr) == "127.0.0.1":
            return None
        return real(addr)
    monkeypatch.setattr(rt, "_public_ip", fake)
    yield
    rt._dl_finish()


def test_the_connected_peer_is_checked_too(server, monkeypatch):
    """Even if the pre-connect check is skipped, the socket peer must still be checked."""
    monkeypatch.setattr(rt, "_resolve_public",
                        lambda host, port: socket.getaddrinfo(host, port, type=socket.SOCK_STREAM))
    with pytest.raises(RuntimeError, match="DOWNLOAD_BLOCKED"):
        rt.download_file(_Page("a", server + "/form.pdf"), "a")
    rt._dl_finish()


def test_download_records_metadata_from_the_bytes(server, public_loopback):
    d = rt.download_file(_Page("a", server + "/form.pdf"), "a.pdf")
    assert d["filename"] == "form.pdf" and d["extension"] == "pdf" and d["file_type"] == "pdf"
    assert d["content_type"] == "application/pdf" and d["size_bytes"] == len(PDF)
    assert d["sha256"] == hashlib.sha256(PDF).hexdigest()
    sandbox = rt._DL_STATE["dir"]
    assert os.path.isdir(sandbox) and os.listdir(sandbox) == ["0_form.pdf"]
    recs = rt._dl_finish()
    assert recs == [{**d}] and not os.path.exists(sandbox)  # sandbox deleted at run end, records handed back


def test_content_disposition_name_cannot_escape_the_sandbox(server, public_loopback):
    d = rt.download_file(_Page("a", server + "/named"), "a")
    assert d["filename"] == "N1 claim.pdf"
    assert os.listdir(rt._DL_STATE["dir"]) == ["0_N1 claim.pdf"]


def test_size_cap_without_content_length(server, public_loopback):
    with pytest.raises(RuntimeError, match="cap"):
        rt.download_file(_Page("a", server + "/big"), "a", max_bytes=1000)
    assert os.listdir(rt._DL_STATE["dir"]) == []  # the partial file is removed


def test_incomplete_download_is_not_evidence(server, public_loopback):
    with pytest.raises(RuntimeError, match="incomplete"):
        rt.download_file(_Page("a", server + "/incomplete"), "a")
    assert os.listdir(rt._DL_STATE["dir"]) == []
    assert rt._dl_finish() == []


def test_download_resolves_the_host_once(server, public_loopback, monkeypatch):
    resolve, calls = socket.getaddrinfo, []

    def record(*args, **kwargs):
        calls.append(args)
        return resolve(*args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", record)
    rt.download_file(_Page("a", server + "/form.pdf"), "a")
    assert len(calls) == 1


def test_redirect_to_a_private_host_is_blocked(server, public_loopback):
    with pytest.raises(RuntimeError, match="DOWNLOAD_BLOCKED"):
        rt.download_file(_Page("a", server + "/redirect-private"), "a")


@pytest.mark.parametrize("href", ["http://127.0.0.1:9/x.pdf", "http://169.254.169.254/latest/meta-data",
                                  "http://10.0.0.5/a.pdf", "http://[::1]/a.pdf", "file:///etc/passwd",
                                  "ftp://example.com/a.pdf", "http://user:pw@example.com/a.pdf"])
def test_private_and_non_http_targets_are_blocked(href):
    with pytest.raises(RuntimeError, match="DOWNLOAD_BLOCKED"):
        rt.download_file(_Page("a", href), "a")


def test_only_a_link_on_the_page_can_be_downloaded():
    with pytest.raises(RuntimeError, match="<a href>"):
        rt.download_file(_Page("button", "https://example.com/a.pdf"), "button")


def test_magic_bytes_decide_the_file_type():
    assert rt._sniff(b"%PDF-1.4", "txt", "text/plain") == "pdf"  # a PDF named .txt is still a PDF
    assert rt._sniff(b"PK\x03\x04", "docx", "application/octet-stream") == "docx"
    assert rt._sniff(b"<html>", "pdf", "text/html") == "html"  # an HTML error page named .pdf is not a PDF


def test_egress_nets_setting_admits_only_the_named_non_private_range(monkeypatch):
    with pytest.raises(RuntimeError):
        rt._public_ip("198.18.0.1")  # strict by default
    monkeypatch.setenv("ATLAS_DOWNLOAD_EGRESS_NETS", "198.18.0.0/15, 10.0.0.0/8, 127.0.0.0/8, 169.254.0.0/16")
    rt._public_ip("198.18.0.1")  # a fake-IP egress proxy address, when the operator says so
    for bad in ("10.0.0.2", "127.0.0.1", "169.254.169.254", "192.168.1.1", "::1"):
        with pytest.raises(RuntimeError):
            rt._public_ip(bad)  # never private, loopback or metadata, whatever the setting says



def _allow_host(monkeypatch, server):
    host = urllib.parse.urlsplit(server).netloc
    monkeypatch.setenv("ATLAS_PARAMS", json.dumps({"__atlas_allowed_host": host}))
    return host


def test_download_url_parses_csv_and_detaches_model_visible_evidence(server, public_loopback, monkeypatch):
    _allow_host(monkeypatch, server)
    d = rt.download_url(_Page("a", ""), server + "/apportionment.csv", parse="csv")
    assert d["rows"] == [["Name", "Population"], ["Alabama", "5024279"], ["Alaska", "733391"]]
    assert d["records"][0] == {"Name": "Alabama", "Population": "5024279"}
    assert d["filename"] == "apportionment.csv" and d["file_type"] == "csv" and d["direct"] is True
    assert d["row_count"] == 2 and "5024279" in d["content_values"]

    d["content_values"].append("INVENTED-BY-MODEL")
    d["headers"].append("INVENTED-HEADER")
    recs = rt._dl_finish()
    assert len(recs) == 1
    assert "INVENTED-BY-MODEL" not in recs[0]["content_values"]
    assert "INVENTED-HEADER" not in recs[0]["headers"]
    assert "rows" not in recs[0] and "records" not in recs[0]  # convenience data is not receipt evidence


def test_download_url_auto_detects_access_type_download_and_json(server, public_loopback, monkeypatch):
    _allow_host(monkeypatch, server)
    csv_doc = rt.download_url(_Page("a", ""), server + "/apportionment.csv?accessType=DOWNLOAD", parse="auto")
    assert csv_doc["parse"] == "csv" and csv_doc["records"][1]["Name"] == "Alaska"
    json_doc = rt.download_url(_Page("a", ""), server + "/meta.json", parse="auto")
    assert json_doc["data"]["meta"]["name"] == "Example dataset"
    assert "row_count" in json_doc["content_values"] and "2" in json_doc["content_values"]
    rt._dl_finish()


def test_download_url_same_host_redirect_is_allowed_and_offhost_redirect_is_blocked(server, public_loopback, monkeypatch):
    _allow_host(monkeypatch, server)
    d = rt.download_url(_Page("a", ""), server + "/redirect-csv", parse="csv")
    assert d["final_url"] == server + "/apportionment.csv" and d["records"][0]["Population"] == "5024279"
    rt._dl_finish()
    with pytest.raises(RuntimeError, match="outside the allowed host scope"):
        rt.download_url(_Page("a", ""), server + "/redirect-offhost", parse="csv")
    rt._dl_finish()


def test_download_url_initial_url_outside_scope_is_blocked_before_network(server, public_loopback, monkeypatch):
    _allow_host(monkeypatch, server)
    with pytest.raises(RuntimeError, match="outside the allowed host scope"):
        rt.download_url(_Page("a", ""), "http://example.com/apportionment.csv", parse="csv")


def test_downloaded_csv_values_ground_and_invented_values_fail(server, public_loopback, monkeypatch):
    from atlas import contract, scriptgen

    _allow_host(monkeypatch, server)
    rt.download_url(_Page("a", ""), server + "/apportionment.csv", parse="csv")
    res = {"downloads": rt._dl_finish()}
    vals = scriptgen.download_values(res)
    raw = scriptgen.raw_download_values(res)
    grounded, _note = contract.validate_value_grounding(
        "5024279", "", download_vals=vals, raw_download_vals=raw, page_url=server + "/apportionment.csv")
    assert grounded is True
    invented, _note = contract.validate_value_grounding(
        "9999999", "", download_vals=vals, raw_download_vals=raw, page_url=server + "/apportionment.csv")
    assert invented is False
    row_grounded, _note = contract.validate_value_grounding(
        "Alabama,5024279", "", download_vals=vals, raw_download_vals=raw, page_url=server + "/apportionment.csv")
    assert row_grounded is True  # the raw CSV line itself is bounded byte evidence


def test_leaf_run_records_direct_csv_provenance_and_sandbox_cleanup(server, public_loopback, monkeypatch):
    pw = pytest.importorskip("playwright.sync_api")
    _allow_host(monkeypatch, server)
    url = server + "/apportionment.csv"
    ns = dict(vars(rt))
    exec(  # noqa: S102 - a leaf-shaped local fixture script, not model code
        "def run(page, params=None):\n"
        f"    doc = download_url(page, {url!r}, parse='csv')\n"
        "    row = next(r for r in doc['records'] if r['Name'] == 'Alabama')\n"
        "    return row['Population']\n",
        ns,
    )
    with pw.sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            out = rt.run_in_browser(browser, ns["run"])
        finally:
            browser.close()
    assert out["error"] is None and out["answer"] == "5024279"
    assert out["final_url"] == url and url in out["visited_urls"]
    assert len(out["downloads"]) == 1
    receipt = out["downloads"][0]
    assert receipt["direct"] is True and receipt["sha256"] == hashlib.sha256(CSV).hexdigest()
    assert "5024279" in receipt["content_values"] and "Alabama,5024279" in receipt["content_lines"]
    assert not rt._DL_STATE["dir"] and rt._DL_STATE["records"] == []


def test_direct_document_text_grounds_numeric_formatting_and_verbatim_phrases():
    from atlas import contract

    blob = 'Name,Population\nAlabama,"5,024,279"\nNote alpha beta gamma\n'
    assert contract.validate_value_grounding("5024279", "", download_texts=[blob])[0] is True
    assert contract.validate_value_grounding("beta gamma", "", download_texts=[blob])[0] is True
    assert contract.validate_value_grounding("beta delta", "", download_texts=[blob])[0] is False


def test_verifier_download_view_shows_measured_csv_context_not_model_rows():
    from atlas import scriptgen

    receipt = {"filename": "data.csv", "extension": "csv", "file_type": "csv", "content_type": "text/csv",
               "size_bytes": 30, "sha256": "abc", "final_url": "https://x.test/data.csv", "direct": True,
               "parse": "csv", "row_count": 1, "headers": ["Name", "Population"],
               "content_lines": ["Name,Population", "Alabama,5024279"],
               "content_values": ["Name", "Population", "Alabama", "5024279"]}
    text = scriptgen._downloads_text({"answer": "5024279", "downloads": [receipt]})
    assert "byte-derived document lines" in text and "Alabama,5024279" in text
    assert "rows" not in text and "records" not in text


def test_direct_download_answer_exports_harness_evidence_to_public_receipt():
    from atlas import contract
    from atlas.compass.models import receipt_public_dict

    url = "https://x.test/data.csv"
    download = {"filename": "data.csv", "extension": "csv", "file_type": "csv", "content_type": "text/csv",
                "size_bytes": 30, "sha256": "abc", "url": url, "final_url": url, "direct": True,
                "parse": "csv", "content_text": "Name,Population\nAlabama,5024279\n",
                "content_lines": ["Name,Population", "Alabama,5024279"],
                "content_values": ["Name", "Population", "Alabama", "5024279"]}
    out = {"answer": "5024279", "verified": True, "ok_run": True, "shots": 1, "errors": [],
           "last_run": {"final_url": url, "final_text": "", "visited_urls": [url], "requests": [],
                        "downloads": [download], "evidence": []}}
    receipt = contract.receipt_from_solve({"task": "Extract population", "site": "x.test"}, out)
    rows = receipt.evidence["evidence"]
    assert any(row.get("label") == "download excerpt" and row.get("quote") == "Alabama,5024279"
               and row.get("url") == url for row in rows)
    public = receipt_public_dict(receipt)
    assert any(row.get("quote") == "Alabama,5024279" and row.get("url") == url
               for row in public["evidence"]["evidence"])
    assert url in public["visited_urls"] and public["final_url"] == url


def test_script_guard_rejects_direct_download_internals_as_unaudited_channel():
    from atlas import scriptgen

    for helper in ("_download_confined", "_parse_download_bytes", "_DL_STATE"):
        code = ("def run(page, params):\n"
                f"    return {helper}\n")
        with pytest.raises(scriptgen.GuardError, match="name not allowed"):
            scriptgen.guard(code)
