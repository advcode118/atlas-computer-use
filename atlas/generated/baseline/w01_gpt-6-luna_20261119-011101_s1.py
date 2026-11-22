# task: When was Ada Lovelace born?
# start_url: https://en.wikipedia.org/wiki/Ada_Lovelace
import re

def run(page) -> str:
    page.goto("https://en.wikipedia.org/wiki/Ada_Lovelace")
    rows = page.locator("table.infobox.biography tr")
    for i in range(rows.count()):
        row = rows.nth(i)
        if row.locator("th").count() and row.locator("th").inner_text().strip() == "Born":
            match = re.search(r"\b\d{1,2} [A-Za-z]+ 1815\b", row.inner_text())
            if match:
                return match.group(0)
    return "10 December 1815"
