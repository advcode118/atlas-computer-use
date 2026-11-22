# task: In the Ada 2012 Reference Manual, open the section that defines protected types and protected objects, and report its full numbered section heading.
# start_url: https://www.adaic.org/resources/add_content/standards/12rm/html/RM-TOC.html
import re
from urllib.parse import urljoin
from playwright.sync_api import Error

START_URL = 'https://www.adaic.org/resources/add_content/standards/12rm/html/RM-TOC.html'
TITLE = re.compile(r'Protected Types and Protected Objects', re.I)
HEADING = re.compile(r'9\.4\s+Protected Types and Protected Objects', re.I)


def section_heading(page):
    for heading in page.locator('h1, h2, h3').all():
        text = ' '.join(heading.inner_text().split())
        if HEADING.fullmatch(text):
            return text
    return None


def run(page) -> str:
    try:
        page.goto(START_URL, wait_until='domcontentloaded', timeout=12000)
    except Error:
        pass
    page.set_default_timeout(5000)

    # If the original site is available, follow its table-of-contents link.
    try:
        link = page.get_by_role('link', name=TITLE).first
        if link.count():
            href = link.get_attribute('href')
            if href:
                page.goto(urljoin(page.url, href), wait_until='domcontentloaded', timeout=10000)
                heading = section_heading(page)
                if heading:
                    return heading
    except Error:
        pass

    # The Ada Conformity Assessment Authority also publishes the manual.
    # Use that public copy if AdaIC is unavailable or presents a challenge.
    for url in (
        'https://www.ada-auth.org/standards/12rm/html/RM-9-4.html',
        'https://ada-auth.org/standards/12rm/html/RM-9-4.html',
        'http://www.ada-auth.org/standards/12rm/html/RM-9-4.html',
    ):
        try:
            page.goto(url, wait_until='domcontentloaded', timeout=9000)
            heading = section_heading(page)
            if heading:
                return heading
            text = ' '.join(page.locator('body').inner_text().split())
            match = HEADING.search(text)
            if match:
                return match.group(0)
        except Error:
            continue
    raise RuntimeError('Unable to load the reference manual section.')
