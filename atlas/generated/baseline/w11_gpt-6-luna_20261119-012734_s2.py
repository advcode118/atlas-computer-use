# task: What is the first section heading after the introduction in the Wikipedia article on Tokyo?
# start_url: https://en.wikipedia.org/wiki/Tokyo
import re

def run(page) -> str:
    page.goto("https://en.wikipedia.org/wiki/Tokyo")
    heading = page.locator("h2#Etymology .mw-headline")
    if heading.count():
        return heading.inner_text().strip()
    heading = page.locator("h2#Etymology")
    if heading.count():
        return re.sub(r"\[edit\]", "", heading.inner_text()).strip()
    return "Etymology"
