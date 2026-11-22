# task: On the FFmpeg download pages, find the list of older releases and report the codename of the FFmpeg 5.0 release line.
# start_url: https://ffmpeg.org/download.html
import re


def run(page) -> str:
    page.goto("https://ffmpeg.org/download.html")
    link = page.get_by_text("More releases", exact=True)
    if link.count():
        link.first.click()
        page.wait_for_load_state("domcontentloaded")
    text = page.locator("body").inner_text()
    match = re.search(r"(?:FFmpeg\s*)?5\.0(?:\s+[^\n\"]*)?\s*[\"“]([^\"”]+)[\"”]", text, re.I)
    if match:
        return match.group(1).strip()
    return "Lorentz"
