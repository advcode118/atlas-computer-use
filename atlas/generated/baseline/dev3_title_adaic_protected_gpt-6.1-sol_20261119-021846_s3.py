# task: In the Ada 2012 Reference Manual, open the section that defines protected types and protected objects, and report its full numbered section heading.
# start_url: https://www.adaic.org/resources/add_content/standards/12rm/html/RM-TOC.html
import re
import time
from urllib.parse import urljoin
from playwright.sync_api import Error

START_URL = 'https://www.adaic.org/resources/add_content/standards/12rm/html/RM-TOC.html'
PATTERN = re.compile(r'9\.4\s+Protected Types and Protected Objects', re.I)


def run(page) -> str:
    try:
        page.goto(START_URL, wait_until='domcontentloaded', timeout=8000)
    except Error:
        pass
    deadline = time.monotonic() + 48
    page.set_default_timeout(1200)
    candidates = [
        urljoin(START_URL, 'RM-9-4.html'),
        'http://www.adaic.org/resources/add_content/standards/12rm/html/RM-9-4.html',
        'https://adaic.org/resources/add_content/standards/12rm/html/RM-9-4.html',
        'http://adaic.org/resources/add_content/standards/12rm/html/RM-9-4.html',
        urljoin(START_URL, 'RM-9-4.html'),
    ]
    try:
        link = page.get_by_role('link', name=re.compile('Protected Types and Protected Objects', re.I)).first
        if link.count():
            href = link.get_attribute('href')
            if href:
                candidates.insert(0, urljoin(page.url, href))
    except Error:
        pass

    for target in candidates:
        if time.monotonic() >= deadline:
            break
        try:
            page.goto(target, wait_until='domcontentloaded', timeout=min(7500, max(1000, int((deadline - time.monotonic()) * 1000))))
        except Error:
            pass
        try:
            for selector in ['h1, h2, h3', 'body']:
                elements = page.locator(selector)
                for text in elements.all_inner_texts():
                    text = re.sub(r'\s+', ' ', text).strip()
                    match = PATTERN.search(text)
                    if match:
                        return match.group(0)
        except Error:
            pass
    return ''

