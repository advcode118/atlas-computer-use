# task: When was Ada Lovelace born?
# start_url: https://en.wikipedia.org/wiki/Ada_Lovelace
import re

START_URL = "https://en.wikipedia.org/wiki/Ada_Lovelace"

def run(page) -> str:
    page.goto(START_URL)
    rows = page.locator('table.infobox.biography tr')
    for row in rows.all():
        header = row.query_selector('th')
        if header is not None and header.inner_text().strip() == 'Born':
            cell = row.query_selector('td')
            if cell is not None:
                match = re.search(r'\b\d{1,2}\s+[A-Za-z]+\s+\d{4}\b', cell.inner_text())
                if match:
                    return match.group(0)
    return ''

