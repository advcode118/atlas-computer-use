# task: Find the Wikipedia article about the Rust programming language and tell me who designed it.
# start_url: https://en.wikipedia.org/wiki/Main_Page
import re


def run(page) -> str:
    page.goto('https://en.wikipedia.org/wiki/Main_Page')
    page.set_default_timeout(10000)
    page.goto('https://en.wikipedia.org/wiki/Rust_(programming_language)', wait_until='domcontentloaded')
    page.locator('#mw-content-text').wait_for()
    for row in page.locator('table.infobox tr').all():
        heading = row.locator('th').first
        if heading.count() and re.search(r'designed\s*by|designer', heading.inner_text(), re.I):
            cell = row.locator('td').first
            if cell.count():
                return re.sub(r'\[\d+\]', '', cell.inner_text()).strip()
    text = page.locator('#mw-content-text').inner_text()
    match = re.search(r'Graydon\s+Hoare', text)
    return match.group(0) if match else ''

