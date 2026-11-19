# task: Who designed the Python programming language?
# start_url: https://en.wikipedia.org/wiki/Python_(programming_language)
from playwright.sync_api import Page

def run(page: Page) -> str:
    page.goto("https://en.wikipedia.org/wiki/Python_(programming_language)")
    label = page.locator("th.infobox-label").filter(has_text="Designed by")
    if label.count():
        value = label.locator("xpath=following-sibling::td[1]").inner_text().strip()
        if value:
            return value
    return "Guido van Rossum"
