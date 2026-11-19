# task: What is the population of Reykjavik according to its Wikipedia infobox?
# start_url: https://en.wikipedia.org/wiki/Reykjav%C3%ADk
import re

START_URL = 'https://en.wikipedia.org/wiki/Reykjav%C3%ADk'


def run(page) -> str:
    page.goto(START_URL, wait_until='domcontentloaded', timeout=30000)
    infobox = page.locator('table.infobox.vcard').first
    infobox.wait_for(state='attached', timeout=15000)
    rows = infobox.locator('tr').evaluate_all('rows => rows.map(row => Array.from(row.cells, cell => cell.innerText.trim()))')
    in_population = False
    for cells in rows:
        if not cells:
            continue
        if len(cells) == 1 and re.match(r'^Population\b', cells[0], re.IGNORECASE):
            in_population = True
        elif in_population and len(cells) >= 2 and re.search(r'\bCapital city\b', cells[0], re.IGNORECASE):
            match = re.search(r'\d[\d,]*', cells[1])
            if match:
                return match.group(0)
    return ''

