# task: In the MySQL 8.4 Reference Manual, find the data type storage requirements and report how much storage a MEDIUMINT column needs.
# start_url: https://dev.mysql.com/doc/refman/8.4/en/
import re
from urllib.parse import urljoin

START_URL = 'https://dev.mysql.com/doc/refman/8.4/en/'

def run(page) -> str:
    page.goto(START_URL)
    link = page.get_by_role('link', name=re.compile(r'Data Type Storage Requirements', re.I)).first
    if not link.count():
        data_types = page.locator('a[href="data-types.html"]').first
        href = data_types.get_attribute('href') if data_types.count() else None
        page.goto(urljoin(page.url, href) if href else urljoin(START_URL, 'data-types.html'))
        link = page.get_by_role('link', name=re.compile(r'Data Type Storage Requirements', re.I)).first
    href = link.get_attribute('href') if link.count() else None
    page.goto(urljoin(page.url, href) if href else urljoin(START_URL, 'storage-requirements.html'))
    row = page.locator('tr').filter(has=page.get_by_text('MEDIUMINT', exact=True)).first
    row.wait_for(state='attached')
    cells = row.locator('td').all_text_contents()
    for cell in cells:
        value = ' '.join(cell.split())
        if re.search(r'\bbytes?\b', value, re.I):
            return value
    return ' '.join(cells[-1].split())

