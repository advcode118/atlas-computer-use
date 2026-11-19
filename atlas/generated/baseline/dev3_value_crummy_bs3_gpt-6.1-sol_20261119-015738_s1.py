# task: From crummy.com, go to the Beautiful Soup project page and report the version number of the final Beautiful Soup 3 release.
# start_url: https://www.crummy.com/
import re
from urllib.parse import urljoin

START_URL = 'https://www.crummy.com/'

def run(page) -> str:
    page.goto(START_URL)
    link = page.get_by_role('link', name=re.compile(r'Beautiful\s*Soup', re.I)).first
    if link.count():
        link.click()
    else:
        page.goto(urljoin(page.url, '/software/BeautifulSoup/'))
    text = page.locator('body').inner_text()
    patterns = [
        r'(3\.\d+\.\d+)[^\n.]{0,150}\bfinal\b[^\n]{0,100}(?:Beautiful Soup 3|release)',
        r'final\s+(?:release\s+of\s+)?Beautiful Soup 3[^\n]{0,150}?\b(3\.\d+\.\d+)',
        r'Beautiful Soup\s+(3\.\d+\.\d+)'
    ]
    for pattern in patterns:
        match = re.search(pattern, text, re.I)
        if match:
            return match.group(1)
    versions = re.findall(r'\b3\.\d+\.\d+\b', text)
    if versions:
        return max(versions, key=lambda v: tuple(map(int, v.split('.'))))
    raise ValueError('Final Beautiful Soup 3 version not found on the project page')
