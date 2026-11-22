# task: Who designed the Python programming language?
# start_url: https://en.wikipedia.org/wiki/Python_(programming_language)
import re

START_URL = 'https://en.wikipedia.org/wiki/Python_(programming_language)'

def run(page) -> str:
    page.goto(START_URL)
    page.locator('table.infobox').wait_for()
    for row in page.locator('table.infobox tr').all():
        header = row.locator('th')
        if header.count() and 'Designed by' in header.first.inner_text():
            cell = row.locator('td')
            if cell.count():
                return re.sub(r'\[\d+\]', '', cell.first.inner_text()).strip()
    link = page.locator('table.infobox a[href="/wiki/Guido_van_Rossum"]').first
    if link.count():
        return link.inner_text().strip()
    return ''

