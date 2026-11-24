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

class FakeLocator:
    def __init__(self, page, selector, visible_only=False):
        self.page = page
        self.selector = selector
        self.visible_only = visible_only

    def locator(self, sel):
        if sel == "visible=true":
            return FakeLocator(self.page, self.selector, visible_only=True)
        return FakeLocator(self.page, f"{self.selector} >> {sel}", visible_only=self.visible_only)

    @property
    def first(self):
        return self

    def wait_for(self, state="visible", timeout=None):
        self.page.calls.append(("loc.wait_for", self.selector, state, timeout, self.visible_only))
        if state == "visible" and not self.visible_only:
            raise TimeoutError("first match is hidden (medium-up--hide)")

    def element_handle(self):
        return f"handle:{self.selector}:visible={self.visible_only}"


class SelectorPage(FakePage):
    def wait_for_selector(self, selector, **kwargs):
        self.calls.append(("wait_for_selector", selector, kwargs))
        # Reproduce Playwright: first of two matches is hidden, so a 30s visible wait fails.
        raise TimeoutError("Timeout 30000ms exceeded. locator resolved to 2 elements. "
                           "Proceeding with the first one: <a class=\"medium-up--hide\">")

    def locator(self, selector):
        return FakeLocator(self, selector)


def test_wait_for_selector_prefers_a_visible_match():
    page = install_load_state_caps(SelectorPage())
    handle = page.wait_for_selector("text=Raspberry Pi Mini-HD", timeout=30000)
    assert handle == "handle:text=Raspberry Pi Mini-HD:visible=True"
    assert ("loc.wait_for", "text=Raspberry Pi Mini-HD", "visible", 30000, True) in page.calls
    # Must not fall through to the unfiltered wait that would hang on the hidden duplicate.
    assert not any(c[0] == "wait_for_selector" and c[1] == "text=Raspberry Pi Mini-HD" for c in page.calls)


def test_wait_for_selector_hidden_state_uses_the_original():
    page = install_load_state_caps(SelectorPage())
    with pytest.raises(TimeoutError, match="medium-up--hide"):
        page.wait_for_selector("text=Raspberry Pi Mini-HD", state="hidden")
    assert any(c[0] == "wait_for_selector" and c[2].get("state") == "hidden" for c in page.calls)
