"""A long page must not be read while a placeholder line is about to be replaced."""
import http.server
import threading
import time

from atlas.compass.pageweb import Web, _placeholder_line, _settle


def test_placeholder_lines_are_only_the_stand_in_itself():
    assert _placeholder_line("Loading")
    assert _placeholder_line("Loading…")
    assert _placeholder_line("intro\n—\nmore")
    assert _placeholder_line("Please wait...")
    assert _placeholder_line("Please wait…")
    assert _placeholder_line("...")
    assert _placeholder_line("…")
    assert _placeholder_line("n/a")
    assert not _placeholder_line(".")
    assert not _placeholder_line("..")
    assert not _placeholder_line("Please wait..")
    assert not _placeholder_line("na")
    assert not _placeholder_line("0")
    assert not _placeholder_line("Alpha costs 5")
    assert not _placeholder_line("Loading the catalogue")
    assert _placeholder_line("Name\t—")
    assert _placeholder_line("Name\tLoading")
    assert not _placeholder_line("Name\t0")
    assert not _placeholder_line("Name\t.")
    assert not _placeholder_line("Name\tAlpha")


class _Page:
    def __init__(self, text_at):
        self.text_at = text_at
        self.started = time.monotonic()
        self.last = ""

    def evaluate(self, _js):
        self.last = self.text_at(time.monotonic() - self.started)
        return [len(self.last), True, self.last]

    def wait_for_timeout(self, ms):
        time.sleep(ms / 1000)


def _long(line: str) -> str:
    # Long enough to leave the short-page wait, not so long that the quiet period is halved.
    return ("word " * 80) + "\n" + line


def test_a_same_length_swap_is_what_gets_read():
    """Loading and Fetched are the same length, so a size-only wait would return the placeholder.

    The swap is at 0.50s and the quiet period is 300ms, so a correct wait ends soon after 0.80s.
    Returning at the swap, or holding out the 2s cap, both fail.
    """
    def text_at(elapsed):
        return _long("Loading" if elapsed < 0.50 else "Fetched")

    page = _Page(text_at)
    started = time.monotonic()
    _settle(page, quiet_ms=300, most_s=4.0)
    elapsed = time.monotonic() - started
    assert "Fetched" in page.last
    assert "Loading" not in page.last.splitlines()[-1]
    assert elapsed >= 0.75
    assert elapsed < 1.5


def test_a_placeholder_that_never_changes_is_kept_without_waiting_the_whole_budget():
    page = _Page(lambda _elapsed: _long("—"))
    started = time.monotonic()
    _settle(page, quiet_ms=200, most_s=6.0)
    elapsed = time.monotonic() - started
    assert page.last.endswith("—")
    assert 1.6 < elapsed < 3.0


def test_a_page_with_no_placeholder_is_not_held():
    page = _Page(lambda _elapsed: _long("Alpha"))
    started = time.monotonic()
    _settle(page, quiet_ms=200, most_s=6.0)
    assert time.monotonic() - started < 1.0
    assert page.last.endswith("Alpha")


def test_a_short_page_still_waits_out_its_budget():
    page = _Page(lambda _elapsed: "short")
    started = time.monotonic()
    _settle(page, quiet_ms=100, most_s=0.6)
    elapsed = time.monotonic() - started
    assert elapsed >= 0.55
    assert elapsed < 1.2


def test_a_placeholder_hold_cannot_outlast_a_shorter_budget():
    page = _Page(lambda _elapsed: _long("Loading"))
    started = time.monotonic()
    _settle(page, quiet_ms=100, most_s=0.7)
    elapsed = time.monotonic() - started
    assert 0.65 <= elapsed < 1.2


def test_a_zero_line_is_not_held():
    page = _Page(lambda _elapsed: _long("0"))
    started = time.monotonic()
    _settle(page, quiet_ms=200, most_s=6.0)
    assert time.monotonic() - started < 1.0


class _SwapHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        words = "<p>" + ("word " * 80) + "</p>"
        if self.path.startswith("/cell"):
            body = (
                "<html><body>" + words + "<table><tr><td>Name</td><td id=slot>—</td></tr></table>"
                "<script>setTimeout(() => { document.getElementById('slot').textContent = 'Fetched' }, 400)"
                "</script></body></html>"
            )
        else:
            body = (
                "<html><body>" + words + "<p id=slot>Loading</p>"
                "<script>setTimeout(() => { document.getElementById('slot').textContent = 'Fetched' }, 400)"
                "</script></body></html>"
            )
        body = body.encode()
        self.send_response(200)
        self.send_header("content-type", "text/html; charset=utf-8")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def test_a_rendered_page_is_read_after_the_same_length_swap():
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _SwapHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_port}/swap"
    web = Web(f"open {url}")
    try:
        page = web.get(url, render=True)
        assert page.rendered
        assert "Fetched" in page.text
        assert all(line.strip() != "Loading" for line in page.text.splitlines())
        cell = web.get(url.rsplit("/", 1)[0] + "/cell", render=True)
        assert "Fetched" in cell.text
        assert "—" not in cell.text
    finally:
        web.close()
        server.shutdown()
        server.server_close()
        thread.join()
