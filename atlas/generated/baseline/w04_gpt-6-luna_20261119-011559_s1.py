# task: What is the elevation of Mount Everest in metres, as given on Wikipedia?
# start_url: https://en.wikipedia.org/wiki/Mount_Everest
import re

def run(page) -> str:
    page.goto("https://en.wikipedia.org/wiki/Mount_Everest")
    rows = page.locator("table.infobox.vcard tr")
    for i in range(rows.count()):
        row = rows.nth(i)
        header = row.locator("th").first
        if header.count() and header.inner_text().strip() == "Elevation":
            text = row.locator("td").first.inner_text()
            match = re.search(r"[\d,]+(?:\.\d+)?\s*m\b", text)
            if match:
                return match.group(0)
    return ""
