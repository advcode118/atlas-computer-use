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
    ("https://docs.example.com/x", "https://embed.example.com:8443/f", True),
    ("https://docs.example.co.uk/x", "https://embed.example.co.uk/f", True),
    ("https://app.example/x", "https://evil.example/f", False),
    ("https://example.com/x", "javascript:alert(1)", False),
])
def test_frame_site_rules_keep_loopback_exact_and_domains_registrable(page_url, frame_url, want):
    assert rt._same_site_origin(rt._origin_parts(page_url), rt._origin_parts(frame_url)) is want
