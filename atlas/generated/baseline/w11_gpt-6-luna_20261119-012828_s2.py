# task: What is the first section heading after the introduction in the Wikipedia article on Tokyo?
# start_url: https://en.wikipedia.org/wiki/Tokyo
from urllib.parse import quote

def run(page) -> str:
    page.goto("https://en.wikipedia.org/wiki/Tokyo")
    heading = page.locator("#Etymology")
    if heading.count() > 0:
        return heading.inner_text().strip()
    return page.locator("#mw-content-text h2").first.inner_text().strip()
