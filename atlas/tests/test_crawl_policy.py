"""Offline checks that crawl policy is enforced on redirects, probes and subresources."""
import http.server
import re
import threading
from urllib.parse import urlsplit

import pytest

from atlas import auth, crawl


class _Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self._respond()

    def do_POST(self):
        self._respond()

    def _respond(self):
        self.server.note(self.command, self.path, self.headers.get("host", ""))
        if self.path == "/robots.txt" and self.server.robots is not None:
            self._send(200, self.server.robots, "text/plain")
            return
        route = self.server.routes.get(urlsplit(self.path).path)
        if route is None:
            self._send(404, "missing", "text/plain")
            return
        kind, body = route
        if kind == "redirect":
            self.send_response(302)
            self.send_header("Location", body)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        ctype = {"html": "text/html", "js": "text/javascript", "css": "text/css", "json": "application/json"}.get(kind, "text/plain")
        self._send(200, body, ctype)

    def _send(self, status, body, ctype):
        data = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)


class PolicyServer:
    """A small threaded HTTP server with a request log shared by the tests."""

    def __init__(self, routes, robots=None):
        self.routes = routes
        self.robots = robots
        self.hits = []
        self.lock = threading.Lock()
        self.httpd = None
        self.thread = None

    def __enter__(self):
        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.httpd.routes = self.routes
        self.httpd.robots = self.robots
        self.httpd.note = self.note
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.httpd.shutdown()
        self.thread.join()
        self.httpd.server_close()
        return False

    @property
    def url(self):
        return f"http://127.0.0.1:{self.httpd.server_port}"

    def note(self, method, path, host):
        with self.lock:
            self.hits.append((method, path, host))

    @property
    def paths(self):
        with self.lock:
            return [path for _method, path, _host in self.hits]

    @property
    def method_paths(self):
        with self.lock:
            return [(method, path) for method, path, _host in self.hits]


def page_html(body):
    return "<!doctype html><html><head><title>policy fixture</title></head><body>" + body + "</body></html>"


def cfg_for(base, seed_path="/start", deny=r"(?!)", **overrides):
    cfg = {
        "seeds": [base + seed_path],
        "allow": rf"^{re.escape(base)}/",
        "deny": deny,
        "max_pages": 6,
        "per_shape": 6,
        "delay_s": 0,
    }
    cfg.update(overrides)
    return cfg


def run_crawl(base, cfg):
    return crawl.crawl(urlsplit(base).netloc, cfg, log=lambda _line: None)


def test_redirect_to_robots_disallowed_path_is_not_fetched_or_mapped():
    routes = {
        "/start": ("html", page_html('<a href="/hop">Hop</a>')),
        "/hop": ("redirect", "/private/account"),
        "/private/account": ("html", page_html("<h1>Private account</h1>")),
    }
    robots = "User-agent: *\nDisallow: /private/\n"
    with PolicyServer(routes, robots=robots) as server:
        result = run_crawl(server.url, cfg_for(server.url))
        assert "/private/account" not in server.paths
        assert server.url + "/private/account" not in {page["url"] for page in result["pages"]}


def test_redirect_to_deny_listed_url_is_not_fetched():
    routes = {
        "/start": ("html", page_html('<a href="/hop-deny">Hop</a>')),
        "/hop-deny": ("redirect", "/logout"),
        "/logout": ("html", page_html("<h1>Logged out</h1>")),
    }
    with PolicyServer(routes) as server:
        cfg = cfg_for(server.url, deny=r"/logout(?:/|$|\?)")
        result = run_crawl(server.url, cfg)
        assert "/logout" not in server.paths
        assert server.url + "/logout" not in {page["url"] for page in result["pages"]}


def test_signed_in_redirect_to_login_raises_signed_out():
    routes = {
        "/start": ("html", page_html('<a href="/expire">Expired session</a>')),
        "/expire": ("redirect", "/login"),
        "/login": ("html", page_html('<form><input type="password" name="password"></form>')),
    }
    with PolicyServer(routes) as server:
        cfg = cfg_for(server.url, deny=auth.LOGGED_IN_DENY, signed_in=True)
        with pytest.raises(RuntimeError, match="SIGNED_OUT"):
            run_crawl(server.url, cfg)
        assert "/login" not in server.paths


def test_seed_redirect_off_site_is_blocked():
    with PolicyServer({"/offsite-target": ("html", page_html("<h1>Off site</h1>"))}) as target:
        routes = {"/seed-offsite": ("redirect", target.url + "/offsite-target")}
        with PolicyServer(routes) as source:
            result = run_crawl(source.url, cfg_for(source.url, seed_path="/seed-offsite"))
            assert "/offsite-target" not in target.paths
            assert target.url + "/offsite-target" not in {page["url"] for page in result["pages"]}


def test_probe_navigation_off_policy_and_non_get_blocked():
    body = """
        <form action="/probe-hop" method="get">
          <label>Search <input type="search" name="q"></label>
        </form>
        <script>
          const q = document.querySelector('input[name=q]');
          q.addEventListener('input', () => fetch('/write', {method: 'POST', body: q.value}));
        </script>
    """
    routes = {
        "/start": ("html", page_html(body)),
        "/probe-hop": ("redirect", "/logout"),
        "/logout": ("html", page_html("<h1>Logged out</h1>")),
        "/write": ("json", "{}"),
    }
    with PolicyServer(routes) as server:
        cfg = cfg_for(server.url, deny=r"/logout(?:/|$|\?)", probe_terms=["atlas"])
        result = run_crawl(server.url, cfg)
        assert "/logout" not in server.paths
        assert ("POST", "/write") not in server.method_paths
        assert all(probe.get("landed_url") != server.url + "/logout" for probe in result["probes"])


def test_cross_origin_subresources_still_render():
    assets = {
        "/asset.js": ("js", "document.getElementById('output').textContent = 'asset loaded';"),
        "/asset.css": ("css", "p { color: rgb(1, 2, 3); }"),
    }
    with PolicyServer(assets) as asset_server:
        body = (f'<p id="output">waiting</p><script src="{asset_server.url}/asset.js"></script>'
                f'<link rel="stylesheet" href="{asset_server.url}/asset.css">')
        with PolicyServer({"/start": ("html", page_html(body))}) as main_server:
            result = run_crawl(main_server.url, cfg_for(main_server.url))
            assert result["errors"] == []
            assert "/asset.js" in asset_server.paths and "/asset.css" in asset_server.paths
            assert any(leaf.get("text") == "asset loaded" for leaf in result["pages"][0].get("text_leaves", []))


def test_scheme_and_subdomain_redirects_allowed():
    routes = {
        "/start": ("html", page_html('<a href="/old">Old</a>')),
        "/old": ("redirect", "/final"),
        "/final": ("html", page_html("<h1>Final page</h1>")),
    }
    with PolicyServer(routes) as server:
        port = server.httpd.server_port
        base = f"http://foo.localhost:{port}"
        final = f"http://bar.localhost:{port}/final"
        routes["/old"] = ("redirect", final)
        cfg = cfg_for(base, allow=rf"^https?://(?:[a-z0-9-]+\.)+localhost:{port}/")
        result = run_crawl(base, cfg)
        assert result["errors"] == []
        assert final in {page["url"] for page in result["pages"]}
