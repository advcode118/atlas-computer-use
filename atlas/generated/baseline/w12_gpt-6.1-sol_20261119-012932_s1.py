# task: Starting from the Python programming language article, go to the article on its designer and tell me his date of birth.
# start_url: https://en.wikipedia.org/wiki/Python_(programming_language)
from datetime import datetime
import re
from urllib.parse import urljoin

START_URL = 'https://en.wikipedia.org/wiki/Python_(programming_language)'

def run(page) -> str:
    page.goto(START_URL)
    link = page.query_selector('table.infobox a[href="/wiki/Guido_van_Rossum"]')
    if link is None:
        link = page.query_selector('a[href="/wiki/Guido_van_Rossum"]')
    if link is None:
        return ''
    href = link.get_attribute('href')
    if not href:
        return ''
    page.goto(urljoin(page.url, href))
    birthday = page.query_selector('.bday')
    if birthday is not None:
        value = birthday.inner_text().strip()
        try:
            date = datetime.strptime(value, '%Y-%m-%d')
            return f'{date.day} {date:%B %Y}'
        except ValueError:
            pass
    rows = page.query_selector_all('table.infobox tr')
    for row in rows:
        heading = row.query_selector('th')
        if heading is not None and heading.inner_text().strip() == 'Born':
            cell = row.query_selector('td')
            if cell is not None:
                match = re.search(r'\b\d{1,2}\s+[A-Z][a-z]+\s+\d{4}\b', cell.inner_text())
                if match:
                    return match.group(0)
    return ''

