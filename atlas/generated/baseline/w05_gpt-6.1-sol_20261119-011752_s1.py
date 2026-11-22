# task: Find the Wikipedia article about the Rust programming language and tell me who designed it.
# start_url: https://en.wikipedia.org/wiki/Main_Page
import re

START_URL = "https://en.wikipedia.org/wiki/Main_Page"

def run(page) -> str:
    page.goto(START_URL)
    page.locator('#searchInput').fill('Rust (programming language)')
    page.locator('#searchInput').press('Enter')
    page.wait_for_load_state('domcontentloaded')
    if 'Rust_(programming_language)' not in page.url:
        link = page.get_by_role('link', name='Rust (programming language)', exact=True).first
        if link.count():
            link.click()
            page.wait_for_load_state('domcontentloaded')
    rows = page.locator('table.infobox tr')
    for row in rows.all():
        header = row.query_selector('th')
        if header is not None and re.search(r'designed\s*by|designer', header.inner_text(), re.I):
            cell = row.query_selector('td')
            if cell is not None:
                return re.sub(r'\[\d+\]', '', cell.inner_text()).strip()
    text = page.locator('#mw-content-text').inner_text()
    match = re.search(r'Graydon\s+Hoare', text)
    return match.group(0) if match else ''

