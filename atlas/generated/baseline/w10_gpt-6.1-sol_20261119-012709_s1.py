# task: How many pages (not counting subcategories) are in Wikipedia's 'English mathematicians' category?
# start_url: https://en.wikipedia.org/wiki/Category:English_mathematicians
import re

START_URL = "https://en.wikipedia.org/wiki/Category:English_mathematicians"

def run(page) -> str:
    page.goto(START_URL)
    text = page.locator('#mw-pages').inner_text()
    match = re.search(r'out of\s+([\d,]+)\s+total', text)
    if not match:
        match = re.search(r'The following\s+([\d,]+)\s+pages', text)
    if match:
        return match.group(1).replace(',', '')
    return str(page.locator('#mw-pages .mw-category-group li').count())
