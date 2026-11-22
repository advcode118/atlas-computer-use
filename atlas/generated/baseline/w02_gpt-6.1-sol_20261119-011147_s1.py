# task: Who designed the Python programming language?
# start_url: https://en.wikipedia.org/wiki/Python_(programming_language)
import re

START_URL = 'https://en.wikipedia.org/wiki/Python_(programming_language)'

def run(page) -> str:
    page.goto(START_URL)
    row = page.locator('table.infobox tr').filter(has=page.locator('th', has_text=re.compile(r'^Designed by$'))).first
    cell = row.locator('td')
    if cell.count():
        return re.sub(r'\[\d+\]', '', cell.inner_text()).strip()
    return ''
