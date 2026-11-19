# task: On the FFmpeg download pages, find the list of older releases and report the codename of the FFmpeg 5.0 release line.
# start_url: https://ffmpeg.org/download.html
import re
from urllib.parse import urljoin

START_URL = 'https://ffmpeg.org/download.html'


def run(page) -> str:
    page.goto(START_URL)
    page.set_default_timeout(10000)

    links = page.locator('a').evaluate_all('els => els.map(a => ({text: a.textContent.trim(), href: a.getAttribute("href")}))')
    target = None
    for link in links:
        href = link.get('href') or ''
        text = link.get('text') or ''
        if re.search(r'old.*(?:download|release)|(?:download|release).*old', href, re.I) or re.search(r'old(?:er)?\s+(?:releases|versions)', text, re.I):
            target = urljoin(page.url, href)
            break

    page.goto(target or urljoin(START_URL, 'olddownload.html'))
    heading = page.locator('h2, h3, h4').filter(
        has_text=re.compile(r'FFmpeg\s+5\.0(?:\.\d+)*(?=\s|$)')
    ).first
    if heading.count():
        heading.scroll_into_view_if_needed()
        text = heading.inner_text()
    else:
        text = page.locator('body').inner_text()

    match = re.search(r'FFmpeg\s+5\.0(?:\.\d+)*\s*["“\u2018\']([^"”\u2019\'\n]+)', text)
    if not match:
        raise ValueError('FFmpeg 5.0 codename not found on older releases page')
    return match.group(1).strip()

