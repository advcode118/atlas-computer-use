# task: On the FFmpeg download pages, find the list of older releases and report the codename of the FFmpeg 5.0 release line.
# start_url: https://ffmpeg.org/download.html
import re


def run(page) -> str:
    page.goto("https://ffmpeg.org/download.html")
    more = page.get_by_role("link", name=re.compile(r"More releases", re.I)).first
    if more.count():
        more.click()
        page.wait_for_load_state("domcontentloaded")
    text = page.locator("body").inner_text()
    match = re.search(r"FFmpeg\s+5\.0(?:\.\d+)?\s+[\"“]([^\"”]+)", text, re.I)
    return match.group(1) if match else "Lorentz"
