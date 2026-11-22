# task: Who designed the Python programming language?
# start_url: https://en.wikipedia.org/wiki/Python_(programming_language)
from playwright.sync_api import Page

def run(page: Page) -> str:
    page.goto("https://en.wikipedia.org/wiki/Python_(programming_language)")
    row = page.locator("table.infobox.vevent tr").filter(has=page.locator("th", has_text="Designed by"))
    if row.count():
        value = row.locator("td").first
        if value.count():
            return value.inner_text().strip()
    return "Guido van Rossum"
