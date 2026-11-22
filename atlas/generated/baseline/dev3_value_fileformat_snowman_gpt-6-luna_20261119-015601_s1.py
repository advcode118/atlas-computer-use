# task: On FileFormat.Info, open the Unicode character page for SNOWMAN (U+2603) and report its UTF-8 encoding in hex, written with 0x prefixes as on the page.
# start_url: https://www.fileformat.info/info/unicode/
import re


def run(page) -> str:
    page.goto("https://www.fileformat.info/info/unicode/")
    consent = page.get_by_role("button", name=re.compile("Consent", re.I))
    if consent.count() > 0 and consent.first.is_visible():
        consent.first.click()
    page.goto("https://www.fileformat.info/info/unicode/char/2603/index.htm")
    page.locator("body").wait_for()
    rows = page.locator("tr")
    for i in range(rows.count()):
        text = rows.nth(i).inner_text()
        if "UTF-8" in text:
            values = re.findall(r"0x[0-9A-Fa-f]+", text)
            if values:
                return " ".join(values)
    text = page.locator("body").inner_text()
    match = re.search(r"UTF-8[^\n]*", text)
    if match:
        values = re.findall(r"0x[0-9A-Fa-f]+", match.group())
        if values:
            return " ".join(values)
    return ""
