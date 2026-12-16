"""Offline regression tests for zero-Chromium single-page automap bootstrap and inline text/plain pages."""
from __future__ import annotations

import http.server
import json
import threading

import pytest

from atlas import automap, crawl, mapper, nollm_map, sites, siteprobe, store  # noqa: F401

REAL_SITEPROBE_PROBE = siteprobe.probe
QUIET = lambda *a, **k: None  # noqa: E731


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB", tmp_path / "atlas.db")
    monkeypatch.setattr(store, "DB_URL", None, raising=False)
    monkeypatch.setattr(store, "EXPORT", tmp_path / "maps")
    monkeypatch.setattr(store, "EXPORT_PRIVATE", tmp_path / "maps_private")
    monkeypatch.setattr(mapper, "DATA", tmp_path)
    monkeypatch.setattr(sites, "_AUTO_DIR", tmp_path / "sites_auto")
    monkeypatch.setattr(automap, "_FAILED", {}, raising=False)
    monkeypatch.setattr(siteprobe, "probe", REAL_SITEPROBE_PROBE)
    siteprobe._CACHE.clear()
    saved = dict(sites.SITES)
    yield tmp_path
    sites.SITES.clear()
    sites.SITES.update(saved)
    siteprobe._CACHE.clear()


class StaticHandler(http.server.BaseHTTPRequestHandler):
    hits = []
    mode = "html"

    def log_message(self, *args):
        pass

    def _send(self, body: str, ctype="text/html; charset=utf-8", status=200, extra=None):
        data = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        for name, value in (extra or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        type(self).hits.append(self.path)
        if self.path == "/robots.txt":
            return self._send("User-agent: *\nAllow: /\n", "text/plain")
        if self.path == "/page":
            body = ("<html lang='en'><head><title>Static release notes</title></head><body>"
                    "<h1>Static release notes</h1><p>" + "useful static content " * 10 + "</p>"
                    "<a href='/other'>Other</a><table><thead><tr><th>Name</th><th>Value</th></tr></thead>"
                    "<tbody><tr><td>alpha</td><td>1</td></tr><tr><td>beta</td><td>2</td></tr>"
                    "<tr><td>gamma</td><td>3</td></tr></tbody></table></body></html>")
            return self._send(body)
        if self.path == "/notes.txt":
            return self._send("Alpha notes\nversion 2.5\n" + "plain text fact " * 30, "text/plain; charset=utf-8")
        if self.path == "/spa":
            return self._send("<html><head><title>Loading</title><script>window.app=1</script></head><body>Loading</body></html>")
        if self.path == "/attachment.txt":
            return self._send("download me", "text/plain", extra={"Content-Disposition": 'attachment; filename="notes.txt"'})
        return self._send("missing", "text/plain", status=404)


@pytest.fixture
def static_site():
    StaticHandler.hits = []
    StaticHandler.mode = "html"
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), StaticHandler) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        yield f"http://127.0.0.1:{server.server_port}"
        server.shutdown()
        worker.join()


def _no_browser(monkeypatch):
    def no_playwright(*args, **kwargs):
        raise AssertionError("Chromium was launched on the static bootstrap path")
    monkeypatch.setattr(mapper, "sync_playwright", no_playwright)
    monkeypatch.setattr(crawl, "sync_playwright", no_playwright)


def test_siteprobe_retains_decoded_body_type_and_final_url(isolated, static_site):
    out = siteprobe.probe(static_site + "/page")
    assert out["verdict"] == "ok" and out["status"] == 200
    assert out["final_url"] == static_site + "/page"
    assert out["content_type"] == "text/html"
    assert "Static release notes" in out["body_text"]
    assert len(out["body_text"]) <= siteprobe.PROBE_BODY_MAX_CHARS


def test_concrete_start_url_tightens_browser_fallback_to_one_unprobed_page():
    cfg = {"max_pages": 60, "per_shape": 10, "probe_terms": ["one", "two"], "delay_s": 0.7}
    fast = automap.fast_crawl_config(cfg, start_url="https://example.test/docs/page")
    assert fast["max_pages"] == 1
    assert fast["per_shape"] == 1
    assert fast["probe_terms"] == []
    root_fast = automap.fast_crawl_config(cfg, start_url="https://example.test/")
    assert root_fast["max_pages"] == 3 and root_fast["probe_terms"] == ["one"]


def test_static_html_automap_bootstraps_without_chromium_and_persists_digest(isolated, static_site, monkeypatch):
    _no_browser(monkeypatch)
    site = static_site.split("://", 1)[1]
    m, info = automap.ensure_map(site, static_site + "/page", log=QUIET)
    assert m is not None and info["mapped"] is True
    assert info["fast_bootstrap"] == "single_page_http"
    assert sorted(StaticHandler.hits) == ["/page", "/robots.txt"]
    template = m["templates"][0]
    assert template["evidence_only"] is True and template["browser_verified"] is False
    assert {f["selector"] for f in template["fields"]} >= {"h1", "p"}
    page = m["pages"][0]
    assert page["content_type"] == "text/html"
    digest = page["digest"]
    assert digest["title"] == "Static release notes"
    assert digest["headings"] == ["Static release notes"]
    assert digest["links"] == [{"text": "Other", "href": static_site + "/other"}]
    assert digest["tables"][0]["headers"] == ["Name", "Value"]
    assert len(digest["tables"][0]["sample_rows"]) == 3
    assert "useful static content" in digest["text_preview"]
    crawl_file = isolated / f"crawl_{sites.safe_site_filename(site)}.json"
    assert json.loads(crawl_file.read_text(encoding="utf-8"))["bootstrap"] == "single_page_http"


def test_inline_txt_seed_bootstraps_as_a_pre_field_without_chromium(isolated, static_site, monkeypatch):
    _no_browser(monkeypatch)
    site = static_site.split("://", 1)[1]
    m, info = automap.ensure_map(site, static_site + "/notes.txt", log=QUIET)
    assert m is not None and info["mapped"] is True
    assert info["fast_bootstrap"] == "single_page_http"
    assert sorted(StaticHandler.hits) == ["/notes.txt", "/robots.txt"]
    field = next(f for f in m["templates"][0]["fields"] if f["name"] == "pre")
    assert field["selector"] == "pre" and field["stability"] == 1.0
    page = m["pages"][0]
    assert page["content_type"] == "text/plain"
    assert "Alpha notes\nversion 2.5" in page["digest"]["text_preview"]
    assert automap._crawl_has_ok_page(site, static_site + "/notes.txt") is True


def test_spa_shell_rejects_static_bootstrap_and_browser_fallback_is_single_page(isolated, static_site, monkeypatch):
    calls = []

    def fake_crawl(site, cfg, log=print, anonymous=False):
        calls.append(cfg)
        return {"site": site, "base_url": cfg.get("base_url"), "pages": [], "probes": [], "errors": [],
                "blocks": [], "terminal_artifacts": []}

    monkeypatch.setattr(mapper, "crawl", fake_crawl)
    site = static_site.split("://", 1)[1]
    m, info = automap.ensure_map(site, static_site + "/spa", log=QUIET)
    assert m is None and calls
    assert calls[0]["max_pages"] == 1 and calls[0]["probe_terms"] == []
    assert info["error"] == "mapped, but no template had anything usable (map kept as candidate)"


def test_text_plain_is_inline_document_unless_content_disposition_attachment():
    assert crawl.response_is_terminal_artifact({"content-type": "text/plain; charset=utf-8"}) is False
    assert crawl.response_is_terminal_artifact({
        "content-type": "text/plain", "content-disposition": 'attachment; filename="notes.txt"'}) is True


def test_explicit_txt_seed_is_allowed_without_weakening_sensitive_or_binary_denies():
    cfg = sites.auto_config("https://files.example/")
    txt = "https://files.example/readme.txt"
    assert sites.is_plain_text_url(txt)
    assert not sites.seed_denied(cfg, txt)
    assert sites.seed_denied(cfg, "https://files.example/login/readme.txt")
    assert sites.seed_denied(cfg, "https://files.example/readme.pdf")
    seeded, changed = automap.with_seed(cfg, txt)
    assert changed is True and seeded["seeds"][-1] == txt


def test_mapper_digest_is_bounded():
    page = {
        "url": "https://example.test/", "status": 200, "title": "T" * 200,
        "headings": [{"tag": "h1", "text": "H" * 150}] + [
            {"tag": "h2", "text": f"heading {i}"} for i in range(30)],
        "links": [{"text": f"link {i}", "href": f"https://example.test/{i}"} for i in range(40)],
        "tables": [{"sel": f"table:nth-of-type({i + 1})", "row_count": i + 2,
                    "headers": ["a", "b"], "sample_rows": [[str(i), "x"]]} for i in range(9)],
        "text_preview": "x" * 4000,
    }
    digest = mapper._compact_page_digest(page)
    assert len(digest["headings"]) == 20
    assert all(len(h) <= 100 for h in digest["headings"])
    assert len(digest["links"]) == 25
    assert len(digest["tables"]) == 8
    assert digest["tables"][0]["sel"] == "table:nth-of-type(1)"
    assert digest["tables"][0]["row_count"] == 2
    assert all(len(t["sample_rows"]) <= 3 for t in digest["tables"])
    assert len(digest["text_preview"]) == 2800
