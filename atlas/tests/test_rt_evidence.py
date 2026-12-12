"""Warm-worker evidence helper injection checks."""
from __future__ import annotations

import http.server
import json
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from atlas import runtime


class EvidenceHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path == "/data.json":
            body = json.dumps({"items": [{"title": "AJAX Alpha"}]}).encode("utf-8")
            content_type = "application/json"
        else:
            body = b"""<html><body><div id='price'>$10.00</div><button id='load'>load</button>
<script>document.getElementById('load').onclick = () => fetch('/data.json')</script>
</body></html>"""
            content_type = "text/html; charset=utf-8"
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture
def evidence_server():
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), EvidenceHandler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        yield SimpleNamespace(port=server.server_port, url=f"http://127.0.0.1:{server.server_port}")
        server.shutdown()
        thread.join(timeout=2)


@pytest.fixture
def fresh_worker_pool(monkeypatch):
    monkeypatch.setenv("ATLAS_WORKER", "1")
    monkeypatch.setenv("ATLAS_WORKERS", "1")
    monkeypatch.setenv("ATLAS_SANDBOX", "1")
    pool = runtime._Pool()
    monkeypatch.setattr(runtime, "WORKER", pool)
    yield pool
    pool.kill()


def test_warm_worker_injects_evidence_helpers_into_script_globals(tmp_path, evidence_server, fresh_worker_pool):
    script = tmp_path / "evidence_end_to_end.py"
    script.write_text(f"""def run(page):
    page.goto({evidence_server.url + '/'!r}, wait_until="domcontentloaded", timeout=5000)
    quote = page.locator('#price').inner_text()
    index = record_evidence(page, 'price row', quote)
    total = computed_answer('sum', [index], unit='$')
    data = network_json(page, 'data.json', action=lambda: page.click('#load'))
    return {{'total': total, 'title': data['items'][0]['title'],
            'helpers': [callable(record_evidence), callable(computed_answer), callable(network_json)]}}
""", encoding="utf-8")

    result = runtime.run_script(str(script), timeout=20, allowed_hosts=[evidence_server.url],
                                params={"__atlas_allowed_host": evidence_server.url})
    assert result["error"] is None
    assert result["answer"] == {"total": "$10.00", "title": "AJAX Alpha", "helpers": [True, True, True]}
    assert any(entry.get("label") == "price row" and "$10.00" in str(entry.get("quote"))
               for entry in result.get("evidence") or [])
    assert any(entry.get("url", "").endswith("/data.json") for entry in result.get("network_json") or [])
