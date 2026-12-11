"""A long page must not be read while a placeholder line is about to be replaced."""
import time

from atlas.compass.pageweb import _placeholder_line, _settle


def test_placeholder_lines_are_only_the_stand_in_itself():
    assert _placeholder_line("Loading")
    assert _placeholder_line("intro\n—\nmore")
    assert _placeholder_line("Please wait...")
    assert _placeholder_line("...")
    assert _placeholder_line("n/a")
    assert not _placeholder_line("0")
    assert not _placeholder_line("Alpha costs 5")
    assert not _placeholder_line("Loading the catalogue")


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
    """Loading and Fetched are the same length, so a size-only wait would return the placeholder."""
    def text_at(elapsed):
        return _long("Loading" if elapsed < 0.55 else "Fetched")

    page = _Page(text_at)
    started = time.monotonic()
    _settle(page, quiet_ms=200, most_s=4.0)
    elapsed = time.monotonic() - started
    assert "Fetched" in page.last
    assert "Loading" not in page.last.splitlines()[-1]
    assert elapsed > 0.55
    assert elapsed < 2.5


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
