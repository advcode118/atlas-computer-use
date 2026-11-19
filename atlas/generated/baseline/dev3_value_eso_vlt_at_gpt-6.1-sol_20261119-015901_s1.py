# task: On ESO's public website, open the page about the Very Large Telescope and report the diameter of its movable Auxiliary Telescopes.
# start_url: https://www.eso.org/public/
import re
from urllib.parse import urljoin

START_URL = 'https://www.eso.org/public/'

def run(page) -> str:
    page.goto(START_URL)
    link = page.locator('div.row.slogans a').filter(has_text=re.compile(r'^\s*VLT\s*$')).first
    href = link.get_attribute('href') if link.count() else None
    if not href:
        link = page.locator('a[href$="/paranal-observatory/vlt/"]').first
        href = link.get_attribute('href') if link.count() else None
    if not href:
        raise ValueError('VLT link not found')
    page.goto(urljoin(page.url, href))
    text = page.locator('body').inner_text()
    patterns = [
        r'(\d+(?:\.\d+)?[\s\u00a0-]*met(?:re|er)s?)(?:\s+in\s+diameter)?\s+(?:movable\s+)?Auxiliary Telescopes',
        r'Auxiliary Telescopes[^.\n]{0,120}?(\d+(?:\.\d+)?[\s\u00a0-]*met(?:re|er)s?)',
    ]
    for pattern in patterns:
        match = re.search(pattern, text, re.IGNORECASE)
        if match:
            return match.group(1).strip()
    raise ValueError('Auxiliary telescope diameter not found')

