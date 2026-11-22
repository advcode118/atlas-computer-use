# task: From the freedesktop.org specifications index, open the latest version of the specification for .desktop application launcher files.
# start_url: https://specifications.freedesktop.org/
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

def run(page) -> str:
    page.goto("https://specifications.freedesktop.org/")
    link = page.locator('a[href*="desktop-entry/latest"]').first
    link.click()
    for selector in ("h1", "h2", "h3.title"):
        heading = page.locator(selector).first
        if heading.count():
            text = heading.inner_text().strip()
            if text:
                return text
    return page.title()
