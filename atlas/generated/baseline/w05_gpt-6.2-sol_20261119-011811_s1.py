# task: Find the Wikipedia article about the Rust programming language and tell me who designed it.
# start_url: https://en.wikipedia.org/wiki/Main_Page
import re


def run(page) -> str:
    page.goto('https://en.wikipedia.org/wiki/Main_Page', wait_until='domcontentloaded', timeout=15000)
    page.goto('https://en.wikipedia.org/wiki/Rust_(programming_language)', wait_until='domcontentloaded', timeout=15000)

    rows = page.locator('table.infobox tr').filter(has=page.locator('th').filter(has_text=re.compile(r'^\s*(?:Designed by|Designers?)\s*$', re.I)))
    if rows.count():
        cell = rows.first.locator('td').first
        if cell.count():
            return re.sub(r'\[\d+\]', '', cell.inner_text(timeout=5000)).strip()

    article = page.locator('#mw-content-text').inner_text(timeout=5000)
    match = re.search(r'\bGraydon Hoare\b', article)
    if match:
        return match.group()
    raise RuntimeError('Could not find the designer in the Rust article')
