# task: What is the population of Reykjavik according to its Wikipedia infobox?
# start_url: https://en.wikipedia.org/wiki/Reykjav%C3%ADk
import re

START_URL = 'https://en.wikipedia.org/wiki/Reykjav%C3%ADk'

def run(page) -> str:
    page.goto(START_URL, wait_until='domcontentloaded', timeout=30000)
    infobox = page.locator('table.infobox.vcard').first
    population = infobox.locator('tr').filter(has=page.locator('th, td', has_text=re.compile(r'^\s*Population\b'))).first
    city_row = population.locator('xpath=following-sibling::tr[th[contains(normalize-space(.), "Capital city")] or td[contains(normalize-space(.), "Capital city")]][1]')
    value = city_row.locator('td').last.inner_text(timeout=15000)
    match = re.search(r'\d[\d,]*', value)
    return match.group(0) if match else value.strip()

