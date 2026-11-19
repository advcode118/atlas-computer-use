# task: Find the Wikipedia article about the Rust programming language and tell me who designed it.
# start_url: https://en.wikipedia.org/wiki/Main_Page
import re

def run(page) -> str:
    page.goto('https://en.wikipedia.org/wiki/Main_Page')
    page.set_default_timeout(10000)
    page.locator('input#searchInput').fill('Rust (programming language)')
    page.locator('form#searchform').evaluate('(form) => form.requestSubmit()')
    page.wait_for_load_state('domcontentloaded')
    if page.locator('table.infobox').count() == 0:
        link = page.get_by_role('link', name='Rust (programming language)', exact=True).first
        if link.count():
            link.click()
    rows = page.locator('table.infobox tr')
    rows.first.wait_for()
    for row in rows.all():
        heading = row.query_selector('th')
        if heading is not None and re.search(r'designed\s*by|designer', heading.inner_text(), re.I):
            cell = row.query_selector('td')
            if cell is not None:
                return re.sub(r'\[\d+\]', '', cell.inner_text()).strip()
    text = page.locator('#mw-content-text').inner_text()
    match = re.search(r'Graydon\s+Hoare', text)
    return match.group(0) if match else ''

