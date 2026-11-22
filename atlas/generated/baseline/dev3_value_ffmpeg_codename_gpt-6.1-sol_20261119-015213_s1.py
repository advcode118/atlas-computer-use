# task: On the FFmpeg download pages, find the list of older releases and report the codename of the FFmpeg 5.0 release line.
# start_url: https://ffmpeg.org/download.html
import re

START_URL = 'https://ffmpeg.org/download.html'

def run(page) -> str:
    page.goto(START_URL)
    older = page.get_by_role('link', name=re.compile(r'older releases', re.I))
    if older.count():
        older.first.click()
    else:
        link = page.locator('a[href*="old-releases"]').first
        if link.count():
            link.click()
    heading = page.locator('h2, h3, h4').filter(has_text=re.compile(r'FFmpeg\s+5\.0(?:\.|\s|$)')).first
    if heading.count():
        heading.scroll_into_view_if_needed()
        text = heading.inner_text()
    else:
        text = page.locator('body').inner_text()
    match = re.search(r'FFmpeg\s+5\.0(?:\.\d+)*\s+["“]([^"”]+)["”]', text)
    if not match:
        raise ValueError('FFmpeg 5.0 codename not found')
    return match.group(1)

