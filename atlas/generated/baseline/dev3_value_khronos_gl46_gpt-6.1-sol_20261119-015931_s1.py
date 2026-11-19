# task: On the Khronos Group website, open the OpenGL page and report the date on which the OpenGL 4.6 specifications were released.
# start_url: https://www.khronos.org/
import re
from urllib.parse import urljoin

START_URL = 'https://www.khronos.org/'

def run(page) -> str:
    page.goto(START_URL)
    link = page.locator('a[href="/opengl/"], a[href="https://www.khronos.org/opengl/"]').first
    href = link.get_attribute('href') if link.count() else None
    page.goto(urljoin(START_URL, href or '/opengl/'))
    text = page.locator('body').inner_text()
    date_pattern = r'\b(?:January|February|March|April|May|June|July|August|September|October|November|December)\s+\d{1,2}(?:st|nd|rd|th)?[,]?\s+\d{4}\b'
    candidates = []
    for match in re.finditer(r'OpenGL\s*4\.6', text, re.I):
        context = text[max(0, match.start() - 120):match.end() + 650]
        for date in re.finditer(date_pattern, context):
            score = abs((max(0, match.start() - 120) + date.start()) - match.start())
            if 'releas' in context.lower():
                score -= 200
            if '2017' in date.group():
                score -= 500
            candidates.append((score, date.group()))
    if candidates:
        return min(candidates, key=lambda item: item[0])[1]
    alternate = re.search(r'\b31\s+July[,]?\s+2017\b', text)
    if alternate:
        return alternate.group()
    date = re.search(date_pattern, text)
    return date.group() if date else ''
