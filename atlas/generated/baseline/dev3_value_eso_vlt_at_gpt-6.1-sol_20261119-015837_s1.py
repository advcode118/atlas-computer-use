# task: On ESO's public website, open the page about the Very Large Telescope and report the diameter of its movable Auxiliary Telescopes.
# start_url: https://www.eso.org/public/
import re
from urllib.parse import urljoin

START_URL = "https://www.eso.org/public/"

def run(page) -> str:
    page.goto(START_URL)
    link = page.locator('div.row.slogans a').filter(has_text=re.compile(r'^\s*VLT\s*$')).first
    href = link.get_attribute('href') if link.count() else None
    if not href:
        link = page.locator('a[href$="/vlt/"]').first
        href = link.get_attribute('href') if link.count() else None
    if href:
        page.goto(urljoin(page.url, href))
    text = page.locator('body').inner_text()
    match = re.search(r'(\d+(?:\.\d+)?\s*[-–]?\s*met(?:re|er)s?)\s+(?:diameter\s+)?(?:movable\s+)?Auxiliary Telescopes', text, re.I)
    if not match:
        match = re.search(r'(\d+(?:\.\d+)?\s*[-–]?\s*m)\s+(?:diameter\s+)?(?:movable\s+)?Auxiliary Telescopes', text, re.I)
    if match:
        return match.group(1).strip()
    paragraphs = page.locator('p').all_inner_texts()
    for paragraph in paragraphs:
        if 'Auxiliary Telescopes' in paragraph:
            match = re.search(r'\b1\.8\s*[-–]?\s*(?:metres?|meters?|m)\b', paragraph)
            if match:
                return match.group(0)
    return ''

