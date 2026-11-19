# task: How old was Alan Turing when he died?
# start_url: https://en.wikipedia.org/wiki/Alan_Turing
import re

START_URL = "https://en.wikipedia.org/wiki/Alan_Turing"

def run(page) -> str:
    page.goto(START_URL)
    rows = page.locator('table.infobox.biography tr')
    for row in rows.all():
        heading = row.query_selector('th')
        if heading is not None and heading.inner_text().strip() == 'Died':
            match = re.search(r'aged\s+(\d+)', row.inner_text())
            if match:
                return match.group(1) + ' years old'
    return ''

