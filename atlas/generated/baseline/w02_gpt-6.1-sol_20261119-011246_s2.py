# task: Who designed the Python programming language?
# start_url: https://en.wikipedia.org/wiki/Python_(programming_language)
import re

START_URL = 'https://en.wikipedia.org/wiki/Python_(programming_language)'

def run(page) -> str:
    page.goto(START_URL)
    rows = page.locator('table.infobox tr')
    for row in rows.all():
        label = row.locator('th')
        if label.count() and label.first.inner_text().strip() == 'Designed by':
            value = row.locator('td')
            if value.count():
                return re.sub(r'\[\d+\]', '', value.first.inner_text()).strip()
    return ''

