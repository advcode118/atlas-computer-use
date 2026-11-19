# task: What is the population of Reykjavik according to its Wikipedia infobox?
# start_url: https://en.wikipedia.org/wiki/Reykjav%C3%ADk
import re

START_URL = 'https://en.wikipedia.org/wiki/Reykjav%C3%ADk'

def run(page) -> str:
    page.goto(START_URL)
    rows = page.locator('table.infobox.vcard tr')
    rows.first.wait_for()
    in_population = False
    for row in rows.all():
        text = row.inner_text().strip()
        if re.match(r'^Population\b', text):
            in_population = True
        if in_population:
            label = row.locator('th')
            value = row.locator('td')
            if label.count() and value.count():
                if 'Capital city' in label.first.inner_text():
                    match = re.search(r'\d[\d,]*', value.first.inner_text())
                    if match:
                        return match.group(0)
    return ''

