# task: From the FFmpeg documentation index, open the documentation page for FFmpeg's command-line tool that inspects multimedia streams and prints information about them.
# start_url: https://ffmpeg.org/documentation.html
from playwright.sync_api import Page


def run(page: Page) -> str:
    page.goto("https://ffmpeg.org/documentation.html")
    link = page.locator('a[href="ffprobe.html"]')
    if link.count() == 0:
        page.goto("https://ffmpeg.org/ffprobe.html")
    else:
        link.first.click()
    heading = page.locator("h1").first
    return heading.inner_text().strip() if heading.count() else page.title().strip()
