# task: Starting from the Python programming language article, go to the article on its designer and tell me his date of birth.
# start_url: https://en.wikipedia.org/wiki/Python_(programming_language)
from datetime import date
import re

START_URL = 'https://en.wikipedia.org/wiki/Python_(programming_language)'


def run(page) -> str:
    page.goto(START_URL, wait_until='domcontentloaded', timeout=20000)
    designer_row = page.locator('table.infobox tr').filter(
        has=page.get_by_text('Designed by', exact=True)
    )
    designer_row.get_by_role('link', name='Guido van Rossum', exact=True).first.click(timeout=10000)
    page.wait_for_url('**/wiki/Guido_van_Rossum', wait_until='domcontentloaded', timeout=10000)
    birthday = page.locator('.infobox .bday').first
    if birthday.count():
        born = date.fromisoformat(birthday.text_content(timeout=3000).strip())
        return f'{born.day} {born:%B %Y}'
    lead = page.locator('#mw-content-text p').filter(has_text='Guido van Rossum').first.inner_text(timeout=5000)
    match = re.search(r'\bborn\s+(\d{1,2}\s+[A-Za-z]+\s+\d{4})', lead)
    if match is None:
        raise ValueError('Date of birth not found')
    return match.group(1)

