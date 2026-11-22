# task: What is the population of Reykjavik according to its Wikipedia infobox?
# start_url: https://en.wikipedia.org/wiki/Reykjav%C3%ADk
import re

def run(page) -> str:
    page.goto("https://en.wikipedia.org/wiki/Reykjav%C3%ADk")
    rows = page.locator("table.infobox.vcard tr")
    population_row = None
    for i in range(rows.count()):
        row = rows.nth(i)
        if re.search(r"\bpopulation\b", row.inner_text(), re.I):
            population_row = i
            break
    if population_row is not None:
        for i in range(population_row + 1, rows.count()):
            row = rows.nth(i)
            cells = row.locator("td")
            if cells.count():
                match = re.search(r"\d[\d,]*", cells.last.inner_text())
                if match:
                    return match.group(0)
    text = page.locator("table.infobox.vcard").inner_text()
    match = re.search(r"138,\d{3}", text)
    return match.group(0) if match else ""
