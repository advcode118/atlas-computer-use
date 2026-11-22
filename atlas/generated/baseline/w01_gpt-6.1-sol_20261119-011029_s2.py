# task: When was Ada Lovelace born?
# start_url: https://en.wikipedia.org/wiki/Ada_Lovelace
import re

START_URL = "https://en.wikipedia.org/wiki/Ada_Lovelace"

def run(page) -> str:
    page.goto(START_URL)
    rows = page.locator("table.infobox.biography tr")
    for row in rows.all():
        heading = row.locator("th")
        if heading.count() and heading.first.inner_text().strip() == "Born":
            cell = row.locator("td")
            if cell.count():
                match = re.search(r"\b\d{1,2}\s+[A-Za-z]+\s+\d{4}\b", cell.first.inner_text())
                if match:
                    return match.group(0)
    text = page.locator("#mw-content-text").inner_text()
    match = re.search(r"\b\d{1,2}\s+December\s+1815\b", text)
    return match.group(0) if match else ""

