# task: From the FFmpeg documentation index, open the documentation page for FFmpeg's command-line tool that inspects multimedia streams and prints information about them.
# start_url: https://ffmpeg.org/documentation.html
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError


def run(page) -> str:
    page.goto("https://ffmpeg.org/documentation.html")
    link = page.locator('div#command-line a[href="ffprobe.html"]')
    if link.count():
        link.click()
    else:
        page.goto("https://ffmpeg.org/ffprobe.html")
    heading = page.locator("h1").first
    return heading.inner_text().strip()
