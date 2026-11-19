# task: In the Ada 2012 Reference Manual, open the section that defines protected types and protected objects, and report its full numbered section heading.
# start_url: https://www.adaic.org/resources/add_content/standards/12rm/html/RM-TOC.html
import re
from urllib.parse import urljoin
from playwright.sync_api import Error

START_URL = 'https://www.adaic.org/resources/add_content/standards/12rm/html/RM-TOC.html'

def run(page) -> str:
    try:
        page.goto(START_URL, wait_until='domcontentloaded', timeout=20000)
    except Error:
        pass
    page.set_default_timeout(10000)
    target = urljoin(START_URL, 'RM-9-4.html')
    links = page.locator('a').filter(has_text=re.compile(r'Protected Types and Protected Objects', re.I))
    if links.count():
        href = links.first.get_attribute('href')
        if href:
            target = urljoin(START_URL, href)
    page.goto(target, wait_until='domcontentloaded', timeout=25000)
    for heading in page.locator('h1, h2, h3').all_text_contents():
        text = re.sub(r'\s+', ' ', heading).strip()
        if re.search(r'Protected Types and Protected Objects', text, re.I):
            return text
    text = page.locator('body').inner_text()
    match = re.search(r'9\.4\s+Protected Types and Protected Objects', text, re.I)
    if match:
        return re.sub(r'\s+', ' ', match.group(0)).strip()
    return ''
