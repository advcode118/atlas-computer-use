# task: From the fish shell home page, open the getting-started guide for new users in the current documentation.
# start_url: https://fishshell.com/
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

def run(page) -> str:
    page.goto("https://fishshell.com/")
    link = page.locator("a.btn.tutorial-link")
    link.click()
    page.wait_for_load_state("domcontentloaded")
    heading = page.locator("h1").first
    return heading.inner_text().strip() if heading.count() else page.title().strip()
