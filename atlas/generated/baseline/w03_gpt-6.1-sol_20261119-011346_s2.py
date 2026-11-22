# task: What is the population of Reykjavik according to its Wikipedia infobox?
# start_url: https://en.wikipedia.org/wiki/Reykjav%C3%ADk
import re

START_URL = 'https://en.wikipedia.org/wiki/Reykjav%C3%ADk'

def run(page) -> str:
    page.goto(START_URL)
    page.locator('table.infobox.vcard').wait_for()
    in_population = False
    for row in page.locator('table.infobox.vcard tr').all():
        text = row.inner_text().strip()
        if re.match(r'^Population\b', text):
            in_population = True
        if in_population:
            label = row.locator('th.infobox-label')
            value = row.locator('td.infobox-data')
            if label.count() and value.count():
                if re.search(r'Capital city|Total', label.first.inner_text(), re.I):
                    match = re.search(r'\d[\d,]*', value.first.inner_text())
                    if match:
                        return match.group(0)
    return ''

