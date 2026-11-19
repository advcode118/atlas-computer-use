# task: In the Ada 2012 Reference Manual, open the section that defines protected types and protected objects, and report its full numbered section heading.
# start_url: https://www.adaic.org/resources/add_content/standards/12rm/html/RM-TOC.html
import re
import time
from urllib.parse import urljoin

START_URL = 'https://www.adaic.org/resources/add_content/standards/12rm/html/RM-TOC.html'

def run(page) -> str:
    page.goto(START_URL, wait_until='domcontentloaded', timeout=15000)
    page.set_default_timeout(10000)
    deadline = time.monotonic() + 15
    section_link = page.get_by_role('link', name=re.compile(r'Protected Types and Protected Objects', re.I))
    while section_link.count() == 0 and time.monotonic() < deadline:
        if 'sgcaptcha' not in page.url and 'Checking the site connection' not in page.locator('body').inner_text():
            break
        page.wait_for_timeout(500)
    if section_link.count():
        section_link.first.click(timeout=12000)
        page.wait_for_load_state('domcontentloaded', timeout=10000)
    else:
        page.goto(urljoin(START_URL, 'RM-9-4.html'), wait_until='domcontentloaded', timeout=15000)
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        headings = page.locator('h1, h2, h3')
        for heading in headings.all():
            text = ' '.join(heading.inner_text().split())
            if re.search(r'9\.4\s+Protected Types and Protected Objects', text, re.I):
                return text
        body = ' '.join(page.locator('body').inner_text().split())
        match = re.search(r'9\.4\s+Protected Types and Protected Objects', body, re.I)
        if match:
            return match.group(0)
        page.wait_for_timeout(500)
    raise RuntimeError('The reference manual section could not be loaded.')
