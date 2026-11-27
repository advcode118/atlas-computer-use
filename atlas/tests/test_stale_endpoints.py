"""check_endpoints must tell a site outage from drift.

An http_json endpoint that times out, refuses the connection or answers 5xx is the site's
state, not the map's: those rows get an outage status (siteprobe vocabulary) instead of
"broken", which stays for answers that arrived but no longer match the stored shape.
All fakes, no network, no spend.
"""
import io
import json
import urllib.error
import urllib.request

from atlas import stale


def _map():
    return {"site": "s.org", "base_url": "https://s.org/", "version": 1,
            "templates": [], "connectors": [], "pages": [], "links": [],
            "site_actions": [
                {"kind": "http_json", "name": "search", "url_template": "https://s.org/api?q={query}&n={limit}",
                 "endpoint_shape": {"results": 1, "total": 1}},
                {"kind": "dom", "name": "skipped", "url_template": "https://s.org/x"}]}


def _resp(body):
    r = io.BytesIO(json.dumps(body).encode())
    r.read = r.read  # urlopen returns a file-like; BytesIO is enough for .read()
    return r


def _run(monkeypatch, fake):
    def open_endpoint(self, req, data=None, timeout=None):
        return fake(req, timeout)
    monkeypatch.setattr(urllib.request.OpenerDirector, "open", open_endpoint)
    return stale.check_endpoints(_map())


def test_matching_shape_is_fresh(monkeypatch):
    rows = _run(monkeypatch, lambda req, timeout: _resp({"results": [], "total": 0}))
    assert rows == [{"action": "search", "status": "fresh", "keys": ["results", "total"]}]


def test_changed_shape_is_still_broken(monkeypatch):
    rows = _run(monkeypatch, lambda req, timeout: _resp({"items": [], "count": 0}))
    assert rows[0]["status"] == "broken"


def test_non_object_body_is_broken(monkeypatch):
    rows = _run(monkeypatch, lambda req, timeout: _resp(["a", "b"]))
    assert rows[0]["status"] == "broken"


def test_server_error_is_site_down_not_broken(monkeypatch):
    def fake(req, timeout):
        raise urllib.error.HTTPError(req.full_url, 503, "Service Unavailable", {}, None)
    rows = _run(monkeypatch, fake)
    assert rows[0]["status"] == "site_down" and "503" in rows[0]["error"]


def test_timeout_is_unreachable_not_broken(monkeypatch):
    def fake(req, timeout):
        raise TimeoutError("timed out")
    rows = _run(monkeypatch, fake)
    assert rows[0]["status"] == "unreachable"


def test_connection_refused_is_unreachable(monkeypatch):
    def fake(req, timeout):
        raise urllib.error.URLError("connection refused")
    rows = _run(monkeypatch, fake)
    assert rows[0]["status"] == "unreachable"


def test_non_http_actions_are_ignored(monkeypatch):
    rows = _run(monkeypatch, lambda req, timeout: _resp({"results": [], "total": 0}))
    assert all(r["action"] == "search" for r in rows)
