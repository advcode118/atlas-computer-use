# task: When was Ada Lovelace born?
# start_url: https://en.wikipedia.org/wiki/Ada_Lovelace
import re


def run(page) -> str:
    page.goto("https://en.wikipedia.org/wiki/Ada_Lovelace")
    born_row = page.locator("table.infobox.biography tr").filter(has=page.get_by_role("rowheader", name="Born", exact=True))
    born_cell = born_row.locator("td.infobox-data")
    match = re.search(r"\b\d{1,2}\s+[A-Za-z]+\s+\d{4}\b", born_cell.inner_text())
    return match.group(0) if match else ""

