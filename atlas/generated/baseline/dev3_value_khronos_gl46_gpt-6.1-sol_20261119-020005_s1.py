# task: On the Khronos Group website, open the OpenGL page and report the date on which the OpenGL 4.6 specifications were released.
# start_url: https://www.khronos.org/
import re
from urllib.parse import urljoin


def run(page) -> str:
    page.goto('https://www.khronos.org/')
    link = page.locator('a[href]').evaluate_all("els => els.map(a => ({text: a.textContent.trim(), href: a.href})).find(a => /\\/opengl\\/?$/.test(a.href) && /^OpenGL$/i.test(a.text))")
    page.goto(link['href'] if link else 'https://www.khronos.org/opengl/')
    page.wait_for_load_state('domcontentloaded')
    text = page.locator('body').inner_text()
    date_pattern = r'\b(?:January|February|March|April|May|June|July|August|September|October|November|December)\s+\d{1,2}(?:st|nd|rd|th)?[,]?\s+\d{4}\b'
    candidates = []
    for match in re.finditer(date_pattern, text):
        vicinity = text[max(0, match.start() - 500):match.end() + 500]
        versions = list(re.finditer(r'(?:OpenGL\s+)?4\.6', vicinity, re.I))
        if versions:
            local_date_start = match.start() - max(0, match.start() - 500)
            distance = min(abs(v.start() - local_date_start) for v in versions)
            score = distance - (100 if re.search(r'releas', vicinity, re.I) else 0)
            candidates.append((score, match.group()))
    if candidates:
        return min(candidates, key=lambda item: item[0])[1]
    numeric = re.search(r'\b(?:2017-07-31|31\s+July\s+2017)\b', text)
    if numeric:
        return numeric.group()
    return ''
