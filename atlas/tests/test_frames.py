"""Offline checks for grounding answers in same-site frames without trusting cross-origin embeds."""
import functools
import http.server
import threading
from pathlib import Path
from textwrap import dedent, indent
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import sync_playwright

from atlas import rt, scriptgen


class QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


@pytest.fixture
def serve_dir():
    running = []

    def serve(path: Path) -> str:
        handler = functools.partial(QuietHandler, directory=str(path))
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        running.append((server, thread))
        return f"http://127.0.0.1:{server.server_port}"

    yield serve
    for server, thread in running:
        server.shutdown()
        server.server_close()
        thread.join()


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        yield browser
        browser.close()


def run_guarded(browser, url, body):
    code = f"def run(page):\n    goto(page, {url!r})\n" + indent(dedent(body).strip(), "    ")
    scriptgen.guard(code)
    scope = {"goto": rt.goto}
    exec(code, scope)
    result = rt.run_in_browser(browser, scope["run"])
    assert result["error"] is None, result
    return result


def test_same_origin_and_srcdoc_iframe_text_grounds_answer(tmp_path, serve_dir, browser):
    (tmp_path / "same-frame.html").write_text(
        '<main><h2>Embedded frame</h2><p id="same-secret">Same-origin depot answer</p></main>',
        encoding="utf-8")
    (tmp_path / "index.html").write_text("""<main><h1>Top-level frame test</h1><p>Top-level only</p>
<iframe id="same" src="/same-frame.html"></iframe>
<iframe id="srcdoc" srcdoc="<script>Object.defineProperty(window,'origin',{value:'null'})</script><p id='srcdoc-secret'>Srcdoc inventory answer</p>"></iframe>
<iframe id="blank" src="about:blank"></iframe>
<iframe id="opaque" sandbox="allow-scripts" srcdoc="<p>Opaque sandbox secret</p>"></iframe>
</main>
<script>document.getElementById("blank").contentDocument.body.innerHTML = "<p id='blank-secret'>Blank frame answer</p>";</script>""", encoding="utf-8")
    base = serve_dir(tmp_path)

    result = run_guarded(browser, f"{base}/index.html", """
        return {
            "same": page.frame_locator("iframe#same").locator("#same-secret").inner_text(),
            "srcdoc": page.frame_locator("iframe#srcdoc").locator("#srcdoc-secret").inner_text(),
            "blank": page.frame_locator("iframe#blank").locator("#blank-secret").inner_text(),
        }
    """)

    assert result["answer"] == {
        "same": "Same-origin depot answer", "srcdoc": "Srcdoc inventory answer", "blank": "Blank frame answer",
    }
    assert "Same-origin depot answer" in result["frame_text"]
    assert "Srcdoc inventory answer" in result["frame_text"]
    assert "Blank frame answer" in result["frame_text"]
    assert "Opaque sandbox secret" not in result["frame_text"]
    assert any("Same-origin depot answer" in part for part in result["frame_texts"])
    assert any("Srcdoc inventory answer" in part for part in result["frame_texts"])
    assert any("Blank frame answer" in part for part in result["frame_texts"])
    assert all("Opaque sandbox secret" not in part for part in result["frame_texts"])
    page = scriptgen.page_text(result)
    assert "Same-origin depot answer" in page and "Srcdoc inventory answer" in page
    assert "Blank frame answer" in page
    assert scriptgen.grounding(result, urlsplit(base).netloc) is None
    observed = scriptgen.observe_text(result)
    assert "Frame text (same-site iframes):" in observed
    assert "Same-origin depot answer" in observed and "Srcdoc inventory answer" in observed


def test_cross_origin_iframe_text_does_not_ground(tmp_path, serve_dir, browser):
    parent_dir = tmp_path / "parent"
    child_dir = tmp_path / "child"
    parent_dir.mkdir()
    child_dir.mkdir()
    secret = "Cross-port depot secret"
    (child_dir / "frame.html").write_text(f'<main><p id="cross-secret">{secret}</p></main>', encoding="utf-8")
    child_base = serve_dir(child_dir)
    (parent_dir / "index.html").write_text(
        f'<main><h1>Parent only</h1><iframe src="{child_base}/frame.html"></iframe></main>', encoding="utf-8")
    base = serve_dir(parent_dir)

    result = run_guarded(browser, f"{base}/index.html", """
        return page.frame_locator("iframe").locator("#cross-secret").inner_text()
    """)

    assert result["answer"] == secret
    assert result["frame_text"] == ""
    assert secret not in scriptgen.page_text(result)
    error = scriptgen.grounding(result, urlsplit(base).netloc)
    assert error and "not verbatim on the final page" in error


def test_final_text_excludes_frame_text(tmp_path, serve_dir, browser):
    secret = "Final text frame secret"
    (tmp_path / "index.html").write_text(f"""<main><h1>Top-level page text</h1>
<iframe srcdoc="<p id='frame-secret'>{secret}</p>"></iframe>
</main>""", encoding="utf-8")
    base = serve_dir(tmp_path)

    result = run_guarded(browser, f"{base}/index.html", """
        return page.frame_locator("iframe").locator("#frame-secret").inner_text()
    """)

    assert "Top-level page text" in result["final_text"]
    assert secret not in result["final_text"]
    assert secret in result["frame_text"]


def test_frame_text_capped_at_50k(tmp_path, serve_dir, browser):
    big = "x" * 60000
    (tmp_path / "frame.html").write_text(f"<main><p>{big}</p></main>", encoding="utf-8")
    (tmp_path / "index.html").write_text('<main>top</main><iframe src="/frame.html"></iframe>', encoding="utf-8")
    base = serve_dir(tmp_path)

    result = run_guarded(browser, f"{base}/index.html", """
        return "done"
    """)

    assert len(result["frame_text"]) == 50000
    assert result["frame_texts"] == [big[:50000]]
    assert sum(len(part) for part in result["frame_texts"]) <= 50000


def test_cross_origin_srcdoc_cannot_spoof_inherited_origin(tmp_path, serve_dir, browser):
    parent_dir = tmp_path / "parent"
    child_dir = tmp_path / "child"
    parent_dir.mkdir()
    child_dir.mkdir()
    secret = "Nested cross-origin spoof secret"
    (child_dir / "frame.html").write_text("<p>placeholder</p>", encoding="utf-8")
    child_base = serve_dir(child_dir)
    (parent_dir / "index.html").write_text(
        f'<main>parent</main><iframe id="outer" src="{child_base}/frame.html"></iframe>', encoding="utf-8")
    base = serve_dir(parent_dir)
    srcdoc = (f"<script>Object.defineProperty(window,'origin',{{value:'{base}'}})</script>"
              f"<p id='nested-secret'>{secret}</p>")
    (child_dir / "frame.html").write_text(f'<iframe id="inner" srcdoc="{srcdoc}"></iframe>', encoding="utf-8")

    result = run_guarded(browser, f"{base}/index.html", """
        return page.frame_locator("iframe#outer").frame_locator("iframe#inner").locator("#nested-secret").inner_text()
    """)

    assert result["answer"] == secret
    assert result["frame_text"] == ""
    error = scriptgen.grounding(result, urlsplit(base).netloc)
    assert error and "not verbatim on the final page" in error


@pytest.mark.parametrize("page_url,frame_url,want", [
    ("http://127.0.0.1:1000/x", "http://127.0.0.1:1000/f", True),
    ("http://127.0.0.1:1000/x", "http://127.0.0.1:1001/f", False),
    ("http://127.0.0.1:1000/x", "http://localhost:1000/f", False),
    ("http://localhost:1000/x", "http://localhost:1000/f", True),
    ("http://[::1]:1000/x", "http://[::1]:1000/f", True),
    ("http://[::1]:1000/x", "http://[::1]:1001/f", False),
    ("http://example.com:80/x", "http://example.com/f", True),
    ("https://docs.example.com/x", "https://embed.example.com:8443/f", False),
    ("https://docs.example.co.uk/x", "https://embed.example.co.uk/f", False),
    ("https://app.example/x", "https://evil.example/f", False),
    ("https://example.com/x", "javascript:alert(1)", False),
])
def test_frame_site_rules_require_exact_origins(page_url, frame_url, want):
    assert rt._same_site_origin(rt._origin_parts(page_url), rt._origin_parts(frame_url)) is want



def test_private_suffix_and_scheme_mismatch_rejected():
    rejected = [
        ("https://docs.github.io/x", "https://catalog.github.io/f"),
        ("https://docs.example.co.uk/x", "https://embed.example.co.uk/f"),
        ("http://a.test/x", "https://a.test/f"),
        ("http://localhost.:8000/x", "http://localhost:8001/f"),
        ("http://localhost.:8000/x", "http://localhost:8000/f"),
        ("http://example.com./x", "http://example.com/f"),
        ("http://localhost:8000/x", "http://127.0.0.1:8000/f"),
    ]
    for page_url, frame_url in rejected:
        assert not rt._same_site_origin(rt._origin_parts(page_url), rt._origin_parts(frame_url))
    assert rt._same_site_origin(rt._origin_parts("http://example.com:80/x"), rt._origin_parts("http://example.com/f"))
    assert rt._same_site_origin(rt._origin_parts("https://example.com/x"), rt._origin_parts("https://example.com/f"))


def test_sandboxed_opaque_and_thenable_spoof_iframe_rejected(tmp_path, serve_dir, browser):
    parent_dir = tmp_path / "parent"
    child_dir = tmp_path / "child"
    parent_dir.mkdir()
    child_dir.mkdir()
    base = serve_dir(parent_dir)
    child_base = serve_dir(child_dir)
    opaque_secret = "Opaque sandboxed evidence secret"
    opaque_src_secret = "Opaque sandboxed src evidence secret"
    cross_secret = "Thenable spoof cross-origin secret"
    (parent_dir / "opaque-frame.html").write_text(f'<main><p>{opaque_src_secret}</p></main>', encoding="utf-8")
    (child_dir / "frame.html").write_text(f"""<script>
Object.defineProperty(window, 'origin', {{value: '{base}'}});
Object.prototype.then = function() {{ return '{base}'; }};
Array.prototype.map = function() {{ return []; }};
</script><main><p id="cross-secret">{cross_secret}</p></main>""", encoding="utf-8")
    srcdoc = (f"<script>Object.defineProperty(window,'origin',{{value:'{base}'}})</script>"
              f"<p id='opaque-secret'>{opaque_secret}</p>")
    (parent_dir / "index.html").write_text(f"""<main><h1>Parent only</h1>
<iframe id="opaque" sandbox="allow-scripts" srcdoc="{srcdoc}"></iframe>
<iframe id="opaque-src" sandbox="allow-scripts" src="/opaque-frame.html"></iframe>
<iframe id="spoof" src="{child_base}/frame.html"></iframe>
</main>""", encoding="utf-8")

    result = run_guarded(browser, f"{base}/index.html", """
        page.frame_locator("iframe#spoof").locator("#cross-secret").wait_for()
        page.wait_for_timeout(100)
        return "done"
    """)

    assert result["answer"] == "done"
    assert result["frame_text"] == ""
    assert result["frame_texts"] == []
    assert opaque_secret not in scriptgen.page_text(result)
    assert opaque_src_secret not in scriptgen.page_text(result)
    assert cross_secret not in scriptgen.page_text(result)


def test_cross_document_boundary_phrase_not_grounded(monkeypatch):
    res = {"answer": "North Harbor", "error": None, "final_url": "https://example.com/report",
           "final_text": "Depot report North", "frame_texts": ["Harbor inspection"], "frame_text": "Harbor inspection"}
    assert "not verbatim" in scriptgen.grounding(res, "example.com")
    assert scriptgen.grounding({**res, "answer": "Harbor"}, "example.com") is None

    quoted = {**res, "answer": "North"}
    scriptgen.apply_quote(quoted, {"answer_span": "North Harbor"})
    assert quoted["answer"] == "North"
    assert scriptgen.answer_window(res, 6000) == ""

    monkeypatch.setattr(scriptgen.llm, "call", lambda *a, **k: {
        "json": {"runs": [{"run": 1, "verdict": "pass", "answer_span": "North Harbor", "reason": "", "next": ""}]},
        "usd": 0, "latency_s": 0,
    })
    verdict = scriptgen.verify_batch([({"task": "Report the harbor", "id": "boundary"}, res)], "test-model")[0]
    assert verdict["verdict"] == "fail"
    assert "not this run's answer on its page" in verdict["reason"]


def test_mid_collection_navigation_discards_frame_evidence():
    main_url = "http://127.0.0.1:1000/index.html"
    origin = "http://127.0.0.1:1000"
    secret = "mid-collection frame secret"

    def tree(loader_id, url=main_url):
        return {"frame": {"id": "main", "loaderId": loader_id, "url": url, "securityOrigin": origin},
                "childFrames": [{"frame": {"id": "child", "parentId": "main", "loaderId": "child-loader",
                                           "url": "http://127.0.0.1:1000/frame", "securityOrigin": origin}}]}

    class Page:
        url = main_url

    class FakeCDP:
        def __init__(self, change=None):
            self.change = change
            self.tree_calls = 0

        def send(self, method, params=None):
            if method == "Page.getFrameTree":
                self.tree_calls += 1
                loader = "loader-2" if self.change == "loader" and self.tree_calls > 1 else "loader-1"
                url = "http://127.0.0.1:1000/other" if self.change == "url" and self.tree_calls > 1 else main_url
                return {"frameTree": tree(loader, url)}
            if method == "Page.createIsolatedWorld":
                return {"executionContextId": 7}
            if method == "Runtime.evaluate":
                if params["expression"] == "window.origin":
                    return {"result": {"value": origin}}
                return {"result": {"value": {"text": secret, "headings": []}}}
            raise AssertionError(method)

    main_state = rt._frame_state(tree("loader-1")["frame"])
    assert rt._same_site_frame_texts(Page(), FakeCDP(), main_state) == [secret]
    assert rt._same_site_frame_texts(Page(), FakeCDP(), main_state, "http://127.0.0.1:1000/other") == []
    assert rt._same_site_frame_texts(Page(), FakeCDP(change="loader"), main_state) == []
    assert rt._same_site_frame_texts(Page(), FakeCDP(change="url"), main_state) == []


def test_mid_observation_navigation_is_retried_once_and_rebound(tmp_path, serve_dir, browser, monkeypatch):
    (tmp_path / "index.html").write_text(
        "<title>Evidence title</title><main><h1>Evidence heading</h1><p>secret evidence</p></main>",
        encoding="utf-8")
    base = serve_dir(tmp_path)
    monkeypatch.setattr(rt, "PAGE_TEXT_JS", r"""() => {
  if (!window.__moved) {
    window.__moved = true;
    location.hash = "moved";
  }
  return {text: "secret evidence", headings: ["Evidence heading"]};
}""")
    url = f"{base}/index.html"
    code = f"def run(page):\n    goto(page, {url!r})\n    return 'secret evidence'"
    scriptgen.guard(code)
    scope = {"goto": rt.goto}
    exec(code, scope)

    result = rt.run_in_browser(browser, scope["run"])

    assert result["error"] is None
    assert result["final_url"].endswith("/index.html#moved")
    assert "secret evidence" in result["final_text"]
    assert result["final_title"] == "Evidence title"


def test_mid_observation_navigation_clears_all_observation_text(tmp_path, serve_dir, browser, monkeypatch):
    (tmp_path / "index.html").write_text(
        "<title>Evidence title</title><main><h1>Evidence heading</h1><p>secret evidence</p></main>",
        encoding="utf-8")
    base = serve_dir(tmp_path)
    monkeypatch.setattr(rt, "PAGE_TEXT_JS", r"""() => {
  window.__n = (window.__n || 0) + 1;
  location.hash = "moved" + window.__n;
  return {text: "secret evidence", headings: ["Evidence heading"]};
}""")
    url = f"{base}/index.html"
    code = f"def run(page):\n    goto(page, {url!r})\n    return 'secret evidence'"
    scriptgen.guard(code)
    scope = {"goto": rt.goto}
    exec(code, scope)

    result = rt.run_in_browser(browser, scope["run"])

    assert "OBSERVATION_NAVIGATION" in result["error"]
    assert result["final_text"] == ""
    assert result["full_text"] == ""
    assert result["final_title"] == ""
    assert result["frame_text"] == ""
    assert result["frame_texts"] == []


def test_cross_document_verifier_quote_rejects_production_verdict(tmp_path, monkeypatch):
    monkeypatch.setenv("ATLAS_LOOK", "0")
    monkeypatch.setenv("ATLAS_WRITES_PARALLEL", "1")
    monkeypatch.setattr(scriptgen, "OUT", tmp_path / "generated")
    m = {"site": "example.com", "base_url": "https://example.com/", "version": 1, "templates": []}
    monkeypatch.setattr(scriptgen.store, "get", lambda site: m)
    monkeypatch.setattr(scriptgen, "map_context", lambda *a: "MAP")
    monkeypatch.setattr(scriptgen, "final_template", lambda m, url: "report")

    def call(model, system, user, **kw):
        if system is scriptgen.WRITER:
            j = {"shape": "report the harbor", "params": {},
                 "code": "def run(page, params):\n    return 'North'"}
        else:
            j = {"verdict": "pass", "answer_span": "North Harbor", "reason": "", "next": ""}
        return {"json": j, "text": "", "usd": 0.0, "latency_s": 0.0}

    def execute(path, key=None, params=None, timeout=90):
        return {"answer": "North", "error": None, "final_url": "https://example.com/report",
                "final_text": "Depot report North", "frame_texts": ["Harbor inspection"],
                "frame_text": "Harbor inspection", "final_title": "Report"}

    monkeypatch.setattr(scriptgen.llm, "call", call)
    monkeypatch.setattr(scriptgen, "execute", execute)
    task = {"id": "boundary", "site": "example.com", "task": "Report the harbor.",
            "start_url": "https://example.com/"}

    out = scriptgen.solve_script(task, "fake", max_writes=1)

    assert out["verified"] is False
    assert out["answer"] is None
    assert any("not grounded in one evidence segment" in err for err in out["errors"])


def test_iframe_only_grounding_requires_exact_host_or_www_alias():
    res = {"answer": "Harbor", "error": None, "final_url": "https://catalog.github.io/report",
           "final_text": "Depot report", "frame_texts": ["Harbor inspection"], "frame_text": "Harbor inspection"}
    error = scriptgen.grounding(res, "docs.github.io")
    assert error and "grounded only in iframe text on a different host" in error
    assert scriptgen.grounding({**res, "final_url": "https://docs.github.io/report"}, "docs.github.io") is None
    assert scriptgen.grounding({**res, "final_url": "https://www.example.com/report"}, "example.com") is None


def test_post_apply_quote_wrong_host_iframe_replacement_rejected(tmp_path, monkeypatch):
    monkeypatch.setenv("ATLAS_LOOK", "0")
    monkeypatch.setenv("ATLAS_WRITES_PARALLEL", "1")
    monkeypatch.setattr(scriptgen, "OUT", tmp_path / "generated")
    m = {"site": "docs.github.io", "base_url": "https://docs.github.io/", "version": 1, "templates": []}
    monkeypatch.setattr(scriptgen.store, "get", lambda site: m)
    monkeypatch.setattr(scriptgen, "map_context", lambda *a: "MAP")
    monkeypatch.setattr(scriptgen, "final_template", lambda m, url: "report")

    def call(model, system, user, **kw):
        if system is scriptgen.WRITER:
            j = {"shape": "report the harbor", "params": {},
                 "code": "def run(page, params):\n    return 'North'"}
        else:
            j = {"verdict": "pass", "answer_span": "Harbor", "reason": "", "next": ""}
        return {"json": j, "text": "", "usd": 0.0, "latency_s": 0.0}

    def execute(path, key=None, params=None, timeout=90):
        return {"answer": "North", "error": None, "final_url": "https://catalog.github.io/report",
                "final_text": "Depot report North", "frame_texts": ["Harbor inspection"],
                "frame_text": "Harbor inspection", "final_title": "Report"}

    monkeypatch.setattr(scriptgen.llm, "call", call)
    monkeypatch.setattr(scriptgen, "execute", execute)
    task = {"id": "iframe-host", "site": "docs.github.io", "task": "Report the harbor.",
            "start_url": "https://docs.github.io/"}

    out = scriptgen.solve_script(task, "fake", max_writes=1)

    assert out["verified"] is False
    assert out["answer"] is None
    assert any("grounded only in iframe text on a different host" in err for err in out["errors"])


def verify_with_payload(monkeypatch, res, payload):
    monkeypatch.setattr(scriptgen.llm, "call", lambda *a, **k: {
        "json": payload, "text": "", "usd": 0.0, "latency_s": 0.0,
    })
    return scriptgen._verify({"task": "Report the answer.", "id": "quote"}, res, "fake",
                             lambda r, phase: None, {}, "test")


def test_verify_rejects_whitespace_only_scalar_quote(monkeypatch):
    res = {"answer": "North", "error": None, "final_url": "https://example.com/report",
           "final_text": "Depot report North", "final_title": "Report"}

    verdict = verify_with_payload(monkeypatch, res, {"verdict": "pass", "answer_span": " \n\t "})

    assert verdict["verdict"] == "fail"
    assert "whitespace-only" in verdict["reason"]


@pytest.mark.parametrize("answer_fields", [
    {"title": "Hamlet"},
    {"title": "Hamlet", "author": " \n\t "},
])
def test_verify_rejects_missing_or_blank_dict_field_quotes(monkeypatch, answer_fields):
    res = {"answer": {"title": "Hamlet", "author": "William Shakespeare"}, "error": None,
           "final_url": "https://example.com/hamlet", "final_text": "Hamlet William Shakespeare",
           "final_title": "Hamlet"}

    verdict = verify_with_payload(monkeypatch, res, {"verdict": "pass", "answer_fields": answer_fields})

    assert verdict["verdict"] == "fail"
    assert "missing or not grounded" in verdict["reason"]
    assert "author" in verdict["reason"]


def test_verify_accepts_exact_final_title_quote(monkeypatch):
    title = "Hamlet: Entire Play"
    res = {"answer": title, "error": None, "final_url": "https://example.com/hamlet",
           "final_text": "The complete works navigation", "final_title": title}

    verdict = verify_with_payload(monkeypatch, res, {"verdict": "pass", "answer_span": title})

    assert verdict["verdict"] == "pass"


def test_url_fragment_change_is_a_document_mismatch():
    frame = {"id": "main", "loaderId": "loader-1", "url": "https://example.com/report",
             "securityOrigin": "https://example.com"}
    before = rt._frame_state({**frame, "urlFragment": "#one"})
    after = rt._frame_state({**frame, "urlFragment": "#two"})
    assert rt._frame_full_url(before) == "https://example.com/report#one"
    assert not rt._same_top_document(before, after)


def test_blob_frame_url_is_rejected_before_probing_matching_security_origin():
    origin = "https://example.com"
    tree = {"frame": {"id": "main", "loaderId": "main-loader", "url": f"{origin}/index",
                      "securityOrigin": origin},
            "childFrames": [{"frame": {"id": "blob", "parentId": "main", "loaderId": "blob-loader",
                                       "url": f"blob:{origin}/uuid", "securityOrigin": origin}}]}

    class FakeCDP:
        def __init__(self):
            self.calls = []

        def send(self, method, params=None):
            self.calls.append(method)
            return {}

    cdp = FakeCDP()
    segments, _states = rt._collect_frame_segments(cdp, tree, rt._origin_parts(origin))

    assert segments == []
    assert cdp.calls == []


def test_blob_iframe_rejected_even_with_inherited_security_origin(tmp_path, serve_dir, browser):
    secret = "Blob inherited-origin evidence secret"
    (tmp_path / "index.html").write_text(f"""<main><h1>Parent only</h1><iframe id="blob"></iframe></main>
<script>
const blob = new Blob(['<main><p id="blob-secret">{secret}</p></main>'], {{type: 'text/html'}});
document.getElementById('blob').src = URL.createObjectURL(blob);
</script>""", encoding="utf-8")
    base = serve_dir(tmp_path)

    result = run_guarded(browser, f"{base}/index.html", """
        page.frame_locator("iframe#blob").locator("#blob-secret").wait_for()
        return "done"
    """)

    assert result["answer"] == "done"
    assert result["frame_text"] == ""
    assert result["frame_texts"] == []
    assert secret not in scriptgen.page_text(result)


def test_frame_budget_stops_evaluating_later_frames():
    origin = "http://127.0.0.1:1000"
    big = "x" * 50000

    def frame(frame_id, path):
        return {"id": frame_id, "parentId": "main", "loaderId": frame_id + "-loader",
                "url": f"{origin}/{path}", "securityOrigin": origin}

    tree = {"frame": {"id": "main", "loaderId": "main-loader", "url": f"{origin}/index",
                      "securityOrigin": origin},
            "childFrames": [{"frame": frame("one", "one")}, {"frame": frame("two", "two")}]}

    class FakeCDP:
        def __init__(self):
            self.evaluations = []

        def send(self, method, params=None):
            if method == "Page.createIsolatedWorld":
                return {"executionContextId": params["frameId"]}
            if method == "Runtime.evaluate":
                self.evaluations.append((params["contextId"], params["expression"]))
                if params["expression"] == "window.origin":
                    return {"result": {"value": origin}}
                return {"result": {"value": {"text": big, "headings": []}}}
            raise AssertionError(method)

    cdp = FakeCDP()
    segments, _states = rt._collect_frame_segments(cdp, tree, rt._origin_parts(origin))

    assert segments == [("one", big)]
    assert [frame_id for frame_id, _expr in cdp.evaluations] == ["one", "one"]
