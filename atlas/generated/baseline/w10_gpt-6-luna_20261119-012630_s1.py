# task: How many pages (not counting subcategories) are in Wikipedia's 'English mathematicians' category?
# start_url: https://en.wikipedia.org/wiki/Category:English_mathematicians
import re

def run(page) -> str:
    page.goto('https://en.wikipedia.org/wiki/Category:English_mathematicians')
    text = page.locator('#mw-pages > p').inner_text()
    match = re.search(r'The following\s+([\d,]+)\s+pages are in this category', text)
    return match.group(1).replace(',', '') if match else ''
