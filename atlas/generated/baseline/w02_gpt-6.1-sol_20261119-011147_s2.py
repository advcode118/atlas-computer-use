# task: Who designed the Python programming language?
# start_url: https://en.wikipedia.org/wiki/Python_(programming_language)
import re

START_URL = 'https://en.wikipedia.org/wiki/Python_(programming_language)'

def run(page) -> str:
    page.goto(START_URL)
    page.locator('table.infobox').wait_for()
    rows = page.locator('table.infobox tr')
    for row in rows.all():
        header = row.query_selector('th')
        if header is not None and 'Designed by' in header.inner_text():
            cell = row.query_selector('td')
            if cell is not None:
                return re.sub(r'\[\d+\]', '', cell.inner_text()).strip()
    link = page.locator('table.infobox a[href="/wiki/Guido_van_Rossum"]').first
    if link.count():
        return link.inner_text().strip()
    return ''

