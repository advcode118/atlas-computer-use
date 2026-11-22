# task: In the MySQL 8.4 Reference Manual, open the section that describes the data type for storing JSON documents.
# start_url: https://dev.mysql.com/doc/refman/8.4/en/
import re
from urllib.parse import urljoin

START_URL = 'https://dev.mysql.com/doc/refman/8.4/en/'

def run(page) -> str:
    page.goto(START_URL)
    page.set_default_timeout(15000)
    link = page.locator('a[href="json.html"], a[href$="/json.html"]').filter(has_text=re.compile(r'JSON', re.I)).first
    href = link.get_attribute('href') if link.count() else 'json.html'
    page.goto(urljoin(START_URL, href or 'json.html'))
    heading = page.locator('#docs-body h1.title, #docs-body h2.title, #docs-body h3.title').first
    heading.wait_for(state='visible')
    return re.sub(r'\s+', ' ', heading.inner_text()).strip()

