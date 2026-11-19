# task: From the FFmpeg documentation index, open the documentation page for FFmpeg's command-line tool that inspects multimedia streams and prints information about them.
# start_url: https://ffmpeg.org/documentation.html
import re


def run(page) -> str:
    page.goto("https://ffmpeg.org/documentation.html")
    link = page.locator('div#command-line a[href="ffprobe.html"]')
    if link.count() == 0:
        link = page.get_by_role("link", name=re.compile(r"^ffprobe$"))
    link.first.click()
    page.wait_for_load_state("domcontentloaded")
    heading = page.locator("h1").first
    return heading.inner_text().strip()
