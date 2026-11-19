# task: Starting from the Python programming language article, go to the article on its designer and tell me his date of birth.
# start_url: https://en.wikipedia.org/wiki/Python_(programming_language)
import re
from datetime import datetime
from urllib.parse import urljoin

START_URL = 'https://en.wikipedia.org/wiki/Python_(programming_language)'

def run(page) -> str:
    page.goto(START_URL)
    link = page.locator('table.infobox tr').filter(has=page.locator('th', has_text='Designed by')).locator('td a').first
    if not link.count():
        link = page.locator('a[href="/wiki/Guido_van_Rossum"]').first
    href = link.get_attribute('href') if link.count() else None
    if not href:
        return ''
    page.goto(urljoin(page.url, href))
    birthday = page.locator('.bday').first
    if birthday.count():
        raw = birthday.text_content().strip()
        try:
            date = datetime.strptime(raw, '%Y-%m-%d')
            return f'{date.day} {date.strftime("%B %Y")}'
        except ValueError:
            pass
    row = page.locator('table.infobox tr').filter(has=page.locator('th', has_text=re.compile(r'^Born$'))).first
    if row.count():
        text = row.inner_text()
        match = re.search(r'\b\d{1,2}\s+[A-Z][a-z]+\s+\d{4}\b', text)
        if match:
            return match.group(0)
    return ''

