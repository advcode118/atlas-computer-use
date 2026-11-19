# task: How old was Alan Turing when he died?
# start_url: https://en.wikipedia.org/wiki/Alan_Turing
import re

START_URL = "https://en.wikipedia.org/wiki/Alan_Turing"

def run(page) -> str:
    page.goto(START_URL)
    table = page.locator('table.infobox.biography')
    table.wait_for(state='attached')
    for row in table.locator('tr').all():
        header = row.query_selector('th')
        if header is not None and header.inner_text().strip() == 'Died':
            match = re.search(r'aged\s+(\d+)', row.inner_text())
            if match:
                return match.group(1) + ' years old'
    return ''

