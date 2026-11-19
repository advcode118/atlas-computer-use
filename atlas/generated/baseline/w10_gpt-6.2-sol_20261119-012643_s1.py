# task: How many pages (not counting subcategories) are in Wikipedia's 'English mathematicians' category?
# start_url: https://en.wikipedia.org/wiki/Category:English_mathematicians
import re

START_URL = 'https://en.wikipedia.org/wiki/Category:English_mathematicians'


def run(page) -> str:
    page.goto(START_URL, wait_until='domcontentloaded', timeout=30000)
    summary = page.locator('#mw-pages > p').first.inner_text(timeout=15000)
    total = re.search(r'out of\s+([\d,]+)\s+total', summary)
    if total:
        return total.group(1).replace(',', '')
    count = re.search(r'following\s+([\d,]+)\s+pages?', summary)
    if count:
        return count.group(1).replace(',', '')
    raise ValueError('Could not find the category page count')
