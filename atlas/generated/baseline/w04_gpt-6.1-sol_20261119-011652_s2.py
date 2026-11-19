# task: What is the elevation of Mount Everest in metres, as given on Wikipedia?
# start_url: https://en.wikipedia.org/wiki/Mount_Everest
import re

START_URL = 'https://en.wikipedia.org/wiki/Mount_Everest'

def run(page) -> str:
    page.goto(START_URL)
    rows = page.locator('table.infobox.vcard tr')
    for row in rows.all():
        header = row.locator('th')
        if header.count() and header.first.inner_text().strip() == 'Elevation':
            cell = row.locator('td')
            if cell.count():
                match = re.search(r'([\d,]+(?:\.\d+)?)\s*m\b', cell.first.inner_text())
                if match:
                    return match.group(1) + ' metres'
    return ''

