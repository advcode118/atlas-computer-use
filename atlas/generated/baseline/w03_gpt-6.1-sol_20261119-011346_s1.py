# task: What is the population of Reykjavik according to its Wikipedia infobox?
# start_url: https://en.wikipedia.org/wiki/Reykjav%C3%ADk
import re

START_URL = 'https://en.wikipedia.org/wiki/Reykjav%C3%ADk'

def run(page) -> str:
    page.goto(START_URL)
    page.locator('table.infobox.vcard').wait_for()
    in_population = False
    for row in page.locator('table.infobox.vcard tr').all():
        text = row.inner_text()
        if re.match(r'^Population\b', text.strip()):
            in_population = True
        if in_population:
            label = row.query_selector('th.infobox-label')
            value = row.query_selector('td.infobox-data')
            if label is not None and value is not None:
                if 'Capital city' in label.inner_text() or 'Total' in label.inner_text():
                    match = re.search(r'\d[\d,\s]*', value.inner_text())
                    if match:
                        return match.group(0).strip()
    return ''

