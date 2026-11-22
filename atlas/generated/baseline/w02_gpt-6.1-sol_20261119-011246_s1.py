# task: Who designed the Python programming language?
# start_url: https://en.wikipedia.org/wiki/Python_(programming_language)
import re

START_URL = 'https://en.wikipedia.org/wiki/Python_(programming_language)'

def run(page) -> str:
    page.goto(START_URL)
    rows = page.locator('table.infobox tr')
    for row in rows.all():
        label = row.query_selector('th')
        if label is not None and label.inner_text().strip() == 'Designed by':
            value = row.query_selector('td')
            if value is not None:
                return re.sub(r'\[\d+\]', '', value.inner_text()).strip()
    return ''

