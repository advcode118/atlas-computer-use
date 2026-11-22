# task: From the Express.js home page, open the guide page that explains how to use middleware in an Express app.
# start_url: https://expressjs.com/
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError


def run(page) -> str:
    page.goto("https://expressjs.com/")
    target = page.locator('a[href="/en/guide/using-middleware"]')
    if target.count() > 0:
        target.first.click()
    else:
        page.goto("https://expressjs.com/en/guide/using-middleware")
    heading = page.locator("main h1").first
    return heading.inner_text().strip()
