# task: What is the elevation of Mount Everest in metres, as given on Wikipedia?
# start_url: https://en.wikipedia.org/wiki/Mount_Everest
import re

START_URL = 'https://en.wikipedia.org/wiki/Mount_Everest'

def run(page) -> str:
    page.goto(START_URL)
    rows = page.locator('table.infobox.vcard tr')
    for row in rows.all():
        heading = row.query_selector('th')
        if heading is not None and heading.inner_text().strip() == 'Elevation':
            cell = row.query_selector('td')
            if cell is not None:
                match = re.search(r'([\d,]+(?:\.\d+)?)\s*m\b', cell.inner_text())
                if match:
                    return match.group(1) + ' metres'
    return ''

