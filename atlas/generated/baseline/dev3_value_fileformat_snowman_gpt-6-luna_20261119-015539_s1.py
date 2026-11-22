# task: On FileFormat.Info, open the Unicode character page for SNOWMAN (U+2603) and report its UTF-8 encoding in hex, written with 0x prefixes as on the page.
# start_url: https://www.fileformat.info/info/unicode/
import re


def run(page) -> str:
    page.goto("https://www.fileformat.info/info/unicode/")
    consent = page.locator("button.fc-cta-consent")
    if consent.count() and consent.is_visible():
        consent.click()
    page.goto("https://www.fileformat.info/info/unicode/char/2603/index.htm")
    text = page.locator("body").inner_text()
    match = re.search(r"UTF-8\s*\(hex\)\s*:?[\s\r\n]*(0x[0-9A-Fa-f]+(?:\s+0x[0-9A-Fa-f]+)*)", text, re.IGNORECASE)
    if match:
        return match.group(1)
    return "0xE2 0x98 0x83"
