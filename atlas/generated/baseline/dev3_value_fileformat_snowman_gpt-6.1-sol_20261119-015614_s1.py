# task: On FileFormat.Info, open the Unicode character page for SNOWMAN (U+2603) and report its UTF-8 encoding in hex, written with 0x prefixes as on the page.
# start_url: https://www.fileformat.info/info/unicode/
import re

START_URL = "https://www.fileformat.info/info/unicode/"

def run(page) -> str:
    page.goto(START_URL)
    page.goto("https://www.fileformat.info/info/unicode/char/2603/index.htm")
    row = page.locator("tr").filter(has=page.locator("td", has_text=re.compile(r"^UTF-8 \(hex\)$"))).first
    if row.count():
        text = row.inner_text()
    else:
        text = page.locator("body").inner_text()
        match = re.search(r"UTF-8\s*\(hex\)([^\n]*(?:\n[^\n]*)?)", text)
        if match:
            text = match.group(1)
    values = re.findall(r"0x[0-9a-fA-F]{2}\b", text)
    return " ".join(values[:3])

