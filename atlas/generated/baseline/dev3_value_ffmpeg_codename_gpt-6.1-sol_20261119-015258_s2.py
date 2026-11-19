# task: On the FFmpeg download pages, find the list of older releases and report the codename of the FFmpeg 5.0 release line.
# start_url: https://ffmpeg.org/download.html
import re
from urllib.parse import urljoin

START_URL = 'https://ffmpeg.org/download.html'

def run(page) -> str:
    page.goto(START_URL)
    older = page.locator('a[href*="olddownload"], a[href*="old-releases"]')
    if older.count():
        older.first.click()
    else:
        older = page.get_by_role('link', name=re.compile(r'(?:old.*releases|releases.*old)', re.I))
        if older.count():
            older.first.click()
        else:
            page.goto(urljoin(START_URL, 'olddownload.html'))
    headings = page.locator('h1, h2, h3, h4')
    pattern = re.compile(r'FFmpeg\s+5\.0(?:\.\d+)*\s+["“]([^"”]+)["”]')
    for heading in headings.all():
        match = pattern.search(heading.inner_text())
        if match:
            heading.scroll_into_view_if_needed()
            return match.group(1)
    match = pattern.search(page.locator('body').inner_text())
    if match:
        return match.group(1)
    raise ValueError('FFmpeg 5.0 release heading not found')
