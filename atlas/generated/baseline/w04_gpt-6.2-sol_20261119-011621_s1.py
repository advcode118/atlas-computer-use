# task: What is the elevation of Mount Everest in metres, as given on Wikipedia?
# start_url: https://en.wikipedia.org/wiki/Mount_Everest
import re

START_URL = 'https://en.wikipedia.org/wiki/Mount_Everest'

def run(page) -> str:
    page.goto(START_URL, wait_until='domcontentloaded', timeout=30000)
    row = page.locator('table.infobox.vcard tr').filter(has=page.get_by_role('rowheader', name='Elevation', exact=True))
    text = row.locator('td.infobox-data').first.inner_text(timeout=15000)
    match = re.search(r'(\d[\d,]*(?:\.\d+)?)\s*m\b', text)
    return f'{match.group(1)} m' if match else ''

