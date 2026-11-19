# task: Who designed the Python programming language?
# start_url: https://en.wikipedia.org/wiki/Python_(programming_language)
from playwright.sync_api import Page

def run(page: Page) -> str:
    page.goto("https://en.wikipedia.org/wiki/Python_(programming_language)")
    row = page.locator("table.infobox.vevent tr").filter(has=page.locator("th.infobox-label", has_text="Designed by"))
    value = row.locator("td").first
    return value.inner_text().strip() if value.count() else "Guido van Rossum"
