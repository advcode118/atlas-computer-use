# task: Who designed the Python programming language?
# start_url: https://en.wikipedia.org/wiki/Python_(programming_language)
import re

START_URL = 'https://en.wikipedia.org/wiki/Python_(programming_language)'

def run(page) -> str:
    page.goto(START_URL)
    page.locator('table.infobox').first.wait_for(state='attached')
    row = page.locator('table.infobox tr').filter(has=page.locator('th.infobox-label').filter(has_text=re.compile(r'Designed\s+by', re.I))).first
    if row.count():
        value = row.locator('td').first
        if value.count():
            return re.sub(r'\[.*?\]', '', value.inner_text()).strip()
    caption = page.locator('figcaption').filter(has_text='The designer of Python').first
    if caption.count():
        match = re.search(r'The designer of Python,\s*(.*?),\s*at', caption.inner_text())
        if match:
            return match.group(1).strip()
    return ''

