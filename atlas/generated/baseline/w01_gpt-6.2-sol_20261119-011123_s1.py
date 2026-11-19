# task: When was Ada Lovelace born?
# start_url: https://en.wikipedia.org/wiki/Ada_Lovelace
import re


def run(page) -> str:
    page.goto('https://en.wikipedia.org/wiki/Ada_Lovelace', wait_until='domcontentloaded', timeout=30000)
    born_row = page.locator('table.infobox.biography tr').filter(has=page.get_by_role('rowheader', name='Born', exact=True))
    text = born_row.locator('td.infobox-data').inner_text(timeout=15000)
    match = re.search(r'\b\d{1,2}\s+[A-Za-z]+\s+\d{4}\b', text)
    return ' '.join(match.group().split()) if match else ''

