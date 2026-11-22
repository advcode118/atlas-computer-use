# task: What is the first section heading after the introduction in the Wikipedia article on Tokyo?
# start_url: https://en.wikipedia.org/wiki/Tokyo
from urllib.parse import quote

def run(page) -> str:
    page.goto("https://en.wikipedia.org/wiki/Tokyo")
    heading = page.locator("#mw-content-text .mw-parser-output > h2").first
    return heading.inner_text().strip()
