# task: How old was Alan Turing when he died?
# start_url: https://en.wikipedia.org/wiki/Alan_Turing
import re

START_URL = 'https://en.wikipedia.org/wiki/Alan_Turing'

def run(page) -> str:
    page.goto(START_URL)
    row = page.locator('table.infobox.biography tr').filter(has=page.get_by_role('rowheader', name='Died', exact=True))
    text = row.locator('td.infobox-data').inner_text(timeout=15000)
    match = re.search(r'\baged\s+(\d+)\b', text)
    return match.group(1) if match else ''
