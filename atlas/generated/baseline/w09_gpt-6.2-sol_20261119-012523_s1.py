# task: How old was Alan Turing when he died?
# start_url: https://en.wikipedia.org/wiki/Alan_Turing
import re


def run(page) -> str:
    page.goto('https://en.wikipedia.org/wiki/Alan_Turing', wait_until='domcontentloaded', timeout=30000)
    row = page.locator('table.infobox.biography tr').filter(has=page.get_by_role('rowheader', name='Died', exact=True))
    match = re.search(r'\baged\s+(\d+)\b', row.inner_text(timeout=15000))
    return match.group(1) if match else ''

