# task: In the Ada 2012 Reference Manual, open the section that defines protected types and protected objects, and report its full numbered section heading.
# start_url: https://www.adaic.org/resources/add_content/standards/12rm/html/RM-TOC.html
import re
import time
from urllib.parse import urljoin, urlparse
from playwright.sync_api import Error

START_URL = 'https://www.adaic.org/resources/add_content/standards/12rm/html/RM-TOC.html'
TITLE = re.compile(r'Protected Types and Protected Objects', re.I)

def run(page) -> str:
    started = time.monotonic()
    try:
        page.goto(START_URL, wait_until='domcontentloaded', timeout=12000)
    except Error:
        pass
    page.set_default_timeout(1500)
    target = urljoin(START_URL, 'RM-9-4.html')

    # Allow the site's connection-security interstitial to finish naturally.
    while time.monotonic() - started < 24:
        try:
            if urlparse(page.url).path.endswith('/RM-TOC.html'):
                links = page.get_by_role('link').filter(has_text=TITLE)
                if links.count():
                    href = links.first.get_attribute('href', timeout=1000)
                    if href:
                        target = urljoin(START_URL, href)
                        break
        except Error:
            pass
        page.wait_for_timeout(400)

    try:
        page.goto(target, wait_until='domcontentloaded', timeout=12000)
    except Error:
        pass

    while time.monotonic() - started < 56:
        try:
            if urlparse(page.url).path.endswith('/RM-9-4.html'):
                headings = page.locator('h1, h2, h3').filter(has_text=TITLE)
                if headings.count():
                    text = re.sub(r'\s+', ' ', headings.first.inner_text(timeout=1000)).strip()
                    if re.match(r'^9\.4\s+Protected Types and Protected Objects$', text, re.I):
                        return text
                body = page.locator('body').inner_text(timeout=1000)
                match = re.search(r'\b9\.4\s+Protected Types and Protected Objects\b', body, re.I)
                if match:
                    return re.sub(r'\s+', ' ', match.group(0)).strip()
        except Error:
            # Automatic redirects can destroy the old document's context.
            pass
        page.wait_for_timeout(400)
    return ''

