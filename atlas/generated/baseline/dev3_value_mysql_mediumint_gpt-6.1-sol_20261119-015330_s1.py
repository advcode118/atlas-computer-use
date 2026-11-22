# task: In the MySQL 8.4 Reference Manual, find the data type storage requirements and report how much storage a MEDIUMINT column needs.
# start_url: https://dev.mysql.com/doc/refman/8.4/en/
import re
from urllib.parse import urljoin

def run(page) -> str:
    page.goto('https://dev.mysql.com/doc/refman/8.4/en/')
    link = page.get_by_role('link', name=re.compile(r'Data Type Storage Requirements', re.I)).first
    if link.count() == 0:
        data_types = page.locator('a[href="data-types.html"]').first
        if data_types.count():
            data_types.click()
        link = page.get_by_role('link', name=re.compile(r'Data Type Storage Requirements', re.I)).first
    if link.count():
        href = link.get_attribute('href')
        if href:
            page.goto(urljoin(page.url, href))
    else:
        page.goto('https://dev.mysql.com/doc/refman/8.4/en/storage-requirements.html')
    row = page.locator('tr').filter(has=page.get_by_text('MEDIUMINT', exact=True)).first
    row.wait_for(state='visible')
    cells = row.locator('td').all_text_contents()
    for cell in cells:
        value = ' '.join(cell.split())
        if re.search(r'\bbytes?\b', value, re.I):
            return value
    return ' '.join(cells[-1].split())
