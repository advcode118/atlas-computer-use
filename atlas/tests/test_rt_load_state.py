"""networkidle on tracker-heavy pages must not hang the default 30s timeout."""
from __future__ import annotations

import pytest

from atlas.rt import NETWORKIDLE_CAP_MS, install_load_state_caps
from atlas.scriptgen import GuardError, WRITER, guard


class TimeoutError(Exception):
    """Named like Playwright's timeout so the wrapper recognizes it."""


class FakePage:
    def __init__(self):
        self.calls = []

    def wait_for_load_state(self, state="load", timeout=None, **kwargs):
        self.calls.append(("wait", state, timeout))
        if state == "networkidle":
            raise TimeoutError(f"Timeout {timeout or 30000}ms exceeded.\n  \"load\" event fired")
        return f"ok:{state}"

    def goto(self, url, wait_until="load", timeout=None, **kwargs):
        self.calls.append(("goto", url, wait_until, timeout))
        if wait_until == "networkidle":
            raise TimeoutError("Timeout 30000ms exceeded")
        return f"nav:{url}:{wait_until}"


def test_networkidle_wait_is_capped_and_does_not_raise():
    page = install_load_state_caps(FakePage(), cap_ms=6000)
    assert page.wait_for_load_state("networkidle") is None
    waits = [c for c in page.calls if c[0] == "wait"]
    assert waits[0][1] == "networkidle" and waits[0][2] == 6000
    # After the capped timeout, settle on the DOM rather than failing the script.
    assert ("wait", "domcontentloaded", 6000) in waits


def test_explicit_long_networkidle_timeout_is_still_capped():
    page = install_load_state_caps(FakePage(), cap_ms=6000)
    page.wait_for_load_state("networkidle", timeout=30000)
    assert page.calls[0] == ("wait", "networkidle", 6000)


def test_positional_networkidle_timeout_is_capped():
    page = install_load_state_caps(FakePage(), cap_ms=6000)
    page.wait_for_load_state("networkidle", 30000)
    assert page.calls[0] == ("wait", "networkidle", 6000)


def test_domcontentloaded_and_load_waits_are_unchanged():
    page = install_load_state_caps(FakePage())
    assert page.wait_for_load_state("domcontentloaded", timeout=20000) == "ok:domcontentloaded"
    assert page.wait_for_load_state("load", timeout=15000) == "ok:load"
    assert page.calls == [
        ("wait", "domcontentloaded", 20000),
        ("wait", "load", 15000),
    ]


def test_non_timeout_networkidle_errors_still_raise():
    class BoomPage(FakePage):
        def wait_for_load_state(self, state="load", timeout=None, **kwargs):
            self.calls.append(("wait", state, timeout))
            if state == "networkidle":
                raise RuntimeError("context was destroyed")
            return f"ok:{state}"

    page = install_load_state_caps(BoomPage())
    with pytest.raises(RuntimeError, match="destroyed"):
        page.wait_for_load_state("networkidle")


def test_goto_networkidle_uses_domcontentloaded_and_does_not_raise():
    page = install_load_state_caps(FakePage(), cap_ms=6000)
    assert page.goto("https://thepihut.com/cart", wait_until="networkidle") == "nav:https://thepihut.com/cart:domcontentloaded"
    assert page.calls[0] == ("goto", "https://thepihut.com/cart", "domcontentloaded", None)
    assert page.calls[1][0:2] == ("wait", "networkidle")
    assert page.calls[1][2] == 6000


def test_goto_domcontentloaded_is_unchanged():
    page = install_load_state_caps(FakePage())
    assert page.goto("https://thepihut.com/cart", wait_until="domcontentloaded", timeout=30000) == (
        "nav:https://thepihut.com/cart:domcontentloaded"
    )
    assert page.calls == [("goto", "https://thepihut.com/cart", "domcontentloaded", 30000)]


def test_default_cap_matches_search_form():
    assert NETWORKIDLE_CAP_MS == 6000

def test_writer_tells_the_model_not_to_wait_for_networkidle():
    assert 'page.wait_for_load_state("networkidle")' not in WRITER
    assert 'wait_for_load_state("networkidle")' not in WRITER
    assert 'wait_for_load_state("domcontentloaded")' in WRITER
    assert "wait_for_selector" in WRITER
    assert "Do not wait for" in WRITER and "networkidle" in WRITER
    assert "never a checkout, pay or confirm button" in WRITER


def test_guard_still_rejects_a_checkout_selector():
    with pytest.raises(GuardError, match="never confirm"):
        guard("def run(page, params):\n    page.click('text=CHECKOUT')\n    return 1")


def test_guard_allows_reading_the_cart_without_checkout():
    guard(
        "def run(page, params):\n"
        "    goto(page, 'https://thepihut.com/cart')\n"
        "    page.wait_for_selector('css=.cart-total, text=Total', timeout=10000)\n"
        "    return {'item_name': read_field(page, '.name'), 'cart_total': read_field(page, '.total')}\n"
    )
