# task: How many pages (not counting subcategories) are in Wikipedia's 'English mathematicians' category?
# start_url: https://en.wikipedia.org/wiki/Category:English_mathematicians
import re

START_URL = 'https://en.wikipedia.org/wiki/Category:English_mathematicians'


def run(page) -> str:
    page.goto(START_URL)
    summary = page.locator('#mw-pages > p').first.inner_text(timeout=15000)
    match = re.search(r'out of\s+([\d,]+)\s+total', summary)
    if match is not None:
        return match.group(1).replace(',', '')
    return ''
