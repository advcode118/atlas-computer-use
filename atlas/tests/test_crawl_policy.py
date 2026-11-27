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
        kind, body = route[:2]
        if kind == "sequence":
            path = urlsplit(self.path).path
            seen = self.server.sequence_counts.get(path, 0)
            self.server.sequence_counts[path] = seen + 1
            route = body[min(seen, len(body) - 1)]
            kind, body = route[:2]
        if kind == "redirect":
            status = route[2] if len(route) > 2 else 302
            self.send_response(status)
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
        self.httpd.sequence_counts = {}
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
        assert any(path.startswith("/probe-hop") for path in server.paths)  # allowed first hop reached the server
        assert "/logout" not in server.paths
        assert ("POST", "/write") not in server.method_paths
        assert result["probes"]
        assert any(server.url + "/logout" in probe.get("blocked_documents", []) for probe in result["probes"])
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


@pytest.mark.parametrize("status", [301, 303, 307, 308])
def test_redirect_statuses_to_deny_listed_url_are_not_fetched(status):
    routes = {
        "/start": ("html", page_html('<a href="/hop-status">Hop</a>')),
        "/hop-status": ("redirect", "/logout", status),
        "/logout": ("html", page_html("<h1>Logged out</h1>")),
    }
    with PolicyServer(routes) as server:
        cfg = cfg_for(server.url, deny=r"/logout(?:/|$|\?)")
        result = run_crawl(server.url, cfg)
        assert "/hop-status" in server.paths
        assert "/logout" not in server.paths
        assert server.url + "/logout" not in {page["url"] for page in result["pages"]}


@pytest.mark.parametrize("markup", [
    '<meta http-equiv="refresh" content="0;url=/login">',
    '<script>location.assign("/login")</script>',
])
def test_signed_in_meta_refresh_and_js_login_navigation_raise_signed_out(markup):
    html = ("<!doctype html><html><head><title>policy fixture</title>" + markup +
            "</head><body><h1>Account</h1></body></html>")
    routes = {
        "/start": ("html", html),
        "/login": ("html", page_html('<form><input type="password" name="password"></form>')),
    }
    with PolicyServer(routes) as server:
        cfg = cfg_for(server.url, deny=auth.LOGGED_IN_DENY, signed_in=True)
        with pytest.raises(RuntimeError, match="SIGNED_OUT"):
            run_crawl(server.url, cfg)
        assert "/login" not in server.paths


def test_probe_cross_site_bounce_is_blocked_before_fetch():
    with PolicyServer({"/landing": ("html", page_html("<h1>Cross-site landing</h1>"))}) as target:
        target_port = target.httpd.server_port
        target_base = f"http://bar.localhost:{target_port}"
        routes = {
            "/start": ("html", page_html("""
                <form action="/probe-bounce" method="get">
                  <label>Search <input type="search" name="q"></label>
                </form>
            """)),
            "/probe-bounce": ("redirect", target_base + "/landing"),
        }
        with PolicyServer(routes) as source:
            source_base = f"http://foo.localhost:{source.httpd.server_port}"
            allow = r"^https?://[a-z0-9-]+\.localhost:\d+/"
            cfg = cfg_for(source_base, allow=allow, probe_terms=["atlas"])
            result = run_crawl(source_base, cfg)
            assert any(path.startswith("/probe-bounce") for path in source.paths)
            assert "/landing" not in target.paths
            assert result["probes"]
            assert any(target_base + "/landing" in probe.get("blocked_documents", [])
                       for probe in result["probes"])
            assert all(probe.get("landed_url") != target_base + "/landing" for probe in result["probes"])


def test_probe_landing_revisit_blocks_cross_site_bounce_before_fetch():
    with PolicyServer({"/landing": ("html", page_html("<h1>Cross-site landing</h1>"))}) as target:
        target_base = f"http://bar.localhost:{target.httpd.server_port}"
        routes = {
            "/start": ("html", page_html("""
                <form action="/results" method="get">
                  <label>Search <input type="search" name="q"></label>
                </form>
            """)),
            "/results": ("sequence", [
                ("html", page_html("<h1>Results</h1>")),
                ("redirect", target_base + "/landing"),
            ]),
        }
        with PolicyServer(routes) as source:
            source_base = f"http://foo.localhost:{source.httpd.server_port}"
            allow = r"^https?://[a-z0-9-]+\.localhost:\d+/"
            cfg = cfg_for(source_base, allow=allow, probe_terms=["atlas"])
            result = run_crawl(source_base, cfg)
            result_hits = [path for path in source.paths if path.startswith("/results")]
            assert len(result_hits) == 2  # once by the probe, once by the landing revisit
            assert "/landing" not in target.paths
            assert result["probes"] and "landed_url" not in result["probes"][0]
            assert target_base + "/landing" not in {page["url"] for page in result["pages"]}


def test_blocked_probe_subframe_stays_diagnostic_without_rejecting_landing():
    with PolicyServer({"/frame": ("html", page_html("<h1>Frame</h1>"))}) as target:
        results = page_html(f'<h1>Results</h1><iframe src="{target.url}/frame"></iframe>')
        routes = {
            "/start": ("html", page_html("""
                <form action="/results" method="get">
                  <label>Search <input type="search" name="q"></label>
                </form>
            """)),
            "/results": ("html", results),
        }
        with PolicyServer(routes) as server:
            result = run_crawl(server.url, cfg_for(server.url, probe_terms=["atlas"]))
            assert result["probes"]
            probe = result["probes"][0]
            assert probe.get("landed_url") == server.url + "/results?q=atlas"
            assert target.url + "/frame" in probe.get("blocked_documents", [])
            assert target.paths == []
            assert server.url + "/results?q=atlas" in {page["url"] for page in result["pages"]}


def test_popup_on_ordinary_visit_is_closed_before_network():
    routes = {
        "/start": ("html", page_html('<script>window.open("/popup", "popup")</script><h1>Main</h1>')),
        "/popup": ("html", page_html("<h1>Popup</h1>")),
    }
    with PolicyServer(routes) as server:
        result = run_crawl(server.url, cfg_for(server.url))
        assert "/popup" not in server.paths
        assert result["errors"] == []


def test_cross_origin_iframe_document_is_checked_before_network():
    with PolicyServer({"/frame": ("html", page_html("<h1>Frame</h1>"))}) as target:
        body = f'<h1>Main</h1><iframe src="{target.url}/frame"></iframe>'
        with PolicyServer({"/start": ("html", page_html(body))}) as main_server:
            result = run_crawl(main_server.url, cfg_for(main_server.url))
            assert result["errors"] == []
            assert "/frame" not in target.paths


def test_iframe_redirect_does_not_strip_seed_robots_exemption():
    routes = {
        "/start": ("html", page_html('<h1>Seed</h1><iframe src="/frame-redir"></iframe>')),
        "/frame-redir": ("redirect", "/frame-final"),
        "/frame-final": ("html", page_html("frame")),
    }
    robots = "User-agent: *\nDisallow: /start\n"
    with PolicyServer(routes, robots=robots) as server:
        result = run_crawl(server.url, cfg_for(server.url))
        assert result["errors"] == []
        assert server.url + "/start" in {page["url"] for page in result["pages"]}
        assert "/frame-final" in server.paths


def test_crawl_context_blocks_service_workers(monkeypatch):
    seen = {}

    class Page:
        def on(self, *_args):
            pass

    class Context:
        def new_page(self):
            return Page()

        def close(self):
            pass

    class Browser:
        def new_context(self, **kwargs):
            seen.update(kwargs)
            return Context()

    class Policy:
        def close(self):
            pass

    monkeypatch.setattr(crawl, "ctx_kwargs", dict)
    monkeypatch.setattr(crawl, "CrawlRequestPolicy", lambda *args, **kwargs: Policy())
    with crawl._crawl_page(Browser(), re.compile(r"^http://"), re.compile(r"(?!)"), None,
                           "http://example.com/start"):
        pass
    assert seen["service_workers"] == "block"


def test_origin_preserves_trailing_dns_dot_and_port_zero():
    assert crawl._origin("http://example.com./a") == ("http", "example.com.", 80)
    assert crawl._origin("http://example.com:0/a") == ("http", "example.com", 0)
    assert crawl._probe_site_key("http://127.0.0.1:0/a") == ("origin", "http", "127.0.0.1", 0)


class _AllowAllRobots:
    def allowed(self, _url):
        return True


def _landing_rejection(url, page_url):
    return crawl.probe_landing_rejection(url, page_url, re.compile(r"^https?://"), re.compile(r"(?!)"),
                                         _AllowAllRobots())


@pytest.mark.parametrize("page_url,landing_url", [
    ("https://foo.github.io/start", "https://bar.github.io/results"),
    ("https://foo.com.br/start", "https://bar.com.br/results"),
    ("https://foo.herokuapp.com/start", "https://bar.herokuapp.com/results"),
    ("https://example.com/start", "https://sub.example.com/results"),
])
def test_probe_boundary_is_exact_host_not_registrable_suffix(page_url, landing_url):
    assert _landing_rejection(landing_url, page_url) == "outside probe host"


@pytest.mark.parametrize("page_url,landing_url", [
    ("https://example.com/start", "https://example.com/results"),
    ("https://www.example.com/start", "https://example.com/results"),
    ("https://example.com/start", "https://www.example.com/results"),
])
def test_probe_boundary_allows_exact_host_and_www_variant(page_url, landing_url):
    assert _landing_rejection(landing_url, page_url) is None


def test_scripted_popup_navigation_is_blocked_before_redirect_chain(monkeypatch):
    monkeypatch.setattr(crawl.CrawlRequestPolicy, "_close_popup_page", lambda _self, _popup: None)
    seen = []
    guard = crawl.CrawlRequestPolicy._route_guard

    def spy(self, route):
        if route.request.is_navigation_request() and route.request.url.endswith("/popup-hop"):
            seen.append(route.request.url)
        return guard(self, route)

    monkeypatch.setattr(crawl.CrawlRequestPolicy, "_route_guard", spy)
    body = ('<script>const w = window.open("about:blank", "popup"); w.location = "/popup-hop";</script>'
            '<h1>Main</h1>')
    routes = {
        "/start": ("html", page_html(body)),
        "/popup-hop": ("redirect", "/logout"),
        "/logout": ("html", page_html("<h1>Logged out</h1>")),
    }
    with PolicyServer(routes) as server:
        result = run_crawl(server.url, cfg_for(server.url, deny=r"/logout(?:/|$|\?)"))
        assert result["errors"] == []
        assert seen == [server.url + "/popup-hop"]
        assert "/popup-hop" not in server.paths
        assert "/logout" not in server.paths


def test_cross_origin_iframe_inside_allow_list_is_blocked_before_network():
    with PolicyServer({"/frame": ("html", page_html("<h1>Frame</h1>"))}) as target:
        body = f'<h1>Main</h1><iframe src="{target.url}/frame"></iframe>'
        with PolicyServer({"/start": ("html", page_html(body))}) as main_server:
            cfg = cfg_for(main_server.url, allow=r"^http://127\.0\.0\.1:\d+/")
            result = run_crawl(main_server.url, cfg)
            assert result["errors"] == []
            assert target.paths == []


def test_same_origin_iframe_redirect_is_checked_through_redirect_completion():
    routes = {
        "/start": ("html", page_html('<h1>Main</h1><iframe src="/frame-hop"></iframe>')),
        "/frame-hop": ("redirect", "/logout"),
        "/logout": ("html", page_html("<h1>Logged out</h1>")),
    }
    with PolicyServer(routes) as server:
        result = run_crawl(server.url, cfg_for(server.url, deny=r"/logout(?:/|$|\?)"))
        assert result["errors"] == []
        assert "/frame-hop" in server.paths
        assert "/logout" not in server.paths


def test_blocked_login_subframe_does_not_raise_signed_out():
    routes = {
        "/start": ("html", page_html('<h1>Account</h1><iframe src="/login"></iframe>')),
        "/login": ("html", page_html('<form><input type="password" name="password"></form>')),
    }
    with PolicyServer(routes) as server:
        result = run_crawl(server.url, cfg_for(server.url, deny=auth.LOGGED_IN_DENY, signed_in=True))
        assert result["errors"] == []
        assert "/login" not in server.paths
        assert server.url + "/start" in {page["url"] for page in result["pages"]}
