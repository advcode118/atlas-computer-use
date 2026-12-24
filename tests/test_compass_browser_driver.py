"""When what starts the browsers has died, the next task gets a new one."""
from __future__ import annotations

import pytest

from atlas.compass.pageweb import BrowserThread

pytestmark = pytest.mark.filterwarnings("ignore")


def test_a_new_driver_is_started_when_the_old_one_has_died():
    thread = BrowserThread()

    def dies(browser):
        browser.close()
        raise RuntimeError("gone")
    with pytest.raises(RuntimeError):
        thread.run(dies)
    start, calls = thread.choice.start, []

    class Choice:
        name, headless = "", True

        def start(self, pw):
            calls.append(pw)
            if len(calls) == 1:
                raise ConnectionError("the driver is dead")
            return start(pw)
    thread.choice = Choice()
    assert thread.run(lambda b: b.is_connected()) and len(calls) == 2 and calls[0] is not calls[1]


def test_a_browser_that_never_starts_fails_each_task_and_does_not_hang():
    class Choice:
        name, headless = "", True

        def start(self, pw):
            raise ConnectionError("no browser")
    thread = BrowserThread(Choice())
    for _ in range(2):
        with pytest.raises(ConnectionError):
            thread.run(lambda b: b, timeout=30)
