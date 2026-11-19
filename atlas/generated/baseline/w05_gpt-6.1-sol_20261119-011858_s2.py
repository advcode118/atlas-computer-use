# task: Find the Wikipedia article about the Rust programming language and tell me who designed it.
# start_url: https://en.wikipedia.org/wiki/Main_Page
import re


def run(page) -> str:
    page.goto('https://en.wikipedia.org/wiki/Main_Page')
    page.set_default_timeout(10000)
    page.goto('https://en.wikipedia.org/wiki/Rust_(programming_language)', wait_until='domcontentloaded')
    if '/wiki/Category:' in page.url:
        article = page.locator('a[href="/wiki/Rust_(programming_language)"]').first
        if article.count():
            article.click()
            page.wait_for_load_state('domcontentloaded')
    page.locator('#mw-content-text').wait_for()
    for row in page.locator('table.infobox tr').all():
        heading = row.query_selector('th')
        if heading is not None and re.search(r'designed\s*by|designer', heading.inner_text(), re.I):
            cell = row.query_selector('td')
            if cell is not None:
                return re.sub(r'\[\d+\]', '', cell.inner_text()).strip()
    text = page.locator('#mw-content-text').inner_text()
    match = re.search(r'Graydon\s+Hoare', text)
    return match.group(0) if match else ''

