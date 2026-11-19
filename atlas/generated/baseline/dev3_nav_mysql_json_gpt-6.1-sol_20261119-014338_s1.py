# task: In the MySQL 8.4 Reference Manual, open the section that describes the data type for storing JSON documents.
# start_url: https://dev.mysql.com/doc/refman/8.4/en/
import re
from urllib.parse import urljoin

START_URL = 'https://dev.mysql.com/doc/refman/8.4/en/'

def run(page) -> str:
    page.goto(START_URL)
    page.set_default_timeout(15000)
    target = page.locator('a[href$="/json.html"], a[href="json.html"]').first
    if target.count() == 0:
        data_types = page.get_by_role('link', name=re.compile(r'^\s*(?:13\s+)?Data Types\s*$')).first
        if data_types.count():
            data_types.click()
        else:
            page.goto(urljoin(START_URL, 'data-types.html'))
        target = page.locator('a[href$="/json.html"], a[href="json.html"]').first
    if target.count():
        target.click()
    else:
        page.goto(urljoin(START_URL, 'json.html'))
    heading = page.locator('#docs-body h1, #docs-body h2.title, #docs-body h2').first
    heading.wait_for(state='visible')
    return re.sub(r'\s+', ' ', heading.inner_text()).strip()

