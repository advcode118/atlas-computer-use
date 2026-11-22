# task: From the Erlang/OTP documentation, open the first page of the Getting Started With Erlang user's guide.
# start_url: https://www.erlang.org/doc/
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

START_URL = "https://www.erlang.org/doc/"

def run(page) -> str:
    page.goto(START_URL)
    link = page.locator('a[href="https://www.erlang.org/doc/system/getting_started.html"]')
    if link.count() == 0:
        link = page.get_by_role("link", name="Getting Started With Erlang")
    link.first.click()
    heading = page.locator("h1").first
    heading.wait_for(state="visible")
    return heading.inner_text().strip()
