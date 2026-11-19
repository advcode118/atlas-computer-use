# task: In the MySQL 8.4 Reference Manual, find the data type storage requirements and report how much storage a MEDIUMINT column needs.
# start_url: https://dev.mysql.com/doc/refman/8.4/en/
import re
from urllib.parse import urljoin

def run(page) -> str:
    page.goto('https://dev.mysql.com/doc/refman/8.4/en/')
    page.set_default_timeout(12000)
    link = page.get_by_role('link', name=re.compile(r'Data Type Storage Requirements', re.I)).first
    if link.count() == 0:
        types = page.locator('a[href="data-types.html"]').first
        if types.count() > 0:
            types.click()
        else:
            page.goto('https://dev.mysql.com/doc/refman/8.4/en/data-types.html')
        link = page.get_by_role('link', name=re.compile(r'Data Type Storage Requirements', re.I)).first
    if link.count() > 0:
        href = link.get_attribute('href')
        if href:
            page.goto(urljoin(page.url, href))
    else:
        page.goto('https://dev.mysql.com/doc/refman/8.4/en/storage-requirements.html')
    row = page.locator('tr').filter(has=page.locator('td', has_text=re.compile(r'^\s*MEDIUMINT\s*$'))).first
    row.wait_for(state='visible')
    cells = row.locator('td')
    return cells.nth(1).inner_text().strip()

