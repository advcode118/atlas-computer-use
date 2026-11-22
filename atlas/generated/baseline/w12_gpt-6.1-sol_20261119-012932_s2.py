# task: Starting from the Python programming language article, go to the article on its designer and tell me his date of birth.
# start_url: https://en.wikipedia.org/wiki/Python_(programming_language)
from datetime import datetime
from urllib.parse import urljoin
import re

START_URL = 'https://en.wikipedia.org/wiki/Python_(programming_language)'

def run(page) -> str:
    page.goto(START_URL)
    page.wait_for_selector('table.infobox', timeout=15000)
    link = page.locator('table.infobox a').filter(has_text='Guido van Rossum').first
    if link.count() == 0:
        link = page.locator('a[href*="Guido_van_Rossum"]').first
    if link.count() == 0:
        return ''
    href = link.get_attribute('href')
    if not href:
        return ''
    page.goto(urljoin(page.url, href))
    page.wait_for_selector('table.infobox', timeout=15000)
    birthday = page.query_selector('.bday')
    if birthday is not None:
        value = birthday.text_content() or ''
        match = re.search(r'\d{4}-\d{2}-\d{2}', value)
        if match:
            date = datetime.strptime(match.group(), '%Y-%m-%d')
            return f'{date.day} {date:%B %Y}'
    for row in page.query_selector_all('table.infobox tr'):
        heading = row.query_selector('th')
        if heading is not None and heading.inner_text().strip() == 'Born':
            cell = row.query_selector('td')
            if cell is not None:
                text = cell.inner_text()
                match = re.search(r'\b\d{1,2}\s+[A-Z][a-z]+\s+\d{4}\b', text)
                if match:
                    return match.group()
                match = re.search(r'\b[A-Z][a-z]+\s+\d{1,2},\s+\d{4}\b', text)
                if match:
                    return match.group()
    text = page.locator('#mw-content-text').inner_text()
    match = re.search(r'\bborn\s+(\d{1,2}\s+[A-Z][a-z]+\s+\d{4})', text)
    return match.group(1) if match else ''

