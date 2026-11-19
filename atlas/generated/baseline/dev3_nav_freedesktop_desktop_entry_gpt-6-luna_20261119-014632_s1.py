# task: From the freedesktop.org specifications index, open the latest version of the specification for .desktop application launcher files.
# start_url: https://specifications.freedesktop.org/
import re
from urllib.parse import urljoin

def run(page) -> str:
    page.goto("https://specifications.freedesktop.org/")
    link = page.locator('a[href*="desktop-entry/latest"]').first
    if link.count():
        link.click()
        page.wait_for_load_state("domcontentloaded")
    for selector in ("h1", "main h2", "h2"):
        heading = page.locator(selector).first
        if heading.count() and heading.is_visible():
            text = heading.inner_text().strip()
            if text:
                return text
    return page.title().strip()
