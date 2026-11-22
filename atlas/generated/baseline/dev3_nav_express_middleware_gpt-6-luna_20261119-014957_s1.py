# task: From the Express.js home page, open the guide page that explains how to use middleware in an Express app.
# start_url: https://expressjs.com/
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError


def run(page) -> str:
    page.goto("https://expressjs.com/")
    link = page.locator('a[href*="/guide/using-middleware"]').first
    if link.count():
        link.click()
    else:
        page.goto("https://expressjs.com/en/guide/using-middleware")
    heading = page.locator("h1").first
    heading.wait_for()
    return heading.inner_text().strip()
