# task: From crummy.com, go to the Beautiful Soup project page and report the version number of the final Beautiful Soup 3 release.
# start_url: https://www.crummy.com/
import re
from urllib.parse import urljoin

START_URL = 'https://www.crummy.com/'

def run(page) -> str:
    page.goto(START_URL)
    page.set_default_timeout(10000)
    soup = page.locator('a[href*="/software/BeautifulSoup"]').first
    if soup.count():
        soup.click()
    else:
        software = page.get_by_role('link', name=re.compile(r'^Software$', re.I)).first
        if software.count():
            software.click()
            soup = page.locator('a[href*="BeautifulSoup"]').first
            if soup.count():
                soup.click()
            else:
                page.goto(urljoin(START_URL, '/software/BeautifulSoup/'))
        else:
            page.goto(urljoin(START_URL, '/software/BeautifulSoup/'))

    text = page.locator('body').inner_text()
    patterns = [
        r'(3\.\d+\.\d+)[^\n.]{0,160}(?:final|last)\s+(?:release|version)',
        r'(?:final|last)\s+(?:Beautiful Soup 3\s+)?(?:release|version)[\s\S]{0,180}?(3\.\d+\.\d+)',
        r'Beautiful Soup\s+(3\.\d+\.\d+)'
    ]
    for pattern in patterns:
        match = re.search(pattern, text, re.I)
        if match:
            return match.group(1)

    legacy = page.get_by_role('link', name=re.compile(r'Beautiful Soup 3', re.I)).first
    if not legacy.count():
        legacy = page.locator('a[href*="/bs3"]').first
    if legacy.count():
        legacy.click()
    else:
        page.goto(urljoin(START_URL, '/software/BeautifulSoup/bs3/'))
    text = page.locator('body').inner_text()
    for pattern in patterns:
        match = re.search(pattern, text, re.I)
        if match:
            return match.group(1)
    versions = re.findall(r'\b3\.\d+\.\d+\b', text)
    if versions:
        return max(versions, key=lambda v: tuple(map(int, v.split('.'))))
    raise ValueError('Release version not found')
