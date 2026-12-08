"""Main-frame visited URL provenance: browser runs, chained sessions, receipts and HTTP replay."""
import http.server
import threading
from pathlib import Path
from textwrap import dedent, indent
from types import SimpleNamespace

import pytest

from atlas import compiled, contract, runtime, scriptgen

ATLAS = Path(__file__).resolve().parents[1]
RT_SOURCE = (ATLAS / "atlas" / "rt.py").read_text(encoding="utf-8")


class NavHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        page = self.path.split("?", 1)[0]
        if page == "/old":
            self.send_response(301)
            self.send_header("Location", "/b")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if page == "/a":
            html = '<html><body><main><h1>Page A</h1><a id="go-b" href="/b">B</a></main></body></html>'
        elif page == "/b":
            html = '<html><body><main><h1>Page B</h1><p>detail answer</p></main></body></html>'
        else:
            html = '<html><body><main><h1>Missing</h1></main></body></html>'
        body = html.encode("utf-8")
        self.send_response(200 if page in ("/a", "/b") else 404)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture
def nav_server():
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), NavHandler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{server.server_port}"
        yield SimpleNamespace(base=base, a=base + "/a", b=base + "/b")
        server.shutdown()
        thread.join()


def write_run_script(tmp_path, name, body):
    path = tmp_path / name
    source = RT_SOURCE + "\n\ndef run(page):\n" + indent(dedent(body).strip(), "    ") + "\n"
    path.write_text(source, encoding="utf-8")
    return str(path)


def test_browser_navigation_reports_ordered_page_urls(tmp_path, nav_server):
    script = write_run_script(tmp_path, "a_to_b.py", f"""
        goto(page, {nav_server.a!r})
        goto(page, {nav_server.b!r})
        return page.locator('h1').inner_text()
    """)
    res = runtime.run_script(script, allowed_hosts=[nav_server.base])
    assert res["error"] is None
    assert res["answer"] == "Page B"
    assert res["visited_urls"] == [nav_server.a, nav_server.b]


def test_same_host_301_records_pre_redirect_navigation_url(tmp_path, nav_server):
    old = nav_server.base + "/old"
    script = write_run_script(tmp_path, "redirect.py", f"""
        goto(page, {old!r})
        return page.locator('h1').inner_text()
    """)
    res = runtime.run_script(script, allowed_hosts=[nav_server.base])
    assert res["error"] is None
    assert res["answer"] == "Page B"
    assert res["visited_urls"] == [old, nav_server.b]


def test_receipt_redirect_provenance_excludes_offhost_and_subresource_urls():
    old = "https://www.boost.org/users/history/version_1_81_0.html"
    final = "https://www.boost.org/releases/1.81.0/"
    out = {"answer": "done", "verified": True, "ok_run": True, "shots": 1, "errors": [],
           "last_run": {"final_url": final, "visited_urls": [final],
                        "requests": [["GET", old, True, False], ["GET", final, True, False],
                                     ["GET", "https://evil.example/offhost", True, False],
                                     ["GET", "https://www.boost.org/static/site.css", False, False]],
                        "document_responses": [{"url": old, "status": 301}, {"url": final, "status": 200}]}}
    receipt = contract.receipt_from_solve({"task": "Extract", "site": "www.boost.org"}, out)
    assert receipt.evidence["visited_urls"] == [old, final]


def test_visited_urls_strip_fragments_and_remove_duplicates(tmp_path, nav_server):
    script = write_run_script(tmp_path, "fragments.py", f"""
        goto(page, {nav_server.a + '#one'!r})
        goto(page, {nav_server.b + '#detail'!r})
        goto(page, {nav_server.a + '#two'!r})
        goto(page, {nav_server.b + '#end'!r})
        return 'done'
    """)
    res = runtime.run_script(script, allowed_hosts=[nav_server.base])
    assert res["error"] is None
    assert res["visited_urls"] == [nav_server.a, nav_server.b]
    assert all("#" not in url for url in res["visited_urls"])


def test_visited_urls_are_capped_and_keep_start_and_final(tmp_path, nav_server):
    script = write_run_script(tmp_path, "cap.py", f"""
        for i in range(55):
            goto(page, {nav_server.base!r} + '/cap' + str(i))
        return 'done'
    """)
    res = runtime.run_script(script, allowed_hosts=[nav_server.base])
    assert res["error"] is None
    assert len(res["visited_urls"]) == 50
    assert res["visited_urls"][0] == nav_server.base + "/cap0"
    assert res["visited_urls"][-1] == nav_server.base + "/cap54"
    assert res["visited_urls"][-2] == nav_server.base + "/cap48"


def test_chained_session_records_starting_page_and_only_this_steps_navigations(tmp_path, nav_server):
    first_script = write_run_script(tmp_path, "session_first.py", f"""
        goto(page, {nav_server.a!r})
        return 'first'
    """)
    second_script = write_run_script(tmp_path, "session_second.py", f"""
        started = page.url
        goto(page, {nav_server.b!r})
        return started
    """)
    third_script = write_run_script(tmp_path, "session_third.py", """
        return page.url
    """)
    session_id = "visited-url-session"
    try:
        first = runtime.run_script(first_script, session_id=session_id, allowed_hosts=[nav_server.base])
        assert first["error"] is None
        assert first["visited_urls"] == [nav_server.a]

        second = runtime.run_script(second_script, session_id=session_id, allowed_hosts=[nav_server.base])
        assert second["error"] is None
        assert second["answer"] == nav_server.a
        assert second["visited_urls"] == [nav_server.a, nav_server.b]

        third = runtime.run_script(third_script, session_id=session_id, allowed_hosts=[nav_server.base])
        assert third["error"] is None
        assert third["answer"] == nav_server.b
        assert third["visited_urls"] == [nav_server.b]
    finally:
        runtime.close_session(session_id)


def test_receipt_evidence_carries_visited_urls_through_solve_step(monkeypatch):
    a = "http://127.0.0.1/a"
    b = "http://127.0.0.1/b"

    def fake_solve_script(task_dict, *args, **kwargs):
        return {"answer": "detail answer", "ok_run": True, "verified": True, "shots": 1, "errors": [],
                "llm_calls": 0.0, "usd": 0.0, "latency_s": 0.0, "timing_s": {},
                "last_run": {"answer": "detail answer", "final_url": b, "visited_urls": [a, b]}}

    monkeypatch.setattr(scriptgen, "solve_script", fake_solve_script)
    receipt = scriptgen.solve_step({"task": "Extract the detail", "site": "127.0.0.1", "id": "nav-step"}, "model")
    assert receipt.evidence["visited_urls"] == [a, b]


def test_receipt_merges_visited_url_sources_in_order():
    a = "https://example.test/a"
    b = "https://example.test/b"
    c = "https://example.test/c"
    out = {"answer": "done", "verified": True, "ok_run": True, "shots": 1, "errors": [],
           "visited_urls": [b, c], "last_run": {"final_url": c, "visited_urls": [a, b]}}
    receipt = contract.receipt_from_solve({"task": "Extract", "site": "example.test"}, out)
    assert receipt.evidence["visited_urls"] == [a, b, c]


def test_compiled_replay_reports_fetched_urls(monkeypatch):
    hop = "https://example.test/results#q"
    final = "https://example.test/detail#section"

    def fake_fetch(url, timeout=15.0):
        if url.startswith("https://example.test/results"):
            return ('<html><body><a href="/detail">Detail</a></body></html>', url, 200)
        return ('<html><head><title>Detail</title></head><body><div id="answer"><p>detail answer</p></div>'
                '</body></html>', url, 200)

    monkeypatch.setattr(compiled, "fetch", fake_fetch)
    monkeypatch.setenv("ATLAS_HTTP_WIDE", "1")
    entry = {"url": final, "final_url": final, "answer": "detail answer",
             "selector": {"id": "answer", "steps": [["p", []]]}, "hops": [hop]}
    res = compiled.replay(entry)
    assert res["error"] is None
    assert res["visited_urls"] == ["https://example.test/results", "https://example.test/detail"]

    plain = {k: v for k, v in entry.items() if k != "hops"}
    res = compiled.replay(plain)
    assert res["error"] is None
    assert res["visited_urls"] == ["https://example.test/detail"]
