"""rt.download_file: GET only, public hosts only (every redirect hop too), size cap, an <a href> on the page,
a per-run sandbox dir that is deleted; metadata measured from the bytes and headers. Local HTTP server only."""
import hashlib
import http.server
import os
import socket
import threading

import pytest

from atlas import rt

PDF = b"%PDF-1.7\n" + b"x" * 5000 + b"\n%%EOF\n"


class _H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path.startswith("/form.pdf"):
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
        elif self.path == "/redirect-www":
            self.send_response(302)
            self.send_header("Location", "http://www.example.test/payload.bin")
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


def test_operator_host_envelope_exact_wildcard_port_and_no_implicit_www(monkeypatch):
    import json

    def entries(*values):
        monkeypatch.setenv("ATLAS_PARAMS", json.dumps({"__atlas_allowed_hosts": list(values)}))

    entries("example.test")
    rt._check_url("https://example.test/a.pdf")
    with pytest.raises(RuntimeError, match="operator allowed host"):
        rt._check_url("https://www.example.test/a.pdf")  # no implicit www widening
    with pytest.raises(RuntimeError, match="operator allowed host"):
        rt._check_url("https://sub.example.test/a.pdf")

    entries("*.example.test")
    rt._check_url("https://www.example.test/a.pdf")
    rt._check_url("https://deep.sub.example.test/a.pdf")
    with pytest.raises(RuntimeError, match="operator allowed host"):
        rt._check_url("https://example.test/a.pdf")  # wildcard does not include the apex

    entries("example.test:8443")
    rt._check_url("https://example.test:8443/a.pdf")
    with pytest.raises(RuntimeError, match="operator allowed host"):
        rt._check_url("https://example.test/a.pdf")


def test_operator_host_envelope_blocks_original_url_and_each_redirect(server, public_loopback, monkeypatch):
    import json
    port = server.rsplit(":", 1)[1]
    monkeypatch.setenv("ATLAS_PARAMS", json.dumps({"__atlas_allowed_hosts": [f"127.0.0.1:{port}"]}))
    with pytest.raises(RuntimeError, match="DOWNLOAD_BLOCKED"):
        rt.download_file(_Page("a", "http://www.example.test/form.pdf"), "a")  # blocked before DNS/connect
    with pytest.raises(RuntimeError, match="DOWNLOAD_BLOCKED"):
        rt.download_file(_Page("a", server + "/redirect-www"), "a")  # redirect hop blocked before following
    assert rt._dl_finish() == []


def test_browser_host_policy_preserves_non_network_schemes_and_fails_closed_http():
    entries = ("example.test",)
    assert rt._browser_url_allowed_by_host_policy("https://example.test/x", entries) is True
    assert rt._browser_url_allowed_by_host_policy("https://www.example.test/x", entries) is False
    assert rt._browser_url_allowed_by_host_policy("http://", entries) is False
    assert rt._browser_url_allowed_by_host_policy("data:text/html,hello", entries) is True
    assert rt._browser_url_allowed_by_host_policy("blob:https://example.test/id", entries) is True
    assert rt._browser_url_allowed_by_host_policy("about:blank", entries) is True
