"""Same-site fetch/XHR JSON capture, network_json(), and JSON-backed grounding. Offline localhost only."""
import http.server
import json
import threading
from pathlib import Path
from textwrap import dedent, indent
from types import SimpleNamespace
from urllib.parse import urlparse

import pytest

from atlas import runtime
from atlas import scriptgen as sg
from atlas.contract import StepSpec, validate_records_grounding

ATLAS = Path(__file__).resolve().parents[1]
RT_SOURCE = (ATLAS / "atlas" / "rt.py").read_text(encoding="utf-8")


class JsonPages(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _send(self, body, content_type):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/data.json":
            return self._send(json.dumps({"items": [{"title": "AJAX Alpha", "price": 51.77}]}), "application/json")
        if self.path == "/cross.json":
            return self._send(json.dumps({"items": [{"title": "Cross Only Secret", "price": 9.99}]}), "application/json")
        if self.path == "/large.json":
            return self._send(json.dumps({"blob": "x" * 300000}), "application/json")
        cross = getattr(self.server, "cross_base", "http://127.0.0.1:1")
        html = f"""<html><head><title>Dynamic shell</title></head><body><main>
<h1>Dynamic shell</h1><ul><li class="item"><span class="name">Alpha</span> <span class="price">12</span></li><li class="item"><span class="name">Beta</span> <span class="price">13</span></li></ul><table class="specs"><tr><th>Alpha</th><td>12</td></tr></table><button id="load">Load</button><button id="cross">Cross</button><button id="large">Large</button>
<script>
document.getElementById('load').addEventListener('click', () => fetch('/data.json').catch(() => {{}}));
document.getElementById('cross').addEventListener('click', () => fetch({(cross + '/cross.json')!r}).catch(() => {{}}));
document.getElementById('large').addEventListener('click', () => fetch('/large.json').catch(() => {{}}));
</script></main></body></html>"""
        return self._send(html, "text/html; charset=utf-8")


@pytest.fixture
def json_servers():
    main = http.server.ThreadingHTTPServer(("127.0.0.1", 0), JsonPages)
    cross = http.server.ThreadingHTTPServer(("127.0.0.1", 0), JsonPages)
    main.cross_base = f"http://127.0.0.1:{cross.server_port}"
    threads = [threading.Thread(target=server.serve_forever, daemon=True) for server in (main, cross)]
    for thread in threads:
        thread.start()
    try:
        yield SimpleNamespace(base=f"http://127.0.0.1:{main.server_port}",
                              cross_base=f"http://127.0.0.1:{cross.server_port}")
    finally:
        for server in (main, cross):
            server.shutdown()
            server.server_close()
        for thread in threads:
            thread.join()


def write_script(tmp_path, name, body):
    path = tmp_path / name
    source = RT_SOURCE + "\n\ndef run(page):\n" + indent(dedent(body).strip(), "    ") + "\n"
    path.write_text(source, encoding="utf-8")
    return str(path)


def record_spec():
    return StepSpec.from_task({
        "task": "Extract records", "site": "localhost", "start_url": "http://localhost/",
        "task_kind": "extract_records", "output_schema": {"fields": ["title", "price"]},
    })


def test_network_json_action_captures_records_and_grounding_accepts_same_site_json(tmp_path, json_servers):
    script = write_script(tmp_path, "ajax_records.py", f"""
        goto(page, {json_servers.base!r})
        data = network_json(page, 'data.json', action=lambda: page.click('#load'))
        return [{{'title': row['title'], 'price': str(row['price'])}} for row in data['items']]
    """)
    res = runtime.run_script(script)
    assert res["error"] is None
    assert res["answer"] == [{"title": "AJAX Alpha", "price": "51.77"}]
    assert any(entry.get("url", "").endswith("/data.json") and "json" in entry
               for entry in res.get("network_json") or [])

    host = urlparse(res["final_url"]).netloc
    assert sg.grounding(res, host, record_spec()) is None
    notes = "\n".join(res.get("grounding_notes") or [])
    assert "same-site JSON response" in notes and "/data.json" in notes and "AJAX Alpha" in notes
    assert any(row.get("kind", "").startswith("json:") and row.get("record_index") == 0
               for row in res.get("provenance") or [])


def test_read_list_captures_exact_record_provenance(tmp_path, json_servers):
    script = write_script(tmp_path, "read_list.py", f"""
        goto(page, {json_servers.base!r})
        return read_list(page, 'li.item', {{'title': ('.name', 'text'), 'price': ('.price', 'text')}})[:1]
    """)
    res = runtime.run_script(script)
    assert res["error"] is None
    assert res["answer"] == [{"title": "Alpha", "price": "12"}]
    alpha = next(row for row in res["provenance"] if row["raw"] == "Alpha")
    price = next(row for row in res["provenance"] if row["raw"] == "12")
    assert alpha["record_index"] == price["record_index"] == 0
    assert "Alpha" in alpha["record_excerpt"] and alpha["locator"]
    assert alpha["kind"] == "text" and alpha["title"] == "Dynamic shell"
    assert alpha["url"] == res["final_url"]
    host = urlparse(res["final_url"]).netloc
    assert sg.grounding(res, host, record_spec()) is None
    assert res["grounding_mode"] == "provenance"


def test_read_field_and_read_kv_capture_provenance(tmp_path, json_servers):
    script = write_script(tmp_path, "read_field_kv.py", f"""
        goto(page, {json_servers.base!r})
        return {{'heading': read_field(page, 'h1'), 'alpha': read_kv(page, 'table.specs', 'Alpha')}}
    """)
    res = runtime.run_script(script)
    assert res["error"] is None
    assert res["answer"] == {"heading": "Dynamic shell", "alpha": "12"}
    assert {row["kind"] for row in res["provenance"]} == {"text"}
    host = urlparse(res["final_url"]).netloc
    assert sg.grounding(res, host) is None
    assert res["grounding_mode"] == "provenance"


def test_hand_written_evaluate_uses_fallback_grounding(tmp_path, json_servers):
    script = write_script(tmp_path, "manual_evaluate.py", f"""
        goto(page, {json_servers.base!r})
        return page.evaluate("document.querySelector('.name').textContent")
    """)
    res = runtime.run_script(script)
    assert res["error"] is None and res["answer"] == "Alpha" and not res.get("provenance")
    host = urlparse(res["final_url"]).netloc
    assert sg.grounding(res, host) is None
    assert res["grounding_mode"] == "fallback"


def test_cross_site_json_never_grounds_a_value(tmp_path, json_servers):
    script = write_script(tmp_path, "cross_json.py", f"""
        goto(page, {json_servers.base!r})
        page.click('#cross')
        page.wait_for_timeout(1000)
        return 'done'
    """)
    res = runtime.run_script(script)
    assert res["error"] is None
    assert not any(entry.get("url", "").startswith(json_servers.cross_base) for entry in res.get("network_json") or [])

    res["answer"] = [{"title": "Cross Only Secret", "price": "9.99"}]
    host = urlparse(res["final_url"]).netloc
    why = sg.grounding(res, host, record_spec())
    assert why and "not grounded verbatim" in why

    # Defense in depth at the contract layer too: even a manually supplied cross-site capture is ignored.
    why = validate_records_grounding(
        [{"title": "Cross Only Secret"}], "", page_url="https://good.test/page",
        network_json=[{"url": "https://evil.test/cross.json", "status": 200,
                       "json": {"title": "Cross Only Secret"}}])
    assert why and "not grounded verbatim" in why

    why = validate_records_grounding(
        [{"title": "AJAX"}], "", page_url="https://good.test/page",
        network_json=[{"url": "https://good.test/data.json", "status": 200,
                       "json": {"title": "AJAX Alpha"}}])
    assert why and "not grounded verbatim" in why  # a substring of a JSON scalar is not the scalar value


def test_network_json_capture_is_truncated_at_the_body_bound(tmp_path, json_servers):
    script = write_script(tmp_path, "large_json.py", f"""
        goto(page, {json_servers.base!r})
        network_json(page, 'large.json', action=lambda: page.click('#large'))
        return 'done'
    """)
    res = runtime.run_script(script)
    assert res["error"] is None
    assert res.get("network_json_truncated") is True
    entry = next(entry for entry in res.get("network_json") or [] if entry.get("url", "").endswith("/large.json"))
    assert entry.get("truncated") is True and "json" not in entry
    assert len(entry.get("text") or "") <= 256 * 1024


def test_ast_guard_allows_network_json_helper():
    sg.guard("def run(page, params):\n"
             "    data = network_json(page, 'data.json', action=lambda: page.click('#load'))\n"
             "    return data")


def test_caller_supplied_fake_page_cannot_inject_network_json_evidence(tmp_path, json_servers):
    script = write_script(tmp_path, "fake_page_json.py", f"""
        goto(page, {json_servers.base!r})
        class FakePage:
            url = page.url
        try:
            network_json(FakePage(), 'fake.json', action=lambda: None, timeout_ms=50)
            return 'injected'
        except Exception:
            return 'refused'
    """)
    res = runtime.run_script(script)
    assert res["error"] is None
    assert res["answer"] == "refused"
    assert not any("fake.json" in str(entry.get("url") or "") for entry in res.get("network_json") or [])
